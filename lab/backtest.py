"""Compare strategies. Choose on the older 2/3 of history, judge on the newest 1/3."""
import itertools, json, sys, time
import numpy as np

SLIP = 0.0001            # assumed spread/slippage, fraction of price per round trip
DEFAULT_FEE = 0.0005     # commission as a fraction of notional if Deriv gives no quote

def ema(v, n):
    out = np.empty_like(v); a = 2 / (n + 1); x = v[0]
    for i, y in enumerate(v.tolist()):
        x += a * (y - x); out[i] = x
    return out

def wilder(v, n):
    out = np.empty_like(v); x = v[0]
    for i, y in enumerate(v.tolist()):
        x += (y - x) / n; out[i] = x
    return out

def resample(rows, secs):
    out, key = [], None
    for t, o, h, l, c in rows:
        k = t // secs
        if k != key:
            out.append([k * secs, o, h, l, c]); key = k
        else:
            b = out[-1]; b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = c
    return np.array(out)

class Frame:
    def __init__(self, rows, secs, trend_secs):
        a = resample(rows, secs); self.secs = secs
        self.t, self.o, self.h, self.l, self.c = a.T
        prev = np.r_[self.c[0], self.c[:-1]]
        tr = np.maximum(self.h, prev) - np.minimum(self.l, prev)
        self.atr = np.convolve(tr, np.ones(14) / 14)[:len(tr)]
        up = np.maximum(self.h - np.r_[self.h[0], self.h[:-1]], 0)
        dn = np.maximum(np.r_[self.l[0], self.l[:-1]] - self.l, 0)
        pu = np.where(up > dn, up, 0); md = np.where(dn > up, dn, 0)
        safe = np.where(tr > 0, tr, 1)
        self.p, self.m = ema(100 * pu / safe, 14), ema(100 * md / safe, 14)
        s = self.p + self.m
        self.adx = ema(100 * np.abs(self.p - self.m) / np.where(s > 0, s, 1), 14)
        d = self.c - prev
        g, ls = wilder(np.maximum(d, 0), 14), wilder(np.maximum(-d, 0), 14)
        self.rsi = 100 - 100 / (1 + g / np.where(ls > 0, ls, 1e-12))
        self.cache = {}
        b = resample(rows, trend_secs)
        self.tt, self.tc, self.tsecs = b[:, 0], b[:, 4], trend_secs

    def e(self, n):
        if n not in self.cache:
            self.cache[n] = ema(self.c, n)
        return self.cache[n]

    def trend(self, fast, slow):
        """+1/-1 from the last higher-timeframe candle CLOSED when each bar closes."""
        key = ("t", fast, slow)
        if key not in self.cache:
            d = np.sign(ema(self.tc, fast) - ema(self.tc, slow))
            idx = np.searchsorted(self.tt + self.tsecs, self.t + self.secs, side="right") - 1
            self.cache[key] = np.where(idx >= slow, d[np.maximum(idx, 0)], 0)
        return self.cache[key]

def signals(f, p):
    """+1 buy, -1 sell, 0 nothing, decided on each closed bar."""
    kind, n = p["kind"], len(f.c)
    c = f.c
    if kind == "cross":
        a, b = f.e(p["fast"]), f.e(p["slow"])
        a1, b1 = np.r_[a[0], a[:-1]], np.r_[b[0], b[:-1]]
        tr = f.trend(*p["trend"])
        buy = (a > b) & (a1 <= b1) & (tr > 0) & (f.adx >= p["adx"]) & (f.p > f.m) & (f.rsi >= p["rsi"])
        sell = (a < b) & (a1 >= b1) & (tr < 0) & (f.adx >= p["adx"]) & (f.m > f.p) & (f.rsi <= 100 - p["rsi"])
    elif kind == "breakout":
        w = p["window"]
        hi, lo = np.full(n, np.inf), np.full(n, -np.inf)
        sw = np.lib.stride_tricks.sliding_window_view
        hi[w:] = sw(f.h, w).max(1)[:-1]; lo[w:] = sw(f.l, w).min(1)[:-1]
        tr = f.trend(*p["trend"])
        buy = (c > hi) & (tr > 0) & (f.adx >= p["adx"])
        sell = (c < lo) & (tr < 0) & (f.adx >= p["adx"])
    elif kind == "pullback":
        a = f.e(p["ema"]); c1, a1 = np.r_[c[0], c[:-1]], np.r_[a[0], a[:-1]]
        tr = f.trend(*p["trend"])
        buy = (c1 <= a1) & (c > a) & (c > f.o) & (tr > 0) & (f.adx >= p["adx"]) & (f.rsi >= 50)
        sell = (c1 >= a1) & (c < a) & (c < f.o) & (tr < 0) & (f.adx >= p["adx"]) & (f.rsi <= 50)
    else:  # reversion: fade a stretched RSI when the market is not trending
        r1 = np.r_[50, f.rsi[:-1]]
        buy = (r1 < p["level"]) & (f.rsi >= p["level"]) & (f.adx <= p["adx"])
        sell = (r1 > 100 - p["level"]) & (f.rsi <= 100 - p["level"]) & (f.adx <= p["adx"])
    s = np.where(buy, 1, np.where(sell, -1, 0))
    s[:300] = 0
    return s

def trades(f, s, stop_atr, rr, fee):
    """One position at a time; enter next open; stop wins if a bar touches both. Results in R."""
    out, free = [], 0
    n = len(f.c)
    for i in np.flatnonzero(s):
        j = i + 1
        if j < free or j >= n:
            continue
        side, entry = s[i], f.o[j]
        dist = stop_atr * f.atr[i]
        if dist <= 0 or dist / entry * 100 >= 1:      # stop wider than the stake at x100
            continue
        stop, target = entry - side * dist, entry + side * dist * rr
        k, price = j, None
        while k < n and price is None:
            end = min(n, k + 500)
            hit_s = (f.l[k:end] <= stop) if side > 0 else (f.h[k:end] >= stop)
            hit_t = (f.h[k:end] >= target) if side > 0 else (f.l[k:end] <= target)
            either = hit_s | hit_t
            if either.any():
                z = int(either.argmax()); k += z
                if hit_s[z]:
                    price = min(stop, f.o[k]) if side > 0 else max(stop, f.o[k])
                    if k == j: price = stop
                else:
                    price = target
            else:
                k = end
        if price is None:
            break
        cost = (fee + SLIP) * entry
        out.append((f.t[j], (side * (price - entry) - cost) / (dist + fee * entry)))
        free = k + 1
    return out

def stats(tr):
    if not tr:
        return dict(n=0, avg=0.0, total=0.0, win=0.0, pf=0.0, dd=0.0)
    r = np.array([x[1] for x in tr]); eq = np.r_[0, r.cumsum()]
    loss = -r[r < 0].sum()
    return dict(n=len(r), avg=float(r.mean()), total=float(r.sum()), win=float((r > 0).mean() * 100),
                pf=float(r[r > 0].sum() / loss) if loss > 0 else 99.0,
                dd=float((np.maximum.accumulate(eq) - eq).max()))

def grid():
    trends = [(50, 200), (20, 50)]
    for fast, slow, tr, adx, rsi in itertools.product((8, 9, 12), (21, 34), trends, (16, 20, 25), (50, 55)):
        yield dict(kind="cross", fast=fast, slow=slow, trend=tr, adx=adx, rsi=rsi)
    for w, tr, adx in itertools.product((20, 48, 96), trends, (0, 20, 25)):
        yield dict(kind="breakout", window=w, trend=tr, adx=adx)
    for e, tr, adx in itertools.product((9, 21, 50), trends, (16, 25)):
        yield dict(kind="pullback", ema=e, trend=tr, adx=adx)
    for level, adx in itertools.product((20, 25, 30), (20, 25, 35)):
        yield dict(kind="reversion", level=level, adx=adx)

EA = dict(kind="cross", fast=8, slow=21, trend=(50, 200), adx=20, rsi=55)
EXITS = list(itertools.product((1.5, 2.5, 3.5), (1.2, 2.0, 3.0)))
TFS = {"M5": (300, 900), "M15": (900, 3600), "H1": (3600, 14400)}

def name(tf, p, stop, rr):
    extra = " ".join(f"{k}={v}" for k, v in p.items() if k != "kind")
    return f"{tf} {p['kind']} {extra} stop={stop}xATR target={rr}R"

def main():
    data = json.load(open(sys.argv[1]))
    btc = data["cryBTCUSD"]
    fee = btc["fee"] or DEFAULT_FEE
    frames = {tf: Frame(btc["rows"], *s) for tf, s in TFS.items()}
    first, last = btc["rows"][0][0], btc["rows"][-1][0]
    split = first + (last - first) * 2 // 3
    mid = first + (split - first) // 2
    day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    results, tried = [], 0
    for tf, f in frames.items():
        for p in grid():
            s = signals(f, p)
            for stop, rr in EXITS:
                tried += 1
                tr = trades(f, s, stop, rr, fee)
                old = [x for x in tr if x[0] < split]
                a, b = stats([x for x in old if x[0] < mid]), stats([x for x in old if x[0] >= mid])
                all_old = stats(old)
                if all_old["n"] < 100 or a["avg"] <= 0 or b["avg"] <= 0:
                    continue
                # t-statistic: rewards a steady edge over a few lucky wins
                r = np.array([x[1] for x in old])
                score = r.mean() / (r.std() + 1e-9) * len(r) ** 0.5
                results.append((score, tf, p, stop, rr, all_old, stats([x for x in tr if x[0] >= split]), tr))
    results.sort(key=lambda x: -x[0])

    def line(label, s):
        return (f"  {label:<9} trades={s['n']:<5} win={s['win']:4.1f}%  avg={s['avg']:+.3f}R  "
                f"total={s['total']:+7.1f}R  pf={s['pf']:.2f}  maxDD={s['dd']:.1f}R")

    print(f"BTC {day(first)} to {day(last)}; choose before {day(split)}, judge after it")
    print(f"commission={fee:.5f} of notional ({'quoted by Deriv' if btc['fee'] else 'ASSUMED'}), slippage={SLIP}")
    print(f"combinations tried={tried}; profitable in BOTH halves of the older data={len(results)}")
    ea = trades(frames["M5"], signals(frames["M5"], EA), 2.5, 2.0, fee)
    print("\nYOUR EA (running now):", name("M5", EA, 2.5, 2.0))
    print(line("older", stats([x for x in ea if x[0] < split])))
    print(line("recent", stats([x for x in ea if x[0] >= split])))
    eth = data.get("cryETHUSD")
    ethf = {tf: Frame(eth["rows"], *s) for tf, s in TFS.items()} if eth else {}
    for i, (score, tf, p, stop, rr, old, new, tr) in enumerate(results[:10], 1):
        print(f"\n#{i}", name(tf, p, stop, rr), f"score={score:.2f}")
        print(line("older", old)); print(line("recent", new))
        print(line("2x cost", stats([x for x in trades(frames[tf], signals(frames[tf], p), stop, rr, fee * 2) if x[0] >= split])))
        if ethf:
            print(line("ETH all", stats(trades(ethf[tf], signals(ethf[tf], p), stop, rr, eth["fee"] or fee))))
    top = results[:50]
    if top:
        good = sum(x[6]["avg"] > 0 for x in top)
        print(f"\nOf the {len(top)} best on older data, {good} also made money on recent data.")
    else:
        print("\nNOTHING was profitable in both halves of the older data.")

main()
