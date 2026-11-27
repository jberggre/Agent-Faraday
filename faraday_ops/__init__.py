"""Faraday operator duties: site supervision, health, alerts.

Everything here runs on the hub without a GPU and without the model layer, so the
house keeps working while inference is reloading, wedged or powered down.
"""
from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
