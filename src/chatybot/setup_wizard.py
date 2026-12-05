#!/usr/bin/env python3
"""
Chatybot First-Run Setup Wizard
Provisions a fresh install: user configuration, profiles, API keys, and
optionally the Jev security policy engine.

A pip install cannot run code after unpacking the wheel, so this wizard is the
documented second step of a fresh install. It is reachable both as the
standalone ``chatybot-setup`` command and as ``chatybot --setup``.

Deliberately avoids importing ChatybotApp: the wizard has to keep working when
the configuration it is meant to repair is missing or malformed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

DEFAULT_CONFIG_PATH = "~/.config/chatybot/chat_config.toml"
DEFAULT_TOOLS_CONFIG_PATH = "~/.config/chatybot/tools_config.toml"
DEFAULT_ENV_PATH = "~/.config/chatybot/.env"
DEFAULT_PROFILE_DIR = "~/.config/chatybot/profiles"

PACKAGE_DIR = Path(__file__).resolve().parent


def _ask(prompt: str, default: bool = False) -> bool:
    """Ask a yes/no question, falling back to `default` on EOF or interrupt."""
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{prompt} {suffix}: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


def _read_env_file(path: Path) -> dict[str, str]:
    """Parse an env file into a dict without writing to os.environ."""
    from .env_utils import parse_env_line

    values: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                pair = parse_env_line(line)
                if pair:
                    values[pair[0]] = pair[1]
    except (OSError, UnicodeDecodeError):
        return {}
    return values


def configured_keys() -> dict[str, str]:
    """Return API key environment variables that currently resolve to a value.

    Precedence is the process environment, then the project-local ``./.env``,
    then the global ``~/.config/chatybot/.env`` - the same order
    ``env_utils.load_project_env_files`` applies at startup. Files are parsed
    without writing to os.environ, so this stays a pure check.
    """
    from .setup_keys import KEYS

    global_env = Path(DEFAULT_ENV_PATH).expanduser()
    local_env = Path.cwd() / ".env"

    file_values: dict[str, str] = {}
    if global_env.is_file():
        file_values.update(_read_env_file(global_env))
    if local_env.is_file() and local_env.resolve() != global_env.resolve():
        file_values.update(_read_env_file(local_env))

    found: dict[str, str] = {}
    for var_name, _display, _status, _url in KEYS:
        value = os.environ.get(var_name) or file_values.get(var_name)
        if value:
            found[var_name] = value
    return found


def profile_dir_from_config() -> Path:
    """Resolve the profile directory from tools_config.toml, with a default."""
    from .config_sync import load_toml

    configured = None
    try:
        tools_cfg = load_toml(str(Path(DEFAULT_TOOLS_CONFIG_PATH).expanduser()))
        section = tools_cfg.get("config") or {}
        configured = section.get("profile_dir")
    except Exception:
        configured = None
    return Path(configured or DEFAULT_PROFILE_DIR).expanduser()


def seed_configs(config_path: Path) -> None:
    """Seed the user chat and tools configuration from the packaged defaults.

    Uses the same non-destructive sync as startup: a missing file is copied,
    an existing file only gains keys that the package added since.
    """
    from .config_sync import sync_toml_file

    sync_toml_file(
        str(PACKAGE_DIR / "chat_config.toml"),
        str(config_path),
        "chat_config.toml",
    )
    sync_toml_file(
        str(PACKAGE_DIR / "tools_config.toml"),
        str(Path(DEFAULT_TOOLS_CONFIG_PATH).expanduser()),
        "tools_config.toml",
    )


def seed_profiles(profile_dir: Path) -> int:
    """Copy bundled preset profiles and return the number available."""
    from .profile_manager import ProfileManager

    try:
        manager = ProfileManager(str(profile_dir))
        manager.seed_presets()
        return len(manager.list_profiles())
    except Exception as exc:
        print(f"  Warning: could not seed profile presets: {exc}")
        return 0


def main(argv: list[str] | None = None) -> int:
    """Run the first-run setup wizard. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="chatybot-setup",
        description=(
            "Provision a fresh Chatybot install: configuration, profiles, "
            "API keys, and optional security policy."
        ),
    )
    parser.add_argument(
        "-c", "--config",
        default=None,
        help=f"chat_config.toml to seed (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--profile-dir",
        default=None,
        help=f"Profile directory to seed (default: {DEFAULT_PROFILE_DIR})",
    )
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Non-interactive: seed files and verify a key is present, never prompt",
    )
    parser.add_argument(
        "--with-jev",
        action="store_true",
        help="Also run the interactive Jev security policy wizard",
    )
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        print(f"Ignoring unrecognized arguments: {' '.join(unknown)}")

    config_path = (
        Path(args.config).expanduser().resolve()
        if args.config
        else Path(DEFAULT_CONFIG_PATH).expanduser()
    )
    print("======================================================")
    print("             Chatybot First-Run Setup                 ")
    print("======================================================")

    print("\n[1/3] Seeding configuration and profiles...")
    seed_configs(config_path)
    # Resolve after seeding: a fresh install has no tools_config.toml until
    # seed_configs writes it, and resolving early silently falls back.
    profile_dir = (
        Path(args.profile_dir).expanduser()
        if args.profile_dir
        else profile_dir_from_config()
    )
    profile_count = seed_profiles(profile_dir)
    print(f"  Config:   {config_path}")
    print(f"  Profiles: {profile_dir}  ({profile_count} available)")

    print("\n[2/3] Checking API keys...")
    existing = configured_keys()
    ran_key_wizard = False
    if existing:
        names = ", ".join(sorted(existing))
        print(f"  Found {len(existing)} configured key(s): {names}")
        if not args.yes:
            print("  Update them later with 'chatybot --setup-keys'.")
    elif args.yes:
        print("  No API keys found in the environment or .env files.")
    else:
        from .setup_keys import main as setup_keys_main
        setup_keys_main()
        ran_key_wizard = True

    print("\n[3/3] Security policy...")
    if args.with_jev:
        from .setup_jev import main as setup_jev_main
        setup_jev_main()
    elif args.yes:
        print("  Skipped. Run 'chatybot --setup-jev' to configure it.")
    elif _ask("  Configure the Jev security policy engine now?", default=False):
        from .setup_jev import main as setup_jev_main
        setup_jev_main()
    else:
        print("  Skipped. Run 'chatybot --setup-jev' when you need it.")

    # Re-check after the wizard: its shell-profile and print-only options
    # configure a key without ever writing .env.
    resolved = configured_keys()
    print("\n======================================================")
    if resolved:
        print(f"Setup complete. {len(resolved)} API key(s) ready.")
    elif ran_key_wizard:
        print("Setup complete, but no key was detected in the environment or .env.")
        print("If you saved keys to a shell profile, restart your terminal.")
    else:
        print("Setup could not find any API keys.")
        print("Run 'chatybot-setup' interactively, or export one of:")
        print("  MISTRAL_API_KEY, OPENAI_API_KEY, OPENROUTER_API_KEY, ...")
        print("======================================================")
        return 1

    print(f"  Config: {config_path}")
    cfg_flag = f" --config {config_path}" if args.config else ""
    print(f"  Next:   chatybot{cfg_flag}          start chatting")
    print(f"          chatybot-config{cfg_flag}   choose models")
    print("======================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())
