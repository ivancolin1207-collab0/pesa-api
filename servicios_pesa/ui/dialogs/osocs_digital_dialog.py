"""
osocs_digital_dialog.py — Ventana de Captura Digital Multi-Equipo para OSOCS
(REVISIÓN DE CAJA SUMADORA(S), 1..50 CAJAS POR FOLIO/PDF)
Servicios PESA
"""
from __future__ import annotations

import base64
import copy
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from services.observaciones_equipos_utils import (
    MAX_EQUIPOS_OBS,
    OSOCS_AISLAMIENTO_OPTS,
    OSOCS_CANAL_ESTADOS,
    OSOCS_CANALES_OPTS,
    OSOCS_DICTAMENES,
    OSOCS_ESTADOS_FISICOS,
    OSOCS_GABINETES,
    OSOCS_INSPECCION_FISICA_ITEMS,
    OSOCS_MANTENIMIENTO_TAGS,
    OSOCS_POTENCIOMETROS_OPTS,
    OSOCS_TIPO_AJUSTE_OPTS,
    crear_caja_osocs,
    normalizar_osocs_payload,
    normalizar_revision_canales,
    parse_num_canales_osocs,
    resolver_origen_texto,
)
from ui.dialogs.digital_service_dialog import DrawingCanvas
from ui.theme import repolish_widget

logger = logging.getLogger(__name__)

try:
    from database.connection import db_pool as _db_pool
except ImportError:
    _db_pool = None


def _caja_completa(caja: dict) -> bool:
    return bool(
        str(caja.get("marca") or "").strip()
        and str(caja.get("modelo") or "").strip()
        and str(caja.get("serie_id") or "").strip()
    )


class OsocsDigitalDialog(QDialog):
    """Formulario digital multi-caja para folios OSOCS- (1 a 50 cajas sumadoras en 1 folio/PDF)."""

    captura_guardada = pyqtSignal()
    servicio_completado = pyqtSignal(str)

    def __init__(
        self,
        os_id: int = 0,
        folio: str = "",
        orden_data: Optional[dict] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        if isinstance(os_id, dict) and orden_data is None:
            orden_data = os_id
            os_id = int(orden_data.get("id") or orden_data.get("os_id") or 0)
            folio = folio or str(orden_data.get("folio_os") or orden_data.get("folio") or "")
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._os_id = int(os_id or 0)
        self._folio = str(
            folio or (orden_data or {}).get("folio_os") or (orden_data or {}).get("folio") or "OSOCS-26-001"
        ).strip()
        self._os_data = dict(orden_data or {})
        self._cajas: list[dict] = []
        self._caja_idx: int = 0
        self._loading: bool = False
        self._item_btns: list[QPushButton] = []
        self._insp_combos: dict[str, QComboBox] = {}
        self._canal_widgets: list[tuple[QComboBox, QLineEdit]] = []
        self._mant_checks: dict[str, QCheckBox] = {}
        self._dictamen_group = QButtonGroup(self)
        self._dictamen_radios: dict[str, QRadioButton] = {}

        self.setWindowTitle(f"Revisión de Caja Sumadora(s) ({self._folio}) — OSOCS DIGITAL")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 1040, 700)
        except Exception:
            self.setMinimumSize(860, 600)
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowCloseButtonHint | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setProperty("canvas", True)
        self._load_db_data()
        self._setup_ui()
        self._populate_initial_values()

    def _load_db_data(self) -> None:
        if not _db_pool or not self._folio:
            return
        try:
            with _db_pool.query() as cur:
                cur.execute(
                    """
                    SELECT os.id, os.folio_os, os.fecha,
                           COALESCE(c.razon_social, os.cliente, '') AS cliente,
                           COALESCE(s.nombre_sucursal, '') AS sucursal,
                           COALESCE(t.nombre_completo, '') AS tecnico,
                           COALESCE(os.marca, '') AS marca,
                           COALESCE(os.modelo, '') AS modelo,
                           COALESCE(os.ns, '') AS ns,
                           COALESCE(os.id_equipo, '') AS id_equipo,
                           COALESCE(os.ubicacion, '') AS ubicacion,
                           COALESCE(os.observaciones, '') AS observaciones,
                           COALESCE(os.firma_cliente_nombre, '') AS firma_cliente_nombre,
                           os.datos_tecnicos_json
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON os.id_cliente = c.id
                    LEFT JOIN cliente_sucursales s ON os.sucursal_id = s.id
                    LEFT JOIN cat_tecnicos t ON os.id_tecnico = t.id
                    WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(%s))
                    LIMIT 1
                    """,
                    (self._folio,),
                )
                row = cur.fetchone()
                if row:
                    db_map = dict(row)
                    for k, v in db_map.items():
                        if v not in (None, ""):
                            self._os_data[k] = v
                    if not self._os_id and db_map.get("id"):
                        self._os_id = int(db_map["id"])
        except Exception as exc:
            logger.debug("OsocsDigitalDialog._load_db_data: %s", exc)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame()
        hdr.setObjectName("osocs_hdr")
        hdr.setStyleSheet(
            "QFrame#osocs_hdr { background: #1D1D1F; padding: 12px 18px; border-bottom: 1px solid #2C2C2E; } "
            "QFrame#osocs_hdr QLabel { border: none; background: transparent; }"
        )
        hl = QHBoxLayout(hdr)
        lbl_title = QLabel(
            f"<span style='color:#FFFFFF; font-size:13pt; font-weight:700;'>"
            f"REVISIÓN DE CAJA SUMADORA(S)</span><br>"
            f"<span style='color:#E5E5EA; font-size:10pt; font-weight:700;'>"
            f"Folio: {self._folio}</span>"
            f"<span style='color:#AEAEB2; font-size:9.5pt;'>  |  Fecha: {datetime.now().strftime('%d / %m / %Y')}</span>"
        )
        hl.addWidget(lbl_title, 1)
        badge = QLabel("OSOCS DIGITAL")
        badge.setStyleSheet(
            "background: #C8102E; color: #FFFFFF; font-weight: 700; font-size: 9pt; "
            "padding: 5px 12px; border-radius: 8px; border: none;"
        )
        hl.addWidget(badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 14, 16, 16)
        bl.setSpacing(12)

        # Cabecera general
        ctrl_box = QGroupBox("Datos Generales")
        cg = QGridLayout(ctrl_box)
        self.cmb_origen = QComboBox()
        self.cmb_origen.addItems(["Cliente", "Stock / Laboratorio"])
        self.cmb_origen.currentTextChanged.connect(self._on_origen_changed)
        self.le_cliente = QLineEdit()
        self.le_sucursal = QLineEdit()
        self.le_referencia = QLineEdit()
        self.le_referencia.setPlaceholderText("Referencia / OS vinculada (opcional)")
        cg.addWidget(QLabel("<b>Origen:</b>"), 0, 0)
        cg.addWidget(self.cmb_origen, 0, 1)
        cg.addWidget(QLabel("<b>Cliente / Destino:</b>"), 0, 2)
        cg.addWidget(self.le_cliente, 0, 3)
        cg.addWidget(QLabel("<b>Sucursal / Planta:</b>"), 1, 0)
        cg.addWidget(self.le_sucursal, 1, 1)
        cg.addWidget(QLabel("<b>Referencia:</b>"), 1, 2)
        cg.addWidget(self.le_referencia, 1, 3)
        bl.addWidget(ctrl_box)

        # Barra multi-caja
        multi_box = QGroupBox("Cajas Sumadoras en este Folio (1 a N)")
        multi_l = QVBoxLayout(multi_box)
        multi_l.setSpacing(8)
        top_bar = QHBoxLayout()
        self.lbl_progreso = QLabel("1 Caja Sumadora — 0/1 completa")
        self.lbl_progreso.setProperty("role", "sectionTitle")
        top_bar.addWidget(self.lbl_progreso, 1)
        btn_add = QPushButton("+ Agregar caja sumadora")
        btn_add.setProperty("variant", "secondary")
        btn_add.clicked.connect(self._on_agregar_item)
        top_bar.addWidget(btn_add)
        self.btn_del_item = QPushButton("Quitar última")
        self.btn_del_item.setProperty("variant", "ghostDanger")
        self.btn_del_item.clicked.connect(self._on_quitar_ultimo)
        top_bar.addWidget(self.btn_del_item)
        multi_l.addLayout(top_bar)

        chips_scroll = QScrollArea()
        chips_scroll.setWidgetResizable(True)
        chips_scroll.setFixedHeight(44)
        chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chips_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chips_w = QWidget()
        chips_w.setStyleSheet("background: transparent;")
        self._chips_lay = QHBoxLayout(chips_w)
        self._chips_lay.setContentsMargins(0, 2, 0, 2)
        self._chips_lay.setSpacing(6)
        self._chips_lay.addStretch(1)
        chips_scroll.setWidget(chips_w)
        multi_l.addWidget(chips_scroll)
        bl.addWidget(multi_box)

        # 1. Identificación
        self._sec1_box = QGroupBox("1. IDENTIFICACIÓN — CAJA SUMADORA #1")
        g1 = QGridLayout(self._sec1_box)
        self.le_marca = QLineEdit()
        self.le_marca.setPlaceholderText("Ej. Rice Lake, Mettler")
        self.le_modelo = QLineEdit()
        self.le_modelo.setPlaceholderText("Ej. JB4SS, EL147")
        self.le_serie = QLineEdit()
        self.cmb_canales = QComboBox()
        self.cmb_canales.addItems(list(OSOCS_CANALES_OPTS))
        self.cmb_canales.currentTextChanged.connect(self._on_canales_changed)
        self.cmb_tipo_ajuste = QComboBox()
        self.cmb_tipo_ajuste.addItems(list(OSOCS_TIPO_AJUSTE_OPTS))
        self.cmb_gabinete = QComboBox()
        self.cmb_gabinete.addItems(list(OSOCS_GABINETES))
        g1.addWidget(QLabel("Marca *:"), 0, 0)
        g1.addWidget(self.le_marca, 0, 1)
        g1.addWidget(QLabel("Modelo *:"), 0, 2)
        g1.addWidget(self.le_modelo, 0, 3)
        g1.addWidget(QLabel("Serie / ID *:"), 1, 0)
        g1.addWidget(self.le_serie, 1, 1)
        g1.addWidget(QLabel("Canales:"), 1, 2)
        g1.addWidget(self.cmb_canales, 1, 3)
        g1.addWidget(QLabel("Tipo de Ajuste:"), 2, 0)
        g1.addWidget(self.cmb_tipo_ajuste, 2, 1)
        g1.addWidget(QLabel("Gabinete:"), 2, 2)
        g1.addWidget(self.cmb_gabinete, 2, 3)
        bl.addWidget(self._sec1_box)

        # 2. Inspección Física y Hermeticidad
        sec2_box = QGroupBox("2. INSPECCIÓN FÍSICA Y HERMETICIDAD")
        g2 = QGridLayout(sec2_box)
        for idx, (k, lbl) in enumerate(OSOCS_INSPECCION_FISICA_ITEMS):
            r, col = divmod(idx, 2)
            g2.addWidget(QLabel(f"{idx + 1}. {lbl}:"), r, col * 2)
            cmb = QComboBox()
            cmb.addItems(list(OSOCS_ESTADOS_FISICOS))
            g2.addWidget(cmb, r, col * 2 + 1)
            self._insp_combos[k] = cmb
        bl.addWidget(sec2_box)

        # 3. Pruebas Eléctricas y Canales
        sec3_box = QGroupBox("3. PRUEBAS ELÉCTRICAS Y REVISIÓN DE CANALES")
        v3 = QVBoxLayout(sec3_box)
        g3_top = QGridLayout()
        self.le_voltaje_exc = QLineEdit()
        self.le_voltaje_exc.setPlaceholderText("Ej. 5.0 VDC / 10.0 VDC")
        self.cmb_aislamiento = QComboBox()
        self.cmb_aislamiento.addItems(list(OSOCS_AISLAMIENTO_OPTS))
        self.cmb_pots = QComboBox()
        self.cmb_pots.addItems(list(OSOCS_POTENCIOMETROS_OPTS))
        g3_top.addWidget(QLabel("Voltaje excitación entrada:"), 0, 0)
        g3_top.addWidget(self.le_voltaje_exc, 0, 1)
        g3_top.addWidget(QLabel("Aislamiento / Blindaje:"), 0, 2)
        g3_top.addWidget(self.cmb_aislamiento, 0, 3)
        g3_top.addWidget(QLabel("Estado potenciómetros:"), 0, 4)
        g3_top.addWidget(self.cmb_pots, 0, 5)
        v3.addLayout(g3_top)

        self._canales_container = QGridLayout()
        v3.addLayout(self._canales_container)

        mant_row = QHBoxLayout()
        mant_row.addWidget(QLabel("<b>Mantenimiento realizado:</b>"))
        for tag in OSOCS_MANTENIMIENTO_TAGS:
            chk = QCheckBox(tag)
            self._mant_checks[tag] = chk
            mant_row.addWidget(chk)
        self.le_mant_nota = QLineEdit()
        self.le_mant_nota.setPlaceholderText("Nota adicional mantenimiento...")
        mant_row.addWidget(self.le_mant_nota, 1)
        v3.addLayout(mant_row)
        bl.addWidget(sec3_box)

        # 4. Dictamen
        sec4_box = QGroupBox("4. DICTAMEN INDIVIDUAL Y REFACCIONES")
        v4 = QVBoxLayout(sec4_box)
        dict_row = QHBoxLayout()
        for idx, d_opt in enumerate(OSOCS_DICTAMENES):
            rb = QRadioButton(d_opt)
            if idx == 0:
                rb.setChecked(True)
            self._dictamen_group.addButton(rb)
            self._dictamen_radios[d_opt] = rb
            dict_row.addWidget(rb)
        v4.addLayout(dict_row)
        g4 = QGridLayout()
        self.le_falla = QLineEdit()
        self.le_falla.setPlaceholderText("Falla / observación de esta caja sumadora...")
        self.le_refacciones = QLineEdit()
        self.le_refacciones.setPlaceholderText("Refacciones requeridas...")
        g4.addWidget(QLabel("Falla / Observación:"), 0, 0)
        g4.addWidget(self.le_falla, 0, 1)
        g4.addWidget(QLabel("Refacciones requeridas:"), 1, 0)
        g4.addWidget(self.le_refacciones, 1, 1)
        v4.addLayout(g4)
        bl.addWidget(sec4_box)

        # 5. Observaciones Generales + Firmas
        sec5_box = QGroupBox("5. OBSERVACIONES GENERALES Y FIRMAS DE RESPONSABILIDAD")
        v5 = QVBoxLayout(sec5_box)
        self.txt_obs_gen = QTextEdit()
        self.txt_obs_gen.setMinimumHeight(68)
        self.txt_obs_gen.setPlaceholderText("Observaciones generales del servicio...")
        v5.addWidget(self.txt_obs_gen)

        sig_row = QHBoxLayout()
        v_tec = QVBoxLayout()
        self.le_tec_nombre = QLineEdit()
        self.le_tec_nombre.setPlaceholderText("Nombre del Técnico")
        self.canvas_tec = DrawingCanvas("Firma Técnico", self)
        btn_ct = QPushButton("Limpiar firma técnico")
        btn_ct.clicked.connect(self.canvas_tec.clear)
        v_tec.addWidget(QLabel("<b>Técnico Responsable</b>"))
        v_tec.addWidget(self.le_tec_nombre)
        v_tec.addWidget(self.canvas_tec)
        v_tec.addWidget(btn_ct)
        sig_row.addLayout(v_tec, 1)

        v_cli = QVBoxLayout()
        self.le_cli_nombre = QLineEdit()
        self.le_cli_nombre.setPlaceholderText("Nombre quien recibe (opcional en Stock)")
        self.canvas_cli = DrawingCanvas("Firma Cliente", self)
        btn_cc = QPushButton("Limpiar firma cliente")
        btn_cc.clicked.connect(self.canvas_cli.clear)
        v_cli.addWidget(QLabel("<b>Cliente / Recibe de Conformidad</b>"))
        v_cli.addWidget(self.le_cli_nombre)
        v_cli.addWidget(self.canvas_cli)
        v_cli.addWidget(btn_cc)
        sig_row.addLayout(v_cli, 1)
        v5.addLayout(sig_row)
        bl.addWidget(sec5_box)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        ftr = QFrame()
        ftr.setObjectName("osocs_ftr")
        ftr.setProperty("stickyFooter", True)
        fl = QHBoxLayout(ftr)
        fl.setContentsMargins(18, 10, 18, 10)
        btn_prev = QPushButton("Vista Previa PDF (Sin Firma)")
        btn_prev.setProperty("variant", "secondary")
        btn_prev.clicked.connect(self._on_vista_previa)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Finalizar y Generar PDF Oficial (OSOCS)")
        btn_save.setProperty("variant", "primary")
        btn_save.clicked.connect(self._on_guardar)
        fl.addStretch(1)
        fl.addWidget(btn_prev)
        fl.addWidget(btn_cancel)
        fl.addWidget(btn_save)
        root.addWidget(ftr)

    def _on_origen_changed(self, txt: str) -> None:
        if "Stock" in txt and not self.le_cliente.text().strip():
            self.le_cliente.setText("Stock / Laboratorio Interno Básculas PESA")

    def _rebuild_canales_grid(self, canales_data: list[dict]) -> None:
        while self._canales_container.count():
            it = self._canales_container.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._canal_widgets.clear()
        for idx, ch in enumerate(canales_data):
            r, col = divmod(idx, 2)
            base_c = col * 3
            self._canales_container.addWidget(QLabel(f"<b>Ch {idx + 1}:</b>"), r, base_c)
            cmb = QComboBox()
            cmb.addItems(list(OSOCS_CANAL_ESTADOS))
            cmb.setCurrentText(str(ch.get("estado") or "OK"))
            le = QLineEdit(str(ch.get("lectura_nota") or ""))
            le.setPlaceholderText("Lectura mV / Ω / esquina")
            self._canales_container.addWidget(cmb, r, base_c + 1)
            self._canales_container.addWidget(le, r, base_c + 2)
            self._canal_widgets.append((cmb, le))

    def _on_canales_changed(self, txt: str) -> None:
        if self._loading:
            return
        prev = [{"canal": i + 1, "estado": cmb.currentText(), "lectura_nota": le.text().strip()} for i, (cmb, le) in enumerate(self._canal_widgets)]
        _, n_ch = parse_num_canales_osocs(txt, 12 if txt == "Otro" else None)
        self._rebuild_canales_grid(normalizar_revision_canales(prev, n_ch))

    def _populate_initial_values(self) -> None:
        d = self._os_data
        origen_tipo, origen_dest = resolver_origen_texto(d)
        self.cmb_origen.setCurrentText("Stock / Laboratorio" if origen_tipo == "STOCK" else "Cliente")
        self.le_cliente.setText(origen_dest if origen_dest != "—" else str(d.get("cliente") or ""))
        self.le_sucursal.setText(str(d.get("sucursal_nombre") or d.get("sucursal") or ""))
        self.le_referencia.setText(str(d.get("referencia") or d.get("orden_referencia") or ""))
        self.txt_obs_gen.setPlainText(str(d.get("observaciones_generales") or d.get("observaciones") or ""))
        self.le_tec_nombre.setText(str(d.get("tecnico_nombre") or d.get("tecnico") or ""))
        self.le_cli_nombre.setText(str(d.get("nombre_cliente_firma") or d.get("firma_cliente_nombre") or ""))

        _, cajas = normalizar_osocs_payload(d)
        self._cajas = cajas or [crear_caja_osocs(1)]
        self._caja_idx = 0
        self._rebuild_chips()
        self._load_item_ui(0)

    def _rebuild_chips(self) -> None:
        for b in self._item_btns:
            self._chips_lay.removeWidget(b)
            b.deleteLater()
        self._item_btns.clear()
        comp = sum(1 for it in self._cajas if _caja_completa(it))
        n = len(self._cajas)
        self.lbl_progreso.setText(f"{n} Caja(s) Sumadora(s) — {comp}/{n} con identificación")
        self.btn_del_item.setEnabled(n > 1)
        for idx in range(n):
            btn = QPushButton(f"CAJA-{idx + 1}")
            btn.setFixedHeight(30)
            btn.setProperty("variant", "primary" if idx == self._caja_idx else "secondary")
            repolish_widget(btn)
            btn.clicked.connect(lambda _chk=False, i=idx: self._select_item(i))
            self._chips_lay.insertWidget(self._chips_lay.count() - 1, btn)
            self._item_btns.append(btn)

    def _commit_item_actual(self) -> None:
        if self._loading or not (0 <= self._caja_idx < len(self._cajas)):
            return
        cur = self._cajas[self._caja_idx]
        cur["marca"] = self.le_marca.text().strip()
        cur["modelo"] = self.le_modelo.text().strip()
        cur["serie_id"] = self.le_serie.text().strip()
        lbl_ch, n_ch = parse_num_canales_osocs(
            self.cmb_canales.currentText(),
            len(self._canal_widgets) if self.cmb_canales.currentText() == "Otro" else None,
        )
        cur["canales"] = lbl_ch
        cur["num_canales"] = n_ch
        cur["tipo_ajuste"] = self.cmb_tipo_ajuste.currentText()
        cur["gabinete"] = self.cmb_gabinete.currentText()
        cur["inspeccion_fisica"] = {k: cmb.currentText() for k, cmb in self._insp_combos.items()}
        cur["voltaje_excitacion_entrada"] = self.le_voltaje_exc.text().strip()
        cur["aislamiento_blindaje"] = self.cmb_aislamiento.currentText()
        cur["estado_potenciometros"] = self.cmb_pots.currentText()
        cur["revision_canales"] = [
            {"canal": i + 1, "estado": cmb.currentText(), "lectura_nota": le.text().strip()}
            for i, (cmb, le) in enumerate(self._canal_widgets)
        ]
        tags_sel = [t for t, chk in self._mant_checks.items() if chk.isChecked()]
        nota_m = self.le_mant_nota.text().strip()
        if nota_m:
            tags_sel.append(nota_m)
        cur["mantenimiento_realizado"] = ", ".join(tags_sel)
        for opt, rb in self._dictamen_radios.items():
            if rb.isChecked():
                cur["estado_dictamen"] = opt
                break
        cur["falla_observacion"] = self.le_falla.text().strip()
        cur["refacciones_requeridas"] = self.le_refacciones.text().strip()

    def _load_item_ui(self, idx: int) -> None:
        self._loading = True
        try:
            caja = self._cajas[idx]
            self._sec1_box.setTitle(f"1. IDENTIFICACIÓN — CAJA SUMADORA #{idx + 1} DE {len(self._cajas)}")
            self.le_marca.setText(str(caja.get("marca") or ""))
            self.le_modelo.setText(str(caja.get("modelo") or ""))
            self.le_serie.setText(str(caja.get("serie_id") or ""))
            self.cmb_canales.setCurrentText(str(caja.get("canales") or "4"))
            self.cmb_tipo_ajuste.setCurrentText(str(caja.get("tipo_ajuste") or "Señal"))
            self.cmb_gabinete.setCurrentText(str(caja.get("gabinete") or "Acero Inox"))
            insp = caja.get("inspeccion_fisica") or {}
            for k, cmb in self._insp_combos.items():
                cmb.setCurrentText(str(insp.get(k) or "OK"))
            self.le_voltaje_exc.setText(str(caja.get("voltaje_excitacion_entrada") or ""))
            self.cmb_aislamiento.setCurrentText(str(caja.get("aislamiento_blindaje") or "OK"))
            self.cmb_pots.setCurrentText(str(caja.get("estado_potenciometros") or "OK"))
            self._rebuild_canales_grid(
                normalizar_revision_canales(caja.get("revision_canales"), int(caja.get("num_canales") or 4))
            )
            mant_str = str(caja.get("mantenimiento_realizado") or "")
            rem_parts = [p.strip() for p in mant_str.split(",") if p.strip()]
            for tag, chk in self._mant_checks.items():
                has_tag = any(tag.lower() == p.lower() for p in rem_parts)
                chk.setChecked(has_tag)
                rem_parts = [p for p in rem_parts if p.lower() != tag.lower()]
            self.le_mant_nota.setText(", ".join(rem_parts))
            d_val = str(caja.get("estado_dictamen") or OSOCS_DICTAMENES[0])
            if d_val in self._dictamen_radios:
                self._dictamen_radios[d_val].setChecked(True)
            self.le_falla.setText(str(caja.get("falla_observacion") or ""))
            self.le_refacciones.setText(str(caja.get("refacciones_requeridas") or ""))
        finally:
            self._loading = False

    def _select_item(self, idx: int) -> None:
        self._commit_item_actual()
        self._caja_idx = idx
        self._rebuild_chips()
        self._load_item_ui(idx)

    def _on_agregar_item(self) -> None:
        self._commit_item_actual()
        if len(self._cajas) >= MAX_EQUIPOS_OBS:
            return
        self._cajas.append(crear_caja_osocs(len(self._cajas) + 1))
        self._caja_idx = len(self._cajas) - 1
        self._rebuild_chips()
        self._load_item_ui(self._caja_idx)

    def _on_quitar_ultimo(self) -> None:
        if len(self._cajas) <= 1:
            return
        self._commit_item_actual()
        self._cajas.pop()
        self._caja_idx = min(self._caja_idx, len(self._cajas) - 1)
        self._rebuild_chips()
        self._load_item_ui(self._caja_idx)

    def _build_payload(self, preview_sin_firma: bool = False) -> dict:
        self._commit_item_actual()
        cajas = copy.deepcopy(self._cajas)
        for i, it in enumerate(cajas, start=1):
            it["numero"] = i
        c0 = cajas[0]
        origen_val = "STOCK" if "Stock" in self.cmb_origen.currentText() else "CLIENTE"
        cli_txt = self.le_cliente.text().strip() or ("Stock / Laboratorio Interno Básculas PESA" if origen_val == "STOCK" else "")
        obs_gen = self.txt_obs_gen.toPlainText().strip()
        ft_b64 = self.canvas_tec.to_base64_png() if not self.canvas_tec.is_empty() else ""
        fc_b64 = "" if preview_sin_firma else (self.canvas_cli.to_base64_png() if not self.canvas_cli.is_empty() else "")
        return {
            "folio_os": self._folio,
            "folio": self._folio,
            "tipo_documento": "OSOCS",
            "tipo_servicio": "Revisión Caja Sumadora",
            "osocs_digital": True,
            "modalidad": "DIGITAL",
            "estado": "EN_PROCESO" if preview_sin_firma else "COMPLETADA",
            "fecha": datetime.now().strftime("%Y-%m-%d"),
            "origen": origen_val,
            "cliente": cli_txt,
            "cliente_destino": cli_txt,
            "sucursal_nombre": self.le_sucursal.text().strip(),
            "ubicacion": cli_txt,
            "referencia": self.le_referencia.text().strip(),
            "cantidad_cajas": len(cajas),
            "cajas_sumadoras": cajas,
            "marca": c0.get("marca") or "",
            "modelo": c0.get("modelo") or "",
            "ns": c0.get("serie_id") or "",
            "id_equipo": c0.get("serie_id") or "",
            "observaciones_generales": obs_gen,
            "observaciones": obs_gen,
            "tecnico_nombre": self.le_tec_nombre.text().strip(),
            "nombre_cliente_firma": "" if preview_sin_firma else self.le_cli_nombre.text().strip(),
            "firma_cliente_nombre": "" if preview_sin_firma else self.le_cli_nombre.text().strip(),
            "firma_tecnico_base64": ft_b64,
            "firma_tecnico": ft_b64,
            "firma_cliente_base64": fc_b64,
            "firma_cliente": fc_b64,
            "modo_preview_sin_firma": preview_sin_firma,
        }

    def _on_vista_previa(self) -> None:
        import os as _os
        import subprocess
        import sys
        import tempfile
        try:
            payload = self._build_payload(preview_sin_firma=True)
            tmp_dir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            from services.folio_2027_service import sanitizar_folio_archivo
            out_p = str(tmp_dir / f"{sanitizar_folio_archivo(self._folio)}_PREVIEW_SIN_FIRMA.pdf")
            from services.osocs_pdf_generator import osocs_pdf_generator
            res = osocs_pdf_generator.generate(payload, output_path=out_p, force=True, digital=True, modo_preview_sin_firma=True)
            if res and Path(res).exists():
                if sys.platform == "win32":
                    _os.startfile(res)
                elif sys.platform == "darwin":
                    subprocess.run(["open", res], check=False)
                else:
                    subprocess.run(["xdg-open", res], check=False)
        except Exception as exc:
            QMessageBox.warning(self, "Vista Previa", f"No se pudo generar la vista previa OSOCS:\n{exc}")

    def _on_guardar(self) -> None:
        payload = self._build_payload(preview_sin_firma=False)
        try:
            from services.osocs_pdf_generator import osocs_pdf_generator
            pdf_path = osocs_pdf_generator.generate(payload, force=True, digital=True)
        except Exception as exc:
            QMessageBox.critical(self, "Error PDF", f"No se pudo generar el PDF OSOCS:\n{exc}")
            return

        pdf_b64 = ""
        try:
            if pdf_path and Path(pdf_path).exists():
                pdf_b64 = base64.b64encode(Path(pdf_path).read_bytes()).decode("ascii")
        except Exception:
            pass

        if _db_pool:
            try:
                with _db_pool.transaction() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET estado = 'COMPLETADA',
                                estatus = 'Cerrado',
                                tipo_documento = 'OSOCS',
                                tipo_servicio = 'Revisión Caja Sumadora',
                                marca = %s,
                                modelo = %s,
                                ns = %s,
                                id_equipo = %s,
                                ubicacion = %s,
                                observaciones = %s,
                                firma_cliente_nombre = %s,
                                firma_tecnico = COALESCE(NULLIF(%s, ''), firma_tecnico),
                                firma_tecnico_b64 = COALESCE(NULLIF(%s, ''), firma_tecnico_b64),
                                firma_cliente = COALESCE(NULLIF(%s, ''), firma_cliente),
                                firma_cliente_b64 = COALESCE(NULLIF(%s, ''), firma_cliente_b64),
                                datos_tecnicos_json = %s,
                                pdf_path = %s,
                                pdf_b64 = COALESCE(NULLIF(%s, ''), pdf_b64),
                                pdf_base64 = COALESCE(NULLIF(%s, ''), pdf_base64),
                                pdf_generado = TRUE,
                                has_pdf = TRUE,
                                fecha_cierre = NOW(),
                                firmado_at = COALESCE(firmado_at, NOW()),
                                pdf_version = COALESCE(pdf_version, 1) + 1,
                                updated_at = NOW()
                            WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                            """,
                            (
                                payload["marca"],
                                payload["modelo"],
                                payload["ns"],
                                payload["id_equipo"],
                                payload["ubicacion"],
                                payload["observaciones"],
                                payload["nombre_cliente_firma"],
                                payload["firma_tecnico"],
                                payload["firma_tecnico"],
                                payload["firma_cliente"],
                                payload["firma_cliente"],
                                json.dumps(payload, ensure_ascii=False),
                                pdf_path,
                                pdf_b64,
                                pdf_b64,
                                self._folio,
                            ),
                        )
            except Exception as exc:
                logger.warning("BD update OSOCS omitido: %s", exc)

        try:
            from services.api_client import api_client
            if api_client.should_use_api() and pdf_b64:
                from urllib.parse import quote
                q_fol = quote(str(self._folio or "").strip(), safe="")
                api_client.post(
                    f"/api/v1/ordenes/{q_fol}/upload-pdf",
                    json_body={"folio_os": self._folio, "pdf_base64": pdf_b64, "data": payload},
                    timeout=(10.0, 45.0),
                )
        except Exception as exc_api:
            logger.debug("API upload OSOCS omitido: %s", exc_api)

        self.captura_guardada.emit()
        self.servicio_completado.emit(self._folio)
        QMessageBox.information(
            self,
            "Formato OSOCS Generado",
            f"La Revisión de Caja Sumadora(s) ({self._folio}) se guardó correctamente.\n\nPDF: {pdf_path}",
        )
        self.accept()
