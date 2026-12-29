const form = document.querySelector("form");
const button = form.querySelector("button");
const status = form.querySelector(".status");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  button.disabled = true;
  button.textContent = "Joining...";
  status.textContent = "";
  let problem = "Could not reach the server. Check your connection and try again.";
  try {
    const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
    if (response.ok && (await response.json()).joined) {
      const joined = document.querySelector(".joined");
      form.hidden = true;
      joined.hidden = false;
      joined.focus();
      return;
    }
    problem = (await response.json().catch(() => ({}))).error || "Your answers were not saved. Try again in a minute.";
  } catch {}
  status.textContent = problem;
  button.disabled = false;
  button.textContent = "Join the waitlist";
});
