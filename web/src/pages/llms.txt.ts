export const prerender = true;
import type { APIRoute } from "astro";
import { getCollection } from "astro:content";
import { docsSections, docHref } from "../lib/nav";
import { SITE, DEFAULT_DESCRIPTION } from "../lib/seo";

// An index of the docs for language-model clients (llmstxt.org). No search engine documents
// using it for ranking, so this is a courtesy to tools that read it, not an SEO lever.
export const GET: APIRoute = async () => {
  const entries = new Map((await getCollection("docs")).map((e) => [e.id, e]));
  const lines = [
    "# DeepDoc",
    "",
    `> ${DEFAULT_DESCRIPTION}`,
    "",
    `The complete documentation as one file: ${SITE}/llms-full.txt`,
    "",
  ];
  for (const section of docsSections) {
    lines.push(`## ${section.title}`, "");
    for (const id of section.pages) {
      const e = entries.get(id);
      if (e) lines.push(`- [${e.data.title}](${SITE}${docHref(id)}): ${e.data.description}`);
    }
    lines.push("");
  }
  lines.push("## Optional", "", `- [Examples](${SITE}/examples/): real sites generated from public repositories`, `- [Changelog](${SITE}/changelog/): release notes`, "");
  return new Response(lines.join("\n"), { headers: { "Content-Type": "text/plain; charset=utf-8" } });
};
