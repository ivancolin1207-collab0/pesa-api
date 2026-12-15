# -*- coding: utf-8 -*-
"""
equipos_activos_tab.py — Módulo "Básculas / Activos" (Expediente Maestro por Cliente, v4.2.0).

Muestra el catálogo autónomo de básculas y celdas de carga construido desde
todos los formatos reales (`OS`, `RE`, `OSOB`, `OSOCC`, `LP`, `LV`, `RMA`).
Diseño 100% Apple Minimalista en Modo Claro y Modo Oscuro (cero fondos blancos
hardcoded, carga no bloqueante con QThreadPool, paginación y expediente detallado).
"""
from __future__ import annotations

import logging
import math
import os
import subprocess
import sys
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
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from services.equipo_service import EquipoDesktopRepo, formatear_resumen_celdas
from ui.theme import PALETTE, repolish_widget, theme_manager

logger = logging.getLogger(__name__)

_COL_CLIENTE = 0
_COL_ID_UBIC = 1
_COL_MARCA_MOD = 2
_COL_SERIE = 3
_COL_CAP_DIV = 4
_COL_CELDAS = 5
_COL_ULT_REV = 6
_COL_ULT_OS = 7

_HEADERS = [
    "Cliente / Sucursal",
    "ID / Ubicación",
    "Marca y Modelo",
    "N° Serie",
    "Cap. / Div.",
    "Celdas de Carga",
    "Última Revisión",
    "Última OS",
]


def _es_admin_o_recepcion() -> tuple[bool, str]:
    try:
        from auth.session_context import es_admin, session
        if session and session.is_authenticated:
            rol = (getattr(session, "role", "") or "").strip().lower()
            return bool(es_admin(session)), rol
    except Exception:
        pass
    return True, "admin"


def _abrir_pdf_equipo(pdf_path: Optional[str], pdf_url: Optional[str], parent: Optional[QWidget] = None) -> None:
    p = str(pdf_path or "").strip()
    u = str(pdf_url or "").strip()
    target = ""
    if p and Path(p).is_file():
        target = p
    elif u.startswith("http://") or u.startswith("https://"):
        target = u
    elif u:
        target = f"https://pesa-api-za9i.onrender.com{u if u.startswith('/') else '/' + u}"
    if not target:
        QMessageBox.information(parent, "Sin PDF", "Este folio aún no tiene archivo PDF asociado.")
        return
    try:
        if sys.platform == "win32":
            os.startfile(target)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception as exc:
        QMessageBox.warning(parent, "Abrir PDF", f"No se pudo abrir el documento:\n{exc}")


class _Signals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)


class _ListarEquiposTask(QRunnable):
    def __init__(self, cliente_id: Optional[int], sucursal_id: Optional[int], q: str, solo_con_revision: bool, limit: int, offset: int):
        super().__init__()
        self.signals = _Signals()
        self._args = (cliente_id, sucursal_id, q, solo_con_revision, limit, offset)

    def run(self) -> None:
        try:
            res = EquipoDesktopRepo.listar_equipos(*self._args)
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _DetalleEquipoTask(QRunnable):
    def __init__(self, equipo_id: int):
        super().__init__()
        self.signals = _Signals()
        self._equipo_id = int(equipo_id)

    def run(self) -> None:
        try:
            res = EquipoDesktopRepo.obtener_equipo_detalle(self._equipo_id)
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _BackfillTask(QRunnable):
    def __init__(self):
        super().__init__()
        self.signals = _Signals()

    def run(self) -> None:
        try:
            res = EquipoDesktopRepo.backfill_sync()
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _GuardarEquipoManualTask(QRunnable):
    def __init__(self, equipo_id: Optional[int], data: dict[str, Any]):
        super().__init__()
        self.signals = _Signals()
        self._equipo_id = equipo_id
        self._data = data

    def run(self) -> None:
        try:
            res = EquipoDesktopRepo.guardar_equipo_manual(self._equipo_id, self._data)
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _EditarEquipoDialog(QDialog):
    """Formulario modal Apple minimalista para curar manualmente una ficha (Solo Admin)."""

    def __init__(self, eq: dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._eq = dict(eq or {})
        self.setWindowTitle("Editar Ficha Técnica de Báscula")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 640, 600)
        except Exception:
            self.setMinimumWidth(520)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_t = QLabel("Curación Manual del Expediente Técnico")
        lbl_t.setProperty("role", "subSectionTitle")
        root.addWidget(lbl_t)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body.setStyleSheet("background: transparent;")
        form = QFormLayout(body)
        form.setSpacing(10)

        self._fields: dict[str, QLineEdit] = {}
        specs = [
            ("id_equipo", "ID Indicador / Equipo"),
            ("numero_serie", "N° de Serie"),
            ("marca", "Marca"),
            ("modelo", "Modelo"),
            ("ubicacion", "Ubicación en Planta"),
            ("tipo_instrumento", "Tipo de Instrumento"),
            ("capacidad_max", "Capacidad Máxima"),
            ("division_min", "División Mínima"),
            ("funcionamiento", "Funcionamiento"),
            ("indicador_marca", "Indicador — Marca"),
            ("indicador_modelo", "Indicador — Modelo"),
            ("indicador_sn", "Indicador — N° de Serie"),
            ("celda_marca", "Celdas — Marca"),
            ("celda_modelo", "Celdas — Modelo"),
            ("celda_capacidad", "Celdas — Capacidad Individual"),
            ("celda_tipo", "Celdas — Tipo"),
            ("caja_sumas_marca", "Caja de Sumas — Marca"),
            ("caja_sumas_modelo", "Caja de Sumas — Modelo"),
        ]
        for key, label in specs:
            le = QLineEdit(str(self._eq.get(key) or ""))
            le.setFixedHeight(34)
            self._fields[key] = le
            form.addRow(label, le)

        self._spn_celda_cant = QSpinBox()
        self._spn_celda_cant.setRange(0, 64)
        self._spn_celda_cant.setValue(int(self._eq.get("celda_cantidad") or 0))
        self._spn_celda_cant.setFixedHeight(34)
        form.addRow("Celdas — Cantidad", self._spn_celda_cant)

        self._spn_pts_apoyo = QSpinBox()
        self._spn_pts_apoyo.setRange(0, 32)
        self._spn_pts_apoyo.setValue(int(self._eq.get("puntos_apoyo") or 0))
        self._spn_pts_apoyo.setFixedHeight(34)
        form.addRow("Puntos de Apoyo", self._spn_pts_apoyo)

        self._txt_obs = QTextEdit(str(self._eq.get("observaciones_tecnicas") or ""))
        self._txt_obs.setMaximumHeight(85)
        form.addRow("Observaciones Técnicas", self._txt_obs)

        scroll.setWidget(body)
        root.addWidget(scroll, stretch=1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Guardar Cambios")
        btn_save.setProperty("variant", "primary")
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def collected_data(self) -> dict[str, Any]:
        out = {k: le.text().strip() for k, le in self._fields.items()}
        out["celda_cantidad"] = self._spn_celda_cant.value() or None
        out["puntos_apoyo"] = self._spn_pts_apoyo.value() or None
        out["observaciones_tecnicas"] = self._txt_obs.toPlainText().strip()
        return out


class ExpedienteEquipoDialog(QDialog):
    """Dialog de solo consulta (con edición para Admin) mostrando el expediente
    completo de una báscula, sus celdas de carga e historial cronológico.
    """

    equipo_actualizado = pyqtSignal()

    def __init__(self, equipo_id: int, is_admin: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._equipo_id = int(equipo_id)
        self._is_admin = bool(is_admin)
        self._eq_data: dict[str, Any] = {}
        self.setWindowTitle("Expediente Maestro de Báscula")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 940, 640)
        except Exception:
            self.resize(940, 640)
        self._build_shell()
        self._cargar_detalle()

    def _build_shell(self) -> None:
        self.setObjectName("expediente_equipo_dialog")
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(14)

        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(2)
        self._lbl_title = QLabel("Cargando expediente...")
        self._lbl_title.setProperty("role", "pageTitle")
        self._lbl_sub = QLabel("")
        self._lbl_sub.setProperty("role", "muted")
        hdr_col.addWidget(self._lbl_title)
        hdr_col.addWidget(self._lbl_sub)
        hdr.addLayout(hdr_col, stretch=1)

        if self._is_admin:
            self._btn_edit = QPushButton("Editar ficha")
            self._btn_edit.setProperty("variant", "secondary")
            self._btn_edit.setEnabled(False)
            self._btn_edit.clicked.connect(self._on_editar_ficha)
            hdr.addWidget(self._btn_edit)

        btn_close = QPushButton("Cerrar")
        btn_close.setProperty("variant", "secondary")
        btn_close.clicked.connect(self.accept)
        hdr.addWidget(btn_close)
        root.addLayout(hdr)

        # Dos tarjetas resumen: Instrumento + Celdas / Indicador
        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)

        self._card_inst = QFrame()
        self._card_inst.setProperty("subCard", True)
        inst_lay = QVBoxLayout(self._card_inst)
        inst_lay.setContentsMargins(14, 12, 14, 12)
        inst_lay.setSpacing(6)
        t1 = QLabel("INSTRUMENTO Y METROLOGÍA")
        t1.setProperty("role", "sectionLabel")
        self._lbl_inst_body = QLabel("—")
        self._lbl_inst_body.setWordWrap(True)
        inst_lay.addWidget(t1)
        inst_lay.addWidget(self._lbl_inst_body)
        cards_row.addWidget(self._card_inst, stretch=1)

        self._card_celdas = QFrame()
        self._card_celdas.setProperty("subCard", True)
        cel_lay = QVBoxLayout(self._card_celdas)
        cel_lay.setContentsMargins(14, 12, 14, 12)
        cel_lay.setSpacing(6)
        t2 = QLabel("INDICADOR, CELDAS DE CARGA Y CAJA DE SUMAS")
        t2.setProperty("role", "sectionLabel")
        self._lbl_celdas_body = QLabel("—")
        self._lbl_celdas_body.setWordWrap(True)
        cel_lay.addWidget(t2)
        cel_lay.addWidget(self._lbl_celdas_body)
        cards_row.addWidget(self._card_celdas, stretch=1)
        root.addLayout(cards_row)

        lbl_hist = QLabel("Historial Cronológico de Servicios y Revisiones")
        lbl_hist.setProperty("role", "subSectionTitle")
        root.addWidget(lbl_hist)

        self._tbl_hist = QTableWidget(0, 6)
        self._tbl_hist.setHorizontalHeaderLabels(["Folio", "Tipo", "Fecha", "Técnico", "Resumen Técnico", "PDF"])
        self._tbl_hist.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl_hist.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tbl_hist.verticalHeader().setVisible(False)
        self._tbl_hist.setAlternatingRowColors(False)
        hh = self._tbl_hist.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self._tbl_hist.setColumnWidth(5, 86)
        root.addWidget(self._tbl_hist, stretch=1)

    def _cargar_detalle(self) -> None:
        task = _DetalleEquipoTask(self._equipo_id)
        task.signals.finished.connect(self._on_detalle_loaded)
        task.signals.error.connect(lambda err: QMessageBox.warning(self, "Expediente", f"Error cargando detalle:\n{err}"))
        QThreadPool.globalInstance().start(task)

    def _on_detalle_loaded(self, data: Any) -> None:
        if not isinstance(data, dict):
            self._lbl_title.setText("Equipo no encontrado")
            return
        self._eq_data = data
        if hasattr(self, "_btn_edit"):
            self._btn_edit.setEnabled(True)

        id_txt = data.get("id_equipo") or "Sin ID"
        mk_md = " ".join(x for x in (data.get("marca"), data.get("modelo")) if x) or "Báscula registrada"
        self._lbl_title.setText(f"{id_txt} · {mk_md}")
        sub = " · ".join(x for x in (data.get("cliente_nombre"), data.get("sucursal_nombre"), f"SN: {data.get('numero_serie') or '—'}") if x)
        self._lbl_sub.setText(sub)

        exc_txt = "No aplica" if data.get("aplica_excentricidad") is False else ("Aplica" if data.get("aplica_excentricidad") is True else "—")
        if data.get("motivo_no_excentricidad"):
            exc_txt += f" ({data['motivo_no_excentricidad']})"
        inst_lines = [
            f"<b>Tipo:</b> {data.get('tipo_instrumento') or '—'} &nbsp;&nbsp; <b>Ubicación:</b> {data.get('ubicacion') or '—'}",
            f"<b>Capacidad Máx.:</b> {data.get('capacidad_max') or '—'} &nbsp;&nbsp; <b>División Mín.:</b> {data.get('division_min') or '—'}",
            f"<b>Funcionamiento:</b> {data.get('funcionamiento') or '—'} &nbsp;&nbsp; <b>Puntos apoyo:</b> {data.get('puntos_apoyo') or '—'}",
            f"<b>Excentricidad:</b> {exc_txt} &nbsp;&nbsp; <b>Sustitución:</b> {'Sí' if data.get('aplica_cargas_sustitucion') else 'No'}",
            f"<b>Última OS:</b> {data.get('ultimo_folio') or '—'} ({data.get('ultima_fecha_servicio') or '—'})",
        ]
        self._lbl_inst_body.setText("<br>".join(inst_lines))

        ind_txt = " ".join(x for x in (data.get("indicador_marca"), data.get("indicador_modelo")) if x) or "—"
        if data.get("indicador_sn"):
            ind_txt += f" (SN: {data['indicador_sn']})"
        caja_txt = " ".join(x for x in (data.get("caja_sumas_marca"), data.get("caja_sumas_modelo")) if x) or "—"
        if data.get("caja_sumas_canales"):
            caja_txt += f" ({data['caja_sumas_canales']} ch)"
        cel_lines = [
            f"<b>Indicador:</b> {ind_txt}",
            f"<b>Celdas de carga:</b> {formatear_resumen_celdas(data)}",
            f"<b>Tipo celda:</b> {data.get('celda_tipo') or '—'} &nbsp;&nbsp; <b>Caja sumas:</b> {caja_txt}",
            f"<b>Última revisión:</b> {data.get('ultima_revision_folio') or '—'} ({data.get('ultima_revision_fecha') or '—'})"
            + (f" por {data['ultima_revision_tecnico']}" if data.get("ultima_revision_tecnico") else ""),
            f"<b>Obs.:</b> {(data.get('observaciones_tecnicas') or '—')[:160]}",
        ]
        self._lbl_celdas_body.setText("<br>".join(cel_lines))

        hist = list(data.get("historial") or [])
        self._tbl_hist.setRowCount(len(hist))
        for row_idx, h in enumerate(hist):
            self._tbl_hist.setRowHeight(row_idx, 38)
            self._tbl_hist.setItem(row_idx, 0, QTableWidgetItem(str(h.get("folio") or "")))
            self._tbl_hist.setItem(row_idx, 1, QTableWidgetItem(str(h.get("tipo_doc") or "")))
            self._tbl_hist.setItem(row_idx, 2, QTableWidgetItem(str(h.get("fecha") or "—")))
            self._tbl_hist.setItem(row_idx, 3, QTableWidgetItem(str(h.get("tecnico_nombre") or "—")))
            res_txt = str(h.get("resumen_tecnico") or h.get("tipo_servicio") or h.get("estado") or "—")
            self._tbl_hist.setItem(row_idx, 4, QTableWidgetItem(res_txt))
            btn_pdf = QPushButton("Ver PDF")
            btn_pdf.setProperty("variant", "ghost")
            btn_pdf.setFixedHeight(28)
            has_pdf = bool(h.get("pdf_path") or h.get("pdf_url"))
            btn_pdf.setEnabled(has_pdf)
            btn_pdf.clicked.connect(lambda _c=False, hp=h.get("pdf_path"), hu=h.get("pdf_url"): _abrir_pdf_equipo(hp, hu, self))
            self._tbl_hist.setCellWidget(row_idx, 5, btn_pdf)

    def _on_editar_ficha(self) -> None:
        if not self._eq_data:
            return
        dlg = _EditarEquipoDialog(self._eq_data, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        updates = dlg.collected_data()
        task = _GuardarEquipoManualTask(self._equipo_id, updates)
        task.signals.finished.connect(self._on_edit_saved)
        task.signals.error.connect(lambda e: QMessageBox.warning(self, "Guardar", f"No se pudo guardar:\n{e}"))
        QThreadPool.globalInstance().start(task)

    def _on_edit_saved(self, detalle: Any) -> None:
        if isinstance(detalle, dict):
            self._on_detalle_loaded(detalle)
        self.equipo_actualizado.emit()


class EquiposActivosTab(QWidget):
    """Pestaña consultable 'Básculas / Activos' dentro de Catálogos (Admin & Recepción)."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._is_admin, self._rol = _es_admin_o_recepcion()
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
        self._theme_cb = lambda _is_dark: self._apply_theme()
        theme_manager.subscribe(self._theme_cb)
        self.destroyed.connect(lambda *_: theme_manager.unsubscribe(self._theme_cb))
        QTimer.singleShot(80, self._load_catalog_filters)
        QTimer.singleShot(140, self.refresh)

    def _build_ui(self) -> None:
        self.setObjectName("equipos_activos_tab")
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Cabecera
        hdr = QHBoxLayout()
        hdr_txt = QVBoxLayout()
        hdr_txt.setSpacing(2)
        self._lbl_title = QLabel("Básculas / Activos por Cliente")
        self._lbl_title.setProperty("role", "subSectionTitle")
        self._lbl_sub = QLabel("Expediente maestro autónomo alimentado desde OS, RE, OSOB, OSOCC, LP, LV y RMA.")
        self._lbl_sub.setProperty("role", "muted")
        hdr_txt.addWidget(self._lbl_title)
        hdr_txt.addWidget(self._lbl_sub)
        hdr.addLayout(hdr_txt, stretch=1)

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setProperty("variant", "secondary")
        self._btn_refresh.setFixedHeight(34)
        self._btn_refresh.clicked.connect(self.refresh)
        hdr.addWidget(self._btn_refresh)

        if self._is_admin:
            self._btn_reconstruir = QPushButton("Reconstruir desde historial")
            self._btn_reconstruir.setProperty("variant", "primary")
            self._btn_reconstruir.setFixedHeight(34)
            self._btn_reconstruir.clicked.connect(self._on_reconstruir_clicked)
            hdr.addWidget(self._btn_reconstruir)

        root.addLayout(hdr)

        # Barra de filtros
        filt = QFrame()
        filt.setProperty("subCard", True)
        f_lay = QHBoxLayout(filt)
        f_lay.setContentsMargins(12, 10, 12, 10)
        f_lay.setSpacing(10)

        self.cmb_cliente = QComboBox()
        self.cmb_cliente.setMinimumWidth(210)
        self.cmb_cliente.setFixedHeight(34)
        self.cmb_cliente.addItem("Todos los clientes", None)
        self.cmb_cliente.currentIndexChanged.connect(self._on_cliente_filter_changed)
        f_lay.addWidget(self.cmb_cliente)

        self.cmb_sucursal = QComboBox()
        self.cmb_sucursal.setMinimumWidth(180)
        self.cmb_sucursal.setFixedHeight(34)
        self.cmb_sucursal.addItem("Todas las sucursales", None)
        self.cmb_sucursal.currentIndexChanged.connect(self._on_filters_changed)
        f_lay.addWidget(self.cmb_sucursal)

        self.chk_solo_revision = QCheckBox("Con celdas / revisión")
        self.chk_solo_revision.stateChanged.connect(self._on_filters_changed)
        f_lay.addWidget(self.chk_solo_revision)

        self.txt_buscar = QLineEdit()
        self.txt_buscar.setFixedHeight(34)
        self.txt_buscar.setPlaceholderText("Buscar por ID, N° serie, marca, modelo, ubicación o modelo de celda...")
        self.txt_buscar.textChanged.connect(lambda _: self._search_timer.start())
        f_lay.addWidget(self.txt_buscar, stretch=1)
        root.addWidget(filt)

        # Tabla monocromática minimalista full-width
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.cellDoubleClicked.connect(self._on_row_activated)
        self.table.cellClicked.connect(self._on_row_clicked)

        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(False)
        for col in (_COL_CLIENTE, _COL_ID_UBIC, _COL_MARCA_MOD, _COL_CELDAS):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        for col, width in ((_COL_SERIE, 130), (_COL_CAP_DIV, 118), (_COL_ULT_REV, 165), (_COL_ULT_OS, 145)):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        root.addWidget(self.table, stretch=1)

        # Paginación
        pag = QHBoxLayout()
        self._lbl_status = QLabel("Mostrando 0 básculas")
        self._lbl_status.setProperty("role", "muted")
        pag.addWidget(self._lbl_status)
        pag.addStretch()

        self._btn_prev = QPushButton("Anterior")
        self._btn_prev.setProperty("variant", "secondary")
        self._btn_prev.setFixedHeight(30)
        self._btn_prev.clicked.connect(self._prev_page)
        pag.addWidget(self._btn_prev)

        self._lbl_page = QLabel("Página 1 de 1")
        self._lbl_page.setProperty("role", "muted")
        pag.addWidget(self._lbl_page)

        self._btn_next = QPushButton("Siguiente")
        self._btn_next.setProperty("variant", "secondary")
        self._btn_next.setFixedHeight(30)
        self._btn_next.clicked.connect(self._next_page)
        pag.addWidget(self._btn_next)
        root.addLayout(pag)

        self._apply_theme()

    def _apply_theme(self) -> None:
        repolish_widget(self)

    def _load_catalog_filters(self) -> None:
        try:
            from models.catalogo import cliente_repo, sucursal_repo
            clientes = cliente_repo.get_all() if hasattr(cliente_repo, "get_all") else []
            self.cmb_cliente.blockSignals(True)
            self.cmb_cliente.clear()
            self.cmb_cliente.addItem("Todos los clientes", None)
            seen_c: set[int] = set()
            for c in clientes:
                cid = int(c.get("id") or 0)
                if not cid or cid in seen_c:
                    continue
                seen_c.add(cid)
                self.cmb_cliente.addItem(str(c.get("razon_social") or c.get("nombre") or f"Cliente {cid}"), cid)
            self.cmb_cliente.blockSignals(False)

            sucs = sucursal_repo.get_all() if hasattr(sucursal_repo, "get_all") else []
            suc_map: dict[int, list[tuple[int, str]]] = {}
            for s in sucs:
                cid = int(s.get("cliente_id") or 0)
                sid = int(s.get("id") or 0)
                nom = str(s.get("nombre_sucursal") or s.get("direccion") or f"Sucursal {sid}").strip()
                if cid and sid:
                    suc_map.setdefault(cid, []).append((sid, nom))
            self._suc_map = suc_map
        except Exception as exc:
            logger.debug("Filtros clientes/sucursales omitidos en EquiposActivosTab: %s", exc)

    def _on_cliente_filter_changed(self) -> None:
        cid = self.cmb_cliente.currentData()
        self.cmb_sucursal.blockSignals(True)
        self.cmb_sucursal.clear()
        self.cmb_sucursal.addItem("Todas las sucursales", None)
        if cid and int(cid) in self._suc_map:
            for sid, nom in self._suc_map[int(cid)]:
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
        max_page = max(0, math.ceil(self._total / self._page_size) - 1)
        if self._page < max_page:
            self._page += 1
            self.refresh()

    def refresh(self) -> None:
        self._btn_refresh.setEnabled(False)
        self._lbl_status.setText("Consultando básculas...")
        task = _ListarEquiposTask(
            cliente_id=self.cmb_cliente.currentData(),
            sucursal_id=self.cmb_sucursal.currentData(),
            q=self.txt_buscar.text().strip(),
            solo_con_revision=self.chk_solo_revision.isChecked(),
            limit=self._page_size,
            offset=self._page * self._page_size,
        )
        task.signals.finished.connect(self._on_equipos_loaded)
        task.signals.error.connect(self._on_equipos_error)
        QThreadPool.globalInstance().start(task)

    def _on_equipos_loaded(self, payload: Any) -> None:
        self._btn_refresh.setEnabled(True)
        data = payload if isinstance(payload, dict) else {}
        self._total = int(data.get("total") or 0)
        self._rows = list(data.get("equipos") or [])
        self._render_rows()

    def _on_equipos_error(self, err: str) -> None:
        self._btn_refresh.setEnabled(True)
        self._lbl_status.setText("No disponible offline o error al consultar")
        logger.debug("EquiposActivosTab error: %s", err)

    def _render_rows(self) -> None:
        self.table.setRowCount(len(self._rows))
        muted_col = QColor(PALETTE.get("text_muted", "#6E6E73"))
        for idx, r in enumerate(self._rows):
            self.table.setRowHeight(idx, 46)
            cl_suc = str(r.get("cliente_nombre") or "—")
            if r.get("sucursal_nombre"):
                cl_suc += f"\n{r['sucursal_nombre']}"
            id_ub = str(r.get("id_equipo") or "—")
            if r.get("ubicacion"):
                id_ub += f"\n{r['ubicacion']}"
            mk_md = " ".join(x for x in (r.get("marca"), r.get("modelo")) if x) or "—"
            if r.get("tipo_instrumento"):
                mk_md += f"\n{r['tipo_instrumento']}"
            sn = str(r.get("numero_serie") or "—")
            cap = str(r.get("capacidad_max") or "—")
            div = str(r.get("division_min") or "—")
            cap_div = f"{cap}\n{div}" if (cap != "—" or div != "—") else "—"
            celdas = str(r.get("resumen_celdas") or formatear_resumen_celdas(r))
            ult_rev = "—"
            if r.get("ultima_revision_folio") or r.get("ultima_revision_fecha"):
                f_rev = str(r.get("ultima_revision_fecha") or "")
                t_rev = str(r.get("ultima_revision_tecnico") or "")
                fol_r = str(r.get("ultima_revision_folio") or "")
                ult_rev = f"{fol_r} ({f_rev})".strip()
                if t_rev:
                    ult_rev += f"\n{t_rev}"
            ult_os = str(r.get("ultimo_folio") or "—")
            if r.get("ultima_fecha_servicio"):
                ult_os += f"\n{r['ultima_fecha_servicio']}"

            vals = [cl_suc, id_ub, mk_md, sn, cap_div, celdas, ult_rev, ult_os]
            for c_idx, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
                it.setToolTip(txt.replace("\n", " · "))
                if txt == "—":
                    it.setForeground(muted_col)
                if c_idx in (_COL_SERIE, _COL_CAP_DIV, _COL_ULT_OS):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
                else:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(idx, c_idx, it)

        total_pages = max(1, math.ceil(self._total / self._page_size))
        self._lbl_page.setText(f"Página {self._page + 1} de {total_pages}")
        self._lbl_status.setText(f"Mostrando {len(self._rows)} de {self._total} báscula(s) registradas")
        self._btn_prev.setEnabled(self._page > 0)
        self._btn_next.setEnabled((self._page + 1) < total_pages)

    def _on_row_clicked(self, row: int, _col: int) -> None:
        self._open_row(row)

    def _on_row_activated(self, row: int, _col: int) -> None:
        self._open_row(row)

    def _open_row(self, row: int) -> None:
        it = self.table.item(row, 0)
        if not it:
            return
        eq_id = it.data(Qt.ItemDataRole.UserRole)
        if not eq_id:
            return
        dlg = ExpedienteEquipoDialog(int(eq_id), is_admin=self._is_admin, parent=self)
        dlg.equipo_actualizado.connect(self.refresh)
        dlg.exec()

    def _on_reconstruir_clicked(self) -> None:
        if not self._is_admin:
            return
        resp = QMessageBox.question(
            self,
            "Reconstruir Expediente Maestro",
            "Se analizarán todas las órdenes reales históricas (OS, RE, OSOB, OSOCC, LP, LV y RMA), "
            "excluyendo Modo Entrenamiento y órdenes canceladas, para actualizar básculas y celdas.\n\n¿Continuar?",
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._btn_reconstruir.setEnabled(False)
        self._btn_reconstruir.setText("Reconstruyendo...")
        task = _BackfillTask()
        task.signals.finished.connect(self._on_backfill_done)
        task.signals.error.connect(self._on_backfill_err)
        QThreadPool.globalInstance().start(task)

    def _on_backfill_done(self, res: Any) -> None:
        self._btn_reconstruir.setEnabled(True)
        self._btn_reconstruir.setText("Reconstruir desde historial")
        d = res if isinstance(res, dict) else {}
        QMessageBox.information(
            self,
            "Reconstrucción Completada",
            f"Órdenes reales analizadas: {d.get('ordenes_analizadas', 0)}\n"
            f"Básculas registradas: {d.get('equipos_registrados', 0)}\n"
            f"Con datos de celdas: {d.get('equipos_con_celdas', 0)}\n"
            f"Eventos en historial: {d.get('historial_eventos', 0)}",
        )
        self._page = 0
        self.refresh()

    def _on_backfill_err(self, err: str) -> None:
        self._btn_reconstruir.setEnabled(True)
        self._btn_reconstruir.setText("Reconstruir desde historial")
        QMessageBox.critical(self, "Error en Reconstrucción", f"No se pudo completar el backfill:\n{err}")
