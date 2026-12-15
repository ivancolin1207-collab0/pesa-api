# -*- coding: utf-8 -*-
"""
ui/dialogs/kpi_matriz_dialogs.py — Diálogos Apple/Linear (Claro y Oscuro)
para la gestión Multi-Puesto de Personal y edición de Matriz (Puestos, Ramas, Criterios y Rúbricas 1..5).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def _dlg_tokens() -> tuple[bool, dict[str, str]]:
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
            "border": "#E5E7EB",
            "text_primary": "#1D1D1F",
            "text_secondary": "#6E6E73",
        }
    return is_dark, p


def _base_dialog_css() -> str:
    is_dark, p = _dlg_tokens()
    canvas = p.get("canvas", "#F5F5F7")
    surface = p.get("surface", "#FFFFFF")
    elev = p.get("surface_elevated", "#F8FAFC")
    brd = p.get("border", "#E5E7EB")
    tp = p.get("text_primary", "#1D1D1F")
    ts = p.get("text_secondary", "#6E6E73")
    inp = "#2C2C2E" if is_dark else "#FFFFFF"
    return (
        f"QDialog {{ background-color: {canvas}; color: {tp}; }}"
        f"QLabel {{ color: {tp}; background: transparent; }}"
        f"QLabel.muted {{ color: {ts}; font-size: 11.5px; }}"
        f"QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{"
        f" background-color: {inp}; color: {tp}; border: 1px solid {brd};"
        f" border-radius: 7px; padding: 6px 10px; font-size: 12.5px; }}"
        f"QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{"
        f" border: 1.5px solid {tp}; }}"
        f"QCheckBox, QRadioButton {{ color: {tp}; font-size: 12.5px; }}"
        f"QFrame.card {{ background-color: {surface}; border: 1px solid {brd}; border-radius: 10px; }}"
        f"QFrame.areaHeader {{ background-color: {elev}; border: 1px solid {brd}; border-radius: 7px; }}"
    )


def _lbl_field(texto: str) -> QLabel:
    lbl = QLabel(texto)
    lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; background: transparent;")
    return lbl


RAMAS_PUESTO_SUGERIDAS: tuple[str, ...] = (
    "Servicio",
    "Calibración",
    "Sistemas / Programación",
    "Operaciones",
    "Administración",
    "Comercial",
    "Dirección",
)


class _PuestoCardCheck(QFrame):
    """Tarjeta seleccionable en 2 columnas para AsignarPuestosRamasDialog."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class AsignarPuestosRamasDialog(QDialog):
    """Modal limpio agrupado por Ramas para definir 1, 2, 3+ puestos de un colaborador."""

    def __init__(
        self,
        *,
        colaborador: Dict[str, Any],
        puestos: Sequence[Dict[str, Any]],
        submit_label: str = "Guardar Puestos y Continuar a Evaluar",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._colab = dict(colaborador or {})
        self._puestos = [dict(p) for p in (puestos or []) if p.get("activo", True)]
        self._submit_label = str(submit_label or "Guardar Puestos y Continuar a Evaluar").strip()
        self._payload: Optional[Dict[str, Any]] = None
        self._controls: Dict[int, Dict[str, Any]] = {}

        nom = str(self._colab.get("nombre_completo") or self._colab.get("nombre") or "Colaborador").strip()
        self.setWindowTitle(f"Asignar Puestos y Ramas — {nom}")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 760, 590)
        except Exception:
            self.setMinimumSize(620, 480)
            self.resize(760, 600)
        self._build_ui(nom)
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self, colab_nombre: str) -> None:
        is_dark, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        elev = p.get("surface_elevated", "#F8FAFC")
        tp = p.get("text_primary", "#1D1D1F")
        ts = p.get("text_secondary", "#6E6E73")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr = QLabel(f"Definir Puestos y Ramas · {colab_nombre}")
        hdr.setStyleSheet(f"color: {tp}; font-size: 17px; font-weight: 700;")
        root.addWidget(hdr)

        sub = QLabel(
            "Marca los puestos reales que desempeña este colaborador en cada rama. "
            "Cada puesto se evaluará por separado con sus propios KPIs, Habilidades y Conocimientos."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {ts}; font-size: 12px;")
        root.addWidget(sub)

        # Resumen en vivo superior
        res_box = QFrame()
        res_box.setStyleSheet(
            f"QFrame {{ background: {'#1F242D' if is_dark else '#F8FAFC'};"
            f" border: 1px solid {brd}; border-radius: 9px; }}"
        )
        rl_top = QHBoxLayout(res_box)
        rl_top.setContentsMargins(12, 9, 12, 9)
        self._lbl_resumen = QLabel("Sin puestos seleccionados")
        self._lbl_resumen.setWordWrap(True)
        self._lbl_resumen.setStyleSheet(f"color: {tp}; font-size: 12.5px; font-weight: 600; border: none;")
        rl_top.addWidget(self._lbl_resumen, 1)
        root.addWidget(res_box)

        # Mapa de puestos actualmente asignados
        assigned_map: Dict[int, Dict[str, Any]] = {}
        for a in (self._colab.get("puestos_asignados") or []):
            if a.get("puesto_id") is not None:
                assigned_map[int(a["puesto_id"])] = dict(a)

        by_area: Dict[str, List[Dict[str, Any]]] = {}
        for ps in self._puestos:
            ar = str(ps.get("area") or "General").strip() or "General"
            by_area.setdefault(ar, []).append(ps)

        ordered_areas: List[str] = [a for a in RAMAS_PUESTO_SUGERIDAS if a in by_area]
        for a in sorted(by_area.keys()):
            if a not in ordered_areas:
                ordered_areas.append(a)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_w = QWidget()
        scroll_lay = QVBoxLayout(scroll_w)
        scroll_lay.setContentsMargins(2, 2, 8, 4)
        scroll_lay.setSpacing(12)

        for area_nom in ordered_areas:
            ps_list = by_area[area_nom]
            grp = QWidget()
            gl = QVBoxLayout(grp)
            gl.setContentsMargins(0, 0, 0, 0)
            gl.setSpacing(6)

            hdr_a = QLabel(f"  RAMA: {area_nom.upper()} ({len(ps_list)})")
            hdr_a.setFixedHeight(26)
            hdr_a.setStyleSheet(
                f"background: {'#2C2C2E' if is_dark else '#F1F5F9'}; color: {ts};"
                " border-radius: 6px; font-size: 10.5px; font-weight: 700; padding-left: 6px;"
            )
            gl.addWidget(hdr_a)

            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(8)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)

            for idx_p, ps in enumerate(ps_list):
                pid = int(ps["id"])
                ex_asig = assigned_map.get(pid)
                ramas_p = [r for r in (ps.get("ramas") or []) if r.get("activo", True)]
                n_crit = sum(len([c for c in (r.get("criterios") or []) if c.get("activo", True)]) for r in ramas_p)

                card = _PuestoCardCheck()
                card_l = QVBoxLayout(card)
                card_l.setContentsMargins(12, 10, 12, 10)
                card_l.setSpacing(4)

                top_c = QHBoxLayout()
                top_c.setSpacing(6)
                chk = QCheckBox(str(ps.get("nombre") or ""))
                chk.setChecked(ex_asig is not None)
                chk.setStyleSheet(f"color: {tp}; font-size: 12.5px; font-weight: 700; background: transparent;")
                top_c.addWidget(chk, 1)

                rb_prin = QRadioButton("★ Principal")
                rb_prin.setAutoExclusive(False)
                rb_prin.setChecked(bool(ex_asig and ex_asig.get("es_principal")))
                rb_prin.setEnabled(chk.isChecked())
                rb_prin.setStyleSheet(f"color: {ts}; font-size: 11px; font-weight: 600; background: transparent;")
                top_c.addWidget(rb_prin)
                card_l.addLayout(top_c)

                lbl_sub = QLabel(f"{len(ramas_p)} rubros · {n_crit} criterios")
                lbl_sub.setStyleSheet(f"color: {ts}; font-size: 11px; border: none; padding-left: 22px;")
                card_l.addWidget(lbl_sub)

                self._controls[pid] = {
                    "card": card,
                    "chk": chk,
                    "rb": rb_prin,
                    "nombre": str(ps.get("nombre") or ""),
                    "area": area_nom,
                    "peso": float(ex_asig.get("peso_en_perfil") or 0.0) if ex_asig else 0.0,
                }

                def _on_chk_toggled(checked: bool, this_pid: int = pid) -> None:
                    ctrl = self._controls[this_pid]
                    ctrl["rb"].setEnabled(checked)
                    if not checked:
                        ctrl["rb"].setChecked(False)
                    self._refresh_estado(preferred_pid=this_pid if checked else None)

                def _on_rb_clicked(_checked: bool = False, this_pid: int = pid) -> None:
                    for k_pid, ctrl in self._controls.items():
                        ctrl["rb"].setChecked(k_pid == this_pid and ctrl["chk"].isChecked())
                    self._refresh_estado()

                chk.toggled.connect(_on_chk_toggled)
                rb_prin.clicked.connect(_on_rb_clicked)
                card.mousePressEvent = lambda ev, cb=chk: cb.toggle() if ev.button() == Qt.MouseButton.LeftButton else None

                grid.addWidget(card, idx_p // 2, idx_p % 2)

            gl.addLayout(grid)
            scroll_lay.addWidget(grp)

        scroll_lay.addStretch()
        scroll.setWidget(scroll_w)
        root.addWidget(scroll, 1)

        self._refresh_estado()

        # Botonera inferior
        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(36)
        btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; font-weight: 600; }}"
        )
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton(self._submit_label)
        btn_save.setFixedHeight(36)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none;"
            " border-radius: 8px; padding: 0 18px; font-size: 12.5px; font-weight: 700; }"
            "QPushButton:hover { background: #A60D26; }"
        )
        btn_save.clicked.connect(self._on_accept)

        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def _refresh_estado(self, preferred_pid: Optional[int] = None) -> None:
        is_dark, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        sel_bg = "#20242E" if is_dark else "#FFFFFF"
        unsel_bg = "#161B22" if is_dark else surface

        checked_pids = [pid for pid, ctrl in self._controls.items() if ctrl["chk"].isChecked()]
        if checked_pids and not any(self._controls[pid]["rb"].isChecked() for pid in checked_pids):
            first_pid = preferred_pid if preferred_pid in checked_pids else checked_pids[0]
            self._controls[first_pid]["rb"].setChecked(True)

        ramas_sel: List[str] = []
        nombres_sel: List[str] = []
        for pid, ctrl in self._controls.items():
            is_chk = ctrl["chk"].isChecked()
            if is_chk:
                if ctrl["area"] not in ramas_sel:
                    ramas_sel.append(ctrl["area"])
                nombres_sel.append(ctrl["nombre"])
                ctrl["card"].setStyleSheet(
                    f"QFrame {{ background: {sel_bg}; border: 2px solid #C8102E; border-radius: 9px; }}"
                )
            else:
                ctrl["card"].setStyleSheet(
                    f"QFrame {{ background: {unsel_bg}; border: 1px solid {brd}; border-radius: 9px; }}"
                )

        n_p = len(nombres_sel)
        n_r = len(ramas_sel)
        if n_p == 0:
            self._lbl_resumen.setText("Sin puestos seleccionados (guarda vacío para dejarlo sin puestos asignados)")
        else:
            p_txt = "puesto" if n_p == 1 else "puestos"
            r_txt = "rama" if n_r == 1 else "ramas"
            self._lbl_resumen.setText(f"{n_p} {p_txt} seleccionado{'s' if n_p != 1 else ''} en {n_r} {r_txt}: {', '.join(nombres_sel)}")

    def _on_accept(self) -> None:
        asignaciones: List[Dict[str, Any]] = []
        puestos_ids: List[int] = []
        prin_id: Optional[int] = None
        for pid, ctrl in self._controls.items():
            if not ctrl["chk"].isChecked():
                continue
            puestos_ids.append(pid)
            es_p = bool(ctrl["rb"].isChecked())
            if es_p:
                prin_id = pid
            asignaciones.append({
                "puesto_id": pid,
                "es_principal": es_p,
                "peso_en_perfil": float(ctrl.get("peso") or 0.0),
            })
        if puestos_ids and prin_id is None:
            asignaciones[0]["es_principal"] = True
            prin_id = puestos_ids[0]

        self._payload = {
            "puestos_ids": puestos_ids,
            "puesto_principal_id": prin_id,
            "asignaciones": asignaciones,
        }
        self.accept()


class PersonalPuestosDialog(QDialog):
    """Modal para crear/editar colaborador y marcar 1, 2, 3+ puestos asignados con pesos opcionales."""

    def __init__(
        self,
        *,
        puestos: Sequence[Dict[str, Any]],
        usuarios_pesa: Sequence[Dict[str, Any]],
        personal_item: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._puestos = [dict(p) for p in (puestos or []) if p.get("activo", True)]
        self._usuarios = [dict(u) for u in (usuarios_pesa or [])]
        self._item = dict(personal_item) if personal_item else None
        self._payload: Optional[Dict[str, Any]] = None

        self._rows_controls: Dict[int, Dict[str, Any]] = {}

        self.setWindowTitle("Editar Puestos y Datos del Colaborador" if self._item else "Nuevo Colaborador Multi-Puesto")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 740, 620)
        except Exception:
            self.setMinimumSize(640, 520)
            self.resize(740, 640)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self) -> None:
        is_dark, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        ts = p.get("text_secondary", "#6E6E73")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr = QLabel("Editar Colaborador y Puestos Asignados" if self._item else "Agregar Colaborador a KPI Global")
        hdr.setStyleSheet("font-size: 17px; font-weight: 700;")
        root.addWidget(hdr)

        sub = QLabel("Marca uno o varios puestos de la Matriz PESA. Cada puesto se evaluará por separado en sus propias ramas.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {ts}; font-size: 12px;")
        root.addWidget(sub)

        # Card datos básicos
        card = QFrame()
        card.setProperty("class", "card")
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setSpacing(10)

        grid.addWidget(_lbl_field("Nombre completo *"), 0, 0)
        self._inp_nombre = QLineEdit(str((self._item or {}).get("nombre_completo") or ""))
        self._inp_nombre.setPlaceholderText("Ej. Alan Terrazas Terrazas")
        grid.addWidget(self._inp_nombre, 1, 0)

        grid.addWidget(_lbl_field("Usuario PESA vinculado (opcional)"), 0, 1)
        self._cmb_usuario = QComboBox()
        self._cmb_usuario.addItem("Sin vínculo directo a cuenta", None)
        for u in self._usuarios:
            tag = "Técnico" if u.get("es_tecnico") else str(u.get("rol") or "Usuario")
            self._cmb_usuario.addItem(f"{u.get('nombre_completo')} ({u.get('usuario')} · {tag})", int(u["id"]))
        if self._item and self._item.get("usuario_id") is not None:
            idx_u = self._cmb_usuario.findData(int(self._item["usuario_id"]))
            if idx_u >= 0:
                self._cmb_usuario.setCurrentIndex(idx_u)
        grid.addWidget(self._cmb_usuario, 1, 1)

        self._chk_activo = QCheckBox("Colaborador activo en evaluaciones")
        self._chk_activo.setChecked(bool(self._item.get("activo", True)) if self._item else True)
        grid.addWidget(self._chk_activo, 2, 0, 1, 2)
        root.addWidget(card)

        # Barra de puestos seleccionados
        bar_p = QHBoxLayout()
        bar_p.addWidget(_lbl_field("Puestos asignados (Multi-Puesto):"))
        bar_p.addStretch()
        self._lbl_count = QLabel("0 seleccionados")
        self._lbl_count.setStyleSheet(f"color: {ts}; font-size: 11.5px; font-weight: 700;")
        bar_p.addWidget(self._lbl_count)
        root.addLayout(bar_p)

        # Lista agrupada por área dentro de QScrollArea
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_w = QWidget()
        scroll_lay = QVBoxLayout(scroll_w)
        scroll_lay.setContentsMargins(2, 2, 6, 2)
        scroll_lay.setSpacing(6)

        assigned_map: Dict[int, Dict[str, Any]] = {}
        for a in ((self._item or {}).get("puestos_asignados") or []):
            assigned_map[int(a["puesto_id"])] = dict(a)

        by_area: Dict[str, List[Dict[str, Any]]] = {}
        for ps in self._puestos:
            ar = str(ps.get("area") or "General").strip() or "General"
            by_area.setdefault(ar, []).append(ps)

        for area_nom, ps_list in by_area.items():
            hdr_a = QLabel(f"  {area_nom.upper()}")
            hdr_a.setFixedHeight(26)
            hdr_a.setStyleSheet(
                f"background: {'#2C2C2E' if is_dark else '#F1F5F9'}; color: {ts};"
                " border-radius: 6px; font-size: 10.5px; font-weight: 700; padding-left: 6px;"
            )
            scroll_lay.addWidget(hdr_a)

            for ps in ps_list:
                pid = int(ps["id"])
                ex_asig = assigned_map.get(pid)
                row_f = QFrame()
                row_f.setStyleSheet(
                    f"QFrame {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; }}"
                )
                row_l = QHBoxLayout(row_f)
                row_l.setContentsMargins(10, 6, 10, 6)
                row_l.setSpacing(10)

                chk = QCheckBox(str(ps.get("nombre") or ""))
                chk.setChecked(ex_asig is not None)
                row_l.addWidget(chk, 1)

                rb_prin = QRadioButton("Principal")
                rb_prin.setAutoExclusive(False)
                rb_prin.setChecked(bool(ex_asig and ex_asig.get("es_principal")))
                row_l.addWidget(rb_prin)

                lbl_w = QLabel("Peso %:")
                lbl_w.setStyleSheet(f"color: {ts}; font-size: 11px;")
                row_l.addWidget(lbl_w)

                sp_w = QDoubleSpinBox()
                sp_w.setRange(0.0, 100.0)
                sp_w.setDecimals(0)
                sp_w.setSingleStep(10.0)
                sp_w.setFixedWidth(78)
                sp_w.setToolTip("0 = promedio equitativo automático entre puestos asignados")
                sp_w.setValue(float(ex_asig.get("peso_en_perfil") or 0.0) if ex_asig else 0.0)
                sp_w.setEnabled(chk.isChecked())
                rb_prin.setEnabled(chk.isChecked())
                row_l.addWidget(sp_w)

                def _on_chk_toggled(checked: bool, r=rb_prin, s=sp_w, this_pid=pid):
                    r.setEnabled(checked)
                    s.setEnabled(checked)
                    if not checked:
                        r.setChecked(False)
                    self._refresh_principal_and_count(preferred_pid=this_pid if checked else None)

                def _on_rb_clicked(checked: bool, this_pid=pid):
                    for k_pid, ctrl in self._rows_controls.items():
                        ctrl["rb"].setChecked(k_pid == this_pid and ctrl["chk"].isChecked())

                chk.toggled.connect(_on_chk_toggled)
                rb_prin.clicked.connect(_on_rb_clicked)

                self._rows_controls[pid] = {"chk": chk, "rb": rb_prin, "sp": sp_w}
                scroll_lay.addWidget(row_f)

        scroll_lay.addStretch()
        scroll.setWidget(scroll_w)
        root.addWidget(scroll, 1)

        self._refresh_principal_and_count()

        # Pie botones
        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(34)
        btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; font-weight: 600; }}"
        )
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("Guardar Colaborador")
        btn_save.setFixedHeight(34)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none;"
            " border-radius: 8px; padding: 0 18px; font-weight: 700; }"
            "QPushButton:hover { background: #A60D26; }"
        )
        btn_save.clicked.connect(self._on_accept)

        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def _refresh_principal_and_count(self, preferred_pid: Optional[int] = None) -> None:
        checked_pids = [pid for pid, ctrl in self._rows_controls.items() if ctrl["chk"].isChecked()]
        n = len(checked_pids)
        self._lbl_count.setText(f"{n} puesto{'s' if n != 1 else ''} seleccionado{'s' if n != 1 else ''}")
        if checked_pids and not any(self._rows_controls[pid]["rb"].isChecked() for pid in checked_pids):
            first_pid = preferred_pid if preferred_pid in checked_pids else checked_pids[0]
            self._rows_controls[first_pid]["rb"].setChecked(True)

    def _on_accept(self) -> None:
        nom = self._inp_nombre.text().strip()
        if not nom:
            QMessageBox.warning(self, "Campo requerido", "Captura el nombre completo del colaborador.")
            return
        asignaciones: List[Dict[str, Any]] = []
        puestos_ids: List[int] = []
        prin_id: Optional[int] = None
        for pid, ctrl in self._rows_controls.items():
            if not ctrl["chk"].isChecked():
                continue
            puestos_ids.append(pid)
            es_p = bool(ctrl["rb"].isChecked())
            if es_p:
                prin_id = pid
            asignaciones.append({
                "puesto_id": pid,
                "es_principal": es_p,
                "peso_en_perfil": float(ctrl["sp"].value()),
            })
        if puestos_ids and prin_id is None:
            asignaciones[0]["es_principal"] = True
            prin_id = puestos_ids[0]

        self._payload = {
            "nombre_completo": nom,
            "usuario_id": self._cmb_usuario.currentData(),
            "activo": bool(self._chk_activo.isChecked()),
            "puestos_ids": puestos_ids,
            "puesto_principal_id": prin_id,
            "asignaciones": asignaciones,
        }
        self.accept()


class PuestoDialog(QDialog):
    """Modal para crear/editar un Puesto de la Matriz KPI."""

    def __init__(self, puesto: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._item = dict(puesto) if puesto else None
        self._payload: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Editar Puesto" if self._item else "Nuevo Puesto en Matriz")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 520, 420)
        except Exception:
            self.setMinimumSize(500, 400)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_t = QLabel("Editar Puesto de la Matriz" if self._item else "Crear Nuevo Puesto")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(lbl_t)

        grid = QGridLayout()
        grid.setSpacing(10)

        grid.addWidget(_lbl_field("Nombre del Puesto *"), 0, 0)
        self._inp_nombre = QLineEdit(str((self._item or {}).get("nombre") or ""))
        grid.addWidget(self._inp_nombre, 1, 0)

        grid.addWidget(_lbl_field("Rama / Área *"), 0, 1)
        self._cmb_area = QComboBox()
        self._cmb_area.setEditable(True)
        cur_area = str((self._item or {}).get("area") or "Servicio").strip() or "Servicio"
        areas_opts = list(RAMAS_PUESTO_SUGERIDAS)
        if cur_area and cur_area not in areas_opts:
            areas_opts.append(cur_area)
        for a_opt in areas_opts:
            self._cmb_area.addItem(a_opt)
        self._cmb_area.setCurrentText(cur_area)
        grid.addWidget(self._cmb_area, 1, 1)

        grid.addWidget(_lbl_field("Reporta a"), 2, 0)
        self._inp_reporta = QLineEdit(str((self._item or {}).get("reporta_a") or ""))
        grid.addWidget(self._inp_reporta, 3, 0)

        grid.addWidget(_lbl_field("Nivel de Riesgo"), 2, 1)
        self._cmb_riesgo = QComboBox()
        for opt in ("Alto", "Medio", "Bajo", ""):
            self._cmb_riesgo.addItem(opt or "Sin especificar", opt)
        cur_r = str((self._item or {}).get("nivel_riesgo") or "")
        idx_r = self._cmb_riesgo.findData(cur_r)
        if idx_r >= 0:
            self._cmb_riesgo.setCurrentIndex(idx_r)
        grid.addWidget(self._cmb_riesgo, 3, 1)

        grid.addWidget(_lbl_field("Meta Verde (% Cumpl.)"), 4, 0)
        self._sp_verde = QDoubleSpinBox()
        self._sp_verde.setRange(50.0, 150.0)
        self._sp_verde.setDecimals(1)
        self._sp_verde.setValue(float((self._item or {}).get("meta_verde") if (self._item or {}).get("meta_verde") is not None else 100.0))
        grid.addWidget(self._sp_verde, 5, 0)

        grid.addWidget(_lbl_field("Meta Amarillo (% Cumpl.)"), 4, 1)
        self._sp_amarillo = QDoubleSpinBox()
        self._sp_amarillo.setRange(30.0, 120.0)
        self._sp_amarillo.setDecimals(1)
        self._sp_amarillo.setValue(float((self._item or {}).get("meta_amarillo") if (self._item or {}).get("meta_amarillo") is not None else 85.0))
        grid.addWidget(self._sp_amarillo, 5, 1)

        grid.addWidget(_lbl_field("Descripción"), 6, 0, 1, 2)
        self._inp_desc = QLineEdit(str((self._item or {}).get("descripcion") or ""))
        grid.addWidget(self._inp_desc, 7, 0, 1, 2)

        root.addLayout(grid)
        root.addStretch()

        btns = QHBoxLayout()
        btns.addStretch()
        btn_c = QPushButton("Cancelar")
        btn_c.setFixedHeight(34)
        btn_c.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; }}")
        btn_c.clicked.connect(self.reject)
        btn_s = QPushButton("Guardar Puesto")
        btn_s.setFixedHeight(34)
        btn_s.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 18px; font-weight: 700; }")
        btn_s.clicked.connect(self._on_accept)
        btns.addWidget(btn_c)
        btns.addWidget(btn_s)
        root.addLayout(btns)

    def _on_accept(self) -> None:
        nom = self._inp_nombre.text().strip()
        if not nom:
            QMessageBox.warning(self, "Campo requerido", "Captura el nombre del puesto.")
            return
        mv = float(self._sp_verde.value())
        ma = float(self._sp_amarillo.value())
        if ma > mv:
            QMessageBox.warning(self, "Metas inválidas", "La meta Amarilla no puede ser mayor que la meta Verde.")
            return
        self._payload = {
            "codigo": (self._item or {}).get("codigo"),
            "nombre": nom,
            "area": self._cmb_area.currentText().strip() or "General",
            "reporta_a": self._inp_reporta.text().strip(),
            "nivel_riesgo": str(self._cmb_riesgo.currentData() or ""),
            "descripcion": self._inp_desc.text().strip(),
            "escala_max": float((self._item or {}).get("escala_max") or 5.0),
            "meta_verde": mv,
            "meta_amarillo": ma,
            "orden": int((self._item or {}).get("orden") or 0),
            "activo": True,
        }
        self.accept()


class RamaDialog(QDialog):
    """Modal para crear/editar una Rama de un Puesto."""

    def __init__(self, puesto_id: int, rama: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._puesto_id = int(puesto_id)
        self._item = dict(rama) if rama else None
        self._payload: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Editar Rama" if self._item else "Nueva Rama del Puesto")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 460, 320)
        except Exception:
            self.setMinimumSize(440, 300)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_t = QLabel("Editar Rama" if self._item else "Agregar Rama al Puesto")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(lbl_t)

        grid = QGridLayout()
        grid.setSpacing(10)

        grid.addWidget(_lbl_field("Nombre de la Rama *"), 0, 0, 1, 2)
        self._inp_nombre = QLineEdit(str((self._item or {}).get("nombre") or ""))
        self._inp_nombre.setPlaceholderText("Ej. Desempeño / KPIs (NR)")
        grid.addWidget(self._inp_nombre, 1, 0, 1, 2)

        grid.addWidget(_lbl_field("Tipo de captura"), 2, 0)
        self._cmb_tipo = QComboBox()
        self._cmb_tipo.addItem("Escala 1 a 5 (Excel oficial)", "ESCALA_1_5")
        self._cmb_tipo.addItem("Porcentaje (0% a 100%)", "PORCENTAJE_0_100")
        idx_t = self._cmb_tipo.findData(str((self._item or {}).get("tipo_captura") or "ESCALA_1_5"))
        if idx_t >= 0:
            self._cmb_tipo.setCurrentIndex(idx_t)
        grid.addWidget(self._cmb_tipo, 3, 0)

        grid.addWidget(_lbl_field("Peso en el puesto % (0 = equitativo)"), 2, 1)
        self._sp_peso = QDoubleSpinBox()
        self._sp_peso.setRange(0.0, 100.0)
        self._sp_peso.setDecimals(2)
        self._sp_peso.setValue(float((self._item or {}).get("peso_rama") or 0.0))
        grid.addWidget(self._sp_peso, 3, 1)

        root.addLayout(grid)
        root.addStretch()

        btns = QHBoxLayout()
        btns.addStretch()
        btn_c = QPushButton("Cancelar")
        btn_c.setFixedHeight(34)
        btn_c.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; }}")
        btn_c.clicked.connect(self.reject)
        btn_s = QPushButton("Guardar Rama")
        btn_s.setFixedHeight(34)
        btn_s.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 18px; font-weight: 700; }")
        btn_s.clicked.connect(self._on_accept)
        btns.addWidget(btn_c)
        btns.addWidget(btn_s)
        root.addLayout(btns)

    def _on_accept(self) -> None:
        nom = self._inp_nombre.text().strip()
        if not nom:
            QMessageBox.warning(self, "Campo requerido", "Captura el nombre de la rama.")
            return
        self._payload = {
            "puesto_id": self._puesto_id,
            "codigo": (self._item or {}).get("codigo"),
            "nombre": nom,
            "tipo_captura": str(self._cmb_tipo.currentData() or "ESCALA_1_5"),
            "peso_rama": float(self._sp_peso.value()),
            "orden": int((self._item or {}).get("orden") or 0),
            "activo": True,
        }
        self.accept()


class CriterioRubricaDialog(QDialog):
    """Modal para crear/editar un Criterio, su Nivel Requerido (NR) y Rúbricas Nivel 1..5."""

    def __init__(self, rama_id: int, criterio: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._rama_id = int(rama_id)
        self._item = dict(criterio) if criterio else None
        self._payload: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Editar Criterio y Rúbricas 1–5" if self._item else "Nuevo Criterio / Indicador")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 740, 610)
        except Exception:
            self.setMinimumSize(640, 520)
            self.resize(740, 620)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")

        rub: Dict[str, Any] = {}
        if self._item:
            raw_r = self._item.get("rubrica") or self._item.get("rubrica_json")
            if isinstance(raw_r, dict):
                rub = dict(raw_r)
            elif isinstance(raw_r, str) and raw_r.strip().startswith("{"):
                try:
                    rub = json.loads(raw_r)
                except Exception:
                    rub = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        lbl_t = QLabel("Editar Criterio y Rúbrica (Niveles 1 a 5)" if self._item else "Agregar Criterio / KPI")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(lbl_t)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        sw = QWidget()
        sl = QVBoxLayout(sw)
        sl.setContentsMargins(2, 2, 6, 2)
        sl.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)
        grid.addWidget(_lbl_field("Nombre del Criterio / KPI *"), 0, 0)
        self._inp_nombre = QLineEdit(str((self._item or {}).get("nombre") or ""))
        grid.addWidget(self._inp_nombre, 1, 0)

        grid.addWidget(_lbl_field("Nivel Requerido (NR: 1–5)"), 0, 1)
        self._sp_nr = QDoubleSpinBox()
        self._sp_nr.setRange(1.0, 5.0)
        self._sp_nr.setDecimals(1)
        self._sp_nr.setSingleStep(0.5)
        self._sp_nr.setValue(float((self._item or {}).get("nivel_requerido") if (self._item or {}).get("nivel_requerido") is not None else 4.0))
        grid.addWidget(self._sp_nr, 1, 1)

        grid.addWidget(_lbl_field("Meta (texto)"), 2, 0)
        self._inp_meta = QLineEdit(str(rub.get("meta") or ""))
        grid.addWidget(self._inp_meta, 3, 0)

        grid.addWidget(_lbl_field("Frecuencia / Responsable"), 2, 1)
        self._inp_freq = QLineEdit(str(rub.get("frecuencia") or ""))
        grid.addWidget(self._inp_freq, 3, 1)

        grid.addWidget(_lbl_field("Objetivo / Fórmula de cálculo"), 4, 0, 1, 2)
        self._inp_formula = QLineEdit(str(rub.get("formula") or rub.get("objetivo") or ""))
        grid.addWidget(self._inp_formula, 5, 0, 1, 2)
        sl.addLayout(grid)

        self._rub_inputs: Dict[str, QPlainTextEdit] = {}
        titles = {
            "1": "Nivel 1 (Deficiente)",
            "2": "Nivel 2 (Básico)",
            "3": "Nivel 3 (Competente)",
            "4": "Nivel 4 (Sobresaliente)",
            "5": "Nivel 5 (Experto)",
        }
        for k in ("1", "2", "3", "4", "5"):
            sl.addWidget(_lbl_field(titles[k]))
            ed = QPlainTextEdit(str(rub.get(k) or ""))
            ed.setFixedHeight(48)
            sl.addWidget(ed)
            self._rub_inputs[k] = ed

        scroll.setWidget(sw)
        root.addWidget(scroll, 1)

        self._orig_rub = rub

        btns = QHBoxLayout()
        btns.addStretch()
        btn_c = QPushButton("Cancelar")
        btn_c.setFixedHeight(34)
        btn_c.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; }}")
        btn_c.clicked.connect(self.reject)
        btn_s = QPushButton("Guardar Criterio")
        btn_s.setFixedHeight(34)
        btn_s.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 18px; font-weight: 700; }")
        btn_s.clicked.connect(self._on_accept)
        btns.addWidget(btn_c)
        btns.addWidget(btn_s)
        root.addLayout(btns)

    def _on_accept(self) -> None:
        nom = self._inp_nombre.text().strip()
        if not nom:
            QMessageBox.warning(self, "Campo requerido", "Captura el nombre del criterio.")
            return
        rub_out = dict(self._orig_rub)
        for k, ed in self._rub_inputs.items():
            rub_out[k] = ed.toPlainText().strip()
        rub_out["meta"] = self._inp_meta.text().strip() or f"NR: {float(self._sp_nr.value()):g}"
        rub_out["frecuencia"] = self._inp_freq.text().strip()
        rub_out["formula"] = self._inp_formula.text().strip()
        rub_out["nr"] = float(self._sp_nr.value())

        self._payload = {
            "rama_id": self._rama_id,
            "codigo": (self._item or {}).get("codigo"),
            "nombre": nom,
            "nivel_requerido": float(self._sp_nr.value()),
            "peso_criterio": float((self._item or {}).get("peso_criterio") or 0.0),
            "rubrica_json": json.dumps(rub_out, ensure_ascii=False),
            "orden": int((self._item or {}).get("orden") or 0),
            "activo": True,
        }
        self.accept()


# ---------------------------------------------------------------------------
# Gestión de Métricas / Medidores por Colaborador y Puesto (Sprint 21+)
# ---------------------------------------------------------------------------

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QHeaderView,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
)


class _MetricasWorkerSignals(QObject):
    finished = pyqtSignal(str, object)  # ("loaded" | "mutated" | "error", payload)


class _MetricasAsyncWorker(QRunnable):
    def __init__(self, signals: _MetricasWorkerSignals, mode: str, fn) -> None:
        super().__init__()
        self._signals = signals
        self._mode = mode
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            self._signals.finished.emit(self._mode, res)
        except Exception as exc:
            try:
                self._signals.finished.emit("error", str(exc))
            except RuntimeError:
                pass


class MedidorFormDialog(QDialog):
    """Formulario modal para crear o editar un medidor/criterio individual o de puesto."""

    def __init__(
        self,
        *,
        colaborador_nombre: str,
        puesto_nombre: str,
        ramas: List[Dict[str, Any]],
        is_admin: bool = False,
        criterio: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._colab_nom = str(colaborador_nombre or "Colaborador")
        self._puesto_nom = str(puesto_nombre or "Puesto")
        self._ramas = list(ramas or [])
        self._is_admin = bool(is_admin)
        self._item = dict(criterio) if criterio else None
        self._payload: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Editar Métrica / Medidor" if self._item else "Agregar Medidor / Criterio")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 700, 610)
        except Exception:
            self.setMinimumSize(620, 520)
            self.resize(700, 620)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())

    @property
    def resultado_payload(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def _build_ui(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        surface_alt = p.get("surface_alt", "#F9FAFB")
        muted = p.get("text_muted", "#6B7280")

        rub: Dict[str, Any] = {}
        if self._item:
            raw_r = self._item.get("rubrica") or self._item.get("rubrica_json")
            if isinstance(raw_r, dict):
                rub = dict(raw_r)
            elif isinstance(raw_r, str) and raw_r.strip().startswith("{"):
                try:
                    rub = json.loads(raw_r)
                except Exception:
                    rub = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        lbl_t = QLabel("Editar Medidor" if self._item else "Nuevo Medidor / Criterio")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(lbl_t)

        lbl_sub = QLabel(f"{self._colab_nom} · {self._puesto_nom}")
        lbl_sub.setStyleSheet(f"font-size: 12px; color: {muted};")
        root.addWidget(lbl_sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        sw = QWidget()
        sl = QVBoxLayout(sw)
        sl.setContentsMargins(2, 2, 6, 2)
        sl.setSpacing(10)

        grid = QGridLayout()
        grid.setSpacing(8)

        grid.addWidget(_lbl_field("Bloque / Rama *"), 0, 0)
        self._cmb_rama = QComboBox()
        for rm in self._ramas:
            if rm.get("id") is not None:
                self._cmb_rama.addItem(str(rm.get("nombre") or "Rama"), int(rm["id"]))
        if self._item and self._item.get("rama_id") is not None:
            idx_r = self._cmb_rama.findData(int(self._item["rama_id"]))
            if idx_r >= 0:
                self._cmb_rama.setCurrentIndex(idx_r)
        grid.addWidget(self._cmb_rama, 1, 0)

        grid.addWidget(_lbl_field("Nivel Requerido (NR 1–5) *"), 0, 1)
        self._sp_nr = QDoubleSpinBox()
        self._sp_nr.setRange(1.0, 5.0)
        self._sp_nr.setDecimals(1)
        self._sp_nr.setSingleStep(0.5)
        nr_def = float(self._item["nivel_requerido"]) if (self._item and self._item.get("nivel_requerido") is not None) else 4.0
        self._sp_nr.setValue(nr_def)
        grid.addWidget(self._sp_nr, 1, 1)

        grid.addWidget(_lbl_field("Nombre del Medidor / Criterio *"), 2, 0, 1, 2)
        self._inp_nombre = QLineEdit(str((self._item or {}).get("nombre") or ""))
        self._inp_nombre.setPlaceholderText("Ej. Cumplimiento semanal de calibraciones sin reprogramación")
        grid.addWidget(self._inp_nombre, 3, 0, 1, 2)

        grid.addWidget(_lbl_field("Meta / Unidad de referencia"), 4, 0)
        meta_init = str((self._item or {}).get("meta_referencia") or rub.get("meta") or "")
        self._inp_meta = QLineEdit(meta_init)
        self._inp_meta.setPlaceholderText("Ej. >= 95% en tiempo y forma")
        grid.addWidget(self._inp_meta, 5, 0)

        grid.addWidget(_lbl_field("Ponderación / Peso % (0 = equitativo)"), 4, 1)
        self._sp_peso = QDoubleSpinBox()
        self._sp_peso.setRange(0.0, 100.0)
        self._sp_peso.setDecimals(1)
        self._sp_peso.setValue(float((self._item or {}).get("peso_criterio") or 0.0))
        grid.addWidget(self._sp_peso, 5, 1)
        sl.addLayout(grid)

        # Selector de alcance: Individual vs Todo el Puesto
        scope_box = QFrame()
        scope_box.setStyleSheet(f"QFrame {{ background: {surface_alt}; border: 1px solid {brd}; border-radius: 10px; }}")
        sbl = QVBoxLayout(scope_box)
        sbl.setContentsMargins(12, 10, 12, 10)
        sbl.setSpacing(6)
        sbl.addWidget(_lbl_field("Alcance del Medidor"))
        self._bg_alcance = QButtonGroup(self)
        self._rb_colab = QRadioButton(f"Solo para {self._colab_nom} (personalizado)")
        self._rb_colab.setChecked(True)
        self._rb_puesto = QRadioButton(f"Para todos en el puesto {self._puesto_nom} (matriz base)")
        es_priv = bool((self._item or {}).get("es_privado_colaborador", False))
        if not self._is_admin or (self._item is not None and es_priv):
            self._rb_puesto.setEnabled(False)
            self._rb_puesto.setToolTip(
                "Medidor exclusivo del colaborador" if es_priv else "Solo el Administrador puede modificar la matriz global del puesto."
            )
        self._bg_alcance.addButton(self._rb_colab)
        self._bg_alcance.addButton(self._rb_puesto)
        sbl.addWidget(self._rb_colab)
        sbl.addWidget(self._rb_puesto)
        sl.addWidget(scope_box)

        rub_hdr = QHBoxLayout()
        rub_hdr.addWidget(_lbl_field("Guía de Evaluación (Niveles 1 a 5)"))
        rub_hdr.addStretch()
        btn_auto = QPushButton("Autocompletar niveles estándar")
        btn_auto.setFixedHeight(26)
        btn_auto.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 6px; padding: 0 10px; font-size: 11px; }}")
        btn_auto.clicked.connect(self._autocompletar_niveles)
        rub_hdr.addWidget(btn_auto)
        sl.addLayout(rub_hdr)

        self._rub_inputs: Dict[str, QPlainTextEdit] = {}
        titles = {
            "1": "Nivel 1 (Deficiente)",
            "2": "Nivel 2 (Básico)",
            "3": "Nivel 3 (Competente)",
            "4": "Nivel 4 (Sobresaliente)",
            "5": "Nivel 5 (Experto)",
        }
        for k in ("1", "2", "3", "4", "5"):
            sl.addWidget(_lbl_field(titles[k]))
            ed = QPlainTextEdit(str(rub.get(k) or ""))
            ed.setFixedHeight(44)
            sl.addWidget(ed)
            self._rub_inputs[k] = ed

        scroll.setWidget(sw)
        root.addWidget(scroll, 1)
        self._orig_rub = rub

        btns = QHBoxLayout()
        btns.addStretch()
        btn_c = QPushButton("Cancelar")
        btn_c.setFixedHeight(34)
        btn_c.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 16px; }}")
        btn_c.clicked.connect(self.reject)
        btn_s = QPushButton("Guardar Medidor")
        btn_s.setFixedHeight(34)
        btn_s.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 18px; font-weight: 700; }")
        btn_s.clicked.connect(self._on_accept)
        btns.addWidget(btn_c)
        btns.addWidget(btn_s)
        root.addLayout(btns)

    def _autocompletar_niveles(self) -> None:
        nr = int(round(float(self._sp_nr.value())))
        meta_txt = self._inp_meta.text().strip()
        suf = f" ({meta_txt})" if meta_txt else ""
        defaults = {
            "1": "Incumplimiento frecuente; requiere supervisión constante.",
            "2": "Cumplimiento parcial con retrasos o desviaciones frecuentes.",
            "3": f"Cumple los mínimos aceptables en actividades rutinarias{suf}.",
            "4": f"Cumple consistentemente el estándar requerido (NR {nr}){suf}.",
            "5": f"Supera la meta con excelencia, autonomía y cero errores{suf}.",
        }
        for k, txt in defaults.items():
            if not self._rub_inputs[k].toPlainText().strip():
                self._rub_inputs[k].setPlainText(txt)

    def _on_accept(self) -> None:
        nom = self._inp_nombre.text().strip()
        if not nom:
            QMessageBox.warning(self, "Campo requerido", "Captura el nombre del medidor o criterio.")
            return
        rama_id = self._cmb_rama.currentData()
        if rama_id is None:
            QMessageBox.warning(self, "Campo requerido", "Selecciona la rama del medidor.")
            return

        rub_out = dict(self._orig_rub)
        for k, ed in self._rub_inputs.items():
            rub_out[k] = ed.toPlainText().strip()
        meta_val = self._inp_meta.text().strip()
        rub_out["meta"] = meta_val or f"NR: {float(self._sp_nr.value()):g}"
        rub_out["nr"] = float(self._sp_nr.value())
        alcance = "PUESTO" if (self._is_admin and self._rb_puesto.isChecked()) else "COLABORADOR"

        self._payload = {
            "rama_id": int(rama_id),
            "nombre": nom,
            "nivel_requerido": float(self._sp_nr.value()),
            "peso_criterio": float(self._sp_peso.value()),
            "meta_referencia": meta_val,
            "rubrica_json": rub_out,
            "alcance": alcance,
        }
        self.accept()


class GestionarMetricasDialog(QDialog):
    """Modal para ver, crear, editar y ocultar/reactivar medidores de un colaborador en un puesto."""

    def __init__(
        self,
        repo: Any,
        personal_id: int,
        colaborador_nombre: str,
        puesto_id: int,
        puesto_nombre: str,
        *,
        is_admin: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._repo = repo
        self._personal_id = int(personal_id)
        self._colab_nom = str(colaborador_nombre or "Colaborador")
        self._puesto_id = int(puesto_id)
        self._puesto_nom = str(puesto_nombre or "Puesto")
        self._is_admin = bool(is_admin)
        self._ramas_gestion: List[Dict[str, Any]] = []
        self._hubo_cambios = False
        self._signals = _MetricasWorkerSignals(self)
        self._signals.finished.connect(self._on_worker_done)

        self.setWindowTitle(f"Gestionar Métricas y Medidores — {self._colab_nom}")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 900, 610)
        except Exception:
            self.setMinimumSize(780, 520)
            self.resize(900, 620)
        self._build_ui()
        self.setStyleSheet(_base_dialog_css())
        self.cargar_metricas()

    @property
    def hubo_cambios(self) -> bool:
        return bool(self._hubo_cambios)

    def _build_ui(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        surface_alt = p.get("surface_alt", "#F9FAFB")
        muted = p.get("text_muted", "#6B7280")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        top = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        lbl_t = QLabel(f"Métricas y Medidores — {self._colab_nom}")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        tcol.addWidget(lbl_t)
        self._lbl_sub = QLabel(f"Puesto: {self._puesto_nom} · Agrega o personaliza criterios sin dañar la matriz base")
        self._lbl_sub.setStyleSheet(f"font-size: 12px; color: {muted};")
        tcol.addWidget(self._lbl_sub)
        top.addLayout(tcol, 1)

        self._btn_add = QPushButton("+ Agregar Medidor")
        self._btn_add.setFixedHeight(34)
        self._btn_add.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 14px; font-weight: 700; }")
        self._btn_add.clicked.connect(self._abrir_nuevo)
        top.addWidget(self._btn_add)
        root.addLayout(top)

        self._lbl_status = QLabel("Cargando medidores...")
        self._lbl_status.setStyleSheet(f"font-size: 12px; color: {muted}; padding: 4px 8px; background: {surface_alt}; border: 1px solid {brd}; border-radius: 6px;")
        root.addWidget(self._lbl_status)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(5)
        self._tree.setHeaderLabels(["MEDIDOR / CRITERIO", "NR", "META / REFERENCIA", "ESTADO / ALCANCE", "ACCIONES"])
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(True)
        self._tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        hdr = self._tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._tree.setColumnWidth(1, 56)
        self._tree.setColumnWidth(2, 175)
        self._tree.setColumnWidth(3, 145)
        self._tree.setColumnWidth(4, 210)
        root.addWidget(self._tree, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_close = QPushButton("Cerrar")
        btn_close.setFixedHeight(34)
        btn_close.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 8px; padding: 0 18px; }}")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

    def _run_bg(self, mode: str, fn) -> None:
        self._lbl_status.setText("Sincronizando con servidor...")
        QThreadPool.globalInstance().start(_MetricasAsyncWorker(self._signals, mode, fn))

    def cargar_metricas(self) -> None:
        def _do():
            return self._repo.listar_metricas(self._personal_id, self._puesto_id)
        self._run_bg("loaded", _do)

    def _on_worker_done(self, mode: str, payload: object) -> None:
        if mode == "error":
            self._lbl_status.setText(f"Error: {payload}")
            QMessageBox.warning(self, "Error en Métricas", str(payload))
            return
        if isinstance(payload, dict):
            self._ramas_gestion = list(payload.get("ramas_gestion") or payload.get("ramas") or [])
            if mode == "mutated":
                self._hubo_cambios = True
            self._poblar_arbol()

    def _poblar_arbol(self) -> None:
        _, p = _dlg_tokens()
        brd = p.get("border", "#E5E7EB")
        surface = p.get("surface", "#FFFFFF")
        muted = p.get("text_muted", "#6B7280")

        self._tree.clear()
        tot_act = 0
        tot_pers = 0
        tot_ocultos = 0

        for rm in self._ramas_gestion:
            crits = list(rm.get("criterios") or [])
            top_item = QTreeWidgetItem([f"{rm.get('nombre', 'Rama')} ({len(crits)})", "", "", "", ""])
            f_b = top_item.font(0)
            f_b.setBold(True)
            top_item.setFont(0, f_b)
            self._tree.addTopLevelItem(top_item)

            for c in crits:
                es_priv = bool(c.get("es_privado_colaborador"))
                oculto = bool(c.get("oculto_colaborador"))
                activo = bool(c.get("activo_efectivo", True))
                if activo:
                    tot_act += 1
                if es_priv or c.get("tiene_override"):
                    tot_pers += 1
                if oculto:
                    tot_ocultos += 1

                if oculto:
                    est_txt = "Oculto (colaborador)"
                elif es_priv:
                    est_txt = "Personalizado"
                elif c.get("tiene_override"):
                    est_txt = "Ajustado (colaborador)"
                else:
                    est_txt = "Base del puesto"

                row_it = QTreeWidgetItem([
                    str(c.get("nombre") or ""),
                    f"{float(c.get('nivel_requerido') or 4.0):g}",
                    str(c.get("meta_referencia") or (c.get("rubrica") or {}).get("meta") or "—"),
                    est_txt,
                    "",
                ])
                if oculto:
                    for col_i in range(4):
                        row_it.setForeground(col_i, Qt.GlobalColor.gray)
                top_item.addChild(row_it)

                act_w = QWidget()
                act_l = QHBoxLayout(act_w)
                act_l.setContentsMargins(4, 2, 4, 2)
                act_l.setSpacing(6)

                btn_ed = QPushButton("Editar")
                btn_ed.setFixedHeight(24)
                btn_ed.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; border-radius: 6px; padding: 0 8px; font-size: 11px; }}")
                btn_ed.clicked.connect(lambda _, crit=dict(c): self._editar_criterio(crit))
                act_l.addWidget(btn_ed)

                if oculto:
                    btn_tog = QPushButton("Reactivar")
                    btn_tog.setFixedHeight(24)
                    btn_tog.setStyleSheet("QPushButton { background: #16A34A; color: #FFFFFF; border: none; border-radius: 6px; padding: 0 8px; font-size: 11px; font-weight: 600; }")
                    btn_tog.clicked.connect(lambda _, cid=int(c["id"]), priv=es_priv: self._reactivar_criterio(cid, priv))
                    act_l.addWidget(btn_tog)
                else:
                    lbl_del = "Eliminar" if es_priv else "Ocultar"
                    btn_del = QPushButton(lbl_del)
                    btn_del.setFixedHeight(24)
                    btn_del.setStyleSheet(f"QPushButton {{ background: {surface}; border: 1px solid {brd}; color: #C8102E; border-radius: 6px; padding: 0 8px; font-size: 11px; }}")
                    btn_del.clicked.connect(lambda _, crit=dict(c): self._quitar_criterio(crit))
                    act_l.addWidget(btn_del)

                act_l.addStretch()
                self._tree.setItemWidget(row_it, 4, act_w)

            top_item.setExpanded(True)

        self._lbl_status.setText(
            f"Medidores activos: {tot_act}  ·  Personalizados/ajustados: {tot_pers}  ·  Ocultos: {tot_ocultos}"
        )
        self._lbl_status.setStyleSheet(f"font-size: 12px; color: {muted}; padding: 4px 8px; border: 1px solid {brd}; border-radius: 6px;")

    def _abrir_nuevo(self) -> None:
        if not self._ramas_gestion:
            QMessageBox.information(self, "Sin ramas", "Este puesto aún no tiene ramas configuradas.")
            return
        dlg = MedidorFormDialog(
            colaborador_nombre=self._colab_nom,
            puesto_nombre=self._puesto_nom,
            ramas=self._ramas_gestion,
            is_admin=self._is_admin,
            criterio=None,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            payload = dlg.resultado_payload
            self._run_bg("mutated", lambda: self._repo.crear_kpi_metrica(self._personal_id, self._puesto_id, payload) if hasattr(self._repo, "crear_kpi_metrica") else self._repo.crear_metrica(self._personal_id, self._puesto_id, payload))

    def _editar_criterio(self, crit: Dict[str, Any]) -> None:
        dlg = MedidorFormDialog(
            colaborador_nombre=self._colab_nom,
            puesto_nombre=self._puesto_nom,
            ramas=self._ramas_gestion,
            is_admin=self._is_admin,
            criterio=crit,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.resultado_payload:
            payload = dlg.resultado_payload
            cid = int(crit["id"])
            self._run_bg("mutated", lambda: self._repo.editar_metrica(self._personal_id, self._puesto_id, cid, payload))

    def _reactivar_criterio(self, criterio_id: int, es_privado: bool) -> None:
        payload = {"activo": True, "alcance": "COLABORADOR"}
        self._run_bg("mutated", lambda: self._repo.editar_metrica(self._personal_id, self._puesto_id, int(criterio_id), payload))

    def _quitar_criterio(self, crit: Dict[str, Any]) -> None:
        cid = int(crit["id"])
        es_priv = bool(crit.get("es_privado_colaborador"))
        if es_priv:
            resp = QMessageBox.question(
                self,
                "Eliminar Medidor Personalizado",
                f"¿Eliminar el medidor '{crit.get('nombre', '')}' para {self._colab_nom}?\n(Si tiene historial evaluado se desactivará sin perder registros.)",
            )
            if resp != QMessageBox.StandardButton.Yes:
                return
        self._run_bg("mutated", lambda: self._repo.eliminar_metrica(self._personal_id, self._puesto_id, cid, alcance="COLABORADOR"))
