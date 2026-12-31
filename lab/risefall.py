"""Rise/Fall on public R_75 ticks: real payout plus a few simple rules."""
import asyncio
from differs_bt import STAKE, call, fetch


async def main():
    prices, _, _ = await fetch()
    for dur in (1, 5, 10):
        pays = []
        for kind in ("CALL", "PUT"):
            q = await call({"proposal": 1, "basis": "stake", "amount": STAKE, "currency": "USD",
                            "contract_type": kind, "underlying_symbol": "R_75",
                            "duration": dur, "duration_unit": "t"})
            pays.append(float(q["proposal"]["payout"]))
        win = round(min(pays) - STAKE, 2)
        print(f"--- {dur} tick(s) payout={pays} win=+{win} need={100*STAKE/(STAKE+win):.2f}%")

        def trend(i, w, follow):
            if prices[i] == prices[i - w]:
                return None
            up = prices[i] > prices[i - w]
            return up if follow else not up

        rules = {"always rise": lambda i: True, "always fall": lambda i: False}
        for w in (1, 5, 20, 100):
            rules[f"follow last {w}"] = lambda i, w=w: trend(i, w, True)
            rules[f"against last {w}"] = lambda i, w=w: trend(i, w, False)
        def strong(i, follow):
            r = prices[i - 10:i + 1]
            ups = sum(b > a for a, b in zip(r, r[1:]))
            downs = sum(b < a for a, b in zip(r, r[1:]))
            if max(ups, downs) < 9:
                return None
            return (ups > downs) if follow else not (ups > downs)

        rules["follow 9 of 10"] = lambda i: strong(i, True)
        rules["against 9 of 10"] = lambda i: strong(i, False)
        for name, rule in rules.items():
            i, n, won = 100, 0, 0
            while i + 1 + dur < len(prices):
                up = rule(i)
                if up is None:
                    i += 1
                    continue
                entry, exit_ = prices[i + 1], prices[i + 1 + dur]
                n += 1
                won += (exit_ > entry) if up else (exit_ < entry)
                i += dur + 31
            print(f"ROW {name:16s} trades={n} wins={100*won/n:.2f}% P/L=${won*win-(n-won)*STAKE:+.2f}")


asyncio.run(main())
