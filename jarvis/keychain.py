"""Cross-platform secret storage: macOS Keychain, Windows Credential Manager (via keyring), or env fallback."""

from __future__ import annotations

import logging
import subprocess
import sys

logger = logging.getLogger(__name__)

KEYCHAIN_SERVICE = "com.local.jarvis"


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _is_windows() -> bool:
    return sys.platform == "win32"


def get_secret(account: str, service: str = KEYCHAIN_SERVICE) -> str:
    """Read a secret from macOS Keychain or Windows Credential Manager (keyring)."""
    name = (account or "").strip()
    if not name:
        return ""

    if _is_macos():
        try:
            proc = subprocess.run(
                [
                    "/usr/bin/security",
                    "find-generic-password",
                    "-s",
                    service,
                    "-a",
                    name,
                    "-w",
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
        except Exception as exc:
            logger.debug("macOS Keychain read failed for %s: %s", name, exc)
        return ""

    if _is_windows():
        try:
            import keyring

            val = keyring.get_password(service, name)
            return val.strip() if val else ""
        except Exception as exc:
            logger.debug("Windows Credential Manager read failed for %s: %s", name, exc)
        return ""

    # Linux / other: best-effort keyring support (SecretService/KWallet).
    try:
        import keyring

        val = keyring.get_password(service, name)
        return val.strip() if val else ""
    except Exception:
        return ""


def set_secret(account: str, value: str, service: str = KEYCHAIN_SERVICE) -> bool:
    """Save or update a secret in OS credential storage; empty value deletes it."""
    name = (account or "").strip()
    if not name:
        return False
    cleaned = (value or "").strip()
    if not cleaned:
        return delete_secret(name, service=service)

    if _is_macos():
        try:
            proc = subprocess.run(
                [
                    "/usr/bin/security",
                    "add-generic-password",
                    "-U",
                    "-s",
                    service,
                    "-a",
                    name,
                    "-w",
                    cleaned,
                ],
                capture_output=True,
                text=True,
                timeout=4,
            )
            return proc.returncode == 0
        except Exception as exc:
            logger.debug("macOS Keychain write failed for %s: %s", name, exc)
            return False

    try:
        import keyring

        keyring.set_password(service, name, cleaned)
        return True
    except Exception as exc:
        logger.debug("Keyring write failed for %s: %s", name, exc)
        return False


def delete_secret(account: str, service: str = KEYCHAIN_SERVICE) -> bool:
    """Remove a secret from OS credential storage if present."""
    name = (account or "").strip()
    if not name:
        return False

    if _is_macos():
        try:
            proc = subprocess.run(
                [
                    "/usr/bin/security",
                    "delete-generic-password",
                    "-s",
                    service,
                    "-a",
                    name,
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )
            return proc.returncode == 0
        except Exception as exc:
            logger.debug("macOS Keychain delete failed for %s: %s", name, exc)
            return False

    try:
        import keyring

        keyring.delete_password(service, name)
        return True
    except Exception as exc:
        logger.debug("Keyring delete failed for %s: %s", name, exc)
        return False
