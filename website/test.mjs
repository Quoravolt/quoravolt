// Run with Node 22.13 or newer: node --test website/test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";

const file = (path) => readFileSync(new URL(path, import.meta.url));
const api = await import(`data:text/javascript;base64,${file("functions/api/waitlist.js").toString("base64")}`);

function database() {
  const db = new DatabaseSync(":memory:");
  db.exec(file("schema.sql").toString());
  const DB = { prepare: (sql) => ({ bind: (...values) => ({ run: async () => db.prepare(sql).run(...values) }) }) };
  return { DB, rows: () => db.prepare("SELECT email, tools, fear, policy_version FROM waitlist").all().map((row) => ({ ...row })) };
}

async function send(DB, method, body, type = "application/json") {
  const request = new Request("https://example.com/api/waitlist", { method, headers: { "Content-Type": type }, body: typeof body === "string" ? body : JSON.stringify(body) });
  const response = await (method === "POST" ? api.onRequestPost : api.onRequestPut)({ request, env: { DB } });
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

test("says so when saving fails", async () => {
  assert.equal((await send(undefined, "POST", { email: "a@b.com" }))[0], 503);
  assert.equal((await send(undefined, "PUT", { token: "t" }))[0], 503);
});
