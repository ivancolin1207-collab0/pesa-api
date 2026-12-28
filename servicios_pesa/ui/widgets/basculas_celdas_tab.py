# -*- coding: utf-8 -*-
"""Módulo directo "Básculas y Celdas" — Expediente de Plataformas, Celdas de Carga y Revisiones RE/OSOCC.

Diseño 100% Apple Minimalista monocromático en Modo Claro y Modo Oscuro:
  - Carga asíncrona no bloqueante mediante QThreadPool.
  - Filtros en cascada Cliente -> Sucursal/Planta + Buscador + Solo con revisión de celdas.
  - Tabla paginada a 100% ancho (6 columnas).
  - Expediente con Hardware (Indicador, Celdas, Caja de Sumas), historial cronológico
    de Revisiones de Celdas (RE/OSOCC) con lecturas Ohms/mV y Órdenes de Servicio (OS)
    con botón "Ver PDF" real desde PostgreSQL/disco/Render y edición manual para Admin/Logística.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import (
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from services.equipo_service import EquipoDesktopRepo, formatear_resumen_celdas
from nom010_engine import formatear_resumen_intervalos, parse_intervalos_lista
from ui.widgets.intervalos_widget import IntervalosBasculaWidget
from ui.theme import PALETTE, repolish_widget, show_toast, theme_manager

logger = logging.getLogger(__name__)

_HEADERS = [
    "Cliente / Planta",
    "Plataforma / ID y Ubicación",
    "Báscula (Marca · Modelo · Cap.)",
    "Celdas de Carga (Marca · Modelo · Cap. · Cant.)",
    "Última Rev. Celdas (Fecha · Técnico · Folio)",
    "Revisiones",
]


def _permisos_basculas_celdas() -> tuple[bool, bool, str]:
    """Retorna `(es_admin, puede_editar, rol_normalizado)`."""
    try:
        from auth.session_context import es_admin, normalize_role, session
        if session and session.is_authenticated:
            rol = normalize_role(getattr(session, "role", "") or "")
            adm = bool(es_admin(session))
            return adm, (adm or rol == "logistica"), rol
    except Exception:
        pass
    return True, True, "admin"


def _abrir_pdf_historial(item: dict[str, Any], parent: Optional[QWidget] = None) -> None:
    """Abre el PDF de un folio histórico desde archivo local, PostgreSQL (base64) o URL."""
    folio = str(item.get("folio") or "").strip()
    p = str(item.get("pdf_path") or "").strip()
    u = str(item.get("pdf_url") or "").strip()

    target = ""
    if p and Path(p).is_file():
        target = p
    elif folio:
        try:
            pdf_bytes = EquipoDesktopRepo.obtener_pdf_folio_bytes(folio)
            if pdf_bytes and pdf_bytes.startswith(b"%PDF"):
                tmp_dir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                from services.folio_2027_service import sanitizar_folio_archivo
                out_file = tmp_dir / f"{sanitizar_folio_archivo(folio)}.pdf"
                out_file.write_bytes(pdf_bytes)
                target = str(out_file)
        except Exception as exc:
            logger.debug("No se pudo recuperar PDF PG para %s: %s", folio, exc)

    if not target and u:
        target = u if u.startswith(("http://", "https://")) else f"https://pesa-api-za9i.onrender.com{u if u.startswith('/') else '/' + u}"

    if not target:
        QMessageBox.information(parent, "Sin PDF", f"El folio {folio or 'seleccionado'} no tiene PDF almacenado todavía.")
        return

    try:
        if sys.platform == "win32":
            os.startfile(target)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception as exc:
        QMessageBox.warning(parent, "Abrir PDF", f"No se pudo abrir el PDF:\n{exc}")


class _Signals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)


class _ListarWorker(QRunnable):
    def __init__(self, cliente_id: Optional[int], sucursal_id: Optional[int], q: str, solo_celdas: bool, limit: int, offset: int):
        super().__init__()
        self.signals = _Signals()
        self._args = (cliente_id, sucursal_id, q, solo_celdas, limit, offset)

    def run(self) -> None:
        try:
            cid, sid, q, solo, lim, off = self._args
            res = EquipoDesktopRepo.listar_equipos(
                cliente_id=cid,
                sucursal_id=sid,
                q=q,
                solo_con_revision=solo,
                solo_con_celdas=solo,
                limit=lim,
                offset=off,
            )
            self.signals.finished.emit(res)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class _DetalleWorker(QRunnable):
    def __init__(self, equipo_id: int):
        super().__init__()
        self.signals = _Signals()
        self._id = equipo_id

    def run(self) -> None:
        try:
            det = EquipoDesktopRepo.obtener_equipo_detalle(self._id)
            self.signals.finished.emit(det)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class _CatalogosWorker(QRunnable):
    def __init__(self):
        super().__init__()
        self.signals = _Signals()

    def run(self) -> None:
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                from services.catalog_cache import catalog_cache
                res = catalog_cache.get_resumen_raw() if not catalog_cache.is_stale() else {}
                if not res:
                    resp = api_client.get("/api/v1/desktop/catalogos/resumen", timeout=(10.0, 35.0))
                    if getattr(resp, "status_code", 0) != 200:
                        raise RuntimeError(f"Error catálogos Render: HTTP {getattr(resp, 'status_code', 0)}")
                    res = resp.json() or {}
                clientes = [
                    (int(c["id"]), str(c.get("razon_social") or ""))
                    for c in (res.get("clientes") or [])
                    if c.get("id") is not None and str(c.get("razon_social") or "").strip()
                ]
                sucursales = [
                    (int(s["id"]), int(s["cliente_id"]), str(s.get("nombre_sucursal") or ""))
                    for s in (res.get("sucursales") or [])
                    if s.get("id") is not None and s.get("cliente_id") is not None and str(s.get("nombre_sucursal") or "").strip()
                ]
                self.signals.finished.emit({"clientes": clientes, "sucursales": sucursales})
                return

            from database.connection import db_pool
            conn = db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT id, razon_social FROM cat_clientes ORDER BY razon_social ASC")
                    clientes = [(int(r[0]), str(r[1])) for r in cur.fetchall() if r[1]]
                    cur.execute(
                        "SELECT id, cliente_id, nombre_sucursal FROM cliente_sucursales ORDER BY nombre_sucursal ASC"
                    )
                    sucursales = [(int(r[0]), int(r[1]), str(r[2])) for r in cur.fetchall() if r[1] and r[2]]
                self.signals.finished.emit({"clientes": clientes, "sucursales": sucursales})
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class _BackfillWorker(QRunnable):
    def __init__(self):
        super().__init__()
        self.signals = _Signals()

    def run(self) -> None:
        try:
            stats = EquipoDesktopRepo.backfill_desde_historial()
            self.signals.finished.emit(stats)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class EditarBasculaDialog(QDialog):
    """Modal para completar o corregir manualmente plataforma, celdas y caja de sumas."""

    def __init__(self, eq: dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._eq = eq
        self.saved_data: Optional[dict[str, Any]] = None
        self.setWindowTitle("Editar Ficha de Báscula y Celdas")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 560, 580)
        except Exception:
            self.setMinimumWidth(480)
        self._build_ui()
        self._apply_theme()

    def _build_ui(self) -> None:
        from ui.responsive import make_vertical_scroll
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        body = QWidget()
        form = QFormLayout(body)
        form.setSpacing(8)
        self.ed_id = QLineEdit(str(self._eq.get("id_equipo") or ""))
        self.ed_ns = QLineEdit(str(self._eq.get("numero_serie") or ""))
        self.ed_ubic = QLineEdit(str(self._eq.get("ubicacion") or ""))
        self.ed_marca = QLineEdit(str(self._eq.get("marca") or ""))
        self.ed_modelo = QLineEdit(str(self._eq.get("modelo") or ""))
        self.ed_cap = QLineEdit(str(self._eq.get("capacidad_max") or ""))
        self.ed_div = QLineEdit(str(self._eq.get("division_min") or ""))
        self.w_intervalos = IntervalosBasculaWidget(compact=True)
        self.w_intervalos.set_unit(str(self._eq.get("unidad") or "kg"))
        self.w_intervalos.set_base_specs(self.ed_cap.text(), self.ed_div.text())
        self.w_intervalos.set_data(
            bool(self._eq.get("es_multi_intervalo")),
            self._eq.get("intervalos") or self._eq.get("intervalos_json"),
        )
        self.w_intervalos.changed.connect(self._on_intervalos_edit_changed)
        self.ed_cap.textChanged.connect(lambda: self.w_intervalos.set_base_specs(self.ed_cap.text(), self.ed_div.text()))
        self.ed_div.textChanged.connect(lambda: self.w_intervalos.set_base_specs(self.ed_cap.text(), self.ed_div.text()))
        self.ed_ind_m = QLineEdit(str(self._eq.get("indicador_marca") or ""))
        self.ed_ind_mod = QLineEdit(str(self._eq.get("indicador_modelo") or ""))
        self.ed_c_m = QLineEdit(str(self._eq.get("celda_marca") or ""))
        self.ed_c_mod = QLineEdit(str(self._eq.get("celda_modelo") or ""))
        self.ed_c_cap = QLineEdit(str(self._eq.get("celda_capacidad") or ""))
        self.spn_c_cant = QSpinBox()
        self.spn_c_cant.setRange(0, 24)
        self.spn_c_cant.setValue(int(self._eq.get("celda_cantidad") or 0))
        self.ed_caja_m = QLineEdit(str(self._eq.get("caja_sumas_marca") or ""))
        self.ed_caja_mod = QLineEdit(str(self._eq.get("caja_sumas_modelo") or ""))
        self.ed_obs = QTextEdit(str(self._eq.get("observaciones_tecnicas") or ""))
        self.ed_obs.setMaximumHeight(64)

        form.addRow("Plataforma / ID:", self.ed_id)
        form.addRow("N° de Serie:", self.ed_ns)
        form.addRow("Ubicación:", self.ed_ubic)
        form.addRow("Marca Báscula:", self.ed_marca)
        form.addRow("Modelo Báscula:", self.ed_modelo)
        form.addRow("Capacidad Máx.:", self.ed_cap)
        form.addRow("División Mín.:", self.ed_div)
        form.addRow("Intervalos Múltiples:", self.w_intervalos)
        form.addRow("Indicador (Marca):", self.ed_ind_m)
        form.addRow("Indicador (Modelo):", self.ed_ind_mod)
        form.addRow("Celda Marca:", self.ed_c_m)
        form.addRow("Celda Modelo:", self.ed_c_mod)
        form.addRow("Celda Capacidad:", self.ed_c_cap)
        form.addRow("Cantidad Celdas:", self.spn_c_cant)
        form.addRow("Caja Sumas Marca:", self.ed_caja_m)
        form.addRow("Caja Sumas Modelo:", self.ed_caja_mod)
        form.addRow("Observaciones:", self.ed_obs)
        root.addWidget(make_vertical_scroll(body), 1)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("Cancelar")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton("Guardar Ficha")
        b_save.setProperty("variant", "primary")
        b_save.clicked.connect(self._guardar)
        btns.addWidget(b_cancel)
        btns.addWidget(b_save)
        root.addLayout(btns)

    def _on_intervalos_edit_changed(self) -> None:
        if self.w_intervalos.is_multi_intervalo():
            ok, _err, norm = self.w_intervalos.validate()
            if ok and norm.get("intervalos"):
                self.ed_cap.blockSignals(True)
                self.ed_div.blockSignals(True)
                try:
                    self.ed_cap.setText(str(norm["capacidad_max"]))
                    self.ed_div.setText(str(norm["division_min"]))
                finally:
                    self.ed_cap.blockSignals(False)
                    self.ed_div.blockSignals(False)

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
        )
        repolish_widget(self)

    def _guardar(self) -> None:
        ok_iv, err_iv, _norm_iv = self.w_intervalos.validate()
        if not ok_iv:
            QMessageBox.warning(self, "Intervalos múltiples inválidos", err_iv)
            return
        iv_data = self.w_intervalos.get_data()
        payload = dict(self._eq)
        payload.update({
            "id_equipo": self.ed_id.text().strip(),
            "numero_serie": self.ed_ns.text().strip(),
            "ubicacion": self.ed_ubic.text().strip(),
            "marca": self.ed_marca.text().strip(),
            "modelo": self.ed_modelo.text().strip(),
            "capacidad_max": self.ed_cap.text().strip(),
            "division_min": self.ed_div.text().strip(),
            "es_multi_intervalo": iv_data["es_multi_intervalo"],
            "intervalos": iv_data["intervalos"],
            "intervalos_json": iv_data["intervalos_json"],
            "indicador_marca": self.ed_ind_m.text().strip(),
            "indicador_modelo": self.ed_ind_mod.text().strip(),
            "celda_marca": self.ed_c_m.text().strip(),
            "celda_modelo": self.ed_c_mod.text().strip(),
            "celda_capacidad": self.ed_c_cap.text().strip(),
            "celda_cantidad": self.spn_c_cant.value() or None,
            "caja_sumas_marca": self.ed_caja_m.text().strip(),
            "caja_sumas_modelo": self.ed_caja_mod.text().strip(),
            "observaciones_tecnicas": self.ed_obs.toPlainText().strip(),
        })
        try:
            self.saved_data = EquipoDesktopRepo.guardar_equipo_manual(self._eq.get("id"), payload)
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"No se pudo guardar la ficha:\n{exc}")


class ExpedienteBasculaDialog(QDialog):
    """Expediente completo de hardware, celdas de carga e historial RE/OSOCC y OS."""

    def __init__(self, equipo_det: dict[str, Any], puede_editar: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._det = equipo_det
        self._puede_editar = puede_editar
        self.hubo_cambio = False
        self.setWindowTitle(
            f"Expediente — {equipo_det.get('id_equipo') or equipo_det.get('numero_serie') or 'Báscula'}"
        )
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 920, 640)
        except Exception:
            self.resize(920, 640)
        self._build_ui()
        self._apply_theme()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._root_lay = root
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        eq = self._det
        hdr = QHBoxLayout()
        col_h = QVBoxLayout()
        col_h.setSpacing(2)
        titulo = f"{eq.get('cliente_nombre') or 'Cliente'} · {eq.get('sucursal_nombre') or 'Planta'}"
        self.lbl_head = QLabel(titulo)
        self.lbl_head.setProperty("role", "pageTitle")
        sub = f"Plataforma / ID: {eq.get('id_equipo') or '—'}   |   Serie: {eq.get('numero_serie') or '—'}   |   Ubicación: {eq.get('ubicacion') or '—'}"
        self.lbl_sub = QLabel(sub)
        self.lbl_sub.setProperty("role", "muted")
        col_h.addWidget(self.lbl_head)
        col_h.addWidget(self.lbl_sub)
        hdr.addLayout(col_h, 1)

        if self._puede_editar:
            btn_edit = QPushButton("Editar Ficha")
            btn_edit.setProperty("variant", "primary")
            btn_edit.clicked.connect(self._editar_ficha)
            hdr.addWidget(btn_edit)
        root.addLayout(hdr)

        # Resumen de Hardware
        hw_card = QFrame()
        hw_card.setProperty("card", True)
        hw_grid = QGridLayout(hw_card)
        hw_grid.setContentsMargins(14, 12, 14, 12)
        hw_grid.setSpacing(10)

        _iv_eq = parse_intervalos_lista(eq.get("intervalos") or eq.get("intervalos_json"))
        _mi_eq = bool(eq.get("es_multi_intervalo")) and len(_iv_eq) >= 2
        _u_eq = str(eq.get("unidad") or "kg").strip() or "kg"
        _cap_div_txt = (
            f"{eq.get('capacidad_max') or '—'} (Multi-intervalo)  |  {formatear_resumen_intervalos(_iv_eq, unidad=_u_eq, compacto=False)}"
            if _mi_eq
            else f"{eq.get('capacidad_max') or '—'}  |  d = {eq.get('division_min') or '—'}"
        )
        pares = [
            ("Báscula / Plataforma:", f"{eq.get('marca') or '—'} {eq.get('modelo') or ''} ({eq.get('tipo_instrumento') or 'Instrumento'})".strip()),
            ("Capacidad / División:", _cap_div_txt),
            ("Indicador:", f"{eq.get('indicador_marca') or eq.get('marca') or '—'} {eq.get('indicador_modelo') or eq.get('modelo') or ''} · S/N {eq.get('indicador_sn') or eq.get('numero_serie') or '—'}".strip()),
            ("Celdas de Carga:", formatear_resumen_celdas(eq)),
            ("Caja de Sumas:", f"{eq.get('caja_sumas_marca') or ''} {eq.get('caja_sumas_modelo') or '—'}".strip() + (f" ({eq.get('caja_sumas_canales')} ch)" if eq.get("caja_sumas_canales") else "")),
            ("Última Rev. Celdas:", f"{eq.get('ultima_revision_folio') or 'Sin revisión'} · {eq.get('ultima_revision_fecha') or '—'} · {eq.get('ultima_revision_tecnico') or '—'}"),
        ]
        for i, (lbl_t, val_t) in enumerate(pares):
            r_idx = i // 2
            c_idx = (i % 2) * 2
            l1 = QLabel(lbl_t)
            l1.setProperty("role", "muted")
            l2 = QLabel(val_t)
            l2.setWordWrap(True)
            f = QFont(l2.font())
            f.setBold(True)
            l2.setFont(f)
            hw_grid.addWidget(l1, r_idx, c_idx)
            hw_grid.addWidget(l2, r_idx, c_idx + 1)
        root.addWidget(hw_card)

        tabs = QTabWidget()
        self._tabs = tabs
        rev_list = eq.get("revisiones_celdas") or [
            h for h in (eq.get("historial") or [])
            if str(h.get("tipo_doc") or "").upper() in ("RE", "OSOCC", "OSOB")
        ]
        os_list = eq.get("ordenes_servicio") or [
            h for h in (eq.get("historial") or [])
            if str(h.get("tipo_doc") or "").upper() not in ("RE", "OSOCC", "OSOB")
        ]
        tabs.addTab(self._build_historial_scroll(rev_list, es_revision=True), f"Revisiones de Celdas RE / OSOCC ({len(rev_list)})")
        tabs.addTab(self._build_historial_scroll(os_list, es_revision=False), f"Órdenes de Servicio ({len(os_list)})")
        root.addWidget(tabs, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        b_close = QPushButton("Cerrar")
        b_close.clicked.connect(self.accept)
        foot.addWidget(b_close)
        root.addLayout(foot)

    def _build_historial_scroll(self, items: list[dict[str, Any]], es_revision: bool) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setProperty("canvas", True)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setSpacing(10)

        if not items:
            empty = QLabel(
                "Sin revisiones RE/OSOCC registradas para esta báscula." if es_revision
                else "Sin órdenes de servicio registradas para esta báscula."
            )
            empty.setProperty("role", "muted")
            lay.addWidget(empty)
            lay.addStretch()
            scroll.setWidget(inner)
            return scroll

        for ev in items:
            card = QFrame()
            card.setProperty("card", True)
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(12, 10, 12, 10)
            c_lay.setSpacing(6)

            top = QHBoxLayout()
            folio_txt = str(ev.get("folio") or "")
            lbl_f = QLabel(f"{ev.get('fecha') or '—'}   ·   {folio_txt}   ·   Técnico: {ev.get('tecnico_nombre') or '—'}")
            lbl_f.setProperty("role", "sectionTitle")
            top.addWidget(lbl_f, 1)

            btn_pdf = QPushButton("Ver PDF")
            btn_pdf.setFixedHeight(28)
            btn_pdf.clicked.connect(lambda _chk=False, item=ev: _abrir_pdf_historial(item, self))
            top.addWidget(btn_pdf)
            c_lay.addLayout(top)

            res = str(ev.get("resumen_tecnico") or "").strip()
            if res:
                lbl_r = QLabel(res)
                lbl_r.setWordWrap(True)
                lbl_r.setProperty("role", "muted")
                c_lay.addWidget(lbl_r)

            det = ev.get("detalle_celdas") or {}
            if isinstance(det, dict) and det:
                partes: list[str] = []
                if det.get("celda_marca") or det.get("celda_modelo"):
                    partes.append(f"Celdas: {det.get('celda_marca', '')} {det.get('celda_modelo', '')} ({det.get('celda_capacidad', '—')}, ×{det.get('celda_cantidad', '—')})")
                if det.get("estado_cables"):
                    partes.append(f"Cables: {det['estado_cables']}")
                if det.get("estado_conectores"):
                    partes.append(f"Conectores: {det['estado_conectores']}")
                fi = det.get("func_indicador")
                if isinstance(fi, dict) and "Caja Sumadora" in fi:
                    partes.append(f"Caja Sumadora: {'OK' if fi.get('Caja Sumadora') else 'Falla'}")
                if partes:
                    lbl_d = QLabel(" · ".join(partes))
                    lbl_d.setWordWrap(True)
                    c_lay.addWidget(lbl_d)

                # Tabla compacta de lecturas eléctricas Ohms / mV cuando existan
                lect = det.get("lecturas_ohms")
                if isinstance(lect, list) and lect and isinstance(lect[0], dict):
                    vals0 = lect[0].get("valores") or []
                    n_c = max(len(vals0), 1)
                    tbl_e = QTableWidget(len(lect), 2 + n_c)
                    tbl_e.setHorizontalHeaderLabels(["Parámetro Eléctrico", "Und"] + [f"C-{k+1}" for k in range(n_c)])
                    tbl_e.verticalHeader().setVisible(False)
                    tbl_e.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
                    tbl_e.setMaximumHeight(min(260, 28 + len(lect) * 22))
                    hh = tbl_e.horizontalHeader()
                    hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
                    for col_i in range(1, 2 + n_c):
                        hh.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
                    for r_i, row_e in enumerate(lect):
                        tbl_e.setItem(r_i, 0, QTableWidgetItem(str(row_e.get("param") or "")))
                        tbl_e.setItem(r_i, 1, QTableWidgetItem(str(row_e.get("und") or "")))
                        for ci, v in enumerate((row_e.get("valores") or [])[:n_c]):
                            it_v = QTableWidgetItem(str(v))
                            it_v.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                            tbl_e.setItem(r_i, 2 + ci, it_v)
                        tbl_e.setRowHeight(r_i, 22)
                    c_lay.addWidget(tbl_e)

            lay.addWidget(card)
        lay.addStretch()
        scroll.setWidget(inner)
        return scroll

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
            f"QTableWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; gridline-color: {PALETTE['divider']}; font-size: 11px; }}"
            f"QHeaderView::section {{ background: {PALETTE['table_header']}; color: {PALETTE['text_secondary']}; "
            f"padding: 4px; border: none; border-bottom: 1px solid {PALETTE['border']}; font-weight: 600; }}"
        )
        repolish_widget(self)

    def _editar_ficha(self) -> None:
        dlg = EditarBasculaDialog(self._det, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_data:
            self._det = dlg.saved_data
            self.hubo_cambio = True
            self.accept()


class BasculasCeldasTab(QWidget):
    """Pestaña principal en Sidebar 'Básculas y Celdas'."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._es_admin, self._puede_editar, self._rol = _permisos_basculas_celdas()
        from services.ui_perf import SwrCache
        self._swr = SwrCache(ttl_seconds=20.0)
        self._load_seq = 0
        self._page = 0
        self._page_size = 50
        self._total = 0
        self._rows: list[dict[str, Any]] = []
        self._suc_map: dict[int, list[tuple[int, str]]] = {}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(260)
        self._search_timer.timeout.connect(self._on_filters_changed)
        self._build_ui()
        self._theme_cb = lambda _m: self._apply_theme()
        theme_manager.subscribe(self._theme_cb)
        self.destroyed.connect(lambda *_: theme_manager.unsubscribe(self._theme_cb))
        self._apply_theme()
        QTimer.singleShot(80, self._load_catalog_filters)
        QTimer.singleShot(140, self.refresh)

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        self.setObjectName("basculas_celdas_tab")
        root = QVBoxLayout(self)
        self._root_lay = root
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Cabecera
        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(2)
        self.lbl_title = QLabel("Básculas y Celdas por Cliente")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel(
            "Consulta por Cliente -> Planta -> Plataforma las celdas de carga, caja de sumas e historial de revisiones RE / OSOCC y OS."
        )
        self.lbl_sub.setProperty("role", "muted")
        hdr_col.addWidget(self.lbl_title)
        hdr_col.addWidget(self.lbl_sub)
        hdr.addLayout(hdr_col, 1)

        self.btn_refresh = QPushButton("Actualizar")
        self.btn_refresh.setFixedHeight(34)
        self.btn_refresh.clicked.connect(self.refresh)
        hdr.addWidget(self.btn_refresh)

        if self._es_admin:
            self.btn_reconstruir = QPushButton("Reconstruir historial")
            self.btn_reconstruir.setProperty("variant", "primary")
            self.btn_reconstruir.setFixedHeight(34)
            self.btn_reconstruir.clicked.connect(self._on_reconstruir_clicked)
            hdr.addWidget(self.btn_reconstruir)
        root.addLayout(hdr)

        # Barra de filtros
        filt_card = QFrame()
        filt_card.setProperty("card", True)
        f_lay = QHBoxLayout(filt_card)
        f_lay.setContentsMargins(12, 10, 12, 10)
        f_lay.setSpacing(10)

        self.cmb_cliente = QComboBox()
        self.cmb_cliente.setEditable(True)
        self.cmb_cliente.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_cliente.setMinimumWidth(230)
        self.cmb_cliente.setFixedHeight(34)
        self.cmb_cliente.addItem("Todos los clientes", None)
        if self.cmb_cliente.completer():
            self.cmb_cliente.completer().setFilterMode(Qt.MatchFlag.MatchContains)
            self.cmb_cliente.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.cmb_cliente.currentIndexChanged.connect(self._on_cliente_filter_changed)
        f_lay.addWidget(self.cmb_cliente)

        self.cmb_sucursal = QComboBox()
        self.cmb_sucursal.setMinimumWidth(190)
        self.cmb_sucursal.setFixedHeight(34)
        self.cmb_sucursal.addItem("Todas las plantas / sucursales", None)
        self.cmb_sucursal.currentIndexChanged.connect(self._on_filters_changed)
        f_lay.addWidget(self.cmb_sucursal)

        self.chk_solo_revision = QCheckBox("Solo con revisión de celdas")
        self.chk_solo_revision.stateChanged.connect(self._on_filters_changed)
        f_lay.addWidget(self.chk_solo_revision)

        self.txt_buscar = QLineEdit()
        self.txt_buscar.setFixedHeight(34)
        self.txt_buscar.setPlaceholderText("Buscar plataforma/ID, serie, marca, modelo de celda, ubicación o folio RE...")
        self.txt_buscar.textChanged.connect(lambda _: self._search_timer.start())
        f_lay.addWidget(self.txt_buscar, 1)
        root.addWidget(filt_card)

        # Tabla principal monocromática full-width
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.cellClicked.connect(self._on_row_activated)
        self.table.cellDoubleClicked.connect(self._on_row_activated)

        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(False)
        for col in (0, 1, 2, 3):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 210)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 92)
        root.addWidget(self.table, 1)

        # Paginación
        pag = QHBoxLayout()
        self.lbl_status = QLabel("Mostrando 0 básculas")
        self.lbl_status.setProperty("role", "muted")
        pag.addWidget(self.lbl_status, 1)

        self.btn_prev = QPushButton("Anterior")
        self.btn_prev.clicked.connect(self._prev_page)
        self.lbl_pag = QLabel("Página 1")
        self.lbl_pag.setProperty("role", "muted")
        self.btn_next = QPushButton("Siguiente")
        self.btn_next.clicked.connect(self._next_page)
        pag.addWidget(self.btn_prev)
        pag.addWidget(self.lbl_pag)
        pag.addWidget(self.btn_next)
        root.addLayout(pag)

    def _apply_theme(self) -> None:
        self.table.setStyleSheet(
            f"QTableWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 8px; gridline-color: {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background: {PALETTE['table_header']}; color: {PALETTE['text_secondary']}; "
            f"border: none; border-bottom: 1px solid {PALETTE['border']}; padding: 8px; font-weight: 600; }}"
            f"QTableWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {PALETTE['divider']}; }}"
            f"QTableWidget::item:selected {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']}; }}"
        )
        repolish_widget(self)

    def _load_catalog_filters(self) -> None:
        w = _CatalogosWorker()
        w.signals.finished.connect(self._on_catalogs_loaded)
        QThreadPool.globalInstance().start(w)

    def _on_catalogs_loaded(self, data: dict[str, Any]) -> None:
        self.cmb_cliente.blockSignals(True)
        self.cmb_cliente.clear()
        self.cmb_cliente.addItem("Todos los clientes", None)
        for cid, nom in data.get("clientes") or []:
            self.cmb_cliente.addItem(nom, cid)
        self.cmb_cliente.blockSignals(False)

        self._suc_map = {}
        for sid, cid, nom in data.get("sucursales") or []:
            self._suc_map.setdefault(cid, []).append((sid, nom))

    def _on_cliente_filter_changed(self) -> None:
        cid = self.cmb_cliente.currentData()
        self.cmb_sucursal.blockSignals(True)
        self.cmb_sucursal.clear()
        self.cmb_sucursal.addItem("Todas las plantas / sucursales", None)
        if cid:
            for sid, nom in self._suc_map.get(int(cid), []):
                self.cmb_sucursal.addItem(nom, sid)
        self.cmb_sucursal.blockSignals(False)
        self._on_filters_changed()

    def _on_filters_changed(self) -> None:
        self._page = 0
        self.refresh()

    def _prev_page(self) -> None:
        if self._page > 0:
            self._page -= 1
            self.refresh()

    def _next_page(self) -> None:
        if (self._page + 1) * self._page_size < self._total:
            self._page += 1
            self.refresh()

    def on_tab_activated(self) -> None:
        if self._swr.is_stale():
            self.refresh()

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)
        self._rows = []

    def refresh(self) -> None:
        self._swr.invalidate()
        self._load_seq += 1
        seq = self._load_seq
        cid = self.cmb_cliente.currentData()
        sid = self.cmb_sucursal.currentData()
        q = self.txt_buscar.text().strip()
        solo = self.chk_solo_revision.isChecked()
        self.lbl_status.setText("Cargando básculas y celdas...")
        w = _ListarWorker(cid, sid, q, solo, self._page_size, self._page * self._page_size)
        w.signals.finished.connect(lambda data, s=seq: self._on_rows_loaded(data) if s == self._load_seq else None)
        w.signals.error.connect(lambda err, s=seq: self.lbl_status.setText(f"Error al cargar: {err}") if s == self._load_seq else None)
        QThreadPool.globalInstance().start(w)

    def _on_rows_loaded(self, data: dict[str, Any]) -> None:
        self._total = int(data.get("total") or 0)
        self._rows = data.get("equipos") or []
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self._rows))
            for idx, r in enumerate(self._rows):
                cl = str(r.get("cliente_nombre") or "—")
                suc = str(r.get("sucursal_nombre") or "").strip()
                col0 = f"{cl}\n{suc}" if suc else cl

                plat = str(r.get("id_equipo") or r.get("numero_serie") or "Sin ID")
                ubic = str(r.get("ubicacion") or "").strip()
                sn = str(r.get("numero_serie") or "").strip()
                col1 = f"{plat}" + (f" · SN {sn}" if sn and sn != plat else "") + (f"\n{ubic}" if ubic else "")

                mk_mod = " ".join(p for p in (r.get("marca"), r.get("modelo")) if p) or "—"
                cap = str(r.get("capacidad_max") or "—")
                _iv_row = parse_intervalos_lista(r.get("intervalos") or r.get("intervalos_json"))
                _mi_row = bool(r.get("es_multi_intervalo")) and len(_iv_row) >= 2
                col2 = f"{mk_mod}\nCap: {cap}" + (f" · Multi-int ({len(_iv_row)})" if _mi_row else "")

                col3 = formatear_resumen_celdas(r)
                if r.get("caja_sumas_modelo"):
                    col3 = f"{col3}\nCaja: {r.get('caja_sumas_marca') or ''} {r.get('caja_sumas_modelo')}".strip()

                rev_f = str(r.get("ultima_revision_folio") or "").strip()
                rev_dt = str(r.get("ultima_revision_fecha") or "").strip()
                rev_tc = str(r.get("ultima_revision_tecnico") or "").strip()
                col4 = f"{rev_dt} · {rev_f}\n{rev_tc}".strip(" ·\n") if (rev_f or rev_dt) else "Sin revisión RE/OSOCC"

                tot_rev = int(r.get("total_revisiones") or 0)
                tot_srv = int(r.get("total_servicios") or 0)
                col5 = f"{tot_rev} rev · {tot_srv} serv"

                for c_i, txt in enumerate((col0, col1, col2, col3, col4, col5)):
                    it = QTableWidgetItem(txt)
                    it.setData(Qt.ItemDataRole.UserRole, r)
                    if c_i == 5:
                        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.table.setItem(idx, c_i, it)
                self.table.setRowHeight(idx, 48)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
        self._swr.mark_fresh()

        total_pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        self.lbl_pag.setText(f"Página {self._page + 1} de {total_pages}")
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled((self._page + 1) * self._page_size < self._total)
        self.lbl_status.setText(f"Mostrando {len(self._rows)} de {self._total} plataformas / básculas")

    def _on_row_activated(self, row: int, _col: int) -> None:
        if row < 0 or row >= len(self._rows):
            return
        eq_id = self._rows[row].get("id")
        if not eq_id:
            return
        w = _DetalleWorker(int(eq_id))
        w.signals.finished.connect(self._abrir_expediente)
        w.signals.error.connect(lambda err: QMessageBox.warning(self, "Expediente", err))
        QThreadPool.globalInstance().start(w)

    def _abrir_expediente(self, det: Optional[dict[str, Any]]) -> None:
        if not det:
            return
        dlg = ExpedienteBasculaDialog(det, puede_editar=self._puede_editar, parent=self)
        dlg.exec()
        if dlg.hubo_cambio:
            self.refresh()

    def _on_reconstruir_clicked(self) -> None:
        if hasattr(self, "btn_reconstruir"):
            self.btn_reconstruir.setEnabled(False)
            self.btn_reconstruir.setText("Reconstruyendo...")
        w = _BackfillWorker()
        w.signals.finished.connect(self._on_backfill_done)
        w.signals.error.connect(self._on_backfill_err)
        QThreadPool.globalInstance().start(w)

    def _on_backfill_done(self, stats: dict[str, Any]) -> None:
        if hasattr(self, "btn_reconstruir"):
            self.btn_reconstruir.setEnabled(True)
            self.btn_reconstruir.setText("Reconstruir historial")
        show_toast(
            self,
            f"Backfill completo: {stats.get('equipos_registrados', 0)} básculas, "
            f"{stats.get('equipos_con_celdas', 0)} con celdas, "
            f"{stats.get('revisiones_celdas_re_osocc', 0)} rev RE/OSOCC.",
            level="success",
        )
        self.refresh()

    def _on_backfill_err(self, err: str) -> None:
        if hasattr(self, "btn_reconstruir"):
            self.btn_reconstruir.setEnabled(True)
            self.btn_reconstruir.setText("Reconstruir historial")
        QMessageBox.critical(self, "Reconstruir Historial", err)

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens
        is_compact = (profile == ResponsiveProfile.COMPACT)
        p = get_density_tokens(profile)["page_pad"]
        if hasattr(self, "_root_lay") and self._root_lay is not None:
            self._root_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._root_lay.setSpacing(8 if is_compact else 12)
