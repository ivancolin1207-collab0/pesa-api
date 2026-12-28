"""
osocc_digital_dialog.py — Ventana de Captura Digital Multi-Celda para Folios OSOCC-
(FORMATO DE DIAGNÓSTICO Y REVISIÓN DE CELDAS DE CARGA, 1..50 CELDAS EN 1 FOLIO/PDF)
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

from services.osocc_utils import (
    MAX_CELDAS_OSOCC,
    OSOCC_PARAMETROS_ELECTRICOS,
    aplicar_datos_base_celdas,
    crear_celda_osocc,
    extraer_lectura_param,
    normalizar_osocc_payload,
)
from ui.dialogs.digital_service_dialog import DrawingCanvas
from ui.theme import repolish_widget

logger = logging.getLogger(__name__)

try:
    from database.connection import db_pool as _db_pool
except ImportError:
    _db_pool = None


def _celda_completa(cel: dict) -> bool:
    """Retorna True si la celda tiene sus campos mínimos de identificación."""
    return bool(
        str(cel.get("marca") or "").strip()
        and str(cel.get("modelo") or "").strip()
        and str(cel.get("numero_serie") or "").strip()
        and str(cel.get("capacidad") or "").strip()
    )


class OsoccDigitalDialog(QDialog):
    """Formulario digital multi-celda para folios OSOCC- (1 a 50 celdas en 1 folio/PDF)."""

    captura_guardada = pyqtSignal()
    servicio_completado = pyqtSignal(str)

    SECCION_2_ITEMS = [
        ("cuerpo_metalico", "1. Cuerpo metálico / Deformación"),
        ("roscas_barrenos", "2. Roscas, barrenos y apoyos mecánicos"),
        ("sellos_galgas", "3. Sellos herméticos y encapsulado de galgas"),
        ("integridad_cable", "4. Integridad del cable (sin cortes, aplastamientos ni empalmes)"),
        ("prensaestopas", "5. Prensaestopas / Salida de cable"),
        ("corrosion_humedad", "6. Evidencia de corrosión, humedad o sobrecarga térmica"),
    ]

    SECCION_3_PARAMS = [
        (
            p["key_py"],
            f"{p['num']}. {p['label']}",
            p["unidad"],
            ["OK", "Falla"],
        )
        for p in OSOCC_PARAMETROS_ELECTRICOS
    ]

    DICTAMENES = [
        ("OPERATIVA", "OPERATIVA / EN TOLERANCIA (Apta para instalación o calibración)"),
        ("REPARABLE", "REPARABLE (Requiere reemplazo de cable, conector o reapriete)"),
        ("DANADA", "DAÑADA / DESCALIBRADA (Sobrecarga, galgas abiertas o fuga - FUERA DE SERVICIO)"),
    ]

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
        self._os_id = os_id
        self._folio = str(
            folio
            or (orden_data or {}).get("folio_os")
            or (orden_data or {}).get("folio")
            or "OSOCC-26-001"
        ).strip()
        self._os_data = dict(orden_data or {})
        self._celdas: list[dict] = []
        self._celda_idx: int = 0
        self._loading_celda: bool = False
        self._celda_btns: list[QPushButton] = []
        self._sec2_widgets: dict[str, tuple[QComboBox, QLineEdit]] = {}
        self._sec3_widgets: dict[str, tuple[QLineEdit, QComboBox]] = {}
        self._dictamen_group = QButtonGroup(self)
        self._dictamen_radios: dict[str, QRadioButton] = {}

        self.setWindowTitle(f"Diagnóstico y Revisión de Celdas de Carga ({self._folio}) — OSOCC DIGITAL")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 1040, 680)
        except Exception:
            self.setMinimumSize(860, 600)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setProperty("canvas", True)
        self._load_db_data()
        self._setup_ui()
        self._populate_initial_values()

    def _load_db_data(self) -> None:
        if not _db_pool or not self._folio:
            return
        try:
            with _db_pool.transaction() as conn:
                with conn.cursor() as cur:
                    try:
                        cur.execute(
                            """
                            SELECT os.id, os.folio_os, os.fecha,
                                   COALESCE(c.razon_social, os.cliente, '') AS cliente,
                                   COALESCE(s.nombre_sucursal, '') AS sucursal,
                                   COALESCE(s.direccion, c.direccion, '') AS direccion,
                                   COALESCE(t.nombre_completo, '') AS tecnico,
                                   COALESCE(os.marca, '') AS marca,
                                   COALESCE(os.modelo, '') AS modelo,
                                   COALESCE(os.ns, '') AS ns,
                                   COALESCE(os.id_equipo, '') AS id_equipo,
                                   COALESCE(os.ubicacion, '') AS ubicacion,
                                   os.alcance_max, os.div_minima,
                                   COALESCE(os.observaciones, '') AS observaciones,
                                   COALESCE(os.firma_cliente_nombre, '') AS firma_cliente_nombre,
                                   COALESCE(os.cantidad_celdas, 1) AS cantidad_celdas,
                                   os.celdas_json,
                                   os.datos_tecnicos_json
                            FROM ordenes_servicio os
                            LEFT JOIN cat_clientes c ON os.id_cliente = c.id
                            LEFT JOIN cliente_sucursales s ON os.sucursal_id = s.id
                            LEFT JOIN cat_tecnicos t ON os.id_tecnico = t.id
                            WHERE os.folio_os = %s
                            LIMIT 1
                            """,
                            (self._folio,),
                        )
                    except Exception:
                        conn.rollback()
                        cur.execute(
                            """
                            SELECT os.id, os.folio_os, os.fecha,
                                   COALESCE(c.razon_social, '') AS cliente,
                                   COALESCE(s.nombre_sucursal, '') AS sucursal,
                                   COALESCE(s.direccion, c.direccion, '') AS direccion,
                                   COALESCE(t.nombre_completo, '') AS tecnico,
                                   COALESCE(os.marca, '') AS marca,
                                   COALESCE(os.modelo, '') AS modelo,
                                   COALESCE(os.ns, '') AS ns,
                                   COALESCE(os.id_equipo, '') AS id_equipo,
                                   COALESCE(os.ubicacion, '') AS ubicacion,
                                   os.alcance_max, os.div_minima,
                                   COALESCE(os.observaciones, '') AS observaciones,
                                   COALESCE(os.firma_cliente_nombre, '') AS firma_cliente_nombre,
                                   os.datos_tecnicos_json
                            FROM ordenes_servicio os
                            LEFT JOIN cat_clientes c ON os.id_cliente = c.id
                            LEFT JOIN cliente_sucursales s ON os.sucursal_id = s.id
                            LEFT JOIN cat_tecnicos t ON os.id_tecnico = t.id
                            WHERE os.folio_os = %s
                            LIMIT 1
                            """,
                            (self._folio,),
                        )
                    row = cur.fetchone()
                    if row:
                        cols = [d[0] for d in cur.description]
                        db_map = dict(zip(cols, row))
                        for k, v in db_map.items():
                            if v not in (None, ""):
                                self._os_data[k] = v
                        if not self._os_id and db_map.get("id"):
                            self._os_id = int(db_map["id"])
        except Exception as exc:
            logger.warning("OsoccDigitalDialog._load_db_data error: %s", exc)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame()
        hdr.setObjectName("osocc_hdr")
        hdr.setStyleSheet(
            "QFrame#osocc_hdr { background: #1D1D1F; padding: 12px 18px; border-bottom: 1px solid #2C2C2E; } "
            "QFrame#osocc_hdr QLabel { border: none; background: transparent; }"
        )
        hl = QHBoxLayout(hdr)
        lbl_title = QLabel(
            f"<span style='color:#FFFFFF; font-size:13pt; font-weight:700;'>"
            f"DIAGNÓSTICO Y OBSERVACIONES DE CELDAS DE CARGA</span><br>"
            f"<span style='color:#E5E5EA; font-size:10pt; font-weight:700;'>"
            f"Folio: {self._folio}</span>"
            f"<span style='color:#AEAEB2; font-size:9.5pt;'>  |  Fecha: {datetime.now().strftime('%d / %m / %Y')}</span>"
        )
        hl.addWidget(lbl_title, 1)

        self._hdr_badge = QLabel("OSOCC DIGITAL")
        self._hdr_badge.setStyleSheet(
            "background: #C8102E; color: #FFFFFF; font-weight: 700; font-size: 9pt; "
            "padding: 5px 12px; border-radius: 8px; border: none;"
        )
        hl.addWidget(self._hdr_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 14, 16, 16)
        bl.setSpacing(12)

        # Cabecera de control
        ctrl_box = QGroupBox("Cabecera de Control")
        ctrl_l = QHBoxLayout(ctrl_box)
        ctrl_l.addWidget(QLabel(f"<b>Folio:</b> {self._folio}"))
        ctrl_l.addSpacing(12)
        ctrl_l.addWidget(QLabel("<b>Ref. / Orden:</b>"))
        self.le_ref_orden = QLineEdit()
        self.le_ref_orden.setPlaceholderText("Ej. OS-26-XXX o lote interno (opcional)")
        ctrl_l.addWidget(self.le_ref_orden, 1)
        ctrl_l.addSpacing(12)
        ctrl_l.addWidget(QLabel("<b>Destino:</b>"))
        self.cmb_destino = QComboBox()
        self.cmb_destino.addItems(["Stock / Laboratorio Interno", "Cliente"])
        self.cmb_destino.currentTextChanged.connect(self._on_destino_changed)
        ctrl_l.addWidget(self.cmb_destino)
        ctrl_l.addSpacing(12)
        ctrl_l.addWidget(QLabel("<b>Cliente / Destino:</b>"))
        self.le_cliente = QLineEdit("Stock / Taller Básculas PESA")
        ctrl_l.addWidget(self.le_cliente, 1)
        bl.addWidget(ctrl_box)

        # Barra de control Multi-Celda + Acelerador
        multi_box = QGroupBox("Control Multi-Celda en Este Folio")
        multi_l = QVBoxLayout(multi_box)
        multi_l.setSpacing(8)

        top_bar = QHBoxLayout()
        self.lbl_progreso_celdas = QLabel("Diagnóstico de 1 Celda — 0/1 completa")
        self.lbl_progreso_celdas.setProperty("role", "sectionTitle")
        top_bar.addWidget(self.lbl_progreso_celdas, 1)

        self.btn_add_celda = QPushButton("+ Agregar celda")
        self.btn_add_celda.setProperty("variant", "secondary")
        self.btn_add_celda.clicked.connect(self._on_agregar_celda)
        top_bar.addWidget(self.btn_add_celda)

        self.btn_del_celda = QPushButton("Quitar última")
        self.btn_del_celda.setProperty("variant", "ghostDanger")
        self.btn_del_celda.clicked.connect(self._on_quitar_ultima_celda)
        top_bar.addWidget(self.btn_del_celda)
        multi_l.addLayout(top_bar)

        # Acelerador: aplicar Marca / Modelo / Capacidad a todas las celdas
        self._frame_acelerador = QFrame()
        self._frame_acelerador.setProperty("subCard", True)
        acel_lay = QHBoxLayout(self._frame_acelerador)
        acel_lay.setContentsMargins(10, 8, 10, 8)
        acel_lay.setSpacing(8)
        self.le_base_marca = QLineEdit()
        self.le_base_marca.setPlaceholderText("Marca común")
        self.le_base_modelo = QLineEdit()
        self.le_base_modelo.setPlaceholderText("Modelo común")
        self.le_base_capacidad = QLineEdit()
        self.le_base_capacidad.setPlaceholderText("Capacidad")
        self.cmb_base_unidad = QComboBox()
        self.cmb_base_unidad.addItems(["kg", "lb", "t"])
        self.cmb_base_unidad.setFixedWidth(68)
        self.btn_aplicar_todas = QPushButton("Aplicar Marca/Modelo/Capacidad a todas las celdas")
        self.btn_aplicar_todas.setProperty("variant", "secondary")
        self.btn_aplicar_todas.clicked.connect(self._on_aplicar_a_todas)
        acel_lay.addWidget(QLabel("Acelerador:"))
        acel_lay.addWidget(self.le_base_marca, 1)
        acel_lay.addWidget(self.le_base_modelo, 1)
        acel_lay.addWidget(self.le_base_capacidad, 1)
        acel_lay.addWidget(self.cmb_base_unidad)
        acel_lay.addWidget(self.btn_aplicar_todas)
        multi_l.addWidget(self._frame_acelerador)

        # Tira horizontal de selección C-1 .. C-N
        chips_scroll = QScrollArea()
        chips_scroll.setWidgetResizable(True)
        chips_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chips_scroll.setFixedHeight(44)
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

        # SECCIÓN 1. DATOS DE IDENTIFICACIÓN DE LA CELDA ACTIVA
        self._sec1_box = QGroupBox("SECCIÓN 1. IDENTIFICACIÓN Y ESTADO DE CELDA ACTIVA (C-1)")
        g1 = QGridLayout(self._sec1_box)
        self.le_marca = QLineEdit()
        self.le_modelo = QLineEdit()
        self.le_serie = QLineEdit()
        self.le_capacidad = QLineEdit()
        self.le_capacidad.setPlaceholderText("Ej. 1000, 30000")
        self.cmb_unidad_cap = QComboBox()
        self.cmb_unidad_cap.addItems(["kg", "lb", "t"])
        self.cmb_estado_celda = QComboBox()
        self.cmb_estado_celda.addItems(["OK", "Falla"])
        self.le_obs_celda = QLineEdit()
        self.le_obs_celda.setPlaceholderText("Observación particular de esta celda (opcional)")

        g1.addWidget(QLabel("Marca *:"), 0, 0)
        g1.addWidget(self.le_marca, 0, 1)
        g1.addWidget(QLabel("Modelo *:"), 0, 2)
        g1.addWidget(self.le_modelo, 0, 3)

        g1.addWidget(QLabel("Número de Serie *:"), 1, 0)
        g1.addWidget(self.le_serie, 1, 1)
        g1.addWidget(QLabel("Capacidad Nominal *:"), 1, 2)
        cap_hl = QHBoxLayout()
        cap_hl.addWidget(self.le_capacidad, 1)
        cap_hl.addWidget(self.cmb_unidad_cap)
        g1.addLayout(cap_hl, 1, 3)

        g1.addWidget(QLabel("Estado de Celda:"), 2, 0)
        g1.addWidget(self.cmb_estado_celda, 2, 1)
        g1.addWidget(QLabel("Observación Individual:"), 2, 2)
        g1.addWidget(self.le_obs_celda, 2, 3)

        # Campos complementarios para formato unitario (N == 1)
        self._w_unitario_extra = QWidget()
        self._w_unitario_extra.setStyleSheet("background: transparent;")
        u_lay = QGridLayout(self._w_unitario_extra)
        u_lay.setContentsMargins(0, 6, 0, 0)
        self.le_sensibilidad = QLineEdit()
        self.le_sensibilidad.setPlaceholderText("Ej. 2.0, 3.0")
        self.le_resistencia_nom = QLineEdit()
        self.le_resistencia_nom.setPlaceholderText("Ej. 350 Ohms / 700 Ohms")
        u_lay.addWidget(QLabel("Sensibilidad Nominal (mV/V):"), 0, 0)
        u_lay.addWidget(self.le_sensibilidad, 0, 1)
        u_lay.addWidget(QLabel("Resistencia Nominal Ent./Sal. (Ohms):"), 0, 2)
        u_lay.addWidget(self.le_resistencia_nom, 0, 3)

        u_lay.addWidget(QLabel("<b>Cables / Colores:</b>"), 1, 0)
        cables_hl = QHBoxLayout()
        self.le_cable_exc_pos = QLineEdit("Rojo")
        self.le_cable_exc_neg = QLineEdit("Negro")
        self.le_cable_sig_pos = QLineEdit("Verde")
        self.le_cable_sig_neg = QLineEdit("Blanco")
        self.le_cable_blindaje = QLineEdit("Malla")
        self.cmb_cable_sense = QComboBox()
        self.cmb_cable_sense.addItems(["No", "Si"])
        for lbl_c, w_c in [
            ("Exc+:", self.le_cable_exc_pos),
            ("Exc-:", self.le_cable_exc_neg),
            ("Sig+:", self.le_cable_sig_pos),
            ("Sig-:", self.le_cable_sig_neg),
            ("Blindaje:", self.le_cable_blindaje),
            ("Sense:", self.cmb_cable_sense),
        ]:
            cables_hl.addWidget(QLabel(lbl_c))
            cables_hl.addWidget(w_c)
        u_lay.addLayout(cables_hl, 1, 1, 1, 3)
        g1.addWidget(self._w_unitario_extra, 3, 0, 1, 4)
        bl.addWidget(self._sec1_box)

        # SECCIÓN 2. INSPECCIÓN FÍSICA Y MECÁNICA (visible especialmente en N == 1)
        self._sec2_box = QGroupBox("SECCIÓN 2. INSPECCIÓN FÍSICA Y MECÁNICA DE LA CELDA (Criterio: B / R / M / N/A)")
        g2 = QGridLayout(self._sec2_box)
        for row_idx, (key, label) in enumerate(self.SECCION_2_ITEMS):
            g2.addWidget(QLabel(label), row_idx, 0)
            cmb = QComboBox()
            cmb.addItems(["B", "R", "M", "N/A"])
            cmb.setFixedWidth(90)
            le_obs = QLineEdit()
            le_obs.setPlaceholderText("Obs: _________________")
            g2.addWidget(cmb, row_idx, 1)
            g2.addWidget(le_obs, row_idx, 2)
            self._sec2_widgets[key] = (cmb, le_obs)
        bl.addWidget(self._sec2_box)

        # SECCIÓN 3. LECTURAS ELÉCTRICAS DE LA CELDA ACTIVA
        self._sec3_box = QGroupBox("LECTURAS ELÉCTRICAS (OHMS / mV) — CELDA ACTIVA")
        g3 = QGridLayout(self._sec3_box)
        g3.addWidget(QLabel("<b>PARÁMETRO ELÉCTRICO</b>"), 0, 0)
        g3.addWidget(QLabel("<b>UND</b>"), 0, 1)
        g3.addWidget(QLabel("<b>VALOR MEDIDO</b>"), 0, 2)
        g3.addWidget(QLabel("<b>ESTADO</b>"), 0, 3)
        for idx, (key, label, und, opts) in enumerate(self.SECCION_3_PARAMS, start=1):
            g3.addWidget(QLabel(label), idx, 0)
            g3.addWidget(QLabel(f"<b>{und}</b>"), idx, 1)
            le_val = QLineEdit()
            le_val.setPlaceholderText(f"Valor en {und}")
            g3.addWidget(le_val, idx, 2)
            cmb_est = QComboBox()
            cmb_est.addItems(opts)
            cmb_est.setFixedWidth(155)
            g3.addWidget(cmb_est, idx, 3)
            self._sec3_widgets[key] = (le_val, cmb_est)
        bl.addWidget(self._sec3_box)

        # SECCIÓN 4. OBSERVACIONES GENERALES Y DICTAMEN GLOBAL
        sec4 = QGroupBox("OBSERVACIONES GENERALES Y DICTAMEN")
        v4 = QVBoxLayout(sec4)
        v4.addWidget(QLabel("<b>Observaciones Generales del Servicio:</b>"))
        self.txt_observaciones = QTextEdit()
        self.txt_observaciones.setMinimumHeight(76)
        self.txt_observaciones.setPlaceholderText(
            "Anote observaciones generales del diagnóstico, calibración o entrega de celdas..."
        )
        v4.addWidget(self.txt_observaciones)

        self._w_dictamen_global = QWidget()
        self._w_dictamen_global.setStyleSheet("background: transparent;")
        vd = QVBoxLayout(self._w_dictamen_global)
        vd.setContentsMargins(0, 4, 0, 0)
        vd.addWidget(QLabel("<b>Dictamen Final (formato unitario):</b>"))
        for idx, (d_code, d_lbl) in enumerate(self.DICTAMENES):
            rb = QRadioButton(d_lbl)
            if idx == 0:
                rb.setChecked(True)
            self._dictamen_group.addButton(rb)
            self._dictamen_radios[d_code] = rb
            vd.addWidget(rb)
        v4.addWidget(self._w_dictamen_global)
        bl.addWidget(sec4)

        # SECCIÓN 5. FIRMAS DE RESPONSABILIDAD
        sec5 = QGroupBox("FIRMAS DE RESPONSABILIDAD")
        h5 = QHBoxLayout(sec5)
        v_tec = QVBoxLayout()
        v_tec.addWidget(QLabel("<b>Evaluó / Técnico Responsable</b>"))
        self.le_tec_nombre = QLineEdit()
        self.le_tec_nombre.setPlaceholderText("Nombre del Técnico")
        self.le_tec_puesto = QLineEdit("Técnico de Servicio / Laboratorio")
        v_tec.addWidget(QLabel("Nombre:"))
        v_tec.addWidget(self.le_tec_nombre)
        v_tec.addWidget(QLabel("Puesto:"))
        v_tec.addWidget(self.le_tec_puesto)
        self.canvas_tec = DrawingCanvas("Firma del Técnico Responsable", self)
        v_tec.addWidget(self.canvas_tec)
        btn_clr_tec = QPushButton("Limpiar firma técnico")
        btn_clr_tec.clicked.connect(self.canvas_tec.clear)
        v_tec.addWidget(btn_clr_tec)
        h5.addLayout(v_tec, 1)

        v_cli = QVBoxLayout()
        v_cli.addWidget(QLabel("<b>Recibió / Almacén o Cliente (Opcional en Stock)</b>"))
        self.le_cli_nombre = QLineEdit()
        self.le_cli_nombre.setPlaceholderText("Nombre de quien recibe (opcional)")
        self.le_cli_puesto = QLineEdit()
        self.le_cli_puesto.setPlaceholderText("Puesto / Almacén o Cliente")
        v_cli.addWidget(QLabel("Nombre:"))
        v_cli.addWidget(self.le_cli_nombre)
        v_cli.addWidget(QLabel("Puesto:"))
        v_cli.addWidget(self.le_cli_puesto)
        self.canvas_cli = DrawingCanvas("Firma Recibió / Almacén o Cliente", self)
        v_cli.addWidget(self.canvas_cli)
        btn_clr_cli = QPushButton("Limpiar firma recibido")
        btn_clr_cli.clicked.connect(self.canvas_cli.clear)
        v_cli.addWidget(btn_clr_cli)
        h5.addLayout(v_cli, 1)
        bl.addWidget(sec5)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        ftr = QFrame()
        ftr.setObjectName("osocc_ftr")
        ftr.setProperty("stickyFooter", True)
        fl = QHBoxLayout(ftr)
        fl.setContentsMargins(18, 10, 18, 10)
        btn_preview = QPushButton("Vista Previa PDF (Sin Firma)")
        btn_preview.setProperty("variant", "secondary")
        btn_preview.clicked.connect(self._on_vista_previa_sin_firma)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Finalizar y Generar PDF Oficial (OSOCC)")
        btn_save.setProperty("variant", "primary")
        btn_save.clicked.connect(self._on_guardar)
        fl.addStretch(1)
        fl.addWidget(btn_preview)
        fl.addWidget(btn_cancel)
        fl.addWidget(btn_save)
        root.addWidget(ftr)

    def _on_destino_changed(self, text: str) -> None:
        if "Stock" in text and not self.le_cliente.text().strip():
            self.le_cliente.setText("Stock / Taller Básculas PESA")

    def _populate_initial_values(self) -> None:
        d = self._os_data
        dt = {}
        raw_dt = d.get("datos_tecnicos_json")
        if raw_dt:
            try:
                dt = json.loads(raw_dt) if isinstance(raw_dt, str) else dict(raw_dt)
            except Exception:
                dt = {}

        self.le_ref_orden.setText(str(dt.get("orden_referencia") or d.get("orden_referencia") or ""))
        cli = str(d.get("cliente") or dt.get("cliente_destino") or dt.get("cliente") or d.get("ubicacion") or "").strip()
        if not cli or cli.lower() in ("none", "null", "--"):
            cli = "Stock / Taller Básculas PESA"
        self.le_cliente.setText(cli)

        destino_str = str(dt.get("destino_celda") or d.get("destino_celda") or "").strip().upper()
        if "CLI" in destino_str or (cli and not any(k in cli.lower() for k in ("stock", "taller", "laboratorio", "básculas pesa", "basculas pesa"))):
            self.cmb_destino.setCurrentText("Cliente")
        else:
            self.cmb_destino.setCurrentText("Stock / Laboratorio Interno")

        _, self._celdas = normalizar_osocc_payload({**dt, **d, "datos_tecnicos_json": dt})
        if not self._celdas:
            self._celdas = [crear_celda_osocc(1)]
        self._celda_idx = 0

        if self._celdas:
            c0 = self._celdas[0]
            self.le_base_marca.setText(str(c0.get("marca") or ""))
            self.le_base_modelo.setText(str(c0.get("modelo") or ""))
            self.le_base_capacidad.setText(str(c0.get("capacidad") or ""))
            idx_bu = self.cmb_base_unidad.findText(str(c0.get("unidad_capacidad") or "kg"), Qt.MatchFlag.MatchFixedString)
            if idx_bu >= 0:
                self.cmb_base_unidad.setCurrentIndex(idx_bu)

        self.le_sensibilidad.setText(str(dt.get("sensibilidad_nominal") or d.get("sensibilidad_nominal") or ""))
        self.le_resistencia_nom.setText(str(dt.get("resistencia_nominal") or d.get("resistencia_nominal") or ""))
        cables = dt.get("configuracion_cables")
        if isinstance(cables, dict):
            self.le_cable_exc_pos.setText(str(cables.get("exc_pos") or "Rojo"))
            self.le_cable_exc_neg.setText(str(cables.get("exc_neg") or "Negro"))
            self.le_cable_sig_pos.setText(str(cables.get("sig_pos") or "Verde"))
            self.le_cable_sig_neg.setText(str(cables.get("sig_neg") or "Blanco"))
            self.le_cable_blindaje.setText(str(cables.get("blindaje") or "Malla"))
            idx_s = self.cmb_cable_sense.findText(str(cables.get("sense") or "No"), Qt.MatchFlag.MatchFixedString)
            if idx_s >= 0:
                self.cmb_cable_sense.setCurrentIndex(idx_s)

        insp = dt.get("inspeccion_fisica_celda")
        if isinstance(insp, dict):
            for k, (cmb, le_o) in self._sec2_widgets.items():
                iv = insp.get(k)
                if isinstance(iv, dict):
                    i_e = cmb.findText(str(iv.get("estado") or "B"), Qt.MatchFlag.MatchFixedString)
                    if i_e >= 0:
                        cmb.setCurrentIndex(i_e)
                    le_o.setText(str(iv.get("obs") or ""))

        self.txt_observaciones.setPlainText(
            str(dt.get("observaciones_diagnostico") or d.get("observaciones") or "")
        )
        self.le_tec_nombre.setText(str(d.get("tecnico") or dt.get("tecnico_nombre") or ""))
        self.le_cli_nombre.setText(str(d.get("firma_cliente_nombre") or dt.get("nombre_ing") or ""))
        self.le_cli_puesto.setText(str(dt.get("puesto_ing") or ""))

        dict_val = str(dt.get("dictamen_celda") or dt.get("dictamen") or "OPERATIVA").strip().upper()
        if dict_val in self._dictamen_radios:
            self._dictamen_radios[dict_val].setChecked(True)

        self._rebuild_celda_chips()
        self._load_celda_en_ui(0)

    def _commit_celda_actual(self) -> None:
        if self._loading_celda or not (0 <= self._celda_idx < len(self._celdas)):
            return
        cel = self._celdas[self._celda_idx]
        cel["numero"] = self._celda_idx + 1
        cel["marca"] = self.le_marca.text().strip()
        cel["modelo"] = self.le_modelo.text().strip()
        cel["numero_serie"] = self.le_serie.text().strip()
        cel["capacidad"] = self.le_capacidad.text().strip()
        cel["unidad_capacidad"] = self.cmb_unidad_cap.currentText()
        cel["estado"] = self.cmb_estado_celda.currentText()
        cel["observacion"] = self.le_obs_celda.text().strip()
        lect = dict(cel.get("lecturas") or {})
        for key, (le_v, _cmb_e) in self._sec3_widgets.items():
            lect[key] = le_v.text().strip()
        cel["lecturas"] = lect

    def _load_celda_en_ui(self, idx: int) -> None:
        if not (0 <= idx < len(self._celdas)):
            return
        self._loading_celda = True
        try:
            self._celda_idx = idx
            cel = self._celdas[idx]
            self.le_marca.setText(str(cel.get("marca") or ""))
            self.le_modelo.setText(str(cel.get("modelo") or ""))
            self.le_serie.setText(str(cel.get("numero_serie") or ""))
            self.le_capacidad.setText(str(cel.get("capacidad") or ""))
            idx_u = self.cmb_unidad_cap.findText(str(cel.get("unidad_capacidad") or "kg"), Qt.MatchFlag.MatchFixedString)
            self.cmb_unidad_cap.setCurrentIndex(max(0, idx_u))
            idx_e = self.cmb_estado_celda.findText(str(cel.get("estado") or "OK"), Qt.MatchFlag.MatchFixedString)
            self.cmb_estado_celda.setCurrentIndex(max(0, idx_e))
            self.le_obs_celda.setText(str(cel.get("observacion") or ""))

            lect = cel.get("lecturas") or {}
            for p in OSOCC_PARAMETROS_ELECTRICOS:
                k = p["key_py"]
                if k in self._sec3_widgets:
                    le_v, cmb_est = self._sec3_widgets[k]
                    le_v.setText(extraer_lectura_param(lect, p))
                    if str(cel.get("estado") or "OK").upper() == "FALLA":
                        cmb_est.setCurrentIndex(1)
                    else:
                        cmb_est.setCurrentIndex(0)

            es_multi = len(self._celdas) > 1
            self._sec1_box.setTitle(
                f"SECCIÓN 1. IDENTIFICACIÓN Y ESTADO DE CELDA C-{idx + 1} DE {len(self._celdas)}"
            )
            self._sec3_box.setTitle(
                f"LECTURAS ELÉCTRICAS (OHMS / mV) — CELDA C-{idx + 1}"
            )
            self._w_unitario_extra.setVisible(not es_multi)
            self._sec2_box.setVisible(not es_multi)
            self._w_dictamen_global.setVisible(not es_multi)
            self._frame_acelerador.setVisible(es_multi)
            self.btn_del_celda.setEnabled(es_multi)
            self.btn_add_celda.setEnabled(len(self._celdas) < MAX_CELDAS_OSOCC)
            self._hdr_badge.setText(
                f"OSOCC ({len(self._celdas)} CELDAS)" if es_multi else "OSOCC DIGITAL (1 CELDA)"
            )
            self._refresh_progreso_y_chips()
        finally:
            self._loading_celda = False

    def _refresh_progreso_y_chips(self) -> None:
        n = len(self._celdas)
        comp = sum(1 for c in self._celdas if _celda_completa(c))
        if n == 1:
            self.lbl_progreso_celdas.setText(f"Diagnóstico de 1 Celda — {comp}/1 completa")
        else:
            self.lbl_progreso_celdas.setText(f"Diagnóstico de {n} Celdas — {comp}/{n} completas")
        for idx, btn in enumerate(self._celda_btns):
            if idx >= len(self._celdas):
                continue
            cel = self._celdas[idx]
            mark = " [OK]" if _celda_completa(cel) else ""
            fail_tag = " (!)" if str(cel.get("estado") or "").upper() == "FALLA" else ""
            btn.setText(f"C-{idx + 1}{mark}{fail_tag}")
            btn.setProperty("selected", idx == self._celda_idx)
            btn.setProperty("variant", "primary" if idx == self._celda_idx else "secondary")
            repolish_widget(btn)

    def _rebuild_celda_chips(self) -> None:
        for b in self._celda_btns:
            b.setParent(None)
            b.deleteLater()
        self._celda_btns.clear()
        while self._chips_lay.count() > 0:
            item = self._chips_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for idx in range(len(self._celdas)):
            btn = QPushButton(f"C-{idx + 1}")
            btn.setMinimumHeight(30)
            btn.clicked.connect(lambda _chk=False, i=idx: self._on_select_celda(i))
            self._celda_btns.append(btn)
            self._chips_lay.addWidget(btn)
        self._chips_lay.addStretch(1)
        self._refresh_progreso_y_chips()

    def _on_select_celda(self, idx: int) -> None:
        if idx == self._celda_idx:
            return
        self._commit_celda_actual()
        self._load_celda_en_ui(idx)

    def _on_agregar_celda(self) -> None:
        if len(self._celdas) >= MAX_CELDAS_OSOCC:
            return
        self._commit_celda_actual()
        nuevo_num = len(self._celdas) + 1
        nueva = crear_celda_osocc(
            numero=nuevo_num,
            marca=self.le_base_marca.text().strip(),
            modelo=self.le_base_modelo.text().strip(),
            capacidad=self.le_base_capacidad.text().strip(),
            unidad_capacidad=self.cmb_base_unidad.currentText(),
        )
        self._celdas.append(nueva)
        self._rebuild_celda_chips()
        self._load_celda_en_ui(len(self._celdas) - 1)

    def _on_quitar_ultima_celda(self) -> None:
        if len(self._celdas) <= 1:
            return
        self._commit_celda_actual()
        ultima = self._celdas[-1]
        tiene_datos = bool(
            str(ultima.get("numero_serie") or "").strip()
            or str(ultima.get("observacion") or "").strip()
            or any(str(v or "").strip() for v in (ultima.get("lecturas") or {}).values())
        )
        if tiene_datos:
            resp = QMessageBox.question(
                self,
                "Quitar última celda",
                f"La celda C-{len(self._celdas)} tiene datos capturados. ¿Seguro que deseas eliminarla?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if resp != QMessageBox.StandardButton.Yes:
                return
        self._celdas.pop()
        if self._celda_idx >= len(self._celdas):
            self._celda_idx = len(self._celdas) - 1
        self._rebuild_celda_chips()
        self._load_celda_en_ui(self._celda_idx)

    def _on_aplicar_a_todas(self) -> None:
        """Aplica Marca, Modelo y Capacidad base a las N celdas sin borrar N/S ni lecturas."""
        self._commit_celda_actual()
        aplicar_datos_base_celdas(
            self._celdas,
            marca=self.le_base_marca.text().strip(),
            modelo=self.le_base_modelo.text().strip(),
            capacidad=self.le_base_capacidad.text().strip(),
            unidad_capacidad=self.cmb_base_unidad.currentText(),
        )
        self._load_celda_en_ui(self._celda_idx)

    def _build_payload(self, modo_preview_sin_firma: bool = False) -> dict:
        self._commit_celda_actual()
        celdas_copy = copy.deepcopy(self._celdas)
        n_celdas = len(celdas_copy)
        c0 = celdas_copy[0] if celdas_copy else crear_celda_osocc(1)

        insp_map = {}
        for key, (cmb, le_obs) in self._sec2_widgets.items():
            insp_map[key] = {"estado": cmb.currentText(), "obs": le_obs.text().strip()}

        meds_map = {}
        for key, (le_val, cmb_est) in self._sec3_widgets.items():
            meds_map[key] = {"valor": le_val.text().strip(), "estado": cmb_est.currentText()}

        dictamen_sel = "OPERATIVA"
        for code, rb in self._dictamen_radios.items():
            if rb.isChecked():
                dictamen_sel = code
                break

        firma_tec_b64 = self.canvas_tec.to_base64_png() if not self.canvas_tec.is_empty() else ""
        firma_cli_b64 = "" if modo_preview_sin_firma else (self.canvas_cli.to_base64_png() if not self.canvas_cli.is_empty() else "")
        obs_txt = self.txt_observaciones.toPlainText().strip()
        destino_val = "CLIENTE" if self.cmb_destino.currentText() == "Cliente" else "STOCK"
        cliente_txt = self.le_cliente.text().strip() or "Stock / Taller Básculas PESA"

        return {
            "folio_os": self._folio,
            "folio": self._folio,
            "tipo_documento": "OSOCC",
            "tipo_servicio": "Observaciones Celda",
            "osocc_digital": True,
            "modalidad": "DIGITAL",
            "estado": "EN_PROCESO" if modo_preview_sin_firma else "COMPLETADA",
            "fecha": datetime.now().strftime("%Y-%m-%d"),
            "orden_referencia": self.le_ref_orden.text().strip(),
            "destino_celda": destino_val,
            "cliente": cliente_txt,
            "cliente_destino": cliente_txt,
            "ubicacion": cliente_txt,
            "cantidad_celdas": n_celdas,
            "celdas": celdas_copy,
            "celdas_json": json.dumps(celdas_copy, ensure_ascii=False),
            "marca": c0.get("marca") or "",
            "modelo": c0.get("modelo") or "",
            "ns": c0.get("numero_serie") or "",
            "alcance_max": c0.get("capacidad") or "",
            "capacidad_maxima": c0.get("capacidad") or "",
            "unidad_capacidad": c0.get("unidad_capacidad") or "kg",
            "sensibilidad_nominal": self.le_sensibilidad.text().strip(),
            "resistencia_nominal": self.le_resistencia_nom.text().strip(),
            "configuracion_cables": {
                "exc_pos": self.le_cable_exc_pos.text().strip() or "Rojo",
                "exc_neg": self.le_cable_exc_neg.text().strip() or "Negro",
                "sig_pos": self.le_cable_sig_pos.text().strip() or "Verde",
                "sig_neg": self.le_cable_sig_neg.text().strip() or "Blanco",
                "blindaje": self.le_cable_blindaje.text().strip() or "Malla",
                "sense": self.cmb_cable_sense.currentText(),
            },
            "inspeccion_fisica_celda": insp_map,
            "mediciones_electricas_celda": meds_map,
            "observaciones_diagnostico": obs_txt,
            "observaciones": obs_txt,
            "dictamen_celda": dictamen_sel,
            "dictamen": dictamen_sel,
            "tecnico_nombre": self.le_tec_nombre.text().strip(),
            "puesto_tecnico": self.le_tec_puesto.text().strip(),
            "nombre_ing": "" if modo_preview_sin_firma else self.le_cli_nombre.text().strip(),
            "firma_cliente_nombre": "" if modo_preview_sin_firma else self.le_cli_nombre.text().strip(),
            "puesto_ing": "" if modo_preview_sin_firma else self.le_cli_puesto.text().strip(),
            "firma_tecnico": firma_tec_b64,
            "firma_cliente": firma_cli_b64,
            "modo_preview_sin_firma": modo_preview_sin_firma,
        }

    def _on_vista_previa_sin_firma(self) -> None:
        """Genera y abre una vista previa temporal del PDF OSOCC SIN firma del cliente y sin cerrar la orden."""
        import os as _os
        import subprocess
        import sys
        import tempfile

        try:
            payload = self._build_payload(modo_preview_sin_firma=True)
            tmp_dir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            from services.folio_2027_service import sanitizar_folio_archivo
            preview_path = str(tmp_dir / f"{sanitizar_folio_archivo(self._folio)}_PREVIEW_SIN_FIRMA.pdf")
            from services.os_pdf_generator import osocc_pdf_generator

            out_path = osocc_pdf_generator.generate(
                payload,
                output_path=preview_path,
                force=True,
                calca=False,
                modo_preview_sin_firma=True,
            )
            if out_path and Path(out_path).exists():
                if sys.platform == "win32":
                    _os.startfile(out_path)
                elif sys.platform == "darwin":
                    subprocess.run(["open", out_path], check=False)
                else:
                    subprocess.run(["xdg-open", out_path], check=False)
        except Exception as exc_p:
            QMessageBox.warning(self, "Vista Previa", f"No se pudo generar la vista previa OSOCC:\n{exc_p}")

    def _on_guardar(self) -> None:
        payload = self._build_payload(modo_preview_sin_firma=False)
        obs_txt = payload["observaciones"]

        try:
            from services.os_pdf_generator import osocc_pdf_generator

            pdf_path = osocc_pdf_generator.generate(payload, force=True, calca=False)
        except Exception as exc:
            QMessageBox.critical(self, "Error PDF", f"No se pudo generar el PDF OSOCC:\n{exc}")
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
                        try:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET estado = 'COMPLETADA',
                                    estatus = 'Cerrado',
                                    tipo_documento = 'OSOCC',
                                    tipo_servicio = 'Observaciones Celda',
                                    marca = %s,
                                    modelo = %s,
                                    ns = %s,
                                    ubicacion = %s,
                                    observaciones = %s,
                                    firma_cliente_nombre = %s,
                                    firma_tecnico = COALESCE(NULLIF(%s, ''), firma_tecnico),
                                    firma_tecnico_b64 = COALESCE(NULLIF(%s, ''), firma_tecnico_b64),
                                    firma_cliente = COALESCE(NULLIF(%s, ''), firma_cliente),
                                    firma_cliente_b64 = COALESCE(NULLIF(%s, ''), firma_cliente_b64),
                                    cantidad_celdas = %s,
                                    celdas_json = %s,
                                    datos_tecnicos_json = %s,
                                    pdf_path = %s,
                                    pdf_b64 = COALESCE(NULLIF(%s, ''), pdf_b64),
                                    pdf_base64 = COALESCE(NULLIF(%s, ''), pdf_base64),
                                    pdf_generado = TRUE,
                                    has_pdf = TRUE,
                                    fecha_cierre = NOW(),
                                    pdf_version = COALESCE(pdf_version, 1) + 1,
                                    updated_at = NOW()
                                WHERE folio_os = %s
                                """,
                                (
                                    payload["marca"],
                                    payload["modelo"],
                                    payload["ns"],
                                    payload["ubicacion"],
                                    obs_txt,
                                    payload["nombre_ing"],
                                    payload["firma_tecnico"],
                                    payload["firma_tecnico"],
                                    payload["firma_cliente"],
                                    payload["firma_cliente"],
                                    int(payload["cantidad_celdas"]),
                                    payload["celdas_json"],
                                    json.dumps(payload, ensure_ascii=False),
                                    pdf_path,
                                    pdf_b64,
                                    pdf_b64,
                                    self._folio,
                                ),
                            )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET estado = 'COMPLETADA',
                                    estatus = 'Cerrado',
                                    tipo_documento = 'OSOCC',
                                    tipo_servicio = 'Observaciones Celda',
                                    marca = %s,
                                    modelo = %s,
                                    ns = %s,
                                    ubicacion = %s,
                                    observaciones = %s,
                                    firma_cliente_nombre = %s,
                                    datos_tecnicos_json = %s,
                                    pdf_path = %s,
                                    pdf_b64 = COALESCE(NULLIF(%s, ''), pdf_b64),
                                    pdf_generado = TRUE,
                                    updated_at = NOW()
                                WHERE folio_os = %s
                                """,
                                (
                                    payload["marca"],
                                    payload["modelo"],
                                    payload["ns"],
                                    payload["ubicacion"],
                                    obs_txt,
                                    payload["nombre_ing"],
                                    json.dumps(payload, ensure_ascii=False),
                                    pdf_path,
                                    pdf_b64,
                                    self._folio,
                                ),
                            )
            except Exception as exc:
                logger.warning("No se pudo actualizar ordenes_servicio para %s: %s", self._folio, exc)

        try:
            from services.equipo_service import EquipoDesktopRepo
            EquipoDesktopRepo.sincronizar_folio_bg(self._folio)
        except Exception:
            pass

        self.captura_guardada.emit()
        self.servicio_completado.emit(self._folio)
        QMessageBox.information(
            self,
            "Formato OSOCC Generado",
            f"El Formato de Diagnóstico y Revisión de Celdas ({self._folio}) se guardó correctamente.\n\nPDF: {pdf_path}",
        )
        self.accept()
