import { defineMiddleware } from "astro:middleware";

// The hosted app (cloud.deepdoc.tech) and the marketing site (deepdoc.tech)
// are one Astro deployment. The hosted app's pages/endpoints physically live
// under src/pages/cloud/ so they can't collide with marketing routes, but
// the external URL a browser or GitHub's OAuth callback sees stays
// unprefixed (/, /generate, /projects, /api/auth/callback/github, ...) —
// this rewrite is what makes that transparent.
//
// Local dev: the pages under src/pages/cloud/ use root-relative fetch()/nav
// calls (e.g. fetch('/api/me')), matching the clean external URL — so they
// only resolve correctly when reached through this same hostname rewrite,
// not by visiting /cloud/... directly (that would make a page's own
// relative '/api/me' hit the marketing namespace instead of its /cloud
// sibling). To test locally, add `127.0.0.1 cloud.localhost` to /etc/hosts
// and visit http://cloud.localhost:4321 — same rewrite path as production.
const CLOUD_HOSTS = new Set(["cloud.deepdoc.tech", "cloud.localhost"]);

// First path segments on the cloud host that belong to the app itself. Anything else there is
// "/{owner}/{repo}/...", a generated docs site, whose indexing is the owner's choice (private
// sites are 403 anyway).
const APP_SEGMENTS = new Set(["generate", "projects", "try", "account", "new", "auth", "api"]);

// Routes that are not ours to serve on a given host.
const SHARED_PATHS = new Set(["/robots.txt"]);

export const onRequest = defineMiddleware(async (context, next) => {
  const { url } = context;

  // context.rewrite() runs this middleware again for the rewritten "/cloud/..." request. That
  // inner pass must not classify or set headers: from its point of view every hosted path,
  // including public generated docs at /{owner}/{repo}/, starts with "/cloud" and would be
  // marked noindex. The outer pass, which knows the original URL, owns all of it.
  const locals = context.locals as unknown as Record<string, unknown>;
  if (locals.cloudRewriteInner) return next();

  // deepdoc.pages.dev serves the same site as deepdoc.tech. One host should own the index;
  // preview deployments (<hash>.deepdoc.pages.dev) are deliberately left alone.
  if (url.hostname === "deepdoc.pages.dev" && (context.request.method === "GET" || context.request.method === "HEAD")) {
    return context.redirect(`https://deepdoc.tech${url.pathname}${url.search}`, 301);
  }

  // One host owns the index. www.deepdoc.tech only reaches this code if it is added to the Pages
  // project as a custom domain (a Cloudflare dashboard step); without that this is inert.
  if (url.hostname === "www.deepdoc.tech" && (context.request.method === "GET" || context.request.method === "HEAD")) {
    return context.redirect(`https://deepdoc.tech${url.pathname}${url.search}`, 301);
  }

  const onCloud = CLOUD_HOSTS.has(url.hostname);
  const rewrite = onCloud && !url.pathname.startsWith("/cloud") && !SHARED_PATHS.has(url.pathname);
  if (rewrite) locals.cloudRewriteInner = true;
  const response = rewrite ? await context.rewrite(new URL("/cloud" + url.pathname + url.search, url)) : await next();

  // The app shell, auth and API are not documentation and must not be indexed. The same pages
  // are also reachable on the marketing host under /cloud/..., which is just as unwanted.
  const first = url.pathname.split("/").filter(Boolean)[0];
  // "/cloud/..." is the app on either host (on the cloud host it skips the rewrite above).
  const isApp = first === "cloud" || (onCloud && (url.pathname === "/" || (!!first && APP_SEGMENTS.has(first))));

  // Worker-rendered responses carry no charset in Content-Type by default, and static assets get
  // HSTS from public/_headers, which does not apply to worker responses. Set both here, on the
  // real hosts only, so local and preview hosts never pin a browser to HTTPS.
  const type = response.headers.get("Content-Type") ?? "";
  const needsCharset = /^text\/html\s*$/i.test(type);
  const hsts = url.hostname === "deepdoc.tech" || url.hostname === "cloud.deepdoc.tech";
  if (isApp || needsCharset || hsts) {
    const out = new Response(response.body, response);
    if (isApp) out.headers.set("X-Robots-Tag", "noindex, nofollow");
    if (needsCharset) out.headers.set("Content-Type", "text/html; charset=utf-8");
    // No includeSubDomains or preload: those are far harder to undo than this.
    if (hsts) out.headers.set("Strict-Transport-Security", "max-age=31536000");
    return out;
  }
  return response;
});
