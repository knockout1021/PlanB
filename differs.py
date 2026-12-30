"""Digit Differs on a Deriv volatility index, DEMO ONLY, with a pretend small balance.

The contract wins if the last digit of the next price differs from the chosen digit.
The digits are random, so no choice of digit gives an edge.
"""
import asyncio, logging, os, random, sys

import bot

MARKET = os.environ.get("MARKET") or "R_100"
STAKE = float(os.environ.get("STAKE") or 0.35)
START = float(os.environ.get("PRETEND_BALANCE") or 2)
PAUSE = 60                      # seconds between trades
log = logging.getLogger("differs")

async def trade(api, currency):
    digit = random.randrange(10)
    p = (await api.call({"proposal": 1, "basis": "stake", "amount": STAKE, "currency": currency,
                         "contract_type": "DIGITDIFF", "underlying_symbol": MARKET,
                         "duration": 1, "duration_unit": "t", "barrier": str(digit)}))["proposal"]
    bought = (await api.call({"buy": p["id"], "price": STAKE}))["buy"]
    for _ in range(30):
        await asyncio.sleep(2)
        c = (await api.call({"proposal_open_contract": 1,
                             "contract_id": bought["contract_id"]}))["proposal_open_contract"]
        if c.get("is_sold"):
            return digit, float(c["profit"])
    raise RuntimeError(f"contract {bought['contract_id']} did not settle in time")

async def main():
    import websockets
    money, wins, losses = START, 0, 0
    while True:
        if money < STAKE:
            log.info("PRETEND $%.2f IS USED UP: %d wins, %d losses. No more trades.", START, wins, losses)
            await asyncio.sleep(3600)
            continue
        try:
            async with websockets.connect(bot.socket_url()) as ws:
                api = bot.Deriv(ws)
                currency = (await api.call({"balance": 1}))["balance"]["currency"]
                log.info("Connected to DEMO. Digit Differs on %s, stake %.2f, pretend balance %.2f",
                         MARKET, STAKE, money)
                while money >= STAKE:
                    digit, profit = await trade(api, currency)
                    money += profit
                    wins, losses = wins + (profit > 0), losses + (profit <= 0)
                    log.info("%s differs %d: %+.2f | pretend balance %.2f | %d wins %d losses",
                             "WON " if profit > 0 else "LOST", digit, profit, money, wins, losses)
                    await asyncio.sleep(PAUSE)
        except Exception as e:
            log.warning("%s - reconnecting in 30s", e)
            await asyncio.sleep(30)

if __name__ == "__main__":
    if bot.MODE != "demo":
        raise SystemExit("differs.py is demo only")
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(main())
