// @ts-check
import { defineConfig } from "astro/config";
import mdx from "@astrojs/mdx";
import sitemap from "@astrojs/sitemap";
import cloudflare from "@astrojs/cloudflare";
import { lastModified, docSource } from "./src/lib/gitdates.mjs";
import { rehypeSlashLinks } from "./src/lib/links.mjs";

// One Astro project serves three surfaces:
//   deepdoc.tech            marketing (src/pages/index.astro)
//   deepdoc.tech/docs       product docs (src/content/docs + src/pages/docs)
//   cloud.deepdoc.tech      hosted app (src/pages/cloud, via src/middleware.ts)
// Everything except the hosted app is prerendered; only src/pages/cloud and the
// marketing index (which shares "/" with the hosted shell) render per request.
export default defineConfig({
  site: "https://deepdoc.tech",
  output: "server",
  adapter: cloudflare(),
  integrations: [
    mdx(),
    sitemap({
      // Keep the hosted app out, but not the /docs/cloud page.
      filter: (page) => !new URL(page).pathname.startsWith("/cloud"),
      // <lastmod> lets crawlers recrawl what changed. Dates come from git, so a page
      // only gets one when its source has history; a missing date is left out, not guessed.
      serialize(item) {
        const path = new URL(item.url).pathname.replace(/\/$/, "") || "/";
        let sources;
        if (path === "/docs") sources = [docSource("index")];
        else if (path.startsWith("/docs/")) sources = [docSource(path.slice("/docs/".length))];
        else if (path === "/changelog") sources = ["CHANGELOG.md"];
        else if (path === "/") sources = ["web/src/pages/index.astro", "web/src/components/home", "web/src/components/VideoStage.astro"];
        const lastmod = sources && lastModified(...sources);
        if (lastmod) item.lastmod = lastmod;
        return item;
      },
    }),
  ],
  markdown: {
    rehypePlugins: [rehypeSlashLinks],
    // Colours come from CSS variables in docs.css, so code blocks follow the
    // site's light/dark switch without a second render.
    shikiConfig: {
      themes: { light: "min-light", dark: "min-dark" },
      defaultColor: false,
      wrap: false,
      transformers: [
        {
          // ```yaml title=".deepdoc.yaml" -> a filename bar above the block.
          pre(node) {
            const raw = this.options.meta?.__raw ?? "";
            const m = raw.match(/title="([^"]+)"/);
            if (m) node.properties["data-title"] = m[1];
          },
        },
      ],
    },
  },
  build: {
    inlineStylesheets: "auto",
  },
});
