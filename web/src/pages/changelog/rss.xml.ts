export const prerender = true;
import type { APIRoute } from "astro";
import { loadReleases, RELEASES_SHOWN } from "../../lib/releases";
import { SITE, SITE_NAME } from "../../lib/seo";

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));
// HTML inside CDATA: split any "]]>" so the section cannot end early.
const cdata = (s: string) => `<![CDATA[${s.replace(/]]>/g, "]]]]><![CDATA[>")}]]>`;

export const GET: APIRoute = async () => {
  const releases = await loadReleases(RELEASES_SHOWN);
  const items = releases
    .map((r) => {
      const link = `${SITE}/changelog/#v${r.version}`;
      return `    <item>
      <title>${esc(`${SITE_NAME} ${r.version}`)}</title>
      <link>${link}</link>
      <guid isPermaLink="true">${link}</guid>
      <pubDate>${new Date(`${r.date}T00:00:00Z`).toUTCString()}</pubDate>
      <description>${cdata(r.html)}</description>
    </item>`;
    })
    .join("\n");
  const newest = releases[0] ? new Date(`${releases[0].date}T00:00:00Z`).toUTCString() : new Date().toUTCString();
  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>${SITE_NAME} changelog</title>
    <link>${SITE}/changelog/</link>
    <description>Release notes for ${SITE_NAME}.</description>
    <language>en</language>
    <lastBuildDate>${newest}</lastBuildDate>
    <atom:link href="${SITE}/changelog/rss.xml" rel="self" type="application/rss+xml" />
${items}
  </channel>
</rss>
`;
  return new Response(xml, { headers: { "Content-Type": "application/rss+xml; charset=utf-8" } });
};
