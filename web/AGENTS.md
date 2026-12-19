# web/AGENTS.md
Rules for `web/`: deepdoc.tech and its product docs. Read the root
[`AGENTS.md`](../AGENTS.md) first. Setup and commands are in [`README.md`](README.md).

A **static** Astro 5 site on Cloudflare Pages (project `deepdoc-site`, direct
upload, so nothing deploys on push; `npm run deploy`). It has no server code,
bindings or secrets. The hosted app at cloud.deepdoc.tech is a separate private
project; this site only links to it (`CLOUD` in `src/lib/nav.ts`).

## Checks
| Changed | Run |
|---|---|
| anything | `npm run build` |
| `src/styles/tokens.css`, `site.css` | `npm run test:tokens` |
| pages, meta, links | `npm run test:seo` (after build) |

## Product docs
- Every page must be listed in `docsSections` in `src/lib/nav.ts`, and every
  listed id must exist, or the build fails. That order is also prev/next order.
- Slugs are public URLs; don't rename them casually. Internal links are absolute
  `/docs/...` with a trailing slash.
- Frontmatter `title` and `description` are required. Quote a description that
  contains `: `.
- MDX components need no import: `Callout`, `Steps`/`Step`, `Cards`/`Card`,
  `Accordions`/`Accordion`, `Tabs`/`Tab` (`value` must match an `items` entry),
  `TypeTable`.
- Update these pages when CLI behaviour, config keys, providers or hosted limits change.

## Design
- One palette in `src/styles/tokens.css`. The hosted app keeps a copy and
  inlines it into a JavaScript string, so `tokens.css` must contain no
  backticks, `${` or backslashes (`test:tokens` checks).
- Ink and paper with one vermilion accent (`--accent`). The accent marks state
  (links, focus, selection, live status, the one primary CTA); everyday buttons
  are ink (`--solid`). `--p1`..`--p5` are tones of the same hue, only for the
  pixel grid and social card.
- Don't use gradient text, glow blobs, rainbow tints or a second hue. Lime
  `#C2FF4D` is banned (`test:tokens` fails on it).
- In light mode a raised panel is lighter than the page.
- Marketing copy is outcome-led. Never say "bucket" or "planner" on the landing page.
- Theme crosses subdomains through the `dd_theme` cookie on `.deepdoc.tech`. Omit
  `domain=` on localhost.
- Fonts are self-hosted; don't add a Google Fonts link.

## Landing page and motion
- Each section in `components/home/` is a working miniature of a feature, not a
  text card. Without motion, every demo rests in its finished state.
- First-screen content animates with CSS only. Don't put it behind a script.
- Every animated component checks `motionOn()` (`src/scripts/motion.ts`) and
  leaves static markup alone when it's false. Start states are CSS under
  `html.motion`; a new animated attribute needs its own start-state rule.
- Respect `prefers-reduced-motion` everywhere.
- Astro rejects JSX expressions inside `<pre>`.
- Demo video: `video/` (Remotion). Terminal output in `src/data.ts` is
  verbatim from a real run; don't invent numbers. Publish as `web/public/demo.mp4`
  and `demo-poster.jpg`, and update `demo-captions.vtt`, the duration in
  `index.astro` and `VIDEO` in `src/lib/seo.ts` if the length changes.

## SEO
- All meta goes through `Layout.astro`: title ≤ 60, description ≤ 160, exactly
  one `<h1>`, canonical URLs ending in `/`.
- JSON-LD is per page (`schema={[...]}`, builders in `src/lib/seo.ts`). Only
  true facts: no ratings, reviews or invented handles.
- `src/lib/gitdates.mjs` reads git at build time. A shallow clone omits dates
  rather than guessing.
- There are no server redirects. The `deepdoc-site.pages.dev` host relies on
  canonical tags; `www` needs a Cloudflare redirect rule.
