"""Keep the API token in the OS credential store (Windows Credential Manager,
macOS Keychain, Secret Service on Linux), never in a settings file."""

from __future__ import annotations

SERVICE = "confluio"


def _account(site: str, email: str) -> str:
    return f"{email}@{site}"


def load_token(site: str, email: str) -> str:
    try:
        import keyring

        return keyring.get_password(SERVICE, _account(site, email)) or ""
    except Exception:  # no usable backend (e.g. headless Linux): just don't remember
        return ""


def save_token(site: str, email: str, token: str) -> bool:
    try:
        import keyring

        keyring.set_password(SERVICE, _account(site, email), token)
        return True
    except Exception:
        return False


def forget_token(site: str, email: str) -> None:
    try:
        import keyring

        keyring.delete_password(SERVICE, _account(site, email))
    except Exception:
        pass
