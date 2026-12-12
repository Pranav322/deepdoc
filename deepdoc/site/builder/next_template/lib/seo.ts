// Canonical URLs, sitemap and robots all derive from one place: `site.url` in .deepdoc.yaml.
// With it unset nothing here emits a URL, because a guessed canonical is worse than none.
import { getConfig } from '@/lib/config';

/** The site's public base URL with no trailing slash, or "" when not configured. */
export function siteUrl(): string {
  return (getConfig().site_url ?? '').replace(/\/$/, '');
}

/** Absolute URL of a page. The site is exported with trailingSlash, so every page URL ends in "/". */
export function pageUrl(slug: string[]): string | undefined {
  const base = siteUrl();
  if (!base) return undefined;
  // Encode each segment: a hand-written page called `a#b.md` must not turn into a fragment.
  return slug.length ? `${base}/${slug.map(encodeURIComponent).join('/')}/` : `${base}/`;
}
