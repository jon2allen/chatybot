#! /usr/bin/env python3
"""
Main Chatybot Application Class
Orchestrates all components and provides the main interface
"""

import asyncio
import os
import sys

try:
    if sys.platform == "win32":
        try:
            import pyreadline3 as readline
        except ImportError:
            import readline
    else:
        import readline
except ImportError:
    readline = None
import atexit
import copy
from functools import lru_cache
import json
import random
import re
import shutil
import signal
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .pattern import PatternMatcher
from .chatdsl_if import LineClassification, classify_script_line, resolve_var_check


class LoopBreak(Exception):
    """Raised to exit a foreach loop early via the 'break' keyword."""


class ScriptError(Exception):
    """Raised for malformed scripts (unclosed blocks, orphan keywords) to abort the run."""


try:
    from openai import AsyncOpenAI
except ImportError:
    raise ImportError(
        "OpenAI SDK is not installed. Please install it with 'pip install openai'."
    )

try:
    from parsley import makeGrammar
except ImportError:
    raise ImportError(
        "Parsley is not installed. Please install it with 'pip install parsley'."
    )

from .buffer_manager import BufferManager
from .chaty_help import get_help_system
from .commands import registry as _command_registry
from .commands.context import CommandContext
from .commands.registry import CommandAction, CommandResult
from .config_manager import ConfigManager
from .config_model import compute_hit_pct, detect_provider
from .tool_args import unwrap_tool_args
from .image_generator import ImageGenerator
from .image_manager import ImageManager
from .logging_manager import LoggingManager
from chatybot.tools.str_utils import StringModifierError, apply_string_modifier

# Global variables needed for database functionality
app = None  # Global app instance for database functions to access


class ChatybotApp:
    """Main application class for Chatybot."""

    def __init__(
        self,
        config_path: str | None = None,
        lang: str = "en",
        no_tools: bool = False,
        security_debug: bool = False,
        auto_approve: bool = False,
        no_security: bool = False,
        security_config_path: str | None = None,
        allow_chatybot_subprocess: bool | None = None,
        chatybot_exec_policy: str | None = None,
    ):
        """Initialize the Chatybot application."""
        self.no_tools: bool = no_tools
        self.security_debug: bool = security_debug
        self.auto_approve: bool = auto_approve
        self.no_security: bool = no_security
        self.security_config_path: str | None = security_config_path
        self.allow_chatybot_subprocess: bool | None = allow_chatybot_subprocess
        self.chatybot_exec_policy: str | None = chatybot_exec_policy
        self.last_security_duration_ms: float = 0.0
        self.single_run_mode: bool = False
        # Initialize managers
        from .localization import LocalizationManager
        self.i18n = LocalizationManager(locale=lang)
        self.config_manager = ConfigManager(config_path=config_path)
        self.logging_manager = LoggingManager()
        self.buffer_manager = BufferManager(app=self)
        self.image_generator = ImageGenerator()
        self.image_manager = ImageManager()
        self.help_system = get_help_system()
        self.matcher = PatternMatcher(
            words=[
                "help", "prompt", "file", "showfile", "clearfile",
                "filebank", "filebank1", "filebank2", "filebank3", "filebank4", "filebank5",
                "imagebank", "imagebank1", "imagebank2", "imagebank3", "imagebank4", "imagebank5",
                "loadimage", "loadimage1", "loadimage2", "loadimage3", "loadimage4", "loadimage5",
                "listimages", "showimage", "imagedir", "imagine", "saveimage", "imagesize", "imagequality",
                "model", "listmodels", "logging", "save", "codeonly", "codeoff", "multiline",
                "system", "temp", "maxtokens", "max_tokens", "top_p", "top_k", "freq_penalty", "pres_penalty",
                "reasoning", "effort", "thinking", "thoughtstyle", "reasoning_history", "seed", "echo", "def",
                "reloadmacros", "listmacros", "calc", "stream", "script", "source", "profile", "quit", "exit",
                "setdb", "dblist", "searchdb", "dblog", "dbprint", "documents", "rerank",
                "loadvar", "savevar", "setvar", "notemode", "mem", "dump", "trace", "debug",
                "run", "run_safe", "run_unsafe", "tool", "proc", "defproc", "endproc", "local", "foreach", "endfor", "break",
                "session", "replay", "context", "ctx", "context_limit", "auto_truncate", "env", "chatdsl", "docs", "doc",
                "skill", "cachekey",
                "batch", "batchlist", "config",
                "ask", "decide", "str_search", "continue"
            ]
        )

        # Procedure processing system
        self.procedures: dict[str, dict[str, Any]] = {}
        self.proc_depth: int = 0
        self.active_proc_stack: list[dict[str, Any]] = []
        # Tracks active foreach loops so 'break' can detect use outside a loop
        # and defproc can warn when defined inside a loop body.
        self.foreach_active: int = 0

        # Image generation settings
        self.image_size = "1024x1024"
        self.image_quality = "standard"
        self.image_debug_mode = False
        self.image_size_manual = False

        # Chat state
        self.chat_history: list[tuple[str, str]] = []
        self.last_prompt: str | None = None
        self.last_response: str | None = None
        self.input_history: list[str] = []
        self.input_history_index = -1
        self.input_history_matches: list[str] = []

        # Flags and settings
        self.code_only_flag: bool = False
        self.streaming_enabled: bool = False
        self.note_mode: bool = False
        self.reasoning_mode: bool = True
        self.reasoning_effort: str | None = None
        self.show_thinking: bool = True
        # Reasoning token count from the most recent completion's usage, if the
        # provider exposes one (e.g. OpenAI completion_tokens_details.reasoning_tokens).
        # Read by /dblog --thinking. Reset to 0 each completion.
        self.last_reasoning_tokens: int = 0
        self.multi_line_mode: bool = False
        self.auto_exit_pending: bool = False
        self.should_exit: bool = False
        self.script_context: bool = False
        self.script_interactive: bool = False
        self.thoughtstyle: str = "none"
        # How past assistant reasoning is transmitted in chat history:
        #   "auto"   - strip thinking tags; retry with allow_missing_thinking=true
        #             on the specific "missing reasoning" 400 from strict templates
        #   "strip"  - strip thinking tags (today's default, no auto-retry)
        #   "keep"   - keep raw <think> tags inside assistant content
        #   "field"  - pass reasoning via reasoning_content on assistant messages
        self.reasoning_history_mode: str = "auto"
        self._models_needing_missing_thinking: set[str] = set()
        self.default_profile: str | None = None
        self._openai_clients: dict[str, Any] = {}
        
        # Context limit settings
        from .context_limit import ContextLimiter
        self.context_limiter = ContextLimiter()
        
        # Run command settings
        self.safe_mode: bool = True
        self.safe_mode_askfirst: bool = False
        self.run_timeout: int = 30
        
        # Tool mode settings
        self.mcp_manager = None
        self.tool_mode: bool = False
        self.tool_context: str = ""
        self.live_tool_context: str = ""
        self.in_tool_loop: bool = False
        self.tool_auto: bool = False

        # Skills auto-trigger toggle (session-scoped, does not persist)
        self.skills_enabled: bool = True
        self.trace_skills: bool = False
        self.active_skill: str | None = None
        self.tool_scratch: bool = False
        self._tool_scratch_user_set: bool = False
        self.backup_file_on_write: bool = True
        self._tool_append_mode: str = "summary"  # "off", "full", "summary"
        self._tool_append_mode_user_set: bool = False
        self.max_turns: int = 25
        self.max_tool_calls_per_turn: int = 10
        # Loop guard: stop repeated identical tool calls that return identical results
        self.loop_guard_enabled: bool = True
        self.loop_guard_repeats: int = 3
        self.loop_guard_window: int = 8
        self._loop_guard: Any = None
        self.agentic_instructions: str = ""
        self.live_agentic_instructions: str = ""
        self.live_tool_context: str = ""
        self.tool_timeout: int = 30
        self.rate_limit_delay: float = 0.0
        self._cached_rate_limit_delay: float | None = None
        self.strip_thinking_from_filebanks: bool = True
        self.tool_overrides: dict[str, bool] = {}
        self.default_agentic_instructions: str = (
            "IMPORTANT: You are executing in an autonomous, multi-turn tool-calling loop. "
            "Use tools ONLY when necessary to perform actions on the system or fetch external information. "
            "If the user's request can be answered directly using your general knowledge without tools, do not call any tools and answer directly in natural language. "
            "If you need to use a tool, output ONLY the single next JSON tool call "
            "block (e.g. within ```json ... ```). DO NOT describe your plan, DO NOT offer a menu of "
            "different options, and DO NOT ask the user for permission or input. Just output the tool "
            "call. Only output natural language/conversation when you have finished all tool executions "
            "and are ready to present the final result."
        )

        # Session persistence settings
        self.session_mode: str = "auto"          # "off", "on", "auto"
        self.session_dir: str = os.path.expanduser("~/.local/share/chatybot/sessions")
        self.session_strip_thinking: str = "separate" # "separate", "true", "false"
        self.session_storage_engine: str = "jsonl"    # "jsonl", "monolithic"
        self.session_store = None
        self.active_session_id: str | None = None
        self.active_session_name: str | None = None
        self.session_model_alias: str | None = None
        self.session_turns: list[dict[str, Any]] = []
        self.session_activity: list[dict[str, Any]] = []  # Chronological log of action verbs and prompts (reference only)
        self.session_created_at: str | None = None
        self.session_first_prompt_slug: str | None = None
        self.session_notes: str | None = None
        self.enable_chat_history: bool = True

        # Trace settings
        self.trace_raw_payload: bool = False
        self.trace_tps: bool = False
        self.trace_tps_perf: bool = False
        self.trace_rerank: bool = False
        self.trace_agentic_loop: bool = False
        self.trace_cache: bool = False
        # Prompt caching state. prompt_caching_disabled is a session-only
        # runtime toggle (/cachekey off|on); persistent config lives in
        # chat_config.toml ([default].prompt_caching / per-model
        # prompt_caching) and is surfaced through ConfigManager.
        self.prompt_caching_disabled: bool = False
        self.custom_cache_key: str | None = None
        # Cache telemetry from the most recent completion (reset each turn).
        self.last_cached_tokens: int = 0
        self.last_cache_write_tokens: int = 0
        self.last_prompt_tokens: int = 0
        self.last_prompt_cache_key: str | None = None
        # Cumulative cache telemetry for the active session.
        self.session_cached_tokens: int = 0
        self.session_cache_write_tokens: int = 0
        self.session_prompt_tokens: int = 0
        # Name of the most recently applied profile (/profile use); None
        # until a profile is applied. Used as the non-session cache-key
        # fallback. Set by handle_profile_command().
        self.active_profile_name: str | None = None
        self.debug_payload_mode: bool = False
        self.debug_response_mode: bool = False
        self.debug_response_raw: bool = False
        self.debug_payload_data: dict = {}

        # Virtual Memory Monitoring state
        self.vmem_monitor_thread: object | None = None
        self.vmem_monitor_active: bool = False
        self.vmem_log_file: str | None = None

        # Seed configuration
        self.seed_config: int | str | tuple[str, int, int] | None = None

        # Control-C handling state
        self.control_c_count: int = 0
        self.interrupt_requested: bool = False

        # Top-level parameters
        self.temperature: float | None = None
        self.top_p: float | None = None
        self.top_k: int | None = None
        self.freq_penalty: float | None = None
        self.pres_penalty: float | None = None

        # Semantic Reranking state
        self.rerank_documents_source = None
        self.latest_rerank_results = []

        # Macro processing state
        self.macros: dict[str, dict[str, Any]] = {}
        self._definition_grammar = None
        self._invocation_grammar = None

        # Per-tool-loop security refusal memory and limit tracking
        self._loop_security_refusals: dict[str, tuple[str, str, str]] | None = None
        self._loop_output_refusals: dict[str, tuple[str, str, str]] | None = None
        self._loop_refusals: list[dict[str, Any]] = []
        # Set by dispatch_tool when (and only when) it returns a security refusal
        self._last_dispatch_refusal: dict[str, str] | None = None

    @property
    def tool_append_mode(self) -> str:
        return self._tool_append_mode

    @tool_append_mode.setter
    def tool_append_mode(self, value: str) -> None:
        val = str(value).lower()
        if val in ("off", "full", "summary"):
            self._tool_append_mode = val
            self._tool_append_mode_user_set = True
        else:
            self._tool_append_mode = "summary"

    def initialize(self) -> None:
        """Initialize the application by loading configuration and setting up history."""
        # Load environment variables from project and global .env files
        from .env_utils import load_project_env_files
        load_project_env_files()

        # Also load from jina_api_key.txt as fallback
        for key_file in ["jina_api_key.txt", "jina_ai_key.txt", "../jina_api_key.txt", "../jina_ai_key.txt"]:
            if os.path.exists(key_file):
                try:
                    with open(key_file, "r") as f:
                        content = f.read().strip()
                        if "JINA_API_KEY=" in content:
                            key = content.split("JINA_API_KEY=")[-1].strip().strip('"\'')
                            os.environ["JINA_API_KEY"] = key
                        elif "export " in content and "=" in content:
                            key = content.split("=")[-1].strip().strip('"\'')
                            os.environ["JINA_API_KEY"] = key
                        else:
                            os.environ["JINA_API_KEY"] = content.strip('"\'')
                    break
                except (OSError, UnicodeDecodeError) as e:
                    print(f"Warning: Could not read key file {key_file}: {e}")

        # Load configuration
        self.config_manager.load_config()

        # Initialize context limit and auto_truncate from config
        if hasattr(self, "context_limiter"):
            self.context_limiter.set_auto_truncate(
                getattr(self.config_manager, "auto_truncate", False),
                getattr(self.config_manager, "auto_truncate_pct", 100.0)
            )
            if not self.context_limiter._user_set_limit:
                active_model = self.config_manager.active_model_alias
                if active_model:
                    try:
                        m_cfg = self.config_manager.get_model_config(active_model)
                        if m_cfg and m_cfg.get("context_limit"):
                            self.context_limiter.set_limit(m_cfg.get("context_limit"), from_user=False)
                    except Exception:
                        pass

        # Initialize MCP Client Manager unless disabled via --no-tools
        if self.no_tools:
            self.mcp_manager = None
            self.tool_mode = False
            self.tool_auto = False
        else:
            from .mcp_client import MCPClientManager
            self.mcp_manager = MCPClientManager(self.config_manager.config)

        # Load default profile from tools_config.toml under [config]
        self.default_profile = None
        user_config_path = os.path.expanduser('~/.config/chatybot/tools_config.toml')
        package_config = os.path.join(os.path.dirname(__file__), 'tools_config.toml')
        from .config_sync import sync_toml_file
        sync_toml_file(package_config, user_config_path, "tools_config.toml")
        config_path = user_config_path if os.path.exists(user_config_path) else package_config
        if os.path.exists(config_path):
            try:
                import tomllib
                with open(config_path, 'rb') as f:
                    tools_cfg = tomllib.load(f)
            except Exception:
                try:
                    import tomli as tomllib
                    with open(config_path, 'rb') as f:
                        tools_cfg = tomllib.load(f)
                except Exception:
                    print("could not load tools_config.toml, continuing ")
                    tools_cfg = {}
            
            config_section = tools_cfg.get('config', {})
            self.default_profile = config_section.get('default_profile')
            self.max_turns = config_section.get('max_turns', 25)
            self.max_tool_calls_per_turn = config_section.get('max_tool_calls_per_turn', 10)
            self._apply_loop_guard_config(config_section)
            self.profile_dir = config_section.get('profile_dir', '~/.config/chatybot/profiles')
            self.enable_profile_edit = config_section.get('enable_profile_edit', True)

            # Seed presets on first run
            from .profile_manager import ProfileManager
            try:
                ProfileManager(self.profile_dir).seed_presets()
            except Exception as e:
                print(f"Error seeding profile presets: {e}")

        # Initialize Security Manager (pluggable security policy gateway)
        if self.no_security:
            print("[Security Warning] Security policy evaluation is DISABLED (--no-security) - all tools execute without policy checks.")

        try:
            from .security.manager import SecurityManager
            self.security_manager = SecurityManager(
                config_path=self.security_config_path,
                enabled=not self.no_security,
                debug=self.security_debug,
                trace_raw_payload=getattr(self, "trace_raw_payload", False),
                chatybot_exec_policy=self.chatybot_exec_policy,
                allow_chatybot_subprocess=self.allow_chatybot_subprocess,
            )
        except Exception as e:
            init_err = str(e)
            print(f"[Security Error] Failed to initialize SecurityManager: {init_err}. Failing closed.")
            from .security.models import PolicyDecision, Verdict

            class _EmergencyFailClosedSecurityManager:
                def __init__(self, err_msg: str):
                    self.err_msg = err_msg
                    self.enabled = True

                def evaluate(self, *args, **kwargs):
                    return PolicyDecision(
                        verdict=Verdict.DENY,
                        reason=f"Security subsystem failed to initialize safely ({self.err_msg}). All tool executions are blocked (fail-closed).",
                    )

            self.security_manager = _EmergencyFailClosedSecurityManager(init_err)



        self.enable_chat_history = getattr(self.config_manager, "enable_chat_history", True)

        # Set up input history
        self.load_input_history()

        # Set up readline for command history
        if readline:
            try:
                readline.set_completer(self.input_history_completer)
                readline.parse_and_bind("tab: complete")
                readline.set_completer_delims(" \t\n;")
            except (ValueError, AttributeError):
                pass 

        # Register save and cleanup functions to be called on exit
        atexit.register(self.save_input_history)
        atexit.register(self.cleanup_mcp_sync)
        
        # Initialize macro processing system
        self.macros = {}
        
        # Load default macros for interactive use
        self.load_macros()
        
        # Set up signal handler for Control-C
        self.setup_signal_handler()

    def setup_signal_handler(self) -> None:
        """Set up signal handler for Control-C interrupts."""
        def signal_handler(sig, frame):
            if sig == signal.SIGINT:
                self.control_c_count += 1
                if self.control_c_count >= 2:
                    # Second Ctrl+C - exit program
                    print("\nExiting...")
                    self.logging_manager.stop_logging()
                    self.save_input_history()
                    self.cleanup_mcp_sync()
                    os._exit(0)
                else:
                    # First Ctrl+C - set flag for graceful interruption
                    self.interrupt_requested = True
        
        signal.signal(signal.SIGINT, signal_handler)

    def cleanup_mcp_sync(self) -> None:
        """Synchronously cleanup MCP manager and active sessions on exit."""
        if hasattr(self, "active_session_id"):
            self._release_session_lock()
        if hasattr(self, "mcp_manager") and self.mcp_manager:
            try:
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self.mcp_manager.shutdown())
                except RuntimeError:
                    loop = asyncio.get_event_loop()
                    loop.run_until_complete(self.mcp_manager.shutdown())
            except Exception:
                pass

    async def interruptible_sleep(self, delay: float) -> None:
        """
        Sleep for specified delay, checking interrupt_requested at head and end.
        """
        if self.interrupt_requested:
            self.interrupt_requested = False
            raise KeyboardInterrupt()

        if delay > 0:
            await asyncio.sleep(delay)

        if self.interrupt_requested:
            self.interrupt_requested = False
            raise KeyboardInterrupt()

    async def _apply_rate_limit_delay(self) -> None:
        """
        Applies rate limit sleep delay with timestamps and elapsed pause time calculation.
        """
        delay = getattr(self, 'rate_limit_delay', 0.0)
        if delay > 0.0:
            start_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            start_time = time.perf_counter()
            print(f"[{start_ts}] Pausing for {delay}s rate limit delay...")
            await self.interruptible_sleep(delay)
            end_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            elapsed = time.perf_counter() - start_time
            print(f"[{end_ts}] Rate limit delay completed (elapsed: {elapsed:.2f}s).")

    @property
    def definition_grammar(self):
        """Lazy-compile definition grammar on first access."""
        if getattr(self, "_definition_grammar", None) is None:
            self._definition_grammar = makeGrammar("""
        macro_def = macro_def_with_params | macro_def_no_params
        macro_def_with_params = 'def' ws ident:name ws '(' ws param_list?:params ws ')' ws '=' ws string:template -> (name, params or [], template)
        macro_def_no_params = 'def' ws ident:name ws '(' ws ')' ws '=' ws string:template -> (name, [], template)
        param_list = param:p (ws ',' ws param)*:ps -> [p] + ps
        param = variable_ref | ident
        variable_ref = '${' ident:var_name '}' -> var_name
        ident = <letter (letter | digit | '_')*>
        letter = 'a' | 'b' | 'c' | 'd' | 'e' | 'f' | 'g' | 'h' | 'i' | 'j' | 'k' | 'l' | 'm' | 'n' | 'o' | 'p' | 'q' | 'r' | 's' | 't' | 'u' | 'v' | 'w' | 'x' | 'y' | 'z' | 'A' | 'B' | 'C' | 'D' | 'E' | 'F' | 'G' | 'H' | 'I' | 'J' | 'K' | 'L' | 'M' | 'N' | 'O' | 'P' | 'Q' | 'R' | 'S' | 'T' | 'U' | 'V' | 'W' | 'X' | 'Y' | 'Z'
        digit = '0' | '1' | '2' | '3' | '4' | '5' | '6' | '7' | '8' | '9'
        string = '"' <(~'"' anything)*>:s '"' -> s
        ws = ' '*
        """, {})
        return self._definition_grammar

    @property
    def invocation_grammar(self):
        """Lazy-compile invocation grammar on first access."""
        if getattr(self, "_invocation_grammar", None) is None:
            self._invocation_grammar = makeGrammar("""
        macro_call = macro_call_with_args | macro_call_no_args
        macro_call_with_args = '%' ws ident:name ws '(' ws arg_list?:args ws ')' -> (name, args or [])
        macro_call_no_args = '%' ws ident:name ws '(' ws ')' -> (name, [])
        arg_list = arg:a (ws ',' ws arg)*:rest -> [a] + rest
        arg = variable_ref | string | version | ident | number
        variable_ref = '${' <letter (letter | digit | '_')*>:var_name '}' -> var_name
        version = <digit+ ('.' (digit | ident))+>
        number = <digit+>
        string = '"' <(~'"' anything)*>:s '"' -> s
        ident = <letter (letter | digit | '_' | ' ' | '-')*>  # Allow spaces and hyphens in identifiers for multi-word args
        letter = 'a' | 'b' | 'c' | 'd' | 'e' | 'f' | 'g' | 'h' | 'i' | 'j' | 'k' | 'l' | 'm' | 'n' | 'o' | 'p' | 'q' | 'r' | 's' | 't' | 'u' | 'v' | 'w' | 'x' | 'y' | 'z' | 'A' | 'B' | 'C' | 'D' | 'E' | 'F' | 'G' | 'H' | 'I' | 'J' | 'K' | 'L' | 'M' | 'N' | 'O' | 'P' | 'Q' | 'R' | 'S' | 'T' | 'U' | 'V' | 'W' | 'X' | 'Y' | 'Z'
        digit = '0' | '1' | '2' | '3' | '4' | '5' | '6' | '7' | '8' | '9'
        ws = ' '*
        """, {})
        return self._invocation_grammar

    def setup_macro_grammars(self):
        """No-op kept for backwards compatibility."""

    def load_macros(self, macro_file: str = "macro.chatdsl") -> None:
        """Load macro definitions from file using Parsley."""
        try:
            macro_path = os.path.join(os.getcwd(), macro_file)
            if not os.path.exists(macro_path):
                # Try in the src/chatybot directory
                macro_path = os.path.join(os.path.dirname(__file__), macro_file)
                if not os.path.exists(macro_path):
                    print(f"Macro file {macro_file} not found, starting with empty macros")
                    return
            
            with open(macro_path, 'r') as f:
                content = f.read()
            
            # Parse each line for macro definitions using Parsley
            for line in content.split('\n'):
                line = line.strip()
                if line.startswith('def ') and '=' in line:
                    try:
                        parsed = self.definition_grammar(line).macro_def()
                        name, params, template = parsed
                        self.macros[name] = {'params': params, 'template': template}
                    except Exception as e:
                        print(f"Warning: Could not parse macro definition: {line}")
                        print(f"Error: {e}")
        except Exception as e:
            print(f"Error loading macros: {e}")

    def list_macros(self, filter_term: str | None = None) -> None:
        """List all loaded macros with parameter signatures and template previews."""
        if not self.macros:
            print("No macros loaded. Use '/reloadmacros' to load macro definitions.")
            return

        items = self.macros.items()
        if filter_term:
            filter_lower = filter_term.lower()
            items = [
                (k, v) for k, v in items
                if filter_lower in k.lower() or filter_lower in v.get('template', '').lower()
            ]
            if not items:
                print(f"No macros matching '{filter_term}' found.")
                return

        print(f"\nAvailable Macros ({len(items)} loaded):")
        print("─" * 80)
        print(f"  {'Macro Signature':<35} {'Template / Summary':<42}")
        print("─" * 80)

        for name, meta in sorted(items, key=lambda x: x[0]):
            params = meta.get('params', [])
            params_str = ", ".join(params) if params else ""
            sig = f"%{name}({params_str})"

            template = meta.get('template', '').replace('\n', ' ').strip()
            summary = template if len(template) <= 40 else template[:37] + "..."

            print(f"  {sig:<35} {summary:<42}")
        print()

    def expand_macro(self, macro_call: str) -> str:
        """Expand a single macro call using Parsley."""
        try:
            # Parse the macro invocation using Parsley
            parsed = self.invocation_grammar(macro_call).macro_call()
            name, args = parsed
            
            # Resolve variables in arguments
            # Note: The Parsley grammar resolves ${var} to just 'var' during parsing
            # So if an argument is in the variables dict, it came from a ${var} reference
            # If it's not in the variables dict, treat it as a literal (matches original behavior)
            resolved_args = []
            for arg in args:
                if isinstance(arg, str) and arg in self.buffer_manager.script_vars:
                    # This argument was a variable reference (from ${var} syntax)
                    # and the variable is defined, so use its value
                    resolved_args.append(self.buffer_manager.script_vars[arg])
                else:
                    # This is a literal argument (bare identifier, string, number, etc.)
                    # This matches the original proof of concept behavior where
                    # undefined variable references are treated as literals
                    resolved_args.append(arg)
            
            # Get macro definition
            if name not in self.macros:
                return f"ERROR: Macro '{name}' not defined"
            
            macro = self.macros[name]
            
            # Check argument count
            if len(resolved_args) != len(macro['params']):
                return f"ERROR: Macro '{name}' expects {len(macro['params'])} arguments, got {len(resolved_args)}"
            
            # If the template contains ${param}, convert it to {param} for python .format()
            template = macro['template']
            for param in macro['params']:
                template = template.replace(f"${{{param}}}", f"{{{param}}}")
            
            # Check if any arguments are array references
            array_args_info = {}
            for param, arg in zip(macro['params'], resolved_args):
                if isinstance(arg, list):
                    array_args_info[param] = arg

            if array_args_info:
                # We have array arguments! Find the maximum length to iterate over
                num_iterations = max(len(data) for data in array_args_info.values())
                
                expanded_runs = []
                for i in range(num_iterations):
                    iteration_mapping = {}
                    for param, arg in zip(macro['params'], resolved_args):
                        if param in array_args_info:
                            data_list = array_args_info[param]
                            val = data_list[i] if i < len(data_list) else ""
                            iteration_mapping[param] = val
                        else:
                            iteration_mapping[param] = arg
                    
                    try:
                        expanded_runs.append(template.format(**iteration_mapping))
                    except Exception as e:
                        return f"ERROR: Format error in macro '{name}' at iteration {i}: {e}"
                
                return "\n".join(expanded_runs)
            
            # Create parameter mapping
            param_mapping = {}
            for param, arg in zip(macro['params'], resolved_args):
                param_mapping[param] = arg
            
            # Format the template (no array arguments)
            try:
                expanded = template.format(**param_mapping)
                return expanded
            except Exception as e:
                return f"ERROR: Format error in macro '{name}': {e}"
                
        except Exception as e:
            return f"ERROR: Could not parse macro call '{macro_call}': {e}"

    def process_macro_line(self, line: str) -> str:
        """Process a single line, expanding any macros."""
        if line.startswith('%'):
            # This is a macro call - use Parsley to parse it
            return self.expand_macro(line.strip())
        else:
            # Regular line, check for variable substitution
            result = line
            for var_name, var_value in self.buffer_manager.script_vars.items():
                if not isinstance(var_value, str):
                    continue
                result = result.replace(f'${{{var_name}}}', var_value)
            return result

    def parse_dsl_list(self, val_str: str) -> list[str]:
        """Splits a DSL list string by top-level commas, respecting quotes and braces/brackets."""
        val_str = val_str.strip()
        if "```" in val_str:
            m = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", val_str, re.DOTALL)
            if m:
                val_str = m.group(1).strip()
            else:
                val_str = re.sub(r"```(?:json)?", "", val_str).replace("```", "").strip()

        if not (val_str.startswith('[') and val_str.endswith(']')):
            raise ValueError("Array literal must start with '[' and end with ']'")
        
        content = val_str[1:-1]
        elements = []
        current_element = []
        
        in_double_quote = False
        in_single_quote = False
        escape = False
        brace_depth = 0
        bracket_depth = 0
        
        for char in content:
            if escape:
                current_element.append(char)
                escape = False
                continue
            
            if char == '\\':
                current_element.append(char)
                escape = True
                continue
            
            if char == '"' and not in_single_quote:
                in_double_quote = not in_double_quote
                current_element.append(char)
                continue
            
            if char == "'" and not in_double_quote:
                in_single_quote = not in_single_quote
                current_element.append(char)
                continue
                
            if not in_double_quote and not in_single_quote:
                if char == '{':
                    brace_depth += 1
                elif char == '}':
                    brace_depth = max(0, brace_depth - 1)
                elif char == '[':
                    bracket_depth += 1
                elif char == ']':
                    bracket_depth = max(0, bracket_depth - 1)
                elif char == ',' and brace_depth == 0 and bracket_depth == 0:
                    elements.append("".join(current_element))
                    current_element = []
                    continue
                    
            current_element.append(char)
            
        elements.append("".join(current_element))
        return elements

    def parse_array_value(self, val_str: str) -> list[str]:
        """
        Parses an array value string containing a DSL list, replacing placeholders
        within elements, and returns a list of resolved string elements.
        
        Supports element-level placeholder replacement, avoiding syntax errors
        when placeholders resolve to strings containing quotes, newlines, or leading zeros.
        """
        val_str = val_str.strip()
        if not val_str.startswith('[') and not val_str.startswith('```'):
            resolved = self.buffer_manager.replace_placeholders_legacy(val_str)
            if resolved:
                val_str = resolved.strip()

        # Parse the top-level list structure
        raw_elements = self.parse_dsl_list(val_str)
        
        # Resolve placeholders for each element
        resolved_elements = []
        for elem in raw_elements:
            elem = elem.strip()
            if not elem:
                continue
            
            # Check if it's a quoted string
            if (elem.startswith('"') and elem.endswith('"')) or (elem.startswith("'") and elem.endswith("'")):
                # Unwrap the string literal safely
                import ast
                try:
                    unwrapped = ast.literal_eval(elem)
                except Exception:
                    unwrapped = elem[1:-1]
                
                # Resolve placeholders inside the string
                resolved_val = self.resolve_placeholders_in_element(unwrapped)
                resolved_elements.append(resolved_val)
            else:
                # It's an unquoted element (placeholder, number, or bareword)
                resolved_val = self.resolve_placeholders_in_element(elem)
                resolved_elements.append(resolved_val)
                
        return resolved_elements

    def resolve_placeholders_in_element(self, elem: str) -> str:
        """Resolve all placeholders (filebanks, script variables, image banks) in a single element."""
        # 1. Image banks
        for i in range(1, 6):
            placeholder = f"{{imagebank{i}}}"
            if placeholder in elem:
                bank_name = f"imagebank{i}"
                if bank_name in self.buffer_manager.image_banks:
                    image_data = self.buffer_manager.image_banks[bank_name]
                    if image_data:
                        elem = elem.replace(placeholder, image_data)
        
        # 2. CHAT_HISTORY
        if "{CHAT_HISTORY}" in elem:
            import json
            history_json = []
            for p, r in self.chat_history:
                history_json.append({"role": "user", "content": p})
                history_json.append({"role": "assistant", "content": r})
            elem = elem.replace("{CHAT_HISTORY}", json.dumps(history_json))
            
        # 3. LAST_RESPONSE
        if "{LAST_RESPONSE}" in elem:
            if self.chat_history:
                last_turn_response = self.chat_history[-1][1]
                elem = elem.replace("{LAST_RESPONSE}", last_turn_response)
            else:
                elem = elem.replace("{LAST_RESPONSE}", "")
                
        # 4. Filebanks and script variables
        # Run up to 5 times to resolve nested/recursive placeholder references
        for _ in range(5):
            new_elem, _ = self.buffer_manager.replace_placeholders(elem, include_images=False, clear_unresolved=False, expand_injections=False)
            if new_elem == elem:
                break
            elem = new_elem
        
        # If the element was an uninitialized variable/subscript placeholder, clear it
        if re.match(r'^\$?[{][a-zA-Z_]\w*(\[-?\d+\])?[}]$|^\$[a-zA-Z_]\w*(\[-?\d+\])?$', elem.strip()):
            elem = ""
        
        return elem

    def _get_session_store(self):
        """Get or initialize the configured BaseSessionStore instance."""
        if self.session_store is None:
            from .session_factory import get_session_store
            self.session_store = get_session_store(
                engine=self.session_storage_engine,
                sessions_dir=self.get_sessions_dir(),
            )
        return self.session_store

    def get_sessions_dir(self) -> str:
        """Get directory path for storing session files."""
        test_dir = os.environ.get("CHATYBOT_TEST_SESSIONS_DIR")
        if test_dir:
            path = os.path.expanduser(test_dir)
        else:
            path = self.session_dir
        os.makedirs(path, exist_ok=True)
        return path

    def get_scratch_dir(self, create: bool = True) -> str | None:
        """
        Get the current active scratchpad directory path.
        If an active session exists, returns ~/.local/share/chatybot/sessions/<session_id>/scratch/
        Otherwise, returns ~/.local/share/chatybot/scratch/ (as a sibling of the sessions directory).
        """
        session_dir_path = Path(self.session_dir).expanduser().resolve()
        if getattr(self, "active_session_id", None):
            scratch_path = str(session_dir_path / self.active_session_id / "scratch")
        else:
            scratch_path = str(session_dir_path.parent / "scratch")
        if create:
            try:
                os.makedirs(scratch_path, exist_ok=True)
            except OSError as e:
                print(f"Warning: Could not create scratch directory '{scratch_path}': {e}")
                return None
        return scratch_path

    def _slugify_text(self, text: str, max_words: int = 6) -> str:
        """Convert text prompt into a clean filename slug."""
        clean = re.sub(r"[^\w\s-]", "", text.strip())
        words = clean.split()[:max_words]
        slug = "_".join(words).lower()
        return slug or "untitled_session"

    def _generate_session_id(self, model_alias: str) -> str:
        """Generate a unique session ID, appending a counter if the timestamp collides."""
        clean_alias = re.sub(r"[^\w\-]", "_", str(model_alias).strip())[:32].strip("_")
        clean_alias = clean_alias or "default"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_id = f"{clean_alias}_{timestamp}"
        candidate = base_id
        counter = 1
        store = self._get_session_store()
        while store.resolve_session(candidate) is not None:
            candidate = f"{base_id}_{counter}"
            counter += 1
        return candidate

    @staticmethod
    @lru_cache(maxsize=128)
    def _extract_thinking_tokens(response_text: str) -> tuple[str | None, str]:
        """Extract reasoning traces from response text. Handles closed and unclosed thinking blocks.
        
        Optimized with fast-path detection and LRU caching to eliminate O(N^2) rescan
        costs across long chat histories and tool loops.
        """
        if not isinstance(response_text, str) or not response_text:
            return None, response_text

        # Fast-path: skip expensive regex passes if no opening thinking/thought tag is present
        lower_text = response_text.lower()
        if "<think" not in lower_text and "<thought" not in lower_text:
            return None, response_text

        # Match closed thinking blocks for content extraction
        closed_matches = re.findall(
            r"<(?:think|thought|thinking)>(.*?)</(?:think|thought|thinking)>",
            response_text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        # Match unclosed thinking blocks (opening tag with no closing tag, e.g. interrupted streams)
        after_closed = re.sub(
            r"<(?:think|thought|thinking)>.*?</(?:think|thought|thinking)>\s*",
            "",
            response_text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        unclosed_matches = re.findall(
            r"<(?:think|thought|thinking)>(.*)$",
            after_closed,
            flags=re.DOTALL | re.IGNORECASE,
        )

        all_matches = closed_matches + unclosed_matches
        if all_matches:
            thinking_parts = [m.strip() for m in all_matches if m.strip()]
            thinking_content = "\n\n".join(thinking_parts)
            # Strip both closed and unclosed thinking blocks from clean text
            clean_text = re.sub(
                r"<(?:think|thought|thinking)>.*?(?:</(?:think|thought|thinking)>|$)\s*",
                "",
                response_text,
                flags=re.DOTALL | re.IGNORECASE,
            ).strip()
            return (thinking_content or None), clean_text
        return None, response_text

    def _ensure_active_session(self, initial_prompt: str = ""):
        """Initialize active session state if not already started."""
        if self.session_mode == "off":
            return
        if not self.active_session_id:
            now = datetime.now()
            model_alias = getattr(self.config_manager, "active_model_alias", None) or "default"
            self.session_model_alias = model_alias
            self.active_session_id = self._generate_session_id(model_alias)
            self.session_created_at = now.isoformat()
            # Cache telemetry counters are session-scoped: a fresh session
            # starts from zero rather than inheriting the previous session's
            # totals in the process-lifetime accumulators.
            self._reset_session_cache_stats()
            if initial_prompt:
                self.session_first_prompt_slug = self._slugify_text(initial_prompt)
            try:
                self._acquire_session_lock(self.active_session_id)
                self._get_session_store().create_session(
                    session_id=self.active_session_id,
                    model_alias=self.session_model_alias,
                    custom_name=self.active_session_name,
                    initial_prompt=initial_prompt,
                    notes=self.session_notes,
                )
            except OSError as e:
                print(f"Warning: Failed to create session on disk ({e}). Falling back to in-memory session.")
                self.session_mode = "off"
                self.active_session_id = None
                return
            # Flush any commands executed prior to session creation
            if self.session_activity:
                for act in self.session_activity:
                    if act.get("type") == "command":
                        cmd_data = {
                            "type": "command",
                            "text": act.get("text"),
                            "verb": act.get("verb"),
                            "timestamp": act.get("timestamp")
                        }
                        try:
                            self._get_session_store().append_turn(self.active_session_id, cmd_data)
                        except OSError:
                            pass

    def _acquire_session_lock(self, session_id: str) -> bool:
        """Acquire an advisory lock file for the session. Returns True if acquired or already held."""
        return self._get_session_store().acquire_lock(session_id)

    def _release_session_lock(self, session_id: str | None = None) -> None:
        """Release the lock file for the given session (or the active session if None)."""
        sid = session_id or self.active_session_id
        if sid:
            self._get_session_store().release_lock(sid)

    def save_active_session(self):
        """Save current active session state to disk atomically."""
        if self.session_mode == "off" or not self.active_session_id:
            return

        if (not self.session_first_prompt_slug or self.session_first_prompt_slug == "untitled_session") and self.session_turns:
            turn1_prompt = self.session_turns[0].get("prompt", "")
            if turn1_prompt:
                self.session_first_prompt_slug = self._slugify_text(turn1_prompt)

        model_alias = self.session_model_alias or "default"
        meta = {
            "session_id": self.active_session_id,
            "model_alias": model_alias,
            "created_at": self.session_created_at or datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "first_prompt_slug": self.session_first_prompt_slug or "untitled_session",
            "custom_name": self.active_session_name,
            "notes": self.session_notes[:1024] if self.session_notes else None,
            "turn_count": len(self.session_turns),
            "turns": self.session_turns,
        }
        store = self._get_session_store()
        try:
            store.save_meta(self.active_session_id, meta)
            if self.session_activity:
                # Reconstruct turns list preserving command events, exchange turns, and decision turns
                combined_items = []
                prompt_turns = [t for t in self.session_turns if t.get("type") not in ("decision", "command")]
                decision_turns = [t for t in self.session_turns if t.get("type") == "decision"]
                p_idx = 0
                d_idx = 0

                for act in self.session_activity:
                    act_type = act.get("type")
                    if act_type == "command":
                        combined_items.append({
                            "type": "command",
                            "text": act.get("text"),
                            "verb": act.get("verb"),
                            "timestamp": act.get("timestamp")
                        })
                    elif act_type == "prompt":
                        if p_idx < len(prompt_turns):
                            combined_items.append(prompt_turns[p_idx])
                            p_idx += 1
                        else:
                            combined_items.append({
                                "turn_id": len(combined_items) + 1,
                                "prompt": act.get("text", ""),
                                "response": "",
                                "model_alias": act.get("model", model_alias)
                            })
                    elif act_type == "decision":
                        if d_idx < len(decision_turns):
                            combined_items.append(decision_turns[d_idx])
                            d_idx += 1
                        else:
                            combined_items.append({
                                "turn_id": len(combined_items) + 1,
                                "type": "decision",
                                "prompt": act.get("text", ""),
                                "response": "",
                                "model_alias": act.get("model", model_alias)
                            })

                # Append any remaining turns not accounted for in session_activity
                while p_idx < len(prompt_turns):
                    combined_items.append(prompt_turns[p_idx])
                    p_idx += 1
                while d_idx < len(decision_turns):
                    combined_items.append(decision_turns[d_idx])
                    d_idx += 1

                store.replace_turns(self.active_session_id, combined_items)
            else:
                store.replace_turns(self.active_session_id, self.session_turns)
        except OSError as e:
            print(f"Warning: Could not save session to disk ({e}).")

    def append_session_turn(self, prompt: str, response: str, agentic_loop_data: list[dict[str, Any]] | None = None, timing: dict[str, Any] | None = None):
        """Append a completed exchange turn to active session and save to disk."""
        if self.session_mode == "off":
            return

        self._ensure_active_session(prompt)

        # Ensure prompt is in session_activity if not already recorded
        if not self.session_activity or self.session_activity[-1].get("text") != prompt:
            self.session_activity.append({
                "type": "prompt",
                "text": prompt,
                "model": getattr(self.config_manager, "active_model_alias", None) or "default",
                "timestamp": datetime.now().isoformat()
            })
        
        thinking_text, clean_resp = self._extract_thinking_tokens(response)
        
        turn_data: dict[str, Any] = {
            "turn_id": len(self.session_turns) + 1,
            "model_alias": getattr(self.config_manager, "active_model_alias", None) or "default",
            "prompt": prompt,
            "response": clean_resp if self.session_strip_thinking != "false" else response
        }
        if thinking_text and self.session_strip_thinking == "separate":
            turn_data["thinking"] = thinking_text
        if agentic_loop_data:
            turn_data["agentic_loop"] = agentic_loop_data
        if timing:
            turn_data.update(timing)

        self.session_turns.append(turn_data)
        try:
            self._get_session_store().append_turn(self.active_session_id, turn_data)
        except OSError as e:
            print(f"Warning: Could not write turn to disk session ({e}). Session continues in memory.")
        self.buffer_manager.set_script_var('SESSION_NAME', self.active_session_name or self.active_session_id, allow_protected=True)

    def attach_agentic_loop_to_current_turn(
        self,
        agentic_trace: list[dict[str, Any]],
        final_response: str | None = None,
        cache_stats: dict[str, Any] | None = None,
    ) -> None:
        """Attach or update agentic loop execution trace and final response on the latest active session turn."""
        if self.session_mode == "off" or not self.session_turns:
            return

        if final_response is not None:
            self.session_turns[-1]["response"] = final_response
        if agentic_trace:
            self.session_turns[-1]["agentic_loop"] = agentic_trace
        if cache_stats is not None:
            self.session_turns[-1]["cache_stats"] = cache_stats
        self.save_active_session()

    def append_session_decision(
        self,
        command: str,
        state: str,
        question_type: str,
        instructions: str,
        result: str,
        confidence: float,
        model_alias: str,
        target_var: str | None = None,
        probabilities: dict[str, float] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        """Append a structured decision evaluation turn to active session and save to disk."""
        if self.session_mode == "off":
            return

        self._ensure_active_session(f"/decide {instructions}")

        decision_turn: dict[str, Any] = {
            "turn_id": len(self.session_turns) + 1,
            "type": "decision",
            "model_alias": model_alias,
            "command": command,
            "state": state,
            "question_type": question_type,
            "instructions": instructions,
            "prompt": f"[{question_type.upper()}] {instructions}\nState: {state}",
            "response": result,
            "confidence": confidence,
            "timestamp": datetime.now().isoformat(),
        }
        if target_var:
            decision_turn["target_var"] = target_var
        if probabilities:
            decision_turn["probabilities"] = probabilities
        if usage:
            decision_turn["usage"] = usage

        prompt = f"[{question_type.upper()}] {instructions}\nState: {state}"
        self.session_activity.append({
            "type": "decision",
            "text": prompt,
            "model": model_alias,
            "timestamp": datetime.now().isoformat()
        })

        self.session_turns.append(decision_turn)
        try:
            self._get_session_store().append_turn(self.active_session_id, decision_turn)
        except OSError as e:
            print(f"Warning: Could not write decision turn to disk session ({e}). Session continues in memory.")
        self.buffer_manager.set_script_var('SESSION_NAME', self.active_session_name or self.active_session_id, allow_protected=True)

    def append_session_command(self, command: str, verb: str):
        """Append a lightweight command action verb entry to active session and save to disk if active."""
        if self.session_mode == "off" or not self.active_session_id:
            return

        cmd_data = {
            "type": "command",
            "text": command,
            "verb": verb,
            "timestamp": datetime.now().isoformat()
        }
        try:
            self._get_session_store().append_turn(self.active_session_id, cmd_data)
        except OSError:
            pass

    def get_history_path(self) -> str:
        """
        Get the path to the chat history file.

        Returns:
            Path to the chat history file
        """
        import sys
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            path = os.path.expanduser("~/.local/share/chatybot/test")
        else:
            path = os.path.expanduser("~/.local/share/chatybot")
        os.makedirs(path, exist_ok=True)
        return os.path.join(path, ".chat_history")

    def save_input_history(self) -> None:
        """Save input history to a file before exiting."""
        if self.input_history:
            with open(self.get_history_path(), "w") as f:
                f.write("\n".join(self.input_history))

    def load_input_history(self) -> None:
        """Load input history from file."""
        try:
            with open(self.get_history_path(), "r") as f:
                self.input_history = [
                    line.strip() for line in f if line.strip()
                ]
            # Set up readline history
            if readline:
                for line in self.input_history:
                    try:
                        readline.add_history(line)
                    except (ValueError, AttributeError):
                        pass
        except FileNotFoundError:
            pass

    def input_history_completer(self, text: str, state: int) -> str | None:
        """
        Completer function for readline to navigate input history.

        Args:
            text: Current input text
            state: Current state in the completion

        Returns:
            Next matching history item or None
        """
        if state == 0:
            # Filter history based on text
            self.input_history_matches = [
                h for h in self.input_history if h.startswith(text)
            ]
            self.input_history_index = 0
        else:
            self.input_history_index += 1

        if self.input_history_index < len(self.input_history_matches):
            return self.input_history_matches[self.input_history_index]
        return None

    def search_input_history(self, search_term: str) -> list[str]:
        """
        Search input history for commands containing the search term.

        Args:
            search_term: Term to search for in history

        Returns:
            List of matching history items (last 5)
        """
        if not search_term:
            return []

        # Search for items containing the search term (case insensitive)
        matches = [
            item for item in reversed(self.input_history) 
            if search_term.lower() in item.lower()
        ][:5]  # Get last 5 matches

        return list(reversed(matches))  # Return in original order (oldest first)

    async def handle_history_command(self, command: str) -> str | None:
        """
        Handle the history search command (!).

        Args:
            command: The full command starting with !

        Returns:
            The selected history item or None if cancelled
        """
        if not command.startswith("!"):
            return None

        # Extract search term (everything after the !)
        search_term = command[1:].strip()

        if not search_term:
            print("Usage: ! <search_term>")
            return None

        # Search history
        matches = self.search_input_history(search_term)

        if not matches:
            print(f"No history items found containing '{search_term}'")
            return None

        # Display matches
        prompt_prefix = self.i18n.get_ui_string("chat_prompt", "chat --> ").rstrip()
        print(f"\n{prompt_prefix}! {search_term}")
        print()
        for i, match in enumerate(matches, 1):
            print(f"   {i}. {match}")

        # Get user selection
        while True:
            choice = input("pick num or q to cancel: ").strip().lower()
            
            if choice == 'q':
                return None
            
            try:
                choice_num = int(choice)
                if 1 <= choice_num <= len(matches):
                    return matches[choice_num - 1]
                else:
                    print(f"Please enter a number between 1 and {len(matches)} or 'q' to cancel.")
            except ValueError:
                print(f"Please enter a number between 1 and {len(matches)} or 'q' to cancel.")

    def get_openai_client(self, model_alias: str) -> AsyncOpenAI:
        """
        Creates an openai.AsyncOpenAI client instance based on the model's config.

        Args:
            model_alias: The model alias to get client for

        Returns:
            AsyncOpenAI client instance

        Raises:
            ValueError: If model alias is not found or API key is missing
        """
        model_config = self.config_manager.get_model_config(model_alias)

        from .env_utils import resolve_api_key
        api_key_env = model_config.get("api_key", "")
        api_key = resolve_api_key(api_key_env)

        # Bypass strict API key requirement for local models/Ollama
        if not api_key:
            base_url = model_config.get("base_url", "")
            if (
                api_key_env.upper() in ["OLLAMA", "NONE", "DUMMY", "LOCAL"]
                or "localhost" in base_url
                or "127.0.0.1" in base_url
            ):
                api_key = "dummy-key-for-local"
            else:
                raise ValueError(
                    f"API key not found for model alias '{model_alias}'. "
                    f"Please set the '{api_key_env}' environment variable (e.g. export {api_key_env}=\"...\" or run 'chatybot --setup-keys')."
                )

        base_url = model_config.get("base_url")

        if not hasattr(self, "_openai_clients"):
            self._openai_clients = {}

        client_key = f"{model_alias}:{api_key}:{base_url}"
        if client_key in self._openai_clients:
            return self._openai_clients[client_key]

        client = AsyncOpenAI(api_key=api_key, base_url=base_url or None)
        self._openai_clients[client_key] = client
        return client

    @staticmethod
    def _tool_sort_key(t: Any) -> str:
        """Stable sort key for tool definitions across payload shapes.

        Handles OpenAI-style ({"function": {"name": ...}}), Anthropic-style
        ({"name": ...}), non-dict tool objects, and malformed entries so the
        tools payload serializes byte-identically across turns (a prerequisite
        for automatic prefix caching).
        """
        if isinstance(t, dict):
            return str((t.get("function") or {}).get("name") or t.get("name") or "")
        fn = getattr(t, "function", None)
        return str(getattr(fn, "name", None) or getattr(t, "name", None) or "")

    @staticmethod
    def _apply_anthropic_breakpoints(kwargs: dict[str, Any]) -> None:
        """Inject cache_control breakpoints for Anthropic models (via OpenRouter).

        Places an ephemeral breakpoint on the LAST tool definition (caching the
        system prompt + tool/MCP schema suite) and on the system message.
        Both mutations deep-copy the mutated container so the caller's
        conversation history is never modified in place - in-place tagging
        would accumulate cache_control markers across turns and eventually
        exceed Anthropic's 4-breakpoint limit.

        Known gap (see doc/proposal §2.4): conversation-history turns are not
        breakpoint-cached; only the prefix through system + tools is.
        """
        tools = kwargs.get("tools")
        if tools and isinstance(tools, list):
            tools_copy = list(tools)
            last_tool = tools_copy[-1]
            if isinstance(last_tool, dict):
                last_tool = copy.deepcopy(last_tool)
                last_tool["cache_control"] = {"type": "ephemeral"}
                tools_copy[-1] = last_tool
                kwargs["tools"] = tools_copy

        messages = kwargs.get("messages")
        if messages and isinstance(messages, list) and messages and isinstance(messages[0], dict) and messages[0].get("role") == "system":
            system_msg = copy.deepcopy(messages[0])
            content = system_msg.get("content")
            if isinstance(content, str):
                system_msg["content"] = [
                    {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                ]
            elif isinstance(content, list) and content and isinstance(content[-1], dict):
                content = copy.deepcopy(content)
                content[-1] = dict(content[-1])
                content[-1]["cache_control"] = {"type": "ephemeral"}
                system_msg["content"] = content
            else:
                system_msg = None
            if system_msg is not None:
                kwargs["messages"] = [system_msg] + list(messages[1:])

    def _resolve_prompt_cache_key(self, model_config: dict[str, Any]) -> str | None:
        """Resolve the prompt cache key according to the priority hierarchy.

        1. Explicit disable (per-model config, global [default] config, or /cachekey off)
        2. ChatDSL protected variable ${PROMPT_CACHE_KEY}
        3. Manual user command (/cachekey set <name>)
        4. Per-model prompt_cache_key override in chat_config.toml
        5. Active session binding (default)
        6. Profile fallback for non-session queries
        """
        # 1. Disabled explicitly (runtime toggle wins; then per-model, then [default])
        if getattr(self, "prompt_caching_disabled", False):
            return None
        if model_config.get("prompt_caching") is False:
            return None
        if self.config_manager.prompt_caching_default is False:
            return None

        # 2. ChatDSL protected variable override (${PROMPT_CACHE_KEY})
        script_var = None
        if self.buffer_manager is not None:
            script_var = self.buffer_manager.get_script_var("PROMPT_CACHE_KEY")
        if script_var and str(script_var).strip():
            return str(script_var).strip()

        # 3. Manual user command override (/cachekey set <name>)
        if getattr(self, "custom_cache_key", None):
            return self.custom_cache_key

        # 4. Model configuration override in chat_config.toml
        config_key = model_config.get("prompt_cache_key")
        if config_key and str(config_key).strip():
            return str(config_key).strip()

        # 5. Active session binding (default)
        if self.active_session_id:
            return f"chatybot-{self.active_session_id}"

        # 6. Profile fallback for non-session queries
        active_profile = getattr(self, "active_profile_name", None) or "general"
        return f"chatybot-profile-{active_profile}"

    def _apply_prompt_caching(self, kwargs: dict[str, Any], model_config: dict[str, Any]) -> None:
        """Provider-aware prompt caching payload adaptation.

        - Mistral: top-level prompt_cache_key in extra_body.
        - OpenRouter: session_id sticky routing + prompt_cache_key passthrough;
          normalized cache_control breakpoints for Claude models.
        - OpenAI / DeepSeek / Gemini / vLLM / Ollama: standard payload; caching
          is automatic and depends only on prefix stability.
        """
        cache_key = self._resolve_prompt_cache_key(model_config)
        self.last_prompt_cache_key = cache_key
        if not cache_key:
            return

        provider = detect_provider(model_config)
        is_mistral = provider == "mistral"
        is_openrouter = provider == "openrouter"
        model_name_lower = (model_config.get("name") or "").lower()

        # Prefix stabilization: serialize tools deterministically regardless of
        # provider, whenever a tools payload is present.
        if isinstance(kwargs.get("tools"), list):
            kwargs["tools"] = sorted(kwargs["tools"], key=self._tool_sort_key)

        if is_mistral:
            kwargs.setdefault("extra_body", {})["prompt_cache_key"] = cache_key
        elif is_openrouter:
            extra = kwargs.setdefault("extra_body", {})
            # OpenRouter native session_id activates sticky routing on request #1,
            # pinning the upstream provider instance for the conversation.
            if self.active_session_id:
                extra["session_id"] = f"chatybot-{self.active_session_id}"
            # Honored by Mistral upstreams; serves as the sticky-routing fallback.
            extra["prompt_cache_key"] = cache_key
            # Claude models: inject normalized cache_control breakpoints.
            if "claude" in model_name_lower:
                self._apply_anthropic_breakpoints(kwargs)
        # OpenAI / DeepSeek / vLLM / Gemini: no payload changes needed.


    # Default cache multipliers (read_multiplier, write_multiplier) relative to
    # base input cost per mtok. Read multiplier is the fraction paid for cached
    # tokens (e.g. 0.10 means 90% discount); write multiplier is the factor paid
    # for cache creation (e.g. 1.25 means a 25% surcharge).
    _CACHE_RATE_DEFAULTS: dict[str, tuple[float, float]] = {
        "mistral":   (0.10, 1.00),
        "anthropic": (0.10, 1.25),   # 5-min ephemeral TTL
        "deepseek":  (0.10, 1.00),
        "openai":    (0.50, 1.00),   # conservative baseline for <= GPT-5.5
        "gemini":    (0.25, 1.00),   # implicit caching
    }
    _CACHE_RATE_FALLBACK: tuple[float, float] = (0.50, 1.00)

    def _resolve_cache_multipliers(self, model_config: dict[str, Any]) -> tuple[float, float]:
        """Resolve (read_multiplier, write_multiplier) for prompt caching.

        Explicit model_config fields override vendor defaults. For OpenRouter,
        the upstream provider prefix from the model name (e.g. 'mistralai/...',
        'anthropic/...') is resolved so upstream cache rates apply.
        """
        def _parse_float(val: Any) -> float | None:
            if val is None:
                return None
            try:
                f = float(val)
                return f if f >= 0 else None
            except (ValueError, TypeError):
                return None

        cfg_read = _parse_float(model_config.get("cache_read_multiplier"))
        cfg_write = _parse_float(model_config.get("cache_write_multiplier"))

        from .config_model import detect_provider

        model_name = (model_config.get("name") or "").lower()
        detected = detect_provider(model_config)
        target_vendor = detected
        if detected == "google":
            target_vendor = "gemini"
        elif detected == "openrouter":
            # For OpenRouter, detect the upstream provider from the model name prefix
            prefix = model_name.split("/", 1)[0] if "/" in model_name else model_name
            if "mistral" in prefix:
                target_vendor = "mistral"
            elif "anthropic" in prefix:
                target_vendor = "anthropic"
            elif "deepseek" in prefix:
                target_vendor = "deepseek"
            elif "openai" in prefix:
                target_vendor = "openai"
            elif "google" in prefix:
                target_vendor = "gemini"
            else:
                target_vendor = "openrouter"

        default_read, default_write = self._CACHE_RATE_DEFAULTS.get(
            target_vendor, self._CACHE_RATE_FALLBACK
        )
        resolved_read = cfg_read if cfg_read is not None else default_read
        resolved_write = cfg_write if cfg_write is not None else default_write
        return resolved_read, resolved_write
    compute_hit_pct = staticmethod(compute_hit_pct)

    def _compute_cache_net_savings(
        self, model_config: dict[str, Any], cached_tokens: int, cache_write_tokens: int
    ) -> float | None:
        """Net financial benefit of prompt caching for one completion, in USD.

        Requires a known base input price via model config
        (``input_cost_per_mtok``, USD per million tokens). Returns None when the
        price is unknown so callers can omit savings instead of guessing.
        """
        cost_per_mtok = model_config.get("input_cost_per_mtok")
        try:
            cost_per_mtok = float(cost_per_mtok) if cost_per_mtok is not None else None
        except (ValueError, TypeError):
            return None
        if not cost_per_mtok or cost_per_mtok <= 0:
            return None

        read_mult, write_mult = self._resolve_cache_multipliers(model_config)
        saved_on_reads = cached_tokens * cost_per_mtok * (1.0 - read_mult) / 1_000_000
        paid_for_writes = cache_write_tokens * cost_per_mtok * max(0.0, write_mult - 1.0) / 1_000_000
        return saved_on_reads - paid_for_writes

    def _loop_cache_call_metrics(self) -> dict[str, Any]:
        """Per-API-call cache telemetry snapshot for agentic loop records.

        Reads the telemetry captured by the most recent completion. In
        streaming mode the provider usage is not parsed, so all counters
        degrade to 0.
        """
        prompt_tokens = int(getattr(self, "last_prompt_tokens", 0) or 0)
        cached = int(getattr(self, "last_cached_tokens", 0) or 0)
        written = int(getattr(self, "last_cache_write_tokens", 0) or 0)
        return {
            "prompt_tokens": prompt_tokens,
            "cached_tokens": cached,
            "cache_write_tokens": written,
            "hit_pct": compute_hit_pct(cached, prompt_tokens, round_digits=1, none_on_zero=True),
        }

    def _accumulate_loop_cache(self, totals: dict[str, Any]) -> None:
        """Fold the most recent completion's cache metrics into loop totals."""
        metrics = self._loop_cache_call_metrics()
        totals["api_calls"] += 1
        for key in ("prompt_tokens", "cached_tokens", "cache_write_tokens"):
            totals[key] += metrics[key]

    def _reset_session_cache_stats(self) -> None:
        """Reset the session-scoped cache hit-rate accumulators.

        Called whenever the active session changes (creation, /session start|
        new|use) so 'Session Hit Rate' in /cachekey status describes the
        active session only, never a mix of sessions from this process.
        """
        self.session_cached_tokens = 0
        self.session_cache_write_tokens = 0
        self.session_prompt_tokens = 0

    @staticmethod
    def _is_missing_reasoning_error(e: Exception) -> bool:
        """Detect the strict-template 400 that demands reasoning in past turns."""
        msg = str(e).lower()
        return (
            "missing" in msg
            and "reasoning" in msg
            and ("allow_missing_thinking" in msg or "reasoning_content" in msg)
        )

    async def _create_with_reasoning_retry(self, client, kwargs: dict):
        """Call create(); if the server rejects stripped reasoning and
        reasoning_history_mode is 'auto', retry with allow_missing_thinking=true
        and backfilled reasoning_content on prior assistant messages."""
        model_name = str(kwargs.get("model", "")).strip()
        try:
            return await client.chat.completions.create(**kwargs)
        except Exception as e:
            if (
                self.reasoning_history_mode == "auto"
                and self._is_missing_reasoning_error(e)
            ):
                print(
                    "[Reasoning history: server requires thinking in past turns. "
                    "Retrying with allow_missing_thinking=true and reasoning_content fallback...]"
                )
                retry_kwargs = copy.deepcopy(kwargs)
                # Pass both top-level and extra_body chat_template_kwargs for broad engine compatibility
                retry_kwargs.setdefault("extra_body", {}).setdefault(
                    "chat_template_kwargs", {}
                )["allow_missing_thinking"] = True
                
                # Also ensure all historical assistant turns in retry_kwargs['messages'] have reasoning_content
                # populated (Beam/vLLM template check: message.reasoning_content or message.thinking)
                if "messages" in retry_kwargs and isinstance(retry_kwargs["messages"], list):
                    for msg in retry_kwargs["messages"]:
                        if isinstance(msg, dict) and msg.get("role") == "assistant":
                            if not (msg.get("reasoning_content") or msg.get("thinking") or msg.get("reasoning")):
                                thinking_text, _ = self._extract_thinking_tokens(msg.get("content", ""))
                                msg["reasoning_content"] = thinking_text if thinking_text else " "

                try:
                    res = await client.chat.completions.create(**retry_kwargs)
                    if model_name:
                        self._models_needing_missing_thinking.add(model_name)
                    return res
                except Exception as inner_e:
                    # If still rejected, check if server strictly demands reasoning_content
                    # (some servers require reasoning_content specifically rather than thinking/reasoning)
                    if self._is_missing_reasoning_error(inner_e):
                        changed = False
                        for msg in retry_kwargs.get("messages", []):
                            if isinstance(msg, dict) and msg.get("role") == "assistant":
                                if not msg.get("reasoning_content"):
                                    # Map alternate field or backfill single space
                                    msg["reasoning_content"] = (
                                        msg.get("thinking") or msg.get("reasoning") or " "
                                    )
                                    changed = True
                        if changed:
                            res = await client.chat.completions.create(**retry_kwargs)
                            if model_name:
                                self._models_needing_missing_thinking.add(model_name)
                            return res
                    raise
            raise

    async def chat_completion(self, prompt: str, stream: bool = False) -> str:
        """
        Send a prompt to the OpenAI API and return the response.

        Args:
            prompt: The prompt to send
            stream: Whether to stream the response

        Returns:
            The model's response
        """
        model_alias = self.config_manager.active_model_alias
        model_config = self.config_manager.get_model_config(model_alias)

        # Command verb validation for string prompts (applies to all model types)
        if not isinstance(prompt, list):
            stripped_prompt = prompt.lstrip()
            if stripped_prompt and not stripped_prompt.startswith(("/", '"', "'", "\u201c", "\u2018")):
                match = re.match(r"^([a-zA-Z0-9_]+)", stripped_prompt)
                if match:
                    first_word = match.group(1)
                    canonical_word = first_word.lower()
                    if hasattr(self, "i18n"):
                        resolved = self.i18n.resolve_command("/" + canonical_word)
                        if resolved.startswith("/"):
                            canonical_word = resolved[1:]
                    if self.matcher.pattern.fullmatch(canonical_word):
                        print(
                            f"Error command verb at beginning:  {first_word} - use escape / sequence or use quotes around command verb to send to LLM"
                        )
                        return ""

        # Apple Foundation Model - on-device, non-OpenAI path
        if model_config.get("type") == "apple_fm":
            return await self._apple_fm_completion(prompt, stream=stream)

        # Batch-only model selected: interactive chat is disabled (mode
        # semantics mirror image/audio; switch back with /model <chat-alias>)
        if model_config.get("batch", False):
            print(f"Error: current model '{model_alias}' is a batch-only model "
                  "(asynchronous provider Batch API).")
            print("  Use /batch commands for bulk jobs, or switch back to an "
                  "interactive model with /model <chat-alias>.")
            return ""

        # Eager session creation: create the session before the first
        # completion so the prompt cache key binds to the session
        # (chatybot-{model}_{date}) from the very first query instead of
        # starting on the profile fallback key and switching after the first
        # turn completes. Mirrors the conditions under which
        # append_session_turn would otherwise create the session.
        if (
            self.session_mode != "off"
            and self.enable_chat_history
            and not self.in_tool_loop
            and self.active_session_id is None
            and isinstance(prompt, str)
        ):
            self._ensure_active_session(prompt)

        client = self.get_openai_client(model_alias)
        model_name = model_config["name"]

        if isinstance(prompt, list):
            messages = copy.deepcopy(prompt)
        else:
            # Replace placeholders in the prompt - returns (text, image_list)
            full_prompt, image_list = self.buffer_manager.replace_placeholders(prompt)

            # Prepare the prompt with file buffer and prompt buffer if available
            if self.buffer_manager.prompt_buffer:
                full_prompt = self.buffer_manager.prompt_buffer + "\n\n" + full_prompt
            if self.buffer_manager.file_buffer:
                full_prompt = f"File:\n{self.buffer_manager.file_buffer}\n\n{full_prompt}"

            # Inject tool context if tool mode is enabled
            effective_tool_context = self.live_tool_context or self.tool_context
            if self.tool_mode and effective_tool_context:
                full_prompt = effective_tool_context + "\n\n" + full_prompt

            # Add code-only instruction if flag is set
            if self.code_only_flag:
                full_prompt = (
                    "Do not explain or describe the code - generate the code requested only. "
                    + full_prompt
                )

            # Prepare messages for chat completion including past chat history
            messages = []
            if self.enable_chat_history and self.chat_history:
                mode = self.reasoning_history_mode
                for past_p, past_r in self.chat_history:
                    messages.append({"role": "user", "content": past_p})
                    if mode == "keep":
                        # Preserve raw thinking tags inside assistant content
                        messages.append({"role": "assistant", "content": past_r})
                        continue
                    # Extract thinking content using the robust extractor that
                    # handles unclosed blocks (interrupted streams), then strip.
                    thinking_text, clean_r = self._extract_thinking_tokens(past_r)
                    if not clean_r and past_r:
                        clean_r = past_r
                    asst_msg: dict = {"role": "assistant", "content": clean_r}
                    if mode == "field":
                        asst_msg["reasoning_content"] = thinking_text if thinking_text else " "
                    messages.append(asst_msg)

            # For multimodal (vision) models, use content array with text + images
            if image_list:
                content_parts = [{"type": "text", "text": full_prompt}]
                content_parts.extend(image_list)
                messages.append({"role": "user", "content": content_parts})
            else:
                messages.append({"role": "user", "content": full_prompt})

        provider = detect_provider(model_config)
        is_nvidia = (
            provider == "nvidia"
            or "nvidia" in model_name.lower()
        )
        is_reasoning_model = is_nvidia or "qwen" in model_name.lower() or "glm" in model_name.lower()

        current_system_message = self.config_manager.system_message
        effective_tool_context = self.live_tool_context or self.tool_context
        if self.tool_mode and effective_tool_context:
            if isinstance(prompt, list):
                if current_system_message:
                    current_system_message = effective_tool_context + "\n\n" + current_system_message
                else:
                    current_system_message = effective_tool_context

            # Append agentic prompt instruction whenever tool_mode is enabled
            instr = self.live_agentic_instructions or self.agentic_instructions or self.default_agentic_instructions
            agentic_prompt = f"\n\n{instr}"
            if current_system_message:
                current_system_message += agentic_prompt
            else:
                current_system_message = instr

        if is_reasoning_model and not self.reasoning_mode:
            if current_system_message:
                current_system_message += "\ndetailed thinking off"
            else:
                current_system_message = "detailed thinking off"

        # Handle system prompts for Gemma models
        #print("testing.... gemma4")
        
        is_gemma_4 = "gemma4" in model_name.lower()
        is_old_gemma = "gemma" in model_name.lower() and not is_gemma_4

        # Check for gemma4 thoughtstyle with reasoning off
        if (not self.reasoning_mode and self.thoughtstyle == "gemma4" and is_gemma_4):
            # Append gemma4 specific instructions to existing system prompt
            gemma4_suffix = " disable reasoning and thought. </thought off>"
            if current_system_message:
                current_system_message += gemma4_suffix
            else:
                current_system_message = "you are a helpful assitant." + gemma4_suffix
            # Prefix user prompt with <no thought>
            messages[0]["content"] = f"<no thought> {messages[0]['content']}"

        # Check for nanbeige thoughtstyle
        if self.thoughtstyle == "nanbeige":
            # Wrap user prompt with nanbeige specific formatting
            messages[0]["content"] = f"<think> </think> {messages[0]['content']} response answer only, final answer only. skip thought generation /no_think /response"

        # Check for nanbeige_code thoughtstyle
        if self.thoughtstyle == "nanbeige_code":
            # Wrap user prompt with nanbeige_code specific formatting
            messages[0]["content"] = f"<think></think> {messages[0]['content']}, no comentary or explaination. use response tokens only. code only, code only"

        if getattr(self, 'in_tool_loop', False) and messages:
            for msg in reversed(messages):
                if msg.get("role") == "user":
                    content = msg.get("content", "")
                    if isinstance(content, str) and "Do not output any more tool calls" in content:
                        break
                    reminder = "\n\n(Reminder: If you need to perform additional tool actions, output ONLY the JSON tool call(s) wrapped in ```json and ``` code fences without surrounding conversational text. If you have finished all tool executions, provide your final response in natural language.)"
                    if isinstance(content, str):
                        msg["content"] = content + reminder
                    elif isinstance(content, list):
                        msg["content"].append({"type": "text", "text": reminder})
                    break

        # Skills injection: match triggers and inject skill content + tool config
        if not isinstance(prompt, list):
            current_system_message = self._inject_skills(current_system_message or "", prompt)

        if is_old_gemma:
            # Fallback: Prepend system message to the user message for older Gemma models
            if current_system_message:
                messages[0]["content"] = f"{current_system_message}\n\n{messages[0]['content']}"
        else:
            # Standard behavior: Use the system role (works for gemma-4 and all non-gemma models)
            if current_system_message:
                messages.insert(0, {"role": "system", "content": current_system_message})

        # Apply context limits, auto-truncation, and warnings
        if hasattr(self, "context_limiter"):
            effective_limit = self.context_limiter.context_limit or model_config.get("context_limit")
            if effective_limit:
                total_tokens = self.context_limiter.count_tokens_messages(messages)
                if self.context_limiter.auto_truncate:
                    target_limit = int(effective_limit * (self.context_limiter.truncate_pct / 100.0))
                    if total_tokens > target_limit:
                        messages, did_truncate = self.context_limiter.truncate_messages(messages, effective_limit)
                        if did_truncate:
                            print("[Note: Earlier messages were truncated to fit the context limit.]")
                            total_tokens = self.context_limiter.count_tokens_messages(messages)
                
                warning_msg = self.context_limiter.check_warnings(total_tokens, effective_limit)
                if warning_msg:
                    print(warning_msg)

        # Prepare completion parameters
        temp = (
            self.temperature
            if self.temperature is not None
            else model_config.get("temperature", 0.7)
        )
        kwargs = {
            "model": model_name,
            "messages": messages,
            "temperature": temp,
        }

        # Add optional parameters if defined globally or in model config
        mt = (
            self.config_manager.max_tokens
            if self.config_manager.max_tokens is not None
            else model_config.get("max_tokens")
        )
        if mt is not None:
            kwargs["max_tokens"] = mt

        is_mistral = provider == "mistral"
        is_openai_official = provider == "openai"
        is_google = provider == "google"
        is_bytez = provider == "bytez"

        tp = None if self.top_p in ("off", "none", "disable", False) else (self.top_p if self.top_p is not None else model_config.get("top_p"))
        if tp is not None:
            if is_nvidia:
                kwargs.setdefault("extra_body", {}).setdefault("nvext", {})["top_p"] = (
                    tp
                )
            else:
                kwargs["top_p"] = tp

        fp = None if self.freq_penalty in ("off", "none", "disable", False) else (self.freq_penalty if self.freq_penalty is not None else model_config.get("frequency_penalty"))
        if fp is not None:
            kwargs["frequency_penalty"] = fp

        pp = None if self.pres_penalty in ("off", "none", "disable", False) else (self.pres_penalty if self.pres_penalty is not None else model_config.get("presence_penalty"))
        if pp is not None:
            kwargs["presence_penalty"] = pp

        # Add explicit reasoning control for models that support it (e.g. SiliconFlow Qwen, GLM models)
        if any(k in model_name.lower() for k in ["qwen", "glm"]) and not self.reasoning_mode:
            kwargs.setdefault("extra_body", {})["enable_reasoning"] = False

        # Add reasoning_effort / reasoning_strength if set
        # Supported by:
        # - Meta Muse Glimmer: via extra_body.chat_template_kwargs.reasoning_strength (low, medium, high, xhigh)
        # - OpenAI (o1, o3): via top-level reasoning_effort
        # - Mistral (mistral-small-latest, mistral-medium-3.5, mistral-medium-2604, magistral, devstral): via top-level reasoning_effort
        # - GLM models: via top-level reasoning_effort or extra_body
        if self.reasoning_effort is not None:
            active_alias_lower = (self.config_manager.active_model_alias or "").lower()
            is_muse_model = any(x in model_name.lower() for x in ["muse", "glimmer"]) or any(x in active_alias_lower for x in ["muse", "glimmer"])
            if is_muse_model:
                kwargs.setdefault("extra_body", {}).setdefault("chat_template_kwargs", {})["reasoning_strength"] = self.reasoning_effort
            elif is_openai_official or provider == "openrouter":
                # OpenAI and OpenRouter support reasoning_effort at top level
                kwargs["reasoning_effort"] = self.reasoning_effort
            elif is_mistral:
                # Mistral supports reasoning_effort at top level for reasoning models
                # Check if model name suggests it's a reasoning model
                if any(x in model_name.lower() for x in ["mistral-small-latest", "mistral-medium-3.5", "mistral-medium-2604", "magistral", "devstral", "glm"]):
                    kwargs["reasoning_effort"] = self.reasoning_effort
            else:
                # Fallback for GLM or reasoning models on custom endpoints
                if any(x in model_name.lower() for x in ["glm", "reasoning"]):
                    kwargs["reasoning_effort"] = self.reasoning_effort

        omit_tk = model_config.get("omit_top_k", False)
        if self.top_k in ("off", "none", "disable", False):
            tk = None
        elif self.top_k is not None:
            tk = self.top_k
        elif not omit_tk:
            tk = model_config.get("top_k")
        else:
            tk = None

        if tk is not None:
            if is_nvidia:
                kwargs.setdefault("extra_body", {}).setdefault("nvext", {})["top_k"] = (
                    tk
                )
            elif (
                not is_mistral
                and not is_openai_official
                and not is_google
                and not is_bytez
            ):
                # Mistral, OpenAI official, Google Gemini, and Bytez APIs reject top_k as an extra input.
                # Only add for other providers (OpenRouter, etc.)
                kwargs.setdefault("extra_body", {})["top_k"] = tk

        # Seed handling
        current_seed = None
        if self.seed_config is not None:
            if self.seed_config == "time":
                current_seed = int(time.time())
            elif (
                isinstance(self.seed_config, tuple) and self.seed_config[0] == "random"
            ):
                current_seed = random.randint(self.seed_config[1], self.seed_config[2])
            else:
                try:
                    current_seed = int(self.seed_config)
                except (ValueError, TypeError):
                    current_seed = None

        if current_seed is not None:
            if is_google or is_bytez:
                # Google Gemini and Bytez endpoints do not support 'seed' and reject it
                print(
                    f"Warning: Seed parameter is not supported by {'Google' if is_google else 'Bytez'} API. Skipping."
                )
            else:
                print(f"Using seed: {current_seed}")
                if is_mistral:
                    # Mistral official API expects 'random_seed' instead of 'seed'
                    kwargs.setdefault("extra_body", {})["random_seed"] = current_seed
                else:
                    kwargs["seed"] = current_seed

        # Provider-aware prompt caching: resolve the cache key, inject
        # provider-specific fields (Mistral prompt_cache_key, OpenRouter
        # session_id sticky routing, Anthropic cache_control breakpoints),
        # and serialize tools deterministically for prefix caching.
        self._apply_prompt_caching(kwargs, model_config)

        try:
            start_time = time.time()

            if self.trace_raw_payload:
                payload_str = ""
                try:
                    payload_str = json.dumps(kwargs, indent=2)
                except TypeError:
                    payload_str = str(kwargs)
                payload_bytes = payload_str.encode('utf-8')
                size_bytes = len(payload_bytes)
                size_kb = size_bytes / 1024
                est_tokens = max(1, int(size_bytes / 4))
                size_info = f"Size: {size_bytes} bytes ({size_kb:.2f} KB) | Est. Tokens: ~{est_tokens} (industry avg)"

                print("Payload:")
                print("-----------------------------")
                print(payload_str)
                print("---- end of payload ---")
                print(size_info)

                log_content = f"Payload:\n---------------------\n{payload_str}\n---- end of payload ---\n{size_info}"
                self.logging_manager.log_message(log_content)


            # Capture payload for debug mode
            if self.debug_payload_mode:
                if self.script_context:
                    print("Warning: /debug payload is not allowed in script context. Skipping.")
                    self.debug_payload_mode = False
                else:
                    import os
                    import subprocess
                    import tempfile

                    self.debug_payload_data = kwargs.copy()

                    # Create a temporary file with the payload
                    temp_file = tempfile.NamedTemporaryFile(
                        mode='w+',
                        suffix='.json',
                        delete=False,
                        encoding='utf-8'
                    )

                    try:
                        # Write the payload to the temp file
                        json.dump(self.debug_payload_data, temp_file, indent=2)
                        temp_file.flush()

                        print(f"\nPayload captured and saved to: {temp_file.name}")
                        print("Opening in editor...")

                        # Determine the editor to use
                        editor = os.environ.get('EDITOR', 'vi')

                        # Open the file in the editor
                        subprocess.run([editor, temp_file.name])

                        # After editing, read the modified payload
                        with open(temp_file.name, 'r', encoding='utf-8') as f:
                            modified_payload = json.load(f)

                        # Update kwargs with the modified payload
                        kwargs.update(modified_payload)

                        print(f"\nUsing modified payload from: {temp_file.name}")

                    except Exception as e:
                        print(f"Error in debug payload mode: {e!s}")
                        self.debug_payload_mode = False
                    finally:
                        # Clean up and reset debug mode
                        temp_file.close()
                        try:
                            os.unlink(temp_file.name)
                        except OSError:
                            pass
                        self.debug_payload_mode = False

            # Clean assistant messages to ensure they are not empty and handle reasoning fields
            cleaned_messages = []
            mode = getattr(self, "reasoning_history_mode", "auto")
            for msg in kwargs.get("messages", []):
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    content = msg.get("content") or ""
                    clean_content = content
                    thinking_text = msg.get("reasoning_content") or msg.get("thinking") or msg.get("reasoning")
                    
                    if isinstance(content, str):
                        if not thinking_text and ("<think>" in content or "<thought>" in content or "<thinking>" in content):
                            extracted_think, stripped_content = self._extract_thinking_tokens(content)
                            if extracted_think:
                                thinking_text = extracted_think
                                if mode != "keep":
                                    clean_content = stripped_content

                        if not clean_content.strip() and not msg.get("tool_calls"):
                            clean_content = "[No response content]"
                    
                    updated_msg = dict(msg)
                    updated_msg["content"] = clean_content
                    if mode == "field":
                        updated_msg["reasoning_content"] = thinking_text if thinking_text else " "
                    elif thinking_text and mode not in ("auto", "strip", "keep"):
                        updated_msg["reasoning_content"] = thinking_text
                    cleaned_messages.append(updated_msg)
                else:
                    cleaned_messages.append(msg)

            # If this model was previously detected as needing allow_missing_thinking, apply up front
            model_key = str(kwargs.get("model", "")).strip()
            if mode == "auto" and model_key and model_key in self._models_needing_missing_thinking:
                kwargs.setdefault("extra_body", {}).setdefault(
                    "chat_template_kwargs", {}
                )["allow_missing_thinking"] = True
                for msg in cleaned_messages:
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        if not (msg.get("reasoning_content") or msg.get("thinking") or msg.get("reasoning")):
                            thinking_text, _ = self._extract_thinking_tokens(msg.get("content", ""))
                            msg["reasoning_content"] = thinking_text if thinking_text else " "

            kwargs["messages"] = cleaned_messages

            tps_records = []
            think_tokens_estimate = 0
            regular_tokens_estimate = 0

            if stream:
                kwargs["stream"] = True
                response = await self._create_with_reasoning_retry(client, kwargs)
                
                # Reset debug response flags in streaming mode (not supported for streams)
                if self.debug_response_mode or self.debug_response_raw:
                    print("\n[DEBUG] Response debugging is only supported in non-streaming mode.")
                    self.debug_response_mode = False
                    self.debug_response_raw = False

                full_reasoning = ""
                full_content = ""
                print("Assistant: ", end="", flush=True)

                buffer = ""
                in_think_block = False
                streaming_tool_calls = {}

                async for chunk in response:
                    chunk_time = time.time()
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta

                    if getattr(delta, "tool_calls", None):
                        for tc in delta.tool_calls:
                            idx = tc.index if tc.index is not None else 0
                            if idx not in streaming_tool_calls:
                                streaming_tool_calls[idx] = {
                                    "id": None,
                                    "name": "",
                                    "arguments": ""
                                }
                            if tc.id:
                                streaming_tool_calls[idx]["id"] = tc.id
                            if tc.function:
                                if tc.function.name:
                                    streaming_tool_calls[idx]["name"] += tc.function.name
                                if tc.function.arguments:
                                    streaming_tool_calls[idx]["arguments"] += tc.function.arguments

                    reasoning = getattr(
                        delta, "reasoning_content", getattr(delta, "reasoning", None)
                    )
                    if reasoning:
                        # Handle structured content in reasoning field
                        if isinstance(reasoning, list):
                            for item in reasoning:
                                if isinstance(item, dict):
                                    if item.get("type") == "text":
                                        full_content += item.get("text", "")
                                    elif item.get("type") == "thinking":
                                        thinking_text = item.get("thinking", "")
                                        if isinstance(thinking_text, list):
                                            for t in thinking_text:
                                                if isinstance(t, dict):
                                                    full_reasoning += t.get("text", "")
                                                    if self.show_thinking:
                                                        print(f"\033[90m{t.get('text', '')}\033[0m", end="", flush=True)
                                        elif isinstance(thinking_text, str):
                                            full_reasoning += thinking_text
                                            if self.show_thinking:
                                                print(f"\033[90m{thinking_text}\033[0m", end="", flush=True)
                        else:
                            full_reasoning += reasoning
                            think_tokens_estimate += 1
                            if self.trace_tps_perf:
                                tps_records.append((chunk_time, "think", 1))
                            if self.show_thinking:
                                print(f"\033[90m{reasoning}\033[0m", end="", flush=True)

                    if delta.content:
                        content = delta.content
                        # Handle Mistral's structured content (list of dicts) in streaming
                        if isinstance(content, list):
                            # Extract text from structured content with color coding
                            for item in content:
                                if isinstance(item, dict):
                                    if item.get("type") == "text":
                                        text_content = item.get("text", "")
                                        full_content += text_content
                                        print(text_content, end="", flush=True)
                                    elif item.get("type") == "thinking":
                                        thinking_text = item.get("thinking", "")
                                        if isinstance(thinking_text, list):
                                            for t in thinking_text:
                                                if isinstance(t, dict):
                                                    think_content = t.get("text", "")
                                                    full_reasoning += think_content
                                                    if self.show_thinking:
                                                        print(f"\033[90m{think_content}\033[0m", end="", flush=True)
                                        elif isinstance(thinking_text, str):
                                            full_reasoning += thinking_text
                                            if self.show_thinking:
                                                print(f"\033[90m{thinking_text}\033[0m", end="", flush=True)
                            continue  # Skip the rest of the processing for structured content
                        full_content += content

                        if in_think_block or "<think>" in content or "<thought>" in content:
                            think_tokens_estimate += 1
                            if self.trace_tps_perf:
                                tps_records.append((chunk_time, "think", 1))
                        else:
                            regular_tokens_estimate += 1
                            if self.trace_tps_perf:
                                tps_records.append((chunk_time, "regular", 1))

                        buffer += content
                        while buffer:
                            if not in_think_block:
                                think_idx = buffer.find("<think>")
                                thought_idx = buffer.find("<thought>")
                                
                                # Find the earliest opening tag
                                opening_tag = None
                                opening_idx = -1
                                if think_idx != -1 and thought_idx != -1:
                                    opening_idx = min(think_idx, thought_idx)
                                    opening_tag = "think" if think_idx < thought_idx else "thought"
                                elif think_idx != -1:
                                    opening_idx = think_idx
                                    opening_tag = "think"
                                elif thought_idx != -1:
                                    opening_idx = thought_idx
                                    opening_tag = "thought"
                                
                                if opening_idx != -1:
                                    print(buffer[:opening_idx], end="", flush=True)
                                    if self.show_thinking:
                                        if opening_tag == "think":
                                            print("\033[90m<think>", end="", flush=True)
                                        else:
                                            print("\033[90m<thought>", end="", flush=True)
                                    if opening_tag == "think":
                                        buffer = buffer[opening_idx + len("<think>") :]
                                    else:
                                        buffer = buffer[opening_idx + len("<thought>") :]
                                    in_think_block = True
                                else:
                                    match_len = 0
                                    # Check for partial <think> tag
                                    for i in range(len("<think>") - 1, 0, -1):
                                        if buffer.endswith("<think>"[:i]):
                                            match_len = i
                                            break
                                    # Check for partial <thought> tag
                                    if match_len == 0:
                                        for i in range(len("<thought>") - 1, 0, -1):
                                            if buffer.endswith("<thought>"[:i]):
                                                match_len = i
                                                break
                                    if match_len > 0:
                                        print(buffer[:-match_len], end="", flush=True)
                                        buffer = buffer[-match_len:]
                                        break
                                    else:
                                        print(buffer, end="", flush=True)
                                        buffer = ""
                            else:
                                end_idx = buffer.find("</think>")
                                end_thought_idx = buffer.find("</thought>")
                                
                                # Find the earliest closing tag
                                closing_tag = None
                                closing_idx = -1
                                if end_idx != -1 and end_thought_idx != -1:
                                    closing_idx = min(end_idx, end_thought_idx)
                                    closing_tag = "think" if end_idx < end_thought_idx else "thought"
                                elif end_idx != -1:
                                    closing_idx = end_idx
                                    closing_tag = "think"
                                elif end_thought_idx != -1:
                                    closing_idx = end_thought_idx
                                    closing_tag = "thought"
                                
                                if closing_idx != -1:
                                    if self.show_thinking:
                                        if closing_tag == "think":
                                            print(
                                                buffer[:closing_idx] + "</think>\033[0m",
                                                end="",
                                                flush=True,
                                            )
                                        else:
                                            print(
                                                buffer[:closing_idx] + "</thought>\033[0m",
                                                end="",
                                                flush=True,
                                            )
                                    if closing_tag == "think":
                                        buffer = buffer[closing_idx + len("</think>") :]
                                    else:
                                        buffer = buffer[closing_idx + len("</thought>") :]
                                    in_think_block = False
                                else:
                                    match_len = 0
                                    # Check for partial </think> tag
                                    for i in range(len("</think>") - 1, 0, -1):
                                        if buffer.endswith("</think>"[:i]):
                                            match_len = i
                                            break
                                    # Check for partial </thought> tag
                                    if match_len == 0:
                                        for i in range(len("</thought>") - 1, 0, -1):
                                            if buffer.endswith("</thought>"[:i]):
                                                match_len = i
                                                break
                                    if match_len > 0:
                                        if self.show_thinking:
                                            print(
                                                buffer[:-match_len], end="", flush=True
                                            )
                                        buffer = buffer[-match_len:]
                                        break
                                    else:
                                        if self.show_thinking:
                                            print(buffer, end="", flush=True)
                                        buffer = ""

                if buffer:
                    if in_think_block and self.show_thinking:
                        print(buffer + "\033[0m", end="", flush=True)
                    elif not in_think_block:
                        print(buffer, end="", flush=True)
                elif in_think_block and self.show_thinking:
                    print("\033[0m", end="", flush=True)
                print()  # New line after streaming
                
                if streaming_tool_calls:
                    tool_calls_list = []
                    for idx in sorted(streaming_tool_calls.keys()):
                        tc_data = streaming_tool_calls[idx]
                        tc_name = tc_data["name"]
                        tc_args = tc_data["arguments"]
                        if tc_name:
                            if "." in tc_name:
                                tc_name = tc_name.split(".")[-1]
                            if isinstance(tc_args, str):
                                try:
                                    tc_args = json.loads(tc_args)
                                except json.JSONDecodeError:
                                    pass
                            tool_calls_list.append({
                                "tool": tc_name,
                                "arguments": tc_args
                            })
                    if tool_calls_list:
                        if len(tool_calls_list) == 1:
                            tool_json_block = f"```json\n{json.dumps(tool_calls_list[0])}\n```"
                        else:
                            tool_json_block = f"```json\n{json.dumps(tool_calls_list)}\n```"
                        print(tool_json_block)
                        if full_content:
                            full_content += "\n\n" + tool_json_block
                        else:
                            full_content = tool_json_block
                
                # Build the standardized full response
                if full_reasoning:
                    full_response = f"<think>{full_reasoning}</think>\n\n{full_content}"
                else:
                    full_response = full_content
            else:
                max_retries = 3
                retry_count = 0
                while retry_count < max_retries:
                    response = await self._create_with_reasoning_retry(client, kwargs)
                    if not getattr(response, "choices", None):
                        is_transient = False
                        code = None
                        try:
                            if hasattr(response, "model_dump"):
                                err_dict = response.model_dump().get("error", {})
                                code = err_dict.get("code")
                                msg_lower = str(err_dict.get("message", "")).lower()
                                if code in (502, 503, 504, 429) or "timeout" in msg_lower or "limit" in msg_lower:
                                    is_transient = True
                        except Exception:
                            pass
                        
                        if is_transient and retry_count < max_retries - 1:
                            retry_count += 1
                            sleep_time = 2 ** retry_count
                            print(f"Transient error {code or 'timeout'} encountered. Retrying in {sleep_time}s...")
                            await asyncio.sleep(sleep_time)
                            continue
                    break

                if not getattr(response, "choices", None):
                    error_info = ""
                    try:
                        if hasattr(response, "model_dump"):
                            error_info = json.dumps(response.model_dump(), indent=2)
                        else:
                            error_info = str(response)
                    except Exception:
                        error_info = str(response)
                    raise ValueError(f"API response did not return any choices. Response details: {error_info}")
                message = response.choices[0].message
                if self.debug_response_mode:

                    print("\n--- DEBUG RESPONSE (JSON) ---")
                    try:
                        if hasattr(response, "model_dump"):
                            print(json.dumps(response.model_dump(), indent=2))
                        elif hasattr(response, "model_dump_json"):
                            print(response.model_dump_json(indent=2))
                        else:
                            print(json.dumps(response, indent=2, default=str))
                    except Exception as e:
                        print(f"Error dumping JSON: {e}")
                        print(response)
                    print("--- END DEBUG RESPONSE ---\n")
                    self.debug_response_mode = False
                elif self.debug_response_raw:
                    print("\n--- DEBUG RESPONSE (RAW) ---")
                    print(response)
                    print("--- END DEBUG RESPONSE ---\n")
                    self.debug_response_raw = False
                content = message.content or ""
                if hasattr(message, "tool_calls") and message.tool_calls:
                    tool_calls_list = []
                    for tc in message.tool_calls:
                        tc_name = tc.function.name
                        tc_args = tc.function.arguments
                        if isinstance(tc_args, str):
                            try:
                                tc_args = json.loads(tc_args)
                            except json.JSONDecodeError:
                                pass
                        tool_calls_list.append({
                            "tool": tc_name,
                            "arguments": tc_args
                        })
                    if tool_calls_list:
                        if len(tool_calls_list) == 1:
                            content = f"```json\n{json.dumps(tool_calls_list[0])}\n```"
                        else:
                            content = f"```json\n{json.dumps(tool_calls_list)}\n```"
                reasoning = (
                    getattr(
                        message,
                        "reasoning_content",
                        getattr(message, "reasoning", None),
                    )
                    or ""
                )

                full_response = ""
                if reasoning:
                    if self.show_thinking:
                        print(f"\033[90m{reasoning}\033[0m")
                    # Standardize raw reasoning fields into standard <think> tags in history
                    full_response += f"<think>{reasoning}</think>\n\n"

                # Handle Mistral's structured content (list of dicts with type: 'thinking' or 'text')
                if isinstance(content, list):
                    # Extract text content from the list
                    text_parts = []
                    for item in content:
                        if isinstance(item, dict):
                            if item.get("type") == "text":
                                text_parts.append(item.get("text", ""))
                            elif item.get("type") == "thinking" and self.show_thinking:
                                thinking_text = item.get("thinking", "")
                                if isinstance(thinking_text, list):
                                    # Handle nested thinking list
                                    for t in thinking_text:
                                        if isinstance(t, dict):
                                            text_parts.append(t.get("text", ""))
                                elif isinstance(thinking_text, str):
                                    text_parts.append(thinking_text)
                    content = "".join(text_parts)

                full_response += content

                if not self.show_thinking:
                    print_content = re.sub(
                        r"<think>.*?</think>\s*|<thought>.*?</thought>\s*", "", content, flags=re.DOTALL
                    )
                else:
                    print_content = re.sub(
                        r"(<think>.*?</think>|<thought>.*?</thought>)",
                        r"\033[90m\1\033[0m",
                        content,
                        flags=re.DOTALL,
                    )

                if not print_content.strip() and not (reasoning and self.show_thinking):
                    print("Warning: Received an empty response from the model.")
                elif print_content.strip():
                    print(print_content)

            # Calculate and display metrics
            elapsed_time = time.time() - start_time
            print(f"\nExecution time: {elapsed_time:.2f} seconds")

            out_tokens = 0
            # Reset reasoning token count for this completion; updated below if
            # the provider exposes reasoning token usage.
            self.last_reasoning_tokens = 0
            # Reset prompt-cache telemetry for this completion; updated below
            # when the provider reports cached/write token usage.
            self.last_cached_tokens = 0
            self.last_cache_write_tokens = 0
            self.last_prompt_tokens = 0
            if hasattr(response, "usage") and response.usage:
                def _as_int(value: Any) -> int:
                    # Only accept real numbers: getattr on loosely-typed
                    # response objects can return arbitrary objects.
                    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

                out_tokens = response.usage.completion_tokens
                prompt_tokens = _as_int(response.usage.prompt_tokens)

                # Extract cached-read and cache-write token counts.
                # Standard OpenAI / OpenRouter / DeepSeek schema:
                #   usage.prompt_tokens_details.cached_tokens
                # Anthropic native schema fallback:
                #   usage.cache_read_input_tokens / cache_creation_input_tokens
                cached_tokens = 0
                cache_write_tokens = 0

                try:
                    p_details = getattr(response.usage, "prompt_tokens_details", None)
                    if p_details is not None:
                        cached_tokens = _as_int(getattr(p_details, "cached_tokens", 0))
                        # cache_write_tokens is not part of OpenAI's schema;
                        # some proxies expose it. Degrades to 0 when absent.
                        cache_write_tokens = _as_int(getattr(p_details, "cache_write_tokens", 0))
                    if not cached_tokens:
                        cached_tokens = _as_int(getattr(response.usage, "cache_read_input_tokens", 0))
                    if not cache_write_tokens:
                        cache_write_tokens = _as_int(getattr(response.usage, "cache_creation_input_tokens", 0))
                except (ValueError, TypeError):
                    cached_tokens = 0
                    cache_write_tokens = 0
                self.last_cached_tokens = cached_tokens
                self.last_cache_write_tokens = cache_write_tokens
                self.last_prompt_tokens = prompt_tokens
                # Update cumulative session cache statistics.
                self.session_cached_tokens += cached_tokens
                self.session_cache_write_tokens += cache_write_tokens
                self.session_prompt_tokens += prompt_tokens

                if cached_tokens > 0 or cache_write_tokens > 0:
                    hit_pct = compute_hit_pct(cached_tokens, prompt_tokens)
                    details = f"{cached_tokens} read"
                    if cache_write_tokens > 0:
                        details += f", {cache_write_tokens} write"
                    savings = self._compute_cache_net_savings(model_config, cached_tokens, cache_write_tokens)
                    savings_txt = f", net savings ${savings:.4f}" if savings is not None else ""
                    print(
                        f"Tokens: {prompt_tokens} in ({details} / {hit_pct:.0f}% hit rate), {out_tokens} out{savings_txt}"
                    )
                else:
                    print(
                        f"Input tokens: {prompt_tokens}, Output tokens: {out_tokens}"
                    )

                if self.trace_cache:
                    hit_pct = compute_hit_pct(cached_tokens, prompt_tokens)
                    print(
                        f"[TRACE:CACHE] Key={self.last_prompt_cache_key!r} | "
                        f"In={prompt_tokens} | Read={cached_tokens} ({hit_pct:.0f}%) | "
                        f"Write={cache_write_tokens}"
                    )
                # Capture reasoning token count if the provider reports it
                # (e.g. OpenAI completion_tokens_details.reasoning_tokens).
                try:
                    details = getattr(response.usage, "completion_tokens_details", None)
                    if details is not None:
                        self.last_reasoning_tokens = int(getattr(details, "reasoning_tokens", 0) or 0)
                except (ValueError, TypeError):
                    pass

            if think_tokens_estimate + regular_tokens_estimate > 0 and out_tokens > 0:
                ratio_think = think_tokens_estimate / (
                    think_tokens_estimate + regular_tokens_estimate
                )
                think_t = int(out_tokens * ratio_think)
                reg_t = out_tokens - think_t
            else:
                think_t = think_tokens_estimate
                reg_t = regular_tokens_estimate

            if self.trace_tps:
                tps_think = think_t / elapsed_time if elapsed_time > 0 else 0
                tps_reg = reg_t / elapsed_time if elapsed_time > 0 else 0
                tps_total = (think_t + reg_t) / elapsed_time if elapsed_time > 0 else 0
                print(
                    f"TPS (Total): {tps_total:.2f} (Think: {tps_think:.2f}, Regular: {tps_reg:.2f})"
                )

            if self.trace_tps_perf and tps_records:
                buckets = {}
                for t, typ, count in tps_records:
                    sec_offset = int(t - start_time)
                    if sec_offset not in buckets:
                        buckets[sec_offset] = {"think": 0, "regular": 0}
                    buckets[sec_offset][typ] += count

                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                csv_filename = f"tps+{timestamp}.csv"
                # Avoid overwriting a CSV from the same second.
                counter = 1
                while os.path.exists(csv_filename):
                    csv_filename = f"tps+{timestamp}_{counter}.csv"
                    counter += 1
                try:
                    import csv

                    with open(csv_filename, "w", newline="") as csvfile:
                        writer = csv.writer(csvfile, quoting=csv.QUOTE_ALL)
                        writer.writerow(
                            ["Second", "Think_Tokens", "Regular_Tokens", "Total_Tokens"]
                        )
                        for sec in sorted(buckets.keys()):
                            th = buckets[sec]["think"]
                            rg = buckets[sec]["regular"]
                            writer.writerow([sec, th, rg, th + rg])
                    print(f"TPS performance saved to '{csv_filename}'")
                except Exception as e:
                    print(f"Error saving TPS performance: {e}")
            elif self.trace_tps_perf:
                print("Warning: trace_tps_perf requires streaming mode. Enable streaming to capture per-second token throughput.")

            # Log user entry with datetime and model info
            if self.logging_manager.logging_active:
                current_time = self.logging_manager.format_datetime(datetime.now())
                self.logging_manager.log_message(f"Datetime: {current_time}")
                self.logging_manager.log_message(f"Model: {model_alias} ({model_name})")
                self.logging_manager.log_message(f"User: {prompt}")

            # Record prompt in chronological session activity for reference/codification
            if not self.in_tool_loop:
                self.session_activity.append({
                    "type": "prompt",
                    "text": prompt,
                    "model": model_alias,
                    "timestamp": datetime.now().isoformat()
                })
                self.last_prompt = prompt
                self.last_response = full_response
                self.buffer_manager.set_script_var('LAST_RESPONSE', full_response)
                self.buffer_manager.set_script_var('LAST_COMPLETION', full_response)

            if not self.in_tool_loop and self.enable_chat_history:
                self.chat_history.append((prompt, full_response))
                if self.session_mode != "off":
                    _completion_timing = {
                        "timestamp": datetime.now().isoformat(),
                        "elapsed_ms": round(elapsed_time * 1000, 1),
                    }
                    if self.trace_tps:
                        _completion_timing["tps"] = {
                            "total": round(tps_total, 2),
                            "think": round(tps_think, 2),
                            "regular": round(tps_reg, 2),
                        }
                    self.append_session_turn(prompt, full_response, timing=_completion_timing)
                if self.tool_auto and self.extract_tool_calls(full_response):
                    print("Tool call detected in response. Auto-launching agentic tool loop...")
                    await self.execute_tool_loop(max_turns=self.max_turns)
                    if self.chat_history:
                        _, final_resp = self.chat_history[-1]
                        return final_resp
            elif not self.in_tool_loop and not self.enable_chat_history:
                # Maintain the single latest turn in chat_history so that
                # /save, {LAST_RESPONSE}, /dblog can always access the last completion,
                # while line 1261 ensures no past history is sent to future models.
                self.chat_history = [(prompt, full_response)]
                if self.extract_tool_calls(full_response):
                    print("Notice: Agentic tool loop skipped (chat history is disabled).")

            # Log assistant entry with completion datetime and token count
            if self.logging_manager.logging_active:
                input_tokens = (
                    response.usage.prompt_tokens
                    if hasattr(response, "usage")
                    else "N/A"
                )
                output_tokens = (
                    response.usage.completion_tokens
                    if hasattr(response, "usage")
                    else "N/A"
                )
                self.logging_manager.log_message(
                    f"\nExecution time: {elapsed_time:.2f} seconds"
                )
                self.logging_manager.log_message(
                    f"Number of tokens: Input {input_tokens}, Output {output_tokens}"
                )
                self.logging_manager.log_message(f"Assistant: {full_response}\n")

            return full_response
        except Exception as e:
            import traceback
            traceback.print_exc()
            error_msg = f"Error during chat completion: {e!s}"
            print(error_msg)
            if self.logging_manager.logging_active:
                self.logging_manager.log_message(error_msg)
            return f"Error: {e!s}"
        finally:
            # Ensure one-shot debug flags never leak past this completion,
            # even when the API call raises before the flags are consumed.
            self.debug_response_mode = False
            self.debug_response_raw = False

    async def _apple_fm_completion(self, prompt, stream: bool = False) -> str:
        """
        Handle chat completion via Apple's on-device Foundation Model.

        This is a parallel path to ``chat_completion`` for the ``apple_fm``
        model type. It bypasses the OpenAI client entirely and uses the
        ``apple-fm-sdk`` package for on-device inference.

        Supports the same post-processing as ``chat_completion``: logging,
        chat history, session activity, and tool auto-launch.
        """
        from .apple_fm_backend import (
            build_generation_options,
            build_sampling_mode,
            build_tools,
            check_available,
            create_session,
            respond,
            stream_response,
        )

        ready, reason = check_available()
        if not ready:
            print(f"Error: {reason}")
            return ""

        model_alias = self.config_manager.active_model_alias
        model_config = self.config_manager.get_model_config(model_alias)
        model_name = model_config.get("name", "Apple Foundation Model")

        # --- Build the full prompt text ---
        if isinstance(prompt, list):
            # Messages list (from tool loop) - concatenate into text
            parts = []
            for msg in prompt:
                role = msg.get("role", "user")
                content = msg.get("content", "")
                if isinstance(content, list):
                    text_parts = []
                    for item in content:
                        if isinstance(item, dict) and item.get("type") == "text":
                            text_parts.append(item.get("text", ""))
                    content = "".join(text_parts)
                if role == "system":
                    parts.append(content)
                elif role == "user":
                    parts.append(f"User: {content}")
                elif role == "assistant":
                    parts.append(f"Assistant: {content}")
            full_prompt = "\n\n".join(parts)
        else:
            # String prompt - do buffer/tool_context prep
            full_prompt, _image_list = self.buffer_manager.replace_placeholders(prompt)

            if self.buffer_manager.prompt_buffer:
                full_prompt = self.buffer_manager.prompt_buffer + "\n\n" + full_prompt
            if self.buffer_manager.file_buffer:
                full_prompt = f"File:\n{self.buffer_manager.file_buffer}\n\n{full_prompt}"

            # Tool context injection is deferred to after build_tools() check
            # to avoid double-injecting schemas when native tools are active.

            if self.code_only_flag:
                full_prompt = (
                    "Do not explain or describe the code - generate the code requested only. "
                    + full_prompt
                )

            # Include chat history
            if self.enable_chat_history and self.chat_history:
                history_parts = []
                for past_p, past_r in self.chat_history:
                    clean_r = re.sub(
                        r"<(?:think|thought|thinking)>.*?</(?:think|thought|thinking)>\s*",
                        "",
                        past_r,
                        flags=re.DOTALL | re.IGNORECASE,
                    ).strip()
                    if not clean_r and past_r:
                        clean_r = past_r
                    history_parts.append(f"User: {past_p}")
                    history_parts.append(f"Assistant: {clean_r}")
                full_prompt = "\n\n".join(history_parts) + "\n\n" + full_prompt

        # --- Build system message / instructions ---
        system_message = self.config_manager.system_message

        # --- Build native tools (when tool_mode is enabled) ---
        fm_tools = None
        if self.tool_mode:
            fm_tools = build_tools(self)
            if not fm_tools:
                # No tools built - fall back to prompt-injection approach
                effective_tool_context = self.live_tool_context or self.tool_context
                if effective_tool_context:
                    if isinstance(prompt, list):
                        if system_message:
                            system_message = effective_tool_context + "\n\n" + system_message
                        else:
                            system_message = effective_tool_context
                    else:
                        # String prompt: inject into full_prompt
                        full_prompt = effective_tool_context + "\n\n" + full_prompt
                    instr = (
                        self.live_agentic_instructions
                        or self.agentic_instructions
                        or self.default_agentic_instructions
                    )
                    if system_message:
                        system_message += f"\n\n{instr}"
                    else:
                        system_message = instr
            # If fm_tools were built, the SDK handles tool calling natively.
            # No prompt injection needed - tools are registered with the session.

        # Skills injection: match triggers and inject skill content + tool config
        if not isinstance(prompt, list):
            system_message = self._inject_skills(system_message or "", prompt)

        # Reset AGENTIC_LOOP record for fresh turn
        if not self.in_tool_loop and hasattr(self, "buffer_manager") and self.buffer_manager is not None:
            self.buffer_manager.set_script_var('AGENTIC_LOOP', [], allow_protected=True)

        # --- Create session and generate ---
        session, err = create_session(instructions=system_message, tools=fm_tools)
        if err:
            print(f"Error: {err}")
            return ""

        # --- Build generation options (temperature, max_tokens, sampling) ---
        temp = (
            self.temperature
            if self.temperature is not None
            else model_config.get("temperature")
        )
        mt = (
            self.config_manager.max_tokens
            if self.config_manager.max_tokens is not None
            else model_config.get("max_tokens")
        )

        # Resolve top_k: /top_k override, then model config
        if self.top_k in ("off", "none", "disable", False):
            tk = None
        elif self.top_k is not None:
            tk = self.top_k
        else:
            tk = model_config.get("top_k")

        # Resolve top_p: /top_p override, then model config
        if self.top_p in ("off", "none", "disable", False):
            tp = None
        elif self.top_p is not None:
            tp = self.top_p
        else:
            tp = model_config.get("top_p")

        # User live overrides take precedence over config defaults.
        # If user explicitly set /top_p but top_k only comes from config,
        # drop config top_k so user's top_p is respected (SDK allows only one).
        if self.top_p is not None and self.top_p not in ("off", "none", "disable", False):
            if self.top_k is None:
                tk = None
        # Conversely, if user explicitly set /top_k but top_p only comes from config.
        if self.top_k is not None and self.top_k not in ("off", "none", "disable", False):
            if self.top_p is None:
                tp = None

        # Resolve seed: /seed override
        current_seed = None
        if self.seed_config is not None:
            if self.seed_config == "time":
                current_seed = int(time.time())
            elif isinstance(self.seed_config, tuple) and self.seed_config[0] == "random":
                current_seed = random.randint(self.seed_config[1], self.seed_config[2])
            else:
                try:
                    current_seed = int(self.seed_config)
                except (ValueError, TypeError):
                    current_seed = None

        sampling_mode = build_sampling_mode(top_k=tk, top_p=tp, seed=current_seed)
        gen_options = build_generation_options(
            temperature=temp,
            maximum_response_tokens=mt,
            sampling=sampling_mode,
        )

        try:
            start_time = time.time()
            print("Assistant: ", end="", flush=True)

            if stream:
                full_response = ""
                async for chunk in stream_response(session, full_prompt, options=gen_options):
                    print(chunk, end="", flush=True)
                    full_response += chunk
            else:
                full_response = await respond(session, full_prompt, options=gen_options)
                print(full_response, end="", flush=True)
            elapsed_time = time.time() - start_time
            print(f"\nExecution time: {elapsed_time:.2f} seconds")

            # Show agentic loop trace if enabled
            if self.trace_agentic_loop:
                self.show_agentic_loop_trace()

            # --- Post-processing (mirrors chat_completion) ---
            if self.logging_manager.logging_active:
                current_time = self.logging_manager.format_datetime(datetime.now())
                self.logging_manager.log_message(f"Datetime: {current_time}")
                self.logging_manager.log_message(f"Model: {model_alias} ({model_name})")
                self.logging_manager.log_message(f"User: {prompt}")

            if not self.in_tool_loop:
                self.session_activity.append({
                    "type": "prompt",
                    "text": prompt,
                    "model": model_alias,
                    "timestamp": datetime.now().isoformat(),
                })
                self.last_prompt = prompt
                self.last_response = full_response
                self.buffer_manager.set_script_var('LAST_RESPONSE', full_response)
                self.buffer_manager.set_script_var('LAST_COMPLETION', full_response)

            if not self.in_tool_loop and self.enable_chat_history:
                self.chat_history.append((prompt, full_response))
                if self.session_mode != "off":
                    _completion_timing = {
                        "timestamp": datetime.now().isoformat(),
                        "elapsed_ms": round(elapsed_time * 1000, 1),
                    }
                    self.append_session_turn(prompt, full_response, timing=_completion_timing)
                if self.tool_auto and self.extract_tool_calls(full_response):
                    print("Tool call detected in response. Auto-launching agentic tool loop...")
                    await self.execute_tool_loop(max_turns=self.max_turns)
                    if self.chat_history:
                        _, final_resp = self.chat_history[-1]
                        return final_resp
            elif not self.in_tool_loop and not self.enable_chat_history:
                self.chat_history = [(prompt, full_response)]
                if self.extract_tool_calls(full_response):
                    print("Notice: Agentic tool loop skipped (chat history is disabled).")

            if self.logging_manager.logging_active:
                self.logging_manager.log_message(
                    f"\nExecution time: {elapsed_time:.2f} seconds"
                )
                self.logging_manager.log_message(f"Assistant: {full_response}\n")

            return full_response
        except Exception as e:
            error_msg = f"Error during Apple FM completion: {e!s}"
            print(error_msg)
            if self.logging_manager.logging_active:
                self.logging_manager.log_message(error_msg)
            return f"Error: {e!s}"
        finally:
            self.debug_response_mode = False
            self.debug_response_raw = False

    def _classify_script_line(self, line: str) -> LineClassification:
        """The single rule for classifying a script/REPL line, used by every path
        (execute_command_list, execute_script_command, execute_line): shared
        classifier + runtime resolution of bare-variable conditions."""
        return resolve_var_check(classify_script_line(line), self.buffer_manager.script_vars)

    def evaluate_condition(self, condition_str: str) -> bool:
        """
        Evaluate a ChatDSL condition string.

        Supports:
            - Comparison operators: >=, <=, >, <, ==, !=
            - Numeric parsing for >=, <=, >, <
            - String equality/inequality for ==, !=
            - Boolean keywords: true/false, 1/0, yes/no, on/off
            - Script variable lookup (bare names or $VAR / ${VAR})
            - 'not' prefix negation
        """
        condition_str = condition_str.strip()
        # Strip outer quotes ONLY if the entire condition was enclosed in a single quoted string
        if (condition_str.startswith('"') and condition_str.endswith('"')) or (
            condition_str.startswith("'") and condition_str.endswith("'")
        ):
            q = condition_str[0]
            closing = condition_str.find(q, 1)
            if closing == len(condition_str) - 1:
                condition_str = condition_str[1:-1].strip()

        # Pre-resolve unbraced $var:modifier operands before general placeholder expansion
        if hasattr(self, "buffer_manager") and self.buffer_manager:
            def _is_inside_quotes(s: str, pos: int) -> bool:
                in_double = False
                in_single = False
                for i in range(min(pos, len(s))):
                    ch = s[i]
                    prev = s[i - 1] if i > 0 else ""
                    if ch == '"' and prev != "\\" and not in_single:
                        in_double = not in_double
                    elif ch == "'" and prev != "\\" and not in_double:
                        in_single = not in_single
                return in_double or in_single

            def _expand_unbraced_mod(m):
                var_name, mod = m.group(1), m.group(2)
                if var_name in self.buffer_manager.script_vars:
                    raw_val = str(self.buffer_manager.script_vars[var_name]).strip("\"'")
                    res = apply_string_modifier(raw_val, mod)
                    if _is_inside_quotes(condition_str, m.start()):
                        return res
                    return f'"{res}"'
                return m.group(0)

            condition_str = re.sub(
                r'\$([a-zA-Z_]\w*):([a-zA-Z0-9_:\-]+)(?=["\'\s<>=!)]|$)',
                _expand_unbraced_mod,
                condition_str,
            )
            condition_str = self.buffer_manager.replace_placeholders_legacy(condition_str, clear_unresolved=False)

        # Handle "not" prefix
        is_negated = False
        if condition_str.startswith("not "):
            is_negated = True
            condition_str = condition_str[4:].strip()

        def _resolve_operand(val_str: str) -> str:
            """Resolve an operand in a condition.

            1. Quoted string literals: if enclosed in single or double quotes,
               strip outer quotes and return the exact literal. Colons inside
               quotes (e.g. "12:30", "https://...") are NEVER treated as modifiers.
            2. Unquoted operands:
               Only treat ':' as a modifier if the base name is a KNOWN script variable.
               Otherwise, return the raw unquoted string untouched.
            """
            s = val_str.strip()
            # 1. Quoted literal check (before stripping quotes)
            if (s.startswith('"') and s.endswith('"') and len(s) >= 2) or (
                s.startswith("'") and s.endswith("'") and len(s) >= 2
            ):
                return s[1:-1]

            # 2. Unquoted operand
            if hasattr(self, "buffer_manager") and self.buffer_manager:
                # An unset variable reference ($NAME or ${NAME}) is empty
                m_unset = re.fullmatch(r"\$\{?([A-Za-z_]\w*)\}?", s)
                if m_unset and m_unset.group(1) not in self.buffer_manager.script_vars:
                    return ""
                if ":" in s:
                    raw_var, mod = s.split(":", 1)
                    clean_var = raw_var[1:] if raw_var.startswith("$") else raw_var
                    if clean_var in self.buffer_manager.script_vars:
                        res = str(self.buffer_manager.script_vars[clean_var]).strip("\"'")
                        return apply_string_modifier(res, mod)

                clean_var = s[1:] if s.startswith("$") else s
                if clean_var in self.buffer_manager.script_vars:
                    return str(self.buffer_manager.script_vars[clean_var]).strip("\"'")

            return s

        def _parse_numeric(val_str: str) -> tuple[float | None, bool]:
            """Try to parse a string as a float. Returns (float, True) or (None, False)."""
            try:
                return float(val_str), True
            except (ValueError, TypeError):
                return None, False

        condition_met = False

        if " >= " in condition_str:
            left, right = condition_str.split(" >= ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            left_num, left_ok = _parse_numeric(left_val)
            right_num, right_ok = _parse_numeric(right_val)
            if not left_ok or not right_ok:
                print(f"Error: Cannot compare non-numeric values with >= ('{left_val}' and/or '{right_val}' are not numbers)")
                return False
            condition_met = left_num >= right_num
        elif " <= " in condition_str:
            left, right = condition_str.split(" <= ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            left_num, left_ok = _parse_numeric(left_val)
            right_num, right_ok = _parse_numeric(right_val)
            if not left_ok or not right_ok:
                print(f"Error: Cannot compare non-numeric values with <= ('{left_val}' and/or '{right_val}' are not numbers)")
                return False
            condition_met = left_num <= right_num
        elif " > " in condition_str:
            left, right = condition_str.split(" > ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            left_num, left_ok = _parse_numeric(left_val)
            right_num, right_ok = _parse_numeric(right_val)
            if not left_ok or not right_ok:
                print(f"Error: Cannot compare non-numeric values with > ('{left_val}' and/or '{right_val}' are not numbers)")
                return False
            condition_met = left_num > right_num
        elif " < " in condition_str:
            left, right = condition_str.split(" < ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            left_num, left_ok = _parse_numeric(left_val)
            right_num, right_ok = _parse_numeric(right_val)
            if not left_ok or not right_ok:
                print(f"Error: Cannot compare non-numeric values with < ('{left_val}' and/or '{right_val}' are not numbers)")
                return False
            condition_met = left_num < right_num
        elif " == " in condition_str:
            left, right = condition_str.split(" == ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            condition_met = left_val == right_val
        elif " != " in condition_str:
            left, right = condition_str.split(" != ", 1)
            left_val = _resolve_operand(left)
            right_val = _resolve_operand(right)
            condition_met = left_val != right_val
        else:
            raw_target = condition_str.strip().strip("\"'")
            # An unset variable reference ($NAME or ${NAME}) is empty, hence false
            m_unset = re.fullmatch(r"\$\{?([A-Za-z_]\w*)\}?", raw_target)
            if m_unset and hasattr(self, "buffer_manager") and self.buffer_manager and m_unset.group(1) not in self.buffer_manager.script_vars:
                raw_target = ""
            # Check if condition_str is a variable with modifier: e.g. "flag:lower" or "$flag:lower"
            if ":" in raw_target and hasattr(self, "buffer_manager") and self.buffer_manager:
                raw_var, mod = raw_target.split(":", 1)
                clean_var = raw_var[1:] if raw_var.startswith("$") else raw_var
                if clean_var in self.buffer_manager.script_vars:
                    raw_val = str(self.buffer_manager.script_vars[clean_var]).strip("\"'")
                    raw_target = apply_string_modifier(raw_val, mod)

            val = raw_target.lower()
            if val in ["true", "1", "yes", "on"]:
                condition_met = True
            elif val in ["false", "0", "no", "off", ""]:
                condition_met = False
            else:
                clean_var = raw_target[1:] if raw_target.startswith("$") else raw_target
                if hasattr(self, "buffer_manager") and self.buffer_manager and clean_var in self.buffer_manager.script_vars:
                    var_val = str(self.buffer_manager.script_vars[clean_var]).lower()
                    condition_met = var_val in ["true", "1", "yes", "on"]
                else:
                    condition_met = bool(raw_target)

        if is_negated:
            condition_met = not condition_met

        return condition_met

    async def execute_script_command(
        self, command: str, original_handler: Callable[[str], bool | str]
    ) -> bool:
        """
        Execute a command within a script context.

        Args:
            command: The command to execute
            original_handler: The original command handler function

        Returns:
            True if the command was handled, False otherwise
        """
        # Handle script-specific commands
        # Handle macro calls
        if command.lstrip().startswith("%"):
            try:
                expanded_command = self.process_macro_line(command)
                if expanded_command.startswith("ERROR:"):
                    print(expanded_command)
                    return True
                else:
                    # Process the expanded command as if it was typed by user
                    print(f"Expanded macro: {expanded_command}")
                    # Execute the expanded command
                    handled = await self.execute_script_command(
                        expanded_command, original_handler
                    )
                    return handled
            except Exception as e:
                print(f"Error processing macro: {e}")
                return True

        # Handle script-specific commands (supporting multiline set)
        if command.lstrip().startswith("set "):
            with self.buffer_manager.script_vars.user_write():
                try:
                    set_stripped = self.buffer_manager.replace_placeholders_legacy(command.lstrip())
                    # Use regex to parse "set var = value" supporting multiline (. matches anything with re.S)
                    match = re.match(r"set\s+([a-zA-Z_]\w*(?:\[\])?)\s*=\s*(.*)", set_stripped, re.DOTALL)
                    if match:
                        var_name = match.group(1)
                        var_value = match.group(2).strip()

                        # Handle quoted values
                        if var_value.startswith(('"', "'")):
                            q = var_value[0]
                            # Search for ending quote and error on escape characters as requested
                            closing_idx = -1
                            for i in range(1, len(var_value)):
                                if var_value[i] == "\\":
                                    print(f"Error: Escape character '\' is not allowed in set command for '{var_name}'.")
                                    return True
                                if var_value[i] == q:
                                    closing_idx = i
                                    break

                            if closing_idx != -1:
                                var_value = var_value[1:closing_idx]
                            else:
                                print(f"Error: No closing quote found for variable '{var_name}'.")
                                return True
                        else:
                            # Non-quoted value
                            var_value = var_value.strip()

                        # Replace variables in the value before storing (supporting subscripts and unbraced names)
                        processed_value = self.buffer_manager.replace_placeholders_legacy(var_value)

                        # Check if it is an array
                        if var_name.endswith("[]"):
                            clean_var_name = var_name[:-2]
                            val_str = var_value.lstrip().lstrip('=').strip()
                            try:
                                string_list = self.parse_array_value(val_str)
                            except Exception as e:
                                print(f"Error: Invalid array format for '{clean_var_name}': {e}")
                                return True

                            try:
                                self.buffer_manager.script_vars[clean_var_name] = string_list
                                print(f"Variable '{clean_var_name}' set to array.")
                            except ValueError as e:
                                print(f"Error: {e}")
                            return True
                        else:
                            try:
                                self.buffer_manager.script_vars[var_name.strip()] = processed_value
                            except ValueError as e:
                                print(f"Error: {e}")
                            return True
                    else:
                        print("Invalid set command format. Usage: set <name> = <value>")
                        return True
                except StringModifierError:
                    raise
                except (ValueError, TypeError) as e:
                    print(f"Error parsing set command: {e}")
                    return True

        # Handle local variable declarations
        if command.lstrip().startswith("local "):
            with self.buffer_manager.script_vars.user_write():
                try:
                    local_stripped = command.lstrip()
                    match = re.match(r"local\s+([a-zA-Z_]\w*)\s*(?:=\s*(.*))?", local_stripped, re.DOTALL)
                    if match:
                        var_name = match.group(1)
                        raw_val = match.group(2)
                        var_value = raw_val.strip() if raw_val is not None else ""

                        if (var_value.startswith('"') and var_value.endswith('"')) or (var_value.startswith("'") and var_value.endswith("'")):
                            var_value = var_value[1:-1]

                        processed_value = self.buffer_manager.replace_placeholders_legacy(var_value) if var_value else ""

                        if self.active_proc_stack:
                            top_frame = self.active_proc_stack[-1]
                            saved_vars = top_frame["saved_vars"]
                            if var_name not in saved_vars:
                                exists = var_name in self.buffer_manager.script_vars
                                orig_val = self.buffer_manager.script_vars.get(var_name) if exists else None
                                saved_vars[var_name] = (exists, orig_val)
                            top_frame["local_vars"].add(var_name)

                        try:
                            self.buffer_manager.script_vars[var_name] = processed_value
                        except ValueError as e:
                            print(f"Error: {e}")
                        return True
                    else:
                        print("Invalid local command format. Usage: local <name> = <value>")
                        return True
                except StringModifierError:
                    raise
                except (ValueError, TypeError) as e:
                    print(f"Error parsing local command: {e}")
                    return True

        # Handle macro definitions (supporting multiline def)
        if command.lstrip().startswith("def "):
            try:
                # Use Parsley to parse the macro definition
                # We need to strip leading whitespace for Parsley
                definition_line = command.lstrip()
                parsed = self.definition_grammar(definition_line).macro_def()
                name, params, template = parsed
                self.macros[name] = {'params': params, 'template': template}
                print(f"Defined macro: {name} with {len(params)} parameters")
                return True
            except Exception as e:
                # If Parsley fails, it might be because the template spans multiple lines
                # and our Parsley grammar for string is simple.
                # However, for now let's just report the error.
                print(f"Error defining macro: {e}")
                return True

        # Replace variables in the command (supporting subscripts and unbraced names)
        # We do not replace variables on the command line for /setvar and /calc as they handle substitution internally
        # Classify once from the raw line; every construct-vs-prompt decision below
        # uses this single classification.
        cls_cmd = self._classify_script_line(command)
        # Real `if` constructs are left raw: evaluate_condition expands the condition itself
        # (keeping unset variables intact), and the then/else bodies are expanded when they
        # execute. Prose-if lines are prompts and get normal placeholder expansion.
        if command.lstrip().startswith("/setvar") or command.lstrip().startswith("/calc") or command.lstrip().startswith("/str_search"):
            processed_command = command
        elif cls_cmd.keyword == "if" and cls_cmd.kind in ("if_single", "if_block", "invalid_construct"):
            processed_command = command
        else:
            processed_command = self.buffer_manager.replace_placeholders_legacy(command)

        # Strip whitespace for command detection (used by multiple handlers)
        stripped_command = processed_command.lstrip()

        # Handle wait command
        if stripped_command.startswith("wait "):
            try:
                _, seconds = stripped_command.split(maxsplit=1)
                await asyncio.sleep(float(seconds))
                return True
            except ValueError:
                print("Invalid wait command. Usage: wait <seconds>")
                return True

        # Handle break command (exits foreach loop early)
        if stripped_command == "break":
            if self.foreach_active < 1:
                print("Error: 'break' used outside of a foreach loop.")
                return True
            raise LoopBreak()

        # Handle if-then commands (single-line: if <cond> then <cmd> [else <cmd>]).
        # The shared classifier decides construct-vs-prose: only a condition that
        # references a variable (or a set bare name) is a conditional; prose like
        # "if you find a bug then fix" falls through to normal prompt handling below.
        if cls_cmd.keyword == "if":
            cls_if = cls_cmd
            if cls_if.kind == "invalid_construct":
                print(f"Invalid if command: {cls_if.reason}.")
                return True
            if cls_if.kind == "if_block":
                print("Invalid if command format. Usage: if <condition> then <command> [else <command>] or block form 'if <condition> then' ... 'endif' as a script line")
                return True
            if cls_if.kind == "if_single":
                try:
                    condition_str = cls_if.condition
                    then_command = cls_if.then_body
                    else_command = cls_if.else_body

                    if not condition_str or not then_command:
                        print("Invalid if command format. Usage: if <condition> then <command> [else <command>]")
                        return True

                    condition_met = self.evaluate_condition(condition_str)

                    if condition_met:
                        return await self.execute_script_command(
                            then_command, original_handler
                        )
                    elif else_command:
                        return await self.execute_script_command(
                            else_command, original_handler
                        )
                    else:
                        return True  # Handled but skipped
                except LoopBreak:
                    raise
                except Exception as e:
                    print(f"Error evaluating if condition: {e}")
                    return True
            # cls_if.kind == "prompt": prose starting with 'if' - fall through to prompt handling
        # For other commands, use the original handler
        if processed_command.startswith("/"):
            # The original_handler (handle_escape_command) is now async, so we must await it.
            result = await original_handler(processed_command)
            if result == "EXECUTE_PROMPT":
                # This means a /prompt command was executed and confirmed.
                # The prompt buffer is already set by handle_escape_command.
                # We need to trigger the chat completion here.
                temp_prompt = self.buffer_manager.prompt_buffer
                try:
                    response = await self.chat_completion(
                        temp_prompt, stream=self.streaming_enabled
                    )
                except Exception:
                    # P11: restore the buffer so the user can retry.
                    self.buffer_manager.prompt_buffer = temp_prompt
                    raise
                self.buffer_manager.prompt_buffer = ""
                self.logging_manager.log_message(
                    f"User: {temp_prompt}\nAssistant: {response}\n"
                )
                return True  # Handled
            return (
                result if isinstance(result, bool) else False
            )  # Return boolean indicating if handled

        # If not a command, treat as chat input
        if self.script_context:
            response = await self.chat_completion(
                processed_command, stream=self.streaming_enabled
            )
            self.logging_manager.log_message(
                f"User: {processed_command}\nAssistant: {response}\n"
            )
            return True

        # Check if input looks like a command keyword but was not recognized
        stripped = command.strip()
        script_keywords = ['set', 'if', 'wait', 'def', '%', '#', 'local', 'defproc', 'endproc', 'foreach', 'endfor', 'else', 'elseif', 'elif', 'endif']
        
        if stripped:
            first_word = stripped.split()[0] if stripped.split() else stripped
            if first_word.lower() in script_keywords:
                if first_word.lower() == 'set':
                    print("Invalid set command format. Usage: set <name> = <value>")
                elif first_word.lower() == 'if':
                    print("Invalid if command format. Usage: if <condition> then <command> [else <command>] or 'if <condition> then' ... 'endif'")
                elif first_word.lower() == 'wait':
                    print("Invalid wait command. Usage: wait <seconds>")
                elif first_word.lower() == 'def':
                    print("Invalid def command. Usage: def <name>(<params>) <template>")
                elif first_word.lower() == 'local':
                    print("Invalid local command format. Usage: local <name> = <value>")
                elif first_word.lower() == 'defproc':
                    print("Invalid defproc command. Usage: defproc <name>(<params>)")
                elif first_word.lower() == 'endproc':
                    print("Unexpected endproc keyword.")
                elif first_word.lower() == 'foreach':
                    print("Invalid foreach command format. Usage: foreach <item_var> in <array_var>")
                elif first_word.lower() == 'endfor':
                    print("Unexpected endfor keyword.")
                elif first_word.lower() in ('else', 'elseif', 'elif', 'endif'):
                    print(f"Error: '{first_word}' used outside of an if block.")
                elif first_word.lower() == '%':
                    print("Invalid macro call. Usage: %<macro_name>(<args>)")
                elif first_word.lower() == '#':
                    print("Invalid comment. Usage: # <comment text>")
                return True

        return False

    def split_commands(self, text: str) -> list[str]:
        """Split a command string by semicolon (;), respecting quotes and comments."""
        commands_list = []
        current_command = []
        in_quotes = False
        quote_char = None
        
        i = 0
        while i < len(text):
            char = text[i]
            
            if in_quotes:
                if char == quote_char:
                    in_quotes = False
                    quote_char = None
                    current_command.append(char)
                else:
                    current_command.append(char)
            else:
                if char == "#":
                    # Comment till end of string
                    break
                
                if char in ('"', "'"):
                    is_start_of_token = (i == 0 or text[i-1].isspace() or text[i-1] in ('=', ',', '(', '{', '[', ':', '|', '&'))
                    if is_start_of_token:
                        in_quotes = True
                        quote_char = char
                        current_command.append(char)
                    else:
                        current_command.append(char)
                elif char == ";":
                    if i + 1 < len(text) and text[i+1] == ";":
                        cmd = "".join(current_command).strip()
                        if cmd:
                            commands_list.append(cmd)
                        commands_list.append(";;")
                        current_command = []
                        i += 1
                        continue
                    else:
                        cmd = "".join(current_command).strip()
                        if cmd:
                            commands_list.append(cmd)
                        current_command = []
                else:
                    current_command.append(char)
            i += 1
            
        cmd = "".join(current_command).strip()
        if cmd:
            commands_list.append(cmd)
            
        return commands_list

    async def execute_line(self, line: str) -> None:
        """Executes a single line of input, splitting by semicolon if it starts with '/'."""
        if line.startswith("/"):
            commands = self.split_commands(line)
            for cmd in commands:
                cmd = cmd.strip()
                if not cmd:
                    continue
                if cmd.startswith("/"):
                    cmd = self.i18n.translate_command_string(cmd)
                    if not (cmd.lstrip().startswith("/setvar") or cmd.lstrip().startswith("/calc") or cmd.lstrip().startswith("/str_search")):
                        cmd = self.buffer_manager.replace_placeholders_legacy(cmd)
                    result = await self.handle_escape_command(cmd)
                    if result == "EXECUTE_PROMPT":
                        temp_prompt = self.buffer_manager.prompt_buffer
                        try:
                            response = await self.chat_completion(
                                temp_prompt, stream=self.streaming_enabled
                            )
                        except Exception:
                            # P11: restore the buffer so the user can retry.
                            self.buffer_manager.prompt_buffer = temp_prompt
                            raise
                        self.buffer_manager.prompt_buffer = ""
                        self.logging_manager.log_message(
                            f"User: {temp_prompt}\nAssistant: {response}\n"
                        )
                else:
                    await self.chat_completion(cmd, stream=self.streaming_enabled)
        else:
            # Handle procedure definitions for interactive input
            if line.lstrip().startswith("defproc ") or line.strip() == "defproc":
                await self.get_proc_definition_input(line)
                return

            # Handle foreach loops for interactive input
            if line.lstrip().startswith("foreach ") or line.strip() == "foreach":
                await self.get_foreach_input(line)
                return

            # Handle macro definitions for regular prompts
            if line.lstrip().startswith("def "):
                try:
                    definition_line = line.lstrip()
                    parsed = self.definition_grammar(definition_line).macro_def()
                    name, params, template = parsed
                    self.macros[name] = {"params": params, "template": template}
                    print(f"Defined macro: {name} with {len(params)} parameters")
                    return
                except Exception:
                    pass

            # Single-line `if <cond> then <cmd> [else <cmd>]` is allowed at the prompt.
            # Only real constructs are routed here; prose starting with "if" stays a prompt.
            # Same classification rule as scripts (case-insensitive, any whitespace).
            stripped_line = line.strip()
            cls_repl = self._classify_script_line(stripped_line)
            if cls_repl.keyword == "if":
                if cls_repl.kind == "if_single":
                    await self.execute_script_command(stripped_line, self.handle_escape_command)
                    return
                if cls_repl.kind == "if_block":
                    print("Block if is script-only. At the prompt use a single line: if <cond> then <cmd> [else <cmd>]")
                    return

            # Handle macro expansion for regular prompts
            if line.lstrip().startswith("%"):
                expanded_prompt = self.process_macro_line(line)
                if expanded_prompt.startswith("ERROR:"):
                    print(expanded_prompt)
                    return
                else:
                    print(f"Expanded macro: {expanded_prompt}")
                    line = expanded_prompt

            await self.chat_completion(
                line, stream=self.streaming_enabled
            )

    async def get_proc_definition_input(self, header_line: str) -> None:
        """Get procedure definition input interactively from the user."""
        m = re.match(r"defproc\s+([a-zA-Z_]\w*)(?:\(([^)]*)\))?", header_line.lstrip())
        if not m:
            print("Invalid defproc format. Usage: defproc name(p1, p2)")
            return
        
        proc_name = m.group(1)
        params_str = m.group(2)
        params = [p.strip() for p in params_str.split(',')] if params_str else []
        
        print(f"Entering procedure definition for '{proc_name}'. Enter commands (type 'endproc' on a line by itself to finish):")
        body_lines = []
        while True:
            if getattr(self, 'interrupt_requested', False):
                print("\nInterrupted. Cancelling procedure definition...")
                self.control_c_count = 0
                self.interrupt_requested = False
                return
            
            try:
                line = input("(proc)> ")
            except EOFError:
                break
            
            stripped = line.strip()
            if stripped == "endproc":
                break
            if line.lstrip().startswith("defproc ") or stripped == "defproc":
                print("Error: Nested defproc is not allowed.")
                return
            body_lines.append(line)
        
        if proc_name in self.procedures:
            print(f"Warning: Redefining procedure '{proc_name}' (previously defined with {len(self.procedures[proc_name]['params'])} parameters).")
        self.procedures[proc_name] = {"params": params, "body": body_lines}
        print(f"Procedure '{proc_name}' defined with params: {params}")

    def evaluate_foreach_iterable(self, expr_str: str) -> tuple[Any | None, str | None]:
        """
        Evaluates a foreach iterable target expression (variable name, range generator, or lines generator).
        Returns a tuple of (iterable_object_or_list, error_message).
        """
        raw_expr = expr_str.strip()

        # 1. Range Generator: range(start:end[:step]) or range(start..end) or range(count)
        m_range = re.match(r"^\s*range\s*\(\s*(.+)\s*\)\s*$", raw_expr, re.IGNORECASE)
        if m_range:
            inner_str = m_range.group(1).strip()
            resolved_inner = self.buffer_manager.replace_placeholders_legacy(inner_str)
            
            if ":" in resolved_inner or ".." in resolved_inner:
                sep = ":" if ":" in resolved_inner else ".."
                parts = [p.strip() for p in resolved_inner.split(sep)]
                try:
                    if len(parts) == 2:
                        start = int(parts[0])
                        end = int(parts[1])
                        step = 1 if start <= end else -1
                    elif len(parts) == 3:
                        start = int(parts[0])
                        end = int(parts[1])
                        step = int(parts[2])
                    else:
                        return None, f"Invalid range format: '{expr_str}'"

                    if step == 0:
                        return None, f"Invalid range step (zero) in range expression: '{expr_str}'"
                    end_inclusive = (end + 1) if step > 0 else (end - 1)
                    return range(start, end_inclusive, step), None
                except ValueError:
                    return None, f"Invalid numeric bounds in range expression: '{expr_str}'"
            else:
                try:
                    count = int(resolved_inner)
                    if count < 1:
                        return None, f"Warning: range count {count} is less than 1 in '{expr_str}'. Skipping."
                    return range(1, count + 1), None
                except ValueError:
                    return None, f"Invalid numeric count in range expression: '{expr_str}'"

        # 2. Lines Generator: lines(text_var) or lines({filebank1})
        m_lines = re.match(r"^\s*lines\s*\(\s*(.+)\s*\)\s*$", raw_expr, re.IGNORECASE)
        if m_lines:
            inner_str = m_lines.group(1).strip()
            content = None
            if inner_str in self.buffer_manager.script_vars:
                content = self.buffer_manager.script_vars[inner_str]
            elif inner_str in self.buffer_manager.file_banks:
                content = self.buffer_manager.file_banks[inner_str]
            elif inner_str == "FILE_BUFFER":
                content = self.buffer_manager.file_buffer
            else:
                content = self.buffer_manager.replace_placeholders_legacy(inner_str)

            if isinstance(content, list):
                lines_list = [line for item in content for line in str(item).splitlines()]
                return lines_list, None
            elif isinstance(content, str):
                return content.splitlines(), None
            else:
                return None, f"Warning: lines() could not resolve '{inner_str}' to any content. Skipping."

        # 3. Standard Array / Variable lookup: my_array
        array_data = self.buffer_manager.script_vars.get(raw_expr)
        if isinstance(array_data, str):
            try:
                array_data = self.parse_array_value(array_data)
            except Exception:
                pass

        if isinstance(array_data, list):
            return array_data, None

        return None, f"Warning: '${raw_expr}' is not a valid array or iterable for foreach loop. Skipping."

    async def get_foreach_input(self, header_line: str) -> None:
        """Get foreach loop input interactively from the user."""
        m = re.match(r"^\s*foreach\s+([a-zA-Z_]\w*)\s+in\s+(.+)$", header_line.strip())
        if not m:
            print("Invalid foreach format. Usage: foreach <item_var> in <array_var|range(...)|lines(...)>")
            return
        
        item_var = m.group(1)
        target_expr = m.group(2).strip()
        
        print(f"Entering foreach loop for '{item_var}' in '{target_expr}'. Enter commands (type 'endfor' on a line by itself to finish):")
        buffer = []
        depth = 1
        
        while True:
            if getattr(self, 'interrupt_requested', False):
                print("\nInterrupted. Cancelling foreach loop...")
                self.control_c_count = 0
                self.interrupt_requested = False
                return
            
            try:
                line = input("(for)> ")
            except EOFError:
                break
            
            stripped = line.strip()
            if stripped == "endfor":
                depth -= 1
                if depth == 0:
                    break
                buffer.append(line)
            elif re.match(r"^\s*foreach\s+([a-zA-Z_]\w*)\s+in\s+(.+)$", stripped):
                depth += 1
                buffer.append(line)
            else:
                buffer.append(line)
        
        await self.execute_foreach_block(item_var, target_expr, buffer)

    async def execute_foreach_block(self, item_var: str, target_expr: str, buffer: list[str]) -> None:
        """Executes a captured foreach loop block over an array variable or generator expression."""
        iterable, err = self.evaluate_foreach_iterable(target_expr)
        if iterable is None:
            if err:
                print(err)
            return

        exists = item_var in self.buffer_manager.script_vars
        orig_val = self.buffer_manager.script_vars.get(item_var) if exists else None

        with self.buffer_manager.script_vars.user_write():
            try:
                self.foreach_active += 1
                for elem in iterable:
                    val_str = str(elem) if not isinstance(elem, (str, int, float, bool)) else elem
                    self.buffer_manager.set_script_var(item_var, val_str)
                    try:
                        await self.execute_command_list(buffer)
                    except LoopBreak:
                        break
            finally:
                self.foreach_active -= 1
                if exists:
                    self.buffer_manager.set_script_var(item_var, orig_val)
                else:
                    if item_var in self.buffer_manager.script_vars:
                        del self.buffer_manager.script_vars[item_var]

    async def execute_command_list(self, commands_list: list[str]) -> None:
        """Execute a list of command lines with support for multiline blocks (foreach, defproc, multiline)."""
        old_script_context = self.script_context
        self.script_context = True

        in_multi_line = False
        multi_line_buffer = []

        in_defproc = False
        cur_proc_name = ""
        cur_proc_params = []
        cur_proc_body = []

        foreach_depth = 0
        foreach_buffer = []
        foreach_item_var = ""
        foreach_array_var = ""

        if_depth = 0
        if_branches = []
        if_else_lines = None
        if_current_target = None

        idx = 0
        try:
            while idx < len(commands_list):
                cmd = commands_list[idx]
                if not cmd.strip():
                    idx += 1
                    continue

                stripped_cmd = cmd.strip()
                lstripped_cmd = cmd.lstrip()
                # One shared classification per line drives all construct detection below
                cls = self._classify_script_line(stripped_cmd)

                # 1. Handle active foreach buffer capture
                if foreach_depth > 0:
                    if cls.kind == "foreach":
                        foreach_depth += 1
                        foreach_buffer.append(cmd)
                    elif cls.kind == "endfor":
                        foreach_depth -= 1
                        if foreach_depth == 0:
                            await self.execute_foreach_block(foreach_item_var, foreach_array_var, foreach_buffer)
                            foreach_buffer = []
                            foreach_item_var = ""
                            foreach_array_var = ""
                        else:
                            foreach_buffer.append(cmd)
                    else:
                        foreach_buffer.append(cmd)
                    idx += 1
                    continue

                # 2. Handle active defproc buffer capture
                if in_defproc:
                    if cls.kind == "endproc":
                        if cur_proc_name in self.procedures:
                            print(f"Warning: Redefining procedure '{cur_proc_name}' (previously defined with {len(self.procedures[cur_proc_name]['params'])} parameters).")
                        self.procedures[cur_proc_name] = {
                            "params": cur_proc_params,
                            "body": cur_proc_body
                        }
                        print(f"Defined procedure: {cur_proc_name} with {len(cur_proc_params)} parameters")
                        in_defproc = False
                        cur_proc_name = ""
                        cur_proc_params = []
                        cur_proc_body = []
                    elif cls.kind == "defproc":
                        print("Error: Nested defproc is not allowed.")
                        in_defproc = False
                        cur_proc_name = ""
                        cur_proc_params = []
                        cur_proc_body = []
                    else:
                        cur_proc_body.append(cmd)
                    idx += 1
                    continue

                # 3. Handle active if block buffer capture
                if if_depth > 0:
                    if cls.kind == "if_block":
                        if_depth += 1
                        if_current_target.append(cmd)
                    elif cls.kind == "endif":
                        if_depth -= 1
                        if if_depth == 0:
                            # Evaluate branches and execute chosen branch
                            chosen_lines = None
                            for cond_expr, branch_lines in if_branches:
                                if self.evaluate_condition(cond_expr):
                                    chosen_lines = branch_lines
                                    break
                            if chosen_lines is None and if_else_lines is not None:
                                chosen_lines = if_else_lines
                            if chosen_lines:
                                await self.execute_command_list(chosen_lines)
                            if_branches = []
                            if_else_lines = None
                            if_current_target = None
                        else:
                            if_current_target.append(cmd)
                    elif if_depth == 1 and cls.kind == "elseif":
                        new_branch = []
                        if_branches.append((cls.condition, new_branch))
                        if_current_target = new_branch
                    elif if_depth == 1 and cls.kind == "else":
                        if if_else_lines is not None:
                            print("Warning: Multiple 'else' clauses in if block; ignoring previous else.")
                        if_else_lines = []
                        if_current_target = if_else_lines
                    else:
                        if_current_target.append(cmd)
                    idx += 1
                    continue

                # 4. Handle active multi-line mode prompt capture
                if in_multi_line:
                    if stripped_cmd == ";;":
                        self.multi_line_mode = False
                        expanded_lines = []
                        for line in multi_line_buffer:
                            if line.lstrip().startswith("%"):
                                expanded = self.process_macro_line(line)
                                expanded_lines.append(line if expanded.startswith("ERROR:") else expanded)
                            else:
                                expanded_lines.append(line)
                        full_prompt = "\n".join(expanded_lines)
                        print(f"Executing multi-line prompt: {full_prompt[:50]}...")
                        handled = await self.execute_script_command(full_prompt, self.handle_escape_command)
                        if not handled:
                            print(f"Sending prompt to LLM: {full_prompt[:50]}...")
                            print("Prompt sent to LLM successfully")
                        in_multi_line = False
                        multi_line_buffer = []

                        # Peek ahead to burn legacy /multiline if needed
                        next_meaningful = []
                        peek_idx = idx + 1
                        while peek_idx < len(commands_list) and len(next_meaningful) < 2:
                            peek_cmd = commands_list[peek_idx]
                            if peek_cmd.strip():
                                next_meaningful.append((peek_idx, peek_cmd))
                            peek_idx += 1

                        if len(next_meaningful) >= 2:
                            idx1, cmd1 = next_meaningful[0]
                            _idx2, cmd2 = next_meaningful[1]
                            if cmd1 == "/multiline" and cmd2.startswith("/"):
                                print(f"depreciated line removed: {cmd1}")
                                commands_list[idx1] = ""
                        elif len(next_meaningful) == 1:
                            idx1, cmd1 = next_meaningful[0]
                            if cmd1 == "/multiline":
                                print(f"depreciated line removed: {cmd1}")
                                commands_list[idx1] = ""

                    elif cmd.startswith("/"):
                        expanded_lines = []
                        for line in multi_line_buffer:
                            if line.lstrip().startswith("%"):
                                expanded = self.process_macro_line(line)
                                expanded_lines.append(line if expanded.startswith("ERROR:") else expanded)
                            else:
                                expanded_lines.append(line)
                        full_prompt = "\n".join(expanded_lines)
                        print(f"Executing multi-line prompt: {full_prompt[:50]}...")
                        handled = await self.execute_script_command(full_prompt, self.handle_escape_command)
                        if not handled:
                            print(f"Sending prompt to LLM: {full_prompt[:50]}...")
                            print("Prompt sent to LLM successfully")
                        print(f"Executing: {cmd}")
                        handled = await self.execute_script_command(cmd, self.handle_escape_command)
                        if not handled:
                            print(f"Unknown command in script: {cmd}")
                        in_multi_line = False
                        multi_line_buffer = []
                    else:
                        if cmd.lstrip().startswith("%"):
                            expanded_line = self.process_macro_line(cmd)
                            multi_line_buffer.append(cmd if expanded_line.startswith("ERROR:") else expanded_line)
                        else:
                            multi_line_buffer.append(cmd)
                    idx += 1
                    continue

                # 5. Check for foreach start
                if cls.kind == "foreach":
                    foreach_item_var = cls.item_var
                    foreach_array_var = cls.iterable
                    foreach_buffer = []
                    foreach_depth = 1
                    idx += 1
                    continue

                # 6. Check for defproc start
                if cls.kind == "defproc":
                    if self.foreach_active > 0:
                        print("Warning: defproc defined inside a foreach loop body; it will be re-evaluated on every iteration.")
                    m = re.match(r"defproc\s+([a-zA-Z_]\w*)(?:\(([^)]*)\))?", lstripped_cmd)
                    if m:
                        cur_proc_name = m.group(1)
                        params_str = m.group(2)
                        cur_proc_params = [p.strip() for p in params_str.split(',')] if params_str else []
                        cur_proc_body = []
                        in_defproc = True
                    else:
                        print("Invalid defproc format. Usage: defproc name(p1, p2)")
                    idx += 1
                    continue

                # 7. Check for if block start (classifier: 'if <cond with $var> then[:]' at end of line)
                if cls.kind == "if_block":
                    cond_expr = cls.condition
                    initial_branch = []
                    if_branches = [(cond_expr, initial_branch)]
                    if_else_lines = None
                    if_current_target = initial_branch
                    if_depth = 1
                    idx += 1
                    continue

                # 8. Check for orphan block keywords outside of their block
                if cls.kind in ("endif", "else", "elseif"):
                    print(f"Error: '{cls.keyword}' used without matching 'if' block.")
                    idx += 1
                    continue
                if cls.kind == "endfor":
                    print("Error: 'endfor' used without matching 'foreach' block.")
                    idx += 1
                    continue
                if cls.kind == "endproc":
                    print("Error: 'endproc' used without matching 'defproc' block.")
                    idx += 1
                    continue

                # 9. Check if we're entering multi-line mode
                if (
                    self.multi_line_mode
                    and not cmd.startswith("/")
                    and not in_multi_line
                ):
                    in_multi_line = True
                    multi_line_buffer = [cmd]
                    idx += 1
                    continue

                # 10. Normal single-command execution
                print(f"Executing: {cmd}")
                handled = await self.execute_script_command(cmd, self.handle_escape_command)
                if not handled:
                    print(f"Unknown command in script: {cmd}")

                idx += 1

            if in_multi_line and multi_line_buffer:
                expanded_lines = []
                for line in multi_line_buffer:
                    if line.lstrip().startswith("%"):
                        expanded = self.process_macro_line(line)
                        expanded_lines.append(line if expanded.startswith("ERROR:") else expanded)
                    else:
                        expanded_lines.append(line)
                full_prompt = "\n".join(expanded_lines)
                print(f"Executing multi-line prompt: {full_prompt[:50]}...")
                handled = await self.execute_script_command(full_prompt, self.handle_escape_command)
                if not handled:
                    print(f"Sending prompt to LLM: {full_prompt[:50]}...")
                    print("Prompt sent to LLM successfully")

            # Unclosed constructs abort the script instead of silently swallowing lines
            if in_defproc:
                raise ScriptError("Error: Unclosed defproc at end of script.")
            if foreach_depth > 0:
                raise ScriptError("Error: Unclosed foreach loop at end of script.")
            if if_depth > 0:
                raise ScriptError("Error: Unclosed if block at end of script.")
        finally:
            self.script_context = old_script_context

    async def execute_script(self, script_path: str, interactive: bool = False) -> None:
        """
        Execute a script file containing multiple commands.

        Args:
            script_path: Path to the script file
            interactive: When True, confirmation prompts (skill tool config,
                security ASK verdicts) may read from the user during the run;
                otherwise the run is treated as non-interactive
        """
        old_script_interactive = self.script_interactive
        self.script_interactive = interactive
        try:
            print("Loading script: ", script_path)
            
            # Load macros from macro.chatdsl file in the same directory as the script
            script_dir = os.path.dirname(script_path)
            macro_file = os.path.join(script_dir, "macro.chatdsl")
            if os.path.exists(macro_file):
                self.load_macros(macro_file)
                print(f"Loaded macros from {macro_file}")
            else:
                # Try default location
                self.load_macros()
            
            with open(script_path, "r") as f:
                script_content = f.read()

            # Preprocess to translate localized keywords and commands
            script_content = self.i18n.translate_script(script_content)

            # Robust command extractor supporting multiline quotes and comments
            commands_list = []
            current_command = []
            in_quotes = False
            quote_char = None
            
            lines_content = script_content.split("\n")
            for line in lines_content:
                # If we're not inside quotes, skip full line comments
                if not in_quotes and line.strip().startswith("#"):
                    continue
                
                i = 0
                while i < len(line):
                    char = line[i]
                    
                    if in_quotes:
                        if char == quote_char:
                            in_quotes = False
                            quote_char = None
                            current_command.append(char)
                        else:
                            current_command.append(char)
                    else:
                        # Outside quotes, handle comments and command separators
                        if char == "#":
                            break # End of line comment
                        
                        if char in ('"', "'"):
                            # Only start a quote if it looks like the start of a token
                            # This prevents apostrophes in words (e.g., Assyria's) from starting quotes
                            is_start_of_token = (i == 0 or line[i-1].isspace() or line[i-1] in ('=', ',', '(', '{', '[', ':', '|', '&'))
                            if is_start_of_token:
                                in_quotes = True
                                quote_char = char
                                current_command.append(char)
                            else:
                                current_command.append(char)
                        elif char == ";":
                            if i + 1 < len(line) and line[i+1] == ";":
                                # This is ';;'. Treat it as a single token.
                                cmd = "".join(current_command).strip()
                                if cmd:
                                    commands_list.append(cmd)
                                commands_list.append(";;")
                                current_command = []
                                i += 1
                                continue
                            else:
                                cmd = "".join(current_command).strip()
                                if cmd:
                                    commands_list.append(cmd)
                                current_command = []
                        else:
                            current_command.append(char)
                    i += 1
                
                if not in_quotes:
                    cmd = "".join(current_command).strip()
                    if cmd:
                        commands_list.append(cmd)
                    current_command = []
                else:
                    # Keep the newline as part of the quoted string
                    current_command.append("\n")
            
            # Catch trailing command
            cmd = "".join(current_command).strip()
            if cmd:
                commands_list.append(cmd)

            # Execute command list using execute_command_list
            await self.execute_command_list(commands_list)
            print("Script execution finished")
        except Exception as e:
            print(f"Error executing script: {e!s}")
        finally:
            self.script_context = False
            self.script_interactive = old_script_interactive

    def _can_prompt(self) -> bool:
        """Whether interactive confirmation prompts may read from the user now.

        Prompts are allowed on a real terminal, except during non-interactive
        script runs (script_context without script_interactive) and
        single-run mode. All confirmation sites (skill tool config, security
        ASK verdicts, loop guard) must consult this so they stay in sync.
        """
        if getattr(self, "single_run_mode", False):
            return False
        if getattr(self, "script_context", False) and not getattr(self, "script_interactive", False):
            return False
        try:
            return sys.stdin.isatty()
        except Exception:
            return False

    # =========== RUN COMMAND METHODS ===========

    def check_dangerous(self, command: str) -> str | None:
        """
        Check command for dangerous patterns.
        
        Args:
            command: The shell command to check
            
        Returns:
            Warning message if dangerous pattern found, None otherwise
        """
        import re
        
        DANGEROUS_PATTERNS = [
            # Recursive deletes
            (r'rm\s+-r\b', "Recursive delete (rm -r)"),
            (r'rm\s+--recursive\b', "Recursive delete (rm --recursive)"),
            (r'rm\s+-rf\b', "Recursive force delete (rm -rf)"),
            (r'rm\s+--recursive\s+--force\b', "Recursive force delete"),
            
            # System directory writes
            (r'>\s*(/dev/|/etc/|/usr/|/bin/|/sbin/|/lib/|/boot/|/var/|/opt/)', 
             "Write to critical system directory"),
            
            # Shell features that could be exploited
            (r':\s*\>\s*\S+', "Here-document"),
            (r';\s*', "Command chaining with ;"),
            (r'&&\s*', "AND-chain"),
            (r'\|\s*', "OR-chain"),
            (r'\$\(', "Command substitution"),
            (r'`[^`]+`', "Backtick command substitution"),
            
            # Dangerous commands
            (r'chmod\s+-R\b', "Recursive chmod"),
            (r'chown\s+-R\b', "Recursive chown"),
            (r'mkfs\b', "Filesystem creation"),
            (r'dd\s+if=\s*', "dd command (disk operations)"),
            (r'fdisk\b', "Partition table manipulation"),
            (r'format\b', "Disk formatting"),
            (r'partition\b', "Partition manipulation"),
            (r'mount\b', "Mount filesystems"),
            (r'umount\b', "Unmount filesystems"),
            
            # Privilege escalation
            (r'sudo\b', "Privilege escalation (sudo)"),
            (r'su\s+', "Switch user"),
        ]
        
        for pattern, description in DANGEROUS_PATTERNS:
            if re.search(pattern, command):
                return description
        
        return None

    def execute_shell_command(self, command: str, timeout: int | None = None) -> None:
        """
        Execute a shell command and store output in RUN_COMPLETION and LAST_COMPLETION.
        
        SECURITY: Uses shlex.split() + shell=False to prevent injection.
        Variables are substituted in Python BEFORE shell execution.
        
        Args:
            command: The shell command to execute
            timeout: Optional timeout in seconds (defaults to self.run_timeout)
        """
        import shlex
        import subprocess
        
        if timeout is None:
            timeout = self.run_timeout
        
        # CRITICAL: Variable substitution already happened in the caller
        # So 'command' contains literal strings, not ${VAR} references
        
        # Check for dangerous patterns
        danger = self.check_dangerous(command)
        if danger:
            if self.safe_mode:
                self.buffer_manager.set_script_var('RUN_COMPLETION', 
                    f"Blocked (safe mode): {danger}", allow_protected=True)
                self.buffer_manager.set_script_var('RUN_ERROR', '', allow_protected=True)
                self.buffer_manager.set_script_var('RUN_EXIT_CODE', '-1', allow_protected=True)
                self.buffer_manager.set_script_var('LAST_COMPLETION', 
                    f"Blocked (safe mode): {danger}", allow_protected=True)
                print(f"Blocked: {danger}")
                return
            elif getattr(self, 'safe_mode_askfirst', False):
                confirm = input(f"Warning: {danger} Execute anyway? (y/N): ")
                if confirm.lower() != 'y':
                    self.buffer_manager.set_script_var('RUN_COMPLETION', "Command aborted by user", allow_protected=True)
                    self.buffer_manager.set_script_var('RUN_ERROR', '', allow_protected=True)
                    self.buffer_manager.set_script_var('RUN_EXIT_CODE', '-1', allow_protected=True)
                    self.buffer_manager.set_script_var('LAST_COMPLETION', "Command aborted by user", allow_protected=True)
                    print("Command aborted")
                    return
        
        try:
            # SAFE: No shell=True, uses shlex.split for proper tokenization
            result = subprocess.run(
                shlex.split(command),
                shell=False,  # CRITICAL: Prevents shell injection
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=os.getcwd()
            )
            
            # Store in buffer_manager using RUN_* variables to avoid conflicts
            self.buffer_manager.set_script_var('RUN_COMPLETION', result.stdout, allow_protected=True)
            self.buffer_manager.set_script_var('RUN_ERROR', result.stderr, allow_protected=True)
            self.buffer_manager.set_script_var('RUN_EXIT_CODE', str(result.returncode), allow_protected=True)
            
            # Also store in LAST_COMPLETION for backward compatibility
            self.buffer_manager.set_script_var('LAST_COMPLETION', result.stdout, allow_protected=True)
            
            if result.returncode != 0:
                err_text = result.stderr or result.stdout or ""
                if err_text:
                    print(err_text, end="")
                if err_text and not err_text.endswith('\n'):
                    print()
                print(f"Command exited with code {result.returncode}")
            else:
                if result.stdout:
                    print(result.stdout, end="")
                
        except subprocess.TimeoutExpired:
            error_msg = f"Error: Command timed out after {timeout}s"
            self.buffer_manager.set_script_var('RUN_COMPLETION', error_msg, allow_protected=True)
            self.buffer_manager.set_script_var('RUN_ERROR', '', allow_protected=True)
            self.buffer_manager.set_script_var('RUN_EXIT_CODE', '-2', allow_protected=True)
            self.buffer_manager.set_script_var('LAST_COMPLETION', error_msg, allow_protected=True)
            print(error_msg)
            print("Command exited with code -2")
        except FileNotFoundError as e:
            error_msg = f"Error: Command not found: {e.filename}"
            self.buffer_manager.set_script_var('RUN_COMPLETION', '', allow_protected=True)
            self.buffer_manager.set_script_var('RUN_ERROR', error_msg, allow_protected=True)
            self.buffer_manager.set_script_var('RUN_EXIT_CODE', '-1', allow_protected=True)
            self.buffer_manager.set_script_var('LAST_COMPLETION', '', allow_protected=True)
            print(error_msg)
            print("Command exited with code -1")
        except Exception as e:
            error_msg = f"Error: {e}"
            self.buffer_manager.set_script_var('RUN_COMPLETION', '', allow_protected=True)
            self.buffer_manager.set_script_var('RUN_ERROR', error_msg, allow_protected=True)
            self.buffer_manager.set_script_var('RUN_EXIT_CODE', '-1', allow_protected=True)
            self.buffer_manager.set_script_var('LAST_COMPLETION', '', allow_protected=True)
            print(error_msg)
            print("Command exited with code -1")

    def _is_permanent_capability_error(self, text: str) -> bool:
        """Check if text indicates a non-recoverable client/protocol capability failure."""
        if not text:
            return False
        text_lower = text.lower()
        capability_keywords = [
            "elicitation not supported",
            "method not found",
            "capability not supported",
            "capabilities not supported",
            "protocol error: unsupported"
        ]
        return any(keyword in text_lower for keyword in capability_keywords)

    def _format_capability_error(self, tool_name: str, raw_error: str) -> str:
        """Format permanent capability error with explicit LLM guidance."""
        guidance = (
            "[PERMANENT CAPABILITY ERROR]: Feature not supported by client environment. "
            "DO NOT retry this tool. Select an alternative tool or complete response directly."
        )
        if raw_error:
            if "[PERMANENT CAPABILITY ERROR]" in raw_error:
                return raw_error
            return f"{raw_error.strip()}\n\n{guidance}"
        return guidance

    def _apply_loop_guard_config(self, config_section: dict[str, Any]) -> None:
        """Read loop_guard, loop_guard_repeats and loop_guard_window from [config]."""
        if 'loop_guard' in config_section:
            val = config_section.get('loop_guard')
            if isinstance(val, bool):
                self.loop_guard_enabled = val
            elif str(val).lower() in ('true', '1', 'yes', 'on'):
                self.loop_guard_enabled = True
            elif str(val).lower() in ('false', '0', 'no', 'off'):
                self.loop_guard_enabled = False
        for key, attr in (('loop_guard_repeats', 'loop_guard_repeats'), ('loop_guard_window', 'loop_guard_window')):
            if key in config_section and not isinstance(config_section.get(key), bool):
                try:
                    setattr(self, attr, max(2, int(config_section.get(key))))
                except (ValueError, TypeError):
                    pass

    def _is_security_refusal(self, text: str) -> bool:
        """Check whether a tool return string represents a final security refusal."""
        if not text or not isinstance(text, str):
            return False
        return text.startswith("Security refusal (final):")

    def _format_security_refusal(self, reason: str, request_id: str = "") -> str:
        """Format final security refusal message with localized guidance for the LLM.

        Also records the refusal in ``_last_dispatch_refusal`` so the tool loop can
        count it without inspecting (spoofable) tool output text.
        """
        self._last_dispatch_refusal = {"reason": (reason or "").strip(), "request_id": request_id or ""}
        guidance = "Do not retry this action or an equivalent one. Tell the user what you were trying to do and ask how to proceed."
        if hasattr(self, "i18n") and hasattr(self.i18n, "get_ui_string"):
            guidance = self.i18n.get_ui_string("security_refusal_final", guidance)
        clean_reason = (reason or "").strip()
        if clean_reason.endswith("."):
            return f"Security refusal (final): {clean_reason} {guidance}"
        return f"Security refusal (final): {clean_reason}. {guidance}"

    def _record_and_format_refusal(
        self,
        reason: str,
        request_id: str = "",
        cache_key: str | None = None,
        cache_store: dict | None = None,
    ) -> str:
        """Set dispatch script vars, format refusal, cache if requested, and return refusal string."""
        if hasattr(self, "buffer_manager") and self.buffer_manager is not None:
            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', reason)
            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
            self.buffer_manager.set_script_var('TOOL_DISPATCH_REQUEST_ID', request_id or "")
        refusal_str = self._format_security_refusal(reason, request_id or "")
        if cache_key is not None and cache_store is not None:
            cache_store[cache_key] = (refusal_str, reason, request_id or "")
        return refusal_str

    def _store_security_decision(self, decision: Any, phase: str = "input", outcome: str = "", source: str = "") -> None:
        """Store security decision metadata as a script var for the agentic loop tool record.

        Input and output phases are kept separate so the output check does not
        overwrite the input decision (which may carry an ASK verdict, user outcome,
        and request_id worth auditing).
        """
        from .security.models import Verdict as _Verdict
        sec: dict[str, Any] = {
            "verdict": decision.verdict.value,
            "engine": getattr(getattr(self, "security_manager", None), "engine_type", ""),
            "reason": decision.reason or "",
            "duration_ms": getattr(decision, "duration_ms", 0.0),
        }
        if decision.verdict != _Verdict.ALLOW:
            sec["request_id"] = getattr(decision, "request_id", "")
        if outcome:
            sec["outcome"] = outcome
        if source:
            sec["source"] = source
        if hasattr(self, "buffer_manager") and self.buffer_manager is not None:
            current = self.buffer_manager.get_script_var('SECURITY_DECISION') or {}
            if not isinstance(current, dict):
                current = {}
            current[phase] = sec
            self.buffer_manager.set_script_var('SECURITY_DECISION', current, allow_protected=True)

    def _build_security_refusal_key(self, tool_name: str, tool_args: Any) -> str:
        """Build normalised key for loop security refusal caching."""
        if isinstance(tool_args, str):
            try:
                parsed = json.loads(tool_args)
                if isinstance(parsed, dict):
                    tool_args = parsed
            except Exception:
                pass
        if isinstance(tool_args, dict):
            norm_args = unwrap_tool_args(tool_args)
            args_json = json.dumps(norm_args, sort_keys=True, default=str)
            return f"{tool_name}:{args_json}"
        return f"{tool_name}:{tool_args}"

    def _serve_loop_refusal(
        self,
        store: dict[str, tuple[str, str, str]] | None,
        tool_name: str,
        tool_args: Any,
        kind: str,
        refusal_key: str | None = None,
    ) -> str | None:
        """Return a refusal remembered earlier in this tool loop, or None.

        ``kind`` is "pre-execution" or "output". On a hit the tool is neither
        evaluated nor executed: script variables and the refusal flag are set as
        for the original refusal and a refusal_repeat event is logged.
        """
        if not getattr(self, "in_tool_loop", False) or store is None or not tool_name:
            return None
        key = refusal_key if refusal_key is not None else self._build_security_refusal_key(tool_name, tool_args)
        if key not in store:
            return None
        cached_res, cached_err, orig_req_id = store[key]
        if getattr(self, "security_debug", False):
            print(f"[Security Debug] [LOOP CACHE HIT] Returning stored {kind} refusal for '{tool_name}' without re-evaluating or executing.")
        sec_mgr = getattr(self, "security_manager", None)
        if sec_mgr is not None and hasattr(sec_mgr, "record_refusal_repeat"):
            sec_mgr.record_refusal_repeat(
                request_id=orig_req_id,
                tool=tool_name,
                parameters=tool_args if isinstance(tool_args, dict) else {},
                reason=cached_err,
                session_id=getattr(self, "active_session_id", None) or getattr(self, "session_id", ""),
            )
        if getattr(self, "buffer_manager", None) is not None:
            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', cached_err)
            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
            self.buffer_manager.set_script_var('TOOL_DISPATCH_REQUEST_ID', orig_req_id)
        self._last_dispatch_refusal = {"reason": cached_err, "request_id": orig_req_id}
        from .security.models import PolicyDecision, Verdict
        phase = "output" if kind == "output" else "input"
        cached_dec = PolicyDecision(verdict=Verdict.DENY, reason=cached_err, request_id=orig_req_id)
        self._store_security_decision(cached_dec, phase=phase, source="cache")
        return cached_res

    def _format_refusal_limit_summary(self, refusal_records: list[dict[str, Any]]) -> str:
        """Format a concise summary of refused actions and reasons when loop limit is hit."""
        lines = ["Security refusals during this loop:"]
        for idx, rec in enumerate(refusal_records, 1):
            t_name = rec.get("tool", "unknown")
            r_reason = str(rec.get("reason", "")).strip()
            lines.append(f"{idx}. Tool: {t_name} - Reason: {r_reason}")
        return "\n".join(lines)

    async def _evaluate_output_security(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        raw_output: str,
        is_interactive: bool,
    ) -> str:
        sec_mgr = getattr(self, "security_manager", None)
        if sec_mgr is None or not getattr(sec_mgr, "output_security_enabled", True):
            return raw_output
        if hasattr(sec_mgr, "is_tool_scanned"):
            if not sec_mgr.is_tool_scanned(tool_name):
                return raw_output
        elif tool_name.lower() in getattr(sec_mgr, "DEFAULT_EXEMPT_TOOLS", set()):
            return raw_output
        if not raw_output:
            return raw_output

        # Key for remembering an output refusal in this tool loop. Lookups happen in
        # dispatch_tool before the tool runs, so a refused tool is not re-executed.
        output_cache_key = None
        if getattr(self, "in_tool_loop", False) and self._loop_output_refusals is not None:
            output_cache_key = self._build_security_refusal_key(tool_name, tool_args)

        # Extract textual content from tool output JSON if possible
        content_to_check = raw_output
        stripped = raw_output.lstrip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(raw_output)
                if isinstance(parsed, dict):
                    if "result" in parsed:
                        inner = parsed["result"]
                        if isinstance(inner, str):
                            content_to_check = inner
                        elif isinstance(inner, dict):
                            content_to_check = json.dumps(inner, ensure_ascii=False)
                    elif "error" in parsed:
                        content_to_check = str(parsed["error"])
            except (json.JSONDecodeError, TypeError):
                pass


        post_decision = sec_mgr.evaluate_output(
            tool=tool_name,
            parameters=tool_args if isinstance(tool_args, dict) else {},
            output=content_to_check,
            context={
                "session_id": getattr(self, "active_session_id", None) or getattr(self, "session_id", ""),
                "interactive": is_interactive,
            },
        )
        post_ms = getattr(post_decision, "duration_ms", 0.0)
        self.last_security_duration_ms = getattr(self, "last_security_duration_ms", 0.0) + post_ms
        if hasattr(self, "buffer_manager") and self.buffer_manager is not None:
            self.buffer_manager.set_script_var('SECURITY_EVAL_TIME_MS', f"{self.last_security_duration_ms:.2f}")
        self._store_security_decision(post_decision, phase="output")

        from .security.models import Verdict

        if post_decision.verdict == Verdict.DENY:
            deny_header = self.i18n.get_ui_string("security_output_blocked_header", "[Security Output Block]")
            deny_msg = self.i18n.get_ui_string("security_output_blocked_msg", f"Output Withheld: {post_decision.reason}", reason=post_decision.reason)
            if self.security_debug:
                print(f"[Security Debug] [OUTPUT DENY] Suppressed output of tool '{tool_name}': {post_decision.reason}")
            print(f"\n{deny_header} {deny_msg}")
            if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                self.logging_manager.log_message(f"[Security Audit] BLOCKED OUTPUT of tool '{tool_name}'. Reason: {post_decision.reason}")
            return self._record_and_format_refusal(
                deny_msg,
                getattr(post_decision, "request_id", ""),
                cache_key=output_cache_key,
                cache_store=self._loop_output_refusals,
            )

        elif post_decision.verdict == Verdict.ASK:
            def _record_post_outcome(outcome: str) -> None:
                record = getattr(sec_mgr, "record_outcome", None)
                if record is not None:
                    try:
                        record(post_decision, outcome, tool=tool_name)
                    except Exception:
                        pass
                self._store_security_decision(post_decision, phase="output", outcome=outcome)

            if getattr(self, "auto_approve", False):
                _record_post_outcome("auto_approved_yes_flag")
                if self.security_debug:
                    print(f"[Security Debug] [OUTPUT ACCEPT] Auto-approved output of '{tool_name}' via --yes flag.")
                if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                    self.logging_manager.log_message(f"[Security Audit] AUTO-APPROVED OUTPUT of tool '{tool_name}' via --yes flag. Reason: {post_decision.reason}")
                return raw_output

            if not is_interactive:
                non_interactive_policy = getattr(sec_mgr, "non_interactive_ask", "deny").lower()
                if non_interactive_policy == "allow":
                    _record_post_outcome("auto_approved_non_interactive")
                    if self.security_debug:
                        print(f"[Security Debug] [OUTPUT ACCEPT] Auto-approved output of '{tool_name}' via non_interactive_ask policy.")
                    if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                        self.logging_manager.log_message(f"[Security Audit] AUTO-APPROVED OUTPUT of tool '{tool_name}' via non_interactive_ask policy. Reason: {post_decision.reason}")
                    return raw_output
                else:
                    _record_post_outcome("blocked_non_interactive")
                    deny_header = self.i18n.get_ui_string("security_output_blocked_header", "[Security Output Block]") if hasattr(self, "i18n") and hasattr(self.i18n, "get_ui_string") else "[Security Output Block]"
                    block_msg = f"Non-interactive session blocked output review for '{tool_name}': {post_decision.reason}"
                    if self.security_debug:
                        print(f"[Security Debug] [OUTPUT DENY] Non-interactive execution blocked output of '{tool_name}'.")
                    print(f"\n{deny_header} {block_msg}")
                    if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                        self.logging_manager.log_message(f"[Security Audit] BLOCKED NON-INTERACTIVE OUTPUT of tool '{tool_name}'. Reason: {post_decision.reason}")
                    return self._record_and_format_refusal(
                        block_msg,
                        getattr(post_decision, "request_id", ""),
                        cache_key=output_cache_key,
                        cache_store=self._loop_output_refusals,
                    )

            prompt_title = post_decision.prompt_details.title if post_decision.prompt_details else "Sensitive Output Review"
            prompt_msg = post_decision.prompt_details.message if post_decision.prompt_details else f"Output from '{tool_name}' contains potential sensitive material: {post_decision.reason}"
            yes_char, no_char = self.i18n.get_prompt_choice_letters() if hasattr(self, "i18n") and hasattr(self.i18n, "get_prompt_choice_letters") else ("y", "n")
            prompt_str = self.i18n.get_ui_string("security_output_proceed_prompt", f"Authorize LLM to view this output? [{yes_char}/{no_char}]: ", yes_char=yes_char, no_char=no_char) if hasattr(self, "i18n") and hasattr(self.i18n, "get_ui_string") else f"Authorize LLM to view this output? [{yes_char}/{no_char}]: "

            print(f"\n{'='*60}")
            print(f"[{prompt_title}] {prompt_msg}")
            print(f"Reason: {post_decision.reason}")
            print(f"{'='*60}")
            try:
                answer = (await asyncio.to_thread(input, prompt_str)).strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = no_char

            is_aff = self.i18n.is_affirmative(answer) if hasattr(self, "i18n") and hasattr(self.i18n, "is_affirmative") else answer in ("y", "yes")
            if is_aff:
                _record_post_outcome("approved")
                if self.security_debug:
                    print(f"[Security Debug] [OUTPUT ACCEPT] User approved output of '{tool_name}'.")
                if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                    self.logging_manager.log_message(f"[Security Audit] USER APPROVED OUTPUT of tool '{tool_name}'. Reason: {post_decision.reason}")
                return raw_output
            else:
                _record_post_outcome("declined")
                cancel_msg = f"User declined LLM access to output of tool '{tool_name}'."
                print(f"[Security Block] {cancel_msg}")
                if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                    self.logging_manager.log_message(f"[Security Audit] USER DECLINED OUTPUT of tool '{tool_name}'. Reason: {post_decision.reason}")
                return self._record_and_format_refusal(
                    cancel_msg,
                    getattr(post_decision, "request_id", ""),
                    cache_key=output_cache_key,
                    cache_store=self._loop_output_refusals,
                )

        return raw_output

    async def dispatch_tool(self, invocation_json: str | None = None) -> str:
        """
        Dispatch a tool invocation to the dispatcher.
        
        Args:
            invocation_json: JSON string containing tool invocation. If None, uses LAST_COMPLETION.
        
        Returns:
            JSON result from dispatcher or MCP server as string
        """
        import json
        import os
        import subprocess
        import tempfile
        
        # Refusal state describes this dispatch only
        self._last_dispatch_refusal = None
        if getattr(self, "buffer_manager", None) is not None:
            self.buffer_manager.set_script_var('TOOL_DISPATCH_REQUEST_ID', '')

        # Use LAST_COMPLETION if no invocation_json provided
        if invocation_json is None:
            invocation_json = self.buffer_manager.get_script_var('LAST_COMPLETION') or ""
        
        if not invocation_json.strip():
            print("No tool invocation to dispatch")
            return ""
            
        # Extract clean tool call if possible, to be robust to conversational formatting
        tool_call = self.extract_tool_call(invocation_json)
        if tool_call:
            invocation_json = json.dumps(tool_call)
        else:
            try:
                tool_call = json.loads(invocation_json)
            except json.JSONDecodeError:
                pass
        
        if tool_call and isinstance(tool_call, dict):
            tool_name = tool_call.get("tool", "")
            raw_args = (
                tool_call.get("arguments")
                if "arguments" in tool_call
                else tool_call.get("parameters")
                if "parameters" in tool_call
                else tool_call.get("args", {})
            )
            tool_args = unwrap_tool_args(raw_args or {})
            tool_call["arguments"] = tool_args
            invocation_json = json.dumps(tool_call)

            is_interactive = self._can_prompt()

            async def _finalize_tool_return(res_str: str) -> str:
                return await self._evaluate_output_security(tool_name, tool_args, res_str, is_interactive)

            # --- Security Policy Interception ---

            sec_mgr = getattr(self, "security_manager", None)
            self.last_security_duration_ms = 0.0
            if hasattr(self, "buffer_manager") and self.buffer_manager is not None:
                self.buffer_manager.set_script_var('SECURITY_DECISION', None, allow_protected=True)

            def _record_sec_outcome(outcome: str) -> None:
                """Log what happened to an ASK decision (joined to the decision by request_id)."""
                record = getattr(sec_mgr, "record_outcome", None)
                if record is not None:
                    try:
                        record(sec_decision, outcome, tool=tool_name)
                    except Exception:
                        pass
                self._store_security_decision(sec_decision, outcome=outcome)
            # Refusals remembered in this tool loop: no new evaluation, prompt or execution.
            # Output refusals are checked too, so a tool whose output was refused is not run again.
            sec_cache_key = None
            if getattr(self, "in_tool_loop", False) and tool_name:
                sec_cache_key = self._build_security_refusal_key(tool_name, tool_args)
            for _store, _kind in ((self._loop_security_refusals, "pre-execution"), (self._loop_output_refusals, "output")):
                _cached = self._serve_loop_refusal(_store, tool_name, tool_args, _kind, refusal_key=sec_cache_key)
                if _cached is not None:
                    return _cached

            if sec_mgr is not None and tool_name:
                from .security.models import Verdict
                sec_decision = sec_mgr.evaluate(
                    tool=tool_name,
                    parameters=tool_args if isinstance(tool_args, dict) else {},
                    context={
                        "session_id": getattr(self, "active_session_id", None) or getattr(self, "session_id", ""),
                        "interactive": is_interactive,
                    },
                )
                self.last_security_duration_ms = getattr(sec_decision, "duration_ms", 0.0)
                if hasattr(self, "buffer_manager") and self.buffer_manager is not None:
                    self.buffer_manager.set_script_var('SECURITY_EVAL_TIME_MS', f"{self.last_security_duration_ms:.2f}")
                self._store_security_decision(sec_decision)
                if sec_decision.verdict == Verdict.DENY:
                    deny_header = self.i18n.get_ui_string("security_blocked_header", "[Security Block]")
                    deny_msg = self.i18n.get_ui_string("security_blocked_msg", f"Security Policy Blocked: {sec_decision.reason}", reason=sec_decision.reason)
                    if self.security_debug:
                        print(f"[Security Debug] [SPECIAL DENY] Blocked tool '{tool_name}': {sec_decision.reason}")
                    print(f"\n{deny_header} {deny_msg}")
                    if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                        self.logging_manager.log_message(f"[Security Audit] BLOCKED tool '{tool_name}'. Reason: {sec_decision.reason}")
                    return self._record_and_format_refusal(
                        deny_msg,
                        getattr(sec_decision, "request_id", ""),
                        cache_key=sec_cache_key,
                        cache_store=self._loop_security_refusals,
                    )
                elif sec_decision.verdict == Verdict.ASK:
                    if getattr(self, "auto_approve", False):
                        _record_sec_outcome("auto_approved_yes_flag")
                        if self.security_debug:
                            print(f"[Security Debug] [AUTO-APPROVE] Tool '{tool_name}' auto-approved via --yes flag.")
                        if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                            self.logging_manager.log_message(f"[Security Audit] AUTO-APPROVED tool '{tool_name}' via --yes flag. Reason: {sec_decision.reason}")
                    elif not is_interactive:
                        non_interactive_policy = getattr(sec_mgr, "non_interactive_ask", "deny").lower()
                        if non_interactive_policy == "allow":
                            _record_sec_outcome("auto_approved_non_interactive")
                            if self.security_debug:
                                print(f"[Security Debug] [AUTO-APPROVE] Tool '{tool_name}' auto-approved via non_interactive_ask policy.")
                            if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                                self.logging_manager.log_message(f"[Security Audit] AUTO-APPROVED tool '{tool_name}' via non_interactive_ask policy. Reason: {sec_decision.reason}")
                        else:
                            _record_sec_outcome("blocked_non_interactive")
                            deny_header = self.i18n.get_ui_string("security_blocked_header", "[Security Block]")
                            cancel_msg = self.i18n.get_ui_string(
                                "security_blocked_non_interactive",
                                f"Security Policy Blocked: Non-interactive execution of '{tool_name}' rejected by non_interactive_ask policy (Reason: {sec_decision.reason}).",
                                tool=tool_name,
                                reason=sec_decision.reason,
                            )
                            if self.security_debug:
                                print(f"[Security Debug] [DENY] Non-interactive execution of '{tool_name}' blocked by policy.")
                            print(f"\n{deny_header} {cancel_msg}")
                            if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                                self.logging_manager.log_message(f"[Security Audit] BLOCKED non-interactive tool '{tool_name}'. Reason: {sec_decision.reason}")
                            return self._record_and_format_refusal(
                                cancel_msg,
                                getattr(sec_decision, "request_id", ""),
                                cache_key=sec_cache_key,
                                cache_store=self._loop_security_refusals,
                            )
                    else:
                        risk = sec_decision.prompt_details.risk_level if sec_decision.prompt_details else "medium"
                        msg = sec_decision.prompt_details.message if sec_decision.prompt_details else f"Authorize '{tool_name}'?"
                        title_str = self.i18n.get_ui_string("security_confirm_title", f"[Security Confirmation Required] ({risk.upper()} risk)", risk=risk.upper())
                        tool_lbl = self.i18n.get_ui_string("security_tool_label", "Tool")
                        reason_lbl = self.i18n.get_ui_string("security_reason_label", "Reason")
                        yes_char, no_char = self.i18n.get_prompt_choice_letters()
                        prompt_str = self.i18n.get_ui_string("security_proceed_prompt", f"Proceed with execution? [{yes_char}/{no_char}]: ", yes_char=yes_char, no_char=no_char)
                        print(f"\n{title_str}")
                        print(f"  {tool_lbl}: {tool_name}")
                        print(f"  {reason_lbl}: {sec_decision.reason}")
                        try:
                            ans = await asyncio.to_thread(input, prompt_str)
                            ans = ans.strip().lower()
                        except (EOFError, KeyboardInterrupt):
                            ans = "n"
                        if not self.i18n.is_affirmative(ans):
                            _record_sec_outcome("declined")
                            cancel_msg = self.i18n.get_ui_string(
                                "security_declined_msg",
                                f"Security Authorization Denied: User declined execution of '{tool_name}'.",
                                tool=tool_name,
                            )
                            if self.security_debug:
                                print(f"[Security Debug] [DENY] User rejected authorization for tool '{tool_name}'.")
                            if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                                self.logging_manager.log_message(f"[Security Audit] USER DECLINED tool '{tool_name}'. Reason: {sec_decision.reason}")
                            print(f"[Security] {cancel_msg}")
                            return self._record_and_format_refusal(
                                cancel_msg,
                                getattr(sec_decision, "request_id", ""),
                                cache_key=sec_cache_key,
                                cache_store=self._loop_security_refusals,
                            )
                        else:
                            _record_sec_outcome("approved")
                            if self.security_debug:
                                print(f"[Security Debug] [ACCEPT] User approved execution of tool '{tool_name}'.")
                            if hasattr(self, "logging_manager") and getattr(self.logging_manager, "logging_active", False):
                                self.logging_manager.log_message(f"[Security Audit] USER APPROVED tool '{tool_name}'. Reason: {sec_decision.reason}")
                elif sec_decision.verdict == Verdict.ALLOW:
                    if self.security_debug:
                        print(f"[Security Debug] [ACCEPT] Permitted execution of tool '{tool_name}'.")

            if tool_name.startswith("mcp__"):
                parts = tool_name.split("__", 2)
                if len(parts) >= 3:
                    server_name = parts[1]
                    mcp_tool_name = parts[2]
                    arguments = tool_call.get("arguments", {})
                    
                    is_enabled = self.tool_overrides.get(tool_name, True)
                    if not is_enabled:
                        err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                        print(err_msg)
                        return err_msg
                    
                    print(f"Executing MCP tool '{mcp_tool_name}' on server '{server_name}'...")
                    try:
                        if not self.mcp_manager:
                            raise RuntimeError("MCP client manager is not initialized.")
                        
                        result_str = await self.mcp_manager.execute_tool(server_name, mcp_tool_name, arguments)
                        
                        if self._is_permanent_capability_error(result_str):
                            result_str = self._format_capability_error(tool_name, result_str)
                            self.tool_overrides[tool_name] = False
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', result_str)
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                        else:
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                        print("MCP tool executed successfully")
                        return await _finalize_tool_return(result_str)
                    except Exception as e:
                        err_msg = f"MCP tool execution failed: {e}"
                        if self._is_permanent_capability_error(err_msg):
                            err_msg = self._format_capability_error(tool_name, err_msg)
                            self.tool_overrides[tool_name] = False
                        print(err_msg)
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', err_msg)
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                        return await _finalize_tool_return(f"Error: {err_msg}")

            elif tool_name == "get_context_metrics":
                is_enabled = self.tool_overrides.get(tool_name, True)
                if not is_enabled:
                    err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                    print(err_msg)
                    return err_msg
                try:
                    from .tools.context_utils import get_context_metrics
                    args = tool_call.get("arguments", {})
                    scope = args.get("scope", "all")
                    target_var = args.get("target_variable")
                    res = get_context_metrics(scope=scope, target_variable=target_var, app=self)
                    result_str = json.dumps({"status": "success", "tool": tool_name, "result": res}, indent=2, ensure_ascii=False)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                    print("Tool dispatched successfully (in-process context_metrics)")
                    return await _finalize_tool_return(result_str)
                except Exception as e:
                    err_msg = f"Error: Context metrics tool execution failed: {e}"
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                    return await _finalize_tool_return(err_msg)
            elif tool_name in ("session_search", "session_get"):
                is_enabled = self.tool_overrides.get(tool_name, True)
                if not is_enabled:
                    err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                    print(err_msg)
                    return err_msg
                try:
                    from .tools.context_query import session_get, session_search
                    args = tool_call.get("arguments", {}) or {}
                    if tool_name == "session_search":
                        res = session_search(app=self, **args)
                    else:
                        res = session_get(app=self, **args)
                    result_str = json.dumps({"status": "success", "tool": tool_name, "result": res}, indent=2, ensure_ascii=False)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                    print(f"Tool dispatched successfully (in-process {tool_name})")
                    return await _finalize_tool_return(result_str)
                except Exception as e:
                    err_msg = f"Error: {tool_name} execution failed: {e}"
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                    return await _finalize_tool_return(err_msg)

            elif tool_name == "ask_user":
                is_enabled = self.tool_overrides.get(tool_name, True)
                if not is_enabled:
                    err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                    print(err_msg)
                    return err_msg
                try:
                    from .tools.interact_utils import ask_user
                    # Already normalized by unwrap_tool_args at the top of dispatch_tool,
                    # so these are exactly the arguments the security check judged.
                    args = tool_call.get("arguments", {}) or {}

                    res = ask_user(
                        prompt=args.get("prompt", ""),
                        choices=args.get("choices") or None,
                        question_type=args.get("question_type", "text"),
                        target_variable=args.get("target_variable"),
                        app=self,
                    )
                    result_str = json.dumps(
                        {"status": res["status"], "tool": tool_name, "result": res},
                        indent=2,
                        ensure_ascii=False,
                    )
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                    if res["status"] == "success":
                        print(f"\n[ask_user] Recorded answer: {res['answer']!r}")
                    elif res["status"] == "skipped":
                        print(f"\n[ask_user] Skipped: {res.get('reason', '')}")
                    return await _finalize_tool_return(result_str)
                except Exception as e:
                    err_msg = f"Error: ask_user tool execution failed: {e}"
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                    return await _finalize_tool_return(err_msg)
            elif tool_name in ("decide_score", "decide_choice", "decide_noul"):
                is_enabled = self.tool_overrides.get(tool_name, False)
                if not is_enabled:
                    cfg = self._load_tools_config()
                    is_enabled = cfg.get("tools", {}).get(tool_name, {}).get("enabled", False)
                if not is_enabled:
                    err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                    print(err_msg)
                    return err_msg
                try:
                    from .tools.decide_tools import (
                        async_decide_choice,
                        async_decide_noul,
                        async_decide_score,
                    )
                    # Already normalized by unwrap_tool_args at the top of dispatch_tool,
                    # so these are exactly the arguments the security check judged.
                    args = tool_call.get("arguments", {}) or {}

                    if tool_name == "decide_score":
                        res = await async_decide_score(app=self, **args)
                    elif tool_name == "decide_choice":
                        res = await async_decide_choice(app=self, **args)
                    else:
                        res = await async_decide_noul(app=self, **args)

                    result_str = json.dumps(
                        {"status": res["status"], "tool": tool_name, "result": res},
                        indent=2,
                        ensure_ascii=False,
                    )
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                    print(f"Tool dispatched successfully (in-process {tool_name})")
                    return await _finalize_tool_return(result_str)
                except Exception as e:
                    err_msg = f"Error: {tool_name} execution failed: {e}"
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                    return await _finalize_tool_return(err_msg)
            elif tool_name in ("call_skill", "search_skills"):
                is_enabled = self.tool_overrides.get(tool_name, True)
                if not is_enabled:
                    err_msg = f"Error: Tool '{tool_name}' is currently disabled."
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', err_msg)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
                    print(err_msg)
                    return err_msg
                try:
                    from .tools import skill_utils
                    # Already normalized by unwrap_tool_args at the top of dispatch_tool,
                    # so these are exactly the arguments the security check judged.
                    args = tool_call.get("arguments", {}) or {}

                    if tool_name == "call_skill":
                        res = skill_utils.call_skill(
                            name=args.get("name", ""),
                            app=self,
                        )
                    else:
                        # Coerce limit safely: model may pass a string or invalid value
                        raw_limit = args.get("limit", 10)
                        try:
                            limit_val = int(raw_limit)
                        except (TypeError, ValueError):
                            limit_val = 10
                        res = skill_utils.search_skills(
                            query=args.get("query", ""),
                            limit=limit_val,
                            app=self,
                        )

                    result_str = json.dumps(
                        {"status": res["status"], "tool": tool_name, "result": res},
                        indent=2,
                        ensure_ascii=False,
                    )
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                    if res["status"] == "success":
                        print(f"Tool dispatched successfully (in-process {tool_name})")
                    else:
                        print(f"{tool_name} failed: {res.get('reason', 'unknown')}")
                    return await _finalize_tool_return(result_str)
                except Exception as e:
                    err_msg = f"Error: {tool_name} tool execution failed: {e}"
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                    return await _finalize_tool_return(err_msg)


        # Create a temporary file for the invocation
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json', delete=False) as tmp_file:
            tmp_file.write(invocation_json)
            tmp_path = tmp_file.name
        
        try:
            # Build the dispatcher command
            dispatcher_path = os.path.join(os.path.dirname(__file__), 'dispatcher.py')
            user_config_path = os.path.expanduser('~/.config/chatybot/tools_config.toml')
            package_config = os.path.join(os.path.dirname(__file__), 'tools_config.toml')
            from .config_sync import sync_toml_file
            sync_toml_file(package_config, user_config_path, "tools_config.toml")
            config_path = user_config_path if os.path.exists(user_config_path) else package_config
            
            # Check if dispatcher exists
            if not os.path.exists(dispatcher_path):
                print(f"Dispatcher not found: {dispatcher_path}")
                return ""
            
            # Run the dispatcher with overrides
            env = os.environ.copy()
            env["CHATYBOT_TOOL_OVERRIDES"] = json.dumps(self.tool_overrides)
            if self.active_session_id:
                env["CHATYBOT_ACTIVE_SESSION_ID"] = str(self.active_session_id)
            if hasattr(self, "session_dir") and self.session_dir:
                env["CHATYBOT_SESSION_DIR"] = str(self.session_dir)
            env["CHATYBOT_ENABLE_CHAT_HISTORY"] = "1" if getattr(self, "enable_chat_history", True) else "0"
            env["CHATYBOT_BACKUP_ON_WRITE"] = "1" if getattr(self, "backup_file_on_write", True) else "0"
            if getattr(self, "trace_raw_payload", False):
                env["CHATYBOT_TRACE_RAW_PAYLOAD"] = "1"
            try:
                from . import chatydb
                active_db = chatydb.get_active_db()
                if active_db:
                    env["CHATYBOT_ACTIVE_DB"] = active_db
            except Exception:
                pass
            python_cmd = sys.executable or (
                'python' if sys.platform == 'win32' else ('python3' if shutil.which('python3') else 'python')
            )
            cmd = [python_cmd, dispatcher_path, tmp_path, '--config', config_path]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.tool_timeout,
                env=env
            )
            
            # Store result in buffer_manager
            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result.stdout)
            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', result.stderr)
            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', str(result.returncode))
            
            if result.returncode != 0:
                print(f"Tool dispatch failed with exit code {result.returncode}")
                err_msg = f"Error: Tool execution failed with exit code {result.returncode}: {result.stderr or result.stdout or 'Unknown error'}"
                return await _finalize_tool_return(err_msg)
            else:
                print("Tool dispatched successfully")
                if tool_call and tool_call.get('tool') == 'change_dir':
                    path = tool_call.get('arguments', {}).get('path')
                    if path:
                        try:
                            os.chdir(path)
                            print(f"Main process updated CWD to: {os.getcwd()}")
                        except Exception as e:
                            print(f"Warning: Failed to update main process CWD to {path}: {e}")

                final_output = await _finalize_tool_return(result.stdout)

                # Automatically populate script_vars if tool call requested target_variable and tool succeeded and output was allowed
                if final_output == result.stdout:
                    try:
                        res_json = json.loads(result.stdout)
                        if isinstance(res_json, dict) and res_json.get("status") == "success":
                            inner_res = res_json.get("result", {})
                            target_var = None
                            val = None
                            if isinstance(inner_res, dict):
                                target_var = inner_res.get("target_variable")
                                val = inner_res.get("result")
                            if not target_var and tool_call and isinstance(tool_call, dict):
                                target_var = tool_call.get("arguments", {}).get("target_variable")
                            if target_var and val is not None:
                                var_name = str(target_var).strip().lstrip("$")
                                self.buffer_manager.set_script_var(var_name, val, allow_protected=True)
                                if isinstance(inner_res, dict):
                                    if "confidence" in inner_res:
                                        self.buffer_manager.set_script_var(f"{var_name}_conf", f"{float(inner_res['confidence']):.2f}", allow_protected=True)
                                    if "top_probability" in inner_res:
                                        self.buffer_manager.set_script_var(f"{var_name}_prob", f"{float(inner_res['top_probability']):.2f}", allow_protected=True)
                    except (json.JSONDecodeError, TypeError):
                        pass

                return final_output

            
        except (json.JSONDecodeError, TypeError) as e:
            print(f"Error dispatching tool: {e}")
            self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', str(e))
            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '-1')
            err_msg = f"Error: Tool dispatch failed: {e!s}"
            return await _finalize_tool_return(err_msg)
        finally:
            # Clean up temp file
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def extract_tool_call(self, text: str) -> dict[str, Any] | None:
        """
        Extract a tool call JSON block from conversational text.
        Returns a dictionary if a valid tool call is found, and None otherwise.
        """
        calls = self.extract_tool_calls(text)
        return calls[0] if calls else None

    def get_known_tool_names(self) -> set:
        """Return the set of all known/registered tool names including built-in and MCP tools."""
        names = {
            "run_command", "read_file", "write_file", "list_directory", "find_files",
            "replace_file_content", "patch_file", "file_info", "delete_file",
            "make_directory", "remove_directory", "read_url", "extract_code",
            "ask_user", "get_context_metrics", "session_search", "session_get",
            "call_skill", "search_skills"
        }
        try:
            cfg = self._load_tools_config()
            if cfg and "tools" in cfg:
                names.update(cfg["tools"].keys())
        except Exception:
            pass
        if getattr(self, "mcp_manager", None) and isinstance(getattr(self.mcp_manager, "cached_schemas", None), dict):
            for server, tlist in self.mcp_manager.cached_schemas.items():
                for t in tlist:
                    names.add(f"mcp__{server}__{t.name}")
                    names.add(t.name)
        if hasattr(self, "tool_overrides"):
            names.update(self.tool_overrides.keys())
        return names

    def extract_tool_calls(self, text: str) -> list[dict[str, Any]]:
        """
        Extract all tool call JSON blocks from conversational text.
        Supports standard JSON blocks, Gemma 4 native tool call syntax (<|tool_call>call:tool_name{...}<tool_call|>),
        FunctionGemma syntax, XML-style function/parameter syntax (<tool_call><function=name><parameter=key>val</parameter></function></tool_call>),
        Anthropic/MCP <tool_use> container blocks, YAML/key-value blocks, Kimi K2 special-token instruction syntax
        (<|tool_calls_section_begin|><|tool_call_begin|>functions.tool_name:id<|tool_call_argument_begin|>{...}<|tool_call_end|><|tool_calls_section_end|>),
        DeepSeek DSML markup (<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name="...">...),
        unquoted keys, unescaped inner quotes, and single-quoted dictionaries.
        Returns a list of dictionaries for all valid tool calls found.
        """
        import json
        import re
        from typing import Any

        known_tools = self.get_known_tool_names()
        reserved_tool_tags = {
            "name", "invoke", "invoke_name", "parameter", "parameters",
            "param", "arguments", "args", "dots_function_call", "action",
            "tool_call", "tool_use", "tool", "function", "call",
            "json", "python", "bash", "sh", "text"
        }

        def clean_json_string(s: str) -> str:
            # Remove single line comments starting with // or #, respecting quotes across newlines
            cleaned_chars = []
            in_quote = False
            escaped = False
            i = 0
            n = len(s)
            while i < n:
                char = s[i]
                if escaped:
                    cleaned_chars.append(char)
                    escaped = False
                    i += 1
                    continue
                
                if char == '\\':
                    cleaned_chars.append(char)
                    escaped = True
                    i += 1
                    continue
                
                if char == '"':
                    in_quote = not in_quote
                    cleaned_chars.append(char)
                    i += 1
                    continue
                
                if in_quote and char == '\n':
                    cleaned_chars.append('\\')
                    cleaned_chars.append('n')
                    i += 1
                    continue
                
                if not in_quote and (char == '#' or s[i:i+2] == '//'):
                    # Skip until next newline or end of string
                    while i < n and s[i] != '\n':
                        i += 1
                    continue
                
                cleaned_chars.append(char)
                i += 1
                
            cleaned = "".join(cleaned_chars)
            # Remove trailing commas before closing braces/brackets
            cleaned = re.sub(r',\s*([\]}])', r'\1', cleaned)
            return cleaned

        def repair_json_unescaped_quotes(s: str) -> str:
            out = []
            i = 0
            n = len(s)
            in_string = False
            expecting_key = True

            while i < n:
                c = s[i]
                if c == "\\":
                    out.append(c)
                    if i + 1 < n:
                        out.append(s[i + 1])
                        i += 2
                    else:
                        i += 1
                    continue

                if c == '"':
                    if not in_string:
                        in_string = True
                        out.append(c)
                        i += 1
                    else:
                        peek = i + 1
                        while peek < n and s[peek] in " \t\r\n":
                            peek += 1
                        if expecting_key and peek < n and s[peek] == ':':
                            in_string = False
                            expecting_key = False
                            out.append(c)
                            i += 1
                        elif not expecting_key and peek < n and s[peek] in (',', '}', ']'):
                            in_string = False
                            if s[peek] == ',':
                                expecting_key = True
                            out.append(c)
                            i += 1
                        else:
                            out.append('\\"')
                            i += 1
                else:
                    if not in_string:
                        if c in ('{', ','):
                            expecting_key = True
                        elif c == ':':
                            expecting_key = False
                    out.append(c)
                    i += 1

            return "".join(out)

        def fix_unquoted_json(s: str) -> str:
            buf = []
            in_quote = False
            quote_char = None
            escaped = False
            i = 0
            n = len(s)
            while i < n:
                char = s[i]
                if escaped:
                    buf.append(char)
                    escaped = False
                    i += 1
                    continue
                if char == '\\':
                    buf.append(char)
                    escaped = True
                    i += 1
                    continue
                if in_quote:
                    if char == quote_char:
                        in_quote = False
                        buf.append('"')
                    elif quote_char == "'" and char == '"':
                        buf.append('\\"')
                    else:
                        buf.append(char)
                    i += 1
                    continue
                else:
                    if char in ('"', "'"):
                        in_quote = True
                        quote_char = char
                        buf.append('"')
                        i += 1
                        continue
                    else:
                        buf.append(char)
                        i += 1

            buf_str = "".join(buf)
            out = []
            in_quote = False
            escaped = False
            i = 0
            n = len(buf_str)
            while i < n:
                char = buf_str[i]
                if escaped:
                    out.append(char)
                    escaped = False
                    i += 1
                    continue
                if char == '\\':
                    out.append(char)
                    escaped = True
                    i += 1
                    continue
                if char == '"':
                    in_quote = not in_quote
                    out.append(char)
                    i += 1
                    continue

                if not in_quote and (char.isalpha() or char == '_'):
                    start = i
                    while i < n and (buf_str[i].isalnum() or buf_str[i] == '_'):
                        i += 1
                    ident = buf_str[start:i]
                    peek = i
                    while peek < n and buf_str[peek].isspace():
                        peek += 1
                    if peek < n and buf_str[peek] == ':':
                        out.append(f'"{ident}"')
                    else:
                        if ident == "True":
                            out.append("true")
                        elif ident == "False":
                            out.append("false")
                        elif ident == "None":
                            out.append("null")
                        else:
                            out.append(ident)
                    continue

                out.append(char)
                i += 1

            return clean_json_string("".join(out))

        def sanitize_json_types(obj: Any) -> Any:
            """Recursively normalize non-JSON types (e.g. Python set/frozenset to list, tuples to lists, Ellipsis to '...')."""
            if obj is Ellipsis:
                return "..."
            if isinstance(obj, dict):
                return {str(k): sanitize_json_types(v) for k, v in obj.items()}
            elif isinstance(obj, (list, tuple, set, frozenset)):
                return [sanitize_json_types(item) for item in obj]
            return obj

        def parse_json_or_dict(s: str) -> dict[str, Any] | None:
            if not isinstance(s, str):
                return None
            try:
                cleaned = clean_json_string(s)
                data = json.loads(cleaned)
                if isinstance(data, dict):
                    return sanitize_json_types(data)
            except json.JSONDecodeError:
                pass

            try:
                repaired = repair_json_unescaped_quotes(cleaned if 'cleaned' in locals() else s)
                data = json.loads(repaired)
                if isinstance(data, dict):
                    return sanitize_json_types(data)
            except json.JSONDecodeError:
                pass

            try:
                fixed = fix_unquoted_json(s)
                data = json.loads(fixed)
                if isinstance(data, dict):
                    return sanitize_json_types(data)
            except json.JSONDecodeError:
                pass

            try:
                import ast
                data = ast.literal_eval(s)
                if isinstance(data, dict):
                    return sanitize_json_types(data)
            except Exception:
                pass

            # If s contains extra trailing text/braces or leading junk, attempt to isolate the first balanced {...}
            if "{" in s:
                first_brace = s.find("{")
                brace_count = 0
                in_quote = False
                escaped = False
                quote_char = None
                for idx in range(first_brace, len(s)):
                    ch = s[idx]
                    if escaped:
                        escaped = False
                    elif ch == '\\':
                        escaped = True
                    elif ch in ('"', "'"):
                        if not in_quote:
                            in_quote = True
                            quote_char = ch
                        elif ch == quote_char:
                            in_quote = False
                    elif not in_quote:
                        if ch == '{':
                            brace_count += 1
                        elif ch == '}':
                            brace_count -= 1
                            if brace_count == 0:
                                sub = s[first_brace:idx + 1]
                                if sub != s:
                                    res = parse_json_or_dict(sub)
                                    if res:
                                        return res
                                break

            return None

        def normalize_tool_call(data: Any) -> dict[str, Any] | None:
            if isinstance(data, str):
                parsed = parse_json_or_dict(data)
                if isinstance(parsed, dict):
                    data = parsed

            if isinstance(data, dict):
                data = sanitize_json_types(data)
                
                # Check for nested envelopes (e.g. {"tool": "json", "arguments": {"tool": "write_file", ...}}
                # or {"action": {"tool": "write_file", ...}})
                for envelope_key in ("tool", "name", "function", "action"):
                    if envelope_key in data:
                        env_val = str(data[envelope_key]).lower()
                        if env_val in ("json", "tool", "call", "action", "function", "bash", "execute"):
                            args_cand = data.get("arguments") if "arguments" in data else data.get("args") if "args" in data else data.get("parameters")
                            if isinstance(args_cand, str):
                                parsed_cand = parse_json_or_dict(args_cand)
                                if isinstance(parsed_cand, dict):
                                    args_cand = parsed_cand
                            if isinstance(args_cand, dict):
                                nested = normalize_tool_call(args_cand)
                                if nested and nested.get("tool", "").lower() not in reserved_tool_tags:
                                    return nested

                if "tool" in data:
                    tool_name = str(data["tool"])
                    if "." in tool_name:
                        tool_name = tool_name.split(".")[-1]
                    data["tool"] = tool_name
                    if "arguments" not in data:
                        if isinstance(data.get("parameters"), dict):
                            data["arguments"] = data["parameters"]
                        elif isinstance(data.get("args"), dict):
                            data["arguments"] = data["args"]
                        elif isinstance(data.get("parameters"), str):
                            parsed_params = parse_json_or_dict(data["parameters"])
                            data["arguments"] = parsed_params if isinstance(parsed_params, dict) else {k: v for k, v in data.items() if k != "tool"}
                        elif isinstance(data.get("args"), str):
                            parsed_args = parse_json_or_dict(data["args"])
                            data["arguments"] = parsed_args if isinstance(parsed_args, dict) else {k: v for k, v in data.items() if k != "tool"}
                        else:
                            data["arguments"] = {k: v for k, v in data.items() if k != "tool"}
                    elif isinstance(data["arguments"], str):
                        parsed_args = parse_json_or_dict(data["arguments"])
                        if isinstance(parsed_args, dict):
                            data["arguments"] = parsed_args
                    data["arguments"] = unwrap_tool_args(data.get("arguments", {}))
                    return data
                elif "tool_name" in data:
                    tool_name = str(data["tool_name"])
                    if "." in tool_name:
                        tool_name = tool_name.split(".")[-1]
                    args = data.get("arguments") if "arguments" in data else data.get("args") if "args" in data else data.get("parameters") if "parameters" in data else {k: v for k, v in data.items() if k not in ("tool_name", "tool_call_id")}
                    if isinstance(args, str):
                        parsed_args = parse_json_or_dict(args)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                    args = unwrap_tool_args(args)
                    return {"tool": tool_name, "arguments": args}
                elif "name" in data:
                    tool_name = str(data["name"])
                    if "." in tool_name:
                        tool_name = tool_name.split(".")[-1]
                    args = data.get("arguments") if "arguments" in data else data.get("args") if "args" in data else data.get("parameters") if "parameters" in data else {k: v for k, v in data.items() if k != "name"}
                    if isinstance(args, str):
                        parsed_args = parse_json_or_dict(args)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                    args = unwrap_tool_args(args)
                    return {"tool": tool_name, "arguments": args}
                elif "function" in data:
                    tool_name = str(data["function"])
                    if "." in tool_name:
                        tool_name = tool_name.split(".")[-1]
                    args = data.get("arguments") if "arguments" in data else data.get("args") if "args" in data else data.get("parameters") if "parameters" in data else {k: v for k, v in data.items() if k != "function"}
                    if isinstance(args, str):
                        parsed_args = parse_json_or_dict(args)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                    args = unwrap_tool_args(args)
                    return {"tool": tool_name, "arguments": args}
                elif len(data) == 1:
                    k, v = next(iter(data.items()))
                    if isinstance(v, dict) and str(k) not in ("tool", "name", "function", "arguments", "parameters", "properties", "options", "type", "error", "status", "result"):
                        tool_name = str(k)
                        if "." in tool_name:
                            tool_name = tool_name.split(".")[-1]
                        if tool_name in known_tools or tool_name.startswith("mcp__"):
                            return {"tool": tool_name, "arguments": v}
            return None

        def parse_xml_param_value(val_str: str) -> Any:
            val_str = val_str.strip()
            if not val_str:
                return ""
            if val_str.lower() == "true":
                return True
            if val_str.lower() == "false":
                return False
            if val_str.lower() in ("null", "none"):
                return None
            try:
                if "." in val_str:
                    return float(val_str)
                return int(val_str)
            except ValueError:
                pass
            if (val_str.startswith("{") and val_str.endswith("}")) or (val_str.startswith("[") and val_str.endswith("]")):
                try:
                    parsed = parse_json_or_dict(val_str)
                    if parsed is not None:
                        return parsed
                except Exception:
                    pass
            if (val_str.startswith('"') and val_str.endswith('"')) or (val_str.startswith("'") and val_str.endswith("'")):
                return val_str[1:-1]
            return val_str

        def extract_xml_tool_calls(s: str) -> list[dict[str, Any]]:
            xml_calls = []

            # 1. Container tags with child elements: <tool_use> or <tool_call> with <tool_name> / <name>
            container_pattern = re.compile(
                r'<(?:tool_use|tool_call)[^>]*>(.*?)</(?:tool_use|tool_call)>',
                re.IGNORECASE | re.DOTALL
            )
            for c_match in container_pattern.finditer(s):
                c_body = c_match.group(1)
                name_match = re.search(
                    r'<(?:tool_name|name)[^>]*>(.*?)</(?:tool_name|name)>',
                    c_body,
                    re.IGNORECASE | re.DOTALL
                )
                if name_match:
                    t_name = name_match.group(1).strip()
                    server_match = re.search(
                        r'<server_name[^>]*>(.*?)</server_name>',
                        c_body,
                        re.IGNORECASE | re.DOTALL
                    )
                    if server_match:
                        s_name = server_match.group(1).strip()
                        if s_name.lower() not in ("", "none", "null", "local") and not t_name.startswith("mcp__"):
                            t_name = f"mcp__{s_name}__{t_name}"
                    if "." in t_name:
                        t_name = t_name.split(".")[-1]

                    args = {}
                    args_match = re.search(
                        r'<(?:arguments|parameters|args)[^>]*>(.*?)</(?:arguments|parameters|args)>',
                        c_body,
                        re.IGNORECASE | re.DOTALL
                    )
                    args_body = args_match.group(1).strip() if args_match else ""
                    if args_body:
                        # Try parsing as JSON first
                        parsed_args = parse_json_or_dict(args_body)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                        else:
                            param_pattern = re.compile(
                                r'<(?:parameter|param)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:parameter|param)>',
                                re.IGNORECASE | re.DOTALL
                            )
                            param_matches = list(param_pattern.finditer(args_body))
                            if param_matches:
                                for p_match in param_matches:
                                    p_name = p_match.group(1).strip()
                                    raw_val = p_match.group(2)
                                    args[p_name] = parse_xml_param_value(raw_val)
                            else:
                                sc_param_pattern = re.compile(
                                    r'<(?:parameter|param)\s+name=["\']([^"\']+)["\']\s+value=["\']([^"\']*)["\'][^>]*/?>',
                                    re.IGNORECASE
                                )
                                for sc_match in sc_param_pattern.finditer(args_body):
                                    p_name = sc_match.group(1).strip()
                                    raw_val = sc_match.group(2)
                                    args[p_name] = parse_xml_param_value(raw_val)
                    else:
                        param_pattern = re.compile(
                            r'<(?:parameter|param)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:parameter|param)>',
                            re.IGNORECASE | re.DOTALL
                        )
                        for p_match in param_pattern.finditer(c_body):
                            p_name = p_match.group(1).strip()
                            raw_val = p_match.group(2)
                            args[p_name] = parse_xml_param_value(raw_val)
                    call_obj = {"tool": t_name, "arguments": args}
                    if call_obj not in xml_calls:
                        xml_calls.append(call_obj)
                else:
                    # Fallback: container tag may enclose a JSON object directly (e.g. <tool_use>{"name": "write_file", ...}</tool_use>)
                    parsed_inner = parse_json_or_dict(c_body.strip())
                    if isinstance(parsed_inner, dict):
                        norm_call = normalize_tool_call(parsed_inner)
                        if norm_call and norm_call not in xml_calls:
                            xml_calls.append(norm_call)

            # 2. Tag attribute syntax: <tool name="..." ...> or <tool_call name="..."> or <call name="...">
            tag_pattern = re.compile(
                r'<(?:tool|tool_call|call)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:tool|tool_call|call)>',
                re.IGNORECASE | re.DOTALL
            )
            for t_match in tag_pattern.finditer(s):
                tool_name = t_match.group(1).strip()
                if "." in tool_name:
                    tool_name = tool_name.split(".")[-1]
                t_body = t_match.group(2)
                args = {}
                param_pattern = re.compile(
                    r'<(?:parameter|param)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:parameter|param)>',
                    re.IGNORECASE | re.DOTALL
                )
                param_matches = list(param_pattern.finditer(t_body))
                if param_matches:
                    for p_match in param_matches:
                        p_name = p_match.group(1).strip()
                        raw_val = p_match.group(2)
                        args[p_name] = parse_xml_param_value(raw_val)
                else:
                    sc_param_pattern = re.compile(
                        r'<(?:parameter|param)\s+name=["\']([^"\']+)["\']\s+value=["\']([^"\']*)["\'][^>]*/?>',
                        re.IGNORECASE
                    )
                    for sc_match in sc_param_pattern.finditer(t_body):
                        p_name = sc_match.group(1).strip()
                        raw_val = sc_match.group(2)
                        args[p_name] = parse_xml_param_value(raw_val)
                call_obj = {"tool": tool_name, "arguments": args}
                if call_obj not in xml_calls:
                    xml_calls.append(call_obj)

            # 3. Anthropic invoke style: <invoke name="..."> or <invoke="=" tool_name"> or <invoke="tool_name"> or <invokename="tool_name">
            invoke_pattern = re.compile(
                r'<invoke(?:\s*name=|=|\s*=|\s+)["\'=\s]*([a-zA-Z0-9_\-\.]+)["\'\s]*[^>]*>(.*?)</invoke>',
                re.IGNORECASE | re.DOTALL
            )
            for inv_match in invoke_pattern.finditer(s):
                tool_name = inv_match.group(1).strip()
                if "." in tool_name:
                    tool_name = tool_name.split(".")[-1]
                inv_body = re.sub(r'^\s*["\'>]+\s*', '', inv_match.group(2))
                args = {}
                param_pattern = re.compile(
                    r'<(?:parameter|param)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:parameter|param)>',
                    re.IGNORECASE | re.DOTALL
                )
                param_matches = list(param_pattern.finditer(inv_body))
                if param_matches:
                    for p_match in param_matches:
                        p_name = p_match.group(1).strip()
                        raw_val = p_match.group(2)
                        args[p_name] = parse_xml_param_value(raw_val)
                else:
                    sc_param_pattern = re.compile(
                        r'<(?:parameter|param)\s+name=["\']([^"\']+)["\']\s+value=["\']([^"\']*)["\'][^>]*/?>',
                        re.IGNORECASE
                    )
                    for sc_match in sc_param_pattern.finditer(inv_body):
                        p_name = sc_match.group(1).strip()
                        raw_val = sc_match.group(2)
                        args[p_name] = parse_xml_param_value(raw_val)
                if tool_name.lower() not in reserved_tool_tags and (tool_name in known_tools or tool_name.startswith("mcp__")):
                    call_obj = {"tool": tool_name, "arguments": args}
                    if call_obj not in xml_calls:
                        xml_calls.append(call_obj)

            # 4. Standard XML function= / invoke= style: <function=name> or <invoke=name> or <invoke="name"> or <invokename="name">
            fn_pattern = re.compile(
                r'<(?:function|tool|call|invoke)(?:=|\s*name=|\s*=|\s+)["\'=\s]*([a-zA-Z0-9_\-\.]+)["\'\s]*[^>]*>(.*?)</(?:function|tool|call|invoke)>',
                re.IGNORECASE | re.DOTALL
            )
            for match in fn_pattern.finditer(s):
                tool_name = match.group(1).strip()
                if "." in tool_name:
                    tool_name = tool_name.split(".")[-1]
                fn_body = re.sub(r'^\s*["\'>]+\s*', '', match.group(2))
                args = {}
                param_pattern = re.compile(
                    r'<(?:parameter|param)\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</(?:parameter|param)>',
                    re.IGNORECASE | re.DOTALL
                )
                param_matches = list(param_pattern.finditer(fn_body))
                if param_matches:
                    for p_match in param_matches:
                        p_name = p_match.group(1).strip()
                        raw_val = p_match.group(2)
                        args[p_name] = parse_xml_param_value(raw_val)
                else:
                    param_pattern_eq = re.compile(
                        r'<(?:parameter|param)=["\']?([a-zA-Z0-9_\-\.]+)["\']?[^>]*>(.*?)</(?:parameter|param)>',
                        re.IGNORECASE | re.DOTALL
                    )
                    param_matches_eq = list(param_pattern_eq.finditer(fn_body))
                    if param_matches_eq:
                        for p_match in param_matches_eq:
                            p_name = p_match.group(1).strip()
                            raw_val = p_match.group(2)
                            args[p_name] = parse_xml_param_value(raw_val)
                    else:
                        sc_pattern = re.compile(
                            r'<(?:parameter|param)(?:\s+name=|=)["\']?([a-zA-Z0-9_\-\.]+)["\']?\s+value=["\']([^"\']*)["\'][^>]*/?>',
                            re.IGNORECASE
                        )
                        sc_matches = list(sc_pattern.finditer(fn_body))
                        if sc_matches:
                            for sc_match in sc_matches:
                                p_name = sc_match.group(1).strip()
                                raw_val = sc_match.group(2)
                                args[p_name] = parse_xml_param_value(raw_val)
                        elif fn_body.strip():
                            body_str = fn_body.strip()
                            if (body_str.startswith("{") and body_str.endswith("}")):
                                try:
                                    parsed = parse_json_or_dict(body_str)
                                    if isinstance(parsed, dict):
                                        args = parsed
                                except Exception:
                                    pass
                if tool_name.lower() not in reserved_tool_tags and (tool_name in known_tools or tool_name.startswith("mcp__")):
                    call_obj = {"tool": tool_name, "arguments": args}
                    if call_obj not in xml_calls:
                        xml_calls.append(call_obj)
            return xml_calls

        primary_tool_params = {
            "read_file": "path",
            "list_directory": "path",
            "file_info": "path",
            "delete_file": "path",
            "make_directory": "path",
            "remove_directory": "path",
            "run_command": "command",
            "read_url": "url",
            "ask_user": "prompt",
            "find_files": "path",
            "write_file": "path",
            "session_get": "session_id",
            "session_search": "query",
            "search_skills": "query",
            "call_skill": "skill_name",
            "extract_code": "text",
        }

        def extract_kv_tool_calls(s: str) -> list[dict[str, Any]]:
            def is_known_tool(name: str) -> bool:
                return name in known_tools or name.startswith("mcp__") or name in primary_tool_params

            calls = []
            blocks = []
            fence_pattern = re.compile(
                r'```(?:yaml|yml|text|tool|)?\s*\n(.*?)\n```',
                re.DOTALL | re.IGNORECASE
            )
            for m in fence_pattern.finditer(s):
                blocks.append((m.group(1), m.end()))

            for block_text, block_end in blocks:
                lines = [line.rstrip() for line in block_text.splitlines()]
                tool_name = None
                args = {}
                for line_idx, line in enumerate(lines):
                    if not line.strip():
                        continue
                    
                    # 1. Match tool: <name> header
                    m_tool = re.match(
                        r'^\s*(?:tool|tool_name|function)\s*:\s*["\']?([a-zA-Z0-9_\-\.]+)["\']?\s*$',
                        line,
                        re.IGNORECASE
                    )
                    if m_tool:
                        if tool_name and is_known_tool(tool_name):
                            call_obj = {"tool": tool_name, "arguments": args}
                            if call_obj not in calls:
                                calls.append(call_obj)
                            args = {}
                        tool_name = m_tool.group(1).strip()
                        if "." in tool_name:
                            tool_name = tool_name.split(".")[-1]
                        continue

                    # 2. Match single-line direct tool invocation: <tool_name>: <primary_val> [optional secondary parameters]
                    m_direct = re.match(
                        r'^\s*([a-zA-Z0-9_\-\.]+)\s*:\s*(.+)$',
                        line
                    )
                    if m_direct and not tool_name:
                        cand_tool = m_direct.group(1).strip()
                        if "." in cand_tool:
                            cand_tool = cand_tool.split(".")[-1]
                        if cand_tool.lower() not in reserved_tool_tags and is_known_tool(cand_tool):
                            tool_name = cand_tool
                            raw_val = m_direct.group(2).strip()
                            # Parse secondary parameters (e.g. - pattern: *.pdf or - start_line: 5)
                            parts = re.split(r'\s+(?:--?|,\s*)\s*(?=[a-zA-Z0-9_]+\s*[:=])', raw_val)
                            primary_param = primary_tool_params.get(tool_name, "path")
                            args[primary_param] = parse_xml_param_value(parts[0].strip().strip('"\''))
                            for part in parts[1:]:
                                kv = re.split(r'\s*[:=]\s*', part, maxsplit=1)
                                if len(kv) == 2:
                                    args[kv[0].strip()] = parse_xml_param_value(kv[1].strip().strip('"\''))

                            # For write_file, check if content is provided in next lines or subsequent code block
                            if tool_name == "write_file" and "content" not in args:
                                rest_of_s = s[block_end:] if block_end < len(s) else ""
                                content_match = re.search(r'(?:content|Content)\s*:\s*(?:```[a-zA-Z0-9_]*\s*\n(.*?)\n```|(.*))', rest_of_s, re.DOTALL)
                                if content_match:
                                    args["content"] = content_match.group(1) if content_match.group(1) is not None else content_match.group(2).strip()
                                else:
                                    remaining = "\n".join(lines[line_idx+1:])
                                    rem_match = re.search(r'(?:content|Content)\s*:\s*(.*)', remaining, re.DOTALL)
                                    if rem_match:
                                        args["content"] = rem_match.group(1).strip()
                            continue

                    if tool_name:
                        m_args_header = re.match(
                            r'^\s*(?:arguments|parameters|args)\s*:\s*(.*)$',
                            line,
                            re.IGNORECASE
                        )
                        if m_args_header:
                            rest = m_args_header.group(1).strip()
                            if rest.startswith("{") and rest.endswith("}"):
                                parsed = parse_json_or_dict(rest)
                                if isinstance(parsed, dict):
                                    args = parsed
                            continue
                        m_param = re.match(r'^\s*([a-zA-Z0-9_\-\.]+)\s*:\s*(.*)$', line)
                        if m_param:
                            p_name = m_param.group(1).strip()
                            p_val = m_param.group(2).strip()
                            args[p_name] = parse_xml_param_value(p_val)
                if tool_name and is_known_tool(tool_name):
                    call_obj = {"tool": tool_name, "arguments": args}
                    if call_obj not in calls:
                        calls.append(call_obj)
            return calls

        def extract_kimi_tool_calls(s: str) -> list[dict[str, Any]]:
            """
            Extract tool calls formatted using Moonshot / Kimi K2 native special tokens:
            <|tool_calls_section_begin|><|tool_call_begin|>functions.tool_name:id<|tool_call_argument_begin|>{...}<|tool_call_end|><|tool_calls_section_end|>
            """
            calls = []
            pattern = re.compile(
                r'<\|tool_call_begin\|>(?:functions?\.)?([a-zA-Z0-9_\-\.]+?)(?::\d+)?<\|tool_call_argument_begin\|>(.*?)(?:<\|tool_call_end\|>|(?=<\|tool_call_begin\|>)|<\|tool_calls_section_end\|>|$)',
                re.IGNORECASE | re.DOTALL
            )
            for m in pattern.finditer(s):
                tool_name = m.group(1).strip()
                if "." in tool_name:
                    tool_name = tool_name.split(".")[-1]
                arg_body = m.group(2).strip()
                args = {}
                if arg_body:
                    parsed = parse_json_or_dict(arg_body)
                    if isinstance(parsed, dict):
                        args = parsed
                    else:
                        first_brace = arg_body.find("{")
                        if first_brace != -1:
                            sub = arg_body[first_brace:]
                            bc = 0
                            end_idx = -1
                            in_q = False
                            esc = False
                            for idx, ch in enumerate(sub):
                                if esc:
                                    esc = False
                                    continue
                                if ch == "\\":
                                    esc = True
                                    continue
                                if ch == '"':
                                    in_q = not in_q
                                    continue
                                if not in_q:
                                    if ch == '{':
                                        bc += 1
                                    elif ch == '}':
                                        bc -= 1
                                        if bc == 0:
                                            end_idx = idx + 1
                                            break
                            if end_idx != -1:
                                parsed = parse_json_or_dict(sub[:end_idx])
                                if isinstance(parsed, dict):
                                    args = parsed
                call_obj = {"tool": tool_name, "arguments": args}
                if call_obj not in calls:
                    calls.append(call_obj)
            return calls

        def extract_dsml_tool_calls(s: str) -> list[dict[str, Any]]:
            """
            Extract tool calls formatted using DeepSeek Markup Language (DSML):
            <｜｜DSML｜｜ calls>
            <｜｜DSML｜｜ invoke name="tool_name">
            <｜｜DSML｜｜ parameter name="arguments" string="false">{"key": "val"}</｜｜DSML｜｜ parameter>
            </｜｜DSML｜｜ invoke>
            </｜｜DSML｜｜ calls>
            """
            calls = []
            invoke_pattern = re.compile(
                r'<[｜\|]+DSML[｜\|]+\s*invoke\s+name=["\']([^"\']+)["\'][^>]*>(.*?)(?:</[｜\|]+DSML[｜\|]+\s*invoke>|(?=<[｜\|]+DSML[｜\|]+\s*invoke)|$)',
                re.IGNORECASE | re.DOTALL
            )
            for inv_match in invoke_pattern.finditer(s):
                tool_name = inv_match.group(1).strip()
                if "." in tool_name:
                    tool_name = tool_name.split(".")[-1]
                inv_body = inv_match.group(2).strip()
                args = {}

                param_pattern = re.compile(
                    r'<[｜\|]+DSML[｜\|]+\s*parameter\s+name=["\']([^"\']+)["\'](?:\s+string=["\']([^"\']*)["\'])?(?:\s+value=["\']([^"\']*)["\'])?[^>]*>(.*?)</[｜\|]+DSML[｜\|]+\s*parameter>',
                    re.IGNORECASE | re.DOTALL
                )
                sc_param_pattern = re.compile(
                    r'<[｜\|]+DSML[｜\|]+\s*parameter\s+name=["\']([^"\']+)["\'](?:\s+value=["\']([^"\']*)["\'])?[^>]*/?>',
                    re.IGNORECASE
                )
                param_matches = list(param_pattern.finditer(inv_body))
                if param_matches:
                    for p_match in param_matches:
                        p_name = p_match.group(1).strip()
                        is_string_attr = p_match.group(2)
                        val_attr = p_match.group(3)
                        p_body = p_match.group(4).strip() if p_match.group(4) is not None else ""
                        raw_val = val_attr if val_attr is not None else p_body
                        if p_name in ("arguments", "parameters", "args"):
                            parsed_args = parse_json_or_dict(raw_val)
                            if isinstance(parsed_args, dict):
                                args.update(parsed_args)
                            else:
                                args[p_name] = raw_val
                        else:
                            if is_string_attr and is_string_attr.lower() == "false":
                                parsed_val = parse_json_or_dict(raw_val)
                                args[p_name] = parsed_val if parsed_val is not None else parse_xml_param_value(raw_val)
                            else:
                                args[p_name] = parse_xml_param_value(raw_val)
                else:
                    sc_matches = list(sc_param_pattern.finditer(inv_body))
                    if sc_matches:
                        for sc_match in sc_matches:
                            p_name = sc_match.group(1).strip()
                            val_attr = sc_match.group(2) if sc_match.group(2) is not None else ""
                            args[p_name] = parse_xml_param_value(val_attr)
                    elif inv_body:
                        parsed_args = parse_json_or_dict(inv_body)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                call_obj = {"tool": tool_name, "arguments": args}
                if call_obj not in calls:
                    calls.append(call_obj)
            return calls

        def extract_dots_tool_calls(s: str) -> list[dict[str, Any]]:
            """
            Extract tool calls formatted using Dots / dots_free native syntax:
            <dots_function_call> ... </dots_function_call>
            Handles well-formed invoke blocks as well as malformed variations (e.g. <invoke_name">,
            <invoke_parameters> JSON, premature/orphaned </invoke> or </parameter> tags).
            """
            calls = []
            # Isolate each dots_function_call block cleanly without allowing an unclosed
            # block to absorb subsequent blocks across the stream.
            raw_blocks = []
            tag_splits = re.split(r'<dots_function_call[^>]*>', s, flags=re.IGNORECASE)
            for chunk in tag_splits[1:]:
                # Extract up to closing tag if present, else take remainder of chunk
                block_content = re.split(r'</dots_function_call>', chunk, maxsplit=1, flags=re.IGNORECASE)[0]
                if block_content.strip():
                    raw_blocks.append(block_content.strip())

            for block in raw_blocks:
                tool_name = None
                # Check for <invoke_name">, <invoke_name>, <tool_name>, <invoke="name">, <invoke name="name">, etc.
                tool_match = re.search(r'<(?:invoke_name|tool_name|function_name)["\'\s]*>\s*([a-zA-Z0-9_\-\.]+)', block, re.IGNORECASE)
                if not tool_match:
                    tool_match = re.search(
                        r'<invoke(?:\s*name=|=|\s*=|\s+)["\'=\s]*([a-zA-Z0-9_\-\.]+)["\'\s]*',
                        block,
                        re.IGNORECASE
                    )
                if not tool_match:
                    tool_match = re.search(
                        r'<(?:tool|function)(?:=|\s*name=|\s*=|\s+)["\'=\s]*([a-zA-Z0-9_\-\.]+)["\'\s]*',
                        block,
                        re.IGNORECASE
                    )
                if not tool_match:
                    for t in known_tools:
                        if re.search(rf'<{re.escape(t)}\b[^>]*>', block, re.IGNORECASE):
                            tool_name = t
                            break

                if tool_match and not tool_name:
                    cand = tool_match.group(1).strip()
                    if cand.lower() not in reserved_tool_tags:
                        tool_name = cand

                if tool_name and "." in tool_name:
                    cand_split = tool_name.split(".")[-1]
                    if cand_split.lower() not in reserved_tool_tags:
                        tool_name = cand_split
                    elif tool_name.startswith(("functions.", "tools.", "default_api.", "api.")):
                        tool_name = tool_name.split(".", 1)[1]

                # Truncated-block fallback: the tool name may be the single key of a
                # bare JSON body, e.g. <dots_function_call>{"search_skills": "query"}
                bare_json_args = None
                if not tool_name:
                    parsed_body = None
                    json_start = block.find('{')
                    if json_start != -1:
                        # Scan balanced braces respecting quotes
                        d = 0
                        in_s = False
                        esc = False
                        qc = None
                        balanced_end = None
                        for idx in range(json_start, len(block)):
                            ch = block[idx]
                            if in_s:
                                if esc:
                                    esc = False
                                elif ch == '\\':
                                    esc = True
                                elif ch == qc:
                                    in_s = False
                            else:
                                if ch in ('"', "'"):
                                    in_s = True
                                    qc = ch
                                elif ch == '{':
                                    d += 1
                                elif ch == '}':
                                    d -= 1
                                    if d == 0:
                                        balanced_end = idx + 1
                                        break
                        if balanced_end is not None:
                            parsed_body = parse_json_or_dict(block[json_start:balanced_end])
                        else:
                            # Truncated stream repair: close open strings and unclosed braces
                            def repair_and_parse(raw_snippet: str):
                                cand = raw_snippet.strip()
                                in_q = False
                                esc_q = False
                                cur_qc = None
                                depth_q = 0
                                for c in cand:
                                    if in_q:
                                        if esc_q:
                                            esc_q = False
                                        elif c == '\\':
                                            esc_q = True
                                        elif c == cur_qc:
                                            in_q = False
                                    else:
                                        if c in ('"', "'"):
                                            in_q = True
                                            cur_qc = c
                                        elif c == '{':
                                            depth_q += 1
                                        elif c == '}':
                                            depth_q -= 1
                                if in_q and cur_qc:
                                    cand += cur_qc
                                if depth_q > 0:
                                    cand += ('}' * depth_q)
                                res = parse_json_or_dict(cand)
                                return res if isinstance(res, dict) else None

                            candidate_str = block[json_start:]
                            parsed_body = repair_and_parse(candidate_str)
                            if not parsed_body and "\n" in candidate_str:
                                # Progressively strip trailing stream lines that may contain prose
                                trim_cand = candidate_str
                                while not parsed_body and "\n" in trim_cand:
                                    trim_cand = trim_cand.rsplit("\n", 1)[0].strip()
                                    parsed_body = repair_and_parse(trim_cand)

                    if isinstance(parsed_body, dict) and len(parsed_body) == 1:
                        body_key, body_val = next(iter(parsed_body.items()))
                        if str(body_key) in known_tools or str(body_key).startswith("mcp__"):
                            tool_name = str(body_key)
                            if "." in tool_name and tool_name.split(".")[-1].lower() not in reserved_tool_tags:
                                tool_name = tool_name.split(".")[-1]
                            if isinstance(body_val, dict):
                                bare_json_args = body_val
                            elif body_val is not None and not isinstance(body_val, (dict, list)):
                                param_name = primary_tool_params.get(tool_name)
                                if param_name:
                                    bare_json_args = {param_name: body_val}

                if not tool_name or tool_name.lower() in reserved_tool_tags:
                    continue

                server_match = re.search(
                    r'<server_name[^>]*>(.*?)</server_name>',
                    block,
                    re.IGNORECASE | re.DOTALL
                )
                if server_match:
                    s_name = server_match.group(1).strip()
                    if s_name.lower() not in ("", "none", "null", "local") and not tool_name.startswith("mcp__"):
                        tool_name = f"mcp__{s_name}__{tool_name}"

                args = {}

                # 1. Check for <invoke_parameters> or <parameters> containing JSON
                param_container_match = re.search(
                    r'<(?:invoke_parameters|parameters|arguments)[^>]*>(.*?)</(?:invoke_parameters|parameters|arguments)>',
                    block,
                    re.IGNORECASE | re.DOTALL
                )
                if param_container_match:
                    p_body = param_container_match.group(1).strip()
                    parsed_json = parse_json_or_dict(p_body)
                    if isinstance(parsed_json, dict):
                        args = parsed_json

                # 2. Check for <parameter name="key">val</parameter> (extract all, ignoring premature </invoke> tags)
                if not args:
                    param_pattern = re.compile(
                        r'<(?:parameter|param)\s+name=["\'\s]*([a-zA-Z0-9_\-\.]+)["\'\s]*[^>]*>(.*?)</(?:parameter|param)>',
                        re.IGNORECASE | re.DOTALL
                    )
                    param_matches = list(param_pattern.finditer(block))
                    if param_matches:
                        for pm in param_matches:
                            p_name = pm.group(1).strip()
                            raw_val = pm.group(2)
                            args[p_name] = parse_xml_param_value(raw_val)
                    else:
                        param_pattern_eq = re.compile(
                            r'<(?:parameter|param)=["\']?([a-zA-Z0-9_\-\.]+)["\']?[^>]*>(.*?)</(?:parameter|param)>',
                            re.IGNORECASE | re.DOTALL
                        )
                        param_matches_eq = list(param_pattern_eq.finditer(block))
                        if param_matches_eq:
                            for pm in param_matches_eq:
                                p_name = pm.group(1).strip()
                                raw_val = pm.group(2)
                                args[p_name] = parse_xml_param_value(raw_val)
                        else:
                            # Self-closing parameter tags: <parameter name="key" value="val"/>
                            sc_param_pattern = re.compile(
                                r'<(?:parameter|param)(?:\s+name=|=)["\']?([a-zA-Z0-9_\-\.]+)["\']?\s+value=["\']([^"\']*)["\'][^>]*/?>',
                                re.IGNORECASE
                            )
                            for sc_m in sc_param_pattern.finditer(block):
                                p_name = sc_m.group(1).strip()
                                raw_val = sc_m.group(2)
                                args[p_name] = parse_xml_param_value(raw_val)

                if not args and bare_json_args is not None:
                    args = bare_json_args

                call_obj = {"tool": tool_name, "arguments": args}
                if call_obj not in calls:
                    calls.append(call_obj)

            return calls

        tool_calls = []

        dots_tool_calls = extract_dots_tool_calls(text)
        for docall in dots_tool_calls:
            if docall not in tool_calls:
                tool_calls.append(docall)

        xml_tool_calls = extract_xml_tool_calls(text)
        for xcall in xml_tool_calls:
            if xcall not in tool_calls:
                tool_calls.append(xcall)

        kv_tool_calls = extract_kv_tool_calls(text)
        for kvcall in kv_tool_calls:
            if kvcall not in tool_calls:
                tool_calls.append(kvcall)

        kimi_tool_calls = extract_kimi_tool_calls(text)
        for kcall in kimi_tool_calls:
            if kcall not in tool_calls:
                tool_calls.append(kcall)

        dsml_tool_calls = extract_dsml_tool_calls(text)
        for dcall in dsml_tool_calls:
            if dcall not in tool_calls:
                tool_calls.append(dcall)

        # Remove extracted Kimi and DSML tool call tokens before JSON scanner loop to avoid duplicates
        text_for_json = re.sub(
            r'<\|tool_call_begin\|>(?:functions?\.)?([a-zA-Z0-9_\-\.]+?)(?::\d+)?<\|tool_call_argument_begin\|>(.*?)(?:<\|tool_call_end\|>|(?=<\|tool_call_begin\|>)|<\|tool_calls_section_end\|>|$)',
            ' ',
            text,
            flags=re.IGNORECASE | re.DOTALL
        )
        text_for_json = re.sub(
            r'<[｜\|]+DSML[｜\|]+\s*invoke\s+name=["\']([^"\']+)["\'][^>]*>(.*?)(?:</[｜\|]+DSML[｜\|]+\s*invoke>|(?=<[｜\|]+DSML[｜\|]+\s*invoke)|$)',
            ' ',
            text_for_json,
            flags=re.IGNORECASE | re.DOTALL
        )
        # Remove extracted XML tool call blocks before JSON scanner loop to avoid duplicates
        text_for_json = re.sub(
            r'<(?:tool_call|tool_use|function_call|action|tool|dots_function_call)>.*?</(?:tool_call|tool_use|function_call|action|tool|dots_function_call)>',
            ' ',
            text_for_json,
            flags=re.IGNORECASE | re.DOTALL
        )
        text_for_json = re.sub(
            r'<(?:tool|tool_call|call)\s+name=["\'][^"\']+["\'][^>]*>.*?</(?:tool|tool_call|call)>',
            ' ',
            text_for_json,
            flags=re.IGNORECASE | re.DOTALL
        )
        text_for_json = re.sub(
            r'<invoke(?:\s*name=|=|\s*=|\s+)["\'][^"\']+["\'][^>]*>.*?</invoke>',
            ' ',
            text_for_json,
            flags=re.IGNORECASE | re.DOTALL
        )
        text_for_json = re.sub(
            r'<(?:function|tool|call|invoke)(?:=|\s*name=|\s*=|\s+)["\']?[a-zA-Z0-9_\-\.]+["\']?[^>]*>.*?</(?:function|tool|call|invoke)>',
            ' ',
            text_for_json,
            flags=re.IGNORECASE | re.DOTALL
        )

        # Parse to find all tool calls in the text
        i = 0
        n = len(text_for_json)
        while i < n:
            if text_for_json[i] == '{':
                prefix = text_for_json[:i].rstrip()
                # Match tool header before '{' if present (e.g. <|tool_call>call:run_command, call:run_command, <start_function_call>call:run_command, <|tool_call_begin|>functions.run_command:0<|tool_call_argument_begin|>, <｜｜DSML｜｜ invoke name="run_command">)
                header_match = re.search(
                    r'(?:<\|?tool_call\|?>|<start_function_call>|<tool_call>|<\|tool_call_begin\|>(?:functions?\.)?|<[｜\|]+DSML[｜\|]+\s*invoke\s+name=["\']?|\bcall:)\s*(?:call:)?\s*([a-zA-Z0-9_\-\.]+?)(?::\d+)?(?:<\|tool_call_argument_begin\|>)?["\']?\s*\(?\s*$',
                    prefix,
                    re.IGNORECASE
                )
                explicit_tool_name = header_match.group(1) if header_match else None

                brace_count = 1
                j = i + 1
                in_quote = False
                escaped = False
                quote_char = None
                while j < n and brace_count > 0:
                    char = text_for_json[j]
                    if escaped:
                        escaped = False
                    elif char == '\\':
                        escaped = True
                    elif char in ('"', "'"):
                        if not in_quote:
                            in_quote = True
                            quote_char = char
                        elif char == quote_char:
                            in_quote = False
                    elif not in_quote:
                        if char == '{':
                            brace_count += 1
                        elif char == '}':
                            brace_count -= 1
                    j += 1

                if brace_count == 0:
                    candidate = text_for_json[i:j]
                    if explicit_tool_name:
                        if "." in explicit_tool_name:
                            explicit_tool_name = explicit_tool_name.split(".")[-1]
                        args = parse_json_or_dict(candidate)
                        if args is None:
                            args = {}
                        if explicit_tool_name.lower() in reserved_tool_tags and isinstance(args, dict):
                            norm = normalize_tool_call(args)
                            if norm and norm not in tool_calls:
                                tool_calls.append(norm)
                        else:
                            call_obj = {"tool": explicit_tool_name, "arguments": args}
                            if call_obj not in tool_calls:
                                tool_calls.append(call_obj)
                        i = j - 1
                    else:
                        data = parse_json_or_dict(candidate)
                        if data:
                            res = normalize_tool_call(data)
                            if res and res not in tool_calls:
                                tool_calls.append(res)
                                i = j - 1
                elif brace_count > 0 and j == n:
                    candidate = text_for_json[i:j].rstrip("`\n\r \t")
                    cand_in_quote = False
                    cand_escaped = False
                    cand_brace_count = 0
                    cand_quote_char = None
                    for char in candidate:
                        if cand_escaped:
                            cand_escaped = False
                        elif char == '\\':
                            cand_escaped = True
                        elif char in ('"', "'"):
                            if not cand_in_quote:
                                cand_in_quote = True
                                cand_quote_char = char
                            elif char == cand_quote_char:
                                cand_in_quote = False
                        elif not cand_in_quote:
                            if char == '{':
                                cand_brace_count += 1
                            elif char == '}':
                                cand_brace_count -= 1
                    if cand_in_quote:
                        candidate += '"'
                    if cand_brace_count > 0:
                        candidate += '}' * cand_brace_count
                    if explicit_tool_name:
                        if "." in explicit_tool_name:
                            explicit_tool_name = explicit_tool_name.split(".")[-1]
                        args = parse_json_or_dict(candidate)
                        if args is None:
                            args = {}
                        call_obj = {"tool": explicit_tool_name, "arguments": args}
                        if call_obj not in tool_calls:
                            tool_calls.append(call_obj)
                        i = j - 1
                    else:
                        data = parse_json_or_dict(candidate)
                        if data:
                            res = normalize_tool_call(data)
                            if res and res not in tool_calls:
                                tool_calls.append(res)
                                i = j - 1
            i += 1

        # Discard phantom or reserved tool invocations
        filtered_tool_calls = []
        for tc in tool_calls:
            tname = tc.get("tool", "")
            if not tname or tname.lower() in reserved_tool_tags:
                continue
            filtered_tool_calls.append(tc)

        return filtered_tool_calls

    def format_tool_loop_summary(self, agentic_loop: list[dict[str, Any]]) -> str:
        """
        Format a compact, redacted execution summary of tool calls and statuses
        to inform subsequent conversation turns without high token overhead.
        """
        if not agentic_loop:
            return ""

        summary_lines = ["[Tool Executions]:"]
        for rec in agentic_loop:
            if not isinstance(rec, dict):
                continue
            tool_name = rec.get("tool", "unknown")
            args = rec.get("arguments", {})
            status = rec.get("status", "success")

            # Redact/truncate arguments for compact display
            compact_args_list = []
            if isinstance(args, dict):
                for k, v in args.items():
                    if isinstance(v, str):
                        if len(v) > 60:
                            v_clean = f"<{len(v)} chars>"
                        else:
                            v_clean = repr(v)
                    elif isinstance(v, (dict, list)):
                        v_str = json.dumps(v)
                        if len(v_str) > 60:
                            v_clean = f"<{len(v_str)} bytes {type(v).__name__}>"
                        else:
                            v_clean = v_str
                    else:
                        v_clean = repr(v)
                    compact_args_list.append(f"{k}={v_clean}")
            arg_str = ", ".join(compact_args_list)

            # Compact outcome
            if status == "success":
                outcome = "Success"
            else:
                exit_code = rec.get("exit_code", 1)
                outcome = f"Error (code {exit_code})"

            summary_lines.append(f"- {tool_name}({arg_str}) -> {outcome}")

        return "\n".join(summary_lines)

    async def run_tool_loop(self, max_turns: int = 25, initial_tool_results: str | None = None):
        """
        Execute an autonomous multi-turn tool calling loop with the LLM.
        """
        import time
        from datetime import datetime

        def _default(o):
            if o is Ellipsis:
                return "..."
            if isinstance(o, (set, frozenset)):
                return list(o)
            if hasattr(o, "to_dict") and callable(o.to_dict):
                return o.to_dict()
            if hasattr(o, '__dict__'):
                return o.__dict__
            return str(o)

        def safe_json_dumps(obj, **kwargs):
            try:
                return json.dumps(obj, default=_default, **kwargs)
            except Exception:
                return str(obj)

        # Initialize or reset the AGENTIC_LOOP script variable if not continuing
        if not initial_tool_results:
            self.buffer_manager.set_script_var('AGENTIC_LOOP', [], allow_protected=True)

        if not self.enable_chat_history:
            print("Error: Agentic tool loops are disabled when chat history collection is turned off.")
            return

        if not self.chat_history:
            print("No prompt has been executed yet. Please run a prompt first.")
            return

        initial_prompt, last_completion = self.chat_history[-1]
        
        # Enable tool loop state
        self.in_tool_loop = True
        self._turn_skills_loaded = []  # Track skills loaded in this tool loop
        self._loop_security_refusals = {}  # Cache pre-execution security refusals in this loop
        self._loop_output_refusals = {}    # Cache output security refusals in this loop
        self._loop_refusals = []           # Track security refusals in this loop for limit enforcement
        from .loop_guard import LoopGuard
        self._loop_guard = LoopGuard(
            repeats=self.loop_guard_repeats,
            window=self.loop_guard_window,
            enabled=self.loop_guard_enabled,
        )

        # Preserve user-set rate limits across loop initializations
        if self._cached_rate_limit_delay is not None:
            self.rate_limit_delay = self._cached_rate_limit_delay

        # Always reload and refresh the tool context when starting the loop
        context = self.generate_tool_context()
        if self._cached_rate_limit_delay is not None:
            self.rate_limit_delay = self._cached_rate_limit_delay

        if context:
            self.tool_mode = True
            self.buffer_manager.set_script_var('TOOL_CONTEXT', context)
        
        # Build the temporary history buffer starting with past turns to preserve context
        temp_history = []
        for p, r in self.chat_history[:-1]:
            temp_history.append({"role": "user", "content": p})
            temp_history.append({"role": "assistant", "content": r})
            
        temp_history.append({"role": "user", "content": initial_prompt})
        
        current_response = last_completion
        turn_count = 0
        final_natural_language_response = ""
        previous_loop_size = 0
        # Per-API-call prompt-cache telemetry accumulated across the loop
        # (the pre-loop calls, every in-loop completion, and the final
        # summary completion). Attached to the session turn as cache_stats.
        loop_cache_stats: dict[str, Any] = {
            "api_calls": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "cache_write_tokens": 0,
        }

        if initial_tool_results:
            print(f"Continuing agentic tool loop with tool results (max turns: {max_turns})...")
            temp_history.append({"role": "assistant", "content": current_response})
            temp_history.append({"role": "user", "content": f"Tool execution results:\n{initial_tool_results}"})
            await self._apply_rate_limit_delay()
            current_response = await self.chat_completion(temp_history, stream=self.streaming_enabled)
            self._accumulate_loop_cache(loop_cache_stats)
        elif not self.extract_tool_call(current_response):
            print("Last completion was not a tool call. Requesting initial tool call from LLM...")
            await self._apply_rate_limit_delay()
            current_response = await self.chat_completion(temp_history, stream=self.streaming_enabled)
            self._accumulate_loop_cache(loop_cache_stats)
        
        print(f"Starting agentic tool loop (max turns: {max_turns})...")
        
        while turn_count < max_turns:
            # Check for interrupt flag from signal handler
            if self.interrupt_requested:
                print("\nControl-C received. Breaking agentic tool loop...")
                self.control_c_count = 0  # Reset counter after handling
                self.interrupt_requested = False
                break
            
            tool_calls = self.extract_tool_calls(current_response)
            if not tool_calls:
                # Terminal state reached: model produced a natural-language response instead of a JSON tool call
                final_natural_language_response = current_response
                print("Terminal state reached (natural language response). Exiting loop.")
                break
                
            # Document the tool call assistant response in temp history
            temp_history.append({"role": "assistant", "content": current_response})
            
            excess_calls = []
            if len(tool_calls) > self.max_tool_calls_per_turn:
                print(f"Warning: {len(tool_calls)} tool calls requested. Capping at {self.max_tool_calls_per_turn} parallel tool calls per turn.")
                excess_calls = tool_calls[self.max_tool_calls_per_turn:]
                tool_calls = tool_calls[:self.max_tool_calls_per_turn]

            results = []
            refusal_limit_hit = False
            loop_guard_stop = False
            guard = self._loop_guard
            if guard is not None:
                guard.start_turn()
            for tc in tool_calls:
                tool_name = tc.get("tool")
                tool_args = tc.get("arguments", {})
                if tool_name == "ask_user":
                    print(f"\n[Turn {turn_count+1}/{max_turns}] Prompting user for input...")
                else:
                    print(f"[Turn {turn_count+1}/{max_turns}] LLM requested tool: {tool_name}")
                    print(f"   Arguments: {safe_json_dumps(tool_args, ensure_ascii=False)}")
                
                # Loop guard: withhold repeats of a call that keeps returning the same result
                from .loop_guard import RUN, STOP
                guard_decision = guard.check(tool_name, tool_args) if guard is not None else None
                if guard_decision is not None and guard_decision.action == STOP:
                    print(f"\n[Loop Guard] {guard_decision.message}")
                    final_natural_language_response = (
                        f"{guard_decision.message}\n\nLast repeated call: {tool_name} "
                        f"{safe_json_dumps(tool_args, ensure_ascii=False)}"
                    )
                    if self.logging_manager.logging_active:
                        self.logging_manager.log_message(f"[Turn {turn_count+1}] {guard_decision.message}")
                    if not self._can_prompt():
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', guard_decision.message)
                    loop_guard_stop = True
                    break
                guard_withheld = guard_decision is not None and guard_decision.action != RUN

                # Execute the tool and capture result
                self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', '')
                self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '0')
                self.buffer_manager.set_script_var('SECURITY_DECISION', None, allow_protected=True)
                _tool_t0 = time.perf_counter()
                _tool_ts = datetime.now().isoformat()
                try:
                    if guard_withheld:
                        # Not executed and not evaluated: the model only gets the guard's message
                        print(f"   [Loop Guard] {tool_name} not executed ({guard_decision.action}).")
                        result_str = guard_decision.message
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                        self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', guard_decision.message)
                        self.last_security_duration_ms = 0.0
                    else:
                        # dispatch_tool writes result to TOOL_DISPATCH_RESULT and returns the stdout string
                        result_str = await self.dispatch_tool(safe_json_dumps(tc, ensure_ascii=False))
                except Exception as e:
                    result_str = safe_json_dumps({"status": "error", "message": f"Dispatch execution error: {e!s}"}, ensure_ascii=False)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_RESULT', result_str)
                    self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                _tool_duration_ms = round((time.perf_counter() - _tool_t0) * 1000, 1)
                _sec_ms = getattr(self, "last_security_duration_ms", 0.0)
                if tool_name != "ask_user":
                    if _sec_ms > 0:
                        _sec_str = f"{_sec_ms:.1f} ms" if _sec_ms >= 0.1 else "<0.1 ms"
                        print(f"   Tool time: {_tool_duration_ms:.1f} ms (security: {_sec_str})")
                    else:
                        print(f"   Tool time: {_tool_duration_ms:.1f} ms")

                if self._is_permanent_capability_error(result_str) and "[PERMANENT CAPABILITY ERROR]" not in result_str:
                    result_str = self._format_capability_error(tool_name, result_str)
                    
                if tool_name != "ask_user":
                    print(f"Tool Result: {result_str}")
                results.append(f"Tool: {tool_name}\nArguments: {safe_json_dumps(tool_args, ensure_ascii=False)}\nResult: {result_str}")

                # Monitor tool output size and issue warnings in the loop
                result_bytes = len(result_str.encode('utf-8'))
                if result_bytes > 30 * 1024:
                    result_kb = result_bytes / 1024
                    est_toks = max(1, int(result_bytes / 4))
                    if result_bytes > 50 * 1024:
                        print(f"   [WARNING] Large tool output ({result_kb:.1f} KB, ~{est_toks} tokens). Hard truncation safeguard active.")
                        from .tools.file_utils import enforce_string_payload_limits
                        result_str = enforce_string_payload_limits(result_str, tool_name)
                    else:
                        print(f"   [NOTE] Large tool output ({result_kb:.1f} KB, ~{est_toks} tokens). Monitor context budget.")

                # Extract exit code and determine status
                try:
                    exit_code_val = int(self.buffer_manager.get_script_var('TOOL_DISPATCH_EXIT_CODE') or 0)
                except ValueError:
                    exit_code_val = 1

                tool_record = {
                    "turn": turn_count + 1,
                    "tool": tool_name,
                    "arguments": tool_args,
                    "result": result_str,
                    "exit_code": exit_code_val,
                    "status": "success" if exit_code_val == 0 else "error",
                    "timestamp": _tool_ts,
                    "duration_ms": _tool_duration_ms,
                    # Cache telemetry of the completion that requested this
                    # tool call (0s in streaming mode, where usage is not
                    # parsed).
                    "cache": self._loop_cache_call_metrics(),
                }
                if guard_withheld:
                    tool_record["loop_guard"] = guard_decision.action
                _sec_record = self.buffer_manager.get_script_var('SECURITY_DECISION')
                if isinstance(_sec_record, dict) and _sec_record:
                    tool_record["security"] = _sec_record

                current_loop = self.buffer_manager.get_script_var('AGENTIC_LOOP') or []
                if not isinstance(current_loop, list):
                    current_loop = []
                current_loop.append(tool_record)
                self.buffer_manager.set_script_var('AGENTIC_LOOP', current_loop, allow_protected=True)

                # Log intermediate tool call if logging is active
                if self.logging_manager.logging_active:
                    self.logging_manager.log_message(
                        f"[Turn {turn_count+1}] Tool Loop Execution:\n"
                        f"  Tool: {tool_name}\n"
                        f"  Arguments: {safe_json_dumps(tool_args)}\n"
                        f"  Result: {result_str}"
                    )

                # Check security refusal limit per tool loop. dispatch_tool sets the
                # flag only when it refused; tool output text is never inspected.
                refusal = getattr(self, "_last_dispatch_refusal", None)
                self._last_dispatch_refusal = None
                if guard is not None and not guard_withheld and not refusal:
                    guard.record(tool_name, tool_args, result_str)
                if refusal:
                    self._loop_refusals.append({
                        "turn": turn_count + 1,
                        "tool": tool_name,
                        "arguments": tool_args,
                        "reason": refusal.get("reason", ""),
                        "request_id": refusal.get("request_id", ""),
                    })
                    sec_mgr = getattr(self, "security_manager", None)
                    max_refusals = getattr(sec_mgr, "max_refusals_per_loop", 3) if sec_mgr is not None else 3
                    if max_refusals > 0 and len(self._loop_refusals) >= max_refusals:
                        if sec_mgr is not None:
                            all_rids = [r.get("request_id", "") for r in self._loop_refusals if r.get("request_id")]
                            sec_mgr.record_refusal_limit(
                                limit=max_refusals,
                                request_ids=all_rids,
                                refused_calls=self._loop_refusals,
                                session_id=getattr(self, "active_session_id", None) or getattr(self, "session_id", ""),
                            )
                        summary_text = self._format_refusal_limit_summary(self._loop_refusals)
                        limit_header = "[Security Limit]"
                        if hasattr(self, "i18n") and hasattr(self.i18n, "get_ui_string"):
                            limit_header = self.i18n.get_ui_string("security_blocked_header", limit_header)
                            limit_msg = self.i18n.get_ui_string(
                                "security_refusal_limit_reached",
                                f"Reached security refusal limit ({max_refusals}) in tool loop. Terminating loop.",
                                limit=max_refusals,
                            )
                        else:
                            limit_msg = f"Reached security refusal limit ({max_refusals}) in tool loop. Terminating loop."

                        print(f"\n{limit_header} {limit_msg}")
                        print(f"\n{summary_text}\n")
                        final_natural_language_response = f"{limit_msg}\n\n{summary_text}"

                        is_interactive = self._can_prompt()
                        if not is_interactive:
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_EXIT_CODE', '1')
                            self.buffer_manager.set_script_var('TOOL_DISPATCH_ERROR', limit_msg)

                        refusal_limit_hit = True
                        break

            if refusal_limit_hit or loop_guard_stop:
                break
            
            for tc in excess_calls:
                tool_name = tc.get("tool")
                tool_args = tc.get("arguments", {})
                err_msg = f"Error: Only max {self.max_tool_calls_per_turn} tool calls are allowed per turn. This tool call was not executed."
                print(f"[Turn {turn_count+1}/{max_turns}] Skipping tool: {tool_name} (exceeded parallel limit)")
                results.append(f"Tool: {tool_name}\nArguments: {safe_json_dumps(tool_args)}\nResult: {err_msg}")
                
                # Extract exit code and determine status
                tool_record = {
                    "turn": turn_count + 1,
                    "tool": tool_name,
                    "arguments": tool_args,
                    "result": err_msg,
                    "exit_code": 1,
                    "status": "error",
                    "timestamp": datetime.now().isoformat(),
                    "duration_ms": 0,
                    "cache": self._loop_cache_call_metrics(),
                }
                current_loop = self.buffer_manager.get_script_var('AGENTIC_LOOP') or []
                if not isinstance(current_loop, list):
                    current_loop = []
                current_loop.append(tool_record)
                self.buffer_manager.set_script_var('AGENTIC_LOOP', current_loop, allow_protected=True)

                # Log intermediate tool call if logging is active
                if self.logging_manager.logging_active:
                    self.logging_manager.log_message(
                        f"[Turn {turn_count+1}] Tool Loop Execution (SKIPPED - EXCEEDED LIMIT):\n"
                        f"  Tool: {tool_name}\n"
                        f"  Arguments: {safe_json_dumps(tool_args)}\n"
                        f"  Result: {err_msg}"
                    )

            # Append the tool result back to the temp history as a user message
            combined_results = "\n\n".join(results)
            temp_history.append({"role": "user", "content": f"Tool execution results:\n{combined_results}"})
            
            turn_count += 1
            await self._apply_rate_limit_delay()

            if turn_count >= max_turns:
                print(f"Reached maximum tool loop turns ({max_turns}).")
                print("[Final Turn] Requesting final summary completion...")
                temp_history.append({
                    "role": "user",
                    "content": (
                        "You have reached the maximum allowed turns in this loop. "
                        "Please summarize your findings and present the final answer to the user. "
                        "Do not output any more tool calls."
                    )
                })
                final_natural_language_response = await self.chat_completion(temp_history, stream=self.streaming_enabled)
                self._accumulate_loop_cache(loop_cache_stats)
                break
            # Request next completion from LLM using the temporary history context
            current_loop = self.buffer_manager.get_script_var('AGENTIC_LOOP') or []
            current_size_bytes = len(safe_json_dumps(current_loop).encode('utf-8'))
            current_size_kb = current_size_bytes / 1024
            if previous_loop_size > 0:
                growth_pct = ((current_size_bytes - previous_loop_size) / previous_loop_size) * 100
                growth_str = f", growth: {growth_pct:+.1f}%"
            else:
                growth_str = ""
            print(f"[Turn {turn_count+1}/{max_turns}] Requesting next completion... (AGENTIC_LOOP size: {current_size_kb:.2f} KB{growth_str})")
            previous_loop_size = current_size_bytes
            current_response = await self.chat_completion(temp_history, stream=self.streaming_enabled)
            self._accumulate_loop_cache(loop_cache_stats)
            
        # Clean up loop state
        self.in_tool_loop = False
        self._turn_skills_loaded = []
        self._loop_security_refusals = None
        self._loop_output_refusals = None
        self._loop_refusals = []
        self._loop_guard = None

        # If final_natural_language_response is not set, fallback
        if not final_natural_language_response:
            final_natural_language_response = current_response
            
        # Update LAST_COMPLETION to the final output
        self.buffer_manager.set_script_var('LAST_COMPLETION', final_natural_language_response)
        
        # Commit tool loop results to chat_history according to tool_append_mode
        mode = getattr(self, "tool_append_mode", "summary").lower()
        if mode == "full":
            # Append all intermediate tool interactions from temp_history into main chat_history.
            # Prior turns in temp_history occupy 2 * (len(self.chat_history) - 1) items.
            # The current loop begins with {"role": "user", "content": initial_prompt}.
            prefix_len = 2 * max(0, len(self.chat_history) - 1)
            loop_messages = list(temp_history[prefix_len:])
            
            # Ensure the final terminal assistant response is captured
            if not loop_messages or loop_messages[-1].get("role") != "assistant" or loop_messages[-1].get("content") != final_natural_language_response:
                loop_messages.append({"role": "assistant", "content": final_natural_language_response})

            new_turns = []
            curr_user = initial_prompt
            for m in loop_messages:
                r = m.get("role")
                c = m.get("content", "")
                if r == "user":
                    curr_user = c
                elif r == "assistant":
                    new_turns.append((curr_user, c))
                    curr_user = "[Next Tool Step]"

            if new_turns:
                self.chat_history.pop()
                self.chat_history.extend(new_turns)
            else:
                self.chat_history[-1] = (initial_prompt, final_natural_language_response)
        elif mode == "summary":
            # Default: prepend a concise, redacted tool execution summary to the final response
            agentic_trace = self.buffer_manager.script_vars.get('AGENTIC_LOOP', [])
            summary_header = self.format_tool_loop_summary(agentic_trace)
            if summary_header:
                combined_response = f"{summary_header}\n\n{final_natural_language_response}"
            else:
                combined_response = final_natural_language_response
            self.chat_history[-1] = (initial_prompt, combined_response)
        else:
            # "off": Option B - only the final natural language outcome
            self.chat_history[-1] = (initial_prompt, final_natural_language_response)
        
        # Update active session turn record with agentic loop outcome
        if self.session_mode != "off" and self.session_turns:
            agentic_trace = self.buffer_manager.script_vars.get('AGENTIC_LOOP', [])
            self.attach_agentic_loop_to_current_turn(
                agentic_trace,
                final_response=final_natural_language_response,
                cache_stats=loop_cache_stats,
            )
        
        # Log final response from inside the tool loop if logging is active
        if self.logging_manager.logging_active:
            self.logging_manager.log_message(f"Assistant (Agentic Loop Final): {final_natural_language_response}\n")
            
        print("\nAgentic Tool Loop finished.")
        print(f"Final Response:\n{final_natural_language_response}")
        
        # Automatically show trace if agentic loop tracing is enabled
        if self.trace_agentic_loop:
            self.show_agentic_loop_trace()

    async def execute_tool_loop(self, max_turns: int = 25, initial_tool_results: str | None = None) -> None:
        """
        Executes the autonomous agentic tool loop (Option B - History Management).
        Alias for run_tool_loop for backward compatibility and auto-loop dispatch.
        """
        await self.run_tool_loop(max_turns=max_turns, initial_tool_results=initial_tool_results)

    def show_agentic_loop_trace(self, verbose: bool = False) -> None:
        """
        Print a summary of the most recent agentic tool loop run.

        Reads the AGENTIC_LOOP script variable (a list of per-call records
        recorded by execute_tool_loop) and prints:
          - total number of tool calls
          - count of successes vs failures
          - a numbered list of calls with status (SUCCESS/FAILED), duration, timestamp, and optional args
        """
        loop_data = self.buffer_manager.get_script_var('AGENTIC_LOOP')
        if not isinstance(loop_data, list) or not loop_data:
            print("No agentic loop has been run yet.")
            return

        total = len(loop_data)
        successes = sum(1 for r in loop_data if isinstance(r, dict) and r.get("status") == "success")
        failures = total - successes

        print("\n=== AGENTIC LOOP TRACE ===")
        print(f"Total tool calls: {total}  ({successes} success, {failures} failed)")
        print("-" * 80)

        for i, rec in enumerate(loop_data, 1):
            if not isinstance(rec, dict):
                print(f"[{i}] (invalid record: {type(rec).__name__}) - SKIPPED")
                continue
            tool_name = rec.get("tool", "unknown")
            step = rec.get("turn", i)
            status = rec.get("status", "error")
            status_label = "SUCCESS" if status == "success" else "FAILED"
            duration_ms = rec.get("duration_ms")
            duration_str = ""
            if duration_ms is not None:
                try:
                    duration_str = f" ({float(duration_ms):.0f}ms)"
                except (ValueError, TypeError):
                    duration_str = f" ({duration_ms}ms)"
            print(f"[{i}] Step {step} · {tool_name} - {status_label}{duration_str}")

            cache = rec.get("cache")
            if isinstance(cache, dict) and cache.get("prompt_tokens"):
                cached = cache.get("cached_tokens", 0)
                written = cache.get("cache_write_tokens", 0)
                hit_pct = cache.get("hit_pct")
                hit_str = f", {hit_pct:.0f}% hit" if isinstance(hit_pct, (int, float)) else ""
                print(
                    f"      cache: {cache['prompt_tokens']} in "
                    f"({cached} read{hit_str}, {written} write)"
                )

            ts = rec.get("timestamp")
            if ts:
                print(f"      time: {ts}")

            if verbose:
                args = rec.get("arguments", {})
                if args:
                    import json
                    args_str = json.dumps(args, ensure_ascii=False)
                    if len(args_str) > 200:
                        args_str = args_str[:197] + "..."
                    print(f"      args: {args_str}")

            if status != "success":
                result = rec.get("result", "")
                if isinstance(result, str):
                    snippet = result.replace("\n", " ").strip()
                    if len(snippet) > 120:
                        snippet = snippet[:117] + "..."
                else:
                    snippet = str(result)
                if snippet:
                    print(f"      reason: {snippet}")

        print("=" * 80)

    def _load_tools_config(self) -> dict:
        """Loads and returns the TOML tool definitions configuration."""
        import os
        user_config_path = os.path.expanduser('~/.config/chatybot/tools_config.toml')
        package_config = os.path.join(os.path.dirname(__file__), 'tools_config.toml')
        from .config_sync import sync_toml_file
        sync_toml_file(package_config, user_config_path, "tools_config.toml")
        config_path = user_config_path if os.path.exists(user_config_path) else package_config
        
        try:
            import tomllib
            with open(config_path, 'rb') as f:
                return tomllib.load(f)
        except (ImportError, FileNotFoundError, Exception):
            try:
                import tomli as tomllib
                with open(config_path, 'rb') as f:
                    return tomllib.load(f)
            except (ImportError, FileNotFoundError, Exception):
                return {}

    def generate_tool_context(self) -> str:
        """
        Generate tool definitions for LLM context injection.
        Reads tools_config.toml and formats tool schemas in a way the LLM can understand.
        
        Returns:
            Formatted string with tool definitions for LLM prompt
        """
        config = self._load_tools_config()
        if not config:
            print("Could not load tools_config.toml")
            return ""
        
        # Load custom agentic instructions and tool timeout if present
        config_section = config.get('config', {})
        if 'agentic_instructions' in config_section:
            self.agentic_instructions = config_section.get('agentic_instructions', '').strip()
        if 'tool_timeout' in config_section:
            try:
                self.tool_timeout = int(config_section.get('tool_timeout'))
            except (ValueError, TypeError):
                pass
        if 'rate_limit_delay' in config_section:
            try:
                toml_delay = float(config_section.get('rate_limit_delay'))
                if self._cached_rate_limit_delay is not None:
                    self.rate_limit_delay = self._cached_rate_limit_delay
                else:
                    self.rate_limit_delay = toml_delay
                    self._cached_rate_limit_delay = toml_delay
            except (ValueError, TypeError):
                pass
        if 'max_turns' in config_section:
            try:
                self.max_turns = int(config_section.get('max_turns'))
            except (ValueError, TypeError):
                pass
        if 'max_tool_calls_per_turn' in config_section:
            try:
                self.max_tool_calls_per_turn = int(config_section.get('max_tool_calls_per_turn'))
            except (ValueError, TypeError):
                pass
        self._apply_loop_guard_config(config_section)
        if 'strip_thinking_from_filebanks' in config_section:
            val = config_section.get('strip_thinking_from_filebanks')
            if isinstance(val, bool):
                self.strip_thinking_from_filebanks = val
            elif str(val).lower() in ('true', '1', 'yes', 'on'):
                self.strip_thinking_from_filebanks = True
            elif str(val).lower() in ('false', '0', 'no', 'off'):
                self.strip_thinking_from_filebanks = False

        if 'session_mode' in config_section:
            val = str(config_section.get('session_mode')).lower()
            if val in ("off", "on", "auto"):
                self.session_mode = val
            else:
                print(f"Warning: Invalid session_mode '{val}'. Using default 'auto'.")
                self.session_mode = "auto"
        if 'session_dir' in config_section:
            self.session_dir = os.path.expanduser(str(config_section.get('session_dir')))
        if 'session_storage_engine' in config_section:
            engine_val = str(config_section.get('session_storage_engine')).lower()
            from .session_factory import _SESSION_ENGINES
            if engine_val in _SESSION_ENGINES:
                self.session_storage_engine = engine_val
            else:
                print(f"Warning: Unknown session_storage_engine '{engine_val}'. Defaulting to 'jsonl'.")
                self.session_storage_engine = "jsonl"
        if 'session_strip_thinking' in config_section:
            val = str(config_section.get('session_strip_thinking')).lower()
            if val in ("separate", "true", "false"):
                self.session_strip_thinking = val
            else:
                print(f"Warning: Invalid session_strip_thinking '{val}'. Using default 'separate'.")
                self.session_strip_thinking = "separate"

        if 'tool_scratch' in config_section and not getattr(self, '_tool_scratch_user_set', False):
            val = config_section.get('tool_scratch')
            if isinstance(val, bool):
                self.tool_scratch = val
            elif str(val).lower() in ('true', '1', 'yes', 'on'):
                self.tool_scratch = True
            elif str(val).lower() in ('false', '0', 'no', 'off'):
                self.tool_scratch = False

        if 'backup_file_on_write' in config_section:
            val = config_section.get('backup_file_on_write')
            if isinstance(val, bool):
                self.backup_file_on_write = val
            elif str(val).lower() in ('true', '1', 'yes', 'on'):
                self.backup_file_on_write = True
            elif str(val).lower() in ('false', '0', 'no', 'off'):
                self.backup_file_on_write = False

        if 'tool_append_mode' in config_section and not getattr(self, '_tool_append_mode_user_set', False):
            val = str(config_section.get('tool_append_mode')).lower()
            if val in ("off", "full", "summary"):
                self.tool_append_mode = val
            else:
                print(f"Warning: Invalid tool_append_mode '{val}'. Using default 'summary'.")
                self.tool_append_mode = "summary"

        tools = config.get('tools', {})
        
        # Build tool context string
        lines = []
        lines.append("\n=== AVAILABLE TOOLS ===")
        lines.append("You have access to the following tools. Use them by outputting JSON in this format:")
        lines.append('{"tool": "tool_name", "arguments": {...}}')
        lines.append("")
        
        for tool_name, tool_meta in tools.items():
            config_enabled = tool_meta.get('enabled', False)
            is_enabled = self.tool_overrides.get(tool_name, config_enabled)
            if not is_enabled:
                continue
            
            desc = tool_meta.get('description', 'No description')
            params = tool_meta.get('parameters', {})
            
            lines.append(f"\n**{tool_name}**")
            lines.append(f"Description: {desc}")
            
            if params:
                lines.append("Parameters:")
                for param_name, param_rules in params.items():
                    param_type = param_rules.get('type', 'string')
                    param_desc = param_rules.get('description', '')
                    optional = param_rules.get('optional', False)
                    required = " (optional)" if optional else " (required)"
                    lines.append(f"   {param_name}: {param_type}{required} {param_desc}")
        
        # Append MCP tools to prompt context
        if self.mcp_manager and self.mcp_manager.cached_schemas:
            for server_name, tools_list in self.mcp_manager.cached_schemas.items():
                for tool in tools_list:
                    # Formatted name
                    mcp_tool_name = f"mcp__{server_name}__{tool.name}"
                    is_enabled = self.tool_overrides.get(mcp_tool_name, True)
                    if not is_enabled:
                        continue
                    
                    desc = getattr(tool, "description", "No description") or "No description"
                    lines.append(f"\n**{mcp_tool_name}**")
                    lines.append(f"Description: {desc}")
                    
                    # Extract input schema properties
                    input_schema = getattr(tool, "inputSchema", {})
                    if hasattr(input_schema, "get"):
                        properties = input_schema.get("properties", {})
                        required_list = input_schema.get("required", [])
                    else:
                        properties = {}
                        required_list = []
                    
                    if properties:
                        lines.append("Parameters:")
                        for param_name, param_meta in properties.items():
                            if hasattr(param_meta, "get"):
                                param_type = param_meta.get("type")
                                if not param_type and "anyOf" in param_meta:
                                    types = [t.get("type") for t in param_meta["anyOf"] if t.get("type") != "null" and t.get("type")]
                                    param_type = "|".join(types) if types else "string"
                                elif not param_type:
                                    param_type = "string"
                                param_desc = param_meta.get("description", "")
                            else:
                                param_type = "string"
                                param_desc = ""
                                
                            is_optional = param_name not in required_list
                            required_str = " (optional)" if is_optional else " (required)"
                            lines.append(f"   {param_name}: {param_type}{required_str} {param_desc}")
        
        if self.tool_scratch:
            scratch_dir = self.get_scratch_dir(create=True)
            if scratch_dir:
                lines.append("\n=== SCRATCHPAD AREA ===")
                lines.append("Scratchpad mode is ACTIVE. You have a dedicated temporary scratch directory at:")
                lines.append(f"{scratch_dir}")
                lines.append("")
                lines.append("When creating, testing, or executing disposable scripts (Python or Bash) or temporary data:")
                lines.append(f'- Save temporary scripts in this folder (e.g., using write_file with path="{scratch_dir}/<filename>").')
                lines.append(f'- Execute them using run_command (e.g., python3 "{scratch_dir}/<filename>" or bash "{scratch_dir}/<filename>").')
                lines.append("- Output/print all results to STDOUT.")
                lines.append("- Confine disposable code and temporary artifacts to this directory to avoid altering project files.")
                lines.append("- If a scratch script fails with an error, overwrite the corrected script directly using write_file rather than doing multi-step search and replace.")
                lines.append("=======================")

        lines.append("\n=== END TOOLS ===\n")
        if hasattr(self, "context_limiter") and self.context_limiter.context_limit:
            lim = self.context_limiter.context_limit
            lines.append(f"[CONTEXT LIMIT: You are operating under a hard input context limit of {lim:,} tokens. Keep tool calls, file reads, and responses concise to conserve context quota.]\n")
        
        context = '\n'.join(lines)
        self.tool_context = context
        return context

    # ── Skills injection and tool configuration ──────────────────────

    _tool_state_snapshot: dict | None = None

    def _inject_skills(self, system_message: str, user_prompt: str) -> str:
        """Inject matching skills and configure tools before sending the prompt.

        Called from both chat_completion and _apple_fm_completion after
        their own system message assembly, before the message is sent
        to the model.
        """
        from .skillsdb import get_matching_skills, get_skill_by_name

        trace = getattr(self, "trace_skills", False)
        if trace:
            import chatybot.skillsdb as _sd
            _sd._trace_skills = True

        # Check for manually applied skill via /skill apply
        pending = None
        if hasattr(self.buffer_manager, "script_vars") and isinstance(self.buffer_manager.script_vars, dict):
            pending = self.buffer_manager.script_vars.get("_PENDING_SKILL")
        if pending:
            self.buffer_manager.set_script_var("_PENDING_SKILL", None, allow_protected=True)
            matched = [pending]
            self.active_skill = pending.get("name")
            if trace:
                print(f"[trace:skills] Manual apply: '{pending.get('name', '?')}' (locked as active_skill)")
        elif not getattr(self, "skills_enabled", True):
            # Auto-trigger disabled via /skill off; manual apply still works
            if trace:
                print("[trace:skills] Auto-trigger OFF (skills_enabled=False), skipping scan")
            return system_message
        elif getattr(self, "active_skill", None):
            # Sticky session lock: re-use the locked skill instead of re-scanning
            locked = get_skill_by_name(self.active_skill)
            if locked and locked.get("metadata", {}).get("enabled", True):
                matched = [locked]
                if trace:
                    print(f"[trace:skills] Sticky lock: re-using active_skill '{self.active_skill}'")
            else:
                # Skill was deleted or disabled since lock was set
                if trace:
                    print(f"[trace:skills] Sticky lock: '{self.active_skill}' no longer available, clearing lock")
                self.active_skill = None
                matched = get_matching_skills(user_prompt)
                if trace:
                    if matched:
                        names = [s.get("name", "?") for s in matched]
                        print(f"[trace:skills] Matched {len(matched)} skill(s): {', '.join(names)}")
                    else:
                        print("[trace:skills] No skills matched")
        else:
            matched = get_matching_skills(user_prompt)
            if trace:
                if matched:
                    names = [s.get("name", "?") for s in matched]
                    print(f"[trace:skills] Matched {len(matched)} skill(s): {', '.join(names)}")
                else:
                    print("[trace:skills] No skills matched")

        if not matched:
            if trace:
                print("[trace:skills] No injection (no matches)")
            return system_message

        # Lock the first matched skill as active for subsequent turns
        skill = matched[0]
        skill_name = skill.get("name", "unknown")
        if self.active_skill != skill_name:
            self.active_skill = skill_name
            if trace:
                print(f"[trace:skills] Locked '{skill_name}' as active_skill")
        tool_config = skill.get("metadata", {}).get("tool_config")
        if tool_config:
            if trace:
                print(f"[trace:skills] Applying tool_config from '{skill.get('name', '?')}'")
            self._apply_skill_tool_config(tool_config, skill.get("name", "unknown"))
        elif trace:
            print(f"[trace:skills] No tool_config on '{skill.get('name', '?')}' (guidance only)")

        # Inject skill content into system prompt
        skill_block = "\n\n".join(
            f"## Skill: {s.get('name', 'unknown')}\n{s.get('content', '')}"
            for s in matched
        )
        # Expand !`cmd` blocks in skill content before injecting
        skill_block = self.buffer_manager.expand_dynamic_injections(skill_block)
        if trace:
            print(f"[trace:skills] Injected {len(matched)} skill(s) into system prompt ({len(skill_block)} chars)")
        if system_message:
            return f"{system_message}\n\n--- Active Skills ---\n{skill_block}"
        return f"--- Active Skills ---\n{skill_block}"

    def _apply_skill_tool_config(self, config: dict, skill_name: str) -> bool:
        """Apply tool configuration from a skill's metadata.

        Prompts the user for confirmation before changing tool state.
        Returns True if applied, False if user declined.

        Changes persist for the session. The user can revert manually
        with /tool off, /tool disable, /tool auto off.
        A snapshot of the previous state is saved for /skill restore.
        """
        if not hasattr(self, "_declined_skill_tool_configs"):
            self._declined_skill_tool_configs = set()
        if not hasattr(self, "_applied_skill_tool_configs"):
            self._applied_skill_tool_configs = set()

        if skill_name in self._declined_skill_tool_configs:
            return False
        if skill_name in self._applied_skill_tool_configs:
            return True

        # Build a human-readable summary of what will change
        changes = []
        if config.get("mode") == "on" and not self.tool_mode:
            changes.append("Enable tool mode (ON)")
        if config.get("mode") == "off" and self.tool_mode:
            changes.append("Disable tool mode (OFF)")

        # When enable_tools is specified, default behavior is to disable all other
        # available tools first, then enable the ones specified by the skill.
        from chatybot.tools.skill_utils import resolve_skill_tools_to_disable
        specified_enables, tools_to_disable = resolve_skill_tools_to_disable(self, config)

        enable_diffs = [
            t for t in config.get("enable_tools", [])
            if not self.tool_overrides.get(t, False)
        ]
        if enable_diffs:
            changes.append(f"Enable tools: {', '.join(enable_diffs)}")

        disable_diffs = sorted([
            t for t in tools_to_disable
            if self.tool_overrides.get(t, True)
        ])
        if disable_diffs:
            if specified_enables and len(disable_diffs) > 5:
                changes.append(f"Disable all other tools ({len(disable_diffs)} tools: {', '.join(disable_diffs[:5])}...)")
            else:
                changes.append(f"Disable tools: {', '.join(disable_diffs)}")

        if config.get("auto_loop") and not self.tool_auto:
            changes.append(f"Enable auto-loop (max_turns={config.get('max_turns', self.max_turns)})")
        if config.get("max_turns") and config["max_turns"] != self.max_turns:
            changes.append(f"Set max_turns to {config['max_turns']}")

        if not changes:
            self._applied_skill_tool_configs.add(skill_name)
            return True

        # Prompt the user
        print(f"\n[skill] '{skill_name}' wants to reconfigure tools:")
        for change in changes:
            print(f"  - {change}")
        print("  These changes persist for this session.")
        print("  You can revert with /tool off, /tool disable, /tool auto off, or /skill restore.")

        if not self._can_prompt():
            print("\n[skill] Tool changes skipped (non-interactive mode).")
            print("[skill] Skill guidance will be injected without tool configuration.")
            self._declined_skill_tool_configs.add(skill_name)
            return False

        try:
            confirm = input("\nApply these tool changes? (Y/n): ").strip().lower()
        except (EOFError, KeyboardInterrupt, OSError):
            print("\n[skill] Tool changes skipped (non-interactive or interrupted).")
            self._declined_skill_tool_configs.add(skill_name)
            return False

        if confirm in ("n", "no"):
            print("[skill] Tool changes declined. Skill guidance will be injected without tool configuration.")
            self._declined_skill_tool_configs.add(skill_name)
            return False

        # Save snapshot for /skill restore
        self._save_tool_state_snapshot()

        # Apply the changes
        if config.get("mode") == "on" and not self.tool_mode:
            context = self.generate_tool_context()
            if context:
                self.tool_mode = True
                self.buffer_manager.set_script_var('TOOL_CONTEXT', context)
        elif config.get("mode") == "off" and self.tool_mode:
            self.tool_mode = False
            self.tool_context = ""
            self.buffer_manager.set_script_var('TOOL_CONTEXT', '')

        # Disable tools first (all other tools when enable_tools is specified, plus explicit disable_tools)
        for tool_name in tools_to_disable:
            self.tool_overrides[tool_name] = False
        # Then enable the ones specified by the skill
        for tool_name in config.get("enable_tools", []):
            self.tool_overrides[tool_name] = True

        if self.tool_mode:
            context = self.generate_tool_context()
            self.buffer_manager.set_script_var('TOOL_CONTEXT', context)

        if config.get("auto_loop"):
            self.tool_auto = True
        if config.get("max_turns"):
            self.max_turns = config["max_turns"]

        self._applied_skill_tool_configs.add(skill_name)
        print("[skill] Tool configuration applied.")
        return True

    def _save_tool_state_snapshot(self) -> None:
        """Save current tool state for /skill restore."""
        self._tool_state_snapshot = {
            "tool_mode": self.tool_mode,
            "tool_overrides": dict(self.tool_overrides),
            "tool_auto": self.tool_auto,
            "max_turns": self.max_turns,
        }

    def _restore_tool_state_snapshot(self) -> bool:
        """Restore tool state from snapshot. Returns True if restored."""
        snapshot = getattr(self, "_tool_state_snapshot", None)
        if snapshot is None:
            return False
        self.tool_mode = snapshot["tool_mode"]
        self.tool_overrides = snapshot["tool_overrides"]
        self.tool_auto = snapshot["tool_auto"]
        self.max_turns = snapshot["max_turns"]
        if self.tool_mode:
            context = self.generate_tool_context()
            self.buffer_manager.set_script_var('TOOL_CONTEXT', context)
        else:
            self.buffer_manager.set_script_var('TOOL_CONTEXT', '')
        self._tool_state_snapshot = None
        if hasattr(self, "_declined_skill_tool_configs"):
            self._declined_skill_tool_configs.clear()
        if hasattr(self, "_applied_skill_tool_configs"):
            self._applied_skill_tool_configs.clear()
        return True

    def _adapt_command_result(self, result: CommandResult) -> bool | str:
        """Translate a typed CommandResult back to the legacy Union[bool, str]
        contract used by handle_escape_command callers.

        - HANDLED -> True
        - EXECUTE_PROMPT -> "EXECUTE_PROMPT" (sets prompt_buffer if prompt_to_execute provided)
        - ERROR -> True (handler already printed the error)
        - EXIT -> True (triggers application exit if requested)
        """
        if result.action == CommandAction.EXECUTE_PROMPT:
            if result.prompt_to_execute is not None:
                self.buffer_manager.prompt_buffer = result.prompt_to_execute
            return "EXECUTE_PROMPT"
        elif result.action == CommandAction.EXIT:
            self.logging_manager.stop_logging()
            self.save_input_history()
            sys.exit(0)
        return True

    async def handle_escape_command(self, command: str) -> bool | str:
        """
        Handle escape commands.

        Args:
            command: The command to handle

        Returns:
            True if the command was handled, False otherwise, or "EXECUTE_PROMPT" for prompt execution
        """
        parts = command.split(maxsplit=2)
        if self.logging_manager.logging_active:
            self.logging_manager.log_message(f"Escape command: {command}")
        raw_cmd = parts[0]
        cmd = self.i18n.resolve_command(raw_cmd.lower())

        # Record action verbs in chronological session activity for reference/codification
        # Exclude meta/help commands from activity history
        if cmd not in ("/chatdsl", "/help"):
            self.session_activity.append({
                "type": "command",
                "text": command,
                "verb": cmd,
                "timestamp": datetime.now().isoformat()
            })
            self.append_session_command(command, cmd)

        # Phased migration: consult the modular command registry first.
        # Migrated commands are handled here; unmigrated commands fall
        # through to the legacy elif chain below. i18n resolution happens
        # before lookup so localized aliases (e.g. /repetir -> /echo)
        # dispatch to the canonical handler.
        spec = _command_registry.registry.get(cmd)
        if spec is not None:
            ctx = CommandContext(
                buffer_manager=self.buffer_manager,
                config_manager=self.config_manager,
                i18n=self.i18n,
                session_store=self._get_session_store(),
                app=self,
            )
            result = await spec.handler(ctx, parts, command)
            return self._adapt_command_result(result)

        if cmd == "/help":
            # Handle /help with optional query argument
            if len(parts) > 1:
                query = parts[1]
                print(self.help_system.get_help_text(query, i18n=self.i18n))
            else:
                print(self.help_system.get_help_text(None, i18n=self.i18n))
            return True

        elif cmd in ["/quit", "/exit"]:
            print(self.i18n.get_ui_string("goodbye_message", "Goodbye! Thanks for chatting."))
            self.logging_manager.stop_logging()
            self.save_input_history()
            self.should_exit = True
            return True

        else:
            print(f"Error: Unknown command '{cmd}'. Type /help for available commands.")
            return False

    async def handle_profile_command(self, args: list) -> None:
        from .profile_manager import ProfileManager
        pm = ProfileManager(getattr(self, 'profile_dir', '~/.config/chatybot/profiles'))
        sub = args[0].lower() if args else "list"

        if sub == "list":
            profiles = pm.list_profiles()
            if not profiles:
                print("No profiles found in", pm.profile_dir)
                return
            print(f"\nAvailable Profiles  ({pm.profile_dir})")
            print("─" * 60)
            for fname in profiles:
                try:
                    meta = pm.read_meta(fname)
                    print(f"  {fname:<30} {meta.description or meta.name}")
                except Exception:
                    print(f"  {fname}")
            print()

        elif sub == "use" and len(args) >= 2:
            try:
                path = pm._resolve_path(args[1])
                await self.execute_script(path)
                # Track the applied profile name for the prompt-cache-key
                # profile fallback (see _resolve_prompt_cache_key).
                self.active_profile_name = args[1]
                print(f"[profile] Applied: {args[1]}")
            except Exception as e:
                print(f"Error applying profile: {e}")

        elif sub == "clone" and len(args) >= 3:
            try:
                dst = pm.clone_profile(args[1], args[2])
                print(f"[profile] Cloned to {dst}")
            except Exception as e:
                print(f"Error cloning profile: {e}")

        elif sub == "delete" and len(args) >= 2:
            try:
                confirm = input(f"Delete profile '{args[1]}'? [y/N] ").strip().lower()
                if confirm == "y":
                    pm.delete_profile(args[1])
                    print(f"[profile] Deleted: {args[1]}")
            except Exception as e:
                print(f"Error deleting profile: {e}")

        elif sub == "export" and len(args) >= 3:
            try:
                pm.export_profile(args[1], args[2])
                print(f"[profile] Exported {args[1]} to {args[2]}")
            except Exception as e:
                print(f"Error exporting profile: {e}")

        elif sub == "import" and len(args) >= 2:
            try:
                dst = pm.import_profile(args[1])
                print(f"[profile] Imported to {dst}")
            except Exception as e:
                print(f"Error importing profile: {e}")

        elif sub == "show" and len(args) >= 2:
            try:
                with open(pm._resolve_path(args[1]), "r", encoding="utf-8") as f:
                    print(f.read())
            except Exception as e:
                print(f"Error showing profile: {e}")

        elif sub == "edit":
            try:
                from .profile_tui import run_profile_tui
                run_profile_tui(profile_dir=pm.profile_dir, config_manager=self.config_manager)
            except Exception as e:
                print(f"Error running profile manager: {e}")

        else:
            print("Usage: /profile [list|use|clone|delete|export|import|show|edit] [args...]")

    def start_vmem_monitoring(self) -> None:
        """Start monitoring virtual memory size of the process in a separate thread."""
        if getattr(self, 'vmem_monitor_active', False):
            print(f"Virtual memory monitoring is already active. Logging to '{self.vmem_log_file}'.")
            return

        import ctypes
        import ctypes.util
        import os
        import sys
        import threading
        import time
        from datetime import datetime

        self.vmem_monitor_active = True
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.vmem_log_file = f"chatybot.vmem.{timestamp}.log"

        def get_phys_footprint(pid: int) -> int:
            if sys.platform != "darwin":
                return 0
            try:
                libproc = ctypes.CDLL(ctypes.util.find_library("libproc") or "libproc.dylib")
                RUSAGE_INFO_V4 = 4
                buffer = (ctypes.c_byte * 1024)()
                ret = libproc.proc_pid_rusage(pid, RUSAGE_INFO_V4, ctypes.byref(buffer))
                if ret != 0:
                    return 0
                import struct
                return struct.unpack_from("Q", buffer, 72)[0]
            except Exception:
                return 0

        def monitor_loop():
            # Write a header to the log file
            try:
                with open(self.vmem_log_file, "a", encoding="utf-8") as f:
                    f.write(f"--- Virtual Memory Monitoring Started: {datetime.now()} ---\n")
                    f.write("Timestamp, VmSize (kB), VmRSS (kB), PhysFootprint (kB)\n")
            except Exception as e:
                print(f"[vmem] Error initializing log file: {e}")
                self.vmem_monitor_active = False
                return

            while self.vmem_monitor_active:
                vmsize = 0
                vmrss = 0
                phys_footprint = 0
                try:
                    with open("/proc/self/status", "r") as proc_f:
                        for line in proc_f:
                            if line.startswith("VmSize:"):
                                parts = line.split()
                                if len(parts) >= 2:
                                     vmsize = int(parts[1])
                            elif line.startswith("VmRSS:"):
                                parts = line.split()
                                if len(parts) >= 2:
                                     vmrss = int(parts[1])
                except Exception:
                    pass

                # If on non-Linux system or procFS read failed, try psutil as fallback
                if vmsize == 0:
                    try:
                        import psutil
                        process = psutil.Process()
                        info = process.memory_info()
                        vmsize = info.vms // 1024
                        vmrss = info.rss // 1024
                    except Exception:
                        pass

                if sys.platform == "darwin":
                    phys_footprint = get_phys_footprint(os.getpid()) // 1024

                # Write to special log file
                if vmsize > 0 or vmrss > 0:
                    try:
                        log_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        with open(self.vmem_log_file, "a", encoding="utf-8") as f:
                            f.write(f"{log_time}, {vmsize}, {vmrss}, {phys_footprint}\n")
                    except Exception:
                        pass

                time.sleep(1.0)

        self.vmem_monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        self.vmem_monitor_thread.start()
        print(f"Virtual memory monitoring started. Writing to '{self.vmem_log_file}' every second.")

    def stop_vmem_monitoring(self) -> None:
        """Stop virtual memory monitoring."""
        if not getattr(self, 'vmem_monitor_active', False):
            print("Virtual memory monitoring is not active.")
            return

        self.vmem_monitor_active = False
        print(f"Virtual memory monitoring stopped. Final log saved to '{self.vmem_log_file}'.")

    def show_vmem_status(self) -> None:
        """Show the current virtual memory and monitoring status."""
        active = getattr(self, 'vmem_monitor_active', False)
        vmsize = 0
        vmrss = 0
        phys_footprint = 0
        try:
            with open("/proc/self/status", "r") as proc_f:
                for line in proc_f:
                    if line.startswith("VmSize:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            vmsize = int(parts[1])
                    elif line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            vmrss = int(parts[1])
        except Exception:
            pass

        if vmsize == 0:
            try:
                import psutil
                process = psutil.Process()
                info = process.memory_info()
                vmsize = info.vms // 1024
                vmrss = info.rss // 1024
            except Exception:
                pass

        import sys
        if sys.platform == "darwin":
            import ctypes
            import ctypes.util
            import os
            import struct
            try:
                libproc = ctypes.CDLL(ctypes.util.find_library("libproc") or "libproc.dylib")
                RUSAGE_INFO_V4 = 4
                buffer = (ctypes.c_byte * 1024)()
                ret = libproc.proc_pid_rusage(os.getpid(), RUSAGE_INFO_V4, ctypes.byref(buffer))
                if ret == 0:
                    phys_footprint = struct.unpack_from("Q", buffer, 72)[0] // 1024
            except Exception:
                pass

        print("Virtual Memory Status:")
        print(f"  Active Monitoring: {'ON' if active else 'OFF'}")
        if active:
            print(f"  Log File: {self.vmem_log_file}")
        print(f"  Current VmSize (Virtual Memory): {vmsize} kB ({vmsize / 1024:.2f} MB)")
        print(f"  Current VmRSS (Resident Physical): {vmrss} kB ({vmrss / 1024:.2f} MB)")
        if sys.platform == "darwin":
            print(f"  Current PhysFootprint (Actual Footprint): {phys_footprint} kB ({phys_footprint / 1024:.2f} MB)")



    async def get_multi_line_input(self) -> str:
        """
        Get multi-line input from the user.

        Returns:
            Multi-line input as a single string
        """
        print("Multi-line mode. Enter your prompt (use ';;' on a new line to finish):")
        lines = []
        while True:
            # Check for interrupt flag during multi-line input
            if self.interrupt_requested:
                print("\nInterrupted. Returning to prompt...")
                self.control_c_count = 0
                self.interrupt_requested = False
                self.multi_line_mode = False
                return ""
            
            line = input()
            if line.strip() == ";;":
                self.multi_line_mode = False
                self.auto_exit_pending = True
                break
            # Process macro calls in each line
            if line.lstrip().startswith("%"):
                expanded = self.process_macro_line(line)
                if expanded.startswith("ERROR:"):
                    print(expanded)
                    lines.append(line)  # Keep original if error
                else:
                    lines.append(expanded)
            else:
                lines.append(line)
        return "\n".join(lines)

    async def main_loop(self) -> None:
        """Main chat loop."""
        print("===========================")
        print("Chatybot.py                ")
        print("Created by Jon Allen - 2026")
        print("Version: 0.9.3             ")
        lang_display = self.i18n.get_ui_string("native_lang_display", "Language: English")
        print(f"{lang_display:<27}")
        print("===========================")
        model_name = self.config_manager.get_model_config(self.config_manager.active_model_alias)['name']
        model_alias = self.config_manager.active_model_alias
        print(
            self.i18n.get_ui_string("active_model_info", "Active model: {model} (alias: {alias})", model=model_name, alias=model_alias)
        )
        if getattr(self, "security_manager", None) and self.security_manager.enabled:
            banner = self.security_manager.get_banner()
            print(f"Security: Active ({banner})")
        else:
            print("Security: Disabled")


        # Load and execute profile script if specified via command line or config
        profile_path = getattr(self, 'profile_to_load', None)
        if not profile_path:
            profile_path = self.default_profile
            
        if profile_path:
            from .profile_manager import ProfileManager
            pm = ProfileManager(getattr(self, 'profile_dir', '~/.config/chatybot/profiles'))
            try:
                expanded_path = pm._resolve_path(profile_path)
            except Exception:
                expanded_path = os.path.expanduser(profile_path)

            if os.path.exists(expanded_path):
                try:
                    await self.execute_script(expanded_path)
                except Exception as e:
                    print(f"Error loading profile '{expanded_path}': {e}")
            else:
                # If specified via command line (--profile), warn the user if it doesn't exist.
                # If it's just the default config path and it doesn't exist, ignore silently as requested.
                if getattr(self, 'profile_to_load', None):
                    print(f"Warning: Profile script not found: {expanded_path}")

        # If --no-tools was passed, ensure tools start in a disabled state
        if self.no_tools:
            self.tool_mode = False
            self.tool_auto = False
            self.tool_context = ""
            self.buffer_manager.set_script_var('TOOL_CONTEXT', '')

        while True:
            if self.should_exit:
                break
            try:
                # Check for interrupt flag at start of each loop iteration
                if self.interrupt_requested:
                    print("\nInterrupted. Returning to prompt...")
                    self.control_c_count = 0
                    self.interrupt_requested = False
                    continue
                
                if self.multi_line_mode:
                    prompt = await self.get_multi_line_input()
                else:
                    prompt_prefix = self.i18n.get_ui_string("chat_prompt", "chat --> ")
                    prompt = input(prompt_prefix)
                    if self.auto_exit_pending:
                        self.auto_exit_pending = False
                        if self.script_context and prompt.strip() == "/multiline":
                            print(f"depreciated line removed: {prompt.strip()}")
                            continue

                # Handle history search command (!) - must be checked before adding to history
                # Skip if this is a dynamic injection (!`cmd`) which is not a history search
                if prompt.startswith("!") and not prompt.startswith("!`"):
                    selected_command = await self.handle_history_command(prompt)
                    if selected_command:
                        # Add the selected command to history, not the ! command
                        if selected_command.strip() and (
                            not self.input_history or selected_command != self.input_history[-1]
                        ):
                            self.input_history.append(selected_command)
                            if readline:
                                try:
                                    readline.add_history(selected_command)
                                except (ValueError, AttributeError):
                                    pass
                        
                        # Execute the selected command
                        await self.execute_line(selected_command)
                    continue

                # Add to input history (for non-history-search commands)
                if prompt.strip() and (
                    not self.input_history or prompt != self.input_history[-1]
                ):
                    self.input_history.append(prompt)
                    if readline:
                        try:
                            readline.add_history(prompt)
                        except (ValueError, AttributeError):
                            pass

                if not prompt.strip():
                    continue

                await self.execute_line(prompt)
                if self.should_exit:
                    break

            except KeyboardInterrupt:
                # Reset tool loop state if interrupted during tool operations
                if hasattr(self, 'in_tool_loop') and self.in_tool_loop:
                    self.in_tool_loop = False
                    self._turn_skills_loaded = []
                    self._loop_security_refusals = None
                    self._loop_output_refusals = None
                    self._loop_refusals = []
                    self._loop_guard = None
                
                if self.control_c_count >= 2:
                    # Second Ctrl+C - exit program
                    msg = self.i18n.get_ui_string("goodbye_message", "Goodbye! Thanks for chatting.")
                    print(f"\n{msg}")
                    self.logging_manager.stop_logging()
                    self.save_input_history()
                    break
                else:
                    # First Ctrl+C - return to prompt
                    print("\nInterrupted. Returning to prompt...")
                    self.control_c_count = 0  # Reset counter after handling
                    self.interrupt_requested = False
                    continue
            except Exception as e:
                if isinstance(e, StopIteration):
                    raise
                print(f"Error: {e!s}")

    async def reload_config(self) -> None:
        """Reload chat_config.toml into RAM and reset cached clients/limits."""
        prev_active = getattr(self.config_manager, "active_model_alias", None)
        self.config_manager.load_config()

        models = self.config_manager.config.get("models", {})
        if prev_active and prev_active in models:
            self.config_manager.active_model_alias = prev_active

        if hasattr(self, "_openai_clients") and self._openai_clients:
            for client in list(self._openai_clients.values()):
                try:
                    await client.close()
                except Exception:
                    pass
            self._openai_clients.clear()

        if hasattr(self, "mcp_manager") and self.mcp_manager is not None:
            self.mcp_manager.config = self.config_manager.config

        if hasattr(self, "context_limiter"):
            self.context_limiter.set_auto_truncate(
                getattr(self.config_manager, "auto_truncate", False),
                getattr(self.config_manager, "auto_truncate_pct", 100.0),
            )
            if not self.context_limiter._user_set_limit:
                active_model = self.config_manager.active_model_alias
                if active_model:
                    try:
                        m_cfg = self.config_manager.get_model_config(active_model)
                        if m_cfg and m_cfg.get("context_limit"):
                            self.context_limiter.set_limit(m_cfg.get("context_limit"), from_user=False)
                    except Exception:
                        pass

    async def shutdown(self) -> None:
        """Gracefully close all background resources, MCP servers, and HTTP client sessions."""
        if getattr(self, "mcp_manager", None):
            try:
                await self.mcp_manager.shutdown()
            except Exception:
                pass

        if hasattr(self, "_openai_clients") and self._openai_clients:
            for client in list(self._openai_clients.values()):
                try:
                    await client.close()
                except Exception:
                    pass
            self._openai_clients.clear()

        # Let the event loop finish any scheduled cleanups
        await asyncio.sleep(0)

    def run(self) -> None:
        """Run the application."""
        self.initialize()
        async def start_and_loop():
            if self.mcp_manager:
                await self.mcp_manager.startup()
            try:
                await self.main_loop()
            finally:
                await self.shutdown()
        asyncio.run(start_and_loop())


def run():
    """Entry point for the application."""
    import argparse
    import asyncio
    import sys

    parser = argparse.ArgumentParser(description="Chatybot CLI")
    parser.add_argument(
        "-c", "--config",
        help="Path to alternate TOML configuration file",
        default=None
    )
    parser.add_argument(
        "--config-edit",
        action="store_true",
        help="Launch the TUI configuration manager to edit the models list"
    )
    parser.add_argument(
        "--script",
        help="Path to a ChatDSL script file to execute",
        default=None
    )
    parser.add_argument(
        "--run",
        help="Execute a single chat query / prompt directly",
        default=None
    )
    parser.add_argument(
        "--profile",
        help="Path to a ChatDSL profile script to load at startup (drops into interactive REPL)",
        default=None
    )
    parser.add_argument(
        "--profile-edit", metavar="NAME", nargs="?", const="",
        help="Open TUI profile editor. Optionally specify profile name to edit/create."
    )
    parser.add_argument(
        "--profile-list", action="store_true",
        help="List all available profiles"
    )
    parser.add_argument(
        "--lang",
        help="UI and scripting language (english/en, spanish/es, french/fr, chinese/zh, italian/it, arabic/ar)",
        default="en"
    )
    parser.add_argument(
        "--no-tools",
        action="store_true",
        help="Disable tools on startup and bypass all MCP server loading via stdio"
    )
    parser.add_argument(
        "--security",
        action="store_true",
        help="Enable security debugging (print policy rules on load and verbose decision traces)"
    )
    parser.add_argument(
        "-y", "--yes", "--auto-approve",
        action="store_true",
        dest="auto_approve",
        help="Automatically approve security confirmation prompts (ASK verdicts) without interactive prompting"
    )
    parser.add_argument(
        "--no-security",
        action="store_true",
        help="Completely disable security policy evaluation (reverts to unconstrained tool execution)"
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Provision a fresh install: seed config and profiles, configure API keys, optional security policy"
    )
    parser.add_argument(
        "--setup-keys",
        action="store_true",
        help="Launch interactive wizard to configure and save API keys"
    )
    parser.add_argument(
        "--setup-jev", "--setup-security",
        action="store_true",
        dest="setup_jev",
        help="Launch interactive wizard to configure TypeSafe Jev security policy engine"
    )
    parser.add_argument(
        "--allow-chatybot-subprocess",
        action="store_true",
        help="Permit execution of Chatybot child sub-processes in run_command (for testing/development)"
    )
    parser.add_argument(
        "--chatybot-exec-policy",
        choices=["deny", "ask", "allow"],
        default=None,
        help="Sub-process execution policy for Chatybot (deny, ask, allow)"
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Developer mode: enables security debug diagnostics and permits Chatybot child sub-processes"
    )
    args, _unknown = parser.parse_known_args()

    # Child process recursion depth enforcement
    MAX_CHATYBOT_DEPTH = 2
    try:
        current_depth = int(os.environ.get("CHATYBOT_RECURSION_DEPTH", "0"))
    except (ValueError, TypeError):
        current_depth = 0
    if current_depth > MAX_CHATYBOT_DEPTH:
        print(
            f"[Security Fatal] Maximum Chatybot sub-process recursion depth ({MAX_CHATYBOT_DEPTH}) exceeded.",
            file=sys.stderr,
        )
        sys.exit(1)
    if current_depth > 0 and (args.security or args.dev):
        parent_pid = os.environ.get("CHATYBOT_PARENT_PID", "unknown")
        print(f"[Security Debug] Chatybot sub-process active (depth={current_depth}, parent_pid={parent_pid})")

    if args.setup:
        from .setup_wizard import main as setup_wizard_main
        setup_argv = list(_unknown)
        if args.config:
            setup_argv += ["--config", args.config]
        if args.auto_approve:
            setup_argv.append("--yes")
        sys.exit(setup_wizard_main(setup_argv))

    if args.setup_keys:
        from .setup_keys import main as setup_keys_main
        setup_keys_main()
        sys.exit(0)

    if args.setup_jev:
        from .setup_jev import main as setup_jev_main
        sys.exit(setup_jev_main())

    if args.config_edit:
        from .config_tui import main as tui_main
        sys.exit(tui_main(config_path=args.config))

    if args.profile_list:
        tmp = ChatybotApp(config_path=args.config, lang=args.lang, no_tools=args.no_tools)
        tmp.initialize()
        from .profile_manager import ProfileManager
        pm = ProfileManager(getattr(tmp, 'profile_dir', '~/.config/chatybot/profiles'))
        profiles = pm.list_profiles()
        if not profiles:
            print("No profiles found in", pm.profile_dir)
            sys.exit(0)
        print(f"\nAvailable Profiles  ({pm.profile_dir})")
        print("─" * 60)
        for fname in profiles:
            try:
                meta = pm.read_meta(fname)
                print(f"  {fname:<30} {meta.description or meta.name}")
            except Exception:
                print(f"  {fname}")
        print()
        sys.exit(0)

    if args.profile_edit is not None:
        tmp = ChatybotApp(config_path=args.config, lang=args.lang, no_tools=args.no_tools)
        tmp.initialize()

        from .profile_tui import run_profile_tui
        sys.exit(run_profile_tui(
            profile_dir=getattr(tmp, 'profile_dir', '~/.config/chatybot/profiles'),
            config_manager=tmp.config_manager,
            initial_profile=args.profile_edit or None
        ))

    global app
    allow_subprocess = True if (args.allow_chatybot_subprocess or args.dev) else None
    sec_debug = bool(args.security or args.dev)

    app = ChatybotApp(
        config_path=args.config,
        lang=args.lang,
        no_tools=args.no_tools,
        security_debug=sec_debug,
        auto_approve=args.auto_approve,
        no_security=args.no_security,
        allow_chatybot_subprocess=allow_subprocess,
        chatybot_exec_policy=args.chatybot_exec_policy,
    )

    # Also set the module-level app variable
    current_module = sys.modules[__name__]
    current_module.app = app

    if args.script:
        app.script_context = True
        async def run_script():
            app.initialize()
            if app.mcp_manager:
                await app.mcp_manager.startup()
            try:
                await app.execute_script(args.script)
            finally:
                await app.shutdown()
                app.logging_manager.stop_logging()
                app.save_input_history()
        try:
            asyncio.run(run_script())
        except KeyboardInterrupt:
            msg = app.i18n.get_ui_string("goodbye_short", "Goodbye!")
            print(f"\n{msg}")
        sys.exit(0)

    elif args.run:
        app.single_run_mode = True
        async def run_query():
            app.initialize()
            if app.mcp_manager:
                await app.mcp_manager.startup()
            try:
                await app.execute_line(args.run)
            finally:
                await app.shutdown()
                app.logging_manager.stop_logging()
                app.save_input_history()
        try:
            asyncio.run(run_query())
        except KeyboardInterrupt:
            msg = app.i18n.get_ui_string("goodbye_short", "Goodbye!")
            print(f"\n{msg}")
        sys.exit(0)

    if args.profile:
        app.profile_to_load = args.profile

    app.run()


if __name__ == "__main__":
    run()
