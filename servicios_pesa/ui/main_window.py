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
from PyQt6.QtGui     import QFont, QColor, QPainter, QPen, QPainterPath
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QPushButton, QLabel, QStackedWidget, QStatusBar,
    QFrame, QMessageBox, QSizePolicy, QScrollArea,
    QApplication, QTabWidget,
)

from config import APP_NAME, APP_VERSION, WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT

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

_ICON_MAP: dict[str, str] = {k: k for k, *_ in _NAV_ITEMS}


class VectorNavIcon(QWidget):
    """Dibuja iconos vectoriales geométricos limpios (1.7px) para navegación corporativa."""

    def __init__(self, icon_key: str, color: str = "#475569", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._key = icon_key
        self._color = QColor(color)
        self.setFixedSize(20, 20)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_color(self, hex_color: str) -> None:
        self._color = QColor(hex_color)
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
            p.setBrush(QColor(_P["surface"]))
            p.drawEllipse(QRectF(6.0, 4.2, 3.6, 3.6))
            p.drawEllipse(QRectF(11.5, 8.2, 3.6, 3.6))
            p.drawEllipse(QRectF(7.5, 12.2, 3.6, 3.6))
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
        else:
            p.drawRoundedRect(QRectF(4.0, 4.0, 12.0, 12.0), 2.0, 2.0)
        p.end()


# ══════════════════════════════════════════════════════════════════════════════
# SidebarNavButton — Botón de navegación corporativo Básculas PESA
# ══════════════════════════════════════════════════════════════════════════════
class SidebarNavButton(QPushButton):
    """
    Botón de navegación minimalista corporativo (#FFFFFF / #FFF1F2 + #C8102E).
    """
    def __init__(self, icon: str, label: str, tooltip: str, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._icon    = icon
        self._label   = label
        self._active  = False
        self._collapsed = False

        self.setToolTip("")
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._build_layout()
        self._apply_inactive()

    def _build_layout(self):
        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(12, 0, 10, 0)
        lay.setSpacing(10)

        self._lbl_icon = VectorNavIcon(self._icon, "#475569", self)
        lay.addWidget(self._lbl_icon)

        self._lbl_text = QLabel(self._label)
        self._lbl_text.setStyleSheet("font-size: 13px; font-weight: 500; background: transparent;")
        self._lbl_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_text, stretch=1)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        if collapsed:
            self._lbl_text.hide()
            self._lay.setContentsMargins(9, 0, 9, 0)
        else:
            self._lbl_text.show()
            self._lay.setContentsMargins(12, 0, 10, 0)

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._apply_active()
        else:
            self._apply_inactive()

    def apply_theme(self, _is_dark: bool = False) -> None:
        if self._active:
            self._apply_active()
        else:
            self._apply_inactive()

    def _apply_active(self):
        from ui.theme import PALETTE as _P
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {_P['surface_muted']};
                border: none;
                border-left: 3px solid {_P['brand_accent']};
                border-radius: 10px;
                margin: 2px 8px;
            }}
        """)
        self._lbl_icon.set_color(_P["brand_accent"])
        self._lbl_text.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {_P['brand_accent']}; background: transparent;"
        )

    def _apply_inactive(self):
        from ui.theme import PALETTE as _P
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                border: none;
                border-left: 3px solid transparent;
                border-radius: 10px;
                margin: 2px 8px;
            }}
            QPushButton:hover {{
                background-color: {_P['surface_hover']};
            }}
            QPushButton:pressed {{
                background-color: {_P['border']};
            }}
        """)
        self._lbl_icon.set_color(_P["text_secondary"])
        self._lbl_text.setStyleSheet(
            f"font-size: 13px; font-weight: 500; color: {_P['text_secondary']}; background: transparent;"
        )

    def is_active(self) -> bool:
        return self._active


# ══════════════════════════════════════════════════════════════════════════════
# UserChip — Chip del usuario en la parte inferior del sidebar
# ══════════════════════════════════════════════════════════════════════════════
class UserChip(QFrame):
    """Muestra el usuario activo y su rol con diseño pill-chip."""

    _ROLE_COLORS = {
        "admin":     ("#C8102E", "#F5F5F7"),
        "logistica": ("#0F172A", "#F5F5F7"),
        "servicio":  ("#334155", "#F5F5F7"),
        "recepcion": ("#334155", "#F5F5F7"),
    }

    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setObjectName("user_chip")
        self.setFixedHeight(56)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        # Avatar circular
        self._avatar = QLabel("·")
        self._avatar.setFixedSize(34, 34)
        self._avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar.setStyleSheet("""
            background-color: #E63946;
            color: white;
            font-size: 14px;
            font-weight: 700;
            border-radius: 17px;
        """)
        lay.addWidget(self._avatar)

        # Nombre + rol
        info_lay = QVBoxLayout()
        info_lay.setSpacing(1)
        info_lay.setContentsMargins(0, 0, 0, 0)

        self._lbl_name = QLabel("—")
        self._lbl_name.setObjectName("user_name")

        self._lbl_role = QLabel("")
        self._lbl_role.setObjectName("user_role")

        info_lay.addWidget(self._lbl_name)
        info_lay.addWidget(self._lbl_role)
        lay.addLayout(info_lay, stretch=1)

        self._update_frame_style()

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed:
            self._lbl_name.hide()
            self._lbl_role.hide()
        else:
            self._lbl_name.show()
            self._lbl_role.show()

    def _update_frame_style(self):
        from ui.theme import PALETTE as _P
        self.setStyleSheet(f"""
            QFrame#user_chip {{
                background-color: {_P['surface_elevated']};
                border-radius: 10px;
                border: 1px solid {_P['border']};
            }}
        """)

    def apply_theme(self, _is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P
        self._update_frame_style()
        self._lbl_name.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {_P['text_primary']}; background: transparent;"
        )
        self._lbl_role.setStyleSheet(
            f"font-size: 10.5px; color: {_P['text_secondary']}; font-weight: 500; background: transparent;"
        )

    def update_user(self, nombre: str, role: str) -> None:
        """Actualiza el chip con los datos del usuario autenticado."""
        from ui.theme import PALETTE as _P
        initials = "".join(p[0].upper() for p in nombre.split() if p)[:2] or "US"
        color, _bg = self._ROLE_COLORS.get(role, ("#C8102E", _P["surface_elevated"]))

        self._avatar.setText(initials)
        self._avatar.setStyleSheet(f"""
            background-color: {color};
            color: white;
            font-size: 13px;
            font-weight: 700;
            border-radius: 17px;
        """)
        self._lbl_name.setText(nombre)
        self._lbl_name.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {_P['text_primary']}; background: transparent;"
        )

        role_labels = {
            "admin": "Administrador", "logistica": "Logística",
            "servicio": "Técnico de Campo", "recepcion": "Recepción",
        }
        self._lbl_role.setText(role_labels.get(role, role.title()))
        self._lbl_role.setStyleSheet(
            f"font-size: 10.5px; color: {_P['text_secondary']}; font-weight: 500; background: transparent;"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ConnectionIndicator — Estado de conexión BD (punto semántico 6px)
# ══════════════════════════════════════════════════════════════════════════════
class ConnectionIndicator(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._connected: Optional[bool] = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 4, 14, 4)
        lay.setSpacing(6)

        self._dot = QLabel()
        self._dot.setFixedSize(6, 6)

        self._lbl = QLabel("Verificando…")
        lay.addWidget(self._dot)
        lay.addWidget(self._lbl, stretch=1)
        self.set_status(None)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed:
            self._lbl.hide()
        else:
            self._lbl.show()

    def apply_theme(self, _is_dark: bool = False) -> None:
        self.set_status(self._connected)

    def set_status(self, connected: Optional[bool]) -> None:
        from ui.theme import PALETTE as _P
        self._connected = connected
        self._lbl.setStyleSheet(
            f"font-size: 10.5px; color: {_P['text_secondary']}; font-weight: 500; background: transparent;"
        )
        if connected is True:
            self._dot.setStyleSheet(f"background-color: {_P['dot_green']}; border-radius: 3px;")
            self._lbl.setText("BD Conectada")
        elif connected is False:
            self._dot.setStyleSheet(f"background-color: {_P['dot_red']}; border-radius: 3px;")
            self._lbl.setText("Sin conexión")
        else:
            self._dot.setStyleSheet(f"background-color: {_P['dot_amber']}; border-radius: 3px;")
            self._lbl.setText("Verificando…")


class _MainBgSignals(QObject):
    conn_checked = pyqtSignal(int, object, str, str)
    session_checked = pyqtSignal(str, object)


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

    def __init__(self, restored_session: Optional[dict] = None) -> None:
        t0 = time.perf_counter()
        super().__init__()
        self._pages:       dict[str, QWidget] = {}
        self._nav_buttons: dict[str, SidebarNavButton] = {}
        self._current_key: str = ""
        self._page_meta:   dict[str, tuple[str, str, str]] = {}  # key → (icon, label, tooltip)
        self._sidebar_collapsed: bool = False
        self._restored_session = restored_session
        self._db_initialized = False
        self._conn_busy = False
        self._conn_gen = 0
        self._closing = False
        self._bg_signals = _MainBgSignals(self)
        self._bg_signals.conn_checked.connect(self._on_conn_bg_done)
        self._bg_signals.session_checked.connect(self._on_session_verify_done)

        self._setup_window()
        self._setup_ui()
        self._setup_statusbar()
        self._start_conn_monitor()

        try:
            from ui.theme import theme_manager
            theme_manager.subscribe(self.apply_theme)
            self.apply_theme(theme_manager.is_dark)
        except Exception:
            pass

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

        self.showMaximized()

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
        self._sidebar_expanded_width = 210 if avail_w <= 1440 else 224
        sb.setFixedWidth(self._sidebar_expanded_width)

        lay = QVBoxLayout(sb)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ── Logo / Marca ───────────────────────────────────────────────────────
        self._brand_widget = QWidget()
        self._brand_widget.setObjectName("sidebar_brand")
        self._brand_widget.setFixedHeight(72)
        bl = QVBoxLayout(self._brand_widget)
        bl.setContentsMargins(16, 18, 14, 8)
        bl.setSpacing(2)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)

        icon_box = QFrame()
        icon_box.setObjectName("sidebar_brand_box")
        icon_box.setStyleSheet("""
            QFrame#sidebar_brand_box {
                background: #C8102E;
                border: 1px solid #C8102E;
                border-radius: 8px;
            }
        """)
        icon_box.setFixedSize(34, 34)
        ib_lay = QHBoxLayout(icon_box)
        ib_lay.setContentsMargins(0, 0, 0, 0)
        ib_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ib_lay.addWidget(VectorNavIcon("brand", "#FFFFFF", icon_box))
        brand_row.addWidget(icon_box)

        name_lay = QVBoxLayout()
        name_lay.setSpacing(0)
        self._lbl_brand_name = QLabel("Básculas PESA")
        self._lbl_brand_sub = QLabel("ERP Metrológico")
        name_lay.addWidget(self._lbl_brand_name)
        name_lay.addWidget(self._lbl_brand_sub)
        brand_row.addLayout(name_lay, stretch=1)
        bl.addLayout(brand_row)
        lay.addWidget(self._brand_widget)

        # Separador fino
        self._sep_top = self._hsep()
        lay.addWidget(self._sep_top)
        lay.addSpacing(8)

        # ── Navegación ────────────────────────────────────────────────────────
        self._sec_nav_label = QLabel("MENÚ")
        self._sec_nav_label.setObjectName("sidebar_section")
        lay.addWidget(self._sec_nav_label)

        for key, icon, label, tip, roles in _NAV_ITEMS:
            icon_char = _ICON_MAP.get(key, icon)
            btn = SidebarNavButton(icon_char, label, tip)
            btn.clicked.connect(lambda _=False, k=key: self._navigate(k))
            self._nav_buttons[key] = btn
            self._page_meta[key] = (icon_char, label, tip)
            lay.addWidget(btn)
            btn.setVisible(False)

        lay.addStretch()
        self._sep_bot = self._hsep()
        lay.addWidget(self._sep_bot)
        lay.addSpacing(8)

        # ── Chip de usuario ────────────────────────────────────────────────────
        self._user_chip = UserChip()
        if _HAS_SESSION and _session and _session.is_authenticated:
            self._user_chip.update_user(_session.nombre_completo, _session.role)
        else:
            self._user_chip.update_user("Sin sesión", "—")

        chip_wrapper = QWidget()
        chip_wrapper.setStyleSheet("background: transparent;")
        cw = QHBoxLayout(chip_wrapper)
        cw.setContentsMargins(8, 4, 8, 4)
        cw.addWidget(self._user_chip)
        lay.addWidget(chip_wrapper)

        # ── Botón compacto de cambio rápido de tema (Sol / Luna) ───────────────
        self._btn_theme_toggle = QPushButton()
        self._btn_theme_toggle.setObjectName("btn_theme_toggle")
        self._btn_theme_toggle.setFixedHeight(32)
        self._btn_theme_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_theme_toggle.setToolTip("Alternar entre Modo Claro y Modo Oscuro")
        tt_lay = QHBoxLayout(self._btn_theme_toggle)
        tt_lay.setContentsMargins(10, 0, 10, 0)
        tt_lay.setSpacing(8)
        self._theme_icon = VectorNavIcon("moon", "#6E6E73", self._btn_theme_toggle)
        self._theme_lbl = QLabel("Modo Oscuro")
        self._theme_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        tt_lay.addWidget(self._theme_icon)
        tt_lay.addWidget(self._theme_lbl, stretch=1)
        self._btn_theme_toggle.clicked.connect(self._on_toggle_theme)
        lay.addWidget(self._btn_theme_toggle)

        # ── Botón Cerrar Sesión ────────────────────────────────────────────────
        self._btn_logout = QPushButton("Cerrar Sesión")
        self._btn_logout.setObjectName("btn_logout")
        self._btn_logout.setFixedHeight(32)
        self._btn_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_logout.setToolTip("")
        self._btn_logout.clicked.connect(self._on_cerrar_sesion)
        lay.addWidget(self._btn_logout)

        # ── Indicador de conexión + Versión (sin superposición) ───────────────
        self._conn_indicator = ConnectionIndicator()
        lay.addWidget(self._conn_indicator)

        lay.addSpacing(2)

        # Versión — color muy discreto, no compite con el resto
        self._ver_label = QLabel(f"v{APP_VERSION}")
        lay.addWidget(self._ver_label)

        return sb

    def _on_toggle_theme(self) -> None:
        try:
            from ui.theme import theme_manager
            theme_manager.toggle_light_dark()
        except Exception as exc:
            logger.warning("Error cambiando tema: %s", exc)

    def apply_theme(self, is_dark: bool) -> None:
        """Actualiza Sidebar, Header, StatusBar y controles del shell en vivo."""
        from ui.theme import PALETTE as _P
        sb_bg = _P["surface"]
        canvas = _P["canvas"]
        elevated = _P["surface_elevated"]
        hover = _P["surface_hover"]
        border = _P["border"]
        tp = _P["text_primary"]
        ts = _P["text_secondary"]
        tt = _P["text_tertiary"]
        accent = _P["brand_accent"]

        if hasattr(self, "_content_wrapper"):
            self._content_wrapper.setStyleSheet(f"QWidget#content_wrapper {{ background-color: {canvas}; }}")
        if hasattr(self, "_stack"):
            self._stack.setStyleSheet(f"QStackedWidget#main_stack {{ background-color: {canvas}; }}")

        if hasattr(self, "_sidebar"):
            self._sidebar.setStyleSheet(f"""
                QWidget#sidebar {{
                    background-color: {sb_bg};
                    border-right: 1px solid {border};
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
                f"font-size: 14px; font-weight: 700; color: {tp}; letter-spacing: -0.2px;"
            )
        if hasattr(self, "_lbl_brand_sub"):
            self._lbl_brand_sub.setStyleSheet(
                f"font-size: 10px; color: {ts}; letter-spacing: 0.4px; font-weight: 600;"
            )
        if hasattr(self, "_sec_nav_label"):
            self._sec_nav_label.setStyleSheet(
                f"color: {tt}; font-size: 10px; font-weight: 700; "
                "letter-spacing: 1.2px; padding-left: 16px; padding-bottom: 4px;"
            )
        for sep_attr in ("_sep_top", "_sep_bot"):
            sep = getattr(self, sep_attr, None)
            if sep is not None:
                sep.setStyleSheet(f"background: {border}; border: none; margin: 0 12px;")

        if hasattr(self, "_btn_theme_toggle"):
            self._btn_theme_toggle.setStyleSheet(f"""
                QPushButton#btn_theme_toggle {{
                    background: {elevated if is_dark else sb_bg};
                    color: {tp};
                    border: 1px solid {border};
                    border-radius: 7px;
                    margin: 2px 8px 4px 8px;
                    padding: 0 6px;
                }}
                QPushButton#btn_theme_toggle:hover {{
                    background: {hover};
                    border-color: {ts};
                }}
            """)
            self._theme_icon._key = "sun" if is_dark else "moon"
            self._theme_icon.set_color("#FF9F0A" if is_dark else ts)
            self._theme_lbl.setText("Modo Claro" if is_dark else "Modo Oscuro")
            self._theme_lbl.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {tp}; background: transparent;"
            )

        if hasattr(self, "_btn_logout"):
            self._btn_logout.setStyleSheet(f"""
                QPushButton#btn_logout {{
                    background: {elevated if is_dark else sb_bg};
                    color: {ts};
                    border: 1px solid {border};
                    border-radius: 7px;
                    font-size: 12px;
                    font-weight: 600;
                    margin: 2px 8px 4px 8px;
                    padding: 0 8px;
                }}
                QPushButton#btn_logout:hover {{
                    background: {hover};
                    color: {accent};
                    border-color: {accent};
                }}
                QPushButton#btn_logout:pressed {{
                    background: {elevated};
                }}
            """)
        if hasattr(self, "_ver_label"):
            self._ver_label.setStyleSheet(
                f"color: {tt}; font-size: 9px; padding-left: 16px; padding-bottom: 10px;"
            )

        if hasattr(self, "_header"):
            self._header.setStyleSheet(f"""
                QWidget#content_header {{
                    background-color: {sb_bg};
                    border-bottom: 1px solid {border};
                }}
                QWidget#content_header QLabel {{
                    border: none;
                    background-color: transparent;
                }}
            """)
        if hasattr(self, "_lbl_breadcrumb"):
            self._lbl_breadcrumb.setStyleSheet(
                f"color: {tp}; font-size: 15px; font-weight: 700; letter-spacing: -0.2px; background: transparent;"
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
        """Alterna el menú lateral entre modo expandido (220px), riel compacto (54px) y oculto (0px) con QPropertyAnimation."""
        if not hasattr(self, "_sidebar_mode"):
            self._sidebar_mode = 0  # 0: 220px, 1: 54px, 2: 0px

        self._sidebar_mode = (self._sidebar_mode + 1) % 3
        
        target_w = getattr(self, "_sidebar_expanded_width", 210)
        if self._sidebar_mode == 1:
            target_w = 54
        elif self._sidebar_mode == 2:
            target_w = 0

        self._sidebar_collapsed = (self._sidebar_mode != 0)
        is_hidden = (self._sidebar_mode == 2)

        start_w = self._sidebar.width()

        # Animación QPropertyAnimation sobre maximumWidth y minimumWidth
        self._anim_group = QParallelAnimationGroup(self)

        anim_max = QPropertyAnimation(self._sidebar, b"maximumWidth")
        anim_max.setDuration(220)
        anim_max.setStartValue(start_w)
        anim_max.setEndValue(target_w)
        anim_max.setEasingCurve(QEasingCurve.Type.InOutCubic)

        anim_min = QPropertyAnimation(self._sidebar, b"minimumWidth")
        anim_min.setDuration(220)
        anim_min.setStartValue(start_w)
        anim_min.setEndValue(target_w)
        anim_min.setEasingCurve(QEasingCurve.Type.InOutCubic)

        self._anim_group.addAnimation(anim_max)
        self._anim_group.addAnimation(anim_min)

        # Actualizar visibilidad
        if is_hidden:
            self._sidebar.setVisible(False)
        else:
            self._sidebar.setVisible(True)

        if hasattr(self, "_lbl_brand_name"):
            self._lbl_brand_name.setVisible(not self._sidebar_collapsed)
        if hasattr(self, "_lbl_brand_sub"):
            self._lbl_brand_sub.setVisible(not self._sidebar_collapsed)
        if hasattr(self, "_sec_nav_label"):
            self._sec_nav_label.setVisible(not self._sidebar_collapsed)
        if hasattr(self, "_ver_label"):
            self._ver_label.setVisible(not self._sidebar_collapsed)
        if hasattr(self, "_btn_logout"):
            self._btn_logout.setText("Salir" if self._sidebar_collapsed else "Cerrar Sesión")
        if hasattr(self, "_theme_lbl"):
            self._theme_lbl.setVisible(not self._sidebar_collapsed)
        if hasattr(self, "_user_chip"):
            self._user_chip.set_collapsed(self._sidebar_collapsed)
        if hasattr(self, "_conn_indicator"):
            self._conn_indicator.set_collapsed(self._sidebar_collapsed)

        for btn in self._nav_buttons.values():
            btn.set_collapsed(self._sidebar_collapsed)

        self._anim_group.start()

    def _build_header(self) -> QWidget:
        """TopBar (56px) estilo macOS con título de vista, estado discreto de PostgreSQL y acción primaria."""
        header = QWidget()
        header.setObjectName("content_header")
        header.setFixedHeight(56)

        lay = QHBoxLayout(header)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(8)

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

        # Paso 2: mostrar solo los permitidos para el rol activo
        for key in allowed:
            if key in self._nav_buttons:
                self._nav_buttons[key].setVisible(True)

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

            if hasattr(self, "_btn_header_nuevo") and self._btn_header_nuevo is not None:
                can_create = "lote" in allowed
                self._btn_header_nuevo.setVisible(can_create and self._current_key not in ("dashboard", "lote"))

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
            if hasattr(self, "_btn_header_nuevo") and self._btn_header_nuevo is not None:
                self._btn_header_nuevo.setVisible(("lote" in allowed) and key not in ("dashboard", "lote"))
            self.statusBar().showMessage("Listo")
            logger.info("[PERF] Navegación UI a '%s' completada en %.1f ms", key, (time.perf_counter() - t_nav0) * 1000.0)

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
                if not (
                    _HAS_SESSION
                    and _session
                    and (
                        _session.has_role("admin")
                        or _session.has_role("logistica")
                        or _session.has_role("recepcion")
                    )
                ):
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
                        },
                    )
            except Exception as exc:
                logger.debug("Actualización silenciosa session.dat: %s", exc)
            return

        if status_str == "unauthorized":
            logger.warning("Token persistido rechazado con HTTP 401/403; solicitando nuevo login.")
            self._expirar_sesion_a_login()

    def _limpiar_caches_memoria(self) -> None:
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
            if hasattr(self, "_conn_timer") and self._conn_timer is not None:
                self._conn_timer.stop()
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
        return self._pages.get("lote")

    def ir_a_generar_formato(self, tipo_documento: str) -> None:
        """
        1. Cambia el índice del QStackedWidget al formulario de 'Generar Formatos'.
        2. Llama al método interno para seleccionar la tarjeta correspondiente.
        """
        self._navigate("lote")
        if hasattr(self.generar_formatos_widget, "seleccionar_tipo_documento"):
            self.generar_formatos_widget.seleccionar_tipo_documento(tipo_documento)
