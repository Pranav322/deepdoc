// Social cards (1200x630) drawn at build time, in the same ink-and-paper language as
// public/og.jpg: charcoal, one vermilion accent, a sparse pixel field. Only ever imported by
// prerendered endpoints; sharp is loaded lazily because it cannot run in the Pages worker.
const W = 1200, H = 630, CELL = 18;
const INK = "#ECEAE3", SURFACE = "#0D0D0C", ACCENT = "#FF5A2B";
const PALETTE = ["#D9360B", "#FF5A2B", "#FF8548", "#FFB27A", "#ECEAE3"];

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

/** Greedy word wrap on character count; the card font is proportional, so this is approximate by design. */
function wrap(text: string, max: number, maxLines: number): string[] {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(/\s+/)) {
    if (line && (line + " " + word).length > max) {
      lines.push(line);
      line = word;
    } else line = line ? line + " " + word : word;
  }
  if (line) lines.push(line);
  if (lines.length > maxLines) {
    const kept = lines.slice(0, maxLines);
    kept[maxLines - 1] = kept[maxLines - 1].replace(/[\s,.;:]*$/, "") + "…";
    return kept;
  }
  return lines;
}

export async function renderCard(opts: { eyebrow: string; title: string; seed: string }): Promise<Buffer> {
  let seed = hash(opts.seed) || 1;
  const rnd = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
  const cols = Math.ceil(W / CELL), rows = Math.ceil(H / CELL);
  let rects = "";
  for (let y = 0; y < rows; y++) {
    for (let x = 0; x < cols; x++) {
      const weight = (x / cols) * 0.55 + (y / rows) * 0.45;
      if (rnd() > weight * weight * 0.55) continue;
      const c = PALETTE[Math.floor(rnd() * PALETTE.length)];
      rects += `<rect x="${x * CELL + 1}" y="${y * CELL + 1}" width="${CELL - 2}" height="${CELL - 2}" fill="${c}" opacity="${(0.35 + rnd() * 0.6).toFixed(2)}"/>`;
    }
  }
  const lines = wrap(opts.title, 24, 3);
  const size = lines.length > 2 ? 62 : 72;
  const titleSvg = lines
    .map((l, i) => `<text x="72" y="${262 + i * (size + 10)}" font-family="Helvetica, Arial, sans-serif" font-size="${size}" font-weight="700" fill="${INK}" letter-spacing="-2.2">${esc(l)}</text>`)
    .join("");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
  <rect width="${W}" height="${H}" fill="${SURFACE}"/>
  <defs><linearGradient id="fade" x1="0" y1="0" x2="1" y2="0.6"><stop offset="0.45" stop-color="${SURFACE}"/><stop offset="0.85" stop-color="${SURFACE}" stop-opacity="0"/></linearGradient></defs>
  ${rects}
  <rect width="${W}" height="${H}" fill="url(#fade)"/>
  <g transform="translate(72 70)">
    <path d="M14 9 H24 A15 15 0 0 1 24 39 H14 Z M20 15 H24 A9 9 0 0 1 24 33 H20 Z" fill="${ACCENT}" fill-rule="evenodd" transform="scale(1.25)"/>
    <text x="64" y="40" font-family="Helvetica, Arial, sans-serif" font-size="34" font-weight="700" fill="${INK}" letter-spacing="-0.5">eepDoc</text>
  </g>
  <text x="72" y="176" font-family="Menlo, Courier, monospace" font-size="22" fill="${ACCENT}" letter-spacing="2">${esc(opts.eyebrow.toUpperCase())}</text>
  ${titleSvg}
  <text x="72" y="${H - 52}" font-family="Menlo, Courier, monospace" font-size="22" fill="${INK}" opacity="0.55">deepdoc.tech</text>
</svg>`;
  const { default: sharp } = await import("sharp");
  return sharp(Buffer.from(svg)).jpeg({ quality: 82, mozjpeg: true }).toBuffer();
}
