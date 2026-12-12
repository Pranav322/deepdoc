import type { MetadataRoute } from 'next';
import { getAllSlugs } from '@/lib/docs';
import { pageUrl } from '@/lib/seo';

// The site is a static export, so this must resolve at build time.
export const dynamic = 'force-static';

export default function sitemap(): MetadataRoute.Sitemap {
  // No `lastModified`: the generator does not track per-page edit dates, and a made-up
  // date teaches crawlers to ignore the field.
  return getAllSlugs()
    .map(slug => pageUrl(slug))
    .filter((url): url is string => !!url)
    .map(url => ({ url }));
}
