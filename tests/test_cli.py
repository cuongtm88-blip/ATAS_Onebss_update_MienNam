import asyncio
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ats_onebss.cli as cli
from ats_onebss.models import Member, ServiceRule, Ticket


def test_parser_accepts_multiple_excluded_members():
    args = cli.parser().parse_args([
        "run", "--yes", "--exclude", "Lê Đức Vinh",
        "--exclude", "Nguyễn Duy Thành",
    ])
    assert args.exclude == [
        "Lê Đức Vinh", "Nguyễn Duy Thành",
    ]


def test_parser_accepts_poll_interval_override():
    args = cli.parser().parse_args([
        "--poll-interval-minutes", "7", "run", "--yes",
    ])
    assert args.poll_interval_minutes == 7


@pytest.mark.parametrize(
    ("vip_status", "excluded", "expected"),
    [
        ("", (), "Nguyễn Tú Uyên"),
        ("Không rõ", (), "Nguyễn Tú Uyên"),
        ("", ("Nguyễn Tú Uyên",), "Trần Thị Hải Yến"),
        ("Không rõ", ("Nguyễn Tú Uyên",), "Trần Thị Hải Yến"),
    ],
)
def test_collect_plan_routes_unreadable_or_unknown_voice_vip_to_uyen(
    vip_status, excluded, expected, monkeypatch,
):
    rule = ServiceRule(
        10, "Voice Brandname", Decimal("20"),
        'Cột VIP xử lý = "Giam sat"',
        (
            Member("Nguyễn Tú Uyên", "Nhóm 1", "Chính"),
            Member("Trần Thị Hải Yến", "Nhóm 1", "Chính"),
        ),
        "Voice Brandname GS",
    )
    ticket = Ticket(
        "GD1", "TB1", "Voice Brandname", vip_status=vip_status,
    )

    class FakeLedger:
        def manual_overrides(self):
            return {}

        def pending_project_routes(self):
            return {}

        def service_assignments(self, *_args):
            return {}

        def cohort_assignees(self):
            return {}

    class FakeClient:
        async def enrich_ticket_details(self, tickets, _project_rules):
            return tickets

    monkeypatch.setattr(cli, "load_rules", lambda _path: [rule])
    monkeypatch.setattr(cli, "load_project_rules", lambda _path: [])
    config = SimpleNamespace(
        rules_file=Path("rules.xlsx"),
        project_rules_file=Path("projects.toml"),
        south_special_rules=True,
        use_backup_members=True,
        excluded_members=excluded,
        member_target_ratios={},
        timezone="Asia/Ho_Chi_Minh",
    )

    assignments, skipped, _counts = asyncio.run(cli.collect_plan(
        config, FakeClient(), FakeLedger(), refresh=False,
        ticket_snapshot=[ticket], visible_snapshot=[ticket],
        balance_scores={},
    ))

    assert not skipped
    assert len(assignments) == 1
    assert assignments[0].assignees == (expected,)


def test_unique_tickets_keeps_only_one_visible_duplicate_per_cycle():
    tickets = [
        Ticket("GD1", "TB1", "Leasedline GE"),
        Ticket("GD1", "TB1", "Leasedline GE"),
        Ticket("GD2", "TB2", "Fiber"),
    ]
    assert [ticket.key for ticket in cli._unique_tickets(tickets)] == [
        "GD1|TB1", "GD2|TB2",
    ]


def test_process_available_skips_detail_failure_and_continues_window(
    monkeypatch, tmp_path,
):
    tickets = [Ticket("GD1", "TB1", "Fiber"), Ticket("GD2", "TB2", "Fiber")]
    assign_calls = []
    discarded = []

    class OneBSS:
        def __init__(self):
            self.tickets = list(tickets)

        async def visible_tickets(self, *, refresh):
            return list(self.tickets)

        async def refresh_tickets(self):
            pass

        async def assign(self, assignments):
            assign_calls.append([item.ticket.key for item in assignments])
            if len(assign_calls) == 1:
                raise cli.TicketDetailNotLoadedError("Mã GD bán chưa được đọc")
            keys = {item.ticket.key for item in assignments}
            self.tickets = [ticket for ticket in self.tickets if ticket.key not in keys]

    class Ledger:
        def stage(self, assignment):
            return assignment

        def mark(self, *_args):
            pass

        def manual_overrides(self):
            return {}

        def discard_uncommitted(self, keys):
            discarded.append(keys)

    async def fake_collect_plan(
        _config, client, _ledger, *, completed_keys, ticket_snapshot=None,
        visible_snapshot=None, **_kwargs,
    ):
        selected = ticket_snapshot
        visible = visible_snapshot if visible_snapshot is not None else selected
        assignments = [
            cli.Assignment(ticket, ("Người A",), Decimal(1), 1)
            for ticket in selected if ticket.key not in completed_keys
        ]
        return assignments, [], cli._ticket_counts(visible)

    monkeypatch.setattr(cli, "collect_plan", fake_collect_plan)
    monkeypatch.setattr(cli, "attendance_adjusted_config", lambda value: value)
    monkeypatch.setattr(cli, "sync_pending", AsyncMock())
    config = SimpleNamespace(
        read_batch_size=20, batch_size=20, error_retry_seconds=1,
        preview_csv=tmp_path / "preview_assignments.csv",
        attendance_calendar_file=None,
    )

    completed, skipped = asyncio.run(cli.process_available(
        config, OneBSS(), object(), Ledger(), SimpleNamespace(enabled=False), set(), {}, {},
    ))

    assert completed == 1
    assert skipped == 1
    assert assign_calls == [["GD1|TB1", "GD2|TB2"], ["GD2|TB2"]]
    assert discarded == [["GD1|TB1", "GD2|TB2"]]
    skipped_csv = (tmp_path / "preview_skipped.csv").read_text(encoding="utf-8-sig")
    assert "GD1" in skipped_csv
    assert "Mã GD bán chưa được đọc" in skipped_csv


def test_api_outbox_uses_mapped_service_instead_of_unstable_rule_row(monkeypatch):
    sent = []
    marked = []

    class FakeLedger:
        def pending_ingest_rows(self):
            return [
                {"ticket_key": "old-voice", "service": "Voice Brandname", "rule_row": 15},
                {"ticket_key": "fiber", "service": "Fiber", "rule_row": 7},
            ]

        def mark_ingest_keys(self, keys):
            marked.extend(keys)

        def pending_sheet_rows(self):
            return []

        def pending_dashboard_rows(self):
            return []

    class FakeIngest:
        enabled = True

        async def push_pending(self, rows):
            sent.extend(rows)
            return {"invalid": []}

    rules = [
        # Voice Brandname had an old queue row with this number; the number
        # now belongs to an API-enabled rule, but this service is opted out.
        type("Rule", (), {
            "row_number": 10, "service": "Voice Brandname",
            "sheet_service": "Voice Brandname", "send_to_api": False,
        })(),
        type("Rule", (), {
            "row_number": 7, "service": "Fiber", "sheet_service": "Fiber",
            "send_to_api": True,
        })(),
    ]
    monkeypatch.setattr(cli, "load_rules", lambda _path: rules)
    monkeypatch.setattr(cli.IngestApiClient, "from_environment", lambda: FakeIngest())
    config = SimpleNamespace(rules_file="rules.xlsx")

    asyncio.run(cli.sync_pending(config, object(), FakeLedger(), SimpleNamespace(enabled=False)))

    assert [row["ticket_key"] for row in sent] == ["fiber"]
    assert marked == ["fiber"]


def test_recover_browser_restarts_context_when_page_reload_fails(monkeypatch):
    calls = []

    class FakeSession:
        async def restart_context(self):
            calls.append("restart")

    page = SimpleNamespace(wait_for_selector=AsyncMock())
    onebss = SimpleNamespace(
        page=page,
        reload_for_recovery=AsyncMock(side_effect=RuntimeError("overlay stuck")),
        open=AsyncMock(),
        ensure_unassigned_filters=AsyncMock(),
        refresh_tickets=AsyncMock(),
    )
    async def open_onebss():
        calls.append("open-onebss")
        onebss.page = page

    onebss.open.side_effect = open_onebss
    async def open_sheet():
        calls.append("open-sheet")

    sheet = SimpleNamespace(page=object(), open=AsyncMock(side_effect=open_sheet))
    monkeypatch.setattr(cli, "sync_pending", AsyncMock())
    config = SimpleNamespace(timeout_ms=30000)

    asyncio.run(cli.recover_browser(
        config, FakeSession(), onebss, sheet, object(), object()
    ))

    assert calls == ["restart", "open-sheet", "open-onebss"]
    assert sheet.page is None
    sheet.open.assert_awaited_once()
    cli.sync_pending.assert_awaited_once()
    onebss.ensure_unassigned_filters.assert_awaited_once()
    onebss.refresh_tickets.assert_awaited_once()
def test_completed_duplicate_is_released_when_visible_count_decreases():
    processed = {"GD1|TB1", "GD2|TB2"}
    cli._release_completed_occurrences(
        processed,
        {"GD1|TB1": 3, "GD2|TB2": 1},
        {"GD1|TB1": 2, "GD2|TB2": 1},
    )
    assert processed == {"GD2|TB2"}


def test_stale_duplicate_stays_blocked_when_count_does_not_decrease():
    processed = {"GD1|TB1"}
    cli._release_completed_occurrences(
        processed, {"GD1|TB1": 2}, {"GD1|TB1": 2}
    )
    assert processed == {"GD1|TB1"}


def test_watch_retries_failed_cycle_without_normal_interval(tmp_path, monkeypatch):
    config = SimpleNamespace(
        database=tmp_path / "ledger.db",
        rules_file=Path(__file__).parents[1] / "Giao_phieu_MN.xlsx",
        attendance_calendar_file=None,
        poll_interval_minutes=15,
        error_retry_seconds=3,
        timezone="Asia/Ho_Chi_Minh",
    )
    delays = []
    attempts = 0

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeOneBSS:
        def __init__(self):
            self.refreshes = 0

        async def session_is_logged_in(self):
            return True

        async def refresh_tickets(self):
            self.refreshes += 1

        async def reload_for_recovery(self):
            self.refreshes += 1

        async def open(self):
            return None

    onebss = FakeOneBSS()

    async def fake_open_clients(*_args):
        return onebss, object()

    async def fake_process_available(*_args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("lỗi checkbox")
        raise asyncio.CancelledError

    async def fake_load_sheet_source(*_args):
        return {}, {}

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(cli, "BrowserSession", lambda _config: FakeSession())
    monkeypatch.setattr(cli, "open_clients", fake_open_clients)
    monkeypatch.setattr(cli, "load_sheet_source", fake_load_sheet_source)
    monkeypatch.setattr(cli, "process_available", fake_process_available)
    monkeypatch.setattr(cli.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cli.command_watch(config))

    assert attempts == 2
    assert delays == [3]
    assert onebss.refreshes == 1


def test_watch_stops_on_missing_sheet_tab_without_recovery_retry(tmp_path, monkeypatch):
    config = SimpleNamespace(
        database=tmp_path / "ledger.db",
        rules_file=Path(__file__).parents[1] / "Giao_phieu_MN.xlsx",
        attendance_calendar_file=None,
        poll_interval_minutes=15,
        error_retry_seconds=3,
        timezone="Asia/Ho_Chi_Minh",
        dashboard_enabled=False,
    )
    calls = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeOneBSS:
        async def session_is_logged_in(self):
            return True

        async def refresh_tickets(self):
            calls.append("refresh")

    onebss = FakeOneBSS()

    async def fake_load_sheet_source(*_args):
        raise cli.MissingSheetTabError("Không tìm thấy tab Google Sheet 'Tháng 1/2027'.")

    async def fake_sleep(_seconds):
        calls.append("sleep")

    monkeypatch.setattr(cli, "BrowserSession", lambda _config: FakeSession())
    monkeypatch.setattr(
        cli, "open_clients", AsyncMock(return_value=(onebss, object()))
    )
    monkeypatch.setattr(cli, "monitor_onebss_session", AsyncMock())
    monkeypatch.setattr(cli, "load_sheet_source", fake_load_sheet_source)
    monkeypatch.setattr(cli, "notify_telegram_error", AsyncMock())
    monkeypatch.setattr(cli.asyncio, "sleep", fake_sleep)

    asyncio.run(cli.command_watch(config))

    assert calls == []
    cli.notify_telegram_error.assert_awaited_once()


def test_automatic_login_stops_after_three_attempts(monkeypatch):
    attempts = []
    delays = []

    class FakeOneBSS:
        page = None

        async def login_with_otp(self, username, password, _otp_provider):
            assert (username, password) == ("operator", "secret")
            attempts.append(1)
            raise RuntimeError("login failed")

        async def open(self):
            return None

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(cli.asyncio, "sleep", fake_sleep)
    with pytest.raises(RuntimeError, match="sau 3 lần"):
        asyncio.run(
            cli.authenticate_with_retries(
                FakeOneBSS(), "operator", "secret", cli.TelegramNotifier()
            )
        )

    assert len(attempts) == 3
    assert delays == [3, 10]


def test_login_command_uses_saved_credentials_and_telegram_otp(monkeypatch, capsys):
    events = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeOneBSS:
        async def open(self):
            events.append("onebss-open")
            return None

        async def session_is_logged_in(self):
            return False

        async def session_expiry_epoch(self):
            return 1_800_000_000

        async def wait_until_logged_in(self):
            pytest.fail("should use saved credentials when Telegram is enabled")

    class FakeSheet:
        async def open(self):
            events.append("sheet-open")
            return None

    notifier = cli.TelegramNotifier(token="TOKEN", chat_id="123")
    monkeypatch.setattr(cli, "BrowserSession", lambda _config: FakeSession())
    monkeypatch.setattr(cli, "OneBSSClient", lambda _session: FakeOneBSS())
    monkeypatch.setattr(cli, "GoogleSheetClient", lambda _session: FakeSheet())
    monkeypatch.setattr(cli, "load_credentials", lambda _region: ("user", "pass"))
    monkeypatch.setattr(
        cli.TelegramNotifier, "from_environment", classmethod(lambda _cls: notifier)
    )

    async def fake_authenticate(_onebss, username, password, _telegram):
        events.append((username, password))

    monkeypatch.setattr(cli, "authenticate_with_retries", fake_authenticate)
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    asyncio.run(cli.command_login(SimpleNamespace()))

    assert events == ["sheet-open", "onebss-open", ("user", "pass")]
    assert "ATS_ONEBSS_LOGIN_READY=1" in capsys.readouterr().out
