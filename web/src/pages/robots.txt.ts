import type { APIRoute } from "astro";
import { SITE } from "../lib/seo";

// Cloudflare's managed robots.txt (AI-crawler rules), when enabled, is layered on top.
export const GET: APIRoute = () =>
  new Response(`User-agent: *\nAllow: /\n\nSitemap: ${SITE}/sitemap-index.xml\n`, {
    headers: { "Content-Type": "text/plain; charset=utf-8" },
  });
