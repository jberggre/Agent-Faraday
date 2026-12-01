"""Compatibility import for the original Google read-only integration."""

import sys

from .accounts import google as _google

sys.modules[__name__] = _google
