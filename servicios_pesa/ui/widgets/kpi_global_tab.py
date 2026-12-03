# -*- coding: utf-8 -*-
"""
ui/widgets/kpi_global_tab.py — Módulo independiente "KPI Global" (Evaluación del Personal)
Migrado íntegramente desde ./AppKPIs a PostgreSQL/FastAPI y PyQt6 Apple/Linear.

Acceso estricto RBAC: ADMIN, LOGISTICA y RECEPCION.
Configuración de pesos/criterios/personal y eliminación: exclusivo ADMIN.
"""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QObject, QRectF, QRunnable, Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import puede_acceder_kpi_global, session
from services.kpi_global_service import (
    KpiGlobalDesktopRepo,
    ahora_mexico_naive,
    calcular_puntaje_desde_criterios,
    calcular_semaforo,
)
from services.ui_perf import SwrCache
from ui.theme import PALETTE, PrimaryButton, SecondaryButton, StatusBadge, show_toast, theme_manager

logger = logging.getLogger("ui.kpi_global_tab")


def _semaforo_dot_color(sem: str) -> str:
    s = str(sem or "").upper()
    if s == "VERDE":
        return PALETTE.get("dot_green", "#34C759")
    if s == "AMARILLO":
        return PALETTE.get("dot_amber", "#FF9500")
    return PALETTE.get("dot_red", "#C8102E")


def _semaforo_label(sem: str) -> str:
    s = str(sem or "").upper()
    if s == "VERDE":
        return "Verde"
    if s == "AMARILLO":
        return "Amarillo"
    if s == "SIN_DATOS":
        return "Sin datos"
    return "Rojo"


def _parse_periodo(txt: str) -> tuple[Optional[int], Optional[int]]:
    raw = str(txt or "").strip()
    if not raw or raw.lower().startswith("todos"):
        return None, None
    parts = raw.split("-")
    if len(parts) != 2:
        return None, None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None, None


class KpiRingGauge(QWidget):
    """Anillo de progreso vectorial QPainter (cero Matplotlib) compatible con Light/Dark."""

    def __init__(self, size: int = 126, parent=None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._score: float = 100.0
        self._subtitle: str = "Puntaje"
        self._ring_color: Optional[str] = None
        self.setFixedSize(size, size)

    def set_value(self, score: float, subtitle: str = "Puntaje", semaforo: Optional[str] = None) -> None:
        self._score = max(0.0, min(100.0, float(score or 0.0)))
        self._subtitle = str(subtitle or "Puntaje")
        if semaforo:
            self._ring_color = _semaforo_dot_color(semaforo)
        else:
            self._ring_color = _semaforo_dot_color(calcular_semaforo(self._score))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w = float(self.width())
            h = float(self.height())
            side = min(w, h)
            pad = 12.0
            rect = QRectF((w - side) / 2.0 + pad, (h - side) / 2.0 + pad, side - 2.0 * pad, side - 2.0 * pad)

            track_col = QColor(PALETTE.get("border", "#E5E5EA"))
            pen_track = QPen(track_col, 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen_track)
            p.drawArc(rect, 0, int(360 * 16))

            prog_hex = self._ring_color or _semaforo_dot_color(calcular_semaforo(self._score))
            pen_prog = QPen(QColor(prog_hex), 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen_prog)
            span = -int(round((self._score / 100.0) * 360.0 * 16.0))
            p.drawArc(rect, int(90 * 16), span)

            p.setPen(QColor(PALETTE.get("text_primary", "#1D1D1F")))
            f_val = QFont("Segoe UI", 17, QFont.Weight.Bold)
            p.setFont(f_val)
            p.drawText(QRectF(0.0, h * 0.25, w, h * 0.34), Qt.AlignmentFlag.AlignCenter, f"{self._score:.1f}%")

            p.setPen(QColor(PALETTE.get("text_secondary", "#6E6E73")))
            f_sub = QFont("Segoe UI", 9, QFont.Weight.Medium)
            p.setFont(f_sub)
            p.drawText(QRectF(8.0, h * 0.56, w - 16.0, h * 0.24), Qt.AlignmentFlag.AlignCenter, self._subtitle)
        finally:
            p.end()


class _KpiGlobalSignals(QObject):
    data_done = pyqtSignal(int, dict)
    data_err = pyqtSignal(int, str)
    export_done = pyqtSignal(str, bytes)
    export_err = pyqtSignal(str)


class _KpiGlobalLoadWorker(QRunnable):
    def __init__(
        self,
        seq: int,
        repo: KpiGlobalDesktopRepo,
        bridge: _KpiGlobalSignals,
        *,
        anio: Optional[int],
        mes: Optional[int],
        area_id: Optional[int],
        q: str,
        page: int,
        need_config: bool,
    ) -> None:
        super().__init__()
        self._seq = seq
        self._repo = repo
        self._bridge = bridge
        self._params = {
            "anio": anio,
            "mes": mes,
            "area_id": area_id,
            "q": q,
            "page": page,
            "need_config": need_config,
        }

    def run(self) -> None:
        try:
            config = self._repo.obtener_config() if self._params["need_config"] else None
            resumen = self._repo.obtener_resumen(
                anio=self._params["anio"],
                mes=self._params["mes"],
                area_id=self._params["area_id"],
                q=self._params["q"],
            )
            evals = self._repo.listar_evaluaciones(
                anio=self._params["anio"],
                mes=self._params["mes"],
                area_id=self._params["area_id"],
                q=self._params["q"],
                page=self._params["page"],
                limit=35,
            )
            payload = {"config": config, "resumen": resumen, "evaluaciones": evals}
            try:
                self._bridge.data_done.emit(self._seq, payload)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.data_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _KpiGlobalExportWorker(QRunnable):
    def __init__(
        self,
        fmt: str,
        repo: KpiGlobalDesktopRepo,
        bridge: _KpiGlobalSignals,
        *,
        anio: Optional[int],
        mes: Optional[int],
        area_id: Optional[int],
    ) -> None:
        super().__init__()
        self._fmt = fmt
        self._repo = repo
        self._bridge = bridge
        self._anio = anio
        self._mes = mes
        self._area_id = area_id

    def run(self) -> None:
        try:
            if self._fmt == "pdf":
                raw = self._repo.descargar_pdf_bytes(anio=self._anio, mes=self._mes, area_id=self._area_id)
            else:
                raw = self._repo.descargar_excel_bytes(anio=self._anio, mes=self._mes, area_id=self._area_id)
            try:
                self._bridge.export_done.emit(self._fmt, raw)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.export_err.emit(str(exc))
            except RuntimeError:
                pass


class KpiGlobalTab(QWidget):
    """Módulo independiente KPI Global (ADMIN, LOGISTICA y RECEPCION)."""

    def __init__(self, parent=None, repo: Optional[KpiGlobalDesktopRepo] = None, auto_load: bool = True) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._swr = SwrCache(ttl_seconds=20.0)
        self._repo = repo or KpiGlobalDesktopRepo()
        self._load_seq = 0
        self._current_page = 1
        self._total_pages = 1
        self._editing_eval_id: Optional[int] = None

        self._config: Dict[str, Any] = {"areas": [], "personal": [], "kpis": [], "periodos_disponibles": []}
        self._resumen: Dict[str, Any] = {}
        self._evaluaciones: List[Dict[str, Any]] = []
        self._cap_checks: List[tuple[int, str, float, QCheckBox]] = []
        self._cfg_weight_inputs: Dict[int, tuple[QDoubleSpinBox, QDoubleSpinBox, QDoubleSpinBox]] = {}

        self._bridge = _KpiGlobalSignals(self)
        self._bridge.data_done.connect(self._on_data_done)
        self._bridge.data_err.connect(self._on_data_err)
        self._bridge.export_done.connect(self._on_export_done)
        self._bridge.export_err.connect(self._on_export_err)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._on_debounced_search)

        self._build_ui()
        theme_manager.subscribe(self._on_theme_changed)
        self._apply_theme()
        self._sync_role_permissions()
        if auto_load:
            self.recargar_todo(force_config=True)

    def _is_admin(self) -> bool:
        if getattr(session, "is_authenticated", False):
            return bool(session.has_role("admin"))
        return bool((self._config.get("permisos") or {}).get("puede_configurar", False))

    def _is_authorized(self) -> bool:
        if not getattr(session, "is_authenticated", False):
            return True
        return puede_acceder_kpi_global({"roles": list(session.roles), "role": session.role})

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)

        # Cabecera
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel("KPI Global")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel("Evaluación ponderada del desempeño del personal — Admin, Logística y Recepción.")
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        hdr.addLayout(tcol, 1)

        self.cmb_periodo = QComboBox()
        self.cmb_periodo.setMinimumWidth(122)
        self.cmb_periodo.addItem("Todos", "")
        self.cmb_periodo.currentIndexChanged.connect(self._on_filter_changed)
        hdr.addWidget(self.cmb_periodo)

        self.cmb_area = QComboBox()
        self.cmb_area.setMinimumWidth(140)
        self.cmb_area.addItem("Todas las áreas", None)
        self.cmb_area.currentIndexChanged.connect(self._on_filter_changed)
        hdr.addWidget(self.cmb_area)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar colaborador, folio u observación...")
        self.ed_buscar.setMinimumWidth(210)
        self.ed_buscar.textChanged.connect(self._on_search_changed)
        hdr.addWidget(self.ed_buscar)

        self.btn_refresh = SecondaryButton("Actualizar")
        self.btn_refresh.clicked.connect(lambda: self.recargar_todo(force_config=True))
        hdr.addWidget(self.btn_refresh)

        self.btn_pdf = SecondaryButton("Exportar PDF")
        self.btn_pdf.clicked.connect(lambda: self._exportar("pdf"))
        hdr.addWidget(self.btn_pdf)

        self.btn_excel = SecondaryButton("Exportar Excel")
        self.btn_excel.clicked.connect(lambda: self._exportar("excel"))
        hdr.addWidget(self.btn_excel)

        self.btn_nueva_eval = PrimaryButton("+ Nueva Evaluación")
        self.btn_nueva_eval.clicked.connect(self._ir_a_nueva_evaluacion)
        hdr.addWidget(self.btn_nueva_eval)

        root.addLayout(hdr)

        # 4 Tarjetas KPI ejecutivas
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_vals: Dict[str, QLabel] = {}
        self._kpi_subs: Dict[str, QLabel] = {}
        for key_k, title_k, def_val, def_sub in (
            ("promedio", "PROMEDIO DEL EQUIPO", "0.00%", "Evaluación ponderada del periodo"),
            ("lider", "MEJOR DESEMPEÑO", "—", "Líder del periodo"),
            ("personal", "PERSONAL EVALUADO", "0 / 0", "Colaboradores activos"),
            ("semaforo", "SEMÁFORO GLOBAL", "0V · 0A · 0R", "Verde ≥90% · Amarillo ≥75%"),
        ):
            card = QFrame()
            card.setProperty("card", True)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(2)
            lb_t = QLabel(title_k)
            lb_t.setProperty("role", "fieldLabel")
            lb_v = QLabel(def_val)
            lb_v.setStyleSheet("font-size: 19px; font-weight: 700; background: transparent; border: none;")
            lb_s = QLabel(def_sub)
            lb_s.setProperty("role", "muted")
            lb_s.setStyleSheet("font-size: 11px; background: transparent; border: none;")
            cl.addWidget(lb_t)
            cl.addWidget(lb_v)
            cl.addWidget(lb_s)
            kpi_row.addWidget(card, 1)
            self._kpi_vals[key_k] = lb_v
            self._kpi_subs[key_k] = lb_s
        root.addLayout(kpi_row)

        # Sub-pestañas principales
        self.subtabs = QTabWidget()
        self.subtabs.addTab(self._build_tab_tablero(), "Tablero y Ranking")
        self.subtabs.addTab(self._build_tab_captura(), "Evaluar Personal")
        self.subtabs.addTab(self._build_tab_historial(), "Historial de Evaluaciones")
        self.tab_config_widget = self._build_tab_config()
        self.subtabs.addTab(self.tab_config_widget, "Configuración y Personal")
        root.addWidget(self.subtabs, 1)

        self.lbl_status = QLabel("Listo")
        self.lbl_status.setProperty("role", "muted")
        root.addWidget(self.lbl_status)

    def _build_tab_tablero(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(8)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)

        # Izquierda: Tabla Ranking
        left = QFrame()
        left.setProperty("card", True)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 10, 12, 10)
        ll.setSpacing(6)
        lbl_rk = QLabel("Clasificación de Colaboradores")
        lbl_rk.setProperty("role", "subSectionTitle")
        ll.addWidget(lbl_rk)

        self.tbl_ranking = QTableWidget(0, 7)
        self.tbl_ranking.setHorizontalHeaderLabels([
            "#", "Colaborador", "Puesto", "Calificación", "Progreso", "Semáforo", "% Calidad PDF",
        ])
        self.tbl_ranking.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_ranking.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_ranking.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_ranking.verticalHeader().setVisible(False)
        self.tbl_ranking.verticalHeader().setDefaultSectionSize(34)
        self.tbl_ranking.setShowGrid(False)
        hdr = self.tbl_ranking.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(4, 120)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_ranking.cellClicked.connect(self._on_ranking_clicked)
        ll.addWidget(self.tbl_ranking, 1)
        split.addWidget(left)

        # Derecha: Ficha del Colaborador + Desglose KPI + Faltas Frecuentes
        right = QFrame()
        right.setProperty("card", True)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(10)

        top_ficha = QHBoxLayout()
        self.ring_persona = KpiRingGauge(124)
        top_ficha.addWidget(self.ring_persona)
        meta_col = QVBoxLayout()
        meta_col.setSpacing(4)
        self.lbl_det_nombre = QLabel("Selecciona un colaborador")
        self.lbl_det_nombre.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent; border: none;")
        self.lbl_det_sub = QLabel("Haz clic en la tabla para inspeccionar su desglose por KPI.")
        self.lbl_det_sub.setProperty("role", "muted")
        self.lbl_det_sub.setWordWrap(True)
        self.lbl_det_pdf = QLabel("% Calidad PDF (Revisión Formatos): —")
        self.lbl_det_pdf.setProperty("role", "muted")
        meta_col.addWidget(self.lbl_det_nombre)
        meta_col.addWidget(self.lbl_det_sub)
        meta_col.addWidget(self.lbl_det_pdf)
        meta_col.addStretch()
        top_ficha.addLayout(meta_col, 1)
        rl.addLayout(top_ficha)

        lbl_dk = QLabel("Desglose por KPI")
        lbl_dk.setProperty("role", "subSectionTitle")
        rl.addWidget(lbl_dk)

        self.tbl_desglose_kpi = QTableWidget(0, 5)
        self.tbl_desglose_kpi.setHorizontalHeaderLabels(["KPI", "Peso", "Evals.", "Promedio", "Estado"])
        self.tbl_desglose_kpi.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_desglose_kpi.verticalHeader().setVisible(False)
        self.tbl_desglose_kpi.verticalHeader().setDefaultSectionSize(30)
        self.tbl_desglose_kpi.setMaximumHeight(168)
        dh = self.tbl_desglose_kpi.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for ci in (1, 2, 3, 4):
            dh.setSectionResizeMode(ci, QHeaderView.ResizeMode.ResizeToContents)
        rl.addWidget(self.tbl_desglose_kpi)

        lbl_fl = QLabel("Incidencias / Faltas Más Frecuentes del Periodo")
        lbl_fl.setProperty("role", "subSectionTitle")
        rl.addWidget(lbl_fl)
        self.tbl_faltas_freq = QTableWidget(0, 3)
        self.tbl_faltas_freq.setHorizontalHeaderLabels(["Criterio", "Veces", "Descuento"])
        self.tbl_faltas_freq.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_faltas_freq.verticalHeader().setVisible(False)
        self.tbl_faltas_freq.verticalHeader().setDefaultSectionSize(28)
        fh = self.tbl_faltas_freq.horizontalHeader()
        fh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        fh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        fh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rl.addWidget(self.tbl_faltas_freq, 1)

        split.addWidget(right)
        split.setSizes([640, 440])
        lay.addWidget(split, 1)
        return w

    def _build_tab_captura(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(12)

        # Formulario izquierda
        form_card = QFrame()
        form_card.setProperty("card", True)
        fl = QVBoxLayout(form_card)
        fl.setContentsMargins(16, 14, 16, 14)
        fl.setSpacing(10)

        hdr_f = QHBoxLayout()
        self.lbl_cap_mode = QLabel("Registrar Evaluación de Desempeño")
        self.lbl_cap_mode.setProperty("role", "subSectionTitle")
        hdr_f.addWidget(self.lbl_cap_mode, 1)
        self.btn_cancel_edit = SecondaryButton("Cancelar Edición")
        self.btn_cancel_edit.setVisible(False)
        self.btn_cancel_edit.clicked.connect(self._limpiar_formulario_captura)
        hdr_f.addWidget(self.btn_cancel_edit)
        fl.addLayout(hdr_f)

        grid = QFormLayout()
        grid.setSpacing(8)
        self.cb_cap_area = QComboBox()
        self.cb_cap_area.currentIndexChanged.connect(self._on_cap_area_changed)
        self.cb_cap_emp = QComboBox()
        self.cb_cap_kpi = QComboBox()
        self.cb_cap_kpi.currentIndexChanged.connect(self._on_cap_kpi_changed)
        self.ed_cap_fecha = QLineEdit(ahora_mexico_naive().date().isoformat())
        self.ed_cap_fecha.setPlaceholderText("YYYY-MM-DD")
        self.ed_cap_ref = QLineEdit()
        self.ed_cap_ref.setPlaceholderText("Ej. OS-26-895 / RE-26-631 (opcional)")
        self.ed_cap_obs = QLineEdit()
        self.ed_cap_obs.setPlaceholderText("Observaciones adicionales del evaluador (opcional)")
        self.sp_cap_manual = QDoubleSpinBox()
        self.sp_cap_manual.setRange(0.0, 100.0)
        self.sp_cap_manual.setValue(100.0)
        self.sp_cap_manual.setSuffix("%")
        self.sp_cap_manual.valueChanged.connect(self._recalcular_preview_captura)

        grid.addRow("Área:", self.cb_cap_area)
        grid.addRow("Colaborador:", self.cb_cap_emp)
        grid.addRow("KPI a evaluar:", self.cb_cap_kpi)
        grid.addRow("Fecha (YYYY-MM-DD):", self.ed_cap_fecha)
        grid.addRow("Folio / Referencia:", self.ed_cap_ref)
        grid.addRow("Observaciones:", self.ed_cap_obs)
        grid.addRow("Puntaje Manual (0-100):", self.sp_cap_manual)
        fl.addLayout(grid)

        self.btn_todo_bien = SecondaryButton("Marcar Todo Bien (100%)")
        self.btn_todo_bien.clicked.connect(self._marcar_todo_bien)
        fl.addWidget(self.btn_todo_bien, 0, Qt.AlignmentFlag.AlignLeft)

        scroll_crit = QScrollArea()
        scroll_crit.setWidgetResizable(True)
        self.crit_container = QWidget()
        self.crit_layout = QVBoxLayout(self.crit_container)
        self.crit_layout.setContentsMargins(4, 4, 4, 4)
        self.crit_layout.setSpacing(6)
        scroll_crit.setWidget(self.crit_container)
        fl.addWidget(scroll_crit, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_limpiar_cap = SecondaryButton("Limpiar")
        self.btn_limpiar_cap.clicked.connect(self._limpiar_formulario_captura)
        self.btn_guardar_eval = PrimaryButton("Guardar Evaluación")
        self.btn_guardar_eval.clicked.connect(self._guardar_evaluacion)
        btn_row.addWidget(self.btn_limpiar_cap)
        btn_row.addWidget(self.btn_guardar_eval)
        fl.addLayout(btn_row)

        lay.addWidget(form_card, 3)

        # Panel vista previa derecha
        prev_card = QFrame()
        prev_card.setProperty("card", True)
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(16, 16, 16, 16)
        pl.setSpacing(10)
        lbl_pv = QLabel("Cálculo en Vivo (Fórmula AppKPIs)")
        lbl_pv.setProperty("role", "subSectionTitle")
        pl.addWidget(lbl_pv, 0, Qt.AlignmentFlag.AlignHCenter)

        self.ring_captura = KpiRingGauge(154)
        pl.addWidget(self.ring_captura, 0, Qt.AlignmentFlag.AlignHCenter)

        self.badge_captura = StatusBadge("Verde", _semaforo_dot_color("VERDE"))
        pl.addWidget(self.badge_captura, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_cap_descuento = QLabel("Descuento: 0 pts · Sin faltas (100%)")
        self.lbl_cap_descuento.setProperty("role", "muted")
        self.lbl_cap_descuento.setWordWrap(True)
        self.lbl_cap_descuento.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pl.addWidget(self.lbl_cap_descuento)
        pl.addStretch()

        lay.addWidget(prev_card, 2)
        return w

    def _build_tab_historial(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(8)

        card = QFrame()
        card.setProperty("card", True)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        self.tbl_historial = QTableWidget(0, 9)
        self.tbl_historial.setHorizontalHeaderLabels([
            "Fecha", "Colaborador", "KPI", "Referencia", "Puntaje", "Evaluador", "Observaciones", "Editar", "Eliminar",
        ])
        self.tbl_historial.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_historial.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_historial.verticalHeader().setVisible(False)
        self.tbl_historial.verticalHeader().setDefaultSectionSize(32)
        hh = self.tbl_historial.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        cl.addWidget(self.tbl_historial, 1)

        pag_row = QHBoxLayout()
        self.lbl_pag_info = QLabel("0 registros")
        self.lbl_pag_info.setProperty("role", "muted")
        self.btn_prev = SecondaryButton("Anterior")
        self.btn_prev.clicked.connect(self._on_prev_page)
        self.btn_next = SecondaryButton("Siguiente")
        self.btn_next.clicked.connect(self._on_next_page)
        pag_row.addWidget(self.lbl_pag_info)
        pag_row.addStretch()
        pag_row.addWidget(self.btn_prev)
        pag_row.addWidget(self.btn_next)
        cl.addLayout(pag_row)

        lay.addWidget(card, 1)
        return w

    def _build_tab_config(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(12)

        # Panel KPIs y Pesos
        kpi_card = QFrame()
        kpi_card.setProperty("card", True)
        kl = QVBoxLayout(kpi_card)
        kl.setContentsMargins(14, 12, 14, 12)
        kl.setSpacing(8)
        kl.addWidget(QLabel("Ponderaciones y Metas por KPI (Exclusivo Admin)"))

        self.tbl_cfg_kpis = QTableWidget(0, 5)
        self.tbl_cfg_kpis.setHorizontalHeaderLabels(["Código", "KPI", "Peso (%)", "Meta (%)", "Amarillo (%)"])
        self.tbl_cfg_kpis.verticalHeader().setVisible(False)
        self.tbl_cfg_kpis.verticalHeader().setDefaultSectionSize(34)
        kh = self.tbl_cfg_kpis.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for ci in (2, 3, 4):
            kh.setSectionResizeMode(ci, QHeaderView.ResizeMode.ResizeToContents)
        kl.addWidget(self.tbl_cfg_kpis, 1)

        cfg_bar = QHBoxLayout()
        self.lbl_cfg_suma = QLabel("Suma de pesos: 100.0%")
        self.lbl_cfg_suma.setProperty("role", "muted")
        self.btn_guardar_pesos = PrimaryButton("Guardar Ponderaciones")
        self.btn_guardar_pesos.clicked.connect(self._guardar_config_pesos)
        cfg_bar.addWidget(self.lbl_cfg_suma)
        cfg_bar.addStretch()
        cfg_bar.addWidget(self.btn_guardar_pesos)
        kl.addLayout(cfg_bar)
        lay.addWidget(kpi_card, 1)

        # Panel Personal
        per_card = QFrame()
        per_card.setProperty("card", True)
        pl = QVBoxLayout(per_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(8)
        pl.addWidget(QLabel("Catálogo de Personal Evaluado (Exclusivo Admin)"))

        self.tbl_personal = QTableWidget(0, 4)
        self.tbl_personal.setHorizontalHeaderLabels(["Código", "Nombre Completo", "Puesto", "Estado"])
        self.tbl_personal.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_personal.verticalHeader().setVisible(False)
        self.tbl_personal.verticalHeader().setDefaultSectionSize(30)
        ph = self.tbl_personal.horizontalHeader()
        ph.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ph.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        ph.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        pl.addWidget(self.tbl_personal, 1)

        add_row = QHBoxLayout()
        self.ed_nuevo_emp_nom = QLineEdit()
        self.ed_nuevo_emp_nom.setPlaceholderText("Nombre completo del colaborador")
        self.ed_nuevo_emp_puesto = QLineEdit()
        self.ed_nuevo_emp_puesto.setPlaceholderText("Puesto")
        self.btn_agregar_emp = SecondaryButton("+ Agregar Colaborador")
        self.btn_agregar_emp.clicked.connect(self._agregar_colaborador)
        add_row.addWidget(self.ed_nuevo_emp_nom, 2)
        add_row.addWidget(self.ed_nuevo_emp_puesto, 1)
        add_row.addWidget(self.btn_agregar_emp)
        pl.addLayout(add_row)

        lay.addWidget(per_card, 1)
        return w

    def _sync_role_permissions(self) -> None:
        is_adm = self._is_admin()
        idx_cfg = self.subtabs.indexOf(self.tab_config_widget)
        if idx_cfg >= 0:
            self.subtabs.setTabVisible(idx_cfg, is_adm)
        self.tbl_historial.setColumnHidden(8, not is_adm)

    def _on_theme_changed(self, _mode: str) -> None:
        self._apply_theme()

    def _apply_theme(self) -> None:
        try:
            self.ring_persona.update()
            self.ring_captura.update()
            if self._resumen:
                self._render_ranking(self._resumen.get("ranking") or [])
            if self._evaluaciones:
                self._render_historial()
        except RuntimeError:
            pass

    # =========================================================================
    # Ciclo de datos SWR + QThreadPool
    # =========================================================================
    def on_tab_activated(self) -> None:
        if self._swr.is_stale():
            self.recargar_todo(force_config=not bool(self._config.get("kpis")))

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._resumen = {}
        self._evaluaciones = []

    def stop_background_tasks(self) -> None:
        self._search_timer.stop()
        self._load_seq += 1

    def _on_filter_changed(self, _idx: int = 0) -> None:
        self._current_page = 1
        self.recargar_todo(force_config=False)

    def _on_search_changed(self, _txt: str = "") -> None:
        self._current_page = 1
        self._search_timer.start()

    def _on_debounced_search(self) -> None:
        self._current_page = 1
        self.recargar_todo(force_config=False)

    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self.recargar_todo(force_config=False)

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self.recargar_todo(force_config=False)

    def recargar_todo(self, force_config: bool = False) -> None:
        if not self._is_authorized():
            self.lbl_status.setText("Acceso denegado: exclusivo Admin, Logística y Recepción.")
            return
        self._swr.invalidate()
        self._load_seq += 1
        self.lbl_status.setText("Cargando datos de KPI Global...")
        anio, mes = _parse_periodo(self.cmb_periodo.currentData() or "")
        area_id = self.cmb_area.currentData()
        q = self.ed_buscar.text().strip()
        need_cfg = bool(force_config or not self._config.get("kpis"))
        QThreadPool.globalInstance().start(
            _KpiGlobalLoadWorker(
                self._load_seq,
                self._repo,
                self._bridge,
                anio=anio,
                mes=mes,
                area_id=area_id,
                q=q,
                page=self._current_page,
                need_config=need_cfg,
            )
        )

    def _on_data_done(self, seq: int, payload: dict) -> None:
        if seq != self._load_seq:
            return
        if payload.get("config"):
            self._aplicar_config(payload["config"])
        self.aplicar_datos_cargados(payload.get("resumen") or {}, payload.get("evaluaciones") or {})

    def aplicar_datos_cargados(self, resumen: Dict[str, Any], evaluaciones_page: Dict[str, Any]) -> None:
        """Aplica resumen y página de evaluaciones al UI (usado por worker y pruebas)."""
        self._swr.mark_fresh()
        self._resumen = resumen or {}
        self._evaluaciones = list((evaluaciones_page or {}).get("items") or [])
        self._current_page = int((evaluaciones_page or {}).get("page") or 1)
        self._total_pages = int((evaluaciones_page or {}).get("total_pages") or 1)
        total = int((evaluaciones_page or {}).get("total") or len(self._evaluaciones))

        prom = float(self._resumen.get("promedio_equipo") or 0.0)
        mejor = self._resumen.get("mejor_desempeno") or {}
        p_eval = int(self._resumen.get("personal_evaluado") or 0)
        p_tot = int(self._resumen.get("total_personal_activo") or p_eval)
        dist = self._resumen.get("distribucion_semaforo") or {}

        self._kpi_vals["promedio"].setText(f"{prom:.2f}%")
        lideres = mejor.get("lideres") or []
        self._kpi_vals["lider"].setText(lideres[0] if len(lideres) == 1 else (mejor.get("texto") or "—"))
        self._kpi_subs["lider"].setText(
            f"Calificación: {float(mejor.get('calificacion') or 0.0):.2f}%" if lideres else "Sin evaluaciones"
        )
        self._kpi_vals["personal"].setText(f"{p_eval} / {p_tot}")
        self._kpi_subs["personal"].setText(f"{int(self._resumen.get('total_evaluaciones') or 0)} evaluaciones registradas")
        self._kpi_vals["semaforo"].setText(
            f"{int(dist.get('verde', 0))}V · {int(dist.get('amarillo', 0))}A · {int(dist.get('rojo', 0))}R"
        )

        ranking = self._resumen.get("ranking") or []
        self._render_ranking(ranking)
        self._render_faltas_frecuentes(self._resumen.get("faltas_frecuentes") or [])
        if ranking:
            self._mostrar_ficha_persona(ranking[0])
        else:
            self.ring_persona.set_value(0.0, "Sin datos", "ROJO")
            self.lbl_det_nombre.setText("Sin evaluaciones en este filtro")
            self.tbl_desglose_kpi.setRowCount(0)

        self._render_historial()
        self.lbl_pag_info.setText(f"Página {self._current_page} de {self._total_pages} · {total} registros")
        self.btn_prev.setEnabled(self._current_page > 1)
        self.btn_next.setEnabled(self._current_page < self._total_pages)
        self.lbl_status.setText(f"Actualizado · {p_eval} colaboradores evaluados")
        self._sync_role_permissions()

    def _on_data_err(self, seq: int, msg: str) -> None:
        if seq != self._load_seq:
            return
        self.lbl_status.setText(f"Error al cargar: {msg}")

    def _aplicar_config(self, cfg: Dict[str, Any]) -> None:
        self._config = cfg or {}
        prev_per = self.cmb_periodo.currentData() or ""
        periodos = list(cfg.get("periodos_disponibles") or [])
        self.cmb_periodo.blockSignals(True)
        try:
            self.cmb_periodo.clear()
            for p in periodos:
                self.cmb_periodo.addItem(p, p)
            self.cmb_periodo.addItem("Todos los periodos", "")
            idx = self.cmb_periodo.findData(prev_per)
            self.cmb_periodo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cmb_periodo.blockSignals(False)

        prev_area = self.cmb_area.currentData()
        areas = [a for a in (cfg.get("areas") or []) if a.get("activa", True)]
        self.cmb_area.blockSignals(True)
        self.cb_cap_area.blockSignals(True)
        try:
            self.cmb_area.clear()
            self.cmb_area.addItem("Todas las áreas", None)
            self.cb_cap_area.clear()
            for a in areas:
                self.cmb_area.addItem(str(a["nombre"]), int(a["id"]))
                self.cb_cap_area.addItem(str(a["nombre"]), int(a["id"]))
            idx_a = self.cmb_area.findData(prev_area)
            self.cmb_area.setCurrentIndex(idx_a if idx_a >= 0 else 0)
        finally:
            self.cmb_area.blockSignals(False)
            self.cb_cap_area.blockSignals(False)

        self._on_cap_area_changed()
        self._render_config_tables()
        self._sync_role_permissions()

    # =========================================================================
    # Renderizado de Tablas
    # =========================================================================
    def _render_ranking(self, ranking: List[Dict[str, Any]]) -> None:
        self.tbl_ranking.setRowCount(0)
        for row_idx, r in enumerate(ranking):
            self.tbl_ranking.insertRow(row_idx)
            calif = float(r.get("calificacion") or 0.0)
            sem = str(r.get("semaforo") or "ROJO")
            pdf_pct = r.get("calidad_pdf_pct")
            pdf_txt = f"{float(pdf_pct):.1f}%" if pdf_pct is not None else "—"

            it_pos = QTableWidgetItem(str(r.get("posicion") or row_idx + 1))
            it_pos.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_pos.setData(Qt.ItemDataRole.UserRole, r)
            self.tbl_ranking.setItem(row_idx, 0, it_pos)
            self.tbl_ranking.setItem(row_idx, 1, QTableWidgetItem(str(r.get("nombre_completo") or "")))
            self.tbl_ranking.setItem(row_idx, 2, QTableWidgetItem(f"{r.get('puesto','')} · {r.get('area','')}"))

            it_cal = QTableWidgetItem(f"{calif:.2f}%")
            it_cal.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_ranking.setItem(row_idx, 3, it_cal)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(round(calif)))
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setStyleSheet(
                f"QProgressBar {{ background-color: {PALETTE['surface_elevated']}; border: none; border-radius: 4px; }}"
                f"QProgressBar::chunk {{ background-color: {_semaforo_dot_color(sem)}; border-radius: 4px; }}"
            )
            wrap_bar = QWidget()
            wl = QHBoxLayout(wrap_bar)
            wl.setContentsMargins(6, 0, 6, 0)
            wl.addWidget(bar)
            self.tbl_ranking.setCellWidget(row_idx, 4, wrap_bar)

            badge = StatusBadge(_semaforo_label(sem), _semaforo_dot_color(sem))
            wrap_b = QWidget()
            bl = QHBoxLayout(wrap_b)
            bl.setContentsMargins(4, 2, 4, 2)
            bl.addWidget(badge)
            self.tbl_ranking.setCellWidget(row_idx, 5, wrap_b)

            it_pdf = QTableWidgetItem(pdf_txt)
            it_pdf.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_ranking.setItem(row_idx, 6, it_pdf)

    def _on_ranking_clicked(self, row: int, _col: int) -> None:
        item = self.tbl_ranking.item(row, 0)
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(data, dict):
            self._mostrar_ficha_persona(data)

    def _mostrar_ficha_persona(self, person: Dict[str, Any]) -> None:
        calif = float(person.get("calificacion") or 0.0)
        sem = str(person.get("semaforo") or "ROJO")
        self.ring_persona.set_value(calif, _semaforo_label(sem), sem)
        self.lbl_det_nombre.setText(str(person.get("nombre_completo") or "Colaborador"))
        self.lbl_det_sub.setText(
            f"{person.get('puesto','')} · Área: {person.get('area','')} · "
            f"{int(person.get('total_evaluaciones') or 0)} evaluaciones"
        )
        pdf_pct = person.get("calidad_pdf_pct")
        pdf_aud = person.get("calidad_pdf_auditados")
        if pdf_pct is not None:
            self.lbl_det_pdf.setText(f"% Calidad PDF (referencia Revisión Formatos): {float(pdf_pct):.1f}% ({pdf_aud or 0} auditados)")
        else:
            self.lbl_det_pdf.setText("% Calidad PDF (referencia Revisión Formatos): Sin auditorías")

        desglose = person.get("desglose_kpis") or {}
        self.tbl_desglose_kpi.setRowCount(0)
        for row_idx, (_, kd) in enumerate(desglose.items()):
            self.tbl_desglose_kpi.insertRow(row_idx)
            self.tbl_desglose_kpi.setItem(row_idx, 0, QTableWidgetItem(str(kd.get("nombre") or kd.get("codigo") or "")))
            self.tbl_desglose_kpi.setItem(row_idx, 1, QTableWidgetItem(f"{float(kd.get('peso_porcentaje') or 0):g}%"))
            self.tbl_desglose_kpi.setItem(row_idx, 2, QTableWidgetItem(str(int(kd.get("n") or 0))))
            self.tbl_desglose_kpi.setItem(row_idx, 3, QTableWidgetItem(f"{float(kd.get('promedio') or 0):.2f}%"))
            ksem = str(kd.get("semaforo") or "ROJO")
            self.tbl_desglose_kpi.setCellWidget(row_idx, 4, StatusBadge(_semaforo_label(ksem), _semaforo_dot_color(ksem)))

    def _render_faltas_frecuentes(self, faltas: List[Dict[str, Any]]) -> None:
        self.tbl_faltas_freq.setRowCount(0)
        for idx, f in enumerate(faltas):
            self.tbl_faltas_freq.insertRow(idx)
            self.tbl_faltas_freq.setItem(idx, 0, QTableWidgetItem(str(f.get("criterio_nombre") or "")))
            self.tbl_faltas_freq.setItem(idx, 1, QTableWidgetItem(str(int(f.get("veces") or 0))))
            self.tbl_faltas_freq.setItem(idx, 2, QTableWidgetItem(f"-{float(f.get('descuento_acumulado') or 0):g} pts"))

    def _render_historial(self) -> None:
        is_adm = self._is_admin()
        self.tbl_historial.setRowCount(0)
        for idx, ev in enumerate(self._evaluaciones):
            self.tbl_historial.insertRow(idx)
            self.tbl_historial.setItem(idx, 0, QTableWidgetItem(str(ev.get("fecha_evento") or "")[:10]))
            self.tbl_historial.setItem(idx, 1, QTableWidgetItem(str(ev.get("empleado_nombre") or "")))
            self.tbl_historial.setItem(idx, 2, QTableWidgetItem(str(ev.get("kpi_nombre") or ev.get("kpi_codigo") or "")))
            self.tbl_historial.setItem(idx, 3, QTableWidgetItem(str(ev.get("referencia_externa") or "—")))
            self.tbl_historial.setItem(idx, 4, QTableWidgetItem(f"{float(ev.get('puntaje_normalizado') or 0):.1f}%"))
            ev_por = str(ev.get("evaluado_por_nombre") or "—")
            if ev.get("evaluado_por_rol"):
                ev_por = f"{ev_por} ({ev['evaluado_por_rol']})"
            self.tbl_historial.setItem(idx, 5, QTableWidgetItem(ev_por))
            self.tbl_historial.setItem(idx, 6, QTableWidgetItem(str(ev.get("comentario") or "")))

            btn_ed = SecondaryButton("Editar")
            btn_ed.setFixedHeight(26)
            btn_ed.clicked.connect(lambda _c=False, item=ev: self._cargar_para_editar(item))
            self.tbl_historial.setCellWidget(idx, 7, btn_ed)

            if is_adm:
                btn_del = SecondaryButton("Eliminar")
                btn_del.setFixedHeight(26)
                btn_del.clicked.connect(lambda _c=False, eid=int(ev["id"]): self._eliminar_evaluacion(eid))
                self.tbl_historial.setCellWidget(idx, 8, btn_del)

    def _render_config_tables(self) -> None:
        self.tbl_cfg_kpis.setRowCount(0)
        self._cfg_weight_inputs.clear()
        kpis = [k for k in (self._config.get("kpis") or []) if k.get("activo", True)]
        for idx, k in enumerate(kpis):
            self.tbl_cfg_kpis.insertRow(idx)
            self.tbl_cfg_kpis.setItem(idx, 0, QTableWidgetItem(str(k.get("codigo") or "")))
            self.tbl_cfg_kpis.setItem(idx, 1, QTableWidgetItem(str(k.get("nombre") or "")))

            sp_w = QDoubleSpinBox()
            sp_w.setRange(0.0, 100.0)
            sp_w.setValue(float(k.get("peso_porcentaje") or 0.0))
            sp_w.valueChanged.connect(self._actualizar_suma_pesos)

            sp_m = QDoubleSpinBox()
            sp_m.setRange(0.0, 100.0)
            sp_m.setValue(float(k.get("meta_objetivo") or 90.0))

            sp_u = QDoubleSpinBox()
            sp_u.setRange(0.0, 100.0)
            sp_u.setValue(float(k.get("umbral_amarillo") or 75.0))

            self.tbl_cfg_kpis.setCellWidget(idx, 2, sp_w)
            self.tbl_cfg_kpis.setCellWidget(idx, 3, sp_m)
            self.tbl_cfg_kpis.setCellWidget(idx, 4, sp_u)
            self._cfg_weight_inputs[int(k["id"])] = (sp_w, sp_m, sp_u)
        self._actualizar_suma_pesos()

        self.tbl_personal.setRowCount(0)
        for idx, emp in enumerate(self._config.get("personal") or []):
            self.tbl_personal.insertRow(idx)
            self.tbl_personal.setItem(idx, 0, QTableWidgetItem(str(emp.get("codigo_empleado") or "")))
            self.tbl_personal.setItem(idx, 1, QTableWidgetItem(str(emp.get("nombre_completo") or "")))
            self.tbl_personal.setItem(idx, 2, QTableWidgetItem(str(emp.get("puesto") or "")))
            self.tbl_personal.setItem(idx, 3, QTableWidgetItem("Activo" if emp.get("activo", True) else "Inactivo"))

    def _actualizar_suma_pesos(self) -> None:
        total = sum(sp_w.value() for sp_w, _, _ in self._cfg_weight_inputs.values())
        self.lbl_cfg_suma.setText(f"Suma de pesos: {total:.1f}% {'(Óptimo 100%)' if abs(total - 100.0) < 0.01 else '(Recomendado 100%)'}")

    # =========================================================================
    # Captura y Edición de Evaluaciones
    # =========================================================================
    def _ir_a_nueva_evaluacion(self) -> None:
        self._limpiar_formulario_captura()
        self.subtabs.setCurrentIndex(1)

    def _on_cap_area_changed(self, _idx: int = 0) -> None:
        area_id = self.cb_cap_area.currentData()
        emps = [
            e for e in (self._config.get("personal") or [])
            if e.get("activo", True) and (area_id is None or int(e.get("area_id") or 0) == int(area_id))
        ]
        kpis = [
            k for k in (self._config.get("kpis") or [])
            if k.get("activo", True) and (area_id is None or int(k.get("area_id") or 0) == int(area_id))
        ]
        self.cb_cap_emp.clear()
        for e in emps:
            self.cb_cap_emp.addItem(f"{e['nombre_completo']} ({e.get('puesto','')})", int(e["id"]))

        self.cb_cap_kpi.blockSignals(True)
        try:
            self.cb_cap_kpi.clear()
            for k in kpis:
                self.cb_cap_kpi.addItem(f"{k['nombre']} ({float(k.get('peso_porcentaje') or 0):g}%)", int(k["id"]))
        finally:
            self.cb_cap_kpi.blockSignals(False)
        self._on_cap_kpi_changed()

    def _on_cap_kpi_changed(self, _idx: int = 0) -> None:
        kpi_id = self.cb_cap_kpi.currentData()
        for i in reversed(range(self.crit_layout.count())):
            it = self.crit_layout.itemAt(i)
            if it and it.widget():
                it.widget().setParent(None)
                it.widget().deleteLater()
        self._cap_checks.clear()

        kpi = next((k for k in (self._config.get("kpis") or []) if int(k["id"]) == int(kpi_id or 0)), None)
        criterios = [c for c in (kpi.get("criterios") or []) if c.get("activo", True)] if kpi else []
        has_crit = len(criterios) > 0
        self.sp_cap_manual.setEnabled(not has_crit)
        self.btn_todo_bien.setVisible(has_crit)

        for c in criterios:
            cid = int(c["id"])
            nom = str(c["nombre_criterio"])
            pts = abs(float(c.get("puntos_maximos") or 0.0))
            chk = QCheckBox(f"{nom}  (-{pts:g} pts)")
            chk.stateChanged.connect(self._recalcular_preview_captura)
            self.crit_layout.addWidget(chk)
            self._cap_checks.append((cid, nom, pts, chk))
        self.crit_layout.addStretch()
        self._recalcular_preview_captura()

    def _marcar_todo_bien(self) -> None:
        for _, _, _, chk in self._cap_checks:
            chk.setChecked(False)
        self._recalcular_preview_captura()

    def _recalcular_preview_captura(self) -> float:
        if self._cap_checks:
            selected = [{"nombre_criterio": nom, "puntos_maximos": pts} for _, nom, pts, chk in self._cap_checks if chk.isChecked()]
            puntaje, desc, resumen = calcular_puntaje_desde_criterios(selected)
        else:
            puntaje = round(self.sp_cap_manual.value(), 2)
            desc = round(100.0 - puntaje, 2)
            resumen = "Captura manual (0–100)"
        sem = calcular_semaforo(puntaje)
        self.ring_captura.set_value(puntaje, _semaforo_label(sem), sem)
        self.badge_captura.set_status(_semaforo_label(sem), _semaforo_dot_color(sem))
        self.lbl_cap_descuento.setText(f"Descuento: -{desc:g} pts · {resumen}")
        return puntaje

    def _limpiar_formulario_captura(self) -> None:
        self._editing_eval_id = None
        self.lbl_cap_mode.setText("Registrar Evaluación de Desempeño")
        self.btn_guardar_eval.setText("Guardar Evaluación")
        self.btn_cancel_edit.setVisible(False)
        self.ed_cap_fecha.setText(ahora_mexico_naive().date().isoformat())
        self.ed_cap_ref.clear()
        self.ed_cap_obs.clear()
        self.sp_cap_manual.setValue(100.0)
        self._marcar_todo_bien()

    def _cargar_para_editar(self, ev: Dict[str, Any]) -> None:
        self._editing_eval_id = int(ev["id"])
        self.lbl_cap_mode.setText(f"Editando Evaluación #{self._editing_eval_id}")
        self.btn_guardar_eval.setText("Actualizar Evaluación")
        self.btn_cancel_edit.setVisible(True)

        idx_ar = self.cb_cap_area.findData(int(ev.get("area_id") or 0))
        if idx_ar >= 0:
            self.cb_cap_area.setCurrentIndex(idx_ar)
        idx_em = self.cb_cap_emp.findData(int(ev.get("empleado_id") or 0))
        if idx_em >= 0:
            self.cb_cap_emp.setCurrentIndex(idx_em)
        idx_kp = self.cb_cap_kpi.findData(int(ev.get("kpi_id") or 0))
        if idx_kp >= 0:
            self.cb_cap_kpi.setCurrentIndex(idx_kp)

        self.ed_cap_fecha.setText(str(ev.get("fecha_evento") or "")[:10])
        self.ed_cap_ref.setText(str(ev.get("referencia_externa") or ""))
        self.ed_cap_obs.setText(str(ev.get("comentario") or ""))
        cids = set(int(c) for c in (ev.get("criterios_ids") or []))
        for cid, _, _, chk in self._cap_checks:
            chk.setChecked(cid in cids)
        if not self._cap_checks:
            self.sp_cap_manual.setValue(float(ev.get("puntaje_normalizado") or 100.0))
        self._recalcular_preview_captura()
        self.subtabs.setCurrentIndex(1)

    def _guardar_evaluacion(self) -> None:
        emp_id = self.cb_cap_emp.currentData()
        kpi_id = self.cb_cap_kpi.currentData()
        if not emp_id or not kpi_id:
            QMessageBox.warning(self, "Datos requeridos", "Selecciona colaborador y KPI antes de guardar.")
            return
        cids = [cid for cid, _, _, chk in self._cap_checks if chk.isChecked()]
        payload = {
            "area_id": self.cb_cap_area.currentData(),
            "empleado_id": int(emp_id),
            "kpi_id": int(kpi_id),
            "fecha_evento": self.ed_cap_fecha.text().strip(),
            "referencia_externa": self.ed_cap_ref.text().strip() or None,
            "criterios_ids": cids,
            "puntaje_manual": None if self._cap_checks else float(self.sp_cap_manual.value()),
            "comentario": self.ed_cap_obs.text().strip() or None,
        }
        try:
            if self._editing_eval_id is not None:
                self._repo.actualizar_evaluacion(self._editing_eval_id, payload)
                show_toast(self, "Evaluación actualizada correctamente.", level="success")
            else:
                self._repo.crear_evaluacion(payload)
                show_toast(self, "Evaluación registrada correctamente.", level="success")
            self._limpiar_formulario_captura()
            self.recargar_todo(force_config=False)
            self.subtabs.setCurrentIndex(0)
        except Exception as exc:
            QMessageBox.warning(self, "Error al guardar", str(exc))

    def _eliminar_evaluacion(self, eval_id: int) -> None:
        if not self._is_admin():
            QMessageBox.warning(self, "Acceso denegado", "Solo Administrador puede eliminar evaluaciones.")
            return
        resp = QMessageBox.question(
            self,
            "Eliminar evaluación",
            f"¿Eliminar permanentemente la evaluación #{eval_id}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        try:
            self._repo.eliminar_evaluacion(eval_id)
            show_toast(self, f"Evaluación #{eval_id} eliminada.", level="success")
            self.recargar_todo(force_config=False)
        except Exception as exc:
            QMessageBox.warning(self, "Error al eliminar", str(exc))

    def _guardar_config_pesos(self) -> None:
        if not self._is_admin():
            return
        items = [
            {
                "id": kid,
                "peso_porcentaje": sp_w.value(),
                "meta_objetivo": sp_m.value(),
                "umbral_amarillo": sp_u.value(),
                "activo": True,
            }
            for kid, (sp_w, sp_m, sp_u) in self._cfg_weight_inputs.items()
        ]
        try:
            res = self._repo.guardar_config({"kpis": items})
            if isinstance(res, dict) and res.get("config"):
                self._aplicar_config(res["config"])
            show_toast(self, "Ponderaciones y metas actualizadas.", level="success")
            self.recargar_todo(force_config=False)
        except Exception as exc:
            QMessageBox.warning(self, "Error de configuración", str(exc))

    def _agregar_colaborador(self) -> None:
        if not self._is_admin():
            return
        nom = self.ed_nuevo_emp_nom.text().strip()
        puesto = self.ed_nuevo_emp_puesto.text().strip()
        if not nom:
            QMessageBox.warning(self, "Dato requerido", "Escribe el nombre completo del colaborador.")
            return
        area_id = self.cmb_area.currentData() or (self._config.get("areas") or [{}])[0].get("id") or 1
        try:
            self._repo.guardar_personal({"area_id": int(area_id), "nombre_completo": nom, "puesto": puesto, "activo": True})
            self.ed_nuevo_emp_nom.clear()
            self.ed_nuevo_emp_puesto.clear()
            show_toast(self, f"Colaborador '{nom}' registrado.", level="success")
            self.recargar_todo(force_config=True)
        except Exception as exc:
            QMessageBox.warning(self, "Error al registrar colaborador", str(exc))

    # =========================================================================
    # Exportación PDF / Excel asíncrona
    # =========================================================================
    def _exportar(self, fmt: str) -> None:
        anio, mes = _parse_periodo(self.cmb_periodo.currentData() or "")
        area_id = self.cmb_area.currentData()
        self.lbl_status.setText(f"Generando exportación {fmt.upper()}...")
        QThreadPool.globalInstance().start(
            _KpiGlobalExportWorker(fmt, self._repo, self._bridge, anio=anio, mes=mes, area_id=area_id)
        )

    def _on_export_done(self, fmt: str, raw: bytes) -> None:
        self.lbl_status.setText("Exportación lista")
        ext = "pdf" if fmt == "pdf" else "xlsx"
        p_txt = str(self.cmb_periodo.currentData() or "todos").replace(" ", "_") or "todos"
        fd, path = tempfile.mkstemp(prefix=f"PESA_KPI_Global_{p_txt}_", suffix=f".{ext}")
        os.close(fd)
        with open(path, "wb") as f:
            f.write(raw)
        if fmt == "pdf":
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            show_toast(self, "Reporte PDF ejecutivo generado.", level="success")
        else:
            dest, _ = QFileDialog.getSaveFileName(self, "Guardar reporte Excel", f"KPI_Global_{p_txt}.xlsx", "Excel (*.xlsx)")
            if dest:
                with open(dest, "wb") as df:
                    df.write(raw)
                show_toast(self, f"Excel guardado en {dest}", level="success")
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _on_export_err(self, msg: str) -> None:
        self.lbl_status.setText(f"Error al exportar: {msg}")
        QMessageBox.warning(self, "Error de exportación", msg)
