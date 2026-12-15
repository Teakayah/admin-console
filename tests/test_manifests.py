"""Helm platform-app schema validation, CI/CD workflows, Dockerfile, and zero-Node/SQLite checks."""
from __future__ import annotations

import copy
import json

import jsonschema
import pytest
import yaml

from src.config import BASE_DIR


def test_helm_values_match_schema_and_platform_app_standards():
    chart = yaml.safe_load((BASE_DIR / "charts" / "admin-console" / "Chart.yaml").read_text(encoding="utf-8"))
    deps = {d["name"]: d for d in chart.get("dependencies", [])}
    assert "platform-app" in deps

    schema = json.loads(
        (BASE_DIR / "charts" / "admin-console" / "values.schema.json").read_text(encoding="utf-8")
    )
    values = yaml.safe_load(
        (BASE_DIR / "charts" / "admin-console" / "values.yaml").read_text(encoding="utf-8")
    )
    jsonschema.validate(instance=values, schema=schema)

    common_schema_path = BASE_DIR.parent / "data-platform-common" / "charts" / "platform-app" / "values.schema.json"
    if common_schema_path.is_file():
        common_schema = json.loads(common_schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(instance=values, schema=common_schema)

    assert values["ingress"]["className"] == "internal-nginx"
    assert values["ingress"]["stickySession"]["enabled"] is True
    assert "0.0.0.0/0" not in values["ingress"]["privateCidrs"]
    assert values["networkPolicy"]["enabled"] is True
    assert values["securityContext"]["runAsNonRoot"] is True
    assert values["securityContext"]["readOnlyRootFilesystem"] is True
    assert values["securityContext"]["allowPrivilegeEscalation"] is False
    assert values["redis"]["tls"]["enabled"] is True
    assert values["redis"]["auth"]["enabled"] is True
    assert values["redis"]["persistence"]["appendonly"] is True
    assert values["syncWorker"]["replicas"] == 1
    assert values["persistence"]["accessMode"] == "ReadWriteMany"
    assert "ADMIN_CONSOLE_API_URL" not in values["config"]  # Derived from the release and service port.

    # Negative schema checks
    bad_mock = copy.deepcopy(values)
    bad_mock["auth"]["enableMockAuth"] = True
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_mock, schema=schema)

    bad_env_from = copy.deepcopy(values)
    bad_env_from["envFrom"] = [{"secretRef": {"name": "all"}}]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_env_from, schema=schema)

    bad_worker = copy.deepcopy(values)
    bad_worker["syncWorker"]["replicas"] = 2
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_worker, schema=schema)

    unsafe_ingress = copy.deepcopy(values)
    unsafe_ingress["ingress"]["privateCidrs"] = ["0.0.0.0/0"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=unsafe_ingress, schema=schema)


def test_chart_templates_delegate_to_platform_app_and_legacy_dirs_removed():
    assert not (BASE_DIR / "k8s").exists()
    assert not (BASE_DIR / "frontend").exists()
    assert not (BASE_DIR / "scripts" / "build_frontend.mjs").exists()

    tpl_dir = BASE_DIR / "charts" / "admin-console" / "templates"
    rendered_refs = "\n".join(p.read_text(encoding="utf-8") for p in sorted(tpl_dir.glob("*.yaml")))
    for expected in (
        "platform-app.deployment",
        "platform-app.service",
        "platform-app.ingress",
        "platform-app.networkpolicy",
        "platform-app.pdb",
        "platform-app.configmap",
        "platform-app.serviceaccount",
        '"allowedIngressComponents" (list "ui")',
    ):
        assert expected in rendered_refs


def test_dockerfile_ci_cd_and_zero_sqlite_or_jose():
    df = (BASE_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "node" not in df.lower()
    assert "python:3.11-slim" in df
    assert "USER 10001:10001" in df
    assert "ENABLE_MOCK_AUTH=false" in df
    assert "AIRGAPPED_MODE=true" in df

    ci = (BASE_DIR / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    cd = (BASE_DIR / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
    assert "reusable-python-ci.yml" in ci
    assert "reusable-helm-cd.yml" in cd

    reqs = (BASE_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "python-jose" not in reqs
    for pkg in ("platform-core", "platform-ui", "streamlit", "redis", "msal", "PyJWT[crypto]", "duckdb"):
        assert pkg in reqs

    for py_file in (BASE_DIR / "src").rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "sqlite3" not in text, f"Unexpected sqlite3 usage in {py_file}"
