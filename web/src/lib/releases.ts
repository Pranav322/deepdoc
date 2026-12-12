// The repository's CHANGELOG.md is the single source for the changelog page and its feed.
import { createMarkdownProcessor } from "@astrojs/markdown-remark";
import source from "../../../CHANGELOG.md?raw";

/** How many releases the changelog page renders. The feed uses the same number: an item links to
 *  an anchor on that page, so a feed entry for a release the page omits would be a dead link. */
export const RELEASES_SHOWN = 6;

export interface Release {
  version: string;
  date: string;
  body: string;
  html: string;
}

/** A release needs a `## [x.y.z] - YYYY-MM-DD` heading and a non-empty body to count. */
export async function loadReleases(limit: number): Promise<Release[]> {
  const parts = source.split(/^## /m).slice(1);
  const found = parts
    .map((chunk) => {
      const [heading, ...rest] = chunk.split("\n");
      const m = heading.match(/^\[([^\]]+)\]\s*-\s*(\d{4}-\d{2}-\d{2})/);
      return m ? { version: m[1], date: m[2], body: rest.join("\n").trim() } : null;
    })
    .filter((r): r is { version: string; date: string; body: string } => !!r && r.body.length > 0)
    .slice(0, limit);

  const md = await createMarkdownProcessor();
  return Promise.all(
    found.map(async (r) => ({ ...r, html: (await md.render(r.body.replace(/^### /gm, "#### "))).code }))
  );
}
