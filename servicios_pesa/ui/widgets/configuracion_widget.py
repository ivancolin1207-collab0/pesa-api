"""
configuracion_widget.py — Panel de Configuración del Sistema — Servicios PESA v2.1

Secciones:
  • Estado de Conexión a BD (con reconexión)
  • Configuración de Red / BD
  • Zona de Administrador (solo admin):
      - Reset de Folios y Pruebas  ← nueva sección peligrosa
  • Información del sistema
"""
from __future__ import annotations

import logging
import datetime
import platform
import sys
from typing import Optional

from PyQt6.QtCore    import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QLineEdit, QScrollArea,
    QMessageBox, QSizePolicy, QProgressBar, QSpinBox, QButtonGroup,
)
from PyQt6.QtGui import QFont, QColor

from ui.theme import PALETTE as _P, theme_manager as _theme_manager

logger = logging.getLogger(__name__)

# ─── Dependencias opcionales ──────────────────────────────────────────────────
try:
    from database.connection import db_pool
    _HAS_DB = True
except ImportError:
    _HAS_DB = False
    db_pool = None

try:
    from auth.session_context import session
    _HAS_SESSION = True
except ImportError:
    _HAS_SESSION = False
    session = None

try:
    import config as _cfg
    _DB_CFG = _cfg.DB_CONFIG
except Exception:
    _DB_CFG = {}

# ─── Paleta Apple Minimalist (macOS Sequoia v3.3.1) ───────────────────────────
_BG    = "#F5F5F7"
_WHITE = "#FFFFFF"
_DARK  = "#1D1D1F"
_GRAY  = "#6E6E73"
_RED   = "#C8102E"
_BLUE  = "#C8102E"
_GREEN = "#34C759"
_AMBER = "#FF9500"


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════
def _section_card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("cfg_section_card")
    card.setProperty("card", True)
    lay = QVBoxLayout(card)
    lay.setContentsMargins(20, 18, 20, 18)
    lay.setSpacing(14)
    return card, lay


def _section_title(text: str, icon: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
    return lbl


def _sep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFixedHeight(1)
    return f


def _info_row(label: str, value: str) -> QHBoxLayout:
    row = QHBoxLayout()
    lbl_k = QLabel(label)
    lbl_k.setFixedWidth(160)
    lbl_k.setProperty("class", "muted")
    lbl_k.setStyleSheet("font-size: 12px; background: transparent;")
    lbl_v = QLabel(value)
    lbl_v.setStyleSheet("font-size: 12px; background: transparent;")
    row.addWidget(lbl_k)
    row.addWidget(lbl_v)
    row.addStretch()
    return row


# ══════════════════════════════════════════════════════════════════════════════
class ConfiguracionWidget(QWidget):
    """Panel de configuración con selector de Apariencia (Claro / Oscuro / Sistema) y zona de administrador."""

    # Señal para refrescar el dashboard y las listas tras un reset
    folios_reseteados = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._theme_btns: dict[str, QPushButton] = {}
        self._build_ui()
        _theme_manager.subscribe(self.apply_theme)
        self.apply_theme(_theme_manager.is_dark)
        QTimer.singleShot(200, self._check_connection)

    def closeEvent(self, event) -> None:
        try:
            _theme_manager.unsubscribe(self.apply_theme)
        except Exception:
            pass
        super().closeEvent(event)

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD UI
    # ══════════════════════════════════════════════════════════════════════════
    def _build_ui(self) -> None:
        self.setObjectName("cfg_root")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self._inner = QWidget()
        self._inner.setObjectName("cfg_inner")
        lay = QVBoxLayout(self._inner)
        self._cfg_lay = lay
        lay.setContentsMargins(28, 24, 28, 40)
        lay.setSpacing(20)
        scroll.setWidget(self._inner)
        root.addWidget(scroll)

        # Título
        lbl_title = QLabel("Configuración del Sistema")
        lbl_title.setProperty("class", "title")
        lbl_title.setStyleSheet("font-size: 20px; font-weight: 700; letter-spacing: -0.3px; background: transparent;")
        lay.addWidget(lbl_title)

        # ── 0. Apariencia (Claro | Oscuro | Sistema) ──────────────────────────
        lay.addWidget(self._build_appearance_card())

        # ── 1. Estado de conexión ─────────────────────────────────────────────
        lay.addWidget(self._build_connection_card())

        # ── 2. Información de BD ──────────────────────────────────────────────
        lay.addWidget(self._build_db_info_card())

        # ── 3. Información del sistema ────────────────────────────────────────
        lay.addWidget(self._build_sysinfo_card())

        # ── 4. Zona de Administrador (solo visible para admin) ────────────────
        is_admin = (session.has_role("admin") if _HAS_SESSION and session else True)
        if is_admin:
            lay.addWidget(self._build_admin_zone())

        lay.addStretch()

    def _build_appearance_card(self) -> QFrame:
        card, lay = _section_card()
        lay.addWidget(_section_title("Apariencia", ""))
        lay.addWidget(_sep())

        row = QHBoxLayout()
        row.setSpacing(16)

        col_info = QVBoxLayout()
        col_info.setSpacing(3)
        lbl_sub = QLabel("Tema de la interfaz")
        lbl_sub.setStyleSheet("font-size: 13px; font-weight: 600; background: transparent;")
        self._lbl_theme_desc = QLabel(
            "Automático sigue en vivo el tema Claro/Oscuro configurado en Windows. "
            "Los pads de firma, correos HTML y PDFs siempre conservan fondo blanco y tinta negra."
        )
        self._lbl_theme_desc.setWordWrap(True)
        self._lbl_theme_desc.setProperty("class", "muted")
        col_info.addWidget(lbl_sub)
        col_info.addWidget(self._lbl_theme_desc)
        row.addLayout(col_info, stretch=1)

        self._seg_frame = QFrame()
        self._seg_frame.setObjectName("cfg_theme_segment")
        seg_lay = QHBoxLayout(self._seg_frame)
        seg_lay.setContentsMargins(4, 4, 4, 4)
        seg_lay.setSpacing(4)

        self._theme_btn_group = QButtonGroup(self)
        self._theme_btn_group.setExclusive(True)
        for key, text in [("light", "Claro"), ("dark", "Oscuro"), ("system", "Sistema")]:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.setMinimumWidth(84)
            btn.clicked.connect(lambda _=False, k=key: self._on_theme_selected(k))
            self._theme_btn_group.addButton(btn)
            self._theme_btns[key] = btn
            seg_lay.addWidget(btn)

        row.addWidget(self._seg_frame, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(row)

        self._lbl_theme_active = QLabel("")
        self._lbl_theme_active.setProperty("class", "muted")
        lay.addWidget(self._lbl_theme_active)
        return card

    def _on_theme_selected(self, mode: str) -> None:
        _theme_manager.set_mode(mode)
        self._sync_theme_controls()

    def _sync_theme_controls(self) -> None:
        pref = _theme_manager.preference
        resolved = _theme_manager.resolved_mode
        is_dark = _theme_manager.is_dark
        for key, btn in self._theme_btns.items():
            active = (key == pref)
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            if active:
                btn.setStyleSheet(
                    "QPushButton { background-color: #C8102E; color: #FFFFFF; border: 1px solid #C8102E; "
                    "border-radius: 7px; font-size: 12px; font-weight: 700; padding: 0 12px; min-height: 30px; }"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; color: {_P['text_secondary']}; border: none; "
                    f"border-radius: 7px; font-size: 12px; font-weight: 600; padding: 0 12px; min-height: 30px; }} "
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; color: {_P['text_primary']}; }}"
                )
        if hasattr(self, "_seg_frame"):
            self._seg_frame.setStyleSheet(
                f"QFrame#cfg_theme_segment {{ background: {_P['surface_elevated']}; "
                f"border: 1px solid {_P['border']}; border-radius: 10px; }}"
            )
        if hasattr(self, "_lbl_theme_active"):
            res_lbl = "Oscuro" if resolved == "dark" else "Claro"
            if pref == "system":
                self._lbl_theme_active.setText(f"Modo actual: Sistema (Windows en modo {res_lbl})")
            else:
                self._lbl_theme_active.setText(f"Modo manual activo: {res_lbl}")

    def apply_theme(self, _is_dark: bool = False) -> None:
        self.setStyleSheet(f"QWidget#cfg_root {{ background: {_P['canvas']}; }}")
        if hasattr(self, "_inner"):
            self._inner.setStyleSheet(f"QWidget#cfg_inner {{ background: {_P['canvas']}; }}")
        self._sync_theme_controls()

    # ── Tarjeta de conexión ───────────────────────────────────────────────────
    def _build_connection_card(self) -> QFrame:
        card, lay = _section_card()
        lay.addWidget(_section_title("Estado de Conexión", ""))
        lay.addWidget(_sep())

        row = QHBoxLayout()

        self._dot = QLabel("●")
        self._dot.setStyleSheet(f"color: {_GRAY}; font-size: 12px; background: transparent;")
        row.addWidget(self._dot)

        self._lbl_conn_status = QLabel("Verificando…")
        self._lbl_conn_status.setStyleSheet(
            f"font-size: 13px; color: {_GRAY}; background: transparent;"
        )
        row.addWidget(self._lbl_conn_status, stretch=1)

        btn_reconectar = QPushButton("Reconectar")
        btn_reconectar.setFixedHeight(32)
        btn_reconectar.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reconectar.clicked.connect(self._check_connection)
        row.addWidget(btn_reconectar)

        lay.addLayout(row)

        self._lbl_conn_detail = QLabel("")
        self._lbl_conn_detail.setStyleSheet(
            f"font-size: 11px; color: {_GRAY}; background: transparent;"
        )
        lay.addWidget(self._lbl_conn_detail)
        return card

    # ── Info de BD / API Render ───────────────────────────────────────────────
    def _build_db_info_card(self) -> QFrame:
        card, lay = _section_card()
        from services.api_client import api_client
        if api_client.should_use_api():
            lay.addWidget(_section_title("Conexión Nube Render (HTTPS)", ""))
            lay.addWidget(_sep())
            try:
                from services.http_client import get_ca_bundle_path
                ca_lbl = get_ca_bundle_path() or "Sistema / Por defecto"
            except Exception:
                ca_lbl = "Por defecto"
            for k, v in [
                ("Modo:", "API Render Autenticada (Sin .env)"),
                ("Endpoint:", api_client.base_url()),
                ("Certificados TLS:", ca_lbl),
                ("Protocolo:", "HTTPS / TLS Keep-Alive"),
            ]:
                lay.addLayout(_info_row(k, v))
            return card

        lay.addWidget(_section_title("Parámetros de Base de Datos", ""))
        lay.addWidget(_sep())

        host = _DB_CFG.get("host", "—")
        port = str(_DB_CFG.get("port", "—"))
        db   = _DB_CFG.get("database", "—")
        user = _DB_CFG.get("user", "—")

        for k, v in [("Host:", host), ("Puerto:", port),
                     ("Base de datos:", db), ("Usuario:", user)]:
            lay.addLayout(_info_row(k, v))

        return card

    # ── Info del sistema ──────────────────────────────────────────────────────
    def _build_sysinfo_card(self) -> QFrame:
        card, lay = _section_card()
        lay.addWidget(_section_title("Información del Sistema", ""))
        lay.addWidget(_sep())

        try:
            import config as _c
            version = _c.APP_VERSION
        except Exception:
            version = "2.0"

        for k, v in [
            ("Versión app:",       f"Servicios PESA v{version}"),
            ("Python:",            sys.version.split()[0]),
            ("Sistema operativo:", platform.system() + " " + platform.version()[:30]),
            ("Fecha del sistema:", datetime.datetime.now().strftime("%d/%m/%Y %H:%M")),
        ]:
            lay.addLayout(_info_row(k, v))

        return card

    # ══════════════════════════════════════════════════════════════════════════
    # ZONA DE ADMINISTRADOR — RESET DE PRUEBAS
    # ══════════════════════════════════════════════════════════════════════════
    def _build_admin_zone(self) -> QFrame:
        """
        Sección de acciones peligrosas, visualmente diferenciada con borde rojo.
        Solo visible para usuarios con rol 'admin'.
        """
        card = QFrame()
        card.setObjectName("cfg_admin_zone")
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)

        # Encabezado
        header_row = QHBoxLayout()
        badge = QLabel("ZONA DE ADMINISTRADOR")
        badge.setProperty("role", "errorText")
        header_row.addWidget(badge)
        header_row.addStretch()
        lay.addLayout(header_row)

        lay.addWidget(_sep())

        # Descripción
        lbl_desc = QLabel(
            "Las siguientes acciones son irreversibles. "
            "Úsalas únicamente en entorno de desarrollo y pruebas."
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setProperty("role", "muted")
        lay.addWidget(lbl_desc)

        # ── Sección: Gestión de Secuencia de Folios ────────────────────────────────
        lay.addWidget(_sep())

        lbl_seq_title = QLabel("Gestión de Secuencia de Folios")
        lbl_seq_title.setProperty("role", "subSectionTitle")
        lay.addWidget(lbl_seq_title)

        anio_corto = str(datetime.datetime.now().year)[2:]
        lbl_seq_desc = QLabel(
            f"Define el último número reservado de cada tipo de folio para el año 20{anio_corto}.\n"
            f"El próximo folio generado será el número siguiente al que ingreses."
        )
        lbl_seq_desc.setWordWrap(True)
        lbl_seq_desc.setProperty("role", "muted")
        lay.addWidget(lbl_seq_desc)

        grid_row = QHBoxLayout()
        grid_row.setSpacing(24)

        for lbl_txt, attr in [
            ("Folio OS",  "_spin_consec_os"),
            ("Folio RE",  "_spin_consec_re"),
            ("Folio RMA", "_spin_consec_rma"),
        ]:
            col = QVBoxLayout(); col.setSpacing(4)
            lbl_f = QLabel(lbl_txt)
            lbl_f.setProperty("role", "fieldLabel")
            col.addWidget(lbl_f)
            spn = QSpinBox()
            spn.setRange(0, 99999); spn.setValue(0)
            spn.setFixedWidth(110); spn.setFixedHeight(36)
            setattr(self, attr, spn)
            col.addWidget(spn)
            grid_row.addLayout(col)

        grid_row.addStretch()
        lay.addLayout(grid_row)

        btn_save_seq = QPushButton("Guardar Consecutivos")
        btn_save_seq.setFixedHeight(36)
        btn_save_seq.setFixedWidth(210)
        btn_save_seq.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save_seq.setProperty("variant", "primary")
        btn_save_seq.clicked.connect(self._on_guardar_consecutivos)
        lay.addWidget(btn_save_seq, alignment=Qt.AlignmentFlag.AlignLeft)

        self._lbl_seq_result = QLabel("")
        self._lbl_seq_result.setProperty("role", "successText")
        lay.addWidget(self._lbl_seq_result)

        # ── Acción: Reset de Folios y Pruebas ─────────────────────────────────
        lay.addWidget(_sep())
        action_row = QHBoxLayout()
        action_row.setSpacing(16)

        col_desc = QVBoxLayout()
        lbl_action_title = QLabel("Reiniciar Folios y Datos de Prueba")
        lbl_action_title.setProperty("role", "subSectionTitle")
        lbl_action_sub = QLabel(
            "Elimina todas las OS, RMA, RE y sus detalles. "
            "Resetea los consecutivos de folios a 0 para el año actual.\n"
            "El próximo folio generado será OS-26-1."
        )
        lbl_action_sub.setWordWrap(True)
        lbl_action_sub.setProperty("role", "muted")
        col_desc.addWidget(lbl_action_title)
        col_desc.addWidget(lbl_action_sub)
        action_row.addLayout(col_desc, stretch=1)

        self.btn_reset = QPushButton("Reiniciar Folios y Pruebas")
        self.btn_reset.setFixedHeight(40)
        self.btn_reset.setFixedWidth(230)
        self.btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset.setProperty("variant", "danger")
        self.btn_reset.clicked.connect(self._on_reset_clicked)
        action_row.addWidget(self.btn_reset)

        # Barra de progreso del reset
        self._reset_progress = QProgressBar()
        self._reset_progress.setRange(0, 0)
        self._reset_progress.setFixedHeight(3)
        self._reset_progress.setVisible(False)
        lay.addWidget(self._reset_progress)

        # Label de resultado del último reset
        self._lbl_reset_result = QLabel("")
        self._lbl_reset_result.setProperty("role", "successText")
        lay.addWidget(self._lbl_reset_result)

        # Cargar consecutivos actuales desde la BD
        QTimer.singleShot(300, self._load_consecutivos_actuales)

        return card

    def _load_consecutivos_actuales(self) -> None:
        """Carga los consecutivos actuales de OS, RE y RMA desde API Render o BD."""
        mapping = {
            "OS":  "_spin_consec_os",
            "RE":  "_spin_consec_re",
            "RMA": "_spin_consec_rma",
        }
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                resp = api_client.get("/api/v1/desktop/consecutivos", timeout=(10.0, 25.0))
                if getattr(resp, "status_code", 0) == 200:
                    data = resp.json() or {}
                    for tipo, attr in mapping.items():
                        if hasattr(self, attr) and tipo in data:
                            getattr(self, attr).setValue(int(data[tipo] or 0))
                return
        except Exception as exc_api:
            logger.warning("No se pudo leer consecutivos desde API Render: %s", exc_api)
            return

        if not _HAS_DB or db_pool is None:
            return
        anio = datetime.datetime.now().year
        try:
            conn = db_pool.get_connection()
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT tipo_folio, ultimo_consecutivo "
                    "FROM control_folios WHERE anio = %s",
                    (anio,)
                )
                rows = {r[0]: int(r[1] or 0) for r in cur.fetchall()}
            conn.commit()
            db_pool.release_connection(conn)
            for tipo, attr in mapping.items():
                if hasattr(self, attr) and tipo in rows:
                    getattr(self, attr).setValue(rows[tipo])
        except Exception as exc:
            logger.warning("No se pudo leer consecutivos actuales: %s", exc)

    def _load_consecutivo_actual(self) -> None:
        """Alias de compatibilidad."""
        self._load_consecutivos_actuales()

    def _on_guardar_consecutivos(self) -> None:
        """Guarda OS, RE y RMA en control_folios con una sola confirmacion."""
        anio = datetime.datetime.now().year
        anio_corto = str(anio)[2:]
        spn_os  = getattr(self, "_spin_consec_os",  None)
        spn_re  = getattr(self, "_spin_consec_re",  None)
        spn_rma = getattr(self, "_spin_consec_rma", None)
        if not all([spn_os, spn_re, spn_rma]):
            return
        v_os = spn_os.value(); v_re = spn_re.value(); v_rma = spn_rma.value()

        resp = QMessageBox.warning(
            self,
            "\u26a0\ufe0f  Actualizar Consecutivos",
            f"Se guardaran:\n\n"
            f"  OS-{anio_corto}-{v_os+1}  (consecutivo \u2192 {v_os})\n"
            f"  RE-{anio_corto}-{v_re+1}  (consecutivo \u2192 {v_re})\n"
            f"  RMA-{anio_corto}-{v_rma+1}  (consecutivo \u2192 {v_rma})\n\n"
            f"\u00bfConfirmas el cambio?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        lbl = getattr(self, "_lbl_seq_result", None)
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                r_put = api_client.put(
                    "/api/v1/desktop/consecutivos",
                    json_body={"OS": int(v_os), "RE": int(v_re), "RMA": int(v_rma)},
                    timeout=(10.0, 25.0),
                )
                if getattr(r_put, "status_code", 0) != 200:
                    detail = ""
                    try:
                        detail = str((r_put.json() or {}).get("detail") or "")
                    except Exception:
                        detail = str(getattr(r_put, "text", "") or "")[:200]
                    raise RuntimeError(detail or f"HTTP {getattr(r_put, 'status_code', 0)}")
                if lbl:
                    lbl.setText(
                        f"\u2705  Guardado en API Render: OS\u2192{v_os} | RE\u2192{v_re} | RMA\u2192{v_rma}  "
                        f"({datetime.datetime.now().strftime('%H:%M:%S')})"
                    )
                    lbl.setStyleSheet(f"font-size: 11px; background: transparent; color: {_GREEN};")
                return
        except Exception as exc_api:
            if lbl:
                lbl.setText(f"\u274c  Error: {exc_api}")
                lbl.setStyleSheet(f"font-size: 11px; background: transparent; color: {_RED};")
            return

        if not _HAS_DB or db_pool is None:
            if lbl:
                lbl.setText("\u26a0\ufe0f  Sin BD \u2014 cambio simulado")
                lbl.setStyleSheet(f"font-size: 11px; background: transparent; color: {_AMBER};")
            return

        try:
            conn = db_pool.get_connection()
            with conn.cursor() as cur:
                for tipo, valor in [("OS", v_os), ("RE", v_re), ("RMA", v_rma)]:
                    cur.execute(
                        """
                        INSERT INTO control_folios
                               (tipo_folio, anio, ultimo_consecutivo, updated_at)
                        VALUES (%s, %s, %s, NOW())
                        ON CONFLICT (tipo_folio, anio)
                        DO UPDATE SET ultimo_consecutivo = EXCLUDED.ultimo_consecutivo,
                                      updated_at = NOW()
                        """,
                        (tipo, anio, valor)
                    )
            conn.commit()
            db_pool.release_connection(conn)
            if lbl:
                lbl.setText(
                    f"\u2705  Guardado: OS\u2192{v_os} | RE\u2192{v_re} | RMA\u2192{v_rma}  "
                    f"({datetime.datetime.now().strftime('%H:%M:%S')})"
                )
                lbl.setStyleSheet(f"font-size: 11px; background: transparent; color: {_GREEN};")
            logger.info("Consecutivos: OS=%s RE=%s RMA=%s", v_os, v_re, v_rma)
        except Exception as exc:
            logger.exception("Error al guardar consecutivos: %s", exc)
            if lbl:
                lbl.setText(f"\u274c  Error: {exc}")
                lbl.setStyleSheet(f"font-size: 11px; background: transparent; color: {_RED};")

    def _on_set_consecutivo(self) -> None:
        """Alias de compatibilidad — delega a _on_guardar_consecutivos."""
        self._on_guardar_consecutivos()


    # ══════════════════════════════════════════════════════════════════════════
    # LÓGICA
    # ══════════════════════════════════════════════════════════════════════════

    def _on_reset_clicked(self) -> None:
        """
        Muestra el diálogo de confirmación obligatorio antes del reset.
        Requiere doble confirmación explícita.
        """
        anio = datetime.datetime.now().year
        anio_corto = str(anio)[2:]

        # ── Primera confirmación ───────────────────────────────────────────────
        resp = QMessageBox.warning(
            self,
            "Reiniciar Folios y Datos de Prueba",
            f"¿Estás seguro de que deseas eliminar TODAS las OS, RMA y RE de prueba\n"
            f"y reiniciar los consecutivos de folios a 1?\n\n"
            f"• Se eliminarán todas las órdenes de servicio\n"
            f"• Se eliminarán todos los adjuntos y detalles metrológicos\n"
            f"• Los folios volverán a iniciar desde OS-{anio_corto}-1\n\n"
            f"Esta acción es IRREVERSIBLE y no se puede deshacer.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,    # Botón por defecto: No
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        # ── Segunda confirmación (protección extra) ────────────────────────────
        resp2 = QMessageBox.critical(
            self,
            "Confirmar Reset — Última oportunidad",
            f"Esta es la última confirmación.\n\n"
            f"Se eliminarán TODOS los datos transaccionales.\n"
            f"El próximo folio será OS-{anio_corto}-1.\n\n"
            f"¿Confirmas el reset completo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp2 != QMessageBox.StandardButton.Yes:
            return

        # ── Ejecutar reset ─────────────────────────────────────────────────────
        self._ejecutar_reset()

    def _ejecutar_reset(self) -> None:
        """Llama a fn_reset_pruebas() en BD o ejecuta el reset local en modo demo."""
        self.btn_reset.setEnabled(False)
        self._reset_progress.setVisible(True)
        self._lbl_reset_result.setText("")

        anio = datetime.datetime.now().year
        anio_corto = str(anio)[2:]

        try:
            resultado = self._do_reset_db()

            self._reset_progress.setVisible(False)
            self.btn_reset.setEnabled(True)

            # Mostrar resultado
            self._lbl_reset_result.setText(
                f"{resultado}  —  "
                f"{datetime.datetime.now().strftime('%H:%M:%S')}"
            )
            self._lbl_reset_result.setStyleSheet(
                f"font-size: 11px; background: transparent; color: {_GREEN};"
            )

            # Confirmación de éxito
            QMessageBox.information(
                self,
                "Reset Completado",
                f"Folios y datos de prueba reiniciados correctamente.\n\n"
                f"El siguiente folio será:  OS-{anio_corto}-1\n\n"
                f"{resultado}",
            )

            # Emitir señal para refrescar dashboard
            self.folios_reseteados.emit()
            logger.info("Reset de pruebas completado: %s", resultado)

        except Exception as exc:
            self._reset_progress.setVisible(False)
            self.btn_reset.setEnabled(True)
            self._lbl_reset_result.setText(f"Error: {exc}")
            self._lbl_reset_result.setStyleSheet(
                f"font-size: 11px; background: transparent; color: {_RED};"
            )
            logger.exception("Error en reset de pruebas: %s", exc)
            QMessageBox.critical(
                self, "Error en Reset",
                f"No se pudo completar el reset:\n\n{exc}\n\n"
                f"Revisa la consola o pesa.log para más detalles."
            )

    def _do_reset_db(self) -> str:
        """
        Ejecuta el reset real en la base de datos.
        Usa fn_reset_pruebas() si está disponible, si no ejecuta SQL directo.
        Retorna el mensaje de resultado.
        Modo demo: limpieza local sin BD.
        """
        if not _HAS_DB or db_pool is None:
            return (
                "Modo demo — reset simulado. "
                "Sin BD real disponible."
            )

        conn = db_pool.get_connection()
        try:
            with conn.cursor() as cur:
                # Intentar usar la función SQL si existe
                cur.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_proc
                        WHERE proname = 'fn_reset_pruebas'
                    )
                """)
                fn_exists = cur.fetchone()[0]

                if fn_exists:
                    cur.execute("SELECT resultado, os_borradas, anio_reset FROM fn_reset_pruebas()")
                    row = cur.fetchone()
                    conn.commit()
                    return f"{row[0]} ({row[1]} OS eliminadas, año {row[2]})"

                else:
                    # Fallback: ejecutar SQL directo
                    cur.execute("DELETE FROM det_repetibilidad")
                    cur.execute("DELETE FROM det_excentricidad")
                    cur.execute("DELETE FROM det_exactitud")
                    cur.execute("DELETE FROM adjuntos_os")
                    os_count = cur.rowcount
                    cur.execute("DELETE FROM ordenes_servicio")
                    os_count = cur.rowcount

                    anio = datetime.datetime.now().year
                    cur.execute("""
                        UPDATE control_folios
                        SET ultimo_consecutivo = 0, updated_at = NOW()
                        WHERE anio = %s
                    """, (anio,))
                    cur.execute("""
                        INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo)
                        VALUES ('OS', %s, 0), ('RMA', %s, 0), ('RE', %s, 0)
                        ON CONFLICT (tipo_folio, anio) DO NOTHING
                    """, (anio, anio, anio))

                    conn.commit()
                    anio_corto = str(anio)[2:]
                    return (
                        f"Reset completado. Siguiente folio: OS-{anio_corto}-1. "
                        f"{os_count} OS eliminadas."
                    )
        finally:
            db_pool.release_connection(conn)

    # ── Verificar conexión ────────────────────────────────────────────────────
    def _check_connection(self) -> None:
        """Verifica la conexión a API Render o BD y actualiza el indicador."""
        self._dot.setStyleSheet(f"color: {_AMBER}; font-size: 12px; background: transparent;")
        self._lbl_conn_status.setText("Verificando…")

        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                ok, label, err = api_client.check_render_health()
                self._set_conn_status(ok, f"Conectado — {label}" if ok else label)
                self._lbl_conn_detail.setText(
                    f"Servidor activo · {api_client.base_url()}" if ok else (err or api_client.base_url())
                )
                return

            if not _HAS_DB or db_pool is None:
                self._set_conn_status(False, "Sin módulo de BD — modo demo")
                return

            conn = db_pool.get_connection()
            with conn.cursor() as cur:
                cur.execute("SELECT version(), NOW()")
                row = cur.fetchone()
                ver  = row[0].split(" ")[0] + " " + row[0].split(" ")[1]
                hora = row[1].strftime("%H:%M:%S") if row[1] else ""
            conn.commit()
            db_pool.release_connection(conn)
            self._set_conn_status(True, f"Conectado — {ver}")
            self._lbl_conn_detail.setText(f"Servidor activo  ·  {hora}")
        except Exception as exc:
            self._set_conn_status(False, f"Sin conexión — {exc}")

    def _set_conn_status(self, ok: bool, msg: str) -> None:
        color = _GREEN if ok else _RED
        self._dot.setStyleSheet(
            f"color: {color}; font-size: 12px; background: transparent;"
        )
        self._lbl_conn_status.setText(msg)
        self._lbl_conn_status.setStyleSheet(
            f"font-size: 13px; color: {_DARK if ok else _GRAY}; background: transparent;"
        )

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens
        is_compact = (profile == ResponsiveProfile.COMPACT)
        is_uw = (profile == ResponsiveProfile.ULTRAWIDE)
        p = get_density_tokens(profile)["page_pad"]
        if hasattr(self, "_cfg_lay") and self._cfg_lay is not None:
            self._cfg_lay.setContentsMargins(p, max(12, p), p, 24 if is_compact else 36)
            self._cfg_lay.setSpacing(12 if is_compact else 18)
        if hasattr(self, "_inner") and self._inner is not None:
            self._inner.setMaximumWidth(1080 if is_uw else 16777215)
