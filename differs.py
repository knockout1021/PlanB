"""Demo-only Deriv Even/Odd runner (the file keeps its old name for the deploy).

Looks at the last digits of recent Volatility ticks and, when one parity (even
or odd) has filled at least MIN_CONFIDENCE percent of a window, buys the other
one. The signal describes past ticks only; it does not change the next tick's
odds. After a loss the stake grows until the money lost is won back, with no
step limit and no break. It only connects to the demo account.
"""
import asyncio
import logging
import os
import sys
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP

import bot

MARKETS = tuple(dict.fromkeys(x.strip() for x in os.environ.get("MARKETS", "R_10,R_25,R_50,R_75,R_100").split(",") if x.strip()))
STAKE = Decimal(os.environ.get("STAKE", "0.35"))
SCAN_TICKS = max(30, int(os.environ.get("SCAN_TICKS", "100")))
SCAN_INTERVAL = max(1, int(os.environ.get("SCAN_INTERVAL", "1")))
TRADE_COOLDOWN = 1  # at most one new trade per second; settlement takes longer
# Saved on disk so a restart does not add an extra trade.
LAST_TRADE_FILE = os.environ.get("LAST_TRADE_FILE", "last_trade.txt")
MIN_CONFIDENCE = Decimal(os.environ.get("MIN_CONFIDENCE", "60"))
SETTLE_TIMEOUT = 35
# Loss recovery (demo only): after a loss, the next stake is sized to win the
# money back. There is no step limit: each stake is about twice the one before,
# and it only stops when the balance (or Deriv) cannot take the next stake.
RECOVERY_WAIT = 1
RECOVERY_MIN_CONFIDENCE = Decimal("60")
RECOVERY_FILE = os.environ.get("RECOVERY_FILE", "recovery_evenodd.txt")
# The contract now open, so a dropped connection or restart cannot lose its result.
OPEN_FILE = os.environ.get("OPEN_FILE", "open_trade.txt")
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

    # Each window is a candidate: how one-sided is even against odd in it?
    windows = [n for n in (30, 50, 75, 100) if n <= len(prices)]
    candidates = []
    for window in windows:
        digits = [final_digit(price, pip_size) for price in prices[-window:]]
        evens = sum(d % 2 == 0 for d in digits)
        majority = max(evens, window - evens)
        side = "ODD" if evens * 2 >= window else "EVEN"  # bet against the majority
        candidates.append((Decimal(majority * 100) / Decimal(window), window, side))

    # Highest share wins; ties prefer the larger sample.
    confidence, window, side = max(candidates, key=lambda item: (item[0], item[1]))
    board = " | ".join(f"{size}t:{s}={score:.1f}%" for score, size, s in candidates)
    log.info(
        "SIGNAL CANDIDATES market=%s [%s] winner=%s window=%dt signal=%.1f%% required=%.1f%%",
        market, board, side, window, confidence, MIN_CONFIDENCE,
    )
    return side, confidence, window


async def read_balance(api):
    data = (await api.call({"balance": 1}))["balance"]
    return Decimal(str(data["balance"])), data["currency"]


# Recovery signal chosen on the trade page; read before every decision.
SIGNAL_FILE = os.environ.get("SIGNAL_FILE", "recovery_signal.txt")


def chosen_recovery():
    try:
        with open(SIGNAL_FILE) as f:
            value = f.read().strip()
        if value in ("60", "63", "66", "70"):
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
    if profit > 0:
        return 0, Decimal("0")
    return step + 1, lost + (-profit if profit < 0 else stake)


async def recovery_stake(api, market, side, currency, lost):
    """Stake whose win covers the loss plus one normal win."""
    if not lost:
        return STAKE
    probe = (await api.call({
        "proposal": 1, "basis": "stake", "amount": 100, "currency": currency,
        "contract_type": "DIGIT" + side, "underlying_symbol": market,
        "duration": 1, "duration_unit": "t",
    }))["proposal"]
    ratio = (Decimal(str(probe["payout"])) - 100) / 100
    normal_win = (STAKE * ratio).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return ((lost + normal_win) / ratio).quantize(Decimal("0.01"), rounding=ROUND_UP)


async def execute_trade(api, market, side, currency, stake):
    proposal = (await api.call({
        "proposal": 1,
        "basis": "stake",
        "amount": float(stake),
        "currency": currency,
        "contract_type": "DIGIT" + side,
        "underlying_symbol": market,
        "duration": 1,
        "duration_unit": "t",
    }))["proposal"]
    bought = (await api.call({
        "buy": proposal["id"],
        "price": float(stake),
    }))["buy"]
    contract_id = bought["contract_id"]
    log.info("OPENED DEMO contract=%s market=%s target=%s stake=%s %s",
             contract_id, market, side, stake, currency)

    with open(OPEN_FILE, "w") as f:
        f.write(f"{contract_id} {stake}")
    return contract_id, await wait_result(api, contract_id)


async def wait_result(api, contract_id):
    """Poll one contract until it is sold and return its profit."""
    deadline = time.monotonic() + SETTLE_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(1)
        contract = (await api.call({
            "proposal_open_contract": 1,
            "contract_id": contract_id,
        }))["proposal_open_contract"]
        if contract.get("is_sold"):
            return Decimal(str(contract.get("profit", "0")))
    raise RuntimeError(f"Contract {contract_id} did not settle within {SETTLE_TIMEOUT}s")


def open_trade():
    try:
        with open(OPEN_FILE) as f:
            contract_id, stake = f.read().split()
        return int(contract_id), Decimal(stake)
    except (OSError, ValueError, ArithmeticError):
        return None


def close_trade():
    try:
        os.remove(OPEN_FILE)
    except FileNotFoundError:
        pass


def record_result(stake, profit):
    """Update the money still to win back, then forget the open contract."""
    step, lost = load_recovery()
    save_recovery(*next_recovery(step, lost, stake, profit))
    close_trade()


def last_trade_time():
    try:
        with open(LAST_TRADE_FILE) as f:
            return float(f.read())
    except (OSError, ValueError):
        return 0.0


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
    contract_id, profit = await execute_us_trade(api, symbol, direction, currency)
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
    unread = 0  # failed attempts to read an open contract

    while True:
        cycle_started = time.monotonic()
        try:
            async with websockets.connect(bot.socket_url()) as ws:
                api = bot.Deriv(ws)
                pending = open_trade()
                if pending:
                    # Find out how the last trade ended before placing another.
                    contract_id, pending_stake = pending
                    try:
                        profit = await wait_result(api, contract_id)
                    except RuntimeError as exc:
                        unread += 1
                        if unread < 5:
                            raise
                        log.warning("Gave up reading contract=%s: %s", contract_id, exc)
                        close_trade()
                    else:
                        record_result(pending_stake, profit)
                        log.info("LATE RESULT contract=%s profit=%+.2f", contract_id, profit)
                    unread = 0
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
                            side, confidence, window = await scan(api, market)
                            ranked.append((confidence, window, market, side))
                        except Exception as exc:
                            log.warning("Market scan failed market=%s error=%s", market, exc)
                    if not ranked:
                        log.warning("No synthetic market produced a usable signal; checking US indices.")
                        await us_fallback_trade(api, us_markets)
                    else:
                        confidence, window, market, side = max(
                            ranked, key=lambda item: (item[0], item[1])
                        )
                        recovering = load_recovery()[0] > 0
                        minimum = chosen_recovery() if recovering else MIN_CONFIDENCE
                        board = " | ".join(
                            f"{m}:{d}={score:.1f}%/{w}t"
                            for score, w, m, d in ranked
                        )
                        log.info(
                            "MARKET COMPETITION [%s] WINNER=%s %s "
                            "window=%dt empirical_confidence=%.1f%% required=%.1f%%",
                            board, market, side, window, confidence, minimum,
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
                                stake = await recovery_stake(api, market, side, currency, lost)
                                if step and before < stake:
                                    # Too little money to recover: give up on that loss.
                                    log.warning("RECOVERY dropped: stake %s is above balance %s %s; leaving the loss of %s.",
                                                stake, before, currency, lost)
                                    save_recovery(0, Decimal("0"))
                                    step, lost, stake = 0, Decimal("0"), STAKE
                                    if confidence < MIN_CONFIDENCE:
                                        continue  # a normal trade needs the normal signal
                                if before >= stake:
                                    # Start of the 1-second cooldown.
                                    with open(LAST_TRADE_FILE, "w") as f:
                                        f.write(str(time.time()))
                                    if step:
                                        log.info("RECOVERY step %d: stake=%s to win back %s",
                                                 step, stake, lost)
                                    try:
                                        contract_id, profit = await execute_trade(
                                            api, market, side, currency, stake
                                        )
                                    except RuntimeError as exc:
                                        refused = any(w in str(exc).lower() for w in ("stake", "payout"))
                                        if step and refused and not open_trade():
                                            log.warning("RECOVERY dropped: Deriv refused stake %s (%s); leaving the loss of %s.",
                                                        stake, exc, lost)
                                            save_recovery(0, Decimal("0"))
                                        raise
                                    record_result(stake, profit)
                                    after, _ = await read_balance(api)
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
