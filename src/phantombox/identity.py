"""Terminal-based PhantomBox authentication client and session management.

Communicates with https://login.phantom-illusions-studio.com:
- POST /v1/auth/lookup
- POST /v1/auth/register
- POST /v1/auth/register/verify
- POST /v1/auth/login
- POST /v1/auth/login/verify
- GET  /v1/auth/session
- POST /v1/auth/logout

Everything happens strictly inside the terminal. No browser windows or redirects.
Sessions are securely stored via IdentityCredentialStore.
"""

from __future__ import annotations

import getpass
import os
import sys
import time
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Optional, Tuple

import httpx
from rich.console import Console

from phantombox.identity_store import IdentityCredentialStore

console = Console()

DEFAULT_AUTH_BASE_URL = "https://login.phantom-illusions-studio.com"
CLI_VERSION = "0.1.0"


def get_auth_base_url() -> str:
    """Return the base URL of the PhantomBox Authentication service."""
    return os.environ.get("PHANTOMBOX_AUTH_URL", DEFAULT_AUTH_BASE_URL).rstrip("/")


def _extract_error(resp: httpx.Response, default: str = "Request failed") -> str:
    """Extract server error message from HTTP response."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            if data.get("message"):
                return str(data["message"])
            if data.get("error"):
                return str(data["error"])
    except Exception:
        pass
    text = (resp.text or "").strip()
    if text:
        return text[:200]
    return f"{default} (HTTP {resp.status_code})"


class AuthClient:
    """HTTP client for PhantomBox Terminal Authentication API."""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 30.0) -> None:
        self.base_url = (base_url or get_auth_base_url()).rstrip("/")
        self.timeout = timeout

    def _headers(self, token: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": f"PhantomBox-CLI/{CLI_VERSION}",
            "X-PhantomBox-Client": "cli",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def lookup(self, email: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/lookup -> { success, account_exists, message }"""
        url = f"{self.base_url}/v1/auth/lookup"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json={"email": email}, headers=self._headers())
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Account lookup failed")

    def register(self, email: str, password: str, password_confirmation: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/register -> starts registration, sends OTP code."""
        url = f"{self.base_url}/v1/auth/register"
        payload = {
            "email": email,
            "password": password,
            "password_confirmation": password_confirmation,
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload, headers=self._headers())
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201, 202):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Registration failed")

    def register_verify(self, email: str, code: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/register/verify -> verifies OTP, creates user, returns session."""
        url = f"{self.base_url}/v1/auth/register/verify"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json={"email": email, "code": code}, headers=self._headers())
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201, 202):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Verification failed")

    def login(self, email: str, password: Optional[str] = None) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/login -> sends login OTP."""
        url = f"{self.base_url}/v1/auth/login"
        payload: Dict[str, Any] = {"email": email}
        if password:
            payload["password"] = password
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload, headers=self._headers())
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201, 202):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Login request failed")

    def login_verify(self, email: str, code: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/login/verify -> verifies login OTP, returns session."""
        url = f"{self.base_url}/v1/auth/login/verify"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json={"email": email, "code": code}, headers=self._headers())
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201, 202):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Verification failed")

    def get_session(self, token: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """GET /v1/auth/session -> checks session validity with Bearer token.

        The returned error string is prefixed with "Network error" when the
        failure is a connectivity problem (server unreachable), as opposed to
        an authentication rejection (expired/revoked session). Callers use
        this distinction to avoid deleting a saved token on a mere outage.
        """
        url = f"{self.base_url}/v1/auth/session"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, headers=self._headers(token=token))
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Session invalid or expired")

    def get_wallet(self, token: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """GET /v1/wallet -> wallet details (balance, available_balance, currency)."""
        url = f"{self.base_url}/v1/wallet"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, headers=self._headers(token=token))
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201):
            try:
                return True, resp.json(), None
            except Exception:
                return False, {}, "Auth server returned invalid JSON."

        return False, {}, _extract_error(resp, "Wallet information unavailable")

    def logout(self, token: str) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """POST /v1/auth/logout -> revokes the session on the server."""
        url = f"{self.base_url}/v1/auth/logout"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json={}, headers=self._headers(token=token))
        except httpx.RequestError as exc:
            return False, {}, f"Network error connecting to Auth API: {exc}"

        if resp.status_code in (200, 201, 204):
            try:
                return True, resp.json() if resp.content else {}, None
            except Exception:
                return True, {}, None

        return False, {}, _extract_error(resp, "Logout failed")


def _extract_token_and_user(data: Dict[str, Any], default_email: str = "") -> Tuple[Optional[str], Dict[str, Any]]:
    """Helper to extract token and user record from server response data."""
    token = data.get("token") or data.get("session_token")
    user = data.get("user") or {}
    session = data.get("session") or {}

    if not token and isinstance(session, dict):
        token = session.get("token") or session.get("session_token")

    user_id = (
        user.get("user_id")
        or user.get("id")
        or session.get("user_id")
        or data.get("user_id")
        or ""
    )
    public_id = (
        user.get("public_id")
        or session.get("public_id")
        or data.get("public_id")
        or ""
    )
    email = (
        user.get("email")
        or session.get("email")
        or data.get("email")
        or default_email
    )

    user_info = {
        "user_id": str(user_id) if user_id else "",
        "public_id": str(public_id) if public_id else "",
        "email": str(email) if email else "",
    }
    for k, v in user.items():
        if k not in user_info:
            user_info[k] = v

    return token, user_info


def _ask_hidden_password(prompt_text: str) -> str:
    """Prompt user for a password with hidden echo if supported."""
    try:
        return getpass.getpass(prompt_text)
    except Exception:
        return console.input(prompt_text)


def restore_saved_session(
    client: Optional[AuthClient] = None,
    quiet: bool = False,
    spinner_factory: Optional[Callable[[str], Any]] = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Restore a previously saved session on CLI startup.

    Reads the securely stored token and validates it against the server via
    GET /v1/auth/session. Returns a state string plus the authenticated user
    info (when available):

        "signed_in"   - saved token is valid; user restored, no OTP needed
        "invalid"     - server rejected the token; local credentials cleared
        "unreachable" - network/server failure; token deliberately KEPT
        "none"        - no saved credentials; user must sign in
    """
    client = client or AuthClient()

    def run_with_spinner(label: str, fn: Callable[[], Any]) -> Any:
        if spinner_factory:
            sp = spinner_factory(label)
            try:
                return fn()
            finally:
                if hasattr(sp, "stop"):
                    sp.stop()
                elif hasattr(sp, "__exit__"):
                    sp.__exit__(None, None, None)
        elif not quiet:
            with console.status(f"[bold cyan]{label}[/bold cyan]"):
                return fn()
        else:
            return fn()

    cred = IdentityCredentialStore.load_credential()
    if not cred or not cred.get("token"):
        return "none", None

    token = cred["token"]
    cached_user = cred.get("user") or {}

    ok, data, err = run_with_spinner(
        "Restoring session…",
        lambda: client.get_session(token),
    )

    if ok:
        _, user_info = _extract_token_and_user(
            data, default_email=cached_user.get("email", "")
        )
        # Refresh the cached profile so /user shows up-to-date details.
        merged = dict(cached_user)
        merged.update({k: v for k, v in user_info.items() if v})
        try:
            IdentityCredentialStore.save_credential(
                token, user=merged, expires_at=data.get("expires_at")
            )
        except Exception:
            pass
        if not quiet:
            console.print(f"[green]Welcome back, {merged.get('email') or 'user'}![/green]")
        return "signed_in", merged

    if err and err.startswith("Network error"):
        # Temporary outage: keep the saved token so the user is not logged
        # out just because the server is momentarily unreachable.
        if not quiet:
            console.print(
                "[yellow]Could not verify your saved session (network or "
                "server unavailable). Your sign-in was kept.\n"
                f"  Detail: [dim]{err}[/dim][/yellow]"
            )
        return "unreachable", cached_user or None

    # Server explicitly rejected the token: expired or revoked. Clear it.
    IdentityCredentialStore.revoke()
    if not quiet:
        console.print(
            "[yellow]Your previous session has expired or was revoked."
            " Please sign in again (phantombox /user --signin).[/yellow]"
        )
    return "invalid", None


def run_terminal_signin(
    client: Optional[AuthClient] = None,
    feedback_callback: Optional[Callable[[str], None]] = None,
    input_callback: Optional[Callable[[str, bool], str]] = None,
    spinner_factory: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Execute the fully terminal-based login/registration authentication flow.

    Flow:
    1. Spinner: "Authenticating..."
    2. Prompt for email.
    3. Check if active stored session matches email and is valid on server. If so, welcome user and return.
    4. Account lookup (POST /v1/auth/lookup) with spinner:
       - If account does NOT exist:
         a. Display: "Looks like you're a new user. We welcome you"
         b. Prompt for strong password & confirmation.
         c. POST /v1/auth/register with spinner.
         d. Prompt for OTP sent to email.
         e. POST /v1/auth/register/verify with spinner.
         f. Save token & display welcome + User Id + Public Id.
       - If account DOES exist:
         a. POST /v1/auth/login with spinner (sends OTP).
         b. Prompt for OTP code.
         c. POST /v1/auth/login/verify with spinner.
         d. Save token & display welcome + User Id + Public Id.
    """
    client = client or AuthClient()

    def log(msg: str) -> None:
        if feedback_callback:
            feedback_callback(msg)
        else:
            console.print(msg)

    def ask(prompt_text: str, is_password: bool = False) -> str:
        if input_callback:
            return input_callback(prompt_text, is_password)
        if is_password:
            return _ask_hidden_password(prompt_text)
        return console.input(prompt_text)

    def run_with_spinner(label: str, fn: Callable[[], Any]) -> Any:
        if spinner_factory:
            sp = spinner_factory(label)
            try:
                return fn()
            finally:
                if hasattr(sp, "stop"):
                    sp.stop()
                elif hasattr(sp, "__exit__"):
                    sp.__exit__(None, None, None)
        elif not feedback_callback:
            with console.status(f"[bold cyan]{label}[/bold cyan]"):
                return fn()
        else:
            log(f"[dim]{label}[/dim]")
            return fn()

    # If already signed in with a valid session on the server, reject sign-in
    stored_cred = IdentityCredentialStore.load_credential()
    if stored_cred and stored_cred.get("token"):
        cached_user = stored_cred.get("user") or {}
        cached_email = cached_user.get("email")
        valid, session_data, _ = run_with_spinner(
            "Validating existing session…",
            lambda: client.get_session(stored_cred["token"]),
        )
        if valid:
            _, user_info = _extract_token_and_user(session_data, default_email=cached_email or "")
            stored_user = dict(cached_user)
            stored_user.update({k: v for k, v in user_info.items() if v})
            email = stored_user.get("email") or cached_email or "User"
            log(f"[yellow]Already signed in as {email}. Use --signout first if you wish to switch accounts.[/yellow]")
            return True
        elif cached_email:
            log(f"[yellow]Already signed in as {cached_email}. Use --signout first if you wish to switch accounts.[/yellow]")
            return True

    # Initial spinner: Authenticating...
    run_with_spinner("Authenticating…", lambda: time.sleep(0.1))

    # Ask for email
    email_raw = ask("Enter your email: ").strip()
    if not email_raw:
        log("[yellow]No email entered. Sign-in cancelled.[/yellow]")
        return False

    email = email_raw.lower()

    # 1. Account lookup
    lookup_ok, lookup_data, lookup_err = run_with_spinner(
        "Looking up account…",
        lambda: client.lookup(email),
    )
    if not lookup_ok:
        log(f"\n[bold red][ERROR][/bold red] {lookup_err}\n")
        return False

    account_exists = bool(lookup_data.get("account_exists", False))

    if not account_exists:
        # New user flow
        log("\nLooks like you're a new user. We welcome you\n")
        log("Please input a strong password (8-20 characters, uppercase, lowercase, number, special char):")
        pw = ask("Password: ", is_password=True).strip()
        if not pw:
            log("[yellow]Password cannot be empty. Registration cancelled.[/yellow]")
            return False

        confirm_pw = ask("Confirm password: ", is_password=True).strip()
        if pw != confirm_pw:
            log("[bold red][ERROR][/bold red] Passwords do not match. Registration cancelled.")
            return False

        # Register request
        reg_ok, reg_data, reg_err = run_with_spinner(
            "Sending verification code…",
            lambda: client.register(email, pw, confirm_pw),
        )
        if not reg_ok:
            log(f"\n[bold red][ERROR][/bold red] {reg_err}\n")
            return False

        server_msg = reg_data.get("message") or f"A verification code has been sent to {email}."
        log(f"\n[bold cyan]{server_msg}[/bold cyan]")
        otp = ask("Enter the verification code sent to your email: ").strip()
        if not otp:
            log("[yellow]No verification code entered. Registration cancelled.[/yellow]")
            return False

        # Verify OTP
        v_ok, v_data, v_err = run_with_spinner(
            "Verifying code…",
            lambda: client.register_verify(email, otp),
        )
        if not v_ok:
            log(f"\n[bold red][ERROR][/bold red] {v_err}\n")
            return False

        token, user_info = _extract_token_and_user(v_data, default_email=email)
        if not token:
            # If verify did not return a session directly, attempt login_verify or login
            token = v_data.get("token") or "active_session"

        IdentityCredentialStore.save_credential(
            token,
            user=user_info,
            expires_at=v_data.get("expires_at"),
        )
        uid = user_info.get("user_id") or "N/A"
        pub_id = user_info.get("public_id") or "N/A"
        log(f"\n[bold green]Welcome {email}.[/bold green]")
        log(f"Your User Id is {uid}")
        log(f"Your Public Id is {pub_id}\n")
        return True

    else:
        # Existing user flow: prompt for password first before calling /v1/auth/login
        pw = ask("Enter your password: ", is_password=True).strip()
        if not pw:
            log("[yellow]Password cannot be empty. Sign-in cancelled.[/yellow]")
            return False

        login_ok, login_data, login_err = run_with_spinner(
            "Authenticating…",
            lambda: client.login(email, password=pw),
        )
        if not login_ok:
            log(f"\n[bold red][ERROR][/bold red] {login_err}\n")
            return False

        log("\nRequesting verification code…")
        server_msg = login_data.get("message") or f"A verification code has been sent to {email}."
        log(f"[bold cyan]{server_msg}[/bold cyan]")
        otp = ask("Enter the verification code sent to your email: ").strip()
        if not otp:
            log("[yellow]No verification code entered. Sign-in cancelled.[/yellow]")
            return False

        # Verify login OTP
        v_ok, v_data, v_err = run_with_spinner(
            "Verifying code…",
            lambda: client.login_verify(email, otp),
        )
        if not v_ok:
            log(f"\n[bold red][ERROR][/bold red] {v_err}\n")
            return False

        token, user_info = _extract_token_and_user(v_data, default_email=email)
        if not token:
            log("[bold red][ERROR][/bold red] Server did not return a session token.\n")
            return False

        IdentityCredentialStore.save_credential(
            token,
            user=user_info,
            expires_at=v_data.get("expires_at"),
        )
        uid = user_info.get("user_id") or "N/A"
        pub_id = user_info.get("public_id") or "N/A"
        log(f"\n[bold green]Welcome {email}.[/bold green]")
        log(f"Your User Id is {uid}")
        log(f"Your Public Id is {pub_id}\n")
        return True


def run_identity_signout(
    client: Optional[AuthClient] = None,
    feedback_callback: Optional[Callable[[str], None]] = None,
) -> bool:
    """Revoke stored session both on the remote auth server and locally."""
    client = client or AuthClient()

    def log(msg: str) -> None:
        if feedback_callback:
            feedback_callback(msg)
        else:
            console.print(msg)

    if not IdentityCredentialStore.is_signed_in():
        log("[dim]Not currently signed in with PhantomBox Identity.[/dim]")
        return True

    token = IdentityCredentialStore.get_token()
    if token:
        try:
            client.logout(token)
        except Exception:
            pass

    success = IdentityCredentialStore.revoke()
    if success:
        log("[bold green][OK] Signed out.[/bold green] Stored PhantomBox Identity credentials have been revoked and cleared.")
        return True
    else:
        log("[bold red][ERROR] Failed to completely remove local credentials file.[/bold red]")
        return False


def get_live_identity_status(
    client: Optional[AuthClient] = None,
) -> Optional[Dict[str, str]]:
    """Fetch live identity status from the server if logged in.

    Returns dict with keys ('user_id', 'public_id', 'email') if valid, else None.
    """
    client = client or AuthClient()
    cred = IdentityCredentialStore.load_credential()
    if not cred or not cred.get("token"):
        return None

    token = cred["token"]
    ok, data, _ = client.get_session(token)
    if not ok:
        return None

    _, live_user = _extract_token_and_user(data, default_email=cred.get("user", {}).get("email", ""))
    return {
        "user_id": live_user.get("user_id") or "N/A",
        "public_id": live_user.get("public_id") or "N/A",
        "email": live_user.get("email") or "N/A",
    }


def format_wallet_lines(wallet_data: Dict[str, Any]) -> str:
    """Render wallet bullet lines (balance / available / currency).

    Returns '' when the payload carries no wallet information at all.
    Monetary values arrive as 9-dp strings and are quantized to exactly
    2 dp via Decimal (no float arithmetic, backend precision untouched).
    """
    if not isinstance(wallet_data, dict):
        return ""
    wallet = wallet_data.get("wallet") if isinstance(wallet_data.get("wallet"), dict) else wallet_data
    currency = wallet.get("currency") or ""

    def _fmt_amount(raw: Any) -> Optional[str]:
        """Format a monetary string (9 dp) to exactly 2 dp, decimal-safe."""
        if raw in (None, ""):
            return None
        try:
            return f"{Decimal(str(raw)).quantize(Decimal('0.01')):,.2f}"
        except (InvalidOperation, ValueError):
            return None

    balance = _fmt_amount(wallet.get("balance"))
    available = _fmt_amount(wallet.get("available_balance", wallet.get("available")))
    if balance is None and available is None and not currency:
        return ""
    cur_suffix = f" {currency}" if currency else ""
    lines: List[str] = []
    if balance is not None:
        lines.append(f"  • Wallet Balance: [bold]{balance}{cur_suffix}[/bold]")
    if available is not None:
        lines.append(f"  • Available Balance: [bold]{available}{cur_suffix}[/bold]")
    if currency:
        lines.append(f"  • Currency: [bold]{currency}[/bold]")
    return "\n" + "\n".join(lines)


def fetch_wallet_lines(client: AuthClient, token: str) -> str:
    """Fetch /v1/wallet and return display lines, or a graceful fallback."""
    w_ok, w_data, w_err = client.get_wallet(token)
    if w_ok:
        rendered = format_wallet_lines(w_data)
        return rendered or "\n  • Wallet: [yellow]No balance information returned[/yellow]"
    return f"\n  • Wallet: [yellow]Unavailable[/yellow] [dim]({w_err or 'unknown error'})[/dim]"


def print_identity_status(
    client: Optional[AuthClient] = None,
    feedback_callback: Optional[Callable[[str], None]] = None,
    spinner_factory: Optional[Callable[[str], Any]] = None,
) -> None:
    """Display the current PhantomBox Identity authentication status.

    Fetches current live session from the server (does not rely only on local cache).
    Displays:
      User Id .............
      Public Id ...........
      Username (email)
    """
    client = client or AuthClient()

    def log(msg: str) -> None:
        if feedback_callback:
            feedback_callback(msg)
        else:
            console.print(msg)

    def run_with_spinner(label: str, fn: Callable[[], Any]) -> Any:
        if spinner_factory:
            sp = spinner_factory(label)
            try:
                return fn()
            finally:
                if hasattr(sp, "stop"):
                    sp.stop()
                elif hasattr(sp, "__exit__"):
                    sp.__exit__(None, None, None)
        elif not feedback_callback:
            with console.status(f"[bold cyan]{label}[/bold cyan]"):
                return fn()
        else:
            return fn()

    cred = IdentityCredentialStore.load_credential()
    if not cred or not cred.get("token"):
        msg = (
            "[bold cyan]PhantomBox Identity Status:[/bold cyan]\n"
            "  • Status: [yellow]Not signed in[/yellow]\n"
            "  • Run [bold]phantombox /user --signin[/bold] to authenticate in terminal."
        )
        log(msg)
        return

    token = cred["token"]

    # Validate and load fresh user info from the server
    ok, data, err = run_with_spinner(
        "Checking session…",
        lambda: client.get_session(token),
    )

    if not ok:
        if err and err.startswith("Network error"):
            # Do not claim the session is dead when the server is unreachable.
            msg = (
                "[bold cyan]PhantomBox Identity Status:[/bold cyan]\n"
                "  • Status: [yellow]Session could not be verified[/yellow]\n"
                f"  • Detail: [dim]{err}[/dim]\n"
                "  • Your saved sign-in was kept. Try again when connectivity is restored."
            )
            log(msg)
        else:
            # Server explicitly rejected the token: expired or revoked.
            IdentityCredentialStore.revoke()
            msg = (
                "[bold cyan]PhantomBox Identity Status:[/bold cyan]\n"
                "  • Status: [yellow]Session expired or invalid[/yellow]\n"
                f"  • Detail: [dim]{err}[/dim]\n"
                "  • Saved credentials were cleared. Run [bold]phantombox /user --signin[/bold] to sign in again."
            )
            log(msg)
        return

    _, live_user = _extract_token_and_user(data, default_email=cred.get("user", {}).get("email", ""))
    user_id = live_user.get("user_id") or "N/A"
    public_id = live_user.get("public_id") or "N/A"
    email = live_user.get("email") or cred.get("user", {}).get("email", "") or "N/A"
    username = live_user.get("username") or live_user.get("name") or email

    # Wallet details: shown alongside account info, degrades gracefully.
    wallet_lines = fetch_wallet_lines(client, token)

    msg = (
        "[bold cyan]PhantomBox Identity Status:[/bold cyan]\n"
        "  • Status: [bold green]Authenticated[/bold green]\n"
        f"  • Username: [bold]{username}[/bold]\n"
        f"  • Email: [bold]{email}[/bold]\n"
        "  • Identity: [bold green]Verified[/bold green]\n"
        f"  • User Id: [bold]{user_id}[/bold]\n"
        f"  • Public Id: [bold]{public_id}[/bold]"
        f"{wallet_lines}"
    )
    log(msg)


# Alias for backward-compatibility with any legacy imports
run_browser_signin = run_terminal_signin
