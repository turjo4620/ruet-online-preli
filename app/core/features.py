from __future__ import annotations

from datetime import datetime, date, timezone, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

DHAKA_TZ = timezone(timedelta(hours=6))
OUTGOING_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

BUILTIN_FACTS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

KNOWN_FEATURES = {
    "f.agents_90m",
    "f.bills_20m",
    "f.card_30m",
    "f.card_cnt_5m",
    "f.card_count_10m",
    "f.card_max_120m",
    "f.card_max_30m",
    "f.card_txn_15m",
    "f.cash_count_60m",
    "f.cash_max_45m",
    "f.cashouts_10m",
    "f.cp_senders_30m",
    "f.cust_amt_60m",
    "f.dev_big_60m",
    "f.dev_fail_30m",
    "f.dev_people_60m",
    "f.devices_60m",
    "f.failed_25m",
    "f.failed_logins_20m",
    "f.failed_logins_30m",
    "f.failed_logins_45m",
    "f.failed_logins_60m",
    "f.last_memo",
    "f.last_out_memo",
    "f.last_reset_method",
    "f.mins_since_device_change",
    "f.mins_since_fail",
    "f.mins_since_login",
    "f.mins_since_out",
    "f.mins_since_reset",
    "f.mins_since_sim_swap",
    "f.new_device",
    "f.out_cnt_60m",
    "f.out_count_10m",
    "f.out_count_15m",
    "f.out_count_20m",
    "f.out_count_25m",
    "f.out_count_30m",
    "f.out_new_sum_90m",
    "f.out_sum_30m_inc",
    "f.out_sum_15m",
    "f.out_sum_30m",
    "f.out_sum_60m",
    "f.out_sum_90m",
    "f.payers_60m",
    "f.senders_15m",
    "f.senders_to_cp_60m",
    "f.small_card_10m",
    "f.tr_max_60m",
}

VALID_EVENT_FIELDS = {
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
}


def parse_ts(ts_str: str) -> datetime:
    return datetime.fromisoformat(ts_str).astimezone(DHAKA_TZ)


def get_event_field(event: Dict[str, Any], path: str) -> Any:
    """Resolve dotted path on event (e.g., 'customer.id' or 'event.customer.id')."""
    if path.startswith("event."):
        path = path[6:]
    cur: Any = event
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _type_tagged(val: Any) -> Tuple[type, Any]:
    # In Python, bool is subclass of int; tag explicitly so True != 1
    return (type(val), val)


def _in_window(past_dt: datetime, cur_dt: datetime, minutes: int) -> bool:
    diff_sec = (cur_dt - past_dt).total_seconds()
    return 0.0 <= diff_sec <= minutes * 60.0


def _floor_minutes(past_dt: datetime, cur_dt: datetime) -> int:
    diff_sec = (cur_dt - past_dt).total_seconds()
    return int(diff_sec // 60)


def compute_builtin_fact(
    name: str,
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    account_balance: Optional[int],
    confirmed_fraud_payees: Set[str],
) -> Any:
    etype = event.get("type")
    is_money_out = etype in OUTGOING_TYPES
    cur_dt = parse_ts(event["ts"])

    if name == "account.balance":
        return account_balance if is_money_out else None

    if name == "txn.hour":
        return cur_dt.hour if is_money_out else None

    if name == "txn.geo_is_home":
        if not is_money_out:
            return None
        geo = event.get("geo")
        home_geo = get_event_field(event, "customer.home_geo")
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        if not is_money_out:
            return None
        amt = event.get("amount")
        avg = get_event_field(event, "customer.avg_monthly_out")
        if amt is None or avg is None:
            return None
        return (amt * 100) // max(1, avg)

    if etype != "TRANSFER":
        return None

    cp = event.get("counterparty") or {}
    first_seen = cp.get("first_seen")
    cp_acc = cp.get("account_id")

    if name == "counterparty.is_new":
        return first_seen is None

    if name == "counterparty.first_seen_days":
        if first_seen is None:
            return None
        fs_date = date.fromisoformat(first_seen)
        return (cur_dt.date() - fs_date).days

    if name == "counterparty.confirmed_fraud":
        if cp_acc is None:
            return None
        return cp_acc in confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        cust_id = get_event_field(event, "customer.id")
        if cust_id is None or cp_acc is None:
            return None
        latest_dt: Optional[datetime] = None
        for past in history:
            if (
                past.get("type") == "BENEFICIARY_ADD"
                and get_event_field(past, "customer.id") == cust_id
                and get_event_field(past, "beneficiary.account_id") == cp_acc
            ):
                latest_dt = parse_ts(past["ts"])
        if latest_dt is None:
            return None
        return _floor_minutes(latest_dt, cur_dt)

    return None


# Declarative spec for every f.* feature in Rule Language Section 2
# Tuple formats handled explicitly below for 100% fidelity.
def compute_feature(
    name: str,
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
) -> Any:
    if name not in KNOWN_FEATURES:
        return None

    cur_dt = parse_ts(event["ts"])

    def _window_events(
        types: Set[str],
        key_path: str,
        minutes: int,
        include_current: bool,
        pred=None,
    ) -> Optional[List[Dict[str, Any]]]:
        cur_key = get_event_field(event, key_path)
        if cur_key is None:
            return None
        cur_key_tagged = _type_tagged(cur_key)
        matched: List[Dict[str, Any]] = []
        for past in history:
            if past.get("type") not in types:
                continue
            pk = get_event_field(past, key_path)
            if pk is None or _type_tagged(pk) != cur_key_tagged:
                continue
            if not _in_window(parse_ts(past["ts"]), cur_dt, minutes):
                continue
            if pred is not None and not pred(past):
                continue
            matched.append(past)
        if include_current and event.get("type") in types:
            if pred is None or pred(event):
                matched.append(event)
        return matched

    def _count(types: Set[str], key_path: str, minutes: int, include_current: bool = False, pred=None) -> Any:
        evs = _window_events(types, key_path, minutes, include_current, pred)
        return None if evs is None else len(evs)

    def _sum_amount(types: Set[str], key_path: str, minutes: int, include_current: bool = False, pred=None) -> Any:
        evs = _window_events(types, key_path, minutes, include_current, pred)
        if evs is None:
            return None
        total = 0
        for e in evs:
            amt = e.get("amount")
            if isinstance(amt, int) and not isinstance(amt, bool):
                total += amt
        return total

    def _max_amount(types: Set[str], key_path: str, minutes: int, include_current: bool = False, pred=None) -> Any:
        evs = _window_events(types, key_path, minutes, include_current, pred)
        if evs is None:
            return None
        vals = [e["amount"] for e in evs if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool)]
        return max(vals) if vals else None

    def _distinct(
        types: Set[str],
        key_path: str,
        val_path: str,
        minutes: int,
        include_current: bool = False,
        pred=None,
    ) -> Any:
        evs = _window_events(types, key_path, minutes, include_current, pred)
        if evs is None:
            return None
        seen = set()
        for e in evs:
            v = get_event_field(e, val_path)
            if v is not None:
                seen.add(_type_tagged(v))
        return len(seen)

    def _latest(types: Set[str], key_path: str, pred=None) -> Optional[Dict[str, Any]]:
        cur_key = get_event_field(event, key_path)
        if cur_key is None:
            return None
        cur_key_tagged = _type_tagged(cur_key)
        last: Optional[Dict[str, Any]] = None
        for past in history:
            if past.get("type") not in types:
                continue
            pk = get_event_field(past, key_path)
            if pk is None or _type_tagged(pk) != cur_key_tagged:
                continue
            if pred is not None and not pred(past):
                continue
            last = past
        return last

    def _mins_since(types: Set[str], key_path: str, pred=None) -> Any:
        last = _latest(types, key_path, pred)
        if last is None:
            return None
        return _floor_minutes(parse_ts(last["ts"]), cur_dt)

    # Exact mapping of all 49 features from Rule Language Section 2
    if name == "f.agents_90m":
        return _distinct({"MFS_CASHOUT"}, "account_id", "agent_id", 90, include_current=True)
    if name == "f.bills_20m":
        return _count({"BILL_PAY"}, "account_id", 20)
    if name == "f.card_30m":
        return _count({"CARD_TXN"}, "card_id", 30)
    if name == "f.card_cnt_5m":
        return _count({"CARD_TXN"}, "card_id", 5)
    if name == "f.card_count_10m":
        return _count({"CARD_TXN"}, "card_id", 10)
    if name == "f.card_max_120m":
        return _max_amount({"CARD_TXN"}, "card_id", 120, include_current=True)
    if name == "f.card_max_30m":
        return _max_amount({"CARD_TXN"}, "card_id", 30)
    if name == "f.card_txn_15m":
        return _count({"CARD_TXN"}, "card_id", 15)
    if name == "f.cash_count_60m":
        return _count({"MFS_CASHOUT"}, "customer.id", 60)
    if name == "f.cash_max_45m":
        return _max_amount({"MFS_CASHOUT"}, "account_id", 45)
    if name == "f.cashouts_10m":
        return _count({"MFS_CASHOUT"}, "account_id", 10)
    if name == "f.cp_senders_30m":
        return _distinct({"TRANSFER"}, "counterparty.account_id", "account_id", 30, include_current=True)
    if name == "f.cust_amt_60m":
        return _sum_amount({"TRANSFER", "LOGIN"}, "customer.id", 60)
    if name == "f.dev_big_60m":
        return _count(
            {"TRANSFER", "MFS_CASHOUT"},
            "device_id",
            60,
            pred=lambda e: isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool) and e["amount"] >= 10000,
        )
    if name == "f.dev_fail_30m":
        return _count({"LOGIN"}, "device_id", 30, pred=lambda e: e.get("success") is False)
    if name == "f.dev_people_60m":
        return _distinct({"LOGIN", "TRANSFER"}, "device_id", "customer.id", 60)
    if name == "f.devices_60m":
        return _distinct({"LOGIN"}, "customer.id", "device_id", 60)
    if name == "f.failed_25m":
        return _count({"LOGIN"}, "customer.id", 25, pred=lambda e: e.get("success") is False)
    if name.startswith("f.failed_logins_") and name.endswith("m"):
        n = int(name[len("f.failed_logins_"):-1])
        return _count({"LOGIN"}, "customer.id", n, pred=lambda e: e.get("success") is False)
    if name == "f.last_memo":
        last = _latest({"TRANSFER"}, "account_id")
        return None if last is None else last.get("memo")
    if name == "f.last_out_memo":
        last = _latest({"TRANSFER", "MFS_CASHOUT"}, "account_id")
        return None if last is None else last.get("memo")
    if name == "f.last_reset_method":
        last = _latest({"PASSWORD_RESET"}, "customer.id")
        return None if last is None else last.get("method")
    if name == "f.mins_since_device_change":
        return _mins_since({"DEVICE_CHANGE"}, "customer.id")
    if name == "f.mins_since_fail":
        return _mins_since({"LOGIN"}, "customer.id", pred=lambda e: e.get("success") is False)
    if name == "f.mins_since_login":
        return _mins_since({"LOGIN"}, "customer.id", pred=lambda e: e.get("success") is True)
    if name == "f.mins_since_out":
        return _mins_since(OUTGOING_TYPES, "account_id")
    if name == "f.mins_since_reset":
        return _mins_since({"PASSWORD_RESET"}, "customer.id")
    if name == "f.mins_since_sim_swap":
        return _mins_since({"SIM_SWAP"}, "customer.id")
    if name == "f.new_device":
        last = _latest({"DEVICE_CHANGE"}, "customer.id")
        return None if last is None else last.get("new_device_id")
    if name == "f.out_cnt_60m":
        return _count(OUTGOING_TYPES, "account_id", 60)
    if name.startswith("f.out_count_") and name.endswith("m"):
        n = int(name[len("f.out_count_"):-1])
        return _count(OUTGOING_TYPES, "account_id", n)
    if name == "f.out_new_sum_90m":
        return _sum_amount(
            {"TRANSFER"},
            "account_id",
            90,
            pred=lambda e: get_event_field(e, "counterparty.first_seen") is None,
        )
    if name == "f.out_sum_30m_inc":
        return _sum_amount(OUTGOING_TYPES, "account_id", 30, include_current=True)
    if name.startswith("f.out_sum_") and name.endswith("m"):
        n = int(name[len("f.out_sum_"):-1])
        return _sum_amount(OUTGOING_TYPES, "account_id", n)
    if name == "f.payers_60m":
        return _distinct({"TRANSFER"}, "counterparty.account_id", "account_id", 60)
    if name == "f.senders_15m":
        return _distinct({"TRANSFER"}, "counterparty.account_id", "account_id", 15, include_current=True)
    if name == "f.senders_to_cp_60m":
        return _distinct({"TRANSFER"}, "counterparty.account_id", "account_id", 60, include_current=True)
    if name == "f.small_card_10m":
        return _count(
            {"CARD_TXN"},
            "card_id",
            10,
            pred=lambda e: isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool) and e["amount"] <= 100,
        )
    if name == "f.tr_max_60m":
        return _max_amount({"TRANSFER"}, "account_id", 60)

    return None


def resolve_fact(
    name: str,
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    account_balance: Optional[int],
    confirmed_fraud_payees: Set[str],
    cache: Dict[str, Any],
) -> Any:
    if name in cache:
        return cache[name]
    if name in VALID_EVENT_FIELDS:
        val = get_event_field(event, name)
    elif name in BUILTIN_FACTS:
        val = compute_builtin_fact(name, event, history, account_balance, confirmed_fraud_payees)
    elif name in KNOWN_FEATURES:
        val = compute_feature(name, event, history)
    else:
        val = None
    cache[name] = val
    return val


def collect_referenced_facts(condition: Dict[str, Any], out: List[str]) -> None:
    if not isinstance(condition, dict):
        return
    if "fact" in condition:
        f = condition["fact"]
        if isinstance(f, str) and f not in out:
            out.append(f)
    elif "all" in condition and isinstance(condition["all"], list):
        for child in condition["all"]:
            collect_referenced_facts(child, out)
    elif "any" in condition and isinstance(condition["any"], list):
        for child in condition["any"]:
            collect_referenced_facts(child, out)
    elif "not" in condition and isinstance(condition["not"], dict):
        collect_referenced_facts(condition["not"], out)
