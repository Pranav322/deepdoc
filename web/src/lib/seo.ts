// Structured data and shared SEO constants. Pure functions, no I/O, so it is safe in
// both prerendered and server-rendered routes. Every fact here must be true of the
// product today; do not add ratings, reviews or social handles we do not have.
import pyproject from "../../../pyproject.toml?raw";
import { GITHUB, PYPI } from "./nav";

export const SITE = "https://deepdoc.tech";
export const SITE_NAME = "DeepDoc";

/** Read from pyproject.toml so the marketing JSON-LD can never drift from the release. */
export const VERSION = pyproject.match(/^version\s*=\s*"([^"]+)"/m)?.[1] ?? "";

// The hero headline is the brand line; the <title> carries the words people search for.
export const DEFAULT_TITLE = "DeepDoc: source-available documentation generator for code";
// Kept under ~160 characters so it survives SERP truncation.
export const DEFAULT_DESCRIPTION =
  "Generate a docs site from your repository, with a chatbot that cites real files. DeepDoc then regenerates only the pages your commits touch.";
export const DEFAULT_IMAGE = "/og.jpg";
export const DEFAULT_IMAGE_ALT =
  "DeepDoc: documentation that keeps pace with your codebase, over a field of orange pixels.";

export const VIDEO = {
  src: "/demo.mp4",
  poster: "/demo-poster.jpg",
  // 42.56s, see web/public/demo.mp4; update with the video.
  duration: "PT42S",
  uploadDate: "2026-11-13",
};

const abs = (path: string) => new URL(path, SITE).toString();

export const ids = {
  site: `${SITE}/#website`,
  org: `${SITE}/#organization`,
  software: `${SITE}/#software`,
};

export function organization() {
  return {
    "@type": "Organization",
    "@id": ids.org,
    name: SITE_NAME,
    url: SITE,
    sameAs: [GITHUB, PYPI],
  };
}

export function webSite() {
  return {
    "@type": "WebSite",
    "@id": ids.site,
    url: SITE,
    name: SITE_NAME,
    description: DEFAULT_DESCRIPTION,
    inLanguage: "en",
    publisher: { "@id": ids.org },
  };
}

export function softwareApplication() {
  return {
    "@type": "SoftwareApplication",
    "@id": ids.software,
    name: SITE_NAME,
    url: SITE,
    description: DEFAULT_DESCRIPTION,
    applicationCategory: "DeveloperApplication",
    applicationSubCategory: "Documentation generator",
    operatingSystem: "macOS, Linux, Windows",
    softwareVersion: VERSION,
    softwareRequirements: "Python 3.10 or newer",
    license: `${GITHUB}/blob/main/LICENSE`,
    isAccessibleForFree: true,
    downloadUrl: PYPI,
    installUrl: PYPI,
    sameAs: [GITHUB, PYPI],
    offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
    publisher: { "@id": ids.org },
    featureList: [
      "Generates a documentation site from a code repository",
      "Embedded chatbot that answers with citations to real source files",
      "Incremental updates that regenerate only the pages a commit touches",
      "Detects routes for Django, FastAPI, Falcon, Express, Fastify, NestJS, Next.js App Router, Laravel and Go",
      "Bring your own model provider",
    ],
  };
}

export function videoObject() {
  return {
    "@type": "VideoObject",
    name: "DeepDoc generating a documentation site from a real repository",
    description:
      "A real deepdoc generate run on the youtube-notes repository, followed by the documentation site it produced. 42 seconds, no narration.",
    thumbnailUrl: abs(VIDEO.poster),
    contentUrl: abs(VIDEO.src),
    uploadDate: VIDEO.uploadDate,
    duration: VIDEO.duration,
    inLanguage: "en",
    publisher: { "@id": ids.org },
  };
}

export function homeGraph() {
  return {
    "@context": "https://schema.org",
    "@graph": [organization(), webSite(), softwareApplication(), videoObject()],
  };
}

export interface Crumb {
  name: string;
  path: string;
}

export function breadcrumbs(items: Crumb[]) {
  return {
    "@type": "BreadcrumbList",
    itemListElement: items.map((c, i) => ({
      "@type": "ListItem",
      position: i + 1,
      name: c.name,
      item: abs(c.path),
    })),
  };
}

export function techArticle(a: { title: string; description: string; path: string; image: string; modified?: string }) {
  return {
    "@type": "TechArticle",
    headline: a.title,
    description: a.description,
    url: abs(a.path),
    mainEntityOfPage: abs(a.path),
    image: abs(a.image),
    inLanguage: "en",
    author: { "@id": ids.org },
    publisher: { "@id": ids.org },
    isPartOf: { "@id": ids.site },
    ...(a.modified ? { dateModified: a.modified } : {}),
  };
}

export function docsGraph(a: Parameters<typeof techArticle>[0], crumbs: Crumb[]) {
  return {
    "@context": "https://schema.org",
    "@graph": [organization(), techArticle(a), breadcrumbs(crumbs)],
  };
}
