"""Demo-only Deriv Digit Differs runner.

Scans Volatility 50 Index ticks every few seconds. It selects the most
frequent recent final digit as the digit to differ from, but only buys when
the empirical non-match rate is at least MIN_CONFIDENCE. Trading runs 3 minutes, rests 5; a 55-second cooldown
after each completed trade prevents more than one trade per cooldown. It
only connects to the demo account and reads the real Deriv demo balance.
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
TRADE_COOLDOWN = 55
TRADE_SECONDS = 180  # trade for 3 minutes
REST_SECONDS = 300   # then rest for 5 minutes
MIN_CONFIDENCE = Decimal(os.environ.get("MIN_CONFIDENCE", "83"))
SETTLE_TIMEOUT = 35
log = logging.getLogger("differs")


def final_digit(value, pip_size):
    """Return the last decimal digit of a quote, keeping trailing zeros."""
    return int(f"{float(value):.{int(pip_size)}f}"[-1])


async def scan(api, market):
    """Run a small competition of rolling-window candidates from one tick snapshot."""
    result = await api.call({
        "ticks_history": market,
        "count": SCAN_TICKS,
        "end": "latest",
        "style": "ticks",
    })
    prices = result.get("history", {}).get("prices", [])
    pip_size = result["pip_size"]
    if len(prices) < 30:
        raise RuntimeError(f"Not enough recent ticks to scan {market}")

    # Each window is a competing candidate strategy. The largest window is
    # capped by the available snapshot; each candidate chooses its most common
    # final digit and scores the historical non-match frequency.
    windows = sorted({n for n in (30, 50, 75, 100, 150, 200)
                      if n <= len(prices)})
    candidates = []
    for window in windows:
        sample = prices[-window:]
        counts = Counter(final_digit(price, pip_size) for price in sample)
        highest = max(counts.values())
        digit = min(d for d, count in counts.items() if count == highest)
        confidence = (Decimal(window - counts[digit]) / Decimal(window)) * Decimal(100)
        candidates.append((confidence, window, digit, counts[digit]))

    # Highest empirical score wins; ties prefer the larger sample to reduce
    # sensitivity to a tiny window. This is a ranking heuristic, not a forecast.
    confidence, window, digit, matching_count = max(
        candidates, key=lambda item: (item[0], item[1])
    )
    board = " | ".join(
        f"{size}t:D{candidate_digit}={score:.1f}%"
        for score, size, candidate_digit, _ in candidates
    )
    log.info(
        "SIGNAL CANDIDATES market=%s candidates=%d [%s] winner=D%d "
        "window=%dt empirical_confidence=%.1f%% required=%.1f%%",
        market, len(candidates), board, digit, window, confidence, MIN_CONFIDENCE,
    )
    return digit, confidence, window


async def read_balance(api):
    data = (await api.call({"balance": 1}))["balance"]
    return Decimal(str(data["balance"])), data["currency"]


async def execute_trade(api, market, digit, currency):
    proposal = (await api.call({
        "proposal": 1,
        "basis": "stake",
        "amount": float(STAKE),
        "currency": currency,
        "contract_type": "DIGITDIFF",
        "underlying_symbol": market,
        "duration": 1,
        "duration_unit": "t",
        "barrier": str(digit),
    }))["proposal"]
    bought = (await api.call({
        "buy": proposal["id"],
        "price": float(STAKE),
    }))["buy"]
    contract_id = bought["contract_id"]
    log.info("OPENED DEMO contract=%s market=%s target=DIFFERS %d stake=%s %s",
             contract_id, market, digit, STAKE, currency)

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

    cycle_origin = time.monotonic()

    while True:
        position = (time.monotonic() - cycle_origin) % (TRADE_SECONDS + REST_SECONDS)
        if position >= TRADE_SECONDS:
            wait = TRADE_SECONDS + REST_SECONDS - position
            log.info("RESTING for %.0fs before the next 3-minute trading window.", wait)
            await asyncio.sleep(wait)
            continue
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
                            digit, confidence, window = await scan(api, market)
                            ranked.append((confidence, window, market, digit))
                        except Exception as exc:
                            log.warning("Market scan failed market=%s error=%s", market, exc)
                    if not ranked:
                        log.warning("No market produced a usable signal this cycle.")
                    else:
                        confidence, window, market, digit = max(
                            ranked, key=lambda item: (item[0], item[1])
                        )
                        board = " | ".join(
                            f"{m}:D{d}={score:.1f}%/{w}t"
                            for score, w, m, d in ranked
                        )
                        log.info(
                            "MARKET COMPETITION [%s] WINNER=%s DIFFERS %d "
                            "window=%dt empirical_confidence=%.1f%% required=%.1f%%",
                            board, market, digit, window, confidence, MIN_CONFIDENCE,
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
                                    "SKIP TRADE: trade cooldown has %.1fs remaining.",
                                    TRADE_COOLDOWN - since_last,
                                )
                            else:
                                before, currency = await read_balance(api)
                                if before >= STAKE:
                                    contract_id, profit = await execute_trade(
                                        api, market, digit, currency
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
                                    recent.append((contract_id, market, digit, profit, after))
                                    recent = recent[-10:]
                                    log.info(
                                        "SETTLED DEMO contract=%s market=%s profit=%+.2f %s balance_before=%s "
                                        "balance_after=%s session_PL=%+.2f trades=%d wins=%d losses=%d win_rate=%.1f%%",
                                        contract_id, market, profit, currency, before, after, session_pl,
                                        trades, wins, losses, win_rate,
                                    )
                                    log.info("RECENT DEMO TRADES %s",
                                             " | ".join(
                                                 f"{cid}:{m}:D{d}:{p:+.2f}:bal={bal}"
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
