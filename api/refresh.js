let lastTriggerAt = 0;

module.exports = async function handler(req, res) {
  const allowedOrigin = "https://planb-trades.vercel.app";
  const origin = req.headers.origin || "";
  res.setHeader("Vary", "Origin");
  if (origin !== allowedOrigin) {
    return res.status(403).json({ error: "Origin not allowed." });
  }
  res.setHeader("Access-Control-Allow-Origin", allowedOrigin);
  res.setHeader("Access-Control-Allow-Methods", "POST, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type");

  if (req.method === "OPTIONS") return res.status(204).end();
  if (req.method !== "POST") return res.status(405).json({ error: "Method not allowed." });

  const now = Date.now();
  if (now - lastTriggerAt < 12000) {
    return res.status(429).json({ error: "Please wait a few seconds before refreshing again." });
  }

  const token = process.env.GITHUB_ACTIONS_TRIGGER_TOKEN;
  if (!token) return res.status(500).json({ error: "Refresh credential is not configured on the server." });

  const response = await fetch(
    "https://api.github.com/repos/knockout1021/PlanB/actions/workflows/check-deriv-latest.yml/dispatches",
    {
      method: "POST",
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json"
      },
      body: JSON.stringify({ ref: "main" })
    }
  );

  if (!response.ok) {
    const detail = (await response.text()).slice(0, 300);
    return res.status(502).json({ error: "GitHub rejected the refresh request (HTTP " + response.status + "). Check the token's repo and workflow scopes. " + detail });
  }

  lastTriggerAt = now;
  return res.status(202).json({ accepted: true, message: "Deriv demo refresh workflow started." });
};
