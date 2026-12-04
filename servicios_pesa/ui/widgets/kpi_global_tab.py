# -*- coding: utf-8 -*-
"""
ui/widgets/kpi_global_tab.py — Módulo independiente "KPI Global" (Evaluación del Personal)
Estética Apple/Linear Dual (Claro y Oscuro), 0 I/O síncrono en hilo GUI,
auditoría completa de ./AppKPIs (ponderaciones + 23 faltas/sub-criterios editables por Admin).

Acceso estricto RBAC: ADMIN, LOGISTICA y RECEPCION (`TECNICO` = oculto + 403).
Configuración de ponderaciones/faltas/personal y eliminación permanente: exclusivo ADMIN.
"""
from __future__ import annotations

import logging
import os
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional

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
    QInputDialog,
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
    validar_ponderaciones_area,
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
    if s == "SIN_DATOS":
        return PALETTE.get("dot_neutral", "#8E8E93")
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
        self._ring_color = _semaforo_dot_color(semaforo or calcular_semaforo(self._score))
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
            p.setPen(QPen(track_col, 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 0, int(360 * 16))

            prog_hex = self._ring_color or _semaforo_dot_color(calcular_semaforo(self._score))
            p.setPen(QPen(QColor(prog_hex), 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = -int(round((self._score / 100.0) * 360.0 * 16.0))
            p.drawArc(rect, int(90 * 16), span)

            p.setPen(QColor(PALETTE.get("text_primary", "#1D1D1F")))
            p.setFont(QFont("Segoe UI", 17, QFont.Weight.Bold))
            p.drawText(QRectF(0.0, h * 0.25, w, h * 0.34), Qt.AlignmentFlag.AlignCenter, f"{self._score:.1f}%")

            p.setPen(QColor(PALETTE.get("text_secondary", "#6E6E73")))
            p.setFont(QFont("Segoe UI", 9, QFont.Weight.Medium))
            p.drawText(QRectF(8.0, h * 0.56, w - 16.0, h * 0.24), Qt.AlignmentFlag.AlignCenter, self._subtitle)
        finally:
            p.end()


class _KpiGlobalSignals(QObject):
    data_done = pyqtSignal(int, dict)
    data_err = pyqtSignal(int, str)
    action_done = pyqtSignal(int, str, object)
    action_err = pyqtSignal(int, str, str)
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
            try:
                self._bridge.data_done.emit(self._seq, {"config": config, "resumen": resumen, "evaluaciones": evals})
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.data_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _KpiGlobalActionWorker(QRunnable):
    def __init__(self, seq: int, action_name: str, fn: Callable[[], Any], bridge: _KpiGlobalSignals) -> None:
        super().__init__()
        self._seq = seq
        self._action = action_name
        self._fn = fn
        self._bridge = bridge

    def run(self) -> None:
        try:
            res = self._fn()
            try:
                self._bridge.action_done.emit(self._seq, self._action, res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.action_err.emit(self._seq, self._action, str(exc))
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

    _ROW_H_RANKING = 42
    _ROW_H_HISTORIAL = 44
    _ROW_H_CONFIG = 46
    _W_ACCIONES_COL = 248
    _W_ACCIONES_PERSONAL = 332

    def __init__(self, parent=None, repo: Optional[KpiGlobalDesktopRepo] = None, auto_load: bool = True) -> None:
        t0 = time.perf_counter()
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._swr = SwrCache(ttl_seconds=20.0)
        self._repo = repo or KpiGlobalDesktopRepo()
        self._load_seq = 0
        self._action_seq = 0
        self._current_page = 1
        self._total_pages = 1
        self._editing_eval_id: Optional[int] = None
        self._editing_emp_id: Optional[int] = None
        self._deleting_eval_ids: set[int] = set()
        self._pending_action_meta: Dict[int, Dict[str, Any]] = {}

        self._config: Dict[str, Any] = {
            "areas": [],
            "personal": [],
            "kpis": [],
            "usuarios_pesa": [],
            "periodos_disponibles": [],
        }
        self._resumen: Dict[str, Any] = {}
        self._evaluaciones: List[Dict[str, Any]] = []
        self._ranking_kpi_cols: List[Dict[str, Any]] = []
        self._cap_checks: List[tuple[int, str, float, QCheckBox]] = []
        self._cfg_weight_inputs: Dict[int, tuple[QLineEdit, QDoubleSpinBox, QDoubleSpinBox, QDoubleSpinBox]] = {}
        self._cfg_crit_inputs: Dict[int, tuple[QLineEdit, QDoubleSpinBox]] = {}

        self._bridge = _KpiGlobalSignals(self)
        self._bridge.data_done.connect(self._on_data_done)
        self._bridge.data_err.connect(self._on_data_err)
        self._bridge.action_done.connect(self._on_action_done)
        self._bridge.action_err.connect(self._on_action_err)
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
        logger.info("[PERF] KpiGlobalTab.__init__ completado en %.1f ms", (time.perf_counter() - t0) * 1000.0)
        if auto_load:
            QTimer.singleShot(0, lambda: self.recargar_todo(force_config=True))

    def _is_admin(self) -> bool:
        if getattr(session, "is_authenticated", False):
            return bool(session.has_role("admin"))
        return bool((self._config.get("permisos") or {}).get("puede_configurar", False))

    def _is_authorized(self) -> bool:
        if not getattr(session, "is_authenticated", False):
            return True
        return puede_acceder_kpi_global({"roles": list(session.roles), "role": session.role})

    @staticmethod
    def _make_table_btn(text: str, min_w: int = 84) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("variant", "tableBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(28)
        btn.setStyleSheet("padding: 2px 10px; min-width: 0px; font-size: 11.5px; font-weight: 600;")
        btn.setMinimumWidth(max(min_w, btn.sizeHint().width()))
        return btn

    # =========================================================================
    # Construcción UI Apple/Linear en 2 filas de cabecera y subpestañas limpias
    # =========================================================================
    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 14)
        root.setSpacing(12)

        # Fila 1: Título y acciones principales
        hdr_row1 = QHBoxLayout()
        hdr_row1.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel("KPI Global")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel("Evaluación ponderada de personal · Admin, Logística y Recepción")
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        hdr_row1.addLayout(tcol, 1)

        self.btn_pdf = SecondaryButton("Exportar PDF")
        self.btn_pdf.setMinimumWidth(116)
        self.btn_pdf.setFixedHeight(34)
        self.btn_pdf.clicked.connect(lambda: self._exportar("pdf"))
        hdr_row1.addWidget(self.btn_pdf)

        self.btn_excel = SecondaryButton("Exportar Excel")
        self.btn_excel.setMinimumWidth(122)
        self.btn_excel.setFixedHeight(34)
        self.btn_excel.clicked.connect(lambda: self._exportar("excel"))
        hdr_row1.addWidget(self.btn_excel)

        self.btn_nueva_eval = PrimaryButton("+ Nueva Evaluación")
        self.btn_nueva_eval.setMinimumWidth(158)
        self.btn_nueva_eval.setFixedHeight(34)
        self.btn_nueva_eval.clicked.connect(self._ir_a_nueva_evaluacion)
        hdr_row1.addWidget(self.btn_nueva_eval)
        root.addLayout(hdr_row1)

        # Fila 2: Barra de filtros holgada (combos amplios sin recortar texto)
        filter_bar = QFrame()
        filter_bar.setProperty("card", True)
        fb_lay = QHBoxLayout(filter_bar)
        fb_lay.setContentsMargins(14, 10, 14, 10)
        fb_lay.setSpacing(10)

        lbl_per = QLabel("Periodo:")
        lbl_per.setProperty("role", "muted")
        self.cmb_periodo = QComboBox()
        self.cmb_periodo.setMinimumWidth(165)
        self.cmb_periodo.setFixedHeight(34)
        self.cmb_periodo.addItem("Todos los periodos", "")
        self.cmb_periodo.currentIndexChanged.connect(self._on_filter_changed)

        lbl_ar = QLabel("Área:")
        lbl_ar.setProperty("role", "muted")
        self.cmb_area = QComboBox()
        self.cmb_area.setMinimumWidth(175)
        self.cmb_area.setFixedHeight(34)
        self.cmb_area.addItem("Todas las áreas", None)
        self.cmb_area.currentIndexChanged.connect(self._on_filter_changed)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar colaborador, folio u observación...")
        self.ed_buscar.setMinimumWidth(220)
        self.ed_buscar.setFixedHeight(34)
        self.ed_buscar.textChanged.connect(self._on_search_changed)

        self.btn_refresh = SecondaryButton("Actualizar")
        self.btn_refresh.setMinimumWidth(104)
        self.btn_refresh.setFixedHeight(34)
        self.btn_refresh.clicked.connect(lambda: self.recargar_todo(force_config=True))

        fb_lay.addWidget(lbl_per)
        fb_lay.addWidget(self.cmb_periodo)
        fb_lay.addWidget(lbl_ar)
        fb_lay.addWidget(self.cmb_area)
        fb_lay.addWidget(self.ed_buscar, 1)
        fb_lay.addWidget(self.btn_refresh)
        root.addWidget(filter_bar)

        # 4 Tarjetas KPI balanceadas (anchos iguales 1:1:1:1)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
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
            lb_v.setStyleSheet("font-size: 18px; font-weight: 700; background: transparent; border: none;")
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
        self.subtabs.addTab(self.tab_config_widget, "Ponderaciones y Personal")
        root.addWidget(self.subtabs, 1)

        self.lbl_status = QLabel("Listo")
        self.lbl_status.setProperty("role", "muted")
        root.addWidget(self.lbl_status)

    def _build_tab_tablero(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(10)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)

        left = QFrame()
        left.setProperty("card", True)
        left.setMinimumWidth(520)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 10, 12, 10)
        ll.setSpacing(6)
        lbl_rk = QLabel("Clasificación Ponderada de Colaboradores")
        lbl_rk.setProperty("role", "subSectionTitle")
        ll.addWidget(lbl_rk)

        self.tbl_ranking = QTableWidget(0, 8)
        self.tbl_ranking.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_ranking.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_ranking.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_ranking.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tbl_ranking.verticalHeader().setVisible(False)
        self.tbl_ranking.verticalHeader().setDefaultSectionSize(self._ROW_H_RANKING)
        self.tbl_ranking.setShowGrid(False)
        self.tbl_ranking.cellClicked.connect(self._on_ranking_clicked)
        self._configurar_columnas_ranking([])
        ll.addWidget(self.tbl_ranking, 1)
        split.addWidget(left)

        right_card = QFrame()
        right_card.setProperty("card", True)
        rc_lay = QVBoxLayout(right_card)
        rc_lay.setContentsMargins(0, 0, 0, 0)
        rc_lay.setSpacing(0)

        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.right_scroll.setMinimumWidth(340)

        right_content = QWidget()
        rl = QVBoxLayout(right_content)
        rl.setContentsMargins(14, 12, 14, 14)
        rl.setSpacing(10)

        top_ficha = QHBoxLayout()
        self.ring_persona = KpiRingGauge(118)
        top_ficha.addWidget(self.ring_persona)
        meta_col = QVBoxLayout()
        meta_col.setSpacing(4)
        self.lbl_det_nombre = QLabel("Selecciona un colaborador")
        self.lbl_det_nombre.setWordWrap(True)
        self.lbl_det_nombre.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent; border: none;")
        self.lbl_det_sub = QLabel("Haz clic en un colaborador del ranking para ver su desglose ponderado.")
        self.lbl_det_sub.setProperty("role", "muted")
        self.lbl_det_sub.setWordWrap(True)
        self.lbl_det_vinculo = QLabel("")
        self.lbl_det_vinculo.setProperty("role", "muted")
        self.lbl_det_vinculo.setVisible(False)
        self.lbl_det_pdf = QLabel("% Calidad PDF (Revisión Formatos): —")
        self.lbl_det_pdf.setProperty("role", "muted")
        self.lbl_det_pdf.setWordWrap(True)
        meta_col.addWidget(self.lbl_det_nombre)
        meta_col.addWidget(self.lbl_det_sub)
        meta_col.addWidget(self.lbl_det_vinculo)
        meta_col.addWidget(self.lbl_det_pdf)
        meta_col.addStretch()
        top_ficha.addLayout(meta_col, 1)
        rl.addLayout(top_ficha)

        lbl_dk = QLabel("Desglose por KPI y Ponderación")
        lbl_dk.setProperty("role", "subSectionTitle")
        rl.addWidget(lbl_dk)

        self.tbl_desglose_kpi = QTableWidget(0, 5)
        self.tbl_desglose_kpi.setHorizontalHeaderLabels(["KPI", "Peso", "Evals.", "Promedio", "Estado"])
        self.tbl_desglose_kpi.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_desglose_kpi.verticalHeader().setVisible(False)
        self.tbl_desglose_kpi.verticalHeader().setDefaultSectionSize(34)
        self.tbl_desglose_kpi.setMinimumHeight(140)
        self.tbl_desglose_kpi.setMaximumHeight(220)
        dh = self.tbl_desglose_kpi.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for ci in (1, 2, 3, 4):
            dh.setSectionResizeMode(ci, QHeaderView.ResizeMode.ResizeToContents)
        rl.addWidget(self.tbl_desglose_kpi)

        lbl_fl = QLabel("Faltas / Penalizaciones Frecuentes del Periodo")
        lbl_fl.setProperty("role", "subSectionTitle")
        rl.addWidget(lbl_fl)
        self.tbl_faltas_freq = QTableWidget(0, 3)
        self.tbl_faltas_freq.setHorizontalHeaderLabels(["Falta / Criterio", "Veces", "Descuento"])
        self.tbl_faltas_freq.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_faltas_freq.verticalHeader().setVisible(False)
        self.tbl_faltas_freq.verticalHeader().setDefaultSectionSize(32)
        self.tbl_faltas_freq.setMinimumHeight(140)
        fh = self.tbl_faltas_freq.horizontalHeader()
        fh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        fh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        fh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rl.addWidget(self.tbl_faltas_freq, 1)

        self.right_scroll.setWidget(right_content)
        rc_lay.addWidget(self.right_scroll, 1)

        split.addWidget(right_card)
        split.setStretchFactor(0, 58)
        split.setStretchFactor(1, 42)
        split.setSizes([740, 480])
        lay.addWidget(split, 1)
        return w

    def _configurar_columnas_ranking(self, kpis_activos: List[Dict[str, Any]]) -> None:
        self._ranking_kpi_cols = list(kpis_activos or [])
        headers = ["#", "Colaborador", "Área / Puesto"]
        tooltips = ["Posición", "Nombre completo del colaborador", "Área y puesto del colaborador"]
        for k in self._ranking_kpi_cols:
            cod = str(k.get("codigo") or k.get("nombre") or "KPI").strip()
            nom = str(k.get("nombre") or cod).strip()
            peso = float(k.get("peso_porcentaje") or 0.0)
            headers.append(f"{cod}\n({peso:g}%)")
            tooltips.append(f"{nom} ({peso:g}%)")
        headers.extend(["Final", "Progreso", "Estado", "Cal. PDF"])
        tooltips.extend(["Calificación Final Ponderada", "Barra de Progreso", "Semáforo de Desempeño", "% Calidad PDF (Revisión Formatos)"])

        self.tbl_ranking.setColumnCount(len(headers))
        self.tbl_ranking.setHorizontalHeaderLabels(headers)
        for ci, tip in enumerate(tooltips):
            it_h = self.tbl_ranking.horizontalHeaderItem(ci)
            if it_h is not None:
                it_h.setToolTip(tip)

        hdr = self.tbl_ranking.horizontalHeader()
        hdr.setFixedHeight(38)
        hdr.setMinimumSectionSize(36)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(0, 36)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tbl_ranking.setColumnWidth(1, 205)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.tbl_ranking.setColumnWidth(2, 150)

        idx_kpi_start = 3
        for offset in range(len(self._ranking_kpi_cols)):
            hdr.setSectionResizeMode(idx_kpi_start + offset, QHeaderView.ResizeMode.Fixed)
            self.tbl_ranking.setColumnWidth(idx_kpi_start + offset, 82)

        idx_calif = idx_kpi_start + len(self._ranking_kpi_cols)
        hdr.setSectionResizeMode(idx_calif, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(idx_calif, 78)
        hdr.setSectionResizeMode(idx_calif + 1, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(idx_calif + 1, 92)
        hdr.setSectionResizeMode(idx_calif + 2, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(idx_calif + 2, 88)
        hdr.setSectionResizeMode(idx_calif + 3, QHeaderView.ResizeMode.Fixed)
        self.tbl_ranking.setColumnWidth(idx_calif + 3, 78)

    def _build_tab_captura(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(12)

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
        self.cb_cap_area.setMinimumWidth(220)
        self.cb_cap_area.currentIndexChanged.connect(self._on_cap_area_changed)
        self.cb_cap_emp = QComboBox()
        self.cb_cap_emp.setMinimumWidth(260)
        self.cb_cap_kpi = QComboBox()
        self.cb_cap_kpi.setMinimumWidth(260)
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

        self.lbl_cap_kpi_peso = QLabel("Ponderación del KPI: — · Meta Verde: — · Amarillo: —")
        self.lbl_cap_kpi_peso.setProperty("role", "muted")
        fl.addWidget(self.lbl_cap_kpi_peso)

        self.btn_todo_bien = SecondaryButton("Marcar Todo Bien (100%)")
        self.btn_todo_bien.clicked.connect(self._marcar_todo_bien)
        fl.addWidget(self.btn_todo_bien, 0, Qt.AlignmentFlag.AlignLeft)

        scroll_crit = QScrollArea()
        scroll_crit.setWidgetResizable(True)
        self.crit_container = QWidget()
        self.crit_layout = QVBoxLayout(self.crit_container)
        self.crit_layout.setContentsMargins(6, 6, 6, 6)
        self.crit_layout.setSpacing(6)
        scroll_crit.setWidget(self.crit_container)
        fl.addWidget(scroll_crit, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_limpiar_cap = SecondaryButton("Limpiar")
        self.btn_limpiar_cap.clicked.connect(self._limpiar_formulario_captura)
        self.btn_guardar_eval = PrimaryButton("Guardar Evaluación")
        self.btn_guardar_eval.setMinimumWidth(160)
        self.btn_guardar_eval.clicked.connect(self._guardar_evaluacion)
        btn_row.addWidget(self.btn_limpiar_cap)
        btn_row.addWidget(self.btn_guardar_eval)
        fl.addLayout(btn_row)
        lay.addWidget(form_card, 3)

        prev_card = QFrame()
        prev_card.setProperty("card", True)
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(16, 18, 16, 18)
        pl.setSpacing(10)
        lbl_pv = QLabel("Vista Previa del Cálculo Ponderado en Vivo")
        lbl_pv.setProperty("role", "subSectionTitle")
        lbl_pv.setWordWrap(True)
        lbl_pv.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pl.addWidget(lbl_pv)

        self.ring_captura = KpiRingGauge(158)
        pl.addWidget(self.ring_captura, 0, Qt.AlignmentFlag.AlignHCenter)

        self.badge_captura = StatusBadge("Verde", _semaforo_dot_color("VERDE"))
        pl.addWidget(self.badge_captura, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_cap_impacto_pond = QLabel("Aporte ponderado: —")
        self.lbl_cap_impacto_pond.setStyleSheet("font-size: 13px; font-weight: 600; background: transparent; border: none;")
        self.lbl_cap_impacto_pond.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pl.addWidget(self.lbl_cap_impacto_pond)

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

        self.tbl_historial = QTableWidget(0, 8)
        self.tbl_historial.setHorizontalHeaderLabels([
            "FECHA", "COLABORADOR", "KPI", "REFERENCIA", "PUNTAJE", "EVALUADOR", "OBSERVACIONES", "ACCIONES",
        ])
        self.tbl_historial.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_historial.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_historial.verticalHeader().setVisible(False)
        self.tbl_historial.verticalHeader().setDefaultSectionSize(self._ROW_H_HISTORIAL)
        self.tbl_historial.setShowGrid(False)

        hh = self.tbl_historial.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(0, 96)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tbl_historial.setColumnWidth(1, 190)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(2, 190)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(3, 115)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(4, 82)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(5, 155)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.tbl_historial.setColumnWidth(7, self._W_ACCIONES_COL)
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
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 4)
        lay.setSpacing(8)

        self.cfg_subtabs = QTabWidget()

        # Sub-vista A: Ponderaciones de KPIs y Metas
        sub_a = QWidget()
        la = QVBoxLayout(sub_a)
        la.setContentsMargins(8, 10, 8, 8)
        la.setSpacing(10)

        bar_area = QFrame()
        bar_area.setProperty("card", True)
        ba_l = QHBoxLayout(bar_area)
        ba_l.setContentsMargins(12, 8, 12, 8)
        ba_l.setSpacing(8)
        ba_l.addWidget(QLabel("Área:"))
        self.cmb_cfg_area = QComboBox()
        self.cmb_cfg_area.setMinimumWidth(165)
        self.cmb_cfg_area.currentIndexChanged.connect(lambda _i=0: self._render_cfg_kpis_area())
        ba_l.addWidget(self.cmb_cfg_area)
        self.btn_renombrar_area = SecondaryButton("Renombrar")
        self.btn_renombrar_area.setMinimumWidth(96)
        self.btn_renombrar_area.clicked.connect(self._renombrar_area)
        ba_l.addWidget(self.btn_renombrar_area)
        self.btn_eliminar_area = SecondaryButton("Eliminar Área")
        self.btn_eliminar_area.setMinimumWidth(112)
        self.btn_eliminar_area.clicked.connect(self._eliminar_area)
        ba_l.addWidget(self.btn_eliminar_area)
        ba_l.addSpacing(8)
        self.ed_nueva_area = QLineEdit()
        self.ed_nueva_area.setPlaceholderText("Nueva área (ej. Almacén, Metrología)")
        self.ed_nueva_area.setMinimumWidth(185)
        ba_l.addWidget(self.ed_nueva_area, 1)
        self.chk_copiar_kpis_area = QCheckBox("Copiar KPIs base")
        self.chk_copiar_kpis_area.setChecked(True)
        ba_l.addWidget(self.chk_copiar_kpis_area)
        self.btn_agregar_area = SecondaryButton("+ Nueva Área")
        self.btn_agregar_area.setMinimumWidth(112)
        self.btn_agregar_area.clicked.connect(self._agregar_area)
        ba_l.addWidget(self.btn_agregar_area)
        la.addWidget(bar_area)

        bar_nk = QFrame()
        bar_nk.setProperty("card", True)
        bn_l = QHBoxLayout(bar_nk)
        bn_l.setContentsMargins(12, 8, 12, 8)
        bn_l.setSpacing(8)
        self.ed_nk_nombre = QLineEdit()
        self.ed_nk_nombre.setPlaceholderText("Nuevo KPI para esta área (ej. Exactitud operativa)")
        self.sp_nk_peso = QDoubleSpinBox()
        self.sp_nk_peso.setRange(1.0, 100.0)
        self.sp_nk_peso.setValue(20.0)
        self.sp_nk_peso.setSuffix("%")
        self.sp_nk_meta = QDoubleSpinBox()
        self.sp_nk_meta.setRange(0.0, 100.0)
        self.sp_nk_meta.setValue(90.0)
        self.sp_nk_meta.setPrefix("Verde ≥ ")
        self.sp_nk_amar = QDoubleSpinBox()
        self.sp_nk_amar.setRange(0.0, 100.0)
        self.sp_nk_amar.setValue(75.0)
        self.sp_nk_amar.setPrefix("Amar. ≥ ")
        self.btn_agregar_kpi = SecondaryButton("+ Agregar KPI")
        self.btn_agregar_kpi.clicked.connect(self._agregar_kpi_area)
        bn_l.addWidget(self.ed_nk_nombre, 1)
        bn_l.addWidget(self.sp_nk_peso)
        bn_l.addWidget(self.sp_nk_meta)
        bn_l.addWidget(self.sp_nk_amar)
        bn_l.addWidget(self.btn_agregar_kpi)
        la.addWidget(bar_nk)

        self.tbl_cfg_kpis = QTableWidget(0, 6)
        self.tbl_cfg_kpis.setHorizontalHeaderLabels([
            "Código", "Nombre del KPI", "Ponderación (%)", "Meta Verde (%)", "Umbral Amarillo (%)", "Acciones",
        ])
        self.tbl_cfg_kpis.verticalHeader().setVisible(False)
        self.tbl_cfg_kpis.verticalHeader().setDefaultSectionSize(self._ROW_H_CONFIG)
        self.tbl_cfg_kpis.setMinimumHeight(210)
        kh = self.tbl_cfg_kpis.horizontalHeader()
        kh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_cfg_kpis.setColumnWidth(0, 95)
        kh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for ci, w_c in ((2, 135), (3, 130), (4, 155), (5, 110)):
            kh.setSectionResizeMode(ci, QHeaderView.ResizeMode.Fixed)
            self.tbl_cfg_kpis.setColumnWidth(ci, w_c)
        la.addWidget(self.tbl_cfg_kpis, 1)

        pie_w = QHBoxLayout()
        self.lbl_cfg_suma = QLabel("Suma total: 100.00%")
        self.lbl_cfg_suma.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent; border: none;")
        self.btn_guardar_pesos = PrimaryButton("Guardar Ponderaciones")
        self.btn_guardar_pesos.setMinimumWidth(175)
        self.btn_guardar_pesos.clicked.connect(self._guardar_config_pesos)
        pie_w.addWidget(self.lbl_cfg_suma)
        pie_w.addStretch()
        pie_w.addWidget(self.btn_guardar_pesos)
        la.addLayout(pie_w)

        # Sub-vista B: Faltas y Sub-criterios
        sub_b = QWidget()
        lb = QVBoxLayout(sub_b)
        lb.setContentsMargins(8, 10, 8, 8)
        lb.setSpacing(10)

        bar_flt = QFrame()
        bar_flt.setProperty("card", True)
        bf_l = QHBoxLayout(bar_flt)
        bf_l.setContentsMargins(12, 8, 12, 8)
        bf_l.setSpacing(8)
        bf_l.addWidget(QLabel("KPI:"))
        self.cmb_cfg_crit_kpi = QComboBox()
        self.cmb_cfg_crit_kpi.setMinimumWidth(260)
        self.cmb_cfg_crit_kpi.currentIndexChanged.connect(lambda _i=0: self._render_cfg_criterios())
        bf_l.addWidget(self.cmb_cfg_crit_kpi)
        self.lbl_cfg_crit_suma = QLabel("Suma actual de descuentos: 0%")
        self.lbl_cfg_crit_suma.setProperty("role", "muted")
        bf_l.addWidget(self.lbl_cfg_crit_suma, 1)
        lb.addWidget(bar_flt)

        bar_add_crit = QFrame()
        bar_add_crit.setProperty("card", True)
        ac_l = QHBoxLayout(bar_add_crit)
        ac_l.setContentsMargins(12, 8, 12, 8)
        ac_l.setSpacing(8)
        self.ed_nuevo_crit_nom = QLineEdit()
        self.ed_nuevo_crit_nom.setPlaceholderText("Nueva falta o sub-criterio (ej. Lecturas incorrectas)")
        self.sp_nuevo_crit_pts = QDoubleSpinBox()
        self.sp_nuevo_crit_pts.setRange(1.0, 100.0)
        self.sp_nuevo_crit_pts.setValue(10.0)
        self.sp_nuevo_crit_pts.setSuffix("%")
        self.btn_agregar_crit = SecondaryButton("+ Agregar Falta")
        self.btn_agregar_crit.clicked.connect(self._agregar_criterio)
        ac_l.addWidget(self.ed_nuevo_crit_nom, 1)
        ac_l.addWidget(self.sp_nuevo_crit_pts)
        ac_l.addWidget(self.btn_agregar_crit)
        lb.addWidget(bar_add_crit)

        self.tbl_cfg_criterios = QTableWidget(0, 3)
        self.tbl_cfg_criterios.setHorizontalHeaderLabels(["Falta / Sub-criterio", "Descuento (%)", "ACCIONES"])
        self.tbl_cfg_criterios.verticalHeader().setVisible(False)
        self.tbl_cfg_criterios.verticalHeader().setDefaultSectionSize(self._ROW_H_CONFIG)
        ch = self.tbl_cfg_criterios.horizontalHeader()
        ch.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        ch.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tbl_cfg_criterios.setColumnWidth(1, 120)
        ch.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_cfg_criterios.setColumnWidth(2, self._W_ACCIONES_COL)
        lb.addWidget(self.tbl_cfg_criterios, 1)

        # Sub-vista C: Catálogo de Personal Evaluado
        sub_c = QWidget()
        lc = QVBoxLayout(sub_c)
        lc.setContentsMargins(8, 10, 8, 8)
        lc.setSpacing(10)

        top_per_bar = QHBoxLayout()
        self.lbl_personal_stats = QLabel("Personal registrado: 0 · Técnicos PESA vinculados: 0")
        self.lbl_personal_stats.setProperty("role", "muted")
        self.btn_sync_tecnicos = SecondaryButton("Sincronizar Técnicos")
        self.btn_sync_tecnicos.setMinimumWidth(160)
        self.btn_sync_tecnicos.clicked.connect(self._sincronizar_tecnicos)
        top_per_bar.addWidget(self.lbl_personal_stats, 1)
        top_per_bar.addWidget(self.btn_sync_tecnicos)
        lc.addLayout(top_per_bar)

        self.tbl_personal = QTableWidget(0, 7)
        self.tbl_personal.setHorizontalHeaderLabels([
            "Código", "Nombre Completo", "Área", "Puesto", "Usuario PESA", "Estado", "ACCIONES",
        ])
        self.tbl_personal.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_personal.verticalHeader().setVisible(False)
        self.tbl_personal.verticalHeader().setDefaultSectionSize(self._ROW_H_CONFIG)
        ph = self.tbl_personal.horizontalHeader()
        ph.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_personal.setColumnWidth(0, 108)
        ph.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tbl_personal.setColumnWidth(1, 195)
        ph.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_personal.setColumnWidth(2, 110)
        ph.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tbl_personal.setColumnWidth(3, 135)
        ph.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_personal.setColumnWidth(4, 155)
        ph.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_personal.setColumnWidth(5, 78)
        ph.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.tbl_personal.setColumnWidth(6, self._W_ACCIONES_PERSONAL)
        lc.addWidget(self.tbl_personal, 1)

        add_per_card = QFrame()
        add_per_card.setProperty("card", True)
        ap_l = QHBoxLayout(add_per_card)
        ap_l.setContentsMargins(12, 8, 12, 8)
        ap_l.setSpacing(8)
        self.ed_nuevo_emp_nom = QLineEdit()
        self.ed_nuevo_emp_nom.setPlaceholderText("Nombre completo del colaborador")
        self.cmb_nuevo_emp_area = QComboBox()
        self.cmb_nuevo_emp_area.setMinimumWidth(140)
        self.ed_nuevo_emp_puesto = QLineEdit()
        self.ed_nuevo_emp_puesto.setPlaceholderText("Puesto")
        self.cmb_nuevo_emp_usuario = QComboBox()
        self.cmb_nuevo_emp_usuario.setMinimumWidth(195)
        self.cmb_nuevo_emp_usuario.addItem("Sin cuenta PESA", None)
        self.btn_agregar_emp = PrimaryButton("+ Agregar Colaborador")
        self.btn_agregar_emp.clicked.connect(self._guardar_colaborador)
        self.btn_cancel_emp = SecondaryButton("Cancelar")
        self.btn_cancel_emp.setVisible(False)
        self.btn_cancel_emp.clicked.connect(self._limpiar_form_personal)
        ap_l.addWidget(self.ed_nuevo_emp_nom, 2)
        ap_l.addWidget(self.cmb_nuevo_emp_area)
        ap_l.addWidget(self.ed_nuevo_emp_puesto, 1)
        ap_l.addWidget(self.cmb_nuevo_emp_usuario)
        ap_l.addWidget(self.btn_cancel_emp)
        ap_l.addWidget(self.btn_agregar_emp)
        lc.addWidget(add_per_card)

        self.cfg_subtabs.addTab(sub_a, "Áreas y Ponderaciones")
        self.cfg_subtabs.addTab(sub_b, "Faltas y Sub-criterios")
        self.cfg_subtabs.addTab(sub_c, "Catálogo de Personal Evaluado")
        lay.addWidget(self.cfg_subtabs, 1)
        return w

    # =========================================================================
    # Permisos y Tema
    # =========================================================================
    def _sync_role_permissions(self) -> None:
        is_adm = self._is_admin()
        idx_cfg = self.subtabs.indexOf(self.tab_config_widget)
        if idx_cfg >= 0:
            self.subtabs.setTabVisible(idx_cfg, is_adm)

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
            self._actualizar_suma_pesos()
        except RuntimeError:
            pass

    # =========================================================================
    # SWR + Carga y Acciones 100% Asíncronas en QThreadPool
    # =========================================================================
    def on_tab_activated(self) -> None:
        t0 = time.perf_counter()
        if self._swr.is_stale():
            self.recargar_todo(force_config=not bool(self._config.get("kpis")))
        logger.info("[PERF] KpiGlobalTab activado en %.1f ms", (time.perf_counter() - t0) * 1000.0)

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._resumen = {}
        self._evaluaciones = []

    def stop_background_tasks(self) -> None:
        self._search_timer.stop()
        self._load_seq += 1
        self._action_seq += 1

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

    def _ejecutar_accion_async(
        self,
        action_name: str,
        fn: Callable[[], Any],
        status_msg: str = "Guardando...",
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._action_seq += 1
        seq = self._action_seq
        if meta:
            self._pending_action_meta[seq] = dict(meta)
        self.lbl_status.setText(status_msg)
        QThreadPool.globalInstance().start(_KpiGlobalActionWorker(seq, action_name, fn, self._bridge))

    def _on_action_done(self, seq: int, action_name: str, result: object) -> None:
        meta = self._pending_action_meta.pop(seq, {})
        self.lbl_status.setText("Listo")
        if isinstance(result, dict) and result.get("config"):
            self._aplicar_config(result["config"])
        if action_name in ("crear_eval", "actualizar_eval"):
            self._limpiar_formulario_captura()
            self._swr.invalidate(drop_data=True)
            show_toast(self, "Evaluación guardada correctamente.", level="success")
            self.subtabs.setCurrentIndex(0)
            self.recargar_todo(force_config=False)
        elif action_name == "eliminar_eval":
            eid = meta.get("eval_id")
            if eid is not None:
                self._deleting_eval_ids.discard(int(eid))
                self._evaluaciones = [e for e in self._evaluaciones if str(e.get("id")) != str(eid)]
            self._swr.invalidate(drop_data=True)
            self._render_historial()
            show_toast(self, "Evaluación eliminada.", level="success")
            self.recargar_todo(force_config=False)
        elif action_name == "guardar_config":
            self._swr.invalidate(drop_data=True)
            show_toast(self, "Ponderaciones y configuración guardadas.", level="success")
            self.recargar_todo(force_config=True)
        elif action_name in ("crear_area", "renombrar_area", "eliminar_area"):
            self._swr.invalidate(drop_data=True)
            show_toast(self, "Áreas actualizadas correctamente.", level="success")
            self.recargar_todo(force_config=True)
        elif action_name in ("guardar_personal", "eliminar_personal"):
            self._limpiar_form_personal()
            self._swr.invalidate(drop_data=True)
            show_toast(self, "Catálogo de personal actualizado.", level="success")
            self.recargar_todo(force_config=True)
        elif action_name == "sync_tecnicos":
            self._swr.invalidate(drop_data=True)
            sync_info = result.get("sync") if isinstance(result, dict) else {}
            n_ins = int((sync_info or {}).get("insertados") or 0)
            n_vinc = int((sync_info or {}).get("vinculados") or 0)
            show_toast(self, f"Técnicos sincronizados ({n_vinc} vinculados, {n_ins} nuevos).", level="success")
            self.recargar_todo(force_config=True)

    def _on_action_err(self, seq: int, _action_name: str, err_msg: str) -> None:
        meta = self._pending_action_meta.pop(seq, {})
        eid = meta.get("eval_id")
        if eid is not None:
            self._deleting_eval_ids.discard(int(eid))
            self._render_historial()
        self.lbl_status.setText(f"Error: {err_msg}")
        QMessageBox.warning(self, "Operación rechazada", err_msg)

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
        lider_txt = lideres[0] if len(lideres) == 1 else (mejor.get("texto") or "—")
        full_lider = mejor.get("texto") or lider_txt
        self._kpi_vals["lider"].setText(lider_txt if len(lider_txt) <= 28 else (lider_txt[:25] + "…"))
        self._kpi_vals["lider"].setToolTip(full_lider)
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
        self.cmb_cfg_area.blockSignals(True)
        self.cmb_nuevo_emp_area.blockSignals(True)
        try:
            self.cmb_area.clear()
            self.cmb_area.addItem("Todas las áreas", None)
            self.cb_cap_area.clear()
            self.cmb_cfg_area.clear()
            self.cmb_nuevo_emp_area.clear()
            for a in areas:
                aid = int(a["id"])
                anom = str(a["nombre"])
                self.cmb_area.addItem(anom, aid)
                self.cb_cap_area.addItem(anom, aid)
                self.cmb_cfg_area.addItem(anom, aid)
                self.cmb_nuevo_emp_area.addItem(anom, aid)
            idx_a = self.cmb_area.findData(prev_area)
            self.cmb_area.setCurrentIndex(idx_a if idx_a >= 0 else 0)
        finally:
            self.cmb_area.blockSignals(False)
            self.cb_cap_area.blockSignals(False)
            self.cmb_cfg_area.blockSignals(False)
            self.cmb_nuevo_emp_area.blockSignals(False)

        prev_usr = self.cmb_nuevo_emp_usuario.currentData()
        self.cmb_nuevo_emp_usuario.blockSignals(True)
        try:
            self.cmb_nuevo_emp_usuario.clear()
            self.cmb_nuevo_emp_usuario.addItem("Sin cuenta PESA", None)
            for u in (cfg.get("usuarios_pesa") or []):
                uid = int(u["id"])
                lbl = f"{u.get('nombre_completo') or u.get('usuario')} (@{u.get('usuario','')}) · {u.get('rol','')}"
                self.cmb_nuevo_emp_usuario.addItem(lbl, uid)
            idx_u = self.cmb_nuevo_emp_usuario.findData(prev_usr)
            self.cmb_nuevo_emp_usuario.setCurrentIndex(idx_u if idx_u >= 0 else 0)
        finally:
            self.cmb_nuevo_emp_usuario.blockSignals(False)

        self._on_cap_area_changed()
        self._render_config_all()
        self._sync_role_permissions()

    # =========================================================================
    # Renderizado Tablero, Historial y Subpestañas de Configuración
    # =========================================================================
    def _kpis_activos_filtrados(self) -> List[Dict[str, Any]]:
        area_f = self.cmb_area.currentData()
        return [
            k for k in (self._config.get("kpis") or [])
            if k.get("activo", True) and (area_f is None or int(k.get("area_id") or 0) == int(area_f))
        ]

    def _render_ranking(self, ranking: List[Dict[str, Any]]) -> None:
        kpis_cols = self._kpis_activos_filtrados()
        self.tbl_ranking.setUpdatesEnabled(False)
        try:
            self._configurar_columnas_ranking(kpis_cols)
            self.tbl_ranking.setRowCount(0)
            for row_idx, r in enumerate(ranking):
                self.tbl_ranking.insertRow(row_idx)
                self.tbl_ranking.setRowHeight(row_idx, self._ROW_H_RANKING)
                calif = float(r.get("calificacion") or 0.0)
                sem = str(r.get("semaforo") or "ROJO")
                pdf_pct = r.get("calidad_pdf_pct")
                pdf_txt = f"{float(pdf_pct):.1f}%" if pdf_pct is not None else "—"

                it_pos = QTableWidgetItem(str(r.get("posicion") or row_idx + 1))
                it_pos.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it_pos.setData(Qt.ItemDataRole.UserRole, r)
                self.tbl_ranking.setItem(row_idx, 0, it_pos)
                self.tbl_ranking.setItem(row_idx, 1, QTableWidgetItem(str(r.get("nombre_completo") or "")))
                self.tbl_ranking.setItem(row_idx, 2, QTableWidgetItem(f"{r.get('area','')} · {r.get('puesto','')}"))

                desglose = r.get("desglose_kpis") or {}
                col_c = 3
                for kmeta in kpis_cols:
                    cod = str(kmeta.get("codigo") or "")
                    kd = desglose.get(cod)
                    txt_k = f"{float(kd['promedio']):.1f}%" if isinstance(kd, dict) else "—"
                    it_k = QTableWidgetItem(txt_k)
                    it_k.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_ranking.setItem(row_idx, col_c, it_k)
                    col_c += 1

                it_cal = QTableWidgetItem(f"{calif:.2f}%")
                it_cal.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_ranking.setItem(row_idx, col_c, it_cal)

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
                self.tbl_ranking.setCellWidget(row_idx, col_c + 1, wrap_bar)

                badge = StatusBadge(_semaforo_label(sem), _semaforo_dot_color(sem))
                wrap_b = QWidget()
                bl = QHBoxLayout(wrap_b)
                bl.setContentsMargins(4, 2, 4, 2)
                bl.addWidget(badge)
                self.tbl_ranking.setCellWidget(row_idx, col_c + 2, wrap_b)

                it_pdf = QTableWidgetItem(pdf_txt)
                it_pdf.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_ranking.setItem(row_idx, col_c + 3, it_pdf)
        finally:
            self.tbl_ranking.setUpdatesEnabled(True)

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
        uid_p = person.get("usuario_id")
        if uid_p is not None:
            usr_meta = next((u for u in (self._config.get("usuarios_pesa") or []) if int(u["id"]) == int(uid_p)), None)
            u_txt = f"@{usr_meta.get('usuario')}" if usr_meta else f"ID #{uid_p}"
            self.lbl_det_vinculo.setText(f"Cuenta PESA vinculada ({u_txt})")
            self.lbl_det_vinculo.setVisible(True)
        else:
            self.lbl_det_vinculo.setVisible(False)
        pdf_pct = person.get("calidad_pdf_pct")
        pdf_aud = person.get("calidad_pdf_auditados")
        if pdf_pct is not None:
            self.lbl_det_pdf.setText(f"% Calidad PDF (Revisión Formatos): {float(pdf_pct):.1f}% ({pdf_aud or 0} auditados)")
        else:
            self.lbl_det_pdf.setText("% Calidad PDF (Revisión Formatos): Sin auditorías")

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
        self.tbl_historial.setUpdatesEnabled(False)
        try:
            self.tbl_historial.setRowCount(0)
            for idx, ev in enumerate(self._evaluaciones):
                self.tbl_historial.insertRow(idx)
                self.tbl_historial.setRowHeight(idx, self._ROW_H_HISTORIAL)

                self.tbl_historial.setItem(idx, 0, QTableWidgetItem(str(ev.get("fecha_evento") or "")[:10]))
                self.tbl_historial.setItem(idx, 1, QTableWidgetItem(str(ev.get("empleado_nombre") or "")))
                self.tbl_historial.setItem(idx, 2, QTableWidgetItem(str(ev.get("kpi_nombre") or ev.get("kpi_codigo") or "")))
                self.tbl_historial.setItem(idx, 3, QTableWidgetItem(str(ev.get("referencia_externa") or "—")))

                it_pt = QTableWidgetItem(f"{float(ev.get('puntaje_normalizado') or 0):.1f}%")
                it_pt.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_historial.setItem(idx, 4, it_pt)

                ev_por = str(ev.get("evaluado_por_nombre") or "—")
                if ev.get("evaluado_por_rol"):
                    ev_por = f"{ev_por} ({ev['evaluado_por_rol']})"
                self.tbl_historial.setItem(idx, 5, QTableWidgetItem(ev_por))
                self.tbl_historial.setItem(idx, 6, QTableWidgetItem(str(ev.get("comentario") or "")))

                acc_box = QWidget()
                acc_l = QHBoxLayout(acc_box)
                acc_l.setContentsMargins(4, 4, 4, 4)
                acc_l.setSpacing(6)
                eid_val = int(ev["id"])
                is_deleting = eid_val in self._deleting_eval_ids
                btn_ed = self._make_table_btn("Editar", min_w=72)
                btn_ed.setEnabled(not is_deleting)
                btn_ed.clicked.connect(lambda _c=False, item=dict(ev): self._cargar_para_editar(item))
                acc_l.addWidget(btn_ed)
                if is_adm:
                    btn_del = self._make_table_btn("..." if is_deleting else "Eliminar", min_w=80)
                    btn_del.setEnabled(not is_deleting)
                    btn_del.clicked.connect(
                        lambda _c=False, eid=eid_val, bd=btn_del, be=btn_ed: self._eliminar_evaluacion(eid, bd, be)
                    )
                    acc_l.addWidget(btn_del)
                else:
                    acc_l.addStretch()
                self.tbl_historial.setCellWidget(idx, 7, acc_box)
        finally:
            self.tbl_historial.setUpdatesEnabled(True)

    # =========================================================================
    # Configuración: Sub-vistas A (Ponderaciones), B (Faltas) y C (Personal)
    # =========================================================================
    def _render_config_all(self) -> None:
        self._render_cfg_kpis_area()
        self._sync_cfg_crit_kpi_combo()
        self._render_cfg_personal()

    def _render_cfg_kpis_area(self) -> None:
        area_id = self.cmb_cfg_area.currentData()
        self.tbl_cfg_kpis.setRowCount(0)
        self._cfg_weight_inputs.clear()
        kpis = [
            k for k in (self._config.get("kpis") or [])
            if k.get("activo", True) and (area_id is None or int(k.get("area_id") or 0) == int(area_id))
        ]
        for idx, k in enumerate(kpis):
            kid = int(k["id"])
            self.tbl_cfg_kpis.insertRow(idx)
            self.tbl_cfg_kpis.setRowHeight(idx, self._ROW_H_CONFIG)
            self.tbl_cfg_kpis.setItem(idx, 0, QTableWidgetItem(str(k.get("codigo") or "")))

            ed_nom = QLineEdit(str(k.get("nombre") or ""))
            ed_nom.setFixedHeight(30)
            self.tbl_cfg_kpis.setCellWidget(idx, 1, ed_nom)

            sp_w = QDoubleSpinBox()
            sp_w.setRange(0.0, 100.0)
            sp_w.setDecimals(2)
            sp_w.setValue(float(k.get("peso_porcentaje") or 0.0))
            sp_w.setFixedHeight(30)
            sp_w.valueChanged.connect(self._actualizar_suma_pesos)

            sp_m = QDoubleSpinBox()
            sp_m.setRange(0.0, 100.0)
            sp_m.setValue(float(k.get("meta_objetivo") or 90.0))
            sp_m.setFixedHeight(30)

            sp_u = QDoubleSpinBox()
            sp_u.setRange(0.0, 100.0)
            sp_u.setValue(float(k.get("umbral_amarillo") or 75.0))
            sp_u.setFixedHeight(30)

            self.tbl_cfg_kpis.setCellWidget(idx, 2, sp_w)
            self.tbl_cfg_kpis.setCellWidget(idx, 3, sp_m)
            self.tbl_cfg_kpis.setCellWidget(idx, 4, sp_u)

            q_wrap = QWidget()
            ql = QHBoxLayout(q_wrap)
            ql.setContentsMargins(6, 6, 6, 6)
            btn_q = self._make_table_btn("Quitar", min_w=76)
            btn_q.clicked.connect(lambda _c=False, xid=kid, nom=str(k.get("nombre") or ""): self._quitar_kpi(xid, nom))
            ql.addWidget(btn_q)
            self.tbl_cfg_kpis.setCellWidget(idx, 5, q_wrap)
            self._cfg_weight_inputs[kid] = (ed_nom, sp_w, sp_m, sp_u)

        self._actualizar_suma_pesos()

    def _actualizar_suma_pesos(self) -> None:
        if not self._cfg_weight_inputs:
            self.lbl_cfg_suma.setText("Suma total: 0.00% (agrega KPIs para esta área)")
            self.lbl_cfg_suma.setStyleSheet(
                f"color: {PALETTE.get('text_secondary', '#6E6E73')}; font-size: 13px; font-weight: 700; background: transparent; border: none;"
            )
            self.btn_guardar_pesos.setEnabled(False)
            return

        payload_check = [
            {
                "nombre": ed_nom.text().strip() or f"KPI {kid}",
                "peso_porcentaje": sp_w.value(),
                "meta_objetivo": sp_m.value(),
                "umbral_amarillo": sp_u.value(),
                "activo": True,
            }
            for kid, (ed_nom, sp_w, sp_m, sp_u) in self._cfg_weight_inputs.items()
        ]
        ok, suma, msg = validar_ponderaciones_area(payload_check)
        if ok:
            self.lbl_cfg_suma.setText(f"Suma total: {suma:.2f}% — Cuadrada (100.00%)")
            self.lbl_cfg_suma.setStyleSheet(
                f"color: {PALETTE.get('dot_green', '#34C759')}; font-size: 13px; font-weight: 700; background: transparent; border: none;"
            )
        else:
            self.lbl_cfg_suma.setText(f"Suma total: {suma:.2f}% — {msg}")
            self.lbl_cfg_suma.setStyleSheet(
                f"color: {PALETTE.get('dot_red', '#C8102E')}; font-size: 13px; font-weight: 700; background: transparent; border: none;"
            )
        self.btn_guardar_pesos.setEnabled(ok)

    def _sync_cfg_crit_kpi_combo(self) -> None:
        prev = self.cmb_cfg_crit_kpi.currentData()
        area_by_id = {int(a["id"]): str(a.get("nombre") or "") for a in (self._config.get("areas") or [])}
        kpis = [k for k in (self._config.get("kpis") or []) if k.get("activo", True)]
        self.cmb_cfg_crit_kpi.blockSignals(True)
        try:
            self.cmb_cfg_crit_kpi.clear()
            for k in kpis:
                anom = area_by_id.get(int(k.get("area_id") or 0), "")
                self.cmb_cfg_crit_kpi.addItem(f"{k['nombre']} · {anom} ({float(k.get('peso_porcentaje') or 0):g}%)", int(k["id"]))
            idx = self.cmb_cfg_crit_kpi.findData(prev)
            self.cmb_cfg_crit_kpi.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cmb_cfg_crit_kpi.blockSignals(False)
        self._render_cfg_criterios()

    def _render_cfg_criterios(self) -> None:
        kpi_id = self.cmb_cfg_crit_kpi.currentData()
        self.tbl_cfg_criterios.setRowCount(0)
        self._cfg_crit_inputs.clear()
        kpi = next((k for k in (self._config.get("kpis") or []) if int(k["id"]) == int(kpi_id or 0)), None)
        criterios = [c for c in (kpi.get("criterios") or []) if c.get("activo", True)] if kpi else []
        suma = sum(abs(float(c.get("puntos_maximos") or 0.0)) for c in criterios)
        self.lbl_cfg_crit_suma.setText(f"Faltas activas: {len(criterios)} · Suma de descuentos: {suma:g}%")

        for idx, c in enumerate(criterios):
            cid = int(c["id"])
            self.tbl_cfg_criterios.insertRow(idx)
            self.tbl_cfg_criterios.setRowHeight(idx, self._ROW_H_CONFIG)

            ed_c = QLineEdit(str(c.get("nombre_criterio") or ""))
            ed_c.setFixedHeight(30)
            self.tbl_cfg_criterios.setCellWidget(idx, 0, ed_c)

            sp_c = QDoubleSpinBox()
            sp_c.setRange(1.0, 100.0)
            sp_c.setValue(abs(float(c.get("puntos_maximos") or 10.0)))
            sp_c.setSuffix("%")
            sp_c.setFixedHeight(30)
            self.tbl_cfg_criterios.setCellWidget(idx, 1, sp_c)

            acc = QWidget()
            al = QHBoxLayout(acc)
            al.setContentsMargins(4, 4, 4, 4)
            al.setSpacing(6)
            btn_g = self._make_table_btn("Guardar", min_w=76)
            btn_g.clicked.connect(lambda _c=False, xcid=cid: self._guardar_criterio_existente(xcid))
            btn_q = self._make_table_btn("Quitar", min_w=74)
            btn_q.clicked.connect(lambda _c=False, xcid=cid, nom=str(c.get("nombre_criterio") or ""): self._quitar_criterio(xcid, nom))
            al.addWidget(btn_g)
            al.addWidget(btn_q)
            self.tbl_cfg_criterios.setCellWidget(idx, 2, acc)
            self._cfg_crit_inputs[cid] = (ed_c, sp_c)

    def _render_cfg_personal(self) -> None:
        area_by_id = {int(a["id"]): str(a.get("nombre") or "") for a in (self._config.get("areas") or [])}
        usr_by_id = {int(u["id"]): u for u in (self._config.get("usuarios_pesa") or []) if u.get("id") is not None}
        personal = list(self._config.get("personal") or [])
        n_activos = sum(1 for p in personal if p.get("activo", True))
        n_vinc = sum(1 for p in personal if p.get("activo", True) and p.get("usuario_id") is not None)
        if hasattr(self, "lbl_personal_stats"):
            self.lbl_personal_stats.setText(
                f"Personal registrado: {len(personal)} ({n_activos} activos) · Cuentas PESA vinculadas: {n_vinc}"
            )

        self.tbl_personal.setRowCount(0)
        for idx, emp in enumerate(personal):
            eid = int(emp["id"])
            act = bool(emp.get("activo", True))
            uid_emp = emp.get("usuario_id")
            usr_meta = usr_by_id.get(int(uid_emp)) if uid_emp is not None else None
            if usr_meta:
                badge_usr = "Técnico · Auto" if usr_meta.get("es_tecnico") else str(usr_meta.get("rol") or "PESA")
                usr_txt = f"@{usr_meta.get('usuario')} ({badge_usr})"
            elif uid_emp is not None:
                usr_txt = f"ID #{uid_emp}"
            else:
                usr_txt = "—"

            self.tbl_personal.insertRow(idx)
            self.tbl_personal.setRowHeight(idx, self._ROW_H_CONFIG)
            self.tbl_personal.setItem(idx, 0, QTableWidgetItem(str(emp.get("codigo_empleado") or "")))
            self.tbl_personal.setItem(idx, 1, QTableWidgetItem(str(emp.get("nombre_completo") or "")))
            self.tbl_personal.setItem(idx, 2, QTableWidgetItem(area_by_id.get(int(emp.get("area_id") or 0), "")))
            self.tbl_personal.setItem(idx, 3, QTableWidgetItem(str(emp.get("puesto") or "")))
            self.tbl_personal.setItem(idx, 4, QTableWidgetItem(usr_txt))
            self.tbl_personal.setItem(idx, 5, QTableWidgetItem("Activo" if act else "Inactivo"))

            acc = QWidget()
            al = QHBoxLayout(acc)
            al.setContentsMargins(4, 4, 4, 4)
            al.setSpacing(6)
            btn_ed = self._make_table_btn("Editar", min_w=72)
            btn_ed.clicked.connect(lambda _c=False, item=dict(emp): self._cargar_emp_editar(item))
            btn_tog = self._make_table_btn("Baja" if act else "Alta", min_w=68)
            btn_tog.clicked.connect(lambda _c=False, item=dict(emp): self._toggle_emp_activo(item))
            btn_del = self._make_table_btn("Eliminar", min_w=78)
            btn_del.clicked.connect(lambda _c=False, xid=eid, nom=str(emp.get("nombre_completo") or ""): self._eliminar_colaborador(xid, nom))
            al.addWidget(btn_ed)
            al.addWidget(btn_tog)
            al.addWidget(btn_del)
            self.tbl_personal.setCellWidget(idx, 6, acc)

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
        if kpi:
            self.lbl_cap_kpi_peso.setText(
                f"Ponderación del KPI: {float(kpi.get('peso_porcentaje') or 0):g}%  ·  "
                f"Meta Verde ≥ {float(kpi.get('meta_objetivo') or 90):g}%  ·  "
                f"Amarillo ≥ {float(kpi.get('umbral_amarillo') or 75):g}%"
            )
        else:
            self.lbl_cap_kpi_peso.setText("Ponderación del KPI: —")

        criterios = [c for c in (kpi.get("criterios") or []) if c.get("activo", True)] if kpi else []
        has_crit = len(criterios) > 0
        self.sp_cap_manual.setEnabled(not has_crit)
        self.btn_todo_bien.setVisible(has_crit)

        for c in criterios:
            cid = int(c["id"])
            nom = str(c["nombre_criterio"])
            pts = abs(float(c.get("puntos_maximos") or 0.0))
            chk = QCheckBox(f"{nom}  (-{pts:g}%)")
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
        kpi_id = self.cb_cap_kpi.currentData()
        kpi = next((k for k in (self._config.get("kpis") or []) if int(k["id"]) == int(kpi_id or 0)), None)
        meta_obj = float(kpi.get("meta_objetivo") or 90.0) if kpi else 90.0
        umbral_am = float(kpi.get("umbral_amarillo") or 75.0) if kpi else 75.0
        peso_kpi = float(kpi.get("peso_porcentaje") or 0.0) if kpi else 0.0

        if self._cap_checks:
            selected = [{"nombre_criterio": nom, "puntos_maximos": pts} for _, nom, pts, chk in self._cap_checks if chk.isChecked()]
            puntaje, desc, resumen = calcular_puntaje_desde_criterios(selected)
        else:
            puntaje = round(self.sp_cap_manual.value(), 2)
            desc = round(100.0 - puntaje, 2)
            resumen = "Captura manual (0–100)"
        sem = calcular_semaforo(puntaje, meta_obj, umbral_am)
        self.ring_captura.set_value(puntaje, _semaforo_label(sem), sem)
        self.badge_captura.set_status(_semaforo_label(sem), _semaforo_dot_color(sem))
        aporte = round((puntaje * peso_kpi) / 100.0, 2) if peso_kpi > 0 else 0.0
        self.lbl_cap_impacto_pond.setText(f"Aporte ponderado: {aporte:.2f} / {peso_kpi:g} pts")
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
        edit_id = self._editing_eval_id
        if edit_id is not None:
            self._ejecutar_accion_async(
                "actualizar_eval",
                lambda: self._repo.actualizar_evaluacion(edit_id, payload),
                "Actualizando evaluación...",
            )
        else:
            self._ejecutar_accion_async(
                "crear_eval",
                lambda: self._repo.crear_evaluacion(payload),
                "Guardando evaluación...",
            )

    def _eliminar_evaluacion(
        self,
        eval_id: int,
        btn_del: Optional[QPushButton] = None,
        btn_ed: Optional[QPushButton] = None,
    ) -> None:
        if not self._is_admin():
            QMessageBox.warning(self, "Acceso denegado", "Solo Administrador puede eliminar evaluaciones.")
            return
        eid = int(eval_id)
        if eid in self._deleting_eval_ids:
            return
        resp = QMessageBox.question(
            self,
            "Eliminar evaluación",
            f"¿Eliminar permanentemente la evaluación #{eid}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._deleting_eval_ids.add(eid)
        if btn_del is not None:
            btn_del.setEnabled(False)
            btn_del.setText("...")
        if btn_ed is not None:
            btn_ed.setEnabled(False)
        self._ejecutar_accion_async(
            "eliminar_eval",
            lambda xid=eid: self._repo.eliminar_evaluacion(xid),
            f"Eliminando evaluación #{eid}...",
            meta={"eval_id": eid},
        )

    # =========================================================================
    # Acciones de Configuración Admin-Only (100% asíncronas)
    # =========================================================================
    def _guardar_config_pesos(self) -> None:
        if not self._is_admin():
            return
        items = [
            {
                "id": kid,
                "nombre": ed_nom.text().strip(),
                "peso_porcentaje": sp_w.value(),
                "meta_objetivo": sp_m.value(),
                "umbral_amarillo": sp_u.value(),
                "activo": True,
            }
            for kid, (ed_nom, sp_w, sp_m, sp_u) in self._cfg_weight_inputs.items()
        ]
        ok, _tot, msg = validar_ponderaciones_area(items)
        if not ok:
            QMessageBox.warning(self, "Ponderaciones inválidas", msg)
            return
        self._ejecutar_accion_async(
            "guardar_config",
            lambda: self._repo.guardar_config({"kpis": items}),
            "Guardando ponderaciones...",
        )

    def _agregar_area(self) -> None:
        if not self._is_admin():
            return
        nom = self.ed_nueva_area.text().strip()
        if not nom:
            QMessageBox.warning(self, "Dato requerido", "Escribe el nombre de la nueva área.")
            return
        copiar_base = bool(self.chk_copiar_kpis_area.isChecked())
        self.ed_nueva_area.clear()
        self._ejecutar_accion_async(
            "crear_area",
            lambda: self._repo.crear_area({"nombre": nom, "copiar_kpis_base": copiar_base}),
            f"Creando área '{nom}'...",
        )

    def _renombrar_area(self) -> None:
        if not self._is_admin():
            return
        area_id = self.cmb_cfg_area.currentData()
        cur_nom = self.cmb_cfg_area.currentText().strip()
        if not area_id:
            return
        nuevo_nom, ok = QInputDialog.getText(self, "Renombrar Área", "Nuevo nombre del área:", text=cur_nom)
        nuevo_nom = str(nuevo_nom or "").strip()
        if not ok or not nuevo_nom or nuevo_nom == cur_nom:
            return
        self._ejecutar_accion_async(
            "renombrar_area",
            lambda aid=int(area_id), n=nuevo_nom: self._repo.actualizar_area(aid, {"nombre": n}),
            f"Renombrando área '{cur_nom}'...",
        )

    def _eliminar_area(self) -> None:
        if not self._is_admin():
            return
        area_id = self.cmb_cfg_area.currentData()
        cur_nom = self.cmb_cfg_area.currentText().strip()
        if not area_id:
            return
        resp = QMessageBox.question(
            self,
            "Eliminar Área",
            f"¿Eliminar o desactivar el área '{cur_nom}'?\nSi tiene personal o evaluaciones registradas se marcará como inactiva.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._ejecutar_accion_async(
            "eliminar_area",
            lambda aid=int(area_id): self._repo.eliminar_area(aid),
            f"Eliminando área '{cur_nom}'...",
        )

    def _agregar_kpi_area(self) -> None:
        if not self._is_admin():
            return
        area_id = self.cmb_cfg_area.currentData()
        nom = self.ed_nk_nombre.text().strip()
        if not area_id or not nom:
            QMessageBox.warning(self, "Dato requerido", "Selecciona el área y escribe el nombre del KPI.")
            return
        payload = {
            "nuevo_kpi": {
                "area_id": int(area_id),
                "nombre": nom,
                "peso_porcentaje": self.sp_nk_peso.value(),
                "meta_objetivo": self.sp_nk_meta.value(),
                "umbral_amarillo": self.sp_nk_amar.value(),
            }
        }
        self.ed_nk_nombre.clear()
        self._ejecutar_accion_async("guardar_config", lambda: self._repo.guardar_config(payload), "Agregando KPI...")

    def _quitar_kpi(self, kpi_id: int, nombre: str) -> None:
        if not self._is_admin():
            return
        resp = QMessageBox.question(
            self, "Quitar KPI", f"¿Desactivar el KPI '{nombre}'?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._ejecutar_accion_async(
            "guardar_config",
            lambda: self._repo.guardar_config({"eliminar_kpi_id": int(kpi_id)}),
            "Quitando KPI...",
        )

    def _agregar_criterio(self) -> None:
        if not self._is_admin():
            return
        kpi_id = self.cmb_cfg_crit_kpi.currentData()
        nom = self.ed_nuevo_crit_nom.text().strip()
        if not kpi_id or not nom:
            QMessageBox.warning(self, "Dato requerido", "Selecciona un KPI y escribe la falta/sub-criterio.")
            return
        pts = float(self.sp_nuevo_crit_pts.value())
        self.ed_nuevo_crit_nom.clear()
        self._ejecutar_accion_async(
            "guardar_config",
            lambda: self._repo.guardar_config({"criterios": [{"kpi_id": int(kpi_id), "nombre_criterio": nom, "puntos_maximos": pts, "activo": True}]}),
            "Agregando falta...",
        )

    def _guardar_criterio_existente(self, criterio_id: int) -> None:
        if not self._is_admin():
            return
        kpi_id = self.cmb_cfg_crit_kpi.currentData()
        ed_c, sp_c = self._cfg_crit_inputs[criterio_id]
        nom = ed_c.text().strip()
        if not nom:
            QMessageBox.warning(self, "Dato requerido", "El nombre de la falta no puede estar vacío.")
            return
        pts = float(sp_c.value())
        self._ejecutar_accion_async(
            "guardar_config",
            lambda: self._repo.guardar_config({"criterios": [{"id": int(criterio_id), "kpi_id": int(kpi_id), "nombre_criterio": nom, "puntos_maximos": pts, "activo": True}]}),
            "Actualizando falta...",
        )

    def _quitar_criterio(self, criterio_id: int, nombre: str) -> None:
        if not self._is_admin():
            return
        resp = QMessageBox.question(
            self, "Quitar falta", f"¿Quitar '{nombre}'?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._ejecutar_accion_async(
            "guardar_config",
            lambda: self._repo.guardar_config({"eliminar_criterio_id": int(criterio_id)}),
            "Quitando falta...",
        )

    def _cargar_emp_editar(self, emp: Dict[str, Any]) -> None:
        self._editing_emp_id = int(emp["id"])
        self.ed_nuevo_emp_nom.setText(str(emp.get("nombre_completo") or ""))
        self.ed_nuevo_emp_puesto.setText(str(emp.get("puesto") or ""))
        idx = self.cmb_nuevo_emp_area.findData(int(emp.get("area_id") or 1))
        if idx >= 0:
            self.cmb_nuevo_emp_area.setCurrentIndex(idx)
        idx_u = self.cmb_nuevo_emp_usuario.findData(emp.get("usuario_id"))
        self.cmb_nuevo_emp_usuario.setCurrentIndex(idx_u if idx_u >= 0 else 0)
        self.btn_agregar_emp.setText("Actualizar Colaborador")
        self.btn_cancel_emp.setVisible(True)

    def _limpiar_form_personal(self) -> None:
        self._editing_emp_id = None
        self.ed_nuevo_emp_nom.clear()
        self.ed_nuevo_emp_puesto.clear()
        self.cmb_nuevo_emp_usuario.setCurrentIndex(0)
        self.btn_agregar_emp.setText("+ Agregar Colaborador")
        self.btn_cancel_emp.setVisible(False)

    def _toggle_emp_activo(self, emp: Dict[str, Any]) -> None:
        if not self._is_admin():
            return
        payload = {
            "area_id": int(emp.get("area_id") or 1),
            "nombre_completo": str(emp.get("nombre_completo") or ""),
            "puesto": str(emp.get("puesto") or ""),
            "usuario_id": emp.get("usuario_id"),
            "activo": not bool(emp.get("activo", True)),
        }
        eid = int(emp["id"])
        self._ejecutar_accion_async(
            "guardar_personal",
            lambda p=payload, xid=eid: self._repo.guardar_personal(p, empleado_id=xid),
            "Actualizando estado...",
        )

    def _eliminar_colaborador(self, empleado_id: int, nombre: str) -> None:
        if not self._is_admin():
            return
        resp = QMessageBox.question(
            self,
            "Eliminar colaborador",
            f"¿Eliminar a '{nombre}' del catálogo de KPI Global?\nSi ya tiene evaluaciones históricas se dará de baja lógica.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._ejecutar_accion_async(
            "eliminar_personal",
            lambda xid=int(empleado_id): self._repo.eliminar_personal(xid),
            f"Eliminando colaborador '{nombre}'...",
        )

    def _sincronizar_tecnicos(self) -> None:
        if not self._is_admin():
            return
        self._ejecutar_accion_async(
            "sync_tecnicos",
            lambda: self._repo.sincronizar_tecnicos(),
            "Sincronizando técnicos activos de Servicios PESA...",
        )

    def _guardar_colaborador(self) -> None:
        if not self._is_admin():
            return
        nom = self.ed_nuevo_emp_nom.text().strip()
        puesto = self.ed_nuevo_emp_puesto.text().strip()
        if not nom:
            QMessageBox.warning(self, "Dato requerido", "Escribe el nombre completo del colaborador.")
            return
        area_id = self.cmb_nuevo_emp_area.currentData() or (self._config.get("areas") or [{}])[0].get("id") or 1
        uid = self.cmb_nuevo_emp_usuario.currentData()
        payload = {
            "area_id": int(area_id),
            "nombre_completo": nom,
            "puesto": puesto,
            "usuario_id": int(uid) if uid is not None else None,
            "activo": True,
        }
        edit_eid = self._editing_emp_id
        self._ejecutar_accion_async(
            "guardar_personal",
            lambda p=payload, xid=edit_eid: self._repo.guardar_personal(p, empleado_id=xid),
            "Guardando colaborador...",
        )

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
