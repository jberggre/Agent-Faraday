"""Shared URL safety checks for browser modules.

This module provides the single source of truth for URL validation used by
both browser_fallback and browser_runner.
"""
from __future__ import annotations

import urllib.parse
from ipaddress import ip_address


def is_forbidden_host(host: str) -> bool:
    """Return True when *host* resolves to a forbidden (loopback/private/etc.) address."""
    # Imported here: the workbench package imports notify, which imports this module.
    from faraday_ops.workbench.egress_rules import _is_public_ip

    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return not _is_public_ip(addr)


def is_safe_url(url: str) -> bool:
    """Validate that *url* does not target loopback, private, link-local or CGNAT."""
    if not url.startswith(("http://", "https://")):
        return False
    parsed = urllib.parse.urlparse(url)
    hostname = parsed.hostname
    if hostname is None:
        return False
    if is_forbidden_host(hostname):
        return False
    import socket

    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            resolved_ip = info[4][0]
            if is_forbidden_host(resolved_ip):
                return False
    except (socket.gaierror, OSError):
        # Fail closed on DNS errors for safety
        return False
    return True
