// @ts-check
import { defineConfig } from "astro/config";
import mdx from "@astrojs/mdx";
import sitemap from "@astrojs/sitemap";
import { lastModified, docSource } from "./src/lib/gitdates.mjs";
import { rehypeSlashLinks } from "./src/lib/links.mjs";

// deepdoc.tech (marketing) and deepdoc.tech/docs (product docs), built as a fully
// static site. The hosted app at cloud.deepdoc.tech is a separate project.
export default defineConfig({
  site: "https://deepdoc.tech",
  output: "static",
  integrations: [
    mdx(),
    sitemap({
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
