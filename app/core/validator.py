from __future__ import annotations

import re
from datetime import datetime, date
from typing import Any, Optional, Tuple

EVENT_TYPES = {
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
}

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_strict_bool(val: Any) -> bool:
    return isinstance(val, bool)


def is_valid_ts(val: Any) -> bool:
    if not isinstance(val, str) or not TS_RE.match(val):
        return False
    try:
        datetime.fromisoformat(val)
        return True
    except ValueError:
        return False


def is_valid_date(val: Any) -> bool:
    if not isinstance(val, str) or not DATE_RE.match(val):
        return False
    try:
        date.fromisoformat(val)
        return True
    except ValueError:
        return False


def _req(obj: dict, key: str) -> Tuple[bool, Any]:
    if key not in obj or obj[key] is None:
        return False, None
    return True, obj[key]


def _validate_customer(cust: Any) -> Optional[str]:
    if not isinstance(cust, dict):
        return "INVALID_FIELD"
    for f in ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"):
        ok, _ = _req(cust, f)
        if not ok:
            return "MISSING_FIELD"
    if not isinstance(cust["id"], str) or not cust["id"]:
        return "INVALID_FIELD"
    if not isinstance(cust["segment"], str) or cust["segment"] not in SEGMENTS:
        return "INVALID_FIELD"
    if not isinstance(cust["age_band"], str) or cust["age_band"] not in AGE_BANDS:
        return "INVALID_FIELD"
    if not is_strict_int(cust["account_age_days"]) or cust["account_age_days"] < 0:
        return "INVALID_FIELD"
    if not is_strict_int(cust["last_active_days"]) or cust["last_active_days"] < 0:
        return "INVALID_FIELD"
    if not is_strict_int(cust["avg_monthly_out"]) or cust["avg_monthly_out"] < 0:
        return "INVALID_FIELD"
    if not isinstance(cust["home_geo"], str):
        return "INVALID_FIELD"
    return None


def _validate_config(cfg: Any) -> Optional[str]:
    if not isinstance(cfg, dict):
        return "INVALID_FIELD"
    for f in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
        ok, _ = _req(cfg, f)
        if not ok:
            return "MISSING_FIELD"
    if not is_valid_ts(cfg["night_start"]) or not is_valid_ts(cfg["night_end"]):
        return "INVALID_FIELD"
    if not is_strict_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
        return "INVALID_FIELD"
    if not is_strict_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
        return "INVALID_FIELD"
    if not isinstance(cfg["accounts"], list):
        return "INVALID_FIELD"
    for acc in cfg["accounts"]:
        if not isinstance(acc, dict):
            return "INVALID_FIELD"
        for af in ("account_id", "customer_id", "balance"):
            ok, _ = _req(acc, af)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(acc["account_id"], str) or not isinstance(acc["customer_id"], str):
            return "INVALID_FIELD"
        if not is_strict_int(acc["balance"]):
            return "INVALID_FIELD"
    if not isinstance(cfg["rules"], dict):
        return "INVALID_FIELD"
    return None


def validate_event(event: Any, session_accounts: Optional[set[str]]) -> Optional[str]:
    """
    Validate an incoming event dict.
    Returns an error code string (for HTTP 400) or None if valid.
    Note: UNKNOWN_SESSION is checked here when session_accounts is None and type != SESSION_START.
    """
    if not isinstance(event, dict):
        return "MALFORMED_JSON"

    # Envelope required fields
    for f in ("session_id", "seq", "type", "ts", "received_at"):
        ok, _ = _req(event, f)
        if not ok:
            return "MISSING_FIELD"

    if not isinstance(event["session_id"], str) or not event["session_id"]:
        return "INVALID_FIELD"
    if not is_strict_int(event["seq"]) or event["seq"] < 1:
        return "INVALID_FIELD"
    if not isinstance(event["type"], str):
        return "INVALID_FIELD"
    if event["type"] not in EVENT_TYPES:
        return "UNKNOWN_TYPE"
    if not is_valid_ts(event["ts"]) or not is_valid_ts(event["received_at"]):
        return "INVALID_FIELD"

    etype = event["type"]

    if etype != "SESSION_START" and session_accounts is None:
        return "UNKNOWN_SESSION"

    if etype == "SESSION_START":
        ok, cfg = _req(event, "config")
        if not ok:
            return "MISSING_FIELD"
        return _validate_config(cfg)

    if etype == "SESSION_END":
        return None

    if etype == "RULES_UPDATE":
        ok, rules = _req(event, "rules")
        if not ok:
            return "MISSING_FIELD"
        if not isinstance(rules, dict):
            return "INVALID_FIELD"
        return None

    if etype == "ANALYST_VERDICT":
        for f in ("ref_seq", "verdict"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not is_strict_int(event["ref_seq"]) or event["ref_seq"] < 1:
            return "INVALID_FIELD"
        if not isinstance(event["verdict"], str) or event["verdict"] not in VERDICTS:
            return "INVALID_FIELD"
        return None

    # All remaining event types require customer
    ok, cust = _req(event, "customer")
    if not ok:
        return "MISSING_FIELD"
    err = _validate_customer(cust)
    if err:
        return err

    if etype == "SIM_SWAP":
        return None

    if etype == "LOGIN":
        for f in ("device_id", "geo", "success"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["device_id"], str) or not isinstance(event["geo"], str):
            return "INVALID_FIELD"
        if not is_strict_bool(event["success"]):
            return "INVALID_FIELD"
        return None

    if etype == "DEVICE_CHANGE":
        for f in ("old_device_id", "new_device_id"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["old_device_id"], str) or not isinstance(event["new_device_id"], str):
            return "INVALID_FIELD"
        return None

    if etype == "PASSWORD_RESET":
        for f in ("device_id", "method"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["device_id"], str) or not isinstance(event["method"], str):
            return "INVALID_FIELD"
        return None

    if etype == "BENEFICIARY_ADD":
        ok, ben = _req(event, "beneficiary")
        if not ok:
            return "MISSING_FIELD"
        if not isinstance(ben, dict):
            return "INVALID_FIELD"
        for f in ("account_id", "bank", "name"):
            ok, _ = _req(ben, f)
            if not ok:
                return "MISSING_FIELD"
            if not isinstance(ben[f], str):
                return "INVALID_FIELD"
        return None

    # Money events
    if etype in MONEY_TYPES:
        for f in ("account_id", "amount"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["account_id"], str):
            return "INVALID_FIELD"
        if not is_strict_int(event["amount"]) or event["amount"] <= 0:
            return "INVALID_FIELD"
        if session_accounts is not None and event["account_id"] not in session_accounts:
            return "UNKNOWN_ACCOUNT"

    if etype == "SALARY_CREDIT":
        ok, src = _req(event, "source")
        if not ok:
            return "MISSING_FIELD"
        if not isinstance(src, str):
            return "INVALID_FIELD"
        return None

    if etype == "REMITTANCE_IN":
        ok, sc = _req(event, "source_country")
        if not ok:
            return "MISSING_FIELD"
        if not isinstance(sc, str):
            return "INVALID_FIELD"
        return None

    if etype == "BILL_PAY":
        ok, bc = _req(event, "biller_category")
        if not ok:
            return "MISSING_FIELD"
        if not isinstance(bc, str):
            return "INVALID_FIELD"
        return None

    if etype == "MFS_CASHOUT":
        for f in ("agent_id", "geo"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
            if not isinstance(event[f], str):
                return "INVALID_FIELD"
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return "INVALID_FIELD"
        return None

    if etype == "CARD_TXN":
        for f in ("card_id", "merchant", "entry_mode"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["card_id"], str):
            return "INVALID_FIELD"
        if not isinstance(event["entry_mode"], str) or event["entry_mode"] not in ENTRY_MODES:
            return "INVALID_FIELD"
        merch = event["merchant"]
        if not isinstance(merch, dict):
            return "INVALID_FIELD"
        for f in ("id", "category", "country"):
            ok, _ = _req(merch, f)
            if not ok:
                return "MISSING_FIELD"
            if not isinstance(merch[f], str):
                return "INVALID_FIELD"
        return None

    if etype == "TRANSFER":
        for f in ("rail", "device_id", "geo", "counterparty"):
            ok, _ = _req(event, f)
            if not ok:
                return "MISSING_FIELD"
        if not isinstance(event["rail"], str) or event["rail"] not in RAILS:
            return "INVALID_FIELD"
        if not isinstance(event["device_id"], str) or not isinstance(event["geo"], str):
            return "INVALID_FIELD"
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return "INVALID_FIELD"
        cp = event["counterparty"]
        if not isinstance(cp, dict):
            return "INVALID_FIELD"
        for f in ("account_id", "bank", "name"):
            ok, _ = _req(cp, f)
            if not ok:
                return "MISSING_FIELD"
            if not isinstance(cp[f], str):
                return "INVALID_FIELD"
        # first_seen key itself is required; value is YYYY-MM-DD or null
        if "first_seen" not in cp:
            return "MISSING_FIELD"
        if cp["first_seen"] is not None and not is_valid_date(cp["first_seen"]):
            return "INVALID_FIELD"
        if event["rail"] == "INTERNAL" and session_accounts is not None:
            if cp["account_id"] not in session_accounts:
                return "UNKNOWN_ACCOUNT"
        return None

    return None
