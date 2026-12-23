# -*- coding: utf-8 -*-
"""
servicios_pesa/ui/widgets/intervalos_widget.py — Widget reutilizable Apple/Linear
para captura y validación de Básculas de Intervalos Múltiples (NOM-010-SCFI-1994).

Soporta:
  - Pregunta "¿Es báscula de intervalos múltiples?" con default en "No" (100% oculto
    cuando está en "No" para no alterar flujos de intervalo único).
  - De 2 a 6 intervalos encadenados automáticamente (`desde_i = hasta_{i-1}`).
  - Validación en vivo contra `nom010_engine.normalizar_intervalos`.
  - Tema Claro/Oscuro dinámico vía `theme_manager.subscribe` con limpieza en `destroyed`.
"""
from __future__ import annotations

import json
import weakref
from typing import Any, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QGridLayout,
    QLabel, QLineEdit, QPushButton, QWidget, QSizePolicy,
)

from nom010_engine import (
    formatear_resumen_intervalos,
    normalizar_intervalos,
    parse_intervalos_lista,
)
from ui.theme import PALETTE, theme_manager, repolish_widget


def _to_pos_float_ui(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v if v > 0 else None
    s = str(val).strip().replace(",", ".")
    if not s:
        return None
    import re as _re
    m = _re.search(r"(\d+(?:\.\d+)?)", s.replace(" ", ""))
    if not m:
        return None
    try:
        v = float(m.group(1))
        return v if v > 0 else None
    except Exception:
        return None


def _fmt_num_clean(val: Any) -> str:
    try:
        f = float(val)
        if abs(f - round(f)) < 1e-12:
            return str(int(round(f)))
        return f"{f:.10f}".rstrip("0").rstrip(".")
    except Exception:
        return ""


class IntervalosBasculaWidget(QFrame):
    """Widget Apple/Linear para configurar básculas mono-intervalo o multi-intervalo."""

    changed = pyqtSignal()

    MAX_INTERVALOS = 6
    MIN_INTERVALOS = 2

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        compact: bool = False,
        read_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self._compact = bool(compact)
        self._read_only = bool(read_only)
        self._unidad: str = "kg"
        self._base_cap: Optional[float] = None
        self._base_div: Optional[float] = None
        self._is_multi: bool = False
        self._updating: bool = False
        self._rows: list[dict[str, Any]] = []

        self.setObjectName("IntervalosBasculaWidget")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._build_ui()

        self_ref = weakref.ref(self)

        def _on_theme(_is_dark: bool, _ref=self_ref) -> None:
            obj = _ref()
            if obj is not None:
                obj._apply_theme()

        self._theme_cb = _on_theme
        theme_manager.subscribe(self._theme_cb)
        self.destroyed.connect(lambda *_: theme_manager.unsubscribe(self._theme_cb))
        self._apply_theme()

    def _build_ui(self) -> None:
        pad = 10 if self._compact else 12
        root = QVBoxLayout(self)
        root.setContentsMargins(pad, pad - 1, pad, pad - 1)
        root.setSpacing(8)

        # Cabecera con pregunta + segmented toggle No / Sí
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        lbl_wrap = QVBoxLayout()
        lbl_wrap.setSpacing(1)
        self.lbl_pregunta = QLabel("¿Es báscula de intervalos múltiples?")
        self.lbl_pregunta.setWordWrap(True)
        lbl_wrap.addWidget(self.lbl_pregunta)

        self.lbl_sub = QLabel(
            "Actívalo si la báscula cambia su división de escala (d) según el rango de carga."
        )
        self.lbl_sub.setWordWrap(True)
        lbl_wrap.addWidget(self.lbl_sub)
        hdr.addLayout(lbl_wrap, 1)

        seg_box = QFrame()
        seg_box.setObjectName("IntervalosSegBox")
        seg_lay = QHBoxLayout(seg_box)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)

        self.btn_no = QPushButton("No")
        self.btn_no.setCheckable(True)
        self.btn_no.setChecked(True)
        self.btn_no.setFixedHeight(28)
        self.btn_no.setMinimumWidth(46)
        self.btn_no.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_si = QPushButton("Sí")
        self.btn_si.setCheckable(True)
        self.btn_si.setChecked(False)
        self.btn_si.setFixedHeight(28)
        self.btn_si.setMinimumWidth(46)
        self.btn_si.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_no.clicked.connect(lambda: self._on_toggle(False))
        self.btn_si.clicked.connect(lambda: self._on_toggle(True))
        if self._read_only:
            self.btn_no.setEnabled(False)
            self.btn_si.setEnabled(False)

        seg_lay.addWidget(self.btn_no)
        seg_lay.addWidget(self.btn_si)
        hdr.addWidget(seg_box, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(hdr)

        # Panel desplegable de tramos encadenados
        self.body_widget = QWidget()
        body_lay = QVBoxLayout(self.body_widget)
        body_lay.setContentsMargins(0, 4, 0, 0)
        body_lay.setSpacing(6)

        self.grid_widget = QWidget()
        self.grid = QGridLayout(self.grid_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(5)
        body_lay.addWidget(self.grid_widget)

        # Barra inferior: botón + Agregar intervalo + resumen / validación
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_add = QPushButton("+ Agregar intervalo")
        self.btn_add.setFixedHeight(28)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._agregar_fila)
        if self._read_only:
            self.btn_add.setVisible(False)
        foot.addWidget(self.btn_add, 0)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        foot.addWidget(self.lbl_status, 1)
        body_lay.addLayout(foot)

        self.body_widget.setVisible(False)
        root.addWidget(self.body_widget)

    def _apply_theme(self) -> None:
        p = PALETTE
        self.setStyleSheet(
            f"""
            #IntervalosBasculaWidget {{
                background-color: {p['surface_elevated']};
                border: 1px solid {p['border']};
                border-radius: 10px;
            }}
            #IntervalosSegBox {{
                background-color: {p['surface_muted']};
                border: 1px solid {p['border']};
                border-radius: 8px;
            }}
            """
        )
        self.lbl_pregunta.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {p['text_primary']}; background: transparent;"
        )
        self.lbl_sub.setStyleSheet(
            f"font-size: 11px; color: {p['text_secondary']}; background: transparent;"
        )
        self._style_toggle_buttons()
        self.btn_add.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {p['surface']};
                color: {p['text_primary']};
                border: 1px solid {p['border_strong']};
                border-radius: 7px;
                padding: 0 10px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {p['surface_hover']};
            }}
            QPushButton:disabled {{
                color: {p['text_tertiary']};
            }}
            """
        )
        self._refresh_row_styles()
        self._refresh_status_label()
        repolish_widget(self)

    def _style_toggle_buttons(self) -> None:
        p = PALETTE
        if self._is_multi:
            no_css = (
                f"QPushButton {{ background: transparent; color: {p['text_secondary']}; "
                f"border: none; border-radius: 6px; font-size: 11px; font-weight: 500; }}"
            )
            si_css = (
                f"QPushButton {{ background: {p['brand']}; color: #FFFFFF; "
                f"border: none; border-radius: 6px; font-size: 11px; font-weight: 700; }}"
            )
        else:
            no_css = (
                f"QPushButton {{ background: {p['surface']}; color: {p['text_primary']}; "
                f"border: 1px solid {p['border_strong']}; border-radius: 6px; font-size: 11px; font-weight: 700; }}"
            )
            si_css = (
                f"QPushButton {{ background: transparent; color: {p['text_secondary']}; "
                f"border: none; border-radius: 6px; font-size: 11px; font-weight: 500; }}"
            )
        self.btn_no.setStyleSheet(no_css)
        self.btn_si.setStyleSheet(si_css)

    def _refresh_row_styles(self) -> None:
        p = PALETTE
        ed_css = (
            f"QLineEdit {{ background: {p['surface']}; color: {p['text_primary']}; "
            f"border: 1px solid {p['border_strong']}; border-radius: 6px; padding: 3px 7px; font-size: 12px; }}"
        )
        ro_css = (
            f"QLineEdit {{ background: {p['surface_muted']}; color: {p['text_secondary']}; "
            f"border: 1px solid {p['border']}; border-radius: 6px; padding: 3px 7px; font-size: 12px; }}"
        )
        del_css = (
            f"QPushButton {{ background: {p['surface']}; color: {p['dot_red']}; "
            f"border: 1px solid {p['border_strong']}; border-radius: 6px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {p['sem_red_bg']}; }}"
            f"QPushButton:disabled {{ color: {p['text_tertiary']}; border-color: {p['border']}; background: transparent; }}"
        )
        for row in self._rows:
            row["lbl_idx"].setStyleSheet(
                f"font-size: 11px; font-weight: 700; color: {p['text_secondary']}; background: transparent;"
            )
            row["ed_desde"].setStyleSheet(ro_css)
            row["ed_hasta"].setStyleSheet(ro_css if self._read_only else ed_css)
            row["ed_d"].setStyleSheet(ro_css if self._read_only else ed_css)
            row["btn_del"].setStyleSheet(del_css)

    # ── API pública ──────────────────────────────────────────────────────────

    def set_read_only(self, read_only: bool) -> None:
        self._read_only = bool(read_only)
        en = not self._read_only
        self.btn_no.setEnabled(en)
        self.btn_si.setEnabled(en)
        self.btn_add.setVisible(en)
        self.btn_add.setEnabled(en and len(self._rows) < self.MAX_INTERVALOS)
        can_del = en and len(self._rows) > self.MIN_INTERVALOS
        for r in self._rows:
            r["ed_hasta"].setReadOnly(self._read_only)
            r["ed_d"].setReadOnly(self._read_only)
            r["btn_del"].setVisible(en)
            r["btn_del"].setEnabled(can_del)
        self._refresh_row_styles()

    def set_editable(self, editable: bool) -> None:
        self.set_read_only(not editable)

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        pad = 8 if self._compact else 12
        lay = self.layout()
        if lay is not None:
            lay.setContentsMargins(pad, pad - 1, pad, pad - 1)

    def set_unit(self, unidad: str) -> None:
        clean = str(unidad or "").strip() or "kg"
        if clean != self._unidad:
            self._unidad = clean
            self._rebuild_grid()
            self._refresh_status_label()

    def set_base_specs(self, capacidad_max: Any = None, division_min: Any = None) -> None:
        cap = _to_pos_float_ui(capacidad_max)
        div = _to_pos_float_ui(division_min)
        if cap is not None:
            self._base_cap = cap
        if div is not None:
            self._base_div = div

    def is_multi_intervalo(self) -> bool:
        return bool(self._is_multi)

    def get_intervalos(self) -> list[dict[str, float]]:
        if not self._is_multi:
            return []
        out: list[dict[str, float]] = []
        for row in self._rows:
            desde_v = _to_pos_float_ui(row["ed_desde"].text())
            hasta_v = _to_pos_float_ui(row["ed_hasta"].text())
            d_v = _to_pos_float_ui(row["ed_d"].text())
            desde_eff = 0.0 if len(out) == 0 else (desde_v if desde_v is not None else out[-1]["hasta"])
            out.append({
                "desde": float(desde_eff),
                "hasta": float(hasta_v or 0.0),
                "d": float(d_v or 0.0),
            })
        return out

    def get_data(self) -> dict[str, Any]:
        if not self._is_multi:
            return {
                "es_multi_intervalo": False,
                "intervalos": [],
                "intervalos_json": "[]",
            }
        raw_list = self.get_intervalos()
        try:
            norm = normalizar_intervalos(True, raw_list)
            ivs = list(norm["intervalos"])
        except Exception:
            ivs = raw_list
        return {
            "es_multi_intervalo": True,
            "intervalos": ivs,
            "intervalos_json": json.dumps(ivs, ensure_ascii=False),
        }

    def validate(self) -> tuple[bool, str, dict[str, Any]]:
        if not self._is_multi:
            return True, "", {"es_multi_intervalo": False, "intervalos": []}
        try:
            res = normalizar_intervalos(True, self.get_intervalos())
            return True, "", res
        except ValueError as exc:
            return False, str(exc), {"es_multi_intervalo": True, "intervalos": self.get_intervalos()}

    def set_data(self, es_multi_intervalo: Any, intervalos: Any) -> None:
        self._updating = True
        try:
            parsed = parse_intervalos_lista(intervalos)
            flag = bool(es_multi_intervalo) and len(parsed) >= 2
            self._is_multi = flag
            self.btn_no.setChecked(not flag)
            self.btn_si.setChecked(flag)
            self.body_widget.setVisible(flag)
            if flag:
                self._set_rows_from_data(parsed[: self.MAX_INTERVALOS])
            else:
                self._clear_rows()
            self._style_toggle_buttons()
            self._refresh_status_label()
        finally:
            self._updating = False

    # ── Manejo interno de filas y encadenamiento ─────────────────────────────

    def _on_toggle(self, active: bool) -> None:
        if self._read_only or self._updating:
            return
        self._updating = True
        try:
            self._is_multi = bool(active)
            self.btn_no.setChecked(not self._is_multi)
            self.btn_si.setChecked(self._is_multi)
            self.body_widget.setVisible(self._is_multi)
            if self._is_multi and len(self._rows) < self.MIN_INTERVALOS:
                cap = self._base_cap or 100.0
                d1 = self._base_div or (0.001 if cap <= 100.0 else 0.1)
                mid = round(cap * 0.5, 6)
                d2 = round(d1 * 2.0, 10)
                self._set_rows_from_data([
                    {"desde": 0.0, "hasta": mid, "d": d1},
                    {"desde": mid, "hasta": cap, "d": d2},
                ])
            self._style_toggle_buttons()
            self._refresh_status_label()
        finally:
            self._updating = False
        self.changed.emit()

    def _clear_rows(self) -> None:
        self._rows.clear()
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.deleteLater()

    def _set_rows_from_data(self, items: list[dict[str, Any]]) -> None:
        self._clear_rows()
        for item in items:
            self._create_row_widgets(item.get("desde", 0), item.get("hasta", ""), item.get("d", ""))
        self._rebuild_grid()

    def _create_row_widgets(self, desde: Any, hasta: Any, d_val: Any) -> dict[str, Any]:
        idx = len(self._rows) + 1
        lbl_idx = QLabel(f"W{idx}")
        lbl_idx.setAlignment(Qt.AlignmentFlag.AlignCenter)

        ed_desde = QLineEdit(_fmt_num_clean(desde) if idx > 1 else "0")
        ed_desde.setReadOnly(True)
        ed_desde.setAlignment(Qt.AlignmentFlag.AlignRight)
        ed_desde.setFixedHeight(28)

        ed_hasta = QLineEdit(_fmt_num_clean(hasta) if hasta not in (None, "") else "")
        ed_hasta.setPlaceholderText("Hasta")
        ed_hasta.setAlignment(Qt.AlignmentFlag.AlignRight)
        ed_hasta.setFixedHeight(28)
        ed_hasta.setReadOnly(self._read_only)

        ed_d = QLineEdit(_fmt_num_clean(d_val) if d_val not in (None, "") else "")
        ed_d.setPlaceholderText("División d")
        ed_d.setAlignment(Qt.AlignmentFlag.AlignRight)
        ed_d.setFixedHeight(28)
        ed_d.setReadOnly(self._read_only)

        btn_del = QPushButton("−")
        btn_del.setFixedSize(28, 28)
        btn_del.setToolTip("Eliminar intervalo")
        btn_del.setVisible(not self._read_only)

        row_dict: dict[str, Any] = {
            "lbl_idx": lbl_idx,
            "ed_desde": ed_desde,
            "ed_hasta": ed_hasta,
            "ed_d": ed_d,
            "btn_del": btn_del,
        }
        ed_hasta.textChanged.connect(self._on_row_edited)
        ed_d.textChanged.connect(self._on_row_edited)
        btn_del.clicked.connect(lambda _=False, r=row_dict: self._eliminar_fila(r))
        self._rows.append(row_dict)
        return row_dict

    def _rebuild_grid(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.setParent(None)

        p = PALETTE
        hdr_css = f"font-size: 10px; font-weight: 700; color: {p['text_secondary']}; background: transparent;"
        headers = [
            ("#", 0),
            (f"Desde ({self._unidad})", 1),
            (f"Hasta ({self._unidad}) *", 2),
            (f"División d ({self._unidad}) *", 3),
            ("", 4),
        ]
        for txt, col in headers:
            if col == 4 and self._read_only:
                continue
            hl = QLabel(txt)
            hl.setStyleSheet(hdr_css)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter if col in (0, 4) else Qt.AlignmentFlag.AlignRight)
            self.grid.addWidget(hl, 0, col)

        self.grid.setColumnStretch(0, 0)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 1)
        self.grid.setColumnStretch(3, 1)
        self.grid.setColumnStretch(4, 0)

        can_del = (not self._read_only) and len(self._rows) > self.MIN_INTERVALOS
        for r_idx, row in enumerate(self._rows, start=1):
            row["lbl_idx"].setText(f"W{r_idx}")
            if r_idx == 1:
                row["ed_desde"].setText("0")
            else:
                prev_h = self._rows[r_idx - 2]["ed_hasta"].text().strip()
                row["ed_desde"].setText(prev_h or "—")
            row["btn_del"].setEnabled(can_del)
            row["lbl_idx"].setParent(self.grid_widget)
            row["ed_desde"].setParent(self.grid_widget)
            row["ed_hasta"].setParent(self.grid_widget)
            row["ed_d"].setParent(self.grid_widget)
            self.grid.addWidget(row["lbl_idx"], r_idx, 0)
            self.grid.addWidget(row["ed_desde"], r_idx, 1)
            self.grid.addWidget(row["ed_hasta"], r_idx, 2)
            self.grid.addWidget(row["ed_d"], r_idx, 3)
            if not self._read_only:
                row["btn_del"].setParent(self.grid_widget)
                self.grid.addWidget(row["btn_del"], r_idx, 4)

        self.btn_add.setEnabled((not self._read_only) and len(self._rows) < self.MAX_INTERVALOS)
        self._refresh_row_styles()

    def _on_row_edited(self, *_args: Any) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            for i in range(1, len(self._rows)):
                prev_h = self._rows[i - 1]["ed_hasta"].text().strip()
                self._rows[i]["ed_desde"].setText(prev_h or "—")
            self._refresh_status_label()
        finally:
            self._updating = False
        self.changed.emit()

    def _agregar_fila(self) -> None:
        if self._read_only or len(self._rows) >= self.MAX_INTERVALOS:
            return
        self._updating = True
        try:
            last_h = _to_pos_float_ui(self._rows[-1]["ed_hasta"].text()) if self._rows else 0.0
            last_d = _to_pos_float_ui(self._rows[-1]["ed_d"].text()) if self._rows else 0.001
            desde_new = float(last_h or 0.0)
            hasta_new = round(desde_new * 1.5, 6) if desde_new > 0 else 100.0
            d_new = round((last_d or 0.001) * 2.0, 10)
            self._create_row_widgets(desde_new, hasta_new, d_new)
            self._rebuild_grid()
            self._refresh_status_label()
        finally:
            self._updating = False
        self.changed.emit()

    def _eliminar_fila(self, target_row: dict[str, Any]) -> None:
        if self._read_only or len(self._rows) <= self.MIN_INTERVALOS:
            return
        self._updating = True
        try:
            if target_row in self._rows:
                self._rows.remove(target_row)
                for w_k in ("lbl_idx", "ed_desde", "ed_hasta", "ed_d", "btn_del"):
                    w = target_row.get(w_k)
                    if w is not None:
                        w.setParent(None)
                        w.deleteLater()
            self._rebuild_grid()
            self._refresh_status_label()
        finally:
            self._updating = False
        self.changed.emit()

    def _refresh_status_label(self) -> None:
        p = PALETTE
        if not self._is_multi:
            self.lbl_status.setText("")
            return
        ok, err, norm = self.validate()
        if ok:
            resumen = formatear_resumen_intervalos(norm.get("intervalos") or [], unidad=self._unidad, compacto=False)
            self.lbl_status.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {p['sem_green_fg']}; background: transparent;"
            )
            self.lbl_status.setText(f"✓ {resumen}")
        else:
            self.lbl_status.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {p['sem_red_fg']}; background: transparent;"
            )
            self.lbl_status.setText(err)
