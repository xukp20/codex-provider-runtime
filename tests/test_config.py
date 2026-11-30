"""Tests for persistent neutral stateDir configuration and precedence."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest

from codex_provider_runtime import cli
from codex_provider_runtime.config import ConfigError, ConfigUsageError, resolve_state_dir
from codex_provider_runtime.runtime import Runtime


def _run_cli(argv: list[str], capsys) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_config_lifecycle_and_zero_agent_home_pollution(tmp_path: Path, monkeypatch, capsys):
    cfg_file = tmp_path / "neutral-config" / "config.json"
    fake_codex_home = tmp_path / "never-created-codex-home"
    custom_state = tmp_path / "clean-shared-bus"
    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("CODEX_HOME", str(fake_codex_home))
    monkeypatch.delenv("CPR_STATE_DIR", raising=False)

    # 1. Unconfigured show is strictly read-only
    code, out, err = _run_cli(["config", "show"], capsys)
    assert code == 0, err
    shown = json.loads(out)
    assert shown["configFile"] == str(cfg_file.resolve())
    assert shown["configExists"] is False
    assert shown["configuredStateDir"] is None
    assert shown["effectiveStateDir"] == str((fake_codex_home / "provider-runtime").resolve())
    assert shown["stateSource"] == "default"
    assert not cfg_file.exists()
    assert not fake_codex_home.exists()

    # 2. Set persistent stateDir
    code, out, err = _run_cli(["config", "set", "--state-dir", str(custom_state)], capsys)
    assert code == 0, err
    saved = json.loads(out)
    assert saved["stateDir"] == str(custom_state.resolve())
    assert saved["updated"] is True
    assert cfg_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600

    # 3. Text show reflects configured stateDir
    code, out, err = _run_cli(["config", "show", "--format", "text"], capsys)
    assert code == 0, err
    assert "(source: config)" in out
    assert str(custom_state.resolve()) in out

    # 4. Layer 2 mail + inbox use configured stateDir without creating CODEX_HOME
    code, out, err = _run_cli(
        [
            "mail", "send", "--as", "gemini-a", "--scope", "demo",
            "--to", "claude-b", "--new", "--subject", "Hello", "--body", "Clean bus",
        ],
        capsys,
    )
    assert code == 0, err
    sent = json.loads(out)
    assert sent["message"]["id"] == "m-1"
    assert (custom_state / "mail" / "demo" / "messages.jsonl").is_file()
    assert not fake_codex_home.exists()

    code, out, err = _run_cli(["mail", "check", "--as", "claude-b", "--scope", "demo"], capsys)
    assert code == 0, err
    checked = json.loads(out)
    assert checked["unreadCount"] == 1
    assert checked["storePath"] == str((custom_state / "mail" / "demo").resolve())
    assert not fake_codex_home.exists()

    # 5. Unset removes the empty config file and reverts to default
    code, out, err = _run_cli(["config", "unset", "--state-dir"], capsys)
    assert code == 0, err
    cleared = json.loads(out)
    assert cleared["cleared"] is True
    assert not cfg_file.exists()

    code, out, err = _run_cli(["config", "show"], capsys)
    assert code == 0, err
    assert json.loads(out)["stateSource"] == "default"


def test_state_dir_precedence_and_shared_doorbell_run_dir(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "cfg" / "config.json"
    cfg_state = tmp_path / "from-config"
    env_state = tmp_path / "from-env"
    cli_state = tmp_path / "from-cli"
    explicit_home = tmp_path / "explicit-home"
    codex_home_a = tmp_path / "codex-a"
    codex_home_b = tmp_path / "codex-b"

    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(json.dumps({"stateDir": str(cfg_state)}), encoding="utf-8")
    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("CODEX_HOME", str(codex_home_a))
    monkeypatch.delenv("CPR_STATE_DIR", raising=False)

    # Config wins over CODEX_HOME env var and keys Runtime.run by state_dir
    rt_a = Runtime(require_binary=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home_b))
    rt_b = Runtime(require_binary=False)
    assert rt_a.state == cfg_state.resolve()
    assert rt_a.state_source == "config"
    assert rt_a.custom_state == str(cfg_state.resolve())
    assert rt_a.run == rt_b.run  # Both agents share the exact same doorbell socket directory

    # Explicit --home isolates from global config.json (protects tests and --home overrides)
    res_home = resolve_state_dir(home=explicit_home)
    assert res_home["stateSource"] == "home"
    assert res_home["effectiveStateDir"] == (explicit_home / "provider-runtime").resolve()
    assert res_home["usingCustomState"] is False

    # CPR_STATE_DIR overrides explicit --home and config.json
    monkeypatch.setenv("CPR_STATE_DIR", str(env_state))
    res_env = resolve_state_dir(home=explicit_home)
    assert res_env["stateSource"] == "env"
    assert res_env["effectiveStateDir"] == env_state.resolve()
    assert res_env["usingCustomState"] is True

    # CLI --state-dir overrides everything
    res_cli = resolve_state_dir(home=explicit_home, state_dir=cli_state)
    assert res_cli["stateSource"] == "cli"
    assert res_cli["effectiveStateDir"] == cli_state.resolve()
    assert res_cli["usingCustomState"] is True


def test_config_validation_and_corrupt_config_handling(tmp_path: Path, monkeypatch, capsys):
    cfg_file = tmp_path / "cfg" / "config.json"
    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))
    monkeypatch.delenv("CPR_STATE_DIR", raising=False)

    # Existing regular file rejected as --state-dir (exit 2)
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("oops", encoding="utf-8")
    code, _, err = _run_cli(["config", "set", "--state-dir", str(not_a_dir)], capsys)
    assert code == 2
    assert json.loads(err)["errorType"] == "ConfigUsageError"

    # Whitespace --state-dir rejected (exit 2)
    code, _, err = _run_cli(["config", "set", "--state-dir", "   "], capsys)
    assert code == 2
    assert json.loads(err)["errorType"] == "ConfigUsageError"

    # Unset preserves unrelated keys if present
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps({"stateDir": str(tmp_path / "s"), "futureKey": 1}), encoding="utf-8")
    code, out, _ = _run_cli(["config", "unset", "--state-dir"], capsys)
    assert code == 0
    assert json.loads(out)["cleared"] is True
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"futureKey": 1}

    # Corrupt config fails loud with exit 1 instead of silently splitting state
    cfg_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ConfigError):
        resolve_state_dir()
    code, _, err = _run_cli(["config", "show"], capsys)
    assert code == 1
    assert json.loads(err)["errorType"] == "ConfigError"

    # Explicit --state-dir bypasses corrupt config cleanly
    override_dir = tmp_path / "override"
    code, out, err = _run_cli(["--state-dir", str(override_dir), "mail", "check", "--as", "a"], capsys)
    assert code == 0, err
    assert json.loads(out)["unreadCount"] == 0

    # Empty CPR_STATE_DIR fails with ConfigUsageError (exit 2)
    monkeypatch.setenv("CPR_STATE_DIR", "  ")
    with pytest.raises(ConfigUsageError):
        resolve_state_dir()
