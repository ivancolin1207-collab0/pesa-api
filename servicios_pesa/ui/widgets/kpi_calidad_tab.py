# -*- coding: utf-8 -*-
"""Módulo exclusivo ADMIN: "KPI Revisión Formatos" (Auditoría Visual y Scorecard por Técnico).

Estética Apple/Linear 100% monocromática (Claro y Oscuro), cero fondos pastel:
  - 4 tarjetas KPI globales: PDFs del Periodo | Pendientes de Auditar | Calidad Global (% Bien) | PDFs con Fallas.
  - Scorecard clicable por técnico con barra de progreso monocromática fina en `% Calidad`.
  - Split inferior (45% Lista paginada <= 35 filas/pág | 55% Visor PDF integrado + Dictamen Admin).
  - Carga y renderizado 100% asíncronos en QThreadPool (cero freezes).
"""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QEvent, QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import session
from informe_ajuste_pdf import render_pdf_pages_to_qimages
from services.kpi_calidad_service import (
    CHIPS_FALLAS_SUGERIDAS,
    ESTATUS_BIEN,
    ESTATUS_CON_FALLAS,
    ESTATUS_PENDIENTE,
    KpiCalidadDesktopRepo,
    normalizar_estatus_auditoria,
    resolver_rango_periodo,
    validar_evaluacion_kpi,
)
from ui.theme import PALETTE, show_toast, theme_manager

logger = logging.getLogger("ui.kpi_calidad_tab")


def _auditoria_badge_meta(estatus: str) -> tuple[str, str]:
    est = normalizar_estatus_auditoria(estatus)
    if est == ESTATUS_BIEN:
        return ("Bien", PALETTE.get("dot_green", "#34C759"))
    if est == ESTATUS_CON_FALLAS:
        return ("Con Fallas", PALETTE.get("dot_red", "#C8102E"))
    return ("Pendiente", PALETTE.get("dot_neutral", "#8E8E93"))


class _KpiSignals(QObject):
    data_done = pyqtSignal(int, dict)
    data_err = pyqtSignal(int, str)
    pdf_done = pyqtSignal(int, str, bytes, list)
    pdf_err = pyqtSignal(int, str)


class _KpiLoadWorker(QRunnable):
    def __init__(
        self,
        seq: int,
        repo: KpiCalidadDesktopRepo,
        bridge: _KpiSignals,
        *,
        desde: str,
        hasta: str,
        tecnico: str,
        tipo: str,
        estatus_auditoria: str,
        q: str,
        page: int,
    ) -> None:
        super().__init__()
        self._seq = seq
        self._repo = repo
        self._bridge = bridge
        self._params = {
            "desde": desde,
            "hasta": hasta,
            "tecnico": tecnico,
            "tipo": tipo,
            "estatus_auditoria": estatus_auditoria,
            "q": q,
            "page": page,
            "limit": 35,
        }

    def run(self) -> None:
        try:
            res = self._repo.listar_documentos(**self._params)
            try:
                self._bridge.data_done.emit(self._seq, res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.data_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _KpiPdfWorker(QRunnable):
    def __init__(
        self,
        seq: int,
        repo: KpiCalidadDesktopRepo,
        bridge: _KpiSignals,
        origen: str,
        folio: str,
        scale: float,
    ) -> None:
        super().__init__()
        self._seq = seq
        self._repo = repo
        self._bridge = bridge
        self._origen = origen
        self._folio = folio
        self._scale = scale

    def run(self) -> None:
        try:
            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
            pdf_bytes = self._repo.obtener_pdf_bytes(self._origen, self._folio)
            key = GLOBAL_PDF_RENDER_CACHE.build_key(self._folio, pdf_bytes, self._scale)
            qimgs = GLOBAL_PDF_RENDER_CACHE.get(key)
            if qimgs is None:
                qimgs = render_pdf_pages_to_qimages(pdf_bytes, scale=self._scale)
                GLOBAL_PDF_RENDER_CACHE.put(key, qimgs)
            try:
                self._bridge.pdf_done.emit(self._seq, self._folio, pdf_bytes, qimgs)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.pdf_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class KpiCalidadTab(QWidget):
    """Módulo exclusivo Administrador para auditoría visual de PDFs y KPI Revisión Formatos por técnico."""

    def __init__(self, parent: Optional[QWidget] = None, repo: Optional[KpiCalidadDesktopRepo] = None) -> None:
        super().__init__(parent)
        from services.ui_perf import SwrCache
        self._swr = SwrCache(ttl_seconds=20.0)
        self._repo = repo or KpiCalidadDesktopRepo()
        self._periodo = "mes"
        self._current_page = 1
        self._total_pages = 1
        self._load_seq = 0
        self._pdf_seq = 0
        self._docs: List[Dict[str, Any]] = []
        self._por_tecnico: List[Dict[str, Any]] = []
        self._selected_doc: Optional[Dict[str, Any]] = None
        self._last_pdf_bytes: Optional[bytes] = None
        self._last_qimages: List[Any] = []
        self._preview_scale: float = 1.45
        self._fit_width: bool = True

        self._bridge = _KpiSignals(self)
        self._bridge.data_done.connect(self._on_data_done)
        self._bridge.data_err.connect(self._on_data_err)
        self._bridge.pdf_done.connect(self._on_pdf_done)
        self._bridge.pdf_err.connect(self._on_pdf_err)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._on_debounced_search)

        self._build_ui()
        theme_manager.subscribe(lambda _m: self._apply_theme())
        self._apply_theme()
        self.recargar_todo()

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        self._root_lay = root
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)

        # Cabecera
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel("KPI Revisión Formatos")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel(
            "Auditoría visual de PDFs emitidos (OS, RE, OSOCC, OSOB, OSOI, OSOCS, RMA, LP, LV e Informes de Ajuste) — exclusivo Administrador."
        )
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        hdr.addLayout(tcol, 1)

        seg_per = QFrame()
        seg_per.setProperty("segmented", True)
        sp_l = QHBoxLayout(seg_per)
        sp_l.setContentsMargins(2, 2, 2, 2)
        sp_l.setSpacing(3)
        self._grp_periodo = QButtonGroup(self)
        self._grp_periodo.setExclusive(True)
        for lbl_p, key_p in (("Hoy", "hoy"), ("Esta Semana", "semana"), ("Este Mes", "mes"), ("Todo", "todo")):
            b = QPushButton(lbl_p)
            b.setProperty("segmentBtn", True)
            b.setCheckable(True)
            b.setChecked(key_p == self._periodo)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, k=key_p: self._set_periodo(k))
            self._grp_periodo.addButton(b)
            sp_l.addWidget(b)
        hdr.addWidget(seg_per)

        self.btn_refresh = QPushButton("Actualizar")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.recargar_todo)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # 4 Tarjetas KPI Globales
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_cards: List[QFrame] = []
        self._kpi_card_lays: List[QVBoxLayout] = []
        self._kpi_vals: Dict[str, QLabel] = {}
        self._kpi_subs: Dict[str, QLabel] = {}
        for key_k, title_k, sub_k in (
            ("total", "PDFs DEL PERIODO", "Documentos reales (sin entrenamiento)"),
            ("pendientes", "PENDIENTES DE AUDITAR", "En cola de revisión"),
            ("calidad", "CALIDAD GLOBAL (% BIEN)", "Sobre PDFs ya auditados"),
            ("fallas", "PDFs CON FALLAS", "Requieren corrección"),
        ):
            card = QFrame()
            card.setProperty("card", True)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(2)
            lb_t = QLabel(title_k)
            lb_t.setProperty("role", "fieldLabel")
            lb_v = QLabel("0" if key_k != "calidad" else "0.0%")
            lb_v.setProperty("role", "kpiValue")
            lb_v.setStyleSheet("font-size: 22px; font-weight: 700; background: transparent; border: none;")
            lb_s = QLabel(sub_k)
            lb_s.setProperty("role", "muted")
            lb_s.setStyleSheet("font-size: 11px; background: transparent; border: none;")
            cl.addWidget(lb_t)
            cl.addWidget(lb_v)
            cl.addWidget(lb_s)
            kpi_row.addWidget(card, 1)
            self._kpi_cards.append(card)
            self._kpi_card_lays.append(cl)
            self._kpi_vals[key_k] = lb_v
            self._kpi_subs[key_k] = lb_s
        root.addLayout(kpi_row)

        # Medidor KPI por Técnico (clicable para filtrar)
        tec_card = QFrame()
        tec_card.setProperty("card", True)
        tc_l = QVBoxLayout(tec_card)
        tc_l.setContentsMargins(12, 8, 12, 8)
        tc_l.setSpacing(6)
        th = QHBoxLayout()
        lbl_sc = QLabel("Medidor KPI por Técnico (clic en un técnico para filtrar sus PDFs)")
        lbl_sc.setProperty("role", "subSectionTitle")
        th.addWidget(lbl_sc)
        th.addStretch()
        self.lbl_status = QLabel("Listo")
        self.lbl_status.setProperty("role", "muted")
        th.addWidget(self.lbl_status)
        tc_l.addLayout(th)

        self.tbl_tecnicos = QTableWidget(0, 6)
        self.tbl_tecnicos.setHorizontalHeaderLabels([
            "Técnico", "PDFs Emitidos", "Auditados", "Bien", "Con Fallas", "% Calidad",
        ])
        self.tbl_tecnicos.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_tecnicos.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_tecnicos.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_tecnicos.verticalHeader().setVisible(False)
        self.tbl_tecnicos.setShowGrid(False)
        self.tbl_tecnicos.verticalHeader().setDefaultSectionSize(32)
        self.tbl_tecnicos.setMaximumHeight(168)
        th_h = self.tbl_tecnicos.horizontalHeader()
        th_h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for ci in (1, 2, 3, 4):
            th_h.setSectionResizeMode(ci, QHeaderView.ResizeMode.ResizeToContents)
        th_h.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_tecnicos.setColumnWidth(5, 190)
        self.tbl_tecnicos.cellClicked.connect(self._on_tecnico_row_clicked)
        tc_l.addWidget(self.tbl_tecnicos)
        root.addWidget(tec_card)

        # Workspace Split inferior (45% Lista | 55% Visor PDF + Dictamen Admin)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._build_left_list_pane())
        self.splitter.addWidget(self._build_right_viewer_pane())
        self.splitter.setSizes([540, 660])
        root.addWidget(self.splitter, 1)

    def _build_left_list_pane(self) -> QFrame:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(8)

        # Filtros compactos
        f1 = QHBoxLayout()
        f1.setSpacing(6)
        self.cmb_tecnico = QComboBox()
        self.cmb_tecnico.addItem("Todos los técnicos", "")
        self.cmb_tecnico.currentIndexChanged.connect(self._on_filter_changed)
        f1.addWidget(self.cmb_tecnico, 1)

        self.cmb_tipo = QComboBox()
        for lbl_t, val_t in (
            ("Todos los tipos", ""),
            ("OS", "OS"),
            ("RE", "RE"),
            ("OSOCC", "OSOCC"),
            ("RMA", "RMA"),
            ("OSOB", "OSOB"),
            ("OSOI", "OSOI"),
            ("OSOCS", "OSOCS"),
            ("LP", "LP"),
            ("LV", "LV"),
            ("Informe Ajuste", "INFORME_AJUSTE"),
        ):
            self.cmb_tipo.addItem(lbl_t, val_t)
        self.cmb_tipo.currentIndexChanged.connect(self._on_filter_changed)
        f1.addWidget(self.cmb_tipo)

        self.cmb_auditoria = QComboBox()
        for lbl_a, val_a in (
            ("Pendientes", ESTATUS_PENDIENTE),
            ("Con Fallas", ESTATUS_CON_FALLAS),
            ("Bien", ESTATUS_BIEN),
            ("Todos", "TODOS"),
        ):
            self.cmb_auditoria.addItem(lbl_a, val_a)
        self.cmb_auditoria.setCurrentIndex(3)  # Todos por defecto para visibilidad inmediata
        self.cmb_auditoria.currentIndexChanged.connect(self._on_filter_changed)
        f1.addWidget(self.cmb_auditoria)
        lay.addLayout(f1)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar por folio, cliente, técnico o falla...")
        self.ed_buscar.textChanged.connect(self._on_search_changed)
        lay.addWidget(self.ed_buscar)

        self.tbl_docs = QTableWidget(0, 6)
        self.tbl_docs.setHorizontalHeaderLabels([
            "Folio", "Tipo", "Fecha", "Cliente", "Técnico", "Revisión",
        ])
        self.tbl_docs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_docs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_docs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_docs.verticalHeader().setVisible(False)
        self.tbl_docs.setShowGrid(False)
        self.tbl_docs.verticalHeader().setDefaultSectionSize(38)
        dh = self.tbl_docs.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_docs.setColumnWidth(5, 122)
        self.tbl_docs.itemSelectionChanged.connect(self._on_doc_selected)
        lay.addWidget(self.tbl_docs, 1)

        # Paginación <= 35 filas
        pbar = QHBoxLayout()
        pbar.setSpacing(8)
        self.lbl_page_summary = QLabel("0 PDFs")
        self.lbl_page_summary.setProperty("role", "muted")
        pbar.addWidget(self.lbl_page_summary)
        pbar.addStretch()
        self.btn_prev = QPushButton("← Anterior")
        self.btn_prev.setProperty("variant", "tableBtn")
        self.btn_prev.setFixedHeight(26)
        self.btn_prev.clicked.connect(self._on_prev_page)
        pbar.addWidget(self.btn_prev)
        self.lbl_page_info = QLabel("Página 1 de 1")
        self.lbl_page_info.setProperty("role", "muted")
        pbar.addWidget(self.lbl_page_info)
        self.btn_next = QPushButton("Siguiente →")
        self.btn_next.setProperty("variant", "tableBtn")
        self.btn_next.setFixedHeight(26)
        self.btn_next.clicked.connect(self._on_next_page)
        pbar.addWidget(self.btn_next)
        lay.addLayout(pbar)
        return card

    def _build_right_viewer_pane(self) -> QFrame:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Barra superior visor
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.lbl_doc_actual = QLabel("Selecciona un PDF de la lista")
        self.lbl_doc_actual.setProperty("role", "subSectionTitle")
        bar.addWidget(self.lbl_doc_actual, 1)

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setProperty("variant", "tableBtn")
        self.btn_zoom_out.setFixedHeight(26)
        self.btn_zoom_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_out.clicked.connect(lambda: self._cambiar_zoom(-0.2))
        bar.addWidget(self.btn_zoom_out)

        self.btn_zoom_100 = QPushButton("100%")
        self.btn_zoom_100.setProperty("variant", "tableBtn")
        self.btn_zoom_100.setFixedHeight(26)
        self.btn_zoom_100.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_100.clicked.connect(self._zoom_100)
        bar.addWidget(self.btn_zoom_100)

        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setProperty("variant", "tableBtn")
        self.btn_zoom_in.setFixedHeight(26)
        self.btn_zoom_in.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_in.clicked.connect(lambda: self._cambiar_zoom(0.2))
        bar.addWidget(self.btn_zoom_in)

        self.btn_zoom_fit = QPushButton("Ajustar ancho")
        self.btn_zoom_fit.setProperty("variant", "tableBtn")
        self.btn_zoom_fit.setFixedHeight(26)
        self.btn_zoom_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_fit.clicked.connect(self._zoom_ajustar_ancho)
        bar.addWidget(self.btn_zoom_fit)

        self.btn_abrir_ext = QPushButton("Abrir externo")
        self.btn_abrir_ext.setProperty("variant", "tableBtn")
        self.btn_abrir_ext.setFixedHeight(26)
        self.btn_abrir_ext.setEnabled(False)
        self.btn_abrir_ext.clicked.connect(self._abrir_pdf_externo)
        bar.addWidget(self.btn_abrir_ext)
        lay.addLayout(bar)

        # Área de visor PDF (PyMuPDF -> QImages)
        self.pdf_scroll = QScrollArea()
        self.pdf_scroll.setWidgetResizable(True)
        self.pdf_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.pdf_scroll.viewport().installEventFilter(self)
        self.pdf_scroll.setToolTip("Usa Ctrl + Rueda del ratón o los botones +/- para hacer zoom.")

        self.pdf_canvas = QWidget()
        self.pdf_canvas.setObjectName("kpi_pdf_canvas")
        self._pdf_pages_lay = QVBoxLayout(self.pdf_canvas)
        self._pdf_pages_lay.setContentsMargins(10, 10, 10, 14)
        self._pdf_pages_lay.setSpacing(12)
        self._pdf_pages_lay.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self.lbl_pdf_status = QLabel("Haz clic en un documento para visualizar su PDF aquí.")
        self.lbl_pdf_status.setProperty("role", "muted")
        self.lbl_pdf_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pdf_pages_lay.addWidget(self.lbl_pdf_status)

        self.pdf_scroll.setWidget(self.pdf_canvas)
        lay.addWidget(self.pdf_scroll, 1)

        # Panel de Validación Admin debajo del visor
        self.frm_eval = QFrame()
        self.frm_eval.setProperty("subCard", True)
        ev_l = QVBoxLayout(self.frm_eval)
        ev_l.setContentsMargins(10, 8, 10, 8)
        ev_l.setSpacing(6)

        self.lbl_audit_previa = QLabel("Sin auditoría previa.")
        self.lbl_audit_previa.setProperty("role", "muted")
        self.lbl_audit_previa.setWordWrap(True)
        ev_l.addWidget(self.lbl_audit_previa)

        self.lbl_lectura_tecnico = QLabel("")
        self.lbl_lectura_tecnico.setObjectName("kpi_lectura_tecnico")
        self.lbl_lectura_tecnico.setWordWrap(True)
        self.lbl_lectura_tecnico.setVisible(False)
        ev_l.addWidget(self.lbl_lectura_tecnico)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_marcar_bien = QPushButton("✓ PDF Bien")
        self.btn_marcar_bien.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_marcar_bien.setFixedHeight(32)
        self.btn_marcar_bien.setEnabled(False)
        self.btn_marcar_bien.clicked.connect(self._guardar_bien)
        act_row.addWidget(self.btn_marcar_bien)

        self.btn_marcar_fallas = QPushButton("✕ Marcar con Fallas")
        self.btn_marcar_fallas.setProperty("variant", "primary")
        self.btn_marcar_fallas.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_marcar_fallas.setFixedHeight(32)
        self.btn_marcar_fallas.setEnabled(False)
        self.btn_marcar_fallas.clicked.connect(self._mostrar_panel_fallas)
        act_row.addWidget(self.btn_marcar_fallas)
        act_row.addStretch()
        ev_l.addLayout(act_row)

        self.frm_falla_obs = QWidget()
        fo_l = QVBoxLayout(self.frm_falla_obs)
        fo_l.setContentsMargins(0, 4, 0, 0)
        fo_l.setSpacing(5)

        lbl_obs = QLabel("Observaciones: ¿Qué falló en este PDF? *")
        lbl_obs.setProperty("role", "fieldLabel")
        fo_l.addWidget(lbl_obs)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(4)
        for chip_txt in CHIPS_FALLAS_SUGERIDAS:
            bc = QPushButton(chip_txt)
            bc.setProperty("variant", "chip")
            bc.setFixedHeight(24)
            bc.setCursor(Qt.CursorShape.PointingHandCursor)
            bc.clicked.connect(lambda _c, txt=chip_txt: self._agregar_chip_falla(txt))
            chips_row.addWidget(bc)
        chips_row.addStretch()
        fo_l.addLayout(chips_row)

        self.ed_obs_falla = QTextEdit()
        self.ed_obs_falla.setPlaceholderText("Describe puntualmente qué dato, lectura, firma o formato falló...")
        self.ed_obs_falla.setFixedHeight(62)
        fo_l.addWidget(self.ed_obs_falla)

        save_row = QHBoxLayout()
        save_row.addStretch()
        self.btn_cancelar_falla = QPushButton("Cancelar")
        self.btn_cancelar_falla.setProperty("variant", "tableBtn")
        self.btn_cancelar_falla.setFixedHeight(28)
        self.btn_cancelar_falla.clicked.connect(lambda: self.frm_falla_obs.setVisible(False))
        save_row.addWidget(self.btn_cancelar_falla)

        self.btn_guardar_falla = QPushButton("Guardar Falla")
        self.btn_guardar_falla.setProperty("variant", "primary")
        self.btn_guardar_falla.setFixedHeight(28)
        self.btn_guardar_falla.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_guardar_falla.clicked.connect(self._guardar_con_fallas)
        save_row.addWidget(self.btn_guardar_falla)
        fo_l.addLayout(save_row)

        self.frm_falla_obs.setVisible(False)
        ev_l.addWidget(self.frm_falla_obs)
        lay.addWidget(self.frm_eval)
        return card

    def _apply_theme(self) -> None:
        is_dark = PALETTE["canvas"] == "#121214"
        canvas_bg = "#0E0E10" if is_dark else "#EAEAEF"
        if hasattr(self, "pdf_canvas"):
            self.pdf_canvas.setStyleSheet(f"QWidget#kpi_pdf_canvas {{ background-color: {canvas_bg}; }}")
        if hasattr(self, "_por_tecnico") and self._por_tecnico:
            self._render_tecnicos_table()
        if hasattr(self, "_docs") and self._docs:
            self._render_docs_table()

    # =========================================================================
    # Carga asíncrona y filtros
    # =========================================================================
    def _set_periodo(self, periodo: str) -> None:
        self._periodo = periodo
        self._current_page = 1
        self.recargar_todo()

    def _on_filter_changed(self, _idx: int = 0) -> None:
        self._current_page = 1
        self.recargar_todo()

    def _on_search_changed(self, _txt: str = "") -> None:
        self._current_page = 1
        self._search_timer.start()

    def _on_debounced_search(self) -> None:
        self._current_page = 1
        self.recargar_todo()

    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self.recargar_todo()

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self.recargar_todo()

    def on_tab_activated(self) -> None:
        if self._swr.is_stale():
            self.recargar_todo()

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._docs = []
        self._por_tecnico = []

    def recargar_todo(self) -> None:
        if getattr(session, "is_authenticated", False) and not session.has_role("admin"):
            self.lbl_status.setText("Acceso restringido: solo Administrador.")
            return
        self._swr.invalidate()
        self._load_seq += 1
        self.lbl_status.setText("Actualizando...")
        desde, hasta = resolver_rango_periodo(self._periodo)
        tec = self.cmb_tecnico.currentData() or ""
        tipo = self.cmb_tipo.currentData() or ""
        est = self.cmb_auditoria.currentData() or ""
        q = self.ed_buscar.text().strip()
        QThreadPool.globalInstance().start(
            _KpiLoadWorker(
                self._load_seq,
                self._repo,
                self._bridge,
                desde=desde,
                hasta=hasta,
                tecnico=tec,
                tipo=tipo,
                estatus_auditoria=est,
                q=q,
                page=self._current_page,
            )
        )

    def _on_data_done(self, seq: int, data: dict) -> None:
        if seq != self._load_seq:
            return
        res = data.get("resumen") or {}
        self._kpi_vals["total"].setText(str(res.get("total_pdfs", 0)))
        self._kpi_vals["pendientes"].setText(str(res.get("pendientes_auditar", 0)))
        self._kpi_vals["calidad"].setText(f"{float(res.get('porcentaje_calidad', 0.0)):.1f}%")
        self._kpi_subs["calidad"].setText(
            f"{res.get('aprobados_bien', 0)} bien de {res.get('auditados', 0)} auditados"
        )
        self._kpi_vals["fallas"].setText(str(res.get("con_fallas", 0)))

        # Combo técnicos (preservar selección)
        prev_tec = self.cmb_tecnico.currentData() or ""
        tecs_disp = res.get("tecnicos_disponibles") or [
            t.get("tecnico_nombre") for t in (res.get("por_tecnico") or []) if t.get("tecnico_nombre")
        ]
        self.cmb_tecnico.blockSignals(True)
        try:
            self.cmb_tecnico.clear()
            self.cmb_tecnico.addItem("Todos los técnicos", "")
            for tn in tecs_disp:
                self.cmb_tecnico.addItem(tn, tn)
            idx = self.cmb_tecnico.findData(prev_tec)
            self.cmb_tecnico.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cmb_tecnico.blockSignals(False)

        self._por_tecnico = res.get("por_tecnico") or []
        self._render_tecnicos_table()

        self._docs = data.get("items") or []
        self._current_page = int(data.get("page") or 1)
        self._total_pages = int(data.get("total_pages") or 1)
        total = int(data.get("total") or 0)
        self.lbl_page_summary.setText(f"{total} PDF(s)")
        self.lbl_page_info.setText(f"Página {self._current_page} de {self._total_pages}")
        self.btn_prev.setEnabled(self._current_page > 1)
        self.btn_next.setEnabled(self._current_page < self._total_pages)
        self._render_docs_table()
        self._swr.mark_fresh()
        self.lbl_status.setText("Actualizado")

    def _on_data_err(self, seq: int, msg: str) -> None:
        if seq != self._load_seq:
            return
        self.lbl_status.setText(f"Error: {msg}")

    def _render_tecnicos_table(self) -> None:
        self.tbl_tecnicos.setUpdatesEnabled(False)
        try:
            self.tbl_tecnicos.setRowCount(len(self._por_tecnico))
            for i, row in enumerate(self._por_tecnico):
                nom = str(row.get("tecnico_nombre") or "—")
                pct = float(row.get("porcentaje_calidad") or 0.0)
                aud = int(row.get("auditados") or 0)
                vals = (
                    nom,
                    str(row.get("total_pdfs") or 0),
                    str(aud),
                    str(row.get("bien") or 0),
                    str(row.get("con_fallas") or 0),
                )
                for c_i, val in enumerate(vals):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, nom)
                    if c_i > 0:
                        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    else:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                    self.tbl_tecnicos.setItem(i, c_i, it)

                bar_wrap = QWidget()
                bar_wrap.setStyleSheet("background: transparent; border: none;")
                bl = QHBoxLayout(bar_wrap)
                bl.setContentsMargins(8, 4, 8, 4)
                bl.setSpacing(8)
                pb = QProgressBar()
                pb.setRange(0, 100)
                pb.setValue(int(round(pct)) if aud > 0 else 0)
                pb.setTextVisible(False)
                pb.setFixedHeight(7)
                fill_col = PALETTE.get("text_primary", "#1D1D1F") if pct >= 85 or aud == 0 else PALETTE.get("brand_accent", "#C8102E")
                pb.setStyleSheet(
                    f"QProgressBar {{ background: {PALETTE.get('surface_elevated', '#E5E5EA')}; border: none; border-radius: 3px; }}"
                    f"QProgressBar::chunk {{ background: {fill_col}; border-radius: 3px; }}"
                )
                lbl_pct = QLabel(f"{pct:.1f}%" if aud > 0 else "—")
                lbl_pct.setFixedWidth(48)
                lbl_pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                lbl_pct.setStyleSheet(f"color: {PALETTE['text_primary']}; font-weight: 700; font-size: 11.5px; background: transparent;")
                bl.addWidget(pb, 1)
                bl.addWidget(lbl_pct)
                self.tbl_tecnicos.setCellWidget(i, 5, bar_wrap)
        finally:
            self.tbl_tecnicos.setUpdatesEnabled(True)

    def _on_tecnico_row_clicked(self, row: int, _col: int) -> None:
        it = self.tbl_tecnicos.item(row, 0)
        if not it:
            return
        tec_nom = str(it.data(Qt.ItemDataRole.UserRole) or "")
        cur_tec = self.cmb_tecnico.currentData() or ""
        target = "" if cur_tec == tec_nom else tec_nom
        idx = self.cmb_tecnico.findData(target)
        if idx >= 0:
            self.cmb_tecnico.setCurrentIndex(idx)

    def _render_docs_table(self) -> None:
        self.tbl_docs.setUpdatesEnabled(False)
        self.tbl_docs.blockSignals(True)
        try:
            self.tbl_docs.setRowCount(len(self._docs))
            for i, d in enumerate(self._docs):
                est_lbl, dot_hex = _auditoria_badge_meta(str(d.get("estatus_auditoria") or ESTATUS_PENDIENTE))
                vals = (
                    str(d.get("folio") or ""),
                    str(d.get("tipo_documento") or ""),
                    str(d.get("fecha_documento") or "")[:10],
                    str(d.get("cliente_nombre") or "—"),
                    str(d.get("tecnico_nombre") or "—"),
                )
                for c_i, val in enumerate(vals):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, d)
                    if c_i == 0:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                    self.tbl_docs.setItem(i, c_i, it)

                w_rev = QWidget()
                w_rev.setObjectName("kpi_rev_cell")
                w_rev.setStyleSheet("QWidget#kpi_rev_cell { background: transparent; border: none; }")
                rl = QHBoxLayout(w_rev)
                rl.setContentsMargins(6, 0, 6, 0)
                rl.setSpacing(6)
                dot = QLabel()
                dot.setFixedSize(7, 7)
                dot.setStyleSheet(f"background-color: {dot_hex}; border-radius: 3.5px; border: none;")
                lbl = QLabel(est_lbl)
                lbl.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 11.5px; font-weight: 600; background: transparent;")
                rl.addWidget(dot)
                rl.addWidget(lbl)
                rl.addStretch()
                self.tbl_docs.setCellWidget(i, 5, w_rev)
        finally:
            self.tbl_docs.blockSignals(False)
            self.tbl_docs.setUpdatesEnabled(True)

    # =========================================================================
    # Visor PDF y Evaluación Admin
    # =========================================================================
    def _on_doc_selected(self) -> None:
        sel = self.tbl_docs.selectedItems()
        if not sel:
            return
        d = sel[0].data(Qt.ItemDataRole.UserRole)
        if not isinstance(d, dict):
            return
        self._cargar_documento_en_visor(d)

    def _cargar_documento_en_visor(self, d: Dict[str, Any]) -> None:
        self._selected_doc = dict(d)
        folio = str(d.get("folio") or "")
        origen = str(d.get("origen") or "ORDEN")
        self.lbl_doc_actual.setText(f"{folio}  ·  {d.get('tipo_documento', '')}  ·  {d.get('tecnico_nombre', '')}")
        self.btn_marcar_bien.setEnabled(True)
        self.btn_marcar_fallas.setEnabled(True)
        self.btn_abrir_ext.setEnabled(False)
        self.frm_falla_obs.setVisible(False)
        self._sync_banner_auditoria_previa(d)

        self._pdf_seq += 1
        self._clear_pdf_pages()
        self.lbl_pdf_status.setText(f"Cargando PDF {folio}...")
        self.lbl_pdf_status.setVisible(True)
        QThreadPool.globalInstance().start(
            _KpiPdfWorker(self._pdf_seq, self._repo, self._bridge, origen, folio, max(1.2, self._preview_scale))
        )

    @staticmethod
    def _formatear_fecha_lectura(raw: Any) -> str:
        s = str(raw or "").strip()
        if not s:
            return ""
        clean = s.replace("T", " ")[:16]
        try:
            parts = clean[:10].split("-")
            if len(parts) == 3:
                hm = clean[11:16]
                return f"{parts[2]}/{parts[1]}/{parts[0]}" + (f" {hm}" if hm else "")
        except Exception:
            pass
        return clean

    def _sync_banner_auditoria_previa(self, d: Dict[str, Any]) -> None:
        est = normalizar_estatus_auditoria(d.get("estatus_auditoria"))
        por = str(d.get("auditado_por") or "").strip()
        f_at = str(d.get("auditado_at") or "").replace("T", " ")[:16]
        obs = str(d.get("observaciones_falla") or "").strip()
        if est == ESTATUS_BIEN:
            self.lbl_audit_previa.setText(f"Auditado como BIEN por {por or 'Admin'} ({f_at or '—'}).")
            self.lbl_lectura_tecnico.setVisible(False)
        elif est == ESTATUS_CON_FALLAS:
            self.lbl_audit_previa.setText(
                f"Marcado CON FALLAS por {por or 'Admin'} ({f_at or '—'}): {obs}"
            )
            self.ed_obs_falla.setPlainText(obs)
            leido = bool(d.get("leido_tecnico"))
            if leido:
                f_lec = self._formatear_fecha_lectura(d.get("leido_tecnico_at"))
                txt_lec = f"Visto por técnico (Enterado · {f_lec})" if f_lec else "Visto por técnico (Enterado)"
                col_lec = PALETTE.get("dot_green", "#34C759")
            else:
                txt_lec = "Pendiente de lectura por el técnico"
                col_lec = PALETTE.get("text_secondary", "#6E6E73")
            self.lbl_lectura_tecnico.setText(txt_lec)
            self.lbl_lectura_tecnico.setStyleSheet(
                f"color: {col_lec}; font-size: 11.5px; font-weight: 600; background: transparent; border: none;"
            )
            self.lbl_lectura_tecnico.setVisible(True)
        else:
            self.lbl_audit_previa.setText("Pendiente de auditoría visual.")
            self.ed_obs_falla.clear()
            self.lbl_lectura_tecnico.setVisible(False)

    def _clear_pdf_pages(self) -> None:
        for i in reversed(range(self._pdf_pages_lay.count())):
            item = self._pdf_pages_lay.itemAt(i)
            w = item.widget() if item else None
            if w is not None and w is not self.lbl_pdf_status:
                w.setParent(None)
                w.deleteLater()

    def _on_pdf_done(self, seq: int, _folio: str, pdf_bytes: bytes, qimages: list) -> None:
        if seq != self._pdf_seq:
            return
        self._last_pdf_bytes = pdf_bytes
        self._last_qimages = qimages or []
        self.btn_abrir_ext.setEnabled(bool(pdf_bytes))
        self.lbl_pdf_status.setVisible(False)
        self._render_pdf_pixmaps()

    def _on_pdf_err(self, seq: int, msg: str) -> None:
        if seq != self._pdf_seq:
            return
        self._last_pdf_bytes = None
        self._last_qimages = []
        self._clear_pdf_pages()
        self.lbl_pdf_status.setText(f"No se pudo renderizar el PDF: {msg}")
        self.lbl_pdf_status.setVisible(True)

    def _render_pdf_pixmaps(self) -> None:
        self._clear_pdf_pages()
        if not self._last_qimages:
            self.lbl_pdf_status.setText("PDF sin páginas visibles.")
            self.lbl_pdf_status.setVisible(True)
            return
        is_dark = PALETTE["canvas"] == "#121214"
        border_col = "#38383A" if is_dark else "#D2D2D7"
        vp_w = max(360, self.pdf_scroll.viewport().width() - 36)
        for qimg in self._last_qimages:
            pix = QPixmap.fromImage(qimg)
            if self._fit_width:
                pix = pix.scaledToWidth(vp_w, Qt.TransformationMode.SmoothTransformation)
            else:
                pix = pix.scaledToWidth(max(280, int(560 * self._preview_scale / 1.45)), Qt.TransformationMode.SmoothTransformation)
            sh = QLabel()
            sh.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sh.setStyleSheet(f"border: 1px solid {border_col}; background-color: transparent;")
            sh.setPixmap(pix)
            self._pdf_pages_lay.addWidget(sh, 0, Qt.AlignmentFlag.AlignHCenter)

    def _sync_zoom_label(self) -> None:
        if hasattr(self, "btn_zoom_100") and self.btn_zoom_100 is not None:
            if getattr(self, "_fit_width", True):
                self.btn_zoom_100.setText("100%")
            else:
                pct = max(40, int(round(self._preview_scale / 1.45 * 100)))
                self.btn_zoom_100.setText(f"{pct}%")

    def eventFilter(self, obj, event) -> bool:
        if (
            hasattr(self, "pdf_scroll")
            and self.pdf_scroll is not None
            and obj is self.pdf_scroll.viewport()
            and event.type() == QEvent.Type.Wheel
            and (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            delta = event.angleDelta().y()
            if delta != 0:
                if getattr(self, "_fit_width", True):
                    self._preview_scale = 1.45
                self._cambiar_zoom(0.15 if delta > 0 else -0.15)
            event.accept()
            return True
        return super().eventFilter(obj, event)

    def _cambiar_zoom(self, delta: float) -> None:
        self._fit_width = False
        self._preview_scale = max(0.65, min(3.2, self._preview_scale + delta))
        self._sync_zoom_label()
        self._render_pdf_pixmaps()

    def _zoom_100(self) -> None:
        self._fit_width = False
        self._preview_scale = 1.45
        self._sync_zoom_label()
        self._render_pdf_pixmaps()

    def _zoom_ajustar_ancho(self) -> None:
        self._fit_width = True
        self._sync_zoom_label()
        self._render_pdf_pixmaps()

    def _abrir_pdf_externo(self) -> None:
        if not self._last_pdf_bytes:
            return
        fol = (self._selected_doc or {}).get("folio") or "documento"
        from services.folio_2027_service import sanitizar_folio_archivo
        fd, path = tempfile.mkstemp(prefix=f"PESA_KPI_{sanitizar_folio_archivo(fol)}_", suffix=".pdf")
        os.close(fd)
        with open(path, "wb") as f:
            f.write(self._last_pdf_bytes)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _mostrar_panel_fallas(self) -> None:
        self.frm_falla_obs.setVisible(True)
        self.ed_obs_falla.setFocus()

    def _agregar_chip_falla(self, texto: str) -> None:
        cur = self.ed_obs_falla.toPlainText().strip()
        if texto.lower() in cur.lower():
            return
        nuevo = f"{cur}; {texto}" if cur else texto
        self.ed_obs_falla.setPlainText(nuevo)
        self.ed_obs_falla.setFocus()

    def _guardar_bien(self) -> None:
        self._ejecutar_evaluacion(ESTATUS_BIEN, "")

    def _guardar_con_fallas(self) -> None:
        obs = self.ed_obs_falla.toPlainText().strip()
        try:
            validar_evaluacion_kpi(ESTATUS_CON_FALLAS, obs)
        except ValueError as exc:
            QMessageBox.warning(self, "Observación obligatoria", str(exc))
            self.ed_obs_falla.setFocus()
            return
        self._ejecutar_evaluacion(ESTATUS_CON_FALLAS, obs)

    def _ejecutar_evaluacion(self, estatus: str, obs: str) -> None:
        if not self._selected_doc:
            return
        d = self._selected_doc
        admin_nom = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "Administrador")
        try:
            res = self._repo.evaluar_documento(
                origen=str(d.get("origen") or "ORDEN"),
                folio=str(d.get("folio") or ""),
                tipo_documento=str(d.get("tipo_documento") or ""),
                tecnico_id=d.get("tecnico_id"),
                tecnico_nombre=str(d.get("tecnico_nombre") or ""),
                cliente_nombre=str(d.get("cliente_nombre") or ""),
                fecha_documento=str(d.get("fecha_documento") or ""),
                estatus_auditoria=estatus,
                observaciones_falla=obs,
                auditado_por=admin_nom,
            )
            d["estatus_auditoria"] = estatus
            d["observaciones_falla"] = res.get("observaciones_falla", obs)
            d["auditado_por"] = res.get("auditado_por", admin_nom)
            d["auditado_at"] = res.get("auditado_at", "")
            d["leido_tecnico"] = False
            d["leido_tecnico_at"] = None
            self.frm_falla_obs.setVisible(False)
            self._sync_banner_auditoria_previa(d)
            show_toast(
                self,
                f"{d.get('folio')} calificado como {'Bien' if estatus == ESTATUS_BIEN else 'Con Fallas'}.",
                level="success" if estatus == ESTATUS_BIEN else "warning",
            )
            self.recargar_todo()
            if estatus == ESTATUS_BIEN:
                for nxt in self._docs:
                    if nxt.get("folio") != d.get("folio") and normalizar_estatus_auditoria(nxt.get("estatus_auditoria")) == ESTATUS_PENDIENTE:
                        self._cargar_documento_en_visor(nxt)
                        break
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"No se pudo guardar la auditoría:\n{exc}")

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens

        is_compact = (profile == ResponsiveProfile.COMPACT)
        tokens = get_density_tokens(profile)
        p = tokens["page_pad"]
        if hasattr(self, "_root_lay") and self._root_lay is not None:
            self._root_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._root_lay.setSpacing(6 if is_compact else 10)
        if hasattr(self, "lbl_sub") and self.lbl_sub is not None:
            self.lbl_sub.setVisible(not is_compact)
        for crd in getattr(self, "_kpi_cards", []):
            crd.setFixedHeight(66 if is_compact else 84)
        for cl in getattr(self, "_kpi_card_lays", []):
            cl.setContentsMargins(10 if is_compact else 14, 6 if is_compact else 10, 10 if is_compact else 14, 6 if is_compact else 10)
        if hasattr(self, "tbl_tecnicos") and self.tbl_tecnicos is not None:
            self.tbl_tecnicos.setMaximumHeight(112 if is_compact else 168)
        if hasattr(self, "splitter") and self.splitter is not None:
            self.splitter.setSizes([450, 710] if is_compact else [540, 660])
