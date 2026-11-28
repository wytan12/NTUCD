"""📢 NTUFD Updates topic: pinned club timeline, monthly attendance rates,
plus past-topic archiving.

One bot-owned forum topic in the main group holds ONE pinned message — the
🗓 NTUFD TIMELINE — listing every upcoming PERF (🎭) and OTHERS (☕) topic,
arranged by date, with a URL button per event that jumps to that event's own
topic. OTHERS dates come from the OTHERS tab's optional column C; an OTHERS
topic with no date is listed after the dated ones. The bot EDITS that message
in place (no notification, no clutter) whenever a topic is created or edited,
and once a day so finished events drop off. The topic itself is closed, so members can read and tap buttons but cannot
post.

The topic also gets the regular-training Attendance Rate on the 1st of every
month (`monthly_attendance_job`) — the same list as the Cockpit panel, posted
as a notifying message. The pinned timeline itself is edited in place, never
reposted, and creating a topic posts no notice.

The same daily job also closes finished PERF topics (names are left alone), so
nobody posts into a performance that is already over.

Durable state lives in the `BOT SETTINGS` tab (KEY | VALUE, auto-created), NOT
in bot_data.pkl — Heroku discards that file on every restart, and a lost
message id would make the bot post a duplicate timeline instead of editing.
Keys are suffixed with the chat id so the debug and main groups never collide.
"""

import asyncio
import html
import re
from datetime import date, datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, RetryAfter

from config import CHAT_ID, SHEET_NAME, SHEET_TAB_NAME, sg_tz

TIMELINE_TOPIC_NAME = "📢 NTUFD Updates"
OTHERS_TAB = "OTHERS"
KIND_ICON = {"PERF": "🎭", "OTHERS": "☕"}   # ☕ matches the OTHERS icon used across the Cockpit
SETTINGS_TAB = "BOT SETTINGS"
MAX_TIMELINE_EVENTS = 25          # keeps the message well under Telegram's 4096 chars
MAX_POST_CHARS = 3800             # per message of a multi-part post (Telegram cap: 4096)
ARCHIVE_PAUSE_SECONDS = 0.5       # between topic edits — the first run may archive dozens

_DATE_RE = re.compile(r"^(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})")
_lock = asyncio.Lock()
_settings_cache: dict | None = None


# ---------------------------------------------------------------------------
# Pure helpers (no I/O — unit-tested)
# ---------------------------------------------------------------------------

def parse_cell_dates(cell) -> list[date]:
    """Every `DD Mon YYYY` date in a multi-line date cell, in sheet order."""
    out = []
    for line in str(cell or "").splitlines():
        m = _DATE_RE.match(line.strip())
        if m:
            try:
                out.append(datetime.strptime(m.group(1), "%d %b %Y").date())
            except ValueError:
                pass
    return out


def _line_for_date(cell, target: date) -> str:
    """The cell line that starts with `target` (carries its time), else ''."""
    for line in str(cell or "").splitlines():
        m = _DATE_RE.match(line.strip())
        if m:
            try:
                if datetime.strptime(m.group(1), "%d %b %Y").date() == target:
                    return line.strip()
            except ValueError:
                pass
    return ""


def is_past_event(row, today: date) -> bool:
    """True when every performance date has passed. TBD / undated is never past."""
    dates = parse_cell_dates(row.get("PERF DATE | TIME"))
    return bool(dates) and max(dates) < today


def topic_link(chat_id: int, thread_id) -> str:
    """t.me deep link that opens a forum topic of a private supergroup."""
    cid = str(chat_id)
    internal = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
    return f"https://t.me/c/{internal}/{thread_id}"


def live_topic_name(row) -> str:
    return f"PERF - {str(row.get('EVENT NAME', '')).strip()}"[:128]


def _countdown(days: int) -> str:
    if days == 0:
        return "🔥 today"
    if days == 1:
        return "tomorrow"
    return f"in {days} days"


_LOOSE_NAMED = re.compile(
    r"^(\d{1,2})[\s\-/]*([A-Za-z]{3,9})\.?(?:[\s,\-/]+(\d{4}))?(?![\d:])", re.I)
_LOOSE_NUMERIC = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?(?![\d:])")


def _nearest_year(day: int, month: int, today: date) -> date | None:
    """A year-less day/month → the candidate (last, this, next year) closest to
    today, so `15 Nov` typed on 28 Nov is 13 days ago, not 11 months ahead."""
    cands = []
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            cands.append(date(y, month, day))
        except ValueError:
            pass
    return min(cands, key=lambda d: abs((d - today).days)) if cands else None


def normalize_date_cell(cell, today: date) -> str:
    """Rewrite hand-typed date lines into the canonical `DD Mon YYYY  rest`.

    OTHERS dates are typed straight into the sheet, so accept what people
    actually type: `15 Dec`, `15 Dec 2026`, `15 December, 7pm`, `15/12`,
    `15/12/2026` (day first). A missing year takes the nearest-to-today year.
    Lines that don't start with a date are kept as they are (and ignored by
    parse_cell_dates)."""
    out = []
    for raw in str(cell or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        d, rest = None, line
        m = _LOOSE_NAMED.match(line)
        if m:
            try:
                month = datetime.strptime(m.group(2)[:3].title(), "%b").month
            except ValueError:
                month = None
            if month:
                day = int(m.group(1))
                if m.group(3):
                    try:
                        d = date(int(m.group(3)), month, day)
                    except ValueError:
                        d = None
                else:
                    d = _nearest_year(day, month, today)
                rest = line[m.end():]
        else:
            m = _LOOSE_NUMERIC.match(line)
            if m:
                day, month, yr = int(m.group(1)), int(m.group(2)), m.group(3)
                try:
                    d = (date(int(yr) + (2000 if len(yr) == 2 else 0), month, day)
                         if yr else _nearest_year(day, month, today))
                except ValueError:
                    d = None
                rest = line[m.end():]
        if d:
            rest = rest.strip(" ,")
            out.append(d.strftime("%d %b %Y") + (f"  {rest}" if rest else ""))
        else:
            out.append(line)
    return "\n".join(out)


def others_to_records(values, today: date | None = None) -> list[dict]:
    """OTHERS tab rows (`THREAD ID | EVENT NAME | EVENT DATE | TIME`) shaped like
    PERF records, so upcoming_events treats both alike. Header / blank rows
    skipped; hand-typed dates normalised (see normalize_date_cell)."""
    today = today or datetime.now(sg_tz).date()
    out = []
    for r in values or []:
        tid = str(r[0]).strip() if r else ""
        if not tid.isdigit():
            continue
        out.append({"THREAD ID": tid,
                    "EVENT NAME": r[1] if len(r) > 1 else "",
                    "PERF DATE | TIME": normalize_date_cell(r[2] if len(r) > 2 else "", today),
                    "_KIND": "OTHERS"})
    return out


def upcoming_events(records, today: date) -> list[dict]:
    """Upcoming, non-rejected rows, soonest first, undated last.

    `records` may mix PERF rows and others_to_records() rows (`_KIND`).
    Each item: {row, kind, thread_id, next_date (date|None), next_line (str)}.
    A multi-date event stays listed until its LAST date has passed, and shows
    its next date that is still today-or-later.
    """
    items = []
    for row in records:
        tid = str(row.get("THREAD ID", "")).strip()
        if not tid.isdigit():
            continue
        kind = row.get("_KIND", "PERF")
        if str(row.get("STATUS", "")).strip().upper() == "REJECTED":
            continue
        cell = row.get("PERF DATE | TIME", "")
        dates = parse_cell_dates(cell)
        if dates:
            future = sorted(d for d in dates if d >= today)
            if not future:
                continue
            nd = future[0]
            items.append({"row": row, "kind": kind, "thread_id": int(tid), "next_date": nd,
                          "next_line": _line_for_date(cell, nd)})
        else:
            items.append({"row": row, "kind": kind, "thread_id": int(tid), "next_date": None,
                          "next_line": ""})
    # Dated first by date; among undated, PERF (Date TBD) before OTHERS (no date).
    items.sort(key=lambda i: (i["next_date"] is None, i["next_date"] or date.max,
                              i["kind"] != "PERF",
                              str(i["row"].get("EVENT NAME", "")).lower()))
    return items


TIMELINE_CHAR_BUDGET = 4000      # Telegram's cap is 4096; collapsed text still counts


def _when(cell, d: date, fmt: str = "%a, %d %b %Y") -> str:
    """`Wed, 01 Sep 2027 · 8:00 PM` — the date plus that line's time, if any."""
    time_part = _line_for_date(cell, d)[len(d.strftime("%d %b %Y")):].strip(" ,")
    return d.strftime(fmt) + (f" · {time_part}" if time_part else "")


def schedule_entries(row, today: date, ref_year: int | None = None) -> list[tuple[date, str, str]]:
    """Every upcoming rehearsal and show date of a row, chronological:
    [(date, "🥁 Rehearsal" | "🎭 Show", "Wed 1 Sep · 8:00 PM"), ...] — the
    year is added only when it differs from `ref_year` (default: this year)."""
    ref_year = ref_year or today.year
    out = []
    for col, label in (("REHEARSAL DATE | TIME", "🥁 Rehearsal"), ("PERF DATE | TIME", "🎭 Show")):
        cell = row.get(col, "")
        for d in sorted(set(parse_cell_dates(cell))):
            if d >= today:
                short = f"{d:%a} {d.day} {d:%b}" + ("" if d.year == ref_year else f" {d.year}")
                out.append((d, label, short + _when(cell, d, "")))
    out.sort(key=lambda e: (e[0], e[1] != "🥁 Rehearsal"))
    return out


def _render_timeline(items, chat_id: int, now: datetime, n: int):
    today = now.date()
    shown, hidden = items[:n], max(0, len(items) - n)

    lines = ["🗓 <b>NTUFD TIMELINE</b>", "<i>🎭 Performance   ☕ Others</i>", ""]
    if not shown:
        lines.append("Nothing on the calendar right now — stay tuned! 🥁")
        lines.append("")

    # Grouped under month headers; one collapsed card per event. Collapsed, a
    # card shows its first lines (name, next date); location and the full
    # rehearsal/show schedule open when a member taps it, on their own screen.
    buttons = []
    current_group = "<start>"
    for it in shown:
        row = it["row"]
        kind = it["kind"]
        icon = KIND_ICON.get(kind, "🎭")
        name = str(row.get("EVENT NAME", "")).strip() or ("Performance" if kind == "PERF" else "Event")
        nd = it["next_date"]

        group = (nd.year, nd.month) if nd else None
        if group != current_group:
            title = nd.strftime("%B %Y").upper() if nd else "DATE TBD"
            if lines[-1] != "":
                lines.append("")
            lines.append(f"━━ <b>{title}</b> ━━")
            current_group = group

        # Status is deliberately not shown — every non-REJECTED event is listed alike.
        # Line 1: icon + name + next show date (date only).
        # Then EVERY upcoming show date with its time (countdown on the next
        # one), the location, and last the rehearsals — last because a
        # collapsed card shows only its first lines, so rehearsals are what
        # sits behind the tap.
        head = f"{icon} <b>{html.escape(name)}</b>"
        if nd:
            head += f" · {nd.day} {nd:%b}"
        card = [head]
        ref_year = nd.year if nd else today.year
        sched = schedule_entries(row, today, ref_year)
        for d, lbl, w in sched:
            if lbl == "🎭 Show":
                tail = f"  <i>({_countdown((d - today).days)})</i>" if d == nd else ""
                card.append(f"🗓 {html.escape(w)}{tail}")
        location = str(row.get("LOCATION", "")).strip()
        if location and location != "-":
            card.append(f"📍 {html.escape(location)}")
        card += [f"{lbl} · {html.escape(w)}" for _d, lbl, w in sched if lbl == "🥁 Rehearsal"]
        lines.append("<blockquote expandable>" + "\n".join(card) + "</blockquote>")

        label = f"{icon} {name}" + (f" · {nd.day} {nd:%b}" if nd else "")
        buttons.append([InlineKeyboardButton(label[:60], url=topic_link(chat_id, it["thread_id"]))])

    if shown:
        lines.append("")
    if hidden:
        lines.append(f"<i>+ {hidden} more further out</i>")
        lines.append("")
    lines.append(f"🔄 <i>Updated {now.strftime('%d %b %Y, %I:%M %p').replace(' 0', ' ')}</i>")
    lines.append("👇 Tap an event to open its topic")
    if not buttons:
        lines.pop()

    return "\n".join(lines), (InlineKeyboardMarkup(buttons) if buttons else None)


def build_timeline(records, chat_id: int, now: datetime, others=()):
    """(html_text, InlineKeyboardMarkup | None) for the timeline message.

    `records` = PERF rows; `others` = raw OTHERS tab values (optional).
    Shows up to MAX_TIMELINE_EVENTS, fewer if the schedules would push the
    message past Telegram's length cap (the rest become "+ n more")."""
    today = now.date()
    items = upcoming_events(list(records) + others_to_records(others, today), today)
    n = min(MAX_TIMELINE_EVENTS, len(items))
    while True:
        text, markup = _render_timeline(items, chat_id, now, n)
        if len(text) <= TIMELINE_CHAR_BUDGET or n <= 1:
            return text, markup
        n -= 1


_CATEGORY_LABELS = {
    "SG": "Senior · Graduate", "SEG": "Senior · Exchange", "SP": "Senior · Postgrad",
    "SU": "Senior · Undergrad", "JG": "Junior · Graduate", "JEG": "Junior · Exchange",
    "JP": "Junior · Postgrad", "JU": "Junior · Undergrad",
    "G": "Graduate", "EG": "Exchange", "P": "Postgrad", "U": "Undergrad", "": "Unassigned",
}


def pack_blocks(blocks: list[str], limit: int = MAX_POST_CHARS) -> list[str]:
    """Join whole blocks (never split one) into as few messages as fit under
    `limit`. A block's HTML tags must open and close inside one message, so the
    caller keeps every block under the limit."""
    msgs, cur = [], ""
    for blk in blocks:
        if cur and len(cur) + 2 + len(blk) > limit:
            msgs.append(cur)
            cur = ""
        cur = f"{cur}\n\n{blk}" if cur else blk
    if cur:
        msgs.append(cur)
    return msgs


def build_attendance_post(rows, genders, now: datetime) -> list[str]:
    """HTML message(s) with the regular-training attendance rate of every
    active member — the same lines as the Cockpit 📈 Attendance Rate panel.

    The group post has no page buttons (non-admin taps are blocked by the
    global button gate, and a shared message would page for everyone), so each
    category sits in a COLLAPSED `<blockquote expandable>`: the post stays a
    few lines tall and each member expands only the block they want, on their
    own screen. Its heading carries the head-count and average rate."""
    from utils.helpers import attendance_rate_summary, attendance_rate_lines
    polls = rows[0][2] if rows else 0
    head = [f"📈 <b>Training Attendance Rate</b> — {now.strftime('%B %Y')}", ""]
    if not rows or polls == 0:
        return ["\n".join(head + ["🗳️ No trainings have been polled this semester yet."])]
    cat_line, gen_line = attendance_rate_summary(rows, genders)
    head += [f"<i>{polls} training{'s' if polls != 1 else ''} this semester · "
             f"{len(rows)} active members</i>",
             f"📊 {html.escape(cat_line)}", f"👥 {html.escape(gen_line)}",
             "🟢 ≥ 80%   🟡 ≥ 50%   🔴 below 50%",
             "👇 <i>Tap a group to expand it</i>"]
    blocks = ["\n".join(head)]

    groups: dict[str, list] = {}
    for r in rows:                       # rows are already sorted by category
        groups.setdefault(r[3].rstrip("0123456789"), []).append(r)

    budget = MAX_POST_CHARS - 200        # room for the heading + tags
    for cat, members in groups.items():
        lines = attendance_rate_lines(members, bold=lambda s: f"<b>{s}</b>", esc=html.escape)
        avg = round(sum(min(1, a / p) for _n, a, p, _t in members if p) / len(members) * 100)
        label = _CATEGORY_LABELS.get(cat, cat)
        title = f"<b>{html.escape(label)}</b>" + (f" ({html.escape(cat)})" if cat else "") + \
                f" · {len(members)} · avg {avg}%"
        part, size, n = [], 0, 1
        parts = []
        for ln in lines:                 # a huge category becomes several blocks
            if part and size + len(ln) + 1 > budget:
                parts.append(part)
                part, size = [], 0
            part.append(ln)
            size += len(ln) + 1
        if part:
            parts.append(part)
        for i, part in enumerate(parts):
            suffix = f" ({i + 1}/{len(parts)})" if len(parts) > 1 else ""
            blocks.append(f"{title}{suffix}\n<blockquote expandable>" + "\n".join(part) + "</blockquote>")

    blocks.append(f"🔄 <i>As of {now.strftime('%d %b %Y').lstrip('0')}</i>")
    return pack_blocks(blocks)


# ---------------------------------------------------------------------------
# BOT SETTINGS tab (sync — always called through asyncio.to_thread)
# ---------------------------------------------------------------------------

def _settings_ws():
    from services.google_sheets import _get_client, get_gspread_sheet, _spreadsheets
    try:
        return get_gspread_sheet(SHEET_NAME, SETTINGS_TAB)
    except Exception as exc:
        if exc.__class__.__name__ != "WorksheetNotFound":
            raise
    if SHEET_NAME not in _spreadsheets:
        _spreadsheets[SHEET_NAME] = _get_client().open(SHEET_NAME)
    ws = _spreadsheets[SHEET_NAME].add_worksheet(title=SETTINGS_TAB, rows=50, cols=2)
    ws.update("A1:B1", [["KEY", "VALUE"]])
    print(f"[TIMELINE] Created the '{SETTINGS_TAB}' tab")
    return ws


def _load_settings() -> dict:
    global _settings_cache
    if _settings_cache is None:
        rows = _settings_ws().get_all_values()
        _settings_cache = {r[0].strip(): (r[1].strip() if len(r) > 1 else "")
                           for r in rows[1:] if r and r[0].strip()}
    return _settings_cache


def _save_setting(key: str, value: str) -> None:
    from services.google_sheets import invalidate_sheet_cache
    ws = _settings_ws()
    keys = ws.col_values(1)
    if key in keys:
        ws.update_cell(keys.index(key) + 1, 2, value)
    else:
        ws.append_row([key, value], value_input_option="RAW")
    _load_settings()[key] = value
    invalidate_sheet_cache(tab_name=SETTINGS_TAB)


def _key(name: str) -> str:
    return f"{name}|{CHAT_ID}"


def _archived_ids() -> set[int]:
    raw = _load_settings().get(_key("ARCHIVED_TOPIC_IDS"), "")
    return {int(x) for x in raw.split(",") if x.strip().isdigit()}


def _save_archived_ids(ids: set[int]) -> None:
    _save_setting(_key("ARCHIVED_TOPIC_IDS"), ",".join(str(i) for i in sorted(ids)))


def _perf_records():
    from services.google_sheets import get_cached_records
    return get_cached_records(SHEET_NAME, SHEET_TAB_NAME)


def _others_values():
    """Raw OTHERS tab values; [] if the tab can't be read (the timeline still
    shows the performances)."""
    from services.google_sheets import get_cached_values
    try:
        return get_cached_values(tab_name=OTHERS_TAB) or []
    except Exception as exc:
        print(f"[WARN] Timeline could not read the OTHERS tab: {exc}")
        return []


def get_timeline_thread_id() -> int | None:
    """Cached settings lookup — used to exempt the topic at startup."""
    try:
        raw = _load_settings().get(_key("TIMELINE_THREAD_ID"), "")
    except Exception:
        return None
    return int(raw) if raw.isdigit() else None


# ---------------------------------------------------------------------------
# Telegram side
# ---------------------------------------------------------------------------

def _is_not_modified(exc) -> bool:
    return "not modified" in str(exc).lower() or "topic_not_modified" in str(exc).lower()


def _is_gone(exc) -> bool:
    s = str(exc).lower()
    return any(k in s for k in ("not found", "thread", "topic_id_invalid", "can't be edited",
                                "message to edit", "topic_deleted"))


async def _create_timeline_topic(bot) -> int:
    from utils.constants import initialized_topics
    topic = await bot.create_forum_topic(chat_id=CHAT_ID, name=TIMELINE_TOPIC_NAME)
    tid = topic.message_thread_id
    initialized_topics.add(tid)   # before the service message reaches handle_message
    try:
        await bot.close_forum_topic(chat_id=CHAT_ID, message_thread_id=tid)
    except BadRequest as exc:
        print(f"[WARN] Timeline topic created but could not be closed: {exc}")
    await asyncio.to_thread(_save_setting, _key("TIMELINE_THREAD_ID"), str(tid))
    await asyncio.to_thread(_save_setting, _key("TIMELINE_MSG_ID"), "")
    print(f"[TIMELINE] Created timeline topic {tid}")
    return tid


async def _post_new_message(bot, thread_id: int, text, markup) -> int:
    msg = await bot.send_message(chat_id=CHAT_ID, message_thread_id=thread_id, text=text,
                                 parse_mode="HTML", reply_markup=markup,
                                 disable_web_page_preview=True, disable_notification=True)
    try:
        await bot.pin_chat_message(chat_id=CHAT_ID, message_id=msg.message_id,
                                   disable_notification=True)
    except BadRequest as exc:
        print(f"[WARN] Timeline message posted but not pinned: {exc}")
    await asyncio.to_thread(_save_setting, _key("TIMELINE_MSG_ID"), str(msg.message_id))
    return msg.message_id


async def publish_timeline(bot) -> str:
    """Create-or-edit the timeline message. Returns a short log string."""
    async with _lock:
        records = await asyncio.to_thread(_perf_records)
        others = await asyncio.to_thread(_others_values)
        text, markup = build_timeline(records, CHAT_ID, datetime.now(sg_tz), others)

        settings = await asyncio.to_thread(_load_settings)
        tid_raw = settings.get(_key("TIMELINE_THREAD_ID"), "")
        msg_raw = settings.get(_key("TIMELINE_MSG_ID"), "")
        thread_id = int(tid_raw) if tid_raw.isdigit() else await _create_timeline_topic(bot)

        if msg_raw.isdigit():
            try:
                await bot.edit_message_text(chat_id=CHAT_ID, message_id=int(msg_raw), text=text,
                                            parse_mode="HTML", reply_markup=markup,
                                            disable_web_page_preview=True)
                return "edited"
            except BadRequest as exc:
                if _is_not_modified(exc):
                    return "unchanged"
                print(f"[WARN] Timeline edit failed ({exc}) — posting a fresh message")

        try:
            await _post_new_message(bot, thread_id, text, markup)
            return "posted"
        except BadRequest as exc:
            if not _is_gone(exc):
                raise
            # The topic itself was deleted by hand — rebuild it.
            print(f"[WARN] Timeline topic {thread_id} unusable ({exc}) — recreating")
            thread_id = await _create_timeline_topic(bot)
            await _post_new_message(bot, thread_id, text, markup)
            return "recreated"


async def _updates_thread_id(bot) -> int:
    """The Updates topic's thread id, creating the topic (and its pinned
    timeline) first if it does not exist yet. publish_timeline holds the lock,
    so two callers can never create two topics."""
    await publish_timeline(bot)
    raw = (await asyncio.to_thread(_load_settings)).get(_key("TIMELINE_THREAD_ID"), "")
    return int(raw)


async def _send_update(bot, text, markup=None, notify=True):
    """Post one message (notifying by default) into the Updates topic."""
    tid = await _updates_thread_id(bot)
    for attempt in (1, 2):
        try:
            return await bot.send_message(chat_id=CHAT_ID, message_thread_id=tid, text=text,
                                          parse_mode="HTML", reply_markup=markup,
                                          disable_web_page_preview=True,
                                          disable_notification=not notify)
        except RetryAfter as exc:
            if attempt == 2:
                raise
            await asyncio.sleep(float(getattr(exc, "retry_after", 5)) + 1)


async def ensure_updates_topic_name(bot) -> None:
    """Rename an existing topic to TIMELINE_TOPIC_NAME (one-off after the
    📅 Upcoming Performances → 📢 NTUFD Updates rename; a no-op afterwards)."""
    raw = (await asyncio.to_thread(_load_settings)).get(_key("TIMELINE_THREAD_ID"), "")
    if raw.isdigit():
        await _topic_call(lambda: bot.edit_forum_topic(
            chat_id=CHAT_ID, message_thread_id=int(raw), name=TIMELINE_TOPIC_NAME))


async def monthly_attendance_job(context) -> None:
    """1st of every month, 09:05 SGT: post the attendance rate to the Updates topic."""
    from services.google_sheets import get_training_attendance_rates, get_member_genders
    try:
        rows = await asyncio.to_thread(get_training_attendance_rates)
        genders = await asyncio.to_thread(get_member_genders)
        parts = build_attendance_post(rows, genders, datetime.now(sg_tz))
        for i, part in enumerate(parts):
            await _send_update(context.bot, part, notify=(i == 0))   # one ping, not N
        print(f"[UPDATES] Posted monthly attendance rate ({len(parts)} message(s))")
    except Exception as exc:
        print(f"[ERROR] Monthly attendance post failed: {exc}")


async def _topic_call(coro_fn):
    """Run a topic edit once more after a 429; swallow 'not modified'."""
    for attempt in (1, 2):
        try:
            await coro_fn()
            return True
        except RetryAfter as exc:
            if attempt == 2:
                raise
            await asyncio.sleep(float(getattr(exc, "retry_after", 5)) + 1)
        except BadRequest as exc:
            if _is_not_modified(exc):
                return True
            raise
    return False


async def archive_past_topics(bot) -> int:
    """Close (never rename) every finished PERF topic not closed yet. Returns count."""
    today = datetime.now(sg_tz).date()
    records = await asyncio.to_thread(_perf_records)
    archived = await asyncio.to_thread(_archived_ids)
    done = 0
    for row in records:
        tid = str(row.get("THREAD ID", "")).strip()
        if not tid.isdigit() or int(tid) in archived or not is_past_event(row, today):
            continue
        try:
            await _topic_call(lambda: bot.close_forum_topic(
                chat_id=CHAT_ID, message_thread_id=int(tid)))
        except BadRequest as exc:
            if not _is_gone(exc):
                print(f"[WARN] Could not archive topic {tid}: {exc}")
                continue
            # Topic already deleted — remember it so we stop retrying daily.
        archived.add(int(tid))
        done += 1
        await asyncio.sleep(ARCHIVE_PAUSE_SECONDS)
    if done:
        await asyncio.to_thread(_save_archived_ids, archived)
    return done


async def sync_topic_after_edit(bot, row) -> None:
    """Keep a topic's name/open state right after Edit Performance saves.

    The name is always `PERF - <name>`. A closed (past) topic whose date was
    moved back into the future is reopened.
    """
    tid = str(row.get("THREAD ID", "")).strip()
    if not tid.isdigit():
        return
    today = datetime.now(sg_tz).date()
    archived = await asyncio.to_thread(_archived_ids)
    if int(tid) in archived and not is_past_event(row, today):
        await _topic_call(lambda: bot.reopen_forum_topic(chat_id=CHAT_ID, message_thread_id=int(tid)))
        archived.discard(int(tid))
        await asyncio.to_thread(_save_archived_ids, archived)
    await _topic_call(lambda: bot.edit_forum_topic(
        chat_id=CHAT_ID, message_thread_id=int(tid), name=live_topic_name(row)))


def refresh_timeline_soon(bot) -> None:
    """Fire-and-forget refresh, so admin flows never wait on it."""
    async def _run():
        try:
            await publish_timeline(bot)
        except Exception as exc:
            print(f"[ERROR] Timeline refresh failed: {exc}")
    asyncio.create_task(_run())


async def timeline_daily_job(context) -> None:
    """01:00 SGT (and once on startup): archive finished topics, refresh timeline."""
    try:
        await ensure_updates_topic_name(context.bot)
    except Exception as exc:
        print(f"[WARN] Updates topic rename failed: {exc}")
    try:
        n = await archive_past_topics(context.bot)
        print(f"[TIMELINE] Archived {n} past topic(s)")
    except Exception as exc:
        print(f"[ERROR] Past-topic archiving failed: {exc}")
    try:
        result = await publish_timeline(context.bot)
        print(f"[TIMELINE] Timeline {result}")
    except Exception as exc:
        print(f"[ERROR] Timeline publish failed: {exc}")
