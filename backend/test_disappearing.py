"""End-to-end verification for SEEN-based disappearing messages.

Run against a FRESH database (fresh DATA_DIR). BASE is read from the PORT
env var (default 8005), same style as test_e2e.py / test_admin.py.

Rule under test: a message sent while the timer is on does NOT start
counting at send time. It is stored with expires_at=None and
disappear_seconds=<timer> ("waiting to be seen"). The countdown starts
only when the RECIPIENT first reads it (REST POST /read or WS "read"):
expires_at = read time + timer, disappear_seconds cleared, and a
{"type": "message_expiring"} broadcast goes to all participants. A
message nobody has opened yet NEVER disappears, however long the timer
is. The sender reading their own chat never starts the timer. In a
group the FIRST other participant to read starts it.

Covers: timer set/validate, pending state on text + media (REST + WS),
unread-past-timer stays visible, sender-read does not start the timer,
REST + WS read start the timer (+ live broadcast), expiry hides content
from participants (history, list preview, media album, direct download)
while the admin still sees everything with the expired flag, group
first-reader rule, and timer OFF means messages never disappear.

Messages sent BEFORE this change already carry a send-time expires_at
and keep expiring on the old schedule — only new messages use the
seen rule (not testable here: a fresh DB has no old rows).
"""
import asyncio
import base64
import json as _json
import os
import sys
import time
from datetime import datetime, timezone

import httpx

PORT = os.environ.get("PORT", "8005")
BASE = f"http://127.0.0.1:{PORT}"
results = []

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def _parse(ts):
    """Parse a server ISO timestamp (naive UTC) to an aware datetime."""
    if not ts:
        return None
    dt = datetime.fromisoformat(ts)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _approx_now_plus(msg, seconds, tolerance=5):
    """expires_at is within `tolerance` seconds of now + `seconds`."""
    exp = _parse(msg.get("expires_at")) if msg else None
    if exp is None:
        return False
    now = datetime.now(timezone.utc)
    delta = (exp - now).total_seconds()
    return -tolerance <= delta <= seconds + tolerance


async def _recv_until(ws, pred, timeout=15):
    """Read WS frames until pred(event) is true (or timeout)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
        except (asyncio.TimeoutError, Exception):
            return None
        try:
            ev = _json.loads(raw)
        except Exception:
            continue
        if pred(ev):
            return ev
    return None


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30, trust_env=False) as c:
        # ---- setup: A (admin), B, C ----
        r = await c.post("/api/auth/register", json={
            "display_name": "Alice", "email": "alice@example.com", "password": "secret123"})
        a = r.json() if r.status_code == 201 else {}
        token_a, id_a = a.get("access_token", ""), a.get("id")
        h_a = {"Authorization": f"Bearer {token_a}"}
        r = await c.post("/api/auth/register", json={
            "display_name": "Bob", "email": "bob@example.com", "password": "secret123"})
        b = r.json() if r.status_code == 201 else {}
        token_b, id_b = b.get("access_token", ""), b.get("id")
        h_b = {"Authorization": f"Bearer {token_b}"}
        r = await c.post("/api/auth/register", json={
            "display_name": "Carol", "email": "carol@example.com", "password": "secret123"})
        cc = r.json() if r.status_code == 201 else {}
        token_c, id_c = cc.get("access_token", ""), cc.get("id")
        h_c = {"Authorization": f"Bearer {token_c}"}

        r = await c.post("/api/conversations", json={"user_id": id_b}, headers=h_a)
        conv_id = r.json().get("id") if r.status_code in (200, 201) else None
        check("A creates conv with B", conv_id is not None, str(r.status_code))

        # ---- timer defaults to off ----
        r = await c.get("/api/conversations", headers=h_a)
        conv = next((x for x in r.json() if x["id"] == conv_id), None)
        check("timer off by default", conv is not None and conv.get("disappearing_seconds") == 0,
              str(conv))

        # ---- message while OFF never expires ----
        r = await c.post(f"/api/conversations/{conv_id}/messages",
                         json={"kind": "text", "content": "stays forever"}, headers=h_a)
        m_off = r.json() if r.status_code == 201 else {}
        check("OFF message expires_at null + disappear_seconds null",
              r.status_code == 201 and m_off.get("expires_at") is None
              and m_off.get("disappear_seconds") is None and m_off.get("expired") is False,
              str(r.status_code) + " " + r.text[:150])

        # ---- timer validation ----
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": -1}, headers=h_a)
        check("negative seconds rejected", r.status_code == 422, str(r.status_code))
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": 86401}, headers=h_a)
        check("over-24h seconds rejected", r.status_code == 422, str(r.status_code))
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": 10}, headers=h_c)
        check("non-participant cannot set timer", r.status_code == 403, str(r.status_code))
        r = await c.patch("/api/conversations/999999/disappearing",
                          json={"seconds": 10}, headers=h_a)
        check("missing conversation 404", r.status_code == 404, str(r.status_code))

        # ---- set timer 10s (as B — either participant may set it) ----
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": 10}, headers=h_b)
        check("B sets timer 10s", r.status_code == 200 and r.json().get("disappearing_seconds") == 10,
              str(r.status_code) + " " + r.text[:150])
        # The OFF message stays non-expiring after the timer turns on.
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_a)
        off_msg = next((m for m in r.json() if m["id"] == m_off["id"]), None)
        check("old OFF message still never expires",
              off_msg is not None and off_msg.get("expires_at") is None
              and off_msg.get("disappear_seconds") is None, str(off_msg))

        # ---- send text + photo while timer ON: PENDING, not expiring yet ----
        r = await c.post(f"/api/conversations/{conv_id}/messages",
                         json={"kind": "text", "content": "this will vanish"}, headers=h_a)
        m_text = r.json() if r.status_code == 201 else {}
        check("ON text is pending: expires_at null, disappear_seconds 10",
              r.status_code == 201 and m_text.get("expires_at") is None
              and m_text.get("disappear_seconds") == 10 and m_text.get("expired") is False,
              str(r.status_code) + " " + r.text[:200])
        r = await c.post(f"/api/conversations/{conv_id}/upload",
                         files={"file": ("pic.png", PNG, "image/png")}, headers=h_a)
        m_pic = r.json() if r.status_code == 201 else {}
        check("ON photo is pending: expires_at null, disappear_seconds 10",
              r.status_code == 201 and m_pic.get("expires_at") is None
              and m_pic.get("disappear_seconds") == 10 and m_pic.get("expired") is False,
              str(r.status_code) + " " + r.text[:200])
        pic_id = m_pic.get("id")

        # ---- visible to both users before any read ----
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
        hist = r.json() if r.status_code == 200 else []
        t = next((m for m in hist if m["id"] == m_text["id"]), None)
        p = next((m for m in hist if m["id"] == pic_id), None)
        check("B sees text content before read",
              t is not None and t.get("content") == "this will vanish", str(t))
        check("B sees photo media_url before read",
              p is not None and p.get("media_url") == f"/api/media/{pic_id}", str(p))
        r = await c.get(f"/api/conversations/{conv_id}/media", headers=h_b)
        check("photo in album before read",
              any(m["id"] == pic_id for m in r.json()), str(r.status_code))
        # Merely FETCHING history must not start the timer.
        check("GET history does not start the timer",
              t is not None and t.get("expires_at") is None and t.get("disappear_seconds") == 10,
              str(t))

        # ---- the SENDER reading their own chat does NOT start the timer ----
        r = await c.post(f"/api/conversations/{conv_id}/read", headers=h_a)
        check("sender POST /read ok", r.status_code == 200, str(r.status_code))
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_a)
        t_a = next((m for m in r.json() if m["id"] == m_text["id"]), None)
        check("sender read does NOT start the timer",
              t_a is not None and t_a.get("expires_at") is None
              and t_a.get("disappear_seconds") == 10, str(t_a))

        # ---- unread message NEVER expires: wait past the 10s timer ----
        print("waiting 11s with nobody reading (past the 10s timer)…")
        time.sleep(11)
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
        hist = r.json() if r.status_code == 200 else []
        t = next((m for m in hist if m["id"] == m_text["id"]), None)
        p = next((m for m in hist if m["id"] == pic_id), None)
        check("unread text still fully visible past timer",
              t is not None and t.get("expired") is False
              and t.get("content") == "this will vanish"
              and t.get("expires_at") is None and t.get("disappear_seconds") == 10, str(t))
        check("unread photo still fully visible past timer",
              p is not None and p.get("expired") is False
              and p.get("media_url") == f"/api/media/{pic_id}"
              and p.get("expires_at") is None and p.get("disappear_seconds") == 10, str(p))
        # List preview still shows the unseen pending message (the photo
        # is the last message; media previews carry content None by
        # nature, so check it is present and NOT expired).
        r = await c.get("/api/conversations", headers=h_b)
        conv_b = next((x for x in r.json() if x["id"] == conv_id), None)
        lm = (conv_b or {}).get("last_message") or {}
        check("list preview still shows unseen pending message",
              lm.get("id") == pic_id and lm.get("expired") is False, str(lm))

        # ---- B reads (REST POST /read): the countdown STARTS now ----
        r = await c.post(f"/api/conversations/{conv_id}/read", headers=h_b)
        check("B POST /read ok", r.status_code == 200, str(r.status_code))
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
        hist = r.json() if r.status_code == 200 else []
        t = next((m for m in hist if m["id"] == m_text["id"]), None)
        p = next((m for m in hist if m["id"] == pic_id), None)
        check("after B read: text expires_at ~now+10s, disappear_seconds cleared",
              t is not None and _approx_now_plus(t, 10) and t.get("disappear_seconds") is None
              and t.get("expired") is False and t.get("content") == "this will vanish", str(t))
        check("after B read: photo expires_at ~now+10s too",
              p is not None and _approx_now_plus(p, 10) and p.get("disappear_seconds") is None
              and p.get("expired") is False, str(p))
        # A second read does not restart the timer.
        exp_before = t.get("expires_at") if t else None
        r = await c.post(f"/api/conversations/{conv_id}/read", headers=h_b)
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
        t2 = next((m for m in r.json() if m["id"] == m_text["id"]), None)
        check("second read does not restart the timer",
              t2 is not None and t2.get("expires_at") == exp_before, str(t2))

        # ---- wait for expiry (10s from B's read + 1s margin) ----
        print("waiting 11s for expiry after read…")
        time.sleep(11)

        # ---- gone from BOTH users' history (content stripped) ----
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
        hist = r.json() if r.status_code == 200 else []
        t = next((m for m in hist if m["id"] == m_text["id"]), None)
        p = next((m for m in hist if m["id"] == pic_id), None)
        check("B history: text expired, content stripped",
              t is not None and t.get("expired") is True and t.get("content") is None, str(t))
        check("B history: photo expired, media stripped",
              p is not None and p.get("expired") is True and p.get("media_url") is None, str(p))
        r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_a)
        t_a = next((m for m in r.json() if m["id"] == m_text["id"]), None)
        check("A history: text expired too (sender side)",
              t_a is not None and t_a.get("expired") is True and t_a.get("content") is None, str(t_a))

        # ---- chat list preview does not leak the expired content ----
        r = await c.get("/api/conversations", headers=h_b)
        conv = next((x for x in r.json() if x["id"] == conv_id), None)
        lm = (conv or {}).get("last_message") or {}
        check("list preview: last message expired, content null",
              lm.get("expired") is True and lm.get("content") is None, str(lm))
        check("list preview: OFF message still intact in history",
              any(m.get("content") == "stays forever" for m in hist),
              "OFF message count in history: " + str(sum(1 for m in hist if m.get("content") == "stays forever")))

        # ---- expired media gone from the album + direct download blocked ----
        r = await c.get(f"/api/conversations/{conv_id}/media", headers=h_b)
        check("photo gone from album after expiry",
              not any(m["id"] == pic_id for m in r.json()), str(r.json()))
        r = await c.get(f"/api/media/{pic_id}", params={"token": token_b})
        check("B direct download of expired photo 404", r.status_code == 404, str(r.status_code))

        # ---- admin still sees everything ----
        r = await c.get(f"/api/admin/conversations/{conv_id}/messages", headers=h_a)
        adm = r.json() if r.status_code == 200 else []
        t_adm = next((m for m in adm if m["id"] == m_text["id"]), None)
        p_adm = next((m for m in adm if m["id"] == pic_id), None)
        check("admin sees expired text WITH content + expired flag",
              t_adm is not None and t_adm.get("content") == "this will vanish" and t_adm.get("expired") is True,
              str(t_adm))
        check("admin sees expired photo WITH media_url + expired flag",
              p_adm is not None and p_adm.get("media_url") == f"/api/media/{pic_id}" and p_adm.get("expired") is True,
              str(p_adm))
        r = await c.get("/api/admin/media", headers=h_a)
        lib = r.json() if r.status_code == 200 else []
        p_lib = next((m for m in lib if m["id"] == pic_id), None)
        check("admin Media Library still lists expired photo",
              p_lib is not None and p_lib.get("expired") is True, str(p_lib))
        r = await c.get(f"/api/media/{pic_id}", params={"token": token_a})
        check("admin direct download still works", r.status_code == 200 and r.content == PNG,
              f"status={r.status_code} len={len(r.content)}")

        # ---- timer OFF again: new messages never expire ----
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": 0}, headers=h_a)
        check("timer set back to 0 (off)", r.status_code == 200 and r.json().get("disappearing_seconds") == 0,
              str(r.status_code))
        r = await c.post(f"/api/conversations/{conv_id}/messages",
                         json={"kind": "text", "content": "back to normal"}, headers=h_a)
        check("message after OFF has no expiry",
              r.status_code == 201 and r.json().get("expires_at") is None
              and r.json().get("disappear_seconds") is None, str(r.status_code))

        # ---- WS: sent message is pending; WS "read" starts the timer + broadcasts ----
        r = await c.patch(f"/api/conversations/{conv_id}/disappearing",
                          json={"seconds": 60}, headers=h_a)
        check("timer 60s for WS check", r.status_code == 200, str(r.status_code))
        import websockets
        uri_a = BASE.replace("http://", "ws://") + f"/api/ws?token={token_a}"
        uri_b = BASE.replace("http://", "ws://") + f"/api/ws?token={token_b}"
        async with websockets.connect(uri_a, max_size=10 * 1024 * 1024) as ws_a, \
                websockets.connect(uri_b, max_size=10 * 1024 * 1024) as ws_b:
            await ws_a.send('{"type": "message", "conversation_id": %d, "content": "ws vanishing"}' % conv_id)
            got = await _recv_until(
                ws_a, lambda ev: ev.get("type") == "message" and ev.get("message", {}).get("content") == "ws vanishing")
            ws_msg = got["message"] if got else None
            check("WS message is pending when timer on (disappear_seconds 60, expires_at null)",
                  ws_msg is not None and ws_msg.get("expires_at") is None
                  and ws_msg.get("disappear_seconds") == 60 and ws_msg.get("expired") is False,
                  str(ws_msg))
            # B reads over WS — both sides must get message_expiring.
            await ws_b.send('{"type": "read", "conversation_id": %d}' % conv_id)
            ev_b = await _recv_until(
                ws_b, lambda ev: ev.get("type") == "message_expiring"
                and ev.get("message_id") == (ws_msg or {}).get("id"))
            ev_a = await _recv_until(
                ws_a, lambda ev: ev.get("type") == "message_expiring"
                and ev.get("message_id") == (ws_msg or {}).get("id"))
            check("WS read: recipient gets message_expiring with expires_at ~now+60s",
                  ev_b is not None and _approx_now_plus(ev_b.get("message") or {}, 60)
                  and ev_b.get("message", {}).get("disappear_seconds") is None
                  and ev_b.get("conversation_id") == conv_id, str(ev_b))
            check("WS read: sender also gets message_expiring",
                  ev_a is not None and ev_a.get("message", {}).get("expires_at") is not None
                  and ev_a.get("message", {}).get("disappear_seconds") is None, str(ev_a))
            # REST history agrees the timer started.
            r = await c.get(f"/api/conversations/{conv_id}/messages", headers=h_b)
            ws_hist = next((m for m in r.json() if m["id"] == (ws_msg or {}).get("id")), None)
            check("WS-read message shows expires_at in REST history",
                  ws_hist is not None and _approx_now_plus(ws_hist, 60)
                  and ws_hist.get("disappear_seconds") is None, str(ws_hist))

        # ---- GROUP: first other participant's read starts the timer ----
        r = await c.post("/api/conversations/groups",
                         json={"name": "Trio", "user_ids": [id_b, id_c]}, headers=h_a)
        grp_id = r.json().get("id") if r.status_code == 201 else None
        check("group created for first-reader test", grp_id is not None, str(r.status_code))
        r = await c.patch(f"/api/conversations/{grp_id}/disappearing",
                          json={"seconds": 5}, headers=h_a)
        check("group timer 5s", r.status_code == 200 and r.json().get("disappearing_seconds") == 5,
              str(r.status_code))
        r = await c.post(f"/api/conversations/{grp_id}/messages",
                         json={"kind": "text", "content": "group secret"}, headers=h_a)
        g_msg = r.json() if r.status_code == 201 else {}
        check("group message pending (expires_at null, disappear_seconds 5)",
              r.status_code == 201 and g_msg.get("expires_at") is None
              and g_msg.get("disappear_seconds") == 5, str(r.status_code))
        print("waiting 6s with nobody reading the group message (past the 5s timer)…")
        time.sleep(6)
        r = await c.get(f"/api/conversations/{grp_id}/messages", headers=h_b)
        g = next((m for m in r.json() if m["id"] == g_msg["id"]), None)
        check("group message still visible past timer while unread",
              g is not None and g.get("expired") is False
              and g.get("content") == "group secret" and g.get("expires_at") is None, str(g))
        # First reader (C) starts the timer.
        r = await c.post(f"/api/conversations/{grp_id}/read", headers=h_c)
        check("C (first reader) POST /read ok", r.status_code == 200, str(r.status_code))
        r = await c.get(f"/api/conversations/{grp_id}/messages", headers=h_b)
        g = next((m for m in r.json() if m["id"] == g_msg["id"]), None)
        check("first reader starts group timer (~now+5s)",
              g is not None and _approx_now_plus(g, 5) and g.get("disappear_seconds") is None
              and g.get("expired") is False, str(g))
        exp_grp = g.get("expires_at") if g else None
        # Second reader (B) does not restart it.
        r = await c.post(f"/api/conversations/{grp_id}/read", headers=h_b)
        r = await c.get(f"/api/conversations/{grp_id}/messages", headers=h_b)
        g2 = next((m for m in r.json() if m["id"] == g_msg["id"]), None)
        check("second group reader does not restart the timer",
              g2 is not None and g2.get("expires_at") == exp_grp, str(g2))
        print("waiting 6s for group message expiry after first read…")
        time.sleep(6)
        r = await c.get(f"/api/conversations/{grp_id}/messages", headers=h_a)
        g3 = next((m for m in r.json() if m["id"] == g_msg["id"]), None)
        check("group message expired for all after first-read window",
              g3 is not None and g3.get("expired") is True and g3.get("content") is None, str(g3))

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)


asyncio.run(main())
