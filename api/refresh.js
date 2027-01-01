let lastRefreshAt = 0;

function sendJson(res, status, body) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  return res.end(JSON.stringify(body));
}

function waitForSocket(ws, eventName, timeoutMs = 12000) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Deriv WebSocket connection timed out.")), timeoutMs);
    ws.addEventListener(eventName, event => {
      clearTimeout(timer);
      resolve(event);
    }, { once: true });
    ws.addEventListener("error", () => {
      clearTimeout(timer);
      reject(new Error("Could not connect to Deriv WebSocket."));
    }, { once: true });
  });
}

async function readDerivDemo() {
  const token = (process.env.DERIV_TOKEN || "").trim();
  const appId = (process.env.DERIV_APP_ID || "").trim();
  if (!token || !appId) {
    const error = new Error("Add DERIV_TOKEN and DERIV_APP_ID to Vercel Production Environment Variables, then redeploy.");
    error.statusCode = 503;
    throw error;
  }

  const base = "https://api.derivws.com";
  const headers = {
    Authorization: "Bearer " + token,
    "Deriv-App-ID": appId,
    Accept: "application/json"
  };

  const accountResponse = await fetch(base + "/trading/v1/options/accounts", {
    headers,
    signal: AbortSignal.timeout(15000)
  });
  const accountPayload = await accountResponse.json().catch(() => ({}));
  if (!accountResponse.ok) {
    throw new Error("Deriv account lookup failed (HTTP " + accountResponse.status + "). " +
      JSON.stringify(accountPayload.errors || accountPayload).slice(0, 350));
  }

  function findAccounts(value, out = []) {
    if (Array.isArray(value)) value.forEach(v => findAccounts(v, out));
    else if (value && typeof value === "object") {
      if (value.account_id && (value.account_type || value.type || value.is_demo !== undefined)) out.push(value);
      Object.values(value).forEach(v => findAccounts(v, out));
    }
    return out;
  }

  const demoAccounts = findAccounts(accountPayload).filter(a =>
    a.is_demo === true ||
    ["demo", "virtual"].includes(String(a.account_type || a.type || "").toLowerCase()) ||
    String(a.account_type || a.type || "").toLowerCase().startsWith("demo")
  );
  if (!demoAccounts.length) throw new Error("Deriv did not return a demo account. Refresh stopped; no trade was placed.");
  const accountId = String(demoAccounts[0].account_id);

  const otpResponse = await fetch(base + "/trading/v1/options/accounts/" + encodeURIComponent(accountId) + "/otp", {
    method: "POST",
    headers,
    signal: AbortSignal.timeout(15000)
  });
  const otpPayload = await otpResponse.json().catch(() => ({}));
  if (!otpResponse.ok) {
    throw new Error("Deriv demo session request failed (HTTP " + otpResponse.status + "). " +
      JSON.stringify(otpPayload.errors || otpPayload).slice(0, 350));
  }

  const wsUrl = otpPayload?.data?.url;
  if (!wsUrl || !wsUrl.startsWith("wss://api.derivws.com/trading/v1/options/ws/demo?")) {
    throw new Error("Deriv did not return a demo-scoped WebSocket URL. Safety stop.");
  }
  if (typeof WebSocket === "undefined") throw new Error("This Vercel runtime does not provide WebSocket support.");

  const ws = new WebSocket(wsUrl);
  await waitForSocket(ws, "open");

  let nextId = 1;
  function request(payload, expectedType) {
    return new Promise((resolve, reject) => {
      const req_id = nextId++;
      const timer = setTimeout(() => {
        ws.removeEventListener("message", onMessage);
        reject(new Error("Timed out waiting for Deriv " + expectedType + "."));
      }, 12000);
      function onMessage(event) {
        let data;
        try { data = JSON.parse(event.data); } catch { return; }
        if (data.req_id !== req_id) return;
        clearTimeout(timer);
        ws.removeEventListener("message", onMessage);
        if (data.error) reject(new Error(data.error.message || "Deriv API error."));
        else if (data.msg_type === expectedType) resolve(data);
        else reject(new Error("Unexpected Deriv response: " + data.msg_type));
      }
      ws.addEventListener("message", onMessage);
      ws.send(JSON.stringify({ ...payload, req_id }));
    });
  }

  try {
    const [balanceResult, historyResult] = await Promise.all([
      request({ balance: 1 }, "balance"),
      request({ profit_table: 1, description: 1, limit: 11, sort: "DESC" }, "profit_table")
    ]);
    const balance = balanceResult.balance || {};
    const rows = historyResult.profit_table?.transactions || [];
    const previous = rows.slice(1, 11).map(t => {
      const buy = t.buy_price;
      const sell = t.sell_price;
      const profit = t.profit == null && buy != null && sell != null
        ? Number((Number(sell) - Number(buy)).toFixed(2))
        : t.profit;
      return {
        contract_id: t.contract_id,
        market: t.underlying_symbol || t.underlying || t.shortcode,
        contract_type: t.contract_type || t.contract_category,
        time: t.sell_time || t.exit_tick_time || t.transaction_time,
        buy_price: buy,
        sell_price: sell,
        profit
      };
    });
    return {
      account_id: accountId,
      current_balance: balance.balance ?? null,
      currency: balance.currency || "USD",
      latest_trade: rows[0] ? {
        time: rows[0].sell_time || rows[0].purchase_time || rows[0].transaction_time,
        profit: rows[0].profit == null
          ? Number((Number(rows[0].sell_price) - Number(rows[0].buy_price)).toFixed(2))
          : Number(rows[0].profit)
      } : null,
      trades_before_latest: previous,
      checked_at: Date.now() / 1000,
      status: rows.length ? "Live Deriv demo history loaded." : "No settled trade found in Deriv profit history."
    };
  } finally {
    try { ws.close(); } catch {}
  }
}

module.exports = async function handler(req, res) {
  const allowedOrigin = "https://planb-trades.vercel.app";
  const origin = req.headers.origin || "";
  res.setHeader("Vary", "Origin");
  if (origin && origin !== allowedOrigin) return sendJson(res, 403, { error: "Origin not allowed." });
  res.setHeader("Access-Control-Allow-Origin", allowedOrigin);
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type");

  if (req.method === "OPTIONS") { res.statusCode = 204; return res.end(); }
  if (req.method !== "GET" && req.method !== "POST") return sendJson(res, 405, { error: "Method not allowed." });

  const now = Date.now();
  if (req.method === "POST" && now - lastRefreshAt < 4000) {
    return sendJson(res, 429, { error: "Please wait a few seconds before refreshing again." });
  }

  try {
    const data = await readDerivDemo();
    lastRefreshAt = Date.now();
    return sendJson(res, 200, data);
  } catch (error) {
    return sendJson(res, error.statusCode || 502, { error: error.message || "Deriv refresh failed." });
  }
};
