# execution/auth.py — Polymarket CLOB authenticated client
#
# Wraps py-clob-client-v2 ClobClient initialisation.
# L1 private key is read once from POLYGON_PRIVATE_KEY env var.
# L2 API key is derived from the wallet on first call and cached.
# The client instance is a module-level singleton — import get_client()
# wherever an authenticated CLOB call is needed.
#
# Required env vars:
#   POLYGON_PRIVATE_KEY        — hex private key (with or without 0x prefix)
#   POLYMARKET_CHAIN_ID        — 137 for Polygon mainnet (default), 80002 for Amoy testnet
#   POLYMARKET_SIGNATURE_TYPE  — 0=EOA, 1=POLY_PROXY, 2=POLY_GNOSIS_SAFE, 3=POLY_1271
#   POLYMARKET_FUNDER          — proxy/safe/deposit-wallet address (required for types 1, 2, 3)
#
# Optional env vars:
#   POLYMARKET_BUILDER_CODE    — 64-hex bytes32 builder attribution code (with or without 0x)
#
# Signature type guide (py-clob-client-v2 supports 0, 1, 2, 3):
#   0 (EOA)              — direct EOA signing; maker = signer = EOA; no smart wallet
#   1 (POLY_PROXY)       — legacy Polymarket Proxy wallet (older accounts)
#   2 (POLY_GNOSIS_SAFE) — EOA owns a Gnosis Safe; funds in the safe
#   3 (POLY_1271)        — Deposit Wallet; used by all new polymarket.com accounts.
#                          POLYMARKET_FUNDER must be the deposit wallet address.
#
# For types 1, 2, 3 the POLYMARKET_FUNDER address is the maker on every order.
# It is the deposit wallet / proxy / safe address — not your EOA address.

import inspect
import logging
import os
import string
import threading

logger = logging.getLogger(__name__)

_client = None
_client_lock = threading.Lock()

CHAIN_ID      = int(os.environ.get("POLYMARKET_CHAIN_ID", "137"))
CLOB_HOST     = "https://clob.polymarket.com"
# POLYMARKET_SIGNATURE_TYPE has no default. Setting the wrong value is a silent
# money leak: orders sign with the wrong contract address, the CLOB rejects
# them as "signature" errors (non-retryable → signal marked executed → no
# recovery). Most new polymarket.com accounts are sig_type 3 (POLY_1271);
# legacy proxy accounts are 1; Gnosis Safe accounts are 2; EOAs are 0. Force
# the operator to declare it explicitly — see get_client() for validation.
_SIG_TYPE_RAW = os.environ.get("POLYMARKET_SIGNATURE_TYPE")
SIG_TYPE      = int(_SIG_TYPE_RAW) if _SIG_TYPE_RAW is not None else None
FUNDER        = os.environ.get("POLYMARKET_FUNDER", "")


_HEX_DIGITS = frozenset(string.hexdigits)
_BYTES32_ZERO = f"0x{'0' * 64}"


def _normalize_builder_code(raw: str) -> str | None:
    """Validate and normalize an optional 64-hex bytes32 Polymarket builder code."""
    value = raw.strip()
    if not value:
        return None
    hex_part = value[2:] if value.lower().startswith("0x") else value
    if len(hex_part) != 64 or not all(ch in _HEX_DIGITS for ch in hex_part):
        logger.warning(
            "Ignoring invalid POLYMARKET_BUILDER_CODE: expected 64 hex chars (optional 0x prefix)"
        )
        return None
    normalized = f"0x{hex_part.lower()}"
    if normalized == _BYTES32_ZERO:
        logger.warning("Ignoring all-zero POLYMARKET_BUILDER_CODE")
        return None
    return normalized


def _optional_builder_kwargs(client_cls) -> dict:
    """Build optional BuilderConfig kwargs for ClobClient when POLYMARKET_BUILDER_CODE is set."""
    normalized = _normalize_builder_code(os.environ.get("POLYMARKET_BUILDER_CODE", ""))
    if not normalized:
        return {}
    try:
        sig = inspect.signature(client_cls)
    except (TypeError, ValueError):
        sig = None
    if sig is not None:
        accepts_builder = (
            "builder_config" in sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        )
        if not accepts_builder:
            logger.warning(
                "ClobClient does not accept builder_config; ignoring POLYMARKET_BUILDER_CODE"
            )
            return {}
    try:
        from py_clob_client_v2.clob_types import BuilderConfig
    except ImportError:
        logger.warning("BuilderConfig unavailable in py-clob-client-v2; ignoring POLYMARKET_BUILDER_CODE")
        return {}
    return {"builder_config": BuilderConfig(builder_code=normalized)}


def get_client():
    """
    Return the shared authenticated ClobClient, initialising it on first call.
    Raises RuntimeError if POLYGON_PRIVATE_KEY is not set.
    Thread-safe via double-checked locking.
    """
    global _client
    if _client is not None:
        return _client

    with _client_lock:
        if _client is not None:
            return _client

        key = os.environ.get("POLYGON_PRIVATE_KEY", "")
        if not key:
            raise RuntimeError(
                "POLYGON_PRIVATE_KEY env var is not set. "
                "Set it in Railway service variables — never in code."
            )

        try:
            from py_clob_client_v2.client import ClobClient
        except ImportError as e:
            raise RuntimeError(
                "py-clob-client-v2 is not installed. "
                "Add it to requirements.txt: py-clob-client-v2>=1.0.1"
            ) from e

        if SIG_TYPE is None:
            raise RuntimeError(
                "POLYMARKET_SIGNATURE_TYPE env var is not set. "
                "Set it explicitly in Railway service variables: "
                "0=EOA, 1=POLY_PROXY, 2=POLY_GNOSIS_SAFE, 3=POLY_1271 (Deposit Wallet — "
                "default for new polymarket.com accounts)."
            )
        if SIG_TYPE not in (0, 1, 2, 3):
            raise RuntimeError(
                f"POLYMARKET_SIGNATURE_TYPE={SIG_TYPE} is not a valid value. "
                "Valid values: 0=EOA, 1=POLY_PROXY, 2=POLY_GNOSIS_SAFE, 3=POLY_1271 (Deposit Wallet)."
            )

        if SIG_TYPE in (1, 2, 3) and not FUNDER:
            raise RuntimeError(
                f"POLYMARKET_FUNDER env var is required when POLYMARKET_SIGNATURE_TYPE={SIG_TYPE}. "
                "Set it to your Polymarket deposit wallet / proxy / safe address in Railway service variables."
            )

        builder_kwargs = _optional_builder_kwargs(ClobClient)
        logger.info(
            f"Initialising ClobClient (chain_id={CHAIN_ID}, sig_type={SIG_TYPE}, "
            f"funder={FUNDER or 'EOA'}, builder={'configured' if builder_kwargs else 'off'})"
        )
        client = ClobClient(
            host=CLOB_HOST,
            chain_id=CHAIN_ID,
            key=key,
            signature_type=SIG_TYPE,
            funder=FUNDER if FUNDER else None,
            **builder_kwargs,
        )

        # Derive L2 API credentials from the wallet. This call signs a message
        # on-chain — it will fail if the key is invalid or the network is unreachable.
        try:
            client.set_api_creds(client.create_or_derive_api_key())
            logger.info("ClobClient L2 credentials derived successfully")
        except Exception as e:
            raise RuntimeError(f"Failed to derive L2 API credentials: {e}") from e

        _client = client
        return _client
