// Behaviour tests for the hosted app's server-side job logic (src/lib/hosted/jobs.ts,
// queue.ts, aws.ts): noticing a build whose machine died, handing back a failed
// build's daily start, and removing a deleted site's objects. They run against
// in-memory fakes of D1, R2 and the ECS API, with no server needed.
//
//   npm run test:hosted-server
import { build } from "esbuild";
import { pathToFileURL } from "node:url";
import { writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const out = await build({
  entryPoints: ["src/lib/hosted/jobs.ts"],
  bundle: true, platform: "node", format: "esm", write: false, logLevel: "silent",
});
const dir = mkdtempSync(join(tmpdir(), "dd-hosted-"));
const file = join(dir, "jobs.mjs");
writeFileSync(file, out.outputFiles[0].text);
const q = await build({
  entryPoints: ["src/lib/hosted/queue.ts"],
  bundle: true, platform: "node", format: "esm", write: false, logLevel: "silent",
});
const qfile = join(dir, "queue.mjs");
writeFileSync(qfile, q.outputFiles[0].text);
const jobs = await import(pathToFileURL(file).href);
const queue = await import(pathToFileURL(qfile).href);

let failures = 0;
const check = (name, ok) => { console.log(`  ${ok ? "pass" : "FAIL"}: ${name}`); if (!ok) failures++; };

// ── fakes ───────────────────────────────────────────────────────────────
function fakeR2(seed = {}) {
  const objects = new Map(Object.entries(seed));
  let lists = 0, deletes = 0;
  return {
    objects, get lists() { return lists; }, get deletes() { return deletes; },
    async get(k) { return objects.has(k) ? { text: async () => objects.get(k) } : null; },
    async put(k, v) { objects.set(k, typeof v === "string" ? v : String(v)); },
    async delete(k) { deletes++; for (const key of [].concat(k)) objects.delete(key); },
    async list({ prefix = "", limit = 1000, cursor }) {
      lists++;
      // Key-based cursor, like R2's: deleting what was listed must not skip the rest.
      const keys = [...objects.keys()].filter((x) => x.startsWith(prefix) && (!cursor || x > cursor)).sort();
      const page = keys.slice(0, limit);
      const truncated = keys.length > limit;
      return { objects: page.map((key) => ({ key })), truncated, cursor: truncated ? page[page.length - 1] : undefined };
    },
  };
}
function fakeDb(projectRow) {
  const log = [];
  return {
    log,
    prepare(sql) {
      return { bind: (...args) => ({
        async first() { log.push({ sql, args }); return /FROM projects/.test(sql) ? projectRow : null; },
        async run() { log.push({ sql, args }); return { meta: { changes: 1 } }; },
      }) };
    },
  };
}
const AWS = { AWS_ACCESS_KEY_ID: "AKIATEST", AWS_SECRET_ACCESS_KEY: "secret", AWS_REGION: "us-east-1",
  ECS_CLUSTER: "c", ECS_TASK_DEFINITION: "t", ECS_SUBNETS: "subnet-1", ECS_SECURITY_GROUP: "sg-1" };
function ecs(responder) {
  const calls = [];
  globalThis.fetch = async (_url, init) => {
    const target = init.headers["X-Amz-Target"].split(".").pop();
    calls.push(target);
    const body = responder(target, JSON.parse(init.body));
    return { ok: body.ok !== false, status: 200, json: async () => body };
  };
  return calls;
}
const NOW = 1_800_000_000_000;
const statusText = (over = {}) => JSON.stringify({ job_id: "j1", status: "generating", error: null, log_tail: "tail",
  execution_name: "arn:task/1", updated_at: NOW / 1000 - 300, ...over });
const current = (over = {}) => ({ status: "generating", error: null, text: statusText(), executionName: "arn:task/1",
  updatedAt: NOW / 1000 - 300, ...over });

// ── explainStoppedTask ──────────────────────────────────────────────────
console.log("# explaining a stopped task");
check("exit 137 reads as out of memory", /out of memory/i.test(jobs.explainStoppedTask({ state: "stopped", exitCode: 137, reason: null })));
check("an OOM reason reads as out of memory", /out of memory/i.test(jobs.explainStoppedTask({ state: "stopped", exitCode: 1, reason: "OutOfMemoryError: Container killed" })));
check("an unknown stop carries the reason through", /boom/.test(jobs.explainStoppedTask({ state: "stopped", exitCode: 2, reason: "boom" })));
check("'boom' is not mistaken for OOM", !/memory/i.test(jobs.explainStoppedTask({ state: "stopped", exitCode: 2, reason: "boom" })));
check("a bare non-zero exit names the code", /exit code 9/.test(jobs.explainStoppedTask({ state: "stopped", exitCode: 9, reason: null })));

// ── recoverDeadJob ──────────────────────────────────────────────────────
console.log("# recovering a build whose machine died");
{
  const env = { ...AWS, SITES: fakeR2({ "jobs/j1/status.json": statusText() }) };
  const calls = ecs(() => ({ tasks: [{ lastStatus: "STOPPED", stoppedReason: "Essential container in task exited", containers: [{ exitCode: 137 }] }] }));
  const r = await jobs.recoverDeadJob(env, "j1", current(), NOW);
  check("a stale job whose task STOPPED is failed", r?.status === "failed");
  check("the failure says why (out of memory)", /out of memory/i.test(r?.error ?? ""));
  check("failed is written back to R2 for every other reader", JSON.parse(env.SITES.objects.get("jobs/j1/status.json")).status === "failed");
  check("the log tail survives into the failed status", JSON.parse(env.SITES.objects.get("jobs/j1/status.json")).log_tail === "tail");
  check("it asked ECS exactly once", calls.length === 1 && calls[0] === "DescribeTasks");
  const again = await jobs.recoverDeadJob(env, "j1", current(), NOW + 1000);
  check("a second poll inside the throttle window does not call ECS again", again === null && calls.length === 1);
}
{
  const env = { ...AWS, SITES: fakeR2() };
  const calls = ecs(() => ({ tasks: [{ lastStatus: "RUNNING" }] }));
  check("a stale job whose task is RUNNING is left alone", (await jobs.recoverDeadJob(env, "j2", current(), NOW)) === null);
  check("a fresh job never asks ECS", (await jobs.recoverDeadJob(env, "j3", current({ updatedAt: NOW / 1000 - 5 }), NOW)) === null && calls.length === 1);
  check("done is never touched", (await jobs.recoverDeadJob(env, "j4", current({ status: "done" }), NOW)) === null);
  check("failed is never touched", (await jobs.recoverDeadJob(env, "j5", current({ status: "failed" }), NOW)) === null);
  check("no task ARN means nothing to ask", (await jobs.recoverDeadJob(env, "j6", current({ executionName: null }), NOW)) === null);
}
{
  const env = { ...AWS, SITES: fakeR2({ "jobs/j7/status.json": statusText() }) };
  ecs(() => ({ ok: false }));
  check("an ECS error is 'unknown', never a failed build", (await jobs.recoverDeadJob(env, "j7", current(), NOW)) === null);
  ecs(() => ({ tasks: [], failures: [{ reason: "MISSING" }] }));
  check("a forgotten task silent for under 15 minutes is left alone", (await jobs.recoverDeadJob(env, "j8", current({ updatedAt: NOW / 1000 - 300 }), NOW)) === null);
  const gone = await jobs.recoverDeadJob({ ...AWS, SITES: fakeR2() }, "j9", current({ updatedAt: NOW / 1000 - 3600 }), NOW);
  check("a forgotten task silent for an hour is failed", gone?.status === "failed" && /disappeared/.test(gone.error));
}

// ── syncProjectStatus ───────────────────────────────────────────────────
console.log("# keeping D1 in step and refunding failed starts");
{
  const db = fakeDb({ status: "generating", created_at: 12345 });
  await jobs.syncProjectStatus({ DB: db }, "alice", "j1", "failed");
  const sqls = db.log.map((l) => l.sql);
  check("failed updates the project row", sqls.some((s) => /UPDATE projects SET status/.test(s)));
  const refund = db.log.find((l) => /DELETE FROM rate_limit_starts/.test(l.sql));
  check("failed gives the daily start back", !!refund);
  check("the refund targets that user and that build's start", refund?.args[0] === "alice" && refund?.args[1] === 12345);
}
{
  const db = fakeDb({ status: "generating", created_at: 1 });
  await jobs.syncProjectStatus({ DB: db }, "alice", "j1", "done");
  check("done updates the row but refunds nothing", db.log.some((l) => /UPDATE projects/.test(l.sql)) && !db.log.some((l) => /rate_limit_starts/.test(l.sql)));
}
{
  const db = fakeDb({ status: "failed", created_at: 1 });
  await jobs.syncProjectStatus({ DB: db }, "alice", "j1", "failed");
  check("repeating a status writes nothing (no double refund)", !db.log.some((l) => /UPDATE|DELETE/.test(l.sql)));
  const none = fakeDb(null);
  await jobs.syncProjectStatus({ DB: none }, "alice", "gone", "failed");
  check("an unknown project is a no-op", !none.log.some((l) => /UPDATE|DELETE/.test(l.sql)));
}

// ── R2 cleanup ──────────────────────────────────────────────────────────
console.log("# removing a deleted site's objects");
{
  const seed = {};
  for (let i = 0; i < 2500; i++) seed[`acme/widgets/f${i}.html`] = "x";
  seed["acme/widgets-extra/keep.html"] = "x";
  seed["other/widgets/keep.html"] = "x";
  const r2 = fakeR2(seed);
  const n = await jobs.deleteR2Prefix(r2, "acme/widgets/");
  check("every object under the prefix goes, across pages", n === 2500);
  check("a sibling repo with a shared name prefix is untouched", r2.objects.has("acme/widgets-extra/keep.html"));
  check("another owner's repo is untouched", r2.objects.has("other/widgets/keep.html"));
  check("deletes are batched, not one call per object", r2.deletes <= 3);
  for (const bad of ["", "/", "../x/", "a/..//", "noslash"]) {
    check(`refuses unsafe prefix ${JSON.stringify(bad)}`, (await jobs.deleteR2Prefix(fakeR2({ a: "1" }), bad)) === 0);
  }
  const prefixes = jobs.siteStoragePrefixes([{ owner: "Acme", repo: "Widgets" }, { owner: "acme", repo: "widgets" }, { owner: "..", repo: "x" }], ["abc123", "bad/id"]);
  check("site, thumbnail and job prefixes are all included", ["Acme/Widgets/", "thumbs/Acme/Widgets/", "acme/widgets/", "__deepdoc_sites/acme/widgets/", "jobs/abc123/"].every((p) => prefixes.includes(p)));
  check("traversal names and malformed job ids are dropped", !prefixes.some((p) => p.includes("..")) && !prefixes.includes("jobs/bad/id/"));
}

// ── canonical repo casing ───────────────────────────────────────────────
console.log("# one casing per repository");
{
  const c = jobs.canonicalRepoName;
  check("an existing site's casing wins over what was typed", JSON.stringify(c({ owner: "acme", repo: "widgets" }, [{ owner: "Acme", repo: "Widgets" }], null)) === JSON.stringify({ owner: "Acme", repo: "Widgets" }));
  check("the job row outranks the project row", c({ owner: "a", repo: "b" }, [{ owner: "J", repo: "J" }, { owner: "P", repo: "P" }], null).owner === "J");
  check("a project row is used when there is no job row", c({ owner: "a", repo: "b" }, [null, { owner: "P", repo: "Q" }], null).owner === "P");
  check("GitHub's casing is used for a new repo", JSON.stringify(c({ owner: "acme", repo: "widgets" }, [null, null], "Acme/Widgets")) === JSON.stringify({ owner: "Acme", repo: "Widgets" }));
  check("GitHub naming a different repo (a redirect or rename) is ignored", c({ owner: "acme", repo: "widgets" }, [null, null], "other/renamed").owner === "acme");
  check("a malformed full_name is ignored", c({ owner: "acme", repo: "widgets" }, [null], "acme/widgets/extra").owner === "acme");
  check("nothing known falls back to what was typed", JSON.stringify(c({ owner: "acme", repo: "widgets" }, [], undefined)) === JSON.stringify({ owner: "acme", repo: "widgets" }));
}

// ── enqueue records the task ARN ─────────────────────────────────────────
console.log("# dispatch records the task so it can be checked later");
{
  const env = { ...AWS, SITES: fakeR2(), DB: null };
  ecs(() => ({ tasks: [{ taskArn: "arn:aws:ecs:task/abc" }] }));
  const ok = await queue.enqueueJob(env, { job_id: "jq", owner: "a", repo: "b", github_token: "t", visibility: "private" });
  check("enqueue succeeds when ECS starts a task", ok === true);
  const st = JSON.parse(env.SITES.objects.get("jobs/jq/status.json"));
  check("an initial queued status carries the task ARN", st.status === "queued" && st.execution_name === "arn:aws:ecs:task/abc");
  check("the input (with the token) is still there for the task to read", env.SITES.objects.has("jobs/jq/input.json"));
  const env2 = { ...AWS, SITES: fakeR2(), DB: null };
  ecs(() => ({ failures: [{ reason: "x" }], tasks: [] }));
  const bad = await queue.enqueueJob(env2, { job_id: "jb", owner: "a", repo: "b", github_token: "t", visibility: "private" });
  check("enqueue fails when ECS refuses", bad === false);
  check("a refused job leaves no token or status behind", !env2.SITES.objects.has("jobs/jb/input.json") && !env2.SITES.objects.has("jobs/jb/status.json"));
}

console.log(failures ? `\n${failures} FAILED` : "\nall checks passed");
process.exit(failures ? 1 : 0);
