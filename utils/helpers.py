from datetime import date, timedelta, datetime, time
from config import sg_tz
import asyncio

def get_next_tuesday(today=None):
    """Get the next Tuesday date"""
    if today is None:
        today = date.today()
    days_ahead = (1 - today.weekday() + 7) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + timedelta(days=days_ahead)

def get_next_monday_8pm(now=None):
    """Get the next Monday at 8pm"""
    if now is None:
        now = datetime.now(sg_tz)
    days_until_monday = (7 - now.weekday()) % 7
    next_monday = now + timedelta(days=days_until_monday)
    naive_dt = datetime.combine(next_monday, time(22, 0))
    this_monday_8pm = sg_tz.localize(naive_dt)
    if now >= this_monday_8pm:
        return this_monday_8pm + timedelta(days=7)
    return this_monday_8pm

async def delete_topic_with_delay(context, chat_id: int, thread_id: int, delay_seconds: int = 5):
    """Delete a forum topic after a delay"""
    await asyncio.sleep(delay_seconds)
    try:
        await context.bot.delete_forum_topic(chat_id=chat_id, message_thread_id=thread_id)
        print(f"[INFO] Topic {thread_id} deleted after delay.")
    except Exception as e:
        print(f"[ERROR] Failed to delete topic {thread_id}: {e}")

def _date_label_from_display(date_str: str) -> str:
    """Convert date display format to short format"""
    date_str = (date_str or "").strip()
    if "/" in date_str and date_str.count("/") == 1 and all(p.isdigit() for p in date_str.split("/")):
        return date_str

    for fmt in ("%B %d, %Y", "%d %b %Y", "%d %B %Y"):
        try:
            dt = datetime.strptime(date_str, fmt)
            d, m = dt.day, dt.month
            return f"{d}/{m}"
        except Exception:
            continue
    return date_str

# ---------------------------------------------------------------------------
# Attendance Rate formatting — shared by the Cockpit panel (Markdown) and the
# monthly post in the NTUFD Updates topic (HTML), so the two never disagree.
# ---------------------------------------------------------------------------

_RATE_CAT_ORDER = ["SG", "SEG", "SP", "SU", "JG", "JEG", "JP", "JU", "—"]


def attendance_rate_summary(rows, genders):
    """(cat_line, gen_line) over ALL rows from get_training_attendance_rates()."""
    cat_counts, gen_counts = {}, {"M": 0, "F": 0, "?": 0}
    for nm, _a, _p, tag in rows:
        cat = tag.rstrip("0123456789") or "—"
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        gen_counts[genders.get(nm.strip().lower(), "?")] += 1
    ordered = [c for c in _RATE_CAT_ORDER if c in cat_counts] + \
              [c for c in cat_counts if c not in _RATE_CAT_ORDER]
    cat_line = " · ".join(f"{c} {cat_counts[c]}" for c in ordered)
    gen_line = f"M {gen_counts['M']} · F {gen_counts['F']}" + \
               (f" · ? {gen_counts['?']}" if gen_counts["?"] else "")
    return cat_line, gen_line


def attendance_rate_lines(rows, bold=lambda s: f"*{s}*", esc=lambda s: s):
    """One line per member, a blank line between categories.

    `bold` / `esc` pick the markup: Markdown by default (the Cockpit panel),
    HTML for the group post.
    """
    body, prev_group = [], None
    for nm, attended, pol, tag in rows:
        group = tag.rstrip("0123456789")          # category: "JU4"→"JU", "SG"→"SG"
        if prev_group is not None and group != prev_group:
            body.append("")
        prev_group = group
        pct = min(100, round(attended / pol * 100)) if pol else 0
        dot = "🟢" if pct >= 80 else "🟡" if pct >= 50 else "🔴"
        pre = f"({esc(tag)}) " if tag else ""
        body.append(f"{dot} {bold(f'{pct}%'.rjust(4))}  {pre}{esc(nm)}  ({attended}/{pol})")
    return body
