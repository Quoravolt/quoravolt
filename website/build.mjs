// node build.mjs            builds dist/ for publishing. Stops if the details have gaps.
// The details come from details.json, or from the SITE_DETAILS setting when that file is not there.
// node build.mjs --preview  builds anyway and highlights the gaps.
import { createHash } from "node:crypto";
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";

const here = (path) => new URL(path, import.meta.url);
const preview = process.argv.includes("--preview");
const source = existsSync(here("details.json")) ? readFileSync(here("details.json"), "utf8") : process.env.SITE_DETAILS;
if (!source) {
  console.error("Not built. Add website/details.json, or put its contents in a SITE_DETAILS setting.");
  process.exit(1);
}
const details = JSON.parse(source);
const gaps = Object.keys(details).filter((key) => !details[key].trim());
if (gaps.length && !preview) {
  console.error(`Not built. Fill these in the site details first: ${gaps.join(", ")}`);
  process.exit(1);
}

const escape = (value) => value.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const LABELS = { operator: "your legal name", address: "your postal address", email: "your contact email", country: "your country", courts: "your city" };
const values = Object.fromEntries(Object.entries(details).map(([key, value]) => [key, value.trim() ? escape(value) : `<mark>[${LABELS[key] ?? key}]</mark>`]));
values.emailLink = details.email ? `<a href="mailto:${values.email}">${values.email}</a>` : values.email;
const fill = (html) => html.replace(/\{\{(\w+)\}\}/g, (_, key) => {
  if (!(key in values)) throw new Error(`Unknown detail: ${key}`);
  return values[key];
});

// Browsers keep old copies of these files for hours, so their address changes whenever their contents do.
const version = (path) => `${path}?v=${createHash("sha256").update(readFileSync(here(`public${path}`))).digest("hex").slice(0, 10)}`;
const layout = readFileSync(here("layout.html"), "utf8").replace(/\/(style\.css|main\.js)(?=")/g, version);
rmSync(here("dist"), { recursive: true, force: true });
mkdirSync(here("dist"));
cpSync(here("public"), here("dist"), { recursive: true });

for (const name of readdirSync(here("pages"))) {
  // Each page starts with: <!-- title | description | body class -->
  const page = readFileSync(here(`pages/${name}`), "utf8");
  const [, title, description, kind] = page.match(/^<!-- (.+?) \| (.+?) \| (\w+) -->/);
  const path = name === "index.html" ? "/" : `/${name.replace(".html", "")}`;
  const html = layout.replace("[[content]]", () => page.slice(page.indexOf("-->") + 3).trim())
    .replaceAll("[[title]]", title).replaceAll("[[description]]", description).replaceAll("[[kind]]", kind).replaceAll("[[path]]", path);
  writeFileSync(here(`dist/${name}`), fill(html));
}
console.log(gaps.length ? `Preview built in website/dist. Still missing: ${gaps.join(", ")}` : "Built website/dist.");
