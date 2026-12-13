from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "dsh-plugin" / "client.js"
PREVIEW = ROOT / "orchestration" / "client-preview.html"


def source() -> str:
    return CLIENT.read_text(encoding="utf-8")


def stylesheet() -> str:
    text = source()
    start = text.index("  const STYLES = `") + len("  const STYLES = `")
    return text[start:text.index("`;\n  const DONE", start)]


def preview() -> str:
    return PREVIEW.read_text(encoding="utf-8")


def rule(css: str, selector: str) -> str:
    pattern = re.compile(r"(?m)^[ \t]*" + re.escape(selector) + r"\s*{")
    match = pattern.search(css)
    if not match:
        raise AssertionError("selector not found at rule start: " + selector)
    start = match.start()
    open_brace = css.index("{", start)
    depth = 0
    for index in range(open_brace, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return css[start:index + 1]
    raise AssertionError("unbalanced rule for " + selector)


def token_block(css: str) -> str:
    return css[:css.index("  display: flex; flex-direction: column;", css.index(".tbc {"))]


TOKENS = (
    "--tb-color-bg",
    "--tb-color-surface",
    "--tb-color-paper",
    "--tb-color-ink",
    "--tb-color-muted",
    "--tb-color-border",
    "--tb-color-accent",
    "--tb-color-accent-ink",
    "--tb-color-success",
    "--tb-color-warning",
    "--tb-color-danger",
    "--tb-space-1",
    "--tb-space-2",
    "--tb-space-3",
    "--tb-space-4",
    "--tb-space-5",
    "--tb-space-6",
    "--tb-space-7",
    "--tb-radius-sm",
    "--tb-radius-md",
    "--tb-radius-lg",
    "--tb-border",
    "--tb-shadow-1",
    "--tb-shadow-2",
    "--tb-shadow-3",
    "--tb-motion-fast",
    "--tb-motion-base",
    "--tb-ease",
    "--tb-control",
    "--tb-touch",
)


class DesignTokenTests(unittest.TestCase):
    def test_every_token_category_is_declared_once(self) -> None:
        tokens = token_block(stylesheet())
        for token in TOKENS:
            self.assertRegex(tokens, re.escape(token) + r":\s*[^;]+;")
        # Semantic aliases must resolve to the token layer, never duplicate hexes.
        for alias, token in (
            ("--bg", "--tb-color-bg"),
            ("--surface", "--tb-color-surface"),
            ("--paper", "--tb-color-paper"),
            ("--text", "--tb-color-ink"),
            ("--muted", "--tb-color-muted"),
            ("--border", "--tb-color-border"),
            ("--accent", "--tb-color-accent"),
            ("--accent-ink", "--tb-color-accent-ink"),
            ("--good", "--tb-color-success"),
            ("--danger", "--tb-color-danger"),
        ):
            self.assertIn(f"{alias}: var({token});", tokens, alias)

    def test_primary_surfaces_consume_the_tokens(self) -> None:
        css = stylesheet()
        checks = {
            ".tbc-button": ("border: var(--tb-border)", "border-radius: var(--tb-radius-md)", "min-height: var(--tb-control)"),
            ".tbc-panel": ("border: var(--tb-border)", "border-radius: var(--tb-radius-lg)", "box-shadow: var(--tb-shadow-1)"),
            ".tbc-page": ("padding:", "var(--tb-space", "max-width: 1480px"),
            ".tbc-dialog": ("padding: var(--tb-space-5)", "gap: var(--tb-space-3)"),
            ".tbc-banner": ("border-left: 3px solid var(--tb-color-danger)", "background: var(--tb-color-danger-tint)"),
            ".tbc-header": ("padding: var(--tb-space-2) var(--tb-space-6)", "border-bottom: var(--tb-border)"),
        }
        for selector, markers in checks.items():
            block = rule(css, selector)
            for marker in markers:
                self.assertIn(marker, block, selector)
        self.assertIn("box-shadow: var(--tb-shadow-2)", css)
        self.assertIn("var(--tb-color-success-tint)", css)
        self.assertIn("var(--tb-color-warning-tint)", css)
        self.assertIn("var(--tb-radius-pill)", css)

    def test_typography_and_status_hierarchy_is_explicit(self) -> None:
        css = stylesheet()
        self.assertIn("font-size: var(--tb-title)", rule(css, ".tbc h1"))
        self.assertIn("font-weight: 730", rule(css, ".tbc h1"))
        self.assertIn("font-size: var(--tb-text-lg)", rule(css, ".tbc h2"))
        self.assertIn("font-weight: 600", rule(css, ".tbc-linkstate,.tbc-status"))
        self.assertIn("font-weight: 590", rule(css, ".tbc-notice[data-error=true]"))
        self.assertIn("box-shadow: 0 1px 2px", rule(css, ".tbc-primary"))
        self.assertIn("border-bottom: var(--tb-border)", rule(css, ".tbc-sectionhead"))
        # Page title, primary action, state and exception each have one clear
        # emphasis channel instead of competing borders and background tones.
        self.assertGreaterEqual(css.count("var(--tb-color-accent-line)"), 6)
        self.assertGreaterEqual(css.count("var(--tb-color-border-strong)"), 2)


class MicroInteractionTests(unittest.TestCase):
    def test_buttons_rows_and_nodes_share_hover_active_selected_feedback(self) -> None:
        css = stylesheet()
        for selector in (
            ".tbc-button:not(:disabled):hover",
            ".tbc-button:not(:disabled):active",
            ".tbc-flowrow:active",
            ".tbc-taskrow:active",
            ".tbc-convobtn:active",
            ".tbc-node:active",
        ):
            self.assertIn(selector, css)
        for selector in (
            ".tbc-flowrow[aria-pressed=true],.tbc-taskrow[aria-pressed=true]",
            ".tbc-node:hover,.tbc-node[aria-pressed=true]",
        ):
            block = rule(css, selector)
            self.assertIn("background", block)
            self.assertIn("border-color", block)
        # Selected rows get a stable inset marker, so selection never changes
        # their box size or nudges neighbouring rows.
        self.assertIn("box-shadow: inset 2px 0 0 var(--tb-color-accent)", rule(css, ".tbc-flowrow[aria-pressed=true],.tbc-taskrow[aria-pressed=true]"))
        self.assertIn("outline-offset: -2px", css)

    def test_transitions_only_animate_non_geometric_properties(self) -> None:
        css = stylesheet()
        declarations = [item for item in re.findall(r"transition\s*:\s*([^;}]+)", css) if "none" not in item]
        self.assertTrue(declarations)
        forbidden = ("width", "height", "margin", "padding", "top", "right", "bottom", "left", "inset", "transform")
        for declaration in declarations:
            self.assertRegex(declaration, r"var\(--tb-motion-(fast|base)\)")
            for word in forbidden:
                self.assertIsNone(
                    re.search(r"\b" + word + r"\b", declaration),
                    declaration,
                )
        # No hover/active rule may scale or translate a dense row or button.
        for selector in (".tbc-button:not(:disabled):hover,.tbc-button[aria-pressed=true]", ".tbc-flowrow:hover,.tbc-taskrow:hover", ".tbc-node:hover,.tbc-node[aria-pressed=true]"):
            block = rule(css, selector)
            self.assertNotIn("transform", block)

    def test_reduced_motion_disables_all_animation_and_transition(self) -> None:
        css = stylesheet()
        self.assertGreaterEqual(css.count("@media (prefers-reduced-motion: reduce)"), 4)
        final = css[css.rindex("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn("animation: none !important;", final)
        self.assertIn("transition: none !important;", final)
        self.assertIn("scroll-behavior: auto !important;", final)
        self.assertIn(".tbc *::before", final)
        self.assertIn(".tbc *::after", final)
        # Spinner and timeline pulse have explicit reduced-motion overrides.
        self.assertIn(".tbc-spinner { animation: none; }", css)
        self.assertIn(".tbc-tl[data-state] .tbc-tl-dot { animation: none; }", css)

    def test_coarse_pointer_targets_are_larger_than_mouse_density(self) -> None:
        css = stylesheet()
        coarse = rule(css, "@media (pointer: coarse)")
        self.assertIn("min-height: var(--tb-touch)", coarse)
        self.assertIn(".tbc-flowrow,.tbc-taskrow,.tbc-convobtn,.tbc-convoitem", coarse)
        self.assertIn("min-height: 40px", coarse)


class ResponsiveLayoutTests(unittest.TestCase):
    def test_360_560_760_940_and_1280_breakpoints_exist(self) -> None:
        css = stylesheet()
        for marker in (
            "@container (max-width: 380px)",
            "@container (max-width: 560px)",
            "@container (max-width: 760px)",
            "@container (max-width: 940px)",
            "@container (min-width: 1200px)",
        ):
            self.assertIn(marker, css)
        self.assertIn("Compact phones (360px)", css)
        self.assertIn("Wide desktop (1280px)", css)

    def test_page_level_horizontal_overflow_is_closed_off(self) -> None:
        css = stylesheet()
        self.assertIn("overflow-x: hidden", rule(css, ".tbc-content"))
        self.assertIn("min-width: 0", rule(css, ".tbc"))
        self.assertIn("max-width: 100%", rule(css, ".tbc-pagefill"))
        self.assertIn(".tbc-header > * { min-width: 0; }", css)
        self.assertNotIn("100vw", css)
        # Only the graph viewport and explicit horizontal lists may scroll on x.
        for selector in (".tbc-page", ".tbc-pagefill", ".tbc-panel", ".tbc-queuegrid", ".tbc-header"):
            self.assertNotIn("overflow-x: auto", rule(css, selector), selector)
        self.assertIn("overflow-x: auto", rule(css, ".tbc-pipeline-list"))

    def test_compact_phone_rules_wrap_instead_of_widening(self) -> None:
        css = stylesheet()
        compact = rule(css, "@container (max-width: 380px)")
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", rule(compact, ".tbc-qstats"))
        self.assertIn("flex-wrap: wrap", rule(compact, ".tbc-composebar"))
        self.assertIn("flex: 1 0 100%", rule(compact, ".tbc-composebar .tbc-button"))
        self.assertIn("minmax(0, 1fr) auto", rule(stylesheet(), "@container (max-width: 560px)"))
        self.assertIn("overflow-x: auto", rule(stylesheet(), "@container (max-width: 560px)"))

    def test_wide_desktop_keeps_the_content_column_bounded(self) -> None:
        css = stylesheet()
        wide = rule(css, "@container (min-width: 1200px)")
        self.assertIn(".tbc-homebody", wide)
        self.assertIn(".tbc-queuegrid", wide)
        self.assertIn("padding-inline: clamp", wide)


class PreviewContractTests(unittest.TestCase):
    def test_preview_has_no_build_step_and_no_machine_paths(self) -> None:
        html = preview()
        self.assertNotIn("file://", html)
        self.assertNotRegex(html, r"/Users/")
        self.assertIn('src="../dsh-plugin/client.js"', html)
        self.assertIn("No build step", html)
        self.assertNotIn('type="module"', html)
        self.assertNotIn("package.json", html)
        self.assertRegex(html, r'https://cdn\.jsdelivr\.net/npm/react@')
        self.assertIn("crossorigin", html)

    def test_preview_covers_four_pages_and_four_states(self) -> None:
        html = preview()
        self.assertIn('const PREVIEW_PAGES = ["home", "pipeline", "queue", "config"];', html)
        self.assertIn('const PAGE_ALIASES = { home: "home", pipeline: "pipeline", queue: "queue", config: "config"', html)
        self.assertIn('const PREVIEW_STATES = ["normal", "empty", "loading", "error"];', html)
        for marker in (
            'previewState === "loading"',
            'previewState === "error"',
            'previewState === "empty"',
            'new URLSearchParams(location.search)',
            'get("page")',
            'get("state")',
        ):
            self.assertIn(marker, html)

    def test_preview_mock_matches_the_real_overview_shape(self) -> None:
        html = preview()
        self.assertIn("const worker =", html)
        self.assertIn("const tiers = {}", html)
        self.assertIn("const normalOverview = { worker, tiers, config: { claude_cli: claudeCli }, workspaces:", html)
        for key in ("tasks", "pipelines", "plans", "counts"):
            self.assertIn(key, html)
        for action in ("overview", "models", "task", "pipeline", "save_setup"):
            self.assertIn('action === "' + action + '"', html)
        self.assertIn("const emptyOverview", html)
        self.assertIn("task_status", html)
        self.assertIn("by_tier", html)

    def test_preview_diagnostics_cover_overflow_tokens_and_motion(self) -> None:
        html = preview()
        self.assertIn('script.id = "preview-diagnostics"', html)
        self.assertIn('script.type = "application/json"', html)
        self.assertIn("designTokens", html)
        self.assertIn("contentOverflow", html)
        self.assertIn("pageOverflow", html)
        self.assertIn("documentOverflow", html)
        self.assertIn("horizontalScrollers", html)
        self.assertIn("reducedMotion", html)
        self.assertIn("emptyStates", html)
        self.assertIn("outside", html)
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")', html)
        self.assertIn("setTimeout(previewReport, 1800)", html)


if __name__ == "__main__":
    unittest.main()
