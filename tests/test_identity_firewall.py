import ast
from pathlib import Path

import pytest

from core import identity as idm
from core.identity import (
    CandidateIdentity, DiscoveryIdentity, IdentityLeakError,
    assert_no_discovery_leak, redact_discovery, register_discovery_secrets,
)

ROOT = Path(__file__).resolve().parent.parent

DISCOVERY_ALLOWED = {"sources/linkedin_source.py", "core/config.py", "core/identity.py"}
CANDIDATE_ALLOWED = {
    "core/resume_builder.py", "core/mailer.py", "pipeline/tailor.py", "pipeline/send.py",
    "pipeline/followup.py", "pipeline/summary.py", "core/config.py", "core/identity.py",
}


def _imported_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            names.update(a.name.split(".")[-1] for a in node.names)
        elif isinstance(node, ast.Attribute) and node.attr in ("DiscoveryIdentity", "CandidateIdentity"):
            names.add(node.attr)
    return names


def _project_files():
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith((".venv/", "tests/", "export/", "trial/")):
            continue
        yield rel, p


def test_only_allowed_modules_import_discovery_identity():
    offenders = [rel for rel, p in _project_files() if "DiscoveryIdentity" in _imported_names(p) and rel not in DISCOVERY_ALLOWED]
    assert offenders == [], f"These files may not use DiscoveryIdentity: {offenders}"


def test_only_allowed_modules_import_candidate_identity():
    offenders = [rel for rel, p in _project_files() if "CandidateIdentity" in _imported_names(p) and rel not in CANDIDATE_ALLOWED]
    assert offenders == [], f"These files may not use CandidateIdentity: {offenders}"


@pytest.fixture
def discovery():
    d = DiscoveryIdentity(
        alias="Apple", email="disc@example.net", password="x", li_at_cookie="",
        profile_url="https://www.linkedin.com/in/disc-account/", profile_dir="sessions/apple_profile",
    )
    register_discovery_secrets(d)
    yield d
    idm._FORBIDDEN = []


def test_leak_guard_blocks_alias_email_and_url(discovery):
    for text in ["Regards, Apple", "contact disc@example.net", "see linkedin.com/in/disc-account"]:
        with pytest.raises(IdentityLeakError):
            assert_no_discovery_leak(text)


def test_leak_guard_allows_normal_text(discovery):
    assert assert_no_discovery_leak("I love pineapple and Python") == "I love pineapple and Python"


def test_redact_for_logs(discovery):
    assert "disc@example.net" not in redact_discovery("logged in as DISC@example.net")


def test_tracker_refuses_leaks(discovery, tmp_path):
    from core.tracker import Tracker
    t = Tracker(tmp_path / "t.db")
    with pytest.raises(IdentityLeakError):
        t.add_application(Company="Acme", Notes="found by disc@example.net")
    t.close()


def test_candidate_full_name_from_parts():
    c = CandidateIdentity("Asha", "", "Rao", "a@b.co", "", "", "", "", "")
    assert c.full_name == "Asha Rao"
    c2 = CandidateIdentity("Asha", "K", "Rao", "a@b.co", "", "", "", "", "")
    assert c2.file_name_part == "Asha_K_Rao"


def test_config_refuses_same_email(tmp_path, monkeypatch, discovery):
    from core import config as cfgmod
    cfg = {"paths": {"claude_workdir": "sessions/claude_workdir", "gmail_token_dir": "sessions/gmail_token"}}
    cand = CandidateIdentity("Asha", "", "Rao", "DISC@example.net", "", "", "", "", "")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.check_identity_separation(discovery, cand, cfg)


def test_config_refuses_same_linkedin_url(discovery):
    from core import config as cfgmod
    cfg = {"paths": {"claude_workdir": "sessions/claude_workdir", "gmail_token_dir": "sessions/gmail_token"}}
    cand = CandidateIdentity("Asha", "", "Rao", "asha@x.co", "", "", "http://linkedin.com/in/disc-account", "", "")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.check_identity_separation(discovery, cand, cfg)


def test_api_key_refused_without_opt_in(monkeypatch):
    from core import config as cfgmod
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod._check_api_billing({"llm": {"providers": {"claude_code": {"allow_api_billing": False}}}})


def test_real_resume_schema_and_secondary_account(tmp_path, monkeypatch):
    """Her master_resume.json (personal_info schema) + the secondary account from .env."""
    import json
    from core import config as cfgmod

    resume_src = ROOT / "data" / "master_resume.json"
    if not resume_src.exists():
        pytest.skip("no data/master_resume.json")
    cfg = {"paths": {"master_resume": str(resume_src), "claude_workdir": "sessions/claude_workdir",
                     "gmail_token_dir": "sessions/gmail_token", "discovery_profile_dir": "sessions/apple_profile"},
           "discovery_identity": {"alias_env": "A", "email_env": "E", "password_env": "P",
                                  "cookie_env": "C", "profile_url_env": "U"}}
    monkeypatch.setenv("A", "Apple, Riya Kulkarni")
    monkeypatch.setenv("U", "https://www.linkedin.com/in/riya-kulkarni-a1b2c3")
    disc = cfgmod.load_discovery_identity(cfg)
    try:
        cand = cfgmod.load_candidate_identity(cfg, ask_if_missing=False)
        assert cand.first_name and cand.last_name and "@" in cand.email
        cfgmod.check_identity_separation(disc, cand, cfg)
        # her own name and URLs pass; the secondary account's name / URL / slug do not
        assert_no_discovery_leak(f"{cand.full_name} {cand.linkedin_url} {cand.github_url}")
        for bad in ["Regards, Riya Kulkarni", "linkedin.com/in/riya-kulkarni-a1b2c3", "riya-kulkarni-a1b2c3"]:
            with pytest.raises(IdentityLeakError):
                assert_no_discovery_leak(bad)
    finally:
        idm._FORBIDDEN = []
