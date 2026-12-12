export const prerender = true;
import type { APIRoute, GetStaticPaths } from "astro";
import { getCollection } from "astro:content";
import { docsSections } from "../../lib/nav";
import { renderCard } from "../../lib/ogcard";
import { ogPathForDoc } from "../../lib/og";

export const getStaticPaths = (async () => {
  const entries = await getCollection("docs");
  return entries.map((e) => ({
    params: { slug: ogPathForDoc(e.id).replace(/^\/og\//, "").replace(/\.jpg$/, "") },
    props: {
      title: e.id === "index" ? "DeepDoc documentation" : e.data.title,
      eyebrow: docsSections.find((s) => s.pages.includes(e.id))?.title ?? "Docs",
      seed: e.id,
    },
  }));
}) satisfies GetStaticPaths;

export const GET: APIRoute = async ({ props }) => {
  const jpg = await renderCard(props as { title: string; eyebrow: string; seed: string });
  return new Response(new Uint8Array(jpg), { headers: { "Content-Type": "image/jpeg" } });
};
