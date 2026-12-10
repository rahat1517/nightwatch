"""Turns a spoken English rule into an exact compiled rule using an LLM.

Works with any OpenAI-compatible chat API (OpenAI, Groq, Gemini, OpenRouter, ...).
Env vars:
  LLM_API_KEY   required
  LLM_BASE_URL  default https://api.openai.com/v1
  LLM_MODEL     default gpt-4.1-mini
  RULES_CACHE_FILE  optional JSON {text: compiled} preloaded and appended to
"""
import asyncio
import random
import hashlib
import json
import os
import re

import httpx

from .engine import KNOWN_FACTS

BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
API_KEY = os.getenv("LLM_API_KEY", "")
# Several keys (from different Google projects) multiply the free rate limit.
KEYS = [k.strip() for k in (os.getenv("LLM_API_KEYS") or API_KEY).split(",") if k.strip()] or [""]
_rr = [0]


def _next_key():
    _rr[0] += 1
    return KEYS[_rr[0] % len(KEYS)]
MODEL = os.getenv("LLM_MODEL", "gpt-4.1-mini")
MODELS = [m.strip() for m in os.getenv("LLM_MODELS", MODEL).split(",") if m.strip()]
REASONING = os.getenv("LLM_REASONING", "")
CACHE_FILE = os.getenv("RULES_CACHE_FILE", "")
TIMEOUT = float(os.getenv("LLM_TIMEOUT", "6.5"))

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

SYSTEM_PROMPT = r"""You compile ONE spoken English fraud rule into an exact JSON rule. Output ONLY JSON:
{"when": <condition>, "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <REASON>, "freeze": bool}, "stop": bool}
condition = {"fact": <keyword>, "op": <op>, "value": <value>} | {"all": [condition,...]} | {"any": [condition,...]} | {"not": condition}
ops: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing (value null for is_missing).

WORDING CONVENTIONS (exact):
- "X or more"/"at least X" -> gte; "X or less"/"no more than X"/"X ... ago or less" -> lte; "more than X" -> gt; "less than X" -> lt.
- "is not equal to"/"is something other than" -> neq. "it is not the case that ..." -> {"not": ...} over exactly the group it covers.
- "is missing or null" -> is_missing. "is one of" -> in. "is none of" -> not_in (also for a one-element list). "contains any of these, ignoring case: ..." -> contains_any.
- Empty list/group said explicitly: "one of an empty list of values" -> in []; "none of an empty list" -> not_in []; "all of an empty list of conditions" -> {"all": []}; "any one of an empty list of conditions" -> {"any": []}.
- "both A and B" / "all of these" / "three things: ..." -> all. "either A or B" / "any one of these" -> any. Respect nesting exactly.
- Numbers are written in digits; keep them as JSON integers (negatives allowed). Quoted text values ("Cash", "GROCERY", Bangla) are JSON strings kept EXACTLY (case, spaces).
- Types: true/false -> JSON booleans, null -> null. If the text names a type ("the number 1", "the string \"7000\""), use exactly that JSON type even if it mismatches the fact (e.g. {"fact":"counterparty.is_new","op":"eq","value":1}).
- Published enums said in plain words map to the exact enum string: rails NPSB/BEFTN/RTGS/INTERNAL ("sent by RTGS" -> event.rail eq "RTGS"); segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL ("elderly customers" -> event.customer.segment eq "ELDERLY"); age bands "18-25","26-35","36-45","46-59","60+" ("aged 60 or more" -> event.customer.age_band eq "60+"); entry modes ONLINE/POS; verdicts FRAUD/LEGIT; event types (keyword names below).
- Outcome: "approve it"->APPROVE, "hold it (for the analysts)"->HOLD, "decline it"->DECLINE. Reasons: "as an account takeover"->ACCOUNT_TAKEOVER, "as mule activity"->MULE_ACTIVITY, "as a social engineering scam"->SOCIAL_ENGINEERING_SCAM, "as card testing"->CARD_TESTING, "as a dormant reactivation"->DORMANT_REACTIVATION, "with no fraud reason"->NONE.
  "freeze the account" -> freeze true, otherwise false. "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Do NOT add conditions that are not said. Do NOT drop any said condition. Never invent thresholds.
- "it's a transfer to a payee they have never paid before" is just counterparty.is_new eq true (no separate event.type leaf). But if the text separately says "it's a transfer"/"the event is a card payment" as its own condition, use event.type eq "TRANSFER"/"CARD_TXN".
- If a phrase describes something NOT in the keyword table (a risk score, a window that is not listed, e.g. failed logins in 50 minutes, outgoing count in 45 minutes), use a made-up fact name starting with "unknown." (e.g. "unknown.risk_score") so it reads as missing. Never substitute a nearby window.

KEYWORDS (pick the ONE that matches exactly: same events counted, same key, same window, whether the current event counts):
Event fields (current event): event.type, event.amount, event.account_id, event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo (where the event was made), event.device_id, event.rail, event.memo (free text customer wrote), event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode, event.biller_category, event.source (salary payer), event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict.
Event type values: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT ("MFS cash-out"), CARD_TXN ("card payment"), BILL_PAY ("bill payment"), SALARY_CREDIT, REMITTANCE_IN ("incoming remittance"), ANALYST_VERDICT.
Built-in facts:
 account.balance = what the customer could still spend (available balance) just before this event
 txn.hour = hour on a Dhaka clock 0-23 when event happened
 txn.geo_is_home = whether the event's place is exactly the customer's home city/district (boolean)
 txn.amount_pct_of_monthly_avg = amount as a whole percentage of the customer's average monthly outgoing amount
 counterparty.is_new = transfer to a payee this customer has never paid before (boolean)
 counterparty.first_seen_days = how many days ago the customer first paid this payee
 counterparty.confirmed_fraud = analysts have confirmed this payee as a fraudster (boolean)
 counterparty.mins_since_beneficiary_add = full minutes since this customer last added this payee as a beneficiary
Features ("outgoing payments" = transfers, MFS cash-outs, card payments or bill payments; "excl" = current event does not count, "incl" = current event also counts):
 f.agents_90m: number of different MFS agents among MFS cash-outs of same account, 90 min, incl
 f.bills_20m: number of bill payments of same account, 20 min, excl
 f.card_30m: number of card payments of same card, 30 min, excl
 f.card_cnt_5m: number of card payments of same card, 5 min, excl
 f.card_count_10m: number of card payments of same card, 10 min, excl
 f.card_txn_15m: number of card payments of same card, 15 min, excl
 f.card_max_120m: largest amount among card payments of same card, 120 min, incl
 f.card_max_30m: largest amount among card payments of same card, 30 min, excl
 f.small_card_10m: number of card payments of same card with amount 100 or less (at most 100), 10 min, excl
 f.cash_count_60m: number of MFS cash-outs of same CUSTOMER, 60 min, excl
 f.cash_max_45m: largest amount among MFS cash-outs of same account, 45 min, excl
 f.cashouts_10m: number of MFS cash-outs of same account, 10 min, excl
 f.cp_senders_30m: number of different sending accounts among transfers to same payee account, 30 min, incl
 f.senders_15m: number of different sending accounts among transfers to same payee account, 15 min, incl
 f.senders_to_cp_60m: number of different sending accounts among transfers to same payee account, 60 min, incl
 f.payers_60m: number of different sending accounts among transfers to same payee account, 60 min, excl
 f.cust_amt_60m: sum of amounts over transfers or logins of same customer, 60 min, excl
 f.dev_big_60m: number of transfers or MFS cash-outs from same device with amount 10000 or more, 60 min, excl
 f.dev_fail_30m: number of failed logins on same DEVICE, 30 min, excl
 f.dev_people_60m: number of different customers among logins or transfers on same device, 60 min, excl
 f.devices_60m: number of different devices among logins of same customer, 60 min, excl
 f.failed_25m: number of failed logins of same customer, 25 min, excl
 f.failed_logins_20m / f.failed_logins_30m / f.failed_logins_45m / f.failed_logins_60m: number of failed logins of same customer in 20/30/45/60 min, excl (no other windows exist)
 f.last_memo: memo of the latest earlier transfer of same account
 f.last_out_memo: memo of the latest earlier transfer or MFS cash-out of same account
 f.last_reset_method: method of the latest earlier password reset of same customer
 f.new_device: new device of the latest earlier device change of same customer
 f.mins_since_device_change: minutes since latest device change of same customer
 f.mins_since_fail: minutes since latest failed login of same customer
 f.mins_since_login: minutes since latest successful login of same customer
 f.mins_since_out: minutes since latest outgoing payment of same account
 f.mins_since_reset: minutes since latest password reset of same customer
 f.mins_since_sim_swap: minutes since latest SIM swap of same customer ("SIM was swapped X minutes ago or less" -> lte X)
 f.out_cnt_60m: number of outgoing payments of same account, 60 min, excl
 f.out_count_10m / _15m / _20m / _25m / _30m: number of outgoing payments of same account in 10/15/20/25/30 min, excl (no other windows)
 f.out_sum_15m / _30m / _60m / _90m: sum of amounts of outgoing payments of same account in 15/30/60/90 min, excl
 f.out_sum_30m_inc: sum of amounts of outgoing payments of same account, 30 min, incl (current counts)
 f.out_new_sum_90m: sum of amounts of transfers of same account to payees never paid before, 90 min, excl
 f.tr_max_60m: largest amount among transfers of same account, 60 min, excl

EXAMPLE
Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
Output: {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}
Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}
"""

_cache = {}
_SEM = asyncio.Semaphore(int(os.getenv('LLM_CONCURRENCY', '6')) * max(1, len(KEYS)))
_inflight = {}


def _load_cache():
    if CACHE_FILE and os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                _cache.update(json.load(f))
        except Exception:
            pass


_load_cache()


def _save_cache():
    if not CACHE_FILE:
        return
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
    except Exception:
        pass


def _valid_cond(c, depth=0):
    if depth > 8 or not isinstance(c, dict):
        return False
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return isinstance(c[k], list) and all(_valid_cond(x, depth + 1) for x in c[k])
    if "not" in c:
        return _valid_cond(c["not"], depth + 1)
    if "fact" in c and "op" in c:
        if c["op"] not in OPS or not isinstance(c["fact"], str):
            return False
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            return False
        return True
    return False


def _clean(obj):
    if not isinstance(obj, dict):
        return None
    when, then = obj.get("when"), obj.get("then")
    if not isinstance(then, dict) or not _valid_cond(when):
        return None
    d, r = then.get("decision"), then.get("reason")
    if d not in DECISIONS or r not in REASONS:
        return None
    freeze = bool(then.get("freeze")) and d == "DECLINE"
    stop = obj.get("stop")
    if not isinstance(stop, bool):
        return None
    return {"when": when, "then": {"decision": d, "reason": r, "freeze": freeze}, "stop": stop}


def _extract_json(s):
    s = s.strip()
    s = re.sub(r"^```(?:json)?", "", s).strip()
    s = re.sub(r"```$", "", s).strip()
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j < 0:
        raise ValueError("no json")
    return json.loads(s[i:j + 1])


async def _call_llm(client, text, model=MODEL, key=None):
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Text: " + json.dumps(text, ensure_ascii=False) + "\nOutput:"},
        ],
        "response_format": {"type": "json_object"},
    }
    if REASONING:
        body["reasoning_effort"] = REASONING
    hdr = {"Authorization": f"Bearer {key or _next_key()}"}
    r = await client.post(f"{BASE_URL}/chat/completions", json=body, headers=hdr)
    if r.status_code == 400:  # provider without response_format support
        body.pop("response_format", None)
        r = await client.post(f"{BASE_URL}/chat/completions", json=body, headers=hdr)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    return _clean(_extract_json(content))


async def compile_text(text, deadline_s=7.0):
    if text in _cache:
        return _cache[text]
    if text in _inflight:
        return await asyncio.shield(_inflight[text])

    async def work():
        loop = asyncio.get_event_loop()
        end = loop.time() + deadline_s
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            for attempt in range(40):
                left = end - loop.time()
                if left < 0.5:
                    break
                model = MODELS[(attempt // len(KEYS)) % len(MODELS)]
                try:
                    async with _SEM:
                        res = await asyncio.wait_for(_call_llm(client, text, model, _next_key()), timeout=min(left, TIMEOUT))
                    if res:
                        _cache[text] = res
                        _save_cache()
                        return res
                except Exception as e:  # noqa
                    print("compile error:", model, repr(e)[:200], flush=True)
                    await asyncio.sleep(min(0.3 * (attempt + 1), 2.0) + random.random() * 0.3)
        return None

    fut = asyncio.ensure_future(work())
    _inflight[text] = fut
    try:
        return await asyncio.shield(fut)
    finally:
        _inflight.pop(text, None)


BATCH_SUFFIX = """
You will receive SEVERAL rule texts as a JSON array. Compile each one independently with all the rules above.
Output ONLY: {"rules": [<compiled rule 1>, <compiled rule 2>, ...]} with exactly one entry per text, in the same order."""


async def _call_batch(client, texts, model, key=None):
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT + BATCH_SUFFIX},
            {"role": "user", "content": "Texts: " + json.dumps(texts, ensure_ascii=False) + "\nOutput:"},
        ],
        "response_format": {"type": "json_object"},
    }
    if REASONING:
        body["reasoning_effort"] = REASONING
    hdr = {"Authorization": f"Bearer {key or _next_key()}"}
    r = await client.post(f"{BASE_URL}/chat/completions", json=body, headers=hdr)
    if r.status_code == 400:
        body.pop("response_format", None)
        r = await client.post(f"{BASE_URL}/chat/completions", json=body, headers=hdr)
    r.raise_for_status()
    obj = _extract_json(r.json()["choices"][0]["message"]["content"])
    arr = obj.get("rules") if isinstance(obj, dict) else None
    if not isinstance(arr, list) or len(arr) != len(texts):
        return None
    out = [_clean(x) for x in arr]
    return out if all(out) else None


async def compile_batch(texts, deadline_s):
    """One LLM request for all texts of a ruleset (saves rate limit)."""
    loop = asyncio.get_event_loop()
    end = loop.time() + deadline_s
    async with httpx.AsyncClient(timeout=TIMEOUT + 4) as client:
        for attempt in range(40):
            left = end - loop.time()
            if left < 0.5:
                break
            model = MODELS[(attempt // len(KEYS)) % len(MODELS)]
            try:
                async with _SEM:
                    res = await asyncio.wait_for(_call_batch(client, texts, model, _next_key()), timeout=min(left, TIMEOUT + 4))
                if res:
                    for t, c in zip(texts, res):
                        _cache[t] = c
                    _save_cache()
                    return res
            except Exception as e:  # noqa
                print("batch error:", model, repr(e)[:200], flush=True)
                await asyncio.sleep(min(0.3 * (attempt + 1), 2.0) + random.random() * 0.3)
    return None


_batch_inflight = {}


async def compile_ruleset(rs, deadline_s=22.0):
    """Returns a ruleset with compiled rules, or None on failure."""
    rules = rs.get("rules") or []
    todo = [r for r in rules if r.get("enabled")]
    texts = [r["text"] for r in todo]
    missing = sorted({t for t in texts if t not in _cache})
    if len(missing) == 1:
        await compile_text(missing[0], deadline_s)
    elif missing:
        key = json.dumps(missing)
        fut = _batch_inflight.get(key)
        if fut is None:
            fut = asyncio.ensure_future(compile_batch(missing, deadline_s))
            _batch_inflight[key] = fut
            fut.add_done_callback(lambda f, k=key: _batch_inflight.pop(k, None))
        res = await asyncio.shield(fut)
        if res is None:  # batch failed: try one by one with whatever time is left
            await asyncio.gather(*(compile_text(t, max(deadline_s / 2, 3)) for t in missing if t not in _cache))
    out = []
    for r in rules:
        nr = {"id": r["id"], "priority": r["priority"], "enabled": bool(r.get("enabled")),
              "text": r.get("text", "")}
        if nr["enabled"]:
            c = _cache.get(r["text"])
            if c is None:
                return None
            nr["compiled"] = c
        out.append(nr)
    return {"version": rs.get("version"), "default": rs["default"], "rules": out}


def prefetch(rs):
    """Start compiling as soon as a ruleset arrives (even out of order)."""
    try:
        asyncio.ensure_future(compile_ruleset(rs, 22.0))
    except Exception:
        pass
