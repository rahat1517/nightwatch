"""Rule evaluation, built-in facts and features for Night Watch."""
import math
import unicodedata
from datetime import datetime, date, timedelta, timezone

DHAKA = timezone(timedelta(hours=6))


class _Missing:
    def __repr__(self):
        return "MISSING"


MISSING = _Missing()

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
OUT = MONEY_OUT


def parse_ts(s):
    return datetime.fromisoformat(s)


def ts_epoch(s):
    return parse_ts(s).timestamp()


# ---------------------------------------------------------------- JSON typing
def jtype(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if v is None:
        return "null"
    if isinstance(v, list):
        return "arr"
    return "obj"


def jeq(a, b):
    ta, tb = jtype(a), jtype(b)
    if ta != tb:
        return False
    return a == b


def is_missing(v):
    return v is MISSING or v is None


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def get_path(obj, path):
    cur = obj
    for p in path.split("."):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return MISSING
    if cur is None:
        return MISSING
    return cur


# ---------------------------------------------------------------- operators
def norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val, op, value):
    if op == "is_missing":
        return is_missing(fact_val)
    if is_missing(fact_val):
        return False
    if op in ("eq", "neq"):
        if jtype(fact_val) != jtype(value):
            return False
        return (fact_val == value) if op == "eq" else (fact_val != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_num(fact_val) and is_num(value)):
            return False
        return {"gt": fact_val > value, "gte": fact_val >= value,
                "lt": fact_val < value, "lte": fact_val <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(jeq(fact_val, x) for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(value, list):
            return False
        f = norm(fact_val)
        return any(isinstance(x, str) and norm(x) in f for x in value)
    return False


def eval_cond(cond, resolve):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, resolve) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, resolve) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], resolve)
    if "fact" in cond:
        return eval_leaf(resolve(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


def cond_facts(cond, out):
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                cond_facts(c, out)
            return
    if "not" in cond:
        cond_facts(cond["not"], out)
        return
    if "fact" in cond and cond["fact"] not in out:
        out.append(cond["fact"])


# ---------------------------------------------------------------- features
KEYS = {
    "account": lambda e: get_path(e, "account_id"),
    "customer": lambda e: get_path(e, "customer.id"),
    "card": lambda e: get_path(e, "card_id"),
    "device": lambda e: get_path(e, "device_id"),
    "payee": lambda e: get_path(e, "counterparty.account_id"),
}


def _amount_ge(n):
    return lambda e: is_num(e.get("amount")) and e["amount"] >= n


def _amount_le(n):
    return lambda e: is_num(e.get("amount")) and e["amount"] <= n


def _success(b):
    return lambda e: e.get("success") is b


def _first_seen_missing(e):
    return is_missing(get_path(e, "counterparty.first_seen"))


def F(agg, types, key, window=None, inc=False, filt=None, field=None):
    return dict(agg=agg, types=set(types), key=key, window=window, inc=inc, filt=filt, field=field)


T, M, C, B, L = "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN"

FEATURES = {
    "f.agents_90m": F("distinct", [M], "account", 90, True, field="agent_id"),
    "f.bills_20m": F("count", [B], "account", 20),
    "f.card_30m": F("count", [C], "card", 30),
    "f.card_cnt_5m": F("count", [C], "card", 5),
    "f.card_count_10m": F("count", [C], "card", 10),
    "f.card_max_120m": F("max", [C], "card", 120, True),
    "f.card_max_30m": F("max", [C], "card", 30),
    "f.card_txn_15m": F("count", [C], "card", 15),
    "f.cash_count_60m": F("count", [M], "customer", 60),
    "f.cash_max_45m": F("max", [M], "account", 45),
    "f.cashouts_10m": F("count", [M], "account", 10),
    "f.cp_senders_30m": F("distinct", [T], "payee", 30, True, field="account_id"),
    "f.cust_amt_60m": F("sum", [T, L], "customer", 60),
    "f.dev_big_60m": F("count", [T, M], "device", 60, filt=_amount_ge(10000)),
    "f.dev_fail_30m": F("count", [L], "device", 30, filt=_success(False)),
    "f.dev_people_60m": F("distinct", [L, T], "device", 60, field="customer.id"),
    "f.devices_60m": F("distinct", [L], "customer", 60, field="device_id"),
    "f.failed_25m": F("count", [L], "customer", 25, filt=_success(False)),
    "f.last_memo": F("last", [T], "account", field="memo"),
    "f.last_out_memo": F("last", [T, M], "account", field="memo"),
    "f.last_reset_method": F("last", ["PASSWORD_RESET"], "customer", field="method"),
    "f.mins_since_device_change": F("since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": F("since", [L], "customer", filt=_success(False)),
    "f.mins_since_login": F("since", [L], "customer", filt=_success(True)),
    "f.mins_since_out": F("since", OUT, "account"),
    "f.mins_since_reset": F("since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": F("since", ["SIM_SWAP"], "customer"),
    "f.new_device": F("last", ["DEVICE_CHANGE"], "customer", field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT, "account", 60),
    "f.out_new_sum_90m": F("sum", [T], "account", 90, filt=_first_seen_missing),
    "f.out_sum_30m_inc": F("sum", OUT, "account", 30, True),
    "f.payers_60m": F("distinct", [T], "payee", 60, field="account_id"),
    "f.senders_15m": F("distinct", [T], "payee", 15, True, field="account_id"),
    "f.senders_to_cp_60m": F("distinct", [T], "payee", 60, True, field="account_id"),
    "f.small_card_10m": F("count", [C], "card", 10, filt=_amount_le(100)),
    "f.tr_max_60m": F("max", [T], "account", 60),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = F("count", [L], "customer", n, filt=_success(False))
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = F("count", OUT, "account", n)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = F("sum", OUT, "account", n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}
KNOWN_FACTS = set(FEATURES) | BUILTINS


def compute_feature(name, ev, t, history):
    spec = FEATURES[name]
    kv = KEYS[spec["key"]](ev)
    if is_missing(kv):
        return MISSING
    types, filt, W = spec["types"], spec["filt"], spec["window"]
    agg, field = spec["agg"], spec["field"]

    def qualifies(e):
        if e.get("type") not in types:
            return False
        k = KEYS[spec["key"]](e)
        if is_missing(k) or not jeq(k, kv):
            return False
        if filt and not filt(e):
            return False
        return True

    if agg in ("last", "since"):
        for item in reversed(history):
            e = item["event"]
            if qualifies(e):
                if agg == "since":
                    return int(math.floor((t - item["t"]) / 60))
                v = get_path(e, field)
                return MISSING if is_missing(v) else v
        return MISSING

    lo = t - W * 60
    pool = [item["event"] for item in history if lo <= item["t"] <= t and qualifies(item["event"])]
    if spec["inc"] and qualifies(ev):
        pool.append(ev)
    if agg == "count":
        return len(pool)
    if agg == "sum":
        return sum(e["amount"] for e in pool if is_num(e.get("amount")))
    if agg == "max":
        vals = [e["amount"] for e in pool if is_num(e.get("amount"))]
        return max(vals) if vals else MISSING
    if agg == "distinct":
        seen = set()
        for e in pool:
            v = get_path(e, field)
            if is_missing(v):
                continue
            seen.add((jtype(v), v if not isinstance(v, (dict, list)) else repr(v)))
        return len(seen)
    return MISSING


def dhaka_date(ts):
    return parse_ts(ts).astimezone(DHAKA).date()


def compute_builtin(name, ev, sess, balance_before):
    typ = ev.get("type")
    if name == "account.balance":
        return balance_before if typ in MONEY_OUT else MISSING
    if name == "txn.hour":
        return parse_ts(ev["ts"]).astimezone(DHAKA).hour if typ in MONEY_OUT else MISSING
    if name == "txn.geo_is_home":
        if typ not in MONEY_OUT:
            return MISSING
        geo = get_path(ev, "geo")
        home = get_path(ev, "customer.home_geo")
        if is_missing(geo):
            return MISSING
        return isinstance(home, str) and geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if typ not in MONEY_OUT:
            return MISSING
        avg = ev["customer"].get("avg_monthly_out") or 0
        return (ev["amount"] * 100) // max(1, avg)
    if typ != "TRANSFER":
        return MISSING
    cp = ev["counterparty"]
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        return (dhaka_date(ev["ts"]) - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in sess.fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        cust = ev["customer"]["id"]
        payee = cp.get("account_id")
        t = ts_epoch(ev["ts"])
        for item in reversed(sess.history):
            e = item["event"]
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                    and jeq(get_path(e, "beneficiary.account_id"), payee)):
                return int(math.floor((t - item["t"]) / 60))
        return MISSING
    return MISSING


def make_resolver(ev, sess, balance_before):
    t = ts_epoch(ev["ts"])
    cache = {}

    def resolve(name):
        if name in cache:
            return cache[name]
        if not isinstance(name, str):
            v = MISSING
        elif name.startswith("event."):
            v = get_path(ev, name[6:])
        elif name in FEATURES:
            v = compute_feature(name, ev, t, sess.history)
        elif name in BUILTINS:
            v = compute_builtin(name, ev, sess, balance_before)
        else:
            v = MISSING
        cache[name] = v
        return v

    return resolve


SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def run_rules(ruleset, resolve):
    """Returns decision, reason_codes, matched rule ids, freeze flag, facts dict."""
    rules = [r for r in ruleset["rules"] if r.get("enabled")]
    rules.sort(key=lambda r: (r["priority"], r["id"]))

    # facts: everything an enabled rule reads (except event.* and unknown names)
    names = []
    for r in rules:
        if r.get("compiled"):
            cond_facts(r["compiled"]["when"], names)
    facts = {}
    for n in names:
        if n in KNOWN_FACTS:
            v = resolve(n)
            facts[n] = None if v is MISSING else v

    matched = []
    for r in rules:
        c = r.get("compiled")
        if not c:
            continue
        if eval_cond(c["when"], resolve):
            matched.append(r)
            if c.get("stop"):
                break

    if not matched:
        d = ruleset["default"]
        return d["decision"], [d["reason"]], [], False, facts

    decision = max((m["compiled"]["then"]["decision"] for m in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for m in matched:
        rc = m["compiled"]["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        m["compiled"]["then"]["decision"] == "DECLINE" and m["compiled"]["then"].get("freeze")
        for m in matched)
    return decision, reasons, [m["id"] for m in matched], freeze, facts
