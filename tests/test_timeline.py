from datetime import date, datetime

from handlers.timeline_handlers import (
    build_timeline, is_past_event, parse_cell_dates,
    topic_link, upcoming_events,
)

TODAY = date(2026, 11, 8)


def row(tid, name, perf, status="", loc="Hall"):
    return {"THREAD ID": tid, "EVENT NAME": name, "PERF DATE | TIME": perf,
            "STATUS": status, "LOCATION": loc}


def test_parse_multi_line_dates():
    cell = "15 Nov 2026  7:00 PM\n16 Nov 2026  2:00 PM"
    assert parse_cell_dates(cell) == [date(2026, 11, 15), date(2026, 11, 16)]
    assert parse_cell_dates("TBD") == []


def test_past_needs_every_date_gone_and_tbd_never_past():
    assert is_past_event(row(1, "A", "01 Nov 2026"), TODAY)
    assert not is_past_event(row(1, "A", "01 Nov 2026\n08 Nov 2026"), TODAY)
    assert not is_past_event(row(1, "A", "TBD"), TODAY)


def test_upcoming_filters_sorts_and_drops_rejected():
    records = [
        row(1, "Later", "20 Nov 2026"),
        row(2, "Past", "01 Nov 2026", "ACCEPTED"),
        row(3, "Soon", "09 Nov 2026", "ACCEPTED"),
        row(4, "Nope", "10 Nov 2026", "REJECTED"),
        row(5, "Unknown", "TBD"),
        row("", "No thread", "10 Nov 2026"),
    ]
    names = [i["row"]["EVENT NAME"] for i in upcoming_events(records, TODAY)]
    assert names == ["Soon", "Later", "Unknown"]


def test_multi_date_event_shows_next_remaining_date():
    items = upcoming_events([row(1, "Run", "01 Nov 2026  7:00 PM\n12 Nov 2026  8:00 PM")], TODAY)
    assert items[0]["next_date"] == date(2026, 11, 12)
    assert items[0]["next_line"].endswith("8:00 PM")


def test_topic_link_strips_supergroup_prefix():
    assert topic_link(-1004406293828, 77) == "https://t.me/c/4406293828/77"


def test_build_timeline_escapes_html_and_adds_buttons():
    now = datetime(2026, 11, 8, 9, 0)
    text, markup = build_timeline([row(9, "Rock & <Roll>", "09 Nov 2026  7:00 PM", "ACCEPTED")],
                                  -1004406293828, now)
    assert "Rock &amp; &lt;Roll&gt;" in text
    assert "tomorrow" in text and "7:00 PM" in text
    btn = markup.inline_keyboard[0][0]
    assert btn.url == "https://t.me/c/4406293828/9"


def test_build_timeline_empty():
    text, markup = build_timeline([], -100123, datetime(2026, 11, 8, 9, 0))
    assert markup is None and "Nothing on the calendar" in text


# --- NTUFD Updates: monthly attendance post ---

from handlers.timeline_handlers import (
    build_attendance_post, pack_blocks,
)


def test_pack_blocks_never_splits_a_block():
    blocks = [f"<blockquote expandable>{'x' * 300}</blockquote>" for _ in range(20)]
    msgs = pack_blocks(blocks, limit=1000)
    assert len(msgs) > 1 and all(len(m) <= 1000 for m in msgs)
    assert all(m.count("<blockquote") == m.count("</blockquote>") for m in msgs)
    assert sum(m.count("<blockquote") for m in msgs) == 20


def test_attendance_post_collapses_each_category():
    rows = [(f"S{i}", 10, 15, "SU3") for i in range(5)] + [(f"J{i}", 3, 15, "JU1") for i in range(4)]
    text = "\n".join(build_attendance_post(rows, {}, datetime(2026, 12, 1)))
    assert text.count("<blockquote expandable>") == 2
    assert "<b>Senior · Undergrad</b> (SU) · 5 · avg 67%" in text
    assert "<b>Junior · Undergrad</b> (JU) · 4 · avg 20%" in text


def test_attendance_post_big_club_stays_under_telegram_limit():
    rows = [(f"Member Number {i:03d}", i % 16, 15, f"{'S' if i < 100 else 'J'}U{1 + i % 4}")
            for i in range(250)]
    msgs = build_attendance_post(rows, {}, datetime(2026, 12, 1))
    assert all(len(m) <= 4096 for m in msgs)
    assert sum(m.count("Member Number") for m in msgs) == 250
    assert all(m.count("<blockquote") == m.count("</blockquote>") for m in msgs)


def test_attendance_post_matches_panel_format():
    rows = [("Wei Yin", 12, 15, "SU3"), ("A_b", 3, 15, "JU1")]
    parts = build_attendance_post(rows, {"wei yin": "M"}, datetime(2026, 12, 1, 9, 5))
    text = "\n".join(parts)
    assert "December 2026" in text and "15 trainings" in text
    assert "🟢 <b> 80%</b>  (SU3) Wei Yin  (12/15)" in text
    assert "🔴 <b> 20%</b>  (JU1) A_b  (3/15)" in text


def test_attendance_post_without_polls():
    parts = build_attendance_post([("A", 0, 0, "")], {}, datetime(2026, 12, 1))
    assert len(parts) == 1 and "No trainings" in parts[0]


# --- OTHERS topics on the shared timeline ---

from handlers.timeline_handlers import normalize_date_cell, others_to_records


def test_others_rows_skip_header_and_blank():
    vals = [["THREAD ID", "EVENT NAME", "EVENT DATE | TIME"], ["9", "Bonding"], [], ["x", "bad"]]
    recs = others_to_records(vals)
    assert len(recs) == 1 and recs[0]["_KIND"] == "OTHERS" and recs[0]["PERF DATE | TIME"] == ""


def test_timeline_mixes_perf_and_others_by_date_with_icons():
    perf = [row(1, "Gala", "20 Nov 2026"), row(2, "TBD Show", "TBD")]
    others = [["THREAD ID", "EVENT NAME", "EVENT DATE | TIME"],
              ["10", "Bonding Night", "12 Nov 2026  7:00 PM"],
              ["11", "Old Picnic", "01 Nov 2026"],      # past → dropped
              ["12", "Jam Chat", ""]]                   # undated → after PERF TBD
    text, markup = build_timeline(perf, -1001234, datetime(2026, 11, 8, 9, 0), others)
    labels = [r[0].text for r in markup.inline_keyboard]
    assert labels == ["☕ Bonding Night · 12 Nov", "🎭 Gala · 20 Nov", "🎭 TBD Show", "☕ Jam Chat"]
    assert "Old Picnic" not in text and "NTUFD TIMELINE" in text
    assert "☕ <b>Jam Chat</b>" in text
    # An undated OTHERS shows no "Date TBD" line (only PERF does).
    jam = text.split("Jam Chat")[1].split("\n\n")[0]
    assert "TBD" not in jam


def test_hand_typed_others_dates():
    today = date(2026, 11, 28)
    assert normalize_date_cell("15 Nov", today) == "15 Nov 2026"        # 13 days ago
    assert normalize_date_cell("15 Dec", today) == "15 Dec 2026"
    assert normalize_date_cell("5 Jan", today) == "05 Jan 2027"         # nearest year
    assert normalize_date_cell("15 December, 7pm", today) == "15 Dec 2026  7pm"
    assert normalize_date_cell("15 Dec 10pm", today) == "15 Dec 2026  10pm"   # 10 is not a year
    assert normalize_date_cell("15/12", today) == "15 Dec 2026"
    assert normalize_date_cell("15/12/27", today) == "15 Dec 2027"
    assert normalize_date_cell("15 Nov 2026  7:00 PM", today) == "15 Nov 2026  7:00 PM"
    assert normalize_date_cell("", today) == ""
    assert normalize_date_cell("sometime", today) == "sometime"
    assert normalize_date_cell("31 Feb", today) == "31 Feb"             # invalid → left alone


def test_yearless_others_date_on_timeline():
    others = [["10", "Cycling", "15 Nov"], ["11", "Mount KK", "15 Dec"]]
    text, markup = build_timeline([], -1001, datetime(2026, 11, 28, 9, 0), others)
    labels = [r[0].text for r in markup.inline_keyboard]
    assert labels == ["☕ Mount KK · 15 Dec"]                        # 15 Nov already passed


def test_full_schedule_collapses_rehearsals_and_extra_shows():
    r = row(1, "Gala", "01 Dec 2026  8:00 PM\n02 Dec 2026  8:00 PM")
    r["REHEARSAL DATE | TIME"] = "05 Nov 2026\n28 Nov 2026  2:00 PM"   # first one is past
    text, _ = build_timeline([r], -1001, datetime(2026, 11, 8, 9, 0))
    card = text.split("<blockquote expandable>")[1].split("</blockquote>")[0]
    assert card.splitlines()[0] == "🎭 <b>Gala</b> · 1 Dec"
    assert card.splitlines()[1].startswith("🗓 Tue 1 Dec · 8:00 PM  <i>(in ")
    assert "━━ <b>DECEMBER 2026</b> ━━" in text
    # Every show date up top (countdown on the next one only), then the
    # location, and the rehearsals last — behind the collapse.
    assert card.splitlines()[1:] == ["🗓 Tue 1 Dec · 8:00 PM  <i>(in 23 days)</i>",
                                     "🗓 Wed 2 Dec · 8:00 PM",
                                     "📍 Hall",
                                     "🥁 Rehearsal · Sat 28 Nov · 2:00 PM"]
    assert "5 Nov" not in card and "🎭 Show" not in card


def test_single_date_event_card_has_no_schedule():
    text, _ = build_timeline([row(1, "Solo", "01 Dec 2026")], -1001, datetime(2026, 11, 8))
    card = text.split("<blockquote expandable>")[1].split("</blockquote>")[0]
    assert "Rehearsal" not in card and "Show ·" not in card and "📍 Hall" in card


def test_tbd_show_with_upcoming_rehearsal_gets_schedule():
    r = row(1, "Later", "TBD")
    r["REHEARSAL DATE | TIME"] = "20 Nov 2026"
    text, _ = build_timeline([r], -1001, datetime(2026, 11, 8))
    assert "━━ <b>DATE TBD</b> ━━" in text and "🥁 Rehearsal · Fri 20 Nov" in text


def test_timeline_shrinks_to_fit_telegram_limit():
    rows = []
    for i in range(25):
        r = row(i + 1, f"Event {i} " + "x" * 30, "\n".join(f"{d:02d} Dec 2026  8:00 PM" for d in range(1, 11)))
        r["REHEARSAL DATE | TIME"] = "\n".join(f"{d:02d} Nov 2026  2:00 PM" for d in range(10, 20))
        rows.append(r)
    text, markup = build_timeline(rows, -1001, datetime(2026, 11, 8))
    assert len(text) <= 4000 and "more further out" in text
    assert text.count("<blockquote") == text.count("</blockquote>") == len(markup.inline_keyboard)


def test_month_headers_group_events():
    rows = [row(1, "A", "04 Dec 2026"), row(2, "B", "15 Dec 2026"), row(3, "C", "01 Jan 2027"),
            row(4, "D", "TBD")]
    text, _ = build_timeline(rows, -1001, datetime(2026, 11, 28))
    heads = [ln for ln in text.splitlines() if ln.startswith("━━")]
    assert heads == ["━━ <b>DECEMBER 2026</b> ━━", "━━ <b>JANUARY 2027</b> ━━", "━━ <b>DATE TBD</b> ━━"]
