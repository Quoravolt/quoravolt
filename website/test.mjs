// Run with Node 22.13 or newer: node --test website/test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";

const file = (path) => readFileSync(new URL(path, import.meta.url));
const api = await import(`data:text/javascript;base64,${file("functions/api/waitlist.js").toString("base64")}`);

// A stand-in for Supabase that understands the requests the function makes.
const KEY = "sb_secret_test";
function database() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE waitlist (email TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, tools TEXT, fear TEXT, policy_version TEXT NOT NULL, joined_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ')))");
  globalThis.fetch = async (address, { method, headers, body }) => {
    const url = new URL(address), row = body && JSON.parse(body);
    assert.equal(url.origin + url.pathname, "https://project.supabase.co/rest/v1/waitlist");
    if (headers.apikey !== KEY) return new Response("{}", { status: 401 });
    if (method === "HEAD") {
      assert.equal(headers.Prefer, "count=exact");
      const { n } = db.prepare("SELECT COUNT(*) AS n FROM waitlist WHERE joined_at < ?").get(url.searchParams.get("joined_at").replace(/^lt\./, ""));
      return new Response(null, { status: n > 1 ? 206 : 200, headers: { "Content-Range": n ? `0-0/${n}` : "*/0" } });
    }
    if (method === "POST") {
      assert.equal(url.searchParams.get("on_conflict"), "email");
      assert.match(headers.Prefer, /resolution=ignore-duplicates/);
      db.prepare("INSERT INTO waitlist (email, token, policy_version) VALUES (?, ?, ?) ON CONFLICT (email) DO NOTHING").run(row.email, row.token, row.policy_version);
    } else {
      assert.equal(method, "PATCH");
      assert.equal(url.searchParams.get("tools"), "is.null");
      assert.deepEqual([...url.searchParams.keys()], ["token", "tools"]);
      db.prepare("UPDATE waitlist SET tools = ?, fear = ? WHERE token = ? AND tools IS NULL").run(row.tools, row.fear, url.searchParams.get("token").replace(/^eq\./, ""));
    }
    return new Response(null, { status: method === "POST" ? 201 : 204 });
  };
  return { db, DB: { SUPABASE_URL: "https://project.supabase.co/", SUPABASE_SECRET_KEY: KEY }, rows: () => db.prepare("SELECT email, tools, fear, policy_version FROM waitlist").all().map((row) => ({ ...row })) };
}

async function send(env, method, body, type = "application/json") {
  const request = new Request("https://example.com/api/waitlist", { method, headers: { "Content-Type": type }, body: typeof body === "string" ? body : JSON.stringify(body) });
  const response = await (method === "POST" ? api.onRequestPost : api.onRequestPut)({ request, env });
  return [response.status, await response.json()];
}

test("joins, then adds the optional answers once", async () => {
  const { DB, rows } = database();
  const [status, { token }] = await send(DB, "POST", { email: " Ada@Example.com ", policy: "v1" });
  assert.equal(status, 200);
  assert.deepEqual(rows(), [{ email: "ada@example.com", tools: null, fear: null, policy_version: "v1" }]);
  assert.deepEqual(await send(DB, "PUT", { token, tools: ["Cursor", "Claude Code", "<made up>"], fear: "A dropped table" }), [200, { saved: true }]);
  await send(DB, "PUT", { token, tools: [], fear: "changed" });
  assert.equal(rows()[0].tools, "Claude Code, Cursor");
  assert.equal(rows()[0].fear, "A dropped table");
});

test("a repeat looks the same, changes nothing and cannot edit the first answer", async () => {
  const { DB, rows } = database();
  const first = await send(DB, "POST", { email: "ada@example.com" });
  const second = await send(DB, "POST", { email: "ada@example.com" });
  assert.equal(second[0], first[0]);
  assert.deepEqual(Object.keys(second[1]), Object.keys(first[1]));
  await send(DB, "PUT", { token: second[1].token, tools: ["Cursor"], fear: "not mine" });
  assert.deepEqual(rows().map((row) => row.fear), [null]);
});

test("refuses bad input and saves nothing", async () => {
  const { DB, rows } = database();
  for (const body of [{}, { email: "ada" }, { email: 5 }, { email: "a b@c.com" }, { email: `${"x".repeat(250)}@b.com` }, "not json", "null", "[]", "x".repeat(10_001)])
    assert.equal((await send(DB, "POST", body))[0], 400);
  assert.equal((await send(DB, "POST", { email: "a@b.com" }, "text/plain"))[0], 400);
  assert.equal((await send(DB, "PUT", { fear: "x" }))[0], 400);
  assert.equal((await send(DB, "PUT", { token: "t", fear: "x".repeat(1001) }))[0], 400);
  assert.deepEqual(rows(), []);
});

test("quietly drops bots", async () => {
  const { DB, rows } = database();
  assert.equal((await send(DB, "POST", { email: "a@b.com", website: "spam" }))[0], 200);
  assert.deepEqual(rows(), []);
});

test("a token cannot reach other rows", async () => {
  const { DB, rows } = database();
  await send(DB, "POST", { email: "a@b.com" });
  await send(DB, "PUT", { token: "x&email=eq.a@b.com", tools: ["Cursor"], fear: "x" });
  assert.equal(rows()[0].fear, null);
});

test("says so when saving fails", async () => {
  const { DB } = database();
  for (const env of [{}, { ...DB, SUPABASE_SECRET_KEY: "wrong" }]) {
    assert.equal((await send(env, "POST", { email: "a@b.com" }))[0], 503);
    assert.equal((await send(env, "PUT", { token: "t" }))[0], 503);
  }
});

test("gives the number who joined before today, and says when the database does not answer", async () => {
  const { DB, db } = database();
  for (const email of ["a@b.com", "c@d.com", "e@f.com"]) await send(DB, "POST", { email });
  const check = async (env) => { const response = await api.onRequestGet({ env }); return [response.status, await response.json()]; };
  assert.deepEqual(await check(DB), [200, { ok: true, count: 0 }]);
  db.exec("UPDATE waitlist SET joined_at = '2026-01-01T00:00:00Z' WHERE email != 'e@f.com'");
  assert.deepEqual(await check(DB), [200, { ok: true, count: 2 }]);
  assert.deepEqual(await check({}), [503, { ok: false }]);
  assert.deepEqual(await check({ ...DB, SUPABASE_SECRET_KEY: "wrong" }), [503, { ok: false }]);
});
