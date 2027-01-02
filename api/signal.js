const crypto = require("crypto");
const hash = v => crypto.createHash("sha256").update(String(v)).digest();

// Changes the demo bot's recovery signal by running the "Set recovery signal" workflow.
module.exports = async function handler(req, res) {
  const reply = (status, body) => {
    res.statusCode = status;
    res.setHeader("Content-Type", "application/json");
    res.setHeader("Cache-Control", "no-store");
    res.end(JSON.stringify(body));
  };
  if (req.method !== "POST") return reply(405, { error: "Method not allowed." });
  const { SIGNAL_PASSWORD: expected, GITHUB_ACTIONS_TRIGGER_TOKEN: token } = process.env;
  if (!expected || !token) return reply(500, { error: "The server is missing a setting." });
  let body = req.body;
  if (typeof body === "string") { try { body = JSON.parse(body); } catch { body = null; } }
  if (!body || !crypto.timingSafeEqual(hash(body.password || ""), hash(expected))) {
    await new Promise(r => setTimeout(r, 2000));
    return reply(401, { error: "Wrong password." });
  }
  const signal = String(body.signal);
  if (!["60", "63", "66", "70"].includes(signal)) return reply(400, { error: "Choose 60, 63, 66 or 70." });
  const r = await fetch("https://api.github.com/repos/knockout1021/PlanB/actions/workflows/set-signal.yml/dispatches", {
    method: "POST",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "User-Agent": "planb-trades",
      "X-GitHub-Api-Version": "2022-11-28"
    },
    body: JSON.stringify({ ref: "main", inputs: { signal } }),
    signal: AbortSignal.timeout(15000)
  });
  if (!r.ok) return reply(502, { error: "GitHub refused the request (HTTP " + r.status + ")." });
  return reply(200, { ok: true });
};
