#!/usr/bin/env python3
"""Python port of trial3.mq5 for Deriv Multipliers. Demo unless started with --real.

python3 bot.py --check   show balance, indicators and a price quote, never buys
python3 bot.py           trade on demo
python3 bot.py --real    trade with REAL money, stops for the day after a 2% loss
"""
import asyncio, json, logging, os, sys, time, urllib.request
from pathlib import Path

SYMBOL = "cryBTCUSD"
FAST, SLOW, TFAST, TSLOW = 12, 21, 20, 50
RSI_N, BUY_RSI, SELL_RSI = 14, 55.0, 45.0
ADX_N, MIN_ADX, ATR_N = 14, 16.0, 14
ATR_STOP, REWARD, RISK_PCT = 3.5, 3.0, 0.5
API = "https://api.derivws.com/trading/v1/options/accounts"
log = logging.getLogger("bot")
MODE = "real" if "--real" in sys.argv else "demo"
DAILY_LOSS_PCT = 2.0     # real account only


# ---------- indicators, matching MetaTrader 5's built-in formulas ----------
def ema(values, n):
    out, a = [values[0]], 2 / (n + 1)
    for v in values[1:]:
        out.append(out[-1] + a * (v - out[-1]))
    return out

def rsi(close, n):
    d = [b - a for a, b in zip(close, close[1:])]
    up = sum(max(x, 0) for x in d[:n]) / n
    dn = sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
        up = (up * (n - 1) + max(x, 0)) / n
        dn = (dn * (n - 1) + max(-x, 0)) / n
    return 100 - 100 / (1 + up / dn) if dn else (100.0 if up else 50.0)

def true_ranges(c):
    return [max(b["high"], a["close"]) - min(b["low"], a["close"]) for a, b in zip(c, c[1:])]

def adx(c, n):
    pd, md = [0.0], [0.0]
    for a, b, tr in zip(c, c[1:], true_ranges(c)):
        up = max(b["high"] - a["high"], 0)
        down = max(a["low"] - b["low"], 0)
        if up > down: down = 0
        elif down > up: up = 0
        else: up = down = 0
        pd.append(100 * up / tr if tr else 0)
        md.append(100 * down / tr if tr else 0)
    p, m = ema(pd, n), ema(md, n)
    dx = [100 * abs(x - y) / (x + y) if x + y else 0 for x, y in zip(p, m)]
    return ema(dx, n)[-1], p[-1], m[-1]

def signal(m5, m15):
    """m5 and m15 hold CLOSED candles only, oldest first."""
    close = [x["close"] for x in m5]
    trend = [x["close"] for x in m15]
    f, s = ema(close, FAST), ema(close, SLOW)
    tf, ts = ema(trend, TFAST)[-1], ema(trend, TSLOW)[-1]
    r = rsi(close, RSI_N)
    a, plus, minus = adx(m5, ADX_N)
    atr = sum(true_ranges(m5)[-ATR_N:]) / ATR_N
    side = None
    if f[-1] > s[-1] and f[-2] <= s[-2] and tf > ts and a >= MIN_ADX and plus > minus and r >= BUY_RSI:
        side = "MULTUP"
    elif f[-1] < s[-1] and f[-2] >= s[-2] and tf < ts and a >= MIN_ADX and minus > plus and r <= SELL_RSI:
        side = "MULTDOWN"
    info = dict(price=close[-1], rsi=r, adx=a, atr=atr, trend="up" if tf > ts else "down")
    return side, info


# ---------- Deriv connection ----------
def rest(url, method="GET"):
    req = urllib.request.Request(url, method=method, headers={
        "Authorization": "Bearer " + os.environ["DERIV_TOKEN"],
        "Deriv-App-ID": os.environ["DERIV_APP_ID"],
        "User-Agent": "trial3-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["data"]

def socket_url():
    found = [a for a in rest(API) if a.get("account_type") == MODE]
    if not found:
        raise SystemExit(f"No {MODE} Options account found on this token.")
    url = rest(f"{API}/{found[0]['account_id']}/otp", "POST")["url"]
    if f"/ws/{MODE}" not in url:
        raise SystemExit("Refusing to continue: wrong account type.")
    return url

class Deriv:
    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def call(self, request):
        self.n += 1
        await self.ws.send(json.dumps({**request, "req_id": self.n}))
        while True:
            reply = json.loads(await asyncio.wait_for(self.ws.recv(), 30))
            if reply.get("req_id") != self.n:
                continue
            if "error" in reply:
                raise RuntimeError(reply["error"].get("message", str(reply["error"])))
            return reply

async def candles(api, seconds, now):
    r = await api.call({"ticks_history": SYMBOL, "style": "candles",
                        "granularity": seconds, "count": 1000, "end": "latest"})
    return [{k: float(v) for k, v in c.items()} for c in r["candles"]
            if int(c["epoch"]) + seconds <= now]


# ---------- trading ----------
def markets():
    """Markets to trade, e.g. SYMBOLS=cryBTCUSD,cryETHUSD. One open trade each."""
    return [x.strip() for x in (os.environ.get("SYMBOLS") or SYMBOL).split(",") if x.strip()]

async def contract_terms(api):
    r = await api.call({"contracts_for": SYMBOL})
    for c in r["contracts_for"]["available"]:
        if c["contract_type"] == "MULTUP" and c.get("multiplier_range"):
            return min(c["multiplier_range"]), float(c.get("min_stake") or 1)
    raise SystemExit(f"Multipliers are not available for {SYMBOL} on this account.")

async def quote(api, side, info, balance, currency, mult, min_stake):
    """Size the trade so that hitting the stop loses about RISK_PCT of balance."""
    move = ATR_STOP * info["atr"] / info["price"]
    base = {"proposal": 1, "basis": "stake", "contract_type": side, "currency": currency,
            "underlying_symbol": SYMBOL, "multiplier": mult}
    trial = 100.0
    first = (await api.call({**base, "amount": trial}))["proposal"]
    fee = float(first.get("commission") or 0) / trial      # commission per 1 of stake
    loss_per_stake = move * mult + fee
    risk = balance * RISK_PCT / 100
    fixed = float(os.environ.get("STAKE") or 0)        # optional fixed stake in account currency
    stake = round(fixed, 2) if fixed > 0 else int(risk / loss_per_stake * 100) / 100
    if loss_per_stake >= 1 or stake < min_stake:
        log.info("Setup skipped: cannot size it (stake %.2f, minimum %.2f)", stake, min_stake)
        return None
    stop = round(stake * loss_per_stake, 2)
    target = round(stake * (move * REWARD * mult - fee), 2)
    if target <= 0:
        log.info("Setup skipped: commission is larger than the target")
        return None
    p = (await api.call({**base, "amount": stake,
                         "limit_order": {"stop_loss": stop, "take_profit": target}}))["proposal"]
    return p["id"], stake, stop, target

async def lost_today(api, now):
    r = await api.call({"profit_table": 1, "description": 1, "limit": 100, "sort": "DESC"})
    day = now - now % 86400
    return -sum(float(t["sell_price"]) - float(t["buy_price"])
                for t in r["profit_table"].get("transactions", [])
                if int(t["sell_time"]) >= day and t.get("underlying_symbol") in markets())

async def step(api, state, mult, min_stake):
    now = int((await api.call({"time": 1}))["time"])
    bar = now // 300
    if bar == state.get("bar"):
        return
    first_run = "bar" not in state
    m5, m15 = await candles(api, 300, now), await candles(api, 900, now)
    if len(m5) < 300 or len(m15) < TSLOW + 5:
        log.info("%s: not enough candles yet", SYMBOL)
        state["bar"] = bar
        return
    if int(m5[-1]["epoch"]) // 300 != bar - 1:
        if now % 300 > 60:                      # market closed or quiet: wait for the next candle
            state["bar"] = bar
        return                                  # newest closed candle not published yet
    state["bar"] = bar
    side, info = signal(m5, m15)
    log.info("%s price=%.7g trend=%s rsi=%.1f adx=%.1f signal=%s", SYMBOL,
             info["price"], info["trend"], info["rsi"], info["adx"], side or "none")
    if first_run or not side:                   # like the EA: wait for a fresh candle
        return
    held = (await api.call({"portfolio": 1}))["portfolio"]["contracts"]
    if any(c.get("underlying_symbol") == SYMBOL for c in held):
        return
    bal = (await api.call({"balance": 1}))["balance"]
    if MODE == "real" and await lost_today(api, now) >= float(bal["balance"]) * DAILY_LOSS_PCT / 100:
        log.info("Daily loss limit reached: no new real trades until 03:00 Nairobi time")
        return
    q = await quote(api, side, info, float(bal["balance"]), bal["currency"], mult, min_stake)
    if not q:
        return
    pid, stake, stop, target = q
    bought = (await api.call({"buy": pid, "price": stake}))["buy"]
    log.info("OPENED " + MODE.upper() + " %s %s stake=%.2f stop=-%.2f target=+%.2f id=%s",
             SYMBOL, side, stake, stop, target, bought["contract_id"])

async def check(api):
    mult, min_stake = await contract_terms(api)
    bal = (await api.call({"balance": 1}))["balance"]
    now = int((await api.call({"time": 1}))["time"])
    side, info = signal(await candles(api, 300, now), await candles(api, 900, now))
    print(MODE.upper(), "balance:", bal["balance"], bal["currency"])
    print("Multiplier:", mult, " minimum stake:", min_stake)
    print({k: round(v, 2) if isinstance(v, float) else v for k, v in info.items()})
    q = await quote(api, "MULTUP", info, float(bal["balance"]), bal["currency"], mult, min_stake)
    if q:
        print("Example quote, NOT bought: stake %.2f, stop -%.2f, target +%.2f" % q[1:])
    print("CHECK OK")

async def main():
    global SYMBOL
    import websockets
    checking = "--check" in sys.argv
    states = {}
    while True:
        try:
            async with websockets.connect(socket_url()) as ws:
                api = Deriv(ws)
                if checking:
                    SYMBOL = markets()[0]
                    return await check(api)
                terms = {}
                for SYMBOL in markets():
                    try:
                        terms[SYMBOL] = await contract_terms(api)
                        log.info("Connected to %s. %s x%s", MODE.upper(), SYMBOL, terms[SYMBOL][0])
                    except (RuntimeError, SystemExit) as e:
                        log.warning("%s skipped: %s", SYMBOL, e)
                if not terms:
                    raise RuntimeError("no tradable market")
                while True:
                    for SYMBOL, (mult, min_stake) in terms.items():
                        try:
                            await step(api, states.setdefault(SYMBOL, {}), mult, min_stake)
                        except RuntimeError as e:      # Deriv refused: keep the other markets going
                            log.warning("%s: %s", SYMBOL, e)
                    await asyncio.sleep(5)
        except Exception as e:
            if checking:
                raise SystemExit(f"CHECK FAILED: {e}")
            log.warning("%s - reconnecting in 15s", e)
            await asyncio.sleep(15)

if __name__ == "__main__":
    env = Path(__file__).with_name("deriv.env")
    if env.exists():
        for line in env.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                os.environ[key.strip()] = value.strip().strip("'\"")
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(main())
