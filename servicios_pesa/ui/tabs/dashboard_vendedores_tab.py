# -*- coding: utf-8 -*-
"""
dashboard_vendedores_tab.py — Módulo Dashboard Vendedores (Windows PyQt6).

Seguimiento interno de formatos clasificado por Vendedor Solicitante
(`Todos`, `César Colín`, `Iván Colín`, `Jessica Colín`, `Dulce Arias`),
con subclasificación multinivel (`Cliente`, `Fecha`, `Tipo de Doc.`,
`Técnico`, `Sin agrupar`), filtros en cascada, exportación Excel `.xlsx`
y reasignación atómica para `ADMIN` (NEVER-WIPE).

Arquitectura no bloqueante:
  - 100% QThreadPool + HTTP Keep-Alive (`api_client`) con fallback PG directo.
  - Caché SWR en memoria para apertura instantánea.
  - Paleta dual Perla/Obsidiana (`ui.theme.PALETTE`) y Responsive (`COMPACT`/`STANDARD`/`ULTRAWIDE`).
"""
from __future__ import annotations

import logging
import os
import tempfile
import time
import weakref
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from PyQt6.QtCore import (
    QDate,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.control_recepcion_service import _norm_txt, now_mexico_naive
from services.dashboard_vendedores_service import (
    VENDEDOR_DEFAULT,
    VENDEDORES_NOMBRES,
    actualizar_factura_vendedores_pg,
    consultar_dashboard_vendedores_pg,
    generar_excel_dashboard_vendedores,
    normalizar_vendedor_solicitante,
    reasignar_vendedor_pg,
)
from services.folio_2027_service import sanitizar_folio_archivo
from services.lote_format import DOC_PREFIX_ORDER
from ui.responsive import ResponsiveProfile, fit_dialog_to_screen, responsive_manager
from ui.theme import PALETTE, theme_manager

try:
    from auth.session_context import es_admin, session as _session
except ImportError:
    _session = None

    def es_admin(_u: Any) -> bool:
        return False


logger = logging.getLogger(__name__)

_VEND_SWR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_VEND_SWR_TTL_SEC = 45.0

_COL_FOLIO = 0
_COL_DOC_SRV = 1
_COL_FECHAS = 2
_COL_CLIENTE = 3
_COL_TECNICO = 4
_COL_FACTURA = 5
_COL_ESTATUS = 6
_COL_VENDEDOR = 7
_COL_ACCIONES = 8

_HEADERS = [
    "FOLIO / LOTE",
    "TIPO DOC. / SERVICIO",
    "FECHAS (SERVICIO / CONCLUSIÓN)",
    "CLIENTE / PLANTA",
    "TÉCNICO",
    "FACTURA",
    "ESTATUS",
    "VENDEDOR",
    "ACCIONES",
]

_SUBCLASIF_MODES: tuple[tuple[str, str], ...] = (
    ("cliente", "Cliente"),
    ("fecha", "Fecha"),
    ("tipo_doc", "Tipo de Doc."),
    ("tecnico", "Técnico"),
    ("plano", "Sin agrupar"),
)


def is_dark_mode() -> bool:
    return bool(getattr(theme_manager, "is_dark", False))


def _safe_emit(sig: Any, *args: Any) -> None:
    try:
        sig.emit(*args)
    except RuntimeError:
        pass


def _is_admin_active() -> bool:
    if _session is None:
        return False
    try:
        return bool(_session.has_role("admin") or es_admin(_session))
    except Exception:
        return False


def _initials_for_vendor(name: str) -> str:
    n = _norm_txt(name)
    if not n or "todos" in n:
        return "ALL"
    if "cesar" in n:
        return "CC"
    if "ivan" in n:
        return "IC"
    if "jessica" in n:
        return "JC"
    if "dulce" in n:
        return "DA"
    parts = [p[0].upper() for p in name.split() if p]
    return "".join(parts[:2]) or "VN"


# ── Tarjeta Compacta de Vendedor (Nivel 1) ────────────────────────────────────

class _VendedorCard(QFrame):
    """Tarjeta clicable para cada vendedor solicitante o vista consolidada."""

    clicked = pyqtSignal(str)

    def __init__(
        self,
        vendor_key: str,
        display_name: str,
        *,
        accent_key: str = "slate",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._vendor_key = vendor_key
        self._display_name = display_name
        self._accent_key = accent_key
        self._active = False
        self._pct: float = 0.0

        self.setObjectName("vend_selector_card")
        self.setFixedHeight(82)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)

        self._avatar = QLabel(_initials_for_vendor(display_name))
        self._avatar.setFixedSize(24, 24)
        self._avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._lbl_name = QLabel(display_name)
        self._lbl_name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._lbl_val = QLabel("0")
        self._lbl_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._lbl_val.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        top.addWidget(self._avatar)
        top.addWidget(self._lbl_name, 1)
        top.addWidget(self._lbl_val)
        lay.addLayout(top)

        self._lbl_sub = QLabel("0 cerr. · 0 proc. · 0 cli.")
        self._lbl_sub.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_sub)

        self._bar_track = QFrame()
        self._bar_track.setFixedHeight(4)
        track_lay = QHBoxLayout(self._bar_track)
        track_lay.setContentsMargins(0, 0, 0, 0)
        track_lay.setSpacing(0)
        self._bar_fill = QFrame()
        self._bar_fill.setFixedHeight(4)
        track_lay.addWidget(self._bar_fill)
        track_lay.addStretch(1)
        lay.addWidget(self._bar_track)

        self.apply_theme(is_dark_mode())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._vendor_key)
        super().mousePressEvent(event)

    def set_metrics(
        self,
        total: int,
        cerrados: int,
        en_proceso: int,
        clientes: int,
        pct_cerrados: float,
        *,
        active: bool = False,
    ) -> None:
        self._lbl_val.setText(str(int(total)))
        self._lbl_sub.setText(f"{int(cerrados)} cerr. · {int(en_proceso)} proc. · {int(clientes)} cli.")
        self._pct = max(0.0, min(100.0, float(pct_cerrados or 0.0)))
        self._active = bool(active)
        self._update_bar_fill()
        self.apply_theme(is_dark_mode())

    def set_compact(self, compact: bool) -> None:
        self.setFixedHeight(74 if compact else 82)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_bar_fill()

    def _update_bar_fill(self) -> None:
        w_track = max(0, int(self._bar_track.width() or 0))
        if w_track > 0:
            w_fill = max(4 if self._pct > 0 else 0, int(round(w_track * (self._pct / 100.0))))
            self._bar_fill.setFixedWidth(min(w_track, w_fill))

    def apply_theme(self, _is_dark: bool = False) -> None:
        accent_map = {
            "slate": PALETTE["text_primary"],
            "blue": PALETTE["sem_blue_accent"],
            "green": PALETTE["sem_green_accent"],
            "amber": PALETTE["sem_amber_accent"],
            "crimson": PALETTE["brand_accent"],
        }
        accent = accent_map.get(self._accent_key, PALETTE["text_primary"])
        border_col = PALETTE["text_primary"] if self._active else PALETTE["border"]
        border_w = "2px" if self._active else "1px"
        bg_card = PALETTE["surface_elevated"] if self._active else PALETTE["surface"]
        self.setStyleSheet(
            f"QFrame#vend_selector_card {{"
            f" background-color: {bg_card};"
            f" border: {border_w} solid {border_col};"
            f" border-radius: 10px;"
            f"}}"
        )
        av_bg = PALETTE["text_primary"] if self._active else PALETTE["surface_muted"]
        av_fg = PALETTE["surface"] if self._active else PALETTE["text_primary"]
        if self._active and is_dark_mode():
            av_fg = "#111827"
        self._avatar.setStyleSheet(
            f"background-color: {av_bg}; color: {av_fg};"
            f" border-radius: 12px; font-size: 9.5px; font-weight: 700;"
        )
        self._lbl_name.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: {'700' if self._active else '600'}; background: transparent; border: none;"
        )
        self._lbl_val.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: 18px; font-weight: 700; background: transparent; border: none;"
        )
        self._lbl_sub.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 10.5px; font-weight: 500; background: transparent; border: none;"
        )
        self._bar_track.setStyleSheet(
            f"background-color: {PALETTE['surface_muted']}; border-radius: 2px; border: none;"
        )
        self._bar_fill.setStyleSheet(
            f"background-color: {accent}; border-radius: 2px; border: none;"
        )
        self._update_bar_fill()


# ── Header Colapsable de Subgrupo ─────────────────────────────────────────────

class _GroupBannerWidget(QFrame):
    """Encabezado limpio colapsable para agrupar por Cliente / Fecha / Tipo / Técnico."""

    clicked = pyqtSignal()

    def __init__(self, text_main: str, text_meta: str, expanded: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("vend_group_banner")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 12, 4)
        lay.setSpacing(8)

        self._lbl_arrow = QLabel("▾" if expanded else "▸")
        self._lbl_arrow.setFixedWidth(14)
        self._lbl_arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._lbl_main = QLabel(text_main)
        self._lbl_main.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._lbl_meta = QLabel(text_meta)
        self._lbl_meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._lbl_meta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        lay.addWidget(self._lbl_arrow)
        lay.addWidget(self._lbl_main, 1)
        lay.addWidget(self._lbl_meta)
        self.apply_theme()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def apply_theme(self) -> None:
        self.setStyleSheet(
            f"QFrame#vend_group_banner {{"
            f" background-color: {PALETTE['surface_muted']};"
            f" border-bottom: 1px solid {PALETTE['border']};"
            f"}}"
            f"QFrame#vend_group_banner:hover {{ background-color: {PALETTE['surface_hover']}; }}"
        )
        self._lbl_arrow.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 12px; font-weight: 700; background: transparent;"
        )
        self._lbl_main.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 700; background: transparent;"
        )
        self._lbl_meta.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; background: transparent;"
        )


# ── Workers QThreadPool ───────────────────────────────────────────────────────

class _FetchVendSignals(QObject):
    finished = pyqtSignal(int, dict)
    error = pyqtSignal(int, str)


class _FetchDashboardVendedoresWorker(QRunnable):
    def __init__(self, req_id: int, filters: dict[str, Any]) -> None:
        super().__init__()
        self.req_id = req_id
        self.filters = dict(filters)
        self.signals = _FetchVendSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.get_dashboard_vendedores(**self.filters)
                if resp.status_code == 200:
                    _safe_emit(self.signals.finished, self.req_id, resp.json())
                    return
                if resp.status_code == 403:
                    _safe_emit(
                        self.signals.error,
                        self.req_id,
                        "HTTP 403 — Acceso permitido para Administración, Ventas, Recepción y Logística.",
                    )
                    return
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = (resp.text or "")[:180]
                _safe_emit(
                    self.signals.error,
                    self.req_id,
                    f"HTTP {resp.status_code} al consultar Dashboard Vendedores: {detail}",
                )
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                data = consultar_dashboard_vendedores_pg(conn, **self.filters)
                _safe_emit(self.signals.finished, self.req_id, data)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error en _FetchDashboardVendedoresWorker")
            _safe_emit(self.signals.error, self.req_id, str(exc))


class _ReasignarSignals(QObject):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)


class _ReasignarVendedorWorker(QRunnable):
    def __init__(self, folios: list[str], vendedor_solicitante: str) -> None:
        super().__init__()
        self.folios = list(folios)
        self.vendedor_solicitante = vendedor_solicitante
        self.signals = _ReasignarSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.reasignar_vendedor_ordenes(self.folios, self.vendedor_solicitante)
                if resp.status_code == 200:
                    _safe_emit(self.signals.finished, resp.json())
                    return
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = (resp.text or "")[:180]
                _safe_emit(
                    self.signals.error,
                    f"HTTP {resp.status_code}: {detail or 'Error al reasignar vendedor.'}",
                )
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                res = reasignar_vendedor_pg(
                    conn,
                    folios=self.folios,
                    vendedor_solicitante=self.vendedor_solicitante,
                )
                _safe_emit(self.signals.finished, res)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error en _ReasignarVendedorWorker")
            _safe_emit(self.signals.error, str(exc))


class _ExcelSignals(QObject):
    finished = pyqtSignal(bytes)
    error = pyqtSignal(str)


class _ExportExcelVendedoresWorker(QRunnable):
    def __init__(self, filters: dict[str, Any]) -> None:
        super().__init__()
        self.filters = dict(filters)
        self.signals = _ExcelSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.exportar_excel_dashboard_vendedores(**self.filters)
                if resp.status_code == 200 and resp.content:
                    _safe_emit(self.signals.finished, resp.content)
                    return
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = f"HTTP {getattr(resp, 'status_code', '?')}"
                _safe_emit(self.signals.error, detail or "No se pudo exportar el Excel.")
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                payload = consultar_dashboard_vendedores_pg(conn, **self.filters)
                xlsx = generar_excel_dashboard_vendedores(payload)
                _safe_emit(self.signals.finished, xlsx)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error exportando Excel de Dashboard Vendedores")
            _safe_emit(self.signals.error, str(exc))


class _PdfVendSignals(QObject):
    finished = pyqtSignal(str, bytes)
    error = pyqtSignal(str, str)


class _FetchVendedorPdfWorker(QRunnable):
    def __init__(self, folio: str) -> None:
        super().__init__()
        self.folio = folio
        self.signals = _PdfVendSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.descargar_pdf_dashboard_vendedores(self.folio)
                if resp.status_code == 200 and resp.content and resp.content[:4] == b"%PDF":
                    _safe_emit(self.signals.finished, self.folio, resp.content)
                    return
                clean_f = quote(str(self.folio or "").strip(), safe="")
                for alt in (f"/api/v1/os/{clean_f}/pdf", f"/api/v1/ordenes/{clean_f}/pdf"):
                    r2 = api_client.get(alt, headers={"Accept": "application/pdf"}, timeout=(10.0, 30.0))
                    if getattr(r2, "status_code", 0) == 200 and r2.content and r2.content[:4] == b"%PDF":
                        _safe_emit(self.signals.finished, self.folio, r2.content)
                        return
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = f"HTTP {getattr(resp, 'status_code', '?')}"
                _safe_emit(self.signals.error, self.folio, detail or "PDF aún no disponible.")
                return

            import base64
            from database.connection import db_pool
            from psycopg2.extras import RealDictCursor

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT pdf_b64, pdf_base64, pdf_path
                        FROM ordenes_servicio
                        WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                        ORDER BY id DESC LIMIT 1
                        """,
                        (self.folio,),
                    )
                    row = cur.fetchone()
                if row:
                    rd = dict(row)
                    for k in ("pdf_b64", "pdf_base64"):
                        val = rd.get(k)
                        if val:
                            dec = base64.b64decode(str(val).strip())
                            if dec[:4] == b"%PDF":
                                _safe_emit(self.signals.finished, self.folio, dec)
                                return
                    if rd.get("pdf_path") and Path(str(rd["pdf_path"])).is_file():
                        data_p = Path(str(rd["pdf_path"])).read_bytes()
                        if data_p[:4] == b"%PDF":
                            _safe_emit(self.signals.finished, self.folio, data_p)
                            return
                _safe_emit(self.signals.error, self.folio, f"PDF de '{self.folio}' aún no disponible.")
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            _safe_emit(self.signals.error, self.folio, str(exc))


# ── Diálogo Reasignar Vendedor (ADMIN ONLY) ───────────────────────────────────

class _ReasignarVendedorDialog(QDialog):
    """Diálogo limpio para reasignar vendedor de 1 orden o lote completo."""

    def __init__(
        self,
        etiqueta: str,
        folios: list[str],
        vendedor_actual: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cambiar Vendedor Solicitante")
        self.setModal(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        lbl_h = QLabel(f"<b>{etiqueta}</b>")
        lbl_h.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 13px;")
        lbl_h.setWordWrap(True)
        lay.addWidget(lbl_h)

        lbl_sub = QLabel(
            f"Se actualizarán <b>{len(folios)}</b> formato(s) de forma interna "
            f"(sin modificar firmas, PDFs ni mediciones)."
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px;")
        lay.addWidget(lbl_sub)

        lbl_sel = QLabel("Nuevo Vendedor Solicitante *")
        lbl_sel.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600;")
        lay.addWidget(lbl_sel)

        self._cmb_vendedor = QComboBox()
        self._cmb_vendedor.setFixedHeight(34)
        for vn in VENDEDORES_NOMBRES:
            self._cmb_vendedor.addItem(vn, vn)
        norm_act = normalizar_vendedor_solicitante(vendedor_actual, default=VENDEDOR_DEFAULT) or VENDEDOR_DEFAULT
        idx = self._cmb_vendedor.findData(norm_act)
        if idx >= 0:
            self._cmb_vendedor.setCurrentIndex(idx)
        self._cmb_vendedor.setStyleSheet(
            f"QComboBox {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 12.5px; }}"
        )
        lay.addWidget(self._cmb_vendedor)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(32)
        btn_cancel.clicked.connect(self.reject)
        btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 14px; font-weight: 600; }}"
        )
        btn_ok = QPushButton("Guardar Cambio")
        btn_ok.setFixedHeight(32)
        btn_ok.clicked.connect(self.accept)
        btn_ok.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 8px; padding: 0 14px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['brand_hover']}; }}"
        )
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)
        self.setStyleSheet(f"QDialog {{ background-color: {PALETTE['surface']}; }}")
        fit_dialog_to_screen(self, 440, 230)

    def selected_vendedor(self) -> str:
        return str(self._cmb_vendedor.currentData() or self._cmb_vendedor.currentText() or VENDEDOR_DEFAULT).strip()


# ── Captura / Edición de Factura (ADMIN ONLY) ─────────────────────────────────

class _GuardarFacturaVendedoresWorker(QRunnable):
    def __init__(
        self,
        folios: list[str],
        factura: Optional[str],
        *,
        grupo_key: Optional[str] = None,
        updated_by: str = "ADMIN",
    ) -> None:
        super().__init__()
        self.folios = list(folios)
        self.factura = factura
        self.grupo_key = grupo_key
        self.updated_by = updated_by
        self.signals = _ReasignarSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.actualizar_factura_vendedores(
                    self.folios,
                    self.factura,
                    grupo_key=self.grupo_key,
                )
                if resp.status_code == 200:
                    _safe_emit(self.signals.finished, resp.json())
                    return
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = (resp.text or "")[:180]
                _safe_emit(
                    self.signals.error,
                    f"HTTP {resp.status_code}: {detail or 'No se pudo actualizar la factura.'}",
                )
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                res = actualizar_factura_vendedores_pg(
                    conn,
                    folios=self.folios,
                    factura=self.factura,
                    updated_by=self.updated_by,
                    grupo_key=self.grupo_key,
                )
                _safe_emit(self.signals.finished, res)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error en _GuardarFacturaVendedoresWorker")
            _safe_emit(self.signals.error, str(exc))


class _EditarFacturaVendedoresDialog(QDialog):
    """Modal limpio para capturar/editar Factura desde Dashboard Vendedores (ADMIN)."""

    def __init__(
        self,
        etiqueta: str,
        folios: list[str],
        factura_actual: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Capturar / Editar Factura")
        self.setModal(True)
        self._result_factura: str = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        lbl_h = QLabel(f"<b>{etiqueta}</b>")
        lbl_h.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 13px;")
        lbl_h.setWordWrap(True)
        lay.addWidget(lbl_h)

        lbl_sub = QLabel(
            f"Aplica a <b>{len(folios) or 1}</b> formato(s) y se sincroniza en tiempo real con "
            f"<b>Control de Recepción</b> y <b>Buscador de Facturas</b> (sin alterar firmas ni PDFs)."
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px;")
        lay.addWidget(lbl_sub)

        lbl_in = QLabel("Número de Factura *")
        lbl_in.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600;")
        lay.addWidget(lbl_in)

        self._inp_factura = QLineEdit()
        self._inp_factura.setFixedHeight(34)
        self._inp_factura.setPlaceholderText("Ej: F-12485")
        val_act = str(factura_actual or "").strip()
        if val_act and val_act.upper() != "PENDIENTE":
            self._inp_factura.setText(val_act)
            self._inp_factura.selectAll()
        self._inp_factura.setStyleSheet(
            f"QLineEdit {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 12.5px; }}"
        )
        lay.addWidget(self._inp_factura)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btn_quitar = QPushButton("Quitar factura (volver a Pendiente)")
        btn_quitar.setFixedHeight(32)
        btn_quitar.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_quitar.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['sem_amber_fg']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 11px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
        )
        btn_quitar.clicked.connect(self._on_quitar)
        btns.addWidget(btn_quitar)
        btns.addStretch(1)

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(32)
        btn_cancel.clicked.connect(self.reject)
        btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 14px; font-weight: 600; }}"
        )
        btn_ok = QPushButton("Guardar Factura")
        btn_ok.setFixedHeight(32)
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.clicked.connect(self._on_guardar)
        btn_ok.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 8px; padding: 0 14px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['brand_hover']}; }}"
        )
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)
        self.setStyleSheet(f"QDialog {{ background-color: {PALETTE['surface']}; }}")
        self._inp_factura.returnPressed.connect(self._on_guardar)
        fit_dialog_to_screen(self, 490, 245)

    def _on_guardar(self) -> None:
        txt = self._inp_factura.text().strip()
        if not txt:
            QMessageBox.information(
                self,
                "Número de Factura",
                "Ingresa el número de factura o usa 'Quitar factura (volver a Pendiente)'.",
            )
            self._inp_factura.setFocus()
            return
        self._result_factura = txt
        self.accept()

    def _on_quitar(self) -> None:
        self._result_factura = ""
        self.accept()

    def factura_value(self) -> str:
        return self._result_factura


# ── Widget Principal Dashboard Vendedores ─────────────────────────────────────

class DashboardVendedoresTab(QWidget):
    """Módulo Dashboard Vendedores con selector de 5 tarjetas y subclasificación multinivel."""

    factura_actualizada = pyqtSignal(dict)

    def __init__(self, parent: Optional[QWidget] = None, auto_load: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("dashboard_vendedores_tab")

        self._vendedor_activo: str = ""  # "" == Todos los Vendedores
        self._subclasif_mode: str = "cliente"  # cliente | fecha | tipo_doc | tecnico | plano
        self._periodo: str = "mes"
        self._es_entrenamiento: bool = False
        self._is_compact: bool = (responsive_manager.current_profile == ResponsiveProfile.COMPACT)
        self._req_counter: int = 0
        self._payload: dict[str, Any] = {}
        self._items_raw: list[dict[str, Any]] = []
        self._clientes_cascade: list[dict[str, Any]] = []
        self._populating_combos: bool = False
        self._collapsed_subgroups: set[str] = set()
        self._expanded_lotes: set[str] = set()
        self._active_workers: set[Any] = set()

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(280)
        self._search_timer.timeout.connect(self.refresh)

        self._build_ui()

        _self_ref = weakref.ref(self)

        def _tm_cb(is_dark: bool) -> None:
            obj = _self_ref()
            if obj is None:
                theme_manager.unsubscribe(_tm_cb)
                return
            try:
                obj.apply_theme(is_dark)
            except RuntimeError:
                theme_manager.unsubscribe(_tm_cb)

        self._tm_cb = _tm_cb
        theme_manager.subscribe(_tm_cb)
        self.apply_theme(is_dark_mode())
        self.apply_responsive_profile(responsive_manager.current_profile)

        if auto_load:
            QTimer.singleShot(20, self.refresh)

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._root_lay = root
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)

        # 1) Cabecera limpia
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self._lbl_title = QLabel("Dashboard Vendedores")
        self._lbl_sub = QLabel(
            "Seguimiento interno de formatos por vendedor solicitante, cliente y fecha"
        )
        title_box.addWidget(self._lbl_title)
        title_box.addWidget(self._lbl_sub)
        hdr.addLayout(title_box, 1)

        # Switch Operación | Entrenamiento
        self._mode_switch_frame = QFrame()
        self._mode_switch_frame.setObjectName("vend_mode_switch")
        ms_lay = QHBoxLayout(self._mode_switch_frame)
        ms_lay.setContentsMargins(3, 3, 3, 3)
        ms_lay.setSpacing(2)

        self._btn_mode_op = QPushButton("Operación")
        self._btn_mode_op.setFixedHeight(28)
        self._btn_mode_op.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_op.clicked.connect(lambda: self._set_entrenamiento(False))

        self._btn_mode_ent = QPushButton("Entrenamiento (0)")
        self._btn_mode_ent.setFixedHeight(28)
        self._btn_mode_ent.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_ent.clicked.connect(lambda: self._set_entrenamiento(True))

        ms_lay.addWidget(self._btn_mode_op)
        ms_lay.addWidget(self._btn_mode_ent)
        hdr.addWidget(self._mode_switch_frame)

        self._btn_export = QPushButton("Exportar Excel (.xlsx)")
        self._btn_export.setObjectName("vend_btn_export")
        self._btn_export.setFixedHeight(34)
        self._btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_export.clicked.connect(self._exportar_excel)
        hdr.addWidget(self._btn_export)

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setObjectName("vend_btn_refresh")
        self._btn_refresh.setFixedHeight(34)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(lambda: self.refresh(force=True))
        hdr.addWidget(self._btn_refresh)
        root.addLayout(hdr)

        # 2) Banner de error oculto
        self._err_banner = QFrame()
        self._err_banner.setObjectName("vend_err_banner")
        eb_lay = QHBoxLayout(self._err_banner)
        eb_lay.setContentsMargins(12, 8, 12, 8)
        eb_lay.setSpacing(10)
        self._err_dot = QFrame()
        self._err_dot.setFixedSize(6, 6)
        self._lbl_err = QLabel("")
        self._lbl_err.setWordWrap(True)
        self._btn_retry = QPushButton("Reintentar")
        self._btn_retry.setFixedHeight(26)
        self._btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_retry.clicked.connect(lambda: self.refresh(force=True))
        eb_lay.addWidget(self._err_dot)
        eb_lay.addWidget(self._lbl_err, 1)
        eb_lay.addWidget(self._btn_retry)
        self._err_banner.setVisible(False)
        root.addWidget(self._err_banner)

        # 3) Nivel 1: 5 Tarjetas Visuales de Vendedores
        self._cards_grid = QGridLayout()
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setHorizontalSpacing(10)
        self._cards_grid.setVerticalSpacing(8)

        self._vendor_cards: dict[str, _VendedorCard] = {}
        card_specs = [
            ("", "Todos los Vendedores", "slate"),
            ("César Colín", "César Colín", "blue"),
            ("Iván Colín", "Iván Colín", "green"),
            ("Jessica Colín", "Jessica Colín", "amber"),
            ("Dulce Arias", "Dulce Arias", "crimson"),
        ]
        for idx_c, (vkey, vlbl, vacc) in enumerate(card_specs):
            card = _VendedorCard(vkey, vlbl, accent_key=vacc)
            card.clicked.connect(self._select_vendedor)
            self._vendor_cards[vkey] = card
            self._cards_grid.addWidget(card, 0, idx_c)
            self._cards_grid.setColumnStretch(idx_c, 1)
        root.addLayout(self._cards_grid)

        # 4) Nivel 2: Barra de Subclasificación y Filtros Combinables (plana, sin doble encajonado)
        self._filter_bar = QFrame()
        self._filter_bar.setObjectName("vend_filter_bar")
        fb_lay = QVBoxLayout(self._filter_bar)
        fb_lay.setContentsMargins(12, 9, 12, 9)
        fb_lay.setSpacing(8)

        # Fila A: Subclasificación + Rango fechas opcional + Contador derecho
        row_a = QHBoxLayout()
        row_a.setSpacing(8)

        self._lbl_sub_grp = QLabel("Subclasificar por:")
        row_a.addWidget(self._lbl_sub_grp)

        self._sub_switch_frame = QFrame()
        self._sub_switch_frame.setObjectName("vend_sub_switch")
        ss_lay = QHBoxLayout(self._sub_switch_frame)
        ss_lay.setContentsMargins(2, 2, 2, 2)
        ss_lay.setSpacing(2)
        self._sub_btns: dict[str, QPushButton] = {}
        for skey, slbl in _SUBCLASIF_MODES:
            b = QPushButton(slbl)
            b.setFixedHeight(26)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=skey: self._set_subclasif(k))
            self._sub_btns[skey] = b
            ss_lay.addWidget(b)
        row_a.addWidget(self._sub_switch_frame)

        row_a.addSpacing(6)
        self._chk_rango = QCheckBox("Rango de fechas")
        self._chk_rango.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chk_rango.toggled.connect(self._on_rango_toggled)
        row_a.addWidget(self._chk_rango)

        hoy_qd = QDate.currentDate()
        self._dte_desde = QDateEdit()
        self._dte_desde.setCalendarPopup(True)
        self._dte_desde.setDisplayFormat("yyyy-MM-dd")
        self._dte_desde.setDate(QDate(hoy_qd.year(), hoy_qd.month(), 1))
        self._dte_desde.setFixedHeight(28)
        self._dte_desde.setVisible(False)
        self._dte_desde.dateChanged.connect(lambda _d: self.refresh())

        self._dte_hasta = QDateEdit()
        self._dte_hasta.setCalendarPopup(True)
        self._dte_hasta.setDisplayFormat("yyyy-MM-dd")
        self._dte_hasta.setDate(hoy_qd)
        self._dte_hasta.setFixedHeight(28)
        self._dte_hasta.setVisible(False)
        self._dte_hasta.dateChanged.connect(lambda _d: self.refresh())

        row_a.addWidget(self._dte_desde)
        row_a.addWidget(self._dte_hasta)
        row_a.addStretch(1)

        self._lbl_counter = QLabel("0 grupos · 0 formatos")
        self._lbl_counter.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_a.addWidget(self._lbl_counter, 0)
        fb_lay.addLayout(row_a)

        # Fila B: Periodo rápido + Buscador amplio
        row_b = QHBoxLayout()
        row_b.setSpacing(8)
        self._period_btns: dict[str, QPushButton] = {}
        for p_key, p_lbl in (("hoy", "Hoy"), ("semana", "Esta Semana"), ("mes", "Este Mes"), ("todo", "Todo")):
            btn = QPushButton(p_lbl)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=p_key: self._set_periodo(k))
            self._period_btns[p_key] = btn
            row_b.addWidget(btn)

        self._cmb_fecha_crit = QComboBox()
        self._cmb_fecha_crit.setFixedHeight(28)
        self._cmb_fecha_crit.addItem("Fecha: Creación", "creacion")
        self._cmb_fecha_crit.addItem("Fecha: Servicio", "servicio")
        self._cmb_fecha_crit.addItem("Fecha: Conclusión", "firmado")
        self._cmb_fecha_crit.currentIndexChanged.connect(self._on_combo_changed)
        row_b.addWidget(self._cmb_fecha_crit)

        self._inp_search = QLineEdit()
        self._inp_search.setFixedHeight(28)
        self._inp_search.setClearButtonEnabled(True)
        self._inp_search.setPlaceholderText("Buscar folio, cliente, planta, factura, serie, CCA...")
        self._inp_search.textChanged.connect(lambda _t: self._search_timer.start())
        row_b.addWidget(self._inp_search, 1)
        fb_lay.addLayout(row_b)

        # Fila C: Combos en cascada + Facturación
        row_combos = QHBoxLayout()
        row_combos.setSpacing(8)

        self._cmb_cliente = QComboBox()
        self._cmb_cliente.setFixedHeight(28)
        self._cmb_cliente.addItem("Todos los Clientes", "")
        self._cmb_cliente.currentIndexChanged.connect(self._on_cliente_combo_changed)

        self._cmb_planta = QComboBox()
        self._cmb_planta.setFixedHeight(28)
        self._cmb_planta.addItem("Todas las Plantas", "")
        self._cmb_planta.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_tipo_doc = QComboBox()
        self._cmb_tipo_doc.setFixedHeight(28)
        self._cmb_tipo_doc.addItem("Todos los Documentos", "")
        for p_doc in DOC_PREFIX_ORDER:
            self._cmb_tipo_doc.addItem(p_doc, p_doc)
        self._cmb_tipo_doc.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_tecnico = QComboBox()
        self._cmb_tecnico.setFixedHeight(28)
        self._cmb_tecnico.addItem("Todos los Técnicos", "")
        self._cmb_tecnico.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_estatus = QComboBox()
        self._cmb_estatus.setFixedHeight(28)
        for lbl, val in (
            ("Todos los Estados", ""),
            ("Cerrado", "cerrado"),
            ("En Proceso", "proceso"),
            ("Pendiente Firma", "pendiente_firma"),
            ("Cancelada", "cancelada"),
        ):
            self._cmb_estatus.addItem(lbl, val)
        self._cmb_estatus.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_facturacion = QComboBox()
        self._cmb_facturacion.setFixedHeight(28)
        self._cmb_facturacion.addItem("Facturación: Todas", "todas")
        self._cmb_facturacion.addItem("Facturadas", "facturadas")
        self._cmb_facturacion.addItem("Pendientes Factura", "pendientes")
        self._cmb_facturacion.currentIndexChanged.connect(self._on_combo_changed)

        for cmb in (
            self._cmb_cliente,
            self._cmb_planta,
            self._cmb_tipo_doc,
            self._cmb_tecnico,
            self._cmb_estatus,
            self._cmb_facturacion,
        ):
            cmb.setMinimumWidth(0)
            cmb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_combos.addWidget(cmb, 1)
        fb_lay.addLayout(row_combos)
        root.addWidget(self._filter_bar)

        # 5) Tabla Agrupada / Árbol
        self._table_frame = QFrame()
        self._table_frame.setObjectName("vend_table_frame")
        tf_lay = QVBoxLayout(self._table_frame)
        tf_lay.setContentsMargins(0, 0, 0, 0)
        tf_lay.setSpacing(0)

        self._tree = QTreeWidget()
        self._tree.setObjectName("vend_tree")
        self._tree.setHeaderLabels(_HEADERS)
        self._tree.setColumnCount(len(_HEADERS))
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(False)
        self._tree.setUniformRowHeights(False)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tree.setIndentation(16)
        self._tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._tree.itemExpanded.connect(self._on_item_expanded)
        self._tree.itemCollapsed.connect(self._on_item_collapsed)

        hdr_view = self._tree.header()
        hdr_view.setStretchLastSection(False)
        hdr_view.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr_view.setFixedHeight(34)
        tf_lay.addWidget(self._tree, 1)

        self._lbl_empty = QLabel("No se encontraron formatos con los filtros actuales.")
        self._lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty.setVisible(False)
        tf_lay.addWidget(self._lbl_empty)
        root.addWidget(self._table_frame, 1)

        # Pie de estado
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self._lbl_status = QLabel("Listo")
        footer.addWidget(self._lbl_status, 1)
        root.addLayout(footer)

    # ── Filters & Actions ─────────────────────────────────────────────────────

    def _current_filters(self) -> dict[str, Any]:
        desde_s = self._dte_desde.date().toString("yyyy-MM-dd") if self._chk_rango.isChecked() else ""
        hasta_s = self._dte_hasta.date().toString("yyyy-MM-dd") if self._chk_rango.isChecked() else ""
        return {
            "vendedor": self._vendedor_activo,
            "periodo": self._periodo,
            "desde": desde_s,
            "hasta": hasta_s,
            "campo_fecha": str(self._cmb_fecha_crit.currentData() or "creacion"),
            "cliente": str(self._cmb_cliente.currentData() or ""),
            "planta": str(self._cmb_planta.currentData() or ""),
            "tipo_documento": str(self._cmb_tipo_doc.currentData() or ""),
            "tecnico": str(self._cmb_tecnico.currentData() or ""),
            "estatus": str(self._cmb_estatus.currentData() or ""),
            "facturacion": str(self._cmb_facturacion.currentData() or "todas"),
            "es_entrenamiento": self._es_entrenamiento,
            "q": self._inp_search.text().strip(),
        }

    def _cache_key(self, f: dict[str, Any]) -> str:
        return "|".join(f"{k}={v}" for k, v in sorted(f.items()))

    def _select_vendedor(self, vendor_key: str) -> None:
        self._vendedor_activo = str(vendor_key or "")
        # Al cambiar de vendedor, limpiar cliente/planta para respetar cascada
        self._populating_combos = True
        self._cmb_cliente.setCurrentIndex(0)
        self._cmb_planta.clear()
        self._cmb_planta.addItem("Todas las Plantas", "")
        self._populating_combos = False
        self.refresh()

    def _set_subclasif(self, mode: str) -> None:
        if mode not in {k for k, _ in _SUBCLASIF_MODES}:
            return
        self._subclasif_mode = mode
        self._style_subclasif_pills()
        self._render_tree()

    def _set_periodo(self, periodo: str) -> None:
        self._periodo = periodo
        if self._chk_rango.isChecked():
            self._chk_rango.blockSignals(True)
            self._chk_rango.setChecked(False)
            self._chk_rango.blockSignals(False)
            self._dte_desde.setVisible(False)
            self._dte_hasta.setVisible(False)
        self._style_filter_pills()
        self.refresh()

    def _on_rango_toggled(self, checked: bool) -> None:
        self._dte_desde.setVisible(bool(checked))
        self._dte_hasta.setVisible(bool(checked))
        self.refresh()

    def _set_entrenamiento(self, ent: bool) -> None:
        self._es_entrenamiento = bool(ent)
        self._style_mode_switch()
        self.refresh()

    def _on_cliente_combo_changed(self, _idx: int) -> None:
        if self._populating_combos:
            return
        self._repopulate_plantas_for_selected_cliente()
        self.refresh()

    def _on_combo_changed(self, _idx: int) -> None:
        if self._populating_combos:
            return
        self.refresh()

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        key = item.data(0, Qt.ItemDataRole.UserRole + 1)
        role = item.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        if role == "__GROUP__":
            self._collapsed_subgroups.discard(str(key))
            self._sync_group_banner_arrow(item, True)
        elif role == "__LOTE__":
            self._expanded_lotes.add(str(key))

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        key = item.data(0, Qt.ItemDataRole.UserRole + 1)
        role = item.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        if role == "__GROUP__":
            self._collapsed_subgroups.add(str(key))
            self._sync_group_banner_arrow(item, False)
        elif role == "__LOTE__":
            self._expanded_lotes.discard(str(key))

    def _sync_group_banner_arrow(self, item: QTreeWidgetItem, expanded: bool) -> None:
        w = self._tree.itemWidget(item, 0)
        if isinstance(w, _GroupBannerWidget):
            w._lbl_arrow.setText("▾" if expanded else "▸")

    # ── Data Fetching (SWR + QThreadPool) ─────────────────────────────────────

    def refresh(self, force: bool = False) -> None:
        filters = self._current_filters()
        ckey = self._cache_key(filters)
        if not force:
            cached = _VEND_SWR_CACHE.get(ckey)
            if cached and (time.monotonic() - cached[0]) < _VEND_SWR_TTL_SEC:
                self._apply_payload(cached[1], status_prefix="Caché instantánea")

        self._req_counter += 1
        req_id = self._req_counter
        self._lbl_status.setText("Actualizando formatos de vendedores...")
        self._err_banner.setVisible(False)

        worker = _FetchDashboardVendedoresWorker(req_id, filters)
        self._active_workers.add(worker)

        def _done(rid: int, data: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            if rid != self._req_counter:
                return
            _VEND_SWR_CACHE[ckey] = (time.monotonic(), data)
            self._apply_payload(data)

        def _err(rid: int, msg: str) -> None:
            self._active_workers.discard(worker)
            if rid != self._req_counter:
                return
            self._lbl_err.setText(msg)
            self._err_banner.setVisible(True)
            self._lbl_status.setText("Error al cargar Dashboard Vendedores")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        QThreadPool.globalInstance().start(worker)

    def set_payload_for_test(self, payload: dict[str, Any]) -> None:
        """Inyecta payload en memoria para pruebas Offscreen sin I/O de red."""
        self._apply_payload(payload)

    def _apply_payload(self, data: dict[str, Any], *, status_prefix: Optional[str] = None) -> None:
        self._payload = dict(data or {})
        self._items_raw = list(self._payload.get("items") or [])

        res_todos = dict(self._payload.get("resumen_todos") or {})
        res_act = dict(self._payload.get("resumen_activo") or {})
        res_list = list(self._payload.get("resumen_por_vendedor") or [])
        by_vend = {str(r.get("vendedor") or ""): r for r in res_list}

        ent_tot = int(res_act.get("total_entrenamiento") or 0)
        self._btn_mode_ent.setText(f"Entrenamiento ({ent_tot})")

        # Actualizar las 5 tarjetas de vendedores
        if "" in self._vendor_cards:
            self._vendor_cards[""].set_metrics(
                int(res_todos.get("total_formatos") or 0),
                int(res_todos.get("cerrados") or 0),
                int(res_todos.get("en_proceso") or 0),
                int(res_todos.get("clientes_distintos") or 0),
                float(res_todos.get("pct_cerrados") or 0.0),
                active=(self._vendedor_activo == ""),
            )
        for vnom in VENDEDORES_NOMBRES:
            card = self._vendor_cards.get(vnom)
            if card is None:
                continue
            rv = by_vend.get(vnom, {})
            card.set_metrics(
                int(rv.get("total_formatos") or 0),
                int(rv.get("cerrados") or 0),
                int(rv.get("en_proceso") or 0),
                int(rv.get("clientes_distintos") or 0),
                float(rv.get("pct_cerrados") or 0.0),
                active=(self._vendedor_activo == vnom),
            )

        self._populate_cascade_combos(dict(self._payload.get("filtros") or {}))

        n_grps = len(self._items_raw)
        n_fmts = int(res_act.get("total_formatos") or sum(int(g.get("cantidad_formatos") or 1) for g in self._items_raw))
        self._lbl_counter.setText(f"{n_grps} grupo(s) · {n_fmts} formato(s)")

        self._render_tree()

        stamp = now_mexico_naive().strftime("%H:%M:%S")
        v_lbl = self._vendedor_activo or "Todos los Vendedores"
        if status_prefix:
            self._lbl_status.setText(f"{status_prefix} · {v_lbl} ({n_fmts} formatos)")
        else:
            self._lbl_status.setText(f"Sincronizado {stamp} · {v_lbl} ({n_fmts} formatos)")

    def _populate_cascade_combos(self, filtros: dict[str, Any]) -> None:
        self._populating_combos = True
        try:
            self._clientes_cascade = list(filtros.get("clientes") or [])
            cur_cli = str(self._cmb_cliente.currentData() or "")
            self._cmb_cliente.clear()
            self._cmb_cliente.addItem("Todos los Clientes", "")
            for c_obj in self._clientes_cascade:
                cn = str(c_obj.get("nombre") or "").strip()
                if cn:
                    self._cmb_cliente.addItem(cn, cn)
            if cur_cli and self._cmb_cliente.findData(cur_cli) >= 0:
                self._cmb_cliente.setCurrentIndex(self._cmb_cliente.findData(cur_cli))

            self._repopulate_plantas_for_selected_cliente()

            cur_td = str(self._cmb_tipo_doc.currentData() or "")
            self._cmb_tipo_doc.clear()
            self._cmb_tipo_doc.addItem("Todos los Documentos", "")
            td_list = list(filtros.get("tipos_documento") or DOC_PREFIX_ORDER)
            for td in td_list:
                if td:
                    self._cmb_tipo_doc.addItem(str(td), str(td))
            if cur_td and self._cmb_tipo_doc.findData(cur_td) >= 0:
                self._cmb_tipo_doc.setCurrentIndex(self._cmb_tipo_doc.findData(cur_td))

            cur_tec = str(self._cmb_tecnico.currentData() or "")
            self._cmb_tecnico.clear()
            self._cmb_tecnico.addItem("Todos los Técnicos", "")
            for tc in (filtros.get("tecnicos") or []):
                if tc:
                    self._cmb_tecnico.addItem(str(tc), str(tc))
            if cur_tec and self._cmb_tecnico.findData(cur_tec) >= 0:
                self._cmb_tecnico.setCurrentIndex(self._cmb_tecnico.findData(cur_tec))
        finally:
            self._populating_combos = False

    def _repopulate_plantas_for_selected_cliente(self) -> None:
        was_pop = self._populating_combos
        self._populating_combos = True
        try:
            cur_pla = str(self._cmb_planta.currentData() or "")
            sel_cli = _norm_txt(self._cmb_cliente.currentData() or "")
            self._cmb_planta.clear()
            self._cmb_planta.addItem("Todas las Plantas", "")
            plantas_set: list[str] = []
            for c_obj in self._clientes_cascade:
                cn = str(c_obj.get("nombre") or "").strip()
                if sel_cli and _norm_txt(cn) != sel_cli:
                    continue
                for pl in (c_obj.get("plantas") or []):
                    if pl and pl not in plantas_set:
                        plantas_set.append(pl)
            for pl in sorted(plantas_set, key=str.lower):
                self._cmb_planta.addItem(pl, pl)
            if cur_pla and self._cmb_planta.findData(cur_pla) >= 0:
                self._cmb_planta.setCurrentIndex(self._cmb_planta.findData(cur_pla))
        finally:
            self._populating_combos = was_pop

    # ── Rendering Tree & Subclassifications ───────────────────────────────────

    @staticmethod
    def _make_pill(text: str, bg: str, fg: str, border: Optional[str] = None) -> QLabel:
        lbl = QLabel(text)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b_css = f"border: 1px solid {border};" if border else "border: none;"
        lbl.setStyleSheet(
            f"background-color: {bg}; color: {fg}; {b_css}"
            f" border-radius: 6px; padding: 2px 7px; font-size: 10.5px; font-weight: 600;"
        )
        return lbl

    def _make_estatus_pill(self, st_key: str, st_lbl: str) -> QLabel:
        if st_key == "cerrado":
            return self._make_pill(f"● {st_lbl}", PALETTE["sem_green_bg"], PALETTE["sem_green_fg"])
        if st_key == "pendiente_firma":
            return self._make_pill(f"● {st_lbl}", PALETTE["sem_blue_bg"], PALETTE["sem_blue_fg"])
        if st_key == "cancelada":
            return self._make_pill(f"● {st_lbl}", PALETTE["surface_muted"], PALETTE["sem_neutral_fg"])
        return self._make_pill(f"● {st_lbl}", PALETTE["sem_amber_bg"], PALETTE["sem_amber_fg"])

    def _populate_group_or_order_row(self, item: QTreeWidgetItem, grp: dict[str, Any]) -> None:
        es_lote = bool(grp.get("es_lote"))
        gkey = str(grp.get("grupo_key") or "")
        folios = list(grp.get("folios") or [])
        detalles = list(grp.get("ordenes_detalle") or [])
        vendedor_nom = str(grp.get("vendedor_solicitante") or VENDEDOR_DEFAULT)

        # Col 0: Folio / Lote + badges
        c0 = QWidget()
        c0.setMinimumHeight(48)
        c0.setStyleSheet("background: transparent;")
        l0 = QVBoxLayout(c0)
        l0.setContentsMargins(6, 5, 6, 5)
        l0.setSpacing(2)

        top0 = QHBoxLayout()
        top0.setContentsMargins(0, 0, 0, 0)
        top0.setSpacing(6)
        lbl_fol = QLabel(str(grp.get("etiqueta_lote") or gkey))
        lbl_fol.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 700; background: transparent;")
        top0.addWidget(lbl_fol)
        if es_lote:
            badge_txt = f"{len(folios)} OS · Mixto" if grp.get("es_lote_mixto") else f"{len(folios)} OS"
            top0.addWidget(self._make_pill(badge_txt, PALETTE["sem_blue_bg"], PALETTE["sem_blue_fg"]))
        top0.addStretch(1)
        l0.addLayout(top0)

        cca_vals = [d.get("numero_cca") for d in detalles if d.get("numero_cca")]
        sub0 = f"CCA: {', '.join(cca_vals[:2])}" if cca_vals else str(grp.get("modalidad") or "Digital")
        if es_lote and cca_vals and len(cca_vals) > 2:
            sub0 += f" (+{len(cca_vals) - 2})"
        l_sub0 = QLabel(sub0)
        l_sub0.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 10.5px; background: transparent;")
        l0.addWidget(l_sub0)
        self._tree.setItemWidget(item, _COL_FOLIO, c0)

        # Col 1: Tipo Doc / Servicio
        c1 = QWidget()
        c1.setStyleSheet("background: transparent;")
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(6, 5, 6, 5)
        l1.setSpacing(2)
        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(4)
        badge_row.addWidget(
            self._make_pill(
                str(grp.get("desglose_tipos") or grp.get("tipo_documento") or "OS"),
                PALETTE["surface_muted"],
                PALETTE["text_primary"],
                PALETTE["border"],
            )
        )
        badge_row.addStretch(1)
        l1.addLayout(badge_row)
        lbl_srv = QLabel(str(grp.get("tipo_servicio") or "—"))
        lbl_srv.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 10.5px; background: transparent;")
        l1.addWidget(lbl_srv)
        self._tree.setItemWidget(item, _COL_DOC_SRV, c1)

        # Col 2: Fechas (Doble Fecha Metrológica)
        c2 = QWidget()
        c2.setStyleSheet("background: transparent;")
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(6, 5, 6, 5)
        l2.setSpacing(2)
        serv_lbl = str(grp.get("fecha_servicio_label") or grp.get("creado_label") or "—")
        lc = QLabel(f"Servicio: {serv_lbl}")
        lc.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; background: transparent;")
        conc_lbl = str(grp.get("fecha_conclusion_label") or grp.get("firmado_label") or "Sin firmar")
        conc_low = conc_lbl.strip().lower()
        if conc_lbl and conc_low not in ("sin firmar", "pendiente de firma", "pendiente"):
            f_col = PALETTE["sem_green_fg"]
            lf_txt = f"Conclusión: {conc_lbl}"
        elif str(grp.get("estatus_key") or "") == "pendiente_firma" or "pendiente" in conc_low:
            f_col = PALETTE["sem_amber_fg"]
            lf_txt = "• Pend. firma"
        else:
            f_col = PALETTE["text_tertiary"]
            lf_txt = "• Sin firmar"
        lf = QLabel(lf_txt)
        lf.setStyleSheet(f"color: {f_col}; font-size: 11px; font-weight: 600; background: transparent;")
        l2.addWidget(lc)
        l2.addWidget(lf)
        if grp.get("tooltip_doble_fecha"):
            c2.setToolTip(str(grp.get("tooltip_doble_fecha")))
        self._tree.setItemWidget(item, _COL_FECHAS, c2)

        # Col 3: Cliente / Planta
        c3 = QWidget()
        c3.setStyleSheet("background: transparent;")
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(6, 5, 6, 5)
        l3.setSpacing(2)
        l_cli = QLabel(str(grp.get("cliente") or "—"))
        l_cli.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11.5px; font-weight: 600; background: transparent;")
        l_suc = QLabel(str(grp.get("sucursal") or "—"))
        l_suc.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 10.5px; background: transparent;")
        l3.addWidget(l_cli)
        l3.addWidget(l_suc)
        self._tree.setItemWidget(item, _COL_CLIENTE, c3)

        # Col 4: Técnico
        c4 = QWidget()
        c4.setStyleSheet("background: transparent;")
        l4 = QHBoxLayout(c4)
        l4.setContentsMargins(6, 4, 6, 4)
        l_tec = QLabel(str(grp.get("tecnico") or "Sin asignar"))
        l_tec.setWordWrap(True)
        l_tec.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11.5px; background: transparent;")
        l4.addWidget(l_tec)
        self._tree.setItemWidget(item, _COL_TECNICO, c4)

        # Col 5: Factura (clicable solo para ADMIN)
        c5 = QWidget()
        c5.setStyleSheet("background: transparent;")
        l5 = QHBoxLayout(c5)
        l5.setContentsMargins(6, 4, 6, 4)
        fac_ok = bool(grp.get("facturada"))
        fac_txt = str(grp.get("factura") or "Pendiente")
        bg_f = PALETTE["sem_green_bg"] if fac_ok else PALETTE["sem_amber_bg"]
        fg_f = PALETTE["sem_green_fg"] if fac_ok else PALETTE["sem_amber_fg"]
        if _is_admin_active():
            btn_fac = QPushButton(f"✎ {fac_txt}" if fac_ok else fac_txt)
            btn_fac.setFixedHeight(23)
            btn_fac.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_fac.setToolTip("Clic para capturar o editar número de factura (ADMIN)")
            btn_fac.setStyleSheet(
                f"QPushButton {{ background-color: {bg_f}; color: {fg_f}; border: 1px solid transparent;"
                f" border-radius: 6px; padding: 1px 8px; font-size: 10.5px; font-weight: 700; }}"
                f"QPushButton:hover {{ border: 1px solid {PALETTE['brand_accent']}; }}"
            )
            btn_fac.clicked.connect(lambda _=False, g_cp=dict(grp): self._abrir_editar_factura(g_cp))
            l5.addWidget(btn_fac)
        else:
            l5.addWidget(self._make_pill(fac_txt, bg_f, fg_f))
        l5.addStretch(1)
        self._tree.setItemWidget(item, _COL_FACTURA, c5)

        # Col 6: Estatus
        c6 = QWidget()
        c6.setStyleSheet("background: transparent;")
        l6 = QHBoxLayout(c6)
        l6.setContentsMargins(6, 4, 6, 4)
        l6.addWidget(self._make_estatus_pill(str(grp.get("estatus_key") or "proceso"), str(grp.get("estatus") or "En Proceso")))
        l6.addStretch(1)
        self._tree.setItemWidget(item, _COL_ESTATUS, c6)

        # Col 7: Vendedor (visible en vista Todos)
        c7 = QWidget()
        c7.setStyleSheet("background: transparent;")
        l7 = QHBoxLayout(c7)
        l7.setContentsMargins(6, 4, 6, 4)
        l7.addWidget(self._make_pill(vendedor_nom, PALETTE["surface_muted"], PALETTE["text_primary"], PALETTE["border"]))
        l7.addStretch(1)
        self._tree.setItemWidget(item, _COL_VENDEDOR, c7)

        # Col 8: Acciones (PDF + Cambiar vendedor Admin)
        c8 = QWidget()
        c8.setStyleSheet("background: transparent;")
        l8 = QHBoxLayout(c8)
        l8.setContentsMargins(4, 4, 6, 4)
        l8.setSpacing(4)
        target_folio = folios[0] if folios else gkey
        btn_pdf = QPushButton("PDF")
        btn_pdf.setFixedHeight(26)
        btn_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pdf.setEnabled(bool(grp.get("tiene_pdf") or folios))
        btn_pdf.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 6px; padding: 0 9px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
        )
        btn_pdf.clicked.connect(lambda _=False, fl=target_folio: self._open_pdf(fl))
        l8.addWidget(btn_pdf)

        if _is_admin_active():
            btn_chg = QPushButton("Cambiar vendedor")
            btn_chg.setFixedHeight(26)
            btn_chg.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_chg.setStyleSheet(
                f"QPushButton {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
                f" border: 1px solid {PALETTE['border_strong']}; border-radius: 6px; padding: 0 8px; font-size: 10.5px; font-weight: 600; }}"
                f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
            )
            btn_chg.clicked.connect(
                lambda _=False, et=str(grp.get("etiqueta_lote") or gkey), fls=list(folios), va=vendedor_nom: self._abrir_reasignar(et, fls, va)
            )
            l8.addWidget(btn_chg)
        l8.addStretch(1)
        self._tree.setItemWidget(item, _COL_ACCIONES, c8)

    def _populate_child_folio_row(self, ch_item: QTreeWidgetItem, det: dict[str, Any]) -> None:
        folio_d = str(det.get("folio") or "")
        vend_d = str(det.get("vendedor_solicitante") or VENDEDOR_DEFAULT)

        lbl_f = QLabel(f"   └ {folio_d}" + (f" · CCA: {det['numero_cca']}" if det.get("numero_cca") else ""))
        lbl_f.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11.5px; font-weight: 600; padding: 4px 6px; background: transparent;")
        self._tree.setItemWidget(ch_item, _COL_FOLIO, lbl_f)

        lbl_ds = QLabel(f"{det.get('tipo_documento') or 'OS'} · {det.get('tipo_servicio') or '—'}")
        lbl_ds.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; padding: 4px 6px; background: transparent;")
        self._tree.setItemWidget(ch_item, _COL_DOC_SRV, lbl_ds)

        serv_d = str(det.get("fecha_servicio_label") or det.get("creado_label") or "—")
        conc_d = str(det.get("fecha_conclusion_label") or det.get("firmado_label") or "Sin firmar")
        lbl_fe = QLabel(f"S: {serv_d} / C: {conc_d}")
        lbl_fe.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 10.5px; padding: 4px 6px; background: transparent;")
        if det.get("tooltip_doble_fecha"):
            lbl_fe.setToolTip(str(det.get("tooltip_doble_fecha")))
        self._tree.setItemWidget(ch_item, _COL_FECHAS, lbl_fe)

        lbl_cl = QLabel(str(det.get("sucursal") or det.get("cliente") or "—"))
        lbl_cl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; padding: 4px 6px; background: transparent;")
        self._tree.setItemWidget(ch_item, _COL_CLIENTE, lbl_cl)

        lbl_tc = QLabel(str(det.get("tecnico") or "—"))
        lbl_tc.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; padding: 4px 6px; background: transparent;")
        self._tree.setItemWidget(ch_item, _COL_TECNICO, lbl_tc)

        c6 = QWidget()
        c6.setStyleSheet("background: transparent;")
        l6 = QHBoxLayout(c6)
        l6.setContentsMargins(6, 2, 6, 2)
        l6.addWidget(self._make_estatus_pill(str(det.get("estatus_key") or "proceso"), str(det.get("estatus") or "En Proceso")))
        l6.addStretch(1)
        self._tree.setItemWidget(ch_item, _COL_ESTATUS, c6)

        lbl_vn = QLabel(vend_d)
        lbl_vn.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; padding: 4px 6px; background: transparent;")
        self._tree.setItemWidget(ch_item, _COL_VENDEDOR, lbl_vn)

        c8 = QWidget()
        c8.setStyleSheet("background: transparent;")
        l8 = QHBoxLayout(c8)
        l8.setContentsMargins(4, 2, 6, 2)
        l8.setSpacing(4)
        btn_pdf = QPushButton("PDF")
        btn_pdf.setFixedHeight(23)
        btn_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pdf.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 5px; padding: 0 8px; font-size: 10.5px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
        )
        btn_pdf.clicked.connect(lambda _=False, fl=folio_d: self._open_pdf(fl))
        l8.addWidget(btn_pdf)
        if _is_admin_active():
            btn_c = QPushButton("Cambiar")
            btn_c.setFixedHeight(23)
            btn_c.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_c.setStyleSheet(
                f"QPushButton {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['text_secondary']};"
                f" border: 1px solid {PALETTE['border']}; border-radius: 5px; padding: 0 7px; font-size: 10.5px; }}"
                f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
            )
            btn_c.clicked.connect(lambda _=False, fl=folio_d, va=vend_d: self._abrir_reasignar(fl, [fl], va))
            l8.addWidget(btn_c)
        l8.addStretch(1)
        self._tree.setItemWidget(ch_item, _COL_ACCIONES, c8)

    def _build_subgroups(self, items: list[dict[str, Any]]) -> "OrderedDict[str, tuple[str, list[dict[str, Any]]]]":
        groups: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
        mode = self._subclasif_mode

        for g in items:
            if mode == "cliente":
                key = str(g.get("cliente") or "Sin cliente")
                label = key
            elif mode == "fecha":
                dia = str(g.get("creado_fecha_dia") or "")
                key = dia or "Sin fecha"
                label = str(g.get("creado_fecha_dia_label") or key)
            elif mode == "tipo_doc":
                td = str(g.get("tipo_documento") or "OS")
                if td == "MIXTO":
                    key, label = "MIXTO", "Lote Mixto Multi-Documento"
                elif td in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
                    key, label = td, f"{td} · Observaciones"
                else:
                    key, label = td, td
            elif mode == "tecnico":
                key = str(g.get("tecnico") or "Sin asignar")
                label = key
            else:
                key, label = "__ALL__", ""
            groups.setdefault(key, (label, []))[1].append(g)

        if mode == "fecha":
            ordered = OrderedDict(sorted(groups.items(), key=lambda kv: kv[0], reverse=True))
            return ordered
        if mode == "cliente":
            ordered = OrderedDict(sorted(groups.items(), key=lambda kv: (-len(kv[1][1]), kv[0].lower())))
            return ordered
        if mode == "tipo_doc":
            rank = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
            ordered = OrderedDict(sorted(groups.items(), key=lambda kv: (rank.get(kv[0], 98), kv[0])))
            return ordered
        return groups

    def _render_tree(self) -> None:
        if not hasattr(self, "_tree"):
            return
        self._tree.setUpdatesEnabled(False)
        try:
            self._tree.clear()
            has_items = len(self._items_raw) > 0
            self._tree.setVisible(has_items)
            self._lbl_empty.setVisible(not has_items)
            if not has_items:
                return

            if self._subclasif_mode == "plano":
                for grp in self._items_raw:
                    self._add_group_or_order_tree_item(self._tree, grp)
            else:
                subgroups = self._build_subgroups(self._items_raw)
                for skey, (slabel, sg_items) in subgroups.items():
                    tot_f = sum(int(x.get("cantidad_formatos") or 1) for x in sg_items)
                    cerr_f = sum(
                        1 for x in sg_items for d in (x.get("ordenes_detalle") or [])
                        if d.get("estatus_key") == "cerrado"
                    )
                    proc_f = tot_f - cerr_f
                    ult_f = max((str(x.get("creado_label") or "") for x in sg_items), default="—")
                    sg_token = f"{self._subclasif_mode}:{skey}"
                    is_exp = sg_token not in self._collapsed_subgroups

                    top_item = QTreeWidgetItem(self._tree)
                    top_item.setData(0, Qt.ItemDataRole.UserRole, "__GROUP__")
                    top_item.setData(0, Qt.ItemDataRole.UserRole + 1, sg_token)
                    top_item.setFirstColumnSpanned(True)

                    banner = _GroupBannerWidget(
                        f"{slabel} — {tot_f} formato(s) ({len(sg_items)} reg.)",
                        f"{cerr_f} cerrados · {proc_f} en proceso · últ. {ult_f}",
                        expanded=is_exp,
                    )
                    banner.clicked.connect(lambda it=top_item: it.setExpanded(not it.isExpanded()))
                    self._tree.setItemWidget(top_item, 0, banner)

                    for grp in sg_items:
                        self._add_group_or_order_tree_item(top_item, grp)
                    top_item.setExpanded(is_exp)
        finally:
            self._tree.setUpdatesEnabled(True)
            self._apply_column_widths()

    def _add_group_or_order_tree_item(self, parent_node: Any, grp: dict[str, Any]) -> None:
        gkey = str(grp.get("grupo_key") or "")
        es_lote = bool(grp.get("es_lote"))
        item = QTreeWidgetItem(parent_node)
        item.setData(0, Qt.ItemDataRole.UserRole, "__LOTE__" if es_lote else "__ITEM__")
        item.setData(0, Qt.ItemDataRole.UserRole + 1, gkey)
        self._populate_group_or_order_row(item, grp)

        if es_lote:
            for det in (grp.get("ordenes_detalle") or []):
                ch_item = QTreeWidgetItem(item)
                ch_item.setData(0, Qt.ItemDataRole.UserRole, "__CHILD__")
                self._populate_child_folio_row(ch_item, det)
            item.setExpanded(gkey in self._expanded_lotes)

    # ── Actions (Reasignar / Export Excel / Open PDF) ─────────────────────────

    def _abrir_reasignar(self, etiqueta: str, folios: list[str], vendedor_actual: str) -> None:
        if not _is_admin_active():
            return
        if not folios:
            return
        dlg = _ReasignarVendedorDialog(etiqueta, folios, vendedor_actual, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        nuevo_v = dlg.selected_vendedor()
        self._lbl_status.setText(f"Reasignando {len(folios)} formato(s) a {nuevo_v}...")
        worker = _ReasignarVendedorWorker(folios, nuevo_v)
        self._active_workers.add(worker)

        def _done(_res: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            _VEND_SWR_CACHE.clear()
            self._lbl_status.setText(f"Reasignado a {nuevo_v}")
            self.refresh(force=True)

        def _err(msg: str) -> None:
            self._active_workers.discard(worker)
            QMessageBox.warning(self, "Error reasignando vendedor", msg)
            self._lbl_status.setText("Error al reasignar vendedor")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        QThreadPool.globalInstance().start(worker)

    def _abrir_editar_factura(self, grp: dict[str, Any]) -> None:
        if not _is_admin_active():
            return
        gkey = str(grp.get("grupo_key") or "").strip()
        etiqueta = str(grp.get("etiqueta_lote") or gkey or "Formato")
        folios = [str(f).strip() for f in (grp.get("folios_lista") or []) if str(f).strip()]
        if not folios:
            for det in (grp.get("ordenes_detalle") or []):
                fd = str((det or {}).get("folio") or "").strip()
                if fd:
                    folios.append(fd)
        if not folios and gkey:
            folios = [gkey]
        if not folios:
            return
        fac_act = str(grp.get("factura") or "Pendiente")
        dlg = _EditarFacturaVendedoresDialog(etiqueta, folios, fac_act, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        nueva_fac = dlg.factura_value()
        usr = str(
            getattr(_session, "full_name", "")
            or getattr(_session, "nombre", "")
            or getattr(_session, "username", "")
            or "ADMIN"
        ).strip() or "ADMIN"
        lbl_msg = f"Actualizando factura {nueva_fac}" if nueva_fac else "Quitando factura (Pendiente)"
        self._lbl_status.setText(f"{lbl_msg} en {len(folios)} formato(s)...")
        worker = _GuardarFacturaVendedoresWorker(folios, nueva_fac, grupo_key=gkey or None, updated_by=usr)
        self._active_workers.add(worker)

        def _done(res: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            _VEND_SWR_CACHE.clear()
            fac_res = str((res or {}).get("factura") or "PENDIENTE")
            fac_ok_res = bool((res or {}).get("facturada"))
            self._lbl_status.setText(
                f"✓ Factura guardada: {fac_res}" if fac_ok_res else "✓ Factura marcada como Pendiente"
            )
            try:
                self.factura_actualizada.emit({
                    "grupo_key": gkey,
                    "folios": list((res or {}).get("folios") or folios),
                    "factura": fac_res if fac_ok_res else "PENDIENTE",
                    "facturada": fac_ok_res,
                })
            except Exception:
                pass
            self.refresh(force=True)

        def _err(msg: str) -> None:
            self._active_workers.discard(worker)
            QMessageBox.warning(self, "Error guardando factura", msg)
            self._lbl_status.setText("Error al guardar factura")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        QThreadPool.globalInstance().start(worker)

    def notificar_factura_externa(self, info: dict[str, Any]) -> None:
        """Sincroniza actualizaciones de factura realizadas desde Control de Recepción."""
        _VEND_SWR_CACHE.clear()
        if not isinstance(info, dict):
            return
        folios_up = {str(f or "").strip().upper() for f in (info.get("folios") or []) if str(f or "").strip()}
        gkey_target = str(info.get("grupo_key") or "").strip().upper()
        fac_raw = str(info.get("factura") or "").strip()
        is_ok = bool(fac_raw and fac_raw.upper() != "PENDIENTE")
        fac_disp = fac_raw if is_ok else "Pendiente"
        touched = False
        for grp in (self._items_raw or []):
            if not isinstance(grp, dict):
                continue
            fls = {str(x).strip().upper() for x in (grp.get("folios_lista") or []) if str(x).strip()}
            dets = {
                str(d.get("folio") or "").strip().upper()
                for d in (grp.get("ordenes_detalle") or [])
                if isinstance(d, dict) and str(d.get("folio") or "").strip()
            }
            gk = str(grp.get("grupo_key") or "").strip().upper()
            if (fls & folios_up) or (dets & folios_up) or (gkey_target and gk == gkey_target):
                grp["factura"] = fac_disp
                grp["facturada"] = is_ok
                touched = True
        if touched:
            self._render_tree()
        elif self.isVisible():
            self.refresh(force=True)

    def _exportar_excel(self) -> None:
        filters = self._current_filters()
        ts_lbl = now_mexico_naive().strftime("%Y%m%d_%H%M")
        v_slug = (self._vendedor_activo or "Todos").replace(" ", "_")
        suggested = f"Dashboard_Vendedores_{v_slug}_{ts_lbl}.xlsx"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Dashboard Vendedores (.xlsx)",
            str(Path.home() / "Desktop" / suggested),
            "Excel (*.xlsx)",
        )
        if not out_path:
            return

        self._btn_export.setEnabled(False)
        self._lbl_status.setText("Generando Excel clasificado...")
        worker = _ExportExcelVendedoresWorker(filters)
        self._active_workers.add(worker)

        def _done(xlsx_bytes: bytes) -> None:
            self._active_workers.discard(worker)
            self._btn_export.setEnabled(True)
            try:
                Path(out_path).write_bytes(xlsx_bytes)
                self._lbl_status.setText(f"Excel guardado: {Path(out_path).name}")
                QDesktopServices.openUrl(QUrl.fromLocalFile(out_path))
            except Exception as exc_w:
                QMessageBox.warning(self, "Error guardando Excel", str(exc_w))

        def _err(msg: str) -> None:
            self._active_workers.discard(worker)
            self._btn_export.setEnabled(True)
            QMessageBox.warning(self, "Exportar Excel", msg)
            self._lbl_status.setText("Error exportando Excel")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        QThreadPool.globalInstance().start(worker)

    def _open_pdf(self, folio: str) -> None:
        if not folio:
            return
        self._lbl_status.setText(f"Abriendo PDF de {folio}...")
        worker = _FetchVendedorPdfWorker(folio)
        self._active_workers.add(worker)

        def _done(fl: str, pdf_bytes: bytes) -> None:
            self._active_workers.discard(worker)
            try:
                safe_f = sanitizar_folio_archivo(fl)
                fd, tmp_path = tempfile.mkstemp(prefix=f"PESA_VEND_{safe_f}_", suffix=".pdf")
                os.close(fd)
                Path(tmp_path).write_bytes(pdf_bytes)
                QDesktopServices.openUrl(QUrl.fromLocalFile(tmp_path))
                self._lbl_status.setText(f"PDF abierto: {fl}")
            except Exception as exc_open:
                QMessageBox.warning(self, "PDF", f"No se pudo abrir el PDF de {fl}: {exc_open}")

        def _err(fl: str, msg: str) -> None:
            self._active_workers.discard(worker)
            QMessageBox.information(self, f"PDF — {fl}", msg)
            self._lbl_status.setText(f"Sin PDF para {fl}")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        QThreadPool.globalInstance().start(worker)

    # ── Responsive & Theme ────────────────────────────────────────────────────

    def apply_responsive_profile(self, profile: str) -> None:
        compact = (profile == ResponsiveProfile.COMPACT)
        self._is_compact = compact
        for card in self._vendor_cards.values():
            card.set_compact(compact)
        pad_h = 12 if compact else 20
        pad_v = 12 if compact else 16
        self._root_lay.setContentsMargins(pad_h, pad_v, pad_h, 12)
        self._lbl_sub_grp.setVisible(not compact)
        self._apply_column_widths()

    def _apply_column_widths(self) -> None:
        if not hasattr(self, "_tree"):
            return
        # Ocultar columna Vendedor cuando ya hay 1 vendedor específico seleccionado
        hide_vendor_col = bool(self._vendedor_activo)
        self._tree.setColumnHidden(_COL_VENDEDOR, hide_vendor_col)

        hdr = self._tree.header()
        vp_w = int(self._tree.viewport().width() or 1040)
        acc_w = 178 if _is_admin_active() else 72
        fixed_cols: dict[int, int] = {
            _COL_DOC_SRV: 155,
            _COL_FECHAS: 178,
            _COL_FACTURA: 108,
            _COL_ESTATUS: 106,
            _COL_ACCIONES: acc_w,
        }
        if not hide_vendor_col:
            fixed_cols[_COL_VENDEDOR] = 118

        for col_i, w in fixed_cols.items():
            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Fixed)
            self._tree.setColumnWidth(col_i, w)

        flex_cols = [_COL_FOLIO, _COL_CLIENTE, _COL_TECNICO]
        fixed_sum = sum(fixed_cols.values())
        rem = max(320, vp_w - fixed_sum - 20)
        weights = {_COL_FOLIO: 0.36, _COL_CLIENTE: 0.42, _COL_TECNICO: 0.22}
        for col_i in flex_cols:
            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Interactive)
            self._tree.setColumnWidth(col_i, max(110, int(rem * weights[col_i])))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_column_widths()

    def apply_theme(self, is_dark: bool = False) -> None:
        self.setStyleSheet(f"QWidget#dashboard_vendedores_tab {{ background-color: {PALETTE['canvas']}; }}")
        self._lbl_title.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: 19px; font-weight: 700; letter-spacing: -0.3px; background: transparent;"
        )
        self._lbl_sub.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 12px; background: transparent;"
        )
        sec_btn_qss = (
            f"QPushButton {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 13px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {PALETTE['surface_hover']}; }}"
        )
        self._btn_export.setStyleSheet(sec_btn_qss)
        self._btn_refresh.setStyleSheet(sec_btn_qss)

        self._err_banner.setStyleSheet(
            f"QFrame#vend_err_banner {{ background-color: {PALETTE['surface_muted']}; border: 1px solid {PALETTE['brand_accent']}; border-radius: 10px; }}"
        )
        self._err_dot.setStyleSheet(f"background-color: {PALETTE['brand_accent']}; border-radius: 3px;")
        self._lbl_err.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600; background: transparent;")
        self._btn_retry.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['brand']}; color: #FFFFFF; border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 600; }}"
        )
        self._filter_bar.setStyleSheet(
            f"QFrame#vend_filter_bar {{ background-color: {PALETTE['surface']}; border: 1px solid {PALETTE['border']}; border-radius: 10px; }}"
        )
        self._table_frame.setStyleSheet(
            f"QFrame#vend_table_frame {{ background-color: {PALETTE['surface']}; border: 1px solid {PALETTE['border']}; border-radius: 10px; }}"
        )
        self._lbl_sub_grp.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11.5px; font-weight: 600; background: transparent;"
        )
        self._chk_rango.setStyleSheet(
            f"QCheckBox {{ color: {PALETTE['text_primary']}; font-size: 11.5px; font-weight: 600; }}"
        )
        in_qss = (
            f"background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 8px; font-size: 12px;"
        )
        self._inp_search.setStyleSheet(f"QLineEdit {{ {in_qss} }}")
        for dt_w in (self._dte_desde, self._dte_hasta):
            dt_w.setStyleSheet(f"QDateEdit {{ {in_qss} }}")
        for cmb in (
            self._cmb_fecha_crit,
            self._cmb_cliente,
            self._cmb_planta,
            self._cmb_tipo_doc,
            self._cmb_tecnico,
            self._cmb_estatus,
            self._cmb_facturacion,
        ):
            cmb.setStyleSheet(f"QComboBox {{ {in_qss} }}")

        self._tree.setStyleSheet(
            f"QTreeWidget#vend_tree {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_primary']}; border: none; }}"
            f"QTreeWidget#vend_tree::item {{ border-bottom: 1px solid {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background-color: {PALETTE['surface_muted']}; color: {PALETTE['text_secondary']};"
            f" border: none; border-bottom: 1px solid {PALETTE['border']}; font-size: 11px; font-weight: 700; padding: 0 8px; }}"
        )
        self._lbl_counter.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px; font-weight: 600; background: transparent;")
        self._lbl_empty.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12.5px; background: transparent;")
        self._lbl_status.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px; background: transparent;")

        for c in self._vendor_cards.values():
            c.apply_theme(is_dark)
        self._style_mode_switch()
        self._style_subclasif_pills()
        self._style_filter_pills()
        self._render_tree()

    def _style_mode_switch(self) -> None:
        self._mode_switch_frame.setStyleSheet(
            f"QFrame#vend_mode_switch {{ background-color: {PALETTE['surface_muted']};"
            f" border: 1px solid {PALETTE['border']}; border-radius: 9px; }}"
        )
        for active, btn in ((not self._es_entrenamiento, self._btn_mode_op), (self._es_entrenamiento, self._btn_mode_ent)):
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['brand']}; color: #FFFFFF;"
                    f" border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; color: {PALETTE['text_secondary']};"
                    f" border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
                )

    def _style_subclasif_pills(self) -> None:
        self._sub_switch_frame.setStyleSheet(
            f"QFrame#vend_sub_switch {{ background-color: {PALETTE['surface_muted']};"
            f" border: 1px solid {PALETTE['border']}; border-radius: 8px; }}"
        )
        dark = is_dark_mode()
        for skey, btn in self._sub_btns.items():
            if skey == self._subclasif_mode:
                fg = "#111827" if dark else PALETTE["surface"]
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['text_primary']}; color: {fg};"
                    f" border: none; border-radius: 6px; padding: 0 10px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; color: {PALETTE['text_secondary']};"
                    f" border: none; border-radius: 6px; padding: 0 10px; font-size: 11px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
                )

    def _style_filter_pills(self) -> None:
        for k, btn in self._period_btns.items():
            if k == self._periodo:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['brand']}; color: #FFFFFF; border: none;"
                    f" border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_secondary']};"
                    f" border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
                )
