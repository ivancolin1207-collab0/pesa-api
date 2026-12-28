"""
captura_digital_dialog.py — Dialogo de Captura Metrologica Digital Interactiva
Servicios PESA v2.3
"""
from __future__ import annotations
from datetime import date, datetime
import json, logging, os, sys, subprocess, base64
from typing import Optional
from services.metrology import formatear_division_minima
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTextEdit, QComboBox, QScrollArea, QWidget,
    QFrame, QFormLayout, QGroupBox, QCheckBox, QMessageBox, QSpinBox,
    QCompleter, QTabWidget, QDateEdit,
)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer, QStringListModel, QThread, QDate

logger = logging.getLogger(__name__)

class CapturaSaveWorker(QThread):
    finished_ok = pyqtSignal(str) # pdf_path
    finished_err = pyqtSignal(str)

    def __init__(self, dialog_ref, os_data_pdf, rep_rows, exc_rows, exac_rows, tecnico_exec, firma_tecnico_b64, datos_json, obs_text, nuevo_estado):
        super().__init__()
        self.dialog = dialog_ref
        self.os_data_pdf = os_data_pdf
        self.rep_rows = rep_rows
        self.exc_rows = exc_rows
        self.exac_rows = exac_rows
        self.tecnico_exec = tecnico_exec
        self.firma_tecnico_b64 = firma_tecnico_b64
        self.datos_json = datos_json
        self.obs_text = obs_text
        self.nuevo_estado = nuevo_estado

    def run(self):
        try:
            self.dialog._persistir_en_bd(self.datos_json, self.obs_text, self.nuevo_estado)
            pdf_path = self.dialog._generar_pdf(
                self.os_data_pdf, self.rep_rows, self.exc_rows, self.exac_rows, self.tecnico_exec,
                firma_tecnico_b64=self.firma_tecnico_b64,
            )
            if pdf_path and os.path.exists(pdf_path):
                self.dialog._persistir_pdf_en_bd(pdf_path)
            self.finished_ok.emit(pdf_path or "")
        except Exception as e:
            self.finished_err.emit(str(e))


try:
    from database.connection import db_pool as _db_pool
    _DEPS_OK = True
except ImportError:
    _db_pool = None
    _DEPS_OK = False

# Import a nivel de módulo para que PyInstaller lo rastree correctamente
try:
    from ui.widgets.pruebas_metrologicas import PruebasMetrologicasWidget as _PruebasMetrologicasWidget
    _PRUEBAS_OK = True
except Exception as _pruebas_import_err:
    _PruebasMetrologicasWidget = None
    _PRUEBAS_OK = False
    logger = logging.getLogger(__name__)
    logger.warning("PruebasMetrologicasWidget no disponible: %s", _pruebas_import_err)

_BTN_PRIMARY = """
QPushButton {
    background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px;
    font-size: 10pt; font-weight: 700; padding: 10px 28px; min-height: 38px;
}
QPushButton:hover { background: #A60D26; }
"""
_BTN_SECONDARY = ""


class CapturaDigitalDialog(QDialog):
    """Ventana modal de captura digital metrologica."""

    captura_guardada = pyqtSignal()

    def __init__(self, os_id: int = 0, folio: str = "", orden_data: dict = None, parent=None) -> None:
        if isinstance(os_id, dict) and orden_data is None:
            orden_data = os_id
            os_id = int(orden_data.get("id") or orden_data.get("os_id") or 0)
            folio = folio or str(orden_data.get("folio_os") or orden_data.get("folio") or "")
        if isinstance(parent, dict) and orden_data is None:
            orden_data = parent
            parent = None
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._os_id  = os_id
        self._folio  = folio
        self._os_data: dict = orden_data if isinstance(orden_data, dict) else {}
        self._datos_json_previos: dict = {}
        self._motivo_no_aplica: str = ""   # subtipo elegido cuando aplica_excentricidad=False
        self._pruebas_widget = None

        self.setWindowTitle(f"Captura Digital — {folio}")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 980, 660)
        except Exception:
            self.setMinimumSize(840, 600)
        self.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.WindowCloseButtonHint |
            Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setProperty("canvas", True)
        self._setup_ui()
        if self._os_data and (not _DEPS_OK or _db_pool is None or not self._os_id):
            self._load_os_from_dict(self._os_data)
        else:
            QTimer.singleShot(0, self._load_os_data)

    # ── Setup UI ─────────────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Barra superior (Encabezado oscuro) ──
        self._top_bar = QFrame()
        self._top_bar.setObjectName("cap_top_bar")
        self._top_bar.setFixedHeight(70)
        self._top_bar.setStyleSheet("""
            QFrame#cap_top_bar { background: #111827; border-bottom: 2px solid #C8102E; }
            QFrame#cap_top_bar QLabel { border: none; background: transparent; color: #FFFFFF; font-weight: 700; font-size: 14px; }
        """)
        tb_lay = QHBoxLayout(self._top_bar)
        tb_lay.setContentsMargins(20, 0, 20, 0)
        self._lbl_folio_top = QLabel(self._folio)
        self._lbl_folio_top.setStyleSheet("color: #E63946; font-size: 16px; font-weight: 800;")
        tb_lay.addWidget(QLabel("Folio:"))
        tb_lay.addWidget(self._lbl_folio_top)
        
        self._lbl_cliente_top = QLabel(self._os_data.get('cliente', ''))
        tb_lay.addWidget(QLabel(" | Cliente:"))
        tb_lay.addWidget(self._lbl_cliente_top)
        
        self._lbl_sucursal_top = QLabel(self._os_data.get('sucursal', ''))
        tb_lay.addWidget(QLabel(" | Sucursal:"))
        tb_lay.addWidget(self._lbl_sucursal_top)
        tb_lay.addStretch()
        root.addWidget(self._top_bar)

        # ── Pestañas horizontales ──
        self._tabs = QTabWidget()

        # PESTAÑA 1: INSTRUMENTO
        self._w_inst = QWidget()
        self._w_inst_lay = QVBoxLayout(self._w_inst)
        self._w_inst_lay.setContentsMargins(20, 20, 20, 20)
        
        scroll_inst = QScrollArea()
        scroll_inst.setWidgetResizable(True)
        scroll_inst.setFrameShape(QFrame.Shape.NoFrame)
        scroll_inst.setStyleSheet("background: transparent;")
        cont_inst = QWidget()
        cl_inst = QVBoxLayout(cont_inst)
        self._grp_header = self._build_header_section()
        self._grp_instrumento = self._build_instrumento_section()
        cl_inst.addWidget(self._grp_header)
        cl_inst.addWidget(self._grp_instrumento)
        cl_inst.addStretch()
        scroll_inst.setWidget(cont_inst)
        self._w_inst_lay.addWidget(scroll_inst)
        self._tabs.addTab(self._w_inst, "1. INSTRUMENTO")

        # PESTAÑAS 2, 3, 4
        self._pruebas_widget = _PruebasMetrologicasWidget(parent=self, orden_data=self._os_data)
        
        self._w_rep = QWidget()
        self._w_rep_lay = QVBoxLayout(self._w_rep)
        self._w_rep_lay.addWidget(self._pruebas_widget.repetibilidad_widget)
        self._tabs.addTab(self._w_rep, "2. REPETIBILIDAD")

        self._w_exc = QWidget()
        self._w_exc_lay = QVBoxLayout(self._w_exc)
        self._w_exc_lay.addWidget(self._pruebas_widget.excentricidad_widget)
        self._tabs.addTab(self._w_exc, "3. EXCENTRICIDAD")

        self._w_exac = QWidget()
        self._w_exac_lay = QVBoxLayout(self._w_exac)
        self._w_exac_lay.addWidget(self._pruebas_widget.exactitud_widget)
        self._tabs.addTab(self._w_exac, "4. EXACTITUD")

        # PESTAÑA 5: CIERRE Y FIRMAS
        self._w_cierre = QWidget()
        self._w_cierre_lay = QVBoxLayout(self._w_cierre)
        self._w_cierre_lay.setContentsMargins(20, 20, 20, 20)
        
        scroll_cierre = QScrollArea()
        scroll_cierre.setWidgetResizable(True)
        scroll_cierre.setFrameShape(QFrame.Shape.NoFrame)
        scroll_cierre.setStyleSheet("background: transparent;")
        cont_cierre = QWidget()
        cl_cierre = QVBoxLayout(cont_cierre)
        self._grp_obs = self._build_obs_section()
        self._grp_firma = self._build_firma_section()
        cl_cierre.addWidget(self._grp_obs)
        cl_cierre.addWidget(self._grp_firma)
        cl_cierre.addStretch()
        scroll_cierre.setWidget(cont_cierre)
        self._w_cierre_lay.addWidget(scroll_cierre)
        self._tabs.addTab(self._w_cierre, "5. CIERRE Y FIRMAS")

        root.addWidget(self._tabs, 1)
        root.addWidget(self._build_button_bar())

    def _ro_field(self, text: str) -> QLineEdit:
        le = QLineEdit(text)
        le.setReadOnly(True)
        return le

    def _input_field(self, placeholder: str = "") -> QLineEdit:
        le = QLineEdit()
        le.setPlaceholderText(placeholder)
        return le

    def _build_header_section(self) -> QGroupBox:
        grp = QGroupBox("INFORMACION DE LA ORDEN")
        form = QFormLayout(grp)
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._lbl_folio    = self._ro_field(self._folio)
        self._dte_fecha_servicio = QDateEdit()
        self._dte_fecha_servicio.setCalendarPopup(True)
        self._dte_fecha_servicio.setDisplayFormat("yyyy-MM-dd")
        self._dte_fecha_servicio.setFixedHeight(32)
        self._dte_fecha_servicio.setDate(QDate.currentDate())
        self._lbl_fecha_conclusion = self._ro_field("Pendiente de firma")
        self._lbl_cliente  = self._ro_field(self._os_data.get('cliente', ''))
        self._lbl_sucursal = self._ro_field(self._os_data.get('sucursal', ''))
        self._lbl_tecnico  = self._ro_field(self._os_data.get('tecnico', ''))
        self._lbl_tipo_srv = self._ro_field(self._os_data.get('tipo_servicio', ''))
        
        tipo_equipo_str = f"{self._os_data.get('tipo_instrumento', '')} - {self._os_data.get('marca', '')} {self._os_data.get('modelo', '')}".strip(" -")
        self._lbl_tipo_ins = self._ro_field(tipo_equipo_str if tipo_equipo_str else "Captura manual en campo")
        
        for label, widget in [
            ("Folio OS:", self._lbl_folio),
            ("Fecha de Servicio:", self._dte_fecha_servicio),
            ("Fecha de Conclusión:", self._lbl_fecha_conclusion),
            ("Cliente:", self._lbl_cliente),
            ("Sucursal / Planta:", self._lbl_sucursal),
            ("Tecnico asignado:", self._lbl_tecnico),
            ("Tipo de servicio:", self._lbl_tipo_srv),
            ("Tipo de equipo:", self._lbl_tipo_ins),
        ]:
            lbl = QLabel(label)
            lbl.setProperty("role", "fieldLabel")
            form.addRow(lbl, widget)
        return grp

    def _build_instrumento_section(self) -> QGroupBox:
        grp = QGroupBox("DATOS DEL INSTRUMENTO / BÁSCULA")
        lay = QVBoxLayout(grp)
        lay.setSpacing(10)

        # Fila 1
        row1 = QHBoxLayout()
        
        self._cmb_tipo_inst = QComboBox()
        self._cmb_tipo_inst.addItems([
            "",
            "Báscula camionera",
            "Báscula de plataforma",
            "Báscula de tolva / tanque",
            "Balanza analítica / precisión",
            "Báscula colgante",
            "Báscula de ferrocarril",
            "Otro"
        ])
        
        tipo_inst = self._os_data.get('tipo_instrumento')
        if tipo_inst:
            index = self._cmb_tipo_inst.findText(tipo_inst, Qt.MatchFlag.MatchFixedString)
            if index >= 0:
                self._cmb_tipo_inst.setCurrentIndex(index)
            else:
                self._cmb_tipo_inst.setCurrentText(tipo_inst)
        else:
            self._cmb_tipo_inst.setCurrentIndex(0)
                
        self._le_marca = QLineEdit()
        self._le_modelo = QLineEdit()
        self._le_serie = QLineEdit()
        self._le_id_equipo = QLineEdit()
        
        vl_tipo = QVBoxLayout()
        vl_tipo.addWidget(QLabel("Tipo de Instrumento *"))
        vl_tipo.addWidget(self._cmb_tipo_inst)
        row1.addLayout(vl_tipo)
        
        for lbl_text, widget in [("Marca:", self._le_marca), ("Modelo:", self._le_modelo), 
                                 ("N° de Serie:", self._le_serie), ("ID Equipo:", self._le_id_equipo)]:
            vl = QVBoxLayout()
            vl.addWidget(QLabel(lbl_text))
            vl.addWidget(widget)
            row1.addLayout(vl)
        lay.addLayout(row1)

        # Fila 2: Capacidad | División | UNIDAD | Ubicación
        row2 = QHBoxLayout()
        self._le_capacidad = QLineEdit()
        self._le_capacidad.setPlaceholderText("ej. 500")
        self._le_div_min = QLineEdit()
        self._le_div_min.setPlaceholderText("ej. 0.001")

        # ── Selector de unidad de medida ───────────────────────────────
        self._cmb_unidad = QComboBox()
        self._cmb_unidad.addItems(["kg", "g", "t", "lb"])
        self._cmb_unidad.setCurrentText(self._os_data.get("unidad_medida", "kg") or "kg")
        self._cmb_unidad.setFixedWidth(70)
        self._cmb_unidad.currentTextChanged.connect(self._on_unidad_changed)

        self._le_ubicacion = QLineEdit()

        for lbl_text, widget in [
            ("Capacidad Máx:", self._le_capacidad),
            ("División Mín.:", self._le_div_min),
            ("Unidad:", self._cmb_unidad),
            ("Ubicación en Planta:", self._le_ubicacion),
        ]:
            vl = QVBoxLayout()
            vl.addWidget(QLabel(lbl_text))
            vl.addWidget(widget)
            row2.addLayout(vl)
        lay.addLayout(row2)

        from ui.widgets.intervalos_widget import IntervalosBasculaWidget
        self._w_intervalos = IntervalosBasculaWidget(compact=True)
        self._w_intervalos.set_unit(self._cmb_unidad.currentText() or "kg")
        self._w_intervalos.changed.connect(self._on_intervalos_changed)
        self._le_capacidad.textChanged.connect(lambda: self._w_intervalos.set_base_specs(self._le_capacidad.text(), self._le_div_min.text()))
        self._le_div_min.textChanged.connect(lambda: self._w_intervalos.set_base_specs(self._le_capacidad.text(), self._le_div_min.text()))
        lay.addWidget(self._w_intervalos)

        # Cargar autocomplete histórico después de que el diálogo termine de construirse
        QTimer.singleShot(300, self._load_autocomplete_historico)

        # Fila 3 (Dinámica)
        self._row3 = QHBoxLayout()
        import datetime
        _anio = str(datetime.datetime.now().year)[-2:]
        self._le_num_cca = QLineEdit()
        self._le_num_cca.setPlaceholderText(f"CCA.{_anio}.XXXX")
        if not self._le_num_cca.text():
            self._le_num_cca.setText(f"CCA.{_anio}.")
        self._cmb_inicial = QComboBox()
        self._cmb_inicial.addItems(["", "J", "A", "I"])
        self._le_holo_ant = QLineEdit()
        self._le_holo_nuevo = QLineEdit()
        self._le_dve = QLineEdit()
        self._le_dve.setPlaceholderText(f"DVE.{_anio}.XXXX")
        if not self._le_dve.text():
            self._le_dve.setText(f"DVE.{_anio}.")

        self._w_cca = QWidget()
        l_cca = QHBoxLayout(self._w_cca)
        l_cca.setContentsMargins(0, 0, 0, 0)
        v1 = QVBoxLayout(); v1.addWidget(QLabel("Número de CCA:")); v1.addWidget(self._le_num_cca); l_cca.addLayout(v1)
        v2 = QVBoxLayout(); v2.addWidget(QLabel("Inicial Calibrador:")); v2.addWidget(self._cmb_inicial); l_cca.addLayout(v2)
        
        self._w_holo = QWidget()
        l_holo = QHBoxLayout(self._w_holo)
        l_holo.setContentsMargins(0, 0, 0, 0)
        v3 = QVBoxLayout(); v3.addWidget(QLabel("Holograma Anterior:")); v3.addWidget(self._le_holo_ant); l_holo.addLayout(v3)
        v4 = QVBoxLayout(); v4.addWidget(QLabel("Holograma Nuevo:")); v4.addWidget(self._le_holo_nuevo); l_holo.addLayout(v4)
        v5 = QVBoxLayout(); v5.addWidget(QLabel("DVE:")); v5.addWidget(self._le_dve); l_holo.addLayout(v5)

        self._row3.addWidget(self._w_cca)
        self._row3.addWidget(self._w_holo)
        lay.addLayout(self._row3)

        # Aplicar reglas de visibilidad según tipo de servicio precargado
        tipo_srv = self._os_data.get('tipo_servicio', '').lower()
        if "calibraci" in tipo_srv or "cca" in tipo_srv:
            self._w_holo.hide()
            self._w_cca.show()
        elif "inspecc" in tipo_srv or "verific" in tipo_srv:
            self._w_cca.hide()
            self._w_holo.show()
        else: # Solo Ajuste / Mantenimiento
            self._w_cca.hide()
            self._w_holo.hide()

        # Fila 4: Excentricidad, Tipo Receptor, Funcionamiento, Puntos de Apoyo
        row4 = QHBoxLayout()
        self._cmb_excentricidad = QComboBox()
        self._cmb_excentricidad.addItems(["Sí", "No"])
        self._cmb_receptor = QComboBox()
        self._cmb_receptor.addItems(["Plataforma", "Camionera", "Tolva", "Otro"])
        
        # Nuevos: Funcionamiento y Puntos de Apoyo
        self._cmb_funcionamiento = QComboBox()
        self._cmb_funcionamiento.addItems(["Electrónico", "Mecánico", "Electromecánico"])
        self._spn_puntos_apoyo = QSpinBox()
        self._spn_puntos_apoyo.setRange(1, 12)
        self._spn_puntos_apoyo.setValue(5)  # Por default 5 para plataforma / piso

        v6 = QVBoxLayout(); v6.addWidget(QLabel("¿Aplica Excentricidad?")); v6.addWidget(self._cmb_excentricidad); row4.addLayout(v6)
        v7 = QVBoxLayout(); v7.addWidget(QLabel("Tipo de Receptor:")); v7.addWidget(self._cmb_receptor); row4.addLayout(v7)
        v8 = QVBoxLayout(); v8.addWidget(QLabel("Funcionamiento:")); v8.addWidget(self._cmb_funcionamiento); row4.addLayout(v8)
        v9 = QVBoxLayout(); v9.addWidget(QLabel("Puntos de Apoyo:")); v9.addWidget(self._spn_puntos_apoyo); row4.addLayout(v9)
        row4.addStretch()
        lay.addLayout(row4)
        
        # Conectar div_min para propagar d a las tablas de pruebas
        self._le_div_min.textChanged.connect(self._on_div_min_changed)
        
        self._cmb_excentricidad.currentTextChanged.connect(self._on_excentricidad_changed)
        self._cmb_tipo_inst.currentTextChanged.connect(self._on_tipo_inst_changed)

        return grp

    def _on_intervalos_changed(self) -> None:
        if not hasattr(self, "_w_intervalos"):
            return
        if self._w_intervalos.is_multi_intervalo():
            ok, _err, norm = self._w_intervalos.validate()
            if ok and norm.get("intervalos"):
                self._le_capacidad.blockSignals(True)
                self._le_div_min.blockSignals(True)
                try:
                    self._le_capacidad.setText(str(norm["capacidad_max"]))
                    from services.metrology import formatear_division_minima
                    self._le_div_min.setText(formatear_division_minima(str(norm["division_min"])))
                finally:
                    self._le_capacidad.blockSignals(False)
                    self._le_div_min.blockSignals(False)
                if self._pruebas_widget and hasattr(self._pruebas_widget, "set_intervalos"):
                    self._pruebas_widget.set_intervalos(True, norm["intervalos"])
        elif self._pruebas_widget and hasattr(self._pruebas_widget, "set_intervalos"):
            self._pruebas_widget.set_intervalos(False, [])

    def _on_tipo_inst_changed(self, text: str) -> None:
        """Actualiza automáticamente excentricidad y receptor al cambiar Tipo de Instrumento."""
        t = (text or "").lower()
        self._cmb_excentricidad.setEnabled(True)
        if any(k in t for k in ("colgante", "grúa", "grua", "tolva", "tanque", "silo")):
            self._cmb_excentricidad.setCurrentText("No")
            if "tolva" in t or "tanque" in t or "silo" in t:
                self._cmb_receptor.setCurrentText("Tolva")
            else:
                self._cmb_receptor.setCurrentText("Otro")
        elif t:
            self._cmb_excentricidad.setCurrentText("Sí")
            if "camionera" in t or "ferrocarril" in t:
                self._cmb_receptor.setCurrentText("Camionera")
            else:
                self._cmb_receptor.setCurrentText("Plataforma")

    def _on_div_min_changed(self, text: str) -> None:
        """Propaga d a las tablas de pruebas metrológicas al cambiar División Mín."""
        if not self._pruebas_widget:
            return
        try:
            from services.metrology import parse_d
            d = parse_d(text)
            if d:
                self._pruebas_widget.set_division_minima(d)
        except Exception:
            pass

    def _on_excentricidad_changed(self, text: str) -> None:
        """Cuando se elige 'No', deshabilita la tabla silenciosamente.
        El motivo se infiere automáticamente del tipo de receptor/instrumento
        definido por Logística — SIN interrumpir al técnico con modales."""
        aplica = (text == "Sí")
        # Habilitar/deshabilitar la pestaña de excentricidad en pruebas
        if hasattr(self, '_tabs') and self._tabs.count() > 2:
            self._tabs.setTabEnabled(2, aplica)
        if hasattr(self, '_pruebas_widget') and self._pruebas_widget:
            try:
                if hasattr(self._pruebas_widget, '_tabs') and self._pruebas_widget._tabs.count() > 1:
                    self._pruebas_widget._tabs.setTabEnabled(1, aplica)
            except Exception:
                pass

        if not aplica:
            # Auto-detectar el motivo desde tipo_receptor (sin preguntar al técnico)
            _receptor = ""
            if hasattr(self, '_cmb_receptor'):
                _receptor = self._cmb_receptor.currentText()
            # Mapeo receptor → motivo legible
            _MAPA = {
                "Tolva":     "Tolva",
                "Tanque":    "Tanque",
                "Silo":      "Tolva / Tanque / Silo",
                "Grua":      "Báscula de Grúa / Gancho Dinamométrico",
                "Colgante":  "Báscula de Grúa / Gancho Dinamométrico",
            }
            motivo_auto = next(
                (v for k, v in _MAPA.items() if k.lower() in _receptor.lower()),
                _receptor or "Tolva / Tanque / Silo"
            )
            # Solo actualizar si no hay uno ya guardado explícitamente
            if not self._motivo_no_aplica:
                self._motivo_no_aplica = motivo_auto
        else:
            self._motivo_no_aplica = ""

    def _on_unidad_changed(self, unit: str) -> None:
        """Propaga la unidad de medida a las tablas metrológicas."""
        if self._pruebas_widget and hasattr(self._pruebas_widget, 'set_unidad'):
            self._pruebas_widget.set_unidad(unit)

    def _build_pruebas_section(self) -> QGroupBox:
        grp = QGroupBox("PRUEBAS METROLOGICAS")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)
        if _PRUEBAS_OK and _PruebasMetrologicasWidget is not None:
            self._pruebas_widget = _PruebasMetrologicasWidget()
            lay.addWidget(self._pruebas_widget)
        else:
            lbl_err = QLabel(
                "No se pudo cargar el widget de pruebas metrológicas.\n"
                "Reinicia la aplicación o contacta a soporte PESA."
            )
            lbl_err.setProperty("role", "errorText")
            lbl_err.setWordWrap(True)
            lay.addWidget(lbl_err)
        return grp

    def _build_obs_section(self) -> QGroupBox:
        grp = QGroupBox("OBSERVACIONES Y DICTAMEN")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)
        lbl_obs = QLabel("Observaciones del técnico:")
        lbl_obs.setProperty("role", "fieldLabel")
        lay.addWidget(lbl_obs)
        self._txt_obs = QTextEdit()
        self._txt_obs.setPlaceholderText(
            "Ej. Se realizó ajuste de plataforma. Sensor de celda en buen estado..."
        )
        self._txt_obs.setMinimumHeight(80)
        self._txt_obs.setMaximumHeight(120)
        lay.addWidget(self._txt_obs)
        return grp

    def _build_firma_section(self) -> QGroupBox:
        grp = QGroupBox("CONFIRMACION DEL TECNICO Y CLIENTE")
        form = QFormLayout(grp)
        form.setSpacing(8)
        self._le_tecnico_exec = self._input_field(
            "Cargando nombre del tecnico..."
        )
        # Campo de solo lectura: se auto-rellena del usuario de sesion
        self._le_tecnico_exec.setReadOnly(True)
        lbl = QLabel("Tecnico ejecutor:")
        lbl.setProperty("role", "fieldLabel")
        form.addRow(lbl, self._le_tecnico_exec)

        # ── Campo obligatorio: Nombre de quien recibe / Conforme Cliente ──────
        self._le_cliente_firma = QLineEdit()
        self._le_cliente_firma.setPlaceholderText(
            "Nombre completo del responsable que recibe / firma de conformidad"
        )
        lbl_cli = QLabel("Recibe / Conforme Cliente: *")
        lbl_cli.setProperty("role", "errorText")
        form.addRow(lbl_cli, self._le_cliente_firma)
        return grp

    def _build_button_bar(self) -> QWidget:
        bar = QFrame()
        bar.setProperty("stickyFooter", True)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.clicked.connect(self.reject)

        # Botón Reiniciar Captura
        btn_reset = QPushButton("Reiniciar Captura")
        btn_reset.setProperty("variant", "danger")
        btn_reset.clicked.connect(self._on_reiniciar_captura)

        self._btn_preview = QPushButton("Vista Previa sin Firma")
        self._btn_preview.setProperty("variant", "secondary")
        self._btn_preview.setToolTip(
            "Genera una vista previa temporal del PDF con pruebas y firma del técnico "
            "para revisión del cliente antes de emitir el PDF final."
        )
        self._btn_preview.clicked.connect(self._on_vista_previa_sin_firma)

        self._btn_borrador = QPushButton("Guardar Borrador")
        self._btn_borrador.setProperty("variant", "secondary")
        self._btn_borrador.clicked.connect(self._on_guardar_borrador)

        self._btn_guardar = QPushButton("Guardar y Generar PDF Final")
        self._btn_guardar.setProperty("variant", "primary")
        self._btn_guardar.clicked.connect(self._on_guardar)

        lay.addWidget(btn_cancel)
        lay.addWidget(btn_reset)
        lay.addStretch()
        lay.addWidget(self._btn_preview)
        lay.addWidget(self._btn_borrador)
        lay.addWidget(self._btn_guardar)
        return bar

    # ── Carga de datos ───────────────────────────────────────────────────────

    def _load_os_data(self) -> None:
        if not _DEPS_OK or _db_pool is None or not self._os_id:
            if isinstance(self._os_data, dict) and self._os_data:
                self._load_os_from_dict(self._os_data)
            return
        try:
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            os.folio_os, os.fecha::text,
                            COALESCE(cl.razon_social, ''),
                            COALESCE(
                                NULLIF(
                                    CASE
                                        WHEN suc.nombre_sucursal IS NOT NULL AND suc.direccion IS NOT NULL
                                             AND suc.nombre_sucursal <> suc.direccion
                                             THEN suc.nombre_sucursal || ' — ' || suc.direccion
                                        WHEN suc.direccion IS NOT NULL AND suc.direccion <> ''
                                             THEN suc.direccion
                                        WHEN suc.nombre_sucursal IS NOT NULL AND suc.nombre_sucursal <> ''
                                             THEN suc.nombre_sucursal
                                        ELSE NULL
                                    END,
                                ''),
                                -- Fallback: primera sucursal del cliente
                                NULLIF((
                                    SELECT COALESCE(
                                        NULLIF(s2.direccion, ''),
                                        NULLIF(s2.nombre_sucursal, '')
                                    )
                                    FROM cliente_sucursales s2
                                    WHERE s2.cliente_id = os.id_cliente
                                    ORDER BY s2.id ASC
                                    LIMIT 1
                                ), ''),
                                NULLIF(os.ubicacion, '')
                            ) AS sucursal_completa,
                            COALESCE(tc.nombre_completo, ''),
                            COALESCE(ts.nombre, os.tipo_servicio, ''),
                            COALESCE(ti.nombre, ''),
                            os.estado, os.modalidad,
                            COALESCE(os.datos_tecnicos_json, '{}'),
                            COALESCE(os.observaciones, ''),
                            os.id_tipo_instrumento,
                            os.aplica_excentricidad,
                            COALESCE(os.numero_celdas, 0),
                            COALESCE(CAST(os.id_clase_exactitud AS text), '3'),
                            10,
                            COALESCE(tc.nombre_completo, ''),
                            COALESCE(os.marca, ''),
                            COALESCE(os.modelo, ''),
                            COALESCE(os.es_multi_intervalo, FALSE),
                            os.intervalos_json
                        FROM ordenes_servicio os
                        LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
                        LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                        LEFT JOIN cliente_sucursales suc ON os.sucursal_id = suc.id
                        LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
                        WHERE os.id = %s
                        """,
                        (self._os_id,)
                    )
                    row = cur.fetchone()
                    sucursal_fb = ""
                    fechas_extra = ("", "", False)
                    if row:
                        try:
                            cur.execute(
                                """
                                SELECT COALESCE(os.fecha_servicio, os.fecha::date)::text,
                                       COALESCE(os.fecha_conclusion, os.firmado_at)::text,
                                       (COALESCE(TRIM(os.firma_cliente_b64), '') <> ''
                                        OR os.fecha_conclusion IS NOT NULL
                                        OR os.firmado_at IS NOT NULL)
                                FROM ordenes_servicio os
                                WHERE os.id = %s
                                """,
                                (self._os_id,),
                            )
                            rf_ex = cur.fetchone()
                            if rf_ex:
                                fechas_extra = (
                                    str(rf_ex[0] or ""),
                                    str(rf_ex[1] or ""),
                                    bool(rf_ex[2]),
                                )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                """
                                SELECT os.folio_os, os.fecha::text,
                                       COALESCE(cl.razon_social, ''),
                                       COALESCE(
                                           NULLIF(
                                               CASE
                                                   WHEN suc.nombre_sucursal IS NOT NULL AND suc.direccion IS NOT NULL
                                                        AND suc.nombre_sucursal <> suc.direccion
                                                        THEN suc.nombre_sucursal || ' — ' || suc.direccion
                                                   WHEN suc.direccion IS NOT NULL AND suc.direccion <> ''
                                                        THEN suc.direccion
                                                   WHEN suc.nombre_sucursal IS NOT NULL AND suc.nombre_sucursal <> ''
                                                        THEN suc.nombre_sucursal
                                                   ELSE NULL
                                               END,
                                           ''),
                                           NULLIF(os.ubicacion, '')
                                       ) AS sucursal_completa,
                                       COALESCE(tc.nombre_completo, ''),
                                       COALESCE(ts.nombre, os.tipo_servicio, ''),
                                       COALESCE(ti.nombre, ''),
                                       os.estado, os.modalidad,
                                       COALESCE(os.datos_tecnicos_json, '{}'),
                                       COALESCE(os.observaciones, ''),
                                       os.id_tipo_instrumento,
                                       os.aplica_excentricidad,
                                       COALESCE(os.numero_celdas, 0),
                                       COALESCE(CAST(os.id_clase_exactitud AS text), '3'),
                                       10,
                                       COALESCE(tc.nombre_completo, ''),
                                       COALESCE(os.marca, ''),
                                       COALESCE(os.modelo, ''),
                                       COALESCE(os.es_multi_intervalo, FALSE),
                                       os.intervalos_json
                                FROM ordenes_servicio os
                                LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                                LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
                                LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                                LEFT JOIN cliente_sucursales suc ON os.sucursal_id = suc.id
                                LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
                                WHERE os.id = %s
                                """,
                                (self._os_id,),
                            )
                            row = cur.fetchone()
                    if row and (not row[3] or str(row[3]).strip() in ('', '—', '-')):
                        try:
                            cur.execute(
                                """
                                SELECT COALESCE(
                                    NULLIF(s.direccion, ''),
                                    NULLIF(s.nombre_sucursal, '')
                                )
                                FROM cliente_sucursales s
                                WHERE s.cliente_id = (
                                    SELECT id_cliente FROM ordenes_servicio WHERE id = %s
                                )
                                ORDER BY s.id ASC
                                LIMIT 1
                                """,
                                (self._os_id,)
                            )
                            row2 = cur.fetchone()
                            if row2 and row2[0]:
                                sucursal_fb = row2[0]
                        except Exception as e2:
                            logger.warning("Fallback sucursal BD fallo: %s", e2)
                conn.commit()
            finally:
                _db_pool.release_connection(conn)

            if not row:
                if isinstance(self._os_data, dict) and self._os_data:
                    self._load_os_from_dict(self._os_data)
                return

            (folio, fecha, cliente, sucursal, tecnico, tipo_srv, tipo_ins,
             estado, modalidad, datos_json_str, obs_prev, id_tipo_ins,
             aplica_exc, num_celdas, clase_exactitud, num_puntos,
             tecnico_nombre, marca, modelo, es_mi_db, iv_json_db) = row

            if (not sucursal or str(sucursal).strip() in ('', '—', '-')) and sucursal_fb:
                sucursal = sucursal_fb

            self._folio = folio or self._folio
            f_serv_db, f_conc_db, has_cli_sign = fechas_extra
            prev_data = dict(self._os_data or {})
            try:
                self._datos_json_previos = json.loads(datos_json_str or "{}")
            except (json.JSONDecodeError, TypeError):
                self._datos_json_previos = {}

            fecha_serv_eff = (
                f_serv_db
                or str(self._datos_json_previos.get("fecha_servicio") or "")
                or str(prev_data.get("fecha_servicio") or "")
                or str(fecha or "")
            )
            fecha_conc_eff = (
                f_conc_db
                or str(self._datos_json_previos.get("fecha_conclusion") or self._datos_json_previos.get("firmado_at") or "")
                or str(prev_data.get("fecha_conclusion") or prev_data.get("firmado_at") or "")
            )

            self._os_data = {
                **prev_data,
                "folio_os": folio, "fecha": fecha,
                "fecha_servicio": fecha_serv_eff,
                "fecha_conclusion": fecha_conc_eff,
                "cliente": cliente,
                "sucursal": sucursal, "tecnico": tecnico,
                "tipo_servicio": tipo_srv, "tipo_instrumento": tipo_ins,
                "estado": estado, "modalidad": modalidad,
                "aplica_excentricidad": aplica_exc,
                "num_celdas_camionera": num_celdas,
                "clase_exactitud": clase_exactitud,
                "num_puntos_exactitud": num_puntos or 10,
                "es_multi_intervalo": bool(es_mi_db) or bool(prev_data.get("es_multi_intervalo")),
                "intervalos_json": iv_json_db if iv_json_db is not None else prev_data.get("intervalos_json"),
            }

            self._apply_loaded_os_state(
                folio=folio,
                fecha=fecha,
                fecha_servicio=fecha_serv_eff,
                fecha_conclusion=fecha_conc_eff,
                tiene_firma_cliente=bool(has_cli_sign or fecha_conc_eff),
                cliente=cliente,
                sucursal=sucursal,
                tecnico=tecnico,
                tipo_srv=tipo_srv,
                tipo_ins=tipo_ins,
                obs_prev=obs_prev,
                id_tipo_ins=id_tipo_ins,
                aplica_exc=aplica_exc,
                num_celdas=num_celdas,
                clase_exactitud=clase_exactitud,
                num_puntos=num_puntos,
                tecnico_nombre=tecnico_nombre,
                marca=marca,
                modelo=modelo,
            )

        except Exception as exc:
            if isinstance(self._os_data, dict) and self._os_data:
                logger.warning("CapturaDigitalDialog._load_os_data fallback local por error BD: %s", exc)
                try:
                    self._load_os_from_dict(self._os_data)
                    return
                except Exception:
                    pass
            import traceback
            traceback.print_exc()
            logger.error("CapturaDigitalDialog._load_os_data FALLO: %s", exc)
            # Mostrar al usuario para que no quede en blanco silenciosamente
            try:
                QMessageBox.warning(
                    self, "Error al cargar datos",
                    f"No se pudieron cargar los datos guardados de la orden.\n\nError: {exc}"
                )
            except Exception:
                pass

    def _load_os_from_dict(self, raw_data: dict) -> None:
        """Hidrata el diálogo a partir de un dict recibido sin requerir BD local."""
        data = dict(raw_data or {})
        self._os_data = data
        folio = data.get("folio_os") or data.get("folio") or self._folio or ""
        self._folio = folio or self._folio
        raw_dj = data.get("datos_tecnicos_json") or data.get("datos_json") or {}
        if isinstance(raw_dj, str):
            try:
                self._datos_json_previos = json.loads(raw_dj or "{}")
            except (json.JSONDecodeError, TypeError):
                self._datos_json_previos = {}
        elif isinstance(raw_dj, dict):
            self._datos_json_previos = dict(raw_dj)
        else:
            self._datos_json_previos = {}

        try:
            num_celdas = int(data.get("num_celdas_camionera") or data.get("numero_celdas") or 0)
        except (TypeError, ValueError):
            num_celdas = 0
        try:
            num_puntos = int(data.get("num_puntos_exactitud") or data.get("num_puntos") or 10)
        except (TypeError, ValueError):
            num_puntos = 10

        self._apply_loaded_os_state(
            folio=folio,
            fecha=str(data.get("fecha") or ""),
            fecha_servicio=str(
                data.get("fecha_servicio")
                or self._datos_json_previos.get("fecha_servicio")
                or data.get("fecha")
                or ""
            ),
            fecha_conclusion=str(
                data.get("fecha_conclusion")
                or data.get("firmado_at")
                or self._datos_json_previos.get("fecha_conclusion")
                or self._datos_json_previos.get("firmado_at")
                or ""
            ),
            tiene_firma_cliente=bool(
                data.get("firma_cliente_b64")
                or data.get("fecha_conclusion")
                or data.get("firmado_at")
            ),
            cliente=str(data.get("cliente") or data.get("razon_social") or ""),
            sucursal=str(data.get("sucursal") or data.get("sucursal_direccion") or data.get("direccion_planta") or data.get("ubicacion") or ""),
            tecnico=str(data.get("tecnico") or data.get("tecnico_nombre") or ""),
            tipo_srv=str(data.get("tipo_servicio") or ""),
            tipo_ins=str(data.get("tipo_instrumento") or self._datos_json_previos.get("tipo_instrumento") or ""),
            obs_prev=str(data.get("observaciones") or ""),
            id_tipo_ins=data.get("id_tipo_instrumento"),
            aplica_exc=data.get("aplica_excentricidad"),
            num_celdas=num_celdas,
            clase_exactitud=str(data.get("clase_exactitud") or data.get("id_clase_exactitud") or "3"),
            num_puntos=num_puntos,
            tecnico_nombre=str(data.get("tecnico_nombre") or data.get("tecnico") or ""),
            marca=str(data.get("marca") or ""),
            modelo=str(data.get("modelo") or ""),
        )

    def _apply_loaded_os_state(
        self,
        *,
        folio: str,
        fecha: str,
        fecha_servicio: str = "",
        fecha_conclusion: str = "",
        tiene_firma_cliente: bool = False,
        cliente: str,
        sucursal: str,
        tecnico: str,
        tipo_srv: str,
        tipo_ins: str,
        obs_prev: str,
        id_tipo_ins: Any,
        aplica_exc: Any,
        num_celdas: int,
        clase_exactitud: str,
        num_puntos: int,
        tecnico_nombre: str,
        marca: str,
        modelo: str,
    ) -> None:
        if True:
            self.setWindowTitle(f"Captura Digital — {folio}")
            self._lbl_folio.setText(folio or "—")
            serv_iso = str(fecha_servicio or fecha or "").strip()[:10]
            try:
                if serv_iso:
                    d_s = date.fromisoformat(serv_iso)
                    self._dte_fecha_servicio.setDate(QDate(d_s.year, d_s.month, d_s.day))
                else:
                    self._dte_fecha_servicio.setDate(QDate.currentDate())
            except Exception:
                self._dte_fecha_servicio.setDate(QDate.currentDate())
            bloqueada_srv = bool(tiene_firma_cliente or str(fecha_conclusion or "").strip())
            self._dte_fecha_servicio.setEnabled(not bloqueada_srv)
            self._dte_fecha_servicio.setToolTip(
                "Fecha de Servicio bloqueada porque la orden ya fue concluida/firmada."
                if bloqueada_srv
                else "Fecha real en que se ejecutó el servicio en planta (ISO/IEC 17025)."
            )
            conc_clean = str(fecha_conclusion or "").strip()
            if conc_clean and conc_clean.lower() not in ("none", "null"):
                self._lbl_fecha_conclusion.setText(conc_clean[:16].replace("T", " "))
            else:
                self._lbl_fecha_conclusion.setText("Pendiente de firma")
            self._lbl_cliente.setText(cliente or "—")

            # Fallback 2: campos auxiliares de orden_data pasados desde el dashboard
            if not sucursal or str(sucursal).strip() in ('', '—', '-'):
                sucursal = (
                    self._os_data.get('sucursal_direccion') or
                    self._os_data.get('direccion_planta') or
                    self._os_data.get('ubicacion') or
                    ''
                )

            self._lbl_sucursal.setText(str(sucursal).strip() if sucursal else '')
            self._lbl_sucursal.setProperty("role", "chip")
            self._lbl_tecnico.setText(tecnico or "—")
            self._lbl_tipo_srv.setText(tipo_srv or "—")
            self._le_tecnico_exec.setText(tecnico_nombre or "")
            
            # ── Poblar campos desde borrador guardado (SIEMPRE, no solo si vacía) ──
            # Prioridad: datos del borrador JSON > datos de la BD de la OS
            djp = self._datos_json_previos

            self._le_marca.setText(djp.get("marca") or marca or "")
            self._le_modelo.setText(djp.get("modelo") or modelo or "")
            self._le_serie.setText(djp.get("serie") or self._os_data.get("ns") or "")
            self._le_id_equipo.setText(djp.get("id_equipo") or "")
            _cca_v = djp.get("numero_cca") or self._os_data.get("numero_cca") or self._os_data.get("cca") or ""
            if not _cca_v:
                import datetime
                _anio = str(datetime.datetime.now().year)[-2:]
                _cca_v = f"CCA.{_anio}."
            self._le_num_cca.setText(_cca_v)
            from services.metrology import formatear_division_minima
            self._le_capacidad.setText(str(djp.get("alcance_max") or self._os_data.get("alcance_max") or ""))
            self._le_div_min.setText(formatear_division_minima(djp.get("div_minima") or self._os_data.get("div_minima") or ""))
            _mi_raw = (
                djp.get("es_multi_intervalo")
                if djp.get("es_multi_intervalo") is not None
                else self._os_data.get("es_multi_intervalo")
            )
            if isinstance(_mi_raw, str):
                _mi_load = _mi_raw.strip().lower() in ("1", "true", "si", "sí", "yes")
            else:
                _mi_load = bool(_mi_raw)
            _iv_load = (
                djp.get("intervalos")
                if djp.get("intervalos") is not None
                else (djp.get("intervalos_json") or self._os_data.get("intervalos") or self._os_data.get("intervalos_json"))
            )
            if isinstance(_iv_load, str):
                try:
                    _iv_load = json.loads(_iv_load)
                except Exception:
                    _iv_load = []
            if hasattr(self, "_w_intervalos"):
                self._w_intervalos.set_unit(djp.get("unidad_medida") or self._os_data.get("unidad_medida") or "kg")
                self._w_intervalos.set_base_specs(self._le_capacidad.text(), self._le_div_min.text())
                self._w_intervalos.set_data(_mi_load, _iv_load)
                if self._pruebas_widget and hasattr(self._pruebas_widget, "set_intervalos") and _mi_load and _iv_load:
                    self._pruebas_widget.set_intervalos(True, _iv_load)
            self._le_ubicacion.setText(str(djp.get("ubicacion") or self._os_data.get("ubicacion") or ""))
            self._le_holo_ant.setText(djp.get("holograma_anterior") or "")
            self._le_holo_nuevo.setText(djp.get("holograma_nuevo") or "")
            _dve_v = djp.get("dve") or djp.get("folio_dve") or djp.get("numero_dve") or self._os_data.get("folio_dve") or ""
            if not _dve_v:
                import datetime
                _anio = str(datetime.datetime.now().year)[-2:]
                _dve_v = f"DVE.{_anio}."
            self._le_dve.setText(_dve_v)

            # ── Auto-configurar tipo_instrumento y tipo_receptor desde la BD / borrador ──
            _tipo_ins_nombre = (self._os_data.get("tipo_instrumento") or djp.get("tipo_instrumento") or "").strip()
            self._cmb_tipo_inst.blockSignals(True)
            try:
                if _tipo_ins_nombre:
                    idx_ti = self._cmb_tipo_inst.findText(_tipo_ins_nombre, Qt.MatchFlag.MatchFixedString)
                    if idx_ti >= 0:
                        self._cmb_tipo_inst.setCurrentIndex(idx_ti)
                    else:
                        self._cmb_tipo_inst.setCurrentText(_tipo_ins_nombre)
                else:
                    self._cmb_tipo_inst.setCurrentIndex(0)
            finally:
                self._cmb_tipo_inst.blockSignals(False)

            # Combos guardados en borrador
            if djp.get("funcionamiento"):
                self._cmb_funcionamiento.setCurrentText(djp["funcionamiento"])
            if djp.get("puntos_apoyo") is not None:
                try:
                    pa = int(djp["puntos_apoyo"])
                    if pa >= 1:
                        self._spn_puntos_apoyo.setValue(pa)
                except (ValueError, TypeError):
                    pass
            else:
                _t = (_tipo_ins_nombre or "").lower()
                if "plataforma" in _t or "piso" in _t:
                    self._spn_puntos_apoyo.setValue(5)
                elif "camionera" in _t or "puente" in _t or "ferrocarril" in _t or "ferrovi" in _t:
                    self._spn_puntos_apoyo.setValue(8)
                elif "tolva" in _t:
                    self._spn_puntos_apoyo.setValue(3)
                elif any(k in _t for k in ["colgante", "grúa", "grua", "analítica", "analitica", "mostrador"]):
                    self._spn_puntos_apoyo.setValue(1)
                elif "tanque" in _t or "silo" in _t:
                    self._spn_puntos_apoyo.setValue(4)
                else:
                    self._spn_puntos_apoyo.setValue(5)

            _TIPO_MAP = [
                (["Camionera", "Ferrocarril", "FFCC", "Puente"],   "Camionera"),
                (["Tolva", "Silo", "Silo"],                        "Tolva"),
                (["Tanque"],                                        "Tanque"),
                (["Grúa", "Grua", "Colgante", "Dinamometrico"],    "Otro"),
                (["Plataforma", "Mesa", "Balanza", "Banco"],       "Plataforma"),
            ]
            _receptor_from_tipo = None
            for _keywords, _receptor_val in _TIPO_MAP:
                if any(k.lower() in _tipo_ins_nombre.lower() for k in _keywords):
                    _receptor_from_tipo = _receptor_val
                    break

            # Auto-configurar aplica_excentricidad desde tipo de instrumento si BD lo indica
            _TIPOS_SIN_EXC = ["Tolva", "Tanque", "Silo", "Grúa", "Grua", "Colgante"]
            if aplica_exc is None:
                # Si aplica_exc es NULL en BD, inferir del nombre del tipo de instrumento
                aplica_exc = not any(k.lower() in _tipo_ins_nombre.lower() for k in _TIPOS_SIN_EXC)

            # Bloquear señal para evitar que _on_excentricidad_changed dispare un popup
            self._cmb_excentricidad.blockSignals(True)
            try:
                if aplica_exc:
                    self._cmb_excentricidad.setCurrentText("Sí")
                    self._motivo_no_aplica = ""
                    if hasattr(self, '_tabs') and self._tabs.count() > 2:
                        self._tabs.setTabEnabled(2, True)
                else:
                    self._cmb_excentricidad.setCurrentText("No")
                    # Restaurar motivo guardado en borrador (sin popup)
                    self._motivo_no_aplica = (
                        djp.get("motivo_no_aplica") or
                        self._os_data.get("motivo_no_aplica") or
                        _tipo_ins_nombre or
                        "Tolva / Tanque / Silo"
                    )
                    # Deshabilitar pestaña de excentricidad
                    if hasattr(self, '_tabs') and self._tabs.count() > 2:
                        self._tabs.setTabEnabled(2, False)
                    if hasattr(self, '_pruebas_widget') and self._pruebas_widget:
                        try:
                            if hasattr(self._pruebas_widget, '_tabs') and self._pruebas_widget._tabs.count() > 1:
                                self._pruebas_widget._tabs.setTabEnabled(1, False)
                        except Exception:
                            pass
            finally:
                self._cmb_excentricidad.blockSignals(False)

            # Tipo receptor: prioridad borrador > inferido del tipo instrumento > default
            _receptor_final = djp.get("tipo_receptor") or _receptor_from_tipo
            if _receptor_final:
                idx = self._cmb_receptor.findText(_receptor_final)
                if idx >= 0:
                    self._cmb_receptor.setCurrentIndex(idx)

            # Observaciones: prioridad borrador > BD
            obs_restore = djp.get("observaciones") or obs_prev or ""
            if obs_restore:
                self._txt_obs.setPlainText(obs_restore)

            # Nombre cliente que recibe (campo obligatorio)
            cliente_firma_restore = djp.get("cliente_firma") or djp.get("firma_cliente_nombre") or ""
            if hasattr(self, '_le_cliente_firma') and cliente_firma_restore:
                self._le_cliente_firma.setText(cliente_firma_restore)

            if self._pruebas_widget:
                try:
                    self._pruebas_widget.set_os_config({
                        "aplica_excentricidad": aplica_exc,
                        "num_celdas_camionera": num_celdas,
                        "clase_exactitud": clase_exactitud,
                        "num_puntos": num_puntos or 10,
                        "id_tipo_instrumento": id_tipo_ins,
                    })
                except AttributeError:
                    pass

                # ── Restaurar geometría de excentricidad desde borrador ──────────
                _geo_saved   = self._datos_json_previos.get("geometria_plataforma", "")
                _secs_saved  = int(self._datos_json_previos.get("num_secciones", 4) or 4)
                _tipo_rec    = (self._datos_json_previos.get("tipo_receptor")
                               or self._cmb_receptor.currentText())
                # Auto-deshabilitar excentricidad para Tolva/Tanque
                _exc_widget = getattr(self._pruebas_widget, 'excentricidad', None)
                if _exc_widget:
                    if any(t in (_tipo_rec or "") for t in ("Tolva", "Tanque", "Silo", "Grua")):
                        try:
                            _exc_widget.set_excentricidad_config(aplica=False, filas=0)
                            self._tabs.setTabEnabled(1, False) if hasattr(self, '_tabs') else None
                        except Exception:
                            pass
                    elif _geo_saved:
                        try:
                            if hasattr(_exc_widget, 'set_geometria_plataforma'):
                                _exc_widget.set_geometria_plataforma(_geo_saved, _secs_saved)
                        except Exception:
                            pass

                if self._datos_json_previos:
                    try:
                        self._pruebas_widget.set_all_data(
                            repetibilidad=self._datos_json_previos.get("repetibilidad", []),
                            excentricidad=self._datos_json_previos.get("excentricidad", []),
                            exactitud=self._datos_json_previos.get("exactitud", []),
                            tipo_instrumento=self._datos_json_previos.get("tipo_instrumento"),
                            numero_celdas=num_celdas,
                            clase_exactitud=clase_exactitud or None,
                            aplica_excentricidad=aplica_exc if aplica_exc is not None else None,
                            filas_excentricidad=self._datos_json_previos.get("filas_excentricidad"),
                        )
                    except AttributeError:
                        pass
                # Propagar unidad de medida almacenada
                unidad_bd = (self._os_data.get("unidad_medida")
                             or self._datos_json_previos.get("unidad_medida", "kg")
                             or "kg")
                self._cmb_unidad.setCurrentText(unidad_bd)
                if hasattr(self._pruebas_widget, 'set_unidad'):
                    self._pruebas_widget.set_unidad(unidad_bd)
                # Propagar div_minima para que los spinboxes tengan los decimales correctos
                # y la validación de paso quede activa desde la carga
                _d_raw = (self._datos_json_previos.get("div_minima")
                            or self._os_data.get("div_minima")
                            or self._os_data.get("division_min")
                            or "")
                if _d_raw:
                    try:
                        from services.metrology import parse_d
                        _d_val = parse_d(str(_d_raw))
                        if _d_val and _d_val > 0:
                            if hasattr(self._pruebas_widget, 'set_division_minima'):
                                self._pruebas_widget.set_division_minima(_d_val)
                    except Exception as _de:
                        logger.debug("No se pudo propagar div_minima al cargar: %s", _de)

    # ── Guardar ──────────────────────────────────────────────────────────────

    def _on_reiniciar_captura(self) -> None:
        """Limpia todas las lecturas del widget de pruebas y resetea los campos de texto."""
        resp = QMessageBox.question(
            self,
            "Reiniciar captura",
            "¿Deseas limpiar TODAS las lecturas de Repetibilidad, Excentricidad y Exactitud?\n\n"
            "Esta acción no se puede deshacer.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        if self._pruebas_widget:
            try:
                if hasattr(self._pruebas_widget, 'clear_all'):
                    self._pruebas_widget.clear_all()
                elif hasattr(self._pruebas_widget, 'clear'):
                    self._pruebas_widget.clear()
            except Exception as exc:
                logger.warning("_on_reiniciar_captura: %s", exc)
        # Limpiar campo nombre cliente
        if hasattr(self, '_le_cliente_firma'):
            self._le_cliente_firma.clear()
        # Limpiar observaciones
        if hasattr(self, '_txt_obs'):
            self._txt_obs.clear()
        logger.info("Captura reiniciada para OS %s", self._folio)

    def _on_guardar_borrador(self) -> None:
        """Guarda el avance actual con estado='Proceso' sin generar PDF."""
        self._btn_borrador.setEnabled(False)
        self._btn_borrador.setText("Guardando borrador...")
        try:
            def _filtrar_filas(rows: list) -> list:
                return [r for r in rows if any([
                    r.get('valor') is not None, r.get('valor_nominal') is not None,
                    r.get('carga') is not None, r.get('lectura_final') is not None,
                    r.get('lectura_inicial') is not None,
                ])]

            rep_rows = exc_rows = exac_rows = []
            if self._pruebas_widget:
                try:
                    data = self._pruebas_widget.get_all_data()
                    rep_rows  = _filtrar_filas(data.get("repetibilidad", []))
                    exc_rows  = _filtrar_filas(data.get("excentricidad", []))
                    exac_rows = _filtrar_filas(data.get("exactitud", []))
                except AttributeError:
                    pass

            aplica_exc = (self._cmb_excentricidad.currentText() == "Sí")
            leyenda_exc = (
                "El tipo de instrumento no es apto para realizar prueba de excentricidad"
                if not aplica_exc else ""
            )
            # Definir obs_text desde el widget de observaciones (evita NameError)
            obs_text = self._txt_obs.toPlainText().strip() if hasattr(self, "_txt_obs") else ""
            cliente_firma = getattr(self, '_le_cliente_firma', None)
            cliente_firma_text = cliente_firma.text().strip() if cliente_firma else ""
            fecha_serv_iso = (
                self._dte_fecha_servicio.date().toString("yyyy-MM-dd")
                if hasattr(self, "_dte_fecha_servicio")
                else str(self._os_data.get("fecha_servicio") or self._os_data.get("fecha") or date.today().isoformat())[:10]
            )
            datos_json = {
                **self._datos_json_previos,
                "repetibilidad":  rep_rows,
                "excentricidad":  exc_rows,
                "exactitud":      exac_rows,
                "observaciones":  obs_text,
                "fecha_servicio": fecha_serv_iso,
                "unidad_medida":  self._cmb_unidad.currentText() if hasattr(self, '_cmb_unidad') else "kg",
                "tecnico_ejecutor": self._le_tecnico_exec.text().strip(),
                "marca": self._le_marca.text().strip(),
                "modelo": self._le_modelo.text().strip(),
                "serie": self._le_serie.text().strip(),
                "id_equipo": self._le_id_equipo.text().strip(),
                "numero_cca": self._le_num_cca.text().strip(),
                "holograma_anterior": self._le_holo_ant.text().strip(),
                "holograma_nuevo": self._le_holo_nuevo.text().strip(),
                "dve": self._le_dve.text().strip(),
                "alcance_max": self._le_capacidad.text().strip(),
                "div_minima": formatear_division_minima(self._le_div_min.text().strip()),
                "es_multi_intervalo": self._w_intervalos.get_data()["es_multi_intervalo"] if hasattr(self, "_w_intervalos") else False,
                "intervalos": self._w_intervalos.get_data()["intervalos"] if hasattr(self, "_w_intervalos") else [],
                "intervalos_json": self._w_intervalos.get_data()["intervalos_json"] if hasattr(self, "_w_intervalos") else "[]",
                "ubicacion": self._le_ubicacion.text().strip(),
                "funcionamiento": self._cmb_funcionamiento.currentText(),
                "puntos_apoyo": self._spn_puntos_apoyo.value(),
                "aplica_excentricidad": aplica_exc,
                "motivo_no_aplica": self._motivo_no_aplica if not aplica_exc else "",
                "leyenda_excentricidad": leyenda_exc,
                "cliente_firma": cliente_firma_text,
                "tipo_receptor": self._cmb_receptor.currentText() if hasattr(self, '_cmb_receptor') else "",
                # ── Geometría de excentricidad (para restaurar al reabrir) ──
                "geometria_plataforma": (
                    self._pruebas_widget.excentricidad.get_geometria_plataforma()
                    if self._pruebas_widget and hasattr(self._pruebas_widget, 'excentricidad')
                    and hasattr(self._pruebas_widget.excentricidad, 'get_geometria_plataforma')
                    else ""
                ),
                "num_secciones": (
                    self._pruebas_widget.excentricidad._spin_secciones.value()
                    if self._pruebas_widget and hasattr(self._pruebas_widget, 'excentricidad')
                    and hasattr(getattr(self._pruebas_widget, 'excentricidad', None), '_spin_secciones')
                    else 4
                ),
                "tipo_instrumento": (
                    self._pruebas_widget.excentricidad.get_tipo_instrumento()
                    if self._pruebas_widget and hasattr(self._pruebas_widget, 'excentricidad')
                    and hasattr(self._pruebas_widget.excentricidad, 'get_tipo_instrumento')
                    else ""
                ),
                "filas_excentricidad": (
                    data.get("filas_excentricidad")
                    if self._pruebas_widget else None
                ),
                "_es_borrador": True,
            }

            # Guardar con estado 'PROCESO' - sin cerrar la OS
            self._persistir_en_bd(datos_json, obs_text, "PROCESO")

            QMessageBox.information(
                self, "Borrador guardado",
                "Avance guardado exitosamente.\n\n"
                "Podras continuar la captura en cualquier momento\n"
                "presionando nuevamente 'Capturar OS'."
            )
            self.captura_guardada.emit()
            self.accept()

        except Exception as exc:
            logger.error("CapturaDigitalDialog._on_guardar_borrador: %s", exc)
            QMessageBox.critical(
                self, "Error al guardar borrador",
                f"No se pudo guardar el borrador:\n\n{exc}"
            )
        finally:
            self._btn_borrador.setEnabled(True)
            self._btn_borrador.setText("\U0001f4be  Guardar Borrador")

    def _on_vista_previa_sin_firma(self) -> None:
        """Genera un PDF temporal de revisión SIN firma del cliente y sin cerrar la orden."""
        import tempfile
        from datetime import date as _today_mod
        from services.metrology import formatear_division_minima
        try:
            tecnico_exec = (
                self._le_tecnico_exec.text().strip()
                or self._os_data.get("tecnico_nombre")
                or self._os_data.get("tecnico", "")
                or "Tecnico"
            )
            rep_rows = exc_rows = exac_rows = []
            if self._pruebas_widget:
                try:
                    data = self._pruebas_widget.get_all_data()
                    rep_rows = list(data.get("repetibilidad", []))
                    exc_rows = list(data.get("excentricidad", []))
                    exac_rows = list(data.get("exactitud", []))
                except Exception:
                    pass
            obs_text = self._txt_obs.toPlainText().strip() if hasattr(self, "_txt_obs") else ""
            os_data_preview = {
                **self._os_data,
                "folio_os": self._os_data.get("folio_os", self._folio),
                "observaciones": obs_text,
                "dictamen": "APTO",
                "repetibilidad": rep_rows,
                "excentricidad": exc_rows,
                "exactitud": exac_rows,
                "tipo_instrumento": self._cmb_tipo_inst.currentText(),
                "marca": self._le_marca.text().strip() or self._os_data.get("marca", ""),
                "modelo": self._le_modelo.text().strip() or self._os_data.get("modelo", ""),
                "ns": self._le_serie.text().strip() or self._os_data.get("ns", ""),
                "id_equipo": self._le_id_equipo.text().strip() or self._os_data.get("id_equipo", ""),
                "numero_cca": self._le_num_cca.text().strip() or self._os_data.get("numero_cca", ""),
                "inicial_calibrador": self._cmb_inicial.currentText() or self._os_data.get("inicial_calibrador", ""),
                "holograma_anterior": self._le_holo_ant.text().strip() or self._os_data.get("holograma_anterior", ""),
                "holograma_nuevo": self._le_holo_nuevo.text().strip() or self._os_data.get("holograma_nuevo", ""),
                "div_verificacion": self._le_dve.text().strip() or self._os_data.get("div_verificacion", ""),
                "alcance_max": self._le_capacidad.text().strip() or self._os_data.get("alcance_max", ""),
                "div_minima": formatear_division_minima(self._le_div_min.text().strip() or self._os_data.get("div_minima", "")),
                "unidad_medida": self._cmb_unidad.currentText(),
                "es_multi_intervalo": self._w_intervalos.get_data()["es_multi_intervalo"] if hasattr(self, "_w_intervalos") else False,
                "intervalos": self._w_intervalos.get_data()["intervalos"] if hasattr(self, "_w_intervalos") else [],
                "intervalos_json": self._w_intervalos.get_data()["intervalos_json"] if hasattr(self, "_w_intervalos") else "[]",
                "ubicacion": self._le_ubicacion.text().strip() or self._os_data.get("ubicacion", ""),
                "aplica_excentricidad": (self._cmb_excentricidad.currentText() == "Sí"),
                "motivo_no_aplica": self._motivo_no_aplica if self._cmb_excentricidad.currentText() != "Sí" else "",
                "tipo_receptor": self._cmb_receptor.currentText(),
                "funcionamiento": self._cmb_funcionamiento.currentText(),
                "puntos_apoyo": self._spn_puntos_apoyo.value(),
                "fecha_servicio": (
                    self._dte_fecha_servicio.date().toString("yyyy-MM-dd")
                    if hasattr(self, "_dte_fecha_servicio")
                    else str(self._os_data.get("fecha_servicio") or self._os_data.get("fecha") or date.today().isoformat())[:10]
                ),
                "fecha_conclusion": "",
                "firma_cliente": "",
                "firma_cliente_b64": "",
                "modo_preview_sin_firma": True,
            }
            firma_tecnico_b64 = self._get_firma_tecnico()
            tmp_dir = os.path.join(tempfile.gettempdir(), "Pesa_PDFs")
            os.makedirs(tmp_dir, exist_ok=True)
            from services.folio_2027_service import sanitizar_folio_archivo
            preview_path = os.path.join(tmp_dir, f"{sanitizar_folio_archivo(self._folio)}_PREVIEW_SIN_FIRMA.pdf")
            from services.os_pdf_generator import OsPdfGenerator
            gen = OsPdfGenerator()
            out_path = gen.generate_os_pdf(
                os_data=os_data_preview,
                output_path=preview_path,
                repetibilidad=rep_rows,
                excentricidad=exc_rows,
                exactitud=exac_rows,
                tecnico_nombre=tecnico_exec,
                firma_tecnico_b64=firma_tecnico_b64,
                digital=True,
                force=True,
                modo_preview_sin_firma=True,
            )
            if out_path and os.path.exists(out_path):
                self._open_file(out_path)
            else:
                QMessageBox.warning(self, "Vista Previa", "No se pudo generar la vista previa temporal.")
        except Exception as exc_prev:
            logger.warning("Error generando vista previa sin firma: %s", exc_prev)
            QMessageBox.warning(self, "Vista Previa", f"No se pudo generar la vista previa:\n{exc_prev}")

    def _persistir_pdf_en_bd(self, pdf_path: str) -> None:
        """Sobrescribe pdf_b64, pdf_base64, pdf_path y pdf_version en PostgreSQL tras generar el PDF final."""
        if not _DEPS_OK or _db_pool is None or not self._os_id or not pdf_path or not os.path.exists(pdf_path):
            return
        try:
            with open(pdf_path, "rb") as fp:
                b64_str = base64.b64encode(fp.read()).decode("ascii")
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    try:
                        from services.control_recepcion_service import now_mexico_naive as _now_mx
                        _conc_dt = _now_mx()
                    except Exception:
                        _conc_dt = datetime.now()
                    try:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET pdf_b64 = %s,
                                pdf_base64 = %s,
                                pdf_path = %s,
                                pdf_generado = TRUE,
                                has_pdf = TRUE,
                                estatus = 'Cerrado',
                                fecha_cierre = COALESCE(fecha_cierre, NOW()),
                                firmado_at = COALESCE(firmado_at, %s),
                                fecha_conclusion = COALESCE(fecha_conclusion, firmado_at, %s),
                                pdf_version = COALESCE(pdf_version, 1) + 1,
                                updated_at = NOW()
                            WHERE id = %s
                            """,
                            (b64_str, b64_str, pdf_path, _conc_dt, _conc_dt, self._os_id),
                        )
                    except Exception:
                        conn.rollback()
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET pdf_b64 = %s,
                                pdf_path = %s,
                                pdf_generado = TRUE,
                                estatus = 'Cerrado',
                                updated_at = NOW()
                            WHERE id = %s
                            """,
                            (b64_str, pdf_path, self._os_id),
                        )
                conn.commit()
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc_pdfdb:
            logger.warning("No se pudo sobrescribir pdf_b64 en PostgreSQL para id=%s: %s", self._os_id, exc_pdfdb)

    def _on_guardar(self) -> None:
        tecnico_exec = self._le_tecnico_exec.text().strip()
        # Campo es read-only, se auto-rellena desde la sesion; si por alguna razon
        # queda vacio, se usa el nombre del tecnico asignado de los datos de la OS.
        if not tecnico_exec:
            tecnico_exec = (self._os_data.get("tecnico_nombre")
                            or self._os_data.get("tecnico", "")
                            or "Tecnico")
            self._le_tecnico_exec.setText(tecnico_exec)

        self._btn_guardar.setEnabled(False)
        self._btn_guardar.setText("Guardando...")
        try:
            # ── Filtrar filas vacías (sin carga ni lectura) ─────────────────
            def _filtrar_filas(rows: list) -> list:
                resultado = []
                for r in rows:
                    tiene_carga = (
                        r.get('valor') is not None or
                        r.get('valor_nominal') is not None or
                        r.get('carga') is not None
                    )
                    tiene_lectura = (
                        r.get('lectura_final') is not None or
                        r.get('lectura_inicial') is not None
                    )
                    if tiene_carga or tiene_lectura:
                        resultado.append(r)
                return resultado

            rep_rows = exc_rows = exac_rows = []
            if self._pruebas_widget:
                try:
                    data = self._pruebas_widget.get_all_data()
                    rep_rows  = _filtrar_filas(data.get("repetibilidad", []))
                    exc_rows  = _filtrar_filas(data.get("excentricidad", []))
                    exac_rows = _filtrar_filas(data.get("exactitud", []))
                except AttributeError:
                    try:
                        rep_rows  = self._pruebas_widget.repetibilidad_widget.get_rows()
                        exc_rows  = self._pruebas_widget.excentricidad_widget.get_rows()
                        exac_rows = self._pruebas_widget.exactitud_widget.get_rows()
                        rep_rows  = _filtrar_filas(rep_rows)
                        exc_rows  = _filtrar_filas(exc_rows)
                        exac_rows = _filtrar_filas(exac_rows)
                    except AttributeError:
                        pass

            jia = {"j": False, "i": False, "a": False}
            dictamen = "APTO"
            obs_text = self._txt_obs.toPlainText().strip() if hasattr(self, "_txt_obs") else ""
            cliente_firma = getattr(self, '_le_cliente_firma', None)
            cliente_firma_text = cliente_firma.text().strip() if cliente_firma else ""

            # Validar nombre del cliente antes de generar PDF final
            if not cliente_firma_text:
                QMessageBox.warning(
                    self,
                    "Campo obligatorio",
                    "Debes ingresar el nombre de quien recibe / conforme cliente\n"
                    "antes de generar el PDF final."
                )
                self._btn_guardar.setEnabled(True)
                self._btn_guardar.setText("Guardar y Generar PDF Final")
                return

            # Filtrar filas vacías (sin carga/valor nominal) antes de guardar/PDF
            if hasattr(self, "_w_intervalos") and self._w_intervalos.is_multi_intervalo():
                ok_iv, err_iv, _norm_iv = self._w_intervalos.validate()
                if not ok_iv:
                    QMessageBox.warning(self, "Intervalos múltiples inválidos", err_iv)
                    self._btn_guardar.setEnabled(True)
                    self._btn_guardar.setText("Guardar y Generar PDF Final")
                    return
            def _filtrar_filas(rows: list) -> list:
                resultado = []
                for r in rows:
                    # Una fila activa debe tener al menos una lectura final o un valor
                    tiene_carga = (
                        r.get('valor') is not None or
                        r.get('valor_nominal') is not None or
                        r.get('carga') is not None
                    )
                    tiene_lectura = (
                        r.get('lectura_final') is not None or
                        r.get('lectura_inicial') is not None
                    )
                    if tiene_carga or tiene_lectura:
                        resultado.append(r)
                return resultado

            datos_json = {
                **self._datos_json_previos,
                "repetibilidad":  rep_rows,
                "excentricidad":  exc_rows,
                "exactitud":      exac_rows,
                "estado_previo":  jia,
                "dictamen":       dictamen,
                "observaciones":  obs_text,
                "tecnico_ejecutor": tecnico_exec,
                "captura_digital":  True,
                "tipo_instrumento": self._cmb_tipo_inst.currentText(),
                "marca": self._le_marca.text().strip(),
                "modelo": self._le_modelo.text().strip(),
                "serie": self._le_serie.text().strip(),
                "id_equipo": self._le_id_equipo.text().strip(),
                "numero_cca": self._le_num_cca.text().strip(),
                "inicial_calibrador": self._cmb_inicial.currentText(),
                "holograma_anterior": self._le_holo_ant.text().strip(),
                "holograma_nuevo": self._le_holo_nuevo.text().strip(),
                "dve": self._le_dve.text().strip(),
                "alcance_max": self._le_capacidad.text().strip(),
                "div_minima": formatear_division_minima(self._le_div_min.text().strip()),
                "unidad_medida": self._cmb_unidad.currentText(),  # kg / g / t / lb
                "es_multi_intervalo": self._w_intervalos.get_data()["es_multi_intervalo"] if hasattr(self, "_w_intervalos") else False,
                "intervalos": self._w_intervalos.get_data()["intervalos"] if hasattr(self, "_w_intervalos") else [],
                "intervalos_json": self._w_intervalos.get_data()["intervalos_json"] if hasattr(self, "_w_intervalos") else "[]",
                "ubicacion": self._le_ubicacion.text().strip(),
                "aplica_excentricidad": (self._cmb_excentricidad.currentText() == "Sí"),
                "motivo_no_aplica": self._motivo_no_aplica if self._cmb_excentricidad.currentText() != "Sí" else "",
                "leyenda_excentricidad": (
                    "El tipo de instrumento no es apto para realizar prueba de excentricidad"
                    if self._cmb_excentricidad.currentText() != "Sí" else ""
                ),
                "tipo_receptor": self._cmb_receptor.currentText(),
                # Nuevos campos
                "funcionamiento": self._cmb_funcionamiento.currentText(),
                "puntos_apoyo": self._spn_puntos_apoyo.value(),
                "cliente_firma": cliente_firma_text,
            }
            os_data_pdf = {
                **self._os_data,
                "folio_os":      self._os_data.get("folio_os", self._folio),
                "observaciones": obs_text,
                "dictamen":      dictamen,
                "jia_j": jia["j"], "jia_i": jia["i"], "jia_a": jia["a"],
                "repetibilidad":  rep_rows,
                "excentricidad":  exc_rows,
                "exactitud":      exac_rows,
                "tipo_instrumento": self._cmb_tipo_inst.currentText(),
                "marca": self._le_marca.text().strip() or self._os_data.get("marca", ""),
                "modelo": self._le_modelo.text().strip() or self._os_data.get("modelo", ""),
                "ns": self._le_serie.text().strip() or self._os_data.get("ns", ""),
                "id_equipo": self._le_id_equipo.text().strip() or self._os_data.get("id_equipo", ""),
                "numero_cca": self._le_num_cca.text().strip() or self._os_data.get("numero_cca", ""),
                "inicial_calibrador": self._cmb_inicial.currentText() or self._os_data.get("inicial_calibrador", ""),
                "holograma_anterior": self._le_holo_ant.text().strip() or self._os_data.get("holograma_anterior", ""),
                "holograma_nuevo": self._le_holo_nuevo.text().strip() or self._os_data.get("holograma_nuevo", ""),
                "div_verificacion": self._le_dve.text().strip() or self._os_data.get("div_verificacion", ""),
                "alcance_max": self._le_capacidad.text().strip() or self._os_data.get("alcance_max", ""),
                "div_minima": formatear_division_minima(self._le_div_min.text().strip() or self._os_data.get("div_minima", "")),
                "unidad_medida": self._cmb_unidad.currentText(),  # para títulos dinámicos en PDF
                "es_multi_intervalo": self._w_intervalos.get_data()["es_multi_intervalo"] if hasattr(self, "_w_intervalos") else False,
                "intervalos": self._w_intervalos.get_data()["intervalos"] if hasattr(self, "_w_intervalos") else [],
                "intervalos_json": self._w_intervalos.get_data()["intervalos_json"] if hasattr(self, "_w_intervalos") else "[]",
                "ubicacion": self._le_ubicacion.text().strip() or self._os_data.get("ubicacion", ""),
                "aplica_excentricidad": (self._cmb_excentricidad.currentText() == "Sí"),
                "motivo_no_aplica": self._motivo_no_aplica if self._cmb_excentricidad.currentText() != "Sí" else "",
                "leyenda_excentricidad": (
                    "El tipo de instrumento no es apto para realizar prueba de excentricidad"
                    if self._cmb_excentricidad.currentText() != "Sí" else ""
                ),
                "tipo_receptor": self._cmb_receptor.currentText(),
                # Nuevos campos
                "funcionamiento": self._cmb_funcionamiento.currentText(),
                "puntos_apoyo": self._spn_puntos_apoyo.value(),
                "cliente_firma": cliente_firma_text,
                "firma_cliente_nombre": cliente_firma_text,
            }
            from services.control_recepcion_service import now_mexico_naive as _now_mx
            _fecha_servicio = (
                self._dte_fecha_servicio.date().toString("yyyy-MM-dd")
                if hasattr(self, "_dte_fecha_servicio")
                else str(self._os_data.get("fecha_servicio") or self._os_data.get("fecha") or date.today().isoformat())[:10]
            )
            _conc_exist = str(
                self._os_data.get("fecha_conclusion")
                or self._os_data.get("firmado_at")
                or self._datos_json_previos.get("fecha_conclusion")
                or ""
            ).strip()
            _conc_ts = _conc_exist if _conc_exist and _conc_exist.lower() not in ("none", "null") else _now_mx().strftime("%Y-%m-%d %H:%M:%S")
            datos_json["fecha_servicio"] = _fecha_servicio
            datos_json["fecha_conclusion"] = _conc_ts
            datos_json["firmado_at"] = _conc_ts
            os_data_pdf["fecha_servicio"] = _fecha_servicio
            os_data_pdf["fecha"] = _fecha_servicio
            os_data_pdf["fecha_conclusion"] = _conc_ts
            os_data_pdf["firmado_at"] = _conc_ts


            # Buscar firma del técnico asignado
            firma_tecnico_b64 = self._get_firma_tecnico()

            nuevo_estado = "COMPLETADA"   # Estado canónico del check constraint
            
            self._btn_guardar.setEnabled(False)
            self._btn_guardar.setText("Guardando y Generando PDF...")
            
            self._worker = CapturaSaveWorker(
                self, os_data_pdf, rep_rows, exc_rows, exac_rows, tecnico_exec,
                firma_tecnico_b64, datos_json, obs_text, nuevo_estado
            )
            self._worker.finished_ok.connect(self._on_save_finished)
            self._worker.finished_err.connect(self._on_save_error)
            self._worker.start()

        except Exception as exc:
            self._on_save_error(str(exc))

    def _on_save_finished(self, pdf_path: str):
        if pdf_path and os.path.exists(pdf_path):
            self._open_file(pdf_path)

        self.captura_guardada.emit()
        QMessageBox.information(
            self, "Guardado correctamente",
            f"La captura digital se guardo exitosamente.\n\n"
            f"PDF generado:\n  {pdf_path or '(no disponible)'}"
        )
        self.accept()
        
    def _on_save_error(self, err_msg: str):
        logger.error("CapturaDigitalDialog._on_guardar_error: %s", err_msg)
        QMessageBox.critical(
            self, "Error al guardar",
            f"Ocurrio un error durante el guardado:\n\n{err_msg}"
        )
        self._btn_guardar.setEnabled(True)
        self._btn_guardar.setText("Guardar y Generar PDF Final")

    def _persistir_en_bd(
        self, datos_json: dict, obs: str, nuevo_estado: str
    ) -> None:
        if not _DEPS_OK or _db_pool is None:
            logger.warning("_persistir_en_bd: dependencias no disponibles, datos NO guardados")
            return
        if not self._os_id:
            raise ValueError(f"ID de orden de servicio inválido: {self._os_id!r}")

        conn = _db_pool.get_connection()
        try:
            # Limpiar cualquier transacción abortada previa del pool
            try:
                conn.rollback()
            except Exception:
                pass

            json_str = json.dumps(datos_json, ensure_ascii=False, default=str)
            # Extraer firma_cliente_nombre del payload para guardar en columna dedicada
            firma_cli = str(datos_json.get("cliente_firma") or
                           datos_json.get("firma_cliente_nombre") or "").strip()
            fecha_serv_param = str(datos_json.get("fecha_servicio") or "").strip()[:10] or None

            with conn.cursor() as cur:
                try:
                    cur.execute(
                        "UPDATE ordenes_servicio "
                        "SET datos_tecnicos_json = %s, "
                        "    observaciones       = %s, "
                        "    estado              = %s, "
                        "    modalidad           = 'Digital', "
                        "    firma_cliente_nombre = %s, "
                        "    fecha_servicio      = CASE WHEN (fecha_conclusion IS NOT NULL OR firmado_at IS NOT NULL) "
                        "                               THEN COALESCE(fecha_servicio, fecha::date) "
                        "                               ELSE COALESCE(%s::date, fecha_servicio, fecha::date, CURRENT_DATE) END, "
                        "    updated_at          = NOW() "
                        "WHERE id = %s",
                        (json_str, obs, nuevo_estado, firma_cli, fecha_serv_param, self._os_id)
                    )
                except Exception:
                    conn.rollback()
                    cur.execute(
                        "UPDATE ordenes_servicio "
                        "SET datos_tecnicos_json = %s, "
                        "    observaciones       = %s, "
                        "    estado              = %s, "
                        "    modalidad           = 'Digital', "
                        "    firma_cliente_nombre = %s, "
                        "    updated_at          = NOW() "
                        "WHERE id = %s",
                        (json_str, obs, nuevo_estado, firma_cli, self._os_id)
                    )
                affected = cur.rowcount

            conn.commit()
            try:
                _es_mi_db = bool(datos_json.get("es_multi_intervalo"))
                _iv_j_db = str(datos_json.get("intervalos_json") or json.dumps(datos_json.get("intervalos") or [], ensure_ascii=False))
                with conn.cursor() as cur_iv:
                    cur_iv.execute(
                        "UPDATE ordenes_servicio SET es_multi_intervalo = %s, intervalos_json = %s WHERE id = %s",
                        (_es_mi_db, _iv_j_db if _es_mi_db else "[]", self._os_id),
                    )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

            if affected == 0:
                raise RuntimeError(
                    f"El UPDATE no afectó ninguna fila (id={self._os_id}). "
                    "Verifica que la orden exista en la BD."
                )
            logger.info("OS id=%s guardada correctamente (%s filas, estado=%s)",
                        self._os_id, affected, nuevo_estado)

            # Persistir combinación marca y modelo en el catálogo dinámico
            marca_val = str(datos_json.get("marca") or "").strip()
            modelo_val = str(datos_json.get("modelo") or "").strip()
            if marca_val and modelo_val:
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO catalogo_marcas_modelos (marca, modelo)
                            VALUES (%s, %s)
                            ON CONFLICT (marca, modelo) DO NOTHING
                            """,
                            (marca_val, modelo_val)
                        )
                    conn.commit()
                except Exception as exc_mm:
                    logger.warning("No se pudo guardar marca/modelo en catalogo: %s", exc_mm)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            _db_pool.release_connection(conn)

    def _get_firma_tecnico(self) -> Optional[str]:
        """Obtiene la firma digital (base64) del técnico asignado desde la BD."""
        if not _DEPS_OK or _db_pool is None:
            return None
        try:
            conn = _db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT tc.firma_digital
                        FROM ordenes_servicio os
                        JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
                        WHERE os.id = %s AND tc.firma_digital IS NOT NULL
                        """,
                        (self._os_id,)
                    )
                    row = cur.fetchone()
                    return row[0] if row else None
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc:
            logger.warning("No se pudo obtener firma del técnico: %s", exc)
            return None

    def _generar_pdf(
        self,
        os_data: dict,
        rep_rows: list,
        exc_rows: list,
        exac_rows: list,
        tecnico_nombre: str,
        firma_tecnico_b64: Optional[str] = None,
    ) -> Optional[str]:
        import traceback as _tb
        try:
            from services.os_pdf_generator import OsPdfGenerator
            gen = OsPdfGenerator()
            path = gen.generate_os_pdf(
                os_data       = os_data,
                repetibilidad = rep_rows,
                excentricidad = exc_rows,
                exactitud     = exac_rows,
                tecnico_nombre= tecnico_nombre,
                firma_tecnico_b64 = firma_tecnico_b64,
                digital       = True,
                force         = True,
            )
            if not path or not os.path.exists(path):
                logger.error("_generar_pdf: el generador no devolvió ruta válida — retornó: %r", path)
                return None
            return path
        except Exception as exc:
            _tb.print_exc()   # Imprime el traceback completo en la consola
            logger.error("_generar_pdf EXCEPTION: %s", exc)
            # Mostrar el error real al usuario
            QMessageBox.warning(
                self, "Error al generar PDF",
                f"El PDF no pudo generarse.\n\nError:\n{exc}\n\n"
                f"Revisa la consola para el detalle completo."
            )
            return None

    @staticmethod
    def _open_file(path: str) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            logger.warning("No se pudo abrir el PDF: %s", exc)

    # ── Autocomplete histórico de Marca / Modelo / Ubicación ─────────────────

    def _load_autocomplete_historico(self) -> None:
        """
        Consulta el historial de órdenes del mismo cliente y adjunta
        QCompleter a los campos Marca, Modelo y Ubicación para sugerir
        valores ya usados en visitas anteriores.
        """
        if not _DEPS_OK or _db_pool is None:
            return

        id_cliente = self._os_data.get('id_cliente') or self._os_data.get('cliente_id')
        if not id_cliente:
            # Intentar obtenerlo por nombre del cliente
            nombre_cliente = self._os_data.get('cliente', '')
            if nombre_cliente:
                try:
                    row = _db_pool.execute_one(
                        "SELECT id FROM clientes WHERE LOWER(TRIM(nombre)) = LOWER(TRIM(%s)) LIMIT 1",
                        (nombre_cliente,)
                    )
                    if row:
                        id_cliente = row.get('id')
                except Exception:
                    pass

        try:
            # Consultar catalogo_marcas_modelos consolidado
            cat_rows = []
            try:
                cat_rows = _db_pool.execute_all(
                    "SELECT DISTINCT marca, modelo FROM catalogo_marcas_modelos ORDER BY marca, modelo"
                ) or []
            except Exception:
                pass

            if id_cliente:
                rows = _db_pool.execute_all(
                    """
                    SELECT DISTINCT
                        NULLIF(TRIM(marca),    '') AS marca,
                        NULLIF(TRIM(modelo),   '') AS modelo,
                        NULLIF(TRIM(ubicacion),'') AS ubicacion
                    FROM ordenes_servicio
                    WHERE id_cliente = %s
                      AND (marca IS NOT NULL OR modelo IS NOT NULL OR ubicacion IS NOT NULL)
                    ORDER BY marca, modelo
                    LIMIT 200
                    """,
                    (id_cliente,)
                ) or []
            else:
                rows = _db_pool.execute_all(
                    """
                    SELECT DISTINCT
                        NULLIF(TRIM(marca),    '') AS marca,
                        NULLIF(TRIM(modelo),   '') AS modelo,
                        NULLIF(TRIM(ubicacion),'') AS ubicacion
                    FROM ordenes_servicio
                    WHERE marca IS NOT NULL
                    ORDER BY marca, modelo
                    LIMIT 100
                    """
                ) or []

            # Combinar pares únicos (marca, modelo)
            all_pairs = []
            for r in cat_rows:
                if r.get('marca') and r.get('modelo'):
                    all_pairs.append((str(r['marca']).strip(), str(r['modelo']).strip()))
            for r in rows:
                if r.get('marca') and r.get('modelo'):
                    all_pairs.append((str(r['marca']).strip(), str(r['modelo']).strip()))

            self._marcas_modelos_list = list(set(all_pairs))
            marcas = sorted({m for m, mod in self._marcas_modelos_list if m})
            ubicaciones = sorted({r.get('ubicacion') for r in rows if r.get('ubicacion')})

            def _attach_completer(line_edit: QLineEdit, suggestions: list[str]) -> QCompleter:
                model = QStringListModel(suggestions, line_edit)
                comp  = QCompleter(model, line_edit)
                comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
                comp.setFilterMode(Qt.MatchFlag.MatchContains)
                comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
                line_edit.setCompleter(comp)
                return comp

            _attach_completer(self._le_marca, marcas)
            _attach_completer(self._le_ubicacion, ubicaciones)

            def _update_modelos_for_marca(marca_txt: str) -> None:
                m = (marca_txt or "").strip().lower()
                if m:
                    mods = sorted({mod for b, mod in self._marcas_modelos_list if mod and b.lower() == m})
                    if not mods:
                        mods = sorted({mod for b, mod in self._marcas_modelos_list if mod and m in b.lower()})
                else:
                    mods = sorted({mod for b, mod in self._marcas_modelos_list if mod})
                _attach_completer(self._le_modelo, mods)

            try:
                self._le_marca.textChanged.disconnect()
            except Exception:
                pass
            self._le_marca.textChanged.connect(_update_modelos_for_marca)
            _update_modelos_for_marca(self._le_marca.text())

            logger.debug(
                "[Autocomplete] cliente=%s → %d marcas, %d modelos, %d ubicaciones",
                id_cliente, len(marcas), len(self._marcas_modelos_list), len(ubicaciones)
            )

        except Exception as exc:
            logger.warning("[Autocomplete] No se pudo cargar historial: %s", exc)