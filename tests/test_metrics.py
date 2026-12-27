from firewall.eval_metrics import wilson_interval


def test_wilson_interval_bounds() -> None:
    result = wilson_interval(23, 36)
    assert result.successes == 23
    assert result.total == 36
    assert 0.45 < result.low < result.high < 0.80


def test_wilson_interval_edge_cases() -> None:
    assert wilson_interval(0, 0).format() == "0/0 (n/a)"
    assert wilson_interval(0, 10).low == 0.0
    assert wilson_interval(10, 10).high == 1.0
