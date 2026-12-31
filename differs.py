"""Demo-only Deriv Rise/Fall runner (file name kept so deployment is unchanged).

Signal: share of the last SIGNAL_MOVES tick moves that went the same way. When
it is at least MIN_CONFIDENCE, bet the direction continues for DURATION ticks.
The share describes the past; it is not the chance of winning. 60-second
cooldown after each trade. Demo account only.
"""
import asyncio
import logging
import os
import sys
import time
from collections import Counter
from decimal import Decimal

import bot

MARKETS = tuple(dict.fromkeys(x.strip() for x in os.environ.get("MARKETS", "R_10,R_25,R_50,R_75,R_100").split(",") if x.strip()))
STAKE = Decimal(os.environ.get("STAKE", "0.35"))
SCAN_TICKS = max(30, int(os.environ.get("SCAN_TICKS", "100")))
SCAN_INTERVAL = max(1, int(os.environ.get("SCAN_INTERVAL", "1")))
TRADE_COOLDOWN = 60
MIN_CONFIDENCE = Decimal(os.environ.get("MIN_CONFIDENCE", "83"))
SETTLE_TIMEOUT = 45
SIGNAL_MOVES = 10
DURATION = 5
log = logging.getLogger("differs")


def signal(prices):
    """Return (contract_type, percent) for the dominant direction of recent moves."""
    recent = [float(p) for p in prices[-(SIGNAL_MOVES + 1):]]
    ups = sum(b > a for a, b in zip(recent, recent[1:]))
    downs = sum(b < a for a, b in zip(recent, recent[1:]))
    side, count = ("CALL", ups) if ups >= downs else ("PUT", downs)
    return side, Decimal(count * 100) / Decimal(SIGNAL_MOVES)


async def scan(api, market):
    result = await api.call({
        "ticks_history": market,
        "count": SCAN_TICKS,
        "end": "latest",
        "style": "ticks",
    })
    prices = result.get("history", {}).get("prices", [])
    if len(prices) <= SIGNAL_MOVES:
        raise RuntimeError(f"Not enough recent ticks to scan {market}")
    side, confidence = signal(prices)
    return side, confidence, SIGNAL_MOVES


async def read_balance(api):
    data = (await api.call({"balance": 1}))["balance"]
    return Decimal(str(data["balance"])), data["currency"]


async def execute_trade(api, market, side, currency):
    proposal = (await api.call({
        "proposal": 1,
        "basis": "stake",
        "amount": float(STAKE),
        "currency": currency,
        "contract_type": side,
        "underlying_symbol": market,
        "duration": DURATION,
        "duration_unit": "t",
    }))["proposal"]
    bought = (await api.call({
        "buy": proposal["id"],
        "price": float(STAKE),
    }))["buy"]
    contract_id = bought["contract_id"]
    log.info("OPENED DEMO contract=%s market=%s side=%s stake=%s %s",
             contract_id, market, side, STAKE, currency)

    deadline = time.monotonic() + SETTLE_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(1)
        contract = (await api.call({
            "proposal_open_contract": 1,
            "contract_id": contract_id,
        }))["proposal_open_contract"]
        if contract.get("is_sold"):
            profit = Decimal(str(contract.get("profit", "0")))
            return contract_id, profit
    raise RuntimeError(f"Contract {contract_id} did not settle within {SETTLE_TIMEOUT}s")


async def main():
    import websockets

    if bot.MODE != "demo":
        raise SystemExit("Safety stop: this runner is demo-only.")
    if STAKE <= 0:
        raise SystemExit("STAKE must be greater than zero.")
    if not Decimal("0") <= MIN_CONFIDENCE <= Decimal("100"):
        raise SystemExit("MIN_CONFIDENCE must be between 0 and 100.")

    wins = losses = trades = 0
    session_pl = Decimal("0")
    recent = []
    last_trade_completed = 0.0

    while True:
        cycle_started = time.monotonic()
        try:
            async with websockets.connect(bot.socket_url()) as ws:
                api = bot.Deriv(ws)
                before, currency = await read_balance(api)
                if before < STAKE:
                    log.warning("DEMO balance %s %s is below stake %s; skipping cycle.",
                                before, currency, STAKE)
                else:
                    ranked = []
                    for market in MARKETS:
                        try:
                            side, confidence, window = await scan(api, market)
                            ranked.append((confidence, window, market, side))
                        except Exception as exc:
                            log.warning("Market scan failed market=%s error=%s", market, exc)
                    if not ranked:
                        log.warning("No market produced a usable signal this cycle.")
                    else:
                        confidence, window, market, side = max(
                            ranked, key=lambda item: (item[0], item[1])
                        )
                        board = " | ".join(
                            f"{m}:{d}={score:.1f}%/{w}t"
                            for score, w, m, d in ranked
                        )
                        log.info(
                            "MARKET COMPETITION [%s] WINNER=%s %s "
                            "window=%dt empirical_confidence=%.1f%% required=%.1f%%",
                            board, market, side, window, confidence, MIN_CONFIDENCE,
                        )
                        if confidence < MIN_CONFIDENCE:
                            log.info(
                                "SKIP TRADE: best market signal %.1f%% is below %.1f%% threshold.",
                                confidence, MIN_CONFIDENCE,
                            )
                        else:
                            since_last = time.monotonic() - last_trade_completed
                            if last_trade_completed and since_last < TRADE_COOLDOWN:
                                log.info(
                                    "SKIP TRADE: global 60-second trade cooldown has %.1fs remaining.",
                                    TRADE_COOLDOWN - since_last,
                                )
                            else:
                                before, currency = await read_balance(api)
                                if before >= STAKE:
                                    contract_id, profit = await execute_trade(
                                        api, market, side, currency
                                    )
                                    after, _ = await read_balance(api)
                                    last_trade_completed = time.monotonic()
                                    trades += 1
                                    session_pl += profit
                                    if profit > 0:
                                        wins += 1
                                    else:
                                        losses += 1
                                    win_rate = (wins / trades * 100) if trades else 0
                                    recent.append((contract_id, market, side, profit, after))
                                    recent = recent[-10:]
                                    log.info(
                                        "SETTLED DEMO contract=%s market=%s profit=%+.2f %s balance_before=%s "
                                        "balance_after=%s session_PL=%+.2f trades=%d wins=%d losses=%d win_rate=%.1f%%",
                                        contract_id, market, profit, currency, before, after, session_pl,
                                        trades, wins, losses, win_rate,
                                    )
                                    log.info("RECENT DEMO TRADES %s",
                                             " | ".join(
                                                 f"{cid}:{m}:{d}:{p:+.2f}:bal={bal}"
                                                 for cid, m, d, p, bal in recent
                                             ))
                                else:
                                    log.warning("DEMO balance %s %s is below stake %s; skipping buy.",
                                                before, currency, STAKE)
        except Exception as exc:
            log.warning("Demo cycle failed: %s", exc)

        elapsed = time.monotonic() - cycle_started
        await asyncio.sleep(max(1, SCAN_INTERVAL - elapsed))


if __name__ == "__main__":
    logging.basicConfig(
        stream=sys.stdout,
        level=logging.INFO,
        format="%(asctime)s %(message)s",
    )
    asyncio.run(main())
