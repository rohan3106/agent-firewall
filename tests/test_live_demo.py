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
    ):
        assert text in page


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
