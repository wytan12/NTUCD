import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from handlers import admin_handlers as ah, private_handlers as ph

TODAY = date(2026, 12, 25)


def row(tid, name, perf, status=""):
    return {"THREAD ID": tid, "EVENT NAME": name, "PERF DATE | TIME": perf, "STATUS": status}


RECORDS = [
    row(1, "Old", "04 Aug 2026  2:00 PM", "ACCEPTED"),
    row(2, "Mining", "TBD"),
    row(3, "Chingay", "20 Dec 2026\n19 Feb 2027"),
    row(4, "Dorsett", "12 Feb 2027 10:00 AM", "ACCEPTED"),
    row(5, "NIE", "03 Feb 2027", "REJECTED"),
    row(6, "Today", "25 Dec 2026"),
]


def labels(closed=False, records=RECORDS):
    _, markup = ph._modify_list_view(records, TODAY, closed)
    return [r[0].text for r in markup.inline_keyboard]


def test_main_list_is_upcoming_only_soonest_first():
    assert labels() == [
        "⚙️ 25 Dec · Today", "⚙️ 12 Feb 2027 · Dorsett", "⚙️ 19 Feb 2027 · Chingay", "⚙️ TBD · Mining", "📁 Past & Rejected (2)", "🦅 Exit to Cockpit"]


def test_closed_list_keeps_past_and_rejected_reachable():
    assert labels(closed=True) == [
        "⚙️ 3 Feb 2027 · NIE", "⚙️ 4 Aug · Old", "🔙 Back to Upcoming", "🦅 Exit to Cockpit"]


def test_no_closed_button_when_nothing_is_closed():
    assert labels(records=[RECORDS[1]]) == ["⚙️ TBD · Mining", "🦅 Exit to Cockpit"]


def _navigate(target, main_admin):
    query = AsyncMock()
    query.data = f"DASH_VIEW|{target}"
    query.message.message_id = 1
    ctx = SimpleNamespace(user_data={"master_dash_id": 1}, bot=AsyncMock())
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1),
                             effective_chat=SimpleNamespace(id=1))
    with patch.object(ph, "is_main_admin", return_value=main_admin), \
         patch.object(ph, "get_cached_records", return_value=RECORDS):
        asyncio.run(ph.handle_dashboard_navigation(update, ctx))
    return query, ctx


def test_closed_view_opens_for_main_admins_only():
    query, ctx = _navigate("LAUNCH_MODIFY_CLOSED", True)
    assert "Past & Rejected" in query.edit_message_text.call_args.args[0]
    assert ctx.user_data["modify_list_closed"] is True
    query, _ = _navigate("LAUNCH_MODIFY_CLOSED", False)
    query.edit_message_text.assert_not_called()


def _open(target, main_admin=True):
    """Navigate to a Reminders / Broadcast view → (text, [(label, callback)])."""
    sheet = MagicMock()
    sheet.get_all_records.return_value = RECORDS
    with patch("services.google_sheets.get_cached_records", return_value=RECORDS), \
         patch("services.google_sheets.get_cached_values", return_value=[["THREAD ID"], ["9", "Bonding"]]), \
         patch.object(ah, "get_gspread_sheet", return_value=sheet), \
         patch.object(ah, "datetime", FixedNow):
        query, _ = _navigate(target, main_admin)
    if not query.edit_message_text.called:
        return None
    call = query.edit_message_text.call_args
    return call.args[0], [(r[0].text, r[0].callback_data) for r in call.kwargs["reply_markup"].inline_keyboard]


class FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 25, 12, tzinfo=tz)


UPCOMING_IDS = ["6", "4", "3", "2"]


def test_reminders_list():
    _, rows = _open("LAUNCH_REMIND")
    assert [cb for _, cb in rows] == [f"MANUAL_REMIND_TID|{t}" for t in UPCOMING_IDS] + [
        "DASH_VIEW|LAUNCH_REMIND_CLOSED", "DASH_VIEW|HOME"]
    assert rows[0][0] == "📢 Remind: 25 Dec · Today"
    text, rows = _open("LAUNCH_REMIND_CLOSED")
    assert "can't be sent" in text
    assert [cb for _, cb in rows] == ["MANUAL_REMIND_TID|5", "MANUAL_REMIND_TID|1",
                                      "DASH_VIEW|LAUNCH_REMIND", "DASH_VIEW|HOME"]
    assert _open("LAUNCH_REMIND_CLOSED", main_admin=False) is None


def test_broadcast_list_open_to_secondary_admins():
    _, rows = _open("LAUNCH_ANNOUNCE", main_admin=False)
    assert [cb for _, cb in rows] == ["ANNOUNCE_TARGET|0"] + [
        f"ANNOUNCE_TARGET|{t}" for t in UPCOMING_IDS] + [
        "ANNOUNCE_TARGET|9", "DASH_VIEW|LAUNCH_ANNOUNCE_CLOSED", "DASH_VIEW|HOME"]
    assert [label for label, _ in rows][:2] + [rows[5][0]] == [
        "💬 Post to: General Chat (Main Channel)", "📣 Post to: 25 Dec · Today", "☕ Post to: Bonding (9)"]
    _, rows = _open("LAUNCH_ANNOUNCE_CLOSED", main_admin=False)
    assert [cb for _, cb in rows] == ["ANNOUNCE_TARGET|5", "ANNOUNCE_TARGET|1",
                                      "DASH_VIEW|LAUNCH_ANNOUNCE", "DASH_VIEW|HOME"]


def _dispatch(handler, callback, portal):
    sheet = MagicMock()
    sheet.get_all_records.return_value = RECORDS
    query = AsyncMock()
    query.data = callback
    ctx = SimpleNamespace(user_data={}, bot=AsyncMock())
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1))
    with patch.object(ah, "get_gspread_sheet", return_value=sheet), \
         patch.object(ah, portal, AsyncMock()) as blocked, patch.object(ah, "datetime", FixedNow):
        asyncio.run(handler(update, ctx))
    return blocked, ctx


def test_multi_date_show_is_not_over_after_its_first_date():
    remind = (ah.execute_manual_remind_dispatch, "initiate_remind_portal_via_dm")
    announce = (ah.execute_manual_announcement_dispatch, "initiate_announce_portal_via_dm")
    blocked, ctx = _dispatch(remind[0], "MANUAL_REMIND_TID|3", remind[1])
    blocked.assert_not_called()
    assert ctx.user_data["remind_escrow_tid"] == 3
    blocked, ctx = _dispatch(announce[0], "ANNOUNCE_TARGET|3", announce[1])
    blocked.assert_not_called()
    assert ctx.user_data["announcement_target_tid"] == 3
    # Finished and rejected ones still are blocked.
    for tid in (1, 5):
        assert "Blocked" in _dispatch(remind[0], f"MANUAL_REMIND_TID|{tid}", remind[1])[0].call_args.kwargs["success_banner"]
        assert "Blocked" in _dispatch(announce[0], f"ANNOUNCE_TARGET|{tid}", announce[1])[0].call_args.kwargs["success_banner"]


def test_checklist_counts_down_to_the_next_show():
    with patch.object(ah, "datetime", FixedNow):
        assert ah._next_date_object("20 Dec 2026\n19 Feb 2027").date() == date(2027, 2, 19)
        assert ah._next_date_object("TBD") is None


def test_ledger_shows_stage_size_only_when_set():
    records = [{**row(1, "Gala", "12 Feb 2027", "ACCEPTED"), "STAGE SIZE": "10m_x 8m"},
               {**row(2, "Skipped", "TBD"), "STAGE SIZE": "-"}, row(3, "Blank", "TBD")]
    with patch.object(ph, "get_all_perf_performers", return_value={"1": ["Ann"]}), \
         patch(f"{__name__}.RECORDS", records):
        query, _ = _navigate("LEDGER", False)
    text = query.edit_message_text.call_args.args[0]
    assert "✅ *Gala*\n    📅 12 Feb 2027\n    📐 10m\\_x 8m\n    👤 (1) _Ann_" in text
    assert text.count("📐") == 1
