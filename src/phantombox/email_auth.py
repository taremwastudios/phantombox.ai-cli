"""PhantomBox email-verification signup (auth_mode = "email").

Flow:
    1. Client POSTs /v1/auth/signup with { username, password, email }.
    2. Host generates a 6-digit code, stores it hashed with a 10-minute TTL
       alongside the (hashed) pending credentials, and emails the code to the
       address via Resend.
    3. Client POSTs /v1/auth/email/verify with { username, code }.
    4. When the right code is entered before expiry, the username/password
       record is written to the host's server config ("users") and a session
       token is returned — the user is signed in automatically.

Rate limiting (per host server):
    - 1 email request per minute
    - 5 email requests per hour
    - 30 email requests per 24 hours

Phantom Illusions Studio
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
import urllib.request
from typing import Any, Dict, Optional, Tuple

from phantombox.env import load_email_env

# ---------------------------------------------------------------------------
# Policy constants
# ---------------------------------------------------------------------------

CODE_TTL_SECONDS = 600           # verification code valid for 10 minutes
CODE_LENGTH = 6                  # 6-digit verification code
MAX_VERIFY_ATTEMPTS = 5          # wrong-code tries allowed per pending signup

RATE_LIMIT_PER_MINUTE = 1        # 1 email request per minute
RATE_LIMIT_PER_HOUR = 5          # 5 email requests per hour
RATE_LIMIT_PER_DAY = 30          # 30 email requests per 24h per host

WINDOW_MINUTE = 60
WINDOW_HOUR = 3600
WINDOW_DAY = 86400

def _valid_mailbox(mailbox: str) -> bool:
    """Domain-style mailbox check: dotted labels, no '@' inside."""
    return ("@" not in mailbox and "." in mailbox
            and all(part and not part.startswith("-") and not part.endswith("-") for part in mailbox.split(".")))


_EMAIL_RFC_RE = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$"
)


# ---------------------------------------------------------------------------
# Email validation
# ---------------------------------------------------------------------------

# The signup "email" field is the user's REGULAR email address
# (e.g. john@gmail.com). Verification codes are delivered there from the
# host's configured sender (env_email EMAIL_FROM_ADDRESS,
# e.g. PhantomBox Servers <no-reply@phantomboxai.phantom-illusions-studio.com>).


def is_valid_email(raw: str) -> Tuple[bool, str]:
    """Validate a regular user email address. Returns (ok, normalised_email)."""
    value = (raw or "").strip().lower()
    if not value or "@" not in value:
        return False, ""
    if len(value) > 254:
        return False, ""
    local, _, domain = value.partition("@")
    if not local or not domain or len(local) > 64:
        return False, ""
    if not _valid_mailbox(domain):
        return False, ""
    if not _EMAIL_RFC_RE.match(value):
        return False, ""
    return True, value


# ---------------------------------------------------------------------------
# Storage model
# ---------------------------------------------------------------------------

# email_pending_signups: {
#     username: {
#         "username", "email", "hash", "salt",        # hashed password
#         "code_hash", "expires_at", "attempts",
#         "created_at",
#     }
# }
# email_rate_log: [ { "email", "username", "ts" }, ... ]


def _hmac_hash(code: str, salt: str) -> str:
    return hmac.new(salt.encode("utf-8"), code.encode("utf-8"), hashlib.sha256).hexdigest()


def _pending(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return cfg.setdefault("email_pending_signups", {})


def _rate_log(cfg: Dict[str, Any]) -> list:
    log = cfg.get("email_rate_log")
    if not isinstance(log, list):
        log = []
        cfg["email_rate_log"] = log
    return log


def _prune_rate_log(cfg: Dict[str, Any]) -> list:
    cutoff = time.time() - WINDOW_DAY
    log = [entry for entry in _rate_log(cfg) if float(entry.get("ts", 0)) >= cutoff]
    cfg["email_rate_log"] = log
    return log


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


def check_rate_limit(cfg: Dict[str, Any]) -> Tuple[bool, str, int]:
    """Return (allowed, error_message, retry_after_seconds)."""
    now = time.time()
    log = _prune_rate_log(cfg)

    def _seconds_since(index: int) -> float:
        return now - float(log[index].get("ts", 0)) if len(log) > index else float("inf")

    if len(log) >= RATE_LIMIT_PER_DAY:
        wait = int(WINDOW_DAY - _seconds_since(RATE_LIMIT_PER_DAY - 1))
        if wait > 0:
            return False, (
                "Daily email limit reached (30 requests per 24 hours). "
                f"Try again in {max(wait // 3600, 1)} hour(s)."
            ), wait

    if len(log) >= RATE_LIMIT_PER_HOUR:
        wait = int(WINDOW_HOUR - _seconds_since(RATE_LIMIT_PER_HOUR - 1))
        if wait > 0:
            return False, (
                "Hourly email limit reached (5 requests per hour). "
                f"Try again in {max(wait // 60, 1)} minute(s)."
            ), wait

    if log:
        wait = int(WINDOW_MINUTE - _seconds_since(0))
        if wait > 0:
            return False, (
                "Please wait before requesting another verification code "
                f"(1 request per minute). Try again in {wait}s."
            ), wait

    return True, "", 0


def record_rate_event(cfg: Dict[str, Any], email: str, username: str) -> None:
    _rate_log(cfg).append({"email": email, "username": username, "ts": time.time()})


# ---------------------------------------------------------------------------
# Resend delivery
# ---------------------------------------------------------------------------


def _resend_config() -> Dict[str, str]:
    import os
    env = dict(load_email_env())
    # Real environment variables take precedence over the env_email file.
    for key in ("RESEND_API_KEY", "EMAIL_FROM_ADDRESS", "EMAIL_REPLY_TO",
                "RESEND_API_URL", "EMAIL_DEBUG_PRINT_CODE", "EMAIL_CODE_TTL_SECONDS"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return {
        "api_key": env.get("RESEND_API_KEY", ""),
        "from": env.get("EMAIL_FROM_ADDRESS", "PhantomBox <no-reply@phantom-illusions-studio.com>"),
        "reply_to": env.get("EMAIL_REPLY_TO", ""),
        "url": env.get("RESEND_API_URL", "https://api.resend.com/emails"),
        "debug": env.get("EMAIL_DEBUG_PRINT_CODE", "false").lower() == "true",
        "ttl": env.get("EMAIL_CODE_TTL_SECONDS", str(CODE_TTL_SECONDS)),
    }


def send_verification_email(email: str, code: str, server_name: str = "PhantomBox") -> Tuple[bool, str]:
    """Deliver the 6-digit code through Resend. Returns (ok, error)."""
    conf = _resend_config()
    minutes = max(1, int(conf.get("ttl", str(CODE_TTL_SECONDS))) // 60)

    subject = f"{server_name} — your verification code"
    body = (
        f"Your {server_name} verification code is:\n\n"
        f"    {code}\n\n"
        f"This code is valid for {minutes} minutes. "
        "If you did not request it, you can safely ignore this email.\n\n"
        "— Phantom Illusions Studio"
    )

    if conf["debug"]:
        # Local testing without a Resend key.
        print(f"[email-auth] verification code for {email}: {code}")
        return True, ""

    if not conf["api_key"] or conf["api_key"].startswith("re_xxxx"):
        return False, "Email service is not configured. Ask the host to fill in the env_email file."

    payload = {
        "from": conf["from"],
        "to": [email],
        "subject": subject,
        "text": body,
    }
    if conf["reply_to"]:
        payload["reply_to"] = conf["reply_to"]

    request = urllib.request.Request(
        conf["url"],
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {conf['api_key']}",
            "Content-Type": "application/json",
            "User-Agent": "PhantomBox-Server/1.0 (Windows; x64) curl/8.7.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if 200 <= response.status < 300:
                return True, ""
            return False, f"Email service returned HTTP {response.status}."
    except Exception as exc:  # network failure, auth failure, etc.
        return False, f"Email service error: {exc}"


# ---------------------------------------------------------------------------
# Public operations
# ---------------------------------------------------------------------------


def email_signup_request(
    get_server_config,
    save_server_config,
    username: str,
    password: str,
    raw_email: str,
    server_name: str = "PhantomBox",
) -> Dict[str, Any]:
    """Start email-verified signup. Returns an HTTP-oriented result dict."""
    username = (username or "").strip()
    password = password or ""
    ok, mailbox = is_valid_email(raw_email)

    if not username or not password:
        return {"status": 400, "error": "Bad Request",
                "message": "username and password are required."}
    if not ok:
        return {"status": 422, "error": "Invalid email",
                "message": "Please enter a valid email address, e.g. john@gmail.com."}

    cfg = get_server_config()
    users = cfg.get("users", {})
    pending = _pending(cfg)

    if username in users or username in pending:
        return {"status": 409, "error": "Conflict",
                "message": f"Username '{username}' is already taken on this server."}

    allowed, message, _retry = check_rate_limit(cfg)
    if not allowed:
        return {"status": 429, "error": "Too Many Requests", "message": message}

    code = "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))
    salt = secrets.token_hex(16)

    from phantombox.server import hash_password
    pw_hash, pw_salt = hash_password(password)

    ttl = int(_resend_config().get("ttl", str(CODE_TTL_SECONDS)) or CODE_TTL_SECONDS)
    pending[username] = {
        "username": username,
        "email": mailbox,
        "hash": pw_hash,
        "salt": pw_salt,
        "code_hash": _hmac_hash(code, salt),
        "code_salt": salt,
        "expires_at": time.time() + ttl,
        "attempts": 0,
        "created_at": time.time(),
    }
    record_rate_event(cfg, mailbox, username)
    save_server_config(cfg)

    sent, error = send_verification_email(mailbox, code, server_name)
    if not sent:
        # Do not leave a pending record the user can never complete.
        cfg = get_server_config()
        _pending(cfg).pop(username, None)
        save_server_config(cfg)
        return {"status": 502, "error": "Email delivery failed",
                "message": error or "Could not send the verification email. Try again later."}

    return {
        "status": 200,
        "payload": {
            "status": "verification_sent",
            "message": f"A 6-digit verification code was sent to {mailbox}. "
                       "It is valid for 10 minutes.",
            "email": mailbox,
            "expires_in_seconds": ttl,
        },
    }


def email_signup_verify(
    get_server_config,
    save_server_config,
    username: str,
    code: str,
) -> Dict[str, Any]:
    """Verify the code. On success the user record is created and a session
    token should be issued by the caller (returns 'authenticated')."""
    username = (username or "").strip()
    code = (code or "").strip()

    if not username or not code:
        return {"status": 400, "error": "Bad Request",
                "message": "username and code are required."}

    cfg = get_server_config()
    pending = _pending(cfg)
    record = pending.get(username)
    if not record:
        return {"status": 404, "error": "Not Found",
                "message": "No pending email verification for this username. Start signup again."}

    if time.time() > float(record.get("expires_at", 0)):
        pending.pop(username, None)
        save_server_config(cfg)
        return {"status": 410, "error": "Code expired",
                "message": "The verification code has expired (10 minutes). Start signup again."}

    if int(record.get("attempts", 0)) >= MAX_VERIFY_ATTEMPTS:
        pending.pop(username, None)
        save_server_config(cfg)
        return {"status": 429, "error": "Too many attempts",
                "message": "Too many wrong codes. Start signup again to receive a new code."}

    record["attempts"] = int(record.get("attempts", 0)) + 1

    supplied = _hmac_hash(code, str(record.get("code_salt", "")))
    if not hmac.compare_digest(supplied, str(record.get("code_hash", ""))):
        save_server_config(cfg)
        remaining = max(0, MAX_VERIFY_ATTEMPTS - int(record["attempts"]))
        return {"status": 401, "error": "Invalid code",
                "message": f"Wrong verification code. {remaining} attempt(s) remaining."}

    # Correct code within the 10-minute window: promote to a real user.
    pending.pop(username, None)
    cfg.setdefault("users", {})[username] = {
        "username": username,
        "hash": record["hash"],
        "salt": record["salt"],
        "email": record.get("email", ""),
        "created_at": record.get("created_at", time.time()),
        "verified_email": True,
    }
    save_server_config(cfg)

    return {
        "status": 200,
        "payload": {
            "status": "authenticated",
            "username": username,
            "message": "Email verified. You are signed in.",
        },
    }


def email_pending_status(get_server_config, username: str) -> Dict[str, Any]:
    """Optional helper: is this username awaiting email verification?"""
    record = _pending(get_server_config()).get((username or "").strip())
    if not record:
        return {"pending": False}
    return {
        "pending": True,
        "email": record.get("email", ""),
        "expires_at": record.get("expires_at", 0),
        "attempts_remaining": max(0, MAX_VERIFY_ATTEMPTS - int(record.get("attempts", 0))),
    }
