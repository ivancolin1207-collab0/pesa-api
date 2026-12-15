"""
firma_widget.py — Módulo Corporativo de Firma Digital (PyQt6)
------------------------------------------------------------
Provee:
  - DrawingCanvas: lienzo táctil/mouse con línea guía horizontal, validación real de trazo
    y exportación PNG transparente de alta resolución (>= 560x220px).
  - PesaSignatureDialog: modal corporativo reutilizable con Limpiar, Cancelar y Guardar Firma
    (sin cierres silenciosos y con retorno explícito del PNG Base64).
  - FirmaWidget: pantalla Mi Firma con previsualización responsiva, trabajadores asíncronos
    en QThread (nunca congela el hilo UI) y notificaciones limpias.
"""
from __future__ import annotations

import base64
import logging
import weakref
from typing import Optional

from PyQt6.QtCore import Qt, QPointF, QRectF, QThread, QRunnable, QThreadPool, QTimer, QObject, pyqtSignal, QByteArray, QBuffer, QIODevice
from PyQt6.QtGui import QPainter, QPen, QColor, QImage, QPixmap, QPainterPath
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QMessageBox, QSizePolicy, QDialog, QLineEdit,
)

from auth.session_context import session as _session
from database.connection import db_pool

logger = logging.getLogger(__name__)

_DARK = "#1D1D1F"
_GRAY = "#6E6E73"
_LGRAY = "#D2D2D7"
_BORDER = "#E5E5EA"
_RED = "#C8102E"
_RED_HOVER = "#A60D26"
_SURFACE = "#F2F2F7"


class _AsyncResultSignal(QObject):
    finished = pyqtSignal(object, object)


_ACTIVE_FIRMA_SIGNALS: set[_AsyncResultSignal] = set()


class _AsyncFnTask(QRunnable):
    """Ejecuta una llamada de red/repositorio en QThreadPool sin bloquear la UI."""

    def __init__(self, fn, sig: _AsyncResultSignal):
        super().__init__()
        self.setAutoDelete(True)
        self._fn = fn
        self._sig = sig

    def run(self) -> None:
        try:
            res = self._fn()
            self._sig.finished.emit(res, None)
        except Exception as exc:
            self._sig.finished.emit(None, str(exc))


class _LoadFirmaWorker(QThread):
    loaded = pyqtSignal(str)
    loaded_meta = pyqtSignal(dict)
    empty = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, uid: int, parent=None):
        super().__init__(parent)
        self._uid = uid

    def run(self) -> None:
        try:
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            meta = InformeAjusteDesktopRepo().obtener_mi_firma() or {}
            b64 = str(meta.get("firma_base64") or "").strip()
            self.loaded_meta.emit(meta)
            if b64:
                self.loaded.emit(b64)
            else:
                self.empty.emit()
        except Exception as exc:
            logger.error("Error cargando firma desde servidor: %s", exc)
            self.failed.emit(str(exc))


class _SaveFirmaWorker(QThread):
    saved_ok = pyqtSignal(str, int)
    failed = pyqtSignal(str)

    def __init__(self, uid: int, b64_png: str, puesto_firma: Optional[str] = None, parent=None):
        super().__init__(parent)
        self._uid = uid
        self._b64 = b64_png
        self._puesto = (puesto_firma or "").strip() or None

    def run(self) -> None:
        closed_orders: list[tuple] = []
        try:
            from services.api_client import api_client
            from services.informe_ajuste_service import sanear_firma_png_b64

            b64_clean = sanear_firma_png_b64(self._b64)
            if api_client.should_use_api():
                body = {"firma_base64": b64_clean}
                if self._puesto is not None:
                    body["puesto_firma"] = self._puesto
                resp = api_client.put(
                    "/api/usuarios/mi-firma",
                    json_body=body,
                    timeout=(10.0, 30.0),
                )
                if getattr(resp, "status_code", 0) != 200:
                    detail = ""
                    try:
                        detail = str((resp.json() or {}).get("detail") or "")
                    except Exception:
                        detail = str(getattr(resp, "text", "") or "")[:200]
                    raise RuntimeError(detail or f"Error guardando firma (HTTP {getattr(resp, 'status_code', 0)})")
                self.saved_ok.emit(b64_clean, 0)
                return

            with db_pool.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE cat_tecnicos
                        SET firma_digital = %s,
                            firma_base64 = %s,
                            puesto_firma = COALESCE(%s, puesto_firma),
                            firma_actualizada_at = CURRENT_TIMESTAMP,
                            firma_solicitada_tablet = FALSE,
                            firma_solicitada_at = NULL
                        WHERE id = %s
                        RETURNING id
                        """,
                        (b64_clean, b64_clean, self._puesto, self._uid),
                    )
                    upd_tec = cur.fetchone()
                    if not upd_tec:
                        raise RuntimeError(f"No existe el perfil de usuario id={self._uid} en PostgreSQL.")

                    cur.execute(
                        """
                        SELECT id, folio_os FROM ordenes_servicio
                        WHERE id_tecnico = %s
                          AND (
                            estado IN ('CERRADA', 'CERRADO', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'COMPLETADA_FISICA', 'FIRMADA')
                            OR estatus IN ('Cerrado', 'CERRADO', 'Cerrada')
                          )
                        """,
                        (self._uid,),
                    )
                    closed_orders = cur.fetchall() or []

                    if closed_orders:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET firma_tecnico_b64 = %s,
                                firma_tecnico = %s,
                                updated_at = NOW()
                            WHERE id_tecnico = %s
                              AND (
                                estado IN ('CERRADA', 'CERRADO', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'COMPLETADA_FISICA', 'FIRMADA')
                                OR estatus IN ('Cerrado', 'CERRADO', 'Cerrada')
                              )
                            """,
                            (b64_clean, b64_clean, self._uid),
                        )
                conn.commit()

            # Regenerar PDFs fuera de la transacción PG en segundo plano
            if closed_orders:
                try:
                    from services.pdf_router import regenerar_pdf
                    for os_id, folio in closed_orders:
                        try:
                            regenerar_pdf(os_id, folio, force=True)
                        except Exception as exc_pdf:
                            logger.warning("No se pudo regenerar PDF %s con firma: %s", folio, exc_pdf)
                except Exception as exc_router:
                    logger.warning("pdf_router no disponible: %s", exc_router)

            self.saved_ok.emit(b64_clean, len(closed_orders))
        except Exception as exc:
            logger.error("Error guardando firma en servidor: %s", exc)
            self.failed.emit(str(exc))


class DrawingCanvas(QWidget):
    """Canvas de firma táctil/mouse con exportación PNG transparente nítida (>= 560x220)."""
    signature_changed = pyqtSignal()

    def __init__(self, placeholder: str = "Firme aquí sobre la línea guía", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._placeholder = placeholder
        self._strokes: list[list[QPointF]] = []
        self._current_stroke: list[QPointF] = []
        self._preloaded_pixmap: Optional[QPixmap] = None
        self._drawing = False
        self.setObjectName("pesa_signature_canvas")
        self.setProperty("pesa_force_light", True)
        self.setMinimumSize(420, 190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.setStyleSheet(
            "QWidget#pesa_signature_canvas { "
            "background: #FFFFFF; border: 1.5px solid #38383A; border-radius: 8px; }"
        )

    def set_base64_image(self, b64_data: str) -> bool:
        """Precarga una firma PNG existente (Base64) como fondo dibujado."""
        clean = str(b64_data or "").strip()
        if clean.startswith("data:image") and "base64," in clean:
            clean = clean.split("base64,", 1)[-1].strip()
        if not clean:
            return False
        try:
            raw = base64.b64decode(clean)
            pix = QPixmap()
            if pix.loadFromData(raw) and not pix.isNull():
                self._strokes.clear()
                self._current_stroke.clear()
                self._preloaded_pixmap = pix
                self.update()
                self.signature_changed.emit()
                return True
        except Exception:
            pass
        return False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._preloaded_pixmap = None
            self._drawing = True
            self._current_stroke = [QPointF(event.position())]

    def mouseMoveEvent(self, event):
        if self._drawing and (event.buttons() & Qt.MouseButton.LeftButton):
            self._current_stroke.append(QPointF(event.position()))
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drawing:
            self._drawing = False
            if self._current_stroke:
                self._strokes.append(self._current_stroke)
                self._current_stroke = []
                self.update()
                self.signature_changed.emit()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Fondo blanco limpio con borde sutil interno
        rect = self.rect()
        p.fillRect(rect, QColor("#FFFFFF"))

        # Línea guía horizontal corporativa (enteros seguros QPainter)
        guide_y = int(round(rect.height() * 0.74))
        p.setPen(QPen(QColor("#E5E7EB"), 1.0, Qt.PenStyle.SolidLine))
        p.drawLine(20, guide_y, max(24, rect.width() - 20), guide_y)

        if self._preloaded_pixmap is not None and not self._preloaded_pixmap.isNull():
            scaled = self._preloaded_pixmap.scaled(
                max(10, rect.width() - 24),
                max(10, rect.height() - 24),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            x0 = int(round((rect.width() - scaled.width()) / 2))
            y0 = int(round((rect.height() - scaled.height()) / 2))
            p.drawPixmap(x0, y0, scaled)
            p.end()
            return

        if not self._strokes and not self._current_stroke:
            p.setPen(QColor("#9CA3AF"))
            font = p.font()
            font.setPointSize(11)
            p.setFont(font)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._placeholder)
            p.end()
            return

        pen = QPen(
            QColor("#000000"),
            3.0,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)

        for stroke in self._strokes + ([self._current_stroke] if self._current_stroke else []):
            if len(stroke) < 2:
                if stroke:
                    p.drawPoint(stroke[0])
                continue
            path = QPainterPath()
            path.moveTo(stroke[0])
            for pt in stroke[1:]:
                path.lineTo(pt)
            p.drawPath(path)
        p.end()

    def clear(self):
        self._strokes.clear()
        self._current_stroke.clear()
        self._preloaded_pixmap = None
        self._drawing = False
        self.update()
        self.signature_changed.emit()

    def is_empty(self) -> bool:
        if self._preloaded_pixmap is not None and not self._preloaded_pixmap.isNull():
            return False
        total_pts = sum(len(s) for s in self._strokes)
        return len(self._strokes) == 0 or total_pts < 2

    def get_base64(self, min_width: int = 560, min_height: int = 220) -> str:
        """Retorna la firma como imagen PNG RGB opaca sobre fondo blanco (#FFFFFF) en Base64."""
        if self.is_empty():
            return ""
        if self._preloaded_pixmap is not None and not self._strokes:
            out_w = max(min_width, self._preloaded_pixmap.width())
            out_h = max(min_height, self._preloaded_pixmap.height())
            img_pre = QImage(out_w, out_h, QImage.Format.Format_RGB32)
            img_pre.fill(QColor("#FFFFFF"))
            p_pre = QPainter(img_pre)
            p_pre.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            scaled = self._preloaded_pixmap.scaled(
                out_w, out_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            p_pre.drawPixmap((out_w - scaled.width()) // 2, (out_h - scaled.height()) // 2, scaled)
            p_pre.end()
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            img_pre.save(buf, "PNG")
            return bytes(ba.toBase64()).decode("ascii")

        src_w = max(1, self.width())
        src_h = max(1, self.height())
        out_w = max(min_width, src_w)
        out_h = max(min_height, src_h)

        img = QImage(out_w, out_h, QImage.Format.Format_RGB32)
        img.fill(QColor("#FFFFFF"))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        sx = out_w / float(src_w)
        sy = out_h / float(src_h)
        pen = QPen(
            QColor("#000000"),
            3.2 * min(sx, sy),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)

        for stroke in self._strokes:
            if len(stroke) < 2:
                if stroke:
                    p.drawPoint(QPointF(stroke[0].x() * sx, stroke[0].y() * sy))
                continue
            path = QPainterPath()
            path.moveTo(QPointF(stroke[0].x() * sx, stroke[0].y() * sy))
            for pt in stroke[1:]:
                path.lineTo(QPointF(pt.x() * sx, pt.y() * sy))
            p.drawPath(path)
        p.end()

        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        return bytes(ba.toBase64()).decode("ascii")

    # Alias estándar usado por diálogos digitales
    def to_base64_png(self) -> str:
        return self.get_base64()


class PesaSignatureDialog(QDialog):
    """
    Modal corporativo reutilizable para capturar firma del técnico con validación,
    guardado en BD opcional, deshabilitación mientras guarda y retorno explícito del PNG Base64.
    """

    def __init__(
        self,
        title: str = "Captura de Firma Digital",
        subtitle: str = "Traza tu firma sobre la línea guía. Se insertará automáticamente en tus órdenes y PDFs.",
        uid_tecnico: Optional[int] = None,
        save_to_db: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self._uid_tecnico = uid_tecnico
        self._save_to_db = save_to_db
        self._result_b64: str = ""
        self._save_worker: Optional[_SaveFirmaWorker] = None

        self.setWindowTitle(title)
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 580, 440)
        except Exception:
            self.setMinimumSize(520, 380)
        self.setObjectName("pesa_signature_dialog")

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(14)

        lbl_title = QLabel(title)
        lbl_title.setProperty("role", "pageTitle")
        root.addWidget(lbl_title)

        lbl_sub = QLabel(subtitle)
        lbl_sub.setWordWrap(True)
        lbl_sub.setProperty("role", "muted")
        root.addWidget(lbl_sub)

        self._canvas = DrawingCanvas(parent=self)
        self._canvas.signature_changed.connect(self._on_sig_changed)
        root.addWidget(self._canvas, stretch=1)

        self._lbl_error = QLabel("")
        self._lbl_error.setWordWrap(True)
        self._lbl_error.setProperty("role", "errorText")
        self._lbl_error.hide()
        root.addWidget(self._lbl_error)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self._btn_limpiar = QPushButton("Limpiar")
        self._btn_limpiar.setFixedHeight(38)
        self._btn_limpiar.clicked.connect(self._on_limpiar)

        self._btn_cancelar = QPushButton("Cancelar")
        self._btn_cancelar.setFixedHeight(38)
        self._btn_cancelar.clicked.connect(self.reject)

        self._btn_guardar = QPushButton("Guardar Firma")
        self._btn_guardar.setFixedHeight(38)
        self._btn_guardar.setEnabled(False)
        self._btn_guardar.setProperty("variant", "primary")
        self._btn_guardar.clicked.connect(self._on_guardar)

        btn_row.addWidget(self._btn_limpiar)
        btn_row.addStretch()
        btn_row.addWidget(self._btn_cancelar)
        btn_row.addWidget(self._btn_guardar)
        root.addLayout(btn_row)

    @property
    def signature_base64(self) -> str:
        return self._result_b64

    def _on_sig_changed(self) -> None:
        self._lbl_error.hide()
        self._btn_guardar.setEnabled(not self._canvas.is_empty())

    def _on_limpiar(self) -> None:
        self._lbl_error.hide()
        self._canvas.clear()

    def _on_guardar(self) -> None:
        if self._canvas.is_empty():
            self._lbl_error.setText("Traza tu firma sobre la línea antes de guardar.")
            self._lbl_error.show()
            return

        b64 = self._canvas.get_base64()
        if not b64 or len(b64) < 32:
            self._lbl_error.setText("No se pudo generar la imagen de la firma.")
            self._lbl_error.show()
            return

        if not self._save_to_db or not self._uid_tecnico:
            self._result_b64 = b64
            self.accept()
            return

        self._set_busy(True)
        self._save_worker = _SaveFirmaWorker(int(self._uid_tecnico), b64, self)
        self._save_worker.saved_ok.connect(self._on_worker_ok)
        self._save_worker.failed.connect(self._on_worker_err)
        self._save_worker.start()

    def _set_busy(self, busy: bool) -> None:
        self._btn_guardar.setEnabled(not busy and not self._canvas.is_empty())
        self._btn_guardar.setText("Guardando..." if busy else "Guardar Firma")
        self._btn_limpiar.setEnabled(not busy)
        self._btn_cancelar.setEnabled(not busy)

    def _on_worker_ok(self, b64: str, _regen_count: int) -> None:
        self._set_busy(False)
        self._result_b64 = b64
        self.accept()

    def _on_worker_err(self, err: str) -> None:
        self._set_busy(False)
        self._lbl_error.setText(f"No se pudo guardar en servidor: {err}")
        self._lbl_error.show()

    @classmethod
    def capturar(
        cls,
        parent=None,
        title: str = "Captura de Firma Digital",
        subtitle: str = "Traza tu firma sobre la línea guía. Se aplicará en tus órdenes y PDFs.",
        uid_tecnico: Optional[int] = None,
        save_to_db: bool = True,
    ) -> str:
        dlg = cls(
            title=title,
            subtitle=subtitle,
            uid_tecnico=uid_tecnico,
            save_to_db=save_to_db,
            parent=parent,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return dlg.signature_base64
        return ""


class FirmaWidget(QWidget):
    """Pantalla Mi Firma conectada 100% a Render PostgreSQL con sincronización Windows ↔ Tablet."""

    firma_guardada = pyqtSignal(str)
    _POLL_INTERVAL_MS = 3500
    _MAX_POLL_TICKS = 90

    def __init__(self, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._current_b64: str = ""
        self._current_meta: dict = {}
        self._current_pixmap: Optional[QPixmap] = None
        self._load_worker: Optional[_LoadFirmaWorker] = None
        self._save_worker: Optional[_SaveFirmaWorker] = None
        self._tablet_requested: bool = False
        self._poll_count: int = 0
        self._poll_in_flight: bool = False
        self._req_in_flight: bool = False
        self._is_closed: bool = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self._POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._on_poll_tick)

        self._setup_ui()

    def _run_async(self, fn, callback) -> None:
        sig = _AsyncResultSignal()
        _ACTIVE_FIRMA_SIGNALS.add(sig)
        weak_self = weakref.ref(self)

        def _done(res, err):
            _ACTIVE_FIRMA_SIGNALS.discard(sig)
            sig.deleteLater()
            w = weak_self()
            if w is None or w._is_closed:
                return
            try:
                callback(res, err)
            except RuntimeError:
                pass

        sig.finished.connect(_done)
        QThreadPool.globalInstance().start(_AsyncFnTask(fn, sig))

    def _setup_ui(self):
        from ui.responsive import make_vertical_scroll
        self.setObjectName("firma_widget_root")
        self.setProperty("canvas", True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._body = QWidget()
        self._body.setProperty("canvas", True)
        main_lay = QVBoxLayout(self._body)
        self._main_lay = main_lay
        main_lay.setContentsMargins(24, 20, 24, 24)
        main_lay.setSpacing(14)

        hdr = QLabel("Mi Firma Digital")
        hdr.setProperty("role", "pageTitle")
        main_lay.addWidget(hdr)

        sub = QLabel(
            "Registra o actualiza tu firma autógrafa digital. Se sincroniza con Render y se inserta "
            "automáticamente en Órdenes de Servicio, formatos de campo e Informes de Ajuste PDF."
        )
        sub.setWordWrap(True)
        sub.setProperty("role", "muted")
        main_lay.addWidget(sub)

        card = QFrame()
        card.setObjectName("firma_profile_card")
        card.setProperty("card", True)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(24, 22, 24, 22)
        card_lay.setSpacing(14)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._status_dot = QFrame()
        self._status_dot.setFixedSize(6, 6)
        self._status_dot.setStyleSheet("background: #6E6E73; border-radius: 3px; border: none;")
        status_row.addWidget(self._status_dot)

        self._lbl_status = QLabel("Consultando perfil de firma en Render...")
        self._lbl_status.setProperty("role", "muted")
        status_row.addWidget(self._lbl_status)
        status_row.addStretch()

        self._lbl_meta = QLabel("")
        self._lbl_meta.setProperty("role", "muted")
        self._lbl_meta.setStyleSheet("font-size: 12px; color: #6E6E73; background: transparent;")
        status_row.addWidget(self._lbl_meta)
        card_lay.addLayout(status_row)

        # Banner no bloqueante cuando hay solicitud activa hacia Tablet
        self._tablet_banner = QFrame()
        self._tablet_banner.setObjectName("pesa_tablet_wait_banner")
        self._tablet_banner.setStyleSheet(
            "QFrame#pesa_tablet_wait_banner { "
            "background: rgba(200, 16, 46, 0.08); border: 1px solid #C8102E; border-radius: 10px; }"
        )
        banner_lay = QHBoxLayout(self._tablet_banner)
        banner_lay.setContentsMargins(14, 10, 14, 10)
        banner_lay.setSpacing(10)
        b_dot = QFrame()
        b_dot.setFixedSize(8, 8)
        b_dot.setStyleSheet("background: #C8102E; border-radius: 4px; border: none;")
        banner_lay.addWidget(b_dot)
        self._lbl_banner = QLabel(
            "Solicitud enviada a la Tablet — firma ahí en Mi Firma o Recabar Firmas; "
            "se sincronizará automáticamente aquí."
        )
        self._lbl_banner.setWordWrap(True)
        self._lbl_banner.setStyleSheet("font-size: 12.5px; font-weight: 600; background: transparent;")
        banner_lay.addWidget(self._lbl_banner, 1)
        self._btn_cancelar_solicitud = QPushButton("Cancelar solicitud")
        self._btn_cancelar_solicitud.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancelar_solicitud.setFixedHeight(30)
        self._btn_cancelar_solicitud.clicked.connect(self._on_cancelar_solicitud_tablet)
        banner_lay.addWidget(self._btn_cancelar_solicitud)
        self._tablet_banner.hide()
        card_lay.addWidget(self._tablet_banner)

        # Campo editable de puesto/cargo que aparece debajo de la firma en los PDF
        puesto_row = QHBoxLayout()
        puesto_row.setSpacing(10)
        lbl_puesto = QLabel("Puesto para firma")
        lbl_puesto.setStyleSheet("font-size: 12.5px; font-weight: 600; background: transparent;")
        self._inp_puesto_firma = QLineEdit()
        self._inp_puesto_firma.setObjectName("inp_puesto_firma")
        self._inp_puesto_firma.setFixedHeight(36)
        self._inp_puesto_firma.setPlaceholderText("Ej. Jefe de Servicio, Director General, Técnico de Servicio")
        self._btn_guardar_puesto = QPushButton("Guardar Puesto")
        self._btn_guardar_puesto.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_guardar_puesto.setFixedHeight(36)
        self._btn_guardar_puesto.clicked.connect(self._on_guardar_puesto_clicked)
        puesto_row.addWidget(lbl_puesto)
        puesto_row.addWidget(self._inp_puesto_firma, 1)
        puesto_row.addWidget(self._btn_guardar_puesto)
        card_lay.addLayout(puesto_row)

        lbl_puesto_hint = QLabel("Se muestra debajo de tu firma en los Informes de Ajuste PDF (Nombre - Puesto).")
        lbl_puesto_hint.setProperty("role", "muted")
        lbl_puesto_hint.setStyleSheet("font-size: 11.5px; color: #6E6E73; background: transparent;")
        card_lay.addWidget(lbl_puesto_hint)

        self._img_preview = QLabel("Sin firma registrada")
        self._img_preview.setObjectName("pesa_signature_preview")
        self._img_preview.setProperty("pesa_force_light", True)
        self._img_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_preview.setMinimumHeight(210)
        self._img_preview.setStyleSheet(
            "QLabel#pesa_signature_preview { "
            "border: 1px dashed #38383A; border-radius: 10px; background: #FFFFFF; "
            "color: #6E6E73; font-size: 13px; }"
        )
        card_lay.addWidget(self._img_preview)

        self._canvas = DrawingCanvas(parent=card)
        self._canvas.hide()
        self._canvas.signature_changed.connect(self._on_signature_changed)
        card_lay.addWidget(self._canvas)

        btn_lay = QHBoxLayout()
        btn_lay.setSpacing(10)

        self._btn_tablet = QPushButton("Capturar Firma en Tablet")
        self._btn_tablet.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_tablet.setFixedHeight(38)
        self._btn_tablet.setProperty("variant", "primary")
        self._btn_tablet.clicked.connect(self._on_solicitar_tablet)

        self._btn_sincronizar = QPushButton("Sincronizar Firma")
        self._btn_sincronizar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sincronizar.setFixedHeight(38)
        self._btn_sincronizar.clicked.connect(self._on_sincronizar_clicked)

        self._btn_modal = QPushButton("Capturar en PC (Modal)")
        self._btn_modal.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_modal.setFixedHeight(38)
        self._btn_modal.clicked.connect(self._on_abrir_modal)

        self._btn_reemplazar = QPushButton("Reemplazar en PC")
        self._btn_reemplazar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reemplazar.setFixedHeight(38)
        self._btn_reemplazar.clicked.connect(self._on_reemplazar_clicked)
        self._btn_reemplazar.hide()

        self._btn_limpiar = QPushButton("Limpiar")
        self._btn_limpiar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_limpiar.setFixedHeight(38)
        self._btn_limpiar.clicked.connect(self._canvas.clear)
        self._btn_limpiar.hide()

        self._btn_cancelar = QPushButton("Cancelar")
        self._btn_cancelar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancelar.setFixedHeight(38)
        self._btn_cancelar.clicked.connect(self._on_cancelar_edicion)
        self._btn_cancelar.hide()

        self._btn_guardar = QPushButton("Guardar y Sincronizar Firma")
        self._btn_guardar.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_guardar.setFixedHeight(38)
        self._btn_guardar.setProperty("variant", "primary")
        self._btn_guardar.clicked.connect(self._on_guardar_clicked)
        self._btn_guardar.hide()

        btn_lay.addWidget(self._btn_tablet)
        btn_lay.addWidget(self._btn_sincronizar)
        btn_lay.addStretch()
        btn_lay.addWidget(self._btn_modal)
        btn_lay.addWidget(self._btn_reemplazar)
        btn_lay.addWidget(self._btn_cancelar)
        btn_lay.addWidget(self._btn_limpiar)
        btn_lay.addWidget(self._btn_guardar)

        card_lay.addLayout(btn_lay)
        main_lay.addWidget(card)
        main_lay.addStretch()

        scroll = make_vertical_scroll(self._body)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        outer.addWidget(scroll, 1)

    def showEvent(self, event):
        self._is_closed = False
        super().showEvent(event)
        self._load_signature()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._stop_polling()

    def closeEvent(self, event):
        self._is_closed = True
        self._stop_polling()
        for w in (self._load_worker, self._save_worker):
            if w is not None and w.isRunning():
                w.wait(400)
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_scaled_preview()

    def _current_uid(self) -> Optional[int]:
        if not _session or not _session.is_authenticated:
            return None
        return _session.id_tecnico or _session.user_id

    def _load_signature(self):
        uid = self._current_uid()
        if not uid:
            self._set_status("Sin usuario autenticado activo.", "#D97706")
            self._sync_action_buttons(tiene_firma=False)
            return
        if self._load_worker is not None and self._load_worker.isRunning():
            return
        self._load_worker = _LoadFirmaWorker(int(uid), self)
        self._load_worker.loaded_meta.connect(self._on_firma_meta_loaded)
        self._load_worker.loaded.connect(self._on_firma_loaded)
        self._load_worker.empty.connect(self._on_firma_empty)
        self._load_worker.failed.connect(self._on_firma_load_error)
        self._load_worker.start()

    def _set_status(self, text: str, dot_color: str) -> None:
        from ui.theme import PALETTE as _P
        self._lbl_status.setText(text)
        self._lbl_status.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {_P['text_primary']}; background: transparent;"
        )
        self._status_dot.setStyleSheet(f"background: {dot_color}; border-radius: 3px; border: none;")

    def _sync_action_buttons(self, tiene_firma: bool) -> None:
        if self._canvas.isVisible():
            self._btn_tablet.hide()
            self._btn_sincronizar.hide()
            self._btn_modal.hide()
            self._btn_reemplazar.hide()
            self._btn_cancelar.show()
            self._btn_limpiar.show()
            self._btn_guardar.show()
            return

        self._btn_cancelar.hide()
        self._btn_limpiar.hide()
        self._btn_guardar.hide()
        self._btn_tablet.show()
        self._btn_sincronizar.show()
        self._btn_modal.show()

        if tiene_firma:
            self._btn_tablet.setText("Actualizar en Tablet")
            self._btn_tablet.setProperty("variant", "")
            self._btn_reemplazar.show()
        else:
            self._btn_tablet.setText("Capturar Firma en Tablet")
            self._btn_tablet.setProperty("variant", "primary")
            # Sin firma registrada no debe mostrarse "Reemplazar Firma"
            self._btn_reemplazar.hide()
        try:
            self._btn_tablet.style().unpolish(self._btn_tablet)
            self._btn_tablet.style().polish(self._btn_tablet)
        except Exception:
            pass

    def _update_meta_label(self, meta: dict) -> None:
        parts = []
        puesto = str(meta.get("puesto_firma") or "").strip()
        if puesto:
            parts.append(f"Cargo: {puesto}")
        upd = str(meta.get("firma_actualizada_at") or "").strip()
        if upd:
            parts.append(f"Actualizada: {upd[:16].replace('T', ' ')}")
        self._lbl_meta.setText(" · ".join(parts))

    def _on_firma_meta_loaded(self, meta: dict) -> None:
        self._current_meta = dict(meta or {})
        self._update_meta_label(self._current_meta)
        puesto_srv = str(self._current_meta.get("puesto_firma") or "").strip()
        if hasattr(self, "_inp_puesto_firma") and not self._inp_puesto_firma.hasFocus():
            self._inp_puesto_firma.setText(puesto_srv)
        solicitada = bool(self._current_meta.get("firma_solicitada_tablet"))
        self._tablet_requested = solicitada
        if solicitada:
            self._tablet_banner.show()
            if self.isVisible():
                self._start_polling()
        else:
            self._tablet_banner.hide()
            self._stop_polling()

    def _on_firma_loaded(self, b64: str) -> None:
        self._show_preview(b64)

    def _on_firma_empty(self) -> None:
        self._current_b64 = ""
        self._current_pixmap = None
        self._img_preview.show()
        self._canvas.hide()
        self._img_preview.setPixmap(QPixmap())
        self._img_preview.setText("Sin firma registrada — usa Tablet o Capturar en PC")
        self._set_status("Sin firma registrada — captura tu firma para comenzar.", "#D97706")
        self._sync_action_buttons(tiene_firma=False)

    def _on_firma_load_error(self, err: str) -> None:
        self._set_status("No se pudo consultar la firma en Render.", "#C8102E")
        self._img_preview.setText(f"Error de conexión con Render: {err}")
        self._sync_action_buttons(tiene_firma=bool(self._current_b64))

    def _show_preview(self, b64_data: str):
        self._current_b64 = b64_data
        self._img_preview.show()
        self._canvas.hide()
        self._sync_action_buttons(tiene_firma=True)
        self._set_status("Firma registrada y sincronizada en Render", "#16A34A")

        clean = b64_data
        if clean.startswith("data:image") and "base64," in clean:
            clean = clean.split("base64,", 1)[-1]

        try:
            raw_bytes = base64.b64decode(clean.strip())
            img = QImage()
            if img.loadFromData(raw_bytes) and not img.isNull():
                self._current_pixmap = QPixmap.fromImage(img)
                self._refresh_scaled_preview()
            else:
                self._current_pixmap = None
                self._img_preview.setText("Formato de imagen inválido")
        except Exception:
            self._current_pixmap = None
            self._img_preview.setText("Error decodificando firma")

    def _refresh_scaled_preview(self) -> None:
        if self._current_pixmap is None or self._current_pixmap.isNull():
            return
        w = max(280, self._img_preview.width() - 24)
        h = max(140, self._img_preview.height() - 24)
        self._img_preview.setPixmap(
            self._current_pixmap.scaled(
                w, h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _start_polling(self) -> None:
        if not self._poll_timer.isActive():
            self._poll_count = 0
            self._poll_timer.start()

    def _stop_polling(self) -> None:
        if self._poll_timer.isActive():
            self._poll_timer.stop()

    def _on_poll_tick(self) -> None:
        if not self.isVisible() or not self._current_uid():
            self._stop_polling()
            return
        if self._poll_in_flight:
            return
        self._poll_count += 1
        if self._poll_count > self._MAX_POLL_TICKS:
            self._stop_polling()
            self._lbl_banner.setText(
                "Espera automática pausada (5 min). Firma en la Tablet y pulsa «Sincronizar Firma»."
            )
            return
        self._poll_in_flight = True
        prev_b64 = self._current_b64
        prev_upd = str(self._current_meta.get("firma_actualizada_at") or "")

        def _fetch():
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            return InformeAjusteDesktopRepo().obtener_mi_firma()

        def _done(res, err):
            self._poll_in_flight = False
            if err or not isinstance(res, dict):
                return
            b64 = str(res.get("firma_base64") or "").strip()
            sol = bool(res.get("firma_solicitada_tablet"))
            upd = str(res.get("firma_actualizada_at") or "")
            self._current_meta = dict(res)
            self._update_meta_label(res)
            arrived = bool(b64) and (not sol or b64 != prev_b64 or (upd and upd != prev_upd))
            if arrived:
                self._tablet_requested = False
                self._tablet_banner.hide()
                self._stop_polling()
                self._show_preview(b64)
                self.firma_guardada.emit(b64)
                self._notify_saved("Firma recibida y sincronizada desde la Tablet")

        self._run_async(_fetch, _done)

    def _on_solicitar_tablet(self) -> None:
        if self._req_in_flight or not self._current_uid():
            return
        self._req_in_flight = True
        self._btn_tablet.setEnabled(False)
        self._btn_tablet.setText("Enviando a Tablet...")

        def _call():
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            return InformeAjusteDesktopRepo().solicitar_firma_tablet()

        def _done(res, err):
            self._req_in_flight = False
            self._btn_tablet.setEnabled(True)
            self._sync_action_buttons(tiene_firma=bool(self._current_b64))
            if err:
                QMessageBox.warning(self, "Solicitud a Tablet", f"No se pudo enviar la solicitud:\n{err}")
                return
            self._tablet_requested = True
            self._lbl_banner.setText(
                "Solicitud enviada a la Tablet — firma ahí en Mi Firma o Recabar Firmas; "
                "se sincronizará automáticamente aquí."
            )
            self._tablet_banner.show()
            self._start_polling()
            self._notify_saved("Solicitud enviada a la Tablet Android")

        self._run_async(_call, _done)

    def _on_cancelar_solicitud_tablet(self) -> None:
        if self._req_in_flight:
            return
        self._stop_polling()
        self._tablet_banner.hide()
        self._tablet_requested = False

        def _call():
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            return InformeAjusteDesktopRepo().cancelar_solicitud_tablet()

        self._run_async(_call, lambda _r, _e: None)

    def _on_sincronizar_clicked(self) -> None:
        if self._req_in_flight or not self._current_uid():
            return
        self._req_in_flight = True
        self._btn_sincronizar.setEnabled(False)
        self._btn_sincronizar.setText("Sincronizando...")

        def _call():
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            return InformeAjusteDesktopRepo().obtener_mi_firma()

        def _done(res, err):
            self._req_in_flight = False
            self._btn_sincronizar.setEnabled(True)
            self._btn_sincronizar.setText("Sincronizar Firma")
            if err or not isinstance(res, dict):
                self._on_firma_load_error(str(err or "Respuesta inválida"))
                return
            self._on_firma_meta_loaded(res)
            b64 = str(res.get("firma_base64") or "").strip()
            if b64:
                self._show_preview(b64)
                self.firma_guardada.emit(b64)
                self._notify_saved("Firma sincronizada desde Render")
            else:
                self._on_firma_empty()

        self._run_async(_call, _done)

    def _on_abrir_modal(self):
        uid = self._current_uid()
        b64 = PesaSignatureDialog.capturar(
            parent=self,
            title="Capturar Firma Digital en PC",
            uid_tecnico=uid,
            save_to_db=bool(uid),
        )
        if b64:
            self._tablet_requested = False
            self._tablet_banner.hide()
            self._stop_polling()
            self._show_preview(b64)
            self.firma_guardada.emit(b64)
            self._notify_saved("Firma guardada y sincronizada en Render")

    def _on_reemplazar_clicked(self):
        self._img_preview.hide()
        self._canvas.show()
        self._canvas.clear()

        self._sync_action_buttons(tiene_firma=bool(self._current_b64))
        self._btn_guardar.setEnabled(False)
        self._set_status("Traza tu nueva firma en el recuadro:", "#111827")

    def _on_cancelar_edicion(self):
        self._canvas.hide()
        if self._current_b64:
            self._show_preview(self._current_b64)
        else:
            self._on_firma_empty()

    def _on_signature_changed(self):
        self._btn_guardar.setEnabled(not self._canvas.is_empty())

    def _on_guardar_puesto_clicked(self) -> None:
        uid = self._current_uid()
        if not uid:
            QMessageBox.warning(self, "Error", "No se identificó el ID de usuario en sesión.")
            return
        puesto = self._inp_puesto_firma.text().strip()
        if not puesto:
            QMessageBox.warning(self, "Validación", "Ingresa tu puesto o cargo para la firma en PDF (ej. Jefe de Servicio).")
            self._inp_puesto_firma.setFocus()
            return
        self._btn_guardar_puesto.setEnabled(False)
        self._btn_guardar_puesto.setText("Guardando...")

        def _call():
            from services.informe_ajuste_service import InformeAjusteDesktopRepo
            return InformeAjusteDesktopRepo().guardar_puesto_firma(puesto, uid=int(uid))

        def _done(res, err):
            self._btn_guardar_puesto.setEnabled(True)
            self._btn_guardar_puesto.setText("Guardar Puesto")
            if err:
                QMessageBox.critical(self, "Puesto para firma", f"No se pudo guardar el puesto:\n{err}")
                return
            if isinstance(res, dict):
                self._current_meta.update(res)
                self._update_meta_label(self._current_meta)
            self._notify_saved(f"Puesto para firma actualizado: {puesto}")

        self._run_async(_call, _done)

    def _on_guardar_clicked(self):
        uid = self._current_uid()
        if not uid:
            QMessageBox.warning(self, "Error", "No se identificó el ID de usuario en sesión.")
            return

        b64 = self._canvas.get_base64()
        if not b64:
            QMessageBox.warning(self, "Validación", "Traza tu firma antes de guardar.")
            return

        self._btn_guardar.setText("Guardando...")
        self._btn_guardar.setEnabled(False)
        self._btn_limpiar.setEnabled(False)
        self._btn_cancelar.setEnabled(False)

        puesto_txt = self._inp_puesto_firma.text().strip() if hasattr(self, "_inp_puesto_firma") else ""
        self._save_worker = _SaveFirmaWorker(int(uid), b64, puesto_firma=puesto_txt or None, parent=self)
        self._save_worker.saved_ok.connect(self._on_save_worker_ok)
        self._save_worker.failed.connect(self._on_save_worker_err)
        self._save_worker.start()

    def _on_save_worker_ok(self, b64: str, regen_count: int) -> None:
        self._btn_guardar.setText("Guardar y Sincronizar Firma")
        self._btn_limpiar.setEnabled(True)
        self._btn_cancelar.setEnabled(True)
        self._tablet_requested = False
        self._tablet_banner.hide()
        self._stop_polling()
        self._show_preview(b64)
        self.firma_guardada.emit(b64)
        msg = "Firma guardada correctamente en Render"
        if regen_count:
            msg = f"Firma guardada correctamente ({regen_count} PDF(s) actualizados)"
        self._notify_saved(msg)

    def _on_save_worker_err(self, err: str) -> None:
        self._btn_guardar.setText("Guardar y Sincronizar Firma")
        self._btn_guardar.setEnabled(not self._canvas.is_empty())
        self._btn_limpiar.setEnabled(True)
        self._btn_cancelar.setEnabled(True)
        QMessageBox.critical(self, "Error", f"No se pudo guardar la firma:\n{err}")

    def _notify_saved(self, msg: str) -> None:
        win = self.window()
        if hasattr(win, "show_toast"):
            try:
                win.show_toast(msg)
                return
            except Exception:
                pass
        QMessageBox.information(self, "Firma Digital", msg)

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens
        is_compact = (profile == ResponsiveProfile.COMPACT)
        is_uw = (profile == ResponsiveProfile.ULTRAWIDE)
        p = get_density_tokens(profile)["page_pad"]
        if hasattr(self, "_main_lay") and self._main_lay is not None:
            self._main_lay.setContentsMargins(p, max(10, p), p, max(12, p))
            self._main_lay.setSpacing(10 if is_compact else 16)
        if hasattr(self, "_body") and self._body is not None:
            self._body.setMaximumWidth(1080 if is_uw else 16777215)
        if hasattr(self, "_img_preview") and self._img_preview is not None:
            self._img_preview.setMinimumHeight(165 if is_compact else 210)
