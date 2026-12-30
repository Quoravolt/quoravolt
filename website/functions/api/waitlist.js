// POST /api/waitlist   {email, website, policy} joins and returns a token.
// PUT  /api/waitlist   {token, tools, fear}     adds the optional answers, once.
// GET  /api/waitlist   returns how many people joined before today, for the home page. A daily check also calls it, so the free project is not paused.
// Saves to the waitlist table in Supabase, set up with schema.sql.
// Needs SUPABASE_URL and SUPABASE_SECRET_KEY. The key opens the whole database, so it stays here on the server.

const TOOLS = ["Claude Code", "Cursor", "Codex", "GitHub Copilot", "MCP servers", "Our own agents", "Something else"];
const EMAIL = /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>".]{2,}$/;
const MAX_BODY = 10_000;

const reply = (status, body) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });

// Requiring JSON also stops other websites from posting here through a visitor's browser.
async function read(request) {
  if (!(request.headers.get("Content-Type") ?? "").startsWith("application/json")) return null;
  if (Number(request.headers.get("Content-Length")) > MAX_BODY) return null;
  const raw = await request.text();
  if (raw.length > MAX_BODY) return null;
  try {
    const body = JSON.parse(raw);
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

async function supabase(env, method, query, row, prefer) {
  const key = env.SUPABASE_SECRET_KEY;
  const headers = { apikey: key, "Content-Type": "application/json", Prefer: prefer };
  if (key.startsWith("eyJ")) headers.Authorization = `Bearer ${key}`; // Only the older service_role keys need this.
  const response = await fetch(`${env.SUPABASE_URL.replace(/\/+$/, "")}/rest/v1/waitlist?${query}`, { method, headers, body: JSON.stringify(row), signal: AbortSignal.timeout(8000) });
  if (!response.ok) throw new Error(`Supabase answered ${response.status}`); // Its reply can repeat the email, so it is not logged.
  return response;
}

const text = (value) => (typeof value === "string" ? value.trim() : "");

export async function onRequestGet({ env }) {
  let count;
  try {
    // Today's signups are left out, so nobody can test an email by joining with it and watching the number.
    const today = new Date().toISOString().slice(0, 10);
    const response = await supabase(env, "HEAD", `select=joined_at&joined_at=lt.${today}T00:00:00Z&limit=1`, undefined, "count=exact"); // HEAD: no rows come back, only their number.
    const total = response.headers.get("Content-Range")?.match(/\/(\d+)$/); // Such as 0-0/42.
    if (!total) throw new Error("Supabase sent no count");
    count = Number(total[1]);
  } catch (error) {
    console.error("waitlist: database check failed", error?.message);
    return reply(503, { ok: false });
  }
  return reply(200, { ok: true, count });
}

export async function onRequestPost({ request, env }) {
  const body = await read(request);
  if (!body) return reply(400, { error: "That did not arrive in one piece. Try again." });

  const token = crypto.randomUUID();
  if (text(body.website)) return reply(200, { token }); // Only bots fill this in. Let them think it worked.

  const email = text(body.email).toLowerCase();
  if (email.length > 254 || !EMAIL.test(email)) return reply(400, { error: "Enter a full email address, like name@company.com." });

  try {
    // A repeat changes nothing and looks the same, so nobody can test who has signed up.
    await supabase(env, "POST", "on_conflict=email", { email, token, policy_version: text(body.policy).slice(0, 40) }, "resolution=ignore-duplicates,return=minimal");
  } catch (error) {
    console.error("waitlist: could not save", error?.message); // Never the email itself.
    return reply(503, { error: "Your email was not saved. Try again in a minute." });
  }
  return reply(200, { token });
}

export async function onRequestPut({ request, env }) {
  const body = await read(request);
  if (!body || !text(body.token)) return reply(400, { error: "That did not arrive in one piece. Try again." });

  const picked = Array.isArray(body.tools) ? body.tools : [];
  const tools = TOOLS.filter((tool) => picked.includes(tool)).join(", ");
  const fear = text(body.fear);
  if (fear.length > 1000) return reply(400, { error: "Keep your answer under 1,000 characters." });

  try {
    await supabase(env, "PATCH", `token=eq.${encodeURIComponent(text(body.token))}&tools=is.null`, { tools, fear }, "return=minimal");
  } catch (error) {
    console.error("waitlist: could not save answers", error?.message);
    return reply(503, { error: "Your answers were not saved. Try again in a minute." });
  }
  return reply(200, { saved: true });
}
