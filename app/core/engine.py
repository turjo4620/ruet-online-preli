from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.compiler import CompilationError, RuleCompiler
from app.core.evaluator import evaluate_ruleset
from app.core.features import parse_ts
from app.core.validator import MONEY_IN_TYPES, MONEY_OUT_TYPES, validate_event

ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def canonical_payload(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _format_fact_val(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _build_explanation(
    decision: str,
    reason_codes: List[str],
    matched_rules: List[str],
    facts: Optional[Dict[str, Any]] = None,
) -> str:
    reasons = ", ".join(reason_codes)
    if matched_rules:
        base = f"{decision} by {', '.join(matched_rules)} ({reasons})"
    else:
        base = f"{decision} ({reasons})"
    if facts:
        fstr = ", ".join(f"{k}={_format_fact_val(v)}" for k, v in facts.items())
        return f"{base}; facts: {fstr}."
    return f"{base}."


@dataclass
class OpenHold:
    seq: int
    account_id: str
    amount: int
    is_internal_transfer: bool = False
    receiver_account_id: Optional[str] = None
    resolved: bool = False


@dataclass
class SessionState:
    session_id: str
    gap_timeout_ms: int
    hold_capacity_per_hour: int
    accounts: Dict[str, int]  # account_id -> available balance
    frozen_accounts: Set[str] = field(default_factory=set)
    confirmed_fraud_payees: Set[str] = field(default_factory=set)
    holds_by_hour: Dict[Tuple[int, int, int, int], int] = field(default_factory=dict)
    open_holds: Dict[int, OpenHold] = field(default_factory=dict)  # seq -> OpenHold
    events_by_seq: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    history: List[Dict[str, Any]] = field(default_factory=list)
    ruleset: Dict[str, Any] = field(default_factory=lambda: {"version": "", "default": {"decision": "APPROVE", "reason": "NONE"}, "compiled_rules": []})
    processed: Dict[int, Tuple[str, int, Dict[str, Any]]] = field(default_factory=dict)  # seq -> (canonical, status, body)
    next_seq: int = 1
    last_advance_time: float = field(default_factory=time.monotonic)
    waiting_seqs: Dict[int, int] = field(default_factory=dict)
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)


class NightWatchEngine:
    def __init__(self, compiler: Optional[RuleCompiler] = None) -> None:
        self.compiler = compiler or RuleCompiler()
        self.sessions: Dict[str, SessionState] = {}
        self._sessions_lock = asyncio.Lock()

    async def handle_event(self, raw_event: Any) -> Tuple[int, Dict[str, Any]]:
        if not isinstance(raw_event, dict):
            return 400, {"error": "MALFORMED_JSON"}

        session_id = raw_event.get("session_id")
        etype = raw_event.get("type")

        # Look up existing session (if any) for validation
        session = self.sessions.get(session_id) if isinstance(session_id, str) else None
        session_accounts = set(session.accounts.keys()) if session is not None else None

        err = validate_event(raw_event, session_accounts)
        if err is not None:
            return 400, {"error": err}

        seq: int = raw_event["seq"]
        canon = canonical_payload(raw_event)

        # Handle SESSION_START (seq == 1)
        if etype == "SESSION_START":
            async with self._sessions_lock:
                existing = self.sessions.get(session_id)
                if existing is not None:
                    # Idempotency check on duplicate SESSION_START
                    if seq in existing.processed:
                        prev_canon, prev_status, prev_body = existing.processed[seq]
                        if prev_canon == canon:
                            return prev_status, prev_body
                        return 409, {"error": "PAYLOAD_MISMATCH"}
                    if seq < existing.next_seq:
                        return 409, {"error": "STALE_SEQ"}
                    session = existing
                else:
                    cfg = raw_event["config"]
                    accounts = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
                    session = SessionState(
                        session_id=session_id,
                        gap_timeout_ms=cfg["gap_timeout_ms"],
                        hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                        accounts=accounts,
                        next_seq=1,
                    )
                    self.sessions[session_id] = session

            # Compile initial ruleset outside global lock, inside session condition
            async with session.cond:
                if seq in session.processed:
                    prev_canon, prev_status, prev_body = session.processed[seq]
                    if prev_canon == canon:
                        return prev_status, prev_body
                    return 409, {"error": "PAYLOAD_MISMATCH"}

                cfg = raw_event["config"]
                try:
                    compiled = await self.compiler.compile_ruleset(cfg["rules"])
                    session.ruleset = compiled
                    status, body = 200, dict(ACK_BODY)
                except CompilationError:
                    # Failed SESSION_START: night exists with config/accounts, empty rules
                    session.ruleset = {
                        "version": cfg["rules"].get("version", ""),
                        "default": cfg["rules"].get("default", {"decision": "APPROVE", "reason": "NONE"}),
                        "compiled_rules": [],
                    }
                    status, body = 422, {"error": "COMPILATION_FAILED"}

                session.processed[seq] = (canon, status, body)
                session.events_by_seq[seq] = raw_event
                session.history.append(raw_event)
                session.next_seq = max(session.next_seq, seq + 1)
                session.last_advance_time = time.monotonic()
                session.cond.notify_all()
                return status, body

        # Non-SESSION_START event
        assert session is not None
        async with session.cond:
            # Fast-path idempotency / stale check
            if seq in session.processed:
                prev_canon, prev_status, prev_body = session.processed[seq]
                if prev_canon == canon:
                    return prev_status, prev_body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            if seq < session.next_seq:
                return 409, {"error": "STALE_SEQ"}

            # Out-of-order wait loop if seq > next_seq
            if seq > session.next_seq:
                session.waiting_seqs[seq] = session.waiting_seqs.get(seq, 0) + 1
                try:
                    while True:
                        if seq in session.processed:
                            prev_canon, prev_status, prev_body = session.processed[seq]
                            if prev_canon == canon:
                                return prev_status, prev_body
                            return 409, {"error": "PAYLOAD_MISMATCH"}
                        if seq < session.next_seq:
                            return 409, {"error": "STALE_SEQ"}
                        if seq == session.next_seq:
                            break

                        elapsed = time.monotonic() - session.last_advance_time
                        remaining = (session.gap_timeout_ms / 1000.0) - elapsed

                        if remaining <= 0:
                            lowest_waiting = min(session.waiting_seqs.keys())
                            if seq == lowest_waiting:
                                # Skip missing seqs up to this seq
                                session.next_seq = seq
                                break
                            # Yield briefly for lowest_waiting to run
                            try:
                                await asyncio.wait_for(session.cond.wait(), timeout=0.05)
                            except asyncio.TimeoutError:
                                pass
                        else:
                            try:
                                await asyncio.wait_for(session.cond.wait(), timeout=remaining)
                            except asyncio.TimeoutError:
                                pass
                finally:
                    cnt = session.waiting_seqs.get(seq, 1) - 1
                    if cnt <= 0:
                        session.waiting_seqs.pop(seq, None)
                    else:
                        session.waiting_seqs[seq] = cnt

            # Re-check idempotency in case a duplicate of this exact seq just finished
            if seq in session.processed:
                prev_canon, prev_status, prev_body = session.processed[seq]
                if prev_canon == canon:
                    return prev_status, prev_body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # Execute this event in exact seq order
            status, body = await self._process_in_order(session, raw_event)

            # Store result, advance next_seq, notify all waiters
            session.processed[seq] = (canon, status, body)
            session.events_by_seq[seq] = raw_event
            session.history.append(raw_event)
            session.next_seq = seq + 1
            session.last_advance_time = time.monotonic()
            session.cond.notify_all()
            return status, body

    async def _process_in_order(
        self, session: SessionState, event: Dict[str, Any]
    ) -> Tuple[int, Dict[str, Any]]:
        etype = event["type"]

        # RULES_UPDATE
        if etype == "RULES_UPDATE":
            try:
                compiled = await self.compiler.compile_ruleset(event["rules"])
                session.ruleset = compiled
                return 200, dict(ACK_BODY)
            except CompilationError:
                # Previous ruleset stays in force
                return 422, {"error": "COMPILATION_FAILED"}

        # ANALYST_VERDICT
        if etype == "ANALYST_VERDICT":
            ref_seq = event["ref_seq"]
            verdict = event["verdict"]
            ref_event = session.events_by_seq.get(ref_seq)

            # FRAUD on a TRANSFER permanently marks payee as confirmed_fraud
            if verdict == "FRAUD" and ref_event is not None and ref_event.get("type") == "TRANSFER":
                cp_acc = (ref_event.get("counterparty") or {}).get("account_id")
                if cp_acc:
                    session.confirmed_fraud_payees.add(cp_acc)

            # Money effect only if open HOLD
            hold = session.open_holds.get(ref_seq)
            if hold is not None and not hold.resolved:
                hold.resolved = True
                if verdict == "FRAUD":
                    session.accounts[hold.account_id] += hold.amount
                elif verdict == "LEGIT":
                    if hold.is_internal_transfer and hold.receiver_account_id in session.accounts:
                        session.accounts[hold.receiver_account_id] += hold.amount

            return 200, dict(ACK_BODY)

        # Non-money events
        if etype not in MONEY_IN_TYPES and etype not in MONEY_OUT_TYPES:
            return 200, dict(ACK_BODY)

        account_id = event["account_id"]
        amount = event["amount"]

        # Step 1: Money coming in (always credited, even if frozen)
        if etype in MONEY_IN_TYPES:
            session.accounts[account_id] += amount
            bal_after = session.accounts[account_id]
            return 200, {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": _build_explanation("APPROVE", ["NONE"], []),
            }

        # Money-out events
        bal_before = session.accounts[account_id]

        # Step 2: Frozen account
        if account_id in session.frozen_accounts:
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_before,
                "explanation": _build_explanation("DECLINE", ["ACCOUNT_FROZEN"], []),
            }

        # Step 3: Insufficient funds
        if bal_before < amount:
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_before,
                "explanation": _build_explanation("DECLINE", ["INSUFFICIENT_FUNDS"], []),
            }

        # Step 4: Rule engine
        decision, reason_codes, matched_rules, should_freeze, response_facts = evaluate_ruleset(
            session.ruleset,
            event,
            session.history,
            bal_before,
            session.confirmed_fraud_payees,
        )

        # Step 5: Hold capacity (per Dhaka clock hour, never returned)
        if decision == "HOLD":
            dt = parse_ts(event["ts"])
            hour_key = (dt.year, dt.month, dt.day, dt.hour)
            used = session.holds_by_hour.get(hour_key, 0)
            if used >= session.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                session.holds_by_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: List[Dict[str, str]] = []
        if decision == "DECLINE" and should_freeze:
            session.frozen_accounts.add(account_id)
            actions = [{"type": "FREEZE", "account_id": account_id}]

        # Step 7: Apply money effect
        is_internal = etype == "TRANSFER" and event.get("rail") == "INTERNAL"
        receiver_id = (event.get("counterparty") or {}).get("account_id") if is_internal else None

        if decision == "APPROVE":
            session.accounts[account_id] -= amount
            if is_internal and receiver_id in session.accounts:
                session.accounts[receiver_id] += amount
        elif decision == "HOLD":
            session.accounts[account_id] -= amount
            session.open_holds[event["seq"]] = OpenHold(
                seq=event["seq"],
                account_id=account_id,
                amount=amount,
                is_internal_transfer=is_internal,
                receiver_account_id=receiver_id,
            )

        bal_after = session.accounts[account_id]
        return 200, {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": bal_after,
            "facts": response_facts,
            "explanation": _build_explanation(decision, reason_codes, matched_rules, response_facts),
        }
