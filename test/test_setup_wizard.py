#!/usr/bin/env python3
"""
Unit tests for the first-run setup wizard
"""

import os
from pathlib import Path

import pytest

from src.chatybot import setup_wizard
from src.chatybot.setup_keys import KEYS

KEY_ENV_VARS = [var_name for var_name, _display, _status, _url in KEYS]


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Isolate HOME, the working directory, and every known API key var."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var_name in KEY_ENV_VARS:
        monkeypatch.setenv(var_name, "")
    monkeypatch.chdir(tmp_path)
    return home


def _config_home(home: Path) -> Path:
    return home / ".config" / "chatybot"


def test_seeds_config_and_profiles(fake_home, capsys):
    exit_code = setup_wizard.main(["--yes"])

    config_home = _config_home(fake_home)
    assert (config_home / "chat_config.toml").is_file()
    assert (config_home / "tools_config.toml").is_file()
    profiles = sorted((config_home / "profiles").glob("*.chatdsl"))
    assert profiles, "bundled profile presets were not seeded"
    assert exit_code == 1, "no API key is configured, so setup must not report success"
    assert "Setup could not find any API keys." in capsys.readouterr().out


def test_yes_mode_never_prompts(fake_home, monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("--yes must not prompt for input")

    monkeypatch.setattr("builtins.input", _boom)
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")

    assert setup_wizard.main(["--yes"]) == 0


def test_succeeds_when_key_already_present(fake_home, monkeypatch, capsys):
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")

    assert setup_wizard.main([]) == 0
    assert "1 API key(s) ready" in capsys.readouterr().out


def test_runs_key_wizard_when_no_key(fake_home, monkeypatch, capsys):
    env_path = _config_home(fake_home) / ".env"

    def fake_setup_keys():
        env_path.parent.mkdir(parents=True, exist_ok=True)
        env_path.write_text('MISTRAL_API_KEY="sk-from-wizard"\n', encoding="utf-8")

    monkeypatch.setattr("src.chatybot.setup_keys.main", fake_setup_keys)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")

    assert setup_wizard.main([]) == 0
    assert "1 API key(s) ready" in capsys.readouterr().out
    assert env_path.is_file()


def test_key_wizard_offloading_to_shell_profile_is_not_an_error(fake_home, monkeypatch, capsys):
    monkeypatch.setattr("src.chatybot.setup_keys.main", lambda: None)
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")

    assert setup_wizard.main([]) == 0
    assert "restart your terminal" in capsys.readouterr().out


def test_jev_wizard_is_opt_in(fake_home, monkeypatch):
    calls = []
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")
    monkeypatch.setattr("builtins.input", lambda *_a, **_k: "")
    monkeypatch.setattr("src.chatybot.setup_jev.main", lambda: calls.append("jev") or 0)

    assert setup_wizard.main([]) == 0
    assert calls == []

    assert setup_wizard.main(["--yes", "--with-jev"]) == 0
    assert calls == ["jev"]


def test_idempotent_on_second_run(fake_home, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")

    assert setup_wizard.main(["--yes"]) == 0
    config_path = _config_home(fake_home) / "chat_config.toml"
    first = config_path.read_text(encoding="utf-8")

    assert setup_wizard.main(["--yes"]) == 0
    assert config_path.read_text(encoding="utf-8") == first


def test_custom_config_path(fake_home, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")
    target = fake_home / "custom" / "my_config.toml"

    assert setup_wizard.main(["--yes", "-c", str(target)]) == 0
    assert target.is_file()


def test_profile_dir_override(fake_home, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")
    target = fake_home / "my_profiles"

    assert setup_wizard.main(["--yes", "--profile-dir", str(target)]) == 0
    assert sorted(target.glob("*.chatdsl"))


def test_extra_arguments_are_reported_not_fatal(fake_home, monkeypatch, capsys):
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")

    assert setup_wizard.main(["--yes", "--bogus"]) == 0
    assert "Ignoring unrecognized arguments: --bogus" in capsys.readouterr().out


def test_local_env_beats_global_env(fake_home):
    config_home = _config_home(fake_home)
    config_home.mkdir(parents=True, exist_ok=True)
    (config_home / ".env").write_text('MISTRAL_API_KEY="global-value"\n', encoding="utf-8")
    (Path.cwd() / ".env").write_text('MISTRAL_API_KEY="local-value"\n', encoding="utf-8")

    assert setup_wizard.configured_keys()["MISTRAL_API_KEY"] == "local-value"


def test_configured_keys_does_not_mutate_environment(fake_home):
    config_home = _config_home(fake_home)
    config_home.mkdir(parents=True, exist_ok=True)
    (config_home / ".env").write_text('MISTRAL_API_KEY="sk-from-file"\n', encoding="utf-8")

    assert setup_wizard.configured_keys()["MISTRAL_API_KEY"] == "sk-from-file"
    assert not os.environ.get("MISTRAL_API_KEY")


def test_profile_dir_resolved_after_tools_config_is_seeded(fake_home, monkeypatch):
    seen = {}
    original = setup_wizard.profile_dir_from_config

    def spy():
        seen["tools_config_exists"] = (_config_home(fake_home) / "tools_config.toml").is_file()
        return original()

    monkeypatch.setenv("MISTRAL_API_KEY", "sk-test-key")
    monkeypatch.setattr(setup_wizard, "profile_dir_from_config", spy)

    assert setup_wizard.main(["--yes"]) == 0
    assert seen["tools_config_exists"] is True, (
        "profile_dir must be resolved after seed_configs writes tools_config.toml, "
        "otherwise a fresh install silently uses the hardcoded fallback"
    )


def test_does_not_depend_on_chatybot_app():
    source = Path(setup_wizard.__file__).read_text(encoding="utf-8")
    assert "chatybot_app" not in source, (
        "setup_wizard must stay importable without ChatybotApp so it can repair "
        "broken configuration"
    )
