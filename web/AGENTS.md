# web/AGENTS.md
Rules for `web/`. Read the root [`AGENTS.md`](../AGENTS.md)
first. Setup and dev commands are in [`README.md`](README.md).

One **Astro 5** project on **Cloudflare Pages** (project `deepdoc`, direct upload,
so nothing deploys on push) serves three surfaces:

| Surface | Code |
|---|---|
| `deepdoc.tech` (marketing) | `src/pages/index.astro`, `src/components/home/`, `src/pages/changelog.astro` |
| `deepdoc.tech/docs` (hand-written product docs, not DeepDoc output) | `src/content/docs/**/*.mdx`, `src/pages/docs/`, `src/lib/nav.ts` |
| `cloud.deepdoc.tech` (hosted app) | `src/pages/cloud/`, `src/lib/hosted/` |

Deploy from `web/`: `npm run build && npx wrangler pages deploy dist --project-name=deepdoc`.

## Checks
| Changed | Run |
|---|---|
| anything | `npm run build` |
| `tokens.css`, `page_html.ts` | `npm run test:tokens` |
| pages, meta, links | `npm run test:seo` (after build) |
| hosted client JS (`page_html.ts`) | `npm run test:hosted` (needs `npx wrangler pages dev dist --port 8788` running) |
| `lib/hosted/jobs.ts`, `queue.ts`, `aws.ts` | `npm run test:hosted-server` (no server needed) |

## Routing and prerendering
- `src/middleware.ts` prefixes `/cloud` onto every request for
  `cloud.deepdoc.tech` (or `cloud.localhost`), so hosted URLs stay unprefixed
  (`/generate`, `/api/*`, `/{owner}/{repo}/`). The GitHub OAuth callback depends
  on that.
- **`index.astro` and `404.astro` must stay server-rendered.** Pages serves a
  prerendered path as a static file before middleware runs. A static `/` shows
  the marketing page on the cloud domain. A prerendered 404 changes
  `_routes.json` so the hosted app's unprefixed paths never reach the worker,
  which took production down once. `test:seo` checks `_routes.json` includes `/*`.
- `@astrojs/cloudflare` is pinned to `12.6.13`; newer majors need Astro 6+.
- Local hosted testing needs the real hostname: browse
  `http://cloud.localhost:4321`, or use `curl --resolve cloud.localhost:PORT:127.0.0.1`.
  `/cloud/...` paths directly do not work. Real D1/R2 bindings need
  `npm run build && npx wrangler pages dev dist`.
- `wrangler pages secret put` only takes effect after a redeploy.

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
- One palette in `src/styles/tokens.css` for all three surfaces. The hosted app
  inlines it via `?raw` in `lib/hosted/page_html.ts`; never re-declare palette
  variables there. `tokens.css` must contain no backticks, `${` or backslashes.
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
- Demo video: `deepdoc/video/` (Remotion). Terminal output in `src/data.ts` is
  verbatim from a real run; don't invent numbers. Publish as `web/public/demo.mp4`
  and `demo-poster.jpg`, and update `demo-captions.vtt`, the duration in
  `index.astro` and `VIDEO` in `src/lib/seo.ts` if the length changes.

## SEO
- All meta goes through `Layout.astro`: title ≤ 60, description ≤ 160, exactly
  one `<h1>`, canonical URLs ending in `/`.
- JSON-LD is per page (`schema={[...]}`, builders in `src/lib/seo.ts`). Only
  true facts: no ratings, reviews or invented handles.
- `src/lib/gitdates.mjs` is build-time only. Never import it into a
  server-rendered route.
- `robots.txt` is server-rendered on purpose, so the cloud domain gets its own rules.

## Hosted app (`src/pages/cloud/`, `src/lib/hosted/`)
- State is in D1 (`deepdoc-hosted-db`); sites, job input and status are in R2
  (`deepdoc-hosted-sites`). The Pages function never talks to a container.
- **Jobs:** `api/generate.ts` writes `jobs/{id}/input.json` (includes the GitHub
  token) to R2 and starts an ECS Fargate task passing **only `JOB_ID`**. The
  token must never go in the `RunTask` call, because it is logged. The task reads
  and deletes the input first.
- `jobs.ts`: `syncProjectStatus` is the only place D1 follows R2.
  `recoverDeadJob` marks a build `failed` only when ECS reports the task stopped
  or gone. An ECS error never fails a build.
- **Access control is server-side** in the `[owner]/[repo]/[...path].ts`
  catch-all, for every byte including assets. Sites default to private. That
  route is the only read path to R2.
- The site route has four outcomes: served files (`done`), app shell (in
  progress), `failedPageHtml` (`failed`), `stalePageHtml` (only `done` with
  files gone). Don't merge `failed` into stale.
- A GitHub 404 on submit is a 400. Other GitHub metadata failures degrade to
  null rather than blocking a build.
- **`page_html.ts` client JS is a template string no compiler checks.** Escape
  every backtick and `${`. Every `fetch` needs a `catch` and a `res.ok` check.
  `poll()` treats 401 as "session expired, build still running". Everything from
  GitHub or the backend goes through `escapeHtml()`. Avatars come only from
  `avatars.githubusercontent.com` via `safeAvatar()`.
- `.card[hidden]` and `.repo-item[hidden]` need explicit `display: none`.
- One page width per view, set by each `render*` function; one button family
  (`.btn` + modifiers). Don't add new variants.
- **Gallery thumbnails** (`lib/hosted/thumb.ts`): capture only sites that are
  public and `done`, re-checked right before writing. The SVG placeholder
  is built from URL input: keep `escapeXml()` and its CSP header (it was an XSS
  once). Capture is rate-limited, and over the cap the placeholder is served.

## Hosted runner
The generation container (`hosted-runner/`) is not in this repo; the maintainer
keeps it privately. Production resource details are private too.
