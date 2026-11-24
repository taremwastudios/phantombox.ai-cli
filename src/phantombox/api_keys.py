"""PhantomBox Core API key management for the terminal CLI.

Communicates with the Core API at https://login.phantom-illusions-studio.com:
- POST   /v1/keys      -> create an API key
- GET    /v1/keys      -> list the authenticated user's API keys
- DELETE /v1/keys/{id} -> revoke an API key

Requests carry the existing PhantomBox Identity session token as a Bearer
token — no separate login mechanism, users are never asked to authenticate
again when a valid session already exists (it is simply loaded from
IdentityCredentialStore).

Everything happens strictly inside the terminal. No browser windows or
redirects. Plaintext keys returned by the server are displayed exactly once
and are never stored or logged by the CLI.

Phantom Illusions Studio
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from rich.console import Console

from phantombox.identity import AuthClient, get_auth_base_url
from phantombox.identity_store import IdentityCredentialStore

console = Console()

CLI_VERSION = "0.1.0"

# Creation warning shown in orange (rich "orange1") right after a key is made.
CREATE_WARNING = (
    "Please copy the value of this key, you will not be able to see it again. "
    "And keep it safe, anyone with it can use your quota and other account privileges entitled to it"
)


class ApiKeyError(Exception):
    """Raised for API-key endpoint errors (auth, network, or malformed responses)."""


def _extract_bearer_error(resp: httpx.Response, default: str = "Request failed") -> str:
    """Extract a precise server error message from an HTTP response."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            for field in ("message", "error", "errors"):
                value = data.get(field)
                if value:
                    if isinstance(value, dict):
                        value = "; ".join(str(v) for v in value.values())
                    if isinstance(value, list):
                        value = "; ".join(str(v) for v in value)
                    return str(value)
    except Exception:
        pass
    text = (resp.text or "").strip()
    if text:
        return text[:300]
    return f"{default} (HTTP {resp.status_code})"


class ApiKeysClient:
    """HTTP client for the Core API key endpoints."""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 30.0) -> None:
        self.base_url = (base_url or get_auth_base_url()).rstrip("/")
        self.timeout = timeout

    def _headers(self, token: str) -> Dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": f"PhantomBox-CLI/{CLI_VERSION}",
            "X-PhantomBox-Client": "cli",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        token: str,
        json_payload: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, Any, Optional[str]]:
        """Perform one authenticated request. Returns (status, data, error)."""
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.request(method, url, json=json_payload if json_payload is not None else None, headers=self._headers(token))
        except httpx.RequestError as exc:
            return 0, None, f"Network error connecting to Core API: {exc}"

        try:
            data = resp.json()
        except Exception:
            data = None

        if resp.status_code in (200, 201, 204):
            return resp.status_code, data, None

        if resp.status_code in (401, 403):
            return resp.status_code, data, _extract_bearer_error(resp, "Session expired or unauthorized")

        return resp.status_code, data, _extract_bearer_error(resp, "Request failed")

    # ------------------------------------------------------------------
    # Endpoint wrappers
    # ------------------------------------------------------------------

    def create_key(self, token: str, name: str, expires_at: Optional[str] = None) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/keys -> create a new API key for the authenticated user.

        ``expires_at`` is optional (never expires when omitted) and is passed
        through exactly as supplied by the caller so the server receives the
        format it expects.
        """
        payload: Dict[str, Any] = {"name": name}
        if expires_at:
            payload["expires_at"] = expires_at
        status, data, err = self._request("POST", "/v1/keys", token, json_payload=payload)
        if status in (200, 201):
            return True, (data or {}), None
        return False, (data or {}), err

    def list_keys(self, token: str) -> Tuple[bool, List[Dict[str, Any]], Optional[str]]:
        """GET /v1/keys -> list the authenticated user's API keys."""
        status, data, err = self._request("GET", "/v1/keys", token)
        if status in (200, 201):
            if data is None:
                return True, [], None
            if isinstance(data, list):
                return True, data, None
            if isinstance(data, dict):
                for field in ("keys", "data", "results"):
                    if isinstance(data.get(field), list):
                        return True, data[field], None
                # Single object response: treat as a one-item list.
                return True, [data], None
            return False, [], "Malformed response: unexpected key-list format."
        return False, [], err or "Failed to retrieve API keys."

    def delete_key(self, token: str, key_id: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """DELETE /v1/keys/{id} -> revoke an API key by its ID."""
        status, data, err = self._request("DELETE", f"/v1/keys/{key_id}", token)
        if status in (200, 201, 204):
            return True, (data or {}), None
        return False, (data or {}), err


def _require_session_token() -> Optional[str]:
    """Return the stored Core session token, or None when not signed in.

    Reuses the existing identity session; no additional authentication is
    requested here. Expired/revoked tokens are surfaced to the caller, and
    network outages leave the stored token untouched.
    """
    cred = IdentityCredentialStore.load_credential()
    if not cred or not cred.get("token"):
        return None
    return cred["token"]


def _get_session_token() -> Tuple[Optional[str], Optional[str]]:
    """Validate the stored session token via GET /v1/auth/session.

    Returns (token, error):
      token set          -> session is valid, ready to call key endpoints
      (None, None)       -> not signed in
      (None, error)      -> expired/revoked session (credentials cleared)
                            or network failure (token kept)
    """
    cred = IdentityCredentialStore.load_credential()
    if not cred or not cred.get("token"):
        return None, None

    token = cred["token"]
    client = AuthClient()
    ok, _data, err = client.get_session(token)
    if ok:
        return token, None

    if err and err.startswith("Network error"):
        return None, (
            "Could not verify your session (network or server unavailable). "
            "Your saved sign-in was kept. Try again when connectivity is restored."
        )

    # Server explicitly rejected the token: expired or revoked.
    IdentityCredentialStore.revoke()
    return None, (
        "Your session has expired or was revoked. Please sign in again with "
        "`phantombox /user --signin` (or `/user --signin` inside chat)."
    )


# ----------------------------------------------------------------------
# Normalisation helpers (display fields for the line-based key table)
# ----------------------------------------------------------------------

def _key_field(key: Dict[str, Any], *names: str, default: Any = "") -> Any:
    for name in names:
        if name in key and key[name] not in (None, ""):
            return key[name]
    return default


def _format_date(value: Any) -> str:
    if value in (None, ""):
        return "Never"
    return str(value)


def _parse_expiry_date(raw: str) -> Optional[_dt.date]:
    """Parse a dd/mm/yyyy expiry date. Returns None when invalid."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        day, month, year = raw.split("/")
        return _dt.date(int(year), int(month), int(day))
    except (ValueError, TypeError):
        return None


def _expiry_to_payload(raw: str) -> Optional[str]:
    """Convert dd/mm/yyyy to ISO 8601 for the create-key payload.

    Sends midnight UTC on the chosen date. The server may accept other
    formats; ISO 8601 is unambiguous and covers the common case.
    """
    parsed = _parse_expiry_date(raw)
    if parsed is None:
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_key_prefix(raw: str) -> str:
    """Format key prefix to ph_key_.....xxxxxxxx style."""
    if not raw or raw == "-":
        return "-"
    raw = raw.strip()
    if "....." in raw or "..." in raw:
        return raw
    if raw.startswith("ph_key_"):
        suffix = raw[len("ph_key_"):]
        return f"ph_key_.....{suffix}"
    return raw


def normalize_key_record(key: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise one key record into fixed display fields."""
    key_id = str(_key_field(key, "id", "key_id", "uuid"))
    name = str(_key_field(key, "name", "label", default="-"))
    raw_prefix = str(_key_field(key, "prefix", "key_prefix", "masked_key", "key", default="-"))
    prefix = _format_key_prefix(raw_prefix)
    created = _format_date(_key_field(key, "created_at", "createdAt", "created"))
    last_used = _format_date(_key_field(key, "last_used_at", "lastUsedAt", "last_used", "last_used_at_human"))
    expires = _format_date(_key_field(key, "expires_at", "expiresAt", "expiry", "expires"))
    revoked = bool(_key_field(key, "revoked", "is_revoked", "revoked_at", "deleted_at", default=False))
    return {
        "id": key_id,
        "name": name,
        "created": created,
        "last_used": last_used,
        "expires": expires,
        "revoked": revoked,
        "prefix": prefix,
    }


def format_date_friendly(value: str) -> str:
    """dd/mm/yyyy -> '12 Mar 2026'; passes 'Never' and server strings through."""
    if not value or value == "Never":
        return value
    try:
        day, month, year = value.split("/")[:3]
        d = _dt.date(int(year), int(month), int(day))
        return d.strftime("%d %b %Y")
        # Server timestamps like 2026-03-12T10:00:00Z stay as returned.
    except Exception:
        return value


# ----------------------------------------------------------------------
# Shared rendering (used by both the CLI command and the chat command)
# ----------------------------------------------------------------------

def build_keys_table(keys: List[Dict[str, Any]]) -> Tuple[List[str], int]:
    """Build a borderless (line-free) rich-text key table.

    Columns are aligned by fixed-width padding instead of rich.table borders,
    producing text that reads like a table without lines. Returns the list of
    rendered lines and the computed key-ID column width.
    """

    def _pad(text: str, width: int) -> str:
        return text + " " * max(0, width - len(text))

    id_width = max([len("KEY ID")] + [len(k["id"]) for k in keys])
    name_width = max([len("NAME")] + [len(k["name"]) for k in keys])
    created_width = max([len("DATE CREATED")] + [len(k["created"]) for k in keys])
    expires_width = max([len("DATE EXPIRY")] + [len(k["expires"]) for k in keys])
    prefix_width = max([len("KEY PREFIX")] + [len(k["prefix"]) for k in keys])

    header = (
        _pad("KEY ID", id_width) + "  "
        + _pad("NAME", name_width) + "  "
        + _pad("DATE CREATED", created_width) + "  "
        + _pad("DATE EXPIRY", expires_width) + "  "
        + _pad("KEY PREFIX", prefix_width)
    )

    rows = []
    for key in keys:
        rows.append(
            _pad(key["id"], id_width) + "  "
            + _pad(key["name"], name_width) + "  "
            + _pad(key["created"], created_width) + "  "
            + _pad(managed_key_expiry_label(key), expires_width) + "  "
            + _pad(key["prefix"], prefix_width)
        )

    return [header] + rows, id_width


def managed_key_expiry_label(key: Dict[str, Any]) -> str:
    """Show 'Revoked' in the expiry column for revoked keys."""
    if key["revoked"]:
        return "Revoked"
    return key["expires"]


# ----------------------------------------------------------------------
# Public flows
# ----------------------------------------------------------------------

def run_keys_list(
    feedback: Callable[[str], None],
) -> bool:
    """List the authenticated user's API keys as a line-free table."""
    token, session_err = _get_session_token()
    if session_err:
        feedback(f"[bold red][ERROR][/bold red] {session_err}")
        return False
    if not token:
        feedback("[yellow]Not signed in. Run [bold]phantombox /user --signin[/bold] to authenticate first.[/yellow]")
        return False

    client = ApiKeysClient()
    try:
        ok, keys, err = client.list_keys(token)
    except Exception as exc:
        feedback(f"[bold red][ERROR][/bold red] Unexpected error: {exc}")
        return False

    if not ok:
        feedback(f"[bold red][ERROR][/bold red] {err or 'Failed to retrieve API keys.'}")
        return False

    if not keys:
        feedback("[yellow]No API keys found. Create one with [bold]phantombox --api keys create[/bold].[/yellow]")
        return True

    records = [normalize_key_record(k) for k in keys if isinstance(k, dict)]
    if not records:
        feedback("[bold red][ERROR][/bold red] Malformed response: unexpected key-list format.")
        return False

    lines, _ = build_keys_table(records)
    for line in lines:
        feedback(line)
    return True


def run_keys_create(
    ask_prompt: Callable[[str], str],
    feedback: Callable[[str], None],
) -> bool:
    """Create an API key, prompting in steps: name, then optional expiry.

    Expiry is entered as dd/mm/yyyy (validated) or blank for 'never'. On
    success the plaintext key is displayed once, exactly as returned by the
    server, followed by an orange copy-keeping warning and a green success
    message. Plaintext keys are never stored or logged by the CLI.
    """
    token, session_err = _get_session_token()
    if session_err:
        feedback(f"[bold red][ERROR][/bold red] {session_err}")
        return False
    if not token:
        feedback("[yellow]Not signed in. Run [bold]phantombox /user --signin[/bold] to authenticate first.[/yellow]")
        return False

    # Step a: key name
    name = (ask_prompt("Enter a name for the new API key:") or "").strip()
    if not name:
        feedback("[bold red][ERROR][/bold red] No key name entered. Key creation cancelled.")
        return False

    # Step b: expiry (optional, dd/mm/yyyy, blank = never)
    expiry_label = "Never"
    expires_payload: Optional[str] = None
    while True:
        raw = (ask_prompt("Expiry date (dd/mm/yyyy, or press enter for never):") or "").strip()
        if not raw:
            expires_payload = None
            expiry_label = "Never"
            break
        parsed = _parse_expiry_date(raw)
        if parsed is None:
            feedback("[bold red][ERROR][/bold red] Invalid date format. Use dd/mm/yyyy (e.g. 31/12/2026), or press enter for never.")
            continue
        if parsed < _dt.date.today():
            feedback("[bold red][ERROR][/bold red] Expiry date cannot be in the past. Use dd/mm/yyyy (e.g. 31/12/2026), or press enter for never.")
            continue
        expires_payload = _expiry_to_payload(raw)
        expiry_label = parsed.strftime("%d/%m/%Y")
        future_note = format_date_friendly(expiry_label)
        feedback(f"[dim]Expiry set for {future_note}.[/dim]")
        break

    client = ApiKeysClient()
    try:
        ok, data, err = client.create_key(token, name, expires_at=expires_payload)
    except Exception as id_exc:
        feedback(f"[bold red][ERROR][/bold red] Unexpected error: {id_exc}")
        return False

    if not ok:
        feedback(f"[bold red][ERROR][/bold red] {err or 'Key creation failed.'}")
        return False

    plaintext = None
    for field in ("api_key", "key", "token", "plaintext", "value", "secret", "full_key"):
        value = data.get(field)
        if isinstance(value, str) and value:
            plaintext = value
            break
    if not plaintext and isinstance(data.get("key"), dict):
        inner = data["key"]
        for field in ("api_key", "key", "token", "plaintext", "value", "secret", "full_key"):
            value = inner.get(field)
            if isinstance(value, str) and value:
                plaintext = value
                break

    feedback("[bold green]Key created successfully.[/bold green]")
    if plaintext:
        feedback(f"[bold green]Your API key is {plaintext}[/bold green]")
    feedback(f"[bold orange1]{CREATE_WARNING}[/bold orange1]")
    return True


def run_keys_delete(
    key_id: str,
    feedback: Callable[[str], None],
) -> bool:
    """Delete (revoke) one API key by its ID, with success/error feedback."""
    token, session_err = _get_session_token()
    if session_err:
        feedback(f"[bold red][ERROR][/bold red] {session_err}")
        return False
    if not token:
        feedback("[yellow]Not signed in. Run [bold]phantombox /user --signin[/bold] to authenticate first.[/yellow]")
        return False

    key_id = (key_id or "").strip()
    if not key_id:
        feedback("[bold red][ERROR][/bold red] No key ID provided. Usage: phantombox --api keys delete <id>")
        return False

    client = ApiKeysClient()
    try:
        ok, _data, err = client.delete_key(token, key_id)
    except Exception as exc:
        feedback(f"[bold red][ERROR][/bold red] Unexpected error: {exc}")
        return False

    if not ok:
        feedback(f"[bold red][ERROR][/bold red] {err or 'Key deletion failed.'}")
        return False

    feedback(f"[bold green]Key {key_id} deleted successfully.[/bold green]")
    return True
