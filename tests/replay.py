"""Replay a Night file against a running service and compare answers.
usage: python tests/replay.py Night_Watch_Night_0.json [base_url]"""
import asyncio, json, sys, uuid
import httpx

IGNORE = {"explanation"}

def cmp(exp, got):
    diffs = []
    for k, v in exp.items():
        if k in IGNORE: continue
        if k == "facts":
            g = got.get("facts") or {}
            for fk, fv in v.items():
                if g.get(fk, "<absent>") != fv:
                    diffs.append(f"facts.{fk}: want {fv!r} got {g.get(fk,'<absent>')!r}")
        elif got.get(k) != v:
            diffs.append(f"{k}: want {v!r} got {got.get(k)!r}")
    return diffs

async def main(path, base):
    night = json.load(open(path, encoding="utf-8"))
    sid = "T-" + uuid.uuid4().hex[:6]
    ok = bad = 0
    async with httpx.AsyncClient(timeout=10) as c:
        async def send(d, delay=0):
            await asyncio.sleep(delay)
            ev = dict(d["event"]); ev["session_id"] = sid
            r = await c.post(base + "/decide", json=ev)
            return d, r
        dl = night["deliveries"]; i = 0
        while i < len(dl):
            if dl[i]["wave"] == "seq":
                batch = [dl[i]]; i += 1
            else:
                w = dl[i]["wave"]; b = dl[i].get("block")
                batch = []
                while i < len(dl) and dl[i]["wave"] == w and dl[i].get("block") == b:
                    batch.append(dl[i]); i += 1
            res = await asyncio.gather(*(send(d, k * 0.05) for k, d in enumerate(batch)))
            for d, r in res:
                exp = d["body"]; got = r.json()
                diffs = ([f"status want {d['status']} got {r.status_code}"] if r.status_code != d["status"] else []) + cmp(exp, got)
                seq = d["event"].get("seq"); typ = d["event"].get("type")
                if diffs: bad += 1; print(f"FAIL seq {seq} {typ}: " + "; ".join(diffs))
                else: ok += 1; print(f"ok   seq {seq} {typ} -> {got.get('decision', got.get('error'))}")
    print(f"\n{ok} ok, {bad} failed")

asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"))
