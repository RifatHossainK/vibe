# Vibe Phase 1 + Admin dashboard — test report

## PostgreSQL migration (2026-11-18) — Render free PostgreSQL (90-day free tier)

Problem: on Render FREE the SQLite file (`DATA_DIR/vibe.db`) was wiped on
every redeploy/restart, so user accounts disappeared. Fix: the backend now
reads `DATABASE_URL` from the environment. When it is set (Render injects
it from the free `vibe-db` database added to `render.yaml`, via
`fromDatabase: {name: vibe-db, property: connectionString}`), it uses
PostgreSQL; when it is unset (local dev) it keeps the exact old SQLite
behaviour (same file, same `check_same_thread` connect arg). Changes:
`backend/app/database.py` (DATABASE_URL read + `postgres://` →
`postgresql+psycopg2://` normalization — SQLAlchemy 2.x rejects
`postgres://`, and its bare `postgresql://` dialect needs the psycopg
(v3) driver, which is not installed; the installed driver is
psycopg2-binary, so the dialect names psycopg2 explicitly;
PostgreSQL engine without `check_same_thread`, `pool_pre_ping=True`;
`ensure_schema()` picks TIMESTAMP instead of DATETIME for the
`expires_at` column on PostgreSQL, DATETIME on SQLite; stale PRAGMA
docstring fixed), `backend/requirements.txt` (`psycopg2-binary==2.9.10`),
`render.yaml` (free `vibe-db`, `databaseName`/`user` `vibe`, DATABASE_URL
linked to the web service), README.md + this file (docs). No feature
behaviour, API shape, or auth logic changed; the call-audio fix and the
login-by-username feature are untouched and included in this ZIP.
Verification: all backend suites re-run on SQLite (local fallback) —
test_e2e.py 42/42, test_admin.py 63/63, test_profile.py 38/38,
test_disappearing.py 50/50, test_calls.py 73/73, test_delete.py 103/103,
test_login_username.py 16/16 (385/385 total) — AND the same seven suites
re-run against a REAL local PostgreSQL 16 (installed in this VM,
one fresh database per suite, `DATABASE_URL` with the `postgres://`
scheme Render injects): **same 385/385, all PASS**. Direct proof the
data really landed in PostgreSQL: `\d messages` shows `expires_at
timestamp without time zone`, with 3 users / 4 messages / conversations
present in the `vibe_e2e` database after the run. Migration-path check
on real PostgreSQL: on a scratch database with `expires_at` and
`username` dropped, `ensure_schema()` re-added them (`expires_at` as
`timestamp without time zone`, unique index `ix_users_username`
recreated) and a second run was a no-op (idempotent). A mocked-engine
unit check also confirmed the dialect branch: TIMESTAMP on PostgreSQL,
DATETIME on SQLite, every other ALTER identical. `psycopg2-binary`
2.9.10 installed in the backend venv (`import psycopg2` → 2.9.10);
caught during testing that SQLAlchemy 2.1.9's bare `postgresql://`
dialect needs the psycopg (v3) driver, which is why the code
normalizes to `postgresql+psycopg2://`.
**Honest limits:** Render's free PostgreSQL **expires after 90 days** —
after that it must be upgraded to paid or replaced with a new free
database (accounts would need re-registering on a new one). Uploaded
files still live on the web service's disk and are still lost on
redeploy — moving them to persistent/object storage is a separate job,
out of scope here.

## Login with email OR username (2026-11-18) — 16/16 new checks PASS + all backend suites PASS

User request: log in with either email or username. `POST /api/auth/login`
now takes one `identifier`: "@" means email (matched case-insensitively),
anything else means username (stored lowercase, matched case-insensitively).
Wrong identifier or wrong password still returns the same 401
"Incorrect email or password". The login page field is now
"Email or username" (plain text input — the old `type="email"` would have
rejected usernames in the browser). Register, tokens, and everything else
are unchanged. **This ZIP also contains the call-audio fix below** (the
dedicated `<audio>` element, the video remount fix, and the stuck
incoming-call popup fix were already in the workspace when packaged).

Coordinator independent re-run (fresh DBs, one server per suite):
**test_e2e.py 42/42, test_admin.py 63/63, test_profile.py 38/38,
test_disappearing.py 50/50, test_calls.py 73/73, test_delete.py 103/103,
test_login_username.py 16/16 — 385 checks total, all PASS.**
`npx tsc --noEmit` exit 0; `npm run build` exit 0.
Honest limits: no live browser test was possible in this VM — his real
login test (email and username, on the site where the account was made)
is still the proof. Note: localhost and vibe.rifatai.shop have separate
databases — an account made on one cannot log in on the other — and the
Render FREE database is wiped on every redeploy, so accounts made on the
live site before a redeploy are gone and must be re-registered.
(Before the PostgreSQL migration below, the live database itself was
also wiped on redeploy; after it, accounts survive redeploys.)

## Call audio fix (2026-11-18) — 26/26 node logic checks PASS + all backend suites PASS

Bug (live-tested by the user): in calls nothing could be heard and video
did not work either. Two root causes, both in the frontend:
1. `components/CallView.tsx` attached the remote stream only to a `<video>`
   element that renders only for video calls *with* a live video track —
   audio calls had no element at all, so the audio had nowhere to play.
   Fix: a dedicated `<audio autoPlay>` element that is always rendered;
   the remote `<video>` is now `muted` (picture only) so audio never
   plays twice. The audio effect also retries `.play()` when the call
   state changes, in case autoplay was refused at first.
2. The same remount trap hid video too: `pc.ontrack` fires once per
   track, but the remote stream object never changes identity, so the
   attach effect never re-ran when the `<video>` element mounted later
   (black video). Fix: the video effect now depends on `hasRemoteVideo`,
   and the local preview effect on `cameraOff` (same trap after a
   camera off/on toggle).
3. Stuck incoming-call popup (found while investigating the user's
   "popup stays" remark): when the caller hangs up before the callee
   answers, the server relays `call:end` to the callee, but
   `lib/calls.ts` dropped it — the callee's `conversationId` is still
   null (the invite lives in `pendingInvite`). Fix: `handleMessage`
   clears a matching pending invite on `call:end` and fires
   `onCallEnded('Caller hung up')`, so the modal unmounts.
   Verified against the real `calls.ts` (compiled from source, mocked
   RTCPeerConnection/MediaStream): pending invite cleared on hang-up, a
   fresh invite rings again afterwards, an unrelated `call:end` leaves
   the invite alone, and all normal flows still work
   (26/26 checks, `node run.cjs` in the coordinator harness).

Coordinator independent re-run (fresh DBs, different ports):
**test_e2e.py 42/42, test_admin.py 63/63, test_profile.py 38/38,
test_disappearing.py 50/50, test_calls.py 73/73, test_delete.py 103/103
— 369 checks total, all PASS.** `npx tsc --noEmit` exit 0;
`npm run build` exit 0 (8/8 pages, /chat 17.8 kB).
Honest limits: no live browser/mic/camera test was possible in this VM —
the two-browser call test is still the real proof. STUN-only still
applies: two strict symmetric-NAT networks may fail to connect at all
(a TURN server is needed then, not included).

## Phase 2 (calls + groups) — backend: test_calls.py 73/73 PASS + all regressions PASS

Run: fresh DB per suite (`DATA_DIR=/tmp/vibe-coord-*/data`), plus
`python -m py_compile` on every changed `.py` file. Coordinator
independent re-run (fresh DBs, different ports): **test_e2e.py 42/42,
test_admin.py 63/63, test_profile.py 38/38, test_disappearing.py 50/50,
test_calls.py 73/73 — 266 checks total, all PASS.**

### test_calls.py 73/73 PASS (PORT=8006)

- **Groups:** create group → 201, creator auto-added, duplicate user_ids
  deduped, self excluded, 1–49 others, bad user → 400, blank name → 400;
  group WS message reaches ALL members (and not a non-member);
  non-member GET messages → 403; add member; remove member; leave
  (remove self); PATCH members on a 1:1 conversation → 400; group
  disappearing timer + media upload work.
- **Call signalling (live WS, two real clients):** invite → accept →
  offer/answer/ICE relay between the two peers only (a third connected
  user receives nothing); screen-share flag relayed; screen-while-ringing
  → error; accept-by-caller → error; offer with no call → error;
  non-participant invite → error; bad call_type → error; group invite →
  error ("Group calls are not supported in Phase 2").
- **Missed / busy / offline:** reject → `call:reject` + missed-call
  message stored ("📹 Missed video call"); invite to an offline user →
  `call:unavailable` + missed-call message stored ("📞 Missed audio
  call"); second invite while ringing → `call:busy`, no history stored.
- **Call history:** `call:end` with duration 154s → "📞 Audio call ·
  2:34" stored as a kind `"call"` message, visible in history; a second
  `call:end` relays only (no duplicate message); an active call ended
  with duration 0 stores "📞 Audio call · 0:00".
- **Disconnect:** WS close during an active call → peer gets `call:end`
  with `reason: "peer-disconnected"` + ended-call history with the
  elapsed duration; close during ringing → peer gets `call:end`, NO
  history stored.
- **ICE config:** `GET /api/config` → 200 with the Google STUN default;
  no auth → 401; a second server started with `ICE_SERVERS_JSON` set
  returns the override (`stun:custom.example.com:19302`).
- **Admin:** group appears in admin conversations (with `is_group` +
  name); group messages readable in the admin view; group media appears
  in the Media Library. Call-history rows are deliberately EXCLUDED from
  the media list / Media Library / `total_media` count (otherwise every
  missed call would show as a file-less "audio" item); the admin activity
  feed still falls back to "sent media" for call events.
- **Migration check:** a DB built with the pre-Phase-2 schema (no
  `is_group`/`name`/`disappearing_seconds`/`expires_at`/`username`/
  `avatar_path`) starts cleanly; startup adds all columns, no data wiped.
- One test-harness fix by the coordinator: the ICE-override sub-test
  used a fixed data dir, so a re-run crashed on duplicate-email
  registration; it now uses a fresh temp dir each run.

### Coordinator smoke check (live server, single-container mode): PASS

Fresh DB (PORT=8110), backend serving `frontend/out`: `GET /`, `/chat`,
`/admin` → 200; `GET /api/health` → 200. Register A (admin) + B + C;
create group "Family" → 201, 3 members (duplicate id deduped); group
text message → 201; `GET /api/config` → 200 with STUN default, 401
without auth; admin conversations list shows the group
(`is_group: true`). All test servers stopped afterwards; ports free.

### Phase 2 — frontend: build + typecheck PASS

- `npx tsc --noEmit` — exit 0, no type errors.
- `npm run build` — exit 0 (8/8 static pages). Routes: `/` 615 B,
  `/chat` 16.8 kB (was 10.6 kB — calls + groups code), `/admin` 6.21 kB,
  `/register` 2.9 kB. The rewrites warning is pre-existing.
- Built chat chunk contains "New group", "Screen", "Record",
  "Leave group", "Calling", "Share screen", "Incoming", "End call".
- **Node logic test** (mocked RTCPeerConnection/mediaDevices, real
  `calls.ts` compiled): **30/30 PASS** — invite→accept→offer→answer→end
  (call:end sent, duration 0, tracks stopped), incoming accept→answer,
  busy auto-reject (no modal, original call intact), WS drop →
  "Connection lost" with no call:end sent, peer reject/busy ends call,
  screen share on/off with `call:screen` flags, peer screen flag, ICE
  candidate accepted, incoming reject uses no media, ICE fallback
  returns Google STUN, formatDuration 02:34.

## NOT tested (plainly stated) — Phase 2

- **No live call in a real browser.** The signalling state machine is
  tested live over WS (invite/accept/offer/answer/ICE/end, busy,
  offline, disconnect) and the CallManager state machine is logic-tested
  in node — but a real WebRTC peer connection needs two real browsers
  (microphone/camera permission, STUN), which this VM cannot do. The
  first real test must be two browsers (or two phones) on the same
  conversation: one taps 📹, the other accepts, and both see/hear each
  other. If that fails, the fault is in the browser/ICE path, not the
  signalling — the signalling is verified.
- No live group-chat test in a browser (group REST + WS delivery are
  verified live; the group UI is built to that contract and the built
  chunks contain the controls).
- No Docker build test (no Docker daemon in this VM) — the Dockerfile is
  unchanged and written from the verified local build steps.
- No Render deploy test (no account created, per instructions).
- No TURN server: STUN-only by default. Calls between two strict
  symmetric-NAT networks may fail until a TURN server is added via
  `ICE_SERVERS_JSON`.

## Close fix + profile (avatar/username) + disappearing messages — backend: 193/193 PASS

Run: fresh DB per suite (`DATA_DIR=/tmp/vibe-*-test/data`), plus
`python -m py_compile` on every changed `.py` file.

### test_profile.py 38/38 PASS (PORT=8003)

- Register A with username `alice_wonder` → 201, username kept,
  `avatar_url` null; register B with no username → 201, username
  auto-generated from email (`bob`).
- Duplicate username → 400; too-short / bad-chars username → 400.
- `GET /me` returns username + `avatar_url`.
- Search finds A by username, by name, by email, case-insensitively, and
  by partial match; results carry `username` + `avatar_url`.
- PATCH /api/users/me: B changes username to `bob_builder` → 200, new
  name searchable, old name carried by no user; change to a taken or
  invalid username → 400; display_name change → 200.
- Upload a PNG avatar as A → 201, `avatar_url` = `/api/users/1/avatar`.
- Download the avatar via `?token=` as B → 200, **bytes match**; via
  Bearer → 200; without auth → 401.
- `me`, search results, and the conversation list `other_user` all show
  the avatar URL; admin `/api/admin/users` rows carry `username` +
  `avatar_url`.
- Non-image upload → 400; over-5 MB upload → 400.
- Replace avatar → 201, new bytes served; remove avatar → 200,
  `avatar_url` null, avatar route → 404, `me` shows null.

### test_disappearing.py 50/50 PASS (PORT=8005) — SEEN-based rule

- Timer defaults to 0 (off). A message sent while OFF has
  `expires_at` null, `disappear_seconds` null, `expired` false.
- Timer validation: negative → 422; >86400 → 422; non-participant → 403;
  missing conversation → 404.
- B sets the timer to 10s → 200, `disappearing_seconds` 10. A message
  sent while OFF stays non-expiring after the timer turns on.
- Text + photo sent while ON are PENDING, not expiring:
  `expires_at` null, `disappear_seconds` 10, `expired` false; both
  visible to B (content + `media_url`) and the photo is in the album
  before any read. Merely fetching history (GET) does NOT start the
  timer. The sender reading their own chat (POST /read as A) does NOT
  start it either.
- UNREAD NEVER EXPIRES: after waiting 11s (past the 10s timer) with
  nobody reading, both messages are still fully visible with
  `expires_at` null, and the list preview still shows the pending
  photo (not expired).
- B reads (REST POST /read) → both messages get `expires_at` ≈ read
  time + 10s and `disappear_seconds` cleared, content still visible;
  a second read does NOT restart the timer (same `expires_at`).
- After 11s from B's read: both are `expired: true` with content/media
  **stripped** (null) in B's history AND in A's history (sender side);
  the chat-list preview's last message is expired with content null;
  the photo is gone from the album; B's direct download → 404.
- Admin still sees everything: conversation messages return the full
  text + `media_url` with `expired: true`; the Media Library still
  lists the photo with `expired: true`; admin direct download → 200,
  bytes match.
- Timer set back to 0 → new messages have no expiry. A WS-sent message
  while the timer is on (60s) is pending (`disappear_seconds` 60,
  `expires_at` null); B's WS "read" starts its timer and BOTH sides
  receive `{"type": "message_expiring"}` with `expires_at` ≈ now+60s
  and `disappear_seconds` null; REST history agrees.
- GROUP first-reader rule: group timer 5s; the message stays visible
  6s past the timer while unread; C (first reader) POST /read starts
  it (`expires_at` ≈ now+5s); B reading second does NOT restart it
  (same `expires_at`); 6s later it is expired for everyone.
- Old rows: messages sent before this change already carry a send-time
  `expires_at` and keep expiring on the old schedule; only new
  messages use the seen rule (fresh DBs have no old rows, so this is
  by construction, not directly tested).

### Migration check (pre-existing DB): PASS

A database built with the OLD schema (no `username`/`avatar_path`/
`disappearing_seconds`/`expires_at` columns) starts the new server
cleanly: the startup migration adds all four columns and backfills a
username for every existing user (`old.user@example.com` → `olduser`,
`second@example.com` → `second`), with roles and data intact, and
search by the backfilled username finds the user.

### Regression: test_e2e.py 42/42 + test_admin.py 63/63 PASS

Both suites re-run unmodified on fresh DBs after all changes — no
Phase 1 or Admin feature broke.

## Message delete (admin moderation) + 1 GB streaming uploads — backend: test_delete.py PASS

- **Admin delete for everyone:** an admin can delete ANY user's message
  (text or media) for everyone — including in a conversation they are not
  a participant of. Participants see the "This message was deleted"
  placeholder (history, chat-list preview, album) and the media becomes
  undownloadable for them; `message_deleted` reaches participants over WS.
  The admin panel still shows the full original content/media, labelled
  with `deleted_by` (user id) and `deleted_by_name` (e.g. "deleted by
  admin"). Regular users can still only delete-for-everyone their OWN
  messages (403 otherwise), and admin `mode=me` on a conversation they
  are not in → 403. `deleted_by` is set on every successful
  delete-for-everyone (sender or admin) and stays null otherwise;
  participant views never include it. Admin Media Library items include
  `conversation_id`, so the frontend can call the DELETE endpoint from a
  Library item.
- **1 GB media uploads, streamed:** the upload cap is **1 GB for ALL
  media types** (photo, video, audio, voice — `MAX_MEDIA_BYTES` in
  `backend/app/config.py`, overridable with the `MAX_MEDIA_BYTES` env
  var). Uploads stream to disk in 1 MB chunks and are never held in
  memory; past the cap the upload aborts, the partial file is deleted,
  and the client gets a clear 400 ("File too large (max 1 GB)").
  `media_size` is the counted byte total. Downloads stream via Starlette
  `FileResponse` (verified — no read-into-memory path).
- **Test coverage:** a 120 MB video generated on disk in chunks, uploaded
  via streaming multipart → 201 with `media_size` == 120 MiB, then
  streamed back and byte-counted (== 120 MiB). The over-limit guard is
  exercised without sending a real 1 GB file: a second server started
  with `MAX_MEDIA_BYTES=5 MB` rejects a 6 MB upload with 400 ("File too
  large (max 5 MB)"), leaves no partial file and creates no message,
  while a 4 MB upload under the cap succeeds.

## Frontend — close fix + profile + disappearing: build + typecheck PASS

- `npx tsc --noEmit` — exit 0, no type errors.
- `npm run build` — exit 0 (8/8 static pages). Routes: `/` 615 B,
  `/chat` 10.6 kB, `/admin` 6.14 kB, `/register` 2.83 kB.
- Logic test (`/tmp/vibe-frontend-logic-test.js`, node): **14/14 PASS** —
  open → close flow at mobile (390px) and desktop (1280px) widths
  (list visible again, empty state shown, switching chats keeps the
  conversation open), the 1s expiry sweep (only due messages stripped,
  never-expiring untouched, list preview stripped), and the search
  stale-response guard (slow first reply ignored, fast second applied).
- Live serving check (backend + `frontend/out`, single-container mode):
  `GET /chat` → 200, `GET /` → title "Vibe"; the served chat chunk
  contains "Close chat" ×2, "Back to chats" ×1, "Disappearing
  messages" ×3, "This message disappeared" ×2, "Change profile
  picture" ×1, "Search people by name, username or email" ×1, and the
  empty-state text. The served admin chunk contains the "⏱ disappeared
  from chat" tag and the Picture column; the register chunk contains the
  Username field.

## NOT tested (plainly stated) — close fix / profile / disappearing

- No live end-to-end test of the new frontend flows against the backend
  in a browser (open → close on desktop/mobile, pick + save a profile
  picture, set a 10s timer and watch a message disappear live). The
  frontend is implemented exactly to the API contract, the endpoints
  are verified live, the built chunks contain the controls, and the
  state logic is verified by the node logic test — but the two have not
  been exercised together in a browser.
- No Docker build test (no Docker daemon in this VM) — the Dockerfile
  is unchanged and written from the verified local build steps.
- No Render deploy test (no account created, per instructions).


## Admin dashboard — backend: test_admin.py 63/63 PASS

Run: `backend/test_admin.py` (fresh DB, `DATA_DIR=/tmp/vibe-admin-test/data`,
`PORT=8001`), plus `python -m py_compile` on every changed `.py` file.

- Register A → 201, role **admin** (first user); register B, C → 201, role
  **user**.
- Admin stats as A → 200: 3 users, 5 messages, 3 media, 5 messages today,
  0 online; users endpoint → 200 with correct `message_count`/`media_count`
  and `is_admin` flags; `last_seen` derived from last sent message / read.
- Activity feed → 200, newest-first, contains register events (A/B/C) and
  message/media events with correct detail strings ("sent a message to Bob",
  "sent a photo", "sent a voice message").
- Conversations → 200: 1 conversation, both participant names,
  `message_count` 5, last message "📷 Photo".
- Conversation messages (admin) → 200, all 5 messages with `sender_name`.
- Media library → 200: 3 items with correct kind/filename/sender/
  conversation participants; `?kind=photo` → only photos, `?kind=audio` →
  only audio/voice, `?kind=video` → only videos.
- Media export → 200, `application/zip`, 3 files inside with entry names
  like `Alice_3_pic-a.png`, PNG bytes verified inside the ZIP.
- Admin A downloads a PNG from a B↔C conversation they are **not** in →
  200, exact bytes; non-participant C downloading A–B media still → 403.
- Non-admin B → **403 on all 7 admin endpoints** (stats, users, activity,
  conversations, conversation messages, media, media export); no token →
  **401**.
- One initial failure was a bug in the test's own expected ZIP-name pairing,
  not in the code — fixed the test, re-ran on a fresh DB, 63/63.

## Admin dashboard — regression: test_e2e.py 42/42 PASS

The existing Phase 1 suite was re-run unmodified against a fresh backend
(`DATA_DIR=/tmp/vibe-e2e-test/data`, `PORT=8000`): **42/42 PASS**, same
coverage as the Phase 1 run (auth, conversations, messages, media upload/
download, WebSocket live message + typing, online presence, 4401 on bad
token). No Phase 1 feature broke.

## Admin dashboard — coordinator smoke check: PASS

Independent smoke run (fresh DB, `PORT=8002`, plain `urllib`): register
admin + user, create conversation, send text, then all 7 admin endpoints
as admin → 200 with correct totals (2 users, 1 message, 1 today, 0 online),
activity contains register + message events, all 7 admin endpoints as
non-admin → 403, no token → 401. Test servers stopped after the runs;
ports 8000/8001/8002 free afterwards.

## Admin dashboard — frontend: build + typecheck PASS

- `npx tsc --noEmit` — exit 0, no type errors.
- `npm run build` — exit 0 ("Compiled successfully", 8/8 static pages).
  Route table includes `├ ○ /admin  5.65 kB  102 kB`; `out/admin.html`
  generated (4,902 bytes). The rewrites warning is pre-existing (same for
  the existing routes).
- Admin page verified by inspection: role gate via `me()` (non-admins see
  "Admin only", no admin fetch made), Dashboard tab (5 stat cards, Users
  table, Activity feed, Conversations with inline "Admin view — read only"
  message view, no send box / no edit-delete controls), Media Library tab
  (All/Photos/Videos/Audio filters, thumbnail grid, viewer modal, per-item
  Download, Download-all ZIP), 30s auto-refresh on both tabs, 🛡 Admin
  button in the chat sidebar only when `role === 'admin'`.

## NOT tested (plainly stated) — admin update

- No live end-to-end test of the `/admin` frontend against the backend in
  a browser (the admin page is implemented exactly to the API contract and
  the endpoints are verified live, but the two have not been exercised
  together in a browser).
- No Docker build test (no Docker daemon in this VM) — the Dockerfile is
  unchanged and written from the verified local build steps.
- No Render deploy test (no account created, per instructions).

---

# Vibe Phase 1 — test report

All tests were run in this VM against the real code (not mocks). Two rounds:
the backend agent's own end-to-end suite, then an independent re-run by the
coordinator plus a frontend build check and a static-serving check.

## Backend — agent's own suite: 42/42 PASS

Run: `backend/test_e2e.py` (fresh DB, PORT=8000), plus `python -m py_compile`
on every `.py` file.

- Register A → 201, role **admin** (first user); register B → 201, role
  **user**; duplicate email → 400; wrong password → 401; `GET /me` OK.
- Search finds B, empty `q` → `[]`; get user 200, missing user 404.
- Create conversation → **201** new, **200** same id on repeat,
  self-conversation → 400.
- A sends text via REST → 201, `seen_by=[A]`; B history contains it; B's
  conversation list shows `unread_count=1` + correct `last_message`;
  B marks read → `{"ok":true}`; A's message `seen_by` becomes `[1,2]`;
  B unread → 0; non-participant (Carol) → 403.
- Upload PNG (70 bytes) as A → 201, `kind=image`, `media_url=/api/media/2`;
  download via `?token=` **bytes match**, via Bearer as B matches, as C → 403;
  media list contains it.
- Upload WAV as `kind=voice` → 201, `kind=voice`; download bytes match;
  `text/plain` upload → 400.
- WebSocket: two clients connect, A sends `{"type":"message",...}` → **B
  receives it live**; A sends `typing=true` → **B receives typing event**;
  `GET /api/users/{id}/online` false with no WS, true while connected;
  bad token → **close 4401**; presence broadcasts on connect/disconnect.
- Static serving: API-only mode (no `frontend/` dir) works; with a frontend
  build, `GET /` → 200 serving the real `index.html`, `/api/health` still
  works, `/api/*` never shadowed by the static mount. `/chat` and `/chat/123`
  → 200 with `index.html` (SPA fallback).

Two real bugs were found and fixed during this testing:
1. `POST /api/conversations` 201 path used raw `JSONResponse`, which cannot
   serialise datetimes → 500. Fixed with `jsonable_encoder`.
2. WS broadcasts silently vanished (`message_to_dict` returned `datetime`
   objects, `send_json` raised, the send helper swallowed it). Fixed by
   returning ISO strings from the shared serialisers.

## Backend — coordinator independent re-run: 23/23 PASS

Run: fresh DB (`DATA_DIR=/tmp/vibe-test-data`, `PORT=8001`), independent test
script (httpx + websockets), after the agent's suite.

- Register A 201 + admin; register B 201 + user; wrong password 401; me A.
- Search finds Bob; create conversation 201; repeat 200 same id.
- REST text message 201; `seen_by` starts `[A]`; B history has the message;
  B list `unread_count=1`; B mark read ok; `seen_by` now `[A,B]`.
- Upload PNG 201 `kind=image`; download bytes match via `?token=` and via
  Bearer; media list has the image.
- Upload WAV 201 `kind=voice`; download bytes match.
- `text/plain` upload rejected 400.
- `online=true` while WS connected.
- WS live message arrives at B; WS typing event arrives at B.

Notes on the re-run: two initial failures were test-script bugs, not backend
bugs — (a) httpx picked up the VM proxy env vars (fixed with
`trust_env=False`), (b) the `kind` form field was sent inside `files=` instead
of `data=` (fixed), (c) the first WS assertions read queued presence events
before the message (fixed by skipping non-matching event types). After those
fixes the suite is 23/23. The test database was deleted after the run; the
shipped tree contains no test data.

## Frontend — build + typecheck: PASS

- `npm install` — 387 packages, exit 0.
- `npm run build` — passes. Routes: `/` 615 B, `/chat` 7.89 kB,
  `/login` 2.08 kB, `/register` 2.24 kB (all static). `out/` contains
  `index.html`, `login.html`, `register.html`, `chat.html`.
  One expected Next.js warning: rewrites do not apply with
  `output: 'export'` — they are dev-only by design; production serves
  `/api` same-origin.
- `npx tsc --noEmit` — exit 0, no errors.
- Static review: no TODOs/stubs, no `any` in API shapes, all media URLs go
  through the `?token=` helper, WS auto-reconnect present, no hardcoded
  secrets/passwords/keys, every button does something real except the call
  buttons which show the honest Phase-2 note.

## Static serving (single-container mode): PASS

With the backend running and `frontend/out/` present:
`GET /` → 200 (title "Vibe"), `GET /chat` → 200, `GET /login` → 200,
`GET /api/health` → 200.

## NOT tested (plainly stated)

- No live end-to-end test of the frontend against the backend in a browser
  (login → chat → send → receive across two browser sessions). The frontend
  is implemented exactly to the API contract and the backend is verified
  live, but the two have not been exercised together in a browser.
- No Docker build test (no Docker daemon in this VM) — the Dockerfile is
  written from the verified local build steps but has not been built.
- No Render deploy test (no account created, per instructions).
