"""Download closed M5 candles from Deriv's public market-data socket (no login)."""
import asyncio, json, sys, time
import websockets

URLS = ["wss://api.derivws.com/trading/v1/options/ws/public"]
DAYS = 540

async def call(ws, msg):
    await ws.send(json.dumps(msg))
    return json.loads(await asyncio.wait_for(ws.recv(), 60))

async def fetch(url, symbol):
    rows, end, start = {}, int(time.time()) // 300 * 300 - 1, time.time() - DAYS * 86400
    async with websockets.connect(url, max_size=None) as ws:
        while end > start:
            msg = {"ticks_history": symbol, "style": "candles", "granularity": 300,
                   "count": 5000, "end": str(end)}
            for wait in (30, 60, 90, 120, 180, 240, None):     # back off when Deriv says slow down
                r = await call(ws, msg)
                if "error" not in r:
                    break
                if wait is None or "rate limit" not in r["error"].get("message", ""):
                    break
                print("rate limited, waiting", wait, "s")
                await asyncio.sleep(wait)
            if "error" in r:
                if len(rows) >= 20000:
                    print("stopping early:", r["error"].get("message"))
                    break
                raise RuntimeError(r["error"].get("message"))
            c = r.get("candles") or []
            new = [x for x in c if int(x["epoch"]) not in rows]
            if not new:
                break
            for x in new:
                rows[int(x["epoch"])] = [int(x["epoch"])] + [float(x[k]) for k in ("open", "high", "low", "close")]
            end = min(rows) - 1
            await asyncio.sleep(6)
            print(symbol, len(rows), "candles so far", flush=True)
    return [rows[k] for k in sorted(rows)]

async def commission(url, symbol):
    """Commission as a fraction of stake x multiplier, if the public socket will quote it."""
    try:
        async with websockets.connect(url) as ws:
            for key in ("underlying_symbol", "symbol"):
                r = await call(ws, {"proposal": 1, "basis": "stake", "amount": 100, "contract_type": "MULTUP",
                                    "currency": "USD", key: symbol, "multiplier": 100})
                fee = (r.get("proposal") or {}).get("commission")
                if fee:
                    return float(fee) / (100 * 100)
                print("no commission quote:", r.get("error"), file=sys.stderr)
    except Exception as e:
        print("commission quote failed:", e, file=sys.stderr)
    return None

async def main():
    out = {}
    for symbol in ("cryBTCUSD", "cryETHUSD"):
        for url in URLS:
            try:
                rows = await fetch(url, symbol)
                if len(rows) < 20000:
                    raise RuntimeError(f"only {len(rows)} candles")
                out[symbol] = {"rows": rows, "fee": await commission(url, symbol), "url": url}
                print(symbol, len(rows), "candles, fee", out[symbol]["fee"])
                break
            except Exception as e:
                print(symbol, url, "failed:", e, file=sys.stderr)
    if "cryBTCUSD" not in out:
        raise SystemExit("Could not download Bitcoin history")
    json.dump(out, open("data.json", "w"))

asyncio.run(main())
