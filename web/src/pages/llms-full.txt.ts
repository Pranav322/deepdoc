export const prerender = true;
import type { APIRoute } from "astro";
import { getCollection } from "astro:content";
import { docsOrder, docHref } from "../lib/nav";
import { SITE } from "../lib/seo";

/** MDX source with the layout components removed, keeping prose and code fences intact. */
function readable(src: string): string {
  let inFence = false;
  const out: string[] = [];
  for (const line of src.split("\n")) {
    if (/^```/.test(line.trim())) inFence = !inFence;
    if (!inFence) {
      // A tab or accordion is a labelled section: keep the label as a heading before dropping the tag.
      const label = line.match(/^\s*<(?:Accordion|Tab|Card|Callout)\b[^>]*?\b(?:title|value)="([^"]+)"/);
      if (label) out.push(`### ${label[1]}`);
      if (/^\s*import\s.+from\s/.test(line) || /^\s*<\/?[A-Z][A-Za-z]*(\s[^>]*)?\/?>\s*$/.test(line)) continue;
    }
    out.push(line);
  }
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

export const GET: APIRoute = async () => {
  const entries = new Map((await getCollection("docs")).map((e) => [e.id, e]));
  const parts = docsOrder
    .map((id) => entries.get(id))
    .filter((e): e is NonNullable<typeof e> => !!e)
    .map((e) => `# ${e.data.title}\n\nSource: ${SITE}${docHref(e.id)}\n\n${e.data.description}\n\n${readable(e.body ?? "")}`);
  return new Response(parts.join("\n\n---\n\n") + "\n", { headers: { "Content-Type": "text/plain; charset=utf-8" } });
};
