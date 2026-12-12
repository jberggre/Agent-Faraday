"""Best-effort reads from the operating system's credential store.

The official CLIs do not all write tokens to a JSON file. Freebuff's Linux CLI
uses the Secret Service (Bun's keychain store), and Antigravity keeps its Google
session in the same keyring. ``keyring``/``secretstorage`` are optional so
CodeMode still starts without them; the file and environment-variable paths
remain the primary sources.
"""

from __future__ import annotations

import sys


def read_keychain(
    service: str,
    username: str = "",
    *,
    attributes: dict[str, str] | None = None,
) -> str | None:
    """Return the first matching secret, or ``None`` when unavailable."""
    attrs = dict(attributes or {})

    # secretstorage accepts arbitrary attribute dictionaries. That matters for
    # Bun's store, which uses ``account`` instead of ``username``.
    if sys.platform.startswith("linux") and attrs:
        try:
            import secretstorage
        except ImportError:
            pass
        else:
            connection = None
            try:
                connection = secretstorage.dbus_init()
                collection = secretstorage.get_default_collection(connection)
                for item in collection.search_items(attrs):
                    raw = item.get_secret()
                    if raw:
                        value = raw.decode("utf-8", "replace").strip()
                        if value:
                            return value
            except Exception:  # noqa: BLE001, S110 - best effort, as in CodeMode
                pass
            finally:
                if connection is not None:
                    try:
                        connection.close()
                    except Exception:  # noqa: BLE001, S110 - best effort, as in CodeMode
                        pass

    if username:
        try:
            import keyring

            value = keyring.get_password(service, username)
        except Exception:  # noqa: BLE001 - best effort, as in CodeMode
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None
