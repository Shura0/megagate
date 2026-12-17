# AGENTS.md

Working notes for agents in this repository. This file is agent memory: keep it
short and operational. User-facing documentation belongs in `README.md`, not
here.

## Project

`megagate` — a Python gateway that lets users read/write Mastodon from XMPP.
Single entry point: `maint.py` (XMPP component + per-account Mastodon streams).
Other key files: `mastodon_listener.py`, `gxmpp.py`, `db.py`,
`mysql_store.py`, `sqlite_store.py`, `attachments.py`, `html_parser.py`,
`text_util.py`, `text_constants.py`. Tests live in `tests/`.

Longer architecture description and session log: Mytetra, `VibeCode/megagate`.

## Python environment

`venv/` is the project virtualenv:

- `venv/bin/python` → Python 3.14.4 (`/usr/bin/python3.14`).
- Application dependencies and pytest are in
  `venv/lib/python3.14/site-packages` (`mastodon_py 2.3.3`, `slixmpp 1.17.0`,
  `mysql-connector-python`, `requests`, `pytest 9.2.0`, …).
- `venv/lib/python3.12/site-packages` is a leftover tree from an older
  interpreter. It contains an older `mastodon_py 2.2.1`; **do not add it to
  `PYTHONPATH`** — it is not needed and would shadow the real dependencies.

Do not modify the venv unless the user asks. Use the commands below directly.

## Running tests

Run from the repository root (tests rely on relative paths and `sys.path`
appends):

```sh
cd /home/shura/projects/megagate
venv/bin/python -m pytest tests -q
```

Single file / subclass / one test:

```sh
venv/bin/python -m pytest tests/test_stream_polling.py -q
venv/bin/python -m pytest 'tests/test_stream_polling.py::TestPolling' -q
```

Sanity check after edits:

```sh
venv/bin/python -m py_compile mastodon_listener.py maint.py
```

### Test facts

- Only files matching `test_*.py` are collected. `tests/disables_test_all.py`
  is intentionally not collected (its name), so the normal run does **not**
  need MySQL.
- Known pre-existing failure, unrelated to current work:
  `tests/test_reply.py::TestNotification::test_03_reply_to_known_message`.
  Keep it as-is; do not "fix" tests around it.
- Full suite at the time of writing: 153 passed + that one known failure.
- `config.py` must exist for imports; it is tracked but contains real secrets —
  never commit new secrets or copy it into docs.

## Repository conventions / gotchas

- `config.py` is read at import time. New tunables should use
  `getattr(config, 'NAME', default)` in module code and be added to
  `config.py` too.
- Dockerfile copies `*.py`; after Python changes the image must be rebuilt and
  the container restarted (`deploy.sh` rsyncs the source).
- Production uses MySQL (`USE_MYSQL = True`). `sqlite_store.py` is incomplete
  relative to the MySQL store; don't assume interface parity.
- `MastodonListener` is a `StreamListener` whose `on_update`/`on_notification`
  instance attributes are replaced by `MastodonUser` callbacks. Stream
  dispatchers call them with one argument; polling calls them with
  `from_poll=True`.
- Only real stream activity (events and heartbeats) may move
  `listener.lastbeat`. Polling must not, otherwise a dead stream would look
  alive forever and never be recreated.
- `poll_catch_up()` gates on `stream_attempted`, so tests that drive it with a
  `Mock()` user get a truthy value for free — set the flag explicitly when
  testing either path.
- Tests mock XMPP and Mastodon, but not every module is import-light. Keep new
  tests free of network and MySQL.
- Heavy `print()` logging is normal in this codebase; follow the surrounding
  style.

## Feature memory: fallback polling for feeds (2026-11-12)

Implemented because Mastodon streaming drops on unstable servers and the
streaming API does not replay missed events.

- `MastodonUser` keeps `last_update_id` / `last_notification_id` high-water
  marks (opaque strings, ordered by length then lexicographically).
- `is_stream_receiving()` = handle alive + `is_receiving()` + fresh heartbeat
  (60 s). On failure `mark_disconnected()` records `disconnected_at`.
- While down, a background thread polls `timeline_home(min_id=...)` and
  `notifications(min_id=...)` every `STREAM_POLL_INTERVAL` (30 s), at most
  `POLL_MAX_PAGES` pages per cycle (5, to respect API rate limits).
- Polling is a fallback only: `create_listener()` sets `stream_attempted`,
  and `poll_catch_up()` returns without it (so no poll before the first
  stream connection try); `process_process()` does not call
  `mark_disconnected()` before the first attempt either.
- Polling stops after a poll that started while the stream was already
  receiving and succeeded; one extra poll covers the gap between the last
  outage poll and reconnect.
- Poll errors: anything except HTTP 429 (rate limit) sets `poll_stopped` on
  that `MastodonUser`, and `poll_catch_up` skips it until the stream
  reconnects (`mark_connected` clears the flag).
  This avoids hammering an unreachable server every interval. 429 and
  `MastodonRatelimitError` are retried on the next interval;
  `is_rate_limit_error()` also recognizes a 429 status in API error args
  and `response.status_code`.
- Hooks: `maint.process_process()` triggers mark/poll and recreates dead
  streams; `process_timeout()` also marks disconnection.
- Config: `STREAM_POLL_ENABLED`, `STREAM_POLL_INTERVAL`,
  `STREAM_POLL_PAGE_SIZE` in `config.py`.
- Tests: `tests/test_stream_polling.py` (state detection, `min_id`
  pagination, markers, rate limiting, `process_process` integration).

## Feature memory: short messages in `new@` (2026-11-12)

Users accidentally posted one- or two-symbol messages (`ok`, a mistyped
command) as statuses, so `new@` now rejects them.

- In `process_xmpp_message_new` the check runs **after** the `h(elp)?`, `da`
  and `pa` commands: the commands themselves are shorter than 3 symbols and
  must keep working.
- `len(body.strip()) < 3` → reply `text_constants.NEW_COMMAND_NOT_FOUND`
  (`Command not found` + short help) from `new@` and do not post. The exact
  error line is required; tests assert it.
- `group|new@` routing in `process_xmpp` checks the user's own text before
  prepending the group mention, otherwise `@group ok` would slip through.
  Thread chats are not affected.
- Tests: `tests/test_new_short_message.py` (short body rejection, strip
  semantics, 3+ chars published, commands still work, group route).

## Feature memory: named thread contacts (2026-11-20)

Thread contacts (`<status-id>@<HOST>`) get a display name = first 80 chars of
the thread's first message. `maint.set_thread_contact_name()` normalizes and
truncates the text, dedups by `(user jid, thread id)` in memory, and never lets
naming errors break message delivery. Call sites:
`mastodon_get_thread_process()` (name from `thread_messages[0]`) and the
own-new-post branch of `_mastodon_process_reply_process()`. Incoming routing
still keys on the numeric local part — unchanged.

Delivery history (important):
- Roster push (`jabber:iq:roster` item with `name`) was tried first and
  **does not work**: Prosody rejects it with `service-unavailable` /
  `feature-not-implemented` because only the user's own server may modify a
  roster; a component cannot. XEP-0356 `mod_privilege` would need server config
  and Prosody's roster support is incomplete.
- vCard (`xep_0054`) was implemented and then removed: Conversations'
  `Contact.getDisplayName()` does not read vCard `FN`, so it would not show.
- XEP-0172 `<nick>` in presence was tried next and "worked bad" in practice
  (subscription request from every thread contact), so it was removed.
- Current: `gxmpp.build_status_presence()` sends an **available** presence
  from the thread JID with the name in `<status>` (the contact status text).
  No subscribe presence, so no subscription request is generated.
Tests: `tests/test_thread_contact_name.py`.

## Feature memory: unique XMPP message ids (2026-12-17)

Clients reloading a thread saw the same message ids because the XMPP id was
the mastodon status id. XMPP ids are now `mastodon_id:uuid` (random uuid4 per
delivery) so every delivery is unique, while the leading mastodon id is kept
because answers (reactions) use it to point to the exact message.

- `maint.make_message_id(mastodon_id)` builds the id;
  `maint.mastodon_id_from_message_id(message_id)` extracts the mastodon id by
  splitting on the first `:` (also accepts legacy plain ids, so clients with
  cached ids keep working).
- All XMPP id assignments in `maint.py` use `make_message_id` (home feed,
  reply delivery, thread load, own-post echo). The XEP-0461 `reply_id` in
  `_mastodon_process_reply_process` stays a plain mastodon id.
- `process_xmpp_reaction_home()` / `process_xmpp_reaction_thread()` parse the
  incoming reaction id with `mastodon_id_from_message_id()` before DB lookups
  and reblog/favourite/thread calls — otherwise reactions would break.
- Tests: `tests/test_message_id.py` (id format/uniqueness, legacy ids, thread
  reload, reaction parsing).
- Reactions: the "no like" symptom after deploying the new ids was actually a
  unicode mismatch, not the id change — clients send `❤️` (U+2764 U+FE0F) but
  `gxmpp.reactions()` matched only bare `❤`. Now `gxmpp.is_heart_reaction()`
  strips U+FE0E/U+FE0F and accepts any heart glyph (`❤ ♥ ♡ ❣ 🖤 🤍 🤎`
  and coloured hearts). `gxmpp.is_star_reaction()` does the same for star
  glyphs (`★ ☆ ⭐ 🌟 ✨ ✦ …`), all treated as a like.
  `gxmpp.is_thumbs_up_reaction()` does the same for `👍`/`🖒` (including the
  5 skin tones) → reblog. `gxmpp.is_thread_reaction()` matches every speech/
  thought bubble (`💬 💭 🗨 🗩 🗪 🗫 🗬 🗭 🗮 🗯 🗰 🗱`) plus the old `👀`
  alias → open thread. All four share `_normalize_emoji()`, which drops
  U+FE0E/U+FE0F and U+1F3FB–U+1F3FF. Tests: `tests/test_reactions.py`.

## Feature memory: quotations when loading a thread (2026-12-17)

Opening a thread now quotes the original message for every status that is a
reply, the same way live answers do.

- `maint.make_quoted_reply_message()` builds the XEP-0461 reply stanza
  (`quoted_nick` = first stored mention, `fallback` = `make_quotation()` of the
  stored message, `reply_id` = mastodon id). Both `_mastodon_process_reply_process()`
  and `mastodon_get_thread_process()` call it, so the two paths cannot drift.
- In `mastodon_get_thread_process()`, for each status with `in_reply_to_id`,
  look up the parent with `get_message_by_id_not_in_home(user['mid'], ...)`.
  Thread messages are added to the store as we iterate (ancestors first), so
  a parent inside the thread is already there. No parent / no `reply_quotation`
  → plain `make_message`, as before. Note `reply_quotation` uses the same
  truthiness check as the live path (DB stores '0'/'1' as text).
- Tests: `tests/test_thread_quotation.py`.

## Working agreements

- Keep agent notes in this file (and the Mytetra log); do not move them into
  `README.md`.
- Before deleting or overwriting unfamiliar work, inspect `git status`/`git
  diff` — the tree often has uncommitted feature work.
- When finished: run the test command above, report the known pre-existing
  failure separately, and update this file if you learned something durable.
