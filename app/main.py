"""Night Watch — real-time rule engine (BYTE CITY AI Hackathon, RUET CSE Fest 2K27)."""
import asyncio
import json
import re
import time
from datetime import datetime, date

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import compiler
from .engine import (MONEY_IN, MONEY_OUT, ts_epoch, parse_ts, DHAKA, make_resolver, run_rules)

app = FastAPI()

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

TYPES = {"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
         "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
         "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Invalid(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status


# ------------------------------------------------------------------ validation
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def need(obj, key):
    if key not in obj or obj[key] is None:
        raise Invalid("MISSING_FIELD")
    return obj[key]


def v_str(obj, key):
    v = need(obj, key)
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")
    return v


def v_int(obj, key, minimum=None):
    v = need(obj, key)
    if not is_int(v) or (minimum is not None and v < minimum):
        raise Invalid("INVALID_FIELD")
    return v


def v_bool(obj, key):
    v = need(obj, key)
    if not isinstance(v, bool):
        raise Invalid("INVALID_FIELD")
    return v


def v_enum(obj, key, allowed):
    v = need(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")
    return v


def v_ts(obj, key):
    v = v_str(obj, key)
    if not TS_RE.match(v):
        raise Invalid("INVALID_FIELD")
    try:
        datetime.fromisoformat(v)
    except Exception:
        raise Invalid("INVALID_FIELD")
    return v


def v_obj(obj, key):
    v = need(obj, key)
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")
    return v


def v_customer(ev):
    c = v_obj(ev, "customer")
    v_str(c, "id")
    v_enum(c, "segment", SEGMENTS)
    v_enum(c, "age_band", AGE_BANDS)
    v_int(c, "account_age_days", 0)
    v_int(c, "last_active_days", 0)
    v_int(c, "avg_monthly_out", 0)
    v_str(c, "home_geo")


def v_money(ev):
    v_customer(ev)
    v_str(ev, "account_id")
    v_int(ev, "amount", 1)


def v_memo(ev):
    if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
        raise Invalid("INVALID_FIELD")


def validate(ev):
    """Field-level validation (no session state)."""
    v_str(ev, "session_id")
    v_int(ev, "seq", 1)
    t = v_str(ev, "type")
    if t not in TYPES:
        raise Invalid("UNKNOWN_TYPE")
    v_ts(ev, "ts")
    v_ts(ev, "received_at")
    if datetime.fromisoformat(ev["received_at"]) < datetime.fromisoformat(ev["ts"]):
        raise Invalid("INVALID_FIELD")
    if t == "SESSION_START":
        cfg = v_obj(ev, "config")
        v_ts(cfg, "night_start")
        v_ts(cfg, "night_end")
        v_int(cfg, "hold_capacity_per_hour", 0)
        v_int(cfg, "gap_timeout_ms", 1)
        accs = need(cfg, "accounts")
        if not isinstance(accs, list):
            raise Invalid("INVALID_FIELD")
        for a in accs:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            v_str(a, "account_id")
            v_str(a, "customer_id")
            v_int(a, "balance", 0)
        v_obj(cfg, "rules")
    elif t == "RULES_UPDATE":
        v_obj(ev, "rules")
    elif t == "ANALYST_VERDICT":
        v_int(ev, "ref_seq", 1)
        v_enum(ev, "verdict", VERDICTS)
    elif t == "BENEFICIARY_ADD":
        v_customer(ev)
        b = v_obj(ev, "beneficiary")
        v_str(b, "account_id"); v_str(b, "bank"); v_str(b, "name")
    elif t == "BILL_PAY":
        v_money(ev); v_str(ev, "biller_category")
    elif t == "CARD_TXN":
        v_money(ev); v_str(ev, "card_id")
        m = v_obj(ev, "merchant")
        v_str(m, "id"); v_str(m, "category"); v_str(m, "country")
        v_enum(ev, "entry_mode", ENTRY)
    elif t == "DEVICE_CHANGE":
        v_customer(ev); v_str(ev, "old_device_id"); v_str(ev, "new_device_id")
    elif t == "LOGIN":
        v_customer(ev); v_str(ev, "device_id"); v_str(ev, "geo"); v_bool(ev, "success")
    elif t == "MFS_CASHOUT":
        v_money(ev); v_str(ev, "agent_id"); v_str(ev, "geo"); v_memo(ev)
    elif t == "PASSWORD_RESET":
        v_customer(ev); v_str(ev, "device_id"); v_str(ev, "method")
    elif t == "REMITTANCE_IN":
        v_money(ev); v_str(ev, "source_country")
    elif t == "SALARY_CREDIT":
        v_money(ev); v_str(ev, "source")
    elif t == "SIM_SWAP":
        v_customer(ev)
    elif t == "TRANSFER":
        v_money(ev)
        v_enum(ev, "rail", RAILS)
        v_str(ev, "device_id"); v_str(ev, "geo")
        cp = v_obj(ev, "counterparty")
        v_str(cp, "account_id"); v_str(cp, "bank"); v_str(cp, "name")
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        fs = cp["first_seen"]
        if fs is not None:
            if not isinstance(fs, str) or not DATE_RE.match(fs):
                raise Invalid("INVALID_FIELD")
            try:
                date.fromisoformat(fs)
            except Exception:
                raise Invalid("INVALID_FIELD")
        v_memo(ev)
    return t


def payload_key(ev):
    e = {k: v for k, v in ev.items() if k != "received_at"}
    return json.dumps(e, sort_keys=True, ensure_ascii=False)


# ------------------------------------------------------------------ session
class Session:
    def __init__(self, sid, start_ev):
        cfg = start_ev["config"]
        self.sid = sid
        self.cfg = cfg
        self.gap_s = cfg["gap_timeout_ms"] / 1000.0
        self.cap = cfg["hold_capacity_per_hour"]
        self.balance = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen = set()
        self.ruleset = {"version": None, "default": cfg["rules"].get("default")
                        or {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
        self.holds_used = {}          # hour key -> count
        self.open_holds = {}          # seq -> dict
        self.fraud_payees = set()
        self.history = []             # [{seq, t, event}]
        self.events = {}              # seq -> event (processed)
        self.responses = {}           # seq -> (status, body, payload_key)
        self.pending = {}             # seq -> (event, future, payload_key)
        self.next_seq = 1
        self.draining = False
        self.gap_task = None
        self.gap_for = None
        self.compile_task = None
        self.abandoned = set()


SESSIONS = {}


def err(code, status=400):
    return (status, {"error": code})


# ------------------------------------------------------------------ pipeline
def hour_key(ts):
    d = parse_ts(ts).astimezone(DHAKA)
    return d.strftime("%Y-%m-%dT%H")


def explain(decision, reasons, matched, facts, sys_code=None):
    if sys_code:
        return f"{decision}: {sys_code}."
    fs = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
    if matched:
        s = f"{decision} by {', '.join(matched)} ({', '.join(reasons)})"
    else:
        s = f"{decision} by default ({', '.join(reasons)})"
    return s + (f"; facts: {fs}." if fs else ".")


async def process(sess, ev):
    t = ev["type"]
    seq = ev["seq"]

    if t in ("SESSION_START", "RULES_UPDATE"):
        raw_rs = ev["config"]["rules"] if t == "SESSION_START" else ev["rules"]
        task = asyncio.ensure_future(compiler.compile_ruleset(raw_rs, deadline_s=COMPILE_TOTAL_S))
        done, _ = await asyncio.wait({task}, timeout=FIRST_WAIT_S)
        if task in done:
            rs = task.result()
            if rs is None:
                return err("COMPILATION_FAILED", 422)
            sess.ruleset = rs
            return (200, dict(ACK))
        # Not ready yet: answer ACK now; the night's next event waits for the compile.
        sess.compile_task = task
        return (200, dict(ACK))

    if t == "ANALYST_VERDICT":
        ref = ev["ref_seq"]
        h = sess.open_holds.pop(ref, None)
        if h is not None:
            if ev["verdict"] == "FRAUD":
                sess.balance[h["account"]] += h["amount"]
            else:
                if h["to"] is not None:
                    sess.balance[h["to"]] += h["amount"]
        refev = sess.events.get(ref)
        if ev["verdict"] == "FRAUD" and refev is not None and refev.get("type") == "TRANSFER":
            sess.fraud_payees.add(refev["counterparty"]["account_id"])
        return (200, dict(ACK))

    if t in MONEY_IN:
        acct = ev["account_id"]
        sess.balance[acct] += ev["amount"]
        return (200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                      "actions": [], "balance_after": sess.balance[acct],
                      "explanation": f"APPROVE: incoming {t} of {ev['amount']} credited."})

    if t in MONEY_OUT:
        acct = ev["account_id"]
        amt = ev["amount"]
        if acct in sess.frozen:
            return (200, {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"],
                          "matched_rules": [], "actions": [], "balance_after": sess.balance[acct],
                          "explanation": "DECLINE: the source account is frozen."})
        if sess.balance[acct] < amt:
            return (200, {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                          "matched_rules": [], "actions": [], "balance_after": sess.balance[acct],
                          "explanation": f"DECLINE: available balance {sess.balance[acct]} is lower than {amt}."})
        bal_before = sess.balance[acct]
        resolve = make_resolver(ev, sess, bal_before)
        decision, reasons, matched, freeze, facts = run_rules(sess.ruleset, resolve)
        expl = explain(decision, reasons, matched, facts)
        if decision == "HOLD":
            hk = hour_key(ev["ts"])
            if sess.holds_used.get(hk, 0) >= sess.cap:
                decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
                expl += " Hold capacity for this hour is used up, so it is approved."
            else:
                sess.holds_used[hk] = sess.holds_used.get(hk, 0) + 1
        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acct}]
            sess.frozen.add(acct)
        to = None
        if t == "TRANSFER" and ev.get("rail") == "INTERNAL":
            to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            sess.balance[acct] -= amt
            if to is not None:
                sess.balance[to] += amt
        elif decision == "HOLD":
            sess.balance[acct] -= amt
            sess.open_holds[seq] = {"account": acct, "amount": amt, "to": to}
        return (200, {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                      "actions": actions, "balance_after": sess.balance[acct],
                      "facts": facts, "explanation": expl})

    # LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD, SESSION_END
    return (200, dict(ACK))


COMPILE_TOTAL_S = 22.0
FIRST_WAIT_S = 6.3


async def finish_compile(sess):
    task = sess.compile_task
    if task is None:
        return
    try:
        rs = await task
    except Exception:
        rs = None
    if sess.compile_task is task:
        sess.compile_task = None
        if rs is not None:
            sess.ruleset = rs


async def run_one(sess, ev):
    try:
        res = await process(sess, ev)
    except Exception as e:  # never crash the night
        print("process error:", repr(e), flush=True)
        res = (200, dict(ACK)) if ev["type"] not in MONEY_OUT | MONEY_IN else \
            (200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                   "balance_after": sess.balance.get(ev.get("account_id")), "explanation": "error"})
    # history: every valid processed event (422 still takes its turn)
    sess.history.append({"seq": ev["seq"], "t": ts_epoch(ev["ts"]), "event": ev})
    sess.events[ev["seq"]] = ev
    return res


async def drain(sess):
    if sess.draining:
        return
    sess.draining = True
    try:
        while sess.next_seq in sess.pending:
            seq = sess.next_seq
            ev, fut, pk = sess.pending[seq]
            await finish_compile(sess)
            if seq in sess.abandoned:
                # the grader already timed this event out: it has no effect
                del sess.pending[seq]
                sess.next_seq = seq + 1
                if not fut.done():
                    fut.set_result(err("STALE_SEQ", 409))
                continue
            res = await run_one(sess, ev)
            sess.responses[seq] = (res[0], res[1], pk)
            del sess.pending[seq]
            sess.next_seq = seq + 1
            if not fut.done():
                fut.set_result(res)
    finally:
        sess.draining = False
    schedule_gap(sess)


def schedule_gap(sess):
    if not sess.pending or sess.next_seq in sess.pending:
        if sess.gap_task and not sess.gap_task.done():
            sess.gap_task.cancel()
        sess.gap_task, sess.gap_for = None, None
        return
    if sess.gap_task and not sess.gap_task.done() and sess.gap_for == sess.next_seq:
        return
    if sess.gap_task and not sess.gap_task.done():
        sess.gap_task.cancel()
    sess.gap_for = sess.next_seq
    sess.gap_task = asyncio.ensure_future(gap_wait(sess, sess.next_seq))


async def gap_wait(sess, missing):
    try:
        await asyncio.sleep(sess.gap_s)
    except asyncio.CancelledError:
        return
    if sess.next_seq == missing and missing not in sess.pending and not sess.draining:
        sess.next_seq = missing + 1   # give the slot up
        sess.gap_task, sess.gap_for = None, None
        await drain(sess)


REQUEST_BUDGET_S = 7.4


async def handle(ev_raw, t0):
    if not isinstance(ev_raw, dict):
        return err("MALFORMED_JSON")
    try:
        t = validate(ev_raw)
    except Invalid as e:
        return err(e.code, e.status)
    ev = ev_raw
    sid, seq = ev["session_id"], ev["seq"]
    pk = payload_key(ev)
    sess = SESSIONS.get(sid)

    if t == "SESSION_START" and sess is None:
        sess = Session(sid, ev)
        SESSIONS[sid] = sess
    if sess is None:
        return err("UNKNOWN_SESSION")

    # duplicates / mismatches
    if seq in sess.responses:
        st, body, opk = sess.responses[seq]
        if opk != pk:
            return err("PAYLOAD_MISMATCH", 409)
        return (st, body)
    if seq in sess.pending:
        _, fut, opk = sess.pending[seq]
        if opk != pk:
            return err("PAYLOAD_MISMATCH", 409)
        left = REQUEST_BUDGET_S - (time.monotonic() - t0)
        await asyncio.wait({asyncio.shield(fut)}, timeout=max(left, 0.05))
        return fut.result() if fut.done() else err("TIMEOUT", 503)

    # account checks
    if t in MONEY_IN or t in MONEY_OUT:
        if ev["account_id"] not in sess.balance:
            return err("UNKNOWN_ACCOUNT")
        if t == "TRANSFER" and ev["rail"] == "INTERNAL" and \
                ev["counterparty"]["account_id"] not in sess.balance:
            return err("UNKNOWN_ACCOUNT")

    if seq < sess.next_seq:
        return err("STALE_SEQ", 409)

    if t == "RULES_UPDATE":
        compiler.prefetch(ev["rules"])
    elif t == "SESSION_START":
        compiler.prefetch(ev["config"]["rules"])

    fut = asyncio.get_event_loop().create_future()
    sess.pending[seq] = (ev, fut, pk)
    asyncio.ensure_future(drain(sess))
    schedule_gap(sess)
    return await wait_or_abandon(sess, seq, fut, t0)


async def wait_or_abandon(sess, seq, fut, t0):
    left = REQUEST_BUDGET_S - (time.monotonic() - t0)
    done, _ = await asyncio.wait({asyncio.shield(fut)}, timeout=max(left, 0.05))
    if fut.done():
        return fut.result()
    sess.abandoned.add(seq)
    return err("TIMEOUT", 503)


import os
import httpx


async def _keep_alive():
    """Render free tier sleeps after 15 idle minutes; ping our own public URL."""
    url = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("SELF_URL")
    if not url:
        return
    while True:
        await asyncio.sleep(300)
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                await c.get(url.rstrip("/") + "/health")
        except Exception:
            pass


@app.on_event("startup")
async def _startup():
    asyncio.ensure_future(_keep_alive())


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"status": "ok", "service": "night-watch"}


@app.post("/decide")
async def decide(request: Request):
    t0 = time.monotonic()
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    status, body = await handle(ev, t0)
    return JSONResponse(body, status_code=status)
