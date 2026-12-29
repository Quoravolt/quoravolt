// Renders the film with Chrome and ffmpeg.
//   node render.mjs --out film.mp4 [--tall] [--bare] [--from 0 --to 40] [--fps 60] [--scale 1] [--samples 8] [--jobs 3] [--sound sound.wav] [--crf 20]
//   node render.mjs --out sheet.png --times 1,2,3 [--cols 4] [--scale .33]
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const arg = (name, other) => { const i = process.argv.indexOf(`--${name}`); return i < 0 ? other : process.argv[i + 1]; };
const flag = (name) => process.argv.includes(`--${name}`);
const chrome = process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", ffmpeg = process.env.FFMPEG ?? "ffmpeg";
const out = arg("out"), tall = flag("tall"), scale = +arg("scale", 1), fps = +arg("fps", 60), from = +arg("from", 0), to = +arg("to", 40), times = arg("times")?.split(",").map(Number);
const even = (n) => Math.round(n / 2) * 2, W = even((tall ? 1080 : 1920) * scale), H = even((tall ? 1350 : 1080) * scale);
const work = mkdtempSync(join(tmpdir(), "quoravolt-film-"));
const run = (args) => { const p = spawn(ffmpeg, ["-y", "-loglevel", "error", ...args], { stdio: ["pipe", "inherit", "inherit"] }); p.done = new Promise((ok, no) => p.on("close", (code) => (code ? no(new Error(`ffmpeg ${code}`)) : ok()))); return p; };
const raw = ["-f", "rawvideo", "-pix_fmt", "rgba", "-s", `${W}x${H}`, "-r", `${fps}`, "-i", "-"];

const frames = times ?? Array.from({ length: Math.round((to - from) * fps) }, (_, i) => from + i / fps);
const jobs = times ? 1 : Math.min(+arg("jobs", 3), frames.length), parts = [];
for (let i = 0; i < jobs; i++) {
  const list = frames.slice(Math.floor(i * frames.length / jobs), Math.floor((i + 1) * frames.length / jobs)), file = join(work, `${i}.mkv`);
  const cols = +arg("cols", 4);
  parts.push({ list, file, enc: times ? run([...raw, "-vf", `vflip,tile=${cols}x${Math.ceil(list.length / cols)}:padding=4:color=gray`, "-frames:v", "1", out]) : run([...raw, "-vf", "vflip", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "6", "-pix_fmt", "yuv444p", file]) });
}

let finish, fail; const all = new Promise((ok, no) => { finish = ok; fail = no; }); let left = jobs, made = 0, seen = Date.now();
const stall = setInterval(() => { if (Date.now() - seen > 60_000) fail(new Error("No picture for a minute. Run one render at a time and try again.")); }, 5000);
const server = createServer(async (request, response) => {
  const url = new URL(request.url, "http://x");
  if (request.method === "POST") {
    const chunks = []; for await (const chunk of request) chunks.push(chunk);
    const body = Buffer.concat(chunks), part = parts[+url.searchParams.get("job")];
    if (url.pathname === "/error") { response.end(); return fail(new Error(body.toString())); }
    if (url.pathname === "/frame") { if (!part.enc.stdin.write(body)) await new Promise((ok) => part.enc.stdin.once("drain", ok)); seen = Date.now(); if (++made % 300 === 0) console.log(`${made}/${frames.length}`); }
    if (url.pathname === "/end") { part.enc.stdin.end(); if (!--left) finish(); }
    return response.end();
  }
  if (url.pathname === "/job") return response.end(JSON.stringify({ W, H, fps, tall, bare: flag("bare"), samples: +arg("samples", 8), k: (tall ? .82 : 1) * scale, times: parts[+url.searchParams.get("job")].list }));
  const file = url.pathname.startsWith("/fonts/") ? new URL(`../public${url.pathname}`, import.meta.url) : new URL(`.${url.pathname}`, import.meta.url);
  if (!existsSync(file)) { response.statusCode = 404; return response.end(); }
  response.setHeader("Content-Type", url.pathname.endsWith(".js") ? "text/javascript" : url.pathname.endsWith(".html") ? "text/html" : "application/octet-stream");
  response.end(readFileSync(file));
}).listen(0, "127.0.0.1");
await new Promise((ok) => server.once("listening", ok));

const browsers = parts.map((_, i) => spawn(chrome, ["--headless=new", `--user-data-dir=${join(work, `chrome${i}`)}`, "--no-first-run", "--mute-audio", "--use-angle=d3d11", "--force_high_performance_gpu", "--ignore-gpu-blocklist", "--disable-background-timer-throttling", "--disable-renderer-backgrounding", `http://127.0.0.1:${server.address().port}/film.html?job=${i}`], { stdio: "ignore" }));
const start = Date.now();
try {
  await all; clearInterval(stall); await Promise.all(parts.map((part) => part.enc.done));
  if (!times) {
    const list = join(work, "list.txt"); writeFileSync(list, parts.map((part) => `file '${part.file.replaceAll("\\", "/")}'`).join("\n"));
    const sound = arg("sound");
    await run(["-f", "concat", "-safe", "0", "-i", list, ...(sound ? ["-i", sound, "-c:a", "aac", "-b:a", "160k", "-shortest"] : []), "-c:v", "libx264", "-preset", "slow", "-crf", arg("crf", "20"), "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-movflags", "+faststart", out]).done;
  }
  console.log(`${out}: ${frames.length} frames in ${Math.round((Date.now() - start) / 1000)}s`);
} catch (error) { console.error(error.message); process.exitCode = 1; }
finally { clearInterval(stall); browsers.forEach((b) => b.kill()); server.close(); server.closeAllConnections(); await new Promise((ok) => setTimeout(ok, 700)); try { rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 }); } catch {} process.exit(); }
