"""
main_window.py — Ventana principal Servicios PESA v2.0
Diseño Apple Human Interface Guidelines — Sidebar blanco minimalista.

Layout:
    ┌──────────────────┬──────────────────────────────────────────┐
    │  Sidebar  (220px)│  Header (breadcrumb + acciones)          │
    │  ─────────────── ├──────────────────────────────────────────┤
    │  Logo            │                                          │
    │  ─────────────── │   Área de Contenido (QStackedWidget)     │
    │  Navegación      │   Fondo: #F5F5F7                         │
    │  (filtrada RBAC) │                                          │
    │  ─────────────── │                                          │
    │  [chip usuario]  │                                          │
    │  ● BD Conectada  │                                          │
    └──────────────────┴──────────────────────────────────────────┘
    │                     Status Bar (24px)                        │
    └──────────────────────────────────────────────────────────────┘
"""
from __future__ import annotations

import logging
import os
import time
from typing import Optional

from PyQt6.QtCore    import QObject, QRunnable, Qt, QThreadPool, QTimer, QPropertyAnimation, QEasingCurve, QParallelAnimationGroup, QPointF, QRectF, pyqtSignal
from PyQt6.QtGui     import QFont, QColor, QPainter, QPen, QPainterPath, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QPushButton, QLabel, QStackedWidget, QStatusBar,
    QFrame, QMessageBox, QSizePolicy, QScrollArea, QBoxLayout,
    QApplication, QTabWidget, QSystemTrayIcon,
)

from config import APP_NAME, APP_VERSION, WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT
from ui.responsive import (
    ResponsiveProfile,
    clamp_window_to_screen,
    get_density_tokens,
    install_global_dialog_fitter,
    responsive_manager,
)

logger = logging.getLogger(__name__)

# ─── Importar sesión (con fallback si no está listo aún) ─────────────────────
try:
    from auth.session_context import session as _session
    _HAS_SESSION = True
except ImportError:
    _HAS_SESSION = False
    _session = None

# ─── Carga diferida (Lazy Loading) de todas las vistas ────────────────────────
# Evita importar módulos de UI pesados al arranque; se importan bajo demanda en _create_page.
DashboardWidget = None
BatchGeneratorWidget = None
OSFormWidget = None
LPFormWidget = None
LVFormWidget = None
RecepcionWidget = None
ControlRecepcionTab = None
ScannerWidget = None
CatalogosWidget = None
ConfiguracionWidget = None


# ─── Definición del menú corporativo (iconos vectoriales QPainter, sin emojis) ─
_NAV_ITEMS: list[tuple[str, str, str, str, list[str]]] = [
    ("dashboard",         "dashboard",         "Dashboard",            "Tablero y resumen de actividad",                 ["admin", "logistica", "servicio", "recepcion"]),
    ("dashboard_cca",     "dashboard_cca",     "Dashboard CCA",        "Control y confirmación de calibraciones CCA",    ["admin"]),
    ("dashboard_vendedores", "dashboard_vendedores", "Dashboard Vendedores", "Seguimiento interno de formatos por vendedor solicitante", ["admin", "recepcion", "logistica"]),
    ("control_recepcion", "control_recepcion", "Control de Recepción", "Control operativo de facturación, B&S y escaneo", ["admin", "recepcion"]),
    ("kpi_calidad",       "kpi_calidad",       "KPI Revisión Formatos", "Auditoría visual de PDFs y calidad por técnico", ["admin"]),
    ("kpi_global",        "kpi_global",        "KPI Global",           "Evaluación de desempeño global del personal",      ["admin", "logistica", "recepcion"]),
    ("informes_ajuste",   "informes_ajuste",   "Informes de Ajuste",   "Informes NOM-010-SCFI-1994, revisión y envío PDF", ["admin", "logistica", "recepcion", "servicio", "calibrador", "inspector"]),
    ("basculas_celdas",   "basculas_celdas",   "Básculas y Celdas",    "Expediente de plataformas, celdas y revisiones RE/OSOCC", ["admin", "logistica", "recepcion", "servicio", "calibrador", "inspector"]),
    ("mi_firma",          "mi_firma",          "Mi Firma",             "Gestionar firma registrada en servidor",         ["admin", "logistica", "recepcion", "servicio", "calibrador", "inspector"]),
    ("lote",              "lote",              "Generar Formatos",     "Asistente de generación de OS, RMA y RE",        ["admin", "logistica"]),
    ("buscar_os",         "buscar_os",         "Buscar / Historial",   "Buscar, editar y consultar órdenes",             ["admin", "logistica", "recepcion", "calibrador", "inspector"]),
    ("escaneos",          "escaneos",          "Adjuntar Escaneo",     "Adjuntar formato físico escaneado",              ["admin", "logistica", "servicio", "recepcion"]),
    ("catalogos",         "catalogos",         "Catálogos",            "Clientes, técnicos, básculas y patrones",        ["admin", "logistica", "recepcion"]),
    ("configuracion",     "configuracion",     "Configuración",        "Conexión a BD y ajustes del sistema",            ["admin"]),
]

_NAV_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("operacion",  "OPERACIÓN",         ("dashboard", "dashboard_cca", "dashboard_vendedores", "control_recepcion", "lote", "escaneos", "buscar_os")),
    ("metrologia", "METROLOGÍA Y KPIs", ("informes_ajuste", "kpi_calidad", "kpi_global", "basculas_celdas")),
    ("sistema",    "SISTEMA",           ("mi_firma", "catalogos", "configuracion")),
)

_ICON_MAP: dict[str, str] = {k: k for k, *_ in _NAV_ITEMS}


class VectorNavIcon(QWidget):
    """Dibuja iconos vectoriales geométricos limpios (1.7px) para navegación corporativa."""

    def __init__(self, icon_key: str, color: str = "#6B7280", parent=None, bg_fill: Optional[str] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._key = icon_key
        self._color = QColor(color)
        self._bg_fill = bg_fill
        self.setFixedSize(20, 20)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_color(self, hex_color: str, bg_fill: Optional[str] = None) -> None:
        self._color = QColor(hex_color)
        if bg_fill is not None:
            self._bg_fill = bg_fill
        self.update()

    @staticmethod
    def _dl(p: QPainter, x1: float, y1: float, x2: float, y2: float) -> None:
        """Traza una línea vectorial usando QPointF explícito (compatible 100% con PyQt6)."""
        p.drawLine(QPointF(float(x1), float(y1)), QPointF(float(x2), float(y2)))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(self._color, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        k = self._key
        dl = self._dl

        if k == "dashboard":
            p.drawRoundedRect(QRectF(2.5, 2.5, 6.2, 6.2), 1.5, 1.5)
            p.drawRoundedRect(QRectF(11.3, 2.5, 6.2, 6.2), 1.5, 1.5)
            p.drawRoundedRect(QRectF(2.5, 11.3, 6.2, 6.2), 1.5, 1.5)
            p.drawRoundedRect(QRectF(11.3, 11.3, 6.2, 6.2), 1.5, 1.5)
        elif k == "dashboard_cca":
            # Sello / certificado metrológico con verificación CCA
            p.drawRoundedRect(QRectF(2.8, 3.0, 14.4, 14.0), 2.4, 2.4)
            dl(p, 6.2, 10.2, 9.0, 13.0)
            dl(p, 9.0, 13.0, 14.2, 7.0)
        elif k == "dashboard_vendedores":
            # Maletín comercial minimalista (uso interno vendedores)
            p.drawRoundedRect(QRectF(2.6, 5.8, 14.8, 11.2), 2.2, 2.2)
            p.drawRoundedRect(QRectF(7.0, 3.0, 6.0, 2.8), 1.0, 1.0)
            dl(p, 2.8, 10.5, 17.2, 10.5)
            dl(p, 9.2, 10.5, 10.8, 10.5)
        elif k == "mi_firma":
            path = QPainterPath()
            path.moveTo(3.0, 16.5)
            path.lineTo(6.5, 15.5)
            path.lineTo(15.8, 6.2)
            path.lineTo(13.8, 4.2)
            path.lineTo(4.5, 13.5)
            path.closeSubpath()
            p.drawPath(path)
            dl(p, 3.0, 17.0, 17.0, 17.0)
        elif k == "lote":
            p.drawRoundedRect(QRectF(4.0, 2.5, 11.0, 14.0), 1.8, 1.8)
            dl(p, 7.0, 7.0, 12.0, 7.0)
            dl(p, 7.0, 10.0, 12.0, 10.0)
            dl(p, 7.0, 13.0, 10.0, 13.0)
        elif k == "buscar_os":
            p.drawEllipse(QRectF(3.0, 3.0, 10.5, 10.5))
            dl(p, 12.2, 12.2, 16.8, 16.8)
        elif k in ("recepcion_os", "control_recepcion"):
            p.drawRoundedRect(QRectF(3.0, 3.5, 14.0, 13.0), 2.0, 2.0)
            dl(p, 3.0, 11.5, 7.0, 11.5)
            dl(p, 13.0, 11.5, 17.0, 11.5)
            dl(p, 7.2, 8.2, 9.5, 10.5)
            dl(p, 9.5, 10.5, 13.2, 6.5)
        elif k == "escaneos":
            dl(p, 3.0, 6.5, 3.0, 3.5)
            dl(p, 3.0, 3.5, 6.0, 3.5)
            dl(p, 14.0, 3.5, 17.0, 3.5)
            dl(p, 17.0, 3.5, 17.0, 6.5)
            dl(p, 3.0, 13.5, 3.0, 16.5)
            dl(p, 3.0, 16.5, 6.0, 16.5)
            dl(p, 14.0, 16.5, 17.0, 16.5)
            dl(p, 17.0, 16.5, 17.0, 13.5)
            dl(p, 4.5, 10.0, 15.5, 10.0)
        elif k == "basculas_celdas":
            # Plataforma de báscula + celda
            dl(p, 3.0, 14.5, 17.0, 14.5)
            p.drawRoundedRect(QRectF(4.2, 11.2, 11.6, 3.3), 1.0, 1.0)
            dl(p, 10.0, 11.2, 10.0, 6.2)
            p.drawRoundedRect(QRectF(6.0, 3.2, 8.0, 3.0), 1.0, 1.0)
        elif k == "informes_ajuste":
            p.drawRoundedRect(QRectF(4.0, 2.5, 12.0, 15.0), 2.0, 2.0)
            dl(p, 6.8, 7.0, 13.2, 7.0)
            dl(p, 6.8, 10.2, 13.2, 10.2)
            dl(p, 6.8, 13.4, 10.8, 13.4)
        elif k == "kpi_calidad":
            p.drawRoundedRect(QRectF(2.8, 2.8, 14.4, 14.4), 2.2, 2.2)
            dl(p, 6.5, 13.5, 6.5, 10.2)
            dl(p, 10.0, 13.5, 10.0, 6.8)
            dl(p, 13.5, 13.5, 13.5, 8.6)
        elif k == "kpi_global":
            # Anillo de evaluación global + indicador central
            p.drawEllipse(QRectF(2.8, 2.8, 14.4, 14.4))
            p.drawArc(QRectF(5.6, 5.6, 8.8, 8.8), int(45 * 16), int(270 * 16))
            dl(p, 10.0, 10.0, 13.6, 6.4)
        elif k == "catalogos":
            p.drawEllipse(QRectF(3.5, 3.0, 13.0, 4.2))
            dl(p, 3.5, 5.1, 3.5, 14.8)
            dl(p, 16.5, 5.1, 16.5, 14.8)
            p.drawArc(QRectF(3.5, 8.2, 13.0, 4.2), int(180 * 16), int(180 * 16))
            p.drawArc(QRectF(3.5, 12.6, 13.0, 4.2), int(180 * 16), int(180 * 16))
        elif k == "configuracion":
            from ui.theme import PALETTE as _P
            dl(p, 3.0, 6.0, 17.0, 6.0)
            dl(p, 3.0, 10.0, 17.0, 10.0)
            dl(p, 3.0, 14.0, 17.0, 14.0)
            p.setBrush(QColor(self._bg_fill or _P["surface"]))
            p.drawEllipse(QRectF(6.0, 4.2, 3.6, 3.6))
            p.drawEllipse(QRectF(11.5, 8.2, 3.6, 3.6))
            p.drawEllipse(QRectF(7.5, 12.2, 3.6, 3.6))
        elif k == "logout":
            path = QPainterPath()
            path.moveTo(9.5, 3.2)
            path.lineTo(4.2, 3.2)
            path.lineTo(4.2, 16.8)
            path.lineTo(9.5, 16.8)
            p.drawPath(path)
            dl(p, 8.2, 10.0, 16.8, 10.0)
            dl(p, 13.8, 7.0, 16.8, 10.0)
            dl(p, 13.8, 13.0, 16.8, 10.0)
        elif k == "sun":
            p.drawEllipse(QRectF(6.5, 6.5, 7.0, 7.0))
            dl(p, 10.0, 2.2, 10.0, 4.2)
            dl(p, 10.0, 15.8, 10.0, 17.8)
            dl(p, 2.2, 10.0, 4.2, 10.0)
            dl(p, 15.8, 10.0, 17.8, 10.0)
            dl(p, 4.5, 4.5, 5.9, 5.9)
            dl(p, 14.1, 14.1, 15.5, 15.5)
            dl(p, 15.5, 4.5, 14.1, 5.9)
            dl(p, 5.9, 14.1, 4.5, 15.5)
        elif k == "moon":
            path = QPainterPath()
            path.moveTo(14.8, 12.6)
            path.cubicTo(13.6, 15.1, 10.8, 16.5, 8.0, 15.7)
            path.cubicTo(5.0, 14.9, 3.3, 11.8, 4.1, 8.8)
            path.cubicTo(4.7, 6.5, 6.6, 4.8, 8.9, 4.3)
            path.cubicTo(7.4, 6.4, 7.5, 9.3, 9.3, 11.2)
            path.cubicTo(10.8, 12.7, 13.0, 13.2, 14.8, 12.6)
            path.closeSubpath()
            p.drawPath(path)
        elif k == "brand":
            # Balanza metrológica corporativa vectorial
            dl(p, 10.0, 3.5, 10.0, 15.5)
            dl(p, 5.5, 16.2, 14.5, 16.2)
            dl(p, 4.0, 6.5, 16.0, 6.5)
            dl(p, 4.5, 6.5, 3.0, 11.2)
            dl(p, 4.5, 6.5, 6.0, 11.2)
            p.drawArc(QRectF(2.5, 10.0, 4.0, 2.5), int(180 * 16), int(180 * 16))
            dl(p, 15.5, 6.5, 14.0, 11.2)
            dl(p, 15.5, 6.5, 17.0, 11.2)
            p.drawArc(QRectF(13.5, 10.0, 4.0, 2.5), int(180 * 16), int(180 * 16))
        elif k == "bell":
            # Campana minimalista vectorial (Apple/Linear)
            path = QPainterPath()
            path.moveTo(5.0, 13.5)
            path.lineTo(15.0, 13.5)
            path.lineTo(13.8, 11.4)
            path.lineTo(13.8, 8.2)
            path.cubicTo(13.8, 5.7, 12.2, 4.2, 10.0, 4.2)
            path.cubicTo(7.8, 4.2, 6.2, 5.7, 6.2, 8.2)
            path.lineTo(6.2, 11.4)
            path.closeSubpath()
            p.drawPath(path)
            dl(p, 10.0, 2.8, 10.0, 4.0)
            p.drawArc(QRectF(8.2, 13.4, 3.6, 2.4), int(180 * 16), int(180 * 16))
        else:
            p.drawRoundedRect(QRectF(4.0, 4.0, 12.0, 12.0), 2.0, 2.0)
        p.end()


# ══════════════════════════════════════════════════════════════════════════════
# SidebarNavButton — Botón de navegación corporativo Básculas PESA
# ══════════════════════════════════════════════════════════════════════════════
def _sidebar_tokens(is_dark: Optional[bool] = None) -> dict[str, str]:
    """Tokens cromáticos duales de alto contraste WCAG para el Sidebar (Claro y Oscuro)."""
    from ui.theme import get_sidebar_tokens
    return get_sidebar_tokens(is_dark)


_sidebar_carbon_tokens = _sidebar_tokens


class SidebarNavButton(QPushButton):
    """
    Botón de navegación dual Perla/Titanio (Claro) y Obsidiana Nítida (Oscuro)
    con barra de acento izquierda de 3px, re-tinte dinámico de íconos y modo colapsado.
    """
    def __init__(self, icon: str, label: str, tooltip: str, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setProperty("pesa_skip_qss_adapt", True)
        self._icon = icon
        self._label = label
        self._tooltip = tooltip or label
        self._active = False
        self._collapsed = False
        self._hovered = False
        self._is_dark_sb: Optional[bool] = None

        self.setToolTip("")
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._build_layout()
        self._apply_inactive()

    def _build_layout(self):
        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._lbl_icon = VectorNavIcon(self._icon, "#6B7280", self)
        lay.addWidget(self._lbl_icon)

        self._lbl_text = QLabel(self._label)
        self._lbl_text.setStyleSheet("font-size: 13px; font-weight: 500; background: transparent;")
        self._lbl_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_text, stretch=1)

    def enterEvent(self, event) -> None:
        self._hovered = True
        if not self._active:
            self._apply_inactive_text_icon()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if not self._active:
            self._apply_inactive_text_icon()
        super().leaveEvent(event)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        if self._collapsed:
            self._lbl_text.hide()
            self._lay.setContentsMargins(0, 0, 0, 0)
            self._lay.setSpacing(0)
            self._lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tip = (
                self._label
                if not self._tooltip or self._tooltip == self._label
                else f"{self._label} — {self._tooltip}"
            )
            self.setToolTip(tip)
        else:
            self._lbl_text.show()
            self._lay.setContentsMargins(10, 0, 10, 0)
            self._lay.setSpacing(10)
            self._lay.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.setToolTip("")
        self.apply_theme(self._is_dark_sb)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            self._apply_active()
        else:
            self._apply_inactive()

    def apply_theme(self, is_dark: Optional[bool] = None) -> None:
        if is_dark is not None:
            self._is_dark_sb = bool(is_dark)
        if self._active:
            self._apply_active()
        else:
            self._apply_inactive()

    def _apply_active(self):
        t = _sidebar_tokens(self._is_dark_sb)
        m_h = 11 if self._collapsed else 8
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {t['sidebar_item_active_bg']};
                border: 1px solid {t['sidebar_item_active_border']};
                border-left: 3px solid {t['sidebar_item_active_accent']};
                border-radius: 8px;
                margin: 0px {m_h}px;
            }}
        """)
        self._lbl_icon.set_color(
            t["sidebar_item_active_accent"],
            bg_fill=t["sidebar_item_active_bg"],
        )
        self._lbl_text.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {t['sidebar_item_active_fg']}; background: transparent;"
        )

    def _apply_inactive_text_icon(self) -> None:
        t = _sidebar_tokens(self._is_dark_sb)
        fg = t["sidebar_item_hover_fg"] if self._hovered else t["sidebar_item_fg"]
        ic = t["sidebar_item_hover_icon"] if self._hovered else t["sidebar_item_icon"]
        bg_f = t["sidebar_item_hover_bg"] if self._hovered else t["sidebar_bg"]
        self._lbl_icon.set_color(ic, bg_fill=bg_f)
        self._lbl_text.setStyleSheet(
            f"font-size: 13px; font-weight: 500; color: {fg}; background: transparent;"
        )

    def _apply_inactive(self):
        t = _sidebar_tokens(self._is_dark_sb)
        m_h = 11 if self._collapsed else 8
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-left: 3px solid transparent;
                border-radius: 8px;
                margin: 0px {m_h}px;
            }}
            QPushButton:hover {{
                background-color: {t['sidebar_item_hover_bg']};
            }}
            QPushButton:pressed {{
                background-color: {t['sidebar_item_pressed_bg']};
            }}
        """)
        self._apply_inactive_text_icon()

    def is_active(self) -> bool:
        return self._active


class _SidebarFlatActionButton(QPushButton):
    """Botón plano minimalista para acciones del pie del Sidebar (Tema / Salir)."""

    def __init__(self, icon_key: str, text: str = "", tooltip: str = "", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setProperty("pesa_skip_qss_adapt", True)
        self._hovered = False
        self._collapsed = False
        self._fg = "#4B5563"
        self._fg_hover = "#111827"
        self._bg_hover = "#E5E9F0"
        self._bg_pressed = "#DDE3EC"
        self._icon_fg = "#4B5563"
        self._icon_fg_hover = "#111827"

        self.setFixedHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)

        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon_w = VectorNavIcon(icon_key, self._icon_fg, self)
        self._lbl_w = QLabel(text)
        self._lbl_w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._icon_w)
        lay.addWidget(self._lbl_w)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._sync_fg()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._sync_fg()
        super().leaveEvent(event)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self._lbl_w.setVisible(not self._collapsed)
        if self._collapsed:
            self._lay.setContentsMargins(0, 0, 0, 0)
            self._lay.setSpacing(0)
        else:
            self._lay.setContentsMargins(8, 0, 8, 0)
            self._lay.setSpacing(6)

    def configure(
        self,
        *,
        icon_key: Optional[str] = None,
        text: Optional[str] = None,
        fg: str,
        bg_hover: str,
        fg_hover: str,
        bg_pressed: str,
        icon_fg: Optional[str] = None,
        icon_fg_hover: Optional[str] = None,
    ) -> None:
        if icon_key is not None:
            self._icon_w._key = icon_key
        if text is not None:
            self._lbl_w.setText(text)
        self._fg = fg
        self._bg_hover = bg_hover
        self._fg_hover = fg_hover
        self._bg_pressed = bg_pressed
        self._icon_fg = icon_fg or fg
        self._icon_fg_hover = icon_fg_hover or fg_hover
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 7px;
                margin: 0px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background: {self._bg_hover};
            }}
            QPushButton:pressed {{
                background: {self._bg_pressed};
            }}
        """)
        self._sync_fg()

    def _sync_fg(self) -> None:
        c_lbl = self._fg_hover if self._hovered else self._fg
        c_ic = self._icon_fg_hover if self._hovered else self._icon_fg
        self._icon_w.set_color(c_ic)
        self._lbl_w.setStyleSheet(
            f"font-size: 11.5px; font-weight: 600; color: {c_lbl}; background: transparent; border: none;"
        )


# ══════════════════════════════════════════════════════════════════════════════
# UserChip — Perfil minimalista del usuario en la parte inferior del sidebar
# ══════════════════════════════════════════════════════════════════════════════
class UserChip(QFrame):
    """Muestra el usuario activo y su rol con diseño limpio sin recuadro pesado."""

    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setObjectName("user_chip")
        self.setFixedHeight(42)
        self._user_nombre = "—"
        self._user_role = ""
        self._collapsed = False
        self._is_dark_sb: Optional[bool] = None

        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(4, 3, 2, 3)
        lay.setSpacing(9)

        # Avatar circular #C8102E (32x32 px)
        self._avatar = QLabel("·")
        self._avatar.setFixedSize(32, 32)
        self._avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar.setStyleSheet("""
            background-color: #C8102E;
            color: #FFFFFF;
            font-size: 12px;
            font-weight: 700;
            border-radius: 16px;
        """)
        lay.addWidget(self._avatar)

        # Nombre + rol
        self._info_widget = QWidget()
        self._info_widget.setStyleSheet("background: transparent;")
        info_lay = QVBoxLayout(self._info_widget)
        info_lay.setSpacing(1)
        info_lay.setContentsMargins(0, 0, 0, 0)

        self._lbl_name = QLabel("—")
        self._lbl_name.setObjectName("user_name")

        self._lbl_role = QLabel("")
        self._lbl_role.setObjectName("user_role")

        info_lay.addWidget(self._lbl_name)
        info_lay.addWidget(self._lbl_role)
        lay.addWidget(self._info_widget, stretch=1)

        self._update_frame_style()

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        if self._collapsed:
            self._info_widget.hide()
            self.setFixedHeight(38)
            self._lay.setContentsMargins(0, 2, 0, 2)
            self._lay.setSpacing(0)
            self._lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tip = f"{self._user_nombre} ({self._user_role})" if self._user_role else self._user_nombre
            self.setToolTip(tip)
        else:
            self._info_widget.show()
            self.setFixedHeight(42)
            self._lay.setContentsMargins(4, 3, 2, 3)
            self._lay.setSpacing(9)
            self._lay.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.setToolTip("")

    def _update_frame_style(self):
        self.setStyleSheet("""
            QFrame#user_chip {
                background-color: transparent;
                border: none;
            }
        """)

    def apply_theme(self, is_dark: bool = False) -> None:
        self._is_dark_sb = bool(is_dark)
        t = _sidebar_tokens(self._is_dark_sb)
        self._update_frame_style()
        self._lbl_name.setStyleSheet(
            f"font-size: 12.5px; font-weight: 600; color: {t['sidebar_brand_title']}; background: transparent;"
        )
        self._lbl_role.setStyleSheet(
            f"font-size: 11px; color: {t['sidebar_brand_sub']}; font-weight: 500; background: transparent;"
        )

    def update_user(self, nombre: str, role: str) -> None:
        """Actualiza el perfil con los datos del usuario autenticado."""
        self._user_nombre = str(nombre or "—")
        self._user_role = str(role or "")
        initials = "".join(p[0].upper() for p in self._user_nombre.split() if p)[:2] or "US"

        self._avatar.setText(initials)
        self._avatar.setStyleSheet("""
            background-color: #C8102E;
            color: #FFFFFF;
            font-size: 12px;
            font-weight: 700;
            border-radius: 16px;
        """)
        t = _sidebar_tokens(self._is_dark_sb)
        self._lbl_name.setText(self._user_nombre)
        self._lbl_name.setStyleSheet(
            f"font-size: 12.5px; font-weight: 600; color: {t['sidebar_brand_title']}; background: transparent;"
        )

        role_labels = {
            "admin": "Administrador", "logistica": "Logística",
            "servicio": "Técnico de Campo", "recepcion": "Recepción",
        }
        role_txt = role_labels.get(str(role or "").strip().lower(), str(role or "").strip() or "—")
        self._lbl_role.setText(role_txt)
        self._lbl_role.setStyleSheet(
            f"font-size: 11px; color: {t['sidebar_brand_sub']}; font-weight: 500; background: transparent;"
        )
        if self._collapsed:
            self.setToolTip(f"{self._user_nombre} ({role_txt})")


# ══════════════════════════════════════════════════════════════════════════════
# ConnectionIndicator — Punto discreto de conexión BD + tooltip versión
# ══════════════════════════════════════════════════════════════════════════════
class ConnectionIndicator(QWidget):
    def __init__(self, version_text: str = "", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setProperty("pesa_skip_qss_adapt", True)
        self._connected: Optional[bool] = None
        self._collapsed = False
        self._is_dark_sb: Optional[bool] = None
        self._version_text = str(version_text or APP_VERSION)
        self.setFixedSize(16, 16)
        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        lay.addWidget(self._dot)
        self.set_status(None)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.setFixedSize(16 if self._collapsed else 18, 12 if self._collapsed else 18)

    def apply_theme(self, is_dark: bool = False) -> None:
        self._is_dark_sb = bool(is_dark)
        self.set_status(self._connected)

    def set_status(self, connected: Optional[bool]) -> None:
        self._connected = connected
        ver_suffix = f" · v{self._version_text}" if self._version_text else ""
        if connected is True:
            self._dot.setStyleSheet("background-color: #22C55E; border-radius: 4px;")
            self.setToolTip(f"BD Conectada{ver_suffix}")
        elif connected is False:
            self._dot.setStyleSheet("background-color: #EF4444; border-radius: 4px;")
            self.setToolTip(f"Sin conexión{ver_suffix}")
        else:
            self._dot.setStyleSheet("background-color: #F59E0B; border-radius: 4px;")
            self.setToolTip(f"Verificando…{ver_suffix}")


class _MainBgSignals(QObject):
    conn_checked = pyqtSignal(int, object, str, str)
    session_checked = pyqtSignal(str, object)
    admin_alertas_loaded = pyqtSignal(int, object, str)


class _ConnCheckWorker(QRunnable):
    def __init__(self, gen_id: int, bridge: _MainBgSignals, initialize_pool: bool = False) -> None:
        super().__init__()
        self._gen_id = gen_id
        self._bridge = bridge
        self._init_pool = initialize_pool

    def run(self) -> None:
        ok = False
        mode_label = ""
        err_detail = ""
        use_api_only = False
        try:
            from services.api_client import api_client
            use_api_only = api_client.should_use_api()
        except Exception:
            api_client = None  # type: ignore[assignment]

        # 1. En desarrollo local con .env, verificar PostgreSQL directo primero
        has_pg_creds = bool(
            os.getenv("DATABASE_URL", "").strip() or os.getenv("PESA_DB_PASSWORD", "").strip()
        )
        if not use_api_only and has_pg_creds:
            try:
                from database.connection import db_pool
                if self._init_pool or not db_pool.is_pool_ready():
                    db_pool.initialize()
                ok = bool(db_pool.test_connection())
                if ok:
                    mode_label = "PostgreSQL"
            except Exception as exc_pg:
                err_detail = str(exc_pg)
                ok = False

        # 2. Verificar Render /health (clientes portátiles sin .env o fallback)
        if not ok and api_client is not None:
            ok, mode_label, render_err = api_client.check_render_health(timeout=(8.0, 20.0))
            if not ok:
                err_detail = render_err or err_detail or "Sin respuesta del servidor Render."

        try:
            self._bridge.conn_checked.emit(self._gen_id, ok, mode_label, err_detail)
        except RuntimeError:
            pass


class _VerifySessionWorker(QRunnable):
    def __init__(self, bridge: _MainBgSignals, token: str, api_url: str = "") -> None:
        super().__init__()
        self._bridge = bridge
        self._token = token
        self._api_url = api_url

    def run(self) -> None:
        try:
            from services.api_client import api_client
            status_str, payload = api_client.verify_session(self._token, api_url=self._api_url or None)
        except Exception:
            status_str, payload = ("network_error", None)
        try:
            self._bridge.session_checked.emit(status_str, payload)
        except RuntimeError:
            pass


def _build_pesa_tray_icon() -> QIcon:
    """Genera un ícono nítido de Básculas PESA en memoria para QSystemTrayIcon."""
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#C8102E"))
    p.drawRoundedRect(QRectF(1.0, 1.0, 30.0, 30.0), 7.0, 7.0)
    p.setPen(QPen(QColor("#FFFFFF"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawLine(QPointF(16.0, 7.0), QPointF(16.0, 23.0))
    p.drawLine(QPointF(10.0, 24.0), QPointF(22.0, 24.0))
    p.drawLine(QPointF(7.5, 11.0), QPointF(24.5, 11.0))
    p.drawLine(QPointF(8.5, 11.0), QPointF(6.5, 17.0))
    p.drawLine(QPointF(8.5, 11.0), QPointF(10.5, 17.0))
    p.drawLine(QPointF(23.5, 11.0), QPointF(21.5, 17.0))
    p.drawLine(QPointF(23.5, 11.0), QPointF(25.5, 17.0))
    p.end()
    return QIcon(pix)


class _AdminAlertasBellButton(QPushButton):
    """Botón discreto Apple/Linear con campana vectorial y badge rojo (#C8102E) de OS sin enviar."""

    def __init__(self, parent=None) -> None:
        super().__init__("", parent)
        self.setObjectName("btn_admin_alertas_bell")
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setFixedHeight(30)
        self.setFixedWidth(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Sin OS concluidas pendientes de envío")

        self._count = 0
        self._total_os = 0
        self._criticas = 0
        self._is_dark = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 2, 7, 2)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon = VectorNavIcon("bell", "#1D1D1F", self)
        lay.addWidget(self._icon)

        self._badge = QLabel("0", self)
        self._badge.setObjectName("admin_alertas_badge")
        self._badge.setProperty("pesa_skip_qss_adapt", True)
        self._badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.setFixedHeight(17)
        self._badge.setMinimumWidth(18)
        self._badge.setVisible(False)
        lay.addWidget(self._badge)

        self.apply_theme(False)

    @property
    def badge_count(self) -> int:
        return self._count

    def set_count(self, count_grupos: int, total_os: int = 0, criticas: int = 0) -> None:
        self._count = max(0, int(count_grupos or 0))
        self._total_os = max(0, int(total_os or 0))
        self._criticas = max(0, int(criticas or 0))
        if self._count > 0:
            txt = "99+" if self._count > 99 else str(self._count)
            self._badge.setText(txt)
            self._badge.setVisible(True)
            self._badge.adjustSize()
            bw = max(18, self._badge.sizeHint().width() + 2)
            self.setFixedWidth(36 + bw)
            crit_hint = f" · {self._criticas} críticas (≥24 h)" if self._criticas > 0 else ""
            self.setToolTip(
                f"OS concluidas sin enviar: {self._count} pendiente(s) ({self._total_os} OS{crit_hint}). Clic para abrir."
            )
        else:
            self._badge.setText("0")
            self._badge.setVisible(False)
            self.setFixedWidth(36)
            self.setToolTip("Sin OS concluidas pendientes de envío por correo")
        self.apply_theme(self._is_dark)

    def apply_theme(self, is_dark: bool = False) -> None:
        self._is_dark = bool(is_dark)
        if self._is_dark:
            bg = "#2A181C" if self._count > 0 else "#2C2C2E"
            brd = "#7F1D1D" if self._count > 0 else "#3A3A3C"
            hov = "#3A1F25" if self._count > 0 else "#3A3A3C"
            ico = "#FCA5A5" if self._count > 0 else "#F5F5F7"
        else:
            bg = "#FEF2F2" if self._count > 0 else "#F8FAFC"
            brd = "#FECACA" if self._count > 0 else "#E2E8F0"
            hov = "#FEE2E2" if self._count > 0 else "#F1F5F9"
            ico = "#C8102E" if self._count > 0 else "#1D1D1F"
        self._icon.set_color(ico)
        self.setStyleSheet(
            f"QPushButton#btn_admin_alertas_bell {{"
            f" background-color: {bg}; border: 1px solid {brd}; border-radius: 8px; padding: 0; }}"
            f"QPushButton#btn_admin_alertas_bell:hover {{ background-color: {hov}; border-color: #C8102E; }}"
            f"QPushButton#btn_admin_alertas_bell QLabel#admin_alertas_badge {{"
            f" background-color: #C8102E; color: #FFFFFF; border: none;"
            f" border-radius: 8px; padding: 0 5px; font-size: 10.5px; font-weight: 700; }}"
        )


class _AdminAlertasWorker(QRunnable):
    """Consulta en QThreadPool las OS concluidas sin enviar al cliente (Exclusivo ADMIN)."""

    def __init__(self, gen_id: int, bridge: _MainBgSignals) -> None:
        super().__init__()
        self._gen_id = gen_id
        self._bridge = bridge

    def run(self) -> None:
        payload = None
        err = ""
        try:
            from ui.dialogs.admin_alertas_dialog import _fetch_alertas_payload_sync
            payload = _fetch_alertas_payload_sync(dias_ventana=30, minutos_gracia=30, tecnico="")
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
        try:
            self._bridge.admin_alertas_loaded.emit(self._gen_id, payload, err)
        except RuntimeError:
            pass


# ══════════════════════════════════════════════════════════════════════════════
# MainWindow — Ventana principal Apple-style con RBAC
# ══════════════════════════════════════════════════════════════════════════════
class MainWindow(QMainWindow):
    """
    Ventana principal con:
    - Sidebar Apple (blanco, 210px colapsable a 56px con botón hamburguesa ☰)
    - Header/breadcrumb integrado al contenido
    - Navegación filtrada por rol (RBAC via session_context)
    - Monitor de conexión BD cada 30s
    """

    factura_actualizada = pyqtSignal(dict)

    def __init__(self, restored_session: Optional[dict] = None) -> None:
        t0 = time.perf_counter()
        super().__init__()
        self._pages:       dict[str, QWidget] = {}
        self._nav_buttons: dict[str, SidebarNavButton] = {}
        self._current_key: str = ""
        self._page_meta:   dict[str, tuple[str, str, str]] = {}  # key → (icon, label, tooltip)
        self._sidebar: Optional[QWidget] = None
        self._sidebar_collapsed: bool = False
        self._sidebar_expanded_width: int = 215
        self._sidebar_user_override: Optional[bool] = None
        self._last_compact_band: Optional[bool] = None
        self._screen_signals_connected: bool = False
        self._connected_screen = None
        self._anim_group = None
        self._restored_session = restored_session
        self._db_initialized = False
        self._conn_busy = False
        self._conn_gen = 0
        self._alertas_busy = False
        self._alertas_gen = 0
        self._last_admin_alertas_payload: Optional[dict] = None
        self._notified_alerta_keys: set[str] = set()
        self._tray_icon: Optional[QSystemTrayIcon] = None
        self._closing = False
        self._bg_signals = _MainBgSignals(self)
        self._bg_signals.conn_checked.connect(self._on_conn_bg_done)
        self._bg_signals.session_checked.connect(self._on_session_verify_done)
        self._bg_signals.admin_alertas_loaded.connect(self._on_admin_alertas_bg_done)

        self._resize_debounce = QTimer(self)
        self._resize_debounce.setSingleShot(True)
        self._resize_debounce.setInterval(100)
        self._resize_debounce.timeout.connect(self._on_resize_debounced)

        self._alertas_timer = QTimer(self)
        self._alertas_timer.setInterval(180_000)
        self._alertas_timer.timeout.connect(self._poll_admin_alertas_bg)

        install_global_dialog_fitter(QApplication.instance())

        self._setup_window()
        self._setup_ui()
        self._setup_statusbar()
        self._setup_tray_icon()
        self._start_conn_monitor()

        try:
            from ui.theme import theme_manager
            theme_manager.subscribe(self.apply_theme)
            self.apply_theme(theme_manager.is_dark)
        except Exception:
            pass

        self.showMaximized()
        QTimer.singleShot(0, lambda: self._apply_current_responsive_profile(force=True))

        # Aplicar permisos y diferir navegación + warmup al event loop (0 bloqueo en arranque)
        QTimer.singleShot(0, self.aplicar_permisos_rol)
        QTimer.singleShot(20, lambda: self._navigate("dashboard"))
        QTimer.singleShot(1500, self._warmup_catalogs_async)
        if restored_session and str(restored_session.get("token") or "").strip():
            QTimer.singleShot(250, self._verify_restored_session_bg)
        logger.info("[PERF] MainWindow.__init__ completado en %.1f ms", (time.perf_counter() - t0) * 1000.0)

    def _warmup_catalogs_async(self) -> None:
        try:
            from services.catalog_cache import catalog_cache
            catalog_cache.warm_up_async()
        except Exception as exc:
            logger.debug("Warmup catalogos omitido: %s", exc)

    def _setup_window(self) -> None:
        self.setWindowTitle(f"{APP_NAME}  —  v{APP_VERSION}")
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)

        if screen := self.screen():
            geo = screen.availableGeometry()
            if geo.width() >= 1440:
                self.resize(1440, 900)
                self.move((geo.width() - 1440) // 2, (geo.height() - 900) // 2)
            else:
                self.resize(geo.width(), geo.height())
                self.move(geo.left(), geo.top())
        else:
            self.resize(1440, 900)

    def _setup_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar
        self._sidebar = self._build_sidebar()
        root.addWidget(self._sidebar)

        # Área de contenido (header + stack) sobre canvas adaptado al tema
        self._content_wrapper = QWidget()
        self._content_wrapper.setObjectName("content_wrapper")
        self._content_wrapper.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        cw_lay = QVBoxLayout(self._content_wrapper)
        cw_lay.setContentsMargins(0, 0, 0, 0)
        cw_lay.setSpacing(0)

        # Header minimalista con título, estado BD y acción primaria
        self._header = self._build_header()
        cw_lay.addWidget(self._header)

        # Banner de diagnóstico de conexión Render (oculto cuando hay conexión OK)
        self._conn_error_banner = QFrame()
        self._conn_error_banner.setObjectName("conn_error_banner")
        self._conn_error_banner.setStyleSheet(
            "QFrame#conn_error_banner { background-color: #FEF2F2; border-bottom: 1px solid #FECACA; }"
        )
        ceb_lay = QHBoxLayout(self._conn_error_banner)
        ceb_lay.setContentsMargins(20, 6, 20, 6)
        ceb_lay.setSpacing(10)
        self._lbl_conn_err = QLabel("Sin conexión a Render.")
        self._lbl_conn_err.setWordWrap(True)
        self._lbl_conn_err.setStyleSheet("color: #991B1B; font-size: 12px; font-weight: 600; background: transparent; border: none;")
        self._btn_retry_conn = QPushButton("Reintentar")
        self._btn_retry_conn.setFixedHeight(26)
        self._btn_retry_conn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_retry_conn.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 600; }"
            "QPushButton:hover { background: #A60D26; }"
        )
        self._btn_retry_conn.clicked.connect(self._on_retry_conn_clicked)
        ceb_lay.addWidget(self._lbl_conn_err, 1)
        ceb_lay.addWidget(self._btn_retry_conn)
        self._conn_error_banner.setVisible(False)
        cw_lay.addWidget(self._conn_error_banner)

        # Stack de páginas con tamaño expandible
        self._stack = QStackedWidget()
        self._stack.setObjectName("main_stack")
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        cw_lay.addWidget(self._stack, stretch=1)

        root.addWidget(self._content_wrapper, stretch=1)

    def _build_sidebar(self) -> QWidget:
        sb = QWidget()
        sb.setObjectName("sidebar")
        avail_w = 1366
        try:
            scr = self.screen() or (QApplication.primaryScreen() if QApplication.instance() else None)
            if scr is not None:
                avail_w = int(scr.availableGeometry().width() or 1366)
        except Exception:
            avail_w = 1366
        self._sidebar_expanded_width = 224 if avail_w >= 1800 else 215
        sb.setFixedWidth(self._sidebar_expanded_width)

        lay = QVBoxLayout(sb)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ── Bloque superior fijo: Logo / Marca (56 px limpios) ────────────────
        self._brand_widget = QWidget()
        self._brand_widget.setObjectName("sidebar_brand")
        self._brand_widget.setFixedHeight(56)
        bl = QHBoxLayout(self._brand_widget)
        self._brand_row = bl
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(10)
        bl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._icon_box = QFrame()
        self._icon_box.setObjectName("sidebar_brand_box")
        self._icon_box.setStyleSheet("""
            QFrame#sidebar_brand_box {
                background: #C8102E;
                border: 1px solid #C8102E;
                border-radius: 8px;
            }
        """)
        self._icon_box.setFixedSize(34, 34)
        ib_lay = QHBoxLayout(self._icon_box)
        ib_lay.setContentsMargins(0, 0, 0, 0)
        ib_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ib_lay.addWidget(VectorNavIcon("brand", "#FFFFFF", self._icon_box))
        bl.addWidget(self._icon_box)

        self._brand_text_widget = QWidget()
        self._brand_text_widget.setStyleSheet("background: transparent;")
        name_lay = QVBoxLayout(self._brand_text_widget)
        name_lay.setContentsMargins(0, 0, 0, 0)
        name_lay.setSpacing(0)
        self._lbl_brand_name = QLabel("Básculas PESA")
        self._lbl_brand_sub = QLabel("ERP Metrológico")
        name_lay.addWidget(self._lbl_brand_name)
        name_lay.addWidget(self._lbl_brand_sub)
        bl.addWidget(self._brand_text_widget, stretch=1)

        lay.addWidget(self._brand_widget)

        # Separador fino full-width bajo marca
        self._sep_top = self._hsep()
        lay.addWidget(self._sep_top)

        # ── Lista central desplazable sin bordes (QScrollArea) ───────────────
        self._nav_scroll = QScrollArea()
        self._nav_scroll.setObjectName("sidebar_nav_scroll")
        self._nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._nav_scroll.setWidgetResizable(True)
        self._nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._nav_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._nav_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._nav_container = QWidget()
        self._nav_container.setObjectName("sidebar_nav_container")
        nav_lay = QVBoxLayout(self._nav_container)
        nav_lay.setContentsMargins(0, 4, 0, 6)
        nav_lay.setSpacing(2)

        nav_by_key = {k: (icon, label, tip, roles) for k, icon, label, tip, roles in _NAV_ITEMS}
        self._nav_section_labels: dict[str, QLabel] = {}
        self._nav_group_keys: dict[str, tuple[str, ...]] = {}
        for idx_g, (g_key, g_title, item_keys) in enumerate(_NAV_GROUPS):
            sec_lbl = QLabel(g_title)
            sec_lbl.setObjectName(f"sidebar_section_{g_key}")
            sec_lbl.setProperty("role", "sidebar_section")
            sec_lbl.setFixedHeight(20 if idx_g == 0 else 24)
            sec_lbl.setVisible(False)
            nav_lay.addWidget(sec_lbl)
            self._nav_section_labels[g_key] = sec_lbl
            self._nav_group_keys[g_key] = item_keys

            for key in item_keys:
                icon, label, tip, _roles = nav_by_key[key]
                icon_char = _ICON_MAP.get(key, icon)
                btn = SidebarNavButton(icon_char, label, tip)
                btn.clicked.connect(lambda _=False, k=key: self._navigate(k))
                self._nav_buttons[key] = btn
                self._page_meta[key] = (icon_char, label, tip)
                nav_lay.addWidget(btn)
                btn.setVisible(False)

        self._sec_nav_label = self._nav_section_labels["operacion"]

        nav_lay.addStretch(1)
        self._nav_scroll.setWidget(self._nav_container)
        lay.addWidget(self._nav_scroll, stretch=1)

        # ── Footer fijo minimalista (1px divisor, perfil plano y 2 acciones) ─
        self._sidebar_footer = QWidget()
        self._sidebar_footer.setObjectName("sidebar_footer")
        self._sidebar_footer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        foot_lay = QVBoxLayout(self._sidebar_footer)
        foot_lay.setContentsMargins(0, 0, 0, 6)
        foot_lay.setSpacing(3)

        self._sep_bot = self._hsep()
        foot_lay.addWidget(self._sep_bot)

        # Perfil + punto semántico BD inline
        self._user_chip = UserChip()
        if _HAS_SESSION and _session and _session.is_authenticated:
            self._user_chip.update_user(_session.nombre_completo, _session.role)
        else:
            self._user_chip.update_user("Sin sesión", "—")

        self._conn_indicator = ConnectionIndicator(version_text=APP_VERSION)

        self._chip_wrapper = QWidget()
        self._chip_wrapper.setStyleSheet("background: transparent;")
        self._chip_wrapper_lay = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._chip_wrapper)
        self._chip_wrapper_lay.setContentsMargins(10, 4, 10, 0)
        self._chip_wrapper_lay.setSpacing(4)
        self._chip_wrapper_lay.addWidget(self._user_chip, stretch=1)
        self._chip_wrapper_lay.addWidget(self._conn_indicator, 0, Qt.AlignmentFlag.AlignVCenter)
        foot_lay.addWidget(self._chip_wrapper)

        # Fila plana de acciones: [☾ Modo Oscuro]  [⎋ Salir]
        self._foot_actions_row = QWidget()
        self._foot_actions_row.setStyleSheet("background: transparent;")
        self._foot_actions_lay = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._foot_actions_row)
        self._foot_actions_lay.setContentsMargins(8, 2, 8, 2)
        self._foot_actions_lay.setSpacing(4)

        self._btn_theme_toggle = _SidebarFlatActionButton(
            "moon", "Modo Oscuro", "Alternar entre Modo Claro y Modo Oscuro",
        )
        self._btn_theme_toggle.setObjectName("btn_theme_toggle")
        self._btn_theme_toggle.clicked.connect(self._on_toggle_theme)
        self._foot_actions_lay.addWidget(self._btn_theme_toggle, stretch=1)

        self._btn_logout = _SidebarFlatActionButton(
            "logout", "Salir", "Cerrar Sesión",
        )
        self._btn_logout.setObjectName("btn_logout")
        self._btn_logout.setMinimumWidth(68)
        self._btn_logout.clicked.connect(self._on_cerrar_sesion)
        self._foot_actions_lay.addWidget(self._btn_logout, stretch=0)

        foot_lay.addWidget(self._foot_actions_row)
        lay.addWidget(self._sidebar_footer)

        for cw in [sb] + list(sb.findChildren(QWidget)):
            cw.setProperty("pesa_skip_qss_adapt", True)

        return sb

    def _refresh_nav_section_visibility(self) -> None:
        """Oculta títulos de grupos vacíos por RBAC o cuando el sidebar está colapsado (64 px)."""
        if not hasattr(self, "_nav_section_labels"):
            return
        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        t = _sidebar_tokens(getattr(self, "_is_dark_sb", None))
        is_first_vis = True
        for g_key, _g_title, item_keys in _NAV_GROUPS:
            sec_lbl = self._nav_section_labels.get(g_key)
            if sec_lbl is None:
                continue
            has_visible_btn = any(
                (k in self._nav_buttons and not self._nav_buttons[k].isHidden())
                for k in item_keys
            )
            should_show = (not collapsed) and has_visible_btn
            sec_lbl.setVisible(should_show)
            if should_show:
                top_pad = 4 if is_first_vis else 10
                sec_lbl.setFixedHeight(20 if is_first_vis else 26)
                sec_lbl.setStyleSheet(
                    f"color: {t['sidebar_section_fg']}; font-size: 10px; font-weight: 700; "
                    f"letter-spacing: 0.8px; padding: {top_pad}px 16px 2px 16px; background: transparent;"
                )
                is_first_vis = False

    def _on_toggle_theme(self) -> None:
        try:
            from ui.theme import theme_manager
            theme_manager.toggle_light_dark()
        except Exception as exc:
            logger.warning("Error cambiando tema: %s", exc)

    def apply_theme(self, is_dark: bool) -> None:
        """Actualiza Sidebar dual de alto contraste WCAG, TopBar, StatusBar y shell en vivo."""
        from ui.theme import PALETTE as _P
        self._is_dark_sb = bool(is_dark)
        t = _sidebar_tokens(self._is_dark_sb)
        sb_bg = t["sidebar_bg"]
        sb_border = t["sidebar_border"]
        sb_div = t["sidebar_divider"]
        hdr_bg = "#151922" if is_dark else "#FFFFFF"
        hdr_border = "#232938" if is_dark else "#E6E8EF"
        canvas = _P["canvas"]
        elevated = _P["surface_elevated"]
        hover = _P["surface_hover"]
        border = _P["border"]
        tp = _P["text_primary"]
        ts = _P["text_secondary"]

        if hasattr(self, "_content_wrapper"):
            self._content_wrapper.setStyleSheet(f"QWidget#content_wrapper {{ background-color: {canvas}; }}")
        if hasattr(self, "_stack"):
            self._stack.setStyleSheet(f"QStackedWidget#main_stack {{ background-color: {canvas}; }}")

        if hasattr(self, "_sidebar"):
            self._sidebar.setStyleSheet(f"""
                QWidget#sidebar {{
                    background-color: {sb_bg};
                    border-right: 1px solid {sb_border};
                }}
                QWidget#sidebar QLabel {{
                    border: none;
                    background-color: transparent;
                }}
            """)
        if hasattr(self, "_brand_widget"):
            self._brand_widget.setStyleSheet(f"QWidget#sidebar_brand {{ background-color: {sb_bg}; }}")
        if hasattr(self, "_lbl_brand_name"):
            self._lbl_brand_name.setStyleSheet(
                f"font-size: 14px; font-weight: 700; color: {t['sidebar_brand_title']}; letter-spacing: -0.2px; background: transparent;"
            )
        if hasattr(self, "_lbl_brand_sub"):
            self._lbl_brand_sub.setStyleSheet(
                f"font-size: 11px; color: {t['sidebar_brand_sub']}; letter-spacing: 0.2px; font-weight: 500; background: transparent;"
            )
        if hasattr(self, "_nav_scroll"):
            self._nav_scroll.setStyleSheet(f"""
                QScrollArea#sidebar_nav_scroll {{
                    background: transparent;
                    border: none;
                }}
                QScrollArea#sidebar_nav_scroll > QWidget > QWidget {{
                    background: transparent;
                }}
                QScrollArea#sidebar_nav_scroll QScrollBar:vertical {{
                    width: 4px;
                    background: transparent;
                    margin: 2px 0;
                }}
                QScrollArea#sidebar_nav_scroll QScrollBar::handle:vertical {{
                    background: {t['sidebar_scroll_handle']};
                    border-radius: 2px;
                    min-height: 24px;
                }}
                QScrollArea#sidebar_nav_scroll QScrollBar::add-line:vertical,
                QScrollArea#sidebar_nav_scroll QScrollBar::sub-line:vertical {{
                    height: 0px;
                }}
            """)
        if hasattr(self, "_nav_container"):
            self._nav_container.setStyleSheet("QWidget#sidebar_nav_container { background: transparent; }")
        if hasattr(self, "_sidebar_footer"):
            self._sidebar_footer.setStyleSheet(f"QWidget#sidebar_footer {{ background-color: {sb_bg}; }}")
        for sep_attr in ("_sep_top", "_sep_bot"):
            sep = getattr(self, sep_attr, None)
            if sep is not None:
                sep.setStyleSheet(f"background: {sb_div}; border: none; margin: 0px;")

        self._refresh_nav_section_visibility()

        if hasattr(self, "_btn_theme_toggle"):
            self._btn_theme_toggle.configure(
                icon_key="sun" if is_dark else "moon",
                text="Modo Claro" if is_dark else "Modo Oscuro",
                fg=t["sidebar_footer_action_fg"],
                bg_hover=t["sidebar_footer_action_hover_bg"],
                fg_hover=t["sidebar_footer_action_hover_fg"],
                bg_pressed=t["sidebar_item_pressed_bg"],
                icon_fg="#FBBF24" if is_dark else t["sidebar_footer_action_fg"],
                icon_fg_hover="#FBBF24" if is_dark else t["sidebar_footer_action_hover_fg"],
            )

        if hasattr(self, "_btn_logout"):
            self._btn_logout.configure(
                icon_key="logout",
                text="Salir",
                fg=t["sidebar_footer_action_fg"],
                bg_hover=t["sidebar_logout_hover_bg"],
                fg_hover=t["sidebar_logout_hover_fg"],
                bg_pressed=t["sidebar_logout_hover_bg"],
                icon_fg=t["sidebar_footer_action_fg"],
                icon_fg_hover=t["sidebar_logout_hover_fg"],
            )

        if hasattr(self, "_header"):
            self._header.setStyleSheet(f"""
                QWidget#content_header {{
                    background-color: {hdr_bg};
                    border-bottom: 1px solid {hdr_border};
                }}
                QWidget#content_header QLabel {{
                    border: none;
                    background-color: transparent;
                }}
            """)
        if hasattr(self, "_btn_sidebar_toggle") and self._btn_sidebar_toggle is not None:
            self._btn_sidebar_toggle.setStyleSheet(f"""
                QPushButton#btn_sidebar_toggle {{
                    background-color: {elevated};
                    color: {tp};
                    border: 1px solid {border};
                    border-radius: 7px;
                    font-size: 14px;
                    font-weight: 700;
                    padding: 0px;
                }}
                QPushButton#btn_sidebar_toggle:hover {{
                    background-color: {hover};
                    border-color: {ts};
                }}
            """)
        if hasattr(self, "_lbl_breadcrumb"):
            _fs_bc = 14 if responsive_manager.current_profile == ResponsiveProfile.COMPACT else 15
            self._lbl_breadcrumb.setStyleSheet(
                f"color: {tp}; font-size: {_fs_bc}px; font-weight: 700; letter-spacing: -0.2px; background: transparent;"
            )
        if hasattr(self, "_header_role_chip"):
            self._header_role_chip.setStyleSheet(f"""
                background-color: {elevated};
                color: {tp};
                border: 1px solid {border};
                font-size: 10.5px;
                font-weight: 700;
                border-radius: 8px;
                padding: 0 9px;
                letter-spacing: 0.4px;
            """)
        if hasattr(self, "_header_conn_badge") and self._header_conn_badge is not None:
            self._header_conn_badge.update()
        if hasattr(self, "_btn_alertas_bell") and self._btn_alertas_bell is not None:
            self._btn_alertas_bell.apply_theme(is_dark)
        if self.statusBar() is not None:
            self.statusBar().setStyleSheet(f"""
                QStatusBar {{
                    background-color: {canvas};
                    color: {ts};
                    font-size: 11px;
                    border-top: 1px solid {border};
                    padding: 0 12px;
                    min-height: 24px;
                }}
            """)

        for btn in self._nav_buttons.values():
            btn.apply_theme(is_dark)
        if hasattr(self, "_user_chip"):
            self._user_chip.apply_theme(is_dark)
        if hasattr(self, "_conn_indicator"):
            self._conn_indicator.apply_theme(is_dark)

    def _toggle_sidebar(self) -> None:
        """Alterna el menú lateral entre expandido (215/224 px) y colapsado solo íconos (64 px)."""
        self.set_sidebar_collapsed(not self._sidebar_collapsed, animate=True, user_triggered=True)

    def set_sidebar_collapsed(
        self,
        collapsed: bool,
        *,
        animate: bool = False,
        user_triggered: bool = False,
    ) -> None:
        """Aplica el estado colapsado/expandido del sidebar garantizando alineación limpia y tooltips."""
        if getattr(self, "_sidebar", None) is None:
            return
        collapsed = bool(collapsed)
        if user_triggered:
            self._sidebar_user_override = collapsed

        self._sidebar_collapsed = collapsed
        expanded_w = int(getattr(self, "_sidebar_expanded_width", 215) or 215)
        target_w = 64 if collapsed else expanded_w

        if self._anim_group is not None:
            try:
                self._anim_group.stop()
            except Exception:
                pass
            self._anim_group = None

        self._sidebar.setVisible(True)
        if hasattr(self, "_brand_text_widget"):
            self._brand_text_widget.setVisible(not collapsed)
        if hasattr(self, "_brand_row"):
            if collapsed:
                self._brand_row.setContentsMargins(0, 10, 0, 10)
                self._brand_row.setSpacing(0)
                self._brand_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            else:
                self._brand_row.setContentsMargins(14, 10, 14, 10)
                self._brand_row.setSpacing(10)
                self._brand_row.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if hasattr(self, "_chip_wrapper_lay"):
            self._chip_wrapper_lay.setDirection(
                QBoxLayout.Direction.TopToBottom if collapsed else QBoxLayout.Direction.LeftToRight
            )
            self._chip_wrapper_lay.setContentsMargins(6 if collapsed else 10, 4, 6 if collapsed else 10, 0)
            self._chip_wrapper_lay.setSpacing(2 if collapsed else 4)
            self._chip_wrapper_lay.setAlignment(
                self._conn_indicator,
                Qt.AlignmentFlag.AlignCenter if collapsed else Qt.AlignmentFlag.AlignVCenter,
            )
        if hasattr(self, "_foot_actions_lay"):
            self._foot_actions_lay.setDirection(
                QBoxLayout.Direction.TopToBottom if collapsed else QBoxLayout.Direction.LeftToRight
            )
            self._foot_actions_lay.setContentsMargins(6 if collapsed else 8, 2, 6 if collapsed else 8, 2)
            self._foot_actions_lay.setSpacing(2 if collapsed else 4)
        if hasattr(self, "_btn_theme_toggle"):
            self._btn_theme_toggle.set_collapsed(collapsed)
        if hasattr(self, "_btn_logout"):
            self._btn_logout.set_collapsed(collapsed)
            self._btn_logout.setMinimumWidth(0 if collapsed else 68)
        if hasattr(self, "_user_chip"):
            self._user_chip.set_collapsed(collapsed)
        if hasattr(self, "_conn_indicator"):
            self._conn_indicator.set_collapsed(collapsed)
        if hasattr(self, "_btn_sidebar_toggle") and self._btn_sidebar_toggle is not None:
            self._btn_sidebar_toggle.setText("≡" if collapsed else "«")
            self._btn_sidebar_toggle.setToolTip(
                "Expandir menú lateral" if collapsed else "Colapsar menú lateral"
            )

        for btn in self._nav_buttons.values():
            btn.set_collapsed(collapsed)
        self._refresh_nav_section_visibility()

        if not animate or not self.isVisible():
            self._sidebar.setMinimumWidth(target_w)
            self._sidebar.setMaximumWidth(target_w)
            self._sidebar.setFixedWidth(target_w)
            return

        start_w = max(0, self._sidebar.width())
        if start_w == target_w:
            self._sidebar.setFixedWidth(target_w)
            return

        grp = QParallelAnimationGroup(self)
        anim_max = QPropertyAnimation(self._sidebar, b"maximumWidth")
        anim_max.setDuration(160)
        anim_max.setStartValue(start_w)
        anim_max.setEndValue(target_w)
        anim_max.setEasingCurve(QEasingCurve.Type.InOutCubic)

        anim_min = QPropertyAnimation(self._sidebar, b"minimumWidth")
        anim_min.setDuration(160)
        anim_min.setStartValue(start_w)
        anim_min.setEndValue(target_w)
        anim_min.setEasingCurve(QEasingCurve.Type.InOutCubic)

        grp.addAnimation(anim_max)
        grp.addAnimation(anim_min)
        grp.finished.connect(lambda w=target_w: self._sidebar.setFixedWidth(w))
        self._anim_group = grp
        grp.start()

    def _build_header(self) -> QWidget:
        """TopBar (52px) ejecutiva con botón colapsar, título, estado BD y acción primaria."""
        header = QWidget()
        header.setObjectName("content_header")
        header.setFixedHeight(52)

        lay = QHBoxLayout(header)
        self._header_lay = lay
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(8)

        self._btn_sidebar_toggle = QPushButton("«")
        self._btn_sidebar_toggle.setObjectName("btn_sidebar_toggle")
        self._btn_sidebar_toggle.setFixedSize(30, 30)
        self._btn_sidebar_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sidebar_toggle.setToolTip("Colapsar menú lateral")
        self._btn_sidebar_toggle.clicked.connect(self._toggle_sidebar)
        lay.addWidget(self._btn_sidebar_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        # Título / Breadcrumb de la vista activa
        self._lbl_breadcrumb = QLabel("Dashboard")
        self._lbl_breadcrumb.setObjectName("breadcrumb")
        self._lbl_breadcrumb.setProperty("role", "sectionTitle")
        self._lbl_breadcrumb.setMinimumWidth(0)
        lay.addWidget(self._lbl_breadcrumb)
        lay.addStretch()

        # Píldora discreta de conexión PostgreSQL (punto semántico 6px, centrada verticalmente)
        try:
            from ui.theme import StatusBadge, PrimaryButton
            self._header_conn_badge = StatusBadge("Verificando BD…", dot_color="#FF9500", parent=header)
            lay.addWidget(self._header_conn_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        except Exception:
            self._header_conn_badge = None

        # Campana discreta de OS concluidas sin enviar (Exclusivo ADMIN)
        self._btn_alertas_bell = _AdminAlertasBellButton(header)
        self._btn_alertas_bell.setVisible(False)
        self._btn_alertas_bell.clicked.connect(self.abrir_centro_alertas_envio)
        lay.addWidget(self._btn_alertas_bell, 0, Qt.AlignmentFlag.AlignVCenter)

        # Indicador de rol discreto
        self._header_role_chip = QLabel("")
        self._header_role_chip.setFixedHeight(28)
        self._header_role_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._header_role_chip.setProperty("role", "chip")
        self._header_role_chip.setVisible(False)
        lay.addWidget(self._header_role_chip, 0, Qt.AlignmentFlag.AlignVCenter)

        # Botón primario global [+ Nuevo Documento] (visible para admin/logística fuera de Generar Formatos)
        self._btn_header_nuevo = QPushButton("+ Nuevo Documento")
        self._btn_header_nuevo.setFixedHeight(34)
        self._btn_header_nuevo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_header_nuevo.setProperty("variant", "primary")
        self._btn_header_nuevo.clicked.connect(lambda: self.ir_a_generar_formato("OS"))
        self._btn_header_nuevo.setVisible(False)
        lay.addWidget(self._btn_header_nuevo, 0, Qt.AlignmentFlag.AlignVCenter)

        return header

    @staticmethod
    def _hsep() -> QFrame:
        f = QFrame()
        f.setFrameShape(QFrame.Shape.HLine)
        f.setFixedHeight(1)
        f.setProperty("role", "separator")
        return f

    def _setup_statusbar(self) -> None:
        sb = QStatusBar()
        self.setStatusBar(sb)
        sb.showMessage("Listo")

    # ── RBAC: determinar ítems permitidos ─────────────────────────────────────

    def _get_allowed_nav_keys(self) -> set[str]:
        """Retorna las claves de navegación permitidas para el rol activo."""
        if not _HAS_SESSION or _session is None or not _session.is_authenticated:
            # Sin sesión activa: solo mostrar Dashboard como placeholder
            return {"dashboard"}

        allowed = _session.nav_items_allowed()
        return set(allowed)

    def aplicar_permisos_rol(self) -> None:
        """
        Muestra u oculta los botones del sidebar según el rol activo.
        Debe llamarse después de cada login o cambio de sesión.

        Estrategia:
          1. Ocultar TODOS los botones (limpia cualquier estado previo).
          2. Obtener las claves permitidas para el rol actual.
          3. Mostrar solo los permitidos.
        Esto garantiza que cambiar de un rol restringido a admin
        vuelva a mostrar todos los botones sin reiniciar la app.
        """
        if not _HAS_SESSION or _session is None:
            return

        allowed = self._get_allowed_nav_keys()

        # Paso 1: ocultar TODOS los botones registrados
        for btn in self._nav_buttons.values():
            btn.setVisible(False)

        # Paso 2: mostrar solo los permitidos para el rol activo y actualizar títulos de grupo
        for key in allowed:
            if key in self._nav_buttons:
                self._nav_buttons[key].setVisible(True)
        self._refresh_nav_section_visibility()

        # Paso 3: actualizar chip de usuario y controles de cabecera
        if _session.is_authenticated:
            _role_labels_chip = {
                "admin":      "Administrador",
                "logistica":  "Logística",
                "servicio":   "Técnico de Campo",
                "calibrador": "Técnico Calibrador",
                "inspector":  "Técnico Inspector",
                "recepcion":  "Recepción",
            }
            _rol_display = _role_labels_chip.get(_session.role, _session.role.capitalize())
            self._user_chip.update_user(_session.nombre_completo, _rol_display)

            if hasattr(self, "_header_role_chip") and self._header_role_chip is not None:
                _role_upper = {
                    "admin":      "ADMINISTRADOR",
                    "logistica":  "LOGÍSTICA",
                    "servicio":   "TÉCNICO",
                    "calibrador": "CALIBRADOR",
                    "inspector":  "INSPECTOR",
                    "recepcion":  "RECEPCIÓN",
                }.get(_session.role, _session.role.upper())
                self._header_role_chip.setText(_role_upper)
                self._header_role_chip.setVisible(True)

            self._update_header_nuevo_visibility(self._current_key, allowed)

        self._sync_admin_alertas_rbac()

        # Paso 4: log para trazabilidad
        try:
            role_label = {
                "admin": "ADMINISTRADOR", "logistica": "LOGÍSTICA",
                "servicio": "TÉCNICO", "recepcion": "RECEPCIÓN",
            }.get(_session.role, _session.role.upper())
            logger.debug("Permisos aplicados para rol: %s — visibles: %s",
                         role_label, sorted(allowed))
        except Exception:
            pass

    # ── Navegación ────────────────────────────────────────────────────────────

    def _navigate(self, key: str) -> None:
        """Navega al módulo indicado (lazy loading) con RBAC."""
        t_nav0 = time.perf_counter()
        # Validación RBAC
        allowed = self._get_allowed_nav_keys()
        if allowed and key not in allowed:
            logger.warning("Acceso denegado al módulo '%s' para rol '%s'",
                           key, _session.role if _session else "?")
            return

        if key not in self._pages:
            widget = self._create_page(key)
            if widget:
                self._pages[key] = widget
                self._stack.addWidget(widget)
                try:
                    from ui.theme import theme_manager, retheme_widget_tree
                    retheme_widget_tree(widget, theme_manager.is_dark)
                except Exception:
                    pass
                if hasattr(widget, "apply_responsive_profile"):
                    try:
                        widget.apply_responsive_profile(responsive_manager.current_profile)
                    except Exception as exc_resp:
                        logger.debug("apply_responsive_profile(%s) omitido: %s", key, exc_resp)

        if key in self._pages:
            page = self._pages[key]
            self._stack.setCurrentWidget(page)
            self._current_key = key

            # SWR no bloqueante: mostrar caché al instante y refrescar en bg solo si venció TTL (20s)
            if hasattr(page, "on_tab_activated"):
                try:
                    page.on_tab_activated()
                except Exception as e_act:
                    logger.warning("Error en on_tab_activated(%s): %s", key, e_act)
            elif key == "lote" and hasattr(page, "recargar_catalogos"):
                try:
                    page.recargar_catalogos()
                except Exception as e_rec:
                    logger.warning("Error al recargar catálogos en lote: %s", e_rec)

            # Actualizar botones activos
            for k, btn in self._nav_buttons.items():
                btn.set_active(k == key)

            # Actualizar breadcrumb y visibilidad del botón rápido de cabecera
            meta = self._page_meta.get(key, ("", key.replace("_", " ").title(), ""))
            self._lbl_breadcrumb.setText(meta[1])
            self._update_header_nuevo_visibility(key, allowed)
            self.statusBar().showMessage("Listo")
            logger.info("[PERF] Navegación UI a '%s' completada en %.1f ms", key, (time.perf_counter() - t_nav0) * 1000.0)

    def _update_header_nuevo_visibility(self, key: str, allowed: Optional[set[str]] = None) -> None:
        if not hasattr(self, "_btn_header_nuevo") or self._btn_header_nuevo is None:
            return
        if allowed is None:
            allowed = self._get_allowed_nav_keys()
        pages_con_cta_propio = {
            "dashboard", "dashboard_cca", "dashboard_vendedores", "lote", "nueva_os", "nuevo_lp", "nuevo_lv",
            "kpi_global", "informes_ajuste",
        }
        visible = ("lote" in allowed) and (key not in pages_con_cta_propio)
        self._btn_header_nuevo.setVisible(visible)

    # ── Hooks Responsive Multi-Monitor y Multi-DPI ────────────────────────────

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_resize_debounce") and self._resize_debounce is not None:
            self._resize_debounce.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._connect_screen_signals()
        if getattr(self, "_sidebar", None) is None:
            return
        clamp_window_to_screen(self)
        self._apply_current_responsive_profile(force=True)

    def _connect_screen_signals(self) -> None:
        if self._screen_signals_connected:
            return
        try:
            wh = self.windowHandle()
            if wh is not None:
                wh.screenChanged.connect(self._on_screen_changed)
                self._screen_signals_connected = True
            scr = self.screen()
            if scr is not None:
                self._bind_screen_dpi_signal(scr)
        except Exception:
            pass

    def _bind_screen_dpi_signal(self, screen) -> None:
        if screen is None or screen is self._connected_screen:
            return
        if self._connected_screen is not None:
            try:
                self._connected_screen.logicalDotsPerInchChanged.disconnect(self._on_dpi_changed)
            except Exception:
                pass
        self._connected_screen = screen
        try:
            screen.logicalDotsPerInchChanged.connect(self._on_dpi_changed)
        except Exception:
            pass

    def _on_screen_changed(self, screen) -> None:
        self._bind_screen_dpi_signal(screen)
        clamp_window_to_screen(self)
        self._apply_current_responsive_profile(force=True)

    def _on_dpi_changed(self, _dpi: float) -> None:
        clamp_window_to_screen(self)
        self._apply_current_responsive_profile(force=True)

    def _on_resize_debounced(self) -> None:
        self._apply_current_responsive_profile(force=False)

    def _apply_current_responsive_profile(self, force: bool = False) -> None:
        if self._closing:
            return
        w = int(self.width() or 0)
        if w <= 0:
            try:
                scr = self.screen() or QApplication.primaryScreen()
                if scr is not None:
                    w = int(scr.availableGeometry().width() or 1366)
            except Exception:
                w = 1366
        prev = responsive_manager.current_profile
        profile = responsive_manager.update_for_width(w, force=force)
        if force or profile != prev or self._last_compact_band is None:
            self.apply_responsive_profile(profile)

    def apply_responsive_profile(self, profile: str) -> None:
        """Ajusta densidad de Shell, Sidebar, TopBar y propaga a todos los tabs cargados."""
        if getattr(self, "_sidebar", None) is None:
            return
        tokens = get_density_tokens(profile)
        is_compact = (profile == ResponsiveProfile.COMPACT)
        self._sidebar_expanded_width = tokens["sidebar_expanded_w"]

        band_changed = (self._last_compact_band is None) or (is_compact != self._last_compact_band)
        self._last_compact_band = is_compact
        if band_changed:
            self._sidebar_user_override = None

        if self._sidebar_user_override is None:
            target_collapsed = is_compact
        else:
            target_collapsed = bool(self._sidebar_user_override)

        if target_collapsed != self._sidebar_collapsed or not hasattr(self, "_sidebar_initialized_width"):
            self._sidebar_initialized_width = True
            self.set_sidebar_collapsed(target_collapsed, animate=False, user_triggered=False)
        elif not self._sidebar_collapsed:
            self._sidebar.setFixedWidth(self._sidebar_expanded_width)

        if hasattr(self, "_header") and self._header is not None:
            self._header.setFixedHeight(tokens["topbar_height"])
        if hasattr(self, "_header_lay") and self._header_lay is not None:
            pad_h = 12 if is_compact else 16
            self._header_lay.setContentsMargins(pad_h, 0, pad_h, 0)
        if hasattr(self, "_lbl_breadcrumb") and self._lbl_breadcrumb is not None:
            from ui.theme import PALETTE as _P
            fs = 14 if is_compact else 15
            self._lbl_breadcrumb.setStyleSheet(
                f"color: {_P['text_primary']}; font-size: {fs}px; font-weight: 700; letter-spacing: -0.2px; background: transparent;"
            )
        if hasattr(self, "_btn_header_nuevo") and self._btn_header_nuevo is not None:
            self._btn_header_nuevo.setFixedHeight(30 if is_compact else 34)
            self._btn_header_nuevo.setText("+ Nuevo" if is_compact else "+ Nuevo Documento")

        for key, page in list(self._pages.items()):
            if page is not None and hasattr(page, "apply_responsive_profile"):
                try:
                    page.apply_responsive_profile(profile)
                except Exception as exc_tab:
                    logger.debug("Error en apply_responsive_profile('%s'): %s", key, exc_tab)

    def _create_page(self, key: str) -> Optional[QWidget]:
        """Instancia la página del módulo (lazy load)."""
        try:
            if key == "dashboard":
                _cls = DashboardWidget
                if _cls is None:
                    from ui.widgets.dashboard_widget import DashboardWidget as _cls
                w = _cls()
                if hasattr(w, "os_selected"):
                    w.os_selected.connect(self._on_os_selected)
                if hasattr(w, "lp_selected"):
                    w.lp_selected.connect(self._on_lp_selected)
                if hasattr(w, "lv_selected"):
                    w.lv_selected.connect(self._on_lv_selected)
                if hasattr(w, "goto_escaneos"):
                    w.goto_escaneos.connect(self._on_goto_escaneos)
                if hasattr(w, "solicitar_nuevo_formato"):
                    w.solicitar_nuevo_formato.connect(self.ir_a_generar_formato)
                if hasattr(w, "solicitar_informe_ajuste"):
                    w.solicitar_informe_ajuste.connect(self.ir_a_informe_ajuste)
                # Navegacion desacoplada: senal limpia sin traversal de arbol
                if hasattr(w, "navegar_a"):
                    w.navegar_a.connect(self._navigate)
                if hasattr(w, "descarga_registrada"):
                    w.descarga_registrada.connect(lambda info: self._broadcast_descarga_registrada(info, source="dashboard"))
                if hasattr(w, "alertas_envio_refrescar"):
                    w.alertas_envio_refrescar.connect(self.refrescar_alertas_admin_bg)
                if hasattr(w, "solicitar_centro_alertas_envio"):
                    w.solicitar_centro_alertas_envio.connect(self.abrir_centro_alertas_envio)
                if (
                    self._es_usuario_admin_actual()
                    and isinstance(self._last_admin_alertas_payload, dict)
                    and hasattr(w, "actualizar_banner_alertas_envio")
                ):
                    try:
                        w.actualizar_banner_alertas_envio(self._last_admin_alertas_payload)
                    except Exception:
                        pass
                return w

            elif key == "dashboard_cca":
                from auth.session_context import puede_acceder_dashboard_cca
                if not (_HAS_SESSION and _session and puede_acceder_dashboard_cca(_session)):
                    logger.warning("Intento no autorizado de abrir Dashboard CCA.")
                    return None
                from ui.tabs.dashboard_cca_tab import DashboardCcaTab
                return DashboardCcaTab()

            elif key == "dashboard_vendedores":
                from auth.session_context import puede_acceder_dashboard_vendedores
                if not (_HAS_SESSION and _session and puede_acceder_dashboard_vendedores(_session)):
                    logger.warning("Intento no autorizado de abrir Dashboard Vendedores.")
                    return None
                from ui.tabs.dashboard_vendedores_tab import DashboardVendedoresTab
                w = DashboardVendedoresTab()
                if hasattr(w, "factura_actualizada"):
                    w.factura_actualizada.connect(
                        lambda info: self._broadcast_factura_actualizada(info, source="dashboard_vendedores")
                    )
                return w

            elif key == "mi_firma":
                from ui.tabs.mi_firma_tab import MiFirmaTab
                return MiFirmaTab()

            elif key == "informes_ajuste":
                from ui.widgets.informes_ajuste_tab import InformesAjusteTab
                w = InformesAjusteTab()
                if hasattr(w, "navegar_a"):
                    w.navegar_a.connect(self._navigate)
                return w

            elif key == "basculas_celdas":
                from ui.widgets.basculas_celdas_tab import BasculasCeldasTab
                return BasculasCeldasTab()

            elif key == "kpi_calidad":
                if not (_HAS_SESSION and _session and _session.has_role("admin")):
                    logger.warning("Intento no autorizado de abrir KPI Revisión Formatos.")
                    return None
                from ui.widgets.kpi_calidad_tab import KpiCalidadTab
                return KpiCalidadTab()

            elif key == "kpi_global":
                _acceso_kpi = bool(
                    _HAS_SESSION
                    and _session
                    and (
                        _session.has_role("admin")
                        or getattr(_session, "tiene_acceso_kpi_global", False)
                    )
                )
                if not _acceso_kpi:
                    logger.warning("Intento no autorizado de abrir KPI Global.")
                    return None
                from ui.widgets.kpi_global_tab import KpiGlobalTab
                return KpiGlobalTab()

            elif key == "nueva_os":
                _cls = OSFormWidget
                if _cls is None:
                    from ui.widgets.os_form_widget import OSFormWidget as _cls
                w = _cls()
                if hasattr(w, "os_saved"):
                    w.os_saved.connect(self._on_os_saved)
                return w
                
            elif key == "nuevo_lp":
                _cls = LPFormWidget
                if _cls is None:
                    from ui.widgets.lp_form_widget import LPFormWidget as _cls
                w = _cls()
                if hasattr(w, "os_saved"):
                    w.os_saved.connect(self._on_os_saved)
                return w

            elif key == "nuevo_lv":
                _cls = LVFormWidget
                if _cls is None:
                    from ui.widgets.lv_form_widget import LVFormWidget as _cls
                w = _cls()
                if hasattr(w, "os_saved"):
                    w.os_saved.connect(self._on_os_saved)
                return w

            elif key == "lote":
                _cls = BatchGeneratorWidget
                if _cls is None:
                    from ui.widgets.batch_generator_widget import BatchGeneratorWidget as _cls
                return _cls()

            elif key == "buscar_os":
                _cls = DashboardWidget
                if _cls is None:
                    from ui.widgets.dashboard_widget import DashboardWidget as _cls
                # Aplicar filtro RBAC según el rol del usuario activo
                rbac_filter = None
                if _HAS_SESSION and _session:
                    if _session.has_role("calibrador"):
                        rbac_filter = "calibrador"
                    elif _session.has_role("inspector"):
                        rbac_filter = "inspector"
                w = _cls(
                    title="Buscar / Editar Órdenes de Servicio",
                    rbac_filter=rbac_filter,
                )
                if hasattr(w, "os_selected"):
                    w.os_selected.connect(self._on_os_selected)
                if hasattr(w, "lp_selected"):
                    w.lp_selected.connect(self._on_lp_selected)
                if hasattr(w, "goto_escaneos"):
                    w.goto_escaneos.connect(self._on_goto_escaneos)
                # Navegacion desacoplada: senal limpia sin traversal de arbol
                if hasattr(w, "navegar_a"):
                    w.navegar_a.connect(self._navigate)
                if hasattr(w, "descarga_registrada"):
                    w.descarga_registrada.connect(lambda info: self._broadcast_descarga_registrada(info, source="buscar_os"))
                return w

            elif key == "control_recepcion":
                _cls = ControlRecepcionTab
                if _cls is None:
                    from ui.widgets.control_recepcion_tab import ControlRecepcionTab as _cls
                w = _cls()
                if hasattr(w, "goto_escaneos"):
                    w.goto_escaneos.connect(self._on_goto_escaneos)
                if hasattr(w, "descarga_registrada"):
                    w.descarga_registrada.connect(lambda info: self._broadcast_descarga_registrada(info, source="control_recepcion"))
                if hasattr(w, "factura_actualizada"):
                    w.factura_actualizada.connect(lambda info: self._broadcast_factura_actualizada(info, source="control_recepcion"))
                return w

            elif key == "recepcion_os":
                _cls = RecepcionWidget
                if _cls is None:
                    from ui.widgets.recepcion_widget import RecepcionWidget as _cls
                return _cls()

            elif key == "escaneos":
                _cls = ScannerWidget
                if _cls is None:
                    from ui.widgets.scanner_widget import ScannerWidget as _cls
                return _cls()

            elif key == "catalogos":
                _cls = CatalogosWidget
                if _cls is None:
                    from ui.widgets.catalogos_widget import CatalogosWidget as _cls
                return _cls()

            elif key == "configuracion":
                _cls = ConfiguracionWidget
                if _cls is None:
                    from ui.widgets.configuracion_widget import ConfiguracionWidget as _cls
                cfg_w = _cls()
                # Refrescar el dashboard cuando se haga un reset de pruebas
                cfg_w.folios_reseteados.connect(self._on_folios_reseteados)
                return cfg_w

            return self._build_placeholder(key)

        except ImportError as exc:
            logger.error("ImportError al crear página '%s': %s", key, exc)
            return self._build_placeholder(key, error=str(exc))
        except Exception as exc:
            logger.exception("Error al crear página '%s'", key)
            return self._build_placeholder(key, error=str(exc))

    def _build_placeholder(self, key: str, error: str = "", wip: bool = False) -> QWidget:
        """Página de marcador cuando el módulo no está disponible."""
        w = QWidget()
        w.setProperty("canvas", True)
        lay = QVBoxLayout(w)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(14)

        icon_char = "!" if (error or wip) else "i"
        lbl_icon = QLabel(icon_char)
        lbl_icon.setObjectName("placeholder_icon")
        lbl_icon.setProperty("role", "chip")
        lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_icon.setFixedSize(48, 48)
        lay.addWidget(lbl_icon, alignment=Qt.AlignmentFlag.AlignCenter)

        title = key.replace("_", " ").title() if not wip else "Próximamente"
        lbl_title = QLabel(title)
        lbl_title.setObjectName("placeholder_title")
        lbl_title.setProperty("role", "pageTitle")
        lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl_title)

        msg_text = f"Error de importación:\n{error}" if error else (
            "Este módulo estará disponible en la próxima versión." if wip
            else "Módulo en desarrollo."
        )
        lbl_msg = QLabel(msg_text)
        lbl_msg.setObjectName("placeholder_sub")
        lbl_msg.setProperty("role", "muted")
        lbl_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_msg.setWordWrap(True)
        lay.addWidget(lbl_msg)
        return w

    def _on_folios_reseteados(self) -> None:
        """Refresca el dashboard tras un reset de folios de prueba."""
        self.statusBar().showMessage("Folios reiniciados. Dashboard actualizado.", 6000)
        try:
            from ui.theme import show_toast
            show_toast(self, "Folios reiniciados y Dashboard actualizado.", level="success")
        except Exception:
            pass
        if "dashboard" in self._pages:
            dash = self._pages["dashboard"]
            if hasattr(dash, "refresh"):
                dash.refresh()
        # Limpiar cache de la página de configuración para forzar recreación limpia
        if "configuracion" in self._pages:
            old = self._pages.pop("configuracion")
            self._stack.removeWidget(old)
            old.deleteLater()

    # ── Slots ─────────────────────────────────────────────────────────────────

    def _on_os_selected(self, os_id: int) -> None:
        if "editar_os" in self._pages:
            old = self._pages.pop("editar_os")
            self._stack.removeWidget(old)
            old.deleteLater()
        try:
            from ui.widgets.os_form_widget import OSFormWidget
            w = OSFormWidget(os_id=os_id)
            w.os_saved.connect(self._on_os_saved)
            self._pages["editar_os"] = w
            self._stack.addWidget(w)
            self._stack.setCurrentWidget(w)
            self._current_key = "editar_os"
            self.statusBar().showMessage(f"Editando OS — ID: {os_id}")
        except Exception as exc:
            logger.exception("Error al abrir OS ID=%d", os_id)
            QMessageBox.critical(self, "Error", f"No se pudo abrir la OS:\n{exc}")

    def _on_lp_selected(self, os_id: int) -> None:
        if "editar_lp" in self._pages:
            old = self._pages.pop("editar_lp")
            self._stack.removeWidget(old)
            old.deleteLater()
        try:
            from ui.widgets.lp_form_widget import LPFormWidget
            w = LPFormWidget(os_id=os_id)
            w.os_saved.connect(self._on_os_saved)
            self._pages["editar_lp"] = w
            self._stack.addWidget(w)
            self._stack.setCurrentWidget(w)
            self._current_key = "editar_lp"
            self.statusBar().showMessage(f"Editando LP — ID: {os_id}")
        except Exception as exc:
            logger.exception("Error al abrir LP ID=%d", os_id)
            QMessageBox.critical(self, "Error", f"No se pudo abrir la LP:\n{exc}")

    def _on_lv_selected(self, os_id: int) -> None:
        if "editar_lv" in self._pages:
            old = self._pages.pop("editar_lv")
            self._stack.removeWidget(old)
            old.deleteLater()
        try:
            from ui.widgets.lv_form_widget import LVFormWidget
            w = LVFormWidget(os_id=os_id)
            w.os_saved.connect(self._on_os_saved)
            self._pages["editar_lv"] = w
            self._stack.addWidget(w)
            self._stack.setCurrentWidget(w)
            self._current_key = "editar_lv"
            self.statusBar().showMessage(f"Editando LV — ID: {os_id}")
        except Exception as exc:
            logger.exception("Error al abrir LV ID=%d", os_id)
            QMessageBox.critical(self, "Error", f"No se pudo abrir el LV:\n{exc}")

    def _on_goto_escaneos(self, folio: str) -> None:
        self._navigate("escaneos")
        w = self._pages.get("escaneos")
        if w and hasattr(w, "set_folio"):
            w.set_folio(folio)

    def _broadcast_descarga_registrada(self, info: dict, *, source: str = "") -> None:
        """Sincroniza badges ✓ Descargado e invalida cachés SWR entre Recepción, Dashboard y Buscar."""
        if not hasattr(self, "_pages"):
            return
        for key in ("dashboard", "buscar_os", "control_recepcion"):
            if key == source:
                continue
            page = self._pages.get(key)
            if page is not None and hasattr(page, "notificar_descarga_externa"):
                try:
                    page.notificar_descarga_externa(info)
                except Exception as exc_bc:
                    logger.debug("Sync descarga_registrada(%s) omitido: %s", key, exc_bc)

    def _broadcast_factura_actualizada(self, info: dict, *, source: str = "") -> None:
        """Sincroniza actualizaciones de Factura entre Dashboard Vendedores y Control de Recepción."""
        payload = dict(info or {}) if isinstance(info, dict) else {}
        try:
            self.factura_actualizada.emit(payload)
        except Exception:
            pass
        if source != "dashboard_vendedores":
            try:
                from ui.tabs.dashboard_vendedores_tab import _VEND_SWR_CACHE
                _VEND_SWR_CACHE.clear()
            except Exception:
                pass
        if not hasattr(self, "_pages"):
            return
        for key in ("control_recepcion", "dashboard_vendedores", "dashboard", "buscar_os"):
            if key == source:
                continue
            page = self._pages.get(key)
            if page is not None and hasattr(page, "notificar_factura_externa"):
                try:
                    page.notificar_factura_externa(payload)
                except Exception as exc_fc:
                    logger.debug("Sync factura_actualizada(%s) omitido: %s", key, exc_fc)

    def ir_a_informe_ajuste(self, folio_os: str) -> None:
        self._navigate("informes_ajuste")
        page = self._pages.get("informes_ajuste")
        if page and hasattr(page, "cargar_desde_os"):
            page.cargar_desde_os(folio_os)

    def _on_os_saved(self, folio: str) -> None:
        self.statusBar().showMessage(f"OS guardada: {folio}", 6000)
        if "dashboard" in self._pages:
            dash = self._pages["dashboard"]
            if hasattr(dash, "refresh"):
                dash.refresh()
        self._navigate("dashboard")

    def _sync_conn_widgets(self, connected: Optional[bool], mode_label: str = "", error_detail: str = "") -> None:
        self._conn_indicator.set_status(connected)
        if hasattr(self, "_header_conn_badge") and self._header_conn_badge is not None:
            if connected is True:
                lbl_ok = str(mode_label or "").strip() or "API Render"
                self._header_conn_badge.set_status(lbl_ok, "#34C759")
            elif connected is False:
                self._header_conn_badge.set_status("Sin conexión a Render", "#C8102E")
            else:
                self._header_conn_badge.set_status("Conectando…", "#FF9500")
        if hasattr(self, "_conn_error_banner") and self._conn_error_banner is not None:
            if connected is False:
                det = str(error_detail or "").strip()
                try:
                    import config as _cfg
                    log_hint = str(getattr(_cfg, "LOG_FILE", ""))
                except Exception:
                    log_hint = ""
                txt = "Sin conexión con el servidor Render"
                if det:
                    txt += f": {det[:180]}"
                if log_hint:
                    txt += f"  (Log: {log_hint})"
                self._lbl_conn_err.setText(txt)
                self._conn_error_banner.setVisible(True)
            else:
                self._conn_error_banner.setVisible(False)
        dash = self._pages.get("dashboard") if hasattr(self, "_pages") else None
        if dash is not None and hasattr(dash, "set_connection_status"):
            try:
                dash.set_connection_status(connected, mode_label)
            except Exception:
                pass

    def _on_retry_conn_clicked(self) -> None:
        self._sync_conn_widgets(None)
        self._check_connection_bg()
        cur_page = self._pages.get(self._current_key) if hasattr(self, "_pages") else None
        if cur_page is not None:
            for m_name in ("refresh", "on_tab_activated"):
                fn = getattr(cur_page, m_name, None)
                if callable(fn):
                    try:
                        fn()
                        break
                    except Exception:
                        pass

    def _test_connection(self) -> None:
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                self._sync_conn_widgets(None)
                ok, label, err = api_client.check_render_health()
                self._sync_conn_widgets(ok, label if ok else "", err)
                if ok:
                    QMessageBox.information(
                        self, "Conexión Exitosa",
                        f"Conexión con {label} establecida.\n\nURL: {api_client.base_url()}"
                    )
                else:
                    QMessageBox.warning(
                        self, "Sin Conexión a Render",
                        f"No se pudo conectar al servidor Render ({api_client.base_url()}).\n\n"
                        f"Detalle: {err or 'Sin respuesta'}"
                    )
                return
        except Exception:
            pass

        from database.connection import db_pool
        self._sync_conn_widgets(None)
        ok = db_pool.test_connection()
        self._sync_conn_widgets(ok, "PostgreSQL" if ok else "")
        if ok:
            ver = db_pool.get_server_version()
            QMessageBox.information(self, "Conexión Exitosa",
                                    f"Conexión a la base de datos establecida.\n\n{ver}")
        else:
            QMessageBox.warning(self, "Sin Conexión",
                                "No se pudo conectar a la base de datos.\n\n"
                                "Verifique:\n"
                                "  • La conexión a internet o servidor esté activa\n"
                                "  • El servidor PostgreSQL esté iniciado\n"
                                "  • Las credenciales en .env sean correctas")

    # ── Monitor de conexión (100% en QThreadPool, 0 I/O en hilo UI) ───────────

    def _start_conn_monitor(self) -> None:
        self._conn_timer = QTimer(self)
        self._conn_timer.timeout.connect(self._check_connection_bg)
        self._conn_timer.start(30_000)
        QTimer.singleShot(50, self._check_connection_bg)

    def _check_connection_bg(self) -> None:
        if getattr(self, "_closing", False) or self._conn_busy:
            return
        self._conn_busy = True
        self._conn_gen += 1
        init_pool = not self._db_initialized
        self._db_initialized = True
        QThreadPool.globalInstance().start(_ConnCheckWorker(self._conn_gen, self._bg_signals, initialize_pool=init_pool))

    def _on_conn_bg_done(self, gen_id: int, ok: object, mode_label: str, error_detail: str = "") -> None:
        self._conn_busy = False
        if gen_id != getattr(self, "_conn_gen", 0):
            return
        self._sync_conn_widgets(bool(ok), mode_label, error_detail)

    def _verify_restored_session_bg(self) -> None:
        saved = self._restored_session
        if not saved:
            return
        tok = str(saved.get("token") or "").strip()
        if not tok:
            return
        api_url = str(saved.get("api_url") or "").strip()
        QThreadPool.globalInstance().start(_VerifySessionWorker(self._bg_signals, tok, api_url))

    def _on_session_verify_done(self, status_str: str, payload: object) -> None:
        if status_str == "ok" and isinstance(payload, dict):
            try:
                from auth.session_store import save_session
                import config as _cfg
                if _HAS_SESSION and _session and _session.is_authenticated:
                    new_tok = str(payload.get("access_token") or "").strip()
                    if payload.get("renewed") and new_tok:
                        _session.update_tokens(new_tok)
                        dash = self._pages.get("dashboard") if hasattr(self, "_pages") else None
                        if dash is not None and not getattr(dash, "_cache_valid", False) and hasattr(dash, "refresh"):
                            dash.refresh(force=True)
                    eff_tok = _session.jwt_token or new_tok or str((self._restored_session or {}).get("token") or "")
                    roles_upd = [payload.get("rol") or payload.get("role") or _session.role]
                    acceso_kpi = bool(payload.get("tiene_acceso_kpi_global", False) or _session.has_role("admin"))
                    if hasattr(_session, "set_acceso_kpi_global"):
                        _session.set_acceso_kpi_global(acceso_kpi)
                    acceso_cca = bool(
                        payload.get("tiene_acceso_dashboard_cca", False)
                        or _session.has_role("admin")
                        or getattr(_session, "tiene_acceso_dashboard_cca", False)
                    )
                    if hasattr(_session, "set_acceso_dashboard_cca"):
                        _session.set_acceso_dashboard_cca(acceso_cca)
                    from services.dashboard_vendedores_service import puede_acceder_dashboard_vendedores as _puede_vend_mw
                    acceso_vend = bool(
                        payload.get("tiene_acceso_dashboard_vendedores", False)
                        or _puede_vend_mw(_session)
                    )
                    if hasattr(_session, "set_acceso_dashboard_vendedores"):
                        _session.set_acceso_dashboard_vendedores(acceso_vend)
                    if hasattr(self, "aplicar_permisos_rol"):
                        self.aplicar_permisos_rol()
                    save_session(
                        token=eff_tok,
                        refresh_token=str(_session.refresh_token or ""),
                        api_url=getattr(_cfg, "API_BASE_URL", ""),
                        usuario={
                            "id": payload.get("id") or _session.user_id,
                            "username": payload.get("username") or _session.username,
                            "nombre": payload.get("nombre_completo") or _session.nombre_completo,
                            "nombre_completo": payload.get("nombre_completo") or _session.nombre_completo,
                            "rol": roles_upd[0],
                            "roles": roles_upd,
                            "id_tecnico": payload.get("id_tecnico") or _session.id_tecnico,
                            "tiene_acceso_kpi_global": acceso_kpi,
                            "tiene_acceso_dashboard_cca": acceso_cca,
                            "tiene_acceso_dashboard_vendedores": acceso_vend,
                        },
                    )
            except Exception as exc:
                logger.debug("Actualización silenciosa session.dat: %s", exc)
            return

        if status_str == "unauthorized":
            logger.warning("Token persistido rechazado con HTTP 401/403; solicitando nuevo login.")
            self._expirar_sesion_a_login()

    # ── Alertas Admin: OS Concluidas sin Enviar (100% QThreadPool + RBAC) ──────

    @staticmethod
    def _es_usuario_admin_actual() -> bool:
        if not _HAS_SESSION or _session is None or not _session.is_authenticated:
            return False
        try:
            if _session.has_role("admin"):
                return True
            from auth.session_context import es_admin
            return bool(es_admin(_session))
        except Exception:
            return str(getattr(_session, "role", "") or "").strip().lower() in (
                "admin", "administrador", "superadmin", "jefe", "gerente", "gerencia", "direccion"
            )

    def _setup_tray_icon(self) -> None:
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                self._tray_icon = None
                return
            icon = _build_pesa_tray_icon()
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip("Servicios PESA — Alertas Administrativas")
            tray.messageClicked.connect(self._on_tray_alert_clicked)
            tray.show()
            self._tray_icon = tray
        except Exception as exc:
            logger.debug("QSystemTrayIcon no disponible: %s", exc)
            self._tray_icon = None

    def _detener_y_limpiar_alertas_admin(self, limpiar_notificados: bool = False) -> None:
        try:
            if hasattr(self, "_alertas_timer") and self._alertas_timer is not None:
                self._alertas_timer.stop()
        except Exception:
            pass
        self._alertas_busy = False
        self._alertas_gen += 1
        self._last_admin_alertas_payload = None
        if limpiar_notificados and hasattr(self, "_notified_alerta_keys"):
            self._notified_alerta_keys.clear()
        if hasattr(self, "_btn_alertas_bell") and self._btn_alertas_bell is not None:
            self._btn_alertas_bell.set_count(0, 0, 0)
            self._btn_alertas_bell.setVisible(False)
        dash = self._pages.get("dashboard") if hasattr(self, "_pages") else None
        if dash is not None and hasattr(dash, "actualizar_banner_alertas_envio"):
            try:
                dash.actualizar_banner_alertas_envio({"resumen": {"total_pendientes_grupos": 0}, "items": []})
            except Exception:
                pass

    def _sync_admin_alertas_rbac(self) -> None:
        is_adm = self._es_usuario_admin_actual()
        if not is_adm:
            self._detener_y_limpiar_alertas_admin(limpiar_notificados=True)
            return
        if hasattr(self, "_btn_alertas_bell") and self._btn_alertas_bell is not None:
            self._btn_alertas_bell.setVisible(True)
        if hasattr(self, "_alertas_timer") and self._alertas_timer is not None:
            if not self._alertas_timer.isActive():
                self._alertas_timer.start()
        QTimer.singleShot(3000, self._poll_admin_alertas_bg)

    def refrescar_alertas_admin_bg(self) -> None:
        if getattr(self, "_closing", False) or not self._es_usuario_admin_actual():
            return
        self._alertas_busy = False
        self._poll_admin_alertas_bg()

    def _poll_admin_alertas_bg(self) -> None:
        if getattr(self, "_closing", False) or self._alertas_busy or not self._es_usuario_admin_actual():
            return
        self._alertas_busy = True
        self._alertas_gen += 1
        QThreadPool.globalInstance().start(_AdminAlertasWorker(self._alertas_gen, self._bg_signals))

    def _on_admin_alertas_bg_done(self, gen_id: int, payload: object, err: str) -> None:
        self._alertas_busy = False
        if gen_id != getattr(self, "_alertas_gen", 0) or getattr(self, "_closing", False):
            return
        if not self._es_usuario_admin_actual():
            self._detener_y_limpiar_alertas_admin(limpiar_notificados=True)
            return
        if err or not isinstance(payload, dict):
            logger.debug("Sondeo alertas admin sin resultado: %s", err)
            return

        self._last_admin_alertas_payload = payload
        resumen = payload.get("resumen") or {}
        items = list(payload.get("items") or [])
        total_grupos = int(resumen.get("total_pendientes_grupos") or len(items))
        total_os = int(resumen.get("total_os_sin_enviar") or 0)
        criticas = int(resumen.get("criticas_24h") or 0)

        if hasattr(self, "_btn_alertas_bell") and self._btn_alertas_bell is not None:
            self._btn_alertas_bell.setVisible(True)
            self._btn_alertas_bell.set_count(total_grupos, total_os, criticas)

        dash = self._pages.get("dashboard") if hasattr(self, "_pages") else None
        if dash is not None and hasattr(dash, "actualizar_banner_alertas_envio"):
            try:
                dash.actualizar_banner_alertas_envio(payload)
            except Exception as exc_dash:
                logger.debug("Banner alertas dashboard omitido: %s", exc_dash)

        nuevos: list[dict] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            mins = int(it.get("minutos_espera") or 0)
            if mins < 30:
                continue
            k = str(it.get("key") or it.get("folios_resumen") or "").strip()
            if k and k not in self._notified_alerta_keys:
                self._notified_alerta_keys.add(k)
                nuevos.append(it)

        if nuevos:
            self._emitir_notificacion_nativa_alertas(nuevos, total_grupos, total_os, criticas)

    def _emitir_notificacion_nativa_alertas(
        self,
        nuevos: list[dict],
        total_grupos: int,
        total_os: int,
        criticas: int,
    ) -> None:
        if not self._es_usuario_admin_actual() or not nuevos:
            return
        tray = getattr(self, "_tray_icon", None)
        if tray is None or not tray.isVisible():
            return
        try:
            if len(nuevos) == 1:
                it0 = nuevos[0]
                body = (
                    f"{it0.get('folios_resumen') or 'OS'} ({it0.get('cliente') or 'Cliente'})"
                    f" — {it0.get('tiempo_espera_texto') or 'Pendiente de envío'}.\n"
                    "Haz clic aquí para abrir y enviar al cliente."
                )
            else:
                resumen_fols = ", ".join(str(x.get("folios_resumen") or "") for x in nuevos[:3] if x.get("folios_resumen"))
                extra = f" y {len(nuevos) - 3} más" if len(nuevos) > 3 else ""
                body = (
                    f"{len(nuevos)} nuevo(s) pendiente(s) de envío ({resumen_fols}{extra}).\n"
                    f"Total acumulado: {total_grupos} pendiente(s) ({total_os} OS)."
                )
            icon_msg = (
                QSystemTrayIcon.MessageIcon.Warning
                if criticas > 0
                else QSystemTrayIcon.MessageIcon.Information
            )
            tray.showMessage("PESA — OS Concluidas sin Enviar", body, icon_msg, 9000)
        except Exception as exc_tray:
            logger.debug("No se pudo mostrar notificación nativa: %s", exc_tray)

    def _on_tray_alert_clicked(self) -> None:
        if not self._es_usuario_admin_actual():
            return
        try:
            self.showNormal()
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        self.abrir_centro_alertas_envio()

    def _on_alertas_dialog_updated(self, data: object) -> None:
        if not isinstance(data, dict) or not self._es_usuario_admin_actual():
            return
        filtros = data.get("filtros") or {}
        if (
            int(filtros.get("dias_ventana", 30)) == 30
            and int(filtros.get("minutos_gracia", 30)) == 30
            and not str(filtros.get("tecnico") or "").strip()
        ):
            prev_os = int(((self._last_admin_alertas_payload or {}).get("resumen") or {}).get("total_os_sin_enviar") or 0)
            new_os = int((data.get("resumen") or {}).get("total_os_sin_enviar") or 0)
            self._last_admin_alertas_payload = data
            resumen = data.get("resumen") or {}
            items = list(data.get("items") or [])
            total_grupos = int(resumen.get("total_pendientes_grupos") or len(items))
            criticas = int(resumen.get("criticas_24h") or 0)
            if hasattr(self, "_btn_alertas_bell") and self._btn_alertas_bell is not None:
                self._btn_alertas_bell.setVisible(True)
                self._btn_alertas_bell.set_count(total_grupos, new_os, criticas)
            dash = self._pages.get("dashboard") if hasattr(self, "_pages") else None
            if dash is not None and hasattr(dash, "actualizar_banner_alertas_envio"):
                try:
                    dash.actualizar_banner_alertas_envio(data)
                except Exception:
                    pass
            if new_os < prev_os and dash is not None and hasattr(dash, "refresh"):
                try:
                    dash.refresh(force=True)
                except Exception:
                    pass

    def abrir_centro_alertas_envio(self) -> None:
        if not self._es_usuario_admin_actual():
            return
        from ui.dialogs.admin_alertas_dialog import AdminAlertasEnvioDialog

        dlg = AdminAlertasEnvioDialog(initial_payload=self._last_admin_alertas_payload, parent=self)
        dlg.alertas_actualizadas.connect(self._on_alertas_dialog_updated)
        dlg.exec()
        self.refrescar_alertas_admin_bg()

    def _limpiar_caches_memoria(self) -> None:
        self._detener_y_limpiar_alertas_admin(limpiar_notificados=True)
        try:
            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
            GLOBAL_PDF_RENDER_CACHE.clear()
        except Exception:
            pass
        for page in list(self._pages.values()):
            if hasattr(page, "clear_cache"):
                try:
                    page.clear_cache()
                except Exception:
                    pass

    def _expirar_sesion_a_login(self) -> None:
        try:
            from auth.session_store import clear_session
            clear_session()
        except Exception:
            pass
        self._limpiar_caches_memoria()
        try:
            if _HAS_SESSION and _session:
                _session.logout()
        except Exception:
            pass
        try:
            from ui.theme import show_toast
            show_toast(self, "Tu sesión expiró, inicia sesión nuevamente", level="warning")
        except Exception:
            pass
        self._abrir_login_reingreso()

    def _abrir_login_reingreso(self) -> None:
        self.hide()
        try:
            from ui.dialogs.login_dialog import LoginDialog
            from PyQt6.QtWidgets import QDialog

            app = QApplication.instance()
            app.setQuitOnLastWindowClosed(False)

            dlg = LoginDialog()
            app._login_dlg = dlg

            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.aplicar_permisos_rol()
                if "dashboard" in self._pages:
                    dash = self._pages["dashboard"]
                    if hasattr(dash, "refresh"):
                        dash.refresh()
                self._navigate("dashboard")
                app.setQuitOnLastWindowClosed(True)
                self.show()
            else:
                QApplication.quit()
        except Exception as exc:
            logger.exception("Error al mostrar login después de cerrar sesión: %s", exc)
            QApplication.quit()

    # ── Cerrar Sesión ─────────────────────────────────────────────────────────

    def _on_cerrar_sesion(self) -> None:
        """
        Muestra confirmación, elimina `session.dat`, limpia cachés en memoria y regresa al login.
        """
        resp = QMessageBox.question(
            self,
            "Cerrar Sesión",
            "¿Deseas cerrar la sesión actual?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        # 1. Eliminar sesión persistida en DPAPI y cachés SWR/LRU
        try:
            from auth.session_store import clear_session
            clear_session()
        except Exception as exc:
            logger.warning("Error al eliminar session.dat: %s", exc)
        self._limpiar_caches_memoria()

        # 2. Destruir contexto en memoria
        try:
            if _HAS_SESSION and _session:
                _session.logout()
        except Exception as exc:
            logger.warning("Error al limpiar sesión: %s", exc)

        # 3. Mostrar login nuevamente
        self._abrir_login_reingreso()

    # ── Cierre ────────────────────────────────────────────────────────────────

    def closeEvent(self, event) -> None:
        self._closing = True
        try:
            if hasattr(self, "_resize_debounce") and self._resize_debounce is not None:
                self._resize_debounce.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "_conn_timer") and self._conn_timer is not None:
                self._conn_timer.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "_alertas_timer") and self._alertas_timer is not None:
                self._alertas_timer.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "_tray_icon") and self._tray_icon is not None:
                self._tray_icon.hide()
        except Exception:
            pass
        try:
            for page in list(self._pages.values()):
                try:
                    page.close()
                except Exception:
                    pass
        except Exception:
            pass
        try:
            QThreadPool.globalInstance().waitForDone(2000)
        except Exception:
            pass
        try:
            from ui.theme import theme_manager
            theme_manager.unsubscribe(self.apply_theme)
        except Exception:
            pass
        try:
            from database.connection import db_pool
            db_pool.close_all()
        except Exception:
            pass
        logger.info("Aplicación cerrada correctamente.")
        super().closeEvent(event)
    @property
    def generar_formatos_widget(self):
        """Devuelve el widget de Generar Formatos (lote)."""
        if "lote" not in self._pages:
            w = self._create_page("lote")
            self._pages["lote"] = w
            self._stack.addWidget(w)
            if hasattr(w, "apply_responsive_profile"):
                try:
                    w.apply_responsive_profile(responsive_manager.current_profile)
                except Exception:
                    pass
        return self._pages.get("lote")

    def ir_a_generar_formato(self, tipo_documento: str) -> None:
        """
        1. Cambia el índice del QStackedWidget al formulario de 'Generar Formatos'.
        2. Llama al método interno para seleccionar la tarjeta correspondiente.
        """
        self._navigate("lote")
        if hasattr(self.generar_formatos_widget, "seleccionar_tipo_documento"):
            self.generar_formatos_widget.seleccionar_tipo_documento(tipo_documento)
