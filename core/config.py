"""Loads config.yaml + .env, builds both identities, and runs startup checks.

This is the only place (besides linkedin_source.py and the candidate-facing
modules) that touches the identity classes.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from core.identity import CandidateIdentity, DiscoveryIdentity, register_discovery_secrets

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """Raised when settings are missing or unsafe."""


_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env(value: Any) -> Any:
    """Replace ${VAR} inside config values with the environment value."""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.getenv(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def load_config(config_path: str | Path = "config.yaml", env_path: str | Path = ".env") -> dict:
    """Read .env, then config.yaml, and return the settings as a plain dict."""
    config_path = _abs(config_path)
    load_dotenv(_abs(env_path), override=False)
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg = _expand_env(cfg)
    _check_run_mode(cfg)
    _check_api_billing(cfg)
    return cfg


def resolve_path(cfg: dict, key: str) -> Path:
    """Turn a paths.<key> entry into an absolute path inside the project."""
    return _abs(cfg["paths"][key])


def load_discovery_identity(cfg: dict) -> DiscoveryIdentity:
    """Build the Discovery identity from .env and register it with the leak guard."""
    d = cfg["discovery_identity"]
    identity = DiscoveryIdentity(
        alias=os.getenv(d["alias_env"], "").strip(),
        email=os.getenv(d["email_env"], "").strip(),
        password=os.getenv(d["password_env"], ""),
        li_at_cookie=os.getenv(d["cookie_env"], "").strip(),
        profile_url=os.getenv(d["profile_url_env"], "").strip(),
        profile_dir=str(resolve_path(cfg, "discovery_profile_dir")),
    )
    register_discovery_secrets(identity)
    return identity


def load_master_resume(cfg: dict) -> dict:
    path = resolve_path(cfg, "master_resume")
    if not path.exists():
        raise ConfigError(
            f"{path.name} not found. Copy data/master_resume.example.json to "
            f"data/master_resume.json and fill it in."
        )
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _contact_block(resume: dict) -> dict:
    """Your schema uses personal_info; the example file uses contact. Accept both."""
    if "personal_info" in resume:
        return resume["personal_info"]
    return resume.setdefault("contact", {})


def load_candidate_identity(cfg: dict, ask_if_missing: bool = True) -> CandidateIdentity:
    """Build the Candidate identity from master_resume.json.

    Name comes from first_name / middle_name / last_name. If those are empty,
    full_name is split (first word, middle words, last word). If there is no
    name at all and we're in a terminal, ask once and save it. Nothing is hardcoded.
    """
    resume = load_master_resume(cfg)
    contact = _contact_block(resume)

    first = contact.get("first_name", "").strip()
    middle = contact.get("middle_name", "").strip()
    last = contact.get("last_name", "").strip()
    if not (first and last) and contact.get("full_name", "").strip():
        parts = contact["full_name"].split()
        first, last = parts[0], parts[-1] if len(parts) > 1 else ""
        middle = " ".join(parts[1:-1])

    if not (first and last):
        if ask_if_missing and sys.stdin.isatty():
            print("Your name isn't set in master_resume.json yet.")
            first = input("First name: ").strip()
            middle = input("Middle name (press Enter to skip): ").strip()
            last = input("Last name: ").strip()
            contact.update(first_name=first, middle_name=middle, last_name=last)
            _save_json(resolve_path(cfg, "master_resume"), resume)
        else:
            raise ConfigError("Set first_name and last_name in data/master_resume.json.")

    email = (contact.get("primary_email") or contact.get("email") or os.getenv("CANDIDATE_EMAIL", "")).strip()
    return CandidateIdentity(
        first_name=first,
        middle_name=middle,
        last_name=last,
        email=email,
        phone=contact.get("phone", "").strip(),
        location=contact.get("location", "").strip(),
        linkedin_url=contact.get("linkedin_url", "").strip(),
        github_url=contact.get("github_url", "").strip(),
        portfolio_url=contact.get("portfolio_url", "").strip(),
    )


def check_identity_separation(discovery: DiscoveryIdentity, candidate: CandidateIdentity, cfg: dict) -> None:
    """Refuse to start if the two identities overlap in any way."""
    if discovery.email and candidate.email and discovery.email.lower() == candidate.email.lower():
        raise ConfigError("The Discovery account email is the same as your candidate email.")
    if discovery.profile_url and candidate.linkedin_url and _norm_url(discovery.profile_url) == _norm_url(candidate.linkedin_url):
        raise ConfigError("The Discovery LinkedIn URL is the same as your own LinkedIn URL.")
    disc_dir = Path(discovery.profile_dir).resolve()
    for key in ("claude_workdir", "gmail_token_dir"):
        if resolve_path(cfg, key).resolve() == disc_dir:
            raise ConfigError(f"Discovery browser profile shares a folder with {key}.")
    # A Discovery alias must not be (part of) your real name, or the leak guard would block your own name.
    real = candidate.full_name.lower()
    for alias in discovery.aliases:
        if alias.lower() in real.split() or alias.lower() == real:
            raise ConfigError(f"A Discovery alias matches your real name: {alias!r}.")


# ---------------------------------------------------------------------------
def _check_run_mode(cfg: dict) -> None:
    mode = cfg.get("run", {}).get("mode", "dry_run")
    if mode not in ("dry_run", "approve", "live"):
        raise ConfigError(f"run.mode must be dry_run, approve or live (got {mode!r}).")


def _check_api_billing(cfg: dict) -> None:
    claude = cfg.get("llm", {}).get("providers", {}).get("claude_code", {})
    if os.getenv("ANTHROPIC_API_KEY", "").strip() and not claude.get("allow_api_billing", False):
        raise ConfigError(
            "ANTHROPIC_API_KEY is set, which switches Claude to pay-per-use billing. "
            "Leave it empty to use your Claude Pro plan, or set "
            "llm.providers.claude_code.allow_api_billing: true."
        )


def _abs(path: str | Path) -> Path:
    p = Path(path).expanduser()
    return p if p.is_absolute() else PROJECT_ROOT / p


def _norm_url(url: str) -> str:
    return url.lower().split("://")[-1].replace("www.", "").rstrip("/")


def _save_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
