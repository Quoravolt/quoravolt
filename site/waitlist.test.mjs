// Run with Node 22.13 or newer: node --test site/waitlist.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";

// Loaded this way because Cloudflare wants a .js file, and this folder has no package.json.
const source = readFileSync(new URL("functions/api/waitlist.js", import.meta.url));
const { onRequestPost } = await import(`data:text/javascript;base64,${source.toString("base64")}`);

function database() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("schema.sql", import.meta.url), "utf8"));
  const DB = { prepare: (sql) => ({ bind: (...values) => ({ run: async () => db.prepare(sql).run(...values) }) }) };
  return { DB, rows: () => db.prepare("SELECT email, tools, fear FROM waitlist").all().map((row) => ({ ...row })) };
}

async function send(DB, fields) {
  const body = new FormData();
  for (const [name, value] of fields) body.append(name, value);
  const response = await onRequestPost({ request: new Request("https://example.com/api/waitlist", { method: "POST", body }), env: { DB } });
  return [response.status, await response.json()];
}

const GOOD = [["email", " Ada@Example.com "], ["tools", "Cursor"], ["tools", "Claude Code"], ["tools", "<made up>"], ["fear", "A dropped table"]];

test("saves an answer, and only tools from the list", async () => {
  const { DB, rows } = database();
  assert.deepEqual(await send(DB, GOOD), [200, { joined: true }]);
  assert.deepEqual(rows(), [{ email: "ada@example.com", tools: "Claude Code, Cursor", fear: "A dropped table" }]);
});

test("a repeat gets the same reply and changes nothing", async () => {
  const { DB, rows } = database();
  await send(DB, GOOD);
  assert.deepEqual(await send(DB, [["email", "ada@example.com"], ["fear", "Something new"]]), [200, { joined: true }]);
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].fear, "A dropped table");
});

test("refuses bad answers and saves nothing", async () => {
  const { DB, rows } = database();
  for (const fields of [[], [["email", "ada"], ["fear", "x"]], [["email", "a@b.com"], ["fear", " "]], [["email", "a@b.com"], ["fear", "x".repeat(1001)]]]) {
    const [status, body] = await send(DB, fields);
    assert.equal(status, 400);
    assert.ok(body.error);
  }
  assert.deepEqual(rows(), []);
});

test("quietly drops bots", async () => {
  const { DB, rows } = database();
  assert.deepEqual(await send(DB, [...GOOD, ["website", "spam"]]), [200, { joined: true }]);
  assert.deepEqual(rows(), []);
});

test("says so when saving fails", async () => {
  const [status, body] = await send(undefined, GOOD);
  assert.equal(status, 503);
  assert.match(body.error, /not saved/);
});
