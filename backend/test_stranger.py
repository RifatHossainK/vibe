"""Stranger Chat verification: matching, messaging, typing, next, report."""
import asyncio
import json
import sys

import websockets

WS = "ws://127.0.0.1:8000/ws/stranger"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


async def recv_until(ws, mtype, timeout=8):
    async def _run():
        while True:
            raw = await ws.recv()
            d = json.loads(raw)
            if d.get("type") == mtype:
                return d
    return await asyncio.wait_for(_run(), timeout)


async def main():
    async with websockets.connect(WS) as a, websockets.connect(WS) as b:
        ha = await recv_until(a, "hello")
        check("A hello + online", ha.get("online", 0) >= 1, str(ha))
        await recv_until(b, "hello")

        await a.send(json.dumps({"type": "start", "gender": "male", "lookingFor": "any"}))
        w = await recv_until(a, "waiting")
        check("A waiting", w.get("type") == "waiting")

        await b.send(json.dumps({"type": "start", "gender": "female", "lookingFor": "any"}))
        ma = await recv_until(a, "matched")
        mb = await recv_until(b, "matched")
        check("both matched", ma.get("partnerGender") == "female" and mb.get("partnerGender") == "male", f"{ma} {mb}")

        await a.send(json.dumps({"type": "typing"}))
        t = await recv_until(b, "typing")
        check("typing forwarded", t.get("type") == "typing")

        await a.send(json.dumps({"type": "msg", "text": "hi stranger"}))
        m = await recv_until(b, "msg")
        check("msg A->B", m.get("text") == "hi stranger", str(m))

        await b.send(json.dumps({"type": "seen"}))
        s = await recv_until(a, "seen")
        check("seen forwarded", s.get("type") == "seen")

        await a.send(json.dumps({"type": "msg", "text": "amar number 01712345678"}))
        w2 = await recv_until(a, "warn")
        check("phone number blocked", "ফোন" in (w2.get("text") or ""), str(w2))

        await b.send(json.dumps({"type": "next"}))
        left = await recv_until(a, "partner_left")
        check("A gets partner_left on B next", left.get("type") == "partner_left")
        wb = await recv_until(b, "waiting")
        check("B waiting again", wb.get("type") == "waiting")

        await a.send(json.dumps({"type": "start", "gender": "male", "lookingFor": "any"}))
        ma2 = await recv_until(a, "matched")
        mb2 = await recv_until(b, "matched")
        check("re-matched after next", ma2.get("type") == "matched" and mb2.get("type") == "matched")

        await a.send(json.dumps({"type": "report", "reason": "test"}))
        r = await recv_until(a, "reported")
        check("report accepted", r.get("type") == "reported")
        left2 = await recv_until(b, "partner_left")
        check("B disconnected after report", left2.get("type") == "partner_left")

    passed = sum(1 for _, ok in results if ok)
    print(f"\n{passed}/{len(results)} passed")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
