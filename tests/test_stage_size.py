import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import SHEET_COLUMNS
from handlers import admin_handlers as ah, modify_handlers as mh, private_handlers as ph
from handlers.conversation_handlers import build_performance_summary
from utils.constants import PERF_LOCATION, PERF_OTHER_INFO, PERF_STAGE_SIZE


def summary(stage):
    return build_performance_summary("E", "-", "TBD", "Hall", "-", stage)


def test_summary_shows_stage_size_only_when_filled():
    assert "10m x 8m" in summary("10m x 8m")
    assert "• 10\n" in summary(10)  # Sheets hands back bare numbers as int
    assert "Stage Size" not in summary("-") and "Stage Size" not in summary("")


def _context(**user_data):
    return SimpleNamespace(
        user_data={"master_dash_id": 1, **user_data},
        bot=AsyncMock(), application=SimpleNamespace(bot_data={}))


def _click(ctx, data):
    query = AsyncMock()
    query.data = data
    query.message.message_id = 1
    update = SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=1),
                             effective_user=SimpleNamespace(id=1))
    with patch.object(ph, "is_main_admin", return_value=True):
        asyncio.run(ph.handle_confirm_new_perf(update, ctx))
    return query


def _type(ctx, text):
    message = AsyncMock()
    message.text = text
    update = SimpleNamespace(message=message, callback_query=None,
                             effective_message=message,
                             effective_chat=SimpleNamespace(id=1, type="private"),
                             effective_user=SimpleNamespace(id=1, username="x", full_name="x"))
    with patch("services.google_sheets.is_dashboard_admin", return_value=True):
        asyncio.run(ph.handle_private_command(update, ctx))


def test_wizard_location_then_stage_then_other_info():
    ctx = _context(dm_state=PERF_LOCATION, temp_event_name="E", temp_perf_date="TBD")
    _type(ctx, "Hall")
    assert ctx.user_data["dm_state"] == PERF_STAGE_SIZE
    _type(ctx, "10m*8m")
    assert ctx.user_data["temp_stage_size"] == "10mx8m"
    assert ctx.user_data["dm_state"] == PERF_OTHER_INFO
    _type(ctx, "info")
    assert ctx.user_data["in_summary_mode"]
    _click(ctx, "PERF_RESET|temp_stage_size")
    assert ctx.user_data["dm_state"] == PERF_STAGE_SIZE
    _click(ctx, "SKIP_PERF_FIELD|stage_size")
    assert ctx.user_data["temp_stage_size"] == "-" and ctx.user_data["dm_state"] is None


STAGE_LAST = [c for c in SHEET_COLUMNS if c != "STAGE SIZE"] + ["STAGE SIZE"]


def _create(header):
    ctx = _context(temp_event_type="EXT", temp_event_name="E", temp_perf_date="TBD",
                   temp_location="Hall", temp_stage_size="10m x 8m", temp_other_info="info")
    sheet = MagicMock()
    sheet.row_values.return_value = header
    with patch.object(ph, "get_gspread_sheet", return_value=sheet), \
         patch.object(ph, "publish_performance_summary", AsyncMock()) as publish, \
         patch("handlers.timeline_handlers.refresh_timeline_soon"):
        _click(ctx, "CONFIRM_NEW_PERF")
    return ctx, sheet, publish


@pytest.mark.parametrize("header", [SHEET_COLUMNS, STAGE_LAST])
def test_created_row_follows_the_sheet_order(header):
    _, sheet, publish = _create(header)
    named = dict(zip(header, sheet.append_row.call_args.args[0], strict=True))
    assert (named["LOCATION"], named["OTHER INFO"], named["STATUS"], named["STAGE SIZE"]) == \
        ("Hall", "info", "", "10m x 8m")
    assert publish.call_args.kwargs["stage_size"] == "10m x 8m"


def test_missing_column_stops_before_a_topic_is_created():
    ctx, sheet, _ = _create([c for c in SHEET_COLUMNS if c != "STAGE SIZE"])
    ctx.bot.create_forum_topic.assert_not_called()
    sheet.append_row.assert_not_called()


@pytest.mark.parametrize("header", [SHEET_COLUMNS, STAGE_LAST])
def test_edit_save_writes_under_the_right_headers(header):
    edits = {"STAGE SIZE": "6m x 6m", "STATUS": "ACCEPTED", "REMUNERATION": "$1"}
    ctx = _context(modify_pending_edits={"7": dict(edits)})
    sheet = MagicMock()
    sheet.row_values.return_value = header
    sheet.get_all_records.return_value = [{**dict.fromkeys(header, ""), "THREAD ID": 7}]
    query = AsyncMock()
    query.data = "MODIFY|PUBLISH_SUMMARY|7"
    with patch.object(mh, "get_gspread_sheet", return_value=sheet), \
         patch.object(mh, "get_cached_records", return_value=sheet.get_all_records.return_value), \
         patch.object(ph, "get_cached_records", return_value=sheet.get_all_records.return_value), \
         patch("handlers.timeline_handlers.refresh_timeline_soon"):
        asyncio.run(mh.get_modify_field_callback(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1)), ctx))
    cells = {header[c.args[1] - 1]: c.args[2] for c in sheet.update_cell.call_args_list}
    # The re-published summary also stores its new message id.
    assert set(cells) == set(edits) | {"SUMMARY MSG ID"}
    assert {k: cells[k] for k in edits} == edits
    # The success banner lands on top of the shared event list.
    shown = query.edit_message_text.call_args.args[0]
    assert "✅" in shown and "Performance Modification Portal" in shown


@pytest.mark.parametrize("header", [SHEET_COLUMNS, STAGE_LAST])
def test_remind_approval_sets_status(header):
    ctx = _context(remind_escrow_tid=7, remind_escrow_row=2)
    sheet = MagicMock()
    record = {**dict.fromkeys(header, ""), "EVENT NAME": "Gala", "LOCATION": "Hall",
              "PERF DATE | TIME": "12 Feb 2027"}
    sheet.row_values.side_effect = lambda n: header if n == 1 else list(record.values())
    query = AsyncMock()
    query.data = "REMIND_ESCROW_CONFIRM|YES"
    with patch.object(ah, "get_gspread_sheet", return_value=sheet), \
         patch.object(ah, "initiate_remind_portal_via_dm", AsyncMock()), \
         patch("handlers.timeline_handlers.refresh_timeline_soon"):
        asyncio.run(ah.handle_remind_escrow_callback(
            SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1)), ctx))
    row, col, value = sheet.update_cell.call_args.args
    assert (row, header[col - 1], value) == (2, "STATUS", "ACCEPTED")
    assert "Hall" in ctx.bot.send_message.call_args.kwargs["text"]
