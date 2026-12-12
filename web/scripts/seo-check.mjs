// Audits the built site (dist/) for the SEO basics, so a regression fails loudly.
// Run after `npm run build`:  npm run test:seo
// Only prerendered pages are present in dist/ as .html. The marketing index and the
// hosted app are server-rendered, so they are checked against a running server with
// `node scripts/seo-check.mjs --url http://localhost:8788` (wrangler pages dev dist).
import { readdirSync, readFileSync, statSync, existsSync } from "node:fs";
import { join, relative } from "node:path";

const DIST = "dist";
const SITE = "https://deepdoc.tech";
const urlArgIdx = process.argv.indexOf("--url");
const REMOTE = urlArgIdx > -1 ? process.argv[urlArgIdx + 1] : null;

const problems = [];
const warn = [];
const bad = (page, msg) => problems.push(`${page}: ${msg}`);
const soft = (page, msg) => warn.push(`${page}: ${msg}`);

function walk(dir) {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}
const attr = (tag, name) => (tag.match(new RegExp(`${name}=("([^"]*)"|'([^']*)')`)) || [])[2] ?? (tag.match(new RegExp(`${name}='([^']*)'`)) || [])[1];
const decode = (s) => s.replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">");

function audit(page, html) {
  const title = decode((html.match(/<title>([\s\S]*?)<\/title>/) || [])[1] ?? "");
  if (!title) bad(page, "missing <title>");
  else if (title.length > 60) bad(page, `title is ${title.length} chars (max 60): "${title}"`);

  const metas = [...html.matchAll(/<meta\s[^>]*>/g)].map((m) => m[0]);
  const meta = (key, by = "name") => {
    const m = metas.find((t) => attr(t, by) === key);
    return m ? decode(attr(m, "content") ?? "") : undefined;
  };
  const desc = meta("description");
  if (!desc) bad(page, "missing meta description");
  else if (desc.length > 160) bad(page, `description is ${desc.length} chars (max 160)`);
  else if (desc.length < 50) soft(page, `description is short (${desc.length})`);

  const h1 = (html.match(/<h1[\s>]/g) || []).length;
  if (h1 !== 1) bad(page, `${h1} <h1> elements (want exactly 1)`);

  const robots = meta("robots");
  const noindex = !!robots && /noindex/.test(robots);

  const canon = (html.match(/<link rel="canonical" href="([^"]+)"/) || [])[1];
  if (noindex && canon) bad(page, "noindex page also declares a canonical (mixed signals)");
  else if (!noindex && !canon) bad(page, "missing canonical");
  else if (canon && !canon.startsWith(SITE)) bad(page, `canonical not on ${SITE}: ${canon}`);

  if (!noindex) {
    for (const k of ["og:title", "og:description", "og:image", "og:url", "og:type"]) if (!meta(k, "property")) bad(page, `missing ${k}`);
    for (const k of ["twitter:card", "twitter:image"]) if (!meta(k)) bad(page, `missing ${k}`);
    const alt = meta("og:image:alt", "property");
    if (alt && alt === title) soft(page, "og:image:alt just repeats the title");
  }

  for (const m of html.matchAll(/<script type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/g)) {
    try {
      const data = JSON.parse(m[1]); // raw JSON, not HTML: entity-decoding it would corrupt valid strings
      for (const node of [].concat(data["@graph"] ?? data)) {
        if (!node["@type"]) bad(page, "JSON-LD node without @type");
        if (node["@type"] === "TechArticle") {
          if (!(node.headline && node.author)) bad(page, "TechArticle missing headline/author");
          // dateModified is deliberately omitted when git history is unavailable (see gitdates.mjs).
          if (!node.dateModified) soft(page, "TechArticle has no dateModified");
        }
        if (node["@type"] === "VideoObject" && !(node.name && node.thumbnailUrl && node.uploadDate && node.description)) bad(page, "VideoObject missing required props");
        if (node["@type"] === "BreadcrumbList" && !(node.itemListElement?.length)) bad(page, "empty BreadcrumbList");
      }
    } catch (e) {
      bad(page, `JSON-LD does not parse: ${e.message}`);
    }
  }

  for (const t of html.matchAll(/<img\s[^>]*>/g)) {
    if (attr(t[0], "alt") === undefined) bad(page, `<img> without alt: ${(attr(t[0], "src") ?? "").slice(0, 60)}`);
    else if (!attr(t[0], "width") && !attr(t[0], "height") && !/class="[^"]*(logo|icon)/.test(t[0])) soft(page, `<img> without width/height (CLS): ${(attr(t[0], "src") ?? "").slice(0, 60)}`);
  }
  return { canon, noindex, html };
}

// The hosted app is served at unprefixed paths on cloud.deepdoc.tech and only reaches the worker
// through a catch-all include. If _routes.json stops containing "/*" (a prerendered 404 does it)
// those routes 404 in production while every page here still builds and passes.
if (!REMOTE && existsSync(join(DIST, "_routes.json"))) {
  const routes = JSON.parse(readFileSync(join(DIST, "_routes.json"), "utf8"));
  if (!routes.include?.includes("/*")) bad("_routes.json", `include is ${JSON.stringify(routes.include)}, not "/*": cloud.deepdoc.tech/generate, /api/* and /{owner}/{repo}/ would 404`);
}

const pages = new Map();
if (REMOTE) {
  for (const path of ["/", "/docs", "/changelog"]) {
    const r = await fetch(REMOTE + path);
    pages.set(path, audit(path, await r.text()));
  }
} else {
  if (!existsSync(DIST)) {
    console.error("dist/ not found. Run `npm run build` first.");
    process.exit(2);
  }
  for (const f of walk(DIST).filter((p) => p.endsWith(".html") && !p.includes("_worker.js") && !p.includes(`${DIST}/cloud`))) {
    const rel = "/" + relative(DIST, f).replace(/index\.html$/, "").replace(/\.html$/, "").replace(/\/$/, "");
    pages.set(rel === "/" ? "/" : rel, audit(rel, readFileSync(f, "utf8")));
  }

  // Sitemap coverage + lastmod.
  const smFiles = walk(DIST).filter((p) => /sitemap-\d+\.xml$/.test(p));
  const sitemap = smFiles.map((f) => readFileSync(f, "utf8")).join("\n");
  if (!sitemap) bad("sitemap", "no sitemap-N.xml in dist/");
  else {
    const locs = new Set([...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]));
    for (const [path, p] of pages) {
      if (p.noindex || path === "/404") continue;
      if (!locs.has(SITE + path) && !locs.has(SITE + path + "/")) bad(path, "indexable page missing from sitemap");
    }
    if (!/<lastmod>/.test(sitemap)) soft("sitemap", "no <lastmod> entries");
    if ([...locs].some((l) => new URL(l).pathname.startsWith("/cloud"))) bad("sitemap", "contains /cloud URLs");
  }

  // Internal link integrity across prerendered pages.
  const known = new Set([...pages.keys()].map((k) => k.replace(/\/$/, "") || "/"));
  for (const [path, p] of pages) {
    for (const m of p.html.matchAll(/<a\s[^>]*href="(\/[^"#?]*)/g)) {
      const href = (m[1].replace(/\/$/, "") || "/");
      if (/\.[a-z0-9]+$/i.test(href)) { if (!existsSync(join(DIST, href))) bad(path, `link to missing file ${href}`); continue; }
      // "/" is the SSR homepage and /cloud is the hosted app: neither is a prerendered page here.
      if (href !== "/" && href !== "/cloud" && !known.has(href)) bad(path, `broken internal link ${href}`);
    }
  }
}

console.log(`Checked ${pages.size} pages${REMOTE ? ` at ${REMOTE}` : ""}.`);
if (warn.length) console.log(`\n${warn.length} warning(s):\n  ` + [...new Set(warn)].slice(0, 40).join("\n  "));
if (problems.length) {
  console.log(`\n${problems.length} problem(s):\n  ` + problems.join("\n  "));
  process.exit(1);
}
console.log("\nSEO check passed.");
