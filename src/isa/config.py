"""Configuration loading. All tunables live in config/*.toml, never in code."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"


def local_path() -> Path:
    """Your own settings (git-ignored), laid over the shared defaults in config/*.toml."""
    return Path(os.environ.get("ISA_LOCAL_CONFIG") or CONFIG_DIR / "local.toml")


def _overlay(base: dict, extra: dict, where: str) -> dict:
    """Merge extra into base. Unknown keys are errors, so a typo never passes silently."""
    out = dict(base)
    for k, v in extra.items():
        if k not in base:
            raise ValueError(f"{local_path().name}: unknown setting {where}.{k}")
        if isinstance(base[k], dict) != isinstance(v, dict):
            raise ValueError(f"{local_path().name}: {where}.{k} has the wrong type")
        out[k] = _overlay(base[k], v, f"{where}.{k}") if isinstance(v, dict) else v
    return out


def _load(name: str, config_dir: Path) -> dict:
    with open(config_dir / f"{name}.toml", "rb") as fh:
        return tomllib.load(fh)


@dataclass(frozen=True)
class Config:
    weights: dict
    thresholds: dict
    valuation: dict
    tax: dict

    @classmethod
    def load(cls, config_dir: Path | None = None) -> "Config":
        """Shared defaults plus config/local.toml. An explicit config_dir is used as it is."""
        d = Path(config_dir) if config_dir else CONFIG_DIR
        parts = {n: _load(n, d) for n in ("weights", "thresholds", "valuation", "tax")}
        local = local_path()
        if config_dir is None and local.is_file():
            with open(local, "rb") as fh:
                parts = _overlay(parts, tomllib.load(fh), "config")
        return cls(**parts)


def load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ (existing values win).

    .env holds non-secret settings only; secrets live in the macOS Keychain.
    """
    p = path or ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


def set_env_values(values: dict[str, str], path: Path | None = None) -> list[str]:
    """Write non-secret KEY=VALUE settings into .env, keeping every other line as it is.

    Used only by interactive setup commands run in the user's own terminal.
    Secrets never go here; they go to the Keychain. Returns the keys written.
    """
    p = path or ROOT / ".env"
    lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
    pending = {k: v for k, v in values.items() if v}
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in pending:
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    out.extend(f"{k}={v}" for k, v in pending.items())
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    for k, v in values.items():
        if v:
            os.environ[k] = v
    return [k for k, v in values.items() if v]


def ledger_path() -> Path:
    """The ledger folder: ISA_DATA_DIR if set, else data/ledger in the repo."""
    raw = os.environ.get("ISA_DATA_DIR")
    if raw:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else ROOT / p
    old = os.environ.get("ISA_DB_PATH")
    if old and (ROOT / old).resolve() != ROOT / "data" / "isa.db":  # the old default is harmless: ignore it
        raise ValueError("ISA_DB_PATH is no longer used, because the data is now kept in files. Remove it from .env. "
                         "To move an old database over: python3 tools/isa.py migrate-files --from <old .db file>")
    return ROOT / "data" / "ledger"
