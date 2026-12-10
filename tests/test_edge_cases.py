from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.main import app


def _base_customer(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
        "account_age_days": 365,
        "last_active_days": 1,
    }


def _session_start(sid: str, rules: list, hold_cap: int = 1, gap_ms: int = 200) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules,
            },
        },
    }


async def run_edge_cases() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Validation 400 errors
        r = await client.post("/decide", content=b"{not-json", headers={"content-type": "application/json"})
        assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

        r = await client.post("/decide", json={"session_id": "S-NOPE", "seq": 1, "type": "UNKNOWN_EVT", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_TYPE"}

        r = await client.post("/decide", json={"session_id": "S-NOPE", "seq": 2, "type": "SESSION_END", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_SESSION"}

        # Start session S-EDGE with hold_cap=1 and a HOLD rule on amount >= 5000
        rules = [
            {
                "id": "R-HOLD-1",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 5000 Taka, hold it for the analysts as mule activity, and don't check any further rules.",
            }
        ]
        r = await client.post("/decide", json=_session_start("S-EDGE", rules, hold_cap=1, gap_ms=200))
        assert r.status_code == 200 and r.json()["decision"] == "ACK"

        # 2. UNKNOWN_ACCOUNT (must not consume seq 2)
        bad_acc = {
            "session_id": "S-EDGE",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": _base_customer(),
            "account_id": "A-999",
            "amount": 1000,
            "biller_category": "ELECTRICITY",
        }
        r = await client.post("/decide", json=bad_acc)
        assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_ACCOUNT"}

        # 3. Valid INTERNAL transfer at seq 2 -> HOLD (balance 10000 -> 4000, A-2 still 5000)
        tr_hold = {
            "session_id": "S-EDGE",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:06:00+06:00",
            "received_at": "2026-12-10T22:06:00+06:00",
            "customer": _base_customer(),
            "account_id": "A-1",
            "amount": 6000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "Byte City Bank", "name": "B", "first_seen": None},
        }
        r = await client.post("/decide", json=tr_hold)
        assert r.status_code == 200 and r.json()["decision"] == "HOLD" and r.json()["balance_after"] == 4000

        # 4. Duplicate seq 2 (exact same payload -> exact cached response)
        r_dup = await client.post("/decide", json=tr_hold)
        assert r_dup.status_code == 200 and r_dup.json() == r.json()

        # 5. PAYLOAD_MISMATCH on seq 2
        tr_diff = dict(tr_hold, amount=7000)
        r_mis = await client.post("/decide", json=tr_diff)
        assert r_mis.status_code == 409 and r_mis.json() == {"error": "PAYLOAD_MISMATCH"}

        # 6. Hold capacity exceeded in same hour (seq 3: BILL_PAY 5000 on A-2 -> rule says HOLD, capacity=1 used -> APPROVE + HOLD_CAPACITY_EXCEEDED)
        bp_cap = {
            "session_id": "S-EDGE",
            "seq": 3,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00",
            "customer": _base_customer("C-2"),
            "account_id": "A-2",
            "amount": 5000,
            "biller_category": "GAS",
        }
        r = await client.post("/decide", json=bp_cap)
        assert r.status_code == 200
        assert r.json()["decision"] == "APPROVE"
        assert r.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r.json()["matched_rules"] == ["R-HOLD-1"]
        assert r.json()["balance_after"] == 0

        # 7. ANALYST_VERDICT LEGIT on seq 2 -> credits INTERNAL receiver A-2 (0 -> 6000)
        verdict = {
            "session_id": "S-EDGE",
            "seq": 4,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:12:00+06:00",
            "received_at": "2026-12-10T22:12:00+06:00",
            "ref_seq": 2,
            "verdict": "LEGIT",
        }
        r = await client.post("/decide", json=verdict)
        assert r.status_code == 200 and r.json()["decision"] == "ACK"

        # Verify A-2 now has 6000 by spending 4000
        bp_check = dict(bp_cap, seq=5, ts="2026-12-10T22:13:00+06:00", received_at="2026-12-10T22:13:00+06:00", amount=4000)
        r = await client.post("/decide", json=bp_check)
        assert r.status_code == 200 and r.json()["decision"] == "APPROVE" and r.json()["balance_after"] == 2000

        # 8. Gap timeout + STALE_SEQ (skip seq 6, send seq 7, then send seq 6 late)
        seq7 = dict(bp_cap, seq=7, ts="2026-12-10T22:15:00+06:00", received_at="2026-12-10T22:15:00+06:00", amount=1000)
        r7 = await client.post("/decide", json=seq7)
        assert r7.status_code == 200 and r7.json()["balance_after"] == 1000

        seq6 = dict(bp_cap, seq=6, ts="2026-12-10T22:14:00+06:00", received_at="2026-12-10T22:14:00+06:00", amount=500)
        r6 = await client.post("/decide", json=seq6)
        assert r6.status_code == 409 and r6.json() == {"error": "STALE_SEQ"}

        # 9. Concurrent rush hour on A-1 (balance 4000): 4 concurrent 1500 withdrawals -> first 2 APPROVE, last 2 INSUFFICIENT_FUNDS
        r_conc = await asyncio.gather(
            *(
                client.post(
                    "/decide",
                    json={
                        "session_id": "S-EDGE",
                        "seq": 8 + k,
                        "type": "BILL_PAY",
                        "ts": f"2026-12-10T22:2{k}:00+06:00",
                        "received_at": f"2026-12-10T22:2{k}:00+06:00",
                        "customer": _base_customer("C-1"),
                        "account_id": "A-1",
                        "amount": 1500,
                        "biller_category": "WATER",
                    },
                )
                for k in range(4)
            )
        )
        decisions = [resp.json()["decision"] for resp in r_conc]
        balances = [resp.json()["balance_after"] for resp in r_conc]
        assert decisions == ["APPROVE", "APPROVE", "DECLINE", "DECLINE"], f"Got {decisions}"
        assert balances == [2500, 1000, 1000, 1000], f"Got {balances}"


def test_edge_cases() -> None:
    asyncio.run(run_edge_cases())


if __name__ == "__main__":
    asyncio.run(run_edge_cases())
    print("All edge cases PASSED 100%!")
