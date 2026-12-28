# -*- coding: utf-8 -*-
"""Módulo "Informes de Ajuste" (NOM-010-SCFI-1994) para Windows PyQt6.

Arquitectura Apple/Linear de 2 vistas (QStackedWidget):
  - Vista 0 (Bandeja — 100% ancho): filtros segmentados, buscador 300ms, tabla paginada <= 35 filas/pág.
  - Vista 1 (Workspace Split 52% / 48%): editor en 3 sub-pestañas (sin scrolls anidados) +
    vista previa PDF embebida en tiempo real de 2 páginas (renderizado asíncrono en QThreadPool).
  - Flujo estricto: BORRADOR -> PENDIENTE_REVISION -> APROBADO (sin auto-aprobación).
    Solo ADMIN, RECEPCIÓN o LOGÍSTICA pueden aprobar/firmar o devolver a corrección.
"""
from __future__ import annotations

import logging
import os
import tempfile
import weakref
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QEvent, QObject, QRect, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import session
from informe_ajuste_pdf import generar_pdf_informe_ajuste, render_pdf_pages_to_qimages
from nom010_engine import (
    LEYENDA_MAX_PRIMA_RE,
    actualizar_observaciones_con_max_prima,
    clasificar_instrumento_nom010,
    decimales_de_d,
    es_multiplo_de_d,
    evaluar_mediciones_nom010,
    formatear_lectura_d,
    formatear_resumen_intervalos,
    generar_leyenda_max_prima,
    normalizar_intervalos,
    obtener_d_para_carga,
    parse_intervalos_lista,
    sugerir_cargas_objetivo,
)
from ui.widgets.intervalos_widget import IntervalosBasculaWidget
from services.informe_ajuste_service import (
    DEFAULT_METODO_AJUSTE,
    DEFAULT_NORMA_APLICABLE,
    DEFAULT_TRAZABILIDAD,
    ESTADO_APROBADO,
    ESTADO_APROBADOS_Y_ENVIADOS,
    ESTADO_BORRADOR,
    ESTADO_PENDIENTE_REVISION,
    ESTADO_SIN_INFORME,
    InformeAjusteDesktopRepo,
    SinFirmaRevisorError,
    coincide_tecnico_usuario,
    es_admin_informes,
    es_informe_enviado_por_correo,
    formatear_folio_consecutivo,
    normalizar_estado_informe,
    normalizar_nombre_tecnico,
    obtener_correo_recepcion,
    parsear_fecha_iso,
    parsear_int_seguro,
    puede_revisar_informe,
)
from ui.theme import PALETTE, show_toast, theme_manager

logger = logging.getLogger("ui.informes_ajuste_tab")


def _add_months_iso(base_iso: str, months: int) -> str:
    iso = parsear_fecha_iso(base_iso)
    if iso:
        dt = date.fromisoformat(iso)
    else:
        dt = date.today()
    tot_m = dt.month - 1 + (parsear_int_seguro(months, 0) or 0)
    ny = dt.year + tot_m // 12
    nm = (tot_m % 12) + 1
    import calendar
    max_d = calendar.monthrange(ny, nm)[1]
    return date(ny, nm, min(dt.day, max_d)).isoformat()


def _safe_float_cell(item: Optional[QTableWidgetItem]) -> Optional[float]:
    if not item:
        return None
    s = item.text().strip().replace(",", "")
    if not s or s in ("—", "-", "/", "N/A"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def _fmt_cell(val: Any, div_e: Any = None) -> str:
    if val is None or val == "":
        return ""
    if div_e is not None:
        return formatear_lectura_d(val, div_e)
    try:
        f = float(val)
        return str(int(round(f))) if abs(f - round(f)) < 1e-9 else f"{f:.4f}".rstrip("0").rstrip(".")
    except Exception:
        return str(val)


def _estado_badge_meta(estado: str) -> tuple[str, str]:
    est = normalizar_estado_informe(estado)
    if est == ESTADO_SIN_INFORME:
        return ("Pendiente de Informe", PALETTE.get("dot_amber", "#FF9500"))
    if est == ESTADO_APROBADO:
        return ("Aprobado", PALETTE.get("dot_green", "#34C759"))
    if est == ESTADO_PENDIENTE_REVISION:
        return ("En Revisión", PALETTE.get("brand", "#C8102E"))
    return ("Borrador", PALETTE.get("dot_neutral", "#8E8E93"))


def _make_two_line_cell(
    line1: str,
    line2: str,
    *,
    bold_l1: bool = True,
    tooltip: str = "",
) -> QWidget:
    """Crea celda de 2 líneas limpias sin saltos huérfanos para tablas Apple/Linear."""
    wrap = QWidget()
    wrap.setObjectName("inf_two_line_cell")
    wrap.setStyleSheet("QWidget#inf_two_line_cell { background: transparent; border: none; }")
    lay = QVBoxLayout(wrap)
    lay.setContentsMargins(10, 6, 10, 6)
    lay.setSpacing(2)
    lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)

    l1 = QLabel(str(line1 or "—"))
    l1.setObjectName("cell_l1")
    l1.setWordWrap(False)
    l1.setStyleSheet(
        f"color: {PALETTE['text_primary']}; font-size: 12px; "
        f"font-weight: {'700' if bold_l1 else '600'}; background: transparent; border: none;"
    )
    l2 = QLabel(str(line2 or ""))
    l2.setObjectName("cell_l2")
    l2.setWordWrap(False)
    l2.setStyleSheet(
        f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 500; "
        f"background: transparent; border: none;"
    )
    lay.addWidget(l1)
    if str(line2 or "").strip():
        lay.addWidget(l2)
    if tooltip:
        wrap.setToolTip(tooltip)
        l1.setToolTip(tooltip)
        l2.setToolTip(tooltip)
    return wrap


def _apply_compact_table_btn_style(btn: QPushButton, *, height: int = 30) -> None:
    """Fuerza padding vertical 0 para centrado vertical exacto en botones dentro de celdas."""
    is_dark = PALETTE["canvas"] == "#121214"
    bg = "#242426" if is_dark else "#FFFFFF"
    fg = "#F5F5F7" if is_dark else "#1D1D1F"
    bd = "#38383A" if is_dark else "#D2D2D7"
    hover_bg = "#2C2C2E" if is_dark else "#F2F2F7"
    hover_bd = "#636366" if is_dark else "#8E8E93"
    btn.setFixedHeight(int(height))
    btn.setStyleSheet(
        f"QPushButton {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
        f"border-radius: 7px; padding: 0px 12px; min-height: {int(height) - 2}px; "
        f"font-size: 11.5px; font-weight: 600; }}"
        f"QPushButton:hover {{ background-color: {hover_bg}; border-color: {hover_bd}; }}"
        f"QPushButton:pressed {{ background-color: {hover_bd}; }}"
    )


def _apply_primary_action_btn_style(btn: QPushButton, *, height: int = 34, min_width: int = 0) -> None:
    """Botón primario #C8102E con padding vertical 0 y centrado limpio."""
    btn.setFixedHeight(int(height))
    if min_width > 0:
        btn.setMinimumWidth(int(min_width))
    btn.setStyleSheet(
        f"QPushButton {{ background-color: #C8102E; color: #FFFFFF; border: 1px solid #C8102E; "
        f"border-radius: 8px; padding: 0px 16px; min-height: {int(height) - 2}px; "
        f"font-size: 12px; font-weight: 600; }}"
        f"QPushButton:hover {{ background-color: #A60D26; border-color: #A60D26; }}"
        f"QPushButton:pressed {{ background-color: #880B20; border-color: #880B20; }}"
        f"QPushButton:disabled {{ background-color: {PALETTE['surface']}; color: {PALETTE['text_secondary']}; border-color: {PALETTE['border']}; }}"
    )


def _patron_key(p: Dict[str, Any]) -> str:
    """Retorna la clave estable de un juego de pesas patrón (certificado o id)."""
    if not isinstance(p, dict):
        return ""
    cert = str(p.get("numero_certificado") or p.get("certificado") or "").strip()
    if cert:
        return cert
    pid = p.get("id")
    return f"id:{pid}" if pid is not None else ""


def _repolish_widget(w: QWidget) -> None:
    st = w.style()
    if st is not None:
        st.unpolish(w)
        st.polish(w)
    w.update()


class _PatronCheckRow(QFrame):
    """Fila interactiva completa para selección múltiple de pesas patrón."""

    toggled_patron = pyqtSignal(str, bool)

    def __init__(self, patron: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.patron_data: Dict[str, Any] = dict(patron)
        self.patron_key: str = _patron_key(patron)

        cert = str(patron.get("numero_certificado") or patron.get("certificado") or "Sin certificado").strip()
        ident = str(patron.get("identificador") or "").strip()
        desc = str(patron.get("descripcion") or "").strip()
        piezas = str(patron.get("piezas") or patron.get("numero_piezas") or "").strip()
        clase = str(patron.get("clase_exactitud") or "").strip()
        material = str(patron.get("material") or "").strip()

        self.search_blob: str = " ".join(
            s.lower() for s in (cert, ident, desc, piezas, clase, material) if s
        )

        self.setProperty("patronRow", True)
        self.setProperty("selected", False)
        self.setProperty("disabledRow", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        self.chk = QCheckBox()
        self.chk.setFixedSize(20, 20)
        self.chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk.toggled.connect(self._on_chk_toggled)
        lay.addWidget(self.chk, 0, Qt.AlignmentFlag.AlignTop)

        txt_col = QVBoxLayout()
        txt_col.setContentsMargins(0, 0, 0, 0)
        txt_col.setSpacing(2)

        head_txt = f"{cert}  ·  {ident}" if ident else cert
        self.lbl_head = QLabel(head_txt)
        self.lbl_head.setStyleSheet("font-weight: 700; font-size: 12.5px; background: transparent; border: none;")
        self.lbl_head.setWordWrap(True)
        self.lbl_head.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        txt_col.addWidget(self.lbl_head)

        meta_parts = [x for x in (desc, piezas, f"{clase} {material}".strip()) if x]
        self.lbl_meta = QLabel("  ·  ".join(meta_parts) if meta_parts else "Pesa patrón de referencia")
        self.lbl_meta.setProperty("role", "muted")
        self.lbl_meta.setStyleSheet("font-size: 11.5px; background: transparent; border: none;")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        txt_col.addWidget(self.lbl_meta)

        lay.addLayout(txt_col, 1)

    def _on_chk_toggled(self, checked: bool) -> None:
        self.setProperty("selected", bool(checked))
        _repolish_widget(self)
        self.toggled_patron.emit(self.patron_key, bool(checked))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.chk.isEnabled():
            self.chk.toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def set_checked_silent(self, checked: bool) -> None:
        self.chk.blockSignals(True)
        try:
            self.chk.setChecked(bool(checked))
        finally:
            self.chk.blockSignals(False)
        self.setProperty("selected", bool(checked))
        _repolish_widget(self)

    def set_editable(self, editable: bool) -> None:
        self.chk.setEnabled(bool(editable))
        self.setProperty("disabledRow", not editable)
        self.setCursor(Qt.CursorShape.PointingHandCursor if editable else Qt.CursorShape.ArrowCursor)
        _repolish_widget(self)

    def matches_filter(self, query: str) -> bool:
        q = str(query or "").strip().lower()
        return True if not q else (q in self.search_blob)


def _make_lock_icon(color_hex: str) -> QIcon:
    """Dibuja icono monocromático sutil de candado con QPainter (sin emojis)."""
    pix = QPixmap(14, 14)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color_hex), 1.3)
    p.setPen(pen)
    p.drawArc(4, 2, 6, 6, 0, 180 * 16)
    p.drawRoundedRect(3, 6, 8, 6, 1.5, 1.5)
    p.end()
    return QIcon(pix)


class ConsecutivoConfigDialog(QDialog):
    """Modal compacto Apple/Linear exclusivo para Admin que ajusta el consecutivo siguiente."""

    def __init__(
        self,
        repo: InformeAjusteDesktopRepo,
        *,
        actualizado_por: str,
        rol_usuario: str,
        es_entrenamiento: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._repo = repo
        self._actualizado_por = actualizado_por
        self._rol_usuario = rol_usuario
        self._es_entrenamiento = bool(es_entrenamiento)
        self.resultado: Optional[Dict[str, Any]] = None
        self.setWindowTitle("Configurar Consecutivo de Informes")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 440, 290)
        except Exception:
            self.resize(440, 290)
        self._cfg = self._repo.obtener_consecutivo_config(es_entrenamiento=self._es_entrenamiento)
        self._build_ui()
        self._apply_theme()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        lbl_tit = QLabel(
            "Consecutivo de Informes (Entrenamiento)"
            if self._es_entrenamiento
            else "Consecutivo Oficial de Informes de Ajuste"
        )
        lbl_tit.setProperty("role", "subSectionTitle")
        lay.addWidget(lbl_tit)

        ultimo = str(self._cfg.get("ultimo_folio_emitido") or "").strip() or "Ninguno emitido aún"
        upd_por = str(self._cfg.get("actualizado_por") or "Sistema")
        upd_at = str(self._cfg.get("actualizado_at") or "")[:19].replace("T", " ")
        self.lbl_meta = QLabel(
            f"Último folio reservado/emitido: {ultimo}\n"
            f"Última actualización: {upd_por}" + (f" ({upd_at})" if upd_at else "")
        )
        self.lbl_meta.setProperty("role", "muted")
        self.lbl_meta.setWordWrap(True)
        lay.addWidget(self.lbl_meta)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        lbl_p = QLabel("Prefijo")
        lbl_p.setProperty("role", "fieldLabel")
        self.ed_prefijo = QLineEdit(str(self._cfg.get("prefijo") or ("ENT-P" if self._es_entrenamiento else "P")))
        self.ed_prefijo.setMaxLength(12)
        self.ed_prefijo.textChanged.connect(self._update_preview)

        lbl_n = QLabel("Siguiente Número")
        lbl_n.setProperty("role", "fieldLabel")
        self.sp_siguiente = QSpinBox()
        self.sp_siguiente.setRange(1, 9_999_999)
        self.sp_siguiente.setValue(int(self._cfg.get("siguiente_numero") or 2935))
        self.sp_siguiente.valueChanged.connect(self._update_preview)

        form.addWidget(lbl_p, 0, 0)
        form.addWidget(lbl_n, 0, 1)
        form.addWidget(self.ed_prefijo, 1, 0)
        form.addWidget(self.sp_siguiente, 1, 1)
        lay.addLayout(form)

        self.lbl_preview = QLabel("")
        self.lbl_preview.setProperty("role", "subSectionTitle")
        lay.addWidget(self.lbl_preview)

        lbl_nota = QLabel(
            "Solo se asigna folio al enviar un informe a revisión (bloqueo atómico). "
            "Los borradores previos permanecen sin folio."
        )
        lbl_nota.setProperty("role", "hint")
        lbl_nota.setWordWrap(True)
        lay.addWidget(lbl_nota)
        lay.addStretch()

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("Cancelar")
        b_cancel.clicked.connect(self.reject)
        self.btn_guardar = QPushButton("Guardar Consecutivo")
        self.btn_guardar.setProperty("variant", "primary")
        self.btn_guardar.clicked.connect(self._guardar)
        btns.addWidget(b_cancel)
        btns.addWidget(self.btn_guardar)
        lay.addLayout(btns)
        self._update_preview()

    def _update_preview(self) -> None:
        pref = self.ed_prefijo.text().strip().upper() or ("ENT-P" if self._es_entrenamiento else "P")
        num = int(self.sp_siguiente.value())
        sig = formatear_folio_consecutivo(pref, num, es_entrenamiento=self._es_entrenamiento)
        self.lbl_preview.setText(f"Siguiente folio a asignar: {sig}")

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
            f"QLabel[role='muted'], QLabel[role='hint'] {{ color: {PALETTE['text_secondary']}; font-size: 11px; }}"
            f"QLabel[role='fieldLabel'] {{ color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; }}"
            f"QLabel[role='subSectionTitle'] {{ color: {PALETTE['text_primary']}; font-size: 13px; font-weight: 700; }}"
            f"QLineEdit, QSpinBox {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 6px 8px; }}"
        )

    def _guardar(self) -> None:
        try:
            self.resultado = self._repo.actualizar_consecutivo_config(
                prefijo=self.ed_prefijo.text().strip(),
                siguiente_numero=int(self.sp_siguiente.value()),
                actualizado_por=self._actualizado_por,
                rol_usuario=self._rol_usuario,
                es_entrenamiento=self._es_entrenamiento,
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Validación de Consecutivo", str(exc))


class _SignalsBridge(QObject):
    list_done = pyqtSignal(int, list, list, dict)
    list_err = pyqtSignal(int, str)
    lotes_done = pyqtSignal(int, dict)
    lotes_err = pyqtSignal(int, str)
    os_done = pyqtSignal(int, list)
    os_err = pyqtSignal(int, str)
    preload_done = pyqtSignal(int, dict)
    preload_err = pyqtSignal(int, str)
    detail_done = pyqtSignal(int, dict)
    detail_err = pyqtSignal(int, str)
    preview_done = pyqtSignal(int, bytes, list)
    preview_err = pyqtSignal(int, str)


class _ListWorker(QRunnable):
    def __init__(
        self,
        seq: int,
        repo: InformeAjusteDesktopRepo,
        bridge: _SignalsBridge,
        *,
        rol: str = "admin",
        user_tecnico_id: Optional[int] = None,
        user_nombre: str = "",
        incluir_entrenamiento: bool = False,
    ) -> None:
        super().__init__()
        self._seq = seq
        self._repo = repo
        self._bridge = bridge
        self._rol = rol
        self._user_tecnico_id = user_tecnico_id
        self._user_nombre = user_nombre
        self._incluir_entrenamiento = bool(incluir_entrenamiento)

    def run(self) -> None:
        try:
            pats = self._repo.listar_patrones(solo_activos=True)
            bandeja = self._repo.listar_bandeja(
                rol=self._rol,
                user_tecnico_id=self._user_tecnico_id,
                user_nombre=self._user_nombre,
                incluir_entrenamiento=self._incluir_entrenamiento,
                limit=500,
            )
            infs = bandeja.get("items") or []
            try:
                cfg_cons = self._repo.obtener_consecutivo_config(es_entrenamiento=self._incluir_entrenamiento)
            except Exception:
                cfg_cons = {"siguiente_folio": "P2935"}
            try:
                self._bridge.list_done.emit(self._seq, infs, pats, cfg_cons)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.list_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _LotesEnvioWorker(QRunnable):
    def __init__(self, seq: int, repo: InformeAjusteDesktopRepo, bridge: _SignalsBridge) -> None:
        super().__init__()
        self._seq = int(seq)
        self._repo = repo
        self._bridge = bridge

    def run(self) -> None:
        try:
            data = self._repo.listar_lotes_enviados(page=1, limit=200) or {}
            try:
                self._bridge.lotes_done.emit(self._seq, data)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.lotes_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _EligibleOSWorker(QRunnable):
    def __init__(self, seq: int, repo: InformeAjusteDesktopRepo, bridge: _SignalsBridge) -> None:
        super().__init__()
        self._seq = seq
        self._repo = repo
        self._bridge = bridge

    def run(self) -> None:
        try:
            rows = self._repo.listar_os_ajuste_elegibles(incluir_entrenamiento=True, limit=150)
            try:
                self._bridge.os_done.emit(self._seq, rows)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.os_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _PreloadOSWorker(QRunnable):
    def __init__(self, seq: int, folio_os: str, repo: InformeAjusteDesktopRepo, bridge: _SignalsBridge) -> None:
        super().__init__()
        self._seq = seq
        self._folio = folio_os
        self._repo = repo
        self._bridge = bridge

    def run(self) -> None:
        try:
            borrador = self._repo.preparar_desde_os(self._folio)
            try:
                self._bridge.preload_done.emit(self._seq, borrador)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.preload_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _FetchInformeDetailWorker(QRunnable):
    def __init__(self, seq: int, informe_id: int, repo: InformeAjusteDesktopRepo, bridge: _SignalsBridge) -> None:
        super().__init__()
        self._seq = int(seq)
        self._informe_id = int(informe_id)
        self._repo = repo
        self._bridge = bridge

    def run(self) -> None:
        try:
            detail = self._repo.obtener_informe(self._informe_id) or {}
            try:
                self._bridge.detail_done.emit(self._seq, detail)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.detail_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


class _PdfPreviewWorker(QRunnable):
    def __init__(
        self,
        seq: int,
        payload: Dict[str, Any],
        scale: float,
        bridge: _SignalsBridge,
        *,
        repo: Optional[InformeAjusteDesktopRepo] = None,
        informe_id: Optional[int] = None,
        estado: str = "",
        updated_at: str = "",
        force_refresh: bool = False,
    ) -> None:
        super().__init__()
        self._seq = seq
        self._payload = payload
        self._scale = scale
        self._bridge = bridge
        self._repo = repo
        self._informe_id = informe_id
        self._estado = str(estado or payload.get("estado") or "")
        self._updated_at = str(updated_at or payload.get("updated_at") or "")
        self._force_refresh = bool(force_refresh)

    def run(self) -> None:
        try:
            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE

            est_norm = normalizar_estado_informe(self._estado)
            pdf_bytes = b""
            if est_norm == ESTADO_APROBADO and self._informe_id and self._repo is not None:
                pdf_bytes, _fname = self._repo.obtener_pdf_bytes(int(self._informe_id), no_store=True)
            if not pdf_bytes:
                pdf_bytes = generar_pdf_informe_ajuste(self._payload)

            key = GLOBAL_PDF_RENDER_CACHE.build_key_informe(
                self._informe_id,
                est_norm,
                self._updated_at,
                pdf_bytes,
                self._scale,
            )
            imgs = None if self._force_refresh else GLOBAL_PDF_RENDER_CACHE.get(key)
            if imgs is None:
                imgs = render_pdf_pages_to_qimages(pdf_bytes, scale=self._scale)
                GLOBAL_PDF_RENDER_CACHE.put(key, imgs)
            try:
                self._bridge.preview_done.emit(self._seq, pdf_bytes, imgs)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self._bridge.preview_err.emit(self._seq, str(exc))
            except RuntimeError:
                pass


_ACTIVE_EMAIL_SIGNALS: set[QObject] = set()


class _EmailSendSignals(QObject):
    finished = pyqtSignal(object, str)


class _EmailSendTask(QRunnable):
    def __init__(self, fn, sig: _EmailSendSignals) -> None:
        super().__init__()
        self._fn = fn
        self._sig = sig

    def run(self) -> None:
        res = None
        err = ""
        try:
            res = self._fn()
        except Exception as exc:
            err = str(exc) or exc.__class__.__name__
        try:
            self._sig.finished.emit(res, err)
        except RuntimeError:
            pass


class _CheckableHeaderView(QHeaderView):
    """Encabezado de tabla con checkbox maestro en sección 0 (solo visible para Admin)."""

    select_all_toggled = pyqtSignal(bool)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._checkbox_enabled = False
        self._checked = False

    def set_checkbox_enabled(self, enabled: bool) -> None:
        if self._checkbox_enabled != bool(enabled):
            self._checkbox_enabled = bool(enabled)
            if not self._checkbox_enabled:
                self._checked = False
            self.viewport().update()

    def set_checked_silent(self, checked: bool) -> None:
        val = bool(checked)
        if self._checked != val:
            self._checked = val
            self.viewport().update()

    def paintSection(self, painter: Optional[QPainter], rect: QRect, logicalIndex: int) -> None:
        super().paintSection(painter, rect, logicalIndex)
        if painter is None or logicalIndex != 0 or not self._checkbox_enabled:
            return
        painter.save()
        try:
            opt = QStyleOptionButton()
            opt.state = QStyle.StateFlag.State_Enabled | (
                QStyle.StateFlag.State_On if self._checked else QStyle.StateFlag.State_Off
            )
            ind_sz = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth, opt, self)
            ind_h = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorHeight, opt, self)
            w = max(14, ind_sz)
            h = max(14, ind_h)
            opt.rect = QRect(
                rect.x() + (rect.width() - w) // 2,
                rect.y() + (rect.height() - h) // 2,
                w,
                h,
            )
            self.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, opt, painter, self)
        finally:
            painter.restore()

    def mousePressEvent(self, event) -> None:
        if event is not None and self._checkbox_enabled:
            idx = self.logicalIndexAt(event.pos())
            if idx == 0:
                self._checked = not self._checked
                self.viewport().update()
                self.select_all_toggled.emit(self._checked)
                event.accept()
                return
        super().mousePressEvent(event)


class EnviarInformesCorreoDialog(QDialog):
    """Modal no bloqueante para enviar o reenviar Informes APROBADOS por correo (solo ADMIN)."""

    def __init__(
        self,
        informes: List[Dict[str, Any]],
        repo: InformeAjusteDesktopRepo,
        *,
        correo_recepcion: str = "",
        rol_usuario: str = "admin",
        usuario_actual: str = "",
        lote_origen_id: Optional[int] = None,
        codigo_lote: str = "",
        para_inicial: str = "",
        cc_adicional_inicial: str = "",
        asunto_inicial: str = "",
        mensaje_inicial: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._informes = [dict(x) for x in (informes or []) if isinstance(x, dict)]
        self._repo = repo
        self._correo_recepcion = str(correo_recepcion or obtener_correo_recepcion()).strip()
        self._rol_usuario = str(rol_usuario or "")
        self._usuario_actual = str(usuario_actual or "")
        self._lote_origen_id = int(lote_origen_id) if lote_origen_id is not None else None
        self._codigo_lote = str(codigo_lote or "").strip()
        self._para_inicial = str(para_inicial or "").strip()
        self._cc_adicional_inicial = str(cc_adicional_inicial or "").strip()
        self._asunto_inicial = str(asunto_inicial or "").strip()
        self._mensaje_inicial = str(mensaje_inicial or "").strip()
        self._sending = False
        self.resultado: Optional[Dict[str, Any]] = None

        self.setWindowTitle(
            f"Reenviar Lote {self._codigo_lote}"
            if self._lote_origen_id and self._codigo_lote
            else "Enviar Informes de Ajuste por Correo"
        )
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 680, 620)
        except Exception:
            self.setMinimumSize(600, 560)
            self.resize(680, 620)
        self._build_ui()
        self._prefill_fields()
        theme_manager.subscribe(lambda _m: self._safe_apply_theme())
        self._apply_theme()

    def _safe_apply_theme(self) -> None:
        try:
            self._apply_theme()
        except RuntimeError:
            pass

    @staticmethod
    def _wrap_field(label_w: QLabel, input_w: QWidget, *, spacing: int = 3) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(spacing)
        label_w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        box.addWidget(label_w)
        box.addWidget(input_w)
        return box

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(6)

        n_sel = len(self._informes)
        es_reenvio = self._lote_origen_id is not None
        titulo_txt = (
            f"Reenviar Lote {self._codigo_lote}".strip()
            if es_reenvio
            else "Enviar Informes Aprobados por Correo"
        )
        hdr = QVBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 2)
        hdr.setSpacing(2)
        self.lbl_title = QLabel(titulo_txt)
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.lbl_sub = QLabel(
            f"{n_sel} informe{'s' if n_sel != 1 else ''} aprobado{'s' if n_sel != 1 else ''} "
            "listo(s) para enviarse con sus firmas oficiales en PDF."
        )
        self.lbl_sub.setProperty("role", "muted")
        self.lbl_sub.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        hdr.addWidget(self.lbl_title)
        hdr.addWidget(self.lbl_sub)
        lay.addLayout(hdr)

        self.lbl_lista_informes = QLabel(f"Informes incluidos en este lote ({n_sel}):")
        self.lbl_lista_informes.setProperty("role", "fieldLabel")
        self.lst_informes = QListWidget()
        self.lst_informes.setFixedHeight(88)
        self.lst_informes.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.lst_informes.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.lst_informes.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        for inf in self._informes:
            num = str(inf.get("numero_informe") or f"INF-{inf.get('id') or ''}").strip()
            fol = str(inf.get("folio_os") or "-").strip()
            cli = str(inf.get("cliente_nombre") or inf.get("cliente") or "-").strip()
            it = QListWidgetItem(f"{num}  ·  {fol}  ·  {cli}")
            it.setSizeHint(QSize(0, 24))
            self.lst_informes.addItem(it)
        lay.addLayout(self._wrap_field(self.lbl_lista_informes, self.lst_informes, spacing=4))

        lay.addSpacing(4)

        self.lbl_para = QLabel("Para (Correo del cliente) *")
        self.lbl_para.setProperty("role", "fieldLabel")
        self.ed_para = QLineEdit()
        self.ed_para.setFixedHeight(36)
        self.ed_para.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ed_para.setPlaceholderText("correo@cliente.com, otro@cliente.com")
        lay.addLayout(self._wrap_field(self.lbl_para, self.ed_para))

        cc_row = QHBoxLayout()
        cc_row.setContentsMargins(0, 2, 0, 2)
        cc_row.setSpacing(8)
        self.lbl_cc_auto = QLabel(f"CC automático: {self._correo_recepcion}")
        self.lbl_cc_auto.setObjectName("chip_cc_auto")
        self.lbl_cc_auto.setFixedHeight(28)
        self.lbl_cc_auto.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.lbl_cc_auto.setToolTip("Copia obligatoria automática a Recepción en cada envío")
        cc_row.addWidget(self.lbl_cc_auto)
        cc_row.addStretch()
        lay.addLayout(cc_row)

        self.lbl_cc_ext = QLabel("CC adicional (opcional, separado por coma)")
        self.lbl_cc_ext.setProperty("role", "fieldLabel")
        self.ed_cc_adicional = QLineEdit()
        self.ed_cc_adicional.setFixedHeight(36)
        self.ed_cc_adicional.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ed_cc_adicional.setPlaceholderText("opcional1@empresa.com, opcional2@empresa.com")
        lay.addLayout(self._wrap_field(self.lbl_cc_ext, self.ed_cc_adicional))

        self.lbl_asunto = QLabel("Asunto")
        self.lbl_asunto.setProperty("role", "fieldLabel")
        self.ed_asunto = QLineEdit()
        self.ed_asunto.setFixedHeight(36)
        self.ed_asunto.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay.addLayout(self._wrap_field(self.lbl_asunto, self.ed_asunto))

        self.lbl_mensaje = QLabel("Mensaje")
        self.lbl_mensaje.setProperty("role", "fieldLabel")
        self.ed_mensaje = QPlainTextEdit()
        self.ed_mensaje.setMinimumHeight(64)
        self.ed_mensaje.setMaximumHeight(120)
        self.ed_mensaje.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        lay.addLayout(self._wrap_field(self.lbl_mensaje, self.ed_mensaje), 1)

        # Fila dedicada de estado siempre reservada encima de los botones (0 encimado)
        self.lbl_estado = QLabel("")
        self.lbl_estado.setMinimumHeight(22)
        self.lbl_estado.setWordWrap(True)
        self.lbl_estado.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.lbl_estado.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.lbl_estado)

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 4, 0, 0)
        btns.setSpacing(10)
        btns.addStretch()
        self.btn_cancelar = QPushButton("Cancelar")
        self.btn_cancelar.setFixedHeight(36)
        self.btn_cancelar.setMinimumWidth(104)
        self.btn_cancelar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancelar.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancelar)

        verbo = "Reenviar" if es_reenvio else "Enviar"
        self.btn_enviar = QPushButton(f"{verbo} {n_sel} Informe(s)")
        self.btn_enviar.setProperty("variant", "primary")
        self.btn_enviar.setFixedHeight(36)
        self.btn_enviar.setMinimumWidth(165)
        self.btn_enviar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enviar.clicked.connect(self._enviar_async)
        btns.addWidget(self.btn_enviar)
        lay.addLayout(btns)

    def _prefill_fields(self) -> None:
        if self._para_inicial:
            self.ed_para.setText(self._para_inicial)
        else:
            correos_sug: List[str] = []
            vistos: set[str] = set()
            for inf in self._informes:
                raw_c = str(
                    inf.get("correo_cliente_sugerido")
                    or inf.get("enviado_a_correo")
                    or inf.get("correo_destino")
                    or ""
                ).strip()
                if not raw_c:
                    continue
                for part in raw_c.replace(";", ",").split(","):
                    c = part.strip()
                    if c and "@" in c and c.lower() not in vistos:
                        vistos.add(c.lower())
                        correos_sug.append(c)
            if correos_sug:
                self.ed_para.setText(", ".join(correos_sug))

        if self._cc_adicional_inicial:
            self.ed_cc_adicional.setText(self._cc_adicional_inicial)

        folios = [str(inf.get("numero_informe") or inf.get("folio_os") or "") for inf in self._informes]
        folios = [f for f in folios if f]
        if self._asunto_inicial:
            self.ed_asunto.setText(self._asunto_inicial)
        elif len(self._informes) == 1:
            inf0 = self._informes[0]
            num0 = inf0.get("numero_informe") or ""
            fol0 = inf0.get("folio_os") or ""
            cli0 = inf0.get("cliente_nombre") or inf0.get("cliente") or ""
            self.ed_asunto.setText(f"Informe de Ajuste {num0} — {fol0} — {cli0}".strip(" —"))
        else:
            clientes_unicos = sorted({
                str(inf.get("cliente_nombre") or inf.get("cliente") or "").strip()
                for inf in self._informes
                if str(inf.get("cliente_nombre") or inf.get("cliente") or "").strip()
            })
            cli_lbl = clientes_unicos[0] if len(clientes_unicos) == 1 else "Cliente"
            self.ed_asunto.setText(f"Informes de Ajuste ({', '.join(folios)}) — {cli_lbl}".strip(" —"))

        if self._mensaje_inicial:
            self.ed_mensaje.setPlainText(self._mensaje_inicial)
        elif len(self._informes) == 1:
            inf0 = self._informes[0]
            num0 = inf0.get("numero_informe") or ""
            fol0 = inf0.get("folio_os") or ""
            cli0 = inf0.get("cliente_nombre") or inf0.get("cliente") or ""
            self.ed_mensaje.setPlainText(
                f"Estimado cliente {cli0},\n\n"
                f"Adjuntamos el Informe de Ajuste Metrológico {num0} (OS {fol0}) "
                "debidamente revisado y autorizado conforme a la NOM-010-SCFI-1994.\n\n"
                "Quedamos a sus órdenes para cualquier duda o seguimiento."
            )
        else:
            self.ed_mensaje.setPlainText(
                f"Estimado cliente,\n\n"
                f"Adjuntamos {len(self._informes)} Informes de Ajuste Metrológico ({', '.join(folios)}) "
                "debidamente revisados y autorizados conforme a la NOM-010-SCFI-1994.\n\n"
                "Quedamos a sus órdenes para cualquier duda o seguimiento."
            )

    def _apply_theme(self) -> None:
        is_dark = PALETTE["canvas"] == "#121214"
        chip_bg = "#252529" if is_dark else "#F2F2F7"
        chip_fg = PALETTE["text_primary"]
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
            f"QLabel[role='muted'] {{ color: {PALETTE['text_secondary']}; font-size: 11.5px; }}"
            f"QLabel[role='fieldLabel'] {{ color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; }}"
            f"QLabel[role='pageTitle'] {{ color: {PALETTE['text_primary']}; font-size: 16px; font-weight: 700; }}"
            f"QLineEdit {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 4px 10px; font-size: 12px; }}"
            f"QPlainTextEdit {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 6px 10px; font-size: 12px; }}"
            f"QListWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 7px; padding: 3px 6px; font-size: 12px; }}"
            f"QLabel#chip_cc_auto {{ background: {chip_bg}; color: {chip_fg}; border: 1px solid {PALETTE['border']}; "
            f"border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600; }}"
        )

    def _set_sending_state(self, sending: bool, info_msg: str = "", error_msg: str = "") -> None:
        self._sending = bool(sending)
        for w in (self.ed_para, self.ed_cc_adicional, self.ed_asunto, self.ed_mensaje, self.btn_enviar):
            w.setEnabled(not self._sending)
        self.btn_cancelar.setEnabled(not self._sending)
        if error_msg:
            self.lbl_estado.setStyleSheet("color: #DC2626; font-size: 12px; font-weight: 600; background: transparent;")
            self.lbl_estado.setText(error_msg)
        elif info_msg:
            self.lbl_estado.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px; font-weight: 600; background: transparent;")
            self.lbl_estado.setText(info_msg)
        else:
            self.lbl_estado.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px; background: transparent;")
            self.lbl_estado.setText("")

    def _enviar_async(self) -> None:
        if self._sending:
            return
        para = self.ed_para.text().strip()
        if not para or "@" not in para:
            self._set_sending_state(False, error_msg="Ingresa al menos un correo destinatario válido en «Para».")
            return
        ids = [int(inf["id"]) for inf in self._informes if inf.get("id") is not None]
        if not ids:
            self._set_sending_state(False, error_msg="No hay informes válidos seleccionados para enviar.")
            return

        cc_ext = self.ed_cc_adicional.text().strip()
        asunto = self.ed_asunto.text().strip()
        mensaje = self.ed_mensaje.toPlainText().strip()
        verbo_prog = "Reenviando" if self._lote_origen_id is not None else "Enviando"
        self._set_sending_state(
            True,
            info_msg=f"{verbo_prog} {len(ids)} informe(s) con copia automática a {self._correo_recepcion}...",
        )

        sig = _EmailSendSignals()
        _ACTIVE_EMAIL_SIGNALS.add(sig)
        dlg_ref = weakref.ref(self)

        def _call():
            return self._repo.enviar_informes_correo_admin(
                informes_ids=ids,
                para=para,
                cc_adicional=cc_ext,
                asunto=asunto,
                mensaje=mensaje,
                rol_usuario=self._rol_usuario,
                enviado_por=self._usuario_actual,
                lote_origen_id=self._lote_origen_id,
            )

        def _done(res, err):
            _ACTIVE_EMAIL_SIGNALS.discard(sig)
            dlg = dlg_ref()
            if dlg is None:
                return
            if err:
                dlg._set_sending_state(False, error_msg=f"No se pudo enviar: {err}")
                return
            dlg.resultado = res if isinstance(res, dict) else {"ok": True}
            dlg._set_sending_state(False)
            dlg.accept()

        sig.finished.connect(_done)
        QThreadPool.globalInstance().start(_EmailSendTask(_call, sig))


class DetalleLoteEnvioDialog(QDialog):
    """Modal para inspeccionar un lote enviado (Ver Lote), abrir/descargar PDFs o reenviar el lote."""

    def __init__(
        self,
        lote: Dict[str, Any],
        repo: InformeAjusteDesktopRepo,
        *,
        es_admin: bool = False,
        on_open_informe=None,
        on_resend_lote=None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._lote = dict(lote or {})
        self._repo = repo
        self._es_admin = bool(es_admin)
        self._on_open_informe = on_open_informe
        self._on_resend_lote = on_resend_lote

        cod = str(self._lote.get("codigo_lote") or "Lote")
        self.setWindowTitle(f"Detalle de Envío · {cod}")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 860, 580)
        except Exception:
            self.setMinimumSize(780, 520)
            self.resize(860, 580)
        self._build_ui()
        theme_manager.subscribe(lambda _m: self._safe_apply_theme())
        self._apply_theme()

    def _safe_apply_theme(self) -> None:
        try:
            self._apply_theme()
        except RuntimeError:
            pass

    @staticmethod
    def _fmt_fecha(raw: Any) -> str:
        s = str(raw or "").strip().replace("T", " ")
        return s[:16] if len(s) >= 16 else (s or "—")

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        cod = str(self._lote.get("codigo_lote") or "ENV")
        tot = int(self._lote.get("total_informes") or len(self._lote.get("informes") or []))
        tot_reenv = int(self._lote.get("total_reenvios") or 0)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel(f"Lote {cod} · {tot} informe{'s' if tot != 1 else ''}")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel(str(self._lote.get("cliente_resumen") or "—"))
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        hdr.addLayout(tcol, 1)

        if tot_reenv > 0:
            chip_r = QLabel(f"Reenviado ×{tot_reenv}")
            chip_r.setProperty("role", "chip")
            hdr.addWidget(chip_r)
        lay.addLayout(hdr)

        meta_card = QFrame()
        meta_card.setProperty("card", True)
        mg = QGridLayout(meta_card)
        mg.setContentsMargins(14, 10, 14, 10)
        mg.setHorizontalSpacing(18)
        mg.setVerticalSpacing(6)

        ult_r = self._lote.get("ultimo_reenvio_at")
        fecha_txt = self._fmt_fecha(self._lote.get("enviado_at"))
        if ult_r:
            fecha_txt = f"{fecha_txt}  (Último reenvío: {self._fmt_fecha(ult_r)})"

        campos = [
            ("Fecha de envío:", fecha_txt),
            ("Enviado por:", str(self._lote.get("enviado_por") or "—")),
            ("Para:", str(self._lote.get("para_correos") or "—")),
            ("CC:", str(self._lote.get("cc_correos") or "—")),
            ("Asunto:", str(self._lote.get("asunto") or "—")),
        ]
        for idx, (k_txt, v_txt) in enumerate(campos):
            lk = QLabel(k_txt)
            lk.setProperty("role", "fieldLabel")
            lv = QLabel(v_txt)
            lv.setWordWrap(True)
            mg.addWidget(lk, idx, 0, Qt.AlignmentFlag.AlignTop)
            mg.addWidget(lv, idx, 1)
        mg.setColumnStretch(1, 1)
        lay.addWidget(meta_card)

        lbl_tbl = QLabel("Informes incluidos en este lote:")
        lbl_tbl.setProperty("role", "fieldLabel")
        lay.addWidget(lbl_tbl)

        self.tbl_detalle_lote = QTableWidget(0, 7)
        self.tbl_detalle_lote.setHorizontalHeaderLabels([
            "N° Informe", "Folio OS", "Cliente", "Equipo / Serie", "Técnico", "Fecha", "Acciones",
        ])
        self.tbl_detalle_lote.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_detalle_lote.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_detalle_lote.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_detalle_lote.verticalHeader().setVisible(False)
        self.tbl_detalle_lote.setShowGrid(False)
        self.tbl_detalle_lote.verticalHeader().setDefaultSectionSize(44)
        hh = self.tbl_detalle_lote.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_detalle_lote.setColumnWidth(0, 88)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tbl_detalle_lote.setColumnWidth(1, 95)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_detalle_lote.setColumnWidth(4, 120)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_detalle_lote.setColumnWidth(5, 90)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.tbl_detalle_lote.setColumnWidth(6, 200)

        infs = list(self._lote.get("informes") or [])
        self.tbl_detalle_lote.setRowCount(len(infs))
        for r_idx, inf in enumerate(infs):
            self.tbl_detalle_lote.setRowHeight(r_idx, 44)
            vals = (
                str(inf.get("numero_informe") or f"INF-{inf.get('id') or ''}"),
                str(inf.get("folio_os") or "—"),
                str(inf.get("cliente") or inf.get("cliente_nombre") or "—"),
                str(inf.get("equipo_serie") or "—"),
                str(inf.get("tecnico") or inf.get("tecnico_nombre") or "—"),
                str(inf.get("fecha_servicio") or "")[:10],
            )
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c_idx == 0:
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.tbl_detalle_lote.setItem(r_idx, c_idx, it)

            act_w = QWidget()
            al = QHBoxLayout(act_w)
            al.setContentsMargins(4, 0, 4, 0)
            al.setSpacing(6)
            al.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn_prev = QPushButton("Abrir Preview")
            btn_prev.setProperty("variant", "tableBtn")
            _apply_compact_table_btn_style(btn_prev, height=28)
            btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_prev.clicked.connect(lambda _c, d=inf: self._abrir_preview_item(d))
            al.addWidget(btn_prev)

            btn_dl = QPushButton("Descargar")
            btn_dl.setProperty("variant", "tableBtn")
            _apply_compact_table_btn_style(btn_dl, height=28)
            btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_dl.clicked.connect(lambda _c, d=inf: self._descargar_pdf_item(d))
            al.addWidget(btn_dl)
            self.tbl_detalle_lote.setCellWidget(r_idx, 6, act_w)

        lay.addWidget(self.tbl_detalle_lote, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch()
        self.btn_cerrar = QPushButton("Cerrar")
        self.btn_cerrar.setProperty("variant", "tableBtn")
        _apply_compact_table_btn_style(self.btn_cerrar, height=34)
        self.btn_cerrar.clicked.connect(self.accept)
        footer.addWidget(self.btn_cerrar)

        self.btn_reenviar_lote = QPushButton("Reenviar este Lote")
        self.btn_reenviar_lote.setProperty("variant", "primary")
        _apply_primary_action_btn_style(self.btn_reenviar_lote, height=34, min_width=145)
        self.btn_reenviar_lote.setVisible(self._es_admin)
        self.btn_reenviar_lote.clicked.connect(self._on_click_reenviar)
        footer.addWidget(self.btn_reenviar_lote)
        lay.addLayout(footer)

    def _abrir_preview_item(self, inf: Dict[str, Any]) -> None:
        if callable(self._on_open_informe):
            self.accept()
            self._on_open_informe(dict(inf))

    def _descargar_pdf_item(self, inf: Dict[str, Any]) -> None:
        iid = inf.get("id")
        if not iid:
            return
        try:
            pdf_bytes, fname = self._repo.obtener_pdf_bytes(int(iid), no_store=True)
            dest, _ = QFileDialog.getSaveFileName(self, "Guardar PDF del Informe", fname, "PDF (*.pdf)")
            if not dest:
                return
            with open(dest, "wb") as f:
                f.write(pdf_bytes)
            show_toast(self, f"PDF guardado en {os.path.basename(dest)}", level="success")
        except Exception as exc:
            QMessageBox.warning(self, "Descargar PDF", f"No se pudo descargar el PDF:\n{exc}")

    def _on_click_reenviar(self) -> None:
        if callable(self._on_resend_lote):
            self.accept()
            self._on_resend_lote(dict(self._lote))

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
            f"QLabel[role='muted'] {{ color: {PALETTE['text_secondary']}; font-size: 11.5px; }}"
            f"QLabel[role='fieldLabel'] {{ color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; }}"
            f"QLabel[role='pageTitle'] {{ color: {PALETTE['text_primary']}; font-size: 16px; font-weight: 700; }}"
        )


class SeleccionarOSDailog(QDialog):
    """Selector asíncrono de OS de Ajuste para generar un borrador de Informe."""

    def __init__(self, repo: InformeAjusteDesktopRepo, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._repo = repo
        self._items: List[Dict[str, Any]] = []
        self._load_seq = 0
        self._bridge = _SignalsBridge(self)
        self._bridge.os_done.connect(self._on_loaded)
        self._bridge.os_err.connect(self._on_error)
        self.folio_elegido: Optional[str] = None
        self.setWindowTitle("Generar Informe de Ajuste desde OS")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 820, 480)
        except Exception:
            self.resize(820, 480)
        self._build_ui()
        self._apply_theme()
        self._load_async()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lbl = QLabel("Selecciona una Orden de Servicio para precargar equipo, mediciones NOM-010 y firma:")
        lbl.setProperty("role", "muted")
        lay.addWidget(lbl)

        self.ed_filtro = QLineEdit()
        self.ed_filtro.setPlaceholderText("Filtrar por folio OS, cliente, marca o serie...")
        self.ed_filtro.textChanged.connect(self._render)
        lay.addWidget(self.ed_filtro)

        self.lbl_estado = QLabel("Cargando órdenes disponibles...")
        self.lbl_estado.setProperty("role", "hint")
        lay.addWidget(self.lbl_estado)

        self.tabla = QTableWidget(0, 6)
        self.tabla.setHorizontalHeaderLabels(["Folio OS", "Fecha", "Cliente", "Servicio", "Equipo", "Técnico"])
        self.tabla.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabla.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tabla.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabla.verticalHeader().setVisible(False)
        hh = self.tabla.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tabla.doubleClicked.connect(lambda _idx: self._aceptar())
        lay.addWidget(self.tabla, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("Cancelar")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("Precargar Informe")
        b_ok.setProperty("variant", "primary")
        b_ok.clicked.connect(self._aceptar)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
            f"QTableWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; gridline-color: {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background: {PALETTE['table_header']}; color: {PALETTE['text_secondary']}; padding: 6px; border: none; }}"
        )

    def _load_async(self) -> None:
        self._load_seq += 1
        QThreadPool.globalInstance().start(_EligibleOSWorker(self._load_seq, self._repo, self._bridge))

    def _on_loaded(self, seq: int, rows: list) -> None:
        if seq != self._load_seq:
            return
        self._items = rows or []
        self.lbl_estado.setText(f"{len(self._items)} órdenes elegibles")
        self._render()

    def _on_error(self, seq: int, msg: str) -> None:
        if seq != self._load_seq:
            return
        self.lbl_estado.setText(f"No se pudieron cargar las órdenes: {msg}")

    def _render(self) -> None:
        q = self.ed_filtro.text().strip().lower()
        vis = [
            r for r in self._items
            if not q or any(
                q in str(r.get(k) or "").lower()
                for k in ("folio_os", "cliente_nombre", "marca", "modelo", "serie", "tecnico_nombre")
            )
        ]
        self.tabla.setUpdatesEnabled(False)
        try:
            self.tabla.setRowCount(len(vis))
            for i, r in enumerate(vis):
                eq = f"{r.get('marca', '')} {r.get('modelo', '')}".strip() or "—"
                for c_i, val in enumerate([
                    str(r.get("folio_os") or ""),
                    str(r.get("fecha") or "")[:10],
                    str(r.get("cliente_nombre") or ""),
                    str(r.get("tipo_servicio") or ""),
                    eq,
                    str(r.get("tecnico_nombre") or ""),
                ]):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, r.get("folio_os"))
                    self.tabla.setItem(i, c_i, it)
        finally:
            self.tabla.setUpdatesEnabled(True)

    def _aceptar(self) -> None:
        row = self.tabla.currentRow()
        if row < 0:
            QMessageBox.information(self, "Selección", "Selecciona una Orden de Servicio.")
            return
        self.folio_elegido = self.tabla.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.accept()


class _TabletPollSignal(QObject):
    finished = pyqtSignal(object, object)


_ACTIVE_TABLET_POLL_SIGS: set[_TabletPollSignal] = set()


class _TabletPollTask(QRunnable):
    def __init__(self, fn, sig: _TabletPollSignal):
        super().__init__()
        self.setAutoDelete(True)
        self._fn = fn
        self._sig = sig

    def run(self) -> None:
        try:
            res = self._fn()
            self._sig.finished.emit(res, None)
        except Exception as exc:
            self._sig.finished.emit(None, str(exc))


class EsperandoFirmaTabletDialog(QDialog):
    """Diálogo no bloqueante que envía solicitud a Tablet y espera firma del revisor para aprobar."""

    def __init__(self, repo: InformeAjusteDesktopRepo, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._repo = repo
        self.firma_lista: bool = False
        self.ir_a_mi_firma: bool = False
        self._in_flight: bool = False
        self._ticks: int = 0
        self._closed: bool = False

        self.setWindowTitle("Firma requerida en Tablet")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 500, 320)
        except Exception:
            self.setMinimumWidth(480)
        self.setModal(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 22)
        lay.setSpacing(14)

        lbl_title = QLabel("Capturar firma en Tablet para aprobar PDF")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        lay.addWidget(lbl_title)

        lbl_desc = QLabel(
            "Se envió la solicitud a la Tablet Android. Firma ahí en «Mi Firma» o «Recabar Firmas»; "
            "esta ventana detectará tu firma automáticamente y aprobará el informe."
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setProperty("role", "muted")
        lay.addWidget(lbl_desc)

        status_box = QFrame()
        status_box.setProperty("card", True)
        s_lay = QHBoxLayout(status_box)
        s_lay.setContentsMargins(14, 12, 14, 12)
        s_lay.setSpacing(10)
        self._dot = QFrame()
        self._dot.setFixedSize(8, 8)
        self._dot.setStyleSheet("background: #C8102E; border-radius: 4px; border: none;")
        s_lay.addWidget(self._dot)
        self._lbl_status = QLabel("Enviando solicitud a Render...")
        self._lbl_status.setWordWrap(True)
        self._lbl_status.setStyleSheet("font-size: 13px; font-weight: 600;")
        s_lay.addWidget(self._lbl_status, 1)
        lay.addWidget(status_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self._btn_cancelar = QPushButton("Cancelar")
        self._btn_cancelar.clicked.connect(self._on_cancelar)
        self._btn_mi_firma = QPushButton("Ir a Mi Firma")
        self._btn_mi_firma.clicked.connect(self._on_ir_mi_firma)
        self._btn_sync = QPushButton("Ya firmé en Tablet — Sincronizar y Aprobar")
        self._btn_sync.setProperty("variant", "primary")
        self._btn_sync.clicked.connect(self._check_now)

        btn_row.addWidget(self._btn_cancelar)
        btn_row.addWidget(self._btn_mi_firma)
        btn_row.addStretch()
        btn_row.addWidget(self._btn_sync)
        lay.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(3500)
        self._timer.timeout.connect(self._check_now)

        self._enviar_solicitud()

    def _run_bg(self, fn, cb) -> None:
        sig = _TabletPollSignal()
        _ACTIVE_TABLET_POLL_SIGS.add(sig)
        weak_self = weakref.ref(self)

        def _done(res, err):
            _ACTIVE_TABLET_POLL_SIGS.discard(sig)
            sig.deleteLater()
            dlg = weak_self()
            if dlg is None or dlg._closed:
                return
            try:
                cb(res, err)
            except RuntimeError:
                pass

        sig.finished.connect(_done)
        QThreadPool.globalInstance().start(_TabletPollTask(fn, sig))

    def _enviar_solicitud(self) -> None:
        def _call():
            return self._repo.solicitar_firma_tablet()

        def _done(res, err):
            if err:
                self._lbl_status.setText(f"No se pudo enviar solicitud automática: {err}")
                return
            self._lbl_status.setText("Solicitud activa en Tablet · esperando firma (cada 3.5 s)...")
            if not self._timer.isActive():
                self._timer.start()

        self._run_bg(_call, _done)

    def _check_now(self) -> None:
        if self._in_flight:
            return
        self._ticks += 1
        if self._ticks > 85:
            self._timer.stop()
            self._lbl_status.setText(
                "Espera automática pausada. Firma en Tablet y pulsa «Ya firmé en Tablet — Sincronizar y Aprobar»."
            )
            return
        self._in_flight = True
        self._btn_sync.setEnabled(False)

        def _call():
            return self._repo.obtener_mi_firma()

        def _done(res, err):
            self._in_flight = False
            self._btn_sync.setEnabled(True)
            if err or not isinstance(res, dict):
                self._lbl_status.setText(f"Esperando confirmación en Render... ({err or 'reintentando'})")
                return
            if bool(res.get("tiene_firma")) and str(res.get("firma_base64") or "").strip():
                self._timer.stop()
                self.firma_lista = True
                self._dot.setStyleSheet("background: #16A34A; border-radius: 4px; border: none;")
                self._lbl_status.setText("Firma sincronizada correctamente. Aprobando informe...")
                self.accept()

        self._run_bg(_call, _done)

    def _on_ir_mi_firma(self) -> None:
        self._closed = True
        self._timer.stop()
        self.ir_a_mi_firma = True
        self.reject()

    def _on_cancelar(self) -> None:
        self._closed = True
        self._timer.stop()
        self._run_bg(self._repo.cancelar_solicitud_tablet, lambda _r, _e: None)
        self.reject()

    def closeEvent(self, event) -> None:
        self._closed = True
        self._timer.stop()
        super().closeEvent(event)


class InformesAjusteTab(QWidget):
    """Módulo Apple/Linear de Informes de Servicio (Ajuste) con Preview PDF embebida."""

    navegar_a = pyqtSignal(str)
    _PAGE_SIZE = 35

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        from services.ui_perf import SwrCache
        self._swr = SwrCache(ttl_seconds=20.0)
        self._repo = InformeAjusteDesktopRepo()
        self._informes: List[Dict[str, Any]] = []
        self._patrones_cat: List[Dict[str, Any]] = []
        self._patrones_seleccionados: set[str] = set()
        self._patrones_extra_by_key: Dict[str, Dict[str, Any]] = {}
        self._patron_rows: List[_PatronCheckRow] = []
        self._patrones_editable: bool = True
        self._current_id: Optional[int] = None
        self._current_data: Dict[str, Any] = {}
        self._last_pdf_bytes: Optional[bytes] = None
        self._last_qimages: List[Any] = []
        self._preview_scale: float = 1.45
        self._fit_width: bool = True
        self._updating_ui = False
        rol_ini = self._session_rol_efectivo()
        self._filtro_estado_tab: str = (
            ESTADO_SIN_INFORME if (rol_ini and not puede_revisar_informe(rol_ini)) else "TODOS"
        )
        self._filtro_tecnico_nombre: str = ""
        self._user_override_tab: bool = False
        self._current_page: int = 1
        self._total_pages: int = 1
        self._list_seq: int = 0
        self._lotes_seq: int = 0
        self._preload_seq: int = 0
        self._detail_seq: int = 0
        self._preview_seq: int = 0
        self._ws_dirty: bool = False
        self._lotes_enviados: List[Dict[str, Any]] = []
        self._lotes_visibles: List[Dict[str, Any]] = []
        self._selected_lote_id: Optional[int] = None
        self._seleccionados_envio: set[int] = set()
        self._correo_recepcion: str = obtener_correo_recepcion()
        self._bandeja_has_checkbox_col: bool = False
        self._lecturas_d_invalidas_count: int = 0
        self._last_max_prima_leyenda: str = ""
        self._obs_max_prima_manual_edit: bool = False
        self._syncing_max_prima: bool = False

        self._bridge = _SignalsBridge(self)
        self._bridge.list_done.connect(self._on_list_done)
        self._bridge.list_err.connect(self._on_list_err)
        self._bridge.lotes_done.connect(self._on_lotes_done)
        self._bridge.lotes_err.connect(self._on_lotes_err)
        self._bridge.preload_done.connect(self._on_preload_done)
        self._bridge.preload_err.connect(self._on_preload_err)
        self._bridge.detail_done.connect(self._on_detail_done)
        self._bridge.detail_err.connect(self._on_detail_err)
        self._bridge.preview_done.connect(self._on_preview_done)
        self._bridge.preview_err.connect(self._on_preview_err)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._on_debounced_search)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(600)
        self._preview_timer.timeout.connect(self._trigger_preview_now)

        self._build_ui()
        theme_manager.subscribe(lambda _m: self._apply_theme())
        self._apply_theme()
        self.recargar_todo()

    # =========================================================================
    # Construcción de UI (2 Vistas: Bandeja y Workspace Split)
    # =========================================================================
    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._stack = QStackedWidget()
        self._page_bandeja = self._build_bandeja_view()
        self._page_workspace = self._build_workspace_view()
        self._stack.addWidget(self._page_bandeja)
        self._stack.addWidget(self._page_workspace)
        self._stack.setCurrentWidget(self._page_bandeja)
        root.addWidget(self._stack, 1)

    def _build_bandeja_view(self) -> QWidget:
        page = QWidget()
        page.setProperty("canvas", True)
        lay = QVBoxLayout(page)
        self._bandeja_lay = lay
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        # Cabecera Bandeja
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel("Informes de Ajuste")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel("Evaluación NOM-010-SCFI-1994 (EMT 2× en servicio), aprobación y vista previa PDF de 2 páginas.")
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        hdr.addLayout(tcol, 1)

        self.btn_consecutivo = QPushButton("Consecutivo: P2935")
        self.btn_consecutivo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_consecutivo.setToolTip("Solo Administrador: ajustar el siguiente folio consecutivo")
        self.btn_consecutivo.clicked.connect(self._abrir_modal_consecutivo)
        self.btn_consecutivo.setVisible(es_admin_informes(self._session_rol_efectivo()))
        hdr.addWidget(self.btn_consecutivo)

        self.btn_refresh = QPushButton("Actualizar")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.recargar_todo)
        hdr.addWidget(self.btn_refresh)

        self.btn_desde_os = QPushButton("+ Nuevo desde OS de Ajuste")
        self.btn_desde_os.setProperty("variant", "primary")
        self.btn_desde_os.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_desde_os.clicked.connect(self._abrir_selector_os)
        hdr.addWidget(self.btn_desde_os)
        lay.addLayout(hdr)

        # Barra de filtros (píldoras segmentadas + filtro técnico + entrenamiento + buscador 300ms)
        fbar = QFrame()
        fbar.setProperty("card", True)
        fl = QHBoxLayout(fbar)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(8)

        seg = QFrame()
        seg.setProperty("segmented", True)
        seg_l = QHBoxLayout(seg)
        seg_l.setContentsMargins(2, 2, 2, 2)
        seg_l.setSpacing(3)
        self._grp_estado = QButtonGroup(self)
        self._grp_estado.setExclusive(True)
        self._seg_buttons: Dict[str, QPushButton] = {}
        for lbl_txt, key in (
            ("Pendientes de Informe (0)", ESTADO_SIN_INFORME),
            ("Borrador", ESTADO_BORRADOR),
            ("En Revisión", ESTADO_PENDIENTE_REVISION),
            ("Aprobados", ESTADO_APROBADO),
            ("Aprobados y Enviados", ESTADO_APROBADOS_Y_ENVIADOS),
            ("Todos", "TODOS"),
        ):
            btn = QPushButton(lbl_txt)
            btn.setProperty("segmentBtn", True)
            btn.setCheckable(True)
            btn.setChecked(key == self._filtro_estado_tab)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, k=key: self._set_filtro_estado(k, manual=True))
            self._grp_estado.addButton(btn)
            self._seg_buttons[key] = btn
            seg_l.addWidget(btn)
        fl.addWidget(seg)

        self.cmb_filtro_tecnico = QComboBox()
        self.cmb_filtro_tecnico.setMinimumWidth(165)
        self.cmb_filtro_tecnico.addItem("Todos los técnicos", "")
        self.cmb_filtro_tecnico.currentIndexChanged.connect(self._on_tecnico_filtro_changed)
        fl.addWidget(self.cmb_filtro_tecnico)

        self.chk_ent_bandeja = QCheckBox("Entrenamiento")
        self.chk_ent_bandeja.setChecked(False)
        self.chk_ent_bandeja.toggled.connect(lambda _v: self.recargar_todo())
        fl.addWidget(self.chk_ent_bandeja)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar por No. Informe, folio OS, cliente o serie...")
        self.ed_buscar.textChanged.connect(self._on_search_text_changed)
        fl.addWidget(self.ed_buscar, 1)

        self.lbl_bandeja_status = QLabel("")
        self.lbl_bandeja_status.setProperty("role", "muted")
        fl.addWidget(self.lbl_bandeja_status)
        lay.addWidget(fbar)

        # Barra contextual de envío masivo (visible únicamente para ADMIN cuando hay ≥1 seleccionado)
        self._bar_envio_masivo = QFrame()
        self._bar_envio_masivo.setProperty("card", True)
        ebl = QHBoxLayout(self._bar_envio_masivo)
        ebl.setContentsMargins(14, 8, 14, 8)
        ebl.setSpacing(10)
        self.lbl_sel_envio = QLabel("0 informes aprobados seleccionados")
        self.lbl_sel_envio.setProperty("role", "subSectionTitle")
        ebl.addWidget(self.lbl_sel_envio)
        ebl.addStretch()
        self.btn_limpiar_sel_envio = QPushButton("Limpiar selección")
        self.btn_limpiar_sel_envio.setProperty("variant", "tableBtn")
        _apply_compact_table_btn_style(self.btn_limpiar_sel_envio, height=30)
        self.btn_limpiar_sel_envio.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_limpiar_sel_envio.clicked.connect(self._limpiar_seleccion_envio)
        ebl.addWidget(self.btn_limpiar_sel_envio)
        self.btn_enviar_correo_masivo = QPushButton("Enviar por Correo (0)")
        self.btn_enviar_correo_masivo.setProperty("variant", "primary")
        _apply_primary_action_btn_style(self.btn_enviar_correo_masivo, height=32)
        self.btn_enviar_correo_masivo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enviar_correo_masivo.clicked.connect(self._abrir_modal_envio_masivo)
        ebl.addWidget(self.btn_enviar_correo_masivo)
        self._bar_envio_masivo.setVisible(False)
        lay.addWidget(self._bar_envio_masivo)

        # Tabla Bandeja 100% ancho (máx 35 filas/página)
        tcard = QFrame()
        tcard.setProperty("card", True)
        tl = QVBoxLayout(tcard)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)

        self._bandeja_table_stack = QStackedWidget()

        self.tbl_bandeja = QTableWidget(0, 8)
        self._bandeja_header = _CheckableHeaderView(self.tbl_bandeja)
        self._bandeja_header.select_all_toggled.connect(self._on_toggle_select_all_visible)
        self.tbl_bandeja.setHorizontalHeader(self._bandeja_header)
        self.tbl_bandeja.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_bandeja.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_bandeja.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_bandeja.verticalHeader().setVisible(False)
        self.tbl_bandeja.setShowGrid(False)
        self.tbl_bandeja.verticalHeader().setMinimumSectionSize(44)
        self.tbl_bandeja.verticalHeader().setDefaultSectionSize(46)
        self._sync_bandeja_columns_for_role(force=True)
        self.tbl_bandeja.doubleClicked.connect(self._on_bandeja_double_click)
        self._bandeja_table_stack.addWidget(self.tbl_bandeja)

        # Workspace Master-Detail exclusivo de historial agrupado por Lote ("Aprobados y Enviados")
        self._lotes_workspace = QWidget()
        self._lotes_workspace.setObjectName("lotes_master_detail_ws")
        lws_lay = QHBoxLayout(self._lotes_workspace)
        lws_lay.setContentsMargins(0, 0, 0, 0)
        lws_lay.setSpacing(0)

        self._lotes_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._lotes_splitter.setChildrenCollapsible(False)
        self._lotes_splitter.setHandleWidth(8)

        # Panel izquierdo (58%): Tabla limpia de 5 columnas sin pared de botones rojos
        self.tbl_lotes = QTableWidget(0, 5)
        self.tbl_lotes.setHorizontalHeaderLabels([
            "Lote", "Cliente y Folios", "Destinatario", "Envío", "Acción",
        ])
        self.tbl_lotes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_lotes.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_lotes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_lotes.verticalHeader().setVisible(False)
        self.tbl_lotes.setShowGrid(False)
        self.tbl_lotes.verticalHeader().setMinimumSectionSize(58)
        self.tbl_lotes.verticalHeader().setDefaultSectionSize(58)
        lh = self.tbl_lotes.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_lotes.setColumnWidth(0, 165)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        lh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_lotes.setColumnWidth(3, 145)
        lh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_lotes.setColumnWidth(4, 84)
        self.tbl_lotes.doubleClicked.connect(self._on_lote_double_click)
        self.tbl_lotes.itemSelectionChanged.connect(self._on_lote_selection_changed)
        self._lotes_splitter.addWidget(self.tbl_lotes)

        # Panel derecho (42%): Tarjeta fija de detalle completo del lote seleccionado
        self._lote_detail_card = QFrame()
        self._lote_detail_card.setObjectName("lote_detail_card")
        self._lote_detail_card.setMinimumWidth(370)
        dc_outer = QVBoxLayout(self._lote_detail_card)
        dc_outer.setContentsMargins(0, 0, 0, 0)
        dc_outer.setSpacing(0)

        self._lote_detail_scroll = QScrollArea()
        self._lote_detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._lote_detail_scroll.setWidgetResizable(True)

        self._lote_detail_content = QWidget()
        self._lote_detail_content.setObjectName("lote_detail_scroll_body")
        dc_lay = QVBoxLayout(self._lote_detail_content)
        dc_lay.setContentsMargins(20, 18, 20, 18)
        dc_lay.setSpacing(12)

        self._lote_detail_empty = QLabel("Sin lotes que coincidan con tu búsqueda")
        self._lote_detail_empty.setProperty("role", "muted")
        self._lote_detail_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lote_detail_empty.setWordWrap(True)
        dc_lay.addWidget(self._lote_detail_empty)

        self._lote_detail_body = QWidget()
        db_lay = QVBoxLayout(self._lote_detail_body)
        db_lay.setContentsMargins(0, 0, 0, 0)
        db_lay.setSpacing(12)

        # Encabezado del lote seleccionado
        det_hdr = QHBoxLayout()
        det_hdr.setSpacing(10)
        det_h_left = QVBoxLayout()
        det_h_left.setSpacing(4)
        det_h_top = QHBoxLayout()
        det_h_top.setSpacing(8)
        self.lbl_det_codigo = QLabel("ENV-26-0001")
        self.lbl_det_codigo.setProperty("role", "sectionTitle")
        det_h_top.addWidget(self.lbl_det_codigo)
        self.lbl_det_count = QLabel("0 informes")
        self.lbl_det_count.setProperty("role", "chip")
        det_h_top.addWidget(self.lbl_det_count)
        det_h_top.addStretch()
        det_h_left.addLayout(det_h_top)

        self.lbl_det_reenvios = QLabel("")
        self.lbl_det_reenvios.setProperty("role", "muted")
        self.lbl_det_reenvios.setVisible(False)
        det_h_left.addWidget(self.lbl_det_reenvios)
        det_hdr.addLayout(det_h_left, 1)

        self.btn_det_reenviar_lote = QPushButton("Reenviar Lote")
        self.btn_det_reenviar_lote.setProperty("variant", "primary")
        self.btn_det_reenviar_lote.setCursor(Qt.CursorShape.PointingHandCursor)
        _apply_primary_action_btn_style(self.btn_det_reenviar_lote, height=34, min_width=130)
        self.btn_det_reenviar_lote.clicked.connect(self._on_click_reenviar_lote_actual)
        det_hdr.addWidget(self.btn_det_reenviar_lote, 0, Qt.AlignmentFlag.AlignTop)
        db_lay.addLayout(det_hdr)

        self._lote_sep1 = QFrame()
        self._lote_sep1.setFrameShape(QFrame.Shape.HLine)
        self._lote_sep1.setFixedHeight(1)
        db_lay.addWidget(self._lote_sep1)

        # Metadatos del envío en grid limpio
        meta_grid = QGridLayout()
        meta_grid.setContentsMargins(0, 0, 0, 0)
        meta_grid.setHorizontalSpacing(14)
        meta_grid.setVerticalSpacing(8)

        lbl_k_cli = QLabel("CLIENTE")
        lbl_k_cli.setProperty("role", "metaKey")
        self.lbl_det_cliente = QLabel("—")
        self.lbl_det_cliente.setWordWrap(True)
        meta_grid.addWidget(lbl_k_cli, 0, 0, 1, 2)
        meta_grid.addWidget(self.lbl_det_cliente, 1, 0, 1, 2)

        lbl_k_fecha = QLabel("FECHA Y HORA")
        lbl_k_fecha.setProperty("role", "metaKey")
        lbl_k_actor = QLabel("ENVIADO POR")
        lbl_k_actor.setProperty("role", "metaKey")
        self.lbl_det_fecha = QLabel("—")
        self.lbl_det_actor = QLabel("—")
        meta_grid.addWidget(lbl_k_fecha, 2, 0)
        meta_grid.addWidget(lbl_k_actor, 2, 1)
        meta_grid.addWidget(self.lbl_det_fecha, 3, 0)
        meta_grid.addWidget(self.lbl_det_actor, 3, 1)

        para_hdr = QHBoxLayout()
        para_hdr.setContentsMargins(0, 0, 0, 0)
        para_hdr.setSpacing(8)
        lbl_k_para = QLabel("PARA")
        lbl_k_para.setProperty("role", "metaKey")
        para_hdr.addWidget(lbl_k_para)
        para_hdr.addStretch()
        self.btn_det_copiar_para = QPushButton("Copiar")
        self.btn_det_copiar_para.setProperty("variant", "tableBtn")
        _apply_compact_table_btn_style(self.btn_det_copiar_para, height=24)
        self.btn_det_copiar_para.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_det_copiar_para.clicked.connect(self._copiar_para_lote_actual)
        para_hdr.addWidget(self.btn_det_copiar_para)
        meta_grid.addLayout(para_hdr, 4, 0, 1, 2)

        self.lbl_det_para = QLabel("—")
        self.lbl_det_para.setWordWrap(True)
        self.lbl_det_para.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meta_grid.addWidget(self.lbl_det_para, 5, 0, 1, 2)

        lbl_k_cc = QLabel("COPIA (CC)")
        lbl_k_cc.setProperty("role", "metaKey")
        self.lbl_det_cc = QLabel("—")
        self.lbl_det_cc.setWordWrap(True)
        self.lbl_det_cc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meta_grid.addWidget(lbl_k_cc, 6, 0, 1, 2)
        meta_grid.addWidget(self.lbl_det_cc, 7, 0, 1, 2)

        lbl_k_asunto = QLabel("ASUNTO")
        lbl_k_asunto.setProperty("role", "metaKey")
        self.lbl_det_asunto = QLabel("—")
        self.lbl_det_asunto.setWordWrap(True)
        meta_grid.addWidget(lbl_k_asunto, 8, 0, 1, 2)
        meta_grid.addWidget(self.lbl_det_asunto, 9, 0, 1, 2)
        meta_grid.setColumnStretch(0, 1)
        meta_grid.setColumnStretch(1, 1)
        db_lay.addLayout(meta_grid)

        self._lote_sep2 = QFrame()
        self._lote_sep2.setFrameShape(QFrame.Shape.HLine)
        self._lote_sep2.setFixedHeight(1)
        db_lay.addWidget(self._lote_sep2)

        self.lbl_det_infs_title = QLabel("Informes incluidos en este lote (0)")
        self.lbl_det_infs_title.setProperty("role", "subSectionTitle")
        db_lay.addWidget(self.lbl_det_infs_title)

        self._det_infs_container = QWidget()
        self._det_infs_layout = QVBoxLayout(self._det_infs_container)
        self._det_infs_layout.setContentsMargins(0, 0, 0, 0)
        self._det_infs_layout.setSpacing(6)
        db_lay.addWidget(self._det_infs_container)
        db_lay.addStretch()

        self._lote_detail_body.setVisible(False)
        dc_lay.addWidget(self._lote_detail_body)
        dc_lay.addStretch()

        self._lote_detail_scroll.setWidget(self._lote_detail_content)
        dc_outer.addWidget(self._lote_detail_scroll, 1)

        self._lotes_splitter.addWidget(self._lote_detail_card)
        self._lotes_splitter.setStretchFactor(0, 58)
        self._lotes_splitter.setStretchFactor(1, 42)
        self._lotes_splitter.setSizes([720, 520])
        lws_lay.addWidget(self._lotes_splitter, 1)

        self._bandeja_table_stack.addWidget(self._lotes_workspace)
        self._bandeja_table_stack.setCurrentWidget(self.tbl_bandeja)

        tl.addWidget(self._bandeja_table_stack, 1)

        # Footer paginación
        pbar = QWidget()
        pbar.setProperty("tableHeaderBar", True)
        pl = QHBoxLayout(pbar)
        pl.setContentsMargins(16, 8, 16, 8)
        pl.setSpacing(10)
        self.lbl_page_summary = QLabel("Mostrando 0 de 0 informes")
        self.lbl_page_summary.setProperty("role", "muted")
        pl.addWidget(self.lbl_page_summary)
        pl.addStretch()
        self.btn_page_prev = QPushButton("← Anterior")
        self.btn_page_prev.setProperty("variant", "tableBtn")
        self.btn_page_prev.setFixedHeight(28)
        self.btn_page_prev.clicked.connect(self._on_prev_page)
        pl.addWidget(self.btn_page_prev)
        self.lbl_page_info = QLabel("Página 1 de 1")
        self.lbl_page_info.setProperty("role", "subSectionTitle")
        pl.addWidget(self.lbl_page_info)
        self.btn_page_next = QPushButton("Siguiente →")
        self.btn_page_next.setProperty("variant", "tableBtn")
        self.btn_page_next.setFixedHeight(28)
        self.btn_page_next.clicked.connect(self._on_next_page)
        pl.addWidget(self.btn_page_next)
        tl.addWidget(pbar)

        lay.addWidget(tcard, 1)
        return page

    def _build_workspace_view(self) -> QWidget:
        from ui.responsive import make_vertical_scroll

        page = QWidget()
        page.setProperty("canvas", True)
        lay = QVBoxLayout(page)
        self._ws_lay = lay
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        # Top Bar contextual
        topbar = QFrame()
        topbar.setProperty("card", True)
        tb = QHBoxLayout(topbar)
        self._ws_topbar_lay = tb
        tb.setContentsMargins(12, 8, 12, 8)
        tb.setSpacing(8)

        self.btn_volver = QPushButton("← Volver a Bandeja")
        self.btn_volver.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_volver.clicked.connect(self._volver_a_bandeja)
        tb.addWidget(self.btn_volver)

        self.lbl_ws_title = QLabel("Nuevo Informe")
        self.lbl_ws_title.setProperty("role", "sectionTitle")
        tb.addWidget(self.lbl_ws_title)

        self.lbl_ws_estado = QLabel("● Borrador")
        self.lbl_ws_estado.setProperty("role", "chip")
        tb.addWidget(self.lbl_ws_estado)

        # Switch rápido de vista del workspace (útil en COMPACT 1280x720 / 1366x768)
        ws_seg = QFrame()
        ws_seg.setProperty("segmented", True)
        ws_seg_l = QHBoxLayout(ws_seg)
        ws_seg_l.setContentsMargins(2, 2, 2, 2)
        ws_seg_l.setSpacing(2)
        self._ws_view_mode = "split"
        self._grp_ws_view = QButtonGroup(self)
        self._grp_ws_view.setExclusive(True)
        self._ws_view_btns: Dict[str, QPushButton] = {}
        for lbl_v, mode_v in (("Dividido", "split"), ("Solo Formulario", "form"), ("Solo Preview PDF", "pdf")):
            bv = QPushButton(lbl_v)
            bv.setProperty("segmentBtn", True)
            bv.setCheckable(True)
            bv.setChecked(mode_v == "split")
            bv.setFixedHeight(26)
            bv.setCursor(Qt.CursorShape.PointingHandCursor)
            bv.clicked.connect(lambda _c, m=mode_v: self._set_ws_view_mode(m))
            self._grp_ws_view.addButton(bv)
            self._ws_view_btns[mode_v] = bv
            ws_seg_l.addWidget(bv)
        tb.addWidget(ws_seg)

        tb.addStretch()

        self.lbl_tecnico_notice = QLabel("En revisión — solo Admin, Recepción o Logística pueden aprobar")
        self.lbl_tecnico_notice.setProperty("role", "muted")
        self.lbl_tecnico_notice.setVisible(False)
        tb.addWidget(self.lbl_tecnico_notice)

        self.btn_guardar_borrador = QPushButton("Guardar Borrador")
        self.btn_guardar_borrador.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_guardar_borrador.clicked.connect(lambda: self._guardar_informe(enviar_a_revision=False))
        tb.addWidget(self.btn_guardar_borrador)

        self.btn_enviar_revision = QPushButton("Guardar y Enviar a Revisión")
        self.btn_enviar_revision.setProperty("variant", "primary")
        self.btn_enviar_revision.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enviar_revision.clicked.connect(lambda: self._guardar_informe(enviar_a_revision=True))
        tb.addWidget(self.btn_enviar_revision)

        self.btn_devolver_correccion = QPushButton("Devolver a Corrección")
        self.btn_devolver_correccion.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_devolver_correccion.clicked.connect(self._devolver_a_correccion)
        tb.addWidget(self.btn_devolver_correccion)

        self.btn_revisar_firmar = QPushButton("Aprobar y Firmar PDF")
        self.btn_revisar_firmar.setProperty("variant", "primary")
        self.btn_revisar_firmar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_revisar_firmar.clicked.connect(self._aprobar_y_firmar)
        tb.addWidget(self.btn_revisar_firmar)

        self.btn_abrir_pdf = QPushButton("Abrir PDF")
        self.btn_abrir_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_abrir_pdf.clicked.connect(self._abrir_pdf_externo)
        tb.addWidget(self.btn_abrir_pdf)

        self.btn_descargar_pdf = QPushButton("Descargar PDF Aprobado")
        self.btn_descargar_pdf.setProperty("variant", "primary")
        self.btn_descargar_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_descargar_pdf.clicked.connect(self._descargar_pdf_aprobado)
        tb.addWidget(self.btn_descargar_pdf)

        self.btn_enviar_correo_ws = QPushButton("Enviar por Correo")
        self.btn_enviar_correo_ws.setProperty("variant", "primary")
        self.btn_enviar_correo_ws.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enviar_correo_ws.setVisible(False)
        self.btn_enviar_correo_ws.clicked.connect(self._abrir_modal_envio_correo_actual)
        tb.addWidget(self.btn_enviar_correo_ws)

        self.btn_reabrir_admin = QPushButton("Reabrir a Corrección")
        self.btn_reabrir_admin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reabrir_admin.clicked.connect(self._devolver_a_correccion)
        tb.addWidget(self.btn_reabrir_admin)

        lay.addWidget(topbar)

        # Banner discreto de nota de corrección (solo cuando existe)
        self.frm_nota_correccion = QFrame()
        self.frm_nota_correccion.setProperty("subCard", True)
        nl = QHBoxLayout(self.frm_nota_correccion)
        nl.setContentsMargins(12, 6, 12, 6)
        self.lbl_nota_correccion = QLabel("")
        self.lbl_nota_correccion.setProperty("role", "errorText")
        self.lbl_nota_correccion.setWordWrap(True)
        nl.addWidget(self.lbl_nota_correccion, 1)
        self.frm_nota_correccion.setVisible(False)
        lay.addWidget(self.frm_nota_correccion)

        # Workspace Split: 52% Izq Editor (3 subtabs, sin scroll anidado) / 48% Der Vista Previa PDF
        self.ws_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.ws_splitter.setChildrenCollapsible(False)

        self.editor_tabs = QTabWidget()
        self._equipo_scroll_inner = self._build_subtab_equipo()
        self._patrones_scroll_inner = self._build_subtab_patrones()
        self._pruebas_scroll_inner = self._build_subtab_pruebas()
        self.editor_tabs.addTab(make_vertical_scroll(self._equipo_scroll_inner), "1. Equipo y NOM-010")
        self.editor_tabs.addTab(make_vertical_scroll(self._patrones_scroll_inner), "2. Patrones y Trazabilidad")
        self.editor_tabs.addTab(make_vertical_scroll(self._pruebas_scroll_inner), "3. Pruebas (Antes vs. Después)")

        self.preview_panel = self._build_preview_panel()

        self.ws_splitter.addWidget(self.editor_tabs)
        self.ws_splitter.addWidget(self.preview_panel)
        self.ws_splitter.setStretchFactor(0, 52)
        self.ws_splitter.setStretchFactor(1, 48)
        self.ws_splitter.setSizes([660, 610])
        lay.addWidget(self.ws_splitter, 1)

        return page

    def _build_subtab_equipo(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)

        def _lbl(t: str) -> QLabel:
            lb = QLabel(t)
            lb.setProperty("role", "fieldLabel")
            return lb

        self.ed_cliente = QLineEdit()
        self.ed_direccion = QLineEdit()
        self.ed_folio_os = QLineEdit()
        self.ed_folio_os.setReadOnly(True)
        self.ed_fecha = QLineEdit()
        self.ed_prox_servicio = QLineEdit()
        self.ed_prox_servicio.setPlaceholderText("YYYY-MM-DD (opcional)")

        prox_row = QHBoxLayout()
        prox_row.setSpacing(4)
        prox_row.addWidget(self.ed_prox_servicio, 1)
        for tag, m_cnt in (("+1m", 1), ("+3m", 3), ("+6m", 6), ("+1a", 12)):
            cb = QPushButton(tag)
            cb.setProperty("variant", "chip")
            cb.setFixedHeight(26)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.clicked.connect(lambda _c, m=m_cnt: self._aplicar_chip_prox_servicio(m))
            prox_row.addWidget(cb)

        self.ed_marca = QLineEdit()
        self.ed_modelo = QLineEdit()
        self.ed_serie = QLineEdit()
        self.ed_id_eq = QLineEdit()
        self.ed_ubicacion = QLineEdit()
        self.ed_tipo = QLineEdit()

        self.ed_cap = QLineEdit()
        self.ed_div_e = QLineEdit()
        self.cmb_unidad = QComboBox()
        self.cmb_unidad.addItems(["kg", "g", "lb", "t"])
        self.cmb_clase = QComboBox()
        self.cmb_clase.addItem("Automática (NOM-010)", None)
        self.cmb_clase.addItem("Especial (I)", "I")
        self.cmb_clase.addItem("Fina (II)", "II")
        self.cmb_clase.addItem("Media (III)", "III")
        self.cmb_clase.addItem("Ordinaria (IIII)", "IIII")

        for ed in (
            self.ed_cliente, self.ed_direccion, self.ed_fecha, self.ed_prox_servicio,
            self.ed_marca, self.ed_modelo, self.ed_serie, self.ed_id_eq,
            self.ed_ubicacion, self.ed_tipo,
        ):
            ed.textChanged.connect(self._schedule_preview_refresh)

        for ed in (self.ed_cap, self.ed_div_e):
            ed.textChanged.connect(self._recalcular_nom010_en_vivo)
        self.cmb_unidad.currentIndexChanged.connect(self._recalcular_nom010_en_vivo)
        self.cmb_clase.currentIndexChanged.connect(self._recalcular_nom010_en_vivo)

        grid.addWidget(_lbl("Cliente / Razón Social"), 0, 0)
        grid.addWidget(self.ed_cliente, 1, 0)
        grid.addWidget(_lbl("Folio OS"), 0, 1)
        grid.addWidget(self.ed_folio_os, 1, 1)

        grid.addWidget(_lbl("Planta / Dirección"), 2, 0)
        grid.addWidget(self.ed_direccion, 3, 0)
        grid.addWidget(_lbl("Fecha Servicio"), 2, 1)
        grid.addWidget(self.ed_fecha, 3, 1)

        grid.addWidget(_lbl("Marca"), 4, 0)
        grid.addWidget(self.ed_marca, 5, 0)
        grid.addWidget(_lbl("Próximo Servicio"), 4, 1)
        grid.addLayout(prox_row, 5, 1)

        grid.addWidget(_lbl("Modelo"), 6, 0)
        grid.addWidget(self.ed_modelo, 7, 0)
        grid.addWidget(_lbl("No. de Serie"), 6, 1)
        grid.addWidget(self.ed_serie, 7, 1)

        grid.addWidget(_lbl("ID / Tag"), 8, 0)
        grid.addWidget(self.ed_id_eq, 9, 0)
        grid.addWidget(_lbl("Ubicación"), 8, 1)
        grid.addWidget(self.ed_ubicacion, 9, 1)

        grid.addWidget(_lbl("Tipo de Instrumento"), 10, 0)
        grid.addWidget(self.ed_tipo, 11, 0)

        spec_row = QHBoxLayout()
        spec_row.setSpacing(6)
        spec_row.addWidget(self.ed_cap, 2)
        spec_row.addWidget(self.ed_div_e, 2)
        spec_row.addWidget(self.cmb_unidad, 1)
        grid.addWidget(_lbl("Cap. Máx.  /  División e  /  Unidad"), 10, 1)
        grid.addLayout(spec_row, 11, 1)

        self.w_intervalos = IntervalosBasculaWidget(compact=True)
        self.w_intervalos.changed.connect(self._on_intervalos_changed)
        grid.addWidget(self.w_intervalos, 12, 0, 1, 2)

        grid.addWidget(_lbl("Clase Exactitud NOM-010-SCFI-1994"), 13, 0)
        grid.addWidget(self.cmb_clase, 14, 0)

        self.lbl_nom_resumen = QLabel("Clase — · n = —")
        self.lbl_nom_resumen.setProperty("role", "subSectionTitle")
        grid.addWidget(_lbl("Clasificación y Escalones"), 13, 1)
        grid.addWidget(self.lbl_nom_resumen, 14, 1)

        lay.addLayout(grid)

        self.tbl_emt = QTableWidget(0, 3)
        self.tbl_emt.setHorizontalHeaderLabels(["Rango de Carga", "EMT (± e)", "EMT Equivalente"])
        self.tbl_emt.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_emt.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_emt.verticalHeader().setVisible(False)
        self.tbl_emt.verticalHeader().setDefaultSectionSize(32)
        self.tbl_emt.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tbl_emt.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tbl_emt.setFixedHeight(132)
        eh = self.tbl_emt.horizontalHeader()
        eh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl_emt)
        lay.addStretch(1)
        return w

    def _build_subtab_patrones(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.ed_buscar_patron = QLineEdit()
        self.ed_buscar_patron.setPlaceholderText("Filtrar pesas patrón por certificado, identificador o descripción...")
        self.ed_buscar_patron.textChanged.connect(self._filtrar_lista_patrones)
        top.addWidget(self.ed_buscar_patron, 1)

        self.lbl_patrones_count = QLabel("0 patrones seleccionados")
        self.lbl_patrones_count.setProperty("role", "chip")
        top.addWidget(self.lbl_patrones_count)

        self.btn_limpiar_patrones = QPushButton("Limpiar")
        self.btn_limpiar_patrones.setProperty("variant", "tableBtn")
        self.btn_limpiar_patrones.setFixedHeight(28)
        self.btn_limpiar_patrones.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_limpiar_patrones.setToolTip("Deseleccionar todos los patrones")
        self.btn_limpiar_patrones.clicked.connect(self._limpiar_patrones_seleccionados)
        self.btn_limpiar_patrones.setVisible(False)
        top.addWidget(self.btn_limpiar_patrones)
        lay.addLayout(top)

        self.lbl_patrones_seleccionados = QLabel("")
        self.lbl_patrones_seleccionados.setProperty("role", "muted")
        self.lbl_patrones_seleccionados.setStyleSheet("font-size: 11.5px; background: transparent; border: none;")
        self.lbl_patrones_seleccionados.setWordWrap(True)
        self.lbl_patrones_seleccionados.setVisible(False)
        lay.addWidget(self.lbl_patrones_seleccionados)

        self.scroll_patrones = QScrollArea()
        self.scroll_patrones.setObjectName("patrones_scroll")
        self.scroll_patrones.setWidgetResizable(True)
        self.scroll_patrones.setMinimumHeight(140)
        self.scroll_patrones.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._patrones_container = QWidget()
        self._patrones_container.setObjectName("patrones_scroll_content")
        self._patrones_lay = QVBoxLayout(self._patrones_container)
        self._patrones_lay.setContentsMargins(6, 6, 6, 6)
        self._patrones_lay.setSpacing(6)

        self.lbl_patrones_empty = QLabel("Sin pesas patrón que coincidan con el filtro.")
        self.lbl_patrones_empty.setProperty("role", "muted")
        self.lbl_patrones_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_patrones_empty.setVisible(False)
        self._patrones_lay.addWidget(self.lbl_patrones_empty)
        self._patrones_lay.addStretch(1)

        self.scroll_patrones.setWidget(self._patrones_container)
        lay.addWidget(self.scroll_patrones, 1)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        lb_m = QLabel("Método de Ajuste")
        lb_m.setProperty("role", "fieldLabel")
        lb_n = QLabel("Norma Aplicable")
        lb_n.setProperty("role", "fieldLabel")
        lb_t = QLabel("Nota de Trazabilidad Metrológica")
        lb_t.setProperty("role", "fieldLabel")

        self.ed_metodo = QLineEdit(DEFAULT_METODO_AJUSTE)
        self.ed_norma = QLineEdit(DEFAULT_NORMA_APLICABLE)
        self.ed_trazabilidad = QLineEdit(DEFAULT_TRAZABILIDAD)
        for ed in (self.ed_metodo, self.ed_norma, self.ed_trazabilidad):
            ed.textChanged.connect(self._schedule_preview_refresh)

        form.addWidget(lb_m, 0, 0)
        form.addWidget(lb_n, 0, 1)
        form.addWidget(self.ed_metodo, 1, 0)
        form.addWidget(self.ed_norma, 1, 1)
        form.addWidget(lb_t, 2, 0, 1, 2)
        form.addWidget(self.ed_trazabilidad, 3, 0, 1, 2)
        lay.addLayout(form)
        return w

    def _build_subtab_pruebas(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # Barra segmentada de pruebas + botones +/-
        top = QHBoxLayout()
        seg = QFrame()
        seg.setProperty("segmented", True)
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(3)
        self._grp_pruebas = QButtonGroup(self)
        self._grp_pruebas.setExclusive(True)
        self._btn_tab_exa = QPushButton("Linealidad")
        self._btn_tab_rep = QPushButton("Repetibilidad")
        self._btn_tab_exc = QPushButton("Excentricidad")
        for idx, b in enumerate((self._btn_tab_exa, self._btn_tab_rep, self._btn_tab_exc)):
            b.setProperty("segmentBtn", True)
            b.setCheckable(True)
            b.setChecked(idx == 0)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, i=idx: self._switch_prueba_subtab(i))
            self._grp_pruebas.addButton(b)
            sl.addWidget(b)
        top.addWidget(seg)
        top.addStretch()

        self.btn_add_fila = QPushButton("+ Fila")
        self.btn_add_fila.setProperty("variant", "tableBtn")
        self.btn_add_fila.setFixedHeight(28)
        self.btn_add_fila.clicked.connect(self._agregar_fila_prueba)
        top.addWidget(self.btn_add_fila)

        self.btn_del_fila = QPushButton("- Quitar")
        self.btn_del_fila.setProperty("variant", "tableBtn")
        self.btn_del_fila.setFixedHeight(28)
        self.btn_del_fila.clicked.connect(self._quitar_fila_prueba)
        top.addWidget(self.btn_del_fila)
        lay.addLayout(top)

        self.frm_alerta_division_d = QFrame()
        self.frm_alerta_division_d.setProperty("subCard", True)
        alerta_d_l = QHBoxLayout(self.frm_alerta_division_d)
        alerta_d_l.setContentsMargins(10, 6, 10, 6)
        self.lbl_alerta_division_d = QLabel("")
        self.lbl_alerta_division_d.setProperty("role", "errorText")
        self.lbl_alerta_division_d.setWordWrap(True)
        alerta_d_l.addWidget(self.lbl_alerta_division_d, 1)
        self.frm_alerta_division_d.setVisible(False)
        lay.addWidget(self.frm_alerta_division_d)

        self.lbl_cargas_sugeridas_pruebas = QLabel(
            "Cargas objetivo NOM-010 — Repetibilidad (50% Máx): - · Excentricidad (1/3 Máx): - · Linealidad (100% Máx): -"
        )
        self.lbl_cargas_sugeridas_pruebas.setProperty("role", "muted")
        self.lbl_cargas_sugeridas_pruebas.setWordWrap(True)
        lay.addWidget(self.lbl_cargas_sugeridas_pruebas)

        self.pruebas_stack = QStackedWidget()

        # 0: Linealidad / Exactitud (con opción de Cargas de Sustitución)
        lin_w = QWidget()
        lin_l = QVBoxLayout(lin_w)
        lin_l.setContentsMargins(0, 0, 0, 0)
        lin_l.setSpacing(6)
        lin_hdr = QHBoxLayout()
        self.chk_sustitucion = QCheckBox("Prueba con cargas de sustitución (Agua / Pesas)")
        self.chk_sustitucion.setChecked(False)
        self.chk_sustitucion.stateChanged.connect(self._on_sustitucion_toggled)
        lin_hdr.addWidget(self.chk_sustitucion)
        lin_hdr.addStretch()
        lin_l.addLayout(lin_hdr)

        self.tbl_mediciones = QTableWidget(0, 7)
        self.tbl_mediciones.setHorizontalHeaderLabels([
            "Punto", "Carga", "Ind. Inicial", "Err. Inicial",
            "Ind. Final", "Err. Final", "EMT (±)",
        ])
        self.tbl_mediciones.verticalHeader().setVisible(False)
        self.tbl_mediciones.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_mediciones.itemChanged.connect(self._on_exactitud_cell_changed)
        lin_l.addWidget(self.tbl_mediciones, 1)
        self.pruebas_stack.addWidget(lin_w)

        # 1: Repetibilidad
        self.tbl_repetibilidad = QTableWidget(0, 6)
        self.tbl_repetibilidad.setHorizontalHeaderLabels([
            "Rep.", "Carga", "Ind. Inicial", "Err. Inicial",
            "Ind. Final", "Err. Final",
        ])
        self.tbl_repetibilidad.verticalHeader().setVisible(False)
        self.tbl_repetibilidad.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_repetibilidad.itemChanged.connect(self._on_rep_cell_changed)
        self.pruebas_stack.addWidget(self.tbl_repetibilidad)

        # 2: Excentricidad (con selector de receptor o instrumento No Aplica)
        exc_w = QWidget()
        exc_l = QVBoxLayout(exc_w)
        exc_l.setContentsMargins(0, 0, 0, 0)
        exc_l.setSpacing(6)
        exc_hdr = QHBoxLayout()
        self.chk_aplica_exc = QCheckBox("¿Aplica prueba de excentricidad?")
        self.chk_aplica_exc.setChecked(True)
        self.chk_aplica_exc.stateChanged.connect(self._on_aplica_exc_toggled)
        exc_hdr.addWidget(self.chk_aplica_exc)
        exc_hdr.addStretch()
        exc_l.addLayout(exc_hdr)

        self.frm_forma_exc = QWidget()
        forma_l = QHBoxLayout(self.frm_forma_exc)
        forma_l.setContentsMargins(0, 0, 0, 0)
        forma_l.setSpacing(8)
        lbl_f = QLabel("Tipo de receptor:")
        lbl_f.setProperty("role", "fieldLabel")
        self.cmb_forma_exc = QComboBox()
        self.cmb_forma_exc.addItem("Plataforma Rectangular", "rectangular")
        self.cmb_forma_exc.addItem("Plataforma Circular", "circular")
        self.cmb_forma_exc.addItem("Báscula Camionera", "camionera")
        self.cmb_forma_exc.currentIndexChanged.connect(lambda _i: self._schedule_preview_refresh())
        forma_l.addWidget(lbl_f)
        forma_l.addWidget(self.cmb_forma_exc)
        lbl_ce = QLabel("Carga de prueba:")
        lbl_ce.setProperty("role", "fieldLabel")
        self.ed_carga_exc_uniforme = QLineEdit()
        self.ed_carga_exc_uniforme.setPlaceholderText("Ej. 600")
        self.ed_carga_exc_uniforme.setFixedWidth(105)
        self.ed_carga_exc_uniforme.textChanged.connect(lambda _t: self._sincronizar_max_prima_observaciones())
        self.ed_carga_exc_uniforme.editingFinished.connect(self._on_carga_exc_uniforme_changed)
        forma_l.addWidget(lbl_ce)
        forma_l.addWidget(self.ed_carga_exc_uniforme)
        forma_l.addStretch()
        exc_l.addWidget(self.frm_forma_exc)

        self.frm_no_aplica_exc = QFrame()
        self.frm_no_aplica_exc.setProperty("subCard", True)
        na_l = QVBoxLayout(self.frm_no_aplica_exc)
        na_l.setContentsMargins(10, 8, 10, 8)
        na_l.setSpacing(6)
        na_row = QHBoxLayout()
        na_row.setSpacing(8)
        lbl_m_na = QLabel("Tipo de instrumento (sin excentricidad):")
        lbl_m_na.setProperty("role", "fieldLabel")
        self.cmb_motivo_no_exc = QComboBox()
        self.cmb_motivo_no_exc.addItem("Tolva", "tolva")
        self.cmb_motivo_no_exc.addItem("Tanque", "tanque")
        self.cmb_motivo_no_exc.addItem("Silo", "silo")
        self.cmb_motivo_no_exc.addItem("Grúa / Colgante", "grua")
        self.cmb_motivo_no_exc.addItem("Patín / Transpaleta", "patin")
        self.cmb_motivo_no_exc.addItem("Otro (Sin ícono — especificar)", "otro")
        self.cmb_motivo_no_exc.currentIndexChanged.connect(lambda _i: self._on_motivo_no_exc_changed())
        na_row.addWidget(lbl_m_na)
        na_row.addWidget(self.cmb_motivo_no_exc)
        self.ed_exc_otro_espec = QLineEdit()
        self.ed_exc_otro_espec.setPlaceholderText("Especificar instrumento (ej. Termobalanza) *")
        self.ed_exc_otro_espec.setMinimumWidth(240)
        self.ed_exc_otro_espec.setVisible(False)
        self.ed_exc_otro_espec.textChanged.connect(lambda _t: self._schedule_preview_refresh())
        na_row.addWidget(self.ed_exc_otro_espec, 1)
        na_row.addStretch()
        na_l.addLayout(na_row)
        self.lbl_no_aplica_exc = QLabel("En el PDF se mostrará el gráfico vectorial del instrumento seleccionado indicando que no aplica prueba de excentricidad.")
        self.lbl_no_aplica_exc.setProperty("role", "muted")
        self.lbl_no_aplica_exc.setWordWrap(True)
        na_l.addWidget(self.lbl_no_aplica_exc)
        self.frm_no_aplica_exc.setVisible(False)
        exc_l.addWidget(self.frm_no_aplica_exc)

        self.tbl_excentricidad = QTableWidget(0, 6)
        self.tbl_excentricidad.setHorizontalHeaderLabels([
            "Posición", "Carga", "Ind. Inicial", "Err. Inicial",
            "Ind. Final", "Err. Final",
        ])
        self.tbl_excentricidad.verticalHeader().setVisible(False)
        self.tbl_excentricidad.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_excentricidad.itemChanged.connect(self._on_exc_cell_changed)
        exc_l.addWidget(self.tbl_excentricidad, 1)
        self.pruebas_stack.addWidget(exc_w)

        lay.addWidget(self.pruebas_stack, 1)

        self.lbl_emt_ref = QLabel("Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994")
        self.lbl_emt_ref.setProperty("role", "muted")
        lay.addWidget(self.lbl_emt_ref)

        obs_hdr = QHBoxLayout()
        obs_hdr.setSpacing(8)
        lb_obs = QLabel("Observaciones Técnicas y Conclusiones")
        lb_obs.setProperty("role", "fieldLabel")
        obs_hdr.addWidget(lb_obs)
        obs_hdr.addStretch()

        self.lbl_nota_max_prima = QLabel("")
        self.lbl_nota_max_prima.setProperty("role", "muted")
        self.lbl_nota_max_prima.setVisible(False)
        obs_hdr.addWidget(self.lbl_nota_max_prima)

        self.btn_regen_max_prima = QPushButton("Regenerar nota Max'")
        self.btn_regen_max_prima.setProperty("variant", "tableBtn")
        self.btn_regen_max_prima.setFixedHeight(24)
        self.btn_regen_max_prima.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_regen_max_prima.clicked.connect(lambda: self._sincronizar_max_prima_observaciones(force=True))
        self.btn_regen_max_prima.setVisible(False)
        obs_hdr.addWidget(self.btn_regen_max_prima)
        lay.addLayout(obs_hdr)

        self.ed_observaciones = QTextEdit()
        self.ed_observaciones.setFixedHeight(78)
        self.ed_observaciones.textChanged.connect(self._on_observaciones_text_changed)
        lay.addWidget(self.ed_observaciones)
        return w

    def _build_preview_panel(self) -> QFrame:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        lbl = QLabel("Vista Previa PDF (2 hojas)")
        lbl.setProperty("role", "subSectionTitle")
        bar.addWidget(lbl)
        bar.addStretch()

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setProperty("variant", "tableBtn")
        self.btn_zoom_out.setFixedSize(28, 26)
        self.btn_zoom_out.clicked.connect(lambda: self._cambiar_zoom(-0.2))
        bar.addWidget(self.btn_zoom_out)

        self.btn_zoom_100 = QPushButton("100%")
        self.btn_zoom_100.setProperty("variant", "tableBtn")
        self.btn_zoom_100.setFixedHeight(26)
        self.btn_zoom_100.clicked.connect(self._zoom_100)
        bar.addWidget(self.btn_zoom_100)

        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setProperty("variant", "tableBtn")
        self.btn_zoom_in.setFixedSize(28, 26)
        self.btn_zoom_in.clicked.connect(lambda: self._cambiar_zoom(0.2))
        bar.addWidget(self.btn_zoom_in)

        self.btn_zoom_fit = QPushButton("Ajustar ancho")
        self.btn_zoom_fit.setProperty("variant", "tableBtn")
        self.btn_zoom_fit.setFixedHeight(26)
        self.btn_zoom_fit.clicked.connect(self._zoom_ajustar_ancho)
        bar.addWidget(self.btn_zoom_fit)

        self.btn_refresh_preview = QPushButton("Actualizar Preview")
        self.btn_refresh_preview.setProperty("variant", "tableBtn")
        self.btn_refresh_preview.setFixedHeight(26)
        self.btn_refresh_preview.clicked.connect(self._trigger_preview_now)
        bar.addWidget(self.btn_refresh_preview)

        self.btn_preview_ext = QPushButton("Visor externo")
        self.btn_preview_ext.setProperty("variant", "tableBtn")
        self.btn_preview_ext.setFixedHeight(26)
        self.btn_preview_ext.clicked.connect(self._abrir_pdf_externo)
        bar.addWidget(self.btn_preview_ext)
        lay.addLayout(bar)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.preview_scroll.viewport().installEventFilter(self)
        self.preview_scroll.setToolTip("Usa Ctrl + Rueda del ratón o los botones +/- para hacer zoom.")

        self.preview_canvas = QWidget()
        self.preview_canvas.setObjectName("pdf_preview_canvas")
        p_lay = QVBoxLayout(self.preview_canvas)
        p_lay.setContentsMargins(12, 12, 12, 16)
        p_lay.setSpacing(14)
        p_lay.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self.lbl_preview_status = QLabel("Generando vista previa de 2 hojas...")
        self.lbl_preview_status.setProperty("role", "muted")
        self.lbl_preview_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p_lay.addWidget(self.lbl_preview_status)

        self.lbl_page_1 = QLabel()
        self.lbl_page_1.setObjectName("pdf_page_sheet")
        self.lbl_page_1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_page_2 = QLabel()
        self.lbl_page_2.setObjectName("pdf_page_sheet")
        self.lbl_page_2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p_lay.addWidget(self.lbl_page_1, 0, Qt.AlignmentFlag.AlignHCenter)
        p_lay.addWidget(self.lbl_page_2, 0, Qt.AlignmentFlag.AlignHCenter)

        self.preview_scroll.setWidget(self.preview_canvas)
        lay.addWidget(self.preview_scroll, 1)
        return card

    def _apply_theme(self) -> None:
        is_dark = PALETTE["canvas"] == "#121214"
        canvas_bg = "#0E0E10" if is_dark else "#EAEAEF"
        sheet_border = "#38383A" if is_dark else "#D2D2D7"
        detail_bg = PALETTE["surface"]
        detail_bd = "#2C2C2E" if is_dark else "#E5E5EA"
        if hasattr(self, "preview_canvas"):
            self.preview_canvas.setStyleSheet(f"QWidget#pdf_preview_canvas {{ background-color: {canvas_bg}; }}")
        for pg in (getattr(self, "lbl_page_1", None), getattr(self, "lbl_page_2", None)):
            if pg is not None:
                pg.setStyleSheet(f"QLabel#pdf_page_sheet {{ border: 1px solid {sheet_border}; background-color: transparent; }}")
        if hasattr(self, "_lote_detail_card"):
            self._lote_detail_card.setStyleSheet(
                f"QFrame#lote_detail_card {{ background-color: {detail_bg}; border: 1px solid {detail_bd}; border-radius: 12px; }}"
                f"QWidget#lote_detail_scroll_body {{ background-color: transparent; }}"
                f"QLabel[role='metaKey'] {{ color: {PALETTE['text_secondary']}; font-size: 10.5px; font-weight: 700; letter-spacing: 0.4px; }}"
                f"QLabel[role='sectionTitle'] {{ color: {PALETTE['text_primary']}; font-size: 17px; font-weight: 700; }}"
                f"QLabel[role='subSectionTitle'] {{ color: {PALETTE['text_primary']}; font-size: 13px; font-weight: 700; }}"
                f"QLabel[role='chip'] {{ background-color: {'#252529' if is_dark else '#F2F2F7'}; color: {PALETTE['text_primary']}; border: 1px solid {detail_bd}; border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600; }}"
            )
        for sep in (getattr(self, "_lote_sep1", None), getattr(self, "_lote_sep2", None)):
            if sep is not None:
                sep.setStyleSheet(f"background-color: {detail_bd}; border: none;")
        if hasattr(self, "btn_det_reenviar_lote"):
            _apply_primary_action_btn_style(self.btn_det_reenviar_lote, height=34, min_width=130)
        if hasattr(self, "btn_enviar_correo_masivo"):
            _apply_primary_action_btn_style(self.btn_enviar_correo_masivo, height=32)
        if hasattr(self, "btn_limpiar_sel_envio"):
            _apply_compact_table_btn_style(self.btn_limpiar_sel_envio, height=30)
        if hasattr(self, "btn_det_copiar_para"):
            _apply_compact_table_btn_style(self.btn_det_copiar_para, height=24)
        if hasattr(self, "btn_consecutivo"):
            self.btn_consecutivo.setVisible(es_admin_informes(self._session_rol_efectivo()))
        if hasattr(self, "_informes") and self._stack.currentWidget() == self._page_bandeja:
            self._render_bandeja()
        elif hasattr(self, "_current_data") and self._current_data:
            self._validar_todas_lecturas_d()
            self._sync_action_buttons_by_state_and_role()

    def _session_rol_efectivo(self) -> str:
        roles = getattr(session, "_roles", None) or []
        rol = str(getattr(session, "role", "") or getattr(session, "rol", "") or "").strip()
        if not rol and roles:
            rol = str(roles[0] or "").strip()
        return rol

    def _sync_bandeja_columns_for_role(self, force: bool = False) -> None:
        if not hasattr(self, "tbl_bandeja"):
            return
        is_admin = es_admin_informes(self._session_rol_efectivo())
        if not force and is_admin == self._bandeja_has_checkbox_col:
            return
        self._bandeja_has_checkbox_col = is_admin
        if not is_admin:
            self._seleccionados_envio.clear()
            if hasattr(self, "_bar_envio_masivo"):
                self._bar_envio_masivo.setVisible(False)
        if is_admin:
            self.tbl_bandeja.setColumnCount(9)
            self.tbl_bandeja.setHorizontalHeaderLabels([
                "", "Informe", "Folio OS", "Cliente", "Equipo / Serie", "Técnico", "Fecha", "Estado", "Acciones",
            ])
            bh = self.tbl_bandeja.horizontalHeader()
            bh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(0, 40)
            bh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(1, 95)
            bh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(2, 105)
            bh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            bh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
            bh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(5, 130)
            bh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(6, 98)
            bh.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(7, 185)
            bh.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(8, 148)
        else:
            self.tbl_bandeja.setColumnCount(8)
            self.tbl_bandeja.setHorizontalHeaderLabels([
                "Informe", "Folio OS", "Cliente", "Equipo / Serie", "Técnico", "Fecha", "Estado", "Acciones",
            ])
            bh = self.tbl_bandeja.horizontalHeader()
            bh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(0, 95)
            bh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(1, 105)
            bh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
            bh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            bh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(4, 135)
            bh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(5, 98)
            bh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(6, 165)
            bh.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
            self.tbl_bandeja.setColumnWidth(7, 156)
        if hasattr(self, "_bandeja_header"):
            self._bandeja_header.set_checkbox_enabled(is_admin)

    def _sync_bandeja_role_defaults(self) -> None:
        self._sync_bandeja_columns_for_role()
        rol = self._session_rol_efectivo()
        es_revisor = (not rol) or puede_revisar_informe(rol)
        col_off = 1 if self._bandeja_has_checkbox_col else 0
        if hasattr(self, "btn_consecutivo"):
            self.btn_consecutivo.setVisible(es_admin_informes(rol))
        if hasattr(self, "cmb_filtro_tecnico"):
            self.cmb_filtro_tecnico.setVisible(es_revisor)
        if hasattr(self, "tbl_bandeja"):
            self.tbl_bandeja.setColumnHidden(4 + col_off, not es_revisor)
        if not self._user_override_tab and hasattr(self, "_seg_buttons"):
            target = "TODOS" if es_revisor else ESTADO_SIN_INFORME
            self._filtro_estado_tab = target
            b = self._seg_buttons.get(target)
            if b is not None:
                b.setChecked(True)

    def _abrir_modal_consecutivo(self) -> None:
        rol = self._session_rol_efectivo()
        if not es_admin_informes(rol):
            QMessageBox.warning(self, "Acceso restringido", "Solo el rol Administrador puede configurar el consecutivo.")
            return
        actor = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "Admin")
        es_ent = self.chk_ent_bandeja.isChecked() if hasattr(self, "chk_ent_bandeja") else False
        dlg = ConsecutivoConfigDialog(
            self._repo,
            actualizado_por=actor,
            rol_usuario=rol,
            es_entrenamiento=es_ent,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and isinstance(dlg.resultado, dict):
            sig = str(dlg.resultado.get("siguiente_folio") or "P2935")
            if hasattr(self, "btn_consecutivo"):
                self.btn_consecutivo.setText(f"Consecutivo: {sig}")
            show_toast(self, f"Consecutivo actualizado a {sig}.", level="success")

    # =========================================================================
    # Bandeja (Vista 0) — Carga asíncrona y paginación <= 35 filas
    # =========================================================================
    def on_tab_activated(self) -> None:
        if self._swr.is_stale():
            self.recargar_todo()

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._informes = []
        self._lotes_enviados = []

    def recargar_todo(self) -> None:
        self._swr.invalidate()
        self._list_seq += 1
        if hasattr(self, "lbl_bandeja_status"):
            self.lbl_bandeja_status.setText("Actualizando...")
        rol = self._session_rol_efectivo() or "admin"
        uid_tec = getattr(session, "id_tecnico", None) or getattr(session, "user_id", None)
        u_nombre = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "")
        inc_ent = self.chk_ent_bandeja.isChecked() if hasattr(self, "chk_ent_bandeja") else False
        QThreadPool.globalInstance().start(
            _ListWorker(
                self._list_seq,
                self._repo,
                self._bridge,
                rol=rol,
                user_tecnico_id=uid_tec,
                user_nombre=u_nombre,
                incluir_entrenamiento=inc_ent,
            )
        )
        if es_admin_informes(rol) or puede_revisar_informe(rol):
            self._lotes_seq += 1
            QThreadPool.globalInstance().start(_LotesEnvioWorker(self._lotes_seq, self._repo, self._bridge))

    def _on_lotes_done(self, seq: int, data: dict) -> None:
        if seq != self._lotes_seq or not isinstance(data, dict):
            return
        self._lotes_enviados = list(data.get("items") or [])
        if data.get("correo_recepcion"):
            self._correo_recepcion = str(data["correo_recepcion"]).strip()
        self._render_bandeja()

    def _on_lotes_err(self, seq: int, msg: str) -> None:
        if seq != self._lotes_seq:
            return
        logger.debug("Error cargando lotes enviados: %s", msg)

    def _on_list_done(self, seq: int, informes: list, patrones: list, cfg_cons: Optional[dict] = None) -> None:
        if seq != self._list_seq:
            return
        self._patrones_cat = patrones or []
        self._informes = informes or []
        self._swr.mark_fresh()
        if isinstance(cfg_cons, dict) and hasattr(self, "btn_consecutivo"):
            sig = str(cfg_cons.get("siguiente_folio") or "").strip()
            if sig:
                self.btn_consecutivo.setText(f"Consecutivo: {sig}")
        self._sync_bandeja_role_defaults()
        self._poblar_combo_tecnicos_bandeja()
        if hasattr(self, "lbl_bandeja_status"):
            self.lbl_bandeja_status.setText(f"{len(self._informes)} registros")
        self._poblar_checklist_patrones()
        self._render_bandeja()

    def _poblar_combo_tecnicos_bandeja(self) -> None:
        if not hasattr(self, "cmb_filtro_tecnico"):
            return
        prev = self.cmb_filtro_tecnico.currentData() or ""
        tecs = sorted(
            {str(r.get("tecnico_nombre") or "").strip() for r in self._informes if str(r.get("tecnico_nombre") or "").strip()},
            key=lambda x: normalizar_nombre_tecnico(x),
        )
        self.cmb_filtro_tecnico.blockSignals(True)
        try:
            self.cmb_filtro_tecnico.clear()
            self.cmb_filtro_tecnico.addItem("Todos los técnicos", "")
            for t in tecs:
                self.cmb_filtro_tecnico.addItem(t, t)
            idx = self.cmb_filtro_tecnico.findData(prev)
            self.cmb_filtro_tecnico.setCurrentIndex(idx if idx >= 0 else 0)
            self._filtro_tecnico_nombre = self.cmb_filtro_tecnico.currentData() or ""
        finally:
            self.cmb_filtro_tecnico.blockSignals(False)

    def _on_tecnico_filtro_changed(self, _idx: int = 0) -> None:
        self._filtro_tecnico_nombre = self.cmb_filtro_tecnico.currentData() or ""
        self._current_page = 1
        self._render_bandeja()

    def _on_list_err(self, seq: int, msg: str) -> None:
        if seq != self._list_seq:
            return
        if hasattr(self, "lbl_bandeja_status"):
            self.lbl_bandeja_status.setText(f"Error: {msg}")

    def _set_filtro_estado(self, estado_key: str, manual: bool = False) -> None:
        if manual:
            self._user_override_tab = True
        self._filtro_estado_tab = estado_key
        self._current_page = 1
        self._render_bandeja()

    def _on_search_text_changed(self, _txt: str = "") -> None:
        self._current_page = 1
        self._search_timer.start()

    def _on_debounced_search(self) -> None:
        self._current_page = 1
        self._render_bandeja()

    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self._render_bandeja()

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self._render_bandeja()

    def _render_bandeja(self) -> None:
        rol = self._session_rol_efectivo()
        es_revisor = (not rol) or puede_revisar_informe(rol)
        uid_tec = getattr(session, "id_tecnico", None) or getattr(session, "user_id", None)
        u_nombre = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "")
        inc_ent = self.chk_ent_bandeja.isChecked() if hasattr(self, "chk_ent_bandeja") else False

        q = self.ed_buscar.text().strip().lower()
        tf_norm = normalizar_nombre_tecnico(self._filtro_tecnico_nombre)

        base_filtrados: List[Dict[str, Any]] = []
        for r in self._informes:
            fol_up = str(r.get("folio_os") or "").strip().upper()
            num_up = str(r.get("numero_informe") or "").strip().upper()
            es_ent = bool(r.get("es_entrenamiento")) or fol_up.startswith("ENT-") or num_up.startswith("ENT-")
            if not inc_ent and es_ent:
                continue
            if not es_revisor and not coincide_tecnico_usuario(r.get("tecnico_id"), r.get("tecnico_nombre"), uid_tec, u_nombre):
                continue
            if es_revisor and tf_norm and normalizar_nombre_tecnico(r.get("tecnico_nombre")) != tf_norm:
                continue
            if q and not any(
                q in str(r.get(k) or "").lower()
                for k in ("numero_informe", "folio_os", "cliente_nombre", "tecnico_nombre", "numero_serie", "marca", "modelo")
            ):
                continue
            base_filtrados.append(r)

        cnt_sin = sum(1 for r in base_filtrados if normalizar_estado_informe(r.get("estado")) == ESTADO_SIN_INFORME)
        cnt_borr = sum(1 for r in base_filtrados if normalizar_estado_informe(r.get("estado")) == ESTADO_BORRADOR)
        cnt_rev = sum(1 for r in base_filtrados if normalizar_estado_informe(r.get("estado")) == ESTADO_PENDIENTE_REVISION)
        cnt_apr_pend = sum(
            1 for r in base_filtrados
            if normalizar_estado_informe(r.get("estado")) == ESTADO_APROBADO
            and not es_informe_enviado_por_correo(r)
        )
        cnt_lotes = len(self._lotes_enviados)
        if hasattr(self, "_seg_buttons"):
            if ESTADO_SIN_INFORME in self._seg_buttons:
                self._seg_buttons[ESTADO_SIN_INFORME].setText(f"Pendientes de Informe ({cnt_sin})")
            if ESTADO_BORRADOR in self._seg_buttons:
                self._seg_buttons[ESTADO_BORRADOR].setText(f"Borrador ({cnt_borr})" if cnt_borr else "Borrador")
            if ESTADO_PENDIENTE_REVISION in self._seg_buttons:
                self._seg_buttons[ESTADO_PENDIENTE_REVISION].setText(f"En Revisión ({cnt_rev})" if cnt_rev else "En Revisión")
            if ESTADO_APROBADO in self._seg_buttons:
                self._seg_buttons[ESTADO_APROBADO].setText(f"Aprobados ({cnt_apr_pend})" if cnt_apr_pend else "Aprobados")
            if ESTADO_APROBADOS_Y_ENVIADOS in self._seg_buttons:
                self._seg_buttons[ESTADO_APROBADOS_Y_ENVIADOS].setText(
                    f"Aprobados y Enviados ({cnt_lotes})" if cnt_lotes else "Aprobados y Enviados"
                )
                self._seg_buttons[ESTADO_APROBADOS_Y_ENVIADOS].setVisible(es_revisor)

        if self._filtro_estado_tab == ESTADO_APROBADOS_Y_ENVIADOS:
            self._render_lotes_bandeja(q)
            return

        if hasattr(self, "_bandeja_table_stack") and hasattr(self, "tbl_bandeja"):
            self._bandeja_table_stack.setCurrentWidget(self.tbl_bandeja)
        if hasattr(self, "ed_buscar"):
            self.ed_buscar.setPlaceholderText("Buscar por No. Informe, folio OS, cliente o serie...")

        if self._filtro_estado_tab == "TODOS":
            filtrados = list(base_filtrados)
        elif self._filtro_estado_tab == ESTADO_APROBADO:
            filtrados = [
                r for r in base_filtrados
                if normalizar_estado_informe(r.get("estado")) == ESTADO_APROBADO
                and not es_informe_enviado_por_correo(r)
            ]
        else:
            filtrados = [
                r for r in base_filtrados
                if normalizar_estado_informe(r.get("estado")) == self._filtro_estado_tab
            ]

        total = len(filtrados)
        if hasattr(self, "lbl_bandeja_status"):
            self.lbl_bandeja_status.setText(f"{total} registro{'s' if total != 1 else ''}")
        self._total_pages = max(1, (total + self._PAGE_SIZE - 1) // self._PAGE_SIZE)
        self._current_page = max(1, min(self._current_page, self._total_pages))
        start = (self._current_page - 1) * self._PAGE_SIZE
        vis = filtrados[start:start + self._PAGE_SIZE]

        if total == 0:
            self.lbl_page_summary.setText("Sin informes que coincidan")
        else:
            self.lbl_page_summary.setText(f"Mostrando {start + 1}–{start + len(vis)} de {total} registros")
        self.lbl_page_info.setText(f"Página {self._current_page} de {self._total_pages}")
        self.btn_page_prev.setEnabled(self._current_page > 1)
        self.btn_page_next.setEnabled(self._current_page < self._total_pages)

        self.tbl_bandeja.setUpdatesEnabled(False)
        self.tbl_bandeja.blockSignals(True)
        visible_approved_ids: List[int] = []
        try:
            self._sync_bandeja_columns_for_role()
            is_admin = self._bandeja_has_checkbox_col
            col_off = 1 if is_admin else 0
            if hasattr(self, "tbl_bandeja"):
                self.tbl_bandeja.setColumnHidden(4 + col_off, not es_revisor)

            self.tbl_bandeja.setRowCount(len(vis))
            for i, r in enumerate(vis):
                self.tbl_bandeja.setRowHeight(i, 46)
                est_norm = normalizar_estado_informe(r.get("estado"))
                es_sin = est_norm == ESTADO_SIN_INFORME
                raw_id = r.get("id")
                inf_id_int = int(raw_id) if raw_id is not None else None
                raw_num_inf = str(r.get("numero_informe") or "").strip()
                es_bloq = bool(r.get("folio_bloqueado")) or (bool(raw_num_inf) and est_norm in (ESTADO_PENDIENTE_REVISION, ESTADO_APROBADO))
                if es_sin:
                    num_inf = "Pendiente"
                elif not raw_num_inf:
                    num_inf = "Borrador"
                else:
                    num_inf = raw_num_inf
                fol_os = str(r.get("folio_os") or "")
                cli = str(r.get("cliente_nombre") or "")
                eq = f"{r.get('marca', '')} {r.get('modelo', '')}".strip()
                if r.get("numero_serie"):
                    eq = f"{eq} · S/N {r.get('numero_serie')}".strip(" ·")
                tec_nom = str(r.get("tecnico_nombre") or "—")
                fecha = str(r.get("fecha_servicio") or r.get("fecha_emision") or "")[:10]
                est_label, dot_color = _estado_badge_meta(est_norm)

                if is_admin:
                    chk_wrap = QWidget()
                    chk_wrap.setObjectName("inf_chk_cell")
                    chk_wrap.setStyleSheet("QWidget#inf_chk_cell { background: transparent; border: none; }")
                    cl = QHBoxLayout(chk_wrap)
                    cl.setContentsMargins(0, 0, 0, 0)
                    cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    chk = QCheckBox()
                    chk.setObjectName("inf_row_chk")
                    if est_norm == ESTADO_APROBADO and inf_id_int is not None:
                        visible_approved_ids.append(inf_id_int)
                        chk.setEnabled(True)
                        chk.setChecked(inf_id_int in self._seleccionados_envio)
                        chk.setCursor(Qt.CursorShape.PointingHandCursor)
                        chk.setToolTip("Seleccionar para envío por correo")
                        chk.toggled.connect(lambda checked, iid=inf_id_int: self._on_row_checkbox_toggled(iid, checked))
                    else:
                        chk.setEnabled(False)
                        chk.setChecked(False)
                        chk.setToolTip("Solo se pueden enviar informes aprobados")
                    cl.addWidget(chk)
                    self.tbl_bandeja.setCellWidget(i, 0, chk_wrap)

                for c_i, val in enumerate((num_inf, fol_os, cli, eq or "—", tec_nom, fecha)):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, {"id": r.get("id"), "folio_os": fol_os, "es_sin": es_sin})
                    if c_i == 0:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                        if es_sin or not raw_num_inf:
                            it.setForeground(QColor(PALETTE.get("text_secondary", "#6E6E73")))
                            if not es_sin and not raw_num_inf:
                                it.setToolTip("Borrador sin folio asignado aún")
                        elif est_norm == ESTADO_PENDIENTE_REVISION and es_bloq:
                            it.setIcon(_make_lock_icon(PALETTE.get("text_secondary", "#6E6E73")))
                            it.setToolTip("Folio reservado y bloqueado en revisión")
                        elif est_norm == ESTADO_BORRADOR and es_bloq:
                            it.setIcon(_make_lock_icon(PALETTE.get("text_secondary", "#6E6E73")))
                            it.setToolTip("Folio reservado y bloqueado (en corrección)")
                    self.tbl_bandeja.setItem(i, c_i + col_off, it)

                # Celda monocromática de estado (sin fondos pastel)
                enviado_at = str(r.get("enviado_correo_at") or r.get("fecha_envio_correo") or "").strip()
                enviado_a = str(r.get("enviado_a_correo") or r.get("correo_destino") or "").strip()
                fue_enviado = est_norm == ESTADO_APROBADO and (bool(enviado_at) or bool(r.get("correo_enviado")))
                est_texto_celda = f"{est_label} · Enviado" if fue_enviado else est_label

                est_wrap = QWidget()
                est_wrap.setObjectName("inf_estado_cell")
                est_wrap.setStyleSheet("QWidget#inf_estado_cell { background: transparent; border: none; }")
                if fue_enviado:
                    est_wrap.setToolTip(f"Enviado a {enviado_a or 'cliente'} el {enviado_at[:16].replace('T', ' ')}")
                el = QHBoxLayout(est_wrap)
                el.setContentsMargins(8, 0, 8, 0)
                el.setSpacing(6)
                dot = QLabel()
                dot.setFixedSize(7, 7)
                dot.setStyleSheet(f"background-color: {dot_color}; border-radius: 3.5px; border: none;")
                lbl_e = QLabel(est_texto_celda)
                lbl_e.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600; background: transparent;")
                el.addWidget(dot)
                el.addWidget(lbl_e)
                el.addStretch()
                self.tbl_bandeja.setCellWidget(i, 6 + col_off, est_wrap)

                act_wrap = QWidget()
                act_wrap.setObjectName("inf_act_cell")
                act_wrap.setStyleSheet("QWidget#inf_act_cell { background: transparent; border: none; }")
                al = QHBoxLayout(act_wrap)
                al.setContentsMargins(6, 0, 6, 0)
                al.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if es_sin:
                    lbl_act = "Realizar Informe"
                elif est_norm == ESTADO_PENDIENTE_REVISION and es_revisor:
                    lbl_act = "Revisar"
                else:
                    lbl_act = "Abrir Informe"
                btn_act = QPushButton(lbl_act)
                btn_act.setProperty("variant", "tableBtn")
                _apply_compact_table_btn_style(btn_act, height=30)
                btn_act.setCursor(Qt.CursorShape.PointingHandCursor)
                if es_sin:
                    btn_act.clicked.connect(lambda _c, f_os=fol_os: self.cargar_desde_os(f_os))
                else:
                    btn_act.clicked.connect(lambda _c, inf_dict=r: self._abrir_informe_en_workspace(inf_dict))
                al.addWidget(btn_act)
                self.tbl_bandeja.setCellWidget(i, 7 + col_off, act_wrap)
        finally:
            self.tbl_bandeja.blockSignals(False)
            self.tbl_bandeja.setUpdatesEnabled(True)
        self._sync_header_checkbox_state(visible_approved_ids)
        self._actualizar_barra_envio_masivo()

    def _render_lotes_bandeja(self, q_low: str = "") -> None:
        if hasattr(self, "_bandeja_table_stack") and hasattr(self, "_lotes_workspace"):
            self._bandeja_table_stack.setCurrentWidget(self._lotes_workspace)
        if hasattr(self, "_bar_envio_masivo"):
            self._bar_envio_masivo.setVisible(False)
        if hasattr(self, "ed_buscar"):
            self.ed_buscar.setPlaceholderText("Buscar por lote, folio (ej. P2960), correo destino o cliente...")

        tf_norm = normalizar_nombre_tecnico(self._filtro_tecnico_nombre)
        filtrados: List[Dict[str, Any]] = []
        for lt in self._lotes_enviados:
            infs_lt = lt.get("informes") or []
            if tf_norm:
                if not any(
                    normalizar_nombre_tecnico(x.get("tecnico") or x.get("tecnico_nombre") or "") == tf_norm
                    for x in infs_lt
                ):
                    continue
            if q_low:
                hay = " ".join([
                    str(lt.get("codigo_lote") or ""),
                    str(lt.get("cliente_resumen") or ""),
                    str(lt.get("folios_resumen") or ""),
                    str(lt.get("para_correos") or ""),
                    str(lt.get("cc_correos") or ""),
                    str(lt.get("enviado_por") or ""),
                    " ".join(
                        f"{x.get('numero_informe', '')} {x.get('folio_os', '')} {x.get('cliente', '')} {x.get('equipo_serie', '')}"
                        for x in infs_lt
                    ),
                ]).lower()
                if q_low not in hay:
                    continue
            filtrados.append(lt)

        total = len(filtrados)
        tot_infs_all = sum(int(x.get("total_informes") or len(x.get("informes") or [])) for x in filtrados)
        if hasattr(self, "lbl_bandeja_status"):
            self.lbl_bandeja_status.setText(
                f"{total} lote{'s' if total != 1 else ''} · {tot_infs_all} informe{'s' if tot_infs_all != 1 else ''}"
            )
        self._total_pages = max(1, (total + self._PAGE_SIZE - 1) // self._PAGE_SIZE)
        self._current_page = max(1, min(self._current_page, self._total_pages))
        start = (self._current_page - 1) * self._PAGE_SIZE
        vis = filtrados[start:start + self._PAGE_SIZE]
        self._lotes_visibles = vis

        if total == 0:
            self.lbl_page_summary.setText("Sin lotes enviados que coincidan")
        else:
            self.lbl_page_summary.setText(
                f"Mostrando {start + 1}–{start + len(vis)} de {total} lote(s) ({tot_infs_all} informes enviados)"
            )
        self.lbl_page_info.setText(f"Página {self._current_page} de {self._total_pages}")
        self.btn_page_prev.setEnabled(self._current_page > 1)
        self.btn_page_next.setEnabled(self._current_page < self._total_pages)

        self.tbl_lotes.setUpdatesEnabled(False)
        self.tbl_lotes.blockSignals(True)
        selected_row_idx = -1
        try:
            self.tbl_lotes.setRowCount(len(vis))
            for i, lt in enumerate(vis):
                self.tbl_lotes.setRowHeight(i, 58)
                cod = str(lt.get("codigo_lote") or f"LOTE-{lt.get('id') or i + 1}")
                tot_i = int(lt.get("total_informes") or len(lt.get("informes") or []))
                tot_r = int(lt.get("total_reenvios") or 0)
                sub_lote = f"{tot_i} informe{'s' if tot_i != 1 else ''}"
                if tot_r > 0:
                    sub_lote += f" · Reenviado ×{tot_r}"

                cli_res = str(lt.get("cliente_resumen") or "—")
                folios_res = str(lt.get("folios_resumen") or "—")
                infs_full = ", ".join(str(x.get("numero_informe") or "") for x in (lt.get("informes") or []) if x.get("numero_informe"))

                para_raw = str(lt.get("para_correos") or "—")
                para_parts = [p.strip() for p in para_raw.replace(";", ",").split(",") if p.strip()]
                para_l1 = para_parts[0] if para_parts else "—"
                if len(para_parts) > 1:
                    para_l1 = f"{para_l1} (+{len(para_parts) - 1} más)"
                cc_c = str(lt.get("cc_correos") or "").strip()
                cc_l2 = f"CC: {cc_c}" if cc_c else f"CC: {self._correo_recepcion}"

                f_env = str(lt.get("enviado_at") or "").strip().replace("T", " ")[:16] or "—"
                ult_r = str(lt.get("ultimo_reenvio_at") or "").strip().replace("T", " ")[:16]
                envio_por = str(lt.get("enviado_por") or "—")
                fecha_tip = f"Envío inicial: {f_env}" + (f"\nÚltimo reenvío: {ult_r}" if ult_r else "")

                # Item oculto con UserRole en col 0 para selección sin duplicar texto visual
                it_meta = QTableWidgetItem("")
                it_meta.setData(Qt.ItemDataRole.UserRole, lt)
                self.tbl_lotes.setItem(i, 0, it_meta)

                self.tbl_lotes.setCellWidget(i, 0, _make_two_line_cell(cod, sub_lote, bold_l1=True))
                self.tbl_lotes.setCellWidget(
                    i, 1,
                    _make_two_line_cell(cli_res, folios_res, bold_l1=True, tooltip=f"{cli_res}\nInformes: {infs_full or folios_res}"),
                )
                self.tbl_lotes.setCellWidget(
                    i, 2,
                    _make_two_line_cell(para_l1, cc_l2, bold_l1=False, tooltip=f"Para: {para_raw}\n{cc_l2}"),
                )
                self.tbl_lotes.setCellWidget(
                    i, 3,
                    _make_two_line_cell(f_env, f"Por {envio_por}", bold_l1=False, tooltip=fecha_tip),
                )

                act_w = QWidget()
                act_w.setObjectName("inf_lote_act_cell")
                act_w.setStyleSheet("QWidget#inf_lote_act_cell { background: transparent; border: none; }")
                al = QHBoxLayout(act_w)
                al.setContentsMargins(6, 0, 6, 0)
                al.setAlignment(Qt.AlignmentFlag.AlignCenter)
                btn_ver = QPushButton("Ver")
                btn_ver.setProperty("variant", "tableBtn")
                _apply_compact_table_btn_style(btn_ver, height=30)
                btn_ver.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_ver.clicked.connect(lambda _c, r_idx=i, d=lt: self._on_click_ver_lote_row(r_idx, d))
                al.addWidget(btn_ver)
                self.tbl_lotes.setCellWidget(i, 4, act_w)

                if self._selected_lote_id is not None and lt.get("id") == self._selected_lote_id:
                    selected_row_idx = i

            if vis and selected_row_idx < 0:
                selected_row_idx = 0
            if selected_row_idx >= 0:
                self.tbl_lotes.selectRow(selected_row_idx)
        finally:
            self.tbl_lotes.blockSignals(False)
            self.tbl_lotes.setUpdatesEnabled(True)

        if 0 <= selected_row_idx < len(vis):
            self._selected_lote_id = vis[selected_row_idx].get("id")
            self._render_lote_detail_panel(vis[selected_row_idx])
        else:
            self._selected_lote_id = None
            self._render_lote_detail_panel(None)

    def _on_click_ver_lote_row(self, row_idx: int, lote: Dict[str, Any]) -> None:
        if hasattr(self, "tbl_lotes") and 0 <= row_idx < self.tbl_lotes.rowCount():
            self.tbl_lotes.selectRow(row_idx)
        self._selected_lote_id = lote.get("id")
        self._render_lote_detail_panel(lote)

    def _on_lote_selection_changed(self, *_args: Any) -> None:
        if not hasattr(self, "tbl_lotes"):
            return
        row = self.tbl_lotes.currentRow()
        if row < 0 and self.tbl_lotes.selectedIndexes():
            row = self.tbl_lotes.selectedIndexes()[0].row()
        if 0 <= row < len(self._lotes_visibles):
            lt = self._lotes_visibles[row]
            self._selected_lote_id = lt.get("id")
            self._render_lote_detail_panel(lt)

    def _render_lote_detail_panel(self, lote: Optional[Dict[str, Any]]) -> None:
        if not hasattr(self, "_lote_detail_body") or not hasattr(self, "_lote_detail_empty"):
            return
        if not isinstance(lote, dict):
            self._lote_detail_body.setVisible(False)
            self._lote_detail_empty.setVisible(True)
            return

        self._lote_detail_empty.setVisible(False)
        self._lote_detail_body.setVisible(True)
        is_admin = es_admin_informes(self._session_rol_efectivo())
        is_dark = PALETTE["canvas"] == "#121214"

        cod = str(lote.get("codigo_lote") or f"LOTE-{lote.get('id') or ''}")
        infs = list(lote.get("informes") or [])
        tot_i = int(lote.get("total_informes") or len(infs))
        tot_r = int(lote.get("total_reenvios") or 0)
        self.lbl_det_codigo.setText(cod)
        self.lbl_det_count.setText(f"{tot_i} informe{'s' if tot_i != 1 else ''}")

        ult_r = str(lote.get("ultimo_reenvio_at") or "").strip().replace("T", " ")[:16]
        if tot_r > 0:
            r_txt = f"Reenviado ×{tot_r}" + (f" · Último reenvío: {ult_r}" if ult_r else "")
            self.lbl_det_reenvios.setText(r_txt)
            self.lbl_det_reenvios.setVisible(True)
        else:
            self.lbl_det_reenvios.setText("")
            self.lbl_det_reenvios.setVisible(False)

        self.btn_det_reenviar_lote.setVisible(is_admin)
        self.lbl_det_cliente.setText(str(lote.get("cliente_resumen") or "—"))
        self.lbl_det_fecha.setText(str(lote.get("enviado_at") or "").strip().replace("T", " ")[:16] or "—")
        self.lbl_det_actor.setText(str(lote.get("enviado_por") or "—"))
        self.lbl_det_para.setText(str(lote.get("para_correos") or "—"))
        self.lbl_det_cc.setText(str(lote.get("cc_correos") or self._correo_recepcion))
        self.lbl_det_asunto.setText(str(lote.get("asunto") or "—"))
        self.lbl_det_infs_title.setText(f"Informes incluidos en este lote ({len(infs)})")

        while self._det_infs_layout.count():
            item = self._det_infs_layout.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        row_bg = "#1D1D20" if is_dark else "#F9F9FB"
        row_bd = "#2C2C2E" if is_dark else "#E5E5EA"
        for inf in infs:
            row_card = QFrame()
            row_card.setObjectName("lote_det_inf_row")
            row_card.setMinimumHeight(52)
            row_card.setStyleSheet(
                f"QFrame#lote_det_inf_row {{ background-color: {row_bg}; border: 1px solid {row_bd}; border-radius: 8px; }}"
            )
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(12, 7, 10, 7)
            rl.setSpacing(10)

            left_col = QVBoxLayout()
            left_col.setContentsMargins(0, 0, 0, 0)
            left_col.setSpacing(2)
            num_i = str(inf.get("numero_informe") or f"INF-{inf.get('id') or ''}")
            fol_os = str(inf.get("folio_os") or "—")
            lbl_top = QLabel(f"{num_i}  ·  {fol_os}")
            lbl_top.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 700; background: transparent; border: none;")
            eq_txt = str(inf.get("equipo_serie") or "—")
            tec_txt = str(inf.get("tecnico") or inf.get("tecnico_nombre") or "").strip()
            sub_txt = f"{eq_txt} · {tec_txt}" if tec_txt else eq_txt
            lbl_sub = QLabel(sub_txt)
            lbl_sub.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px; background: transparent; border: none;")
            left_col.addWidget(lbl_top)
            left_col.addWidget(lbl_sub)
            rl.addLayout(left_col, 1)

            btn_open = QPushButton("Abrir")
            btn_open.setProperty("variant", "tableBtn")
            _apply_compact_table_btn_style(btn_open, height=30)
            btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_open.clicked.connect(lambda _c, d=inf: self._abrir_informe_desde_lote(d))
            rl.addWidget(btn_open, 0, Qt.AlignmentFlag.AlignCenter)

            self._det_infs_layout.addWidget(row_card)

    def _abrir_informe_desde_lote(self, inf_item: Dict[str, Any]) -> None:
        iid = inf_item.get("id")
        match = next((x for x in self._informes if x.get("id") == iid), None)
        payload_open = dict(match or inf_item)
        payload_open["estado"] = ESTADO_APROBADO
        self._abrir_informe_en_workspace(payload_open, is_new=False)

    def _on_click_reenviar_lote_actual(self) -> None:
        lt = next((x for x in self._lotes_visibles if x.get("id") == self._selected_lote_id), None)
        if not lt and self._lotes_visibles:
            lt = self._lotes_visibles[0]
        if lt:
            self._reenviar_lote(lt)

    def _copiar_para_lote_actual(self) -> None:
        txt = self.lbl_det_para.text().strip() if hasattr(self, "lbl_det_para") else ""
        if not txt or txt == "—":
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
            show_toast(self, "Destinatarios copiados al portapapeles.", level="success")

    def _on_lote_double_click(self, index) -> None:
        row = index.row()
        if row < 0 or not hasattr(self, "tbl_lotes"):
            return
        it = self.tbl_lotes.item(row, 0)
        if it is None:
            return
        lt = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(lt, dict):
            self._ver_detalle_lote(lt)

    def _ver_detalle_lote(self, lote: Dict[str, Any]) -> None:
        if not isinstance(lote, dict):
            return
        is_admin = es_admin_informes(self._session_rol_efectivo())

        def _open_inf(inf_item: Dict[str, Any]) -> None:
            iid = inf_item.get("id")
            match = next((x for x in self._informes if x.get("id") == iid), None)
            payload_open = dict(match or inf_item)
            payload_open["estado"] = ESTADO_APROBADO
            self._abrir_informe_en_workspace(payload_open, is_new=False)

        dlg = DetalleLoteEnvioDialog(
            lote,
            self._repo,
            es_admin=is_admin,
            on_open_informe=_open_inf,
            on_resend_lote=self._reenviar_lote,
            parent=self,
        )
        dlg.exec()

    def _reenviar_lote(self, lote: Dict[str, Any]) -> None:
        rol = self._session_rol_efectivo()
        if not es_admin_informes(rol):
            QMessageBox.warning(self, "Acceso restringido", "Solo el rol Administrador puede reenviar lotes por correo.")
            return
        infs_lote = list(lote.get("informes") or [])
        if not infs_lote:
            ids_raw = list(lote.get("informes_ids") or [])
            infs_lote = [dict(r) for r in self._informes if r.get("id") in ids_raw]
        if not infs_lote:
            QMessageBox.warning(self, "Lote sin informes", "No se encontraron informes válidos en este lote para reenviar.")
            return

        recep_low = (self._correo_recepcion or obtener_correo_recepcion()).strip().lower()
        cc_raw = str(lote.get("cc_correos") or "")
        cc_extras = [
            c.strip()
            for c in cc_raw.replace(";", ",").split(",")
            if c.strip() and c.strip().lower() != recep_low
        ]
        actor = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "Admin")
        dlg = EnviarInformesCorreoDialog(
            infs_lote,
            self._repo,
            correo_recepcion=self._correo_recepcion or obtener_correo_recepcion(),
            rol_usuario=rol,
            usuario_actual=actor,
            lote_origen_id=lote.get("id"),
            codigo_lote=str(lote.get("codigo_lote") or ""),
            para_inicial=str(lote.get("para_correos") or ""),
            cc_adicional_inicial=", ".join(cc_extras),
            asunto_inicial=str(lote.get("asunto") or ""),
            mensaje_inicial=str(lote.get("mensaje") or ""),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and isinstance(dlg.resultado, dict):
            folios = dlg.resultado.get("folios") or []
            cc_list = dlg.resultado.get("cc") or [self._correo_recepcion]
            self.recargar_todo()
            show_toast(
                self,
                f"Lote {lote.get('codigo_lote') or ''} reenviado ({', '.join(folios)}) · CC: {', '.join(cc_list)}.",
                level="success",
            )

    def _on_row_checkbox_toggled(self, informe_id: int, checked: bool) -> None:
        if checked:
            self._seleccionados_envio.add(int(informe_id))
        else:
            self._seleccionados_envio.discard(int(informe_id))
        self._actualizar_barra_envio_masivo()
        self._sync_header_checkbox_state()

    def _visible_approved_ids_en_bandeja(self) -> List[int]:
        if not self._bandeja_has_checkbox_col:
            return []
        ids: List[int] = []
        col_off = 1
        for row in range(self.tbl_bandeja.rowCount()):
            w = self.tbl_bandeja.cellWidget(row, 0)
            chk = w.findChild(QCheckBox, "inf_row_chk") if w is not None else None
            it = self.tbl_bandeja.item(row, col_off)
            if chk is not None and chk.isEnabled() and it is not None:
                meta = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(meta, dict) and meta.get("id") is not None:
                    ids.append(int(meta["id"]))
        return ids

    def _sync_header_checkbox_state(self, visible_approved_ids: Optional[List[int]] = None) -> None:
        if not hasattr(self, "_bandeja_header"):
            return
        ids = visible_approved_ids if visible_approved_ids is not None else self._visible_approved_ids_en_bandeja()
        all_checked = bool(ids) and all(iid in self._seleccionados_envio for iid in ids)
        self._bandeja_header.set_checked_silent(all_checked)

    def _on_toggle_select_all_visible(self, checked: bool) -> None:
        if not es_admin_informes(self._session_rol_efectivo()):
            return
        ids = self._visible_approved_ids_en_bandeja()
        if checked:
            self._seleccionados_envio.update(ids)
        else:
            self._seleccionados_envio.difference_update(ids)
        self._render_bandeja()

    def _limpiar_seleccion_envio(self) -> None:
        self._seleccionados_envio.clear()
        self._render_bandeja()

    def _actualizar_barra_envio_masivo(self) -> None:
        if not hasattr(self, "_bar_envio_masivo"):
            return
        is_admin = es_admin_informes(self._session_rol_efectivo())
        aprobados_ids = {
            int(r["id"])
            for r in self._informes
            if r.get("id") is not None and normalizar_estado_informe(r.get("estado")) == ESTADO_APROBADO
        }
        if aprobados_ids:
            self._seleccionados_envio.intersection_update(aprobados_ids)
        n = len(self._seleccionados_envio) if (is_admin and self._filtro_estado_tab != ESTADO_APROBADOS_Y_ENVIADOS) else 0
        self._bar_envio_masivo.setVisible(is_admin and n > 0)
        if hasattr(self, "lbl_sel_envio"):
            self.lbl_sel_envio.setText(f"{n} informe{'s' if n != 1 else ''} aprobado{'s' if n != 1 else ''} seleccionado{'s' if n != 1 else ''}")
        if hasattr(self, "btn_enviar_correo_masivo"):
            self.btn_enviar_correo_masivo.setText(f"Enviar por Correo ({n})")
            self.btn_enviar_correo_masivo.setEnabled(n > 0)

    def _abrir_modal_envio_masivo(self) -> None:
        if not es_admin_informes(self._session_rol_efectivo()):
            QMessageBox.warning(self, "Acceso restringido", "Solo el rol Administrador puede enviar informes por correo.")
            return
        sel = [
            dict(r)
            for r in self._informes
            if r.get("id") is not None
            and int(r["id"]) in self._seleccionados_envio
            and normalizar_estado_informe(r.get("estado")) == ESTADO_APROBADO
        ]
        if not sel:
            QMessageBox.information(self, "Selección vacía", "Selecciona al menos un informe aprobado para enviar.")
            return
        self._abrir_modal_envio_para_lista(sel, limpiar_bandeja=True)

    def _abrir_modal_envio_correo_actual(self) -> None:
        if not es_admin_informes(self._session_rol_efectivo()):
            QMessageBox.warning(self, "Acceso restringido", "Solo el rol Administrador puede enviar informes por correo.")
            return
        if not self._current_id or normalizar_estado_informe(self._current_data.get("estado")) != ESTADO_APROBADO:
            QMessageBox.warning(self, "Estado requerido", "Solo se pueden enviar informes en estado APROBADO.")
            return
        inf_actual = dict(self._current_data)
        inf_actual["id"] = int(self._current_id)
        self._abrir_modal_envio_para_lista([inf_actual], limpiar_bandeja=False)

    def _abrir_modal_envio_para_lista(self, informes: List[Dict[str, Any]], *, limpiar_bandeja: bool = True) -> None:
        rol = self._session_rol_efectivo()
        actor = str(getattr(session, "nombre_completo", "") or getattr(session, "username", "") or "Admin")
        dlg = EnviarInformesCorreoDialog(
            informes,
            self._repo,
            correo_recepcion=self._correo_recepcion or obtener_correo_recepcion(),
            rol_usuario=rol,
            usuario_actual=actor,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and isinstance(dlg.resultado, dict):
            folios = dlg.resultado.get("folios") or []
            cc_list = dlg.resultado.get("cc") or [self._correo_recepcion]
            if limpiar_bandeja:
                self._seleccionados_envio.clear()
                self._actualizar_barra_envio_masivo()
            self.recargar_todo()
            if self._stack.currentWidget() == self._page_workspace and self._current_id:
                self._detail_seq += 1
                QThreadPool.globalInstance().start(
                    _FetchInformeDetailWorker(self._detail_seq, int(self._current_id), self._repo, self._bridge)
                )
            show_toast(
                self,
                f"Enviado(s) {', '.join(folios)} correctamente (CC: {', '.join(cc_list)}).",
                level="success",
            )

    def _on_bandeja_double_click(self, index) -> None:
        row = index.row()
        if row < 0:
            return
        col_off = 1 if self._bandeja_has_checkbox_col else 0
        it = self.tbl_bandeja.item(row, col_off)
        if not it:
            return
        meta = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(meta, dict):
            if meta.get("es_sin") and meta.get("folio_os"):
                self.cargar_desde_os(str(meta["folio_os"]))
                return
            inf_id = meta.get("id")
        else:
            inf_id = meta
        found = next((x for x in self._informes if x.get("id") == inf_id), None)
        if found:
            self._abrir_informe_en_workspace(found)

    # =========================================================================
    # Transición entre Bandeja <-> Workspace & Precarga desde OS
    # =========================================================================
    def _abrir_selector_os(self) -> None:
        dlg = SeleccionarOSDailog(self._repo, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.folio_elegido:
            self.cargar_desde_os(dlg.folio_elegido)

    def cargar_desde_os(self, folio_os: str) -> None:
        folio = str(folio_os or "").strip()
        if not folio:
            return
        self._preload_seq += 1
        self._stack.setCurrentWidget(self._page_workspace)
        self.lbl_ws_title.setText(f"Cargando {folio}...")
        self.lbl_preview_status.setText("Precargando datos de la orden y generando vista previa...")
        self.lbl_preview_status.setVisible(True)
        QThreadPool.globalInstance().start(_PreloadOSWorker(self._preload_seq, folio, self._repo, self._bridge))

    def _on_preload_done(self, seq: int, borrador: dict) -> None:
        if seq != self._preload_seq:
            return
        self._abrir_informe_en_workspace(borrador, is_new=True)
        show_toast(self, f"Datos precargados desde {borrador.get('folio_os')}", level="success")

    def _on_preload_err(self, seq: int, msg: str) -> None:
        if seq != self._preload_seq:
            return
        QMessageBox.warning(self, "Error", f"No se pudo precargar la OS:\n{msg}")
        self._volver_a_bandeja()

    def _abrir_informe_en_workspace(self, inf: Dict[str, Any], is_new: bool = False) -> None:
        self._ws_dirty = False
        self._last_pdf_bytes = None
        self._cargar_en_formulario(inf, is_new=is_new)
        self._stack.setCurrentWidget(self._page_workspace)

        inf_id = None if is_new else inf.get("id")
        est_norm = normalizar_estado_informe(inf.get("estado"))
        has_sig_tec = bool(str(inf.get("firma_tecnico_b64") or inf.get("firma_tecnico_base64") or "").strip())
        has_sig_rev = bool(str(inf.get("reviso_firma_b64") or inf.get("firma_revisor_base64") or "").strip())

        if est_norm == ESTADO_APROBADO and inf_id:
            # Para APROBADO, descargar y renderizar directamente el PDF oficial firmado desde Render
            self._trigger_preview_now(force_refresh=True)
            if not has_sig_tec or not has_sig_rev or not inf.get("correo_cliente_sugerido"):
                self._detail_seq += 1
                QThreadPool.globalInstance().start(
                    _FetchInformeDetailWorker(self._detail_seq, int(inf_id), self._repo, self._bridge)
                )
        elif not is_new and inf_id and not has_sig_tec:
            # Para BORRADOR / PENDIENTE_REVISION desde Bandeja, hidratar detalle completo con firmas en segundo plano
            self._trigger_preview_now()
            self._detail_seq += 1
            QThreadPool.globalInstance().start(
                _FetchInformeDetailWorker(self._detail_seq, int(inf_id), self._repo, self._bridge)
            )
        else:
            self._trigger_preview_now()

    def _on_detail_done(self, seq: int, detail: dict) -> None:
        if seq != self._detail_seq or not isinstance(detail, dict) or not detail:
            return
        if self._current_id is None or int(detail.get("id") or 0) != int(self._current_id):
            return
        est_det = normalizar_estado_informe(detail.get("estado"))
        if not self._ws_dirty and est_det != ESTADO_APROBADO:
            self._cargar_en_formulario(detail, is_new=False)
            self._ws_dirty = False
        else:
            for k in (
                "firma_tecnico_b64",
                "firma_tecnico_base64",
                "reviso_firma_b64",
                "firma_revisor_base64",
                "correo_cliente_sugerido",
                "correo_recepcion",
                "enviado_correo_at",
                "enviado_a_correo",
                "enviado_por",
                "updated_at",
                "tecnico_puesto",
                "reviso_nombre",
                "reviso_puesto",
                "reviso_fecha",
            ):
                if k in detail and detail.get(k) not in (None, ""):
                    self._current_data[k] = detail[k]
            self._sync_action_buttons_by_state_and_role()

        if est_det != ESTADO_APROBADO:
            self._trigger_preview_now(force_refresh=True)

    def _on_detail_err(self, _seq: int, msg: str) -> None:
        logger.debug("Detalle completo de informe no disponible en segundo plano: %s", msg)

    def _volver_a_bandeja(self) -> None:
        self._stack.setCurrentWidget(self._page_bandeja)
        self._render_bandeja()

    # =========================================================================
    # Carga de formulario, Patrones, NOM-010 y Sub-pruebas
    # =========================================================================
    def _catalogo_patrones_combinado(self) -> List[Dict[str, Any]]:
        """Retorna el catálogo oficial más patrones históricos seleccionados que ya no estén activos."""
        combined: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for p in self._patrones_cat:
            k = _patron_key(p)
            if not k or k in seen_keys:
                continue
            seen_keys.add(k)
            combined.append(dict(p))
        for k in sorted(self._patrones_seleccionados):
            if k not in seen_keys and k in self._patrones_extra_by_key:
                seen_keys.add(k)
                combined.append(dict(self._patrones_extra_by_key[k]))
        return combined

    def _poblar_checklist_patrones(self) -> None:
        """Reconstruye las filas interactivas preservando intacta la selección múltiple."""
        if not hasattr(self, "_patrones_lay"):
            return
        prev_updating = self._updating_ui
        self._updating_ui = True
        try:
            for row in self._patron_rows:
                row.setParent(None)
                row.deleteLater()
            self._patron_rows.clear()

            for p in self._catalogo_patrones_combinado():
                row = _PatronCheckRow(p, self._patrones_container)
                row.set_checked_silent(row.patron_key in self._patrones_seleccionados)
                row.set_editable(self._patrones_editable)
                row.toggled_patron.connect(self._on_patron_toggled)
                insert_idx = max(0, self._patrones_lay.count() - 2)
                self._patrones_lay.insertWidget(insert_idx, row)
                self._patron_rows.append(row)

            self._aplicar_filtro_patrones()
            self._actualizar_contador_patrones()
        finally:
            self._updating_ui = prev_updating

    def _aplicar_filtro_patrones(self) -> None:
        """Filtra visualmente por visibilidad sin perder ningún patrón previamente seleccionado."""
        filtro = self.ed_buscar_patron.text().strip().lower() if hasattr(self, "ed_buscar_patron") else ""
        visibles = 0
        for row in self._patron_rows:
            vis = row.matches_filter(filtro)
            row.setVisible(vis)
            if vis:
                visibles += 1
        if hasattr(self, "lbl_patrones_empty"):
            self.lbl_patrones_empty.setVisible(bool(self._patron_rows) and visibles == 0)

    def _filtrar_lista_patrones(self, _txt: str = "") -> None:
        self._aplicar_filtro_patrones()

    def _set_patrones_error_highlight(self, active: bool) -> None:
        """Resalta con borde corporativo #C8102E el selector de pesas patrón cuando falta seleccionar lote."""
        if hasattr(self, "scroll_patrones"):
            self.scroll_patrones.setStyleSheet(
                "QScrollArea#patrones_scroll { border: 2px solid #C8102E; border-radius: 8px; }"
                if active
                else ""
            )
        if hasattr(self, "ed_buscar_patron"):
            self.ed_buscar_patron.setStyleSheet(
                "QLineEdit { border: 1.5px solid #C8102E; }"
                if active
                else ""
            )

    def _verificar_patrones_obligatorios(self) -> bool:
        """Poka-Yoke obligatorio: exige >= 1 juego/lote de pesas patrón antes de enviar o aprobar."""
        if len(self._patrones_seleccionados) > 0:
            self._set_patrones_error_highlight(False)
            return True
        if hasattr(self, "editor_tabs"):
            self.editor_tabs.setCurrentIndex(1)
        self._set_patrones_error_highlight(True)
        if hasattr(self, "ed_buscar_patron"):
            self.ed_buscar_patron.setFocus()
        QMessageBox.warning(
            self,
            "Falta seleccionar lote de pesas patrón",
            "No puedes enviar el informe a revisión sin seleccionar al menos un juego o lote de pesas patrón utilizado.\n\n"
            "Selecciona el lote correspondiente en la pestaña '2. Patrones y Trazabilidad'.",
        )
        return False

    def _on_patron_toggled(self, patron_key: str, checked: bool) -> None:
        if self._updating_ui:
            return
        if checked and patron_key:
            self._patrones_seleccionados.add(patron_key)
        else:
            self._patrones_seleccionados.discard(patron_key)
        if len(self._patrones_seleccionados) > 0:
            self._set_patrones_error_highlight(False)
        self._actualizar_contador_patrones()
        self._schedule_preview_refresh(delay_ms=300)

    def _limpiar_patrones_seleccionados(self) -> None:
        if not self._patrones_editable:
            return
        self._patrones_seleccionados.clear()
        prev_updating = self._updating_ui
        self._updating_ui = True
        try:
            for row in self._patron_rows:
                row.set_checked_silent(False)
        finally:
            self._updating_ui = prev_updating
        self._actualizar_contador_patrones()
        self._schedule_preview_refresh(delay_ms=300)

    def _actualizar_contador_patrones(self) -> None:
        objs = self._patrones_seleccionados_objs()
        cnt = len(objs)
        if hasattr(self, "lbl_patrones_count"):
            self.lbl_patrones_count.setText(f"{cnt} {'patrón seleccionado' if cnt == 1 else 'patrones seleccionados'}")
        if hasattr(self, "btn_limpiar_patrones"):
            self.btn_limpiar_patrones.setVisible(cnt > 0 and self._patrones_editable)
        if hasattr(self, "lbl_patrones_seleccionados"):
            certs_lbl = [
                str(p.get("numero_certificado") or p.get("certificado") or "").strip()
                for p in objs
            ]
            certs_lbl = [c for c in certs_lbl if c]
            if certs_lbl:
                self.lbl_patrones_seleccionados.setText(f"Seleccionados: {', '.join(certs_lbl)}")
                self.lbl_patrones_seleccionados.setVisible(True)
            else:
                self.lbl_patrones_seleccionados.setText("")
                self.lbl_patrones_seleccionados.setVisible(False)

    def _patrones_seleccionados_certs(self) -> set[str]:
        return set(self._patrones_seleccionados)

    def _patrones_seleccionados_objs(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for p in self._patrones_cat:
            k = _patron_key(p)
            if k and k in self._patrones_seleccionados and k not in seen:
                seen.add(k)
                out.append(dict(p))
        for k in sorted(self._patrones_seleccionados):
            if k not in seen and k in self._patrones_extra_by_key:
                seen.add(k)
                out.append(dict(self._patrones_extra_by_key[k]))
        return out

    def _cargar_en_formulario(self, d: Dict[str, Any], is_new: bool = False) -> None:
        self._updating_ui = True
        try:
            self._current_id = None if is_new else d.get("id")
            self._current_data = dict(d)
            est = normalizar_estado_informe(d.get("estado"))
            self._current_data["estado"] = est

            num_inf = str(d.get("numero_informe") or "").strip() or "Pendiente de folio"
            fol_os = str(d.get("folio_os") or "—")
            self.lbl_ws_title.setText(f"{num_inf}  ·  {fol_os}")

            est_txt, dot_hex = _estado_badge_meta(est)
            self.lbl_ws_estado.setText(f"● {est_txt}")
            self.lbl_ws_estado.setStyleSheet(
                f"color: {dot_hex}; background-color: {PALETTE['surface_elevated']}; "
                f"border: 1px solid {PALETTE['border']}; border-radius: 8px; padding: 2px 10px; font-weight: 700; font-size: 11px;"
            )

            nota_corr = str(d.get("nota_correccion") or "").strip()
            self.frm_nota_correccion.setVisible(bool(nota_corr))
            self.lbl_nota_correccion.setText(f"Nota de corrección: {nota_corr}" if nota_corr else "")

            self.ed_cliente.setText(str(d.get("cliente_nombre") or ""))
            self.ed_direccion.setText(str(d.get("cliente_direccion") or ""))
            self.ed_folio_os.setText(fol_os)
            self.ed_fecha.setText(str(d.get("fecha_servicio") or date.today().isoformat())[:10])
            self.ed_prox_servicio.setText(str(d.get("fecha_proximo_servicio") or "")[:10])
            self.ed_marca.setText(str(d.get("marca") or ""))
            self.ed_modelo.setText(str(d.get("modelo") or ""))
            self.ed_serie.setText(str(d.get("numero_serie") or ""))
            self.ed_id_eq.setText(str(d.get("id_instrumento") or ""))
            self.ed_ubicacion.setText(str(d.get("ubicacion") or ""))
            self.ed_tipo.setText(str(d.get("tipo_instrumento") or ""))

            self.ed_cap.setText(_fmt_cell(d.get("capacidad_maxima") or 0))
            self.ed_div_e.setText(_fmt_cell(d.get("division_e") or 1))
            unid = str(d.get("unidad_medida") or "kg")
            idx_u = self.cmb_unidad.findText(unid)
            if idx_u >= 0:
                self.cmb_unidad.setCurrentIndex(idx_u)
            if hasattr(self, "w_intervalos"):
                self.w_intervalos.set_base_specs(d.get("capacidad_maxima"), d.get("division_e"))
                self.w_intervalos.set_unit(unid or "kg")
                self.w_intervalos.set_data(
                    bool(d.get("es_multi_intervalo")),
                    d.get("intervalos") or d.get("intervalos_json"),
                )
            cls_val = d.get("clase_exactitud")
            idx_c = self.cmb_clase.findData(cls_val)
            self.cmb_clase.setCurrentIndex(idx_c if idx_c >= 0 else 0)

            self.ed_metodo.setText(str(d.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE))
            self.ed_norma.setText(str(d.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE))
            self.ed_trazabilidad.setText(str(d.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD))
            self.ed_observaciones.setPlainText(str(d.get("observaciones") or ""))

            # Marcar múltiples patrones restaurando estado fuente de verdad
            self._patrones_seleccionados.clear()
            self._patrones_extra_by_key.clear()
            raw_pats = d.get("patrones_utilizados") or d.get("patrones_snapshot") or []
            cat_keys = {_patron_key(p) for p in self._patrones_cat}
            for p in raw_pats:
                if not isinstance(p, dict):
                    continue
                k = _patron_key(p)
                if k:
                    self._patrones_seleccionados.add(k)
                    if k not in cat_keys:
                        self._patrones_extra_by_key[k] = dict(p)
            raw_ids = {int(pid) for pid in (d.get("patrones_ids") or []) if pid is not None}
            if raw_ids:
                for p in self._patrones_cat:
                    pid = p.get("id")
                    if pid is not None and int(pid) in raw_ids:
                        k = _patron_key(p)
                        if k:
                            self._patrones_seleccionados.add(k)
            self.ed_buscar_patron.clear()
            self._poblar_checklist_patrones()

            self.chk_sustitucion.setChecked(bool(d.get("aplica_cargas_sustitucion", False)))
            self._poblar_tabla_exactitud(d.get("mediciones") or [])
            self._poblar_tabla_subprueba(self.tbl_repetibilidad, d.get("repetibilidad") or [], "rep")
            aplica_exc = bool(d.get("aplica_excentricidad", True))
            self.chk_aplica_exc.setChecked(aplica_exc)
            forma_val = str(d.get("forma_excentricidad") or "rectangular").lower()
            idx_f = self.cmb_forma_exc.findData(forma_val)
            self.cmb_forma_exc.setCurrentIndex(idx_f if idx_f >= 0 else 0)
            mot_val = (
                "otro"
                if str(d.get("excentricidad_icono") or "").strip().upper() == "OTRO"
                else str(d.get("motivo_no_excentricidad") or "tolva").lower()
            )
            idx_m = self.cmb_motivo_no_exc.findData(mot_val)
            self.cmb_motivo_no_exc.setCurrentIndex(idx_m if idx_m >= 0 else 0)
            self.ed_exc_otro_espec.setText(str(d.get("excentricidad_otro_especificacion") or ""))
            self._sync_exc_otro_ui(prefill_from_tipo=False)
            self._sync_exc_visibility(aplica_exc)
            exc_list = d.get("excentricidad") or []
            self._poblar_tabla_subprueba(self.tbl_excentricidad, exc_list, "exc")
            carga_exc_uni = d.get("carga_excentricidad")
            if carga_exc_uni is None:
                for er in exc_list:
                    cv = _safe_float_cell_txt(str(er.get("carga_conocida") or er.get("carga") or ""))
                    if cv is not None and cv > 0:
                        carga_exc_uni = cv
                        break
            self.ed_carga_exc_uniforme.setText(_fmt_cell(carga_exc_uni) if carga_exc_uni is not None else "")
        finally:
            self._updating_ui = False

        self._obs_max_prima_manual_edit = False
        self._last_max_prima_leyenda = ""
        self._recalcular_nom010_en_vivo(schedule_preview=False)
        leyenda_init = self._calcular_leyenda_max_prima_actual()
        txt_init = self.ed_observaciones.toPlainText()
        if is_new:
            self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
        else:
            m_init = LEYENDA_MAX_PRIMA_RE.search(txt_init)
            if m_init:
                leyenda_en_txt = m_init.group(0).strip()
                self._last_max_prima_leyenda = leyenda_en_txt
                if leyenda_init and leyenda_en_txt != leyenda_init:
                    self._obs_max_prima_manual_edit = True
            elif leyenda_init:
                self._last_max_prima_leyenda = leyenda_init
                self._obs_max_prima_manual_edit = True
        self._actualizar_cargas_sugeridas_ui()
        self._set_patrones_error_highlight(False)
        self._sync_action_buttons_by_state_and_role()

    def _aplicar_chip_prox_servicio(self, months: int) -> None:
        self.ed_prox_servicio.setText(_add_months_iso(self.ed_fecha.text().strip(), months))

    def _sync_action_buttons_by_state_and_role(self) -> None:
        est = normalizar_estado_informe(self._current_data.get("estado"))
        rol_actual = str(getattr(session, "role", "") or getattr(session, "rol", "") or "")
        es_revisor = puede_revisar_informe(rol_actual)
        es_admin_user = "admin" in rol_actual.strip().lower()
        editable = est != ESTADO_APROBADO

        # Bloqueo/Edición de campos
        for ed in (
            self.ed_cliente, self.ed_direccion, self.ed_fecha, self.ed_prox_servicio,
            self.ed_marca, self.ed_modelo, self.ed_serie, self.ed_id_eq,
            self.ed_ubicacion, self.ed_tipo, self.ed_cap, self.ed_div_e,
            self.ed_metodo, self.ed_norma, self.ed_trazabilidad, self.ed_observaciones,
            self.ed_carga_exc_uniforme, self.ed_exc_otro_espec,
        ):
            ed.setReadOnly(not editable)
        self.cmb_unidad.setEnabled(editable)
        self.cmb_clase.setEnabled(editable)
        if hasattr(self, "w_intervalos"):
            self.w_intervalos.set_editable(editable)
        self._patrones_editable = editable
        for row in self._patron_rows:
            row.set_editable(editable)
        self._actualizar_contador_patrones()
        self.chk_aplica_exc.setEnabled(editable)
        self.cmb_forma_exc.setEnabled(editable)
        self.cmb_motivo_no_exc.setEnabled(editable)
        self.chk_sustitucion.setEnabled(editable)
        self.btn_add_fila.setEnabled(editable)
        self.btn_del_fila.setEnabled(editable)
        trig = QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed if editable else QAbstractItemView.EditTrigger.NoEditTriggers
        self.tbl_mediciones.setEditTriggers(trig)
        self.tbl_repetibilidad.setEditTriggers(trig)
        self.tbl_excentricidad.setEditTriggers(trig)

        # Botones contextuales por estado y rol
        self.btn_guardar_borrador.setVisible(est in (ESTADO_BORRADOR, ESTADO_PENDIENTE_REVISION))
        self.btn_guardar_borrador.setText("Guardar Cambios" if est == ESTADO_PENDIENTE_REVISION else "Guardar Borrador")
        self.btn_enviar_revision.setVisible(est == ESTADO_BORRADOR)
        self.btn_enviar_revision.setEnabled(est == ESTADO_BORRADOR and self._lecturas_d_invalidas_count == 0)

        self.btn_devolver_correccion.setVisible(est == ESTADO_PENDIENTE_REVISION and es_revisor and bool(self._current_id))
        self.btn_revisar_firmar.setVisible(est == ESTADO_PENDIENTE_REVISION and es_revisor)
        self.btn_revisar_firmar.setEnabled(est == ESTADO_PENDIENTE_REVISION and es_revisor)
        self.lbl_tecnico_notice.setVisible(est == ESTADO_PENDIENTE_REVISION and not es_revisor)

        self.btn_abrir_pdf.setVisible(bool(self._last_pdf_bytes or self._current_id))
        self.btn_descargar_pdf.setVisible(est == ESTADO_APROBADO)
        if hasattr(self, "btn_enviar_correo_ws"):
            self.btn_enviar_correo_ws.setVisible(es_admin_user and est == ESTADO_APROBADO and bool(self._current_id))
        self.btn_reabrir_admin.setVisible(est == ESTADO_APROBADO and es_admin_user and bool(self._current_id))
        if hasattr(self, "btn_regen_max_prima") and not editable:
            self.btn_regen_max_prima.setVisible(False)

    def _actualizar_cargas_sugeridas_ui(self) -> None:
        if not hasattr(self, "lbl_cargas_sugeridas_pruebas"):
            return
        cap = _safe_float_cell_txt(self.ed_cap.text()) or 0.0
        div_e = self._division_e_float()
        unidad = self.cmb_unidad.currentText()
        aplica_exc = self.chk_aplica_exc.isChecked() if hasattr(self, "chk_aplica_exc") else True
        sug = sugerir_cargas_objetivo(cap, div_e, unidad=unidad, aplica_excentricidad=aplica_exc)
        exc_txt = sug["excentricidad_texto"] if aplica_exc else "N/A (no aplica)"
        self.lbl_cargas_sugeridas_pruebas.setText(
            f"Cargas objetivo NOM-010 — Repetibilidad (50% Máx): {sug['repetibilidad_texto']}  ·  "
            f"Excentricidad (1/3 Máx): {exc_txt}  ·  Linealidad (100% Máx): {sug['linealidad_texto']}"
        )
        self._actualizar_estado_badge_max_prima()

    def _calcular_leyenda_max_prima_actual(self) -> str:
        cap = _safe_float_cell_txt(self.ed_cap.text()) or 0.0
        div_e = self._division_e_float()
        unidad = self.cmb_unidad.currentText()
        aplica_exc = self.chk_aplica_exc.isChecked() if hasattr(self, "chk_aplica_exc") else True
        usa_sust = self.chk_sustitucion.isChecked() if hasattr(self, "chk_sustitucion") else False
        rep_rows = self._leer_tabla_subprueba(self.tbl_repetibilidad, "rep") if hasattr(self, "tbl_repetibilidad") else []
        exc_rows = self._leer_tabla_subprueba(self.tbl_excentricidad, "exc") if (aplica_exc and hasattr(self, "tbl_excentricidad")) else []
        med_rows = self._leer_tabla_exactitud() if hasattr(self, "tbl_mediciones") else []
        carga_exc_uni = _safe_float_cell_txt(self.ed_carga_exc_uniforme.text()) if (aplica_exc and hasattr(self, "ed_carga_exc_uniforme")) else None
        return generar_leyenda_max_prima(
            cap,
            unidad=unidad,
            d=div_e,
            repetibilidad=rep_rows,
            excentricidad=exc_rows,
            linealidad=med_rows,
            carga_excentricidad=carga_exc_uni,
            aplica_excentricidad=aplica_exc,
            aplica_cargas_sustitucion=usa_sust,
        )

    def _actualizar_estado_badge_max_prima(self, leyenda_actual: Optional[str] = None) -> None:
        if not hasattr(self, "lbl_nota_max_prima") or not hasattr(self, "btn_regen_max_prima"):
            return
        est = normalizar_estado_informe(self._current_data.get("estado"))
        editable = est != ESTADO_APROBADO
        ley = leyenda_actual if leyenda_actual is not None else self._calcular_leyenda_max_prima_actual()
        txt_obs = self.ed_observaciones.toPlainText() if hasattr(self, "ed_observaciones") else ""
        tiene_leyenda_activa = bool(ley and ley in txt_obs and not self._obs_max_prima_manual_edit)
        if tiene_leyenda_activa:
            self.lbl_nota_max_prima.setText("Nota Max' generada automáticamente · Editable")
            self.lbl_nota_max_prima.setVisible(True)
        elif self._obs_max_prima_manual_edit and (ley or LEYENDA_MAX_PRIMA_RE.search(txt_obs)):
            self.lbl_nota_max_prima.setText("Observaciones editadas manualmente")
            self.lbl_nota_max_prima.setVisible(True)
        else:
            self.lbl_nota_max_prima.setText("")
            self.lbl_nota_max_prima.setVisible(False)
        mostrar_regen = bool(editable and self._obs_max_prima_manual_edit and (ley or LEYENDA_MAX_PRIMA_RE.search(txt_obs)))
        self.btn_regen_max_prima.setVisible(mostrar_regen)

    def _on_observaciones_text_changed(self) -> None:
        if self._updating_ui or self._syncing_max_prima:
            return
        txt = self.ed_observaciones.toPlainText()
        if self._last_max_prima_leyenda:
            if self._last_max_prima_leyenda not in txt:
                self._obs_max_prima_manual_edit = True
        else:
            m = LEYENDA_MAX_PRIMA_RE.search(txt)
            if m:
                self._last_max_prima_leyenda = m.group(0).strip()
        self._actualizar_estado_badge_max_prima()
        self._schedule_preview_refresh()

    def _sincronizar_max_prima_observaciones(self, force: bool = False, schedule_preview: bool = True) -> None:
        if self._updating_ui or not hasattr(self, "ed_observaciones"):
            return
        if force:
            self._obs_max_prima_manual_edit = False
        nueva = self._calcular_leyenda_max_prima_actual()
        actual = self.ed_observaciones.toPlainText()
        nuevo_txt = actualizar_observaciones_con_max_prima(
            actual,
            self._last_max_prima_leyenda,
            nueva,
            editado_manualmente=self._obs_max_prima_manual_edit,
        )
        if not self._obs_max_prima_manual_edit:
            self._last_max_prima_leyenda = nueva
            if nuevo_txt != actual:
                self._syncing_max_prima = True
                try:
                    self.ed_observaciones.setPlainText(nuevo_txt)
                finally:
                    self._syncing_max_prima = False
        self._actualizar_cargas_sugeridas_ui()
        self._actualizar_estado_badge_max_prima(leyenda_actual=nueva)
        if schedule_preview and self._stack.currentWidget() == self._page_workspace:
            self._schedule_preview_refresh()

    # =========================================================================
    # Cálculo en vivo NOM-010, formato/validación por división d y tablas
    # =========================================================================
    def _division_e_raw(self) -> str:
        s = self.ed_div_e.text().strip().replace(",", "")
        try:
            if s and Decimal(s) > 0:
                return s
        except Exception:
            pass
        return "1"

    def _division_e_float(self) -> float:
        return _safe_float_cell_txt(self._division_e_raw()) or 1.0

    def _ejemplos_multiplos_d(self, raw_txt: str, d_raw: str) -> str:
        try:
            v = Decimal(str(raw_txt).strip().replace(",", ""))
            d_dec = Decimal(str(d_raw).strip().replace(",", ""))
            if d_dec <= 0:
                return "0"
            q1 = (v // d_dec) * d_dec
            q2 = q1 + d_dec
            return f"{formatear_lectura_d(q1, d_raw)}, {formatear_lectura_d(q2, d_raw)}"
        except Exception:
            n_dec = decimales_de_d(d_raw)
            d_dec = Decimal(str(d_raw or "1"))
            return f"{formatear_lectura_d(0, d_raw)}, {formatear_lectura_d(d_dec, d_raw)}"

    def _estilizar_celda_lectura(
        self,
        item: Optional[QTableWidgetItem],
        raw_txt: str,
        d_raw: str,
        unidad: str,
    ) -> bool:
        if item is None:
            return True
        clean = str(raw_txt or "").strip()
        if not clean or clean in ("—", "-", "/"):
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
            item.setData(Qt.ItemDataRole.BackgroundRole, None)
            f = item.font()
            f.setBold(False)
            item.setFont(f)
            item.setToolTip("")
            item.setData(Qt.ItemDataRole.UserRole + 10, False)
            return True

        if es_multiplo_de_d(clean, d_raw):
            fmt = formatear_lectura_d(clean, d_raw)
            if fmt and item.text() != fmt:
                item.setText(fmt)
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
            item.setData(Qt.ItemDataRole.BackgroundRole, None)
            f = item.font()
            f.setBold(False)
            item.setFont(f)
            item.setToolTip("")
            item.setData(Qt.ItemDataRole.UserRole + 10, False)
            return True

        is_dark = PALETTE.get("canvas") == "#121214"
        fg = QColor("#FF453A" if is_dark else "#C8102E")
        bg = QColor(255, 69, 58, 42) if is_dark else QColor(200, 16, 46, 26)
        item.setForeground(QBrush(fg))
        item.setBackground(QBrush(bg))
        f = item.font()
        f.setBold(True)
        item.setFont(f)
        ej = self._ejemplos_multiplos_d(clean, d_raw)
        item.setToolTip(
            f"Lectura inválida para d = {d_raw} {unidad}: debe ser múltiplo de {d_raw} (ej. {ej})"
        )
        item.setData(Qt.ItemDataRole.UserRole + 10, True)
        return False

    def _intervalos_contexto(self) -> tuple[bool, list[dict[str, Any]]]:
        if hasattr(self, "w_intervalos") and self.w_intervalos.is_multi_intervalo():
            ok_iv, _err_iv, norm_iv = self.w_intervalos.validate()
            ivs = list(norm_iv.get("intervalos") or [])
            if len(ivs) >= 2 and ok_iv:
                return (True, ivs)
            raw_ivs = self.w_intervalos.get_intervalos()
            if len(raw_ivs) >= 2:
                return (True, raw_ivs)
        return (False, [])

    def _d_para_fila(self, carga: Any, fallback_d_raw: Optional[str] = None) -> str:
        eff_fb = fallback_d_raw or self._division_e_raw()
        es_mi, ivs = self._intervalos_contexto()
        if es_mi and ivs:
            try:
                d_val = obtener_d_para_carga(carga, ivs, _safe_float_cell_txt(eff_fb) or 1.0)
                if d_val and d_val > 0:
                    if abs(d_val - round(d_val)) < 1e-12:
                        return str(int(round(d_val)))
                    return f"{d_val:.10f}".rstrip("0").rstrip(".")
            except Exception:
                pass
        return eff_fb

    def _on_intervalos_changed(self) -> None:
        if self._updating_ui:
            return
        if hasattr(self, "w_intervalos") and self.w_intervalos.is_multi_intervalo():
            ok_iv, _err_iv, norm_iv = self.w_intervalos.validate()
            if ok_iv and norm_iv.get("intervalos"):
                self._updating_ui = True
                try:
                    self.ed_cap.setText(_fmt_cell(norm_iv["capacidad_max"]))
                    self.ed_div_e.setText(_fmt_cell(norm_iv["division_min"]))
                finally:
                    self._updating_ui = False
        self._recalcular_nom010_en_vivo(schedule_preview=True)

    def _validar_todas_lecturas_d(self) -> int:
        d_raw = self._division_e_raw()
        unidad = self.cmb_unidad.currentText()
        invalid_cnt = 0
        tablas = [self.tbl_mediciones, self.tbl_repetibilidad]
        if hasattr(self, "chk_aplica_exc") and self.chk_aplica_exc.isChecked():
            tablas.append(self.tbl_excentricidad)
        else:
            # Limpiar marcas en tabla oculta si Excentricidad no aplica
            prev_u = self._updating_ui
            self._updating_ui = True
            self.tbl_excentricidad.blockSignals(True)
            try:
                for r in range(self.tbl_excentricidad.rowCount()):
                    for c_i in (2, 4):
                        it = self.tbl_excentricidad.item(r, c_i)
                        if it is not None:
                            self._estilizar_celda_lectura(it, "", d_raw, unidad)
            finally:
                self.tbl_excentricidad.blockSignals(False)
                self._updating_ui = prev_u

        prev_u = self._updating_ui
        self._updating_ui = True
        try:
            for tbl in tablas:
                tbl.blockSignals(True)
                try:
                    for r in range(tbl.rowCount()):
                        carga_it = tbl.item(r, 1)
                        carga_val = _safe_float_cell(carga_it) if carga_it is not None else None
                        d_fila = self._d_para_fila(carga_val, d_raw)
                        for c_i in (2, 4):
                            it = tbl.item(r, c_i)
                            if it is None:
                                continue
                            if not self._estilizar_celda_lectura(it, it.text(), d_fila, unidad):
                                invalid_cnt += 1
                finally:
                    tbl.blockSignals(False)
        finally:
            self._updating_ui = prev_u

        self._lecturas_d_invalidas_count = invalid_cnt
        if hasattr(self, "frm_alerta_division_d") and hasattr(self, "lbl_alerta_division_d"):
            if invalid_cnt > 0:
                es_mi_al, _ = self._intervalos_contexto()
                d_msg = "cada intervalo configurado" if es_mi_al else f"d = {d_raw} {unidad}"
                self.lbl_alerta_division_d.setText(
                    f"Hay {invalid_cnt} lectura(s) marcadas en rojo que no son múltiplo de {d_msg}. "
                    "Corrígelas antes de enviar a revisión (puedes guardar borrador)."
                )
                self.frm_alerta_division_d.setVisible(True)
            else:
                self.lbl_alerta_division_d.setText("")
                self.frm_alerta_division_d.setVisible(False)
        est = normalizar_estado_informe(self._current_data.get("estado"))
        if hasattr(self, "btn_enviar_revision"):
            self.btn_enviar_revision.setEnabled(est == ESTADO_BORRADOR and invalid_cnt == 0)
        return invalid_cnt

    def _recalcular_nom010_en_vivo(self, schedule_preview: bool = True) -> None:
        if self._updating_ui:
            return
        cap = _safe_float_cell_txt(self.ed_cap.text()) or 0.0
        d_raw = self._division_e_raw()
        div_e = _safe_float_cell_txt(d_raw) or 1.0
        unidad = self.cmb_unidad.currentText()
        cls_forzada = self.cmb_clase.currentData()
        if hasattr(self, "w_intervalos"):
            self.w_intervalos.set_unit(unidad)
            self.w_intervalos.set_base_specs(cap, div_e)
        es_mi, ivs_act = self._intervalos_contexto()

        nom = clasificar_instrumento_nom010(
            capacidad_maxima=cap,
            division_e=div_e,
            unidad_capacidad=unidad,
            unidad_division=unidad,
            clase_forzada=cls_forzada,
            es_multi_intervalo=es_mi,
            intervalos=ivs_act if es_mi else None,
        )
        n_val = nom.get("n_escalones") or nom.get("n_divisiones") or 0
        n_txt = f"{n_val:,.0f}" if n_val else "—"
        if es_mi and ivs_act:
            self.lbl_nom_resumen.setText(
                f"Clase {nom['clase_etiqueta']} · Multi-intervalo ({len(ivs_act)}) · Máx {_fmt_cell(nom['capacidad_maxima'])} {unidad} · EMT 2× NOM-010"
            )
        else:
            self.lbl_nom_resumen.setText(f"Clase {nom['clase_etiqueta']} · n = {n_txt} · EMT en servicio 2× NOM-010-SCFI-1994")

        tramos = list(nom["tramos"]) if es_mi else list(nom["tramos"][:3])
        if es_mi:
            self.tbl_emt.setColumnCount(4)
            self.tbl_emt.setHorizontalHeaderLabels(["Intervalo", "Rango de Carga", "EMT (± e)", "EMT Equivalente"])
            self.tbl_emt.setFixedHeight(min(240, max(132, 34 + len(tramos) * 28)))
            self.tbl_emt.setRowCount(len(tramos))
            for i, tr in enumerate(tramos):
                for c_i, val in enumerate((
                    tr.get("intervalo_label") or f"e{tr.get('intervalo_idx', 1)}",
                    tr["rango_carga"],
                    tr["emt_label"],
                    tr["emt_texto"],
                )):
                    it = QTableWidgetItem(val)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_emt.setItem(i, c_i, it)
        else:
            self.tbl_emt.setColumnCount(3)
            self.tbl_emt.setHorizontalHeaderLabels(["Rango de Carga", "EMT (± e)", "EMT Equivalente"])
            self.tbl_emt.setFixedHeight(132)
            self.tbl_emt.setRowCount(len(tramos))
            for i, tr in enumerate(tramos):
                for c_i, val in enumerate((
                    tr["rango_carga"],
                    tr["emt_label"],
                    tr["emt_texto"],
                )):
                    it = QTableWidgetItem(val)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_emt.setItem(i, c_i, it)

        # Recalcular tablas Linealidad, Repetibilidad y Excentricidad en vivo según división d
        self._recalcular_exactitud_en_tabla(nom["clase"], div_e, unidad, d_raw=d_raw)
        rep_rows = self._leer_tabla_subprueba(self.tbl_repetibilidad, "rep")
        self._poblar_tabla_subprueba(self.tbl_repetibilidad, rep_rows, "rep", d_raw=d_raw)
        exc_rows = self._leer_tabla_subprueba(self.tbl_excentricidad, "exc")
        self._poblar_tabla_subprueba(self.tbl_excentricidad, exc_rows, "exc", d_raw=d_raw)
        self._validar_todas_lecturas_d()
        self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
        if schedule_preview and self._stack.currentWidget() == self._page_workspace:
            self._schedule_preview_refresh()

    def _poblar_tabla_exactitud(self, puntos: List[Dict[str, Any]], d_raw: Optional[str] = None) -> None:
        eff_d = d_raw or self._division_e_raw()
        self._updating_ui = True
        self.tbl_mediciones.blockSignals(True)
        try:
            self.tbl_mediciones.setRowCount(len(puntos))
            for i, pt in enumerate(puntos):
                self._set_row_medicion(i, pt, d_raw=eff_d)
        finally:
            self.tbl_mediciones.blockSignals(False)
            self._updating_ui = False

    def _fmt_lectura_celda_o_raw(self, raw_val: Any, num_val: Any, d_raw: str) -> str:
        raw_s = str(raw_val).strip() if raw_val is not None else ""
        if raw_s and not es_multiplo_de_d(raw_s, d_raw):
            return raw_s
        if raw_s:
            return formatear_lectura_d(raw_s, d_raw)
        if num_val is not None and num_val != "":
            if not es_multiplo_de_d(num_val, d_raw):
                return _fmt_cell(num_val)
            return formatear_lectura_d(num_val, d_raw)
        return ""

    def _set_row_medicion(self, row: int, pt: Dict[str, Any], d_raw: Optional[str] = None) -> None:
        eff_d = self._d_para_fila(pt.get("carga_conocida"), d_raw or self._division_e_raw())
        ind_i_txt = self._fmt_lectura_celda_o_raw(pt.get("raw_ind_inicial"), pt.get("indicacion_inicial"), eff_d)
        ind_f_txt = self._fmt_lectura_celda_o_raw(pt.get("raw_ind_final"), pt.get("indicacion_final"), eff_d)
        err_i_txt = formatear_lectura_d(pt.get("error_inicial"), eff_d) if pt.get("error_inicial") is not None else ""
        err_f_txt = formatear_lectura_d(pt.get("error_final"), eff_d) if pt.get("error_final") is not None else ""
        emt_txt = f"±{formatear_lectura_d(pt.get('emt_valor'), eff_d)}" if pt.get("emt_valor") is not None else "—"
        vals = [
            str(pt.get("punto") or row + 1),
            _fmt_cell(pt.get("carga_conocida")),
            ind_i_txt,
            err_i_txt,
            ind_f_txt,
            err_f_txt,
            emt_txt,
        ]
        for c_i, v in enumerate(vals):
            it = QTableWidgetItem(v)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if c_i in (3, 5, 6):
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_mediciones.setItem(row, c_i, it)

    def _recalcular_exactitud_en_tabla(
        self, clase: str, div_e: float, unidad: str, d_raw: Optional[str] = None
    ) -> None:
        eff_d = d_raw or self._division_e_raw()
        es_mi, ivs_act = self._intervalos_contexto()
        self._updating_ui = True
        self.tbl_mediciones.blockSignals(True)
        try:
            pts = self._leer_tabla_exactitud()
            ev = evaluar_mediciones_nom010(
                clase, div_e, pts, unidad_carga=unidad, unidad_division=unidad,
                es_multi_intervalo=es_mi, intervalos=ivs_act if es_mi else None,
            )
            self.tbl_mediciones.setRowCount(len(ev["puntos"]))
            for i, (orig, pt) in enumerate(zip(pts, ev["puntos"])):
                merged = dict(pt)
                if orig.get("raw_ind_inicial") is not None:
                    merged["raw_ind_inicial"] = orig["raw_ind_inicial"]
                if orig.get("raw_ind_final") is not None:
                    merged["raw_ind_final"] = orig["raw_ind_final"]
                self._set_row_medicion(i, merged, d_raw=eff_d)
        finally:
            self.tbl_mediciones.blockSignals(False)
            self._updating_ui = False

    def _on_exactitud_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_ui or item.column() not in (0, 1, 2, 4):
            return
        self._recalcular_nom010_en_vivo()

    def _leer_tabla_exactitud(self) -> List[Dict[str, Any]]:
        pts: List[Dict[str, Any]] = []
        for r in range(self.tbl_mediciones.rowCount()):
            p_it = self.tbl_mediciones.item(r, 0)
            c_it = self.tbl_mediciones.item(r, 1)
            ii_it = self.tbl_mediciones.item(r, 2)
            if_it = self.tbl_mediciones.item(r, 4)
            raw_ii = ii_it.text().strip() if ii_it else ""
            raw_if = if_it.text().strip() if if_it else ""
            carga = _safe_float_cell(c_it)
            if carga is None and _safe_float_cell(ii_it) is None and _safe_float_cell(if_it) is None and not raw_ii and not raw_if:
                continue
            pts.append({
                "punto": (p_it.text().strip() if p_it else "") or (r + 1),
                "carga_conocida": carga if carga is not None else 0.0,
                "indicacion_inicial": _safe_float_cell(ii_it),
                "indicacion_final": _safe_float_cell(if_it),
                "raw_ind_inicial": raw_ii,
                "raw_ind_final": raw_if,
            })
        return pts

    def _poblar_tabla_subprueba(
        self, tbl: QTableWidget, rows: List[Dict[str, Any]], kind: str, d_raw: Optional[str] = None
    ) -> None:
        eff_d_base = d_raw or self._division_e_raw()
        self._updating_ui = True
        tbl.blockSignals(True)
        try:
            tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                eff_d = self._d_para_fila(r.get("carga_conocida"), eff_d_base)
                lbl_0 = str(r.get("posicion") or r.get("punto") or (i + 1)) if kind == "exc" else str(r.get("punto") or (i + 1))
                ind_i_txt = self._fmt_lectura_celda_o_raw(r.get("raw_ind_inicial"), r.get("indicacion_inicial"), eff_d)
                ind_f_txt = self._fmt_lectura_celda_o_raw(r.get("raw_ind_final"), r.get("indicacion_final"), eff_d)
                err_i_txt = formatear_lectura_d(r.get("error_inicial"), eff_d) if r.get("error_inicial") is not None else ""
                err_f_txt = formatear_lectura_d(r.get("error_final"), eff_d) if r.get("error_final") is not None else ""
                vals = [
                    lbl_0,
                    _fmt_cell(r.get("carga_conocida")),
                    ind_i_txt,
                    err_i_txt,
                    ind_f_txt,
                    err_f_txt,
                ]
                for c_i, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c_i in (3, 5):
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    tbl.setItem(i, c_i, it)
        finally:
            tbl.blockSignals(False)
            self._updating_ui = False

    def _leer_tabla_subprueba(self, tbl: QTableWidget, kind: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        cap = _safe_float_cell_txt(self.ed_cap.text()) or 0.0
        div_e = self._division_e_float()
        unidad = self.cmb_unidad.currentText()
        cls = clasificar_instrumento_nom010(cap, div_e, unidad, unidad, self.cmb_clase.currentData())["clase"]
        raw_pts: List[Dict[str, Any]] = []
        for r in range(tbl.rowCount()):
            lbl = (tbl.item(r, 0).text().strip() if tbl.item(r, 0) else "") or str(r + 1)
            ii_it = tbl.item(r, 2)
            if_it = tbl.item(r, 4)
            raw_ii = ii_it.text().strip() if ii_it else ""
            raw_if = if_it.text().strip() if if_it else ""
            carga = _safe_float_cell(tbl.item(r, 1))
            ind_i = _safe_float_cell(ii_it)
            ind_f = _safe_float_cell(if_it)
            if carga is None and ind_i is None and ind_f is None and not raw_ii and not raw_if:
                continue
            raw_pts.append({
                "punto": lbl,
                "posicion": lbl if kind == "exc" else str(r + 1),
                "carga_conocida": carga if carga is not None else (ind_f or 0.0),
                "indicacion_inicial": ind_i,
                "indicacion_final": ind_f,
                "raw_ind_inicial": raw_ii,
                "raw_ind_final": raw_if,
            })
        if not raw_pts:
            return out
        es_mi, ivs_act = self._intervalos_contexto()
        ev = evaluar_mediciones_nom010(
            cls, div_e, raw_pts, unidad, unidad,
            es_multi_intervalo=es_mi, intervalos=ivs_act if es_mi else None,
        )
        for orig, calc in zip(raw_pts, ev["puntos"]):
            m = dict(calc)
            m["posicion"] = orig["posicion"]
            if orig.get("raw_ind_inicial") is not None:
                m["raw_ind_inicial"] = orig["raw_ind_inicial"]
            if orig.get("raw_ind_final") is not None:
                m["raw_ind_final"] = orig["raw_ind_final"]
            out.append(m)
        return out

    def _on_rep_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_ui or item.column() not in (0, 1, 2, 4):
            return
        d_raw = self._division_e_raw()
        rows = self._leer_tabla_subprueba(self.tbl_repetibilidad, "rep")
        self._poblar_tabla_subprueba(self.tbl_repetibilidad, rows, "rep", d_raw=d_raw)
        self._validar_todas_lecturas_d()
        self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
        self._schedule_preview_refresh()

    def _on_exc_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_ui or item.column() not in (0, 1, 2, 4):
            return
        d_raw = self._division_e_raw()
        rows = self._leer_tabla_subprueba(self.tbl_excentricidad, "exc")
        self._poblar_tabla_subprueba(self.tbl_excentricidad, rows, "exc", d_raw=d_raw)
        if item.column() == 1 and rows:
            cargas = {_fmt_cell(r.get("carga_conocida")) for r in rows if r.get("carga_conocida") is not None}
            if len(cargas) == 1:
                self._updating_ui = True
                try:
                    self.ed_carga_exc_uniforme.setText(next(iter(cargas)))
                finally:
                    self._updating_ui = False
        self._validar_todas_lecturas_d()
        self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
        self._schedule_preview_refresh()

    def _on_carga_exc_uniforme_changed(self) -> None:
        """Aplica la carga de prueba uniforme a todas las filas de Excentricidad y recalcula errores."""
        if self._updating_ui:
            return
        carga_val = _safe_float_cell_txt(self.ed_carga_exc_uniforme.text())
        if carga_val is None or carga_val <= 0:
            self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
            self._schedule_preview_refresh()
            return
        carga_txt = _fmt_cell(carga_val)
        d_raw = self._division_e_raw()
        self._updating_ui = True
        self.tbl_excentricidad.blockSignals(True)
        try:
            self.ed_carga_exc_uniforme.setText(carga_txt)
            for r in range(self.tbl_excentricidad.rowCount()):
                it = self.tbl_excentricidad.item(r, 1)
                if it is None:
                    it = QTableWidgetItem(carga_txt)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.tbl_excentricidad.setItem(r, 1, it)
                else:
                    it.setText(carga_txt)
        finally:
            self.tbl_excentricidad.blockSignals(False)
            self._updating_ui = False
        rows = self._leer_tabla_subprueba(self.tbl_excentricidad, "exc")
        self._poblar_tabla_subprueba(self.tbl_excentricidad, rows, "exc", d_raw=d_raw)
        self._validar_todas_lecturas_d()
        self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
        self._schedule_preview_refresh()

    def _switch_prueba_subtab(self, idx: int) -> None:
        self.pruebas_stack.setCurrentIndex(idx)

    def _on_sustitucion_toggled(self, _state: int) -> None:
        if not self._updating_ui:
            self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
            self._schedule_preview_refresh()

    def _on_aplica_exc_toggled(self, state: int) -> None:
        aplica = state == Qt.CheckState.Checked.value
        self._sync_exc_visibility(aplica)
        self._validar_todas_lecturas_d()
        if not self._updating_ui:
            self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
            self._schedule_preview_refresh()

    def _sync_exc_visibility(self, aplica: bool) -> None:
        self.frm_forma_exc.setVisible(aplica)
        self.tbl_excentricidad.setVisible(aplica)
        self.frm_no_aplica_exc.setVisible(not aplica)

    def _agregar_fila_prueba(self) -> None:
        idx = self.pruebas_stack.currentIndex()
        d_raw = self._division_e_raw()
        zero_fmt = formatear_lectura_d(0, d_raw) or "0"
        if idx == 0:
            self._updating_ui = True
            self.tbl_mediciones.blockSignals(True)
            try:
                r = self.tbl_mediciones.rowCount()
                self.tbl_mediciones.insertRow(r)
                self._set_row_medicion(r, {"punto": r + 1, "carga_conocida": 0, "indicacion_inicial": 0, "indicacion_final": 0}, d_raw=d_raw)
            finally:
                self.tbl_mediciones.blockSignals(False)
                self._updating_ui = False
        elif idx == 1:
            self._updating_ui = True
            self.tbl_repetibilidad.blockSignals(True)
            try:
                r = self.tbl_repetibilidad.rowCount()
                self.tbl_repetibilidad.insertRow(r)
                for c_i, val in enumerate((str(r + 1), "0", zero_fmt, zero_fmt, zero_fmt, zero_fmt)):
                    it = QTableWidgetItem(val)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c_i in (3, 5):
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.tbl_repetibilidad.setItem(r, c_i, it)
            finally:
                self.tbl_repetibilidad.blockSignals(False)
                self._updating_ui = False
        else:
            if not self.chk_aplica_exc.isChecked():
                self.chk_aplica_exc.setChecked(True)
            self._updating_ui = True
            self.tbl_excentricidad.blockSignals(True)
            try:
                r = self.tbl_excentricidad.rowCount()
                self.tbl_excentricidad.insertRow(r)
                for c_i, val in enumerate((f"Punto {r + 1}", "0", zero_fmt, zero_fmt, zero_fmt, zero_fmt)):
                    it = QTableWidgetItem(val)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c_i in (3, 5):
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.tbl_excentricidad.setItem(r, c_i, it)
            finally:
                self.tbl_excentricidad.blockSignals(False)
                self._updating_ui = False
        self._validar_todas_lecturas_d()
        self._schedule_preview_refresh()

    def _quitar_fila_prueba(self) -> None:
        idx = self.pruebas_stack.currentIndex()
        tbl = (self.tbl_mediciones, self.tbl_repetibilidad, self.tbl_excentricidad)[idx]
        r = tbl.currentRow()
        if r >= 0:
            tbl.removeRow(r)
        elif tbl.rowCount() > 0:
            tbl.removeRow(tbl.rowCount() - 1)
        if idx == 0:
            self._recalcular_nom010_en_vivo()
        else:
            self._sincronizar_max_prima_observaciones(force=False, schedule_preview=False)
            self._schedule_preview_refresh()

    # =========================================================================
    # Payload, Vista Previa PDF Embebida en QThreadPool y Guardado / Aprobación
    # =========================================================================
    def _recolectar_payload(self) -> Dict[str, Any]:
        payload = dict(self._current_data)
        payload.update({
            "cliente_nombre": self.ed_cliente.text().strip(),
            "cliente_direccion": self.ed_direccion.text().strip(),
            "folio_os": self.ed_folio_os.text().strip(),
            "fecha_servicio": parsear_fecha_iso(self.ed_fecha.text().strip()) or date.today().isoformat(),
            "fecha_proximo_servicio": parsear_fecha_iso(self.ed_prox_servicio.text().strip()) or "",
            "marca": self.ed_marca.text().strip(),
            "modelo": self.ed_modelo.text().strip(),
            "numero_serie": self.ed_serie.text().strip(),
            "id_instrumento": self.ed_id_eq.text().strip(),
            "ubicacion": self.ed_ubicacion.text().strip(),
            "tipo_instrumento": self.ed_tipo.text().strip(),
            "capacidad_maxima": _safe_float_cell_txt(self.ed_cap.text()) or 0.0,
            "division_e": _safe_float_cell_txt(self.ed_div_e.text()) or 1.0,
            "unidad_medida": self.cmb_unidad.currentText(),
            "clase_exactitud": self.cmb_clase.currentData(),
            "es_multi_intervalo": self.w_intervalos.get_data()["es_multi_intervalo"] if hasattr(self, "w_intervalos") else False,
            "intervalos": self.w_intervalos.get_data()["intervalos"] if hasattr(self, "w_intervalos") else [],
            "intervalos_json": self.w_intervalos.get_data()["intervalos_json"] if hasattr(self, "w_intervalos") else "[]",
            "patrones_utilizados": (pats_sel := self._patrones_seleccionados_objs()),
            "patrones_ids": [int(p["id"]) for p in pats_sel if p.get("id") is not None],
            "patrones_snapshot": [dict(p) for p in pats_sel],
            "metodo_ajuste": self.ed_metodo.text().strip() or DEFAULT_METODO_AJUSTE,
            "norma_aplicable": self.ed_norma.text().strip() or DEFAULT_NORMA_APLICABLE,
            "trazabilidad_nota": self.ed_trazabilidad.text().strip() or DEFAULT_TRAZABILIDAD,
            "mediciones": self._leer_tabla_exactitud(),
            "repetibilidad": self._leer_tabla_subprueba(self.tbl_repetibilidad, "rep"),
            "excentricidad": self._leer_tabla_subprueba(self.tbl_excentricidad, "exc") if self.chk_aplica_exc.isChecked() else [],
            "carga_excentricidad": _safe_float_cell_txt(self.ed_carga_exc_uniforme.text()) if self.chk_aplica_exc.isChecked() else None,
            "aplica_excentricidad": self.chk_aplica_exc.isChecked(),
            "forma_excentricidad": self.cmb_forma_exc.currentData() or "rectangular",
            "motivo_no_excentricidad": (mot_na := str(self.cmb_motivo_no_exc.currentData() or "tolva")) if not self.chk_aplica_exc.isChecked() else "",
            "excentricidad_icono": ("OTRO" if mot_na == "otro" else mot_na.upper()) if not self.chk_aplica_exc.isChecked() else "",
            "excentricidad_otro_especificacion": self.ed_exc_otro_espec.text().strip() if (not self.chk_aplica_exc.isChecked() and mot_na == "otro") else "",
            "aplica_cargas_sustitucion": self.chk_sustitucion.isChecked(),
            "observaciones": self.ed_observaciones.toPlainText().strip(),
        })
        return payload

    def _sync_exc_otro_ui(self, *, prefill_from_tipo: bool = True) -> None:
        if not hasattr(self, "cmb_motivo_no_exc") or not hasattr(self, "ed_exc_otro_espec"):
            return
        is_otro = str(self.cmb_motivo_no_exc.currentData() or "") == "otro"
        self.ed_exc_otro_espec.setVisible(is_otro)
        if is_otro and prefill_from_tipo and not self.ed_exc_otro_espec.text().strip():
            tipo_txt = self.ed_tipo.text().strip()
            if tipo_txt and tipo_txt.lower() not in ("otro", "otro (especificar)"):
                self.ed_exc_otro_espec.setText(tipo_txt)
        if hasattr(self, "lbl_no_aplica_exc"):
            if is_otro:
                self.lbl_no_aplica_exc.setText(
                    "En el PDF NO se dibujará ícono y se mostrará la leyenda: "
                    "«Instrumento no apto para realizar prueba de excentricidad debido a su figura geométrica.»"
                )
            else:
                self.lbl_no_aplica_exc.setText(
                    "En el PDF se mostrará el gráfico vectorial del instrumento seleccionado indicando que no aplica prueba de excentricidad."
                )

    def _on_motivo_no_exc_changed(self) -> None:
        self._sync_exc_otro_ui(prefill_from_tipo=True)
        self._schedule_preview_refresh()

    def _schedule_preview_refresh(self, *_args: Any, delay_ms: Optional[int] = None) -> None:
        if self._updating_ui:
            return
        self._ws_dirty = True
        eff_delay = parsear_int_seguro(delay_ms, 600)
        self._preview_timer.start(max(50, eff_delay if eff_delay is not None else 600))

    def _trigger_preview_now(self, *, force_refresh: bool = False) -> None:
        if not self._current_data and not self.ed_folio_os.text().strip():
            return
        payload = self._recolectar_payload()
        self._preview_seq += 1
        self.lbl_preview_status.setText("Renderizando vista previa PDF (2 páginas)...")
        self.lbl_preview_status.setVisible(True)
        QThreadPool.globalInstance().start(
            _PdfPreviewWorker(
                self._preview_seq,
                payload,
                max(1.2, self._preview_scale),
                self._bridge,
                repo=self._repo,
                informe_id=self._current_id,
                estado=str(payload.get("estado") or ""),
                updated_at=str(self._current_data.get("updated_at") or ""),
                force_refresh=bool(force_refresh),
            )
        )

    def _on_preview_done(self, seq: int, pdf_bytes: bytes, qimages: list) -> None:
        if seq != self._preview_seq:
            return
        self._last_pdf_bytes = pdf_bytes
        self._last_qimages = qimages or []
        self.lbl_preview_status.setVisible(False)
        self._render_preview_pixmaps()
        self._sync_action_buttons_by_state_and_role()

    def _on_preview_err(self, seq: int, msg: str) -> None:
        if seq != self._preview_seq:
            return
        self.lbl_preview_status.setText(f"No se pudo renderizar preview: {msg}")
        self.lbl_preview_status.setVisible(True)

    def _render_preview_pixmaps(self) -> None:
        sheets = (self.lbl_page_1, self.lbl_page_2)
        if not self._last_qimages:
            for sh in sheets:
                sh.clear()
                sh.setVisible(False)
            return
        vp_w = max(360, self.preview_scroll.viewport().width() - 36)
        for idx, sh in enumerate(sheets):
            if idx < len(self._last_qimages):
                qimg = self._last_qimages[idx]
                pix = QPixmap.fromImage(qimg)
                if self._fit_width:
                    pix = pix.scaledToWidth(vp_w, Qt.TransformationMode.SmoothTransformation)
                else:
                    target_w = max(280, int(540 * self._preview_scale / 1.45))
                    pix = pix.scaledToWidth(target_w, Qt.TransformationMode.SmoothTransformation)
                sh.setPixmap(pix)
                sh.setVisible(True)
            else:
                sh.clear()
                sh.setVisible(False)

    def _sync_zoom_label(self) -> None:
        if hasattr(self, "btn_zoom_100") and self.btn_zoom_100 is not None:
            if getattr(self, "_fit_width", True):
                self.btn_zoom_100.setText("100%")
            else:
                pct = max(40, int(round(self._preview_scale / 1.45 * 100)))
                self.btn_zoom_100.setText(f"{pct}%")

    def eventFilter(self, obj, event) -> bool:
        if (
            hasattr(self, "preview_scroll")
            and self.preview_scroll is not None
            and obj is self.preview_scroll.viewport()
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
        self._render_preview_pixmaps()

    def _zoom_100(self) -> None:
        self._fit_width = False
        self._preview_scale = 1.45
        self._sync_zoom_label()
        self._render_preview_pixmaps()

    def _zoom_ajustar_ancho(self) -> None:
        self._fit_width = True
        self._sync_zoom_label()
        self._render_preview_pixmaps()

    def _guardar_informe(self, enviar_a_revision: bool = False) -> Optional[Dict[str, Any]]:
        if hasattr(self, "w_intervalos") and self.w_intervalos.is_multi_intervalo():
            ok_iv, err_iv, _norm_iv = self.w_intervalos.validate()
            if not ok_iv:
                QMessageBox.warning(self, "Intervalos múltiples inválidos", err_iv)
                return None
        if enviar_a_revision:
            if not self._verificar_patrones_obligatorios():
                return None
            invalidos = self._validar_todas_lecturas_d()
            if invalidos > 0:
                d_raw = self._division_e_raw()
                unidad = self.cmb_unidad.currentText()
                QMessageBox.warning(
                    self,
                    "Lecturas fuera de división d",
                    f"No se puede enviar a revisión porque hay {invalidos} lectura(s) que no son múltiplo "
                    f"de la división d = {d_raw} {unidad}.\n\n"
                    "Las celdas inválidas están marcadas en rojo; corrígelas o usa 'Guardar Borrador'.",
                )
                return None
        payload = self._recolectar_payload()
        if not payload["cliente_nombre"] or not payload["folio_os"]:
            QMessageBox.warning(self, "Campos requeridos", "Selecciona o captura primero Cliente y Folio OS.")
            return None
        try:
            user = getattr(session, "username", None) or getattr(session, "nombre_completo", None) or "Desktop"
            saved = self._repo.guardar_informe(
                payload,
                informe_id=self._current_id,
                usuario_actual=user,
                enviar_a_revision=enviar_a_revision,
            )
            if saved.get("id"):
                try:
                    from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
                    GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(f"INF:{int(saved['id'])}:")
                except Exception:
                    pass
            self._last_pdf_bytes = None
            self._cargar_en_formulario(saved)
            self.recargar_todo()
            self._trigger_preview_now(force_refresh=True)
            fol_res = str(saved.get("numero_informe") or "").strip()
            msg = (
                f"Informe {fol_res} enviado a Revisión (folio bloqueado)."
                if enviar_a_revision
                else (
                    f"Borrador guardado ({fol_res} bloqueado)."
                    if fol_res
                    else "Borrador guardado (pendiente de folio)."
                )
            )
            show_toast(self, msg, level="success")
            return saved
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"No se pudo guardar el informe:\n{exc}")
            return None

    def _devolver_a_correccion(self) -> None:
        if not self._current_id:
            return
        rol = str(getattr(session, "role", "") or getattr(session, "rol", "") or "")
        if not puede_revisar_informe(rol):
            QMessageBox.warning(self, "Acceso restringido", "Solo Administrador, Recepción o Logística pueden devolver un informe.")
            return
        nota, ok = QInputDialog.getText(
            self,
            "Devolver a Corrección",
            "Indica el motivo o ajuste necesario para devolver a Borrador:",
        )
        if not ok or not nota.strip():
            return
        try:
            updated = self._repo.devolver_a_correccion(self._current_id, nota.strip(), rol)
            try:
                from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
                GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(f"INF:{int(self._current_id)}:")
            except Exception:
                pass
            self._last_pdf_bytes = None
            self._cargar_en_formulario(updated)
            self.recargar_todo()
            self._trigger_preview_now(force_refresh=True)
            show_toast(self, "Informe devuelto a Borrador con nota de corrección.", level="warning")
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"No se pudo devolver el informe:\n{exc}")

    def _aprobar_y_firmar(self) -> None:
        rol = str(getattr(session, "role", "") or getattr(session, "rol", "") or "")
        if not puede_revisar_informe(rol):
            QMessageBox.warning(
                self,
                "Acceso restringido",
                "Solo Administrador, Recepción o Logística pueden aprobar y estampar su firma en el PDF.",
            )
            return
        if not self._verificar_patrones_obligatorios():
            return
        if not self._current_id:
            saved = self._guardar_informe(enviar_a_revision=True)
            if not saved:
                return
        uid = getattr(session, "id_tecnico", None) or getattr(session, "user_id", None)
        if not uid:
            QMessageBox.warning(self, "Sesión", "No se identificó el usuario autenticado para estampar su firma.")
            return
        try:
            updated = self._repo.revisar_y_firmar_informe(int(self._current_id), int(uid), rol)
            try:
                from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
                GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(f"INF:{int(self._current_id)}:")
            except Exception:
                pass
            self._last_pdf_bytes = None
            self._cargar_en_formulario(updated)
            self.recargar_todo()
            self._trigger_preview_now(force_refresh=True)
            show_toast(
                self,
                f"Informe {updated.get('numero_informe')} APROBADO con firma de {updated.get('reviso_nombre')}.",
                level="success",
            )
        except SinFirmaRevisorError as exc:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Firma requerida para aprobar")
            box.setText(str(exc))
            box.setInformativeText(
                "Puedes enviar la solicitud a tu Tablet Android para firmar ahí y sincronizar "
                "automáticamente, o abrir la pestaña «Mi Firma» en esta PC."
            )
            btn_tablet = box.addButton("Enviar solicitud a la Tablet", QMessageBox.ButtonRole.AcceptRole)
            btn_mi_firma = box.addButton("Ir a Mi Firma", QMessageBox.ButtonRole.ActionRole)
            box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_mi_firma:
                self.navegar_a.emit("mi_firma")
                return
            if clicked == btn_tablet:
                dlg = EsperandoFirmaTabletDialog(self._repo, parent=self)
                if dlg.exec() == QDialog.DialogCode.Accepted and dlg.firma_lista:
                    try:
                        updated = self._repo.revisar_y_firmar_informe(int(self._current_id), int(uid), rol)
                        try:
                            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
                            GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(f"INF:{int(self._current_id)}:")
                        except Exception:
                            pass
                        self._last_pdf_bytes = None
                        self._cargar_en_formulario(updated)
                        self.recargar_todo()
                        self._trigger_preview_now(force_refresh=True)
                        show_toast(
                            self,
                            f"Firma recibida e Informe {updated.get('numero_informe')} APROBADO.",
                            level="success",
                        )
                    except Exception as exc_retry:
                        QMessageBox.warning(self, "Aprobación y Firma", str(exc_retry))
                elif dlg.ir_a_mi_firma:
                    self.navegar_a.emit("mi_firma")
        except Exception as exc:
            QMessageBox.warning(self, "Aprobación y Firma", str(exc))

    def _abrir_pdf_externo(self) -> None:
        try:
            est_norm = normalizar_estado_informe(self._current_data.get("estado"))
            if self._last_pdf_bytes:
                pdf_bytes = self._last_pdf_bytes
            elif est_norm == ESTADO_APROBADO and self._current_id:
                pdf_bytes, _fn = self._repo.obtener_pdf_bytes(int(self._current_id), no_store=True)
            else:
                pdf_bytes = generar_pdf_informe_ajuste(self._recolectar_payload())
            from services.folio_2027_service import sanitizar_folio_archivo
            num = sanitizar_folio_archivo(self._current_data.get("numero_informe") or "BORRADOR")
            fol = sanitizar_folio_archivo(self._current_data.get("folio_os") or "OS")
            out_dir = os.path.join(tempfile.gettempdir(), "Pesa_Informes")
            os.makedirs(out_dir, exist_ok=True)
            fname = f"Informe_Ajuste_{num}_{fol}.pdf".replace(" ", "_")
            fpath = os.path.join(out_dir, fname)
            with open(fpath, "wb") as f:
                f.write(pdf_bytes)
            QDesktopServices.openUrl(QUrl.fromLocalFile(fpath))
        except Exception as exc:
            QMessageBox.warning(self, "PDF", f"No se pudo abrir el PDF:\n{exc}")

    def _descargar_pdf_aprobado(self) -> None:
        try:
            if self._current_id:
                pdf_bytes, fname = self._repo.obtener_pdf_bytes(int(self._current_id))
            else:
                from services.folio_2027_service import sanitizar_folio_archivo
                pdf_bytes = generar_pdf_informe_ajuste(self._recolectar_payload())
                num_s = sanitizar_folio_archivo(self._current_data.get("numero_informe", "P"))
                fname = f"Informe_Ajuste_{num_s}.pdf"
            dest, _ = QFileDialog.getSaveFileName(self, "Guardar PDF Aprobado", fname, "PDF (*.pdf)")
            if not dest:
                return
            with open(dest, "wb") as f:
                f.write(pdf_bytes)
            show_toast(self, f"PDF guardado en {os.path.basename(dest)}", level="success")
        except Exception as exc:
            QMessageBox.warning(self, "Descargar PDF", f"No se pudo guardar el PDF:\n{exc}")

    def _set_ws_view_mode(self, mode: str) -> None:
        m = mode if mode in ("split", "form", "pdf") else "split"
        self._ws_view_mode = m
        for mk, btn in getattr(self, "_ws_view_btns", {}).items():
            btn.setChecked(mk == m)
        if hasattr(self, "editor_tabs") and hasattr(self, "preview_panel"):
            if m == "split":
                self.editor_tabs.setVisible(True)
                self.preview_panel.setVisible(True)
                self.ws_splitter.setSizes([600, 560])
            elif m == "form":
                self.editor_tabs.setVisible(True)
                self.preview_panel.setVisible(False)
            elif m == "pdf":
                self.editor_tabs.setVisible(False)
                self.preview_panel.setVisible(True)

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens

        is_compact = (profile == ResponsiveProfile.COMPACT)
        is_uw = (profile == ResponsiveProfile.ULTRAWIDE)
        tokens = get_density_tokens(profile)
        p = tokens["page_pad"]

        if hasattr(self, "_bandeja_lay") and self._bandeja_lay is not None:
            self._bandeja_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._bandeja_lay.setSpacing(6 if is_compact else 12)
        if hasattr(self, "lbl_sub") and self.lbl_sub is not None:
            self.lbl_sub.setVisible(not is_compact)
        if hasattr(self, "_ws_lay") and self._ws_lay is not None:
            self._ws_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._ws_lay.setSpacing(6 if is_compact else 10)
        if hasattr(self, "_ws_topbar_lay") and self._ws_topbar_lay is not None:
            self._ws_topbar_lay.setContentsMargins(8 if is_compact else 12, 6 if is_compact else 8, 8 if is_compact else 12, 6 if is_compact else 8)
            self._ws_topbar_lay.setSpacing(6 if is_compact else 8)
        if hasattr(self, "_lote_detail_card") and self._lote_detail_card is not None:
            self._lote_detail_card.setMinimumWidth(300 if is_compact else 370)
        if hasattr(self, "_lotes_splitter") and self._lotes_splitter is not None:
            self._lotes_splitter.setSizes([660, 420] if is_compact else [720, 520])
        if hasattr(self, "ws_splitter") and self.ws_splitter is not None and self._ws_view_mode == "split":
            self.ws_splitter.setSizes([580, 560] if is_compact else [660, 610])
        max_form = 1120 if is_uw else 16777215
        for sub_w in (
            getattr(self, "_equipo_scroll_inner", None),
            getattr(self, "_patrones_scroll_inner", None),
            getattr(self, "_pruebas_scroll_inner", None),
        ):
            if sub_w is not None:
                sub_w.setMaximumWidth(max_form)


def _safe_float_cell_txt(raw: str) -> Optional[float]:
    s = str(raw or "").strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except Exception:
        return None
