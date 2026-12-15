"""
Unit tests for execution.auth (optional POLYMARKET_BUILDER_CODE attribution).

All CLOB network/key calls are mocked — no live credentials required.
"""
import logging
import os
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from execution import auth  # noqa: E402


_VALID_HEX = "A1b2C3d4" * 8
_VALID_LOWER = f"0x{_VALID_HEX.lower()}"
_DUMMY_KEY = "0x" + ("11" * 32)


class _FakeBuilderConfig:
    def __init__(self, builder_address: str = "", builder_code: str = ""):
        self.builder_address = builder_address
        self.builder_code = builder_code


@pytest.fixture(autouse=True)
def _reset_auth_singleton(monkeypatch):
    auth._client = None
    monkeypatch.setattr(auth, "SIG_TYPE", 0)
    monkeypatch.setattr(auth, "FUNDER", "")
    monkeypatch.setenv("POLYGON_PRIVATE_KEY", _DUMMY_KEY)
    monkeypatch.delenv("POLYMARKET_BUILDER_CODE", raising=False)
    yield
    auth._client = None


def _install_fake_clob_modules(monkeypatch, client_cls):
    pkg = types.ModuleType("py_clob_client_v2")
    client_mod = types.ModuleType("py_clob_client_v2.client")
    clob_types_mod = types.ModuleType("py_clob_client_v2.clob_types")
    client_mod.ClobClient = client_cls
    clob_types_mod.BuilderConfig = _FakeBuilderConfig
    pkg.client = client_mod
    pkg.clob_types = clob_types_mod
    monkeypatch.setitem(sys.modules, "py_clob_client_v2", pkg)
    monkeypatch.setitem(sys.modules, "py_clob_client_v2.client", client_mod)
    monkeypatch.setitem(sys.modules, "py_clob_client_v2.clob_types", clob_types_mod)


def _make_mock_client_cls():
    mock_instance = MagicMock()
    mock_instance.create_or_derive_api_key.return_value = SimpleNamespace(api_key="k")
    mock_cls = MagicMock(return_value=mock_instance)
    return mock_cls, mock_instance


class TestOptionalBuilderCode:
    @pytest.mark.parametrize("raw_val", [None, "", "   \t\n  "])
    def test_unset_or_blank_omits_builder_config(self, monkeypatch, raw_val):
        if raw_val is None:
            monkeypatch.delenv("POLYMARKET_BUILDER_CODE", raising=False)
        else:
            monkeypatch.setenv("POLYMARKET_BUILDER_CODE", raw_val)

        mock_cls, mock_instance = _make_mock_client_cls()
        _install_fake_clob_modules(monkeypatch, mock_cls)
        client = auth.get_client()

        assert client is mock_instance
        _, kwargs = mock_cls.call_args
        assert "builder_config" not in kwargs
        mock_instance.create_or_derive_api_key.assert_called_once()
        mock_instance.set_api_creds.assert_called_once()

    @pytest.mark.parametrize(
        "raw_val",
        [
            f"  0X{_VALID_HEX}  ",
            f"  {_VALID_HEX} ",
        ],
    )
    def test_valid_builder_code_is_normalized_and_passed(self, monkeypatch, raw_val):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", raw_val)
        mock_cls, mock_instance = _make_mock_client_cls()
        _install_fake_clob_modules(monkeypatch, mock_cls)

        client = auth.get_client()

        assert client is mock_instance
        _, kwargs = mock_cls.call_args
        assert "builder_config" in kwargs
        assert kwargs["builder_config"].builder_code == _VALID_LOWER
        mock_instance.create_or_derive_api_key.assert_called_once()
        mock_instance.set_api_creds.assert_called_once()

    @pytest.mark.parametrize(
        "bad_val",
        [
            "not-hex",
            "0x1234",
            "0x" + ("ab" * 33),
            "0x" + ("0" * 64),
            "0" * 64,
        ],
    )
    def test_invalid_or_zero_builder_code_warns_and_is_ignored(
        self, monkeypatch, caplog, bad_val
    ):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", bad_val)
        mock_cls, mock_instance = _make_mock_client_cls()
        _install_fake_clob_modules(monkeypatch, mock_cls)

        with caplog.at_level(logging.WARNING, logger=auth.logger.name):
            client = auth.get_client()

        assert client is mock_instance
        _, kwargs = mock_cls.call_args
        assert "builder_config" not in kwargs
        assert any("POLYMARKET_BUILDER_CODE" in rec.message for rec in caplog.records)

    def test_incompatible_client_signature_warns_and_skips_builder_config(
        self, monkeypatch, caplog
    ):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", _VALID_LOWER)
        captured = {}

        class LegacyClobClient:
            def __init__(self, host, chain_id, key=None, signature_type=None, funder=None):
                captured["init"] = (host, chain_id, key, signature_type, funder)

            def create_or_derive_api_key(self):
                return {"apiKey": "k"}

            def set_api_creds(self, creds):
                captured["creds"] = creds

        _install_fake_clob_modules(monkeypatch, LegacyClobClient)
        with caplog.at_level(logging.WARNING, logger=auth.logger.name):
            client = auth.get_client()

        assert isinstance(client, LegacyClobClient)
        assert captured["creds"] == {"apiKey": "k"}
        assert any("builder_config" in rec.message for rec in caplog.records)

    def test_l2_derivation_failure_raises_and_leaves_singleton_unset(self, monkeypatch):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", _VALID_LOWER)
        mock_cls, mock_instance = _make_mock_client_cls()
        mock_instance.create_or_derive_api_key.side_effect = ValueError("boom")
        _install_fake_clob_modules(monkeypatch, mock_cls)

        with pytest.raises(RuntimeError, match="Failed to derive L2 API credentials"):
            auth.get_client()

        assert auth._client is None
