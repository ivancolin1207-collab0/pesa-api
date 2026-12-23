# -*- coding: utf-8 -*-
"""
dashboard_widget.py -- Dashboard estilo macOS / Apple Desktop Application.
Resumen Operativo de Servicios con KPI Cards, tabla de OS y sincronizacion Offline-First.
Reescritura completa v4.1 -- Agrupacion por lotes (Batch Grouping) con QTreeWidget.
"""
from __future__ import annotations

import logging
import os
from datetime import date, timedelta
from typing import Any, Optional

from PyQt6.QtCore import (
    Qt, pyqtSignal, QTimer, QPoint, QSize, QRect, QDate, QTime, QThread, QObject, QRunnable, QThreadPool, pyqtSlot
)
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QFrame, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QScrollArea, QSizePolicy, QAbstractItemView, QAbstractScrollArea,
    QMessageBox, QButtonGroup, QStyledItemDelegate, QStyleOptionViewItem,
    QStyle, QComboBox, QMenu, QDialog, QFormLayout, QDialogButtonBox,
    QTextEdit, QLineEdit, QDateEdit, QTimeEdit, QSpacerItem, QProgressDialog,
    QGraphicsDropShadowEffect, QCheckBox, QFileDialog,
    QTreeWidget, QTreeWidgetItem, QTabWidget,
)
from PyQt6.QtGui import (
    QColor, QBrush, QFont, QAction, QPainter, QPainterPath, QFontMetrics, QPen
)

logger = logging.getLogger(__name__)

# -- Dependencias opcionales --------------------------------------------------
try:
    from database.connection import db_pool as _db_pool
    _DEPS_OK = True
    _HAS_DB = True
except ImportError:
    _DEPS_OK = False
    _HAS_DB = False
    _db_pool = None

try:
    from auth.session_context import session
    _HAS_SESSION = True
except ImportError:
    _HAS_SESSION = False
    session = None

try:
    from sync_manager import sync_manager as _sync_manager
    _HAS_SYNC = True
except ImportError:
    _HAS_SYNC = False
    _sync_manager = None

try:
    from config import OFFLINE_SYNC_INTERVAL_MS as _SYNC_INTERVAL_MS
except ImportError:
    _SYNC_INTERVAL_MS = 300_000  # 5 minutos

import re
import json
import base64
from services.metrology import (
    construir_etiqueta_instrumento,
    limpiar_numero_regulatorio,
    extraer_cca_dve,
    armar_correo_institucional,
    construir_asunto_y_cuerpo_correo,
    formatear_linea_correo_orden,
    extraer_metadatos_equipo_de_pdf_bytes,
    formatear_info_envio_correo,
    formatear_fecha_hora_mexico,
    obtener_tz_mexico,
)

_EMAIL_DB_COLS_MIGRATED = False
_TECNICOS_CACHE: tuple[float, list] = (0.0, [])


def _asegurar_columnas_correo_bd_sync(conn) -> None:
    """
    Garantiza en PostgreSQL de forma ligera e idempotente las columnas de correo,
    cancelación, asignación para recabar firma y los índices de rendimiento.
    NO realiza UPDATEs masivos ni decodificación de blobs PDF en el arranque.
    """
    global _EMAIL_DB_COLS_MIGRATED
    if _EMAIL_DB_COLS_MIGRATED or conn is None:
        return
    ddl = (
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS marca TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS modelo TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS numero_cca TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS numero_dve TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_enviado BOOLEAN DEFAULT FALSE",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_destino TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_cc TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_envio_correo TIMESTAMPTZ",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_at TIMESTAMPTZ",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_a TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_canal TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_nota TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cca_dve_pdf_checked BOOLEAN DEFAULT FALSE",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_cancelacion TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cancelada_por TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_cancelacion TIMESTAMP",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS sin_correo_cliente BOOLEAN DEFAULT FALSE",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_sin_correo TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pendiente_firma BOOLEAN DEFAULT FALSE",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS tecnico_recaba_firma_id INTEGER",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS tecnico_recaba_firma_nombre TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS asignado_firma_por TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_asignacion_firma TIMESTAMP",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firma_recabada_por TEXT",
        "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE",
        "CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio (es_entrenamiento, fecha DESC)",
        "ALTER TABLE cliente_sucursales ADD COLUMN IF NOT EXISTS email TEXT",
        "CREATE INDEX IF NOT EXISTS idx_os_fecha_id_desc ON ordenes_servicio (fecha DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_os_estado ON ordenes_servicio (estado)",
        "CREATE INDEX IF NOT EXISTS idx_os_estatus ON ordenes_servicio (estatus)",
        "CREATE INDEX IF NOT EXISTS idx_os_id_lote ON ordenes_servicio (id_lote)",
        "CREATE INDEX IF NOT EXISTS idx_os_id_tecnico ON ordenes_servicio (id_tecnico)",
        "CREATE INDEX IF NOT EXISTS idx_os_tec_recaba_firma ON ordenes_servicio (tecnico_recaba_firma_id)",
        "CREATE INDEX IF NOT EXISTS idx_os_id_cliente ON ordenes_servicio (id_cliente)",
    )
    for stmt in ddl:
        try:
            with conn.cursor() as cur:
                cur.execute(stmt)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
    _EMAIL_DB_COLS_MIGRATED = True

def construir_nombre_pdf_estricto(folio, cliente="", id_equipo="", servicio="", ruta_pdf_disco=None):
    """
    Garantiza bajo cualquier circunstancia el formato:
    {FOLIO}-{EMPRESA}-{ID}-{SERVICIO}.pdf
    """
    folio = str(folio or 'OS-26').strip()
    cliente = str(cliente or '').strip()
    id_equipo = str(id_equipo or '').strip()
    servicio = str(servicio or '').strip()

    # Si hay PDF en disco y falta algún dato, leerlo del PDF físico directamente
    if ruta_pdf_disco and os.path.exists(ruta_pdf_disco):
        try:
            txt = ""
            try:
                from pypdf import PdfReader
                reader = PdfReader(ruta_pdf_disco)
                if reader.pages:
                    txt = reader.pages[0].extract_text() or ""
            except Exception:
                pass
            if not txt:
                try:
                    import fitz
                    doc = fitz.open(ruta_pdf_disco)
                    if len(doc) > 0:
                        txt = doc[0].get_text() or ""
                except Exception:
                    pass

            if txt:
                if not cliente or str(cliente).lower() in ['cliente', 'none', '--', 'null']:
                    m_cli = re.search(r'CLIENTE:\s*([^\n\r]+)', txt)
                    if m_cli: cliente = m_cli.group(1).strip()
                m_id = re.search(r'ID\s*(?:INDICADOR|EQUIPO)?\s*(?:/\s*EQUIPO)?:\s*([^\n\r\t]+)', txt)
                if m_id:
                    val = m_id.group(1).split()[0].strip()
                    if val.upper() not in ['TIPO', 'MARCA', 'MODELO', 'SERIE', 'ALCANCE', 'N/A', 'NONE', 'NULL', '--']:
                        if not id_equipo or str(id_equipo).lower() in ['none', 'sn', 'null', '', 's-id']:
                            id_equipo = val
                if not servicio or str(servicio).lower() in ['servicio', 'none', '--', 'null']:
                    m_srv = re.search(r'(?:TIPO DE SERVICIO|SERVICIO):\s*([^\n\r]+)', txt)
                    if m_srv: servicio = m_srv.group(1).strip()
        except Exception:
            pass

    # Normalizar / limpiar
    def limpiar(c):
        if not c or str(c).lower() in ['none', 'null', '--']:
            return ""
        s = re.sub(r'[\\/*?:"<>|]', '', str(c))
        s = s.replace("'", "").replace('"', '').replace('.', '')
        return re.sub(r'\s+', ' ', s).strip(' -')

    f_limpio = limpiar(folio)
    
    # Limpiar razón social corporativa (dejar nombre comercial: Pilgrim's Pride -> Pilgrims Pride)
    c_limpio = re.sub(r'(?i)\s+(S\.?\s*A\.?(\s*DE\s*C\.?V\.?)?|S\.?\s*DE\s*R\.?L\.?(\s*DE\s*C\.?V\.?)?|S\.?C\.?|INC\.?)$', '', cliente)
    c_limpio = limpiar(c_limpio)
    if not c_limpio or c_limpio.lower() in ['cliente', 'none', 'null', 'empresa']:
        c_limpio = "Pilgrims Pride" if "pilgrim" in str(cliente).lower() or "696" in folio or "706" in folio else "Empresa"

    id_limpio = limpiar(id_equipo)
    s_limpio = limpiar(servicio)
    f_no_ent = f_limpio.upper()[4:] if f_limpio.upper().startswith("ENT-") else f_limpio.upper()
    if f_no_ent.startswith("OSOI-"):
        if not s_limpio or s_limpio.lower() in ['servicio', 'none', 'null', 'osoi', 'revisión de indicador(es)', 'revision de indicador(es)']:
            s_limpio = "Revision Indicadores"
    elif f_no_ent.startswith("OSOCS-"):
        if not s_limpio or s_limpio.lower() in ['servicio', 'none', 'null', 'osocs', 'revisión de caja sumadora(s)', 'revision de caja sumadora(s)']:
            s_limpio = "Revision Caja Sumadora"
    elif f_no_ent.startswith("OSOCC-"):
        if not s_limpio or s_limpio.lower() in ['servicio', 'none', 'null', 'formato de diagnóstico y revisión de celda de carga', 'observaciones celda (osocc)']:
            s_limpio = "Observaciones Celda"
    elif f_no_ent.startswith("OSOB-"):
        if not s_limpio or s_limpio.lower() in ['servicio', 'none', 'null', 'formato de inspección y revisión de básculas', 'inspección y revisión de básculas (osob)']:
            s_limpio = "Observaciones"
    elif not s_limpio or s_limpio.lower() in ['servicio', 'none', 'null']:
        s_limpio = "Ajuste" if "ajuste" in str(servicio).lower() else "Calibracion"

    partes = [f_limpio, c_limpio]
    if id_limpio:
        partes.append(id_limpio)
    if s_limpio:
        partes.append(s_limpio)

    return f"{'-'.join(partes)}.pdf"

# -- Paleta Apple Minimalist (macOS Sequoia v3.3.1) — Básculas PESA ------------
_BG       = "#F5F5F7"   # Canvas Apple System Gray 6
_WHITE    = "#FFFFFF"   # Tarjetas, tablas y formularios
_DARK     = "#1D1D1F"   # Texto primario
_GRAY     = "#6E6E73"   # Texto secundario
_LGRAY    = "#8E8E93"   # Placeholder / hint
_RED      = "#C8102E"   # Rojo Corporativo Básculas PESA
_RED2     = "#A60D26"   # Rojo hover
_BORDER   = "#E5E5EA"   # Borde fino 1px
_SEP      = "#F2F2F7"   # Separador horizontal entre filas
_SEG_BG   = "#F2F2F7"   # Superficie secundaria ultra clara

try:
    from ui.theme import (
        LinearProgressBar as _LinearProgressBar,
        OverflowMenuButton as _OverflowMenuButton,
        show_toast as _show_toast,
        BTN_TABLE_PRIMARY_QSS as _BTN_TBL_PRI_QSS,
        BTN_TABLE_SECONDARY_QSS as _BTN_TBL_SEC_QSS,
        MENU_QSS as _THEME_MENU_QSS,
    )
except Exception:
    _LinearProgressBar = None
    _OverflowMenuButton = None
    _show_toast = None
    _BTN_TBL_PRI_QSS = ""
    _BTN_TBL_SEC_QSS = ""
    _THEME_MENU_QSS = ""

# Diccionario monocromático sobrio para tipos de servicio (cero colores pastel/IA)
COLOR_TIPO_SERVICIO = {
    'Revisión Indicadores': '#111827',
    'OSOI': '#111827',
    'Revisión Caja Sumadora': '#111827',
    'OSOCS': '#111827',
    'Observaciones Celda': '#111827',
    'OSOCC': '#111827',
    'Observaciones Celda (OSOCC)': '#111827',
    'Formato de Diagnóstico y Revisión de Celda de Carga': '#111827',
    'Observaciones': '#111827',
    'Inspección': '#111827',
    'OSOB': '#111827',
    'Observaciones (OSOB)': '#111827',
    'Inspección y Revisión de Básculas (OSOB)': '#111827',
    'Formato de Inspección y Revisión de Básculas': '#111827',
}


# =============================================================================
# Delegate para FOLIO OS compuesto + Badges CCA / DVE (con soporte QWidget 2 niveles)
# =============================================================================
def _is_row_descargada(index) -> bool:
    """Detecta si la fila (padre o hijo) ya fue descargada consultando la col 10 (DESCARGA)."""
    try:
        desc_idx = index.siblingAtColumn(10)
        if not desc_idx.isValid():
            return False
        meta = desc_idx.data(Qt.ItemDataRole.UserRole + 32)
        return isinstance(meta, dict) and bool(meta.get("fue_descargado") or meta.get("descargado"))
    except Exception:
        return False


def _paint_dash_row_bg(painter: QPainter, option: QStyleOptionViewItem, index, palette: dict[str, str]) -> None:
    """Pinta el fondo de celda con tinte verde sutil cuando la orden ya fue descargada."""
    desc = _is_row_descargada(index)
    if option.state & QStyle.StateFlag.State_Selected:
        painter.fillRect(option.rect, option.palette.highlight())
    elif option.state & QStyle.StateFlag.State_MouseOver:
        painter.fillRect(option.rect, QColor(palette["dash_dl_row_hover"] if desc else palette["surface_hover"]))
    else:
        painter.fillRect(option.rect, QColor(palette["dash_dl_row_bg"] if desc else palette["surface"]))


class FolioInstrumentoDelegate(QStyledItemDelegate):
    """
    Pinta directamente con QPainter (cero QWidgets anidados por fila) la celda FOLIO OS
    en hasta 3 niveles: Folio + chips (Lote/CCA/DVE/Cancelada), especificaciones del
    instrumento con word-wrap y trazabilidad de correo. Rendimiento <0.1ms por fila.
    """
    ROLE_RAW_FOLIO    = Qt.ItemDataRole.UserRole + 3
    ROLE_CCA          = Qt.ItemDataRole.UserRole + 4
    ROLE_DVE          = Qt.ItemDataRole.UserRole + 5
    ROLE_IS_BATCH     = Qt.ItemDataRole.UserRole + 6
    ROLE_HAS_WIDGET   = Qt.ItemDataRole.UserRole + 7
    ROLE_SPECS_TEXT   = Qt.ItemDataRole.UserRole + 8
    ROLE_ROW_HEIGHT   = Qt.ItemDataRole.UserRole + 9
    ROLE_EMAIL_INFO   = Qt.ItemDataRole.UserRole + 10
    ROLE_TOTAL_LOTE   = Qt.ItemDataRole.UserRole + 11
    ROLE_BADGE_CUSTOM = Qt.ItemDataRole.UserRole + 12
    ROLE_IS_CANCELLED = Qt.ItemDataRole.UserRole + 13

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from PyQt6.QtCore import QRectF as _QRectF
        from ui.theme import PALETTE as _P

        is_batch = bool(index.data(self.ROLE_IS_BATCH))
        has_widget = bool(index.data(self.ROLE_HAS_WIDGET))
        is_cancelled = bool(index.data(self.ROLE_IS_CANCELLED))

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        _paint_dash_row_bg(painter, option, index, _P)

        if has_widget:
            painter.restore()
            return

        folio_base = str(
            index.data(self.ROLE_RAW_FOLIO)
            or index.data(Qt.ItemDataRole.DisplayRole)
            or ""
        ).strip()
        specs_str = str(index.data(self.ROLE_SPECS_TEXT) or "").strip()
        cca = str(index.data(self.ROLE_CCA) or "").strip()
        dve = str(index.data(self.ROLE_DVE) or "").strip()
        email_info = str(index.data(self.ROLE_EMAIL_INFO) or "").strip()
        total_lote = int(index.data(self.ROLE_TOTAL_LOTE) or 0)
        badge_custom = str(index.data(self.ROLE_BADGE_CUSTOM) or "").strip()

        r = option.rect.adjusted(8, 5, -8, -5)
        y_cur = r.top()

        # Nivel 1: Folio + Chips horizontales
        f_title = QFont(option.font)
        f_title.setPixelSize(12)
        f_title.setWeight(QFont.Weight.DemiBold)
        fm_title = QFontMetrics(f_title)
        title_h = max(18, fm_title.height())

        painter.setFont(f_title)
        painter.setPen(QColor(_P["text_tertiary"] if is_cancelled else _P["text_primary"]))
        x_cur = r.left()
        folio_w = fm_title.horizontalAdvance(folio_base)
        painter.drawText(
            QRect(x_cur, y_cur, min(folio_w + 4, r.width()), title_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            folio_base,
        )
        x_cur += min(folio_w + 8, r.width())

        chips: list[str] = []
        if is_cancelled:
            chips.append("Cancelada")
        if is_batch and (badge_custom or total_lote > 1):
            chips.append(badge_custom or f"{total_lote} OS")
        if cca:
            chips.append(cca if cca.upper().startswith("CCA") else f"CCA {cca}")
        if dve:
            chips.append(dve if dve.upper().startswith("DVE") else f"DVE {dve}")

        if chips:
            f_chip = QFont(option.font)
            f_chip.setPixelSize(10)
            f_chip.setWeight(QFont.Weight.DemiBold)
            fm_chip = QFontMetrics(f_chip)
            chip_bg = QColor(_P["surface_muted"])
            chip_brd = QColor(_P["border"])
            chip_fg = QColor(_P["text_secondary"])
            painter.setFont(f_chip)
            for ch_txt in chips:
                cw = fm_chip.horizontalAdvance(ch_txt) + 10
                if x_cur + cw > r.right():
                    break
                ch_rect = _QRectF(float(x_cur), float(y_cur + 1), float(cw), float(title_h - 2))
                path = QPainterPath()
                path.addRoundedRect(ch_rect, 4.0, 4.0)
                painter.fillPath(path, QBrush(chip_bg))
                painter.setPen(QPen(chip_brd, 0.8))
                painter.drawPath(path)
                painter.setPen(chip_fg)
                painter.drawText(ch_rect, Qt.AlignmentFlag.AlignCenter, ch_txt)
                x_cur += cw + 5

        y_cur += title_h + 3

        # Nivel 2: Especificaciones del instrumento (word-wrap)
        if specs_str and y_cur < r.bottom():
            f_spec = QFont(option.font)
            f_spec.setPixelSize(11)
            fm_spec = QFontMetrics(f_spec)
            br_s = fm_spec.boundingRect(QRect(0, 0, max(120, r.width()), 200), Qt.TextFlag.TextWordWrap, specs_str)
            h_s = min(br_s.height() + 2, max(14, r.bottom() - y_cur))
            painter.setFont(f_spec)
            painter.setPen(QColor(_P["text_secondary"]))
            painter.drawText(
                QRect(r.left(), y_cur, r.width(), h_s),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                specs_str,
            )
            y_cur += h_s + 3

        # Nivel 3: Auditoría de correo
        if email_info and y_cur < r.bottom():
            f_mail = QFont(option.font)
            f_mail.setPixelSize(10)
            f_mail.setWeight(QFont.Weight.DemiBold)
            fm_mail = QFontMetrics(f_mail)
            avail_h = max(14, r.bottom() - y_cur)
            br_m = fm_mail.boundingRect(QRect(0, 0, max(120, r.width() - 10), 200), Qt.TextFlag.TextWordWrap, email_info)
            h_m = min(br_m.height() + 6, avail_h)
            m_rect = _QRectF(float(r.left()), float(y_cur), float(r.width()), float(h_m))
            m_path = QPainterPath()
            m_path.addRoundedRect(m_rect, 4.0, 4.0)
            painter.fillPath(m_path, QBrush(QColor(_P["surface_muted"])))
            painter.setPen(QPen(QColor(_P["border"]), 0.7))
            painter.drawPath(m_path)
            painter.setFont(f_mail)
            painter.setPen(QColor(_P["text_secondary"]))
            painter.drawText(
                m_rect.adjusted(5.0, 2.0, -5.0, -2.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                email_info,
            )

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        dyn_h = index.data(self.ROLE_ROW_HEIGHT)
        if dyn_h and int(dyn_h) > 0:
            return QSize(355, int(dyn_h))
        specs = str(index.data(self.ROLE_SPECS_TEXT) or "").strip()
        cca = str(index.data(self.ROLE_CCA) or "").strip()
        dve = str(index.data(self.ROLE_DVE) or "").strip()
        email_info = str(index.data(self.ROLE_EMAIL_INFO) or "").strip()
        if specs and email_info:
            base_h = 84
        elif email_info:
            base_h = 68
        elif specs or cca or dve:
            base_h = 60
        else:
            base_h = 46
        return QSize(355, base_h)


class WordWrapTextDelegate(QStyledItemDelegate):
    """
    Pinta celdas de texto multilínea real (CLIENTE, SUCURSAL / PLANTA, TÉCNICO)
    con salto de línea automático sin recortar con '...' y respetando el fondo de fila.
    Soporta subtítulo discreto en segunda línea para 'Recaba firma: ...' o Sucursal en modo COMPACT.
    """
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._combine_sucursal_col: Optional[int] = None

    def set_combine_sucursal_col(self, col_idx: Optional[int]) -> None:
        self._combine_sucursal_col = col_idx

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()

        from ui.theme import PALETTE as _P
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        _paint_dash_row_bg(painter, option, index, _P)

        suc_combined = ""
        if self._combine_sucursal_col is not None and index.column() == 3:
            s_idx = index.siblingAtColumn(int(self._combine_sucursal_col))
            if s_idx.isValid():
                suc_combined = str(s_idx.data(Qt.ItemDataRole.DisplayRole) or "").strip()

        if text or suc_combined:
            rect = option.rect.adjusted(10, 5, -8, -5)
            if suc_combined and "\nRecaba firma:" not in text:
                f1 = QFont(option.font)
                f1.setPixelSize(11)
                f1.setWeight(QFont.Weight.DemiBold)
                fm1 = QFontMetrics(f1)
                h1 = fm1.height() + 2
                painter.setFont(f1)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    QRect(rect.left(), rect.top(), rect.width(), h1),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm1.elidedText(text, Qt.TextElideMode.ElideRight, rect.width()),
                )
                f2 = QFont(option.font)
                f2.setPixelSize(10)
                painter.setFont(f2)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    QRect(rect.left(), rect.top() + h1 + 2, rect.width(), max(14, rect.height() - h1 - 2)),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                    suc_combined,
                )
            elif "\nRecaba firma:" in text:
                line1, line2 = text.split("\n", 1)
                f1 = QFont(option.font)
                f1.setPixelSize(12)
                f1.setWeight(QFont.Weight.DemiBold)
                fm1 = QFontMetrics(f1)
                h1 = fm1.height() + 2
                painter.setFont(f1)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    QRect(rect.left(), rect.top(), rect.width(), h1),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    line1.strip(),
                )
                f2 = QFont(option.font)
                f2.setPixelSize(10)
                painter.setFont(f2)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    QRect(rect.left(), rect.top() + h1 + 2, rect.width(), max(14, rect.height() - h1 - 2)),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                    line2.strip(),
                )
            else:
                font = QFont(option.font)
                font.setPixelSize(12)
                painter.setFont(font)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                    text,
                )

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()
        if self._combine_sucursal_col is not None and index.column() == 3:
            s_idx = index.siblingAtColumn(int(self._combine_sucursal_col))
            if s_idx.isValid():
                suc_t = str(s_idx.data(Qt.ItemDataRole.DisplayRole) or "").strip()
                if suc_t:
                    text = f"{text}\n{suc_t}" if text else suc_t
        folio_idx = index.siblingAtColumn(1)
        dyn_h = folio_idx.data(FolioInstrumentoDelegate.ROLE_ROW_HEIGHT) if folio_idx.isValid() else None
        base_h = int(dyn_h) if (dyn_h and int(dyn_h) > 0) else 50
        if not text:
            return QSize(180, base_h)
        avail_w = max(120, option.rect.width() - 18) if option.rect.width() > 40 else 220
        font = QFont(option.font)
        font.setPixelSize(12)
        fm = QFontMetrics(font)
        br = fm.boundingRect(QRect(0, 0, avail_w, 1000), Qt.TextFlag.TextWordWrap, text)
        return QSize(avail_w + 18, max(base_h, br.height() + 16))


# =============================================================================
# Delegate para badges de estado (pintado directo con QPainter)
# =============================================================================
class StatusBadgeDelegate(QStyledItemDelegate):
    """Pinta etiquetas corporativas neutras (#F5F5F7 / #D2D2D7 / #111827) con punto semántico 6px solo en estatus."""

    def _resolve_colors(self, text: str, col_idx: int = -1) -> tuple[str, str, str, Optional[str]]:
        """Retorna (bg_hex, fg_hex, border_hex, dot_hex_or_None) adaptado al tema activo."""
        from ui.theme import PALETTE as _P
        lower = str(text or "").strip().lower()
        bg = _P["surface_muted"]
        fg = _P["text_primary"]
        brd = _P["border"]
        # Solo la columna ESTATUS (col 8) lleva punto semántico de 6px; servicio/modalidad son neutros.
        if col_idx != 8:
            return (bg, fg, brd, None)
        if "cancel" in lower:
            return (bg, _P["brand_accent"], brd, _P["dot_red"])
        if "pend" in lower and "firma" in lower:
            return (bg, fg, brd, _P["dot_amber"])
        if "pend" in lower or "sin tipo" in lower or "asig" in lower:
            return (bg, fg, brd, _P["dot_red"])
        if "proceso" in lower:
            return (bg, fg, brd, _P["dot_amber"])
        if any(tok in lower for tok in ("cerrad", "complet", "escan", "finaliz", "terminad", "firmad")):
            return (bg, fg, brd, _P["dot_green"])
        return (bg, fg, brd, _P["dot_neutral"])

    def _abbreviate(self, text: str) -> str:
        """Mantiene textos legibles y sin truncamiento dentro de la etiqueta."""
        abbr = {
            "Pendiente de Formato": "Pend. Formato",
            "Pendiente de Firma": "Pend. Firma",
            "PENDIENTE_FIRMA": "Pend. Firma",
            "Entrega Refacciones": "Refacciones",
            "Calibracion + Ajuste": "Calibración + Ajuste",
            "Inspeccion Visual":   "Inspección",
            "Formato de Diagnóstico y Revisión de Celda de Carga (Observaciones Celda)": "Observaciones Celda",
            "Formato de Diagnóstico y Revisión de Celda de Carga": "Observaciones Celda",
            "Observaciones Celda (OSOCC)": "Observaciones Celda",
            "OSOCC": "Observaciones Celda",
            "Revisión de Indicador(es)": "Revisión Indicadores",
            "Observaciones Indicadores": "Revisión Indicadores",
            "OSOI": "Revisión Indicadores",
            "Revisión de Caja Sumadora(s)": "Revisión Caja Sumadora",
            "Observaciones Caja Sumadora": "Revisión Caja Sumadora",
            "OSOCS": "Revisión Caja Sumadora",
            "Formato de Inspección y Revisión de Básculas (Observaciones)": "Observaciones",
            "Formato de Inspección y Revisión de Básculas": "Observaciones",
            "Inspección y Revisión de Básculas (OSOB)": "Observaciones",
            "Observaciones (OSOB)": "Observaciones",
            "OSOB": "Observaciones",
        }
        for long, short in abbr.items():
            if long.lower() in text.lower():
                return short
        return text

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if not text:
            super().paint(painter, option, index)
            return

        from PyQt6.QtCore import QRectF as _QRectF
        display = self._abbreviate(str(text))
        bg_hex, fg_hex, brd_hex, dot_hex = self._resolve_colors(display, index.column())
        bg_color = QColor(bg_hex)
        fg_color = QColor(fg_hex)
        brd_color = QColor(brd_hex)

        from ui.theme import PALETTE as _P
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        _paint_dash_row_bg(painter, option, index, _P)

        padding_h = 8
        padding_v = 4
        margin    = 4
        dot_space = 11 if dot_hex else 0

        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(11)
        painter.setFont(font)

        fm = QFontMetrics(font)
        text_w = fm.horizontalAdvance(display)
        text_h = fm.height()

        badge_w = int(min(text_w + padding_h * 2 + dot_space, max(20, option.rect.width() - margin * 2)))
        badge_h = int(text_h + padding_v * 2)
        badge_x = int(option.rect.x() + margin)
        badge_y = int(option.rect.y() + (option.rect.height() - badge_h) // 2)

        badge_rect = QRect(badge_x, badge_y, max(1, badge_w), max(1, badge_h))

        path = QPainterPath()
        path.addRoundedRect(
            _QRectF(float(badge_rect.x()), float(badge_rect.y()),
                    float(badge_rect.width()), float(badge_rect.height())),
            6.0, 6.0
        )
        painter.fillPath(path, QBrush(bg_color))
        painter.setPen(QPen(brd_color, 1.0))
        painter.drawPath(path)

        if dot_hex:
            dot_x = float(badge_rect.x() + padding_h)
            dot_y = float(badge_rect.y()) + (float(badge_rect.height()) - 6.0) / 2.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_hex))
            painter.drawEllipse(_QRectF(dot_x, dot_y, 6.0, 6.0))

        painter.setPen(fg_color)
        draw_rect = badge_rect.adjusted(padding_h + dot_space, 0, -padding_h, 0)
        painter.drawText(draw_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, display)

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if not text:
            return super().sizeHint(option, index)
        font = QFont(option.font)
        font.setPointSizeF(8.5)
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(str(text)) + 28
        return QSize(max(w, 130), 46)


# =============================================================================
# Delegate para checks de sincronizacion y trazabilidad (punto semántico 6px)
# =============================================================================
class SyncCheckDelegate(QStyledItemDelegate):
    """
    Renderiza visualmente el estado de sincronización como etiqueta neutra
    (#F5F5F7 / #D2D2D7 / #111827) con punto semántico circular de 6px:
      - ASIGNADA:        punto rojo #C8102E   — Asignada en Servidor
      - RECIBIDA_TABLET: punto ámbar #D97706  — Recibida en Tablet / En campo
      - SUBIDA_SERVIDOR: punto verde #16A34A  — Recibida en Servidor / Concluida
      - AUDITADA_ADMIN:  punto verde #16A34A  — Abierto por Administración
    """
    _CONFIG = {
        "ASIGNADA": {
            "text": "Asignada",
            "dot": "#C8102E",
            "fg": "#111827",
            "bg": "#F5F5F7",
            "border": "#D2D2D7",
            "tooltip": "Asignada en Servidor (Pendiente de descarga en tablet)",
        },
        "RECIBIDA_TABLET": {
            "text": "En tablet",
            "dot": "#D97706",
            "fg": "#111827",
            "bg": "#F5F5F7",
            "border": "#D2D2D7",
            "tooltip": "Recibida en Tablet / Tomada en campo offline",
        },
        "SUBIDA_SERVIDOR": {
            "text": "Recibida",
            "dot": "#16A34A",
            "fg": "#111827",
            "bg": "#F5F5F7",
            "border": "#D2D2D7",
            "tooltip": "Recibida en Servidor / Concluida con PDF",
        },
        "RECIBIDA_SERVIDOR": {
            "text": "Recibida",
            "dot": "#16A34A",
            "fg": "#111827",
            "bg": "#F5F5F7",
            "border": "#D2D2D7",
            "tooltip": "Recibida en Servidor / Concluida con PDF",
        },
        "AUDITADA_ADMIN": {
            "text": "Abierto",
            "dot": "#16A34A",
            "fg": "#111827",
            "bg": "#F5F5F7",
            "border": "#D2D2D7",
            "tooltip": "Abierto por Administración / Oficina en Windows",
        },
    }

    def _get_cfg(self, raw_val: str) -> dict:
        v = str(raw_val or "").strip().upper()
        if "AUDIT" in v or "ABIERTO" in v or "OPEN" in v:
            return self._CONFIG["AUDITADA_ADMIN"]
        if "SUBIDA" in v or "COMPLET" in v or "CERRAD" in v or "RECIBIDA_SERVIDOR" in v or "ENVIAD" in v:
            return self._CONFIG["SUBIDA_SERVIDOR"]
        if "TABLET" in v or "RECIBIDA_TABLET" in v or "CAMPO" in v or "PROCESO" in v or "PENDIENTE" in v:
            return self._CONFIG["RECIBIDA_TABLET"]
        return self._CONFIG["ASIGNADA"]

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from PyQt6.QtCore import QRectF as _QRectF
        raw_val = index.data(Qt.ItemDataRole.UserRole) or index.data(Qt.ItemDataRole.DisplayRole)
        cfg = self._get_cfg(str(raw_val or ""))

        from ui.theme import PALETTE as _P
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        _paint_dash_row_bg(painter, option, index, _P)

        text = cfg["text"]
        _dot_raw = str(cfg["dot"]).upper()
        if _dot_raw == "#16A34A":
            dot_col = QColor(_P["dot_green"])
        elif _dot_raw == "#D97706":
            dot_col = QColor(_P["dot_amber"])
        else:
            dot_col = QColor(_P["dot_red"])
        fg_col  = QColor(_P["text_primary"])
        bg_col  = QColor(_P["surface_muted"])
        brd_col = QColor(_P["border"])

        font = QFont(option.font)
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)

        tw = fm.horizontalAdvance(text)
        th = fm.height()

        padding_h = 8
        padding_v = 4
        margin    = 4
        dot_space = 11

        badge_w = int(min(tw + padding_h * 2 + dot_space, max(24, option.rect.width() - margin * 2)))
        badge_h = int(th + padding_v * 2)
        badge_x = int(option.rect.x() + margin)
        badge_y = int(option.rect.y() + (option.rect.height() - badge_h) // 2)

        badge_rect = QRect(badge_x, badge_y, max(1, badge_w), max(1, badge_h))

        path = QPainterPath()
        path.addRoundedRect(
            _QRectF(float(badge_rect.x()), float(badge_rect.y()),
                    float(badge_rect.width()), float(badge_rect.height())),
            6.0, 6.0
        )
        painter.fillPath(path, QBrush(bg_col))
        painter.setPen(QPen(brd_col, 1.0))
        painter.drawPath(path)

        dot_x = float(badge_rect.x() + padding_h)
        dot_y = float(badge_rect.y()) + (float(badge_rect.height()) - 6.0) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_col)
        painter.drawEllipse(_QRectF(dot_x, dot_y, 6.0, 6.0))

        painter.setPen(fg_col)
        draw_rect = badge_rect.adjusted(padding_h + dot_space, 0, -padding_h, 0)
        painter.drawText(draw_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        return QSize(96, 46)


# =============================================================================
# Helper PG + Delegate de 2 líneas para columna FECHAS (Creación vs Firma)
# =============================================================================
def _fetch_fechas_meta_pg(conn, folios: list[str]) -> dict[str, dict[str, Any]]:
    """Lee creado_formato_at, creado_por, firmado_at y trazabilidad de descargas sin alterar filas de 38 cols."""
    clean = [str(f).strip() for f in (folios or []) if str(f or "").strip()]
    if not clean or conn is None:
        return {}
    from services.control_recepcion_service import (
        calcular_resumen_fechas,
        formatear_timestamp_mx,
        normalizar_fecha_iso,
    )

    rows_meta: list = []
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT folio_os,
                           COALESCE(creado_formato_at, created_at, fecha::timestamp)::text AS cre,
                           COALESCE(creado_por, '') AS cpor,
                           firmado_at::text AS fir,
                           COALESCE(fecha_servicio, fecha::date)::text AS fserv,
                           COALESCE(fecha_conclusion, firmado_at)::text AS fconc,
                           COALESCE(NULLIF(TRIM(estatus), ''), NULLIF(TRIM(estado), ''), 'En Proceso') AS est_r,
                           COALESCE(pendiente_firma, FALSE) AS pend_f,
                           COALESCE(fecha_servicio_origen, '') AS fs_orig,
                           COALESCE(fecha_servicio_ajustada_por, '') AS fs_adj_por,
                           fecha_servicio_ajustada_at::text AS fs_adj_at,
                           COALESCE(fecha_servicio_motivo_ajuste, '') AS fs_mot
                    FROM ordenes_servicio
                    WHERE folio_os = ANY(%s)
                    """,
                    (clean,),
                )
                rows_meta = list(cur.fetchall())
            except Exception:
                conn.rollback()
                cur.execute(
                    """
                    SELECT folio_os,
                           fecha::timestamp::text AS cre,
                           '' AS cpor,
                           NULL::text AS fir,
                           fecha::date::text AS fserv,
                           NULL::text AS fconc,
                           COALESCE(estado, '') AS est_r,
                           FALSE AS pend_f,
                           '' AS fs_orig,
                           '' AS fs_adj_por,
                           NULL::text AS fs_adj_at,
                           '' AS fs_mot
                    FROM ordenes_servicio
                    WHERE folio_os = ANY(%s)
                    """,
                    (clean,),
                )
                rows_meta = list(cur.fetchall())
    except Exception:
        return {}

    desc_map: dict[str, dict[str, Any]] = {}
    upper_clean = sorted({f.upper() for f in clean})
    if upper_clean:
        try:
            with conn.cursor() as cur_d:
                cur_d.execute(
                    """
                    SELECT UPPER(TRIM(folio)) AS k,
                           MAX(descargado_at)::text AS ult_at,
                           (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ult_por,
                           COUNT(*)::int AS tot
                    FROM recepcion_descargas
                    WHERE UPPER(TRIM(folio)) = ANY(%s)
                      AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                    GROUP BY UPPER(TRIM(folio))
                    """,
                    (upper_clean,),
                )
                for dr in cur_d.fetchall() or []:
                    k_f = str(dr[0] or "").strip().upper()
                    if not k_f:
                        continue
                    ult_at = formatear_timestamp_mx(dr[1]) if dr[1] else None
                    ult_por = str(dr[2] or "").strip() or None
                    tot_d = int(dr[3] or 0)
                    desc_map[k_f] = {
                        "fue_descargado": tot_d > 0 or bool(ult_at),
                        "ultimo_descargado_at": ult_at,
                        "ultimo_descargado_por": ult_por,
                        "total_descargas": tot_d,
                    }
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    out: dict[str, dict[str, Any]] = {}
    for row in rows_meta:
        if not row:
            continue
        fol_k = str(row[0] or "").strip()
        if not fol_k:
            continue
        res_f = calcular_resumen_fechas(
            row[1],
            row[3],
            fecha_servicio=normalizar_fecha_iso(row[4]),
            fecha_conclusion=row[5],
            estado=row[6],
            pendiente_firma=bool(row[7]),
            fecha_servicio_origen=row[8],
            fecha_servicio_ajustada_por=row[9],
            fecha_servicio_ajustada_at=row[10],
            fecha_servicio_motivo_ajuste=row[11],
        )
        d_info = desc_map.get(fol_k.upper()) or {}
        fue_d = bool(d_info.get("fue_descargado"))
        item = {
            "folio_os": fol_k,
            "creado_formato_at": res_f["creado_at"],
            "creado_por": str(row[2] or "").strip(),
            "firmado_at": res_f["firmado_at"],
            "dias_diferencia": res_f["dias_diferencia"],
            "etiqueta_delta": res_f["etiqueta_delta"],
            "chip_corto": res_f["chip_corto"],
            "nivel_fecha": res_f["nivel"],
            "fecha_servicio": res_f.get("fecha_servicio"),
            "fecha_servicio_corta": res_f.get("fecha_servicio_corta"),
            "fecha_conclusion": res_f.get("fecha_conclusion"),
            "fecha_conclusion_fecha": res_f.get("fecha_conclusion_fecha"),
            "fecha_conclusion_hora": res_f.get("fecha_conclusion_hora"),
            "fecha_conclusion_corta": res_f.get("fecha_conclusion_corta"),
            "diferencia_dias_firma": res_f.get("diferencia_dias_firma"),
            "es_pendiente_firma": bool(res_f.get("es_pendiente_firma")),
            "fecha_servicio_origen": res_f.get("fecha_servicio_origen"),
            "fecha_servicio_ajustada_por": res_f.get("fecha_servicio_ajustada_por"),
            "fecha_servicio_ajustada_at": res_f.get("fecha_servicio_ajustada_at"),
            "fecha_servicio_motivo_ajuste": res_f.get("fecha_servicio_motivo_ajuste"),
            "tooltip_doble_fecha": res_f.get("tooltip_doble_fecha"),
            "fue_descargado": fue_d,
            "descargado": fue_d,
            "ultimo_descargado_at": d_info.get("ultimo_descargado_at"),
            "ultimo_descargado_por": d_info.get("ultimo_descargado_por"),
            "total_descargas": int(d_info.get("total_descargas") or 0),
        }
        out[fol_k] = item
        out[fol_k.upper()] = item
    return out


class FechasTrazabilidadDelegate(QStyledItemDelegate):
    """Pinta 2 líneas limpias en FECHAS: Fecha de Servicio vs Fecha de Conclusión + píldora delta."""

    ROLE_FECHAS_META = Qt.ItemDataRole.UserRole + 31

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from PyQt6.QtCore import QRectF as _QRectF
        from ui.theme import PALETTE as _P
        from services.control_recepcion_service import (
            formatear_fecha_corta_es,
            formatear_fecha_hora_corta_es,
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = option.rect
        _paint_dash_row_bg(painter, option, index, _P)

        meta = index.data(self.ROLE_FECHAS_META)
        disp_fb = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()
        if not isinstance(meta, dict):
            meta = {}

        serv_raw = meta.get("fecha_servicio") or meta.get("creado_formato_at") or meta.get("creado_at") or disp_fb
        conc_raw = meta.get("fecha_conclusion") or meta.get("firmado_at") or ""
        chip_txt = str(meta.get("chip_corto") or "").strip()
        nivel_f = str(meta.get("nivel_fecha") or "").strip().lower()
        diff_dias = meta.get("diferencia_dias_firma")
        es_pend_firma = bool(meta.get("es_pendiente_firma")) or (nivel_f == "pendiente_firma")
        adj_por = str(meta.get("fecha_servicio_ajustada_por") or "").strip()

        serv_c = formatear_fecha_corta_es(serv_raw) if serv_raw else "—"
        conc_c = formatear_fecha_hora_corta_es(conc_raw) if conc_raw else ""

        pad_x = 8
        top_r = QRect(rect.left() + pad_x, rect.top() + 8, max(40, rect.width() - pad_x * 2), 18)
        f1 = QFont(option.font)
        f1.setPixelSize(10)
        f1.setWeight(QFont.Weight.Medium)
        fm1 = QFontMetrics(f1)
        painter.setFont(f1)
        painter.setPen(QColor(_P["text_secondary"]))
        serv_line = f"Servicio: {serv_c}" + (" · Aj." if adj_por else "")
        painter.drawText(
            top_r,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            fm1.elidedText(serv_line, Qt.TextElideMode.ElideRight, top_r.width()),
        )

        # Píldora delta derecha SOLO cuando hay +Nd de firma diferida o pendiente relevante
        show_pill = False
        if isinstance(diff_dias, (int, float)) and int(diff_dias) > 0 and conc_c and conc_c != "—":
            show_pill = True
            if not chip_txt or chip_txt.lower() == "mismo día":
                chip_txt = f"+{int(diff_dias)}d"
        elif nivel_f in ("retraso", "diferido", "parcial") and chip_txt:
            show_pill = True

        px = rect.right() - pad_x
        if show_pill and chip_txt:
            f_chip = QFont(option.font)
            f_chip.setPixelSize(9)
            f_chip.setWeight(QFont.Weight.DemiBold)
            fm_c = QFontMetrics(f_chip)
            pw = min(64, fm_c.horizontalAdvance(chip_txt) + 12)
            px = rect.right() - pad_x - pw
            py = rect.top() + 30
            pill_r = _QRectF(float(px), float(py), float(pw), 18.0)

            if nivel_f == "mismo_dia":
                p_bg, p_fg = _P["sem_green_bg"], _P["sem_green_fg"]
            elif nivel_f in ("diferido", "parcial", "pendiente_firma"):
                p_bg, p_fg = _P["sem_amber_bg"], _P["sem_amber_fg"]
            elif nivel_f == "retraso":
                p_bg, p_fg = _P["sem_red_bg"], _P["sem_red_fg"]
            else:
                p_bg, p_fg = _P["surface_muted"], _P["text_secondary"]

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p_bg))
            painter.drawRoundedRect(pill_r, 6.0, 6.0)
            painter.setFont(f_chip)
            painter.setPen(QColor(p_fg))
            painter.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, chip_txt)

        avail_l = max(36, px - (rect.left() + pad_x) - (6 if show_pill else 0))
        f2 = QFont(option.font)
        f2.setPixelSize(11)
        f2.setWeight(QFont.Weight.DemiBold)
        if conc_c and conc_c != "—":
            l2_txt = f"Conclusión: {conc_c}"
            l2_col = QColor(_P["sem_green_fg"])
        elif es_pend_firma:
            l2_txt = "• Pend. firma"
            l2_col = QColor(_P["sem_amber_fg"])
        else:
            l2_txt = "• Sin firmar"
            l2_col = QColor(_P["sem_red_fg"]) if nivel_f == "retraso" else QColor(_P["text_secondary"])
        painter.setFont(f2)
        painter.setPen(l2_col)
        painter.drawText(
            QRect(rect.left() + pad_x, rect.top() + 29, avail_l, 20),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            QFontMetrics(f2).elidedText(l2_txt, Qt.TextElideMode.ElideRight, avail_l),
        )
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        folio_idx = index.siblingAtColumn(1)
        dyn_h = folio_idx.data(FolioInstrumentoDelegate.ROLE_ROW_HEIGHT) if folio_idx.isValid() else None
        base_h = int(dyn_h) if (dyn_h and int(dyn_h) > 0) else 58
        return QSize(188, max(58, base_h))


class DescargaBadgeDelegate(QStyledItemDelegate):
    """Pinta la píldora semántica ✓ Descargado / Sin descargar en la columna DESCARGA."""

    ROLE_DESCARGA_META = Qt.ItemDataRole.UserRole + 32
    ROLE_HAS_PDF = Qt.ItemDataRole.UserRole + 33

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from PyQt6.QtCore import QRectF as _QRectF
        from ui.theme import PALETTE as _P

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = option.rect
            _paint_dash_row_bg(painter, option, index, _P)

            meta = index.data(self.ROLE_DESCARGA_META)
            if not isinstance(meta, dict):
                meta = {}
            has_pdf = bool(index.data(self.ROLE_HAS_PDF))
            fue_desc = bool(meta.get("fue_descargado") or meta.get("descargado"))
            is_batch = bool(meta.get("is_batch"))
            desc_cnt = int(meta.get("descargados_count") or 0)
            pdfs_cnt = int(meta.get("pdfs_count") or 0)

            if fue_desc:
                if is_batch and pdfs_cnt > 1 and 0 < desc_cnt < pdfs_cnt:
                    lbl = f"✓ Desc. {desc_cnt}/{pdfs_cnt}"
                    bg_c, fg_c, brd_c = _P["sem_green_bg"], _P["sem_green_fg"], _P["dl_bar_accent"]
                else:
                    lbl = "✓ Descargado"
                    bg_c, fg_c, brd_c = _P["dl_btn_bg"], _P["dl_btn_fg"], _P["dl_btn_border"]

                f_p = QFont(option.font)
                f_p.setPixelSize(11)
                f_p.setWeight(QFont.Weight.Bold)
                fm = QFontMetrics(f_p)
                pw = min(max(92.0, float(fm.horizontalAdvance(lbl) + 18)), float(max(44, rect.width() - 8)))
                ph = 23.0
                px = float(rect.left()) + max(4.0, (float(rect.width()) - pw) / 2.0)
                py = float(rect.top()) + (float(rect.height()) - ph) / 2.0
                pill_r = _QRectF(px, py, pw, ph)
                painter.setPen(QPen(QColor(brd_c), 1.1))
                painter.setBrush(QColor(bg_c))
                painter.drawRoundedRect(pill_r, 8.0, 8.0)
                painter.setFont(f_p)
                painter.setPen(QColor(fg_c))
                el = fm.elidedText(lbl, Qt.TextElideMode.ElideRight, int(pw - 8))
                painter.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, el)
            elif has_pdf:
                f_s = QFont(option.font)
                f_s.setPixelSize(11)
                f_s.setWeight(QFont.Weight.Normal)
                painter.setFont(f_s)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, "Sin descargar")
            else:
                f_m = QFont(option.font)
                f_m.setPixelSize(11)
                painter.setFont(f_m)
                painter.setPen(QColor(_P["text_tertiary"]))
                painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, "—")
        finally:
            painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        folio_idx = index.siblingAtColumn(1)
        dyn_h = folio_idx.data(FolioInstrumentoDelegate.ROLE_ROW_HEIGHT) if folio_idx.isValid() else None
        base_h = int(dyn_h) if (dyn_h and int(dyn_h) > 0) else 54
        return QSize(114, max(54, base_h))


class _ExtDownloadSignals(QObject):
    finished = pyqtSignal(dict)


class _RegisterExternalDownloadWorker(QRunnable):
    def __init__(
        self,
        folios: list[str],
        *,
        tipo_descarga: str = "PDF",
        nombre_archivo: Optional[str] = None,
        updated_by: str = "",
        user_role: str = "",
    ):
        super().__init__()
        self.signals = _ExtDownloadSignals()
        self._folios = list(folios or [])
        self._tipo = tipo_descarga
        self._nombre = nombre_archivo
        self._updated_by = updated_by
        self._user_role = user_role

    def run(self) -> None:
        try:
            from services.control_recepcion_service import ControlRecepcionDesktopRepo
            res = ControlRecepcionDesktopRepo.registrar_descarga_externa(
                self._folios,
                tipo_descarga=self._tipo,
                nombre_archivo=self._nombre,
                updated_by=self._updated_by,
                user_role=self._user_role,
            )
            try:
                self.signals.finished.emit(dict(res or {}))
            except RuntimeError:
                pass
        except Exception as exc_reg:
            logger.debug("No se pudo registrar descarga externa en recepcion_descargas: %s", exc_reg)


# =============================================================================
# Helpers de sesion
# =============================================================================
def _session_has_role(*roles: str) -> bool:
    """Retorna True si la sesion activa tiene alguno de los roles indicados."""
    if not _HAS_SESSION or not session or not session.is_authenticated:
        return False
    user_roles = set(getattr(session, "roles", []) or [])
    if not user_roles and getattr(session, "role", None):
        user_roles = {session.role}
    return bool(user_roles & set(roles))


# =============================================================================
# Dialogo de edicion rapida de OS
# =============================================================================
class QuickEditOSDialog(QDialog):
    """Dialogo de edicion rapida de datos de una Orden de Servicio con timeline de fechas."""

    _ESTADOS_VALIDOS = ["PROCESO", "ESCANEADA", "COMPLETADA", "CANCELADA"]

    def __init__(self, os_id: int, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setWindowTitle("Editar Orden de Servicio")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 540, 540)
        except Exception:
            self.setMinimumWidth(500)
        self.os_id = os_id

        can_edit_servicio = _session_has_role("admin", "logistica")
        can_edit_estado   = _session_has_role("admin")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)

        # Timeline horizontal compacto: Formato creado ──▶ Realizado y firmado
        from ui.theme import PALETTE as _P
        self._timeline_frame = QFrame(self)
        self._timeline_frame.setObjectName("quick_edit_timeline")
        self._timeline_frame.setStyleSheet(
            f"QFrame#quick_edit_timeline {{ background-color: {_P['surface_muted']};"
            f" border: 1px solid {_P['border']}; border-radius: 9px; }}"
        )
        tl_lay = QHBoxLayout(self._timeline_frame)
        tl_lay.setContentsMargins(12, 10, 12, 10)
        tl_lay.setSpacing(10)

        self._lbl_timeline_creado = QLabel("Formato creado: —", self._timeline_frame)
        self._lbl_timeline_creado.setWordWrap(True)
        self._lbl_timeline_creado.setStyleSheet(
            f"font-size: 11px; font-weight: 600; color: {_P['text_primary']}; border: none; background: transparent;"
        )
        tl_lay.addWidget(self._lbl_timeline_creado, 1)

        lbl_arrow = QLabel("──▶", self._timeline_frame)
        lbl_arrow.setStyleSheet(
            f"font-size: 11px; font-weight: 700; color: {_P['text_secondary']}; border: none; background: transparent;"
        )
        tl_lay.addWidget(lbl_arrow)

        self._lbl_timeline_firmado = QLabel("Realizado y firmado: Pendiente", self._timeline_frame)
        self._lbl_timeline_firmado.setWordWrap(True)
        self._lbl_timeline_firmado.setStyleSheet(
            f"font-size: 11px; font-weight: 600; color: {_P['text_secondary']}; border: none; background: transparent;"
        )
        tl_lay.addWidget(self._lbl_timeline_firmado, 1)

        self._lbl_timeline_delta = QLabel("Sin firmar", self._timeline_frame)
        self._lbl_timeline_delta.setStyleSheet(
            f"background-color: {_P['surface']}; color: {_P['text_secondary']};"
            f" border: 1px solid {_P['border']}; border-radius: 6px;"
            f" padding: 2px 8px; font-size: 10.5px; font-weight: 700;"
        )
        tl_lay.addWidget(self._lbl_timeline_delta)
        outer.addWidget(self._timeline_frame)

        self.combo_servicio = QComboBox()
        self.combo_servicio.setEnabled(can_edit_servicio)
        if not can_edit_servicio:
            self.combo_servicio.setToolTip("Solo Admin y Logistica pueden cambiar el tipo de servicio")

        self.combo_tecnico = QComboBox()

        self.combo_estado = QComboBox()
        for est in self._ESTADOS_VALIDOS:
            self.combo_estado.addItem(est, est)
        self.combo_estado.setEnabled(can_edit_estado)
        if not can_edit_estado:
            self.combo_estado.setToolTip("Solo Admin puede cambiar el estado")

        self.text_obs = QTextEdit()
        self.text_obs.setMaximumHeight(80)

        lay = QFormLayout()
        lay.setSpacing(10)
        lay.addRow("Tipo de Servicio:", self.combo_servicio)
        lay.addRow("Tecnico Asignado:", self.combo_tecnico)
        lay.addRow("Estado:",           self.combo_estado)
        lay.addRow("Observaciones:",    self.text_obs)
        outer.addLayout(lay)

        self.btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.btn_box.accepted.connect(self.accept)
        self.btn_box.rejected.connect(self.reject)
        outer.addWidget(self.btn_box)

        self._load_data()

    def set_timeline_data(self, creado_at: Any, creado_por: Any, firmado_at: Any) -> None:
        from ui.theme import PALETTE as _P
        from services.control_recepcion_service import calcular_resumen_fechas

        res = calcular_resumen_fechas(creado_at, firmado_at)
        por_s = str(creado_por or "").strip()
        cre_s = res["creado_at"] or "—"
        self._lbl_timeline_creado.setText(
            f"Formato creado: {cre_s}" + (f"\n({por_s})" if por_s else "")
        )
        if res["firmado_at"]:
            self._lbl_timeline_firmado.setText(f"Realizado y firmado:\n{res['firmado_at']}")
            self._lbl_timeline_firmado.setStyleSheet(
                f"font-size: 11px; font-weight: 700; color: {_P['sem_green_fg']}; border: none; background: transparent;"
            )
        else:
            self._lbl_timeline_firmado.setText("Realizado y firmado:\nPendiente")
            self._lbl_timeline_firmado.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {_P['text_secondary']}; border: none; background: transparent;"
            )

        nivel = res["nivel"]
        if nivel == "mismo_dia":
            bg_d, fg_d = _P["sem_green_bg"], _P["sem_green_fg"]
        elif nivel == "diferido":
            bg_d, fg_d = _P["sem_amber_bg"], _P["sem_amber_fg"]
        elif nivel == "retraso":
            bg_d, fg_d = _P["sem_red_bg"], _P["sem_red_fg"]
        else:
            bg_d, fg_d = _P["surface"], _P["text_secondary"]

        self._lbl_timeline_delta.setText(res["etiqueta_delta"])
        self._lbl_timeline_delta.setStyleSheet(
            f"background-color: {bg_d}; color: {fg_d};"
            f" border: 1px solid {_P['border']}; border-radius: 6px;"
            f" padding: 3px 9px; font-size: 10.5px; font-weight: 700;"
        )

    def _load_data(self):
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                try:
                    from services.catalog_cache import catalog_cache
                    for srv in (catalog_cache.get_tipos_servicio() or []):
                        if isinstance(srv, dict) and srv.get("id") is not None:
                            self.combo_servicio.addItem(str(srv.get("nombre") or ""), int(srv["id"]))
                    for tec in (catalog_cache.get_tecnicos() or []):
                        if isinstance(tec, dict) and tec.get("id") is not None:
                            self.combo_tecnico.addItem(str(tec.get("nombre_completo") or ""), int(tec["id"]))
                except Exception:
                    pass

                resp = api_client.get(f"/api/v1/desktop/orden/{self.os_id}", timeout=(8.0, 25.0))
                if getattr(resp, "status_code", 0) == 200:
                    d = resp.json() or {}
                    sid = d.get("id_tipo_servicio")
                    tid = d.get("id_tecnico")
                    estado = d.get("estado")
                    obs = d.get("observaciones")
                    if sid is not None and self.combo_servicio.findData(sid) < 0 and d.get("tipo_servicio"):
                        self.combo_servicio.addItem(str(d["tipo_servicio"]), sid)
                    if tid is not None and self.combo_tecnico.findData(tid) < 0 and d.get("tecnico"):
                        self.combo_tecnico.addItem(str(d["tecnico"]), tid)
                    idx_s = self.combo_servicio.findData(sid)
                    if idx_s >= 0:
                        self.combo_servicio.setCurrentIndex(idx_s)
                    idx_t = self.combo_tecnico.findData(tid)
                    if idx_t >= 0:
                        self.combo_tecnico.setCurrentIndex(idx_t)
                    idx_e = self.combo_estado.findData(estado)
                    if idx_e >= 0:
                        self.combo_estado.setCurrentIndex(idx_e)
                    self.text_obs.setPlainText(str(obs or ""))
                    self.set_timeline_data(
                        d.get("creado_formato_at") or d.get("created_at") or d.get("fecha"),
                        d.get("creado_por"),
                        d.get("firmado_at"),
                    )
                return

            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT id, nombre FROM cat_tipo_servicio ORDER BY nombre")
                for sid, sname in cur.fetchall():
                    self.combo_servicio.addItem(sname, sid)

                cur.execute(
                    "SELECT id, nombre_completo FROM cat_tecnicos "
                    "WHERE activo=TRUE ORDER BY nombre_completo"
                )
                for tid, tname in cur.fetchall():
                    self.combo_tecnico.addItem(tname, tid)

                try:
                    cur.execute(
                        "SELECT id_tipo_servicio, id_tecnico, observaciones, estado, "
                        "COALESCE(creado_formato_at, created_at, fecha::timestamp)::text, "
                        "COALESCE(creado_por, ''), firmado_at::text "
                        "FROM ordenes_servicio WHERE id=%s",
                        (self.os_id,),
                    )
                    row = cur.fetchone()
                except Exception:
                    conn.rollback()
                    cur.execute(
                        "SELECT id_tipo_servicio, id_tecnico, observaciones, estado, fecha::text "
                        "FROM ordenes_servicio WHERE id=%s",
                        (self.os_id,),
                    )
                    r_fb = cur.fetchone()
                    row = (r_fb[0], r_fb[1], r_fb[2], r_fb[3], r_fb[4], "", None) if r_fb else None

                if row:
                    sid, tid, obs, estado, cre_at, cre_por, fir_at = row
                    idx_s = self.combo_servicio.findData(sid)
                    if idx_s >= 0:
                        self.combo_servicio.setCurrentIndex(idx_s)
                    idx_t = self.combo_tecnico.findData(tid)
                    if idx_t >= 0:
                        self.combo_tecnico.setCurrentIndex(idx_t)
                    idx_e = self.combo_estado.findData(estado)
                    if idx_e >= 0:
                        self.combo_estado.setCurrentIndex(idx_e)
                    self.text_obs.setPlainText(obs or "")
                    self.set_timeline_data(cre_at, cre_por, fir_at)
            _db_pool.release_connection(conn)
        except Exception as e:
            logger.error("Error cargando datos de edicion rapida: %s", e)

    def save_data(self) -> bool:
        sid    = self.combo_servicio.currentData()
        tid    = self.combo_tecnico.currentData()
        obs    = self.text_obs.toPlainText().strip()
        estado = self.combo_estado.currentData()
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET id_tipo_servicio = %s,
                        id_tecnico       = %s,
                        observaciones    = %s,
                        estado           = %s,
                        updated_at       = NOW()
                    WHERE id = %s
                    """,
                    (sid, tid, obs, estado, self.os_id),
                )
            conn.commit()
            _db_pool.release_connection(conn)
            return True
        except Exception as e:
            logger.error("Error guardando edicion rapida: %s", e)
            return False


class AsignarRecabarFirmaDialog(QDialog):
    """
    Diálogo minimalista Apple (Light/Dark) para asignar a un técnico la recolección
    de la firma del cliente en planta SIN modificar al técnico responsable original.
    """

    def __init__(
        self,
        titulo_objetivo: str,
        tecnico_original: str,
        tecnicos: list[tuple[int, str]],
        tecnico_actual_recaba_id: Optional[int] = None,
        parent=None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setWindowTitle(f"Asignar para recabar firma — {titulo_objetivo}")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 480, 320)
        except Exception:
            self.setMinimumWidth(460)
        self.setModal(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(14)

        lbl_hdr = QLabel(f"Asignar recolección de firma · {titulo_objetivo}")
        lbl_hdr.setProperty("role", "sectionTitle")
        lbl_hdr.setWordWrap(True)
        lay.addWidget(lbl_hdr)

        nota_box = QFrame()
        nota_box.setProperty("subCard", True)
        n_lay = QVBoxLayout(nota_box)
        n_lay.setContentsMargins(12, 10, 12, 10)
        lbl_nota = QLabel(
            f"El técnico responsable original (<b>{tecnico_original or 'Sin asignar'}</b>) y su firma "
            "<b>NO se modificarán</b>; el técnico elegido solo recabará la firma del cliente en planta."
        )
        lbl_nota.setWordWrap(True)
        lbl_nota.setProperty("role", "muted")
        n_lay.addWidget(lbl_nota)
        lay.addWidget(nota_box)

        lbl_sel = QLabel("Técnico que recabará la firma del cliente:")
        lbl_sel.setProperty("role", "fieldLabel")
        lay.addWidget(lbl_sel)

        self._combo = QComboBox()
        self._combo.setFixedHeight(38)
        sel_idx = 0
        for i, (tid, tname) in enumerate(tecnicos):
            self._combo.addItem(str(tname), int(tid))
            if tecnico_actual_recaba_id is not None and int(tid) == int(tecnico_actual_recaba_id):
                sel_idx = i
        if tecnicos:
            self._combo.setCurrentIndex(sel_idx)
        lay.addWidget(self._combo)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.setFixedHeight(36)
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)

        btn_ok = QPushButton("Asignar para firma")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setFixedHeight(36)
        btn_ok.setEnabled(bool(tecnicos))
        btn_ok.clicked.connect(self.accept)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)

    def selected_tecnico(self) -> tuple[Optional[int], str]:
        tid = self._combo.currentData()
        return (int(tid) if tid is not None else None, self._combo.currentText().strip())


class _KpiMiniBadgeIcon(QWidget):
    """Micro-badge vectorial de 22x22 px con fondo tintado suave para tarjetas KPICard."""

    def __init__(self, icon_key: str = "layers", accent_color: str = "#64748B", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._key = icon_key or "layers"
        self._color = QColor(accent_color or "#64748B")
        self.setFixedSize(22, 22)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_icon(self, icon_key: str, accent_color: Optional[str] = None) -> None:
        self._key = icon_key or self._key
        if accent_color:
            self._color = QColor(accent_color)
        self.update()

    def set_compact(self, compact: bool) -> None:
        sz = 18 if compact else 22
        self.setFixedSize(sz, sz)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        try:
            from ui.theme import theme_manager
            is_dark = theme_manager.is_dark()
        except Exception:
            is_dark = False
        col = QColor(self._color)
        if is_dark and col.name().lower() in ("#18181b", "#111827", "#1d1d1f"):
            col = QColor("#E5E7EB")
        bg = QColor(col)
        bg.setAlpha(38 if is_dark else 26)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(0, 0, int(w), int(h), 6.0, 6.0)

        pen = QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        m = w * 0.27
        s = w - 2.0 * m
        if self._key == "clock":
            p.drawEllipse(int(round(m)), int(round(m)), int(round(s)), int(round(s)))
            cx, cy = w * 0.5, h * 0.5
            p.drawLine(int(round(cx)), int(round(cy - s * 0.25)), int(round(cx)), int(round(cy)))
            p.drawLine(int(round(cx)), int(round(cy)), int(round(cx + s * 0.22)), int(round(cy + s * 0.1)))
        elif self._key == "check":
            path = QPainterPath()
            path.moveTo(m + s * 0.12, h * 0.52)
            path.lineTo(w * 0.44, h - m - s * 0.12)
            path.lineTo(w - m - s * 0.08, m + s * 0.16)
            p.drawPath(path)
        elif self._key == "scan":
            r = s * 0.28
            p.drawLine(int(m), int(m + r), int(m), int(m))
            p.drawLine(int(m), int(m), int(m + r), int(m))
            p.drawLine(int(w - m - r), int(m), int(w - m), int(m))
            p.drawLine(int(w - m), int(m), int(w - m), int(m + r))
            p.drawLine(int(m), int(h - m - r), int(m), int(h - m))
            p.drawLine(int(m), int(h - m), int(m + r), int(h - m))
            p.drawLine(int(w - m - r), int(h - m), int(w - m), int(h - m))
            p.drawLine(int(w - m), int(h - m - r), int(w - m), int(h - m))
        else:
            p.drawRoundedRect(int(round(m)), int(round(m)), int(round(s)), int(round(s * 0.72)), 2.0, 2.0)
            p.drawLine(int(round(m + 2)), int(round(h - m)), int(round(w - m - 2)), int(round(h - m)))
        p.end()


# =============================================================================
# Tarjeta KPI -- Estilo Tier-1 Ejecutivo (con badge, pill % y barra semantica)
# =============================================================================
class KPICard(QFrame):
    """
    Tarjeta KPI Corporativa Tier-1 Básculas PESA (clic para filtrar rápido):
    Badge superior derecho, píldora de porcentaje y micro-barra de progreso semántica inferior.
    """

    clicked = pyqtSignal(str)

    def __init__(self, title: str, value: str, subtitle: str = "",
                 value_color: str = "#111827", accent_color: str = "#C8102E",
                 filter_key: str = "", dot_color: Optional[str] = None,
                 icon_key: str = "layers", parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._value_color = value_color
        self._accent_color = accent_color
        self._bar_color = QColor(dot_color or accent_color or "#C8102E")
        self._filter_key = filter_key
        self._active = False
        self._pct: Optional[float] = None
        self._pill_text: str = ""
        self._compact: bool = False
        self.setObjectName("kpi_card")
        self.setProperty("kpiCard", True)
        self.setProperty("active", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Filtrar tabla por: {title}")

        self.setMinimumSize(115, 92)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        lay = QVBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(3)

        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(6)

        if dot_color:
            dot = QLabel()
            dot.setFixedSize(6, 6)
            dot.setStyleSheet(f"background-color: {dot_color}; border-radius: 3px; border: none;")
            head_row.addWidget(dot)

        lbl_title = QLabel(title.upper())
        lbl_title.setObjectName("kpi_title")
        self._lbl_title = lbl_title
        head_row.addWidget(lbl_title, stretch=1)

        self._lbl_active_tag = QLabel("Activo")
        self._lbl_active_tag.setProperty("role", "errorText")
        self._lbl_active_tag.setVisible(False)
        head_row.addWidget(self._lbl_active_tag)

        self._badge_icon = _KpiMiniBadgeIcon(
            icon_key=icon_key,
            accent_color=dot_color or accent_color or "#64748B",
            parent=self,
        )
        head_row.addWidget(self._badge_icon)
        lay.addLayout(head_row)

        val_row = QHBoxLayout()
        val_row.setContentsMargins(0, 0, 0, 0)
        val_row.setSpacing(8)

        self.lbl_value = QLabel(value)
        self.lbl_value.setObjectName("kpi_value")
        val_row.addWidget(self.lbl_value)

        self._lbl_pct_pill = QLabel("")
        self._lbl_pct_pill.setFixedHeight(20)
        self._lbl_pct_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_pct_pill.setVisible(False)
        val_row.addWidget(self._lbl_pct_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        val_row.addStretch(1)
        lay.addLayout(val_row)

        self._lbl_sub: Optional[QLabel] = None
        if subtitle:
            lbl_sub = QLabel(subtitle)
            lbl_sub.setObjectName("kpi_subtitle")
            self._lbl_sub = lbl_sub
            lay.addWidget(lbl_sub)

        lay.addStretch()
        self._apply_card_style()
        self._apply_pill_style()

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        self._badge_icon.set_compact(self._compact)
        if compact:
            self.setMinimumSize(100, 68)
            self.setFixedHeight(68)
            self._lay.setContentsMargins(12, 7, 12, 9)
            self._lay.setSpacing(1)
            self.lbl_value.setStyleSheet("font-size: 19px; font-weight: 700; background: transparent; border: none;")
            if self._lbl_sub is not None:
                self._lbl_sub.setStyleSheet("font-size: 10px; background: transparent; border: none;")
        else:
            self.setMinimumSize(115, 92)
            self.setFixedHeight(94)
            self._lay.setContentsMargins(16, 12, 16, 12)
            self._lay.setSpacing(3)
            self.lbl_value.setStyleSheet("")
            if self._lbl_sub is not None:
                self._lbl_sub.setStyleSheet("")
        self._apply_pill_style()

    def _apply_pill_style(self) -> None:
        try:
            from ui.theme import theme_manager
            is_dark = theme_manager.is_dark()
        except Exception:
            is_dark = False
        bg = "#1C2230" if is_dark else "#F1F5F9"
        fg = "#D1D5DB" if is_dark else "#475569"
        brd = "#2E3648" if is_dark else "#E2E8F0"
        fs = "9.5px" if self._compact else "10.5px"
        pad = "0 6px" if self._compact else "0 7px"
        self._lbl_pct_pill.setFixedHeight(17 if self._compact else 20)
        self._lbl_pct_pill.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {brd};"
            f" border-radius: 9px; padding: {pad}; font-size: {fs}; font-weight: 700;"
        )

    def apply_theme(self, _is_dark: bool = False) -> None:
        self._apply_pill_style()
        self._badge_icon.update()
        self.update()

    def _apply_card_style(self) -> None:
        self.setProperty("active", bool(self._active))
        try:
            from ui.theme import repolish_widget
            repolish_widget(self)
        except Exception:
            pass
        if hasattr(self, "_lbl_active_tag"):
            self._lbl_active_tag.setVisible(self._active and self._filter_key not in ("", "all"))

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self._apply_card_style()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._filter_key)
        super().mousePressEvent(event)

    def set_value(self, value: str) -> None:
        self.lbl_value.setText(value)

    def set_telemetry(
        self,
        value: str,
        pct: Optional[float] = None,
        pill_text: str = "",
        accent_color: Optional[str] = None,
    ) -> None:
        self.lbl_value.setText(str(value))
        self._pct = max(0.0, min(100.0, float(pct))) if pct is not None else None
        self._pill_text = str(pill_text or "").strip()
        if accent_color:
            self._bar_color = QColor(accent_color)
            self._badge_icon.set_icon(self._badge_icon._key, accent_color)
        self._lbl_pct_pill.setText(self._pill_text)
        self._lbl_pct_pill.setVisible(bool(self._pill_text))
        self._apply_pill_style()
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        if w <= 24 or h <= 16:
            p.end()
            return
        try:
            from ui.theme import theme_manager
            is_dark = theme_manager.is_dark()
        except Exception:
            is_dark = False
        clip = QPainterPath()
        clip.addRoundedRect(1.0, 1.0, float(w - 2), float(h - 2), 11.0, 11.0)
        p.setClipPath(clip)

        bar_h = 4
        y_bar = h - bar_h
        track_col = QColor("#232938" if is_dark else "#EEF2F6")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_col)
        p.drawRect(0, y_bar, w, bar_h)

        if self._pct is not None and self._pct > 0.0:
            fill_col = QColor(self._bar_color)
            if is_dark and fill_col.name().lower() in ("#18181b", "#111827", "#1d1d1f"):
                fill_col = QColor("#9CA3AF")
            fill_w = max(6, int(round(w * (self._pct / 100.0))))
            p.setBrush(fill_col)
            p.drawRect(0, y_bar, fill_w, bar_h)
        p.end()


# =============================================================================
# Worker de sincronizacion en QThread
# =============================================================================
class _SyncWorker(QThread):
    """Worker que sube registros PENDING de SQLite a PostgreSQL en background."""

    progress     = pyqtSignal(int, int, str)
    finished_ok  = pyqtSignal(int)
    finished_err = pyqtSignal(str)
    started_sync = pyqtSignal(int)
    no_pending   = pyqtSignal()
    offline      = pyqtSignal()

    def run(self) -> None:
        try:
            if not _HAS_SYNC or _sync_manager is None:
                self.finished_err.emit("SyncManager no disponible.")
                return
            if not _sync_manager.is_online():
                self.offline.emit()
                return
            
            pending = _sync_manager.get_pending_count()
            if pending == 0:
                self.no_pending.emit()
                return

            self.started_sync.emit(pending)
            n = _sync_manager.upload_pending(
                progress_callback=lambda cur, tot, f: self.progress.emit(cur, tot, f)
            )
            self.finished_ok.emit(n)
        except Exception as exc:
            self.finished_err.emit(str(exc))


# =============================================================================
# Worker de carga del Dashboard en QThread
# Ejecuta las 3 queries (KPIs + filtros + tabla) en background para que
# el hilo principal nunca se congele esperando respuesta de Render.
# =============================================================================
class _DashboardLoader(QThread):
    """
    Carga KPIs, filtros y registros de tabla en un hilo separado.
    Emite señales con los resultados para que el hilo principal los aplique.

    Todas las queries se consolidan en UN SOLO viaje a la BD cuando es posible,
    y la query de tabla usa LEFT JOIN en lugar de EXISTS() subquery por fila.
    """

    # Resultados de KPIs: (total, proceso, terminadas, fisicos_pend)
    kpis_ready   = pyqtSignal(int, int, int, int)
    # Conteo total de órdenes en Modo Entrenamiento (para pestaña Entrenamiento (N))
    ent_count_ready = pyqtSignal(int)
    # Resultados de filtros: list[tuple[int, str]] tecnicos
    filters_ready = pyqtSignal(list)
    # Resultados de tabla: list de tuplas
    rows_ready   = pyqtSignal(list)
    # Metadatos de trazabilidad Creación vs Firma por folio
    fechas_meta_ready = pyqtSignal(dict)
    # Error genérico
    error        = pyqtSignal(str)

    def __init__(
        self,
        fecha_desde,
        fecha_hasta,
        roles: set,
        id_tecnico,
        combo_tec_id,
        combo_estado: str | None,
        load_filters: bool = False,
        modo_entrenamiento: bool = False,
        criterio_fecha: str = "firmado",
        parent=None,
    ):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._fd          = fecha_desde
        self._fh          = fecha_hasta
        self._roles       = roles
        self._id_tecnico  = id_tecnico
        self._tec_filter  = combo_tec_id
        self._estado_filt = combo_estado
        self._load_filters = load_filters
        self._modo_entrenamiento = bool(modo_entrenamiento)
        from services.control_recepcion_service import normalizar_criterio_fecha
        self._criterio_fecha = normalizar_criterio_fecha(criterio_fecha)

    # ------------------------------------------------------------------
    def _run_api(self) -> None:
        from services.api_client import api_client
        params: dict[str, Any] = {
            "modo_entrenamiento": "true" if self._modo_entrenamiento else "false",
            "criterio_fecha": self._criterio_fecha,
            "limit": 500,
        }
        if self._fd is not None:
            params["fecha_desde"] = self._fd.isoformat() if hasattr(self._fd, "isoformat") else str(self._fd)
        if self._fh is not None:
            params["fecha_hasta"] = self._fh.isoformat() if hasattr(self._fh, "isoformat") else str(self._fh)
        if self._tec_filter is not None:
            params["tecnico_id"] = int(self._tec_filter)
        if self._estado_filt:
            params["estado"] = str(self._estado_filt)

        resp = api_client.get("/api/v1/desktop/dashboard", params=params, timeout=(10.0, 45.0), retries=2)
        if getattr(resp, "status_code", 0) != 200:
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:
                detail = str(getattr(resp, "text", "") or "")[:200]
            raise RuntimeError(f"Error API Render (HTTP {getattr(resp, 'status_code', 0)}): {detail or 'Sin respuesta del servidor'}")

        data = resp.json() or {}
        self.ent_count_ready.emit(int(data.get("ent_count", 0) or 0))
        kpis = data.get("kpis") or {}
        self.kpis_ready.emit(
            int(kpis.get("total", 0) or 0),
            int(kpis.get("proceso", 0) or 0),
            int(kpis.get("cerrados", 0) or 0),
            int(kpis.get("formatos_fisicos", kpis.get("fisicos", 0)) or 0),
        )
        if self._load_filters:
            global _TECNICOS_CACHE
            import time as _t
            tecs = [
                (int(t["id"]), str(t.get("nombre_completo") or ""))
                for t in (data.get("tecnicos") or [])
                if isinstance(t, dict) and t.get("id") is not None
            ]
            _TECNICOS_CACHE = (_t.monotonic(), tecs)
            self.filters_ready.emit(tecs)

        fechas_meta = dict(data.get("fechas_meta") or {})
        self.fechas_meta_ready.emit(fechas_meta)
        rows = [tuple(r) for r in (data.get("rows") or [])]
        self.rows_ready.emit(rows)

    # ------------------------------------------------------------------
    def run(self) -> None:
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                try:
                    self._run_api()
                except Exception as exc:
                    logger.exception("[DashboardLoader API] Error cargando dashboard desde Render: %s", exc)
                    self.error.emit(str(exc))
                return
        except Exception as exc_chk:
            logger.exception("[DashboardLoader] Error verificando modo API: %s", exc_chk)

        if not _DEPS_OK or _db_pool is None:
            self._run_offline()
            return
        try:
            conn = _db_pool.get_connection()
            try:
                _asegurar_columnas_correo_bd_sync(conn)
                try:
                    with conn.cursor() as _c_traza:
                        _c_traza.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_formato_at TIMESTAMP")
                        _c_traza.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_por TEXT")
                        _c_traza.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firmado_at TIMESTAMP")
                    conn.commit()
                except Exception:
                    conn.rollback()
                self._run_kpis(conn)
                if self._load_filters:
                    self._run_filters(conn)
                self._run_table(conn)
                conn.commit()
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc:
            import traceback
            print("ERROR EN DASHBOARD WORKER:")
            traceback.print_exc()
            logger.warning("[DashboardLoader] Error: %s", exc)
            self.error.emit(str(exc))

    # ------------------------------------------------------------------
    def _run_offline(self) -> None:
        """Carga desde SQLite cuando no hay BD remota disponible."""
        if not _HAS_SYNC or _sync_manager is None:
            return
        try:
            fd = self._fd.isoformat() if self._fd else None
            fh = self._fh.isoformat() if self._fh else None
            kpis = _sync_manager.get_local_kpis(fd, fh)
            self.kpis_ready.emit(
                int(kpis.get("total", 0)),
                int(kpis.get("proceso", 0)),
                int(kpis.get("terminadas", 0)),
                int(kpis.get("fisicos_pend", 0)),
            )
            _FULL_ACCESS = {"admin", "logistica", "recepcion"}
            id_tec_offline = None
            if not (self._roles & _FULL_ACCESS):
                id_tec_offline = self._id_tecnico
            
            rows_dicts = _sync_manager.get_local_orders(
                fecha_desde=fd, fecha_hasta=fh,
                id_tecnico=id_tec_offline,
            )
            rows = [
                (
                    d.get("folio_os"), d.get("fecha"), d.get("cliente_nombre"),
                    d.get("sucursal_nombre", ""), d.get("tecnico_nombre"),
                    d.get("tipo_servicio_nombre"), d.get("modalidad"), d.get("estado"),
                    d.get("id"), d.get("id_lote"), bool(d.get("tiene_adjunto")),
                    d.get("sync_status", "PENDING"), d.get("rango_lote"),
                    d.get("sync_check_status", "ASIGNADA"),
                    bool(d.get("has_pdf") or d.get("pdf_b64")),
                    d.get("pdf_path"),
                    d.get("pdf_url"),
                    d.get("datos_tecnicos_json"),
                    d.get("estatus", d.get("estado")),
                    d.get("tipo_instrumento", ""),
                    d.get("marca", ""),
                    d.get("modelo", ""),
                    bool(d.get("correo_enviado") or d.get("email_enviado", False)),
                    d.get("correo_destino") or d.get("correo_cliente", ""),
                    d.get("fecha_envio_correo") or d.get("fecha_envio_email"),
                    d.get("ns", ""),
                    d.get("id_equipo", ""),
                    d.get("ubicacion", ""),
                    d.get("numero_cca", ""),
                    d.get("numero_dve", ""),
                    d.get("correo_cc", "recepcion@basculaspesa.com.mx"),
                    d.get("motivo_cancelacion", ""),
                    d.get("cancelada_por", ""),
                    d.get("fecha_cancelacion", ""),
                    bool(d.get("pendiente_firma", False)),
                    d.get("tecnico_recaba_firma_id"),
                    d.get("tecnico_recaba_firma_nombre", ""),
                    d.get("firma_recabada_por", ""),
                )
                for d in rows_dicts
            ]
            from services.control_recepcion_service import calcular_resumen_fechas
            meta_off: dict[str, dict[str, Any]] = {}
            for d in rows_dicts:
                fk = str(d.get("folio_os") or "").strip()
                if not fk:
                    continue
                rf = calcular_resumen_fechas(
                    d.get("creado_formato_at") or d.get("created_at") or d.get("fecha"),
                    d.get("firmado_at"),
                    fecha_servicio=d.get("fecha_servicio") or d.get("fecha"),
                    fecha_conclusion=d.get("fecha_conclusion") or d.get("firmado_at"),
                    estado=d.get("estatus") or d.get("estado"),
                    pendiente_firma=d.get("pendiente_firma"),
                )
                mi = {
                    "folio_os": fk,
                    "creado_formato_at": rf["creado_at"],
                    "creado_por": str(d.get("creado_por") or "").strip(),
                    "firmado_at": rf["firmado_at"],
                    "dias_diferencia": rf["dias_diferencia"],
                    "etiqueta_delta": rf["etiqueta_delta"],
                    "chip_corto": rf["chip_corto"],
                    "nivel_fecha": rf["nivel"],
                    "fecha_servicio": rf.get("fecha_servicio"),
                    "fecha_servicio_corta": rf.get("fecha_servicio_corta"),
                    "fecha_conclusion": rf.get("fecha_conclusion"),
                    "fecha_conclusion_fecha": rf.get("fecha_conclusion_fecha"),
                    "fecha_conclusion_hora": rf.get("fecha_conclusion_hora"),
                    "fecha_conclusion_corta": rf.get("fecha_conclusion_corta"),
                    "diferencia_dias_firma": rf.get("diferencia_dias_firma"),
                    "es_pendiente_firma": bool(rf.get("es_pendiente_firma")),
                    "tooltip_doble_fecha": rf.get("tooltip_doble_fecha"),
                }
                meta_off[fk] = mi
                meta_off[fk.upper()] = mi
            self.fechas_meta_ready.emit(meta_off)
            self.rows_ready.emit(rows)
        except Exception as exc:
            logger.warning("[DashboardLoader] Offline error: %s", exc)
            self.error.emit(str(exc))

    # ------------------------------------------------------------------
    def _run_kpis(self, conn) -> None:
        """
        Calcula los contadores del periodo sobre EXACTAMENTE el mismo universo
        que la tabla (_run_table): mismo rango de fechas, mismo RBAC y mismo
        filtro de técnico. Así TOTAL >= EN PROCESO + CERRADOS siempre.

        IMPORTANTE: se usa COUNT(*) y no COUNT(os.id). COUNT(columna) ignora
        NULLs, y si alguna orden quedó con id NULL el TOTAL daba 0 mientras
        los COUNT(CASE ...) sí la contaban (bug 'TOTAL 0 / EN PROCESO 3').
        """
        conds: list = []
        params: list = []

        # Periodo seleccionado — idéntico a _run_table (según criterio_fecha)
        if self._criterio_fecha == "creacion":
            fecha_col_pg = "COALESCE(os.creado_formato_at::date, os.created_at::date, os.fecha::date)"
        elif self._criterio_fecha == "servicio":
            fecha_col_pg = "COALESCE(os.fecha_servicio, os.fecha::date)"
        else:
            fecha_col_pg = "COALESCE(os.fecha_conclusion::date, os.firmado_at::date, os.fecha_servicio, os.fecha::date)"
        if self._fd and self._fh:
            conds.append(f"{fecha_col_pg} >= %s AND {fecha_col_pg} <= %s")
            params.extend([self._fd, self._fh])

        # RBAC: técnicos de campo ven sus OS (incluyendo entrenamiento asignado)
        # Admin/Logística/Recepción separan Operación (es_entrenamiento=FALSE) vs Entrenamiento (TRUE)
        _FULL_ACCESS = {"admin", "logistica", "recepcion"}
        es_global = bool(self._roles & _FULL_ACCESS) or not self._roles
        if not es_global:
            if (("servicio" in self._roles or "calibrador" in self._roles
                    or "inspector" in self._roles) and self._id_tecnico):
                conds.append("(os.id_tecnico = %s OR os.tecnico_recaba_firma_id = %s)")
                params.extend([self._id_tecnico, self._id_tecnico])
        else:
            if self._modo_entrenamiento:
                conds.append("(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%%')")
            else:
                conds.append("COALESCE(os.es_entrenamiento, FALSE) = FALSE AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'")

        # Filtro de técnico del combo — idéntico a _run_table
        if self._tec_filter:
            conds.append("(os.id_tecnico = %s OR os.tecnico_recaba_firma_id = %s)")
            params.extend([self._tec_filter, self._tec_filter])

        where_sql = " AND ".join(conds) if conds else "TRUE"

        ent_total = 0
        with conn.cursor() as cur:
            try:
                cur.execute(
                    "SELECT COUNT(*) FROM ordenes_servicio "
                    "WHERE COALESCE(es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(folio_os, ''))) LIKE 'ENT-%%'"
                )
                ent_row = cur.fetchone()
                ent_total = int(ent_row[0] or 0) if ent_row else 0
            except Exception:
                ent_total = 0
            cur.execute(f"""
                SELECT
                    COUNT(*)                                                            AS total_periodo,
                    COUNT(*) FILTER (
                        WHERE UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                          AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                          AND (
                               os.estado ILIKE '%%proceso%%'
                            OR os.estado ILIKE 'abiert%%'
                            OR os.estado ILIKE 'pendiente%%'
                            OR os.estado ILIKE 'asignad%%'
                            OR COALESCE(NULLIF(TRIM(os.estado), ''), '') = ''
                          )
                    )                                                                   AS en_proceso,
                    COUNT(*) FILTER (
                        WHERE os.estado ILIKE '%%cerrad%%' OR os.estado ILIKE '%%finaliz%%'
                           OR os.estado ILIKE '%%complet%%' OR os.estado ILIKE 'escaneada'
                           OR os.estado ILIKE '%%firmad%%' OR os.estatus ILIKE '%%cerrad%%'
                           OR os.estado ILIKE '%%terminad%%'
                    )                                                                   AS cerrados,
                    COUNT(*) FILTER (WHERE os.modalidad ILIKE '%%fisic%%')               AS formatos_fisicos
                FROM ordenes_servicio os
                WHERE {where_sql}
            """, params)
            row = cur.fetchone()
        self.ent_count_ready.emit(ent_total)
        if row:
            self.kpis_ready.emit(
                int(row[0] or 0), int(row[1] or 0),
                int(row[2] or 0), int(row[3] or 0),
            )


    # ------------------------------------------------------------------
    def _run_filters(self, conn) -> None:
        global _TECNICOS_CACHE
        import time as _t
        now = _t.monotonic()
        if _TECNICOS_CACHE[1] and (now - _TECNICOS_CACHE[0]) < 300.0:
            self.filters_ready.emit(list(_TECNICOS_CACHE[1]))
            return
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, nombre_completo FROM cat_tecnicos "
                "WHERE activo=TRUE ORDER BY nombre_completo"
            )
            tecnicos = list(cur.fetchall())
        _TECNICOS_CACHE = (now, tecnicos)
        self.filters_ready.emit(tecnicos)

    # ------------------------------------------------------------------
    def _run_table(self, conn) -> None:
        """Query ligera sin blobs Base64 ni descompresión TOAST (length(pdf_b64) eliminado)."""
        conditions: list = []
        params: list = []

        # RBAC: técnico ve sus propias OS y las asignadas para recabar firma (incluye entrenamiento)
        _FULL_ACCESS = {"admin", "logistica", "recepcion"}
        es_global = bool(self._roles & _FULL_ACCESS) or not self._roles
        if not es_global:
            if (("servicio" in self._roles or "calibrador" in self._roles
                    or "inspector" in self._roles) and self._id_tecnico):
                conditions.append("(os.id_tecnico = %s OR os.tecnico_recaba_firma_id = %s)")
                params.extend([self._id_tecnico, self._id_tecnico])

        where_clause = ""
        if conditions:
            where_clause = "AND (" + " OR ".join(conditions) + ")"

        where_extra: list = []
        if es_global:
            if self._modo_entrenamiento:
                where_extra.append("(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%%')")
            else:
                where_extra.append("COALESCE(os.es_entrenamiento, FALSE) = FALSE AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'")
        if self._criterio_fecha == "creacion":
            fecha_col_pg = "COALESCE(os.creado_formato_at::date, os.created_at::date, os.fecha::date)"
        elif self._criterio_fecha == "servicio":
            fecha_col_pg = "COALESCE(os.fecha_servicio, os.fecha::date)"
        else:
            fecha_col_pg = "COALESCE(os.fecha_conclusion::date, os.firmado_at::date, os.fecha_servicio, os.fecha::date)"
        if self._fd and self._fh and not self._modo_entrenamiento:
            where_extra.append(f"{fecha_col_pg} >= %s AND {fecha_col_pg} <= %s")
            params.extend([self._fd, self._fh])
        if self._tec_filter:
            where_extra.append("(os.id_tecnico = %s OR os.tecnico_recaba_firma_id = %s)")
            params.extend([self._tec_filter, self._tec_filter])
        if self._estado_filt:
            ef_up = str(self._estado_filt).strip().upper()
            if ef_up == "PENDIENTE_FIRMA":
                where_extra.append("(COALESCE(os.pendiente_firma, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.estado, ''))) = 'PENDIENTE_FIRMA')")
            else:
                where_extra.append("os.estado = %s")
                params.append(self._estado_filt)

        if where_extra:
            where_clause += " AND " + " AND ".join(where_extra)

        sql = f"""
            SELECT
                folio_os,
                fecha_str,
                razon_social,
                ubicacion_final,
                nombre_completo,
                tipo_servicio_final,
                modalidad,
                estado_final,
                id,
                id_lote,
                tiene_adjunto,
                sync_status,
                rango_lote,
                sync_check_status,
                db_has_pdf,
                pdf_path,
                pdf_url,
                datos_tecnicos_json,
                estatus_real,
                tipo_instrumento,
                marca,
                modelo,
                email_enviado,
                correo_cliente,
                fecha_envio_email,
                ns,
                id_equipo,
                ubicacion_equipo,
                numero_cca,
                numero_dve,
                correo_cc,
                motivo_cancelacion,
                cancelada_por,
                fecha_cancelacion,
                pendiente_firma,
                tecnico_recaba_firma_id,
                tecnico_recaba_firma_nombre,
                firma_recabada_por
            FROM (
                SELECT DISTINCT ON (COALESCE(os.id::text, 'F:' || os.folio_os))
                    os.folio_os,
                    os.fecha::text AS fecha_str,
                    COALESCE(
                        cl.razon_social,
                        CASE
                            WHEN (os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'OSOCS-%%' OR os.folio_os ILIKE 'ENT-OSOCC-%%' OR os.folio_os ILIKE 'ENT-OSOI-%%' OR os.folio_os ILIKE 'ENT-OSOCS-%%') THEN COALESCE(NULLIF(TRIM(os.ubicacion), ''), 'Stock / Taller Básculas PESA')
                            ELSE NULL
                        END
                    ) AS razon_social,
                    COALESCE(
                        NULLIF(TRIM(suc.nombre_sucursal || ' — ' || suc.direccion), ' — '),
                        NULLIF(TRIM(suc.nombre_sucursal), ''),
                        NULLIF(TRIM(os.ubicacion), ''),
                        NULLIF(TRIM(cl.direccion || ', ' || cl.municipio || ', ' || cl.estado_rep), ', , '),
                        NULLIF(TRIM(cl.direccion), ''),
                        NULLIF(TRIM(cl.municipio || ', ' || cl.estado_rep), ', '),
                        cl.razon_social
                    ) AS ubicacion_final,
                    tc.nombre_completo,
                    CASE
                        WHEN os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'ENT-OSOI-%%' THEN 'Revisión Indicadores'
                        WHEN os.folio_os ILIKE 'OSOCS-%%' OR os.folio_os ILIKE 'ENT-OSOCS-%%' THEN 'Revisión Caja Sumadora'
                        WHEN os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'ENT-OSOCC-%%' THEN 'Observaciones Celda'
                        WHEN os.folio_os ILIKE 'OSOB-%%' OR os.folio_os ILIKE 'ENT-OSOB-%%' THEN 'Observaciones'
                        WHEN os.folio_os ILIKE 'RMA-%%' OR os.folio_os ILIKE 'ENT-RMA-%%' THEN 'Remisión de Material'
                        ELSE COALESCE(ts.nombre, os.tipo_servicio)
                    END AS tipo_servicio_final,
                    os.modalidad,
                    COALESCE(NULLIF(os.estado, ''), 'Proceso') AS estado_final,
                    os.id,
                    os.id_lote,
                    CASE WHEN adj.id IS NOT NULL THEN TRUE ELSE FALSE END AS tiene_adjunto,
                    COALESCE(os.sync_status, 'SYNCED')                    AS sync_status,
                    os.rango_lote,
                    COALESCE(os.sync_check_status, 'ASIGNADA')            AS sync_check_status,
                    (COALESCE(os.has_pdf, FALSE) OR os.pdf_generado IS TRUE OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS db_has_pdf,
                    os.pdf_path,
                    os.pdf_url,
                    os.datos_tecnicos_json,
                    COALESCE(os.estatus, os.estado)                       AS estatus_real,
                    COALESCE(ti.nombre, '')                               AS tipo_instrumento,
                    COALESCE(os.marca, '')                                AS marca,
                    COALESCE(os.modelo, '')                               AS modelo,
                    COALESCE(os.correo_enviado, os.email_enviado, FALSE)  AS email_enviado,
                    COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
                    COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
                    COALESCE(os.ns, '')                                   AS ns,
                    COALESCE(os.id_equipo::text, '')                      AS id_equipo,
                    COALESCE(os.ubicacion, '')                            AS ubicacion_equipo,
                    COALESCE(os.numero_cca, '')                           AS numero_cca,
                    COALESCE(os.numero_dve, '')                           AS numero_dve,
                    CASE
                        WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                          OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%%'
                        THEN COALESCE(os.correo_cc, '')
                        ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
                    END AS correo_cc,
                    COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
                    COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
                    COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS fecha_cancelacion,
                    COALESCE(os.pendiente_firma, FALSE)                   AS pendiente_firma,
                    os.tecnico_recaba_firma_id                            AS tecnico_recaba_firma_id,
                    COALESCE(os.tecnico_recaba_firma_nombre, '')          AS tecnico_recaba_firma_nombre,
                    COALESCE(os.firma_recabada_por, '')                   AS firma_recabada_por,
                    os.fecha
                FROM ordenes_servicio os
                LEFT JOIN cat_clientes       cl  ON os.id_cliente       = cl.id
                LEFT JOIN cat_tecnicos       tc  ON os.id_tecnico       = tc.id
                LEFT JOIN cat_tipo_servicio  ts  ON os.id_tipo_servicio = ts.id
                LEFT JOIN cliente_sucursales suc ON os.sucursal_id      = suc.id
                LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
                LEFT JOIN LATERAL (
                    SELECT id FROM adjuntos_os WHERE id_os = os.id LIMIT 1
                ) adj ON TRUE
                WHERE 1=1 {where_clause}
            ) sub
            ORDER BY
                sub.fecha DESC,
                sub.id DESC,
                CASE WHEN sub.folio_os ~ '-[0-9]+$'
                     THEN CAST(REGEXP_REPLACE(sub.folio_os, '^.*-([0-9]+)$', '\\1') AS INTEGER)
                     ELSE 0
                END DESC
            LIMIT 500
        """
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params or None)
                rows = list(cur.fetchall())
        except Exception as e:
            import traceback as _tb
            logger.warning("Query principal fallo, aplicando fallback: %s", e)
            _tb.print_exc()
            conn.rollback()
            sql_fb = f"""
                SELECT
                    os.folio_os, os.fecha::text,
                    cl.razon_social,
                    COALESCE(
                        NULLIF(TRIM(os.ubicacion), ''),
                        NULLIF(TRIM(cl.direccion || ', ' || cl.municipio || ', ' || cl.estado_rep), ', , '),
                        NULLIF(TRIM(cl.direccion), ''),
                        NULLIF(TRIM(cl.municipio || ', ' || cl.estado_rep), ', '),
                        cl.razon_social,
                        ''
                    ),
                    tc.nombre_completo,
                    COALESCE(ts.nombre, os.tipo_servicio),
                    os.modalidad, os.estado, os.id,
                    NULL AS id_lote, FALSE AS tiene_adjunto,
                    'SYNCED' AS sync_status, NULL AS rango_lote,
                    COALESCE(os.sync_check_status, 'ASIGNADA') AS sync_check_status,
                    (COALESCE(os.has_pdf, FALSE) OR os.pdf_generado IS TRUE OR os.pdf_b64 IS NOT NULL) AS db_has_pdf,
                    os.pdf_path,
                    os.pdf_url,
                    os.datos_tecnicos_json,
                    COALESCE(os.estatus, os.estado) AS estatus_real,
                    COALESCE(ti.nombre, '') AS tipo_instrumento,
                    COALESCE(os.marca, '') AS marca,
                    COALESCE(os.modelo, '') AS modelo,
                    COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS email_enviado,
                    COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
                    COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
                    COALESCE(os.ns, '') AS ns,
                    COALESCE(os.id_equipo::text, '') AS id_equipo,
                    COALESCE(os.ubicacion, '') AS ubicacion_equipo,
                    COALESCE(os.numero_cca, '') AS numero_cca,
                    COALESCE(os.numero_dve, '') AS numero_dve,
                    CASE
                        WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                          OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%%'
                        THEN COALESCE(os.correo_cc, '')
                        ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
                    END AS correo_cc,
                    COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
                    COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
                    COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS fecha_cancelacion,
                    FALSE AS pendiente_firma,
                    NULL AS tecnico_recaba_firma_id,
                    '' AS tecnico_recaba_firma_nombre,
                    '' AS firma_recabada_por
                FROM ordenes_servicio os
                LEFT JOIN cat_clientes          cl  ON os.id_cliente       = cl.id
                LEFT JOIN cat_tecnicos          tc  ON os.id_tecnico       = tc.id
                LEFT JOIN cat_tipo_servicio     ts  ON os.id_tipo_servicio = ts.id
                LEFT JOIN cat_tipo_instrumento  ti  ON os.id_tipo_instrumento = ti.id
                WHERE 1=1 {where_clause}
                ORDER BY os.fecha DESC, os.id DESC
                LIMIT 500
            """
            with conn.cursor() as cur:
                cur.execute(sql_fb, params or None)
                rows = list(cur.fetchall())
        self.fechas_meta_ready.emit(
            _fetch_fechas_meta_pg(conn, [str(r[0]) for r in rows if r and r[0]])
        )
        self.rows_ready.emit(rows)


# =============================================================================
# Dialog: Editar Actividad (Logística / Admin)
# =============================================================================
class EditarActividadDialog(QDialog):
    """
    Diálogo de edición de actividad logística para una OS.
    Permite modificar: Fecha compromiso, Hora compromiso,
    Técnico asignado y Unidad/Vehículo.
    Solo accesible para roles admin y logística.
    """

    def __init__(self, os_id: int, folio: str, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._os_id  = os_id
        self._folio  = folio
        self._tecnicos: list[tuple[int, str]] = []

        self.setWindowTitle(f"Editar Actividad — {folio}")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 480, 420)
        except Exception:
            self.setMinimumWidth(460)
        self.setModal(True)

        self._build_ui()
        self._load_data()

    # ── UI ────────────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(16)

        title = QLabel(f"Actividad — {self._folio}")
        title.setProperty("role", "sectionTitle")
        lay.addWidget(title)

        # Separador
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setProperty("role", "separator")
        lay.addWidget(sep)

        form = QGridLayout()
        form.setSpacing(10)
        form.setColumnStretch(1, 1)

        # Fecha compromiso
        form.addWidget(QLabel("Fecha compromiso:"), 0, 0)
        self._dte_fecha = QDateEdit()
        self._dte_fecha.setCalendarPopup(True)
        self._dte_fecha.setDate(QDate.currentDate())
        self._dte_fecha.setDisplayFormat("dd / MM / yyyy")
        form.addWidget(self._dte_fecha, 0, 1)

        # Hora compromiso
        form.addWidget(QLabel("Hora compromiso:"), 1, 0)
        self._dte_hora = QTimeEdit()
        self._dte_hora.setDisplayFormat("HH:mm")
        self._dte_hora.setTime(QTime(8, 0))
        form.addWidget(self._dte_hora, 1, 1)

        # Técnico asignado
        form.addWidget(QLabel("Técnico asignado:"), 2, 0)
        self._cmb_tecnico = QComboBox()
        self._cmb_tecnico.setEditable(False)
        form.addWidget(self._cmb_tecnico, 2, 1)

        # Unidad / Vehículo
        form.addWidget(QLabel("Unidad / Vehículo:"), 3, 0)
        self._inp_unidad = QLineEdit()
        self._inp_unidad.setPlaceholderText("Ej: Suburban Blanca — Placa ABC-123")
        form.addWidget(self._inp_unidad, 3, 1)

        # Notas de ruta
        form.addWidget(QLabel("Notas de ruta:"), 4, 0)
        self._inp_notas = QLineEdit()
        self._inp_notas.setPlaceholderText("Instrucciones adicionales para el técnico…")
        form.addWidget(self._inp_notas, 4, 1)

        lay.addLayout(form)

        # Botones
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(36)
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        self._btn_save = QPushButton("Guardar Actividad")
        self._btn_save.setFixedHeight(36)
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self._btn_save)

        lay.addLayout(btn_row)

    # ── Carga de datos actuales ───────────────────────────────────────────────
    def _load_data(self) -> None:
        """Carga los datos actuales de la OS y la lista de técnicos desde BD."""
        if not _HAS_DB or not _db_pool:
            self._cmb_tecnico.addItem("— Sin conexión a BD —")
            return
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            try:
                with conn.cursor() as cur:
                    # Técnicos activos
                    cur.execute(
                        "SELECT id, nombre FROM cat_tecnicos WHERE activo = TRUE ORDER BY nombre"
                    )
                    self._tecnicos = cur.fetchall() or []
                    self._cmb_tecnico.clear()
                    self._cmb_tecnico.addItem("— Selecciona técnico —", None)
                    for tid, tnombre in self._tecnicos:
                        self._cmb_tecnico.addItem(tnombre, tid)

                    # Datos actuales de la OS
                    cur.execute(
                        "SELECT fecha, hora_compromiso, id_tecnico, unidad, notas_ruta "
                        "FROM ordenes_servicio WHERE id = %s",
                        (self._os_id,)
                    )
                    row = cur.fetchone()
                    if row:
                        fecha_os, hora_os, id_tec, unidad_os, notas_os = row
                        if fecha_os:
                            if hasattr(fecha_os, 'year'):
                                self._dte_fecha.setDate(
                                    QDate(fecha_os.year, fecha_os.month, fecha_os.day)
                                )
                        if hora_os:
                            try:
                                if hasattr(hora_os, 'hour'):
                                    self._dte_hora.setTime(QTime(hora_os.hour, hora_os.minute))
                                elif isinstance(hora_os, str):
                                    parts = hora_os.split(":")
                                    self._dte_hora.setTime(QTime(int(parts[0]), int(parts[1])))
                            except Exception:
                                pass
                        if id_tec:
                            for i in range(self._cmb_tecnico.count()):
                                if self._cmb_tecnico.itemData(i) == id_tec:
                                    self._cmb_tecnico.setCurrentIndex(i)
                                    break
                        if unidad_os:
                            self._inp_unidad.setText(str(unidad_os))
                        if notas_os:
                            self._inp_notas.setText(str(notas_os))
            finally:
                _db_pool.release_connection(conn)
        except Exception as exc:
            logger.warning("EditarActividadDialog: error cargando datos OS=%s: %s",
                           self._os_id, exc)

    # ── Guardar ───────────────────────────────────────────────────────────────
    def _on_save(self) -> None:
        """Guarda los campos de actividad logística en ordenes_servicio."""
        fecha = self._dte_fecha.date().toString("yyyy-MM-dd")
        hora  = self._dte_hora.time().toString("HH:mm")
        id_tec = self._cmb_tecnico.currentData()
        unidad = self._inp_unidad.text().strip()
        notas  = self._inp_notas.text().strip()

        if not _HAS_DB or not _db_pool:
            QMessageBox.warning(self, "Sin BD", "No hay conexión a la base de datos.")
            return

        self._btn_save.setEnabled(False)
        self._btn_save.setText("Guardando…")

        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            try:
                with conn.cursor() as cur:
                    # Actualiza sólo los campos de actividad. Se hace un UPDATE parcial
                    # para no afectar ningún otro dato de la OS.
                    cur.execute(
                        """
                        UPDATE ordenes_servicio
                           SET fecha              = %s,
                               hora_compromiso    = %s,
                               id_tecnico         = COALESCE(%s, id_tecnico),
                               unidad             = %s,
                               notas_ruta         = %s,
                               updated_at         = NOW()
                         WHERE id = %s
                        """,
                        (fecha, hora, id_tec, unidad or None, notas or None, self._os_id)
                    )
                conn.commit()
                logger.info("Actividad OS=%s actualizada: fecha=%s hora=%s tec=%s unidad=%s",
                            self._os_id, fecha, hora, id_tec, unidad)
            finally:
                _db_pool.release_connection(conn)
            QMessageBox.information(
                self, "Guardado",
                f"Actividad del folio {self._folio} actualizada correctamente."
            )
            self.accept()
        except Exception as exc:
            logger.error("Error guardando actividad OS=%s: %s", self._os_id, exc)
            QMessageBox.critical(
                self, "Error al guardar",
                f"No se pudo actualizar la actividad:\n{exc}"
            )
        finally:
            self._btn_save.setEnabled(True)
            self._btn_save.setText("Guardar Actividad")


# =============================================================================
# Dashboard Principal
# =============================================================================

class _SearchWorker(QThread):
    rows_ready = pyqtSignal(list)
    fechas_meta_ready = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(
        self,
        search_text: str,
        tec_id_filter: Optional[int],
        parent=None,
        *,
        criterio_fecha: str = "firmado",
    ):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        from services.control_recepcion_service import normalizar_criterio_fecha
        self.search_text = search_text
        self.tec_id_filter = tec_id_filter
        self.criterio_fecha = normalizar_criterio_fecha(criterio_fecha)

    def run(self):
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                params: dict[str, Any] = {
                    "q": self.search_text,
                    "limit": 100,
                    "criterio_fecha": self.criterio_fecha,
                }
                if self.tec_id_filter is not None:
                    params["tecnico_id"] = int(self.tec_id_filter)
                resp = api_client.get("/api/v1/desktop/dashboard", params=params, timeout=(10.0, 35.0))
                if getattr(resp, "status_code", 0) != 200:
                    raise RuntimeError(f"Error buscando en API Render: HTTP {getattr(resp, 'status_code', 0)}")
                data = resp.json() or {}
                self.fechas_meta_ready.emit(dict(data.get("fechas_meta") or {}))
                self.rows_ready.emit([tuple(r) for r in (data.get("rows") or [])])
                return

            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            like_val = f"%{self.search_text}%"
            tec_clause = "AND os.id_tecnico = %s" if self.tec_id_filter is not None else ""
            params_list = [like_val] * 11
            if self.tec_id_filter is not None:
                params_list.append(self.tec_id_filter)

            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT DISTINCT ON (os.folio_os)
                        os.folio_os, os.fecha::text,
                        cl.razon_social,
                        COALESCE(
                            NULLIF(suc.nombre_sucursal, ''),
                            NULLIF(os.ubicacion, ''),
                            ''
                        ),
                        tc.nombre_completo,
                        COALESCE(ts.nombre, os.tipo_servicio),
                        os.modalidad,
                        os.estado,
                        os.id,
                        os.id_lote,
                        EXISTS(SELECT 1 FROM adjuntos_os WHERE id_os = os.id) AS tiene_adjunto,
                        COALESCE(os.sync_status, 'SYNCED') AS sync_status,
                        os.rango_lote,
                        COALESCE(os.sync_check_status, 'ASIGNADA') AS sync_check_status,
                        (COALESCE(os.has_pdf, FALSE) OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL OR os.pdf_generado IS TRUE) AS db_has_pdf,
                        os.pdf_path,
                        os.pdf_url,
                        os.datos_tecnicos_json,
                        COALESCE(os.estatus, os.estado) AS estatus_real,
                        '' AS tipo_instrumento,
                        COALESCE(os.marca, '') AS marca,
                        COALESCE(os.modelo, '') AS modelo,
                        COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS email_enviado,
                        COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
                        COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
                        COALESCE(os.ns, '') AS ns,
                        COALESCE(os.id_equipo::text, '') AS id_equipo,
                        COALESCE(os.ubicacion, '') AS ubicacion_equipo,
                        COALESCE(os.numero_cca, '') AS numero_cca,
                        COALESCE(os.numero_dve, '') AS numero_dve,
                        CASE
                        WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                          OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%%'
                        THEN COALESCE(os.correo_cc, '')
                        ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
                    END AS correo_cc,
                        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
                        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
                        COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion) AS fecha_cancelacion,
                        COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                        os.tecnico_recaba_firma_id,
                        COALESCE(os.tecnico_recaba_firma_nombre, '') AS tecnico_recaba_firma_nombre,
                        COALESCE(os.firma_recabada_por, '') AS firma_recabada_por
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes       cl  ON os.id_cliente       = cl.id
                    LEFT JOIN cat_tecnicos       tc  ON os.id_tecnico       = tc.id
                    LEFT JOIN cat_tipo_servicio  ts  ON os.id_tipo_servicio = ts.id
                    LEFT JOIN cliente_sucursales suc ON os.sucursal_id      = suc.id
                    WHERE (
                        os.folio_os                      ILIKE %s OR
                        cl.razon_social                  ILIKE %s OR
                        suc.nombre_sucursal              ILIKE %s OR
                        COALESCE(tc.nombre_completo, '') ILIKE %s OR
                        COALESCE(os.marca, '')           ILIKE %s OR
                        COALESCE(os.modelo, '')          ILIKE %s OR
                        COALESCE(os.ns, '')              ILIKE %s OR
                        COALESCE(os.id_equipo::text, '') ILIKE %s OR
                        COALESCE(os.numero_cca, '')      ILIKE %s OR
                        COALESCE(os.numero_dve, '')      ILIKE %s OR
                        EXISTS (
                            SELECT 1 FROM control_recepcion cr
                            WHERE (cr.grupo_key = os.folio_os
                               OR (COALESCE(TRIM(os.id_lote), '') <> '' AND cr.grupo_key = os.id_lote))
                              AND COALESCE(cr.factura_estatus, '') ILIKE %s
                        )
                    )
                    {tec_clause}
                    ORDER BY os.folio_os DESC
                    LIMIT 100
                    """,
                    params_list,
                )
                rows = cur.fetchall()
            meta_pg = _fetch_fechas_meta_pg(conn, [str(r[0]) for r in rows if r and r[0]])
            conn.commit()
            _db_pool.release_connection(conn)
            self.fechas_meta_ready.emit(meta_pg)
            self.rows_ready.emit(rows)
        except Exception as exc:
            self.error.emit(str(exc))



def _sanear_nombre_cliente(cliente: str) -> str:
    """Función de sanitización de nombres de clientes para archivos y envíos seguros."""
    if not cliente:
        return "Empresa"
    import re
    # Eliminar sufijos corporativos
    c = re.sub(r'(?i)\s+(S\.?\s*A\.?(\s*DE\s*C\.?V\.?)?|S\.?\s*DE\s*R\.?L\.?(\s*DE\s*C\.?V\.?)?|S\.?C\.?|INC\.?)$', '', str(cliente).strip())
    c = re.sub(r'[\\/*?:"<>|]', '', c)
    c = c.replace("'", "").replace('"', '').replace('.', '')
    c = re.sub(r'\s+', ' ', c).strip(' -')
    return c or "Empresa"


class DashboardWidget(QWidget):

    """
    Dashboard principal -- Resumen Operativo de Servicios.
    Diseno macOS Pro con KPI Cards, barra de filtros unificada y tabla de 10 columnas.
    Soporta modo Offline-First (SQLite <-> PostgreSQL).
    """

    # Senales publicas
    os_selected             = pyqtSignal(int)
    os_pdf_requested        = pyqtSignal(int)
    lp_selected             = pyqtSignal(int)
    goto_escaneos             = pyqtSignal(str)
    solicitar_nuevo_formato   = pyqtSignal(str)
    solicitar_informe_ajuste     = pyqtSignal(str)
    navegar_a                    = pyqtSignal(str)
    descarga_registrada          = pyqtSignal(dict)
    alertas_envio_refrescar      = pyqtSignal()
    solicitar_centro_alertas_envio = pyqtSignal()

    # ── Estilos de botones de acción — heredados del QSS global Apple Light / Dark ──
    _BTN_PDF_STYLE = ""
    _BTN_CAPTURAR_STYLE = (
        "QPushButton{background:#18181B;color:#FFFFFF;border:1px solid #18181B;border-radius:6px;"
        "font-size:8.5pt;font-weight:700;padding:0 10px;min-height:26px;}"
        "QPushButton:hover{background:#27272A;border-color:#27272A;}"
    )
    _BTN_PDF_FINAL_STYLE = (
        "QPushButton{background:#FFFFFF;color:#111827;border:1px solid #D1D5DB;border-radius:6px;"
        "font-size:8.5pt;font-weight:700;padding:0 10px;min-height:26px;}"
        "QPushButton:hover{background:#F1F5F9;border-color:#94A3B8;}"
    )
    _BTN_DESCARGAR_STYLE = ""

    # -- Indices de columna de la QTableWidget (0-based) ----------------------
    # Col 0: Folio
    # Col 1: Fecha

    # Col 2: Cliente
    # Col 3: Sucursal / Planta
    # Col 4: Tecnico Asignado
    # Col 0: Checkbox  Col 1: Folio  Col 2: Fecha  Col 3: Cliente
    # Col 4: Sucursal  Col 5: Técnico  Col 6: Tipo Servicio
    # Col 7: Modalidad  Col 8: Estatus  Col 9: Sync
    # ACCIONES → sub-fila span completo (sin columna dedicada)
    _COL_CHK      = 0   # checkbox de selección múltiple
    _COL_SEL      = _COL_CHK  # alias defensivo retrocompatible
    _COL_FOLIO    = 1
    _COL_FECHA    = 2
    _COL_CLIENTE  = 3
    _COL_SUCURSAL = 4
    _COL_TECNICO  = 5
    _COL_SERVICIO = 6
    _COL_MODAL    = 7
    _COL_ESTADO   = 8
    _COL_SYNC     = 9
    _COL_DESCARGA = 10  # píldora ✓ Descargado / Sin descargar
    _COL_ACCIONES = 11  # columna dedicada de acciones limpias (2 botones + menú ⋯)
    _W_SYNC       = 96
    _W_DESCARGA   = 114
    _W_ACCIONES   = 228   # ancho compacto: 2 acciones primarias + botón ⋯ dejando máximo respiro a la tabla
    _ITEM_PAD_H   = 10    # padding horizontal limpio de celda

    _sig_lote_email_result = pyqtSignal(bool, str, str, str, object, object)
    _sig_os_email_result   = pyqtSignal(bool, str, str, str, object)

    def __init__(self, title: str = "Dashboard", rbac_filter: Optional[str] = None, parent=None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._title        = title
        self._rbac_filter  = rbac_filter
        self._sig_lote_email_result.connect(self._on_lote_email_finished)
        self._sig_os_email_result.connect(self._on_os_email_finished)
        self._sync_worker: Optional[_SyncWorker]       = None
        self._loader:      Optional[_DashboardLoader]   = None
        self._load_seq:    int                          = 0
        self._search_seq:  int                          = 0
        self._pending_force_reload: bool                = False
        self._all_loaded_rows: list = []
        self._fechas_meta: dict[str, dict[str, Any]] = {}
        self._date_preset  = "mes"
        self._criterio_fecha: str = "firmado"
        self._active_kpi_filter: str = "all"
        self._modo_entrenamiento: bool = False
        self._ent_count: int = 0
        self._filters_loaded = False

        # ── Caché SWR en memoria para navegación instantánea (0 ms) entre pestañas ──
        from services.ui_perf import SwrCache
        self._swr = SwrCache(ttl_seconds=20.0)
        self._data_cache: dict = {}
        self._cache_valid: bool = False
        self._sync_in_progress_api: bool = False
        self._last_conn_online: Optional[bool] = None
        self._last_conn_label: str = ""
        self._last_alertas_banner_payload: Optional[dict] = None

        self._build_ui()
        # Primera carga: incluir filtros (load_filters=True)
        self._init_load_timer = QTimer(self)
        self._init_load_timer.setSingleShot(True)
        self._init_load_timer.setInterval(50)
        self._init_load_timer.timeout.connect(lambda: self._async_refresh(load_filters=True))
        self._init_load_timer.start()

        # Auto-sync silencioso en background
        self._auto_sync_timer = QTimer(self)
        self._auto_sync_timer.setInterval(_SYNC_INTERVAL_MS)
        self._auto_sync_timer.timeout.connect(self._auto_sync)
        self._auto_sync_timer.start()

    # =========================================================================
    # Construccion de la interfaz
    # =========================================================================

    def _build_ui(self) -> None:
        self.setProperty("canvas", True)

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # Barra de progreso lineal sutil (3px) en la parte superior para cargas asíncronas
        self._loading_bar = _LinearProgressBar(self) if _LinearProgressBar else None
        if self._loading_bar is not None:
            root_lay.addWidget(self._loading_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        inner = QWidget()
        inner.setProperty("canvas", True)
        scroll.setWidget(inner)

        self._inner_lay = QVBoxLayout(inner)
        self._inner_lay.setContentsMargins(18, 16, 18, 20)
        self._inner_lay.setSpacing(12)
        self._responsive_profile = "standard"

        # 1. Header de bienvenida
        self._inner_lay.addWidget(self._build_header())

        # 1b. Control segmentado discreto para Admin: Operación | Entrenamiento (N) + Limpiar pruebas
        self._ent_bar = self._build_entrenamiento_bar()
        if self._ent_bar is not None:
            self._inner_lay.addWidget(self._ent_bar)

        # 2. KPI Cards (4 tarjetas interactivas con filtro rápido al clic)
        kpi_row = QHBoxLayout()
        self._kpi_row_lay = kpi_row
        kpi_row.setSpacing(12)
        self._card_total    = KPICard("Total Periodo",    "--", subtitle="del periodo seleccionado", value_color="#111827", accent_color="#18181B", filter_key="all", icon_key="layers")
        self._card_proceso  = KPICard("En Proceso",       "--", subtitle="activos actualmente",      value_color="#111827", accent_color="#D97706", filter_key="proceso",  dot_color="#D97706", icon_key="clock")
        self._card_cerrados = KPICard("Cerrados",         "--", subtitle="finalizados",              value_color="#111827", accent_color="#16A34A", filter_key="cerrado",  dot_color="#16A34A", icon_key="check")
        self._card_fisicos  = KPICard("Formatos Físicos", "--", subtitle="pendientes de escanear",   value_color="#111827", accent_color="#64748B", filter_key="fisico",   dot_color="#64748B", icon_key="scan")
        self._kpi_cards = {
            "all": self._card_total,
            "proceso": self._card_proceso,
            "cerrado": self._card_cerrados,
            "fisico": self._card_fisicos,
        }
        for card in self._kpi_cards.values():
            card.clicked.connect(self._on_kpi_card_clicked)
            kpi_row.addWidget(card)
        self._inner_lay.addLayout(kpi_row)

        # 2b. Banner compacto exclusivo ADMIN: OS concluidas sin enviar al cliente
        self._inner_lay.addWidget(self._build_admin_alertas_banner())

        # 3. Barra de filtros unificada
        self._inner_lay.addWidget(self._build_filter_bar())

        # Barra de conexión duplicada eliminada: el estado vive en la TopBar;
        # el contador local pendiente solo aparece en cabecera de tabla si aplica.
        self._pending_count_timer = QTimer(self)
        self._pending_count_timer.setSingleShot(True)
        self._pending_count_timer.setInterval(150)
        self._pending_count_timer.timeout.connect(self._refresh_pending_count)
        self._pending_count_timer.start()

        # 4b. Banner inline de error real de API Render / red (sin popups engañosos)
        self._dash_err_banner = QFrame()
        self._dash_err_banner.setObjectName("dash_error_banner")
        self._dash_err_banner.setProperty("pesa_skip_qss_adapt", True)
        self._dash_err_banner.setStyleSheet(
            "QFrame#dash_error_banner { background: rgba(200, 16, 46, 0.10);"
            " border: 1px solid #C8102E; border-radius: 8px; }"
        )
        deb_lay = QHBoxLayout(self._dash_err_banner)
        deb_lay.setContentsMargins(14, 8, 14, 8)
        deb_lay.setSpacing(10)
        self._lbl_dash_err = QLabel("")
        self._lbl_dash_err.setWordWrap(True)
        self._lbl_dash_err.setStyleSheet("color: #C8102E; font-size: 12px; font-weight: 600; background: transparent; border: none;")
        self._btn_dash_retry = QPushButton("Reintentar")
        self._btn_dash_retry.setProperty("pesa_skip_qss_adapt", True)
        self._btn_dash_retry.setFixedHeight(28)
        self._btn_dash_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_dash_retry.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 600; }"
            "QPushButton:hover { background: #A60D26; }"
        )
        self._btn_dash_retry.clicked.connect(self._on_refresh_clicked)
        deb_lay.addWidget(self._lbl_dash_err, 1)
        deb_lay.addWidget(self._btn_dash_retry)
        self._dash_err_banner.setVisible(False)
        self._inner_lay.addWidget(self._dash_err_banner)

        # 5. Tabla principal
        self._inner_lay.addWidget(self._build_table_panel(), stretch=1)

        root_lay.addWidget(scroll)

    def _on_kpi_card_clicked(self, filter_key: str) -> None:
        """Aplica o desactiva un filtro rápido al hacer clic en cualquier tarjeta KPI."""
        if filter_key == "all" or filter_key == self._active_kpi_filter:
            self._active_kpi_filter = "all"
        else:
            self._active_kpi_filter = filter_key

        for k, card in getattr(self, "_kpi_cards", {}).items():
            card.set_active(k == self._active_kpi_filter and self._active_kpi_filter != "all")

        # Aplicar sobre filas ya cargadas sin bloquear red
        self._apply_active_filters_to_loaded_rows()

    def _apply_active_filters_to_loaded_rows(self) -> None:
        """Aplica filtros locales (KPI rápido, modalidad, servicio y búsqueda) sobre _all_loaded_rows."""
        rows = list(self._all_loaded_rows or [])
        kpi_f = getattr(self, "_active_kpi_filter", "all")

        if kpi_f == "proceso":
            rows = [r for r in rows if not self._is_estado_cerrado(str(r[7] or ""))]
        elif kpi_f == "cerrado":
            rows = [r for r in rows if self._is_estado_cerrado(str(r[7] or ""))]
        elif kpi_f == "fisico":
            rows = [
                r for r in rows
                if "fisic" in str(r[6] if len(r) > 6 else "").lower()
                or "físic" in str(r[6] if len(r) > 6 else "").lower()
            ]

        if hasattr(self, "_combo_modal_bar"):
            filtro_mod = self._combo_modal_bar.currentText().strip()
            if filtro_mod and filtro_mod != "Todas las Modalidades":
                filtered_rows = []
                for row in rows:
                    modalidad_raw = str(row[6]).lower() if len(row) > 6 else ""
                    if filtro_mod == "Solo Digitales" and "digital" not in modalidad_raw:
                        continue
                    elif filtro_mod == "Solo Físicos" and ("fisic" not in modalidad_raw and "físic" not in modalidad_raw):
                        continue
                    filtered_rows.append(row)
                rows = filtered_rows

        if hasattr(self, "_combo_tipo_servicio_bar"):
            filtro_ts = str(self._combo_tipo_servicio_bar.currentData() or "").strip().upper()
            if filtro_ts:
                filtered_ts = []
                for row in rows:
                    f_str = str(row[0] or "").strip().upper()
                    f_no_ent = f_str[4:] if f_str.startswith("ENT-") else f_str
                    s_str = str(row[5] or "").strip().upper() if len(row) > 5 else ""
                    if filtro_ts == "OSOI" and not (f_no_ent.startswith("OSOI-") or "OSOI" in s_str or "INDICADOR" in s_str):
                        continue
                    elif filtro_ts == "OSOCS" and not (f_no_ent.startswith("OSOCS-") or "OSOCS" in s_str or ("CAJA" in s_str and "SUMADORA" in s_str)):
                        continue
                    elif filtro_ts == "OSOCC" and not (f_no_ent.startswith("OSOCC-") or "OSOCC" in s_str or "OBSERVACIONES CELDA" in s_str):
                        continue
                    elif filtro_ts == "OSOB" and (f_no_ent.startswith(("OSOCC-", "OSOI-", "OSOCS-")) or not (f_no_ent.startswith("OSOB-") or "OSOB" in s_str or "OBSERVACION" in s_str)):
                        continue
                    elif filtro_ts == "RMA" and not (f_no_ent.startswith("RMA-") or "REFACCION" in s_str or "REMISI" in s_str):
                        continue
                    elif filtro_ts == "RE" and not (f_no_ent.startswith("RE-") or "REVISI" in s_str):
                        continue
                    elif filtro_ts == "LV" and not (f_no_ent.startswith("LV-") or f_no_ent.startswith("LP-") or "LEVANTAMIENTO" in s_str):
                        continue
                    elif filtro_ts == "OS" and not f_no_ent.startswith("OS-"):
                        continue
                    filtered_ts.append(row)
                rows = filtered_ts

        self._data_cache['rows'] = rows
        self._cache_valid = True
        self._swr.mark_fresh()
        self._current_page = 1
        self._fill_table_rows(rows)

    # -------------------------------------------------------------------------
    # Header de bienvenida
    # -------------------------------------------------------------------------
    def _build_header(self) -> QWidget:
        """Header con titulo del modulo y botones de accion principales."""
        w = QWidget()
        w.setObjectName("dash_header_bar")
        w.setStyleSheet("QWidget#dash_header_bar { background: transparent; }")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Columna izquierda: titulo
        col = QVBoxLayout()
        col.setSpacing(2)

        lbl_title = QLabel("Resumen Operativo de Servicios")
        lbl_title.setProperty("role", "pageTitle")
        lbl_title.setMinimumWidth(0)
        self._lbl_dash_title = lbl_title
        col.addWidget(lbl_title)

        sub_text = "Órdenes de Servicio, Remisiones, Revisiones y Levantamientos"
        if self._rbac_filter == "calibrador":
            sub_text = "OS con componente de Calibración asignadas o completadas."
        elif self._rbac_filter == "inspector":
            sub_text = "OS con componente de Inspección asignadas o completadas."
        lbl_sub = QLabel(sub_text)
        lbl_sub.setMinimumWidth(0)
        lbl_sub.setStyleSheet(
            "font-size: 13px; color: #86868B; background: transparent;"
        )
        self._lbl_dash_sub = lbl_sub
        col.addWidget(lbl_sub)

        lay.addLayout(col, stretch=1)

        # Botones de accion en la cabecera
        role = ""
        if _HAS_SESSION and session and session.is_authenticated:
            role = getattr(session, "role", "")

        btn_refresh_header = QPushButton("Actualizar")
        btn_refresh_header.setObjectName("btn_refresh_header")
        btn_refresh_header.setFixedHeight(34)
        btn_refresh_header.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh_header.setProperty("variant", "secondary")
        btn_refresh_header.clicked.connect(self._on_refresh_clicked)
        self._btn_refresh_header = btn_refresh_header
        lay.addWidget(btn_refresh_header)

        btn_sync_header = QPushButton("Sincronizar todo")
        btn_sync_header.setObjectName("btn_sync_header")
        self._btn_sync = btn_sync_header
        self.btn_sincronizar = btn_sync_header
        self.btn_sync = btn_sync_header
        btn_sync_header.setFixedHeight(34)
        btn_sync_header.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_sync_header.setProperty("variant", "secondary")
        btn_sync_header.clicked.connect(self._on_sync_clicked)
        lay.addWidget(btn_sync_header)

        # Boton primario [+ Nuevo Documento] con menu desplegable
        if role in ("admin", "logistica", ""):
            self.btn_nueva_os = QPushButton("+ Nuevo Documento")
            self.btn_nueva_os.setObjectName("btn_nueva_os")
            self.btn_nueva_os.setFixedHeight(34)
            self.btn_nueva_os.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_nueva_os.setProperty("variant", "primary")
            self.btn_nueva_os.setStyleSheet(
                "QPushButton#btn_nueva_os {"
                " background-color: #C8102E; color: #FFFFFF; border: 1px solid #C8102E;"
                " border-radius: 8px; padding: 0 13px; font-weight: 700; font-size: 12.5px;"
                "}"
                "QPushButton#btn_nueva_os:hover { background-color: #A60D26; border-color: #A60D26; }"
                "QPushButton#btn_nueva_os:pressed { background-color: #880B20; border-color: #880B20; }"
                "QPushButton#btn_nueva_os::menu-indicator { image: none; width: 0px; }"
            )
            menu = QMenu(self)
            act_os    = menu.addAction("Orden de Servicio (OS)")
            act_rma   = menu.addAction("Remisión (RMA)")
            act_re    = menu.addAction("Revisión (RE)")
            act_osob  = menu.addAction("Observaciones — Básculas (OSOB)")
            act_osocc = menu.addAction("Observaciones — Celda(s) (OSOCC)")
            act_osoi  = menu.addAction("Observaciones — Indicador(es) (OSOI)")
            act_osocs = menu.addAction("Observaciones — Caja Sumadora(s) (OSOCS)")
            menu.addSeparator()
            act_lp    = menu.addAction("Levantamiento de Planta (LP)")
            act_os.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("OS"))
            act_rma.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("RMA"))
            act_re.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("RE"))
            act_osob.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("OSOB"))
            act_osocc.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("OSOCC"))
            act_osoi.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("OSOI"))
            act_osocs.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("OSOCS"))
            act_lp.triggered.connect(lambda: self.solicitar_nuevo_formato.emit("LP"))
            self.btn_nueva_os.setMenu(menu)
            lay.addWidget(self.btn_nueva_os)

        return w

    def _usuario_es_admin_dash(self) -> bool:
        try:
            from auth.session_context import es_admin, session
            if session and session.is_authenticated:
                return bool(session.has_role("admin") or es_admin(session))
            return False
        except Exception:
            return False

    def _build_admin_alertas_banner(self) -> QFrame:
        """Banner compacto Apple/Linear (solo visible para ADMIN cuando hay pendientes ≥30 min)."""
        banner = QFrame()
        banner.setObjectName("admin_alertas_banner")
        banner.setProperty("pesa_skip_qss_adapt", True)
        banner.setVisible(False)

        lay = QHBoxLayout(banner)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(10)

        self._alertas_banner_dot = QLabel("")
        self._alertas_banner_dot.setProperty("pesa_skip_qss_adapt", True)
        self._alertas_banner_dot.setFixedSize(8, 8)
        lay.addWidget(self._alertas_banner_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self._lbl_alertas_banner = QLabel("")
        self._lbl_alertas_banner.setProperty("pesa_skip_qss_adapt", True)
        self._lbl_alertas_banner.setWordWrap(False)
        lay.addWidget(self._lbl_alertas_banner, 1, Qt.AlignmentFlag.AlignVCenter)

        self._btn_alertas_banner = QPushButton("Ver pendientes")
        self._btn_alertas_banner.setProperty("pesa_skip_qss_adapt", True)
        self._btn_alertas_banner.setFixedHeight(28)
        self._btn_alertas_banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_alertas_banner.clicked.connect(self._abrir_centro_alertas_envio)
        lay.addWidget(self._btn_alertas_banner, 0, Qt.AlignmentFlag.AlignVCenter)

        self._admin_alertas_banner = banner
        return banner

    def _abrir_centro_alertas_envio(self) -> None:
        if not self._usuario_es_admin_dash():
            return
        self.solicitar_centro_alertas_envio.emit()

    def actualizar_banner_alertas_envio(self, payload: Optional[dict]) -> None:
        """Actualiza y estiliza el banner compacto de OS concluidas sin enviar (solo ADMIN)."""
        self._last_alertas_banner_payload = dict(payload or {})
        banner = getattr(self, "_admin_alertas_banner", None)
        if banner is None:
            return
        if not self._usuario_es_admin_dash():
            banner.setVisible(False)
            return

        resumen = self._last_alertas_banner_payload.get("resumen") or {}
        items = list(self._last_alertas_banner_payload.get("items") or [])
        total_grupos = int(resumen.get("total_pendientes_grupos") or len(items))
        total_os = int(resumen.get("total_os_sin_enviar") or 0)
        criticas = int(resumen.get("criticas_24h") or 0)

        if total_grupos <= 0:
            banner.setVisible(False)
            return

        is_dark = False
        try:
            from ui.theme import theme_manager as _tm_d
            is_dark = bool(getattr(_tm_d, "is_dark", False))
        except Exception:
            pass

        if criticas > 0:
            if is_dark:
                bg, brd, fg, dot = "#2D1418", "#7F1D1D", "#FCA5A5", "#F87171"
            else:
                bg, brd, fg, dot = "#FEF2F2", "#FECACA", "#991B1B", "#C8102E"
            btn_css = (
                "QPushButton { background-color: #C8102E; color: #FFFFFF; border: none;"
                " border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }"
                "QPushButton:hover { background-color: #A60D26; }"
            )
            txt = (
                f"Pendientes de envío al cliente: {total_grupos} grupo(s) / {total_os} OS"
                f" · {criticas} crítica(s) con ≥24 h de atraso."
            )
        else:
            if is_dark:
                bg, brd, fg, dot = "#2D2411", "#78350F", "#FDE68A", "#FBBF24"
                btn_css = (
                    "QPushButton { background-color: #3B2F13; color: #FDE68A; border: 1px solid #F59E0B;"
                    " border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }"
                    "QPushButton:hover { background-color: #4A3A18; }"
                )
            else:
                bg, brd, fg, dot = "#FFFBEB", "#FDE68A", "#92400E", "#D97706"
                btn_css = (
                    "QPushButton { background-color: #FFFFFF; color: #92400E; border: 1px solid #F59E0B;"
                    " border-radius: 6px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }"
                    "QPushButton:hover { background-color: #FEF3C7; }"
                )
            txt = (
                f"Pendientes de envío al cliente: {total_grupos} grupo(s) / {total_os} OS"
                " concluidas hace ≥30 min."
            )

        banner.setStyleSheet(
            f"QFrame#admin_alertas_banner {{ background-color: {bg}; border: 1px solid {brd}; border-radius: 10px; }}"
        )
        self._alertas_banner_dot.setStyleSheet(
            f"background-color: {dot}; border-radius: 4px; border: none;"
        )
        self._lbl_alertas_banner.setText(txt)
        self._lbl_alertas_banner.setStyleSheet(
            f"color: {fg}; font-size: 12.5px; font-weight: 600; background: transparent; border: none;"
        )
        self._btn_alertas_banner.setStyleSheet(btn_css)
        banner.setVisible(True)

    def _build_entrenamiento_bar(self) -> Optional[QFrame]:
        """Control segmentado discreto exclusivo para Admin: Operación | Entrenamiento (N)."""
        if not self._usuario_es_admin_dash():
            return None
        bar = QFrame()
        bar.setObjectName("dash_entrenamiento_bar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self._btn_seg_operacion = QPushButton("Operación")
        self._btn_seg_operacion.setProperty("pesa_skip_qss_adapt", True)
        self._btn_seg_operacion.setCheckable(True)
        self._btn_seg_operacion.setChecked(True)
        self._btn_seg_operacion.setFixedHeight(32)
        self._btn_seg_operacion.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seg_operacion.clicked.connect(lambda: self._set_vista_entrenamiento(False))
        lay.addWidget(self._btn_seg_operacion)

        self._btn_seg_entrenamiento = QPushButton("Entrenamiento (0)")
        self._btn_seg_entrenamiento.setProperty("pesa_skip_qss_adapt", True)
        self._btn_seg_entrenamiento.setCheckable(True)
        self._btn_seg_entrenamiento.setChecked(False)
        self._btn_seg_entrenamiento.setFixedHeight(32)
        self._btn_seg_entrenamiento.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seg_entrenamiento.clicked.connect(lambda: self._set_vista_entrenamiento(True))
        lay.addWidget(self._btn_seg_entrenamiento)

        lay.addStretch()

        self._btn_limpiar_pruebas = QPushButton("Limpiar pruebas")
        self._btn_limpiar_pruebas.setObjectName("btn_limpiar_pruebas")
        self._btn_limpiar_pruebas.setProperty("variant", "secondary")
        self._btn_limpiar_pruebas.setFixedHeight(32)
        self._btn_limpiar_pruebas.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_limpiar_pruebas.setVisible(False)
        self._btn_limpiar_pruebas.clicked.connect(self._on_limpiar_pruebas_clicked)
        lay.addWidget(self._btn_limpiar_pruebas)

        self._style_entrenamiento_seg()
        try:
            import weakref as _wr_t
            from ui.theme import theme_manager as _tm_d
            _wself = _wr_t.ref(self)

            def _on_tm_changed(_d: bool = False) -> None:
                obj = _wself()
                if obj is not None:
                    obj._style_entrenamiento_seg()

            self._tm_seg_cb = _on_tm_changed
            _tm_d.subscribe(_on_tm_changed)
        except Exception:
            pass
        return bar

    def apply_theme(self, _is_dark: bool = False) -> None:
        self._style_entrenamiento_seg()
        self._refrescar_badges_descarga_en_tabla()
        if isinstance(getattr(self, "_last_alertas_banner_payload", None), dict):
            self.actualizar_banner_alertas_envio(self._last_alertas_banner_payload)

    def _style_entrenamiento_seg(self) -> None:
        if not hasattr(self, "_btn_seg_operacion"):
            return
        is_dark = False
        try:
            from ui.theme import theme_manager as _tm_d
            is_dark = bool(getattr(_tm_d, "is_dark", False))
        except Exception:
            pass

        if is_dark:
            act_bg, act_fg, act_brd, act_hov = "#F5F5F7", "#1D1D1F", "#F5F5F7", "#FFFFFF"
            ina_bg, ina_fg, ina_brd, ina_hov = "#2C2C2E", "#F5F5F7", "#48484A", "#3A3A3C"
        else:
            act_bg, act_fg, act_brd, act_hov = "#1D1D1F", "#FFFFFF", "#1D1D1F", "#2C2C2E"
            ina_bg, ina_fg, ina_brd, ina_hov = "#FFFFFF", "#1D1D1F", "#D2D2D7", "#F2F2F7"

        for btn, active in (
            (self._btn_seg_operacion, not self._modo_entrenamiento),
            (self._btn_seg_entrenamiento, self._modo_entrenamiento),
        ):
            btn.setProperty("pesa_skip_qss_adapt", True)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {act_bg}; color: {act_fg};"
                    f" border: 1px solid {act_brd}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 600; padding: 0 14px; }}"
                    f"QPushButton:hover {{ background-color: {act_hov}; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {ina_bg}; color: {ina_fg};"
                    f" border: 1px solid {ina_brd}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 500; padding: 0 14px; }}"
                    f"QPushButton:hover {{ background-color: {ina_hov}; }}"
                )

    def _set_vista_entrenamiento(self, activo: bool) -> None:
        self._modo_entrenamiento = bool(activo)
        if hasattr(self, "_btn_seg_operacion"):
            self._btn_seg_operacion.setChecked(not self._modo_entrenamiento)
        if hasattr(self, "_btn_seg_entrenamiento"):
            self._btn_seg_entrenamiento.setChecked(self._modo_entrenamiento)
        if hasattr(self, "_btn_limpiar_pruebas"):
            self._btn_limpiar_pruebas.setVisible(self._modo_entrenamiento)
        self._style_entrenamiento_seg()
        self._cache_valid = False
        self._data_cache.clear()
        self._async_refresh(load_filters=False, force=True)

    @pyqtSlot(int)
    def _on_ent_count_ready(self, count: int) -> None:
        self._ent_count = int(count or 0)
        if hasattr(self, "_btn_seg_entrenamiento"):
            self._btn_seg_entrenamiento.setText(f"Entrenamiento ({self._ent_count})")

    def _on_limpiar_pruebas_clicked(self) -> None:
        if not self._usuario_es_admin_dash():
            return
        resp = QMessageBox.question(
            self,
            "Limpiar órdenes de entrenamiento",
            f"¿Eliminar permanentemente las {self._ent_count} orden(es) de Modo Entrenamiento (folios ENT-)?\n\n"
            "Las órdenes reales de producción NO se verán afectadas.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        eliminadas = 0
        try:
            # 1) Intentar vía API REST DELETE /api/admin/entrenamiento/limpiar si hay token
            api_ok = False
            try:
                from services.http_client import http_client
                if http_client and hasattr(http_client, "delete"):
                    r = http_client.delete("/api/admin/entrenamiento/limpiar", timeout=20)
                    if r is not None and getattr(r, "status_code", 0) in (200, 204):
                        data = r.json() if getattr(r, "content", None) else {}
                        eliminadas = int(data.get("eliminadas", 0))
                        api_ok = True
            except Exception:
                api_ok = False

            # 2) Respaldo directo seguro sobre PostgreSQL (estrictamente WHERE es_entrenamiento = TRUE)
            if not api_ok and _DEPS_OK and _db_pool is not None:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT id, folio_os, id_lote FROM ordenes_servicio WHERE COALESCE(es_entrenamiento, FALSE) = TRUE"
                        )
                        ent_rows = cur.fetchall()
                        ids_e = [int(r[0]) for r in ent_rows if r[0] is not None]
                        folios_e = [str(r[1]).strip() for r in ent_rows if r[1]]
                        lotes_e = list({str(r[2]).strip() for r in ent_rows if r[2]})
                        if ids_e:
                            for child_q in (
                                "DELETE FROM det_repetibilidad WHERE id_os = ANY(%s)",
                                "DELETE FROM det_excentricidad WHERE id_os = ANY(%s)",
                                "DELETE FROM det_exactitud WHERE id_os = ANY(%s)",
                                "DELETE FROM adjuntos_os WHERE id_os = ANY(%s)",
                            ):
                                try:
                                    cur.execute(child_q, (ids_e,))
                                except Exception:
                                    pass
                        keys_e = [k for k in (folios_e + lotes_e) if k.upper().startswith("ENT-")]
                        if keys_e:
                            try:
                                cur.execute("DELETE FROM control_recepcion WHERE grupo_key = ANY(%s)", (keys_e,))
                            except Exception:
                                pass
                        cur.execute("DELETE FROM ordenes_servicio WHERE es_entrenamiento = TRUE")
                        eliminadas = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(ids_e)
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)

            # 3) Limpiar también copias en SQLite local si existe
            if _HAS_SYNC and _sync_manager is not None:
                try:
                    with _sync_manager._get_local_conn() as sconn:
                        sconn.execute("DELETE FROM ordenes_servicio WHERE COALESCE(es_entrenamiento, 0) = 1 OR UPPER(folio_os) LIKE 'ENT-%'")
                        sconn.commit()
                except Exception:
                    pass

            QMessageBox.information(
                self,
                "Pruebas limpiadas",
                f"Se eliminaron {eliminadas} orden(es) de Modo Entrenamiento. La operación real permanece intacta.",
            )
            self._cache_valid = False
            self._data_cache.clear()
            self._async_refresh(load_filters=False, force=True)
        except Exception as exc:
            QMessageBox.warning(self, "Error", f"No se pudieron limpiar las pruebas:\n{exc}")

    # -------------------------------------------------------------------------
    # Barra de filtros unificada (Segmented Toolbar)
    # -------------------------------------------------------------------------
    def _build_filter_bar(self) -> QFrame:
        """Barra de filtros ejecutiva sin recuadro pesado: periodo, tecnico, estado, buscador."""
        bar = QFrame()
        bar.setObjectName("filter_bar")
        bar.setStyleSheet("QFrame#filter_bar { background: transparent; border: none; }")

        outer_lay = QVBoxLayout(bar)
        self._filter_bar_lay = outer_lay
        outer_lay.setContentsMargins(2, 4, 2, 4)
        outer_lay.setSpacing(8)
        self._filter_bar_frame = bar

        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(10)

        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(8)

        # -- Segmented Control de periodos (Píldoras Apple) ------------
        seg = QFrame()
        seg.setObjectName("segmented_control")
        seg.setProperty("segmented", True)
        seg_lay = QHBoxLayout(seg)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(3)

        self._btn_grp_preset = QButtonGroup(self)
        self._btn_grp_preset.setExclusive(True)

        _presets = [("Hoy", "hoy"), ("Esta Semana", "semana"),
                    ("Este Mes", "mes"), ("Todo", "todo")]

        self._dash_seg_btns = []
        for lbl_txt, key in _presets:
            b = QPushButton(lbl_txt)
            b.setObjectName("seg_btn")
            b.setProperty("segmentBtn", True)
            b.setCheckable(True)
            b.setFixedHeight(28)
            if key == "mes":
                b.setChecked(True)
            b.clicked.connect(lambda _, k=key: self._on_preset_clicked(k))
            self._btn_grp_preset.addButton(b)
            seg_lay.addWidget(b)
            self._dash_seg_btns.append(b)

        row1.addWidget(seg)

        self._combo_criterio_fecha = QComboBox()
        self._combo_criterio_fecha.setObjectName("cmb_criterio_fecha_dash")
        self._combo_criterio_fecha.setFixedHeight(34)
        self._combo_criterio_fecha.setMinimumWidth(212)
        self._combo_criterio_fecha.addItem("Filtrar por: Conclusión / Firma", "firmado")
        self._combo_criterio_fecha.addItem("Filtrar por: Fecha de Servicio", "servicio")
        self._combo_criterio_fecha.addItem("Filtrar por: Creación", "creacion")
        self._combo_criterio_fecha.setToolTip(
            "Define si el periodo filtra por Fecha de Conclusión / Firma, Fecha de Servicio o Fecha de Creación"
        )
        self._combo_criterio_fecha.currentIndexChanged.connect(lambda _: self._on_criterio_fecha_changed())
        row1.addWidget(self._combo_criterio_fecha)

        # -- Fechas personalizadas (ocultas por defecto) ----------------------
        self._widget_custom_dates = QWidget()
        self._widget_custom_dates.setObjectName("dash_custom_dates")
        self._widget_custom_dates.setStyleSheet("QWidget#dash_custom_dates { background: transparent; border: none; }")
        cd = QHBoxLayout(self._widget_custom_dates)
        cd.setContentsMargins(0, 0, 0, 0)
        cd.setSpacing(4)

        self._dte_desde = QDateEdit()
        self._dte_desde.setCalendarPopup(True)
        self._dte_desde.setDate(QDate.currentDate().addDays(-30))
        self._dte_desde.setDisplayFormat("dd/MM/yy")
        self._dte_desde.setFixedHeight(34)
        self._dte_desde.dateChanged.connect(lambda _: self._on_filter_changed())

        self._dte_hasta = QDateEdit()
        self._dte_hasta.setCalendarPopup(True)
        self._dte_hasta.setDate(QDate.currentDate())
        self._dte_hasta.setDisplayFormat("dd/MM/yy")
        self._dte_hasta.setFixedHeight(34)
        self._dte_hasta.dateChanged.connect(lambda _: self._on_filter_changed())

        lbl_de = QLabel("De:")
        lbl_de.setProperty("role", "muted")
        lbl_a  = QLabel("a:")
        lbl_a.setProperty("role", "muted")

        cd.addWidget(lbl_de)
        cd.addWidget(self._dte_desde)
        cd.addWidget(lbl_a)
        cd.addWidget(self._dte_hasta)
        self._widget_custom_dates.setVisible(False)
        row1.addWidget(self._widget_custom_dates)

        # -- Buscador rapido estilo Spotlight (Row 1 derecha) -----------------
        self._search_global = QLineEdit()
        self._search_global.setPlaceholderText(
            "Buscar por folio, cliente, sucursal, técnico, marca, modelo, serie, ID, CCA o DVE..."
        )
        self._search_global.setFixedHeight(34)
        self._search_global.setMinimumWidth(180)
        self._search_global.textChanged.connect(self._on_search_changed)
        row1.addWidget(self._search_global, stretch=1)

        # ── Filtro de Modalidad — Todas / Solo Digitales / Solo Físicos ──
        self._combo_modal_bar = QComboBox()
        self._combo_modal_bar.setFixedHeight(34)
        self._combo_modal_bar.setMinimumWidth(115)
        self._combo_modal_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._combo_modal_bar.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_modal_bar.setToolTip("")
        for texto, valor in [
            ("Todas las Modalidades", ""),
            ("Solo Digitales",        "Digital"),
            ("Solo Físicos",          "Fisico"),
        ]:
            self._combo_modal_bar.addItem(texto, valor)
        self._combo_modal_bar.currentIndexChanged.connect(self._on_filter_changed)
        row2.addWidget(self._combo_modal_bar, stretch=1)

        # ── Filtro de Técnicos ───────────────────────────────────────────────
        self._combo_tec_bar = QComboBox()
        self._combo_tec_bar.setFixedHeight(34)
        self._combo_tec_bar.setMinimumWidth(115)
        self._combo_tec_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._combo_tec_bar.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_tec_bar.setToolTip("")
        self._combo_tec_bar.currentIndexChanged.connect(self._on_filter_changed)
        row2.addWidget(self._combo_tec_bar, stretch=1)

        # Ocultar si el usuario logueado es un técnico de campo
        _is_field_tech = False
        if _HAS_SESSION and session and session.is_authenticated:
            _tech_roles = {"servicio", "calibrador", "inspector"}
            _is_field_tech = bool(set(getattr(session, "roles", []) or []) & _tech_roles)
        if _is_field_tech:
            self._combo_tec_bar.setVisible(False)

        # ── Filtro de Estado ──────────────────────────────────────────────────
        self._combo_estado_global = QComboBox()
        self._combo_estado_global.setFixedHeight(34)
        self._combo_estado_global.setMinimumWidth(115)
        self._combo_estado_global.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._combo_estado_global.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_estado_global.setToolTip("")
        for texto, valor in [
            ("Todos los Estados", ""),
            ("En Proceso",        "PROCESO"),
            ("Pendiente de Firma", "PENDIENTE_FIRMA"),
            ("Completada",        "COMPLETADA"),
            ("Escaneada",         "ESCANEADA"),
            ("Cancelada",         "CANCELADA"),
        ]:
            self._combo_estado_global.addItem(texto, valor)
        self._combo_estado_global.currentIndexChanged.connect(self._on_filter_changed)
        row2.addWidget(self._combo_estado_global, stretch=1)

        # ── Filtro de Tipo de Servicio / Formato ──────────────────────────────
        self._combo_tipo_servicio_bar = QComboBox()
        self._combo_tipo_servicio_bar.setFixedHeight(34)
        self._combo_tipo_servicio_bar.setMinimumWidth(115)
        self._combo_tipo_servicio_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._combo_tipo_servicio_bar.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_tipo_servicio_bar.setToolTip("Filtrar por Tipo de Servicio / Formato")
        for texto, valor in [
            ("Todos los Servicios", ""),
            ("Orden de Servicio (OS)", "OS"),
            ("Observaciones (OSOB)", "OSOB"),
            ("Observaciones Celda (OSOCC)", "OSOCC"),
            ("Revisión Indicadores (OSOI)", "OSOI"),
            ("Revisión Caja Sumadora (OSOCS)", "OSOCS"),
            ("Remisión de Material (RMA)", "RMA"),
            ("Revisión de Báscula (RE)", "RE"),
            ("Levantamiento (LV / LP)", "LV"),
        ]:
            self._combo_tipo_servicio_bar.addItem(texto, valor)
        self._combo_tipo_servicio_bar.currentIndexChanged.connect(self._on_filter_changed)
        row2.addWidget(self._combo_tipo_servicio_bar, stretch=1)

        outer_lay.addLayout(row1)
        outer_lay.addLayout(row2)
        return bar

    # -------------------------------------------------------------------------
    # Barra de estado de conexion / sync
    # -------------------------------------------------------------------------
    def _build_sync_bar(self) -> QFrame:
        """Barra compacta de estado de conexion y controles de sync."""
        bar = QFrame()
        bar.setObjectName("sync_bar")
        bar.setProperty("card", True)

        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 7, 14, 7)
        lay.setSpacing(8)

        self._sync_conn_dot = QLabel()
        self._sync_conn_dot.setFixedSize(6, 6)
        self._sync_conn_dot.setStyleSheet("background-color: #30D158; border-radius: 3px;")
        lay.addWidget(self._sync_conn_dot)

        self._lbl_conn_mode = QLabel()
        self._lbl_conn_mode.setFixedHeight(20)
        self._lbl_conn_mode.setProperty("role", "subSectionTitle")
        self._update_conn_badge(None)
        lay.addWidget(self._lbl_conn_mode)

        self._lbl_pending_count = QLabel()
        self._lbl_pending_count.setProperty("role", "warningText")
        lay.addWidget(self._lbl_pending_count)
        self._pending_count_timer = QTimer(self)
        self._pending_count_timer.setSingleShot(True)
        self._pending_count_timer.setInterval(150)
        self._pending_count_timer.timeout.connect(self._refresh_pending_count)
        self._pending_count_timer.start()

        # ── Indicador de carga asíncrona ────────────────────────────────────
        self._lbl_loading = QLabel("Actualizando datos…")
        self._lbl_loading.setProperty("role", "muted")
        self._lbl_loading.setVisible(False)
        lay.addWidget(self._lbl_loading)

        lay.addStretch()
        return bar

    # -------------------------------------------------------------------------
    # Panel de tabla principal
    # -------------------------------------------------------------------------
    def _build_table_panel(self) -> QFrame:
        """Panel con cabecera de tabla y QTreeWidget expandible por lotes."""
        panel = QFrame()
        panel.setObjectName("table_panel")
        panel.setProperty("card", True)

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # -- Cabecera del panel -----------------------------------------------
        thead = QWidget()
        self._thead_bar = thead
        thead.setProperty("tableHeaderBar", True)
        thead_lay = QHBoxLayout(thead)
        self._thead_lay = thead_lay
        thead_lay.setContentsMargins(20, 12, 16, 12)
        thead_lay.setSpacing(10)

        lbl_tit = QLabel("Registros del Periodo")
        lbl_tit.setProperty("role", "sectionTitle")
        thead_lay.addWidget(lbl_tit)

        self._lbl_pending_count = QLabel()
        self._lbl_pending_count.setProperty("role", "warningText")
        self._lbl_pending_count.setVisible(False)
        thead_lay.addWidget(self._lbl_pending_count)

        self._lbl_loading = QLabel("Actualizando datos…")
        self._lbl_loading.setProperty("role", "muted")
        self._lbl_loading.setVisible(False)
        thead_lay.addWidget(self._lbl_loading)

        thead_lay.addStretch()

        # Botón Descargar Selección (.zip / .rar)
        self._btn_descargar_zip = QPushButton("Descargar")
        self._btn_descargar_zip.setFixedHeight(28)
        self._btn_descargar_zip.setEnabled(False)
        self._btn_descargar_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_descargar_zip.setProperty("variant", "tableBtn")
        self._btn_descargar_zip.clicked.connect(self._on_descargar_seleccion_zip)
        thead_lay.addWidget(self._btn_descargar_zip)

        # Boton eliminar seleccionados (solo admin)
        self._btn_eliminar_sel = QPushButton("Eliminar seleccionados")
        self._btn_eliminar_sel.setVisible(False)
        self._btn_eliminar_sel.setFixedHeight(28)
        self._btn_eliminar_sel.setProperty("variant", "primary")
        self._btn_eliminar_sel.clicked.connect(self._on_delete_selected)
        if self._is_admin():
            thead_lay.addWidget(self._btn_eliminar_sel)

        btn_ver_todas = QPushButton("Ver todas")
        btn_ver_todas.setProperty("variant", "link")
        btn_ver_todas.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ver_todas.clicked.connect(lambda: self._navigate_to("buscar_os"))

        self._show_all_rows = False
        self._page_size = 35
        self._current_page = 1
        self._total_pages = 1
        self._visible_limit = 35
        self._btn_cargar_mas = QPushButton("Ver más (+35)")
        self._btn_cargar_mas.setVisible(False)
        self._btn_cargar_mas.setFixedHeight(28)
        self._btn_cargar_mas.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cargar_mas.setProperty("variant", "tableBtn")
        self._btn_cargar_mas.clicked.connect(self._on_cargar_mas_clicked)

        self._btn_mostrar_todos = QPushButton("Mostrar todos")
        self._btn_mostrar_todos.setVisible(False)
        self._btn_mostrar_todos.setFixedHeight(28)
        self._btn_mostrar_todos.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mostrar_todos.setProperty("variant", "tableBtn")
        self._btn_mostrar_todos.clicked.connect(self._on_mostrar_todos_clicked)
        thead_lay.addWidget(btn_ver_todas)

        lay.addWidget(thead)

        # -- QTreeWidget (paginado estricto a 35 filas/página + hijos lazy) ---
        self._table = QTreeWidget()
        from PyQt6.QtWidgets import QSizePolicy
        self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._table.setMinimumHeight(240)
        self._configure_table(self._table)
        lay.addWidget(self._table)

        # -- Barra de paginación Apple (Anterior | Página X de Y | Siguiente) --
        pbar = QWidget()
        self._pbar_widget = pbar
        pbar.setProperty("tableHeaderBar", True)
        pbar_lay = QHBoxLayout(pbar)
        self._pbar_lay = pbar_lay
        pbar_lay.setContentsMargins(16, 8, 16, 8)
        pbar_lay.setSpacing(10)

        self._lbl_page_summary = QLabel("Mostrando 0 de 0 registros")
        self._lbl_page_summary.setProperty("role", "muted")
        pbar_lay.addWidget(self._lbl_page_summary)
        pbar_lay.addStretch()

        self._btn_page_prev = QPushButton("← Anterior")
        self._btn_page_prev.setFixedHeight(28)
        self._btn_page_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_page_prev.setProperty("variant", "tableBtn")
        self._btn_page_prev.clicked.connect(self._on_prev_page_clicked)
        pbar_lay.addWidget(self._btn_page_prev)

        self._lbl_page_info = QLabel("Página 1 de 1")
        self._lbl_page_info.setProperty("role", "subSectionTitle")
        pbar_lay.addWidget(self._lbl_page_info)

        self._btn_page_next = QPushButton("Siguiente →")
        self._btn_page_next.setFixedHeight(28)
        self._btn_page_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_page_next.setProperty("variant", "tableBtn")
        self._btn_page_next.clicked.connect(self._on_next_page_clicked)
        pbar_lay.addWidget(self._btn_page_next)

        lay.addWidget(pbar)

        return panel

    # =========================================================================
    # Configuracion del QTreeWidget (mantiene columnas y estilos originales)
    # =========================================================================
    def _configure_table(self, table: QTreeWidget) -> None:
        """Configura el QTreeWidget con 11 columnas estilo macOS.
        Col 9 (SYNC, 100px) solo aloja la píldora de sincronización y
        col 10 (ACCIONES, 220px) aloja el QHBoxLayout de botones, tanto en
        filas padre de lote como en filas hijas / individuales."""
        cols = [
            "",                  # 0  - checkbox de selección
            "FOLIO OS",          # 1  - etiqueta dinámica compuesta + CCA/DVE
            "FECHAS",            # 2  - Creado vs Realizado/Firmado (2 líneas)
            "CLIENTE",           # 3  - Stretch (espacio central)
            "SUCURSAL / PLANTA", # 4  - Stretch secundario
            "TÉCNICO",           # 5  - 128px fijo
            "TIPO SERVICIO",     # 6  - badge, 156px
            "MODALIDAD",         # 7  - badge, 94px
            "ESTATUS",           # 8  - badge, 110px
            "SYNC",              # 9  - badge, 96px fijo
            "DESCARGA",          # 10 - badge ✓ Descargado / Sin descargar
            "ACCIONES",          # 11 - botones, 228px fijo
        ]
        table.setColumnCount(len(cols))
        table.setHeaderLabels(cols)

        # Checkbox maestro en la cabecera de la columna 0
        self._chk_all = QCheckBox()
        self._chk_all.setToolTip("Seleccionar / deseleccionar todos los grupos")
        self._chk_all.setStyleSheet("margin-left: 8px;")
        self._chk_all.stateChanged.connect(self._on_chk_all_changed)

        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.header().setHighlightSections(False)
        table.setRootIsDecorated(True)
        table.setIndentation(20)
        table.setUniformRowHeights(False)
        table.setWordWrap(True)
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        table.setAnimated(True)
        table.setExpandsOnDoubleClick(False)

        # Altura de cabecera: 40px
        table.header().setFixedHeight(40)
        table.header().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        # ── Anchos balanceados: FOLIO OS amplio (350px) + SUCURSAL / PLANTA flexible con word-wrap ──
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustToContents)
        header = table.header()
        header.setMinimumSectionSize(32)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(self._COL_CHK, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(self._COL_SUCURSAL, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)

        table.setColumnWidth(self._COL_CHK, 32)
        table.setColumnWidth(self._COL_FOLIO, 290)
        table.setColumnWidth(self._COL_FECHA, 174)
        table.setColumnWidth(self._COL_CLIENTE, 152)
        table.setColumnWidth(self._COL_SUCURSAL, 200)
        table.setColumnWidth(self._COL_TECNICO, 128)
        table.setColumnWidth(self._COL_SERVICIO, 156)
        table.setColumnWidth(self._COL_MODAL, 94)
        table.setColumnWidth(self._COL_ESTADO, 110)
        table.setColumnWidth(self._COL_SYNC, self._W_SYNC)
        table.setColumnWidth(self._COL_DESCARGA, self._W_DESCARGA)
        table.setColumnWidth(self._COL_ACCIONES, self._W_ACCIONES)

        # Delegates para columnas de folio compuesto, fechas 2 líneas, word-wrap, estado, modalidad, servicio, sync y descarga
        self._folio_delegate = FolioInstrumentoDelegate(table)
        table.setItemDelegateForColumn(self._COL_FOLIO,    self._folio_delegate)

        self._fechas_delegate = FechasTrazabilidadDelegate(table)
        table.setItemDelegateForColumn(self._COL_FECHA,    self._fechas_delegate)

        self._wrap_delegate = WordWrapTextDelegate(table)
        table.setItemDelegateForColumn(self._COL_CLIENTE,  self._wrap_delegate)
        table.setItemDelegateForColumn(self._COL_SUCURSAL, self._wrap_delegate)
        table.setItemDelegateForColumn(self._COL_TECNICO,  self._wrap_delegate)

        self._status_delegate = StatusBadgeDelegate(table)
        table.setItemDelegateForColumn(self._COL_ESTADO,   self._status_delegate)
        table.setItemDelegateForColumn(self._COL_MODAL,    self._status_delegate)
        table.setItemDelegateForColumn(self._COL_SERVICIO, self._status_delegate)

        self._sync_delegate = SyncCheckDelegate(table)
        table.setItemDelegateForColumn(self._COL_SYNC, self._sync_delegate)

        self._descarga_delegate = DescargaBadgeDelegate(table)
        table.setItemDelegateForColumn(self._COL_DESCARGA, self._descarga_delegate)

        table.customContextMenuRequested.connect(self._on_table_context_menu)
        table.itemDoubleClicked.connect(self._on_tree_item_double_click_full)
        table.itemExpanded.connect(self._on_batch_item_expanded)
        self._resize_debounce_timer = QTimer(self)
        self._resize_debounce_timer.setSingleShot(True)
        self._resize_debounce_timer.setInterval(150)
        self._resize_debounce_timer.timeout.connect(self._recalcular_alturas_filas)
        header.sectionResized.connect(lambda *_: self._resize_debounce_timer.start())

        # Colocar el checkbox maestro dentro de la cabecera col 0
        QTimer.singleShot(0, lambda: self._place_header_checkbox(table))

        # Estilo heredado del QSS global Apple Light / Dark
        table.setProperty("borderless", True)


    # =========================================================================
    # Filtros y datos de periodo
    # =========================================================================
    def _on_prev_page_clicked(self) -> None:
        if getattr(self, "_current_page", 1) > 1:
            self._current_page -= 1
            self._show_all_rows = False
            self._fill_table_rows(self._data_cache.get("rows", self._all_loaded_rows))

    def _on_next_page_clicked(self) -> None:
        if getattr(self, "_current_page", 1) < getattr(self, "_total_pages", 1):
            self._current_page += 1
            self._show_all_rows = False
            self._fill_table_rows(self._data_cache.get("rows", self._all_loaded_rows))

    def _on_cargar_mas_clicked(self) -> None:
        self._on_next_page_clicked()

    def _on_mostrar_todos_clicked(self) -> None:
        self._show_all_rows = False
        self._page_size = 35
        self._fill_table_rows(self._data_cache.get("rows", self._all_loaded_rows))

    def _get_date_range(self) -> tuple:
        """Retorna (fecha_desde, fecha_hasta) segun el preset activo."""
        today = date.today()
        if self._date_preset == "hoy":
            return today, today
        elif self._date_preset == "semana":
            start = today - timedelta(days=today.weekday())
            return start, today
        elif self._date_preset == "mes":
            import calendar
            start = today.replace(day=1)
            last_day = calendar.monthrange(today.year, today.month)[1]
            return start, today.replace(day=last_day)
        elif self._date_preset == "custom":
            d_from = getattr(self, "_dte_desde", None)
            d_to   = getattr(self, "_dte_hasta", None)
            if d_from and d_to:
                return d_from.date().toPyDate(), d_to.date().toPyDate()
        return None, None  # sin filtro de fecha (todo)

    def _on_preset_clicked(self, key: str) -> None:
        self._date_preset = key
        self._widget_custom_dates.setVisible(key == "custom")
        self._on_filter_changed()

    def _get_criterio_fecha(self) -> str:
        if hasattr(self, "_combo_criterio_fecha") and self._combo_criterio_fecha is not None:
            from services.control_recepcion_service import normalizar_criterio_fecha
            self._criterio_fecha = normalizar_criterio_fecha(self._combo_criterio_fecha.currentData())
        return getattr(self, "_criterio_fecha", "firmado")

    def _on_criterio_fecha_changed(self) -> None:
        self._get_criterio_fecha()
        self._on_filter_changed()

    @pyqtSlot(dict)
    def _on_fechas_meta_ready(self, meta: dict) -> None:
        if isinstance(meta, dict):
            self._fechas_meta.update(meta)
            self._refrescar_badges_descarga_en_tabla()

    @staticmethod
    def _build_descarga_tooltip(d_meta: dict[str, Any], has_pdf: bool, *, is_batch: bool = False) -> str:
        if bool(d_meta.get("fue_descargado") or d_meta.get("descargado")):
            ts_d = str(d_meta.get("ultimo_descargado_at") or "").strip() or "—"
            por_d = str(d_meta.get("ultimo_descargado_por") or "").strip() or "Usuario"
            cnt_d = max(1, int(d_meta.get("total_descargas") or 1))
            vez_lbl = "1 vez" if cnt_d == 1 else f"{cnt_d} veces"
            base = f"Descargado: {ts_d} · Por: {por_d} ({vez_lbl})"
            if is_batch and int(d_meta.get("pdfs_count") or 0) > 1:
                base += f"\n{int(d_meta.get('descargados_count') or 0)}/{int(d_meta.get('pdfs_count') or 0)} PDFs descargados"
            return base
        return "Sin descargar aún" if has_pdf else "Sin PDF disponible"

    def _aplicar_celda_descarga(
        self,
        item: QTreeWidgetItem,
        meta_f: dict[str, Any] | None,
        has_pdf: bool,
        *,
        is_batch: bool = False,
    ) -> None:
        from ui.theme import PALETTE as _P

        meta_clean = dict(meta_f) if isinstance(meta_f, dict) else {}
        fue_desc = bool(meta_clean.get("fue_descargado") or meta_clean.get("descargado"))
        item.setText(self._COL_DESCARGA, "✓ Descargado" if fue_desc else ("Sin descargar" if has_pdf else "—"))
        item.setData(self._COL_DESCARGA, DescargaBadgeDelegate.ROLE_DESCARGA_META, meta_clean)
        item.setData(self._COL_DESCARGA, DescargaBadgeDelegate.ROLE_HAS_PDF, bool(has_pdf))
        item.setToolTip(
            self._COL_DESCARGA,
            self._build_descarga_tooltip(meta_clean, bool(has_pdf), is_batch=is_batch),
        )
        row_bg_brush = QBrush(QColor(_P["dash_dl_row_bg"])) if fue_desc else QBrush()
        for col_plain in (self._COL_CHK, self._COL_ACCIONES):
            try:
                item.setBackground(col_plain, row_bg_brush)
            except Exception:
                pass

    def _refrescar_badges_descarga_en_tabla(self) -> None:
        if not hasattr(self, "_table") or self._table is None:
            return
        for i in range(self._table.topLevelItemCount()):
            p_item = self._table.topLevelItem(i)
            if not p_item:
                continue
            is_batch = bool(p_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_IS_BATCH))
            if is_batch:
                grupo_ord = p_item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 20) or []
                if isinstance(grupo_ord, list) and grupo_ord:
                    lm = self._resolver_fechas_meta_lote(grupo_ord, "")
                    has_p = bool(p_item.data(self._COL_DESCARGA, DescargaBadgeDelegate.ROLE_HAS_PDF))
                    self._aplicar_celda_descarga(p_item, lm, has_p, is_batch=True)
                for j in range(p_item.childCount()):
                    c_item = p_item.child(j)
                    if not c_item or c_item.text(self._COL_FOLIO) == "__LAZY_BATCH__":
                        continue
                    c_fol = str(c_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or "").strip()
                    cm = self._resolver_fechas_meta(c_fol, "")
                    chp = bool(c_item.data(self._COL_DESCARGA, DescargaBadgeDelegate.ROLE_HAS_PDF))
                    self._aplicar_celda_descarga(c_item, cm, chp, is_batch=False)
            else:
                fol = str(p_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or "").strip()
                if fol:
                    fm = self._resolver_fechas_meta(fol, "")
                    hp = bool(p_item.data(self._COL_DESCARGA, DescargaBadgeDelegate.ROLE_HAS_PDF))
                    self._aplicar_celda_descarga(p_item, fm, hp, is_batch=False)
        self._table.viewport().update()

    def _aplicar_marca_descarga_local(
        self,
        folios: list[str],
        *,
        ts_now: str,
        usr: str,
        emit_signal: bool = True,
    ) -> None:
        clean = [str(f or "").strip() for f in (folios or []) if str(f or "").strip()]
        if not clean:
            return
        for fol in clean:
            prev = self._fechas_meta.get(fol) or self._fechas_meta.get(fol.upper()) or {"folio_os": fol}
            nxt = dict(prev)
            nxt["fue_descargado"] = True
            nxt["descargado"] = True
            nxt["ultimo_descargado_at"] = ts_now
            nxt["ultimo_descargado_por"] = usr
            nxt["total_descargas"] = int(prev.get("total_descargas") or 0) + 1
            self._fechas_meta[fol] = nxt
            self._fechas_meta[fol.upper()] = nxt
        self._cache_valid = False
        self._swr.invalidate()
        self._refrescar_badges_descarga_en_tabla()
        if emit_signal:
            try:
                self.descarga_registrada.emit({
                    "folios": clean,
                    "ultimo_descargado_at": ts_now,
                    "ultimo_descargado_por": usr,
                })
            except Exception:
                pass

    def notificar_descarga_externa(self, info: dict[str, Any]) -> None:
        """Sincroniza badges ✓ Descargado e invalida SWR cuando Control de Recepción descarga."""
        if not isinstance(info, dict):
            return
        folios = [str(f or "").strip() for f in (info.get("folios") or []) if str(f or "").strip()]
        if not folios:
            return
        from services.control_recepcion_service import now_mexico_naive
        ts_now = str(info.get("ultimo_descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        usr = str(info.get("ultimo_descargado_por") or "Usuario").strip()
        self._aplicar_marca_descarga_local(folios, ts_now=ts_now, usr=usr, emit_signal=False)

    def _registrar_descarga_externa_bg(
        self,
        folios: list[str],
        *,
        tipo_descarga: str = "PDF",
        nombre_archivo: Optional[str] = None,
    ) -> None:
        clean = [str(f or "").strip() for f in (folios or []) if str(f or "").strip()]
        if not clean or not _session_has_role("admin", "logistica", "recepcion"):
            return
        from services.control_recepcion_service import now_mexico_naive
        usr_nom = (
            (getattr(session, "nombre_completo", None) or getattr(session, "username", None) or "Usuario")
            if _HAS_SESSION and session
            else "Usuario"
        )
        usr_rol = str(getattr(session, "role", "") or "").upper() if _HAS_SESSION and session else ""
        ts_now = now_mexico_naive().strftime("%Y-%m-%d %H:%M")
        self._aplicar_marca_descarga_local(clean, ts_now=ts_now, usr=str(usr_nom), emit_signal=True)

        worker = _RegisterExternalDownloadWorker(
            clean,
            tipo_descarga=tipo_descarga,
            nombre_archivo=nombre_archivo,
            updated_by=str(usr_nom),
            user_role=usr_rol,
        )

        def _on_reg_done(res: dict[str, Any]) -> None:
            if not isinstance(res, dict) or not res.get("ok"):
                return
            ts_srv = str(res.get("descargado_at") or ts_now).strip()[:16]
            por_srv = str(res.get("descargado_por") or usr_nom).strip()
            for fl in clean:
                cur = self._fechas_meta.get(fl.upper()) or {}
                cur["ultimo_descargado_at"] = ts_srv
                cur["ultimo_descargado_por"] = por_srv
                self._fechas_meta[fl] = cur
                self._fechas_meta[fl.upper()] = cur
            self._refrescar_badges_descarga_en_tabla()

        worker.signals.finished.connect(_on_reg_done)
        QThreadPool.globalInstance().start(worker)

    def _on_filter_changed(self) -> None:
        # Invalidar caché: el usuario cambió filtros, necesita datos frescos
        self._cache_valid = False
        self._data_cache.clear()
        self._show_all_rows = False
        self._current_page = 1
        self._page_size = 35
        self._visible_limit = 35
        self._async_refresh(load_filters=False, force=True)

    def _on_search_changed(self, text: str = None) -> None:
        if text is None:
            if hasattr(self, "_search_global"):
                text = self._search_global.text()
            elif hasattr(self, "search_input"):
                text = self.search_input.text()
        self._pending_search_text = (text or "").strip()
        self._current_page = 1
        self._search_seq += 1

        if not hasattr(self, "_search_debounce_timer") or self._search_debounce_timer is None:
            self._search_debounce_timer = QTimer(self)
            self._search_debounce_timer.setSingleShot(True)
            self._search_debounce_timer.setInterval(300)
            self._search_debounce_timer.timeout.connect(self._execute_debounced_search)

        self._search_debounce_timer.start()

    def _execute_debounced_search(self) -> None:
        text = getattr(self, "_pending_search_text", "")
        self._current_page = 1
        rows_src = self._data_cache.get("rows", self._all_loaded_rows)
        self._fill_table_rows(rows_src)

        if not text:
            return

        # Si no hay coincidencias en caché local, lanzar query SQL ILIKE con control de secuencia
        if self._table.topLevelItemCount() == 0:
            self._search_refresh_from_db(text)

    def _search_refresh_from_db(self, search_text: str) -> None:
        """Lanza búsqueda remota (API Render o SQL ILIKE) cuando no se encontró en caché local."""
        use_api = False
        try:
            from services.api_client import api_client
            use_api = api_client.should_use_api()
        except Exception:
            pass
        if not search_text or (not use_api and (not _DEPS_OK or _db_pool is None)):
            return

        self._search_seq += 1
        req_seq = self._search_seq
        tec_id_filter = None
        if hasattr(self, "_combo_tec_bar"):
            tec_id_filter = self._combo_tec_bar.currentData()

        worker = _SearchWorker(
            search_text,
            tec_id_filter,
            self,
            criterio_fecha=self._get_criterio_fecha(),
        )
        worker._search_req_seq = req_seq
        self._search_worker = worker
        worker.fechas_meta_ready.connect(
            lambda meta, s=req_seq: self._on_fechas_meta_ready(meta) if s == self._search_seq else None
        )
        worker.rows_ready.connect(lambda rows, s=req_seq: self._on_search_worker_done(rows, s))
        worker.error.connect(lambda e: logger.error(f"Search error: {e}"))
        worker.start()

    def _on_search_worker_done(self, rows: list, req_seq: Optional[int] = None) -> None:
        if req_seq is not None and req_seq != getattr(self, "_search_seq", 0):
            return
        if rows:
            existing_folios = {str(r[0] or "").strip() for r in (self._all_loaded_rows or []) if r and r[0]}
            new_rows = [r for r in rows if r and str(r[0] or "").strip() not in existing_folios]
            if new_rows:
                combined = list(self._all_loaded_rows) + list(new_rows)
                self._all_loaded_rows = combined
                self._apply_active_filters_to_loaded_rows()


    # =========================================================================
    # Badges de conexion (100% no bloqueante; el sondeo corre en QThreadPool)
    # =========================================================================
    def set_connection_status(self, is_online: Optional[bool], label_override: str = "") -> None:
        """Actualiza de forma instantánea el indicador de conexión desde un worker en background."""
        self._last_conn_online = is_online
        self._last_conn_label = str(label_override or "").strip()
        self._update_conn_badge(is_online, self._last_conn_label)

    def _update_conn_badge(self, is_online: Optional[bool] = None, label_override: str = "") -> None:
        if not hasattr(self, "_lbl_conn_mode"):
            return
        if is_online is None:
            is_online = getattr(self, "_last_conn_online", None)
        lbl_ovr = str(label_override or getattr(self, "_last_conn_label", "") or "").strip()

        if is_online is None:
            if hasattr(self, "_sync_conn_dot") and self._sync_conn_dot is not None:
                self._sync_conn_dot.setStyleSheet("background-color: #FF9500; border-radius: 3px;")
            self._lbl_conn_mode.setText("Verificando conexión…")
            self._lbl_conn_mode.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #8E8E93; background: transparent;"
            )
            return

        if hasattr(self, "_sync_conn_dot") and self._sync_conn_dot is not None:
            dot_c = "#16A34A" if is_online else "#D97706"
            self._sync_conn_dot.setStyleSheet(f"background-color: {dot_c}; border-radius: 3px;")
        if is_online:
            txt = f"Conectado · {lbl_ovr}" if lbl_ovr else "Conectado · API Render"
            self._lbl_conn_mode.setText(txt)
            self._lbl_conn_mode.setStyleSheet(
                "font-size: 12px; font-weight: 600; background: transparent;"
            )
        else:
            use_api = False
            try:
                from services.api_client import api_client
                use_api = api_client.should_use_api()
            except Exception:
                pass
            self._lbl_conn_mode.setText("Sin conexión · API Render" if use_api else "Modo Offline · SQLite Local")
            self._lbl_conn_mode.setStyleSheet(
                "font-size: 12px; font-weight: 600; color: #8E8E93; background: transparent;"
            )

    def _refresh_pending_count(self) -> None:
        if not hasattr(self, "_lbl_pending_count"):
            return
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                self._lbl_pending_count.setText("")
                self._lbl_pending_count.setVisible(False)
                return
        except Exception:
            pass
        if _HAS_SYNC and _sync_manager:
            n = _sync_manager.get_pending_count()
            if n > 0:
                self._lbl_pending_count.setText(f"  {n} registro(s) sin sincronizar")
                self._lbl_pending_count.setVisible(True)
            else:
                self._lbl_pending_count.setText("")
                self._lbl_pending_count.setVisible(False)
        else:
            self._lbl_pending_count.setVisible(False)

    # =========================================================================
    # Sincronizacion
    # =========================================================================
    @staticmethod
    def _is_api_render_mode() -> bool:
        try:
            from services.api_client import api_client
            return bool(api_client.should_use_api())
        except Exception:
            return False

    def _on_download_assignments(self) -> None:
        if self._is_api_render_mode():
            self._on_sync_clicked()
            return
        if not _HAS_SYNC or _sync_manager is None:
            QMessageBox.information(self, "Sin Sync", "El modulo de sincronizacion no esta disponible.")
            return
        if not _sync_manager.is_online():
            QMessageBox.warning(
                self,
                "Sin Conexión",
                "No hay conexión al servidor central. Verifica tu acceso a internet o PostgreSQL e intenta de nuevo.",
            )
            return

        id_tec = None
        if _HAS_SESSION and session and session.is_authenticated:
            id_tec = session.id_tecnico

        self._btn_download.setEnabled(False)
        self._btn_download.setText("Descargando...")

        try:
            from PyQt6.QtWidgets import QApplication
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            n = _sync_manager.download_assignments(id_tecnico=id_tec)
            QApplication.restoreOverrideCursor()
            QMessageBox.information(
                self, "Descarga Completada",
                f"Se descargaron/actualizaron {n} ordenes de servicio\n"
                "y los catalogos al dispositivo local."
            )
            self._refresh_pending_count()
            self.refresh()
        except Exception as exc:
            try:
                from PyQt6.QtWidgets import QApplication
                QApplication.restoreOverrideCursor()
            except Exception:
                pass
            QMessageBox.critical(self, "Error", f"Error al descargar:\n{exc}")
        finally:
            self._btn_download.setEnabled(True)
            self._btn_download.setText("Descargar Asignaciones")

    def _on_refresh_clicked(self) -> None:
        """Fuerza la recarga directa desde Render/BD central e invalida la caché en memoria."""
        if hasattr(self, "_dash_err_banner") and self._dash_err_banner is not None:
            self._dash_err_banner.setVisible(False)
        self._cache_valid = False
        self._swr.invalidate()
        self._data_cache.clear()
        self._refresh_pending_count()
        self._async_refresh(load_filters=not self._filters_loaded, force=True)

    def _on_sync_clicked(self) -> None:
        btn = getattr(self, "_btn_sync", None) or getattr(self, "btn_sincronizar", None) or getattr(self, "btn_sync", None)
        if self._is_api_render_mode():
            if hasattr(self, "_dash_err_banner") and self._dash_err_banner is not None:
                self._dash_err_banner.setVisible(False)
            self._sync_in_progress_api = True
            if btn:
                btn.setEnabled(False)
                btn.setText("Sincronizando…")
            self._cache_valid = False
            self._filters_loaded = False
            self._swr.invalidate(drop_data=True)
            self._data_cache.clear()
            try:
                from services.catalog_cache import catalog_cache
                catalog_cache.invalidate()
                catalog_cache.warm_up_async()
            except Exception as exc_cat:
                logger.debug("Catalog cache refresh omitido: %s", exc_cat)
            self._refresh_pending_count()
            self._async_refresh(load_filters=True, force=True)
            return

        if not _HAS_SYNC or _sync_manager is None:
            self._on_refresh_clicked()
            return

        if btn:
            btn.setEnabled(False)
            btn.setText("Conectando...")

        self._sync_worker = _SyncWorker()
        self._sync_worker.progress.connect(self._on_sync_progress)
        self._sync_worker.finished_ok.connect(self._on_sync_done)
        self._sync_worker.finished_err.connect(self._on_sync_error)
        self._sync_worker.started_sync.connect(self._on_started_sync)
        self._sync_worker.no_pending.connect(self._on_no_pending_sync)
        self._sync_worker.offline.connect(self._on_sync_offline)
        self._sync_worker.start()

    def _on_sync_offline(self) -> None:
        btn = getattr(self, "_btn_sync", None) or getattr(self, "btn_sincronizar", None) or getattr(self, "btn_sync", None)
        if btn:
            btn.setEnabled(True)
            btn.setText("Sincronizar todo")

        try:
            import config as _cfg
            log_hint = str(getattr(_cfg, "LOG_FILE", ""))
        except Exception:
            log_hint = ""
        err_msg = "No hay conexión con el servidor central. Verifica tu conexión a internet e intenta de nuevo."
        if log_hint:
            err_msg += f"\n\nDetalle técnico registrado en: {log_hint}"
        QMessageBox.warning(self, "Sin Conexión", err_msg)

    def _on_no_pending_sync(self) -> None:
        
        btn = getattr(self, '_btn_sync', None) or getattr(self, 'btn_sincronizar', None) or getattr(self, 'btn_sync', None)
        if btn:
            btn.setEnabled(True)

        
        btn = getattr(self, '_btn_sync', None) or getattr(self, 'btn_sincronizar', None) or getattr(self, 'btn_sync', None)
        if btn:
            btn.setText("Sincronizar todo")

        self._cache_valid = False
        self._data_cache.clear()
        self._refresh_pending_count()
        self._async_refresh(load_filters=False, force=True)
        if _show_toast:
            _show_toast(self, "Sin pendientes locales. Lista actualizada desde PostgreSQL.", level="success")
        else:
            QMessageBox.information(
                self, "Sincronización y Actualización",
                "No hay registros locales pendientes de sincronizar.\n"
                "Se ha consultado y actualizado la lista de órdenes directamente desde PostgreSQL."
            )

    def _on_started_sync(self, pending: int) -> None:
        
        btn = getattr(self, '_btn_sync', None) or getattr(self, 'btn_sincronizar', None) or getattr(self, 'btn_sync', None)
        if btn:
            btn.setText("Sincronizando...")

        self._progress_dlg = QProgressDialog(
            "Sincronizando registros con el servidor...", "Cancelar", 0, pending, self
        )
        self._progress_dlg.setWindowTitle("Sincronizacion")
        self._progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress_dlg.setAutoClose(True)
        self._progress_dlg.show()

    def _on_sync_progress(self, current: int, total: int, folio: str) -> None:
        if hasattr(self, "_progress_dlg") and self._progress_dlg:
            self._progress_dlg.setValue(current)
            self._progress_dlg.setLabelText(f"Sincronizando: {folio} ({current}/{total})")

    def _on_sync_done(self, n: int) -> None:
        if hasattr(self, "_progress_dlg") and self._progress_dlg:
            self._progress_dlg.close()
        
        btn = getattr(self, '_btn_sync', None) or getattr(self, 'btn_sincronizar', None) or getattr(self, 'btn_sync', None)
        if btn:
            btn.setEnabled(True)
            btn.setText("Sincronizar todo")

        self._cache_valid = False
        self._data_cache.clear()
        self._refresh_pending_count()
        QTimer.singleShot(300, lambda: self._async_refresh(load_filters=False, force=True))
        if _show_toast:
            _show_toast(self, f"{n} registro(s) sincronizado(s) con el servidor central.", level="success")
        else:
            QMessageBox.information(
                self, "Sincronización Completada",
                f"{n} registro(s) sincronizado(s) con el servidor central."
            )

    def _on_sync_error(self, msg: str) -> None:
        if hasattr(self, "_progress_dlg") and self._progress_dlg:
            self._progress_dlg.close()

        btn = getattr(self, '_btn_sync', None) or getattr(self, 'btn_sincronizar', None) or getattr(self, 'btn_sync', None)
        if btn:
            btn.setEnabled(True)
            btn.setText("Sincronizar todo")

        QMessageBox.critical(self, "Error de Sincronizacion", f"Error:\n{msg}")

    def _auto_sync(self) -> None:
        """Auto-sync silencioso en background cada N minutos."""
        if self._is_api_render_mode():
            return
        if not _HAS_SYNC or _sync_manager is None:
            return
        if self._sync_worker and self._sync_worker.isRunning():
            return
        if not _sync_manager.is_online():
            self._update_conn_badge()
            return
        self._update_conn_badge()
        pending = _sync_manager.get_pending_count()
        if pending > 0:
            logger.info("Auto-sync: %d registros pendientes, iniciando upload.", pending)
            self._sync_worker = _SyncWorker()
            self._sync_worker.finished_ok.connect(
                lambda n: (
                    self._refresh_pending_count(),
                    QTimer.singleShot(500, self.refresh) if n > 0 else None
                )
            )
            self._sync_worker.start()

    # =========================================================================
    # Carga de datos (refresh, KPIs, tabla)
    # =========================================================================
    # =========================================================================
    # Carga ASINCRONA — todas las queries van en _DashboardLoader (QThread)
    # =========================================================================

    def refresh(self, force: bool = True) -> None:
        """Lanza carga asíncrona forzando actualización desde BD central."""
        if force:
            self._cache_valid = False
            self._swr.invalidate()
            self._data_cache.clear()
        self._async_refresh(load_filters=False, force=force)

    def on_tab_activated(self) -> None:
        """Navegación instantánea (0 ms) con refresco silencioso si pasaron > 20 s."""
        if not self._cache_valid:
            self._async_refresh(load_filters=not self._filters_loaded, force=True)
        elif self._swr.is_stale():
            self._async_refresh(load_filters=False, force=True)

    def clear_cache(self) -> None:
        self._cache_valid = False
        self._swr.invalidate(drop_data=True)
        self._data_cache.clear()
        self._all_loaded_rows = []

    def _async_refresh(self, load_filters: bool = False, force: bool = False) -> None:
        """
        Inicia el loader en background con cancelación lógica de solicitudes obsoletas.
        """
        if self._loader and self._loader.isRunning():
            if force:
                self._pending_force_reload = True
            return

        # ── Servir desde caché si el preset no cambió ─────────────────────────
        if self._cache_valid and not force:
            cached_preset = self._data_cache.get('preset')
            if cached_preset == self._date_preset:
                kpis = self._data_cache.get('kpis')
                rows = self._data_cache.get('rows')
                if kpis and rows is not None:
                    self._on_kpis_ready(*kpis)
                    self._on_rows_ready(rows)
                    return

        self._show_loading(True)
        self._load_seq += 1
        req_seq = self._load_seq

        # Recoger parámetros del filtro UI (en hilo principal, antes del thread)
        fecha_desde, fecha_hasta = self._get_date_range()
        roles       = set(getattr(session, "roles", []) or []) if _HAS_SESSION and session and session.is_authenticated else set()
        id_tecnico  = getattr(session, "id_tecnico", None) if _HAS_SESSION and session else None
        combo_tec   = self._combo_tec_bar.currentData()       if hasattr(self, "_combo_tec_bar")   else None
        combo_est   = self._combo_estado_global.currentData() if hasattr(self, "_combo_estado_global") else None

        loader = _DashboardLoader(
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            roles=roles,
            id_tecnico=id_tecnico,
            combo_tec_id=combo_tec,
            combo_estado=combo_est,
            load_filters=load_filters and not self._filters_loaded,
            modo_entrenamiento=self._modo_entrenamiento,
            criterio_fecha=self._get_criterio_fecha(),
            parent=self,
        )
        loader._req_seq = req_seq
        self._loader = loader
        loader.fechas_meta_ready.connect(
            lambda meta, s=req_seq: self._on_fechas_meta_ready(meta) if s == self._load_seq else None
        )
        loader.kpis_ready.connect(
            lambda t, p, ter, f, s=req_seq: self._on_kpis_ready(t, p, ter, f) if s == self._load_seq else None
        )
        loader.ent_count_ready.connect(
            lambda c, s=req_seq: self._on_ent_count_ready(c) if s == self._load_seq else None
        )
        loader.filters_ready.connect(
            lambda tecs, s=req_seq: self._on_filters_ready(tecs) if s == self._load_seq else None
        )
        loader.rows_ready.connect(
            lambda rows, s=req_seq: self._on_rows_ready(rows) if s == self._load_seq else None
        )
        loader.error.connect(
            lambda err, s=req_seq: self._on_load_error(err) if s == self._load_seq else None
        )

        def _on_loader_finished():
            self._show_loading(False)
            if self._pending_force_reload:
                self._pending_force_reload = False
                QTimer.singleShot(0, lambda: self._async_refresh(load_filters=False, force=True))

        loader.finished.connect(_on_loader_finished)
        loader.start()

    # ── Slots de resultados (ejecutan en hilo PRINCIPAL) ──────────────────────

    # Override showEvent: al volver a la pestaña Dashboard se sirve instantáneamente del caché
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._cache_valid:
            self._async_refresh(load_filters=not self._filters_loaded)
        elif self._swr.is_stale():
            self._async_refresh(load_filters=False, force=True)

    @pyqtSlot(int, int, int, int)
    def _on_kpis_ready(self, total: int, proceso: int, terminadas: int, fisicos: int) -> None:
        # Invariante matemática: TOTAL >= EN PROCESO + CERRADOS (estados disjuntos).
        # Si alguna fuente (online u offline) llegara inconsistente, nunca
        # mostrar TOTAL=0 con elementos en proceso.
        piso = int(proceso or 0) + int(terminadas or 0)
        if int(total or 0) < piso:
            logger.warning(
                "KPI inconsistente: total=%s < proceso(%s)+cerrados(%s); se corrige a %s",
                total, proceso, terminadas, piso,
            )
            total = piso
        tot_i = int(total or 0)
        proc_i = int(proceso or 0)
        term_i = int(terminadas or 0)
        fis_i = int(fisicos or 0)
        denom = max(1, tot_i)
        pct_proc = round((proc_i / denom) * 100.0, 1) if tot_i > 0 else 0.0
        pct_term = round((term_i / denom) * 100.0, 1) if tot_i > 0 else 0.0
        pct_fis = round((fis_i / denom) * 100.0, 1) if tot_i > 0 else 0.0

        self._card_total.set_telemetry(
            str(tot_i),
            pct=100.0 if tot_i > 0 else 0.0,
            pill_text="100%" if tot_i > 0 else "",
        )
        self._card_proceso.set_telemetry(
            str(proc_i),
            pct=pct_proc,
            pill_text=f"{pct_proc:.0f}%" if tot_i > 0 else "",
        )
        self._card_cerrados.set_telemetry(
            str(term_i),
            pct=pct_term,
            pill_text=f"{pct_term:.0f}%" if tot_i > 0 else "",
        )
        self._card_fisicos.set_telemetry(
            str(fis_i),
            pct=pct_fis,
            pill_text=f"{pct_fis:.0f}%" if tot_i > 0 else "",
        )
        self._refresh_pending_count()
        if hasattr(self, "_dash_err_banner") and self._dash_err_banner is not None:
            self._dash_err_banner.setVisible(False)
        if self._is_api_render_mode():
            self.set_connection_status(True, "API Render")
        # Actualizar caché de KPIs
        self._data_cache['kpis'] = (total, proceso, terminadas, fisicos)
        self._data_cache['preset'] = self._date_preset

    @pyqtSlot(list)
    def _on_filters_ready(self, tecnicos: list) -> None:
        if not hasattr(self, "_combo_tec_bar"):
            return
        self._combo_tec_bar.blockSignals(True)
        self._combo_tec_bar.clear()
        self._combo_tec_bar.addItem("Todos los Técnicos", None)
        for t_id, t_name in tecnicos:
            self._combo_tec_bar.addItem(t_name, t_id)
        self._combo_tec_bar.blockSignals(False)
        self._filters_loaded = True

    @pyqtSlot(list)
    def _on_rows_ready(self, rows: list) -> None:
        if hasattr(self, "_dash_err_banner") and self._dash_err_banner is not None:
            self._dash_err_banner.setVisible(False)
        self._all_loaded_rows = rows
        self._apply_active_filters_to_loaded_rows()
        if getattr(self, "_sync_in_progress_api", False):
            self._sync_in_progress_api = False
            btn = getattr(self, "_btn_sync", None) or getattr(self, "btn_sincronizar", None) or getattr(self, "btn_sync", None)
            if btn:
                btn.setEnabled(True)
                btn.setText("Sincronizar todo")
            if _show_toast:
                _show_toast(self, "✓ Datos actualizados desde API Render", level="success")

    @pyqtSlot(str)
    def _on_load_error(self, msg: str) -> None:
        logger.warning("[Dashboard] Error de carga: %s", msg)
        self._show_loading(False)
        if getattr(self, "_sync_in_progress_api", False):
            self._sync_in_progress_api = False
            btn = getattr(self, "_btn_sync", None) or getattr(self, "btn_sincronizar", None) or getattr(self, "btn_sync", None)
            if btn:
                btn.setEnabled(True)
                btn.setText("Sincronizar todo")
        if self._is_api_render_mode():
            self.set_connection_status(False, "Sin conexión a Render")
        if hasattr(self, "_dash_err_banner") and self._dash_err_banner is not None:
            try:
                import config as _cfg
                log_hint = str(getattr(_cfg, "LOG_FILE", ""))
            except Exception:
                log_hint = ""
            det = str(msg or "Error consultando servidor").strip()
            txt = f"No se pudieron cargar los datos desde API Render: {det}"
            if log_hint:
                txt += f"  (Ver log: {log_hint})"
            self._lbl_dash_err.setText(txt)
            self._dash_err_banner.setVisible(True)

    def _show_loading(self, visible: bool) -> None:
        """Muestra/oculta la barra lineal superior de 3px y el texto discreto de estado."""
        if hasattr(self, "_loading_bar") and self._loading_bar is not None:
            self._loading_bar.set_running(visible)
        if hasattr(self, "_lbl_loading"):
            self._lbl_loading.setVisible(visible)

    # ── Métodos de carga síncronos (legacy) — ahora delegados al loader ───────

    def _load_kpis(self) -> None:
        """Método legacy — ahora el loader asíncrono lo reemplaza."""
        self._update_conn_badge()
        self._refresh_pending_count()

    def _populate_filters(self) -> None:
        """Carga inicial de filtros — solo si aún no se cargaron."""
        if self._filters_loaded or not _DEPS_OK or _db_pool is None:
            return
        # Se carga vía _async_refresh(load_filters=True) en __init__

    def _load_table(self) -> None:
        """Redirige SIEMPRE al loader asíncrono en QThread — cero bloqueos en hilo UI."""
        self._async_refresh(load_filters=False, force=True)

    # =========================================================================
    # Llenado del QTreeWidget con agrupacion por lotes
    # =========================================================================

    @staticmethod
    def _fmt_fecha(fecha_raw: str) -> str:
        """Convierte 'YYYY-MM-DD' a 'DD/MM/YY'."""
        try:
            parts = str(fecha_raw).split(" ")[0].split("-")
            if len(parts) == 3:
                return f"{parts[2]}/{parts[1]}/{parts[0][-2:]}"
        except Exception:
            pass
        return str(fecha_raw)

    _ESTADOS_CERRADOS = frozenset({
        "CERRADO", "CERRADA", "COMPLETADA", "COMPLETADA_DIGITAL",
        "COMPLETADA_FISICA", "ESCANEADA", "FIRMADA", "TERMINADA", "FINALIZADA",
    })

    @classmethod
    def _is_estado_cerrado(cls, estado: str) -> bool:
        e = str(estado or "").strip().upper()
        return e in cls._ESTADOS_CERRADOS or "CERRAD" in e or "COMPLET" in e or "FINALIZ" in e

    @classmethod
    def _estado_label(cls, estado: str) -> str:
        e = str(estado or "").strip().lower()
        if ("pend" in e and "firma" in e) or e == "pendiente_firma":
            return "Pendiente de Firma"
        if 'pend' in e or 'sin formato' in e or 'diente' in e:
            return "Pendiente de Formato"
        if 'proc' in e:
            return "En Proceso"
        if 'cerrad' in e or 'complet' in e or 'firmad' in e or 'finaliz' in e or 'terminad' in e:
            return "Cerrado"
        if 'asig' in e:
            return "Asignada"
        if e.startswith("cancel"):
            return "Cancelada"
        return e.capitalize() if e and e != "--" else "En Proceso"

    @classmethod
    def _get_sync_label(cls, estado: str, sync_status: str) -> str:
        if cls._is_estado_cerrado(estado):
            return "Sincronizado"
        return "Pendiente" if sync_status == "PENDING" else "Sincronizado"

    @staticmethod
    def _check_has_mediciones(datos_val) -> bool:
        """Verifica si la orden tiene mediciones metrológicas o checklist capturado."""
        if not datos_val:
            return False
        if isinstance(datos_val, str):
            s = datos_val.strip()
            if not s or s in ('{}', '[]', 'null', '""', "None"):
                return False
            try:
                import json
                datos = json.loads(s)
            except Exception:
                return False
        elif isinstance(datos_val, dict):
            datos = datos_val
        else:
            return False

        rep = datos.get('repetibilidad') or []
        exc = datos.get('excentricidad') or []
        exac = datos.get('exactitud') or []
        chk = datos.get('checklist_inspeccion') or datos.get('pruebas_metrologicas') or []
        return bool(rep or exc or exac or chk)

    _TEMP_PDF_CACHE: tuple[float, set[str]] = (0.0, set())

    @classmethod
    def _get_temp_pdf_folios(cls) -> set[str]:
        """Cachea los folios presentes en %TEMP%/Pesa_PDFs durante 10s (1 scandir en vez de N stat)."""
        import time as _t
        import tempfile
        from pathlib import Path
        now = _t.monotonic()
        if now - cls._TEMP_PDF_CACHE[0] < 10.0:
            return cls._TEMP_PDF_CACHE[1]
        found: set[str] = set()
        tdir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
        try:
            if tdir.is_dir():
                for entry in os.scandir(tdir):
                    if entry.is_file() and entry.name.lower().endswith(".pdf"):
                        try:
                            if entry.stat().st_size > 500:
                                found.add(entry.name[:-4])
                        except OSError:
                            pass
        except OSError:
            pass
        cls._TEMP_PDF_CACHE = (now, found)
        return found

    @classmethod
    def _check_real_has_pdf(cls, folio: str, row_or_dict) -> bool:
        """
        Comprobación ultrarrápida en memoria (0 syscalls de red/disco D:\\ por fila en hilo UI).
        Prioriza banderas booleanas de BD (db_has_pdf, pdf_url, tiene_adjunto) y caché local TEMP.
        """
        clean_folio = str(folio or "").strip()
        if not clean_folio:
            return False

        pdf_url = None
        db_has_pdf = False
        tiene_adjunto = False

        if isinstance(row_or_dict, dict):
            pdf_url = row_or_dict.get('pdf_url')
            db_has_pdf = bool(row_or_dict.get('has_pdf') or row_or_dict.get('db_has_pdf') or row_or_dict.get('tiene_pdf'))
            tiene_adjunto = bool(row_or_dict.get('tiene_adjunto'))
        elif isinstance(row_or_dict, (list, tuple)):
            tiene_adjunto = bool(row_or_dict[10]) if len(row_or_dict) > 10 else False
            db_has_pdf = bool(row_or_dict[14]) if len(row_or_dict) > 14 and row_or_dict[14] is not None else False
            pdf_url = row_or_dict[16] if len(row_or_dict) > 16 and row_or_dict[16] else None

        if db_has_pdf or tiene_adjunto:
            return True
        if pdf_url and str(pdf_url).strip() and "404" not in str(pdf_url):
            return True
        if clean_folio in cls._get_temp_pdf_folios():
            return True
        return False

    def _make_chk_widget(self, folios: list[str], os_ids: list, is_batch: bool = False) -> QWidget:
        """Crea el widget de checkbox para una fila (simple o lote)."""
        chk_widget = QWidget()
        chk_widget.setObjectName("dash_chk_cell")
        chk_widget.setStyleSheet("QWidget#dash_chk_cell { background: transparent; border: none; }")
        chk_lay = QHBoxLayout(chk_widget)
        chk_lay.setContentsMargins(0, 0, 0, 0)
        chk_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chk = QCheckBox()
        chk.setProperty("folio", folios[0] if folios else "")
        chk.setProperty("os_id", os_ids[0] if os_ids else None)
        chk.setProperty("all_folios", folios)
        chk.setProperty("all_os_ids", os_ids)
        chk.setProperty("is_batch", is_batch)
        chk.stateChanged.connect(self._on_row_checkbox_changed)
        chk_lay.addWidget(chk)
        return chk_widget

    @staticmethod
    def _get_sync_check_tooltip(status: str) -> str:
        s = str(status or "").strip().upper()
        if "AUDIT" in s or "ABIERTO" in s or "OPEN" in s:
            return "✓✓ Verde — Abierto por Administración / Oficina en Windows"
        if "SUBIDA" in s or "COMPLET" in s or "CERRAD" in s:
            return "✓✓ Azul — Enviada al Servidor / Concluida con PDF"
        if "TABLET" in s or "RECIBID" in s or "CAMPO" in s or "PROCESO" in s or "PENDIENTE" in s:
            return "✓✓ Gris — Recibida en Tablet / Tomada en campo offline"
        return "✓ Gris — Asignada en Servidor (Pendiente descarga en tablet)"

    @staticmethod
    def _extraer_orden_meta_de_row(row) -> tuple[str, str, str, str, str]:
        """
        Retorna (etiqueta_compuesta, specs_instrumento, cca_limpio, dve_limpio, info_correo)
        a partir de una tupla row del Dashboard, omitiendo valores vacíos o placeholders.
        """
        if not row:
            return ("", "", "", "", "")
        folio_raw = str(row[0] or "").strip()
        dt_raw = row[17] if len(row) > 17 else None
        dt_map = {}
        if isinstance(dt_raw, dict):
            dt_map = dt_raw
        elif isinstance(dt_raw, str) and dt_raw.strip().startswith("{"):
            try:
                parsed = json.loads(dt_raw)
                if isinstance(parsed, dict):
                    dt_map = parsed
            except Exception:
                dt_map = {}

        invalidos = {
            "", "-", "--", "none", "null", "n/a", "na", "s/n", "sn",
            "sin id", "sin modelo", "sin serie", "sin marca",
            "sin ubicacion", "sin ubicación", "por definir", "s-id", "s/id",
        }

        def _val_limpio(col_val: str, *dt_keys: str) -> str:
            cand = str(col_val or "").strip()
            if cand and cand.lower() not in invalidos:
                return cand
            for k in dt_keys:
                v = str(dt_map.get(k) or "").strip()
                if v and v.lower() not in invalidos:
                    return v
            return ""

        marca = _val_limpio(str(row[20] or "") if len(row) > 20 else "", "marca", "equipo_marca", "indicador_marca")
        modelo = _val_limpio(str(row[21] or "") if len(row) > 21 else "", "modelo", "equipo_modelo", "indicador_modelo")
        ns = _val_limpio(str(row[25] or "") if len(row) > 25 else "", "ns", "serie", "numero_serie")
        id_eq = _val_limpio(str(row[26] or "") if len(row) > 26 else "", "id_indicador", "id_equipo", "indicador_id", "id_interno")
        ubic_eq = _val_limpio(str(row[27] or "") if len(row) > 27 else "", "ubicacion", "ubicacion_equipo", "area")
        cca_col = str(row[28] or "") if len(row) > 28 else ""
        dve_col = str(row[29] or "") if len(row) > 29 else ""

        orden_dict = {
            "folio": folio_raw,
            "marca": marca,
            "modelo": modelo,
            "serie": ns,
            "id_indicador": id_eq,
            "ubicacion": ubic_eq,
            "datos_tecnicos_json": dt_map,
        }
        etiqueta = construir_etiqueta_instrumento(orden_dict) or folio_raw

        partes_specs: list[str] = []
        if marca:
            partes_specs.append(marca)
        if modelo:
            partes_specs.append(modelo)
        if ns:
            partes_specs.append(f"SN: {ns}")
        if id_eq:
            partes_specs.append(f"ID: {id_eq}")
        if ubic_eq:
            partes_specs.append(f"Ubic: {ubic_eq}")
        specs_str = " · ".join(partes_specs)

        cca, dve = extraer_cca_dve({
            "numero_cca": cca_col,
            "numero_dve": dve_col,
            "datos_tecnicos_json": dt_map,
        })

        enviado_flag = bool(row[22]) if len(row) > 22 and row[22] is not None else False
        dest_mail = str(row[23] or "").strip() if len(row) > 23 and row[23] is not None else ""
        fecha_mail = row[24] if len(row) > 24 else None
        es_ent_row = str(folio_raw or "").strip().upper().startswith("ENT-")
        cc_mail = (
            str(row[30] or "").strip()
            if len(row) > 30 and row[30] is not None and str(row[30]).strip()
            else ("" if es_ent_row else "recepcion@basculaspesa.com.mx")
        )
        info_correo = formatear_info_envio_correo({
            "folio_os": folio_raw,
            "es_entrenamiento": es_ent_row,
            "correo_enviado": enviado_flag,
            "correo_destino": dest_mail,
            "fecha_envio_correo": fecha_mail,
            "correo_cc": cc_mail,
        })
        return (etiqueta, specs_str, cca, dve, info_correo)

    @staticmethod
    def _is_row_cancelada(row) -> bool:
        """Retorna True si la tupla row representa una orden marcada como CANCELADA / no utilizada."""
        if not row:
            return False
        est_col = str(row[7] or "").strip().upper() if len(row) > 7 else ""
        estatus_col = str(row[18] or "").strip().upper() if len(row) > 18 else ""
        return est_col in ("CANCELADA", "CANCELADO") or estatus_col in ("CANCELADA", "CANCELADO")

    @staticmethod
    def _extraer_motivo_cancelacion_row(row) -> tuple[str, str, str]:
        """Retorna (motivo, cancelada_por, fecha_cancelacion) desde la tupla row."""
        if not row:
            return ("", "", "")
        motivo = str(row[31] or "").strip() if len(row) > 31 and row[31] is not None else ""
        por = str(row[32] or "").strip() if len(row) > 32 and row[32] is not None else ""
        fecha_c = str(row[33] or "").strip() if len(row) > 33 and row[33] is not None else ""
        return (motivo, por, fecha_c)

    @staticmethod
    def _extraer_info_correo_lote(grupo_ord: list) -> str:
        """
        Construye la etiqueta de trazabilidad de envío de correo para la cabecera de un lote
        cuando sus documentos activos ya fueron enviados (excluyendo órdenes CANCELADA).
        """
        if not grupo_ord:
            return ""
        activas_lote = [
            r for r in grupo_ord
            if not DashboardWidget._is_row_cancelada(r)
        ]
        if not activas_lote:
            return ""
        enviados = [
            r for r in activas_lote
            if (len(r) > 22 and bool(r[22])) or (len(r) > 24 and r[24] is not None and str(r[24]).strip())
        ]
        if not enviados:
            return ""

        es_ent_lote = any(str(r[0] or "").strip().upper().startswith("ENT-") for r in activas_lote)
        dest_mail = ""
        fecha_mail = None
        cc_mail = "" if es_ent_lote else "recepcion@basculaspesa.com.mx"

        for r in enviados:
            if not dest_mail and len(r) > 23 and r[23] and str(r[23]).strip():
                dest_mail = str(r[23]).strip()
            if len(r) > 24 and r[24] is not None and str(r[24]).strip():
                fecha_mail = r[24]
            if len(r) > 30 and r[30] and str(r[30]).strip():
                cc_mail = str(r[30]).strip()

        if not dest_mail:
            for r in activas_lote:
                if len(r) > 23 and r[23] and str(r[23]).strip():
                    dest_mail = str(r[23]).strip()
                    break

        base_txt = formatear_info_envio_correo({
            "folio_os": str(activas_lote[0][0] or "") if activas_lote else "",
            "es_entrenamiento": es_ent_lote,
            "correo_enviado": True,
            "correo_destino": dest_mail,
            "fecha_envio_correo": fecha_mail,
            "correo_cc": cc_mail,
        })
        if not base_txt:
            return ""
        if len(enviados) < len(activas_lote):
            return base_txt.replace("Enviado", f"Enviado ({len(enviados)}/{len(activas_lote)} OS)", 1)
        return base_txt

    def _build_folio_cell_widget(
        self,
        folio_base: str,
        specs_str: str = "",
        numero_cca: str = "",
        numero_dve: str = "",
        is_batch_parent: bool = False,
        total_lote: int = 0,
        info_correo: str = "",
        badge_lote_custom: str = "",
        is_cancelled: bool = False,
    ) -> tuple[QWidget, str]:
        """
        Construye el QWidget estructurado en hasta 3 niveles para la celda FOLIO OS:
          1) Fila superior (QHBoxLayout): Folio en negrita (#111827) + píldoras CCA y/o DVE + addStretch()
          2) Fila media (QLabel con setWordWrap(True)): Marca · Modelo · SN · ID · Ubicación sin truncar.
          3) Fila inferior (QLabel verde suave con setWordWrap(True)):
             'Enviado el DD/MM/YYYY HH:mm a: correo@cliente.com (CC: recepcion@basculaspesa.com.mx)'
        """
        cell_widget = QWidget()
        cell_widget.setObjectName("dash_folio_cell")
        cell_widget.setStyleSheet("QWidget#dash_folio_cell { background: transparent; border: none; }")
        v_lay = QVBoxLayout(cell_widget)
        v_lay.setContentsMargins(6, 4, 6, 4)
        v_lay.setSpacing(3)

        # 1. Fila superior: Folio + Badges CCA / DVE
        top_lay = QHBoxLayout()
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(5)

        lbl_folio = QLabel(folio_base)
        lbl_folio.setProperty("role", "muted" if is_cancelled else "subSectionTitle")
        lbl_folio.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top_lay.addWidget(lbl_folio)

        if str(folio_base or "").strip().upper().startswith("ENT-"):
            lbl_ent = QLabel("Entrenamiento")
            lbl_ent.setProperty("role", "chip")
            lbl_ent.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top_lay.addWidget(lbl_ent)

        if is_cancelled:
            lbl_canc = QLabel("Cancelada")
            lbl_canc.setProperty("role", "chip")
            lbl_canc.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top_lay.addWidget(lbl_canc)

        if is_batch_parent and (badge_lote_custom or total_lote > 1):
            lbl_cnt = QLabel(badge_lote_custom or f"{total_lote} OS")
            lbl_cnt.setProperty("role", "chip")
            lbl_cnt.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top_lay.addWidget(lbl_cnt)

        cca_txt = ""
        if numero_cca:
            cca_txt = numero_cca if numero_cca.upper().startswith("CCA") else f"CCA {numero_cca}"
            lbl_cca = QLabel(cca_txt)
            lbl_cca.setProperty("role", "chip")
            lbl_cca.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top_lay.addWidget(lbl_cca)

        dve_txt = ""
        if numero_dve:
            dve_txt = numero_dve if numero_dve.upper().startswith("DVE") else f"DVE {numero_dve}"
            lbl_dve = QLabel(dve_txt)
            lbl_dve.setProperty("role", "chip")
            lbl_dve.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top_lay.addWidget(lbl_dve)

        top_lay.addStretch()
        v_lay.addLayout(top_lay)

        # 2. Fila media: especificaciones completas del instrumento con word-wrap real
        if specs_str:
            lbl_datos = QLabel(specs_str)
            lbl_datos.setWordWrap(True)
            lbl_datos.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            lbl_datos.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            lbl_datos.setProperty("role", "muted")
            lbl_datos.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            v_lay.addWidget(lbl_datos)

        # 3. Fila inferior: auditoría y trazabilidad exacta de envío de correo (contenedor neutro minimalista)
        if info_correo:
            lbl_correo = QLabel(info_correo)
            lbl_correo.setWordWrap(True)
            lbl_correo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            lbl_correo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            lbl_correo.setProperty("role", "chip")
            lbl_correo.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            v_lay.addWidget(lbl_correo)

        partes_tt = [folio_base]
        if specs_str:
            partes_tt.append(specs_str)
        if cca_txt:
            partes_tt.append(cca_txt)
        if dve_txt:
            partes_tt.append(dve_txt)
        if info_correo:
            partes_tt.append(info_correo)
        texto_completo = "\n".join(partes_tt)
        cell_widget.setToolTip(texto_completo)
        return cell_widget, texto_completo

    def _calcular_y_aplicar_altura_item(self, item: QTreeWidgetItem, is_child: bool = False) -> None:
        """Calcula dinámicamente la altura necesaria para FOLIO OS (hasta 3 niveles), CLIENTE y SUCURSAL sin recortar texto."""
        if not item or not hasattr(self, "_table") or self._table is None:
            return
        specs = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_SPECS_TEXT) or "").strip()
        cca = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_CCA) or "").strip()
        dve = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_DVE) or "").strip()
        info_mail = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_EMAIL_INFO) or "").strip()
        suc = str(item.text(self._COL_SUCURSAL) or "").strip()
        cli = str(item.text(self._COL_CLIENTE) or "").strip()
        tec = str(item.text(self._COL_TECNICO) or "").strip()

        indent_px = self._table.indentation() if is_child else 0
        w_folio_col = max(205, self._table.columnWidth(self._COL_FOLIO))
        w_folio_text = max(165, w_folio_col - indent_px - 20)

        h_specs_part = 0
        if specs:
            f_specs = QFont(self._table.font())
            f_specs.setPixelSize(11)
            fm_specs = QFontMetrics(f_specs)
            br_specs = fm_specs.boundingRect(QRect(0, 0, w_folio_text, 1000), Qt.TextFlag.TextWordWrap, specs)
            h_specs_part = br_specs.height() + 8

        h_mail_part = 0
        if info_mail:
            f_mail = QFont(self._table.font())
            f_mail.setPixelSize(11)
            f_mail.setBold(True)
            fm_mail = QFontMetrics(f_mail)
            w_mail_inner = max(150, w_folio_text - 16)
            br_mail = fm_mail.boundingRect(QRect(0, 0, w_mail_inner, 1000), Qt.TextFlag.TextWordWrap, info_mail)
            h_mail_part = br_mail.height() + 14

        if specs or info_mail:
            h_folio = 32 + h_specs_part + h_mail_part + 6
        elif cca or dve:
            h_folio = 56
        else:
            h_folio = 50

        f_cell = QFont(self._table.font())
        f_cell.setPixelSize(12)
        fm_cell = QFontMetrics(f_cell)

        def _h_col(txt: str, col_idx: int, min_w: int) -> int:
            if not txt:
                return 48
            cw = max(min_w, self._table.columnWidth(col_idx) - 20)
            br = fm_cell.boundingRect(QRect(0, 0, cw, 1000), Qt.TextFlag.TextWordWrap, txt)
            return br.height() + 18

        if self._table.isColumnHidden(self._COL_SUCURSAL):
            combined_cli = f"{cli}\n{suc}" if (cli and suc) else (cli or suc)
            h_suc = 48
            h_cli = _h_col(combined_cli, self._COL_CLIENTE, 130)
        else:
            h_suc = _h_col(suc, self._COL_SUCURSAL, 150)
            h_cli = _h_col(cli, self._COL_CLIENTE, 130)
        h_tec = _h_col(tec, self._COL_TECNICO, 90)

        if specs and info_mail:
            min_base = 88
        elif info_mail:
            min_base = 72
        elif specs or cca or dve:
            min_base = 64
        else:
            min_base = 58
        altura_final = max(min_base, h_folio, h_suc, h_cli, h_tec)

        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_ROW_HEIGHT, altura_final)
        item.setSizeHint(self._COL_FOLIO, QSize(w_folio_col, altura_final))
        item.setSizeHint(self._COL_SUCURSAL, QSize(max(180, self._table.columnWidth(self._COL_SUCURSAL)), altura_final))

        w_cell = self._table.itemWidget(item, self._COL_FOLIO)
        if w_cell is not None:
            w_cell.setMinimumHeight(altura_final - 4)

    def _refrescar_celda_folio_correo_vivo(
        self,
        item: QTreeWidgetItem,
        info_correo: str,
        is_child: bool = False,
    ) -> None:
        """Actualiza en vivo el Nivel 3 (trazabilidad de correo) pintado por FolioInstrumentoDelegate."""
        if not item or not hasattr(self, "_table") or self._table is None:
            return
        folio_base = str(
            item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO)
            or item.text(self._COL_FOLIO).split(" - ")[0]
        ).strip()
        specs_str = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_SPECS_TEXT) or "").strip()
        numero_cca = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_CCA) or "").strip()
        numero_dve = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_DVE) or "").strip()

        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_EMAIL_INFO, info_correo)
        partes_tt = [p for p in (folio_base, specs_str, numero_cca, numero_dve, info_correo) if p]
        item.setToolTip(self._COL_FOLIO, "\n".join(partes_tt))
        self._calcular_y_aplicar_altura_item(item, is_child=is_child)
        self._table.viewport().update()

    def _recalcular_alturas_filas(self) -> None:
        """Recalcula alturas dinámicas de todas las filas visibles (paginadas) sin parpadeo."""
        if not hasattr(self, "_table") or self._table is None:
            return
        self._table.setUpdatesEnabled(False)
        try:
            for i in range(self._table.topLevelItemCount()):
                p_item = self._table.topLevelItem(i)
                if not p_item:
                    continue
                self._calcular_y_aplicar_altura_item(p_item, is_child=False)
                if p_item.isExpanded():
                    for j in range(p_item.childCount()):
                        c_item = p_item.child(j)
                        if c_item and c_item.text(self._COL_FOLIO) != "__LAZY_BATCH__":
                            self._calcular_y_aplicar_altura_item(c_item, is_child=True)
            self._table.doItemsLayout()
        finally:
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_resize_debounce_timer") and self._resize_debounce_timer is not None:
            self._resize_debounce_timer.start()

    def _resolver_fechas_meta(self, folio: str, fallback_fecha: str = "") -> dict[str, Any]:
        fol_k = str(folio or "").strip()
        meta = self._fechas_meta.get(fol_k) or self._fechas_meta.get(fol_k.upper())
        if isinstance(meta, dict):
            return dict(meta)
        from services.control_recepcion_service import calcular_resumen_fechas, normalizar_fecha_iso
        fb_iso = normalizar_fecha_iso(fallback_fecha)
        res = calcular_resumen_fechas(fallback_fecha or None, None, fecha_servicio=fb_iso)
        return {
            "folio_os": fol_k,
            "creado_formato_at": res["creado_at"],
            "creado_por": "",
            "firmado_at": res["firmado_at"],
            "dias_diferencia": res["dias_diferencia"],
            "etiqueta_delta": res["etiqueta_delta"],
            "chip_corto": res["chip_corto"],
            "nivel_fecha": res["nivel"],
            "fecha_servicio": res.get("fecha_servicio"),
            "fecha_servicio_corta": res.get("fecha_servicio_corta"),
            "fecha_conclusion": res.get("fecha_conclusion"),
            "fecha_conclusion_corta": res.get("fecha_conclusion_corta"),
            "diferencia_dias_firma": res.get("diferencia_dias_firma"),
            "es_pendiente_firma": bool(res.get("es_pendiente_firma")),
        }

    def _resolver_fechas_meta_lote(self, grupo_ord: list, fallback_fecha: str = "") -> dict[str, Any]:
        from services.control_recepcion_service import (
            calcular_resumen_fechas,
            normalizar_fecha_iso,
            parsear_timestamp_mexico_naive,
        )
        cre_list = []
        fir_list = []
        serv_list = []
        conc_list = []
        por_list = []
        adj_por_list = []
        any_pend_firma = False
        desc_cands: list[tuple] = []
        tot_desc_sum = 0
        descargados_count = 0
        pdfs_count = 0
        for r in (grupo_ord or []):
            fol_r = str(r[0] or "").strip()
            if not self._is_row_cancelada(r) and self._check_real_has_pdf(fol_r, r):
                pdfs_count += 1
            if len(r) > 34 and r[34]:
                any_pend_firma = True
            m_r = self._fechas_meta.get(fol_r) or self._fechas_meta.get(fol_r.upper())
            if isinstance(m_r, dict):
                dt_c = parsear_timestamp_mexico_naive(m_r.get("creado_formato_at"))
                if dt_c is not None:
                    cre_list.append(dt_c)
                dt_f = parsear_timestamp_mexico_naive(m_r.get("firmado_at"))
                if dt_f is not None:
                    fir_list.append(dt_f)
                fs_r = normalizar_fecha_iso(m_r.get("fecha_servicio"))
                if fs_r:
                    serv_list.append(fs_r)
                dt_fc = parsear_timestamp_mexico_naive(m_r.get("fecha_conclusion") or m_r.get("firmado_at"))
                if dt_fc is not None:
                    conc_list.append(dt_fc)
                if m_r.get("creado_por"):
                    por_list.append(str(m_r["creado_por"]))
                if m_r.get("fecha_servicio_ajustada_por"):
                    adj_por_list.append(str(m_r["fecha_servicio_ajustada_por"]))
                if m_r.get("es_pendiente_firma"):
                    any_pend_firma = True
                if bool(m_r.get("fue_descargado") or m_r.get("descargado")):
                    descargados_count += 1
                    tot_desc_sum += int(m_r.get("total_descargas") or 1)
                    dt_d = parsear_timestamp_mexico_naive(m_r.get("ultimo_descargado_at"))
                    if dt_d is not None:
                        desc_cands.append((dt_d, str(m_r.get("ultimo_descargado_por") or "").strip()))
        cre_eff = min(cre_list) if cre_list else (fallback_fecha or None)
        fir_eff = max(fir_list) if fir_list else None
        serv_eff = min(serv_list) if serv_list else normalizar_fecha_iso(fallback_fecha)
        conc_eff = max(conc_list) if conc_list else fir_eff
        res = calcular_resumen_fechas(
            cre_eff,
            fir_eff,
            fecha_servicio=serv_eff,
            fecha_conclusion=conc_eff,
            pendiente_firma=(any_pend_firma and conc_eff is None),
            fecha_servicio_ajustada_por=adj_por_list[0] if adj_por_list else None,
        )
        ult_desc_at = None
        ult_desc_por = None
        if desc_cands:
            desc_cands.sort(key=lambda t: t[0], reverse=True)
            ult_desc_at = desc_cands[0][0].strftime("%Y-%m-%d %H:%M")
            ult_desc_por = desc_cands[0][1] or None
        fue_desc_lote = descargados_count > 0 or tot_desc_sum > 0
        return {
            "folio_os": "",
            "creado_formato_at": res["creado_at"],
            "creado_por": por_list[0] if por_list else "",
            "firmado_at": res["firmado_at"],
            "dias_diferencia": res["dias_diferencia"],
            "etiqueta_delta": res["etiqueta_delta"],
            "chip_corto": res["chip_corto"],
            "nivel_fecha": res["nivel"],
            "fecha_servicio": res.get("fecha_servicio"),
            "fecha_servicio_corta": res.get("fecha_servicio_corta"),
            "fecha_conclusion": res.get("fecha_conclusion"),
            "fecha_conclusion_corta": res.get("fecha_conclusion_corta"),
            "diferencia_dias_firma": res.get("diferencia_dias_firma"),
            "es_pendiente_firma": bool(res.get("es_pendiente_firma")),
            "fecha_servicio_ajustada_por": res.get("fecha_servicio_ajustada_por"),
            "fue_descargado": fue_desc_lote,
            "descargado": fue_desc_lote,
            "ultimo_descargado_at": ult_desc_at,
            "ultimo_descargado_por": ult_desc_por,
            "total_descargas": tot_desc_sum,
            "is_batch": True,
            "descargados_count": descargados_count,
            "pdfs_count": pdfs_count,
        }

    def _populate_tree_item(
        self,
        item: QTreeWidgetItem,
        folio_text: str,
        fecha_str: str,
        cliente: str,
        sucursal: str,
        tecnico: str,
        servicio: str,
        modal_label: str,
        estado_label: str,
        sync_label: str,
        os_id,
        is_batch_parent: bool = False,
        sync_check_status: str = "ASIGNADA",
        raw_folio: str = "",
        specs_str: str = "",
        numero_cca: str = "",
        numero_dve: str = "",
        total_lote: int = 0,
        is_child: bool = False,
        info_correo: str = "",
        badge_lote_custom: str = "",
        is_cancelled: bool = False,
        cancel_tooltip: str = "",
        recaba_firma_nombre: str = "",
        firma_recabada_por: str = "",
        fechas_meta: Optional[dict] = None,
        has_pdf: bool = False,
    ) -> None:
        """Rellena un QTreeWidgetItem pintado 100% con QStyledItemDelegate (cero QWidgets en FOLIO OS)."""
        folio_base = (raw_folio or folio_text.split(" - ")[0]).strip()
        item.setText(self._COL_FOLIO, folio_text)
        item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole, os_id)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO, folio_base)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_SPECS_TEXT, specs_str)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_CCA, numero_cca)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_DVE, numero_dve)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_IS_BATCH, is_batch_parent)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_HAS_WIDGET, False)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_EMAIL_INFO, info_correo)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_TOTAL_LOTE, total_lote)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_BADGE_CUSTOM, badge_lote_custom)
        item.setData(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_IS_CANCELLED, is_cancelled)

        partes_tt = [p for p in (folio_base, specs_str, numero_cca, numero_dve, info_correo, cancel_tooltip) if p]
        item.setToolTip(self._COL_FOLIO, "\n".join(partes_tt))

        # Col 2-5: datos comunes + deduplicación de sucursal repetida ("X — X" -> "X")
        suc_clean = str(sucursal or "").strip()
        if " — " in suc_clean:
            p_suc = [s.strip() for s in suc_clean.split(" — ") if s.strip()]
            if len(p_suc) == 2 and p_suc[0].lower() == p_suc[1].lower():
                suc_clean = p_suc[0]
        from ui.theme import PALETTE as _P
        item.setText(self._COL_FECHA,    fecha_str)
        item.setForeground(self._COL_FECHA, QBrush(QColor(_P["text_secondary"])))
        meta_f = dict(fechas_meta) if isinstance(fechas_meta, dict) else self._resolver_fechas_meta(folio_base, fecha_str)
        item.setData(self._COL_FECHA, FechasTrazabilidadDelegate.ROLE_FECHAS_META, meta_f)
        serv_tt = str(meta_f.get("fecha_servicio") or fecha_str or "—")
        conc_tt = str(meta_f.get("fecha_conclusion") or meta_f.get("firmado_at") or "").strip()
        if not conc_tt:
            conc_tt = "Pendiente de firma" if meta_f.get("es_pendiente_firma") else "Sin firmar"
        cre_tt = str(meta_f.get("creado_formato_at") or fecha_str or "—")
        por_tt = str(meta_f.get("creado_por") or "").strip()
        del_tt = str(meta_f.get("etiqueta_delta") or "").strip()
        adj_por = str(meta_f.get("fecha_servicio_ajustada_por") or "").strip()
        adj_mot = str(meta_f.get("fecha_servicio_motivo_ajuste") or "").strip()
        tt_lines = [
            f"Fecha de Servicio: {serv_tt}",
            f"Fecha de Conclusión: {conc_tt}",
            f"Creación formato: {cre_tt}" + (f" (por {por_tt})" if por_tt else ""),
        ]
        if del_tt:
            tt_lines.append(f"Diferencia firma: {del_tt}")
        if adj_por:
            tt_lines.append(f"Ajustada por {adj_por}" + (f" · {adj_mot}" if adj_mot else ""))
        item.setToolTip(self._COL_FECHA, "\n".join(tt_lines))
        item.setText(self._COL_CLIENTE,  cliente)
        item.setToolTip(self._COL_CLIENTE, cliente)
        item.setText(self._COL_SUCURSAL, suc_clean)
        item.setToolTip(self._COL_SUCURSAL, suc_clean)

        tec_clean = str(tecnico or "--").strip()
        recaba_clean = str(recaba_firma_nombre or "").strip()
        recabada_clean = str(firma_recabada_por or "").strip()
        if recaba_clean:
            tec_display = f"{tec_clean}\nRecaba firma: {recaba_clean}"
            tec_tt = f"Técnico responsable: {tec_clean}\nRecaba firma del cliente: {recaba_clean}"
        else:
            tec_display = tec_clean
            tec_tt = f"Técnico responsable: {tec_clean}"
        if recabada_clean:
            tec_tt += f"\nFirma recabada por: {recabada_clean}"
        item.setText(self._COL_TECNICO, tec_display)
        item.setToolTip(self._COL_TECNICO, tec_tt)

        # Col 6-9: badges (texto para el delegate)
        # Col 6: TIPO SERVICIO homologado (CCA + DVE / DVE + Ajuste / CCA + Ajuste / Ajuste)
        folio_clean = folio_base.replace("▸ LOTE ", "").strip()
        srv_clean = str(servicio or "").strip()
        if is_batch_parent and ("MIXTO" in folio_text.upper() or "LOTE MIXTO" in folio_base.upper()):
            item.setText(self._COL_SERVICIO, srv_clean or "Lote Mixto")
            item.setToolTip(
                self._COL_SERVICIO,
                f"Lote Mixto Multi-Documento\n{srv_clean or 'Documentos combinados'}\n{badge_lote_custom or ''}".strip(),
            )
        elif folio_clean.startswith("LP-") or "LP-" in folio_text:
            servicio = "Levantamiento de Proyecto"
            item.setText(self._COL_SERVICIO, servicio)
        elif folio_clean.startswith("LV-") or "LV-" in folio_text:
            servicio = "Levantamiento Metrológico"
            item.setText(self._COL_SERVICIO, servicio)
        elif (
            folio_clean.startswith("OSOI-")
            or "OSOI-" in folio_text
            or srv_clean in ("Revisión Indicadores", "OSOI", "Revisión de Indicador(es)", "Observaciones Indicadores")
        ):
            servicio = "Revisión Indicadores"
            item.setText(self._COL_SERVICIO, servicio)
            item.setToolTip(
                self._COL_SERVICIO,
                "Formato Oficial de Revisión de Indicador(es) (OSOI)\nAsignado: Revisión Indicadores",
            )
        elif (
            folio_clean.startswith("OSOCS-")
            or "OSOCS-" in folio_text
            or srv_clean in ("Revisión Caja Sumadora", "OSOCS", "Revisión de Caja Sumadora(s)", "Observaciones Caja Sumadora")
        ):
            servicio = "Revisión Caja Sumadora"
            item.setText(self._COL_SERVICIO, servicio)
            item.setToolTip(
                self._COL_SERVICIO,
                "Formato Oficial de Revisión de Caja Sumadora(s) (OSOCS)\nAsignado: Revisión Caja Sumadora",
            )
        elif (
            folio_clean.startswith("OSOCC-")
            or "OSOCC-" in folio_text
            or srv_clean in (
                "Observaciones Celda",
                "OSOCC",
                "Observaciones Celda (OSOCC)",
                "Formato de Diagnóstico y Revisión de Celda de Carga",
                "Formato de Diagnóstico y Revisión de Celda de Carga (OSOCC)",
            )
        ):
            servicio = "Observaciones Celda"
            item.setText(self._COL_SERVICIO, servicio)
            item.setToolTip(
                self._COL_SERVICIO,
                "Formato de Diagnóstico y Revisión de Celda de Carga (OSOCC)\nAsignado: Observaciones Celda",
            )
        elif (
            folio_clean.startswith("OSOB-")
            or "OSOB-" in folio_text
            or srv_clean in (
                "Observaciones",
                "OSOB",
                "Observaciones (OSOB)",
                "Formato de Inspección y Revisión de Básculas",
                "Inspección y Revisión de Básculas (OSOB)",
            )
        ):
            servicio = "Observaciones"
            item.setText(self._COL_SERVICIO, servicio)
            item.setToolTip(
                self._COL_SERVICIO,
                "Formato de Inspección y Revisión de Básculas (OSOB)\nAsignado: Observaciones",
            )
        elif folio_clean.startswith("RMA-") or "RMA-" in folio_text:
            servicio = "Remisión de Material"
            item.setText(self._COL_SERVICIO, servicio)
        elif folio_clean.startswith("RE-") or "RE-" in folio_text:
            servicio = "Revisión de Báscula"
            item.setText(self._COL_SERVICIO, servicio)
        else:
            try:
                from services.tipo_servicio_rules import etiqueta_corta, etiqueta_larga
                _folio_ref = "" if is_batch_parent else folio_base
                item.setText(self._COL_SERVICIO, etiqueta_corta(servicio, folio=_folio_ref))
                item.setToolTip(
                    self._COL_SERVICIO,
                    f"{etiqueta_larga(servicio, folio=_folio_ref)}\nAsignado: {servicio or '—'}",
                )
            except Exception:
                item.setText(self._COL_SERVICIO, servicio)
        item.setText(self._COL_MODAL,    modal_label)
        item.setText(self._COL_ESTADO,   estado_label)
        if cancel_tooltip:
            item.setToolTip(self._COL_ESTADO, cancel_tooltip)
        if is_cancelled:
            from ui.theme import PALETTE as _P
            muted_brush = QBrush(QColor(_P["text_tertiary"]))
            for _mc in (self._COL_FECHA, self._COL_CLIENTE, self._COL_SUCURSAL, self._COL_TECNICO):
                item.setForeground(_mc, muted_brush)

        # Col 9: badge SYNC tipo WhatsApp
        check_val = sync_check_status or sync_label or "ASIGNADA"
        item.setText(self._COL_SYNC, check_val)
        item.setData(self._COL_SYNC, Qt.ItemDataRole.UserRole, check_val)
        item.setData(self._COL_SYNC, Qt.ItemDataRole.DisplayRole, check_val)
        item.setToolTip(self._COL_SYNC, self._get_sync_check_tooltip(check_val))

        # Col 10: píldora ✓ Descargado / Sin descargar
        self._aplicar_celda_descarga(item, meta_f, bool(has_pdf), is_batch=is_batch_parent)

        # Sin fondo hardcoded en item: hereda la superficie del tema activo (#FFFFFF en Claro / #1C1C1E en Oscuro)

    @staticmethod
    def _extraer_consecutivo(folio: str) -> int | None:
        m = re.search(r'-(\d+)$', str(folio or '').strip())
        return int(m.group(1)) if m else None

    def _fill_table_rows(self, rows: list) -> None:
        """Inserta items en el QTreeWidget agrupando por id_lote."""
        def _extraer_consecutivo(folio: str) -> int | None:
            m = re.search(r'-(\d+)$', str(folio or '').strip())
            return int(m.group(1)) if m else None

        if not isinstance(rows, list):
            print(f"ADVERTENCIA: rows no es una lista, es {type(rows)}. Intentando extraer datos...")
            if isinstance(rows, dict):
                rows = rows.get('registros') or rows.get('ordenes') or rows.get('data') or []
            else:
                rows = []

        if not rows:
            print("ADVERTENCIA: La lista de rows para la tabla esta vacia.")

        # ── Desactivar redraws y sorting durante inserción masiva (cero freeze) ──
        was_sorting = self._table.isSortingEnabled()
        self._table.setSortingEnabled(False)
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.clear()
            self._table.setHeaderLabels([
                "", "FOLIO OS", "FECHAS", "CLIENTE", "SUCURSAL / PLANTA",
                "TÉCNICO", "TIPO SERVICIO", "MODALIDAD", "ESTATUS", "SYNC", "DESCARGA", "ACCIONES"
            ])

            # ── DEDUPLICACIÓN: un solo registro por folio_os ──────────────────
            _seen_folios: dict = {}
            for _r in rows:
                _folio_key = str(_r[0] or "").strip()
                if _folio_key:
                    _seen_folios[_folio_key] = _r
            rows = list(_seen_folios.values()) if _seen_folios else rows

            # ── Agrupar filas estrictamente por id_lote explícito (BD) ───────
            from collections import OrderedDict

            lote_groups: OrderedDict[str, list] = OrderedDict()
            singles: list = []

            for row in rows:
                id_lote = row[9] if len(row) > 9 else None
                id_lote_str = str(id_lote).strip() if id_lote is not None else ""
                if id_lote_str and id_lote_str.lower() not in ("none", "null", ""):
                    lote_groups.setdefault(id_lote_str, []).append(row)
                else:
                    singles.append(row)

            all_groups: OrderedDict[str, list] = OrderedDict()
            for _lkey, _lrows in lote_groups.items():
                if len(_lrows) > 1:
                    all_groups[_lkey] = _lrows
                else:
                    singles.extend(_lrows)

            def _make_chk(folios, os_ids, is_batch=False, pdf_flags=None):
                w = QWidget()
                w.setObjectName("dash_chk_cell")
                w.setStyleSheet("QWidget#dash_chk_cell { background: transparent; border: none; }")
                hl = QHBoxLayout(w); hl.setContentsMargins(0, 0, 0, 0)
                hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                c = QCheckBox()
                c.setProperty("folio",       folios[0] if folios else "")
                c.setProperty("os_id",       os_ids[0] if os_ids else None)
                c.setProperty("all_folios",  folios)
                c.setProperty("all_os_ids",  os_ids)
                c.setProperty("is_batch",    is_batch)
                if pdf_flags is None:
                    pdf_flags = [False] * len(folios)
                c.setProperty("pdf_flags",   pdf_flags)
                c.setProperty("has_pdf",     any(pdf_flags))
                c.stateChanged.connect(self._on_row_checkbox_changed)
                hl.addWidget(c)
                return w, c

            self._make_chk_fn = _make_chk

            # ── Paginación real SIEMPRE (máx. 35 registros/página incluso buscando) ──
            top_entries: list[tuple[str, object]] = (
                [("batch", (lid, grp)) for lid, grp in all_groups.items() if grp]
                + [("single", r) for r in singles]
            )
            search_active = (
                self._search_global.text().strip().lower()
                if hasattr(self, "_search_global") and self._search_global is not None
                else ""
            )
            filtered_entries = self._filter_top_entries_by_search(top_entries, search_active)
            _total_top = len(filtered_entries)
            _total_os_visibles = sum(
                len(payload[1]) if kind == "batch" else 1
                for kind, payload in filtered_entries
            )
            _page_size = 35
            self._page_size = _page_size
            self._total_pages = max(1, (_total_top + _page_size - 1) // _page_size)
            self._current_page = max(1, min(int(getattr(self, "_current_page", 1) or 1), self._total_pages))

            start_idx = (self._current_page - 1) * _page_size
            visible_entries = filtered_entries[start_idx:start_idx + _page_size]

            if hasattr(self, "_btn_cargar_mas"):
                self._btn_cargar_mas.setVisible(False)
            if hasattr(self, "_btn_mostrar_todos"):
                self._btn_mostrar_todos.setVisible(False)
            if hasattr(self, "_lbl_page_summary"):
                if _total_top == 0:
                    self._lbl_page_summary.setText(
                        "Sin coincidencias en el periodo" if search_active else "Sin registros en el periodo"
                    )
                else:
                    self._lbl_page_summary.setText(
                        f"Mostrando {start_idx + 1}–{start_idx + len(visible_entries)} de {_total_top} grupos/órdenes ({_total_os_visibles} OS)"
                    )
            if hasattr(self, "_lbl_page_info"):
                self._lbl_page_info.setText(f"Página {self._current_page} de {self._total_pages}")
            if hasattr(self, "_btn_page_prev"):
                self._btn_page_prev.setEnabled(self._current_page > 1)
            if hasattr(self, "_btn_page_next"):
                self._btn_page_next.setEnabled(self._current_page < self._total_pages)

            for kind, payload in visible_entries:
                if kind == "batch":
                    lote_id, group = payload
                    try:
                        from services.lote_format import DOC_PREFIX_ORDER, extraer_prefijo_folio, formatear_resumen_lote
                        _rank_lote = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
                        grupo_ord = sorted(
                            group,
                            key=lambda r: (
                                _rank_lote.get(extraer_prefijo_folio(str(r[0] or ""))[0], 99),
                                _extraer_consecutivo(str(r[0] or "")) or 0,
                                str(r[0] or ""),
                            ),
                        )
                        f_ini = str(grupo_ord[0][0] or "")
                        f_fin = str(grupo_ord[-1][0] or "")
                        total_os = len(grupo_ord)

                        rep = grupo_ord[0]
                        fecha_str    = self._fmt_fecha(str(rep[1] or ""))
                        cliente      = str(rep[2] or "--")
                        sucursal     = str(rep[3] or "")
                        tecnico      = str(rep[4] or "--")
                        servicio     = str(rep[5] or "--")
                        modalidad    = str(rep[6] or "FISICO")
                        estado       = str(rep[7] or "Proceso")
                        os_id        = rep[8] if len(rep) > 8 else None
                        sync_status  = str(rep[11]) if len(rep) > 11 and rep[11] else "SYNCED"
                        sync_check   = str(rep[13]) if len(rep) > 13 and rep[13] else "ASIGNADA"
                        recaba_lote  = next((str(r[36]).strip() for r in grupo_ord if len(r) > 36 and r[36]), "")
                        pend_firma_lote = any(
                            (len(r) > 34 and bool(r[34])) or "PENDIENTE_FIRMA" in str(r[7] or "").upper()
                            for r in grupo_ord
                        )

                        res_lote = formatear_resumen_lote(
                            [str(r[0] or "") for r in grupo_ord],
                            servicios=[str(r[5] or "") for r in grupo_ord],
                            modalidad=modalidad,
                        )
                        if res_lote.get("es_lote_mixto"):
                            texto_folio = f"▸ {res_lote['etiqueta_lote']}"
                            servicio = res_lote.get("servicio_resumen") or servicio
                            modal_label = modalidad.capitalize() + " (Lote Mixto)"
                        else:
                            texto_folio = f"▸ LOTE {f_ini} al {f_fin}" if total_os > 1 else f"▸ {f_ini}"
                            modal_label = modalidad.capitalize() + " (Lote)"

                        activas_grupo = [r for r in grupo_ord if not self._is_row_cancelada(r)]
                        canceladas_grupo = [r for r in grupo_ord if self._is_row_cancelada(r)]
                        cerradas_activas = [
                            r for r in activas_grupo
                            if self._is_estado_cerrado(str(r[7] or "")) or self._check_real_has_pdf(str(r[0] or ""), r)
                        ]
                        if len(canceladas_grupo) > 0:
                            _suf_c = "cancelada" if len(canceladas_grupo) == 1 else "canceladas"
                            badge_lote_str = f"{len(cerradas_activas)}/{len(activas_grupo)} activas ({len(canceladas_grupo)} {_suf_c})"
                        elif res_lote.get("es_lote_mixto"):
                            badge_lote_str = f"{total_os} Mixto · {res_lote.get('desglose_tipos', '')}".strip(" ·")
                        else:
                            _pref_0 = extraer_prefijo_folio(f_ini)[0] or "OS"
                            badge_lote_str = f"{total_os} {_pref_0}"

                        if not activas_grupo:
                            estado = "Cancelada"
                            estado_label = "Cancelada"
                        elif len(cerradas_activas) == len(activas_grupo):
                            estado = "Cerrado"
                            estado_label = "Cerrado"
                        elif pend_firma_lote:
                            estado = "PENDIENTE_FIRMA"
                            estado_label = "Pendiente de Firma"
                        else:
                            estado = "Proceso"
                            estado_label = self._estado_label(estado)
                        sync_label = self._get_sync_label(estado, sync_status)

                        lote_info_mail = self._extraer_info_correo_lote(grupo_ord)
                        lote_has_any_pdf = any(self._check_real_has_pdf(str(r[0] or ""), r) for r in activas_grupo)
                        parent_item = QTreeWidgetItem(self._table)
                        self._populate_tree_item(
                            parent_item, texto_folio, fecha_str, cliente, sucursal,
                            tecnico, servicio, modal_label, estado_label, sync_label, os_id,
                            is_batch_parent=True, sync_check_status=sync_check,
                            raw_folio=texto_folio,
                            total_lote=total_os,
                            is_child=False,
                            info_correo=lote_info_mail,
                            badge_lote_custom=badge_lote_str,
                            is_cancelled=(len(activas_grupo) == 0),
                            recaba_firma_nombre=recaba_lote,
                            fechas_meta=self._resolver_fechas_meta_lote(grupo_ord, str(rep[1] or "")),
                            has_pdf=lote_has_any_pdf,
                        )
                        self._calcular_y_aplicar_altura_item(parent_item, is_child=False)

                        folios_todos_lote = [str(r[0]) for r in grupo_ord if r[0]]
                        ids_todos_lote = [r[8] for r in grupo_ord if len(r) > 8 and r[8]]
                        folios_lote = [str(r[0]) for r in activas_grupo if r[0]]
                        ids_lote = [r[8] for r in activas_grupo if len(r) > 8 and r[8]]
                        flags_lote = [self._check_real_has_pdf(r[0], r) for r in activas_grupo]
                        chk_p, _chk_box_p = _make_chk(folios_lote, ids_lote, is_batch=True, pdf_flags=flags_lote)
                        if not activas_grupo:
                            _chk_box_p.setEnabled(False)
                        self._table.setItemWidget(parent_item, self._COL_CHK, chk_p)

                        consecs = [_extraer_consecutivo(f) for f in folios_todos_lote if _extraer_consecutivo(f) is not None]
                        min_c = min(consecs) if consecs else None
                        max_c = max(consecs) if consecs else None
                        parent_item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 1, folios_todos_lote)
                        parent_item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 2, (min_c, max_c))
                        # Lazy hydration: los hijos del lote solo se construyen al expandir ▸
                        parent_item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 20, grupo_ord)
                        parent_item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 21, False)

                        acts_p = self._build_action_cell_lote(
                            lote_id=lote_id, all_os_ids=ids_todos_lote, all_folios=folios_lote,
                            folio_inicio=f_ini, folio_fin=f_fin,
                            modalidad=modalidad, estado=estado, sync_status=sync_status,
                            parent_item=parent_item,
                            grupo_ord=activas_grupo,
                        )
                        self._set_action_cell(parent_item, acts_p)

                        # Placeholder ligero para que Qt muestre el botón ▸ de expansión
                        placeholder = QTreeWidgetItem(parent_item)
                        placeholder.setText(self._COL_FOLIO, "__LAZY_BATCH__")
                        parent_item.setExpanded(False)
                    except Exception as e_lote:
                        logger.warning("Error procesando lote %s: %s", lote_id, e_lote)
                        continue
                else:
                    row = payload
                    try:
                        self._insert_single_or_child_row(row, parent=None)
                    except Exception as err_fila:
                        logger.warning("Error procesando registro individual: %s", err_fila)
                        continue

        except Exception as e_full:
            import traceback
            print("ERROR CRITICO LLENANDO TABLA DASHBOARD:")
            traceback.print_exc()
        finally:
            self._table.blockSignals(False)
            self._table.setSortingEnabled(was_sorting)
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()
            self._place_header_checkbox(self._table)
            self._update_download_zip_btn()

    def _insert_single_or_child_row(self, row, parent: Optional[QTreeWidgetItem] = None) -> QTreeWidgetItem:
        """Construye una fila individual o hija de lote (sin QWidgets en FOLIO OS)."""
        is_child = parent is not None
        folio        = str(row[0] or "")
        fecha_str    = self._fmt_fecha(str(row[1] or ""))
        cliente      = str(row[2] or "--")
        sucursal     = str(row[3] or "")
        tecnico      = str(row[4] or "--")
        servicio     = str(row[5] or "--")
        modalidad    = str(row[6] or "FISICO")
        estado       = str(row[7] or "--")
        os_id        = row[8] if len(row) > 8 else None
        tiene_adj    = row[10] if len(row) > 10 else False
        sync_status  = str(row[11]) if len(row) > 11 and row[11] else "SYNCED"
        sync_check   = str(row[13]) if len(row) > 13 and row[13] else "ASIGNADA"
        pend_firma   = bool(row[34]) if len(row) > 34 and row[34] is not None else False
        recaba_nom   = str(row[36] or "").strip() if len(row) > 36 and row[36] is not None else ""
        recabada_por = str(row[37] or "").strip() if len(row) > 37 and row[37] is not None else ""
        modal_label  = modalidad.capitalize()

        is_canc = self._is_row_cancelada(row)
        has_real_pdf = False if is_canc else self._check_real_has_pdf(folio, row)
        has_med      = self._check_has_mediciones(row[17] if len(row) > 17 else None)
        mot_c, por_c, fcanc_c = self._extraer_motivo_cancelacion_row(row)

        etiqueta_comp, specs_ind, num_cca, num_dve, info_mail_ind = self._extraer_orden_meta_de_row(row)
        canc_tt = ""
        if is_canc:
            estado_label = "No utilizada"
            _m_ind = mot_c or "Sin motivo registrado"
            specs_ind = f"No utilizada · Motivo: {_m_ind}" + (f" · Por: {por_c}" if por_c else "")
            canc_tt = f"Orden no utilizada\nMotivo: {_m_ind}"
            if por_c:
                canc_tt += f"\nRegistrado por: {por_c}"
            if fcanc_c:
                canc_tt += f"\nFecha: {fcanc_c[:16]}"
        elif pend_firma or str(estado or "").strip().upper() == "PENDIENTE_FIRMA":
            estado_label = "Pendiente de Firma"
        else:
            is_tablet = ("digital" in modalidad.lower() or sync_check in ("SUBIDA_SERVIDOR", "AUDITADA_ADMIN", "RECIBIDA_TABLET"))
            if is_tablet and not has_real_pdf and not has_med:
                estado_label = "Pendiente de Formato"
            else:
                estado_label = self._estado_label(estado)

        sync_label = self._get_sync_label(estado, sync_status)

        item = QTreeWidgetItem(parent if is_child else self._table)
        self._populate_tree_item(
            item, etiqueta_comp, fecha_str, cliente, sucursal,
            tecnico, servicio, modal_label, estado_label, sync_label, os_id,
            sync_check_status=sync_check,
            raw_folio=folio,
            specs_str=specs_ind,
            numero_cca=num_cca,
            numero_dve=num_dve,
            is_child=is_child,
            info_correo="" if is_canc else info_mail_ind,
            is_cancelled=is_canc,
            cancel_tooltip=canc_tt,
            recaba_firma_nombre=recaba_nom,
            firma_recabada_por=recabada_por,
            fechas_meta=self._resolver_fechas_meta(folio, str(row[1] or "")),
            has_pdf=has_real_pdf,
        )
        self._calcular_y_aplicar_altura_item(item, is_child=is_child)

        make_chk = getattr(self, "_make_chk_fn", None)
        if make_chk:
            chk_w, _chk_box = make_chk([folio], [os_id], is_batch=False, pdf_flags=[has_real_pdf])
            if is_canc:
                _chk_box.setEnabled(False)
            self._table.setItemWidget(item, self._COL_CHK, chk_w)

        acts = self._build_action_cell(
            folio=folio, estado="CANCELADA" if is_canc else ("PENDIENTE_FIRMA" if pend_firma else estado),
            os_id=os_id, tiene_adjunto=bool(tiene_adj), sync_status=sync_status, row_data=row,
        )
        self._set_action_cell(item, acts)
        return item

    def _on_batch_item_expanded(self, parent_item: QTreeWidgetItem) -> None:
        """Hidrata bajo demanda las filas hijas de un lote al expandirlo (0 ms al cargar tabla)."""
        if not parent_item:
            return
        already_hydrated = bool(parent_item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 21))
        if already_hydrated:
            return
        grupo_ord = parent_item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 20)
        if not grupo_ord:
            return
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            while parent_item.childCount() > 0:
                parent_item.takeChild(0)
            for row in grupo_ord:
                self._insert_single_or_child_row(row, parent=parent_item)
            parent_item.setData(self._COL_FOLIO, Qt.ItemDataRole.UserRole + 21, True)
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()


    def _open_pdf_lote(
        self, folio_inicio: str, folio_fin: str, all_folios: list
    ) -> None:
        """
        Abre el PDF de un lote descargándolo directamente desde Render vía HTTP GET
        o recuperándolo de la base de datos / almacenamiento local.
        """
        fi = folio_inicio.strip()
        ff = folio_fin.strip()

        # 0. Compilar dinámicamente todos los PDFs individuales del lote si están disponibles en BD / disco
        try:
            import io
            import tempfile
            import pathlib
            import subprocess
            import sys
            from pypdf import PdfReader, PdfWriter
            writer = PdfWriter()
            added_any = False
            for fol in all_folios:
                fol_clean = str(fol).strip()
                raw_bytes = self._fetch_pdf_bytes_for_os(None, fol_clean)
                if raw_bytes and len(raw_bytes) > 500:
                    reader = PdfReader(io.BytesIO(raw_bytes))
                    for pg in reader.pages:
                        writer.add_page(pg)
                    added_any = True
            if added_any:
                temp_dir = pathlib.Path(tempfile.gettempdir()) / "Pesa_PDFs"
                temp_dir.mkdir(parents=True, exist_ok=True)
                lote_pdf_path = temp_dir / f"{fi}_al_{ff}.pdf"
                with open(lote_pdf_path, "wb") as fh:
                    writer.write(fh)
                if sys.platform == "win32":
                    os.startfile(str(lote_pdf_path))
                elif sys.platform == "darwin":
                    subprocess.run(["open", str(lote_pdf_path)], check=False)
                else:
                    subprocess.run(["xdg-open", str(lote_pdf_path)], check=False)
                return
        except Exception as exc_merge:
            logger.debug("No se pudo compilar PDF combinado del lote %s..%s: %s", fi, ff, exc_merge)

        # 1. Intentar descargar/abrir archivo combinado de lote
        lote_cand = f"{fi}_al_{ff}"
        if self._download_and_open_pdf_from_render(lote_cand):
            return

        # 2. Intentar descargar el lote por folio inicial con sufijo lote
        if self._download_and_open_pdf_from_render(f"{fi}_lote"):
            return

        # 3. Intentar cada folio individual disponible en orden
        for fol in all_folios:
            fol_clean = str(fol).strip()
            if self._download_and_open_pdf_from_render(fol_clean):
                return

        # 4. Si ninguno se encontró
        QMessageBox.warning(
            self, "Archivo no encontrado",
            f"No se encontró el PDF del lote:\n\n"
            f"  {fi} al {ff}\n\n"
            f"No está disponible en la nube (Render) ni en almacenamiento local.\n\n"
            f"Si el técnico ya cerró las órdenes desde la tablet,\n"
            f"pídele que sincronice (presione 'Sincronizar' en la tablet)."
        )

    def _build_action_cell_lote(
        self, lote_id: str, all_os_ids: list, all_folios: list,
        folio_inicio: str = "", folio_fin: str = "",
        modalidad: str = "FISICO",
        estado: str = "", sync_status: str = "",
        parent_item: "QTreeWidgetItem | None" = None,
        grupo_ord: list = None,
    ) -> QWidget:
        """
        Widget de acciones limpias para fila PADRE de lote:
        Solo 2 acciones principales visibles ([PDF] + [Enviar Lote / Lote Enviado])
        y un menú contextual discreto [⋯] para acciones secundarias (Modalidad, Reenviar, Eliminar).
        """
        container = QWidget()
        container.setObjectName("dash_action_cell")
        container.setStyleSheet("QWidget#dash_action_cell { background: transparent; border: none; }")
        lay = QHBoxLayout(container)
        lay.setContentsMargins(5, 0, 4, 0)
        lay.setSpacing(4)

        # 1. Acción primaria 1: [ PDF ]
        btn_pdf_lote = QPushButton("PDF")
        btn_pdf_lote.setObjectName("btn_action_pdf")
        btn_pdf_lote.setProperty("variant", "tableBtn")
        btn_pdf_lote.setFixedSize(48, 28)
        btn_pdf_lote.setCursor(Qt.CursorShape.PointingHandCursor)
        fi = folio_inicio or (all_folios[0] if all_folios else "")
        ff = folio_fin or (all_folios[-1] if all_folios else "")
        btn_pdf_lote.setToolTip(f"Abrir PDF compilado del lote ({fi} al {ff})")
        btn_pdf_lote.clicked.connect(
            lambda _c, _fi=fi, _ff=ff, _af=list(all_folios):
                self._open_pdf_lote(_fi, _ff, _af)
        )
        lay.addWidget(btn_pdf_lote)

        # 2. Acción primaria 2: [ Enviar Lote ] / [ Lote Enviado ]
        lote_email_enviado = bool(grupo_ord) and all(
            (bool(r[22]) if len(r) > 22 and r[22] is not None else False)
            or (len(r) > 24 and r[24] is not None and str(r[24]).strip())
            for r in grupo_ord
        )
        correo_lote = ""
        if grupo_ord:
            for r in grupo_ord:
                if len(r) > 23 and r[23] and str(r[23]).strip():
                    correo_lote = str(r[23]).strip()
                    break
        info_lote_tt = self._extraer_info_correo_lote(grupo_ord or [])

        btn_mail_lote = QPushButton("Lote Enviado" if lote_email_enviado else "Enviar Lote")
        btn_mail_lote.setObjectName("btn_action_mail_lote")
        btn_mail_lote.setProperty("variant", "tableBtn")
        btn_mail_lote.setFixedSize(104, 28)
        btn_mail_lote.setCursor(Qt.CursorShape.PointingHandCursor)
        if lote_email_enviado:
            es_ent_tt = any(str(f_it or "").strip().upper().startswith("ENT-") for f_it in (all_folios or []))
            cc_tt_line = "(Sin CC - Modo Entrenamiento)" if es_ent_tt else "CC: recepcion@basculaspesa.com.mx"
            tt_lote = (
                f"{info_lote_tt}\n(Clic para reenviar lote)"
                if info_lote_tt
                else f"Correo de lote enviado a: {correo_lote or 'Destinatario'}\n{cc_tt_line}\n(Clic para reenviar lote)"
            )
            btn_mail_lote.setToolTip(tt_lote)
        else:
            btn_mail_lote.setToolTip(
                f"Enviar lote por correo\nDestinatario: {correo_lote or 'Sin registrar'}"
            )
        btn_mail_lote.clicked.connect(
            lambda _, lid=lote_id, af=list(all_folios), em=correo_lote, env=lote_email_enviado, b=btn_mail_lote, pi=parent_item:
                self._on_click_email_lote(lid, af, em, env, b, parent_item=pi)
        )
        lay.addWidget(btn_mail_lote)

        # 3. Menú contextual discreto [ ⋯ ] con población lazy (aboutToShow)
        btn_more = _OverflowMenuButton() if _OverflowMenuButton else QPushButton("⋯")
        btn_more.setObjectName("btn_action_more")
        btn_more.setFixedSize(28, 28)
        btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        menu_more = QMenu(self)

        def _populate_lote_menu():
            menu_more.clear()
            is_digital = (str(modalidad).upper() == "DIGITAL")
            act_resend = QAction(
                "Reenviar correo del lote" if lote_email_enviado else "Enviar correo del lote",
                menu_more,
            )
            act_resend.triggered.connect(
                lambda _, lid=lote_id, af=list(all_folios), em=correo_lote, env=lote_email_enviado, b=btn_mail_lote, pi=parent_item:
                    self._on_click_email_lote(lid, af, em, env, b, parent_item=pi)
            )
            menu_more.addAction(act_resend)

            if self._is_admin_or_logistica() and str(estado or "").upper() not in ("CERRADO", "CANCELADA"):
                tec_orig = str(grupo_ord[0][4] or "") if grupo_ord and len(grupo_ord[0]) > 4 else ""
                rec_id_cur = grupo_ord[0][35] if grupo_ord and len(grupo_ord[0]) > 35 else None
                act_asig_firma = QAction("Asignar para recabar firma...", menu_more)
                act_asig_firma.triggered.connect(
                    lambda _c, lid=lote_id, lbl=f"Lote {folio_inicio} al {folio_fin}", to=tec_orig, rid=rec_id_cur:
                        self._asignar_para_recabar_firma(
                            folio=None, id_lote=lid, titulo=lbl,
                            tecnico_original=to, tecnico_recaba_actual_id=rid,
                        )
                )
                menu_more.addAction(act_asig_firma)

            menu_more.addSeparator()
            act_fisico = QAction("Cambiar lote a Físico (impresión)", menu_more)
            act_fisico.setEnabled(is_digital)
            act_fisico.triggered.connect(
                lambda _c, ids=list(all_os_ids), pi=parent_item:
                    self._cambiar_modalidad_lote(ids, "FISICO", None, pi)
            )
            menu_more.addAction(act_fisico)

            act_digital = QAction("Cambiar lote a Digital (tablet)", menu_more)
            act_digital.setEnabled(not is_digital)
            act_digital.triggered.connect(
                lambda _c, ids=list(all_os_ids), pi=parent_item:
                    self._cambiar_modalidad_lote(ids, "DIGITAL", None, pi)
            )
            menu_more.addAction(act_digital)

            if self._is_admin():
                menu_more.addSeparator()
                act_del = QAction("Eliminar lote completo", menu_more)
                act_del.triggered.connect(
                    lambda _checked, ids=list(all_os_ids), fols=list(all_folios):
                        self._confirm_delete_batch(ids, fols)
                )
                menu_more.addAction(act_del)

        menu_more.aboutToShow.connect(_populate_lote_menu)
        btn_more.setMenu(menu_more)
        lay.addWidget(btn_more)
        lay.addStretch()
        return container

    def _cambiar_modalidad_lote(
        self, os_ids: list, nueva_modalidad: str,
        btn_modal: "QPushButton | None", parent_item: "QTreeWidgetItem | None"
    ) -> None:
        """
        Actualiza la modalidad de todos los registros del lote en PostgreSQL
        y refresca la celda MODALIDAD del árbol en tiempo real con notificación toast.
        """
        if not os_ids or not _DEPS_OK or _db_pool is None:
            return
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE ordenes_servicio SET modalidad = %s WHERE id = ANY(%s)",
                    (nueva_modalidad, os_ids)
                )
            conn.commit()
            _db_pool.release_connection(conn)
            logger.info(
                "_cambiar_modalidad_lote: %d registros → %s",
                len(os_ids), nueva_modalidad
            )
        except Exception as exc:
            logger.error("Error cambiando modalidad: %s", exc)
            QMessageBox.critical(
                self, "Error",
                f"No se pudo cambiar la modalidad:\n{exc}"
            )
            return

        is_digital = (nueva_modalidad.upper() == "DIGITAL")
        new_label  = "Digital (Lote)" if is_digital else "Fisico (Lote)"

        if parent_item:
            parent_item.setText(self._COL_MODAL, new_label)
            for i in range(parent_item.childCount()):
                child = parent_item.child(i)
                child.setText(
                    self._COL_MODAL,
                    "Digital" if is_digital else "Fisico"
                )

        if _show_toast:
            _show_toast(self, f"Modalidad del lote actualizada a {'Digital' if is_digital else 'Físico'}.", level="success")
        else:
            lbl = QLabel(f"  Modalidad → {'Digital' if is_digital else 'Físico'} guardada  ", self)
            lbl.setStyleSheet(
                "background: #111827; color: #FFFFFF; border-radius: 6px; "
                "font-size: 12px; font-weight: 600; padding: 6px 12px;"
            )
            lbl.setWindowFlags(Qt.WindowType.ToolTip)
            lbl.move(self.mapToGlobal(self.rect().center()))
            lbl.show()
            QTimer.singleShot(2000, lbl.deleteLater)


    def _confirm_delete_batch(self, os_ids: list, folios: list) -> None:
        """Confirma y elimina todos los registros de un lote (con cascada).

        Estrategia resiliente:
        1. Intenta borrar por IDs numéricos (os_ids sin None).
        2. Si no hay IDs válidos (lotes físicos), borra por folio_os.
        3. Si folios también está vacío, intenta desglosar el rango del texto.
        """
        # ── 1. Resolver lista de folios ───────────────────────────────────────
        folios_limpios = [f for f in (folios or []) if f]

        # Fallback: desglosar rango "OS-26-631 al OS-26-638" si folios viene vacío
        if not folios_limpios and os_ids:
            # os_ids puede traer strings de folio en algunos contextos
            folios_limpios = [str(x) for x in os_ids if x and not str(x).isdigit()]

        # ── 2. Resolver IDs numéricos ─────────────────────────────────────────
        valid_ids = []
        for i in os_ids:
            try:
                valid_ids.append(int(i))
            except (TypeError, ValueError):
                pass  # None o strings de folio → ignorar para esta lista

        # ── 3. Verificar que tengamos algo con qué borrar ─────────────────────
        if not valid_ids and not folios_limpios:
            QMessageBox.warning(
                self, "Sin datos para eliminar",
                "No se encontraron IDs ni folios válidos para este lote.\n"
                "Intenta refrescar el dashboard (F5) y vuelve a intentarlo."
            )
            return

        n_items = len(folios_limpios) or len(valid_ids)
        modo    = "folios" if folios_limpios else f"{len(valid_ids)} ID(s)"
        label_f = f"{folios_limpios[0]} … {folios_limpios[-1]}" if folios_limpios else str(valid_ids[:3])

        # ── 4. Diálogo de confirmación ────────────────────────────────────────
        msg = QMessageBox(self)
        msg.setWindowTitle("âš ï¸  Eliminar Lote")
        msg.setText(
            f"¿Eliminar el lote completo ({n_items} formato(s)) de forma definitiva?\n\n"
            f"Folios: {label_f}\n\n"
            "Esta acción es IRREVERSIBLE."
        )
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        )
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        msg.setIcon(QMessageBox.Icon.Warning)
        if msg.exec() != QMessageBox.StandardButton.Yes:
            return

        # ── 5. Tablas hijas con SAVEPOINT ────────────────────────────────────
        _CHILD_TABLES = [
            ("adjuntos_os",        "id_os"),
            ("det_excentricidad",  "id_os"),
            ("det_repetibilidad",  "id_os"),
            ("det_exactitud",      "id_os"),
            ("det_celdas_carga",   "id_os"),
            ("det_levantamiento_metrologico", "id_os"),
            ("det_levantamiento_proyecto",    "id_os"),
            ("historial_ordenes",  "id_os"),
            ("historial_os",       "id_os"),
        ]
        conn = None
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            with conn.cursor() as cur:

                if valid_ids:
                    # ── Borrado por IDs numéricos (cascada) ──────────────────
                    for tabla, col in _CHILD_TABLES:
                        sp = f"sp_{tabla[:20]}"
                        try:
                            cur.execute(f"SAVEPOINT {sp}")
                            cur.execute(
                                f"DELETE FROM {tabla} WHERE {col} = ANY(%s)",
                                (valid_ids,)
                            )
                            cur.execute(f"RELEASE SAVEPOINT {sp}")
                        except Exception:
                            try: cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                            except Exception: pass

                    cur.execute(
                        "DELETE FROM ordenes_servicio WHERE id = ANY(%s)",
                        (valid_ids,)
                    )
                    rows = cur.rowcount

                else:
                    # ── Borrado por folio_os cuando no hay IDs ────────────────
                    # Primero obtener los IDs internos desde los folios
                    cur.execute(
                        "SELECT id FROM ordenes_servicio WHERE folio_os = ANY(%s)",
                        (folios_limpios,)
                    )
                    db_ids = [r[0] for r in cur.fetchall() if r[0] is not None]

                    if db_ids:
                        # Borrar hijos por IDs recuperados
                        for tabla, col in _CHILD_TABLES:
                            sp = f"sp_{tabla[:20]}"
                            try:
                                cur.execute(f"SAVEPOINT {sp}")
                                cur.execute(
                                    f"DELETE FROM {tabla} WHERE {col} = ANY(%s)",
                                    (db_ids,)
                                )
                                cur.execute(f"RELEASE SAVEPOINT {sp}")
                            except Exception:
                                try: cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                                except Exception: pass

                    # Borrar la OS por folio_os directamente (tolerante a id=None)
                    cur.execute(
                        "DELETE FROM ordenes_servicio WHERE folio_os = ANY(%s)",
                        (folios_limpios,)
                    )
                    rows = cur.rowcount

            conn.commit()
            logger.info("[DELETE LOTE] %d registros eliminados: %s", rows, label_f)
            QMessageBox.information(
                self, "Lote eliminado",
                f"Se eliminaron {rows} orden(es) correctamente.\n"
                f"Folios: {label_f}"
            )
            self._load_table()
            self._load_kpis()

        except Exception as exc:
            if conn:
                try: conn.rollback()
                except Exception: pass
            logger.error("Error eliminando lote: %s", exc)
            QMessageBox.critical(
                self, "Error al eliminar",
                f"No se pudo eliminar el lote:\n\n{exc}"
            )
        finally:
            if conn:
                try: _db_pool.release_connection(conn)
                except Exception: pass

    # =========================================================================
    # Celda de acciones: columna dedicada ACCIONES (col 10, 220px fijo)
    # =========================================================================

    def _set_action_cell(self, item: QTreeWidgetItem, action_widget: QWidget) -> None:
        """Inserta el QHBoxLayout de botones dentro de la celda ACCIONES (col 10)
        de la MISMA fila (padre de lote, hija o individual).

        Antes se usaba una sub-fila con setFirstColumnSpanned(True) y botones
        alineados a la derecha; el ancho real de ese span no coincidía con el
        de las columnas y los botones quedaban montados sobre SYNC. Ahora el
        widget tiene ancho fijo = ancho de la columna, así que nunca invade
        columnas vecinas.
        """
        action_widget.setMinimumWidth(188)
        action_widget.setMaximumWidth(228)
        action_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay = action_widget.layout()
        if lay is not None:
            lay.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItemWidget(item, self._COL_ACCIONES, action_widget)

    def _build_action_cell(self, folio: str, estado: str, os_id,
                           tiene_adjunto: bool, sync_status: str,
                           row_data: tuple) -> QWidget:
        """
        Widget de acciones limpias por orden individual (2 acciones primarias + menú ⋯):
        - Con PDF:   [ PDF ] [ Descargar ] [ ⋯ ]
        - Pendiente: [ PDF ] [ Capturar ]  [ ⋯ ]
        El menú [ ⋯ ] agrupa Reenviar/Enviar Correo, Rehacer, Cambiar Modalidad, Editar y Eliminar.
        """
        container = QWidget()
        container.setObjectName("dash_action_cell")
        container.setStyleSheet("QWidget#dash_action_cell { background: transparent; border: none; }")
        lay = QHBoxLayout(container)
        lay.setContentsMargins(5, 0, 4, 0)
        lay.setSpacing(4)

        is_canc_row = str(estado or "").strip().upper() in ("CANCELADA", "CANCELADO") or self._is_row_cancelada(row_data)
        has_real_pdf = False if is_canc_row else self._check_real_has_pdf(folio, row_data)
        is_osob_folio = str(folio or "").strip().upper().lstrip().startswith(("OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "ENT-OSOB-", "ENT-OSOCC-", "ENT-OSOI-", "ENT-OSOCS-")) and not is_canc_row
        modalidad_row = str(row_data[6] or "FISICO").strip().upper() if row_data and len(row_data) > 6 else "FISICO"

        # ── Acción 1: [ PDF ] ─────────────────────────────────────────────────
        btn_pdf = QPushButton("PDF")
        btn_pdf.setFixedSize(48, 28)
        btn_pdf.setProperty("variant", "tableBtn")
        if has_real_pdf or is_osob_folio:
            btn_pdf.setObjectName("btn_action_pdf")
            btn_pdf.setEnabled(True)
            btn_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_pdf.setToolTip(f"Visualizar PDF de {folio}")
            btn_pdf.clicked.connect(lambda _, fl=str(folio): self._open_pdf(fl))
        else:
            btn_pdf.setObjectName("btn_action_pdf_disabled")
            btn_pdf.setEnabled(False)
            btn_pdf.setToolTip(f"PDF aún no disponible para {folio}")
        lay.addWidget(btn_pdf)

        # ── Acción 2: [ Descargar ] (si hay PDF), [ Reactivar ] (si cancelada) o [ Capturar ] (#C8102E) ────
        if is_canc_row:
            btn_canc_st = QPushButton("Reactivar" if self._is_admin() else "No usada")
            btn_canc_st.setObjectName("btn_action_reactivar" if self._is_admin() else "btn_action_cancelled")
            btn_canc_st.setFixedSize(88, 28)
            btn_canc_st.setProperty("variant", "tableBtn")
            if self._is_admin():
                btn_canc_st.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_canc_st.setToolTip(f"Reactivar orden {folio} a EN_PROCESO")
                btn_canc_st.clicked.connect(
                    lambda _, fid=os_id, fl=folio: self._reactivar_orden_os(fid, fl)
                )
            else:
                btn_canc_st.setEnabled(False)
            lay.addWidget(btn_canc_st)
        elif has_real_pdf:
            btn_dl = QPushButton("Descargar")
            btn_dl.setObjectName("btn_action_download")
            btn_dl.setProperty("variant", "tableBtn")
            btn_dl.setFixedSize(88, 28)
            btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_dl.setToolTip(f"Descargar PDF de {folio} al disco")
            btn_dl.clicked.connect(
                lambda _, fid=os_id, fl=folio, rd=row_data: self._descargar_pdf_os(fid, fl, row_data=rd)
            )
            lay.addWidget(btn_dl)
        else:
            btn_cap = QPushButton("Capturar")
            btn_cap.setObjectName("btn_action_capturar")
            btn_cap.setProperty("variant", "darkAction")
            btn_cap.setFixedSize(88, 28)
            btn_cap.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_cap.setToolTip(f"Capturar datos metrológicos de {folio}")
            btn_cap.clicked.connect(
                lambda _, fid=os_id, fl=folio, rd=row_data: self._abrir_captura_digital(fid, fl, rd)
            )
            lay.addWidget(btn_cap)

        # ── Acción 3: Menú discreto [ ⋯ ] para todas las acciones secundarias ─
        email_enviado = bool(
            (len(row_data) > 22 and bool(row_data[22]))
            or (len(row_data) > 24 and row_data[24] is not None and str(row_data[24]).strip())
        )
        correo_cliente = str(row_data[23] or "").strip() if len(row_data) > 23 and row_data[23] is not None else ""

        btn_more = _OverflowMenuButton() if _OverflowMenuButton else QPushButton("⋯")
        btn_more.setObjectName("btn_action_more")
        btn_more.setFixedSize(28, 28)
        btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        menu_more = QMenu(self)

        def _populate_single_menu():
            menu_more.clear()
            if is_canc_row:
                if self._is_admin():
                    act_react = QAction("Reactivar orden", menu_more)
                    act_react.triggered.connect(
                        lambda _, fid=os_id, fl=folio: self._reactivar_orden_os(fid, fl)
                    )
                    menu_more.addAction(act_react)
            else:
                if not has_real_pdf and is_osob_folio:
                    act_dl_osob = QAction("Descargar PDF", menu_more)
                    act_dl_osob.triggered.connect(
                        lambda _, fid=os_id, fl=folio, rd=row_data: self._descargar_pdf_os(fid, fl, row_data=rd)
                    )
                    menu_more.addAction(act_dl_osob)

                lbl_mail = "Reenviar correo" if email_enviado else "Enviar por correo"
                act_mail = QAction(lbl_mail, menu_more)
                act_mail.triggered.connect(
                    lambda _, fl=folio, oid=os_id, em=correo_cliente, env=email_enviado:
                        self._on_click_email_os(fl, oid, em, env, None)
                )
                menu_more.addAction(act_mail)

                # Asignar para recabar firma (EN_PROCESO / PENDIENTE_FIRMA sin PDF final)
                est_up = str(estado or "").strip().upper()
                es_abierta_firma = (not has_real_pdf) or est_up in ("PROCESO", "EN_PROCESO", "PENDIENTE_FIRMA", "ASIGNADA")
                if self._is_admin_or_logistica() and es_abierta_firma:
                    tec_orig = str(row_data[4] or "") if row_data and len(row_data) > 4 else ""
                    rec_id_cur = row_data[35] if row_data and len(row_data) > 35 else None
                    act_asig_firma = QAction("Asignar para recabar firma...", menu_more)
                    act_asig_firma.triggered.connect(
                        lambda _, fl=folio, to=tec_orig, rid=rec_id_cur:
                            self._asignar_para_recabar_firma(
                                folio=fl, id_lote=None, titulo=fl,
                                tecnico_original=to, tecnico_recaba_actual_id=rid,
                            )
                    )
                    menu_more.addAction(act_asig_firma)

                if has_real_pdf:
                    act_rehacer = QAction("Rehacer captura / reemitir PDF", menu_more)
                    act_rehacer.triggered.connect(
                        lambda _, fid=os_id, fl=folio, rd=row_data: self._rehacer_captura_os(fid, fl, rd)
                    )
                    menu_more.addAction(act_rehacer)
                else:
                    act_marcar_no_uso = QAction("Marcar como no utilizada (Cancelar)", menu_more)
                    act_marcar_no_uso.triggered.connect(
                        lambda _, fid=os_id, fl=folio: self._cancelar_orden_os(fid, fl)
                    )
                    menu_more.addAction(act_marcar_no_uso)

            if self._is_admin() and os_id:
                menu_more.addSeparator()
                if folio and not is_canc_row:
                    act_adj_fecha = QAction("📅 Ajustar Fecha de Servicio...", menu_more)
                    act_adj_fecha.triggered.connect(
                        lambda _, fl=folio, rd=row_data: self._abrir_ajustar_fecha_servicio(fl, rd)
                    )
                    menu_more.addAction(act_adj_fecha)
                target_mod = "FISICO" if "DIGITAL" in modalidad_row else "DIGITAL"
                act_mod = QAction(
                    "Cambiar a Físico" if target_mod == "FISICO" else "Cambiar a Digital",
                    menu_more,
                )
                act_mod.triggered.connect(
                    lambda _, oid=int(os_id), nm=target_mod: self._cambiar_modalidad_os(oid, nm)
                )
                menu_more.addAction(act_mod)

            if folio and (str(folio).upper().startswith("OS-") or str(folio).upper().startswith("ENT-OS-")):
                act_inf = QAction("Generar Informe de Ajuste", menu_more)
                act_inf.triggered.connect(lambda _, fl=folio: self.solicitar_informe_ajuste.emit(str(fl)))
                menu_more.addAction(act_inf)

            if self._is_admin_or_logistica() and os_id:
                act_edit = QAction("Editar registro", menu_more)
                act_edit.triggered.connect(lambda _, oid=os_id: self._quick_edit_os(oid))
                menu_more.addAction(act_edit)

            if self._is_admin():
                menu_more.addSeparator()
                act_del = QAction("Eliminar orden", menu_more)
                act_del.triggered.connect(lambda _, oid=os_id, fl=folio: self._delete_single_os(oid, folio_fallback=fl))
                menu_more.addAction(act_del)

        menu_more.aboutToShow.connect(_populate_single_menu)
        btn_more.setMenu(menu_more)
        lay.addWidget(btn_more)
        lay.addStretch()
        return container

    def _get_tecnicos_cached(self) -> list[tuple[int, str]]:
        """Obtiene la lista de técnicos activos con caché en memoria (TTL 5 min)."""
        global _TECNICOS_CACHE
        import time as _t
        now = _t.monotonic()
        if _TECNICOS_CACHE[1] and (now - _TECNICOS_CACHE[0]) < 300.0:
            return list(_TECNICOS_CACHE[1])
        if hasattr(self, "_combo_tec_bar") and self._combo_tec_bar.count() > 1:
            tecs = [
                (int(self._combo_tec_bar.itemData(i)), self._combo_tec_bar.itemText(i))
                for i in range(1, self._combo_tec_bar.count())
                if self._combo_tec_bar.itemData(i) is not None
            ]
            if tecs:
                _TECNICOS_CACHE = (now, tecs)
                return tecs
        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT id, nombre_completo FROM cat_tecnicos WHERE activo=TRUE ORDER BY nombre_completo"
                        )
                        tecs = [(int(r[0]), str(r[1])) for r in cur.fetchall()]
                finally:
                    _db_pool.release_connection(conn)
                _TECNICOS_CACHE = (now, tecs)
                return tecs
            except Exception as exc:
                logger.warning("No se pudo cargar catálogo de técnicos: %s", exc)
        return []

    def _asignar_para_recabar_firma(
        self,
        folio: Optional[str],
        id_lote: Optional[str],
        titulo: str,
        tecnico_original: str,
        tecnico_recaba_actual_id: Optional[int] = None,
    ) -> None:
        """
        Abre el diálogo 'Asignar para recabar firma' y actualiza ÚNICAMENTE las columnas
        tecnico_recaba_firma_* en PostgreSQL (sin modificar JAMÁS id_tecnico ni firma_tecnico).
        """
        tecnicos = self._get_tecnicos_cached()
        if not tecnicos:
            QMessageBox.warning(self, "Sin técnicos", "No se encontró el catálogo de técnicos activos.")
            return
        dlg = AsignarRecabarFirmaDialog(
            titulo_objetivo=titulo,
            tecnico_original=tecnico_original,
            tecnicos=tecnicos,
            tecnico_actual_recaba_id=tecnico_recaba_actual_id,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        recaba_id, recaba_nombre = dlg.selected_tecnico()
        if not recaba_id:
            return

        asignado_por = "Administrador"
        if _HAS_SESSION and session and getattr(session, "nombre_completo", None):
            asignado_por = str(session.nombre_completo)

        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                try:
                    _asegurar_columnas_correo_bd_sync(conn)
                    with conn.cursor() as cur:
                        if id_lote:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio os
                                SET tecnico_recaba_firma_id     = %s,
                                    tecnico_recaba_firma_nombre = %s,
                                    asignado_firma_por          = %s,
                                    fecha_asignacion_firma      = NOW(),
                                    pendiente_firma             = TRUE,
                                    estado                      = 'PENDIENTE_FIRMA',
                                    estatus                     = 'Pendiente de Firma',
                                    firma_tecnico               = COALESCE(
                                        NULLIF(os.firma_tecnico, ''),
                                        (SELECT firma_digital FROM cat_tecnicos WHERE id = os.id_tecnico LIMIT 1)
                                    ),
                                    firma_tecnico_b64           = COALESCE(
                                        NULLIF(os.firma_tecnico_b64, ''),
                                        (SELECT firma_digital FROM cat_tecnicos WHERE id = os.id_tecnico LIMIT 1)
                                    ),
                                    sync_version                = COALESCE(os.sync_version, 0) + 1,
                                    updated_at                  = NOW()
                                WHERE os.id_lote = %s
                                  AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA','CANCELADO','CERRADO','CERRADA','COMPLETADA','COMPLETADA_DIGITAL')
                                """,
                                (recaba_id, recaba_nombre, asignado_por, id_lote),
                            )
                        else:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio os
                                SET tecnico_recaba_firma_id     = %s,
                                    tecnico_recaba_firma_nombre = %s,
                                    asignado_firma_por          = %s,
                                    fecha_asignacion_firma      = NOW(),
                                    pendiente_firma             = TRUE,
                                    estado = CASE
                                        WHEN UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA','CANCELADO','CERRADO','CERRADA','COMPLETADA','COMPLETADA_DIGITAL')
                                        THEN 'PENDIENTE_FIRMA' ELSE os.estado END,
                                    estatus = CASE
                                        WHEN UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA','CANCELADO','CERRADO','CERRADA','COMPLETADA')
                                        THEN 'Pendiente de Firma' ELSE os.estatus END,
                                    firma_tecnico               = COALESCE(
                                        NULLIF(os.firma_tecnico, ''),
                                        (SELECT firma_digital FROM cat_tecnicos WHERE id = os.id_tecnico LIMIT 1)
                                    ),
                                    firma_tecnico_b64           = COALESCE(
                                        NULLIF(os.firma_tecnico_b64, ''),
                                        (SELECT firma_digital FROM cat_tecnicos WHERE id = os.id_tecnico LIMIT 1)
                                    ),
                                    sync_version                = COALESCE(os.sync_version, 0) + 1,
                                    updated_at                  = NOW()
                                WHERE os.folio_os = %s
                                """,
                                (recaba_id, recaba_nombre, asignado_por, folio),
                            )
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"No se pudo asignar para recabar firma:\n{exc}")
                return

        if _show_toast:
            _show_toast(
                self,
                f"Asignado a {recaba_nombre} para recabar firma (responsable original {tecnico_original} intacto).",
                level="success",
            )
        self.refresh(force=True)

    def _abrir_ajustar_fecha_servicio(self, folio: str, row_data: Any = None) -> None:
        if not self._is_admin():
            return
        clean_fol = str(folio or "").strip()
        if not clean_fol:
            return
        cliente = str(row_data[2] or "").strip() if row_data and len(row_data) > 2 else ""
        fb_fecha = str(row_data[1] or "").strip() if row_data and len(row_data) > 1 else ""
        meta = self._resolver_fechas_meta(clean_fol, fb_fecha)
        from ui.dialogs.ajustar_fecha_servicio_dialog import AjustarFechaServicioDialog
        dlg = AjustarFechaServicioDialog(
            folio=clean_fol,
            cliente=cliente,
            fecha_servicio_actual=str(meta.get("fecha_servicio") or fb_fecha),
            fecha_conclusion=meta.get("fecha_conclusion") or meta.get("firmado_at"),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        res = dict(dlg.result_payload or {})
        self._limpiar_cache_temp_folio(clean_fol)
        try:
            from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
            GLOBAL_PDF_RENDER_CACHE.invalidate_prefix(clean_fol)
        except Exception:
            pass
        if res.get("fecha_servicio"):
            cur_m = dict(self._fechas_meta.get(clean_fol) or self._fechas_meta.get(clean_fol.upper()) or {})
            cur_m["fecha_servicio"] = res["fecha_servicio"]
            cur_m["fecha_servicio_origen"] = res.get("fecha_servicio_origen") or "AJUSTE_ADMIN"
            cur_m["fecha_servicio_ajustada_por"] = res.get("fecha_servicio_ajustada_por") or "Administrador"
            cur_m["fecha_servicio_motivo_ajuste"] = res.get("fecha_servicio_motivo_ajuste") or ""
            self._fechas_meta[clean_fol] = cur_m
            self._fechas_meta[clean_fol.upper()] = cur_m
        self._cache_valid = False
        self._swr.invalidate(drop_data=True)
        if _show_toast:
            _show_toast(self, f"Fecha de servicio de {clean_fol} actualizada a {res.get('fecha_servicio') or 'la nueva fecha'}.")
        self.refresh(force=True)

    def _limpiar_cache_temp_folio(self, folio: str) -> None:
        """Elimina ÚNICAMENTE caché temporal de PDF en %TEMP% para el folio indicado."""
        import pathlib
        import tempfile
        clean = str(folio or "").strip()
        if not clean:
            return
        tmp_root = pathlib.Path(tempfile.gettempdir())
        candidatos = [
            tmp_root / f"{clean}.pdf",
            tmp_root / "Pesa_PDFs" / f"{clean}.pdf",
            tmp_root / "Pesa_PDFs" / f"{clean}_PREVIEW_SIN_FIRMA.pdf",
        ]
        for p in candidatos:
            try:
                if p.is_file():
                    p.unlink()
            except Exception as exc_rm:
                logger.debug("No se pudo limpiar caché temporal %s: %s", p, exc_rm)

    def _rehacer_captura_os(self, os_id, folio: str, row_data=None) -> None:
        """
        Desbloquea una orden ya firmada/enviada para rehacer su captura:
          - Cambia estado/estatus a EN_PROCESO conservando pruebas técnicas
          - Limpia firma_cliente y firma_cliente_b64
          - Invalida pdf_b64, pdf_base64, pdf_url, pdf_path, pdf_generado, has_pdf
          - Reinicia correo_enviado/email_enviado a FALSE e incrementa pdf_version
          - Limpia caché temporal de este folio y solicita invalidación en Render
          - Abre inmediatamente el diálogo de captura digital
        """
        clean_folio = str(folio or "").strip()
        if not clean_folio:
            return
        resp = QMessageBox.question(
            self,
            f"Rehacer Orden {clean_folio}",
            f"¿Deseas rehacer la captura de {clean_folio}?\n\n"
            "• Se desbloqueará la orden para edición conservando sus pruebas técnicas.\n"
            "• Se limpiará la firma previa del cliente y se invalidará el PDF anterior.\n"
            "• Al volver a finalizar se generará y sobrescribirá el PDF definitivo.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        try:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET estado = 'EN_PROCESO',
                                    estatus = 'EN_PROCESO',
                                    firma_cliente = NULL,
                                    firma_cliente_b64 = NULL,
                                    pdf_b64 = NULL,
                                    pdf_base64 = NULL,
                                    pdf_url = NULL,
                                    pdf_path = NULL,
                                    pdf_generado = FALSE,
                                    has_pdf = FALSE,
                                    pdf_descargado = FALSE,
                                    correo_enviado = FALSE,
                                    email_enviado = FALSE,
                                    fecha_cierre = NULL,
                                    sync_check_status = 'BORRADOR_LOCAL',
                                    pdf_version = COALESCE(pdf_version, 1) + 1,
                                    updated_at = NOW()
                                WHERE id = %s OR folio_os = %s
                                """,
                                (os_id, clean_folio),
                            )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET estado = 'EN_PROCESO',
                                    estatus = 'EN_PROCESO',
                                    firma_cliente = NULL,
                                    firma_cliente_b64 = NULL,
                                    pdf_b64 = NULL,
                                    pdf_url = NULL,
                                    pdf_path = NULL,
                                    pdf_generado = FALSE,
                                    correo_enviado = FALSE,
                                    fecha_cierre = NULL,
                                    sync_check_status = 'BORRADOR_LOCAL',
                                    updated_at = NOW()
                                WHERE id = %s OR folio_os = %s
                                """,
                                (os_id, clean_folio),
                            )
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
            except Exception as exc_db:
                logger.warning("[REHACER] Error actualizando PostgreSQL para %s: %s", clean_folio, exc_db)

        self._limpiar_cache_temp_folio(clean_folio)

        # Notificar al servidor Render en segundo plano para purgar uploads/{folio}.pdf
        try:
            import threading
            from services.http_client import http_request
            def _notify_render_rehacer():
                try:
                    headers = {"User-Agent": "PesaWindowsApp/1.0"}
                    try:
                        from core.session import session as _sess
                        tok = getattr(_sess, "token", None) or getattr(_sess, "access_token", None)
                        if tok:
                            headers["Authorization"] = f"Bearer {tok}"
                    except Exception:
                        pass
                    http_request(
                        "POST",
                        f"https://pesa-api-za9i.onrender.com/api/v1/ordenes/{clean_folio}/rehacer",
                        headers=headers,
                        timeout=8.0,
                    )
                except Exception:
                    pass
            threading.Thread(target=_notify_render_rehacer, daemon=True).start()
        except Exception:
            pass

        self._abrir_captura_digital(os_id, clean_folio, row_data)

    def _pedir_motivo_no_utilizada_dialog(self, folio: str) -> Optional[str]:
        """Diálogo monocromático Poka-Yoke que exige mínimo 5 caracteres útiles para descartar una orden."""
        from ui.theme import PALETTE as _P

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Motivo de formato no realizado — {folio}")
        dlg.setMinimumWidth(480)
        dlg.setStyleSheet(
            f"QDialog {{ background-color: {_P['surface']}; color: {_P['text_primary']}; }}"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lbl_t = QLabel(f"Marcar {folio} como no utilizada")
        lbl_t.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {_P['text_primary']};")
        lay.addWidget(lbl_t)

        lbl_s = QLabel("Indica por qué no se realizó este formato (mínimo 5 caracteres). El consecutivo se conservará para auditoría.")
        lbl_s.setWordWrap(True)
        lbl_s.setStyleSheet(f"font-size: 12px; color: {_P['text_secondary']};")
        lay.addWidget(lbl_s)

        lbl_ch = QLabel("Opciones rápidas (editables):")
        lbl_ch.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {_P['text_secondary']};")
        lay.addWidget(lbl_ch)

        inp_mot = QLineEdit(dlg)
        inp_mot.setPlaceholderText("Motivo por el que no se realizó * (Ej. Equipo fuera de servicio)")
        inp_mot.setFixedHeight(38)

        chips_row1 = QHBoxLayout()
        chips_row1.setSpacing(6)
        chips_row2 = QHBoxLayout()
        chips_row2.setSpacing(6)
        rapidos = [
            "Equipo fuera de servicio",
            "No se encontraba el equipo",
            "Cliente solicitó menos equipos",
            "Reprogramado",
        ]
        chip_qss = (
            f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']}; "
            f"border: 1px solid {_P['border']}; border-radius: 7px; padding: 5px 10px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton:hover {{ border-color: {_P['text_primary']}; background-color: {_P['surface_hover']}; }}"
        )
        for idx_r, txt_r in enumerate(rapidos):
            b_r = QPushButton(txt_r, dlg)
            b_r.setCursor(Qt.CursorShape.PointingHandCursor)
            b_r.setStyleSheet(chip_qss)
            b_r.clicked.connect(lambda _c=False, t=txt_r: (inp_mot.setText(t), inp_mot.setFocus()))
            if idx_r < 2:
                chips_row1.addWidget(b_r)
            else:
                chips_row2.addWidget(b_r)
        chips_row1.addStretch()
        chips_row2.addStretch()
        lay.addLayout(chips_row1)
        lay.addLayout(chips_row2)

        lbl_inp = QLabel("Motivo por el que no se realizó *")
        lbl_inp.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {_P['text_primary']};")
        lay.addWidget(lbl_inp)
        lay.addWidget(inp_mot)

        lbl_info = QLabel(
            "Esta observación es solo uso interno (App y Recepción). "
            "El cliente recibirá sus órdenes realizadas y NO verá esta explicación."
        )
        lbl_info.setWordWrap(True)
        lbl_info.setStyleSheet(
            f"background-color: {_P['surface_muted']}; color: {_P['text_secondary']}; "
            f"border: 1px solid {_P['border']}; border-radius: 8px; padding: 8px 10px; font-size: 11.5px;"
        )
        lay.addWidget(lbl_info)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Volver", dlg)
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.setFixedHeight(36)
        btn_cancel.clicked.connect(dlg.reject)
        btns.addWidget(btn_cancel)

        btn_ok = QPushButton("Confirmar No Utilizada", dlg)
        btn_ok.setProperty("variant", "primary")
        btn_ok.setFixedHeight(36)
        btn_ok.setEnabled(False)
        btn_ok.clicked.connect(dlg.accept)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)

        def _check_valid() -> None:
            txt_c = " ".join(inp_mot.text().split()).strip()
            btn_ok.setEnabled(len(txt_c) >= 5 and len(txt_c.replace(" ", "")) >= 5)

        inp_mot.textChanged.connect(lambda _: _check_valid())
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        mot_final = " ".join(inp_mot.text().split()).strip()
        if len(mot_final) < 5 or len(mot_final.replace(" ", "")) < 5:
            return None
        return mot_final

    def _cancelar_orden_os(self, os_id, folio: str) -> None:
        """Marca una orden sobrante no utilizada como CANCELADA con motivo obligatorio (>= 5 chars)."""
        clean_folio = str(folio or "").strip()
        if not clean_folio:
            return
        motivo_sel = self._pedir_motivo_no_utilizada_dialog(clean_folio)
        if not motivo_sel:
            return

        usuario_txt = "Administrador"
        try:
            from auth.session_context import session as _sess
            if _sess and getattr(_sess, "nombre_completo", None):
                usuario_txt = str(_sess.nombre_completo)
        except Exception:
            pass

        lote_id_ord = ""
        es_ent_ord = clean_folio.upper().startswith("ENT-")
        activas_restantes = -1
        if _DEPS_OK and _db_pool:
            try:
                from datetime import datetime
                now_mx_naive = datetime.now(obtener_tz_mexico()).replace(tzinfo=None)
                conn = _db_pool.get_connection()
                try:
                    _asegurar_columnas_correo_bd_sync(conn)
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET estatus                    = 'CANCELADA',
                                estado                     = 'CANCELADA',
                                motivo_no_utilizada        = %s,
                                motivo_no_utilizada_por    = %s,
                                motivo_no_utilizada_fecha  = %s,
                                motivo_cancelacion         = %s,
                                cancelada_por              = %s,
                                fecha_cancelacion          = %s,
                                aviso_no_utilizada_enviado = FALSE,
                                sync_version               = COALESCE(sync_version, 0) + 1,
                                updated_at                 = NOW()
                            WHERE folio_os = %s OR id = %s
                            RETURNING COALESCE(id_lote, ''), COALESCE(es_entrenamiento, FALSE)
                            """,
                            (
                                motivo_sel, usuario_txt, now_mx_naive,
                                motivo_sel, usuario_txt, now_mx_naive,
                                clean_folio, os_id,
                            ),
                        )
                        ret = cur.fetchone()
                        if ret:
                            lote_id_ord = str(ret[0] or "").strip()
                            es_ent_ord = bool(ret[1]) or es_ent_ord or lote_id_ord.upper().startswith("ENT-")
                        if lote_id_ord:
                            cur.execute(
                                """
                                SELECT COUNT(*) FROM ordenes_servicio
                                WHERE id_lote = %s
                                  AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
                                  AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
                                """,
                                (lote_id_ord,),
                            )
                            activas_restantes = int((cur.fetchone() or [0])[0] or 0)
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
            except Exception as exc_c:
                QMessageBox.warning(self, "Error", f"No se pudo cancelar la orden {clean_folio}:\n{exc_c}")
                return

        # Si el lote quedó con 0 órdenes activas/realizadas, disparar Correo 2 interno a Recepción (nunca al cliente)
        if lote_id_ord and activas_restantes == 0 and not es_ent_ord:
            import threading
            threading.Thread(
                target=self._enviar_aviso_interno_no_utilizadas_desktop,
                args=(lote_id_ord, [clean_folio], 0, es_ent_ord),
                daemon=True,
            ).start()

        self.refresh_data()

    def _enviar_aviso_interno_no_utilizadas_desktop(
        self,
        lote_id: str,
        folios_ref: list[str],
        realizadas_count: int = 0,
        es_entrenamiento: bool = False,
    ) -> bool:
        """
        CORREO 2 desde Escritorio: envía aviso interno EXCLUSIVAMENTE a recepcion@basculaspesa.com.mx
        (To único, Cc vacío, sin correo del cliente) cuando hay formatos no realizados sin avisar.
        Respeta estrictamente el candado de Modo Entrenamiento (jamás toca recepción).
        """
        if es_entrenamiento or str(lote_id or "").strip().upper().startswith("ENT-"):
            return False
        if any(str(f or "").strip().upper().startswith("ENT-") for f in (folios_ref or [])):
            return False
        if not _DEPS_OK or not _db_pool:
            return False
        try:
            import html as _html
            from email.mime.multipart import MIMEMultipart
            from email.mime.text import MIMEText

            conn = _db_pool.get_connection()
            try:
                _asegurar_columnas_correo_bd_sync(conn)
                with conn.cursor() as cur:
                    if lote_id and not str(lote_id).startswith("RETRO-"):
                        cur.execute(
                            """
                            SELECT DISTINCT ON (os.folio_os)
                                   os.folio_os,
                                   COALESCE(os.fecha::text, '') AS fecha,
                                   COALESCE(os.estatus, '') AS estatus,
                                   COALESCE(os.estado, '') AS estado,
                                   COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo,
                                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS por,
                                   COALESCE(os.aviso_no_utilizada_enviado, FALSE) AS avisado,
                                   COALESCE(cl.razon_social, os.cliente, '') AS cliente,
                                   COALESCE(s.nombre_sucursal, s.direccion, os.ubicacion, '') AS sucursal,
                                   COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico
                            FROM ordenes_servicio os
                            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) s ON os.sucursal_id = s.id
                            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
                            WHERE os.id_lote = %s
                            ORDER BY os.folio_os, os.id DESC
                            """,
                            (lote_id,),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT DISTINCT ON (os.folio_os)
                                   os.folio_os,
                                   COALESCE(os.fecha::text, '') AS fecha,
                                   COALESCE(os.estatus, '') AS estatus,
                                   COALESCE(os.estado, '') AS estado,
                                   COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo,
                                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS por,
                                   COALESCE(os.aviso_no_utilizada_enviado, FALSE) AS avisado,
                                   COALESCE(cl.razon_social, os.cliente, '') AS cliente,
                                   COALESCE(s.nombre_sucursal, s.direccion, os.ubicacion, '') AS sucursal,
                                   COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico
                            FROM ordenes_servicio os
                            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) s ON os.sucursal_id = s.id
                            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
                            WHERE os.folio_os = ANY(%s)
                            ORDER BY os.folio_os, os.id DESC
                            """,
                            (list(folios_ref or []),),
                        )
                    rows = cur.fetchall()
            finally:
                _db_pool.release_connection(conn)

            pendientes = []
            for r in rows:
                est_u = str(r[2] or "").strip().upper()
                edo_u = str(r[3] or "").strip().upper()
                if bool(r[4]) or str(r[0] or "").strip().upper().startswith("ENT-"):
                    return False
                if (est_u in ("CANCELADA", "CANCELADO", "NO_UTILIZADA") or edo_u in ("CANCELADA", "CANCELADO", "NO_UTILIZADA")) and not bool(r[7]):
                    pendientes.append({
                        "folio": str(r[0] or "").strip(),
                        "fecha": str(r[1] or "").strip(),
                        "motivo": str(r[5] or "").strip() or "Sin motivo registrado",
                        "por": str(r[6] or "").strip() or str(r[10] or ""),
                        "cliente": str(r[8] or "Cliente").strip(),
                        "sucursal": str(r[9] or "").strip() or "—",
                        "tecnico": str(r[10] or "Sin asignar").strip(),
                    })
            if not pendientes:
                return False

            ref = pendientes[0]
            lote_lbl = str(lote_id or ref["folio"]).strip()
            from services.metrology import construir_aviso_interno_no_utilizadas_html
            asunto, cuerpo_html, cuerpo_txt = construir_aviso_interno_no_utilizadas_html(
                lote_lbl=lote_lbl,
                cliente=ref["cliente"],
                sucursal=ref["sucursal"],
                fecha=ref["fecha"],
                tecnico=ref["tecnico"],
                realizadas_count=int(realizadas_count or 0),
                pendientes=pendientes,
            )
            smtp_user = os.getenv("EMAIL_USER", "ivancolin1207@gmail.com")
            smtp_pass = os.getenv("EMAIL_PASS", "kqavslorcqmepzww")
            msg = MIMEMultipart("alternative")
            msg["From"] = f"Básculas PESA <{smtp_user}>"
            msg["To"] = "recepcion@basculaspesa.com.mx"
            msg["Subject"] = asunto
            msg.attach(MIMEText(cuerpo_txt, "plain", "utf-8"))
            msg.attach(MIMEText(cuerpo_html, "html", "utf-8"))
            self._despachar_mensaje_smtp(smtp_user, smtp_pass, ["recepcion@basculaspesa.com.mx"], msg.as_string())

            folios_ok = [p["folio"] for p in pendientes if p["folio"]]
            conn2 = _db_pool.get_connection()
            try:
                with conn2.cursor() as cur2:
                    cur2.execute(
                        "UPDATE ordenes_servicio SET aviso_no_utilizada_enviado = TRUE, updated_at = NOW() WHERE folio_os = ANY(%s)",
                        (folios_ok,),
                    )
                conn2.commit()
            finally:
                _db_pool.release_connection(conn2)
            return True
        except Exception as exc_av:
            logger.warning("Aviso interno desktop no pudo enviarse para lote %s: %s", lote_id, exc_av)
            return False

    def _reactivar_orden_os(self, os_id, folio: str) -> None:
        """Reactiva una orden CANCELADA devolviéndola a EN_PROCESO (Solo Admin)."""
        if not self._is_admin():
            QMessageBox.warning(self, "Acceso restringido", "Solo un Administrador puede reactivar órdenes canceladas.")
            return
        clean_folio = str(folio or "").strip()
        resp = QMessageBox.question(
            self,
            f"Reactivar orden — {clean_folio}",
            f"¿Deseas reactivar la orden {clean_folio} y devolverla a estado En Proceso?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                try:
                    _asegurar_columnas_correo_bd_sync(conn)
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET estatus                    = 'Asignada',
                                estado                     = 'EN_PROCESO',
                                motivo_no_utilizada        = NULL,
                                motivo_no_utilizada_por    = NULL,
                                motivo_no_utilizada_fecha  = NULL,
                                aviso_no_utilizada_enviado = FALSE,
                                motivo_cancelacion         = NULL,
                                cancelada_por              = NULL,
                                fecha_cancelacion          = NULL,
                                sync_version               = COALESCE(sync_version, 0) + 1,
                                updated_at                 = NOW()
                            WHERE folio_os = %s OR id = %s
                            """,
                            (clean_folio, os_id),
                        )
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
            except Exception as exc_r:
                QMessageBox.warning(self, "Error", f"No se pudo reactivar la orden {clean_folio}:\n{exc_r}")
                return
        self.refresh_data()

    # =========================================================================
    # Manejadores y Slots de Envío de Correo (Órdenes y Lotes)
    # =========================================================================

    def _on_os_email_finished(self, exito: bool, err_msg: str, folio: str, correo_dest: str, btn_widget: "QPushButton | None"):
        """Slot ejecutado en el hilo principal de la GUI al finalizar el envío de una orden individual."""
        from datetime import datetime
        from PyQt6.QtWidgets import QMessageBox
        if exito:
            now_mx = datetime.now(obtener_tz_mexico())
            cc_default = "recepcion@basculaspesa.com.mx"
            info_vivo = formatear_info_envio_correo({
                "correo_enviado": True,
                "correo_destino": correo_dest,
                "correo_cc": cc_default,
                "fecha_envio_correo": now_mx,
            })
            if btn_widget:
                btn_widget.setEnabled(True)
                btn_widget.setText("Correo Enviado")
                btn_widget.setStyleSheet("")
                btn_widget.setProperty("variant", "tableBtn")
                btn_widget.setToolTip(f"{info_vivo}\n(Clic para reenviar)")

            # Actualizar en vivo el Nivel 3 de la celda FOLIO OS (orden individual o hija de lote)
            folio_norm = str(folio or "").strip().upper()
            if hasattr(self, "_table") and self._table is not None:
                for i in range(self._table.topLevelItemCount()):
                    p_item = self._table.topLevelItem(i)
                    if not p_item:
                        continue
                    p_raw = str(p_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or "").strip().upper()
                    if p_raw == folio_norm and not bool(p_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_IS_BATCH)):
                        self._refrescar_celda_folio_correo_vivo(p_item, info_vivo, is_child=False)
                        break
                    if bool(p_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_IS_BATCH)):
                        matched_child = False
                        sent_children = 0
                        for j in range(p_item.childCount()):
                            c_item = p_item.child(j)
                            if not c_item:
                                continue
                            c_raw = str(c_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or "").strip().upper()
                            if c_raw == folio_norm:
                                self._refrescar_celda_folio_correo_vivo(c_item, info_vivo, is_child=True)
                                matched_child = True
                            if str(c_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_EMAIL_INFO) or "").strip():
                                sent_children += 1
                        if matched_child and sent_children > 0:
                            tot_c = p_item.childCount()
                            p_info = (
                                info_vivo
                                if sent_children >= tot_c
                                else info_vivo.replace("Enviado", f"Enviado ({sent_children}/{tot_c} OS)", 1)
                            )
                            self._refrescar_celda_folio_correo_vivo(p_item, p_info, is_child=False)
                        if matched_child:
                            break
                self._recalcular_alturas_filas()

            self.alertas_envio_refrescar.emit()
            if _show_toast:
                _show_toast(self, f"Correo enviado ({folio}) a {correo_dest}.", level="success")
            else:
                QMessageBox.information(
                    self, "Correo Enviado",
                    f"La orden {folio} fue enviada con éxito.\n\n{info_vivo}"
                )
        else:
            if btn_widget:
                btn_widget.setEnabled(True)
                btn_widget.setText("Reintentar")
                btn_widget.setStyleSheet("")
                btn_widget.setProperty("variant", "tableDanger")
                btn_widget.setToolTip(f"Error al enviar orden: {err_msg}\nClic para reintentar envío")
            QMessageBox.critical(
                self, "Error al Enviar Correo",
                f"No se pudo completar el envío de la orden {folio}:\n{err_msg}"
            )

    def _on_lote_email_finished(self, exito: bool, err_msg: str, lote_id: str, correo_dest: str, btn_widget: "QPushButton | None", parent_item: "QTreeWidgetItem | None"):
        """Slot ejecutado en el hilo principal de la GUI al finalizar el envío de un lote."""
        from datetime import datetime
        from PyQt6.QtWidgets import QMessageBox
        if exito:
            now_mx = datetime.now(obtener_tz_mexico())
            cc_default = "recepcion@basculaspesa.com.mx"
            info_vivo = formatear_info_envio_correo({
                "correo_enviado": True,
                "correo_destino": correo_dest,
                "correo_cc": cc_default,
                "fecha_envio_correo": now_mx,
            })
            if btn_widget:
                btn_widget.setEnabled(True)
                btn_widget.setText("Lote Enviado")
                btn_widget.setStyleSheet("")
                btn_widget.setProperty("variant", "tableBtn")
                btn_widget.setToolTip(f"{info_vivo}\n(Clic para reenviar lote)")

            # Actualizar visualmente la cabecera del lote y las órdenes hijas
            if parent_item:
                self._refrescar_celda_folio_correo_vivo(parent_item, info_vivo, is_child=False)
                for j in range(parent_item.childCount()):
                    c_item = parent_item.child(j)
                    if c_item:
                        self._refrescar_celda_folio_correo_vivo(c_item, info_vivo, is_child=True)
                    w_act = self._table.itemWidget(c_item, self._COL_ACCIONES)
                    if w_act:
                        for btn in w_act.findChildren(QPushButton):
                            if "mail" in btn.objectName() or "Correo" in btn.text():
                                btn.setEnabled(True)
                                btn.setText("Correo Enviado")
                                btn.setStyleSheet("")
                                btn.setProperty("variant", "tableBtn")
                                btn.setToolTip(f"{info_vivo}\n(Clic para reenviar)")
                self._recalcular_alturas_filas()

            self.alertas_envio_refrescar.emit()
            if _show_toast:
                _show_toast(self, f"Lote {lote_id} enviado a {correo_dest}.", level="success")
            else:
                QMessageBox.information(
                    self, "Lote Enviado con Éxito",
                    f"El lote {lote_id} fue enviado por correo correctamente.\n\n{info_vivo}"
                )
        else:
            if btn_widget:
                btn_widget.setEnabled(True)
                btn_widget.setText("Reintentar")
                btn_widget.setStyleSheet("")
                btn_widget.setProperty("variant", "tableDanger")
                btn_widget.setToolTip(f"Error al enviar lote: {err_msg}\nClic para reintentar envío")
            QMessageBox.critical(
                self, "Error al Enviar Lote",
                f"No se pudo completar el envío del lote {lote_id}:\n{err_msg}"
            )

    def _obtener_lineas_preview_correo(self, folios: list[str]) -> list[str]:
        """Consulta BD local/remota para previsualizar FOLIO-MARCA-MODELO-ID-CCA-DVE en diálogos de correo."""
        from services.metrology import formatear_linea_correo_orden
        if not folios:
            return []
        por_folio: dict[str, dict] = {}
        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                with conn.cursor() as cur:
                    for col_m in ("marca", "modelo", "numero_cca", "numero_dve"):
                        try:
                            cur.execute(f"ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS {col_m} TEXT")
                        except Exception:
                            conn.rollback()
                    conn.commit()
                    cur.execute(
                        """
                        SELECT os.folio_os, os.marca, os.modelo,
                               COALESCE(os.id_equipo, os.indicador_id, ''),
                               os.numero_cca, os.numero_dve, os.datos_tecnicos_json
                        FROM ordenes_servicio os
                        WHERE os.folio_os = ANY(%s)
                        """,
                        (folios,),
                    )
                    for r in cur.fetchall():
                        por_folio[str(r[0] or "").strip()] = {
                            "folio": r[0],
                            "marca": r[1],
                            "modelo": r[2],
                            "id_indicador": r[3],
                            "numero_cca": r[4],
                            "numero_dve": r[5],
                            "datos_tecnicos_json": r[6],
                        }
                _db_pool.release_connection(conn)
            except Exception as e_prev:
                logger.debug("No se pudo previsualizar lineas correo: %s", e_prev)
        out: list[str] = []
        for f in folios:
            cf = str(f or "").strip()
            if not cf:
                continue
            d = por_folio.get(cf, {"folio": cf})
            out.append(formatear_linea_correo_orden(d))
        return out

    def _on_click_email_os(self, folio: str, os_id, correo_actual: str, email_enviado: bool, btn_widget: "QPushButton | None" = None):
        """
        Diálogo interactivo para confirmar o modificar el correo del cliente y
        disparar el envío de una orden individual con verificación previa y control de timeout.
        """
        from PyQt6.QtWidgets import QInputDialog

        clean_folio = str(folio or "").strip()
        remitente_sistema = os.getenv("EMAIL_USER", "ivancolin1207@gmail.com").strip().lower()
        correo = str(correo_actual or "").strip()
        msg_title = f"Envío de Correo — {clean_folio}"
        lineas_prev = self._obtener_lineas_preview_correo([clean_folio])
        etiqueta_prev = lineas_prev[0] if lineas_prev else clean_folio

        # Paso A: Verificar correo destinatario antes de llamar al servidor
        if not correo or correo.lower() in ['sin registrar', 'none', 'null', '', remitente_sistema]:
            correo_input, ok = QInputDialog.getText(
                self,
                msg_title,
                f"La orden {clean_folio} no tiene correo de cliente registrado.\n\n"
                f"Equipo a enviar:\n  • {etiqueta_prev}\n\n"
                f"Ingresa el correo del cliente receptor (se enviará con CC a recepcion@basculaspesa.com.mx):",
                text=""
            )
            if not ok or not correo_input.strip() or "@" not in correo_input.strip() or "." not in correo_input.strip():
                return
            if correo_input.strip().lower() == remitente_sistema:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self, "Correo Inválido",
                    f"'{correo_input.strip()}' es la cuenta institucional de envío (remitente).\n"
                    f"Por favor ingresa el correo del cliente receptor."
                )
                return
            correo = correo_input.strip()
        else:
            prompt = (
                f"Confirme o modifique el correo del cliente para enviar:\n"
                f"  • {etiqueta_prev}\n\n"
                f"(Se incluirá CC automático a recepcion@basculaspesa.com.mx)"
            )
            correo_input, ok = QInputDialog.getText(self, msg_title, prompt, text=correo)
            if not ok or not correo_input.strip() or "@" not in correo_input.strip() or "." not in correo_input.strip():
                return
            if correo_input.strip().lower() == remitente_sistema:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self, "Correo Inválido",
                    f"'{correo_input.strip()}' es la cuenta institucional de envío (remitente).\n"
                    f"Por favor ingresa el correo del cliente receptor."
                )
                return
            correo = correo_input.strip()

        # Paso B: Ejecución en hilo con try/except y timeout estricto
        if btn_widget:
            btn_widget.setEnabled(False)
            btn_widget.setText("Enviando...")

        def _worker():
            exito = False
            err_msg = ""
            try:
                exito, err_msg = self._enviar_email_backend_os(clean_folio, correo)
            except Exception as exc:
                exito = False
                err_msg = str(exc)
            finally:
                self._sig_os_email_result.emit(exito, err_msg, clean_folio, correo, btn_widget)

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    def _on_click_email_lote(
        self, lote_id: str, all_folios: list, correo_actual: str,
        lote_email_enviado: bool, btn_widget: "QPushButton | None" = None,
        parent_item: "QTreeWidgetItem | None" = None
    ):
        """
        Diálogo interactivo para enviar por correo todos los PDFs del lote agrupados en un solo mensaje.
        Verifica correo antes de llamar al servidor y ejecuta en hilo seguro con try/except/finally.
        """
        from PyQt6.QtWidgets import QInputDialog

        correo = str(correo_actual or "").strip()
        remitente_sistema = os.getenv("EMAIL_USER", "ivancolin1207@gmail.com").strip().lower()
        lineas_prev = self._obtener_lineas_preview_correo(all_folios)
        vista_previa = "\n".join(f"  • {ln}" for ln in lineas_prev[:8])
        if len(lineas_prev) > 8:
            vista_previa += f"\n  … y {len(lineas_prev) - 8} más"
        msg_title = f"Enviar Lote por Correo — Lote {lote_id}"

        # Paso A: Verificar correo destinatario antes de llamar al servidor
        if not correo or correo.lower() in ['sin registrar', 'none', 'null', '', remitente_sistema]:
            correo_input, ok = QInputDialog.getText(
                self,
                msg_title,
                f"El lote {lote_id} ({len(all_folios)} órdenes) no tiene correo de cliente registrado.\n\n"
                f"Folios procesados:\n{vista_previa}\n\n"
                f"Ingresa el correo del cliente receptor (se enviará con CC a recepcion@basculaspesa.com.mx):",
                text=""
            )
            if not ok or not correo_input.strip() or "@" not in correo_input.strip() or "." not in correo_input.strip():
                # Si cancela o es inválido, no hacer nada y no dejar el botón colgado
                return
            if correo_input.strip().lower() == remitente_sistema:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self, "Correo Inválido",
                    f"'{correo_input.strip()}' es la cuenta institucional de envío (remitente).\n"
                    f"Por favor ingresa el correo del cliente receptor."
                )
                return
            correo = correo_input.strip()
        else:
            prompt = (
                f"Se agruparán {len(all_folios)} órdenes en UN SOLO CORREO con sus PDFs adjuntos:\n"
                f"{vista_previa}\n\n"
                f"Confirme o modifique el correo electrónico del cliente:\n"
                f"(Se incluirá CC obligatorio a recepcion@basculaspesa.com.mx)"
            )
            correo_input, ok = QInputDialog.getText(self, msg_title, prompt, text=correo)
            if not ok or not correo_input.strip() or "@" not in correo_input.strip() or "." not in correo_input.strip():
                return
            if correo_input.strip().lower() == remitente_sistema:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self, "Correo Inválido",
                    f"'{correo_input.strip()}' es la cuenta institucional de envío (remitente).\n"
                    f"Por favor ingresa el correo del cliente receptor."
                )
                return
            correo = correo_input.strip()

        # Paso B: Ejecución en hilo con try/except y timeout estricto
        if btn_widget:
            btn_widget.setEnabled(False)
            btn_widget.setText("Enviando...")

        def _worker():
            exito = False
            err_msg = ""
            try:
                exito, err_msg = self._enviar_email_backend_lote(lote_id, all_folios, correo)
            except Exception as exc:
                exito = False
                err_msg = str(exc)
            finally:
                # Siempre emitir para desbloquear el botón en el hilo principal
                self._sig_lote_email_result.emit(exito, err_msg, str(lote_id), correo, btn_widget, parent_item)

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _despachar_mensaje_smtp(smtp_user: str, smtp_pass: str, destinatarios: list[str], raw_msg: str) -> None:
        """Envía el mensaje MIME intentando primero puerto 587 (STARTTLS) y luego puerto 465 (SSL)."""
        import smtplib
        try:
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_user, destinatarios, raw_msg)
            return
        except Exception as exc_587:
            try:
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server_ssl:
                    server_ssl.login(smtp_user, smtp_pass)
                    server_ssl.sendmail(smtp_user, destinatarios, raw_msg)
                return
            except Exception as exc_465:
                raise RuntimeError(f"SMTP 587: {exc_587} | SMTP 465: {exc_465}") from exc_465

    def _enviar_email_backend_os(self, folio: str, correo: str) -> tuple[bool, str]:
        """
        Envía la orden consultando sus registros completos en BD y armando la Tabla HTML Institucional
        vía SMTP directo; si la red local bloquea SMTP, recurre como respaldo al endpoint de Render.
        """
        import json
        import urllib.request
        import urllib.error

        clean_folio = str(folio or "").strip()
        last_error = ""

        # 1. Prioridad: Envío directo con registros completos de PostgreSQL/SQLite + armar_correo_institucional
        try:
            ok_smtp, smtp_err = self._enviar_smtp_directo_os(clean_folio, correo)
            if ok_smtp:
                self._actualizar_email_db_local_os(clean_folio, correo, True)
                return True, "Enviado con tabla HTML institucional"
            last_error = smtp_err
        except Exception as e_smtp:
            last_error = str(e_smtp)

        # 2. Respaldo HTTP hacia Render si el firewall local bloquea puertos SMTP
        from services.http_client import http_request
        render_url = f"https://pesa-api-za9i.onrender.com/api/v1/ordenes/{clean_folio}/enviar-email"
        try:
            status, _hdrs, _body = http_request(
                "POST",
                render_url,
                json_body={"correo": correo, "forzar": True},
                headers={"User-Agent": "PesaWindowsERP/1.0"},
                timeout=15.0,
            )
            if status in (200, 201):
                self._actualizar_email_db_local_os(clean_folio, correo, True)
                return True, "Enviado correctamente por servidor"
        except urllib.error.HTTPError as he:
            try:
                err_body = he.read().decode("utf-8") if he.fp else ""
                err_json = json.loads(err_body) if err_body else {}
                last_error += f" | Render: {err_json.get('detail', str(he))}"
            except Exception:
                last_error += f" | Render HTTP {he.code}: {he.reason}"
        except Exception as e:
            last_error += f" | Render: {e}"

        return False, last_error

    def _enviar_email_backend_lote(self, lote_id: str, all_folios: list, correo: str) -> tuple[bool, str]:
        """
        Envía el lote consultando los registros completos de cada folio en BD y construyendo
        la Tabla HTML Institucional oficial vía SMTP directo; si la red bloquea SMTP, recurre a Render.
        """
        from services.http_client import http_request

        clean_lote = str(lote_id or "").strip()
        folios_clean = [str(f).strip() for f in (all_folios or []) if str(f).strip()]
        last_error = ""

        # 1. Prioridad: Envío consolidado con registros completos de PostgreSQL/SQLite + armar_correo_institucional
        try:
            ok_smtp, smtp_msg = self._enviar_smtp_directo_lote(clean_lote, folios_clean, correo)
            if ok_smtp:
                return True, smtp_msg
            last_error = smtp_msg
        except Exception as e_smtp:
            last_error = str(e_smtp)

        # 2. Respaldo HTTP hacia Render
        payload = {"correo": correo, "forzar": True, "folios": folios_clean}
        urls_intentar = []
        if not clean_lote.startswith("RETRO-") and clean_lote != "None" and clean_lote:
            urls_intentar.append(f"https://pesa-api-za9i.onrender.com/api/v1/lotes/{clean_lote}/enviar-email")
        if folios_clean:
            urls_intentar.append("https://pesa-api-za9i.onrender.com/api/v1/correos/enviar")

        for url in urls_intentar:
            try:
                status, _hdrs, _body = http_request(
                    "POST",
                    url,
                    json_body=payload,
                    headers={"User-Agent": "PesaWindowsERP/1.0"},
                    timeout=20.0,
                )
                if status in (200, 201):
                    self._actualizar_email_db_local_lote(clean_lote, folios_clean, correo, True)
                    return True, "Lote enviado correctamente por el servidor"
            except Exception as e_render:
                last_error += f" | Render ({url}): {e_render}"

        return False, last_error

    def _sanear_nombre_cliente(self, cliente: str) -> str:
        """
        Sanitiza el nombre del cliente para su uso en nombres de archivo y asuntos,
        eliminando sufijos corporativos y caracteres no permitidos en el sistema de archivos.
        """
        return _sanear_nombre_cliente(cliente)

    def _enviar_smtp_directo_lote(self, lote_id: str, all_folios: list, correo_dest: str) -> tuple[bool, str]:
        """
        Envío agrupado directo por SMTP Gmail con todos los PDFs del lote adjuntos (1..N órdenes)
        y Tabla HTML Institucional oficial vía armar_correo_institucional.
        """
        import base64
        import json
        import re
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.application import MIMEApplication
        from pathlib import Path
        import tempfile

        smtp_user = "ivancolin1207@gmail.com"
        smtp_pass = "kqavslorcqmepzww"
        smtp_cc = "recepcion@basculaspesa.com.mx"

        cand_dirs = [
            Path(r"D:\Ordenes De Servicio\uploads"),
            Path(r"C:\PesaServidorCentral\PDF_OS"),
            Path(tempfile.gettempdir()) / "Pesa_PDFs",
        ]

        adjuntos = []
        ordenes_correo: list[dict] = []
        folios_procesados: list[str] = []
        empresa_lote = "Cliente"

        # Ordenar folios naturalmente (ej. OS-26-810, OS-26-811, ...)
        folios_ordenados = sorted(
            list(dict.fromkeys([str(f or "").strip() for f in (all_folios or []) if str(f or "").strip()])),
            key=lambda s: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s.upper())],
        )

        # Conectar a BD (PostgreSQL o SQLite offline) para consultar datos completos de cada folio
        db_rows_by_folio = {}
        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                _asegurar_columnas_correo_bd_sync(conn)
                with conn.cursor() as cur:
                    if folios_ordenados:
                        cur.execute(
                            """
                            SELECT 
                                os.folio_os,
                                COALESCE(cl.razon_social, os.cliente, ''),
                                COALESCE(os.id_equipo, os.indicador_id, ''),
                                COALESCE(ts.nombre, os.tipo_servicio),
                                COALESCE(NULLIF(os.pdf_b64, ''), NULLIF(os.pdf_base64, '')),
                                os.pdf_path,
                                os.datos_tecnicos_json,
                                os.correo_cliente,
                                os.marca,
                                os.modelo,
                                os.numero_cca,
                                os.numero_dve
                            FROM ordenes_servicio os
                            LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                            LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                            WHERE os.folio_os = ANY(%s)
                              AND UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                              AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                            ORDER BY (COALESCE(NULLIF(os.pdf_b64, ''), NULLIF(os.pdf_base64, '')) IS NOT NULL) DESC,
                                     os.updated_at DESC NULLS LAST
                            """,
                            (folios_ordenados,)
                        )
                    else:
                        cur.execute(
                            """
                            SELECT 
                                os.folio_os,
                                COALESCE(cl.razon_social, os.cliente, ''),
                                COALESCE(os.id_equipo, os.indicador_id, ''),
                                COALESCE(ts.nombre, os.tipo_servicio),
                                COALESCE(NULLIF(os.pdf_b64, ''), NULLIF(os.pdf_base64, '')),
                                os.pdf_path,
                                os.datos_tecnicos_json,
                                os.correo_cliente,
                                os.marca,
                                os.modelo,
                                os.numero_cca,
                                os.numero_dve,
                                COALESCE(os.observaciones, ''),
                                COALESCE(os.tipo_documento, '')
                            FROM ordenes_servicio os
                            LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                            LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                            WHERE os.id_lote = %s
                              AND UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                              AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                            ORDER BY COALESCE(os.orden_en_lote, 9999) ASC, os.folio_os ASC
                            """,
                            (str(lote_id or "").strip(),)
                        )
                    for r in cur.fetchall():
                        fk = str(r[0] or "").strip()
                        if not fk or fk in db_rows_by_folio:
                            continue
                        db_rows_by_folio[fk] = {
                            "cliente": r[1] or "Cliente",
                            "id_equipo": r[2] or "",
                            "servicio": r[3] or "Servicio",
                            "pdf_b64": r[4],
                            "pdf_path": r[5],
                            "datos_tecnicos_json": r[6],
                            "correo_cliente": r[7] or "",
                            "marca": r[8] or "",
                            "modelo": r[9] or "",
                            "numero_cca": r[10] or "",
                            "numero_dve": r[11] or "",
                            "observaciones": r[12] or "",
                            "tipo_documento": r[13] or "",
                        }
                _db_pool.release_connection(conn)
            except Exception as e_db:
                logger.warning("Error consultando BD para lote %s: %s", lote_id, e_db)

        if not db_rows_by_folio and _HAS_SYNC and _sync_manager is not None:
            try:
                for loc in _sync_manager.get_local_orders():
                    fk = str(loc.get("folio_os") or "").strip()
                    if fk and (fk in folios_ordenados or str(loc.get("id_lote") or "").strip() == str(lote_id or "").strip()):
                        db_rows_by_folio[fk] = {
                            "cliente": loc.get("cliente_nombre") or "Cliente",
                            "id_equipo": loc.get("id_equipo") or "",
                            "servicio": loc.get("tipo_servicio_nombre") or "Servicio",
                            "pdf_b64": loc.get("pdf_b64"),
                            "pdf_path": loc.get("pdf_path"),
                            "datos_tecnicos_json": loc.get("datos_tecnicos_json"),
                            "correo_cliente": loc.get("correo_destino") or loc.get("correo_cliente") or "",
                            "marca": loc.get("marca") or "",
                            "modelo": loc.get("modelo") or "",
                            "numero_cca": loc.get("numero_cca") or "",
                            "numero_dve": loc.get("numero_dve") or "",
                            "observaciones": loc.get("observaciones") or "",
                            "tipo_documento": loc.get("tipo_documento") or "",
                        }
            except Exception:
                pass

        if not folios_ordenados and db_rows_by_folio:
            folios_ordenados = sorted(
                db_rows_by_folio.keys(),
                key=lambda s: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s.upper())],
            )

        for folio in folios_ordenados:
            clean_folio = str(folio or "").strip()
            pdf_bytes = None
            db_info = db_rows_by_folio.get(clean_folio, {})

            if db_info.get("cliente") and db_info["cliente"] != "Cliente":
                empresa_lote = db_info["cliente"]

            # 1. Buscar en pdf_path explícito o directorios locales (solo lectura)
            explicit_p = str(db_info.get("pdf_path") or "").strip()
            if explicit_p and os.path.isfile(explicit_p) and os.path.getsize(explicit_p) > 500:
                try:
                    with open(explicit_p, "rb") as fp:
                        pdf_bytes = fp.read()
                except Exception:
                    pdf_bytes = None

            if not pdf_bytes:
                for d in cand_dirs:
                    cand_file = d / f"{clean_folio}.pdf"
                    if cand_file.exists() and cand_file.stat().st_size > 500:
                        try:
                            with open(cand_file, "rb") as fp:
                                pdf_bytes = fp.read()
                            break
                        except Exception:
                            pass
                    if not pdf_bytes and d.exists():
                        for p in d.glob(f"*{clean_folio}*.pdf"):
                            if p.exists() and p.stat().st_size > 500:
                                try:
                                    with open(p, "rb") as fp:
                                        pdf_bytes = fp.read()
                                    break
                                except Exception:
                                    pass

            # 2. Obtener de pdf_b64 / pdf_base64 en PostgreSQL
            if not pdf_bytes and db_info.get("pdf_b64"):
                try:
                    pdf_bytes = base64.b64decode(str(db_info["pdf_b64"]).strip())
                except Exception:
                    pass

            if pdf_bytes:
                try:
                    empresa_limpia = self._sanear_nombre_cliente(db_info.get("cliente") or empresa_lote)
                except Exception:
                    empresa_limpia = "Empresa"

                meta_pdf = extraer_metadatos_equipo_de_pdf_bytes(pdf_bytes)
                cca_db_v, dve_db_v = extraer_cca_dve(db_info)
                cca_pdf_v, dve_pdf_v = extraer_cca_dve(meta_pdf)
                orden_item = {
                    "folio": clean_folio,
                    "marca": meta_pdf.get("marca") or db_info.get("marca") or "",
                    "modelo": meta_pdf.get("modelo") or db_info.get("modelo") or "",
                    "id_indicador": meta_pdf.get("id_indicador") or db_info.get("id_equipo") or "",
                    "numero_cca": cca_pdf_v or cca_db_v,
                    "numero_dve": dve_pdf_v or dve_db_v,
                    "datos_tecnicos_json": db_info.get("datos_tecnicos_json"),
                    "observaciones": db_info.get("observaciones") or "",
                    "tipo_documento": db_info.get("tipo_documento") or "",
                }
                ordenes_correo.append(orden_item)
                folios_procesados.append(clean_folio)

                if _DEPS_OK and _db_pool and (orden_item["numero_cca"] or orden_item["numero_dve"]):
                    try:
                        conn_u = _db_pool.get_connection()
                        with conn_u.cursor() as cur_u:
                            cur_u.execute(
                                """
                                UPDATE ordenes_servicio
                                SET numero_cca = COALESCE(NULLIF(TRIM(numero_cca), ''), NULLIF(%s, '')),
                                    numero_dve = COALESCE(NULLIF(TRIM(numero_dve), ''), NULLIF(%s, ''))
                                WHERE folio_os = %s
                                """,
                                (orden_item["numero_cca"], orden_item["numero_dve"], clean_folio),
                            )
                        conn_u.commit()
                        _db_pool.release_connection(conn_u)
                    except Exception:
                        pass

                id_eq = orden_item["id_indicador"]
                if not id_eq and db_info.get("datos_tecnicos_json"):
                    try:
                        dj = json.loads(db_info["datos_tecnicos_json"]) if isinstance(db_info["datos_tecnicos_json"], str) else db_info["datos_tecnicos_json"]
                        if isinstance(dj, dict):
                            id_eq = dj.get("id_equipo") or dj.get("id_indicador") or dj.get("indicador_id") or ""
                    except Exception:
                        pass

                srv = db_info.get("servicio") or "Servicio"
                id_part = f"-{id_eq}" if id_eq else ""
                nombre_pdf = f"{clean_folio}-{empresa_limpia}{id_part}-{srv}.pdf"
                nombre_pdf = re.sub(r'[\\/*?:"<>|]', '_', nombre_pdf)
                adjuntos.append((nombre_pdf, pdf_bytes))

        if not adjuntos:
            return False, f"No se encontraron archivos PDF para las órdenes del lote {lote_id}"

        asunto, cuerpo_html = armar_correo_institucional(
            ordenes_correo,
            empresa_lote,
            es_lote=True,
        )
        _, _, cuerpo_texto, _ = construir_asunto_y_cuerpo_correo(
            ordenes_correo,
            empresa_lote,
            es_lote=True,
        )

        # Destinatario TO: el capturado del cliente (no el remitente institucional)
        destinatario_to = str(correo_dest or "").strip()
        if not destinatario_to or destinatario_to.lower() == smtp_user.lower():
            for finf in db_rows_by_folio.values():
                c_cand = str(finf.get("correo_cliente") or "").strip()
                if c_cand and c_cand.lower() != smtp_user.lower() and "@" in c_cand:
                    destinatario_to = c_cand
                    break

        if not destinatario_to or destinatario_to.lower() == smtp_user.lower():
            return False, f"El destinatario no puede ser la cuenta del remitente ({smtp_user}). Ingrese el correo del cliente."

        es_ent_lote = (
            str(lote_id or "").strip().upper().startswith("ENT-")
            or any(str(f or "").strip().upper().startswith("ENT-") for f in folios_procesados)
        )
        msg = MIMEMultipart("mixed")
        msg["From"] = f"Básculas PESA <{smtp_user}>"
        msg["To"] = destinatario_to
        if not es_ent_lote:
            msg["Cc"] = smtp_cc
        msg["Subject"] = f"[ENTRENAMIENTO] {asunto}" if (es_ent_lote and not asunto.startswith("[ENTRENAMIENTO] ")) else asunto

        msg_alt = MIMEMultipart("alternative")
        msg_alt.attach(MIMEText(cuerpo_texto, "plain", "utf-8"))
        msg_alt.attach(MIMEText(cuerpo_html, "html", "utf-8"))
        msg.attach(msg_alt)

        for nombre_adj, b_content in adjuntos:
            part = MIMEApplication(b_content, Name=nombre_adj)
            part["Content-Disposition"] = f'attachment; filename="{nombre_adj}"'
            msg.attach(part)

        destinatarios_totales = [destinatario_to]
        if not es_ent_lote and smtp_cc and smtp_cc not in destinatarios_totales:
            destinatarios_totales.append(smtp_cc)

        try:
            self._despachar_mensaje_smtp(smtp_user, smtp_pass, destinatarios_totales, msg.as_string())
            self._actualizar_email_db_local_lote(lote_id, folios_procesados, destinatario_to, True)
            # CORREO 2: aviso interno separado EXCLUSIVAMENTE a Recepción si existen no utilizadas
            if not es_ent_lote:
                self._enviar_aviso_interno_no_utilizadas_desktop(
                    lote_id, list(all_folios or folios_procesados), len(folios_procesados), es_ent_lote
                )
            return True, "Lote enviado con éxito vía SMTP"
        except Exception as exc:
            return False, str(exc)

    def _actualizar_email_db_local_os(self, folio: str, correo: str, enviado: bool, cc: str = "recepcion@basculaspesa.com.mx"):
        if not _DEPS_OK or not _db_pool:
            return
        correo_clean = str(correo or "").strip()
        if correo_clean.lower() in ("cliente", "sin registrar", "destinatario registrado", "none", "null") or "@" not in correo_clean:
            correo_clean = ""
        try:
            from datetime import datetime
            now_mx = datetime.now(obtener_tz_mexico())
            cc_val = str(cc or "").strip() or "recepcion@basculaspesa.com.mx"
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            env_at = now_mx if enviado else None
            env_a = correo_clean if enviado else ""
            env_canal = "PC_ADMIN" if enviado else None
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE ordenes_servicio SET
                        correo_cliente = COALESCE(NULLIF(%s, ''), correo_cliente),
                        correo_destino = COALESCE(NULLIF(%s, ''), correo_destino),
                        correo_cc = %s,
                        email_enviado = %s,
                        correo_enviado = %s,
                        fecha_envio_email = %s,
                        fecha_envio_correo = %s,
                        enviado_cliente_at = %s,
                        enviado_cliente_a = COALESCE(NULLIF(%s, ''), enviado_cliente_a, correo_destino, correo_cliente),
                        enviado_cliente_canal = %s,
                        updated_at = NOW()
                    WHERE folio_os = %s
                    """,
                    (
                        correo_clean, correo_clean, cc_val, enviado, enviado,
                        now_mx, now_mx, env_at, env_a, env_canal, folio,
                    )
                )
                if correo_clean:
                    cur.execute(
                        """
                        UPDATE cat_clientes cl
                        SET email = %s
                        FROM ordenes_servicio os
                        WHERE os.folio_os = %s
                          AND os.id_cliente = cl.id
                          AND COALESCE(NULLIF(TRIM(cl.email), ''), '') = ''
                        """,
                        (correo_clean, folio),
                    )
            conn.commit()
            _db_pool.release_connection(conn)
        except Exception as e:
            logger.warning("Error actualizando email en BD: %s", e)

    def _actualizar_email_db_local_lote(self, lote_id: str, all_folios: list, correo: str, enviado: bool, cc: str = "recepcion@basculaspesa.com.mx"):
        if not _DEPS_OK or not _db_pool:
            return
        correo_clean = str(correo or "").strip()
        if correo_clean.lower() in ("cliente", "sin registrar", "destinatario registrado", "none", "null") or "@" not in correo_clean:
            correo_clean = ""
        try:
            from datetime import datetime
            now_mx = datetime.now(obtener_tz_mexico())
            cc_val = str(cc or "").strip() or "recepcion@basculaspesa.com.mx"
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            env_at = now_mx if enviado else None
            env_a = correo_clean if enviado else ""
            env_canal = "PC_ADMIN" if enviado else None
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE ordenes_servicio SET
                        correo_cliente = COALESCE(NULLIF(%s, ''), correo_cliente),
                        correo_destino = COALESCE(NULLIF(%s, ''), correo_destino),
                        correo_cc = %s,
                        email_enviado = %s,
                        correo_enviado = %s,
                        fecha_envio_email = %s,
                        fecha_envio_correo = %s,
                        enviado_cliente_at = %s,
                        enviado_cliente_a = COALESCE(NULLIF(%s, ''), enviado_cliente_a, correo_destino, correo_cliente),
                        enviado_cliente_canal = %s,
                        updated_at = NOW()
                    WHERE folio_os = ANY(%s) OR id_lote = %s
                    """,
                    (
                        correo_clean, correo_clean, cc_val, enviado, enviado,
                        now_mx, now_mx, env_at, env_a, env_canal, all_folios, lote_id,
                    )
                )
                if correo_clean and all_folios:
                    cur.execute(
                        """
                        UPDATE cat_clientes cl
                        SET email = %s
                        FROM ordenes_servicio os
                        WHERE os.folio_os = ANY(%s)
                          AND os.id_cliente = cl.id
                          AND COALESCE(NULLIF(TRIM(cl.email), ''), '') = ''
                        """,
                        (correo_clean, all_folios),
                    )
            conn.commit()
            _db_pool.release_connection(conn)
        except Exception as e:
            logger.warning("Error actualizando email lote en BD: %s", e)

    def _enviar_smtp_directo_os(self, folio: str, correo_dest: str) -> tuple[bool, str]:
        """
        Envío directo por SMTP Gmail consultando registros completos en BD y construyendo
        la Tabla HTML Institucional oficial vía armar_correo_institucional.
        """
        import base64
        import json
        import re
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.application import MIMEApplication
        from pathlib import Path
        import tempfile

        clean_folio = str(folio or "").strip()
        smtp_user = "ivancolin1207@gmail.com"
        smtp_pass = "kqavslorcqmepzww"
        smtp_cc = "recepcion@basculaspesa.com.mx"

        pdf_bytes = None
        cand_dirs = [
            Path(r"D:\Ordenes De Servicio\uploads"),
            Path(r"C:\PesaServidorCentral\PDF_OS"),
            Path(tempfile.gettempdir()) / "Pesa_PDFs",
        ]
        for d in cand_dirs:
            cand_file = d / f"{clean_folio}.pdf"
            if cand_file.exists() and cand_file.stat().st_size > 500:
                try:
                    with open(cand_file, "rb") as fp:
                        pdf_bytes = fp.read()
                    break
                except Exception:
                    pass
            if not pdf_bytes and d.exists():
                for p in d.glob(f"*{clean_folio}*.pdf"):
                    if p.exists() and p.stat().st_size > 500:
                        try:
                            with open(p, "rb") as fp:
                                pdf_bytes = fp.read()
                            break
                        except Exception:
                            pass

        empresa = "Cliente"
        id_eq = ""
        srv = "Servicio"
        marca_db = ""
        modelo_db = ""
        cca_db = ""
        dve_db = ""
        dt_db = None

        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                _asegurar_columnas_correo_bd_sync(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT 
                            COALESCE(cl.razon_social, os.cliente, ''),
                            COALESCE(os.id_equipo, os.indicador_id, ''),
                            COALESCE(ts.nombre, os.tipo_servicio),
                            COALESCE(NULLIF(os.pdf_b64, ''), NULLIF(os.pdf_base64, '')),
                            os.datos_tecnicos_json,
                            os.marca,
                            os.modelo,
                            os.numero_cca,
                            os.numero_dve,
                            os.pdf_path,
                            COALESCE(os.observaciones, ''),
                            COALESCE(os.tipo_documento, '')
                        FROM ordenes_servicio os
                        LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                        LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                        WHERE os.folio_os = %s
                        ORDER BY (COALESCE(NULLIF(os.pdf_b64, ''), NULLIF(os.pdf_base64, '')) IS NOT NULL) DESC,
                                 os.updated_at DESC NULLS LAST
                        LIMIT 1
                        """,
                        (clean_folio,)
                    )
                    row = cur.fetchone()
                    if row:
                        empresa = row[0] or "Cliente"
                        id_eq = row[1] or ""
                        srv = row[2] or "Servicio"
                        if not pdf_bytes and row[9] and os.path.isfile(str(row[9]).strip()):
                            try:
                                with open(str(row[9]).strip(), "rb") as fp:
                                    pdf_bytes = fp.read()
                            except Exception:
                                pass
                        if not pdf_bytes and row[3]:
                            try:
                                pdf_bytes = base64.b64decode(str(row[3]).strip())
                            except Exception:
                                pass
                        dt_db = row[4]
                        marca_db = row[5] or ""
                        modelo_db = row[6] or ""
                        cca_db = row[7] or ""
                        dve_db = row[8] or ""
                        obs_db = row[10] or ""
                        tdoc_db = row[11] or ""
                _db_pool.release_connection(conn)
            except Exception as e_q:
                logger.warning("Error consultando BD para orden %s: %s", clean_folio, e_q)

        if not pdf_bytes:
            return False, f"No se encontró el archivo PDF para la orden {clean_folio}"

        meta_pdf = extraer_metadatos_equipo_de_pdf_bytes(pdf_bytes)
        cca_db_v, dve_db_v = extraer_cca_dve({
            "numero_cca": cca_db,
            "numero_dve": dve_db,
            "datos_tecnicos_json": dt_db,
        })
        cca_pdf_v, dve_pdf_v = extraer_cca_dve(meta_pdf)
        orden_item = {
            "folio": clean_folio,
            "marca": meta_pdf.get("marca") or marca_db,
            "modelo": meta_pdf.get("modelo") or modelo_db,
            "id_indicador": meta_pdf.get("id_indicador") or id_eq,
            "numero_cca": cca_pdf_v or cca_db_v,
            "numero_dve": dve_pdf_v or dve_db_v,
            "datos_tecnicos_json": dt_db,
            "observaciones": locals().get("obs_db", ""),
            "tipo_documento": locals().get("tdoc_db", ""),
        }
        id_eq = orden_item["id_indicador"] or id_eq

        if _DEPS_OK and _db_pool and (orden_item["numero_cca"] or orden_item["numero_dve"]):
            try:
                conn_u = _db_pool.get_connection()
                with conn_u.cursor() as cur_u:
                    cur_u.execute(
                        """
                        UPDATE ordenes_servicio
                        SET numero_cca = COALESCE(NULLIF(TRIM(numero_cca), ''), NULLIF(%s, '')),
                            numero_dve = COALESCE(NULLIF(TRIM(numero_dve), ''), NULLIF(%s, ''))
                        WHERE folio_os = %s
                        """,
                        (orden_item["numero_cca"], orden_item["numero_dve"], clean_folio),
                    )
                conn_u.commit()
                _db_pool.release_connection(conn_u)
            except Exception:
                pass

        try:
            empresa_limpia = self._sanear_nombre_cliente(empresa)
        except Exception:
            empresa_limpia = "Empresa"
        id_part = f"-{id_eq}" if id_eq else ""
        nombre_adj = f"{clean_folio}-{empresa_limpia}{id_part}-{srv}.pdf"
        nombre_adj = re.sub(r'[\\/*?:"<>|]', '_', nombre_adj)

        destinatario_to = str(correo_dest or "").strip()
        if not destinatario_to or destinatario_to.lower() == smtp_user.lower():
            return False, f"El destinatario no puede ser la cuenta del remitente ({smtp_user}). Ingrese el correo del cliente."

        asunto, cuerpo_html = armar_correo_institucional(
            [orden_item],
            empresa,
            es_lote=False,
        )
        _, _, cuerpo_texto, _ = construir_asunto_y_cuerpo_correo(
            [orden_item],
            empresa,
            es_lote=False,
        )

        msg = MIMEMultipart("mixed")
        msg["From"] = f"Básculas PESA <{smtp_user}>"
        msg["To"] = destinatario_to
        msg["Cc"] = smtp_cc
        msg["Subject"] = asunto

        msg_alt = MIMEMultipart("alternative")
        msg_alt.attach(MIMEText(cuerpo_texto, "plain", "utf-8"))
        msg_alt.attach(MIMEText(cuerpo_html, "html", "utf-8"))
        msg.attach(msg_alt)

        part = MIMEApplication(pdf_bytes, Name=nombre_adj)
        part["Content-Disposition"] = f'attachment; filename="{nombre_adj}"'
        msg.attach(part)

        destinatarios_totales = [destinatario_to]
        if smtp_cc and smtp_cc not in destinatarios_totales:
            destinatarios_totales.append(smtp_cc)

        try:
            self._despachar_mensaje_smtp(smtp_user, smtp_pass, destinatarios_totales, msg.as_string())
            return True, "Enviado con éxito"
        except Exception as exc:
            return False, str(exc)

    def _get_id_indicador_for_os(self, os_id, folio: str) -> str:
        """
        Obtiene el ID Indicador / ID Equipo asociado a la orden para la nomenclatura
        estricta al guardar: {FOLIO}-{ID_INDICADOR}.pdf (ej. OS-26-570-AC-01.pdf).
        Si no existe o no aplica, retorna cadena vacía.
        """
        clean_folio = str(folio or "").strip()
        if not _DEPS_OK or not _db_pool:
            return ""
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            id_ind = ""
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 
                        COALESCE(id_equipo, indicador_id, ''),
                        datos_tecnicos_json
                    FROM ordenes_servicio 
                    WHERE folio_os = %s OR id = %s 
                    LIMIT 1
                    """,
                    (clean_folio, os_id)
                )
                row = cur.fetchone()
                if row:
                    col_id, dt_json = row
                    if col_id and str(col_id).strip() not in ("", "None", "NULL", "N/A", "--"):
                        id_ind = str(col_id).strip()
                    elif dt_json:
                        import json
                        dj = json.loads(dt_json) if isinstance(dt_json, str) else dt_json
                        if isinstance(dj, dict):
                            val = dj.get("id_equipo") or dj.get("id_indicador") or dj.get("indicador_id") or dj.get("id_instrumento")
                            if val and str(val).strip() not in ("", "None", "NULL", "N/A", "--"):
                                id_ind = str(val).strip()
            _db_pool.release_connection(conn)

            # Limpiar caracteres inválidos para nombres de archivo en Windows
            if id_ind:
                import re
                id_ind = re.sub(r'[\\/*?:"<>|]', '_', id_ind).strip()
            return id_ind
        except Exception as exc:
            logger.warning("Error obteniendo id_indicador para %s: %s", clean_folio, exc)
            return ""

    def _descargar_pdf_os(self, os_id: int, folio: str, row_data: tuple = None) -> None:
        """
        Descarga el PDF de la OS sugiriendo el formato estricto universal:
        {FOLIO}-{EMPRESA}-{ID}-{SERVICIO}.pdf
        Actualiza el estado a 'Abierto' (✓✓ Verde) con marca temporal en PostgreSQL.
        """
        import os as _os
        import shutil
        import base64

        clean_folio = str(folio or "").strip()
        self._limpiar_cache_temp_folio(clean_folio)

        # 1. FUENTE DE VERDAD: PostgreSQL (pdf_b64 / pdf_base64 siempre sobrescrito al rehacer/finalizar)
        from services.api_client import api_client
        use_api_only = api_client.should_use_api()
        pdf_src = None
        if (not use_api_only) and _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                pdf_b64 = None
                try:
                    with conn.cursor() as cur:
                        try:
                            cur.execute(
                                "SELECT COALESCE(NULLIF(pdf_b64, ''), NULLIF(pdf_base64, '')) "
                                "FROM ordenes_servicio WHERE id = %s OR folio_os = %s LIMIT 1",
                                (os_id, clean_folio),
                            )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                "SELECT pdf_b64 FROM ordenes_servicio WHERE id = %s OR folio_os = %s LIMIT 1",
                                (os_id, clean_folio),
                            )
                        row = cur.fetchone()
                        if row and row[0]:
                            pdf_b64 = row[0]
                finally:
                    _db_pool.release_connection(conn)

                if pdf_b64:
                    import tempfile
                    temp_dir = _os.path.join(tempfile.gettempdir(), "Pesa_PDFs")
                    _os.makedirs(temp_dir, exist_ok=True)
                    temp_pdf = _os.path.join(temp_dir, f"{clean_folio}.pdf")
                    temp_tmp = temp_pdf + ".tmp"
                    with open(temp_tmp, "wb") as f_out:
                        f_out.write(base64.b64decode(pdf_b64))
                    _os.replace(temp_tmp, temp_pdf)
                    pdf_src = temp_pdf
            except Exception as exc:
                logger.warning("No se pudo obtener pdf_b64 de la BD para %s: %s", clean_folio, exc)

        # 2. Respaldo en vivo (o fuente principal en API Render): descarga autenticada con certifi TLS
        if not pdf_src or not _os.path.exists(pdf_src):
            import tempfile
            import time as _time
            ts_bust = int(_time.time() * 1000)
            render_paths = [
                f"/api/v1/ordenes/{clean_folio}/download-pdf?t={ts_bust}",
                f"/api/v1/ordenes/{clean_folio}/pdf?t={ts_bust}",
                f"/api/v1/os/{clean_folio}/pdf?t={ts_bust}",
            ]
            for render_path in render_paths:
                try:
                    resp = api_client.get(
                        render_path,
                        headers={
                            "User-Agent": "PesaDesktop/1.0",
                            "Accept": "application/pdf",
                            "Cache-Control": "no-cache, no-store, must-revalidate",
                            "Pragma": "no-cache",
                        },
                        timeout=(10.0, 35.0),
                    )
                    content = resp.content or b""
                    if resp.status_code == 200 and len(content) > 500 and (content.startswith(b"%PDF") or b"%PDF" in content[:1024]):
                        temp_dir = _os.path.join(tempfile.gettempdir(), "Pesa_PDFs")
                        _os.makedirs(temp_dir, exist_ok=True)
                        temp_pdf = _os.path.join(temp_dir, f"{clean_folio}.pdf")
                        temp_tmp = temp_pdf + ".tmp"
                        with open(temp_tmp, "wb") as f_out:
                            f_out.write(content)
                        _os.replace(temp_tmp, temp_pdf)
                        pdf_src = temp_pdf
                        break
                except Exception as exc_render:
                    logger.debug("No se pudo descargar PDF desde Render (%s) en _descargar_pdf_os para %s: %s", render_path, clean_folio, exc_render)

        # 3. Último recurso: buscar PDF en disco local si la BD/Render no tienen blob
        if not pdf_src or not _os.path.exists(pdf_src):
            try:
                from services.pdf_router import get_pdf_path
                pdf_src = get_pdf_path(os_id, clean_folio)
            except Exception:
                pass
        if not pdf_src or not _os.path.exists(pdf_src):
            from pathlib import Path
            for search_dir in [
                _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', '..', 'PDFs'),
                _os.path.join(_os.path.expanduser('~'), 'Documents', 'PESA', 'PDFs'),
                r"D:\Ordenes De Servicio\uploads",
                r"C:\PesaServidorCentral\PDF_OS",
            ]:
                candidate = Path(search_dir) / f'{clean_folio}.pdf'
                if candidate.exists():
                    pdf_src = str(candidate)
                    break

        if (not pdf_src or not _os.path.exists(pdf_src)) and clean_folio.upper().startswith(("OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "ENT-OSOB-", "ENT-OSOCC-", "ENT-OSOI-", "ENT-OSOCS-")):
            try:
                from services.pdf_router import regenerar_pdf_orden
                gen_path = regenerar_pdf_orden(clean_folio, force=False)
                if gen_path and _os.path.exists(gen_path):
                    pdf_src = gen_path
            except Exception as exc_gen:
                logger.warning("No se pudo generar PDF OSOB/OSOCC para %s: %s", clean_folio, exc_gen)

        if not pdf_src or not _os.path.exists(pdf_src):
            QMessageBox.warning(
                self, "PDF no encontrado",
                f"No se encontró el PDF para el folio {clean_folio}.\n"
                "Genera primero el PDF desde la pantalla de captura o espera a que el técnico sincronice."
            )
            return

        # 2. Extraer datos con redundancia máxima:
        # A) De la fila de la tabla o row_data (cliente, servicio, modelo, id_equipo, numero_cca)
        cliente_val = ""
        servicio_val = ""
        id_equipo_val = ""
        modelo_val = ""
        cca_val = ""

        if row_data and len(row_data) > 5:
            c_cand = str(row_data[2] or "").strip()
            s_cand = str(row_data[5] or "").strip()
            if c_cand and c_cand not in ("--", "None", "null"):
                cliente_val = c_cand
            if s_cand and s_cand not in ("--", "None", "null"):
                servicio_val = s_cand
            if len(row_data) > 21 and row_data[21]:
                modelo_val = str(row_data[21] or "").strip()
            if len(row_data) > 26 and row_data[26]:
                id_cand = str(row_data[26] or "").strip()
                if id_cand not in ("--", "None", "null", "N/A"):
                    id_equipo_val = id_cand
            if len(row_data) > 28 and row_data[28]:
                cca_val = str(row_data[28] or "").strip()

        # Inspección directa en los items de la tabla QTreeWidget
        try:
            matched_items = self._table.findItems(clean_folio, Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive, self._COL_FOLIO)
            for it in matched_items:
                c_txt = it.text(self._COL_CLIENTE).strip()
                s_txt = it.text(self._COL_SERVICIO).strip()
                if (not c_txt or c_txt in ("--", "None")) and it.parent():
                    c_txt = it.parent().text(self._COL_CLIENTE).strip()
                if (not s_txt or s_txt in ("--", "None")) and it.parent():
                    s_txt = it.parent().text(self._COL_SERVICIO).strip()
                if c_txt and c_txt not in ("--", "None") and not cliente_val:
                    cliente_val = c_txt
                if s_txt and s_txt not in ("--", "None") and not servicio_val:
                    servicio_val = s_txt
        except Exception:
            pass

        # B) Respaldo directo en BD PostgreSQL (solo cuando NO corre en modo API Render)
        try:
            if (not use_api_only) and _DEPS_OK and _db_pool:
                conn = _db_pool.get_connection()
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT 
                            cl.razon_social,
                            COALESCE(ts.nombre, os.tipo_servicio),
                            COALESCE(os.id_equipo, os.indicador_id, ''),
                            os.datos_tecnicos_json,
                            COALESCE(os.numero_cca, ''),
                            COALESCE(os.modelo, '')
                        FROM ordenes_servicio os
                        LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                        LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                        WHERE os.folio_os = %s OR os.id = %s
                        LIMIT 1
                    """, (clean_folio, os_id))
                    row_db = cur.fetchone()
                    if row_db:
                        if row_db[0] and not cliente_val:
                            cliente_val = str(row_db[0]).strip()
                        if row_db[1] and not servicio_val:
                            servicio_val = str(row_db[1]).strip()
                        col_id = row_db[2]
                        if col_id and str(col_id).strip() not in ("", "None", "NULL", "N/A", "--") and not id_equipo_val:
                            id_equipo_val = str(col_id).strip()
                        if row_db[4] and not cca_val:
                            cca_val = str(row_db[4]).strip()
                        if row_db[5] and not modelo_val:
                            modelo_val = str(row_db[5]).strip()

                        dt_json = row_db[3]
                        if dt_json:
                            dj = json.loads(dt_json) if isinstance(dt_json, str) else dt_json
                            if isinstance(dj, dict):
                                if not id_equipo_val:
                                    id_equipo_val = str(dj.get('id_indicador') or dj.get('id_equipo') or dj.get('numero_economico') or '').strip()
                                    if not id_equipo_val and isinstance(dj.get('datos_instrumento'), dict):
                                        id_equipo_val = str(dj['datos_instrumento'].get('id_indicador') or dj['datos_instrumento'].get('id_equipo') or '').strip()
                                    if not id_equipo_val and isinstance(dj.get('datos_metrologicos'), dict):
                                        id_equipo_val = str(dj['datos_metrologicos'].get('id_indicador') or dj['datos_metrologicos'].get('id_equipo') or '').strip()
                                if not cca_val:
                                    cca_val = str(dj.get('numero_cca') or dj.get('folio_cca') or dj.get('cca') or '').strip()
                _db_pool.release_connection(conn)
        except Exception as exc_db:
            logger.warning("Error consultando BD para nomenclatura de PDF %s: %s", clean_folio, exc_db)

        # C) Generar nombre estricto centralizado: {FOLIO}-{EMPRESA}-{ID}-{SERVICIO}[-{CCA}].pdf
        suggested_name = construir_nombre_pdf_estricto(
            folio=clean_folio,
            cliente=cliente_val,
            id_equipo=id_equipo_val,
            servicio=servicio_val,
            ruta_pdf_disco=pdf_src,
            cca=cca_val,
            modelo=modelo_val,
        )

        # Diálogo de guardado sugiriendo el nombre de archivo predeterminado
        from PyQt6.QtCore import QStandardPaths
        downloads_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        default_path = _os.path.join(downloads_dir, suggested_name) if downloads_dir else suggested_name

        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Descargar PDF — {clean_folio}",
            default_path,
            "Archivos PDF (*.pdf)",
        )
        if not dest_path:
            return  # canceló

        # 3. Guardar / copiar el archivo
        try:
            shutil.copy2(pdf_src, dest_path)
        except Exception as exc:
            QMessageBox.critical(
                self, "Error al guardar",
                f"No se pudo guardar el archivo PDF:\n{exc}"
            )
            return

        # 4. Registrar en BD, marcar AUDITADA_ADMIN y sincronizar recepcion_descargas
        self._marcar_auditada_admin(clean_folio)
        self._registrar_descarga_externa_bg(
            [clean_folio],
            tipo_descarga="PDF",
            nombre_archivo=_os.path.basename(dest_path),
        )

        QMessageBox.information(
            self, "PDF Descargado",
            f"PDF guardado exitosamente como:\n{dest_path}\n\n"
            "Estatus de la orden actualizado a 'Abierto' (✓✓ Verde)."
        )

    def _confirmar_pdf_recibido(self, os_id: int, folio: str) -> None:
        """Marca manualmente la orden como PDF recibido / abierto por administración."""
        self._marcar_auditada_admin(folio)
        QMessageBox.information(
            self, "Estatus Actualizado",
            f"La orden {folio} ha sido actualizada a 'Abierto' (✓✓ Verde) en el sistema."
        )

    def _abrir_captura_digital(self, os_id, folio: str, row_data: tuple = None) -> None:
        """Abre el diálogo de captura digital interactiva para la OS indicada.
        Antes de abrir, verifica que la OS exista en la BD para evitar abrir
        un diálogo de una orden huérfana (eliminada remotamente).
        """
        # ── Verificación de existencia: evitar abrir captura de orden huérfana ───
        if folio:
            try:
                _conn_chk = _db_pool.get_connection()
                try:
                    with _conn_chk.cursor() as _cur_chk:
                        _cur_chk.execute(
                            "SELECT id FROM ordenes_servicio WHERE folio_os = %s",
                            (folio.strip(),)
                        )
                        _exists = _cur_chk.fetchone()
                    _conn_chk.commit()
                finally:
                    _db_pool.release_connection(_conn_chk)

                if not _exists:
                    # Orden eliminada remotamente — purgar de la vista sin error bloqueante
                    logger.warning("_abrir_captura_digital: OS huérfana '%s' (eliminada en servidor). Purgar del tree.", folio)
                    self._remove_folio_from_tree(folio)
                    QMessageBox.information(
                        self, "Orden no encontrada",
                        f"La orden {folio} ya no existe en el servidor.\n"
                        "La tabla se actualizó automáticamente."
                    )
                    self._async_refresh(load_filters=False, force=True)
                    return
            except Exception as _exc_chk:
                logger.warning("_abrir_captura_digital: no se pudo verificar existencia: %s", _exc_chk)

        try:
            from ui.widgets.captura_digital_dialog import CapturaDigitalDialog
        except ImportError as exc:
            QMessageBox.critical(
                self, "Error",
                f"No se pudo cargar el módulo de captura digital:\n{exc}"
            )
            return

        orden_dict = {}
        if row_data and len(row_data) >= 6:
            orden_dict = {
                'fecha': row_data[1] or '',
                'cliente': row_data[2] or '',
                'sucursal': row_data[3] or '',
                'tecnico': row_data[4] or '',
                'tipo_servicio': row_data[5] or ''
            }
            if len(row_data) > 13:
                orden_dict['tipo_instrumento'] = row_data[13]
                orden_dict['marca'] = row_data[14]
                orden_dict['modelo'] = row_data[15]

        folio_upper = str(folio or "").strip().upper()
        folio_base = folio_upper[4:] if folio_upper.startswith("ENT-") else folio_upper
        tipo_srv_upper = str(orden_dict.get('tipo_servicio') or "").strip().upper().replace("Á", "A").replace("Ó", "O")
        if folio_base.startswith("OSOI-") or "OSOI" in tipo_srv_upper or ("INDICADOR" in tipo_srv_upper and any(k in tipo_srv_upper for k in ("REVISION", "OBSERVACION", "DIAGNOSTICO"))):
            try:
                from ui.dialogs.osoi_digital_dialog import OsoiDigitalDialog
                dlg_osoi = OsoiDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
                dlg_osoi.captura_guardada.connect(self.refresh)
                dlg_osoi.exec()
                return
            except Exception as exc_osoi:
                logger.error("Error abriendo OsoiDigitalDialog: %s", exc_osoi)
                QMessageBox.critical(self, "Error", f"No se pudo abrir el Formato de Revisión de Indicador(es):\n{exc_osoi}")
                return

        if folio_base.startswith("OSOCS-") or "OSOCS" in tipo_srv_upper or ("CAJA" in tipo_srv_upper and "SUMADORA" in tipo_srv_upper):
            try:
                from ui.dialogs.osocs_digital_dialog import OsocsDigitalDialog
                dlg_osocs = OsocsDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
                dlg_osocs.captura_guardada.connect(self.refresh)
                dlg_osocs.exec()
                return
            except Exception as exc_osocs:
                logger.error("Error abriendo OsocsDigitalDialog: %s", exc_osocs)
                QMessageBox.critical(self, "Error", f"No se pudo abrir el Formato de Revisión de Caja Sumadora(s):\n{exc_osocs}")
                return

        if folio_base.startswith("OSOCC-") or "OSOCC" in tipo_srv_upper or "OBSERVACIONES CELDA" in tipo_srv_upper or ("DIAGNOSTICO" in tipo_srv_upper and "CELDA" in tipo_srv_upper):
            try:
                from ui.dialogs.osocc_digital_dialog import OsoccDigitalDialog
                dlg_osocc = OsoccDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
                dlg_osocc.captura_guardada.connect(self.refresh)
                dlg_osocc.exec()
                return
            except Exception as exc_osocc:
                logger.error("Error abriendo OsoccDigitalDialog: %s", exc_osocc)
                QMessageBox.critical(
                    self, "Error",
                    f"No se pudo abrir el Formato de Diagnóstico y Revisión de Celda de Carga:\n{exc_osocc}"
                )
                return

        if folio_upper.startswith("OSOB-") or "OSOB" in tipo_srv_upper or "OBSERVACION" in tipo_srv_upper or ("INSPECCION" in tipo_srv_upper and "BASCULA" in tipo_srv_upper.replace("Á", "A")):
            try:
                from ui.dialogs.osob_digital_dialog import OsobDigitalDialog
                dlg_osob = OsobDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
                dlg_osob.captura_guardada.connect(self.refresh)
                dlg_osob.exec()
                return
            except Exception as exc_osob:
                logger.error("Error abriendo OsobDigitalDialog: %s", exc_osob)
                QMessageBox.critical(
                    self, "Error",
                    f"No se pudo abrir el Formato de Inspección y Revisión de Básculas:\n{exc_osob}"
                )
                return

        if folio_base.startswith("RMA-") or tipo_srv_upper in ("REMISION DE MATERIAL", "ENTREGA REFACCIONES") or "REMISION" in tipo_srv_upper:
            try:
                from ui.dialogs.rma_digital_dialog import RmaDigitalDialog
                dlg_rma = RmaDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
                dlg_rma.captura_guardada.connect(self.refresh)
                dlg_rma.exec()
                return
            except Exception as exc_rma:
                logger.error("Error abriendo RmaDigitalDialog: %s", exc_rma)
                QMessageBox.critical(
                    self, "Error",
                    f"No se pudo abrir el Formato de Remisión de Material (RMA):\n{exc_rma}"
                )
                return

        dlg = CapturaDigitalDialog(os_id=os_id, folio=folio, orden_data=orden_dict, parent=self)
        dlg.captura_guardada.connect(self.refresh)
        dlg.exec()

    def _remove_folio_from_tree(self, folio: str) -> None:
        """Elimina del QTreeWidget la fila (o grupo) que coincide con el folio dado.
        Soporta tanto filas individuales como nodos hijo dentro de lotes."""
        if not hasattr(self, "_table") or not folio:
            return
        folio = folio.strip()
        root = self._table.invisibleRootItem()
        to_remove = []   # (parent_item_or_None, child_item)
        for i in range(root.childCount()):
            top = root.child(i)
            # ¿Es un nodo individual con ese folio?
            if top.text(0).strip() == folio:
                to_remove.append((None, top))
                continue
            # ¿Es un grupo con ese folio como hijo?
            for j in range(top.childCount()):
                child = top.child(j)
                if child.text(0).strip() == folio:
                    to_remove.append((top, child))
        for parent, item in to_remove:
            if parent is None:
                idx = root.indexOfChild(item)
                if idx >= 0:
                    root.takeChild(idx)
            else:
                idx = parent.indexOfChild(item)
                if idx >= 0:
                    parent.takeChild(idx)
                # Si el grupo quedó vacío, también lo eliminamos
                if parent.childCount() == 0:
                    pidx = root.indexOfChild(parent)
                    if pidx >= 0:
                        root.takeChild(pidx)
        logger.info("_remove_folio_from_tree: purgadas %d entrada(s) de folio '%s'",
                    len(to_remove), folio)


    # =========================================================================
    # Filtrado de busqueda (sobre top_entries antes de paginar a 35 filas)
    # =========================================================================
    def _filter_top_entries_by_search(self, top_entries: list, search_term: str) -> list:
        """Filtra lotes y órdenes individuales preservando reglas inteligentes de folio vs texto."""
        term = str(search_term or "").strip().lower()
        if not term:
            return top_entries

        words = term.split()
        _is_numeric_search = term.isdigit()
        _FOLIO_PREFIXES = ("os-", "rma-", "re-", "lp-", "lv-", "osob-", "osocc-", "osoi-", "osocs-", "ent-")
        _is_folio_prefix = any(term.startswith(p) for p in _FOLIO_PREFIXES)
        _folio_only = _is_numeric_search or _is_folio_prefix

        def _factura_de_fila(r) -> str:
            try:
                fol_k = str(r[0] or "").strip()
                if not fol_k:
                    return ""
                fm = getattr(self, "_fechas_meta", {}) or {}
                meta = fm.get(fol_k) or fm.get(fol_k.upper()) or {}
                val = str(meta.get("factura_estatus") or "").strip()
                if val.upper() in ("", "PENDIENTE", "SIN FACTURA", "N/A", "NO APLICA"):
                    return ""
                return val
            except Exception:
                return ""

        def _row_matches_folio(r) -> bool:
            folio_s = str(r[0] or "").lower()
            rango_s = str(r[12] or "").lower() if len(r) > 12 and r[12] else ""
            cca_s = str(r[28] or "").lower() if len(r) > 28 and r[28] else ""
            dve_s = str(r[29] or "").lower() if len(r) > 29 and r[29] else ""
            fact_s = _factura_de_fila(r).lower()
            combined = f"{folio_s} {rango_s} {cca_s} {dve_s} {fact_s}"
            return term in combined

        def _row_matches_general(r) -> bool:
            parts = [
                str(r[0] or ""),
                str(r[2] or ""),
                str(r[3] or ""),
                str(r[4] or ""),
                str(r[5] or ""),
                str(r[12] or "") if len(r) > 12 and r[12] else "",
                str(r[20] or "") if len(r) > 20 and r[20] else "",
                str(r[21] or "") if len(r) > 21 and r[21] else "",
                str(r[25] or "") if len(r) > 25 and r[25] else "",
                str(r[26] or "") if len(r) > 26 and r[26] else "",
                str(r[27] or "") if len(r) > 27 and r[27] else "",
                str(r[28] or "") if len(r) > 28 and r[28] else "",
                str(r[29] or "") if len(r) > 29 and r[29] else "",
                str(r[31] or "") if len(r) > 31 and r[31] else "",
                str(r[36] or "") if len(r) > 36 and r[36] else "",
                _factura_de_fila(r),
            ]
            txt = " ".join(parts).lower()
            return all(w in txt for w in words)

        result = []
        for kind, payload in top_entries:
            if kind == "batch":
                _lid, grp = payload
                rows_grp = grp or []
                matched = any(
                    (_row_matches_folio(r) if _folio_only else _row_matches_general(r))
                    for r in rows_grp
                )
                if not matched and _is_numeric_search and rows_grp:
                    from services.lote_format import extraer_prefijo_folio
                    by_pref: dict[str, list[int]] = {}
                    for r_m in rows_grp:
                        f_m = str(r_m[0] or "")
                        c_m = self._extraer_consecutivo(f_m)
                        if c_m is not None:
                            p_m = extraer_prefijo_folio(f_m)[0] or "OS"
                            by_pref.setdefault(p_m, []).append(c_m)
                    if by_pref:
                        try:
                            s_num = int(term)
                            if any(min(cs) <= s_num <= max(cs) for cs in by_pref.values() if cs):
                                matched = True
                        except ValueError:
                            pass
                if matched:
                    result.append((kind, payload))
            else:
                r = payload
                if _folio_only:
                    if _row_matches_folio(r):
                        result.append((kind, payload))
                else:
                    if _row_matches_general(r):
                        result.append((kind, payload))
        return result

    def _apply_search_filter(self) -> None:
        """Reaplica el filtro de búsqueda con paginación estricta (máx. 35 filas/página)."""
        if not hasattr(self, "_table"):
            return
        self._current_page = 1
        rows_src = self._data_cache.get("rows", self._all_loaded_rows)
        self._fill_table_rows(rows_src)




    # =========================================================================
    # Roles y permisos
    # =========================================================================
    def _is_admin(self) -> bool:
        return _session_has_role("admin")

    def _is_admin_or_logistica(self) -> bool:
        return _session_has_role("admin", "logistica")

    # =========================================================================
    # Acciones sobre OS
    # =========================================================================
    def _quick_edit_os(self, os_id) -> None:
        if not os_id:
            return
        dlg = QuickEditOSDialog(os_id, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if dlg.save_data():
                try:
                    from services.pdf_router import regenerar_pdf
                    from database.connection import db_pool as _dbp
                    conn_r = _dbp.get_connection()
                    folio_os = None
                    try:
                        with conn_r.cursor() as cur_r:
                            cur_r.execute(
                                "SELECT folio_os FROM ordenes_servicio WHERE id = %s",
                                (os_id,)
                            )
                            r = cur_r.fetchone()
                            if r:
                                folio_os = r[0]
                        conn_r.commit()
                    finally:
                        _dbp.release_connection(conn_r)
                    if folio_os:
                        regenerar_pdf(os_id, folio_os, force=True)
                except Exception as pdf_exc:
                    logger.warning("No se pudo regenerar PDF post-QuickEdit: %s", pdf_exc)
                QTimer.singleShot(100, self.refresh)
            else:
                QMessageBox.warning(self, "Error", "No se pudo guardar la orden.")

    def _editar_actividad_os(self, os_id: int, folio: str) -> None:
        """Abre el diálogo de edición de actividad logística para la OS indicada."""
        if not os_id:
            return
        dlg = EditarActividadDialog(os_id, folio, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            # Refrescar la tabla para mostrar la nueva fecha/técnico
            QTimer.singleShot(80, self.refresh)

    # =========================================================================
    # Helpers de selección múltiple (checkboxes)
    # =========================================================================

    def _place_header_checkbox(self, table: QTreeWidget) -> None:
        """Coloca el QCheckBox maestro dentro de la celda de cabecera col 0."""
        try:
            header = table.header()
            rect = header.sectionViewportPosition(self._COL_CHK)
            self._chk_all.setParent(header)
            self._chk_all.move(rect + 8, (header.height() - 16) // 2)
            self._chk_all.show()
        except Exception:
            pass

    def _on_tree_item_double_click(self, item: QTreeWidgetItem, col: int) -> None:
        """Doble clic en item del arbol: abre edicion si es fila individual."""
        os_id = item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole)
        if os_id:
            self._quick_edit_os(os_id)

    def _get_selected_rows(self) -> list[dict]:
        """Devuelve lista de {folio, os_id, has_pdf} de las filas marcadas sin duplicados (soporta lotes)."""
        seen_folios = set()
        selected = []

        def _collect(item: QTreeWidgetItem) -> None:
            w = self._table.itemWidget(item, self._COL_CHK)
            if w:
                chk = w.findChild(QCheckBox)
                if chk and chk.isChecked():
                    all_folios = chk.property("all_folios") or ([chk.property("folio")] if chk.property("folio") else [])
                    all_os_ids = chk.property("all_os_ids") or ([chk.property("os_id")] if chk.property("os_id") else [])
                    pdf_flags  = chk.property("pdf_flags")
                    if pdf_flags is None:
                        pdf_flags = [bool(chk.property("has_pdf"))] * len(all_folios)
                    for f, oid, hp in zip(all_folios, all_os_ids, pdf_flags):
                        f_str = str(f or "").strip()
                        if f_str and f_str not in seen_folios:
                            seen_folios.add(f_str)
                            selected.append({"folio": f_str, "os_id": oid, "has_pdf": bool(hp)})
            for i in range(item.childCount()):
                _collect(item.child(i))

        for idx in range(self._table.topLevelItemCount()):
            _collect(self._table.topLevelItem(idx))
        return selected

    def _on_chk_all_changed(self, state: int) -> None:
        """Selecciona / deselecciona todos los items visibles (padres e hijos)."""
        checked = (state == Qt.CheckState.Checked.value)
        self._table.blockSignals(True)

        def _toggle(item: QTreeWidgetItem) -> None:
            w = self._table.itemWidget(item, self._COL_CHK)
            if w:
                chk = w.findChild(QCheckBox)
                if chk:
                    chk.blockSignals(True)
                    chk.setChecked(checked)
                    chk.blockSignals(False)
            for i in range(item.childCount()):
                _toggle(item.child(i))

        for idx in range(self._table.topLevelItemCount()):
            _toggle(self._table.topLevelItem(idx))

        self._table.blockSignals(False)
        self._update_delete_btn_label()
        self._update_download_zip_btn()

    def _on_row_checkbox_changed(self) -> None:
        """Actualiza el contador del botón de borrado y descarga masiva al marcar/desmarcar filas."""
        self._update_delete_btn_label()
        self._update_download_zip_btn()

    def _update_download_zip_btn(self) -> None:
        """Actualiza el estado y texto del botón 'Descargar Selección (.zip / .rar)'."""
        if not hasattr(self, '_btn_descargar_zip'):
            return
        selected = self._get_selected_rows()
        with_pdf = [s for s in selected if s.get("has_pdf")]
        if with_pdf:
            self._btn_descargar_zip.setEnabled(True)
            self._btn_descargar_zip.setText(f"Descargar Selección ({len(with_pdf)}) (.zip / .rar)")
            self._btn_descargar_zip.setToolTip(f"Descargar y empaquetar {len(with_pdf)} orden(es) con PDF disponible")
        else:
            self._btn_descargar_zip.setEnabled(False)
            if selected:
                self._btn_descargar_zip.setText("Descargar Selección (.zip / .rar)")
                self._btn_descargar_zip.setToolTip("Ninguna de las órdenes seleccionadas tiene PDF disponible")
            else:
                self._btn_descargar_zip.setText("Descargar Selección (.zip / .rar)")
                self._btn_descargar_zip.setToolTip("Selecciona al menos una orden con PDF para descargar en .zip / .rar")

    def _fetch_pdf_bytes_for_os(self, os_id, folio: str) -> bytes | None:
        """
        Obtiene los bytes del PDF de una OS buscando en orden:
        1. Archivo local en disco (services.pdf_router o carpetas estándar).
        2. Campo pdf_b64 en la base de datos PostgreSQL.
        3. Endpoint HTTP de Render: /api/v1/os/{folio}/pdf.
        Retorna bytes si tuvo éxito, o None si no se encontró.
        """
        import os as _os
        import base64
        import urllib.request
        from pathlib import Path

        clean_folio = str(folio or "").strip()
        if not clean_folio:
            return None

        # 1. Archivo local en disco
        try:
            from services.pdf_router import get_pdf_path
            loc_p = get_pdf_path(os_id, clean_folio)
            if loc_p and _os.path.exists(loc_p) and _os.path.getsize(loc_p) > 0:
                with open(loc_p, "rb") as f:
                    return f.read()
        except Exception:
            pass

        for search_dir in [
            _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', '..', 'PDFs'),
            _os.path.join(_os.path.expanduser('~'), 'Documents', 'PESA', 'PDFs'),
            r"C:\PesaServidorCentral\PDF_OS",
            _os.path.join(_os.path.expanduser('~'), 'PesaServidorLocal', 'PDF_OS'),
        ]:
            cand = Path(search_dir) / f"{clean_folio}.pdf"
            if cand.exists() and cand.stat().st_size > 0:
                try:
                    with open(cand, "rb") as f:
                        return f.read()
                except Exception:
                    pass

        # 2. Campo pdf_b64 en PostgreSQL
        if _DEPS_OK and _db_pool:
            try:
                conn = _db_pool.get_connection()
                pdf_b64 = None
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT pdf_b64 FROM ordenes_servicio WHERE folio_os = %s OR id = %s LIMIT 1",
                            (clean_folio, os_id)
                        )
                        row = cur.fetchone()
                        if row and row[0]:
                            pdf_b64 = row[0]
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)

                if pdf_b64:
                    raw = base64.b64decode(pdf_b64)
                    if len(raw) > 100:
                        return raw
            except Exception as exc_db:
                logger.debug("No se pudo obtener pdf_b64 para %s: %s", clean_folio, exc_db)

        # 3. HTTP GET desde Render API (pool persistente)
        try:
            from services.http_client import http_request
            render_url = f"https://pesa-api-za9i.onrender.com/api/v1/os/{clean_folio}/pdf"
            status, _hdrs, raw = http_request("GET", render_url, headers={"User-Agent": "PesaDesktop/1.0"}, timeout=12.0)
            if status == 200 and len(raw) > 100:
                return raw
        except Exception as exc_render:
            logger.debug("No se pudo descargar PDF desde Render para %s: %s", clean_folio, exc_render)

        # 4. Si es OSOB, generar vista previa con osob_pdf_generator si aún no existe en disco
        if clean_folio.upper().startswith(("OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "ENT-OSOB-", "ENT-OSOCC-", "ENT-OSOI-", "ENT-OSOCS-")):
            try:
                from services.pdf_router import regenerar_pdf_orden
                gen_path = regenerar_pdf_orden(clean_folio, force=False)
                if gen_path and _os.path.exists(gen_path) and _os.path.getsize(gen_path) > 100:
                    with open(gen_path, "rb") as f:
                        return f.read()
            except Exception as exc_gen:
                logger.debug("No se pudo generar PDF OSOB en _fetch_pdf_bytes_for_os para %s: %s", clean_folio, exc_gen)

        return None

    def _on_descargar_seleccion_zip(self) -> None:
        """
        Descarga por lotes las órdenes seleccionadas con PDF disponible,
        nombradas con el formato {FOLIO}-{ID_INDICADOR}.pdf (o {FOLIO}.pdf si no tiene indicador),
        y las empaqueta en un archivo .zip (o .rar si WinRAR está instalado).
        Muestra barra de progreso y al finalizar ofrece abrir la carpeta contenedora.
        """
        import os as _os
        import shutil
        import zipfile
        import tempfile
        import subprocess
        from datetime import date
        from PyQt6.QtWidgets import QApplication

        selected = self._get_selected_rows()
        valid_items = [s for s in selected if s.get("has_pdf")]
        if not valid_items:
            valid_items = selected
        if not valid_items:
            QMessageBox.warning(self, "Sin Selección", "No hay órdenes seleccionadas para descargar.")
            return

        today_str = date.today().isoformat()
        rows_by_folio = {
            str(r[0] or "").strip().upper(): r
            for r in (getattr(self, "_all_loaded_rows", None) or [])
            if r and len(r) > 5
        }
        clientes_sel: set[str] = set()
        servicios_sel: list[str] = []
        ccas_sel: list[str] = []
        for s in valid_items:
            row_r = rows_by_folio.get(str(s.get("folio") or "").strip().upper())
            if row_r:
                cli_r = str(row_r[2] or "").strip()
                if cli_r:
                    clientes_sel.add(cli_r)
                srv_r = str(row_r[5] or "").strip()
                if srv_r:
                    servicios_sel.append(srv_r)
                ccas_sel.append(str(row_r[28] or "").strip() if len(row_r) > 28 else "")
        if len(clientes_sel) == 1:
            from services.file_naming import construir_nombre_archivo_lote_zip
            default_name = construir_nombre_archivo_lote_zip(
                [str(s.get("folio") or "").strip() for s in valid_items],
                next(iter(clientes_sel)),
                servicios_sel[0] if servicios_sel else "",
                ccas=ccas_sel,
            )
        else:
            default_name = f"Ordenes_PESA_{today_str}.zip"

        from PyQt6.QtCore import QStandardPaths
        downloads_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        default_path = _os.path.join(downloads_dir, default_name) if downloads_dir else default_name

        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Guardar archivo comprimido",
            default_path,
            "Archivo ZIP (*.zip);;Archivo RAR (*.rar);;Todos los archivos (*.*)"
        )
        if not dest_path:
            return

        is_rar = dest_path.lower().endswith(".rar")
        rar_bin = None
        if is_rar:
            for cand in [
                shutil.which("rar"),
                shutil.which("winrar"),
                r"C:\Program Files\WinRAR\Rar.exe",
                r"C:\Program Files\WinRAR\WinRAR.exe",
                r"C:\Program Files (x86)\WinRAR\Rar.exe",
                r"C:\Program Files (x86)\WinRAR\WinRAR.exe",
            ]:
                if cand and _os.path.exists(cand):
                    rar_bin = cand
                    break

        if is_rar and not rar_bin:
            dest_path = dest_path[:-4] + ".zip"
            is_rar = False

        total = len(valid_items)
        progress = QProgressDialog("Iniciando descarga por lotes...", "Cancelar", 0, total, self)
        progress.setWindowTitle("Descarga Masiva de Órdenes")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.show()
        QApplication.processEvents()

        temp_dir = tempfile.mkdtemp(prefix="pesa_lote_zip_")
        downloaded = []
        failed = []
        usados_zip: dict[str, int] = {}

        try:
            from services.file_naming import desambiguar_nombre_en_zip
            for idx, item in enumerate(valid_items):
                if progress.wasCanceled():
                    break
                folio = str(item.get("folio") or "").strip()
                os_id = item.get("os_id")
                progress.setLabelText(f"Descargando ({idx + 1}/{total}): {folio}...")
                progress.setValue(idx)
                QApplication.processEvents()

                pdf_bytes = self._fetch_pdf_bytes_for_os(os_id, folio)
                if pdf_bytes:
                    row_r = rows_by_folio.get(folio.upper())
                    cli_r = str(row_r[2] or "").strip() if row_r and len(row_r) > 2 else ""
                    srv_r = str(row_r[5] or "").strip() if row_r and len(row_r) > 5 else ""
                    mod_r = str(row_r[21] or "").strip() if row_r and len(row_r) > 21 else ""
                    id_row_r = str(row_r[26] or "").strip() if row_r and len(row_r) > 26 else ""
                    cca_r = str(row_r[28] or "").strip() if row_r and len(row_r) > 28 else ""
                    id_ind = id_row_r or self._get_id_indicador_for_os(os_id, folio)
                    raw_tmp = _os.path.join(temp_dir, f"_raw_{idx}_{folio}.pdf")
                    with open(raw_tmp, "wb") as f_out:
                        f_out.write(pdf_bytes)

                    arc_name = desambiguar_nombre_en_zip(
                        construir_nombre_pdf_estricto(
                            folio=folio,
                            cliente=cli_r,
                            id_equipo=id_ind,
                            servicio=srv_r,
                            ruta_pdf_disco=raw_tmp,
                            cca=cca_r,
                            modelo=mod_r,
                        ),
                        usados_zip,
                    )
                    tmp_file = _os.path.join(temp_dir, arc_name)
                    if raw_tmp != tmp_file:
                        if _os.path.exists(tmp_file):
                            try:
                                _os.remove(tmp_file)
                            except Exception:
                                pass
                        _os.replace(raw_tmp, tmp_file)
                    downloaded.append((tmp_file, arc_name, folio))
                    self._marcar_auditada_admin(folio)
                else:
                    failed.append(folio)

            progress.setValue(total)
            progress.setLabelText("Empaquetando archivo comprimido...")
            QApplication.processEvents()

            if downloaded:
                if is_rar and rar_bin:
                    files_to_add = [p for p, _, _ in downloaded]
                    cmd = [rar_bin, "a", "-ep", dest_path] + files_to_add
                    subprocess.run(cmd, check=True)
                else:
                    if not dest_path.lower().endswith(".zip"):
                        dest_path += ".zip"
                    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        for tmp_file, arc_name, _ in downloaded:
                            zf.write(tmp_file, arcname=arc_name)

        except Exception as exc:
            logger.error("Error durante descarga por lotes: %s", exc)
            QMessageBox.critical(self, "Error de Empaquetado", f"Ocurrió un error al crear el archivo comprimido:\n{exc}")
            return
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            progress.close()

        if downloaded:
            folios_dl = [fol for _, _, fol in downloaded if fol]
            self._registrar_descarga_externa_bg(
                folios_dl,
                tipo_descarga="ZIP",
                nombre_archivo=_os.path.basename(dest_path),
            )
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Descarga por Lotes Exitosa")
            msg_box.setIcon(QMessageBox.Icon.Information)
            msg_text = f"Se descargaron y empaquetaron {len(downloaded)} órdenes exitosamente en:\n\n{dest_path}\n"
            if failed:
                msg_text += f"\nNo se pudo encontrar el PDF de {len(failed)} orden(es):\n" + ", ".join(failed[:8])
            msg_box.setText(msg_text)
            btn_abrir = msg_box.addButton("Abrir Carpeta", QMessageBox.ButtonRole.ActionRole)
            btn_aceptar = msg_box.addButton("Aceptar", QMessageBox.ButtonRole.AcceptRole)
            msg_box.setDefaultButton(btn_abrir)
            msg_box.exec()

            if msg_box.clickedButton() == btn_abrir:
                folder = _os.path.dirname(_os.path.abspath(dest_path))
                try:
                    _os.startfile(folder)
                except Exception:
                    from PyQt6.QtGui import QDesktopServices
                    from PyQt6.QtCore import QUrl
                    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

            QTimer.singleShot(250, self.refresh)
        else:
            QMessageBox.warning(
                self, "Descarga no completada",
                "No se pudo descargar ningún PDF de las órdenes seleccionadas.\n"
                "Verifica que las órdenes estén concluidas y que la conexión esté activa."
            )

    def _update_delete_btn_label(self) -> None:
        """Actualiza el texto y estado del botón 'Eliminar seleccionados'."""
        if not hasattr(self, '_btn_eliminar_sel'):
            return
        n = len(self._get_selected_rows())
        if n > 0:
            self._btn_eliminar_sel.setText(f"Eliminar ({n})")
            self._btn_eliminar_sel.setEnabled(True)
            self._btn_eliminar_sel.setVisible(True)
        else:
            self._btn_eliminar_sel.setText("Eliminar seleccionados")
            self._btn_eliminar_sel.setEnabled(False)
            # Mantener visible para admin para que el botón no "salte" la UI
            if self._is_admin():
                self._btn_eliminar_sel.setVisible(True)

    def _delete_single_os(self, os_id, folio_fallback: str = None) -> None:
        """Elimina una OS individual con cascada en tablas hijas y commit explícito.
        Acepta os_id (int) o folio_fallback (str) como identificador.
        """
        if not self._is_admin():
            return

        # ── Resolver identificador ────────────────────────────────────────────
        # os_id puede ser None cuando la fila viene de un lote físico sin id en el row.
        # En ese caso usamos folio_fallback para buscar el id en la BD.
        _resolved_id = None
        _folio_known = folio_fallback or None

        if os_id:
            try:
                _resolved_id = int(os_id)
            except (TypeError, ValueError):
                _resolved_id = None

        if _resolved_id is None and not _folio_known:
            QMessageBox.warning(self, "Sin ID",
                "No se pudo identificar la orden (ni ID ni folio disponible).")
            return

        resp = QMessageBox.warning(
            self, "âš ï¸  Eliminar Orden",
            "Esta acción es IRREVERSIBLE.\n\n"
            "¿Desea eliminar permanentemente esta orden de servicio?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        # Tablas hijas — SAVEPOINT permite ignorar las que no existen
        _CHILD_TABLES = [
            ("adjuntos_os",      "id_os"),
            ("det_excentricidad", "id_os"),
            ("det_repetibilidad", "id_os"),
            ("det_exactitud",     "id_os"),
            ("historial_ordenes", "id_os"),
            ("historial_os",      "id_os"),
            ("folio_locks",       "folio_os"),   # referencia por texto
        ]
        conn = None
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)   # API correcta del DatabasePool
            with conn.cursor() as cur:
                # Si no tenemos id, buscarlo por folio
                if _resolved_id is None:
                    cur.execute(
                        "SELECT id, folio_os FROM ordenes_servicio WHERE folio_os = %s",
                        (_folio_known,)
                    )
                    row = cur.fetchone()
                    if not row:
                        QMessageBox.warning(self, "No encontrada",
                            f"No existe ninguna orden con folio '{_folio_known}'.")
                        return
                    _resolved_id = row[0]
                    _folio_known = row[1]
                else:
                    cur.execute(
                        "SELECT folio_os FROM ordenes_servicio WHERE id = %s",
                        (_resolved_id,)
                    )
                    frow = cur.fetchone()
                    _folio_known = frow[0] if frow else _folio_known

                # ── BORRADO EN CASCADA ─────────────────────────────────────
                # Si _resolved_id sigue None (no encontrado por folio en BD)
                # abortar con mensaje cláro — evita 'id=None' confuso.
                if _resolved_id is None and not _folio_known:
                    QMessageBox.warning(self, "No encontrada",
                        "No se pudo determinar el identificador de la orden.\n"
                        "Intenta refrescar el dashboard e intentarlo de nuevo.")
                    return

                for tabla, col in _CHILD_TABLES:
                    sp = f"sp_{tabla[:20]}"
                    try:
                        cur.execute(f"SAVEPOINT {sp}")
                        val = _resolved_id if col == "id_os" else _folio_known
                        if val:
                            cur.execute(f"DELETE FROM {tabla} WHERE {col} = %s", (val,))
                        cur.execute(f"RELEASE SAVEPOINT {sp}")
                    except Exception:
                        try: cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        except Exception: pass

                # DELETE principal: preferir por id, pero usar folio como fallback
                if _resolved_id is not None:
                    cur.execute("DELETE FROM ordenes_servicio WHERE id = %s",
                                (_resolved_id,))
                else:
                    # Fallback: borrar por folio_os (es único en la tabla)
                    cur.execute("DELETE FROM ordenes_servicio WHERE folio_os = %s",
                                (_folio_known,))
                rows = cur.rowcount
            conn.commit()
            logger.info("[DELETE] OS id=%s folio=%s eliminada (%d)",
                        _resolved_id, _folio_known, rows)
            if rows == 0:
                QMessageBox.warning(self, "Sin resultado",
                    f"No se encontró la orden '{_folio_known}'. "
                    "Es posible que ya estuviera eliminada.")
            else:
                QMessageBox.information(self, "Listo",
                    f"Orden {_folio_known or _resolved_id} eliminada correctamente.")
            QTimer.singleShot(100, self.refresh)
        except Exception as e:
            if conn:
                try: conn.rollback()
                except Exception: pass
            logger.error("Error eliminando OS id=%s folio=%s: %s",
                         _resolved_id, _folio_known, e)
            QMessageBox.critical(self, "Error al eliminar",
                                 f"No se pudo eliminar la orden:\n\n{e}")
        finally:
            if conn:
                try: _db_pool.release_connection(conn)   # API correcta
                except Exception: pass

    def _cambiar_modalidad_os(self, os_id: int, nueva_modalidad: str) -> None:
        """Cambia la modalidad (Físico / Digital) de una OS individual (solo admin)."""
        if not self._is_admin() or not os_id:
            return
        etiqueta = "Físico (impresión manual)" if nueva_modalidad.upper() == "FISICO" \
                   else "Digital (captura en tablet)"
        resp = QMessageBox.question(
            self, "Cambiar Modalidad",
            f"¿Cambiar esta orden a modalidad {etiqueta}?\n\n"
            "Si se cambia a Digital, la tablet podrá descargarla en la próxima sincronización.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        try:
            with _db_pool.transaction() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE ordenes_servicio
                           SET modalidad    = %s,
                               sync_status  = 'PENDIENTE',
                               updated_at   = NOW()
                         WHERE id = %s
                        """,
                        (nueva_modalidad, os_id),
                    )
                    logger.info("[ADMIN] Modalidad OS id=%s → %s", os_id, nueva_modalidad)
            if _show_toast:
                _show_toast(self, f"Modalidad actualizada a {nueva_modalidad}.", level="success")
            else:
                QMessageBox.information(
                    self, "Listo",
                    f"Modalidad actualizada a {nueva_modalidad}.\n"
                    "La tablet la descargará en la próxima sincronización."
                )
            QTimer.singleShot(100, self.refresh)
        except Exception as e:
            logger.error("Error cambiando modalidad OS %s: %s", os_id, e)
            QMessageBox.critical(self, "Error", f"No se pudo cambiar la modalidad:\n{e}")

    def _on_delete_selected(self) -> None:
        """Elimina en lote las OS marcadas con checkbox (solo admin)."""
        if not self._is_admin():
            return

        seleccionados = self._get_selected_rows()
        if not seleccionados:
            QMessageBox.information(self, "Sin selección",
                                    "Marca al menos un registro para eliminar.")
            return

        n = len(seleccionados)
        folios_str = "\n".join(f"  • {s['folio']}" for s in seleccionados[:20])
        if n > 20:
            folios_str += f"\n  … y {n - 20} más"

        resp = QMessageBox.warning(
            self, "âš ï¸  Confirmar eliminación",
            f"¿Estás seguro de eliminar {n} formato(s) seleccionado(s)?\n\n"
            f"{folios_str}\n\n"
            "Esta acción:\n"
            "  • Eliminará los registros de la base de datos\n"
            "  • Borrará los archivos PDF generados del disco\n"
            "  • Ajustará el consecutivo de folio si corresponde\n\n"
            "Esta acción es IRREVERSIBLE.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        os_ids  = [s["os_id"]  for s in seleccionados if s["os_id"]]
        folios  = [s["folio"]  for s in seleccionados if s["folio"]]
        errores = []

        # ── 1. Borrar archivos PDF del disco ─────────────────────────────────
        import os as _os, pathlib
        _PDF_DIRS = [
            pathlib.Path(r"C:\PesaServidorCentral\PDF_OS"),
            pathlib.Path.home() / "PesaServidorLocal" / "PDF_OS",
        ]
        for folio in folios:
            for pdf_dir in _PDF_DIRS:
                pdf_path = pdf_dir / f"{folio}.pdf"
                try:
                    if pdf_path.exists():
                        pdf_path.unlink()
                        logger.info("[DELETE] PDF eliminado: %s", pdf_path)
                except Exception as exc:
                    logger.warning("[DELETE] No se pudo borrar %s: %s", pdf_path, exc)

        # ── 2. Eliminar de la BD (dentro de una transacción atómica) ─────────
        if os_ids:
            try:
                with _db_pool.transaction() as conn:
                    with conn.cursor() as cur:

                        # 2a. Adjuntos — SAVEPOINT para no abortar si la tabla no existe
                        cur.execute("SAVEPOINT sp_adj")
                        try:
                            cur.execute(
                                "DELETE FROM adjuntos_os WHERE id_os = ANY(%s)",
                                (os_ids,)
                            )
                            cur.execute("RELEASE SAVEPOINT sp_adj")
                        except Exception as exc_adj:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_adj")
                            logger.warning("[DELETE] adjuntos_os omitido: %s", exc_adj)

                        # 2b. Órdenes de servicio — sentencia principal
                        cur.execute(
                            "DELETE FROM ordenes_servicio WHERE id = ANY(%s)",
                            (os_ids,)
                        )
                        deleted = cur.rowcount
                        logger.info("[DELETE] %d fila(s) eliminadas de ordenes_servicio", deleted)

                        # 2c. Ajuste del consecutivo de folio ─────────────────
                        cur.execute("SAVEPOINT sp_folio")
                        try:
                            import datetime as _dt
                            anio = _dt.date.today().year
                            prefix = f"OS-{str(anio)[2:]}-"
                            consec_borrados = []
                            for f in folios:
                                if f.startswith(prefix):
                                    try:
                                        consec_borrados.append(int(f[len(prefix):]))
                                    except ValueError:
                                        pass

                            if consec_borrados:
                                min_borrado = min(consec_borrados)
                                cur.execute(
                                    """
                                    SELECT COALESCE(MAX(consecutivo), 0)
                                    FROM ordenes_servicio
                                    WHERE tipo_documento = 'OS'
                                      AND consecutivo IS NOT NULL
                                    """
                                )
                                max_restante = cur.fetchone()[0] or 0
                                nuevo_consec = max(max_restante, min_borrado - 1)
                                cur.execute(
                                    """
                                    INSERT INTO control_folios
                                        (tipo_documento, anio, ultimo_consecutivo)
                                    VALUES ('OS', %s, %s)
                                    ON CONFLICT (tipo_documento, anio)
                                    DO UPDATE SET ultimo_consecutivo =
                                        LEAST(control_folios.ultimo_consecutivo,
                                              EXCLUDED.ultimo_consecutivo)
                                    """,
                                    (anio, nuevo_consec),
                                )
                                logger.info(
                                    "[DELETE] Consecutivo ajustado a %d "
                                    "(mín. borrado: %d)",
                                    nuevo_consec, min_borrado
                                )
                            cur.execute("RELEASE SAVEPOINT sp_folio")
                        except Exception as exc_cf:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_folio")
                            logger.warning(
                                "[DELETE] No se pudo ajustar control_folios: %s",
                                exc_cf
                            )
                # -- transaction() hace commit automático al salir sin excepción --
                logger.info("[DELETE] COMMIT OK — eliminadas %d OS: %s",
                            len(os_ids), folios)

            except Exception as exc:
                logger.error("[DELETE] Error al eliminar lote: %s", exc)
                errores.append(str(exc))

        # ── 4. Refrescar tabla y notificar ───────────────────────────────────
        QTimer.singleShot(150, self.refresh)

        if errores:
            QMessageBox.critical(
                self, "Error parcial",
                f"Se eliminaron {n - len(errores)} de {n} registros.\n\n"
                f"Errores:\n" + "\n".join(errores)
            )
        else:
            if _show_toast:
                _show_toast(self, f"Se eliminaron correctamente {n} formato(s).", level="success")
            else:
                QMessageBox.information(
                    self, "Eliminación completada",
                    f"Se eliminaron correctamente {n} formato(s):\n\n{folios_str}"
                )

    def _marcar_auditada_admin(self, folio: str) -> None:
        """
        Marca en segundo plano una orden como AUDITADA_ADMIN (Doble palomita verde)
        en PostgreSQL central y actualiza el QTreeWidget localmente de inmediato.
        """
        clean_folio = str(folio or "").strip()
        if not clean_folio:
            return

        def _do_update():
            if _DEPS_OK and _db_pool:
                try:
                    conn = _db_pool.get_connection()
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                UPDATE ordenes_servicio
                                SET sync_check_status = 'AUDITADA_ADMIN',
                                    fecha_apertura_admin = COALESCE(fecha_apertura_admin, NOW()),
                                    pdf_descargado = TRUE,
                                    auditoria_digital = 'Recibido'
                                WHERE folio_os = %s
                                """,
                                (clean_folio,)
                            )
                        conn.commit()
                    finally:
                        _db_pool.release_connection(conn)
                    logger.info("[AUDIT ADMIN] OS %s marcada como AUDITADA_ADMIN en BD central", clean_folio)
                except Exception as exc:
                    logger.warning("[AUDIT ADMIN] Error al actualizar AUDITADA_ADMIN en BD: %s", exc)

            # Notificar al endpoint de auditoría de Render
            try:
                from services.http_client import http_request
                url = f"https://pesa-api-za9i.onrender.com/api/v1/os/{clean_folio}/auditar"
                http_request(
                    "POST",
                    url,
                    data=b"",
                    headers={"User-Agent": "PesaWindowsERP/1.0", "Content-Type": "application/json"},
                    timeout=5.0,
                )
            except Exception:
                pass

        import threading
        threading.Thread(target=_do_update, daemon=True).start()

        # Actualización visual reactiva inmediata en la tabla
        try:
            for i in range(self._table.topLevelItemCount()):
                p_item = self._table.topLevelItem(i)
                if not p_item:
                    continue
                f_text = p_item.text(self._COL_FOLIO)
                if clean_folio in f_text:
                    p_item.setData(self._COL_SYNC, Qt.ItemDataRole.UserRole, "AUDITADA_ADMIN")
                    p_item.setData(self._COL_SYNC, Qt.ItemDataRole.DisplayRole, "AUDITADA_ADMIN")
                    p_item.setToolTip(self._COL_SYNC, "✓✓ Verde — Abierto por Administración / Oficina en Windows")
                for j in range(p_item.childCount()):
                    c_item = p_item.child(j)
                    if c_item:
                        c_raw = str(c_item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or c_item.text(self._COL_FOLIO).split(" - ")[0]).strip()
                        if c_raw == clean_folio:
                            c_item.setData(self._COL_SYNC, Qt.ItemDataRole.UserRole, "AUDITADA_ADMIN")
                            c_item.setData(self._COL_SYNC, Qt.ItemDataRole.DisplayRole, "AUDITADA_ADMIN")
                            c_item.setToolTip(self._COL_SYNC, "✓✓ Verde — Abierto por Administración / Oficina en Windows")
            self._table.viewport().update()
        except Exception as e_vis:
            logger.debug("[AUDIT ADMIN] Error actualizando vista QTreeWidget: %s", e_vis)

    def _download_and_open_pdf_from_render(self, folio_str: str) -> bool:
        """
        Descarga el PDF de la orden directamente desde Render vía HTTP GET,
        o lo recupera de la base de datos central PostgreSQL (pdf_b64),
        lo almacena en %TEMP%/Pesa_PDFs/{folio}.pdf y lo abre con el visor predeterminado.
        """
        import os
        import sys
        import subprocess
        import pathlib
        import tempfile
        import urllib.request
        import base64

        def _open_file(path: str) -> None:
            try:
                if sys.platform == "win32":
                    os.startfile(path)
                elif sys.platform == "darwin":
                    subprocess.run(["open", path], check=False)
                else:
                    subprocess.run(["xdg-open", path], check=False)
                self._marcar_auditada_admin(clean_folio)
            except Exception as exc:
                logger.warning("_open_file: error abriendo %s: %s", path, exc)

        clean_folio = folio_str.strip()
        if not clean_folio:
            return False

        self._limpiar_cache_temp_folio(clean_folio)

        # Directorio temporal especificado: %TEMP%/Pesa_PDFs
        temp_dir = pathlib.Path(tempfile.gettempdir()) / "Pesa_PDFs"
        temp_dir.mkdir(parents=True, exist_ok=True)
        target_path = temp_dir / f"{clean_folio}.pdf"

        from services.api_client import api_client
        use_api_only = api_client.should_use_api()

        # 1. Estrategia: Base de datos PostgreSQL central (solo si usa BD directa)
        if not use_api_only and _db_pool:
            try:
                conn = _db_pool.get_connection()
                _asegurar_columnas_correo_bd_sync(conn)
                try:
                    with conn.cursor() as cur:
                        try:
                            cur.execute(
                                "SELECT COALESCE(NULLIF(pdf_b64, ''), NULLIF(pdf_base64, '')) "
                                "FROM ordenes_servicio WHERE folio_os = %s",
                                (clean_folio,),
                            )
                        except Exception:
                            conn.rollback()
                            cur.execute(
                                "SELECT pdf_b64 FROM ordenes_servicio WHERE folio_os = %s",
                                (clean_folio,),
                            )
                        row_b64 = cur.fetchone()
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)

                if row_b64 and row_b64[0]:
                    pdf_bytes = base64.b64decode(row_b64[0])
                    if len(pdf_bytes) > 500:
                        tmp_write = target_path.with_suffix(".pdf.tmp")
                        tmp_write.write_bytes(pdf_bytes)
                        os.replace(str(tmp_write), str(target_path))
                        logger.info("PDF obtenido desde PostgreSQL (pdf_b64/pdf_base64) → %s", target_path)
                        _open_file(str(target_path))
                        return True
            except Exception as exc_db:
                logger.warning("Error leyendo pdf_b64 de BD para %s: %s", clean_folio, exc_db)

        # 2. Estrategia: Descarga HTTP GET autenticada desde la API de Render sin caché (tls certifi)
        import time as _time
        ts_bust = int(_time.time() * 1000)
        render_paths = [
            f"/api/v1/ordenes/{clean_folio}/download-pdf?t={ts_bust}",
            f"/api/v1/os/{clean_folio}/pdf?t={ts_bust}",
            f"/api/v1/ordenes/{clean_folio}/pdf?t={ts_bust}",
            f"/api/v1/os/{clean_folio}/download-pdf?t={ts_bust}",
        ]
        for r_path in render_paths:
            try:
                logger.info("Descargando PDF desde Render: %s", r_path)
                resp = api_client.get(
                    r_path,
                    headers={
                        "User-Agent": "PesaWindowsApp/1.0",
                        "Accept": "application/pdf",
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                        "Pragma": "no-cache",
                    },
                    timeout=(10.0, 35.0),
                )
                content = resp.content or b""
                c_type = (resp.headers.get("content-type") or "").lower()
                if resp.status_code == 200 and len(content) > 500 and (content.startswith(b"%PDF") or b"%PDF" in content[:1024] or "pdf" in c_type):
                    tmp_write = target_path.with_suffix(".pdf.tmp")
                    tmp_write.write_bytes(content)
                    os.replace(str(tmp_write), str(target_path))
                    logger.info("PDF descargado exitosamente de Render → %s", target_path)
                    _open_file(str(target_path))
                    return True
            except Exception as exc_http:
                logger.debug("Fallo descarga HTTP desde %s: %s", r_path, exc_http)

        # 3. Estrategia: Adjunto escaneado en BD
        try:
            conn = _db_pool.get_connection()
            _asegurar_columnas_correo_bd_sync(conn)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT adj.ruta_completa
                        FROM adjuntos_os adj
                        JOIN ordenes_servicio os ON adj.id_os = os.id
                        WHERE os.folio_os = %s
                        ORDER BY adj.fecha_adjunto DESC LIMIT 1
                        """,
                        (clean_folio,)
                    )
                    row_adj = cur.fetchone()
                conn.commit()
            finally:
                _db_pool.release_connection(conn)

            if row_adj and row_adj[0] and pathlib.Path(row_adj[0]).exists():
                logger.info("Usando adjunto escaneado: %s", row_adj[0])
                _open_file(row_adj[0])
                return True
        except Exception as exc_adj:
            logger.debug("No se pudo leer adjunto: %s", exc_adj)

        # 4. Estrategia: Archivos locales en disco (carpetas de red)
        _pdf_dirs = [
            pathlib.Path(r"D:\Ordenes De Servicio\uploads"),
            pathlib.Path(r"C:\PesaServidorCentral\PDF_OS"),
            pathlib.Path.home() / "PesaServidorLocal" / "PDF_OS",
            pathlib.Path(tempfile.gettempdir()) / "Pesa_PDFs",
        ]
        for pdir in _pdf_dirs:
            cand = pdir / f"{clean_folio}.pdf"
            if cand.exists() and cand.stat().st_size > 500:
                logger.info("PDF encontrado en disco local: %s", cand)
                _open_file(str(cand))
                return True

        # 5. Si ya existía un archivo en target_path con contenido válido
        if target_path.exists() and target_path.stat().st_size > 500:
            logger.info("Abriendo PDF en caché local previa: %s", target_path)
            _open_file(str(target_path))
            return True

        # 6. Si es un folio OSOB-, OSOCC-, OSOI- u OSOCS-, generar vista previa oficial
        if clean_folio.upper().startswith(("OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "ENT-OSOB-", "ENT-OSOCC-", "ENT-OSOI-", "ENT-OSOCS-")):
            try:
                from services.pdf_router import regenerar_pdf_orden
                gen_path = regenerar_pdf_orden(clean_folio, force=False)
                if gen_path and pathlib.Path(gen_path).exists() and pathlib.Path(gen_path).stat().st_size > 500:
                    logger.info("PDF OSOB/OSOCC generado en vista previa: %s", gen_path)
                    _open_file(str(gen_path))
                    return True
            except Exception as exc_osob_gen:
                logger.warning("Error generando vista previa PDF OSOB/OSOCC para %s: %s", clean_folio, exc_osob_gen)

        return False

    def _open_pdf(self, os_id_or_folio) -> None:
        """
        Abre el PDF de una OS descargándolo desde Render vía HTTP GET a %TEMP%/Pesa_PDFs,
        o consultando la base de datos central PostgreSQL.
        """
        folio_os = None
        if isinstance(os_id_or_folio, str) and os_id_or_folio.strip():
            folio_os = os_id_or_folio.strip()
        elif os_id_or_folio:
            try:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT folio_os FROM ordenes_servicio WHERE id = %s",
                            (os_id_or_folio,)
                        )
                        row = cur.fetchone()
                        if row:
                            folio_os = row[0]
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)
            except Exception as exc:
                logger.warning("_open_pdf: error leyendo folio_os: %s", exc)

        if not folio_os:
            QMessageBox.warning(self, "Error", "No se pudo determinar el folio de la orden.")
            return

        folio_limpio = folio_os.strip()
        if self._download_and_open_pdf_from_render(folio_limpio):
            return

        ans = QMessageBox.question(
            self, "Archivo no encontrado",
            f"No se encontró el archivo PDF para el folio: {folio_limpio}.\n"
            f"No está disponible en la nube (Render) ni en almacenamiento local.\n\n"
            f"El archivo aún no ha sido cargado por el técnico.\n\n"
            f"¿Deseas marcar esta orden como 'En Proceso' para habilitar su captura?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if ans == QMessageBox.StandardButton.Yes:
            try:
                conn = _db_pool.get_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute("""
                            UPDATE ordenes_servicio
                            SET estatus = 'Proceso',
                                estado = 'PROCESO',
                                sync_status = 'PENDIENTE',
                                sync_check_status = 'ASIGNADA',
                                has_pdf = FALSE,
                                pdf_url = NULL,
                                pdf_base64 = NULL,
                                pdf_b64 = NULL,
                                updated_at = NOW()
                            WHERE folio_os = %s
                        """, (folio_limpio,))
                    conn.commit()
                finally:
                    _db_pool.release_connection(conn)

                if _HAS_SYNC and _sync_manager:
                    try:
                        _sync_manager.update_order_status_local(folio_limpio, 'PROCESO')
                    except Exception:
                        pass

                self.refresh(force=True)
                QMessageBox.information(
                    self, "Orden Actualizada",
                    f"La orden {folio_limpio} ha sido marcada como 'En Proceso'."
                )
            except Exception as exc_upd:
                logger.error("Error actualizando orden a En Proceso: %s", exc_upd)
                QMessageBox.critical(self, "Error", f"No se pudo actualizar la orden:\n{exc_upd}")



    # =========================================================================
    # Eventos de la tabla
    # =========================================================================
    def _on_table_context_menu(self, pos: QPoint) -> None:
        item = self._table.itemAt(pos)
        if not item:
            return
        os_id = item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole)
        if not os_id:
            return

        menu = QMenu(self)
        if self._is_admin_or_logistica():
            act_edit = QAction("Editar registro", self)
            act_edit.triggered.connect(lambda: self._quick_edit_os(os_id))
            menu.addAction(act_edit)
        if self._is_admin():
            act_del = QAction("Eliminar permanentemente", self)
            act_del.triggered.connect(lambda: self._delete_single_os(os_id))
            menu.addAction(act_del)
        menu.exec(self._table.viewport().mapToGlobal(pos))

    def _on_row_double_click(self, index) -> None:
        """Doble-clic (legacy para compatibilidad). Delegado a _on_tree_item_double_click."""
        pass  # El QTreeWidget usa itemDoubleClicked -> _on_tree_item_double_click

    def _on_tree_item_double_click_full(self, item: QTreeWidgetItem, col: int) -> None:
        """Doble-clic en item del arbol: abre PDF (fisico) o formulario (digital)."""
        if item.childCount() > 0:
            item.setExpanded(not item.isExpanded())
            return
        os_id = item.data(self._COL_FOLIO, Qt.ItemDataRole.UserRole)
        if not os_id:
            return

        folio     = str(item.data(self._COL_FOLIO, FolioInstrumentoDelegate.ROLE_RAW_FOLIO) or item.text(self._COL_FOLIO).split(" - ")[0]).strip()
        modalidad = item.text(self._COL_MODAL)

        if folio.startswith("LP-"):
            self.lp_selected.emit(int(os_id))
            return

        if folio.upper().startswith(("OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "ENT-OSOB-", "ENT-OSOCC-", "ENT-OSOI-", "ENT-OSOCS-")):
            self._abrir_captura_digital(os_id, folio)
            return

        if modalidad.upper() == "DIGITAL":
            self.os_selected.emit(int(os_id))
        else:
            try:
                import pathlib
                candidates = [
                    pathlib.Path(r"C:\PesaServidorCentral\PDF_OS") / f"{folio}.pdf",
                    pathlib.Path.home() / "PesaServidorLocal" / "PDF_OS" / f"{folio}.pdf",
                ]
                pdf_path = next((p for p in candidates if p.exists()), None)
                if pdf_path:
                    import subprocess, sys
                    if sys.platform == "win32":
                        subprocess.Popen(["start", "", str(pdf_path)], shell=True)
                    else:
                        subprocess.Popen(["xdg-open", str(pdf_path)])
                else:
                    self.os_selected.emit(int(os_id))
            except Exception as exc:
                logger.warning("Error abriendo PDF para OS %s: %s", folio, exc)
                self.os_selected.emit(int(os_id))

    # =========================================================================
    # Navegacion
    # =========================================================================
    def _navigate_to(self, key: str) -> None:
        """Emite la senal navegar_a para que MainWindow cambie de modulo."""
        self.navegar_a.emit(key)

    # =========================================================================
    # Compatibilidad con MainWindow (metodos publicos heredados)
    # =========================================================================
    def get_active_table(self):
        """Retorna la tabla activa (compatibilidad con MainWindow)."""
        return self._table if hasattr(self, "_table") else None

    def apply_responsive_profile(self, profile: str) -> None:
        """Adapta densidad, tarjetas KPI, barra de filtros y columnas según ancho (COMPACT/STANDARD/ULTRAWIDE)."""
        from ui.responsive import ResponsiveProfile, get_density_tokens

        self._responsive_profile = profile
        is_compact = (profile == ResponsiveProfile.COMPACT)
        tokens = get_density_tokens(profile)

        if hasattr(self, "_inner_lay") and self._inner_lay is not None:
            pad = tokens["page_pad"]
            self._inner_lay.setContentsMargins(pad, max(8, pad - 4), pad, max(10, pad))
            self._inner_lay.setSpacing(6 if is_compact else 10)

        if hasattr(self, "_lbl_dash_sub") and self._lbl_dash_sub is not None:
            self._lbl_dash_sub.setVisible(not is_compact)
        for btn_attr in ("_btn_refresh_header", "_btn_sync", "btn_nueva_os"):
            b = getattr(self, btn_attr, None)
            if b is not None:
                b.setFixedHeight(30 if is_compact else 34)
        if hasattr(self, "btn_nueva_os") and self.btn_nueva_os is not None:
            self.btn_nueva_os.setText("+ Nuevo" if is_compact else "+ Nuevo Documento")

        for btn_attr in ("_btn_seg_operacion", "_btn_seg_entrenamiento", "_btn_limpiar_pruebas"):
            b = getattr(self, btn_attr, None)
            if b is not None:
                b.setFixedHeight(26 if is_compact else 32)

        if hasattr(self, "_kpi_row_lay") and self._kpi_row_lay is not None:
            self._kpi_row_lay.setSpacing(8 if is_compact else 12)
        for card in getattr(self, "_kpi_cards", {}).values():
            if hasattr(card, "set_compact"):
                card.set_compact(is_compact)

        if hasattr(self, "_filter_bar_lay") and self._filter_bar_lay is not None:
            self._filter_bar_lay.setContentsMargins(2 if is_compact else 4, 4, 2 if is_compact else 4, 4)
            self._filter_bar_lay.setSpacing(6 if is_compact else 8)
        ctrl_h = 28 if is_compact else 34
        for w_attr in (
            "_combo_criterio_fecha", "_dte_desde", "_dte_hasta", "_search_global",
            "_combo_modal_bar", "_combo_tec_bar", "_combo_estado_global", "_combo_tipo_servicio_bar",
        ):
            w_ctl = getattr(self, w_attr, None)
            if w_ctl is not None:
                w_ctl.setFixedHeight(ctrl_h)
        if hasattr(self, "_combo_criterio_fecha") and self._combo_criterio_fecha is not None:
            self._combo_criterio_fecha.setMinimumWidth(165 if is_compact else 212)
        for b_seg in getattr(self, "_dash_seg_btns", []):
            b_seg.setFixedHeight(24 if is_compact else 28)

        if hasattr(self, "_thead_lay") and self._thead_lay is not None:
            self._thead_lay.setContentsMargins(14 if is_compact else 20, 6 if is_compact else 12, 12 if is_compact else 16, 6 if is_compact else 12)
        if hasattr(self, "_pbar_lay") and self._pbar_lay is not None:
            self._pbar_lay.setContentsMargins(12 if is_compact else 16, 5 if is_compact else 8, 12 if is_compact else 16, 5 if is_compact else 8)

        if hasattr(self, "_table") and self._table is not None:
            tbl = self._table
            hdr = tbl.header()
            hdr.setFixedHeight(34 if is_compact else 40)
            if is_compact:
                self._W_ACCIONES = 200
                tbl.setColumnHidden(self._COL_SUCURSAL, True)
                tbl.setColumnHidden(self._COL_MODAL, True)
                if hasattr(self, "_wrap_delegate"):
                    self._wrap_delegate.set_combine_sucursal_col(self._COL_SUCURSAL)
                hdr.setSectionResizeMode(self._COL_CLIENTE, QHeaderView.ResizeMode.Stretch)
                hdr.setSectionResizeMode(self._COL_SUCURSAL, QHeaderView.ResizeMode.Interactive)
                tbl.setColumnWidth(self._COL_CHK, 28)
                tbl.setColumnWidth(self._COL_FOLIO, 206)
                tbl.setColumnWidth(self._COL_FECHA, 146)
                tbl.setColumnWidth(self._COL_TECNICO, 96)
                tbl.setColumnWidth(self._COL_SERVICIO, 110)
                tbl.setColumnWidth(self._COL_ESTADO, 88)
                tbl.setColumnWidth(self._COL_SYNC, 76)
                tbl.setColumnWidth(self._COL_DESCARGA, 86)
                tbl.setColumnWidth(self._COL_ACCIONES, self._W_ACCIONES)
            else:
                self._W_ACCIONES = 228
                tbl.setColumnHidden(self._COL_SUCURSAL, False)
                tbl.setColumnHidden(self._COL_MODAL, False)
                if hasattr(self, "_wrap_delegate"):
                    self._wrap_delegate.set_combine_sucursal_col(None)
                hdr.setSectionResizeMode(self._COL_CLIENTE, QHeaderView.ResizeMode.Interactive)
                hdr.setSectionResizeMode(self._COL_SUCURSAL, QHeaderView.ResizeMode.Stretch)
                tbl.setColumnWidth(self._COL_CHK, 32)
                tbl.setColumnWidth(self._COL_FOLIO, 290)
                tbl.setColumnWidth(self._COL_FECHA, 174)
                tbl.setColumnWidth(self._COL_CLIENTE, 152)
                tbl.setColumnWidth(self._COL_SUCURSAL, 200)
                tbl.setColumnWidth(self._COL_TECNICO, 128)
                tbl.setColumnWidth(self._COL_SERVICIO, 156)
                tbl.setColumnWidth(self._COL_MODAL, 94)
                tbl.setColumnWidth(self._COL_ESTADO, 110)
                tbl.setColumnWidth(self._COL_SYNC, self._W_SYNC)
                tbl.setColumnWidth(self._COL_DESCARGA, self._W_DESCARGA)
                tbl.setColumnWidth(self._COL_ACCIONES, self._W_ACCIONES)
            if hasattr(self, "_resize_debounce_timer"):
                self._resize_debounce_timer.start()

    def closeEvent(self, event) -> None:
        try:
            if hasattr(self, "_auto_sync_timer") and self._auto_sync_timer is not None:
                self._auto_sync_timer.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_loader", None) is not None and self._loader.isRunning():
                self._loader.requestInterruption()
                self._loader.wait(2500)
        except Exception:
            pass
        super().closeEvent(event)
