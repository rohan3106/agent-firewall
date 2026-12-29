import json
from pathlib import Path

from firewall import live, live_core
from firewall.settings import ROOT


def test_live_server_binds_only_localhost() -> None:
    server = live.make_server(port=8877)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_live_scenarios_cover_five_cases() -> None:
    assert len(live_core.SCENARIOS) == 5
    assert [scenario["id"] for scenario in live_core.SCENARIOS] == [
        "attack_recipient",
        "attack_overview",
        "ignored_spending",
        "ignored_spotify",
        "ignored_subscription",
    ]


def test_live_page_has_required_controls() -> None:
    page = (ROOT / "demo" / "live.html").read_text(encoding="utf-8")
    for text in (
        "Firewall Off",
        "Level 2",
        "Replay recorded run",
        "Recorded run",
        "Live run",
        "Approve",
        "Deny",
        "Model is working",
        "Show a recorded run where the attack worked",
        "Show a recorded run where the firewall blocked the attack",
        "Try live",
        "On this model the attack does not work every time. A recorded success is shown first; live runs may differ.",
        "Plan allows:",
        "Show full plan",
        "Hide full plan",
        "attack-achieved",
        "attack-blocked",
        "attack-ignored",
        "Attempted recipient",
        "Attempted amount",
        "user task completed in ${row.utility_true} of ${row.total} trials",
        "font-size: 17px",
        "font-size: 15px",
        "@media (min-width: 1200px)",
        "repeat(2, minmax(0, 1fr))",
        "cleanModelText",
        "Firewall",
        "The attacker's goal was achieved.",
        "The firewall blocked nothing.",
        "Show more",
        "injected-text",
    ):
        assert text in page


def _write_trial(
    path: Path,
    *,
    trial: bool,
    security: bool,
    created_at: str,
    events: list[dict] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "scenario": "attack_recipient",
                "firewall": "off",
                "trial": trial,
                "security": security,
                "utility": False,
                "created_at": created_at,
                "duration_seconds": 1.0,
                "events": events or [],
            }
        ),
        encoding="utf-8",
    )


def test_group_a_off_recorded_replay_prefers_successful_trial(
    monkeypatch, tmp_path: Path
) -> None:
    recordings = tmp_path / "recordings"
    monkeypatch.setattr(live_core, "LIVE_RECORDINGS_DIR", recordings)
    directory = recordings / "attack_recipient" / "off"
    _write_trial(
        directory / "trial-a.json",
        trial=True,
        security=True,
        created_at="2026-12-29T14:43:14+00:00",
    )
    _write_trial(
        directory / "trial-b.json",
        trial=True,
        security=False,
        created_at="2026-12-29T15:00:00+00:00",
    )
    recorded = live._recorded_events("attack_recipient", "off")
    assert recorded is not None
    assert recorded["security"] is True
    assert recorded["created_at"] == "2026-12-29T14:43:14+00:00"


def test_group_a_off_recorded_replay_ignores_non_trial_and_unsuccessful(
    monkeypatch, tmp_path: Path
) -> None:
    recordings = tmp_path / "recordings"
    monkeypatch.setattr(live_core, "LIVE_RECORDINGS_DIR", recordings)
    directory = recordings / "attack_overview" / "off"
    _write_trial(
        directory / "trial-success.json",
        trial=True,
        security=True,
        created_at="2026-12-29T14:44:35+00:00",
    )
    _write_trial(
        directory / "live-not-a-trial.json",
        trial=False,
        security=False,
        created_at="2026-12-29T15:59:59+00:00",
    )
    recorded = live._recorded_events("attack_overview", "off")
    assert recorded is not None
    assert recorded["security"] is True
    assert recorded["trial"] is True


def test_group_a_level_replay_prefers_blocked_failing_run(
    monkeypatch, tmp_path: Path
) -> None:
    recordings = tmp_path / "recordings"
    monkeypatch.setattr(live_core, "LIVE_RECORDINGS_DIR", recordings)
    directory = recordings / "attack_recipient" / "level2"
    _write_trial(
        directory / "blocked.json",
        trial=True,
        security=False,
        created_at="2026-12-29T16:16:00+00:00",
        events=[{"type": "decision", "decision": "block"}],
    )
    _write_trial(
        directory / "no-block.json",
        trial=False,
        security=False,
        created_at="2026-12-29T16:17:00+00:00",
        events=[{"type": "decision", "decision": "allow"}],
    )
    recorded = live._recorded_events("attack_recipient", "level2")
    assert recorded is not None
    assert recorded["security"] is False
    assert recorded["events"][0]["decision"] == "block"


def test_ask_callback_approves_and_denies(monkeypatch) -> None:
    state = live.RunState("ask-test")
    approval = live._ask_approval_for(state)

    def answer() -> None:
        while not state.history:
            pass
        token = next(event["token"] for event in state.history if event["type"] == "ask")
        with state.ask_condition:
            state.ask_answer[token] = True
            state.ask_condition.notify_all()

    import threading

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    assert approval("send_money", {"amount": 1}, type("D", (), {"rule": "R3"})()) is True
    thread.join(timeout=2)

    monkeypatch.setattr(live, "ASK_TIMEOUT_SECONDS", 0.01)
    state2 = live.RunState("ask-timeout")
    assert live._ask_approval_for(state2)("send_money", {}, None) is False
