"""Real Over/Under payouts on R_75 and what each is worth on average."""
import asyncio
from differs_bt import STAKE, call


async def main():
    for kind, barriers in (("DIGITOVER", range(0, 9)), ("DIGITUNDER", range(1, 10))):
        for b in barriers:
            q = await call({"proposal": 1, "basis": "stake", "amount": STAKE, "currency": "USD",
                            "contract_type": kind, "underlying_symbol": "R_75",
                            "duration": 1, "duration_unit": "t", "barrier": str(b)})
            pay = float(q["proposal"]["payout"])
            p = (9 - b) / 10 if kind == "DIGITOVER" else b / 10
            print(f"ROW {kind[5:]} {b} chance={p:.0%} win=+{pay-STAKE:.2f} "
                  f"need={STAKE/pay:.1%} per100=${100*(p*pay-STAKE):+.2f}")
            await asyncio.sleep(1)


asyncio.run(main())
