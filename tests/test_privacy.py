"""Data-handling and safety checks (no real people, no credentials, no outbound calls)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "crm"
SAMPLES = ROOT / "samples"

MOBILE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Anything that looks like a live secret rather than a placeholder.
SECRET = re.compile(
    r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,}|xox[baprs]-[0-9A-Za-z-]{10,})"
)
CREDENTIAL_URL = re.compile(r"postgresql\+?psycopg?://(?P<user>[^\s:\"'/]+):(?P<password>[^\s\"'@]+)@(?P<host>[^\s:\"'/]+)")
LOCAL_PLACEHOLDER = "poc_local_pw"


def python_files() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_no_network_clients_in_the_importer() -> None:
    forbidden = ("requests.", "httpx.", "urllib.request", "aiohttp", "http.client", "socket.socket")
    for path in python_files():
        body = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in body, f"{path.name} must not call out: {token}"


def test_no_llm_or_foreign_sdk() -> None:
    forbidden = ("openai", "anthropic", "boto3", "google-cloud", "azure")
    for path in python_files():
        body = path.read_text(encoding="utf-8").lower()
        for token in forbidden:
            assert token not in body, f"{path.name} mentions {token}"


def test_no_credentials_or_connection_strings_in_the_repository() -> None:
    candidates = [
        *python_files(),
        *sorted(SAMPLES.rglob("*.csv")),
        ROOT / "alembic.ini",
        ROOT / "scripts/test.sh",
    ]
    for path in candidates:
        body = path.read_text(encoding="utf-8")
        for match in CREDENTIAL_URL.finditer(body):
            # The only DSN allowed in the tree is the documented local QA placeholder.
            assert match.group("password") == LOCAL_PLACEHOLDER, f"real credential in {path}"
            assert match.group("host") in ("127.0.0.1", "localhost"), f"non-local DSN in {path}"
        assert not SECRET.search(body), f"secret-shaped string in {path}"


def test_samples_hold_no_real_contacts() -> None:
    for path in sorted(SAMPLES.glob("*.csv")):
        body = path.read_text(encoding="utf-8")
        assert not MOBILE.search(body), f"mobile number in {path.name}"
        assert not EMAIL.search(body), f"email address in {path.name}"


def test_sample_companies_are_declared_fictional() -> None:
    text = (SAMPLES / "companies.csv").read_text(encoding="utf-8")
    assert "虚构" in (SAMPLES / "README.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) == 15  # header + 14 companies


@pytest.mark.parametrize("path", sorted(SAMPLES.glob("*.csv")))
def test_csv_samples_are_utf8(path: Path) -> None:
    path.read_text(encoding="utf-8")


def test_healthz_does_not_leak_configuration(client) -> None:  # noqa: ANN001
    body = client.get("/healthz").json()
    assert body == {"status": "ok"}
