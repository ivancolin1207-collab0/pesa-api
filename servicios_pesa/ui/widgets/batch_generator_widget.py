"""
batch_generator_widget.py — Asistente de Generación de Formatos (4 pasos)
Servicios PESA v2.1

Flujo:
  Paso 1 → Modalidad      : Digital (Tablet) | Físico (Calca)
  Paso 2 → Tipo documento : OS | RMA | RE
  Paso 3 → Parámetros     : Cliente, Técnico, Cantidad, Fecha
  Paso 4 → Acción         : Generar PDF  |  Asignar a Tablet
"""
from __future__ import annotations

import copy
import json
import logging
import datetime
from datetime import date
from typing import Optional

from PyQt6.QtCore    import (
    Qt, QTimer, pyqtSignal, QThread, pyqtSlot, QStringListModel, QDate,
    QObject, QRunnable, QThreadPool,
)
from PyQt6.QtGui     import QFont, QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QFrame, QSpinBox, QDateEdit, QCheckBox, QDialog,
    QComboBox, QScrollArea, QSizePolicy,
    QButtonGroup, QRadioButton, QMessageBox,
    QProgressBar, QAbstractItemView, QTextEdit, QLineEdit, QCompleter, QListView,
    QListWidget, QListWidgetItem, QTabWidget,
)

logger = logging.getLogger(__name__)

# ─── Dependencias opcionales ──────────────────────────────────────────────────
try:
    from database.connection import db_pool as _db_pool
    _HAS_DB = True
except ImportError:
    _HAS_DB = False
    _db_pool = None

try:
    from auth.session_context import session
    _HAS_SESSION = True
except ImportError:
    _HAS_SESSION = False
    session = None

try:
    from ui.widgets.intervalos_widget import IntervalosBasculaWidget
    _HAS_INTERVALOS_W = True
except ImportError:
    _HAS_INTERVALOS_W = False
    IntervalosBasculaWidget = None

# ─── Paleta dinámica (lee tokens vivos de ui.theme) ──────────────────────────
from ui.theme import PALETTE, theme_manager, repolish_widget

_RED   = "#C8102E"
_AMBER = "#D97706"


# ══════════════════════════════════════════════════════════════════════════════
# EquipoCard — Tarjeta de datos del instrumento por índice de equipo
# ══════════════════════════════════════════════════════════════════════════════
_EQUIPO_FIELD_STYLE = ""  # Heredado 100% del QSS global Apple Light / Dark

class _SelectorBasculasDialog(QDialog):
    """Selector múltiple minimalista de básculas registradas del cliente/sucursal."""

    def __init__(self, catalog: list[dict], parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._catalog = list(catalog or [])
        self._selected: list[dict] = []
        self.setWindowTitle("Seleccionar Básculas del Cliente")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 760, 520)
        except Exception:
            self.resize(760, 520)
        self._build()

    @staticmethod
    def _fmt_label(item: dict) -> str:
        id_eq = str(item.get("id_indicador") or item.get("id_equipo") or "").strip() or "Sin ID"
        mk_md = " ".join(x for x in (item.get("marca"), item.get("modelo")) if x).strip() or "Báscula"
        sn = str(item.get("numero_serie") or "").strip() or "sin SN"
        ub = str(item.get("ubicacion") or "").strip()
        cap = str(item.get("capacidad_max") or "").strip()
        cel = str(item.get("resumen_celdas") or "").strip()
        parts = [id_eq, mk_md, f"SN: {sn}"]
        if ub:
            parts.append(ub)
        if cap:
            parts.append(cap)
        if cel and cel != "—":
            parts.append(f"Celdas: {cel}")
        if item.get("ultima_revision_fecha"):
            rev = f"Rev: {item['ultima_revision_fecha']}"
            if item.get("ultima_revision_tecnico"):
                rev += f" ({item['ultima_revision_tecnico']})"
            parts.append(rev)
        return "  ·  ".join(parts)

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        lbl_t = QLabel("Selecciona una o varias básculas registradas para autocompletar el lote")
        lbl_t.setProperty("role", "subSectionTitle")
        lay.addWidget(lbl_t)

        top = QHBoxLayout()
        self._inp_search = QLineEdit()
        self._inp_search.setFixedHeight(34)
        self._inp_search.setPlaceholderText("Filtrar por ID, marca, modelo, N° serie, ubicación o celda...")
        self._inp_search.textChanged.connect(self._filtrar)
        top.addWidget(self._inp_search, stretch=1)

        btn_all = QPushButton("Todas")
        btn_all.setProperty("variant", "secondary")
        btn_all.setFixedHeight(34)
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        top.addWidget(btn_all)

        btn_none = QPushButton("Limpiar")
        btn_none.setProperty("variant", "secondary")
        btn_none.setFixedHeight(34)
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        top.addWidget(btn_none)
        lay.addLayout(top)

        self._list = QListWidget()
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for item in self._catalog:
            lw = QListWidgetItem(self._fmt_label(item))
            lw.setFlags(lw.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            lw.setCheckState(Qt.CheckState.Unchecked)
            lw.setData(Qt.ItemDataRole.UserRole, item)
            self._list.addItem(lw)
        self._list.itemChanged.connect(self._actualizar_btn_aplicar)
        lay.addWidget(self._list, stretch=1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.clicked.connect(self.reject)
        self._btn_ok = QPushButton("Aplicar selección (0)")
        self._btn_ok.setProperty("variant", "primary")
        self._btn_ok.setEnabled(False)
        self._btn_ok.clicked.connect(self._confirmar)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_ok)
        lay.addLayout(btns)

    def _filtrar(self, texto: str) -> None:
        q = (texto or "").strip().lower()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._list.count()):
            it = self._list.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def _actualizar_btn_aplicar(self) -> None:
        cnt = sum(
            1 for i in range(self._list.count())
            if self._list.item(i).checkState() == Qt.CheckState.Checked
        )
        self._btn_ok.setText(f"Aplicar selección ({cnt})")
        self._btn_ok.setEnabled(cnt > 0)

    def _confirmar(self) -> None:
        self._selected = [
            self._list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._list.count())
            if self._list.item(i).checkState() == Qt.CheckState.Checked
        ]
        self.accept()

    def selected_equipos(self) -> list[dict]:
        return list(self._selected)


class EquipoCard(QFrame):
    """
    Tarjeta colapsable con 6 campos opcionales para pre-llenar los datos
    del instrumento antes de imprimir el formato.
    Todos los campos son opcionales: si se dejan en blanco, el técnico
    los llena en campo.
    """
    def __init__(self, index: int, parent=None, tipos_inst: list = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._index = index
        self._expanded = True
        self._catalog = []
        self._tipos_inst = list(tipos_inst) if tipos_inst else []
        self._build()

    def set_instrument_catalog(self, catalog: list[dict]) -> None:
        """Configura el catálogo de instrumentos sugeridos del cliente/sucursal y actualiza QCompleter en Marca, Modelo, Serie, ID y Ubicación."""
        self._catalog = list(catalog or [])

        def _fmt_entry(item: dict, primary_val: str) -> str:
            partes = [primary_val]
            for lbl, key in (("Marca", "marca"), ("Mod", "modelo"), ("SN", "numero_serie"), ("ID", "id_indicador"), ("Ubic", "ubicacion")):
                v = str(item.get(key) or "").strip()
                if v and v != primary_val and v.lower() not in ("none", "null", "sin id", "sin modelo", "sin serie", "n/a", "na"):
                    partes.append(f"{lbl}: {v}")
            return "  ·  ".join(partes)

        self._lookup_map: dict[str, dict] = {}
        ids_display: list[str] = []
        series_display: list[str] = []
        ubicaciones_set: set[str] = set()

        for item in self._catalog:
            id_v = str(item.get("id_indicador") or "").strip()
            ns_v = str(item.get("numero_serie") or "").strip()
            ub_v = str(item.get("ubicacion") or "").strip()
            if id_v and id_v.lower() not in ("none", "null", "sin id", "n/a", "na"):
                disp = _fmt_entry(item, id_v)
                self._lookup_map[disp] = item
                self._lookup_map.setdefault(id_v, item)
                if disp not in ids_display:
                    ids_display.append(disp)
            if ns_v and ns_v.lower() not in ("none", "null", "sin serie", "n/a", "na"):
                disp = _fmt_entry(item, ns_v)
                self._lookup_map[disp] = item
                self._lookup_map.setdefault(ns_v, item)
                if disp not in series_display:
                    series_display.append(disp)
            if ub_v and ub_v.lower() not in ("none", "null", "n/a", "na"):
                ubicaciones_set.add(ub_v)

        def _attach_completer(line_edit: QLineEdit, options: list[str], field_name: str):
            if not options:
                line_edit.setCompleter(None)
                return
            comp = QCompleter(options, self)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            comp.activated.connect(lambda text, fn=field_name: self._on_completer_activated(text, fn))
            line_edit.setCompleter(comp)

        _attach_completer(self._inp_id, ids_display, "id_indicador")
        _attach_completer(self._inp_ns, series_display, "numero_serie")
        _attach_completer(self._inp_ubicacion, sorted(ubicaciones_set), "ubicacion")

        # Enriquecer marcas y modelos con los del historial del cliente/sucursal
        extra_mm = [
            (str(it.get("marca") or "").strip(), str(it.get("modelo") or "").strip())
            for it in self._catalog
            if it.get("marca") or it.get("modelo")
        ]
        base_mm = getattr(self, "_mm_list", [])
        merged_mm = list(dict.fromkeys(list(extra_mm) + list(base_mm)))
        if merged_mm:
            self.set_marcas_modelos(merged_mm)

        # Poblar combo buscable rápido "Elegir báscula registrada..."
        if hasattr(self, "_cmb_equipo_reg"):
            self._cmb_equipo_reg.blockSignals(True)
            self._cmb_equipo_reg.clear()
            self._cmb_equipo_reg.addItem("Elegir báscula registrada...", None)
            reg_labels: list[str] = []
            for item in self._catalog:
                lbl = _SelectorBasculasDialog._fmt_label(item)
                self._cmb_equipo_reg.addItem(lbl, item)
                reg_labels.append(lbl)
            self._cmb_equipo_reg.setCurrentIndex(0)
            self._cmb_equipo_reg.blockSignals(False)
            if reg_labels:
                comp_reg = QCompleter(reg_labels, self)
                comp_reg.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
                comp_reg.setFilterMode(Qt.MatchFlag.MatchContains)
                comp_reg.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
                self._cmb_equipo_reg.setCompleter(comp_reg)
            else:
                self._cmb_equipo_reg.setCompleter(None)

    def set_marcas_modelos(self, mm_list: list) -> None:
        """Configura el catálogo de marcas y modelos y autocompletado en cascada."""
        self._mm_list = list(mm_list) if mm_list else []
        marcas = sorted({m for m, mod in self._mm_list if m})

        if marcas:
            completer_marca = QCompleter(marcas, self)
            completer_marca.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer_marca.setFilterMode(Qt.MatchFlag.MatchContains)
            completer_marca.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            self._inp_marca.setCompleter(completer_marca)

        # Conectar cambio de texto en Marca para filtrar Modelos en cascada
        try:
            self._inp_marca.textChanged.disconnect(self._on_marca_text_changed)
        except Exception:
            pass
        self._inp_marca.textChanged.connect(self._on_marca_text_changed)

        self._actualizar_completer_modelo(self._inp_marca.text())

    def _on_marca_text_changed(self, text: str) -> None:
        self._actualizar_completer_modelo(text)

    def _actualizar_completer_modelo(self, marca_text: str) -> None:
        m = (marca_text or "").strip().lower()
        mm = getattr(self, '_mm_list', [])
        if m:
            modelos = sorted({mod for marca, mod in mm if mod and marca.lower() == m})
            if not modelos:
                modelos = sorted({mod for marca, mod in mm if mod and m in marca.lower()})
        else:
            modelos = sorted({mod for marca, mod in mm if mod})

        if modelos:
            completer_modelo = QCompleter(modelos, self)
            completer_modelo.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer_modelo.setFilterMode(Qt.MatchFlag.MatchContains)
            completer_modelo.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            self._inp_modelo.setCompleter(completer_modelo)

    def apply_equipo_data(self, matched: dict) -> None:
        """Autorrellena los campos de la tarjeta desde un dict de báscula registrada."""
        if not isinstance(matched, dict):
            return
        from services.metrology import formatear_division_minima
        if matched.get("marca"):
            self._inp_marca.setText(str(matched["marca"]))
        if matched.get("modelo"):
            self._inp_modelo.setText(str(matched["modelo"]))
        if matched.get("numero_serie"):
            self._inp_ns.setText(str(matched["numero_serie"]))
        id_v = matched.get("id_indicador") or matched.get("id_equipo")
        if id_v:
            self._inp_id.setText(str(id_v))
        cap_v = matched.get("capacidad_max")
        if cap_v:
            self._inp_alcance.setText(str(cap_v))
        div_v = matched.get("division_min")
        if div_v:
            self._inp_division.setText(formatear_division_minima(div_v))
        if matched.get("ubicacion"):
            self._inp_ubicacion.setText(str(matched["ubicacion"]))
        if matched.get("tipo_instrumento"):
            _ti_m = str(matched["tipo_instrumento"]).strip()
            cmb = getattr(self, '_cmb_tipo_inst', None) or getattr(self, '_cmb_tipo', None)
            if cmb:
                idx = -1
                for i_c in range(cmb.count()):
                    if str(cmb.itemData(i_c) or "") == "__OTRO__":
                        continue
                    txt_c = cmb.itemText(i_c).strip().lower()
                    if txt_c == _ti_m.lower() or _ti_m.lower() in txt_c:
                        idx = i_c
                        break
                if idx >= 0:
                    cmb.setCurrentIndex(idx)
                else:
                    idx_otro = cmb.findData("__OTRO__")
                    if idx_otro >= 0:
                        cmb.setCurrentIndex(idx_otro)
                    if hasattr(self, "_inp_tipo_inst_otro"):
                        self._inp_tipo_inst_otro.setText(_ti_m)
        if matched.get("aplica_excentricidad") is not None and hasattr(self, "_cmb_aplica_exc"):
            self._cmb_aplica_exc.setCurrentText("SÍ" if matched["aplica_excentricidad"] else "NO")
        if hasattr(self, "_cmb_no"):
            _ico_m = str(matched.get("excentricidad_icono") or "").strip().upper()
            _mot_m = str(matched.get("motivo_no_excentricidad") or "").strip()
            if _ico_m == "OTRO" or _mot_m.lower() in ("otro", "otro (especificar)"):
                self._cmb_no.setCurrentText("Otro")
                if hasattr(self, "_inp_exc_otro"):
                    self._inp_exc_otro.setText(
                        str(matched.get("excentricidad_otro_especificacion") or matched.get("tipo_instrumento") or "")
                    )
            elif _mot_m:
                idx_m = self._cmb_no.findText(_mot_m, Qt.MatchFlag.MatchContains)
                if idx_m >= 0:
                    self._cmb_no.setCurrentIndex(idx_m)
        if matched.get("aplica_cargas_sustitucion") is not None and hasattr(self, "_cmb_usa_enlaces"):
            self._cmb_usa_enlaces.setCurrentText("SÍ" if matched["aplica_cargas_sustitucion"] else "NO")
        if getattr(self, "_w_intervalos", None) is not None:
            self._w_intervalos.set_base_specs(
                self._inp_alcance.text().strip(),
                self._inp_division.text().strip(),
            )
            self._w_intervalos.set_data(
                bool(matched.get("es_multi_intervalo")),
                matched.get("intervalos") or matched.get("intervalos_json"),
            )

    def _on_equipo_reg_selected(self, idx: int) -> None:
        if not hasattr(self, "_cmb_equipo_reg") or idx <= 0:
            return
        data = self._cmb_equipo_reg.itemData(idx)
        if isinstance(data, dict):
            self.apply_equipo_data(data)

    def _on_completer_activated(self, text: str, field_name: str) -> None:
        """Al seleccionar un item del completer, rellena TODOS los campos conocidos del equipo."""
        lookup = getattr(self, "_lookup_map", {})
        matched = lookup.get(text)
        if not matched:
            raw_key = text.split("  ·  ")[0].strip()
            matched = lookup.get(raw_key)
        if not matched:
            for item in self._catalog:
                if str(item.get(field_name, "")) == text:
                    matched = item
                    break
        if not matched:
            return

        if field_name == "ubicacion" and matched.get("ubicacion"):
            self._inp_ubicacion.setText(str(matched["ubicacion"]))
            return

        self.apply_equipo_data(matched)

    def _build(self) -> None:
        card_id = f"equipo_card_{self._index}"
        self.setObjectName(card_id)
        self.setProperty("equipoCard", True)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        # ── Cabecera de la tarjeta ─────────────────────────────────────
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)

        badge = QLabel(str(self._index))
        badge.setFixedSize(22, 22)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setProperty("role", "equipoBadge")
        header.addWidget(badge)

        lbl = QLabel(f"Instrumento {self._index}  ·  (datos opcionales)")
        lbl.setProperty("role", "subSectionTitle")
        header.addWidget(lbl, stretch=1)

        self._cmb_equipo_reg = QComboBox()
        self._cmb_equipo_reg.setMinimumWidth(250)
        self._cmb_equipo_reg.setFixedHeight(30)
        self._cmb_equipo_reg.setEditable(True)
        self._cmb_equipo_reg.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._cmb_equipo_reg.addItem("Elegir báscula registrada...", None)
        self._cmb_equipo_reg.currentIndexChanged.connect(self._on_equipo_reg_selected)
        header.addWidget(self._cmb_equipo_reg)

        self._btn_toggle = QPushButton("−")
        self._btn_toggle.setFixedSize(24, 24)
        self._btn_toggle.setProperty("variant", "ghost")
        self._btn_toggle.clicked.connect(self._toggle)
        header.addWidget(self._btn_toggle)
        root.addLayout(header)

        # ── Campos editables ───────────────────────────────────────────
        self._fields_widget = QWidget()
        self._fields_widget.setStyleSheet("background: transparent;")
        fields_lay = QVBoxLayout(self._fields_widget)
        fields_lay.setContentsMargins(0, 4, 0, 0)
        fields_lay.setSpacing(10)

        # Fila 1: Marca / Modelo / N° de Serie / ID
        row1 = QHBoxLayout()
        row1.setSpacing(12)
        self._inp_marca    = self._make_input("Marca (ej: METTLER TOLEDO)",    row1, "Marca")
        self._inp_modelo   = self._make_input("Modelo (ej: IND560)",           row1, "Modelo")
        self._inp_ns       = self._make_input("N° de Serie (ej: B215004321)",  row1, "N° de Serie")
        self._inp_id       = self._make_input("ID Indicador / Equipo (ej: Trailer A)", row1, "ID Indicador / Equipo")
        fields_lay.addLayout(row1)

        # Fila 2: Capacidad Máxima / División Mínima / DVE (solo inspección) / Ubicación
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self._inp_alcance   = self._make_input("Capacidad Máxima (ej: 500 kg)",   row2, "Capacidad Máx.")
        self._inp_division  = self._make_input("División Mínima (ej: 50 g)",      row2, "División Mín.")

        # DVE: contenedor oculto por defecto; se muestra solo si el servicio contiene 'inspección'
        self._wgt_dve = QWidget()
        self._wgt_dve.setStyleSheet("background: transparent;")
        _dve_col = QVBoxLayout(self._wgt_dve)
        _dve_col.setContentsMargins(0, 0, 0, 0)
        _dve_col.setSpacing(4)
        _lbl_dve = QLabel("DVE")
        _lbl_dve.setProperty("role", "fieldLabel")
        _dve_col.addWidget(_lbl_dve)
        self._inp_dve = QLineEdit()
        self._inp_dve.setPlaceholderText("DVE (ej: 10 kg)")
        self._inp_dve.setFixedHeight(38)
        _dve_col.addWidget(self._inp_dve)
        self._wgt_dve.setVisible(False)   # oculto hasta que el servicio incluya inspección
        row2.addWidget(self._wgt_dve, stretch=1)

        self._inp_ubicacion = self._make_input("Ubicación (ej: Planta Norte)",     row2, "Ubicación")
        fields_lay.addLayout(row2)

        if _HAS_INTERVALOS_W and IntervalosBasculaWidget is not None:
            self._w_intervalos = IntervalosBasculaWidget(compact=True)
            self._w_intervalos.changed.connect(self._on_intervalos_changed)
            self._inp_alcance.textChanged.connect(self._on_base_specs_edited_card)
            self._inp_division.textChanged.connect(self._on_base_specs_edited_card)
            fields_lay.addWidget(self._w_intervalos)
        else:
            self._w_intervalos = None

        # ── Fila Extra OSOB: Orden de Servicio vinculada ──
        self._wgt_osob_extra = QWidget()
        self._wgt_osob_extra.setStyleSheet("background: transparent;")
        _osob_lay = QHBoxLayout(self._wgt_osob_extra)
        _osob_lay.setContentsMargins(0, 0, 0, 0)
        _osob_lay.setSpacing(12)
        self._inp_os_vinculada = self._make_input(
            "Orden de Servicio vinculada (ej: OS-26-700, opcional)", _osob_lay, "Orden de Servicio"
        )
        self._wgt_osob_extra.setVisible(False)
        fields_lay.addWidget(self._wgt_osob_extra)

        # ── Fila Extra OSOCC: Sensibilidad, Resistencia Nominal, Ref./Orden y Cables ──
        self._wgt_osocc_extra = QWidget()
        self._wgt_osocc_extra.setStyleSheet("background: transparent;")
        _osocc_vlay = QVBoxLayout(self._wgt_osocc_extra)
        _osocc_vlay.setContentsMargins(0, 0, 0, 0)
        _osocc_vlay.setSpacing(8)
        _osocc_row1 = QHBoxLayout()
        _osocc_row1.setContentsMargins(0, 0, 0, 0)
        _osocc_row1.setSpacing(12)
        self._inp_sensibilidad = self._make_input(
            "Sensibilidad (ej: 2.0 mV/V, 3.0 mV/V)", _osocc_row1, "Sensibilidad Nominal (mV/V)"
        )
        self._inp_res_nominal = self._make_input(
            "Resistencia Entrada / Salida (ej: 350 Ω / 700 Ω / 1000 Ω)", _osocc_row1, "Resistencia Nominal (Ohms)"
        )
        self._inp_ref_orden = self._make_input(
            "Ref. / Orden (opcional)", _osocc_row1, "Ref. / Orden"
        )
        _osocc_vlay.addLayout(_osocc_row1)

        _osocc_row2 = QHBoxLayout()
        _osocc_row2.setContentsMargins(0, 0, 0, 0)
        _osocc_row2.setSpacing(8)
        self._inp_cable_exc_pos = self._make_input("Rojo", _osocc_row2, "Cable Exc+")
        self._inp_cable_exc_pos.setText("Rojo")
        self._inp_cable_exc_neg = self._make_input("Negro", _osocc_row2, "Cable Exc-")
        self._inp_cable_exc_neg.setText("Negro")
        self._inp_cable_sig_pos = self._make_input("Verde", _osocc_row2, "Cable Sig+")
        self._inp_cable_sig_pos.setText("Verde")
        self._inp_cable_sig_neg = self._make_input("Blanco", _osocc_row2, "Cable Sig-")
        self._inp_cable_sig_neg.setText("Blanco")
        self._inp_cable_blindaje = self._make_input("Malla", _osocc_row2, "Blindaje")
        self._inp_cable_blindaje.setText("Malla")
        self._inp_cable_sense = self._make_input("Si/No", _osocc_row2, "Sense")
        self._inp_cable_sense.setText("Si/No")
        _osocc_vlay.addLayout(_osocc_row2)

        self._wgt_osocc_extra.setVisible(False)
        fields_lay.addWidget(self._wgt_osocc_extra)

        # ── Fila 3: Capacidad / División / DVE / Puntos de Apoyo ──────────────
        self._wgt_hologramas = QWidget()
        self._wgt_hologramas.setStyleSheet("background: transparent;")
        _holo_lay = QHBoxLayout(self._wgt_hologramas)
        _holo_lay.setContentsMargins(0, 0, 0, 0)
        _holo_lay.setSpacing(12)
        self._inp_holograma_ant = self._make_input(
            "Folio del holograma anterior (opcional)", _holo_lay, "Holograma Anterior"
        )
        self._inp_holograma_act = self._make_input(
            "Folio del holograma actualizado (opcional)", _holo_lay, "Holograma Actualizado"
        )
        self._wgt_hologramas.setVisible(False)   # oculto por defecto; se activa si servicio tiene inspección
        fields_lay.addWidget(self._wgt_hologramas)

        # ── Fila 2: Tipo de Instrumento y Calibración ──────────────────────────────
        self._fields_row2 = QWidget()
        self._fields_row2.setStyleSheet("background: transparent;")
        row2 = QHBoxLayout(self._fields_row2)
        row2.setContentsMargins(0,0,0,0)
        row2.setSpacing(12)

        _col_tipo = QVBoxLayout(); _col_tipo.setSpacing(4)
        _lbl_tipo = QLabel("Tipo de Instrumento")
        _lbl_tipo.setProperty("role", "fieldLabel")
        _col_tipo.addWidget(_lbl_tipo)
        self._cmb_tipo_inst = QComboBox()
        self._cmb_tipo_inst.setFixedHeight(38)
        if hasattr(self, '_tipos_inst') and self._tipos_inst:
            self.set_tipos_instrumento(self._tipos_inst)
        self._cmb_tipo_inst.currentIndexChanged.connect(self._on_tipo_inst_changed)
        _col_tipo.addWidget(self._cmb_tipo_inst)
        self._inp_tipo_inst_otro = QLineEdit()
        self._inp_tipo_inst_otro.setPlaceholderText("Especificar tipo de instrumento (ej. Termobalanza) *")
        self._inp_tipo_inst_otro.setFixedHeight(34)
        self._inp_tipo_inst_otro.setVisible(False)
        self._inp_tipo_inst_otro.textChanged.connect(self._on_tipo_inst_otro_changed)
        _col_tipo.addWidget(self._inp_tipo_inst_otro)
        row2.addLayout(_col_tipo, stretch=2)

        # ── Contenedor unificado para Inicial + CCA (ocultar juntos según tipo de servicio) ──
        self._widget_calibracion = QWidget()
        self._widget_calibracion.setStyleSheet("background: transparent;")
        _calib_lay = QHBoxLayout(self._widget_calibracion)
        _calib_lay.setContentsMargins(0, 0, 0, 0)
        _calib_lay.setSpacing(12)

        _col_ini = QVBoxLayout(); _col_ini.setSpacing(4)
        self._lbl_ini = QLabel("Inicial Calibrador")
        self._lbl_ini.setProperty("role", "fieldLabel")
        _col_ini.addWidget(self._lbl_ini)
        self._cmb_inicial = QComboBox()
        self._cmb_inicial.addItems(["Ninguna", "J", "I", "A"])
        self._cmb_inicial.setFixedHeight(38)
        _col_ini.addWidget(self._cmb_inicial)
        _calib_lay.addLayout(_col_ini, stretch=1)

        _col_cca = QVBoxLayout(); _col_cca.setSpacing(4)
        self._lbl_cca = QLabel("Número CCA (Opcional)")
        self._lbl_cca.setProperty("role", "fieldLabel")
        _col_cca.addWidget(self._lbl_cca)
        import datetime
        _anio = str(datetime.datetime.now().year)[-2:]
        self._inp_cca = QLineEdit()
        self._inp_cca.setPlaceholderText(f"CCA.{_anio}.XXXX")
        self._inp_cca.setFixedHeight(38)
        _col_cca.addWidget(self._inp_cca)
        _calib_lay.addLayout(_col_cca, stretch=2)

        row2.addWidget(self._widget_calibracion, stretch=3)

        # ── Número DVE regulatorio independiente (visible EXCLUSIVAMENTE cuando el servicio incluye Inspección/Verificación/DVE) ──
        self._widget_numero_dve = QWidget()
        self._widget_numero_dve.setStyleSheet("background: transparent;")
        _dve_num_lay = QVBoxLayout(self._widget_numero_dve)
        _dve_num_lay.setContentsMargins(0, 0, 0, 0)
        _dve_num_lay.setSpacing(4)
        self._lbl_numero_dve = QLabel("Número DVE (Opcional)")
        self._lbl_numero_dve.setProperty("role", "fieldLabel")
        _dve_num_lay.addWidget(self._lbl_numero_dve)
        self._inp_numero_dve = QLineEdit()
        self._inp_numero_dve.setPlaceholderText(f"DVE.{_anio}.XXXX")
        self._inp_numero_dve.setFixedHeight(38)
        _dve_num_lay.addWidget(self._inp_numero_dve)
        self._widget_numero_dve.setVisible(False)
        row2.addWidget(self._widget_numero_dve, stretch=2)

        fields_lay.addWidget(self._fields_row2)

        # Fila 3: Excentricidad + Puntos de Exactitud
        self._fields_row3 = QWidget()
        self._fields_row3.setStyleSheet("background: transparent;")
        row3 = QHBoxLayout(self._fields_row3)
        row3.setContentsMargins(0,0,0,0)
        row3.setSpacing(12)

        _col_aplica = QVBoxLayout(); _col_aplica.setSpacing(4)
        _lbl_ap = QLabel("¿Aplica Excentricidad?")
        _lbl_ap.setProperty("role", "fieldLabel")
        _col_aplica.addWidget(_lbl_ap)
        self._cmb_aplica_exc = QComboBox()
        self._cmb_aplica_exc.addItems(["SÍ", "NO"])
        self._cmb_aplica_exc.setFixedHeight(38)
        self._cmb_aplica_exc.currentIndexChanged.connect(self._on_aplica_exc_changed)
        _col_aplica.addWidget(self._cmb_aplica_exc)
        row3.addLayout(_col_aplica, stretch=1)

        # Filas / Puntos de Excentricidad (visible solo cuando aplica = SÍ)
        self._wgt_filas_exc = QWidget()
        self._wgt_filas_exc.setStyleSheet("background: transparent;")
        _col_filas_exc = QVBoxLayout(self._wgt_filas_exc)
        _col_filas_exc.setContentsMargins(0, 0, 0, 0)
        _col_filas_exc.setSpacing(4)
        _lbl_filas_exc = QLabel("Puntos / Filas Exc.")
        _lbl_filas_exc.setProperty("role", "fieldLabel")
        _col_filas_exc.addWidget(_lbl_filas_exc)
        self._spin_filas_exc = QSpinBox()
        self._spin_filas_exc.setRange(1, 10)
        self._spin_filas_exc.setValue(5)
        self._spin_filas_exc.setSuffix(" pos")
        self._spin_filas_exc.setFixedHeight(38)
        self._spin_filas_exc.setMinimumWidth(118)
        self._spin_filas_exc.setToolTip(
            "Número de posiciones de excentricidad (renglones en la tabla del PDF).\n"
            "Por defecto: 5.  Cambia según el tipo de instrumento."
        )
        _col_filas_exc.addWidget(self._spin_filas_exc)
        row3.addWidget(self._wgt_filas_exc)

        # Puntos de Exactitud: selector compacto por instrumento
        _col_pts = QVBoxLayout(); _col_pts.setSpacing(4)
        _lbl_pts = QLabel("Pts. Exactitud")
        _lbl_pts.setProperty("role", "fieldLabel")
        _col_pts.addWidget(_lbl_pts)
        self._spin_pts_exact = QSpinBox()
        self._spin_pts_exact.setRange(1, 15)
        self._spin_pts_exact.setValue(5)   # mismo default que el global
        self._spin_pts_exact.setSuffix(" pts")
        self._spin_pts_exact.setFixedHeight(38)
        self._spin_pts_exact.setMinimumWidth(116)
        self._spin_pts_exact.setToolTip(
            "Número de puntos de exactitud para este instrumento.\n"
            "Sobreescribe el valor global del Paso 3."
        )
        _col_pts.addWidget(self._spin_pts_exact)
        row3.addLayout(_col_pts)

        self._wgt_geo = QWidget()
        self._wgt_geo.setStyleSheet("background: transparent;")
        _lay_geo = QHBoxLayout(self._wgt_geo)
        _lay_geo.setContentsMargins(0,0,0,0)
        _lay_geo.setSpacing(12)
        _col_geo = QVBoxLayout(); _col_geo.setSpacing(4)
        _lbl_geo = QLabel("Geometría / Puntos")
        _lbl_geo.setProperty("role", "fieldLabel")
        _col_geo.addWidget(_lbl_geo)
        self._cmb_geo = QComboBox()
        self._cmb_geo.addItems(["Libre", "Plataforma Cuadrada", "Plataforma Circular", "Camionera"])
        self._cmb_geo.setFixedHeight(38)
        _col_geo.addWidget(self._cmb_geo)
        _lay_geo.addLayout(_col_geo, stretch=2)

        self._wgt_secciones = QWidget()
        self._wgt_secciones.setStyleSheet("background: transparent;")
        _col_sec = QVBoxLayout(self._wgt_secciones)
        _col_sec.setContentsMargins(0,0,0,0)
        _col_sec.setSpacing(4)
        _lbl_sec = QLabel("Secciones")
        _lbl_sec.setProperty("role", "fieldLabel")
        _col_sec.addWidget(_lbl_sec)
        self._spin_sec = QSpinBox()
        self._spin_sec.setRange(2,8)
        self._spin_sec.setValue(4)
        self._spin_sec.setFixedHeight(38)
        self._spin_sec.setMinimumWidth(116)
        _col_sec.addWidget(self._spin_sec)
        _lay_geo.addWidget(self._wgt_secciones, stretch=1)
        row3.addWidget(self._wgt_geo, stretch=2)
        
        self._cmb_geo.currentIndexChanged.connect(self._actualizar_visibilidad_secciones)

        self._wgt_no = QWidget()
        self._wgt_no.setStyleSheet("background: transparent;")
        _lay_no = QHBoxLayout(self._wgt_no)
        _lay_no.setContentsMargins(0,0,0,0)
        _lay_no.setSpacing(12)
        _col_no = QVBoxLayout(); _col_no.setSpacing(4)
        _lbl_no = QLabel("Motivo No Aplica")
        _lbl_no.setProperty("role", "fieldLabel")
        _col_no.addWidget(_lbl_no)
        self._cmb_no = QComboBox()
        self._cmb_no.addItems([
            "Grúa",
            "Patín",
            "Tanque",
            "Tolva",
            "Silo",
            "Otro",
        ])
        self._cmb_no.setFixedHeight(38)
        self._cmb_no.currentIndexChanged.connect(self._on_motivo_no_changed)
        _col_no.addWidget(self._cmb_no)

        self._wgt_exc_otro = QWidget()
        self._wgt_exc_otro.setStyleSheet("background: transparent;")
        _lay_exc_otro = QVBoxLayout(self._wgt_exc_otro)
        _lay_exc_otro.setContentsMargins(0, 4, 0, 0)
        _lay_exc_otro.setSpacing(3)
        self._inp_exc_otro = QLineEdit()
        self._inp_exc_otro.setPlaceholderText("Especificar instrumento / motivo (sin ícono) *")
        self._inp_exc_otro.setFixedHeight(34)
        _lbl_exc_otro_nota = QLabel(
            "PDF sin ícono: Instrumento no apto para realizar prueba de excentricidad debido a su figura geométrica."
        )
        _lbl_exc_otro_nota.setProperty("role", "hint")
        _lbl_exc_otro_nota.setWordWrap(True)
        _lay_exc_otro.addWidget(self._inp_exc_otro)
        _lay_exc_otro.addWidget(_lbl_exc_otro_nota)
        self._wgt_exc_otro.setVisible(False)
        _col_no.addWidget(self._wgt_exc_otro)

        _lay_no.addLayout(_col_no)
        self._wgt_no.setVisible(False)
        row3.addWidget(self._wgt_no, stretch=2)

        fields_lay.addWidget(self._fields_row3)
        self._on_aplica_exc_changed()

        # ── Bloque 4: Calibración por Enlace de Sustitución (solo Tanque) ──────
        # Aparece cuando tipo instrumento = Tanque   O   motivo-no-aplica = Tanque.
        # ────────────────────────────────────────────────────────────
        self._wgt_enlaces = QFrame()
        self._wgt_enlaces.setObjectName("wgt_enlaces_sustitucion")
        self._wgt_enlaces.setProperty("subCard", True)
        _enl_root = QVBoxLayout(self._wgt_enlaces)
        _enl_root.setContentsMargins(14, 10, 14, 10)
        _enl_root.setSpacing(8)

        # —— Título del bloque ——————————————————————————————————
        _enl_hdr_row = QHBoxLayout()
        _enl_hdr_row.setSpacing(8)
        _lbl_enl_title = QLabel("Calibración por Enlaces de Sustitución  —  NOM-010-SCFI / OIML R 76")
        _lbl_enl_title.setProperty("role", "subSectionTitle")
        _enl_hdr_row.addWidget(_lbl_enl_title, stretch=1)
        _enl_root.addLayout(_enl_hdr_row)

        # —— Controles de enlaces —————————————————————————————
        _enl_controls_row = QHBoxLayout()
        _enl_controls_row.setSpacing(20)

        # Combo: ¿Aplica Enlaces de Sustitución?
        _col_usa_enl = QVBoxLayout(); _col_usa_enl.setSpacing(4)
        _lbl_usa_enl = QLabel("¿Aplica Enlaces de Sustitución?")
        _lbl_usa_enl.setProperty("role", "fieldLabel")
        _col_usa_enl.addWidget(_lbl_usa_enl)
        self._cmb_usa_enlaces = QComboBox()
        self._cmb_usa_enlaces.addItems(["NO", "SÍ"])
        self._cmb_usa_enlaces.setCurrentText("SÍ")
        self._cmb_usa_enlaces.setFixedHeight(38)
        self._cmb_usa_enlaces.setMinimumWidth(120)
        self._cmb_usa_enlaces.currentIndexChanged.connect(self._on_usa_enlaces_changed)
        _col_usa_enl.addWidget(self._cmb_usa_enlaces)
        _enl_controls_row.addLayout(_col_usa_enl)

        # Spinbox: ¿Cuántos Enlaces son? (solo visible si SÍ)
        _col_n_enl = QVBoxLayout(); _col_n_enl.setSpacing(4)
        _lbl_n_enl = QLabel("¿Cuántos Enlaces son?")
        _lbl_n_enl.setProperty("role", "fieldLabel")
        _col_n_enl.addWidget(_lbl_n_enl)
        self._spin_enlaces = QSpinBox()
        self._spin_enlaces.setRange(1, 20)
        self._spin_enlaces.setValue(8)
        self._spin_enlaces.setSuffix("  enlaces")
        self._spin_enlaces.setFixedHeight(38)
        self._spin_enlaces.setMinimumWidth(148)
        _col_n_enl.addWidget(self._spin_enlaces)
        self._wgt_spin_enlaces = QWidget()   # contenedor para mostrar/ocultar
        self._wgt_spin_enlaces.setStyleSheet("background: transparent;")
        _sp_wrap = QHBoxLayout(self._wgt_spin_enlaces)
        _sp_wrap.setContentsMargins(0, 0, 0, 0)
        _sp_wrap.addLayout(_col_n_enl)
        _enl_controls_row.addWidget(self._wgt_spin_enlaces)

        # Nota informativa
        _lbl_enl_nota = QLabel(
            "La carga de pesas patrón la determina el técnico en campo — no se fija aquí."
        )
        _lbl_enl_nota.setProperty("role", "hint")
        _lbl_enl_nota.setWordWrap(True)
        _enl_controls_row.addWidget(_lbl_enl_nota, stretch=1)

        _enl_root.addLayout(_enl_controls_row)

        self._wgt_enlaces.setVisible(False)
        fields_lay.addWidget(self._wgt_enlaces)

        root.addWidget(self._fields_widget)

        # Aplicar reglas iniciales según tipo de instrumento seleccionado
        self._on_tipo_inst_changed()

        # ── Alias públicos para acceso externo seguro (compatibilidad con directiva) ──
        self.input_marca              = self._inp_marca
        self.input_modelo             = self._inp_modelo
        self.input_serie              = self._inp_ns
        self.input_id_equipo          = self._inp_id
        self.input_capacidad          = self._inp_alcance
        self.input_division           = self._inp_division
        self.input_ubicacion          = self._inp_ubicacion
        self.combo_tipo_instrumento   = self._cmb_tipo_inst
        self.combo_inicial            = self._cmb_inicial
        self.label_inicial            = self._lbl_ini
        self.label_cca                = self._lbl_cca
        self.widget_calibracion       = self._widget_calibracion
        self.input_cca                = self._inp_cca
        self.input_numero_dve         = self._inp_numero_dve
        self.combo_aplica_excentricidad = self._cmb_aplica_exc
        self.combo_geometria          = self._cmb_geo
        self.spin_secciones           = self._spin_sec
        # Alias para hologramas (acceso desde recolector de datos)
        self.input_holograma_ant      = self._inp_holograma_ant
        self.input_holograma_act      = self._inp_holograma_act
        # Alias para DVE
        self.input_dve                = self._inp_dve
        # Alias para Puntos de Exactitud por instrumento
        self.spin_puntos_exactitud    = self._spin_pts_exact
        # Alias para Puntos/Filas de Excentricidad (acceso externo)
        self.spin_filas_excentricidad = self._spin_filas_exc

    def set_puntos_exactitud(self, n: int) -> None:
        """Propaga el valor global de 'Puntos de Exactitud' a esta tarjeta.
        El usuario puede ajustarlo individualmente tras la propagación.
        """
        try:
            self._spin_pts_exact.setValue(int(n))
        except Exception:
            pass

    def _make_input(self, placeholder: str, layout: QHBoxLayout,
                    label_txt: str) -> QLineEdit:
        col = QVBoxLayout()
        col.setSpacing(4)
        lbl = QLabel(label_txt)
        lbl.setProperty("role", "fieldLabel")
        col.addWidget(lbl)
        inp = QLineEdit()
        inp.setPlaceholderText(placeholder)
        inp.setFixedHeight(38)
        col.addWidget(inp)
        layout.addLayout(col, stretch=1)
        return inp

    def _on_base_specs_edited_card(self, _text: str = "") -> None:
        if getattr(self, "_syncing_iv", False) or getattr(self, "_w_intervalos", None) is None:
            return
        self._w_intervalos.set_base_specs(
            self._inp_alcance.text().strip(),
            self._inp_division.text().strip(),
        )

    def _on_intervalos_changed(self) -> None:
        if getattr(self, "_w_intervalos", None) is None:
            return
        iv_data = self._w_intervalos.get_data()
        if iv_data.get("es_multi_intervalo") and iv_data.get("es_valido"):
            self._syncing_iv = True
            try:
                cap = iv_data.get("capacidad_max")
                div = iv_data.get("division_min")
                if cap is not None:
                    self._inp_alcance.setText(f"{cap:g} kg")
                if div is not None:
                    from services.metrology import formatear_division_minima
                    _dt = formatear_division_minima(div)
                    if _dt:
                        self._inp_division.setText(_dt)
            finally:
                self._syncing_iv = False


    def _on_aplica_exc_changed(self):
        aplica = self._cmb_aplica_exc.currentText() == "SÍ"
        self._wgt_geo.setVisible(aplica)
        self._wgt_no.setVisible(not aplica)
        # Mostrar / ocultar el spinbox de filas de excentricidad
        if hasattr(self, '_wgt_filas_exc'):
            self._wgt_filas_exc.setVisible(aplica)
        # Al cambiar excentricidad, re-evaluar visibilidad de enlaces y secciones
        self._actualizar_visibilidad_enlaces()
        self._actualizar_visibilidad_secciones()

    def set_tipos_instrumento(self, tipos: list) -> None:
        """Puebla dinámicamente el combo de tipos de instrumento desde PostgreSQL y añade 'Otro (Especificar)'."""
        if not hasattr(self, '_cmb_tipo_inst') or not tipos:
            return
        self._tipos_inst = list(tipos)
        curr_text = self._cmb_tipo_inst.currentText().strip()
        curr_data = self._cmb_tipo_inst.currentData()
        self._cmb_tipo_inst.blockSignals(True)
        self._cmb_tipo_inst.clear()

        has_otro = False
        for item in tipos:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                tid, tnom = item[0], item[1]
            elif isinstance(item, dict):
                tid, tnom = item.get("id"), item.get("nombre")
            else:
                tid, tnom = None, str(item)
            tnom_s = str(tnom or "").strip()
            if not tnom_s:
                continue
            if tnom_s.lower() in ("otro", "otro (especificar)"):
                has_otro = True
                self._cmb_tipo_inst.addItem("Otro (Especificar)", "__OTRO__")
            else:
                self._cmb_tipo_inst.addItem(tnom_s, int(tid) if tid is not None else None)
        if not has_otro:
            self._cmb_tipo_inst.addItem("Otro (Especificar)", "__OTRO__")

        # Restaurar selección previa por ID o texto, o por defecto a Báscula de plataforma
        idx = -1
        if curr_data == "__OTRO__":
            idx = self._cmb_tipo_inst.findData("__OTRO__")
        elif curr_data is not None:
            try:
                idx = self._cmb_tipo_inst.findData(int(curr_data))
            except Exception:
                idx = self._cmb_tipo_inst.findData(curr_data)
        if idx < 0 and curr_text:
            idx = self._cmb_tipo_inst.findText(curr_text, Qt.MatchFlag.MatchContains)
        if idx < 0:
            idx = self._cmb_tipo_inst.findText("plataforma", Qt.MatchFlag.MatchContains)
        if idx >= 0:
            self._cmb_tipo_inst.setCurrentIndex(idx)
        elif self._cmb_tipo_inst.count() > 0:
            self._cmb_tipo_inst.setCurrentIndex(0)

        self._cmb_tipo_inst.blockSignals(False)
        if hasattr(self, '_cmb_aplica_exc'):
            self._on_tipo_inst_changed()

    def _es_tipo_inst_otro(self) -> bool:
        if not hasattr(self, '_cmb_tipo_inst'):
            return False
        return (
            self._cmb_tipo_inst.currentData() == "__OTRO__"
            or self._cmb_tipo_inst.currentText().strip().lower() in ("otro", "otro (especificar)")
        )

    def _on_tipo_inst_otro_changed(self, text: str) -> None:
        if (
            hasattr(self, "_cmb_aplica_exc")
            and self._cmb_aplica_exc.currentText() == "NO"
            and hasattr(self, "_cmb_no")
            and "otro" in self._cmb_no.currentText().lower()
            and hasattr(self, "_inp_exc_otro")
            and not self._inp_exc_otro.text().strip()
        ):
            t_s = str(text or "").strip()
            if t_s:
                self._inp_exc_otro.setPlaceholderText(f"Ej. {t_s}")

    def _on_motivo_no_changed(self) -> None:
        """Reacciona al cambio del combo 'Motivo No Aplica' para detectar Tanque u Otro."""
        es_otro_mot = (
            hasattr(self, "_cmb_no")
            and "otro" in self._cmb_no.currentText().strip().lower()
        )
        if hasattr(self, "_wgt_exc_otro"):
            self._wgt_exc_otro.setVisible(es_otro_mot)
        if (
            es_otro_mot
            and hasattr(self, "_inp_exc_otro")
            and not self._inp_exc_otro.text().strip()
            and self._es_tipo_inst_otro()
            and hasattr(self, "_inp_tipo_inst_otro")
            and self._inp_tipo_inst_otro.text().strip()
        ):
            self._inp_exc_otro.setText(self._inp_tipo_inst_otro.text().strip())
        self._actualizar_visibilidad_enlaces()

    def _on_tipo_inst_changed(self) -> None:
        """
        Detecta el tipo de instrumento y ajusta automáticamente Excentricidad,
        Motivo No Aplica y Puntos de Apoyo por defecto.
        """
        if not hasattr(self, '_cmb_aplica_exc') or not hasattr(self, '_cmb_tipo_inst'):
            return
        es_otro_ti = self._es_tipo_inst_otro()
        if hasattr(self, '_inp_tipo_inst_otro'):
            self._inp_tipo_inst_otro.setVisible(es_otro_ti)
        tipo_txt = self._cmb_tipo_inst.currentText()
        t_low = tipo_txt.lower()
        es_silo = "silo" in t_low and "tanque" not in t_low
        es_tanque = "tanque" in t_low
        es_colgante = any(k in t_low for k in ["colgante", "grúa", "grua", "gancho"])
        es_patin = any(k in t_low for k in ["patín", "patin", "transpaleta"])
        es_tolva = "tolva" in t_low

        if es_tanque:
            self._cmb_aplica_exc.setCurrentText("NO")
            self._cmb_aplica_exc.setEnabled(False)
            try:
                self._cmb_no.setCurrentText("Tanque")
            except Exception:
                pass
        elif es_silo:
            self._cmb_aplica_exc.setEnabled(True)
            self._cmb_aplica_exc.setCurrentText("NO")
            try:
                self._cmb_no.setCurrentText("Silo")
            except Exception:
                pass
        elif es_colgante:
            self._cmb_aplica_exc.setEnabled(True)
            self._cmb_aplica_exc.setCurrentText("NO")
            try:
                self._cmb_no.setCurrentText("Grúa")
            except Exception:
                pass
        elif es_patin:
            self._cmb_aplica_exc.setEnabled(True)
            self._cmb_aplica_exc.setCurrentText("NO")
            try:
                self._cmb_no.setCurrentText("Patín")
            except Exception:
                pass
        elif es_tolva:
            self._cmb_aplica_exc.setEnabled(True)
            self._cmb_aplica_exc.setCurrentText("NO")
            try:
                self._cmb_no.setCurrentText("Tolva")
            except Exception:
                pass
        else:
            self._cmb_aplica_exc.setEnabled(True)
            self._cmb_aplica_exc.setCurrentText("SÍ")

        self._on_motivo_no_changed()

        # Regla metrológica de Puntos de Apoyo por default según Tipo de Instrumento
        if "plataforma" in t_low or "piso" in t_low:
            def_pa = "5"
        elif "camionera" in t_low or "puente" in t_low or "ferrocarril" in t_low or "ferrovi" in t_low:
            def_pa = "8"
        elif "tolva" in t_low:
            def_pa = "3"
        elif any(k in t_low for k in ["colgante", "grúa", "grua", "analítica", "analitica", "mostrador"]):
            def_pa = "1"
        elif "tanque" in t_low or "silo" in t_low:
            def_pa = "4"
        else:
            def_pa = "5"

        self._puntos_apoyo_default = int(def_pa)

        p = self.parent()
        while p is not None:
            if hasattr(p, 'sugerir_puntos_apoyo'):
                p.sugerir_puntos_apoyo(def_pa)
                break
            p = p.parent()

        self._on_aplica_exc_changed()
        self._actualizar_visibilidad_secciones()

    def _actualizar_visibilidad_secciones(self) -> None:
        """
        Decide si mostrar el bloque de Secciones.
        Se activa SOLO cuando el tipo de instrumento es Camionera O la geometría es Camionera,
        y siempre que Aplica Excentricidad = SÍ.
        """
        if not hasattr(self, '_wgt_secciones'):
            return
        tipo_txt = self._cmb_tipo_inst.currentText().lower() if hasattr(self, '_cmb_tipo_inst') else ""
        geo_txt = self._cmb_geo.currentText().lower() if hasattr(self, '_cmb_geo') else ""
        aplica_exc = self._cmb_aplica_exc.currentText() == "SÍ" if hasattr(self, '_cmb_aplica_exc') else False
        
        es_camionera = "camionera" in tipo_txt or "puente" in tipo_txt or "camionera" in geo_txt
        self._wgt_secciones.setVisible(es_camionera and aplica_exc)

    def _actualizar_visibilidad_enlaces(self) -> None:
        """
        Decide si mostrar el bloque de Calibración por Enlaces de Sustitución.
        Se activa cuando el tipo de instrumento O el motivo de no-excentricidad es 'Tanque'.
        Guard: si el widget aún no fue construido (llamada temprana del constructor), no hace nada.
        """
        if not hasattr(self, '_wgt_enlaces'):
            return   # el widget aún no existe; la llamada inicial de _on_tipo_inst_changed() lo cubrirá
        tipo_txt   = self._cmb_tipo_inst.currentText() if hasattr(self, '_cmb_tipo_inst') else ""
        motivo_txt = self._cmb_no.currentText()        if hasattr(self, '_cmb_no')        else ""
        es_tanque  = ("Tanque" in tipo_txt) or ("Tanque" in motivo_txt and
                      self._cmb_aplica_exc.currentText() == "NO")
        self._wgt_enlaces.setVisible(es_tanque)
        # Si se oculta, restablecer valores por defecto
        if not es_tanque:
            if hasattr(self, '_cmb_usa_enlaces'):
                self._cmb_usa_enlaces.setCurrentText("SÍ")


    def _on_usa_enlaces_changed(self) -> None:
        """Muestra / oculta el spinbox de N° de enlaces según el combo SÍ/NO."""
        usa = self._cmb_usa_enlaces.currentText() == "SÍ"
        self._wgt_spin_enlaces.setVisible(usa)

    def set_calibracion_visible(self, visible: bool) -> None:
        """
        Muestra u oculta los campos de Calibración (Inicial + Número CCA)
        según si el tipo de servicio activo requiere calibración.
        Cuando se ocultan, los valores se limpian para evitar contaminación en el PDF.
        """
        try:
            self._widget_calibracion.setVisible(visible)
            if not visible:
                # Limpiar valores para no contaminar el dict de datos
                if hasattr(self, '_cmb_inicial'):
                    self._cmb_inicial.setCurrentIndex(0)   # "Ninguna"
                if hasattr(self, '_inp_cca'):
                    self._inp_cca.clear()
        except Exception:
            pass

    def set_inspeccion_visible(self, visible: bool) -> None:
        """
        Muestra u oculta Hologramas (Anterior + Actualizado) y DVE (Div. Verificación + Número DVE)
        EXCLUSIVAMENTE cuando el tipo de servicio incluye inspección/verificación/DVE.
        Al ocultarse, limpia los valores para no contaminar BD, correos ni PDFs.
        """
        try:
            if hasattr(self, '_wgt_hologramas'):
                self._wgt_hologramas.setVisible(visible)
                if not visible:
                    if hasattr(self, '_inp_holograma_ant'):
                        self._inp_holograma_ant.clear()
                    if hasattr(self, '_inp_holograma_act'):
                        self._inp_holograma_act.clear()
        except Exception:
            pass
        self.set_dve_visible(visible)

    def set_dve_visible(self, visible: bool) -> None:
        """Muestra u oculta Div. Verificación DVE y Número DVE. Al ocultarlo limpia ambos."""
        try:
            if hasattr(self, '_wgt_dve'):
                self._wgt_dve.setVisible(visible)
                if not visible and hasattr(self, '_inp_dve'):
                    self._inp_dve.clear()
            if hasattr(self, '_widget_numero_dve'):
                self._widget_numero_dve.setVisible(visible)
                if not visible and hasattr(self, '_inp_numero_dve'):
                    self._inp_numero_dve.clear()
        except Exception:
            pass

    def set_osob_mode(self, is_osob: bool) -> None:
        """Adapta la tarjeta de instrumento para el formato OSOB (Sección 1)."""
        try:
            if hasattr(self, '_wgt_osob_extra'):
                self._wgt_osob_extra.setVisible(is_osob)
            if is_osob and hasattr(self, '_wgt_osocc_extra'):
                self._wgt_osocc_extra.setVisible(False)
            if hasattr(self, '_fields_row2'):
                self._fields_row2.setVisible(True)
            if hasattr(self, '_fields_row3'):
                self._fields_row3.setVisible(not is_osob)
            if is_osob:
                self.set_calibracion_visible(False)
                self.set_inspeccion_visible(False)
                if hasattr(self, '_wgt_enlaces'):
                    self._wgt_enlaces.setVisible(False)
        except Exception:
            pass

    def set_osocc_mode(self, is_osocc: bool) -> None:
        """Adapta la tarjeta de instrumento para el formato OSOCC (Sección 1 de Celda de Carga)."""
        try:
            if hasattr(self, '_wgt_osocc_extra'):
                self._wgt_osocc_extra.setVisible(is_osocc)
            if is_osocc and hasattr(self, '_wgt_osob_extra'):
                self._wgt_osob_extra.setVisible(False)
            if hasattr(self, '_fields_row2'):
                self._fields_row2.setVisible(not is_osocc)
            if hasattr(self, '_fields_row3'):
                self._fields_row3.setVisible(not is_osocc)
            if is_osocc:
                self.set_calibracion_visible(False)
                self.set_inspeccion_visible(False)
                if hasattr(self, '_wgt_enlaces'):
                    self._wgt_enlaces.setVisible(False)
        except Exception:
            pass

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        self._fields_widget.setVisible(self._expanded)
        self._btn_toggle.setText("−" if self._expanded else "+")

    def get_data(self) -> dict:
        """
        Retorna los datos del equipo de forma 100% blindada.
        Cada acceso a widget usa hasattr() para evitar AttributeError.
        Campos en blanco retornan cadena vacía (nunca None para str).
        """
        def _v(attr: str, default: str = "") -> str:
            """Extrae texto de un QLineEdit por nombre de atributo, con fallback."""
            try:
                widget = getattr(self, attr, None)
                if widget is not None and hasattr(widget, "text"):
                    return widget.text().strip()
            except Exception:
                pass
            return default

        def _cmb(attr: str, default: str = "") -> str:
            """Extrae currentText de un QComboBox por nombre de atributo, con fallback."""
            try:
                widget = getattr(self, attr, None)
                if widget is not None and hasattr(widget, "currentText"):
                    return widget.currentText().strip()
            except Exception:
                pass
            return default

        def _spin(attr: str, default: int = 4) -> int:
            """Extrae value de un QSpinBox por nombre de atributo, con fallback."""
            try:
                widget = getattr(self, attr, None)
                if widget is not None and hasattr(widget, "value"):
                    return widget.value()
            except Exception:
                pass
            return default

        # ── Inicial del calibrador ─────────────────────────────────────────────
        ini_raw = _cmb("_cmb_inicial", "Ninguna")
        ini = "" if ini_raw in ("Ninguna", "") else ini_raw

        # ── Aplica Excentricidad ───────────────────────────────────────────────
        aplica_txt = _cmb("_cmb_aplica_exc", "SÍ")
        aplica_exc = aplica_txt in ("SÍ", "SI", "Sí", "Yes", "yes", "true", "True")

        # ── Puntos / Filas de Excentricidad (spinbox dedicado) ────────────────
        puntos_exc = _spin("_spin_filas_exc", 5) if aplica_exc else getattr(self, "_puntos_apoyo_default", 1)

        # ── Geometría y Secciones ─────────────────────────────────────────────
        geo = None
        secciones = None
        tipo_no = None
        exc_icono = ""
        exc_otro_esp = ""

        es_otro_inst = self._es_tipo_inst_otro()
        tipo_inst_otro_val = _v("_inp_tipo_inst_otro") if es_otro_inst else ""
        tipo_inst_eff = (
            (tipo_inst_otro_val or "Báscula electrónica")
            if es_otro_inst
            else (_cmb("_cmb_tipo_inst", "Báscula de plataforma") or "Báscula de plataforma")
        )
        raw_ti_data = self._cmb_tipo_inst.currentData() if hasattr(self, '_cmb_tipo_inst') else None
        try:
            id_tipo_inst_eff = None if (es_otro_inst or raw_ti_data in (None, "", "__OTRO__")) else int(raw_ti_data)
        except Exception:
            id_tipo_inst_eff = None

        if aplica_exc:
            g = _cmb("_cmb_geo", "Libre")
            if "Cuadrada" in g or "cuadrada" in g:
                geo = "cuadrada"
            elif "Circular" in g or "circular" in g:
                geo = "circular"
            elif "Camionera" in g or "camionera" in g:
                geo = "camionera"
            else:
                geo = None   # Libre → sin dibujo específico
            secciones = _spin("_spin_sec", 4)
        else:
            # Inferir tipo_no_aplica_exc desde el combo o desde el tipo de instrumento
            no_txt = _cmb("_cmb_no", "")
            no_low = no_txt.lower()
            ti_low = tipo_inst_eff.lower()
            if "otro" in no_low:
                tipo_no = "otro"
                exc_icono = "OTRO"
                exc_otro_esp = _v("_inp_exc_otro") or tipo_inst_otro_val
            elif "silo" in no_low or ("silo" in ti_low and "tanque" not in ti_low and not no_low):
                tipo_no = "silo"
                exc_icono = "SILO"
            elif "tanque" in no_low or "tanque" in ti_low:
                tipo_no = "tanque"
                exc_icono = "TANQUE"
            elif "tolva" in no_low or "tolva" in ti_low:
                tipo_no = "tolva"
                exc_icono = "TOLVA"
            elif any(k in no_low or k in ti_low for k in ("gancho", "grúa", "grua", "colgante")):
                tipo_no = "grua"
                exc_icono = "GRUA"
            elif any(k in no_low or k in ti_low for k in ("patín", "patin", "transpaleta")):
                tipo_no = "patin"
                exc_icono = "PATIN"
            else:
                tipo_no = "otro"
                exc_icono = "OTRO"
                exc_otro_esp = _v("_inp_exc_otro") or no_txt or tipo_inst_otro_val

        es_enlace_val = (
            "Tanque" in _cmb("_cmb_tipo_inst", "")
            or ("Tanque" in _cmb("_cmb_no", "") and not aplica_exc)
        ) and _cmb("_cmb_usa_enlaces", "SÍ") == "SÍ"
        
        num_enlace_val = _spin("_spin_enlaces", 8) if es_enlace_val else None
        filas_exc_val = max(puntos_exc, secciones) if (aplica_exc and secciones) else puntos_exc
        pts_exact_val = self._spin_pts_exact.value()

        from services.metrology import formatear_division_minima, limpiar_numero_regulatorio
        _div_norm = formatear_division_minima(_v("_inp_division"))

        _permite_calibracion = not (
            hasattr(self, "_widget_calibracion") and self._widget_calibracion.isHidden()
        )
        _permite_inspeccion = not (
            hasattr(self, "_wgt_hologramas") and self._wgt_hologramas.isHidden()
        )

        ini = ini if _permite_calibracion else ""
        _cca_clean = limpiar_numero_regulatorio(_v("_inp_cca")) if _permite_calibracion else ""
        _dve_num_clean = limpiar_numero_regulatorio(_v("_inp_numero_dve")) if _permite_inspeccion else ""
        _dve_div_val = _v("_inp_dve") if _permite_inspeccion else ""
        _holo_ant_val = _v("_inp_holograma_ant") if _permite_inspeccion else ""
        _holo_act_val = _v("_inp_holograma_act") if _permite_inspeccion else ""

        return {
            # ── Folio Manual ───────────────────────────────────────────────────
            "folio_base":          _v("input_folio_inicial"),
            # ── Campos de equipo ───────────────────────────────────────────────
            "equipo_marca":        _v("_inp_marca")    or None,
            "equipo_modelo":       _v("_inp_modelo")   or None,
            "equipo_ns":           _v("_inp_ns")       or None,
            "equipo_id":           _v("_inp_id")       or None,
            "equipo_alcance":      _v("_inp_alcance")  or None,
            "equipo_division":     _div_norm           or None,
            "equipo_dve":          _dve_div_val        or None,
            "equipo_ubicacion":    _v("_inp_ubicacion") or None,
            # Alias adicionales para compatibilidad con os_pdf_generator y tablet
            "marca":               _v("_inp_marca"),
            "modelo":              _v("_inp_modelo"),
            "serie":               _v("_inp_ns"),
            "ns":                  _v("_inp_ns"),
            "id_indicador":        _v("_inp_id"),
            "id_equipo":           _v("_inp_id"),
            "capacidad_maxima":    _v("_inp_alcance"),
            "capacidad_max":       _v("_inp_alcance"),
            "alcance_max":         _v("_inp_alcance"),
            "division_minima":     _div_norm,
            "division_min":        _div_norm,
            "div_minima":          _div_norm,
            "dve":                 _dve_div_val,
            "ubicacion":           _v("_inp_ubicacion"),
            "planta":              _v("_inp_ubicacion"),
            "orden_servicio_vinculada": _v("_inp_os_vinculada"),
            "os_vinculada":        _v("_inp_os_vinculada"),
            "orden_servicio":      _v("_inp_os_vinculada"),
            "sensibilidad_nominal": _v("_inp_sensibilidad"),
            "resistencia_nominal":  _v("_inp_res_nominal"),
            "orden_referencia":     _v("_inp_ref_orden"),
            "configuracion_cables": {
                "exc_pos":  _v("_inp_cable_exc_pos", "Rojo") or "Rojo",
                "exc_neg":  _v("_inp_cable_exc_neg", "Negro") or "Negro",
                "sig_pos":  _v("_inp_cable_sig_pos", "Verde") or "Verde",
                "sig_neg":  _v("_inp_cable_sig_neg", "Blanco") or "Blanco",
                "blindaje": _v("_inp_cable_blindaje", "Malla") or "Malla",
                "sense":    _v("_inp_cable_sense", "Si/No") or "Si/No",
            },
            # ── Calibración ────────────────────────────────────────────────────
            "id_tipo_instrumento":     id_tipo_inst_eff,
            "tipo_instrumento":        tipo_inst_eff,
            "tipo_instrumento_otro":   tipo_inst_otro_val,
            "inicial_calibrador":      ini,
            "tipo_calibracion_inicial": ini,
            "inicial":                 ini,
            "numero_cca":              _cca_clean,
            "cca":                     _cca_clean,
            "numero_dve":              _dve_num_clean,
            "folio_dve":               _dve_num_clean,
            # ── Excentricidad ──────────────────────────────────────────────────
            "aplica_excentricidad":    aplica_exc,
            "geometria_plataforma":    geo,
            "tipo_no_aplica_exc":      tipo_no,
            "motivo_no_excentricidad": ("otro" if tipo_no == "otro" else _cmb("_cmb_no", "")) if not aplica_exc else "",
            "excentricidad_icono":     exc_icono if not aplica_exc else "",
            "excentricidad_otro_especificacion": exc_otro_esp if not aplica_exc else "",
            "tipo_no_apto":            ("otro" if tipo_no == "otro" else _cmb("_cmb_no", "")) if not aplica_exc else "",
            "motivo_no_aplica":        ("otro" if tipo_no == "otro" else _cmb("_cmb_no", "")) if not aplica_exc else "",
            "puntos_apoyo":            filas_exc_val,
            "puntos_excentricidad":    puntos_exc,
            "filas_excentricidad":     filas_exc_val,
            "num_secciones":           secciones if secciones else puntos_exc,  # alias Camionera
            # ── Enlaces de Sustitución (Báscula tipo Tanque) ───────────────────
            "aplica_sustitucion":      es_enlace_val,
            "usa_sustitucion":         es_enlace_val,
            "aplica_enlaces_sustitucion": es_enlace_val,
            "es_enlace_sustitucion":   es_enlace_val,
            "cantidad_enlaces":        num_enlace_val,
            "num_enlaces_sustitucion": num_enlace_val,
            "es_sustitucion":          es_enlace_val,       # Alias pedido
            "num_enlaces":             num_enlace_val,      # Alias pedido
            # ── Puntos de Exactitud por instrumento ────────────────────────────
            "pts_exactitud":           pts_exact_val,
            "filas_exactitud":         pts_exact_val,
            "puntos_exactitud":        pts_exact_val,
            # ── Hologramas (solo relevante si el servicio contiene 'inspección') ──
            "holograma_anterior":      _holo_ant_val,
            "holograma_actualizado":   _holo_act_val,
            **(self._get_intervalos_card_dict()),
        }

    def _get_intervalos_card_dict(self) -> dict:
        w = getattr(self, "_w_intervalos", None)
        if w is None:
            return {"es_multi_intervalo": False, "intervalos": [], "intervalos_json": None}
        d_iv = w.get_data()
        return {
            "es_multi_intervalo": bool(d_iv.get("es_multi_intervalo")),
            "intervalos":         list(d_iv.get("intervalos") or []),
            "intervalos_json":    d_iv.get("intervalos_json"),
        }


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS — tarjetas de selección
# ══════════════════════════════════════════════════════════════════════════════
class SelectCard(QPushButton):
    """
    Tarjeta seleccionable corporativa Básculas PESA (cero emojis, cero estilos hardcoded).
    Gobernada 100% por propiedades dinámicas Qt (`cardOption`, `selected`, `role`) en theme.py.
    """
    def __init__(self, code: str, title: str, desc: str,
                 accent: str = _RED, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._accent = _RED
        self._selected = False
        self.setObjectName("select_card")
        self.setProperty("cardOption", True)
        self.setProperty("selected", False)
        self.setCheckable(True)
        self.setMinimumHeight(88)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(6)

        self._top_lay = QHBoxLayout()
        self._top_lay.setContentsMargins(0, 0, 0, 0)
        self._top_lay.setSpacing(6)

        self._lbl_badge = QLabel(code)
        self._lbl_badge.setObjectName("select_card_badge")
        self._lbl_badge.setProperty("role", "cardBadge")
        self._lbl_badge.setWordWrap(False)
        self._lbl_badge.setMinimumHeight(20)
        self._lbl_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._lbl_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._top_lay.addWidget(self._lbl_badge)

        self._lbl_title = QLabel(title)
        self._lbl_title.setProperty("role", "cardTitle")
        self._lbl_title.setWordWrap(True)
        self._lbl_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._top_lay.addWidget(self._lbl_title, stretch=1)
        lay.addLayout(self._top_lay)

        self._lbl_desc = QLabel(desc)
        self._lbl_desc.setProperty("role", "cardDesc")
        self._lbl_desc.setWordWrap(True)
        self._lbl_desc.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_desc)

        lay.addStretch(1)
        self._apply_style(False)
        self.toggled.connect(self._apply_style)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        lay = self.layout()
        if lay is None:
            return 92
        m = lay.contentsMargins()
        w = max(width, 220)
        inner_w = max(120, w - m.left() - m.right())
        badge_sz = self._lbl_badge.sizeHint()
        title_w = max(80, inner_w - badge_sz.width() - self._top_lay.spacing())
        title_h = (
            self._lbl_title.heightForWidth(title_w)
            if self._lbl_title.hasHeightForWidth()
            else self._lbl_title.sizeHint().height()
        )
        top_h = max(badge_sz.height(), title_h)
        desc_h = (
            self._lbl_desc.heightForWidth(inner_w)
            if self._lbl_desc.hasHeightForWidth()
            else self._lbl_desc.sizeHint().height()
        )
        total = m.top() + top_h + lay.spacing() + desc_h + m.bottom()
        return max(92, int(total))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        needed = self.heightForWidth(max(self.width(), 220))
        if self.minimumHeight() != needed:
            self.setMinimumHeight(needed)

    def sizeHint(self):
        from PyQt6.QtCore import QSize
        w = max(self.width(), 240)
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self):
        from PyQt6.QtCore import QSize
        w = max(self.width(), 240)
        return QSize(200, self.heightForWidth(w))

    def _apply_style(self, checked: bool) -> None:
        self._selected = bool(checked)
        for w in (self, self._lbl_badge, self._lbl_title, self._lbl_desc):
            w.setProperty("selected", self._selected)
            repolish_widget(w)


class MixedDocCard(QFrame):
    """
    Tarjeta compacta con stepper (− N +) para armar Lotes Mixtos Multi-Documento.
    Clic en la tarjeta incrementa +1; los botones − / + ajustan 0..20.
    """
    count_changed = pyqtSignal(str, int)

    def __init__(self, code: str, title: str, desc: str, max_count: int = 20, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.code = str(code).upper()
        self._title_txt = title
        self._desc_txt = desc
        self._count = 0
        self._max_count = int(max_count)
        self.setObjectName("mixed_doc_card")
        self.setMinimumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self._lbl_code = QLabel(self.code)
        self._lbl_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_code.setFixedHeight(20)
        self._lbl_code.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self._lbl_code)

        self._lbl_title = QLabel(title)
        self._lbl_title.setWordWrap(True)
        self._lbl_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self._lbl_title, stretch=1)

        self._lbl_qty_badge = QLabel("×0")
        self._lbl_qty_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_qty_badge.setFixedHeight(22)
        self._lbl_qty_badge.setMinimumWidth(32)
        self._lbl_qty_badge.setVisible(False)
        self._lbl_qty_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self._lbl_qty_badge)
        lay.addLayout(top)

        self._lbl_desc = QLabel(desc)
        self._lbl_desc.setWordWrap(True)
        self._lbl_desc.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl_desc)
        lay.addStretch(1)

        ctrl = QHBoxLayout()
        ctrl.setContentsMargins(0, 2, 0, 0)
        ctrl.setSpacing(6)

        self._btn_minus = QPushButton("−")
        self._btn_minus.setFixedSize(28, 26)
        self._btn_minus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_minus.setToolTip(f"Restar 1 {self.code}")
        self._btn_minus.clicked.connect(lambda: self.set_count(self._count - 1, emit=True))

        self._lbl_count = QLabel("0")
        self._lbl_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_count.setFixedWidth(28)
        self._lbl_count.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._btn_plus = QPushButton("+")
        self._btn_plus.setFixedSize(28, 26)
        self._btn_plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_plus.setToolTip(f"Agregar 1 {self.code}")
        self._btn_plus.clicked.connect(lambda: self.set_count(self._count + 1, emit=True))

        ctrl.addStretch(1)
        ctrl.addWidget(self._btn_minus)
        ctrl.addWidget(self._lbl_count)
        ctrl.addWidget(self._btn_plus)
        lay.addLayout(ctrl)

        self.apply_theme()

    def count(self) -> int:
        return self._count

    def set_count(self, value: int, emit: bool = False) -> None:
        v = max(0, min(self._max_count, int(value or 0)))
        changed = (v != self._count)
        self._count = v
        self._lbl_count.setText(str(v))
        self._lbl_qty_badge.setText(f"×{v}")
        self._lbl_qty_badge.setVisible(v > 0)
        self._btn_minus.setEnabled(v > 0)
        self._btn_plus.setEnabled(v < self._max_count)
        self.apply_theme()
        if emit and changed:
            self.count_changed.emit(self.code, self._count)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child not in (self._btn_minus, self._btn_plus):
                self.set_count(self._count + 1, emit=True)
                event.accept()
                return
        super().mousePressEvent(event)

    def apply_theme(self) -> None:
        from ui.theme import PALETTE as _P
        active = self._count > 0
        bg = _P["surface_elevated"] if active else _P["surface"]
        bdr = _P["brand_accent"] if active else _P["border"]
        bw = "2px" if active else "1px"
        self.setStyleSheet(
            f"QFrame#mixed_doc_card {{ background-color: {bg}; border: {bw} solid {bdr}; border-radius: 10px; }}"
        )
        code_bg = _P["surface_muted"]
        code_fg = _P["brand_accent"] if active else _P["text_secondary"]
        self._lbl_code.setStyleSheet(
            f"background-color: {code_bg}; color: {code_fg}; border: 1px solid {_P['border']};"
            f" border-radius: 5px; padding: 1px 7px; font-size: 11px; font-weight: 700;"
        )
        self._lbl_title.setStyleSheet(
            f"color: {_P['text_primary']}; font-size: 12.5px; font-weight: 600; background: transparent; border: none;"
        )
        self._lbl_desc.setStyleSheet(
            f"color: {_P['text_secondary']}; font-size: 11px; background: transparent; border: none;"
        )
        self._lbl_qty_badge.setStyleSheet(
            f"background-color: {_P['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 11px; padding: 1px 8px; font-size: 11px; font-weight: 700;"
        )
        cnt_fg = _P["brand_accent"] if active else _P["text_secondary"]
        self._lbl_count.setStyleSheet(
            f"color: {cnt_fg}; font-size: 13px; font-weight: 700; background: transparent; border: none;"
        )
        btn_style = (
            f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
            f" border: 1px solid {_P['border_strong']}; border-radius: 6px; font-size: 13px; font-weight: 700; padding: 0px; }}"
            f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
            f"QPushButton:disabled {{ color: {_P['text_tertiary']}; border-color: {_P['border']}; }}"
        )
        self._btn_minus.setStyleSheet(btn_style)
        self._btn_plus.setStyleSheet(btn_style)


class StepHeader(QWidget):
    """Cabecera limpia de paso numerado (gobernada por tokens globales Claro/Oscuro)."""
    def __init__(self, step: int, icon: str, title: str, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        badge = QLabel(str(step))
        badge.setFixedSize(26, 26)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setProperty("role", "stepBadge")
        lay.addWidget(badge)

        lbl = QLabel(str(title))
        lbl.setProperty("role", "sectionTitle")
        lay.addWidget(lbl)
        lay.addStretch()


def _sep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setProperty("role", "separator")
    f.setFixedHeight(1)
    return f


def _section_card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("section_card")
    card.setProperty("card", True)
    lay = QVBoxLayout(card)
    lay.setContentsMargins(20, 18, 20, 18)
    lay.setSpacing(14)
    return card, lay


def _field_label(text: str, required: bool = False) -> QLabel:
    suffix = "  <span style='color:#F03E55'>*</span>" if required else ""
    lbl = QLabel(f"{text}{suffix}")
    lbl.setTextFormat(Qt.TextFormat.RichText)
    lbl.setProperty("role", "fieldLabel")
    return lbl


def _input_style() -> str:
    """Conservado por compatibilidad; todos los inputs heredan el QSS global Claro/Oscuro."""
    return ""


# =============================================================================
# _CatalogLoader — precarga todos los catalogos en un solo viaje a la BD
# =============================================================================
class _CatalogLoader(QThread):
    """
    Worker que carga todos los catalogos relacionales en un solo viaje
    de red a Render, sin bloquear el hilo de interfaz grafica.

    Precarga clave: todas las sucursales de todos los clientes en UN solo
    SELECT, agrupadas en un dict {cliente_id: [(sid, nombre, dir), ...]}.
    Al cambiar el combo de cliente, _on_cliente_changed hace un dict lookup
    instantaneo (0 ms) en lugar de una query de red.
    """

    clientes_ready   = pyqtSignal(list)   # [(id, razon_social), ...]
    sucursales_ready = pyqtSignal(dict)   # {cliente_id: [(sid, nom, dir), ...]}
    tecnicos_ready   = pyqtSignal(list)   # [(id, nombre_completo), ...]
    tipos_srv_ready  = pyqtSignal(list)   # [(id, nombre), ...]
    tipos_inst_ready = pyqtSignal(list)   # [(id, nombre), ...]
    marcas_modelos_ready = pyqtSignal(list) # [(marca, modelo), ...]
    correos_ready    = pyqtSignal(dict)   # {key: [correo1, correo2, ...]}
    vendedores_ready = pyqtSignal(list)   # [nombre1, nombre2, ...]
    error            = pyqtSignal(str)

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
                    catalog_cache.warm_up_async()

                clientes = []
                seen_noms: set[str] = set()
                for c in (res.get("clientes") or []):
                    cid = c.get("id")
                    clean = str(c.get("razon_social") or "").strip()
                    if cid is not None and clean and clean.lower() not in seen_noms:
                        seen_noms.add(clean.lower())
                        clientes.append((int(cid), clean))
                self.clientes_ready.emit(clientes)

                suc_map: dict[int, list] = {}
                for s in (res.get("sucursales") or []):
                    cid_s = s.get("cliente_id")
                    sid_s = s.get("id")
                    if cid_s is not None and sid_s is not None:
                        suc_map.setdefault(int(cid_s), []).append(
                            (int(sid_s), str(s.get("nombre_sucursal") or ""), str(s.get("direccion") or ""))
                        )
                self.sucursales_ready.emit(suc_map)

                tecnicos = [
                    (int(t["id"]), str(t.get("nombre_completo") or ""))
                    for t in (res.get("tecnicos") or [])
                    if t.get("id") is not None
                ]
                self.tecnicos_ready.emit(tecnicos)

                tipos_srv = [
                    (int(ts["id"]), str(ts.get("nombre") or ""))
                    for ts in (res.get("tipos_servicio") or [])
                    if ts.get("id") is not None
                ]
                self.tipos_srv_ready.emit(tipos_srv)

                tipos_inst = [
                    (int(ti["id"]), str(ti.get("nombre") or ""))
                    for ti in (res.get("tipos_instrumento") or [])
                    if ti.get("id") is not None
                ]
                self.tipos_inst_ready.emit(tipos_inst)

                mm_rows = [
                    (str(m[0] or "").strip(), str(m[1] or "").strip())
                    for m in (res.get("marcas_modelos") or [])
                    if isinstance(m, (list, tuple)) and len(m) >= 2
                ]
                self.marcas_modelos_ready.emit(mm_rows)

                correos_map = res.get("correos") or {}
                if isinstance(correos_map, dict):
                    self.correos_ready.emit(correos_map)

                try:
                    from services.dashboard_vendedores_service import VENDEDORES_NOMBRES, normalizar_vendedor_solicitante
                    vend_raw = res.get("vendedores") or []
                    if not vend_raw:
                        try:
                            rv = api_client.get_vendedores_catalogo(timeout=(5.0, 10.0))
                            if getattr(rv, "status_code", 0) == 200:
                                vend_raw = (rv.json() or {}).get("vendedores") or []
                        except Exception:
                            vend_raw = []
                    vend_noms: list[str] = []
                    for item_v in vend_raw:
                        nm_v = item_v.get("nombre") if isinstance(item_v, dict) else item_v
                        norm_v = normalizar_vendedor_solicitante(nm_v, default=None)
                        if norm_v and norm_v not in vend_noms:
                            vend_noms.append(norm_v)
                    self.vendedores_ready.emit(vend_noms or list(VENDEDORES_NOMBRES))
                except Exception:
                    pass
                return
        except Exception as exc_api:
            try:
                from services.api_client import api_client as _ac
                if _ac.should_use_api():
                    logger.error("[CatalogLoader API] %s", exc_api)
                    self.error.emit(str(exc_api))
                    return
            except Exception:
                pass

        try:
            from services.catalog_cache import catalog_cache
            if not catalog_cache.is_stale():
                clientes = catalog_cache.get_clientes()
                suc_map = {
                    int(cid): catalog_cache.get_sucursales(int(cid))
                    for cid, *_ in clientes if cid is not None
                }
                tecnicos = catalog_cache.get_tecnicos()
                tipos_srv = catalog_cache.get_tipos_servicio()
                tipos_inst = catalog_cache.get_tipos_instrumento()
                if clientes and tecnicos and tipos_srv:
                    self.clientes_ready.emit([(cid, nom) for cid, nom, *_ in clientes])
                    self.sucursales_ready.emit(suc_map)
                    self.tecnicos_ready.emit([(int(tid), str(tnom)) for tid, tnom, *_ in tecnicos])
                    self.tipos_srv_ready.emit(list(tipos_srv))
                    if tipos_inst:
                        self.tipos_inst_ready.emit([(int(iid), str(inom)) for iid, inom, *_ in tipos_inst])
                    try:
                        from services.dashboard_vendedores_service import VENDEDORES_NOMBRES
                        self.vendedores_ready.emit(list(VENDEDORES_NOMBRES))
                    except Exception:
                        pass
                    return
        except Exception:
            pass

        if not _HAS_DB or not _db_pool:
            self.error.emit("Sin conexión al servidor")
            return
        try:
            conn = _db_pool.get_connection()
            try:
                # Clientes (Deduplicados sin repetición)
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, razon_social FROM cat_clientes "
                        "WHERE activo = TRUE ORDER BY razon_social"
                    )
                    raw_clientes = list(cur.fetchall())
                    seen_noms = set()
                    clientes = []
                    for cid, nom in raw_clientes:
                        clean = (nom or "").strip()
                        if clean and clean.lower() not in seen_noms:
                            seen_noms.add(clean.lower())
                            clientes.append((cid, clean))
                self.clientes_ready.emit(clientes)

                # Sucursales — UN solo SELECT para todos los clientes
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT cliente_id, id, nombre_sucursal, "
                            "       COALESCE(direccion, '') "
                            "FROM cliente_sucursales "
                            "WHERE activo = TRUE "
                            "ORDER BY cliente_id, nombre_sucursal"
                        )
                        suc_map: dict[int, list] = {}
                        for cid, sid, snom, sdir in cur.fetchall():
                            suc_map.setdefault(cid, []).append(
                                (sid, snom or "", sdir or "")
                            )
                    self.sucursales_ready.emit(suc_map)
                except Exception as exc_s:
                    logger.warning("Sucursales no disponibles: %s", exc_s)
                    self.sucursales_ready.emit({})

                # Tecnicos: SELECT id, nombre_completo FROM cat_tecnicos WHERE activo = true ORDER BY nombre_completo ASC
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT id, nombre_completo FROM cat_tecnicos "
                            "WHERE COALESCE(activo, true) = true ORDER BY nombre_completo ASC"
                        )
                        _rows = cur.fetchall()
                    tecnicos = [(int(r[0]), str(r[1] or "")) for r in _rows]
                    self.tecnicos_ready.emit(tecnicos)
                except Exception as exc_t:
                    logger.warning("Error cargando tecnicos: %s", exc_t)

                # Tipos de Servicio
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT id, nombre FROM cat_tipo_servicio ORDER BY id")
                        self.tipos_srv_ready.emit(list(cur.fetchall()))
                except Exception as exc:
                    logger.warning("Tipos servicio error: %s", exc)

                # Tipos de Instrumento: SELECT id, nombre FROM tipos_instrumento WHERE activo = true ORDER BY nombre ASC
                try:
                    with conn.cursor() as cur:
                        try:
                            cur.execute(
                                "SELECT id, nombre FROM tipos_instrumento "
                                "WHERE activo = true ORDER BY nombre ASC"
                            )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                "SELECT id, nombre FROM cat_tipo_instrumento "
                                "WHERE activo = true ORDER BY nombre ASC"
                            )
                        _inst_rows = cur.fetchall()
                    tipos_inst = [(int(r[0]), str(r[1] or "")) for r in _inst_rows]
                    self.tipos_inst_ready.emit(tipos_inst)
                except Exception as exc:
                    logger.warning("Tipos instrumento error: %s", exc)

                # Catálogo Marcas y Modelos
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT DISTINCT marca, modelo FROM catalogo_marcas_modelos "
                            "ORDER BY marca ASC, modelo ASC"
                        )
                        mm_rows = [(str(r[0] or "").strip(), str(r[1] or "").strip()) for r in cur.fetchall()]
                    self.marcas_modelos_ready.emit(mm_rows)
                except Exception as exc_mm:
                    logger.warning("Marcas/modelos error: %s", exc_mm)

                # Correos frecuentes por cliente y sucursal (precarga poka-yoke)
                try:
                    import re as _re_em
                    _rx_em = _re_em.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
                    _excl = {"ivancolin1207@gmail.com", "recepcion@basculaspesa.com.mx"}
                    correos_map: dict[str, list[str]] = {}

                    def _add_em(k_str: str, raw_em):
                        if not raw_em or not k_str:
                            return
                        lst = correos_map.setdefault(k_str, [])
                        seen_l = {x.lower() for x in lst}
                        for tok in _re_em.split(r"[,;\s]+", str(raw_em).strip()):
                            cand = tok.strip().strip("<>\"'()")
                            low = cand.lower()
                            if cand and low not in _excl and not low.startswith("pendiente") and _rx_em.match(cand) and low not in seen_l and len(lst) < 8:
                                seen_l.add(low)
                                lst.append(cand)

                    with conn.cursor() as cur:
                        try:
                            cur.execute("SELECT id, COALESCE(email, '') FROM cat_clientes WHERE COALESCE(email, '') LIKE '%@%'")
                            for cid_e, em_c in cur.fetchall():
                                _add_em(f"cli:{int(cid_e)}", em_c)
                        except Exception:
                            conn.rollback()
                        try:
                            cur.execute("SELECT id, cliente_id, COALESCE(email, '') FROM cliente_sucursales WHERE COALESCE(email, '') LIKE '%@%'")
                            for sid_e, cid_e, em_s in cur.fetchall():
                                if sid_e is not None:
                                    _add_em(f"suc:{int(sid_e)}", em_s)
                                if cid_e is not None:
                                    _add_em(f"cli:{int(cid_e)}", em_s)
                        except Exception:
                            conn.rollback()
                        try:
                            cur.execute(
                                """
                                SELECT id_cliente, sucursal_id,
                                       COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), ''))
                                FROM ordenes_servicio
                                WHERE COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) LIKE '%@%'
                                ORDER BY updated_at DESC NULLS LAST, id DESC
                                LIMIT 1200
                                """
                            )
                            for cid_o, sid_o, em_o in cur.fetchall():
                                if sid_o is not None:
                                    _add_em(f"suc:{int(sid_o)}", em_o)
                                if cid_o is not None:
                                    _add_em(f"cli:{int(cid_o)}", em_o)
                        except Exception:
                            conn.rollback()
                    self.correos_ready.emit(correos_map)
                except Exception as exc_em:
                    logger.debug("Correos frecuentes precarga omitida: %s", exc_em)

                try:
                    from services.dashboard_vendedores_service import VENDEDORES_NOMBRES, listar_vendedores_pg
                    v_rows = listar_vendedores_pg(conn)
                    v_noms = [str(v.get("nombre") or "").strip() for v in v_rows if v.get("nombre")]
                    self.vendedores_ready.emit(v_noms or list(VENDEDORES_NOMBRES))
                except Exception:
                    try:
                        from services.dashboard_vendedores_service import VENDEDORES_NOMBRES
                        self.vendedores_ready.emit(list(VENDEDORES_NOMBRES))
                    except Exception:
                        pass

                conn.commit()
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc:
            logger.error("[CatalogLoader] %s", exc)
            self.error.emit(str(exc))


# ==============================================================================
# WIDGET PRINCIPAL
# ==============================================================================
class BatchGeneratorWidget(QWidget):
    """
    Asistente de generación de formatos en 4 pasos.

    Paso 1 → Modalidad   (Digital | Físico)
    Paso 2 → Documento   (OS | RMA | RE)
    Paso 3 → Parámetros  (Cliente, Técnico, Cantidad, Fecha)
    Paso 4 → Resumen + Acción
    """

    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._modalidad:  str = ""   # "DIGITAL" | "FISICO" | "HIBRIDO"
        self._tipo_doc:   str = ""   # "OS" | "RMA" | "RE" | "LP" | "LV" | "OSOB"
        self.id_lote_actual: Optional[str] = None
        self._lote_mixto_activo: bool = False
        self._lote_mixto_counts: dict[str, int] = {
            p: 0 for p in ("OS", "RMA", "RE", "LP", "LV", "OSOB", "OSOCC", "OSOI", "OSOCS")
        }
        self._mixed_doc_cards: dict[str, MixedDocCard] = {}
        self._mixed_folios_cache: dict[tuple[str, bool], str] = {}
        self._mixed_prefetch_inflight: bool = False
        self._ultimo_lote_hermanos_digital: list[dict] = []
        self._ultimo_resultado_lote_mixto: dict = {}
        self._clientes:   list[str] = []
        self._clientes_ids: list[int] = []
        self._tecnicos:   list[tuple[int, str]] = []
        self._tipos_inst: list[tuple[int, str]] = []
        self._folios_preview: list[str] = []
        self._equipo_cards: list = []   # tarjetas de equipo

        self._current_catalog: list[dict] = []   # catálogo de instrumentos activo
        self._marcas_modelos: list[tuple[str, str]] = []  # catálogo consolidado de marcas/modelos
        # Diccionario de sucursales precargadas: {cliente_id: [(sid, nom, dir), ...]}
        self._suc_map: dict[int, list] = {}
        self._correos_map: dict[str, list[str]] = {}
        self._catalog_loader: Optional[_CatalogLoader] = None
        from services.ui_perf import SwrCache
        self._swr = SwrCache(ttl_seconds=20.0)

        self._build_ui()
        theme_manager.subscribe(self.apply_theme)
        # Lanzar precarga asíncrona de catálogos (no bloquea la UI)
        QTimer.singleShot(150, self._launch_catalog_loader)

    def apply_theme(self, is_dark: bool) -> None:
        """Refresca propiedades dinámicas y repinta tarjetas al cambiar entre Claro y Oscuro."""
        self._style_entrenamiento_banner()
        self._style_mixed_batch_ui()
        repolish_widget(self)
        for child in self.findChildren(QWidget):
            repolish_widget(child)

    def _usuario_es_admin(self) -> bool:
        try:
            from auth.session_context import es_admin, session
            if session and session.is_authenticated:
                return es_admin(session)
        except Exception:
            pass
        return True

    def _es_modo_entrenamiento(self) -> bool:
        return bool(
            self._usuario_es_admin()
            and hasattr(self, "_chk_modo_entrenamiento")
            and self._chk_modo_entrenamiento.isChecked()
        )

    def _style_entrenamiento_banner(self) -> None:
        if not hasattr(self, "_banner_entrenamiento"):
            return
        from ui.theme import PALETTE as _P
        self._banner_entrenamiento.setStyleSheet(
            f"QFrame#banner_modo_entrenamiento {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border_strong']};"
            f" border-radius: 9px;"
            f"}}"
        )
        self._dot_entrenamiento.setStyleSheet(
            f"background-color: {_P['brand_accent']}; border-radius: 3px; border: none;"
        )
        self._lbl_banner_entrenamiento.setStyleSheet(
            f"font-size: 12px; font-weight: 500; color: {_P['text_primary']};"
            f" background: transparent; border: none;"
        )

    def _on_modo_entrenamiento_toggled(self, checked: bool) -> None:
        activo = bool(checked) and self._usuario_es_admin()
        if hasattr(self, "_banner_entrenamiento"):
            self._banner_entrenamiento.setVisible(activo)
        if getattr(self, "_lote_mixto_activo", False):
            self._mixed_folios_cache.clear()
            self._prefetch_mixed_folios_async()
            self._actualizar_resumen()
        else:
            self.actualizar_consecutivo()

    @property
    def cards_instrumentos(self) -> list:
        """Alias público de _equipo_cards para compatibilidad con la directiva."""
        return self._equipo_cards
    # ══════════════════════════════════════════════════════════════════════════
    # BUILD UI
    # ══════════════════════════════════════════════════════════════════════════
    def _build_ui(self) -> None:
        self.setProperty("canvas", True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Scroll exterior
        scroll = QScrollArea()
        self._outer_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        inner = QWidget()
        self._inner_widget = inner
        inner.setProperty("canvas", True)
        inner.setMinimumWidth(0)
        self._main_lay = QVBoxLayout(inner)
        self._main_lay.setContentsMargins(28, 22, 28, 40)
        self._main_lay.setSpacing(18)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        # ── Título de página + Switch Modo Entrenamiento (solo Admin) ─────────
        hdr_top_row = QHBoxLayout()
        hdr_top_row.setContentsMargins(0, 4, 0, 2)
        hdr_top_row.setSpacing(12)

        hdr_title_col = QVBoxLayout()
        hdr_title_col.setContentsMargins(0, 0, 0, 0)
        hdr_title_col.setSpacing(4)
        self._lbl_title = QLabel("Asistente de Generación de Formatos")
        self._lbl_title.setProperty("role", "pageTitle")
        self._lbl_title.setWordWrap(True)
        self._lbl_title.setMinimumWidth(0)
        self._lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        hdr_title_col.addWidget(self._lbl_title)

        self._lbl_sub = QLabel("Completa los pasos guiados para reservar folios y generar o asignar los documentos.")
        self._lbl_sub.setProperty("role", "muted")
        self._lbl_sub.setWordWrap(True)
        self._lbl_sub.setMinimumWidth(0)
        self._lbl_sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        hdr_title_col.addWidget(self._lbl_sub)
        hdr_top_row.addLayout(hdr_title_col, 1)

        self._chk_modo_entrenamiento = QCheckBox("Modo Entrenamiento")
        self._chk_modo_entrenamiento.setObjectName("chk_modo_entrenamiento")
        self._chk_modo_entrenamiento.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chk_modo_entrenamiento.setChecked(False)
        self._chk_modo_entrenamiento.setToolTip(
            "Genera folios ENT- aislados de pruebas sin afectar Control de Recepción ni copiar a recepción."
        )
        self._chk_modo_entrenamiento.toggled.connect(self._on_modo_entrenamiento_toggled)
        self._chk_modo_entrenamiento.setVisible(self._usuario_es_admin())
        hdr_top_row.addWidget(self._chk_modo_entrenamiento, 0, Qt.AlignmentFlag.AlignVCenter)
        self._main_lay.addLayout(hdr_top_row)

        # Barra informativa monocromática (visible únicamente cuando Modo Entrenamiento está ON)
        self._banner_entrenamiento = QFrame()
        self._banner_entrenamiento.setObjectName("banner_modo_entrenamiento")
        b_ent_lay = QHBoxLayout(self._banner_entrenamiento)
        b_ent_lay.setContentsMargins(14, 10, 14, 10)
        b_ent_lay.setSpacing(8)
        self._dot_entrenamiento = QLabel()
        self._dot_entrenamiento.setFixedSize(6, 6)
        b_ent_lay.addWidget(self._dot_entrenamiento, 0, Qt.AlignmentFlag.AlignVCenter)
        self._lbl_banner_entrenamiento = QLabel(
            "Modo Entrenamiento activo · Usa folios ENT-, no afecta Control de Recepción "
            "y envía correos sin CC a recepción"
        )
        self._lbl_banner_entrenamiento.setWordWrap(True)
        b_ent_lay.addWidget(self._lbl_banner_entrenamiento, 1)
        self._banner_entrenamiento.setVisible(False)
        self._main_lay.addWidget(self._banner_entrenamiento)
        self._style_entrenamiento_banner()

        # ── PASO 1: Modalidad ─────────────────────────────────────────────────
        self._main_lay.addWidget(self._build_step1())

        # ── PASO 2: Tipo de documento ─────────────────────────────────────────
        self._card_step2, step2_lay = _section_card()
        step2_hdr_row = QHBoxLayout()
        step2_hdr_row.setContentsMargins(0, 0, 0, 0)
        step2_hdr_row.setSpacing(12)
        step2_hdr_row.addWidget(StepHeader(2, "", "Tipo de Documento"), 1)

        self._seg_doc_mode_frame = QFrame()
        self._seg_doc_mode_frame.setObjectName("seg_doc_mode_frame")
        seg_lay = QHBoxLayout(self._seg_doc_mode_frame)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)

        self._btn_mode_single = QPushButton("Un solo tipo")
        self._btn_mode_single.setCheckable(True)
        self._btn_mode_single.setChecked(True)
        self._btn_mode_single.setFixedHeight(28)
        self._btn_mode_single.setCursor(Qt.CursorShape.PointingHandCursor)

        self._btn_mode_mixed = QPushButton("Lote Mixto (Combinar)")
        self._btn_mode_mixed.setCheckable(True)
        self._btn_mode_mixed.setChecked(False)
        self._btn_mode_mixed.setFixedHeight(28)
        self._btn_mode_mixed.setCursor(Qt.CursorShape.PointingHandCursor)

        self._doc_mode_btn_group = QButtonGroup(self)
        self._doc_mode_btn_group.setExclusive(True)
        self._doc_mode_btn_group.addButton(self._btn_mode_single, 1)
        self._doc_mode_btn_group.addButton(self._btn_mode_mixed, 2)
        self._btn_mode_single.clicked.connect(lambda: self._set_lote_mixto_mode(False))
        self._btn_mode_mixed.clicked.connect(lambda: self._set_lote_mixto_mode(True))

        seg_lay.addWidget(self._btn_mode_single)
        seg_lay.addWidget(self._btn_mode_mixed)
        step2_hdr_row.addWidget(self._seg_doc_mode_frame, 0, Qt.AlignmentFlag.AlignVCenter)
        step2_lay.addLayout(step2_hdr_row)

        step2_lay.addWidget(_sep())
        self._card_step2_content = self._build_step2_content()
        step2_lay.addWidget(self._card_step2_content)
        self._main_lay.addWidget(self._card_step2)
        self._card_step2.setEnabled(False)
        self._style_mixed_batch_ui()

        # ── PASO 3: Parámetros ────────────────────────────────────────────────
        self._card_step3, step3_lay = _section_card()
        step3_lay.addWidget(StepHeader(3, "", "Parámetros del Formato y Equipos"))
        step3_lay.addWidget(_sep())
        self._card_step3_content = self._build_step3_content()
        step3_lay.addWidget(self._card_step3_content)
        self._main_lay.addWidget(self._card_step3)
        self._card_step3.setEnabled(False)

        # ── PASO 4: Resumen + acción ──────────────────────────────────────────
        self._card_step4, step4_lay = _section_card()
        step4_lay.addWidget(StepHeader(4, "", "Confirmar Folios y Ejecutar"))
        step4_lay.addWidget(_sep())
        self._step4_content = self._build_step4_content()
        step4_lay.addWidget(self._step4_content)
        self._main_lay.addWidget(self._card_step4)
        self._card_step4.setEnabled(False)

        self._main_lay.addStretch()

        # ── Barra inferior de acciones ────────────────────────────────────────
        root.addWidget(self._build_action_bar())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if hasattr(self, "_outer_scroll") and self._outer_scroll is not None:
            QTimer.singleShot(0, lambda: self._outer_scroll.verticalScrollBar().setValue(0))

    # ── PASO 1 ────────────────────────────────────────────────────────────────
    def _build_step1(self) -> QFrame:
        card, lay = _section_card()
        lay.addWidget(StepHeader(1, "", "Modalidad de Trabajo"))
        lay.addWidget(_sep())

        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)

        self._card_digital = SelectCard(
            "DIGITAL", "Digital — Tablet",
            "Captura en campo desde app móvil con firma digital y sincronización automática.",
            accent=_RED,
        )
        self._card_fisico = SelectCard(
            "FÍSICO", "Físico — Impresión",
            "Genera PDF para impresión en papel carbón con escaneo posterior del firmado.",
            accent=_RED,
        )
        self._card_hibrido = SelectCard(
            "HÍBRIDO", "Híbrido — Digital + Físico",
            "Genera PDF de respaldo y habilita captura digital simultánea en tablet.",
            accent=_RED,
        )

        # Grupo exclusivo de 3 botones
        self._modal_group = QButtonGroup(self)
        self._modal_group.setExclusive(True)
        self._modal_group.addButton(self._card_digital,  1)
        self._modal_group.addButton(self._card_fisico,   2)
        self._modal_group.addButton(self._card_hibrido,  3)

        self._card_digital.toggled.connect(lambda chk: chk and self._on_modalidad("DIGITAL"))
        self._card_fisico.toggled.connect(lambda chk: chk and self._on_modalidad("FISICO"))
        self._card_hibrido.toggled.connect(lambda chk: chk and self._on_modalidad("HIBRIDO"))

        cards_row.addWidget(self._card_digital)
        cards_row.addWidget(self._card_fisico)
        cards_row.addWidget(self._card_hibrido)
        lay.addLayout(cards_row)
        return card


    # ── PASO 2 ────────────────────────────────────────────────────────────────
    def _build_step2_content(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        root_outer = QVBoxLayout(w)
        root_outer.setContentsMargins(0, 0, 0, 0)
        root_outer.setSpacing(12)

        # ── Contenedor Modo A: Un solo tipo de documento ──────────────────────
        self._step2_single_container = QWidget()
        self._step2_single_container.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(self._step2_single_container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        grid = QGridLayout()
        grid.setSpacing(12)
        grid.setContentsMargins(0, 0, 0, 0)

        self._card_os = SelectCard(
            "OS", "Orden de Servicio",
            "Calibración, ajuste e inspección de instrumentos.",
            accent=_RED,
        )
        self._card_rma = SelectCard(
            "RMA", "Remisión de Material",
            "Traslado de equipos o refacciones para servicio.",
            accent=_RED,
        )
        self._card_re = SelectCard(
            "RE", "Revisión de Báscula",
            "Verificación de celdas de carga y básculas.",
            accent=_RED,
        )
        self._card_lp = SelectCard(
            "LP", "Levantamiento de Proyecto",
            "Levantamiento técnico de campo y proyectos.",
            accent=_RED,
        )
        self._card_lv = SelectCard(
            "LV", "Levantamiento Metrológico",
            "Pre-visita: básculas y logística de pesas patrón.",
            accent=_RED,
        )
        self._card_obs = SelectCard(
            "OBS", "Observaciones",
            "Inspección y diagnóstico técnico de básculas, celdas, indicadores y cajas sumadoras.",
            accent=_RED,
        )

        self._doc_group = QButtonGroup(self)
        self._doc_group.setExclusive(True)
        self._doc_group.addButton(self._card_os,  1)
        self._doc_group.addButton(self._card_rma, 2)
        self._doc_group.addButton(self._card_re,  3)
        self._doc_group.addButton(self._card_lp,  4)
        self._doc_group.addButton(self._card_lv,  5)
        self._doc_group.addButton(self._card_obs, 6)

        self._card_os.toggled.connect(lambda chk: chk and self._on_tipo_doc("OS"))
        self._card_rma.toggled.connect(lambda chk: chk and self._on_tipo_doc("RMA"))
        self._card_re.toggled.connect(lambda chk: chk and self._on_tipo_doc("RE"))
        self._card_lp.toggled.connect(lambda chk: chk and self._on_tipo_doc("LP"))
        self._card_lv.toggled.connect(lambda chk: chk and self._on_tipo_doc("LV"))
        self._card_obs.toggled.connect(lambda chk: chk and self._on_obs_parent_selected())

        # Cuadrícula limpia 2 × 3 (OS, RMA, RE | LP, LV, Observaciones)
        grid.addWidget(self._card_os,  0, 0)
        grid.addWidget(self._card_rma, 0, 1)
        grid.addWidget(self._card_re,  0, 2)
        grid.addWidget(self._card_lp,  1, 0)
        grid.addWidget(self._card_lv,  1, 1)
        grid.addWidget(self._card_obs, 1, 2)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        outer.addLayout(grid)

        # ── Subgrupo integrado de Observaciones (4 opciones) ─────────────────
        self._frame_obs_subgrupo = QFrame()
        self._frame_obs_subgrupo.setObjectName("frame_obs_subgrupo")
        self._frame_obs_subgrupo.setProperty("subCard", True)
        sub_lay = QVBoxLayout(self._frame_obs_subgrupo)
        sub_lay.setContentsMargins(16, 12, 16, 14)
        sub_lay.setSpacing(10)

        sub_hdr = QHBoxLayout()
        sub_hdr.setSpacing(10)
        sub_hdr.addWidget(_field_label("Subgrupo de Observaciones", required=True))
        lbl_obs_hint = QLabel("Elige el formato específico dentro de Observaciones.")
        lbl_obs_hint.setProperty("role", "hint")
        lbl_obs_hint.setWordWrap(True)
        lbl_obs_hint.setMinimumWidth(0)
        sub_hdr.addWidget(lbl_obs_hint, 1)
        sub_lay.addLayout(sub_hdr)

        self._card_osob = SelectCard(
            "OSOB", "Revisión de Básculas",
            "Formato de inspección y revisión de básculas.",
            accent=_RED,
        )
        self._card_osocc = SelectCard(
            "OSOCC", "Observaciones de Celda(s)",
            "Diagnóstico de 1 a N celdas (Stock o Cliente).",
            accent=_RED,
        )
        self._card_osoi = SelectCard(
            "OSOI", "Revisión de Indicador(es)",
            "Diagnóstico técnico de 1 a N indicadores (Cliente o Stock).",
            accent=_RED,
        )
        self._card_osocs = SelectCard(
            "OSOCS", "Revisión de Caja Sumadora(s)",
            "Diagnóstico de 1 a N cajas sumadoras y canales (Cliente o Stock).",
            accent=_RED,
        )

        self._obs_sub_group = QButtonGroup(self)
        self._obs_sub_group.setExclusive(True)
        self._obs_sub_group.addButton(self._card_osob,  1)
        self._obs_sub_group.addButton(self._card_osocc, 2)
        self._obs_sub_group.addButton(self._card_osoi,  3)
        self._obs_sub_group.addButton(self._card_osocs, 4)

        self._card_osob.toggled.connect(lambda chk: chk and self._on_tipo_doc("OSOB"))
        self._card_osocc.toggled.connect(lambda chk: chk and self._on_tipo_doc("OSOCC"))
        self._card_osoi.toggled.connect(lambda chk: chk and self._on_tipo_doc("OSOI"))
        self._card_osocs.toggled.connect(lambda chk: chk and self._on_tipo_doc("OSOCS"))

        sub_grid = QGridLayout()
        sub_grid.setSpacing(10)
        sub_grid.setContentsMargins(0, 0, 0, 0)
        sub_grid.addWidget(self._card_osob,  0, 0)
        sub_grid.addWidget(self._card_osocc, 0, 1)
        sub_grid.addWidget(self._card_osoi,  1, 0)
        sub_grid.addWidget(self._card_osocs, 1, 1)
        sub_grid.setColumnStretch(0, 1)
        sub_grid.setColumnStretch(1, 1)
        sub_lay.addLayout(sub_grid)

        self._frame_obs_subgrupo.setVisible(False)
        outer.addWidget(self._frame_obs_subgrupo)
        root_outer.addWidget(self._step2_single_container)

        # ── Contenedor Modo B: Lote Mixto (Combinar varios tipos) ─────────────
        self._step2_mixed_container = QWidget()
        self._step2_mixed_container.setStyleSheet("background: transparent;")
        mix_lay = QVBoxLayout(self._step2_mixed_container)
        mix_lay.setContentsMargins(0, 0, 0, 0)
        mix_lay.setSpacing(12)

        mix_top = QHBoxLayout()
        mix_top.setContentsMargins(0, 0, 0, 0)
        mix_top.setSpacing(8)
        self._lbl_mix_hint = QLabel(
            "Combina 2 o más tipos en un solo lote atómico (mismo cliente, planta y técnico):"
        )
        self._lbl_mix_hint.setProperty("role", "hint")
        self._lbl_mix_hint.setWordWrap(True)
        self._lbl_mix_hint.setMinimumWidth(0)
        mix_top.addWidget(self._lbl_mix_hint, 1)

        self._btn_preset_os_rma = QPushButton("+ 1 OS + 1 RMA")
        self._btn_preset_os_rma.setFixedHeight(28)
        self._btn_preset_os_rma.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_preset_os_rma.clicked.connect(lambda: self._apply_mixed_preset({"OS": 1, "RMA": 1}))

        self._btn_preset_os_osocc = QPushButton("+ 1 OS + 1 OSOCC")
        self._btn_preset_os_osocc.setFixedHeight(28)
        self._btn_preset_os_osocc.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_preset_os_osocc.clicked.connect(lambda: self._apply_mixed_preset({"OS": 1, "OSOCC": 1}))

        self._btn_preset_clear = QPushButton("Limpiar")
        self._btn_preset_clear.setFixedHeight(28)
        self._btn_preset_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_preset_clear.clicked.connect(lambda: self._apply_mixed_preset({}))

        for _pb in (self._btn_preset_os_rma, self._btn_preset_os_osocc, self._btn_preset_clear):
            mix_top.addWidget(_pb)
        mix_lay.addLayout(mix_top)

        mix_specs = [
            ("OS",    "Orden de Servicio",          "Calibración, ajuste e inspección."),
            ("RMA",   "Remisión de Material",       "Equipos o refacciones a entregar."),
            ("RE",    "Revisión de Báscula",        "Celdas, indicador y estructura."),
            ("LP",    "Levantamiento Proyecto",     "Levantamiento técnico de campo."),
            ("LV",    "Levantamiento Metrológico",  "Pre-visita y logística de pesas."),
            ("OSOB",  "Obs. Básculas",              "Inspección visual de báscula."),
            ("OSOCC", "Obs. Celdas",                "Diagnóstico de 1 a N celdas."),
            ("OSOI",  "Rev. Indicadores",           "Diagnóstico de 1 a N indicadores."),
            ("OSOCS", "Rev. Caja Sumadora",         "Diagnóstico de 1 a N cajas sumadoras."),
        ]
        mix_grid = QGridLayout()
        mix_grid.setSpacing(10)
        mix_grid.setContentsMargins(0, 0, 0, 0)
        self._mixed_doc_cards = {}
        for idx_m, (m_code, m_title, m_desc) in enumerate(mix_specs):
            m_card = MixedDocCard(m_code, m_title, m_desc, max_count=20)
            m_card.count_changed.connect(self._on_mixed_card_count_changed)
            self._mixed_doc_cards[m_code] = m_card
            mix_grid.addWidget(m_card, idx_m // 3, idx_m % 3)
        for c_i in range(3):
            mix_grid.setColumnStretch(c_i, 1)
        mix_lay.addLayout(mix_grid)

        self._frame_mix_comp = QFrame()
        self._frame_mix_comp.setObjectName("frame_mix_comp")
        comp_lay = QHBoxLayout(self._frame_mix_comp)
        comp_lay.setContentsMargins(12, 8, 12, 8)
        comp_lay.setSpacing(8)
        self._lbl_mix_comp_title = QLabel("Composición del Lote Mixto:")
        self._lbl_mix_comp_title.setProperty("role", "fieldLabel")
        comp_lay.addWidget(self._lbl_mix_comp_title)

        self._mix_chips_host = QWidget()
        self._mix_chips_host.setStyleSheet("background: transparent; border: none;")
        self._mix_chips_lay = QHBoxLayout(self._mix_chips_host)
        self._mix_chips_lay.setContentsMargins(0, 0, 0, 0)
        self._mix_chips_lay.setSpacing(6)
        comp_lay.addWidget(self._mix_chips_host, 1)

        self._lbl_mix_total = QLabel("0 / 50")
        self._lbl_mix_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        comp_lay.addWidget(self._lbl_mix_total)
        mix_lay.addWidget(self._frame_mix_comp)

        self._step2_mixed_container.setVisible(False)
        root_outer.addWidget(self._step2_mixed_container)
        return w

    # ── PASO 3 ────────────────────────────────────────────────────────────────
    def _build_step3_content(self) -> QWidget:
        w = QWidget()
        w.setObjectName("batch_step3_content")
        w.setStyleSheet("QWidget#batch_step3_content { background: transparent; }")

        grid = QVBoxLayout(w)
        grid.setSpacing(14)
        grid.setContentsMargins(0, 0, 0, 0)

        # Fila 1: Parámetros principales (1x4 en STANDARD/ULTRAWIDE, 2x2 en COMPACT)
        self._step3_params_grid = QGridLayout()
        self._step3_params_grid.setHorizontalSpacing(14)
        self._step3_params_grid.setVerticalSpacing(12)
        self._step3_params_grid.setContentsMargins(0, 0, 0, 0)

        self._w_param_cliente = QWidget()
        self._w_param_cliente.setStyleSheet("background: transparent;")
        col_cliente = QVBoxLayout(self._w_param_cliente)
        col_cliente.setContentsMargins(0, 0, 0, 0)
        col_cliente.setSpacing(6)
        col_cliente.addWidget(_field_label("Cliente / Razón Social", required=True))
        self.cmb_cliente = QComboBox()
        self.cmb_cliente.setView(QListView())
        self.cmb_cliente.setMinimumWidth(0)
        self.cmb_cliente.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmb_cliente.setEditable(True)
        self.cmb_cliente.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_cliente.setPlaceholderText("— Selecciona un cliente —")
        self.cmb_cliente.currentIndexChanged.connect(self._on_cliente_changed)
        self.cmb_cliente.editTextChanged.connect(self._on_cliente_text_edited)
        col_cliente.addWidget(self.cmb_cliente)

        self._w_param_sucursal = QWidget()
        self._w_param_sucursal.setStyleSheet("background: transparent;")
        col_sucursal = QVBoxLayout(self._w_param_sucursal)
        col_sucursal.setContentsMargins(0, 0, 0, 0)
        col_sucursal.setSpacing(6)
        col_sucursal.addWidget(_field_label("Sucursal / Planta", required=True))
        self.cmb_sucursal = QComboBox()
        self.cmb_sucursal.setView(QListView())
        self.cmb_sucursal.setMinimumWidth(0)
        self.cmb_sucursal.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmb_sucursal.setEditable(False)
        self.cmb_sucursal.setEnabled(False)
        self.cmb_sucursal.currentIndexChanged.connect(self._on_sucursal_changed)
        col_sucursal.addWidget(self.cmb_sucursal)

        self._w_param_tecnico = QWidget()
        self._w_param_tecnico.setStyleSheet("background: transparent;")
        col_tec = QVBoxLayout(self._w_param_tecnico)
        col_tec.setContentsMargins(0, 0, 0, 0)
        col_tec.setSpacing(6)
        col_tec.addWidget(_field_label("Técnico Asignado", required=True))
        self.cmb_tecnico = QComboBox()
        self.cmb_tecnico.setView(QListView())
        self.cmb_tecnico.setMinimumWidth(0)
        self.cmb_tecnico.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmb_tecnico.setPlaceholderText("— Selecciona técnico —")
        self.cmb_tecnico.currentIndexChanged.connect(self._on_params_changed)
        col_tec.addWidget(self.cmb_tecnico)

        self._w_param_vendedor = QWidget()
        self._w_param_vendedor.setStyleSheet("background: transparent;")
        col_vend = QVBoxLayout(self._w_param_vendedor)
        col_vend.setContentsMargins(0, 0, 0, 0)
        col_vend.setSpacing(6)
        _vend_hdr = QHBoxLayout()
        _vend_hdr.setContentsMargins(0, 0, 0, 0)
        _vend_hdr.setSpacing(6)
        _vend_hdr.addWidget(_field_label("Vendedor Solicitante", required=True))
        self._lbl_vendedor_hint = QLabel("Uso interno · No aparece en el PDF")
        self._lbl_vendedor_hint.setProperty("role", "hint")
        self._lbl_vendedor_hint.setStyleSheet("font-size: 10px;")
        _vend_hdr.addStretch()
        _vend_hdr.addWidget(self._lbl_vendedor_hint)
        col_vend.addLayout(_vend_hdr)
        self.cmb_vendedor = QComboBox()
        self.cmb_vendedor.setView(QListView())
        self.cmb_vendedor.setMinimumWidth(0)
        self.cmb_vendedor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmb_vendedor.setToolTip("Uso interno · No aparece en el PDF")
        try:
            from services.dashboard_vendedores_service import VENDEDORES_NOMBRES
            for _vn in VENDEDORES_NOMBRES:
                self.cmb_vendedor.addItem(_vn, _vn)
        except Exception:
            for _vn in ("César Colín", "Iván Colín", "Jessica Colín", "Dulce Arias"):
                self.cmb_vendedor.addItem(_vn, _vn)
        self._preseleccionar_vendedor_default()
        self.cmb_vendedor.currentIndexChanged.connect(self._on_params_changed)
        col_vend.addWidget(self.cmb_vendedor)

        try:
            from ui.responsive import ResponsiveProfile, responsive_manager
            _init_cmp = responsive_manager.current_profile == ResponsiveProfile.COMPACT
        except Exception:
            _init_cmp = False
        self._reflow_step3_params_grid(_init_cmp)
        grid.addLayout(self._step3_params_grid)

        # ── Fila Correo del Cliente (opcional en oficina — se precarga automáticamente en la tablet) ──
        self._frame_correo_cliente = QFrame()
        self._frame_correo_cliente.setObjectName("frame_correo_cliente")
        self._frame_correo_cliente.setProperty("subCard", True)
        _correo_vlay = QVBoxLayout(self._frame_correo_cliente)
        _correo_vlay.setContentsMargins(14, 10, 14, 10)
        _correo_vlay.setSpacing(6)

        _correo_top = QHBoxLayout()
        _correo_top.setContentsMargins(0, 0, 0, 0)
        _correo_top.setSpacing(12)
        _correo_top.addWidget(_field_label("Correo del Cliente (se precargará en la tablet)"))
        _lbl_correo_sub = QLabel("Opcional en oficina · Obligatorio en tablet antes de firmar")
        _lbl_correo_sub.setProperty("role", "hint")
        _lbl_correo_sub.setWordWrap(True)
        _lbl_correo_sub.setMinimumWidth(0)
        _correo_top.addStretch()
        _correo_top.addWidget(_lbl_correo_sub)
        _correo_vlay.addLayout(_correo_top)

        self.le_correo_cliente = QLineEdit()
        self.le_correo_cliente.setPlaceholderText("cliente@empresa.com (puedes separar varios con coma o tocar un correo frecuente)")
        self._correo_completer_model = QStringListModel([])
        self._correo_completer = QCompleter(self._correo_completer_model, self)
        self._correo_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._correo_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.le_correo_cliente.setCompleter(self._correo_completer)
        _correo_vlay.addWidget(self.le_correo_cliente)

        self._correos_chips_container = QWidget()
        self._correos_chips_container.setStyleSheet("background: transparent; border: none;")
        self._correos_chips_lay = QHBoxLayout(self._correos_chips_container)
        self._correos_chips_lay.setContentsMargins(0, 2, 0, 0)
        self._correos_chips_lay.setSpacing(6)
        self._correos_chips_container.setVisible(False)
        _correo_vlay.addWidget(self._correos_chips_container)

        grid.addWidget(self._frame_correo_cliente)

        # ── Bloque condicional OSOCC: Destino + Cantidad de Celdas (1..50) + Base opcional ──
        self._frame_osocc_destino = QFrame()
        self._frame_osocc_destino.setObjectName("frame_osocc_destino")
        self._frame_osocc_destino.setProperty("subCard", True)
        _osocc_vlay = QVBoxLayout(self._frame_osocc_destino)
        _osocc_vlay.setContentsMargins(14, 10, 14, 10)
        _osocc_vlay.setSpacing(10)

        _osocc_dest_lay = QHBoxLayout()
        _osocc_dest_lay.setSpacing(16)

        _col_dest_sel = QVBoxLayout()
        _col_dest_sel.setSpacing(4)
        _col_dest_sel.addWidget(_field_label("Destino de la Celda (OSOCC)", required=True))
        self.cmb_osocc_destino = QComboBox()
        self.cmb_osocc_destino.addItems(["Stock / Taller Interno", "Cliente"])
        self.cmb_osocc_destino.setFixedWidth(220)
        self.cmb_osocc_destino.currentIndexChanged.connect(self._on_osocc_destino_changed)
        _col_dest_sel.addWidget(self.cmb_osocc_destino)
        _osocc_dest_lay.addLayout(_col_dest_sel)

        _col_dest_nom = QVBoxLayout()
        _col_dest_nom.setSpacing(4)
        _col_dest_nom.addWidget(_field_label("Cliente / Destino en PDF (Editable)"))
        self.le_osocc_cliente_destino = QLineEdit("Básculas PESA - Laboratorio de Celdas")
        self.le_osocc_cliente_destino.setPlaceholderText("Básculas PESA - Laboratorio de Celdas / Stock / Taller Básculas PESA")
        self.le_osocc_cliente_destino.textChanged.connect(self._on_params_changed)
        _col_dest_nom.addWidget(self.le_osocc_cliente_destino)
        _osocc_dest_lay.addLayout(_col_dest_nom, stretch=1)

        _col_cant_celdas = QVBoxLayout()
        _col_cant_celdas.setSpacing(4)
        _col_cant_celdas.addWidget(_field_label("Cantidad de Celdas en el Formato", required=True))
        self.spn_osocc_cantidad_celdas = QSpinBox()
        self.spn_osocc_cantidad_celdas.setRange(1, 50)
        self.spn_osocc_cantidad_celdas.setValue(1)
        self.spn_osocc_cantidad_celdas.setSuffix(" celda(s)")
        self.spn_osocc_cantidad_celdas.setFixedWidth(155)
        self.spn_osocc_cantidad_celdas.setToolTip(
            "Todas las celdas configuradas se agruparán dentro de UN solo folio y UN solo PDF."
        )
        self.spn_osocc_cantidad_celdas.valueChanged.connect(self._on_params_changed)
        _col_cant_celdas.addWidget(self.spn_osocc_cantidad_celdas)
        _osocc_dest_lay.addLayout(_col_cant_celdas)
        _osocc_vlay.addLayout(_osocc_dest_lay)

        _lbl_base_cel = QLabel("Datos base de las celdas (opcional — se precargan en las N celdas)")
        _lbl_base_cel.setProperty("role", "hint")
        _osocc_vlay.addWidget(_lbl_base_cel)

        _osocc_base_lay = QHBoxLayout()
        _osocc_base_lay.setSpacing(12)
        _col_bm = QVBoxLayout()
        _col_bm.setSpacing(3)
        _col_bm.addWidget(_field_label("Marca Base"))
        self.le_osocc_base_marca = QLineEdit()
        self.le_osocc_base_marca.setPlaceholderText("Ej. Rice Lake, Mettler")
        self.le_osocc_base_marca.textChanged.connect(self._on_params_changed)
        _col_bm.addWidget(self.le_osocc_base_marca)
        _osocc_base_lay.addLayout(_col_bm, stretch=1)

        _col_bmod = QVBoxLayout()
        _col_bmod.setSpacing(3)
        _col_bmod.addWidget(_field_label("Modelo Base"))
        self.le_osocc_base_modelo = QLineEdit()
        self.le_osocc_base_modelo.setPlaceholderText("Ej. RL75058, 0782")
        self.le_osocc_base_modelo.textChanged.connect(self._on_params_changed)
        _col_bmod.addWidget(self.le_osocc_base_modelo)
        _osocc_base_lay.addLayout(_col_bmod, stretch=1)

        _col_bcap = QVBoxLayout()
        _col_bcap.setSpacing(3)
        _col_bcap.addWidget(_field_label("Capacidad Indiv."))
        _cap_unit_row = QHBoxLayout()
        _cap_unit_row.setSpacing(6)
        self.le_osocc_base_capacidad = QLineEdit()
        self.le_osocc_base_capacidad.setPlaceholderText("Ej. 30000")
        self.le_osocc_base_capacidad.textChanged.connect(self._on_params_changed)
        self.cmb_osocc_base_unidad = QComboBox()
        self.cmb_osocc_base_unidad.addItems(["kg", "lb", "t"])
        self.cmb_osocc_base_unidad.setFixedWidth(72)
        self.cmb_osocc_base_unidad.currentIndexChanged.connect(self._on_params_changed)
        _cap_unit_row.addWidget(self.le_osocc_base_capacidad, stretch=1)
        _cap_unit_row.addWidget(self.cmb_osocc_base_unidad)
        _col_bcap.addLayout(_cap_unit_row)
        _osocc_base_lay.addLayout(_col_bcap, stretch=1)
        _osocc_vlay.addLayout(_osocc_base_lay)

        self._frame_osocc_destino.setVisible(False)
        grid.addWidget(self._frame_osocc_destino)

        # ── Bloque condicional OSOI / OSOCS: Origen + Cantidad de Equipos + Base ──
        self._frame_obs_equipo_destino = QFrame()
        self._frame_obs_equipo_destino.setObjectName("frame_obs_equipo_destino")
        self._frame_obs_equipo_destino.setProperty("subCard", True)
        _obseq_vlay = QVBoxLayout(self._frame_obs_equipo_destino)
        _obseq_vlay.setContentsMargins(14, 10, 14, 10)
        _obseq_vlay.setSpacing(10)

        _obseq_top = QHBoxLayout()
        _obseq_top.setSpacing(16)
        _col_oe_orig = QVBoxLayout()
        _col_oe_orig.setSpacing(4)
        self._lbl_obs_eq_orig = _field_label("Origen del Equipo", required=True)
        _col_oe_orig.addWidget(self._lbl_obs_eq_orig)
        self.cmb_obs_equipo_origen = QComboBox()
        self.cmb_obs_equipo_origen.addItems(["Cliente", "Stock / Laboratorio"])
        self.cmb_obs_equipo_origen.setFixedWidth(210)
        self.cmb_obs_equipo_origen.currentIndexChanged.connect(self._on_obs_equipo_origen_changed)
        _col_oe_orig.addWidget(self.cmb_obs_equipo_origen)
        _obseq_top.addLayout(_col_oe_orig)

        _col_oe_dest = QVBoxLayout()
        _col_oe_dest.setSpacing(4)
        _col_oe_dest.addWidget(_field_label("Cliente / Destino en PDF (Editable)"))
        self.le_obs_equipo_cliente_destino = QLineEdit()
        self.le_obs_equipo_cliente_destino.setPlaceholderText("Nombre del cliente o Stock / Laboratorio Interno")
        self.le_obs_equipo_cliente_destino.textChanged.connect(self._on_params_changed)
        _col_oe_dest.addWidget(self.le_obs_equipo_cliente_destino)
        _obseq_top.addLayout(_col_oe_dest, stretch=1)

        _col_oe_cant = QVBoxLayout()
        _col_oe_cant.setSpacing(4)
        self._lbl_obs_eq_cant = _field_label("Equipos en este Folio", required=True)
        _col_oe_cant.addWidget(self._lbl_obs_eq_cant)
        self.spn_obs_equipo_cantidad = QSpinBox()
        self.spn_obs_equipo_cantidad.setRange(1, 50)
        self.spn_obs_equipo_cantidad.setValue(1)
        self.spn_obs_equipo_cantidad.setSuffix(" equipo(s)")
        self.spn_obs_equipo_cantidad.setFixedWidth(165)
        self.spn_obs_equipo_cantidad.valueChanged.connect(self._on_params_changed)
        _col_oe_cant.addWidget(self.spn_obs_equipo_cantidad)
        _obseq_top.addLayout(_col_oe_cant)
        _obseq_vlay.addLayout(_obseq_top)

        _obseq_base = QHBoxLayout()
        _obseq_base.setSpacing(12)
        _col_obm = QVBoxLayout(); _col_obm.setSpacing(3)
        _col_obm.addWidget(_field_label("Marca Base (opcional)"))
        self.le_obs_equipo_base_marca = QLineEdit()
        self.le_obs_equipo_base_marca.setPlaceholderText("Ej. Rice Lake, Mettler Toledo")
        _col_obm.addWidget(self.le_obs_equipo_base_marca)
        _obseq_base.addLayout(_col_obm, stretch=1)

        _col_obmod = QVBoxLayout(); _col_obmod.setSpacing(3)
        _col_obmod.addWidget(_field_label("Modelo Base (opcional)"))
        self.le_obs_equipo_base_modelo = QLineEdit()
        self.le_obs_equipo_base_modelo.setPlaceholderText("Ej. 920i / JB4SS")
        _col_obmod.addWidget(self.le_obs_equipo_base_modelo)
        _obseq_base.addLayout(_col_obmod, stretch=1)

        _col_obref = QVBoxLayout(); _col_obref.setSpacing(3)
        _col_obref.addWidget(_field_label("Referencia / Orden (opcional)"))
        self.le_obs_equipo_referencia = QLineEdit()
        self.le_obs_equipo_referencia.setPlaceholderText("Ej. OS-26-XXX")
        _col_obref.addWidget(self.le_obs_equipo_referencia)
        _obseq_base.addLayout(_col_obref, stretch=1)
        _obseq_vlay.addLayout(_obseq_base)

        self._frame_obs_equipo_destino.setVisible(False)
        grid.addWidget(self._frame_obs_equipo_destino)

        # Fila 1b: Tipo de Servicio y Tipo de Instrumento
        # Se oculta para documentos RE (no aplica)
        self._widget_row_tipo_serv = QWidget()
        _row1b_lay = QHBoxLayout(self._widget_row_tipo_serv)
        _row1b_lay.setContentsMargins(0, 0, 0, 0)
        _row1b_lay.setSpacing(16)

        col_tipo_serv = QVBoxLayout()
        col_tipo_serv.setSpacing(6)
        col_tipo_serv.addWidget(_field_label("Tipo de Servicio", required=True))
        self.cmb_tipo_servicio = QComboBox()
        self.cmb_tipo_servicio.setView(QListView())
        self.cmb_tipo_servicio.setMinimumWidth(220)
        self.cmb_tipo_servicio.setPlaceholderText("— Selecciona el tipo de servicio —")
        self.cmb_tipo_servicio.currentIndexChanged.connect(self._on_params_changed)
        self.cmb_tipo_servicio.currentIndexChanged.connect(self._on_tipo_servicio_changed)
        col_tipo_serv.addWidget(self.cmb_tipo_servicio)
        _row1b_lay.addLayout(col_tipo_serv, stretch=2)

        grid.addWidget(self._widget_row_tipo_serv)

        # Fila Extra: Excentricidad (se oculta para RE)
        self._widget_row_exc = QWidget()
        _row_exc_lay = QHBoxLayout(self._widget_row_exc)
        _row_exc_lay.setContentsMargins(0, 0, 0, 0)
        _row_exc_lay.setSpacing(16)



        col_exactitud = QVBoxLayout()
        col_exactitud.setSpacing(6)
        col_exactitud.addWidget(_field_label("Puntos de Exactitud"))
        self.cmb_puntos_exactitud = QComboBox()
        self.cmb_puntos_exactitud.addItems(["3", "4", "5", "6", "7", "8", "9", "10"])
        self.cmb_puntos_exactitud.setCurrentText("5")
        self.cmb_puntos_exactitud.currentIndexChanged.connect(self._on_params_changed)
        # Propagar valor global a todas las tarjetas al cambiar
        self.cmb_puntos_exactitud.currentIndexChanged.connect(self._on_puntos_exactitud_changed)
        self.cmb_puntos_exactitud.setFixedWidth(100)
        col_exactitud.addWidget(self.cmb_puntos_exactitud)
        _row_exc_lay.addLayout(col_exactitud)

        col_puntos_apoyo = QVBoxLayout()
        col_puntos_apoyo.setSpacing(6)
        col_puntos_apoyo.addWidget(_field_label("Puntos de Apoyo"))
        self.cmb_puntos_apoyo = QComboBox()
        self.cmb_puntos_apoyo.addItems(["", "1", "3", "4", "5", "6", "8", "Libre"])
        self.cmb_puntos_apoyo.setCurrentText("5")  # Por default 5 para plataforma / piso
        self.cmb_puntos_apoyo.setFixedWidth(100)
        col_puntos_apoyo.addWidget(self.cmb_puntos_apoyo)
        _row_exc_lay.addLayout(col_puntos_apoyo)

        _row_exc_lay.addStretch()
        grid.addWidget(self._widget_row_exc)



        # ── Bloque condicional: Tipo de Estructura para Revisión de Báscula (RE) ────
        self._frame_re_estructura = QFrame()
        self._frame_re_estructura.setObjectName("frame_re_estructura")
        self._frame_re_estructura.setProperty("subCard", True)
        _re_vlay = QVBoxLayout(self._frame_re_estructura)
        _re_vlay.setContentsMargins(14, 12, 14, 12)
        _re_vlay.setSpacing(10)

        _lbl_re_sec = QLabel("Información de Estructura (Revisión de Báscula)")
        _lbl_re_sec.setProperty("role", "subSectionTitle")
        _re_vlay.addWidget(_lbl_re_sec)

        _re_row = QHBoxLayout()
        _re_row.setSpacing(16)

        _col_estr = QVBoxLayout()
        _col_estr.setSpacing(6)
        _col_estr.addWidget(_field_label("Tipo de Estructura"))
        self.cmb_tipo_estructura = QComboBox()
        self.cmb_tipo_estructura.addItems(["Camionera", "Plataforma", "Tolva / Tanque"])
        self.cmb_tipo_estructura.setFixedWidth(200)
        self.cmb_tipo_estructura.currentIndexChanged.connect(self._on_tipo_estructura_changed)
        self.cmb_tipo_estructura.currentIndexChanged.connect(self._on_params_changed)
        _col_estr.addWidget(self.cmb_tipo_estructura)
        _re_row.addLayout(_col_estr)

        # Sub-bloque Camionera: Instalación + N° Secciones (se oculta para otros tipos)
        self._widget_camionera_extra = QWidget()
        self._widget_camionera_extra.setStyleSheet("background: transparent;")
        _cam_lay = QHBoxLayout(self._widget_camionera_extra)
        _cam_lay.setContentsMargins(0, 0, 0, 0)
        _cam_lay.setSpacing(16)

        _col_inst = QVBoxLayout()
        _col_inst.setSpacing(6)
        _col_inst.addWidget(_field_label("Instalación"))
        self.cmb_instalacion_camionera = QComboBox()
        self.cmb_instalacion_camionera.addItems(["Rampa", "Fosa"])
        self.cmb_instalacion_camionera.setFixedWidth(140)
        self.cmb_instalacion_camionera.currentIndexChanged.connect(self._on_params_changed)
        _col_inst.addWidget(self.cmb_instalacion_camionera)
        _cam_lay.addLayout(_col_inst)

        _col_secc = QVBoxLayout()
        _col_secc.setSpacing(6)
        _col_secc.addWidget(_field_label("N° de Secciones"))
        self.spn_secciones_camionera = QSpinBox()
        self.spn_secciones_camionera.setRange(2, 5)
        self.spn_secciones_camionera.setValue(2)
        self.spn_secciones_camionera.setSuffix("  secc.")
        self.spn_secciones_camionera.setFixedWidth(120)
        self.spn_secciones_camionera.valueChanged.connect(self._on_params_changed)
        _col_secc.addWidget(self.spn_secciones_camionera)
        _cam_lay.addLayout(_col_secc)

        _re_row.addWidget(self._widget_camionera_extra)
        _re_row.addStretch()
        _re_vlay.addLayout(_re_row)

        # ── Ubicación del Indicador ──────────────────────────────────────────────
        _ub_row = QHBoxLayout()
        _ub_row.setSpacing(16)
        _col_ub = QVBoxLayout(); _col_ub.setSpacing(6)
        _col_ub.addWidget(_field_label("Ubicación del Indicador"))
        self.cmb_ubicacion_indicador = QComboBox()
        self.cmb_ubicacion_indicador.addItems([
            "Manual (Dibujo del Técnico)",
            "Derecha",
            "Izquierda",
            "Centro / Superior",
        ])
        self.cmb_ubicacion_indicador.setFixedWidth(220)
        self.cmb_ubicacion_indicador.setToolTip(
            "Manual: deja el espacio en blanco para que el técnico dibuje.\n"
            "Derecha / Izquierda / Centro: imprime la caja INDICADOR en el PDF."
        )
        self.cmb_ubicacion_indicador.currentIndexChanged.connect(self._on_params_changed)
        _col_ub.addWidget(self.cmb_ubicacion_indicador)
        _ub_row.addLayout(_col_ub)
        _ub_row.addStretch()
        _re_vlay.addLayout(_ub_row)

        # ── Sub-bloque 2: Indicador e Instrumento ────────────────────────────────
        _re_vlay.addWidget(_sep())
        _lbl_sep2 = QLabel("Indicador e Instrumento")
        _lbl_sep2.setProperty("role", "subSectionTitle")
        _re_vlay.addWidget(_lbl_sep2)

        _ind_row1 = QHBoxLayout(); _ind_row1.setSpacing(12)
        for _attr, _lbl, _w in [
            ("le_ind_marca",  "Marca Indicador",  150),
            ("le_ind_modelo", "Modelo Indicador", 170),
            ("le_ind_serie",  "N° de Serie",      130),
            ("le_ind_id",     "ID Indicador",     120),
        ]:
            _cv = QVBoxLayout(); _cv.setSpacing(4)
            _cv.addWidget(_field_label(_lbl))
            _le = QLineEdit(); _le.setPlaceholderText("—"); _le.setFixedWidth(_w)
            setattr(self, _attr, _le)
            _cv.addWidget(_le); _ind_row1.addLayout(_cv)
        _ind_row1.addStretch()
        _re_vlay.addLayout(_ind_row1)

        _ind_row2 = QHBoxLayout(); _ind_row2.setSpacing(12)
        for _attr, _lbl, _w in [
            ("le_cap_maxima", "Capacidad Máxima",    160),
            ("le_div_minima", "División Mínima (d)", 160),
        ]:
            _cv = QVBoxLayout(); _cv.setSpacing(4)
            _cv.addWidget(_field_label(_lbl))
            _le = QLineEdit(); _le.setPlaceholderText("—"); _le.setFixedWidth(_w)
            setattr(self, _attr, _le)
            _cv.addWidget(_le); _ind_row2.addLayout(_cv)
        _ind_row2.addStretch()
        _re_vlay.addLayout(_ind_row2)

        # ── Sub-bloque 3: Configuración de Celdas de Carga ─────────────────────
        _re_vlay.addWidget(_sep())
        _lbl_sep3 = QLabel("Celdas de Carga")
        _lbl_sep3.setProperty("role", "subSectionTitle")
        _re_vlay.addWidget(_lbl_sep3)

        _row_homo = QHBoxLayout(); _row_homo.setSpacing(12)
        _cv_homo = QVBoxLayout(); _cv_homo.setSpacing(4)
        _cv_homo.addWidget(_field_label("¿Todas las celdas son de la misma marca/modelo?"))
        self.cmb_celdas_homogeneas = QComboBox()
        self.cmb_celdas_homogeneas.addItems(["SÍ — Homogéneas", "NO — Mixtas (2 grupos)"])
        self.cmb_celdas_homogeneas.setFixedWidth(240)
        self.cmb_celdas_homogeneas.currentIndexChanged.connect(self._on_celdas_homogeneas_changed)
        _cv_homo.addWidget(self.cmb_celdas_homogeneas)
        _row_homo.addLayout(_cv_homo); _row_homo.addStretch()
        _re_vlay.addLayout(_row_homo)

        # Grupo A — siempre visible
        _lbl_ga = QLabel("Grupo A — Celdas")
        _lbl_ga.setProperty("role", "subSectionTitle")
        _re_vlay.addWidget(_lbl_ga)
        _row_ga = QHBoxLayout(); _row_ga.setSpacing(12)
        for _attr, _lbl, _w in [
            ("le_celda_a_marca",     "Marca",     130),
            ("le_celda_a_modelo",    "Modelo",    170),
            ("le_celda_a_capacidad", "Capacidad", 120),
        ]:
            _cv = QVBoxLayout(); _cv.setSpacing(4)
            _cv.addWidget(_field_label(_lbl))
            _le = QLineEdit(); _le.setPlaceholderText("—"); _le.setFixedWidth(_w)
            setattr(self, _attr, _le); _cv.addWidget(_le); _row_ga.addLayout(_cv)
        _cv_cnt_a = QVBoxLayout(); _cv_cnt_a.setSpacing(4)
        _cv_cnt_a.addWidget(_field_label("Cantidad"))
        self.spn_celda_a_cantidad = QSpinBox()
        self.spn_celda_a_cantidad.setRange(1, 20); self.spn_celda_a_cantidad.setValue(4)
        self.spn_celda_a_cantidad.setFixedWidth(90)
        _cv_cnt_a.addWidget(self.spn_celda_a_cantidad); _row_ga.addLayout(_cv_cnt_a)
        _row_ga.addStretch(); _re_vlay.addLayout(_row_ga)

        # Grupo B — visible solo si mixtas
        self._widget_grupo_b = QWidget()
        self._widget_grupo_b.setStyleSheet("background: transparent;")
        _gb_vlay = QVBoxLayout(self._widget_grupo_b)
        _gb_vlay.setContentsMargins(0, 0, 0, 0); _gb_vlay.setSpacing(4)
        _lbl_gb = QLabel("Grupo B — Celdas (Mixtas)")
        _lbl_gb.setProperty("role", "errorText")
        _gb_vlay.addWidget(_lbl_gb)
        _row_gb = QHBoxLayout(); _row_gb.setSpacing(12)
        for _attr, _lbl, _w in [
            ("le_celda_b_marca",     "Marca",     130),
            ("le_celda_b_modelo",    "Modelo",    170),
            ("le_celda_b_capacidad", "Capacidad", 120),
        ]:
            _cv = QVBoxLayout(); _cv.setSpacing(4)
            _cv.addWidget(_field_label(_lbl))
            _le = QLineEdit(); _le.setPlaceholderText("—"); _le.setFixedWidth(_w)
            setattr(self, _attr, _le); _cv.addWidget(_le); _row_gb.addLayout(_cv)
        _cv_cnt_b = QVBoxLayout(); _cv_cnt_b.setSpacing(4)
        _cv_cnt_b.addWidget(_field_label("Cantidad"))
        self.spn_celda_b_cantidad = QSpinBox()
        self.spn_celda_b_cantidad.setRange(1, 20); self.spn_celda_b_cantidad.setValue(2)
        self.spn_celda_b_cantidad.setFixedWidth(90)
        _cv_cnt_b.addWidget(self.spn_celda_b_cantidad); _row_gb.addLayout(_cv_cnt_b)
        _row_gb.addStretch(); _gb_vlay.addLayout(_row_gb)
        _re_vlay.addWidget(self._widget_grupo_b)
        self._widget_grupo_b.setVisible(False)

        grid.addWidget(self._frame_re_estructura)
        self._frame_re_estructura.setVisible(False)

        # Fila 2: Cantidad + Fecha
        row2 = QHBoxLayout()
        row2.setSpacing(16)

        col_cant = QVBoxLayout()
        self._widget_col_cant = QWidget()
        self._widget_col_cant.setStyleSheet("background: transparent;")
        col_cant = QVBoxLayout(self._widget_col_cant)
        col_cant.setContentsMargins(0, 0, 0, 0)
        col_cant.setSpacing(6)
        col_cant.addWidget(_field_label("Cantidad de Formatos", required=True))
        self.spn_cantidad = QSpinBox()
        self.spin_cantidad = self.spn_cantidad
        self.spn_cantidad.setRange(1, 50)
        self.spn_cantidad.setValue(1)
        self.spn_cantidad.setSuffix("  formato(s)")
        self.spn_cantidad.setFixedWidth(180)
        self.spn_cantidad.valueChanged.connect(self._on_params_changed)
        # Actualizar el rango de folios en tiempo real al cambiar la cantidad
        self.spn_cantidad.valueChanged.connect(self._actualizar_resumen)
        col_cant.addWidget(self.spn_cantidad)
        row2.addWidget(self._widget_col_cant)

        col_fecha = QVBoxLayout()
        col_fecha.setSpacing(6)
        col_fecha.addWidget(_field_label("Fecha de los Formatos", required=True))
        self.dte_fecha = QDateEdit()
        self.dte_fecha.setCalendarPopup(True)
        self.dte_fecha.setDate(QDate.currentDate())
        self.dte_fecha.setDisplayFormat("dd / MM / yyyy")
        self.dte_fecha.setFixedWidth(180)
        self.dte_fecha.dateChanged.connect(self._on_params_changed)
        col_fecha.addWidget(self.dte_fecha)
        row2.addLayout(col_fecha)

        row2.addStretch()
        grid.addLayout(row2)

        # Fila 3: Observaciones del Servicio
        col_obs = QVBoxLayout()
        col_obs.setSpacing(6)

        obs_header = QHBoxLayout()
        obs_header.addWidget(_field_label("Observaciones del Servicio"))
        lbl_obs_hint = QLabel("(opcional — visible en app del técnico y en BD)")
        lbl_obs_hint.setProperty("role", "hint")
        obs_header.addWidget(lbl_obs_hint)
        obs_header.addStretch()
        col_obs.addLayout(obs_header)

        self.txt_observaciones = QTextEdit()
        self.txt_observaciones.setPlaceholderText(
            "Ej: Se reemplaza el 1100a por otro tanque y se recalibran celdas de carga. "
            "Falla en celda Nº3 — pendiente revisión. Equipo requiere limpieza de display."
        )
        self.txt_observaciones.setMinimumHeight(80)
        self.txt_observaciones.setMaximumHeight(120)
        col_obs.addWidget(self.txt_observaciones)
        grid.addLayout(col_obs)

        # ── Sección de equipos por lote (se oculta para RE) ──────────────────
        # Envuelta en QWidget para poder ocultarla cuando tipo_doc == "RE"
        self._widget_equipos_section = QWidget()
        self._widget_equipos_section.setStyleSheet("background: transparent;")
        _eq_vlay = QVBoxLayout(self._widget_equipos_section)
        _eq_vlay.setContentsMargins(0, 0, 0, 0)
        _eq_vlay.setSpacing(10)

        equipo_header = QHBoxLayout()
        lbl_equipo_sec = _field_label("Datos del Instrumento por Equipo")
        equipo_header.addWidget(lbl_equipo_sec)
        lbl_equipo_hint = QLabel("(todos los campos son opcionales — el técnico puede completarlos en campo)")
        lbl_equipo_hint.setProperty("role", "hint")
        lbl_equipo_hint.setWordWrap(True)
        lbl_equipo_hint.setMinimumWidth(0)
        equipo_header.addWidget(lbl_equipo_hint, stretch=1)
        self._btn_seleccionar_basculas = QPushButton("Seleccionar básculas del cliente (0 registradas)")
        self._btn_seleccionar_basculas.setProperty("variant", "secondary")
        self._btn_seleccionar_basculas.setFixedHeight(32)
        self._btn_seleccionar_basculas.setEnabled(False)
        self._btn_seleccionar_basculas.clicked.connect(self._on_seleccionar_basculas_lote)
        equipo_header.addWidget(self._btn_seleccionar_basculas)
        _eq_vlay.addLayout(equipo_header)

        # Contenedor dinámico de tarjetas de equipo
        self._equipos_container = QVBoxLayout()
        self._equipos_container.setSpacing(10)
        self._equipos_container.setContentsMargins(0, 0, 0, 0)
        _eq_vlay.addLayout(self._equipos_container)
        grid.addWidget(self._widget_equipos_section)

        # Inicializar con 1 tarjeta de equipo
        self._update_equipos_section(1)

        # Conectar cambio de cantidad → actualizar tarjetas
        self.spn_cantidad.valueChanged.connect(self._update_equipos_section)

        # ── Bloque exclusivo RMA: Tabla de ítems (Refacciones / Materiales) ────────
        self._frame_rma_items = QFrame()
        self._frame_rma_items.setObjectName("frame_rma_items")
        self._frame_rma_items.setProperty("subCard", True)
        _rma_vlay = QVBoxLayout(self._frame_rma_items)
        _rma_vlay.setContentsMargins(14, 12, 14, 12)
        _rma_vlay.setSpacing(10)

        _lbl_rma_sec = QLabel("Partidas / Refacciones a Entregar")
        _lbl_rma_sec.setProperty("role", "subSectionTitle")
        _rma_vlay.addWidget(_lbl_rma_sec)

        # Cabecera de la tabla de ítems
        _rma_hdr = QWidget()
        _rma_hdr.setStyleSheet("background: #1C1C1C; border-radius: 6px;")
        _rma_hdr_lay = QHBoxLayout(_rma_hdr)
        _rma_hdr_lay.setContentsMargins(8, 6, 8, 6)
        _rma_hdr_lay.setSpacing(0)
        for _col_lbl, _col_stretch in [
            ("CANTIDAD", 1), ("N° DE PARTE", 2),
            ("DESCRIPCIÓN", 4), ("N° DE SERIE", 2),
        ]:
            _h = QLabel(_col_lbl)
            _h.setStyleSheet(
                "color: #FFFFFF; font-size: 10px; font-weight: 700; background: transparent;"
            )
            _h.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _rma_hdr_lay.addWidget(_h, stretch=_col_stretch)
        _rma_vlay.addWidget(_rma_hdr)

        # Contenedor dinámico de filas de ítems
        self._rma_items_container = QVBoxLayout()
        self._rma_items_container.setSpacing(4)
        self._rma_items_container.setContentsMargins(0, 0, 0, 0)
        _rma_vlay.addLayout(self._rma_items_container)
        self._rma_item_rows: list[dict] = []   # lista de dicts con los QLineEdit de cada fila

        # Botón agregar fila
        _btn_add_item = QPushButton("+  Agregar Refacción")
        _btn_add_item.setFixedHeight(32)
        _btn_add_item.setCursor(Qt.CursorShape.PointingHandCursor)
        _btn_add_item.clicked.connect(self._rma_add_item_row)
        _rma_vlay.addWidget(_btn_add_item)

        grid.addWidget(self._frame_rma_items)
        self._frame_rma_items.setVisible(False)

        # Agregar 1 fila inicial limpia RMA (visible cuando RMA esté activo)
        self._rma_add_item_row()
        if self._rma_item_rows:
            self._rma_item_rows[0]["cantidad"].setText("1")

        # ── Bloque exclusivo LV: N Básculas + Logística de Pesas Patrón ─────────────
        self._frame_lv_basculas = QFrame()
        self._frame_lv_basculas.setObjectName("frame_lv_basculas")
        self._frame_lv_basculas.setProperty("subCard", True)
        _lv_vlay = QVBoxLayout(self._frame_lv_basculas)
        _lv_vlay.setContentsMargins(16, 12, 16, 12)
        _lv_vlay.setSpacing(10)

        _lbl_lv_title = QLabel("B\u00e1sculas e Instrumentos a Levantar")
        _lbl_lv_title.setProperty("role", "subSectionTitle")
        _lv_vlay.addWidget(_lbl_lv_title)

        # Fila de control: spin + botón agregar
        _lv_ctrl = QHBoxLayout()
        _lv_ctrl.setSpacing(12)
        _lbl_cant_basc = QLabel("Cantidad de B\u00e1sculas a Levantar:")
        _lbl_cant_basc.setProperty("role", "fieldLabel")
        _lv_ctrl.addWidget(_lbl_cant_basc)
        self.spn_lv_basculas = QSpinBox()
        self.spn_lv_basculas.setRange(1, 20)
        self.spn_lv_basculas.setValue(1)
        self.spn_lv_basculas.setMinimumWidth(120)
        self.spn_lv_basculas.setToolTip("N\u00famero de b\u00e1sculas o instrumentos a levantar en este pre-visita")
        _lv_ctrl.addWidget(self.spn_lv_basculas)
        _btn_add_basc = QPushButton("+  Agregar B\u00e1scula")
        _btn_add_basc.setFixedHeight(32)
        _btn_add_basc.setCursor(Qt.CursorShape.PointingHandCursor)
        _btn_add_basc.clicked.connect(self._lv_add_bascula_row)
        _lv_ctrl.addWidget(_btn_add_basc)
        _lv_ctrl.addStretch()
        _lv_vlay.addLayout(_lv_ctrl)

        # Cabecera de tabla de básculas
        _lv_hdr = QFrame()
        _lv_hdr.setProperty("subCard", True)
        _lv_hdr_lay = QHBoxLayout(_lv_hdr)
        _lv_hdr_lay.setContentsMargins(8, 6, 8, 6)
        _lv_hdr_lay.setSpacing(0)
        for _htxt, _hstretch in [
            ("Tag / ID", 1), ("Tipo de Instrumento", 2),
            ("Marca", 1), ("Modelo", 1),
            ("N\u00b0 de Serie", 1), ("Cap. M\u00e1x.", 1),
            ("Div. M\u00edn.", 1), ("Ubicaci\u00f3n en Planta", 2),
        ]:
            _hl = QLabel(_htxt)
            _hl.setProperty("role", "fieldLabel")
            _hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _lv_hdr_lay.addWidget(_hl, stretch=_hstretch)
        _lv_vlay.addWidget(_lv_hdr)

        # Contenedor dinámico de filas de básculas
        self._lv_basculas_container = QVBoxLayout()
        self._lv_basculas_container.setSpacing(4)
        self._lv_basculas_container.setContentsMargins(0, 0, 0, 0)
        _lv_vlay.addLayout(self._lv_basculas_container)
        self._lv_bascula_rows: list[dict] = []

        # Agregar 1 fila inicial
        self._lv_add_bascula_row()
        # Conectar spinner para sincronizar filas
        self.spn_lv_basculas.valueChanged.connect(self._lv_sync_bascula_rows)

        # ── Sección Logística de Pesas Patrón ────────────────────────────────────
        _lv_vlay.addWidget(_sep())

        _lbl_log = QLabel("Log\u00edstica de Pesas Patr\u00f3n y Maniobras")
        _lbl_log.setProperty("role", "subSectionTitle")
        _lv_vlay.addWidget(_lbl_log)

        _log_row = QHBoxLayout()
        _log_row.setSpacing(12)

        _col_pesas = QVBoxLayout(); _col_pesas.setSpacing(4)
        _lbl_pesas = QLabel("Pesas Patr\u00f3n a Llevar (cantidad / tipo):")
        _lbl_pesas.setProperty("role", "fieldLabel")
        _col_pesas.addWidget(_lbl_pesas)
        self.txt_lv_pesas = QTextEdit()
        self.txt_lv_pesas.setPlaceholderText(
            "Ej: 2 masas de 500 kg OIML F2, 4 masas de 100 kg, \n"
            "Barra de 2 ton\u2026"
        )
        self.txt_lv_pesas.setMinimumHeight(70)
        self.txt_lv_pesas.setMaximumHeight(100)
        _col_pesas.addWidget(self.txt_lv_pesas)
        _log_row.addLayout(_col_pesas, stretch=1)

        _col_maniobra = QVBoxLayout(); _col_maniobra.setSpacing(4)
        _lbl_maniobra = QLabel("Acomodo, Maniobras y Condiciones de Montaje:")
        _lbl_maniobra.setProperty("role", "fieldLabel")
        _col_maniobra.addWidget(_lbl_maniobra)
        self.txt_lv_maniobra = QTextEdit()
        self.txt_lv_maniobra.setPlaceholderText(
            "Ej: Requiere montacargas de 3 ton. Acceso por puerta norte. "
            "Estibado en plataforma del proveedor\u2026"
        )
        self.txt_lv_maniobra.setMinimumHeight(70)
        self.txt_lv_maniobra.setMaximumHeight(100)
        _col_maniobra.addWidget(self.txt_lv_maniobra)
        _log_row.addLayout(_col_maniobra, stretch=1)

        _lv_vlay.addLayout(_log_row)
        grid.addWidget(self._frame_lv_basculas)
        self._frame_lv_basculas.setVisible(False)

        return w

    # ── PASO 4 ────────────────────────────────────────────────────────────────
    def _build_step4_content(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setSpacing(12)
        lay.setContentsMargins(0, 0, 0, 0)

        # Resumen de la solicitud
        self._lbl_resumen = QLabel("")
        self._lbl_resumen.setWordWrap(True)
        self._lbl_resumen.setTextFormat(Qt.TextFormat.RichText)
        self._lbl_resumen.setStyleSheet("font-size: 13px; background: transparent; line-height: 1.7;")
        lay.addWidget(self._lbl_resumen)

        self._widget_folio_inicial_row = QWidget()
        self._widget_folio_inicial_row.setStyleSheet("background: transparent;")
        folios_row = QHBoxLayout(self._widget_folio_inicial_row)
        folios_row.setContentsMargins(0, 0, 0, 0)
        folios_row.setSpacing(16)

        lbl_folio_title = QLabel("Folio Inicial (Consecutivo) *")
        lbl_folio_title.setProperty("role", "fieldLabel")
        folios_row.addWidget(lbl_folio_title)

        self.input_folio_inicial = QLineEdit()
        self.input_folio_inicial.setPlaceholderText("Ej: OS-26-549")
        self.input_folio_inicial.setFixedWidth(160)
        self.input_folio_inicial.setEnabled(True)
        self.input_folio_inicial.setReadOnly(False)
        self.input_folio_inicial.textChanged.connect(self._validar_formulario)
        folios_row.addWidget(self.input_folio_inicial)

        self.lbl_folio_preview = QLabel("")
        self.lbl_folio_preview.setProperty("role", "subSectionTitle")
        folios_row.addWidget(self.lbl_folio_preview, stretch=1)

        lay.addWidget(self._widget_folio_inicial_row)

        self.lbl_folio_rango = QLabel("")
        self.lbl_folio_rango.setWordWrap(True)
        self.lbl_folio_rango.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_folio_rango.setProperty("role", "subSectionTitle")
        lay.addWidget(self.lbl_folio_rango)

        # Indicador de modo
        self._lbl_modo_badge = QLabel("")
        self._lbl_modo_badge.setAlignment(Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self._lbl_modo_badge)

        return w

    # ── Barra de acción inferior (sticky footer corporativo) ──────────────────
    def _build_action_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("batch_action_bar")
        bar.setProperty("stickyFooter", True)
        bar.setFixedHeight(64)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(28, 0, 28, 0)
        lay.setSpacing(12)

        # Botón reiniciar
        self.btn_reiniciar = QPushButton("Reiniciar")
        self.btn_reiniciar.setFixedHeight(38)
        self.btn_reiniciar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reiniciar.setProperty("variant", "secondary")
        self.btn_reiniciar.clicked.connect(self.reiniciar_formulario)
        lay.addWidget(self.btn_reiniciar)

        # Mensaje inline de validación en el footer
        self._lbl_validation_hint = QLabel("")
        self._lbl_validation_hint.setProperty("role", "muted")
        lay.addWidget(self._lbl_validation_hint)
        lay.addStretch()

        # Progreso (mientras genera)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setFixedWidth(120)
        self._progress.setFixedHeight(4)
        self._progress.setVisible(False)
        lay.addWidget(self._progress)

        # Botón de acción principal (cambia según modalidad)
        self.btn_ejecutar = QPushButton("Generar e Imprimir PDF")
        self.btn_ejecutar.setFixedHeight(40)
        self.btn_ejecutar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ejecutar.setEnabled(True)
        self.btn_ejecutar.setProperty("variant", "primary")
        self.btn_ejecutar.clicked.connect(self._ejecutar)
        lay.addWidget(self.btn_ejecutar)
        
        # Alias para compatibilidad global y evitar AttributeError
        self._btn_imprimir = self.btn_ejecutar
        self.btn_imprimir = self.btn_ejecutar
        self.btn_generar = self.btn_ejecutar
        self._btn_asignar = self.btn_ejecutar

        # ── Botón Llenar Formulario Digital (solo visible tras asignación DIGITAL) ──
        self.btn_llenar_digital = QPushButton("Llenar Formulario Digital")
        self.btn_llenar_digital.setFixedHeight(40)
        self.btn_llenar_digital.setVisible(False)
        self.btn_llenar_digital.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_llenar_digital.setProperty("variant", "secondary")
        self.btn_llenar_digital.clicked.connect(self._abrir_formulario_digital)
        lay.addWidget(self.btn_llenar_digital)

        # Guardar referencia al último lote asignado
        self._ultimo_folio_digital: str = ""
        self._ultimo_os_data_digital: dict = {}
        self._ultimo_lote_hermanos_digital: list[dict] = []
        self._ultimo_resultado_lote_mixto: dict = {}

        return bar

    # ══════════════════════════════════════════════════════════════════════════
    # CATÁLOGOS
    # ══════════════════════════════════════════════════════════════════════════
    # ══════════════════════════════════════════════════════════════════════════
    # CATÁLOGOS — carga asíncrona en background (sin bloquear la UI)
    # ══════════════════════════════════════════════════════════════════════════

    def _launch_catalog_loader(self) -> None:
        """Lanza _CatalogLoader en background. Los slots reciben los datos al terminar."""
        if self._catalog_loader and self._catalog_loader.isRunning():
            return
        loader = _CatalogLoader(parent=self)
        loader.clientes_ready.connect(self._on_clientes_loaded)
        loader.sucursales_ready.connect(self._on_sucursales_loaded)
        loader.tecnicos_ready.connect(self._on_tecnicos_loaded)
        loader.tipos_srv_ready.connect(self._on_tipos_srv_loaded)
        loader.tipos_inst_ready.connect(self._on_tipos_inst_loaded)
        loader.marcas_modelos_ready.connect(self._on_marcas_modelos_loaded)
        loader.correos_ready.connect(self._on_correos_loaded)
        loader.vendedores_ready.connect(self._on_vendedores_loaded)
        loader.error.connect(lambda msg: logger.warning("[Catalog] %s", msg))
        self._catalog_loader = loader
        loader.start()

    # ── Slots de resultados — se ejecutan en el HILO PRINCIPAL ───────────────

    @pyqtSlot(list)
    def _on_clientes_loaded(self, clientes: list) -> None:
        self._swr.mark_fresh()
        seen = set()
        unique = []
        for cid, nom in clientes:
            clean = (nom or "").strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                unique.append((cid, clean))

        self._clientes_ids = [r[0] for r in unique]
        self._clientes     = [r[1] for r in unique]
        self.cmb_cliente.blockSignals(True)
        self.cmb_cliente.clear()
        self.cmb_cliente.addItem("— Selecciona un cliente —", None)
        for cid, nombre in unique:
            self.cmb_cliente.addItem(nombre, cid)
        self.cmb_cliente.blockSignals(False)

    @pyqtSlot(dict)
    def _on_sucursales_loaded(self, suc_map: dict) -> None:
        """Guarda el mapa en memoria — _on_cliente_changed lo usará sin red."""
        self._suc_map = suc_map

    @pyqtSlot(list)
    def _on_tecnicos_loaded(self, tecnicos: list) -> None:
        self._tecnicos = tecnicos
        current_tid = self.cmb_tecnico.currentData() if hasattr(self, 'cmb_tecnico') else None
        current_txt = self.cmb_tecnico.currentText() if hasattr(self, 'cmb_tecnico') else ""
        self.cmb_tecnico.blockSignals(True)
        self.cmb_tecnico.clear()
        self.cmb_tecnico.addItem("— Selecciona técnico —", None)
        for tid, tnom in tecnicos:
            self.cmb_tecnico.addItem(str(tnom), int(tid))

        # Restaurar selección previa si existe
        if current_tid is not None:
            try:
                idx = self.cmb_tecnico.findData(int(current_tid))
            except Exception:
                idx = self.cmb_tecnico.findData(current_tid)
            if idx >= 0:
                self.cmb_tecnico.setCurrentIndex(idx)
        elif current_txt and "Selecciona" not in current_txt:
            idx = self.cmb_tecnico.findText(current_txt)
            if idx >= 0:
                self.cmb_tecnico.setCurrentIndex(idx)
        self.cmb_tecnico.blockSignals(False)

    def _reflow_step3_params_grid(self, is_compact: bool) -> None:
        if not hasattr(self, "_step3_params_grid") or self._step3_params_grid is None:
            return
        widgets = (
            getattr(self, "_w_param_cliente", None),
            getattr(self, "_w_param_sucursal", None),
            getattr(self, "_w_param_tecnico", None),
            getattr(self, "_w_param_vendedor", None),
        )
        if any(w is None for w in widgets):
            return
        for w in widgets:
            self._step3_params_grid.removeWidget(w)
        w_cli, w_suc, w_tec, w_ven = widgets
        if is_compact:
            self._step3_params_grid.addWidget(w_cli, 0, 0)
            self._step3_params_grid.addWidget(w_suc, 0, 1)
            self._step3_params_grid.addWidget(w_tec, 1, 0)
            self._step3_params_grid.addWidget(w_ven, 1, 1)
            self._step3_params_grid.setColumnStretch(0, 1)
            self._step3_params_grid.setColumnStretch(1, 1)
            self._step3_params_grid.setColumnStretch(2, 0)
            self._step3_params_grid.setColumnStretch(3, 0)
        else:
            self._step3_params_grid.addWidget(w_cli, 0, 0)
            self._step3_params_grid.addWidget(w_suc, 0, 1)
            self._step3_params_grid.addWidget(w_tec, 0, 2)
            self._step3_params_grid.addWidget(w_ven, 0, 3)
            for c_i in range(4):
                self._step3_params_grid.setColumnStretch(c_i, 1)

    def _preseleccionar_vendedor_default(self) -> None:
        if not hasattr(self, "cmb_vendedor") or self.cmb_vendedor.count() <= 0:
            return
        target = "Iván Colín"
        try:
            from services.dashboard_vendedores_service import resolver_vendedor_para_usuario
            if _HAS_SESSION and session is not None and getattr(session, "is_authenticated", False):
                target = resolver_vendedor_para_usuario(session, default="Iván Colín")
        except Exception:
            target = "Iván Colín"
        self.cmb_vendedor.blockSignals(True)
        idx = self.cmb_vendedor.findData(target)
        if idx < 0:
            idx = self.cmb_vendedor.findText(target)
        if idx < 0:
            idx = self.cmb_vendedor.findText("Iván Colín")
        if idx >= 0:
            self.cmb_vendedor.setCurrentIndex(idx)
        else:
            self.cmb_vendedor.setCurrentIndex(0)
        self.cmb_vendedor.blockSignals(False)

    @pyqtSlot(list)
    def _on_vendedores_loaded(self, vendedores: list) -> None:
        if not hasattr(self, "cmb_vendedor"):
            return
        from services.dashboard_vendedores_service import VENDEDORES_NOMBRES, normalizar_vendedor_solicitante
        cur_txt = self.cmb_vendedor.currentText().strip()
        cur_norm = normalizar_vendedor_solicitante(cur_txt, default=None)
        items = [str(v).strip() for v in (vendedores or VENDEDORES_NOMBRES) if str(v).strip()]
        if not items:
            items = list(VENDEDORES_NOMBRES)
        self.cmb_vendedor.blockSignals(True)
        self.cmb_vendedor.clear()
        for vnom in items:
            self.cmb_vendedor.addItem(vnom, vnom)
        self.cmb_vendedor.blockSignals(False)
        if cur_norm and self.cmb_vendedor.findData(cur_norm) >= 0:
            self.cmb_vendedor.setCurrentIndex(self.cmb_vendedor.findData(cur_norm))
        else:
            self._preseleccionar_vendedor_default()

    @pyqtSlot(list)
    def _on_tipos_srv_loaded(self, tipos: list) -> None:
        _fallback = [(1,"Ajuste"),(2,"Ajuste e Inspección"),(3,"Ajuste y Calibración"),(4,"Ajuste, Calibración e Inspección")]
        self.cmb_tipo_servicio.blockSignals(True)
        self.cmb_tipo_servicio.clear()
        self.cmb_tipo_servicio.addItem("— Selecciona el tipo de servicio —", None)
        for tid, tnombre in (tipos or _fallback):
            self.cmb_tipo_servicio.addItem(tnombre, tid)
        self.cmb_tipo_servicio.blockSignals(False)

    @pyqtSlot(list)
    def _on_tipos_inst_loaded(self, tipos: list) -> None:
        self._tipos_inst = list(tipos) if tipos else []
        if hasattr(self, "cmb_tipo_instrumento"):
            self.cmb_tipo_instrumento.blockSignals(True)
            self.cmb_tipo_instrumento.clear()
            self.cmb_tipo_instrumento.addItem("— Selecciona instrumento —", None)
            for tid, tnombre in self._tipos_inst:
                self.cmb_tipo_instrumento.addItem(str(tnombre), int(tid))
            self.cmb_tipo_instrumento.blockSignals(False)

        # Actualizar todas las tarjetas de equipo activas
        if hasattr(self, '_equipo_cards'):
            for card in self._equipo_cards:
                if hasattr(card, 'set_tipos_instrumento'):
                    card.set_tipos_instrumento(self._tipos_inst)

    @pyqtSlot(list)
    def _on_marcas_modelos_loaded(self, mm_list: list) -> None:
        self._marcas_modelos = list(mm_list) if mm_list else []
        if hasattr(self, '_equipo_cards'):
            for card in self._equipo_cards:
                if hasattr(card, 'set_marcas_modelos'):
                    card.set_marcas_modelos(self._marcas_modelos)

    @pyqtSlot(dict)
    def _on_correos_loaded(self, correos_map: dict) -> None:
        self._correos_map = dict(correos_map or {})
        self._actualizar_sugerencias_correo_cliente()

    def _actualizar_sugerencias_correo_cliente(self, auto_fill_if_empty: bool = False) -> None:
        """Actualiza el QCompleter y los chips monocromáticos de correos frecuentes para el cliente/sucursal activo."""
        if not hasattr(self, "le_correo_cliente") or not hasattr(self, "_correos_chips_lay"):
            return
        while self._correos_chips_lay.count():
            item = self._correos_chips_lay.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

        cliente_id = self.cmb_cliente.currentData() if hasattr(self, "cmb_cliente") else None
        sucursal_id = self.cmb_sucursal.currentData() if hasattr(self, "cmb_sucursal") and self.cmb_sucursal.currentIndex() > 0 else None

        sugerencias: list[str] = []
        seen_low: set[str] = set()
        if sucursal_id is not None:
            for em in self._correos_map.get(f"suc:{int(sucursal_id)}", []):
                if em.lower() not in seen_low:
                    seen_low.add(em.lower())
                    sugerencias.append(em)
        if cliente_id is not None:
            for em in self._correos_map.get(f"cli:{int(cliente_id)}", []):
                if em.lower() not in seen_low:
                    seen_low.add(em.lower())
                    sugerencias.append(em)

        if hasattr(self, "_correo_completer_model"):
            self._correo_completer_model.setStringList(sugerencias)

        if not sugerencias:
            self._correos_chips_container.setVisible(False)
            return

        lbl_frec = QLabel("Frecuentes:")
        lbl_frec.setProperty("role", "fieldLabel")
        self._correos_chips_lay.addWidget(lbl_frec)

        for em in sugerencias[:5]:
            btn_chip = QPushButton(em)
            btn_chip.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_chip.setProperty("variant", "chip")
            btn_chip.clicked.connect(lambda _c=False, addr=em: self.le_correo_cliente.setText(addr))
            self._correos_chips_lay.addWidget(btn_chip)

        self._correos_chips_lay.addStretch()
        self._correos_chips_container.setVisible(True)
        if auto_fill_if_empty and not self.le_correo_cliente.text().strip() and len(sugerencias) == 1:
            self.le_correo_cliente.setText(sugerencias[0])

    def sugerir_puntos_apoyo(self, def_pa: str) -> None:
        """Asigna los puntos de apoyo sugeridos según el tipo de instrumento seleccionado."""
        if hasattr(self, 'cmb_puntos_apoyo'):
            idx = self.cmb_puntos_apoyo.findText(str(def_pa))
            if idx >= 0:
                self.cmb_puntos_apoyo.setCurrentIndex(idx)

    def on_tab_activated(self) -> None:
        if self._swr.is_stale():
            self._launch_catalog_loader()
        self.actualizar_consecutivo()

    def _invalidate_sibling_swr_caches(self) -> None:
        """Invalida las cachés SWR del Dashboard y Control de Recepción tras crear formatos."""
        try:
            win = self.window()
            pages = getattr(win, "_pages", None)
            if isinstance(pages, dict):
                for key_p in ("dashboard", "control_recepcion", "buscar_os"):
                    pg = pages.get(key_p)
                    if pg is None:
                        continue
                    if hasattr(pg, "invalidate_swr_cache"):
                        pg.invalidate_swr_cache()
                    elif hasattr(pg, "_swr") and hasattr(pg._swr, "invalidate"):
                        pg._swr.invalidate(drop_data=True)
                        if hasattr(pg, "_cache_valid"):
                            pg._cache_valid = False
        except Exception:
            pass

    def clear_cache(self) -> None:
        self._swr.invalidate(drop_data=True)

    def recargar_catalogos(self) -> None:
        """Fuerza la recarga de catálogos desde PostgreSQL (técnicos, tipos de instrumento, clientes, etc.)."""
        self._swr.invalidate()
        self._launch_catalog_loader()

    def _load_catalogs(self) -> None:
        """Compatibilidad: redirige a la carga asíncrona."""
        self._launch_catalog_loader()

    def _es_osocc_stock(self) -> bool:
        """Retorna True si el documento es OSOCC y el destino es Stock / Taller Interno (o no se eligió cliente)."""
        if getattr(self, "_tipo_doc", "") != "OSOCC":
            return False
        if hasattr(self, "cmb_osocc_destino"):
            return "Stock" in self.cmb_osocc_destino.currentText()
        return True

    def _es_obs_stock(self) -> bool:
        """Retorna True si OSOCC/OSOI/OSOCS opera en modalidad Stock / Laboratorio (cliente opcional)."""
        t = getattr(self, "_tipo_doc", "")
        if t == "OSOCC":
            return self._es_osocc_stock()
        if t in ("OSOI", "OSOCS") and hasattr(self, "cmb_obs_equipo_origen"):
            return "Stock" in self.cmb_obs_equipo_origen.currentText()
        return False

    def _on_obs_equipo_origen_changed(self, index: int = 0) -> None:
        if not hasattr(self, "cmb_obs_equipo_origen") or not hasattr(self, "le_obs_equipo_cliente_destino"):
            return
        es_stock = "Stock" in self.cmb_obs_equipo_origen.currentText()
        if es_stock:
            if not self.le_obs_equipo_cliente_destino.text().strip() or self.cmb_cliente.currentData() is None:
                self.le_obs_equipo_cliente_destino.setText("Stock / Laboratorio Interno Básculas PESA")
        else:
            cli_txt = self.cmb_cliente.currentText().strip() if hasattr(self, "cmb_cliente") else ""
            if cli_txt and "Selecciona" not in cli_txt and not cli_txt.startswith("—"):
                self.le_obs_equipo_cliente_destino.setText(cli_txt)
        self._on_params_changed()

    def _on_obs_parent_selected(self) -> None:
        """Al pulsar la tarjeta padre Observaciones, despliega sus 4 subgrupos (OSOB, OSOCC, OSOI, OSOCS)."""
        if hasattr(self, "_card_obs"):
            self._card_obs.blockSignals(True)
            self._card_obs.setChecked(True)
            if hasattr(self._card_obs, "_apply_style"):
                self._card_obs._apply_style(True)
            self._card_obs.blockSignals(False)
        if hasattr(self, "_frame_obs_subgrupo"):
            self._frame_obs_subgrupo.setVisible(True)
        if getattr(self, "_tipo_doc", "") not in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
            self._tipo_doc = ""
            if hasattr(self, "_obs_sub_group"):
                self._obs_sub_group.setExclusive(False)
                for sub_btn in self._obs_sub_group.buttons():
                    sub_btn.blockSignals(True)
                    sub_btn.setChecked(False)
                    if hasattr(sub_btn, "_apply_style"):
                        sub_btn._apply_style(False)
                    sub_btn.blockSignals(False)
                self._obs_sub_group.setExclusive(True)
            if hasattr(self, "_card_step3"):
                self._card_step3.setEnabled(False)
            if hasattr(self, "_card_step4"):
                self._card_step4.setEnabled(False)
            if hasattr(self, "_lbl_validation_hint"):
                self._lbl_validation_hint.setText("Elige un subgrupo de Observaciones (OSOB, OSOCC, OSOI u OSOCS).")
                self._lbl_validation_hint.setProperty("role", "muted")
                repolish_widget(self._lbl_validation_hint)

    def _on_osocc_destino_changed(self, index: int = 0) -> None:
        """Sincroniza el campo editable Cliente / Destino cuando cambia el combo Destino de OSOCC."""
        if not hasattr(self, "cmb_osocc_destino") or not hasattr(self, "le_osocc_cliente_destino"):
            return
        es_stock = "Stock" in self.cmb_osocc_destino.currentText()
        if es_stock:
            if not self.le_osocc_cliente_destino.text().strip() or self.cmb_cliente.currentData() is None:
                self.le_osocc_cliente_destino.setText("Básculas PESA - Laboratorio de Celdas")
        else:
            cli_txt = self.cmb_cliente.currentText().strip() if hasattr(self, "cmb_cliente") else ""
            if cli_txt and "Selecciona" not in cli_txt and not cli_txt.startswith("—"):
                self.le_osocc_cliente_destino.setText(cli_txt)
        self._on_params_changed()

    def _on_params_changed(self, *args, **kwargs) -> None:
        """Maneja las actualizaciones visuales y cálculos cuando cambian los parámetros del formato."""
        try:
            if hasattr(self, '_actualizar_visibilidad_campos'):
                self._actualizar_visibilidad_campos()
            elif hasattr(self, 'actualizar_ui'):
                self.actualizar_ui()
        except Exception:
            pass

        faltantes: list[str] = []
        is_mixed = getattr(self, "_lote_mixto_activo", False)
        mix_total = sum(self._lote_mixto_counts.values()) if is_mixed else 0
        req_cli = self._mixed_requires_cliente() if is_mixed else (not self._es_obs_stock())
        req_os_srv = (self._lote_mixto_counts.get("OS", 0) > 0) if is_mixed else (getattr(self, '_tipo_doc', '') == "OS")

        if is_mixed and mix_total < 1:
            faltantes.append("Al menos 1 documento en el Lote Mixto")
        if req_cli:
            if hasattr(self, 'cmb_cliente') and (self.cmb_cliente.currentText().strip() == "" or "Selecciona" in self.cmb_cliente.currentText()):
                faltantes.append("Cliente")
        if hasattr(self, 'cmb_tecnico') and (self.cmb_tecnico.currentText().strip() == "" or "Selecciona" in self.cmb_tecnico.currentText()):
            faltantes.append("Técnico")
        if req_os_srv and hasattr(self, 'cmb_tipo_servicio') and (self.cmb_tipo_servicio.currentText().strip() == "" or "Selecciona" in self.cmb_tipo_servicio.currentText()):
            faltantes.append("Tipo de Servicio")
        if (not is_mixed) and hasattr(self, 'input_folio_inicial') and self.input_folio_inicial.text().strip() == "":
            faltantes.append("Folio Inicial")
        valido = len(faltantes) == 0
        if hasattr(self, '_lbl_validation_hint'):
            if not getattr(self, '_modalidad', None):
                self._lbl_validation_hint.setText("Selecciona la modalidad para comenzar.")
                self._lbl_validation_hint.setProperty("role", "muted")
            elif (not is_mixed) and (not getattr(self, '_tipo_doc', None)):
                self._lbl_validation_hint.setText("Selecciona el tipo de documento.")
                self._lbl_validation_hint.setProperty("role", "muted")
            elif faltantes:
                self._lbl_validation_hint.setText(f"Falta completar: {', '.join(faltantes)}")
                self._lbl_validation_hint.setProperty("role", "errorText")
            else:
                self._lbl_validation_hint.setText("Listo para generar y asignar folios.")
                self._lbl_validation_hint.setProperty("role", "successText")
            repolish_widget(self._lbl_validation_hint)
        if hasattr(self, 'btn_ejecutar'):
            self.btn_ejecutar.setEnabled(valido)

    on_params_changed = _on_params_changed

    # ══════════════════════════════════════════════════════════════════════════
    # HANDLERS DE SELECCIÓN
    # ══════════════════════════════════════════════════════════════════════════
    def _on_cliente_changed(self, index=0):
        """
        Llena el combo de Sucursal/Planta INSTANTANEAMENTE desde el diccionario
        en memoria (_suc_map). CERO viajes de red — O(1) dict lookup.
        """
        if not hasattr(self, 'cmb_sucursal'):
            return

        self.cmb_sucursal.blockSignals(True)
        self.cmb_sucursal.clear()

        cliente_id = self.cmb_cliente.currentData()

        if cliente_id is None:
            self.cmb_sucursal.addItem("— Selecciona sucursal —", None)
            self.cmb_sucursal.setEnabled(False)
            self.cmb_sucursal.blockSignals(False)
            if hasattr(self, "le_correo_cliente"):
                self.le_correo_cliente.clear()
            self._actualizar_sugerencias_correo_cliente()
            return

        if hasattr(self, "le_correo_cliente"):
            self.le_correo_cliente.clear()

        sucursales = self._suc_map.get(int(cliente_id), [])
        if sucursales:
            self.cmb_sucursal.addItem("— Selecciona sucursal / planta —", None)
            for sid, sname, sdir in sucursales:
                if sname and sdir and sname != sdir:
                    texto = f"{sname} — {sdir}".strip(" —")
                else:
                    texto = sdir or sname or "Sucursal"
                self.cmb_sucursal.addItem(texto, sid)
        else:
            self.cmb_sucursal.addItem("Matriz / Única Planta", None)

        self.cmb_sucursal.setEnabled(True)
        self.cmb_sucursal.blockSignals(False)
        cli_sel = self.cmb_cliente.currentText().strip()
        if cli_sel and "Selecciona" not in cli_sel and not cli_sel.startswith("—"):
            if getattr(self, "_tipo_doc", "") == "OSOCC" and hasattr(self, "le_osocc_cliente_destino"):
                if hasattr(self, "cmb_osocc_destino") and self.cmb_osocc_destino.currentText() != "Cliente":
                    self.cmb_osocc_destino.blockSignals(True)
                    self.cmb_osocc_destino.setCurrentText("Cliente")
                    self.cmb_osocc_destino.blockSignals(False)
                self.le_osocc_cliente_destino.blockSignals(True)
                self.le_osocc_cliente_destino.setText(cli_sel)
                self.le_osocc_cliente_destino.blockSignals(False)
            elif getattr(self, "_tipo_doc", "") in ("OSOI", "OSOCS") and hasattr(self, "le_obs_equipo_cliente_destino"):
                if hasattr(self, "cmb_obs_equipo_origen") and self.cmb_obs_equipo_origen.currentText() != "Cliente":
                    self.cmb_obs_equipo_origen.blockSignals(True)
                    self.cmb_obs_equipo_origen.setCurrentText("Cliente")
                    self.cmb_obs_equipo_origen.blockSignals(False)
                self.le_obs_equipo_cliente_destino.blockSignals(True)
                self.le_obs_equipo_cliente_destino.setText(cli_sel)
                self.le_obs_equipo_cliente_destino.blockSignals(False)
        self._on_sucursal_changed()

    def _on_cliente_text_edited(self, text: str) -> None:
        """Si el usuario borra manualmente el texto del cliente, limpiar la sucursal inmediatamente."""
        cleaned = (text or "").strip()
        if not cleaned or "Selecciona" in cleaned or cleaned.startswith("—"):
            if hasattr(self, "cmb_sucursal"):
                self.cmb_sucursal.blockSignals(True)
                self.cmb_sucursal.clear()
                self.cmb_sucursal.addItem("— Selecciona sucursal —", None)
                self.cmb_sucursal.setCurrentIndex(0)
                self.cmb_sucursal.setEnabled(False)
                self.cmb_sucursal.blockSignals(False)
            self._current_catalog = []
            if hasattr(self, "_btn_seleccionar_basculas"):
                self._btn_seleccionar_basculas.setText("Seleccionar básculas del cliente (0 registradas)")
                self._btn_seleccionar_basculas.setEnabled(False)
        self._on_params_changed()

    def _on_sucursal_changed(self, index=0):
        """Carga el catálogo e historial de equipos del cliente/sucursal seleccionado para QCompleter."""
        self._on_params_changed()
        self._actualizar_sugerencias_correo_cliente()
        if not hasattr(self, 'cmb_sucursal'):
            return

        sucursal_id = self.cmb_sucursal.currentData()
        cliente_id = self.cmb_cliente.currentData() if hasattr(self, 'cmb_cliente') else None
        catalog = []
        seen_keys: set[tuple] = set()

        def _push_eq(ns, marca, modelo, idi, ubic, cap, div, t_inst, extra=None):
            ns_s = str(ns or "").strip()
            m_s = str(marca or "").strip()
            mod_s = str(modelo or "").strip()
            id_s = str(idi or "").strip()
            ub_s = str(ubic or "").strip()
            if not (ns_s or m_s or mod_s or id_s):
                return
            k = (m_s.lower(), mod_s.lower(), ns_s.lower(), id_s.lower())
            if k in seen_keys:
                return
            seen_keys.add(k)
            row_dict = {
                "numero_serie": ns_s,
                "marca": m_s,
                "modelo": mod_s,
                "id_indicador": id_s,
                "id_equipo": id_s,
                "ubicacion": ub_s,
                "capacidad_max": str(cap or "").strip(),
                "division_min": str(div or "").strip(),
                "tipo_instrumento": str(t_inst or "").strip(),
            }
            if isinstance(extra, dict):
                for ek in (
                    "resumen_celdas", "ultima_revision_fecha", "ultima_revision_tecnico",
                    "aplica_excentricidad", "motivo_no_excentricidad", "aplica_cargas_sustitucion",
                    "celda_marca", "celda_modelo", "celda_capacidad", "celda_cantidad",
                    "es_multi_intervalo", "intervalos", "intervalos_json",
                ):
                    if extra.get(ek) is not None:
                        row_dict[ek] = extra[ek]
            catalog.append(row_dict)

        try:
            from services.catalog_cache import catalog_cache
            cached_eq = catalog_cache.get_cached_equipos(cliente_id, sucursal_id)
        except Exception:
            catalog_cache = None
            cached_eq = None

        if cached_eq is not None:
            self._current_catalog = list(cached_eq)
            if hasattr(self, "_btn_seleccionar_basculas"):
                self._btn_seleccionar_basculas.setText(
                    f"Seleccionar básculas del cliente ({len(self._current_catalog)} registradas)"
                )
                self._btn_seleccionar_basculas.setEnabled(bool(self._current_catalog))
            if hasattr(self, '_equipo_cards'):
                for card in self._equipo_cards:
                    if hasattr(card, 'set_instrument_catalog'):
                        card.set_instrument_catalog(self._current_catalog)
            return

        if not ((sucursal_id or cliente_id) and _HAS_DB and _db_pool):
            self._current_catalog = []
            if hasattr(self, "_btn_seleccionar_basculas"):
                self._btn_seleccionar_basculas.setText("Seleccionar básculas del cliente (0 registradas)")
                self._btn_seleccionar_basculas.setEnabled(False)
            return

        class _EquiposBgWorker(QThread):
            ready = pyqtSignal(list)

            def __init__(self, cid, sid, parent_w):
                super().__init__(parent_w)
                self._cid = cid
                self._sid = sid

            def run(self_w):
                try:
                    # 1. Expediente Maestro Autónomo de Básculas y Celdas (prioritario)
                    try:
                        from services.equipo_service import EquipoDesktopRepo
                        eq_res = EquipoDesktopRepo.listar_equipos(
                            cliente_id=self_w._cid,
                            sucursal_id=self_w._sid,
                            limit=300,
                        )
                        for eq in eq_res.get("equipos") or []:
                            _push_eq(
                                eq.get("numero_serie"),
                                eq.get("marca"),
                                eq.get("modelo"),
                                eq.get("id_equipo") or eq.get("id_indicador"),
                                eq.get("ubicacion"),
                                eq.get("capacidad_max"),
                                eq.get("division_min"),
                                eq.get("tipo_instrumento"),
                                extra=eq,
                            )
                        # Si filtró por sucursal pero hubo otras del cliente sin sucursal_id, incluirlas también
                        if self_w._sid and self_w._cid and len(catalog) < 5:
                            eq_cli = EquipoDesktopRepo.listar_equipos(cliente_id=self_w._cid, limit=200)
                            for eq in eq_cli.get("equipos") or []:
                                _push_eq(
                                    eq.get("numero_serie"),
                                    eq.get("marca"),
                                    eq.get("modelo"),
                                    eq.get("id_equipo") or eq.get("id_indicador"),
                                    eq.get("ubicacion"),
                                    eq.get("capacidad_max"),
                                    eq.get("division_min"),
                                    eq.get("tipo_instrumento"),
                                    extra=eq,
                                )
                    except Exception as _exc_master:
                        logger.debug("Expediente maestro no disponible en selector: %s", _exc_master)

                    conn = _db_pool.get_connection()
                    try:
                        with conn.cursor() as cur:
                            if self_w._sid:
                                try:
                                    cur.execute("SAVEPOINT sp_ce_mi1")
                                    cur.execute('''
                                        SELECT numero_serie, marca, modelo, id_indicador_equipo,
                                               ubicacion_interna, capacidad_maxima, division_minima, tipo_instrumento,
                                               COALESCE(es_multi_intervalo, FALSE), intervalos_json
                                        FROM cliente_equipos
                                        WHERE sucursal_id = %s AND activo IS NOT FALSE
                                    ''', (self_w._sid,))
                                    _rows_ce = cur.fetchall()
                                    cur.execute("RELEASE SAVEPOINT sp_ce_mi1")
                                    for row in _rows_ce:
                                        _push_eq(*row[:8], extra={"es_multi_intervalo": bool(row[8]), "intervalos_json": row[9]})
                                except Exception:
                                    cur.execute("ROLLBACK TO SAVEPOINT sp_ce_mi1")
                                    cur.execute('''
                                        SELECT numero_serie, marca, modelo, id_indicador_equipo,
                                               ubicacion_interna, capacidad_maxima, division_minima, tipo_instrumento
                                        FROM cliente_equipos
                                        WHERE sucursal_id = %s AND activo IS NOT FALSE
                                    ''', (self_w._sid,))
                                    for row in cur.fetchall():
                                        _push_eq(*row)
                            elif self_w._cid:
                                try:
                                    cur.execute("SAVEPOINT sp_ce_mi2")
                                    cur.execute('''
                                        SELECT ce.numero_serie, ce.marca, ce.modelo, ce.id_indicador_equipo,
                                               ce.ubicacion_interna, ce.capacidad_maxima, ce.division_minima, ce.tipo_instrumento,
                                               COALESCE(ce.es_multi_intervalo, FALSE), ce.intervalos_json
                                        FROM cliente_equipos ce
                                        JOIN cliente_sucursales cs ON cs.id = ce.sucursal_id
                                        WHERE cs.cliente_id = %s AND ce.activo IS NOT FALSE
                                    ''', (self_w._cid,))
                                    _rows_ce = cur.fetchall()
                                    cur.execute("RELEASE SAVEPOINT sp_ce_mi2")
                                    for row in _rows_ce:
                                        _push_eq(*row[:8], extra={"es_multi_intervalo": bool(row[8]), "intervalos_json": row[9]})
                                except Exception:
                                    cur.execute("ROLLBACK TO SAVEPOINT sp_ce_mi2")
                                    cur.execute('''
                                        SELECT ce.numero_serie, ce.marca, ce.modelo, ce.id_indicador_equipo,
                                               ce.ubicacion_interna, ce.capacidad_maxima, ce.division_minima, ce.tipo_instrumento
                                        FROM cliente_equipos ce
                                        JOIN cliente_sucursales cs ON cs.id = ce.sucursal_id
                                        WHERE cs.cliente_id = %s AND ce.activo IS NOT FALSE
                                    ''', (self_w._cid,))
                                    for row in cur.fetchall():
                                        _push_eq(*row)

                            if self_w._sid:
                                cur.execute('''
                                    SELECT os.ns, os.marca, os.modelo, os.id_equipo::text,
                                           os.ubicacion,
                                           COALESCE(NULLIF(TRIM(os.instrumento_capacidad), ''), os.alcance_max::text, ''),
                                           COALESCE(NULLIF(TRIM(os.instrumento_division), ''), os.div_minima::text, ''),
                                           COALESCE(ti.nombre, '')
                                    FROM ordenes_servicio os
                                    LEFT JOIN cat_tipo_instrumento ti ON ti.id = os.id_tipo_instrumento
                                    WHERE os.sucursal_id = %s
                                      AND COALESCE(UPPER(TRIM(os.estado)), '') <> 'CANCELADA'
                                    ORDER BY os.updated_at DESC NULLS LAST, os.id DESC
                                    LIMIT 200
                                ''', (self_w._sid,))
                            else:
                                cur.execute('''
                                    SELECT os.ns, os.marca, os.modelo, os.id_equipo::text,
                                           os.ubicacion,
                                           COALESCE(NULLIF(TRIM(os.instrumento_capacidad), ''), os.alcance_max::text, ''),
                                           COALESCE(NULLIF(TRIM(os.instrumento_division), ''), os.div_minima::text, ''),
                                           COALESCE(ti.nombre, '')
                                    FROM ordenes_servicio os
                                    LEFT JOIN cat_tipo_instrumento ti ON ti.id = os.id_tipo_instrumento
                                    WHERE os.id_cliente = %s
                                      AND COALESCE(UPPER(TRIM(os.estado)), '') <> 'CANCELADA'
                                    ORDER BY os.updated_at DESC NULLS LAST, os.id DESC
                                    LIMIT 200
                                ''', (self_w._cid,))
                            for row in cur.fetchall():
                                _push_eq(*row)
                    finally:
                        _db_pool.release_connection(conn)
                except Exception as e:
                    logger.debug("Autocomplete equipos en segundo plano omitido: %s", e)
                self_w.ready.emit(list(catalog))

        def _on_eq_ready(items: list):
            if catalog_cache is not None:
                catalog_cache.set_cached_equipos(cliente_id, sucursal_id, items)
            self._current_catalog = items
            if hasattr(self, "_btn_seleccionar_basculas"):
                self._btn_seleccionar_basculas.setText(
                    f"Seleccionar básculas del cliente ({len(items)} registradas)"
                )
                self._btn_seleccionar_basculas.setEnabled(bool(items))
            if hasattr(self, '_equipo_cards'):
                for card in self._equipo_cards:
                    if hasattr(card, 'set_instrument_catalog'):
                        card.set_instrument_catalog(items)

        self._eq_bg_worker = _EquiposBgWorker(cliente_id, sucursal_id, self)
        self._eq_bg_worker.ready.connect(_on_eq_ready)
        self._eq_bg_worker.start()

    on_params_changed = _on_params_changed

    def _obtener_siguiente_folio(self, tipo_doc="OS") -> str:
        """Consulta el siguiente folio disponible SIN consumirlo (solo para previsualizar).

        - Si Modo Entrenamiento está activo (solo Admin): devuelve la serie aislada
          `ENT-{TIPO}-{AA}-{NNN}` sin leer ni modificar `control_folios`.
        - En operación normal: toma el mayor entre `control_folios` y `ordenes_servicio`
          excluyendo estrictamente registros `es_entrenamiento = TRUE` y folios `ENT-%`.
        """
        es_ent = self._es_modo_entrenamiento()
        tipo_clean = str(tipo_doc or "OS").strip().upper()
        if tipo_clean.startswith("ENT-"):
            tipo_clean = tipo_clean[4:]
        anio = QDate.currentDate().year()
        anio2 = str(anio)[2:]

        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                resp = api_client.get(
                    "/api/v1/folios/siguiente",
                    params={
                        "tipo": tipo_clean,
                        "anio": anio,
                        "entrenamiento": "true" if es_ent else "false",
                    },
                    timeout=(8.0, 20.0),
                )
                if getattr(resp, "status_code", 0) == 200:
                    data_f = resp.json() if hasattr(resp, "json") else {}
                    if isinstance(data_f, dict):
                        fol_api = str(data_f.get("folio_inicial") or data_f.get("folio") or "").strip()
                        if fol_api:
                            return fol_api
        except Exception as exc_api_f:
            logger.warning("API /folios/siguiente fallback local: %s", exc_api_f)

        if es_ent:
            max_ent = 0
            try:
                if _HAS_DB and _db_pool:
                    conn = _db_pool.get_connection()
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                SELECT GREATEST(
                                    COALESCE((
                                        SELECT MAX(CAST(SPLIT_PART(folio_os, '-', 4) AS INT))
                                        FROM ordenes_servicio
                                        WHERE UPPER(folio_os) LIKE %s
                                          AND SPLIT_PART(folio_os, '-', 4) ~ '^[0-9]+$'
                                    ), 0),
                                    COALESCE((
                                        SELECT MAX(consecutivo)
                                        FROM ordenes_servicio
                                        WHERE COALESCE(es_entrenamiento, FALSE) = TRUE
                                          AND UPPER(TRIM(COALESCE(tipo_documento, ''))) = %s
                                          AND EXTRACT(YEAR FROM fecha) = %s
                                    ), 0)
                                )
                                """,
                                (f"ENT-{tipo_clean}-{anio2}-%", tipo_clean, anio),
                            )
                            row = cur.fetchone()
                            max_ent = int(row[0]) if row and row[0] is not None else 0
                        conn.commit()
                    finally:
                        _db_pool.release_connection(conn)
            except Exception as e_ent:
                logger.debug("Lookup folio entrenamiento omitido: %s", e_ent)
            return f"ENT-{tipo_clean}-{anio2}-{max_ent + 1:03d}"

        try:
            if _HAS_DB and _db_pool:
                max_control = 0
                max_os = 0

                # 1. Leer de control_folios
                try:
                    from models.folio_manager import FolioManager
                    max_control = FolioManager.get_current_consecutivo(tipo_clean, anio)
                except Exception as e_fm:
                    logger.warning("FolioManager no disponible: %s", e_fm)

                # 2. Leer MAX(consecutivo) real de ordenes_servicio excluyendo entrenamiento
                try:
                    conn = _db_pool.get_connection()
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                SELECT COALESCE(MAX(consecutivo), 0)
                                FROM ordenes_servicio
                                WHERE UPPER(TRIM(COALESCE(tipo_documento, ''))) = %s
                                  AND EXTRACT(YEAR FROM fecha) = %s
                                  AND COALESCE(es_entrenamiento, FALSE) = FALSE
                                  AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%%'
                                """,
                                (tipo_clean, anio)
                            )
                            row = cur.fetchone()
                            max_os = int(row[0]) if row else 0
                        conn.commit()
                    finally:
                        _db_pool.release_connection(conn)
                except Exception as e_os:
                    logger.warning("No se pudo leer MAX(consecutivo) de ordenes_servicio: %s", e_os)

                # 3. Usar el mayor de las dos fuentes
                ultimo = max(max_control, max_os)
                siguiente = ultimo + 1
                if tipo_clean in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
                    folio_preview = f"{tipo_clean}-{anio2}-{siguiente:03d}"
                else:
                    folio_preview = f"{tipo_clean}-{anio2}-{siguiente}"
                logger.debug(
                    "Folio sugerido: %s (control_folios=%d, os_max=%d → siguiente=%d)",
                    folio_preview, max_control, max_os, siguiente
                )
                return folio_preview
        except Exception:
            pass
        # Fallback genérico si no hay BD
        if tipo_clean in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
            return f"{tipo_clean}-{anio2}-001"
        return f"{tipo_clean}-{anio2}-1"

    def _style_mixed_batch_ui(self) -> None:
        from ui.theme import PALETTE as _P
        if hasattr(self, "_seg_doc_mode_frame"):
            self._seg_doc_mode_frame.setStyleSheet(
                f"QFrame#seg_doc_mode_frame {{ background-color: {_P['surface_muted']};"
                f" border: 1px solid {_P['border']}; border-radius: 8px; }}"
            )
        if hasattr(self, "_btn_mode_single") and hasattr(self, "_btn_mode_mixed"):
            for btn, is_active in (
                (self._btn_mode_single, not self._lote_mixto_activo),
                (self._btn_mode_mixed, self._lote_mixto_activo),
            ):
                if is_active:
                    btn.setStyleSheet(
                        f"QPushButton {{ background-color: {_P['surface']}; color: {_P['text_primary']};"
                        f" border: 1px solid {_P['border_strong']}; border-radius: 6px;"
                        f" padding: 3px 12px; font-size: 12px; font-weight: 600; }}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{ background: transparent; color: {_P['text_secondary']};"
                        f" border: none; border-radius: 6px; padding: 3px 12px; font-size: 12px; font-weight: 500; }}"
                        f"QPushButton:hover {{ color: {_P['text_primary']}; }}"
                    )
        preset_css = (
            f"QPushButton {{ background-color: {_P['surface_elevated']}; color: {_P['text_primary']};"
            f" border: 1px solid {_P['border_strong']}; border-radius: 7px;"
            f" padding: 3px 10px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
        )
        for _pa in ("_btn_preset_os_rma", "_btn_preset_os_osocc", "_btn_preset_clear"):
            if hasattr(self, _pa):
                getattr(self, _pa).setStyleSheet(preset_css)
        if hasattr(self, "_frame_mix_comp"):
            self._frame_mix_comp.setStyleSheet(
                f"QFrame#frame_mix_comp {{ background-color: {_P['surface_elevated']};"
                f" border: 1px solid {_P['border']}; border-radius: 8px; }}"
            )
        if hasattr(self, "_lbl_mix_total"):
            tot_m = sum(self._lote_mixto_counts.values())
            fg_t = _P["brand_accent"] if tot_m > 0 else _P["text_tertiary"]
            self._lbl_mix_total.setStyleSheet(
                f"color: {fg_t}; font-size: 12px; font-weight: 700; background: transparent; border: none;"
            )
        for m_card in getattr(self, "_mixed_doc_cards", {}).values():
            m_card.apply_theme()
        self._render_mixed_chips()

    def _mixed_requires_cliente(self) -> bool:
        """En Lote Mixto, cliente/sucursal son opcionales únicamente si SOLO hay OSOCC/OSOI/OSOCS en Stock."""
        active = [k for k, v in self._lote_mixto_counts.items() if int(v or 0) > 0]
        if not active:
            return True
        if not all(k in ("OSOCC", "OSOI", "OSOCS") for k in active):
            return True
        return not any(
            self._es_osocc_stock() if k == "OSOCC" else (
                hasattr(self, "cmb_obs_equipo_origen") and "Stock" in self.cmb_obs_equipo_origen.currentText()
            )
            for k in active
        )

    def _set_lote_mixto_mode(self, is_mixed: bool) -> None:
        is_mixed = bool(is_mixed)
        self._lote_mixto_activo = is_mixed
        if hasattr(self, "_btn_mode_single"):
            self._btn_mode_single.setChecked(not is_mixed)
        if hasattr(self, "_btn_mode_mixed"):
            self._btn_mode_mixed.setChecked(is_mixed)
        if hasattr(self, "_step2_single_container"):
            self._step2_single_container.setVisible(not is_mixed)
        if hasattr(self, "_step2_mixed_container"):
            self._step2_mixed_container.setVisible(is_mixed)

        if is_mixed:
            total_m = sum(self._lote_mixto_counts.values())
            if total_m <= 0:
                if getattr(self, "_tipo_doc", "") in self._lote_mixto_counts:
                    self._lote_mixto_counts[self._tipo_doc] = 1
                else:
                    self._lote_mixto_counts["OS"] = 1
                for k, card in self._mixed_doc_cards.items():
                    card.set_count(self._lote_mixto_counts.get(k, 0), emit=False)
            self._on_mixed_selection_changed()
            self._prefetch_mixed_folios_async()
        else:
            if not getattr(self, "_tipo_doc", ""):
                self._card_step3.setEnabled(False)
                self._card_step4.setEnabled(False)
                self._actualizar_visibilidad_step3()
            else:
                self._on_tipo_doc(self._tipo_doc)

        self._style_mixed_batch_ui()
        self._actualizar_resumen()

    def _apply_mixed_preset(self, preset: dict[str, int]) -> None:
        for k in list(self._lote_mixto_counts.keys()):
            val = int(preset.get(k, 0) or 0)
            self._lote_mixto_counts[k] = val
            if k in self._mixed_doc_cards:
                self._mixed_doc_cards[k].set_count(val, emit=False)
        self._on_mixed_selection_changed()
        if preset:
            self._prefetch_mixed_folios_async()

    def _on_mixed_card_count_changed(self, code: str, new_val: int) -> None:
        otros = sum(v for k, v in self._lote_mixto_counts.items() if k != code)
        capped = max(0, min(int(new_val or 0), max(0, 50 - otros)))
        self._lote_mixto_counts[code] = capped
        if capped != new_val and code in self._mixed_doc_cards:
            self._mixed_doc_cards[code].set_count(capped, emit=False)
        self._on_mixed_selection_changed()
        if capped > 0:
            self._prefetch_mixed_folios_async()

    def _render_mixed_chips(self) -> None:
        if not hasattr(self, "_mix_chips_lay"):
            return
        from services.lote_format import DOC_PREFIX_ORDER
        from ui.theme import PALETTE as _P
        while self._mix_chips_lay.count():
            it = self._mix_chips_lay.takeAt(0)
            w_old = it.widget() if it else None
            if w_old is not None:
                w_old.deleteLater()
        active_items = [
            (p, int(self._lote_mixto_counts.get(p, 0)))
            for p in DOC_PREFIX_ORDER
            if self._lote_mixto_counts.get(p, 0) > 0
        ]
        if not active_items:
            empty_lbl = QLabel("Selecciona al menos 1 tipo de documento")
            empty_lbl.setStyleSheet(
                f"color: {_P['text_tertiary']}; font-size: 12px; background: transparent; border: none;"
            )
            self._mix_chips_lay.addWidget(empty_lbl)
        else:
            for pref_c, qty_c in active_items:
                chip = QPushButton(f"{qty_c} × {pref_c}  ×")
                chip.setFixedHeight(26)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setToolTip(f"Quitar {pref_c} del lote mixto")
                chip.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['surface']}; color: {_P['text_primary']};"
                    f" border: 1px solid {_P['border_strong']}; border-radius: 13px;"
                    f" padding: 2px 10px; font-size: 11.5px; font-weight: 600; }}"
                    f"QPushButton:hover {{ border-color: {_P['brand_accent']}; color: {_P['brand_accent']}; }}"
                )
                chip.clicked.connect(lambda _chk=False, p=pref_c: self._remove_mixed_chip(p))
                self._mix_chips_lay.addWidget(chip)
        self._mix_chips_lay.addStretch(1)
        tot = sum(self._lote_mixto_counts.values())
        if hasattr(self, "_lbl_mix_total"):
            self._lbl_mix_total.setText(f"{tot} / 50 doc(s)")

    def _remove_mixed_chip(self, code: str) -> None:
        self._lote_mixto_counts[code] = 0
        if code in self._mixed_doc_cards:
            self._mixed_doc_cards[code].set_count(0, emit=False)
        self._on_mixed_selection_changed()

    def _on_mixed_selection_changed(self) -> None:
        self._render_mixed_chips()
        tot = sum(self._lote_mixto_counts.values())
        if tot >= 1:
            self._enable_card(self._card_step3)
            self._card_step4.setVisible(True)
            self._enable_card(self._card_step4)
        else:
            self._card_step3.setEnabled(False)
            self._card_step4.setEnabled(False)
        self._actualizar_visibilidad_step3()
        self._on_params_changed()
        self._actualizar_resumen()

    def _actualizar_visibilidad_step3(self) -> None:
        """Sincroniza paneles condicionales del Paso 3 tanto en Modo Simple como en Lote Mixto."""
        is_mixed = getattr(self, "_lote_mixto_activo", False)
        if is_mixed:
            c = self._lote_mixto_counts
            es_os = c.get("OS", 0) > 0
            es_rma = c.get("RMA", 0) > 0
            es_re = c.get("RE", 0) > 0
            es_lv = c.get("LV", 0) > 0
            es_osob = c.get("OSOB", 0) > 0
            es_osocc = c.get("OSOCC", 0) > 0
            es_osoi = c.get("OSOI", 0) > 0
            es_osocs = c.get("OSOCS", 0) > 0
            es_obs_eq = es_osoi or es_osocs
            eq_needed = max(1, c.get("OS", 0) + c.get("OSOB", 0) + c.get("OSOCC", 0))
        else:
            tipo = getattr(self, "_tipo_doc", "")
            es_os = (tipo == "OS")
            es_rma = (tipo == "RMA")
            es_re = (tipo == "RE")
            es_lv = (tipo == "LV")
            es_osob = (tipo == "OSOB")
            es_osocc = (tipo == "OSOCC")
            es_osoi = (tipo == "OSOI")
            es_osocs = (tipo == "OSOCS")
            es_obs_eq = es_osoi or es_osocs
            eq_needed = self.spn_cantidad.value() if hasattr(self, "spn_cantidad") else 1

        if hasattr(self, "_widget_col_cant"):
            self._widget_col_cant.setVisible(not is_mixed)
        if hasattr(self, "_widget_folio_inicial_row"):
            self._widget_folio_inicial_row.setVisible(not is_mixed)
        if hasattr(self, "_frame_osocc_destino"):
            self._frame_osocc_destino.setVisible(es_osocc)
        if hasattr(self, "_frame_obs_equipo_destino"):
            self._frame_obs_equipo_destino.setVisible(es_obs_eq)
            if es_obs_eq and hasattr(self, "spn_obs_equipo_cantidad"):
                self.spn_obs_equipo_cantidad.setSuffix(
                    " indicador(es)" if (es_osoi and not es_osocs)
                    else (" caja(s)" if (es_osocs and not es_osoi) else " equipo(s)")
                )
        if hasattr(self, "_frame_re_estructura"):
            self._frame_re_estructura.setVisible(es_re)
        if hasattr(self, "_frame_rma_items"):
            self._frame_rma_items.setVisible(es_rma)
        if hasattr(self, "_frame_lv_basculas"):
            self._frame_lv_basculas.setVisible(es_lv)
        if hasattr(self, "_widget_row_tipo_serv"):
            self._widget_row_tipo_serv.setVisible(es_os)
        if hasattr(self, "_widget_row_exc"):
            self._widget_row_exc.setVisible(es_os)
        if hasattr(self, "_widget_equipos_section"):
            self._widget_equipos_section.setVisible(es_os or es_osob or es_osocc)
            if is_mixed and (es_os or es_osob or es_osocc):
                self._update_equipos_section(eq_needed)
        if hasattr(self, "_frame_calibracion") and not es_os:
            self._frame_calibracion.setVisible(False)
        if hasattr(self, "btn_llenar_digital"):
            if is_mixed:
                show_dig = (self._modalidad in ("DIGITAL", "HIBRIDO")) and any(
                    v > 0 for k, v in self._lote_mixto_counts.items() if k not in ("LP", "LV")
                )
            else:
                show_dig = (self._modalidad in ("DIGITAL", "HIBRIDO")) and (
                    getattr(self, "_tipo_doc", "") in ("OS", "RE", "RMA", "OSOB", "OSOCC", "OSOI", "OSOCS")
                )
            self.btn_llenar_digital.setVisible(show_dig or bool(getattr(self, "_ultimo_folio_digital", "")))
            self.btn_llenar_digital.setEnabled(True)

    def _prefetch_mixed_folios_async(self) -> None:
        if not getattr(self, "_lote_mixto_activo", False) or getattr(self, "_mixed_prefetch_inflight", False):
            return
        es_ent = self._es_modo_entrenamiento()
        needed = [
            k for k, v in self._lote_mixto_counts.items()
            if int(v or 0) > 0 and (k, es_ent) not in self._mixed_folios_cache
        ]
        if not needed:
            return
        self._mixed_prefetch_inflight = True
        parent_ref = self

        class _Sig(QObject):
            done = pyqtSignal(dict)

        sig = _Sig(self)
        sig.done.connect(lambda res: parent_ref._on_mixed_folios_prefetched(res, sig))

        class _Task(QRunnable):
            def run(self):
                out = {}
                try:
                    for pref_t in needed:
                        out[(pref_t, es_ent)] = parent_ref._obtener_siguiente_folio(pref_t)
                except Exception:
                    pass
                sig.done.emit(out)

        QThreadPool.globalInstance().start(_Task())

    def _on_mixed_folios_prefetched(self, mapping: dict, _sig_holder=None) -> None:
        self._mixed_prefetch_inflight = False
        if isinstance(mapping, dict):
            self._mixed_folios_cache.update(mapping)
        if getattr(self, "_lote_mixto_activo", False):
            self._actualizar_resumen()

    def _actualizar_resumen(self):
        """Actualiza el bloque 4 (Confirmar y Ejecutar) con el resumen y el folio."""
        cliente  = self.cmb_cliente.currentText().strip()       if hasattr(self, 'cmb_cliente')       else ""
        sucursal = self.cmb_sucursal.currentText().strip()      if hasattr(self, 'cmb_sucursal')      else ""
        tecnico  = self.cmb_tecnico.currentText().strip()       if hasattr(self, 'cmb_tecnico')       else ""
        servicio = self.cmb_tipo_servicio.currentText().strip() if hasattr(self, 'cmb_tipo_servicio') else ""
        cant     = getattr(self.spn_cantidad, 'value', lambda: 1)() if hasattr(self, 'spn_cantidad') else 1

        if getattr(self, "_lote_mixto_activo", False):
            from services.lote_format import DOC_PREFIX_ORDER
            es_ent = self._es_modo_entrenamiento()
            parts_cnt = []
            folios_est = []
            total_m = 0
            for p_k in DOC_PREFIX_ORDER:
                q_k = int(self._lote_mixto_counts.get(p_k, 0) or 0)
                if q_k > 0:
                    total_m += q_k
                    parts_cnt.append(f"{q_k} {p_k}")
                    base_f = self._mixed_folios_cache.get((p_k, es_ent))
                    if base_f:
                        if q_k == 1:
                            folios_est.append(base_f)
                        else:
                            fp = base_f.split("-")
                            if len(fp) >= 2 and fp[-1].isdigit():
                                n0 = int(fp[-1])
                                pfx = "-".join(fp[:-1])
                                n1 = n0 + q_k - 1
                                is_pad3 = p_k in ("OSOB", "OSOCC", "OSOI", "OSOCS") or base_f.upper().startswith("ENT-")
                                f_end = f"{pfx}-{n1:03d}" if is_pad3 else f"{pfx}-{n1}"
                                folios_est.append(f"{base_f}–{f_end}")
                            else:
                                folios_est.append(f"{q_k}×{p_k}")
                    else:
                        folios_est.append(f"{q_k}×{p_k} (consecutivo en servidor)")
            html  = f"<b>Cliente:</b> {cliente or '—'} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Sucursal:</b> {sucursal or '—'}<br>"
            html += f"<b>Técnico:</b> {tecnico or '—'}<br>"
            if self._lote_mixto_counts.get("OS", 0) > 0 and servicio:
                html += f"<b>Servicio (OS):</b> {servicio}<br>"
            html += f"<b>Composición Lote Mixto:</b> {' · '.join(parts_cnt) or 'Sin seleccionar'} &nbsp;({total_m} documento(s) en 1 lote)"
            if hasattr(self, '_lbl_resumen'):
                self._lbl_resumen.setText(html)
            if hasattr(self, 'lbl_folio_rango'):
                if folios_est:
                    self.lbl_folio_rango.setText(
                        f"▶  Folios independientes del lote mixto: <b>{' &nbsp;·&nbsp; '.join(folios_est)}</b>"
                    )
                else:
                    self.lbl_folio_rango.setText("▶  Selecciona al menos un documento en el Paso 2.")
            return

        html  = f"<b>Cliente:</b> {cliente} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Sucursal:</b> {sucursal}<br>"
        html += f"<b>Técnico:</b> {tecnico}<br>"
        if getattr(self, '_tipo_doc', '') == 'OS':
            html += f"<b>Servicio:</b> {servicio}<br>"
        elif getattr(self, '_tipo_doc', '') == 'OSOCC' and hasattr(self, 'spn_osocc_cantidad_celdas'):
            _nc_osocc = self.spn_osocc_cantidad_celdas.value()
            html += f"<b>Celdas por formato:</b> {_nc_osocc} celda(s) en un solo folio/PDF<br>"
        elif getattr(self, '_tipo_doc', '') == 'OSOI' and hasattr(self, 'spn_obs_equipo_cantidad'):
            _n_ind = self.spn_obs_equipo_cantidad.value()
            html += f"<b>Indicadores por formato:</b> {_n_ind} indicador(es) en un solo folio/PDF<br>"
        elif getattr(self, '_tipo_doc', '') == 'OSOCS' and hasattr(self, 'spn_obs_equipo_cantidad'):
            _n_caj = self.spn_obs_equipo_cantidad.value()
            html += f"<b>Cajas sumadoras por formato:</b> {_n_caj} caja(s) en un solo folio/PDF<br>"
        html += f"<b>Cantidad de Formatos a generar:</b> {cant}"

        if hasattr(self, '_lbl_resumen'):
            self._lbl_resumen.setText(html)

        # 2. Auto-poblar el folio si el campo está vacío
        if hasattr(self, 'input_folio_inicial') and not self.input_folio_inicial.text().strip():
            tipo_doc  = getattr(self, '_tipo_doc', 'OS') or "OS"
            nxt_folio = self._obtener_siguiente_folio(tipo_doc) if hasattr(self, '_obtener_siguiente_folio') else f"{tipo_doc}-26-1"
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.setText(str(nxt_folio))
            self.input_folio_inicial.setEnabled(True)
            self.input_folio_inicial.setReadOnly(False)
            self.input_folio_inicial.blockSignals(False)

        # 3. Etiqueta de rango en tiempo real — siempre se recalcula
        if hasattr(self, 'lbl_folio_rango'):
            folio_base = self.input_folio_inicial.text().strip() if hasattr(self, 'input_folio_inicial') else ""
            if folio_base:
                parts = folio_base.split("-")
                if len(parts) >= 2 and parts[-1].isdigit():
                    num_inicio = int(parts[-1])
                    prefix     = "-".join(parts[:-1])
                    if cant == 1:
                        self.lbl_folio_rango.setText(
                            f"▶  Se generará el folio: "
                            f"<b>{folio_base}</b>"
                        )
                    else:
                        num_fin    = num_inicio + cant - 1
                        folio_fin  = f"{prefix}-{num_fin:03d}" if prefix.upper().startswith(("OSOB", "OSOCC", "OSOI", "OSOCS")) else f"{prefix}-{num_fin}"
                        self.lbl_folio_rango.setText(
                            f"▶  Se generará el lote de <b>{cant} folios</b>: "
                            f"<b>{folio_base}</b> al <b>{folio_fin}</b>"
                        )
                else:
                    # Folio sin número al final (formato libre)
                    self.lbl_folio_rango.setText(
                        f"▶  Se generarán <b>{cant}</b> folio(s) a partir de <b>{folio_base}</b>"
                    )
            else:
                self.lbl_folio_rango.setText("")

    def _validar_formulario(self):
        """No bloquea botones, solo actualiza la interfaz visual y fuerza la activación incondicional."""
        try:
            self._actualizar_resumen()
            
            # 5. Forzar activación inmediata incondicional de los botones
            if hasattr(self, 'btn_ejecutar'):
                self.btn_ejecutar.setEnabled(True)
            if hasattr(self, 'btn_generar_pdf'):
                self.btn_generar_pdf.setEnabled(True)
            if hasattr(self, '_btn_imprimir'):
                self._btn_imprimir.setEnabled(True)
            
            return True

        except Exception as e:
            logger.warning(f"Error en validación de formulario: {e}")
            if hasattr(self, 'btn_ejecutar'):
                self.btn_ejecutar.setEnabled(True)
            if hasattr(self, 'btn_generar_pdf'):
                self.btn_generar_pdf.setEnabled(True)
            if hasattr(self, '_btn_imprimir'):
                self._btn_imprimir.setEnabled(True)
            return True

    def _on_modalidad(self, modalidad: str) -> None:
        """Paso 1 completado → habilitar paso 2."""
        self._modalidad = modalidad
        self._tipo_doc  = ""

        # Marcar visualmente las 3 tarjetas de modalidad
        for card, key in [
            (self._card_digital,  "DIGITAL"),
            (self._card_fisico,   "FISICO"),
            (self._card_hibrido,  "HIBRIDO"),
        ]:
            card.blockSignals(True)
            card.setChecked(modalidad == key)
            if hasattr(card, '_apply_style'):
                card._apply_style(modalidad == key)
            card.blockSignals(False)

        # Restablecer selección de documento
        self._doc_group.setExclusive(False)
        for btn in [self._card_os, self._card_rma, self._card_re, self._card_lp, self._card_lv, self._card_obs]:
            btn.blockSignals(True)
            btn.setChecked(False)
            if hasattr(btn, '_apply_style'): btn._apply_style(False)
            btn.blockSignals(False)
        self._doc_group.setExclusive(True)
        if hasattr(self, "_obs_sub_group"):
            self._obs_sub_group.setExclusive(False)
            for sub_btn in self._obs_sub_group.buttons():
                sub_btn.blockSignals(True)
                sub_btn.setChecked(False)
                if hasattr(sub_btn, '_apply_style'): sub_btn._apply_style(False)
                sub_btn.blockSignals(False)
            self._obs_sub_group.setExclusive(True)
        if hasattr(self, "_frame_obs_subgrupo"):
            self._frame_obs_subgrupo.setVisible(False)
        if hasattr(self, "btn_llenar_digital"):
            self.btn_llenar_digital.setVisible(modalidad in ("DIGITAL", "HIBRIDO") and bool(getattr(self, "_ultimo_folio_digital", "")))

        # Habilitar paso 2
        self._enable_card(self._card_step2)
        if getattr(self, "_lote_mixto_activo", False):
            self._set_lote_mixto_mode(True)

        # Actualizar botón de acción según modalidad
        if modalidad == "DIGITAL":
            self.btn_ejecutar.setText("Asignar y Sincronizar a Tablet")
            self.btn_ejecutar.setProperty("variant", "primary")
        elif modalidad == "HIBRIDO":
            self.btn_ejecutar.setText("Generar Híbrido (PDF + Tablet)")
            self.btn_ejecutar.setProperty("variant", "amber")
        else:
            self.btn_ejecutar.setText("Generar e Imprimir PDF")
            self.btn_ejecutar.setProperty("variant", "primary")
        repolish_widget(self.btn_ejecutar)

        self._update_title()
        self.btn_ejecutar.setEnabled(True)
        
        # Si ya había un tipo seleccionado antes, refrescar pasos 3 y 4
        if getattr(self, '_tipo_doc', ''):
            self._mostrar_pasos_3_y_4()

    def _rma_add_item_row(self) -> None:
        """Agrega una fila de ítem (Cantidad / N° Parte / Descripción / N° Serie) a la tabla RMA."""
        row_widget = QWidget()
        row_widget.setStyleSheet("background: transparent;")
        row_lay = QHBoxLayout(row_widget)
        row_lay.setContentsMargins(0, 2, 0, 2)
        row_lay.setSpacing(0)

        le_cant   = QLineEdit(); le_cant.setPlaceholderText("1");   le_cant.setMinimumHeight(34)
        le_parte  = QLineEdit(); le_parte.setPlaceholderText("RL-000");  le_parte.setMinimumHeight(34)
        le_desc   = QLineEdit(); le_desc.setPlaceholderText("Descripción del material"); le_desc.setMinimumHeight(34)
        le_serie  = QLineEdit(); le_serie.setPlaceholderText("N° Serie (opcional)");  le_serie.setMinimumHeight(34)

        btn_del = QPushButton("×")
        btn_del.setFixedSize(28, 28)
        btn_del.setToolTip("Quitar fila")
        btn_del.setProperty("variant", "ghostDanger")

        row_lay.addWidget(le_cant,  stretch=1)
        row_lay.addSpacing(4)
        row_lay.addWidget(le_parte, stretch=2)
        row_lay.addSpacing(4)
        row_lay.addWidget(le_desc,  stretch=4)
        row_lay.addSpacing(4)
        row_lay.addWidget(le_serie, stretch=2)
        row_lay.addSpacing(4)
        row_lay.addWidget(btn_del)

        row_data = {
            "widget":   row_widget,
            "cantidad": le_cant,
            "parte":    le_parte,
            "desc":     le_desc,
            "serie":    le_serie,
        }
        self._rma_item_rows.append(row_data)
        self._rma_items_container.addWidget(row_widget)

        def _remove():
            row_widget.setParent(None)
            if row_data in self._rma_item_rows:
                self._rma_item_rows.remove(row_data)
        btn_del.clicked.connect(_remove)

    # ─── Helpers para el panel LV de básculas ────────────────────────────────
    _LE_STYLE = ""
    _TIPOS_BASCULA = [
        "", "Camionera", "Plataforma", "Tolva / Tanque",
        "Analítica", "Conteo", "Colgante / Grúa", "Banco",
    ]

    def _lv_add_bascula_row(self) -> None:
        """Agrega una fila de báscula al panel LV."""
        idx = len(self._lv_bascula_rows) + 1
        row_w = QWidget()
        row_w.setStyleSheet("background: transparent;")
        row_lay = QHBoxLayout(row_w)
        row_lay.setContentsMargins(0, 2, 0, 2)
        row_lay.setSpacing(4)

        # Número de báscula (etiqueta)
        lbl_n = QLabel(f"{idx}.")
        lbl_n.setFixedWidth(20)
        lbl_n.setProperty("role", "subSectionTitle")
        row_lay.addWidget(lbl_n)

        # Tag / ID
        le_tag = QLineEdit(); le_tag.setPlaceholderText("Tag/ID"); le_tag.setMinimumHeight(34)
        # Tipo de instrumento (combo)
        cmb_tipo = QComboBox()
        if hasattr(self, '_tipos_inst') and self._tipos_inst:
            cmb_tipo.addItem("", None)
            for tid, tnom in self._tipos_inst:
                cmb_tipo.addItem(str(tnom), int(tid))
        else:
            cmb_tipo.addItems(self._TIPOS_BASCULA)
        cmb_tipo.setMinimumHeight(34); cmb_tipo.setMinimumWidth(130)
        # Marca
        le_marca = QLineEdit(); le_marca.setPlaceholderText("Marca"); le_marca.setMinimumHeight(34)
        # Modelo
        le_modelo = QLineEdit(); le_modelo.setPlaceholderText("Modelo"); le_modelo.setMinimumHeight(34)
        # N° Serie
        le_serie = QLineEdit(); le_serie.setPlaceholderText("Serie"); le_serie.setMinimumHeight(34)
        # Cap. Máx.
        le_cap = QLineEdit(); le_cap.setPlaceholderText("Cap. Máx."); le_cap.setMinimumHeight(34)
        # Div. Mín.
        le_div = QLineEdit(); le_div.setPlaceholderText("Div. Mín."); le_div.setMinimumHeight(34)
        # Ubicación
        le_ubic = QLineEdit(); le_ubic.setPlaceholderText("Ubicación en Planta"); le_ubic.setMinimumHeight(34)

        # Botón eliminar
        btn_del = QPushButton("×")
        btn_del.setFixedSize(26, 26)
        btn_del.setToolTip("Quitar báscula")
        btn_del.setProperty("variant", "ghostDanger")

        for _w, _stretch in [
            (le_tag,    1), (cmb_tipo, 2), (le_marca,  1), (le_modelo, 1),
            (le_serie,  1), (le_cap,   1), (le_div,    1), (le_ubic,   2),
        ]:
            row_lay.addWidget(_w, stretch=_stretch)
        row_lay.addWidget(btn_del)

        row_data = {
            "widget":   row_w,
            "tag":      le_tag,
            "tipo":     cmb_tipo,
            "marca":    le_marca,
            "modelo":   le_modelo,
            "serie":    le_serie,
            "cap":      le_cap,
            "div":      le_div,
            "ubicacion": le_ubic,
        }
        self._lv_bascula_rows.append(row_data)
        self._lv_basculas_container.addWidget(row_w)

        def _remove():
            row_w.setParent(None)
            if row_data in self._lv_bascula_rows:
                self._lv_bascula_rows.remove(row_data)
            # Actualizar spinner
            if hasattr(self, "spn_lv_basculas"):
                self.spn_lv_basculas.blockSignals(True)
                self.spn_lv_basculas.setValue(len(self._lv_bascula_rows))
                self.spn_lv_basculas.blockSignals(False)
        btn_del.clicked.connect(_remove)

    def _lv_sync_bascula_rows(self, n: int) -> None:
        """Agrega o elimina filas LV para tener exactamente n."""
        while len(self._lv_bascula_rows) < n:
            self._lv_add_bascula_row()
        while len(self._lv_bascula_rows) > n:
            row = self._lv_bascula_rows.pop()
            row["widget"].setParent(None)

    def _lv_collect_basculas(self) -> list:
        """Recoge los datos de las filas de básculas LV."""
        result = []
        for row in getattr(self, "_lv_bascula_rows", []):
            result.append({
                "id_indicador":     row["tag"].text().strip(),
                "tipo_instrumento": row["tipo"].currentText().strip(),
                "marca":            row["marca"].text().strip(),
                "modelo":           row["modelo"].text().strip(),
                "numero_serie":     row["serie"].text().strip(),
                "capacidad_max":    row["cap"].text().strip(),
                "division_min":     row["div"].text().strip(),
                "ubicacion_interna": row["ubicacion"].text().strip(),
            })
        return result

    def _on_tipo_doc(self, tipo: str) -> None:
        """Paso 2 completado → habilitar paso 3 y adaptar la UI segun el tipo de documento."""
        self._tipo_doc = tipo
        is_obs_sub = tipo in ("OSOB", "OSOCC", "OSOI", "OSOCS")

        # Forzar visualmente el estado de selección de la tarjeta de documento
        self._doc_group.setExclusive(False)
        for c, t in [(self._card_os, "OS"), (self._card_rma, "RMA"),
                     (self._card_re, "RE"), (self._card_lp, "LP"),
                     (self._card_lv, "LV"), (self._card_obs, "OBS")]:
            sel = (t == "OBS") if is_obs_sub else (tipo == t)
            c.blockSignals(True)
            c.setChecked(sel)
            if hasattr(c, '_apply_style'):
                c._apply_style(sel)
            c.blockSignals(False)
        self._doc_group.setExclusive(True)

        if hasattr(self, "_frame_obs_subgrupo"):
            self._frame_obs_subgrupo.setVisible(is_obs_sub)
        if hasattr(self, "_obs_sub_group"):
            self._obs_sub_group.setExclusive(False)
            for c, t in [(self._card_osob, "OSOB"), (self._card_osocc, "OSOCC"),
                         (self._card_osoi, "OSOI"), (self._card_osocs, "OSOCS")]:
                sel_sub = (tipo == t)
                c.blockSignals(True)
                c.setChecked(sel_sub)
                if hasattr(c, '_apply_style'):
                    c._apply_style(sel_sub)
                c.blockSignals(False)
            self._obs_sub_group.setExclusive(True)

        es_re    = (tipo == "RE")
        es_rma   = (tipo == "RMA")
        es_os    = (tipo == "OS")
        es_lv    = (tipo == "LV")
        es_osob  = (tipo == "OSOB")
        es_osocc = (tipo == "OSOCC")
        es_osoi  = (tipo == "OSOI")
        es_osocs = (tipo == "OSOCS")
        es_obs_eq = es_osoi or es_osocs

        # Bloque Destino y Cantidad OSOI / OSOCS labels
        if es_obs_eq and hasattr(self, "spn_obs_equipo_cantidad"):
            self.spn_obs_equipo_cantidad.setSuffix(" indicador(es)" if es_osoi else " caja(s)")
            if hasattr(self, "_lbl_obs_eq_cant"):
                self._lbl_obs_eq_cant.setText(
                    "Cantidad de Indicadores en este Folio  <span style='color:#F03E55'>*</span>"
                    if es_osoi else
                    "Cantidad de Cajas Sumadoras en este Folio  <span style='color:#F03E55'>*</span>"
                )
            if hasattr(self, "_lbl_obs_eq_orig"):
                self._lbl_obs_eq_orig.setText(
                    f"Origen del Equipo ({tipo})  <span style='color:#F03E55'>*</span>"
                )

        self._actualizar_visibilidad_step3()

        # Adaptar tarjetas de instrumento según sea OS, OSOB u OSOCC
        if hasattr(self, "_equipo_cards"):
            for card in self._equipo_cards:
                if hasattr(card, "set_osob_mode"):
                    card.set_osob_mode(es_osob)
                if hasattr(card, "set_osocc_mode"):
                    card.set_osocc_mode(es_osocc)
                if es_os:
                    card.set_calibracion_visible(self._servicio_requiere_calibracion())
                    card.set_inspeccion_visible(self._servicio_requiere_inspeccion())

        # Frame de Calibración → siempre oculto al cambiar tipo de doc;
        # _on_params_changed lo mostrará si aplica según el tipo de servicio.
        if hasattr(self, "_frame_calibracion") and not es_os:
            self._frame_calibracion.setVisible(False)

        # CORRECCIÓN CRÍTICA: limpiar siempre el campo de folio al cambiar tipo de
        # documento para que se recalcule con el prefijo correcto (RMA, RE, LP, LV, OS).
        # Sin este clear, un folio 'OS-26-646' persiste aunque el usuario seleccione RMA.
        if hasattr(self, 'input_folio_inicial'):
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.clear()   # forzar recarga con prefijo correcto
            # Actualizar placeholder dinamicamente con el prefijo del tipo seleccionado
            anio2 = str(__import__('datetime').date.today().year)[2:]
            self.input_folio_inicial.setPlaceholderText(f"Ej: {tipo}-{anio2}-001")
            self.input_folio_inicial.blockSignals(False)

        self._mostrar_pasos_3_y_4()

    def _mostrar_pasos_3_y_4(self):
        """Despliega y habilita forzosamente los pasos 3 y 4 del asistente."""
        self._enable_card(self._card_step3)
        self._card_step4.setVisible(True)
        self._enable_card(self._card_step4)

        # CORRECCIÓN: siempre recalcular el folio (el campo fue limpiado en _on_tipo_doc).
        # Si el campo ya tiene un valor escrito manualmente por el usuario se respeta.
        if hasattr(self, 'input_folio_inicial') and not self.input_folio_inicial.text().strip():
            tipo_doc  = getattr(self, '_tipo_doc', 'OS') or "OS"
            nxt_folio = (
                self._obtener_siguiente_folio(tipo_doc)
                if hasattr(self, '_obtener_siguiente_folio')
                else f"{tipo_doc}-{str(__import__('datetime').date.today().year)[2:]}-1"
            )
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.setText(str(nxt_folio))
            self.input_folio_inicial.setEnabled(True)
            self.input_folio_inicial.setReadOnly(False)
            self.input_folio_inicial.blockSignals(False)

        if hasattr(self, '_on_params_changed'):
            self._on_params_changed()


    def _on_tipo_estructura_changed(self) -> None:
        """Muestra/oculta controles de Instalación y N° Secciones según tipo de estructura."""
        es_camionera = self.cmb_tipo_estructura.currentText() == "Camionera"
        self._widget_camionera_extra.setVisible(es_camionera)

    def _on_celdas_homogeneas_changed(self) -> None:
        """Muestra/oculta el Grupo B de celdas según si son mixtas (NO Homogéneas)."""
        mixtas = self.cmb_celdas_homogeneas.currentIndex() == 1  # 0=SÍ, 1=NO
        self._widget_grupo_b.setVisible(mixtas)

    def _update_title(self) -> None:
        tipo_str = {"DIGITAL": "Digital — Tablet", "FISICO": "Físico — Impresión Calca"}.get(
            self._modalidad, ""
        )
        self._lbl_title.setText(
            ""
            f"Asistente de Generación — {tipo_str}"
        )

    def _on_cambiar_consecutivo(self):
        """Permite a un administrador cambiar el número consecutivo actual en la BD."""
        if not _HAS_DB or not _db_pool:
            QMessageBox.warning(self, "Modo Demo", "No se puede editar el consecutivo en modo offline/demo.")
            return

        tipo = self._tipo_doc
        if not tipo:
            QMessageBox.warning(self, "Aviso", "Selecciona primero un tipo de documento.")
            return

        from PyQt6.QtWidgets import QInputDialog
        from datetime import date
        anio = date.today().year

        nuevo_consecutivo, ok = QInputDialog.getInt(
            self, "Editar Consecutivo",
            f"Introduce el nuevo consecutivo base para {tipo}-{str(anio)[2:]}:",
            1, 1, 99999
        )
        if ok:
            try:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE control_folios SET ultimo_consecutivo = %s, updated_at = NOW() WHERE tipo_folio = %s AND anio = %s",
                            (nuevo_consecutivo - 1, tipo, anio)
                        )
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
                fmt_num = f"{nuevo_consecutivo:03d}" if str(tipo).upper() in ("OSOB", "OSOCC", "OSOI", "OSOCS") else f"{nuevo_consecutivo}"
                QMessageBox.information(self, "Éxito", f"El próximo folio será {tipo}-{str(anio)[2:]}-{fmt_num}")
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Error al actualizar consecutivo: {e}")

    # ══════════════════════════════════════════════════════════════════════════
    # EJECUTAR
    # ══════════════════════════════════════════════════════════════════════════
    def _validate_catalogs(self) -> bool:
        """
        Verifica que haya al menos un cliente y un técnico registrados
        en los QComboBox antes de permitir la generación de un formato.

        Retorna True si todo está OK para continuar.
        Retorna False y muestra QMessageBox si falta algún catálogo.
        """
        sin_clientes = self.cmb_cliente.count() <= 1   # solo el placeholder
        sin_tecnicos = self.cmb_tecnico.count() <= 1   # solo el placeholder

        # Validar cliente seleccionado (opcional en OSOCC / OSOI / OSOCS Stock / Taller Interno)
        cliente_data = self.cmb_cliente.currentData()
        if getattr(self, "_lote_mixto_activo", False):
            es_osocc_sin_cli = (not self._mixed_requires_cliente()) and (cliente_data is None)
        else:
            es_osocc_sin_cli = self._es_obs_stock() or (
                getattr(self, "_tipo_doc", "") in ("OSOCC", "OSOI", "OSOCS") and cliente_data is None
            )
        sin_seleccion_cliente = (cliente_data is None) and not es_osocc_sin_cli

        if sin_clientes and not es_osocc_sin_cli:
            QMessageBox.information(
                self,
                "Sin clientes registrados",
                "No hay clientes / razones sociales registradas en el sistema.\n\n"
                "Por favor, ve al módulo ‘Catálogos’ y da de alta al menos "
                "un cliente antes de generar un formato.",
            )
            return False

        if sin_tecnicos:
            QMessageBox.information(
                self,
                "Sin técnicos registrados",
                "No hay técnicos registrados en el sistema.\n\n"
                "Por favor, ve al módulo ‘Catálogos’ y da de alta al menos "
                "un técnico antes de generar un formato.",
            )
            return False

        if sin_seleccion_cliente:
            QMessageBox.warning(
                self,
                "Cliente requerido",
                "Debes seleccionar un Cliente / Razón Social antes de continuar.",
            )
            return False

        return True

    def _ejecutar(self) -> None:
        """Valida catálogos y procesa según modalidad elegida, mostrando QMessageBox si faltan campos."""
        cliente = self.cmb_cliente.currentText().strip() if hasattr(self, 'cmb_cliente') else ""
        sucursal = self.cmb_sucursal.currentText().strip() if hasattr(self, 'cmb_sucursal') else ""
        tecnico = self.cmb_tecnico.currentText().strip() if hasattr(self, 'cmb_tecnico') else ""
        servicio = self.cmb_tipo_servicio.currentText().strip() if hasattr(self, 'cmb_tipo_servicio') else ""
        is_mixed = getattr(self, "_lote_mixto_activo", False)
        tipo_doc = getattr(self, '_tipo_doc', 'OS') or 'OS'

        if is_mixed:
            tot_m = sum(self._lote_mixto_counts.values())
            if tot_m < 1:
                QMessageBox.warning(
                    self, "Lote Mixto Vacío",
                    "Agrega al menos 1 tipo de documento (ej. 1 OS + 1 RMA) en el Paso 2.",
                )
                return
            es_osocc_libre = not self._mixed_requires_cliente()
            req_srv = self._lote_mixto_counts.get("OS", 0) > 0
        else:
            es_osocc_libre = (
                self._es_obs_stock()
                or (
                    tipo_doc in ("OSOCC", "OSOI", "OSOCS")
                    and (not cliente or "Selecciona" in cliente or "—" in cliente)
                )
            )
            req_srv = (tipo_doc == "OS")

        faltan = []
        if not es_osocc_libre:
            if not cliente or "Selecciona" in cliente or "—" in cliente: faltan.append("Cliente / Razón Social")
            if not sucursal or "Selecciona" in sucursal or "—" in sucursal: faltan.append("Sucursal / Planta")
        if not tecnico or "Selecciona" in tecnico or "—" in tecnico or not self.cmb_tecnico.currentData(): faltan.append("Técnico Asignado")
        vendedor_sel = self.cmb_vendedor.currentText().strip() if hasattr(self, "cmb_vendedor") else ""
        if not vendedor_sel or "Selecciona" in vendedor_sel or "—" in vendedor_sel:
            faltan.append("Vendedor Solicitante")
        if req_srv and (not servicio or "Selecciona" in servicio or "—" in servicio): faltan.append("Tipo de Servicio")
        
        if faltan:
            QMessageBox.warning(
                self, 
                "Campos Incompletos", 
                "Por favor completa los siguientes campos obligatorios para continuar:\n\n• " + "\n• ".join(faltan)
            )
            return

        if (not is_mixed) and hasattr(self, 'input_folio_inicial') and not self.input_folio_inicial.text().strip():
            fallback = self._obtener_siguiente_folio(tipo_doc) if hasattr(self, '_obtener_siguiente_folio') else f"{tipo_doc}-26-549"
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.setText(str(fallback))
            self.input_folio_inicial.blockSignals(False)

        if not self._validate_catalogs():
            return
            
        try:
            # Guardar historial de equipos del cliente seleccionado
            datos = self._collect_datos()
            self._save_cliente_instrumentos(datos)
            
            if self._modalidad == "FISICO":
                self._generar_pdf()
            else:
                self._asignar_tablet()
        except Exception as e:
            logger.exception("Error inesperado en _ejecutar: %s", e)
            QMessageBox.critical(
                self, "Error Inesperado",
                f"Ocurrió un error al procesar el formulario:\n\n{e}\n\nLos datos en pantalla se mantendrán para que puedas corregirlos o reintentar."
            )


    def _get_inicial_calibrador(self) -> str:
        """Obtiene la inicial seleccionada en el formulario global o retorna vacío."""
        if hasattr(self, 'btn_inicial_j') and self.btn_inicial_j.isChecked():
            return "J"
        elif hasattr(self, 'btn_inicial_i') and self.btn_inicial_i.isChecked():
            return "I"
        elif hasattr(self, 'btn_inicial_a') and self.btn_inicial_a.isChecked():
            return "A"
        return ""

    def _get_numero_cca(self) -> str:
        """Obtiene el texto del CCA global si existe."""
        if hasattr(self, 'input_numero_cca'):
            return self.input_numero_cca.text().strip()
        elif hasattr(self, 'le_numero_cca'):
            return self.le_numero_cca.text().strip()
        return ""

    def _generar_pdf(self) -> None:
        """Reserva folios y genera un único PDF con todos los folios del lote."""
        self._set_loading(True)
        try:
            datos = self._collect_datos()
            registros = self._reservar_folios(datos)
            self._set_loading(False)

            if registros:
                try:
                    pdf_path = self._generar_pdf_lote(registros, datos)
                    folios_str = ", ".join(registros)
                    if not datos.get("es_lote_mixto"):
                        self._avanzar_folio_ui(registros)
                    else:
                        self._mixed_folios_cache.clear()
                    msg_resumen = (
                        f"{datos.get('resumen_lote', '')}\nFolios: {folios_str}"
                        if datos.get("es_lote_mixto")
                        else folios_str
                    )
                    QMessageBox.information(
                        self, "PDF Generado",
                        f"Se generaron {len(registros)} folio(s) en un solo PDF:\n"
                        f"{msg_resumen}\n\n"
                        f"Abriendo vista previa…"
                    )
                    self._abrir_pdf_preview(pdf_path)
                    self.reiniciar_formulario()
                except Exception as exc:
                    logger.exception("Error generando PDF lote: %s", exc)
                    QMessageBox.critical(
                        self, "Error en PDF",
                        f"No se pudo generar el PDF del lote:\n\n{exc}"
                    )
        except Exception as exc:
            self._set_loading(False)
            logger.exception("Error al generar PDF: %s", exc)
            QMessageBox.critical(self, "Error", f"No se pudo generar el PDF:\n\n{exc}")

    def _avanzar_folio_ui(self, folios_generados: list) -> None:
        """
        Refresca el campo 'input_folio_inicial' al próximo consecutivo disponible
        después de que se generó un lote exitosamente.

        Limpia el campo primero para forzar la re-consulta en _actualizar_resumen()
        y luego pide el nuevo consecutivo directamente a la BD, que ya fue
        actualizada por _reservar_folios().
        """
        if not hasattr(self, 'input_folio_inicial'):
            return
        try:
            tipo_doc = getattr(self, '_tipo_doc', 'OS') or 'OS'
            # Limpiar el campo primero: _actualizar_resumen solo auto-llena cuando está vacío
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.clear()
            self.input_folio_inicial.blockSignals(False)
            # Consultar nuevo consecutivo (control_folios ya fue actualizado en _reservar_folios)
            nuevo_folio = self._obtener_siguiente_folio(tipo_doc)
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.setText(nuevo_folio)
            self.input_folio_inicial.blockSignals(False)
            logger.info("[UI] Folio avanzado a: %s (tras generar: %s)",
                        nuevo_folio, ', '.join(str(f) for f in folios_generados))
        except Exception as exc:
            logger.warning("[UI] No se pudo avanzar el folio en la UI: %s", exc)


    def _asignar_tablet(self) -> None:
        """Reserva folios en modalidad DIGITAL / HÍBRIDO y los sincroniza con tablet."""
        self._set_loading(True)
        try:
            datos = self._collect_datos()
            es_hibrido = (self._modalidad == "HIBRIDO")
            datos["modalidad"]   = "Híbrido" if es_hibrido else "Digital"
            datos["sync_status"] = "PENDIENTE"

            registros = self._reservar_folios(datos, estado="Proceso")
            self._set_loading(False)

            cant_sol = int(datos.get("cantidad") or len(registros) or 1)
            if len(registros) != cant_sol:
                raise RuntimeError(
                    f"Se solicitaron {cant_sol} formato(s) pero solo se confirmaron {len(registros)}. "
                    "Operación abortada para evitar lotes incompletos."
                )

            if registros:
                if datos.get("es_lote_mixto"):
                    self._mixed_folios_cache.clear()
                else:
                    self._avanzar_folio_ui(registros)
                self._invalidate_sibling_swr_caches()
                tec = datos.get("tecnico_nombre", "el técnico asignado")
                info = "\n".join(f"  • {r}" for r in registros[:20])

                pdf_hib_path = ""
                if es_hibrido:
                    try:
                        pdf_hib_path = self._generar_pdf_lote(registros, datos)
                    except Exception as exc_hib:
                        logger.warning("PDF híbrido no pudo generarse: %s", exc_hib)

                extra_mix = ""
                if datos.get("es_lote_mixto"):
                    from services.lote_format import formatear_resumen_lote
                    res_m = formatear_resumen_lote(registros, modalidad=datos.get("modalidad", ""))
                    extra_mix = f"{res_m.get('etiqueta_lote', '')}\n\n"
                QMessageBox.information(
                    self, "Híbrido (PDF + Tablet)" if es_hibrido else "Asignado a Tablet",
                    f"Se crearon exactamente {len(registros)} de {cant_sol} formato(s):\n\n"
                    f"{extra_mix}{info}\n\n"
                    f"Aparecerán de inmediato en el dashboard de {tec}\n"
                    f"y se descargarán en la siguiente sincronización de la tablet."
                    + ("\n\nAbriendo PDF de respaldo…" if pdf_hib_path else "")
                )
                if pdf_hib_path:
                    self._abrir_pdf_preview(pdf_hib_path)

                from services.lote_format import extraer_prefijo_folio
                obs_eff = str(datos.get("observaciones") or datos.get("observaciones_tecnico") or "").strip()
                rma_items = list(datos.get("items") or datos.get("partidas") or [])

                res_ordenes = list((getattr(self, "_ultimo_resultado_lote_mixto", None) or {}).get("ordenes") or [])
                hermanos: list[dict] = []
                if res_ordenes:
                    for o_row in res_ordenes:
                        fol_o = str(o_row.get("folio_os") or o_row.get("folio") or "").strip()
                        pref_o, _, _, _ = extraer_prefijo_folio(fol_o)
                        t_o = str(o_row.get("tipo_documento") or pref_o or "OS").strip().upper()
                        base_o = {
                            **datos,
                            **o_row,
                            "folio_os": fol_o,
                            "folio": fol_o,
                            "tipo_documento": t_o,
                            "observaciones": obs_eff,
                            "observaciones_tecnico": obs_eff,
                        }
                        if t_o == "RMA":
                            base_o.update({
                                "folio_rma": fol_o,
                                "items": rma_items,
                                "partidas": rma_items,
                                "refacciones": rma_items,
                            })
                        hermanos.append(base_o)
                else:
                    for idx_r, fol_r in enumerate(registros, start=1):
                        pref_r, _, _, _ = extraer_prefijo_folio(fol_r)
                        t_r = str(pref_r or datos.get("tipo_doc") or "OS").upper()
                        base_r = {
                            **datos,
                            "folio_os": fol_r,
                            "folio": fol_r,
                            "orden_en_lote": idx_r,
                            "tipo_documento": t_r,
                            "observaciones": obs_eff,
                            "observaciones_tecnico": obs_eff,
                        }
                        if t_r == "RMA":
                            base_r.update({
                                "folio_rma": fol_r,
                                "items": rma_items,
                                "partidas": rma_items,
                                "refacciones": rma_items,
                            })
                        hermanos.append(base_r)

                first_doc = hermanos[0] if hermanos else {}
                self._ultimo_lote_hermanos_digital = hermanos
                self._ultimo_folio_digital = str(first_doc.get("folio_os") or registros[0])
                self._ultimo_os_data_digital = {
                    **first_doc,
                    "tipo_documento":          first_doc.get("tipo_documento") or datos.get("tipo_doc", ""),
                    "tipo_servicio":           first_doc.get("tipo_servicio") or datos.get("tipo_servicio_mapped", ""),
                    "cliente":                 datos.get("cliente", ""),
                    "cliente_destino":         datos.get("cliente_destino", datos.get("cliente", "")),
                    "sucursal_id":             datos.get("sucursal_id"),
                    "sucursal_nombre":         datos.get("sucursal_nombre", ""),
                    "correo_cliente":          datos.get("correo_cliente", ""),
                    "origen":                  datos.get("origen", ""),
                    "referencia":              datos.get("referencia", ""),
                    "indicadores":             datos.get("indicadores"),
                    "cajas_sumadoras":         datos.get("cajas_sumadoras"),
                    "cantidad_indicadores":    datos.get("cantidad_indicadores"),
                    "cantidad_cajas":          datos.get("cantidad_cajas"),
                    "tecnico_nombre":          datos.get("tecnico_nombre", ""),
                    "fecha":                   str(datos.get("fecha", "")),
                    "observaciones":           obs_eff,
                    "observaciones_tecnico":   obs_eff,
                    "observaciones_generales": datos.get("observaciones_generales", obs_eff),
                    "items":                   rma_items,
                    "partidas":                rma_items,
                    "refacciones":             rma_items,
                    "id_cliente":              datos.get("id_cliente", 0),
                }
                self.btn_llenar_digital.setVisible(True)
                try:
                    from core.app_session import AppSession
                    if hasattr(AppSession, 'dashboard_refresh') and AppSession.dashboard_refresh:
                        AppSession.dashboard_refresh()
                except Exception:
                    pass
                self.reiniciar_formulario()
        except Exception as exc:
            self._set_loading(False)
            logger.exception("Error al asignar a tablet: %s", exc)
            QMessageBox.critical(self, "Error", f"No se pudo asignar a tablet:\n\n{exc}")

    def _abrir_formulario_digital(self) -> None:
        """Abre el Formulario Digital para el último folio asignado o para el OSOI/OSOCS actual."""
        folio = self._ultimo_folio_digital
        os_data = dict(self._ultimo_os_data_digital or {})
        hermanos = list(getattr(self, "_ultimo_lote_hermanos_digital", []) or [])
        if not folio:
            tipo_cur = getattr(self, "_tipo_doc", "")
            if tipo_cur in ("OSOI", "OSOCS", "OSOCC", "OSOB"):
                datos = self._collect_datos()
                folio = str(datos.get("folio_base") or datos.get("folio") or f"{tipo_cur}-26-001").strip()
                os_data = {
                    **datos,
                    "folio_os": folio,
                    "tipo_documento": tipo_cur,
                    "tipo_servicio": datos.get("tipo_servicio_mapped", ""),
                }
            else:
                QMessageBox.information(
                    self, "Sin folio asignado",
                    "Primero debes completar el paso 'Asignar y Sincronizar a Tablet' "
                    "para generar un folio y luego llenar el formulario digital."
                )
                return

        try:
            from ui.dialogs.digital_service_dialog import open_digital_form
            id_cliente = os_data.get("id_cliente", 0)
            completado = open_digital_form(
                folio_os      = folio,
                os_data       = os_data,
                os_id         = int(os_data.get("id") or 0),
                id_cliente    = id_cliente,
                parent        = self,
                lote_hermanos = hermanos if len(hermanos) > 1 else None,
            )
            if completado:
                logger.info("Formulario digital completado para folio: %s", folio)
                self.btn_llenar_digital.setVisible(False)
                self._ultimo_folio_digital = ""
                self._ultimo_os_data_digital = {}
                self._ultimo_lote_hermanos_digital = []
                self.reiniciar_formulario()
        except Exception as exc:
            logger.exception("Error abriendo formulario digital: %s", exc)
            QMessageBox.critical(self, "Error", f"No se pudo abrir el formulario digital:\n\n{exc}")

    def _on_seleccionar_basculas_lote(self) -> None:
        """Abre el selector múltiple de básculas del cliente y autocompleta 1..K tarjetas."""
        if not self._current_catalog:
            QMessageBox.information(
                self,
                "Sin Básculas Registradas",
                "Este cliente aún no tiene básculas registradas en el Expediente Maestro.\n"
                "Puedes capturarlas manualmente y se guardarán automáticamente al generar la orden.",
            )
            return
        dlg = _SelectorBasculasDialog(self._current_catalog, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        seleccionadas = dlg.selected_equipos()
        if not seleccionadas:
            return
        max_cant = self.spn_cantidad.maximum()
        n = min(len(seleccionadas), max_cant)
        if hasattr(self, "_widget_equipos_section") and not self._widget_equipos_section.isVisible():
            self._widget_equipos_section.setVisible(True)
        self.spn_cantidad.setValue(n)
        self._update_equipos_section(n)
        for i in range(n):
            if i < len(self._equipo_cards):
                self._equipo_cards[i].apply_equipo_data(seleccionadas[i])

    # ══════════════════════════════════════════════════════════════════════════
    # ACTUALIZAR TARJETAS DE EQUIPO
    # ══════════════════════════════════════════════════════════════════════════
    def _update_equipos_section(self, n: int) -> None:
        """Agrega o elimina EquipoCard para que haya exactamente n tarjetas."""
        # Determinar si el servicio activo requiere calibración
        es_calib = self._servicio_requiere_calibracion()

        # Eliminar tarjetas sobrantes
        while len(self._equipo_cards) > n:
            card = self._equipo_cards.pop()
            self._equipos_container.removeWidget(card)
            card.deleteLater()

        # Agregar tarjetas faltantes
        es_inspec = self._servicio_requiere_inspeccion()
        _n_pts_global = 5
        try:
            if hasattr(self, 'cmb_puntos_exactitud'):
                _n_pts_global = int(self.cmb_puntos_exactitud.currentText())
        except Exception:
            pass
        while len(self._equipo_cards) < n:
            idx  = len(self._equipo_cards) + 1
            card = EquipoCard(idx, tipos_inst=self._tipos_inst)
            card.set_instrument_catalog(self._current_catalog)
            if hasattr(self, '_marcas_modelos') and self._marcas_modelos:
                card.set_marcas_modelos(self._marcas_modelos)
            if hasattr(self, '_tipos_inst') and self._tipos_inst:
                card.set_tipos_instrumento(self._tipos_inst)
            card.set_calibracion_visible(es_calib)   # visibilidad inmediata
            card.set_inspeccion_visible(es_inspec)   # visibilidad de hologramas
            card.set_puntos_exactitud(_n_pts_global) # sembrar con valor global
            if hasattr(card, "set_osob_mode"):
                card.set_osob_mode(getattr(self, "_tipo_doc", "") == "OSOB")
            if hasattr(card, "set_osocc_mode"):
                card.set_osocc_mode(getattr(self, "_tipo_doc", "") == "OSOCC")
            self._equipo_cards.append(card)
            self._equipos_container.addWidget(card)

    def _servicio_requiere_calibracion(self) -> bool:
        """Retorna True si el tipo de servicio seleccionado contiene 'calibraci'."""
        try:
            if not hasattr(self, 'cmb_tipo_servicio'):
                return True  # default seguro hasta que la UI esté lista
            texto = self.cmb_tipo_servicio.currentText().strip().lower()
            # Normalizar: quitar acentos para comparación robusta
            texto_norm = texto.replace('á','a').replace('é','e').replace('í','i').replace('ó','o').replace('ú','u')
            return "calibraci" in texto_norm
        except Exception:
            return True  # fallback seguro

    def _servicio_requiere_inspeccion(self) -> bool:
        """Retorna True si el tipo de servicio seleccionado contiene 'inspección' / 'inspeccion'."""
        try:
            if not hasattr(self, 'cmb_tipo_servicio'):
                return False  # default: no inspección hasta que la UI esté lista
            texto = self.cmb_tipo_servicio.currentText().strip().lower()
            # Normalizar acentos para comparación robusta
            texto_norm = texto.replace('á','a').replace('é','e').replace('í','i').replace('ó','o').replace('ú','u')
            return "inspecci" in texto_norm
        except Exception:
            return False  # fallback seguro

    def _on_tipo_servicio_changed(self) -> None:
        """Propaga la visibilidad de campos de calibración e inspección a todas las tarjetas activas."""
        es_calib   = self._servicio_requiere_calibracion()
        es_inspec  = self._servicio_requiere_inspeccion()
        for card in self._equipo_cards:
            try:
                card.set_calibracion_visible(es_calib)
                card.set_inspeccion_visible(es_inspec)
            except Exception:
                pass

    def _on_puntos_exactitud_changed(self) -> None:
        """Propaga el valor global de 'Puntos de Exactitud' a todas las tarjetas.
        El usuario puede ajustar cada tarjeta individualmente después.
        """
        try:
            n = int(self.cmb_puntos_exactitud.currentText())
        except Exception:
            return
        for card in self._equipo_cards:
            try:
                card.set_puntos_exactitud(n)
            except Exception:
                pass

    # ══════════════════════════════════════════════════════════════════════════
    # HELPERS
    # ══════════════════════════════════════════════════════════════════════════

    def _get_direccion_cliente(self, id_cliente) -> str:
        """
        Consulta la dirección del cliente en cat_clientes dado su ID.
        Retorna string vacío si no hay BD o el cliente no existe.
        """
        if not id_cliente:
            return ""
        try:
            if not _HAS_DB or not _db_pool:
                return ""
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COALESCE(direccion, '') FROM cat_clientes WHERE id = %s",
                        (id_cliente,)
                    )
                    row = cur.fetchone()
                conn.commit()
            finally:
                _db_pool.release_connection(conn)
            return str(row[0]) if row else ""
        except Exception as exc:
            logger.warning("No se pudo cargar dirección del cliente id=%s: %s", id_cliente, exc)
            return ""

    def _get_direccion_sucursal(self, sucursal_id) -> str:
        """
        Consulta la dirección de la sucursal en cliente_sucursales dado su ID.
        Retorna string vacío si no hay BD o la sucursal no existe.
        """
        if not sucursal_id:
            return ""
        try:
            if not _HAS_DB or not _db_pool:
                return ""
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COALESCE(direccion, '') FROM cliente_sucursales WHERE id = %s",
                        (sucursal_id,)
                    )
                    row = cur.fetchone()
                conn.commit()
            finally:
                _db_pool.release_connection(conn)
            return str(row[0]) if row else ""
        except Exception as exc:
            logger.warning("No se pudo cargar dirección de sucursal id=%s: %s", sucursal_id, exc)
            return ""

    # ══════════════════════════════════════════════════════════════════════════
    # COLLECT DATOS
    # ══════════════════════════════════════════════════════════════════════════
    def _save_cliente_instrumentos(self, datos: dict) -> None:
        """Guarda o actualiza los instrumentos del cliente en la BD."""
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                return
        except Exception:
            pass
        cliente_id = datos.get("id_cliente")
        if not cliente_id:
            return
            
        equipos = datos.get("equipos", [])
        
        try:
            from database.connection import DatabasePool
            pool = DatabasePool()
            with pool.transaction() as conn:
                with conn.cursor() as cur:
                    for eq in equipos:
                        # Si no hay ID Indicador ni Número de Serie, no se puede guardar como único
                        if not eq.get("equipo_id") and not eq.get("equipo_ns"):
                            continue
                            
                        # Upsert seguro sin ON CONFLICT: SELECT primero, luego INSERT o UPDATE
                        cur.execute(
                            "SELECT id FROM cliente_instrumentos WHERE cliente_id = %s AND id_indicador = %s AND numero_serie = %s",
                            (
                                cliente_id,
                                eq.get("equipo_id") or "",
                                eq.get("equipo_ns") or "",
                            )
                        )
                        ci_row = cur.fetchone()
                        if ci_row:
                            cur.execute(
                                """
                                UPDATE cliente_instrumentos SET
                                    marca          = %s,
                                    modelo         = %s,
                                    capacidad_max  = %s,
                                    division_min   = %s,
                                    ubicacion      = %s
                                WHERE id = %s
                                """,
                                (
                                    eq.get("equipo_marca"),
                                    eq.get("equipo_modelo"),
                                    eq.get("equipo_alcance"),
                                    eq.get("equipo_division"),
                                    eq.get("equipo_ubicacion"),
                                    ci_row[0],
                                )
                            )
                        else:
                            cur.execute(
                                """
                                INSERT INTO cliente_instrumentos
                                (cliente_id, id_indicador, marca, modelo, numero_serie, capacidad_max, division_min, ubicacion)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                """,
                                (
                                    cliente_id,
                                    eq.get("equipo_id") or "",
                                    eq.get("equipo_marca"),
                                    eq.get("equipo_modelo"),
                                    eq.get("equipo_ns") or "",
                                    eq.get("equipo_alcance"),
                                    eq.get("equipo_division"),
                                    eq.get("equipo_ubicacion"),
                                )
                            )
        except Exception as exc:
            logger.warning("Error guardando cliente_instrumentos: %s", exc)

    def _collect_rma_items(self) -> list:
        """Recoge los datos de la tabla de ítems RMA y los retorna como lista de dicts."""
        items = []
        for row in getattr(self, "_rma_item_rows", []):
            cant  = row["cantidad"].text().strip()
            parte = row["parte"].text().strip()
            desc  = row["desc"].text().strip()
            serie = row["serie"].text().strip()
            # Ignorar filas de plantilla totalmente vacías o valores por defecto
            if desc.lower() == "descripción del material" and (not parte or parte.lower() == "rl-000") and not serie:
                continue
            if desc or parte or serie:
                items.append({
                    "cantidad":      int(cant) if cant.isdigit() else (cant or "1"),
                    "no_parte":      parte,
                    "numero_parte":  parte,
                    "descripcion":   desc,
                    "serie":         serie,
                    "numero_serie":  serie,
                    "num_serie":     serie,
                })
        return items


    def _collect_datos(self) -> dict:
        """Recoge los datos del formulario en un dict (incluye equipos y id_cliente)."""
        cliente_idx  = self.cmb_cliente.currentIndex()
        id_cliente   = self.cmb_cliente.currentData()   if cliente_idx > 0 else None
        cliente_nom  = self.cmb_cliente.currentText()   if cliente_idx > 0 else ""

        tecnico_idx  = self.cmb_tecnico.currentIndex()
        tecnico_id   = int(self.cmb_tecnico.currentData()) if (tecnico_idx > 0 and self.cmb_tecnico.currentData() is not None) else None
        tecnico_nom  = self.cmb_tecnico.currentText()   if tecnico_idx > 0 else "Sin asignar"

        obs          = self.txt_observaciones.toPlainText().strip() or None
        equipos      = [card.get_data() for card in self._equipo_cards]

        ts_idx        = self.cmb_tipo_servicio.currentIndex()
        id_tipo_serv  = self.cmb_tipo_servicio.currentData() if ts_idx > 0 else None
        tipo_serv_nom = self.cmb_tipo_servicio.currentText() if ts_idx > 0 else ""


        # Puntos de Apoyo (campo opcional / editable)
        puntos_apoyo_val = ""
        if hasattr(self, "cmb_puntos_apoyo"):
            puntos_apoyo_val = self.cmb_puntos_apoyo.currentText().strip()
        if not puntos_apoyo_val and equipos:
            t_nom = equipos[0].get("tipo_instrumento", "").lower()
            if "plataforma" in t_nom or "piso" in t_nom:
                puntos_apoyo_val = "5"
            elif "camionera" in t_nom or "puente" in t_nom or "ferrocarril" in t_nom or "ferrovi" in t_nom:
                puntos_apoyo_val = "8"
            elif "tolva" in t_nom:
                puntos_apoyo_val = "3"
            elif any(k in t_nom for k in ["colgante", "grúa", "grua", "analítica", "analitica", "mostrador"]):
                puntos_apoyo_val = "1"
            elif "tanque" in t_nom or "silo" in t_nom:
                puntos_apoyo_val = "4"
            else:
                puntos_apoyo_val = "5"

        # Sucursal seleccionada (para inyectar dirección en PDF)
        sucursal_idx_sel = self.cmb_sucursal.currentIndex()
        sucursal_id_sel  = self.cmb_sucursal.currentData() if sucursal_idx_sel > 0 else None
        sucursal_nom_sel = self.cmb_sucursal.currentText() if sucursal_idx_sel > 0 else ""
        
        tipo_servicio_mapped = tipo_serv_nom
        if self._tipo_doc == "RE":
            tipo_servicio_mapped = "Revisión"
        elif self._tipo_doc == "RMA":
            tipo_servicio_mapped = "Entrega Refacciones"
        elif self._tipo_doc == "OSOB":
            tipo_servicio_mapped = "Observaciones"
        elif self._tipo_doc == "OSOI":
            tipo_servicio_mapped = "Revisión Indicadores"
            if not id_cliente or self._es_obs_stock():
                cliente_nom = (
                    self.le_obs_equipo_cliente_destino.text().strip()
                    if hasattr(self, "le_obs_equipo_cliente_destino")
                    else ""
                ) or "Stock / Laboratorio Interno Básculas PESA"
                if self._es_obs_stock():
                    id_cliente = None
                    sucursal_id_sel = None
                    sucursal_nom_sel = "Stock / Laboratorio Interno Básculas PESA"
        elif self._tipo_doc == "OSOCS":
            tipo_servicio_mapped = "Revisión Caja Sumadora"
            if not id_cliente or self._es_obs_stock():
                cliente_nom = (
                    self.le_obs_equipo_cliente_destino.text().strip()
                    if hasattr(self, "le_obs_equipo_cliente_destino")
                    else ""
                ) or "Stock / Laboratorio Interno Básculas PESA"
                if self._es_obs_stock():
                    id_cliente = None
                    sucursal_id_sel = None
                    sucursal_nom_sel = "Stock / Laboratorio Interno Básculas PESA"
        elif self._tipo_doc == "OSOCC":
            tipo_servicio_mapped = "Observaciones Celda"
            if not id_cliente or self._es_osocc_stock():
                cliente_nom = (
                    self.le_osocc_cliente_destino.text().strip()
                    if hasattr(self, "le_osocc_cliente_destino")
                    else ""
                ) or "Básculas PESA - Laboratorio de Celdas"
                if self._es_osocc_stock():
                    id_cliente = None
                    sucursal_id_sel = None
                    sucursal_nom_sel = "Stock / Taller Básculas PESA"
        
        puntos_exactitud = int(self.cmb_puntos_exactitud.currentText()) if hasattr(self, "cmb_puntos_exactitud") else 5


        # Campos de Tipo de Estructura, Indicador y Celdas (solo para RE)
        tipo_estructura       = None
        instalacion_camionera = None
        secciones_camionera   = None
        ubicacion_indicador   = "MANUAL"
        indicador_marca = indicador_modelo = indicador_serie = indicador_id_val = None
        cap_maxima = div_minima = None
        celdas_mixtas = None
        celda_a_marca = celda_a_modelo = celda_a_capacidad = celda_a_cantidad = None
        celda_b_marca = celda_b_modelo = celda_b_capacidad = celda_b_cantidad = None

        if self._tipo_doc == "RE":
            _raw = self.cmb_tipo_estructura.currentText()
            tipo_estructura = {
                "Camionera":      "CAMIONERA",
                "Plataforma":     "PLATAFORMA",
                "Tolva / Tanque": "TOLVA_TANQUE",
            }.get(_raw, _raw.upper())
            if tipo_estructura == "CAMIONERA":
                instalacion_camionera = self.cmb_instalacion_camionera.currentText().upper()
                secciones_camionera   = self.spn_secciones_camionera.value()
            # Ubicación del indicador en el diagrama
            _ub_txt = self.cmb_ubicacion_indicador.currentText() if hasattr(self, "cmb_ubicacion_indicador") else "Manual (Dibujo del Técnico)"
            ubicacion_indicador = {
                "Manual (Dibujo del Técnico)": "MANUAL",
                "Derecha":           "DERECHA",
                "Izquierda":         "IZQUIERDA",
                "Centro / Superior": "CENTRO",
            }.get(_ub_txt, "MANUAL")
            # Indicador e instrumento
            indicador_marca   = self.le_ind_marca.text().strip() or None
            indicador_modelo  = self.le_ind_modelo.text().strip() or None
            indicador_serie   = self.le_ind_serie.text().strip() or None
            indicador_id_val  = self.le_ind_id.text().strip() or None
            cap_maxima        = self.le_cap_maxima.text().strip() or None
            div_minima        = self.le_div_minima.text().strip() or None
            # Celdas de carga
            celdas_mixtas     = self.cmb_celdas_homogeneas.currentIndex() == 1
            celda_a_marca     = self.le_celda_a_marca.text().strip() or None
            celda_a_modelo    = self.le_celda_a_modelo.text().strip() or None
            celda_a_capacidad = self.le_celda_a_capacidad.text().strip() or None
            celda_a_cantidad  = self.spn_celda_a_cantidad.value()
            if celdas_mixtas:
                celda_b_marca     = self.le_celda_b_marca.text().strip() or None
                celda_b_modelo    = self.le_celda_b_modelo.text().strip() or None
                celda_b_capacidad = self.le_celda_b_capacidad.text().strip() or None
                celda_b_cantidad  = self.spn_celda_b_cantidad.value()

        # Tipo de instrumento de la primera tarjeta
        id_tipo_inst_1 = None
        tipo_inst_nom_1 = ""
        if equipos:
            id_tipo_inst_1 = equipos[0].get("id_tipo_instrumento")
            tipo_inst_nom_1 = equipos[0].get("tipo_instrumento") or ""

        es_mixed = bool(getattr(self, "_lote_mixto_activo", False))
        es_ent = self._es_modo_entrenamiento()
        from services.lote_format import DOC_PREFIX_ORDER, formatear_resumen_lote

        if es_mixed:
            counts_mix = {
                p: int(self._lote_mixto_counts.get(p, 0) or 0)
                for p in DOC_PREFIX_ORDER
                if int(self._lote_mixto_counts.get(p, 0) or 0) > 0
            }
            cantidad = max(1, sum(counts_mix.values()))
        else:
            counts_mix = {}
            cantidad = self.spn_cantidad.value()

        if es_mixed or cantidad > 1:
            import uuid
            pref_lote = "ENT-LOTE-" if es_ent else "LOTE-"
            id_lote_nuevo = f"{pref_lote}{uuid.uuid4().hex[:8].upper()}"
        else:
            id_lote_nuevo = None  # FORMATOS INDIVIDUALES NUNCA LLEVAN ID DE LOTE
        self.id_lote_actual = id_lote_nuevo

        correo_cli_pre = (
            self.le_correo_cliente.text().strip()
            if hasattr(self, "le_correo_cliente")
            else ""
        )

        necesita_osocc = (counts_mix.get("OSOCC", 0) > 0) if es_mixed else (self._tipo_doc == "OSOCC")
        necesita_obseq = (
            (counts_mix.get("OSOI", 0) > 0 or counts_mix.get("OSOCS", 0) > 0)
            if es_mixed else (self._tipo_doc in ("OSOI", "OSOCS"))
        )
        necesita_rma = (counts_mix.get("RMA", 0) > 0) if es_mixed else (getattr(self, "_tipo_doc", "") == "RMA")
        necesita_lv = (counts_mix.get("LV", 0) > 0) if es_mixed else (getattr(self, "_tipo_doc", "") == "LV")
        necesita_re = (counts_mix.get("RE", 0) > 0) if es_mixed else (getattr(self, "_tipo_doc", "") == "RE")

        if necesita_re and not (self._tipo_doc == "RE"):
            _raw = self.cmb_tipo_estructura.currentText()
            tipo_estructura = {
                "Camionera":      "CAMIONERA",
                "Plataforma":     "PLATAFORMA",
                "Tolva / Tanque": "TOLVA_TANQUE",
            }.get(_raw, _raw.upper())
            if tipo_estructura == "CAMIONERA":
                instalacion_camionera = self.cmb_instalacion_camionera.currentText().upper()
                secciones_camionera   = self.spn_secciones_camionera.value()
            _ub_txt = self.cmb_ubicacion_indicador.currentText() if hasattr(self, "cmb_ubicacion_indicador") else "Manual (Dibujo del Técnico)"
            ubicacion_indicador = {
                "Manual (Dibujo del Técnico)": "MANUAL",
                "Derecha":           "DERECHA",
                "Izquierda":         "IZQUIERDA",
                "Centro / Superior": "CENTRO",
            }.get(_ub_txt, "MANUAL")
            indicador_marca   = self.le_ind_marca.text().strip() or None
            indicador_modelo  = self.le_ind_modelo.text().strip() or None
            indicador_serie   = self.le_ind_serie.text().strip() or None
            indicador_id_val  = self.le_ind_id.text().strip() or None
            cap_maxima        = self.le_cap_maxima.text().strip() or None
            div_minima        = self.le_div_minima.text().strip() or None
            celdas_mixtas     = self.cmb_celdas_homogeneas.currentIndex() == 1
            celda_a_marca     = self.le_celda_a_marca.text().strip() or None
            celda_a_modelo    = self.le_celda_a_modelo.text().strip() or None
            celda_a_capacidad = self.le_celda_a_capacidad.text().strip() or None
            celda_a_cantidad  = self.spn_celda_a_cantidad.value()
            if celdas_mixtas:
                celda_b_marca     = self.le_celda_b_marca.text().strip() or None
                celda_b_modelo    = self.le_celda_b_modelo.text().strip() or None
                celda_b_capacidad = self.le_celda_b_capacidad.text().strip() or None
                celda_b_cantidad  = self.spn_celda_b_cantidad.value()

        # ── Datos específicos OSOCC ────────────────────────────────────────
        _osocc_extra: dict = {
            "destino_celda": (
                ("STOCK" if self._es_osocc_stock() else "CLIENTE")
                if necesita_osocc else None
            ),
        }
        if necesita_osocc:
            from services.osocc_utils import clamp_cantidad_celdas, normalizar_osocc_payload
            _n_cel_osocc = clamp_cantidad_celdas(
                self.spn_osocc_cantidad_celdas.value()
                if hasattr(self, "spn_osocc_cantidad_celdas")
                else 1
            )
            _base_m = (
                self.le_osocc_base_marca.text().strip()
                if hasattr(self, "le_osocc_base_marca")
                else ""
            ) or (str(equipos[0].get("marca") or "").strip() if equipos else "")
            _base_mod = (
                self.le_osocc_base_modelo.text().strip()
                if hasattr(self, "le_osocc_base_modelo")
                else ""
            ) or (str(equipos[0].get("modelo") or "").strip() if equipos else "")
            _base_cap = (
                self.le_osocc_base_capacidad.text().strip()
                if hasattr(self, "le_osocc_base_capacidad")
                else ""
            ) or (str(equipos[0].get("capacidad_maxima") or equipos[0].get("alcance_max") or "").strip() if equipos else "")
            _base_uni = (
                self.cmb_osocc_base_unidad.currentText().strip()
                if hasattr(self, "cmb_osocc_base_unidad")
                else "kg"
            ) or "kg"
            _cli_dest = (
                self.le_osocc_cliente_destino.text().strip()
                if hasattr(self, "le_osocc_cliente_destino")
                else ""
            ) or cliente_nom or "Básculas PESA - Laboratorio de Celdas"
            if equipos:
                if _base_m and not equipos[0].get("marca"):
                    equipos[0]["marca"] = _base_m
                if _base_mod and not equipos[0].get("modelo"):
                    equipos[0]["modelo"] = _base_mod
                if _base_cap and not (equipos[0].get("capacidad_maxima") or equipos[0].get("alcance_max")):
                    equipos[0]["capacidad_maxima"] = _base_cap
                    equipos[0]["alcance_max"] = _base_cap
            _n_norm, _celdas_init = normalizar_osocc_payload(
                {"cantidad_celdas": _n_cel_osocc},
                cantidad_celdas_hint=_n_cel_osocc,
                base_marca=_base_m,
                base_modelo=_base_mod,
                base_capacidad=_base_cap,
                base_unidad=_base_uni,
            )
            _osocc_extra.update({
                "cantidad_celdas": _n_norm,
                "celdas": _celdas_init,
                "celda_marca": _base_m,
                "celda_modelo": _base_mod,
                "celda_capacidad": _base_cap,
                "celda_unidad_capacidad": _base_uni,
                "unidad_capacidad": _base_uni,
                "cliente_destino": _cli_dest,
            })

        # ── Datos específicos OSOI / OSOCS ─────────────────────────────────
        _obs_eq_extra: dict = {}
        if necesita_obseq:
            from services.observaciones_equipos_utils import (
                clamp_cantidad_equipos,
                normalizar_osocs_payload,
                normalizar_osoi_payload,
            )
            _n_eq_obs = clamp_cantidad_equipos(
                self.spn_obs_equipo_cantidad.value()
                if hasattr(self, "spn_obs_equipo_cantidad")
                else 1
            )
            _base_m_obs = (
                self.le_obs_equipo_base_marca.text().strip()
                if hasattr(self, "le_obs_equipo_base_marca")
                else ""
            )
            _base_mod_obs = (
                self.le_obs_equipo_base_modelo.text().strip()
                if hasattr(self, "le_obs_equipo_base_modelo")
                else ""
            )
            _ref_obs = (
                self.le_obs_equipo_referencia.text().strip()
                if hasattr(self, "le_obs_equipo_referencia")
                else ""
            )
            _cli_dest_obs = (
                self.le_obs_equipo_cliente_destino.text().strip()
                if hasattr(self, "le_obs_equipo_cliente_destino")
                else ""
            ) or cliente_nom or "Stock / Laboratorio Interno Básculas PESA"
            _orig_obs = (
                "STOCK"
                if (hasattr(self, "cmb_obs_equipo_origen") and "Stock" in self.cmb_obs_equipo_origen.currentText())
                else "CLIENTE"
            )
            _obs_eq_extra.update({
                "origen": _orig_obs,
                "cliente_destino": _cli_dest_obs,
                "referencia": _ref_obs,
                "base_marca": _base_m_obs,
                "base_modelo": _base_mod_obs,
                "observaciones_generales": obs,
            })
            if (counts_mix.get("OSOI", 0) > 0) if es_mixed else (self._tipo_doc == "OSOI"):
                _n_i, _inds = normalizar_osoi_payload(
                    {"cantidad_indicadores": _n_eq_obs},
                    cantidad_hint=_n_eq_obs,
                    base_marca=_base_m_obs,
                    base_modelo=_base_mod_obs,
                )
                _obs_eq_extra["cantidad_indicadores"] = _n_i
                _obs_eq_extra["indicadores"] = _inds
            if (counts_mix.get("OSOCS", 0) > 0) if es_mixed else (self._tipo_doc == "OSOCS"):
                _n_c, _cajas = normalizar_osocs_payload(
                    {"cantidad_cajas": _n_eq_obs},
                    cantidad_hint=_n_eq_obs,
                    base_marca=_base_m_obs,
                    base_modelo=_base_mod_obs,
                )
                _obs_eq_extra["cantidad_cajas"] = _n_c
                _obs_eq_extra["cajas_sumadoras"] = _cajas

        rma_items_collected = (
            self._collect_rma_items()
            if necesita_rma and hasattr(self, '_collect_rma_items')
            else []
        )
        lv_basc_collected = self._lv_collect_basculas() if necesita_lv else []
        lv_pesas_collected = self.txt_lv_pesas.toPlainText().strip() if (hasattr(self, "txt_lv_pesas") and necesita_lv) else ""
        lv_man_collected = self.txt_lv_maniobra.toPlainText().strip() if (hasattr(self, "txt_lv_maniobra") and necesita_lv) else ""

        lote_mixto_items: list[dict] = []
        if es_mixed:
            eq_cursor = 0
            for pref_m, qty_m in counts_mix.items():
                it_m: dict = {
                    "tipo_documento": pref_m,
                    "cantidad": int(qty_m),
                    "observaciones": obs,
                    "observaciones_tecnico": obs,
                }
                if pref_m == "OS":
                    eq_slice = copy.deepcopy(equipos[eq_cursor:eq_cursor + qty_m])
                    eq_cursor += qty_m
                    it_m.update({
                        "id_tipo_servicio": id_tipo_serv,
                        "tipo_servicio": tipo_serv_nom or "Servicio",
                        "equipos": eq_slice or copy.deepcopy(equipos[:1]),
                    })
                elif pref_m == "RMA":
                    it_m.update({
                        "tipo_servicio": "Entrega Refacciones",
                        "partidas": copy.deepcopy(rma_items_collected),
                        "refacciones": copy.deepcopy(rma_items_collected),
                        "items": copy.deepcopy(rma_items_collected),
                    })
                elif pref_m == "RE":
                    it_m.update({
                        "tipo_servicio": "Revisión",
                        "equipos": copy.deepcopy(equipos[:1]),
                        "tipo_estructura": tipo_estructura,
                        "tipo_instalacion_camionera": instalacion_camionera,
                        "secciones_camionera": secciones_camionera,
                        "ubicacion_indicador": ubicacion_indicador,
                        "indicador_marca": indicador_marca,
                        "indicador_modelo": indicador_modelo,
                        "indicador_serie": indicador_serie,
                        "indicador_id": indicador_id_val,
                        "cap_maxima": cap_maxima,
                        "div_minima": div_minima,
                        "celdas_mixtas": celdas_mixtas,
                        "celda_a_marca": celda_a_marca,
                        "celda_a_modelo": celda_a_modelo,
                        "celda_a_capacidad": celda_a_capacidad,
                        "celda_a_cantidad": celda_a_cantidad,
                        "celda_b_marca": celda_b_marca,
                        "celda_b_modelo": celda_b_modelo,
                        "celda_b_capacidad": celda_b_capacidad,
                        "celda_b_cantidad": celda_b_cantidad,
                    })
                elif pref_m == "LP":
                    it_m["tipo_servicio"] = "Levantamiento de Proyecto"
                elif pref_m == "LV":
                    it_m.update({
                        "tipo_servicio": "Levantamiento Metrológico",
                        "lv_basculas": copy.deepcopy(lv_basc_collected),
                        "lv_pesas": lv_pesas_collected,
                        "lv_maniobra": lv_man_collected,
                    })
                elif pref_m == "OSOB":
                    eq_slice = copy.deepcopy(equipos[eq_cursor:eq_cursor + qty_m])
                    eq_cursor += qty_m
                    it_m.update({
                        "tipo_servicio": "Observaciones",
                        "equipos": eq_slice or copy.deepcopy(equipos[:1]),
                    })
                elif pref_m == "OSOCC":
                    it_m.update({
                        "tipo_servicio": "Observaciones Celda",
                        "equipos": copy.deepcopy(equipos[:1]),
                        **_osocc_extra,
                    })
                elif pref_m == "OSOI":
                    it_m.update({
                        "tipo_servicio": "Revisión Indicadores",
                        **_obs_eq_extra,
                    })
                elif pref_m == "OSOCS":
                    it_m.update({
                        "tipo_servicio": "Revisión Caja Sumadora",
                        **_obs_eq_extra,
                    })
                lote_mixto_items.append(it_m)

        from services.dashboard_vendedores_service import VENDEDOR_DEFAULT, normalizar_vendedor_solicitante
        vendedor_sel = normalizar_vendedor_solicitante(
            self.cmb_vendedor.currentText() if hasattr(self, "cmb_vendedor") else "",
            default=VENDEDOR_DEFAULT,
        ) or VENDEDOR_DEFAULT

        datos_formato = {
            "modalidad":             self._modalidad,
            "tipo_doc":              ("MIXTO" if es_mixed else (self._tipo_doc or "OS")),
            "vendedor_solicitante":  vendedor_sel,
            "es_lote_mixto":         es_mixed,
            "lote_mixto_counts":     counts_mix,
            "lote_mixto_items":      lote_mixto_items,
            "es_entrenamiento":      es_ent,
            "id_lote":               id_lote_nuevo,
            "cliente":               cliente_nom,
            "id_cliente":            id_cliente,
            "correo_cliente":        correo_cli_pre or None,
            "correo_destino":        correo_cli_pre or None,
            "id_tecnico":            tecnico_id,
            "tecnico_nombre":        tecnico_nom,
            "id_tipo_instrumento":   int(id_tipo_inst_1) if id_tipo_inst_1 is not None else None,
            "tipo_instrumento":      tipo_inst_nom_1,
            "cantidad":              cantidad,
            "fecha":                 self.dte_fecha.date().toPyDate(),
            "observaciones":         obs,
            "observaciones_tecnico": obs,
            "equipos":               equipos,
            "id_tipo_servicio":      id_tipo_serv,
            "tipo_servicio_nombre":  tipo_serv_nom,
            "tipo_servicio_mapped":  tipo_servicio_mapped,
            "puntos_apoyo":            puntos_apoyo_val,
            "sucursal_id":             sucursal_id_sel,
            "sucursal_nombre":         sucursal_nom_sel,
            "filas_exactitud":       puntos_exactitud,
            "tipo_estructura":            tipo_estructura,
            "tipo_instalacion_camionera": instalacion_camionera,
            "secciones_camionera":        secciones_camionera,
            "ubicacion_indicador":        ubicacion_indicador,
            "indicador_marca":    indicador_marca,
            "indicador_modelo":   indicador_modelo,
            "indicador_serie":    indicador_serie,
            "indicador_id":       indicador_id_val,
            "cap_maxima":         cap_maxima,
            "div_minima":         div_minima,
            "celdas_mixtas":      celdas_mixtas,
            "celda_a_marca":      celda_a_marca,
            "celda_a_modelo":     celda_a_modelo,
            "celda_a_capacidad":  celda_a_capacidad,
            "celda_a_cantidad":   celda_a_cantidad,
            "celda_b_marca":      celda_b_marca,
            "celda_b_modelo":     celda_b_modelo,
            "celda_b_capacidad":  celda_b_capacidad,
            "celda_b_cantidad":   celda_b_cantidad,
            "items":              rma_items_collected,
            "partidas":           rma_items_collected,
            "refacciones":        rma_items_collected,
            # ── Datos de Calibración (Inicial J/I/A + Número CCA) ─────────────
            "inicial_calibrador":      self._get_inicial_calibrador(),
            "tipo_calibracion_inicial": self._get_inicial_calibrador(),
            "numero_cca":               self._get_numero_cca(),
            # ── Datos específicos LV ───────────────────────────────────────────
            "lv_basculas":        lv_basc_collected,
            "lv_pesas":           lv_pesas_collected,
            "lv_maniobra":        lv_man_collected,
            **_osocc_extra,
            **_obs_eq_extra,
        }

        # Extraer y asignar el folio exacto escrito por el usuario
        # El campo input_folio_inicial es editable: el valor del usuario SIEMPRE tiene prioridad.
        folio_ingresado = self.input_folio_inicial.text().strip() if hasattr(self, 'input_folio_inicial') else ""
        if not folio_ingresado:
            folio_ingresado = getattr(self, 'folio_sugerido_actual', '')
        if not folio_ingresado:
            # Último recurso: generar uno áhoro mismo
            tipo_doc_fb = getattr(self, '_tipo_doc', 'OS') or 'OS'
            folio_ingresado = self._obtener_siguiente_folio(tipo_doc_fb)
        
        logger.info("[FOLIO] Folio tomado del campo editable: %r", folio_ingresado)
        datos_formato['folio'] = folio_ingresado
        datos_formato['folio_base'] = folio_ingresado

        return datos_formato

    def _collect_equipos_for_reserve(self, datos: dict) -> list[dict]:
        """Extrae la lista de instrumentos desde la UI o el dict de entrada."""
        equipos: list[dict] = []
        if hasattr(self, "obtener_datos_instrumentos"):
            try:
                equipos = self.obtener_datos_instrumentos() or []
            except Exception:
                equipos = []
        elif hasattr(self, "_equipo_cards") and self._equipo_cards:
            try:
                equipos = [card.get_data() for card in self._equipo_cards]
            except Exception:
                equipos = []
        if not equipos and "equipos" in datos and datos.get("equipos"):
            equipos = datos.get("equipos") or []
        return equipos

    def _reservar_folios(self, datos: dict, estado: str = "PROCESO") -> list[str]:
        """
        Reserva folios consecutivos y crea los registros en BD (o vía API Render).

        Usa la función PostgreSQL generate_folio() o POST /api/v1/ordenes para garantizar
        atomicidad y persistencia de `creado_formato_at`, `creado_por` y `firmado_at = NULL`.
        """
        tipo   = datos["tipo_doc"] or "OS"  # nunca enviar '' a chk_tipo_documento
        anio   = datos["fecha"].year
        cant   = datos["cantidad"]
        anio2  = str(anio)[2:]   # "26" para 2026
        folios: list[str] = []

        # Normalizar estado: 'PENDIENTE_DIGITAL' no existe en chk_os_estado;
        # el estado correcto para folios asignados a tablet es 'ASIGNADA'.
        if estado == "PENDIENTE_DIGITAL":
            estado = "ASIGNADA"

        es_ent_res = bool(datos.get("es_entrenamiento")) or str(datos.get("folio_base") or "").strip().upper().startswith("ENT-")
        _equipos_pre = self._collect_equipos_for_reserve(datos)

        from services.api_client import api_client
        if datos.get("es_lote_mixto"):
            if api_client.should_use_api():
                fecha_val = datos["fecha"].isoformat() if hasattr(datos["fecha"], "isoformat") else str(datos["fecha"])
                correo_pre = str(datos.get("correo_destino") or datos.get("correo_cliente") or "").strip() or None
                payload_mixto: dict = {
                    "modalidad": datos.get("modalidad", "FISICO"),
                    "es_entrenamiento": bool(es_ent_res),
                    "entrenamiento": bool(es_ent_res),
                    "cliente_id": datos.get("id_cliente"),
                    "id_cliente": datos.get("id_cliente"),
                    "sucursal_id": datos.get("sucursal_id"),
                    "id_sucursal": datos.get("sucursal_id"),
                    "tecnico_id": datos.get("id_tecnico"),
                    "id_tecnico": datos.get("id_tecnico"),
                    "fecha": fecha_val,
                    "correo_cliente": correo_pre,
                    "correo_destino": correo_pre,
                    "observaciones": datos.get("observaciones") or datos.get("observaciones_tecnico"),
                    "observaciones_tecnico": datos.get("observaciones_tecnico") or datos.get("observaciones"),
                    "partidas": datos.get("partidas") or datos.get("items") or [],
                    "refacciones": datos.get("refacciones") or datos.get("items") or [],
                    "items": datos.get("lote_mixto_items") or [],
                    "vendedor_solicitante": datos.get("vendedor_solicitante") or "Iván Colín",
                }
                for _mk in ("destino_celda", "cliente_destino", "origen", "referencia", "observaciones_generales"):
                    if datos.get(_mk) is not None:
                        payload_mixto[_mk] = datos.get(_mk)
                resp = api_client.crear_lote_mixto(payload_mixto, timeout=(10.0, 50.0))
                code_resp = int(getattr(resp, "status_code", 0) or 0)
                if code_resp not in (200, 201):
                    detail_err = ""
                    try:
                        detail_err = str((resp.json() or {}).get("detail") or "")
                    except Exception:
                        detail_err = ""
                    raise RuntimeError(
                        f"Error API Render creando Lote Mixto (HTTP {code_resp or '?'}): "
                        f"{detail_err or str(getattr(resp, 'text', ''))[:260]}"
                    )
                body = resp.json() if hasattr(resp, "json") else {}
                if isinstance(body, dict) and body.get("ok") is False:
                    raise RuntimeError(str(body.get("detail") or body.get("mensaje") or "El servidor rechazó el Lote Mixto."))
                self._ultimo_resultado_lote_mixto = dict(body or {})
                self.id_lote_actual = body.get("id_lote")
                datos["id_lote"] = self.id_lote_actual
                datos["resumen_lote"] = body.get("resumen_lote") or ""
                folios_m = [str(f) for f in (body.get("folios") or []) if f]
                creadas_m = body.get("creadas")
                if creadas_m is not None and int(creadas_m) != cant:
                    raise RuntimeError(
                        f"Integridad de Lote Mixto violada: se solicitaron {cant} formatos pero se crearon {creadas_m}."
                    )
                if len(folios_m) != cant:
                    raise RuntimeError(
                        f"Integridad de Lote Mixto violada: se solicitaron {cant} folios pero se devolvieron {len(folios_m)}."
                    )
                if not es_ent_res and folios_m:
                    try:
                        from services.catalog_cache import catalog_cache
                        catalog_cache.invalidate_equipos(datos.get("id_cliente"), datos.get("sucursal_id"))
                    except Exception:
                        pass
                    self._invalidate_sibling_swr_caches()
                return folios_m
            return self._reservar_lote_mixto_pg(datos, estado)

        if api_client.should_use_api():
            fecha_val = datos["fecha"].isoformat() if hasattr(datos["fecha"], "isoformat") else str(datos["fecha"])
            folio_b = str(datos.get("folio_base") or "").strip() or None
            correo_pre = str(datos.get("correo_destino") or datos.get("correo_cliente") or "").strip() or None
            eq0 = dict(_equipos_pre[0]) if _equipos_pre and isinstance(_equipos_pre[0], dict) else {}
            global_cca = str(datos.get("numero_cca") or "").strip()
            equipos_payload = copy.deepcopy(_equipos_pre) if _equipos_pre else None
            if equipos_payload and global_cca and not (equipos_payload[0].get("numero_cca") or equipos_payload[0].get("cca")):
                equipos_payload[0]["numero_cca"] = global_cca

            es_rma_single = (str(tipo).upper() == "RMA")
            obs_single = datos.get("observaciones") or datos.get("observaciones_tecnico")
            payload_api: dict = {
                "tipo": "Lote" if cant > 1 else "Individual",
                "modalidad": datos.get("modalidad", "FISICO"),
                "tipo_documento": tipo,
                "folio_inicial": folio_b,
                "folio_base": folio_b,
                "id_cliente": datos.get("id_cliente"),
                "sucursal_id": datos.get("sucursal_id"),
                "id_tecnico": datos.get("id_tecnico"),
                "id_tipo_servicio": datos.get("id_tipo_servicio"),
                "id_tipo_instrumento": None if es_rma_single else (eq0.get("id_tipo_instrumento") if eq0.get("id_tipo_instrumento") is not None else datos.get("id_tipo_instrumento")),
                "tipo_instrumento": None if es_rma_single else (eq0.get("tipo_instrumento") or datos.get("tipo_instrumento")),
                "tipo_instrumento_otro": "" if es_rma_single else (eq0.get("tipo_instrumento_otro") or ""),
                "aplica_excentricidad": None if es_rma_single else (eq0.get("aplica_excentricidad") if "aplica_excentricidad" in eq0 else datos.get("aplica_excentricidad", True)),
                "motivo_no_excentricidad": "" if es_rma_single else (eq0.get("motivo_no_excentricidad") or datos.get("motivo_no_excentricidad") or ""),
                "excentricidad_icono": "" if es_rma_single else (eq0.get("excentricidad_icono") or ""),
                "excentricidad_otro_especificacion": "" if es_rma_single else (eq0.get("excentricidad_otro_especificacion") or ""),
                "geometria_plataforma": None if es_rma_single else (eq0.get("geometria_plataforma") if "geometria_plataforma" in eq0 else datos.get("geometria_plataforma")),
                "puntos_excentricidad": None if es_rma_single else (eq0.get("puntos_excentricidad") or datos.get("filas_excentricidad") or 5),
                "puntos_exactitud": None if es_rma_single else (eq0.get("puntos_exactitud") or datos.get("filas_exactitud") or 5),
                "marca": None if es_rma_single else (eq0.get("marca") or eq0.get("equipo_marca") or datos.get("indicador_marca")),
                "modelo": None if es_rma_single else (eq0.get("modelo") or eq0.get("equipo_modelo") or datos.get("indicador_modelo")),
                "serie": None if es_rma_single else (eq0.get("serie") or eq0.get("ns") or eq0.get("equipo_ns") or datos.get("indicador_serie")),
                "id_indicador": None if es_rma_single else (eq0.get("id_indicador") or eq0.get("id_equipo") or eq0.get("equipo_id") or datos.get("indicador_id")),
                "ubicacion": None if es_rma_single else (eq0.get("ubicacion") or eq0.get("equipo_ubicacion")),
                "capacidad_maxima": None if es_rma_single else (eq0.get("capacidad_maxima") or eq0.get("alcance_max") or datos.get("capacidad_maxima")),
                "division_minima": None if es_rma_single else (eq0.get("division_minima") or eq0.get("div_minima") or datos.get("division_minima")),
                "es_multi_intervalo": False if es_rma_single else bool(eq0.get("es_multi_intervalo")),
                "intervalos": [] if es_rma_single else (eq0.get("intervalos") or []),
                "intervalos_json": None if es_rma_single else eq0.get("intervalos_json"),
                "num_secciones": None if es_rma_single else (eq0.get("num_secciones") or datos.get("secciones_camionera")),
                "numero_cca": None if es_rma_single else (eq0.get("numero_cca") or global_cca or None),
                "inicial_calibrador": None if es_rma_single else (eq0.get("inicial_calibrador") or datos.get("inicial_calibrador") or None),
                "fecha": fecha_val,
                "observaciones": obs_single,
                "observaciones_tecnico": obs_single,
                "cantidad": int(cant),
                "correo_destino": correo_pre,
                "correo_cliente": correo_pre,
                "entrenamiento": bool(es_ent_res),
                "es_entrenamiento": bool(es_ent_res),
                "vendedor_solicitante": datos.get("vendedor_solicitante") or "Iván Colín",
                "equipos": None if es_rma_single else equipos_payload,
            }
            if es_rma_single:
                _rma_items_api = copy.deepcopy(datos.get("items") or datos.get("partidas") or [])
                payload_api["partidas"] = _rma_items_api
                payload_api["refacciones"] = _rma_items_api
                payload_api["items"] = _rma_items_api
                payload_api["tipo_servicio"] = datos.get("tipo_servicio_mapped") or "Entrega Refacciones"
                payload_api["datos_tecnicos_json"] = {
                    "folio_os": folio_b,
                    "folio_rma": folio_b,
                    "partidas": _rma_items_api,
                    "refacciones": _rma_items_api,
                    "items": _rma_items_api,
                    "observaciones": obs_single or "",
                    "observaciones_tecnico": obs_single or "",
                }
            self._ultimo_resultado_lote_mixto = {}
            if str(tipo).upper() == "OSOCC":
                for _ok in (
                    "cantidad_celdas",
                    "celdas",
                    "celda_marca",
                    "celda_modelo",
                    "celda_capacidad",
                    "celda_unidad_capacidad",
                    "destino_celda",
                    "cliente_destino",
                ):
                    if _ok in datos:
                        payload_api[_ok] = datos.get(_ok)
            elif str(tipo).upper() in ("OSOI", "OSOCS"):
                for _ok in (
                    "origen",
                    "referencia",
                    "observaciones_generales",
                    "cliente_destino",
                    "cantidad_indicadores",
                    "indicadores",
                    "cantidad_cajas",
                    "cajas_sumadoras",
                    "base_marca",
                    "base_modelo",
                ):
                    if _ok in datos and datos.get(_ok) is not None:
                        payload_api[_ok] = datos.get(_ok)
            endpoint_crea = "/api/v1/ordenes/lote" if cant > 1 else "/api/v1/ordenes"
            resp = api_client.post(endpoint_crea, json_body=payload_api, timeout=(10.0, 45.0))
            if int(getattr(resp, "status_code", 0) or 0) == 404 and endpoint_crea == "/api/v1/ordenes/lote":
                resp = api_client.post("/api/v1/ordenes", json_body=payload_api, timeout=(10.0, 45.0))
            code_resp = int(getattr(resp, "status_code", 0) or 0)
            if code_resp == 409:
                detail_409 = ""
                try:
                    detail_409 = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail_409 = str(getattr(resp, "text", "") or "")[:240]
                try:
                    self.actualizar_consecutivo()
                except Exception:
                    pass
                raise RuntimeError(detail_409 or "El folio solicitado ya existe. Se actualizó el consecutivo sugerido.")
            if code_resp not in (200, 201):
                detail_err = ""
                try:
                    detail_err = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail_err = ""
                raise RuntimeError(
                    f"Error API Render creando orden (HTTP {code_resp or '?'}): "
                    f"{detail_err or str(getattr(resp, 'text', ''))[:240]}"
                )
            body = resp.json() if hasattr(resp, "json") else {}
            if isinstance(body, dict) and body.get("ok") is False:
                raise RuntimeError(str(body.get("detail") or body.get("mensaje") or "El servidor rechazó el lote."))
            self.id_lote_actual = body.get("id_lote")
            folios = [
                str(f)
                for f in (
                    body.get("folios")
                    or [
                        o.get("folio_os")
                        for o in (body.get("ordenes") or [])
                        if isinstance(o, dict) and o.get("folio_os")
                    ]
                )
                if f
            ]
            creadas_api = body.get("creadas")
            if creadas_api is not None and int(creadas_api) != cant:
                raise RuntimeError(
                    f"Error de integridad: se solicitaron {cant} formatos pero el servidor solo confirmó {creadas_api}. "
                    "Operación cancelada."
                )
            if len(folios) != cant:
                raise RuntimeError(
                    f"Error de integridad: se solicitaron {cant} formatos pero el servidor devolvió {len(folios)} folios. "
                    "Actualice el historial y reintente."
                )
            if not es_ent_res and folios:
                try:
                    from services.catalog_cache import catalog_cache
                    catalog_cache.invalidate_equipos(datos.get("id_cliente"), datos.get("sucursal_id"))
                except Exception:
                    pass
                self._invalidate_sibling_swr_caches()
            return folios

    def _reservar_lote_mixto_pg(self, datos: dict, estado: str = "PROCESO") -> list[str]:
        """Fallback transaccional directo a PostgreSQL para Lote Mixto cuando no se usa API."""
        import uuid
        from services.lote_format import DOC_PREFIX_ORDER, formatear_resumen_lote
        from services.rma_utils import normalizar_datos_rma

        items_mix = list(datos.get("lote_mixto_items") or [])
        es_ent = bool(datos.get("es_entrenamiento"))
        anio = datos["fecha"].year
        anio2 = str(anio)[2:]
        pref_lote = "ENT-LOTE-" if es_ent else "LOTE-"
        id_lote = datos.get("id_lote") or f"{pref_lote}{uuid.uuid4().hex[:10].upper()}"
        self.id_lote_actual = id_lote

        if not (_HAS_DB and _db_pool):
            folios_demo = []
            for it_d in items_mix:
                p_d = str(it_d.get("tipo_documento") or "OS").upper()
                q_d = int(it_d.get("cantidad") or 1)
                for n_d in range(1, q_d + 1):
                    folios_demo.append(f"{'ENT-' if es_ent else ''}{p_d}-{anio2}-{n_d:03d}  [DEMO]")
            return folios_demo

        expanded = []
        for it_m in items_mix:
            p_m = str(it_m.get("tipo_documento") or "OS").upper()
            q_m = int(it_m.get("cantidad") or 1)
            for idx_q in range(q_m):
                expanded.append((p_m, it_m, idx_q))

        rank_map = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
        expanded.sort(key=lambda x: rank_map.get(x[0], 99))

        folios_out: list[str] = []
        ordenes_out: list[dict] = []
        conn = _db_pool.get_connection()
        try:
            with conn.cursor() as cur:
                unique_prefixes = sorted({p for p, _, _ in expanded})
                next_seq: dict[str, int] = {}
                for p_u in unique_prefixes:
                    cur.execute(
                        "SELECT COALESCE(MAX(consecutivo), 0) FROM ordenes_servicio "
                        "WHERE UPPER(TRIM(COALESCE(tipo_documento, ''))) = %s AND EXTRACT(YEAR FROM fecha) = %s "
                        "AND COALESCE(es_entrenamiento, FALSE) = %s",
                        (p_u, anio, es_ent),
                    )
                    row_s = cur.fetchone()
                    max_o = int(row_s[0] or 0) if row_s else 0
                    max_c = 0
                    if not es_ent:
                        cur.execute(
                            "SELECT COALESCE(ultimo_consecutivo, 0) FROM control_folios WHERE tipo_folio = %s AND anio = %s",
                            (p_u, anio),
                        )
                        rc = cur.fetchone()
                        max_c = int(rc[0] or 0) if rc else 0
                    next_seq[p_u] = max(max_o, max_c) + 1

                offsets = {p: 0 for p in unique_prefixes}
                planned = []
                for ord_idx, (p_i, it_i, sub_i) in enumerate(expanded, start=1):
                    c_num = next_seq[p_i] + offsets[p_i]
                    offsets[p_i] += 1
                    is_p3 = es_ent or p_i in ("OSOB", "OSOCC", "OSOI", "OSOCS")
                    pfx = f"ENT-{p_i}-{anio2}" if es_ent else f"{p_i}-{anio2}"
                    fol = f"{pfx}-{c_num:03d}" if is_p3 else f"{pfx}-{c_num}"
                    planned.append((ord_idx, p_i, c_num, fol, it_i, sub_i))

                res_sum = formatear_resumen_lote([x[3] for x in planned], modalidad=datos.get("modalidad", ""))
                rango_lote_safe = res_sum.get("rango_lote") or None

                for ord_idx, p_i, c_num, fol, it_i, sub_i in planned:
                    obs_i = str(it_i.get("observaciones") or datos.get("observaciones") or "").strip()
                    if p_i == "RMA":
                        rn = normalizar_datos_rma({
                            "partidas": it_i.get("partidas") or datos.get("partidas") or [],
                            "observaciones": obs_i,
                        })
                        dt_obj = {
                            "folio_os": fol,
                            "folio_rma": fol,
                            "partidas": rn.get("partidas", []),
                            "refacciones": rn.get("refacciones", []),
                            "items": rn.get("items", []),
                            "observaciones": rn.get("observaciones", ""),
                            "observaciones_tecnico": rn.get("observaciones", ""),
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    else:
                        dt_obj = {
                            **{k: v for k, v in it_i.items() if k not in ("equipos",)},
                            "folio_os": fol,
                            "observaciones": obs_i,
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    cur.execute(
                        """
                        INSERT INTO ordenes_servicio (
                            folio_os, consecutivo, tipo_documento, modalidad, fecha,
                            tipo_servicio, id_cliente, id_tecnico, observaciones,
                            estado, id_lote, rango_lote, orden_en_lote, sucursal_id,
                            datos_tecnicos_json, sync_status, es_entrenamiento, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, NOW()
                        )
                        """,
                        (
                            fol, c_num, p_i, datos.get("modalidad", "FISICO"), datos["fecha"],
                            it_i.get("tipo_servicio") or p_i, datos.get("id_cliente"), datos.get("id_tecnico"),
                            obs_i or None, estado, id_lote, rango_lote_safe, ord_idx, datos.get("sucursal_id"),
                            json.dumps(dt_obj, ensure_ascii=False, default=str),
                            datos.get("sync_status", "PENDIENTE"), es_ent,
                        ),
                    )
                    folios_out.append(fol)
                    ordenes_out.append({"folio_os": fol, "tipo_documento": p_i, "orden_en_lote": ord_idx, **dt_obj})
                    if p_i != "RMA" and bool(it_i.get("es_multi_intervalo")):
                        try:
                            cur.execute("SAVEPOINT sp_lm_mi")
                            cur.execute(
                                "UPDATE ordenes_servicio SET es_multi_intervalo = %s, intervalos_json = %s WHERE folio_os = %s",
                                (True, it_i.get("intervalos_json"), fol),
                            )
                            cur.execute("RELEASE SAVEPOINT sp_lm_mi")
                        except Exception:
                            try:
                                cur.execute("ROLLBACK TO SAVEPOINT sp_lm_mi")
                            except Exception:
                                pass

                if not es_ent:
                    for p_u in unique_prefixes:
                        ult = next_seq[p_u] + offsets[p_u] - 1
                        cur.execute(
                            "UPDATE control_folios SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, %s), updated_at = NOW() WHERE tipo_folio = %s AND anio = %s",
                            (ult, p_u, anio),
                        )
                conn.commit()
            self._ultimo_resultado_lote_mixto = {"id_lote": id_lote, "folios": folios_out, "ordenes": ordenes_out}
            return folios_out
        except Exception:
            conn.rollback()
            raise
        finally:
            _db_pool.release_connection(conn)

        if not (_HAS_DB and _db_pool):
            # Modo demo: folios ficticios sin tocar la BD
            base = {"OS": 40, "RMA": 10, "RE": 5}.get(tipo, 1)
            for i in range(cant):
                folios.append(f"{tipo}-{anio2}-{base + i:04d}  [DEMO]")
            return folios

    def _reservar_lote_mixto_pg(self, datos: dict, estado: str = "PROCESO") -> list[str]:
        """Fallback transaccional directo a PostgreSQL para Lote Mixto cuando no se usa API."""
        import uuid
        from services.lote_format import DOC_PREFIX_ORDER, formatear_resumen_lote
        from services.rma_utils import normalizar_datos_rma

        items_mix = list(datos.get("lote_mixto_items") or [])
        es_ent = bool(datos.get("es_entrenamiento"))
        anio = datos["fecha"].year
        anio2 = str(anio)[2:]
        pref_lote = "ENT-LOTE-" if es_ent else "LOTE-"
        id_lote = datos.get("id_lote") or f"{pref_lote}{uuid.uuid4().hex[:10].upper()}"
        self.id_lote_actual = id_lote

        if not (_HAS_DB and _db_pool):
            folios_demo = []
            for it_d in items_mix:
                p_d = str(it_d.get("tipo_documento") or "OS").upper()
                q_d = int(it_d.get("cantidad") or 1)
                for n_d in range(1, q_d + 1):
                    folios_demo.append(f"{'ENT-' if es_ent else ''}{p_d}-{anio2}-{n_d:03d}  [DEMO]")
            return folios_demo

        expanded = []
        for it_m in items_mix:
            p_m = str(it_m.get("tipo_documento") or "OS").upper()
            q_m = int(it_m.get("cantidad") or 1)
            for idx_q in range(q_m):
                expanded.append((p_m, it_m, idx_q))

        rank_map = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
        expanded.sort(key=lambda x: rank_map.get(x[0], 99))

        folios_out: list[str] = []
        ordenes_out: list[dict] = []
        conn = _db_pool.get_connection()
        try:
            with conn.cursor() as cur:
                unique_prefixes = sorted({p for p, _, _ in expanded})
                next_seq: dict[str, int] = {}
                for p_u in unique_prefixes:
                    cur.execute(
                        "SELECT COALESCE(MAX(consecutivo), 0) FROM ordenes_servicio "
                        "WHERE UPPER(TRIM(COALESCE(tipo_documento, ''))) = %s AND EXTRACT(YEAR FROM fecha) = %s "
                        "AND COALESCE(es_entrenamiento, FALSE) = %s",
                        (p_u, anio, es_ent),
                    )
                    row_s = cur.fetchone()
                    max_o = int(row_s[0] or 0) if row_s else 0
                    max_c = 0
                    if not es_ent:
                        cur.execute(
                            "SELECT COALESCE(ultimo_consecutivo, 0) FROM control_folios WHERE tipo_folio = %s AND anio = %s",
                            (p_u, anio),
                        )
                        rc = cur.fetchone()
                        max_c = int(rc[0] or 0) if rc else 0
                    next_seq[p_u] = max(max_o, max_c) + 1

                offsets = {p: 0 for p in unique_prefixes}
                planned = []
                for ord_idx, (p_i, it_i, sub_i) in enumerate(expanded, start=1):
                    c_num = next_seq[p_i] + offsets[p_i]
                    offsets[p_i] += 1
                    is_p3 = es_ent or p_i in ("OSOB", "OSOCC", "OSOI", "OSOCS")
                    pfx = f"ENT-{p_i}-{anio2}" if es_ent else f"{p_i}-{anio2}"
                    fol = f"{pfx}-{c_num:03d}" if is_p3 else f"{pfx}-{c_num}"
                    planned.append((ord_idx, p_i, c_num, fol, it_i, sub_i))

                res_sum = formatear_resumen_lote([x[3] for x in planned], modalidad=datos.get("modalidad", ""))
                rango_lote_safe = res_sum.get("rango_lote") or None

                for ord_idx, p_i, c_num, fol, it_i, sub_i in planned:
                    obs_i = str(it_i.get("observaciones") or datos.get("observaciones") or "").strip()
                    if p_i == "RMA":
                        rn = normalizar_datos_rma({
                            "partidas": it_i.get("partidas") or datos.get("partidas") or [],
                            "observaciones": obs_i,
                        })
                        dt_obj = {
                            "folio_os": fol,
                            "folio_rma": fol,
                            "partidas": rn.get("partidas", []),
                            "refacciones": rn.get("refacciones", []),
                            "items": rn.get("items", []),
                            "observaciones": rn.get("observaciones", ""),
                            "observaciones_tecnico": rn.get("observaciones", ""),
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    else:
                        dt_obj = {
                            **{k: v for k, v in it_i.items() if k not in ("equipos",)},
                            "folio_os": fol,
                            "observaciones": obs_i,
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    cur.execute(
                        """
                        INSERT INTO ordenes_servicio (
                            folio_os, consecutivo, tipo_documento, modalidad, fecha,
                            tipo_servicio, id_cliente, id_tecnico, observaciones,
                            estado, id_lote, rango_lote, orden_en_lote, sucursal_id,
                            datos_tecnicos_json, sync_status, es_entrenamiento, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, NOW()
                        )
                        """,
                        (
                            fol, c_num, p_i, datos.get("modalidad", "FISICO"), datos["fecha"],
                            it_i.get("tipo_servicio") or p_i, datos.get("id_cliente"), datos.get("id_tecnico"),
                            obs_i or None, estado, id_lote, rango_lote_safe, ord_idx, datos.get("sucursal_id"),
                            json.dumps(dt_obj, ensure_ascii=False, default=str),
                            datos.get("sync_status", "PENDIENTE"), es_ent,
                        ),
                    )
                    folios_out.append(fol)
                    ordenes_out.append({"folio_os": fol, "tipo_documento": p_i, "orden_en_lote": ord_idx, **dt_obj})
                    if p_i != "RMA" and bool(it_i.get("es_multi_intervalo")):
                        try:
                            cur.execute("SAVEPOINT sp_lm_mi")
                            cur.execute(
                                "UPDATE ordenes_servicio SET es_multi_intervalo = %s, intervalos_json = %s WHERE folio_os = %s",
                                (True, it_i.get("intervalos_json"), fol),
                            )
                            cur.execute("RELEASE SAVEPOINT sp_lm_mi")
                        except Exception:
                            try:
                                cur.execute("ROLLBACK TO SAVEPOINT sp_lm_mi")
                            except Exception:
                                pass

                if not es_ent:
                    for p_u in unique_prefixes:
                        ult = next_seq[p_u] + offsets[p_u] - 1
                        cur.execute(
                            "UPDATE control_folios SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, %s), updated_at = NOW() WHERE tipo_folio = %s AND anio = %s",
                            (ult, p_u, anio),
                        )
                conn.commit()
            self._ultimo_resultado_lote_mixto = {"id_lote": id_lote, "folios": folios_out, "ordenes": ordenes_out}
            return folios_out
        except Exception:
            conn.rollback()
            raise
        finally:
            _db_pool.release_connection(conn)

        import uuid
        if cant > 1:
            pref_lote = "ENT-LOTE-" if es_ent_res else "LOTE-"
            id_lote = datos.get("id_lote") or f"{pref_lote}{uuid.uuid4().hex[:8].upper()}"
        else:
            id_lote = None  # FORMATOS INDIVIDUALES NUNCA LLEVAN ID DE LOTE
        self.id_lote_actual = id_lote
        # rango_lote: se calcula después de conocer folio_base (ver más abajo)
        _rango_lote: str | None = None

        try:
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    try:
                        cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_formato_at TIMESTAMP")
                        cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_por TEXT")
                        cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firmado_at TIMESTAMP")
                        cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS vendedor_solicitante TEXT")
                    except Exception:
                        pass
                    # Verificar tipo de columna id_lote en ordenes_servicio (VARCHAR vs UUID)
                    _id_lote_db = id_lote
                    if id_lote is not None:
                        try:
                            cur.execute(
                                "SELECT data_type FROM information_schema.columns WHERE table_name = 'ordenes_servicio' AND column_name = 'id_lote'"
                            )
                            _col_row = cur.fetchone()
                            if _col_row and str(_col_row[0]).lower() == "uuid":
                                try:
                                    uuid.UUID(str(id_lote))
                                except ValueError:
                                    _id_lote_db = str(uuid.uuid4())
                        except Exception:
                            pass
                    else:
                        _id_lote_db = None
                    # Determinar prefijo y base a partir del folio manual proveído por el usuario.
                    # El campo input_folio_inicial siempre tiene prioridad sobre cualquier valor
                    # calculado automáticamente. Si folio_base está vacío (caso defensivo),
                    # se usa el consecutivo actual de control_folios + 1.
                    folio_base = datos.get("folio_base", "").strip()
                    logger.info("[RESERVAR] folio_base recibido: %r (tipo=%s, cant=%d)",
                                folio_base, tipo, cant)
                    parts = folio_base.split("-")
                    if len(parts) >= 2 and parts[-1].isdigit():
                        consec_base = int(parts[-1])
                        prefix = "-".join(parts[:-1])
                        logger.info("[RESERVAR] Usando folio del usuario: prefix=%r, consec_base=%d",
                                    prefix, consec_base)
                    else:
                        # Folio_base mal formado o vacío: consultar consecutivo actual de BD
                        try:
                            from models.folio_manager import FolioManager
                            consec_base = FolioManager.get_current_consecutivo(tipo, anio) + 1
                        except Exception:
                            consec_base = 1
                        prefix = f"{tipo}-{anio2}"
                        logger.warning("[RESERVAR] folio_base inválido %r, usando consecutivo BD: %s-%d",
                                       folio_base, prefix, consec_base)

                    # Calcular rango_lote una sola vez (antes del loop)
                    _is_osob_fmt = (
                        es_ent_res
                        or (str(tipo).upper() in ("OSOB", "OSOCC", "OSOI", "OSOCS"))
                        or prefix.upper().startswith(("OSOB", "OSOCC", "OSOI", "OSOCS", "ENT-"))
                    )
                    if es_ent_res and not prefix.upper().startswith("ENT-"):
                        prefix = f"ENT-{prefix}"
                    if cant > 1:
                        folio_ini = f"{prefix}-{consec_base:03d}" if _is_osob_fmt else f"{prefix}-{consec_base}"
                        folio_fin = f"{prefix}-{consec_base + cant - 1:03d}" if _is_osob_fmt else f"{prefix}-{consec_base + cant - 1}"
                        _rango_lote = f"{folio_ini} al {folio_fin}"
                        logger.info("[RESERVAR] rango_lote=%r  id_lote=%s", _rango_lote, id_lote)

                    # ── Extraer lista de paneles de instrumentos (_equipos) antes del bucle ──
                    _equipos = list(_equipos_pre) or [datos]

                    for idx in range(cant):
                        i = idx
                        consec = consec_base + idx
                        folio = f"{prefix}-{consec:03d}" if _is_osob_fmt else f"{prefix}-{consec}"

                        # ── Obtener diccionario exclusivo del instrumento idx (NUNCA compartir referencia al primero) ──
                        datos_eq = copy.deepcopy(_equipos[idx]) if idx < len(_equipos) else {}

                        marca                = datos_eq.get('marca') or datos_eq.get('equipo_marca') or datos.get('indicador_marca') or datos.get('celda_a_marca') or ""
                        modelo               = datos_eq.get('modelo') or datos_eq.get('equipo_modelo') or datos.get('indicador_modelo') or datos.get('celda_a_modelo') or ""
                        serie                = datos_eq.get('serie') or datos_eq.get('ns') or datos_eq.get('numero_serie') or datos_eq.get('equipo_ns') or datos.get('indicador_serie') or ""
                        id_indicador         = datos_eq.get('id_indicador') or datos_eq.get('id_equipo') or datos_eq.get('equipo_id') or datos.get('indicador_id') or ""
                        capacidad_maxima     = datos_eq.get('capacidad_maxima') or datos_eq.get('alcance_max') or datos_eq.get('capacidad_max') or datos_eq.get('equipo_alcance') or datos.get('cap_maxima') or datos.get('celda_a_capacidad') or ""
                        division_minima      = datos_eq.get('division_minima') or datos_eq.get('div_minima') or datos_eq.get('division_min') or datos_eq.get('equipo_division') or datos.get('div_minima') or ""
                        ubicacion            = datos_eq.get('ubicacion') or datos_eq.get('ubicacion_interna') or datos_eq.get('equipo_ubicacion') or datos.get('ubicacion') or ""
                        tipo_instrumento     = datos_eq.get('tipo_instrumento') or datos.get('tipo_estructura') or ""
                        aplica_excentricidad = datos_eq.get('aplica_excentricidad')
                        puntos_apoyo         = datos_eq.get('puntos_apoyo') or datos_eq.get('filas_excentricidad') or datos.get('puntos_apoyo')
                        pts_exactitud        = datos_eq.get('pts_exactitud') or datos_eq.get('filas_exactitud') or datos_eq.get('puntos_exactitud') or datos.get('filas_exactitud') or 5
                        aplica_sustitucion   = bool(datos_eq.get('aplica_sustitucion') or datos_eq.get('es_enlace_sustitucion') or datos_eq.get('es_sustitucion') or False)

                        _marca           = str(marca).strip() or None
                        _modelo          = str(modelo).strip() or None
                        _ns              = str(serie).strip() or None
                        _id_eq           = str(id_indicador).strip() or None
                        _ubicacion       = str(ubicacion).strip() or (
                            (datos.get("cliente_destino") or datos.get("cliente") or "Stock / Taller Básculas PESA")
                            if str(tipo).upper() in ("OSOCC", "OSOI", "OSOCS") else None
                        )
                        _tipo_ins_nombre = str(tipo_instrumento).strip() or None
                        _id_tipo_inst    = datos_eq.get("id_tipo_instrumento")
                        if _id_tipo_inst is None and idx == 0:
                            _id_tipo_inst = datos.get("id_tipo_instrumento")

                        # capacidad y división: normalizar a numérico
                        def _to_num(v):
                            if v is None: return None
                            try:
                                return float(str(v).replace(",", ".").replace(" ", "").split()[0])
                            except Exception:
                                return None

                        from services.metrology import formatear_division_minima
                        _cap_raw  = capacidad_maxima
                        _div_raw  = division_minima
                        _cap_num  = _to_num(_cap_raw)
                        _div_num  = _to_num(_div_raw)
                        _cap_str  = str(_cap_raw).strip() or None
                        _div_str  = formatear_division_minima(_div_raw) or None

                        # secciones: del eq o del campo general
                        _secciones = datos_eq.get("secciones") or datos_eq.get("num_secciones") or datos.get("secciones_camionera") or None
                        try:
                            _secciones = int(_secciones) if _secciones else None
                        except Exception:
                            _secciones = None

                        # aplica_excentricidad: inferir de tipo instrumento si no hay dato
                        _aplica_exc = aplica_excentricidad
                        if _aplica_exc is None:
                            _tipo_low = (_tipo_ins_nombre or "").lower()
                            _TIPOS_SIN_EXC = ["tolva", "tanque", "silo", "grúa", "grua", "colgante", "gancho"]
                            _aplica_exc = not any(k in _tipo_low for k in _TIPOS_SIN_EXC)
                        else:
                            _aplica_exc = bool(_aplica_exc)

                        # filas_excentricidad: del instrumento i o por defecto según secciones
                        _filas_exc = datos_eq.get("filas_excentricidad") or puntos_apoyo
                        try:
                            _filas_exc = int(_filas_exc) if _filas_exc is not None and str(_filas_exc).strip() != "" else None
                        except Exception:
                            _filas_exc = None
                        if not _filas_exc and _secciones:
                            _filas_exc = _secciones

                        # Asegurar que datos_eq tenga normalizados todos sus campos individuales
                        datos_eq["marca"]                = _marca or ""
                        datos_eq["modelo"]               = _modelo or ""
                        datos_eq["serie"]                = _ns or ""
                        datos_eq["ns"]                   = _ns or ""
                        datos_eq["id_indicador"]         = _id_eq or ""
                        datos_eq["id_equipo"]            = _id_eq or ""
                        datos_eq["capacidad_maxima"]     = _cap_str or ""
                        datos_eq["alcance_max"]          = _cap_str or ""
                        datos_eq["division_minima"]      = _div_str or ""
                        datos_eq["div_minima"]           = _div_str or ""
                        datos_eq["ubicacion"]            = _ubicacion or ""
                        datos_eq["id_tipo_instrumento"]  = _id_tipo_inst
                        datos_eq["tipo_instrumento"]     = _tipo_ins_nombre or ""
                        datos_eq["aplica_excentricidad"] = _aplica_exc
                        datos_eq["puntos_apoyo"]         = puntos_apoyo if puntos_apoyo is not None else (_filas_exc or 5)
                        datos_eq["filas_excentricidad"]  = _filas_exc or 5
                        datos_eq["pts_exactitud"]        = pts_exactitud
                        datos_eq["filas_exactitud"]      = pts_exactitud
                        datos_eq["puntos_exactitud"]     = pts_exactitud
                        datos_eq["aplica_sustitucion"]   = aplica_sustitucion
                        datos_eq["usa_sustitucion"]      = aplica_sustitucion
                        datos_eq["es_enlace_sustitucion"] = aplica_sustitucion
                        datos_eq["es_sustitucion"]       = aplica_sustitucion
                        datos_eq["es_multi_intervalo"]   = bool(datos_eq.get("es_multi_intervalo"))
                        datos_eq["intervalos"]           = list(datos_eq.get("intervalos") or [])
                        datos_eq["intervalos_json"]      = (
                            datos_eq.get("intervalos_json")
                            if datos_eq["es_multi_intervalo"]
                            else None
                        )

                        from services.metrology import limpiar_numero_regulatorio as _limp_reg
                        _num_cca_eq = _limp_reg(datos_eq.get("numero_cca") or datos_eq.get("cca") or datos.get("numero_cca")) or None
                        _num_dve_eq = _limp_reg(datos_eq.get("numero_dve") or datos_eq.get("folio_dve") or datos.get("numero_dve")) or None
                        datos_eq["numero_cca"] = _num_cca_eq or ""
                        datos_eq["cca"] = _num_cca_eq or ""
                        datos_eq["numero_dve"] = _num_dve_eq or ""
                        datos_eq["folio_dve"] = _num_dve_eq or ""

                        # Serializar datos_tecnicos_json independiente para el folio i
                        _rma_items = copy.deepcopy(datos.get("items") or datos.get("partidas") or [])
                        _obs_pg = str(datos.get("observaciones") or datos.get("observaciones_tecnico") or "").strip()
                        if str(tipo).upper() == "RMA":
                            from services.rma_utils import normalizar_datos_rma
                            _rma_norm = normalizar_datos_rma({
                                "partidas": _rma_items,
                                "observaciones": _obs_pg,
                            })
                            _dt_dict = {
                                "folio_os": folio,
                                "folio_rma": folio,
                                "partidas": _rma_norm.get("partidas", []),
                                "refacciones": _rma_norm.get("refacciones", []),
                                "items": _rma_norm.get("items", []),
                                "observaciones": _rma_norm.get("observaciones", ""),
                                "observaciones_tecnico": _rma_norm.get("observaciones", ""),
                                "id_lote": id_lote,
                                "rango_lote": _rango_lote,
                                "correo_cliente": datos.get("correo_cliente"),
                                "cliente": datos.get("cliente"),
                                "sucursal_nombre": datos.get("sucursal_nombre"),
                                "tecnico_nombre": datos.get("tecnico_nombre"),
                            }
                            _marca = _modelo = _ns = _id_eq = None
                            _ubicacion = None
                            _cap_num = _div_num = None
                            _cap_str = _div_str = None
                            _num_cca_eq = _num_dve_eq = None
                            _id_tipo_inst = None
                            _aplica_exc = False
                            _filas_exc = None
                            _secciones = None
                        else:
                            _dt_dict = {
                                "folio_os": folio,
                                "partidas": _rma_items,
                                "refacciones": _rma_items,
                                "items": _rma_items,
                                "observaciones": _obs_pg,
                                "observaciones_tecnico": _obs_pg,
                            }
                            for _k, _v in datos.items():
                                if _k not in ("fecha", "items", "partidas", "refacciones", "equipos") and _v is not None:
                                    try:
                                        _dt_dict[_k] = copy.deepcopy(_v)
                                    except Exception:
                                        _dt_dict[_k] = _v
                            # Sobrescribir con los campos exclusivos del instrumento idx (datos_eq)
                            for _k, _v in datos_eq.items():
                                _dt_dict[_k] = copy.deepcopy(_v)
                            _dt_dict["id_lote"] = id_lote
                            _dt_dict["rango_lote"] = _rango_lote
                            _dt_dict["equipos"] = [copy.deepcopy(datos_eq)]
                        if str(tipo).upper() == "OSOCC":
                            from services.osocc_utils import normalizar_osocc_payload
                            _os_nc, _os_cels = normalizar_osocc_payload(
                                {**datos, **datos_eq},
                                cantidad_celdas_hint=datos.get("cantidad_celdas"),
                                base_marca=str(datos.get("celda_marca") or _marca or ""),
                                base_modelo=str(datos.get("celda_modelo") or _modelo or ""),
                                base_capacidad=str(datos.get("celda_capacidad") or _cap_str or ""),
                                base_unidad=str(datos.get("celda_unidad_capacidad") or "kg"),
                            )
                            _os_cels_json = json.dumps(_os_cels, ensure_ascii=False)
                            _dt_dict["cantidad_celdas"] = _os_nc
                            _dt_dict["celdas"] = _os_cels
                            _dt_dict["celdas_json"] = _os_cels_json
                            if datos.get("cliente_destino"):
                                _dt_dict["cliente_destino"] = datos.get("cliente_destino")
                        elif str(tipo).upper() == "OSOI":
                            from services.observaciones_equipos_utils import normalizar_osoi_payload
                            _n_oi, _inds_oi = normalizar_osoi_payload(
                                {**datos, **datos_eq},
                                cantidad_hint=datos.get("cantidad_indicadores"),
                                base_marca=str(datos.get("base_marca") or _marca or ""),
                                base_modelo=str(datos.get("base_modelo") or _modelo or ""),
                            )
                            _dt_dict["cantidad_indicadores"] = _n_oi
                            _dt_dict["indicadores"] = _inds_oi
                            if _inds_oi:
                                _marca = _marca or str(_inds_oi[0].get("marca") or "") or None
                                _modelo = _modelo or str(_inds_oi[0].get("modelo") or "") or None
                        elif str(tipo).upper() == "OSOCS":
                            from services.observaciones_equipos_utils import normalizar_osocs_payload
                            _n_oc, _cajs_oc = normalizar_osocs_payload(
                                {**datos, **datos_eq},
                                cantidad_hint=datos.get("cantidad_cajas"),
                                base_marca=str(datos.get("base_marca") or _marca or ""),
                                base_modelo=str(datos.get("base_modelo") or _modelo or ""),
                            )
                            _dt_dict["cantidad_cajas"] = _n_oc
                            _dt_dict["cajas_sumadoras"] = _cajs_oc
                            if _cajs_oc:
                                _marca = _marca or str(_cajs_oc[0].get("marca") or "") or None
                                _modelo = _modelo or str(_cajs_oc[0].get("modelo") or "") or None
                        _dt_json_str = json.dumps(_dt_dict, ensure_ascii=False, default=str)

                        # Bloquear colisión: JAMÁS sobrescribir una orden existente (puede tener firmas/lecturas)
                        cur.execute(
                            "SELECT id, estado FROM ordenes_servicio WHERE folio_os = %s",
                            (folio,)
                        )
                        os_existente = cur.fetchone()
                        if os_existente:
                            conn.rollback()
                            raise RuntimeError(
                                f"El folio {folio} ya existe en la base de datos (estado: {os_existente[1] or 'desconocido'}). "
                                "Actualice el consecutivo; no se sobrescribió ningún registro."
                            )
                        if True:
                            cur.execute(
                                """
                                INSERT INTO ordenes_servicio (
                                    folio_os, consecutivo, tipo_documento, modalidad, fecha,
                                    id_tipo_servicio, tipo_servicio, id_cliente, id_tecnico,
                                    observaciones, estado, id_lote, rango_lote,
                                    id_tipo_instrumento, aplica_excentricidad, filas_excentricidad,
                                    tipo_estructura, secciones_camionera, tipo_instalacion_camionera,
                                    marca, modelo, ns, id_equipo, ubicacion,
                                    alcance_max, div_minima,
                                    instrumento_capacidad, instrumento_division,
                                    numero_cca, numero_dve,
                                    num_secciones, sucursal_id,
                                    datos_tecnicos_json, sync_status, updated_at
                                ) VALUES (
                                    %s, %s, %s, %s, %s,
                                    %s, %s, %s, %s,
                                    %s, %s, %s, %s,
                                    %s, %s, %s,
                                    %s, %s, %s,
                                    %s, %s, %s, %s, %s,
                                    %s, %s,
                                    %s, %s,
                                    %s, %s,
                                    %s, %s,
                                    %s, %s, NOW()
                                )
                                """,
                                (
                                    folio, consec, tipo,
                                    datos.get("modalidad", "FISICO"),
                                    datos["fecha"],
                                    datos.get("id_tipo_servicio"),
                                    datos.get("tipo_servicio_mapped"),
                                    datos.get("id_cliente"),
                                    datos.get("id_tecnico"),
                                    datos.get("observaciones_tecnico"),
                                    estado, _id_lote_db, _rango_lote,
                                    _id_tipo_inst,
                                    _aplica_exc,
                                    _filas_exc,
                                    datos.get("tipo_estructura"),
                                    _secciones,
                                    datos.get("tipo_instalacion_camionera"),
                                    # ── datos del instrumento ──
                                    _marca, _modelo, _ns, _id_eq, _ubicacion,
                                    _cap_num, _div_num,
                                    _cap_str, _div_str,
                                    _num_cca_eq, _num_dve_eq,
                                    _secciones,
                                    datos.get("sucursal_id"),
                                    _dt_json_str,
                                    datos.get("sync_status", "PENDIENTE"),
                                ),
                            )
                            try:
                                from services.control_recepcion_service import now_mexico_naive
                                _creado_now = now_mexico_naive()
                                _creado_usr = "Sistema"
                                if _HAS_SESSION and session is not None:
                                    _creado_usr = str(
                                        getattr(session, "full_name", "")
                                        or getattr(session, "nombre", "")
                                        or getattr(session, "username", "")
                                        or "Sistema"
                                    ).strip() or "Sistema"
                                _vend_res = str(datos.get("vendedor_solicitante") or "Iván Colín").strip() or "Iván Colín"
                                cur.execute(
                                    """
                                    UPDATE ordenes_servicio
                                    SET creado_formato_at    = COALESCE(creado_formato_at, %s),
                                        creado_por           = COALESCE(NULLIF(TRIM(creado_por), ''), %s),
                                        firmado_at           = NULL,
                                        vendedor_solicitante = %s
                                    WHERE folio_os = %s
                                    """,
                                    (_creado_now, _creado_usr, _vend_res, folio),
                                )
                            except Exception as _exc_traza:
                                logger.debug("[RESERVAR] Trazabilidad fechas omitida: %s", _exc_traza)
                        # Se agrega siempre para que el PDF se genere correctamente
                        folios.append(folio)

                        # Persistir columnas metrológicas 1:1 (motivo_no_excentricidad, puntos, geometria, enlaces de sustitución)
                        try:
                            _mot_no_db = str(datos_eq.get("motivo_no_excentricidad") or "").strip() if not _aplica_exc else None
                            _geo_db = str(datos_eq.get("geometria_plataforma") or "Libre").strip() if _aplica_exc else None
                            _n_enl_db = datos_eq.get("cantidad_enlaces") or datos_eq.get("num_enlaces_sustitucion") or datos_eq.get("num_enlaces")
                            _n_enl_db = int(_n_enl_db) if (_n_enl_db is not None and aplica_sustitucion) else None
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET motivo_no_excentricidad = %s,
                                    puntos_excentricidad = %s,
                                    puntos_exactitud = %s,
                                    geometria_puntos = %s,
                                    usa_sustitucion = %s,
                                    aplica_enlaces_sustitucion = %s,
                                    cantidad_enlaces = %s
                                WHERE folio_os = %s
                                """,
                                (
                                    _mot_no_db,
                                    _filas_exc or 5,
                                    int(pts_exactitud or 5),
                                    _geo_db,
                                    bool(aplica_sustitucion),
                                    bool(aplica_sustitucion),
                                    _n_enl_db,
                                    folio,
                                ),
                            )
                            try:
                                _ico_db = str(datos_eq.get("excentricidad_icono") or "").strip().upper() if not _aplica_exc else None
                                _esp_db = str(datos_eq.get("excentricidad_otro_especificacion") or "").strip() if not _aplica_exc else None
                                cur.execute(
                                    """
                                    UPDATE ordenes_servicio
                                    SET tipo_instrumento = COALESCE(%s, tipo_instrumento),
                                        excentricidad_icono = COALESCE(%s, excentricidad_icono),
                                        excentricidad_otro_especificacion = COALESCE(%s, excentricidad_otro_especificacion)
                                    WHERE folio_os = %s
                                    """,
                                    (_tipo_ins_nombre, _ico_db, _esp_db, folio),
                                )
                            except Exception:
                                if _tipo_ins_nombre:
                                    try:
                                        cur.execute(
                                            "UPDATE ordenes_servicio SET tipo_instrumento = %s WHERE folio_os = %s",
                                            (_tipo_ins_nombre, folio),
                                        )
                                    except Exception:
                                        pass
                            try:
                                cur.execute("SAVEPOINT sp_os_mi")
                                cur.execute(
                                    """
                                    UPDATE ordenes_servicio
                                    SET es_multi_intervalo = %s,
                                        intervalos_json = %s
                                    WHERE folio_os = %s
                                    """,
                                    (
                                        bool(datos_eq.get("es_multi_intervalo")),
                                        datos_eq.get("intervalos_json"),
                                        folio,
                                    ),
                                )
                                cur.execute("RELEASE SAVEPOINT sp_os_mi")
                            except Exception:
                                try:
                                    cur.execute("ROLLBACK TO SAVEPOINT sp_os_mi")
                                except Exception:
                                    pass
                        except Exception as _exc_enl:
                            logger.debug("[RESERVAR] Columnas extendidas de enlaces omitidas: %s", _exc_enl)

                        # Persistir correo del cliente precargado desde oficina (se heredará en la tablet)
                        _correo_pre_db = str(datos.get("correo_destino") or datos.get("correo_cliente") or "").strip()
                        if _correo_pre_db and "@" in _correo_pre_db:
                            try:
                                cur.execute(
                                    """
                                    UPDATE ordenes_servicio
                                    SET correo_destino = %s,
                                        correo_cliente = %s
                                    WHERE folio_os = %s
                                    """,
                                    (_correo_pre_db, _correo_pre_db, folio),
                                )
                            except Exception:
                                pass

                        # Persistir bandera es_entrenamiento cuando aplica
                        if es_ent_res:
                            try:
                                cur.execute(
                                    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE"
                                )
                                cur.execute(
                                    "UPDATE ordenes_servicio SET es_entrenamiento = TRUE WHERE folio_os = %s",
                                    (folio,),
                                )
                            except Exception:
                                pass

                        if str(tipo).upper() == "OSOCC":
                            try:
                                cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cantidad_celdas INTEGER DEFAULT 1")
                                cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS celdas_json TEXT")
                                cur.execute(
                                    "UPDATE ordenes_servicio SET cantidad_celdas = %s, celdas_json = %s WHERE folio_os = %s",
                                    (
                                        int(_dt_dict.get("cantidad_celdas") or 1),
                                        _dt_dict.get("celdas_json"),
                                        folio,
                                    ),
                                )
                            except Exception:
                                pass

                        # Persistir marcas y modelos capturados en catalogo_marcas_modelos (nunca en entrenamiento)
                        if _equipos and not es_ent_res:
                            for eq in _equipos:
                                eq_m = str(eq.get("marca") or "").strip()
                                eq_mod = str(eq.get("modelo") or "").strip()
                                if eq_m and eq_mod:
                                    try:
                                        cur.execute("""
                                            INSERT INTO catalogo_marcas_modelos (marca, modelo)
                                            VALUES (%s, %s)
                                            ON CONFLICT (marca, modelo) DO NOTHING
                                        """, (eq_m, eq_mod))
                                    except Exception:
                                        pass

                    # Actualizar control_folios ÚNICAMENTE para producción (jamás en Modo Entrenamiento)
                    if not es_ent_res:
                        ultimo_consec_usado = consec_base + cant - 1
                        cur.execute(
                            "SELECT id FROM control_folios WHERE tipo_folio = %s AND anio = %s",
                            (tipo, anio)
                        )
                        cf_row = cur.fetchone()
                        if cf_row:
                            cur.execute(
                                """
                                UPDATE control_folios
                                SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, %s),
                                    updated_at = NOW()
                                WHERE tipo_folio = %s AND anio = %s
                                """,
                                (ultimo_consec_usado, tipo, anio)
                            )
                        else:
                            cur.execute(
                                """
                                INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                                VALUES (%s, %s, %s, NOW())
                                """,
                                (tipo, anio, ultimo_consec_usado)
                            )
                        logger.info("[RESERVAR] control_folios actualizado: tipo=%s, anio=%s, ultimo_consecutivo=%d",
                                    tipo, anio, ultimo_consec_usado)

                    if len(folios) != cant:
                        conn.rollback()
                        raise RuntimeError(
                            f"Integridad de lote violada: se solicitaron {cant} folios pero solo se insertaron {len(folios)}."
                        )

                conn.commit()
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc:
            logger.error("Error reservando folios: %s", exc)
            raise

        if not es_ent_res and folios:
            try:
                from services.equipo_service import EquipoDesktopRepo
                for _fl_sync in folios:
                    EquipoDesktopRepo.sincronizar_folio_bg(_fl_sync)
            except Exception as _exc_sync_bg:
                logger.debug("Auto-sync equipo desktop omitido: %s", _exc_sync_bg)
            try:
                from services.catalog_cache import catalog_cache
                catalog_cache.invalidate_equipos(datos.get("id_cliente"), datos.get("sucursal_id"))
            except Exception:
                pass

        return folios

    def _reservar_lote_mixto_pg(self, datos: dict, estado: str = "PROCESO") -> list[str]:
        """Fallback transaccional directo a PostgreSQL para Lote Mixto cuando no se usa API."""
        import uuid
        from services.lote_format import DOC_PREFIX_ORDER, formatear_resumen_lote
        from services.rma_utils import normalizar_datos_rma

        items_mix = list(datos.get("lote_mixto_items") or [])
        es_ent = bool(datos.get("es_entrenamiento"))
        anio = datos["fecha"].year
        anio2 = str(anio)[2:]
        pref_lote = "ENT-LOTE-" if es_ent else "LOTE-"
        id_lote = datos.get("id_lote") or f"{pref_lote}{uuid.uuid4().hex[:10].upper()}"
        self.id_lote_actual = id_lote

        if not (_HAS_DB and _db_pool):
            folios_demo = []
            for it_d in items_mix:
                p_d = str(it_d.get("tipo_documento") or "OS").upper()
                q_d = int(it_d.get("cantidad") or 1)
                for n_d in range(1, q_d + 1):
                    folios_demo.append(f"{'ENT-' if es_ent else ''}{p_d}-{anio2}-{n_d:03d}  [DEMO]")
            return folios_demo

        expanded = []
        for it_m in items_mix:
            p_m = str(it_m.get("tipo_documento") or "OS").upper()
            q_m = int(it_m.get("cantidad") or 1)
            for idx_q in range(q_m):
                expanded.append((p_m, it_m, idx_q))

        rank_map = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
        expanded.sort(key=lambda x: rank_map.get(x[0], 99))

        folios_out: list[str] = []
        ordenes_out: list[dict] = []
        conn = _db_pool.get_connection()
        try:
            with conn.cursor() as cur:
                unique_prefixes = sorted({p for p, _, _ in expanded})
                next_seq: dict[str, int] = {}
                for p_u in unique_prefixes:
                    cur.execute(
                        "SELECT COALESCE(MAX(consecutivo), 0) FROM ordenes_servicio "
                        "WHERE UPPER(TRIM(COALESCE(tipo_documento, ''))) = %s AND EXTRACT(YEAR FROM fecha) = %s "
                        "AND COALESCE(es_entrenamiento, FALSE) = %s",
                        (p_u, anio, es_ent),
                    )
                    row_s = cur.fetchone()
                    max_o = int(row_s[0] or 0) if row_s else 0
                    max_c = 0
                    if not es_ent:
                        cur.execute(
                            "SELECT COALESCE(ultimo_consecutivo, 0) FROM control_folios WHERE tipo_folio = %s AND anio = %s",
                            (p_u, anio),
                        )
                        rc = cur.fetchone()
                        max_c = int(rc[0] or 0) if rc else 0
                    next_seq[p_u] = max(max_o, max_c) + 1

                offsets = {p: 0 for p in unique_prefixes}
                planned = []
                for ord_idx, (p_i, it_i, sub_i) in enumerate(expanded, start=1):
                    c_num = next_seq[p_i] + offsets[p_i]
                    offsets[p_i] += 1
                    is_p3 = es_ent or p_i in ("OSOB", "OSOCC", "OSOI", "OSOCS")
                    pfx = f"ENT-{p_i}-{anio2}" if es_ent else f"{p_i}-{anio2}"
                    fol = f"{pfx}-{c_num:03d}" if is_p3 else f"{pfx}-{c_num}"
                    planned.append((ord_idx, p_i, c_num, fol, it_i, sub_i))

                res_sum = formatear_resumen_lote([x[3] for x in planned], modalidad=datos.get("modalidad", ""))
                rango_lote_safe = res_sum.get("rango_lote") or None

                for ord_idx, p_i, c_num, fol, it_i, sub_i in planned:
                    obs_i = str(it_i.get("observaciones") or datos.get("observaciones") or "").strip()
                    if p_i == "RMA":
                        rn = normalizar_datos_rma({
                            "partidas": it_i.get("partidas") or datos.get("partidas") or [],
                            "observaciones": obs_i,
                        })
                        dt_obj = {
                            "folio_os": fol,
                            "folio_rma": fol,
                            "partidas": rn.get("partidas", []),
                            "refacciones": rn.get("refacciones", []),
                            "items": rn.get("items", []),
                            "observaciones": rn.get("observaciones", ""),
                            "observaciones_tecnico": rn.get("observaciones", ""),
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    else:
                        dt_obj = {
                            **{k: v for k, v in it_i.items() if k not in ("equipos",)},
                            "folio_os": fol,
                            "observaciones": obs_i,
                            "id_lote": id_lote,
                            "rango_lote": rango_lote_safe,
                            "orden_en_lote": ord_idx,
                        }
                    cur.execute(
                        """
                        INSERT INTO ordenes_servicio (
                            folio_os, consecutivo, tipo_documento, modalidad, fecha,
                            tipo_servicio, id_cliente, id_tecnico, observaciones,
                            estado, id_lote, rango_lote, orden_en_lote, sucursal_id,
                            datos_tecnicos_json, sync_status, es_entrenamiento, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, NOW()
                        )
                        """,
                        (
                            fol, c_num, p_i, datos.get("modalidad", "FISICO"), datos["fecha"],
                            it_i.get("tipo_servicio") or p_i, datos.get("id_cliente"), datos.get("id_tecnico"),
                            obs_i or None, estado, id_lote, rango_lote_safe, ord_idx, datos.get("sucursal_id"),
                            json.dumps(dt_obj, ensure_ascii=False, default=str),
                            datos.get("sync_status", "PENDIENTE"), es_ent,
                        ),
                    )
                    folios_out.append(fol)
                    ordenes_out.append({"folio_os": fol, "tipo_documento": p_i, "orden_en_lote": ord_idx, **dt_obj})
                    if p_i != "RMA" and bool(it_i.get("es_multi_intervalo")):
                        try:
                            cur.execute("SAVEPOINT sp_lm_mi")
                            cur.execute(
                                "UPDATE ordenes_servicio SET es_multi_intervalo = %s, intervalos_json = %s WHERE folio_os = %s",
                                (True, it_i.get("intervalos_json"), fol),
                            )
                            cur.execute("RELEASE SAVEPOINT sp_lm_mi")
                        except Exception:
                            try:
                                cur.execute("ROLLBACK TO SAVEPOINT sp_lm_mi")
                            except Exception:
                                pass

                if not es_ent:
                    for p_u in unique_prefixes:
                        ult = next_seq[p_u] + offsets[p_u] - 1
                        cur.execute(
                            "UPDATE control_folios SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, %s), updated_at = NOW() WHERE tipo_folio = %s AND anio = %s",
                            (ult, p_u, anio),
                        )
                if folios_out:
                    try:
                        _vend_mix_pg = str(datos.get("vendedor_solicitante") or "Iván Colín").strip() or "Iván Colín"
                        cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS vendedor_solicitante TEXT")
                        cur.execute(
                            "UPDATE ordenes_servicio SET vendedor_solicitante = %s WHERE folio_os = ANY(%s)",
                            (_vend_mix_pg, folios_out),
                        )
                    except Exception:
                        pass
                conn.commit()
            self._ultimo_resultado_lote_mixto = {"id_lote": id_lote, "folios": folios_out, "ordenes": ordenes_out}
            return folios_out
        except Exception:
            conn.rollback()
            raise
        finally:
            _db_pool.release_connection(conn)



    def _generar_pdf_lote(self, folios: list[str], datos: dict) -> str:
        """
        Genera un único PDF que contiene todos los folios del lote.
        En modalidad FÍSICO: cada folio aparece 2 veces seguidas (papel calca).
        Las 2 páginas son idénticas, sin marca de agua ni etiqueta.
        Retorna la ruta del PDF generado.
        """
        import pathlib
        from services.lote_format import formatear_resumen_lote, extraer_prefijo_folio

        output_dir = pathlib.Path(r"C:\PesaServidorCentral\PDF_OS")
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except (PermissionError, OSError):
            output_dir = pathlib.Path.home() / "PesaServidorLocal" / "PDF_OS"
            output_dir.mkdir(parents=True, exist_ok=True)

        es_mixto_pdf = bool(datos.get("es_lote_mixto")) or (
            len({extraer_prefijo_folio(f)[0] for f in folios if f}) > 1
        )
        if es_mixto_pdf:
            res_f = formatear_resumen_lote(folios, modalidad=datos.get("modalidad", ""))
            raw_name = f"LOTE_MIXTO_{folios[0]}_a_{folios[-1]}" if len(folios) > 1 else (folios[0] if folios else "LOTE_MIXTO")
            nombre = "".join(c if (c.isalnum() or c in "-_") else "_" for c in raw_name)
        else:
            nombre = folios[0] if len(folios) == 1 else f"{folios[0]}_a_{folios[-1]}"

        pdf_path_obj = output_dir / f"{nombre}.pdf"
        counter = 1
        while pdf_path_obj.exists():
            try:
                with open(pdf_path_obj, "a"):
                    pass
                break
            except (PermissionError, OSError):
                pdf_path_obj = output_dir / f"{nombre}_{counter}.pdf"
                counter += 1
        pdf_path = str(pdf_path_obj)

        equipos = datos.get("equipos", [])

        # ← Obtener la dirección del cliente desde BD
        direccion_cliente = self._get_direccion_cliente(datos.get("id_cliente"))

        # ── LOTE MIXTO MULTI-DOCUMENTO (API combinado o BatchPdfGenerator) ────
        if es_mixto_pdf:
            from services.api_client import api_client
            lote_id_eff = self.id_lote_actual or datos.get("id_lote")
            is_calca_mix = (self._modalidad == "FISICO")
            if api_client.should_use_api() and lote_id_eff:
                try:
                    resp_mix = api_client.descargar_pdf_lote_combinado(lote_id_eff, calca=is_calca_mix, timeout=(15.0, 90.0))
                    if int(getattr(resp_mix, "status_code", 0) or 0) == 200 and getattr(resp_mix, "content", b""):
                        with open(pdf_path, "wb") as fh:
                            fh.write(resp_mix.content)
                        logger.info("PDF Lote Mixto descargado desde API: %s (%d folios)", pdf_path, len(folios))
                        return pdf_path
                except Exception as exc_mix_api:
                    logger.warning("Descarga API Lote Mixto fallback local: %s", exc_mix_api)

            from services.batch_pdf_generator import BatchPdfGenerator
            suc_dir_mix = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            ordenes_pdf: list[dict] = []
            res_ords = list((getattr(self, "_ultimo_resultado_lote_mixto", None) or {}).get("ordenes") or [])
            if res_ords:
                for i_o, r_o in enumerate(res_ords):
                    fol_o = str(r_o.get("folio_os") or r_o.get("folio") or "").strip()
                    pref_o, _, _, _ = extraer_prefijo_folio(fol_o)
                    t_o = str(r_o.get("tipo_documento") or pref_o or "OS").upper()
                    merged_o = {
                        **datos,
                        **r_o,
                        "folio_os": fol_o,
                        "folio_rma": fol_o,
                        "folio_re": fol_o,
                        "tipo_documento": t_o,
                        "direccion": suc_dir_mix,
                        "sucursal_direccion": suc_dir_mix,
                        "sucursal": suc_dir_mix,
                    }
                    ordenes_pdf.append(merged_o)
            else:
                for i_f, fol_f in enumerate(folios):
                    pref_f, _, _, _ = extraer_prefijo_folio(fol_f)
                    eq_f = copy.deepcopy(equipos[i_f]) if (equipos and i_f < len(equipos)) else (copy.deepcopy(equipos[0]) if equipos else {})
                    ordenes_pdf.append({
                        **datos,
                        **eq_f,
                        "folio_os": fol_f,
                        "folio_rma": fol_f,
                        "folio_re": fol_f,
                        "tipo_documento": pref_f or "OS",
                        "orden_en_lote": i_f + 1,
                        "direccion": suc_dir_mix,
                        "sucursal_direccion": suc_dir_mix,
                        "sucursal": suc_dir_mix,
                    })
            BatchPdfGenerator().generate_lote_mixto(ordenes_pdf, output_path=pdf_path, calca=is_calca_mix)
            logger.info("PDF Lote Mixto generado localmente: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        tipo_doc = datos.get("tipo_doc", "OS")

        # ── OSOI: Formato de Revisión de Indicador(es) ──────────────────────
        if tipo_doc == "OSOI":
            from services.osoi_pdf_generator import osoi_pdf_generator as _osoi_gen
            import shutil as _shutil_osoi
            suc_dir_osoi = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_osoi = []
            is_calca_osoi = (self._modalidad == "FISICO")
            for i, folio in enumerate(folios):
                eq_d = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else {}
                osoi_data = {
                    **datos,
                    "folio_os": folio,
                    "folio": folio,
                    "cliente": datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "cliente_destino": datos.get("cliente_destino") or datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "sucursal_nombre": datos.get("sucursal_nombre") or suc_dir_osoi,
                    "ubicacion": datos.get("cliente_destino") or datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "tecnico_nombre": datos.get("tecnico_nombre", ""),
                    "fecha": datos.get("fecha"),
                    "observaciones_generales": datos.get("observaciones_generales") or datos.get("observaciones_tecnico") or "",
                    "es_entrenamiento": bool(datos.get("es_entrenamiento")),
                    **eq_d,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _osoi_gen.generate(osoi_data, output_path=tmp, calca=is_calca_osoi, digital=False if is_calca_osoi else None, force=True)
                tmp_paths_osoi.append(tmp)
            if len(tmp_paths_osoi) == 1:
                _shutil_osoi.move(tmp_paths_osoi[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_osoi:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil_osoi.copy(tmp_paths_osoi[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_osoi:
                        try: _os.remove(tmp)
                        except Exception: pass
            logger.info("PDF OSOI lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── OSOCS: Formato de Revisión de Caja Sumadora(s) ───────────────────
        if tipo_doc == "OSOCS":
            from services.osocs_pdf_generator import osocs_pdf_generator as _osocs_gen
            import shutil as _shutil_osocs
            suc_dir_osocs = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_osocs = []
            is_calca_osocs = (self._modalidad == "FISICO")
            for i, folio in enumerate(folios):
                eq_d = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else {}
                osocs_data = {
                    **datos,
                    "folio_os": folio,
                    "folio": folio,
                    "cliente": datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "cliente_destino": datos.get("cliente_destino") or datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "sucursal_nombre": datos.get("sucursal_nombre") or suc_dir_osocs,
                    "ubicacion": datos.get("cliente_destino") or datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA",
                    "tecnico_nombre": datos.get("tecnico_nombre", ""),
                    "fecha": datos.get("fecha"),
                    "observaciones_generales": datos.get("observaciones_generales") or datos.get("observaciones_tecnico") or "",
                    "es_entrenamiento": bool(datos.get("es_entrenamiento")),
                    **eq_d,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _osocs_gen.generate(osocs_data, output_path=tmp, calca=is_calca_osocs, digital=False if is_calca_osocs else None, force=True)
                tmp_paths_osocs.append(tmp)
            if len(tmp_paths_osocs) == 1:
                _shutil_osocs.move(tmp_paths_osocs[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_osocs:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil_osocs.copy(tmp_paths_osocs[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_osocs:
                        try: _os.remove(tmp)
                        except Exception: pass
            logger.info("PDF OSOCS lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── OSOCC: Formato de Diagnóstico y Revisión de Celda de Carga ────────
        if tipo_doc == "OSOCC":
            from services.os_pdf_generator import osocc_pdf_generator as _osocc_gen
            import shutil as _shutil_osocc
            sucursal_dir_osocc = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_osocc = []
            is_calca_osocc = (self._modalidad == "FISICO")
            for i, folio in enumerate(folios):
                equipo_data = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else (copy.deepcopy(equipos[0]) if equipos else {})
                osocc_data = {
                    **datos,
                    "folio_os":           folio,
                    "folio":              folio,
                    "cliente":            datos.get("cliente") or "Stock / Taller Básculas PESA",
                    "cliente_destino":    datos.get("cliente_destino") or datos.get("cliente") or "Stock / Taller Básculas PESA",
                    "planta":             equipo_data.get("ubicacion") or datos.get("sucursal_nombre") or sucursal_dir_osocc or "Stock / Taller Básculas PESA",
                    "ubicacion":          equipo_data.get("ubicacion") or datos.get("cliente") or "Stock / Taller Básculas PESA",
                    "direccion":          sucursal_dir_osocc,
                    "sucursal_direccion": sucursal_dir_osocc,
                    "tecnico_nombre":     datos.get("tecnico_nombre", ""),
                    "fecha":              datos.get("fecha"),
                    "observaciones":      datos.get("observaciones_tecnico", ""),
                    "destino_celda":      datos.get("destino_celda") or ("STOCK" if self._es_osocc_stock() else "CLIENTE"),
                    "cantidad_celdas":    datos.get("cantidad_celdas", 1),
                    "celdas":             copy.deepcopy(datos.get("celdas")) if datos.get("celdas") else None,
                    "es_entrenamiento":   bool(datos.get("es_entrenamiento")),
                    **equipo_data,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _osocc_gen.generate(osocc_data, output_path=tmp, calca=is_calca_osocc, force=True)
                tmp_paths_osocc.append(tmp)
            if len(tmp_paths_osocc) == 1:
                _shutil_osocc.move(tmp_paths_osocc[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_osocc:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil_osocc.copy(tmp_paths_osocc[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_osocc:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF OSOCC lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── OSOB: Formato de Inspección y Revisión de Básculas ────────────────
        if tipo_doc == "OSOB":
            from services.os_pdf_generator import osob_pdf_generator as _osob_gen
            import shutil as _shutil_osob
            sucursal_dir_osob = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_osob = []
            is_calca_osob = (self._modalidad == "FISICO")
            for i, folio in enumerate(folios):
                equipo_data = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else (copy.deepcopy(equipos[0]) if equipos else {})
                osob_data = {
                    **datos,
                    "folio_os":           folio,
                    "folio":              folio,
                    "cliente":            datos.get("cliente", "—"),
                    "planta":             equipo_data.get("ubicacion") or datos.get("sucursal_nombre") or sucursal_dir_osob,
                    "ubicacion":          equipo_data.get("ubicacion") or datos.get("sucursal_nombre") or sucursal_dir_osob,
                    "direccion":          sucursal_dir_osob,
                    "sucursal_direccion": sucursal_dir_osob,
                    "tecnico_nombre":     datos.get("tecnico_nombre", ""),
                    "fecha":              datos.get("fecha"),
                    "observaciones":      datos.get("observaciones_tecnico", ""),
                    **equipo_data,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _osob_gen.generate(osob_data, output_path=tmp, calca=is_calca_osob, force=True, digital=(self._modalidad == "DIGITAL"))
                tmp_paths_osob.append(tmp)
            if len(tmp_paths_osob) == 1:
                _shutil_osob.move(tmp_paths_osob[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_osob:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil_osob.copy(tmp_paths_osob[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_osob:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF OSOB lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── RE: Ficha Técnica Diagnóstica (RePdfGenerator) ────────────────────
        if tipo_doc == "RE":
            from services.re_pdf_generator import re_pdf_generator as _re_gen
            import pathlib, shutil
            # Obtener dirección de sucursal (preferida) o cliente (fallback)
            sucursal_dir_re = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths = []
            for i, folio in enumerate(folios):
                equipo_data = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else (copy.deepcopy(equipos[0]) if equipos else {})
                re_data = {
                    **datos,
                    "folio_re":            folio,
                    "folio_os":            folio,
                    "cliente":             datos.get("cliente", "—"),
                    "direccion":           sucursal_dir_re,
                    "sucursal_direccion":  sucursal_dir_re,
                    "direccion_planta":    sucursal_dir_re,
                    "cliente_direccion":   sucursal_dir_re,
                    "sucursal":            sucursal_dir_re,
                    "tecnico_nombre":      datos.get("tecnico_nombre", ""),
                    **equipo_data,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _re_gen.generate(re_data, output_path=tmp)
                tmp_paths.append(tmp)
            if len(tmp_paths) == 1:
                shutil.move(tmp_paths[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    shutil.copy(tmp_paths[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF RE generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── RMA: Remision de Material (lote calca) ────────────────────────────
        if tipo_doc == "RMA":
            from services.rma_pdf_generator import rma_pdf_generator as _rma_gen
            import shutil as _shutil
            # Obtener dirección de sucursal (preferida) o cliente (fallback)
            sucursal_dir_rma = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_rma = []
            is_calca_rma  = self._modalidad == "FISICO"
            from services.rma_utils import normalizar_datos_rma as _norm_rma_lote
            _rma_norm_l = _norm_rma_lote({
                "partidas": datos.get("partidas") or datos.get("items") or [],
                "observaciones": datos.get("observaciones") or datos.get("observaciones_tecnico") or "",
            })
            for i, folio in enumerate(folios):
                rma_data = {
                    **datos,
                    "folio_os":            folio,
                    "folio":               folio,
                    "folio_rma":           folio,
                    "cliente":             datos.get("cliente", "—"),
                    "direccion":           sucursal_dir_rma,
                    "sucursal_direccion":  sucursal_dir_rma,
                    "direccion_planta":    sucursal_dir_rma,
                    "cliente_direccion":   sucursal_dir_rma,
                    "sucursal":            sucursal_dir_rma,
                    "tecnico_nombre":      datos.get("tecnico_nombre", ""),
                    "items":               _rma_norm_l.get("items", []),
                    "partidas":            _rma_norm_l.get("partidas", []),
                    "refacciones":         _rma_norm_l.get("refacciones", []),
                    "observaciones":       _rma_norm_l.get("observaciones", ""),
                    "fecha":               datos.get("fecha"),
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                _rma_gen.generate(rma_data=rma_data, output_path=tmp, calca=is_calca_rma, force=True)
                tmp_paths_rma.append(tmp)
            if len(tmp_paths_rma) == 1:
                _shutil.move(tmp_paths_rma[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_rma:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil.copy(tmp_paths_rma[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_rma:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF RMA lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── LP: Levantamiento de Proyecto (lote) ──────────────────────────────────
        # NUNCA lleva página duplicada calca, se genera una sola vez.
        if tipo_doc == "LP":
            from services.lp_pdf_generator import LPPdfGenerator
            import pathlib, shutil
            # Obtener dirección de sucursal (preferida) o cliente (fallback)
            sucursal_dir_lp = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths = []
            for i, folio in enumerate(folios):
                equipo_data = copy.deepcopy(equipos[i]) if (equipos and i < len(equipos)) else (copy.deepcopy(equipos[0]) if equipos else {})
                lp_data = {
                    **datos,
                    "folio_os":              folio,
                    "cliente":               datos.get("cliente", "—"),
                    "direccion":             sucursal_dir_lp,
                    "sucursal_direccion":    sucursal_dir_lp,
                    "direccion_planta":      sucursal_dir_lp,
                    "cliente_direccion":     sucursal_dir_lp,
                    "sucursal":              sucursal_dir_lp,
                    "fecha":                 datos.get("fecha"),
                    "id_tipo_servicio":      datos.get("id_tipo_servicio"),
                    "tipo_servicio_nombre":  datos.get("tipo_servicio_nombre", ""),
                    "observaciones":         datos.get("observaciones_tecnico", ""),
                    **equipo_data,
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                gen = LPPdfGenerator()
                gen.generate(lp_data, output_path=tmp, force=True)
                tmp_paths.append(tmp)
            if len(tmp_paths) == 1:
                shutil.move(tmp_paths[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    shutil.copy(tmp_paths[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF LP lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── LV: Levantamiento Metrológico y Logística de Pesas ────────────────
        if tipo_doc == "LV":
            from services.lv_pdf_generator import LvPdfGenerator
            import shutil as _shutil_lv
            # Obtener dirección de sucursal (preferida) o cliente (fallback)
            sucursal_dir_lv = self._get_direccion_sucursal(datos.get("sucursal_id")) or direccion_cliente
            tmp_paths_lv = []
            for folio in folios:
                lv_data = {
                    **datos,
                    "folio_os":             folio,
                    "cliente":              datos.get("cliente", "—"),
                    "direccion":            sucursal_dir_lv,
                    "sucursal_direccion":   sucursal_dir_lv,
                    "direccion_planta":     sucursal_dir_lv,
                    "cliente_direccion":    sucursal_dir_lv,
                    "sucursal":             sucursal_dir_lv,
                    "tecnico_nombre":       datos.get("tecnico_nombre", ""),
                    "fecha":                datos.get("fecha"),
                    "levantamiento_metrologico": {
                        "basculas":              datos.get("lv_basculas", []),
                        "pesas_descripcion":     datos.get("lv_pesas", ""),
                        "acomodo_maniobra":      datos.get("lv_maniobra", ""),
                        "observaciones_generales": datos.get("observaciones_tecnico", ""),
                    },
                }
                tmp = str(output_dir / f"{folio}_tmp.pdf")
                gen = LvPdfGenerator()
                gen.generate(lv_data, output_path=tmp, force=True)
                tmp_paths_lv.append(tmp)
            if len(tmp_paths_lv) == 1:
                _shutil_lv.move(tmp_paths_lv[0], pdf_path)
            else:
                try:
                    from pypdf import PdfWriter, PdfReader
                    writer = PdfWriter()
                    for tmp in tmp_paths_lv:
                        for page in PdfReader(tmp).pages:
                            writer.add_page(page)
                    with open(pdf_path, "wb") as fh:
                        writer.write(fh)
                except ImportError:
                    _shutil_lv.copy(tmp_paths_lv[0], pdf_path)
                finally:
                    import os as _os
                    for tmp in tmp_paths_lv:
                        try: _os.remove(tmp)
                        except: pass
            logger.info("PDF LV lote generado: %s (%d folios)", pdf_path, len(folios))
            return pdf_path

        # ── OS: plantilla calca estandar ──────────────────────────────────────────────
        from services.os_pdf_generator import OsPdfGenerator
        gen = OsPdfGenerator()

        try:
            from reportlab.lib.pagesizes import letter
            from reportlab.pdfgen import canvas as rl_canvas_mod
        except ImportError:
            raise RuntimeError("ReportLab no instalado. Ejecutar: pip install reportlab")

        c = rl_canvas_mod.Canvas(pdf_path, pagesize=letter)

        # Obtener la dirección de la sucursal (más precisa que la del cliente)
        sucursal_dir = self._get_direccion_sucursal(datos.get("sucursal_id"))
        tipo_inst    = datos.get("tipo_instrumento") or datos.get("tipo_instrumento_nombre") or ""
        puntos_apoyo = datos.get("puntos_apoyo") or ""

        for i, folio in enumerate(folios):
            # Cada folio usa su propio diccionario independiente equipos[i]
            if equipos:
                equipo_data = copy.deepcopy(equipos[i]) if i < len(equipos) else copy.deepcopy(equipos[0])
            else:
                equipo_data = {}

            os_data = {
                # equipo_data primero — los campos explicitos lo sobreescriben
                "folio_os":              folio,
                "cliente":               datos.get("cliente", "—"),
                "direccion":             sucursal_dir or direccion_cliente,
                "sucursal_direccion":    sucursal_dir or direccion_cliente,
                "direccion_cliente":     direccion_cliente,
                # Inyectar nombre de sucursal para que aparezca en la fila DIRECCIÓN
                "sucursal_nombre":       datos.get("sucursal_nombre", ""),
                "fecha":                 datos.get("fecha"),
                "id_tipo_servicio":      datos.get("id_tipo_servicio"),
                "tipo_servicio_nombre":  datos.get("tipo_servicio_nombre", ""),
                "observaciones":         datos.get("observaciones_tecnico", ""),
                "aplica_excentricidad":  datos.get("aplica_excentricidad", True),
                "filas_excentricidad":   datos.get("filas_excentricidad", 5),
                "filas_exactitud":       datos.get("filas_exactitud", 5),
                "tipo_instrumento":      tipo_inst,
                "puntos_apoyo":          puntos_apoyo,
                # ── MODALIDAD: crítico para suprimir diagonales en físico ──────────
                "modalidad":             datos.get("modalidad", "FISICO"),
                # Campos de Calibracion (Inicial J/I/A + CCA) - TODAS las variantes de clave
                "inicial_calibrador":       datos.get("inicial_calibrador", ""),
                "tipo_calibracion_inicial": datos.get("tipo_calibracion_inicial", ""),
                "inicial":                  datos.get("inicial_calibrador", ""),
                "cca":                     datos.get("numero_cca", ""),
                "holograma_anterior":      datos.get("holograma_anterior", ""),
                "holograma_actualizado":   datos.get("holograma_actualizado", ""),
                # Geometria
                "geometria_plataforma":    datos.get("geometria_plataforma"),
                "num_secciones":           datos.get("num_secciones"),
                "tipo_no_aplica_exc":      datos.get("tipo_no_aplica_exc"),
                "excentricidad_icono":     (equipo_data or {}).get("excentricidad_icono") or datos.get("excentricidad_icono") or "",
                "excentricidad_otro_especificacion": (equipo_data or {}).get("excentricidad_otro_especificacion") or datos.get("excentricidad_otro_especificacion") or "",
                **(equipo_data or {}),
            }
            # ── Alias de claves: el PDF generator busca ambas variantes ─────────
            _eq_alias = equipo_data or {}
            # N/S: tarjeta exporta 'ns'; PDF también acepta 'serie'
            if not os_data.get('serie'):
                os_data['serie'] = _eq_alias.get('ns') or _eq_alias.get('equipo_ns') or ''
            # ID: tarjeta exporta 'id_equipo'; PDF también busca 'equipo_id'
            if not os_data.get('equipo_id'):
                os_data['equipo_id'] = _eq_alias.get('id_equipo') or ''
            # Capacidad alias
            if not os_data.get('capacidad_max'):
                os_data['capacidad_max'] = _eq_alias.get('alcance_max') or ''
            # División alias
            if not os_data.get('division_min'):
                os_data['division_min'] = _eq_alias.get('div_minima') or ''
            # Post-normalizacion de campos criticos per-equipo
            _ini = (equipo_data or {}).get('inicial_calibrador') or (equipo_data or {}).get('inicial') or datos.get('inicial_calibrador', '')
            _cca = (equipo_data or {}).get('numero_cca') or (equipo_data or {}).get('cca') or datos.get('numero_cca', '')
            _dve_num = (equipo_data or {}).get('numero_dve') or (equipo_data or {}).get('folio_dve') or datos.get('numero_dve', '')
            os_data['inicial_calibrador']       = _ini
            os_data['tipo_calibracion_inicial'] = _ini
            os_data['inicial']                  = _ini
            os_data['numero_cca']               = _cca
            os_data['cca']                      = _cca
            os_data['numero_dve']               = _dve_num
            os_data['folio_dve']                = _dve_num
            # Post-normalizacion de hologramas: el valor per-equipo tiene prioridad sobre el de lote
            _holo_ant = (equipo_data or {}).get('holograma_anterior', '') or datos.get('holograma_anterior', '')
            _holo_act = (equipo_data or {}).get('holograma_actualizado', '') or datos.get('holograma_actualizado', '')
            os_data['holograma_anterior']   = _holo_ant
            os_data['holograma_actualizado'] = _holo_act
            if not (equipo_data or {}).get('tipo_instrumento'):
                os_data['tipo_instrumento'] = tipo_inst
            # ── Post-normalización: campos de Tanque / Enlaces de Sustitución ──
            _eq = equipo_data or {}
            if _eq.get('es_enlace_sustitucion'):
                _n_enl = int(_eq.get('num_enlaces_sustitucion') or _eq.get('num_enlaces') or 8)
                os_data['es_enlace_sustitucion']   = True
                os_data['es_sustitucion']          = True
                os_data['num_enlaces_sustitucion'] = _n_enl
                os_data['num_enlaces']             = _n_enl   # alias para el generador
                os_data['aplica_excentricidad']    = False
                os_data['tipo_no_aplica_exc']      = 'tanque'
            # ── Post-normalización: Puntos de Exactitud por instrumento ──────────
            # El valor de equipo_data (per-instrument) tiene prioridad sobre datos (global).
            _pts_equipo = (_eq.get('filas_exactitud') or _eq.get('puntos_exactitud'))
            if _pts_equipo is not None:
                os_data['filas_exactitud'] = int(_pts_equipo)
                os_data['puntos_exactitud'] = int(_pts_equipo)
            logger.debug('[LOTE] folio=%s ini=%r cca=%r geo=%r aplica=%r tipo_no=%r tipo=%r enlaces=%r N=%r',
                folio, _ini, _cca, os_data.get('geometria_plataforma'),
                os_data.get('aplica_excentricidad'), os_data.get('tipo_no_aplica_exc'),
                os_data.get('tipo_instrumento'),
                os_data.get('es_enlace_sustitucion'), os_data.get('num_enlaces_sustitucion'))

            gen._draw_page(c, os_data, [], [], [], datos.get("tecnico_nombre"))
            c.showPage()
            gen._draw_page(c, os_data, [], [], [], datos.get("tecnico_nombre"))
            c.showPage()

        c.save()
        logger.info("PDF lote calca generado: %s (%d folios, %d páginas)",
                    pdf_path, len(folios), len(folios) * 2)
        return pdf_path

    def _generar_pdf_real(self, folio: str, datos: dict,
                           equipo_data: dict = None) -> str:
        """
        Genera el PDF de un solo folio (sin calca).
        Retorna la ruta del PDF generado.
        Funciona tanto en modo conectado a BD como en modo demo.
        """
        import pathlib

        output_dir = pathlib.Path(r"C:\PesaServidorCentral\PDF_OS")
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except (PermissionError, OSError):
            output_dir = pathlib.Path.home() / "PesaServidorLocal" / "PDF_OS"
            output_dir.mkdir(parents=True, exist_ok=True)

        pdf_path_obj = output_dir / f"{folio}.pdf"
        counter = 1
        while pdf_path_obj.exists():
            try:
                with open(pdf_path_obj, "a"):
                    pass
                break
            except (PermissionError, OSError):
                pdf_path_obj = output_dir / f"{folio}_{counter}.pdf"
                counter += 1
        pdf_path = str(pdf_path_obj)

        # Obtener direccion del cliente (fallback) y de la sucursal (preferida)
        direccion_cliente = self._get_direccion_cliente(datos.get("id_cliente"))
        sucursal_dir = self._get_direccion_sucursal(datos.get("sucursal_id"))
        tipo_inst    = datos.get("tipo_instrumento") or datos.get("tipo_instrumento_nombre") or ""
        puntos_apoyo = datos.get("puntos_apoyo") or ""

        os_data = {
            "folio_os":              folio,
            "cliente":               datos.get("cliente", "—"),
            "direccion":             sucursal_dir or direccion_cliente,
            "sucursal_direccion":    sucursal_dir or direccion_cliente,
            "direccion_cliente":     direccion_cliente,
            "fecha":                 datos.get("fecha"),
            "id_tipo_servicio":      datos.get("id_tipo_servicio"),
            "tipo_servicio_nombre":  datos.get("tipo_servicio_nombre", ""),
            "observaciones":         datos.get("observaciones_tecnico", ""),
            "aplica_excentricidad":  datos.get("aplica_excentricidad", True),
            "filas_excentricidad":   datos.get("filas_excentricidad", 5),
            "filas_exactitud":       datos.get("filas_exactitud", 5),
            "tipo_instrumento":      tipo_inst,
            "puntos_apoyo":          puntos_apoyo,
            # Calibracion: TODAS las variantes de clave
            "inicial_calibrador":       datos.get("inicial_calibrador", ""),
            "tipo_calibracion_inicial": datos.get("tipo_calibracion_inicial", ""),
            "inicial":                  datos.get("inicial_calibrador", ""),
            "cca":                     datos.get("numero_cca", ""),
            "holograma_anterior":      datos.get("holograma_anterior", ""),
            "holograma_actualizado":   datos.get("holograma_actualizado", ""),
            # Geometria / Excentricidad
            "geometria_plataforma":    datos.get("geometria_plataforma"),
            "num_secciones":           datos.get("num_secciones"),
            "tipo_no_aplica_exc":      datos.get("tipo_no_aplica_exc"),
            "excentricidad_icono":     (equipo_data or {}).get("excentricidad_icono") or datos.get("excentricidad_icono") or "",
            "excentricidad_otro_especificacion": (equipo_data or {}).get("excentricidad_otro_especificacion") or datos.get("excentricidad_otro_especificacion") or "",
            **(equipo_data or {}),
        }
        # DEBUG: confirmar que los campos de calibracion llegan al PDF
        print(
            f"[DEBUG PDF] folio={folio} "
            f"inicial={os_data.get('inicial_calibrador')!r} "
            f"cca={os_data.get('numero_cca')!r} "
            f"geo={os_data.get('geometria_plataforma')!r} "
            f"no_aplica={os_data.get('tipo_no_aplica_exc')!r}"
        )

        # ── Post-normalización: enlaces de sustitución ────────────────────────
        # Si el instrumento es Tanque con sustitución, asegurar consistencia
        # de claves entre lo que viene de equipo_data y lo que espera el generador.
        if os_data.get('es_enlace_sustitucion') or os_data.get('es_sustitucion'):
            _n_enl = int(
                os_data.get('num_enlaces_sustitucion')
                or os_data.get('num_enlaces')
                or 8
            )
            os_data['es_enlace_sustitucion']   = True
            os_data['es_sustitucion']          = True
            os_data['num_enlaces_sustitucion'] = _n_enl
            os_data['num_enlaces']             = _n_enl
            os_data['aplica_excentricidad']    = False
            os_data['tipo_no_aplica_exc']      = os_data.get('tipo_no_aplica_exc') or 'tanque'

        # ── OSOI: Revisión de Indicador(es) (individual) ──────────────────────
        if datos.get("tipo_doc") == "OSOI":
            from services.osoi_pdf_generator import osoi_pdf_generator as _osoi_gen
            is_calca = (self._modalidad == "FISICO")
            os_data["cliente"] = datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA"
            _osoi_gen.generate(os_data, output_path=pdf_path, calca=is_calca, digital=False if is_calca else None, force=True)
            logger.info("PDF OSOI individual generado: %s", pdf_path)
            return pdf_path

        # ── OSOCS: Revisión de Caja Sumadora(s) (individual) ─────────────────
        if datos.get("tipo_doc") == "OSOCS":
            from services.osocs_pdf_generator import osocs_pdf_generator as _osocs_gen
            is_calca = (self._modalidad == "FISICO")
            os_data["cliente"] = datos.get("cliente") or "Stock / Laboratorio Interno Básculas PESA"
            _osocs_gen.generate(os_data, output_path=pdf_path, calca=is_calca, digital=False if is_calca else None, force=True)
            logger.info("PDF OSOCS individual generado: %s", pdf_path)
            return pdf_path

        # ── OSOCC: Formato de Diagnóstico y Revisión de Celda de Carga (individual) ──
        if datos.get("tipo_doc") == "OSOCC":
            from services.os_pdf_generator import osocc_pdf_generator as _osocc_gen
            is_calca = (self._modalidad == "FISICO")
            os_data["cliente"] = datos.get("cliente") or "Stock / Taller Básculas PESA"
            os_data["destino_celda"] = datos.get("destino_celda") or ("STOCK" if self._es_osocc_stock() else "CLIENTE")
            _osocc_gen.generate(os_data, output_path=pdf_path, calca=is_calca, force=True)
            logger.info("PDF OSOCC individual generado: %s", pdf_path)
            return pdf_path

        # ── OSOB: Formato de Inspección y Revisión de Básculas (individual) ───────
        if datos.get("tipo_doc") == "OSOB":
            from services.os_pdf_generator import osob_pdf_generator as _osob_gen
            is_calca = (self._modalidad == "FISICO")
            os_data["planta"] = os_data.get("ubicacion") or datos.get("sucursal_nombre") or sucursal_dir or direccion_cliente
            _osob_gen.generate(os_data, output_path=pdf_path, calca=is_calca, force=True, digital=(self._modalidad == "DIGITAL"))
            logger.info("PDF OSOB individual generado: %s", pdf_path)
            return pdf_path

        # ── RMA: Remision de Material (folio individual) ──────────────────────────
        if datos.get("tipo_doc") == "RMA":
            from services.rma_pdf_generator import rma_pdf_generator as _rma_gen
            from services.rma_utils import normalizar_datos_rma as _norm_rma_ind
            is_calca = self._modalidad == "FISICO"
            rma_dir = sucursal_dir or direccion_cliente
            _rma_norm_i = _norm_rma_ind({
                "partidas": datos.get("partidas") or datos.get("items") or [],
                "observaciones": datos.get("observaciones") or datos.get("observaciones_tecnico") or "",
            })
            rma_data = {
                **datos,
                "folio_os":            folio,
                "folio":               folio,
                "folio_rma":           folio,
                "cliente":             datos.get("cliente", "—"),
                "direccion":           rma_dir,
                "sucursal_direccion":  rma_dir,
                "direccion_planta":    rma_dir,
                "cliente_direccion":   rma_dir,
                "sucursal":            rma_dir,
                "tecnico_nombre":      datos.get("tecnico_nombre", ""),
                "items":               _rma_norm_i.get("items", []),
                "partidas":            _rma_norm_i.get("partidas", []),
                "refacciones":         _rma_norm_i.get("refacciones", []),
                "observaciones":       _rma_norm_i.get("observaciones", ""),
                "fecha":               datos.get("fecha"),
            }
            _rma_gen.generate(rma_data=rma_data, output_path=pdf_path, calca=is_calca, force=True)
            logger.info("PDF RMA individual generado: %s", pdf_path)
            return pdf_path

        # ── RE: Revisión de Báscula ───────────────────────────────────────────────
        elif datos.get("tipo_doc") == "RE":
            from services.re_pdf_generator import RePdfGenerator
            gen = RePdfGenerator()
            gen.generate_re_pdf(
                re_data     = os_data,
                output_path = pdf_path,
                tecnico_nombre = datos.get("tecnico_nombre"),
            )
            logger.info("PDF RE generado: %s", pdf_path)
            return pdf_path
            
        # ── LP: Levantamiento de Proyecto ─────────────────────────────────────────
        elif datos.get("tipo_doc") == "LP":
            from services.lp_pdf_generator import LPPdfGenerator
            gen = LPPdfGenerator()
            lp_dir = sucursal_dir or direccion_cliente
            os_data["direccion"]          = lp_dir
            os_data["sucursal_direccion"] = lp_dir
            os_data["direccion_planta"]   = lp_dir
            os_data["cliente_direccion"]  = lp_dir
            os_data["sucursal"]           = lp_dir
            gen.generate(
                os_data     = os_data,
                output_path = pdf_path,
                force       = True
            )
            logger.info("PDF LP generado: %s", pdf_path)
            return pdf_path

        # ── OS: Orden de Servicio (Por Defecto) ───────────────────────────────────
        else:
            from services.os_pdf_generator import OsPdfGenerator
            gen = OsPdfGenerator()
            gen.generate_os_pdf(
                os_data     = os_data,
                output_path = pdf_path,
                tecnico_nombre = datos.get("tecnico_nombre"),
            )
            logger.info("PDF OS generado: %s", pdf_path)
            return pdf_path
        logger.info("PDF generado: %s", pdf_path)
        return pdf_path

    def seleccionar_tipo_documento(self, tipo: str) -> None:
        """
        Selecciona visualmente la tarjeta requerida y despliega sus campos dinámicos.
        Se activa el paso 1 si no está activo, y se selecciona la tarjeta del paso 2.
        """
        # Asegurar que el modal esté activado en Digital por defecto si no hay ninguno
        if not any([
            self._card_digital.isChecked(),
            self._card_fisico.isChecked(),
            self._card_hibrido.isChecked(),
        ]):
            self._card_digital.setChecked(True)
            
        # Marcar y activar el formulario correspondiente (el toggled llama a _on_tipo_doc automáticamente)
        if tipo == "OS":
            self._card_os.setChecked(True)
        elif tipo == "RMA":
            self._card_rma.setChecked(True)
        elif tipo == "RE":
            self._card_re.setChecked(True)
        elif tipo == "LP":
            self._card_lp.setChecked(True)
        elif tipo == "LV":
            if hasattr(self, "_card_lv"):
                self._card_lv.setChecked(True)
        elif tipo == "OSOB":
            if hasattr(self, "_card_obs"):
                self._card_obs.setChecked(True)
            if hasattr(self, "_frame_obs_subgrupo"):
                self._frame_obs_subgrupo.setVisible(True)
            if hasattr(self, "_card_osob"):
                self._card_osob.setChecked(True)
        elif tipo == "OSOCC":
            if hasattr(self, "_card_obs"):
                self._card_obs.setChecked(True)
            if hasattr(self, "_frame_obs_subgrupo"):
                self._frame_obs_subgrupo.setVisible(True)
            if hasattr(self, "_card_osocc"):
                self._card_osocc.setChecked(True)
        elif tipo == "OSOI":
            if hasattr(self, "_card_obs"):
                self._card_obs.setChecked(True)
            if hasattr(self, "_frame_obs_subgrupo"):
                self._frame_obs_subgrupo.setVisible(True)
            if hasattr(self, "_card_osoi"):
                self._card_osoi.setChecked(True)
        elif tipo == "OSOCS":
            if hasattr(self, "_card_obs"):
                self._card_obs.setChecked(True)
            if hasattr(self, "_frame_obs_subgrupo"):
                self._frame_obs_subgrupo.setVisible(True)
            if hasattr(self, "_card_osocs"):
                self._card_osocs.setChecked(True)
        elif tipo == "OBS":
            if hasattr(self, "_card_obs"):
                self._card_obs.setChecked(True)

    def _abrir_pdf_preview(self, pdf_path: str) -> None:
        """
        Abre el PDF con el visor predeterminado del sistema.
        Windows: os.startfile().
        Linux/macOS: subprocess.run(['xdg-open' / 'open', ...])
        """
        import os, sys, subprocess, pathlib

        path = pathlib.Path(pdf_path)
        if not path.exists():
            QMessageBox.warning(self, "PDF no encontrado",
                                f"No se encontró el archivo:\n{pdf_path}")
            return

        try:
            if sys.platform == "win32":
                os.startfile(str(path))          # Abre con el visor PDF de Windows
            elif sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=True)
            else:
                subprocess.run(["xdg-open", str(path)], check=True)
            logger.info("PDF abierto: %s", path)
        except Exception as exc:
            logger.error("Error al abrir PDF: %s", exc)
            QMessageBox.warning(
                self, "No se pudo abrir el PDF",
                f"El PDF fue generado pero no se pudo abrir automáticamente:\n"
                f"{path}\n\nError: {exc}"
            )

    # ══════════════════════════════════════════════════════════════════════════
    # HELPERS
    # ══════════════════════════════════════════════════════════════════════════
    def _enable_card(self, card: QFrame) -> None:
        card.setEnabled(True)
        card.setProperty("card", True)
        repolish_widget(card)

    def _set_loading(self, loading: bool) -> None:
        self._progress.setVisible(loading)
        self.btn_ejecutar.setEnabled(not loading)

    def actualizar_consecutivo(self) -> str:
        """Recalcula y actualiza en pantalla el Folio Inicial (Consecutivo) consultando el siguiente disponible en BD."""
        tipo_doc = getattr(self, "_tipo_doc", "") or "OS"
        nuevo_folio = self._obtener_siguiente_folio(tipo_doc)
        if hasattr(self, "input_folio_inicial"):
            self.input_folio_inicial.blockSignals(True)
            self.input_folio_inicial.clear()
            self.input_folio_inicial.setText(str(nuevo_folio))
            self.input_folio_inicial.setEnabled(True)
            self.input_folio_inicial.setReadOnly(False)
            self.input_folio_inicial.blockSignals(False)
        self._actualizar_resumen()
        return nuevo_folio

    def reiniciar_formulario(self) -> None:
        """
        Ejecuta una limpieza profunda de todos los controles del formulario
        tras asignar/imprimir o al presionar '↺ Reiniciar':
          1. self.id_lote_actual = None
          2. Limpiar Cliente / Razón Social
          3. Limpiar Sucursal / Planta
          4. Limpiar Técnico Asignado
          5. Regresar Cantidad de Formatos a 1
          6. Limpiar Observaciones del Servicio
          7. Vaciar Partidas / Refacciones a Entregar y dejar 1 fila en blanco
          8. Resetear Instrumentos / Básculas dejando solo Instrumento 1 limpio
          9. Recalcular y actualizar en pantalla el Folio Inicial (Consecutivo)
        """
        # 1. Destruir cualquier referencia al lote anterior y resetear Modo Entrenamiento a OFF
        self.id_lote_actual = None
        self._ultimo_resultado_lote_mixto = {}
        self._mixed_folios_cache.clear()
        if hasattr(self, "_lote_mixto_counts"):
            for _mk_r in list(self._lote_mixto_counts.keys()):
                self._lote_mixto_counts[_mk_r] = 0
        for _mc_r in getattr(self, "_mixed_doc_cards", {}).values():
            _mc_r.set_count(0, emit=False)
        if hasattr(self, "_render_mixed_chips") and getattr(self, "_lote_mixto_activo", False):
            self._render_mixed_chips()
        if hasattr(self, "_chk_modo_entrenamiento"):
            self._chk_modo_entrenamiento.blockSignals(True)
            self._chk_modo_entrenamiento.setChecked(False)
            self._chk_modo_entrenamiento.blockSignals(False)
        if hasattr(self, "_banner_entrenamiento"):
            self._banner_entrenamiento.setVisible(False)

        # 2. Limpiar Cliente / Razón Social (índice 0 y texto vacío)
        if hasattr(self, "cmb_cliente"):
            self.cmb_cliente.blockSignals(True)
            if self.cmb_cliente.count() > 0:
                self.cmb_cliente.setItemText(0, "— Selecciona un cliente —")
                self.cmb_cliente.setCurrentIndex(0)
            if self.cmb_cliente.isEditable() and self.cmb_cliente.lineEdit() is not None:
                self.cmb_cliente.lineEdit().clear()
                self.cmb_cliente.lineEdit().setPlaceholderText("— Selecciona un cliente —")
            self.cmb_cliente.blockSignals(False)

        # 3. Limpiar Sucursal / Planta (vaciar ComboBox y dejarlo en blanco)
        if hasattr(self, "cmb_sucursal"):
            self.cmb_sucursal.blockSignals(True)
            self.cmb_sucursal.clear()
            self.cmb_sucursal.addItem("— Selecciona sucursal —", None)
            self.cmb_sucursal.setCurrentIndex(0)
            self.cmb_sucursal.setEnabled(False)
            self.cmb_sucursal.blockSignals(False)
        self._current_catalog = []

        # 4. Limpiar Técnico Asignado (índice 0 / sin selección)
        if hasattr(self, "cmb_tecnico"):
            self.cmb_tecnico.blockSignals(True)
            if self.cmb_tecnico.count() > 0:
                self.cmb_tecnico.setCurrentIndex(0)
            if self.cmb_tecnico.isEditable() and self.cmb_tecnico.lineEdit() is not None:
                self.cmb_tecnico.lineEdit().clear()
            self.cmb_tecnico.blockSignals(False)

        # 4b. Restaurar Vendedor Solicitante predeterminado (según usuario o Iván Colín)
        if hasattr(self, "_preseleccionar_vendedor_default"):
            self._preseleccionar_vendedor_default()

        # 5. Regresar Cantidad de Formatos a 1 y Fecha a hoy
        if hasattr(self, "spn_cantidad"):
            self.spn_cantidad.blockSignals(True)
            self.spn_cantidad.setValue(1)
            self.spn_cantidad.blockSignals(False)
        if hasattr(self, "dte_fecha"):
            self.dte_fecha.blockSignals(True)
            self.dte_fecha.setDate(QDate.currentDate())
            self.dte_fecha.blockSignals(False)
        if hasattr(self, "cmb_tipo_servicio") and self.cmb_tipo_servicio.count() > 0:
            self.cmb_tipo_servicio.blockSignals(True)
            self.cmb_tipo_servicio.setCurrentIndex(0)
            self.cmb_tipo_servicio.blockSignals(False)

        # 6. Limpiar Observaciones del Servicio
        if hasattr(self, "txt_observaciones"):
            self.txt_observaciones.clear()

        # 7. Vaciar Partidas / Refacciones a Entregar y dejar únicamente 1 fila en blanco
        if hasattr(self, "_rma_item_rows") and hasattr(self, "_rma_items_container"):
            while self._rma_item_rows:
                row_info = self._rma_item_rows.pop()
                w_row = row_info.get("widget")
                if w_row is not None:
                    self._rma_items_container.removeWidget(w_row)
                    w_row.setParent(None)
                    w_row.deleteLater()
            self._rma_add_item_row()
            if self._rma_item_rows:
                self._rma_item_rows[0]["cantidad"].setText("1")
                self._rma_item_rows[0]["parte"].clear()
                self._rma_item_rows[0]["desc"].clear()
                self._rma_item_rows[0]["serie"].clear()

        # 8. Resetear Instrumentos / Básculas: destruir todas las tarjetas y crear solo Instrumento 1 vacío
        if hasattr(self, "_equipo_cards") and hasattr(self, "_equipos_container"):
            while self._equipo_cards:
                card = self._equipo_cards.pop()
                self._equipos_container.removeWidget(card)
                card.setParent(None)
                card.deleteLater()
            self._update_equipos_section(1)

        # Resetear campos de estructura e indicador RE
        if hasattr(self, "cmb_tipo_estructura"):
            self.cmb_tipo_estructura.setCurrentIndex(0)
        if hasattr(self, "cmb_instalacion_camionera"):
            self.cmb_instalacion_camionera.setCurrentIndex(0)
        if hasattr(self, "spn_secciones_camionera"):
            self.spn_secciones_camionera.setValue(2)
        for _attr in [
            "le_ind_marca", "le_ind_modelo", "le_ind_serie", "le_ind_id",
            "le_cap_maxima", "le_div_minima",
            "le_celda_a_marca", "le_celda_a_modelo", "le_celda_a_capacidad",
            "le_celda_b_marca", "le_celda_b_modelo", "le_celda_b_capacidad",
        ]:
            if hasattr(self, _attr):
                getattr(self, _attr).clear()
        if hasattr(self, "spn_celda_a_cantidad"):
            self.spn_celda_a_cantidad.setValue(4)
        if hasattr(self, "spn_celda_b_cantidad"):
            self.spn_celda_b_cantidad.setValue(2)
        if hasattr(self, "cmb_celdas_homogeneas"):
            self.cmb_celdas_homogeneas.setCurrentIndex(0)
        if hasattr(self, "_widget_grupo_b"):
            self._widget_grupo_b.setVisible(False)

        # Resetear filas de básculas LV
        if hasattr(self, "_lv_bascula_rows") and hasattr(self, "_lv_basculas_container"):
            while self._lv_bascula_rows:
                row_lv = self._lv_bascula_rows.pop()
                w_lv = row_lv.get("widget")
                if w_lv is not None:
                    self._lv_basculas_container.removeWidget(w_lv)
                    w_lv.setParent(None)
                    w_lv.deleteLater()
            if hasattr(self, "spn_lv_basculas"):
                self.spn_lv_basculas.blockSignals(True)
                self.spn_lv_basculas.setValue(1)
                self.spn_lv_basculas.blockSignals(False)
            self._lv_add_bascula_row()
        if hasattr(self, "txt_lv_pesas"):
            self.txt_lv_pesas.clear()
        if hasattr(self, "txt_lv_maniobra"):
            self.txt_lv_maniobra.clear()

        if hasattr(self, "cmb_osocc_destino"):
            self.cmb_osocc_destino.blockSignals(True)
            self.cmb_osocc_destino.setCurrentIndex(0)
            self.cmb_osocc_destino.blockSignals(False)
        if hasattr(self, "le_osocc_cliente_destino"):
            self.le_osocc_cliente_destino.blockSignals(True)
            self.le_osocc_cliente_destino.setText("Básculas PESA - Laboratorio de Celdas")
            self.le_osocc_cliente_destino.blockSignals(False)

        if hasattr(self, "cmb_obs_equipo_origen"):
            self.cmb_obs_equipo_origen.blockSignals(True)
            self.cmb_obs_equipo_origen.setCurrentIndex(0)
            self.cmb_obs_equipo_origen.blockSignals(False)
        if hasattr(self, "le_obs_equipo_cliente_destino"):
            self.le_obs_equipo_cliente_destino.blockSignals(True)
            self.le_obs_equipo_cliente_destino.clear()
            self.le_obs_equipo_cliente_destino.blockSignals(False)
        if hasattr(self, "spn_obs_equipo_cantidad"):
            self.spn_obs_equipo_cantidad.blockSignals(True)
            self.spn_obs_equipo_cantidad.setValue(1)
            self.spn_obs_equipo_cantidad.blockSignals(False)
        for _o_attr in ("le_obs_equipo_base_marca", "le_obs_equipo_base_modelo", "le_obs_equipo_referencia"):
            if hasattr(self, _o_attr):
                getattr(self, _o_attr).clear()

        # 9. Recalcular y actualizar en pantalla el Folio Inicial (Consecutivo)
        self.actualizar_consecutivo()
        self.btn_ejecutar.setEnabled(True)
        if hasattr(self, "_outer_scroll") and self._outer_scroll is not None:
            QTimer.singleShot(0, lambda: self._outer_scroll.verticalScrollBar().setValue(0))

    def _reset(self) -> None:
        """Alias hacia reiniciar_formulario() para compatibilidad."""
        self.reiniciar_formulario()

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens

        is_compact = (profile == ResponsiveProfile.COMPACT)
        is_uw = (profile == ResponsiveProfile.ULTRAWIDE)
        tokens = get_density_tokens(profile)
        p = tokens["page_pad"]
        if hasattr(self, "_main_lay") and self._main_lay is not None:
            self._main_lay.setContentsMargins(p, max(18, p), p, 24 if is_compact else 36)
            self._main_lay.setSpacing(12 if is_compact else 18)
        if hasattr(self, "_lbl_sub") and self._lbl_sub is not None:
            self._lbl_sub.setVisible(True)
            self._lbl_sub.setWordWrap(True)
        if hasattr(self, "_inner_widget") and self._inner_widget is not None:
            self._inner_widget.setMaximumWidth(1240 if is_uw else 16777215)
        if hasattr(self, "_reflow_step3_params_grid"):
            self._reflow_step3_params_grid(is_compact)
