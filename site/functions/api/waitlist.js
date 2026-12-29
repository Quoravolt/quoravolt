// Saves one waitlist answer. Cloudflare Pages runs this for POST /api/waitlist.
// Needs a D1 database bound as DB, set up with ../../schema.sql.

const TOOLS = ["Claude Code", "Cursor", "Codex", "GitHub Copilot", "MCP servers", "Our own agents", "Something else"];
const EMAIL = /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>".]{2,}$/;

const answer = (status, body) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });

export async function onRequestPost({ request, env }) {
  if (Number(request.headers.get("Content-Length")) > 20000) return answer(413, { error: "That is too long. Shorten your answer." });
  let form;
  try {
    form = await request.formData();
  } catch {
    return answer(400, { error: "The form did not arrive in one piece. Try again." });
  }
  const text = (name) => String(form.get(name) ?? "").trim();
  if (text("website")) return answer(200, { joined: true }); // Only bots fill this in. Let them think it worked.

  const email = text("email").toLowerCase();
  const fear = text("fear");
  const tools = TOOLS.filter((tool) => form.getAll("tools").includes(tool));
  if (email.length > 254 || !EMAIL.test(email)) return answer(400, { error: "Enter a full email address, like name@company.com." });
  if (!fear) return answer(400, { error: "Tell us your #1 fear. A few words are enough." });
  if (fear.length > 1000) return answer(400, { error: "Keep your #1 fear under 1,000 characters." });

  try {
    // A repeat changes nothing and gets the same reply, so nobody can test who has signed up or overwrite them.
    await env.DB.prepare("INSERT INTO waitlist (email, tools, fear) VALUES (?, ?, ?) ON CONFLICT (email) DO NOTHING")
      .bind(email, tools.join(", "), fear).run();
  } catch (error) {
    console.error("waitlist: could not save", error?.message); // Never the answers themselves.
    return answer(503, { error: "Your answers were not saved. Try again in a minute." });
  }
  return answer(200, { joined: true });
}
