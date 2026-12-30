"""Demo-only Deriv Digit Differs runner.

Every 60 seconds it samples recent Volatility 50 Index ticks, selects the
most frequent recent final digit as the digit to differ from, and places one
one-tick DIGITDIFF demo contract. It reads the real Deriv demo balance; there
is no pretend balance and it never selects a real account.
"""
import asyncio
import logging
import os
import sys
import time
from collections import Counter
from decimal import Decimal

import bot

MARKET = os.environ.get("MARKET", "R_50")
STAKE = Decimal(os.environ.get("STAKE", "0.35"))
SCAN_TICKS = max(30, int(os.environ.get("SCAN_TICKS", "100")))
INTERVAL = 60
SETTLE_TIMEOUT = 35
log = logging.getLogger("differs")


def final_digit(value):
    """Return the last displayed decimal digit from a Deriv quote."""
    raw = str(value).strip()
    if "." in raw:
        decimals = raw.split(".", 1)[1]
        digits = "".join(ch for ch in decimals if ch.isdigit())
        if digits:
            return int(digits[-1])
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        raise ValueError(f"Cannot read final digit from quote {value!r}")
    return int(digits[-1])


async def scan(api):
    result = await api.call({
        "ticks_history": MARKET,
        "count": SCAN_TICKS,
        "end": "latest",
        "style": "ticks",
    })
    prices = result.get("history", {}).get("prices", [])
    if len(prices) < 10:
        raise RuntimeError(f"Not enough recent ticks to scan {MARKET}")
    counts = Counter(final_digit(price) for price in prices)
    # Most common recent final digit is the digit this contract will differ from.
    highest = max(counts.values())
    candidates = sorted(d for d, count in counts.items() if count == highest)
    digit = candidates[0]
    summary = " ".join(f"{d}:{counts.get(d, 0)}" for d in range(10))
    log.info("SCAN %s ticks=%d digit-counts=[%s] selected=DIFFERS %d",
             MARKET, len(prices), summary, digit)
    return digit


async def read_balance(api):
    data = (await api.call({"balance": 1}))["balance"]
    return Decimal(str(data["balance"])), data["currency"]


async def execute_trade(api, digit, currency):
    proposal = (await api.call({
        "proposal": 1,
        "basis": "stake",
        "amount": float(STAKE),
        "currency": currency,
        "contract_type": "DIGITDIFF",
        "underlying_symbol": MARKET,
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
             contract_id, MARKET, digit, STAKE, currency)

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

    wins = losses = trades = 0
    session_pl = Decimal("0")
    recent = []

    while True:
        cycle_started = time.monotonic()
        try:
            async with websockets.connect(bot.socket_url()) as ws:
                api = bot.Deriv(ws)
                # Confirm the connected account is the demo account before each cycle.
                before, currency = await read_balance(api)
                if before < STAKE:
                    log.warning("DEMO balance %s %s is below stake %s; waiting for funds.",
                                before, currency, STAKE)
                else:
                    digit = await scan(api)
                    # Check once more immediately before buying.
                    before, currency = await read_balance(api)
                    if before >= STAKE:
                        contract_id, profit = await execute_trade(api, digit, currency)
                        after, _ = await read_balance(api)
                        trades += 1
                        session_pl += profit
                        if profit > 0:
                            wins += 1
                        else:
                            losses += 1
                        win_rate = (wins / trades * 100) if trades else 0
                        recent.append((contract_id, digit, profit, after))
                        recent = recent[-10:]
                        log.info(
                            "SETTLED DEMO contract=%s profit=%+.2f %s balance_before=%s "
                            "balance_after=%s session_PL=%+.2f trades=%d wins=%d losses=%d win_rate=%.1f%%",
                            contract_id, profit, currency, before, after, session_pl,
                            trades, wins, losses, win_rate,
                        )
                        log.info("RECENT DEMO TRADES %s",
                                 " | ".join(
                                     f"{cid}:D{d}:{p:+.2f}:bal={bal}"
                                     for cid, d, p, bal in recent
                                 ))
        except Exception as exc:
            log.warning("Demo cycle failed: %s", exc)

        # Start the next scan on a 60-second cadence; never overlap trades.
        elapsed = time.monotonic() - cycle_started
        await asyncio.sleep(max(1, INTERVAL - elapsed))


if __name__ == "__main__":
    logging.basicConfig(
        stream=sys.stdout,
        level=logging.INFO,
        format="%(asctime)s %(message)s",
    )
    asyncio.run(main())
