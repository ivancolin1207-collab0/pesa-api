# -*- coding: utf-8 -*-
"""
ajustar_fecha_servicio_dialog.py — Diálogo exclusivo ADMIN para corregir la
`Fecha de Servicio` de una OS (firmada o abierta) sin perder firmas ni
alterar `Fecha de Conclusión`.
"""
from __future__ import annotations

import base64
import json
import os
from datetime import date, datetime
from typing import Any, Optional

from PyQt6.QtCore import QDate, QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import es_admin, session
from services.api_client import api_client
from services.control_recepcion_service import (
    normalizar_fecha_iso,
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from ui.responsive import fit_dialog_to_screen
from ui.theme import PALETTE, PrimaryButton, SecondaryButton


class _WorkerSignals(QObject):
    ok = pyqtSignal(dict)
    err = pyqtSignal(str)


class _AjustarFechaWorker(QRunnable):
    def __init__(
        self,
        *,
        folio: str,
        fecha_servicio: str,
        motivo: str,
        sincronizar_informe: bool,
    ) -> None:
        super().__init__()
        self.signals = _WorkerSignals()
        self.folio = folio
        self.fecha_servicio = fecha_servicio
        self.motivo = motivo
        self.sincronizar_informe = sincronizar_informe

    def run(self) -> None:
        try:
            if api_client.should_use_api():
                res = api_client.ajustar_fecha_servicio_admin(
                    self.folio,
                    self.fecha_servicio,
                    self.motivo,
                    sincronizar_informe=self.sincronizar_informe,
                )
                self.signals.ok.emit(dict(res or {}))
                return

            # Fallback directo PostgreSQL (cuando existe .env local)
            from database.connection import db_pool
            from psycopg2.extras import RealDictCursor

            nueva_fecha = date.fromisoformat(self.fecha_servicio[:10])
            admin_nom = str(
                getattr(session, "full_name", "")
                or getattr(session, "username", "")
                or "Administrador"
            ).strip()
            now_mx = now_mexico_naive()

            with db_pool.get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT o.*,
                               t.nombre_completo AS tecnico_nombre,
                               c.razon_social AS cliente_razon,
                               cs.direccion AS sucursal_direccion,
                               ts.nombre AS tipo_servicio_nombre,
                               ti.nombre AS tipo_instrumento_nombre
                        FROM ordenes_servicio o
                        LEFT JOIN cat_tecnicos t ON o.id_tecnico = t.id
                        LEFT JOIN cat_clientes c ON o.id_cliente = c.id
                        LEFT JOIN cliente_sucursales cs ON o.sucursal_id = cs.id
                        LEFT JOIN cat_tipo_servicio ts ON o.id_tipo_servicio = ts.id
                        LEFT JOIN cat_tipo_instrumento ti ON o.id_tipo_instrumento = ti.id
                        WHERE UPPER(TRIM(o.folio_os)) = UPPER(TRIM(%s))
                        ORDER BY o.id DESC
                        LIMIT 1
                        """,
                        (self.folio,),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise RuntimeError(f"Orden '{self.folio}' no encontrada en PostgreSQL.")
                    rd = dict(row)
                    os_id = int(rd["id"])
                    actual_folio = str(rd["folio_os"]).strip()
                    conc_dt = parsear_timestamp_mexico_naive(rd.get("fecha_conclusion") or rd.get("firmado_at"))
                    if conc_dt is not None and nueva_fecha > conc_dt.date():
                        raise RuntimeError("La fecha de servicio no puede ser posterior a la fecha de conclusión")

                    try:
                        dt_obj = json.loads(rd.get("datos_tecnicos_json") or "{}")
                        if not isinstance(dt_obj, dict):
                            dt_obj = {}
                    except Exception:
                        dt_obj = {}
                    dt_obj["fecha_servicio"] = nueva_fecha.isoformat()
                    dt_obj["fecha"] = nueva_fecha.isoformat()
                    dt_obj["fecha_servicio_origen"] = "AJUSTE_ADMIN"
                    dt_obj["fecha_servicio_ajustada_por"] = admin_nom
                    dt_obj["fecha_servicio_ajustada_at"] = now_mx.strftime("%Y-%m-%d %H:%M:%S")
                    dt_obj["fecha_servicio_motivo_ajuste"] = self.motivo
                    if conc_dt is not None:
                        dt_obj["fecha_conclusion"] = conc_dt.strftime("%Y-%m-%d %H:%M:%S")
                        dt_obj["firmado_at"] = conc_dt.strftime("%Y-%m-%d %H:%M:%S")
                    dt_str = json.dumps(dt_obj, ensure_ascii=False)

                    cur.execute(
                        """
                        UPDATE ordenes_servicio
                        SET fecha_servicio               = %s,
                            fecha                        = %s,
                            fecha_servicio_origen        = 'AJUSTE_ADMIN',
                            fecha_servicio_ajustada_por  = %s,
                            fecha_servicio_ajustada_at   = %s,
                            fecha_servicio_motivo_ajuste = %s,
                            datos_tecnicos_json          = %s,
                            pdf_version                  = COALESCE(pdf_version, 1) + 1,
                            sync_version                 = COALESCE(sync_version, 0) + 1,
                            updated_at                   = NOW()
                        WHERE id = %s
                        """,
                        (nueva_fecha, nueva_fecha, admin_nom, now_mx, self.motivo, dt_str, os_id),
                    )
                    inf_sync = 0
                    if self.sincronizar_informe:
                        try:
                            cur.execute(
                                "SELECT * FROM informes_servicio WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))",
                                (actual_folio,),
                            )
                            inf_rows = cur.fetchall() or []
                            if inf_rows:
                                from informe_ajuste_pdf import generar_pdf_informe_ajuste
                                from services.informe_ajuste_service import _hidrata_row_informe
                                for ir in inf_rows:
                                    ir_d = dict(ir)
                                    ir_d["fecha_servicio"] = nueva_fecha.isoformat()
                                    inf_hid = _hidrata_row_informe(ir_d)
                                    inf_hid["fecha_servicio"] = nueva_fecha.isoformat()
                                    pdf_b = generar_pdf_informe_ajuste(inf_hid)
                                    pdf_b64 = base64.b64encode(pdf_b).decode("ascii")
                                    cur.execute(
                                        "UPDATE informes_servicio SET fecha_servicio = %s, pdf_base64 = %s, updated_at = NOW() WHERE id = %s",
                                        (nueva_fecha, pdf_b64, int(ir_d["id"])),
                                    )
                                    inf_sync += 1
                        except Exception:
                            pass
                    try:
                        from services.pdf_router import regenerar_pdf_orden
                        regenerar_pdf_orden(actual_folio, force=True)
                    except Exception:
                        pass
                conn.commit()
            self.signals.ok.emit({
                "ok": True,
                "folio_os": actual_folio,
                "fecha_servicio": nueva_fecha.isoformat(),
                "fecha_conclusion": conc_dt.strftime("%Y-%m-%d %H:%M") if conc_dt else None,
                "diferencia_dias_firma": max(0, (conc_dt.date() - nueva_fecha).days) if conc_dt else None,
                "fecha_servicio_origen": "AJUSTE_ADMIN",
                "fecha_servicio_ajustada_por": admin_nom,
                "fecha_servicio_motivo_ajuste": self.motivo,
                "informes_sincronizados": inf_sync,
            })
        except Exception as exc:
            self.signals.err.emit(str(exc))


class AjustarFechaServicioDialog(QDialog):
    """Modal compacto Apple/Linear para ajustar `Fecha de Servicio` (exclusivo ADMIN)."""

    def __init__(
        self,
        *,
        folio: str,
        cliente: str = "",
        fecha_servicio_actual: str = "",
        fecha_conclusion: Any = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ajustar Fecha de Servicio")
        self.setModal(True)

        self._folio = str(folio or "").strip()
        self._cliente = str(cliente or "").strip() or "Cliente sin especificar"
        self._serv_actual = normalizar_fecha_iso(fecha_servicio_actual) or date.today().isoformat()
        self._conc_dt = parsear_timestamp_mexico_naive(fecha_conclusion)
        self._worker: Optional[_AjustarFechaWorker] = None
        self.result_payload: Optional[dict[str, Any]] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body_w = QWidget()
        lay = QVBoxLayout(body_w)
        lay.setContentsMargins(20, 18, 20, 14)
        lay.setSpacing(12)

        lbl_title = QLabel(f"<b>{self._folio}</b> · Ajustar Fecha de Servicio")
        lbl_title.setWordWrap(True)
        lbl_title.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 14px;")
        lay.addWidget(lbl_title)

        lbl_cli = QLabel(f"Cliente: <b>{self._cliente}</b>")
        lbl_cli.setWordWrap(True)
        lbl_cli.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px;")
        lay.addWidget(lbl_cli)

        # Resumen de fechas actuales
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background-color: {PALETTE['surface_elevated']};"
            f" border: 1px solid {PALETTE['border']}; border-radius: 9px; }}"
        )
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(12, 10, 12, 10)
        card_lay.setSpacing(6)

        lbl_act = QLabel(f"Fecha de Servicio actual: <b>{self._serv_actual}</b>")
        lbl_act.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; border: none;")
        card_lay.addWidget(lbl_act)

        conc_txt = (
            self._conc_dt.strftime("%Y-%m-%d %H:%M")
            if self._conc_dt is not None
            else "Pendiente de firma (aún no concluida)"
        )
        lbl_conc = QLabel(f"Fecha de Conclusión / Firma (solo lectura): <b>{conc_txt}</b>")
        lbl_conc.setWordWrap(True)
        lbl_conc.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px; border: none;")
        card_lay.addWidget(lbl_conc)
        lay.addWidget(card)

        # Selector nueva Fecha de Servicio
        lbl_nueva = QLabel("Nueva Fecha de Servicio *")
        lbl_nueva.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600;")
        lay.addWidget(lbl_nueva)

        self._dte_fecha = QDateEdit()
        self._dte_fecha.setCalendarPopup(True)
        self._dte_fecha.setDisplayFormat("yyyy-MM-dd")
        self._dte_fecha.setFixedHeight(34)
        try:
            d0 = date.fromisoformat(self._serv_actual[:10])
            self._dte_fecha.setDate(QDate(d0.year, d0.month, d0.day))
        except Exception:
            self._dte_fecha.setDate(QDate.currentDate())
        if self._conc_dt is not None:
            cd = self._conc_dt.date()
            self._dte_fecha.setMaximumDate(QDate(cd.year, cd.month, cd.day))
        self._dte_fecha.setStyleSheet(
            f"QDateEdit {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 12.5px; }}"
        )
        lay.addWidget(self._dte_fecha)

        # Motivo obligatorio
        lbl_mot = QLabel("Motivo del ajuste *")
        lbl_mot.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px; font-weight: 600;")
        lay.addWidget(lbl_mot)

        self._txt_motivo = QLineEdit()
        self._txt_motivo.setFixedHeight(34)
        self._txt_motivo.setPlaceholderText("Ej. Ajuste de trazabilidad vs. bitácora / CCA del 16-dic")
        self._txt_motivo.setStyleSheet(
            f"QLineEdit {{ background-color: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 7px; padding: 0 10px; font-size: 12.5px; }}"
        )
        lay.addWidget(self._txt_motivo)

        self._chk_sync_inf = QCheckBox("Sincronizar también Informe de Ajuste vinculado (si existe)")
        self._chk_sync_inf.setChecked(True)
        self._chk_sync_inf.setStyleSheet(f"color: {PALETTE['text_primary']}; font-size: 12px;")
        lay.addWidget(self._chk_sync_inf)

        # Aviso tranquilizador de protección de firmas
        aviso = QFrame()
        aviso.setStyleSheet(
            f"QFrame {{ background-color: {PALETTE['sem_green_bg']};"
            f" border: 1px solid {PALETTE['sem_green_accent']}; border-radius: 8px; }}"
        )
        av_lay = QVBoxLayout(aviso)
        av_lay.setContentsMargins(10, 8, 10, 8)
        lbl_aviso = QLabel("Las firmas digitales del técnico y del cliente se conservan intactas.")
        lbl_aviso.setWordWrap(True)
        lbl_aviso.setStyleSheet(f"color: {PALETTE['sem_green_fg']}; font-size: 11.5px; font-weight: 600; border: none;")
        av_lay.addWidget(lbl_aviso)
        lay.addWidget(aviso)

        self._lbl_err = QLabel("")
        self._lbl_err.setWordWrap(True)
        self._lbl_err.setVisible(False)
        self._lbl_err.setStyleSheet(
            f"background-color: {PALETTE['sem_red_bg']}; color: {PALETTE['sem_red_fg']};"
            f" border: 1px solid {PALETTE['sem_red_accent']}; border-radius: 7px; padding: 7px 10px; font-size: 11.5px;"
        )
        lay.addWidget(self._lbl_err)
        lay.addStretch(1)

        scroll.setWidget(body_w)
        root.addWidget(scroll, 1)

        # Pie de botones fijo
        footer = QFrame()
        footer.setStyleSheet(
            f"QFrame {{ background-color: {PALETTE['surface']}; border-top: 1px solid {PALETTE['border']}; }}"
        )
        btns = QHBoxLayout(footer)
        btns.setContentsMargins(20, 10, 20, 12)
        btns.setSpacing(8)
        btns.addStretch(1)

        self._btn_cancel = SecondaryButton("Cancelar")
        self._btn_cancel.setFixedHeight(34)
        self._btn_cancel.clicked.connect(self.reject)

        self._btn_save = PrimaryButton("Guardar Ajuste")
        self._btn_save.setFixedHeight(34)
        self._btn_save.clicked.connect(self._on_guardar)

        btns.addWidget(self._btn_cancel)
        btns.addWidget(self._btn_save)
        root.addWidget(footer)

        self.setStyleSheet(f"QDialog {{ background-color: {PALETTE['surface']}; }}")
        fit_dialog_to_screen(self, 500, 470)

    def _show_err(self, msg: str) -> None:
        self._lbl_err.setText(str(msg or "Error al guardar."))
        self._lbl_err.setVisible(True)

    def _on_guardar(self) -> None:
        self._lbl_err.setVisible(False)
        if not (es_admin(session) or session.has_role("admin")):
            self._show_err("Solo el rol ADMIN puede ajustar la fecha de servicio.")
            return

        qd = self._dte_fecha.date()
        nueva_iso = f"{qd.year():04d}-{qd.month():02d}-{qd.day():02d}"
        if self._conc_dt is not None and date(qd.year(), qd.month(), qd.day()) > self._conc_dt.date():
            self._show_err("La fecha de servicio no puede ser posterior a la fecha de conclusión.")
            return

        motivo = self._txt_motivo.text().strip()
        if len(motivo) < 5:
            self._show_err("Ingresa un motivo claro del ajuste (mínimo 5 caracteres).")
            self._txt_motivo.setFocus()
            return

        self._btn_save.setEnabled(False)
        self._btn_cancel.setEnabled(False)
        self._btn_save.setText("Guardando y regenerando PDF...")

        w = _AjustarFechaWorker(
            folio=self._folio,
            fecha_servicio=nueva_iso,
            motivo=motivo,
            sincronizar_informe=self._chk_sync_inf.isChecked(),
        )
        w.signals.ok.connect(self._on_worker_ok)
        w.signals.err.connect(self._on_worker_err)
        self._worker = w
        QThreadPool.globalInstance().start(w)

    def _on_worker_ok(self, payload: dict) -> None:
        self.result_payload = dict(payload or {})
        self.accept()

    def _on_worker_err(self, msg: str) -> None:
        self._btn_save.setEnabled(True)
        self._btn_cancel.setEnabled(True)
        self._btn_save.setText("Guardar Ajuste")
        self._show_err(msg)
