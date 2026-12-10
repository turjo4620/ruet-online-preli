from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.features import (
    BUILTIN_FACTS,
    KNOWN_FEATURES,
    collect_referenced_facts,
    resolve_fact,
)

DECISION_RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _same_json_type(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if isinstance(a, int) and isinstance(b, int):
        return True
    if isinstance(a, str) and isinstance(b, str):
        return True
    return False


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_condition(
    cond: Dict[str, Any],
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    account_balance: Optional[int],
    confirmed_fraud_payees: Set[str],
    fact_cache: Dict[str, Any],
) -> bool:
    if "all" in cond:
        return all(
            eval_condition(c, event, history, account_balance, confirmed_fraud_payees, fact_cache)
            for c in cond["all"]
        )
    if "any" in cond:
        return any(
            eval_condition(c, event, history, account_balance, confirmed_fraud_payees, fact_cache)
            for c in cond["any"]
        )
    if "not" in cond:
        return not eval_condition(
            cond["not"], event, history, account_balance, confirmed_fraud_payees, fact_cache
        )

    fact_name = cond.get("fact")
    op = cond.get("op")
    val = cond.get("value")

    fval = resolve_fact(
        fact_name, event, history, account_balance, confirmed_fraud_payees, fact_cache
    )

    if op == "is_missing":
        return fval is None

    # For every operator except is_missing, missing/null fact is False
    if fval is None:
        return False

    if op == "eq":
        return _same_json_type(fval, val) and fval == val

    if op == "neq":
        if not _same_json_type(fval, val):
            return False
        return fval != val

    if op in ("gt", "gte", "lt", "lte"):
        if not _is_int(fval) or not _is_int(val):
            return False
        if op == "gt":
            return fval > val
        if op == "gte":
            return fval >= val
        if op == "lt":
            return fval < val
        return fval <= val

    if op in ("in", "not_in"):
        if not isinstance(val, list):
            return False
        found = any(_same_json_type(fval, elem) and fval == elem for elem in val)
        return found if op == "in" else not found

    if op == "contains_any":
        if not isinstance(fval, str) or not isinstance(val, list):
            return False
        norm_fact = _nfc_lower(fval)
        for elem in val:
            if isinstance(elem, str) and _nfc_lower(elem) in norm_fact:
                return True
        return False

    return False


def evaluate_ruleset(
    ruleset: Dict[str, Any],
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    account_balance: Optional[int],
    confirmed_fraud_payees: Set[str],
) -> Tuple[str, List[str], List[str], bool, Dict[str, Any]]:
    """
    Evaluate compiled ruleset against a money-out event.
    Returns (decision, reason_codes, matched_rules, should_freeze, response_facts).
    """
    enabled_rules = [r for r in ruleset.get("compiled_rules", []) if r.get("enabled", True)]
    enabled_rules.sort(key=lambda r: (r["priority"], r["id"]))

    # Collect every built-in fact and f.* feature read by any enabled rule
    ordered_fact_names: List[str] = []
    for r in enabled_rules:
        collect_referenced_facts(r["when"], ordered_fact_names)

    fact_cache: Dict[str, Any] = {}
    response_facts: Dict[str, Any] = {}
    for fname in ordered_fact_names:
        if fname in BUILTIN_FACTS or fname in KNOWN_FEATURES:
            response_facts[fname] = resolve_fact(
                fname, event, history, account_balance, confirmed_fraud_payees, fact_cache
            )

    matched_rules: List[str] = []
    matched_outcomes: List[Dict[str, Any]] = []

    for r in enabled_rules:
        if eval_condition(
            r["when"], event, history, account_balance, confirmed_fraud_payees, fact_cache
        ):
            matched_rules.append(r["id"])
            matched_outcomes.append(r["then"])
            if r.get("stop", False):
                break

    if not matched_outcomes:
        default = ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
        return (
            default.get("decision", "APPROVE"),
            [default.get("reason", "NONE")],
            [],
            False,
            response_facts,
        )

    # Strictest decision: DECLINE > HOLD > APPROVE
    final_decision = max(
        (o["decision"] for o in matched_outcomes),
        key=lambda d: DECISION_RANK.get(d, 0),
    )

    reason_codes: List[str] = []
    for o in matched_outcomes:
        rc = o.get("reason", "NONE")
        if rc != "NONE" and rc not in reason_codes:
            reason_codes.append(rc)
    if not reason_codes:
        reason_codes = ["NONE"]

    should_freeze = (
        final_decision == "DECLINE"
        and any(o.get("decision") == "DECLINE" and o.get("freeze") is True for o in matched_outcomes)
    )

    return final_decision, reason_codes, matched_rules, should_freeze, response_facts
