# -*- coding: utf-8 -*-
"""
ui/tabs/kpi_global_tab.py — Módulo `KPI Global` Multi-Puesto y Multi-Rama.

Fuente oficial:
  Matriz de Competencias y KPIs por Puesto - Básculas PESA (.xlsx)

Arquitectura:
  - 100% no bloqueante (`QThreadPool` + `SwrCache`, cero I/O en hilo gráfico).
  - Estética Apple/Linear Dual (Modo Claro y Modo Oscuro, cero colores chillones, bordes neutros sin foco).
  - Helper recursivo `_clear_layout(layout)` en toda reconstrucción dinámica (0 `NoneType deleteLater`).
  - RBAC estricto: ADMIN, LOGISTICA y RECEPCION acceden (`TECNICO` oculto + 403);
    edición de Matriz, Puestos, Ramas, Criterios, Personal, Importación Excel y borrado: SOLO ADMIN.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QDate, QEvent, QObject, QRectF, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import es_admin, puede_acceder_kpi_global, session
from services.kpi_global_service import ahora_mexico_naive, normalizar_nombre_clave
from services.kpi_matriz_engine import (
    KpiMatrizDesktopRepo,
    calcular_evaluacion_puesto,
    construir_estado_colaborador,
)
from services.ui_perf import SwrCache
from ui.dialogs.kpi_matriz_dialogs import (
    AsignarPuestosRamasDialog,
    CriterioRubricaDialog,
    EvidenciaFoliosErpDialog,
    GestionarMetricasDialog,
    MedidorFormDialog,
    PersonalPuestosDialog,
    PuestoDialog,
    RamaDialog,
)
from ui.theme import PALETTE, show_toast, theme_manager
from ui.widgets.kpi_charts import (
    KpiBulletBarWidget,
    KpiPillarRingWidget,
    KpiTrendChartWidget,
)
from ui.widgets.organigrama_canvas import OrganigramaTabWidget

try:
    from kpi_telemetria_engine import calcular_kpi_numerico as _calc_kpi_numerico
except Exception:
    _calc_kpi_numerico = None

logger = logging.getLogger("ui.kpi_global_tab")


def _clear_layout(layout) -> None:
    """Limpia recursivamente widgets, sublayouts y spacers sin invocar deleteLater() sobre None."""
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        else:
            child_layout = item.layout()
            if child_layout is not None:
                _clear_layout(child_layout)


def _theme_colors() -> Dict[str, str]:
    is_dark = bool(getattr(theme_manager, "is_dark", False))
    p = dict(PALETTE)
    return {
        "is_dark": "1" if is_dark else "0",
        "canvas": p.get("canvas", "#0E1117" if is_dark else "#F5F6F9"),
        "surface": p.get("surface", "#151922" if is_dark else "#FFFFFF"),
        "elevated": p.get("surface_elevated", "#1C2230" if is_dark else "#F8FAFC"),
        "muted": p.get("surface_muted", "#1C2230" if is_dark else "#F1F5F9"),
        "border": p.get("border", "#232938" if is_dark else "#E6E8EF"),
        "border_strong": p.get("border_strong", "#334155" if is_dark else "#CBD5E1"),
        "divider": p.get("divider", "#1F2633" if is_dark else "#EEF2F6"),
        "tp": p.get("text_primary", "#F3F4F6" if is_dark else "#111827"),
        "ts": p.get("text_secondary", "#9CA3AF" if is_dark else "#64748B"),
        "tt": p.get("text_tertiary", "#64748B" if is_dark else "#94A3B8"),
        "inp": "#1C2230" if is_dark else "#FFFFFF",
        "brand": "#C8102E",
        "brand_hover": "#A60D26",
        "sel_bg": "#1E2533" if is_dark else "#F1F5F9",
        "sel_fg": "#F8FAFC" if is_dark else "#111827",
        "sel_brd": "#334155" if is_dark else "#94A3B8",
        "dark_btn": "#F8FAFC" if is_dark else "#18181B",
        "dark_btn_hover": "#E2E8F0" if is_dark else "#27272A",
        "dark_btn_fg": "#0F172A" if is_dark else "#FFFFFF",
        "cobalt": "#60A5FA" if is_dark else "#2563EB",
        "cobalt_bg": "#172554" if is_dark else "#EFF6FF",
        "cobalt_fg": "#93C5FD" if is_dark else "#1D4ED8",
        "green": "#22C55E" if is_dark else "#16A34A",
        "green_bg": "#112A1D" if is_dark else "#DCFCE7",
        "green_fg": "#4ADE80" if is_dark else "#15803D",
        "amber": "#FBBF24" if is_dark else "#D97706",
        "amber_bg": "#2B2210" if is_dark else "#FEF3C7",
        "amber_fg": "#FCD34D" if is_dark else "#B45309",
        "red": "#F87171" if is_dark else "#C8102E",
        "red_bg": "#2E1519" if is_dark else "#FEE2E2",
        "red_fg": "#FCA5A5" if is_dark else "#B91C1C",
    }


def _make_hline(c: Dict[str, str], parent: Optional[QWidget] = None) -> QFrame:
    ln = QFrame(parent if isinstance(parent, QWidget) else None)
    ln.setProperty("pesa_skip_qss_adapt", True)
    ln.setFixedHeight(1)
    ln.setFrameShape(QFrame.Shape.NoFrame)
    ln.setStyleSheet(f"QFrame {{ background-color: {c['divider']}; border: none; max-height: 1px; min-height: 1px; }}")
    return ln


class _LinearTrackBar(QWidget):
    """Barra de progreso vectorial de 4px (simple o bicolor para objetividad)."""

    def __init__(self, height_px: int = 4, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._pct: float = 0.0
        self._pct_b: Optional[float] = None
        self._col_a: str = "#64748B"
        self._col_b: str = "#94A3B8"
        self._show_fill: bool = False
        self.setFixedHeight(int(height_px))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_bar(
        self,
        pct: Optional[float],
        color_hex: str,
        *,
        bicolor_pct_b: Optional[float] = None,
        color_b_hex: Optional[str] = None,
    ) -> None:
        if pct is None:
            self._show_fill = False
            self._pct = 0.0
            self._pct_b = None
        else:
            self._show_fill = True
            self._pct = max(0.0, min(100.0, float(pct)))
            self._col_a = color_hex
            self._pct_b = max(0.0, min(100.0, float(bicolor_pct_b))) if bicolor_pct_b is not None else None
            self._col_b = color_b_hex or color_hex
        self.update()

    def paintEvent(self, _event) -> None:
        c = _theme_colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        if w <= 2 or h <= 0:
            p.end()
            return
        r = h / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(c["divider"])))
        p.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)

        if self._show_fill and self._pct_b is not None:
            w_a = w * (self._pct / 100.0)
            if w_a > 1.0:
                p.setBrush(QBrush(QColor(self._col_a)))
                p.drawRoundedRect(QRectF(0.0, 0.0, min(w, w_a), h), r, r)
            w_b = w * (self._pct_b / 100.0)
            if w_b > 1.0 and w_a < w - 1.0:
                start_x = min(w - 1.0, max(0.0, w_a + 1.5 if w_a > 1.0 else 0.0))
                p.setBrush(QBrush(QColor(self._col_b)))
                p.drawRoundedRect(QRectF(start_x, 0.0, max(0.0, w - start_x), h), r, r)
        elif self._show_fill and self._pct > 0.0:
            fw = max(h, w * (self._pct / 100.0))
            p.setBrush(QBrush(QColor(self._col_a)))
            p.drawRoundedRect(QRectF(0.0, 0.0, min(w, fw), h), r, r)
        p.end()


class _MiniPctBarCell(QWidget):
    """Celda compacta para tabla Ranking: porcentaje tabular + barra limpia de 4px."""

    def __init__(
        self,
        pct: Optional[float],
        sub_txt: str,
        color_hex: str,
        c: Dict[str, str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        lbl_p = QLabel(f"{float(pct):.1f}%" if pct is not None else "—")
        lbl_p.setStyleSheet(
            f"color: {c['tp'] if pct is not None else c['ts']}; font-size: 12.5px; font-weight: 700; background: transparent;"
        )
        top.addWidget(lbl_p)
        if sub_txt:
            lbl_s = QLabel(sub_txt)
            lbl_s.setStyleSheet(f"color: {c['ts']}; font-size: 10.5px; font-weight: 600; background: transparent;")
            top.addStretch(1)
            top.addWidget(lbl_s)
        else:
            top.addStretch(1)
        lay.addLayout(top)

        bar = _LinearTrackBar(4, self)
        bar.set_bar(float(pct) if pct is not None else None, color_hex)
        lay.addWidget(bar)


def _sem_colors(sem: str, c: Dict[str, str]) -> tuple[str, str, str]:
    s = str(sem or "").upper()
    if s == "VERDE":
        return c["green_bg"], c["green_fg"], c["green"]
    if s == "AMARILLO":
        return c["amber_bg"], c["amber_fg"], c["amber"]
    if s == "SIN_DATOS":
        return c["muted"], c["ts"], c["ts"]
    return c["red_bg"], c["red_fg"], c["red"]


def _sem_label(sem: str) -> str:
    s = str(sem or "").upper()
    if s == "VERDE":
        return "Verde · Meta"
    if s == "AMARILLO":
        return "Amarillo · Mejora"
    if s == "SIN_DATOS":
        return "Pendiente"
    return "Rojo · Prioritario"


def _parse_rubrica(criterio: Dict[str, Any]) -> Dict[str, Any]:
    raw = criterio.get("rubrica")
    if isinstance(raw, dict):
        return raw
    raw_s = criterio.get("rubrica_json")
    if isinstance(raw_s, dict):
        return raw_s
    if isinstance(raw_s, str) and raw_s.strip().startswith("{"):
        try:
            obj = json.loads(raw_s)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


class _KpiSignals(QObject):
    done = pyqtSignal(str, int, object, str)


class _KpiWorker(QRunnable):
    def __init__(self, tag: str, seq: int, fn: Callable[[], Any], bridge: _KpiSignals) -> None:
        super().__init__()
        self._tag = tag
        self._seq = seq
        self._fn = fn
        self._bridge = bridge

    def run(self) -> None:
        res = None
        err = ""
        try:
            res = self._fn()
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
            logger.debug("Worker %s error: %s", self._tag, err)
        try:
            self._bridge.done.emit(self._tag, self._seq, res, err)
        except RuntimeError:
            pass


class _ComplianceRingWidget(QWidget):
    """Anillo vectorial limpio con QPainter mostrando % Cumplimiento y Promedio 1–5."""

    def __init__(self, size_px: int = 116, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setFixedSize(size_px, size_px)
        self._pct: float = 0.0
        self._sub_txt: str = "—"
        self._sem: str = "SIN_DATOS"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_value(self, pct: float, sub_txt: str = "", sem: str = "SIN_DATOS") -> None:
        self._pct = max(0.0, float(pct or 0.0))
        self._sub_txt = str(sub_txt or "")
        self._sem = str(sem or "SIN_DATOS")
        self.update()

    def paintEvent(self, _event) -> None:
        c = _theme_colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        pad = 9.0
        rect = QRectF(pad, pad, w - 2.0 * pad, h - 2.0 * pad)

        track_pen = QPen(QColor(c["border"]), 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(track_pen)
        p.drawArc(rect, 0, 360 * 16)

        if self._sem != "SIN_DATOS":
            _, _, fg_hex = _sem_colors(self._sem, c)
            sweep_pct = min(100.0, max(0.0, self._pct))
            span = int(-360.0 * (sweep_pct / 100.0) * 16)
            arc_pen = QPen(QColor(fg_hex), 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(arc_pen)
            p.drawArc(rect, 90 * 16, span)

        p.setPen(QColor(c["tp"]))
        f_main = p.font()
        f_main.setPointSize(14)
        f_main.setBold(True)
        p.setFont(f_main)
        main_txt = f"{self._pct:.1f}%" if self._sem != "SIN_DATOS" else "—"
        p.drawText(QRectF(0.0, h * 0.25, w, h * 0.34), Qt.AlignmentFlag.AlignCenter, main_txt)

        if self._sub_txt:
            p.setPen(QColor(c["ts"]))
            f_sub = p.font()
            f_sub.setPointSize(8)
            f_sub.setBold(False)
            p.setFont(f_sub)
            p.drawText(QRectF(4.0, h * 0.56, w - 8.0, h * 0.24), Qt.AlignmentFlag.AlignCenter, self._sub_txt)
        p.end()


class _KpiSummaryCard(QFrame):
    """Tarjeta KPI ejecutiva estilo Linear/Stripe con barra de progreso de 4px al pie."""

    def __init__(self, titulo: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setFixedHeight(86)

        body = QVBoxLayout(self)
        self._body_lay = body
        body.setContentsMargins(14, 10, 14, 10)
        body.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._lbl_title = QLabel(titulo.upper())
        self._lbl_delta = QLabel("")
        self._lbl_delta.setProperty("pesa_skip_qss_adapt", True)
        self._lbl_delta.setVisible(False)
        top.addWidget(self._lbl_title, 1)
        top.addWidget(self._lbl_delta)
        body.addLayout(top)

        self._lbl_value = QLabel("—")
        body.addWidget(self._lbl_value)

        self._lbl_sub = QLabel("")
        body.addWidget(self._lbl_sub)

        body.addStretch(1)
        self._track = _LinearTrackBar(4, self)
        body.addWidget(self._track)

        self._compact = False
        self._accent_color = "#64748B"
        self._delta_text = ""
        self._delta_tone = "neutral"
        self.apply_theme()

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        if self._compact:
            self.setFixedHeight(72)
            self._body_lay.setContentsMargins(12, 8, 12, 8)
            self._body_lay.setSpacing(2)
        else:
            self.setFixedHeight(86)
            self._body_lay.setContentsMargins(14, 10, 14, 10)
            self._body_lay.setSpacing(3)
        self.apply_theme()

    def set_data(
        self,
        value: str,
        subtitle: str = "",
        accent_color: str = "#64748B",
        *,
        progress_pct: Optional[float] = None,
        bicolor_pct_b: Optional[float] = None,
        bicolor_b_hex: Optional[str] = None,
        delta_txt: str = "",
        delta_tone: str = "neutral",
    ) -> None:
        self._lbl_value.setText(str(value or "—"))
        self._lbl_sub.setText(str(subtitle or ""))
        self._accent_color = accent_color
        self._delta_text = str(delta_txt or "").strip()
        self._delta_tone = str(delta_tone or "neutral")
        self._track.set_bar(
            progress_pct,
            accent_color,
            bicolor_pct_b=bicolor_pct_b,
            color_b_hex=bicolor_b_hex,
        )
        self.apply_theme()

    def apply_theme(self) -> None:
        c = _theme_colors()
        self.setStyleSheet(
            f"QFrame {{ background-color: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px; }}"
        )
        t_fs = "9.5px" if self._compact else "10px"
        v_fs = "20px" if self._compact else "23px"
        s_fs = "10px" if self._compact else "11px"
        self._lbl_title.setStyleSheet(
            f"color: {c['ts']}; font-size: {t_fs}; font-weight: 700; letter-spacing: 0.6px; border: none; background: transparent;"
        )
        self._lbl_value.setStyleSheet(
            f"color: {c['tp']}; font-size: {v_fs}; font-weight: 800; border: none; background: transparent;"
        )
        self._lbl_sub.setStyleSheet(
            f"color: {c['ts']}; font-size: {s_fs}; border: none; background: transparent;"
        )
        if self._delta_text:
            if self._delta_tone == "green":
                d_bg, d_fg = c["green_bg"], c["green_fg"]
            elif self._delta_tone == "red":
                d_bg, d_fg = c["red_bg"], c["red_fg"]
            elif self._delta_tone == "amber":
                d_bg, d_fg = c["amber_bg"], c["amber_fg"]
            else:
                d_bg, d_fg = c["muted"], c["ts"]
            self._lbl_delta.setText(self._delta_text)
            self._lbl_delta.setStyleSheet(
                f"background: {d_bg}; color: {d_fg}; border: none; border-radius: 5px;"
                " padding: 1px 6px; font-size: 10px; font-weight: 700;"
            )
            self._lbl_delta.setVisible(True)
        else:
            self._lbl_delta.setVisible(False)


class _PuestoCardButton(QFrame):
    """Píldora horizontal compacta para seleccionar puesto asignado (sin bordes rojos)."""

    clicked = pyqtSignal(int)

    def __init__(
        self,
        puesto_id: int,
        nombre: str,
        area: str,
        status_txt: str,
        *,
        active: bool,
        evaluado: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._pid = int(puesto_id)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setFixedHeight(36)
        self.setMinimumWidth(165)
        self.setMaximumWidth(285)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        c = _theme_colors()
        if active:
            bg = c["sel_bg"]
            brd = f"1.5px solid {c['sel_brd']}"
        else:
            bg = c["surface"]
            brd = f"1px solid {c['border']}"
        self.setStyleSheet(f"QFrame {{ background: {bg}; border: {brd}; border-radius: 9px; }}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(7)

        dot = QLabel("●")
        dot_col = c["green"] if evaluado else c["amber"]
        dot.setStyleSheet(f"color: {dot_col}; font-size: 10px; border: none; background: transparent;")
        lay.addWidget(dot)

        l1 = QLabel(nombre)
        l1.setStyleSheet(f"color: {c['tp']}; font-size: 12px; font-weight: {'700' if active else '600'}; border: none; background: transparent;")
        lay.addWidget(l1, 1)

        ls = QLabel(status_txt)
        st_col = c["green_fg"] if evaluado else c["ts"]
        ls.setStyleSheet(f"color: {st_col}; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        lay.addWidget(ls)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._pid)
        super().mousePressEvent(event)


class _CriterioRowFrame(QFrame):
    """Fila limpia de criterio separada por línea divisoria 1px, notifica foco al panel de rúbrica."""

    focused = pyqtSignal(int)

    def __init__(self, criterio_id: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._cid = int(criterio_id)

    def enterEvent(self, event) -> None:
        self.focused.emit(self._cid)
        super().enterEvent(event)

    def mousePressEvent(self, event) -> None:
        self.focused.emit(self._cid)
        super().mousePressEvent(event)


class _RubroProgressCard(QFrame):
    """Fila de progreso clicable por rubro en el panel derecho (superficie plana, cero bordes rojos)."""

    clicked = pyqtSignal(int)

    def __init__(
        self,
        rama_id: int,
        nombre: str,
        prom_txt: str,
        eval_cnt: int,
        tot_cnt: int,
        pct_val: float,
        color_hex: str,
        *,
        active: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._rid = int(rama_id)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        c = _theme_colors()
        bg = c["sel_bg"] if active else "transparent"
        brd = f"1px solid {c['sel_brd']}" if active else f"1px solid {c['divider']}"
        self.setStyleSheet(f"QFrame {{ background: {bg}; border: {brd}; border-radius: 8px; }}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(6)
        ln = QLabel(nombre)
        ln.setStyleSheet(f"color: {c['tp']}; font-size: 11.5px; font-weight: {'700' if active else '600'}; border: none; background: transparent;")
        lv = QLabel(f"{prom_txt} · {eval_cnt}/{tot_cnt}")
        lv.setStyleSheet(f"color: {c['ts']}; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        top.addWidget(ln, 1)
        top.addWidget(lv)
        lay.addLayout(top)

        bar = _LinearTrackBar(4, self)
        bar.set_bar(pct_val, color_hex)
        lay.addWidget(bar)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._rid)
        super().mousePressEvent(event)


class _RubricaLevelRow(QFrame):
    """Fila clicable de Nivel 1..5 en la Guía del panel derecho (badge NR neutro grafito)."""

    clicked = pyqtSignal(int)

    def __init__(
        self,
        nivel: int,
        desc: str,
        *,
        is_selected: bool,
        is_nr: bool,
        clickable: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._lv = int(nivel)
        self.setProperty("pesa_skip_qss_adapt", True)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        c = _theme_colors()
        bg = c["green_bg"] if is_selected else c["elevated"]
        brd = c["green"] if is_selected else c["border"]
        self.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid {brd}; border-radius: 7px; }}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(8)

        badge_txt = f"N{nivel}" + (" · NR" if is_nr else "")
        badge = QLabel(badge_txt)
        badge.setFixedWidth(48 if is_nr else 30)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge_bg = c["green"] if is_selected else (c["dark_btn"] if is_nr else c["muted"])
        badge_fg = "#FFFFFF" if is_selected else (c["dark_btn_fg"] if is_nr else c["tp"])
        badge.setStyleSheet(
            f"background: {badge_bg}; color: {badge_fg}; border: none;"
            " border-radius: 5px; padding: 2px 4px; font-size: 10px; font-weight: 700;"
        )
        lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        lbl_d = QLabel(desc or f"Nivel {nivel}")
        lbl_d.setWordWrap(True)
        lbl_d.setStyleSheet(f"color: {c['tp']}; font-size: 11px; border: none; background: transparent;")
        lay.addWidget(lbl_d, 1)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._lv)
        super().mousePressEvent(event)


class KpiGlobalTab(QWidget):
    """Módulo completo `KPI Global` Multi-Puesto y Multi-Rama desde Matriz Excel."""

    def __init__(
        self,
        repo: Optional[KpiMatrizDesktopRepo] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._repo = repo or KpiMatrizDesktopRepo()
        self._swr = SwrCache(ttl_seconds=20.0)
        self._signals = _KpiSignals(self)
        self._signals.done.connect(self._on_worker_done)
        self._seq: Dict[str, int] = {}

        # Estado de datos en memoria
        self._matriz_data: Dict[str, Any] = {}
        self._tablero_data: Dict[str, Any] = {}
        self._historial_data: Dict[str, Any] = {}
        self._estado_colab: Optional[Dict[str, Any]] = None

        self._puestos: List[Dict[str, Any]] = []
        self._puestos_by_id: Dict[int, Dict[str, Any]] = {}
        self._personal: List[Dict[str, Any]] = []
        self._usuarios_pesa: List[Dict[str, Any]] = []
        self._delegaciones_data: Dict[str, Any] = {}
        self._delegaciones_by_uid: Dict[int, Dict[int, Dict[str, bool]]] = {}
        self._selected_eval_uid: Optional[int] = None
        self._del_checkboxes: Dict[int, tuple[QCheckBox, QCheckBox, QCheckBox]] = {}
        self._mi_alcance: Dict[str, Any] = {}
        self._periodos: List[str] = []
        self._areas: List[str] = []

        # Selección activa Tablero
        self._selected_ranking_row: Optional[Dict[str, Any]] = None
        self._selected_detail_puesto_id: Optional[int] = None  # None = Consolidado

        # Estado de captura en Evaluar Personal
        self._editing_eval_id: Optional[int] = None
        self._eval_puesto_id: Optional[int] = None
        self._eval_active_rama_id: Optional[int] = None
        self._eval_active_criterio_id: Optional[int] = None
        self._eval_criterio_inputs: Dict[int, Dict[str, Any]] = {}
        self._eval_rama_cards: Dict[int, QFrame] = {}
        self._eval_rubro_btns: Dict[Optional[int], QPushButton] = {}
        self._eval_rubro_order: List[int] = []
        self._eval_rama_summary_lbls: Dict[int, QLabel] = {}
        self._eval_evidence_expanded: set[int] = set()
        self._eval_advance_next_pending: bool = False
        self._pending_select_puesto_id: Optional[int] = None
        self._pending_load_details: Optional[Dict[int, Dict[str, Any]]] = None
        self._responsive_profile: str = "standard"
        self._is_compact: bool = False
        self._detail_lbl_name: Optional[QLabel] = None
        self._detail_ring: Optional[KpiPillarRingWidget] = None
        self._eval_telemetria_data: Optional[Dict[str, Any]] = None
        self._detail_telemetria_cache: Dict[tuple[int, str], Dict[str, Any]] = {}
        self._pending_evidencia_open: Optional[tuple[int, str, str, bool]] = None

        self._build_ui()
        self.apply_theme()

        try:
            import weakref as _wr
            _wself = _wr.ref(self)

            def _tm_cb(is_dark: bool = False) -> None:
                obj = _wself()
                if obj is not None:
                    try:
                        obj.apply_theme(is_dark)
                    except RuntimeError:
                        pass

            self._tm_cb = _tm_cb
            theme_manager.subscribe(_tm_cb)
        except Exception:
            pass

    @staticmethod
    def _is_admin_user() -> bool:
        try:
            if session and session.is_authenticated:
                return bool(session.has_role("admin") or es_admin(session))
            return False
        except Exception:
            return False

    def _next_seq(self, tag: str) -> int:
        val = int(self._seq.get(tag, 0)) + 1
        self._seq[tag] = val
        return val

    def _run_bg(self, tag: str, fn: Callable[[], Any]) -> None:
        seq = self._next_seq(tag)
        QThreadPool.globalInstance().start(_KpiWorker(tag, seq, fn, self._signals))

    def _on_theme_changed(self, _is_dark: bool = False) -> None:
        self.apply_theme()

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._matriz_data = {}
        self._tablero_data = {}
        self._historial_data = {}
        self._estado_colab = None

    def invalidate_swr_cache(self) -> None:
        self._swr.invalidate(drop_data=True)

    def on_tab_activated(self) -> None:
        self._sync_rbac_tabs()
        if not self._matriz_data:
            self.recargar_todo()
        else:
            if self._tablero_data:
                self._apply_tablero_data(self._tablero_data)
            if self._swr.is_stale():
                self._cargar_tablero_async()

    # ── Construcción UI ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._root_lay = root
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Cabecera de 1 fila limpia
        hdr = QHBoxLayout()
        self._hdr_lay = hdr
        hdr.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._lbl_title = QLabel("KPI Global")
        self._lbl_subtitle = QLabel("Evaluación Multi-Puesto y Multi-Rama basada en la Matriz oficial de Básculas PESA")
        title_col.addWidget(self._lbl_title)
        title_col.addWidget(self._lbl_subtitle)
        hdr.addLayout(title_col, 1)

        self._btn_exp_pdf = QPushButton("Exportar PDF")
        self._btn_exp_pdf.setFixedHeight(34)
        self._btn_exp_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_exp_pdf.clicked.connect(self._on_export_pdf)

        self._btn_exp_xlsx = QPushButton("Exportar Excel")
        self._btn_exp_xlsx.setFixedHeight(34)
        self._btn_exp_xlsx.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_exp_xlsx.clicked.connect(self._on_export_excel)

        self._btn_new_eval = QPushButton("+ Evaluar Personal")
        self._btn_new_eval.setProperty("pesa_skip_qss_adapt", True)
        self._btn_new_eval.setFixedHeight(34)
        self._btn_new_eval.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_new_eval.clicked.connect(lambda: self._ir_a_evaluar())

        hdr.addWidget(self._btn_exp_pdf)
        hdr.addWidget(self._btn_exp_xlsx)
        hdr.addWidget(self._btn_new_eval)
        root.addLayout(hdr)

        self._tabs = QTabWidget()
        self._tabs.tabBar().setDrawBase(False)
        self._tabs.tabBar().setExpanding(False)
        self._tabs.currentChanged.connect(self._on_subtab_changed)

        self._tab_tablero = self._build_tab_tablero()
        self._tab_evaluar = self._build_tab_evaluar()
        self._tab_historial = self._build_tab_historial()
        self._tab_organigrama = OrganigramaTabWidget(self._repo, parent=self)
        self._tab_organigrama.evaluar_solicitado.connect(lambda pid, poid: self._ir_a_evaluar(pid, poid if poid > 0 else None))
        self._tab_organigrama.ver_tablero_solicitado.connect(self._ir_a_tablero_colaborador)
        self._tab_organigrama.delegaciones_sincronizadas.connect(self._on_delegaciones_actualizadas)
        self._tab_matriz = self._build_tab_matriz_admin()

        self._tabs.addTab(self._tab_tablero, "Tablero y Ranking")
        self._tabs.addTab(self._tab_evaluar, "Evaluar Personal")
        self._tabs.addTab(self._tab_historial, "Historial de Evaluaciones")
        self._tabs.addTab(self._tab_organigrama, "Organigrama")
        self._tabs.addTab(self._tab_matriz, "Matriz, Puestos y Personal")

        root.addWidget(self._tabs, 1)
        self._sync_rbac_tabs()

    def _can_edit_perfiles_for(self, personal_id: Optional[int]) -> bool:
        if self._is_admin_user():
            return True
        if personal_id is None:
            return False
        emp = next((p for p in self._personal if int(p["id"]) == int(personal_id)), None) or {}
        perm = emp.get("mi_permiso") or {}
        if perm:
            return bool(perm.get("puede_asignar_perfiles", False))
        for it in (self._mi_alcance.get("evaluados_permitidos") or []):
            if int(it.get("evaluado_personal_id") or -1) == int(personal_id):
                return bool(it.get("puede_asignar_perfiles", False))
        return False

    def _can_edit_metricas_for(self, personal_id: Optional[int]) -> bool:
        if self._is_admin_user():
            return True
        if personal_id is None:
            return False
        emp = next((p for p in self._personal if int(p["id"]) == int(personal_id)), None) or {}
        perm = emp.get("mi_permiso") or {}
        if perm:
            return bool(perm.get("puede_editar_metricas", False))
        for it in (self._mi_alcance.get("evaluados_permitidos") or []):
            if int(it.get("evaluado_personal_id") or -1) == int(personal_id):
                return bool(it.get("puede_editar_metricas", False))
        return False

    def _can_eval_for(self, personal_id: Optional[int]) -> bool:
        if self._is_admin_user():
            return True
        if personal_id is None:
            return False
        emp = next((p for p in self._personal if int(p["id"]) == int(personal_id)), None) or {}
        perm = emp.get("mi_permiso") or {}
        if perm:
            return bool(perm.get("puede_evaluar", False))
        for it in (self._mi_alcance.get("evaluados_permitidos") or []):
            if int(it.get("evaluado_personal_id") or -1) == int(personal_id):
                return bool(it.get("puede_evaluar", False))
        return False

    def _sync_rbac_tabs(self) -> None:
        is_adm = self._is_admin_user()
        if hasattr(self, "_tabs"):
            self._tabs.setTabVisible(4, is_adm)
            if not is_adm and self._tabs.currentIndex() == 4:
                self._tabs.setCurrentIndex(0)
        if hasattr(self, "_btn_exp_pdf"):
            can_access = True
            try:
                if session and session.is_authenticated:
                    can_access = puede_acceder_kpi_global(session)
            except Exception:
                pass
            cur_tab_idx = self._tabs.currentIndex() if hasattr(self, "_tabs") else 0
            self._btn_new_eval.setVisible(bool(can_access and cur_tab_idx in (0, 2)))
        eid_cur = self._cmb_e_colab.currentData() if hasattr(self, "_cmb_e_colab") else None
        can_perf = self._can_edit_perfiles_for(eid_cur)
        can_met = self._can_edit_metricas_for(eid_cur)
        if hasattr(self, "_btn_definir_puestos"):
            self._btn_definir_puestos.setVisible(can_perf)
        if hasattr(self, "_btn_eval_metricas"):
            self._btn_eval_metricas.setVisible(can_met and self._eval_puesto_id is not None)
        if hasattr(self, "_btn_warn_definir"):
            self._btn_warn_definir.setVisible(can_perf)
        if hasattr(self, "_btn_empty_definir"):
            self._btn_empty_definir.setVisible(can_perf)
        if self._estado_colab is not None:
            self._render_eval_puesto_pills()
            self._recalcular_live_eval()

    # ── Pestaña 1: Tablero y Ranking ──────────────────────────────────────────

    def _build_tab_tablero(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self._tablero_lay = lay
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(10)

        # Barra de filtros plana en 1 sola línea (sin caja blanca redundante)
        filt = QWidget()
        filt.setObjectName("kg_filt_bar")
        filt.setStyleSheet("background: transparent;")
        fl = QHBoxLayout(filt)
        self._tablero_filt_lay = fl
        fl.setContentsMargins(0, 2, 0, 2)
        fl.setSpacing(8)

        self._cmb_t_periodo = QComboBox()
        self._cmb_t_periodo.setFixedHeight(32)
        self._cmb_t_periodo.setMinimumWidth(118)
        self._cmb_t_periodo.currentIndexChanged.connect(lambda _i: self._cargar_tablero_async())

        self._cmb_t_area = QComboBox()
        self._cmb_t_area.setFixedHeight(32)
        self._cmb_t_area.setMinimumWidth(115)
        self._cmb_t_area.currentIndexChanged.connect(lambda _i: self._cargar_tablero_async())

        self._cmb_t_puesto = QComboBox()
        self._cmb_t_puesto.setFixedHeight(32)
        self._cmb_t_puesto.setMinimumWidth(145)
        self._cmb_t_puesto.currentIndexChanged.connect(lambda _i: self._cargar_tablero_async())

        self._cmb_t_cobertura = QComboBox()
        self._cmb_t_cobertura.setFixedHeight(32)
        self._cmb_t_cobertura.setMinimumWidth(118)
        self._cmb_t_cobertura.addItem("Cobertura: Todas", "")
        self._cmb_t_cobertura.addItem("Solo Evaluados", "EVALUADOS")
        self._cmb_t_cobertura.addItem("Solo Pendientes", "PENDIENTES")
        self._cmb_t_cobertura.currentIndexChanged.connect(lambda _i: self._render_ranking_rows())

        self._inp_t_buscar = QLineEdit()
        self._inp_t_buscar.setFixedHeight(32)
        self._inp_t_buscar.setMinimumWidth(130)
        self._inp_t_buscar.setPlaceholderText("Buscar colaborador o puesto...")
        self._inp_t_buscar.returnPressed.connect(self._cargar_tablero_async)
        self._inp_t_buscar.textChanged.connect(lambda _t: self._render_ranking_rows())

        self._btn_t_refresh = QPushButton("Actualizar")
        self._btn_t_refresh.setFixedHeight(32)
        self._btn_t_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_t_refresh.clicked.connect(lambda: self.recargar_todo())

        fl.addWidget(self._cmb_t_periodo)
        fl.addWidget(self._cmb_t_area)
        fl.addWidget(self._cmb_t_puesto)
        fl.addWidget(self._cmb_t_cobertura)
        fl.addWidget(self._inp_t_buscar, 1)
        fl.addWidget(self._btn_t_refresh)
        lay.addWidget(filt)

        # 4 Tarjetas KPI ejecutivas (exclusivamente en Tablero)
        kpi_row = QHBoxLayout()
        self._tablero_kpi_row = kpi_row
        kpi_row.setSpacing(10)
        self._card_prom = _KpiSummaryCard("Cumplimiento del Equipo")
        self._card_mejor = _KpiSummaryCard("Telemetría ERP (Auto)")
        self._card_cob = _KpiSummaryCard("Índice de Objetividad")
        self._card_sem = _KpiSummaryCard("Cobertura & Semáforo")
        for crd in (self._card_prom, self._card_mejor, self._card_cob, self._card_sem):
            kpi_row.addWidget(crd, 1)
        lay.addLayout(kpi_row)

        # Master-Detail 60% / 40%
        split = QSplitter(Qt.Orientation.Horizontal)
        self._tab_tablero_split = split
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        split.splitterMoved.connect(lambda _pos, _idx: self._ajustar_columnas_tablero())

        # Tabla izquierda de 6 columnas claras y respirables
        self._tbl_ranking = QTableWidget(0, 6)
        self._tbl_ranking.setHorizontalHeaderLabels([
            "#", "COLABORADOR", "PUESTOS / RAMAS", "AVANCE", "CUMPLIMIENTO", "ESTADO",
        ])
        self._tbl_ranking.verticalHeader().setVisible(False)
        self._tbl_ranking.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tbl_ranking.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._tbl_ranking.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_ranking.setShowGrid(False)
        self._tbl_ranking.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tbl_ranking.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._tbl_ranking.itemSelectionChanged.connect(self._on_ranking_selection_changed)
        self._adj_cols_busy: bool = False
        self._tbl_ranking.viewport().installEventFilter(self)

        hh = self._tbl_ranking.horizontalHeader()
        hh.setMinimumSectionSize(36)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self._tbl_ranking.setColumnWidth(0, 38)
        self._tbl_ranking.setColumnWidth(1, 235)
        self._tbl_ranking.setColumnWidth(2, 220)
        self._tbl_ranking.setColumnWidth(3, 82)
        self._tbl_ranking.setColumnWidth(4, 124)
        self._tbl_ranking.setColumnWidth(5, 112)

        # Panel derecho (Detail Inspector plano con divisores 1px)
        self._detail_card = QFrame()
        self._detail_card.setObjectName("kg_detail_card")
        self._detail_card.setMinimumWidth(315)
        self._detail_card.setMaximumWidth(620)
        dc_lay = QVBoxLayout(self._detail_card)
        dc_lay.setContentsMargins(0, 0, 0, 0)
        dc_lay.setSpacing(0)

        det_scroll = QScrollArea()
        self._det_scroll = det_scroll
        det_scroll.setWidgetResizable(True)
        det_scroll.setFrameShape(QFrame.Shape.NoFrame)
        det_scroll.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        det_body = QWidget()
        det_body.setStyleSheet("background: transparent;")
        self._detail_body = det_body
        self._detail_root_lay = QVBoxLayout(det_body)
        self._detail_root_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._detail_root_lay.setContentsMargins(16, 14, 16, 14)
        self._detail_root_lay.setSpacing(12)
        det_scroll.setWidget(det_body)
        dc_lay.addWidget(det_scroll)

        split.addWidget(self._tbl_ranking)
        split.addWidget(self._detail_card)
        split.setStretchFactor(0, 60)
        split.setStretchFactor(1, 40)
        split.setSizes([740, 490])

        lay.addWidget(split, 1)
        return w

    # ── Pestaña 2: Evaluar Personal (Contexto Ultra-Compacto + Lista Limpia) ──

    def _build_tab_evaluar(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(0, 10, 0, 0)
        root.setSpacing(8)

        # A) Cabecera ultra-compacta de 1 fila (~48 px en Standard/Ultrawide)
        ctx = QFrame()
        ctx.setObjectName("kg_eval_ctx")
        ctx_lay = QVBoxLayout(ctx)
        ctx_lay.setContentsMargins(12, 8, 12, 8)
        ctx_lay.setSpacing(6)

        hdr_grid = QGridLayout()
        self._eval_hdr_grid = hdr_grid
        hdr_grid.setHorizontalSpacing(8)
        hdr_grid.setVerticalSpacing(6)

        self._cmb_e_colab = QComboBox()
        self._cmb_e_colab.setMinimumWidth(195)
        self._cmb_e_colab.setMaximumWidth(340)
        self._cmb_e_colab.setFixedHeight(32)
        self._cmb_e_colab.setToolTip("Colaborador a evaluar")
        self._cmb_e_colab.currentIndexChanged.connect(lambda _i: self._on_eval_colab_changed())

        self._cmb_e_periodo = QComboBox()
        self._cmb_e_periodo.setMinimumWidth(104)
        self._cmb_e_periodo.setMaximumWidth(130)
        self._cmb_e_periodo.setFixedHeight(32)
        self._cmb_e_periodo.setEditable(True)
        self._cmb_e_periodo.setToolTip("Periodo (YYYY-MM)")
        self._cmb_e_periodo.currentTextChanged.connect(lambda _t: self._on_eval_periodo_changed())

        self._date_e = QDateEdit()
        self._date_e.setCalendarPopup(True)
        self._date_e.setDisplayFormat("yyyy-MM-dd")
        self._date_e.setDate(QDate.currentDate())
        self._date_e.setMinimumWidth(116)
        self._date_e.setMaximumWidth(140)
        self._date_e.setFixedHeight(32)
        self._date_e.setToolTip("Fecha de evaluación")

        self._inp_e_folio = QLineEdit()
        self._inp_e_folio.setMinimumWidth(145)
        self._inp_e_folio.setMaximumWidth(230)
        self._inp_e_folio.setFixedHeight(32)
        self._inp_e_folio.setPlaceholderText("Folio / ref. opcional (ej. OS-26-921)")

        # Contenedores compat para apply_responsive_profile
        self._e_box_colab = self._cmb_e_colab
        self._e_box_periodo = self._cmb_e_periodo
        self._e_box_fecha = self._date_e
        self._e_box_folio = self._inp_e_folio

        # Estado de puesto inline (visible cuando hay 1 puesto confirmado o modo compacto) + acciones
        self._eval_ctx_right = QWidget()
        self._eval_ctx_right.setStyleSheet("background: transparent;")
        cr_l = QHBoxLayout(self._eval_ctx_right)
        cr_l.setContentsMargins(0, 0, 0, 0)
        cr_l.setSpacing(6)

        self._lbl_paso1_badge = QLabel("Sin datos")
        self._lbl_paso1_badge.setProperty("pesa_skip_qss_adapt", True)
        self._lbl_paso1_badge.setFixedHeight(26)

        self._btn_add_medidor_num = QPushButton("+ Medidor")
        self._btn_add_medidor_num.setFixedHeight(30)
        self._btn_add_medidor_num.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_medidor_num.setToolTip("Agregar un indicador numérico Real vs. Meta para este colaborador/puesto")
        self._btn_add_medidor_num.clicked.connect(self._on_eval_agregar_medidor_numerico)

        self._btn_eval_metricas = QPushButton("⚙ Métricas")
        self._btn_eval_metricas.setFixedHeight(30)
        self._btn_eval_metricas.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_eval_metricas.clicked.connect(self._on_eval_gestionar_metricas)

        self._btn_definir_puestos = QPushButton("✎ Puestos")
        self._btn_definir_puestos.setFixedHeight(30)
        self._btn_definir_puestos.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_definir_puestos.setToolTip("Definir o editar puestos y ramas asignados")
        self._btn_definir_puestos.clicked.connect(lambda: self._on_definir_puestos_colaborador())

        cr_l.addWidget(self._lbl_paso1_badge)
        cr_l.addStretch(1)
        cr_l.addWidget(self._btn_add_medidor_num)
        cr_l.addWidget(self._btn_eval_metricas)
        cr_l.addWidget(self._btn_definir_puestos)

        hdr_grid.addWidget(self._cmb_e_colab, 0, 0)
        hdr_grid.addWidget(self._cmb_e_periodo, 0, 1)
        hdr_grid.addWidget(self._date_e, 0, 2)
        hdr_grid.addWidget(self._inp_e_folio, 0, 3)
        hdr_grid.addWidget(self._eval_ctx_right, 0, 4)
        hdr_grid.setColumnStretch(4, 1)
        ctx_lay.addLayout(hdr_grid)

        # Franja multi-puesto (OCULTA cuando solo hay 1 puesto confirmado para no aplastar la lista)
        self._eval_pills_host = QWidget()
        self._eval_pills_host.setStyleSheet("background: transparent;")
        pills_v = QVBoxLayout(self._eval_pills_host)
        pills_v.setContentsMargins(0, 2, 0, 0)
        pills_v.setSpacing(4)
        self._lbl_paso1_title = QLabel("Puestos asignados (clic para evaluar cada puesto):")
        self._lbl_paso1_title.setStyleSheet("font-size: 11px; font-weight: 700;")
        pills_v.addWidget(self._lbl_paso1_title)
        self._eval_pills_lay = QHBoxLayout()
        self._eval_pills_lay.setContentsMargins(0, 0, 0, 0)
        self._eval_pills_lay.setSpacing(8)
        pills_v.addLayout(self._eval_pills_lay)
        ctx_lay.addWidget(self._eval_pills_host)

        # Banner de confirmación rápida si puestos_confirmados_admin == False
        self._paso1_warn_banner = QFrame()
        self._paso1_warn_banner.setObjectName("kg_warn_banner")
        wb_lay = QHBoxLayout(self._paso1_warn_banner)
        wb_lay.setContentsMargins(10, 5, 10, 5)
        wb_lay.setSpacing(10)
        self._lbl_warn_puestos = QLabel(
            "Puestos sugeridos automáticamente. Confirma qué puestos reales cubre este colaborador."
        )
        self._lbl_warn_puestos.setWordWrap(True)
        self._btn_warn_definir = QPushButton("Definir Puestos Ahora")
        self._btn_warn_definir.setFixedHeight(26)
        self._btn_warn_definir.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_warn_definir.clicked.connect(lambda: self._on_definir_puestos_colaborador())
        wb_lay.addWidget(self._lbl_warn_puestos, 1)
        wb_lay.addWidget(self._btn_warn_definir)
        self._paso1_warn_banner.setVisible(False)
        ctx_lay.addWidget(self._paso1_warn_banner)

        root.addWidget(ctx)

        # C) Estado vacío cuando el colaborador tiene 0 puestos asignados
        self._eval_empty_card = QFrame()
        self._eval_empty_card.setObjectName("kg_empty_card")
        ec_lay = QVBoxLayout(self._eval_empty_card)
        ec_lay.setContentsMargins(28, 36, 28, 36)
        ec_lay.setSpacing(12)
        ec_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._lbl_empty_title = QLabel("Aún no has definido qué puestos tiene este colaborador")
        self._lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self._lbl_empty_sub = QLabel(
            "En Paso 1 define qué puestos y ramas cubre esta persona (pueden ser 1, 2 o más puestos distintos). "
            "Después podrás evaluar cada puesto por separado en sus 3 rubros."
        )
        self._lbl_empty_sub.setWordWrap(True)
        self._lbl_empty_sub.setMaximumWidth(560)
        self._lbl_empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._btn_empty_definir = QPushButton("Definir Puestos Ahora")
        self._btn_empty_definir.setProperty("pesa_skip_qss_adapt", True)
        self._btn_empty_definir.setFixedHeight(38)
        self._btn_empty_definir.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_empty_definir.clicked.connect(lambda: self._on_definir_puestos_colaborador())

        ec_lay.addWidget(self._lbl_empty_title)
        ec_lay.addWidget(self._lbl_empty_sub)
        ec_lay.addWidget(self._btn_empty_definir, 0, Qt.AlignmentFlag.AlignCenter)
        self._eval_empty_card.setVisible(False)
        root.addWidget(self._eval_empty_card)

        # D) Cuerpo Paso 2 — Split 68% Izquierda (Tarjeta única full-width) / 32% Derecha (Panel vivo + Rúbrica)
        self._eval_split = QSplitter(Qt.Orientation.Horizontal)
        self._eval_split.setChildrenCollapsible(False)
        self._eval_split.setHandleWidth(10)

        left_panel = QFrame()
        left_panel.setObjectName("kg_eval_left_card")
        left_lay = QVBoxLayout(left_panel)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(0)

        # Header de subrayado con rubros + estado ERP discreto + llenar/limpiar
        self._rubro_bar = QFrame()
        self._rubro_bar.setObjectName("kg_rubro_bar")
        rb_lay = QHBoxLayout(self._rubro_bar)
        rb_lay.setContentsMargins(14, 6, 14, 0)
        rb_lay.setSpacing(8)

        self._eval_rubro_tabs_lay = QHBoxLayout()
        self._eval_rubro_tabs_lay.setContentsMargins(0, 0, 0, 0)
        self._eval_rubro_tabs_lay.setSpacing(4)
        rb_lay.addLayout(self._eval_rubro_tabs_lay)
        rb_lay.addStretch(1)

        self._lbl_eval_erp_badge = QLabel("Sin telemetría ERP")
        self._lbl_eval_erp_badge.setProperty("pesa_skip_qss_adapt", True)
        self._lbl_eval_erp_badge.setFixedHeight(24)

        self._btn_fill_rubro_nr = QPushButton("✓ Llenar en NR")
        self._btn_fill_rubro_nr.setFixedHeight(28)
        self._btn_fill_rubro_nr.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_fill_rubro_nr.clicked.connect(self._on_fill_rubro_nr)

        self._btn_clear_rubro = QPushButton("Limpiar rubro")
        self._btn_clear_rubro.setFixedHeight(28)
        self._btn_clear_rubro.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_rubro.clicked.connect(self._on_clear_rubro)

        rb_lay.addWidget(self._lbl_eval_erp_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        rb_lay.addWidget(self._btn_fill_rubro_nr, 0, Qt.AlignmentFlag.AlignVCenter)
        rb_lay.addWidget(self._btn_clear_rubro, 0, Qt.AlignmentFlag.AlignVCenter)
        left_lay.addWidget(self._rubro_bar)

        # Scroll de criterios 100% ancho disponible (SIN maxWidth(960) que corte columnas)
        scroll = QScrollArea()
        self._eval_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        form_w = QWidget()
        form_w.setStyleSheet("background: transparent;")
        form_w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        form_lay = QVBoxLayout(form_w)
        form_lay.setContentsMargins(16, 10, 16, 12)
        form_lay.setSpacing(10)

        # Telemetría ERP (se oculta automáticamente si el puesto no tiene indicadores ERP)
        self._eval_erp_card = QFrame()
        self._eval_erp_card.setObjectName("kg_erp_eval_card")
        erp_cl = QVBoxLayout(self._eval_erp_card)
        erp_cl.setContentsMargins(12, 10, 12, 10)
        erp_cl.setSpacing(6)
        erp_hdr = QHBoxLayout()
        erp_hdr.setSpacing(8)
        self._lbl_eval_erp_title = QLabel("Pilar 1 · Datos Automáticos ERP (Lectura Directa)")
        self._lbl_eval_erp_title.setStyleSheet("font-size: 12px; font-weight: 700; border: none;")
        self._btn_eval_ver_folios = QPushButton("Ver / Justificar Folios ERP")
        self._btn_eval_ver_folios.setFixedHeight(26)
        self._btn_eval_ver_folios.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_eval_ver_folios.clicked.connect(self._on_eval_ver_folios_erp)
        erp_hdr.addWidget(self._lbl_eval_erp_title, 1)
        erp_hdr.addWidget(self._btn_eval_ver_folios)
        erp_cl.addLayout(erp_hdr)
        self._eval_erp_bars_lay = QVBoxLayout()
        self._eval_erp_bars_lay.setSpacing(4)
        erp_cl.addLayout(self._eval_erp_bars_lay)
        self._eval_erp_card.setVisible(False)
        form_lay.addWidget(self._eval_erp_card)

        self._eval_ramas_lay = QVBoxLayout()
        self._eval_ramas_lay.setSpacing(8)
        form_lay.addLayout(self._eval_ramas_lay)

        # Sección 4. Cierre y Acuerdos (dentro del scroll -> libera ~140px fijos abajo)
        self._eval_cierre_card = QFrame()
        self._eval_cierre_card.setObjectName("kg_cierre_card")
        self._eval_cierre_card.setStyleSheet("QFrame#kg_cierre_card { background: transparent; border: none; }")
        c_lay = QVBoxLayout(self._eval_cierre_card)
        c_lay.setContentsMargins(0, 4, 0, 8)
        c_lay.setSpacing(10)

        lbl_ct = QLabel("4. Cierre y Acuerdos del Periodo")
        lbl_ct.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        lbl_cs = QLabel("Registra el compromiso concreto de seguimiento y observaciones finales de esta evaluación.")
        lbl_cs.setWordWrap(True)
        lbl_cs.setStyleSheet("font-size: 11.5px;")
        c_lay.addWidget(lbl_ct)
        c_lay.addWidget(lbl_cs)

        lbl_plan = QLabel("Acuerdo / Plan de acción del periodo")
        lbl_plan.setStyleSheet("font-size: 11.5px; font-weight: 700; margin-top: 4px;")
        self._inp_e_plan_accion = QLineEdit()
        self._inp_e_plan_accion.setFixedHeight(36)
        self._inp_e_plan_accion.setPlaceholderText("Compromiso concreto, fecha y responsable de seguimiento...")
        lbl_obs = QLabel("Observaciones adicionales (opcional)")
        lbl_obs.setStyleSheet("font-size: 11.5px; font-weight: 700; margin-top: 4px;")
        self._inp_e_obs = QPlainTextEdit()
        self._inp_e_obs.setMinimumHeight(110)
        self._inp_e_obs.setMaximumHeight(180)
        self._inp_e_obs.setPlaceholderText("Anota acuerdos de capacitación, fortalezas destacadas o contexto del periodo...")
        c_lay.addWidget(lbl_plan)
        c_lay.addWidget(self._inp_e_plan_accion)
        c_lay.addWidget(lbl_obs)
        c_lay.addWidget(self._inp_e_obs)
        self._eval_cierre_card.setVisible(False)
        form_lay.addWidget(self._eval_cierre_card)

        form_lay.addStretch()
        scroll.setWidget(form_w)
        left_lay.addWidget(scroll, 1)

        # Barra slim inferior de navegación paso a paso (~42 px)
        self._obs_card = QFrame()
        self._obs_card.setObjectName("kg_obs_card")
        self._obs_card.setFixedHeight(42)
        ol = QHBoxLayout(self._obs_card)
        ol.setContentsMargins(14, 0, 14, 0)
        ol.setSpacing(10)

        self._btn_rubro_prev = QPushButton("← Anterior")
        self._btn_rubro_prev.setFixedHeight(28)
        self._btn_rubro_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_rubro_prev.clicked.connect(lambda: self._step_eval_rubro(-1))

        self._lbl_eval_step = QLabel("")
        self._lbl_eval_step.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_eval_step.setStyleSheet("font-size: 11.5px; font-weight: 600;")

        self._btn_rubro_next = QPushButton("Siguiente →")
        self._btn_rubro_next.setFixedHeight(28)
        self._btn_rubro_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_rubro_next.clicked.connect(lambda: self._step_eval_rubro(1))

        ol.addWidget(self._btn_rubro_prev)
        ol.addStretch(1)
        ol.addWidget(self._lbl_eval_step)
        ol.addStretch(1)
        ol.addWidget(self._btn_rubro_next)
        left_lay.addWidget(self._obs_card)

        # Panel derecho limpio: tarjeta única con divisores 1px (CERO subtarjetas con borde rojo)
        self._live_card = QFrame()
        self._live_card.setObjectName("kg_live_card")
        self._live_card.setMinimumWidth(320)
        self._live_card.setMaximumWidth(420)
        ll_outer = QVBoxLayout(self._live_card)
        ll_outer.setContentsMargins(14, 12, 14, 12)
        ll_outer.setSpacing(10)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_body = QWidget()
        right_body.setStyleSheet("background: transparent;")
        ll = QVBoxLayout(right_body)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(8)

        self._lbl_live_title = QLabel("RESUMEN EN VIVO")
        self._lbl_live_title.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
        self._lbl_live_puesto = QLabel("Selecciona un puesto asignado")
        self._lbl_live_puesto.setStyleSheet("font-size: 13px; font-weight: 700;")
        ll.addWidget(self._lbl_live_title)
        ll.addWidget(self._lbl_live_puesto)

        ring_row = QHBoxLayout()
        ring_row.addStretch()
        self._eval_ring = KpiPillarRingWidget(108, right_body)
        ring_row.addWidget(self._eval_ring)
        ring_row.addStretch()
        ll.addLayout(ring_row)

        self._lbl_live_stats = QLabel("Prom. Global: —  ·  NR: —  ·  0 / 0")
        self._lbl_live_stats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_live_stats.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        ll.addWidget(self._lbl_live_stats)

        self._lbl_live_duros = QLabel("Datos duros: 0% · Competencias")
        self._lbl_live_duros.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_live_duros.setStyleSheet("font-size: 10.5px; font-weight: 600;")
        ll.addWidget(self._lbl_live_duros)

        self._lbl_live_sem = QLabel("Sin calificaciones")
        self._lbl_live_sem.setProperty("pesa_skip_qss_adapt", True)
        self._lbl_live_sem.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_live_sem.setFixedHeight(26)
        ll.addWidget(self._lbl_live_sem)

        self._eval_live_ramas_lay = QVBoxLayout()
        self._eval_live_ramas_lay.setSpacing(4)
        ll.addLayout(self._eval_live_ramas_lay)

        # Bloque 2 derecho: Guía de Niveles 1–5 (superficie plana, sin caja anidada)
        self._rubrica_card = QFrame()
        self._rubrica_card.setObjectName("kg_rubrica_card")
        rub_l = QVBoxLayout(self._rubrica_card)
        rub_l.setContentsMargins(0, 8, 0, 4)
        rub_l.setSpacing(6)

        rub_top = QHBoxLayout()
        rub_top.setSpacing(6)
        lbl_rg = QLabel("GUÍA DE NIVELES 1–5")
        lbl_rg.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
        self._lbl_rub_nr = QLabel("NR: —")
        self._lbl_rub_nr.setProperty("pesa_skip_qss_adapt", True)
        rub_top.addWidget(lbl_rg, 1)
        rub_top.addWidget(self._lbl_rub_nr)
        rub_l.addLayout(rub_top)

        self._lbl_rub_title = QLabel("Pasa o haz clic en un criterio para ver su rúbrica.")
        self._lbl_rub_title.setWordWrap(True)
        self._lbl_rub_title.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        rub_l.addWidget(self._lbl_rub_title)

        self._lbl_rub_meta = QLabel("")
        self._lbl_rub_meta.setWordWrap(True)
        self._lbl_rub_meta.setVisible(False)
        rub_l.addWidget(self._lbl_rub_meta)

        self._eval_rub_levels_lay = QVBoxLayout()
        self._eval_rub_levels_lay.setSpacing(4)
        rub_l.addLayout(self._eval_rub_levels_lay)
        ll.addWidget(self._rubrica_card)

        # Bloque 3 derecho: Otros puestos (oculto automáticamente cuando solo tiene 1 puesto)
        self._lbl_other_puestos_hdr = QLabel("OTROS PUESTOS DEL COLABORADOR")
        self._lbl_other_puestos_hdr.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.6px; padding-top: 4px;")
        ll.addWidget(self._lbl_other_puestos_hdr)

        self._eval_other_puestos_lay = QVBoxLayout()
        self._eval_other_puestos_lay.setSpacing(5)
        ll.addLayout(self._eval_other_puestos_lay)
        ll.addStretch()

        right_scroll.setWidget(right_body)
        ll_outer.addWidget(right_scroll, 1)

        # Barra fija inferior de acciones (ÚNICO botón #C8102E en toda la pestaña: Guardar Evaluación)
        self._btn_e_save_next = QPushButton("Guardar y seguir con siguiente puesto →")
        self._btn_e_save_next.setFixedHeight(32)
        self._btn_e_save_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_e_save_next.setVisible(False)
        self._btn_e_save_next.clicked.connect(lambda: self._guardar_evaluacion(advance_next=True))
        ll_outer.addWidget(self._btn_e_save_next)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._btn_e_clear = QPushButton("Limpiar")
        self._btn_e_clear.setFixedHeight(36)
        self._btn_e_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_e_clear.clicked.connect(self._limpiar_formulario_eval)

        self._btn_e_save = QPushButton("Guardar Evaluación")
        self._btn_e_save.setProperty("pesa_skip_qss_adapt", True)
        self._btn_e_save.setFixedHeight(36)
        self._btn_e_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_e_save.clicked.connect(lambda: self._guardar_evaluacion(advance_next=False))

        btn_row.addWidget(self._btn_e_clear, 1)
        btn_row.addWidget(self._btn_e_save, 2)
        ll_outer.addLayout(btn_row)

        self._eval_split.addWidget(left_panel)
        self._eval_split.addWidget(self._live_card)
        self._eval_split.setStretchFactor(0, 68)
        self._eval_split.setStretchFactor(1, 32)
        self._eval_split.setSizes([840, 390])
        root.addWidget(self._eval_split, 1)
        return w

    # ── Pestaña 3: Historial de Evaluaciones ──────────────────────────────────

    def _build_tab_historial(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(10)

        filt = QWidget()
        filt.setObjectName("kg_hist_filt")
        filt.setStyleSheet("background: transparent;")
        fl = QHBoxLayout(filt)
        fl.setContentsMargins(0, 2, 0, 2)
        fl.setSpacing(8)

        self._cmb_h_periodo = QComboBox()
        self._cmb_h_periodo.setFixedHeight(32)
        self._cmb_h_periodo.setMinimumWidth(140)
        self._cmb_h_periodo.currentIndexChanged.connect(lambda _i: self._cargar_historial_async())

        self._cmb_h_colab = QComboBox()
        self._cmb_h_colab.setFixedHeight(32)
        self._cmb_h_colab.setMinimumWidth(185)
        self._cmb_h_colab.currentIndexChanged.connect(lambda _i: self._cargar_historial_async())

        self._cmb_h_puesto = QComboBox()
        self._cmb_h_puesto.setFixedHeight(32)
        self._cmb_h_puesto.setMinimumWidth(185)
        self._cmb_h_puesto.currentIndexChanged.connect(lambda _i: self._cargar_historial_async())

        self._inp_h_buscar = QLineEdit()
        self._inp_h_buscar.setFixedHeight(32)
        self._inp_h_buscar.setPlaceholderText("Buscar folio u observaciones...")
        self._inp_h_buscar.returnPressed.connect(self._cargar_historial_async)

        btn_h_ref = QPushButton("Actualizar")
        btn_h_ref.setFixedHeight(32)
        btn_h_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_h_ref.clicked.connect(self._cargar_historial_async)

        fl.addWidget(self._cmb_h_periodo)
        fl.addWidget(self._cmb_h_colab)
        fl.addWidget(self._cmb_h_puesto)
        fl.addWidget(self._inp_h_buscar, 1)
        fl.addWidget(btn_h_ref)
        lay.addWidget(filt)

        self._tbl_historial = QTableWidget(0, 9)
        self._tbl_historial.setHorizontalHeaderLabels([
            "FECHA", "PERIODO", "COLABORADOR", "PUESTO EVALUADO", "RAMAS (RESUMEN)",
            "PROM.", "% CUMPL.", "EVALUADOR", "ACCIONES",
        ])
        self._tbl_historial.verticalHeader().setVisible(False)
        self._tbl_historial.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tbl_historial.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_historial.setShowGrid(False)
        self._tbl_historial.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        hh = self._tbl_historial.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)
        self._tbl_historial.setColumnWidth(0, 92)
        self._tbl_historial.setColumnWidth(1, 76)
        self._tbl_historial.setColumnWidth(2, 165)
        self._tbl_historial.setColumnWidth(3, 165)
        self._tbl_historial.setColumnWidth(5, 68)
        self._tbl_historial.setColumnWidth(6, 78)
        self._tbl_historial.setColumnWidth(7, 130)
        self._tbl_historial.setColumnWidth(8, 152)

        lay.addWidget(self._tbl_historial, 1)
        return w

    # ── Pestaña 4: Matriz, Puestos y Personal (Solo ADMIN) ────────────────────

    def _build_tab_matriz_admin(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(10)

        self._subtabs_admin = QTabWidget()
        self._subtabs_admin.tabBar().setDrawBase(False)
        self._subtabs_admin.tabBar().setExpanding(False)

        # Sub-pestaña 1: Personal y Puestos Asignados
        sub1 = QWidget()
        s1_lay = QVBoxLayout(sub1)
        s1_lay.setContentsMargins(0, 10, 0, 0)
        s1_lay.setSpacing(10)

        bar_p = QHBoxLayout()
        bar_p.setSpacing(8)
        self._inp_adm_buscar_per = QLineEdit()
        self._inp_adm_buscar_per.setFixedHeight(34)
        self._inp_adm_buscar_per.setPlaceholderText("Buscar colaborador o puesto asignado...")
        self._inp_adm_buscar_per.textChanged.connect(lambda _t: self._render_admin_personal())

        self._btn_adm_sync = QPushButton("Sincronizar Técnicos PESA")
        self._btn_adm_sync.setFixedHeight(34)
        self._btn_adm_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_adm_sync.clicked.connect(self._on_sync_tecnicos)

        self._btn_adm_add_per = QPushButton("+ Agregar Colaborador")
        self._btn_adm_add_per.setProperty("pesa_skip_qss_adapt", True)
        self._btn_adm_add_per.setFixedHeight(34)
        self._btn_adm_add_per.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_adm_add_per.clicked.connect(lambda: self._on_edit_personal(None))

        bar_p.addWidget(self._inp_adm_buscar_per, 1)
        bar_p.addWidget(self._btn_adm_sync)
        bar_p.addWidget(self._btn_adm_add_per)
        s1_lay.addLayout(bar_p)

        self._tbl_adm_personal = QTableWidget(0, 5)
        self._tbl_adm_personal.setHorizontalHeaderLabels([
            "COLABORADOR", "USUARIO PESA", "PUESTOS ASIGNADOS (MULTI-PUESTO)", "ESTADO", "ACCIONES",
        ])
        self._tbl_adm_personal.verticalHeader().setVisible(False)
        self._tbl_adm_personal.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tbl_adm_personal.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_adm_personal.setShowGrid(False)
        self._tbl_adm_personal.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        hh1 = self._tbl_adm_personal.horizontalHeader()
        hh1.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hh1.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh1.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh1.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh1.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._tbl_adm_personal.setColumnWidth(0, 210)
        self._tbl_adm_personal.setColumnWidth(1, 175)
        self._tbl_adm_personal.setColumnWidth(3, 86)
        self._tbl_adm_personal.setColumnWidth(4, 296)
        s1_lay.addWidget(self._tbl_adm_personal, 1)

        # Sub-pestaña 2: Puestos, Ramas y Criterios (Matriz)
        sub2 = QWidget()
        s2_lay = QVBoxLayout(sub2)
        s2_lay.setContentsMargins(0, 10, 0, 0)
        s2_lay.setSpacing(10)

        bar_m = QHBoxLayout()
        bar_m.setSpacing(8)
        bar_m.addWidget(QLabel("Puesto:"))
        self._cmb_adm_puesto = QComboBox()
        self._cmb_adm_puesto.setFixedHeight(34)
        self._cmb_adm_puesto.setMinimumWidth(250)
        self._cmb_adm_puesto.currentIndexChanged.connect(lambda _i: self._render_admin_matriz_puesto())

        self._btn_adm_new_puesto = QPushButton("+ Nuevo Puesto")
        self._btn_adm_new_puesto.setFixedHeight(34)
        self._btn_adm_new_puesto.clicked.connect(lambda: self._on_edit_puesto(None))

        self._btn_adm_edit_puesto = QPushButton("Editar Puesto")
        self._btn_adm_edit_puesto.setFixedHeight(34)
        self._btn_adm_edit_puesto.clicked.connect(self._on_edit_selected_puesto)

        self._btn_adm_del_puesto = QPushButton("Eliminar Puesto")
        self._btn_adm_del_puesto.setFixedHeight(34)
        self._btn_adm_del_puesto.clicked.connect(self._on_delete_selected_puesto)

        self._btn_adm_import_xlsx = QPushButton("Importar / Actualizar desde Excel (.xlsx)")
        self._btn_adm_import_xlsx.setProperty("pesa_skip_qss_adapt", True)
        self._btn_adm_import_xlsx.setFixedHeight(34)
        self._btn_adm_import_xlsx.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_adm_import_xlsx.clicked.connect(self._on_importar_excel)

        bar_m.addWidget(self._cmb_adm_puesto)
        bar_m.addWidget(self._btn_adm_new_puesto)
        bar_m.addWidget(self._btn_adm_edit_puesto)
        bar_m.addWidget(self._btn_adm_del_puesto)
        bar_m.addStretch()
        bar_m.addWidget(self._btn_adm_import_xlsx)
        s2_lay.addLayout(bar_m)

        # Cabecera del puesto seleccionado + botón + Nueva Rama
        info_m = QHBoxLayout()
        self._lbl_adm_puesto_meta = QLabel("")
        self._btn_adm_add_rama = QPushButton("+ Nueva Rama")
        self._btn_adm_add_rama.setFixedHeight(30)
        self._btn_adm_add_rama.clicked.connect(lambda: self._on_edit_rama(None))
        info_m.addWidget(self._lbl_adm_puesto_meta, 1)
        info_m.addWidget(self._btn_adm_add_rama)
        s2_lay.addLayout(info_m)

        sc_m = QScrollArea()
        sc_m.setWidgetResizable(True)
        sc_m.setFrameShape(QFrame.Shape.NoFrame)
        sc_m_body = QWidget()
        self._cfg_ramas_lay = QVBoxLayout(sc_m_body)
        self._cfg_ramas_lay.setContentsMargins(0, 0, 6, 0)
        self._cfg_ramas_lay.setSpacing(12)
        sc_m.setWidget(sc_m_body)
        s2_lay.addWidget(sc_m, 1)

        self._subtabs_admin.addTab(sub1, "Personal y Puestos Asignados")
        self._subtabs_admin.addTab(sub2, "Puestos, Ramas y Criterios (Matriz)")
        self._subtabs_admin.addTab(self._build_subtab_delegaciones(), "Permisos de Evaluación (Delegación)")
        lay.addWidget(self._subtabs_admin, 1)
        return w

    def _build_subtab_delegaciones(self) -> QWidget:
        sub3 = QWidget()
        s3_lay = QVBoxLayout(sub3)
        s3_lay.setContentsMargins(0, 10, 0, 0)
        s3_lay.setSpacing(10)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self._lbl_del_info = QLabel("Asigna qué usuarios pueden evaluar, definir puestos o personalizar medidores por cada colaborador.")
        self._lbl_del_info.setWordWrap(True)
        self._btn_del_reload = QPushButton("Actualizar Delegaciones")
        self._btn_del_reload.setFixedHeight(32)
        self._btn_del_reload.clicked.connect(self._cargar_delegaciones_async)
        self._btn_del_save = QPushButton("Guardar Permisos del Evaluador")
        self._btn_del_save.setProperty("pesa_skip_qss_adapt", True)
        self._btn_del_save.setFixedHeight(34)
        self._btn_del_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_del_save.clicked.connect(self._on_guardar_delegaciones_evaluador)
        top_bar.addWidget(self._lbl_del_info, 1)
        top_bar.addWidget(self._btn_del_reload)
        top_bar.addWidget(self._btn_del_save)
        s3_lay.addLayout(top_bar)

        self._lbl_del_sin_cuenta = QLabel("")
        self._lbl_del_sin_cuenta.setWordWrap(True)
        self._lbl_del_sin_cuenta.setVisible(False)
        s3_lay.addWidget(self._lbl_del_sin_cuenta)

        sp = QSplitter(Qt.Orientation.Horizontal)
        sp.setChildrenCollapsible(False)

        left_w = QWidget()
        ll = QVBoxLayout(left_w)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(6)
        ll.addWidget(QLabel("1. Selecciona cuenta Evaluadora:"))
        self._tbl_adm_evaluadores = QTableWidget(0, 4)
        self._tbl_adm_evaluadores.setHorizontalHeaderLabels(["EVALUADOR", "USUARIO", "ROL", "DELEGADOS"])
        self._tbl_adm_evaluadores.verticalHeader().setVisible(False)
        self._tbl_adm_evaluadores.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tbl_adm_evaluadores.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._tbl_adm_evaluadores.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_adm_evaluadores.setShowGrid(False)
        self._tbl_adm_evaluadores.itemSelectionChanged.connect(self._on_deleg_evaluador_selected)
        hhe = self._tbl_adm_evaluadores.horizontalHeader()
        hhe.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hhe.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hhe.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hhe.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self._tbl_adm_evaluadores.setColumnWidth(1, 110)
        self._tbl_adm_evaluadores.setColumnWidth(2, 95)
        self._tbl_adm_evaluadores.setColumnWidth(3, 86)
        ll.addWidget(self._tbl_adm_evaluadores, 1)
        sp.addWidget(left_w)

        right_w = QWidget()
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(4, 0, 0, 0)
        rl.setSpacing(6)
        self._lbl_del_evaluador = QLabel("2. Colaboradores autorizados para evaluar:")
        self._lbl_del_evaluador.setStyleSheet("font-size: 13px; font-weight: 700;")
        rl.addWidget(self._lbl_del_evaluador)

        filt_r = QHBoxLayout()
        self._inp_del_buscar = QLineEdit()
        self._inp_del_buscar.setFixedHeight(30)
        self._inp_del_buscar.setPlaceholderText("Filtrar colaborador...")
        self._inp_del_buscar.textChanged.connect(lambda _t: self._render_delegaciones_permisos_tabla())
        b_all = QPushButton("Marcar todos")
        b_all.setFixedHeight(30)
        b_all.clicked.connect(lambda: self._toggle_todos_delegados(True))
        b_none = QPushButton("Desmarcar todos")
        b_none.setFixedHeight(30)
        b_none.clicked.connect(lambda: self._toggle_todos_delegados(False))
        filt_r.addWidget(self._inp_del_buscar, 1)
        filt_r.addWidget(b_all)
        filt_r.addWidget(b_none)
        rl.addLayout(filt_r)

        self._tbl_adm_delegados = QTableWidget(0, 4)
        self._tbl_adm_delegados.setHorizontalHeaderLabels(["COLABORADOR A CARGO", "EVALUAR", "PERFILES", "MÉTRICAS"])
        self._tbl_adm_delegados.verticalHeader().setVisible(False)
        self._tbl_adm_delegados.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._tbl_adm_delegados.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_adm_delegados.setShowGrid(False)
        hhd = self._tbl_adm_delegados.horizontalHeader()
        hhd.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hhd.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hhd.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hhd.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self._tbl_adm_delegados.setColumnWidth(1, 84)
        self._tbl_adm_delegados.setColumnWidth(2, 84)
        self._tbl_adm_delegados.setColumnWidth(3, 88)
        rl.addWidget(self._tbl_adm_delegados, 1)
        sp.addWidget(right_w)
        sp.setStretchFactor(0, 38)
        sp.setStretchFactor(1, 62)
        s3_lay.addWidget(sp, 1)
        return sub3

    # ── Carga asíncrona y handlers ────────────────────────────────────────────

    def recargar_todo(self) -> None:
        self._run_bg("mi_alcance", self._repo.obtener_mi_alcance)
        self._run_bg("matriz", self._repo.obtener_matriz)

    def _cargar_delegaciones_async(self) -> None:
        if self._is_admin_user():
            self._run_bg("delegaciones", self._repo.listar_delegaciones)

    def _cargar_tablero_async(self) -> None:
        per = str(self._cmb_t_periodo.currentData() or "")
        pid = self._cmb_t_puesto.currentData()
        area = str(self._cmb_t_area.currentData() or "")
        q = self._inp_t_buscar.text().strip()
        self._run_bg(
            "tablero",
            lambda: self._repo.obtener_tablero(periodo=per, puesto_id=pid, area=area, q=q),
        )

    def _cargar_historial_async(self) -> None:
        per = str(self._cmb_h_periodo.currentData() or "")
        emp_id = self._cmb_h_colab.currentData()
        pid = self._cmb_h_puesto.currentData()
        q = self._inp_h_buscar.text().strip()
        self._run_bg(
            "historial",
            lambda: self._repo.listar_evaluaciones(periodo=per, personal_id=emp_id, puesto_id=pid, q=q),
        )

    def _cargar_estado_colab_async(self) -> None:
        eid = self._cmb_e_colab.currentData()
        if eid is None:
            return
        per = self._cmb_e_periodo.currentText().strip() or ahora_mexico_naive().strftime("%Y-%m")
        self._run_bg(
            "estado_colab",
            lambda: self._repo.obtener_estado_colaborador(int(eid), periodo=per),
        )
        self._cargar_eval_telemetria_async()

    def _cargar_eval_telemetria_async(self) -> None:
        eid = self._cmb_e_colab.currentData()
        if eid is None or not hasattr(self._repo, "obtener_telemetria"):
            return
        per = self._cmb_e_periodo.currentText().strip() or ahora_mexico_naive().strftime("%Y-%m")
        pid = self._eval_puesto_id
        self._run_bg(
            "eval_telemetria",
            lambda x_eid=int(eid), x_per=per, x_pid=pid: self._repo.obtener_telemetria(
                x_eid, periodo=x_per, puesto_id=x_pid
            ),
        )

    def _on_subtab_changed(self, idx: int) -> None:
        self._sync_rbac_tabs()
        if idx == 0:
            if not self._tablero_data:
                self._cargar_tablero_async()
            self._ajustar_columnas_tablero()
            QTimer.singleShot(0, self._ajustar_columnas_tablero)
        elif idx == 1 and self._estado_colab is None:
            self._cargar_estado_colab_async()
        elif idx == 2:
            self._cargar_historial_async()
        elif idx == 3:
            per = str(self._cmb_t_periodo.currentData() or "")
            self._tab_organigrama.cargar(periodo=per, force=True)
        elif idx == 4:
            self._render_admin_personal()
            self._render_admin_matriz_puesto()
            self._cargar_delegaciones_async()

    def _on_worker_done(self, tag: str, seq: int, res: object, err: str) -> None:
        if seq != self._seq.get(tag, 0):
            return
        if err:
            logger.warning("Error en operación '%s': %s", tag, err)
            if tag == "guardar_eval":
                self._btn_e_save.setEnabled(True)
                self._btn_e_save_next.setEnabled(True)
            if tag in ("guardar_eval", "eliminar_eval", "admin_save", "save_puestos", "save_delegaciones", "importar_excel", "export_pdf", "export_excel"):
                QMessageBox.warning(self, "KPI Global", err)
            else:
                try:
                    show_toast(self, err, level="error")
                except Exception:
                    pass
            return

        if tag == "mi_alcance" and isinstance(res, dict):
            self._mi_alcance = res
            self._sync_rbac_tabs()
        elif tag == "delegaciones" and isinstance(res, dict):
            self._apply_delegaciones_data(res)
        elif tag == "save_delegaciones" and isinstance(res, dict):
            self._cargar_delegaciones_async()
            self._swr.invalidate(drop_data=True)
            self._cargar_tablero_async()
            try:
                show_toast(self, "Permisos de delegación guardados correctamente.", level="success")
            except Exception:
                pass
        elif tag == "matriz" and isinstance(res, dict):
            self._apply_matriz_data(res)
            self._cargar_tablero_async()
            self._cargar_estado_colab_async()
            if self._tabs.currentIndex() == 2:
                self._cargar_historial_async()
        elif tag == "tablero" and isinstance(res, dict):
            self._swr.mark_fresh()
            self._apply_tablero_data(res)
        elif tag == "estado_colab" and isinstance(res, dict):
            self._apply_estado_colaborador(res)
        elif tag == "eval_telemetria" and isinstance(res, dict):
            self._eval_telemetria_data = res
            self._refresh_eval_telemetria_box()
            self._recalcular_live_eval()
        elif tag == "evidencia_dialog" and isinstance(res, dict):
            pending = self._pending_evidencia_open
            self._pending_evidencia_open = None
            if pending is not None:
                p_eid, p_nom, p_per, p_just = pending
                self._detail_telemetria_cache[(int(p_eid), str(p_per))] = res
                self._launch_evidencia_dialog(
                    int(p_eid), str(p_nom), str(p_per), res, can_justify=bool(p_just)
                )
        elif tag == "save_puestos" and isinstance(res, dict):
            if isinstance(res.get("matriz"), dict):
                self._apply_matriz_data(res["matriz"])
            if isinstance(res.get("estado_colaborador"), dict):
                self._eval_puesto_id = None
                self._eval_active_rama_id = None
                self._apply_estado_colaborador(res["estado_colaborador"])
            else:
                self._cargar_estado_colab_async()
            self._swr.invalidate(drop_data=True)
            self._cargar_tablero_async()
            try:
                show_toast(self, "Puestos y ramas actualizados correctamente.", level="success")
            except Exception:
                pass
        elif tag == "historial" and isinstance(res, dict):
            self._apply_historial_data(res)
        elif tag == "guardar_eval" and isinstance(res, dict):
            self._btn_e_save.setEnabled(True)
            self._btn_e_save_next.setEnabled(True)
            self._editing_eval_id = None
            try:
                show_toast(self, "Evaluación guardada correctamente.", level="success")
            except Exception:
                pass
            self._swr.invalidate(drop_data=True)
            self._eval_advance_next_pending = bool(getattr(self, "_requested_advance_next", False))
            self._requested_advance_next = False
            self._cargar_estado_colab_async()
            self._cargar_tablero_async()
            if self._tabs.currentIndex() == 2:
                self._cargar_historial_async()
        elif tag == "eliminar_eval":
            try:
                show_toast(self, "Evaluación eliminada.", level="success")
            except Exception:
                pass
            self._swr.invalidate(drop_data=True)
            self._cargar_historial_async()
            self._cargar_tablero_async()
            self._cargar_estado_colab_async()
        elif tag in ("admin_save", "importar_excel") and isinstance(res, dict):
            if isinstance(res.get("matriz"), dict):
                self._apply_matriz_data(res["matriz"])
            else:
                self.recargar_todo()
            self._cargar_tablero_async()
            self._cargar_estado_colab_async()
            msg = "Matriz actualizada desde Excel." if tag == "importar_excel" else "Cambios guardados."
            try:
                show_toast(self, msg, level="success")
            except Exception:
                pass
        elif tag == "export_pdf" and isinstance(res, dict):
            self._abrir_archivo_exportado(res["path"], "PDF")
        elif tag == "export_excel" and isinstance(res, dict):
            self._abrir_archivo_exportado(res["path"], "Excel")

    # ── Hidratación de catálogos y vistas ─────────────────────────────────────

    def _apply_matriz_data(self, data: Dict[str, Any]) -> None:
        self._matriz_data = data
        self._puestos = [dict(p) for p in (data.get("puestos") or []) if p.get("activo", True)]
        self._puestos_by_id = {int(p["id"]): p for p in self._puestos}
        self._personal = [dict(p) for p in (data.get("personal") or [])]
        self._usuarios_pesa = [dict(u) for u in (data.get("usuarios_pesa") or [])]
        self._periodos = list(data.get("periodos_disponibles") or [])
        self._areas = list(data.get("areas") or [])

        # Combos Tablero
        self._repopulate_combo(
            self._cmb_t_periodo,
            [("Todos los periodos", "")] + [(p, p) for p in self._periodos],
            keep_current=True,
            default_index=1 if self._periodos else 0,
        )
        self._repopulate_combo(
            self._cmb_t_puesto,
            [("Todos los puestos", None)] + [(f"{p['nombre']} ({p['area']})", int(p["id"])) for p in self._puestos],
            keep_current=True,
        )
        self._repopulate_combo(
            self._cmb_t_area,
            [("Todas las áreas", "")] + [(a, a) for a in self._areas],
            keep_current=True,
        )

        # Combos Evaluar
        activos = [p for p in self._personal if p.get("activo", True)]
        self._repopulate_combo(
            self._cmb_e_colab,
            [(p["nombre_completo"], int(p["id"])) for p in activos],
            keep_current=True,
        )
        cur_p_txt = self._cmb_e_periodo.currentText().strip()
        self._cmb_e_periodo.blockSignals(True)
        self._cmb_e_periodo.clear()
        for per in self._periodos:
            self._cmb_e_periodo.addItem(per, per)
        if cur_p_txt and self._cmb_e_periodo.findText(cur_p_txt) < 0:
            self._cmb_e_periodo.insertItem(0, cur_p_txt, cur_p_txt)
        if cur_p_txt:
            self._cmb_e_periodo.setCurrentText(cur_p_txt)
        elif self._periodos:
            self._cmb_e_periodo.setCurrentIndex(0)
        self._cmb_e_periodo.blockSignals(False)

        # Combos Historial
        self._repopulate_combo(
            self._cmb_h_periodo,
            [("Todos los periodos", "")] + [(p, p) for p in self._periodos],
            keep_current=True,
        )
        self._repopulate_combo(
            self._cmb_h_colab,
            [("Todos los colaboradores", None)] + [(p["nombre_completo"], int(p["id"])) for p in self._personal],
            keep_current=True,
        )
        self._repopulate_combo(
            self._cmb_h_puesto,
            [("Todos los puestos", None)] + [(p["nombre"], int(p["id"])) for p in self._puestos],
            keep_current=True,
        )

        # Combo Admin Puesto
        self._repopulate_combo(
            self._cmb_adm_puesto,
            [(f"{p['nombre']} · {p['area']}", int(p["id"])) for p in self._puestos],
            keep_current=True,
        )

        self._render_admin_personal()
        self._render_admin_matriz_puesto()

    @staticmethod
    def _repopulate_combo(
        cmb: QComboBox,
        items: List[tuple[str, Any]],
        *,
        keep_current: bool = True,
        default_index: int = 0,
    ) -> None:
        prev = cmb.currentData() if keep_current else None
        had_items = cmb.count() > 0
        cmb.blockSignals(True)
        cmb.clear()
        for lbl, val in items:
            cmb.addItem(str(lbl), val)
        if keep_current and had_items:
            idx = cmb.findData(prev)
            cmb.setCurrentIndex(idx if idx >= 0 else min(default_index, max(0, cmb.count() - 1)))
        elif cmb.count() > 0:
            cmb.setCurrentIndex(min(default_index, cmb.count() - 1))
        cmb.blockSignals(False)

    # ── Renderizado Tablero y Master-Detail ───────────────────────────────────

    def _apply_tablero_data(self, data: Dict[str, Any]) -> None:
        self._tablero_data = data
        c = _theme_colors()
        kpis = data.get("kpis") or {}
        prom_cump = float(kpis.get("promedio_cumplimiento") or 0.0)
        prom_esc = float(kpis.get("promedio_escala") or 0.0)
        delta_m = kpis.get("delta_mes_anterior")
        erp_avg = kpis.get("cumplimiento_erp_promedio")
        idx_obj = float(kpis.get("indice_objetividad") or 0.0)
        mejor = kpis.get("mejor_desempeno") or {}
        cob = kpis.get("cobertura_puestos") or {}
        sem = kpis.get("semaforo_global") or {}

        col_prom = c["green"] if prom_cump >= 90.0 else (c["amber"] if prom_cump >= 75.0 else (c["red"] if prom_cump > 0 else c["ts"]))
        delta_txt = f"{float(delta_m):+.1f}% vs ant." if delta_m is not None else ""
        delta_tone = "green" if (delta_m is not None and float(delta_m) >= 0) else ("red" if delta_m is not None else "neutral")
        self._card_prom.set_data(
            f"{prom_cump:.1f}%" if prom_cump > 0 else "0.0%",
            f"Escala: {prom_esc:.2f}/5 · Líder: {mejor.get('texto', 'Sin datos')}",
            col_prom,
            progress_pct=prom_cump if prom_cump > 0 else None,
            delta_txt=delta_txt,
            delta_tone=delta_tone,
        )

        if erp_avg is not None:
            erp_f = float(erp_avg)
            erp_col = c["green"] if erp_f >= 95.0 else (c["amber"] if erp_f >= 75.0 else c["red"])
            self._card_mejor.set_data(
                f"{erp_f:.1f}%",
                "Órdenes cerradas, calidad PDF y SLA en vivo",
                erp_col,
                progress_pct=erp_f,
            )
        else:
            self._card_mejor.set_data(
                "Sin muestra",
                "Sin órdenes ERP cerradas en el periodo",
                c["ts"],
                progress_pct=None,
            )

        pct_comp = max(0.0, 100.0 - idx_obj)
        self._card_cob.set_data(
            f"{idx_obj:.0f}%",
            f"Datos duros {idx_obj:.0f}% · Competencias {pct_comp:.0f}%",
            c["cobalt"] if idx_obj >= 50.0 else c["amber"],
            progress_pct=idx_obj,
            bicolor_pct_b=pct_comp,
            bicolor_b_hex=c["ts"],
        )

        n_ev_p = int(cob.get("evaluados") or 0)
        n_as_p = int(cob.get("asignados") or 0)
        n_v = int(sem.get("verde") or 0)
        n_a = int(sem.get("amarillo") or 0)
        n_r = int(sem.get("rojo") or 0)
        n_pend = int(sem.get("pendientes") or 0)
        cov_pct = (n_ev_p / n_as_p * 100.0) if n_as_p > 0 else 0.0
        sem_col = c["red"] if n_r > 0 else (c["amber"] if n_a > 0 else (c["green"] if n_v > 0 else c["ts"]))
        self._card_sem.set_data(
            f"{n_ev_p} / {n_as_p} evaluados",
            f"Pendientes: {n_pend} · Meta Verde ≥ 90% · Amar. ≥ 75%",
            sem_col,
            progress_pct=cov_pct if n_as_p > 0 else None,
            delta_txt=f"{n_v}V · {n_a}A · {n_r}R",
            delta_tone="green" if (n_v > 0 and n_r == 0) else ("red" if n_r > 0 else ("amber" if n_a > 0 else "neutral")),
        )

        self._render_ranking_rows()

    def _render_ranking_rows(self) -> None:
        if not self._tablero_data:
            return
        c = _theme_colors()
        raw_ranking = list(self._tablero_data.get("ranking") or [])
        cov_mode = str(self._cmb_t_cobertura.currentData() or "") if hasattr(self, "_cmb_t_cobertura") else ""
        q_local = normalizar_nombre_clave(self._inp_t_buscar.text().strip()) if hasattr(self, "_inp_t_buscar") else ""

        ranking: List[Dict[str, Any]] = []
        for row in raw_ranking:
            rcob = row.get("cobertura_puestos") or {}
            ev_n = int(rcob.get("evaluados") or 0)
            if cov_mode == "EVALUADOS" and ev_n <= 0:
                continue
            if cov_mode == "PENDIENTES" and ev_n > 0:
                continue
            if q_local:
                p_txt = " ".join(str(p.get("puesto_nombre") or "") for p in (row.get("puestos_asignados") or []))
                hay = f"{row.get('nombre', '')} {row.get('puesto_legacy', '')} {p_txt}"
                if q_local not in normalizar_nombre_clave(hay):
                    continue
            ranking.append(row)

        prev_pid = self._selected_ranking_row.get("personal_id") if self._selected_ranking_row else None

        self._tbl_ranking.setUpdatesEnabled(False)
        try:
            self._tbl_ranking.setRowCount(len(ranking))
            for r_idx, row in enumerate(ranking):
                self._tbl_ranking.setRowHeight(r_idx, 56)
                it_pos = QTableWidgetItem(str(row.get("posicion") or r_idx + 1))
                it_pos.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it_pos.setData(Qt.ItemDataRole.UserRole, row)
                self._tbl_ranking.setItem(r_idx, 0, it_pos)

                # Col 1: Avatar circular 30px + Nombre + Subtítulo discreto
                w1 = QWidget()
                w1.setStyleSheet("background: transparent;")
                h1 = QHBoxLayout(w1)
                h1.setContentsMargins(6, 6, 6, 6)
                h1.setSpacing(10)

                nom_full = str(row.get("nombre") or "")
                av = QLabel(self._iniciales_nombre(nom_full))
                av.setProperty("pesa_skip_qss_adapt", True)
                av.setFixedSize(30, 30)
                av.setAlignment(Qt.AlignmentFlag.AlignCenter)
                av.setStyleSheet(
                    f"background: {c['muted']}; color: {c['tp']}; border: 1px solid {c['border']};"
                    " border-radius: 15px; font-size: 11px; font-weight: 700;"
                )
                h1.addWidget(av)

                l1 = QVBoxLayout()
                l1.setContentsMargins(0, 0, 0, 0)
                l1.setSpacing(1)
                lbl_n = QLabel(nom_full)
                lbl_n.setStyleSheet(f"color: {c['tp']}; font-size: 12.5px; font-weight: 700; background: transparent;")
                l1.addWidget(lbl_n)

                conf_adm = bool(row.get("puestos_confirmados_admin", False))
                qpdf = row.get("calidad_pdf_porcentaje")
                if not conf_adm:
                    sub_t = "• Puestos sin confirmar"
                    sub_col = c["amber_fg"]
                elif qpdf is not None:
                    sub_t = f"Calidad PDF: {float(qpdf):.1f}%"
                    sub_col = c["ts"]
                else:
                    sub_t = str(row.get("puesto_legacy") or "Personal PESA")
                    sub_col = c["ts"]
                lbl_s = QLabel(sub_t)
                lbl_s.setStyleSheet(f"color: {sub_col}; font-size: 10.5px; font-weight: 600; background: transparent;")
                l1.addWidget(lbl_s)
                h1.addLayout(l1, 1)
                self._tbl_ranking.setCellWidget(r_idx, 1, w1)

                # Col 2: Cápsulas limpias de puestos (máx 2 + "+N")
                w2 = QWidget()
                w2.setStyleSheet("background: transparent;")
                l2 = QHBoxLayout(w2)
                l2.setContentsMargins(6, 4, 6, 4)
                l2.setSpacing(6)
                puestos_det = list(row.get("puestos_asignados") or [])
                if puestos_det:
                    for pd in puestos_det[:2]:
                        ev_ok = pd.get("estado") == "EVALUADO"
                        dot = "●" if ev_ok else "○"
                        pct_t = f" · {float(pd.get('porcentaje_cumplimiento') or 0):.0f}%" if ev_ok else ""
                        chip = QLabel(f"{dot} {pd.get('puesto_nombre')}{pct_t}")
                        chip.setProperty("pesa_skip_qss_adapt", True)
                        ch_bg = c["green_bg"] if ev_ok else c["muted"]
                        ch_fg = c["green_fg"] if ev_ok else c["ts"]
                        chip.setStyleSheet(
                            f"background: {ch_bg}; color: {ch_fg}; border: 1px solid {c['border']};"
                            " border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
                        )
                        l2.addWidget(chip)
                    if len(puestos_det) > 2:
                        more = QLabel(f"+{len(puestos_det) - 2}")
                        more.setProperty("pesa_skip_qss_adapt", True)
                        more.setStyleSheet(
                            f"background: {c['muted']}; color: {c['ts']}; border-radius: 5px;"
                            " padding: 2px 6px; font-size: 10.5px; font-weight: 700;"
                        )
                        l2.addWidget(more)
                else:
                    lbl_no = QLabel("Sin perfil definido")
                    lbl_no.setStyleSheet(f"color: {c['ts']}; font-size: 11px;")
                    l2.addWidget(lbl_no)
                l2.addStretch()
                self._tbl_ranking.setCellWidget(r_idx, 2, w2)

                # Col 3: Avance (evaluados / asignados)
                rcob = row.get("cobertura_puestos") or {}
                ev_n, as_n = int(rcob.get("evaluados") or 0), int(rcob.get("asignados") or 0)
                it_cob = QTableWidgetItem(f"{ev_n} / {as_n}")
                it_cob.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._tbl_ranking.setItem(r_idx, 3, it_cob)

                # Col 4: Cumplimiento con mini-barra de progreso y escala
                sem_r = str(row.get("semaforo_consolidado") or "SIN_DATOS")
                _, _, sem_bar_col = _sem_colors(sem_r, c)
                cump_v = float(row.get("cumplimiento_consolidado") or 0.0) if ev_n > 0 else None
                prom_sub = f"{float(row.get('promedio_consolidado') or 0.0):.2f}/5" if ev_n > 0 else ""
                w4 = _MiniPctBarCell(cump_v, prom_sub, sem_bar_col, c, self._tbl_ranking)
                self._tbl_ranking.setCellWidget(r_idx, 4, w4)

                # Col 5: Estado Pill con punto 6px
                w5 = QWidget()
                w5.setStyleSheet("background: transparent;")
                l5 = QHBoxLayout(w5)
                l5.setContentsMargins(6, 0, 6, 0)
                l5.setAlignment(Qt.AlignmentFlag.AlignCenter)
                s_bg, s_fg, _ = _sem_colors(sem_r, c)
                pill = QLabel(f"● {_sem_label(sem_r)}")
                pill.setProperty("pesa_skip_qss_adapt", True)
                pill.setStyleSheet(
                    f"background: {s_bg}; color: {s_fg}; border-radius: 6px;"
                    " padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
                )
                l5.addWidget(pill)
                self._tbl_ranking.setCellWidget(r_idx, 5, w5)
        finally:
            self._tbl_ranking.setUpdatesEnabled(True)
        self._ajustar_columnas_tablero()

        if ranking:
            target_idx = 0
            if prev_pid is not None:
                for i, r in enumerate(ranking):
                    if int(r["personal_id"]) == int(prev_pid):
                        target_idx = i
                        break
            self._tbl_ranking.selectRow(target_idx)
            self._selected_ranking_row = ranking[target_idx]
            self._render_detail_panel()
        else:
            self._selected_ranking_row = None
            self._render_detail_panel()

    def _on_ranking_selection_changed(self) -> None:
        sel = self._tbl_ranking.selectedItems()
        if not sel:
            return
        row_idx = sel[0].row()
        it0 = self._tbl_ranking.item(row_idx, 0)
        if it0 is None:
            return
        row_data = it0.data(Qt.ItemDataRole.UserRole)
        if isinstance(row_data, dict):
            self._selected_ranking_row = row_data
            self._selected_detail_puesto_id = None  # Iniciar en Consolidado al cambiar de colaborador
            self._render_detail_panel()

    def _select_detail_puesto(self, puesto_id: Optional[int]) -> None:
        self._selected_detail_puesto_id = puesto_id
        self._render_detail_panel()

    def eventFilter(self, watched, event) -> bool:
        try:
            if (
                hasattr(self, "_tbl_ranking")
                and self._tbl_ranking is not None
                and watched is self._tbl_ranking.viewport()
                and event is not None
                and event.type() in (QEvent.Type.Resize, QEvent.Type.Show)
            ):
                self._ajustar_columnas_tablero()
        except Exception:
            pass
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._ajustar_columnas_tablero()

    def _ajustar_columnas_tablero(self) -> None:
        if not hasattr(self, "_tbl_ranking") or self._tbl_ranking is None:
            return
        if getattr(self, "_adj_cols_busy", False):
            return
        self._adj_cols_busy = True
        try:
            self._ajustar_columnas_tablero_impl()
        finally:
            self._adj_cols_busy = False

    def _ajustar_columnas_tablero_impl(self) -> None:
        hh = self._tbl_ranking.horizontalHeader()
        fm_h = hh.fontMetrics()
        is_compact = bool(getattr(self, "_is_compact", False))

        def _need(col_i: int, base_w: int, pad: int = 22) -> int:
            it = self._tbl_ranking.horizontalHeaderItem(col_i)
            txt = it.text() if it is not None else ""
            return max(base_w, fm_h.horizontalAdvance(txt) + pad)

        w0 = _need(0, 34 if is_compact else 38, 12)
        w3 = _need(3, 66 if is_compact else 78, 16)
        w4 = _need(4, 102 if is_compact else 120, 18)
        w5 = _need(5, 92 if is_compact else 108, 18)

        self._tbl_ranking.setColumnWidth(0, w0)
        self._tbl_ranking.setColumnWidth(3, w3)
        self._tbl_ranking.setColumnWidth(4, w4)
        self._tbl_ranking.setColumnWidth(5, w5)

        vp_w = self._tbl_ranking.viewport().width() if self._tbl_ranking.isVisible() else 0
        fixed_sum = w0 + w3 + w4 + w5
        rem = (vp_w - fixed_sum) if vp_w > 0 else (380 if is_compact else 460)
        w1_base = _need(1, 180 if is_compact else 225, 22)
        w2_base = _need(2, 165 if is_compact else 210, 22)

        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        if vp_w > 0 and rem >= (w1_base + w2_base):
            w1 = max(w1_base, min(285, int(rem * 0.46), rem - w2_base))
            self._tbl_ranking.setColumnWidth(1, w1)
            hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self._tbl_ranking.setColumnWidth(2, max(w2_base, rem - w1))
            hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        else:
            hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self._tbl_ranking.setColumnWidth(1, w1_base)
            self._tbl_ranking.setColumnWidth(2, w2_base)

    def _reset_detail_scroll_top(self) -> None:
        try:
            if hasattr(self, "_det_scroll") and self._det_scroll is not None:
                sb = self._det_scroll.verticalScrollBar()
                if sb is not None:
                    sb.setValue(0)
        except Exception:
            pass

    @staticmethod
    def _iniciales_nombre(nombre: str) -> str:
        parts = [p for p in str(nombre or "").strip().split() if p]
        if not parts:
            return "PE"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[1][0]).upper()

    def _render_detail_panel(self) -> None:
        _clear_layout(self._detail_root_lay)
        self._detail_lbl_name = None
        self._detail_ring = None
        c = _theme_colors()
        row = self._selected_ranking_row
        if not row:
            empty = QLabel("Selecciona un colaborador en la tabla para consultar su detalle multi-puesto y desglose por ramas.")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {c['ts']}; font-size: 12.5px; padding: 32px;")
            self._detail_root_lay.addWidget(empty)
            self._detail_root_lay.addStretch()
            self._reset_detail_scroll_top()
            return

        eid = int(row["personal_id"])
        puestos_det = list(row.get("puestos_asignados") or [])
        active_pd: Optional[Dict[str, Any]] = None
        if self._selected_detail_puesto_id is not None:
            active_pd = next((x for x in puestos_det if int(x["puesto_id"]) == int(self._selected_detail_puesto_id)), None)

        can_perf = self._can_edit_perfiles_for(eid)
        can_met = self._can_edit_metricas_for(eid)
        can_eval = self._can_eval_for(eid)
        is_comp = bool(getattr(self, "_is_compact", False))
        det_parent = getattr(self, "_detail_body", self._detail_card)

        # 1. Cabecera limpia: Avatar 40px + Nombre + Evaluadores + KpiPillarRingWidget
        top_box = QHBoxLayout()
        top_box.setSpacing(10)

        av_lbl = QLabel(self._iniciales_nombre(str(row.get("nombre") or "")))
        av_lbl.setProperty("pesa_skip_qss_adapt", True)
        av_lbl.setFixedSize(40, 40)
        av_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        av_lbl.setStyleSheet(
            f"background: {c['muted']}; color: {c['tp']}; border: 1px solid {c['border']};"
            " border-radius: 20px; font-size: 13px; font-weight: 700;"
        )
        top_box.addWidget(av_lbl, 0, Qt.AlignmentFlag.AlignTop)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        lbl_nom = QLabel(str(row.get("nombre") or ""))
        lbl_nom.setWordWrap(True)
        lbl_nom.setStyleSheet(f"color: {c['tp']}; font-size: {'14.5px' if is_comp else '16px'}; font-weight: 700;")
        self._detail_lbl_name = lbl_nom
        info_col.addWidget(lbl_nom)

        rcob = row.get("cobertura_puestos") or {}
        lbl_cob = QLabel(f"Avance en periodo: {int(rcob.get('evaluados') or 0)} de {int(rcob.get('asignados') or 0)} puestos evaluados")
        lbl_cob.setStyleSheet(f"color: {c['ts']}; font-size: 11.5px;")
        info_col.addWidget(lbl_cob)

        evals_del = list(row.get("evaluadores_asignados") or [])
        evals_names = ", ".join(str(d.get("evaluador_nombre") or "") for d in evals_del if d.get("evaluador_nombre"))
        lbl_evals = QLabel(f"Evaluadores: {evals_names}" if evals_names else "Evaluadores: Solo Administrador")
        lbl_evals.setWordWrap(True)
        lbl_evals.setStyleSheet(f"color: {c['ts']}; font-size: 11px;")
        info_col.addWidget(lbl_evals)

        if not bool(row.get("puestos_confirmados_admin", False)):
            lbl_unconf = QLabel("• Puestos sugeridos · Pendiente confirmar")
            lbl_unconf.setStyleSheet(f"color: {c['amber_fg']}; font-size: 11px; font-weight: 600;")
            info_col.addWidget(lbl_unconf)

        qpdf = row.get("calidad_pdf_porcentaje")
        if qpdf is not None:
            lbl_pdf = QLabel(f"Calidad PDF (Revisión Formatos): {float(qpdf):.1f}%")
            lbl_pdf.setStyleSheet(f"color: {c['ts']}; font-size: 11px; font-weight: 600;")
            info_col.addWidget(lbl_pdf)

        ring_sz = 80 if is_comp else 92
        ring = KpiPillarRingWidget(ring_sz, det_parent)
        self._detail_ring = ring
        if active_pd is not None:
            if active_pd.get("estado") == "EVALUADO":
                ring.set_pillar_data(
                    cumplimiento=float(active_pd.get("porcentaje_cumplimiento") or 0.0),
                    promedio_5=float(active_pd.get("promedio_global") or 0.0),
                    semaforo=str(active_pd.get("semaforo") or "ROJO"),
                    score_erp=active_pd.get("score_erp"),
                    score_numerico=active_pd.get("score_numerico"),
                    score_comp=active_pd.get("score_comp"),
                    pct_datos_duros=float(active_pd.get("porcentaje_datos_duros") or 0.0),
                )
            else:
                ring.set_pillar_data(
                    cumplimiento=0.0,
                    promedio_5=0.0,
                    semaforo="SIN_DATOS",
                    score_erp=row.get("score_erp"),
                    label_sub="Pendiente",
                )
        else:
            ev_cnt = int(rcob.get("evaluados") or 0)
            ring.set_pillar_data(
                cumplimiento=float(row.get("cumplimiento_consolidado") or 0.0),
                promedio_5=float(row.get("promedio_consolidado") or 0.0),
                semaforo=str(row.get("semaforo_consolidado") or "SIN_DATOS"),
                score_erp=row.get("score_erp"),
                score_numerico=row.get("score_numerico"),
                score_comp=row.get("score_comp"),
                pct_datos_duros=float(row.get("indice_objetividad") or 0.0),
                label_sub=f"{float(row.get('promedio_consolidado') or 0.0):.2f}/5" if ev_cnt > 0 else "Sin eval.",
            )

        top_box.addLayout(info_col, 1)
        top_box.addWidget(ring)
        self._detail_root_lay.addLayout(top_box)

        # 2. Barra de acciones compacta (outline + Evaluar carbón sobrio)
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        target_puesto_id = (
            int(active_pd["puesto_id"])
            if active_pd is not None
            else (int(puestos_det[0]["puesto_id"]) if puestos_det else None)
        )
        per_str = (
            str(self._cmb_t_periodo.currentData() or self._cmb_t_periodo.currentText() or "").strip()
            or ahora_mexico_naive().strftime("%Y-%m")
        )
        colab_nom = str(row.get("nombre") or "Colaborador")
        if hasattr(self._repo, "obtener_telemetria"):
            btn_evid = QPushButton("Evidencia ERP")
            btn_evid.setFixedHeight(28)
            btn_evid.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_evid.clicked.connect(
                lambda _=False, x_eid=eid, x_nom=colab_nom, x_per=per_str, x_j=can_eval: self._abrir_evidencia_erp(
                    x_eid, x_nom, x_per, can_justify=x_j
                )
            )
            act_row.addWidget(btn_evid)
        if can_perf:
            emp_obj = next((p for p in self._personal if int(p["id"]) == eid), None)
            btn_def_d = QPushButton("✎ Puestos")
            btn_def_d.setFixedHeight(28)
            btn_def_d.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_def_d.clicked.connect(lambda _=False, eo=emp_obj: self._on_definir_puestos_colaborador(eo))
            act_row.addWidget(btn_def_d)
        if can_met and target_puesto_id is not None:
            btn_met_d = QPushButton("⚙ Métricas")
            btn_met_d.setFixedHeight(28)
            btn_met_d.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_met_d.clicked.connect(lambda _=False, x_eid=eid, x_pid=target_puesto_id: self._abrir_gestionar_metricas(x_eid, x_pid))
            act_row.addWidget(btn_met_d)
        act_row.addStretch()
        if can_eval and target_puesto_id is not None:
            btn_ev_top = QPushButton("Evaluar")
            btn_ev_top.setProperty("pesa_skip_qss_adapt", True)
            btn_ev_top.setFixedHeight(28)
            btn_ev_top.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ev_top.setStyleSheet(
                f"QPushButton {{ background: {c['dark_btn']}; color: {c['dark_btn_fg']};"
                f" border: none; border-radius: 7px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }}"
                f"QPushButton:hover {{ background: {c['dark_btn_hover']}; }}"
            )
            btn_ev_top.clicked.connect(lambda _=False, x_eid=eid, x_pid=target_puesto_id: self._ir_a_evaluar(x_eid, x_pid))
            act_row.addWidget(btn_ev_top)
        if act_row.count() > 1:
            self._detail_root_lay.addLayout(act_row)

        # 3. Pills selectoras neutras (CERO bordes rojos): Consolidado | Puesto 1 | ...
        pills_row = QHBoxLayout()
        pills_row.setSpacing(6)
        btn_con = QPushButton("Consolidado")
        btn_con.setProperty("pesa_skip_qss_adapt", True)
        btn_con.setFixedHeight(28)
        btn_con.setCursor(Qt.CursorShape.PointingHandCursor)
        is_con = active_pd is None
        btn_con.setStyleSheet(
            f"QPushButton {{ background: {c['sel_bg'] if is_con else 'transparent'}; color: {c['sel_fg'] if is_con else c['ts']};"
            f" border: 1px solid {c['sel_brd'] if is_con else c['border']};"
            " border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
        )
        btn_con.clicked.connect(lambda: self._select_detail_puesto(None))
        pills_row.addWidget(btn_con)

        for pd in puestos_det:
            pid = int(pd["puesto_id"])
            is_act = active_pd is not None and int(active_pd["puesto_id"]) == pid
            ev_ok = pd.get("estado") == "EVALUADO"
            lbl_p = f"✓ {pd.get('puesto_nombre')} ({float(pd.get('porcentaje_cumplimiento') or 0):.0f}%)" if ev_ok else f"• {pd.get('puesto_nombre')}"
            bp = QPushButton(lbl_p)
            bp.setProperty("pesa_skip_qss_adapt", True)
            bp.setFixedHeight(28)
            bp.setCursor(Qt.CursorShape.PointingHandCursor)
            bp.setStyleSheet(
                f"QPushButton {{ background: {c['sel_bg'] if is_act else 'transparent'}; color: {c['sel_fg'] if is_act else c['ts']};"
                f" border: 1px solid {c['sel_brd'] if is_act else c['border']};"
                " border-radius: 7px; padding: 0 9px; font-size: 11px; font-weight: 600; }"
            )
            bp.clicked.connect(lambda _=False, x_pid=pid: self._select_detail_puesto(x_pid))
            pills_row.addWidget(bp)
        pills_row.addStretch()
        self._detail_root_lay.addLayout(pills_row)

        self._detail_root_lay.addWidget(_make_hline(c, det_parent))

        # 4. Tendencia histórica 6m
        tend_pts = list(row.get("tendencia_6m") or [])
        trend_w = KpiTrendChartWidget(height_px=122 if is_comp else 130, parent=det_parent)
        trend_w.set_compact(is_comp)
        trend_w.set_series(tend_pts, meta_pct=90.0)
        self._detail_root_lay.addWidget(trend_w)

        # 5. Desglose de Pilares aplicables (omitir N/A con peso 0 y sin muestra para evitar ruido)
        src_obj = active_pd if active_pd is not None else row
        sc_erp = src_obj.get("score_erp")
        sc_num = src_obj.get("score_numerico")
        sc_cmp = src_obj.get("score_comp")

        ref_p = None
        if active_pd is not None:
            ref_p = self._puestos_by_id.get(int(active_pd["puesto_id"]))
        elif len(puestos_det) == 1:
            ref_p = self._puestos_by_id.get(int(puestos_det[0]["puesto_id"]))
        w_erp = float(ref_p.get("peso_pilar_erp") or 0.0) if ref_p else (1.0 if sc_erp is not None else 0.0)
        w_num = float(ref_p.get("peso_pilar_numerico") or 0.0) if ref_p else (1.0 if sc_num is not None else 0.0)

        pillar_rows: List[tuple[str, Any, float, str, str]] = []
        if sc_erp is not None or w_erp > 0.0:
            pillar_rows.append(("Pilar 1 · Telemetría Automática ERP", sc_erp, 95.0, "AUTO", "Órdenes cerradas, calidad PDF y SLA en vivo"))
        if sc_num is not None or w_num > 0.0:
            pillar_rows.append(("Pilar 2 · Metas Numéricas Real vs. Meta", sc_num, 90.0, "META", "KPIs cuantitativos verificables del periodo"))
        pillar_rows.append(("Competencias Matriz NR", sc_cmp, 90.0, "NR", "Evaluación por niveles 1–5 con evidencia"))

        self._detail_root_lay.addWidget(_make_hline(c, det_parent))
        lbl_pb = QLabel("DESGLOSE DE PILARES")
        lbl_pb.setStyleSheet(f"color: {c['ts']}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
        self._detail_root_lay.addWidget(lbl_pb)
        for b_tit, b_val, b_meta, b_src, b_det in pillar_rows:
            bb = KpiBulletBarWidget(det_parent)
            bb.set_compact(True)
            bb.set_indicator(b_tit, float(b_val) if b_val is not None else None, meta_pct=b_meta, detalle_texto=b_det, sin_muestra=(b_val is None), badge_fuente=b_src)
            self._detail_root_lay.addWidget(bb)

        def _add_criterios_preview(parent_lay: QVBoxLayout, pd_obj: Dict[str, Any]) -> None:
            cres = pd_obj.get("criterios_resumen") or {}
            nk = int(cres.get("kpis") or 0)
            nh = int(cres.get("habilidades") or 0)
            nc = int(cres.get("conocimientos") or 0)
            npers = int(cres.get("personalizados") or 0)
            if nk + nh + nc <= 0:
                return
            meta_txt = f"KPIs: {nk}  ·  Habilidades: {nh}  ·  Conocimientos: {nc}"
            if npers > 0:
                meta_txt += f"  ·  {npers} personalizados"
            lbl_m = QLabel(meta_txt)
            lbl_m.setWordWrap(True)
            lbl_m.setStyleSheet(f"color: {c['ts']}; font-size: 11px; font-weight: 600;")
            parent_lay.addWidget(lbl_m)
            for tk in (cres.get("top_kpis") or [])[:4]:
                tag = " · Personalizado" if tk.get("es_personalizado") else ""
                row_k = QLabel(f"• {tk.get('nombre', '')}  (NR {float(tk.get('nivel_requerido') or 4):g}{tag})")
                row_k.setWordWrap(True)
                row_k.setStyleSheet(f"color: {c['tp']}; font-size: 11px; padding-left: 4px;")
                parent_lay.addWidget(row_k)

        # 6. Resumen plano por puesto (sin tarjetas anidadas con borde)
        if active_pd is None:
            if not puestos_det:
                self._detail_root_lay.addWidget(_make_hline(c, det_parent))
                lbl_np = QLabel("Este colaborador aún no tiene puestos asignados en la Matriz.")
                lbl_np.setWordWrap(True)
                lbl_np.setStyleSheet(f"color: {c['ts']}; padding: 8px 0;")
                self._detail_root_lay.addWidget(lbl_np)
            for pd in puestos_det:
                pid = int(pd["puesto_id"])
                self._detail_root_lay.addWidget(_make_hline(c, det_parent))
                cl = QVBoxLayout()
                cl.setContentsMargins(0, 2, 0, 2)
                cl.setSpacing(5)

                h_r = QHBoxLayout()
                lbl_pt = QLabel(f"{pd.get('puesto_nombre')}  ({pd.get('area')})")
                lbl_pt.setStyleSheet(f"color: {c['tp']}; font-size: 12.5px; font-weight: 700;")
                h_r.addWidget(lbl_pt, 1)

                if pd.get("estado") == "EVALUADO":
                    sbg, sfg, _ = _sem_colors(str(pd.get("semaforo") or "ROJO"), c)
                    st_l = QLabel(f"{float(pd.get('porcentaje_cumplimiento') or 0):.1f}% · {float(pd.get('promedio_global') or 0):.2f}/5")
                    st_l.setProperty("pesa_skip_qss_adapt", True)
                    st_l.setStyleSheet(f"background: {sbg}; color: {sfg}; border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 700;")
                    h_r.addWidget(st_l)
                    cl.addLayout(h_r)
                    rm_parts = [f"{rm.get('nombre')}: {float(rm.get('promedio') or 0):.2f}" for rm in (pd.get('ramas_desglose') or [])]
                    lbl_rms = QLabel("  ·  ".join(rm_parts) or "Evaluado")
                    lbl_rms.setWordWrap(True)
                    lbl_rms.setStyleSheet(f"color: {c['ts']}; font-size: 11px;")
                    cl.addWidget(lbl_rms)
                    _add_criterios_preview(cl, pd)
                else:
                    if can_met:
                        b_met = QPushButton("⚙ Métricas")
                        b_met.setFixedHeight(25)
                        b_met.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._abrir_gestionar_metricas(x_eid, x_pid))
                        h_r.addWidget(b_met)
                    if can_eval:
                        btn_ev = QPushButton("Evaluar")
                        btn_ev.setProperty("pesa_skip_qss_adapt", True)
                        btn_ev.setFixedHeight(25)
                        btn_ev.setCursor(Qt.CursorShape.PointingHandCursor)
                        btn_ev.setStyleSheet(
                            f"QPushButton {{ background: {c['dark_btn']}; color: {c['dark_btn_fg']};"
                            f" border: none; border-radius: 6px; padding: 0 10px; font-size: 11px; font-weight: 700; }}"
                            f"QPushButton:hover {{ background: {c['dark_btn_hover']}; }}"
                        )
                        btn_ev.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._ir_a_evaluar(x_eid, x_pid))
                        h_r.addWidget(btn_ev)
                    cl.addLayout(h_r)
                    lbl_pd = QLabel("Pendiente de evaluación en este periodo")
                    lbl_pd.setStyleSheet(f"color: {c['amber_fg']}; font-size: 11px; font-weight: 600;")
                    cl.addWidget(lbl_pd)
                    _add_criterios_preview(cl, pd)
                self._detail_root_lay.addLayout(cl)
        else:
            pid = int(active_pd["puesto_id"])
            self._detail_root_lay.addWidget(_make_hline(c, det_parent))
            if active_pd.get("estado") != "EVALUADO":
                bl = QVBoxLayout()
                bl.setContentsMargins(0, 2, 0, 2)
                bl.setSpacing(8)
                t1 = QLabel(f"'{active_pd.get('puesto_nombre')}' pendiente en este periodo")
                t1.setStyleSheet(f"color: {c['tp']}; font-size: 13px; font-weight: 700;")
                bl.addWidget(t1)
                _add_criterios_preview(bl, active_pd)
                btn_row = QHBoxLayout()
                btn_row.setSpacing(8)
                if can_met:
                    btn_mg = QPushButton("⚙ Gestionar Métricas")
                    btn_mg.setFixedHeight(30)
                    btn_mg.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_mg.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._abrir_gestionar_metricas(x_eid, x_pid))
                    btn_row.addWidget(btn_mg)
                if can_eval:
                    btn_go = QPushButton("Evaluar este puesto")
                    btn_go.setProperty("pesa_skip_qss_adapt", True)
                    btn_go.setFixedHeight(30)
                    btn_go.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_go.setStyleSheet(
                        f"QPushButton {{ background: {c['dark_btn']}; color: {c['dark_btn_fg']};"
                        f" border: none; border-radius: 7px; padding: 0 14px; font-size: 11.5px; font-weight: 700; }}"
                        f"QPushButton:hover {{ background: {c['dark_btn_hover']}; }}"
                    )
                    btn_go.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._ir_a_evaluar(x_eid, x_pid))
                    btn_row.addWidget(btn_go)
                btn_row.addStretch()
                bl.addLayout(btn_row)
                self._detail_root_lay.addLayout(bl)
            else:
                for rm in active_pd.get("ramas_desglose") or []:
                    rm_l = QHBoxLayout()
                    rm_l.setContentsMargins(0, 3, 0, 3)
                    lbl_rn = QLabel(f"{rm.get('nombre')} ({int(rm.get('evaluados') or 0)}/{int(rm.get('total_criterios') or 0)})")
                    lbl_rn.setStyleSheet(f"color: {c['tp']}; font-size: 12px; font-weight: 700;")
                    lbl_rv = QLabel(f"Prom. {float(rm.get('promedio') or 0):.2f} · NR {float(rm.get('nr_promedio') or 4):.2f} · {float(rm.get('porcentaje') or 0):.1f}%")
                    lbl_rv.setStyleSheet(f"color: {c['ts']}; font-size: 11.5px; font-weight: 600;")
                    rm_l.addWidget(lbl_rn, 1)
                    rm_l.addWidget(lbl_rv)
                    self._detail_root_lay.addLayout(rm_l)

                det_c = list(active_pd.get("detalles_criterios") or [])
                if det_c:
                    tbl_d = QTableWidget(len(det_c), 4)
                    tbl_d.setHorizontalHeaderLabels(["CRITERIO", "CALIF.", "NR", "BRECHA"])
                    tbl_d.verticalHeader().setVisible(False)
                    tbl_d.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
                    tbl_d.setShowGrid(False)
                    tbl_d.setMinimumHeight(min(300, 32 + len(det_c) * 30))
                    hh_d = tbl_d.horizontalHeader()
                    hh_d.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
                    hh_d.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
                    hh_d.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
                    hh_d.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
                    tbl_d.setColumnWidth(1, 60)
                    tbl_d.setColumnWidth(2, 52)
                    tbl_d.setColumnWidth(3, 72)
                    for i_d, d in enumerate(det_c):
                        tbl_d.setRowHeight(i_d, 28)
                        val = d.get("valor_numerico")
                        nr = float(d.get("nivel_requerido_snap") or 4.0)
                        it_nom = QTableWidgetItem(str(d.get("criterio_nombre") or ""))
                        ev_txt = str(d.get("evidencia_texto") or d.get("comentario") or "").strip()
                        if ev_txt:
                            it_nom.setToolTip(f"Evidencia: {ev_txt}")
                        tbl_d.setItem(i_d, 0, it_nom)
                        v_real = d.get("valor_real")
                        v_meta = d.get("valor_meta")
                        if v_real is not None and v_meta is not None:
                            tbl_d.setItem(i_d, 1, QTableWidgetItem(f"{float(v_real):g}/{float(v_meta):g}"))
                        else:
                            tbl_d.setItem(i_d, 1, QTableWidgetItem("N/A" if val is None else f"{float(val):g}"))
                        tbl_d.setItem(i_d, 2, QTableWidgetItem(f"{nr:g}"))
                        if val is None:
                            gap_txt = "—"
                        elif float(val) < nr:
                            gap_txt = f"{float(val) - nr:+.1f}"
                        else:
                            gap_txt = "OK"
                        it_g = QTableWidgetItem(gap_txt)
                        if val is not None and float(val) < nr:
                            it_g.setForeground(QColor(c["red"]))
                        elif val is not None:
                            it_g.setForeground(QColor(c["green"]))
                        tbl_d.setItem(i_d, 3, it_g)
                    self._detail_root_lay.addWidget(tbl_d)

                ed_row = QHBoxLayout()
                ed_row.addStretch()
                if can_met:
                    btn_mg2 = QPushButton("⚙ Métricas / + Medidor")
                    btn_mg2.setFixedHeight(30)
                    btn_mg2.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_mg2.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._abrir_gestionar_metricas(x_eid, x_pid))
                    ed_row.addWidget(btn_mg2)
                if can_eval:
                    btn_ed = QPushButton("Editar Evaluación")
                    btn_ed.setFixedHeight(30)
                    btn_ed.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_ed.clicked.connect(lambda _=False, x_eid=eid, x_pid=pid: self._ir_a_evaluar(x_eid, x_pid))
                    ed_row.addWidget(btn_ed)
                self._detail_root_lay.addLayout(ed_row)

        self._detail_root_lay.addStretch()
        self._reset_detail_scroll_top()
        QTimer.singleShot(0, self._reset_detail_scroll_top)

    # ── Flujo Pestaña 2: Evaluar Personal Multi-Puesto / Multi-Rama ──────────

    def _ir_a_evaluar(self, personal_id: Optional[int] = None, puesto_id: Optional[int] = None) -> None:
        self._pending_select_puesto_id = puesto_id
        if personal_id is not None:
            idx = self._cmb_e_colab.findData(int(personal_id))
            if idx >= 0:
                self._cmb_e_colab.setCurrentIndex(idx)
        self._tabs.setCurrentIndex(1)
        if personal_id is None:
            self._cargar_estado_colab_async()

    def _on_eval_colab_changed(self) -> None:
        self._editing_eval_id = None
        self._eval_puesto_id = None
        self._eval_active_rama_id = None
        self._eval_active_criterio_id = None
        self._eval_evidence_expanded.clear()
        self._cargar_estado_colab_async()

    def _on_eval_periodo_changed(self) -> None:
        txt = self._cmb_e_periodo.currentText().strip()
        if len(txt) == 7 and txt[4] == "-":
            self._cargar_estado_colab_async()

    def _ir_a_tablero_colaborador(self, personal_id: int) -> None:
        self._tabs.setCurrentIndex(0)
        for r_i in range(self._tbl_ranking.rowCount()):
            it0 = self._tbl_ranking.item(r_i, 0)
            row_d = it0.data(Qt.ItemDataRole.UserRole) if it0 else None
            if isinstance(row_d, dict) and int(row_d.get("personal_id") or -1) == int(personal_id):
                self._tbl_ranking.selectRow(r_i)
                self._selected_ranking_row = row_d
                self._selected_detail_puesto_id = None
                self._render_detail_panel()
                return

    def _on_delegaciones_actualizadas(self) -> None:
        self._swr.invalidate(drop_data=True)
        self.recargar_todo()
        if self._is_admin_user():
            self._cargar_delegaciones_async()

    def _on_eval_gestionar_metricas(self) -> None:
        eid = self._cmb_e_colab.currentData()
        pid = self._eval_puesto_id
        if eid is not None and pid is not None:
            self._abrir_gestionar_metricas(int(eid), int(pid))

    def _on_eval_agregar_medidor_numerico(self) -> None:
        eid = self._cmb_e_colab.currentData()
        pid = self._eval_puesto_id
        if eid is None or pid is None:
            return
        if not self._can_edit_metricas_for(int(eid)):
            QMessageBox.warning(self, "Permiso requerido", "No tienes permiso para agregar medidores a este colaborador.")
            return
        puestos_est = list((self._estado_colab or {}).get("puestos") or [])
        p_st = next((p for p in puestos_est if int(p["puesto_id"]) == int(pid)), None) or {}
        ramas = [r for r in (p_st.get("ramas") or []) if r.get("activo", True)]
        if not ramas:
            p_obj = self._puestos_by_id.get(int(pid)) or {}
            ramas = [r for r in (p_obj.get("ramas") or []) if r.get("activo", True)]
        if not ramas:
            QMessageBox.information(self, "Sin ramas", "Este puesto aún no tiene ramas configuradas.")
            return
        emp = next((p for p in self._personal if int(p["id"]) == int(eid)), None) or {}
        colab_nom = str(emp.get("nombre_completo") or self._cmb_e_colab.currentText() or "Colaborador")
        puesto_nom = str(p_st.get("nombre") or (self._puestos_by_id.get(int(pid)) or {}).get("nombre") or "Puesto")
        dlg = MedidorFormDialog(
            colaborador_nombre=colab_nom,
            puesto_nombre=puesto_nom,
            ramas=ramas,
            is_admin=self._is_admin_user(),
            criterio=None,
            preset_tipo="NUMERICO_META",
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            payload = dlg.resultado_payload
            self._run_bg("admin_save", lambda: self._repo.crear_metrica(int(eid), int(pid), payload))

    def _on_eval_ver_folios_erp(self) -> None:
        eid = self._cmb_e_colab.currentData()
        if eid is None:
            return
        per = self._cmb_e_periodo.currentText().strip() or ahora_mexico_naive().strftime("%Y-%m")
        nom = self._cmb_e_colab.currentText().strip() or "Colaborador"
        can_j = self._can_eval_for(int(eid))
        if isinstance(self._eval_telemetria_data, dict) and int(self._eval_telemetria_data.get("personal_id") or -1) == int(eid) and str(self._eval_telemetria_data.get("periodo") or "") == per:
            self._launch_evidencia_dialog(int(eid), nom, per, self._eval_telemetria_data, can_justify=can_j)
        else:
            self._abrir_evidencia_erp(int(eid), nom, per, can_justify=can_j)

    def _abrir_evidencia_erp(self, personal_id: int, colab_nom: str, periodo: str, *, can_justify: bool = True) -> None:
        if not hasattr(self._repo, "obtener_telemetria"):
            return
        self._pending_evidencia_open = (int(personal_id), str(colab_nom), str(periodo), bool(can_justify))
        self._run_bg(
            "evidencia_dialog",
            lambda x_eid=int(personal_id), x_per=str(periodo): self._repo.obtener_telemetria(x_eid, periodo=x_per),
        )

    def _launch_evidencia_dialog(
        self,
        personal_id: int,
        colab_nom: str,
        periodo: str,
        data: Dict[str, Any],
        *,
        can_justify: bool = True,
    ) -> None:
        dlg = EvidenciaFoliosErpDialog(
            repo=self._repo,
            personal_id=int(personal_id),
            colab_nombre=str(colab_nom),
            periodo=str(periodo),
            data=data,
            can_justify=bool(can_justify),
            parent=self,
        )
        dlg.exec()
        if dlg.hubo_cambios:
            self._detail_telemetria_cache.pop((int(personal_id), str(periodo)), None)
            self._swr.invalidate(drop_data=True)
            self._cargar_eval_telemetria_async()
            self._cargar_tablero_async()

    def _update_erp_card_visibility(self) -> None:
        if not hasattr(self, "_eval_erp_card") or self._eval_erp_card is None:
            return
        tel = self._eval_telemetria_data
        inds = list(tel.get("indicadores") or []) if isinstance(tel, dict) else []
        if not inds:
            self._eval_erp_card.setVisible(False)
            return
        active = self._eval_active_rama_id
        first_rid = self._eval_rubro_order[0] if self._eval_rubro_order else None
        show_here = (active is None) or (active == -1) or (first_rid is not None and int(active) == int(first_rid))
        self._eval_erp_card.setVisible(bool(show_here))

    def _refresh_eval_telemetria_box(self) -> None:
        if not hasattr(self, "_eval_erp_bars_lay"):
            return
        _clear_layout(self._eval_erp_bars_lay)
        c = _theme_colors()
        tel = self._eval_telemetria_data
        if not isinstance(tel, dict):
            self._lbl_eval_erp_badge.setText("Sincronizando ERP...")
            self._lbl_eval_erp_badge.setStyleSheet(
                f"background: {c['muted']}; color: {c['ts']}; border: none;"
                " border-radius: 6px; padding: 2px 8px; font-size: 10.5px; font-weight: 600;"
            )
            self._eval_erp_card.setVisible(False)
            return

        inds = list(tel.get("indicadores") or [])
        sc = tel.get("score_erp")
        sin_m = bool(tel.get("sin_muestra"))
        if not inds:
            self._lbl_eval_erp_badge.setText("Sin telemetría ERP")
            self._lbl_eval_erp_badge.setStyleSheet(
                f"background: {c['muted']}; color: {c['ts']}; border: none;"
                " border-radius: 6px; padding: 2px 8px; font-size: 10.5px; font-weight: 600;"
            )
            self._eval_erp_card.setVisible(False)
            return

        if sin_m or sc is None:
            self._lbl_eval_erp_badge.setText("Sin muestra ERP")
            self._lbl_eval_erp_badge.setStyleSheet(
                f"background: {c['muted']}; color: {c['ts']}; border: none;"
                " border-radius: 6px; padding: 2px 8px; font-size: 10.5px; font-weight: 700;"
            )
        else:
            sc_f = float(sc)
            b_bg = c["green_bg"] if sc_f >= 95.0 else (c["amber_bg"] if sc_f >= 75.0 else c["red_bg"])
            b_fg = c["green_fg"] if sc_f >= 95.0 else (c["amber_fg"] if sc_f >= 75.0 else c["red_fg"])
            self._lbl_eval_erp_badge.setText(f"Score ERP: {sc_f:.1f}%")
            self._lbl_eval_erp_badge.setStyleSheet(
                f"background: {b_bg}; color: {b_fg}; border: none;"
                " border-radius: 6px; padding: 2px 8px; font-size: 10.5px; font-weight: 700;"
            )

        for ind in inds[:6]:
            num = int(ind.get("numerador") or 0)
            den = int(ind.get("denominador") or 0)
            exc_c = int(ind.get("excepciones_count") or 0)
            det_t = f"{num}/{den} folios cumplidos" + (f" · {exc_c} justif." if exc_c > 0 else "")
            if ind.get("formula_texto"):
                det_t += f" · {ind['formula_texto']}"
            bb = KpiBulletBarWidget(self._eval_erp_card)
            bb.set_compact(bool(getattr(self, "_is_compact", False)))
            bb.set_indicator(
                str(ind.get("nombre") or ind.get("clave") or "ERP"),
                float(ind["porcentaje"]) if ind.get("porcentaje") is not None else None,
                meta_pct=float(ind.get("meta") or 95.0),
                detalle_texto=det_t,
                sin_muestra=bool(ind.get("sin_muestra")),
                badge_fuente="AUTO",
            )
            self._eval_erp_bars_lay.addWidget(bb)
        self._update_erp_card_visibility()

    def _abrir_gestionar_metricas(self, personal_id: int, puesto_id: Optional[int] = None) -> None:
        if not self._can_edit_metricas_for(personal_id):
            QMessageBox.warning(self, "Permiso requerido", "No tienes permiso para editar métricas de este colaborador.")
            return
        emp = next((p for p in self._personal if int(p["id"]) == int(personal_id)), None) or {}
        colab_nom = str(emp.get("nombre_completo") or "Colaborador")
        pid = puesto_id
        if pid is None:
            asigs = list(emp.get("puestos_asignados") or [])
            if asigs:
                pid = int(asigs[0]["puesto_id"])
        if pid is None:
            QMessageBox.information(self, "Sin puesto asignado", "Primero define al menos un puesto para este colaborador.")
            return
        p_obj = self._puestos_by_id.get(int(pid)) or {}
        puesto_nom = str(p_obj.get("nombre") or "Puesto")

        dlg = GestionarMetricasDialog(
            self._repo,
            int(personal_id),
            colab_nom,
            int(pid),
            puesto_nom,
            is_admin=self._is_admin_user(),
            parent=self,
        )
        dlg.exec()
        if dlg.hubo_cambios:
            self._swr.invalidate(drop_data=True)
            self._run_bg("matriz", self._repo.obtener_matriz)
            if self._tabs.currentIndex() == 1:
                self._cargar_estado_colab_async()

    def _apply_delegaciones_data(self, data: Dict[str, Any]) -> None:
        self._delegaciones_data = dict(data or {})
        self._delegaciones_by_uid = {}
        evaluadores = list(data.get("evaluadores") or [])
        for ev in evaluadores:
            uid = int(ev["usuario_id"])
            m: Dict[int, Dict[str, bool]] = {}
            for d in (ev.get("delegaciones") or []):
                m[int(d["evaluado_personal_id"])] = {
                    "puede_evaluar": bool(d.get("puede_evaluar", True)),
                    "puede_asignar_perfiles": bool(d.get("puede_asignar_perfiles", True)),
                    "puede_editar_metricas": bool(d.get("puede_editar_metricas", True)),
                }
            self._delegaciones_by_uid[uid] = m

        sin_cta = list(data.get("colaboradores_sin_usuario") or [])
        if hasattr(self, "_lbl_del_sin_cuenta"):
            if sin_cta:
                noms = ", ".join(str(x.get("nombre_completo") or "") for x in sin_cta[:6])
                extra = f" (+{len(sin_cta) - 6} más)" if len(sin_cta) > 6 else ""
                self._lbl_del_sin_cuenta.setText(
                    f"⚠ Colaboradores sin cuenta de usuario PESA vinculada (no pueden recibir sesión hasta vincularlos en Personal): {noms}{extra}"
                )
                self._lbl_del_sin_cuenta.setVisible(True)
            else:
                self._lbl_del_sin_cuenta.setVisible(False)

        if not hasattr(self, "_tbl_adm_evaluadores"):
            return
        self._tbl_adm_evaluadores.setUpdatesEnabled(False)
        try:
            self._tbl_adm_evaluadores.setRowCount(len(evaluadores))
            for r_i, ev in enumerate(evaluadores):
                self._tbl_adm_evaluadores.setRowHeight(r_i, 36)
                it_n = QTableWidgetItem(str(ev.get("nombre_completo") or ""))
                it_n.setData(Qt.ItemDataRole.UserRole, ev)
                self._tbl_adm_evaluadores.setItem(r_i, 0, it_n)
                self._tbl_adm_evaluadores.setItem(r_i, 1, QTableWidgetItem(str(ev.get("usuario") or "")))
                rol_t = str(ev.get("rol") or "") + (" ★" if ev.get("es_admin") else "")
                self._tbl_adm_evaluadores.setItem(r_i, 2, QTableWidgetItem(rol_t))
                it_cnt = QTableWidgetItem("Total" if ev.get("es_admin") else str(int(ev.get("total_delegados") or 0)))
                it_cnt.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._tbl_adm_evaluadores.setItem(r_i, 3, it_cnt)
        finally:
            self._tbl_adm_evaluadores.setUpdatesEnabled(True)

        if evaluadores:
            target = 0
            if self._selected_eval_uid is not None:
                for i, ev in enumerate(evaluadores):
                    if int(ev["usuario_id"]) == int(self._selected_eval_uid):
                        target = i
                        break
            self._tbl_adm_evaluadores.selectRow(target)
            self._selected_eval_uid = int(evaluadores[target]["usuario_id"])
            self._render_delegaciones_permisos_tabla()
        else:
            self._selected_eval_uid = None
            self._render_delegaciones_permisos_tabla()

    def _on_deleg_evaluador_selected(self) -> None:
        sel = self._tbl_adm_evaluadores.selectedItems()
        if not sel:
            return
        it0 = self._tbl_adm_evaluadores.item(sel[0].row(), 0)
        ev = it0.data(Qt.ItemDataRole.UserRole) if it0 else None
        if isinstance(ev, dict) and ev.get("usuario_id") is not None:
            self._selected_eval_uid = int(ev["usuario_id"])
            self._render_delegaciones_permisos_tabla()

    def _render_delegaciones_permisos_tabla(self) -> None:
        if not hasattr(self, "_tbl_adm_delegados"):
            return
        self._del_checkboxes = {}
        uid = self._selected_eval_uid
        ev_meta = next((e for e in (self._delegaciones_data.get("evaluadores") or []) if int(e["usuario_id"]) == int(uid or -1)), None)
        if not ev_meta:
            self._lbl_del_evaluador.setText("2. Selecciona una cuenta evaluadora a la izquierda.")
            self._tbl_adm_delegados.setRowCount(0)
            return

        if ev_meta.get("es_admin"):
            self._lbl_del_evaluador.setText(
                f"2. {ev_meta.get('nombre_completo')} — Administrador (acceso total automático; delegación opcional)"
            )
        else:
            self._lbl_del_evaluador.setText(
                f"2. Colaboradores que puede evaluar {ev_meta.get('nombre_completo')} ({ev_meta.get('rol', '')}):"
            )

        q = normalizar_nombre_clave(self._inp_del_buscar.text().strip())
        colabs = [
            p for p in (self._delegaciones_data.get("colaboradores") or self._personal)
            if p.get("activo", True) and (not q or q in normalizar_nombre_clave(p.get("nombre_completo") or ""))
        ]
        perm_map = self._delegaciones_by_uid.get(int(uid), {})

        def _mk_chk(val: bool) -> tuple[QWidget, QCheckBox]:
            w = QWidget()
            w.setStyleSheet("background: transparent;")
            l = QHBoxLayout(w)
            l.setContentsMargins(0, 0, 0, 0)
            l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(bool(val))
            l.addWidget(cb)
            return w, cb

        self._tbl_adm_delegados.setUpdatesEnabled(False)
        try:
            self._tbl_adm_delegados.setRowCount(len(colabs))
            for r_i, p in enumerate(colabs):
                eid = int(p["id"])
                self._tbl_adm_delegados.setRowHeight(r_i, 36)
                puestos_n = ", ".join(str(a.get("puesto_nombre") or "") for a in (p.get("puestos_asignados") or [])) or str(p.get("puesto") or "")
                txt = f"{p.get('nombre_completo', '')}" + (f"  ({puestos_n})" if puestos_n else "")
                it_c = QTableWidgetItem(txt)
                it_c.setData(Qt.ItemDataRole.UserRole, eid)
                self._tbl_adm_delegados.setItem(r_i, 0, it_c)

                cur = perm_map.get(eid) or {}
                w1, c1 = _mk_chk(bool(cur.get("puede_evaluar", False)))
                w2, c2 = _mk_chk(bool(cur.get("puede_asignar_perfiles", False)))
                w3, c3 = _mk_chk(bool(cur.get("puede_editar_metricas", False)))
                self._tbl_adm_delegados.setCellWidget(r_i, 1, w1)
                self._tbl_adm_delegados.setCellWidget(r_i, 2, w2)
                self._tbl_adm_delegados.setCellWidget(r_i, 3, w3)
                self._del_checkboxes[eid] = (c1, c2, c3)
        finally:
            self._tbl_adm_delegados.setUpdatesEnabled(True)

    def _toggle_todos_delegados(self, checked: bool) -> None:
        for c1, c2, c3 in self._del_checkboxes.values():
            c1.setChecked(bool(checked))
            c2.setChecked(bool(checked))
            c3.setChecked(bool(checked))

    def _on_guardar_delegaciones_evaluador(self) -> None:
        if self._selected_eval_uid is None:
            return
        uid = int(self._selected_eval_uid)
        perm_map = dict(self._delegaciones_by_uid.get(uid, {}))
        for eid, (c1, c2, c3) in self._del_checkboxes.items():
            if c1.isChecked() or c2.isChecked() or c3.isChecked():
                perm_map[eid] = {
                    "puede_evaluar": bool(c1.isChecked()),
                    "puede_asignar_perfiles": bool(c2.isChecked()),
                    "puede_editar_metricas": bool(c3.isChecked()),
                }
            else:
                perm_map.pop(eid, None)

        items = [
            {
                "evaluado_personal_id": int(eid),
                "puede_evaluar": bool(pm["puede_evaluar"]),
                "puede_asignar_perfiles": bool(pm["puede_asignar_perfiles"]),
                "puede_editar_metricas": bool(pm["puede_editar_metricas"]),
            }
            for eid, pm in sorted(perm_map.items())
        ]
        self._delegaciones_by_uid[uid] = perm_map
        self._run_bg("save_delegaciones", lambda: self._repo.guardar_delegaciones(uid, {"items": items}))

    def _on_definir_puestos_colaborador(self, emp_override: Optional[Dict[str, Any]] = None) -> None:
        emp = dict(emp_override) if emp_override else None
        if emp is None:
            eid_c = self._cmb_e_colab.currentData()
            if eid_c is None:
                return
            emp = next((p for p in self._personal if int(p["id"]) == int(eid_c)), None)
            if emp is None and isinstance(self._estado_colab, dict):
                pers = dict(self._estado_colab.get("personal") or {})
                pers["puestos_asignados"] = [
                    {
                        "puesto_id": p["puesto_id"],
                        "puesto_nombre": p["nombre"],
                        "es_principal": p.get("es_principal", False),
                        "peso_en_perfil": p.get("peso_en_perfil", 0.0),
                    }
                    for p in (self._estado_colab.get("puestos") or [])
                ]
                emp = pers
        eid_eff = int(emp["id"]) if (emp and emp.get("id") is not None) else None
        if eid_eff is None or not self._can_edit_perfiles_for(eid_eff):
            return
        if not emp or emp.get("id") is None:
            return

        dlg = AsignarPuestosRamasDialog(
            colaborador=emp,
            puestos=self._puestos,
            submit_label="Guardar Puestos y Continuar a Evaluar",
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            pl = dlg.resultado_payload
            pid_colab = int(emp["id"])
            per = self._cmb_e_periodo.currentText().strip() or ahora_mexico_naive().strftime("%Y-%m")
            if self._cmb_e_colab.currentData() != pid_colab:
                idx = self._cmb_e_colab.findData(pid_colab)
                if idx >= 0:
                    self._cmb_e_colab.setCurrentIndex(idx)
            self._run_bg("save_puestos", lambda: self._repo.actualizar_puestos_personal(pid_colab, pl, periodo=per))

    def _apply_estado_colaborador(self, data: Dict[str, Any]) -> None:
        self._estado_colab = data
        puestos_est = list(data.get("puestos") or [])

        # Si se pidió avanzar al siguiente puesto pendiente tras guardar
        if self._eval_advance_next_pending:
            self._eval_advance_next_pending = False
            next_p = next((p for p in puestos_est if p.get("estado") != "EVALUADO"), None)
            if next_p:
                self._eval_puesto_id = int(next_p["puesto_id"])
                self._eval_active_rama_id = None

        if self._pending_select_puesto_id is not None:
            if any(int(p["puesto_id"]) == int(self._pending_select_puesto_id) for p in puestos_est):
                self._eval_puesto_id = int(self._pending_select_puesto_id)
                self._eval_active_rama_id = None
            self._pending_select_puesto_id = None

        if self._eval_puesto_id is None or not any(int(p["puesto_id"]) == int(self._eval_puesto_id) for p in puestos_est):
            pend = next((p for p in puestos_est if p.get("estado") != "EVALUADO"), None)
            chosen = pend or (puestos_est[0] if puestos_est else None)
            self._eval_puesto_id = int(chosen["puesto_id"]) if chosen else None
            self._eval_active_rama_id = None

        self._render_eval_puesto_pills()
        self._render_eval_ramas_form()

    def _render_eval_puesto_pills(self) -> None:
        _clear_layout(self._eval_pills_lay)
        c = _theme_colors()
        est = self._estado_colab or {}
        pers = dict(est.get("personal") or {})
        colab_nom = str(pers.get("nombre_completo") or self._cmb_e_colab.currentText() or "Colaborador").strip()
        confirmado = bool(est.get("puestos_confirmados_admin", pers.get("puestos_confirmados_admin", False)))
        eid_p = int(pers["id"]) if pers.get("id") is not None else self._cmb_e_colab.currentData()
        can_perf = self._can_edit_perfiles_for(eid_p)
        can_met = self._can_edit_metricas_for(eid_p)
        puestos_est = list(est.get("puestos") or [])

        self._btn_definir_puestos.setVisible(can_perf)
        self._btn_eval_metricas.setVisible(can_met and self._eval_puesto_id is not None)
        if hasattr(self, "_btn_add_medidor_num"):
            self._btn_add_medidor_num.setVisible(can_met and self._eval_puesto_id is not None)
        if hasattr(self, "_btn_eval_ver_folios"):
            self._btn_eval_ver_folios.setVisible(hasattr(self._repo, "obtener_telemetria"))
        self._btn_warn_definir.setVisible(can_perf)
        self._btn_empty_definir.setVisible(can_perf)
        self._refresh_eval_telemetria_box()

        if not puestos_est:
            self._eval_pills_host.setVisible(False)
            self._paso1_warn_banner.setVisible(False)
            self._eval_split.setVisible(False)
            self._eval_empty_card.setVisible(True)
            self._lbl_paso1_badge.setText("Sin puesto")
            self._lbl_paso1_badge.setStyleSheet(
                f"background: {c['muted']}; color: {c['ts']}; border: none;"
                " border-radius: 6px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )
            self._lbl_empty_title.setText(f"Aún no has definido qué puestos tiene {colab_nom}")
            if not can_perf:
                self._lbl_empty_sub.setText(
                    "Solicita a un Administrador definir los puestos y ramas de este colaborador para poder evaluarlo."
                )
            else:
                self._lbl_empty_sub.setText(
                    "En Paso 1 define qué puestos y ramas cubre esta persona (pueden ser 1, 2, 3 o más puestos distintos). "
                    "Después podrás evaluar cada puesto por separado en sus 3 rubros."
                )
            return

        self._eval_empty_card.setVisible(False)
        self._eval_split.setVisible(True)

        # Con 1 solo puesto ya confirmado: pill inline limpia en barra superior y OCULTAR fila extra
        single_confirmed = (len(puestos_est) == 1 and confirmado)
        if single_confirmed:
            p0 = puestos_est[0]
            ev0_ok = p0.get("estado") == "EVALUADO"
            ev0_obj = p0.get("evaluacion") or {}
            p0_nom = str(p0.get("nombre") or "Puesto")
            if ev0_ok:
                pct0 = float(ev0_obj.get("porcentaje_cumplimiento") or 0.0)
                self._lbl_paso1_badge.setText(f"● {p0_nom} · {pct0:.0f}%")
                b_bg, b_fg = c["green_bg"], c["green_fg"]
            else:
                self._lbl_paso1_badge.setText(f"● {p0_nom} · Pendiente")
                b_bg, b_fg = c["muted"], c["tp"]
            self._lbl_paso1_badge.setStyleSheet(
                f"background: {b_bg}; color: {b_fg}; border: 1px solid {c['border']};"
                " border-radius: 6px; padding: 2px 10px; font-size: 11px; font-weight: 700;"
            )
        elif confirmado:
            ev_done = sum(1 for p in puestos_est if p.get("estado") == "EVALUADO")
            self._lbl_paso1_badge.setText(f"✓ {ev_done}/{len(puestos_est)} puestos evaluados")
            self._lbl_paso1_badge.setStyleSheet(
                f"background: {c['green_bg']}; color: {c['green_fg']}; border: none;"
                " border-radius: 6px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self._lbl_paso1_badge.setText("Puestos sugeridos")
            self._lbl_paso1_badge.setStyleSheet(
                f"background: {c['amber_bg']}; color: {c['amber_fg']}; border: none;"
                " border-radius: 6px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )

        self._paso1_warn_banner.setVisible((not confirmado) and can_perf)
        show_multi_strip = (len(puestos_est) >= 2) or (not confirmado)
        self._eval_pills_host.setVisible(show_multi_strip)
        if not show_multi_strip:
            return

        self._lbl_paso1_title.setText(f"Puestos asignados a {colab_nom} (clic para cambiar):")
        for p_st in puestos_est:
            pid = int(p_st["puesto_id"])
            is_act = (self._eval_puesto_id == pid)
            ev_ok = p_st.get("estado") == "EVALUADO"
            ev_obj = p_st.get("evaluacion") or {}
            st_txt = f"{float(ev_obj.get('porcentaje_cumplimiento') or 0):.0f}%" if ev_ok else "Pendiente"
            card = _PuestoCardButton(
                pid,
                str(p_st.get("nombre") or ""),
                str(p_st.get("area") or "General"),
                st_txt,
                active=is_act,
                evaluado=ev_ok,
                parent=self._eval_pills_host,
            )
            card.clicked.connect(self._select_eval_puesto)
            self._eval_pills_lay.addWidget(card)
        self._eval_pills_lay.addStretch()

    def _select_eval_puesto(self, puesto_id: int) -> None:
        self._eval_puesto_id = int(puesto_id)
        self._eval_active_rama_id = None
        self._eval_active_criterio_id = None
        self._eval_evidence_expanded.clear()
        self._pending_load_details = None
        self._render_eval_puesto_pills()
        self._render_eval_ramas_form()
        self._cargar_eval_telemetria_async()

    def _toggle_criterio_evidencia(self, criterio_id: int) -> None:
        cid = int(criterio_id)
        if cid in self._eval_evidence_expanded:
            self._eval_evidence_expanded.discard(cid)
        else:
            self._eval_evidence_expanded.add(cid)
        self._refresh_evidencia_req_style(cid)
        info = self._eval_criterio_inputs.get(cid) or {}
        if cid in self._eval_evidence_expanded and info.get("evidencia_inp") is not None:
            info["evidencia_inp"].setFocus()

    def _render_eval_ramas_form(self) -> None:
        _clear_layout(self._eval_ramas_lay)
        _clear_layout(self._eval_rubro_tabs_lay)
        self._eval_criterio_inputs = {}
        self._eval_rama_cards = {}
        self._eval_rubro_btns = {}
        self._eval_rubro_order = []
        self._eval_rama_summary_lbls = {}
        c = _theme_colors()

        puestos_est = list((self._estado_colab or {}).get("puestos") or [])
        p_st = next((p for p in puestos_est if int(p["puesto_id"]) == int(self._eval_puesto_id or -1)), None)
        if not p_st:
            self._editing_eval_id = None
            self._lbl_live_puesto.setText("Sin puesto seleccionado")
            self._recalcular_live_eval()
            return

        # Pre-cargar evaluación existente del periodo si la hay (o los detalles pendientes desde Historial)
        ev_existing = p_st.get("evaluacion")
        det_existing: Dict[int, Dict[str, Any]] = {}
        if self._pending_load_details is not None:
            det_existing = dict(self._pending_load_details)
            self._pending_load_details = None
        elif isinstance(ev_existing, dict) and ev_existing.get("id"):
            self._editing_eval_id = int(ev_existing["id"])
            if ev_existing.get("fecha"):
                qd = QDate.fromString(str(ev_existing["fecha"])[:10], "yyyy-MM-dd")
                if qd.isValid():
                    self._date_e.setDate(qd)
            self._inp_e_folio.setText(str(ev_existing.get("folio_referencia") or ""))
            if hasattr(self, "_inp_e_plan_accion"):
                self._inp_e_plan_accion.setText(str(ev_existing.get("plan_accion") or ""))
            self._inp_e_obs.setPlainText(str(ev_existing.get("observaciones") or ""))
            for d in ev_existing.get("detalles") or []:
                if d.get("criterio_id") is not None:
                    det_existing[int(d["criterio_id"])] = d
        else:
            self._editing_eval_id = None
            if hasattr(self, "_inp_e_plan_accion"):
                self._inp_e_plan_accion.clear()
            self._inp_e_obs.clear()

        self._lbl_live_puesto.setText(f"{p_st['nombre']} · {p_st.get('area', '')}")
        ramas = [r for r in (p_st.get("ramas") or []) if r.get("activo", True)]

        first_cid_global: Optional[int] = None
        for rm_idx, rm in enumerate(ramas, 1):
            rid = int(rm["id"])
            self._eval_rubro_order.append(rid)
            tipo = str(rm.get("tipo_captura") or "ESCALA_1_5").upper()
            crits = [cr for cr in (rm.get("criterios") or []) if cr.get("activo", True)]

            # Tab de subrayado para el rubro (1. Desempeño / KPIs, 2. Habilidades, 3. Conocimientos)
            short_nom = str(rm.get("nombre") or f"Rubro {rm_idx}").replace("(NR)", "").strip()
            b_tab = QPushButton(f"{rm_idx}. {short_nom} (0/{len(crits)})")
            b_tab.setProperty("pesa_skip_qss_adapt", True)
            b_tab.setProperty("rama_short_title", f"{rm_idx}. {short_nom}")
            b_tab.setFixedHeight(34)
            b_tab.setCursor(Qt.CursorShape.PointingHandCursor)
            b_tab.clicked.connect(lambda _=False, x_rid=rid: self._select_eval_rubro(x_rid))
            self._eval_rubro_btns[rid] = b_tab
            self._eval_rubro_tabs_lay.addWidget(b_tab)

            # Contenedor plano sin bordes dobles (las filas llevan divisor 1px inferior)
            card = QFrame()
            card.setProperty("pesa_skip_qss_adapt", True)
            card.setStyleSheet("QFrame { background: transparent; border: none; }")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 4)
            cl.setSpacing(0)

            hdr_w = QWidget()
            hdr_w.setStyleSheet("background: transparent;")
            hdr = QHBoxLayout(hdr_w)
            hdr.setContentsMargins(2, 4, 2, 8)
            lbl_r = QLabel(f"{rm_idx}. {str(rm.get('nombre') or 'Rubro').upper()}")
            lbl_r.setStyleSheet(f"color: {c['ts']}; font-size: 11px; font-weight: 700; letter-spacing: 0.5px;")
            lbl_avg = QLabel("Promedio: —")
            lbl_avg.setStyleSheet(f"color: {c['ts']}; font-size: 11px; font-weight: 700;")
            hdr.addWidget(lbl_r, 1)
            hdr.addWidget(lbl_avg)
            cl.addWidget(hdr_w)
            cl.addWidget(_make_hline(c, card))
            self._eval_rama_summary_lbls[rid] = lbl_avg

            for cr in crits:
                cid = int(cr["id"])
                if first_cid_global is None:
                    first_cid_global = cid
                nr = float(cr.get("nivel_requerido") if cr.get("nivel_requerido") is not None else 4.0)
                rub = _parse_rubrica(cr)
                pre = det_existing.get(cid)
                pre_val = pre.get("valor_numerico") if pre else None
                pre_ev_txt = str((pre or {}).get("evidencia_texto") or (pre or {}).get("comentario") or "").strip()
                tipo_med = str(cr.get("tipo_medicion") or ("AUTO_ERP" if cr.get("clave_telemetria") else "COMPETENCIA_NR")).strip().upper()
                req_ev = bool(cr.get("requiere_evidencia", True))

                row_w = _CriterioRowFrame(cid)
                row_w.setProperty("pesa_skip_qss_adapt", True)
                row_w.setMinimumHeight(54)
                row_w.setStyleSheet(
                    f"QFrame {{ background: transparent; border: none; border-bottom: 1px solid {c['divider']}; border-radius: 0px; }}"
                )
                row_w.focused.connect(self._on_criterio_focused)

                main_rl = QHBoxLayout(row_w)
                main_rl.setContentsMargins(4, 10, 4, 10)
                main_rl.setSpacing(14)

                # Columna izquierda (nombre + descripción en vivo + evidencia progresiva oculta por default)
                info_l = QVBoxLayout()
                info_l.setContentsMargins(0, 0, 0, 0)
                info_l.setSpacing(3)
                lbl_cn = QLabel(str(cr.get("nombre") or ""))
                lbl_cn.setWordWrap(True)
                lbl_cn.setStyleSheet(f"color: {c['tp']}; font-size: 13px; font-weight: 600; border: none;")
                info_l.addWidget(lbl_cn)

                lbl_rub_live = QLabel("")
                lbl_rub_live.setWordWrap(True)
                lbl_rub_live.setStyleSheet(f"color: {c['ts']}; font-size: 11px; border: none;")
                info_l.addWidget(lbl_rub_live)

                ev_wrap: Optional[QWidget] = None
                ev_inp: Optional[QLineEdit] = None
                lbl_ev_req: Optional[QLabel] = None
                b_ev_tog: Optional[QPushButton] = None
                if tipo_med != "AUTO_ERP":
                    ev_wrap = QWidget()
                    ev_wrap.setStyleSheet("background: transparent; border: none;")
                    ev_row = QHBoxLayout(ev_wrap)
                    ev_row.setContentsMargins(0, 4, 0, 0)
                    ev_row.setSpacing(6)
                    ev_inp = QLineEdit(pre_ev_txt)
                    ev_inp.setProperty("pesa_skip_qss_adapt", True)
                    ev_inp.setFixedHeight(28)
                    ev_inp.setPlaceholderText(
                        "Evidencia concreta del periodo (obligatoria si < NR o = 5, mín. 8 car.)..."
                        if tipo_med == "COMPETENCIA_NR"
                        else "Fuente o respaldo del valor numérico (opcional)..."
                    )
                    ev_inp.textChanged.connect(lambda _t, x_cid=cid: self._on_evidencia_text_changed(x_cid))
                    ev_row.addWidget(ev_inp, 1)
                    lbl_ev_req = QLabel("")
                    lbl_ev_req.setVisible(False)
                    ev_row.addWidget(lbl_ev_req)
                    ev_wrap.setVisible(bool(pre_ev_txt) or (cid in self._eval_evidence_expanded))
                    info_l.addWidget(ev_wrap)

                main_rl.addLayout(info_l, 1)

                # Columna derecha: controles compactos alineados
                ctrl_lay = QHBoxLayout()
                ctrl_lay.setContentsMargins(0, 0, 0, 0)
                ctrl_lay.setSpacing(6)
                ctrl_lay.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                if tipo_med == "AUTO_ERP":
                    clv_tel = str(cr.get("clave_telemetria") or "").strip().upper()
                    lbl_auto = QLabel(f"AUTO ERP · {clv_tel or 'TELEMETRÍA'}")
                    lbl_auto.setProperty("pesa_skip_qss_adapt", True)
                    lbl_auto.setFixedHeight(28)
                    lbl_auto.setStyleSheet(
                        f"background: {c['cobalt_bg']}; color: {c['cobalt_fg']};"
                        " border: none; border-radius: 6px; padding: 0 10px; font-size: 11px; font-weight: 700;"
                    )
                    ctrl_lay.addWidget(lbl_auto)
                    lbl_rub_live.setText("Calculado automáticamente desde registros ERP del periodo.")
                    self._eval_criterio_inputs[cid] = {
                        "tipo": "AUTO_ERP",
                        "tipo_med": "AUTO_ERP",
                        "rama_id": rid,
                        "nombre": str(cr.get("nombre") or ""),
                        "nr": nr,
                        "rub": rub,
                        "clave_telemetria": clv_tel,
                        "requiere_evidencia": False,
                        "fuente_datos": "AUTO_ERP",
                        "value": pre_val,
                        "lbl_rub": lbl_rub_live,
                    }
                elif tipo_med == "NUMERICO_META":
                    meta_num = float(cr.get("meta_numerica") if cr.get("meta_numerica") is not None else 95.0)
                    unidad_m = str(cr.get("unidad_medida") or "%").strip()
                    dir_m = str(cr.get("direccion_meta") or "MAYOR_MEJOR").strip().upper()
                    sym_d = "≤" if dir_m == "MENOR_MEJOR" else "≥"

                    lbl_meta_p = QLabel(f"Meta {sym_d} {meta_num:g} {unidad_m}".strip())
                    lbl_meta_p.setProperty("pesa_skip_qss_adapt", True)
                    lbl_meta_p.setFixedHeight(28)
                    lbl_meta_p.setStyleSheet(
                        f"background: {c['muted']}; color: {c['tp']}; border: none;"
                        " border-radius: 6px; padding: 0 8px; font-size: 11px; font-weight: 700;"
                    )
                    ctrl_lay.addWidget(lbl_meta_p)

                    sp_real = QDoubleSpinBox()
                    sp_real.setRange(-999999.0, 9999999.0)
                    sp_real.setDecimals(2)
                    sp_real.setFixedSize(92, 30)
                    has_pre_real = (pre is not None and pre.get("valor_real") is not None)
                    sp_real.setValue(float(pre["valor_real"]) if has_pre_real else 0.0)
                    ctrl_lay.addWidget(sp_real)

                    lbl_calc_n = QLabel("Sin capturar")
                    lbl_calc_n.setProperty("pesa_skip_qss_adapt", True)
                    lbl_calc_n.setFixedHeight(28)
                    lbl_calc_n.setMinimumWidth(84)
                    lbl_calc_n.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    ctrl_lay.addWidget(lbl_calc_n)

                    b_ev_tog = QPushButton("✎")
                    b_ev_tog.setProperty("pesa_skip_qss_adapt", True)
                    b_ev_tog.setFixedSize(28, 30)
                    b_ev_tog.setToolTip("Capturar respaldo o nota de evidencia")
                    b_ev_tog.setCursor(Qt.CursorShape.PointingHandCursor)
                    b_ev_tog.clicked.connect(lambda _=False, x_cid=cid: self._toggle_criterio_evidencia(x_cid))
                    ctrl_lay.addWidget(b_ev_tog)

                    self._eval_criterio_inputs[cid] = {
                        "tipo": "NUMERICO_META",
                        "tipo_med": "NUMERICO_META",
                        "rama_id": rid,
                        "nombre": str(cr.get("nombre") or ""),
                        "nr": nr,
                        "rub": rub,
                        "meta_numerica": meta_num,
                        "unidad_medida": unidad_m,
                        "direccion_meta": dir_m,
                        "requiere_evidencia": req_ev,
                        "fuente_datos": "CAPTURA_NUMERICA",
                        "spin_real": sp_real,
                        "lbl_calc_num": lbl_calc_n,
                        "ev_wrap": ev_wrap,
                        "evidencia_inp": ev_inp,
                        "lbl_ev_req": lbl_ev_req,
                        "btn_ev_toggle": b_ev_tog,
                        "captured": bool(has_pre_real),
                        "valor_real": float(pre["valor_real"]) if has_pre_real else None,
                        "value": float(pre_val) if (has_pre_real and pre_val is not None) else None,
                        "lbl_rub": lbl_rub_live,
                    }
                    sp_real.valueChanged.connect(lambda val, x_cid=cid: self._on_num_criterio_changed(x_cid, float(val)))
                    sp_real.editingFinished.connect(
                        lambda x_cid=cid, x_sp=sp_real: self._on_num_criterio_changed(x_cid, float(x_sp.value()))
                    )
                    self._refresh_num_criterio_badge(cid)
                    self._refresh_evidencia_req_style(cid)
                else:
                    lbl_nr = QLabel(f"NR {nr:g}")
                    lbl_nr.setProperty("pesa_skip_qss_adapt", True)
                    lbl_nr.setFixedSize(44, 28)
                    lbl_nr.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    lbl_nr.setStyleSheet(
                        f"background: {c['muted']}; color: {c['ts']}; border: none;"
                        " border-radius: 6px; padding: 0px; font-size: 10.5px; font-weight: 700;"
                    )
                    ctrl_lay.addWidget(lbl_nr)

                    if tipo == "PORCENTAJE_0_100":
                        pct_box = QHBoxLayout()
                        pct_box.setSpacing(4)
                        sp = QDoubleSpinBox()
                        sp.setRange(0.0, 100.0)
                        sp.setDecimals(1)
                        sp.setSuffix("%")
                        sp.setFixedWidth(82)
                        sp.setFixedHeight(30)
                        sp.setValue(float(pre_val) if pre_val is not None else 100.0)
                        for preset in (100, 95, 90, 80, 70):
                            bp = QPushButton(f"{preset}%")
                            bp.setProperty("pesa_skip_qss_adapt", True)
                            bp.setFixedSize(44, 30)
                            bp.setStyleSheet(
                                f"QPushButton {{ background: {c['surface']}; color: {c['tp']}; border: 1px solid {c['border']};"
                                " border-radius: 6px; padding: 0px; font-size: 11px; font-weight: 600; }"
                            )
                            bp.clicked.connect(lambda _=False, v=float(preset), s=sp, x_cid=cid: (s.setValue(v), self._on_criterio_focused(x_cid)))
                            pct_box.addWidget(bp)
                        pct_box.addWidget(sp)
                        ctrl_lay.addLayout(pct_box)

                        b_ev_tog = QPushButton("✎")
                        b_ev_tog.setProperty("pesa_skip_qss_adapt", True)
                        b_ev_tog.setFixedSize(28, 30)
                        b_ev_tog.setToolTip("Agregar o ver evidencia del criterio")
                        b_ev_tog.setCursor(Qt.CursorShape.PointingHandCursor)
                        b_ev_tog.clicked.connect(lambda _=False, x_cid=cid: self._toggle_criterio_evidencia(x_cid))
                        ctrl_lay.addWidget(b_ev_tog)

                        self._eval_criterio_inputs[cid] = {
                            "tipo": tipo,
                            "tipo_med": "COMPETENCIA_NR",
                            "rama_id": rid,
                            "nombre": str(cr.get("nombre") or ""),
                            "nr": nr,
                            "rub": rub,
                            "requiere_evidencia": req_ev,
                            "fuente_datos": "EVALUACION_NR",
                            "spin": sp,
                            "ev_wrap": ev_wrap,
                            "evidencia_inp": ev_inp,
                            "lbl_ev_req": lbl_ev_req,
                            "btn_ev_toggle": b_ev_tog,
                            "value": float(sp.value()),
                            "lbl_rub": lbl_rub_live,
                        }
                        sp.valueChanged.connect(lambda val, x_cid=cid: self._on_pct_criterio_changed(x_cid, float(val)))
                        self._refresh_evidencia_req_style(cid)
                    else:
                        # Control segmentado unido: 1 | 2 | 3 | 4 | 5 | N/A
                        seg_box = QFrame()
                        seg_box.setProperty("pesa_skip_qss_adapt", True)
                        seg_box.setFixedHeight(30)
                        seg_box.setStyleSheet(
                            f"QFrame {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 7px; }}"
                        )
                        seg_l = QHBoxLayout(seg_box)
                        seg_l.setContentsMargins(0, 0, 0, 0)
                        seg_l.setSpacing(0)

                        lvl_btns: Dict[Optional[int], QPushButton] = {}
                        init_val: Optional[int] = int(round(float(pre_val))) if pre_val is not None else None
                        for opt in (1, 2, 3, 4, 5, None):
                            b_txt = "N/A" if opt is None else str(opt)
                            b_lv = QPushButton(b_txt)
                            b_lv.setProperty("pesa_skip_qss_adapt", True)
                            b_lv.setFixedSize(48 if opt is None else 34, 28)
                            b_lv.setCursor(Qt.CursorShape.PointingHandCursor)
                            b_lv.clicked.connect(lambda _=False, x_cid=cid, x_val=opt: self._set_escala_criterio(x_cid, x_val))
                            lvl_btns[opt] = b_lv
                            seg_l.addWidget(b_lv)
                        ctrl_lay.addWidget(seg_box)

                        b_ev_tog = QPushButton("✎")
                        b_ev_tog.setProperty("pesa_skip_qss_adapt", True)
                        b_ev_tog.setFixedSize(28, 30)
                        b_ev_tog.setToolTip("Agregar o ver evidencia del criterio")
                        b_ev_tog.setCursor(Qt.CursorShape.PointingHandCursor)
                        b_ev_tog.clicked.connect(lambda _=False, x_cid=cid: self._toggle_criterio_evidencia(x_cid))
                        ctrl_lay.addWidget(b_ev_tog)

                        self._eval_criterio_inputs[cid] = {
                            "tipo": tipo,
                            "tipo_med": "COMPETENCIA_NR",
                            "rama_id": rid,
                            "nombre": str(cr.get("nombre") or ""),
                            "nr": nr,
                            "rub": rub,
                            "requiere_evidencia": req_ev,
                            "fuente_datos": "EVALUACION_NR",
                            "btns": lvl_btns,
                            "ev_wrap": ev_wrap,
                            "evidencia_inp": ev_inp,
                            "lbl_ev_req": lbl_ev_req,
                            "btn_ev_toggle": b_ev_tog,
                            "value": init_val,
                            "lbl_rub": lbl_rub_live,
                        }
                        self._refresh_escala_btn_styles(cid)

                main_rl.addLayout(ctrl_lay)
                cl.addWidget(row_w)

            self._eval_rama_cards[rid] = card
            self._eval_ramas_lay.addWidget(card)

        # Tab "N. Cierre y Acuerdos" (-2) dentro del mismo flujo de pasos
        cierre_num = len(ramas) + 1
        b_cierre = QPushButton(f"{cierre_num}. Cierre y Acuerdos")
        b_cierre.setProperty("pesa_skip_qss_adapt", True)
        b_cierre.setProperty("rama_short_title", f"{cierre_num}. Cierre y Acuerdos")
        b_cierre.setFixedHeight(34)
        b_cierre.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cierre.clicked.connect(lambda: self._select_eval_rubro(-2))
        self._eval_rubro_btns[-2] = b_cierre
        self._eval_rubro_tabs_lay.addWidget(b_cierre)

        # Opción "Todos (0/N)" en la barra de subrayado
        if len(ramas) > 1:
            tot_cr = len(self._eval_criterio_inputs)
            b_all = QPushButton(f"Todos (0/{tot_cr})")
            b_all.setProperty("pesa_skip_qss_adapt", True)
            b_all.setProperty("rama_short_title", "Todos")
            b_all.setFixedHeight(34)
            b_all.setCursor(Qt.CursorShape.PointingHandCursor)
            b_all.clicked.connect(lambda: self._select_eval_rubro(-1))
            self._eval_rubro_btns[-1] = b_all
            self._eval_rubro_tabs_lay.addWidget(b_all)

        if self._eval_active_rama_id is None or (
            self._eval_active_rama_id not in (-1, -2) and self._eval_active_rama_id not in self._eval_rama_cards
        ):
            self._eval_active_rama_id = self._eval_rubro_order[0] if self._eval_rubro_order else -1

        if self._eval_active_criterio_id is None or self._eval_active_criterio_id not in self._eval_criterio_inputs:
            self._eval_active_criterio_id = first_cid_global

        self._apply_rubro_visibility()
        self._recalcular_live_eval()

    def _select_eval_rubro(self, rama_id: int) -> None:
        self._eval_active_rama_id = int(rama_id)
        self._apply_rubro_visibility()
        self._recalcular_live_eval()

    def _step_eval_rubro(self, delta: int) -> None:
        steps = list(self._eval_rubro_order) + [-2]
        if not steps:
            return
        if self._eval_active_rama_id not in steps:
            self._select_eval_rubro(steps[0])
            return
        idx = steps.index(int(self._eval_active_rama_id))
        nxt = max(0, min(len(steps) - 1, idx + int(delta)))
        self._select_eval_rubro(steps[nxt])

    def _apply_rubro_visibility(self) -> None:
        active = self._eval_active_rama_id
        show_all = (active == -1 or active is None)
        is_cierre = (active == -2)
        for rid, card in self._eval_rama_cards.items():
            card.setVisible(show_all or (not is_cierre and int(rid) == int(active)))
        if hasattr(self, "_eval_cierre_card") and self._eval_cierre_card is not None:
            self._eval_cierre_card.setVisible(bool(show_all or is_cierre))
        self._update_erp_card_visibility()

        # Enfocar automáticamente el primer criterio del rubro activo si no está visible
        cur_cid = self._eval_active_criterio_id
        cur_info = self._eval_criterio_inputs.get(cur_cid) if cur_cid is not None else None
        if (not show_all) and (not is_cierre) and (cur_info is None or int(cur_info.get("rama_id") or -1) != int(active or -1)):
            first_vis = next(
                (cid for cid, inf in self._eval_criterio_inputs.items() if int(inf.get("rama_id") or -1) == int(active or -1)),
                None,
            )
            if first_vis is not None:
                self._eval_active_criterio_id = first_vis

        if hasattr(self, "_btn_fill_rubro_nr"):
            self._btn_fill_rubro_nr.setVisible(not is_cierre)
        if hasattr(self, "_btn_clear_rubro"):
            self._btn_clear_rubro.setVisible(not is_cierre)

        steps = list(self._eval_rubro_order) + [-2]
        if hasattr(self, "_btn_rubro_prev") and hasattr(self, "_btn_rubro_next"):
            if show_all:
                self._btn_rubro_prev.setEnabled(False)
                self._btn_rubro_next.setEnabled(len(steps) > 0)
                if hasattr(self, "_lbl_eval_step"):
                    self._lbl_eval_step.setText("Vista completa de rubros y cierre")
            elif active in steps:
                idx = steps.index(int(active))
                self._btn_rubro_prev.setEnabled(idx > 0)
                self._btn_rubro_next.setEnabled(idx < len(steps) - 1)
                if hasattr(self, "_lbl_eval_step"):
                    btn_cur = self._eval_rubro_btns.get(int(active))
                    cur_name = str(btn_cur.property("rama_short_title") or "Cierre") if btn_cur is not None else ""
                    self._lbl_eval_step.setText(f"Paso {idx + 1} de {len(steps)} · {cur_name}")
            else:
                self._btn_rubro_prev.setEnabled(False)
                self._btn_rubro_next.setEnabled(False)
                if hasattr(self, "_lbl_eval_step"):
                    self._lbl_eval_step.setText("")
                if hasattr(self, "_lbl_eval_step"):
                    self._lbl_eval_step.setText("")

    def _on_fill_rubro_nr(self) -> None:
        active = self._eval_active_rama_id
        show_all = (active == -1 or active is None)
        changed = False
        for cid, info in self._eval_criterio_inputs.items():
            if not show_all and int(info.get("rama_id") or -1) != int(active or -1):
                continue
            if info.get("tipo") in ("AUTO_ERP", "NUMERICO_META"):
                continue
            if info.get("value") is not None or info.get("_na_explicit"):
                continue
            nr = float(info.get("nr") or 4.0)
            if info["tipo"] == "PORCENTAJE_0_100":
                pct_nr = round((nr / 5.0) * 100.0, 1)
                info["spin"].setValue(pct_nr)
                info["value"] = pct_nr
            else:
                lv = max(1, min(5, int(round(nr))))
                info["value"] = lv
                info["_na_explicit"] = False
                self._refresh_escala_btn_styles(cid)
            changed = True
        if changed:
            self._recalcular_live_eval()

    def _on_clear_rubro(self) -> None:
        active = self._eval_active_rama_id
        show_all = (active == -1 or active is None)
        for cid, info in self._eval_criterio_inputs.items():
            if not show_all and int(info.get("rama_id") or -1) != int(active or -1):
                continue
            if info.get("tipo") == "AUTO_ERP":
                continue
            if info.get("tipo") == "NUMERICO_META":
                info["captured"] = False
                info["valor_real"] = None
                info["value"] = None
                self._refresh_num_criterio_badge(cid)
                continue
            if info["tipo"] == "PORCENTAJE_0_100":
                info["spin"].setValue(100.0)
                info["value"] = 100.0
            else:
                info["value"] = None
                info["_na_explicit"] = False
                self._refresh_escala_btn_styles(cid)
        self._recalcular_live_eval()

    def _on_criterio_focused(self, criterio_id: int) -> None:
        cid = int(criterio_id)
        if self._eval_active_criterio_id == cid:
            return
        self._eval_active_criterio_id = cid
        self._render_rubrica_panel()

    def _render_rubrica_panel(self) -> None:
        _clear_layout(self._eval_rub_levels_lay)
        c = _theme_colors()
        cid = self._eval_active_criterio_id
        info = self._eval_criterio_inputs.get(cid) if cid is not None else None
        if not info:
            self._lbl_rub_nr.setText("NR: —")
            self._lbl_rub_nr.setStyleSheet(
                f"background: {c['muted']}; color: {c['ts']}; border: 1px solid {c['border']};"
                " border-radius: 5px; padding: 2px 6px; font-size: 10.5px; font-weight: 700;"
            )
            self._lbl_rub_title.setText("Pasa o haz clic en un criterio para ver su guía de niveles (1–5).")
            self._lbl_rub_meta.setVisible(False)
            return

        nr = float(info.get("nr") or 4.0)
        rub = dict(info.get("rub") or {})
        cur_v = info.get("value")
        is_scale = (info.get("tipo") != "PORCENTAJE_0_100")

        self._lbl_rub_title.setText(str(info.get("nombre") or "Criterio"))
        self._lbl_rub_nr.setText(f"NR: {nr:g}")
        self._lbl_rub_nr.setStyleSheet(
            f"background: {c['muted']}; color: {c['tp']}; border: 1px solid {c['border']};"
            " border-radius: 5px; padding: 2px 7px; font-size: 10.5px; font-weight: 700;"
        )

        meta_parts: List[str] = []
        if rub.get("objetivo"):
            meta_parts.append(f"Objetivo: {rub['objetivo']}")
        if rub.get("formula"):
            meta_parts.append(f"Fórmula: {rub['formula']}")
        if meta_parts:
            self._lbl_rub_meta.setText("\n".join(meta_parts))
            self._lbl_rub_meta.setStyleSheet(f"color: {c['ts']}; font-size: 10.5px; border: none;")
            self._lbl_rub_meta.setVisible(True)
        else:
            self._lbl_rub_meta.setVisible(False)

        nr_int = int(round(nr))
        for lv in range(1, 6):
            desc = str(rub.get(str(lv)) or "").strip() or f"Nivel {lv}"
            sel = (is_scale and cur_v is not None and int(round(float(cur_v))) == lv)
            row_rb = _RubricaLevelRow(
                lv,
                desc,
                is_selected=sel,
                is_nr=(lv == nr_int),
                clickable=is_scale,
                parent=self._rubrica_card,
            )
            if is_scale and cid is not None:
                row_rb.clicked.connect(lambda val_lv, x_cid=cid: self._set_escala_criterio(x_cid, val_lv))
            self._eval_rub_levels_lay.addWidget(row_rb)

    def _refresh_escala_btn_styles(self, criterio_id: int) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info:
            return
        c = _theme_colors()
        cur_v = info.get("value")
        nr = float(info.get("nr") or 4.0)
        rub = info.get("rub") or {}
        for opt, btn in (info.get("btns") or {}).items():
            selected = (cur_v == opt) if opt is not None else (cur_v is None and "_na_explicit" in info and info["_na_explicit"])
            rad_css = ""
            if opt == 1:
                rad_css = "border-top-left-radius: 6px; border-bottom-left-radius: 6px;"
            elif opt is None:
                rad_css = "border-top-right-radius: 6px; border-bottom-right-radius: 6px;"
            else:
                rad_css = "border-radius: 0px;"
            sep_css = "" if opt is None else f" border-right: 1px solid {c['divider']};"

            if selected:
                if opt is None:
                    bg, fg = "#475569", "#FFFFFF"
                elif float(opt) >= nr:
                    bg, fg = c["green"], "#FFFFFF"
                elif float(opt) >= nr - 1.0:
                    bg, fg = "#D97706", "#FFFFFF"
                else:
                    bg, fg = c["brand"], "#FFFFFF"
                btn.setStyleSheet(
                    f"QPushButton {{ background: {bg}; color: {fg}; border: none;{sep_css}"
                    f" {rad_css} padding: 0px; margin: 0px; font-size: 12px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {c['tp']}; border: none;{sep_css}"
                    f" {rad_css} padding: 0px; margin: 0px; font-size: 12px; font-weight: 600; }}"
                    f"QPushButton:hover {{ background: {c['sel_bg']}; }}"
                )

        lbl: Optional[QLabel] = info.get("lbl_rub")
        if lbl is not None:
            if cur_v is not None:
                desc = str(rub.get(str(int(cur_v))) or "").strip()
                gap = " · Brecha respecto a NR" if float(cur_v) < nr else " · Cumple NR"
                lbl.setText(f"Nivel {int(cur_v)}{gap}: {desc}" if desc else f"Nivel {int(cur_v)}{gap}")
                lbl.setStyleSheet(
                    f"color: {c['amber_fg'] if float(cur_v) < nr else c['green_fg']}; font-size: 11px; border: none;"
                )
            elif info.get("_na_explicit"):
                lbl.setText("Marcado como N/A (no aplica en este servicio/periodo).")
                lbl.setStyleSheet(f"color: {c['ts']}; font-size: 11px; border: none;")
            else:
                lbl.setText("Haz clic en 1–5 para calificar (o N/A si no aplica).")
                lbl.setStyleSheet(f"color: {c['ts']}; font-size: 11px; border: none;")
        self._refresh_evidencia_req_style(criterio_id)

    def _refresh_evidencia_req_style(self, criterio_id: int) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info:
            return
        ev_inp: Optional[QLineEdit] = info.get("evidencia_inp")
        ev_wrap: Optional[QWidget] = info.get("ev_wrap")
        lbl_req: Optional[QLabel] = info.get("lbl_ev_req")
        b_tog: Optional[QPushButton] = info.get("btn_ev_toggle")
        if ev_inp is None:
            return
        c = _theme_colors()
        cur_v = info.get("value")
        nr = float(info.get("nr") or 4.0)
        req_ev = bool(info.get("requiere_evidencia", True))
        needs = (
            info.get("tipo_med") == "COMPETENCIA_NR"
            and req_ev
            and cur_v is not None
            and (float(cur_v) < nr or int(round(float(cur_v))) >= 5)
        )
        txt = ev_inp.text().strip()
        has_txt = len(txt) > 0
        expanded = int(criterio_id) in self._eval_evidence_expanded
        show_ev = bool(needs or has_txt or expanded)
        if ev_wrap is not None:
            ev_wrap.setVisible(show_ev)

        missing = needs and len(txt) < 8
        if missing:
            ev_inp.setStyleSheet(
                f"QLineEdit {{ background: {c['inp']}; color: {c['tp']}; border: 1.5px solid #D97706;"
                " border-radius: 6px; padding: 2px 8px; font-size: 11px; }"
            )
            if lbl_req is not None:
                lbl_req.setText("* Mín. 8 car.")
                lbl_req.setStyleSheet("color: #D97706; font-size: 10.5px; font-weight: 700; border: none;")
                lbl_req.setVisible(True)
        elif needs and len(txt) >= 8:
            ev_inp.setStyleSheet(
                f"QLineEdit {{ background: {c['inp']}; color: {c['tp']}; border: 1px solid #16A34A;"
                " border-radius: 6px; padding: 2px 8px; font-size: 11px; }"
            )
            if lbl_req is not None:
                lbl_req.setText("✓ Evidencia OK")
                lbl_req.setStyleSheet("color: #16A34A; font-size: 10.5px; font-weight: 700; border: none;")
                lbl_req.setVisible(True)
        else:
            ev_inp.setStyleSheet(
                f"QLineEdit {{ background: {c['inp']}; color: {c['tp']}; border: 1px solid {c['border']};"
                " border-radius: 6px; padding: 2px 8px; font-size: 11px; }"
            )
            if lbl_req is not None:
                lbl_req.setVisible(False)

        if b_tog is not None:
            if missing:
                t_bg, t_fg, t_brd = c["amber_bg"], c["amber_fg"], c["amber"]
            elif needs and len(txt) >= 8:
                t_bg, t_fg, t_brd = c["green_bg"], c["green_fg"], c["green"]
            elif has_txt or expanded:
                t_bg, t_fg, t_brd = c["sel_bg"], c["sel_fg"], c["sel_brd"]
            else:
                t_bg, t_fg, t_brd = "transparent", c["ts"], c["border"]
            b_tog.setStyleSheet(
                f"QPushButton {{ background: {t_bg}; color: {t_fg}; border: 1px solid {t_brd};"
                " border-radius: 6px; padding: 0px; font-size: 12px; font-weight: 700; }"
                f"QPushButton:hover {{ background: {c['sel_bg']}; color: {c['tp']}; }}"
            )

    def _on_evidencia_text_changed(self, criterio_id: int) -> None:
        self._refresh_evidencia_req_style(int(criterio_id))

    def _refresh_num_criterio_badge(self, criterio_id: int) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info or info.get("tipo") != "NUMERICO_META":
            return
        c = _theme_colors()
        lbl_c: Optional[QLabel] = info.get("lbl_calc_num")
        lbl_r: Optional[QLabel] = info.get("lbl_rub")
        if not info.get("captured") or info.get("valor_real") is None:
            if lbl_c is not None:
                lbl_c.setText("Sin capturar")
                lbl_c.setStyleSheet(
                    f"background: {c['muted']}; color: {c['ts']}; border: 1px solid {c['border']};"
                    " border-radius: 6px; padding: 0 8px; font-size: 11px; font-weight: 600;"
                )
            if lbl_r is not None:
                lbl_r.setText("Captura el valor real alcanzado para calcular el % de cumplimiento.")
                lbl_r.setStyleSheet(f"color: {c['ts']}; font-size: 11px; border: none;")
            return

        real_v = float(info["valor_real"])
        raw_meta = info.get("meta_numerica")
        meta_v = float(raw_meta) if raw_meta is not None else 95.0
        dir_m = str(info.get("direccion_meta") or "MAYOR_MEJOR")
        unidad = str(info.get("unidad_medida") or "%")
        if _calc_kpi_numerico is not None:
            res_n = _calc_kpi_numerico(real_v, meta_v, dir_m, tope_max=100.0)
            pct_n = float(res_n.get("porcentaje") if res_n.get("porcentaje") is not None else 0.0)
            niv_n = float(res_n.get("nivel_1_5") or 1.0)
            sem_n = str(res_n.get("semaforo") or "ROJO")
        else:
            pct_n = 100.0 if (real_v >= meta_v if dir_m == "MAYOR_MEJOR" else real_v <= meta_v) else 0.0
            niv_n = round(pct_n / 20.0, 2)
            sem_n = "VERDE" if pct_n >= 90.0 else ("AMARILLO" if pct_n >= 75.0 else "ROJO")
        info["value"] = niv_n
        sbg, sfg, _ = _sem_colors(sem_n, c)
        if lbl_c is not None:
            lbl_c.setText(f"{pct_n:.1f}%")
            lbl_c.setStyleSheet(
                f"background: {sbg}; color: {sfg}; border: 1px solid {c['border']};"
                " border-radius: 6px; padding: 0 8px; font-size: 11.5px; font-weight: 700;"
            )
        if lbl_r is not None:
            lbl_r.setText(f"Real: {real_v:g} {unidad} vs Meta: {meta_v:g} {unidad} → {pct_n:.1f}% (Nivel {niv_n:.2f}/5)")
            lbl_r.setStyleSheet(f"color: {sfg}; font-size: 11px; font-weight: 600; border: none;")

    def _on_num_criterio_changed(self, criterio_id: int, val: float) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info:
            return
        info["captured"] = True
        info["valor_real"] = float(val)
        self._eval_active_criterio_id = int(criterio_id)
        self._refresh_num_criterio_badge(criterio_id)
        self._recalcular_live_eval()

    def _set_escala_criterio(self, criterio_id: int, val: Optional[int]) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info:
            return
        info["value"] = val
        info["_na_explicit"] = (val is None)
        self._eval_active_criterio_id = int(criterio_id)
        self._refresh_escala_btn_styles(criterio_id)
        self._recalcular_live_eval()

    def _on_pct_criterio_changed(self, criterio_id: int, val: float) -> None:
        info = self._eval_criterio_inputs.get(criterio_id)
        if not info:
            return
        info["value"] = float(val)
        self._eval_active_criterio_id = int(criterio_id)
        self._recalcular_live_eval()

    def _recalcular_live_eval(self) -> None:
        c = _theme_colors()
        is_dark = c["is_dark"] == "1"
        puestos_est = list((self._estado_colab or {}).get("puestos") or [])
        p_st = next((p for p in puestos_est if int(p["puesto_id"]) == int(self._eval_puesto_id or -1)), None)
        if not p_st:
            self._eval_ring.set_value(0.0, "—", "SIN_DATOS")
            self._lbl_live_stats.setText("Prom. Global: —  ·  NR: —  ·  0 / 0")
            if hasattr(self, "_lbl_live_duros"):
                self._lbl_live_duros.setText("Datos duros: 0% · Sin puesto activo")
            self._lbl_live_sem.setText("Sin puesto")
            _clear_layout(self._eval_live_ramas_lay)
            _clear_layout(self._eval_other_puestos_lay)
            self._render_rubrica_panel()
            self._btn_e_save_next.setVisible(False)
            return

        p_meta = self._puestos_by_id.get(int(p_st["puesto_id"])) or {
            "id": p_st["puesto_id"],
            "nombre": p_st["nombre"],
            "escala_max": p_st.get("escala_max", 5.0),
            "meta_verde": p_st.get("meta_verde", 100.0),
            "meta_amarillo": p_st.get("meta_amarillo", 85.0),
            "peso_pilar_erp": p_st.get("peso_pilar_erp", 50.0),
            "peso_pilar_numerico": p_st.get("peso_pilar_numerico", 30.0),
            "peso_pilar_competencias": p_st.get("peso_pilar_competencias", 20.0),
        }
        det_inp = []
        for cid, info in self._eval_criterio_inputs.items():
            ev_txt = info["evidencia_inp"].text().strip() if info.get("evidencia_inp") is not None else ""
            det_inp.append({
                "criterio_id": cid,
                "valor_numerico": info.get("value"),
                "valor_real": info.get("valor_real"),
                "valor_meta": info.get("meta_numerica"),
                "evidencia_texto": ev_txt,
                "fuente_datos": info.get("fuente_datos") or "EVALUACION_NR",
            })
        calc = calcular_evaluacion_puesto(
            p_meta,
            p_st.get("ramas") or [],
            det_inp,
            telemetria_data=self._eval_telemetria_data,
        )

        pct = float(calc.get("porcentaje_cumplimiento") or 0.0)
        prom_g = float(calc.get("promedio_global") or 0.0)
        nr_g = float(calc.get("promedio_nr_global") or 4.0)
        sem = str(calc.get("semaforo") or "SIN_DATOS")
        ev_c = int(calc.get("criterios_evaluados") or 0)
        tot_c = int(calc.get("total_criterios") or 0)
        pct_dd = float(calc.get("porcentaje_datos_duros") or 0.0)

        self._eval_ring.set_pillar_data(
            cumplimiento=pct,
            promedio_5=prom_g,
            semaforo=sem,
            score_erp=calc.get("score_erp"),
            score_numerico=calc.get("score_numerico"),
            score_comp=calc.get("score_comp"),
            pct_datos_duros=pct_dd,
            label_sub=f"{prom_g:.2f} / 5" if prom_g > 0 else "—",
        )
        self._lbl_live_stats.setText(f"Prom. Global: {prom_g:.2f}/5  ·  NR: {nr_g:.2f}  ·  {ev_c}/{tot_c}")
        if hasattr(self, "_lbl_live_duros"):
            sc_e = calc.get("score_erp")
            sc_n = calc.get("score_numerico")
            sc_k = calc.get("score_comp")
            parts_dd = [f"Datos duros: {pct_dd:.0f}%"]
            if sc_e is not None:
                parts_dd.append(f"ERP {float(sc_e):.0f}%")
            if sc_n is not None:
                parts_dd.append(f"Meta {float(sc_n):.0f}%")
            if sc_k is not None:
                parts_dd.append(f"NR {float(sc_k):.0f}%")
            self._lbl_live_duros.setText(" · ".join(parts_dd))
            self._lbl_live_duros.setStyleSheet(f"color: {'#2563EB' if pct_dd > 0 else c['ts']}; font-size: 10.5px; font-weight: 600;")
        s_bg, s_fg, _ = _sem_colors(sem, c)
        self._lbl_live_sem.setText(_sem_label(sem))
        self._lbl_live_sem.setStyleSheet(
            f"background: {s_bg}; color: {s_fg}; border-radius: 6px; padding: 0 10px; font-size: 11.5px; font-weight: 700;"
        )

        # Actualizar botones segmentados de rubros + mini-barras clicables en panel derecho
        _clear_layout(self._eval_live_ramas_lay)
        for rm in calc.get("promedios_ramas") or []:
            rid = int(rm["rama_id"])
            rm_ev = int(rm.get("evaluados") or 0)
            rm_tot = int(rm.get("total_criterios") or 0)
            rm_prom = float(rm.get("promedio") or 0.0)
            rm_pct = float(rm.get("porcentaje") or 0.0)
            lbl_hdr = self._eval_rama_summary_lbls.get(rid)
            if lbl_hdr is not None:
                lbl_hdr.setText(
                    f"Promedio: {rm_prom:.2f} / 5  ·  NR: {float(rm['nr_promedio']):.2f}  ·  {rm_pct:.1f}%"
                    if rm_ev > 0
                    else f"0 / {rm_tot} calificados"
                )

            b_tab = self._eval_rubro_btns.get(rid)
            if b_tab is not None:
                base_t = str(b_tab.property("rama_short_title") or rm.get("nombre") or "Rubro")
                b_tab.setText(f"{base_t} ({rm_ev}/{rm_tot})")
                is_tab_act = (self._eval_active_rama_id == rid)
                b_tab.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {c['tp'] if is_tab_act else c['ts']};"
                    f" border: none; border-bottom: 2px solid {c['tp'] if is_tab_act else 'transparent'};"
                    " border-radius: 0px; padding: 4px 8px; font-size: 12px;"
                    f" font-weight: {'700' if is_tab_act else '600'}; }}"
                    f"QPushButton:hover {{ color: {c['tp']}; }}"
                )

            bar_pct = (rm_ev / rm_tot * 100.0) if rm_tot > 0 else 0.0
            bar_col = c["ts"] if rm_ev == 0 else (c["green"] if rm_pct >= 100.0 else (c["amber"] if rm_pct >= 85.0 else c["brand"]))
            r_card = _RubroProgressCard(
                rid,
                str(rm["nombre"]),
                f"{rm_prom:.2f}/5" if rm_ev > 0 else "—",
                rm_ev,
                rm_tot,
                bar_pct,
                bar_col,
                active=(self._eval_active_rama_id == rid),
                parent=self._live_card,
            )
            r_card.clicked.connect(self._select_eval_rubro)
            self._eval_live_ramas_lay.addWidget(r_card)

        b_cierre = self._eval_rubro_btns.get(-2)
        if b_cierre is not None:
            is_c_act = (self._eval_active_rama_id == -2)
            b_cierre.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['tp'] if is_c_act else c['ts']};"
                f" border: none; border-bottom: 2px solid {c['tp'] if is_c_act else 'transparent'};"
                " border-radius: 0px; padding: 4px 8px; font-size: 12px;"
                f" font-weight: {'700' if is_c_act else '600'}; }}"
                f"QPushButton:hover {{ color: {c['tp']}; }}"
            )

        b_all = self._eval_rubro_btns.get(-1)
        if b_all is not None:
            b_all.setText(f"Todos ({ev_c}/{tot_c})")
            is_all_act = (self._eval_active_rama_id == -1)
            b_all.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {c['tp'] if is_all_act else c['ts']};"
                f" border: none; border-bottom: 2px solid {c['tp'] if is_all_act else 'transparent'};"
                " border-radius: 0px; padding: 4px 8px; font-size: 12px;"
                f" font-weight: {'700' if is_all_act else '600'}; }}"
                f"QPushButton:hover {{ color: {c['tp']}; }}"
            )

        self._render_rubrica_panel()

        # Bloque 3: lista clicable de otros puestos (oculta por completo cuando solo tiene 1 puesto)
        _clear_layout(self._eval_other_puestos_lay)
        otros = [p for p in puestos_est if int(p["puesto_id"]) != int(p_st["puesto_id"])]
        if hasattr(self, "_lbl_other_puestos_hdr"):
            self._lbl_other_puestos_hdr.setVisible(len(otros) > 0)
        next_pending: Optional[Dict[str, Any]] = None
        for op in otros:
            ev_ok = op.get("estado") == "EVALUADO"
            if not ev_ok and next_pending is None:
                next_pending = op
            b_op = QPushButton(f"{'✓' if ev_ok else '•'} {op['nombre']} ({op.get('area', '')}) — {'Evaluado' if ev_ok else 'Pendiente'}")
            b_op.setProperty("pesa_skip_qss_adapt", True)
            b_op.setFixedHeight(28)
            b_op.setCursor(Qt.CursorShape.PointingHandCursor)
            b_op.setStyleSheet(
                f"QPushButton {{ background: {c['elevated']}; color: {c['green_fg'] if ev_ok else c['amber_fg']};"
                f" border: 1px solid {c['border']}; border-radius: 6px; padding: 0 9px; font-size: 11px;"
                " font-weight: 600; text-align: left; }"
            )
            b_op.clicked.connect(lambda _=False, x_pid=int(op["puesto_id"]): self._select_eval_puesto(x_pid))
            self._eval_other_puestos_lay.addWidget(b_op)

        eid_e = self._cmb_e_colab.currentData()
        can_eval_cur = self._can_eval_for(eid_e)
        self._btn_e_save.setEnabled(can_eval_cur)
        self._btn_e_save_next.setEnabled(can_eval_cur)
        if hasattr(self, "_btn_eval_metricas"):
            self._btn_eval_metricas.setVisible(self._can_edit_metricas_for(eid_e) and self._eval_puesto_id is not None)

        if next_pending is not None:
            self._btn_e_save_next.setText(f"Guardar y seguir con {next_pending['nombre']} →")
            self._btn_e_save_next.setVisible(True)
        else:
            self._btn_e_save_next.setVisible(False)

    def _limpiar_formulario_eval(self) -> None:
        self._editing_eval_id = None
        self._eval_evidence_expanded.clear()
        for cid, info in self._eval_criterio_inputs.items():
            if info.get("evidencia_inp") is not None:
                info["evidencia_inp"].clear()
            if info.get("tipo") == "AUTO_ERP":
                continue
            if info.get("tipo") == "NUMERICO_META":
                info["captured"] = False
                info["valor_real"] = None
                info["value"] = None
                self._refresh_num_criterio_badge(cid)
                self._refresh_evidencia_req_style(cid)
            elif info["tipo"] == "PORCENTAJE_0_100":
                info["spin"].setValue(100.0)
                self._refresh_evidencia_req_style(cid)
            else:
                info["value"] = None
                info["_na_explicit"] = False
                self._refresh_escala_btn_styles(cid)
        if hasattr(self, "_inp_e_plan_accion"):
            self._inp_e_plan_accion.clear()
        self._inp_e_obs.clear()
        self._recalcular_live_eval()

    def _guardar_evaluacion(self, *, advance_next: bool = False) -> None:
        eid = self._cmb_e_colab.currentData()
        pid = self._eval_puesto_id
        if eid is None or pid is None:
            QMessageBox.warning(self, "Datos incompletos", "Selecciona colaborador y puesto.")
            return

        detalles = []
        for cid, info in self._eval_criterio_inputs.items():
            tipo_med = str(info.get("tipo_med") or "COMPETENCIA_NR").upper()
            if tipo_med == "AUTO_ERP":
                continue
            val = info.get("value")
            if val is None and not (tipo_med == "NUMERICO_META" and info.get("captured")):
                continue
            ev_inp: Optional[QLineEdit] = info.get("evidencia_inp")
            ev_txt = ev_inp.text().strip() if ev_inp is not None else ""
            nr_val = float(info.get("nr") or 4.0)
            req_ev = bool(info.get("requiere_evidencia", True))

            if tipo_med == "COMPETENCIA_NR" and req_ev and val is not None:
                niv_i = int(round(float(val)))
                if (float(val) < nr_val or niv_i >= 5) and len(ev_txt) < 8:
                    rid_m = int(info.get("rama_id") or -1)
                    if rid_m in self._eval_rama_cards:
                        self._select_eval_rubro(rid_m)
                    self._eval_evidence_expanded.add(int(cid))
                    if ev_inp is not None:
                        self._refresh_evidencia_req_style(cid)
                        ev_inp.setFocus()
                    motivo_req = "calificación menor al Nivel Requerido (NR)" if float(val) < nr_val else "calificación Nivel 5 (Experto)"
                    QMessageBox.warning(
                        self,
                        "Evidencia obligatoria",
                        f"El criterio '{info.get('nombre', '')}' tiene {motivo_req}.\n\n"
                        "Para evitar evaluaciones subjetivas, captura un hecho concreto del periodo (mínimo 8 caracteres).",
                    )
                    return

            det_item: Dict[str, Any] = {
                "criterio_id": cid,
                "valor_numerico": val,
                "comentario": ev_txt,
                "evidencia_texto": ev_txt,
                "fuente_datos": info.get("fuente_datos") or ("CAPTURA_NUMERICA" if tipo_med == "NUMERICO_META" else "EVALUACION_NR"),
            }
            if tipo_med == "NUMERICO_META":
                det_item["valor_real"] = info.get("valor_real")
                det_item["valor_meta"] = info.get("meta_numerica")
            detalles.append(det_item)

        if not detalles and not (isinstance(self._eval_telemetria_data, dict) and self._eval_telemetria_data.get("score_erp") is not None):
            QMessageBox.warning(self, "Sin calificaciones", "Califica al menos un criterio o medidor numérico antes de guardar.")
            return

        payload = {
            "personal_id": int(eid),
            "puesto_id": int(pid),
            "periodo": self._cmb_e_periodo.currentText().strip() or self._date_e.date().toString("yyyy-MM"),
            "fecha": self._date_e.date().toString("yyyy-MM-dd"),
            "folio_referencia": self._inp_e_folio.text().strip(),
            "observaciones": self._inp_e_obs.toPlainText().strip(),
            "plan_accion": self._inp_e_plan_accion.text().strip() if hasattr(self, "_inp_e_plan_accion") else "",
            "detalles": detalles,
        }
        self._requested_advance_next = advance_next
        self._btn_e_save.setEnabled(False)
        self._btn_e_save_next.setEnabled(False)
        eval_id = self._editing_eval_id
        self._run_bg("guardar_eval", lambda: self._repo.guardar_evaluacion(payload, eval_id=eval_id))

    # ── Renderizado Pestaña 3: Historial ──────────────────────────────────────

    def _apply_historial_data(self, data: Dict[str, Any]) -> None:
        self._historial_data = data
        c = _theme_colors()
        items = list(data.get("items") or [])
        is_adm = self._is_admin_user()

        self._tbl_historial.setUpdatesEnabled(False)
        try:
            self._tbl_historial.setRowCount(len(items))
            for r_idx, ev in enumerate(items):
                self._tbl_historial.setRowHeight(r_idx, 52)
                self._tbl_historial.setItem(r_idx, 0, QTableWidgetItem(str(ev.get("fecha") or "")[:10]))
                self._tbl_historial.setItem(r_idx, 1, QTableWidgetItem(str(ev.get("periodo") or "")))
                self._tbl_historial.setItem(r_idx, 2, QTableWidgetItem(str(ev.get("colaborador_nombre") or "")))
                self._tbl_historial.setItem(r_idx, 3, QTableWidgetItem(str(ev.get("puesto_nombre") or "")))

                ramas_res = " · ".join(
                    f"{str(rm.get('codigo') or rm.get('nombre') or '')[:6]}: {float(rm.get('promedio') or 0):.2f}"
                    for rm in (ev.get("promedios_ramas") or [])
                )
                self._tbl_historial.setItem(r_idx, 4, QTableWidgetItem(ramas_res or "—"))

                it_pr = QTableWidgetItem(f"{float(ev.get('promedio_global') or 0):.2f}/5")
                it_pr.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._tbl_historial.setItem(r_idx, 5, it_pr)

                it_pc = QTableWidgetItem(f"{float(ev.get('porcentaje_cumplimiento') or 0):.1f}%")
                it_pc.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._tbl_historial.setItem(r_idx, 6, it_pc)

                self._tbl_historial.setItem(r_idx, 7, QTableWidgetItem(str(ev.get("evaluador_nombre") or "")))

                act_w = QWidget()
                act_w.setStyleSheet("background: transparent;")
                al = QHBoxLayout(act_w)
                al.setContentsMargins(6, 0, 6, 0)
                al.setSpacing(6)
                al.setAlignment(Qt.AlignmentFlag.AlignCenter)

                btn_ed = QPushButton("Editar")
                btn_ed.setFixedHeight(28)
                btn_ed.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_ed.clicked.connect(lambda _=False, ev_ref=ev: self._editar_desde_historial(ev_ref))
                al.addWidget(btn_ed)

                if is_adm:
                    btn_del = QPushButton("Eliminar")
                    btn_del.setProperty("pesa_skip_qss_adapt", True)
                    btn_del.setFixedHeight(28)
                    btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_del.setStyleSheet(
                        f"QPushButton {{ background: transparent; color: {c['red_fg']}; border: 1px solid {c['border']};"
                        " border-radius: 6px; padding: 0 9px; font-size: 11px; font-weight: 600; }"
                        f"QPushButton:hover {{ background: {c['red_bg']}; border-color: {c['red']}; }}"
                    )
                    btn_del.clicked.connect(lambda _=False, eid_ev=int(ev["id"]): self._eliminar_eval_historial(eid_ev))
                    al.addWidget(btn_del)

                self._tbl_historial.setCellWidget(r_idx, 8, act_w)
        finally:
            self._tbl_historial.setUpdatesEnabled(True)

    def _editar_desde_historial(self, ev: Dict[str, Any]) -> None:
        self._editing_eval_id = int(ev["id"])
        self._pending_load_details = {
            int(d["criterio_id"]): dict(d)
            for d in (ev.get("detalles") or [])
            if d.get("criterio_id") is not None
        }
        if hasattr(self, "_inp_e_plan_accion"):
            self._inp_e_plan_accion.setText(str(ev.get("plan_accion") or ""))
        self._cmb_e_periodo.setCurrentText(str(ev.get("periodo") or ""))
        self._ir_a_evaluar(int(ev["personal_id"]), int(ev["puesto_id"]))

    def _eliminar_eval_historial(self, eval_id: int) -> None:
        if not self._is_admin_user():
            return
        resp = QMessageBox.question(
            self,
            "Eliminar evaluación",
            "¿Eliminar permanentemente esta evaluación del historial?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._run_bg("eliminar_eval", lambda: self._repo.eliminar_evaluacion(int(eval_id)))

    # ── Renderizado y Acciones Pestaña 4: Matriz, Puestos y Personal (ADMIN) ──

    def _render_admin_personal(self) -> None:
        if not hasattr(self, "_tbl_adm_personal"):
            return
        c = _theme_colors()
        q = normalizar_nombre_clave(self._inp_adm_buscar_per.text() if hasattr(self, "_inp_adm_buscar_per") else "")
        u_map = {int(u["id"]): u for u in self._usuarios_pesa if u.get("id") is not None}

        rows = []
        for p in self._personal:
            if q:
                p_txt = " ".join(str(a.get("puesto_nombre") or "") for a in (p.get("puestos_asignados") or []))
                if q not in normalizar_nombre_clave(p.get("nombre_completo") or "") and q not in normalizar_nombre_clave(p_txt):
                    continue
            rows.append(p)

        self._tbl_adm_personal.setUpdatesEnabled(False)
        try:
            self._tbl_adm_personal.setRowCount(len(rows))
            for r_idx, emp in enumerate(rows):
                self._tbl_adm_personal.setRowHeight(r_idx, 52)
                self._tbl_adm_personal.setItem(r_idx, 0, QTableWidgetItem(str(emp.get("nombre_completo") or "")))
                u = u_map.get(int(emp["usuario_id"])) if emp.get("usuario_id") is not None else None
                self._tbl_adm_personal.setItem(r_idx, 1, QTableWidgetItem(f"{u['usuario']} ({u.get('rol')})" if u else "Sin cuenta vinculada"))

                w_ch = QWidget()
                w_ch.setStyleSheet("background: transparent;")
                lc = QHBoxLayout(w_ch)
                lc.setContentsMargins(6, 4, 6, 4)
                lc.setSpacing(6)
                asigs = list(emp.get("puestos_asignados") or [])
                conf_adm = bool(emp.get("puestos_confirmados_admin", False))
                if asigs:
                    if not conf_adm:
                        lbl_sug = QLabel("Sugerido")
                        lbl_sug.setProperty("pesa_skip_qss_adapt", True)
                        lbl_sug.setStyleSheet(
                            f"background: {c['amber_bg']}; color: {c['amber_fg']}; border: none;"
                            " border-radius: 6px; padding: 2px 7px; font-size: 10.5px; font-weight: 700;"
                        )
                        lc.addWidget(lbl_sug)
                    for a in asigs:
                        prin = "★ " if a.get("es_principal") else ""
                        wt = f" ({float(a['peso_en_perfil']):g}%)" if float(a.get("peso_en_perfil") or 0) > 0 else ""
                        lbl = QLabel(f"{prin}{a.get('puesto_nombre')}{wt}")
                        lbl.setProperty("pesa_skip_qss_adapt", True)
                        lbl.setStyleSheet(
                            f"background: {c['elevated']}; color: {c['tp']}; border: 1px solid {c['border']};"
                            " border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
                        )
                        lc.addWidget(lbl)
                else:
                    lbl0 = QLabel("Sin puestos asignados")
                    lbl0.setStyleSheet(f"color: {c['ts']}; font-size: 11px;")
                    lc.addWidget(lbl0)
                lc.addStretch()
                self._tbl_adm_personal.setCellWidget(r_idx, 2, w_ch)

                est_txt = "Activo" if emp.get("activo", True) else "Inactivo"
                it_st = QTableWidgetItem(est_txt)
                it_st.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._tbl_adm_personal.setItem(r_idx, 3, it_st)

                w_act = QWidget()
                w_act.setStyleSheet("background: transparent;")
                la = QHBoxLayout(w_act)
                la.setContentsMargins(6, 0, 6, 0)
                la.setSpacing(6)
                la.setAlignment(Qt.AlignmentFlag.AlignCenter)

                b_puestos = QPushButton("Definir Puestos")
                b_puestos.setFixedHeight(28)
                b_puestos.setCursor(Qt.CursorShape.PointingHandCursor)
                b_puestos.clicked.connect(lambda _=False, er=emp: self._on_definir_puestos_colaborador(er))

                b_ed = QPushButton("Datos")
                b_ed.setFixedHeight(28)
                b_ed.setCursor(Qt.CursorShape.PointingHandCursor)
                b_ed.clicked.connect(lambda _=False, er=emp: self._on_edit_personal(er))

                b_del = QPushButton("Desactivar" if emp.get("activo", True) else "Eliminar")
                b_del.setFixedHeight(28)
                b_del.setCursor(Qt.CursorShape.PointingHandCursor)
                b_del.clicked.connect(lambda _=False, eid=int(emp["id"]), nm=str(emp["nombre_completo"]): self._on_delete_personal(eid, nm))

                la.addWidget(b_puestos)
                la.addWidget(b_ed)
                la.addWidget(b_del)
                self._tbl_adm_personal.setCellWidget(r_idx, 4, w_act)
        finally:
            self._tbl_adm_personal.setUpdatesEnabled(True)

    def _render_admin_matriz_puesto(self) -> None:
        if not hasattr(self, "_cfg_ramas_lay"):
            return
        _clear_layout(self._cfg_ramas_lay)
        c = _theme_colors()
        pid = self._cmb_adm_puesto.currentData()
        puesto = self._puestos_by_id.get(int(pid)) if pid is not None else None
        if not puesto:
            self._lbl_adm_puesto_meta.setText("Sin puestos disponibles.")
            self._cfg_ramas_lay.addStretch()
            return

        self._lbl_adm_puesto_meta.setText(
            f"Área: {puesto.get('area', '')}  ·  Reporta a: {puesto.get('reporta_a') or '—'}  ·  "
            f"Riesgo: {puesto.get('nivel_riesgo') or '—'}  ·  Metas: Verde ≥ {float(puesto.get('meta_verde') or 100):g}% / Amarillo ≥ {float(puesto.get('meta_amarillo') or 85):g}%"
        )

        ramas = [r for r in (puesto.get("ramas") or []) if r.get("activo", True)]
        for rm in ramas:
            rid = int(rm["id"])
            crits = [cr for cr in (rm.get("criterios") or []) if cr.get("activo", True) and cr.get("personal_id") is None]

            card = QFrame()
            card.setProperty("pesa_skip_qss_adapt", True)
            card.setStyleSheet(f"QFrame {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(8)

            hdr = QHBoxLayout()
            lbl_rm = QLabel(
                f"{rm.get('nombre')}  ·  {rm.get('tipo_captura')}  ·  Peso: {float(rm.get('peso_rama') or 0):g}%  ({len(crits)} criterios)"
            )
            lbl_rm.setStyleSheet(f"color: {c['tp']}; font-size: 13px; font-weight: 700; border: none;")

            b_add_c = QPushButton("+ Agregar Criterio")
            b_add_c.setFixedHeight(28)
            b_add_c.clicked.connect(lambda _=False, x_rid=rid: self._on_edit_criterio(x_rid, None))
            b_ed_r = QPushButton("Editar Rama")
            b_ed_r.setFixedHeight(28)
            b_ed_r.clicked.connect(lambda _=False, x_rm=rm: self._on_edit_rama(x_rm))
            b_del_r = QPushButton("Eliminar Rama")
            b_del_r.setFixedHeight(28)
            b_del_r.clicked.connect(lambda _=False, x_rid=rid: self._on_delete_rama(x_rid))

            hdr.addWidget(lbl_rm, 1)
            hdr.addWidget(b_add_c)
            hdr.addWidget(b_ed_r)
            hdr.addWidget(b_del_r)
            cl.addLayout(hdr)

            tbl_c = QTableWidget(len(crits), 4)
            tbl_c.setHorizontalHeaderLabels(["CRITERIO / INDICADOR", "NR", "RÚBRICA 1–5", "ACCIONES"])
            tbl_c.verticalHeader().setVisible(False)
            tbl_c.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl_c.setShowGrid(False)
            tbl_c.setMinimumHeight(max(120, min(320, 34 + len(crits) * 34)))
            hh_c = tbl_c.horizontalHeader()
            hh_c.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            hh_c.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            hh_c.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            hh_c.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
            tbl_c.setColumnWidth(1, 56)
            tbl_c.setColumnWidth(2, 105)
            tbl_c.setColumnWidth(3, 180)

            for r_i, cr in enumerate(crits):
                tbl_c.setRowHeight(r_i, 34)
                rub = _parse_rubrica(cr)
                has_r = all(str(rub.get(str(lv), "")).strip() for lv in range(1, 6))
                tbl_c.setItem(r_i, 0, QTableWidgetItem(str(cr.get("nombre") or "")))
                it_nr = QTableWidgetItem(f"{float(cr.get('nivel_requerido') or 4.0):g}")
                it_nr.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                tbl_c.setItem(r_i, 1, it_nr)
                it_rb = QTableWidgetItem("Completa 1–5" if has_r else "Parcial")
                it_rb.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                tbl_c.setItem(r_i, 2, it_rb)

                cw = QWidget()
                cw.setStyleSheet("background: transparent;")
                cwl = QHBoxLayout(cw)
                cwl.setContentsMargins(4, 0, 4, 0)
                cwl.setSpacing(6)
                cwl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                be = QPushButton("Editar / Rúbricas")
                be.setFixedHeight(26)
                be.clicked.connect(lambda _=False, x_rid=rid, x_cr=cr: self._on_edit_criterio(x_rid, x_cr))
                bd = QPushButton("Eliminar")
                bd.setFixedHeight(26)
                bd.clicked.connect(lambda _=False, x_cid=int(cr["id"]): self._on_delete_criterio(x_cid))
                cwl.addWidget(be)
                cwl.addWidget(bd)
                tbl_c.setCellWidget(r_i, 3, cw)

            cl.addWidget(tbl_c)
            self._cfg_ramas_lay.addWidget(card)

        self._cfg_ramas_lay.addStretch()

    # ── Handlers CRUD ADMIN ───────────────────────────────────────────────────

    def _on_edit_personal(self, emp: Optional[Dict[str, Any]]) -> None:
        if not self._is_admin_user():
            return
        dlg = PersonalPuestosDialog(
            puestos=self._puestos,
            usuarios_pesa=self._usuarios_pesa,
            personal_item=emp,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            pl = dlg.resultado_payload
            pid = int(emp["id"]) if emp else None
            self._run_bg("admin_save", lambda: self._repo.guardar_personal_multi_puesto(pl, personal_id=pid))

    def _on_delete_personal(self, personal_id: int, nombre: str) -> None:
        if not self._is_admin_user():
            return
        if QMessageBox.question(
            self,
            "Confirmar",
            f"¿Desactivar / eliminar a '{nombre}' del catálogo de KPI Global?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._run_bg("admin_save", lambda: self._repo.eliminar_personal(int(personal_id)))

    def _on_sync_tecnicos(self) -> None:
        if not self._is_admin_user():
            return
        self._run_bg("admin_save", self._repo.sincronizar_tecnicos)

    def _on_edit_puesto(self, puesto: Optional[Dict[str, Any]]) -> None:
        if not self._is_admin_user():
            return
        dlg = PuestoDialog(puesto=puesto, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            pl = dlg.resultado_payload
            pid = int(puesto["id"]) if puesto else None
            self._run_bg("admin_save", lambda: self._repo.guardar_puesto(pl, puesto_id=pid))

    def _on_edit_selected_puesto(self) -> None:
        pid = self._cmb_adm_puesto.currentData()
        if pid is not None and int(pid) in self._puestos_by_id:
            self._on_edit_puesto(self._puestos_by_id[int(pid)])

    def _on_delete_selected_puesto(self) -> None:
        if not self._is_admin_user():
            return
        pid = self._cmb_adm_puesto.currentData()
        if pid is None or int(pid) not in self._puestos_by_id:
            return
        ps = self._puestos_by_id[int(pid)]
        if QMessageBox.question(
            self,
            "Eliminar Puesto",
            f"¿Eliminar o desactivar el puesto '{ps['nombre']}' de la Matriz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._run_bg("admin_save", lambda: self._repo.eliminar_puesto(int(pid)))

    def _on_edit_rama(self, rama: Optional[Dict[str, Any]]) -> None:
        if not self._is_admin_user():
            return
        pid = self._cmb_adm_puesto.currentData()
        if pid is None:
            return
        dlg = RamaDialog(puesto_id=int(pid), rama=rama, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            pl = dlg.resultado_payload
            rid = int(rama["id"]) if rama else None
            self._run_bg("admin_save", lambda: self._repo.guardar_rama(pl, rama_id=rid))

    def _on_delete_rama(self, rama_id: int) -> None:
        if not self._is_admin_user():
            return
        if QMessageBox.question(
            self,
            "Eliminar Rama",
            "¿Eliminar o desactivar esta rama y sus criterios?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._run_bg("admin_save", lambda: self._repo.eliminar_rama(int(rama_id)))

    def _on_edit_criterio(self, rama_id: int, criterio: Optional[Dict[str, Any]]) -> None:
        if not self._is_admin_user():
            return
        dlg = CriterioRubricaDialog(rama_id=int(rama_id), criterio=criterio, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            pl = dlg.resultado_payload
            cid = int(criterio["id"]) if criterio else None
            self._run_bg("admin_save", lambda: self._repo.guardar_criterio(pl, criterio_id=cid))

    def _on_delete_criterio(self, criterio_id: int) -> None:
        if not self._is_admin_user():
            return
        if QMessageBox.question(
            self,
            "Eliminar Criterio",
            "¿Eliminar o desactivar este criterio de evaluación?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._run_bg("admin_save", lambda: self._repo.eliminar_criterio(int(criterio_id)))

    def _on_importar_excel(self) -> None:
        if not self._is_admin_user():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar Matriz de Competencias y KPIs (.xlsx)",
            "",
            "Archivos Excel (*.xlsx)",
        )
        if not path:
            return
        self._run_bg("importar_excel", lambda: self._repo.importar_excel(path))

    # ── Exportaciones Excel / PDF ─────────────────────────────────────────────

    def _on_export_excel(self) -> None:
        per = str(self._cmb_t_periodo.currentData() or "")
        pid = self._cmb_t_puesto.currentData()
        sug = f"KPI_Global_Matriz_{per or 'Todos'}.xlsx"
        dest, _ = QFileDialog.getSaveFileName(self, "Guardar Reporte Excel", sug, "Excel (*.xlsx)")
        if not dest:
            return

        def _do():
            raw = self._repo.exportar_excel_bytes(periodo=per, puesto_id=pid)
            Path(dest).write_bytes(raw)
            return {"path": dest}

        self._run_bg("export_excel", _do)

    def _on_export_pdf(self) -> None:
        per = str(self._cmb_t_periodo.currentData() or "")
        pid = self._cmb_t_puesto.currentData()
        out_path = str(Path(tempfile.gettempdir()) / f"KPI_Global_Matriz_{per or 'Todos'}.pdf")

        def _do():
            raw = self._repo.exportar_pdf_bytes(periodo=per, puesto_id=pid)
            Path(out_path).write_bytes(raw)
            return {"path": out_path}

        self._run_bg("export_pdf", _do)

    def _abrir_archivo_exportado(self, path: str, kind: str) -> None:
        try:
            show_toast(self, f"{kind} generado correctamente.", level="success")
        except Exception:
            pass
        try:
            if sys.platform == "win32":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.run(["open", path], check=False)
            else:
                subprocess.run(["xdg-open", path], check=False)
        except Exception:
            pass

    # ── Estilizado Linear / Stripe Dual (Claro y Oscuro) ─────────────────────

    def apply_theme(self, _is_dark: bool = False) -> None:
        c = _theme_colors()
        self.setStyleSheet(
            f"QWidget {{ background-color: {c['canvas']}; color: {c['tp']}; }}"
            f"QLabel {{ color: {c['tp']}; background: transparent; }}"
            f"QWidget#kg_filt_bar, QWidget#kg_hist_filt {{ background: transparent; border: none; }}"
            f"QFrame#kg_detail_card, QFrame#kg_eval_ctx, QFrame#kg_eval_left_card, QFrame#kg_live_card, QFrame#kg_empty_card {{"
            f" background-color: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px; }}"
            f"QFrame#kg_erp_eval_card {{"
            f" background-color: {c['elevated']}; border: 1px solid {c['border']}; border-radius: 9px; }}"
            f"QFrame#kg_rubro_bar {{"
            f" background: transparent; border: none; border-bottom: 1px solid {c['divider']}; border-radius: 0px; }}"
            f"QFrame#kg_obs_card {{"
            f" background: transparent; border: none; border-top: 1px solid {c['divider']}; border-radius: 0px; }}"
            f"QFrame#kg_rubrica_card {{"
            f" background: transparent; border: none; border-top: 1px solid {c['divider']}; border-radius: 0px; }}"
            f"QFrame#kg_warn_banner {{"
            f" background-color: {c['amber_bg']}; border: 1px solid {c['border']}; border-radius: 8px; }}"
            f"QComboBox, QLineEdit, QDateEdit, QDoubleSpinBox, QPlainTextEdit {{"
            f" background-color: {c['inp']}; color: {c['tp']}; border: 1px solid {c['border']};"
            f" border-radius: 7px; padding: 4px 10px; font-size: 12px; }}"
            f"QComboBox:focus, QLineEdit:focus, QDateEdit:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{"
            f" border: 1.5px solid {c['tp']}; }}"
            f"QTableWidget {{ background-color: {c['surface']}; color: {c['tp']};"
            f" border: 1px solid {c['border']}; border-radius: 12px; outline: none; }}"
            f"QHeaderView::section {{ background-color: {c['elevated']}; color: {c['ts']};"
            f" border: none; border-bottom: 1px solid {c['border']}; padding: 8px 6px;"
            " font-size: 10.5px; font-weight: 700; letter-spacing: 0.5px; }"
            f"QTableWidget::item {{ border-bottom: 1px solid {c['divider']}; padding: 4px 6px; }}"
            f"QTableWidget::item:selected {{ background-color: {c['sel_bg']}; color: {c['tp']}; }}"
            f"QTabWidget::pane {{ border: none; border-top: 1px solid {c['border']}; background: transparent; margin-top: -1px; }}"
            f"QTabBar {{ background: transparent; border: none; }}"
            f"QTabBar::tab {{ background: transparent; color: {c['ts']}; border: none;"
            f" border-bottom: 2px solid transparent; padding: 8px 14px; margin-right: 4px;"
            " font-size: 12.5px; font-weight: 600; }"
            f"QTabBar::tab:hover {{ color: {c['tp']}; background: transparent; }}"
            f"QTabBar::tab:selected {{ color: {c['tp']}; background: transparent;"
            f" border-bottom: 2px solid {c['tp']}; font-weight: 700; }}"
            f"QPushButton {{ background-color: {c['surface']}; color: {c['tp']};"
            f" border: 1px solid {c['border']}; border-radius: 7px; padding: 0 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ border-color: {c['border_strong']}; background-color: {c['elevated']}; }}"
        )
        self._lbl_title.setStyleSheet(f"color: {c['tp']}; font-size: 20px; font-weight: 700; background: transparent;")
        self._lbl_subtitle.setStyleSheet(f"color: {c['ts']}; font-size: 12px; background: transparent;")
        if hasattr(self, "_lbl_warn_puestos"):
            self._lbl_warn_puestos.setStyleSheet(f"color: {c['amber_fg']}; font-size: 11.5px; font-weight: 600; border: none;")
        if hasattr(self, "_lbl_empty_sub"):
            self._lbl_empty_sub.setStyleSheet(f"color: {c['ts']}; font-size: 12.5px;")
        if hasattr(self, "_lbl_live_title"):
            self._lbl_live_title.setStyleSheet(f"color: {c['ts']}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
        if hasattr(self, "_lbl_other_puestos_hdr"):
            self._lbl_other_puestos_hdr.setStyleSheet(f"color: {c['ts']}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px; padding-top: 4px;")

        crimson_css = (
            "QPushButton { background-color: #C8102E; color: #FFFFFF; border: none;"
            " border-radius: 8px; padding: 0 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background-color: #A60D26; }"
            "QPushButton:disabled { background-color: #9CA3AF; }"
        )
        self._btn_new_eval.setStyleSheet(crimson_css)
        self._btn_e_save.setStyleSheet(crimson_css)
        if hasattr(self, "_btn_empty_definir"):
            self._btn_empty_definir.setStyleSheet(crimson_css)
        if hasattr(self, "_btn_adm_add_per"):
            self._btn_adm_add_per.setStyleSheet(crimson_css)
        if hasattr(self, "_btn_adm_import_xlsx"):
            self._btn_adm_import_xlsx.setStyleSheet(crimson_css)
        if hasattr(self, "_btn_del_save"):
            self._btn_del_save.setStyleSheet(crimson_css)
        if hasattr(self, "_tab_organigrama"):
            self._tab_organigrama.apply_theme()
        for chart_cls in (KpiTrendChartWidget, KpiBulletBarWidget, KpiPillarRingWidget):
            for cw in self.findChildren(chart_cls):
                try:
                    cw.apply_theme()
                except Exception:
                    pass
        self._refresh_eval_telemetria_box()

        for crd in (self._card_prom, self._card_mejor, self._card_cob, self._card_sem):
            crd.apply_theme()

        if self._tablero_data:
            self._apply_tablero_data(self._tablero_data)
        if self._estado_colab:
            self._render_eval_puesto_pills()
            self._render_eval_ramas_form()
        if self._historial_data:
            self._apply_historial_data(self._historial_data)
        self._render_admin_personal()
        self._render_admin_matriz_puesto()
        self._ajustar_columnas_tablero()

    def apply_responsive_profile(self, profile: str) -> None:
        """Adapta márgenes, tarjetas KPI, tabla ranking, Evaluar Personal y Organigrama al ancho activo."""
        from ui.responsive import ResponsiveProfile, get_density_tokens

        self._responsive_profile = profile
        is_compact = (profile == ResponsiveProfile.COMPACT)
        self._is_compact = is_compact
        tokens = get_density_tokens(profile)

        if hasattr(self, "_root_lay") and self._root_lay is not None:
            p = tokens["page_pad"]
            self._root_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._root_lay.setSpacing(6 if is_compact else 10)

        if hasattr(self, "_lbl_subtitle") and self._lbl_subtitle is not None:
            self._lbl_subtitle.setVisible(not is_compact)

        btn_h = 30 if is_compact else 34
        for attr in ("_btn_exp_pdf", "_btn_exp_xlsx", "_btn_new_eval"):
            b = getattr(self, attr, None)
            if b is not None:
                b.setFixedHeight(btn_h)

        if hasattr(self, "_tablero_lay") and self._tablero_lay is not None:
            self._tablero_lay.setSpacing(6 if is_compact else 10)
        if hasattr(self, "_tablero_filt_lay") and self._tablero_filt_lay is not None:
            self._tablero_filt_lay.setContentsMargins(0, 2, 0, 2)
            self._tablero_filt_lay.setSpacing(6 if is_compact else 8)
        for attr, w_c, w_s in (
            ("_cmb_t_periodo", 102, 118),
            ("_cmb_t_puesto", 128, 155),
            ("_cmb_t_area", 100, 118),
            ("_cmb_t_cobertura", 106, 122),
            ("_cmb_h_periodo", 105, 135),
            ("_cmb_h_colab", 135, 180),
            ("_cmb_h_puesto", 135, 180),
        ):
            w_cmb = getattr(self, attr, None)
            if w_cmb is not None:
                w_cmb.setMinimumWidth(w_c if is_compact else w_s)

        for crd in (
            getattr(self, "_card_prom", None),
            getattr(self, "_card_mejor", None),
            getattr(self, "_card_cob", None),
            getattr(self, "_card_sem", None),
        ):
            if crd is not None and hasattr(crd, "set_compact"):
                crd.set_compact(is_compact)

        if hasattr(self, "_detail_card") and self._detail_card is not None:
            self._detail_card.setMinimumWidth(315 if is_compact else 360)
            self._detail_card.setMaximumWidth(460 if is_compact else 620)
        if hasattr(self, "_tab_tablero_split") and self._tab_tablero_split is not None:
            if is_compact:
                self._tab_tablero_split.setStretchFactor(0, 62)
                self._tab_tablero_split.setStretchFactor(1, 38)
                self._tab_tablero_split.setSizes([720, 430])
            else:
                self._tab_tablero_split.setStretchFactor(0, 60)
                self._tab_tablero_split.setStretchFactor(1, 40)
                self._tab_tablero_split.setSizes([760, 510])

        # Reacomodo de cabecera Evaluar Personal (2 filas en COMPACT, 1 fila compacta en STANDARD/ULTRAWIDE)
        if hasattr(self, "_eval_hdr_grid") and self._eval_hdr_grid is not None:
            grid = self._eval_hdr_grid
            ctx_ws = [
                getattr(self, "_cmb_e_colab", None),
                getattr(self, "_cmb_e_periodo", None),
                getattr(self, "_date_e", None),
                getattr(self, "_inp_e_folio", None),
                getattr(self, "_eval_ctx_right", None),
            ]
            for cw in ctx_ws:
                if cw is not None:
                    grid.removeWidget(cw)
            if is_compact:
                if ctx_ws[0] is not None:
                    grid.addWidget(ctx_ws[0], 0, 0, 1, 2)
                if ctx_ws[1] is not None:
                    grid.addWidget(ctx_ws[1], 0, 2, 1, 1)
                if ctx_ws[2] is not None:
                    grid.addWidget(ctx_ws[2], 0, 3, 1, 1)
                if ctx_ws[3] is not None:
                    grid.addWidget(ctx_ws[3], 1, 0, 1, 2)
                if ctx_ws[4] is not None:
                    grid.addWidget(ctx_ws[4], 1, 2, 1, 2)
                grid.setColumnStretch(0, 1)
                grid.setColumnStretch(1, 0)
                grid.setColumnStretch(2, 0)
                grid.setColumnStretch(3, 1)
                grid.setColumnStretch(4, 0)
            else:
                for ci, cw in enumerate(ctx_ws):
                    if cw is not None:
                        grid.addWidget(cw, 0, ci, 1, 1)
                grid.setColumnStretch(0, 0)
                grid.setColumnStretch(1, 0)
                grid.setColumnStretch(2, 0)
                grid.setColumnStretch(3, 0)
                grid.setColumnStretch(4, 1)

        if hasattr(self, "_live_card") and self._live_card is not None:
            self._live_card.setMinimumWidth(300 if is_compact else 320)
            self._live_card.setMaximumWidth(400 if is_compact else 420)
        if hasattr(self, "_eval_split") and self._eval_split is not None:
            if is_compact:
                self._eval_split.setStretchFactor(0, 66)
                self._eval_split.setStretchFactor(1, 34)
                self._eval_split.setSizes([760, 390])
            else:
                self._eval_split.setStretchFactor(0, 68)
                self._eval_split.setStretchFactor(1, 32)
                self._eval_split.setSizes([860, 400])

        if hasattr(self, "_tab_organigrama") and self._tab_organigrama is not None:
            if hasattr(self._tab_organigrama, "apply_responsive_profile"):
                self._tab_organigrama.apply_responsive_profile(profile)

        self._ajustar_columnas_tablero()
        if self._selected_ranking_row is not None:
            self._render_detail_panel()
        QTimer.singleShot(0, self._ajustar_columnas_tablero)
