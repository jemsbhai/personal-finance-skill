"""Local secret storage: user-scoped DPAPI on Windows, mode 0600 on POSIX."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


WINDOWS_PREFIX = b"finances-dpapi-v1\n"


def _dpapi(data: bytes, *, decrypt: bool = False) -> bytes:
    """Use the current Windows user's protection keys, without prompts or machine scope."""
    if os.name != "nt":
        raise OSError("This connection was protected on Windows. Connect again on this computer.")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    storage = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(storage, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    # CRYPTPROTECT_UI_FORBIDDEN; deliberately never CRYPTPROTECT_LOCAL_MACHINE.
    if not operation(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(result)):
        raise OSError("Windows could not unlock this connection. Connect again using this Windows account."
                      if decrypt else "Windows could not protect the connection. Nothing was saved.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            local_free(result.data)


def save_secret(path: Path, value: str) -> None:
    """Replace atomically, so a failed write never truncates an existing connection."""
    path = Path(path)
    raw = (value.strip() + "\n").encode("utf-8")
    protected = WINDOWS_PREFIX + _dpapi(raw) if os.name == "nt" else raw
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".connection-", suffix=".tmp", dir=path.parent)
    try:
        # mkstemp creates mode 0600 on POSIX; the Windows payload is already encrypted.
        with os.fdopen(fd, "wb") as stream:
            stream.write(protected)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_secret(path: Path) -> str | None:
    path = Path(path)
    if not path.is_file():
        return None
    if os.name != "nt":
        os.chmod(path, 0o600)
    raw = path.read_bytes()
    protected = raw.startswith(WINDOWS_PREFIX)
    if protected:
        raw = _dpapi(raw[len(WINDOWS_PREFIX):], decrypt=True)
    try:
        value = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise OSError("The stored connection cannot be read. Connect again.") from None
    if os.name == "nt" and not protected:
        # Upgrade connections made by earlier versions before returning the secret.
        save_secret(path, value)
    return value
