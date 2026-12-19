"""One-way network restrictions installed only in the local CLI process."""

from __future__ import annotations

import ctypes as c
import errno
import os
import socket
import sys
from pathlib import Path


class OfflineError(RuntimeError):
    """The CLI cannot establish the offline boundary."""


def _seatbelt() -> str:
    library = c.CDLL("/usr/lib/libsandbox.1.dylib")
    init = library.sandbox_init
    init.argtypes = [c.c_char_p, c.c_uint64, c.POINTER(c.c_char_p)]
    init.restype = c.c_int
    free = library.sandbox_free_error
    free.argtypes = [c.c_char_p]
    free.restype = None
    message = c.c_char_p()
    profile = b"(version 1)(allow default)(deny network*)"
    try:
        if init(profile, 0, c.byref(message)) != 0:
            raise OfflineError("Network restriction unavailable.")
    finally:
        if message.value is not None:
            free(message)
    return "macOS Seatbelt"


def _linux() -> str:
    # The portable demo needs socketpair for asyncio, but never socket or connect.
    library = c.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [c.c_uint32]
    library.seccomp_init.restype = c.c_void_p
    library.seccomp_release.argtypes = [c.c_void_p]
    library.seccomp_release.restype = None
    library.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    library.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    library.seccomp_load.argtypes = [c.c_void_p]
    ctx = library.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise OfflineError("No seccomp context.")
    try:
        for name in (b"socket", b"connect"):
            number = library.seccomp_syscall_resolve_name(name)
            action = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
            if number < 0 or library.seccomp_rule_add(ctx, action, number, 0):
                raise OfflineError("Cannot create seccomp rules.")
        if library.seccomp_load(ctx):
            raise OfflineError("Cannot load seccomp rules.")
    finally:
        library.seccomp_release(ctx)
    return "Linux seccomp"


def _probe() -> None:
    # Loopback bind sends no traffic, even if the native policy failed.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as handle:
            handle.bind(("127.0.0.1", 0))
            handle.listen(1)
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return
        raise OfflineError("Cannot verify network restriction.") from None
    raise OfflineError("Network restriction was ineffective.")


def _audit(event: str, args: tuple[object, ...]) -> None:
    if event.startswith("socket.get") or event in {
        "socket.connect",
        "socket.bind",
        "socket.sendto",
        "socket.sendmsg",
        "urllib.Request",
        "http.client.connect",
    }:
        raise OfflineError("Network requests are disabled.")
    if (
        event == "open"
        and args
        and isinstance(args[0], (str, bytes))
        and Path(os.fsdecode(args[0])).name in {".env", ".netrc", "_netrc"}
    ):
        raise OfflineError("Credential files are disabled.")


def _environment() -> None:
    for key in tuple(os.environ):
        if key.upper().endswith(("_TOKEN", "_API_KEY", "_PROXY", "_SECRET")) or key in {
            "CORTEX_TSA_URL",
            "HF_ENDPOINT",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "HUGGING_FACE_HUB_TOKEN",
        }:
            os.environ.pop(key, None)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        DO_NOT_TRACK="1",
        TOKENIZERS_PARALLELISM="false",
    )


def install() -> str:
    """Fail before any recording, app inspection, model load or memory access."""
    os.umask(0o077)
    _environment()
    try:
        if sys.platform == "darwin":
            policy = _seatbelt()
        elif sys.platform == "linux":
            policy = _linux()
        else:
            raise OfflineError("Unsupported operating system.")
        _probe()
    except (OSError, AttributeError) as exc:
        raise OfflineError("Native network restrictions unavailable.") from exc
    sys.addaudithook(_audit)
    return policy
