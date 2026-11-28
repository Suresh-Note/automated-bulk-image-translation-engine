"""Admin-only member management for the local workspace."""

import re
import sqlite3
from threading import Lock
from typing import Annotated, Callable
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from backend.config import Settings
from backend.database import Database, MemberLimitError


class NewMember(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str | None = Field(default=None, min_length=12, max_length=128)
    user_id: UUID | None = None


class MemberUpdate(BaseModel):
    enabled: bool | None = None
    monthly_quota: int | None = Field(default=None, ge=1, le=1000000)


class PasswordUpdate(BaseModel):
    password: str = Field(min_length=12, max_length=128)


class PriorityUpdate(BaseModel):
    priority: int = Field(ge=0, le=2)


def member_router(settings: Settings, database: Callable[[], Database], require_admin: Callable) -> APIRouter:
    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
    changes = Lock()

    def provider(method: str, path: str, payload: dict | None = None) -> dict:
        if not settings.supabase_secret_key.startswith("sb_secret_"):
            raise HTTPException(503, "Set SUPABASE_SECRET_KEY on the server to manage Supabase accounts.")
        origin = urlsplit(settings.supabase_url)
        if origin.scheme != "https" or not origin.hostname or any((origin.username, origin.password, origin.path, origin.query, origin.fragment)):
            raise HTTPException(503, "Check the Supabase project URL.")
        try:
            response = httpx.request(method, settings.supabase_url + "/auth/v1/admin/users" + path,
                                     headers={"apikey": settings.supabase_secret_key}, json=payload, timeout=15)
        except httpx.HTTPError as error:
            raise HTTPException(503, "Supabase account management is temporarily unavailable.") from error
        if response.status_code == 404:
            raise HTTPException(404, "Supabase user not found.")
        if response.status_code in {409, 422}:
            raise HTTPException(409, "Supabase rejected the account details. For an existing account, use its user ID.")
        if not response.is_success:
            raise HTTPException(503, "Supabase declined the admin request. Check the server secret key and provider settings.")
        details = response.json()
        return details.get("user", details)

    @router.get("")
    def dashboard() -> dict:
        return {**database().dashboard(settings.admin_user_id), "capacity": settings.member_capacity,
                "account_management": bool(settings.supabase_secret_key.startswith("sb_secret_"))}

    @router.post("/members", status_code=201)
    def add(data: NewMember) -> dict:
        email = data.email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise HTTPException(422, "Enter a valid email address.")
        if (data.user_id is None) == (data.password is None):
            raise HTTPException(422, "Enter a password for a new account or the ID of an existing account.")
        if data.user_id and str(data.user_id) == settings.admin_user_id:
            raise HTTPException(409, "This ID is the workspace administrator.")
        with changes:
            members = database().dashboard()["members"]
            if any(row["email"].casefold() == email for row in members):
                raise HTTPException(409, "This email is already on the member list.")
            if sum(row["enabled"] for row in members) >= settings.member_capacity:
                raise HTTPException(409, "Member capacity has been reached.")
            user = (provider("GET", f"/{data.user_id}") if data.user_id else
                    provider("POST", "", {"email": email, "password": data.password, "email_confirm": True}))
            try:
                owner = str(UUID(user["id"]))
            except (ValueError, KeyError, TypeError) as error:
                raise HTTPException(503, "Supabase returned an invalid user record.") from error
            if owner == settings.admin_user_id or user.get("email", "").casefold() != email or (data.user_id and owner != str(data.user_id)):
                raise HTTPException(409, "The Supabase account does not match the member details.")
            try:
                database().add_member(owner, email, settings.default_monthly_quota, settings.member_capacity)
            except (sqlite3.IntegrityError, MemberLimitError) as error:
                raise HTTPException(409, "Could not add this member. Check the email and available capacity.") from error
        return {"id": owner}

    @router.patch("/members/{user_id}")
    def update(user_id: UUID, data: MemberUpdate) -> dict:
        with changes:
            try:
                if not database().update_member(str(user_id), data.enabled, data.monthly_quota, settings.member_capacity):
                    raise HTTPException(404, "Member not found.")
            except MemberLimitError as error:
                raise HTTPException(409, str(error)) from error
        return {"ok": True}

    @router.post("/members/{user_id}/password")
    def reset(user_id: UUID, data: PasswordUpdate) -> dict:
        with changes:
            if str(user_id) == settings.admin_user_id or database().member(str(user_id)) is None:
                raise HTTPException(404, "Member not found.")
            provider("PUT", f"/{user_id}", {"password": data.password})
            database().reset_member_sessions(str(user_id))
        return {"ok": True}

    @router.patch("/jobs/{job_id}/priority")
    def priority(job_id: Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")], data: PriorityUpdate) -> dict:
        if not database().set_priority(job_id, data.priority):
            raise HTTPException(409, "Priority can only be changed while the batch is waiting or active.")
        return {"ok": True}

    return router
