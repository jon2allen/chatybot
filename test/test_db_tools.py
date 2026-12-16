#!/usr/bin/env python3
"""
Unit tests for TinyDB database tools (db_search, db_list).
"""

import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import pytest

from src.chatybot import chatydb
from src.chatybot.tinydb1.corpus_manager import CorpusManager
from src.chatybot.tools.db_tools import db_get, db_list, db_search, db_summary


def _cleanup_db(tmp_path: str) -> None:
    if getattr(chatydb, "_manager", None) is not None:
        try:
            chatydb._manager.db.close()
        except Exception:
            pass
        chatydb._manager = None
    if os.path.exists(tmp_path):
        os.unlink(tmp_path)


class TestDbSearch:
    """Test suite for db_search tool"""

    @pytest.fixture(autouse=True)
    def setup_cleanup(self):
        """Reset chatydb global state before and after tests"""
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None
        os.environ.pop("CHATYBOT_ACTIVE_DB", None)
        yield
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None
        os.environ.pop("CHATYBOT_ACTIVE_DB", None)

    def _create_test_db(self, tmp_path):
        """Create a test database with known items"""
        manager = CorpusManager(tmp_path)
        manager.add_item("doc", "Pasta Recipe", "Carbonara with guanciale", {"cuisine": "italian"})
        manager.add_item("doc", "Beef Recipe", "Wellington with mushrooms", {"cuisine": "british"})
        manager.add_item("chat", "last_chat", "What is the weather today?", {"model": "gpt-4"})
        manager.close()
        return tmp_path

    def test_search_by_content(self):
        """Search matches content field"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("carbonara")
            assert result["total_matches"] == 1
            assert result["results"][0]["name"] == "Pasta Recipe"
        finally:
            _cleanup_db(tmp_path)

    def test_search_by_name(self):
        """Search matches name field"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("beef")
            assert result["total_matches"] == 1
            assert result["results"][0]["name"] == "Beef Recipe"
        finally:
            _cleanup_db(tmp_path)

    def test_search_by_metadata(self):
        """Search matches metadata values"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("italian")
            assert result["total_matches"] == 1
            assert result["results"][0]["name"] == "Pasta Recipe"
        finally:
            _cleanup_db(tmp_path)

    def test_search_wildcard_lists_all(self):
        """Wildcard query returns all items"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("*")
            assert result["total_matches"] == 3
        finally:
            _cleanup_db(tmp_path)

    def test_search_default_omitted_query(self):
        """Omitting query defaults to wildcard and returns all items"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search()
            assert result["total_matches"] == 3
        finally:
            _cleanup_db(tmp_path)

    def test_search_active_db_env_fallback(self):
        """Active db resolves via CHATYBOT_ACTIVE_DB env var"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            db_name = os.path.splitext(os.path.basename(tmp_path))[0]
            with (
                patch.dict(os.environ, {"CHATYBOT_ACTIVE_DB": db_name}),
                patch.object(chatydb, "_ensure_db_path", return_value=tmp_path),
                patch.object(chatydb, "_get_db_path", return_value=tmp_path),
            ):
                result = db_search()
                assert result["total_matches"] == 3
        finally:
            _cleanup_db(tmp_path)

    def test_search_no_matches(self):
        """Search with no matches returns empty results"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("sushi")
            assert result["total_matches"] == 0
            assert result["results"] == []
        finally:
            _cleanup_db(tmp_path)

    def test_search_no_database(self):
        """Search without an active database returns error"""
        result = db_search("anything")
        assert "error" in result

    def test_search_limit(self):
        """Limit parameter caps results"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("*", limit=2)
            assert result["total_matches"] == 3
            assert result["returned"] == 2
            assert len(result["results"]) == 2
        finally:
            _cleanup_db(tmp_path)

    def test_search_content_preview_truncated(self):
        """Content preview is truncated to 500 chars"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            long_content = "A" * 1000
            manager.add_item("doc", "Long Doc", long_content, {})
            manager.close()
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("long")
            assert result["results"][0]["content_length"] == 1000
            assert len(result["results"][0]["content_preview"]) == 500
        finally:
            _cleanup_db(tmp_path)

    def test_search_case_insensitive(self):
        """Search is case-insensitive"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("PASTA")
            assert result["total_matches"] == 1
        finally:
            _cleanup_db(tmp_path)

    def test_search_full_content(self):
        """full_content=True returns full content instead of preview"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            long_content = "B" * 1000
            manager.add_item("doc", "Full Doc", long_content, {})
            manager.close()
            chatydb._manager = CorpusManager(tmp_path)

            result = db_search("Full", full_content=True)
            assert "content" in result["results"][0]
            assert "content_preview" not in result["results"][0]
            assert result["results"][0]["content"] == long_content
            assert result["results"][0]["content_length"] == 1000
        finally:
            _cleanup_db(tmp_path)


class TestDbGet:
    """Test suite for db_get tool"""

    @pytest.fixture(autouse=True)
    def setup_cleanup(self):
        """Reset chatydb global state before and after tests"""
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None
        os.environ.pop("CHATYBOT_ACTIVE_DB", None)
        yield
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None
        os.environ.pop("CHATYBOT_ACTIVE_DB", None)

    def test_db_get_success(self):
        """db_get successfully retrieves item by doc_id"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            doc_id = manager.add_item("doc", "Sample Item", "This is the full text.", {"author": "Alice"})
            manager.close()
            chatydb._manager = CorpusManager(tmp_path)

            result = db_get(doc_id)
            assert result["id"] == doc_id
            assert result["name"] == "Sample Item"
            assert result["type"] == "doc"
            assert result["content"] == "This is the full text."
            assert result["content_length"] == len("This is the full text.")
            assert result["metadata"]["author"] == "Alice"
        finally:
            _cleanup_db(tmp_path)

    def test_db_get_active_db_env_fallback(self):
        """db_get uses CHATYBOT_ACTIVE_DB env var when db_name is omitted"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            doc_id = manager.add_item("doc", "Item X", "Full content X", {})
            manager.close()
            db_name = os.path.splitext(os.path.basename(tmp_path))[0]

            with (
                patch.dict(os.environ, {"CHATYBOT_ACTIVE_DB": db_name}),
                patch.object(chatydb, "_ensure_db_path", return_value=tmp_path),
                patch.object(chatydb, "_get_db_path", return_value=tmp_path),
            ):
                result = db_get(doc_id)
                assert result["id"] == doc_id
                assert result["content"] == "Full content X"
        finally:
            _cleanup_db(tmp_path)

    def test_db_get_not_found(self):
        """db_get returns error when item_id doesn't exist"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            manager.add_item("doc", "Item 1", "Content 1", {})
            manager.close()
            chatydb._manager = CorpusManager(tmp_path)

            result = db_get(9999)
            assert "error" in result
            assert "9999 not found" in result["error"]
        finally:
            _cleanup_db(tmp_path)

    def test_db_get_invalid_id(self):
        """db_get returns error for non-integer id"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            manager = CorpusManager(tmp_path)
            manager.close()
            chatydb._manager = CorpusManager(tmp_path)

            result = db_get("not_an_id")
            assert "error" in result
            assert "Must be an integer" in result["error"]
        finally:
            _cleanup_db(tmp_path)

    def test_db_get_no_database(self):
        """db_get returns error when no database selected"""
        result = db_get(1)
        assert "error" in result
        assert "No database selected" in result["error"]


class TestDbList:
    """Test suite for db_list tool"""

    @pytest.fixture(autouse=True)
    def setup_cleanup(self):
        """Save and restore the real db directory"""
        original_db_dir = os.path.expanduser("~/.local/share/chatybot/db")
        yield
        # No cleanup needed - we mock os.path.exists and os.listdir

    def test_db_list_no_directory(self):
        """Returns empty list when db directory does not exist"""
        with patch("os.path.exists", return_value=False):
            result = db_list()
        assert result["databases"] == []
        assert "message" in result

    def test_db_list_with_databases(self):
        """Lists databases with entry counts and sizes"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # db_list does: base_dir = expanduser("~/.local/share/chatybot")
            #              db_dir = os.path.join(base_dir, "db")
            # So patch expanduser to return tmpdir, and put files in tmpdir/db/
            db_dir = os.path.join(tmpdir, "db")
            os.makedirs(db_dir)

            db1 = os.path.join(db_dir, "recipes.json")
            with open(db1, "w") as f:
                json.dump({"items": {"1": {"type": "doc"}, "2": {"type": "doc"}}}, f)

            db2 = os.path.join(db_dir, "notes.json")
            with open(db2, "w") as f:
                json.dump({"items": {"1": {"type": "chat"}}}, f)

            # Also create a non-json file that should be ignored
            with open(os.path.join(db_dir, "readme.txt"), "w") as f:
                f.write("ignore me")

            with patch("os.path.expanduser", return_value=tmpdir):
                result = db_list()

            names = [d["name"] for d in result["databases"]]
            assert "recipes" in names
            assert "notes" in names
            assert "readme" not in names

            recipes = [d for d in result["databases"] if d["name"] == "recipes"][0]
            assert recipes["entries"] == 2
            assert recipes["size_kb"] > 0


class TestDbSummary:
    """Test suite for db_summary tool"""

    @pytest.fixture(autouse=True)
    def setup_cleanup(self):
        """Reset chatydb global state before and after tests"""
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None
        yield
        chatydb.SEARCHBUFFER.clear()
        chatydb._manager = None
        chatydb._db_path = None
        chatydb._active_db_name = None

    def _create_test_db(self, tmp_path):
        """Create a test database with known items and thinking metadata"""
        manager = CorpusManager(tmp_path)
        manager.add_item("chat", "chat1", "<think>scratch</think>Answer 1", {"prompt": "Prompt 1", "model_alias": "m1"})
        manager.add_item("chat", "chat2", "Answer 2", {"prompt": "Prompt 2", "model_alias": "m2", "thinking_content": "reason", "thinking_tokens": 120})
        manager.add_item("chat", "chat3", "Answer 3", {"prompt": "Prompt 3", "model_alias": "m3"})
        manager.close()
        return tmp_path

    def test_db_summary_table_format(self):
        """db_summary returns formatted ASCII table by default"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            output = db_summary()
            assert "DATABASE SUMMARY TABLE:" in output
            assert "Prompt 1" in output
            assert "Prompt 2" in output
            assert "Prompt 3" in output
            assert "in content" in output
            assert "metadata" in output
            assert "stripped" in output
            assert "120" in output
        finally:
            _cleanup_db(tmp_path)

    def test_db_summary_json_format(self):
        """db_summary returns structured JSON when format='json'"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            res = db_summary(format="json")
            assert res["total_matched"] == 3
            assert len(res["items"]) == 3
            assert res["items"][0]["prompt"].startswith("Prompt 1")
            assert res["items"][0]["thinking"] == "in content"
            assert res["items"][1]["thinking"] == "metadata"
            assert res["items"][1]["thinking_tokens"] == 120
            assert res["items"][2]["thinking"] == "stripped"
        finally:
            _cleanup_db(tmp_path)

    def test_db_summary_range_filtering(self):
        """db_summary filters items by start-end range"""
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            self._create_test_db(tmp_path)
            chatydb._manager = CorpusManager(tmp_path)

            res = db_summary(item_range="1-2", format="json")
            assert res["total_matched"] == 2
            assert [it["id"] for it in res["items"]] == [1, 2]

            res_single = db_summary(item_range="3", format="json")
            assert res_single["total_matched"] == 1
            assert res_single["items"][0]["id"] == 3
        finally:
            _cleanup_db(tmp_path)

    def test_db_tools_suppress_stdout_noise(self, tmp_path, monkeypatch, capsys):
        """Test that set_db(quiet=True) and model tools do not print 'Database set to' to stdout."""
        def mock_ensure_db_path(name):
            return str(tmp_path / f"{name}.json")

        monkeypatch.setattr(chatydb, "_ensure_db_path", mock_ensure_db_path)

        db_file = tmp_path / "quietdb.json"
        self._create_test_db(str(db_file))

        # 1. Direct set_db with quiet=True
        chatydb.set_db("quietdb", quiet=True)
        out1 = capsys.readouterr().out
        assert "Database set to" not in out1

        # 2. db_search with db_name
        chatydb._manager = None
        db_search(query="*", db_name="quietdb")
        out2 = capsys.readouterr().out
        assert "Database set to" not in out2

        # 3. db_get with db_name
        chatydb._manager = None
        db_get(item_id=1, db_name="quietdb")
        out3 = capsys.readouterr().out
        assert "Database set to" not in out3

        # 4. db_summary with db_name
        chatydb._manager = None
        db_summary(db_name="quietdb", format="json")
        out4 = capsys.readouterr().out
        assert "Database set to" not in out4

    def test_dispatcher_db_search_returns_native_json_object(self, tmp_path):
        """Test that dispatcher output produces a native JSON object in 'result', not an escaped string."""
        import subprocess
        import sys

        fake_home = tmp_path / "home"
        db_dir = fake_home / ".local" / "share" / "chatybot" / "db"
        db_dir.mkdir(parents=True)
        db_file = db_dir / "dispatchdb.json"
        self._create_test_db(str(db_file))

        config_file = tmp_path / "tools_config.toml"
        config_file.write_text("""
[tools.db_search]
enabled = true
module = "chatybot.tools.db_tools"
function = "db_search"
[tools.db_search.parameters.query]
type = "string"
optional = true
[tools.db_search.parameters.db_name]
type = "string"
optional = true
""")

        payload_file = tmp_path / "invocation.json"
        payload_file.write_text(json.dumps({
            "tool": "db_search",
            "arguments": {"query": "*", "db_name": "dispatchdb"}
        }))

        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        env["USERPROFILE"] = str(fake_home)

        dispatcher = Path(__file__).resolve().parents[1] / "src" / "chatybot" / "dispatcher.py"
        proc = subprocess.run(
            [sys.executable, str(dispatcher), str(payload_file), "--config", str(config_file)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0
        envelope = json.loads(proc.stdout)
        assert envelope["status"] == "success"
        # The result field MUST be a native dict, not a serialized JSON string
        assert isinstance(envelope["result"], dict)
        assert "results" in envelope["result"]
        assert envelope["result"]["total_matches"] == 3

    def test_db_tools_preserve_active_session_db(self, tmp_path, monkeypatch):
        """Test that calling db_search, db_get, and db_summary with db_name does not alter active session DB."""
        def mock_ensure_db_path(name):
            return str(tmp_path / f"{name}.json")

        monkeypatch.setattr(chatydb, "_ensure_db_path", mock_ensure_db_path)
        monkeypatch.setattr(chatydb, "_get_db_path", mock_ensure_db_path)

        # Create two databases: active_user_db and model_target_db
        db_user = tmp_path / "userdb.json"
        db_target = tmp_path / "targetdb.json"
        self._create_test_db(str(db_user))
        self._create_test_db(str(db_target))

        # Set userdb as the active session database
        chatydb.set_db("userdb", quiet=True)
        assert chatydb._active_db_name == "userdb"
        assert os.environ.get("CHATYBOT_ACTIVE_DB") == "userdb"

        # 1. db_search targeting targetdb
        res_search = db_search(query="*", db_name="targetdb")
        assert res_search["total_matches"] == 3
        assert chatydb._active_db_name == "userdb"
        assert os.environ.get("CHATYBOT_ACTIVE_DB") == "userdb"

        # 2. db_get targeting targetdb
        res_get = db_get(item_id=1, db_name="targetdb")
        assert res_get["id"] == 1
        assert chatydb._active_db_name == "userdb"
        assert os.environ.get("CHATYBOT_ACTIVE_DB") == "userdb"

        # 3. db_summary targeting targetdb
        res_summary = db_summary(db_name="targetdb", format="json")
        assert res_summary["total_matched"] == 3
        assert chatydb._active_db_name == "userdb"
        assert os.environ.get("CHATYBOT_ACTIVE_DB") == "userdb"

    def test_db_tools_nonexistent_db_returns_error_without_creating_file(self, tmp_path, monkeypatch):
        """Test that passing a nonexistent db_name returns an error and does not create an empty file."""
        def mock_ensure_db_path(name):
            return str(tmp_path / f"{name}.json")

        monkeypatch.setattr(chatydb, "_ensure_db_path", mock_ensure_db_path)
        monkeypatch.setattr(chatydb, "_get_db_path", mock_ensure_db_path)

        ghost_file = tmp_path / "recipies.json"
        assert not ghost_file.exists()

        # 1. db_search with nonexistent db_name
        res_search = db_search(query="dumplings", db_name="recipies")
        assert "error" in res_search
        assert "Database 'recipies' not found" in res_search["error"]
        assert not ghost_file.exists()

        # 2. db_get with nonexistent db_name
        res_get = db_get(item_id=1, db_name="recipies")
        assert "error" in res_get
        assert "Database 'recipies' not found" in res_get["error"]
        assert not ghost_file.exists()

        # 3. db_summary with nonexistent db_name
        res_summary = db_summary(db_name="recipies", format="json")
        assert "error" in res_summary
        assert "Database 'recipies' not found" in res_summary["error"]
        assert not ghost_file.exists()

    def test_db_tools_corrupted_database_returns_clean_error(self, tmp_path, monkeypatch):
        """Test that attempting to query a corrupted JSON database returns a clean structured error."""
        def mock_ensure_db_path(name):
            return str(tmp_path / f"{name}.json")

        monkeypatch.setattr(chatydb, "_ensure_db_path", mock_ensure_db_path)
        monkeypatch.setattr(chatydb, "_get_db_path", mock_ensure_db_path)

        corrupt_file = tmp_path / "corruptdb.json"
        corrupt_file.write_text("{ this is not valid json")

        res = db_search(query="*", db_name="corruptdb")
        assert "error" in res
        assert "Failed to open database 'corruptdb'" in res["error"]

    def test_get_db_path_does_not_create_directory(self, tmp_path, monkeypatch):
        """Test that _get_db_path does not invoke os.makedirs or create directories."""
        fake_home = tmp_path / "fake_home"
        monkeypatch.setattr(os.path, "expanduser", lambda path: str(fake_home / path.lstrip("~/")))
        expected_db_file = fake_home / ".local" / "share" / "chatybot" / "db" / "somedb.json"
        
        path = chatydb._get_db_path("somedb")
        assert path == str(expected_db_file)
        # Directory must not have been created as a side-effect
        assert not expected_db_file.parent.exists()

    def test_db_tools_missing_active_db_env_returns_error_without_creating_file(self, tmp_path, monkeypatch):
        """Test that CHATYBOT_ACTIVE_DB pointing to a nonexistent DB returns an error without auto-creating it."""
        def mock_db_path(name):
            return str(tmp_path / f"{name}.json")

        monkeypatch.setattr(chatydb, "_ensure_db_path", mock_db_path)
        monkeypatch.setattr(chatydb, "_get_db_path", mock_db_path)
        monkeypatch.setattr(chatydb, "_manager", None)
        monkeypatch.setattr(chatydb, "_active_db_name", None)

        missing_active = "nonexistent_active"
        target_file = tmp_path / f"{missing_active}.json"
        assert not target_file.exists()

        with patch.dict(os.environ, {"CHATYBOT_ACTIVE_DB": missing_active}):
            res = db_search(query="*")
            assert "error" in res
            assert f"Active database '{missing_active}' not found" in res["error"]
            assert not target_file.exists()





