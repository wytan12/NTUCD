import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import SHEET_COLUMNS
from handlers import admin_handlers as ah, modify_handlers as mh, private_handlers as ph
from utils.constants import PERF_LOCATION, PERF_OTHER_INFO, PERF_STAGE_SIZE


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
    public, internal = ctx.bot.edit_message_text.call_args.kwargs["text"].split("Internal Registry")
    assert "10mx8m" in internal and "10mx8m" not in public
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
    assert "stage_size" not in publish.call_args.kwargs


def test_missing_column_stops_before_a_topic_is_created():
    ctx, sheet, _ = _create([c for c in SHEET_COLUMNS if c != "STAGE SIZE"])
    ctx.bot.create_forum_topic.assert_not_called()
    sheet.append_row.assert_not_called()


def _save(edits, header=SHEET_COLUMNS, **fields):
    ctx = _context(modify_pending_edits={"7": dict(edits)})
    sheet = MagicMock()
    sheet.row_values.return_value = header
    sheet.get_all_records.return_value = [{**dict.fromkeys(header, ""), "THREAD ID": 7, **fields}]
    query = AsyncMock()
    query.data = "MODIFY|PUBLISH_SUMMARY|7"
    with patch.object(mh, "get_gspread_sheet", return_value=sheet), \
         patch.object(mh, "get_cached_records", return_value=sheet.get_all_records.return_value), \
         patch.object(ph, "get_cached_records", return_value=sheet.get_all_records.return_value), \
         patch("handlers.timeline_handlers.refresh_timeline_soon"):
        asyncio.run(mh.get_modify_field_callback(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1)), ctx))
    cells = {header[c.args[1] - 1]: c.args[2] for c in sheet.update_cell.call_args_list}
    return ctx.bot, cells, query.edit_message_text.call_args.args[0]


@pytest.mark.parametrize("header", [SHEET_COLUMNS, STAGE_LAST])
def test_edit_save_writes_under_the_right_headers(header):
    edits = {"STAGE SIZE": "6m x 6m", "LOCATION": "Hall", "STATUS": "ACCEPTED", "REMUNERATION": "$1"}
    bot, cells, shown = _save(edits, header)
    # LOCATION re-publishes the summary, which stores its new message id too.
    bot.send_message.assert_called_once()
    assert set(cells) == set(edits) | {"SUMMARY MSG ID"}
    assert {k: cells[k] for k in edits} == edits
    # The success banner lands on top of the shared event list.
    assert "✅" in shown and "Performance Modification Portal" in shown


def test_stage_size_edit_never_touches_the_topic():
    bot, cells, shown = _save({"STAGE SIZE": "6m x 6m"}, **{"SUMMARY MSG ID": 55})
    assert cells == {"STAGE SIZE": "6m x 6m"}
    assert not bot.method_calls
    assert "Internal registry updated" in shown


def test_stage_size_is_not_in_a_reposted_summary():
    bot, _, _ = _save({"LOCATION": "Hall"}, **{"STAGE SIZE": "6m x 6m"})
    text = bot.send_message.call_args.kwargs["text"]
    assert "Hall" in text and "6m" not in text


@pytest.mark.parametrize("value, expected", [("", "—"), ("-", "—"), ("6m_x 6m", "6m\\_x 6m"), (10, "10")])
def test_edit_screen_shows_stage_size_under_internal_registry(value, expected):
    ctx = _context()
    query = AsyncMock()
    row = {**dict.fromkeys(SHEET_COLUMNS, ""), "THREAD ID": 7, "STAGE SIZE": value}
    with patch.object(mh, "get_cached_records", return_value=[row]):
        asyncio.run(mh.initiate_modify_via_dm(
            SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1)), ctx, 7, True))
    public, internal = query.edit_message_text.call_args.args[0].split("Internal Registry")
    assert "Stage Size" not in public
    assert f"📐 *Stage Size:* {expected}\n" in internal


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
