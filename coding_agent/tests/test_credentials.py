from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from coding_agent.config.credentials import (
    global_env_path,
    load_provider_env,
    save_provider_key,
    save_provider_settings,
    upsert_dotenv,
    workspace_env_path,
)


def test_upsert_dotenv_creates_and_updates_keys(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    upsert_dotenv(path, {"OPENAI_API_KEY": "first"})
    upsert_dotenv(path, {"ANTHROPIC_API_KEY": "second"})
    upsert_dotenv(path, {"OPENAI_API_KEY": "replaced"})

    text = path.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=replaced" in text
    assert "ANTHROPIC_API_KEY=second" in text
    assert text.count("OPENAI_API_KEY=") == 1
    assert "# Symphony provider credentials" in text


def test_upsert_dotenv_preserves_comments_and_quotes_values(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# keep me\nFOO=bar\nexport BAZ=qux\n", encoding="utf-8")
    upsert_dotenv(path, {"FOO": "a value", "NEW": "ok"})

    text = path.read_text(encoding="utf-8")
    assert text.startswith("# keep me")
    assert 'FOO="a value"' in text
    assert "export BAZ=qux" in text
    assert "NEW=ok" in text


def test_upsert_dotenv_sets_owner_only_mode(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    upsert_dotenv(path, {"OPENAI_API_KEY": "secret"})
    if os.name != "posix":
        pytest.skip("mode bits are POSIX-only")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    upsert_dotenv(path, {"OPENAI_API_KEY": "updated"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_provider_key_writes_global_env_and_process_env(tmp_path: Path) -> None:
    spec = save_provider_key("anthropic", "  sk-ant-test  ")
    assert spec.id == "anthropic"
    env_path = global_env_path()
    assert env_path == (Path.home() / ".symphony" / ".env").resolve()
    assert "ANTHROPIC_API_KEY=sk-ant-test" in env_path.read_text(encoding="utf-8")
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert not workspace_env_path(tmp_path).exists()
    if os.name == "posix":
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600


def test_save_provider_key_rejects_empty_key(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot be empty"):
        save_provider_key("openai", "   ")
    assert not global_env_path().exists()
    assert not workspace_env_path(tmp_path).exists()


def test_save_provider_settings_writes_ollama_default_base_url(tmp_path: Path) -> None:
    spec = save_provider_settings("ollama")
    assert spec.id == "ollama"
    env_path = global_env_path()
    assert "OLLAMA_BASE_URL=http://localhost:11434/v1" in env_path.read_text(encoding="utf-8")
    assert os.environ["OLLAMA_BASE_URL"] == "http://localhost:11434/v1"
    assert not workspace_env_path(tmp_path).exists()


def test_save_provider_settings_requires_local_base_url(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="base URL cannot be empty"):
        save_provider_settings("local")
    spec = save_provider_settings("local", base_url="http://127.0.0.1:1234/v1")
    assert spec.id == "local"
    assert "LOCAL_BASE_URL=http://127.0.0.1:1234/v1" in global_env_path().read_text(
        encoding="utf-8"
    )


def test_load_provider_env_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    global_path = global_env_path()
    global_path.parent.mkdir(parents=True, exist_ok=True)
    global_path.write_text(
        "OPENAI_API_KEY=from-global\n"
        "ANTHROPIC_API_KEY=from-global\n"
        "GEMINI_API_KEY=from-global\n",
        encoding="utf-8",
    )
    workspace_env_path(workspace).write_text(
        "OPENAI_API_KEY=from-workspace\nANTHROPIC_API_KEY=from-workspace\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "from-process")

    load_provider_env(workspace)

    assert os.environ["OPENAI_API_KEY"] == "from-process"
    assert os.environ["ANTHROPIC_API_KEY"] == "from-workspace"
    assert os.environ["GEMINI_API_KEY"] == "from-global"


def test_load_provider_env_reads_global_when_workspace_missing(
    tmp_path: Path,
) -> None:
    global_path = global_env_path()
    global_path.parent.mkdir(parents=True, exist_ok=True)
    global_path.write_text("OPENAI_API_KEY=from-global\n", encoding="utf-8")

    load_provider_env(tmp_path)

    assert os.environ["OPENAI_API_KEY"] == "from-global"
    assert not workspace_env_path(tmp_path).exists()


def test_reload_updates_file_values_but_preserves_process_overrides(tmp_path, monkeypatch):
    import coding_agent.config.credentials as credentials
    monkeypatch.setattr(credentials, "_LOADED_ENV", {})
    path = tmp_path / ".env"
    path.write_text("OPENAI_API_KEY=first\nANTHROPIC_API_KEY=file\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "process")
    load_provider_env(tmp_path)
    assert os.environ["OPENAI_API_KEY"] == "first"
    path.write_text("OPENAI_API_KEY=second\nANTHROPIC_API_KEY=changed\n")
    load_provider_env(tmp_path, reload=True)
    assert os.environ["OPENAI_API_KEY"] == "second"
    assert os.environ["ANTHROPIC_API_KEY"] == "process"


def test_encrypted_global_env_roundtrip_and_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coding_agent.config.credentials import (
        migrate_global_env_encryption,
        plaintext_global_env_keys,
        save_provider_auth,
    )
    from core_ai.secrets.crypto import is_encrypted_value
    from core_ai.secrets.keychain import set_keychain_backend_for_testing

    class _MemKeychain:
        name = "mem"
        key: bytes | None = None

        def available(self) -> bool:
            return True

        def get_key(self) -> bytes | None:
            return self.key

        def set_key(self, key: bytes) -> None:
            self.key = key

    monkeypatch.setenv("SYMPHONY_CREDENTIAL_STORE", "auto")
    set_keychain_backend_for_testing(_MemKeychain())

    save_provider_key("openai", "sk-live-secret")
    save_provider_auth("openai", "key")

    text = global_env_path().read_text(encoding="utf-8")
    assert "sk-live-secret" not in text
    assert "OPENAI_API_KEY=enc:v1:" in text
    assert "SYMPHONY_OPENAI_AUTH=key" in text

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    load_provider_env(tmp_path, reload=True)
    assert os.environ["OPENAI_API_KEY"] == "sk-live-secret"

    with global_env_path().open("a", encoding="utf-8") as handle:
        handle.write("ANTHROPIC_API_KEY=sk-ant-legacy\n")
    assert plaintext_global_env_keys() == ["ANTHROPIC_API_KEY"]
    assert migrate_global_env_encryption() == 1
    assert plaintext_global_env_keys() == []
    updated = global_env_path().read_text(encoding="utf-8")
    assert "sk-ant-legacy" not in updated
    for line in updated.splitlines():
        if line.startswith("ANTHROPIC_API_KEY="):
            assert is_encrypted_value(line.split("=", 1)[1])


def test_scrubbed_subprocess_env_hides_global_env_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coding_agent.config.credentials import scrubbed_subprocess_env

    workspace = tmp_path / "ws"
    workspace.mkdir()
    global_path = global_env_path()
    global_path.parent.mkdir(parents=True, exist_ok=True)
    global_path.write_text("OPENAI_API_KEY=from-global\nOLLAMA_BASE_URL=http://localhost:11434/v1\n", encoding="utf-8")
    workspace_env_path(workspace).write_text("WORKSPACE_TOKEN=from-ws\n", encoding="utf-8")
    monkeypatch.setenv("SHELL_EXPORTED_API_KEY", "from-shell")

    load_provider_env(workspace, reload=True)
    assert os.environ["OPENAI_API_KEY"] == "from-global"

    child_env = scrubbed_subprocess_env()
    assert "OPENAI_API_KEY" not in child_env
    assert child_env["OLLAMA_BASE_URL"] == "http://localhost:11434/v1"
    assert child_env["WORKSPACE_TOKEN"] == "from-ws"
    assert child_env["SHELL_EXPORTED_API_KEY"] == "from-shell"


def test_mcp_file_token_storage_encrypts_when_keychain_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import json

    from core_ai.secrets.crypto import is_encrypted_json
    from core_ai.secrets.keychain import set_keychain_backend_for_testing
    from core_harness.mcp_client.auth import FileTokenStorage
    from mcp.shared.auth import OAuthToken as McpOAuthToken

    class _MemKeychain:
        name = "mem"
        key: bytes | None = None

        def available(self) -> bool:
            return True

        def get_key(self) -> bytes | None:
            return self.key

        def set_key(self, key: bytes) -> None:
            self.key = key

    monkeypatch.setenv("SYMPHONY_CREDENTIAL_STORE", "auto")
    set_keychain_backend_for_testing(_MemKeychain())

    storage = FileTokenStorage("demo", "https://mcp.example.com", root=tmp_path)
    asyncio.run(storage.set_tokens(McpOAuthToken(access_token="mcp-secret-token")))
    raw_text = storage.path.read_text(encoding="utf-8")
    assert "mcp-secret-token" not in raw_text
    assert is_encrypted_json(json.loads(raw_text))

    loaded = asyncio.run(storage.get_tokens())
    assert loaded is not None
    assert loaded.access_token == "mcp-secret-token"


def test_mcp_file_token_storage_refuses_overwrite_when_keychain_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from core_ai.secrets.crypto import SecretDecryptionError
    from core_ai.secrets.keychain import reset_key_cache, set_keychain_backend_for_testing
    from core_harness.mcp_client.auth import FileTokenStorage
    from mcp.shared.auth import OAuthClientInformationFull
    from mcp.shared.auth import OAuthToken as McpOAuthToken

    class _ToggleKeychain:
        name = "toggle"
        key: bytes | None = None
        is_available = True

        def available(self) -> bool:
            return self.is_available

        def get_key(self) -> bytes | None:
            return self.key

        def set_key(self, key: bytes) -> None:
            self.key = key

    backend = _ToggleKeychain()
    monkeypatch.setenv("SYMPHONY_CREDENTIAL_STORE", "auto")
    set_keychain_backend_for_testing(backend)

    storage = FileTokenStorage("demo", "https://mcp.example.com", root=tmp_path)
    asyncio.run(storage.set_tokens(McpOAuthToken(access_token="keep-this-token")))
    original_disk = storage.path.read_text(encoding="utf-8")

    backend.is_available = False
    reset_key_cache()
    with pytest.raises(SecretDecryptionError):
        asyncio.run(storage.set_client_info(OAuthClientInformationFull(client_id="cid")))
    assert storage.path.read_text(encoding="utf-8") == original_disk

    backend.is_available = True
    reset_key_cache()
    loaded = asyncio.run(storage.get_tokens())
    assert loaded is not None
    assert loaded.access_token == "keep-this-token"
