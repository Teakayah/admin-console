"""Security headers, secret/row redaction, EN/FR locale parity, and frontend build checks."""
from __future__ import annotations

import json
import subprocess

from src.config import BASE_DIR
from src.store import sanitize_details


def _flatten(obj: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in obj.items():
        full = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(_flatten(v, full))
        else:
            out[full] = str(v)
    return out


def test_security_headers_and_hsts_in_production(console_env, monkeypatch):
    client, _ = console_env
    resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert resp.headers["cache-control"] == "no-store"
    assert "x-correlation-id" in resp.headers

    monkeypatch.setenv("ENVIRONMENT", "production")
    prod_resp = client.get("/health/live")
    assert "strict-transport-security" in prod_resp.headers


def test_audit_detail_sanitization_redacts_secrets_and_row_values():
    dirty = {
        "downstream_service": "table_data_api",
        "access_token": "eyJ-secret",
        "client_secret": "super-secret",
        "sample_rows": [{"ssn": "123-45-6789"}],
        "nested": {"authorization": "Bearer abc"},
    }
    clean = sanitize_details(dirty)
    assert clean["downstream_service"] == "table_data_api"
    assert clean["access_token"] == "[REDACTED]"
    assert clean["client_secret"] == "[REDACTED]"
    assert clean["sample_rows"] == "[REDACTED]"
    assert clean["nested"]["authorization"] == "[REDACTED]"


def test_en_fr_locale_parity_and_generated_messages_sync():
    en = _flatten(json.loads((BASE_DIR / "locale" / "en.json").read_text(encoding="utf-8")))
    fr = _flatten(json.loads((BASE_DIR / "locale" / "fr.json").read_text(encoding="utf-8")))
    assert set(en) == set(fr)
    assert not [k for k, v in en.items() if not v.strip()]
    assert not [k for k, v in fr.items() if not v.strip()]

    # Verify build script runs cleanly and generated_messages.ts contains every key
    res = subprocess.run(
        ["node", "scripts/build_frontend.mjs"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Built frontend/dist/assets/app.js successfully" in res.stdout

    subprocess.run(
        ["node", "--check", "frontend/dist/assets/app.js"],
        cwd=BASE_DIR,
        check=True,
    )

    gen_ts = (BASE_DIR / "frontend" / "src" / "generated_messages.ts").read_text(encoding="utf-8")
    for k in en:
        assert f'"{k}"' in gen_ts
