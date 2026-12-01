"""Helm values schema, Kubernetes manifests, and Dockerfile security validation."""
from __future__ import annotations

import json

import jsonschema
import yaml

from src.config import BASE_DIR


def test_helm_values_match_schema_and_enforce_private_hardening():
    schema = json.loads(
        (BASE_DIR / "charts" / "admin-console" / "values.schema.json").read_text(encoding="utf-8")
    )
    values = yaml.safe_load(
        (BASE_DIR / "charts" / "admin-console" / "values.yaml").read_text(encoding="utf-8")
    )
    jsonschema.validate(instance=values, schema=schema)

    assert values["ingress"]["className"] == "internal-nginx"
    assert values["networkPolicy"]["enabled"] is True
    assert values["securityContext"]["runAsNonRoot"] is True
    assert values["securityContext"]["readOnlyRootFilesystem"] is True
    assert values["securityContext"]["allowPrivilegeEscalation"] is False


def test_k8s_manifests_are_valid_yaml_and_hardened():
    k8s_dir = BASE_DIR / "k8s"
    docs = {}
    for path in sorted(k8s_dir.glob("*.yaml")):
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict) and parsed.get("kind")
        docs[path.name] = parsed

    deploy = docs["deployment.yaml"]
    pod_spec = deploy["spec"]["template"]["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    assert pod_spec["securityContext"]["runAsNonRoot"] is True
    c = pod_spec["containers"][0]
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]

    ingress = docs["ingress.yaml"]
    assert ingress["spec"]["ingressClassName"] == "internal-nginx"

    netpol = docs["networkpolicy.yaml"]
    ingress_cidrs = [
        rule["ipBlock"]["cidr"]
        for rule in netpol["spec"]["ingress"][0]["from"]
        if "ipBlock" in rule
    ]
    assert "0.0.0.0/0" not in ingress_cidrs
    assert "10.0.0.0/8" in ingress_cidrs

    assert docs["pdb.yaml"]["spec"]["minAvailable"] >= 1


def test_dockerfile_uses_multistage_and_non_root_user():
    df = (BASE_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "AS frontend-builder" in df
    assert "node scripts/build_frontend.mjs" in df
    assert "USER 10001:10001" in df
    assert "ENABLE_MOCK_AUTH=false" in df
