// Last-modified dates from git, for sitemap <lastmod> and TechArticle.dateModified.
// Plain .mjs so astro.config.mjs can import it too. Build-time only: never import this
// from a server-rendered route (it shells out to git). Returns undefined when git or the
// history is unavailable (a shallow clone, a tarball), and callers then omit the date
// rather than inventing one.
import { execFileSync } from "node:child_process";
import { statSync } from "node:fs";
import { join } from "node:path";
const cache = new Map();

/**
 * ISO-8601 commit date of the last change to any of the repo-relative paths, or undefined.
 * Runs git from the process cwd (the build runs in web/) with a top-anchored pathspec, because
 * import.meta.url points into dist/ once this module is bundled into a page.
 */
export function lastModified(...repoRelativePaths) {
  const key = repoRelativePaths.join("\0");
  if (cache.has(key)) return cache.get(key);
  let out;
  let gitWorks = true;
  try {
    // In a shallow clone the boundary commit looks like it touched every file, so its date would
    // be published as each page's last change. Say nothing instead.
    const shallow = execFileSync("git", ["rev-parse", "--is-shallow-repository"], { cwd: process.cwd(), encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
    if (shallow === "true") {
      cache.set(key, undefined);
      return undefined;
    }
    out = execFileSync("git", ["log", "-1", "--format=%cI", "--", ...repoRelativePaths.map((p) => `:(top)${p}`)], {
      cwd: process.cwd(),
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  } catch {
    out = "";
    gitWorks = false;
  }
  let value = out || undefined;
  // Git works but has no commit for these paths: they are new and uncommitted, so the file's own
  // mtime is the honest date. If git is unavailable (tarball, no history) say nothing instead.
  if (!value && gitWorks) {
    try {
      const root = execFileSync("git", ["rev-parse", "--show-toplevel"], { cwd: process.cwd(), encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
      const times = repoRelativePaths.map((p) => statSync(join(root, p)).mtimeMs);
      value = new Date(Math.max(...times)).toISOString();
    } catch {}
  }
  cache.set(key, value);
  return value;
}

export const docSource = (id) => `web/src/content/docs/${id}.mdx`;
