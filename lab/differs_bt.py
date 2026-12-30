"""Replay the live Digit Differs rule (differs.py) on public R_75 ticks."""
import asyncio, json, math, time
import websockets

URL = "wss://api.derivws.com/trading/v1/options/ws/public"
DAYS, STAKE, WINDOWS = 30, 0.35, (30, 50, 75, 100)


async def call(msg):
    for attempt in range(8):
        try:
            async with websockets.connect(URL, max_size=None) as ws:
                await ws.send(json.dumps(msg))
                r = json.loads(await asyncio.wait_for(ws.recv(), 60))
            if "error" not in r:
                return r
            print("deriv:", r["error"].get("message"), flush=True)
        except Exception as e:
            print("retry:", e, flush=True)
        await asyncio.sleep(10 * (attempt + 1))
    raise SystemExit("could not get data")


async def fetch():
    data, end, newest, began, pip = {}, "latest", None, time.time(), None
    while time.time() - began < 3600:
        r = await call({"ticks_history": "R_75", "count": 5000, "end": end, "style": "ticks"})
        h, pip = r["history"], r.get("pip_size", pip)
        times = [int(t) for t in h["times"]]
        if not times:
            break
        new = sum(t not in data for t in times)
        data.update(zip(times, map(float, h["prices"])))
        newest = newest or times[-1]
        if not new or newest - times[0] >= DAYS * 86400:
            break
        end = str(times[0] - 1)
        await asyncio.sleep(1)
    return [data[t] for t in sorted(data)], sorted(data), int(pip)


def bot_digit(p):  # exactly what differs.py does with the parsed float
    s = str(p)
    return int(s.split(".", 1)[1][-1]) if "." in s else int(s[-1])


def run(seen, real, threshold, lag):
    """seen: digits the bot reads. real: digits Deriv settles on."""
    counts = [[0] * 10 for _ in WINDOWS]
    free, trades = 0, []
    for i, d in enumerate(seen):
        for c, w in zip(counts, WINDOWS):
            c[d] += 1
            if i >= w:
                c[seen[i - w]] -= 1
        if i < 99 or i < free or i + lag >= len(seen):
            continue
        best = None
        for c, w in zip(counts, WINDOWS):
            top = max(c)
            key = ((w - top) / w * 100, w, c.index(top))
            if best is None or key[:2] > best[:2]:
                best = key
        if best[0] >= threshold - 1e-9:
            trades.append((i, real[i + lag] != best[2]))
            free = i + lag + 30  # 60 s cooldown, one tick every 2 s
    return trades


def report(name, trades, days, win, n_ticks):
    n = len(trades)
    if not n:
        print(f"{name:28s} no trades")
        return
    w = sum(x for _, x in trades)
    rate = w / n
    pl = w * win - (n - w) * STAKE
    half = [[x for i, x in trades if (i < n_ticks / 2) == f] for f in (True, False)]
    a, b = (100 * sum(h) / max(1, len(h)) for h in half)
    print(f"{name:28s} trades={n:6d} ({n/days:6.0f}/day) wins={100*rate:5.2f}% "
          f"+/-{196*math.sqrt(rate*(1-rate)/n):.2f}  P/L=${pl:+9.2f} (${pl/days:+.2f}/day)  halves {a:.2f}/{b:.2f}")


async def main():
    prices, times, pip = await fetch()
    days = (times[-1] - times[0]) / 86400
    q = await call({"proposal": 1, "basis": "stake", "amount": STAKE, "currency": "USD",
                    "contract_type": "DIGITDIFF", "underlying_symbol": "R_75",
                    "duration": 1, "duration_unit": "t", "barrier": "5"})
    payout = float(q["proposal"]["payout"])
    win = round(payout - STAKE, 2)
    real = [int(f"{p:.{pip}f}"[-1]) for p in prices]
    seen = [bot_digit(p) for p in prices]
    print(f"R_75 ticks={len(prices)} days={days:.1f} decimals={pip} payout={payout} "
          f"win=+{win} loss=-{STAKE} break-even={100*STAKE/payout:.2f}%")
    print(f"digit the bot misreads: {100*sum(a != b for a, b in zip(seen, real))/len(real):.2f}% of ticks")
    for lag in (2, 1):
        print(f"\n--- contract settles {lag} tick(s) after the signal ---")
        for t in (0, 84, 85, 86, 87):
            report(f"bot as it is, >= {t}%", run(seen, real, t, lag), days, win, len(prices))
        report("digits read correctly, 85%", run(real, real, 85, lag), days, win, len(prices))


asyncio.run(main())
