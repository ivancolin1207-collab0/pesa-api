# -*- coding: utf-8 -*-
"""
admin_alertas_dialog.py — Centro de Pendientes de Envío ("OS Concluidas sin Enviar")
y modal de envío directo al cliente (Exclusivo rol ADMIN, Apple/Linear Claro y Oscuro).

Opera 100% en QThreadPool (API Render / PostgreSQL fallback) sin bloquear el hilo UI.
"""
from __future__ import annotations

import logging
import os
import pathlib
import subprocess
import sys
import tempfile
from typing import Any, Optional

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

_RECEPCION_EMAIL = "recepcion@basculaspesa.com.mx"


def _theme_tokens() -> tuple[bool, dict[str, str]]:
    is_dark = False
    try:
        from ui.theme import PALETTE, theme_manager
        is_dark = bool(getattr(theme_manager, "is_dark", False))
        p = dict(PALETTE)
    except Exception:
        p = {
            "canvas": "#F5F5F7",
            "surface": "#FFFFFF",
            "surface_elevated": "#F8FAFC",
            "surface_muted": "#F2F2F7",
            "border": "#E5E7EB",
            "text_primary": "#1D1D1F",
            "text_secondary": "#6E6E73",
            "brand": "#C8102E",
            "brand_hover": "#A60D26",
            "dot_red": "#C8102E",
            "dot_amber": "#D97706",
            "dot_green": "#16A34A",
        }
    return is_dark, p


def _fetch_alertas_payload_sync(
    *, dias_ventana: int = 30, minutos_gracia: int = 30, tecnico: str = ""
) -> dict[str, Any]:
    from services.api_client import api_client

    if api_client.should_use_api():
        return api_client.get_admin_alertas_os_sin_enviar(
            dias_ventana=dias_ventana,
            minutos_gracia=minutos_gracia,
            tecnico=tecnico,
        )

    try:
        from database.connection import db_pool
        from services.admin_alertas_service import consultar_alertas_os_sin_enviar_pg_sync

        if db_pool and db_pool.is_pool_ready():
            conn = db_pool.get_connection()
            try:
                return consultar_alertas_os_sin_enviar_pg_sync(
                    conn,
                    dias_ventana=dias_ventana,
                    minutos_gracia=minutos_gracia,
                    tecnico=tecnico,
                )
            finally:
                db_pool.release_connection(conn)
    except Exception as exc_pg:
        logger.debug("[ALERTAS] Fallback API Render tras fallo PG local: %s", exc_pg)

    return api_client.get_admin_alertas_os_sin_enviar(
        dias_ventana=dias_ventana,
        minutos_gracia=minutos_gracia,
        tecnico=tecnico,
    )


def _download_pdf_temp_sync(folio: str) -> str:
    clean = str(folio or "").strip()
    if not clean:
        raise RuntimeError("Folio inválido.")
    from urllib.parse import quote
    from services.api_client import api_client
    from services.folio_2027_service import sanitizar_folio_archivo

    temp_dir = pathlib.Path(tempfile.gettempdir()) / "Pesa_PDFs"
    temp_dir.mkdir(parents=True, exist_ok=True)
    target = temp_dir / f"{sanitizar_folio_archivo(clean)}.pdf"
    q_clean = quote(clean, safe="")

    for r_path in (
        f"/api/v1/os/{q_clean}/pdf",
        f"/api/v1/ordenes/{q_clean}/pdf",
        f"/api/recepcion/descargar/pdf/{q_clean}",
    ):
        try:
            resp = api_client.get(
                r_path,
                headers={"Accept": "application/pdf", "Cache-Control": "no-cache, no-store"},
                timeout=(10.0, 40.0),
                retries=0,
            )
            data = getattr(resp, "content", b"") or b""
            if getattr(resp, "status_code", 0) == 200 and data.startswith(b"%PDF") and len(data) > 400:
                tmp_file = target.with_suffix(".pdf.tmp")
                tmp_file.write_bytes(data)
                os.replace(str(tmp_file), str(target))
                return str(target)
        except Exception:
            continue

    raise RuntimeError(f"No se pudo descargar el PDF de {clean} desde Render.")


class _AlertasDlgSignals(QObject):
    loaded = pyqtSignal(int, object, str)
    sent = pyqtSignal(object, str)
    marked = pyqtSignal(object, str)
    pdf_ready = pyqtSignal(str, str, str)


class _LoadAlertasWorker(QRunnable):
    def __init__(self, seq: int, bridge: _AlertasDlgSignals, dias: int, gracia: int, tecnico: str) -> None:
        super().__init__()
        self._seq = seq
        self._bridge = bridge
        self._dias = dias
        self._gracia = gracia
        self._tecnico = tecnico

    def run(self) -> None:
        try:
            data = _fetch_alertas_payload_sync(
                dias_ventana=self._dias,
                minutos_gracia=self._gracia,
                tecnico=self._tecnico,
            )
            err = ""
        except Exception as exc:
            data = None
            err = str(exc) or exc.__class__.__name__
        try:
            self._bridge.loaded.emit(self._seq, data, err)
        except RuntimeError:
            pass


class _EnviarCorreoWorker(QRunnable):
    def __init__(
        self,
        bridge: _AlertasDlgSignals,
        folios: list[str],
        para: str,
        cc_adicional: str,
        asunto: str,
        mensaje: str,
    ) -> None:
        super().__init__()
        self._bridge = bridge
        self._folios = folios
        self._para = para
        self._cc_adicional = cc_adicional
        self._asunto = asunto
        self._mensaje = mensaje

    def run(self) -> None:
        try:
            from services.api_client import api_client

            res = api_client.enviar_admin_alertas_os(
                folios=self._folios,
                para=self._para,
                cc_adicional=self._cc_adicional,
                asunto=self._asunto,
                mensaje=self._mensaje,
            )
            err = ""
        except Exception as exc:
            res = None
            err = str(exc) or exc.__class__.__name__
        try:
            self._bridge.sent.emit(res, err)
        except RuntimeError:
            pass


class _MarcarExternoWorker(QRunnable):
    def __init__(self, bridge: _AlertasDlgSignals, folios: list[str], nota: str) -> None:
        super().__init__()
        self._bridge = bridge
        self._folios = folios
        self._nota = nota

    def run(self) -> None:
        try:
            from services.api_client import api_client

            res = api_client.marcar_externo_admin_alertas_os(folios=self._folios, nota=self._nota)
            err = ""
        except Exception as exc:
            res = None
            err = str(exc) or exc.__class__.__name__
        try:
            self._bridge.marked.emit(res, err)
        except RuntimeError:
            pass


class _VerPdfWorker(QRunnable):
    def __init__(self, bridge: _AlertasDlgSignals, folio: str) -> None:
        super().__init__()
        self._bridge = bridge
        self._folio = folio

    def run(self) -> None:
        try:
            path = _download_pdf_temp_sync(self._folio)
            err = ""
        except Exception as exc:
            path = ""
            err = str(exc) or exc.__class__.__name__
        try:
            self._bridge.pdf_ready.emit(self._folio, path, err)
        except RuntimeError:
            pass


class EnviarAlertaOsDialog(QDialog):
    """Modal limpio Apple/Linear para enviar una OS o Lote pendiente con CC a Recepción."""

    def __init__(self, item: dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._item = dict(item or {})
        self._folios: list[str] = [str(f).strip() for f in (self._item.get("folios") or []) if str(f or "").strip()]
        self._sending = False
        self._resultado: Optional[dict[str, Any]] = None
        self._signals = _AlertasDlgSignals(self)
        self._signals.sent.connect(self._on_send_done)

        self.setWindowTitle("Enviar OS Concluida al Cliente")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 700, 590)
        except Exception:
            self.setMinimumSize(650, 560)
            self.resize(700, 610)

        self._build_ui()
        self.apply_theme()

    @property
    def resultado_envio(self) -> Optional[dict[str, Any]]:
        return self._resultado

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        tipo = str(self._item.get("tipo") or "INDIVIDUAL").upper()
        n_docs = len(self._folios)
        cliente = str(self._item.get("cliente") or "Cliente").strip()
        tecnico = str(self._item.get("tecnico") or "Sin asignar").strip()
        folios_res = str(self._item.get("folios_resumen") or ", ".join(self._folios)).strip()

        self._lbl_title = QLabel(
            f"Enviar {'Lote' if tipo == 'LOTE' else 'Orden'} ({n_docs} documento{'s' if n_docs != 1 else ''})"
        )
        self._lbl_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(self._lbl_title)

        self._lbl_sub = QLabel(f"{cliente}  ·  Técnico: {tecnico}  ·  {folios_res}")
        self._lbl_sub.setWordWrap(True)
        root.addWidget(self._lbl_sub)

        lbl_adj = QLabel(f"Documentos PDF a adjuntar ({n_docs}):")
        lbl_adj.setStyleSheet("font-size: 12px; font-weight: 600;")
        root.addWidget(lbl_adj)

        self._list_docs = QListWidget()
        self._list_docs.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._list_docs.setFixedHeight(112 if n_docs > 2 else 74)
        detalles = self._item.get("ordenes_detalle") or []
        if detalles:
            for det in detalles:
                fol = str(det.get("folio") or "")
                id_eq = str(det.get("id_instrumento") or "").strip()
                cca = str(det.get("cca_anotado") or "").strip()
                arch = str(det.get("nombre_archivo_sugerido") or f"{fol}.pdf")
                extras = [x for x in (f"ID: {id_eq}" if id_eq else "", f"CCA: {cca}" if cca else "") if x]
                line = f"{fol}" + (f"  ({' · '.join(extras)})" if extras else "") + f"  →  {arch}"
                it = QListWidgetItem(line)
                self._list_docs.addItem(it)
        else:
            for f in self._folios:
                self._list_docs.addItem(QListWidgetItem(f"{f}.pdf"))
        root.addWidget(self._list_docs)

        lbl_para = QLabel("Para (Correo del cliente) *")
        lbl_para.setStyleSheet("font-size: 12px; font-weight: 600;")
        root.addWidget(lbl_para)

        self._inp_para = QLineEdit(str(self._item.get("correo_cliente_sugerido") or "").strip())
        self._inp_para.setPlaceholderText("cliente@empresa.com, copia@empresa.com")
        self._inp_para.setFixedHeight(36)
        root.addWidget(self._inp_para)

        cc_row = QHBoxLayout()
        cc_row.setContentsMargins(0, 0, 0, 0)
        cc_row.setSpacing(10)

        self._badge_cc = QLabel(f"CC automático: {_RECEPCION_EMAIL}")
        self._badge_cc.setFixedHeight(30)
        self._badge_cc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cc_row.addWidget(self._badge_cc, 0)

        self._inp_cc_extra = QLineEdit()
        self._inp_cc_extra.setPlaceholderText("CC adicional opcional (separado por comas)")
        self._inp_cc_extra.setFixedHeight(34)
        cc_row.addWidget(self._inp_cc_extra, 1)
        root.addLayout(cc_row)

        lbl_asunto = QLabel("Asunto")
        lbl_asunto.setStyleSheet("font-size: 12px; font-weight: 600;")
        root.addWidget(lbl_asunto)

        default_asunto = (
            f"Orden de Servicio {folios_res} - {cliente} | Básculas PESA"
            if n_docs == 1
            else f"Órdenes de Servicio {folios_res} - {cliente} | Básculas PESA"
        )
        self._inp_asunto = QLineEdit(default_asunto)
        self._inp_asunto.setFixedHeight(36)
        root.addWidget(self._inp_asunto)

        lbl_msg = QLabel("Mensaje adicional (opcional)")
        lbl_msg.setStyleSheet("font-size: 12px; font-weight: 600;")
        root.addWidget(lbl_msg)

        self._inp_msg = QPlainTextEdit()
        self._inp_msg.setPlaceholderText("Mensaje opcional para acompañar la tabla oficial de documentos...")
        self._inp_msg.setFixedHeight(84)
        root.addWidget(self._inp_msg)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 4, 0, 0)
        bottom.setSpacing(10)

        self._lbl_status = QLabel("")
        self._lbl_status.setWordWrap(True)
        bottom.addWidget(self._lbl_status, 1)

        self._btn_cancel = QPushButton("Cancelar")
        self._btn_cancel.setFixedHeight(36)
        self._btn_cancel.setMinimumWidth(104)
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self._btn_cancel)

        self._btn_send = QPushButton("Enviar correo")
        self._btn_send.setProperty("pesa_skip_qss_adapt", True)
        self._btn_send.setFixedHeight(36)
        self._btn_send.setMinimumWidth(148)
        self._btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_send.clicked.connect(self._on_send_clicked)
        bottom.addWidget(self._btn_send)

        root.addLayout(bottom)

    def apply_theme(self) -> None:
        is_dark, p = _theme_tokens()
        bg = p.get("surface", "#FFFFFF")
        elev = p.get("surface_elevated", "#F8FAFC")
        brd = p.get("border", "#E5E7EB")
        tp = p.get("text_primary", "#1D1D1F")
        ts = p.get("text_secondary", "#6E6E73")
        inp_bg = "#2C2C2E" if is_dark else "#FFFFFF"

        self.setStyleSheet(
            f"QDialog {{ background-color: {bg}; color: {tp}; }}"
            f"QLabel {{ color: {tp}; background: transparent; }}"
            f"QLineEdit, QPlainTextEdit, QListWidget {{"
            f" background-color: {inp_bg}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 7px; padding: 6px 10px; font-size: 12.5px; }}"
        )
        self._lbl_sub.setStyleSheet(f"color: {ts}; font-size: 12.5px; background: transparent;")
        self._badge_cc.setStyleSheet(
            f"background-color: {elev}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 6px; padding: 0 10px; font-size: 11.5px; font-weight: 600;"
        )
        self._lbl_status.setStyleSheet(f"color: {ts}; font-size: 12px; background: transparent;")
        self._btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {elev}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 7px; font-size: 12.5px; font-weight: 600; padding: 0 14px; }}"
            f"QPushButton:hover {{ border-color: {ts}; }}"
        )
        self._btn_send.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none;"
            " border-radius: 7px; font-size: 12.5px; font-weight: 700; padding: 0 16px; }"
            "QPushButton:hover { background: #A60D26; }"
            "QPushButton:disabled { background: #9CA3AF; color: #FFFFFF; }"
        )

    def _on_send_clicked(self) -> None:
        if self._sending:
            return
        para = self._inp_para.text().strip()
        if "@" not in para:
            QMessageBox.warning(self, "Correo inválido", "Captura al menos un correo válido en 'Para'.")
            return
        self._sending = True
        self._btn_send.setEnabled(False)
        self._btn_cancel.setEnabled(False)
        self._btn_send.setText("Enviando...")
        self._lbl_status.setText("Enviando PDF(s) y copiando a Recepción...")
        worker = _EnviarCorreoWorker(
            self._signals,
            folios=self._folios,
            para=para,
            cc_adicional=self._inp_cc_extra.text().strip(),
            asunto=self._inp_asunto.text().strip(),
            mensaje=self._inp_msg.toPlainText().strip(),
        )
        QThreadPool.globalInstance().start(worker)

    def _on_send_done(self, res: object, err: str) -> None:
        self._sending = False
        self._btn_send.setEnabled(True)
        self._btn_cancel.setEnabled(True)
        self._btn_send.setText("Enviar correo")
        if err or not isinstance(res, dict) or not res.get("ok"):
            self._lbl_status.setText("Error al enviar.")
            QMessageBox.critical(self, "Error al enviar correo", err or "No se pudo completar el envío.")
            return
        self._resultado = res
        self._lbl_status.setText("Correo enviado correctamente.")
        self.accept()


class AdminAlertasEnvioDialog(QDialog):
    """Centro ADMIN 'OS Concluidas sin Enviar' (Lotes + Individuales, filtros y envío directo)."""

    alertas_actualizadas = pyqtSignal(dict)

    _ROW_H = 58
    _COL_TIPO = 0
    _COL_CLIENTE = 1
    _COL_TECNICO = 2
    _COL_RETRASO = 3
    _COL_ACCIONES = 4

    def __init__(self, initial_payload: Optional[dict[str, Any]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._payload: dict[str, Any] = dict(initial_payload or {})
        self._items: list[dict[str, Any]] = []
        self._load_seq = 0
        self._signals = _AlertasDlgSignals(self)
        self._signals.loaded.connect(self._on_loaded)
        self._signals.marked.connect(self._on_marked_done)
        self._signals.pdf_ready.connect(self._on_pdf_ready)

        self.setWindowTitle("Centro de Pendientes — OS Concluidas sin Enviar")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 1080, 640)
        except Exception:
            self.setMinimumSize(970, 580)
            self.resize(1100, 660)

        self._build_ui()
        self.apply_theme()

        try:
            from ui.theme import theme_manager
            theme_manager.subscribe(self._on_theme_changed)
        except Exception:
            pass

        if self._payload:
            self._render_payload(self._payload)
        self.recargar_alertas()

    def _on_theme_changed(self, _is_dark: bool) -> None:
        self.apply_theme()

    def closeEvent(self, event) -> None:
        try:
            from ui.theme import theme_manager
            theme_manager.unsubscribe(self._on_theme_changed)
        except Exception:
            pass
        super().closeEvent(event)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        # Cabecera
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._lbl_title = QLabel("OS Concluidas sin Enviar")
        self._lbl_title.setStyleSheet("font-size: 18px; font-weight: 700;")
        self._lbl_sub = QLabel("Órdenes y lotes finalizados con PDF listo cuyo correo aún no se ha enviado al cliente.")
        title_col.addWidget(self._lbl_title)
        title_col.addWidget(self._lbl_sub)
        hdr.addLayout(title_col, 1)

        self._badge_resumen = QLabel("0 pendientes")
        self._badge_resumen.setFixedHeight(30)
        self._badge_resumen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addWidget(self._badge_resumen)
        root.addLayout(hdr)

        # Chips resumen por técnico
        self._chips_frame = QFrame()
        self._chips_lay = QHBoxLayout(self._chips_frame)
        self._chips_lay.setContentsMargins(0, 0, 0, 0)
        self._chips_lay.setSpacing(8)
        self._chips_lay.addStretch()
        self._chips_frame.setVisible(False)
        root.addWidget(self._chips_frame)

        # Barra de filtros
        filt = QHBoxLayout()
        filt.setSpacing(10)

        lbl_tec = QLabel("Técnico:")
        filt.addWidget(lbl_tec)
        self._cmb_tecnico = QComboBox()
        self._cmb_tecnico.addItem("Todos los técnicos", "")
        self._cmb_tecnico.setFixedHeight(34)
        self._cmb_tecnico.setMinimumWidth(190)
        self._cmb_tecnico.currentIndexChanged.connect(lambda _idx: self.recargar_alertas())
        filt.addWidget(self._cmb_tecnico)

        self._chk_recientes = QCheckBox("Incluir cerradas hace < 30 min")
        self._chk_recientes.toggled.connect(lambda _c: self.recargar_alertas())
        filt.addWidget(self._chk_recientes)

        lbl_win = QLabel("Ventana:")
        filt.addWidget(lbl_win)
        self._cmb_ventana = QComboBox()
        self._cmb_ventana.addItem("Últimos 7 días", 7)
        self._cmb_ventana.addItem("Últimos 30 días", 30)
        self._cmb_ventana.addItem("Todo", 0)
        self._cmb_ventana.setCurrentIndex(1)
        self._cmb_ventana.setFixedHeight(34)
        self._cmb_ventana.setMinimumWidth(150)
        self._cmb_ventana.currentIndexChanged.connect(lambda _idx: self.recargar_alertas())
        filt.addWidget(self._cmb_ventana)

        filt.addStretch()

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setFixedHeight(34)
        self._btn_refresh.setMinimumWidth(104)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self.recargar_alertas)
        filt.addWidget(self._btn_refresh)
        root.addLayout(filt)

        # Estado / diagnóstico
        self._lbl_status = QLabel("")
        self._lbl_status.setVisible(False)
        root.addWidget(self._lbl_status)

        # Estado vacío limpio
        self._empty_box = QFrame()
        self._empty_box.setVisible(False)
        eb_lay = QVBoxLayout(self._empty_box)
        eb_lay.setContentsMargins(24, 36, 24, 36)
        eb_lay.setSpacing(6)
        self._lbl_empty_title = QLabel("Todo al corriente")
        self._lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self._lbl_empty_sub = QLabel("No hay órdenes ni lotes concluidos pendientes de envío por correo en esta ventana.")
        self._lbl_empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        eb_lay.addWidget(self._lbl_empty_title)
        eb_lay.addWidget(self._lbl_empty_sub)
        root.addWidget(self._empty_box, 1)

        # Tabla principal
        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels([
            "TIPO / FOLIO(S)",
            "CLIENTE / PLANTA",
            "TÉCNICO",
            "RETRASO",
            "ACCIONES",
        ])
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(False)
        self._table.setShowGrid(False)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(self._COL_TIPO, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(self._COL_CLIENTE, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(self._COL_TECNICO, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(self._COL_RETRASO, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(self._COL_ACCIONES, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(self._COL_TIPO, 224)
        self._table.setColumnWidth(self._COL_TECNICO, 145)
        self._table.setColumnWidth(self._COL_RETRASO, 150)
        self._table.setColumnWidth(self._COL_ACCIONES, 288)
        root.addWidget(self._table, 1)

    def apply_theme(self) -> None:
        is_dark, p = _theme_tokens()
        bg = p.get("surface", "#FFFFFF")
        canvas = p.get("canvas", "#F5F5F7")
        elev = p.get("surface_elevated", "#F8FAFC")
        brd = p.get("border", "#E5E7EB")
        tp = p.get("text_primary", "#1D1D1F")
        ts = p.get("text_secondary", "#6E6E73")
        inp_bg = "#2C2C2E" if is_dark else "#FFFFFF"

        self.setStyleSheet(
            f"QDialog {{ background-color: {canvas}; color: {tp}; }}"
            f"QLabel {{ color: {tp}; background: transparent; }}"
            f"QComboBox {{ background: {inp_bg}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 7px; padding: 4px 10px; font-size: 12.5px; }}"
            f"QCheckBox {{ color: {tp}; font-size: 12.5px; }}"
        )
        self._lbl_sub.setStyleSheet(f"color: {ts}; font-size: 12.5px; background: transparent;")
        self._badge_resumen.setStyleSheet(
            f"background: {elev}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 7px; padding: 0 12px; font-size: 12px; font-weight: 700;"
        )
        self._btn_refresh.setStyleSheet(
            f"QPushButton {{ background: {bg}; color: {tp}; border: 1px solid {brd};"
            f" border-radius: 7px; font-size: 12.5px; font-weight: 600; padding: 0 14px; }}"
            f"QPushButton:hover {{ border-color: {ts}; }}"
        )
        self._empty_box.setStyleSheet(
            f"QFrame {{ background: {bg}; border: 1px solid {brd}; border-radius: 10px; }}"
        )
        self._lbl_empty_sub.setStyleSheet(f"color: {ts}; font-size: 12.5px;")
        self._table.setStyleSheet(
            f"QTableWidget {{ background: {bg}; color: {tp}; border: 1px solid {brd}; border-radius: 10px; }}"
            f"QHeaderView::section {{ background: {elev}; color: {ts}; border: none;"
            f" border-bottom: 1px solid {brd}; padding: 8px 10px; font-size: 11px; font-weight: 700; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {brd}; }}"
        )
        if self._items:
            self._populate_rows()

    def recargar_alertas(self) -> None:
        self._load_seq += 1
        seq = self._load_seq
        dias = int(self._cmb_ventana.currentData() or 0) if self._cmb_ventana.currentData() is not None else 30
        gracia = 0 if self._chk_recientes.isChecked() else 30
        tec = str(self._cmb_tecnico.currentData() or "")
        self._btn_refresh.setEnabled(False)
        self._btn_refresh.setText("Cargando...")
        worker = _LoadAlertasWorker(seq, self._signals, dias, gracia, tec)
        QThreadPool.globalInstance().start(worker)

    def _on_loaded(self, seq: int, data: object, err: str) -> None:
        if seq != self._load_seq:
            return
        self._btn_refresh.setEnabled(True)
        self._btn_refresh.setText("Actualizar")
        if err or not isinstance(data, dict):
            self._lbl_status.setText(f"No se pudo actualizar: {err}")
            self._lbl_status.setStyleSheet("color: #C8102E; font-size: 12px; font-weight: 600;")
            self._lbl_status.setVisible(True)
            return
        self._lbl_status.setVisible(False)
        self._payload = data
        self._render_payload(data)
        try:
            self.alertas_actualizadas.emit(data)
        except Exception:
            pass

    def _render_payload(self, data: dict[str, Any]) -> None:
        resumen = data.get("resumen") or {}
        self._items = list(data.get("items") or [])
        tot_os = int(resumen.get("total_os_sin_enviar") or 0)
        tot_grp = int(resumen.get("total_pendientes_grupos") or len(self._items))
        crit = int(resumen.get("criticas_24h") or 0)

        self._badge_resumen.setText(
            f"{tot_os} OS · {tot_grp} pendiente{'s' if tot_grp != 1 else ''}"
            + (f" · {crit} críticas (≥24h)" if crit > 0 else "")
        )

        # Actualizar combo de técnicos preservando selección
        cur_tec = str(self._cmb_tecnico.currentData() or "")
        self._cmb_tecnico.blockSignals(True)
        self._cmb_tecnico.clear()
        self._cmb_tecnico.addItem("Todos los técnicos", "")
        for t_nom in resumen.get("tecnicos_disponibles") or []:
            self._cmb_tecnico.addItem(str(t_nom), str(t_nom))
        idx = self._cmb_tecnico.findData(cur_tec)
        if idx >= 0:
            self._cmb_tecnico.setCurrentIndex(idx)
        self._cmb_tecnico.blockSignals(False)

        # Renderizar chips por técnico
        while self._chips_lay.count():
            child = self._chips_lay.takeAt(0)
            w = child.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        por_tec = list(resumen.get("por_tecnico") or [])
        is_dark, p = _theme_tokens()
        elev = p.get("surface_elevated", "#F8FAFC")
        brd = p.get("border", "#E5E7EB")
        tp = p.get("text_primary", "#1D1D1F")
        if por_tec:
            for row_t in por_tec[:8]:
                t_name = str(row_t.get("tecnico") or "Sin asignar")
                t_cnt = int(row_t.get("total_os") or 0)
                active = bool(cur_tec and cur_tec.lower() == t_name.lower())
                chip = QPushButton(f"{t_name}: {t_cnt}")
                chip.setProperty("pesa_skip_qss_adapt", True)
                chip.setFixedHeight(26)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                if active:
                    chip.setStyleSheet(
                        "QPushButton { background: #C8102E; color: #FFFFFF; border: none;"
                        " border-radius: 13px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
                    )
                else:
                    chip.setStyleSheet(
                        f"QPushButton {{ background: {elev}; color: {tp}; border: 1px solid {brd};"
                        f" border-radius: 13px; padding: 0 10px; font-size: 11.5px; font-weight: 600; }}"
                        f"QPushButton:hover {{ border-color: #C8102E; }}"
                    )
                chip.clicked.connect(lambda _=False, tn=t_name, act=active: self._filtrar_chip_tecnico("" if act else tn))
                self._chips_lay.addWidget(chip)
            self._chips_lay.addStretch()
            self._chips_frame.setVisible(True)
        else:
            self._chips_frame.setVisible(False)

        self._populate_rows()

    def _filtrar_chip_tecnico(self, tec_name: str) -> None:
        idx = self._cmb_tecnico.findData(tec_name)
        if idx >= 0:
            self._cmb_tecnico.setCurrentIndex(idx)
        else:
            self.recargar_alertas()

    def _populate_rows(self) -> None:
        is_dark, p = _theme_tokens()
        tp = p.get("text_primary", "#1D1D1F")
        ts = p.get("text_secondary", "#6E6E73")
        bg = p.get("surface", "#FFFFFF")
        elev = p.get("surface_elevated", "#F8FAFC")
        brd = p.get("border", "#E5E7EB")

        has_items = len(self._items) > 0
        self._table.setVisible(has_items)
        self._empty_box.setVisible(not has_items)
        if not has_items:
            self._table.setRowCount(0)
            return

        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(self._items))
            for row_idx, item in enumerate(self._items):
                self._table.setRowHeight(row_idx, self._ROW_H)
                tipo = str(item.get("tipo") or "INDIVIDUAL").upper()
                n_os = int(item.get("concluidas_sin_enviar") or len(item.get("folios") or []) or 1)
                folios_res = str(item.get("folios_resumen") or "")
                estado_lote_txt = str(item.get("estado_lote_texto") or "")

                # Col 0: TIPO / FOLIO(S)
                w0 = QWidget()
                w0.setStyleSheet("background: transparent;")
                l0 = QVBoxLayout(w0)
                l0.setContentsMargins(8, 6, 8, 6)
                l0.setSpacing(2)
                top0 = QHBoxLayout()
                top0.setContentsMargins(0, 0, 0, 0)
                top0.setSpacing(6)
                badge_txt = f"LOTE ({n_os} OS)" if tipo == "LOTE" else "INDIVIDUAL"
                lbl_b = QLabel(badge_txt)
                lbl_b.setProperty("pesa_skip_qss_adapt", True)
                if tipo == "LOTE":
                    b_bg, b_fg = ("#2B2338", "#E9D5FF") if is_dark else ("#F3F4F6", "#1F2937")
                else:
                    b_bg, b_fg = ("#23262E", "#E5E7EB") if is_dark else ("#F3F4F6", "#374151")
                lbl_b.setStyleSheet(
                    f"background: {b_bg}; color: {b_fg}; border: 1px solid {brd};"
                    " border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 700;"
                )
                lbl_f = QLabel(folios_res)
                lbl_f.setStyleSheet(f"color: {tp}; font-size: 12px; font-weight: 700; background: transparent;")
                top0.addWidget(lbl_b, 0)
                top0.addWidget(lbl_f, 1)
                l0.addLayout(top0)
                lbl_s0 = QLabel(estado_lote_txt)
                lbl_s0.setStyleSheet(f"color: {ts}; font-size: 11px; background: transparent;")
                l0.addWidget(lbl_s0)
                self._table.setCellWidget(row_idx, self._COL_TIPO, w0)

                # Col 1: CLIENTE / PLANTA
                w1 = QWidget()
                w1.setStyleSheet("background: transparent;")
                l1 = QVBoxLayout(w1)
                l1.setContentsMargins(8, 6, 8, 6)
                l1.setSpacing(2)
                cli = QLabel(str(item.get("cliente") or "Sin cliente"))
                cli.setStyleSheet(f"color: {tp}; font-size: 12px; font-weight: 700; background: transparent;")
                plt_txt = str(item.get("planta") or item.get("servicio") or "—")
                plt = QLabel(plt_txt)
                plt.setStyleSheet(f"color: {ts}; font-size: 11px; background: transparent;")
                l1.addWidget(cli)
                l1.addWidget(plt)
                self._table.setCellWidget(row_idx, self._COL_CLIENTE, w1)

                # Col 2: TÉCNICO
                it_tec = QTableWidgetItem(str(item.get("tecnico") or "Sin asignar"))
                it_tec.setFlags(it_tec.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row_idx, self._COL_TECNICO, it_tec)

                # Col 3: RETRASO
                w3 = QWidget()
                w3.setStyleSheet("background: transparent;")
                l3 = QVBoxLayout(w3)
                l3.setContentsMargins(8, 6, 8, 6)
                l3.setSpacing(2)
                is_crit = str(item.get("severidad") or "").upper() == "CRITICO"
                if is_crit:
                    p_bg = "#3D1820" if is_dark else "#FEE2E2"
                    p_fg = "#FCA5A5" if is_dark else "#B91C1C"
                else:
                    p_bg = "#3B2F13" if is_dark else "#FEF3C7"
                    p_fg = "#FBBF24" if is_dark else "#B45309"
                lbl_ret = QLabel(str(item.get("tiempo_espera_texto") or "Pendiente"))
                lbl_ret.setProperty("pesa_skip_qss_adapt", True)
                lbl_ret.setStyleSheet(
                    f"background: {p_bg}; color: {p_fg}; border-radius: 5px;"
                    " padding: 2px 7px; font-size: 11px; font-weight: 700;"
                )
                lbl_ret.setSizePolicy(lbl_ret.sizePolicy().horizontalPolicy(), lbl_ret.sizePolicy().verticalPolicy())
                lbl_cierre = QLabel(str(item.get("cerrado_at") or "—"))
                lbl_cierre.setStyleSheet(f"color: {ts}; font-size: 10.5px; background: transparent;")
                l3.addWidget(lbl_ret, 0, Qt.AlignmentFlag.AlignLeft)
                l3.addWidget(lbl_cierre)
                self._table.setCellWidget(row_idx, self._COL_RETRASO, w3)

                # Col 4: ACCIONES
                w4 = QWidget()
                w4.setStyleSheet("background: transparent;")
                l4 = QHBoxLayout(w4)
                l4.setContentsMargins(6, 0, 6, 0)
                l4.setSpacing(6)
                l4.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)

                btn_enviar = QPushButton("Enviar ahora")
                btn_enviar.setProperty("pesa_skip_qss_adapt", True)
                btn_enviar.setFixedHeight(30)
                btn_enviar.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_enviar.setStyleSheet(
                    "QPushButton { background: #C8102E; color: #FFFFFF; border: none;"
                    " border-radius: 6px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
                    "QPushButton:hover { background: #A60D26; }"
                )
                btn_enviar.clicked.connect(lambda _=False, it_ref=item: self._on_enviar_ahora(it_ref))

                btn_pdf = QPushButton("Ver PDF")
                btn_pdf.setProperty("pesa_skip_qss_adapt", True)
                btn_pdf.setFixedHeight(30)
                btn_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_pdf.setStyleSheet(
                    f"QPushButton {{ background: {bg}; color: {tp}; border: 1px solid {brd};"
                    f" border-radius: 6px; padding: 0 9px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ border-color: {ts}; background: {elev}; }}"
                )
                btn_pdf.clicked.connect(lambda _=False, b=btn_pdf, it_ref=item: self._on_ver_pdf(b, it_ref))

                btn_ext = QPushButton("Ya enviado")
                btn_ext.setProperty("pesa_skip_qss_adapt", True)
                btn_ext.setFixedHeight(30)
                btn_ext.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_ext.setStyleSheet(
                    f"QPushButton {{ background: {elev}; color: {ts}; border: 1px solid {brd};"
                    f" border-radius: 6px; padding: 0 9px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {tp}; border-color: {ts}; }}"
                )
                btn_ext.clicked.connect(lambda _=False, it_ref=item: self._on_marcar_externo(it_ref))

                l4.addWidget(btn_enviar)
                l4.addWidget(btn_pdf)
                l4.addWidget(btn_ext)
                self._table.setCellWidget(row_idx, self._COL_ACCIONES, w4)
        finally:
            self._table.setUpdatesEnabled(True)

    def _on_enviar_ahora(self, item: dict[str, Any]) -> None:
        dlg = EnviarAlertaOsDialog(item, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                from ui.theme import show_toast
                show_toast(self, f"Correo enviado ({item.get('folios_resumen')}).", level="success")
            except Exception:
                pass
            self.recargar_alertas()

    def _on_ver_pdf(self, btn: QPushButton, item: dict[str, Any]) -> None:
        folios = [str(f).strip() for f in (item.get("folios") or []) if str(f or "").strip()]
        if not folios:
            return
        if len(folios) == 1:
            self._abrir_folio_pdf(folios[0])
            return
        menu = QMenu(btn)
        detalles = {str(d.get("folio") or ""): d for d in (item.get("ordenes_detalle") or [])}
        for f in folios:
            d = detalles.get(f) or {}
            id_eq = str(d.get("id_instrumento") or "").strip()
            lbl = f"{f} — {id_eq}" if id_eq else f
            act = menu.addAction(lbl)
            act.triggered.connect(lambda _=False, fol=f: self._abrir_folio_pdf(fol))
        menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _abrir_folio_pdf(self, folio: str) -> None:
        self._lbl_status.setText(f"Descargando PDF de {folio}...")
        self._lbl_status.setStyleSheet("color: #6E6E73; font-size: 12px;")
        self._lbl_status.setVisible(True)
        QThreadPool.globalInstance().start(_VerPdfWorker(self._signals, folio))

    def _on_pdf_ready(self, folio: str, path: str, err: str) -> None:
        if err or not path:
            self._lbl_status.setVisible(False)
            QMessageBox.warning(self, "PDF no disponible", err or f"No se pudo abrir el PDF de {folio}.")
            return
        self._lbl_status.setVisible(False)
        try:
            if sys.platform == "win32":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.run(["open", path], check=False)
            else:
                subprocess.run(["xdg-open", path], check=False)
        except Exception as exc:
            QMessageBox.information(self, "PDF listo", f"PDF guardado en:\n{path}\n({exc})")

    def _on_marcar_externo(self, item: dict[str, Any]) -> None:
        folios = [str(f).strip() for f in (item.get("folios") or []) if str(f or "").strip()]
        if not folios:
            return
        nota, ok = QInputDialog.getText(
            self,
            "Marcar como enviado por otro medio",
            f"Folios: {item.get('folios_resumen')}\n"
            "Motivo / medio de envío (opcional, ej. 'Enviado por WhatsApp / Outlook'):",
            QLineEdit.EchoMode.Normal,
            "Enviado por WhatsApp / Outlook",
        )
        if not ok:
            return
        self._lbl_status.setText("Registrando envío externo...")
        self._lbl_status.setStyleSheet("color: #6E6E73; font-size: 12px;")
        self._lbl_status.setVisible(True)
        QThreadPool.globalInstance().start(_MarcarExternoWorker(self._signals, folios, str(nota or "").strip()))

    def _on_marked_done(self, res: object, err: str) -> None:
        if err or not isinstance(res, dict) or not res.get("ok"):
            self._lbl_status.setVisible(False)
            QMessageBox.warning(self, "Error", err or "No se pudo marcar como enviado externo.")
            return
        try:
            from ui.theme import show_toast
            show_toast(self, "Marcado como enviado externo.", level="success")
        except Exception:
            pass
        self.recargar_alertas()
