"""Command registry, decorator, and typed result for the modular command system.

This module provides the infrastructure for the "sweet spot" command
architecture: a decorator-based registry with typed CommandResult values
that eliminates the fragile ``"EXECUTE_PROMPT"`` string sentinel.

Design notes (deviations from the original blueprint, made to preserve
existing behavior exactly):

1. Handlers receive ``(ctx, parts, command)`` rather than ``(ctx, args)``.
   ``parts`` is ``command.split(maxsplit=2)`` and ``command`` is the raw
   string. Several legacy commands (e.g. ``/echo``) use
   ``command.split(maxsplit=1)[1]`` to preserve internal whitespace, which
   differs from ``parts[1]``. Passing both lets migrated commands replicate
   the original logic byte-for-byte.

2. The registry does NOT perform i18n alias resolution. Localization is
   handled by ``LocalizationManager.resolve_command`` in
   ``handle_escape_command`` BEFORE the registry is consulted, so the
   registry only stores canonical English command names. This preserves the
   existing localization flow for all locales.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chatybot.commands.context import CommandContext


class CommandAction(Enum):
    """Outcome of a command handler invocation."""
    HANDLED = "handled"            # command ran successfully, stop here
    EXECUTE_PROMPT = "execute_prompt"  # handler set prompt_buffer; caller must run completion
    EXIT = "exit"                  # request application exit
    ERROR = "error"                # handler reported an error (already printed)


@dataclass
class CommandResult:
    """Strongly-typed return value replacing the ``Union[bool, str]`` contract."""
    action: CommandAction
    message: str | None = None
    prompt_to_execute: str | None = None

    @classmethod
    def ok(cls, msg: str | None = None) -> "CommandResult":
        return cls(action=CommandAction.HANDLED, message=msg)

    @classmethod
    def execute_prompt(cls, prompt: str) -> "CommandResult":
        return cls(action=CommandAction.EXECUTE_PROMPT, prompt_to_execute=prompt)

    @classmethod
    def error(cls, msg: str | None = None) -> "CommandResult":
        return cls(action=CommandAction.ERROR, message=msg)

    @classmethod
    def exit(cls) -> "CommandResult":
        return cls(action=CommandAction.EXIT)


# A handler takes (context, parts, raw_command) where parts is
# command.split(maxsplit=2). It returns a CommandResult.
HandlerFn = Callable[["CommandContext", list[str], str], Awaitable[CommandResult]]


@dataclass
class CommandSpec:
    name: str
    handler: HandlerFn
    help: str = ""
    args: str = ""
    category: str = "general"
    aliases: list[str] = field(default_factory=list)


class CommandRegistry:
    """Maps canonical command names (and non-i18n aliases) to handlers."""

    def __init__(self):
        self._commands: dict[str, CommandSpec] = {}
        self._aliases: dict[str, str] = {}

    def register(
        self,
        name: str,
        handler: HandlerFn,
        help: str = "",
        args: str = "",
        category: str = "general",
        aliases: list[str] | None = None,
    ) -> None:
        aliases = aliases or []
        spec = CommandSpec(
            name=name,
            handler=handler,
            help=help,
            args=args,
            category=category,
            aliases=aliases,
        )
        self._commands[name] = spec
        for alias in aliases:
            self._aliases[alias] = name

    def get(self, name: str) -> CommandSpec | None:
        """Look up a spec by canonical name or non-i18n alias.

        Returns None when no handler is registered, so the caller can fall
        through to the legacy elif chain during the phased migration.
        """
        primary = self._aliases.get(name, name)
        return self._commands.get(primary)

    def has(self, name: str) -> bool:
        return self.get(name) is not None

    def get_all_specs(self) -> list[CommandSpec]:
        return list(self._commands.values())

    def names(self) -> list[str]:
        return list(self._commands.keys())

    def alias_names(self) -> list[str]:
        """Registered non-i18n aliases (e.g. ``/doc`` -> ``/docs``)."""
        return list(self._aliases.keys())

    def population(self) -> int:
        """Total registrations; used to detect that the registry has grown."""
        return len(self._commands) + len(self._aliases)


# Module-level default registry. Domain modules register into this via the
# @command decorator at import time. ChatybotApp references this instance.
registry = CommandRegistry()


# ---------------------------------------------------------------------------
# Derived name sets: the single place that answers "what counts as a command?"
#
# Historically this answer was written out five times -- the registry, the
# ChatDSL parser's VALID_ESCAPE_COMMANDS literal, the PatternMatcher word list
# in ChatybotApp.__init__, chaty_help.py's CommandHelp table and
# translations.json. The copies drifted, and commands ended up "valid" in the
# parser while having no handler to dispatch to. Everything below derives from
# the registry so the remaining hand-maintained lists (help + translations) can
# be checked against it by test/test_command_help_parity.py.
# ---------------------------------------------------------------------------

# ChatDSL flow-control and macro constructs. These are NOT commands: the parser
# matches them as IDENTIFIER tokens in TParser.parse_line() before the
# escape-command allow-list is ever consulted, so no handler may be registered
# for them. They appear here because their '/'-prefixed spellings (e.g.
# '/foreach') have historically been accepted inside scripts -- the parser let
# them through and dispatch answered "Unknown command". Deriving the allow-list
# from the registry must not turn those scripts into parse errors, so the
# historically accepted spellings are unioned back in.
#
# Constructs that were never accepted with a leading slash ('if', 'else',
# 'elseif', 'endif', 'set', 'wait') are deliberately absent: adding them would
# make '/if' parse and then fail at dispatch, which is strictly worse than the
# parse error it raises today.
FLOW_CONTROL_NAMES: frozenset[str] = frozenset({
    "break", "def", "defproc", "endfor", "endproc", "foreach", "local",
})

# Commands still dispatched by ChatybotApp.handle_escape_command's remaining
# elif chain rather than through this registry.
CORE_COMMAND_NAMES: frozenset[str] = frozenset({"help", "quit", "exit"})

# Commands that are documented and accepted but have no handler: a named gap,
# not an accident. Deriving the allow-list from the registry flagged these as
# phantoms, but three bundled cookbook recipes dispatch them -- a script with
# '/language es' would have become a parse error:
#   doc/cookbook/12_1_language_switch.chatdsl
#   doc/cookbook/12_2_five_languages.chatdsl
#   doc/cookbook/14_8_locale_marketing.chatdsl
# Keeping them in the parser's allow-list preserves today's behaviour exactly
# (the script parses, dispatch answers "Unknown command"). Resolve the gap by
# implementing /language -- LocalizationManager makes it a small command -- and
# deleting the entry here; test_command_help_parity asserts that a name listed
# here has no handler, so implementing one without removing it fails the build.
PENDING_COMMAND_NAMES: frozenset[str] = frozenset({"language", "lang"})

_commands_loaded = False

# Cache keyed on registry population, so a module that registers commands after
# the first derivation (or a partially-initialized registry observed during an
# import cycle) cannot leave a stale allow-list behind.
_escape_names_cache: tuple[int, frozenset[str]] | None = None


def ensure_commands_loaded() -> CommandRegistry:
    """Import every command module once so the registry is fully populated.

    ``import chatybot.commands`` runs the domain modules, whose decorators
    register their handlers. Callers that need command names (the ChatDSL
    parser, the prompt validator) cannot rely on ChatybotApp having been
    imported first, and a partially populated registry silently produces a
    too-small allow-list. Idempotent, and safe to call from inside an import
    cycle: the flag flips before the import so a re-entrant call returns the
    registry as-is instead of recursing.
    """
    global _commands_loaded
    if not _commands_loaded:
        _commands_loaded = True
        try:
            import chatybot.commands  # noqa: F401  (registers every handler)
        except BaseException:
            # The flag is set before the import to break recursion. If the
            # import fails (missing optional dependency, broken install) the
            # failure must not latch: otherwise the next call would report an
            # empty registry as "loaded" and every command would look unknown.
            _commands_loaded = False
            raise
    return registry


def _bare(name: str) -> str:
    return name.lstrip("/").lower()


def command_names() -> set[str]:
    """Bare canonical command names (``model``, not ``/model``)."""
    ensure_commands_loaded()
    return {_bare(n) for n in registry.names()}


def alias_names() -> set[str]:
    """Bare non-i18n alias names (``doc`` for ``/docs``)."""
    ensure_commands_loaded()
    return {_bare(a) for a in registry.alias_names()}


def dispatchable_command_names() -> set[str]:
    """Bare names the registry can actually dispatch: canonicals plus aliases."""
    ensure_commands_loaded()
    return command_names() | alias_names()


def escape_command_names() -> frozenset[str]:
    """Bare names valid after a leading '/' in the REPL and in ChatDSL.

    Union of everything that dispatches (registry canonicals and aliases, plus
    the core commands served by the legacy elif chain), the ChatDSL constructs
    whose slash-prefixed spellings the parser has always accepted, and the
    documented-but-unimplemented commands listed in PENDING_COMMAND_NAMES.
    Names with no handler behind them are impossible here by construction
    except for those two explicitly declared cases, which is what retired the
    phantom commands (/macros, /setup_keys, /filebank, /imagebank).

    Returns the cached frozenset itself, not a copy: this is read on every
    parsed command line (twice) and by the prompt validator, and a fresh
    ~100-element set per access was pure overhead. Immutability also stops a
    caller from corrupting the cache.
    """
    global _escape_names_cache
    ensure_commands_loaded()
    population = registry.population()
    if _escape_names_cache is None or _escape_names_cache[0] != population:
        names = (
            dispatchable_command_names()
            | CORE_COMMAND_NAMES
            | FLOW_CONTROL_NAMES
            | PENDING_COMMAND_NAMES
        )
        _escape_names_cache = (population, frozenset(names))
    return _escape_names_cache[1]


def reset_command_cache() -> None:
    """Drop the derived-name caches (tests that mutate the registry)."""
    global _escape_names_cache
    _escape_names_cache = None


def command(
    name: str,
    *,
    help: str = "",
    args: str = "",
    category: str = "general",
    aliases: list[str] | None = None,
):
    """Decorator registering an async handler under ``name``.

    The decorated function must accept (ctx, parts, command) and return a
    CommandResult.
    """
    def decorator(fn: HandlerFn) -> HandlerFn:
        registry.register(
            name=name,
            handler=fn,
            help=help,
            args=args,
            category=category,
            aliases=aliases,
        )
        return fn
    return decorator
