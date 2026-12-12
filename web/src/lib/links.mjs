// Cloudflare Pages serves prerendered pages at /path/ and answers /path with a 308.
// Every internal link therefore uses the slash form, so a click is one request, not two,
// and crawlers never see a redirect between our own pages.

/** "/docs/quickstart#x" -> "/docs/quickstart/#x". Leaves externals, files and "/" alone. */
export function slashed(href) {
  if (typeof href !== "string" || !href.startsWith("/") || href.startsWith("//")) return href;
  const m = href.match(/^([^?#]*)(.*)$/);
  const [, path, rest] = m;
  if (path.endsWith("/") || /\.[a-z0-9]+$/i.test(path)) return href;
  // Only prerendered marketing/docs routes are slash-served; the hosted app has its own.
  if (!/^\/(docs|changelog)(\/|$)/.test(path)) return href;
  return `${path}/${rest}`;
}

/** rehype plugin: apply slashed() to every <a href> in Markdown and MDX bodies. */
export function rehypeSlashLinks() {
  const walk = (node) => {
    if (node.type === "element" && node.tagName === "a" && node.properties?.href) {
      node.properties.href = slashed(node.properties.href);
    }
    node.children?.forEach(walk);
  };
  return (tree) => walk(tree);
}
