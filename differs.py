"""Demo-only Deriv Digit Differs runner.

Scans Volatility 50 Index ticks every few seconds. It selects the most
frequent recent final digit as the digit to differ from, but only buys when
the empirical non-match rate is at least MIN_CONFIDENCE. A 1-second cooldown
separates trades, and every loss starts a 5-minute break. It
only connects to the demo account and reads the real Deriv demo balance.
"""
import asyncio
import logging
import os
import sys
import time
from collections import Counter
from decimal import Decimal, ROUND_UP

import bot

MARKETS = tuple(dict.fromkeys(x.strip() for x in os.environ.get("MARKETS", "R_10,R_25,R_50,R_75,R_100").split(",") if x.strip()))
STAKE = Decimal(os.environ.get("STAKE", "0.35"))
SCAN_TICKS = max(30, int(os.environ.get("SCAN_TICKS", "100")))
SCAN_INTERVAL = max(1, int(os.environ.get("SCAN_INTERVAL", "1")))
TRADE_COOLDOWN = 1  # at most one new trade per second; settlement takes longer
# Saved on disk so a restart does not add an extra trade.
LAST_TRADE_FILE = os.environ.get("LAST_TRADE_FILE", "last_trade.txt")
MIN_CONFIDENCE = Decimal(os.environ.get("MIN_CONFIDENCE", "83"))
SETTLE_TIMEOUT = 35
# Loss recovery (demo only): after a Differs loss, the next stake is sized to win
# it back. Capped, because each step is about 18 times the one before.
RECOVERY_STEPS = 2
RECOVERY_WAIT = 1  # the 5-minute loss break below is what applies after a loss
# After every loss the bot stops completely (no connection for scanning, no trades)
# and runs one service check. Saved on disk so a restart cannot cut the break short.
LOSS_PAUSE = 5 * 60
PAUSE_FILE = os.environ.get("PAUSE_FILE", "pause_until.txt")
RECOVERY_MIN_CONFIDENCE = Decimal("89")  # 90 almost never occurs
RECOVERY_FILE = os.environ.get("RECOVERY_FILE", "recovery.txt")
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


# Recovery signal chosen on the trade page; read before every decision.
SIGNAL_FILE = os.environ.get("SIGNAL_FILE", "recovery_signal.txt")


def chosen_recovery():
    try:
        with open(SIGNAL_FILE) as f:
            value = f.read().strip()
        if value in ("86", "87", "88", "89"):
            return Decimal(value)
    except OSError:
        pass
    return RECOVERY_MIN_CONFIDENCE


def load_recovery():
    try:
        with open(RECOVERY_FILE) as f:
            step, lost = f.read().split()
        return int(step), Decimal(lost)
    except (OSError, ValueError, ArithmeticError):
        return 0, Decimal("0")


def save_recovery(step, lost):
    with open(RECOVERY_FILE, "w") as f:
        f.write(f"{step} {lost}")


def next_recovery(step, lost, stake, profit):
    """Return (step, lost) after a settled trade."""
    if profit > 0 or step >= RECOVERY_STEPS:
        return 0, Decimal("0")
    return step + 1, lost + (-profit if profit < 0 else stake)


async def recovery_stake(api, market, digit, currency, lost):
    """Stake whose win covers the loss plus one normal 0.02 profit."""
    if not lost:
        return STAKE
    probe = (await api.call({
        "proposal": 1, "basis": "stake", "amount": 100, "currency": currency,
        "contract_type": "DIGITDIFF", "underlying_symbol": market,
        "duration": 1, "duration_unit": "t", "barrier": str(digit),
    }))["proposal"]
    ratio = (Decimal(str(probe["payout"])) - 100) / 100
    return ((lost + Decimal("0.02")) / ratio).quantize(Decimal("0.01"), rounding=ROUND_UP)


async def execute_trade(api, market, digit, currency, stake):
    proposal = (await api.call({
        "proposal": 1,
        "basis": "stake",
        "amount": float(stake),
        "currency": currency,
        "contract_type": "DIGITDIFF",
        "underlying_symbol": market,
        "duration": 1,
        "duration_unit": "t",
        "barrier": str(digit),
    }))["proposal"]
    bought = (await api.call({
        "buy": proposal["id"],
        "price": float(stake),
    }))["buy"]
    contract_id = bought["contract_id"]
    log.info("OPENED DEMO contract=%s market=%s target=DIFFERS %d stake=%s %s",
             contract_id, market, digit, stake, currency)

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


def last_trade_time():
    try:
        with open(LAST_TRADE_FILE) as f:
            return float(f.read())
    except (OSError, ValueError):
        return 0.0



def pause_left():
    try:
        with open(PAUSE_FILE) as f:
            return max(0.0, float(f.read()) - time.time())
    except (OSError, ValueError):
        return 0.0


def set_pause(seconds):
    with open(PAUSE_FILE, "w") as f:
        f.write(str(time.time() + seconds))


async def service_break(websockets, left):
    """One connection and balance check, then stay idle for the rest of the break."""
    log.info("SERVICE BREAK after a loss: no scanning or trading for %.0fs.", left)
    try:
        async with websockets.connect(bot.socket_url()) as ws:
            balance, currency = await read_balance(bot.Deriv(ws))
        log.info("SERVICE CHECK OK: connected to Deriv demo, balance %s %s.", balance, currency)
    except Exception as exc:
        log.warning("SERVICE CHECK FAILED: %s", exc)
    await asyncio.sleep(pause_left())
    log.info("SERVICE BREAK over: scanning again.")


# US stock indices use Rise/Fall digital options (CALL/PUT), not Digit Differs.
US_INDEX_NAMES = tuple(x.strip() for x in os.environ.get(
    "US_INDEXES", "US SP 500,US Tech 100,Wall Street 30"
).split(",") if x.strip())
US_DURATION_MINUTES = max(1, int(os.environ.get("US_DURATION_MINUTES", "5")))
US_MIN_ADX = Decimal(os.environ.get("US_MIN_ADX", "16"))
US_SETTLE_TIMEOUT = US_DURATION_MINUTES * 60 + 90


def normalise_market_name(value):
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def duration_seconds(value):
    if not value:
        return None
    raw = str(value).strip().lower()
    try:
        amount = float(raw[:-1])
    except (TypeError, ValueError):
        return None
    scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(raw[-1:])
    return amount * scale if scale else None


async def discover_us_markets(api):
    """Resolve Deriv symbol codes and verify CALL/PUT + configured expiry."""
    rows = (await api.call({"active_symbols": "full"})).get("active_symbols", [])
    aliases = {
        "ussp500": {"ussp500", "us500"},
        "ustech100": {"ustech100", "us100"},
        "wallstreet30": {"wallstreet30", "us30"},
    }
    wanted = {normalise_market_name(name): name for name in US_INDEX_NAMES}
    found = {}
    for row in rows:
        label = (row.get("underlying_symbol_name") or row.get("display_name")
                 or row.get("symbol") or "")
        key = normalise_market_name(label)
        canonical = next((name for name, keys in aliases.items()
                          if key in keys or key == name), None)
        requested = wanted.get(canonical) if canonical else None
        if not requested or requested in found:
            continue
        symbol = row.get("underlying_symbol") or row.get("symbol")
        if not symbol:
            continue
        try:
            available = (await api.call({"contracts_for": symbol})
                         ).get("contracts_for", {}).get("available", [])
            valid = {}
            inventory = sorted({
                (str(item.get("contract_type")), str(item.get("min_contract_duration") or "?"),
                 str(item.get("max_contract_duration") or "?"))
                for item in available
            })
            log.info("US CONTRACT INVENTORY name=%s symbol=%s offers=%s",
                     requested, symbol, inventory)
            for contract in available:
                kind = contract.get("contract_type")
                if kind not in ("CALL", "PUT"):
                    continue
                low = duration_seconds(contract.get("min_contract_duration"))
                high = duration_seconds(contract.get("max_contract_duration"))
                expiry = US_DURATION_MINUTES * 60
                if low is not None and expiry < low:
                    continue
                if high is not None and expiry > high:
                    continue
                valid[kind] = True
            if valid.get("CALL") and valid.get("PUT"):
                found[requested] = symbol
                log.info("US OPTIONS READY name=%s symbol=%s contracts=CALL/PUT expiry=%dm",
                         requested, symbol, US_DURATION_MINUTES)
            else:
                log.warning("US index skipped name=%s symbol=%s: CALL/PUT %dm not both available",
                            requested, symbol, US_DURATION_MINUTES)
        except Exception as exc:
            log.warning("US index check failed name=%s symbol=%s error=%s",
                        requested, symbol, exc)
    for name in US_INDEX_NAMES:
        if name not in found:
            log.warning("US index unavailable on this demo account: %s", name)
    return [(name, found[name]) for name in US_INDEX_NAMES if name in found]


async def get_us_signal(api, symbol, now):
    """Reuse PlanB's closed-candle EMA/RSI/ADX signal for directional CALL/PUT."""
    previous = bot.SYMBOL
    bot.SYMBOL = symbol
    try:
        m5 = await bot.candles(api, 300, now)
        m15 = await bot.candles(api, 900, now)
    finally:
        bot.SYMBOL = previous
    if len(m5) < 300 or len(m15) < bot.TSLOW + 5:
        return None
    if now - (int(m5[-1]["epoch"]) + 300) > 900:
        return None
    side, info = bot.signal(m5, m15)
    # Deriv Rise is PUT; Deriv Fall is CALL.
    if side == "MULTUP":
        return "PUT", info
    if side == "MULTDOWN":
        return "CALL", info
    return None


async def execute_us_trade(api, market, contract_type, currency):
    proposal = (await api.call({
        "proposal": 1, "basis": "stake", "amount": float(STAKE),
        "currency": currency, "contract_type": contract_type,
        "underlying_symbol": market, "duration": US_DURATION_MINUTES,
        "duration_unit": "m",
    }))["proposal"]
    bought = (await api.call({"buy": proposal["id"], "price": float(STAKE)}))["buy"]
    contract_id = bought["contract_id"]
    log.info("OPENED DEMO contract=%s market=%s direction=%s expiry=%dm stake=%s %s",
             contract_id, market, contract_type, US_DURATION_MINUTES, STAKE, currency)
    deadline = time.monotonic() + US_SETTLE_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(2)
        contract = (await api.call({
            "proposal_open_contract": 1, "contract_id": contract_id,
        }))["proposal_open_contract"]
        if contract.get("is_sold"):
            return contract_id, Decimal(str(contract.get("profit", "0")))
    raise RuntimeError(f"US options contract {contract_id} did not settle in time")


async def us_fallback_trade(api, us_markets):
    """Try US indices when no synthetic market meets the existing threshold."""
    if not us_markets:
        return
    now = int((await api.call({"time": 1}))["time"])
    candidates = []
    for name, symbol in us_markets:
        try:
            result = await get_us_signal(api, symbol, now)
            if result:
                direction, info = result
                if Decimal(str(info["adx"])) >= US_MIN_ADX:
                    score = float(info["adx"]) + abs(float(info["rsi"]) - 50.0) * 0.1
                    candidates.append((score, name, symbol, direction, info))
                else:
                    log.info("US signal rejected name=%s ADX=%.1f below %.1f",
                             name, info["adx"], US_MIN_ADX)
            else:
                log.info("US scan name=%s: no fresh directional signal", name)
        except Exception as exc:
            log.warning("US scan failed name=%s error=%s", name, exc)
    if not candidates:
        return
    score, name, symbol, direction, info = max(candidates, key=lambda item: item[0])
    log.info("US INDEX COMPETITION winner=%s symbol=%s direction=%s rank_score=%.1f RSI=%.1f ADX=%.1f",
             name, symbol, direction, score, info["rsi"], info["adx"])
    wait = TRADE_COOLDOWN - (time.time() - last_trade_time())
    if wait > 0:
        log.info("SKIP US TRADE: resting, next trade in %.0fs.", wait)
        return
    before, currency = await read_balance(api)
    if before < STAKE:
        log.warning("DEMO balance %s %s is below stake %s; skipping US trade.",
                    before, currency, STAKE)
        return
    with open(LAST_TRADE_FILE, "w") as f:
        f.write(str(time.time()))
    set_pause(US_SETTLE_TIMEOUT + LOSS_PAUSE)
    contract_id, profit = await execute_us_trade(api, symbol, direction, currency)
    set_pause(0 if profit > 0 else LOSS_PAUSE)
    after, _ = await read_balance(api)
    log.info("SETTLED DEMO contract=%s market=%s direction=%s profit=%+.2f %s balance_before=%s balance_after=%s",
             contract_id, name, direction, profit, currency, before, after)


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

    while True:
        cycle_started = time.monotonic()
        left = pause_left()
        if left > 0:
            await service_break(websockets, left)
            continue
        try:
            async with websockets.connect(bot.socket_url()) as ws:
                api = bot.Deriv(ws)
                try:
                    us_markets = await discover_us_markets(api)
                except Exception as exc:
                    us_markets = []
                    log.warning("US index discovery failed; synthetic markets remain active: %s", exc)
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
                        log.warning("No synthetic market produced a usable signal; checking US indices.")
                        await us_fallback_trade(api, us_markets)
                    else:
                        confidence, window, market, digit = max(
                            ranked, key=lambda item: (item[0], item[1])
                        )
                        recovering = load_recovery()[0] > 0
                        minimum = chosen_recovery() if recovering else MIN_CONFIDENCE
                        board = " | ".join(
                            f"{m}:D{d}={score:.1f}%/{w}t"
                            for score, w, m, d in ranked
                        )
                        log.info(
                            "MARKET COMPETITION [%s] WINNER=%s DIFFERS %d "
                            "window=%dt empirical_confidence=%.1f%% required=%.1f%%",
                            board, market, digit, window, confidence, minimum,
                        )
                        if recovering and confidence < minimum:
                            log.info("RECOVERY waiting for a %.0f%% signal, best is %.1f%%.",
                                     minimum, confidence)
                        elif confidence < minimum:
                            log.info(
                                "SKIP SYNTHETIC TRADE: best signal %.1f%% is below %.1f%% threshold; checking US indices.",
                                confidence, minimum,
                            )
                            await us_fallback_trade(api, us_markets)
                        else:
                            cooldown = RECOVERY_WAIT if recovering else TRADE_COOLDOWN
                            wait = cooldown - (time.time() - last_trade_time())
                            if wait > 0:
                                log.info("SKIP TRADE: resting, next trade in %.0fs.", wait)
                            else:
                                before, currency = await read_balance(api)
                                step, lost = load_recovery()
                                stake = await recovery_stake(api, market, digit, currency, lost)
                                if step and before < stake:
                                    # Too little money to recover: give up on that loss.
                                    log.warning("RECOVERY dropped: stake %s is above balance %s %s; leaving the loss of %s.",
                                                stake, before, currency, lost)
                                    save_recovery(0, Decimal("0"))
                                    step, lost, stake = 0, Decimal("0"), STAKE
                                    if confidence < MIN_CONFIDENCE:
                                        continue  # a normal trade needs the normal signal
                                if before >= stake:
                                    # Saved before buying, so an error cannot cause a repeat.
                                    with open(LAST_TRADE_FILE, "w") as f:
                                        f.write(str(time.time()))
                                    # Reset first: an unknown result must not repeat a big stake.
                                    save_recovery(0, Decimal("0"))
                                    # Assume a loss until the result is known.
                                    set_pause(SETTLE_TIMEOUT + LOSS_PAUSE)
                                    if step:
                                        log.info("RECOVERY step %d of %d: stake=%s to win back %s",
                                                 step, RECOVERY_STEPS, stake, lost)
                                    contract_id, profit = await execute_trade(
                                        api, market, digit, currency, stake
                                    )
                                    save_recovery(*next_recovery(step, lost, stake, profit))
                                    set_pause(0 if profit > 0 else LOSS_PAUSE)
                                    after, _ = await read_balance(api)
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
