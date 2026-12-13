"""Persist client onboarding and verify requests against Table Data API audit evidence."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from platform_core.outbox import utc_now_iso
from pydantic import BaseModel, Field, model_validator

from src.auth import AuthenticatedUser, require_console_role
from src.correlation import get_request_correlation_id
from src.services.dispatcher import proxy_scoped_read, resolve_and_validate_target_env
from src.store import get_store

router = APIRouter(prefix="/table-api/client-onboarding")
_IDENTITY = r"^[A-Za-z0-9._-]{1,128}$"
_DATASET = r"^[A-Za-z_][A-Za-z0-9_]{0,127}\.[A-Za-z_][A-Za-z0-9_]{0,127}\.[A-Za-z_][A-Za-z0-9_]{0,127}$"
Column = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]


class OnboardingDraft(BaseModel):
    client_name: str = Field(min_length=1, max_length=120)
    dataset_id: str = Field(pattern=_DATASET)
    columns: list[Column] = Field(min_length=1, max_length=100)
    identity_type: Literal["delegated", "workload"]
    allowed_caller_oid: str = Field(pattern=_IDENTITY)
    denied_caller_oid: str = Field(pattern=_IDENTITY)
    group_id: str | None = Field(default=None, pattern=_IDENTITY)
    workload_app_id: str | None = Field(default=None, pattern=_IDENTITY)
    query_limit: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def validate_identities(self):
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("Select each column once.")
        if not self.client_name.strip() or self.allowed_caller_oid.lower() == self.denied_caller_oid.lower():
            raise ValueError("A client name and two distinct identities are required.")
        if "default" in {self.allowed_caller_oid.lower(), self.denied_caller_oid.lower()}:
            raise ValueError("Use an identity object ID for each test caller.")
        if self.identity_type == "delegated" and (
            not self.group_id or self.group_id == "SELECT_ALL_USERS" or self.workload_app_id
        ):
            raise ValueError("Select an approved Entra group for delegated access.")
        if self.identity_type == "workload" and (not self.workload_app_id or self.group_id):
            raise ValueError("Select a registered workload app for automated access.")
        return self


class VerificationRequest(BaseModel):
    allowed_correlation_id: str = Field(pattern=_IDENTITY)
    denied_correlation_id: str = Field(pattern=_IDENTITY)


@router.get("")
def list_onboarding(
    env: str = Query(default="development"),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    config = resolve_and_validate_target_env(env_param=env, header_target_env=None, user=user, required_role="access_approver")
    records = get_store().read_client_onboarding(config.name)
    return sorted(records, key=lambda row: row["created_at"], reverse=True)


@router.post("", status_code=201)
def save_onboarding(
    payload: OnboardingDraft,
    env: str = Query(),
    x_target_environment: str = Header(),
    idempotency_key: UUID = Header(),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    config = resolve_and_validate_target_env(
        env_param=env, header_target_env=x_target_environment, user=user, required_role="access_approver",
    )
    store = get_store()
    data = payload.model_dump()
    if user.auth_mode != "mock" or config.name != "development":
        try:
            for field in ("allowed_caller_oid", "denied_caller_oid", "group_id", "workload_app_id"):
                if data[field] is not None:
                    data[field] = str(UUID(data[field]))
        except ValueError as exc:
            raise HTTPException(422, "Use valid Entra object and application IDs.") from exc
        if data["allowed_caller_oid"] == data["denied_caller_oid"]:
            raise HTTPException(422, "Use two distinct Entra object IDs.")

    def save():
        record = {**data, "id": str(uuid4()), "created_at": utc_now_iso()}
        store.save_client_onboarding(config.name, record, actor=user.email)
        return 201, record

    result = store.idempotency.execute(
        save, actor=user.oid, action=f"client_onboarding.create:{config.name}",
        idempotency_key=str(idempotency_key), payload=data,
    )
    return result["body"]


@router.post("/{onboarding_id}/verify")
async def verify_onboarding(
    onboarding_id: UUID,
    payload: VerificationRequest,
    request: Request,
    env: str = Query(),
    x_target_environment: str = Header(),
    user: AuthenticatedUser = Depends(require_console_role("access_approver")),
):
    if payload.allowed_correlation_id == payload.denied_correlation_id:
        raise HTTPException(422, "Use distinct request correlation IDs.")
    config = resolve_and_validate_target_env(
        env_param=env, header_target_env=x_target_environment, user=user, required_role="access_approver",
    )
    store = get_store()
    records = store.read_client_onboarding(config.name, str(onboarding_id))
    if not records:
        raise HTTPException(404, "Client onboarding request not found.")
    record = records[0]
    correlation_id = get_request_correlation_id(request)

    async def check(expected: str, client_correlation_id: str):
        params = {
            "correlation_id": client_correlation_id, "caller_oid": record[f"{expected}_caller_oid"],
            "after": record["created_at"], "expected": expected,
        }
        if expected == "allowed":
            params["columns"] = record["columns"]
            if record.get("workload_app_id"):
                params["app_id"] = record["workload_app_id"]
            if record.get("group_id"):
                params["group_id"] = record["group_id"]
        return await proxy_scoped_read(
            env_param=config.name, header_target_env=x_target_environment, user=user, required_role="access_approver",
            service_key="table_data_api", downstream_path=f"/api/v1/admin/datasets/{record['dataset_id']}/onboarding-evidence",
            correlation_id=correlation_id, params=params,
        )

    allowed, denied = await asyncio.gather(
        check("allowed", payload.allowed_correlation_id), check("denied", payload.denied_correlation_id),
    )
    verified = (
        allowed.get("verified") is True and denied.get("verified") is True
        and bool(allowed.get("policy_updated_at"))
        and allowed["policy_updated_at"] == denied.get("policy_updated_at")
    )
    result = {"allowed": allowed, "denied": denied, "verified": verified}
    if verified:
        store.save_client_onboarding(config.name, {**record, "verification": {
            **result, **payload.model_dump(), "verified_at": utc_now_iso(),
        }}, actor=user.email)
    return result
