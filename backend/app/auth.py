"""Conversational RBAC: RFC 6238 TOTP verification, signed role tokens, and FastAPI guards."""

import base64
from collections.abc import Callable
import hashlib
import hmac
import json
import os
import secrets
import struct
import sys
import time
from typing import Literal
from urllib.parse import quote

from fastapi import Depends, Header, HTTPException

Role = Literal["customer", "operator", "manager"]
StaffRole = Literal["operator", "manager"]

VALID_ROLES: frozenset[str] = frozenset({"customer", "operator", "manager"})
DEFAULT_OPERATOR_TOTP_SECRET = "JBSWY3DPEHPK3PXP"
DEFAULT_MANAGER_TOTP_SECRET = "JBSWY3DPEHPK3PXQ"
DEFAULT_TOKEN_TTL_SECONDS = 8 * 3600

TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1

_EPHEMERAL_SECRET = secrets.token_hex(32)


def _get_signing_secret() -> bytes:
    configured = os.getenv("RBAC_SECRET_KEY", "").strip()
    secret = configured if configured else _EPHEMERAL_SECRET
    return secret.encode("utf-8")


def generate_totp_secret() -> str:
    """Generate a 160-bit random Base32 TOTP secret (without trailing padding)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _normalize_base32_secret(secret: str) -> str:
    return secret.strip().replace(" ", "").replace("-", "").upper()


def get_totp_secret(target_role: StaffRole) -> str:
    """Return the normalized Base32 TOTP secret configured for ``target_role``."""
    if target_role == "operator":
        raw = os.getenv("OPERATOR_TOTP_SECRET", "").strip() or DEFAULT_OPERATOR_TOTP_SECRET
    else:
        raw = os.getenv("MANAGER_TOTP_SECRET", "").strip() or DEFAULT_MANAGER_TOTP_SECRET
    return _normalize_base32_secret(raw)


def _decode_base32_secret(secret: str) -> bytes:
    cleaned = _normalize_base32_secret(secret)
    if not cleaned:
        raise ValueError("TOTP secret must not be empty")
    padded = cleaned + ("=" * (-len(cleaned) % 8))
    return base64.b32decode(padded, casefold=True)


def compute_totp(
    secret: str,
    for_time: float | None = None,
    period: int = TOTP_PERIOD_SECONDS,
    digits: int = TOTP_DIGITS,
) -> str:
    """Compute a 6-digit RFC 6238 TOTP code for ``secret`` at ``for_time``."""
    key = _decode_base32_secret(secret)
    timestamp = time.time() if for_time is None else for_time
    counter = int(timestamp // period)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**digits)).zfill(digits)


def verify_totp(
    target_role: StaffRole,
    code: str,
    for_time: float | None = None,
    window: int = TOTP_WINDOW,
) -> bool:
    """Verify a 6-digit TOTP code against ``target_role``'s secret within ±window steps."""
    cleaned = code.strip().replace(" ", "").replace("-", "")
    if len(cleaned) != TOTP_DIGITS or not cleaned.isdigit():
        return False

    secret = get_totp_secret(target_role)
    try:
        _decode_base32_secret(secret)
    except Exception:
        return False

    base_time = time.time() if for_time is None else for_time
    for delta in range(-window, window + 1):
        candidate = compute_totp(secret, for_time=base_time + delta * TOTP_PERIOD_SECONDS)
        if hmac.compare_digest(cleaned, candidate):
            return True
    return False


def build_otpauth_uri(
    target_role: StaffRole,
    secret: str | None = None,
    issuer: str = "LanguageCRM",
) -> str:
    """Build a standard otpauth:// URI for Google Authenticator / Authy."""
    resolved_secret = _normalize_base32_secret(secret) if secret else get_totp_secret(target_role)
    label = quote(f"{issuer}:{target_role}")
    issuer_q = quote(issuer)
    return (
        f"otpauth://totp/{label}"
        f"?secret={resolved_secret}&issuer={issuer_q}&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
    )


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def issue_role_token(role: Role, ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS) -> str:
    """Issue an HMAC-SHA256 signed token encoding the verified role and expiry."""
    payload = {"role": role, "exp": int(time.time()) + ttl_seconds}
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(_get_signing_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_role_token(token: str) -> Role | None:
    """Verify token signature and expiry; return the Role or None if invalid."""
    if not token or "." not in token:
        return None
    parts = token.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    expected_sig = hmac.new(
        _get_signing_secret(), payload_b64.encode("ascii"), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(sig_b64, _b64url_encode(expected_sig)):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    role = payload.get("role")
    exp = payload.get("exp")
    if role not in VALID_ROLES or not isinstance(exp, int):
        return None
    if exp <= int(time.time()):
        return None
    return role  # type: ignore[return-value]


def get_current_role(authorization: str | None = Header(default=None)) -> Role:
    """Resolve the active role from Authorization: Bearer <token>, defaulting to 'customer'."""
    if authorization is None or not authorization.strip():
        return "customer"
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")
    role = verify_role_token(token.strip())
    if role is None:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")
    return role


def require_roles(*allowed: Role) -> Callable[..., Role]:
    """Build a FastAPI dependency enforcing that the caller holds one of ``allowed`` roles."""

    def _dependency(
        authorization: str | None = Header(default=None),
        role: Role = Depends(get_current_role),
    ) -> Role:
        if role in allowed:
            return role
        if authorization is None or not authorization.strip():
            raise HTTPException(status_code=401, detail="Authentication required")
        raise HTTPException(status_code=403, detail="Insufficient permissions for this action")

    return _dependency


def _cli() -> None:
    """Print otpauth:// URIs and current 6-digit TOTP codes (pass --new for fresh secrets)."""
    if "--new" in sys.argv[1:]:
        print(f"OPERATOR_TOTP_SECRET={generate_totp_secret()}")
        print(f"MANAGER_TOTP_SECRET={generate_totp_secret()}")
        return

    for role_name in ("operator", "manager"):
        secret = get_totp_secret(role_name)  # type: ignore[arg-type]
        code = compute_totp(secret)
        uri = build_otpauth_uri(role_name, secret=secret)  # type: ignore[arg-type]
        print(f"[{role_name}]")
        print(f"  secret: {secret}")
        print(f"  code:   {code}")
        print(f"  uri:    {uri}")


if __name__ == "__main__":
    _cli()
