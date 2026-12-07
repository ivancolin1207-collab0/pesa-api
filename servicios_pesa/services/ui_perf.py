# -*- coding: utf-8 -*-
"""
servicios_pesa/services/ui_perf.py
Utilidades ligeras de rendimiento para Windows PyQt6:
  - `SwrCache`: caché Stale-While-Revalidate (TTL default 20 s) por pestaña.
  - `PdfRenderLruCache`: caché LRU thread-safe de páginas renderizadas (máx. 15 PDFs).
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from typing import Any


class SwrCache:
    """Controla frescura SWR en memoria por pestaña para cambiar de módulo en 0 ms."""

    def __init__(self, ttl_seconds: float = 20.0) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self._last_loaded_ts: float = 0.0
        self._has_data: bool = False
        self._dirty: bool = True

    @property
    def has_data(self) -> bool:
        return self._has_data

    def mark_fresh(self) -> None:
        self._last_loaded_ts = time.monotonic()
        self._has_data = True
        self._dirty = False

    def invalidate(self, *, drop_data: bool = False) -> None:
        self._dirty = True
        if drop_data:
            self._has_data = False
            self._last_loaded_ts = 0.0

    def is_stale(self) -> bool:
        if not self._has_data or self._dirty:
            return True
        return (time.monotonic() - self._last_loaded_ts) > self.ttl_seconds


class PdfRenderLruCache:
    """Caché LRU thread-safe para imágenes QImage renderizadas con PyMuPDF."""

    def __init__(self, max_items: int = 15) -> None:
        self.max_items = max(1, int(max_items))
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[str, str, float], list[Any]] = OrderedDict()

    @staticmethod
    def build_key(folio: str, pdf_bytes: bytes, scale: float) -> tuple[str, str, float]:
        digest = hashlib.sha256(pdf_bytes or b"").hexdigest()
        return (str(folio or "").strip().upper(), digest, round(float(scale), 2))

    @staticmethod
    def build_key_informe(
        informe_id: Any,
        estado: str,
        updated_at: str,
        pdf_bytes: bytes,
        scale: float,
    ) -> tuple[str, str, float]:
        ns = (
            f"INF:{informe_id if informe_id is not None else 'NEW'}:"
            f"{str(estado or '').strip().upper()}:{str(updated_at or '').strip()}"
        )
        return PdfRenderLruCache.build_key(ns, pdf_bytes, scale)

    def invalidate_prefix(self, prefix: str) -> int:
        pref = str(prefix or "").strip().upper()
        if not pref:
            return 0
        with self._lock:
            keys = [k for k in self._items.keys() if str(k[0]).upper().startswith(pref)]
            for k in keys:
                self._items.pop(k, None)
            return len(keys)

    def get(self, key: tuple[str, str, float]) -> list[Any] | None:
        with self._lock:
            val = self._items.get(key)
            if val is None:
                return None
            self._items.move_to_end(key)
            return list(val)

    def put(self, key: tuple[str, str, float], images: list[Any]) -> None:
        with self._lock:
            self._items[key] = list(images)
            self._items.move_to_end(key)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


GLOBAL_PDF_RENDER_CACHE = PdfRenderLruCache(max_items=15)
