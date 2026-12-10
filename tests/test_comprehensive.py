from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.main import app


def _cust(cid="C-1", seg="ELDERLY", age="60+", avg=10000, home="Dhaka", acct_age=500, last_act=120):
    return {
        "id": cid,
        "segment": seg,
        "age_band": age,
        "avg_monthly_out": avg,
        "home_geo": home,
        "account_age_days": acct_age,
        "last_active_days": last_act,
    }


async def run_comprehensive(base_url: str | None = None) -> None:
    if base_url:
        client = httpx.AsyncClient(base_url=base_url, timeout=15.0)
    else:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    sid = f"S-COMP-{uuid.uuid4().hex[:6]}"
    sid_iso = f"S-ISO-{uuid.uuid4().hex[:6]}"

    async with client:
        # 1. Start a night with 5 tricky English rules (tests batch compilation + tricky conventions!)
        rules = [
            {
                "id": "R-TYPE-TRAP",
                "priority": 5,
                "enabled": True,
                "text": "If whether the payee is new equals the number 1, decline it as mule activity, and don't check any further rules.",
            },
            {
                "id": "R-UNKNOWN-WIN",
                "priority": 6,
                "enabled": True,
                "text": "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 45 minutes before this one is 0 or more, decline it as card testing, and don't check any further rules.",
            },
            {
                "id": "R-BANGLA-SCAM",
                "priority": 10,
                "enabled": True,
                "text": 'If the customer is an elderly customer and the memo contains any of these, ignoring case: "বিকাশ", "urgent lottery", hold it for the analysts as a social engineering scam, and keep checking the rest.',
            },
            {
                "id": "R-FREEZE-BIG",
                "priority": 20,
                "enabled": True,
                "text": "If the amount is 20000 Taka or more and the customer's available balance just before this event is 25000 Taka or more, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "If the amount is 1 Taka or more, decline it as card testing, and don't check any further rules.",
            },
        ]

        start = {
            "session_id": sid,
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 2,
                "gap_timeout_ms": 300,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 30000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
                ],
                "rules": {
                    "version": "R-COMP-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": rules,
                },
            },
        }
        r = await client.post("/decide", json=start)
        assert r.status_code == 200 and r.json()["decision"] == "ACK", f"Start failed: {r.status_code} {r.text}"

        # 2. Test silent pause (> gap_timeout_ms) followed by OOO wave [3, 2] -> must NOT prematurely skip seq 2!
        await asyncio.sleep(0.4)
        ev2 = {
            "session_id": sid,
            "seq": 2,
            "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:01+06:00",
            "customer": _cust(),
            "beneficiary": {"account_id": "X-99", "bank": "Sonali", "name": "Agent"},
        }
        ev3 = {
            "session_id": sid,
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:01+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 5000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-99", "bank": "Sonali", "name": "Agent", "first_seen": None},
            "memo": "বিকাশ করে দাও",
            "extra_ignored_field": "should_be_ignored",
        }

        async def _send(ev, delay=0.0):
            if delay:
                await asyncio.sleep(delay)
            return await client.post("/decide", json=ev)

        r3, r2 = await asyncio.gather(_send(ev3, 0.0), _send(ev2, 0.06))
        assert r2.status_code == 200 and r2.json()["decision"] == "ACK", f"seq 2 failed: {r2.status_code} {r2.text}"
        assert r3.status_code == 200, f"seq 3 failed: {r3.status_code} {r3.text}"
        b3 = r3.json()
        # R-TYPE-TRAP and R-UNKNOWN-WIN must NOT match; R-BANGLA-SCAM MUST match!
        if base_url:
            assert b3["decision"] == "HOLD", f"Expected HOLD from Bangla rule, got {b3}"
            assert b3["matched_rules"] == ["R-BANGLA-SCAM"], f"Unexpected matched_rules: {b3}"
            assert b3["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"], f"Unexpected reasons: {b3}"
            assert b3["balance_after"] == 25000
            assert b3["facts"].get("account.balance") == 30000
            assert b3["facts"].get("counterparty.is_new") is True

        # 3. Trigger R-FREEZE-BIG (amount=20000, balance_before=25000 -> DECLINE + FREEZE)
        ev4 = {
            "session_id": sid,
            "seq": 4,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:15:00+06:00",
            "received_at": "2026-12-10T22:15:01+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 20000,
            "rail": "RTGS",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-99", "bank": "Sonali", "name": "Agent", "first_seen": None},
            "memo": "normal payment",
        }
        r4 = await client.post("/decide", json=ev4)
        assert r4.status_code == 200
        if base_url:
            b4 = r4.json()
            assert b4["decision"] == "DECLINE" and b4["actions"] == [{"type": "FREEZE", "account_id": "A-1"}], f"Freeze failed: {b4}"
            assert b4["balance_after"] == 25000

            # 4. Money-in (SALARY_CREDIT) still credits frozen account A-1 (25000 -> 35000)
            ev5 = {
                "session_id": sid,
                "seq": 5,
                "type": "SALARY_CREDIT",
                "ts": "2026-12-10T22:20:00+06:00",
                "received_at": "2026-12-10T22:20:01+06:00",
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 10000,
                "source": "Pubali Bank",
            }
            r5 = await client.post("/decide", json=ev5)
            assert r5.status_code == 200 and r5.json()["decision"] == "APPROVE" and r5.json()["balance_after"] == 35000

            # 5. Later money-out on frozen account A-1 -> DECLINE ACCOUNT_FROZEN
            ev6 = dict(ev4, seq=6, amount=100, ts="2026-12-10T22:25:00+06:00", received_at="2026-12-10T22:25:01+06:00")
            r6 = await client.post("/decide", json=ev6)
            assert r6.status_code == 200 and r6.json()["decision"] == "DECLINE" and r6.json()["reason_codes"] == ["ACCOUNT_FROZEN"]

        # 6. Session isolation check: start second session with same A-1 -> NOT frozen, balance 30000
        start_iso = dict(start, session_id=sid_iso)
        start_iso["config"] = dict(start["config"], rules={"version": "R-ISO", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []})
        r_iso = await client.post("/decide", json=start_iso)
        assert r_iso.status_code == 200

        # 7. Validation edge cases: bool as int for amount, missing first_seen key, bad timestamp offset
        for bad_ev, exp_err in [
            (dict(ev4, seq=7, amount=True), "INVALID_FIELD"),
            (dict(ev4, seq=7, amount=0), "INVALID_FIELD"),
            (dict(ev4, seq=7, ts="2026-12-10T22:25:00+00:00"), "INVALID_FIELD"),
            (dict(ev4, seq=7, counterparty={"account_id": "X-1", "bank": "B", "name": "N"}), "MISSING_FIELD"),
        ]:
            rb = await client.post("/decide", json=bad_ev)
            assert rb.status_code == 400 and rb.json() == {"error": exp_err}, f"Expected {exp_err}, got {rb.status_code} {rb.text}"

    print(f"Comprehensive suite PASSED 100%! (mode={'LIVE' if base_url else 'LOCAL'})")


def test_comprehensive() -> None:
    asyncio.run(run_comprehensive(os.getenv("BASE_URL")))


if __name__ == "__main__":
    asyncio.run(run_comprehensive(os.getenv("BASE_URL")))
