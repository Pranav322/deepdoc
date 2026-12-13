// Job lifecycle helpers shared by the status, projects, reconcile, generate and
// delete endpoints: noticing a build whose machine died, keeping D1 in step with
// R2, handing back a failed build's daily start, and removing a site's objects.

import { describeGenerationTask, type TaskState } from "./aws";
import { fetchJobStatus, type CloudEnv, type JobStatus } from "./queue";

// The runner rewrites status.json every few seconds while it has output, so a
// status this old is worth asking ECS about. It is only a prompt to look: a long
// quiet LLM call is not evidence of death, so a build is failed on ECS's answer.
export const STALE_AFTER_S = 90;
// ECS forgets a stopped task after about an hour. A task that is gone and has been
// silent this long is not coming back.
export const MISSING_AFTER_S = 15 * 60;
// Polls arrive every 2s per open tab; never turn each one into an ECS call.
const CHECK_EVERY_MS = 30_000;
const lastChecked = new Map<string, number>();

/** A human sentence for why a stopped task ended, for the failed-build screen. */
export function explainStoppedTask(t: Extract<TaskState, { state: "stopped" }>): string {
  const reason = t.reason ?? "";
  if (t.exitCode === 137 || /out ?of ?memory|OutOfMemory|\bOOM\b/i.test(reason)) {
    return "The build ran out of memory. The repository may be too large for the hosted tier.";
  }
  if (/essential container in task exited/i.test(reason) && t.exitCode != null && t.exitCode !== 0) {
    return `The build machine stopped unexpectedly (exit code ${t.exitCode}).`;
  }
  if (reason) return `The build machine stopped unexpectedly: ${reason}`;
  if (t.exitCode != null && t.exitCode !== 0) return `The build machine stopped unexpectedly (exit code ${t.exitCode}).`;
  return "The build machine stopped before the build finished.";
}

async function writeFailed(env: CloudEnv, jobId: string, current: JobStatus, error: string): Promise<JobStatus> {
  let base: Record<string, unknown> = {};
  try {
    base = JSON.parse(current.text) as Record<string, unknown>;
  } catch {
    // an unreadable status is replaced wholesale
  }
  const next = {
    ...base,
    job_id: jobId,
    status: "failed",
    error,
    execution_name: current.executionName,
    updated_at: Math.floor(Date.now() / 1000),
  };
  const text = JSON.stringify(next);
  await env.SITES.put(`jobs/${jobId}/status.json`, text, {
    httpMetadata: { contentType: "application/json" },
  }).catch(() => undefined);
  return { status: "failed", error, text, executionName: current.executionName, updatedAt: next.updated_at };
}

/**
 * If a build that still claims to be running has in fact lost its machine, record
 * it as failed and return the new status; otherwise null. The task cannot report
 * its own death, so without this an out-of-memory kill leaves "queued" or
 * "generating" in R2 forever, the owner's progress screen spinning, and the repo
 * locked against regenerating because a job looks in flight.
 */
export async function recoverDeadJob(
  env: CloudEnv,
  jobId: string,
  current: JobStatus,
  nowMs: number = Date.now(),
): Promise<JobStatus | null> {
  if (current.status === "done" || current.status === "failed") return null;
  if (!current.executionName) return null;

  const ageS = current.updatedAt != null ? nowMs / 1000 - current.updatedAt : Infinity;
  if (ageS < STALE_AFTER_S) return null;

  const last = lastChecked.get(jobId) ?? 0;
  if (nowMs - last < CHECK_EVERY_MS) return null;
  lastChecked.set(jobId, nowMs);

  const task = await describeGenerationTask(env, current.executionName);
  if (task.state === "stopped") {
    return writeFailed(env, jobId, current, explainStoppedTask(task));
  }
  if (task.state === "missing" && ageS >= MISSING_AFTER_S) {
    return writeFailed(env, jobId, current, "The build machine disappeared before the build finished.");
  }
  return null;
}

/**
 * Bring a project's D1 status in line with R2. A build that ends `failed` gives its
 * start back: starts are counted when a job is queued, so a build the user could
 * not have succeeded at would otherwise spend one of their two daily starts. The
 * start row is matched on its timestamp, which generate.ts writes equal to the
 * project's created_at in the same batch, so no schema change is needed.
 */
export async function syncProjectStatus(
  env: CloudEnv,
  userLogin: string,
  jobId: string,
  status: string,
): Promise<void> {
  const row = await env.DB.prepare(
    "SELECT status, created_at FROM projects WHERE job_id = ? AND user_login = ?",
  )
    .bind(jobId, userLogin)
    .first<{ status: string; created_at: number }>();
  if (!row || row.status === status) return;
  await env.DB.prepare("UPDATE projects SET status = ? WHERE job_id = ? AND user_login = ?")
    .bind(status, jobId, userLogin)
    .run();
  if (status === "failed") {
    await env.DB.prepare("DELETE FROM rate_limit_starts WHERE user_login = ? AND started_at = ?")
      .bind(userLogin, row.created_at)
      .run();
  }
}

/** Current status of a job, with a dead task folded in. */
export async function fetchLiveJobStatus(env: CloudEnv, jobId: string): Promise<JobStatus> {
  const current = await fetchJobStatus(env, jobId);
  return (await recoverDeadJob(env, jobId, current)) ?? current;
}

/** Delete every object under `prefix`, a thousand per request. Returns how many went. */
export async function deleteR2Prefix(bucket: R2Bucket, prefix: string, maxBatches = 10): Promise<number> {
  // Never let an empty or traversal-shaped prefix widen into someone else's data.
  if (!prefix || prefix.includes("..") || prefix.startsWith("/") || !prefix.endsWith("/")) return 0;
  let removed = 0;
  let cursor: string | undefined;
  for (let i = 0; i < maxBatches; i++) {
    const page = await bucket.list({ prefix, limit: 1000, cursor });
    if (page.objects.length) {
      await bucket.delete(page.objects.map((o) => o.key));
      removed += page.objects.length;
    }
    if (!page.truncated) break;
    cursor = page.cursor;
  }
  return removed;
}

export function versionedSitePrefix(owner: string, repo: string): string {
  return `__deepdoc_sites/${owner.toLowerCase()}/${repo.toLowerCase()}/`;
}

/** The R2 prefixes that belong to one hosted site and its build. */
export function siteStoragePrefixes(
  names: Array<{ owner: string; repo: string }>,
  jobIds: string[],
): string[] {
  const out = new Set<string>();
  const safe = (v: string) => /^[A-Za-z0-9_.-]+$/.test(v) && v !== "." && v !== "..";
  for (const { owner, repo } of names) {
    if (!safe(owner) || !safe(repo)) continue;
    out.add(`${owner}/${repo}/`);
    out.add(`thumbs/${owner}/${repo}/`);
    out.add(versionedSitePrefix(owner, repo));
  }
  for (const id of jobIds) if (/^[A-Za-z0-9]+$/.test(id)) out.add(`jobs/${id}/`);
  return [...out];
}

/**
 * One casing per repository. owner_repo_jobs and projects are keyed
 * case-sensitively, so `Acme/Widgets` and `acme/widgets` would otherwise become two
 * rows, two sites and two R2 prefixes for one repo. Prefer what is already stored,
 * then GitHub's own casing (only when it names the same repo), then what was typed.
 */
export function canonicalRepoName(
  typed: { owner: string; repo: string },
  stored: Array<{ owner: string; repo: string } | null | undefined>,
  githubFullName: string | null | undefined,
): { owner: string; repo: string } {
  for (const row of stored) if (row) return { owner: row.owner, repo: row.repo };
  const [o, r, ...rest] = (githubFullName ?? "").split("/");
  if (o && r && rest.length === 0 && o.toLowerCase() === typed.owner.toLowerCase() && r.toLowerCase() === typed.repo.toLowerCase()) {
    return { owner: o, repo: r };
  }
  return typed;
}
