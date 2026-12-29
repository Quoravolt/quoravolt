// Cloudflare runs this before each deploy. It stops a page with unfilled <mark>[blanks]</mark> from going live.
import { readFileSync, readdirSync } from "node:fs";

const folder = new URL("public/", import.meta.url);
const blanks = readdirSync(folder).filter((name) => name.endsWith(".html")).flatMap((name) =>
  [...readFileSync(new URL(name, folder), "utf8").matchAll(/<mark>(.*?)<\/mark>/gs)].map((found) => `public/${name}: ${found[1]}`));
if (blanks.length) {
  console.error(`Not ready to publish. Fill these in first:\n${blanks.join("\n")}`);
  process.exit(1);
}
console.log("Ready to publish.");
