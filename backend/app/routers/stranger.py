"""Vibe Stranger Chat — twostrangers.bd-style random anonymous chat.

Own-platform feature for vibe.rifatai.shop: visitors (guest or logged
in) enter a matching queue, get paired with a random stranger, chat
in real time, and can press Next for a new stranger. Messages are
stored for admin moderation; reports disconnect the pair and are
saved for review.

Optional AI partner: when STRANGER_AI_URL is set (OpenAI-compatible
chat completions endpoint, e.g. RIFAT AI STUDIO /v1/chat/completions),
a user waiting longer than STRANGER_AI_AFTER_SEC seconds is paired
with a clearly-labelled AI partner instead of waiting forever.
"""

import asyncio
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import models
from ..database import SessionLocal
from ..security import get_current_user_ws

router = APIRouter()

AI_URL = os.environ.get("STRANGER_AI_URL", "").strip()
AI_KEY = os.environ.get("STRANGER_AI_KEY", "").strip()
AI_MODEL = os.environ.get("STRANGER_AI_MODEL", "qwen3.5-9b").strip()
AI_AFTER_SEC = int(os.environ.get("STRANGER_AI_AFTER_SEC", "25"))

GENDERS = {"male", "female", "any"}
PHONE_RE = re.compile(r"(\+?880|0)?1[3-9]\d{8}")
LINK_RE = re.compile(r"(https?://|www\.|\.com|\.bd|\.shop|t\.me|wa\.me)", re.I)


def _now():
    return datetime.now(timezone.utc)


class StrangerClient:
    def __init__(self, ws: WebSocket, client_id: str, user_id, gender: str, looking_for: str):
        self.ws = ws
        self.id = client_id
        self.user_id = user_id  # None for guests
        self.gender = gender if gender in GENDERS else "any"
        self.looking_for = looking_for if looking_for in GENDERS else "any"
        self.partner = None  # StrangerClient or "ai"
        self.session_id = None
        self.joined_at = time.time()
        self.last_msg_at = 0.0
        self.msg_count_window = []
        self.ai_history = []
        self.closed = False

    async def send(self, payload: dict):
        if self.closed:
            return
        try:
            await self.ws.send_json(payload)
        except Exception:
            self.closed = True


class StrangerHub:
    def __init__(self):
        self.clients: dict[str, StrangerClient] = {}
        self.waiting: list[StrangerClient] = []
        self.lock = asyncio.Lock()

    def online_count(self):
        return len([c for c in self.clients.values() if not c.closed])

    async def broadcast_online(self):
        payload = {"type": "online", "count": self.online_count()}
        for c in list(self.clients.values()):
            await c.send(payload)

    def _compatible(self, a: StrangerClient, b: StrangerClient) -> bool:
        if a is b or a.closed or b.closed:
            return False
        a_ok = a.looking_for == "any" or a.looking_for == b.gender
        b_ok = b.looking_for == "any" or b.looking_for == a.gender
        return a_ok and b_ok

    async def enqueue(self, client: StrangerClient):
        async with self.lock:
            partner = None
            for w in list(self.waiting):
                if w.closed:
                    self.waiting.remove(w)
                    continue
                if self._compatible(client, w):
                    partner = w
                    break
            if partner is not None:
                self.waiting.remove(partner)
                await self._pair(client, partner)
                return
            if client not in self.waiting:
                self.waiting.append(client)
            client.joined_at = time.time()
        await client.send({"type": "waiting", "online": self.online_count()})

    async def _pair(self, a: StrangerClient, b: StrangerClient):
        a.partner, b.partner = b, a
        db = SessionLocal()
        try:
            sess = models.StrangerSession(
                a_client=a.id, b_client=b.id,
                a_user_id=a.user_id, b_user_id=b.user_id,
            )
            db.add(sess)
            db.commit()
            db.refresh(sess)
            a.session_id = b.session_id = sess.id
        finally:
            db.close()
        await a.send({"type": "matched", "partnerGender": b.gender, "ai": False})
        await b.send({"type": "matched", "partnerGender": a.gender, "ai": False})

    async def pair_with_ai(self, client: StrangerClient):
        client.partner = "ai"
        client.ai_history = []
        db = SessionLocal()
        try:
            sess = models.StrangerSession(
                a_client=client.id, b_client="ai",
                a_user_id=client.user_id, b_user_id=None, ai_partner=True,
            )
            db.add(sess)
            db.commit()
            db.refresh(sess)
            client.session_id = sess.id
        finally:
            db.close()
        await client.send({"type": "matched", "partnerGender": "ai", "ai": True})
        await client.send({"type": "msg", "text": "হ্যালো! আমি Vibe AI — এখন কোনো মানুষ ফ্রি নেই, তাই আমার সাথে আড্ডা দিতে পারো। মানুষ এলে Next চাপলেই পেয়ে যাবে।", "ai": True})

    async def unpair(self, client: StrangerClient, notify: bool = True):
        partner = client.partner
        client.partner = None
        if isinstance(partner, StrangerClient):
            partner.partner = None
            if notify:
                await partner.send({"type": "partner_left"})
        if client.session_id:
            db = SessionLocal()
            try:
                sess = db.get(models.StrangerSession, client.session_id)
                if sess and sess.ended_at is None:
                    sess.ended_at = _now()
                    db.commit()
            finally:
                db.close()
            client.session_id = None
            if isinstance(partner, StrangerClient):
                partner.session_id = None

    async def remove(self, client: StrangerClient):
        async with self.lock:
            if client in self.waiting:
                self.waiting.remove(client)
        await self.unpair(client)
        self.clients.pop(client.id, None)
        client.closed = True


hub = StrangerHub()


def _save_message(session_id, sender_client, sender_user_id, text, is_ai=False):
    if not session_id:
        return
    db = SessionLocal()
    try:
        db.add(models.StrangerMessage(
            session_id=session_id, sender_client=sender_client,
            sender_user_id=sender_user_id, text=text[:2000], is_ai=is_ai,
        ))
        db.commit()
    finally:
        db.close()


def _rate_ok(client: StrangerClient) -> bool:
    now = time.time()
    client.msg_count_window = [t for t in client.msg_count_window if now - t < 10]
    if len(client.msg_count_window) >= 12:
        return False
    client.msg_count_window.append(now)
    return True


async def _ai_reply(client: StrangerClient, text: str):
    client.ai_history.append({"role": "user", "content": text})
    messages = [{
        "role": "system",
        "content": (
            "তুমি Vibe AI, vibe.rifatai.shop-এর stranger chat-এর AI partner। "
            "তুমি স্পষ্টভাবে AI — কেউ জিজ্ঞেস করলে বলবে তুমি AI, মানুষ না। "
            "বাংলায় (বা stranger যে ভাষায় লিখবে সেই ভাষায়) ছোট, স্বাভাবিক, বন্ধুসুলভ reply দাও। "
            "ব্যক্তিগত তথ্য (নাম, ঠিকানা, ফোন, লিংক) দেবে না, চাইবেও না। "
            "শুধু reply-টাই লিখবে।"
        ),
    }] + client.ai_history[-10:]
    headers = {"Content-Type": "application/json"}
    if AI_KEY:
        headers["Authorization"] = f"Bearer {AI_KEY}"
    reply = ""
    try:
        async with httpx.AsyncClient(timeout=60) as http:
            r = await http.post(AI_URL, headers=headers, json={
                "model": AI_MODEL, "messages": messages, "max_tokens": 200,
            })
            if r.status_code == 200:
                data = r.json()
                reply = (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
    except Exception:
        reply = ""
    if not reply:
        reply = "দুঃখিত, একটু সমস্যা হচ্ছে। আবার লিখবে?"
    client.ai_history.append({"role": "assistant", "content": reply})
    _save_message(client.session_id, "ai", None, reply, is_ai=True)
    await client.send({"type": "msg", "text": reply, "ai": True})


WIDEN_AFTER_SEC = 20


async def _ai_watchdog():
    while True:
        await asyncio.sleep(5)
        now = time.time()
        # Gender widen: anyone waiting 20s+ matches the next waiter
        # regardless of gender filters, so nobody waits forever.
        async with hub.lock:
            waiting = [c for c in hub.waiting if not c.closed and c.partner is None]
            stale = [c for c in waiting if now - c.joined_at >= WIDEN_AFTER_SEC]
            if len(waiting) >= 2 and stale:
                a, b = waiting[0], waiting[1]
                hub.waiting.remove(a)
                hub.waiting.remove(b)
                await hub._pair(a, b)
                continue
        if not AI_URL:
            continue
        for c in list(hub.waiting):
            if c.closed or c.partner is not None:
                continue
            if now - c.joined_at >= AI_AFTER_SEC:
                async with hub.lock:
                    if c in hub.waiting:
                        hub.waiting.remove(c)
                await hub.pair_with_ai(c)


@router.on_event("startup")
async def _start_watchdog():
    asyncio.create_task(_ai_watchdog())


@router.websocket("/ws/stranger")
async def stranger_ws(ws: WebSocket):
    await ws.accept()
    user_id = None
    token = ws.query_params.get("token", "")
    if token:
        try:
            user_id = get_current_user_ws(token)
        except Exception:
            user_id = None
    client_id = uuid.uuid4().hex[:16]
    client = StrangerClient(ws, client_id, user_id, "any", "any")
    hub.clients[client_id] = client
    await client.send({"type": "hello", "online": hub.online_count(), "aiAvailable": bool(AI_URL)})
    await hub.broadcast_online()
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            mtype = data.get("type")
            if mtype == "start":
                client.gender = data.get("gender") if data.get("gender") in GENDERS else "any"
                client.looking_for = data.get("lookingFor") if data.get("lookingFor") in GENDERS else "any"
                await hub.unpair(client, notify=False)
                await hub.enqueue(client)
            elif mtype == "next":
                await hub.unpair(client)
                await hub.enqueue(client)
            elif mtype == "stop":
                await hub.unpair(client)
                await client.send({"type": "stopped"})
            elif mtype == "typing":
                if isinstance(client.partner, StrangerClient):
                    await client.partner.send({"type": "typing"})
            elif mtype == "msg":
                text = str(data.get("text") or "").strip()
                if not text or client.partner is None:
                    continue
                if not _rate_ok(client):
                    await client.send({"type": "warn", "text": "একটু ধীরে লিখুন।"})
                    continue
                text = text[:2000]
                if PHONE_RE.search(text) or LINK_RE.search(text):
                    await client.send({"type": "warn", "text": "নিরাপত্তার জন্য ফোন নম্বর/লিংক পাঠানো যাবে না।"})
                    continue
                _save_message(client.session_id, client.id, client.user_id, text)
                if client.partner == "ai":
                    await _ai_reply(client, text)
                elif isinstance(client.partner, StrangerClient):
                    await client.partner.send({"type": "msg", "text": text})
                    await client.send({"type": "sent"})
            elif mtype == "seen":
                if isinstance(client.partner, StrangerClient):
                    await client.partner.send({"type": "seen"})
            elif mtype == "report":
                partner = client.partner
                db = SessionLocal()
                try:
                    db.add(models.StrangerReport(
                        session_id=client.session_id,
                        reporter_client=client.id,
                        reported_client=partner.id if isinstance(partner, StrangerClient) else "ai",
                        reason=str(data.get("reason") or "")[:300],
                    ))
                    db.commit()
                finally:
                    db.close()
                await hub.unpair(client)
                await client.send({"type": "reported"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.remove(client)
        await hub.broadcast_online()
