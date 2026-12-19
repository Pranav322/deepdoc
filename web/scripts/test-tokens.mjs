// Guards src/styles/tokens.css, the one palette for deepdoc.tech, /docs and the
// hosted app (which keeps a copy and inlines it into a JavaScript template
// literal, so the file must stay safe to embed).
//
//   npm run test:tokens
import { readFileSync } from "node:fs";
import assert from "node:assert";

const tokens = readFileSync(new URL("../src/styles/tokens.css", import.meta.url), "utf8");
const site = readFileSync(new URL("../src/styles/site.css", import.meta.url), "utf8");
let passed = 0;
const ok = (cond, msg) => { assert.ok(cond, msg); passed++; };

ok(/@import\s+"\.\/tokens\.css"/.test(site), "site.css must import tokens.css");

const names = (block) => new Set([...block.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
const dark = tokens.slice(tokens.indexOf(":root {"), tokens.indexOf('html[data-theme="light"]'));
const light = tokens.slice(tokens.indexOf('html[data-theme="light"]'), tokens.indexOf("/* Film grain"));
for (const n of ["--surface", "--ink", "--ink-muted", "--card", "--solid", "--grid", "--danger", "--accent"]) {
  ok(names(dark).has(n), `dark theme lacks ${n}`);
  ok(names(light).has(n), `light theme lacks ${n}`);
}
for (const bad of ["`", "${", "\\"]) ok(!tokens.includes(bad), `tokens.css must not contain ${bad}`);
for (const [name, src] of [["tokens.css", tokens], ["site.css", site]]) {
  ok(!/#c2ff4d|194,\s*255,\s*77|--glow-/i.test(src), `${name} brings back the rejected lime #C2FF4D`);
}
console.log(`tokens: ${passed} checks passed`);
