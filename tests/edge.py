import asyncio, json, sys, time, httpx
B = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CUST = {"id":"C-1","segment":"SALARIED","age_band":"26-35","account_age_days":100,"last_active_days":1,"avg_monthly_out":10000,"home_geo":"Dhaka"}
CUST2 = dict(CUST, id="C-2")
TXT_BIG = "If the amount is 30000 Taka or more, decline it as an account takeover and freeze the account, and don't check any further rules."
TXT_MID = "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
def ts(m): h, mm = divmod(m, 60); return f"2026-12-10T{22+h:02d}:{mm:02d}:00+06:00"
def ev(sid, seq, typ, m, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}; e.update(kw); return e
def tr(sid, seq, m, amt, acct="A-1", cust=CUST, rail="NPSB", cp="X-9"):
    return ev(sid, seq, "TRANSFER", m, customer=cust, account_id=acct, amount=amt, rail=rail, device_id="D1", geo="Dhaka",
              counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": None})
fails = 0
def check(name, cond, info=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name, "" if cond else info)
    if not cond: fails += 1
async def main():
    async with httpx.AsyncClient(timeout=10) as c:
        P = lambda e: c.post(B + "/decide", content=json.dumps(e) if not isinstance(e, str) else e)
        sid = "E-" + str(int(time.time()))
        start = ev(sid, 1, "SESSION_START", 0, config={"night_start": ts(0), "night_end": ts(100), "hold_capacity_per_hour": 2,
              "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
              {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}],
              "rules": {"version": "1", "default": {"decision": "APPROVE", "reason": "NONE"},
              "rules": [{"id": "R1", "priority": 1, "enabled": True, "text": TXT_BIG},
                        {"id": "R2", "priority": 2, "enabled": True, "text": TXT_MID}]}})
        r = await P(start); check("start ack", r.status_code == 200 and r.json()["decision"] == "ACK", r.text)
        r = await P("{bad"); check("malformed", r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"})
        r = await P(dict(tr(sid, 2, 1, 100), amount=-5)); check("invalid amount", r.json() == {"error": "INVALID_FIELD"}, r.text)
        e = tr(sid, 2, 1, 100); del e["rail"]; r = await P(e); check("missing field", r.json() == {"error": "MISSING_FIELD"}, r.text)
        r = await P(dict(tr(sid, 2, 1, 100), type="FOO")); check("unknown type", r.json() == {"error": "UNKNOWN_TYPE"}, r.text)
        r = await P(dict(tr(sid, 2, 1, 100), session_id="nope")); check("unknown session", r.json() == {"error": "UNKNOWN_SESSION"}, r.text)
        r = await P(tr(sid, 2, 1, 100, acct="A-77")); check("unknown account", r.json() == {"error": "UNKNOWN_ACCOUNT"}, r.text)
        r = await P(tr(sid, 2, 1, 100)); check("approve small", r.json()["decision"] == "APPROVE" and r.json()["balance_after"] == 99900, r.text)
        r = await P(tr(sid, 2, 1, 100)); check("duplicate same", r.json()["balance_after"] == 99900)
        r = await P(tr(sid, 2, 1, 200)); check("payload mismatch", r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}, r.text)
        # holds: capacity 2 per hour
        r = await P(tr(sid, 3, 2, 6000)); check("hold 1", r.json()["decision"] == "HOLD" and r.json()["balance_after"] == 93900, r.text)
        r = await P(tr(sid, 4, 3, 6000)); check("hold 2", r.json()["decision"] == "HOLD", r.text)
        r = await P(tr(sid, 5, 4, 6000)); j = r.json()
        check("hold cap exceeded", j["decision"] == "APPROVE" and j["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and j["matched_rules"] == ["R2"], r.text)
        r = await P(ev(sid, 6, "ANALYST_VERDICT", 5, ref_seq=3, verdict="FRAUD")); check("verdict ack", r.json()["decision"] == "ACK")
        # out of order: send 8 then 7
        t8 = asyncio.ensure_future(P(tr(sid, 8, 7, 100))); await asyncio.sleep(0.1)
        r7 = await P(tr(sid, 7, 6, 100)); r8 = await t8
        check("ooo order", r7.json()["balance_after"] == 87800 and r8.json()["balance_after"] == 87700, (r7.text, r8.text))
        # gap: seq 9 lost, send 10
        t0 = time.time(); r = await P(tr(sid, 10, 9, 100)); dt = time.time() - t0
        check("gap given up ~1.5s", r.status_code == 200 and 1.3 < dt < 3, f"{dt:.2f}s {r.text}")
        r = await P(tr(sid, 9, 8, 100)); check("stale seq", r.status_code == 409 and r.json() == {"error": "STALE_SEQ"}, r.text)
        # rush: 30 concurrent 4000 withdrawals from A-1 (balance 87700) -> features + funds
        bal = 87700
        rs = await asyncio.gather(*(P(tr(sid, 11 + k, 20 + k, 4000)) for k in range(30)))
        js = [x.json() for x in rs]
        appr = sum(1 for j in js if j["decision"] == "APPROVE")
        check("rush never overdraws", min(j["balance_after"] for j in js) >= 0 and appr == bal // 4000, f"approved {appr}")
        # freeze
        r = await P(tr(sid, 41, 60, 30000)); j = r.json()
        check("insufficient", j["reason_codes"] == ["INSUFFICIENT_FUNDS"], r.text)
        r = await P(ev(sid, 42, "SALARY_CREDIT", 61, customer=CUST, account_id="A-1", amount=50000, source="ACME"))
        check("salary credit", r.json()["decision"] == "APPROVE", r.text)
        r = await P(tr(sid, 43, 62, 30000)); j = r.json()
        check("decline+freeze", j["decision"] == "DECLINE" and j["actions"] == [{"type": "FREEZE", "account_id": "A-1"}], r.text)
        r = await P(tr(sid, 44, 63, 10)); check("frozen", r.json()["reason_codes"] == ["ACCOUNT_FROZEN"], r.text)
        r = await P(tr(sid, 45, 64, 10, acct="A-2", cust=CUST2, rail="INTERNAL", cp="A-1")); check("internal ok", r.json()["balance_after"] == 990, r.text)
        r = await P(tr(sid, 46, 65, 10, acct="A-2", cust=CUST2, rail="INTERNAL", cp="A-99")); check("internal unknown", r.json() == {"error": "UNKNOWN_ACCOUNT"}, r.text)
    print("\nFAILS:", fails)
asyncio.run(main())
