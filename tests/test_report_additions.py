
from firewall.report_additions import (
    ADDITIONS_MARKER,
    careful_user_section,
    planner_error_section,
    pooled_section,
)
from firewall.settings import REPORTS_DIR


def test_additions_have_required_sections() -> None:
    text = (REPORTS_DIR / "results.md").read_text(encoding="utf-8")
    assert ADDITIONS_MARKER in text
    assert "## Firewall L1/L2 successful attacks" in text
    assert "## GLM-5.3 planner errors" in text
    assert "## Pooled table over four vulnerable models" in text


def test_planner_error_section_has_two_examples() -> None:
    section = "\n".join(planner_error_section())
    assert "Example 1" in section and "Example 2" in section
    assert "model_type" in section


def test_pooled_and_careful_sections_nonempty() -> None:
    assert len(pooled_section()) > 10
    assert len(careful_user_section()) > 10
