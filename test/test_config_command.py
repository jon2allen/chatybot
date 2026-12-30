import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from chatybot.chatybot_app import ChatybotApp
from chatybot.commands.context import CommandContext
from chatybot.commands.models import cmd_config


def _make_ctx(app):
    return CommandContext(
        app=app,
        buffer_manager=MagicMock(),
        config_manager=app.config_manager,
        i18n=MagicMock(),
        session_store=MagicMock(),
    )


def test_config_edit_reloads_when_file_modified(tmp_path, capsys):
    cfg_file = tmp_path / "chat_config.toml"
    cfg_file.write_text("[models.m1]\nname = 'm1'\n", encoding="utf-8")

    app = MagicMock()
    app.script_context = False
    app.config_manager = SimpleNamespace(
        config_path=str(cfg_file),
        config={"models": {"m1": {}, "m2": {}}},
        active_model_alias="m1",
    )
    app.reload_config = AsyncMock()

    def fake_tui(config_path=None):
        assert config_path == str(cfg_file)
        new_mtime = os.path.getmtime(cfg_file) + 5.0
        os.utime(cfg_file, (new_mtime, new_mtime))
        return 0

    ctx = _make_ctx(app)
    with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("chatybot.config_tui.main", side_effect=fake_tui) as mock_tui:
        asyncio.run(cmd_config(ctx, ["/config", "edit"], "/config edit"))

    mock_tui.assert_called_once_with(config_path=str(cfg_file))
    app.reload_config.assert_awaited_once()
    out = capsys.readouterr().out
    assert "reloaded 2 models" in out


def test_config_edit_skips_reload_when_unchanged(tmp_path, capsys):
    cfg_file = tmp_path / "chat_config.toml"
    cfg_file.write_text("[models.m1]\nname = 'm1'\n", encoding="utf-8")

    app = MagicMock()
    app.script_context = False
    app.config_manager = SimpleNamespace(
        config_path=str(cfg_file),
        config={"models": {"m1": {}}},
        active_model_alias="m1",
    )
    app.reload_config = AsyncMock()

    ctx = _make_ctx(app)
    with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("chatybot.config_tui.main", return_value=0):
        asyncio.run(cmd_config(ctx, ["/config", "edit"], "/config edit"))

    app.reload_config.assert_not_awaited()
    out = capsys.readouterr().out
    assert "No configuration changes saved" in out


def test_config_reload_command(capsys):
    app = MagicMock()
    app.script_context = False
    app.config_manager = SimpleNamespace(
        config={"models": {"m1": {}}},
        active_model_alias="m1",
    )
    app.reload_config = AsyncMock()

    ctx = _make_ctx(app)
    asyncio.run(cmd_config(ctx, ["/config", "reload"], "/config reload"))

    app.reload_config.assert_awaited_once()
    out = capsys.readouterr().out
    assert "Reloaded 1 models into RAM" in out


def test_reload_config_preserves_active_model_and_clears_clients(tmp_path):
    cfg_file = tmp_path / "chat_config.toml"
    cfg_file.write_text(
        '[default]\nmodel = "alpha"\n\n'
        '[models.alpha]\nprovider = "openai"\nname = "gpt-4o-mini"\n'
        'base_url = "https://api.openai.com/v1"\napi_key_env = "OPENAI_API_KEY"\n\n'
        '[models.beta]\nprovider = "openai"\nname = "gpt-4o"\n'
        'base_url = "https://api.openai.com/v1"\napi_key_env = "OPENAI_API_KEY"\n',
        encoding="utf-8",
    )

    app = ChatybotApp(config_path=str(cfg_file), no_tools=True)
    app.config_manager.load_config()
    app.config_manager.active_model_alias = "beta"

    fake_client = MagicMock()
    fake_client.close = AsyncMock()
    app._openai_clients = {"beta": fake_client}

    asyncio.run(app.reload_config())

    assert app.config_manager.active_model_alias == "beta"
    fake_client.close.assert_awaited_once()
    assert app._openai_clients == {}
    assert app.matcher.pattern.fullmatch("config")


def test_config_edit_blocked_in_script_context(capsys):
    app = MagicMock()
    app.script_context = True
    app.config_manager = SimpleNamespace(config_path=None, config={"models": {}}, active_model_alias="m1")
    app.reload_config = AsyncMock()

    ctx = _make_ctx(app)
    with patch("chatybot.config_tui.main") as mock_tui:
        asyncio.run(cmd_config(ctx, ["/config", "edit"], "/config edit"))

    mock_tui.assert_not_called()
    assert "requires an interactive REPL terminal" in capsys.readouterr().out


def test_config_edit_blocked_when_non_tty(capsys):
    app = MagicMock()
    app.script_context = False
    app.config_manager = SimpleNamespace(config_path=None, config={"models": {}}, active_model_alias="m1")
    app.reload_config = AsyncMock()

    ctx = _make_ctx(app)
    with patch("sys.stdin.isatty", return_value=False), patch("chatybot.config_tui.main") as mock_tui:
        asyncio.run(cmd_config(ctx, ["/config", "edit"], "/config edit"))

    mock_tui.assert_not_called()
    assert "requires an interactive REPL terminal" in capsys.readouterr().out


def test_config_reload_allowed_in_script_context(capsys):
    app = MagicMock()
    app.script_context = True
    app.config_manager = SimpleNamespace(config={"models": {"m1": {}}}, active_model_alias="m1")
    app.reload_config = AsyncMock()

    ctx = _make_ctx(app)
    asyncio.run(cmd_config(ctx, ["/config", "reload"], "/config reload"))

    app.reload_config.assert_awaited_once()
    assert "Reloaded 1 models into RAM" in capsys.readouterr().out
