"""Parity guards tying the command registry, the help system and translations.

Phase 1 of the "Derive & Guard" plan: command *names* are derived from the
registry (``chatybot.commands.registry``), so the ChatDSL parser's allow-list
and the REPL's prompt validator can no longer disagree with it. What is still
hand-maintained -- ``chaty_help.py``'s ``CommandHelp`` table and
``translations.json`` -- is asserted against the registry here.

These tests exist because the drift they check for was real and silent: seven
names were declared valid in the ChatDSL parser and matched by the prompt
validator while having no handler anywhere (/language, /lang, /macros,
/setup_keys, /migrate_sessions, /filebank, /imagebank), and two registered
commands (/ctx, /max_tokens) had no help page of their own. Every failure
message below names the offending command so the fix is mechanical.
"""

import pytest

from chatybot.chatdsl_parse import TParser, Tokenizer
from chatybot.chaty_help import HELP_PROSE_NAMES, get_help_system
from chatybot.commands.registry import (
    CORE_COMMAND_NAMES,
    FLOW_CONTROL_NAMES,
    PENDING_COMMAND_NAMES,
    command_names,
    dispatchable_command_names,
    ensure_commands_loaded,
    escape_command_names,
    registry,
)
from chatybot.localization import LocalizationManager
from chatybot.pattern import PatternMatcher

TRANSLATED_LOCALES = ("es", "fr", "zh", "it", "ar")

# Commands that were declared valid but had no handler anywhere. They were
# retired in Phase 1; bringing one back means writing a handler, not just
# re-adding a name to a list. /language and /lang are the declared exception --
# see PENDING_COMMAND_NAMES.
RETIRED_PHANTOM_COMMANDS = (
    "macros",
    "setup_keys",
    "migrate_sessions",
    "filebank",
    "imagebank",
)

# '/multiline' opens a block in the parser (see TParser.parse), so it is the one
# command that cannot be exercised as a one-line command node.
BLOCK_FORM_COMMANDS = frozenset({"multiline"})


@pytest.fixture(scope="module")
def help_sys():
    ensure_commands_loaded()
    return get_help_system()


def _app_matcher() -> PatternMatcher:
    """The prompt-validator matcher, built exactly as ChatybotApp.__init__ does.

    Deliberately no caller-side sorting: PatternMatcher sorts internally, and
    passing an ordered list here would hide a regression in that sort.
    """
    return PatternMatcher(words=escape_command_names())


# ---------------------------------------------------------------------------
# registry <-> HelpSystem
# ---------------------------------------------------------------------------

def test_help_has_a_page_for_every_dispatchable_command(help_sys):
    """`/help <name>` must resolve for every command the registry can dispatch."""
    missing = sorted(
        name for name in dispatchable_command_names()
        if help_sys.get_command("/" + name) is None
    )
    assert missing == [], (
        "registered commands with no help page (add a CommandHelp entry, or "
        f"register them as an alias of a documented command): {missing}"
    )


def test_every_help_page_describes_a_real_command(help_sys):
    """No help page may document a command that nothing dispatches."""
    known = dispatchable_command_names() | CORE_COMMAND_NAMES
    orphans = sorted(
        page.name for page in help_sys.commands.values()
        if page.name.lstrip("/") not in known
        and page.name.lstrip("/") not in HELP_PROSE_NAMES
    )
    assert orphans == [], (
        "help pages with no command or alias behind them (either implement the "
        f"command or remove the page): {orphans}"
    )


def test_help_aliases_resolve_to_their_own_page(help_sys):
    """A page's declared aliases must route `/help <alias>` to that same page."""
    broken = {}
    for page in help_sys.commands.values():
        for alias in page.aliases:
            resolved = help_sys.get_command(alias)
            if resolved is None or resolved.name != page.name:
                broken[alias] = page.name
    assert broken == {}, (
        "help aliases that do not resolve to their own page: "
        f"{broken} (alias -> expected page)"
    )


def test_help_categories_cover_every_page(help_sys):
    """The category index must stay in sync with the pages that use it."""
    indexed = {name for names in help_sys.categories.values() for name in names}
    untracked = sorted(set(help_sys.commands) - indexed)
    assert untracked == [], f"help pages missing from the category index: {untracked}"


def test_no_two_commands_share_a_handler():
    """Two names for one handler must be registered as an alias, not twice.

    /ctx and /max_tokens were registered as separate specs pointing at the same
    function as /context and /maxtokens. The duplicates had no help pages, and
    dispatch could never reach them anyway because i18n resolves the alias
    first. Registering the alias instead is what keeps the three lists aligned.
    """
    owners: dict[int, list[str]] = {}
    for spec in registry.get_all_specs():
        owners.setdefault(id(spec.handler), []).append(spec.name)
    duplicated = [names for names in owners.values() if len(names) > 1]
    assert duplicated == [], (
        "handlers registered under more than one canonical name (use aliases= "
        f"instead): {sorted(duplicated)}"
    )


def test_registry_aliases_do_not_shadow_canonical_commands():
    """An alias must never collide with a command that has its own handler."""
    collisions = sorted(set(registry.alias_names()) & set(registry.names()))
    assert collisions == [], (
        f"aliases that shadow a canonical command: {collisions}"
    )


def test_every_registry_alias_resolves_to_its_own_spec():
    """``registry.get(alias)`` must return the spec that declared the alias."""
    wrong = {}
    for spec in registry.get_all_specs():
        for alias in spec.aliases:
            resolved = registry.get(alias)
            if resolved is None or resolved.name != spec.name:
                wrong[alias] = (spec.name, resolved.name if resolved else None)
    assert wrong == {}, (
        f"aliases resolving to the wrong spec: {wrong} (alias -> (expected, got))"
    )


# ---------------------------------------------------------------------------
# registry -> ChatDSL allow-list
# ---------------------------------------------------------------------------

def test_escape_allow_list_contains_only_dispatchable_names():
    """Every '/' name accepted by the parser must reach a handler.

    This is the guard that would have caught the phantom commands: they were in
    the allow-list, so scripts parsed, and then dispatch answered "Unknown
    command". PENDING_COMMAND_NAMES is the one declared exception.
    """
    undispatchable = sorted(
        name for name in TParser.VALID_ESCAPE_COMMANDS
        if not registry.has("/" + name)
        and name not in FLOW_CONTROL_NAMES
        and name not in CORE_COMMAND_NAMES
        and name not in PENDING_COMMAND_NAMES
    )
    assert undispatchable == [], (
        "names accepted after '/' that nothing can dispatch (add a handler, or "
        f"list them as a construct in FLOW_CONTROL_NAMES): {undispatchable}"
    )


def test_pending_commands_are_still_unimplemented():
    """A name in PENDING_COMMAND_NAMES must not have grown a handler.

    When /language is implemented, delete it from PENDING_COMMAND_NAMES; this
    test is what makes that follow-up unmissable instead of leaving a stale
    declaration behind.
    """
    implemented = sorted(
        name for name in PENDING_COMMAND_NAMES if registry.has("/" + name)
    )
    assert implemented == [], (
        f"commands are now implemented and must leave PENDING_COMMAND_NAMES: {implemented}"
    )


def test_pending_commands_stay_parseable():
    """The cookbook recipes that dispatch them must keep parsing."""
    missing = sorted(PENDING_COMMAND_NAMES - TParser.VALID_ESCAPE_COMMANDS)
    assert missing == [], (
        f"pending commands the ChatDSL parser would reject: {missing}"
    )


def test_escape_allow_list_covers_every_dispatchable_command():
    """Derivation must not drop a real command from the parser's allow-list."""
    missing = sorted(dispatchable_command_names() - TParser.VALID_ESCAPE_COMMANDS)
    assert missing == [], (
        f"registered commands the ChatDSL parser rejects: {missing}"
    )


@pytest.mark.parametrize("name", RETIRED_PHANTOM_COMMANDS)
def test_retired_phantom_commands_stay_retired(name):
    assert not registry.has("/" + name), (
        f"/{name} is back in the registry without a handler"
    )
    assert name not in TParser.VALID_ESCAPE_COMMANDS, (
        f"{name} is accepted after '/' but has no handler"
    )


def test_allow_list_is_derived_not_literal():
    """The parser's allow-list must equal the derived set, name for name."""
    assert TParser.VALID_ESCAPE_COMMANDS == escape_command_names()


def test_chatdsl_parser_accepts_every_dispatchable_command():
    """Each dispatched command parses to a command node, not a parse error."""
    failures = {}
    for name in sorted(dispatchable_command_names()):
        if name in BLOCK_FORM_COMMANDS:
            continue
        try:
            nodes = TParser(Tokenizer().tokenize(f"/{name} arg\n")).parse()
        except Exception as exc:  # noqa: BLE001 - report every failure at once
            failures[name] = f"{type(exc).__name__}: {exc}"
            continue
        if len(nodes) != 1 or nodes[0].get("type") != "command":
            failures[name] = nodes
    assert failures == {}, f"commands the ChatDSL parser cannot read: {failures}"


# ---------------------------------------------------------------------------
# registry -> prompt validator (PatternMatcher)
# ---------------------------------------------------------------------------

def test_prompt_validator_recognises_every_command():
    """A prompt starting with any command name must be flagged, not sent on."""
    matcher = _app_matcher()
    unrecognised = sorted(
        name for name in dispatchable_command_names()
        if not matcher.pattern.match(name)
    )
    assert unrecognised == [], (
        "commands the unescaped-prompt validator does not recognise "
        f"(they would be sent to the model verbatim): {unrecognised}"
    )


@pytest.mark.parametrize(
    ("longer", "shorter"),
    [("context_limit", "context"), ("docs", "doc"), ("filebank1", "filebank")],
)
def test_prompt_validator_prefers_the_longest_name(longer, shorter):
    """A prefix name must not win inside a longer command name.

    The ``\\b(...)\\b`` wrapper is what guarantees this, not alternation order:
    '_' is a word character, so 'context' cannot satisfy the trailing boundary
    inside 'context_limit' and the engine backtracks to the longer branch.
    """
    matcher = _app_matcher()
    match = matcher.pattern.search(longer)
    assert match is not None
    if shorter in escape_command_names():
        assert match.group(0) == longer, (
            f"'{shorter}' shadowed '{longer}' in the compiled validator pattern"
        )


def test_pattern_alternation_is_ordered_longest_first():
    """Ordering must be applied where the regex is built.

    ``PatternMatcher.__init__`` stores words in a ``set``, so a caller-side sort
    is discarded. Assert the compiled alternation itself is longest-first, which
    is the only place the ordering can actually take effect.
    """
    matcher = PatternMatcher(words=["context", "context_limit", "doc", "docs"])
    source = matcher.pattern.pattern
    inner = source.split("(", 1)[1].rsplit(")", 1)[0]
    assert inner.split("|") == ["context_limit", "context", "docs", "doc"]


def test_prompt_validator_ignores_retired_phantoms():
    matcher = _app_matcher()
    matched = [n for n in RETIRED_PHANTOM_COMMANDS if matcher.pattern.match(n)]
    assert matched == [], (
        f"retired commands still flagged as command verbs: {matched}"
    )


# ---------------------------------------------------------------------------
# registry <-> translations.json
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("locale", TRANSLATED_LOCALES)
def test_every_command_has_a_localized_short_description(locale, help_sys):
    catalog = LocalizationManager(locale).catalog[locale]["help"]["commands"]
    missing = sorted(
        f"/{name}" for name in command_names()
        if "short_desc" not in catalog.get(f"/{name}", {})
    )
    assert missing == [], (
        f"[{locale}] commands with no translated short_desc: {missing}"
    )


@pytest.mark.parametrize("locale", TRANSLATED_LOCALES)
def test_every_help_page_with_prose_has_a_localized_long_description(locale, help_sys):
    catalog = LocalizationManager(locale).catalog[locale]["help"]["commands"]
    missing = sorted(
        page.name for page in help_sys.commands.values()
        if page.long_desc and "long_desc" not in catalog.get(page.name, {})
    )
    assert missing == [], (
        f"[{locale}] help pages with no translated long_desc: {missing}"
    )


@pytest.mark.parametrize("locale", TRANSLATED_LOCALES)
def test_localized_aliases_never_point_at_a_missing_command(locale):
    """A translated alias must resolve to a command that can actually run."""
    aliases = LocalizationManager(locale).catalog[locale].get("aliases", {})
    dangling = sorted(
        f"{alias} -> {canonical}"
        for alias, canonical in aliases.items()
        if canonical.lstrip("/") not in dispatchable_command_names()
        and canonical.lstrip("/") not in CORE_COMMAND_NAMES
    )
    assert dangling == [], (
        f"[{locale}] localized aliases pointing at commands that do not exist: "
        f"{dangling}"
    )
