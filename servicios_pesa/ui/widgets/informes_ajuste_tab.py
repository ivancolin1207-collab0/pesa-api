# -*- coding: utf-8 -*-
"""Módulo "Informes de Ajuste" (NOM-010-SCFI-1994) para Windows PyQt6.

Incluye:
  - Bandeja de Informes generados + selección rápida de OS de Ajuste para generar borrador.
  - Editor vivo de Instrumento, Clase de Exactitud automática NOM-010 y tabla de EMT en servicio (2×).
  - Multi-selector de Patrones de Referencia (11 juegos oficiales precargados).
  - Tabla Antes vs. Después con cálculo automático de Error Inicial, Error Final, EMT y Cumplimiento.
  - Flujo de Revisión/Firma (estampa firma guardada de Admin / Logística / Recepción), vista previa PDF 2 págs
    y envío por correo obligatorio con CC automático a recepcion@basculaspesa.com.mx.
"""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtCore import QUrl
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
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from auth.session_context import session
from nom010_engine import clasificar_instrumento_nom010, evaluar_mediciones_nom010
from services.informe_ajuste_service import (
    DEFAULT_TRAZABILIDAD,
    InformeAjusteDesktopRepo,
    puede_revisar_informe,
)
from ui.theme import PALETTE, repolish_widget, show_toast, theme_manager

logger = logging.getLogger("ui.informes_ajuste_tab")


class SeleccionarOSDailog(QDialog):
    """Selector de OS existente de Ajuste para generar un Informe de Servicio."""

    def __init__(self, repo: InformeAjusteDesktopRepo, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._repo = repo
        self.folio_elegido: Optional[str] = None
        self.setWindowTitle("Generar Informe de Ajuste desde OS")
        self.resize(760, 440)
        self._build_ui()
        self._apply_theme()
        self._load()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lbl = QLabel("Selecciona una Orden de Servicio para precargar equipo, mediciones y firma del técnico:")
        lbl.setProperty("role", "muted")
        lay.addWidget(lbl)

        self.ed_filtro = QLineEdit()
        self.ed_filtro.setPlaceholderText("Filtrar por folio OS, cliente o serie...")
        self.ed_filtro.textChanged.connect(self._render)
        lay.addWidget(self.ed_filtro)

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

    def _load(self) -> None:
        self._items = self._repo.listar_os_ajuste_elegibles(incluir_entrenamiento=True, limit=120)
        self._render()

    def _render(self) -> None:
        q = self.ed_filtro.text().strip().lower()
        vis = [
            r for r in self._items
            if not q or any(q in str(r.get(k) or "").lower() for k in ("folio_os", "cliente_nombre", "serie", "tecnico_nombre"))
        ]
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

    def _aceptar(self) -> None:
        row = self.tabla.currentRow()
        if row < 0:
            QMessageBox.information(self, "Selección", "Selecciona una Orden de Servicio.")
            return
        self.folio_elegido = self.tabla.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.accept()


class InformesAjusteTab(QWidget):
    """Módulo completo de Informes de Servicio (Ajuste) con NOM-010-SCFI-1994."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._repo = InformeAjusteDesktopRepo()
        self._informes: List[Dict[str, Any]] = []
        self._patrones_cat: List[Dict[str, Any]] = []
        self._current_id: Optional[int] = None
        self._current_data: Dict[str, Any] = {}
        self._updating_ui = False
        self._build_ui()
        theme_manager.subscribe(lambda _m: self._apply_theme())
        self._apply_theme()
        self.recargar_todo()

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Barra superior
        top = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        self.lbl_title = QLabel("Informes de Servicio — Ajuste Metrológico")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel("Evaluación NOM-010-SCFI-1994 (EMT 2× en servicio), firma de revisión y envío PDF (2 hojas).")
        self.lbl_sub.setProperty("role", "muted")
        tcol.addWidget(self.lbl_title)
        tcol.addWidget(self.lbl_sub)
        top.addLayout(tcol, 1)

        self.btn_desde_os = QPushButton("+ Nuevo desde OS de Ajuste")
        self.btn_desde_os.setProperty("variant", "primary")
        self.btn_desde_os.clicked.connect(self._abrir_selector_os)
        top.addWidget(self.btn_desde_os)

        self.btn_refresh = QPushButton("Actualizar")
        self.btn_refresh.clicked.connect(self.recargar_todo)
        top.addWidget(self.btn_refresh)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Panel izquierdo: Bandeja
        left_card = QFrame()
        left_card.setProperty("card", True)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 12, 12, 12)
        l_lay.setSpacing(8)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar informe, OS, cliente...")
        self.ed_buscar.textChanged.connect(self._render_bandeja)
        l_lay.addWidget(self.ed_buscar)

        self.tbl_bandeja = QTableWidget(0, 4)
        self.tbl_bandeja.setHorizontalHeaderLabels(["Informe", "OS", "Cliente", "Estado"])
        self.tbl_bandeja.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_bandeja.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_bandeja.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_bandeja.verticalHeader().setVisible(False)
        bh = self.tbl_bandeja.horizontalHeader()
        bh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        bh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        bh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        bh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_bandeja.itemSelectionChanged.connect(self._on_seleccion_bandeja)
        l_lay.addWidget(self.tbl_bandeja, 1)
        splitter.addWidget(left_card)

        # Panel derecho: Editor scrolleable
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_wrap = QWidget()
        right_wrap.setProperty("canvas", True)
        r_lay = QVBoxLayout(right_wrap)
        r_lay.setContentsMargins(6, 0, 6, 12)
        r_lay.setSpacing(12)

        # Barra de estado y acciones del informe activo
        act_card = QFrame()
        act_card.setProperty("card", True)
        act_lay = QHBoxLayout(act_card)
        act_lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_info_badge = QLabel("Selecciona o crea un Informe de Ajuste")
        self.lbl_info_badge.setProperty("role", "sectionTitle")
        act_lay.addWidget(self.lbl_info_badge, 1)

        self.btn_guardar = QPushButton("Guardar Informe")
        self.btn_guardar.setProperty("variant", "primary")
        self.btn_guardar.clicked.connect(self._guardar_informe)
        act_lay.addWidget(self.btn_guardar)

        self.btn_firmar = QPushButton("Revisar y Estampar Mi Firma")
        self.btn_firmar.clicked.connect(self._revisar_y_firmar)
        act_lay.addWidget(self.btn_firmar)

        self.btn_pdf = QPushButton("Abrir PDF (2 págs)")
        self.btn_pdf.clicked.connect(self._abrir_pdf)
        act_lay.addWidget(self.btn_pdf)
        r_lay.addWidget(act_card)

        # Seccion Cliente e Instrumento + NOM-010
        eq_card = QFrame()
        eq_card.setProperty("card", True)
        eq_lay = QVBoxLayout(eq_card)
        eq_lay.setContentsMargins(14, 12, 14, 12)
        eq_lay.setSpacing(8)
        eq_hdr = QLabel("1. Cliente, Instrumento y Clasificación NOM-010-SCFI-1994")
        eq_hdr.setProperty("role", "sectionTitle")
        eq_lay.addWidget(eq_hdr)

        grid_form = QHBoxLayout()
        f1 = QFormLayout()
        self.ed_cliente = QLineEdit()
        self.ed_dir = QLineEdit()
        self.ed_folio_os = QLineEdit()
        self.ed_folio_os.setReadOnly(True)
        self.ed_marca = QLineEdit()
        self.ed_modelo = QLineEdit()
        f1.addRow("Cliente:", self.ed_cliente)
        f1.addRow("Dirección / Planta:", self.ed_dir)
        f1.addRow("Folio OS:", self.ed_folio_os)
        f1.addRow("Marca:", self.ed_marca)
        f1.addRow("Modelo:", self.ed_modelo)

        f2 = QFormLayout()
        self.ed_serie = QLineEdit()
        self.ed_id_inst = QLineEdit()
        self.ed_cap = QLineEdit()
        self.ed_div_e = QLineEdit()
        self.cmb_unidad = QComboBox()
        self.cmb_unidad.addItems(["kg", "g", "mg", "t", "lb"])
        self.cmb_clase = QComboBox()
        self.cmb_clase.addItems(["Auto NOM-010", "I", "II", "III", "IIII"])

        row_cap = QHBoxLayout()
        row_cap.addWidget(self.ed_cap, 2)
        row_cap.addWidget(QLabel("e:"))
        row_cap.addWidget(self.ed_div_e, 1)
        row_cap.addWidget(self.cmb_unidad, 1)

        f2.addRow("No. Serie:", self.ed_serie)
        f2.addRow("ID / Ubicación:", self.ed_id_inst)
        f2.addRow("Cap. Máx / e:", row_cap)
        f2.addRow("Clase NOM-010:", self.cmb_clase)

        self.ed_cap.textChanged.connect(self._recalcular_nom010_en_vivo)
        self.ed_div_e.textChanged.connect(self._recalcular_nom010_en_vivo)
        self.cmb_unidad.currentTextChanged.connect(self._recalcular_nom010_en_vivo)
        self.cmb_clase.currentTextChanged.connect(self._recalcular_nom010_en_vivo)

        grid_form.addLayout(f1, 1)
        grid_form.addLayout(f2, 1)
        eq_lay.addLayout(grid_form)

        self.lbl_nom_resumen = QLabel("Clase NOM-010: —")
        self.lbl_nom_resumen.setProperty("role", "muted")
        eq_lay.addWidget(self.lbl_nom_resumen)

        self.tbl_emt = QTableWidget(0, 4)
        self.tbl_emt.setHorizontalHeaderLabels(["Tramo", "Rango en e", "Rango de Carga", "EMT en Servicio (2×)"])
        self.tbl_emt.setMaximumHeight(130)
        self.tbl_emt.verticalHeader().setVisible(False)
        self.tbl_emt.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        eh = self.tbl_emt.horizontalHeader()
        eh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        eq_lay.addWidget(self.tbl_emt)
        r_lay.addWidget(eq_card)

        # Patrones de referencia
        pat_card = QFrame()
        pat_card.setProperty("card", True)
        pat_lay = QVBoxLayout(pat_card)
        pat_lay.setContentsMargins(14, 12, 14, 12)
        pat_lay.setSpacing(6)
        pat_hdr = QLabel("2. Patrones de Referencia Utilizados y Trazabilidad")
        pat_hdr.setProperty("role", "sectionTitle")
        pat_lay.addWidget(pat_hdr)

        self.list_patrones = QListWidget()
        self.list_patrones.setMaximumHeight(150)
        pat_lay.addWidget(self.list_patrones)

        self.ed_traz = QLineEdit(DEFAULT_TRAZABILIDAD)
        pat_lay.addWidget(self.ed_traz)
        r_lay.addWidget(pat_card)

        # Mediciones Antes vs Después
        med_card = QFrame()
        med_card.setProperty("card", True)
        med_lay = QVBoxLayout(med_card)
        med_lay.setContentsMargins(14, 12, 14, 12)
        med_lay.setSpacing(8)
        m_top = QHBoxLayout()
        m_hdr = QLabel("3. Resultados de Ajuste (Antes vs. Después) y Cumplimiento EMT")
        m_hdr.setProperty("role", "sectionTitle")
        m_top.addWidget(m_hdr, 1)
        b_add_pt = QPushButton("+ Punto")
        b_add_pt.clicked.connect(self._agregar_punto)
        m_top.addWidget(b_add_pt)
        med_lay.addLayout(m_top)

        self.tbl_med = QTableWidget(0, 7)
        self.tbl_med.setHorizontalHeaderLabels([
            "Punto", "Carga", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "Cumple EMT",
        ])
        self.tbl_med.setMinimumHeight(180)
        self.tbl_med.verticalHeader().setVisible(False)
        mh = self.tbl_med.horizontalHeader()
        mh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_med.cellChanged.connect(self._on_medicion_editada)
        med_lay.addWidget(self.tbl_med)

        self.lbl_dictamen = QLabel("Dictamen: —")
        self.lbl_dictamen.setProperty("role", "sectionTitle")
        med_lay.addWidget(self.lbl_dictamen)

        self.ed_obs = QTextEdit()
        self.ed_obs.setMaximumHeight(68)
        self.ed_obs.setPlaceholderText("Observaciones técnicas y conclusiones del ajuste...")
        med_lay.addWidget(self.ed_obs)
        r_lay.addWidget(med_card)

        # Revisión y Envío por Correo
        env_card = QFrame()
        env_card.setProperty("card", True)
        env_lay = QVBoxLayout(env_card)
        env_lay.setContentsMargins(14, 12, 14, 12)
        env_lay.setSpacing(8)
        env_hdr = QLabel("4. Revisión, Firma y Envío Obligatorio por Correo")
        env_hdr.setProperty("role", "sectionTitle")
        env_lay.addWidget(env_hdr)

        self.lbl_revisor = QLabel("Revisó: Pendiente de revisión y firma")
        self.lbl_revisor.setProperty("role", "muted")
        env_lay.addWidget(self.lbl_revisor)

        mail_row = QHBoxLayout()
        mail_row.addWidget(QLabel("Correo Cliente *:"))
        self.ed_correo = QLineEdit()
        self.ed_correo.setPlaceholderText("cliente@empresa.com (obligatorio para enviar)")
        mail_row.addWidget(self.ed_correo, 2)
        self.lbl_cc_info = QLabel("CC automático: recepcion@basculaspesa.com.mx")
        self.lbl_cc_info.setProperty("role", "muted")
        mail_row.addWidget(self.lbl_cc_info)
        self.btn_enviar = QPushButton("Enviar Informe PDF")
        self.btn_enviar.setProperty("variant", "primary")
        self.btn_enviar.clicked.connect(self._enviar_correo)
        mail_row.addWidget(self.btn_enviar)
        env_lay.addLayout(mail_row)
        r_lay.addWidget(env_card)

        scroll.setWidget(right_wrap)
        splitter.addWidget(scroll)
        splitter.setSizes([330, 820])
        root.addWidget(splitter, 1)

    def _apply_theme(self) -> None:
        tbl_qss = (
            f"QTableWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 6px; gridline-color: {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background: {PALETTE['table_header']}; color: {PALETTE['text_secondary']}; "
            f"border: none; border-bottom: 1px solid {PALETTE['border']}; padding: 6px; font-weight: 600; }}"
            f"QTableWidget::item:selected {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']}; }}"
        )
        self.tbl_bandeja.setStyleSheet(tbl_qss)
        self.tbl_emt.setStyleSheet(tbl_qss)
        self.tbl_med.setStyleSheet(tbl_qss)
        self.list_patrones.setStyleSheet(
            f"QListWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 6px; padding: 4px; }}"
        )
        repolish_widget(self)

    def recargar_todo(self) -> None:
        try:
            self._patrones_cat = self._repo.listar_patrones(solo_activos=True)
        except Exception:
            self._patrones_cat = []
        self._poblar_lista_patrones()

        try:
            self._informes = self._repo.listar_informes(limit=150)
        except Exception as exc:
            logger.warning("No se pudieron cargar informes: %s", exc)
            self._informes = []
        self._render_bandeja()
        self.btn_firmar.setVisible(puede_revisar_informe(session.role))

    def _poblar_lista_patrones(self, seleccionados: Optional[List[Dict[str, Any]]] = None) -> None:
        certs_sel = {str(p.get("numero_certificado") or "").strip() for p in (seleccionados or [])}
        self.list_patrones.clear()
        for p in self._patrones_cat:
            cert = str(p.get("numero_certificado") or "")
            txt = f"{cert} — {p.get('identificador', '')} · {p.get('descripcion', '')}"
            it = QListWidgetItem(txt)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if cert in certs_sel else Qt.CheckState.Unchecked)
            self.list_patrones.addItem(it)

    def _render_bandeja(self) -> None:
        q = self.ed_buscar.text().strip().lower()
        vis = [
            r for r in self._informes
            if not q or any(q in str(r.get(k) or "").lower() for k in ("numero_informe", "folio_os", "cliente_nombre", "numero_serie"))
        ]
        self.tbl_bandeja.setRowCount(len(vis))
        for i, inf in enumerate(vis):
            for c_i, val in enumerate([
                str(inf.get("numero_informe") or ""),
                str(inf.get("folio_os") or ""),
                str(inf.get("cliente_nombre") or ""),
                str(inf.get("estado") or "Borrador"),
            ]):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, inf)
                self.tbl_bandeja.setItem(i, c_i, it)
            self.tbl_bandeja.setRowHeight(i, 34)

    def _on_seleccion_bandeja(self) -> None:
        row = self.tbl_bandeja.currentRow()
        if row < 0:
            return
        it = self.tbl_bandeja.item(row, 0)
        inf = it.data(Qt.ItemDataRole.UserRole) if it else None
        if isinstance(inf, dict):
            self._cargar_en_editor(inf, inf.get("id"))

    def _abrir_selector_os(self) -> None:
        dlg = SeleccionarOSDailog(self._repo, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.folio_elegido:
            self.cargar_desde_os(dlg.folio_elegido)

    def cargar_desde_os(self, folio_os: str) -> None:
        try:
            borrador = self._repo.preparar_desde_os(folio_os)
            self._cargar_en_editor(borrador, None)
            show_toast(self, f"Borrador precargado desde {folio_os}. Selecciona patrones y guarda.", level="success")
        except Exception as exc:
            QMessageBox.warning(self, "Error al precargar OS", str(exc))

    def _cargar_en_editor(self, data: Dict[str, Any], informe_id: Optional[int]) -> None:
        self._updating_ui = True
        try:
            self._current_id = informe_id
            self._current_data = dict(data)
            num = data.get("numero_informe") or "NUEVO BORRADOR"
            est = data.get("estado") or "Borrador"
            self.lbl_info_badge.setText(f"Informe: {num}  ·  Estado: {est}")

            self.ed_cliente.setText(str(data.get("cliente_nombre") or ""))
            self.ed_dir.setText(str(data.get("cliente_direccion") or ""))
            self.ed_folio_os.setText(str(data.get("folio_os") or ""))
            self.ed_marca.setText(str(data.get("marca") or ""))
            self.ed_modelo.setText(str(data.get("modelo") or ""))
            self.ed_serie.setText(str(data.get("numero_serie") or ""))
            self.ed_id_inst.setText(str(data.get("id_instrumento") or data.get("ubicacion") or ""))
            self.ed_cap.setText(str(data.get("capacidad_maxima") or ""))
            self.ed_div_e.setText(str(data.get("division_e") or ""))
            u = str(data.get("unidad_medida") or "kg")
            idx_u = self.cmb_unidad.findText(u)
            if idx_u >= 0:
                self.cmb_unidad.setCurrentIndex(idx_u)
            self.cmb_clase.setCurrentIndex(0)

            self.ed_traz.setText(str(data.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD))
            self.ed_obs.setPlainText(str(data.get("observaciones") or ""))
            self.ed_correo.setText(str(data.get("correo_destino") or ""))

            es_ent = bool(data.get("es_entrenamiento")) or str(data.get("numero_informe") or "").startswith("ENT-")
            self.lbl_cc_info.setText(
                "Modo Entrenamiento: SIN CC a recepción" if es_ent else "CC automático: recepcion@basculaspesa.com.mx"
            )

            rev_nom = data.get("reviso_nombre")
            if rev_nom:
                self.lbl_revisor.setText(
                    f"Revisó y firmó: {rev_nom} ({data.get('reviso_puesto', '')}) · {str(data.get('reviso_fecha') or '')[:16]}"
                )
            else:
                self.lbl_revisor.setText("Revisó: Pendiente de revisión y firma")

            self._poblar_lista_patrones(data.get("patrones_utilizados") or [])
            self._cargar_tabla_mediciones(data.get("mediciones") or [])
        finally:
            self._updating_ui = False
        self._recalcular_nom010_en_vivo()

    def _cargar_tabla_mediciones(self, puntos: List[Dict[str, Any]]) -> None:
        self.tbl_med.blockSignals(True)
        try:
            self.tbl_med.setRowCount(len(puntos))
            for i, p in enumerate(puntos):
                vals = [
                    str(p.get("punto") or i + 1),
                    str(p.get("carga_conocida") if p.get("carga_conocida") is not None else ""),
                    str(p.get("indicacion_inicial") if p.get("indicacion_inicial") is not None else ""),
                    str(p.get("error_inicial") if p.get("error_inicial") is not None else ""),
                    str(p.get("indicacion_final") if p.get("indicacion_final") is not None else ""),
                    str(p.get("error_final") if p.get("error_final") is not None else ""),
                    "CUMPLE" if p.get("cumple") is True else ("NO CUMPLE" if p.get("cumple") is False else "—"),
                ]
                for c_i, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c_i in (0, 3, 5, 6):
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.tbl_med.setItem(i, c_i, it)
        finally:
            self.tbl_med.blockSignals(False)

    def _agregar_punto(self) -> None:
        r = self.tbl_med.rowCount()
        self.tbl_med.blockSignals(True)
        self.tbl_med.insertRow(r)
        for c_i, val in enumerate([str(r + 1), "0", "0", "0", "0", "0", "—"]):
            it = QTableWidgetItem(val)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if c_i in (0, 3, 5, 6):
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_med.setItem(r, c_i, it)
        self.tbl_med.blockSignals(False)
        self._recalcular_nom010_en_vivo()

    def _on_medicion_editada(self, _r: int, _c: int) -> None:
        if not self._updating_ui:
            self._recalcular_nom010_en_vivo()

    def _leer_puntos_tabla(self) -> List[Dict[str, Any]]:
        pts: List[Dict[str, Any]] = []
        for r in range(self.tbl_med.rowCount()):
            def _txt(c: int) -> str:
                it = self.tbl_med.item(r, c)
                return it.text().strip() if it else ""

            pts.append({
                "punto": r + 1,
                "carga_conocida": _txt(1),
                "indicacion_inicial": _txt(2),
                "indicacion_final": _txt(4),
            })
        return pts

    def _recalcular_nom010_en_vivo(self) -> None:
        if self._updating_ui:
            return
        clase_sel = self.cmb_clase.currentText()
        clase_forzada = None if clase_sel.startswith("Auto") else clase_sel
        u = self.cmb_unidad.currentText() or "kg"
        nom = clasificar_instrumento_nom010(
            capacidad_maxima=self.ed_cap.text() or 0,
            division_e=self.ed_div_e.text() or 1,
            unidad_capacidad=u,
            unidad_division=u,
            clase_forzada=clase_forzada,
        )
        self.lbl_nom_resumen.setText(
            f"Clase NOM-010: {nom['clase_etiqueta']}  |  n = {nom['n_divisiones']}  |  EMT en servicio = 2× Tabla 4 (±1.0e, ±2.0e, ±3.0e)"
        )
        tramos = nom["tramos"]
        self.tbl_emt.setRowCount(len(tramos))
        for i, tr in enumerate(tramos):
            for c_i, val in enumerate([
                f"Tramo {tr['tramo']}",
                tr["rango_e"],
                tr["rango_carga"],
                f"{tr['emt_label']} ({tr['emt_texto']})",
            ]):
                it = QTableWidgetItem(val)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_emt.setItem(i, c_i, it)

        pts = self._leer_puntos_tabla()
        ev = evaluar_mediciones_nom010(
            clase=nom["clase"],
            division_e=nom["division_e"] or 1,
            puntos=pts,
            unidad_carga=u,
            unidad_division=u,
        )
        self.tbl_med.blockSignals(True)
        try:
            for r_i, p in enumerate(ev["puntos"]):
                if r_i >= self.tbl_med.rowCount():
                    break
                for c_i, v in ((3, p.get("error_inicial")), (5, p.get("error_final"))):
                    it = self.tbl_med.item(r_i, c_i)
                    if it:
                        it.setText("—" if v is None else f"{v}")
                it_c = self.tbl_med.item(r_i, 6)
                if it_c:
                    cumple = p.get("cumple")
                    it_c.setText("CUMPLE" if cumple is True else ("NO CUMPLE" if cumple is False else "—"))
        finally:
            self.tbl_med.blockSignals(False)

        if ev["todos_cumplen"] is True:
            dict_txt = f"CUMPLE CON EMT EN SERVICIO (Err. Máx Final: {ev['max_error_final']} {u})"
        elif ev["todos_cumplen"] is False:
            dict_txt = f"NO CUMPLE CON EMT EN SERVICIO ({ev['puntos_no_cumplen']} punto(s) fuera de tolerancia)"
        else:
            dict_txt = "PENDIENTE DE EVALUACIÓN"
        self.lbl_dictamen.setText(f"Dictamen: {dict_txt}")

    def _recolectar_payload(self) -> Dict[str, Any]:
        patrones_sel: List[Dict[str, Any]] = []
        for i in range(self.list_patrones.count()):
            it = self.list_patrones.item(i)
            if it and it.checkState() == Qt.CheckState.Checked:
                p = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, dict):
                    patrones_sel.append(p)

        clase_sel = self.cmb_clase.currentText()
        payload = dict(self._current_data)
        payload.update({
            "folio_os": self.ed_folio_os.text().strip() or payload.get("folio_os") or "SIN-OS",
            "cliente_nombre": self.ed_cliente.text().strip(),
            "cliente_direccion": self.ed_dir.text().strip(),
            "marca": self.ed_marca.text().strip(),
            "modelo": self.ed_modelo.text().strip(),
            "numero_serie": self.ed_serie.text().strip(),
            "id_instrumento": self.ed_id_inst.text().strip(),
            "capacidad_maxima": self.ed_cap.text().strip() or 0,
            "division_e": self.ed_div_e.text().strip() or 1,
            "unidad_medida": self.cmb_unidad.currentText() or "kg",
            "clase_exactitud": None if clase_sel.startswith("Auto") else clase_sel,
            "patrones_utilizados": patrones_sel,
            "trazabilidad_nota": self.ed_traz.text().strip() or DEFAULT_TRAZABILIDAD,
            "mediciones": self._leer_puntos_tabla(),
            "observaciones": self.ed_obs.toPlainText().strip(),
            "correo_destino": self.ed_correo.text().strip(),
        })
        return payload

    def _guardar_informe(self) -> Optional[Dict[str, Any]]:
        if not self.ed_cliente.text().strip():
            QMessageBox.warning(self, "Datos incompletos", "Selecciona una OS o captura el nombre del cliente.")
            return None
        try:
            guardado = self._repo.guardar_informe(
                self._recolectar_payload(),
                informe_id=self._current_id,
                usuario_actual=session.username,
            )
            self._cargar_en_editor(guardado, guardado.get("id"))
            self.recargar_todo()
            show_toast(self, f"Informe {guardado.get('numero_informe')} guardado correctamente.", level="success")
            return guardado
        except Exception as exc:
            QMessageBox.critical(self, "Error al guardar", str(exc))
            return None

    def _revisar_y_firmar(self) -> None:
        if not self._current_id:
            guardado = self._guardar_informe()
            if not guardado:
                return
        if not session.user_id:
            QMessageBox.warning(self, "Sesión", "No se detectó ID del usuario en sesión.")
            return
        try:
            actualizado = self._repo.revisar_y_firmar_informe(
                informe_id=int(self._current_id),
                revisor_id=int(session.user_id),
                revisor_rol=session.role,
            )
            self._cargar_en_editor(actualizado, actualizado.get("id"))
            self.recargar_todo()
            show_toast(self, f"Informe {actualizado.get('numero_informe')} revisado y firmado automáticamente.", level="success")
        except Exception as exc:
            QMessageBox.warning(self, "Revisión y Firma", str(exc))

    def _abrir_pdf(self) -> None:
        if not self._current_id:
            guardado = self._guardar_informe()
            if not guardado:
                return
        try:
            pdf_bytes, fname = self._repo.obtener_pdf_bytes(int(self._current_id))
            out_dir = os.path.join(tempfile.gettempdir(), "Pesa_Informes")
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, fname)
            with open(path, "wb") as f:
                f.write(pdf_bytes)
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        except Exception as exc:
            QMessageBox.critical(self, "PDF", f"No se pudo generar el PDF:\n{exc}")

    def _enviar_correo(self) -> None:
        dest = self.ed_correo.text().strip()
        if "@" not in dest:
            QMessageBox.warning(self, "Correo obligatorio", "Captura un correo electrónico válido del cliente antes de enviar.")
            return
        if not self._current_id:
            guardado = self._guardar_informe()
            if not guardado:
                return
        try:
            res = self._repo.enviar_informe_por_correo(int(self._current_id), dest)
            if res.get("informe"):
                self._cargar_en_editor(res["informe"], self._current_id)
            self.recargar_todo()
            QMessageBox.information(self, "Correo Enviado", str(res.get("mensaje") or "Informe enviado correctamente."))
        except Exception as exc:
            QMessageBox.critical(self, "Error SMTP", str(exc))
