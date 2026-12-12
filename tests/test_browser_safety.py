"""Tests for shared browser URL safety checks."""
from __future__ import annotations

import socket

from faraday_ops import browser_safety, browser_fallback, browser_runner


def test_both_browser_modules_use_the_one_check():
    """Both modules should use the same function objects from browser_safety."""
    assert browser_fallback._is_safe_url is browser_safety.is_safe_url
    assert browser_runner._is_safe_url is browser_safety.is_safe_url
    assert browser_fallback._is_forbidden_host is browser_safety.is_forbidden_host
    assert browser_runner._is_forbidden_host is browser_safety.is_forbidden_host


def test_loopback_private_link_local_and_cgnat_addresses_are_refused(monkeypatch):
    """is_safe_url should refuse loopback, private, link-local, and CGNAT addresses."""
    # Mock getaddrinfo to return these addresses
    def mock_getaddrinfo(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 0))]
    
    monkeypatch.setattr(socket, 'getaddrinfo', mock_getaddrinfo)
    
    assert not browser_safety.is_safe_url("http://127.0.0.1/")
    assert not browser_safety.is_safe_url("http://10.0.0.1/")
    assert not browser_safety.is_safe_url("http://192.168.1.1/")
    assert not browser_safety.is_safe_url("http://169.254.169.254/")
    assert not browser_safety.is_safe_url("http://100.64.0.1/")


def test_only_http_and_https_are_allowed():
    """is_safe_url should only allow http and https schemes."""
    assert not browser_safety.is_safe_url("ftp://example.com/")
    assert not browser_safety.is_safe_url("file:///etc/passwd")
    assert not browser_safety.is_safe_url("javascript:alert(1)")


def test_a_public_name_is_allowed(monkeypatch):
    """is_safe_url should allow public hostnames that resolve to public IPs."""
    def mock_getaddrinfo(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))]
    
    monkeypatch.setattr(socket, 'getaddrinfo', mock_getaddrinfo)
    
    assert browser_safety.is_safe_url("https://example.com/")


def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch):
    """is_safe_url should refuse hostnames that resolve to private IPs."""
    def mock_getaddrinfo(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.5', 0))]
    
    monkeypatch.setattr(socket, 'getaddrinfo', mock_getaddrinfo)
    
    assert not browser_safety.is_safe_url("https://example.com/")
