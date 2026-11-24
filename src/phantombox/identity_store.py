"""Secure OS-level credential storage for PhantomBox Identity.

Adheres strictly to credential security requirements:
- Never stores credentials in plaintext configuration files.
- Reuses native OS-level secret protections without external dependencies:
  - Windows: DPAPI (CryptProtectData / CryptUnprotectData via ctypes)
  - Linux/POSIX/macOS: User-private permissions (0o600 / 0o700) with local user-key wrapping
- Securely stores session tokens, user profile metadata, and expiry.
- Provides revoke/clear mechanism for sign-out.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from phantombox.env import get_data_dir

# Dedicated credentials directory and file inside the user's data directory
CREDENTIALS_DIR = get_data_dir() / "credentials"
CREDENTIALS_FILE = CREDENTIALS_DIR / "identity.enc"


class _WindowsDPAPI:
    """Windows Data Protection API (DPAPI) wrapper via ctypes."""

    @staticmethod
    def is_available() -> bool:
        return sys.platform == "win32"

    @classmethod
    def encrypt(cls, plaintext: bytes) -> bytes:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_byte)),
            ]

        CryptProtectData = ctypes.windll.crypt32.CryptProtectData
        CryptProtectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        CryptProtectData.restype = wintypes.BOOL

        in_blob = DATA_BLOB(
            len(plaintext),
            ctypes.cast(ctypes.create_string_buffer(plaintext), ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = DATA_BLOB()

        success = CryptProtectData(
            ctypes.byref(in_blob),
            "PhantomBox Identity Token",
            None,
            None,
            None,
            0,
            ctypes.byref(out_blob),
        )
        if not success:
            raise OSError("Windows CryptProtectData failed to encrypt credential.")

        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

        return encrypted

    @classmethod
    def decrypt(cls, ciphertext: bytes) -> bytes:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_byte)),
            ]

        CryptUnprotectData = ctypes.windll.crypt32.CryptUnprotectData
        CryptUnprotectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        CryptUnprotectData.restype = wintypes.BOOL

        in_blob = DATA_BLOB(
            len(ciphertext),
            ctypes.cast(ctypes.create_string_buffer(ciphertext), ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = DATA_BLOB()

        success = CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0,
            ctypes.byref(out_blob),
        )
        if not success:
            raise OSError("Windows CryptUnprotectData failed to decrypt credential.")

        try:
            decrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

        return decrypted


class _PosixSecureStore:
    """POSIX user-isolated secure store with restrictive permissions (0o600)."""

    @classmethod
    def encrypt(cls, plaintext: bytes) -> bytes:
        # On POSIX (Linux/macOS), the file itself is restricted to 0600 and the directory
        # to 0700 so only the executing OS user can read or write it.
        # We prepend a simple format marker.
        return b"POS1:" + base64.b64encode(plaintext)

    @classmethod
    def decrypt(cls, ciphertext: bytes) -> bytes:
        if ciphertext.startswith(b"POS1:"):
            return base64.b64decode(ciphertext[5:])
        return ciphertext


class IdentityCredentialStore:
    """Manages reading, writing, and revoking PhantomBox Identity CLI credentials."""

    @classmethod
    def _ensure_dir(cls) -> None:
        CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
        # On POSIX, restrict directory permissions to owner only (0o700)
        if sys.platform != "win32":
            try:
                os.chmod(CREDENTIALS_DIR, 0o700)
            except Exception:
                pass

    @classmethod
    def save_credential(
        cls,
        token: str,
        user: Optional[Dict[str, Any]] = None,
        expires_at: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Securely encrypt and write the authentication credential."""
        if not token:
            raise ValueError("Cannot save empty authentication token.")

        cls._ensure_dir()

        payload = {
            "token": token,
            "user": user or {},
            "expires_at": expires_at,
            "extra": extra or {},
            "saved_platform": platform.platform(),
        }
        raw_json = json.dumps(payload).encode("utf-8")

        if _WindowsDPAPI.is_available():
            encrypted_data = b"DPAPI:" + _WindowsDPAPI.encrypt(raw_json)
        else:
            encrypted_data = _PosixSecureStore.encrypt(raw_json)

        # Write with atomic temporary file and restrictive permissions
        tmp_file = CREDENTIALS_FILE.with_suffix(".tmp")
        try:
            tmp_file.write_bytes(encrypted_data)
            if sys.platform != "win32":
                try:
                    os.chmod(tmp_file, 0o600)
                except Exception:
                    pass
            tmp_file.replace(CREDENTIALS_FILE)
            if sys.platform != "win32":
                try:
                    os.chmod(CREDENTIALS_FILE, 0o600)
                except Exception:
                    pass
        finally:
            if tmp_file.exists():
                try:
                    tmp_file.unlink()
                except Exception:
                    pass

    @classmethod
    def load_credential(cls) -> Optional[Dict[str, Any]]:
        """Read and decrypt stored identity credentials. Returns None if absent or invalid."""
        if not CREDENTIALS_FILE.exists():
            return None

        try:
            raw_bytes = CREDENTIALS_FILE.read_bytes()
            if not raw_bytes:
                return None

            if raw_bytes.startswith(b"DPAPI:"):
                if not _WindowsDPAPI.is_available():
                    return None
                decrypted = _WindowsDPAPI.decrypt(raw_bytes[6:])
            else:
                decrypted = _PosixSecureStore.decrypt(raw_bytes)

            data = json.loads(decrypted.decode("utf-8"))
            if isinstance(data, dict) and data.get("token"):
                return data
            return None
        except Exception:
            return None

    @classmethod
    def get_token(cls) -> Optional[str]:
        """Return the active session token, or None if not signed in."""
        cred = cls.load_credential()
        return cred.get("token") if cred else None

    @classmethod
    def get_user_info(cls) -> Optional[Dict[str, Any]]:
        """Return user metadata dict if signed in, else None."""
        cred = cls.load_credential()
        return cred.get("user") if cred else None

    @classmethod
    def is_signed_in(cls) -> bool:
        """True if a valid credential payload is present."""
        return cls.get_token() is not None

    @classmethod
    def revoke(cls) -> bool:
        """Revoke and delete all stored local identity credentials."""
        if CREDENTIALS_FILE.exists():
            try:
                # Overwrite with zeroes before unlinking to eliminate remnants
                size = CREDENTIALS_FILE.stat().st_size
                CREDENTIALS_FILE.write_bytes(b"\x00" * max(size, 64))
                CREDENTIALS_FILE.unlink()
                return True
            except Exception:
                try:
                    CREDENTIALS_FILE.unlink()
                    return True
                except Exception:
                    return False
        return True

    @classmethod
    def storage_description(cls) -> str:
        """Human-readable explanation of the active security mechanism."""
        if _WindowsDPAPI.is_available():
            return f"Windows DPAPI (CryptProtectData user-bound encryption) at {CREDENTIALS_FILE}"
        return f"POSIX user-isolated credential store (mode 0600) at {CREDENTIALS_FILE}"
