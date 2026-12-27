"""
nibe_utils.py
=============
Small shared utilities used across multiple bridge modules.

Keeping these here avoids copy-pasting identical helpers into every module
and gives a single place to fix or extend them.

Nothing in this module holds state or imports from the rest of the bridge,
and nothing performs I/O except atomic_write_text — the one file-writing
helper, shared by every module that persists to /data — and
device_cert_name, which reads the configured nibe_ca_cert.
"""

import contextlib
import functools
import logging
import os
import ssl
import tempfile
import time
from collections.abc import Callable
from typing import Any

# Cipher-string suffix used to widen OpenSSL's TLS compatibility (below its
# default SECLEVEL=2) when talking to the Nibe controller's old embedded TLS
# stack. Shared by app/generate_nibe_mqtt.py::_build_ssl_context (the real
# polling connection) and app/nibe_connectivity_check.py::_run_curl (the
# "Test API Connection" diagnostic), so the diagnostic's TLS compatibility
# can't silently drift from what the real connection actually accepts.
TLS_COMPAT_CIPHERS = "DEFAULT@SECLEVEL=1"


def device_cert_name(ca_cert_path: str) -> str | None:
    """Common name of the certificate in *ca_cert_path* when the file holds
    exactly one certificate, that certificate is not a CA (basicConstraints
    CA:FALSE or absent) and it names no host (no subjectAltName); else None.

    The Nibe controller serves a self-signed certificate (O=NIBE,
    CN=<serial number>) with no subjectAltName, so it matches neither the
    host name nor the IP address the bridge connects to. Configured as
    nibe_ca_cert it is the only trust anchor, which pins that exact
    certificate: the TLS handshake still fails for any other certificate,
    so skipping the host name check loses nothing. A certificate that does
    carry a subjectAltName, a CA certificate and a bundle of several
    certificates all return None and keep the normal host name check.

    Returns None as well when the file can't be read or parsed — the
    verifying context then fails loudly at load or handshake time instead.
    """
    try:
        store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        store.load_verify_locations(cafile=ca_cert_path)
        stats = store.cert_store_stats()
        if stats["x509"] != 1 or stats["x509_ca"] != 0:
            return None
        # Stdlib's PEM decoder for a single certificate (private, but present
        # in every CPython 3 release and used by its own test suite); avoids a
        # dependency on the cryptography package for one field.
        info = ssl._ssl._test_decode_cert(ca_cert_path)  # type: ignore[attr-defined]
    except (OSError, ssl.SSLError, ValueError, AttributeError):
        # AttributeError: the private decoder is gone in a future Python; fall
        # back to the normal hostname check instead of failing startup.
        return None
    if info.get("subjectAltName"):
        return None
    for rdn in info.get("subject", ()):
        for key, value in rdn:
            if key == "commonName" and value:
                return str(value)
    return None


def as_object(value: Any) -> dict:
    """``value`` when it is a JSON object, else an empty one: null and any
    other wrong shape (a string, a list, a number) read alike as "not there".
    Valid JSON need not have the shape an API documents, and one odd element
    must not fail a whole poll or end a watcher."""
    return value if isinstance(value, dict) else {}


def fmt_ts(t: float | None = None) -> str:
    """Return a ``YYYY-MM-DD HH:MM:SS`` timestamp string in local time.

    Parameters
    ----------
    t:
        Unix timestamp to format.  Defaults to the current time when omitted
        or ``None``.
    """
    return time.strftime(
        "%Y-%m-%d %H:%M:%S",
        time.localtime(t) if t is not None else time.localtime(),
    )


def atomic_write_text(path: str, payload: str) -> None:
    """Write ``payload`` to ``path`` so a reader never sees a partial file.

    ``open(path, "w")`` truncates immediately, so a process killed partway
    through leaves an empty or half-written file behind. Every one of these
    fallback files is read back with a ``json.loads`` (or equivalent) whose
    failure is swallowed as "no data", so a truncated write doesn't surface
    as an error — it silently discards whatever it held. That matters here
    because being killed mid-write is a real scenario, not a theoretical
    one: the shutdown drain budget can exceed a supervisor's stop grace
    period, so SIGKILL during shutdown genuinely happens.

    Writing to a sibling temp file and renaming avoids it — ``os.replace``
    is atomic on POSIX, so the destination only ever contains the previous
    complete contents or the new complete contents.

    The temp file gets a unique name rather than a fixed ``path + ".tmp"``.
    None of the callers hold a common lock, and they are reachable from the
    MQTT command thread, the management executor, the registry watcher
    thread and the poll thread at once — two of them sharing one temp path
    would have each truncated the other's half-written file, and whichever
    renamed last would promote the resulting mixture to the destination.
    That is precisely the corruption this function exists to prevent. With
    distinct temp files each writer renames a complete payload and the last
    one wins, which is the expected outcome for concurrent writers.

    Raises ``OSError`` like a plain write would, so callers keep their own
    error handling.
    """
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        # mkstemp creates the file 0600; the plain open() this replaced left
        # it at the process umask (0644 in practice). Keep that, so nothing
        # reading these files sees a permissions change.
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        # Don't leave the temp file behind on a failed write — /data is
        # small on the embedded targets this runs on.
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# Longest snapshot name, as many characters as the card's name field takes. The
# command topic is open to any MQTT client, and a name is published in the
# retained snapshot list, logged and sent back in the result.
SNAPSHOT_NAME_MAX = 40


def clip(value: object, limit: int = 80) -> str:
    """``value`` as text for a log line, cut to ``limit`` characters.

    The command topics are open to any MQTT client, and a log line that
    echoes what was sent would otherwise be as long as the sender chose.
    """
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def never_raises(
    log: logging.Logger, what: str
) -> Callable[[Callable[..., None]], Callable[..., None]]:
    """Decorate an MQTT callback so that nothing it raises leaves it.

    paho runs every callback on its one network thread, and an exception that
    escapes ends that thread's read loop for good, which is also its reconnect
    loop: the bridge then looks alive and ignores Home Assistant until it is
    restarted. The failure is logged with its traceback instead, naming what
    the callback was doing.
    """

    def decorate(fn: Callable[..., None]) -> Callable[..., None]:
        @functools.wraps(fn)
        def guarded(*args: Any, **kwargs: Any) -> None:
            try:
                fn(*args, **kwargs)
            except Exception:
                log.exception("Unhandled exception in %s", what)  # pragma: no mutate

        return guarded

    return decorate
