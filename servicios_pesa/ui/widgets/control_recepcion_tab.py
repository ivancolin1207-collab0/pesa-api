# -*- coding: utf-8 -*-
"""
control_recepcion_tab.py — Módulo "Control de Recepción" para Windows PyQt6 (v4.1.0).

Reemplaza la hoja manual de Excel con seguimiento automático en tiempo real
desde PostgreSQL, edición en línea por Admin y Recepción, paginación (50 grupos/pág.),
guardado asíncrono sin bloqueos (QThreadPool) y exportación fiel a Excel (.xlsx).

Diseño 100% Apple Minimalista en Modo Claro y Modo Oscuro (cero fondos blancos hardcoded).
"""
from __future__ import annotations

import logging
import math
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import (
    QObject,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.control_recepcion_service import (
    ControlRecepcionDesktopRepo,
    calcular_kpis_control_recepcion,
    exportar_control_recepcion_xlsx,
    filtrar_filas_control_recepcion,
    formatear_fecha_corta_es,
)

logger = logging.getLogger(__name__)

# ── Columnas exactas solicitadas (11 columnas) ────────────────────────────────
_COL_EMPRESA = 0
_COL_SERVICIO = 1
_COL_CANT = 2
_COL_FOLIOS = 3
_COL_RESP = 4
_COL_FACTURA = 5
_COL_CERT_BS = 6
_COL_CONF_OS = 7
_COL_ESCANEADA = 8
_COL_REALIZADAS = 9
_COL_EN_BLANCO = 10

_HEADERS = [
    "Empresa",
    "Tipo de Servicio",
    "Cant. OS",
    "Folio de OS asignados",
    "Responsable",
    "Factura",
    "Certificado de B&S",
    "Confirmación de OS",
    "Check OS escaneada",
    "No. OS realizadas",
    "No. OS en blanco",
]

_ROLE_ROW_KIND = Qt.ItemDataRole.UserRole + 1     # "date_header" | "data"
_ROLE_ROW_DATA = Qt.ItemDataRole.UserRole + 2     # dict fila completa
_ROLE_STATUS_KIND = Qt.ItemDataRole.UserRole + 3  # "pendiente" | "ok" | "na" | "neutral" | "warn"


# ══════════════════════════════════════════════════════════════════════════════
# Workers QThreadPool (cero bloqueo del hilo UI)
# ══════════════════════════════════════════════════════════════════════════════
class _WorkerSignals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)


class _FetchControlTask(QRunnable):
    def __init__(
        self,
        desde: Optional[str],
        hasta: Optional[str],
        limit: int = 1500,
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._desde = desde
        self._hasta = hasta
        self._limit = limit

    def run(self) -> None:
        try:
            data = ControlRecepcionDesktopRepo.fetch_control(
                desde=self._desde,
                hasta=self._hasta,
                limit=self._limit,
            )
            try:
                self.signals.finished.emit(data)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error cargando Control de Recepción")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _PatchControlTask(QRunnable):
    def __init__(self, grupo_key: str, updates: dict[str, Any], updated_by: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._grupo_key = grupo_key
        self._updates = updates
        self._updated_by = updated_by

    def run(self) -> None:
        try:
            res = ControlRecepcionDesktopRepo.patch_grupo(
                grupo_key=self._grupo_key,
                updates=self._updates,
                updated_by=self._updated_by,
            )
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error guardando Control de Recepción (%s)", self._grupo_key)
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _ExportExcelTask(QRunnable):
    def __init__(self, filas: list[dict[str, Any]], output_path: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._filas = filas
        self._output_path = output_path

    def run(self) -> None:
        try:
            out = exportar_control_recepcion_xlsx(self._filas, self._output_path)
            try:
                self.signals.finished.emit(out)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error exportando Control de Recepción a Excel")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


# ══════════════════════════════════════════════════════════════════════════════
# Delegate QPainter ligero (0 QWidgets por celda — Apple Claro & Oscuro)
# ══════════════════════════════════════════════════════════════════════════════
class ControlRecepcionCellDelegate(QStyledItemDelegate):
    """Pinta celdas de alerta (Factura, Certificado B&S), confirmaciones y cabeceras de fecha."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from ui.theme import PALETTE as _P, theme_manager

        is_dark = bool(theme_manager.is_dark)
        kind = index.data(_ROLE_ROW_KIND)
        col = index.column()
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = option.rect
        if kind == "date_header":
            # Fila separadora de fecha (span 11 cols)
            bg = QColor(_P["surface_muted"])
            painter.fillRect(rect, bg)
            painter.setPen(QPen(QColor(_P["border"]), 1))
            painter.drawLine(rect.left(), rect.top(), rect.right(), rect.top())
            painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

            font = QFont(option.font)
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.Bold)
            painter.setFont(font)
            painter.setPen(QColor(_P["text_primary"]))
            painter.drawText(
                rect.adjusted(14, 0, -14, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )
            painter.restore()
            return

        # Fondo base de fila
        is_sel_hover = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        bg_row = QColor(_P["surface_hover"] if is_sel_hover else _P["surface"])
        painter.fillRect(rect, bg_row)

        # Borde inferior sutil
        painter.setPen(QPen(QColor(_P["border"]), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        status_kind = str(index.data(_ROLE_STATUS_KIND) or "")

        # Celdas pill interactivas: Factura (5), Certificado B&S (6), Confirmación (7), Escaneada (8)
        if col in (_COL_FACTURA, _COL_CERT_BS, _COL_CONF_OS, _COL_ESCANEADA):
            pill_rect = QRectF(rect.adjusted(6, 7, -6, -7))
            if status_kind == "pendiente":
                # Alerta roja corporativa sobria y legible tanto en Claro como en Oscuro
                pill_bg = QColor(200, 16, 46, 48) if is_dark else QColor(200, 16, 46, 26)
                pill_border = QColor("#F03E55" if is_dark else "#C8102E")
                fg_color = QColor("#FF6B7F" if is_dark else "#B00D27")
                dot_color = QColor("#F03E55" if is_dark else "#C8102E")
            elif status_kind == "ok":
                pill_bg = QColor(48, 209, 88, 36) if is_dark else QColor(22, 163, 74, 22)
                pill_border = QColor("#30D158" if is_dark else "#16A34A")
                fg_color = QColor("#5CE07E" if is_dark else "#15803D")
                dot_color = QColor("#30D158" if is_dark else "#16A34A")
            elif status_kind == "warn":
                pill_bg = QColor(255, 159, 10, 34) if is_dark else QColor(217, 119, 6, 20)
                pill_border = QColor("#FF9F0A" if is_dark else "#D97706")
                fg_color = QColor("#FFB340" if is_dark else "#B45309")
                dot_color = QColor("#FF9F0A" if is_dark else "#D97706")
            else:  # "na" / neutro
                pill_bg = QColor(_P["surface_muted"])
                pill_border = QColor(_P["border"])
                fg_color = QColor(_P["text_secondary"])
                dot_color = None

            painter.setBrush(pill_bg)
            painter.setPen(QPen(pill_border, 1.0))
            painter.drawRoundedRect(pill_rect, 7.0, 7.0)

            font = QFont(option.font)
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.DemiBold if status_kind != "na" else QFont.Weight.Medium)
            painter.setFont(font)

            if dot_color is not None:
                fm = QFontMetrics(font)
                txt_w = fm.horizontalAdvance(text)
                total_w = min(pill_rect.width() - 10, txt_w + 14)
                start_x = pill_rect.center().x() - total_w / 2.0
                dot_y = pill_rect.center().y() - 3.0
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(dot_color)
                painter.drawEllipse(QRectF(start_x, dot_y, 6.0, 6.0))
                painter.setPen(fg_color)
                txt_rect = QRectF(start_x + 10.0, pill_rect.top(), pill_rect.right() - (start_x + 12.0), pill_rect.height())
                elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(20, int(txt_rect.width())))
                painter.drawText(txt_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
            else:
                painter.setPen(fg_color)
                fm = QFontMetrics(font)
                elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(20, int(pill_rect.width() - 10)))
                painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, elided)

            painter.restore()
            return

        # Celdas de texto / numéricas estándar
        font = QFont(option.font)
        if col in (_COL_CANT, _COL_REALIZADAS, _COL_EN_BLANCO):
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.Bold)
            align = Qt.AlignmentFlag.AlignCenter
            if col == _COL_REALIZADAS and text not in ("0", ""):
                fg = QColor(_P["dot_green"])
            elif col == _COL_EN_BLANCO and text not in ("0", ""):
                fg = QColor(_P["dot_amber"])
            else:
                fg = QColor(_P["text_primary"])
        elif col == _COL_EMPRESA:
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            fg = QColor(_P["text_primary"])
        elif col == _COL_FOLIOS:
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Medium)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            fg = QColor(_P["text_primary"])
        else:
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Normal)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            fg = QColor(_P["text_secondary"])

        painter.setFont(font)
        painter.setPen(fg)
        txt_rect = rect.adjusted(10, 4, -10, -4)
        if col in (_COL_EMPRESA, _COL_SERVICIO, _COL_FOLIOS, _COL_RESP):
            painter.drawText(txt_rect, align | Qt.TextFlag.TextWordWrap, text)
        else:
            painter.drawText(txt_rect, align, text)

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        if index.data(_ROLE_ROW_KIND) == "date_header":
            return QSize(120, 32)
        return QSize(120, 44)


# ══════════════════════════════════════════════════════════════════════════════
# Diálogo compacto de edición en línea (Factura / Certificado B&S / Notas)
# ══════════════════════════════════════════════════════════════════════════════
class _EditarCampoRecepcionDialog(QDialog):
    """Diálogo minimalista Apple Claro/Oscuro para capturar Factura o Certificado de B&S."""

    def __init__(
        self,
        titulo: str,
        subtitulo: str,
        valor_actual: str,
        placeholder: str,
        opciones_rapidas: list[tuple[str, str]],
        notas_actuales: str = "",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(titulo)
        self.setMinimumWidth(420)
        self.setModal(True)
        self._valor_final = valor_actual

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_t = QLabel(titulo)
        lbl_t.setProperty("role", "sectionTitle")
        root.addWidget(lbl_t)

        lbl_sub = QLabel(subtitulo)
        lbl_sub.setProperty("role", "muted")
        lbl_sub.setWordWrap(True)
        root.addWidget(lbl_sub)

        # Botones rápidos de 1 clic
        chips_row = QHBoxLayout()
        chips_row.setSpacing(8)
        for label_btn, val_btn in opciones_rapidas:
            btn = QPushButton(label_btn)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.setProperty("variant", "secondary")
            btn.clicked.connect(lambda _=False, v=val_btn: self._inp_valor.setText(v))
            chips_row.addWidget(btn)
        chips_row.addStretch()
        root.addLayout(chips_row)

        self._inp_valor = QLineEdit()
        self._inp_valor.setFixedHeight(36)
        self._inp_valor.setPlaceholderText(placeholder)
        if valor_actual and valor_actual.upper() != "PENDIENTE":
            self._inp_valor.setText(valor_actual)
        root.addWidget(self._inp_valor)

        lbl_n = QLabel("Notas de recepción (opcional)")
        lbl_n.setProperty("role", "fieldLabel")
        root.addWidget(lbl_n)

        self._inp_notas = QLineEdit()
        self._inp_notas.setFixedHeight(34)
        self._inp_notas.setPlaceholderText("Observaciones administrativas o seguimiento...")
        if notas_actuales:
            self._inp_notas.setText(notas_actuales)
        root.addWidget(self._inp_notas)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.setFixedHeight(36)
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)

        btn_save = QPushButton("Guardar")
        btn_save.setProperty("variant", "primary")
        btn_save.setFixedHeight(36)
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def get_value(self) -> str:
        return self._inp_valor.text().strip()

    def get_notas(self) -> str:
        return self._inp_notas.text().strip()


# ══════════════════════════════════════════════════════════════════════════════
# Tarjeta KPI clicable (Apple Minimalista Claro & Oscuro)
# ══════════════════════════════════════════════════════════════════════════════
class _KpiFilterCard(QFrame):
    clicked = pyqtSignal(str)

    def __init__(self, key: str, title: str, dot_token: str, parent=None):
        super().__init__(parent)
        self._key = key
        self._dot_token = dot_token
        self._active = False
        self.setObjectName(f"kpi_rec_{key}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(78)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._dot = QLabel()
        self._dot.setFixedSize(7, 7)
        top.addWidget(self._dot)

        self._lbl_title = QLabel(title.upper())
        top.addWidget(self._lbl_title, 1)
        lay.addLayout(top)

        self._lbl_val = QLabel("0")
        lay.addWidget(self._lbl_val)

        self.apply_theme()

    def set_value(self, value: int) -> None:
        self._lbl_val.setText(str(int(value)))

    def set_active(self, active: bool) -> None:
        self._active = active
        self.apply_theme()

    def apply_theme(self, _is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        card_bg = _P["surface_muted"] if self._active else _P["surface"]
        brd = _P["brand_accent"] if self._active else _P["border"]
        bw = 2 if self._active else 1
        dot_c = _P.get(self._dot_token, _P["brand_accent"])

        self.setStyleSheet(
            f"QFrame#kpi_rec_{self._key} {{"
            f" background-color: {card_bg};"
            f" border: {bw}px solid {brd};"
            f" border-radius: 10px;"
            f"}}"
        )
        self._dot.setStyleSheet(f"background-color: {dot_c}; border-radius: 3px; border: none;")
        self._lbl_title.setStyleSheet(
            f"font-size: 10px; font-weight: 700; letter-spacing: 0.5px;"
            f" color: {_P['text_secondary']}; background: transparent; border: none;"
        )
        self._lbl_val.setStyleSheet(
            f"font-size: 22px; font-weight: 800; color: {_P['text_primary']};"
            f" background: transparent; border: none;"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._key)
        super().mousePressEvent(event)


# ══════════════════════════════════════════════════════════════════════════════
# ControlRecepcionTab — Pestaña Principal
# ══════════════════════════════════════════════════════════════════════════════
class ControlRecepcionTab(QWidget):
    """Módulo operativo Control de Recepción (exclusivo ADMIN y RECEPCION)."""

    goto_escaneos = pyqtSignal(str)

    PAGE_SIZE = 50

    def __init__(self, parent: Optional[QWidget] = None, auto_load: bool = True):
        super().__init__(parent)
        self.setObjectName("control_recepcion_tab")
        self.setProperty("canvas", True)

        self._pool = QThreadPool.globalInstance()
        self._all_filas: list[dict[str, Any]] = []
        self._filtered_filas: list[dict[str, Any]] = []
        self._preset_fecha: str = "mes"  # hoy | semana | mes | todo
        self._active_kpi: str = ""       # "" | factura | cert_bs | confirmacion | escaneo
        self._current_page: int = 1
        self._total_pages: int = 1
        self._loading: bool = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._apply_local_filters)

        self._build_ui()
        self.apply_theme()

        try:
            from ui.theme import theme_manager
            theme_manager.theme_changed.connect(self.apply_theme)
        except Exception:
            pass

        # Carga inicial diferida para cero freeze al abrir la pestaña
        if auto_load:
            QTimer.singleShot(40, self.refresh)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(12)

        # ── 1. Cabecera con título + acciones ─────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._lbl_title = QLabel("Control de Recepción")
        self._lbl_title.setProperty("role", "pageTitle")
        title_col.addWidget(self._lbl_title)

        self._lbl_sub = QLabel(
            "Seguimiento automático por fecha de Factura, Certificado de B&S, "
            "Confirmación de OS, Escaneo y Conteo de OS realizadas vs. en blanco."
        )
        self._lbl_sub.setProperty("role", "muted")
        title_col.addWidget(self._lbl_sub)
        hdr.addLayout(title_col, 1)

        self._lbl_status = QLabel("")
        self._lbl_status.setProperty("role", "muted")
        hdr.addWidget(self._lbl_status)

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setProperty("variant", "secondary")
        self._btn_refresh.setFixedHeight(36)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self.refresh)
        hdr.addWidget(self._btn_refresh)

        self._btn_export = QPushButton("Exportar Excel (.xlsx)")
        self._btn_export.setProperty("variant", "primary")
        self._btn_export.setFixedHeight(36)
        self._btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_export.clicked.connect(self._on_export_excel)
        hdr.addWidget(self._btn_export)
        root.addLayout(hdr)

        # ── 2. Barra de 4 KPIs clicables ──────────────────────────────────────
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_cards: dict[str, _KpiFilterCard] = {
            "factura": _KpiFilterCard("factura", "Pendientes de Factura", "dot_red", self),
            "cert_bs": _KpiFilterCard("cert_bs", "Certificados B&S Pendientes", "dot_red", self),
            "confirmacion": _KpiFilterCard("confirmacion", "Sin Confirmar OS", "dot_amber", self),
            "escaneo": _KpiFilterCard("escaneo", "Faltan de Escaneo / PDF", "dot_amber", self),
        }
        for card in self._kpi_cards.values():
            card.clicked.connect(self._on_kpi_clicked)
            kpi_row.addWidget(card)
        root.addLayout(kpi_row)

        # ── 3. Barra de filtros rápidos ───────────────────────────────────────
        self._filter_bar = QFrame()
        self._filter_bar.setObjectName("control_rec_filter_bar")
        fb = QHBoxLayout(self._filter_bar)
        fb.setContentsMargins(12, 8, 12, 8)
        fb.setSpacing(8)

        self._preset_btns: dict[str, QPushButton] = {}
        for key, lbl in (("hoy", "Hoy"), ("semana", "Esta Semana"), ("mes", "Este Mes"), ("todo", "Todo")):
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(key == self._preset_fecha)
            b.setFixedHeight(32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._on_preset_clicked(k))
            self._preset_btns[key] = b
            fb.addWidget(b)

        self._chk_solo_pend = QCheckBox("Solo pendientes")
        self._chk_solo_pend.stateChanged.connect(lambda _: self._apply_local_filters())
        fb.addWidget(self._chk_solo_pend)

        self._combo_tecnico = QComboBox()
        self._combo_tecnico.setFixedHeight(32)
        self._combo_tecnico.setMinimumWidth(165)
        self._combo_tecnico.addItem("Todos los responsables", "")
        self._combo_tecnico.currentIndexChanged.connect(lambda _: self._apply_local_filters())
        fb.addWidget(self._combo_tecnico)

        self._inp_search = QLineEdit()
        self._inp_search.setFixedHeight(32)
        self._inp_search.setPlaceholderText("Buscar empresa, folio, servicio, factura...")
        self._inp_search.setClearButtonEnabled(True)
        self._inp_search.textChanged.connect(lambda _: self._search_timer.start())
        fb.addWidget(self._inp_search, 1)

        root.addWidget(self._filter_bar)

        # ── 4. Tabla operativa agrupada por Fecha ─────────────────────────────
        self._table_frame = QFrame()
        self._table_frame.setObjectName("control_rec_table_frame")
        tf_lay = QVBoxLayout(self._table_frame)
        tf_lay.setContentsMargins(0, 0, 0, 0)
        tf_lay.setSpacing(0)

        self._table = QTableWidget(0, len(_HEADERS), self)
        self._table.setHorizontalHeaderLabels(_HEADERS)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.setWordWrap(True)
        self._table.setMouseTracking(True)
        self._table.setProperty("borderless", True)

        self._delegate = ControlRecepcionCellDelegate(self._table)
        self._table.setItemDelegate(self._delegate)
        self._table.cellClicked.connect(self._on_cell_clicked)

        hdr_view = self._table.horizontalHeader()
        hdr_view.setStretchLastSection(False)
        hdr_view.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr_view.setFixedHeight(36)
        hdr_view.setSectionResizeMode(_COL_EMPRESA, QHeaderView.ResizeMode.Stretch)
        hdr_view.setSectionResizeMode(_COL_SERVICIO, QHeaderView.ResizeMode.Interactive)
        hdr_view.setSectionResizeMode(_COL_CANT, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_FOLIOS, QHeaderView.ResizeMode.Stretch)
        hdr_view.setSectionResizeMode(_COL_RESP, QHeaderView.ResizeMode.Interactive)
        hdr_view.setSectionResizeMode(_COL_FACTURA, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_CERT_BS, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_CONF_OS, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_ESCANEADA, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_REALIZADAS, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(_COL_EN_BLANCO, QHeaderView.ResizeMode.Fixed)

        self._table.setColumnWidth(_COL_SERVICIO, 145)
        self._table.setColumnWidth(_COL_CANT, 66)
        self._table.setColumnWidth(_COL_RESP, 130)
        self._table.setColumnWidth(_COL_FACTURA, 118)
        self._table.setColumnWidth(_COL_CERT_BS, 128)
        self._table.setColumnWidth(_COL_CONF_OS, 126)
        self._table.setColumnWidth(_COL_ESCANEADA, 122)
        self._table.setColumnWidth(_COL_REALIZADAS, 92)
        self._table.setColumnWidth(_COL_EN_BLANCO, 92)

        tf_lay.addWidget(self._table, 1)
        root.addWidget(self._table_frame, 1)

        # ── 5. Barra de paginación (50 grupos por página) ─────────────────────
        pag = QHBoxLayout()
        pag.setSpacing(10)
        self._lbl_pag_info = QLabel("0 registros")
        self._lbl_pag_info.setProperty("role", "muted")
        pag.addWidget(self._lbl_pag_info)
        pag.addStretch()

        self._btn_prev = QPushButton("Anterior")
        self._btn_prev.setProperty("variant", "secondary")
        self._btn_prev.setFixedHeight(30)
        self._btn_prev.clicked.connect(self._on_prev_page)
        pag.addWidget(self._btn_prev)

        self._lbl_page = QLabel("Página 1 de 1")
        self._lbl_page.setProperty("role", "fieldLabel")
        pag.addWidget(self._lbl_page)

        self._btn_next = QPushButton("Siguiente")
        self._btn_next.setProperty("variant", "secondary")
        self._btn_next.setFixedHeight(30)
        self._btn_next.clicked.connect(self._on_next_page)
        pag.addWidget(self._btn_next)
        root.addLayout(pag)

    def apply_theme(self, is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        self._filter_bar.setStyleSheet(
            f"QFrame#control_rec_filter_bar {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border']};"
            f" border-radius: 10px;"
            f"}}"
        )
        self._table_frame.setStyleSheet(
            f"QFrame#control_rec_table_frame {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border']};"
            f" border-radius: 10px;"
            f"}}"
        )
        for key, btn in self._preset_btns.items():
            active = (key == self._preset_fecha)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['brand_accent']}; color: #FFFFFF;"
                    f" border: 1px solid {_P['brand_accent']}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 700; padding: 0 12px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                    f" border: 1px solid {_P['border']}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 600; padding: 0 12px; }}"
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
                )
        for card in self._kpi_cards.values():
            card.apply_theme(is_dark)
        if hasattr(self, "_table"):
            self._table.viewport().update()

    # ── Rango de fecha y carga asíncrona ──────────────────────────────────────
    def _get_date_range(self) -> tuple[Optional[str], Optional[str]]:
        hoy = date.today()
        if self._preset_fecha == "hoy":
            return hoy.isoformat(), hoy.isoformat()
        if self._preset_fecha == "semana":
            ini = hoy - timedelta(days=hoy.weekday())
            return ini.isoformat(), hoy.isoformat()
        if self._preset_fecha == "mes":
            ini = hoy.replace(day=1)
            return ini.isoformat(), hoy.isoformat()
        return None, None

    def _on_preset_clicked(self, key: str) -> None:
        self._preset_fecha = key
        for k, b in self._preset_btns.items():
            b.setChecked(k == key)
        self.apply_theme()
        self.refresh()

    def _on_kpi_clicked(self, key: str) -> None:
        self._active_kpi = "" if self._active_kpi == key else key
        for k, card in self._kpi_cards.items():
            card.set_active(k == self._active_kpi)
        self._current_page = 1
        self._apply_local_filters()

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._btn_refresh.setEnabled(False)
        self._lbl_status.setText("Cargando...")
        desde, hasta = self._get_date_range()
        task = _FetchControlTask(desde=desde, hasta=hasta)
        task.signals.finished.connect(self._on_fetch_ok)
        task.signals.error.connect(self._on_fetch_err)
        self._pool.start(task)

    def _on_fetch_ok(self, data: dict[str, Any]) -> None:
        self._loading = False
        self._btn_refresh.setEnabled(True)
        self._all_filas = list(data.get("filas") or [])
        self._lbl_status.setText(f"{len(self._all_filas)} grupos cargados")

        # Actualizar combo de responsables preservando selección
        cur_tec = self._combo_tecnico.currentData() or ""
        self._combo_tecnico.blockSignals(True)
        self._combo_tecnico.clear()
        self._combo_tecnico.addItem("Todos los responsables", "")
        for t in data.get("tecnicos") or []:
            self._combo_tecnico.addItem(str(t), str(t))
        idx = self._combo_tecnico.findData(cur_tec)
        self._combo_tecnico.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo_tecnico.blockSignals(False)

        self._update_kpis(data.get("kpis") or calcular_kpis_control_recepcion(self._all_filas))
        self._current_page = 1
        self._apply_local_filters()

    def _on_fetch_err(self, err: str) -> None:
        self._loading = False
        self._btn_refresh.setEnabled(True)
        self._lbl_status.setText("Error al cargar")
        logger.error("ControlRecepcionTab fetch error: %s", err)

    def _update_kpis(self, kpis: dict[str, int]) -> None:
        self._kpi_cards["factura"].set_value(kpis.get("pendientes_factura", 0))
        self._kpi_cards["cert_bs"].set_value(kpis.get("certificados_bs_pendientes", 0))
        self._kpi_cards["confirmacion"].set_value(kpis.get("sin_confirmar_os", 0))
        self._kpi_cards["escaneo"].set_value(kpis.get("faltan_escaneo", 0))

    def _apply_local_filters(self) -> None:
        q = self._inp_search.text().strip()
        solo_pend = self._chk_solo_pend.isChecked()
        tec = str(self._combo_tecnico.currentData() or "")
        self._filtered_filas = filtrar_filas_control_recepcion(
            self._all_filas,
            q=q,
            solo_pendientes=solo_pend,
            tecnico=tec,
            kpi_filter=self._active_kpi,
        )
        self._total_pages = max(1, math.ceil(len(self._filtered_filas) / self.PAGE_SIZE))
        if self._current_page > self._total_pages:
            self._current_page = self._total_pages
        self._render_current_page()

    def set_filas_for_test(self, filas: list[dict[str, Any]]) -> None:
        """Permite inyectar filas en pruebas offscreen sin conexión a PostgreSQL."""
        self._all_filas = list(filas)
        self._update_kpis(calcular_kpis_control_recepcion(self._all_filas))
        self._current_page = 1
        self._apply_local_filters()

    # ── Renderizado sin parpadeo (50 grupos/página agrupados por fecha) ───────
    def _render_current_page(self) -> None:
        start = (self._current_page - 1) * self.PAGE_SIZE
        end = start + self.PAGE_SIZE
        page_slice = self._filtered_filas[start:end]

        por_fecha: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        for f in page_slice:
            por_fecha.setdefault(f.get("fecha") or "Sin fecha", []).append(f)

        total_visual_rows = sum(1 + len(g) for g in por_fecha.values())

        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.clearSpans()
            self._table.setRowCount(total_visual_rows)

            r_idx = 0
            for fecha_iso, grupo in por_fecha.items():
                fecha_corta = grupo[0].get("fecha_corta") or formatear_fecha_corta_es(fecha_iso)
                os_dia = sum(int(x.get("cantidad_asignadas") or 0) for x in grupo)
                realizadas_dia = sum(int(x.get("no_os_realizadas") or 0) for x in grupo)
                hdr_txt = f"Fecha · {fecha_corta}   ({fecha_iso})   —   {len(grupo)} registro(s) · {os_dia} OS asignadas · {realizadas_dia} realizadas"

                hdr_item = QTableWidgetItem(hdr_txt)
                hdr_item.setData(_ROLE_ROW_KIND, "date_header")
                hdr_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self._table.setItem(r_idx, 0, hdr_item)
                self._table.setSpan(r_idx, 0, 1, len(_HEADERS))
                self._table.setRowHeight(r_idx, 32)
                r_idx += 1

                for f in grupo:
                    self._populate_data_row(r_idx, f)
                    r_idx += 1
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()

        total_f = len(self._filtered_filas)
        self._lbl_pag_info.setText(
            f"Mostrando {len(page_slice)} de {total_f} grupo(s) · Total en período: {len(self._all_filas)}"
        )
        self._lbl_page.setText(f"Página {self._current_page} de {self._total_pages}")
        self._btn_prev.setEnabled(self._current_page > 1)
        self._btn_next.setEnabled(self._current_page < self._total_pages)

    def _populate_data_row(self, r_idx: int, f: dict[str, Any]) -> None:
        factura_raw = str(f.get("factura") or "PENDIENTE").strip()
        fact_pend = factura_raw.upper() == "PENDIENTE"
        fact_na = factura_raw.upper() == "N/A"
        fact_disp = "Pendiente" if fact_pend else factura_raw
        fact_kind = "pendiente" if fact_pend else ("na" if fact_na else "ok")

        cert_raw = str(f.get("certificado_bs") or "N/A").strip()
        cert_pend = cert_raw.upper() == "PENDIENTE"
        cert_na = cert_raw.upper() == "N/A"
        cert_disp = "Pendiente" if cert_pend else cert_raw
        cert_kind = "pendiente" if cert_pend else ("na" if cert_na else "ok")

        conf_ok = bool(f.get("confirmacion_os"))
        conf_disp = "Confirmada" if conf_ok else "Sin confirmar"
        conf_kind = "ok" if conf_ok else "warn"

        esc_ok = bool(f.get("check_os_escaneada"))
        esc_lbl = str(f.get("check_os_escaneada_label") or "0/0")
        esc_disp = f"Completa ({esc_lbl})" if esc_ok else f"Falta ({esc_lbl})"
        esc_kind = "ok" if esc_ok else "warn"

        cells = [
            (_COL_EMPRESA, str(f.get("empresa") or ""), ""),
            (_COL_SERVICIO, str(f.get("tipo_servicio") or ""), ""),
            (_COL_CANT, str(int(f.get("cantidad_asignadas") or 0)), ""),
            (_COL_FOLIOS, str(f.get("folios_asignados") or ""), ""),
            (_COL_RESP, str(f.get("responsable") or ""), ""),
            (_COL_FACTURA, fact_disp, fact_kind),
            (_COL_CERT_BS, cert_disp, cert_kind),
            (_COL_CONF_OS, conf_disp, conf_kind),
            (_COL_ESCANEADA, esc_disp, esc_kind),
            (_COL_REALIZADAS, str(int(f.get("no_os_realizadas") or 0)), ""),
            (_COL_EN_BLANCO, str(int(f.get("no_os_en_blanco") or 0)), ""),
        ]

        for col_i, txt, st_kind in cells:
            it = QTableWidgetItem(txt)
            it.setData(_ROLE_ROW_KIND, "data")
            it.setData(_ROLE_ROW_DATA, f)
            if st_kind:
                it.setData(_ROLE_STATUS_KIND, st_kind)
            if col_i == _COL_FACTURA:
                it.setToolTip("Clic para capturar número de factura o cambiar estatus" + (f"\nNotas: {f.get('notas_recepcion')}" if f.get("notas_recepcion") else ""))
            elif col_i == _COL_CERT_BS:
                it.setToolTip("Clic para capturar folio o marcar Entregado / N/A")
            elif col_i == _COL_CONF_OS:
                if conf_ok and f.get("confirmacion_os_por"):
                    it.setToolTip(f"Confirmada por {f.get('confirmacion_os_por')} ({f.get('confirmacion_os_fecha')})\nClic para desmarcar")
                else:
                    it.setToolTip("Clic para confirmar recepción de OS en 1 toque")
            elif col_i == _COL_ESCANEADA:
                it.setToolTip("Clic para adjuntar escaneo o alternar validación manual")
            elif col_i == _COL_EN_BLANCO:
                it.setToolTip(str(f.get("en_blanco_desglose") or ""))
            elif col_i == _COL_FOLIOS:
                it.setToolTip(", ".join(f.get("folios_lista") or []))
            self._table.setItem(r_idx, col_i, it)

        self._table.setRowHeight(r_idx, 46)

    # ── Edición en línea (Factura, Certificado B&S, Confirmación, Escaneo) ────
    def _current_user_name(self) -> str:
        try:
            from auth.session_context import session
            if session and session.is_authenticated:
                return session.nombre_completo or session.username or "Recepción"
        except Exception:
            pass
        return "Recepción"

    def _on_cell_clicked(self, row: int, col: int) -> None:
        item = self._table.item(row, col)
        if not item or item.data(_ROLE_ROW_KIND) != "data":
            return
        fila = item.data(_ROLE_ROW_DATA)
        if not isinstance(fila, dict):
            return
        gkey = str(fila.get("grupo_key") or "").strip()
        if not gkey:
            return

        if col == _COL_FACTURA:
            dlg = _EditarCampoRecepcionDialog(
                titulo=f"Factura — {fila.get('folios_asignados')}",
                subtitulo=f"Cliente: {fila.get('empresa')} · Responsable: {fila.get('responsable')}",
                valor_actual=str(fila.get("factura") or "PENDIENTE"),
                placeholder="Ej: F-12345 o Facturada",
                opciones_rapidas=[
                    ("Facturada", "FACTURADA"),
                    ("Pendiente", "PENDIENTE"),
                    ("N/A", "N/A"),
                ],
                notas_actuales=str(fila.get("notas_recepcion") or ""),
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                nuevo = dlg.get_value() or "PENDIENTE"
                notas = dlg.get_notas()
                self._apply_optimistic_and_save(
                    fila,
                    {"factura_estatus": nuevo, "notas_recepcion": notas},
                )

        elif col == _COL_CERT_BS:
            dlg = _EditarCampoRecepcionDialog(
                titulo=f"Certificado de B&S — {fila.get('folios_asignados')}",
                subtitulo=f"Servicio: {fila.get('tipo_servicio')} · Cliente: {fila.get('empresa')}",
                valor_actual=str(fila.get("certificado_bs") or "N/A"),
                placeholder="Folio de certificado o Entregado",
                opciones_rapidas=[
                    ("Entregado", "ENTREGADO"),
                    ("Pendiente", "PENDIENTE"),
                    ("N/A", "N/A"),
                ],
                notas_actuales=str(fila.get("notas_recepcion") or ""),
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                nuevo = dlg.get_value() or ("PENDIENTE" if fila.get("certificado_bs_aplica") else "N/A")
                notas = dlg.get_notas()
                self._apply_optimistic_and_save(
                    fila,
                    {"certificado_bs": nuevo, "notas_recepcion": notas},
                )

        elif col == _COL_CONF_OS:
            nuevo_conf = not bool(fila.get("confirmacion_os"))
            self._apply_optimistic_and_save(fila, {"confirmacion_os": nuevo_conf})

        elif col == _COL_ESCANEADA:
            folios = fila.get("folios_lista") or []
            folio_ref = str(folios[0]) if folios else gkey
            es_fisico = "fisic" in str(fila.get("modalidad") or "").lower()
            if not bool(fila.get("check_os_escaneada")) and es_fisico:
                resp = QMessageBox.question(
                    self,
                    "OS Física sin Escaneo",
                    f"El grupo {fila.get('folios_asignados')} aún no tiene escaneo completo ({fila.get('check_os_escaneada_label')}).\n\n"
                    "¿Deseas ir a 'Adjuntar Escaneo' ahora?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if resp == QMessageBox.StandardButton.Yes:
                    self.goto_escaneos.emit(folio_ref)
                    return
            # Toggle override manual si el usuario lo desea
            nuevo_chk = not bool(fila.get("check_os_escaneada"))
            self._apply_optimistic_and_save(fila, {"check_escaneada_manual": nuevo_chk})

    def _apply_optimistic_and_save(self, fila: dict[str, Any], updates: dict[str, Any]) -> None:
        gkey = str(fila.get("grupo_key") or "").strip()
        user_name = self._current_user_name()

        # Actualización optimista inmediata en memoria (respuesta instantánea en UI)
        if "factura_estatus" in updates:
            val = str(updates["factura_estatus"]).strip() or "PENDIENTE"
            fila["factura"] = val
            fila["factura_pendiente"] = val.upper() == "PENDIENTE"
        if "certificado_bs" in updates:
            val = str(updates["certificado_bs"]).strip() or ("PENDIENTE" if fila.get("certificado_bs_aplica") else "N/A")
            fila["certificado_bs"] = val
            fila["certificado_bs_pendiente"] = val.upper() == "PENDIENTE"
        if "confirmacion_os" in updates:
            fila["confirmacion_os"] = bool(updates["confirmacion_os"])
            fila["confirmacion_os_por"] = user_name if fila["confirmacion_os"] else ""
        if "check_escaneada_manual" in updates:
            fila["check_escaneada_manual"] = updates["check_escaneada_manual"]
            fila["check_os_escaneada"] = bool(updates["check_escaneada_manual"])
        if "notas_recepcion" in updates:
            fila["notas_recepcion"] = str(updates["notas_recepcion"] or "")

        self._update_kpis(calcular_kpis_control_recepcion(self._all_filas))
        self._render_current_page()
        self._lbl_status.setText(f"Guardando {gkey}...")

        task = _PatchControlTask(gkey, updates, user_name)
        task.signals.finished.connect(lambda _res, k=gkey: self._lbl_status.setText(f"Guardado ({k})"))
        task.signals.error.connect(self._on_patch_err)
        self._pool.start(task)

    def _on_patch_err(self, err: str) -> None:
        self._lbl_status.setText("Error al guardar")
        QMessageBox.warning(self, "Error de guardado", f"No se pudo guardar el cambio en BD:\n{err}")

    # ── Paginación ────────────────────────────────────────────────────────────
    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self._render_current_page()

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self._render_current_page()

    # ── Exportación Excel (.xlsx) ─────────────────────────────────────────────
    def _on_export_excel(self) -> None:
        filas_exp = self._filtered_filas or self._all_filas
        if not filas_exp:
            QMessageBox.information(self, "Sin registros", "No hay filas visibles para exportar a Excel.")
            return

        default_name = str(Path.home() / "Desktop" / f"Control_Recepcion_PESA_{date.today().isoformat()}.xlsx")
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Control de Recepción a Excel",
            default_name,
            "Libro de Excel (*.xlsx)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".xlsx"):
            dest_path += ".xlsx"

        self._btn_export.setEnabled(False)
        self._lbl_status.setText("Generando Excel (.xlsx)...")
        task = _ExportExcelTask(list(filas_exp), dest_path)
        task.signals.finished.connect(self._on_export_ok)
        task.signals.error.connect(self._on_export_err)
        self._pool.start(task)

    def _on_export_ok(self, out_path: str) -> None:
        self._btn_export.setEnabled(True)
        self._lbl_status.setText("Excel exportado")
        QMessageBox.information(
            self,
            "Excel Exportado",
            f"Archivo de Control de Recepción guardado correctamente en:\n\n{out_path}",
        )

    def _on_export_err(self, err: str) -> None:
        self._btn_export.setEnabled(True)
        self._lbl_status.setText("Error exportando Excel")
        QMessageBox.critical(self, "Error al exportar", f"No se pudo generar el archivo .xlsx:\n{err}")
