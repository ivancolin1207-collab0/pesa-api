# -*- coding: utf-8 -*-
"""
kpi_charts.py — Gráficas ejecutivas 100% nativas con QPainter (PyQt6).

Cero dependencias externas pesadas (sin matplotlib/seaborn).
Incluye:
  - KpiTrendChartWidget: curva de tendencia histórica a 6 meses + banda objetivo + tooltip interactivo.
  - KpiBulletBarWidget: barra tipo bullet Real vs. Meta con fuente (AUTO/META/NR) y manejo 'Sin muestra'.
  - KpiPillarRingWidget: anillo circular de cumplimiento ponderado 3 pilares + % datos duros.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QSizePolicy, QToolTip, QWidget

logger = logging.getLogger(__name__)


def _is_dark_theme() -> bool:
    try:
        from ui.theme import theme_manager
        prop = getattr(theme_manager, "is_dark", False)
        return bool(prop() if callable(prop) else prop)
    except Exception:
        return False


def _chart_tokens(is_dark: Optional[bool] = None) -> dict[str, str]:
    d = _is_dark_theme() if is_dark is None else bool(is_dark)
    if d:
        return {
            "card": "#151922",
            "surface": "#1C2230",
            "track": "#232938",
            "grid": "#232938",
            "border": "#2E3648",
            "text": "#F3F4F6",
            "sub": "#9CA3AF",
            "muted": "#6B7280",
            "green": "#30D158",
            "amber": "#FBBF24",
            "red": "#F87171",
            "cobalt": "#60A5FA",
            "brand": "#F43F5E",
            "pill_auto_bg": "#172554",
            "pill_auto_fg": "#93C5FD",
            "pill_meta_bg": "#1F2937",
            "pill_meta_fg": "#CBD5E1",
            "pill_nr_bg": "#232938",
            "pill_nr_fg": "#9CA3AF",
        }
    return {
        "card": "#FFFFFF",
        "surface": "#F8FAFC",
        "track": "#EEF2F6",
        "grid": "#E6E8EF",
        "border": "#E6E8EF",
        "text": "#111827",
        "sub": "#64748B",
        "muted": "#94A3B8",
        "green": "#16A34A",
        "amber": "#D97706",
        "red": "#DC2626",
        "cobalt": "#2563EB",
        "brand": "#C8102E",
        "pill_auto_bg": "#EFF6FF",
        "pill_auto_fg": "#1D4ED8",
        "pill_meta_bg": "#F1F5F9",
        "pill_meta_fg": "#334155",
        "pill_nr_bg": "#F8FAFC",
        "pill_nr_fg": "#64748B",
    }


def _sem_hex(sem: str, val_pct: Optional[float], tok: dict[str, str]) -> str:
    s = str(sem or "").strip().upper()
    if s == "VERDE":
        return tok["green"]
    if s == "AMARILLO":
        return tok["amber"]
    if s == "ROJO":
        return tok["red"]
    if val_pct is not None:
        if val_pct >= 90.0:
            return tok["green"]
        if val_pct >= 75.0:
            return tok["amber"]
        return tok["red"]
    return tok["muted"]


def _short_month_label(periodo: str) -> str:
    p = str(periodo or "").strip()
    if len(p) >= 7 and p[4] == "-":
        meses = {
            "01": "Ene", "02": "Feb", "03": "Mar", "04": "Abr",
            "05": "May", "06": "Jun", "07": "Jul", "08": "Ago",
            "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dic",
        }
        return meses.get(p[5:7], p[2:])
    return p[:6]


class KpiTrendChartWidget(QWidget):
    """Gráfica de tendencia histórica a 6 meses con curva suavizada y tooltip interactivo."""

    def __init__(self, height_px: int = 130, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._points: list[dict[str, Any]] = []
        self._meta_pct: float = 90.0
        self._hover_idx: int = -1
        self._node_positions: list[tuple[int, QPointF]] = []
        self._compact: bool = False
        self._base_height_px: int = max(118, int(height_px))
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(118)
        self.setFixedHeight(self._base_height_px)

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        self.setFixedHeight(min(122, self._base_height_px) if self._compact else self._base_height_px)
        self.update()

    def apply_theme(self, _is_dark: bool = False) -> None:
        self.update()

    def set_series(self, points: list[dict[str, Any]], meta_pct: float = 90.0) -> None:
        self._points = [dict(pt) for pt in (points or []) if isinstance(pt, dict)][-6:]
        self._meta_pct = max(0.0, min(100.0, float(meta_pct or 90.0)))
        self._hover_idx = -1
        self.update()

    def leaveEvent(self, _event) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(_event)

    def mouseMoveEvent(self, event) -> None:
        if not self._node_positions:
            return
        pos = event.position()
        best_idx = -1
        best_dist = 24.0
        for idx, pt in self._node_positions:
            dist = abs(pos.x() - pt.x())
            if dist <= best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx != self._hover_idx:
            self._hover_idx = best_idx
            self.update()
        if best_idx >= 0 and best_idx < len(self._points):
            row = self._points[best_idx]
            per = str(row.get("periodo") or "")
            c_val = row.get("cumplimiento")
            c_txt = f"{float(c_val):.1f}%" if c_val is not None else "Sin evaluación"
            erp = row.get("score_erp")
            num = row.get("score_numerico")
            comp = row.get("score_comp")
            e_txt = f"{float(erp):.1f}%" if erp is not None else "—"
            n_txt = f"{float(num):.1f}%" if num is not None else "—"
            k_txt = f"{float(comp):.1f}%" if comp is not None else "—"
            tip = (
                f"<b>{per}</b> · Global: <b>{c_txt}</b><br>"
                f"ERP Auto: {e_txt} · Real/Meta: {n_txt} · Comp NR: {k_txt}"
            )
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def paintEvent(self, _event) -> None:
        tok = _chart_tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        if w < 80 or h < 60:
            p.end()
            return

        # Contenedor limpio
        p.setPen(QPen(QColor(tok["border"]), 1.0))
        p.setBrush(QColor(tok["surface"]))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 10.0, 10.0)

        # Cabecera interna
        f_title = QFont(self.font())
        f_title.setPointSizeF(7.8 if self._compact else 8.2)
        f_title.setBold(True)
        p.setFont(f_title)
        p.setPen(QColor(tok["sub"]))
        p.drawText(QRectF(12, 6, w - 110, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "TENDENCIA HISTÓRICA (6M)")

        meta_lbl = f"Meta {self._meta_pct:.0f}%"
        f_meta = QFont(self.font())
        f_meta.setPointSizeF(7.5)
        f_meta.setBold(True)
        p.setFont(f_meta)
        p.setPen(QColor(tok["green"]))
        p.drawText(QRectF(w - 96, 6, 84, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   meta_lbl)

        # Área gráfica
        left = 34.0
        right = w - 14.0
        top = 28.0
        bottom = h - 24.0
        pw = max(10.0, right - left)
        ph = max(10.0, bottom - top)

        f_ax = QFont(self.font())
        f_ax.setPointSizeF(7.5)
        p.setFont(f_ax)

        # Rejilla horizontal 0 / 50 / 100
        for tick in (0, 50, 100):
            y = bottom - (tick / 100.0) * ph
            p.setPen(QPen(QColor(tok["grid"]), 1.0))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor(tok["muted"]))
            p.drawText(QRectF(2, y - 7, left - 6, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{tick}")

        # Línea punteada de Meta
        y_meta = bottom - (self._meta_pct / 100.0) * ph
        pen_meta = QPen(QColor(tok["green"]), 1.1, Qt.PenStyle.DashLine)
        p.setPen(pen_meta)
        p.drawLine(QPointF(left, y_meta), QPointF(right, y_meta))

        self._node_positions = []
        n = len(self._points)
        if n == 0:
            p.setPen(QColor(tok["muted"]))
            p.drawText(QRectF(left, top, pw, ph), Qt.AlignmentFlag.AlignCenter, "Sin histórico disponible")
            p.end()
            return

        x_step = pw / max(1, n - 1) if n > 1 else 0.0
        xs = [left + (pw * 0.5 if n == 1 else i * x_step) for i in range(n)]

        # Etiquetas eje X
        p.setPen(QColor(tok["sub"]))
        for i, row in enumerate(self._points):
            lbl = _short_month_label(str(row.get("periodo") or ""))
            cx = xs[i]
            p.drawText(QRectF(cx - 22, bottom + 4, 44, 16), Qt.AlignmentFlag.AlignCenter, lbl)

        # Extraer segmentos contiguos con datos válidos
        valid_pts: list[tuple[int, QPointF, float]] = []
        segments: list[list[tuple[int, QPointF, float]]] = []
        cur_seg: list[tuple[int, QPointF, float]] = []
        for i, row in enumerate(self._points):
            raw_v = row.get("cumplimiento")
            if raw_v is None:
                if cur_seg:
                    segments.append(cur_seg)
                    cur_seg = []
                # Guardar posición neutra en eje base para permitir tooltip
                self._node_positions.append((i, QPointF(xs[i], bottom)))
                continue
            val = max(0.0, min(105.0, float(raw_v)))
            y = bottom - (min(100.0, val) / 100.0) * ph
            qpt = QPointF(xs[i], y)
            self._node_positions.append((i, qpt))
            valid_pts.append((i, qpt, val))
            cur_seg.append((i, qpt, val))
        if cur_seg:
            segments.append(cur_seg)

        if not valid_pts:
            p.setPen(QColor(tok["muted"]))
            p.drawText(QRectF(left, top, pw, ph), Qt.AlignmentFlag.AlignCenter, "Sin evaluaciones en los últimos 6 meses")
            p.end()
            return

        line_col = QColor(tok["cobalt"])
        for seg in segments:
            if len(seg) >= 2:
                area_path = QPainterPath()
                area_path.moveTo(seg[0][1].x(), bottom)
                for _idx, qpt, _v in seg:
                    area_path.lineTo(qpt)
                area_path.lineTo(seg[-1][1].x(), bottom)
                area_path.closeSubpath()

                grad = QLinearGradient(0.0, top, 0.0, bottom)
                c_top = QColor(line_col)
                c_top.setAlpha(60)
                c_bot = QColor(line_col)
                c_bot.setAlpha(4)
                grad.setColorAt(0.0, c_top)
                grad.setColorAt(1.0, c_bot)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(grad)
                p.drawPath(area_path)

                line_path = QPainterPath()
                line_path.moveTo(seg[0][1])
                for _idx, qpt, _v in seg[1:]:
                    line_path.lineTo(qpt)
                p.setPen(QPen(line_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(line_path)

        # Nodos
        for idx, qpt, val in valid_pts:
            ncol = QColor(_sem_hex("", val, tok))
            is_hov = (idx == self._hover_idx)
            if is_hov:
                halo = QColor(ncol)
                halo.setAlpha(58)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(qpt, 7.5, 7.5)
            p.setPen(QPen(QColor(tok["card"]), 1.6))
            p.setBrush(ncol)
            r = 4.5 if is_hov else 3.5
            p.drawEllipse(qpt, r, r)

        p.end()


class KpiBulletBarWidget(QWidget):
    """Barra tipo Bullet horizontal para indicadores AUTO_ERP, Metas Numéricas o Pilares."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._titulo: str = "Indicador"
        self._valor_pct: Optional[float] = None
        self._meta_pct: float = 95.0
        self._detalle_texto: str = ""
        self._sin_muestra: bool = False
        self._badge_fuente: str = "AUTO"
        self._compact: bool = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(42)
        self.setFixedHeight(50)

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        self.setFixedHeight(44 if self._compact else 50)
        self.update()

    def apply_theme(self, _is_dark: bool = False) -> None:
        self.update()

    def set_indicator(
        self,
        titulo: str,
        valor_pct: Optional[float],
        meta_pct: float = 95.0,
        detalle_texto: str = "",
        sin_muestra: bool = False,
        badge_fuente: str = "AUTO",
    ) -> None:
        self._titulo = str(titulo or "Indicador")
        self._valor_pct = None if (valor_pct is None or sin_muestra) else max(0.0, min(100.0, float(valor_pct)))
        self._meta_pct = max(0.0, min(100.0, float(meta_pct if meta_pct is not None else 95.0)))
        self._detalle_texto = str(detalle_texto or "").strip()
        self._sin_muestra = bool(sin_muestra)
        self._badge_fuente = str(badge_fuente or "AUTO").strip().upper()
        tip = f"<b>{self._titulo}</b>"
        if self._sin_muestra or self._valor_pct is None:
            tip += " — Sin muestra en el periodo (no penaliza; peso redistribuido)"
        else:
            tip += f" — Resultado: <b>{self._valor_pct:.1f}%</b> · Meta: {self._meta_pct:.0f}%"
        if self._detalle_texto:
            tip += f"<br>{self._detalle_texto}"
        self.setToolTip(tip)
        self.update()

    def paintEvent(self, _event) -> None:
        tok = _chart_tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        if w < 60 or h < 28:
            p.end()
            return

        # 1. Badge fuente izquierda ('AUTO', 'META', 'NR')
        src = self._badge_fuente[:6]
        if src == "AUTO":
            p_bg, p_fg = tok["pill_auto_bg"], tok["pill_auto_fg"]
        elif src == "META":
            p_bg, p_fg = tok["pill_meta_bg"], tok["pill_meta_fg"]
        else:
            p_bg, p_fg = tok["pill_nr_bg"], tok["pill_nr_fg"]

        f_badge = QFont(self.font())
        f_badge.setPointSizeF(7.2)
        f_badge.setBold(True)
        p.setFont(f_badge)
        fm_b = QFontMetrics(f_badge)
        bw = max(34.0, float(fm_b.horizontalAdvance(src) + 12))
        badge_rect = QRectF(0.0, 2.0, bw, 16.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(p_bg))
        p.drawRoundedRect(badge_rect, 5.0, 5.0)
        p.setPen(QColor(p_fg))
        p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, src)

        # 2. Valor a la derecha
        f_val = QFont(self.font())
        f_val.setPointSizeF(8.8)
        f_val.setBold(True)
        p.setFont(f_val)
        fm_v = QFontMetrics(f_val)
        if self._sin_muestra or self._valor_pct is None:
            val_txt = "Sin muestra"
            val_col = QColor(tok["muted"])
        else:
            val_txt = f"{self._valor_pct:.1f}%"
            if self._valor_pct >= self._meta_pct:
                val_col = QColor(tok["green"])
            elif self._valor_pct >= max(70.0, self._meta_pct - 15.0):
                val_col = QColor(tok["amber"])
            else:
                val_col = QColor(tok["red"])

        meta_txt = f" / {self._meta_pct:.0f}%"
        f_meta = QFont(self.font())
        f_meta.setPointSizeF(7.6)
        fm_m = QFontMetrics(f_meta)
        val_w = float(fm_v.horizontalAdvance(val_txt) + fm_m.horizontalAdvance(meta_txt) + 8)

        # Título entre badge y valor
        f_t = QFont(self.font())
        f_t.setPointSizeF(8.6)
        f_t.setBold(True)
        p.setFont(f_t)
        fm_t = QFontMetrics(f_t)
        title_x = bw + 8.0
        title_max_w = max(40.0, w - title_x - val_w)
        elided_title = fm_t.elidedText(self._titulo, Qt.TextElideMode.ElideRight, int(title_max_w))
        p.setPen(QColor(tok["text"]))
        p.drawText(QRectF(title_x, 1.0, title_max_w, 18.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        # Dibujar valor + /meta
        p.setFont(f_meta)
        meta_w = float(fm_m.horizontalAdvance(meta_txt))
        p.setPen(QColor(tok["muted"]))
        p.drawText(QRectF(w - meta_w, 1.0, meta_w, 18.0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, meta_txt)
        p.setFont(f_val)
        p.setPen(val_col)
        p.drawText(QRectF(w - val_w, 1.0, val_w - meta_w, 18.0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, val_txt)

        # 3. Pista bullet horizontal + marcador de meta
        bar_y = 23.0
        bar_h = 7.0
        track_rect = QRectF(0.0, bar_y, w, bar_h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(tok["track"]))
        p.drawRoundedRect(track_rect, 3.5, 3.5)

        if not self._sin_muestra and self._valor_pct is not None and self._valor_pct > 0.0:
            fill_w = max(6.0, w * (self._valor_pct / 100.0))
            p.setBrush(val_col)
            p.drawRoundedRect(QRectF(0.0, bar_y, fill_w, bar_h), 3.5, 3.5)

        # Línea vertical Meta
        mx = max(2.0, min(w - 2.0, w * (self._meta_pct / 100.0)))
        p.setPen(QPen(QColor(tok["text"]), 1.6))
        p.drawLine(QPointF(mx, bar_y - 2.0), QPointF(mx, bar_y + bar_h + 2.0))

        # 4. Detalle sutil inferior
        if h >= 44 and self._detalle_texto:
            f_sub = QFont(self.font())
            f_sub.setPointSizeF(7.6)
            p.setFont(f_sub)
            fm_s = QFontMetrics(f_sub)
            elided_sub = fm_s.elidedText(self._detalle_texto, Qt.TextElideMode.ElideRight, int(w))
            p.setPen(QColor(tok["sub"]))
            p.drawText(QRectF(0.0, bar_y + bar_h + 3.0, w, 15.0),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_sub)

        p.end()


class KpiPillarRingWidget(QWidget):
    """Anillo circular de cumplimiento ponderado compatible con set_value y set_pillar_data."""

    def __init__(self, size_px: int = 116, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._pct: float = 0.0
        self._promedio_5: float = 0.0
        self._sem: str = "SIN_DATOS"
        self._sub_txt: str = ""
        self._score_erp: Optional[float] = None
        self._score_numerico: Optional[float] = None
        self._score_comp: Optional[float] = None
        self._pct_datos_duros: float = 0.0
        self.setFixedSize(int(size_px), int(size_px))

    def apply_theme(self, _is_dark: bool = False) -> None:
        self.update()

    def set_value(self, pct: float, sub_txt: str = "", sem: str = "SIN_DATOS") -> None:
        self._pct = max(0.0, min(100.0, float(pct or 0.0)))
        self._sub_txt = str(sub_txt or "")
        self._sem = str(sem or "SIN_DATOS")
        self._score_erp = None
        self._score_numerico = None
        self._score_comp = None
        self._pct_datos_duros = 0.0
        self.update()

    def set_pillar_data(
        self,
        cumplimiento: float,
        promedio_5: float = 0.0,
        semaforo: str = "SIN_DATOS",
        score_erp: Optional[float] = None,
        score_numerico: Optional[float] = None,
        score_comp: Optional[float] = None,
        pct_datos_duros: float = 0.0,
        label_sub: str = "",
    ) -> None:
        self._pct = max(0.0, min(100.0, float(cumplimiento or 0.0)))
        self._promedio_5 = float(promedio_5 or 0.0)
        self._sem = str(semaforo or "SIN_DATOS")
        self._score_erp = score_erp
        self._score_numerico = score_numerico
        self._score_comp = score_comp
        self._pct_datos_duros = max(0.0, min(100.0, float(pct_datos_duros or 0.0)))
        if label_sub:
            self._sub_txt = str(label_sub)
        elif self._promedio_5 > 0:
            self._sub_txt = f"{self._promedio_5:.2f} / 5"
        elif self._pct_datos_duros > 0:
            self._sub_txt = f"{self._pct_datos_duros:.0f}% duros"
        else:
            self._sub_txt = ""
        parts = [f"Cumplimiento Global: {self._pct:.1f}%"]
        if score_erp is not None:
            parts.append(f"ERP Auto: {float(score_erp):.1f}%")
        if score_numerico is not None:
            parts.append(f"Real/Meta: {float(score_numerico):.1f}%")
        if score_comp is not None:
            parts.append(f"Competencias: {float(score_comp):.1f}%")
        if self._pct_datos_duros > 0:
            parts.append(f"Índice Datos Duros: {self._pct_datos_duros:.0f}%")
        self.setToolTip(" | ".join(parts))
        self.update()

    def paintEvent(self, _event) -> None:
        tok = _chart_tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        outer_pad = 10.0
        rect = QRectF(outer_pad, outer_pad, w - 2 * outer_pad, h - 2 * outer_pad)
        col = QColor(_sem_hex(self._sem, self._pct if self._sem != "SIN_DATOS" else None, tok))

        # Anillo base
        p.setPen(QPen(QColor(tok["track"]), 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 0, 360 * 16)

        # Anillo sutil interior con % de datos duros si existen pilares automáticos/numéricos
        if self._pct_datos_duros > 0.0 and w >= 88:
            inner_pad = 19.0
            in_rect = QRectF(inner_pad, inner_pad, w - 2 * inner_pad, h - 2 * inner_pad)
            p.setPen(QPen(QColor(tok["grid"]), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(in_rect, 0, 360 * 16)
            p.setPen(QPen(QColor(tok["cobalt"]), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span_duros = -int(round(360.0 * 16.0 * (self._pct_datos_duros / 100.0)))
            p.drawArc(in_rect, 90 * 16, span_duros)

        # Arco principal cumplimiento
        if self._pct > 0.0 or self._sem != "SIN_DATOS":
            span = -int(round(360.0 * 16.0 * (min(100.0, self._pct) / 100.0)))
            p.setPen(QPen(col, 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, span)

        # Texto central
        f_big = QFont(self.font())
        f_big.setPointSizeF(14.5 if w >= 100 else 11.5)
        f_big.setBold(True)
        p.setFont(f_big)
        p.setPen(QColor(tok["text"]))
        main_txt = f"{self._pct:.1f}%" if (self._pct > 0.0 or self._sem != "SIN_DATOS") else "—"
        if self._sub_txt:
            p.drawText(QRectF(0, h * 0.24, w, h * 0.34), Qt.AlignmentFlag.AlignCenter, main_txt)
            f_sub = QFont(self.font())
            f_sub.setPointSizeF(7.8 if w >= 100 else 7.0)
            f_sub.setBold(True)
            p.setFont(f_sub)
            p.setPen(QColor(tok["sub"]))
            p.drawText(QRectF(8, h * 0.56, w - 16, h * 0.24), Qt.AlignmentFlag.AlignCenter, self._sub_txt)
        else:
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, main_txt)
        p.end()
