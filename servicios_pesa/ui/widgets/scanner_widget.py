"""
Widget de carga de escaneos.
Permite seleccionar una OS y adjuntarle su formato físico escaneado.
"""
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QFileDialog, QMessageBox, QComboBox, QFrame,
    QProgressBar, QCompleter
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal

logger = logging.getLogger(__name__)


class ScannerWidget(QWidget):
    """
    Módulo para adjuntar archivos escaneados a una OS.

    Flujo:
        1. El técnico busca/selecciona la OS (por folio).
        2. Hace clic en "Seleccionar Archivo" y elige el PDF o imagen.
        3. Hace clic en "Adjuntar" y el servicio copia el archivo al servidor,
           lo renombra y actualiza el estado de la OS a ESCANEADA.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._selected_os: Optional[dict] = None
        self._selected_file: str = ""
        self._setup_ui()
        self._populate_folios()

    def set_folio(self, folio: str) -> None:
        """Permite establecer un folio desde otra vista y buscarlo automáticamente."""
        if not folio:
            return
        
        self._txt_folio.setCurrentText(folio)
        # Asegurar que se haga la búsqueda
        self._search_os()

    def _setup_ui(self) -> None:
        from ui.responsive import make_vertical_scroll
        self.setObjectName("scanner_root")
        self.setProperty("canvas", True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._body = QWidget()
        self._body.setProperty("canvas", True)
        root = QVBoxLayout(self._body)
        self._root_lay = root
        root.setContentsMargins(24, 18, 24, 24)
        root.setSpacing(14)

        # Título
        title = QLabel("Adjuntar Escaneo a Orden de Servicio")
        title.setProperty("role", "pageTitle")
        root.addWidget(title)

        # Instrucciones
        note_frame = QFrame()
        note_frame.setProperty("subCard", True)
        note_lay = QVBoxLayout(note_frame)
        note_lay.setContentsMargins(16, 12, 16, 12)
        note = QLabel(
            "El archivo será copiado y renombrado automáticamente al servidor central.\n"
            "Formato de nombre: OS-AA-NNN-ESCANEADO.pdf"
        )
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        note_lay.addWidget(note)
        root.addWidget(note_frame)

        # ── Paso 1: Buscar OS ─────────────────────────────────────────────────
        step1 = QFrame()
        step1.setObjectName("scan_step1")
        step1.setProperty("card", True)
        s1_layout = QVBoxLayout(step1)
        s1_layout.setContentsMargins(20, 16, 20, 16)
        s1_layout.setSpacing(10)

        lbl1 = QLabel("PASO 1 — Buscar la Orden de Servicio")
        lbl1.setProperty("role", "errorText")
        s1_layout.addWidget(lbl1)

        search_row = QHBoxLayout()
        self._txt_folio = QComboBox()
        self._txt_folio.setEditable(True)
        self._txt_folio.lineEdit().setPlaceholderText("Escribir folio (Ej. OS-26-443) o seleccionar...")
        self._txt_folio.setFixedHeight(38)
        search_row.addWidget(self._txt_folio, stretch=1)

        btn_buscar = QPushButton("Buscar")
        btn_buscar.setFixedWidth(110)
        btn_buscar.setFixedHeight(38)
        btn_buscar.clicked.connect(self._search_os)
        search_row.addWidget(btn_buscar)
        s1_layout.addLayout(search_row)

        # Info de OS encontrada
        self._lbl_os_info = QLabel("—  Sin OS seleccionada")
        self._lbl_os_info.setProperty("role", "muted")
        s1_layout.addWidget(self._lbl_os_info)

        root.addWidget(step1)

        # ── Paso 2: Seleccionar archivo ───────────────────────────────────────
        step2 = QFrame()
        step2.setObjectName("scan_step2")
        step2.setProperty("card", True)
        s2_layout = QVBoxLayout(step2)
        s2_layout.setContentsMargins(20, 16, 20, 16)
        s2_layout.setSpacing(10)

        lbl2 = QLabel("PASO 2 — Seleccionar el archivo escaneado")
        lbl2.setProperty("role", "errorText")
        s2_layout.addWidget(lbl2)

        file_row = QHBoxLayout()
        self._txt_file = QLineEdit()
        self._txt_file.setPlaceholderText("Ruta del archivo PDF o imagen...")
        self._txt_file.setReadOnly(True)
        self._txt_file.setFixedHeight(38)
        file_row.addWidget(self._txt_file)

        btn_browse = QPushButton("Examinar...")
        btn_browse.setFixedWidth(130)
        btn_browse.setFixedHeight(38)
        btn_browse.clicked.connect(self._browse_file)
        file_row.addWidget(btn_browse)
        s2_layout.addLayout(file_row)

        self._lbl_file_info = QLabel("—  Sin archivo seleccionado")
        self._lbl_file_info.setProperty("role", "muted")
        s2_layout.addWidget(self._lbl_file_info)

        root.addWidget(step2)

        # ── Paso 3: Adjuntar ──────────────────────────────────────────────────
        step3 = QFrame()
        step3.setObjectName("scan_step3")
        step3.setProperty("card", True)
        s3_layout = QVBoxLayout(step3)
        s3_layout.setContentsMargins(20, 16, 20, 16)
        s3_layout.setSpacing(10)

        lbl3 = QLabel("PASO 3 — Adjuntar al servidor")
        lbl3.setProperty("role", "errorText")
        s3_layout.addWidget(lbl3)

        self._btn_adjuntar = QPushButton("Adjuntar y Marcar como Escaneada")
        self._btn_adjuntar.setProperty("class", "primary")
        self._btn_adjuntar.setFixedHeight(42)
        self._btn_adjuntar.setEnabled(False)
        self._btn_adjuntar.clicked.connect(self._attach)
        s3_layout.addWidget(self._btn_adjuntar)

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        self._progress.setRange(0, 0)   # Indeterminado
        s3_layout.addWidget(self._progress)

        root.addWidget(step3)
        root.addStretch()

        scroll = make_vertical_scroll(self._body)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._scroll = scroll
        outer.addWidget(scroll, 1)

    # ── Métodos ───────────────────────────────────────────────────────────────

    def _populate_folios(self) -> None:
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                resp = api_client.get(
                    "/api/v1/desktop/dashboard",
                    params={"estado": "PROCESO", "limit": 200},
                    timeout=(10.0, 30.0),
                )
                if getattr(resp, "status_code", 0) != 200:
                    raise RuntimeError(f"HTTP {getattr(resp, 'status_code', 0)}")
                data = resp.json() or {}
                folios = [str(r[0]) for r in (data.get("rows") or []) if r and r[0]]
            else:
                from database.connection import db_pool
                conn = db_pool.get_connection()
                with conn.cursor() as cur:
                    cur.execute("SELECT folio_os FROM ordenes_servicio WHERE estado = 'PROCESO' ORDER BY fecha DESC, created_at DESC")
                    folios = [row[0] for row in cur.fetchall() if row[0]]
                db_pool.release_connection(conn)
            
            self._txt_folio.clear()
            self._txt_folio.addItem("") # Vacío
            self._txt_folio.addItems(folios)
            
            completer = QCompleter(folios, self)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            self._txt_folio.setCompleter(completer)
        except Exception as e:
            logger.warning(f"Error cargando folios para escaneo: {e}")

    def _search_os(self) -> None:
        folio = self._txt_folio.currentText().strip().upper()
        if not folio:
            return
        try:
            from models.orden_servicio import orden_servicio_repo
            os_data = orden_servicio_repo.get_by_folio(folio)

            if not os_data:
                self._lbl_os_info.setText(f"No se encontró la OS: {folio}")
                self._lbl_os_info.setStyleSheet("color:#FF3B30; font-size:12px;")
                self._selected_os = None
            else:
                estado = os_data.get("estado", "")
                cliente = os_data.get("cliente", "—")
                fecha = str(os_data.get("fecha", ""))[:10]

                self._selected_os = dict(os_data)
                self._lbl_os_info.setText(
                    f"{folio}  |  {cliente}  |  {fecha}  |  Estado: {estado}"
                )
                self._lbl_os_info.setStyleSheet("color:#34C759; font-size:12px; font-weight:600;")

                if estado == "ESCANEADA":
                    self._lbl_os_info.setText(
                        self._lbl_os_info.text() + "\nEsta OS ya tiene un escaneo. Se sobreescribirá."
                    )
                    self._lbl_os_info.setStyleSheet("color:#FF9F0A; font-size:12px;")

        except Exception as exc:
            logger.error(f"Error al buscar OS: {exc}")
            self._lbl_os_info.setText(f"Error al buscar: {exc}")
            self._lbl_os_info.setStyleSheet("color:#FF3B30; font-size:12px;")

        self._update_attach_btn()

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar archivo escaneado",
            "",
            "Archivos soportados (*.pdf *.jpg *.jpeg *.png *.tif *.tiff);;Todos (*.*)",
        )
        if path:
            self._selected_file = path
            self._txt_file.setText(path)
            from pathlib import Path
            size_kb = Path(path).stat().st_size // 1024
            ext = Path(path).suffix.upper()
            self._lbl_file_info.setText(f"{Path(path).name}  ({ext}, {size_kb} KB)")
            self._lbl_file_info.setStyleSheet("color:#34C759; font-size:12px; font-weight:600;")
        self._update_attach_btn()

    def _update_attach_btn(self) -> None:
        self._btn_adjuntar.setEnabled(
            self._selected_os is not None and bool(self._selected_file)
        )

    def _attach(self) -> None:
        if not self._selected_os or not self._selected_file:
            return

        self._btn_adjuntar.setEnabled(False)
        self._progress.setVisible(True)

        try:
            from services.scanner_service import scanner_service
            result = scanner_service.attach_scan(
                os_id=self._selected_os["id"],
                folio_os=self._selected_os["folio_os"],
                source_path=self._selected_file,
            )
            self._progress.setVisible(False)
            QMessageBox.information(
                self,
                "Éxito",
                f"Escaneo adjuntado correctamente.\n\n"
                f"Archivo: {result['nombre_archivo']}\n"
                f"MD5: {result['hash_md5']}\n"
                f"Tamaño: {result['tamano_bytes'] // 1024} KB\n\n"
                f"La OS fue marcada como ESCANEADA.",
            )
            # Limpiar formulario
            self._selected_os    = None
            self._selected_file  = ""
            self._txt_folio.setCurrentText("")
            self._txt_file.clear()
            self._lbl_os_info.setText("—  Sin OS seleccionada")
            self._lbl_os_info.setStyleSheet("color:#86868B; font-size:12px;")
            self._lbl_file_info.setText("—  Sin archivo seleccionado")
            self._lbl_file_info.setStyleSheet("color:#86868B; font-size:12px;")
            self._btn_adjuntar.setEnabled(False)

        except Exception as exc:
            self._progress.setVisible(False)
            self._btn_adjuntar.setEnabled(True)
            logger.error(f"Error al adjuntar escaneo: {exc}")
            QMessageBox.critical(self, "Error al Adjuntar", str(exc))

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens
        is_compact = (profile == ResponsiveProfile.COMPACT)
        is_uw = (profile == ResponsiveProfile.ULTRAWIDE)
        p = get_density_tokens(profile)["page_pad"]
        if hasattr(self, "_root_lay") and self._root_lay is not None:
            self._root_lay.setContentsMargins(p, max(10, p), p, max(14, p))
            self._root_lay.setSpacing(10 if is_compact else 16)
        if hasattr(self, "_body") and self._body is not None:
            self._body.setMaximumWidth(1080 if is_uw else 16777215)
