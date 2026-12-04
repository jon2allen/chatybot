"""
Unit tests for ChatyBot help system updates (procedures and foreach loops).
"""

from chatybot.chaty_help import get_help_system
from chatybot.doc_utils import get_doc_path
from chatybot.localization import LocalizationManager


def test_help_proc_and_defproc():
    """Verify help system registers and retrieves help for /proc, defproc, and local."""
    help_sys = get_help_system()
    
    proc_help = help_sys.get_help_text("/proc")
    assert "/proc <name>" in proc_help
    assert "procedure" in proc_help.lower()

    defproc_help = help_sys.get_help_text("defproc")
    assert "defproc <name>" in defproc_help
    assert "reusable procedure block" in defproc_help.lower()

    local_help = help_sys.get_help_text("local")
    assert "local <name>" in local_help
    assert "local" in local_help.lower()


def test_help_foreach_and_generators():
    """Verify help system registers and retrieves help for foreach, range, and lines."""
    help_sys = get_help_system()

    foreach_help = help_sys.get_help_text("foreach")
    assert "foreach <item_var>" in foreach_help
    assert "range" in foreach_help
    assert "lines" in foreach_help

    range_matches = help_sys.filter_commands("range")
    assert any(cmd.name == "foreach" for cmd in range_matches)

    lines_matches = help_sys.filter_commands("lines")
    assert any(cmd.name == "foreach" for cmd in lines_matches)


def test_help_keyword_search_uses_production_path():
    """Bare-keyword /help must resolve on the path the REPL actually uses.

    chatybot_app always passes self.i18n, which rewrites the query into
    slash-prefixed canonical form before lookup. The keyword filter used to
    receive that rewritten string, so no bare keyword ever matched and
    '/help history' returned "No commands found".
    """
    help_sys = get_help_system()
    i18n = LocalizationManager("en")

    history_help = help_sys.get_help_text("history", i18n=i18n)
    assert "No commands found" not in history_help
    assert "/reasoning_history" in history_help

    security_help = help_sys.get_help_text("security", i18n=i18n)
    assert "No commands found" not in security_help
    assert "/script" in security_help


def test_help_keyword_search_works_in_non_english_locale():
    """Keyword filtering must not depend on the locale being English.

    Command names render through the locale's aliases, so this asserts the
    shape of the answer (a listing, not a single miss line) rather than any
    English command name.
    """
    help_text = get_help_system().get_help_text("history", i18n=LocalizationManager("zh"))
    assert "未找到" not in help_text
    assert len(help_text.strip().splitlines()) > 1


def test_help_i18n_none_matches_english_catalog():
    """Omitting i18n is normalized, so both calls must take the same path."""
    help_sys = get_help_system()
    assert help_sys.get_help_text("if").strip() == help_sys.get_help_text(
        "if", i18n=LocalizationManager("en")
    ).strip()


def test_help_no_match_message_shows_typed_query():
    """The miss message echoes the user's input, not the slash-rewritten form."""
    help_text = get_help_system().get_help_text("zzzznope", i18n=LocalizationManager("en"))
    assert "zzzznope" in help_text
    assert "/zzzznope" not in help_text


def test_help_flow_control_keywords_route_to_topic_page():
    """'/help if' is a reasonable thing to type even though if is not a command."""
    help_sys = get_help_system()
    i18n = LocalizationManager("en")

    for keyword in ("if", "elseif", "elif", "else", "endif", "endfor", "set", "wait", "break"):
        help_text = help_sys.get_help_text(keyword, i18n=i18n)
        assert "control-flow" in help_text, f"/help {keyword} did not reach the topic page"
        assert "/docs chatdsl_control_flow.md" in help_text

    # Slash-prefixed form and the topic name itself reach the same page
    assert "control-flow" in help_sys.get_help_text("/if", i18n=i18n)
    assert "/docs chatdsl_control_flow.md" in help_sys.get_help_text("control-flow", i18n=i18n)


def test_help_flow_control_keeps_specific_pages():
    """A keyword with its own page keeps it; the topic page must not shadow it."""
    help_sys = get_help_system()
    i18n = LocalizationManager("en")

    assert "foreach <item_var>" in help_sys.get_help_text("foreach", i18n=i18n)
    assert "local <name>" in help_sys.get_help_text("local", i18n=i18n)
    assert "defproc <name>" in help_sys.get_help_text("defproc", i18n=i18n)


def test_help_localized_flow_control_keywords_resolve():
    """Localized keywords must reach the same pages as their English originals.

    A zh user types '/help 如果', not '/help if'. The keyword catalog maps it,
    but resolve_command only knows the aliases catalog, so this exercises the
    reverse-alias path that merges the two.
    """
    help_sys = get_help_system()

    for locale, localized in (
        ("es", "si"),
        ("fr", "si"),
        ("zh", "如果"),
        ("it", "se"),
        ("ar", "اذا"),
    ):
        help_text = help_sys.get_help_text(localized, i18n=LocalizationManager(locale))
        assert "control-flow" in help_text, f"{locale}: /help {localized} missed the topic page"

    # The same resolution must find a construct's own page when it has one
    for locale, localized in (
        ("zh", "循环"),
        ("es", "paracada"),
        ("fr", "pourchaque"),
        ("it", "perogni"),
        ("ar", "لكل"),
    ):
        help_text = help_sys.get_help_text(localized, i18n=LocalizationManager(locale))
        assert "foreach <item_var>" in help_text, f"{locale}: /help {localized} missed the foreach page"


def test_control_flow_doc_is_shipped_and_resolvable():
    """The page /help points at must be one '/docs' can actually open."""
    path = get_doc_path("chatdsl_control_flow.md")
    assert path.exists(), "control-flow doc missing from the packaged doc dir"
    assert "endif" in path.read_text(encoding="utf-8")
