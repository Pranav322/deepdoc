import type { APIRoute } from "astro";
import { requireSession } from "../../../../../lib/hosted/session";
import { fetchJobStatus } from "../../../../../lib/hosted/queue";
import { stopGenerationTask } from "../../../../../lib/hosted/aws";
import { deleteR2Prefix, siteStoragePrefixes } from "../../../../../lib/hosted/jobs";

// Ported from handleDeleteProject in web/hosted/src/index.ts. Deleting a
// project used to only remove the D1 row — the generation task kept running
// (and billing) for as long as it took to finish or crash on its own, sometimes
// 12+ hours (see openclaw/openclaw). Now: if the project's job hasn't reached a
// terminal state, ask ECS to stop that task before removing the row.
// Best-effort — a stop failure (job already finished, task ARN not yet
// written) must never block the delete itself.
//
// Deleting also releases the repo and removes what the build left behind. The
// owner_repo_jobs row is what makes "first generation wins" and what serves the
// site, so leaving it meant a deleted project still held its repo against everyone
// else and a stale job id. The site files, status and thumbnails in R2 were kept
// forever; they are removed too, best-effort and after the database delete, so a
// storage hiccup can never undo or block the delete the user asked for.
export const DELETE: APIRoute = async ({ params, locals, cookies }) => {
  const env = locals.runtime.env;
  const user = await requireSession(env, cookies);
  if (!user) return new Response(JSON.stringify({ error: "not authenticated" }), { status: 401 });

  const { owner, repo } = params;
  const row = await env.DB.prepare(
    "SELECT job_id FROM projects WHERE user_login = ? AND LOWER(owner) = LOWER(?) AND LOWER(repo) = LOWER(?)",
  )
    .bind(user.login, owner, repo)
    .first<{ job_id: string }>();

  if (row?.job_id) {
    const jobStatus = await fetchJobStatus(env, row.job_id);
    if (jobStatus.status !== "done" && jobStatus.status !== "failed" && jobStatus.executionName) {
      await stopGenerationTask(env, jobStatus.executionName);
    }
  }

  const siteRow = await env.DB.prepare(
    "SELECT owner, repo, job_id, owner_login FROM owner_repo_jobs WHERE LOWER(owner) = LOWER(?) AND LOWER(repo) = LOWER(?)",
  )
    .bind(owner, repo)
    .first<{ owner: string; repo: string; job_id: string; owner_login: string | null }>();

  const result = await env.DB.prepare(
    "DELETE FROM projects WHERE user_login = ? AND LOWER(owner) = LOWER(?) AND LOWER(repo) = LOWER(?)",
  )
    .bind(user.login, owner, repo)
    .run();
  const deleted = (result.meta.changes ?? 0) > 0;

  // Only the site's owner releases it. A project row for someone else's repo can
  // exist only by a data fault; never let that path delete another user's site.
  const ownsSite = !!siteRow && (!siteRow.owner_login || siteRow.owner_login.toLowerCase() === user.login.toLowerCase());
  if (deleted && siteRow && ownsSite) {
    try {
      await env.DB.prepare("DELETE FROM owner_repo_jobs WHERE owner = ? AND repo = ?")
        .bind(siteRow.owner, siteRow.repo)
        .run();
      const names = [{ owner: siteRow.owner, repo: siteRow.repo }];
      if (owner && repo) names.push({ owner, repo });
      const jobIds = [siteRow.job_id, ...(row?.job_id ? [row.job_id] : [])];
      for (const prefix of siteStoragePrefixes(names, jobIds)) {
        await deleteR2Prefix(env.SITES, prefix);
      }
    } catch (err) {
      console.error("site cleanup after project delete failed", err);
    }
  }

  return new Response(JSON.stringify({ deleted }), {
    headers: { "Content-Type": "application/json" },
  });
};
