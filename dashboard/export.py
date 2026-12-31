"""Run on Altare: print settled demo trades from bot.log as JSON."""
import json, re, datetime

pattern = re.compile(r"^(\S+ \d\d:\d\d:\d\d),\d+ SETTLED DEMO contract=\d+ market=(\S+) "
                     r"profit=([+-][\d.]+) .*?balance_after=([\d.]+)")
trades = []
for line in open("/opt/planb/bot.log", errors="replace"):
    m = pattern.match(line)
    if m:
        trades.append({"time": m[1], "market": m[2], "profit": float(m[3]), "balance": m[4]})
wins = sum(t["profit"] > 0 for t in trades)
print(json.dumps({
    "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    "count": len(trades), "wins": wins, "losses": len(trades) - wins,
    "profit": round(sum(t["profit"] for t in trades), 2),
    "trades": trades[::-1][:200],
}))
