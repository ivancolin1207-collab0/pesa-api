# -*- coding: utf-8 -*-
"""
servicios_pesa/auth/session_store.py
Almacenamiento persistente y cifrado de sesión de escritorio en
`%LOCALAPPDATA%\\Servicios_PESA\\session.dat` usando Windows DPAPI
(`CryptProtectData` / `CryptUnprotectData`), con fallback seguro multiplataforma.
"""
from __future__ import annotations

import base64
import ctypes
import getpass
import hashlib
import hmac
import json
import logging
import os
import platform
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("auth.session_store")

_MAGIC_DPAPI = b"DPAPI1:"
_MAGIC_FALLBACK = b"FALLB1:"
_ENTROPY = b"ServiciosPESA::DesktopSession::v4.4.4"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def get_session_path(path: Optional[Path] = None) -> Path:
    """Retorna la ruta del archivo cifrado de sesión en `%LOCALAPPDATA%\\Servicios_PESA\\session.dat`."""
    if path is not None:
        return Path(path)
    try:
        from config import APP_DATA_DIR
        base = Path(APP_DATA_DIR)
    except Exception:
        if platform.system() == "Windows":
            root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
            base = Path(root) / "Servicios_PESA"
        else:
            base = Path.home() / ".pesaservicios"
    base.mkdir(parents=True, exist_ok=True)
    return base / "session.dat"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(raw: bytes) -> tuple[_DATA_BLOB, Any]:
    if not raw:
        buf = ctypes.create_string_buffer(1)
        return _DATA_BLOB(0, ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _dpapi_protect(plain: bytes) -> bytes:
    """Cifra bytes con Windows DPAPI (`CryptProtectData`) vinculado al usuario de Windows."""
    if platform.system() != "Windows":
        raise RuntimeError("DPAPI solo está disponible en Windows.")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL

    in_blob, _in_buf = _make_blob(plain)
    ent_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Servicios_PESA_Session",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher: bytes) -> bytes:
    """Descifra bytes protegidos con Windows DPAPI (`CryptUnprotectData`)."""
    if platform.system() != "Windows":
        raise RuntimeError("DPAPI solo está disponible en Windows.")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL

    in_blob, _in_buf = _make_blob(cipher)
    ent_blob, _ent_buf = _make_blob(_ENTROPY)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _fallback_key() -> bytes:
    identity = f"{getpass.getuser()}@{platform.node()}|{_ENTROPY.decode('ascii')}".encode("utf-8")
    return hashlib.sha256(identity).digest()


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        take = min(len(block), len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ block[i]
        pos += take
        counter += 1
    return bytes(out)


def _fallback_protect(plain: bytes) -> bytes:
    key = _fallback_key()
    nonce = os.urandom(16)
    enc = _xor_stream(plain, key, nonce)
    mac = hmac.new(key, nonce + enc, hashlib.sha256).digest()
    return nonce + mac + enc


def _fallback_unprotect(blob: bytes) -> bytes:
    if len(blob) < 48:
        raise ValueError("Payload de sesión corrupto.")
    key = _fallback_key()
    nonce = blob[:16]
    mac = blob[16:48]
    enc = blob[48:]
    expected = hmac.new(key, nonce + enc, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise ValueError("Firma HMAC de sesión inválida.")
    return _xor_stream(enc, key, nonce)


def _encrypt_bytes(plain: bytes) -> bytes:
    if platform.system() == "Windows":
        try:
            protected = _dpapi_protect(plain)
            return _MAGIC_DPAPI + base64.b64encode(protected)
        except Exception as exc:
            logger.warning("DPAPI no disponible (%s); usando cifrado fallback.", exc)
    return _MAGIC_FALLBACK + base64.b64encode(_fallback_protect(plain))


def _decrypt_bytes(raw: bytes) -> bytes:
    if raw.startswith(_MAGIC_DPAPI):
        cipher = base64.b64decode(raw[len(_MAGIC_DPAPI) :])
        return _dpapi_unprotect(cipher)
    if raw.startswith(_MAGIC_FALLBACK):
        cipher = base64.b64decode(raw[len(_MAGIC_FALLBACK) :])
        return _fallback_unprotect(cipher)
    raise ValueError("Formato de archivo de sesión no reconocido.")


def save_session(
    *,
    token: str = "",
    usuario: dict[str, Any],
    api_url: str = "",
    refresh_token: str = "",
    path: Optional[Path] = None,
) -> Path:
    """Guarda cifrada la sesión del usuario en `%LOCALAPPDATA%\\Servicios_PESA\\session.dat`."""
    target = get_session_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "v": 1,
        "token": str(token or "").strip(),
        "refresh_token": str(refresh_token or "").strip(),
        "usuario": dict(usuario or {}),
        "api_url": str(api_url or "").strip(),
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    raw_json = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    encrypted = _encrypt_bytes(raw_json)
    tmp_path = target.with_suffix(".dat.tmp")
    tmp_path.write_bytes(encrypted)
    os.replace(tmp_path, target)
    return target


def load_session(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Carga y descifra la sesión persistida; retorna None si no existe o es inválida."""
    target = get_session_path(path)
    if not target.is_file():
        return None
    try:
        raw = target.read_bytes()
        plain = _decrypt_bytes(raw)
        data = json.loads(plain.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        usr = data.get("usuario")
        if not isinstance(usr, dict) or not (usr.get("username") or usr.get("usuario")):
            return None
        return data
    except Exception as exc:
        logger.warning("No se pudo descifrar sesión persistida (%s): %s", target, exc)
        return None


def clear_session(path: Optional[Path] = None) -> bool:
    """Elimina `session.dat` al cerrar sesión o tras revocación HTTP 401."""
    target = get_session_path(path)
    try:
        if target.exists():
            target.unlink()
        tmp_path = target.with_suffix(".dat.tmp")
        if tmp_path.exists():
            tmp_path.unlink()
        return True
    except Exception as exc:
        logger.warning("Error al eliminar session.dat: %s", exc)
        return False
