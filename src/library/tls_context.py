# -*- coding: utf-8 -*-

# src/library/tls_context.py

"""TLS context construction for the two server listeners and the upstream client.

What it is:
    Functions that build ``ssl.SSLContext`` objects from the separate
    certificate stores ``cfg/certs/control_web`` (HTTPS), ``cfg/certs/wss``
    (WebSocket listener) and ``cfg/certs/upstream`` (trust anchor for the
    Proxy Gateway).

Why it is needed:
    The requirement demands separated CA stores for Control-Web and WSS and a
    simple place to drop a CA for the upstream WSS connection.  Keeping the
    logic in one module makes certificate rollout predictable.

How it works:
    ``build_server_context(tls_config)`` loads cert/key, optionally a client CA
    (mutual TLS) and enforces a minimum protocol version.  ``build_client_context``
    loads the upstream CA (or the system store) and can disable verification for
    lab use only.  ``describe_store`` reports which files are present so the UI
    can show certificate readiness.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import os
import ssl


# =============================================================================
# HELP FUNCTIONS
# =============================================================================

def _minimum_version(name):
    mapping = {
        "TLSv1_2": ssl.TLSVersion.TLSv1_2,
        "TLSv1_3": ssl.TLSVersion.TLSv1_3,
    }
    return mapping.get(str(name or "TLSv1_2"), ssl.TLSVersion.TLSv1_2)


def _exists(path):
    return bool(path) and os.path.isfile(str(path))


def describe_store(tls_config):
    """Return a JSON-safe description of one certificate store."""
    return {
        "enabled": bool(tls_config.get("enabled")),
        "certfile": tls_config.get("certfile"),
        "keyfile": tls_config.get("keyfile"),
        "cafile": tls_config.get("cafile"),
        "certfile_present": _exists(tls_config.get("certfile")),
        "keyfile_present": _exists(tls_config.get("keyfile")),
        "cafile_present": _exists(tls_config.get("cafile")),
        "require_client_cert": bool(tls_config.get("require_client_cert")),
        "minimum_tls_version": str(tls_config.get("minimum_tls_version") or "TLSv1_2"),
    }


# =============================================================================
# SERVER CONTEXTS
# =============================================================================

def build_server_context(tls_config):
    """Build a server-side TLS context or return ``None`` when disabled."""
    if not tls_config or not tls_config.get("enabled"):
        return None
    certfile = tls_config.get("certfile")
    keyfile = tls_config.get("keyfile")
    if not _exists(certfile) or not _exists(keyfile):
        raise FileNotFoundError(
            "TLS enabled but certificate or key is missing: {} / {}".format(
                certfile, keyfile))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = _minimum_version(tls_config.get("minimum_tls_version"))
    context.options |= ssl.OP_NO_COMPRESSION
    context.load_cert_chain(certfile=certfile, keyfile=keyfile)
    cafile = tls_config.get("cafile")
    if tls_config.get("require_client_cert"):
        if not _exists(cafile):
            raise FileNotFoundError("client certificates required but CA file is missing")
        context.load_verify_locations(cafile=cafile)
        context.verify_mode = ssl.CERT_REQUIRED
    else:
        context.verify_mode = ssl.CERT_NONE
    try:
        context.set_alpn_protocols(["http/1.1"])
    except NotImplementedError:
        pass
    return context


# =============================================================================
# CLIENT CONTEXT (UPSTREAM PROXY)
# =============================================================================

def build_client_context(tls_config):
    """Build the client context used to reach the Proxy Gateway."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    verify = tls_config is None or tls_config.get("verify", True)
    cafile = (tls_config or {}).get("cafile")
    if verify:
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        if _exists(cafile):
            context.load_verify_locations(cafile=cafile)
        else:
            context.load_default_certs()
    else:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context
