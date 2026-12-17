"""Shared DB helpers used by both the REST routers and the WebSocket code.

Kept in one place so ws.py and routers/conversations.py never import each
other (which would be a circular import).
"""

import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from . import models


def _now_naive() -> datetime:
    """Current UTC time as a naive datetime (SQLite stores naive)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt):
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def is_expired(msg) -> bool:
    """True when a disappearing message's time has run out."""
    if getattr(msg, "expires_at", None) is None:
        return False
    return _naive(msg.expires_at) <= _now_naive()


def expires_at_for(conv, created_at) -> datetime | None:
    """Legacy send-time expiry (created_at + timer).

    Kept for backwards compatibility only — no send path uses it any
    more. Disappearing messages are now SEEN-based: a message sent
    while the timer is on is stored with expires_at=None and
    disappear_seconds=timer, and mark_as_read() starts the countdown
    (expires_at = read time + timer) when the recipient first reads it.
    """
    seconds = getattr(conv, "disappearing_seconds", 0) or 0
    if seconds <= 0:
        return None
    base = _naive(created_at) if created_at is not None else _now_naive()
    return base + timedelta(seconds=seconds)


def disappear_seconds_for(conv) -> int | None:
    """Pending disappearing timer for a message sent now in this conversation.

    Timer on (>0) -> the timer in seconds (countdown starts on first
    read). Timer off (0) -> None (never disappears).
    """
    seconds = getattr(conv, "disappearing_seconds", 0) or 0
    return seconds if seconds > 0 else None

USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")


def sanitize_username_base(text: str) -> str:
    """Turn free text (e.g. an email local-part) into a username base.

    Lowercase, keep only [a-z0-9_], fall back to 'user' when empty, and
    cap at 20 chars. The result may still be shorter than 3 chars or
    taken — generate_unique_username() fixes both.
    """
    base = re.sub(r"[^a-z0-9_]", "", (text or "").lower())
    if not base:
        base = "user"
    return base[:20]


def generate_unique_username(db: Session, base: str) -> str:
    """Return a free username derived from base: base, base1, base2, ...

    Pads short bases to 3 chars (base + 'user') and truncates the base so
    the numeric suffix still fits in 20 chars.
    """
    base = sanitize_username_base(base)
    if len(base) < 3:
        base = (base + "user")[:20]
    candidate = base
    suffix = 0
    while (
        db.query(models.User).filter(models.User.username == candidate).first()
        is not None
    ):
        suffix += 1
        suffix_str = str(suffix)
        candidate = base[: 20 - len(suffix_str)] + suffix_str
    return candidate


def avatar_url_for(user) -> str | None:
    """Public avatar URL for a user, or None when no picture is set.

    Served by GET /api/users/{id}/avatar (authenticated, Bearer or
    ?token=, so <img> tags can use it).
    """
    if user is None or not getattr(user, "avatar_path", None):
        return None
    return f"/api/users/{user.id}/avatar"


def user_public_dict(user) -> dict:
    """The user shape shown to other users (search, get user, other_user)."""
    if user is None:
        return None
    return {
        "id": user.id,
        "display_name": user.display_name,
        "username": user.username,
        "email": user.email,
        "avatar_url": avatar_url_for(user),
    }


def user_full_dict(user) -> dict:
    """The user shape for the owner (me / login / register)."""
    d = user_public_dict(user)
    d["role"] = user.role
    d["created_at"] = user.created_at.isoformat() if user.created_at else None
    return d


def is_participant(db: Session, conversation_id: int, user_id: int) -> bool:
    return (
        db.query(models.Participant)
        .filter(
            models.Participant.conversation_id == conversation_id,
            models.Participant.user_id == user_id,
        )
        .first()
        is not None
    )


def get_participant_ids(db: Session, conversation_id: int) -> list[int]:
    rows = (
        db.query(models.Participant)
        .filter(models.Participant.conversation_id == conversation_id)
        .all()
    )
    return [r.user_id for r in rows]


def get_other_user(db: Session, conversation_id: int, user_id: int):
    """The other participant of a 1:1 conversation (None if not found)."""
    row = (
        db.query(models.Participant)
        .filter(
            models.Participant.conversation_id == conversation_id,
            models.Participant.user_id != user_id,
        )
        .first()
    )
    if row is None:
        return None
    return db.query(models.User).filter(models.User.id == row.user_id).first()


def deleted_for_ids(msg) -> list[int]:
    """User ids that deleted this message for themselves only.

    Stored as a JSON array in msg.deleted_for ("[]"). Tolerant of a
    missing column on very old rows and of malformed values.
    """
    raw = getattr(msg, "deleted_for", None)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    out = []
    for v in parsed:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


def is_deleted_for(msg, user_id: int) -> bool:
    return user_id in deleted_for_ids(msg)


def is_deleted_for_everyone(msg) -> bool:
    return bool(getattr(msg, "deleted_for_everyone", 0) or 0)


def message_to_dict(db: Session, msg: models.Message, for_admin: bool = False, viewer_id: int | None = None) -> dict:
    read_rows = (
        db.query(models.MessageRead)
        .filter(models.MessageRead.message_id == msg.id)
        .all()
    )
    seen_by = [msg.sender_id] + [r.user_id for r in read_rows]
    # Deduplicate, keep sender first.
    seen_by = list(dict.fromkeys(seen_by))
    expired = is_expired(msg)
    deleted_everyone = is_deleted_for_everyone(msg)
    deleted_for = deleted_for_ids(msg)
    # Participants never receive an expired message's content or media —
    # it is stripped here (and the media download is blocked too). The
    # admin sees the full message with expired: true.
    content = msg.content
    media_url = msg.media_url
    media_name = msg.media_name
    media_size = msg.media_size
    if expired and not for_admin:
        content = None
        media_url = None
        media_name = None
        media_size = None
    # A message deleted for everyone shows as a placeholder to
    # participants (content/media stripped, kind kept) — same stripping
    # pattern as expired messages. A message can be both expired and
    # deleted; both flags stay true. The admin always sees the full
    # original content/media.
    if deleted_everyone and not for_admin:
        content = None
        media_url = None
        media_name = None
        media_size = None
    result = {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "sender_id": msg.sender_id,
        "kind": msg.kind,
        "content": content,
        "media_url": media_url,
        "media_name": media_name,
        "media_size": media_size,
        "expires_at": msg.expires_at.isoformat() if msg.expires_at else None,
        # Pending seen-based timer: seconds until disappearance once the
        # recipient reads it. None when the timer was off, the countdown
        # already started (expires_at set), or the message is not a
        # disappearing one. Admin views get this field too.
        "disappear_seconds": getattr(msg, "disappear_seconds", None),
        "expired": expired,
        "deleted": deleted_everyone,
        "deleted_for_everyone": deleted_everyone,
        # ISO strings (not datetime objects) so the dict is JSON-safe for
        # WebSocket send_json as well as plain JSONResponse.
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
        "seen_by": seen_by,
    }
    if for_admin:
        # Admin retention: full original content/media above, plus the
        # delete state so the UI can label the message "deleted".
        # Delete-for-me does NOT hide anything from the admin.
        result["deleted_for"] = deleted_for
        # Who deleted it for everyone (sender or a moderating admin);
        # None when it was never deleted for everyone.
        result["deleted_by"] = getattr(msg, "deleted_by", None)
    return result


def last_message_for(db: Session, conversation_id: int):
    return (
        db.query(models.Message)
        .filter(models.Message.conversation_id == conversation_id)
        .order_by(models.Message.id.desc())
        .first()
    )


def last_visible_message_for(db: Session, conversation_id: int, user_id: int):
    """Latest message visible to this user: messages they deleted for
    themselves are skipped. A message deleted for everyone still
    counts — it shows as the deleted placeholder in the preview."""
    msgs = (
        db.query(models.Message)
        .filter(models.Message.conversation_id == conversation_id)
        .order_by(models.Message.id.desc())
        .all()
    )
    for m in msgs:
        if is_deleted_for(m, user_id):
            continue
        return m
    return None


def unread_count(db: Session, conversation_id: int, user_id: int) -> int:
    read_ids = {
        r.message_id
        for r in db.query(models.MessageRead)
        .filter(models.MessageRead.user_id == user_id)
        .all()
    }
    msgs = (
        db.query(models.Message)
        .filter(
            models.Message.conversation_id == conversation_id,
            models.Message.sender_id != user_id,
        )
        .all()
    )
    # Expired messages are gone from the chat, so they are not unread.
    # Deleted messages are not unread either: deleted-for-everyone is
    # gone for all, deleted-for-me is gone for this viewer.
    return sum(
        1
        for m in msgs
        if m.id not in read_ids
        and not is_expired(m)
        and not is_deleted_for_everyone(m)
        and not is_deleted_for(m, user_id)
    )


def conversation_to_dict(db: Session, conv: models.Conversation, user_id: int) -> dict:
    is_group = bool(getattr(conv, "is_group", 0) or 0)
    # Groups: other_user is always None; participants lists every member.
    # 1:1: keep the existing shape (other_user set) and also include
    # participants = both users.
    other = None if is_group else get_other_user(db, conv.id, user_id)
    participant_rows = (
        db.query(models.Participant)
        .filter(models.Participant.conversation_id == conv.id)
        .order_by(models.Participant.user_id)
        .all()
    )
    participants = []
    for row in participant_rows:
        u = db.query(models.User).filter(models.User.id == row.user_id).first()
        if u is not None:
            participants.append(user_public_dict(u))
    last = last_visible_message_for(db, conv.id, user_id)
    last_message = None
    last_message_at = None
    if last is not None:
        expired = is_expired(last)
        deleted_everyone = is_deleted_for_everyone(last)
        last_message = {
            "id": last.id,
            "sender_id": last.sender_id,
            "kind": last.kind,
            # Never leak an expired or deleted-for-everyone message's
            # content in the list preview.
            "content": None if (expired or deleted_everyone) else last.content,
            "created_at": last.created_at.isoformat() if last.created_at else None,
            "expires_at": last.expires_at.isoformat() if last.expires_at else None,
            "expired": expired,
            "deleted": deleted_everyone,
            "deleted_for_everyone": deleted_everyone,
        }
        last_message_at = last.created_at.isoformat() if last.created_at else None
    return {
        "id": conv.id,
        "other_user": user_public_dict(other) if other else None,
        "is_group": is_group,
        "name": getattr(conv, "name", None) if is_group else None,
        "participants": participants,
        "disappearing_seconds": getattr(conv, "disappearing_seconds", 0) or 0,
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "last_message": last_message,
        "last_message_at": last_message_at,
        "unread_count": unread_count(db, conv.id, user_id),
    }


def mark_as_read(db: Session, conversation_id: int, user_id: int) -> list[dict]:
    """Insert message_reads rows for all messages from the OTHER user
    in this conversation that the caller has not read yet.

    SEEN-based disappearing: for each message the caller reads for the
    FIRST time, if it is a pending disappearing message (kind != "call",
    disappear_seconds set, expires_at not yet set, not deleted for
    everyone), the countdown starts NOW: expires_at = now + timer and
    disappear_seconds is cleared. The sender's own read can never
    start a timer — this only ever inserts rows for messages from the
    OTHER user, and a message's timer is started by its recipient.

    GROUP chats: the timer starts when the FIRST other participant
    reads the message (a later reader finds expires_at already set
    and does nothing). That is the deliberate rule: one read = seen.

    Returns the dicts (via message_to_dict) of the messages whose
    timer just started, so callers can broadcast them live.
    """
    msgs = (
        db.query(models.Message)
        .filter(
            models.Message.conversation_id == conversation_id,
            models.Message.sender_id != user_id,
        )
        .all()
    )
    existing = {
        r.message_id
        for r in db.query(models.MessageRead)
        .filter(models.MessageRead.user_id == user_id)
        .all()
    }
    now = _now_naive()
    started: list[models.Message] = []
    for m in msgs:
        if m.id in existing:
            continue
        db.add(models.MessageRead(message_id=m.id, user_id=user_id))
        # First read by a non-sender: start the disappearing countdown.
        if (
            getattr(m, "kind", None) != "call"
            and getattr(m, "disappear_seconds", None) is not None
            and getattr(m, "expires_at", None) is None
            and not is_deleted_for_everyone(m)
        ):
            m.expires_at = now + timedelta(seconds=int(m.disappear_seconds))
            m.disappear_seconds = None
            started.append(m)
    db.commit()
    return [message_to_dict(db, m) for m in started]
