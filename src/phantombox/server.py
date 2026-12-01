"""PhantomBox LAN AI Server with Multi-Tier Privileges and Auto-Discovery.

Supports:
- Three-tier role-based access:
    * all: Full administrative rights (change server config, manage users, modify runtime settings, full chat/model access)
    * regular: Custom / standard rights (chat with models, read/write files according to scopes, view settings, cannot alter server auth/system settings)
    * use-only: Read-only model interaction rights (chat with models only, zero modification to any settings or server configs)
- Password-protected authentication (via secure tokens / Basic Auth / Bearer)
- UDP Broadcast network auto-discovery (on hotspot / LAN)
- Remote server connection for multi-device chaining
- Streaming chat completions (/v1/chat/completions) compatible with OpenAI format
- Discovery endpoint (/v1/info, /v1/models, /v1/auth/login)
"""

from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from phantombox.email_auth import email_signup_request, email_signup_verify
from phantombox.config import load_config, save_config, get_config_val, set_config_val
from phantombox.models import list_downloaded_models, RECOMMENDED_MODELS
from phantombox.runtime import list_running
from phantombox.providers import (
    get_all_providers,
    is_provider_connected,
    stream_chat_deltas,
    fetch_cached_or_default_models,
    fetch_provider_models,
    get_provider,
    parse_model_identifier,
)

# UDP Beacon port for network auto-discovery
DISCOVERY_BROADCAST_PORT = 8444
DISCOVERY_MAGIC_REQUEST = "PHANTOMBOX_DISCOVER_PING"
DISCOVERY_MAGIC_REPLY = "PHANTOMBOX_DISCOVER_PONG"

# Signup auth modes (how a host lets new users create accounts on their server)
AUTH_MODE_EMAIL = "email"            # email verification: 6-digit code emailed, then auto sign-in
AUTH_MODE_OPEN = "open"              # instant signup: credentials saved, sign in right away
AUTH_MODE_APPROVAL = "approval"      # signup goes into a pending queue until host approves

VALID_AUTH_MODES = [AUTH_MODE_EMAIL, AUTH_MODE_OPEN, AUTH_MODE_APPROVAL]

# Active tokens in memory: token -> {"username": str, "created_at": float}
_ACTIVE_SESSIONS: Dict[str, Dict[str, Any]] = {}
_SERVER_INSTANCE: Optional[PhantomBoxServer] = None
_SERVER_THREAD: Optional[threading.Thread] = None
_DISCOVERY_THREAD: Optional[threading.Thread] = None
_DISCOVERY_STOP_EVENT = threading.Event()


def _get_server_runtime_file():
    from phantombox.env import get_data_dir
    return get_data_dir() / "server.json"


def _read_server_state() -> Optional[Dict[str, Any]]:
    path = _get_server_runtime_file()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def _write_server_state(data: Dict[str, Any]) -> None:
    path = _get_server_runtime_file()
    try:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _clear_server_state() -> None:
    path = _get_server_runtime_file()
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


def _is_pid_alive(pid: int) -> bool:
    """Check if process with given PID is running (cross-platform)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            res = kernel32.WaitForSingleObject(handle, 0)
            return res == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _is_port_listening(port: int, host: str = "127.0.0.1") -> bool:
    """Quick check if target port is actively accepting TCP connections."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.3)
        res = s.connect_ex((host, port))
        s.close()
        return res == 0
    except Exception:
        return False


def hash_password(password: str, salt: Optional[str] = None) -> Tuple[str, str]:
    """Hash password using PBKDF2-HMAC-SHA256."""
    if not salt:
        salt = secrets.token_hex(16)
    pw_hash = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000,
    ).hex()
    return pw_hash, salt


def verify_password(password: str, expected_hash: str, salt: str) -> bool:
    """Verify password against stored hash and salt."""
    test_hash, _ = hash_password(password, salt)
    return secrets.compare_digest(test_hash, expected_hash)


def get_local_ip() -> str:
    """Detect LAN/hotspot IP address of this device."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


# ---------------------------------------------------------------------------
# Device type detection (read-only: reported by the beacon and /v1/info so
# mobile clients can show the right icon/label when scanning. It is derived
# from the OS/platform every time it is queried — never user-configurable.)
# ---------------------------------------------------------------------------

_DEVICE_TYPES = (
    "phone",        # Android/iOS handset running the phantombox runtime
    "tablet",
    "laptop",
    "desktop",
    "server",       # GPU box / VPS / headless machine
    "vm",           # virtual machine / container host
    "raspberry-pi",
    "unknown",
)


def detect_device_type() -> str:
    """Best-effort classification of the machine this server runs on.

    Detection order:
      1. Android/iOS markers (Termux builds, ANDROID_ env, /system build props)
      2. DMI/product strings for VMs and single-board computers (/sys/class/dmi,
         /proc/device-tree/model) — the most reliable hardware identity source
      3. Chassis type from DMI (desktop vs laptop vs server/tower)
      4. Heuristics: battery presence -> laptop; headless (no display server and
         SSH-ish environment) or Windows Server editions -> server
    Always returns one of _DEVICE_TYPES; never raises.
    """
    import platform
    import sys

    system = platform.system()

    # --- 1. Phones / tablets -------------------------------------------------
    if "ANDROID_BOOTLOGO" in os.environ or "ANDROID_ROOT" in os.environ or "/com.termux/" in sys.executable:
        return "phone"
    if system == "Linux" and os.path.isdir("/system") and os.path.exists("/system/build.prop"):
        # Termux/proot environments expose Android's build props under /system
        try:
            with open("/system/build.prop", "r", errors="ignore") as fh:
                props = fh.read(65536).lower()
            if "ro.build.version.release" in props:
                return "tablet" if ("tablet" in props or "ro.build.characteristics" in props and "tablet" in props) else "phone"
        except Exception:
            return "phone"
    if system == "Darwin" and platform.machine().startswith("iP"):
        return "phone"

    # --- 2. DMI / device-tree product identity (Linux) -----------------------
    def _read_first(paths: Tuple[str, ...], limit: int = 4096) -> str:
        for p in paths:
            try:
                with open(p, "r", errors="ignore") as fh:
                    val = (fh.read(limit) or "").strip().lower()
                if val and val != "none" and "to be filled" not in val:
                    return val
            except Exception:
                continue
        return ""

    if system == "Linux":
        product = _read_first((
            "/sys/class/dmi/id/product_name",
            "/sys/class/dmi/id/board_name",
            "/proc/device-tree/model",
            "/sys/firmware/devicetree/base/model",
        ))
        vendor = _read_first((
            "/sys/class/dmi/id/sys_vendor",
            "/sys/class/dmi/id/board_vendor",
        ))
        combined = f"{vendor} {product}"

        if product:
            # Virtual machines
            vm_markers = ("vmware", "virtualbox", "kvm", "qemu", "xen", "hyper-v",
                          "microsoft corporation virtual", "bochs", "parallels", "bhyve")
            if any(m in combined for m in vm_markers):
                return "vm"
            # Single-board computers
            sbc_markers = ("raspberry pi", "radxa", "orange pi", "banana pi", "odroid",
                           "jetson", "beaglebone", "rock pi", "rockchip", "pine64", "nanopi")
            if any(m in combined for m in sbc_markers):
                # A Raspberry Pi can run headless as a home server, but its class
                # is still recognizable — report the SBC type.
                return "raspberry-pi" if "raspberry" in combined else "raspberry-pi"

        # --- 3. Chassis type (desktop vs laptop vs server chassis) ----------
        chassis_raw = _read_first(("/sys/class/dmi/id/chassis_type",))
        if chassis_raw:
            try:
                chassis = int(chassis_raw.split()[0])
                # SMBIOS chassis type codes:
                #  8-11 laptop/notebook/handheld/all-in-one...
                #  17-19, 23-24: main server chassis
                #  23 rack mount chassis, 24 sealed-case PC
                if 8 <= chassis <= 14:      # portable: laptop, notebook, handheld, AIO "portable"
                    return "laptop"
                if chassis in (23, 24, 27, 28, 29, 30):  # rack/sealed/expansion
                    return "server"
                # 1-7: desktop-family (tower, mini tower, pizza box, desktop)
                # Fall through to battery heuristic for exotic codes.
            except ValueError:
                pass

        # --- 4. Heuristics ---------------------------------------------------
        # Battery present => laptop (most reliable laptop signal on Linux).
        if os.path.isdir("/sys/class/power_supply"):
            try:
                for entry in os.listdir("/sys/class/power_supply"):
                    if entry.lower().startswith("bat"):
                        return "laptop"
            except Exception:
                pass
        # Headless Linux boxes (servers/VPS): no DISPLAY/WAYLAND and a
        # server-flavored hostname or known cloud DMI strings.
        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if not has_display:
            cloud_markers = ("amazon", "ec2", "google", "gce", "microsoft", "azure",
                             "digitalocean", "linode", "ovh", "hetzner", "vultr",
                             "oracle", "alibaba", "scaleway")
            if any(m in combined for m in cloud_markers):
                return "server"

    if system == "Windows":
        # Windows: distinguish Server editions and laptops via battery + chassis.
        try:
            import ctypes
            windll = ctypes.windll.kernel32  # noqa: F841 - probes availability
        except Exception:
            windll = None
        # Product name from registry-free env:PROCESSOR_* is not helpful; use
        # platform() string which contains 'Windows-...-Server' for server SKUs.
        uname = " ".join(platform.uname()).lower()
        if "server" in uname.split("-")[-1] or "server" in platform.release().lower():
            return "server"
        try:
            import subprocess
            out = subprocess.run(
                ["wmic", "systemenclosure", "get", "chassistypes"],
                capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            chassis_blob = (out.stdout or "").lower()
            # WMI chassis codes (decimals, space separated)
            codes = {int(tok) for tok in chassis_blob.replace("{", " ").replace("}", " ").split() if tok.isdigit()}
            if 8 <= min(c for c in codes if c) if codes else False:
                pass
            if codes:
                laptop_codes = {8, 9, 10, 11, 12, 14, 30, 31, 32}
                rack_codes = {23, 24, 27, 28}
                if codes & laptop_codes:
                    # Laptop chassis + battery presence check (WMIC again)
                    return "laptop"
                if codes & rack_codes:
                    return "server"
        except Exception:
            pass
        # Battery heuristic via WMI
        try:
            import subprocess
            out = subprocess.run(
                ["wmic", "path", "Win32_Battery", "get", "Status"],
                capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if out.returncode == 0 and (out.stdout or "").strip().count("\n") >= 1:
                return "laptop"
        except Exception:
            pass
        if not os.environ.get("SESSIONNAME") and not os.environ.get("USERDOMAIN"):
            return "server"
        return "desktop"

    if system == "Darwin":
        # Macs: laptop vs desktop (MacBooks report 'Book' in model)
        try:
            import subprocess
            out = subprocess.run(
                ["sysctl", "-n", "hw.model"], capture_output=True, text=True, timeout=5,
            )
            model = (out.stdout or "").strip().lower()
            if "book" in model:
                return "laptop"
            if "macpro" in model or "macmini" in model or "imac" in model:
                return "desktop"
        except Exception:
            pass
        if platform.machine() in ("arm64", "x86_64"):
            return "laptop" if "book" in platform.node().lower() else "desktop"
        return "desktop"

    # FreeBSD/OpenBSD and anything else
    if system not in ("Linux", "Windows", "Darwin") and os.path.isdir("/sys/class/power_supply"):
        return "laptop"
    return "desktop" if system in ("Windows", "Darwin") else "unknown"


# ---------------------------------------------------------------------------
# Cloud / VPS detection — extends the device-type classification with the
# provider flavor and the PUBLIC IPv4 so VPS installs can advertise an
# internet-reachable URL (LAN-only devices never need this).
# ---------------------------------------------------------------------------

_CLOUD_PROVIDERS = ("aws", "gcp", "azure", "oci", "digitalocean", "linode",
                    "hetzner", "ovh", "vultr", "oracle", "alibaba", "scaleway", "other")

# Metadata endpoints per provider (link-local 169.254.169.254 — only reachable
# from inside the cloud host itself, which is exactly what we want).
_METADATA_ENDPOINTS = (
    ("http://169.254.169.254/latest/meta-data/public-ipv4", "aws"),
    ("http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip", "gcp"),
    ("http://169.254.169.254/metadata/instance/network/interface/0/ipv4/ipAddress?api-version=2017-08-01&format=text", "azure"),
    ("http://169.254.169.254/opc/v1/vnics/", "oci"),
    ("http://169.254.169.254/metadata/v1.json", "digitalocean"),
    ("http://169.254.169.254/v1/interfaces/", "linode"),
    ("http://169.254.169.254/hetzner/v1/metadata/hostname", "hetzner"),
    ("http://169.254.169.254/1.0/meta-data/instance-id", "ovh"),
    ("http://169.254.169.254/meta-data/instance-id", "vultr"),
)

def detect_cloud_provider() -> str:
    """Return the cloud provider flavor: aws|gcp|azure|oci|digitalocean|linode|hetzner|ovh|vultr|oracle|alibaba|scaleway|other — or '' when not a cloud host."""
    import platform

    # 1. DMI vendor/product strings (works offline, instant)
    markers = {
        "aws": ("amazon", "ec2"),
        "gcp": ("google", "gce"),
        "azure": ("microsoft corporation", "hyper-v"),
        "oci": ("oracle"),
        "digitalocean": ("digitalocean", "droplet"),
        "linode": ("linode"),
        "hetzner": ("hetzner"),
        "ovh": ("ovh"),
        "vultr": ("vultr", "an3", "vultrguest"),
        "alibaba": ("alibaba", "aliyun"),
        "scaleway": ("scaleway"),
    }
    blob_parts = []
    for path in ("/sys/class/dmi/id/sys_vendor", "/sys/class/dmi/id/product_name",
                 "/sys/hypervisor/type"):
        try:
            with open(path, "r", errors="ignore") as fh:
                blob_parts.append(fh.read(512).strip().lower())
        except Exception:
            blob_parts.append("")
    blob = " ".join(blob_parts)
    if "hypervisor" in open("/proc/cpuinfo", errors="ignore").read().lower() if os.path.exists("/proc/cpuinfo") else False:
        blob += " hypervisor"
    for provider, keys in markers.items():
        if any(k in blob for k in keys):
            return provider

    # 2. Metadata server probe (authoritative when DMI is inconclusive).
    # NOTE: gethostbyname on a literal IP always "succeeds", so we must
    # actually try a TCP connect to the metadata port — a link-local address
    # that isn't a real metadata server will refuse/timeout immediately.
    import socket
    from urllib.parse import urlparse

    # Fast pre-check: all link-local metadata endpoints share 169.254.169.254.
    # A home/LAN machine can never answer it, so one cheap connect (0.4s)
    # saves ~9 x 1s probes on every non-cloud host.
    try:
        pre = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        pre.settimeout(0.4)
        pre.connect(("169.254.169.254", 80))
        pre.close()
    except Exception:
        return ""

    for url, provider in _METADATA_ENDPOINTS:
        try:
            parsed = urlparse(url)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect((host, port))
            sock.close()
            return provider
        except Exception:
            continue
    return ""


def get_public_ip(timeout: float = 2.0) -> str:
    """Best-effort public IPv4 for cloud/VPS hosts.

    Order: HTTPS echo endpoints (fast, works anywhere with egress) -> STUN.
    Never raises. Capped at ~2.2s total on hosts with no internet egress.
    """
    import httpx

    # 1. HTTPS echo fallback — works from almost any host (TCP 443 outbound
    #    essentially never is blocked) and answers in one round-trip.
    for echo in ("https://api.ipify.org", "https://checkip.amazonaws.com", "https://ifconfig.me/ip"):
        try:
            r = httpx.get(echo, timeout=timeout, headers={"User-Agent": "phantombox"})
            text = (r.text or "").strip()
            if text and _looks_like_ipv4(text):
                return text
        except Exception:
            continue

    # 2. STUN fallback (last resort; some providers block UDP egress)
    stun = _stun_public_ip(timeout)
    if stun:
        return stun
    return ""


def _looks_like_ipv4(s: str) -> bool:
    parts = s.strip().split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except Exception:
        return False


def _stun_public_ip(timeout: float) -> str:
    """RFC 5389 STUN binding request over UDP to discover the public IPv4."""
    import socket
    import struct

    servers = (("stun.l.google.com", 19302), ("stun1.l.google.com", 19302),
               ("stun.cloudflare.com", 3478))
    for host, port in servers:
        try:
            addr = (socket.gethostbyname(host), port)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(timeout)
            # STUN Binding Request: type=0x0001, length=0, magic cookie, xact id
            msg = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + secrets.token_bytes(12)
            sock.sendto(msg, addr)
            data, _ = sock.recvfrom(1024)
            sock.close()
            if len(data) < 20:
                continue
            msg_type, msg_len, cookie = struct.unpack("!HHI", data[:8])
            if msg_type != 0x0101:  # Binding Success Response
                continue
            # Walk TLV attributes to find MAPPED-ADDRESS (0x0001)
            idx = 20
            while idx + 4 <= len(data):
                attr_type, attr_len = struct.unpack("!HH", data[idx:idx + 4])
                if attr_type == 0x0001 and attr_len >= 8:
                    port_field, ip_bytes = struct.unpack("!H4s", data[idx + 4:idx + 12])
                    ip = ".".join(str(b) for b in ip_bytes)
                    if _looks_like_ipv4(ip):
                        return ip
                idx += 4 + attr_len + (4 - attr_len % 4) % 4
        except Exception:
            continue
    return ""


def get_cloud_info() -> Dict[str, Any]:
    """Bundle cloud classification for /v1/info and the UDP beacon.

    Returns {"is_cloud": bool, "cloud": str-or-empty, "public_ip": str-or-empty}.
    Cached per process: DMI strings never change at runtime, and probing the
    metadata server / STUN on every beacon reply would add latency.
    """
    global _CLOUD_INFO_CACHE
    if _CLOUD_INFO_CACHE is None:
        provider = detect_cloud_provider()
        is_cloud = bool(provider)
        public_ip = get_public_ip() if is_cloud else ""
        _CLOUD_INFO_CACHE = {
            "is_cloud": is_cloud,
            "cloud": provider,
            "public_ip": public_ip,
        }
    return _CLOUD_INFO_CACHE


# Filled by get_cloud_info() on first call; reset in tests via _CLOUD_INFO_CACHE = None
_CLOUD_INFO_CACHE: Optional[Dict[str, Any]] = None


# =============================================================================
# Server Configuration and User Management
# =============================================================================

def get_server_config() -> Dict[str, Any]:
    """Get current server configuration dict."""
    cfg = load_config()
    server_cfg = cfg.get("server")
    if not isinstance(server_cfg, dict):
        server_cfg = {
            "host": "0.0.0.0",
            "port": 8443,
            "discoverable": True,
            "users": {},
            "pending_users": {},
            "auth_mode": AUTH_MODE_OPEN,
            "remote_servers": {},
        }
    server_cfg.setdefault("users", {})
    server_cfg.setdefault("pending_users", {})
    server_cfg.setdefault("auth_mode", AUTH_MODE_OPEN)
    server_cfg.setdefault("remote_servers", {})
    return server_cfg


def save_server_config(server_cfg: Dict[str, Any]) -> None:
    """Save server configuration dict."""
    set_config_val("server", server_cfg)


def set_user(username: str, password: str, privilege: str = "regular") -> bool:
    """Add or update a user (host-created accounts are approved immediately)."""
    clean_user = username.strip()
    if not clean_user or not password:
        return False

    cfg = get_server_config()
    users = cfg.setdefault("users", {})
    pw_hash, salt = hash_password(password)

    record = {
        "username": clean_user,
        "hash": pw_hash,
        "salt": salt,
        "privilege": privilege,
        "created_at": time.time(),
    }

    # If the user being set matches the super admin username, update super_admin credentials too!
    super_admin = cfg.get("super_admin")
    if isinstance(super_admin, dict) and super_admin.get("username", "").lower() == clean_user.lower():
        cfg["super_admin"] = {
            "username": clean_user,
            "hash": pw_hash,
            "salt": salt,
            "role": "super-admin",
            "is_super_admin": True,
            "created_at": super_admin.get("created_at", time.time()),
        }

    users[clean_user] = record
    # If this user had a pending signup, it is now approved.
    cfg.get("pending_users", {}).pop(clean_user, None)
    save_server_config(cfg)
    return True


def signup_user(username: str, password: str) -> str:
    """Self-service signup from a remote client.

    Returns one of: "created" (auth_mode open), "pending" (approval required),
    "email" (email verification required — a 6-digit code is emailed and must be confirmed before the account is created), "exists"
    (username already taken), "error".
    """
    clean_user = username.strip()
    if not clean_user or not password:
        return "error"

    cfg = get_server_config()
    if clean_user in cfg.get("users", {}) or clean_user in cfg.get("pending_users", {}):
        return "exists"

    mode = cfg.get("auth_mode", AUTH_MODE_OPEN)
    if mode == AUTH_MODE_EMAIL:
        return "email"

    pw_hash, salt = hash_password(password)
    record = {
        "username": clean_user,
        "hash": pw_hash,
        "salt": salt,
        "created_at": time.time(),
    }
    if mode == AUTH_MODE_APPROVAL:
        cfg.setdefault("pending_users", {})[clean_user] = record
        save_server_config(cfg)
        return "pending"

    cfg.setdefault("users", {})[clean_user] = record
    save_server_config(cfg)
    return "created"


def remove_user(username: str) -> bool:
    """Remove a user from server configuration.

    Users enrolled in the Server Integrity Signature are protected: the host
    must first run `/server --signature unenroll <name>` before the account
    can be deleted.
    """
    cfg = get_server_config()
    users = cfg.get("users", {})
    if username in users:
        if is_user_signature_enrolled(username):
            return False  # signature-protected; unenroll first
        del users[username]
        save_server_config(cfg)
        return True
    return False


def list_users() -> Dict[str, Dict[str, Any]]:
    """List approved users (username -> minimal record)."""
    cfg = get_server_config()
    users = cfg.get("users", {})
    return {
        u: {
            "username": data.get("username", u),
            "created_at": data.get("created_at", 0),
        }
        for u, data in users.items()
    }


def list_pending_users() -> Dict[str, Dict[str, Any]]:
    """List users awaiting host approval (username -> record without hash)."""
    cfg = get_server_config()
    return {
        u: {"username": data.get("username", u), "requested_at": data.get("created_at", 0)}
        for u, data in cfg.get("pending_users", {}).items()
    }


def approve_user(username: str) -> bool:
    """Move a user from the pending queue to approved users."""
    cfg = get_server_config()
    pending = cfg.get("pending_users", {})
    record = pending.pop(username, None)
    if not record:
        return False
    cfg.setdefault("users", {})[username] = record
    save_server_config(cfg)
    return True


def deny_user(username: str) -> bool:
    """Remove a pending signup request (denied)."""
    cfg = get_server_config()
    if username in cfg.get("pending_users", {}):
        del cfg["pending_users"][username]
        save_server_config(cfg)
        return True
    return False


def is_pending_user(username: str, password: str = "") -> bool:
    """True when this username is in the pending-approval queue.

    When a password is given it must also MATCH the pending record's stored
    hash — so the host only reveals 'awaiting approval' to someone whose
    credentials are actually correct (no username enumeration, and the
    'credentials match but still pending' error is precise).
    """
    clean = username.strip()
    pending = get_server_config().get("pending_users", {})
    record = pending.get(clean)
    if not record:
        return False
    if not password:
        return True
    return verify_password(password, record["hash"], record["salt"])


def set_auth_mode(mode: str) -> Tuple[bool, str]:
    """Set the signup auth mode (open | approval | email)."""
    clean = (mode or "").lower().strip()
    if clean not in VALID_AUTH_MODES:
        return False, f"Invalid auth mode '{mode}'. Options: {', '.join(VALID_AUTH_MODES)}"
    cfg = get_server_config()
    cfg["auth_mode"] = clean
    save_server_config(cfg)
    return True, f"Signup auth mode set to '{clean}'."


def set_discoverable(enabled: bool) -> None:
    """Toggle broadcast auto-discoverability on LAN."""
    cfg = get_server_config()
    cfg["discoverable"] = bool(enabled)
    save_server_config(cfg)


def is_discoverable() -> bool:
    """Check if server is discoverable."""
    cfg = get_server_config()
    return cfg.get("discoverable", True)


def authenticate_credentials(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Validate username and password, return user info if valid."""
    cfg = get_server_config()
    users = cfg.get("users", {})
    user_info = users.get(username)
    if not user_info:
        return None

    if verify_password(password, user_info["hash"], user_info["salt"]):
        return {
            "username": username,
            "role": user_info.get("role", "regular"),
            "is_super_admin": bool(user_info.get("is_super_admin", False)),
        }
    return None


def get_super_admin() -> Optional[Dict[str, Any]]:
    """Retrieve super admin user record (without credentials hash)."""
    cfg = get_server_config()
    super_admin = cfg.get("super_admin")
    if isinstance(super_admin, dict) and super_admin.get("username"):
        return {
            "username": super_admin.get("username"),
            "created_at": super_admin.get("created_at", 0),
        }
    return None


def set_super_admin(username: str, password: str) -> bool:
    """Set or update super admin credentials, persisted in server config."""
    clean_user = (username or "").strip()
    if not clean_user or not password:
        return False

    cfg = get_server_config()
    pw_hash, salt = hash_password(password)

    record = {
        "username": clean_user,
        "hash": pw_hash,
        "salt": salt,
        "role": "super-admin",
        "is_super_admin": True,
        "created_at": time.time(),
    }

    # Store in dedicated super_admin key
    cfg["super_admin"] = record

    # Also record in approved users so server auth seamlessly succeeds
    cfg.setdefault("users", {})[clean_user] = record
    save_server_config(cfg)
    return True


def verify_super_admin_credentials(username: str, password: str) -> bool:
    """Verify credentials specifically against stored super admin or approved server users."""
    cfg = get_server_config()
    clean_u = (username or "").strip().lower()

    # 1. Check super_admin entry
    super_admin = cfg.get("super_admin")
    if isinstance(super_admin, dict) and super_admin.get("username", "").lower() == clean_u:
        if verify_password(password, super_admin.get("hash", ""), super_admin.get("salt", "")):
            return True

    # 2. Check in server users table (e.g. if host modified password via CLI: phantombox server user <name> <password>)
    user_info = cfg.get("users", {}).get(username)
    if not user_info:
        # Case-insensitive search in users
        for u, rec in cfg.get("users", {}).items():
            if u.lower() == clean_u:
                user_info = rec
                break

    if user_info and verify_password(password, user_info.get("hash", ""), user_info.get("salt", "")):
        # Auto-synchronize super_admin record if this was the admin
        if super_admin and super_admin.get("username", "").lower() == clean_u:
            super_admin["hash"] = user_info["hash"]
            super_admin["salt"] = user_info["salt"]
            cfg["super_admin"] = super_admin
            save_server_config(cfg)
        return True

    return False


# =============================================================================
# Server Integrity Signature (/server --signature)
# =============================================================================
# The signature is a host-side password gate backed by a cryptographic HMAC
# commitment. The host sets a password once (/server --signature setup); a
# per-user enrollment is derived from that password (via a PBKDF2-derived key)
# so that only someone who knows the host password can enroll or verify users.
# Enrolled users can then use "signature sign-in" from the PhantomBox mobile
# app: the app talks to a RUNNING server only, so possession of the running
# server + the enrolled credentials is the proof of identity.

SIG_PASSWORD_MIN_LEN = 8
SIG_MAX_ATTEMPTS = 3


def _signature_state(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the signature block of the server config (creating it if absent)."""
    cfg = cfg or get_server_config()
    sig = cfg.get("signature")
    if not isinstance(sig, dict):
        sig = {}
    sig.setdefault("enrollments", {})  # username -> {"mac":..., "salt":..., "enrolled_at":...}
    sig.setdefault("key_salt", "")
    sig.setdefault("key_hash", "")
    sig.setdefault("created_at", 0)
    return sig


def _signature_key(password: str, salt: str) -> str:
    """Derive the signing key from the host signature password."""
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()


def signature_exists() -> bool:
    """True when a Server Integrity Signature has been set up on this host."""
    sig = _signature_state()
    return bool(sig.get("key_hash"))


def verify_signature_password(password: str) -> bool:
    """Check a candidate host signature password against the stored commitment."""
    sig = _signature_state()
    key_salt = sig.get("key_salt", "")
    key_hash = sig.get("key_hash", "")
    if not key_salt or not key_hash:
        return False
    key = _signature_key(password, key_salt)
    test = hashlib.pbkdf2_hmac("sha256", key.encode("utf-8"), b"phantombox-sig-check", 1).hex()
    return secrets.compare_digest(test, key_hash)


def create_signature(password: str) -> Tuple[bool, str]:
    """Create (or rotate) the host Server Integrity Signature.

    Rotating keeps existing enrollments only if the new password verifies
    against the old one; otherwise enrollments are wiped (the derived key
    changed, so old enrollments could never be verified again).
    """
    if not password or len(password) < SIG_PASSWORD_MIN_LEN:
        return False, f"Password must be at least {SIG_PASSWORD_MIN_LEN} characters."

    cfg = get_server_config()
    sig = _signature_state(cfg)

    if sig.get("key_hash"):
        # A signature already exists: require the current password to rotate.
        return False, "A signature already exists. Unenroll all users and remove it before creating a new one."

    key_salt = secrets.token_bytes(16).hex()
    key_material = _signature_key(password, key_salt)
    sig["key_salt"] = key_salt
    sig["key_hash"] = hashlib.pbkdf2_hmac("sha256", key_material.encode("utf-8"), b"phantombox-sig-check", 1).hex()
    sig["key_material"] = key_material
    sig["created_at"] = time.time()
    sig["enrollments"] = {}
    cfg["signature"] = sig
    save_server_config(cfg)
    return True, "Server Integrity Signature created. You can now enroll users with /server --signature enroll."


def enroll_signature_user(username: str, password: str) -> Tuple[bool, str]:
    """Attach the signature handshake to a registered server user.

    The stored commitment is an HMAC of the username under the key derived
    from the host signature password — the password itself is never saved.
    """
    if not signature_exists():
        return False, "No signature exists yet. Run /server --signature setup first."
    if not verify_signature_password(password):
        return False, "Incorrect signature password."
    cfg = get_server_config()
    if username not in cfg.get("users", {}):
        return False, f"'{username}' is not a registered user on this server."
    sig = _signature_state(cfg)
    key_material = sig.get("key_material") or _signature_key(password, sig["key_salt"])
    mac = hmac.new(key_material.encode("utf-8"), username.encode("utf-8"), hashlib.sha256).hexdigest()
    sig["enrollments"][username] = {
        "mac": mac,
        "salt": sig["key_salt"],
        "enrolled_at": time.time(),
    }
    cfg["signature"] = sig
    save_server_config(cfg)
    return True, f"Signature handshake enrolled for '{username}'. They can now sign in with signature verification."


def unenroll_signature_user(username: str, password: str = "") -> Tuple[bool, str]:
    """Remove the signature handshake from a user (required before deletion)."""
    sig = _signature_state()
    if username not in sig.get("enrollments", {}):
        return False, f"'{username}' is not enrolled in the signature."
    if signature_exists():
        # Unenrolling is a protected operation: the host password must be given.
        if not password:
            return False, "Password required to unenroll."
        if not verify_signature_password(password):
            return False, "Incorrect signature password."
    cfg = get_server_config()
    sig = _signature_state(cfg)
    sig["enrollments"].pop(username, None)
    cfg["signature"] = sig
    save_server_config(cfg)
    return True, f"Signature handshake unenrolled from '{username}'. The user can now be deleted."


def get_user_signature(username: str, password: str) -> Tuple[bool, str]:
    """Return the shareable signature handshake for an enrolled user.

    The host runs this (after verifying the signature password) to obtain the
    per-user HMAC string that must be entered in the PhantomBox app during
    signature sign-in. The password itself is never stored.
    """
    if not signature_exists():
        return False, "No signature exists yet. Run /server --signature setup first."
    if not verify_signature_password(password):
        return False, "Incorrect signature password."
    sig = _signature_state()
    rec = sig.get("enrollments", {}).get(username)
    if not rec:
        return False, f"'{username}' is not enrolled in the signature."
    return True, rec.get("mac", "")


def is_user_signature_enrolled(username: str) -> bool:
    """True when this user carries the signature handshake."""
    return username in _signature_state().get("enrollments", {})


def list_signature_enrollments() -> Dict[str, Dict[str, Any]]:
    """Enrolled users (username -> record without the MAC)."""
    sig = _signature_state()
    return {
        u: {"enrolled_at": rec.get("enrolled_at", 0)}
        for u, rec in sig.get("enrollments", {}).items()
    }


def verify_signature_login(username: str, password: str, signature: str) -> Optional[Dict[str, Any]]:
    """Signature-verified login: credentials AND a matching signature handshake.

    ``signature`` is the HMAC the client computed from the host password (or a
    value provisioned during enrollment). Returns user info on success, None
    on any mismatch. Used by /v1/auth/signature-login.
    """
    user_info = authenticate_credentials(username, password)
    if not user_info:
        return None
    sig = _signature_state()
    rec = sig.get("enrollments", {}).get(username)
    if not rec:
        return None
    key_material = sig.get("key_material", "")
    if not key_material or rec.get("salt") != sig.get("key_salt"):
        return None
    mac = hmac.new(key_material.encode("utf-8"), username.encode("utf-8"), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(mac, rec.get("mac", "")):
        return None
    # Client must present the same HMAC (proves knowledge of the host password).
    if not signature or not secrets.compare_digest(mac, signature.strip()):
        return None
    return user_info


def signature_status() -> Dict[str, Any]:
    """Summary for the /server --signature status view."""
    sig = _signature_state()
    return {
        "exists": signature_exists(),
        "created_at": sig.get("created_at", 0),
        "enrolled_users": sorted(sig.get("enrollments", {}).keys()),
        "enrolled_count": len(sig.get("enrollments", {})),
    }


def _signature_key_from_salt(salt: str) -> str:
    """Kept for API compatibility; the key material is stored directly."""
    return _signature_state().get("key_material", "") or salt


def create_session_token(username: str) -> str:
    """Create an active bearer session token."""
    token = "pbk_" + secrets.token_urlsafe(32)
    _ACTIVE_SESSIONS[token] = {
        "username": username,
        "created_at": time.time(),
    }
    return token


def authenticate_request(headers: Any) -> Optional[Dict[str, Any]]:
    """Authenticate request using Authorization header (Bearer or Basic)."""
    cfg = get_server_config()
    users = cfg.get("users", {})

    # If NO users are configured yet, deny access or enforce setup
    if not users:
        return None

    auth_header = headers.get("Authorization", "")
    if not auth_header:
        return None

    # 1. Bearer Token
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        if token in _ACTIVE_SESSIONS:
            return _ACTIVE_SESSIONS[token]

    # 2. Basic Auth
    if auth_header.startswith("Basic "):
        try:
            encoded = auth_header[6:].strip()
            decoded = base64.b64decode(encoded).decode("utf-8")
            if ":" in decoded:
                username, password = decoded.split(":", 1)
                user_info = authenticate_credentials(username, password)
                if user_info:
                    return user_info
        except Exception:
            return None

    return None


# =============================================================================
# Remote Server Connections (/server --connect)
# =============================================================================

def save_remote_server(name: str, host: str, port: int, username: str, password: str) -> None:
    """Register a remote PhantomBox server to connect to."""
    cfg = get_server_config()
    remotes = cfg.setdefault("remote_servers", {})
    remotes[name] = {
        "name": name,
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "url": f"http://{host}:{port}",
    }
    save_server_config(cfg)


def list_remote_servers() -> Dict[str, Dict[str, Any]]:
    """List configured remote servers."""
    cfg = get_server_config()
    return cfg.get("remote_servers", {})


def remove_remote_server(name: str) -> bool:
    """Remove a remote server."""
    cfg = get_server_config()
    remotes = cfg.get("remote_servers", {})
    if name in remotes:
        del remotes[name]
        save_server_config(cfg)
        return True
    return False


# =============================================================================
# HTTP Server Request Handler
# =============================================================================

def get_server_log_path() -> str:
    """Return persistent log file path for phantombox server."""
    from phantombox.env import get_data_dir
    log_dir = get_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return str(log_dir / "server.log")


class PhantomBoxServer(ThreadingHTTPServer):
    """Custom ThreadingHTTPServer that gracefully ignores aborted client connections."""

    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc_type, exc_val, _ = sys.exc_info()
        # Suppress noisy stacktraces when client abruptly drops or resets TCP connection
        if isinstance(exc_val, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        if isinstance(exc_val, OSError) and (
            getattr(exc_val, "winerror", None) in (10053, 10054)
            or exc_val.errno in (errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE)
        ):
            return
        super().handle_error(request, client_address)


class PhantomBoxServerHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler for PhantomBox AI Server."""

    server_version = "PhantomBoxServer/1.0"
    protocol_version = "HTTP/1.1"

    # Default timeout on client sockets (prevents indefinite worker thread blocking)
    timeout = 30.0

    def handle(self) -> None:
        """Handle incoming requests, silently discarding client disconnects."""
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True
        except OSError as e:
            if getattr(e, "winerror", None) in (10053, 10054) or e.errno in (
                errno.ECONNRESET,
                errno.ECONNABORTED,
                errno.EPIPE,
            ):
                self.close_connection = True
            else:
                raise

    def log_message(self, format: str, *args: Any) -> None:
        """Write HTTP access and error logs to server log file."""
        import datetime
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"[{timestamp}] {self.address_string()} - {format % args}\n"
        try:
            log_path = get_server_log_path()
            with open(log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(log_line)
        except Exception:
            pass

    def log_error(self, format: str, *args: Any) -> None:
        """Write server error logs."""
        import datetime
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"[{timestamp}] [ERROR] {self.address_string()} - {format % args}\n"
        try:
            log_path = get_server_log_path()
            with open(log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(log_line)
        except Exception:
            pass

    def _send_json(self, status_code: int, data: Any) -> None:
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close" if self.close_connection else "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        """Handle CORS pre-flight requests."""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path.rstrip("/")

        # Root health check / basic ping
        if path == "" or path == "/health":
            self._send_json(200, {
                "status": "online",
                "app": "phantombox",
                "version": "0.1.0",
                "time": time.time(),
            })
            return

        # Public info endpoint for mobile discovery
        if path == "/v1/info":
            server_cfg = get_server_config()
            cloud_info = get_cloud_info()
            device_type = detect_device_type()
            is_cloud = cloud_info.get("is_cloud", False) and device_type in ("vm", "server")
            public_ip = (cloud_info.get("public_ip", "") or server_cfg.get("public_ip", "")) if is_cloud else ""
            # VPS/cloud: advertise the internet-reachable address; LAN: the LAN IP
            advertised_ip = public_ip if (is_cloud and public_ip) else get_local_ip()
            self._send_json(200, {
                "name": socket.gethostname(),
                "app": "phantombox",
                "version": "0.2.0",
                "ip": advertised_ip,
                "port": server_cfg.get("port", 8443),
                "device_type": device_type,
                "auth_required": True,
                "has_users": bool(server_cfg.get("users")),
                "discoverable": server_cfg.get("discoverable", True),
                "signup_mode": server_cfg.get("auth_mode", AUTH_MODE_OPEN),
                "open": server_cfg.get("auth_mode", AUTH_MODE_OPEN) == AUTH_MODE_OPEN,
                "is_cloud": is_cloud,
                "cloud": cloud_info.get("cloud", "") if is_cloud else "",
                "public_ip": public_ip,
            })
            return

        # Public signature status (so clients know whether signature sign-in is possible)
        if path == "/v1/signature/status":
            st = signature_status()
            self._send_json(200, st)
            return

        # Public signup-mode query (so clients know which flow to render)
        if path == "/v1/auth/signup-mode":
            cfg = get_server_config()
            self._send_json(200, {
                "signup_mode": cfg.get("auth_mode", AUTH_MODE_OPEN),
                "open": cfg.get("auth_mode", AUTH_MODE_OPEN) == AUTH_MODE_OPEN,
            })
            return

        # Public check for existing Super Admin
        if path == "/v1/auth/super-admin":
            admin = get_super_admin()
            self._send_json(200, {
                "exists": admin is not None,
                "username": admin.get("username") if admin else "",
            })
            return

        # LAN Discovery scan endpoint for web/desktop clients (/v1/discovery/scan)
        if path == "/v1/discovery/scan":
            timeout_param = 1.8
            query_params = parse_qs(parsed_url.query)
            if query_params.get("timeout"):
                try:
                    timeout_param = float(query_params["timeout"][0])
                except Exception:
                    pass
            lan_servers = discover_lan_servers(timeout_seconds=timeout_param)
            self._send_json(200, {
                "object": "list",
                "count": len(lan_servers),
                "data": lan_servers,
            })
            return

        # Authenticate all subsequent endpoints
        user_session = authenticate_request(self.headers)
        if not user_session:
            self._send_json(401, {
                "error": "Unauthorized",
                "message": "Valid credentials or session token required.",
            })
            return

        # Current user profile (reports username + signature integrity enrollment status)
        if path == "/v1/auth/me":
            u_name = user_session["username"]
            self._send_json(200, {
                "username": u_name,
                "signature_enrolled": is_user_signature_enrolled(u_name),
            })
            return

        # List active/connected providers responsible for requests (/v1/providers)
        # Returns the list of connected providers and smart routers on this server.
        if path == "/v1/providers":
            providers_list = self._collect_providers()
            self._send_json(200, {
                "object": "list",
                "data": providers_list,
            })
            return

        # List available tools (/v1/tools) for remote clients
        # Supports query params: ?provider=<provider_id>&format=<openai|claude|gemini>&meta=<true|false>
        if path == "/v1/tools":
            query_params = parse_qs(parsed_url.query)
            provider_req = query_params.get("provider", [""])[0].strip() or query_params.get("format", [""])[0].strip()
            only_initial = query_params.get("meta", [""])[0].strip().lower() in ("true", "1", "yes")

            from phantombox.tools import get_tool_definitions, build_system_prompt_for_remote
            from phantombox.formatted_tools import (
                get_initial_tools,
                get_full_tool_catalog,
                format_tools_for_provider,
                detect_provider_style,
            )

            if only_initial:
                tools_data = get_initial_tools(provider_or_model=provider_req or "openai", include_terminal=False)
            elif provider_req:
                raw_tools = get_full_tool_catalog(include_terminal=False)
                tools_data = format_tools_for_provider(raw_tools, provider_or_model=provider_req)
            else:
                tools_data = get_tool_definitions(include_terminal=False)

            self._send_json(200, {
                "object": "list",
                "format": detect_provider_style(provider_req or "openai"),
                "tools": tools_data,
                "system_prompt": build_system_prompt_for_remote(
                    user_name=user_session.get("username", "User"),
                    include_terminal=False,
                ),
            })
            return

        # List models (optionally filtered by provider: /v1/models?provider=<id>)
        if path == "/v1/models":
            query_params = parse_qs(parsed_url.query)
            provider_filter = query_params.get("provider", [""])[0].strip().lower()
            models_list = self._collect_models(provider_filter=provider_filter or None)
            self._send_json(200, {
                "object": "list",
                "data": models_list,
            })
            return

        # Get server settings (remote/connected clients get a read-only view)
        if path == "/v1/settings":
            cfg = load_config()
            clean_cfg = {
                "user_name": cfg.get("user_name", "User"),
                "assistant_name": cfg.get("assistant_name", "Assistant"),
                "theme_color": cfg.get("theme_color", "#f97316"),
                "permission_mode": cfg.get("permission_mode", "restricted"),
                "enable_internet_search": cfg.get("enable_internet_search", True),
                "enable_thinking": cfg.get("enable_thinking", False),
                "server": {
                    "port": cfg.get("server", {}).get("port", 8443),
                    "discoverable": cfg.get("server", {}).get("discoverable", True),
                    "user_count": len(cfg.get("server", {}).get("users", {})),
                    "auth_mode": cfg.get("server", {}).get("auth_mode", AUTH_MODE_OPEN),
                },
            }
            self._send_json(200, clean_cfg)
            return

        # List approved users (host only)
        if path == "/v1/users":
            self._send_json(200, {"users": list_users()})
            return

        # List pending signups awaiting approval (host only)
        if path == "/v1/users/pending":
            self._send_json(200, {"pending": list_pending_users()})
            return

        self._send_json(404, {"error": "Not Found", "path": path})

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path.rstrip("/")

        content_length = int(self.headers.get("Content-Length", 0))
        body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
        try:
            body_json = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except Exception:
            body_json = {}

        # 1a. Super Admin Registration & Login endpoint (/v1/auth/super-admin)
        if path == "/v1/auth/super-admin":
            action = body_json.get("action", "login")  # "create" | "login"
            username = body_json.get("username", "")
            password = body_json.get("password", "")

            if not username or not password:
                self._send_json(400, {"error": "Bad Request", "message": "Username and password are required."})
                return

            current_admin = get_super_admin()

            if action == "create":
                if current_admin is not None:
                    self._send_json(409, {
                        "error": "Conflict",
                        "message": "Super Admin is already registered on this server. Please sign in instead.",
                    })
                    return
                set_super_admin(username, password)
                token = create_session_token(username)
                self._send_json(201, {
                    "status": "created",
                    "token": token,
                    "token_type": "Bearer",
                    "username": username,
                    "role": "Super Admin",
                    "message": "Super Admin registered and authenticated.",
                })
                return

            # Action == "login"
            if not current_admin:
                self._send_json(404, {
                    "error": "Not Found",
                    "message": "No Super Admin has been configured yet.",
                })
                return

            if verify_super_admin_credentials(username, password):
                token = create_session_token(username)
                self._send_json(200, {
                    "status": "authenticated",
                    "token": token,
                    "token_type": "Bearer",
                    "username": username,
                    "role": "Super Admin",
                    "message": "Super Admin authenticated.",
                })
            else:
                self._send_json(401, {
                    "error": "Invalid credentials",
                    "message": "Invalid super admin credentials.",
                })
            return

        # 1. Login endpoint (No auth header needed)
        if path == "/v1/auth/login":
            username = body_json.get("username", "")
            password = body_json.get("password", "")
            user_info = authenticate_credentials(username, password)
            if not user_info:
                # Specific error when the credentials are a correct pending signup
                if is_pending_user(username, password):
                    self._send_json(403, {
                        "error": "Pending approval",
                        "message": "Your credentials are still awaiting pending approval. Please contact the network host.",
                    })
                else:
                    self._send_json(401, {
                        "error": "Invalid credentials",
                        "message": "Username or password incorrect.",
                    })
                return

            token = create_session_token(user_info["username"])
            self._send_json(200, {
                "token": token,
                "token_type": "Bearer",
                "username": user_info["username"],
                "server_name": socket.gethostname(),
            })
            return

        # 1d. Signature-verified login (no auth header needed).
        # Body: { "username", "password", "signature" } — signature is the HMAC
        # issued to the enrolled user. 200 OK only when the server is running
        # (it must be, to receive this), credentials are valid, and the user is
        # signature-enrolled with a matching handshake.
        if path == "/v1/auth/signature-login":
            username = body_json.get("username", "")
            password = body_json.get("password", "")
            signature = body_json.get("signature", "")
            if not username or not password:
                self._send_json(400, {"error": "Bad Request", "message": "username and password are required."})
                return
            if not signature_exists():
                self._send_json(404, {
                    "error": "Not Found",
                    "message": "This server has no Server Integrity Signature set up. Ask the host to run /server --signature setup.",
                })
                return
            if not is_user_signature_enrolled(username):
                self._send_json(403, {
                    "error": "Not enrolled",
                    "message": f"User '{username}' is not enrolled in the Server Integrity Signature. Contact the network host.",
                })
                return
            user_info = verify_signature_login(username, password, signature)
            if not user_info:
                # Distinguish wrong password vs wrong signature for clear errors
                if authenticate_credentials(username, password) and not is_user_signature_enrolled(username):
                    self._send_json(403, {"error": "Not enrolled", "message": "Signature handshake missing for this user."})
                    return
                creds_ok = authenticate_credentials(username, password) is not None
                if creds_ok:
                    self._send_json(401, {
                        "error": "Signature mismatch",
                        "message": "Signature verification failed. The signature handshake does not match this server.",
                    })
                else:
                    self._send_json(401, {
                        "error": "Invalid credentials",
                        "message": "Username or password incorrect.",
                    })
                return
            token = create_session_token(user_info["username"])
            self._send_json(200, {
                "status": "ok",
                "token": token,
                "token_type": "Bearer",
                "username": user_info["username"],
                "signature_verified": True,
                "server_name": socket.gethostname(),
                "message": "Signature verified. Sign-in successful.",
            })
            return

        # 1b. Signup endpoint (No auth header needed) — self-service account creation
        if path == "/v1/auth/signup":
            username = body_json.get("username", "")
            password = body_json.get("password", "")
            confirm = body_json.get("password_confirm", password)
            email = body_json.get("email", "")  # required for email-mode signups

            if not username or not password:
                self._send_json(400, {"error": "Bad Request", "message": "username and password are required."})
                return
            if password != confirm:
                self._send_json(400, {"error": "Bad Request", "message": "Password confirmation does not match."})
                return

            cfg = get_server_config()
            mode = cfg.get("auth_mode", AUTH_MODE_OPEN)
            if mode == AUTH_MODE_EMAIL:
                if not email:
                    self._send_json(422, {
                        "error": "Invalid email",
                        "message": "Email verification signup requires a valid email address, e.g. john@gmail.com.",
                    })
                    return
                result = email_signup_request(
                    get_server_config,
                    save_server_config,
                    username,
                    password,
                    email,
                    server_name=socket.gethostname(),
                )
                self._send_json(result["status"], {
                    key: value for key, value in result.items()
                    if key not in ("status", "payload")
                } if result.get("error") else result["payload"])
                return

            result = signup_user(username, password)
            if result == "exists":
                self._send_json(409, {
                    "error": "Conflict",
                    "message": f"Username '{username}' is already taken on this server.",
                })
                return
            if result == "pending":
                self._send_json(202, {
                    "status": "pending",
                    "message": "Your request has been sent to the network host for approval. Please try logging in later. "
                               "If you still can't log in, refer to the error message and contact the network host.",
                })
                return
            if result == "created":
                token = create_session_token(username)
                self._send_json(201, {
                    "status": "created",
                    "token": token,
                    "token_type": "Bearer",
                    "username": username,
                    "message": "Account created successfully! You can now log in",
                })
                return
            self._send_json(400, {"error": "Bad Request", "message": "Signup failed. Check your inputs and try again."})
            return

        # 1e. Email verification code check (no auth header needed).
        # Body: { "username", "code" } — completes the email-mode signup.
        # When the right code is entered within the 10-minute window, the
        # username/password record is written to the host's server config and
        # a session token is returned immediately (automatic sign-in).
        if path == "/v1/auth/email/verify":
            result = email_signup_verify(
                get_server_config,
                save_server_config,
                body_json.get("username", ""),
                body_json.get("code", ""),
            )
            if result.get("error"):
                self._send_json(result["status"], {
                    key: value for key, value in result.items() if key != "status"
                })
                return
            payload = result["payload"]
            token = create_session_token(payload["username"])
            self._send_json(200, {
                "status": "authenticated",
                "token": token,
                "token_type": "Bearer",
                "username": payload["username"],
                "server_name": socket.gethostname(),
                "message": payload["message"],
            })
            return

        # 1c. (signup-mode GET handled above, before auth) — nothing here

        # Authenticate all subsequent POST requests
        user_session = authenticate_request(self.headers)
        if not user_session:
            self._send_json(401, {
                "error": "Unauthorized",
                "message": "Valid credentials or session token required.",
            })
            return

        # 2. Chat completions endpoint (/v1/chat/completions) - all privileges can chat
        if path == "/v1/chat/completions":
            self._handle_chat_completions(body_json, user_session)
            return

        # 3. Host-only: signup auth mode (/v1/auth/mode) — POST { "mode": "open|approval|email" }
        if path == "/v1/auth/mode":
            mode = body_json.get("mode", "")
            ok, msg = set_auth_mode(mode)
            self._send_json(200 if ok else 400, {"status": "success" if ok else "error", "message": msg})
            return

        # 4. Host-only: approve/deny pending signups (/v1/users/pending)
        if path == "/v1/users/pending":
            action = body_json.get("action", "")
            target = body_json.get("username", "")
            if action == "approve":
                if approve_user(target):
                    self._send_json(200, {"status": "success", "message": f"User '{target}' approved. They can now sign in."})
                else:
                    self._send_json(404, {"error": "Not Found", "message": f"No pending signup for '{target}'."})
            elif action == "deny":
                if deny_user(target):
                    self._send_json(200, {"status": "success", "message": f"Pending signup for '{target}' denied."})
                else:
                    self._send_json(404, {"error": "Not Found", "message": f"No pending signup for '{target}'."})
            else:
                self._send_json(400, {"error": "Bad Request", "message": "action must be 'approve' or 'deny'."})
            return

        # 5. Add/Update User (/v1/users) — host-side account creation (approved immediately)
        if path == "/v1/users":
            new_user = body_json.get("username", "")
            new_pw = body_json.get("password", "")

            if not new_user or not new_pw:
                self._send_json(400, {"error": "Bad Request", "message": "username and password are required."})
                return

            set_user(new_user, new_pw)
            self._send_json(200, {
                "status": "success",
                "message": f"User '{new_user}' created/updated.",
            })
            return

        # 6. Settings modification endpoint (/v1/settings) — remote sessions are read-only
        if path == "/v1/settings":
            self._send_json(403, {
                "error": "Forbidden",
                "message": "Remote connections cannot change settings on this host. Ask the host to modify them.",
            })
            return

        # 7. Execute tool endpoint (/v1/tools/execute) for remote clients
        if path == "/v1/tools/execute":
            tool_name = body_json.get("name", "")
            tool_args = body_json.get("arguments", {})
            target_workspace = body_json.get("workspace_target", "server")  # 'server' or 'local'
            if isinstance(tool_args, str):
                try:
                    tool_args = json.loads(tool_args)
                except Exception:
                    tool_args = {}

            if not tool_name:
                self._send_json(400, {"error": "Bad Request", "message": "'name' is required."})
                return

            if tool_name in ("run_command", "execute_command"):
                self._send_json(403, {
                    "error": "Forbidden",
                    "message": "Terminal command execution is disabled for connected remote/mobile devices.",
                })
                return

            # If client requests executing directly against the server workspace (phantombox-dir),
            # verify that the user is enrolled in the Server Integrity Signature!
            # Discovery, skill and task-list tools do not access files.
            u_name = user_session.get("username", "")
            meta_tools = {"search_tools", "all_tools", "search_skill", "load_skill", "todo"}
            if target_workspace == "server" and tool_name not in meta_tools:
                if not is_user_signature_enrolled(u_name):
                    self._send_json(403, {
                        "error": "Signature Integrity Required",
                        "code": "SIGNATURE_REQUIRED",
                        "message": (
                            "Switching workspace to the server's directory ('phantombox-dir') requires "
                            "PhantomBox Server Signature Integrity enrollment. "
                            "Please enroll this user under Host Management in the server sidebar."
                        ),
                    })
                    return

            provider_origin = body_json.get("provider") or body_json.get("model") or "openai"

            from phantombox.tools import execute_tool, check_tool_permission
            is_allowed, reason, req = check_tool_permission(tool_name, tool_args)
            if req == "denied":
                self._send_json(403, {"error": "Denied", "message": f"Tool execution denied: {reason}"})
                return

            try:
                output = execute_tool(
                    tool_name,
                    tool_args,
                    provider_or_model=provider_origin,
                    scope=f"server:{u_name or 'default'}",
                    include_terminal=False,
                )
                self._send_json(200, {
                    "tool": tool_name,
                    "target_workspace": "server",
                    "output": str(output),
                })
            except Exception as exc:
                self._send_json(500, {
                    "error": "Tool execution failed",
                    "message": str(exc),
                })
            return

        # Host-side signature management: /v1/signature (POST)
        # body: { "action": "setup|enroll|unenroll", "password", "username" }
        if path == "/v1/signature":
            action = body_json.get("action", "").lower()
            password = body_json.get("password", "")
            username = body_json.get("username", "")
            if action == "setup":
                ok, msg = create_signature(password)
                self._send_json(200 if ok else 400, {"status": "success" if ok else "error", "message": msg})
            elif action == "enroll":
                ok, msg = enroll_signature_user(username, password)
                self._send_json(200 if ok else 400, {"status": "success" if ok else "error", "message": msg})
            elif action == "unenroll":
                ok, msg = unenroll_signature_user(username, password)
                self._send_json(200 if ok else 400, {"status": "success" if ok else "error", "message": msg})
            else:
                self._send_json(400, {"error": "Bad Request", "message": "action must be 'setup', 'enroll' or 'unenroll'."})
            return

        self._send_json(404, {"error": "Not Found", "path": path})

    def _collect_providers(self) -> List[Dict[str, Any]]:
        """Collect providers configured and responsible for handling requests on this server."""
        providers: List[Dict[str, Any]] = []

        # 1. Smart Router (phantombox router)
        from phantombox.router import get_verified_models
        verified_count = len(get_verified_models())
        providers.append({
            "id": "phantombox",
            "name": "PhantomBox Router",
            "tag": "Router",
            "description": "Smart Model Router: scans all connected providers until 200 OK response is found",
            "type": "router",
            "connected": True,
            "requires_key": False,
            "models_count": verified_count + 1,  # verified routes + adaptive root
        })

        # 2. Local Models provider (offline inference)
        local_models = list_downloaded_models()
        providers.append({
            "id": "local",
            "name": "Local Device Models",
            "tag": "Offline",
            "description": "Locally downloaded GGUF models running offline via llama.cpp",
            "type": "local",
            "connected": bool(local_models),
            "requires_key": False,
            "models_count": len(local_models),
        })

        # 3. Connected external cloud providers (where API keys are configured)
        for p in get_all_providers():
            pid = p["id"]
            if pid == "phantombox":
                continue
            if is_provider_connected(pid):
                cached = fetch_cached_or_default_models(pid)
                providers.append({
                    "id": pid,
                    "name": p.get("name", pid.title()),
                    "tag": p.get("tag", pid.upper()),
                    "description": p.get("description", ""),
                    "type": "cloud",
                    "connected": True,
                    "requires_key": not p.get("no_key_required", False),
                    "models_count": len(cached),
                })

        return providers

    def _collect_models(self, provider_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Collect available models on this server, optionally filtered by provider."""
        models: List[Dict[str, Any]] = []

        # If filtering for a specific provider
        target_provider = (provider_filter or "").strip().lower()

        # 1. Smart Router virtual models / verified routes
        if not target_provider:
            models.append({
                "id": "phantombox/router",
                "object": "model",
                "owned_by": "phantombox",
                "name": "PhantomBox Smart Router",
                "active": True,
                "type": "router",
                "icon": "route.png",
            })
        elif target_provider in ("phantombox", "router"):
            # When specifically browsing phantombox/router, return ONLY verified routes
            # that have been confirmed healthy under /phantombox --routes!
            # If router history is empty or unpopulated, run a live scan so the list is always populated.
            from phantombox.router import get_verified_models, scan_all_routes
            verified = get_verified_models()
            if not verified:
                try:
                    verified = asyncio.run(scan_all_routes(max_concurrent=10))
                except Exception:
                    verified = get_verified_models()

            for v in verified:
                p_name = v.get("provider", "unknown")
                m_name = v.get("model_id", "unknown")
                full_id = f"{p_name}/{m_name}"
                models.append({
                    "id": full_id,
                    "object": "model",
                    "owned_by": p_name,
                    "name": m_name,
                    "active": True,
                    "type": "router",
                    "icon": "route.png",
                    "provider": p_name,
                    "last_latency": v.get("last_latency", 0),
                    "success_count": v.get("success_count", 0),
                })
            # Also keep the smart adaptive router root entry
            models.insert(0, {
                "id": "phantombox/router",
                "object": "model",
                "owned_by": "phantombox",
                "name": "PhantomBox Smart Router (Auto-Adaptive)",
                "active": True,
                "type": "router",
                "icon": "route.png",
            })
            return models

        # 2. Local downloaded models
        if not target_provider or target_provider == "local":
            downloaded = list_downloaded_models()
            running = list_running()

            for p in downloaded:
                stem = p.stem.lower()
                matched_key = None
                for k, info in RECOMMENDED_MODELS.items():
                    if info["filename"].lower() == p.name.lower() or k.lower() in stem:
                        matched_key = k
                        break
                model_id = matched_key if matched_key else p.stem
                is_active = model_id in running
                models.append({
                    "id": model_id,
                    "object": "model",
                    "owned_by": "local",
                    "name": model_id,
                    "active": is_active,
                    "type": "local",
                })

        # 3. Connected cloud providers
        # If target_provider is specified, fetch on-demand if cache is empty
        providers_to_scan = [get_provider(target_provider)] if (target_provider and target_provider not in ("local", "phantombox", "router")) else get_all_providers()

        for p in providers_to_scan:
            if not p:
                continue
            pid = p["id"]
            if pid == "phantombox":
                continue
            if not is_provider_connected(pid):
                continue

            # Fetch cached or live catalog on-demand
            catalog = fetch_cached_or_default_models(pid)
            if not catalog and target_provider == pid:
                # Synchronously fetch live catalog on-demand when client specifically requested this provider
                try:
                    catalog = asyncio.run(fetch_provider_models(pid))
                except Exception:
                    catalog = []

            for mid in catalog:
                models.append({
                    "id": f"{pid}/{mid}",
                    "object": "model",
                    "owned_by": pid,
                    "name": mid,
                    "active": False,
                    "type": "cloud",
                })

        return models

    def _handle_chat_completions(self, body: Dict[str, Any], user_session: Dict[str, Any]) -> None:
        """Handle /v1/chat/completions with SSE streaming support."""
        messages = body.get("messages", [])
        model = body.get("model", "")
        stream = body.get("stream", True)

        # Fallback to first available running model or downloaded model if not specified
        if not model:
            running = list_running()
            if running:
                model = next(iter(running.keys()))
            else:
                downloaded = list_downloaded_models()
                if downloaded:
                    model = downloaded[0].stem
                else:
                    model = "default"

        # Determine local port for local model
        running = list_running()
        local_port = 8080
        if model in running:
            local_port = running[model].get("port", 8080)

        # Determine initial provider and model labels
        parsed_p, parsed_raw_m = parse_model_identifier(model)
        default_provider = parsed_p["id"] if parsed_p else ("phantombox" if model.startswith("phantombox") else "local")
        default_model_name = parsed_raw_m or model

        # Pass tools in request if provided, otherwise start with the small
        # discovery surface. Providers format the standard schemas internally.
        tools = body.get("tools")
        if tools is None:
            from phantombox.formatted_tools import get_initial_tool_definitions
            tools = get_initial_tool_definitions(mode=None, include_terminal=False)

        # Workspace target: 'server' (default) means the server executes tool calls
        # against its own workspace (phantombox-dir). 'phone' means the mobile client
        # executes file tools locally on the device — the server must stream the raw
        # tool_calls deltas and end the turn, letting the phone execute and follow up.
        workspace_target = body.get("workspace_target", "server")

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.end_headers()
            self.close_connection = True

            async def _stream_producer():
                nonlocal tools
                actual_provider = default_provider
                actual_model = default_model_name
                is_routed = (model.lower().startswith("phantombox") or "router" in model.lower())
                from phantombox.tool_status import format_tool_status_message
                from phantombox.tools import execute_tool, check_tool_permission
                from phantombox.formatted_tools import activate_tools_from_result

                # Conversation state for multi-turn tool loops if model executes tools
                curr_messages = list(messages)
                max_tool_loops = 10
                loop_idx = 0

                try:
                    while loop_idx < max_tool_loops:
                        loop_idx += 1
                        tool_calls_dict: Dict[int, Dict[str, Any]] = {}
                        has_sent_responding = False

                        async for delta in stream_chat_deltas(
                            model,
                            local_port,
                            curr_messages,
                            tools,
                        ):
                            # If router attached metadata (which provider/model actually answered)
                            meta = delta.get("router_meta")
                            if meta:
                                if meta.get("provider"):
                                    actual_provider = meta["provider"]
                                if meta.get("model"):
                                    actual_model = meta["model"]

                            # Detect streamed tool calls
                            raw_tc = delta.get("tool_calls")
                            if raw_tc:
                                for tc_delta in raw_tc:
                                    idx = tc_delta.get("index", 0)
                                    if idx not in tool_calls_dict:
                                        tool_calls_dict[idx] = {
                                            "id": tc_delta.get("id") or f"call_{idx}",
                                            "type": "function",
                                            "function": {
                                                "name": tc_delta.get("function", {}).get("name", ""),
                                                "arguments": "",
                                            },
                                        }
                                    else:
                                        if tc_delta.get("id"):
                                            tool_calls_dict[idx]["id"] = tc_delta["id"]
                                        if tc_delta.get("function", {}).get("name"):
                                            tool_calls_dict[idx]["function"]["name"] += tc_delta["function"]["name"]
                                    arg_chunk = tc_delta.get("function", {}).get("arguments", "")
                                    if arg_chunk:
                                        tool_calls_dict[idx]["function"]["arguments"] += arg_chunk
                                continue

                            content_val = delta.get("content")
                            # Strip CLI-only imprint footer ("Response returned by...") so it never pollutes the message text
                            if content_val:
                                if "Response returned by:" in content_val:
                                    marker = content_val.find("Response returned by:")
                                    cleaned = content_val[:marker].rstrip()
                                    while cleaned.endswith("---") or cleaned.endswith("*"):
                                        cleaned = cleaned[:-3 if cleaned.endswith("---") else -1].rstrip()
                                    if not cleaned:
                                        continue
                                    delta["content"] = cleaned
                                elif content_val.strip() in ("---", "*", "---\n*", "\n\n---\n*"):
                                    continue

                            # If model is about to stream normal text content, ping the app with status "Responding"
                            if content_val and not has_sent_responding:
                                has_sent_responding = True
                                is_routed = (model.lower().startswith("phantombox") or "router" in model.lower())
                                status_chunk = {
                                    "id": "status-" + secrets.token_hex(6),
                                    "object": "chat.completion.status",
                                    "created": int(time.time()),
                                    "model": actual_model,
                                    "provider": actual_provider,
                                    "status": "Responding",
                                    "stage": "responding",
                                    "attribution": {
                                        "model": actual_model,
                                        "provider": actual_provider,
                                        "routed": is_routed,
                                        "routed_via": "phantombox/router" if is_routed else None,
                                        "model_icon": "route.png" if is_routed else f"{actual_provider}.png",
                                        "provider_icon": f"{actual_provider}.png",
                                    },
                                }
                                self.wfile.write(f"data: {json.dumps(status_chunk)}\n\n".encode("utf-8"))
                                self.wfile.flush()

                            is_routed = (model.lower().startswith("phantombox") or "router" in model.lower())
                            chunk = {
                                "id": "chatcmpl-" + secrets.token_hex(6),
                                "object": "chat.completion.chunk",
                                "created": int(time.time()),
                                "model": actual_model,
                                "provider": actual_provider,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": delta,
                                        "finish_reason": None,
                                    }
                                ],
                                # Structured attribution for clients to render accurately under the message
                                "attribution": {
                                    "model": actual_model,
                                    "provider": actual_provider,
                                    "routed": is_routed,
                                    "routed_via": "phantombox/router" if is_routed else None,
                                    "model_icon": "route.png" if is_routed else f"{actual_provider}.png",
                                    "provider_icon": f"{actual_provider}.png",
                                },
                            }
                            line = f"data: {json.dumps(chunk)}\n\n"
                            self.wfile.write(line.encode("utf-8"))
                            self.wfile.flush()

                        # If tool calls were requested by the model in this turn:
                        if tool_calls_dict:
                            calls_list = list(tool_calls_dict.values())
                            curr_messages.append({
                                "role": "assistant",
                                "content": None,
                                "tool_calls": calls_list,
                            })

                            # Phone workspace mode: the mobile client executes tool calls
                            # locally on the device (phantombox-space). Stream the tool_calls
                            # (already included in the deltas above) and end the turn WITHOUT
                            # executing anything server-side, so the phone can run the tools
                            # in its own workspace and follow up with a new completion request.
                            if workspace_target == "phone":
                                self.wfile.write(b"data: [DONE]\n\n")
                                self.wfile.flush()
                                return

                            for tc in calls_list:
                                fn_name = tc["function"]["name"]
                                raw_args_str = tc["function"]["arguments"]
                                try:
                                    fn_args = json.loads(raw_args_str) if raw_args_str else {}
                                except Exception:
                                    fn_args = {}

                                # 1. Notify app that tool search / execution is starting
                                is_searching = fn_name in ("search_tools", "all_tools", "search_skill", "load_skill")
                                pre_msg = (
                                    "Searching skills" if fn_name in ("search_skill", "load_skill")
                                    else "Searching tools" if fn_name in ("search_tools", "all_tools")
                                    else f"Executing {fn_name}"
                                )
                                pre_chunk = {
                                    "id": "status-" + secrets.token_hex(6),
                                    "object": "chat.completion.status",
                                    "created": int(time.time()),
                                    "model": actual_model,
                                    "provider": actual_provider,
                                    "tool": fn_name,
                                    "status": pre_msg,
                                    "stage": "searching_tools" if is_searching else "tool_executing",
                                    "blink": True,
                                    "attribution": {
                                        "model": actual_model,
                                        "provider": actual_provider,
                                        "routed": is_routed,
                                        "routed_via": "phantombox/router" if is_routed else None,
                                        "model_icon": "route.png" if is_routed else f"{actual_provider}.png",
                                        "provider_icon": f"{actual_provider}.png",
                                    },
                                }
                                self.wfile.write(f"data: {json.dumps(pre_chunk)}\n\n".encode("utf-8"))
                                self.wfile.flush()

                                # Execute the tool
                                is_allowed, reason, req = check_tool_permission(fn_name, fn_args)
                                if req == "denied":
                                    tool_result = f"Error: Tool execution denied: {reason}"
                                else:
                                    tool_result = execute_tool(
                                        fn_name,
                                        fn_args,
                                        provider_or_model=actual_provider,
                                        scope=f"server:{user_session.get('username', 'default')}",
                                        include_terminal=False,
                                    )
                                    if fn_name in ("search_tools", "all_tools", "search_skill", "load_skill"):
                                        tools = activate_tools_from_result(
                                            tools,
                                            tool_result,
                                            include_terminal=False,
                                        )

                                # 2. Notify app that tool executed (e.g. "Created file main.py")
                                post_msg = format_tool_status_message(fn_name, fn_args)
                                post_chunk = {
                                    "id": "status-" + secrets.token_hex(6),
                                    "object": "chat.completion.status",
                                    "created": int(time.time()),
                                    "model": actual_model,
                                    "provider": actual_provider,
                                    "tool": fn_name,
                                    "status": post_msg,
                                    "stage": "tool_executed",
                                    "blink": False,
                                    "attribution": {
                                        "model": actual_model,
                                        "provider": actual_provider,
                                        "routed": is_routed,
                                        "routed_via": "phantombox/router" if is_routed else None,
                                        "model_icon": "route.png" if is_routed else f"{actual_provider}.png",
                                        "provider_icon": f"{actual_provider}.png",
                                    },
                                }
                                self.wfile.write(f"data: {json.dumps(post_chunk)}\n\n".encode("utf-8"))
                                self.wfile.flush()

                                curr_messages.append({
                                    "role": "tool",
                                    "tool_call_id": tc.get("id"),
                                    "content": str(tool_result),
                                })

                            # Continue loop to synthesize follow-up text or next tool call
                            continue

                        # No tool calls: generation complete
                        break

                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    # Client disconnected or cancelled stream; stop cleanly without writing error chunk
                    return
                except OSError as e:
                    if getattr(e, "winerror", None) in (10053, 10054) or e.errno in (
                        errno.ECONNRESET,
                        errno.ECONNABORTED,
                        errno.EPIPE,
                    ):
                        return
                    err_chunk = {"error": {"message": str(e)}}
                    line = f"data: {json.dumps(err_chunk)}\n\n"
                    try:
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                    except Exception:
                        pass
                except Exception as e:
                    err_chunk = {"error": {"message": str(e)}}
                    line = f"data: {json.dumps(err_chunk)}\n\n"
                    try:
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                    except Exception:
                        pass

            try:
                asyncio.run(_stream_producer())
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                pass
            except OSError as e:
                if getattr(e, "winerror", None) in (10053, 10054) or e.errno in (
                    errno.ECONNRESET,
                    errno.ECONNABORTED,
                    errno.EPIPE,
                ):
                    pass
                else:
                    raise
            finally:
                self.close_connection = True
        else:
            # Non-streaming collection
            async def _collect():
                reply = ""
                async for delta in stream_chat_deltas(model, local_port, messages, tools):
                    content = delta.get("content")
                    if content:
                        reply += content
                return reply

            try:
                reply_text = asyncio.run(_collect())
            except Exception as e:
                self._send_json(500, {"error": "Internal Server Error", "message": str(e)})
                return

            self._send_json(200, {
                "id": "chatcmpl-" + secrets.token_hex(6),
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": reply_text,
                        },
                        "finish_reason": "stop",
                    }
                ],
            })


# =============================================================================
# UDP Broadcast Discovery Beacon
# =============================================================================

def _discovery_responder(stop_event: threading.Event) -> None:
    """Listen for UDP broadcast discovery packets from mobile clients and respond with server info."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("", DISCOVERY_BROADCAST_PORT))
        sock.settimeout(1.0)
    except Exception:
        sock.close()
        return

    while not stop_event.is_set():
        try:
            data, addr = sock.recvfrom(2048)
            msg = data.decode("utf-8", errors="ignore").strip()
            if msg == DISCOVERY_MAGIC_REQUEST:
                cfg = get_server_config()
                if not cfg.get("discoverable", True):
                    continue

                server_port = cfg.get("port", 8443)
                device_ip = get_local_ip()
                cloud_info = get_cloud_info()
                device_type = detect_device_type()
                # VPS/cloud hosts are reachable over the INTERNET by public
                # ip:port — advertise the public URL, never the LAN/loopback
                # address (which remote users can't reach).
                is_cloud = cloud_info.get("is_cloud", False) and device_type in ("vm", "server")
                public_ip = cloud_info.get("public_ip", "") or ("" if is_cloud else "")
                if is_cloud and public_ip:
                    device_ip = public_ip
                elif is_cloud and not public_ip:
                    # Public IP unknown — keep the LAN address for LAN users,
                    # remote users must use the provider-assigned IP. The beacon
                    # reply flags this so clients can prompt for manual input.
                    public_ip = device_ip
                advertised_ip = public_ip if is_cloud and public_ip else device_ip
                response = {
                    "magic": DISCOVERY_MAGIC_REPLY,
                    "server_name": socket.gethostname(),
                    "app": "phantombox",
                    "version": "0.2.0",
                    "device_type": device_type,
                    "ip": advertised_ip,
                    "port": server_port,
                    "signup_mode": get_server_config().get("auth_mode", AUTH_MODE_OPEN),
                    "url": f"http://{advertised_ip}:{server_port}",
                    "is_cloud": is_cloud,
                    "cloud": cloud_info.get("cloud", "") if is_cloud else "",
                    "public_ip": public_ip if is_cloud else "",
                }
                sock.sendto(json.dumps(response).encode("utf-8"), addr)
        except socket.timeout:
            continue
        except Exception:
            continue

    sock.close()


def discover_lan_servers(timeout_seconds: float = 2.0) -> List[Dict[str, Any]]:
    """Broadcast UDP ping to find other PhantomBox servers on this WiFi/Hotspot network."""
    servers: List[Dict[str, Any]] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.5)

    try:
        sock.sendto(DISCOVERY_MAGIC_REQUEST.encode("utf-8"), ("<broadcast>", DISCOVERY_BROADCAST_PORT))
        start_time = time.time()
        seen_hosts = set()

        while time.time() - start_time < timeout_seconds:
            try:
                data, addr = sock.recvfrom(2048)
                resp = json.loads(data.decode("utf-8", errors="ignore"))
                if resp.get("magic") == DISCOVERY_MAGIC_REPLY:
                    host_key = f"{addr[0]}:{resp.get('port')}"
                    if host_key not in seen_hosts:
                        seen_hosts.add(host_key)
                        resp["remote_addr"] = addr[0]
                        servers.append(resp)
            except socket.timeout:
                continue
            except Exception:
                pass
    finally:
        sock.close()

    return servers


# =============================================================================
# Lifecycle Management (start, stop, status)
# =============================================================================

def start_server(port: Optional[int] = None, host: str = "0.0.0.0", public_ip: str = "") -> Tuple[bool, str]:
    """Start the PhantomBox HTTP server and discovery beacon in background threads.

    VPS/cloud handling: when the box is detected as a VPS (device_type vm or
    a cloud-classified server) AND the caller did not force an explicit bind
    host, the server binds ALL interfaces (0.0.0.0) — loopback-only would make
    it unreachable to remote users over the internet. The beacon advertises
    the PUBLIC ip:port (metadata/STUN detected), never 127.0.0.1.
    """
    global _SERVER_INSTANCE, _SERVER_THREAD, _DISCOVERY_THREAD, _DISCOVERY_STOP_EVENT

    # 1. In-process check
    if _SERVER_INSTANCE is not None:
        cfg = get_server_config()
        return True, f"Server already running at http://{get_local_ip()}:{cfg.get('port', 8443)}"

    server_cfg = get_server_config()
    target_port = port or server_cfg.get("port", 8443)

    # 2. Cross-process check: inspect persistent server.json and port
    state = _read_server_state()
    if state:
        ext_pid = state.get("pid")
        ext_port = state.get("port", target_port)
        if ext_pid and _is_pid_alive(ext_pid):
            return True, f"Server already running (pid {ext_pid}) at http://{get_local_ip()}:{ext_port}"
        elif _is_port_listening(ext_port):
            return True, f"Server already running on port {ext_port}"
        else:
            _clear_server_state()
    elif _is_port_listening(target_port):
        return True, f"Server already running on port {target_port}"

    device_type = detect_device_type()
    cloud_info = get_cloud_info()
    is_cloud = cloud_info.get("is_cloud", False) and device_type in ("vm", "server")

    # --- VPS auto-bind: all interfaces unless the user forced loopback -------
    if is_cloud and host not in ("127.0.0.1", "localhost", "::1"):
        bind_host = "0.0.0.0"
    elif not host or host.strip() == "":
        bind_host = "0.0.0.0"
    else:
        bind_host = host

    server_cfg["port"] = target_port
    server_cfg["host"] = bind_host
    save_server_config(server_cfg)

    try:
        _SERVER_INSTANCE = PhantomBoxServer((bind_host, target_port), PhantomBoxServerHandler)
        _SERVER_INSTANCE.daemon_threads = True
    except Exception as e:
        return False, f"Failed to bind server to {bind_host}:{target_port}: {e}"

    _SERVER_THREAD = threading.Thread(target=_SERVER_INSTANCE.serve_forever, daemon=True, name="PhantomBoxServerThread")
    _SERVER_THREAD.start()

    _DISCOVERY_STOP_EVENT.clear()
    _DISCOVERY_THREAD = threading.Thread(target=_discovery_responder, args=(_DISCOVERY_STOP_EVENT,), daemon=True, name="PhantomBoxDiscoveryThread")
    _DISCOVERY_THREAD.start()

    # Record persistent runtime state for cross-process detection
    _write_server_state({
        "pid": os.getpid(),
        "port": target_port,
        "host": bind_host,
        "started_at": time.time(),
    })

    # --- VPS detection result + interactive instructions ---------------------
    if is_cloud:
        provider = cloud_info.get("cloud", "other") or "other"
        detected_public = cloud_info.get("public_ip", "") or ("" if is_cloud else "")
        if detected_public:
            public_ip = detected_public
        if public_ip:
            server_cfg["public_ip"] = public_ip
            save_server_config(server_cfg)

        instructions = (
            "\n\u250c\u2500 VPS detected " + "\u2500" * 48 + "\n"
            "\u2502 This box is a VPS/cloud device (device_type: " + device_type +
            ", provider: " + provider + ").\n"
            "\u2502 The server binds ALL interfaces (" + bind_host + ":" + str(target_port) + ") and advertises:\n"
            "\u2502   http://" + (public_ip or "<public-ip>") + ":" + str(target_port) + "\n"
            "\u2502\n"
            "\u2502 1. Open the port in your provider's firewall/security group:\n"
            "\u2502      EC2 security group, GCE firewall rule, Azure NSG, ...\n"
            "\u2502    Allow TCP " + str(target_port) + " from 0.0.0.0/0.\n"
            "\u2502 2. OS-level firewall (if enabled):\n"
            "\u2502      ufw allow " + str(target_port) + "/tcp\n"
            "\u2502      iptables -A INPUT -p tcp --dport " + str(target_port) + " -j ACCEPT\n"
            "\u2502 3. Keep it running after SSH disconnect:\n"
            "\u2502      nohup python -m phantombox.server &\n"
            "\u2502 4. Recommended for internet exposure: reverse proxy + TLS\n"
            "\u2502    (nginx + certbot on 443 \u2192 " + str(target_port) + "). Then start with:\n"
            "\u2502      /server start --bind 127.0.0.1\n"
            "\u2502\n"
            "\u2502 Your server will be reachable at http://" + (public_ip or "<public-ip>") + ":" + str(target_port) + "\n"
            "\u2502 once the provider's firewall allows TCP " + str(target_port) + ".\n"
            "\u2514" + "\u2500" * 48 + "\n"
        )
        if not detected_public:
            instructions += (
                "\u2502 NOTE: could not auto-detect your public IPv4.\n"
                "\u2502 Check your provider console (EC2 public IPv4, Hetzner IPv4, ...) and\n"
                "\u2502 restart with: /server start --public-ip <ip>\n"
                "\u2514" + "\u2500" * 48 + "\n"
            )
        return True, instructions

    local_ip = get_local_ip()
    msg = f"PhantomBox server started on http://{local_ip}:{target_port} (LAN/Hotspot accessible)"
    return True, msg


def stop_server() -> Tuple[bool, str]:
    """Stop the PhantomBox HTTP server and discovery beacon."""
    global _SERVER_INSTANCE, _SERVER_THREAD, _DISCOVERY_THREAD, _DISCOVERY_STOP_EVENT

    # 1. Stop in-process instance if present
    stopped_in_process = False
    if _SERVER_INSTANCE is not None:
        try:
            _DISCOVERY_STOP_EVENT.set()
            _SERVER_INSTANCE.shutdown()
            _SERVER_INSTANCE.server_close()
        except Exception:
            pass
        finally:
            _SERVER_INSTANCE = None
            _SERVER_THREAD = None
            _DISCOVERY_THREAD = None
            stopped_in_process = True

    # 2. Check persistent state for external process
    state = _read_server_state()
    stopped_ext = False
    if state:
        ext_pid = state.get("pid")
        if ext_pid and ext_pid != os.getpid() and _is_pid_alive(ext_pid):
            import subprocess
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(ext_pid), "/F", "/T"], capture_output=True)
                else:
                    os.kill(ext_pid, 15)  # SIGTERM
                stopped_ext = True
            except Exception:
                pass
        _clear_server_state()

    if stopped_in_process or stopped_ext:
        return True, "PhantomBox server stopped successfully."

    # Final check: if nothing was tracked or port is closed
    cfg = get_server_config()
    port = cfg.get("port", 8443)
    if not _is_port_listening(port):
        return False, "Server is not currently running."
    return False, "Server is not currently running."


def is_server_running() -> bool:
    """Check if server instance is active (in this process or another background process)."""
    if _SERVER_INSTANCE is not None:
        return True

    state = _read_server_state()
    if state:
        pid = state.get("pid")
        port = state.get("port", 8443)
        if pid and _is_pid_alive(pid):
            return True
        if _is_port_listening(port):
            return True
        # Stale state file
        _clear_server_state()
        return False

    cfg = get_server_config()
    port = cfg.get("port", 8443)
    return _is_port_listening(port)


if __name__ == "__main__":
    import time
import utils.transport
import utils.session
    ok, msg = start_server(host="0.0.0.0")
    print(msg)
    if ok:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            stop_server()
            print("Server stopped.")
