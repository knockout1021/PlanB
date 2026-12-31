"""Even/Odd on public R_75 ticks: a few simple rules, one trade per 60 s."""
import asyncio
from differs_bt import STAKE, call, fetch


async def main():
    prices, times, pip = await fetch()
    d = [int(f"{p:.{pip}f}"[-1]) % 2 for p in prices]  # 1 = odd
    pays = {}
    for kind in ("DIGITEVEN", "DIGITODD"):
        q = await call({"proposal": 1, "basis": "stake", "amount": STAKE, "currency": "USD",
                        "contract_type": kind, "underlying_symbol": "R_75",
                        "duration": 1, "duration_unit": "t"})
        pays[kind] = float(q["proposal"]["payout"])
    win = round(min(pays.values()) - STAKE, 2)
    print(f"R_75 ticks={len(d)} payouts={pays} win=+{win} loss=-{STAKE} "
          f"break-even={100*STAKE/(STAKE+win):.2f}%")

    def majority(i, w, follow):
        odd = sum(d[i - w + 1:i + 1])
        if odd * 2 == w:
            return None
        side = 1 if odd * 2 > w else 0
        return side if follow else 1 - side

    rules = {"always even": lambda i: 0, "always odd": lambda i: 1,
             "repeat last digit": lambda i: d[i], "opposite of last": lambda i: 1 - d[i]}
    for w in (21, 51, 101):
        rules[f"follow majority of {w}"] = lambda i, w=w: majority(i, w, True)
        rules[f"against majority of {w}"] = lambda i, w=w: majority(i, w, False)
    for lag in (2, 1):
        print(f"\n--- settles {lag} tick(s) after signal ---")
        for name, rule in rules.items():
            i, out = 100, []
            while i + lag < len(d):
                side = rule(i)
                if side is None:
                    i += 1
                    continue
                out.append(d[i + lag] == side)
                i += lag + 30
            n, w_ = len(out), sum(out)
            print(f"{name:24s} trades={n} wins={100*w_/n:.2f}% P/L=${w_*win-(n-w_)*STAKE:+.2f}")


asyncio.run(main())
