"""
ChatyBot Help System

Provides structured help for commands with:
- Keyword filtering
- Command deep-dive details
- Category organization
- Expandable for future features
"""

from dataclasses import dataclass, field
from typing import Any

# Flow-control keywords are language constructs rather than commands, but
# '/help if' and '/help endif' are reasonable things to type. They route to the
# control-flow topic page. Keywords that already have a page of their own
# (foreach, local, defproc) keep it, since a specific page beats an overview --
# see get_help_text.
FLOW_CONTROL_TOPIC = "control-flow"
FLOW_CONTROL_KEYWORDS = frozenset({
    "if", "elseif", "elif", "else", "endif",
    "foreach", "endfor", "defproc", "endproc",
    "set", "local", "wait", "break",
})

# Help pages that intentionally describe something other than a registry
# command, so test_command_help_parity does not report them as orphans:
#   control-flow -- the ChatDSL construct overview that '/help if' routes to
#   !            -- the history-search prefix, a REPL affordance not a command
#   foreach, local, defproc -- constructs that earned their own detailed page
# Every other page must correspond to a registered command or alias.
HELP_PROSE_NAMES = frozenset({FLOW_CONTROL_TOPIC, "!", "foreach", "local", "defproc"})


@dataclass
class CommandHelp:
    """Structured help information for a single command."""
    name: str
    category: str
    short_desc: str
    usage: str = ""
    long_desc: str = ""
    examples: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    see_also: list[str] = field(default_factory=list)
    parameters: dict[str, str] = field(default_factory=dict)
    
    def matches_keyword(self, keyword: str) -> bool:
        """Check if this command matches the given keyword."""
        keyword_lower = keyword.lower()
        if keyword_lower in self.name.lower():
            return True
        if keyword_lower in self.short_desc.lower():
            return True
        if keyword_lower in self.long_desc.lower():
            return True
        if keyword_lower in self.category.lower():
            return True
        for alias in self.aliases:
            if keyword_lower in alias.lower():
                return True
        for example in self.examples:
            if keyword_lower in example.lower():
                return True
        return False


class HelpSystem:
    """Central help system for ChatyBot commands."""
    
    def __init__(self):
        self.commands: dict[str, CommandHelp] = {}
        self.categories: dict[str, list[str]] = {}
        self._initialize_commands()
    
    def _initialize_commands(self) -> None:
        """Initialize all command help entries."""
        # File management commands
        self.register_command(CommandHelp(
            name="/help",
            category="system",
            short_desc="Show this help message",
            usage="/help [command|keyword]",
            long_desc="Display available commands. Use '/help <command>' for detailed help on a specific command, or '/help <keyword>' to filter commands by keyword.",
            examples=["/help", "/help /file", "/help filebank"],
            see_also=["/listcommands"]
        ))
        
        # File commands
        self.register_command(CommandHelp(
            name="/file",
            category="file",
            short_desc="Load a text file into the buffer",
            usage="/file <path>",
            long_desc="Loads text from a file into the persistent file buffer. This content can be referenced in prompts and will be included as context for LLM calls.",
            examples=["/file prompt.txt", "/file data.json"],
            see_also=["/showfile", "/clearfile", "/filebank1", "/filebank2", "/filebank3", "/filebank4", "/filebank5"]
        ))
        
        self.register_command(CommandHelp(
            name="/showfile",
            category="file",
            short_desc="Show the file buffer content",
            usage="/showfile [all]",
            long_desc="Display the contents of the file buffer. Without 'all', shows only the first 100 characters. With 'all', shows the complete content.",
            examples=["/showfile", "/showfile all"],
            see_also=["/file", "/clearfile"]
        ))
        
        self.register_command(CommandHelp(
            name="/clearfile",
            category="file",
            short_desc="Clear the file buffer",
            usage="/clearfile",
            long_desc="Clears the file buffer in memory. This does not affect files on disk.",
            see_also=["/file", "/showfile"]
        ))
        
        # Filebank commands (1-5)
        for i in range(1, 6):
            self.register_command(CommandHelp(
                name=f"/filebank{i}",
                category="file",
                short_desc=f"Manage file bank {i}",
                usage=f"/filebank{i} <file|clear|show [all]>",
                long_desc=f"Load text from a file into file bank {i}, clear it, or show its contents. File banks are persistent text buffers that can be referenced as {{filebank{i}}} in prompts.",
                examples=[f"/filebank{i} document.txt", f"/filebank{i} clear", f"/filebank{i} show all"],
                see_also=["/file", "/showfile"]
            ))
        
        # Image bank commands (1-5)
        for i in range(1, 6):
            self.register_command(CommandHelp(
                name=f"/imagebank{i}",
                category="image",
                short_desc=f"Manage image bank {i}",
                usage=f"/imagebank{i} <file|clear|show>",
                long_desc=f"Load an image file into image bank {i}, clear it, or show info about it. Images can be referenced in prompts for vision models.",
                examples=[f"/imagebank{i} photo.jpg", f"/imagebank{i} clear", f"/imagebank{i} show"],
                see_also=["/imagine", "/imagesize", "/imagequality"]
            ))
        
        # Image commands
        self.register_command(CommandHelp(
            name="/imagine",
            category="image",
            short_desc="Generate image from text",
            usage="/imagine <prompt>",
            long_desc="Generate an image from a text prompt using a vision model.",
            examples=["/imagine a sunset over mountains", "/imagine a futuristic city"],
            see_also=["/imagesize", "/imagequality", "/saveimage"]
        ))
        
        self.register_command(CommandHelp(
            name="/imagesize",
            category="image",
            short_desc="Set image resolution",
            usage="/imagesize <WxH>",
            long_desc="Set the resolution for generated images. Default is 1024x1024.",
            examples=["/imagesize 1024x1024", "/imagesize 512x512"],
            parameters={"WxH": "Width and height in pixels (e.g., 1024x1024)"},
            see_also=["/imagine", "/imagequality"]
        ))
        
        self.register_command(CommandHelp(
            name="/imagequality",
            category="image",
            short_desc="Set image quality",
            usage="/imagequality <quality>",
            long_desc="Set the quality for generated images.",
            examples=["/imagequality standard", "/imagequality high"],
            parameters={"quality": "standard or high"},
            see_also=["/imagine", "/imagesize"]
        ))
        
        self.register_command(CommandHelp(
            name="/saveimage",
            category="image",
            short_desc="Save last generated image",
            usage="/saveimage [path]",
            long_desc="Save the last generated image to a file. If no path is specified, uses the default image save directory.",
            examples=["/saveimage output.png", "/saveimage"],
            see_also=["/imagedir"]
        ))
        
        self.register_command(CommandHelp(
            name="/imagedir",
            category="image",
            short_desc="Set/get default image save directory",
            usage="/imagedir [path]",
            long_desc="Set or display the default directory for saving generated images.",
            examples=["/imagedir ./images", "/imagedir"]
        ))
        
        self.register_command(CommandHelp(
            name="/listimages",
            category="image",
            short_desc="List images in the active image directory",
            usage="/listimages [dir]",
            long_desc="List generated and saved images in the default or specified image directory.",
            examples=["/listimages", "/listimages ./photos"]
        ))
        
        self.register_command(CommandHelp(
            name="/showimage",
            category="image",
            short_desc="Display an image or imagebank entry",
            usage="/showimage [path|1-5]",
            long_desc="Display an image file using the terminal viewer or show metadata for an image bank (1-5).",
            examples=["/showimage output.png", "/showimage 1"]
        ))
        
        self.register_command(CommandHelp(
            name="/loadimage",
            category="image",
            short_desc="Load an image into an image bank",
            usage="/loadimage <path> <imagebank1-5> | /loadimage1-5 <path>",
            long_desc="Load an image file into one of the 5 available image banks for vision model prompting. The numbered shorthands (/loadimage1 ... /loadimage5) select the bank directly.",
            examples=["/loadimage photo.png imagebank1", "/loadimage2 diagram.jpg"],
            aliases=["/loadimage1", "/loadimage2", "/loadimage3", "/loadimage4", "/loadimage5"]
        ))
        
        # Model commands
        self.register_command(CommandHelp(
            name="/model",
            category="model",
            short_desc="Switch to a different model or show current",
            usage="/model [alias]",
            long_desc="Switch between configured AI models or display the current model. Model aliases are defined in the configuration file.",
            examples=["/model", "/model gpt-4", "/model mistral-medium"],
            see_also=["/listmodels"]
        ))
        
        self.register_command(CommandHelp(
            name="/listmodels",
            category="model",
            short_desc="List available models",
            usage="/listmodels",
            long_desc="Display all models configured in the chat_config.toml file with their aliases.",
            see_also=["/model"]
        ))

        self.register_command(CommandHelp(
            name="/cachekey",
            category="model",
            short_desc="View or control prompt-cache key binding and cache telemetry",
            usage="/cachekey [status|session|reset|profile|set <name>|on|off]",
            long_desc=(
                "Controls the prompt_cache_key sent to model providers for prompt caching. "
                "By default the key is bound to the active session id. Subcommands: "
                "status (show key, provider, hit rate, net savings), session/reset (rebind to the "
                "active session), profile (bind to the active profile), set <name> (custom "
                "key), on/off (enable or disable cache-key emission)."
            ),
            examples=["/cachekey", "/cachekey status", "/cachekey set kb-rag-v1", "/cachekey off"],
            see_also=["/dblog", "/trace", "/model"]
        ))

        self.register_command(CommandHelp(
            name="/env",
            category="model",
            short_desc="Display defined API keys and environment variables",
            usage="/env [filter]",
            long_desc="Display defined API keys and environment variables (checks all vendor templates plus active environment variables like 'set | grep -i api'). Pass an optional filter (e.g. '/env hf', '/env set', '/env missing') to filter results.",
            examples=["/env", "/env hf", "/env set", "/env api"],
            see_also=["/listmodels", "/model"]
        ))
        
        # Model parameter commands
        model_params = [
            ("temp", "temperature", "0.0-2.0", "Controls randomness in model output", ["/temp 0.7", "/temp default", "/temp"]),
            ("maxtokens", "max_tokens", "integer", "Maximum number of tokens to generate", ["/maxtokens 2048", "/maxtokens"]),
            ("top_p", "top_p", "0.0-1.0|off|default", "Nucleus sampling parameter", ["/top_p 0.9", "/top_p off", "/top_p default", "/top_p"]),
            ("top_k", "top_k", "integer|off|default", "Number of most likely tokens to consider (pass 'off' to disable)", ["/top_k 50", "/top_k off", "/top_k default", "/top_k"]),
            ("freq_penalty", "frequency_penalty", "-2.0-2.0|off|default", "Penalty for repeated tokens", ["/freq_penalty 0.5", "/freq_penalty off", "/freq_penalty default", "/freq_penalty"]),
            ("pres_penalty", "presence_penalty", "-2.0-2.0|off|default", "Penalty for new tokens based on presence", ["/pres_penalty 0.5", "/pres_penalty off", "/pres_penalty default", "/pres_penalty"]),
        ]
        
        for item in model_params:
            cmd, param, value_range, desc, examples = item
            aliases = ["/max_tokens"] if cmd == "maxtokens" else []
            self.register_command(CommandHelp(
                name=f"/{cmd}",
                category="model",
                short_desc=f"Set or toggle {param}",
                usage=f"/{cmd} [{value_range}]",
                long_desc=f"Set or disable the {param} parameter for the current model. {desc}.",
                examples=examples,
                aliases=aliases,
                parameters={"value": value_range}
            ))

        self.register_command(CommandHelp(
            name="/context",
            category="model",
            short_desc="Show context usage metrics or set context limit",
            usage="/context [<limit>|off|session|loop|buffers|all] [var]",
            long_desc="Display real-time context token usage, history/loop breakdown, and capacity progress against the configured context limit. Can also set a context limit directly (e.g. /context 10000, /context off) or via a script variable (e.g. /context my_limit).",
            examples=["/context", "/context 10000", "/context my_limit", "/context session", "/context all res", "/ctx"],
            aliases=["/ctx"],
            see_also=["/context_limit", "/auto_truncate", "/mem"]
        ))

        self.register_command(CommandHelp(
            name="/context_limit",
            category="model",
            short_desc="Set or show input context token limit",
            usage="/context_limit [<tokens>|off]",
            long_desc="Set a hard token limit for the input context. When set, warns when approaching the limit and triggers auto-truncation if enabled. Use 'off' or '0' to disable.",
            examples=["/context_limit", "/context_limit 4096", "/context_limit off"],
            see_also=["/auto_truncate", "/maxtokens"]
        ))

        self.register_command(CommandHelp(
            name="/auto_truncate",
            category="model",
            short_desc="Toggle automatic context truncation with optional percentage",
            usage="/auto_truncate [on|off|10-100]",
            long_desc="Enable or disable automatic truncation of oldest conversation history messages when input tokens exceed the configured context limit or a specific percentage (10% - 100%). Default 'on' is 100%. If percentage is below 10%, auto-truncation is disabled.",
            examples=["/auto_truncate", "/auto_truncate on", "/auto_truncate 80", "/auto_truncate off"],
            see_also=["/context_limit"]
        ))
        
        # Reasoning commands
        self.register_command(CommandHelp(
            name="/reasoning",
            category="model",
            short_desc="Toggle reasoning for supported models",
            usage="/reasoning <on|off>",
            long_desc="Enable or disable reasoning/thinking output for models that support it (e.g., NVIDIA, Qwen).",
            examples=["/reasoning on", "/reasoning off"],
            see_also=["/effort", "/thinking"]
        ))
        
        self.register_command(CommandHelp(
            name="/effort",
            category="model",
            short_desc="Set reasoning effort / reasoning strength",
            usage="/effort <low|medium|high|xhigh|none>",
            long_desc="Set the reasoning effort / reasoning strength level for models that support it (e.g., OpenAI o1/o3, Mistral, GLM-5.2, Meta Muse Glimmer).",
            examples=["/effort high", "/effort xhigh", "/effort none"],
            parameters={"level": "low, medium, high, xhigh, or none"}
        ))
        
        self.register_command(CommandHelp(
            name="/thinking",
            category="model",
            short_desc="Toggle display of thinking blocks",
            usage="/thinking <on|off>",
            long_desc="Enable or disable the display of <think> blocks and reasoning text in responses.",
            examples=["/thinking on", "/thinking off"]
        ))
        
        self.register_command(CommandHelp(
            name="/thoughtstyle",
            category="model",
            short_desc="Set prompting format for reasoning",
            usage="/thoughtstyle <style>",
            long_desc="Set the style for reasoning prompts to disable reasoning automatically.",
            examples=["/thoughtstyle none", "/thoughtstyle gemma4"],
            parameters={"style": "none, gemma4, nanbeige, nanbeige_code"}
        ))
        
        self.register_command(CommandHelp(
            name="/reasoning_history",
            category="model",
            short_desc="Control transmission of reasoning in history",
            usage="/reasoning_history <auto|strip|field|keep>",
            long_desc="Configure how past assistant reasoning tokens are handled in multi-turn chat history. Modes: auto (strip with self-healing retry), strip (strip only), field (pass in reasoning_content), keep (keep raw thinking tags in content).",
            examples=["/reasoning_history auto", "/reasoning_history field", "/reasoning_history keep"],
            parameters={"mode": "auto, strip, field, or keep"}
        ))
        
        # Seed command
        self.register_command(CommandHelp(
            name="/seed",
            category="model",
            short_desc="Set random seed",
            usage="/seed <value>",
            long_desc="Set the random seed for reproducible outputs. Can be an integer, 'time', or 'random <min>,<max>'.",
            examples=["/seed 42", "/seed time", "/seed random 1,100"],
            parameters={"value": "integer, 'time', or 'random <min>,<max>'"}
        ))
        
        # Stream command
        self.register_command(CommandHelp(
            name="/stream",
            category="model",
            short_desc="Toggle streaming responses",
            usage="/stream",
            long_desc="Toggle between streaming (real-time) and batch (complete) response modes.",
            examples=["/stream"]
        ))
        
        # System command
        self.register_command(CommandHelp(
            name="/system",
            category="model",
            short_desc="Set a custom system message",
            usage="/system <message>",
            long_desc="Set a custom system message for LLM completion. Leave empty to reset to default.",
            examples=["/system You are a helpful assistant", "/system"]
        ))
        
        # Code mode commands
        self.register_command(CommandHelp(
            name="/codeonly",
            category="output",
            short_desc="Enable code-only mode",
            usage="/codeonly",
            long_desc="Enable code-only mode which instructs the model to generate only code without explanations or commentary.",
            see_also=["/codeoff"]
        ))
        
        self.register_command(CommandHelp(
            name="/codeoff",
            category="output",
            short_desc="Disable code-only mode",
            usage="/codeoff",
            long_desc="Disable code-only mode, allowing the model to provide explanations and commentary along with code.",
            see_also=["/codeonly"]
        ))
        
        # Multi-line command
        self.register_command(CommandHelp(
            name="/multiline",
            category="input",
            short_desc="Toggle multi-line input mode",
            usage="/multiline",
            long_desc="Toggle multi-line input mode. When enabled, use ';;' on a new line to finish input. Useful for entering long prompts.",
            examples=["/multiline", "Type your prompt here...\n;;"],
            see_also=["/prompt"]
        ))
        
        # Prompt command
        self.register_command(CommandHelp(
            name="/prompt",
            category="input",
            short_desc="Load a prompt from a file",
            usage="/prompt <file>",
            long_desc="Load prompt text from a file. The prompt will be sent to the LLM on the next interaction.",
            examples=["/prompt my_prompt.txt"],
            see_also=["/file", "/multiline"]
        ))
        
        # Logging commands
        self.register_command(CommandHelp(
            name="/logging",
            category="debug",
            short_desc="Start (with optional hex mode) or stop logging",
            usage="/logging <start [hex]|end|hex [on|off]>",
            long_desc="Start or stop logging of chat interactions to a file. Pass 'hex' (e.g. '/logging start hex' or '/logging hex on') to convert unprintable/control characters and zero-width tokens into hex escapes like [0x1B] or [U+200B].",
            examples=["/logging start", "/logging start hex", "/logging hex on", "/logging end"]
        ))
        
        # Save command
        self.register_command(CommandHelp(
            name="/save",
            category="output",
            short_desc="Save response or chat history to a file (omits thinking by default)",
            usage="/save <file> [all] [withthink|raw|nothink]",
            long_desc=(
                "Save the last chat completion response or full conversation history to a file. "
                "By default, internal reasoning blocks (<think>, <thought>, <thinking>) are stripped "
                "to produce clean output. If chat history collection is disabled via '/session history off', "
                "/save automatically falls back to saving the single latest response."
            ),
            examples=[
                "/save output.txt",
                "/save report.md all",
                "/save reasoning_trace.txt withthink",
                "/save full_session.txt all raw",
            ],
            parameters={
                "<file>": "Path to the destination file to save (parent directories created automatically)",
                "all": "Optional flag to save all conversation history turns instead of just the latest response",
                "withthink": "Optional modifier to preserve internal thinking blocks (alias: 'raw')",
                "nothink": "Optional modifier to explicitly strip thinking blocks (default behavior, alias: 'clean')",
            },
            see_also=["/notemode", "/savevar", "/session export"]
        ))
        
        self.register_command(CommandHelp(
            name="/notemode",
            category="output",
            short_desc="Toggle note mode for /save command",
            usage="/notemode <on|off>",
            long_desc="When enabled, the /save command will save responses in a note-taking format.",
            examples=["/notemode on", "/notemode off"],
            see_also=["/save"]
        ))
        
        # Note mode command
        self.register_command(CommandHelp(
            name="/notemode",
            category="output",
            short_desc="Toggle note mode for save command",
            usage="/notemode <on|off>",
            long_desc="Toggle note mode which affects how the /save command formats saved content.",
            examples=["/notemode on", "/notemode off"]
        ))
        
        # Debug commands
        self.register_command(CommandHelp(
            name="/trace",
            category="debug",
            short_desc="Debugging options",
            usage="/trace <rawpayload|tps|tpsperf|imagedbg|rerank|agentic_loop> <on|off>",
            long_desc="Enable or disable various debugging trace options. For agentic_loop, 'on' enables automatic display of agentic tool loop trace after each loop completion (showing total calls, success/failure counts, and per-call status), and 'off' disables automatic display but preserves collected data. The trace data is always collected regardless of this setting.",
            examples=["/trace rawpayload on", "/trace tps off", "/trace agentic_loop on"],
            parameters={
                "subcommand": "rawpayload, tps, tpsperf, imagedbg, rerank, or agentic_loop",
                "state": "on or off"
            }
        ))
        
        self.register_command(CommandHelp(
            name="/debug",
            category="debug",
            short_desc="Activate debug mode or monitor virtual memory",
            usage="/debug <payload|response [raw]|vmem [start|stop|status]>",
            long_desc="Activate debug mode or manage virtual memory (vmem) monitoring. Supported options:\n"
                      "  payload       - Capture next prompt payload for manual editing before execution\n"
                      "  response      - Output a formatted JSON dump of the next completion response\n"
                      "  response raw  - Output the raw unformatted completion response\n"
                      "  vmem start    - Start background thread to log virtual memory and RSS stats every second\n"
                      "  vmem stop     - Stop the active background virtual memory monitoring thread\n"
                      "  vmem status   - Display current virtual memory and RSS usage and monitoring state",
            examples=["/debug payload", "/debug response raw", "/debug vmem start", "/debug vmem status"],
            parameters={"subcommand": "payload, response [raw], or vmem [start|stop|status]"}
        ))
        
        self.register_command(CommandHelp(
            name="/echo",
            category="utility",
            short_desc="Echo text with variable substitution",
            usage="/echo <text>",
            long_desc="Display text to the screen with variable substitution applied. Useful for testing variable values.",
            examples=["/echo Hello ${name}", "/echo Current model: {current_model}"]
        ))
        
        # Macro commands
        self.register_command(CommandHelp(
            name="/listmacros",
            category="script",
            short_desc="List loaded macros and signatures",
            usage="/listmacros [filter]",
            long_desc=(
                "List all currently loaded macros with parameter signatures and prompt previews.\n"
                "Pass an optional filter string to search macro names or prompt templates.\n\n"
                "TUTORIAL - HOW TO DEFINE AND EXECUTE MACROS:\n"
                "1. Defining Macros (in macro.chatdsl or script):\n"
                "   • No-param macro:  def build() = \"Build project with release settings\"\n"
                "   • Param macro:     def expert(type) = \"You are an expert in {type}.\"\n"
                "2. Executing Macros (in interactive prompt or script):\n"
                "   • Syntax:          %macro_name(arg1, arg2)\n"
                "   • Examples:        %regen()\n"
                "                      %expert(python)\n"
                "                      %debug_help(python, sorting arrays, IndexError)"
            ),
            examples=["/listmacros", "/listmacros debug", "/listmacros language"],
            aliases=["/macro", "macro"],
            see_also=["/reloadmacros"]
        ))

        self.register_command(CommandHelp(
            name="/reloadmacros",
            category="script",
            short_desc="Reload macro definitions",
            usage="/reloadmacros [file]",
            long_desc="Reload macro definitions from macro.chatdsl or the specified file. Macros are shortcuts for frequently used prompt text.",
            examples=["/reloadmacros", "/reloadmacros custom_macros.chatdsl"],
            see_also=["/listmacros"]
        ))
        
        # Script command
        self.register_command(CommandHelp(
            name="/script",
            category="script",
            short_desc="Execute a script file with optional parameters",
            usage="/script <file> [x=value y=value ...] [interactive|--interactive|-i]",
            long_desc=(
                "Execute a script file containing multiple commands. Optionally pass parameters that "
                "can be referenced in the script. By default script runs are non-interactive: confirmation "
                "prompts (skill tool config, security ASK verdicts) are skipped or denied. Pass the "
                "interactive flag to allow prompts to read from the terminal during the run.\n\n"
                "Distinction: /script executes local ChatDSL scripts line-by-line on your machine. "
                "In contrast, /batch submits remote bulk asynchronous queries to model providers (OpenRouter, "
                "Mistral) at a 50% discount. ChatDSL scripts can invoke /batch to orchestrate automated batch pipelines."
            ),
            examples=["/script workflow.chatdsl", "/script generate.chatdsl x=5 y=10", "/script skill_lock_repro.chatdsl --interactive"],
            see_also=["set", "if", "wait", "/chatdsl", "/batch"]
        ))

        # ChatDSL workflow generation
        self.register_command(CommandHelp(
            name="/chatdsl",
            category="script",
            short_desc="Create and codify ChatDSL scripts from session history",
            usage="/chatdsl history [range|last N] [output.chatdsl]",
            long_desc="Codify active session turns or command history into a reusable ChatDSL script file.\n\n"
                      "Modes:\n"
                      "  /chatdsl history                     - Open interactive picklist to select session turns\n"
                      "  /chatdsl history 1-5 workflow.chatdsl - Export turns 1 to 5 to workflow.chatdsl\n"
                      "  /chatdsl history last 3 quick.chatdsl - Export last 3 turns to quick.chatdsl",
            examples=[
                "/chatdsl history",
                "/chatdsl history 1-3 my_flow.chatdsl",
                "/chatdsl history last 5 test.chatdsl"
            ],
            see_also=["/script", "/profile"]
        ))

        # Source command
        self.register_command(CommandHelp(
            name="/source",
            category="script",
            short_desc="Execute a script file in the current session",
            usage="/source <file>",
            long_desc="Execute a script file containing multiple commands in the current interactive session without exiting.",
            examples=["/source ~/.config/chatybot/profiles/coding.chatdsl", "/source load_vars.chatdsl"],
            see_also=["/script"]
        ))
        
        # Config command
        self.register_command(CommandHelp(
            name="/config",
            category="model",
            short_desc="Edit or reload chat configuration",
            usage="/config <edit|reload>",
            long_desc="Manage chat_config.toml from the REPL. Supported subcommands:\n"
                      "  edit   - Launch the interactive curses config editor (reloads model data on save)\n"
                      "  reload - Reload chat_config.toml model data into RAM",
            examples=[
                "/config edit",
                "/config reload"
            ],
            see_also=["/model", "/listmodels", "/profile"]
        ))

        # Profile command
        self.register_command(CommandHelp(
            name="/profile",
            category="script",
            short_desc="Manage chat session profiles dynamically",
            usage="/profile [list|use|clone|delete|export|import|show|edit] [args...]",
            long_desc="Manage session profiles and their configurations. Supported subcommands:\n"
                      "  list                 - List all available profiles and their descriptions\n"
                      "  use <name>           - Apply/execute the specified profile script\n"
                      "  clone <src> <dst>    - Copy an existing profile to a new name\n"
                      "  delete <name>        - Delete a profile after confirmation\n"
                      "  export <name> <file> - Export a profile script to a file path\n"
                      "  import <file>        - Import a profile script from a file path\n"
                      "  show <name>          - Display the script contents of a profile\n"
                      "  edit [name]          - Launch the interactive curses profile editor",
            examples=[
                "/profile list",
                "/profile use coding",
                "/profile edit coding",
                "/profile clone general development",
                "/profile delete test_profile"
            ],
            see_also=["/source", "/script"]
        ))
        
        # Database commands
        db_commands = [
            ("setdb", "Create or select a TinyDB database", "/setdb <dbname>", "Use 'Null' to deactivate", ["/setdb mydb", "/setdb Null"]),
            ("dblist", "List all TinyDB databases", "/dblist", "", []),
            ("searchdb", "Search all docs in current database", "/searchdb <query>", "", ["/searchdb python"]),
            ("dblog", "Log last completion to database", "/dblog [thinking]", "Add 'thinking' to also persist extracted reasoning text and token count", ["/dblog", "/dblog thinking"]),
            ("dbprint", "Print database report or summary table", "/dbprint [table|summ] [id|range] [export <filename>]", "Display full detailed report or compact summary table, with optional ID/range filtering and file export", ["/dbprint", "/dbprint table", "/dbprint 1-10", "/dbprint table 1-10 export summary.txt"]),
        ]
        
        for cmd, desc, usage, long_desc, examples in db_commands:
            self.register_command(CommandHelp(
                name=f"/{cmd}",
                category="database",
                short_desc=desc,
                usage=usage,
                long_desc=long_desc,
                examples=examples
            ))
        
        # Semantic reranking commands
        self.register_command(CommandHelp(
            name="/documents",
            category="database",
            short_desc="Set the document source for semantic reranking",
            usage='/documents db=<name> | var=<name> | var=file | filebank=<1-5> | dir="<path>"',
            long_desc="Configure the active document corpus source used by /rerank. Can point to a TinyDB database, script variable, live chat history, file buffer, file bank (1-5), or directory.",
            examples=[
                "/documents db=research",
                "/documents var=CHAT_HISTORY",
                "/documents var=file",
                "/documents filebank=1",
                '/documents dir="./notes"'
            ],
            see_also=["/rerank", "/setdb"]
        ))
        
        self.register_command(CommandHelp(
            name="/rerank",
            category="database",
            short_desc="Execute semantic search and reranking on configured documents",
            usage='/rerank "<query>" [top_k=<n>] [model=<name>] [var=<varname>]',
            long_desc="Perform semantic search and cross-encoder reranking over the active document source set via /documents. Supports top_k filtering and saving ranked results to a script variable.",
            examples=[
                '/rerank "memory management in linux"',
                '/rerank "error handling" top_k=5',
                '/rerank "performance tuning" top_k=3 var=best_chunks'
            ],
            see_also=["/documents"]
        ))
        
        # Variable commands
        self.register_command(CommandHelp(
            name="/loadvar",
            category="variable",
            short_desc="Load search buffer or docs into a variable",
            usage="/loadvar <varname> [ALL|id|range]",
            long_desc="Load content into a variable. Can load search buffer, all docs, a specific doc ID, or a range of docs.",
            examples=["/loadvar results ALL", "/loadvar doc1 5", "/loadvar pages 1-5"]
        ))
        
        self.register_command(CommandHelp(
            name="/savevar",
            category="variable",
            short_desc="Save a variable's contents to a file",
            usage="/savevar <varname> <filename>",
            long_desc="Save the contents of a script variable to a file.",
            examples=["/savevar output results.txt"]
        ))
        
        self.register_command(CommandHelp(
            name="/setvar",
            category="variable",
            short_desc="Set a script variable",
            usage="/setvar <varname> <value> [withthink|raw|nothink]",
            long_desc="Set a script variable to a string value. Surrounding quotes and leading '=' are automatically stripped. To have quotes inside quotes, alternate single and double quotes instead of escaping with '\\' (which is forbidden to prevent script parsing errors). This is for text only, not image data. Thinking tags (think, thought, thinking) are automatically stripped from the stored value by default, matching /dblog and /save. Append 'withthink' (or 'raw') to preserve thinking tags, or 'nothink' (or 'clean') to explicitly strip them.",
            examples=[
                "/setvar name John",
                "/setvar count = 42",
                "/setvar quote_var 'This is an \"inner\" quote'",
                "/setvar raw_resp {LAST_COMPLETION} withthink"
            ]
        ))

        self.register_command(CommandHelp(
            name="/calc",
            category="variable",
            short_desc="Evaluate mathematical expressions using mathparse",
            usage="/calc \"<expression>\" [var_name]",
            long_desc="Parses and evaluates a math expression using mathparse. Results are saved to a protected script variable 'CALC' by default, or to a custom variable if specified.",
            examples=[
                "/calc \"Add one to ${test1}\"",
                "/calc \"2 + 10\" test1",
                "/calc \"fifty times two\""
            ]
        ))

        self.register_command(CommandHelp(
            name="/str_search",
            category="variable",
            short_desc="Search for substring patterns in a text variable",
            usage="/str_search \"<pattern>\" <text_var> [flags] [var_name]",
            long_desc="Searches for a substring pattern within a text variable. Supports case-sensitive and case-insensitive matching. "
                      "Flags: c=count (default), m=match positions, i=case-insensitive. "
                      "Results are saved to a protected script variable 'STR_SEARCH' by default, or to a custom variable if specified.",
            examples=[
                '/str_search "error" ${LOG}',
                '/str_search "error" ${LOG} i',
                '/str_search "error" ${LOG} ic my_count',
                '/str_search "error" ${LOG} m',
                '/str_search "TODO" ${CODE} i matches',
            ]
        ))
        
        self.register_command(CommandHelp(
            name="/ask",
            category="interact",
            short_desc="Prompt user for input (skipped if stdin is not a TTY)",
            usage='/ask [yesno|choice] "<question>" [opt1 opt2 ...] [-> VARNAME]',
            long_desc="Interactively prompt the user for yes/no, multiple-choice, or free-text input. "
                      "The answer is always saved to the protected script variable 'ASK_RESULT' and optionally "
                      "to a user-specified variable via '-> VARNAME'. "
                      "Silently skipped (with a notice) only when stdin is not a TTY (pipes, background runs, CI runners). "
                      "In scripts attached to a TTY, the user is interactively prompted.",
            examples=[
                '/ask "Continue?"',
                '/ask "Continue?" -> CONTINUE',
                '/ask yesno "Overwrite existing file?" -> OVERWRITE',
                '/ask choice "Select model:" gpt-4 claude gemini -> MODEL',
            ],
            see_also=["/setvar", "/echo"]
        ))
        
        self.register_command(CommandHelp(
            name="/mem",
            category="debug",
            short_desc="Show size of buffers and variables",
            usage="/mem [detail|debug]",
            long_desc="Display memory usage information including buffer sizes, LAST_RESPONSE, and script variable counts.\n\nModes:\n  /mem - Show summary of buffer and variable sizes\n  /mem detail - Show detailed breakdown of all memory elements including file banks, image banks, tool context, session info, and chat history\n  /mem debug - Show memory summary with additional technical metadata and debugging information",
            examples=["/mem", "/mem detail", "/mem debug"]
        ))
        
        self.register_command(CommandHelp(
            name="/dump",
            category="debug",
            short_desc="Print content of buffers or variables",
            usage="/dump [varname|all]",
            long_desc="Print the contents of buffers or script variables. Use 'all' to dump everything. Supports LAST_RESPONSE.",
            examples=["/dump filebank1", "/dump all", "/dump LAST_RESPONSE"]
        ))
        
        # Search command
        self.register_command(CommandHelp(
            name="!",
            category="history",
            short_desc="Search command history",
            usage="! <search_term>",
            long_desc="Search command history and select from the last 5 matches. The selected command will be executed.",
            examples=["! file", "! model"]
        ))
        
        # Quit command
        self.register_command(CommandHelp(
            name="/quit",
            category="system",
            short_desc="Exit the program",
            usage="/quit",
            long_desc="Exit ChatyBot.",
            examples=["/quit", "/exit"],
            aliases=["/exit"]
        ))
        
        # Documentation command
        self.register_command(CommandHelp(
            name="/docs",
            category="system",
            short_desc="List, view, search, or load bundled documentation, guides, and cookbook examples",
            usage="/docs [filename|search <terms...>|cookbook|path] [page=N|line=N] [or|and] [limit=N] [var=<varname>]",
            long_desc="List, display, search, or load bundled documentation guides, specs, and ChatDSL cookbook recipes.\n\n"
                      "In interactive REPL mode, opens a full-screen syntax-highlighted pager (less/pydoc with ANSI color styling).\n"
                      "In script context (/script, /source), documents are rendered in incremental readable pages (40 lines/page).\n"
                      "Use 'search <terms...>' to search all docs with Grep engine logic (supports AND/OR and snippets).\n"
                      "Use 'var=<varname>' (or 'target=<varname>') to load document content or search results into a script variable.\n\n"
                      "Modes:\n"
                      "  /docs                      - List all available bundled guides and recipes\n"
                      "  /docs <filename>           - View document (REPL: highlighted pager; Script: chunked)\n"
                      "  /docs <filename> page=N    - View specific page chunk (in script mode)\n"
                      "  /docs <filename> line=N    - Center on a specific line (from search results)\n"
                      "  /docs <filename> var=<var> - Load document content into script_var $<var>\n"
                      "  /docs search <terms...>    - Search across documentation files with snippets\n"
                      "  /docs cookbook             - List all ChatDSL cookbook recipe files\n"
                      "  /docs path                 - Show filesystem path to documentation directory",
            examples=[
                "/docs",
                "/docs cookbook",
                "/docs search loop foreach",
                "/docs search automation or limit=10",
                "/docs search chatdsl var=results",
                "/docs chatdsl_guide.md",
                "/docs chatdsl_cookbook.md page=2",
                "/docs chatdsl_cookbook.md line=928",
                "/docs cookbook/01_1_first_automation.chatdsl",
                "/docs cookbook/01_1_first_automation.chatdsl var=my_template",
                "/docs path",
            ],
            aliases=["/doc"]
        ))
        
        # Shell execution and tool extraction commands
        self.register_command(CommandHelp(
            name="/run",
            category="scripting",
            short_desc="Execute a shell command",
            usage="/run <command>",
            long_desc="Execute a shell command and store the output in RUN_COMPLETION (stdout), RUN_ERROR (stderr), RUN_EXIT_CODE (return code). Also stores in LAST_COMPLETION for backward compatibility. Supports variable substitution with ${VAR} syntax.",
            examples=["/run echo hello", "/run df -h", "/run echo ${VAR}", "/echo ${RUN_COMPLETION}"],
            see_also=["/run_safe", "/run_unsafe"]
        ))
        
        self.register_command(CommandHelp(
            name="/run_safe",
            category="scripting",
            short_desc="Enable safe mode for /run commands",
            usage="/run_safe",
            long_desc="Enable safe mode (default). In safe mode, dangerous shell commands (like rm -rf, sudo, etc.) are blocked.",
            examples=["/run_safe", "/run safe"],
            see_also=["/run_unsafe", "/run"]
        ))
        
        self.register_command(CommandHelp(
            name="/run_unsafe",
            category="scripting",
            short_desc="Disable safe mode for /run commands",
            usage="/run_unsafe [askfirst]",
            long_desc="Disable safe mode. Dangerous shell commands will be executed without confirmation. If 'askfirst' is specified (/run_unsafe askfirst or /run unsafe askfirst), dangerous commands will prompt for user confirmation (y/N) before executing.",
            examples=["/run_unsafe", "/run_unsafe askfirst", "/run unsafe", "/run unsafe askfirst"],
            see_also=["/run_safe", "/run"]
        ))
        
        self.register_command(CommandHelp(
            name="/tool",
            category="scripting",
            short_desc="Manage tool mode and dispatch tool invocations",
            usage="/tool [on|off|list [detail] [pattern] [var=<name>]|enable <tool>|disable <tool>|scratch [on|off|clean|status]|append_mode [off|full|summary]|max_turns <int>|loop_guard [on|off|repeats <n>|window <n>]|rate_limit <seconds>|prompt [live_edit|edit_live|restore]|retry [edit|fix|run] [--continue]|continue [max_turns]|inject [file=<path>|<payload>]|loop [turns|max|max=val] [force]|auto [on|off]|history [<turn_id>|current] [csv [file.csv]] [var=<name>]|export csv <file.csv>|replay [<turn_id>] [at <N>|diff <A> <B>|step] [limit=<N>] [var=<name>]|<json_file.json>|<json_invocation>]",
            long_desc="Manage tool mode for LLM tool calling. When tool mode is on, tool definitions from tools_config.toml are available for the LLM to use. In-process tools (ask_user, session_search, session_get, get_context_metrics, search_skills, call_skill) are dispatched directly without subprocess overhead. The search_skills and call_skill tools allow the LLM to discover and load skills on-demand during the tool loop.\n\nSubcommands:\n  /tool on - Enable tool mode, inject tool definitions into context\n  /tool off - Disable tool mode\n  /tool list [detail] [pattern] [var=<name>] - List all tools, showing enabled/disabled status and description. Populates protected variable ${TOOL_LIST} and optional target variable\n  /tool enable <tool>|all - Enable a specific tool or all tools at runtime\n  /tool disable <tool>|all - Disable a specific tool or all tools at runtime\n  /tool scratch [on|off|clean|status] - Toggle or manage the dedicated temporary scratchpad area for disposable Python/Bash scripts\n  /tool append_mode [off|full|summary] - Configure how tool loop results are recorded into chat history (summary: compact redacted summary [default]; full: all intermediate turns; off: only final response)\n  /tool max_turns [count] - Set or show the default maximum turns for autonomous tool loops (e.g. when triggered via '/tool auto on')\n  /tool loop_guard [on|off|repeats <n>|window <n>] - Show or set the loop guard. When a tool call has returned the same result (repeats - 1) times within the last <window> calls, the next identical call is not executed and the model is told to change approach; if it asks again, the loop stops. The same call twice in one turn runs once. Defaults: on, repeats 3, window 8 (tools_config.toml [config])\n  /tool rate_limit [seconds] - Set or show rate limit delay (seconds) between LLM calls in tool loop\n  /tool prompt [live_edit|edit_live|restore] - Show prompts injected during tool operation, open editor to live-edit system instructions, or restore prompt overrides to tools_config.toml defaults\n  /tool retry [edit|fix|run] [--continue] - Post-turn tool rescue: extract or infer tool calls from LAST_COMPLETION, repair in $EDITOR with parameter schema hints and warnings, or interactively fix in terminal and dispatch. Use --continue to immediately resume agentic loop\n  /tool continue [max_turns] - Continue the agentic loop by handing the rescued tool execution result back to the LLM\n  /tool inject [file=<path>|<payload>] - Inject synthetic or malformed completion into LAST_COMPLETION and session history for offline tool rescue testing\n  /tool loop [turns|max|max=val] [force] - Start the autonomous agentic tool loop. Runs for the specified number of turns (default 25). Use 'max' or 'max=100' to set limits. Loop counts greater than 100 require the 'force' flag.\n  /tool auto [on|off] - Enable/disable auto execution of the tool loop upon detecting a tool call in any completion\n  /tool history [<turn_id>|current] [csv [file.csv]] [var=<name>] - List all agentic tool loops recorded in the active session, or show per-call details for a specific turn. Supports CSV export. Populates protected variable ${TOOL_HISTORY} and optional target variable.\n  /tool export csv <file.csv> - Export all agentic tool loop records across the active session to CSV\n  /tool replay [<turn_id>] [at <N>|diff <A> <B>|step] [limit=<N>] [var=<name>] - Time-travel agentic loop replay: reconstruct the context window the loop saw at each step and run truncation diagnostics. Populates protected variable ${TOOL_REPLAY} and optional target variable.\n  /tool <file.json> - Dispatch tool invocation from JSON file\n  /tool [json] - Dispatch a tool invocation directly (uses LAST_COMPLETION if no argument provided)",
            examples=["/tool on", "/tool off", "/tool list", "/tool list var=my_tools", "/tool auto on", "/tool scratch on", "/tool scratch status", "/tool scratch clean", "/tool append_mode summary", "/tool append_mode full", "/tool append_mode off", "/tool max_turns 75", "/tool loop_guard", "/tool loop_guard off", "/tool loop_guard repeats 4", "/tool rate_limit 3", "/tool enable list_directory", "/tool disable write_file", "/tool disable all", "/tool prompt", "/tool prompt live_edit", "/tool prompt restore", "/tool retry edit", "/tool retry fix", "/tool retry run", "/tool retry run --continue", "/tool continue", "/tool inject <invoke name=\"write_file\"><parameter name=\"path\">test.py</parameter></invoke>", "/tool inject file=crashes/malformed_turn.txt", "/tool loop", "/tool loop 50", "/tool history", "/tool history 3 var=loop_3", "/tool history current", "/tool history csv tools.csv", "/tool export csv tools.csv", "/tool replay", "/tool replay at 2 var=snap2", "/tool replay diff 1 3", "/tool replay step", "/tool replay limit=8000", '/tool {"tool": "list_directory", "arguments": {"path": "."}}'],
            see_also=["/run", "/continue"]
        ))

        self.register_command(CommandHelp(
            name="/continue",
            category="scripting",
            short_desc="Continue agentic loop with last rescued tool execution result",
            usage="/continue [max_turns]",
            long_desc="Hands the most recent rescued tool execution result (${TOOL_DISPATCH_RESULT} / ${LAST_TOOL_RESCUED}) back to the active model and resumes the multi-turn agentic tool loop.\n\nShorthand alias for '/tool continue'.",
            examples=["/continue", "/continue 10"],
            see_also=["/tool"]
        ))

        self.register_command(CommandHelp(
            name="/session",
            category="scripting",
            short_desc="Manage session history persistence, workspace metrics, merging, pruning, and exports",
            usage="/session [start <name>|new <name>|auto [on|off]|history [on|off]|stop|off|status|note <text>|save [name]|list [all|compressed|uncompressed|limit=N|range=start:end|model=M|var=<name>]|use <name>|show [-t]|export [csv] <file> [-t]|info|delete <name|id|--all>|merge <target> <s1> <s2>|compress [name|pattern|days|all]|uncompress [name|pattern|all]|prune [keep=N] [days=D] [size=M]|replay [<id>] [at <N>|diff <A> <B>|step] [limit=<N>] [var=<name>]|query <terms...> [or|and] [ids] [full] [since=D] [until=D] [range=D to D] [--scratch] [limit=N] [var=<name>]|get <id|name|active> [turn=N|all] [prompt|response|both|thinking] [var=<name>]]",
            long_desc="Manage session-based conversation persistence and workspace storage.\n\nSubcommands:\n  /session start <name> (or /session new <name>) - Clear active history and start a new named session\n  /session auto [on|off] - Toggle automatic session creation & turn saving\n  /session history [on|off] - Toggle in-memory chat history collection (disables tool loops when off)\n  /session stop / off - Pause session recording\n  /session status - Show active session details and file path\n  /session note <text> - Add/update annotation note (max 1024 chars, excluded from LLM context)\n  /session save [name] - Save or update active session custom name\n  /session list [all|compressed|uncompressed|limit=N|range=start:end|model=M|var=<name>] - List saved sessions with prompt slugs, notes, and turn counts (default: show 10 newest). Automatically populates protected variable ${SESSION_LIST} and optional target variable with session records\n  /session use <name|id> - Load an existing session from disk (automatically decompresses if compressed)\n  /session show [--thinking|-t] - Display formatted view of active session\n  /session export [csv] <file> [--thinking|-t] - Export session transcript to Markdown (.md) or structured data to CSV (.csv)\n  /session info / stats - Display workspace metrics (count, total size, oldest, newest, largest)\n  /session delete <name|id|--all> - Delete a specific session file or purge all sessions\n  /session merge <target> <s1> <s2> - Merge multiple sessions sequentially into a new session\n  /session compress [name|pattern|days|all] - Gzip compress session files by name, wildcard (e.g. mistral*), or age\n  /session uncompress [name|pattern|all] - Decompress gzip compressed session files by name, wildcard, or all\n  /session prune [keep=N] [days=D] [size=M] - Prune session files by count, age, or size quota\n  /session replay [<id>] [at <N>|diff <A> <B>|step] [limit=<N>] [var=<name>] - Replay and inspect context window history and truncation state (time-travel context replay). Automatically populates protected variable ${REPLAY} and optional target variable\n  /session query <terms...> [or|and] [ids] [full] [since=D] [until=D] [range=D to D] [--scratch] [limit=N] [var=<name>] - Search across active and saved session turns, notes, and scratchpad files with boolean logic and date filtering. 'ids' returns only session IDs; 'full' outputs unabbreviated turn content. Automatically populates protected variable ${SESSION_QUERY} and optional target variable\n  /session get <id|name|active> [turn=N|all] [prompt|response|both|thinking] [var=<name>] - Non-destructive read-only extraction of turn text from any session without switching sessions. Optionally saves extracted text to target variable",
            examples=["/session start refactor_parser", "/session new debug_tool", "/session list compressed", "/session list model=test_model var=my_sessions", "/session query auth jwt", "/session query bug ids var=hit_sids", "/session query error full since=yesterday", "/session get sess_1 turn=3 response var=code", "/session get active all var=transcript", "/session compress mistral*", "/session compress 7", "/session uncompress *dufu*", "/session uncompress all", "/session history off", "/session note benchmark run for v2.5", "/session info", "/session delete old_session", "/session merge combined_session s1 s2", "/session prune keep=10 days=30 size=50", "/session export summary.md -t", "/session export csv turns.csv", "/session replay", "/session replay at 3 var=snap3", "/session replay diff 2 3", "/session replay limit=16000"],
            see_also=["/save", "/logging"]
        ))

        self.register_command(CommandHelp(
            name="/replay",
            category="session",
            short_desc="Time-travel context replay: inspect the reconstructed context window at any turn",
            usage="/replay [<id>] [at <N> | diff <A> <B> | step] [limit=<N>] [var=<name>]",
            long_desc="Replay and inspect session context window history and truncation state. Reconstructs the exact message array sent to the model at each turn and runs verbose truncation diagnostics. Automatically populates protected variable ${REPLAY} and optional target variable.\n\nModes:\n  /replay - Summary timeline of all turns in the active session (Turn #, Uncut/Truncated tokens, Evicted count, Anchor warning)\n  /replay <id> - Summary timeline for session <id>\n  /replay [id] at <N> - Full reconstructed message dump at Turn N (anchors, evicted messages, token counts, previews)\n  /replay [id] diff <A> <B> - Compare Turn A vs Turn B (added messages, newly evicted, token delta)\n  /replay [id] step - Interactive turn-by-turn stepper (Enter=next, q=quit, show=full dump)\n  /replay ... limit=<N> - Override the context limit for any mode (e.g. test a 16k budget)\n  /replay ... var=<name> - Save replay snapshots or diff to custom variable\n\nDefaults to the active session when <id> is omitted. The system prompt is reconstructed from current config as an approximation. /replay is a shorthand alias for /session replay.",
            examples=["/replay", "/replay var=timeline", "/replay at 3 var=snap3", "/replay diff 2 3", "/replay step", "/replay limit=16000", "/replay my_session at 2"],
            see_also=["/session"]
        ))

        self.register_command(CommandHelp(
            name="/proc",
            category="scripting",
            short_desc="Execute a procedure defined with defproc",
            usage="/proc <name> [param1=\"val1\" param2=\"val2\"]",
            long_desc="Executes a named procedure defined via 'defproc' or loaded from a procedure script file (.chatdsl). Creates an isolated stack frame with Save/Restore local scoping for arguments and local variables.",
            examples=["/proc summarize_text text=\"${file_buffer}\"", "/proc generate_report topic=\"AI\""],
            see_also=["defproc", "local", "endproc"]
        ))

        self.register_command(CommandHelp(
            name="defproc",
            category="scripting",
            short_desc="Define a reusable procedure block",
            usage="defproc <name>(<param1>, <param2>, ...)\n  <commands>\nendproc",
            long_desc="Defines a procedure with parameter names. Can be invoked later with '/proc <name> param1=\"val\"'. Inside procedure definitions, 'local var = val' isolates local variables using virtual stack frame snapshotting.",
            examples=["defproc greet(name)\n  /echo Hello ${name}\nendproc"],
            see_also=["/proc", "endproc", "local"]
        ))

        self.register_command(CommandHelp(
            name="local",
            category="scripting",
            short_desc="Declare a local variable within a procedure",
            usage="local <name> = <value>",
            long_desc="Declares a local variable inside a procedure block. The original variable value before the procedure invocation will be snapshotted and automatically restored when the procedure exits.",
            examples=['local mode = "fast"', 'local temp_val = ${LAST_RESPONSE}'],
            see_also=["defproc", "endproc", "/proc"]
        ))

        self.register_command(CommandHelp(
            name="foreach",
            category="scripting",
            short_desc="Iterate over arrays, numeric ranges, or lines of text",
            usage="foreach <item_var> in <array_var | range(...) | lines(...)>\n  <commands>\nendfor",
            long_desc="Multiline loop construct. Iterates over elements of an array variable, a numeric generator 'range(start:end[:step])', or lines of text 'lines(text_var|filebank)'. Automatically snapshots and restores the loop variable state.",
            examples=[
                "foreach item in fruits\n  /echo Item: ${item}\nendfor",
                "foreach page in range(1:154)\n  /echo Page: ${page}\nendfor",
                "foreach line in lines({filebank1})\n  /echo Line: ${line}\nendfor"
            ],
            see_also=["endfor", "set"]
        ))

        # Topic page for ChatDSL flow control. '/help if' is a reasonable thing
        # to type even though 'if' is a construct and not a command, so the
        # flow-control keywords route here (see FLOW_CONTROL_KEYWORDS).
        self.register_command(CommandHelp(
            name="control-flow",
            category="scripting",
            short_desc="How script flow control works: if, foreach, defproc",
            usage="if <condition> then\n  <commands>\nelseif <condition> then\n  <commands>\nelse\n  <commands>\nendif",
            long_desc=(
                "Scripts run one line at a time, top to bottom. A line starting with '/' is a command. "
                "A line starting with a script keyword is flow control. Anything else is prompt text "
                "sent to the model.\n\n"
                "Conditionals: 'if $n > 3 then' opens a block that 'endif' closes, with 'elseif' and "
                "'else' in between. A one-line form puts the command after 'then': "
                "'if $n > 3 then /echo big else /echo small'. 'then' is required, 'elseif' must open a "
                "block, and a condition must name a script variable -- a line that does not is treated "
                "as prompt text.\n\n"
                "Loops: 'foreach item in items' ... 'endfor'. The iterable is an array variable, "
                "range(1:10), or lines($text). 'break' leaves the loop.\n\n"
                "Procedures: 'defproc name(a, b)' ... 'endproc', called with /proc name. 'local' "
                "restores a variable when the procedure exits; 'set' changes it permanently. "
                "'wait N' pauses for N seconds.\n\n"
                "Full reference: /docs chatdsl_control_flow.md"
            ),
            examples=[
                "if $score >= 8 then\n  /echo strong\nelse\n  /echo weak\nendif",
                "if $mode == fast then /echo quick else /echo careful",
                "foreach line in lines(${file_buffer})\n  /echo ${line}\nendfor",
                "defproc greet(name)\n  /echo Hello ${name}\nendproc",
            ],
            see_also=["foreach", "defproc", "local", "/script"]
        ))

        self.register_command(CommandHelp(
            name="/decide",
            category="decision",
            short_desc="Evaluate content with a structured decision model (TypeSafe Jev)",
            usage='/decide "<state>" <choice|score|noul> "<instructions>" [, options="key:desc,..."] [, levels="lvl0,lvl1,..."] [, scale="min:max"] [, threshold=<float>] [, var=<name>] [, model=<alias>]',
            long_desc=(
                "Evaluates content against a typed question using a TypeSafe Jev or OpenRouter "
                "decisions model. Three question types are supported:\n"
                "  choice - picks one option from a set (returns the selected option)\n"
                "  score  - rates content on a spectrum (returns a numeric score)\n"
                "  noul   - yes/no question (returns true/false)\n\n"
                "Calibration unpacking: confidence and per-option probabilities are flattened "
                "into dedicated script variables so ChatDSL scripts can gate actions on "
                "uncertainty without JSON traversal.\n\n"
                "Global registers: DECIDE (result or FALLBACK), DECIDE_CONF (confidence), "
                "DECIDE_PROB (winning probability), DECIDE_FULL (raw API payload).\n\n"
                "Per-var registers (when var=<name>): <name>, <name>_choice, <name>_conf, "
                "<name>_confidence, <name>_prob, <name>_prob_<option>.\n\n"
                "If threshold is set and confidence falls below it, the primary variable "
                "resolves to \"FALLBACK\" for deterministic error-handling. Variable "
                "substitution applies to the state argument, so $VAR and ${VAR} are resolved "
                "before evaluation."
            ),
            examples=[
                '/decide "$ticket" choice "Which team?" options="billing:Payments,technical:Bugs,sales:Pricing" threshold=0.70 var=team',
                '/decide "$bug_report" score "How severe?" scale="1:5" var=severity',
                '/decide "$message" noul "Is this urgent?" var=urgency',
            ],
            parameters={
                "state": 'Content to evaluate (quoted string, supports $VAR substitution)',
                "choice|score|noul": "Question type",
                "instructions": "The question to evaluate (quoted string)",
                'options=': 'For choice: comma-separated key:description pairs, e.g. options="billing:Payments,technical:Bugs"',
                'levels=': 'For score: comma-separated ordered level descriptions, e.g. levels="Low,Medium,High"',
                'scale=': 'For score: integer range as "min:max", e.g. scale="1:5" (alternative to levels=)',
                'threshold=': 'Minimum confidence floor (0.0-1.0); if confidence < threshold, result becomes "FALLBACK"',
                'var=': "Optional variable name to store the scalar answer and flattened metrics",
                'model=': "Optional model alias to use (defaults to first type=decision model in config)",
            },
            see_also=["/model", "/setvar", "/rerank"]
        ))

        self.register_command(CommandHelp(
            name="/skill",
            category="skills",
            short_desc="Manage the skills database",
            usage="/skill <list|show|create|edit|delete|enable|disable|search|learn|apply|export|import|restore|on|off|debug|exit> ...",
            long_desc=(
                "Skills are reusable instructions stored in a dedicated TinyDB database. "
                "When a user prompt matches a skill's trigger phrases, the skill content is "
                "injected into the system prompt for that turn. Skills with tool_config "
                "metadata can also configure the agentic tool loop (enable/disable tools, "
                "set auto-loop and max_turns).\n\n"
                "The LLM can also discover and load skills on-demand during the tool loop "
                "via two in-process tools:\n"
                "  search_skills   Search skills by keyword (name, description, tags). Returns\n"
                "                  compact metadata only -- no instruction content.\n"
                "  call_skill      Load a skill's full instructions by name. Applies any\n"
                "                  tool_config silently and returns a tool_state summary.\n"
                "                  Cycle detection and a per-loop limit of 5 delegations\n"
                "                  prevent unbounded skill chaining.\n\n"
                "Subcommands:\n"
                "  list [enabled|all]       List skills\n"
                "  show <name>              Show full skill details\n"
                "  create                   Launch interactive creation wizard\n"
                "  edit <name>              Edit skill in $EDITOR (content, metadata, tool_config)\n"
                "  delete <name>            Delete a skill\n"
                "  enable <name>            Enable a skill (default for new skills)\n"
                "  disable <name>           Disable a skill (stays in DB, not triggered)\n"
                "  search <query>           Search by name, content, description, tags\n"
                "  learn [name]              Learn a skill from current session turns\n"
                "  apply <name>             Manually inject skill into next prompt\n"
                "  export <name> <file>     Export to SKILL.md format\n"
                "  import <file>            Import from SKILL.md file\n"
                "  restore                  Restore previous tool configuration\n"
                "  on                       Enable auto-triggering for this session\n"
                "  off                      Disable auto-triggering for this session\n"
                "  debug [on|off]           Show debug info or toggle trace logging\n"
                "  exit                     Release the active skill lock"
            ),
            examples=[
                "/skill list",
                "/skill show code-review",
                "/skill create",
                "/skill enable code-review",
                "/skill off",
                "/skill on",
                "/skill debug",
                "/skill debug on",
                "/skill exit",
                "/skill learn my-workflow",
                "/skill restore",
            ],
            see_also=["/tool", "/system", "/setdb"]
        ))

        self.register_command(CommandHelp(
            name="/batch",
            category="batch",
            short_desc="Asynchronous provider Batch API jobs (stage, seal, submit, poll)",
            usage="/batch <status|start|clone|prompt|add|items|ids|show|edit|remove|clear|dump|end|abort|run|check|results|retry|list|cancel|purge|remote> [name] [key=value ...]",
            long_desc=(
                "Batch API jobs: asynchronous bulk inference submitted to a provider "
                "Batch API (OpenRouter or Mistral) at a 50% discount "
                "off standard token rates. Supports both text prompts and multimodal vision (images) "
                "via image banks ({imagebankN}) or remote URLs (image=https://...).\n\n"
                "Jobs outlive the prompt cycle that creates "
                "them: stage items into a draft, seal with a security scan, submit, then "
                "poll and retrieve results. Storage lives under ~/.local/share/chatybot/batches/ "
                "(per-instance directories + global index.jsonl), fully decoupled from "
                "session history.\n\n"
                "Batch vs Script: /batch is for remote asynchronous queries executed on provider "
                "infrastructure. In contrast, /script executes local ChatDSL scripts on your machine; "
                "ChatDSL scripts can call /batch to automate staging, submission, and result retrieval "
                "(see Cookbook Recipe 14.11, 14.13).\n\n"
                "Model selection is idiomatic: /model <batch-alias> on its own line "
                "(models need 'batch = true' in chat_config.toml). While a batch model "
                "is selected, interactive chat is disabled - switch back with "
                "/model <chat-alias>.\n\n"
                "Lifecycle: start (draft) → add (items) → end (security scan + lock) → "
                "run (cost guard + submit) → check (poll + retrieve).\n\n"
                "Naming note: 'batch_api' refers to provider Batch APIs, unrelated to "
                "batch-n (the /rerank Batched Top-N pre-filter) or the 14.5 cookbook "
                "foreach batch processor."
            ),
            examples=[
                "/model gptoss_batch",
                '/batch prompt "Translate each poem into English."',
                "/batch start dufu_run",
                "/batch add filebank=1 split=lines",
                "/batch add id=chunwang var=special_poem",
                "/batch items",
                "/batch end",
                "/batch dump dufu_run",
                "/batch run dufu_run",
                "/batch check dufu_run wait=true",
                "/model mistral_1",
            ],
            parameters={
                "status": "Show the active batch draft (default with no subcommand)",
                "start <name>": "Open a new draft, or reopen a staged draft [model=<alias>] [temp=<float>] [max_tokens=<int>] [top_p=<float>] [clear=true]",
                "clone <src> <new>": 'Clone an existing batch into a new draft [prompt="..."] [model=<alias>] [temp=<float>] [force=true to replace an existing draft/staged batch of that name]',
                "prompt": 'Set the batch instruction: "inline text" | translate|summarize|classify | file=<path>',
                "add": "Append items: <text> | filebank=N [split=lines|paragraphs] | imagebank=N | {imagebankN} | image=<url> | var=NAME | file=PATH [id=<id>]",
                "items [name]": "List staged items with previews [limit=N] [range=start:end]",
                "ids [name]": "List item IDs; exports ${BATCH_ITEM_IDS} [var=<target>]",
                "show <id|name>": "Inspect one item by ID (input + retrieved completion); with only a batch name, shows the batch overview and its item IDs. The batch is found by the item ID itself when no name is given",
                "edit <id>": "In-place update: <text> | var=NAME | file=PATH",
                "remove <id>": "Remove an item from the open draft (alias: del)",
                "clear [name]": "Reset staged items to 0 (alias: reset)",
                "dump [name]": "Print the JSON request payload; binds ${BATCH_PAYLOAD} [var=<target>]",
                "end [name]": "Security-scan items, compile requests.json, check payload size against provider limits, lock manifest (staged)",
                "abort [name]": "Discard an open (never-submitted) staging session",
                "run [name]": "Estimate cost, verify budget, submit [force=true] [resubmit=true]",
                "check [name]": "Poll status / retrieve results [wait=true polls until terminal]; the summary, /batch status, and /batchlist surface empty completions (status 200, no content - providers count them as successes and never retry them)",
                "results [name]": "Print retrieved completions with pagination [detail]; exports ${BATCH_RESULTS} [limit=N] [range=start:end] [var=<target>]. Records are in staging (submission) order - providers return results in arbitrary completion order; always match by custom_id. With 'detail', shows template prompt, input text, and result together",
                "cancel <name>": "Cancel an in-flight batch [force=true for providers without a cancel endpoint (OpenRouter): marks it cancelled locally while the remote job still runs to completion]",
                "purge <name>": "Permanently delete a terminal batch and its files from disk and catalog (active batches must be cancelled first)",
                "retry <name>": "New batch from failed items (Phase 3)",
                "list": "Alias for /batchlist",
                "remote [provider|batch_name]": "List batch jobs on the provider account (org-wide; may include jobs not tracked locally)",
            },
            see_also=["/batchlist", "/model", "/filebank1", "/script"]
        ))

        self.register_command(CommandHelp(
            name="/batchlist",
            category="batch",
            short_desc="List batches from the global catalog",
            usage="/batchlist [all] [ids] [limit=N] [range=start:end] [model=<alias>] [status=<s>] [since=<Nd|Nh|Nm>] [here=true] [var=<varname>]",
            long_desc=(
                "Query the global batch catalog (~/.local/share/chatybot/batches/index.jsonl) with "
                "the same filter syntax as /session list. Every invocation exports "
                "${BATCH_LIST} (matched metadata records) and ${BATCH_IDS} (batch ID "
                "strings)."
            ),
            examples=[
                "/batchlist",
                "/batchlist all ids",
                "/batchlist status=completed since=7d",
                "/batchlist model=gptoss_batch var=recent_batches",
            ],
            parameters={
                "limit=N": "Number of records to display (default 10)",
                "all": "Remove the limit and show every batch",
                "ids": "Display only batch ID strings",
                "range=start:end": "Slice pagination across the catalog",
                "model=<alias>": "Filter by model alias or substring",
                "status=<s>": "Filter by lifecycle status (draft, staged, submitting, submitted, in_progress, completed, failed, submit_failed, cancelled, expired)",
                "since=<Nd|Nh|Nm>": "Time window filter (d days, h hours, m minutes)",
                "here=true": "Only batches launched from the current workspace",
                "var=<name>": "Export the matched records (or IDs with ids) to a script variable",
            },
            see_also=["/batch", "/session"]
        ))

    def register_command(self, cmd_help: CommandHelp) -> None:
        """Register a command with the help system."""
        self.commands[cmd_help.name] = cmd_help
        if cmd_help.category not in self.categories:
            self.categories[cmd_help.category] = []
        if cmd_help.name not in self.categories[cmd_help.category]:
            self.categories[cmd_help.category].append(cmd_help.name)
    
    def get_all_commands(self) -> list[CommandHelp]:
        """Get all registered commands sorted alphabetically."""
        return sorted(self.commands.values(), key=lambda c: c.name)
    
    def get_command(self, name: str) -> CommandHelp | None:
        """Get help for a specific command, checking exact name then aliases."""
        if name in self.commands:
            return self.commands[name]
        norm = name.lower()
        for cmd in self.commands.values():
            if any(a.lower() == norm for a in cmd.aliases):
                return cmd
        return None
    
    def filter_commands(self, keyword: str) -> list[CommandHelp]:
        """Filter commands by keyword."""
        keyword_lower = keyword.lower()
        return [cmd for cmd in self.commands.values() if cmd.matches_keyword(keyword_lower)]
    
    def format_command_list(self, commands: list[CommandHelp], i18n: Any | None = None) -> str:
        """Format a list of commands for display."""
        if not commands:
            msg = "No commands found."
            if i18n:
                msg = i18n.get_help_string("headers", "no_commands", msg)
            return msg
        
        lines = []
        # Group by category for better organization
        categorized: dict[str, list[CommandHelp]] = {}
        for cmd in commands:
            if cmd.category not in categorized:
                categorized[cmd.category] = []
            categorized[cmd.category].append(cmd)
        
        for category in sorted(categorized.keys()):
            category_commands = sorted(categorized[category], key=lambda c: c.name)
            display_category = category
            if i18n:
                display_category = i18n.get_help_string("categories", category, category)
            
            lines.append(f"\n{display_category.upper()}:")
            for cmd in category_commands:
                display_name = cmd.name
                display_desc = cmd.short_desc
                if i18n:
                    aliases = i18n.catalog.get(i18n.locale, {}).get("aliases", {})
                    for loc, canonical in aliases.items():
                        if canonical == cmd.name:
                            display_name = loc
                            break
                    cmd_info = i18n.get_help_string("commands", cmd.name, {})
                    if isinstance(cmd_info, dict):
                        display_desc = cmd_info.get("short_desc", cmd.short_desc)
                
                lines.append(f"  {display_name} - {display_desc}")
        
        return "\n".join(lines)
    
    def format_command_detail(self, cmd_help: CommandHelp, i18n: Any | None = None) -> str:
        """Format detailed help for a single command."""
        lines = []
        
        lbl_category = "Category"
        lbl_usage = "Usage"
        lbl_parameters = "Parameters"
        lbl_examples = "Examples"
        lbl_aliases = "Aliases"
        lbl_see_also = "See also"
        
        display_name = cmd_help.name
        display_category = cmd_help.category
        display_short = cmd_help.short_desc
        display_long = cmd_help.long_desc
        display_usage = cmd_help.usage
        
        if i18n:
            lbl_category = i18n.get_help_string("headers", "category", lbl_category)
            lbl_usage = i18n.get_help_string("headers", "usage", lbl_usage)
            lbl_parameters = i18n.get_help_string("headers", "parameters", lbl_parameters)
            lbl_examples = i18n.get_help_string("headers", "examples", lbl_examples)
            lbl_aliases = i18n.get_help_string("headers", "aliases", lbl_aliases)
            lbl_see_also = i18n.get_help_string("headers", "see_also", lbl_see_also)
            
            aliases = i18n.catalog.get(i18n.locale, {}).get("aliases", {})
            for loc, canonical in aliases.items():
                if canonical == cmd_help.name:
                    display_name = loc
                    break
            
            display_category = i18n.get_help_string("categories", cmd_help.category, cmd_help.category)
            
            cmd_info = i18n.get_help_string("commands", cmd_help.name, {})
            if isinstance(cmd_info, dict):
                display_short = cmd_info.get("short_desc", cmd_help.short_desc)
                localized_long = cmd_info.get("long_desc")
                if (
                    localized_long
                    and localized_long != cmd_help.long_desc
                    and getattr(i18n, "locale", "en") != "en"
                ):
                    # Bilingual display: keep the canonical English text and
                    # append the localized translation beneath it.
                    display_long = f"{cmd_help.long_desc}\n\n{localized_long}"
            
            for loc, canonical in aliases.items():
                if canonical in display_usage:
                    display_usage = display_usage.replace(canonical, loc)
        
        lines.append(f"\n{display_name}")
        lines.append("=" * len(display_name))
        
        if display_category:
            lines.append(f"{lbl_category}: {display_category}")
        
        if display_usage:
            lines.append(f"{lbl_usage}: {display_usage}")
        
        if display_short:
            lines.append(f"\n{display_short}")
        
        if display_long:
            lines.append(f"\n{display_long}")
        
        if cmd_help.parameters:
            lines.append(f"\n{lbl_parameters}:")
            for param, desc in cmd_help.parameters.items():
                display_param_desc = desc
                if i18n:
                    cmd_info = i18n.get_help_string("commands", cmd_help.name, {})
                    if isinstance(cmd_info, dict):
                        display_param_desc = cmd_info.get("parameters", {}).get(param, desc)
                lines.append(f"  {param} - {display_param_desc}")
        
        if cmd_help.examples:
            lines.append(f"\n{lbl_examples}:")
            for example in cmd_help.examples:
                display_example = example
                if i18n:
                    aliases = i18n.catalog.get(i18n.locale, {}).get("aliases", {})
                    for loc, canonical in aliases.items():
                        if canonical in display_example:
                            display_example = display_example.replace(canonical, loc)
                lines.append(f"  {display_example}")
        
        if cmd_help.aliases:
            display_aliases = cmd_help.aliases
            if i18n:
                aliases_map = i18n.catalog.get(i18n.locale, {}).get("aliases", {})
                translated_aliases = []
                for alias in cmd_help.aliases:
                    found = False
                    for loc, canonical in aliases_map.items():
                        if canonical == alias:
                            translated_aliases.append(loc)
                            found = True
                            break
                    if not found:
                        translated_aliases.append(alias)
                display_aliases = translated_aliases
            lines.append(f"\n{lbl_aliases}: {', '.join(display_aliases)}")
        
        if cmd_help.see_also:
            display_see_also = cmd_help.see_also
            if i18n:
                aliases_map = i18n.catalog.get(i18n.locale, {}).get("aliases", {})
                translated_see_also = []
                for item in cmd_help.see_also:
                    found = False
                    for loc, canonical in aliases_map.items():
                        if canonical == item:
                            translated_see_also.append(loc)
                            found = True
                            break
                    if not found:
                        translated_see_also.append(item)
                display_see_also = translated_see_also
            lines.append(f"\n{lbl_see_also}: {', '.join(display_see_also)}")
        
        return "\n".join(lines)
    
    def get_help_text(self, query: str | None = None, i18n: Any | None = None) -> str:
        """
         Get help text based on query.
        
         Args:
             query: None for full help, a command name for specific help, or a keyword for filtering
             i18n: LocalizationManager instance for translating output
        
         Returns:
             Formatted help text
        """
        # i18n=None is not a "no localization" mode -- it is normalized to the
        # shared English catalog so that there is exactly one code path.
        # Previously the None case skipped alias resolution and localized
        # output entirely, which meant tests (and the __main__ demo at the
        # bottom of this module) exercised a branch the interactive REPL can
        # never reach: chatybot_app always passes self.i18n. Keyword-search
        # bugs hid in that gap, passing in the suite and failing in the app.
        if i18n is None:
            i18n = _default_i18n()

        # Remember what the user actually typed. `query` is rewritten below
        # into slash-prefixed canonical form for registry lookup, but keyword
        # filtering and the "no commands found" message must speak the user's
        # language, not the registry's. Filtering on the rewritten form made
        # every bare keyword miss, because no command name contains "/history".
        raw_query = query or ""

        # Flow-control keywords are constructs, not commands, so the registry
        # has nothing to look up for '/help if'. Route them to the control-flow
        # topic page instead -- unless the keyword already has a dedicated page
        # of its own (foreach, local, defproc do), which is more specific and
        # therefore wins.
        keyword = raw_query.strip().lstrip("/").lower()
        if keyword and keyword not in FLOW_CONTROL_KEYWORDS:
            # A localized keyword has to resolve too: a zh user types
            # '/help 如果'. resolve_command only knows the aliases catalog, so
            # ask the reverse map, which merges keywords with aliases across
            # every locale (如果 -> if, si -> if, 循环 -> foreach).
            canonical = i18n.get_reverse_aliases().get(keyword)
            if canonical:
                keyword = canonical.lstrip("/").lower()

        if keyword in FLOW_CONTROL_KEYWORDS:
            # Use the construct's own page when it has one, otherwise the topic
            # page. Pointing query at the canonical English keyword is what lets
            # '/help 循环' find the 'foreach' entry instead of matching nothing.
            query = keyword if self.get_command(keyword) else FLOW_CONTROL_TOPIC

        if query is not None:
            norm = query.lower()
            if not norm.startswith("/"):
                alias_with_slash = i18n.resolve_command("/" + norm)
                if alias_with_slash.startswith("/"):
                    query = alias_with_slash
            else:
                query = i18n.resolve_command(norm)

        if query is None:
            return self.format_command_list(self.get_all_commands(), i18n=i18n)
        
        cmd = self.get_command(query)
        if cmd:
            return self.format_command_detail(cmd, i18n=i18n)

        if query.startswith('/'):
            query_without_slash = query.lstrip('/')
            cmd = self.get_command(f"/{query_without_slash}") or self.get_command(query_without_slash)
            if cmd:
                return self.format_command_detail(cmd, i18n=i18n)
            else:
                filtered = self.filter_commands(raw_query)
                if not filtered:
                    msg = "No commands found matching '{query}'. Try /help for all commands."
                    if i18n:
                        msg = i18n.get_help_string("headers", "no_commands", msg)
                    return msg.format(query=raw_query)
                return self.format_command_list(filtered, i18n=i18n)
        
        filtered = self.filter_commands(raw_query)
        if not filtered:
            msg = "No commands found matching '{query}'. Try /help for all commands."
            if i18n:
                msg = i18n.get_help_string("headers", "no_commands", msg)
            return msg.format(query=raw_query)
        
        return self.format_command_list(filtered, i18n=i18n)


# Global help system instance
_help_system = None


def get_help_system() -> HelpSystem:
    """Get the global help system instance."""
    global _help_system
    if _help_system is None:
        _help_system = HelpSystem()
    return _help_system


def reset_help_system() -> None:
    """Reset the global help system instance."""
    global _help_system
    _help_system = HelpSystem()


# Shared English manager used when get_help_text is called without an i18n.
# Built once and cached because LocalizationManager._load_catalog re-reads and
# re-parses translations.json (~308 KB, ~1.1 ms) on every construction, and
# /help is answered on a keystroke. The import is lazy so this module keeps its
# stdlib-only import surface.
_i18n_en = None


def _default_i18n() -> Any:
    """Return the cached English manager used for i18n=None calls."""
    global _i18n_en
    if _i18n_en is None:
        from .localization import LocalizationManager

        _i18n_en = LocalizationManager("en")
    return _i18n_en


if __name__ == "__main__":
    # Test the help system
    help_sys = get_help_system()
    
    print("Testing /help system:")
    print("\n--- All commands ---")
    print(help_sys.get_help_text())
    
    print("\n--- Filter by 'file' ---")
    print(help_sys.get_help_text("file"))
    
    print("\n--- Specific command '/file' ---")
    print(help_sys.get_help_text("/file"))
