"""Verify Supabase user access tokens against the configured project's public keys."""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit
from uuid import UUID

import jwt
import httpx
from fastapi import HTTPException

from backend.config import Settings


@dataclass(frozen=True, slots=True)
class Identity:
    owner: str = ""
    session: str = ""
    issued: int = 0


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.issuer = settings.supabase_url + "/auth/v1"
        self.keys = None
        try:
            url = urlsplit(settings.supabase_url)
        except ValueError:
            return
        if url.scheme == "https" and url.hostname and not any(
            (url.username, url.password, url.path, url.query, url.fragment)
        ):
            self.keys = jwt.PyJWKClient(self.issuer + "/.well-known/jwks.json", timeout=5)

    def identity(self, token: str | None) -> Identity:
        if self.settings.auth_mode == "local":
            return Identity()
        if self.keys is None:
            raise HTTPException(503, "Configure the Supabase project before signing in.")
        unauthorized = HTTPException(401, "Sign in to access Image Translate.", {"WWW-Authenticate": "Bearer"})
        if not token or len(token) > 8192:
            raise unauthorized
        try:
            if jwt.get_unverified_header(token).get("alg") not in {"ES256", "RS256"}:
                raise unauthorized
            key = self.keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token, key.key, algorithms=[key.algorithm_name], issuer=self.issuer, audience="authenticated",
                options={"require": ["exp", "iat", "iss", "aud", "sub", "session_id"]},
            )
            if claims.get("role") != "authenticated" or claims.get("is_anonymous") is True:
                raise unauthorized
            session = str(UUID(claims["session_id"]))
            owner = str(UUID(claims["sub"]))
        except jwt.PyJWKClientConnectionError as error:
            raise HTTPException(503, "The sign-in provider is temporarily unavailable.") from error
        except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as error:
            raise unauthorized from error
        if self.settings.require_mfa and claims.get("aal") != "aal2":
            raise HTTPException(403, "Complete authenticator verification to access your workspace.")
        return Identity(owner, session, int(claims["iat"]))

    def confirmed_email(self, token: str, owner: str) -> str:
        publishable_key = self.settings.supabase_publishable_key
        if self.keys is None or not publishable_key.startswith("sb_publishable_"):
            raise HTTPException(503, "Configure the Supabase publishable key before accepting registrations.")
        try:
            with httpx.Client(base_url=self.issuer, headers={"apikey": publishable_key}, timeout=8) as client:
                response = client.get("user", headers={"Authorization": f"Bearer {token}"})
                if response.status_code in {401, 403}:
                    raise HTTPException(401, "Sign in again to finish registration.", {"WWW-Authenticate": "Bearer"})
                response.raise_for_status()
                user = response.json()
                provider = client.get("settings")
                provider.raise_for_status()
                provider_settings = provider.json()
                if not isinstance(provider_settings, dict) or provider_settings.get("mailer_autoconfirm") is not False:
                    raise HTTPException(503, "Enable Confirm Email in Supabase before accepting registrations.")
        except (httpx.HTTPError, ValueError) as error:
            raise HTTPException(503, "Could not verify your email with Supabase. Try again shortly.") from error

        if not isinstance(user, dict):
            raise HTTPException(503, "Supabase returned an invalid account record.")
        email = user.get("email")
        if (user.get("id") != owner or user.get("is_anonymous") or not user.get("email_confirmed_at") or
                not isinstance(email, str) or len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)):
            raise HTTPException(403, "Confirm your email before joining the workspace.")
        return email.strip().lower()
