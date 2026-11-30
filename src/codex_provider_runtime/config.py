"""Persistent user-level configuration for CPR state directory resolution."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .state import atomic_json


class ConfigError(RuntimeError):
    """Unreadable or malformed persistent configuration file (maps to exit 1)."""


class ConfigUsageError(ValueError):
    """Invalid user-supplied configuration or state-dir value (maps to exit 2)."""


def default_config_path(explicit: str | Path | None = None) -> Path:
    """Return the neutral user-level config file path (outside any agent home)."""
    if explicit is not None:
        raw = str(explicit).strip()
        if not raw:
            raise ConfigUsageError("--config-file must not be empty or whitespace")
        return Path(raw).expanduser().resolve()
    env_path = os.environ.get("CPR_CONFIG_FILE")
    if env_path is not None:
        if not env_path.strip():
            raise ConfigUsageError("CPR_CONFIG_FILE must not be empty or whitespace")
        return Path(env_path).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return (base / "cpr" / "config.json").expanduser().resolve()


def validate_state_dir(raw: str | Path, *, source_name: str = "--state-dir") -> Path:
    """Validate and resolve a state directory path without creating it."""
    text = str(raw).strip()
    if not text:
        raise ConfigUsageError(f"{source_name} must not be empty or whitespace")
    resolved = Path(text).expanduser().resolve()
    if resolved.exists() and not resolved.is_dir():
        raise ConfigUsageError(f"{source_name} exists and is not a directory: {resolved}")
    return resolved


def load_user_config(config_path: str | Path | None = None) -> tuple[Path, dict, bool]:
    """Load user config JSON. Returns (path, data, exists)."""
    path = default_config_path(config_path)
    if not path.exists():
        return path, {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as error:
        raise ConfigError(f"Invalid CPR config file {path}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid CPR config file {path}: expected a JSON object")
    if "stateDir" in data and data["stateDir"] is not None:
        if not isinstance(data["stateDir"], str) or not data["stateDir"].strip():
            raise ConfigError(f"Invalid CPR config file {path}: stateDir must be a non-empty string")
    return path, data, True


def save_state_dir(raw: str | Path, config_path: str | Path | None = None) -> dict:
    """Atomically persist stateDir into the neutral user config file."""
    target = validate_state_dir(raw, source_name="--state-dir")
    path, data, _ = load_user_config(config_path)
    data["stateDir"] = str(target)
    atomic_json(path, data)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return {
        "configFile": str(path),
        "stateDir": str(target),
        "updated": True,
    }


def clear_state_dir(config_path: str | Path | None = None) -> dict:
    """Remove stateDir from user config (deleting the file if it becomes empty)."""
    path, data, existed = load_user_config(config_path)
    had_key = "stateDir" in data and data["stateDir"] is not None
    data.pop("stateDir", None)
    if existed:
        if data:
            atomic_json(path, data)
            if os.name != "nt":
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
        else:
            path.unlink(missing_ok=True)
    return {
        "configFile": str(path),
        "stateDir": None,
        "cleared": had_key,
    }


def resolve_state_dir(
    *,
    home: str | Path | None = None,
    state_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    inspect_config: bool = False,
) -> dict:
    """Resolve effective state directory without creating directories.

    Precedence:
      1. CLI --state-dir
      2. Env CPR_STATE_DIR
      3. Explicit --home (<home>/provider-runtime)
      4. Persistent user config (stateDir in config.json)
      5. Default ($CODEX_HOME/provider-runtime or ~/.codex/provider-runtime)
    """
    codex_home = Path(home or os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser().resolve()
    cfg_path = default_config_path(config_path)
    cfg_exists = cfg_path.exists()
    configured_state: str | None = None

    def _read_configured() -> str | None:
        nonlocal cfg_exists, configured_state
        _, data, cfg_exists = load_user_config(cfg_path)
        raw_cfg = data.get("stateDir")
        if raw_cfg is not None:
            configured_state = str(validate_state_dir(raw_cfg, source_name=f"config stateDir ({cfg_path})"))
        return configured_state

    if inspect_config:
        _read_configured()

    if state_dir is not None:
        effective = validate_state_dir(state_dir, source_name="--state-dir")
        source = "cli"
        using_custom = True
    elif os.environ.get("CPR_STATE_DIR") is not None:
        effective = validate_state_dir(os.environ["CPR_STATE_DIR"], source_name="CPR_STATE_DIR")
        source = "env"
        using_custom = True
    elif home is not None:
        effective = codex_home / "provider-runtime"
        source = "home"
        using_custom = False
    else:
        cfg_dir = configured_state if inspect_config else _read_configured()
        if cfg_dir is not None:
            effective = Path(cfg_dir)
            source = "config"
            using_custom = True
        else:
            effective = codex_home / "provider-runtime"
            source = "default"
            using_custom = False

    return {
        "codexHome": codex_home,
        "configFile": cfg_path,
        "configExists": cfg_exists,
        "configuredStateDir": configured_state,
        "effectiveStateDir": effective,
        "stateSource": source,
        "usingCustomState": using_custom,
    }


def format_config_text(result: dict) -> str:
    """Format `cpr config show` output for human reading."""
    lines = [
        f"configFile: {result['configFile']} ({'exists' if result.get('configExists') else 'not created'})",
        f"configuredStateDir: {result.get('configuredStateDir') or '(unset)'}",
        f"effectiveStateDir: {result['effectiveStateDir']} (source: {result['stateSource']})",
    ]
    return "\n".join(lines)
