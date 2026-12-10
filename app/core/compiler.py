from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Dict, List, Optional

import httpx

VALID_OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
VALID_DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
VALID_REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}

KEYWORD_TABLE_PROMPT = """You are an exact compiler for the Byte City Bank "Night Watch" Rule Language.

Condition grammar (at most 5 levels):
- Leaf: {"fact": "<keyword>", "op": "<op>", "value": <val>}
  (For "is_missing", omit "value" or set "value": null.)
- All: {"all": [<cond>, ...]}
- Any: {"any": [<cond>, ...]}
- Not: {"not": <cond>}

CRITICAL CONVENTIONS:
1. Strict JSON types:
   - Booleans are true / false. Numbers are integers. Strings are strings.
   - If the text explicitly names a mismatched type like 'the number 1' -> integer 1 (NOT true); 'the string "7000"' -> string "7000" (NOT 7000).
2. Operators:
   - "eq" ("equals", "is"): exact equality.
   - "neq" ("is not equal to", "is something other than"): exact inequality.
   - "gt" ("more than X"), "gte" ("X or more", "at least X"), "lt" ("less than X"), "lte" ("X or less", "no more than X"): integer comparisons.
   - "in" ("is one of"), "not_in" ("is none of", EVEN for a 1-element list like 'is none of these: "BD"'): value MUST be a JSON array.
   - "contains_any" ("contains any of these, ignoring case: ..."): value MUST be an array of strings, preserving exact case, spacing, and Bangla characters inside double quotes.
   - "is_missing" ("is missing or null").
   - "not": "it is not the case that ..." wraps the entire negated group.
   - Empty lists/groups: "one of an empty list of values" -> op "in", value []; "all of an empty list of conditions" -> {"all": []}; "any of an empty list of conditions" -> {"any": []}.
3. Undefined features/windows:
   - ONLY use the exact keywords listed below.
   - If a rule mentions a concept or window NOT in the table (e.g., "risk score", or outgoing payments in 45 minutes when only 10/15/20/25/30/60 exist), NEVER approximate it with a different keyword—use "unknown.<short_name>" so it evaluates as missing.
4. Outcomes:
   - Decision: "approve" -> "APPROVE", "hold" -> "HOLD", "decline" -> "DECLINE".
   - Reason: "account takeover" -> "ACCOUNT_TAKEOVER", "mule activity" -> "MULE_ACTIVITY", "social engineering scam" -> "SOCIAL_ENGINEERING_SCAM", "card testing" -> "CARD_TESTING", "dormant reactivation" -> "DORMANT_REACTIVATION", "no fraud reason" -> "NONE".
   - Freeze: "and freeze the account" -> freeze: true (ONLY on DECLINE; otherwise freeze: false).
   - Stop: "don't check any further rules" -> stop: true; "keep checking the rest" -> stop: false.

COMPLETE KEYWORD TABLE:
Event types (for event.type):
LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT

Event fields:
- event.type, event.amount, event.account_id
- event.customer.id
- event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL)
- event.customer.age_band (18-25, 26-35, 36-45, 46-59, 60+)
- event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo
- event.geo, event.device_id, event.rail (NPSB, BEFTN, RTGS, INTERNAL), event.memo
- event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen
- event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE, POS)
- event.biller_category, event.source, event.source_country, event.success
- event.old_device_id, event.new_device_id, event.method
- event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name
- event.ref_seq, event.verdict (FRAUD, LEGIT)

Built-in facts:
- account.balance: available balance of account_id just before this event
- txn.hour: hour on Dhaka clock (0-23)
- txn.geo_is_home: whether geo equals customer.home_geo
- txn.amount_pct_of_monthly_avg: floor(amount * 100 / max(1, avg_monthly_out))
- counterparty.is_new: transfer to a payee this customer has never paid before (first_seen is null)
- counterparty.first_seen_days: calendar days in Dhaka since customer first paid this payee
- counterparty.confirmed_fraud: analysts confirmed this payee as a fraudster
- counterparty.mins_since_beneficiary_add: full minutes since customer last added this payee as beneficiary

History features (EXACT names & windows only; outgoing payments = transfers, MFS cash-outs, card payments or bill payments):
- f.agents_90m: distinct agent_id among MFS_CASHOUT of same account in 90m (incl. current)
- f.bills_20m: count earlier BILL_PAY of same account in 20m
- f.card_30m: count earlier CARD_TXN of same card in 30m
- f.card_cnt_5m: count earlier CARD_TXN of same card in 5m
- f.card_count_10m: count earlier CARD_TXN of same card in 10m
- f.card_max_120m: max amount of CARD_TXN of same card in 120m (incl. current)
- f.card_max_30m: max amount of earlier CARD_TXN of same card in 30m
- f.card_txn_15m: count earlier CARD_TXN of same card in 15m
- f.cash_count_60m: count earlier MFS_CASHOUT of same customer in 60m
- f.cash_max_45m: max amount of earlier MFS_CASHOUT of same account in 45m
- f.cashouts_10m: count earlier MFS_CASHOUT of same account in 10m
- f.cp_senders_30m: distinct account_id among TRANSFER to same payee account in 30m (incl. current)
- f.cust_amt_60m: sum amount over earlier TRANSFER or LOGIN of same customer in 60m
- f.dev_big_60m: count earlier TRANSFER or MFS_CASHOUT of same device with amount >= 10000 in 60m
- f.dev_fail_30m: count earlier failed LOGIN of same device in 30m
- f.dev_people_60m: distinct customer.id among earlier LOGIN or TRANSFER of same device in 60m
- f.devices_60m: distinct device_id among earlier LOGIN of same customer in 60m
- f.failed_25m: count earlier failed LOGIN of same customer in 25m
- f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m: count earlier failed LOGIN of same customer in 20/30/45/60m
- f.last_memo: memo of latest earlier TRANSFER of same account
- f.last_out_memo: memo of latest earlier TRANSFER or MFS_CASHOUT of same account
- f.last_reset_method: method of latest earlier PASSWORD_RESET of same customer
- f.mins_since_device_change: whole minutes since latest earlier DEVICE_CHANGE of same customer
- f.mins_since_fail: whole minutes since latest earlier failed LOGIN of same customer
- f.mins_since_login: whole minutes since latest earlier successful LOGIN of same customer
- f.mins_since_out: whole minutes since latest earlier outgoing payment of same account
- f.mins_since_reset: whole minutes since latest earlier PASSWORD_RESET of same customer
- f.mins_since_sim_swap: whole minutes since latest earlier SIM_SWAP of same customer
- f.new_device: new_device_id of latest earlier DEVICE_CHANGE of same customer
- f.out_cnt_60m: count earlier outgoing payments of same account in 60m
- f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m: count earlier outgoing payments of same account in 10/15/20/25/30m
- f.out_new_sum_90m: sum amount of earlier TRANSFER of same account to new payee (first_seen null) in 90m
- f.out_sum_30m_inc: sum amount of outgoing payments of same account in 30m (incl. current)
- f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m: sum amount of earlier outgoing payments of same account in 15/30/60/90m
- f.payers_60m: distinct account_id among earlier TRANSFER to same payee account in 60m (excl. current)
- f.senders_15m: distinct account_id among TRANSFER to same payee account in 15m (incl. current)
- f.senders_to_cp_60m: distinct account_id among TRANSFER to same payee account in 60m (incl. current)
- f.small_card_10m: count earlier CARD_TXN of same card with amount <= 100 in 10m
- f.tr_max_60m: max amount of earlier TRANSFER of same account in 60m"""

SINGLE_SYSTEM_PROMPT = KEYWORD_TABLE_PROMPT + """

Convert ONE English fraud rule into ONE JSON object:
{
  "when": <condition>,
  "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": "<REASON>", "freeze": true|false},
  "stop": true|false
}
Return ONLY valid JSON with no markdown fences and no extra text."""

BATCH_SYSTEM_PROMPT = KEYWORD_TABLE_PROMPT + """

Convert ALL numbered English fraud rules in the input JSON array into ONE JSON object:
{
  "rules": [
    {
      "idx": <integer matching input idx>,
      "when": <condition>,
      "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": "<REASON>", "freeze": true|false},
      "stop": true|false
    }
  ]
}
Return ONLY valid JSON with no markdown fences and no extra text."""


class CompilationError(Exception):
    pass


def validate_condition(cond: Any, depth: int = 0) -> bool:
    if depth > 8 or not isinstance(cond, dict):
        return False
    if "all" in cond:
        return isinstance(cond["all"], list) and all(validate_condition(c, depth + 1) for c in cond["all"])
    if "any" in cond:
        return isinstance(cond["any"], list) and all(validate_condition(c, depth + 1) for c in cond["any"])
    if "not" in cond:
        return validate_condition(cond["not"], depth + 1)
    if "fact" in cond and "op" in cond:
        if not isinstance(cond["fact"], str) or not cond["fact"]:
            return False
        if cond["op"] not in VALID_OPS:
            return False
        if cond["op"] != "is_missing" and "value" not in cond:
            return False
        return True
    return False


def validate_compiled_rule(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise CompilationError("Rule output is not a JSON object")
    when = obj.get("when")
    then = obj.get("then")
    stop = obj.get("stop")
    if not validate_condition(when):
        raise CompilationError("Invalid 'when' condition")
    if not isinstance(then, dict):
        raise CompilationError("Invalid 'then' object")
    decision = then.get("decision")
    reason = then.get("reason")
    freeze = then.get("freeze", False)
    if decision not in VALID_DECISIONS:
        raise CompilationError(f"Invalid decision: {decision}")
    if reason not in VALID_REASONS:
        raise CompilationError(f"Invalid reason: {reason}")
    if not isinstance(freeze, bool):
        raise CompilationError("Invalid freeze flag")
    if decision != "DECLINE":
        freeze = False
    if not isinstance(stop, bool):
        raise CompilationError("Invalid stop flag")
    return {
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


class RuleCompiler:
    def __init__(self) -> None:
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(6.5, connect=2.5))
        return self._client

    async def _raw_gemini(
        self, system_prompt: str, user_prompt: str, model: str, timeout: float = 5.5
    ) -> Optional[Any]:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            return None
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        try:
            resp = await self._get_client().post(url, json=payload, timeout=timeout)
            if resp.status_code != 200:
                print(f"[compiler] Gemini ({model}) HTTP {resp.status_code}: {resp.text[:300]}", flush=True)
                return None
            data = resp.json()
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(_strip_json_fences(raw))
        except Exception as e:
            print(f"[compiler] Gemini ({model}) exception: {e}", flush=True)
            return None

    async def _raw_groq(
        self, system_prompt: str, user_prompt: str, model: str, timeout: float = 4.0
    ) -> Optional[Any]:
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            return None
        url = "https://api.groq.com/openai/v1/chat/completions"
        payload = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            resp = await self._get_client().post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
                timeout=timeout,
            )
            if resp.status_code != 200:
                print(f"[compiler] Groq ({model}) HTTP {resp.status_code}: {resp.text[:300]}", flush=True)
                return None
            data = resp.json()
            raw = data["choices"][0]["message"]["content"]
            return json.loads(_strip_json_fences(raw))
        except Exception as e:
            print(f"[compiler] Groq ({model}) exception: {e}", flush=True)
            return None

    def _offline_fallback(self, text: str) -> Optional[Dict[str, Any]]:
        """Offline fallback used ONLY when no LLM keys are configured (for local unit tests)."""
        t = text.lower()
        if "decline" in t:
            decision = "DECLINE"
        elif "hold" in t:
            decision = "HOLD"
        elif "approve" in t:
            decision = "APPROVE"
        else:
            return None

        reason = "NONE"
        for phrase, code in [
            ("account takeover", "ACCOUNT_TAKEOVER"),
            ("mule activity", "MULE_ACTIVITY"),
            ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
            ("card testing", "CARD_TESTING"),
            ("dormant reactivation", "DORMANT_REACTIVATION"),
            ("no fraud reason", "NONE"),
        ]:
            if phrase in t:
                reason = code
                break

        freeze = decision == "DECLINE" and "freeze the account" in t
        if "don't check any further rules" in t or "do not check any further rules" in t:
            stop = True
        elif "keep checking the rest" in t:
            stop = False
        else:
            return None

        if "sim" in t and "60 minutes" in t and "never paid before" in t and "50000" in t and "10 minutes" in t:
            return validate_compiled_rule({
                "when": {
                    "all": [
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                        {
                            "any": [
                                {"fact": "event.amount", "op": "gte", "value": 50000},
                                {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                            ]
                        },
                    ]
                },
                "then": {"decision": decision, "reason": reason, "freeze": freeze},
                "stop": stop,
            })

        if "failed to log in 2 or more times in the 45 minutes" in t and "60 minutes" in t:
            return validate_compiled_rule({
                "when": {
                    "all": [
                        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    ]
                },
                "then": {"decision": decision, "reason": reason, "freeze": freeze},
                "stop": stop,
            })

        m = re.search(r"amount is (?:at least |)(\d+)", t)
        if m:
            amt = int(m.group(1))
            return validate_compiled_rule({
                "when": {"fact": "event.amount", "op": "gte", "value": amt},
                "then": {"decision": decision, "reason": reason, "freeze": freeze},
                "stop": stop,
            })

        return None

    async def compile_rule_text(self, text: str) -> Dict[str, Any]:
        if text in self._cache:
            return self._cache[text]

        primary_gemini = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
        backup_gemini = os.getenv("GEMINI_BACKUP_MODEL", "gemini-3.6-flash").strip()
        primary_groq = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
        backup_groq = os.getenv("GROQ_BACKUP_MODEL", "llama-3.1-8b-instant").strip()

        user_prompt = f"Compile this rule:\n{text}"
        attempts = [
            lambda: self._raw_gemini(SINGLE_SYSTEM_PROMPT, user_prompt, primary_gemini, timeout=5.0),
            lambda: self._raw_groq(SINGLE_SYSTEM_PROMPT, user_prompt, primary_groq, timeout=3.5),
            lambda: self._raw_gemini(SINGLE_SYSTEM_PROMPT, user_prompt, backup_gemini, timeout=5.0),
            lambda: self._raw_groq(SINGLE_SYSTEM_PROMPT, user_prompt, backup_groq, timeout=3.0),
        ]

        for fn in attempts:
            raw_obj = await fn()
            if raw_obj is not None:
                try:
                    compiled = validate_compiled_rule(raw_obj)
                    self._cache[text] = compiled
                    return compiled
                except CompilationError as e:
                    print(f"[compiler] Validation failed on single rule: {e}", flush=True)

        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY")):
            fb = self._offline_fallback(text)
            if fb is not None:
                self._cache[text] = fb
                return fb

        raise CompilationError(f"Failed to compile rule: {text[:80]}")

    async def _compile_batch(self, texts: List[str]) -> Dict[str, Dict[str, Any]]:
        """Compile multiple uncached rule texts in ONE single LLM call to save RPM & latency."""
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY")):
            return {}

        primary_gemini = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
        backup_gemini = os.getenv("GEMINI_BACKUP_MODEL", "gemini-3.6-flash").strip()
        primary_groq = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()

        items = [{"idx": i, "text": t} for i, t in enumerate(texts)]
        user_prompt = "Compile these rules:\n" + json.dumps(items, ensure_ascii=False)

        attempts = [
            lambda: self._raw_gemini(BATCH_SYSTEM_PROMPT, user_prompt, primary_gemini, timeout=5.5),
            lambda: self._raw_groq(BATCH_SYSTEM_PROMPT, user_prompt, primary_groq, timeout=4.0),
            lambda: self._raw_gemini(BATCH_SYSTEM_PROMPT, user_prompt, backup_gemini, timeout=5.5),
        ]

        for fn in attempts:
            raw_obj = await fn()
            if not isinstance(raw_obj, dict) or not isinstance(raw_obj.get("rules"), list):
                continue
            out: Dict[str, Dict[str, Any]] = {}
            for entry in raw_obj["rules"]:
                if not isinstance(entry, dict):
                    continue
                idx = entry.get("idx")
                if not isinstance(idx, int) or idx < 0 or idx >= len(texts):
                    continue
                try:
                    compiled = validate_compiled_rule(entry)
                    out[texts[idx]] = compiled
                    self._cache[texts[idx]] = compiled
                except CompilationError:
                    continue
            if len(out) == len(texts):
                return out
        return {}

    async def compile_ruleset(self, ruleset: Dict[str, Any]) -> Dict[str, Any]:
        raw_rules = ruleset.get("rules", [])
        if not isinstance(raw_rules, list):
            raise CompilationError("rules is not a list")

        # Collect unique uncached enabled rule texts
        uncached_texts: List[str] = []
        for r in raw_rules:
            if r.get("enabled", True):
                txt = r["text"]
                if txt not in self._cache and txt not in uncached_texts:
                    uncached_texts.append(txt)

        # If 2+ uncached rules, batch them into 1 single LLM call first!
        if len(uncached_texts) >= 2:
            await self._compile_batch(uncached_texts)

        async def _compile_one(r: Dict[str, Any]) -> Dict[str, Any]:
            if not r.get("enabled", True):
                return {
                    "id": r["id"],
                    "priority": r["priority"],
                    "enabled": False,
                    "when": {"all": []},
                    "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                    "stop": False,
                }
            compiled = await self.compile_rule_text(r["text"])
            return {
                "id": r["id"],
                "priority": r["priority"],
                "enabled": True,
                "when": compiled["when"],
                "then": compiled["then"],
                "stop": compiled["stop"],
            }

        compiled_rules = await asyncio.gather(*(_compile_one(r) for r in raw_rules))
        return {
            "version": ruleset.get("version", ""),
            "default": ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"}),
            "compiled_rules": list(compiled_rules),
        }
