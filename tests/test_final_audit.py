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

from app.core.evaluator import eval_condition, evaluate_ruleset
from app.core.features import compute_builtin_fact, compute_feature
from app.main import app


def _cust(cid="C-1", home="Dhaka", avg=10000):
    return {
        "id": cid,
        "segment": "GENERAL",
        "age_band": "26-35",
        "avg_monthly_out": avg,
        "home_geo": home,
        "account_age_days": 400,
        "last_active_days": 2,
    }


def test_operators_and_features_unit() -> None:
    # 1. Operator edge cases (Rule Language §1.4)
    ev = {
        "type": "TRANSFER",
        "ts": "2026-12-10T23:30:00+06:00",
        "account_id": "A-1",
        "amount": 2500,
        "geo": "Sylhet",
        "memo": "",
        "customer": _cust(avg=0),
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-08"},
    }
    hist = [
        {"type": "BENEFICIARY_ADD", "ts": "2026-12-10T23:15:30+06:00", "customer": _cust(), "beneficiary": {"account_id": "X-1", "bank": "B", "name": "N"}},
        {"type": "PASSWORD_RESET", "ts": "2026-12-10T23:00:00+06:00", "customer": _cust(), "device_id": "D-1", "method": "CALL_CENTER"},
        {"type": "DEVICE_CHANGE", "ts": "2026-12-10T23:10:00+06:00", "customer": _cust(), "old_device_id": "D-0", "new_device_id": "D-1"},
        {"type": "LOGIN", "ts": "2026-12-10T23:20:00+06:00", "customer": _cust(), "device_id": "D-1", "geo": "Sylhet", "success": True},
        {"type": "TRANSFER", "ts": "2026-12-10T23:25:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 12000, "device_id": "D-1", "counterparty": {"account_id": "X-1", "first_seen": None}, "memo": "old memo"},
        {"type": "MFS_CASHOUT", "ts": "2026-12-10T23:26:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 3000, "agent_id": "AG-1", "geo": "Sylhet", "memo": "cash memo"},
        {"type": "CARD_TXN", "ts": "2026-12-10T23:27:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 50, "card_id": "CARD-1", "merchant": {"id": "M-1", "category": "GROCERY", "country": "US"}, "entry_mode": "ONLINE"},
    ]
    cache = {}
    # Empty groups
    assert eval_condition({"all": []}, ev, hist, 50000, set(), cache) is True
    assert eval_condition({"any": []}, ev, hist, 50000, set(), cache) is False
    # Empty string is PRESENT, not missing; contains_any([""]) is True
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, ev, hist, 50000, set(), cache) is False
    assert eval_condition({"fact": "event.memo", "op": "contains_any", "value": [""]}, ev, hist, 50000, set(), cache) is True
    # Missing fact -> neq and not_in are FALSE; wrapped in not -> TRUE
    assert eval_condition({"fact": "event.merchant.country", "op": "neq", "value": "BD"}, ev, hist, 50000, set(), cache) is False
    assert eval_condition({"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]}, ev, hist, 50000, set(), cache) is False
    assert eval_condition({"not": {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]}}, ev, hist, 50000, set(), cache) is True
    # Empty array: in is False, not_in is True (on present fact), False (on missing fact)
    assert eval_condition({"fact": "event.geo", "op": "in", "value": []}, ev, hist, 50000, set(), cache) is False
    assert eval_condition({"fact": "event.geo", "op": "not_in", "value": []}, ev, hist, 50000, set(), cache) is True
    assert eval_condition({"fact": "event.card_id", "op": "not_in", "value": []}, ev, hist, 50000, set(), cache) is False
    # Strict bool vs int
    assert eval_condition({"fact": "txn.geo_is_home", "op": "eq", "value": 0}, ev, hist, 50000, set(), cache) is False
    assert eval_condition({"fact": "txn.geo_is_home", "op": "eq", "value": False}, ev, hist, 50000, set(), cache) is True

    # 2. Built-in facts
    assert compute_builtin_fact("txn.hour", ev, hist, 50000, set()) == 23
    assert compute_builtin_fact("txn.geo_is_home", ev, hist, 50000, set()) is False
    assert compute_builtin_fact("txn.amount_pct_of_monthly_avg", ev, hist, 50000, set()) == 250000  # avg=0 -> max(1, 0)
    assert compute_builtin_fact("counterparty.is_new", ev, hist, 50000, set()) is False
    assert compute_builtin_fact("counterparty.first_seen_days", ev, hist, 50000, set()) == 2
    assert compute_builtin_fact("counterparty.confirmed_fraud", ev, hist, 50000, {"X-1"}) is True
    assert compute_builtin_fact("counterparty.mins_since_beneficiary_add", ev, hist, 50000, set()) == 14  # 14m30s floored

    # 3. History features spot-checks
    assert compute_feature("f.last_memo", ev, hist) == "old memo"
    assert compute_feature("f.last_out_memo", ev, hist) == "cash memo"
    assert compute_feature("f.last_reset_method", ev, hist) == "CALL_CENTER"
    assert compute_feature("f.new_device", ev, hist) == "D-1"
    assert compute_feature("f.mins_since_reset", ev, hist) == 30
    assert compute_feature("f.mins_since_device_change", ev, hist) == 20
    assert compute_feature("f.mins_since_login", ev, hist) == 10
    assert compute_feature("f.mins_since_out", ev, hist) == 3
    assert compute_feature("f.out_count_10m", ev, hist) == 3
    assert compute_feature("f.out_sum_30m", ev, hist) == 15050
    assert compute_feature("f.out_sum_30m_inc", ev, hist) == 17550
    assert compute_feature("f.out_new_sum_90m", ev, hist) == 12000
    assert compute_feature("f.tr_max_60m", ev, hist) == 12000
    assert compute_feature("f.agents_90m", ev, hist) == 1
    assert compute_feature("f.cp_senders_30m", ev, hist) == 1
    assert compute_feature("f.payers_60m", ev, hist) == 1

    # Card features on a CARD_TXN event
    card_ev = {
        "type": "CARD_TXN",
        "ts": "2026-12-10T23:31:00+06:00",
        "account_id": "A-1",
        "amount": 500,
        "card_id": "CARD-1",
        "customer": _cust(),
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "US"},
        "entry_mode": "ONLINE",
    }
    assert compute_feature("f.small_card_10m", card_ev, hist) == 1
    assert compute_feature("f.card_max_30m", card_ev, hist) == 50
    assert compute_feature("f.card_max_120m", card_ev, hist) == 500
    assert compute_builtin_fact("txn.geo_is_home", card_ev, hist, 50000, set()) is None

    # 4. Priority tie-breaking by id ascending code-point order + multi-rule combination
    rs = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "compiled_rules": [
            {"id": "R-B", "priority": 10, "enabled": True, "when": {"all": []}, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True}, "stop": False},
            {"id": "R-A", "priority": 10, "enabled": True, "when": {"all": []}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
        ],
    }
    dec, reasons, matched, freeze, _ = evaluate_ruleset(rs, ev, hist, 50000, set())
    assert matched == ["R-A", "R-B"], f"Tie-break order wrong: {matched}"
    assert dec == "DECLINE" and reasons == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"] and freeze is True


async def run_live_audit(base_url: str) -> None:
    sid = f"S-AUDIT-{uuid.uuid4().hex[:6]}"
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        # Start night with hold_capacity_per_hour=1 across midnight Dhaka hour (23:55 -> 00:05)
        start = {
            "session_id": sid,
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T23:50:00+06:00",
            "received_at": "2026-12-10T23:50:00+06:00",
            "config": {
                "night_start": "2026-12-10T23:50:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {
                    "version": "R-AUD-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-NOT-BD",
                            "priority": 10,
                            "enabled": True,
                            "text": 'If the merchant\'s country is none of these: "BD", hold it for the analysts as card testing, and don\'t check any further rules.',
                        }
                    ],
                },
            },
        }
        r = await client.post("/decide", json=start)
        assert r.status_code == 200 and r.json()["decision"] == "ACK", f"Start failed: {r.text}"

        # seq 2 (23:55 Dhaka): foreign card -> HOLD (uses hour 23 capacity)
        c1 = {
            "session_id": sid, "seq": 2, "type": "CARD_TXN",
            "ts": "2026-12-10T23:55:00+06:00", "received_at": "2026-12-10T23:55:01+06:00",
            "customer": _cust(), "account_id": "A-1", "amount": 1000, "card_id": "CARD-1",
            "merchant": {"id": "M-1", "category": "ONLINE", "country": "US"}, "entry_mode": "ONLINE",
        }
        r = await client.post("/decide", json=c1)
        assert r.status_code == 200 and r.json()["decision"] == "HOLD" and r.json()["balance_after"] == 49000

        # seq 3 (00:05 next Dhaka hour): foreign card -> HOLD again (new hour has fresh capacity!)
        c2 = dict(c1, seq=3, ts="2026-12-11T00:05:00+06:00", received_at="2026-12-11T00:05:01+06:00")
        r = await client.post("/decide", json=c2)
        assert r.status_code == 200 and r.json()["decision"] == "HOLD" and r.json()["balance_after"] == 48000

        # seq 4: TRANSFER to X-BAD -> APPROVE (doesn't match R-NOT-BD because merchant.country is missing!)
        t1 = {
            "session_id": sid, "seq": 4, "type": "TRANSFER",
            "ts": "2026-12-11T00:10:00+06:00", "received_at": "2026-12-11T00:10:01+06:00",
            "customer": _cust(), "account_id": "A-1", "amount": 2000, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "Bank", "name": "Scam", "first_seen": None},
        }
        r = await client.post("/decide", json=t1)
        assert r.status_code == 200 and r.json()["decision"] == "APPROVE" and r.json()["balance_after"] == 46000

        # seq 5: ANALYST_VERDICT FRAUD on seq 4 -> marks X-BAD as confirmed_fraud (no money refund since seq 4 was APPROVE)
        v1 = {
            "session_id": sid, "seq": 5, "type": "ANALYST_VERDICT",
            "ts": "2026-12-11T00:12:00+06:00", "received_at": "2026-12-11T00:12:01+06:00",
            "ref_seq": 4, "verdict": "FRAUD",
        }
        r = await client.post("/decide", json=v1)
        assert r.status_code == 200 and r.json()["decision"] == "ACK"

        # seq 6: RULES_UPDATE adding confirmed_fraud rule
        ru = {
            "session_id": sid, "seq": 6, "type": "RULES_UPDATE",
            "ts": "2026-12-11T00:15:00+06:00", "received_at": "2026-12-11T00:15:01+06:00",
            "rules": {
                "version": "R-AUD-2",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-CONF-FRAUD",
                        "priority": 5,
                        "enabled": True,
                        "text": "If the bank's analysts have confirmed this payee as a fraudster, decline it as mule activity, and don't check any further rules.",
                    }
                ],
            },
        }
        r = await client.post("/decide", json=ru)
        assert r.status_code == 200 and r.json()["decision"] == "ACK", f"RULES_UPDATE failed: {r.text}"

        # seq 7: Another transfer to X-BAD -> DECLINE by R-CONF-FRAUD with counterparty.confirmed_fraud=True
        t2 = dict(t1, seq=7, ts="2026-12-11T00:20:00+06:00", received_at="2026-12-11T00:20:01+06:00")
        r = await client.post("/decide", json=t2)
        assert r.status_code == 200
        b7 = r.json()
        assert b7["decision"] == "DECLINE" and b7["matched_rules"] == ["R-CONF-FRAUD"], f"Expected confirmed_fraud decline, got {b7}"
        assert b7["facts"].get("counterparty.confirmed_fraud") is True
        assert b7["balance_after"] == 46000


if __name__ == "__main__":
    test_operators_and_features_unit()
    print("Unit audit (operators + facts + features + tie-breaking) PASSED 100%!")
    base = os.getenv("BASE_URL")
    if base:
        asyncio.run(run_live_audit(base))
        print("LIVE audit (1-elem not_in + midnight Dhaka hour + confirmed_fraud + RULES_UPDATE) PASSED 100%!")