"""
rma_digital_dialog.py — Ventana de Captura Digital para Remisión de Material (RMA)
Servicios PESA

Precarga partidas/refacciones y observaciones desde servidor o SQL/oficina mediante
`services.rma_utils.normalizar_datos_rma`, permite editarlas, capturar receptor
y firmas digitales, previsualizar y guardar en Render / PostgreSQL sin bloquear la UI.
"""
from __future__ import annotations

import base64
import copy
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.rma_utils import normalizar_datos_rma
from ui.dialogs.digital_service_dialog import DrawingCanvas
from ui.theme import PALETTE, repolish_widget, theme_manager

logger = logging.getLogger(__name__)

try:
    from database.connection import db_pool as _db_pool
except ImportError:
    _db_pool = None


class _RmaWorkerSignals(QObject):
    loaded = pyqtSignal(dict)
    saved = pyqtSignal(dict)
    error = pyqtSignal(str)


class _RmaLoadRunnable(QRunnable):
    def __init__(self, folio: str, os_id: int) -> None:
        super().__init__()
        self.folio = folio
        self.os_id = os_id
        self.signals = _RmaWorkerSignals()

    def run(self) -> None:
        data_out: dict[str, Any] = {}
        try:
            from services.api_client import api_client
            if api_client.should_use_api() and self.folio:
                from urllib.parse import quote
                q_fol = quote(str(self.folio or "").strip(), safe="")
                resp = api_client.get(f"/api/v1/desktop/orden/{q_fol}", timeout=(8.0, 20.0), retries=1)
                if getattr(resp, "status_code", 0) == 200:
                    payload = resp.json()
                    if isinstance(payload, dict):
                        data_out = payload
        except Exception as exc_api:
            logger.debug("RmaDigitalDialog load API fallback: %s", exc_api)

        if not data_out and _db_pool and self.folio:
            try:
                with _db_pool.query() as cur:
                    cur.execute(
                        """
                        SELECT os.id, os.folio_os, os.fecha, os.observaciones,
                               os.datos_tecnicos_json, os.nombre_ing, os.puesto_ing,
                               os.firma_cliente_nombre, os.firma_tecnico, os.firma_cliente,
                               COALESCE(c.razon_social, os.cliente, '') AS cliente,
                               COALESCE(cs.direccion, c.direccion, os.ubicacion, '') AS direccion,
                               COALESCE(cs.nombre_sucursal, '') AS sucursal,
                               COALESCE(t.nombre_completo, os.tecnico, '') AS tecnico_nombre,
                               COALESCE(t.firma_digital, '') AS perfil_firma_tecnico
                        FROM ordenes_servicio os
                        LEFT JOIN cat_clientes c ON os.id_cliente = c.id
                        LEFT JOIN cliente_sucursales cs ON os.sucursal_id = cs.id
                        LEFT JOIN cat_tecnicos t ON os.id_tecnico = t.id
                        WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(%s)) OR os.id = %s
                        LIMIT 1
                        """,
                        (self.folio, int(self.os_id or 0)),
                    )
                    row = cur.fetchone()
                    if row:
                        data_out = dict(row)
            except Exception as exc_db:
                logger.debug("RmaDigitalDialog load DB fallback: %s", exc_db)

        self.signals.loaded.emit(data_out)


class _RmaSaveRunnable(QRunnable):
    def __init__(self, folio: str, os_id: int, payload: dict[str, Any]) -> None:
        super().__init__()
        self.folio = folio
        self.os_id = os_id
        self.payload = payload
        self.signals = _RmaWorkerSignals()

    def run(self) -> None:
        try:
            from services.rma_pdf_generator import rma_pdf_generator
            pdf_path = rma_pdf_generator.generate(rma_data=self.payload, force=True)
            pdf_b64 = ""
            if pdf_path and Path(pdf_path).exists():
                pdf_b64 = base64.b64encode(Path(pdf_path).read_bytes()).decode("ascii")

            if _db_pool:
                try:
                    dt_str = json.dumps(self.payload.get("datos_tecnicos_json") or {}, ensure_ascii=False)
                    with _db_pool.transaction() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET estado               = 'COMPLETADA',
                                    estatus              = 'Cerrado',
                                    tipo_documento       = 'RMA',
                                    tipo_servicio        = COALESCE(NULLIF(TRIM(tipo_servicio), ''), 'Remisión de Material'),
                                    observaciones        = COALESCE(NULLIF(TRIM(%s), ''), observaciones),
                                    nombre_ing           = COALESCE(NULLIF(TRIM(%s), ''), nombre_ing),
                                    puesto_ing           = COALESCE(NULLIF(TRIM(%s), ''), puesto_ing),
                                    firma_cliente_nombre = COALESCE(NULLIF(TRIM(%s), ''), firma_cliente_nombre),
                                    firma_tecnico        = COALESCE(NULLIF(%s, ''), firma_tecnico),
                                    firma_tecnico_b64    = COALESCE(NULLIF(%s, ''), firma_tecnico_b64),
                                    firma_cliente        = COALESCE(NULLIF(%s, ''), firma_cliente),
                                    firma_cliente_b64    = COALESCE(NULLIF(%s, ''), firma_cliente_b64),
                                    datos_tecnicos_json  = %s,
                                    pdf_path             = %s,
                                    pdf_b64              = COALESCE(NULLIF(%s, ''), pdf_b64),
                                    pdf_base64           = COALESCE(NULLIF(%s, ''), pdf_base64),
                                    pdf_generado         = TRUE,
                                    has_pdf              = TRUE,
                                    fecha_cierre         = NOW(),
                                    firmado_at           = COALESCE(firmado_at, NOW()),
                                    updated_at           = NOW()
                                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                                """,
                                (
                                    self.payload.get("observaciones") or "",
                                    self.payload.get("nombre_receptor") or "",
                                    self.payload.get("puesto_receptor") or "",
                                    self.payload.get("nombre_receptor") or "",
                                    self.payload.get("firma_tecnico") or "",
                                    self.payload.get("firma_tecnico") or "",
                                    self.payload.get("firma_cliente") or "",
                                    self.payload.get("firma_cliente") or "",
                                    dt_str,
                                    pdf_path,
                                    pdf_b64,
                                    pdf_b64,
                                    self.folio,
                                ),
                            )
                except Exception as exc_db:
                    logger.warning("RmaDigitalDialog DB save warning: %s", exc_db)

            from services.api_client import api_client
            if api_client.should_use_api():
                body_sync = {
                    **self.payload,
                    "nuevo_estado": "COMPLETADA_DIGITAL",
                    "estatus": "Cerrado",
                }
                from urllib.parse import quote
                q_fol = quote(str(self.folio or "").strip(), safe="")
                if pdf_b64:
                    resp_up = api_client.post(
                        f"/api/v1/ordenes/{q_fol}/upload-pdf",
                        json_body={
                            "folio_os": self.folio,
                            "pdf_base64": pdf_b64,
                            "correo_cliente": self.payload.get("correo_cliente") or "",
                            "data": body_sync,
                        },
                        timeout=(12.0, 45.0),
                        retries=0,
                    )
                    if getattr(resp_up, "status_code", 0) not in (200, 201):
                        detail = ""
                        try:
                            detail = str((resp_up.json() or {}).get("detail") or "")
                        except Exception:
                            detail = str(getattr(resp_up, "text", "") or "")[:200]
                        raise RuntimeError(f"Error API Render (HTTP {getattr(resp_up, 'status_code', '?')}): {detail}")
                else:
                    api_client.post(
                        f"/api/v1/os/{q_fol}/sync-data",
                        json_body=body_sync,
                        timeout=(10.0, 30.0),
                        retries=0,
                    )

            self.signals.saved.emit({"ok": True, "folio": self.folio, "pdf_path": pdf_path})
        except Exception as exc:
            logger.exception("Error guardando RMA digital %s: %s", self.folio, exc)
            self.signals.error.emit(str(exc))


class RmaDigitalDialog(QDialog):
    """Formulario digital dedicado para Remisión de Material (RMA- / ENT-RMA-)."""

    captura_guardada = pyqtSignal()
    servicio_completado = pyqtSignal(str)

    def __init__(
        self,
        os_id: int = 0,
        folio: str = "",
        orden_data: Optional[dict] = None,
        parent: Optional[QWidget] = None,
        lote_hermanos: Optional[list[dict]] = None,
        folio_os: Optional[str] = None,
    ) -> None:
        if isinstance(os_id, dict) and orden_data is None:
            orden_data = os_id
            os_id = int(orden_data.get("id") or orden_data.get("os_id") or 0)
            folio = folio or str(orden_data.get("folio_os") or orden_data.get("folio") or orden_data.get("folio_rma") or "")
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._os_id = int(os_id or 0)
        self._folio = str(
            folio
            or folio_os
            or (orden_data or {}).get("folio_os")
            or (orden_data or {}).get("folio_rma")
            or (orden_data or {}).get("folio")
            or "RMA-26-001"
        ).strip()
        self._os_data: dict[str, Any] = dict(orden_data or {})
        self._lote_hermanos: list[dict] = [dict(x) for x in (lote_hermanos or []) if isinstance(x, dict)]
        self.next_sibling_to_open: Optional[dict[str, Any]] = None
        self._active_runnable: Optional[QRunnable] = None

        self.setWindowTitle(f"Remisión de Material ({self._folio}) — RMA DIGITAL")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 1020, 720)
        except Exception:
            self.setMinimumSize(820, 580)
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowCloseButtonHint | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setProperty("canvas", True)

        self._setup_ui()
        self._apply_data_to_ui(self._os_data)
        self.apply_theme(theme_manager.is_dark)
        theme_manager.subscribe(self.apply_theme)

        if self._folio:
            loader = _RmaLoadRunnable(self._folio, self._os_id)
            loader.signals.loaded.connect(self._on_remote_loaded)
            self._active_runnable = loader
            QThreadPool.globalInstance().start(loader)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Cabecera fija
        self._hdr_frame = QFrame()
        self._hdr_frame.setObjectName("rma_hdr_frame")
        hdr_lay = QVBoxLayout(self._hdr_frame)
        hdr_lay.setContentsMargins(20, 14, 20, 12)
        hdr_lay.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self._lbl_title = QLabel(f"Remisión de Material · {self._folio}")
        self._lbl_title.setProperty("role", "pageTitle")
        top_row.addWidget(self._lbl_title, 1)

        self._lbl_prefill_badge = QLabel("Datos prellenados desde oficina — revisa y complementa")
        self._lbl_prefill_badge.setObjectName("rma_prefill_badge")
        self._lbl_prefill_badge.setVisible(False)
        top_row.addWidget(self._lbl_prefill_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr_lay.addLayout(top_row)

        self._lbl_meta = QLabel("Cliente: —   ·   Planta / Dirección: —")
        self._lbl_meta.setProperty("role", "muted")
        self._lbl_meta.setWordWrap(True)
        hdr_lay.addWidget(self._lbl_meta)

        # Barra de hermanos si viene de un Lote Mixto / Lote con varios documentos
        if len(self._lote_hermanos) > 1:
            sib_row = QHBoxLayout()
            sib_row.setSpacing(6)
            lbl_sib = QLabel("Documentos del lote:")
            lbl_sib.setProperty("role", "hint")
            sib_row.addWidget(lbl_sib)
            for sib in self._lote_hermanos:
                fol_s = str(sib.get("folio_os") or sib.get("folio") or "").strip()
                if not fol_s:
                    continue
                btn_s = QPushButton(fol_s)
                btn_s.setCursor(Qt.CursorShape.PointingHandCursor)
                if fol_s.upper() == self._folio.upper():
                    btn_s.setEnabled(False)
                    btn_s.setProperty("activeSibling", True)
                else:
                    btn_s.clicked.connect(lambda _chk=False, s_dict=dict(sib): self._switch_to_sibling(s_dict))
                sib_row.addWidget(btn_s)
            sib_row.addStretch()
            hdr_lay.addLayout(sib_row)

        root.addWidget(self._hdr_frame)

        # Cuerpo con scroll
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body_w = QWidget()
        body_w.setProperty("canvas", True)
        body_lay = QVBoxLayout(body_w)
        body_lay.setContentsMargins(20, 14, 20, 20)
        body_lay.setSpacing(14)

        # Sección 1: Partidas / Refacciones
        card_parts = QFrame()
        card_parts.setObjectName("rma_card_partidas")
        card_parts.setProperty("card", True)
        parts_lay = QVBoxLayout(card_parts)
        parts_lay.setContentsMargins(16, 14, 16, 14)
        parts_lay.setSpacing(10)

        parts_hdr = QHBoxLayout()
        lbl_parts = QLabel("Partidas / Materiales Remisionados")
        lbl_parts.setProperty("role", "sectionTitle")
        parts_hdr.addWidget(lbl_parts, 1)
        self.btn_add_row = QPushButton("+ Agregar partida")
        self.btn_add_row.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_row.clicked.connect(lambda: self._append_partida_row())
        parts_hdr.addWidget(self.btn_add_row)
        parts_lay.addLayout(parts_hdr)

        self.tbl_partidas = QTableWidget(0, 6)
        self.tbl_partidas.setHorizontalHeaderLabels(
            ["Cantidad", "Unidad", "No. Parte", "Descripción / Material *", "No. Serie", "Quitar"]
        )
        self.tbl_partidas.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_partidas.verticalHeader().setVisible(False)
        self.tbl_partidas.setMinimumHeight(180)
        hdr_tbl = self.tbl_partidas.horizontalHeader()
        hdr_tbl.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr_tbl.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        hdr_tbl.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        parts_lay.addWidget(self.tbl_partidas)
        body_lay.addWidget(card_parts)

        # Sección 2: Observaciones + Receptor
        card_obs = QFrame()
        card_obs.setObjectName("rma_card_obs")
        card_obs.setProperty("card", True)
        obs_lay = QVBoxLayout(card_obs)
        obs_lay.setContentsMargins(16, 14, 16, 14)
        obs_lay.setSpacing(10)

        lbl_obs = QLabel("Observaciones Generales")
        lbl_obs.setProperty("role", "sectionTitle")
        obs_lay.addWidget(lbl_obs)
        self.txt_observaciones = QPlainTextEdit()
        self.txt_observaciones.setPlaceholderText("Captura observaciones, estado del equipo, accesorios o notas de entrega...")
        self.txt_observaciones.setMinimumHeight(92)
        obs_lay.addWidget(self.txt_observaciones)

        rec_row = QHBoxLayout()
        rec_row.setSpacing(12)
        col_rec_n = QVBoxLayout()
        col_rec_n.setSpacing(4)
        col_rec_n.addWidget(QLabel("Nombre quien recibe (Cliente / Receptor) *"))
        self.le_rec_nombre = QLineEdit()
        self.le_rec_nombre.setPlaceholderText("Nombre completo")
        col_rec_n.addWidget(self.le_rec_nombre)
        rec_row.addLayout(col_rec_n, 1)

        col_rec_p = QVBoxLayout()
        col_rec_p.setSpacing(4)
        col_rec_p.addWidget(QLabel("Puesto / Área del receptor"))
        self.le_rec_puesto = QLineEdit()
        self.le_rec_puesto.setPlaceholderText("Ej. Almacén / Mantenimiento")
        col_rec_p.addWidget(self.le_rec_puesto)
        rec_row.addLayout(col_rec_p, 1)
        obs_lay.addLayout(rec_row)
        body_lay.addWidget(card_obs)

        # Sección 3: Firmas
        card_sig = QFrame()
        card_sig.setObjectName("rma_card_firmas")
        card_sig.setProperty("card", True)
        sig_lay = QVBoxLayout(card_sig)
        sig_lay.setContentsMargins(16, 14, 16, 14)
        sig_lay.setSpacing(10)

        lbl_sig = QLabel("Firmas de Entrega y Recepción")
        lbl_sig.setProperty("role", "sectionTitle")
        sig_lay.addWidget(lbl_sig)

        sigs_row = QHBoxLayout()
        sigs_row.setSpacing(16)

        col_st = QVBoxLayout()
        col_st.setSpacing(6)
        col_st.addWidget(QLabel("Entregado por (Técnico)"))
        self.canvas_tec = DrawingCanvas("Firma del técnico")
        col_st.addWidget(self.canvas_tec)
        btn_clr_t = QPushButton("Limpiar firma técnico")
        btn_clr_t.clicked.connect(self.canvas_tec.clear)
        col_st.addWidget(btn_clr_t)
        sigs_row.addLayout(col_st, 1)

        col_sc = QVBoxLayout()
        col_sc.setSpacing(6)
        col_sc.addWidget(QLabel("Recibido de conformidad (Cliente)"))
        self.canvas_cli = DrawingCanvas("Firma del cliente / receptor")
        col_sc.addWidget(self.canvas_cli)
        btn_clr_c = QPushButton("Limpiar firma cliente")
        btn_clr_c.clicked.connect(self.canvas_cli.clear)
        col_sc.addWidget(btn_clr_c)
        sigs_row.addLayout(col_sc, 1)

        sig_lay.addLayout(sigs_row)
        body_lay.addWidget(card_sig)
        body_lay.addStretch()

        scroll.setWidget(body_w)
        root.addWidget(scroll, 1)

        # Footer fijo
        self._ftr_frame = QFrame()
        self._ftr_frame.setObjectName("rma_ftr_frame")
        ftr_lay = QHBoxLayout(self._ftr_frame)
        ftr_lay.setContentsMargins(20, 12, 20, 12)
        ftr_lay.setSpacing(10)

        self._lbl_status = QLabel("Listo")
        self._lbl_status.setProperty("role", "muted")
        ftr_lay.addWidget(self._lbl_status, 1)

        self.btn_preview = QPushButton("Vista Previa PDF")
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.clicked.connect(self._on_vista_previa)
        ftr_lay.addWidget(self.btn_preview)

        self.btn_cancelar = QPushButton("Cancelar")
        self.btn_cancelar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancelar.clicked.connect(self.reject)
        ftr_lay.addWidget(self.btn_cancelar)

        self.btn_guardar = QPushButton("Guardar y Generar PDF RMA")
        self.btn_guardar.setObjectName("rma_btn_guardar")
        self.btn_guardar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_guardar.clicked.connect(self._on_guardar)
        ftr_lay.addWidget(self.btn_guardar)

        root.addWidget(self._ftr_frame)

    def apply_theme(self, is_dark: bool) -> None:
        p = PALETTE
        self._hdr_frame.setStyleSheet(
            f"QFrame#rma_hdr_frame {{ background: {p['surface']}; border-bottom: 1px solid {p['border']}; }}"
        )
        self._ftr_frame.setStyleSheet(
            f"QFrame#rma_ftr_frame {{ background: {p['surface']}; border-top: 1px solid {p['border']}; }}"
        )
        self._lbl_prefill_badge.setStyleSheet(
            f"background: {p['surface_elevated']}; color: {p['text_primary']}; border: 1px solid {p['border_strong']}; "
            "border-radius: 9px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
        )
        self.btn_guardar.setStyleSheet(
            f"QPushButton#rma_btn_guardar {{ background: {p['brand']}; color: #FFFFFF; border: none; "
            "border-radius: 8px; padding: 8px 18px; font-weight: 700; }}"
            f"QPushButton#rma_btn_guardar:hover {{ background: {p['brand_hover']}; }}"
            "QPushButton#rma_btn_guardar:disabled { opacity: 0.6; }"
        )
        repolish_widget(self)

    def _on_remote_loaded(self, remote: dict[str, Any]) -> None:
        if not remote:
            return
        merged = {**remote}
        for k, v in self._os_data.items():
            if v not in (None, "", []):
                merged.setdefault(k, v)
        self._os_data = merged
        self._apply_data_to_ui(merged)

    def _apply_data_to_ui(self, raw_data: dict[str, Any]) -> None:
        norm = normalizar_datos_rma(raw_data)
        cliente_lbl = str(raw_data.get("cliente") or raw_data.get("razon_social") or "—").strip()
        dir_lbl = str(
            raw_data.get("direccion")
            or raw_data.get("sucursal_direccion")
            or raw_data.get("sucursal")
            or raw_data.get("ubicacion")
            or "—"
        ).strip()
        tec_lbl = str(raw_data.get("tecnico_nombre") or raw_data.get("tecnico") or "—").strip()
        self._lbl_meta.setText(f"Cliente: {cliente_lbl}   ·   Planta / Dirección: {dir_lbl}   ·   Técnico: {tec_lbl}")

        partidas = norm.get("partidas") or []
        obs_txt = norm.get("observaciones") or ""

        if partidas or obs_txt:
            self._lbl_prefill_badge.setVisible(True)

        # No pisar ediciones ya escritas si el loader remoto tarda más
        if self.tbl_partidas.rowCount() == 0:
            if partidas:
                for pt in partidas:
                    self._append_partida_row(pt)
            else:
                self._append_partida_row({})

        if not self.txt_observaciones.toPlainText().strip() and obs_txt:
            self.txt_observaciones.setPlainText(obs_txt)

        if not self.le_rec_nombre.text().strip():
            rec_nom = norm.get("nombre_receptor") or str(
                raw_data.get("firma_cliente_nombre") or raw_data.get("nombre_ing") or ""
            ).strip()
            if rec_nom:
                self.le_rec_nombre.setText(rec_nom)

        if not self.le_rec_puesto.text().strip():
            rec_pto = norm.get("puesto_receptor") or str(raw_data.get("puesto_ing") or "").strip()
            if rec_pto:
                self.le_rec_puesto.setText(rec_pto)

        if self.canvas_tec.is_empty():
            f_tec = (
                raw_data.get("firma_tecnico")
                or raw_data.get("firma_tecnico_b64")
                or raw_data.get("perfil_firma_tecnico")
                or ""
            )
            if f_tec:
                self.canvas_tec.set_base64_image(str(f_tec))

        if self.canvas_cli.is_empty():
            f_cli = raw_data.get("firma_cliente") or raw_data.get("firma_cliente_b64") or ""
            if f_cli:
                self.canvas_cli.set_base64_image(str(f_cli))

    def _append_partida_row(self, item: Optional[dict[str, Any]] = None) -> None:
        it = item or {}
        row = self.tbl_partidas.rowCount()
        self.tbl_partidas.insertRow(row)
        self.tbl_partidas.setItem(row, 0, QTableWidgetItem(str(it.get("cantidad") or "1")))
        self.tbl_partidas.setItem(row, 1, QTableWidgetItem(str(it.get("unidad") or "PZA")))
        self.tbl_partidas.setItem(row, 2, QTableWidgetItem(str(it.get("no_parte") or it.get("parte") or "")))
        self.tbl_partidas.setItem(row, 3, QTableWidgetItem(str(it.get("descripcion") or "")))
        self.tbl_partidas.setItem(
            row, 4, QTableWidgetItem(str(it.get("serie") or it.get("num_serie") or it.get("no_serie") or ""))
        )
        btn_del = QPushButton("✕")
        btn_del.setFixedWidth(36)
        btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_del.clicked.connect(lambda _chk=False, btn=btn_del: self._remove_row_for_button(btn))
        self.tbl_partidas.setCellWidget(row, 5, btn_del)

    def _remove_row_for_button(self, btn: QPushButton) -> None:
        for r in range(self.tbl_partidas.rowCount()):
            if self.tbl_partidas.cellWidget(r, 5) is btn:
                self.tbl_partidas.removeRow(r)
                break
        if self.tbl_partidas.rowCount() == 0:
            self._append_partida_row({})

    def _collect_partidas_table(self) -> list[dict[str, str]]:
        raw_list: list[dict[str, str]] = []
        for r in range(self.tbl_partidas.rowCount()):
            c_it = self.tbl_partidas.item(r, 0)
            u_it = self.tbl_partidas.item(r, 1)
            p_it = self.tbl_partidas.item(r, 2)
            d_it = self.tbl_partidas.item(r, 3)
            s_it = self.tbl_partidas.item(r, 4)
            raw_list.append({
                "cantidad": (c_it.text() if c_it else "").strip() or "1",
                "unidad": (u_it.text() if u_it else "").strip() or "PZA",
                "no_parte": (p_it.text() if p_it else "").strip(),
                "descripcion": (d_it.text() if d_it else "").strip(),
                "serie": (s_it.text() if s_it else "").strip(),
            })
        from services.rma_utils import normalizar_partidas_rma
        return normalizar_partidas_rma(raw_list)

    def _build_payload(self, preview: bool = False) -> dict[str, Any]:
        partidas = self._collect_partidas_table()
        obs_txt = self.txt_observaciones.toPlainText().strip()
        nom_rec = self.le_rec_nombre.text().strip()
        pto_rec = self.le_rec_puesto.text().strip()

        ft_b64 = ""
        if not self.canvas_tec.is_empty():
            ft_b64 = self.canvas_tec.to_base64_png()
        fc_b64 = ""
        if not preview and not self.canvas_cli.is_empty():
            fc_b64 = self.canvas_cli.to_base64_png()

        norm = normalizar_datos_rma(
            {
                "partidas": partidas,
                "refacciones": partidas,
                "items": partidas,
                "observaciones": obs_txt,
                "nombre_receptor": nom_rec,
                "puesto_receptor": pto_rec,
                "folio_rma": self._folio,
                "folio_os": self._folio,
            },
            existente=self._os_data,
            permitir_limpiar_partidas=True,
            permitir_limpiar_observaciones=True,
        )

        fecha_val = str(self._os_data.get("fecha") or datetime.now().strftime("%Y-%m-%d"))[:10]
        return {
            **self._os_data,
            "folio_os": self._folio,
            "folio_rma": self._folio,
            "folio": self._folio,
            "tipo_documento": "RMA",
            "tipo_servicio": self._os_data.get("tipo_servicio") or "Remisión de Material",
            "fecha": fecha_val,
            "observaciones": norm.get("observaciones", obs_txt),
            "partidas": norm.get("partidas", partidas),
            "refacciones": norm.get("refacciones", partidas),
            "items": norm.get("items", partidas),
            "nombre_receptor": nom_rec,
            "puesto_receptor": pto_rec,
            "nombre_cliente_firma": nom_rec,
            "firma_cliente_nombre": nom_rec,
            "nombre_ing": nom_rec,
            "puesto_ing": pto_rec,
            "firma_tecnico": ft_b64,
            "firma_tecnico_b64": ft_b64,
            "firma_cliente": fc_b64,
            "firma_cliente_b64": fc_b64,
            "datos_tecnicos_json": norm.get("datos_tecnicos_json", {}),
        }

    def _on_vista_previa(self) -> None:
        import os as _os
        import subprocess
        import sys
        import tempfile
        try:
            payload = self._build_payload(preview=True)
            tmp_dir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            from services.folio_2027_service import sanitizar_folio_archivo
            out_p = str(tmp_dir / f"{sanitizar_folio_archivo(self._folio)}_PREVIEW_RMA.pdf")
            from services.rma_pdf_generator import rma_pdf_generator
            res = rma_pdf_generator.generate(rma_data=payload, output_path=out_p, force=True)
            if res and Path(res).exists():
                if sys.platform == "win32":
                    _os.startfile(res)
                elif sys.platform == "darwin":
                    subprocess.run(["open", res], check=False)
                else:
                    subprocess.run(["xdg-open", res], check=False)
        except Exception as exc:
            QMessageBox.warning(self, "Vista Previa RMA", f"No se pudo generar la vista previa:\n{exc}")

    def _on_guardar(self) -> None:
        partidas = self._collect_partidas_table()
        if not partidas:
            QMessageBox.warning(self, "Partidas requeridas", "Captura al menos una partida (descripción, no. parte o serie).")
            return
        if not self.le_rec_nombre.text().strip():
            QMessageBox.warning(self, "Receptor requerido", "Captura el nombre completo de quien recibe el material.")
            return

        payload = self._build_payload(preview=False)
        self.btn_guardar.setEnabled(False)
        self._lbl_status.setText("Guardando Remisión RMA y generando PDF...")

        worker = _RmaSaveRunnable(self._folio, self._os_id, payload)
        worker.signals.saved.connect(self._on_saved_ok)
        worker.signals.error.connect(self._on_save_error)
        self._active_runnable = worker
        QThreadPool.globalInstance().start(worker)

    def _on_saved_ok(self, res: dict) -> None:
        self.btn_guardar.setEnabled(True)
        self._lbl_status.setText("Guardado correctamente")
        self.captura_guardada.emit()
        self.servicio_completado.emit(self._folio)
        QMessageBox.information(
            self,
            "Remisión RMA Guardada",
            f"La Remisión de Material ({self._folio}) se guardó correctamente.\n\nPDF: {res.get('pdf_path', '')}",
        )
        self.accept()

    def _on_save_error(self, msg: str) -> None:
        self.btn_guardar.setEnabled(True)
        self._lbl_status.setText("Error al guardar")
        QMessageBox.critical(self, "Error guardando RMA", f"No se pudo guardar la Remisión de Material:\n\n{msg}")

    def _switch_to_sibling(self, sibling_dict: dict[str, Any]) -> None:
        self.next_sibling_to_open = dict(sibling_dict)
        self.accept()
