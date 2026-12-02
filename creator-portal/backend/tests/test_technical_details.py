"""Technical Details vs Compare with Original: the wiring and the two boxes.

These are frontend wiring tests (no browser): they read the served ``index.html``,
``app.js`` and ``styles.css`` and assert the exact behaviours that keep the
Developer-Mode step and the review-screen comparison apart.
"""
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"


def _files() -> "tuple[str, str, str]":
    """(index.html, app.js, styles.css) as text."""
    return (
        (FRONTEND / "index.html").read_text(encoding="utf-8"),
        (FRONTEND / "app.js").read_text(encoding="utf-8"),
        (FRONTEND / "styles.css").read_text(encoding="utf-8"),
    )


def _function_body(script: str, signature: str) -> str:
    """The body of one top-level ``function`` in app.js."""
    return script.split(signature)[1].split("\n}\n")[0]


def _tag(index: str, element_id: str) -> str:
    """The opening tag of one element in index.html."""
    return index.split('id="%s"' % element_id)[1].split(">")[0]


def _css_block(css: str, selector: str) -> str:
    """One CSS rule, from its selector to its closing brace."""
    start = css.index(selector)
    return css[start : css.index("}", start) + 1]


# ---------------------------------------------------------------------------
# The Technical header is the only clickable header, and only in Developer Mode
# ---------------------------------------------------------------------------
def test_the_technical_header_starts_disabled_in_the_markup() -> None:
    index, _script, _css = _files()
    tag = _tag(index, "tabHeaderTechnical")
    assert "disabled" in tag
    assert 'aria-disabled="true"' in tag
    assert 'tabindex="-1"' in tag
    assert "hidden" in tag


def test_developer_mode_enables_only_the_technical_header() -> None:
    _index, script, _css = _files()
    body = _function_body(script, "function applyDeveloperMode()")
    # The one header a creator may click, enabled exactly while the mode is ON.
    assert "header.disabled = !developerMode;" in body
    assert 'header.setAttribute("aria-disabled", developerMode ? "false" : "true");' in body
    assert "header.tabIndex = developerMode ? 0 : -1;" in body
    # Steps 1-3 are re-asserted disabled on every apply (never clickable).
    assert '["tabHeader1", "tabHeader2", "tabHeader3"].forEach((stepId) => {' in body
    assert "stepHeader.disabled = true;" in body
    assert 'stepHeader.setAttribute("aria-disabled", "true");' in body
    assert "stepHeader.tabIndex = -1;" in body


def test_turning_developer_mode_on_never_switches_the_step() -> None:
    _index, script, _css = _files()
    body = _function_body(script, "function applyDeveloperMode()")
    # The only automatic switch is the OFF branch, which leaves the hidden step.
    assert 'if (!developerMode && activeTab === "tabTechnical") showTab("tab3");' in body
    assert 'showTab("tabTechnical")' not in body


def test_the_technical_header_click_is_gated_on_developer_mode() -> None:
    _index, script, _css = _files()
    assert script.count('technicalTabHeader.addEventListener("click"') == 1
    handler = script.split('technicalTabHeader.addEventListener("click"')[1].split("});")[0]
    assert "if (!developerMode) return;" in handler
    assert 'showTab("tabTechnical")' in handler
    # The three wizard steps never get a header listener.
    for header in ("tabHeader1", "tabHeader2", "tabHeader3"):
        assert header + ".addEventListener" not in script, header


# ---------------------------------------------------------------------------
# Two different boxes: .tech-box (Technical) vs .compare-box (Compare)
# ---------------------------------------------------------------------------
def test_the_technical_pres_use_their_own_class() -> None:
    index, _script, _css = _files()
    for element_id in ("devJobJson", "devManifestView", "devAliasesView"):
        tag = _tag(index, element_id)
        assert 'class="tech-box"' in tag, element_id
        assert "compare-box" not in tag, element_id
    # The review-screen comparison keeps the original class.
    assert 'class="compare-box"' in _tag(index, "reviewCompare")


def test_the_two_boxes_are_visually_different() -> None:
    _index, _script, css = _files()
    tech = _css_block(css, ".tech-box {")
    compare = _css_block(css, ".compare-box {")
    # Technical: white paper with a dashed brand border.
    assert "background: #ffffff;" in tech
    assert "border: 1px dashed var(--brand);" in tech
    # Compare: the gray panel with a solid line border.
    assert "background: #f3f5fa;" in compare
    assert "border: 1px solid var(--line);" in compare
    assert tech != compare
    assert "background: #ffffff;" not in compare
    assert "1px dashed var(--brand)" not in compare


def test_hidden_tabs_take_no_space_and_enabled_ones_look_clickable() -> None:
    _index, _script, css = _files()
    assert ".tab[hidden] { display: none !important; }" in css
    assert ".tab:not(:disabled) { cursor: pointer; }" in css


# ---------------------------------------------------------------------------
# The guard and the preserved Compare state
# ---------------------------------------------------------------------------
def test_technical_details_keeps_its_developer_mode_guard() -> None:
    _index, script, _css = _files()
    body = _function_body(script, "function renderTechnicalDetails(job)")
    guard = "if (!developerMode) return;"
    assert guard in body
    # The guard is the FIRST statement: nothing is rendered while the mode is OFF.
    assert body.index(guard) < body.index("devJobJson.textContent")
    assert "devJobJson.textContent" in body
    assert "devManifestView.textContent" in body
    assert "devAliasesView.textContent" in body


def test_compare_survives_a_round_trip_through_technical_details() -> None:
    _index, script, _css = _files()
    # Switching steps never writes the comparison, so its state is preserved.
    assert "reviewCompare" not in _function_body(script, "function showTab(tabId)")
    assert 'backFromTechnicalBtn.addEventListener("click", () => showTab("tab3"));' in script
    # Compare is still a toggle of its own hidden flag.
    compare_body = _function_body(script, "function compareReview()")
    assert "reviewCompare.hidden = true;" in compare_body
    assert "reviewCompare.hidden = false;" in compare_body
