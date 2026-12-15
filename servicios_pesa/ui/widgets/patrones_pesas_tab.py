# -*- coding: utf-8 -*-
"""Catálogo editable de Patrones de Referencia (Pesas Patrón) para Informes de Ajuste."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.informe_ajuste_service import InformeAjusteDesktopRepo, puede_gestionar_patrones
from ui.theme import PALETTE, repolish_widget, theme_manager

logger = logging.getLogger("ui.patrones_pesas_tab")


class PatronDialog(QDialog):
    """Diálogo minimalista para crear o editar un juego de pesas patrón."""

    def __init__(self, parent: Optional[QWidget] = None, patron: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(parent)
        self._patron = patron or {}
        self.setWindowTitle("Editar Patrón de Referencia" if patron else "Nuevo Patrón de Referencia")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 500, 420)
        except Exception:
            self.setMinimumWidth(460)
        self._build_ui()
        self._apply_theme()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        self.ed_cert = QLineEdit(str(self._patron.get("numero_certificado") or ""))
        self.ed_cert.setPlaceholderText("Ej. CCA.26.01762")
        self.ed_ident = QLineEdit(str(self._patron.get("identificador") or ""))
        self.ed_ident.setPlaceholderText("Ej. BSD 121 a BSD 140")
        self.ed_desc = QLineEdit(str(self._patron.get("descripcion") or ""))
        self.ed_desc.setPlaceholderText("Ej. Pesas paralelepipedas de 500kg M1")
        self.ed_clase = QLineEdit(str(self._patron.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)"))
        self.ed_piezas = QLineEdit(str(self._patron.get("piezas") or ""))
        self.ed_piezas.setPlaceholderText("Ej. 20 Piezas")
        self.ed_mat = QLineEdit(str(self._patron.get("material") or ""))
        self.ed_mat.setPlaceholderText("Ej. Acero Inoxidable")
        self.chk_activo = QCheckBox("Patrón activo disponible para informes")
        self.chk_activo.setChecked(bool(self._patron.get("activo", True)))

        form.addRow("No. Certificado *:", self.ed_cert)
        form.addRow("Identificador *:", self.ed_ident)
        form.addRow("Descripción / Capacidad *:", self.ed_desc)
        form.addRow("Clase de Exactitud:", self.ed_clase)
        form.addRow("Número de Piezas:", self.ed_piezas)
        form.addRow("Material:", self.ed_mat)
        form.addRow("", self.chk_activo)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("Guardar Patrón")
        self.btn_save.setProperty("variant", "primary")
        self.btn_save.clicked.connect(self._on_accept)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_save)
        lay.addLayout(btns)

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {PALETTE['canvas']}; color: {PALETTE['text_primary']}; }}"
        )
        repolish_widget(self)

    def _on_accept(self) -> None:
        if not self.ed_cert.text().strip() or not self.ed_ident.text().strip() or not self.ed_desc.text().strip():
            QMessageBox.warning(self, "Campos requeridos", "Número de Certificado, Identificador y Descripción son obligatorios.")
            return
        self.accept()

    def get_data(self) -> Dict[str, Any]:
        return {
            "numero_certificado": self.ed_cert.text().strip(),
            "identificador": self.ed_ident.text().strip(),
            "descripcion": self.ed_desc.text().strip(),
            "clase_exactitud": self.ed_clase.text().strip() or "M1 (NOM-EM-020-SE-2020)",
            "piezas": self.ed_piezas.text().strip(),
            "material": self.ed_mat.text().strip(),
            "activo": self.chk_activo.isChecked(),
        }


class PatronesPesasTab(QWidget):
    """Pestaña en Catálogos para consultar y administrar los juegos de pesas patrón."""

    def __init__(self, rol: str = "admin", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._rol = rol
        self._puede_editar = puede_gestionar_patrones(rol)
        self._repo = InformeAjusteDesktopRepo()
        self._rows: List[Dict[str, Any]] = []
        self._build_ui()
        theme_manager.subscribe(lambda _mode: self._apply_theme())
        self._apply_theme()
        self.cargar_datos()

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_title = QLabel("Patrones de Referencia (Pesas Patrón)")
        self.lbl_title.setProperty("role", "pageTitle")
        self.lbl_sub = QLabel("Catálogo oficial precargado y editable por Admin / Logística para Informes de Ajuste.")
        self.lbl_sub.setProperty("role", "muted")
        title_col.addWidget(self.lbl_title)
        title_col.addWidget(self.lbl_sub)
        hdr.addLayout(title_col, 1)

        self.ed_buscar = QLineEdit()
        self.ed_buscar.setPlaceholderText("Buscar certificado, identificador o capacidad...")
        self.ed_buscar.setMinimumWidth(260)
        self.ed_buscar.textChanged.connect(self._render_tabla)
        hdr.addWidget(self.ed_buscar)

        self.btn_refresh = QPushButton("Actualizar")
        self.btn_refresh.clicked.connect(self.cargar_datos)
        hdr.addWidget(self.btn_refresh)

        self.btn_nuevo = QPushButton("+ Nuevo Patrón")
        self.btn_nuevo.setProperty("variant", "primary")
        self.btn_nuevo.setVisible(self._puede_editar)
        self.btn_nuevo.clicked.connect(self._nuevo_patron)
        hdr.addWidget(self.btn_nuevo)

        self.btn_editar = QPushButton("Editar Seleccionado")
        self.btn_editar.setVisible(self._puede_editar)
        self.btn_editar.clicked.connect(self._editar_seleccionado)
        hdr.addWidget(self.btn_editar)
        root.addLayout(hdr)

        card = QFrame()
        card.setProperty("card", True)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(12, 12, 12, 12)

        self.tabla = QTableWidget(0, 7)
        self.tabla.setHorizontalHeaderLabels([
            "No. Certificado",
            "Identificador",
            "Descripción / Capacidad",
            "Clase de Exactitud",
            "Piezas",
            "Material",
            "Estado",
        ])
        self.tabla.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabla.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tabla.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabla.verticalHeader().setVisible(False)
        self.tabla.setAlternatingRowColors(False)
        self.tabla.doubleClicked.connect(lambda _idx: self._editar_seleccionado() if self._puede_editar else None)

        hh = self.tabla.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.tabla.setColumnWidth(1, 190)

        card_lay.addWidget(self.tabla)
        root.addWidget(card, 1)

    def _apply_theme(self) -> None:
        self.tabla.setStyleSheet(
            f"QTableWidget {{ background: {PALETTE['surface']}; color: {PALETTE['text_primary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 8px; gridline-color: {PALETTE['divider']}; }}"
            f"QHeaderView::section {{ background: {PALETTE['table_header']}; color: {PALETTE['text_secondary']}; "
            f"border: none; border-bottom: 1px solid {PALETTE['border']}; padding: 8px; font-weight: 600; }}"
            f"QTableWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {PALETTE['divider']}; }}"
            f"QTableWidget::item:selected {{ background: {PALETTE['surface_elevated']}; color: {PALETTE['text_primary']}; }}"
        )
        repolish_widget(self)

    def cargar_datos(self) -> None:
        try:
            self._rows = self._repo.listar_patrones(solo_activos=False)
        except Exception as exc:
            logger.warning("Error cargando patrones: %s", exc)
            self._rows = []
        self._render_tabla()

    def _render_tabla(self) -> None:
        q = self.ed_buscar.text().strip().lower()
        vis = [
            r for r in self._rows
            if not q or any(q in str(r.get(k) or "").lower() for k in ("numero_certificado", "identificador", "descripcion", "material"))
        ]
        self.tabla.setRowCount(len(vis))
        for idx, p in enumerate(vis):
            vals = [
                str(p.get("numero_certificado") or ""),
                str(p.get("identificador") or ""),
                str(p.get("descripcion") or ""),
                str(p.get("clase_exactitud") or ""),
                str(p.get("piezas") or ""),
                str(p.get("material") or ""),
                "Activo" if p.get("activo", True) else "Inactivo",
            ]
            for c_idx, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setData(Qt.ItemDataRole.UserRole, p)
                if c_idx in (0, 4, 6):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tabla.setItem(idx, c_idx, it)
            self.tabla.setRowHeight(idx, 36)

    def _nuevo_patron(self) -> None:
        dlg = PatronDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self._repo.guardar_patron(dlg.get_data())
                self.cargar_datos()
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"No se pudo guardar el patrón:\n{exc}")

    def _editar_seleccionado(self) -> None:
        row = self.tabla.currentRow()
        if row < 0:
            QMessageBox.information(self, "Selección", "Selecciona primero un patrón de la tabla.")
            return
        it = self.tabla.item(row, 0)
        p = it.data(Qt.ItemDataRole.UserRole) if it else None
        if not isinstance(p, dict):
            return
        dlg = PatronDialog(self, patron=p)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self._repo.guardar_patron(dlg.get_data(), patron_id=p.get("id"))
                self.cargar_datos()
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"No se pudo actualizar el patrón:\n{exc}")
