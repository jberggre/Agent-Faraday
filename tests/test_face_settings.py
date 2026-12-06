"""Tests for faraday_ops.face_settings — ui.face configuration."""
from __future__ import annotations

import os

from faraday_ops.face_settings import (
    DEFAULT_FACE,
    get_face_setting,
    VALID_FACES,
)


class TestGetFaceSetting:
    def test_default_is_nebula(self):
        old = os.environ.pop("FARADAY_FACE", None)
        try:
            assert get_face_setting() == "nebula"
        finally:
            if old is not None:
                os.environ["FARADAY_FACE"] = old

    def test_env_var_helix(self):
        os.environ["FARADAY_FACE"] = "helix"
        try:
            assert get_face_setting() == "helix"
        finally:
            del os.environ["FARADAY_FACE"]

    def test_env_var_sparky(self):
        os.environ["FARADAY_FACE"] = "sparky"
        try:
            assert get_face_setting() == "sparky"
        finally:
            del os.environ["FARADAY_FACE"]

    def test_env_var_vesper(self):
        os.environ["FARADAY_FACE"] = "vesper"
        try:
            assert get_face_setting() == "vesper"
        finally:
            del os.environ["FARADAY_FACE"]

    def test_invalid_env_falls_back(self):
        os.environ["FARADAY_FACE"] = "invalid"
        try:
            assert get_face_setting() == DEFAULT_FACE
        finally:
            del os.environ["FARADAY_FACE"]

    def test_config_overrides_default(self):
        cfg = {"ui": {"face": "sparky"}}
        old = os.environ.pop("FARADAY_FACE", None)
        try:
            assert get_face_setting(cfg) == "sparky"
        finally:
            if old is not None:
                os.environ["FARADAY_FACE"] = old

    def test_env_takes_precedence_over_config(self):
        os.environ["FARADAY_FACE"] = "vesper"
        try:
            cfg = {"ui": {"face": "sparky"}}
            assert get_face_setting(cfg) == "vesper"
        finally:
            del os.environ["FARADAY_FACE"]

    def test_invalid_config_falls_back(self):
        cfg = {"ui": {"face": "nonexistent"}}
        old = os.environ.pop("FARADAY_FACE", None)
        try:
            assert get_face_setting(cfg) == DEFAULT_FACE
        finally:
            if old is not None:
                os.environ["FARADAY_FACE"] = old

    def test_missing_ui_key_falls_back(self):
        cfg = {}
        old = os.environ.pop("FARADAY_FACE", None)
        try:
            assert get_face_setting(cfg) == DEFAULT_FACE
        finally:
            if old is not None:
                os.environ["FARADAY_FACE"] = old

    def test_all_valid_values(self):
        for face in VALID_FACES:
            cfg = {"ui": {"face": face}}
            assert get_face_setting(cfg) == face


class TestDefaultFace:
    def test_default_is_nebula(self):
        assert DEFAULT_FACE == "nebula"
