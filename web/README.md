# DeepDoc web

deepdoc.tech and its product docs: one static Astro 5 site.

| Surface | Where | Code |
|---|---|---|
| Marketing | `deepdoc.tech` | `src/pages/index.astro`, `src/components/home/`, `src/pages/changelog.astro`, `src/pages/examples.astro` |
| Product docs | `deepdoc.tech/docs` | `src/content/docs/**/*.mdx`, `src/pages/docs/`, `src/lib/nav.ts` |
| Demo video | `public/demo.mp4` | `video/` (Remotion) |

The hosted app at cloud.deepdoc.tech is a separate private project. This site
only links to it.

## Develop

```bash
npm install
npm run dev          # http://localhost:4321
npm run build        # static site in dist/
```

## Checks

```bash
npm run test:tokens  # palette rules (tokens.css)
npm run test:seo     # after a build: titles, descriptions, canonicals, sitemap, links
```

## Editing the docs

Add or edit an `.mdx` file under `src/content/docs/`, then list it in `docsSections` in `src/lib/nav.ts`. The build fails if a page is unlisted or a listed page is missing.

## Deploy

Cloudflare Pages project `deepdoc-site`, direct upload. From this directory:

```bash
npm run deploy
```

Rules for agents and contributors are in [`AGENTS.md`](AGENTS.md).
