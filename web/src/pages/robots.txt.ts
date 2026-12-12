// Server-rendered on purpose: robots.txt differs by host, and a static file in public/ is
// served by Cloudflare Pages before middleware runs, so cloud.deepdoc.tech would get the
// marketing rules. (Cloudflare's managed robots.txt, when enabled, is layered on top.)
import type { APIRoute } from "astro";
import { SITE } from "../lib/seo";

export const GET: APIRoute = ({ url }) => {
  const cloud = url.hostname === "cloud.deepdoc.tech" || url.hostname === "cloud.localhost";
  // Pages are kept out of the index with noindex (middleware), not Disallow: a disallowed URL
  // is never fetched, so the crawler would never see the noindex.
  const body = cloud
    ? "User-agent: *\nDisallow: /api/\nDisallow: /auth/\n"
    : `User-agent: *\nAllow: /\nDisallow: /cloud/\n\nSitemap: ${SITE}/sitemap-index.xml\n`;
  return new Response(body, {
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "public, max-age=3600" },
  });
};
