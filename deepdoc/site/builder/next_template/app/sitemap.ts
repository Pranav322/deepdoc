import type { MetadataRoute } from 'next';
import { getAllSlugs } from '@/lib/docs';
import { pageUrl } from '@/lib/seo';

// The site is a static export, so this must resolve at build time.
export const dynamic = 'force-static';

// Next 15 writes `url` into <loc> verbatim, so a "&" in site.url would make the file invalid XML.
// Escaping happens here, at the serialisation boundary; the canonical URL itself is untouched.
// If a future Next escapes this itself, drop this to avoid double-escaping.
const xmlSafe = (url: string) =>
  url.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&apos;');

export default function sitemap(): MetadataRoute.Sitemap {
  // No `lastModified`: the generator does not track per-page edit dates, and a made-up
  // date teaches crawlers to ignore the field.
  return getAllSlugs()
    .map(slug => pageUrl(slug))
    .filter((url): url is string => !!url)
    .map(url => ({ url: xmlSafe(url) }));
}
