# -*- coding: utf-8 -*-
"""
dashboard_cca_tab.py — Módulo Dashboard CCA (Exclusivo ADMIN y Alan Guevara).

Muestra todos los lotes y OS individuales de TODOS los técnicos cuyo servicio
involucra calibración / CCA, permitiendo confirmar con un check (individual o
por lote completo) si cada calibración ya se realizó/revisó, consultar PDFs y
dejar notas de revisión.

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
from typing import Any, Optional

from PyQt6.QtCore import (
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.control_recepcion_service import now_mexico_naive
from services.dashboard_cca_service import (
    _norm_txt,
    consultar_dashboard_cca_pg,
    revisar_folio_cca_pg,
    revisar_lote_cca_pg,
)
from ui.responsive import (
    ResponsiveProfile,
    fit_dialog_to_screen,
    responsive_manager,
)
from ui.theme import PALETTE, theme_manager


def is_dark_mode() -> bool:
    return bool(getattr(theme_manager, "is_dark", False))

try:
    from auth.session_context import es_admin as _es_admin_ctx, session as _session
except ImportError:
    _session = None
    _es_admin_ctx = None


def _is_admin_cca() -> bool:
    if _session is None:
        return False
    try:
        return bool(_session.has_role("admin") or (_es_admin_ctx is not None and _es_admin_ctx(_session)))
    except Exception:
        return False

logger = logging.getLogger(__name__)

# Caché SWR en memoria por filtro principal
_CCA_SWR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CCA_SWR_TTL_SEC = 45.0

_COL_FOLIO = 0
_COL_FECHAS = 1
_COL_CLIENTE = 2
_COL_PLANTA = 3
_COL_TECNICO = 4
_COL_SERVICIO = 5
_COL_ESTATUS = 6
_COL_REV_CCA = 7
_COL_ACCIONES = 8

_HEADERS = [
    "FOLIO OS / CCA",
    "FECHAS",
    "CLIENTE",
    "PLANTA / SUCURSAL",
    "TÉCNICO",
    "TIPO SERVICIO",
    "ESTATUS OS",
    "REVISIÓN CCA",
    "ACCIONES",
]


def _reviewer_display_name() -> str:
    if _session is not None:
        nom = str(
            getattr(_session, "nombre_completo", "")
            or getattr(_session, "username", "")
            or ""
        ).strip()
        if nom:
            return nom
    return "Revisor"


def _fmt_fecha_dt_corta(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or s.lower() in ("none", "null"):
        return ""
    return s[:16].replace("T", " ")


class _TriStateCcaCheckBox(QCheckBox):
    """Checkbox tri-estado que al clic humano alterna solo Checked <-> Unchecked."""

    def nextCheckState(self) -> None:
        if self.checkState() == Qt.CheckState.Checked:
            self.setCheckState(Qt.CheckState.Unchecked)
        else:
            self.setCheckState(Qt.CheckState.Checked)


class _CcaKpiCard(QFrame):
    """Tarjeta KPI ejecutiva con barra semántica y soporte clicable opcional."""

    clicked = pyqtSignal()

    def __init__(
        self,
        title: str,
        *,
        accent_key: str,
        clickable: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._accent_key = accent_key
        self._clickable = clickable
        self._active = False
        self._pct: float = 0.0
        self.setObjectName("cca_kpi_card")
        self.setFixedHeight(86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._lbl_title = QLabel(title)
        self._lbl_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._lbl_badge = QLabel("")
        self._lbl_badge.setVisible(False)
        self._lbl_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self._lbl_title, 1)
        top.addWidget(self._lbl_badge)
        lay.addLayout(top)

        self._lbl_val = QLabel("0")
        self._lbl_val.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_val)

        self._lbl_sub = QLabel("—")
        self._lbl_sub.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_sub)

        # Micro-barra de acento / progreso de 4 px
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
        if self._clickable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def set_value(
        self,
        val: str,
        sub: str,
        *,
        pct: float = 100.0,
        badge: str = "",
        active: bool = False,
    ) -> None:
        self._lbl_val.setText(str(val))
        self._lbl_sub.setText(str(sub))
        self._pct = max(0.0, min(100.0, float(pct)))
        self._active = bool(active)
        if badge:
            self._lbl_badge.setText(badge)
            self._lbl_badge.setVisible(True)
        else:
            self._lbl_badge.setVisible(False)
        self._update_bar_fill()
        self.apply_theme(is_dark_mode())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_bar_fill()

    def _update_bar_fill(self) -> None:
        w_track = max(0, int(self._bar_track.width() or 0))
        if w_track > 0:
            w_fill = max(4 if self._pct > 0 else 0, int(round(w_track * (self._pct / 100.0))))
            self._bar_fill.setFixedWidth(min(w_track, w_fill))

    def set_compact(self, compact: bool) -> None:
        self.setFixedHeight(76 if compact else 86)

    def apply_theme(self, _is_dark: bool = False) -> None:
        accent_map = {
            "total": PALETTE["text_primary"],
            "amber": PALETTE["sem_amber_accent"],
            "green": PALETTE["sem_green_accent"],
            "blue": PALETTE["sem_blue_accent"],
        }
        accent = accent_map.get(self._accent_key, PALETTE["text_primary"])
        border_col = accent if self._active else PALETTE["border"]
        border_w = "2px" if self._active else "1px"
        self.setStyleSheet(
            f"QFrame#cca_kpi_card {{"
            f" background-color: {PALETTE['surface']};"
            f" border: {border_w} solid {border_col};"
            f" border-radius: 10px;"
            f"}}"
        )
        self._lbl_title.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 10px; font-weight: 700; letter-spacing: 0.4px; background: transparent; border: none;"
        )
        self._lbl_val.setStyleSheet(
            f"color: {accent}; font-size: 20px; font-weight: 700; background: transparent; border: none;"
        )
        self._lbl_sub.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 500; background: transparent; border: none;"
        )
        self._lbl_badge.setStyleSheet(
            f"color: {accent}; background-color: {PALETTE['surface_muted']}; border-radius: 5px; padding: 1px 6px; font-size: 10px; font-weight: 700;"
        )
        self._bar_track.setStyleSheet(
            f"background-color: {PALETTE['surface_muted']}; border-radius: 2px; border: none;"
        )
        self._bar_fill.setStyleSheet(
            f"background-color: {accent}; border-radius: 2px; border: none;"
        )
        self._update_bar_fill()


# ── Workers QRunnable ─────────────────────────────────────────────────────────

class _FetchSignals(QObject):
    finished = pyqtSignal(int, dict)
    error = pyqtSignal(int, str)


def _safe_emit(sig: Any, *args: Any) -> None:
    try:
        sig.emit(*args)
    except RuntimeError:
        pass


class _FetchDashboardCcaWorker(QRunnable):
    def __init__(self, req_id: int, filters: dict[str, Any]) -> None:
        super().__init__()
        self.req_id = req_id
        self.filters = dict(filters)
        self.signals = _FetchSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.get_dashboard_cca(**self.filters)
                if resp.status_code == 200:
                    data = resp.json()
                    _safe_emit(self.signals.finished, self.req_id, data)
                    return
                if resp.status_code == 403:
                    _safe_emit(
                        self.signals.error,
                        self.req_id,
                        "HTTP 403 — Acceso exclusivo para Administrador y Alan Guevara.",
                    )
                    return
                detail = ""
                try:
                    detail = str(resp.json().get("detail") or "")
                except Exception:
                    detail = (resp.text or "")[:180]
                _safe_emit(
                    self.signals.error,
                    self.req_id,
                    f"HTTP {resp.status_code} al consultar Dashboard CCA: {detail}",
                )
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                data = consultar_dashboard_cca_pg(conn, **self.filters)
                _safe_emit(self.signals.finished, self.req_id, data)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error en _FetchDashboardCcaWorker")
            _safe_emit(self.signals.error, self.req_id, str(exc))


class _CheckSignals(QObject):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)


class _ToggleCcaCheckWorker(QRunnable):
    def __init__(
        self,
        *,
        is_batch: bool,
        folio: str = "",
        folios: Optional[list[str]] = None,
        revisado: bool,
        nota: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.is_batch = bool(is_batch)
        self.folio = folio
        self.folios = list(folios or [])
        self.revisado = bool(revisado)
        self.nota = nota
        self.signals = _CheckSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                if self.is_batch:
                    resp = api_client.revisar_cca_lote(
                        self.folios,
                        revisado=self.revisado,
                        nota=self.nota,
                    )
                else:
                    resp = api_client.revisar_cca_folio(
                        self.folio,
                        revisado=self.revisado,
                        nota=self.nota,
                    )
                if resp.status_code == 200:
                    _safe_emit(self.signals.finished, resp.json())
                    return
                detail = ""
                try:
                    detail = str(resp.json().get("detail") or "")
                except Exception:
                    detail = (resp.text or "")[:180]
                _safe_emit(
                    self.signals.error,
                    f"HTTP {resp.status_code}: {detail or 'Error guardando confirmación CCA'}",
                )
                return

            from database.connection import db_pool

            db_pool.initialize()
            conn = db_pool.get_connection()
            try:
                user_nom = _reviewer_display_name()
                if self.is_batch:
                    res = revisar_lote_cca_pg(
                        conn,
                        folios=self.folios,
                        revisado=self.revisado,
                        usuario_nombre=user_nom,
                        nota=self.nota,
                    )
                else:
                    res = revisar_folio_cca_pg(
                        conn,
                        folio=self.folio,
                        revisado=self.revisado,
                        usuario_nombre=user_nom,
                        nota=self.nota,
                    )
                _safe_emit(self.signals.finished, res)
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.exception("Error en _ToggleCcaCheckWorker")
            _safe_emit(self.signals.error, str(exc))


class _PdfSignals(QObject):
    finished = pyqtSignal(str, bytes)
    error = pyqtSignal(str, str)


class _FetchCcaPdfWorker(QRunnable):
    def __init__(self, folio: str) -> None:
        super().__init__()
        self.folio = folio
        self.signals = _PdfSignals()

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api():
                resp = api_client.descargar_pdf_dashboard_cca(self.folio)
                if resp.status_code == 200 and resp.content and resp.content[:4] == b"%PDF":
                    _safe_emit(self.signals.finished, self.folio, resp.content)
                    return
                # Fallback a endpoints estándar de PDF de OS
                from urllib.parse import quote
                q_fol = quote(str(self.folio or "").strip(), safe="")
                for alt in (f"/api/v1/os/{q_fol}/pdf", f"/api/v1/ordenes/{q_fol}/pdf"):
                    r2 = api_client.get(alt, headers={"Accept": "application/pdf"}, timeout=(10.0, 30.0))
                    if getattr(r2, "status_code", 0) == 200 and r2.content and r2.content[:4] == b"%PDF":
                        _safe_emit(self.signals.finished, self.folio, r2.content)
                        return
                detail = ""
                try:
                    detail = str(resp.json().get("detail") or "")
                except Exception:
                    detail = f"HTTP {getattr(resp, 'status_code', '?')}"
                _safe_emit(self.signals.error, self.folio, detail or "PDF aún no disponible.")
                return

            # Modo BD directa
            import base64
            from pathlib import Path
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
                _safe_emit(self.signals.error, self.folio, f"PDF de '{self.folio}' aún no disponible en servidor.")
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            _safe_emit(self.signals.error, self.folio, str(exc))


# ── Diálogo Nota CCA ──────────────────────────────────────────────────────────

class _NotaCcaDialog(QDialog):
    def __init__(
        self,
        *,
        titulo: str,
        nota_actual: str,
        mostrar_checkbox_marcar: bool,
        marcado_inicial: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(titulo)
        self.setModal(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        lbl = QLabel("Observación / nota de revisión CCA:")
        lbl.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600;")
        lay.addWidget(lbl)

        self._txt = QTextEdit()
        self._txt.setPlainText(nota_actual or "")
        self._txt.setPlaceholderText("Ej. Certificado CCA verificado, pendiente entrega de calca al cliente...")
        self._txt.setMinimumHeight(96)
        self._txt.setStyleSheet(
            f"QTextEdit {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 8px; font-size: 12px; }}"
        )
        lay.addWidget(self._txt, 1)

        self._chk_rev: Optional[QCheckBox] = None
        if mostrar_checkbox_marcar:
            self._chk_rev = QCheckBox("Confirmar también como Revisada")
            self._chk_rev.setChecked(marcado_inicial)
            self._chk_rev.setStyleSheet(
                f"QCheckBox {{ color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600; }}"
            )
            lay.addWidget(self._chk_rev)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(32)
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 14px; font-weight: 600; }}"
        )
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Guardar Nota")
        btn_save.setFixedHeight(32)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 8px; padding: 0 16px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {PALETTE['brand_hover']}; }}"
        )
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        lay.addLayout(btns)

        fit_dialog_to_screen(self, 460, 290)

    def nota_text(self) -> str:
        return self._txt.toPlainText().strip()

    def checked_state(self) -> Optional[bool]:
        if self._chk_rev is None:
            return None
        return self._chk_rev.isChecked()


# ── Widget Principal DashboardCcaTab ──────────────────────────────────────────

class DashboardCcaTab(QWidget):
    """Módulo Dashboard CCA — Control y confirmación de calibraciones."""

    def __init__(self, parent: Optional[QWidget] = None, auto_load: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("dashboard_cca_tab")
        self._pool = QThreadPool.globalInstance()
        self._req_seq = 0
        self._active_workers: set[QObject] = set()
        self._items: list[dict[str, Any]] = []
        self._resumen: dict[str, Any] = {}
        self._paginacion: dict[str, Any] = {"page": 1, "limit": 50, "total_items": 0, "total_pages": 1}
        self._periodo = "mes"
        self._estado_cca = "todos"
        self._es_entrenamiento = False
        self._page = 1
        self._limit = 50
        self._is_compact = False
        self._populating_combos = False
        self._expanded_groups: set[str] = set()

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(280)
        self._search_timer.timeout.connect(self._on_filter_reset_and_load)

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
        root.setSpacing(12)

        # 1) Header
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self._lbl_title = QLabel("Dashboard CCA")
        self._lbl_sub = QLabel(
            "Control y confirmación de calibraciones (Lotes y OS individuales — todos los técnicos)"
        )
        title_box.addWidget(self._lbl_title)
        title_box.addWidget(self._lbl_sub)
        hdr.addLayout(title_box, 1)

        # Switch Operación | Entrenamiento
        self._mode_switch_frame = QFrame()
        self._mode_switch_frame.setObjectName("cca_mode_switch")
        self._mode_switch_frame.setFixedHeight(32)
        ms_lay = QHBoxLayout(self._mode_switch_frame)
        ms_lay.setContentsMargins(3, 3, 3, 3)
        ms_lay.setSpacing(3)
        self._btn_mode_op = QPushButton("Operación")
        self._btn_mode_op.setFixedHeight(26)
        self._btn_mode_op.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_op.clicked.connect(lambda: self._set_entrenamiento(False))
        self._btn_mode_ent = QPushButton("Entrenamiento (0)")
        self._btn_mode_ent.setFixedHeight(26)
        self._btn_mode_ent.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_ent.clicked.connect(lambda: self._set_entrenamiento(True))
        ms_lay.addWidget(self._btn_mode_op)
        ms_lay.addWidget(self._btn_mode_ent)
        hdr.addWidget(self._mode_switch_frame, 0, Qt.AlignmentFlag.AlignVCenter)

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setObjectName("cca_btn_refresh")
        self._btn_refresh.setFixedHeight(32)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(lambda: self.refresh(force=True))
        hdr.addWidget(self._btn_refresh, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(hdr)

        # 2) Banner de error (oculto por defecto)
        self._err_banner = QFrame()
        self._err_banner.setObjectName("cca_err_banner")
        eb_lay = QHBoxLayout(self._err_banner)
        eb_lay.setContentsMargins(12, 8, 12, 8)
        eb_lay.setSpacing(10)
        self._err_dot = QFrame()
        self._err_dot.setFixedSize(7, 7)
        self._lbl_err = QLabel("")
        self._lbl_err.setWordWrap(True)
        self._btn_retry = QPushButton("Reintentar")
        self._btn_retry.setFixedHeight(26)
        self._btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_retry.clicked.connect(lambda: self.refresh(force=True))
        eb_lay.addWidget(self._err_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        eb_lay.addWidget(self._lbl_err, 1)
        eb_lay.addWidget(self._btn_retry)
        self._err_banner.setVisible(False)
        root.addWidget(self._err_banner)

        # 3) 4 Tarjetas KPI
        kpi_grid = QGridLayout()
        self._kpi_grid = kpi_grid
        kpi_grid.setContentsMargins(0, 0, 0, 0)
        kpi_grid.setHorizontalSpacing(10)
        kpi_grid.setVerticalSpacing(8)

        self._card_total = _CcaKpiCard("TOTAL CALIBRACIONES", accent_key="total")
        self._card_pend = _CcaKpiCard("PENDIENTES REVISIÓN CCA", accent_key="amber", clickable=True)
        self._card_rev = _CcaKpiCard("REVISADAS / CONFIRMADAS", accent_key="green", clickable=True)
        self._card_proc = _CcaKpiCard("EN PROCESO / SIN FIRMAR", accent_key="blue")

        self._card_pend.clicked.connect(lambda: self._toggle_kpi_estado("pendientes"))
        self._card_rev.clicked.connect(lambda: self._toggle_kpi_estado("revisadas"))

        kpi_grid.addWidget(self._card_total, 0, 0)
        kpi_grid.addWidget(self._card_pend, 0, 1)
        kpi_grid.addWidget(self._card_rev, 0, 2)
        kpi_grid.addWidget(self._card_proc, 0, 3)
        for col_i in range(4):
            kpi_grid.setColumnStretch(col_i, 1)
        root.addLayout(kpi_grid)

        # 4) Toolbar de Filtros plana (sin doble encajonado)
        self._filter_bar = QFrame()
        self._filter_bar.setObjectName("cca_filter_bar")
        fb_lay = QVBoxLayout(self._filter_bar)
        fb_lay.setContentsMargins(12, 10, 12, 10)
        fb_lay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)

        # Period pills
        self._period_btns: dict[str, QPushButton] = {}
        for p_key, p_lbl in (("hoy", "Hoy"), ("semana", "Esta Semana"), ("mes", "Este Mes"), ("todo", "Todo")):
            btn = QPushButton(p_lbl)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=p_key: self._set_periodo(k))
            self._period_btns[p_key] = btn
            row1.addWidget(btn)

        sep_v = QFrame()
        sep_v.setFrameShape(QFrame.Shape.VLine)
        sep_v.setFixedWidth(1)
        sep_v.setFixedHeight(18)
        self._sep_filters = sep_v
        row1.addWidget(sep_v)

        # State CCA pills
        self._estado_cca_btns: dict[str, QPushButton] = {}
        for e_key, e_lbl in (("todos", "Todas"), ("pendientes", "Pendientes"), ("revisadas", "✓ Revisadas")):
            btn = QPushButton(e_lbl)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=e_key: self._set_estado_cca(k))
            self._estado_cca_btns[e_key] = btn
            row1.addWidget(btn)

        self._cmb_fecha_crit = QComboBox()
        self._cmb_fecha_crit.setFixedHeight(28)
        self._cmb_fecha_crit.addItem("Fecha: Servicio", "servicio")
        self._cmb_fecha_crit.addItem("Fecha: Conclusión / Firma", "firmado")
        self._cmb_fecha_crit.addItem("Fecha: Creación", "creacion")
        self._cmb_fecha_crit.currentIndexChanged.connect(self._on_filter_reset_and_load)
        row1.addWidget(self._cmb_fecha_crit)

        self._inp_search = QLineEdit()
        self._inp_search.setFixedHeight(28)
        self._inp_search.setClearButtonEnabled(True)
        self._inp_search.setPlaceholderText("Buscar folio, CCA, cliente, planta, técnico, marca, serie...")
        self._inp_search.textChanged.connect(lambda _t: self._search_timer.start())
        row1.addWidget(self._inp_search, 1)
        fb_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self._cmb_tecnico = QComboBox()
        self._cmb_tecnico.setFixedHeight(28)
        self._cmb_tecnico.addItem("Todos los Técnicos", "")
        self._cmb_tecnico.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_servicio = QComboBox()
        self._cmb_servicio.setFixedHeight(28)
        self._cmb_servicio.addItem("Todos los Servicios CCA", "")
        self._cmb_servicio.currentIndexChanged.connect(self._on_combo_changed)

        self._cmb_estatus_os = QComboBox()
        self._cmb_estatus_os.setFixedHeight(28)
        for lbl, val in (
            ("Todos los Estados OS", ""),
            ("Cerrado", "cerrado"),
            ("En Proceso", "proceso"),
            ("Pendiente Firma", "pendiente_firma"),
            ("Cancelada", "cancelada"),
        ):
            self._cmb_estatus_os.addItem(lbl, val)
        self._cmb_estatus_os.currentIndexChanged.connect(self._on_combo_changed)

        self._lbl_counter = QLabel("0 calibraciones")
        self._lbl_counter.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        row2.addWidget(self._cmb_tecnico, 1)
        row2.addWidget(self._cmb_servicio, 1)
        row2.addWidget(self._cmb_estatus_os, 1)
        row2.addWidget(self._lbl_counter, 0)
        fb_lay.addLayout(row2)
        root.addWidget(self._filter_bar)

        # 5) Tabla QTreeWidget (Calibraciones del Periodo)
        self._table_frame = QFrame()
        self._table_frame.setObjectName("cca_table_frame")
        tf_lay = QVBoxLayout(self._table_frame)
        tf_lay.setContentsMargins(0, 0, 0, 0)
        tf_lay.setSpacing(0)

        self._tree = QTreeWidget()
        self._tree.setObjectName("cca_tree")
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

        # Empty state overlay label
        self._lbl_empty = QLabel("No se encontraron órdenes ni lotes de calibración con los filtros actuales.")
        self._lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty.setVisible(False)
        self._lbl_empty.setMinimumHeight(90)
        tf_lay.addWidget(self._lbl_empty)

        root.addWidget(self._table_frame, 1)

        # 6) Barra de Paginación y Status
        bot = QHBoxLayout()
        bot.setSpacing(10)
        self._lbl_status = QLabel("Listo")
        bot.addWidget(self._lbl_status, 1)

        self._btn_prev = QPushButton("← Anterior")
        self._btn_prev.setFixedHeight(28)
        self._btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_prev.clicked.connect(lambda: self._go_page(self._page - 1))

        self._lbl_page = QLabel("Página 1 de 1")

        self._btn_next = QPushButton("Siguiente →")
        self._btn_next.setFixedHeight(28)
        self._btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_next.clicked.connect(lambda: self._go_page(self._page + 1))

        bot.addWidget(self._btn_prev)
        bot.addWidget(self._lbl_page)
        bot.addWidget(self._btn_next)
        root.addLayout(bot)

    # ── Filter & Navigation Callbacks ─────────────────────────────────────────

    def _current_filters(self) -> dict[str, Any]:
        return {
            "periodo": self._periodo,
            "campo_fecha": str(self._cmb_fecha_crit.currentData() or "servicio"),
            "tecnico": str(self._cmb_tecnico.currentData() or ""),
            "servicio": str(self._cmb_servicio.currentData() or ""),
            "estatus_os": str(self._cmb_estatus_os.currentData() or ""),
            "estado_cca": self._estado_cca,
            "es_entrenamiento": bool(self._es_entrenamiento),
            "q": self._inp_search.text().strip(),
            "page": int(self._page),
            "limit": int(self._limit),
        }

    def _cache_key(self, f: dict[str, Any]) -> str:
        return (
            f"{f['periodo']}|{f['campo_fecha']}|{f['tecnico']}|{f['servicio']}|"
            f"{f['estatus_os']}|{f['estado_cca']}|{f['es_entrenamiento']}|{f['q']}|{f['page']}"
        )

    def _set_periodo(self, periodo: str) -> None:
        if self._periodo == periodo:
            return
        self._periodo = periodo
        self._page = 1
        self._style_filter_pills()
        self.refresh()

    def _set_estado_cca(self, estado: str) -> None:
        if self._estado_cca == estado:
            return
        self._estado_cca = estado
        self._page = 1
        self._style_filter_pills()
        self.refresh()

    def _toggle_kpi_estado(self, target: str) -> None:
        next_state = "todos" if self._estado_cca == target else target
        self._set_estado_cca(next_state)

    def _set_entrenamiento(self, ent: bool) -> None:
        if self._es_entrenamiento == bool(ent):
            return
        self._es_entrenamiento = bool(ent)
        self._page = 1
        self._style_mode_switch()
        self.refresh(force=True)

    def _on_combo_changed(self, _idx: int) -> None:
        if self._populating_combos:
            return
        self._page = 1
        self.refresh()

    def _on_filter_reset_and_load(self) -> None:
        self._page = 1
        self.refresh()

    def _go_page(self, new_page: int) -> None:
        tot = max(1, int(self._paginacion.get("total_pages") or 1))
        clamped = max(1, min(tot, int(new_page)))
        if clamped != self._page:
            self._page = clamped
            self.refresh()

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        gkey = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        if gkey:
            self._expanded_groups.add(gkey)

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        gkey = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        if gkey:
            self._expanded_groups.discard(gkey)

    # ── Data Fetching (QThreadPool + SWR) ─────────────────────────────────────

    def refresh(self, force: bool = False) -> None:
        f = self._current_filters()
        ck = self._cache_key(f)
        cached = _CCA_SWR_CACHE.get(ck)
        if not force and cached is not None:
            ts, data = cached
            self._apply_payload(data, status_prefix="Caché actualizado")
            if (time.monotonic() - ts) < 6.0:
                return

        self._err_banner.setVisible(False)
        self._lbl_status.setText("Cargando calibraciones...")
        self._req_seq += 1
        req_id = self._req_seq
        worker = _FetchDashboardCcaWorker(req_id, f)
        self._active_workers.add(worker)

        def _done(rid: int, data: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            if rid != self._req_seq:
                return
            _CCA_SWR_CACHE[ck] = (time.monotonic(), data)
            self._apply_payload(data)

        def _err(rid: int, msg: str) -> None:
            self._active_workers.discard(worker)
            if rid != self._req_seq:
                return
            self._lbl_err.setText(f"No se pudo cargar Dashboard CCA: {msg}")
            self._err_banner.setVisible(True)
            self._lbl_status.setText("Error al cargar Dashboard CCA")

        worker.signals.finished.connect(_done)
        worker.signals.error.connect(_err)
        self._pool.start(worker)

    def set_payload_for_test(self, payload: dict[str, Any]) -> None:
        """Permite inyectar un payload determinista en pruebas PyQt6 Offscreen sin red."""
        self._apply_payload(payload, status_prefix="Prueba Offscreen")

    def _apply_payload(self, data: dict[str, Any], *, status_prefix: Optional[str] = None) -> None:
        self._err_banner.setVisible(False)
        self._resumen = dict(data.get("resumen") or {})
        self._paginacion = dict(data.get("paginacion") or {"page": 1, "limit": self._limit, "total_items": 0, "total_pages": 1})
        self._items = [dict(it) for it in (data.get("items") or [])]

        self._sync_combo_options(dict(data.get("filtros") or {}))
        n_ent = int(self._resumen.get("total_entrenamiento") or 0)
        if self._es_entrenamiento and n_ent == 0:
            n_ent = int(self._resumen.get("total_os_cca") or 0)
        self._btn_mode_ent.setText(f"Entrenamiento ({n_ent})")
        self._render_kpis()
        self._render_tree()

        tot_items = int(self._paginacion.get("total_items") or len(self._items))
        tot_pages = max(1, int(self._paginacion.get("total_pages") or 1))
        cur_page = max(1, int(self._paginacion.get("page") or 1))
        self._page = cur_page
        self._lbl_page.setText(f"Página {cur_page} de {tot_pages}")
        self._btn_prev.setEnabled(cur_page > 1)
        self._btn_next.setEnabled(cur_page < tot_pages)

        tot_os = int(self._resumen.get("total_os_cca") or 0)
        tot_grp = int(self._resumen.get("total_grupos") or tot_items)
        self._lbl_counter.setText(f"{tot_os} OS CCA · {tot_grp} grupo{'s' if tot_grp != 1 else ''}")
        prefix = status_prefix or "Actualizado"
        self._lbl_status.setText(f"{prefix} · Mostrando {len(self._items)} de {tot_items} registros CCA")

    def _sync_combo_options(self, filtros: dict[str, Any]) -> None:
        tecs = [str(x) for x in (filtros.get("tecnicos") or []) if str(x).strip()]
        srvs = [str(x) for x in (filtros.get("servicios") or []) if str(x).strip()]
        self._populating_combos = True
        try:
            cur_tec = str(self._cmb_tecnico.currentData() or "")
            self._cmb_tecnico.clear()
            self._cmb_tecnico.addItem("Todos los Técnicos", "")
            for t in tecs:
                self._cmb_tecnico.addItem(t, t)
            idx_t = self._cmb_tecnico.findData(cur_tec)
            self._cmb_tecnico.setCurrentIndex(idx_t if idx_t >= 0 else 0)

            cur_srv = str(self._cmb_servicio.currentData() or "")
            self._cmb_servicio.clear()
            self._cmb_servicio.addItem("Todos los Servicios CCA", "")
            for s in srvs:
                self._cmb_servicio.addItem(s, s)
            idx_s = self._cmb_servicio.findData(cur_srv)
            self._cmb_servicio.setCurrentIndex(idx_s if idx_s >= 0 else 0)
        finally:
            self._populating_combos = False

    def _apply_kpi_delta(self, delta_rev: int) -> None:
        if delta_rev == 0:
            return
        tot = int(self._resumen.get("total_os_cca") or 0)
        if tot <= 0:
            return
        rev = max(0, min(tot, int(self._resumen.get("revisadas_cca") or 0) + delta_rev))
        self._resumen["revisadas_cca"] = rev
        self._resumen["pendientes_revision_cca"] = max(0, tot - rev)
        self._resumen["porcentaje_revisadas"] = round((rev / tot) * 100.0, 1)
        self._render_kpis()

    def _recompute_kpis_from_items(self) -> None:
        """Recálculo inmediato local al pulsar check (optimistic UI)."""
        all_det = [d for g in self._items for d in (g.get("ordenes_detalle") or [])]
        if not all_det:
            return
        revisadas = sum(1 for d in all_det if d.get("cca_revisado"))
        total_vis = len(all_det)
        if int(self._paginacion.get("total_pages") or 1) == 1 and self._estado_cca == "todos":
            self._resumen["total_os_cca"] = total_vis
            self._resumen["revisadas_cca"] = revisadas
            self._resumen["pendientes_revision_cca"] = total_vis - revisadas
            self._resumen["porcentaje_revisadas"] = round((revisadas / total_vis) * 100.0, 1) if total_vis else 0.0
            self._render_kpis()

    def _render_kpis(self) -> None:
        tot_os = int(self._resumen.get("total_os_cca") or 0)
        tot_grp = int(self._resumen.get("total_grupos") or 0)
        pend = int(self._resumen.get("pendientes_revision_cca") or 0)
        rev = int(self._resumen.get("revisadas_cca") or 0)
        proc = int(self._resumen.get("en_proceso_sin_firmar") or 0)
        pct = float(self._resumen.get("porcentaje_revisadas") or 0.0)

        self._card_total.set_value(
            str(tot_os),
            f"{tot_grp} lote{'s' if tot_grp != 1 else ''} / individual{'es' if tot_grp != 1 else ''}",
            pct=100.0 if tot_os > 0 else 0.0,
        )
        self._card_pend.set_value(
            str(pend),
            "Clic para ver pendientes" if self._estado_cca != "pendientes" else "Filtro activo (clic para quitar)",
            pct=(pend / tot_os * 100.0) if tot_os > 0 else 0.0,
            badge="Al corriente" if pend == 0 and tot_os > 0 else "",
            active=(self._estado_cca == "pendientes"),
        )
        self._card_rev.set_value(
            str(rev),
            f"{pct:.1f}% confirmadas · Clic para filtrar",
            pct=pct,
            badge=f"{pct:.0f}%" if tot_os > 0 else "",
            active=(self._estado_cca == "revisadas"),
        )
        self._card_proc.set_value(
            str(proc),
            "En proceso / pendiente de firma",
            pct=(proc / tot_os * 100.0) if tot_os > 0 else 0.0,
        )

    # ── Tree Population & Interactive Widgets ─────────────────────────────────

    def _render_tree(self) -> None:
        self._tree.setUpdatesEnabled(False)
        try:
            self._tree.clear()
            has_items = len(self._items) > 0
            self._tree.setVisible(has_items)
            self._lbl_empty.setVisible(not has_items)

            dark = is_dark_mode()
            green_bg = QColor("#102A1E" if dark else "#ECFDF5")

            for grp in self._items:
                gkey = str(grp.get("grupo_key") or "")
                es_lote = bool(grp.get("es_lote"))
                det_list = [dict(d) for d in (grp.get("ordenes_detalle") or [])]
                if not det_list:
                    continue

                parent_item = QTreeWidgetItem(self._tree)
                parent_item.setData(0, Qt.ItemDataRole.UserRole, gkey)

                if es_lote:
                    cca_comp = bool(grp.get("cca_completo"))
                    h_row = 66
                    parent_item.setSizeHint(0, QSize(0, h_row))
                    if cca_comp:
                        for c_i in range(len(_HEADERS)):
                            parent_item.setBackground(c_i, QBrush(green_bg))

                    self._populate_group_widgets(parent_item, grp, det_list)

                    for det in det_list:
                        child_item = QTreeWidgetItem(parent_item)
                        child_item.setSizeHint(0, QSize(0, 58))
                        if det.get("cca_revisado"):
                            for c_i in range(len(_HEADERS)):
                                child_item.setBackground(c_i, QBrush(green_bg))
                        self._populate_child_widgets(child_item, det, grp)

                    if gkey in self._expanded_groups:
                        parent_item.setExpanded(True)
                else:
                    det = det_list[0]
                    parent_item.setSizeHint(0, QSize(0, 64))
                    if det.get("cca_revisado"):
                        for c_i in range(len(_HEADERS)):
                            parent_item.setBackground(c_i, QBrush(green_bg))
                    self._populate_standalone_widgets(parent_item, det, grp)
        finally:
            self._tree.setUpdatesEnabled(True)
            self._apply_column_widths()

    def _cell_container(self, min_h: int = 44) -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        w.setMinimumHeight(min_h)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(2)
        lay.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return w, lay

    def _make_pill(self, text: str, bg: str, fg: str, border: str = "transparent") -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {border};"
            f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
        )
        return lbl

    def _set_common_text_cells(
        self,
        item: QTreeWidgetItem,
        *,
        creado_lbl: str,
        firmado_lbl: str,
        delta_lbl: str,
        cliente: str,
        sucursal: str,
        tecnico: str,
        tipo_servicio: str,
        estatus_lbl: str,
        estatus_key: str,
        fecha_servicio_lbl: str = "",
        fecha_conclusion_lbl: str = "",
        fecha_servicio_ajustada: bool = False,
        tooltip_fecha: str = "",
    ) -> None:
        # FECHAS (Doble Fecha Metrológica)
        w_f, l_f = self._cell_container()
        serv_txt = fecha_servicio_lbl or creado_lbl or "—"
        if fecha_servicio_ajustada:
            serv_txt += " · Aj."
        l1 = QLabel(f"Servicio: {serv_txt}")
        l1.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; background: transparent;")
        conc_val = fecha_conclusion_lbl or firmado_lbl or "Sin firmar"
        conc_low = conc_val.strip().lower()
        if conc_val and conc_low not in ("sin firmar", "pendiente de firma", "pendiente"):
            f_col = PALETTE["sem_green_fg"]
            delta_txt = f" · {delta_lbl}" if (delta_lbl and delta_lbl != "Mismo día") else ""
            l2_txt = f"Conclusión: {conc_val}{delta_txt}"
        elif estatus_key == "pendiente_firma" or "pendiente" in conc_low:
            f_col = PALETTE["sem_amber_fg"]
            l2_txt = "• Pend. firma"
        else:
            f_col = PALETTE["text_tertiary"]
            l2_txt = "• Sin firmar"
        l2 = QLabel(l2_txt)
        l2.setStyleSheet(f"color: {f_col}; font-size: 11px; font-weight: 600; background: transparent;")
        l_f.addWidget(l1)
        l_f.addWidget(l2)
        if tooltip_fecha:
            w_f.setToolTip(tooltip_fecha)
        self._tree.setItemWidget(item, _COL_FECHAS, w_f)

        # CLIENTE (+ Planta combinada en modo COMPACT)
        w_c, l_c = self._cell_container()
        lc1 = QLabel(cliente or "Sin cliente")
        lc1.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600; background: transparent;")
        lc1.setWordWrap(False)
        l_c.addWidget(lc1)
        if self._is_compact and sucursal:
            lc2 = QLabel(sucursal)
            lc2.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; background: transparent;")
            l_c.addWidget(lc2)
        self._tree.setItemWidget(item, _COL_CLIENTE, w_c)

        # PLANTA / SUCURSAL
        w_p, l_p = self._cell_container()
        lp1 = QLabel(sucursal or "—")
        lp1.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px; background: transparent;")
        lp1.setWordWrap(True)
        l_p.addWidget(lp1)
        self._tree.setItemWidget(item, _COL_PLANTA, w_p)

        # TÉCNICO
        w_t, l_t = self._cell_container()
        lt1 = QLabel(tecnico or "Sin asignar")
        lt1.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 500; background: transparent;")
        lt1.setWordWrap(True)
        l_t.addWidget(lt1)
        self._tree.setItemWidget(item, _COL_TECNICO, w_t)

        # TIPO SERVICIO
        w_s, l_s = self._cell_container()
        srv_pill = self._make_pill(
            tipo_servicio or "Calibración",
            PALETTE["surface_muted"],
            PALETTE["text_primary"],
            PALETTE["border"],
        )
        l_s.addWidget(srv_pill)
        self._tree.setItemWidget(item, _COL_SERVICIO, w_s)

        # ESTATUS OS
        w_e, l_e = self._cell_container()
        if estatus_key == "cerrado":
            ep = self._make_pill(f"● {estatus_lbl}", PALETTE["sem_green_bg"], PALETTE["sem_green_fg"])
        elif estatus_key == "pendiente_firma":
            ep = self._make_pill(f"● {estatus_lbl}", PALETTE["sem_blue_bg"], PALETTE["sem_blue_fg"])
        elif estatus_key == "cancelada":
            ep = self._make_pill(f"● {estatus_lbl}", PALETTE["surface_muted"], PALETTE["sem_neutral_fg"])
        else:
            ep = self._make_pill(f"● {estatus_lbl}", PALETTE["sem_amber_bg"], PALETTE["sem_amber_fg"])
        l_e.addWidget(ep)
        self._tree.setItemWidget(item, _COL_ESTATUS, w_e)

    def _populate_group_widgets(
        self,
        item: QTreeWidgetItem,
        grp: dict[str, Any],
        det_list: list[dict[str, Any]],
    ) -> None:
        # FOLIO OS / CCA (Grupo)
        w_f, l_f = self._cell_container(54)
        top_r = QHBoxLayout()
        top_r.setContentsMargins(0, 0, 0, 0)
        top_r.setSpacing(6)
        lbl_fol = QLabel(str(grp.get("etiqueta_lote") or "LOTE"))
        lbl_fol.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12.5px; font-weight: 700; background: transparent;")
        top_r.addWidget(lbl_fol)
        top_r.addWidget(
            self._make_pill(
                str(grp.get("desglose_cca_label") or f"{len(det_list)} OS CCA"),
                PALETTE["sem_blue_bg"],
                PALETTE["sem_blue_fg"],
            )
        )
        top_r.addStretch(1)
        l_f.addLayout(top_r)

        ccas = [str(c) for c in (grp.get("numeros_cca") or []) if str(c).strip()]
        if ccas:
            cca_txt = " · ".join(ccas[:3]) + (f" (+{len(ccas) - 3})" if len(ccas) > 3 else "")
            cca_col = PALETTE["sem_blue_fg"]
        else:
            cca_txt = "Sin No. CCA capturado aún"
            cca_col = PALETTE["text_tertiary"]
        lbl_sub = QLabel(cca_txt)
        lbl_sub.setStyleSheet(f"color: {cca_col}; font-size: 11px; font-weight: 600; background: transparent;")
        l_f.addWidget(lbl_sub)
        self._tree.setItemWidget(item, _COL_FOLIO, w_f)

        self._set_common_text_cells(
            item,
            creado_lbl=str(grp.get("creado_label") or "—"),
            firmado_lbl=str(grp.get("firmado_label") or "Sin firmar"),
            delta_lbl=str(grp.get("delta_dias_label") or ""),
            cliente=str(grp.get("cliente") or "Sin cliente"),
            sucursal=str(grp.get("sucursal") or ""),
            tecnico=str(grp.get("tecnico") or "Sin asignar"),
            tipo_servicio=str(grp.get("tipo_servicio") or "Calibración"),
            estatus_lbl=str(grp.get("estatus") or "En Proceso"),
            estatus_key=str(grp.get("estatus_key") or "proceso"),
            fecha_servicio_lbl=str(grp.get("fecha_servicio_label") or ""),
            fecha_conclusion_lbl=str(grp.get("fecha_conclusion_label") or ""),
            fecha_servicio_ajustada=any(bool(d.get("fecha_servicio_ajustada_por")) for d in det_list),
            tooltip_fecha=str(grp.get("tooltip_doble_fecha") or ""),
        )

        # REVISIÓN CCA (Tri-state lote)
        w_r, l_r = self._cell_container(54)
        tot_n = int(grp.get("cca_total") or len(det_list))
        rev_n = int(grp.get("cca_revisadas_count") or 0)
        chk = _TriStateCcaCheckBox(
            f"✓ {rev_n}/{tot_n} Revisadas" if rev_n == tot_n else f"{rev_n}/{tot_n} revisadas"
        )
        chk.setCursor(Qt.CursorShape.PointingHandCursor)
        chk.setTristate(True)
        chk.blockSignals(True)
        if rev_n == tot_n and tot_n > 0:
            chk.setCheckState(Qt.CheckState.Checked)
        elif rev_n > 0:
            chk.setCheckState(Qt.CheckState.PartiallyChecked)
        else:
            chk.setCheckState(Qt.CheckState.Unchecked)
        chk.blockSignals(False)
        chk.setStyleSheet(
            f"QCheckBox {{ color: {PALETTE['sem_green_fg'] if rev_n == tot_n else PALETTE['text_primary']};"
            f" font-size: 12px; font-weight: 700; background: transparent; spacing: 7px; }}"
            f"QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px;"
            f" border: 1.5px solid {PALETTE['sem_green_accent'] if rev_n == tot_n else PALETTE['checkbox_border']};"
            f" background-color: {PALETTE['surface']}; }}"
            f"QCheckBox::indicator:checked {{ background-color: {PALETTE['sem_green_accent']};"
            f" border: 1.5px solid {PALETTE['sem_green_accent']}; }}"
            f"QCheckBox::indicator:indeterminate {{ background-color: {PALETTE['sem_amber_accent']};"
            f" border: 1.5px solid {PALETTE['sem_amber_accent']}; }}"
        )
        folios_lote = [str(d.get("folio") or "") for d in det_list if d.get("folio")]
        chk.stateChanged.connect(
            lambda st, c_ref=chk, fls=folios_lote, g_ref=grp, it=item: self._on_lote_check_toggled(
                c_ref, fls, st == Qt.CheckState.Checked.value, g_ref, it
            )
        )
        l_r.addWidget(chk)

        if grp.get("ultimo_revisado_at"):
            meta_txt = f"{_fmt_fecha_dt_corta(grp['ultimo_revisado_at'])} · {grp.get('ultimo_revisado_por') or ''}".strip(" ·")
            lbl_m = QLabel(meta_txt)
            lbl_m.setStyleSheet(f"color: {PALETTE['sem_green_fg']}; font-size: 10.5px; background: transparent;")
            l_r.addWidget(lbl_m)
        else:
            lbl_m = QLabel("Expande (▸) para revisar c/u")
            lbl_m.setStyleSheet(f"color: {PALETTE['text_tertiary']}; font-size: 10.5px; background: transparent;")
            l_r.addWidget(lbl_m)
        self._tree.setItemWidget(item, _COL_REV_CCA, w_r)

        # ACCIONES (Lote: menú PDFs + Nota lote)
        self._set_action_cell(item, is_batch=True, grp=grp, det=det_list[0])

    def _populate_child_widgets(
        self,
        item: QTreeWidgetItem,
        det: dict[str, Any],
        grp: dict[str, Any],
    ) -> None:
        self._populate_order_row_widgets(item, det, grp, is_child=True)

    def _populate_standalone_widgets(
        self,
        item: QTreeWidgetItem,
        det: dict[str, Any],
        grp: dict[str, Any],
    ) -> None:
        self._populate_order_row_widgets(item, det, grp, is_child=False)

    def _populate_order_row_widgets(
        self,
        item: QTreeWidgetItem,
        det: dict[str, Any],
        grp: dict[str, Any],
        *,
        is_child: bool,
    ) -> None:
        folio = str(det.get("folio") or "").strip()
        cca = str(det.get("numero_cca") or "").strip()

        w_f, l_f = self._cell_container(48)
        top_r = QHBoxLayout()
        top_r.setContentsMargins(0, 0, 0, 0)
        top_r.setSpacing(6)
        fol_lbl = QLabel(f"↳ {folio}" if is_child else folio)
        fol_lbl.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: {'12px' if is_child else '12.5px'};"
            f" font-weight: 700; background: transparent;"
        )
        top_r.addWidget(fol_lbl)

        if cca:
            top_r.addWidget(
                self._make_pill(cca, PALETTE["sem_blue_bg"], PALETTE["sem_blue_fg"])
            )
        else:
            top_r.addWidget(
                self._make_pill("Sin CCA", PALETTE["surface_muted"], PALETTE["sem_neutral_fg"])
            )
        if not is_child:
            mod = str(det.get("modalidad") or "Digital")
            m_bg = PALETTE["sem_chip_fisico_bg"] if "fís" in mod.lower() else PALETTE["sem_chip_digital_bg"]
            m_fg = PALETTE["sem_chip_fisico_fg"] if "fís" in mod.lower() else PALETTE["sem_chip_digital_fg"]
            top_r.addWidget(self._make_pill(mod, m_bg, m_fg))
        top_r.addStretch(1)
        l_f.addLayout(top_r)

        eq_parts = [p for p in (det.get("marca"), det.get("modelo")) if str(p or "").strip()]
        if str(det.get("serie") or "").strip():
            eq_parts.append(f"S/N: {det['serie']}")
        if str(det.get("id_equipo") or "").strip():
            eq_parts.append(f"ID: {det['id_equipo']}")
        sub_txt = " · ".join(eq_parts) if eq_parts else str(det.get("ubicacion") or "Instrumento por capturar")
        lbl_eq = QLabel(sub_txt)
        lbl_eq.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; background: transparent;")
        l_f.addWidget(lbl_eq)
        self._tree.setItemWidget(item, _COL_FOLIO, w_f)

        self._set_common_text_cells(
            item,
            creado_lbl=str(det.get("creado_label") or "—"),
            firmado_lbl=str(det.get("firmado_label") or "Sin firmar"),
            delta_lbl=str(det.get("delta_dias_label") or ""),
            cliente=str(det.get("cliente") or grp.get("cliente") or "Sin cliente"),
            sucursal=str(det.get("sucursal") or grp.get("sucursal") or ""),
            tecnico=str(det.get("tecnico") or grp.get("tecnico") or "Sin asignar"),
            tipo_servicio=str(det.get("tipo_servicio") or "Calibración"),
            estatus_lbl=str(det.get("estatus") or "En Proceso"),
            estatus_key=str(det.get("estatus_key") or "proceso"),
            fecha_servicio_lbl=str(det.get("fecha_servicio_label") or ""),
            fecha_conclusion_lbl=str(det.get("fecha_conclusion_label") or ""),
            fecha_servicio_ajustada=bool(det.get("fecha_servicio_ajustada_por")),
            tooltip_fecha=str(det.get("tooltip_doble_fecha") or ""),
        )

        # REVISIÓN CCA interactiva individual
        w_r, l_r = self._cell_container(48)
        rev = bool(det.get("cca_revisado"))
        chk = QCheckBox("Revisada" if rev else "Pendiente")
        chk.setCursor(Qt.CursorShape.PointingHandCursor)
        chk.blockSignals(True)
        chk.setChecked(rev)
        chk.blockSignals(False)
        chk.setStyleSheet(
            f"QCheckBox {{ color: {PALETTE['sem_green_fg'] if rev else PALETTE['text_primary']};"
            f" font-size: 12px; font-weight: {'700' if rev else '600'}; background: transparent; spacing: 7px; }}"
            f"QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px;"
            f" border: 1.5px solid {PALETTE['sem_green_accent'] if rev else PALETTE['checkbox_border']};"
            f" background-color: {PALETTE['surface']}; }}"
            f"QCheckBox::indicator:checked {{ background-color: {PALETTE['sem_green_accent']};"
            f" border: 1.5px solid {PALETTE['sem_green_accent']}; }}"
        )
        chk.toggled.connect(
            lambda checked, c_ref=chk, d_ref=det, g_ref=grp, it=item: self._on_folio_check_toggled(
                c_ref, d_ref, checked, g_ref, it
            )
        )
        l_r.addWidget(chk)

        if rev and det.get("cca_revisado_at"):
            rev_meta = f"{_fmt_fecha_dt_corta(det['cca_revisado_at'])} · {det.get('cca_revisado_por') or ''}".strip(" ·")
            lbl_m = QLabel(rev_meta)
            lbl_m.setStyleSheet(f"color: {PALETTE['sem_green_fg']}; font-size: 10.5px; background: transparent;")
            l_r.addWidget(lbl_m)
        elif det.get("cca_revisado_nota"):
            lbl_m = QLabel(f"Nota: {str(det['cca_revisado_nota'])[:28]}")
            lbl_m.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 10.5px; background: transparent;")
            l_r.addWidget(lbl_m)
        self._tree.setItemWidget(item, _COL_REV_CCA, w_r)

        self._set_action_cell(item, is_batch=False, grp=grp, det=det)

    def _set_action_cell(
        self,
        item: QTreeWidgetItem,
        *,
        is_batch: bool,
        grp: dict[str, Any],
        det: dict[str, Any],
    ) -> None:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn_pdf = QPushButton("PDF")
        btn_pdf.setFixedHeight(26)
        btn_pdf.setMinimumWidth(46)
        btn_pdf.setCursor(Qt.CursorShape.PointingHandCursor)

        if is_batch:
            det_list = grp.get("ordenes_detalle") or []
            any_pdf = any(bool(d.get("tiene_pdf")) for d in det_list)
            btn_pdf.setEnabled(any_pdf)
            btn_pdf.setToolTip("Seleccionar PDF de una OS del lote" if any_pdf else "Sin PDFs listos aún")
            btn_pdf.clicked.connect(lambda _=False, b=btn_pdf, ds=det_list: self._on_open_batch_pdf_menu(b, ds))
        else:
            has_pdf = bool(det.get("tiene_pdf"))
            folio = str(det.get("folio") or "")
            btn_pdf.setEnabled(has_pdf)
            btn_pdf.setToolTip(f"Abrir PDF de {folio}" if has_pdf else "PDF aún no disponible")
            btn_pdf.clicked.connect(lambda _=False, f=folio: self._open_pdf(f))

        btn_pdf.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 6px; padding: 0 8px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
            f"QPushButton:disabled {{ color: {PALETTE['text_tertiary']}; border-color: {PALETTE['border']}; }}"
        )

        has_nota = bool(grp.get("tiene_notas") if is_batch else str(det.get("cca_revisado_nota") or "").strip())
        btn_nota = QPushButton("Nota •" if has_nota else "Nota")
        btn_nota.setFixedHeight(26)
        btn_nota.setMinimumWidth(52)
        btn_nota.setCursor(Qt.CursorShape.PointingHandCursor)
        n_border = PALETTE["sem_blue_accent"] if has_nota else PALETTE["border_strong"]
        n_fg = PALETTE["sem_blue_fg"] if has_nota else PALETTE["text_primary"]
        btn_nota.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['surface']}; color: {n_fg};"
            f" border: 1px solid {n_border}; border-radius: 6px; padding: 0 8px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
        )
        if is_batch:
            btn_nota.clicked.connect(lambda _=False, g=grp: self._open_nota_lote_dialog(g))
        else:
            btn_nota.clicked.connect(lambda _=False, d=det, g=grp: self._open_nota_folio_dialog(d, g))

        lay.addWidget(btn_pdf)
        lay.addWidget(btn_nota)

        if _is_admin_cca():
            try:
                from ui.theme import OverflowMenuButton as _CcaOverflowBtn
            except Exception:
                _CcaOverflowBtn = None
            btn_more = _CcaOverflowBtn() if _CcaOverflowBtn else QPushButton("⋯")
            btn_more.setFixedSize(26, 26)
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            if not _CcaOverflowBtn:
                btn_more.setStyleSheet(
                    f"QPushButton {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
                    f" border: 1px solid {PALETTE['border_strong']}; border-radius: 6px; font-weight: 700; }}"
                    f"QPushButton:hover {{ background: {PALETTE['surface_hover']}; }}"
                )
            menu_more = QMenu(btn_more)
            if is_batch:
                det_list_m = grp.get("ordenes_detalle") or []
                sub_adj = menu_more.addMenu("📅 Ajustar Fecha de Servicio")
                for d_m in det_list_m:
                    fol_m = str(d_m.get("folio") or "").strip()
                    if not fol_m:
                        continue
                    act_f = sub_adj.addAction(fol_m)
                    act_f.triggered.connect(
                        lambda _=False, dm=d_m, gm=grp: self._abrir_ajustar_fecha_servicio_cca(dm, gm)
                    )
            else:
                act_adj = menu_more.addAction("📅 Ajustar Fecha de Servicio...")
                act_adj.triggered.connect(
                    lambda _=False, dm=det, gm=grp: self._abrir_ajustar_fecha_servicio_cca(dm, gm)
                )
            btn_more.setMenu(menu_more)
            lay.addWidget(btn_more)

        self._tree.setItemWidget(item, _COL_ACCIONES, w)

    def _abrir_ajustar_fecha_servicio_cca(self, det: dict[str, Any], grp: dict[str, Any]) -> None:
        if not _is_admin_cca():
            return
        folio = str(det.get("folio") or "").strip()
        if not folio:
            return
        from ui.dialogs.ajustar_fecha_servicio_dialog import AjustarFechaServicioDialog
        dlg = AjustarFechaServicioDialog(
            folio=folio,
            cliente=str(det.get("cliente") or grp.get("cliente") or ""),
            fecha_servicio_actual=str(det.get("fecha_servicio") or ""),
            fecha_conclusion=det.get("fecha_conclusion") or det.get("firmado_at"),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
            GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(folio)
        except Exception:
            pass
        _CCA_SWR_CACHE.clear()
        self.refresh(force=True)

    # ── Interactive Check & Nota Handlers ─────────────────────────────────────

    def _on_folio_check_toggled(
        self,
        chk: QCheckBox,
        det: dict[str, Any],
        checked: bool,
        grp: dict[str, Any],
        _item: QTreeWidgetItem,
    ) -> None:
        folio = str(det.get("folio") or "").strip()
        if not folio:
            return
        prev_rev = bool(det.get("cca_revisado"))
        prev_at = det.get("cca_revisado_at")
        prev_por = det.get("cca_revisado_por")
        now_lbl = now_mexico_naive().strftime("%Y-%m-%d %H:%M") if checked else None
        por_lbl = _reviewer_display_name() if checked else None

        # Actualización optimista inmediata en modelo
        det["cca_revisado"] = bool(checked)
        det["cca_revisado_at"] = now_lbl
        det["cca_revisado_por"] = por_lbl
        delta_k = (1 if checked else -1) if bool(checked) != prev_rev else 0
        self._sync_group_rollup(grp)
        self._apply_kpi_delta(delta_k)
        self._recompute_kpis_from_items()
        self._render_tree()

        chk.setEnabled(False)
        worker = _ToggleCcaCheckWorker(is_batch=False, folio=folio, revisado=checked)
        self._active_workers.add(worker)

        def _ok(res: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            det["cca_revisado"] = bool(res.get("cca_revisado", checked))
            det["cca_revisado_at"] = res.get("cca_revisado_at") or now_lbl
            det["cca_revisado_por"] = res.get("cca_revisado_por") or por_lbl
            self._sync_group_rollup(grp)
            _CCA_SWR_CACHE.clear()
            self._lbl_status.setText(
                f"{folio} marcada como {'Revisada' if det['cca_revisado'] else 'Pendiente'}."
            )
            self._recompute_kpis_from_items()
            self._render_tree()

        def _err(err: str) -> None:
            self._active_workers.discard(worker)
            det["cca_revisado"] = prev_rev
            det["cca_revisado_at"] = prev_at
            det["cca_revisado_por"] = prev_por
            self._sync_group_rollup(grp)
            self._apply_kpi_delta(-delta_k)
            self._recompute_kpis_from_items()
            self._render_tree()
            QMessageBox.warning(self, "Error en Revisión CCA", f"No se pudo guardar {folio}:\n{err}")

        worker.signals.finished.connect(_ok)
        worker.signals.error.connect(_err)
        self._pool.start(worker)

    def _on_lote_check_toggled(
        self,
        chk: _TriStateCcaCheckBox,
        folios: list[str],
        checked: bool,
        grp: dict[str, Any],
        _item: QTreeWidgetItem,
    ) -> None:
        if not folios:
            return
        det_list = grp.get("ordenes_detalle") or []
        prev_snapshot = [
            (bool(d.get("cca_revisado")), d.get("cca_revisado_at"), d.get("cca_revisado_por"))
            for d in det_list
        ]
        now_lbl = now_mexico_naive().strftime("%Y-%m-%d %H:%M") if checked else None
        por_lbl = _reviewer_display_name() if checked else None

        prev_rev_count = sum(1 for p_rev, _, _ in prev_snapshot if p_rev)
        new_rev_count = len(det_list) if checked else 0
        delta_k = new_rev_count - prev_rev_count

        for d in det_list:
            d["cca_revisado"] = bool(checked)
            d["cca_revisado_at"] = now_lbl
            d["cca_revisado_por"] = por_lbl
        self._sync_group_rollup(grp)
        self._apply_kpi_delta(delta_k)
        self._recompute_kpis_from_items()
        self._render_tree()

        chk.setEnabled(False)
        worker = _ToggleCcaCheckWorker(is_batch=True, folios=folios, revisado=checked)
        self._active_workers.add(worker)

        def _ok(res: dict[str, Any]) -> None:
            self._active_workers.discard(worker)
            srv_at = res.get("cca_revisado_at") or now_lbl
            srv_por = res.get("cca_revisado_por") or por_lbl
            for d in det_list:
                d["cca_revisado"] = bool(checked)
                d["cca_revisado_at"] = srv_at
                d["cca_revisado_por"] = srv_por
            self._sync_group_rollup(grp)
            _CCA_SWR_CACHE.clear()
            self._lbl_status.setText(
                f"Lote actualizado ({len(folios)} OS {'revisadas' if checked else 'pendientes'})."
            )
            self._recompute_kpis_from_items()
            self._render_tree()

        def _err(err: str) -> None:
            self._active_workers.discard(worker)
            for d, (p_rev, p_at, p_por) in zip(det_list, prev_snapshot):
                d["cca_revisado"] = p_rev
                d["cca_revisado_at"] = p_at
                d["cca_revisado_por"] = p_por
            self._sync_group_rollup(grp)
            self._apply_kpi_delta(-delta_k)
            self._recompute_kpis_from_items()
            self._render_tree()
            QMessageBox.warning(self, "Error en Revisión CCA por Lote", f"No se pudo guardar el lote:\n{err}")

        worker.signals.finished.connect(_ok)
        worker.signals.error.connect(_err)
        self._pool.start(worker)

    @staticmethod
    def _sync_group_rollup(grp: dict[str, Any]) -> None:
        det_list = grp.get("ordenes_detalle") or []
        tot = len(det_list)
        rev_list = [d for d in det_list if d.get("cca_revisado")]
        grp["cca_total"] = tot
        grp["cca_revisadas_count"] = len(rev_list)
        grp["cca_completo"] = tot > 0 and len(rev_list) == tot
        grp["tiene_notas"] = any(bool(str(d.get("cca_revisado_nota") or "").strip()) for d in det_list)
        if rev_list:
            last = rev_list[-1]
            grp["ultimo_revisado_at"] = last.get("cca_revisado_at")
            grp["ultimo_revisado_por"] = last.get("cca_revisado_por")
        else:
            grp["ultimo_revisado_at"] = None
            grp["ultimo_revisado_por"] = None

    def _open_nota_folio_dialog(self, det: dict[str, Any], grp: dict[str, Any]) -> None:
        folio = str(det.get("folio") or "").strip()
        if not folio:
            return
        cur_rev = bool(det.get("cca_revisado"))
        dlg = _NotaCcaDialog(
            titulo=f"Nota CCA · {folio}",
            nota_actual=str(det.get("cca_revisado_nota") or ""),
            mostrar_checkbox_marcar=not cur_rev,
            marcado_inicial=cur_rev,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        nota_txt = dlg.nota_text()
        target_rev = cur_rev if dlg.checked_state() is None else bool(dlg.checked_state())
        det["cca_revisado_nota"] = nota_txt
        det["cca_revisado"] = target_rev
        if target_rev and not det.get("cca_revisado_at"):
            det["cca_revisado_at"] = now_mexico_naive().strftime("%Y-%m-%d %H:%M")
            det["cca_revisado_por"] = _reviewer_display_name()
        self._sync_group_rollup(grp)
        self._render_tree()

        worker = _ToggleCcaCheckWorker(
            is_batch=False,
            folio=folio,
            revisado=target_rev,
            nota=nota_txt,
        )
        self._active_workers.add(worker)
        worker.signals.finished.connect(
            lambda _res: (self._active_workers.discard(worker), _CCA_SWR_CACHE.clear(), self._lbl_status.setText(f"Nota CCA guardada en {folio}."))
        )
        worker.signals.error.connect(
            lambda err: (self._active_workers.discard(worker), QMessageBox.warning(self, "Error guardando nota", err))
        )
        self._pool.start(worker)

    def _open_nota_lote_dialog(self, grp: dict[str, Any]) -> None:
        det_list = grp.get("ordenes_detalle") or []
        folios = [str(d.get("folio") or "") for d in det_list if d.get("folio")]
        if not folios:
            return
        cur_comp = bool(grp.get("cca_completo"))
        existing = next(
            (str(d.get("cca_revisado_nota") or "") for d in det_list if str(d.get("cca_revisado_nota") or "").strip()),
            "",
        )
        dlg = _NotaCcaDialog(
            titulo=f"Nota CCA Lote · {grp.get('etiqueta_lote') or ''}",
            nota_actual=existing,
            mostrar_checkbox_marcar=not cur_comp,
            marcado_inicial=cur_comp,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        nota_txt = dlg.nota_text()
        target_rev = cur_comp if dlg.checked_state() is None else bool(dlg.checked_state())
        for d in det_list:
            d["cca_revisado_nota"] = nota_txt
            d["cca_revisado"] = target_rev
            if target_rev and not d.get("cca_revisado_at"):
                d["cca_revisado_at"] = now_mexico_naive().strftime("%Y-%m-%d %H:%M")
                d["cca_revisado_por"] = _reviewer_display_name()
        self._sync_group_rollup(grp)
        self._render_tree()

        worker = _ToggleCcaCheckWorker(
            is_batch=True,
            folios=folios,
            revisado=target_rev,
            nota=nota_txt,
        )
        self._active_workers.add(worker)
        worker.signals.finished.connect(
            lambda _res: (self._active_workers.discard(worker), _CCA_SWR_CACHE.clear(), self._lbl_status.setText("Nota CCA guardada en el lote."))
        )
        worker.signals.error.connect(
            lambda err: (self._active_workers.discard(worker), QMessageBox.warning(self, "Error guardando nota", err))
        )
        self._pool.start(worker)

    # ── PDF Viewer Handlers ───────────────────────────────────────────────────

    def _on_open_batch_pdf_menu(self, anchor_btn: QPushButton, det_list: list[dict[str, Any]]) -> None:
        menu = QMenu(self)
        for d in det_list:
            fol = str(d.get("folio") or "")
            cca = str(d.get("numero_cca") or "").strip()
            lbl = f"{fol} · {cca}" if cca else fol
            act = menu.addAction(lbl)
            act.setEnabled(bool(d.get("tiene_pdf")))
            act.triggered.connect(lambda _=False, f=fol: self._open_pdf(f))
        menu.exec(anchor_btn.mapToGlobal(anchor_btn.rect().bottomLeft()))

    def _open_pdf(self, folio: str) -> None:
        clean = str(folio or "").strip()
        if not clean:
            return
        self._lbl_status.setText(f"Abriendo PDF {clean}...")
        worker = _FetchCcaPdfWorker(clean)
        self._active_workers.add(worker)

        def _ok(fol: str, pdf_bytes: bytes) -> None:
            self._active_workers.discard(worker)
            from services.folio_2027_service import sanitizar_folio_archivo
            fd, tmp_path = tempfile.mkstemp(prefix=f"PESA_CCA_{sanitizar_folio_archivo(fol)}_", suffix=".pdf")
            os.close(fd)
            with open(tmp_path, "wb") as fh:
                fh.write(pdf_bytes)
            QDesktopServices.openUrl(QUrl.fromLocalFile(tmp_path))
            self._lbl_status.setText(f"PDF {fol} abierto.")

        def _err(fol: str, msg: str) -> None:
            self._active_workers.discard(worker)
            self._lbl_status.setText("PDF no disponible")
            QMessageBox.information(self, f"PDF {fol}", f"No se pudo abrir el PDF de {fol}:\n{msg}")

        worker.signals.finished.connect(_ok)
        worker.signals.error.connect(_err)
        self._pool.start(worker)

    # ── Responsive & Theme ────────────────────────────────────────────────────

    def apply_responsive_profile(self, profile: str) -> None:
        compact = (profile == ResponsiveProfile.COMPACT)
        if compact != self._is_compact:
            self._is_compact = compact
            for c in (self._card_total, self._card_pend, self._card_rev, self._card_proc):
                c.set_compact(compact)
            pad_h = 12 if compact else 20
            pad_v = 12 if compact else 16
            self._root_lay.setContentsMargins(pad_h, pad_v, pad_h, 12)
            self._render_tree()
        else:
            self._apply_column_widths()

    def _apply_column_widths(self) -> None:
        if not hasattr(self, "_tree"):
            return
        self._tree.setColumnHidden(_COL_PLANTA, self._is_compact)
        hdr = self._tree.header()
        vp_w = int(self._tree.viewport().width() or 980)
        fixed_cols = {
            _COL_FECHAS: 186,
            _COL_SERVICIO: 145,
            _COL_ESTATUS: 110,
            _COL_REV_CCA: 170,
            _COL_ACCIONES: 148 if _is_admin_cca() else 116,
        }
        for col_i, w in fixed_cols.items():
            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Fixed)
            self._tree.setColumnWidth(col_i, w)

        flex_cols = [_COL_FOLIO, _COL_CLIENTE, _COL_TECNICO] if self._is_compact else [_COL_FOLIO, _COL_CLIENTE, _COL_PLANTA, _COL_TECNICO]
        fixed_sum = sum(fixed_cols.values())
        rem = max(420, vp_w - fixed_sum - 18)
        weights = (
            {_COL_FOLIO: 0.42, _COL_CLIENTE: 0.36, _COL_TECNICO: 0.22}
            if self._is_compact
            else {_COL_FOLIO: 0.30, _COL_CLIENTE: 0.26, _COL_PLANTA: 0.26, _COL_TECNICO: 0.18}
        )
        for col_i in flex_cols:
            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Interactive)
            self._tree.setColumnWidth(col_i, max(120, int(rem * weights[col_i])))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_column_widths()

    def apply_theme(self, is_dark: bool = False) -> None:
        self.setStyleSheet(f"QWidget#dashboard_cca_tab {{ background-color: {PALETTE['canvas']}; }}")
        self._lbl_title.setStyleSheet(
            f"color: {PALETTE['text_primary']}; font-size: 19px; font-weight: 700; letter-spacing: -0.3px; background: transparent;"
        )
        self._lbl_sub.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 12px; background: transparent;"
        )
        self._btn_refresh.setStyleSheet(
            f"QPushButton#cca_btn_refresh {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 8px; padding: 0 14px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton#cca_btn_refresh:hover {{ background-color: {PALETTE['surface_hover']}; }}"
        )
        self._err_banner.setStyleSheet(
            f"QFrame#cca_err_banner {{ background-color: {PALETTE['surface_muted']}; border: 1px solid {PALETTE['brand_accent']}; border-radius: 10px; }}"
        )
        self._err_dot.setStyleSheet(f"background-color: {PALETTE['brand_accent']}; border-radius: 3px;")
        self._lbl_err.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600; background: transparent;")
        self._btn_retry.setStyleSheet(
            f"QPushButton {{ background: {PALETTE['brand']}; color: #FFFFFF; border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 600; }}"
        )
        self._filter_bar.setStyleSheet(
            f"QFrame#cca_filter_bar {{ background-color: {PALETTE['surface']}; border: 1px solid {PALETTE['border']}; border-radius: 10px; }}"
        )
        self._table_frame.setStyleSheet(
            f"QFrame#cca_table_frame {{ background-color: {PALETTE['surface']}; border: 1px solid {PALETTE['border']}; border-radius: 10px; }}"
        )
        self._sep_filters.setStyleSheet(f"background-color: {PALETTE['border']};")
        self._inp_search.setStyleSheet(
            f"QLineEdit {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 12px; }}"
        )
        cmb_qss = (
            f"QComboBox {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 8px; font-size: 12px; }}"
        )
        for cmb in (self._cmb_fecha_crit, self._cmb_tecnico, self._cmb_servicio, self._cmb_estatus_os):
            cmb.setStyleSheet(cmb_qss)

        self._tree.setStyleSheet(
            f"QTreeWidget#cca_tree {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_primary']}; border: none; }}"
            f"QTreeWidget#cca_tree::item {{ border-bottom: 1px solid {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background-color: {PALETTE['surface_muted']}; color: {PALETTE['text_secondary']};"
            f" border: none; border-bottom: 1px solid {PALETTE['border']}; font-size: 11px; font-weight: 700; padding: 0 8px; }}"
        )
        self._lbl_counter.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px; font-weight: 600; background: transparent;")
        self._lbl_empty.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12.5px; background: transparent;")
        self._lbl_status.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11.5px; background: transparent;")
        self._lbl_page.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11.5px; font-weight: 600; background: transparent;")
        nav_btn_qss = (
            f"QPushButton {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {PALETTE['surface_hover']}; }}"
            f"QPushButton:disabled {{ color: {PALETTE['text_tertiary']}; border-color: {PALETTE['border']}; }}"
        )
        self._btn_prev.setStyleSheet(nav_btn_qss)
        self._btn_next.setStyleSheet(nav_btn_qss)

        for c in (self._card_total, self._card_pend, self._card_rev, self._card_proc):
            c.apply_theme(is_dark)
        self._style_mode_switch()
        self._style_filter_pills()
        self._render_tree()

    def _style_mode_switch(self) -> None:
        self._mode_switch_frame.setStyleSheet(
            f"QFrame#cca_mode_switch {{ background-color: {PALETTE['surface_muted']};"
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

    def _style_filter_pills(self) -> None:
        for k, btn in self._period_btns.items():
            active = (k == self._periodo)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['brand']}; color: #FFFFFF; border: none;"
                    f" border-radius: 7px; padding: 0 11px; font-size: 11.5px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_secondary']};"
                    f" border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 0 11px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
                )

        for k, btn in self._estado_cca_btns.items():
            active = (k == self._estado_cca)
            if active:
                bg = PALETTE["sem_green_accent"] if k == "revisadas" else (PALETTE["sem_amber_accent"] if k == "pendientes" else PALETTE["text_primary"])
                fg = PALETTE["surface"] if k == "todos" and not is_dark_mode() else ("#111827" if k == "todos" and is_dark_mode() else "#FFFFFF")
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {bg}; color: {fg}; border: none;"
                    f" border-radius: 7px; padding: 0 11px; font-size: 11.5px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_secondary']};"
                    f" border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 0 11px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {PALETTE['text_primary']}; }}"
                )


__all__ = ["DashboardCcaTab"]
