# -*- coding: utf-8 -*-
"""
control_recepcion_tab.py — Módulo "Control de Recepción" para Windows PyQt6 (v4.1.0).

Reemplaza la hoja manual de Excel con seguimiento automático en tiempo real
desde PostgreSQL, edición en línea por Admin y Recepción, paginación (50 grupos/pág.),
guardado asíncrono sin bloqueos (QThreadPool) y exportación fiel a Excel (.xlsx).

Diseño 100% Apple Minimalista en Modo Claro y Modo Oscuro (cero fondos blancos hardcoded).
"""
from __future__ import annotations

import logging
import math
import re
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import (
    QDate,
    QObject,
    QRect,
    QRectF,
    QRunnable,
    QSettings,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.control_recepcion_service import (
    ControlRecepcionDesktopRepo,
    calcular_kpis_control_recepcion,
    exportar_buscador_facturas_xlsx,
    exportar_control_recepcion_xlsx,
    exportar_historial_descargas_xlsx,
    filtrar_filas_control_recepcion,
    formatear_fecha_corta_es,
    formatear_fecha_hora_corta_es,
    now_mexico_naive,
)
from services.folio_2027_service import sanitizar_folio_archivo

logger = logging.getLogger(__name__)

# ── Columnas de Control de Recepción (0..10 originales + 11..12 trazabilidad) ─
_COL_EMPRESA = 0
_COL_SERVICIO = 1
_COL_CANT = 2
_COL_FOLIOS = 3
_COL_RESP = 4
_COL_FACTURA = 5
_COL_CERT_BS = 6
_COL_CONF_OS = 7
_COL_ESCANEADA = 8
_COL_REALIZADAS = 9
_COL_EN_BLANCO = 10
_COL_FECHAS = 11
_COL_DESCARGA = 12

_HEADERS = [
    "Empresa",
    "Servicio",
    "Cant.",
    "Folios Asignados",
    "Responsable",
    "Factura",
    "Cert. B&S",
    "Confirmada",
    "Escaneo",
    "Hechas",
    "En blanco",
    "Creado / Firmado",
    "Descarga",
]

_STRETCH_COLS = frozenset({_COL_EMPRESA, _COL_SERVICIO, _COL_FOLIOS, _COL_RESP})

_FIXED_COL_WIDTHS: dict[int, int] = {
    _COL_CANT: 56,
    _COL_FACTURA: 114,
    _COL_CERT_BS: 108,
    _COL_CONF_OS: 90,
    _COL_ESCANEADA: 86,
    _COL_REALIZADAS: 68,
    _COL_EN_BLANCO: 80,
    _COL_FECHAS: 188,
    _COL_DESCARGA: 184,
}

_MIN_STRETCH_WIDTHS: dict[int, int] = {
    _COL_EMPRESA: 165,
    _COL_SERVICIO: 120,
    _COL_FOLIOS: 165,
    _COL_RESP: 120,
}

_LEFT_ALIGN_COLS = frozenset({_COL_EMPRESA, _COL_SERVICIO, _COL_FOLIOS, _COL_RESP, _COL_FECHAS})

_ROLE_ROW_KIND = Qt.ItemDataRole.UserRole + 1     # "date_header" | "data"
_ROLE_ROW_DATA = Qt.ItemDataRole.UserRole + 2     # dict fila completa / resumen fecha
_ROLE_STATUS_KIND = Qt.ItemDataRole.UserRole + 3  # "pendiente" | "ok" | "partial" | "zero" | "na" | "neutral"
_ROLE_ROW_STATE = Qt.ItemDataRole.UserRole + 4    # "green" | "amber" | "red"

_KPI_TITLES_CORTOS: dict[str, str] = {
    "factura": "Pendientes de Factura",
    "cert_bs": "Certificados B&S Pendientes",
    "confirmacion": "Sin Confirmar OS",
    "escaneo": "Faltan de Escaneo / PDF",
}


def calcular_estado_semaforo_fila(fila: dict[str, Any]) -> str:
    """Retorna el estado global de la fila para el semáforo lateral ('green' | 'amber' | 'red')."""
    en_blanco = int(fila.get("no_os_en_blanco") or 0)
    esc_ok = bool(fila.get("check_os_escaneada"))
    if "escaneadas_count" in fila and fila.get("escaneadas_count") is not None:
        esc_cnt = int(fila.get("escaneadas_count") or 0)
    else:
        lbl = str(fila.get("check_os_escaneada_label") or "")
        try:
            esc_cnt = int(lbl.split("/", 1)[0]) if "/" in lbl else (1 if esc_ok else 0)
        except Exception:
            esc_cnt = 1 if esc_ok else 0

    if en_blanco > 0 or (not esc_ok and esc_cnt <= 0):
        return "red"

    fact_raw = str(fila.get("factura") or "PENDIENTE").strip().upper()
    fact_pend = bool(fila.get("factura_pendiente")) or fact_raw == "PENDIENTE"
    cert_raw = str(fila.get("certificado_bs") or "N/A").strip().upper()
    cert_pend = bool(fila.get("certificado_bs_pendiente")) or cert_raw == "PENDIENTE"
    conf_ok = bool(fila.get("confirmacion_os"))

    if en_blanco == 0 and esc_ok and not fact_pend and not cert_pend and conf_ok:
        return "green"
    return "amber"


def _make_export_icon(color_hex: str) -> QIcon:
    """Icono vectorial monocromático minimalista (descarga / hoja) para Exportar Excel."""
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color_hex), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    # Bandeja inferior
    p.drawLine(3, 12, 13, 12)
    p.drawLine(3, 10, 3, 12)
    p.drawLine(13, 10, 13, 12)
    # Flecha de descarga centrada
    p.drawLine(8, 3, 8, 9)
    p.drawLine(5, 7, 8, 10)
    p.drawLine(11, 7, 8, 10)
    p.end()
    return QIcon(pm)


def _get_last_download_dir() -> Path:
    try:
        settings = QSettings("BasculasPESA", "ServiciosPESA")
        saved = str(settings.value("recepcion/last_download_dir", "") or "").strip()
        if saved:
            p = Path(saved)
            if p.is_dir():
                return p
    except Exception:
        pass
    dl = Path.home() / "Downloads"
    return dl if dl.is_dir() else (Path.home() / "Desktop")


def _set_last_download_dir(file_path: str) -> None:
    try:
        parent = str(Path(file_path).resolve().parent)
        QSettings("BasculasPESA", "ServiciosPESA").setValue("recepcion/last_download_dir", parent)
    except Exception:
        pass


def _recompute_fila_filenames(fila: dict[str, Any]) -> None:
    """Recalcula cca_anotado, nombre_archivo_sugerido y nombre_zip_sugerido tras editar Cert. B&S."""
    from services.file_naming import (
        construir_nombre_archivo_lote_zip,
        construir_nombre_archivo_pdf,
        extraer_cca_anotado,
        extraer_id_instrumento,
    )

    empresa = str(fila.get("empresa") or "").strip()
    srv_grp = str(fila.get("tipo_servicio") or fila.get("tipo_servicio_raw") or "").strip()
    es_lote = bool(fila.get("es_lote")) or len(fila.get("folios_lista") or []) > 1
    rec_meta = {"certificado_bs": fila.get("certificado_bs") or ""}

    folios_det = fila.get("folios_detalle")
    folios_lista: list[str] = []
    ccas: list[Optional[str]] = []
    if isinstance(folios_det, list) and folios_det:
        for det in folios_det:
            if not isinstance(det, dict):
                continue
            fol = str(det.get("folio") or "").strip()
            if not fol:
                continue
            folios_lista.append(fol)
            id_inst = str(det.get("id_instrumento") or "").strip() or extraer_id_instrumento(det)
            srv_x = str(det.get("tipo_servicio") or srv_grp).strip()
            ord_stub = {
                "folio_os": fol,
                "empresa": empresa,
                "id_instrumento": id_inst,
                "tipo_servicio": srv_x,
                "numero_cca": det.get("cca_anotado") or "",
            }
            cca_x = extraer_cca_anotado(ord_stub, rec_meta, es_lote=es_lote)
            det["id_instrumento"] = id_inst
            det["tipo_servicio"] = srv_x
            det["cca_anotado"] = cca_x
            det["nombre_archivo_sugerido"] = construir_nombre_archivo_pdf(
                ord_stub, rec_meta, es_lote=es_lote
            )
            ccas.append(cca_x)
        fila["nombre_zip_sugerido"] = construir_nombre_archivo_lote_zip(
            folios_lista, empresa, srv_grp, ccas=ccas
        )


def _estado_descarga_fila(fila: dict[str, Any]) -> tuple[str, int, int]:
    """Determina estado de descarga de una fila/grupo: ('none'|'partial'|'full', descargados, disponibles)."""
    if not isinstance(fila, dict):
        return ("none", 0, 0)
    folios_det, pdfs_disp = _normalize_folios_detalle(fila)
    con_pdf = [d for d in folios_det if isinstance(d, dict) and d.get("tiene_pdf")]
    tot_con_pdf = len(con_pdf) if con_pdf else max(0, int(pdfs_disp or 0))
    if tot_con_pdf <= 0:
        return ("none", 0, 0)

    row_dl = (
        int(fila.get("total_descargas") or 0) > 0
        or bool(str(fila.get("ultimo_descargado_at") or "").strip())
        or bool(fila.get("fue_descargado"))
    )
    ultimo_tipo = str(fila.get("ultimo_tipo_descarga") or "").strip().upper()
    if ultimo_tipo == "ZIP" and row_dl:
        return ("full", tot_con_pdf, tot_con_pdf)

    if con_pdf:
        desc_cnt = sum(
            1
            for d in con_pdf
            if int(d.get("total_descargas") or 0) > 0
            or bool(str(d.get("ultimo_descargado_at") or "").strip())
            or bool(d.get("fue_descargado"))
        )
        if desc_cnt >= len(con_pdf):
            return ("full", desc_cnt, len(con_pdf))
        if desc_cnt > 0:
            return ("partial", desc_cnt, len(con_pdf))
        if row_dl:
            return ("full", len(con_pdf), len(con_pdf))
        return ("none", 0, len(con_pdf))

    return ("full", tot_con_pdf, tot_con_pdf) if row_dl else ("none", 0, tot_con_pdf)


def clasificar_estado_descarga_grupo(grupo: dict[str, Any]) -> str:
    """
    Clasifica en tiempo real un grupo/orden de Control de Recepción:
      - 'SIN_PDF': pdfs_disponibles == 0
      - 'NO_DESCARGADA': pdfs_disponibles >= 1 y descargados == 0
      - 'PARCIAL': lote con pdfs_disponibles >= 2 y 0 < descargados < pdfs_disponibles
      - 'DESCARGADA': todos los PDFs disponibles descargados (o lote .zip descargado)
    """
    state_raw, desc_cnt, pdfs_disp = _estado_descarga_fila(grupo)
    if pdfs_disp <= 0:
        return "SIN_PDF"
    if state_raw == "none" or desc_cnt <= 0:
        return "NO_DESCARGADA"
    if state_raw == "partial" and pdfs_disp > 1 and 0 < desc_cnt < pdfs_disp:
        return "PARCIAL"
    return "DESCARGADA"


def _resumen_descarga_grupo(grupo: dict[str, Any]) -> tuple[str, int, int, list[dict[str, Any]]]:
    """Retorna `(estado, descargados_count, pdfs_disponibles, folios_detalle_norm)`."""
    state_raw, desc_cnt, pdfs_disp = _estado_descarga_fila(grupo)
    folios_det, _ = _normalize_folios_detalle(grupo)
    if pdfs_disp <= 0:
        est = "SIN_PDF"
    elif state_raw == "none" or desc_cnt <= 0:
        est = "NO_DESCARGADA"
    elif state_raw == "partial" and pdfs_disp > 1 and 0 < desc_cnt < pdfs_disp:
        est = "PARCIAL"
    else:
        est = "DESCARGADA"
    return (est, desc_cnt, pdfs_disp, folios_det)


class _NoHScrollBody(QWidget):
    """Contenedor interno para QScrollArea vertical que garantiza 0 desborde horizontal."""

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        sh = super().minimumSizeHint()
        return QSize(0, sh.height())


def _normalize_folios_detalle(fila: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Normaliza folios_detalle asegurando metadatos de nombrado y retorna (detalle, pdfs_disponibles)."""
    from services.file_naming import (
        construir_nombre_archivo_pdf,
        extraer_cca_anotado,
        extraer_id_instrumento,
    )

    empresa = str(fila.get("empresa") or "").strip()
    srv_grp = str(fila.get("tipo_servicio") or fila.get("tipo_servicio_raw") or "").strip()
    es_lote = bool(fila.get("es_lote")) or len(fila.get("folios_lista") or []) > 1
    rec_meta = {"certificado_bs": fila.get("certificado_bs") or ""}

    raw_det = fila.get("folios_detalle")
    if isinstance(raw_det, list) and raw_det:
        out: list[dict[str, Any]] = []
        for raw_d in raw_det:
            if not isinstance(raw_d, dict) or not raw_d.get("folio"):
                continue
            d = dict(raw_d)
            fol = str(d.get("folio") or "").strip()
            id_inst = str(d.get("id_instrumento") or "").strip() or extraer_id_instrumento(d)
            srv_x = str(d.get("tipo_servicio") or srv_grp).strip()
            ord_stub = {
                "folio_os": fol,
                "empresa": empresa,
                "id_instrumento": id_inst,
                "tipo_servicio": srv_x,
                "numero_cca": d.get("cca_anotado") or "",
            }
            if "cca_anotado" not in d:
                d["cca_anotado"] = extraer_cca_anotado(ord_stub, rec_meta, es_lote=es_lote)
            if not str(d.get("nombre_archivo_sugerido") or "").strip():
                d["nombre_archivo_sugerido"] = construir_nombre_archivo_pdf(
                    ord_stub, rec_meta, es_lote=es_lote
                )
            d["id_instrumento"] = id_inst
            d["tipo_servicio"] = srv_x
            out.append(d)
        disp = fila.get("pdfs_disponibles")
        if disp is None:
            disp = sum(1 for d in out if d.get("tiene_pdf"))
        return out, int(disp or 0)

    folios_lista = [str(x).strip() for x in (fila.get("folios_lista") or []) if str(x).strip()]
    esc_cnt = int(fila.get("escaneadas_count") or 0)
    if not esc_cnt and bool(fila.get("check_os_escaneada")):
        esc_cnt = len(folios_lista) or 1
    out_fb: list[dict[str, Any]] = []
    for idx, fl in enumerate(folios_lista):
        ord_stub = {
            "folio_os": fl,
            "empresa": empresa,
            "id_instrumento": "",
            "tipo_servicio": srv_grp,
        }
        cca_x = extraer_cca_anotado(ord_stub, rec_meta, es_lote=es_lote)
        out_fb.append({
            "folio": fl,
            "tiene_pdf": idx < esc_cnt,
            "id_instrumento": "",
            "tipo_servicio": srv_grp,
            "cca_anotado": cca_x,
            "nombre_archivo_sugerido": construir_nombre_archivo_pdf(ord_stub, rec_meta, es_lote=es_lote),
            "creado_at": fila.get("creado_at"),
            "firmado_at": fila.get("firmado_at"),
            "ultimo_descargado_at": fila.get("ultimo_descargado_at"),
            "ultimo_descargado_por": fila.get("ultimo_descargado_por"),
            "total_descargas": int(fila.get("total_descargas") or 0),
        })
    disp_fb = int(fila.get("pdfs_disponibles")) if fila.get("pdfs_disponibles") is not None else sum(1 for d in out_fb if d["tiene_pdf"])
    return out_fb, max(0, disp_fb)


# ══════════════════════════════════════════════════════════════════════════════
# Workers QThreadPool (cero bloqueo del hilo UI)
# ══════════════════════════════════════════════════════════════════════════════
class _WorkerSignals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)


class _FetchControlTask(QRunnable):
    def __init__(
        self,
        desde: Optional[str],
        hasta: Optional[str],
        limit: int = 1500,
        periodo: Optional[str] = None,
        criterio_fecha: str = "creacion",
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._desde = desde
        self._hasta = hasta
        self._limit = limit
        self._periodo = periodo
        self._criterio_fecha = criterio_fecha

    def run(self) -> None:
        try:
            data = ControlRecepcionDesktopRepo.fetch_control(
                desde=self._desde,
                hasta=self._hasta,
                limit=self._limit,
                periodo=self._periodo,
                criterio_fecha=self._criterio_fecha,
            )
            try:
                self.signals.finished.emit(data)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error cargando Control de Recepción")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _DownloadPdfTask(QRunnable):
    def __init__(self, folio: str, grupo_key: Optional[str], updated_by: str, user_role: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._folio = folio
        self._grupo_key = grupo_key
        self._updated_by = updated_by
        self._user_role = user_role

    def run(self) -> None:
        try:
            pdf_bytes, meta = ControlRecepcionDesktopRepo.descargar_pdf_folio(
                self._folio,
                grupo_key=self._grupo_key,
                updated_by=self._updated_by,
                user_role=self._user_role,
            )
            try:
                self.signals.finished.emit({"bytes": pdf_bytes, "meta": meta, "folio": self._folio})
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error descargando PDF (%s)", self._folio)
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _DownloadZipTask(QRunnable):
    def __init__(
        self,
        folios: list[str],
        grupo_key: Optional[str],
        empresa: str,
        updated_by: str,
        user_role: str,
        servicio: str = "",
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._folios = list(folios or [])
        self._grupo_key = grupo_key
        self._empresa = empresa
        self._servicio = servicio
        self._updated_by = updated_by
        self._user_role = user_role

    def run(self) -> None:
        try:
            zip_bytes, meta = ControlRecepcionDesktopRepo.descargar_lote_zip(
                self._folios,
                grupo_key=self._grupo_key,
                empresa=self._empresa,
                servicio=self._servicio,
                updated_by=self._updated_by,
                user_role=self._user_role,
            )
            try:
                self.signals.finished.emit({"bytes": zip_bytes, "meta": meta})
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error descargando ZIP lote (%s)", self._grupo_key)
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _PatchControlTask(QRunnable):
    def __init__(self, grupo_key: str, updates: dict[str, Any], updated_by: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._grupo_key = grupo_key
        self._updates = updates
        self._updated_by = updated_by

    def run(self) -> None:
        try:
            res = ControlRecepcionDesktopRepo.patch_grupo(
                grupo_key=self._grupo_key,
                updates=self._updates,
                updated_by=self._updated_by,
            )
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error guardando Control de Recepción (%s)", self._grupo_key)
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _ExportExcelTask(QRunnable):
    def __init__(self, filas: list[dict[str, Any]], output_path: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._filas = filas
        self._output_path = output_path

    def run(self) -> None:
        try:
            out = exportar_control_recepcion_xlsx(self._filas, self._output_path)
            try:
                self.signals.finished.emit(out)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error exportando Control de Recepción a Excel")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _FetchHistorialDescargasTask(QRunnable):
    def __init__(
        self,
        *,
        periodo: str,
        usuario: str,
        tipo: str,
        folio: str,
        q: str,
        page: int,
        limit: int = 35,
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._periodo = periodo
        self._usuario = usuario
        self._tipo = tipo
        self._folio = folio
        self._q = q
        self._page = page
        self._limit = limit

    def run(self) -> None:
        try:
            data = ControlRecepcionDesktopRepo.fetch_historial_descargas(
                periodo=self._periodo,
                usuario=self._usuario,
                tipo=self._tipo,
                folio=self._folio,
                q=self._q,
                page=self._page,
                limit=self._limit,
            )
            try:
                self.signals.finished.emit(data)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error cargando Historial de Descargas")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _RegisterExcelExportTask(QRunnable):
    def __init__(
        self,
        *,
        nombre_archivo: str,
        folios_resumen: str,
        cantidad_archivos: int,
        updated_by: str,
        user_role: str,
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._nombre_archivo = nombre_archivo
        self._folios_resumen = folios_resumen
        self._cantidad_archivos = cantidad_archivos
        self._updated_by = updated_by
        self._user_role = user_role

    def run(self) -> None:
        try:
            res = ControlRecepcionDesktopRepo.registrar_export_excel(
                nombre_archivo=self._nombre_archivo,
                folios_resumen=self._folios_resumen,
                cantidad_archivos=self._cantidad_archivos,
                updated_by=self._updated_by,
                user_role=self._user_role,
            )
            try:
                self.signals.finished.emit(res)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.debug("Registro Excel omitido: %s", exc)


class _ExportHistorialExcelTask(QRunnable):
    def __init__(self, items: list[dict[str, Any]], output_path: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._items = items
        self._output_path = output_path

    def run(self) -> None:
        try:
            out = exportar_historial_descargas_xlsx(self._items, self._output_path)
            try:
                self.signals.finished.emit(out)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error exportando Historial de Descargas a Excel")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _FetchBuscarFacturasTask(QRunnable):
    def __init__(
        self,
        *,
        factura: str,
        cliente: str,
        planta: str,
        servicio: str,
        folio: str,
        desde: Optional[str],
        hasta: Optional[str],
        estado: str,
        page: int,
        limit: int = 35,
    ):
        super().__init__()
        self.signals = _WorkerSignals()
        self._kwargs = {
            "factura": factura,
            "cliente": cliente,
            "planta": planta,
            "servicio": servicio,
            "folio": folio,
            "desde": desde,
            "hasta": hasta,
            "estado": estado,
            "page": page,
            "limit": limit,
        }

    def run(self) -> None:
        try:
            data = ControlRecepcionDesktopRepo.buscar_facturas(**self._kwargs)
            try:
                self.signals.finished.emit(data)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error buscando facturas en Control de Recepción")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


class _ExportFacturasExcelTask(QRunnable):
    def __init__(self, filter_kwargs: dict[str, Any], fallback_items: list[dict[str, Any]], output_path: str):
        super().__init__()
        self.signals = _WorkerSignals()
        self._filters = dict(filter_kwargs or {})
        self._fallback_items = list(fallback_items or [])
        self._output_path = output_path

    def run(self) -> None:
        try:
            from services.api_client import api_client

            if api_client.should_use_api() and self._filters.get("allow_api", True):
                raw_xlsx = ControlRecepcionDesktopRepo.descargar_excel_facturas(
                    factura=self._filters.get("factura", ""),
                    cliente=self._filters.get("cliente", ""),
                    planta=self._filters.get("planta", ""),
                    servicio=self._filters.get("servicio", ""),
                    folio=self._filters.get("folio", ""),
                    desde=self._filters.get("desde"),
                    hasta=self._filters.get("hasta"),
                    estado=self._filters.get("estado", "facturadas"),
                )
                out_p = Path(self._output_path)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(raw_xlsx)
                out = str(out_p)
            else:
                out = exportar_buscador_facturas_xlsx(
                    self._fallback_items,
                    self._output_path,
                    filtros_resumen=self._filters.get("resumen_str", ""),
                )
            try:
                self.signals.finished.emit(out)
            except RuntimeError:
                pass
        except Exception as exc:
            logger.exception("Error exportando Buscador de Facturas a Excel")
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


# ══════════════════════════════════════════════════════════════════════════════
# Delegate QPainter semántico Apple/Linear (0 QWidgets en celdas, Claro & Oscuro)
# ══════════════════════════════════════════════════════════════════════════════
class ControlRecepcionCellDelegate(QStyledItemDelegate):
    """Pinta separadores de fecha, barras de semáforo y píldoras limpias de estado."""

    @staticmethod
    def _draw_pill(
        painter: QPainter,
        rect: QRectF,
        text: str,
        bg_hex: str,
        fg_hex: str,
        font: QFont,
        *,
        dot_hex: Optional[str] = None,
        max_w: Optional[float] = None,
        pill_h: float = 24.0,
    ) -> None:
        fm = QFontMetrics(font)
        pad_x = 9.0
        dot_w = 10.0 if dot_hex else 0.0
        avail = max(32.0, (max_w if max_w is not None else rect.width() - 12.0))
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(16, int(avail - pad_x * 2 - dot_w)))
        tw = fm.horizontalAdvance(elided)
        pw = min(avail, tw + pad_x * 2 + dot_w)
        px = rect.center().x() - pw / 2.0
        py = rect.center().y() - pill_h / 2.0
        pill_r = QRectF(px, py, pw, pill_h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg_hex))
        painter.drawRoundedRect(pill_r, pill_h / 2.0, pill_h / 2.0)

        painter.setFont(font)
        if dot_hex:
            painter.setBrush(QColor(dot_hex))
            painter.drawEllipse(QRectF(px + pad_x - 1.0, rect.center().y() - 3.0, 6.0, 6.0))
            t_rect = QRectF(px + pad_x + 9.0, py, max(10.0, pw - pad_x * 2 - 9.0), pill_h)
            painter.setPen(QColor(fg_hex))
            painter.drawText(t_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        else:
            painter.setPen(QColor(fg_hex))
            painter.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, elided)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        from ui.theme import PALETTE as _P, theme_manager

        is_dark = bool(theme_manager.is_dark)
        kind = index.data(_ROLE_ROW_KIND)
        col = index.column()
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = option.rect
        if kind == "date_header":
            meta = index.data(_ROLE_ROW_DATA)
            if not isinstance(meta, dict):
                meta = {}
            fecha_corta = str(meta.get("fecha_corta") or "")
            fecha_iso = str(meta.get("fecha_iso") or "")
            grupos_n = int(meta.get("grupos") or 0)
            asig_n = int(meta.get("asignadas") or 0)
            real_n = int(meta.get("realizadas") or 0)

            if asig_n > 0 and real_n >= asig_n:
                bar_hex = _P["sem_green_accent"]
                p_bg, p_fg = _P["sem_green_bg"], _P["sem_green_fg"]
            elif real_n <= 0:
                bar_hex = _P["sem_red_accent"]
                p_bg, p_fg = _P["sem_red_bg"], _P["sem_red_fg"]
            else:
                bar_hex = _P["sem_amber_accent"]
                p_bg, p_fg = _P["sem_amber_bg"], _P["sem_amber_fg"]

            painter.fillRect(rect, QColor(_P["date_sep_bg"]))
            painter.setPen(QPen(QColor(_P["date_sep_border"]), 1))
            painter.drawLine(rect.left(), rect.top(), rect.right(), rect.top())
            painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())
            painter.fillRect(QRectF(rect.left(), rect.top(), 3.5, rect.height()), QColor(bar_hex))

            # Píldora derecha de progreso del día
            badge_txt = f"{real_n} / {asig_n} OS realizadas"
            b_font = QFont(option.font)
            b_font.setPixelSize(11)
            b_font.setWeight(QFont.Weight.DemiBold)
            fm_b = QFontMetrics(b_font)
            bw = fm_b.horizontalAdvance(badge_txt) + 20.0
            bh = 22.0
            bx = rect.right() - bw - 14.0
            by = rect.center().y() - bh / 2.0
            b_rect = QRectF(bx, by, bw, bh)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p_bg))
            painter.drawRoundedRect(b_rect, bh / 2.0, bh / 2.0)
            painter.setFont(b_font)
            painter.setPen(QColor(p_fg))
            painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, badge_txt)

            # Fecha izquierda en negrita + subtexto de grupos
            left_x = rect.left() + 14.0
            max_left = max(80.0, bx - left_x - 12.0)
            if fecha_corta:
                bold_txt = f"{fecha_corta} · {fecha_iso}" if (fecha_iso and fecha_corta != fecha_iso) else fecha_corta
                f_bold = QFont(option.font)
                f_bold.setPixelSize(12)
                f_bold.setWeight(QFont.Weight.Bold)
                fm_f = QFontMetrics(f_bold)
                painter.setFont(f_bold)
                painter.setPen(QColor(_P["text_primary"]))
                el_b = fm_f.elidedText(bold_txt, Qt.TextElideMode.ElideRight, int(max_left))
                painter.drawText(
                    QRectF(left_x, rect.top(), max_left, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    el_b,
                )
                sub_x = left_x + fm_f.horizontalAdvance(el_b) + 10.0
                rem_w = bx - sub_x - 10.0
                if rem_w > 40.0:
                    f_sub = QFont(option.font)
                    f_sub.setPixelSize(11)
                    f_sub.setWeight(QFont.Weight.Normal)
                    painter.setFont(f_sub)
                    painter.setPen(QColor(_P["text_secondary"]))
                    sub_txt = f"·  {grupos_n} registro(s)"
                    el_s = QFontMetrics(f_sub).elidedText(sub_txt, Qt.TextElideMode.ElideRight, int(rem_w))
                    painter.drawText(
                        QRectF(sub_x, rect.top(), rem_w, rect.height()),
                        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                        el_s,
                    )
            else:
                f_bold = QFont(option.font)
                f_bold.setPixelSize(12)
                f_bold.setWeight(QFont.Weight.DemiBold)
                painter.setFont(f_bold)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    QRectF(left_x, rect.top(), max_left, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    text,
                )
            painter.restore()
            return

        row_state = str(index.data(_ROLE_ROW_STATE) or "amber")
        fila_meta_row = index.data(_ROLE_ROW_DATA)
        if not isinstance(fila_meta_row, dict):
            fila_meta_row = {}
        dl_state, _dl_cnt, _dl_tot = _estado_descarga_fila(fila_meta_row)
        is_downloaded_row = dl_state in ("full", "partial")

        is_sel_hover = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        if is_sel_hover:
            if dl_state in ("full", "partial"):
                bg_row = QColor(_P["dl_row_hover"])
            else:
                bg_row = QColor(_P["surface_hover"])
        elif dl_state == "full":
            bg_row = QColor(_P["dl_row_bg"])
        elif dl_state == "partial":
            bg_row = QColor(_P["dl_row_partial_bg"])
        elif row_state == "green":
            bg_row = QColor(74, 222, 128, 15) if is_dark else QColor(22, 163, 74, 13)
        else:
            bg_row = QColor(_P["surface"])
        painter.fillRect(rect, bg_row)

        # Barra lateral izquierda de semáforo en la primera columna (EMPRESA)
        if col == _COL_EMPRESA:
            bar_map = {
                "green": _P["sem_green_accent"],
                "amber": _P["sem_amber_accent"],
                "red": _P["sem_red_accent"],
            }
            bar_hex_row = _P["dl_bar_accent"] if is_downloaded_row else bar_map.get(row_state, _P["sem_amber_accent"])
            painter.fillRect(
                QRectF(rect.left(), rect.top() + 1.0, 4.0, max(1.0, rect.height() - 2.0)),
                QColor(bar_hex_row),
            )

        # Borde inferior sutil
        painter.setPen(QPen(QColor(_P["border"]), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        status_kind = str(index.data(_ROLE_STATUS_KIND) or "")
        txt_primary = QColor(_P["text_primary"])
        txt_secondary = QColor(_P["text_secondary"])

        # ── Columna Folios Asignados (3): folio nítido + chip Digital / Físico ──
        if col == _COL_FOLIOS:
            chip_lbl = ""
            base_folio = text
            m_mod = re.search(r"\s+(Digital|Físico|Fisico|Híbrido|Hibrido)\s*$", text, flags=re.IGNORECASE)
            if m_mod:
                raw_mod = m_mod.group(1)
                low_mod = raw_mod.lower()
                if "fisic" in low_mod or "físic" in low_mod:
                    chip_lbl = "Físico"
                elif "hibr" in low_mod or "híbr" in low_mod:
                    chip_lbl = "Híbrido"
                else:
                    chip_lbl = "Digital"
                base_folio = text[:m_mod.start()].strip()

            f_fol = QFont(option.font)
            f_fol.setPixelSize(11)
            f_fol.setWeight(QFont.Weight.DemiBold)
            fm_fol = QFontMetrics(f_fol)

            if chip_lbl:
                f_chip = QFont(option.font)
                f_chip.setPixelSize(10)
                f_chip.setWeight(QFont.Weight.DemiBold)
                fm_c = QFontMetrics(f_chip)
                cw = fm_c.horizontalAdvance(chip_lbl) + 14.0
                ch = 20.0
                gap = 8.0
                avail_fol = max(40.0, rect.width() - cw - gap - 20.0)
                el_fol = fm_fol.elidedText(base_folio, Qt.TextElideMode.ElideRight, int(avail_fol))
                tw_fol = fm_fol.horizontalAdvance(el_fol)

                painter.setFont(f_fol)
                painter.setPen(txt_primary)
                painter.drawText(
                    QRectF(rect.left() + 10.0, rect.top(), avail_fol, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    el_fol,
                )

                cx = min(rect.right() - cw - 8.0, rect.left() + 10.0 + tw_fol + gap)
                cy = rect.center().y() - ch / 2.0
                c_rect = QRectF(cx, cy, cw, ch)
                is_fis = (chip_lbl == "Físico")
                c_bg = _P["sem_chip_fisico_bg"] if is_fis else _P["sem_chip_digital_bg"]
                c_fg = _P["sem_chip_fisico_fg"] if is_fis else _P["sem_chip_digital_fg"]
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(c_bg))
                painter.drawRoundedRect(c_rect, 6.0, 6.0)
                painter.setFont(f_chip)
                painter.setPen(QColor(c_fg))
                painter.drawText(c_rect, Qt.AlignmentFlag.AlignCenter, chip_lbl)
            else:
                painter.setFont(f_fol)
                painter.setPen(txt_primary)
                painter.drawText(
                    rect.adjusted(10, 4, -10, -4),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                    text,
                )
            painter.restore()
            return

        # ── Columna Factura (5) ────────────────────────────────────────────────
        if col == _COL_FACTURA:
            font = QFont(option.font)
            font.setPixelSize(11)
            if status_kind == "pendiente":
                font.setWeight(QFont.Weight.DemiBold)
                self._draw_pill(
                    painter, QRectF(rect), "Pendiente",
                    _P["sem_amber_bg"], _P["sem_amber_fg"], font,
                    dot_hex=_P["sem_amber_accent"],
                )
            elif status_kind == "na":
                font.setWeight(QFont.Weight.Normal)
                painter.setFont(font)
                painter.setPen(QColor(_P["sem_neutral_fg"]))
                painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, "N/A")
            else:
                font.setWeight(QFont.Weight.DemiBold)
                self._draw_pill(
                    painter, QRectF(rect), f"✓ {text}",
                    _P["sem_green_bg"], _P["sem_green_fg"], font,
                )
            painter.restore()
            return

        # ── Columna Cert. B&S (6) ──────────────────────────────────────────────
        if col == _COL_CERT_BS:
            font = QFont(option.font)
            font.setPixelSize(11)
            if status_kind == "na":
                font.setWeight(QFont.Weight.Normal)
                painter.setFont(font)
                painter.setPen(QColor(_P["sem_neutral_fg"]))
                painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, "N/A")
            elif status_kind == "pendiente":
                font.setWeight(QFont.Weight.DemiBold)
                self._draw_pill(
                    painter, QRectF(rect), "Pendiente",
                    _P["sem_blue_bg"], _P["sem_blue_fg"], font,
                    dot_hex=_P["sem_blue_accent"],
                )
            else:
                font.setWeight(QFont.Weight.DemiBold)
                lbl_ok = "✓ Listo" if text.strip().upper() in {"ENTREGADO", "LISTO", "EMITIDO"} else f"✓ {text}"
                self._draw_pill(
                    painter, QRectF(rect), lbl_ok,
                    _P["sem_green_bg"], _P["sem_green_fg"], font,
                )
            painter.restore()
            return

        # ── Columna Confirmada (7): Checkbox 18×18 px ──────────────────────────
        if col == _COL_CONF_OS:
            checked = (status_kind == "ok")
            box_s = 18.0
            bx = rect.center().x() - box_s / 2.0
            by = rect.center().y() - box_s / 2.0
            box_rect = QRectF(bx, by, box_s, box_s)

            if checked:
                fill_c = QColor("#16A34A")
                painter.setBrush(fill_c)
                painter.setPen(QPen(fill_c, 1.2))
                painter.drawRoundedRect(box_rect, 4.5, 4.5)

                path = QPainterPath()
                path.moveTo(bx + 4.2, by + 9.2)
                path.lineTo(bx + 7.6, by + 12.6)
                path.lineTo(bx + 13.8, by + 5.6)
                chk_pen = QPen(QColor("#FFFFFF"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(chk_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
            else:
                brd_c = QColor(_P["checkbox_border"])
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(brd_c, 1.5))
                painter.drawRoundedRect(box_rect, 4.5, 4.5)

            painter.restore()
            return

        # ── Columna Escaneo (8): píldora verde / ámbar / rojo ──────────────────
        if col == _COL_ESCANEADA:
            font = QFont(option.font)
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Bold)
            if status_kind == "ok":
                self._draw_pill(
                    painter, QRectF(rect), f"✓ {text}",
                    _P["sem_green_bg"], _P["sem_green_fg"], font,
                )
            elif status_kind == "partial":
                self._draw_pill(
                    painter, QRectF(rect), text,
                    _P["sem_amber_bg"], _P["sem_amber_fg"], font,
                )
            else:
                self._draw_pill(
                    painter, QRectF(rect), text,
                    _P["sem_red_bg"], _P["sem_red_fg"], font,
                )
            painter.restore()
            return

        # ── Columna Hechas (9) ─────────────────────────────────────────────────
        if col == _COL_REALIZADAS:
            font = QFont(option.font)
            font.setPixelSize(12)
            if status_kind == "ok":
                font.setWeight(QFont.Weight.Bold)
                fg = QColor(_P["sem_green_fg"])
            elif status_kind == "partial":
                font.setWeight(QFont.Weight.Bold)
                fg = QColor(_P["sem_amber_fg"])
            else:
                font.setWeight(QFont.Weight.Normal)
                fg = QColor(_P["sem_neutral_fg"])
            painter.setFont(font)
            painter.setPen(fg)
            painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, text)
            painter.restore()
            return

        # ── Columna En blanco (10) ─────────────────────────────────────────────
        if col == _COL_EN_BLANCO:
            font = QFont(option.font)
            font.setPixelSize(12)
            n_val = 0
            try:
                n_val = int(text.strip() or "0")
            except Exception:
                n_val = 0
            if n_val > 0:
                font.setWeight(QFont.Weight.Bold)
                self._draw_pill(
                    painter, QRectF(rect), text,
                    _P["sem_red_bg"], _P["sem_red_fg"], font,
                    max_w=46.0, pill_h=22.0,
                )
            else:
                font.setWeight(QFont.Weight.Normal)
                painter.setFont(font)
                painter.setPen(QColor(_P["sem_muted_zero"]))
                painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, "0")
            painter.restore()
            return

        # ── Columna Creado / Firmado (11): 2 líneas nítidas + píldora delta ───
        if col == _COL_FECHAS:
            fila_d = index.data(_ROLE_ROW_DATA)
            if not isinstance(fila_d, dict):
                fila_d = {}
            creado_raw = fila_d.get("creado_at") or fila_d.get("fecha") or ""
            creado_c = formatear_fecha_hora_corta_es(creado_raw)
            firmado_raw = fila_d.get("firmado_at") or ""
            firmado_rango = str(fila_d.get("firmado_rango") or "").strip()
            chip_corto = str(fila_d.get("chip_corto") or "").strip()
            nivel_f = str(fila_d.get("nivel_fecha") or "").strip().lower()
            firmados_cnt = int(fila_d.get("firmados_count") or 0)
            activas_cnt = int(fila_d.get("activas_count") or fila_d.get("cantidad_asignadas") or 0)

            pad_x = 10.0
            top_r = QRectF(rect.left() + pad_x, rect.top() + 7.0, max(30.0, rect.width() - pad_x * 2), 18.0)
            f1 = QFont(option.font)
            f1.setPixelSize(10)
            f1.setWeight(QFont.Weight.Medium)
            fm1 = QFontMetrics(f1)
            el_c = fm1.elidedText(f"Creado: {creado_c}", Qt.TextElideMode.ElideRight, int(top_r.width()))
            painter.setFont(f1)
            painter.setPen(txt_secondary)
            painter.drawText(top_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el_c)

            # Línea 2: firmado o sin firmar + chip a la derecha
            bot_y = rect.top() + 28.0
            bot_h = 20.0
            pill_w = 0.0
            if not chip_corto:
                chip_corto = "Sin firmar" if not firmado_raw and not firmado_rango else "Mismo día"
            f_chip = QFont(option.font)
            f_chip.setPixelSize(9)
            f_chip.setWeight(QFont.Weight.DemiBold)
            fm_c = QFontMetrics(f_chip)
            pill_w = min(72.0, fm_c.horizontalAdvance(chip_corto) + 12.0)
            pill_x = rect.right() - pad_x - pill_w
            pill_r = QRectF(pill_x, bot_y + 1.0, pill_w, 18.0)

            if nivel_f == "mismo_dia":
                p_bg, p_fg = _P["sem_green_bg"], _P["sem_green_fg"]
            elif nivel_f in ("diferido", "parcial"):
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
            painter.drawText(pill_r, Qt.AlignmentFlag.AlignCenter, fm_c.elidedText(chip_corto, Qt.TextElideMode.ElideRight, int(pill_w - 6)))

            avail_l = max(32.0, pill_x - (rect.left() + pad_x) - 6.0)
            f2 = QFont(option.font)
            f2.setPixelSize(11)
            f2.setWeight(QFont.Weight.DemiBold)
            if firmado_raw or firmado_rango:
                f_disp = formatear_fecha_hora_corta_es(firmado_raw) if firmado_raw else firmado_rango
                if nivel_f == "parcial" and activas_cnt > 1:
                    txt_l2 = f"✓ {firmados_cnt}/{activas_cnt} · {f_disp}"
                    fg_l2 = QColor(_P["sem_amber_fg"])
                else:
                    txt_l2 = f"✓ {f_disp}"
                    fg_l2 = QColor(_P["sem_green_fg"])
            else:
                txt_l2 = "• Sin firmar"
                fg_l2 = QColor(_P["sem_red_fg"]) if nivel_f == "retraso" else txt_secondary

            painter.setFont(f2)
            painter.setPen(fg_l2)
            el_l2 = QFontMetrics(f2).elidedText(txt_l2, Qt.TextElideMode.ElideRight, int(avail_l))
            painter.drawText(
                QRectF(rect.left() + pad_x, bot_y, avail_l, bot_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                el_l2,
            )
            painter.restore()
            return

        # ── Columna Descarga (12): Sin PDF / Descargar / Descargar otra vez ───
        if col == _COL_DESCARGA:
            fila_d = index.data(_ROLE_ROW_DATA)
            if not isinstance(fila_d, dict):
                fila_d = {}
            folios_det, pdfs_disp = _normalize_folios_detalle(fila_d)
            tot_fol = len(folios_det) or len(fila_d.get("folios_lista") or [])
            ult_at = str(fila_d.get("ultimo_descargado_at") or "").strip()
            dl_col_state, dl_col_cnt, _ = _estado_descarga_fila(fila_d)

            if pdfs_disp <= 0:
                font = QFont(option.font)
                font.setPixelSize(11)
                font.setWeight(QFont.Weight.Normal)
                painter.setFont(font)
                painter.setPen(QColor(_P["sem_neutral_fg"]))
                painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, "Sin PDF")
            elif dl_col_state == "none":
                lbl_btn = f"Descargar ({pdfs_disp})" if tot_fol > 1 else "Descargar"
                f_btn = QFont(option.font)
                f_btn.setPixelSize(11)
                f_btn.setWeight(QFont.Weight.DemiBold)
                bw = min(max(92.0, rect.width() - 18.0), 132.0)
                bh = 28.0
                b_rect = QRectF(rect.center().x() - bw / 2.0, rect.center().y() - bh / 2.0, bw, bh)
                bg_b = _P["surface_hover"] if is_sel_hover else _P["surface_muted"]
                painter.setBrush(QColor(bg_b))
                painter.setPen(QPen(QColor(_P["border_strong"]), 1.0))
                painter.drawRoundedRect(b_rect, 7.0, 7.0)
                painter.setFont(f_btn)
                painter.setPen(txt_primary)
                painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, lbl_btn)
            else:
                f_btn = QFont(option.font)
                f_btn.setPixelSize(10)
                f_btn.setWeight(QFont.Weight.Bold)
                bw = min(max(138.0, rect.width() - 10.0), 170.0)
                bh = 23.0
                bx = rect.center().x() - bw / 2.0
                by = rect.top() + 5.0
                b_rect = QRectF(bx, by, bw, bh)
                if dl_col_state == "partial":
                    painter.setBrush(QColor(_P["sem_green_bg"]))
                    painter.setPen(QPen(QColor(_P["dl_bar_accent"]), 1.3))
                    btn_txt_hex = _P["sem_green_fg"]
                    lbl_again = f"✓ {dl_col_cnt}/{pdfs_disp} descargado"
                else:
                    painter.setBrush(QColor(_P["dl_btn_hover"] if is_sel_hover else _P["dl_btn_bg"]))
                    painter.setPen(QPen(QColor(_P["dl_btn_border"]), 1.2))
                    btn_txt_hex = _P["dl_btn_fg"]
                    lbl_again = "✓ Descargar otra vez"
                painter.drawRoundedRect(b_rect, 6.5, 6.5)
                painter.setFont(f_btn)
                painter.setPen(QColor(btn_txt_hex))
                el_ag = QFontMetrics(f_btn).elidedText(lbl_again, Qt.TextElideMode.ElideRight, int(bw - 10))
                painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, el_ag)

                tot_d = max(1, int(fila_d.get("total_descargas") or 1))
                ts_exact = (ult_at[:16] if len(ult_at) >= 16 else ult_at) or "Descargado"
                hist_lbl = f"Hist. ({tot_d})"

                f_ts = QFont(option.font)
                f_ts.setPixelSize(9)
                f_ts.setWeight(QFont.Weight.DemiBold)
                f_hist = QFont(option.font)
                f_hist.setPixelSize(9)
                f_hist.setWeight(QFont.Weight.Bold)
                f_hist.setUnderline(True)

                ts_prefix = f"{ts_exact} · "
                w_ts = QFontMetrics(f_ts).horizontalAdvance(ts_prefix)
                w_h = QFontMetrics(f_hist).horizontalAdvance(hist_lbl)
                tot_w = w_ts + w_h
                start_x = max(rect.left() + 4.0, rect.center().x() - tot_w / 2.0)

                painter.setFont(f_ts)
                painter.setPen(QColor(_P["dl_meta_fg"]))
                painter.drawText(
                    QRectF(start_x, rect.top() + 33.0, w_ts + 2.0, 17.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    ts_prefix,
                )
                painter.setFont(f_hist)
                painter.setPen(QColor(_P["dl_hist_link"]))
                painter.drawText(
                    QRectF(start_x + w_ts, rect.top() + 33.0, w_h + 4.0, 17.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    hist_lbl,
                )

            painter.restore()
            return

        # ── Celdas de texto / Cant. ────────────────────────────────────────────
        font = QFont(option.font)
        if col == _COL_CANT:
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            align = Qt.AlignmentFlag.AlignCenter
            fg = txt_primary
        elif col == _COL_EMPRESA:
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            fg = txt_primary
        else:
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Normal)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            fg = txt_secondary

        painter.setFont(font)
        painter.setPen(fg)
        pad_l = 14 if col == _COL_EMPRESA else 10
        txt_rect = rect.adjusted(pad_l, 4, -10, -4)
        if col in (_COL_EMPRESA, _COL_SERVICIO, _COL_RESP):
            painter.drawText(txt_rect, align | Qt.TextFlag.TextWordWrap, text)
        else:
            painter.drawText(txt_rect, align, text)

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        if index.data(_ROLE_ROW_KIND) == "date_header":
            return QSize(120, 36)
        return QSize(120, 56)


# ══════════════════════════════════════════════════════════════════════════════
# Diálogo compacto de edición en línea (Factura / Certificado B&S / Notas)
# ══════════════════════════════════════════════════════════════════════════════
class _EditarCampoRecepcionDialog(QDialog):
    """Diálogo minimalista Apple Claro/Oscuro para capturar Factura o Certificado de B&S."""

    def __init__(
        self,
        titulo: str,
        subtitulo: str,
        valor_actual: str,
        placeholder: str,
        opciones_rapidas: list[tuple[str, str]],
        notas_actuales: str = "",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(titulo)
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 440, 290)
        except Exception:
            self.setMinimumWidth(420)
        self._valor_final = valor_actual

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_t = QLabel(titulo)
        lbl_t.setProperty("role", "sectionTitle")
        root.addWidget(lbl_t)

        lbl_sub = QLabel(subtitulo)
        lbl_sub.setProperty("role", "muted")
        lbl_sub.setWordWrap(True)
        root.addWidget(lbl_sub)

        # Botones rápidos de 1 clic
        chips_row = QHBoxLayout()
        chips_row.setSpacing(8)
        for label_btn, val_btn in opciones_rapidas:
            btn = QPushButton(label_btn)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.setProperty("variant", "secondary")
            btn.clicked.connect(lambda _=False, v=val_btn: self._inp_valor.setText(v))
            chips_row.addWidget(btn)
        chips_row.addStretch()
        root.addLayout(chips_row)

        self._inp_valor = QLineEdit()
        self._inp_valor.setFixedHeight(36)
        self._inp_valor.setPlaceholderText(placeholder)
        if valor_actual and valor_actual.upper() != "PENDIENTE":
            self._inp_valor.setText(valor_actual)
        root.addWidget(self._inp_valor)

        lbl_n = QLabel("Notas de recepción (opcional)")
        lbl_n.setProperty("role", "fieldLabel")
        root.addWidget(lbl_n)

        self._inp_notas = QLineEdit()
        self._inp_notas.setFixedHeight(34)
        self._inp_notas.setPlaceholderText("Observaciones administrativas o seguimiento...")
        if notas_actuales:
            self._inp_notas.setText(notas_actuales)
        root.addWidget(self._inp_notas)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setProperty("variant", "secondary")
        btn_cancel.setFixedHeight(36)
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)

        btn_save = QPushButton("Guardar")
        btn_save.setProperty("variant", "primary")
        btn_save.setFixedHeight(36)
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def get_value(self) -> str:
        return self._inp_valor.text().strip()

    def get_notas(self) -> str:
        return self._inp_notas.text().strip()


# ══════════════════════════════════════════════════════════════════════════════
# Diálogo sobrio de lectura: Detalle de OS en blanco / formatos no realizados
# ══════════════════════════════════════════════════════════════════════════════
class _DetalleEnBlancoDialog(QDialog):
    """Muestra el desglose de formatos no realizados (folio, motivo, quién y cuándo) en estilo Apple."""

    def __init__(self, fila: dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        from ui.theme import PALETTE as _P

        folios_lbl = str(fila.get("folios_asignados") or fila.get("grupo_key") or "").strip()
        empresa = str(fila.get("empresa") or "").strip()
        responsable = str(fila.get("responsable") or "").strip()
        en_blanco = int(fila.get("no_os_en_blanco") or 0)
        pend_sin_cap = int(fila.get("pendientes_sin_captura_count") or 0)
        detalle = fila.get("detalle_no_utilizadas") or []

        self.setWindowTitle(f"Detalle de OS en blanco — {folios_lbl}")
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 540, 480)
        except Exception:
            self.setMinimumWidth(500)
            self.setMaximumHeight(540)
        self.setStyleSheet(
            f"QDialog {{ background-color: {_P['surface']}; color: {_P['text_primary']}; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        lbl_t = QLabel(f"Formatos en blanco ({en_blanco}) — {folios_lbl}")
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {_P['text_primary']};")
        root.addWidget(lbl_t)

        lbl_sub = QLabel(f"{empresa}  ·  Responsable: {responsable}")
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet(f"font-size: 12px; color: {_P['text_secondary']};")
        root.addWidget(lbl_sub)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        cont = QWidget(scroll)
        c_lay = QVBoxLayout(cont)
        c_lay.setContentsMargins(0, 4, 4, 4)
        c_lay.setSpacing(8)

        if detalle:
            for item in detalle:
                if not isinstance(item, dict):
                    continue
                fol_i = str(item.get("folio") or "").strip()
                mot_i = str(item.get("motivo") or "Sin motivo registrado").strip()
                por_i = str(item.get("por") or "").strip()
                fec_i = str(item.get("fecha") or "").strip()

                card = QFrame(cont)
                card.setStyleSheet(
                    f"QFrame {{ background-color: {_P['surface_muted']}; "
                    f"border: 1px solid {_P['border']}; border-radius: 8px; }}"
                )
                card_l = QVBoxLayout(card)
                card_l.setContentsMargins(12, 10, 12, 10)
                card_l.setSpacing(4)

                top_r = QHBoxLayout()
                lbl_f = QLabel(fol_i or "Sin folio")
                lbl_f.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {_P['text_primary']}; border: none; background: transparent;")
                top_r.addWidget(lbl_f)
                top_r.addStretch()
                meta_txt = " · ".join([p for p in (por_i, fec_i[:16] if fec_i else "") if p])
                if meta_txt:
                    lbl_m = QLabel(meta_txt)
                    lbl_m.setStyleSheet(f"font-size: 11px; color: {_P['text_secondary']}; border: none; background: transparent;")
                    top_r.addWidget(lbl_m)
                card_l.addLayout(top_r)

                lbl_mot = QLabel(f"Motivo: {mot_i}")
                lbl_mot.setWordWrap(True)
                lbl_mot.setStyleSheet(f"font-size: 12.5px; color: {_P['text_primary']}; border: none; background: transparent;")
                card_l.addWidget(lbl_mot)
                c_lay.addWidget(card)

        if pend_sin_cap > 0:
            note_p = QLabel(f"Además hay {pend_sin_cap} formato(s) asignado(s) pendiente(s) de captura en campo.")
            note_p.setWordWrap(True)
            note_p.setStyleSheet(
                f"background-color: {_P['surface_muted']}; color: {_P['text_secondary']}; "
                f"border: 1px solid {_P['border']}; border-radius: 8px; padding: 9px 12px; font-size: 12px;"
            )
            c_lay.addWidget(note_p)

        if not detalle and pend_sin_cap <= 0:
            empty_l = QLabel(str(fila.get("en_blanco_desglose") or "Sin detalles registrados."))
            empty_l.setWordWrap(True)
            empty_l.setStyleSheet(f"font-size: 12.5px; color: {_P['text_secondary']};")
            c_lay.addWidget(empty_l)

        c_lay.addStretch()
        scroll.setWidget(cont)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Cerrar", self)
        btn_close.setProperty("variant", "secondary")
        btn_close.setFixedHeight(34)
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)


# ══════════════════════════════════════════════════════════════════════════════
# Tarjeta KPI semántica y clicable (Apple Minimalista Claro & Oscuro)
# ══════════════════════════════════════════════════════════════════════════════
class _KpiFilterCard(QFrame):
    clicked = pyqtSignal(str)

    def __init__(self, key: str, title: str, parent=None):
        super().__init__(parent)
        self._key = key
        self._active = False
        self._compact = False
        self._value = 0
        self.setObjectName(f"kpi_rec_{key}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(86)
        self.setToolTip(f"Clic para filtrar por: {title}")

        outer = QHBoxLayout(self)
        self._outer_lay = outer
        outer.setContentsMargins(10, 10, 14, 10)
        outer.setSpacing(10)

        self._accent_bar = QFrame(self)
        self._accent_bar.setObjectName(f"kpi_bar_{key}")
        self._accent_bar.setFixedWidth(4)
        outer.addWidget(self._accent_bar)

        lay = QVBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        self._lbl_title = QLabel(title.upper())
        lay.addWidget(self._lbl_title)

        self._lbl_val = QLabel("0")
        lay.addWidget(self._lbl_val)

        self._lbl_sub = QLabel("Al corriente")
        lay.addWidget(self._lbl_sub)

        outer.addLayout(lay, 1)
        self.apply_theme()

    def _semantic_accent(self, palette: dict[str, str]) -> str:
        if self._value <= 0:
            return palette["sem_green_accent"]
        mapping = {
            "factura": palette["sem_amber_accent"],
            "cert_bs": palette["sem_blue_accent"],
            "confirmacion": palette["sem_orange_accent"],
            "escaneo": palette["sem_red_accent"],
        }
        return mapping.get(self._key, palette["sem_amber_accent"])

    def set_value(self, value: int) -> None:
        self._value = max(0, int(value or 0))
        self._lbl_val.setText(str(self._value))
        self.apply_theme()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.apply_theme()

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        if self._compact:
            self.setFixedHeight(64)
            self._outer_lay.setContentsMargins(8, 6, 10, 6)
            self._outer_lay.setSpacing(8)
        else:
            self.setFixedHeight(86)
            self._outer_lay.setContentsMargins(10, 10, 14, 10)
            self._outer_lay.setSpacing(10)
        self.apply_theme()

    def apply_theme(self, _is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        accent = self._semantic_accent(_P)
        card_bg = _P["surface_muted"] if self._active else _P["surface"]
        brd = accent if self._active else _P["border"]
        bw = 2 if self._active else 1

        if self._value <= 0:
            sub_txt = "Filtro activo · Al corriente" if self._active else "Al corriente"
            sub_color = accent if self._active else _P["sem_green_fg"]
        else:
            sub_txt = "Filtro activo · clic para quitar" if self._active else "Clic para filtrar"
            sub_color = accent if self._active else _P["text_secondary"]
        self._lbl_sub.setText(sub_txt)

        self.setStyleSheet(
            f"QFrame#kpi_rec_{self._key} {{"
            f" background-color: {card_bg};"
            f" border: {bw}px solid {brd};"
            f" border-radius: 10px;"
            f"}}"
            f"QFrame#kpi_rec_{self._key}:hover {{"
            f" border: {bw if self._active else 1}px solid {accent};"
            f"}}"
        )
        self._accent_bar.setStyleSheet(
            f"QFrame#kpi_bar_{self._key} {{ background-color: {accent}; border-radius: 2px; border: none; }}"
        )
        self._lbl_title.setStyleSheet(
            f"font-size: {'9.5px' if self._compact else '10px'}; font-weight: 600; letter-spacing: 0.45px;"
            f" color: {_P['text_secondary']}; background: transparent; border: none;"
        )
        self._lbl_val.setStyleSheet(
            f"font-size: {'19px' if self._compact else '22px'}; font-weight: 700; color: {accent};"
            f" background: transparent; border: none;"
        )
        self._lbl_sub.setStyleSheet(
            f"font-size: 11px; font-weight: {'600' if self._active or self._value == 0 else '500'};"
            f" color: {sub_color}; background: transparent; border: none;"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._key)
        super().mousePressEvent(event)


# ══════════════════════════════════════════════════════════════════════════════
# Diálogo Apple/Linear de descarga para lotes (> 1 folio): .zip o 1 en 1
# ══════════════════════════════════════════════════════════════════════════════
class DescargarLoteDialog(QDialog):
    """Modal para descargar un lote en .zip o folio por folio con trazabilidad."""

    def __init__(
        self,
        fila: dict[str, Any],
        *,
        pool: Optional[QThreadPool] = None,
        updated_by: str = "",
        user_role: str = "",
        on_trace_updated=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._fila = fila
        self._pool = pool or QThreadPool.globalInstance()
        self._updated_by = updated_by
        self._user_role = user_role
        self._on_trace_updated = on_trace_updated
        self._folio_widgets: dict[str, dict[str, Any]] = {}
        self._folios_det, self._pdfs_disp = _normalize_folios_detalle(fila)

        empresa = str(fila.get("empresa") or "Lote").strip()
        self.setWindowTitle(f"Descargar Lote — {empresa}")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 660, 490)
        except Exception:
            self.setMinimumSize(580, 440)
            self.resize(660, 490)
        self._build()

    def _build(self) -> None:
        from ui.theme import PALETTE as _P

        empresa = str(self._fila.get("empresa") or "Cliente").strip()
        folios_lbl = str(self._fila.get("folios_asignados") or self._fila.get("grupo_key") or "")
        total_f = len(self._folios_det)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        lbl_title = QLabel(f"Descargar Lote — {empresa}", self)
        lbl_title.setProperty("role", "sectionTitle")
        lbl_title.setWordWrap(True)
        root.addWidget(lbl_title)

        es_mix = bool(self._fila.get("es_lote_mixto"))
        desg_mix = str(self._fila.get("desglose_tipos") or "").strip()
        mix_pref = f"Lote Mixto ({desg_mix})  ·  " if (es_mix and desg_mix) else ("Lote Mixto  ·  " if es_mix else "")
        self._lbl_summary = QLabel(
            f"{mix_pref}{folios_lbl}  ·  {self._pdfs_disp} de {total_f} PDF(s) listos para descargar",
            self,
        )
        self._lbl_summary.setProperty("role", "muted")
        self._lbl_summary.setWordWrap(True)
        root.addWidget(self._lbl_summary)

        # Opción 1: Descargar lote comprimido (.zip)
        zip_card = QFrame(self)
        zip_card.setStyleSheet(
            f"QFrame {{ background-color: {_P['surface_muted']}; border: 1px solid {_P['border']}; border-radius: 10px; }}"
        )
        zc_lay = QHBoxLayout(zip_card)
        zc_lay.setContentsMargins(14, 12, 14, 12)
        zc_lay.setSpacing(12)

        zc_info = QVBoxLayout()
        zc_info.setSpacing(2)
        lbl_o1 = QLabel("Opción 1 · Lote completo comprimido (.zip)", zip_card)
        lbl_o1.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {_P['text_primary']}; border: none; background: transparent;")
        zc_info.addWidget(lbl_o1)
        lbl_o1_sub = QLabel(
            "Incluye todos los PDFs disponibles de este lote en un solo archivo y registra la descarga.",
            zip_card,
        )
        lbl_o1_sub.setWordWrap(True)
        lbl_o1_sub.setStyleSheet(f"font-size: 11.5px; color: {_P['text_secondary']}; border: none; background: transparent;")
        zc_info.addWidget(lbl_o1_sub)
        zc_lay.addLayout(zc_info, 1)

        self._btn_zip = QPushButton("Descargar Comprimido (.zip)", zip_card)
        self._btn_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_zip.setFixedHeight(36)
        self._btn_zip.setEnabled(self._pdfs_disp > 0)
        self._btn_zip.setStyleSheet(
            f"QPushButton {{ background-color: {_P['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 8px; font-size: 12px; font-weight: 700; padding: 0 16px; }}"
            f"QPushButton:hover {{ background-color: {_P['brand_hover']}; }}"
            f"QPushButton:disabled {{ background-color: {_P['border']}; color: {_P['text_tertiary']}; }}"
        )
        self._btn_zip.clicked.connect(self._on_download_zip)
        zc_lay.addWidget(self._btn_zip)
        root.addWidget(zip_card)

        lbl_o2 = QLabel("Opción 2 · O descargar de 1 en 1", self)
        lbl_o2.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {_P['text_primary']};")
        root.addWidget(lbl_o2)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        cont = QWidget()
        c_lay = QVBoxLayout(cont)
        c_lay.setContentsMargins(2, 2, 4, 2)
        c_lay.setSpacing(8)

        for item in self._folios_det:
            fol = str(item.get("folio") or "").strip()
            tiene_pdf = bool(item.get("tiene_pdf"))
            creado_c = formatear_fecha_hora_corta_es(item.get("creado_at")) if item.get("creado_at") else "—"
            firmado_c = formatear_fecha_hora_corta_es(item.get("firmado_at")) if item.get("firmado_at") else "Sin firmar"
            ult_at = str(item.get("ultimo_descargado_at") or "").strip()

            row_card = QFrame(cont)
            row_card.setStyleSheet(
                f"QFrame {{ background-color: {_P['surface']}; border: 1px solid {_P['border']}; border-radius: 9px; }}"
            )
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(12, 10, 12, 10)
            rl.setSpacing(10)

            left_col = QVBoxLayout()
            left_col.setSpacing(3)
            top_l = QHBoxLayout()
            top_l.setSpacing(8)
            lbl_f = QLabel(fol, row_card)
            lbl_f.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {_P['text_primary']}; border: none; background: transparent;")
            top_l.addWidget(lbl_f)

            lbl_pdf_badge = QLabel("✓ PDF listo" if tiene_pdf else "Sin PDF", row_card)
            b_bg = _P["sem_green_bg"] if tiene_pdf else _P["surface_muted"]
            b_fg = _P["sem_green_fg"] if tiene_pdf else _P["sem_neutral_fg"]
            lbl_pdf_badge.setStyleSheet(
                f"background-color: {b_bg}; color: {b_fg}; border: none; border-radius: 5px;"
                f" padding: 2px 7px; font-size: 10.5px; font-weight: 600;"
            )
            top_l.addWidget(lbl_pdf_badge)

            cca_fol = str(item.get("cca_anotado") or "").strip()
            if cca_fol:
                lbl_cca_chip = QLabel(cca_fol, row_card)
                lbl_cca_chip.setStyleSheet(
                    f"background-color: {_P['sem_blue_bg']}; color: {_P['sem_blue_fg']};"
                    f" border: none; border-radius: 5px; padding: 2px 7px;"
                    f" font-size: 10.5px; font-weight: 600;"
                )
                top_l.addWidget(lbl_cca_chip)

            top_l.addStretch()
            left_col.addLayout(top_l)

            id_inst_fol = str(item.get("id_instrumento") or "").strip()
            srv_fol = str(item.get("tipo_servicio") or self._fila.get("tipo_servicio") or "").strip()
            id_txt = f"ID: {id_inst_fol}" if id_inst_fol else "ID: Sin ID"
            meta_txt = f"{id_txt}  ·  {srv_fol}" if srv_fol else id_txt
            lbl_meta_inst = QLabel(meta_txt, row_card)
            lbl_meta_inst.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {_P['text_primary'] if id_inst_fol else _P['text_tertiary']};"
                f" border: none; background: transparent;"
            )
            left_col.addWidget(lbl_meta_inst)

            lbl_fechas = QLabel(f"Creado: {creado_c}  ·  Firmado: {firmado_c}", row_card)
            lbl_fechas.setStyleSheet(f"font-size: 11px; color: {_P['text_secondary']}; border: none; background: transparent;")
            left_col.addWidget(lbl_fechas)

            lbl_dl = QLabel(
                f"Última descarga: {ult_at[:16]}" if ult_at else "Sin descargas previas",
                row_card,
            )
            lbl_dl.setStyleSheet(f"font-size: 10.5px; color: {_P['text_secondary']}; border: none; background: transparent;")
            left_col.addWidget(lbl_dl)
            rl.addLayout(left_col, 1)

            btn_fol = QPushButton("Sin PDF" if not tiene_pdf else ("↻ Descargar otra vez" if ult_at else "Descargar"), row_card)
            btn_fol.setEnabled(tiene_pdf)
            btn_fol.setFixedHeight(32)
            btn_fol.setMinimumWidth(142)
            btn_fol.setCursor(Qt.CursorShape.PointingHandCursor if tiene_pdf else Qt.CursorShape.ArrowCursor)
            self._style_folio_btn(btn_fol, downloaded=bool(ult_at), enabled=tiene_pdf)
            btn_fol.clicked.connect(lambda _=False, f_name=fol: self._on_download_one(f_name))
            rl.addWidget(btn_fol)

            self._folio_widgets[fol] = {"item": item, "btn": btn_fol, "lbl_dl": lbl_dl}
            c_lay.addWidget(row_card)

        c_lay.addStretch()
        scroll.setWidget(cont)
        root.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        self._lbl_status_dlg = QLabel("", self)
        self._lbl_status_dlg.setProperty("role", "muted")
        bottom.addWidget(self._lbl_status_dlg, 1)

        btn_close = QPushButton("Cerrar", self)
        btn_close.setProperty("variant", "secondary")
        btn_close.setFixedHeight(34)
        btn_close.clicked.connect(self.accept)
        bottom.addWidget(btn_close)
        root.addLayout(bottom)

    @staticmethod
    def _style_folio_btn(btn: QPushButton, *, downloaded: bool, enabled: bool) -> None:
        from ui.theme import PALETTE as _P

        if not enabled:
            btn.setText("Sin PDF")
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['sem_neutral_fg']};"
                f" border: 1px solid {_P['border']}; border-radius: 7px; font-size: 11px; padding: 0 10px; }}"
            )
        elif downloaded:
            btn.setText("✓ Descargar otra vez")
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {_P['dl_btn_bg']}; color: {_P['dl_btn_fg']};"
                f" border: 1px solid {_P['dl_btn_border']}; border-radius: 7px;"
                f" font-size: 11px; font-weight: 700; padding: 0 10px; }}"
                f"QPushButton:hover {{ background-color: {_P['dl_btn_hover']}; }}"
            )
        else:
            btn.setText("Descargar")
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                f" border: 1px solid {_P['border_strong']}; border-radius: 7px;"
                f" font-size: 11px; font-weight: 600; padding: 0 10px; }}"
                f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
            )

    def _on_download_zip(self) -> None:
        from services.file_naming import construir_nombre_archivo_lote_zip

        ok_items = [d for d in self._folios_det if d.get("tiene_pdf")]
        folios_ok = [str(d["folio"]) for d in ok_items]
        if not folios_ok:
            return
        zip_sugerido = str(self._fila.get("nombre_zip_sugerido") or "").strip()
        if not zip_sugerido:
            zip_sugerido = construir_nombre_archivo_lote_zip(
                folios_ok,
                self._fila.get("empresa") or "Cliente",
                self._fila.get("tipo_servicio") or self._fila.get("tipo_servicio_raw") or "",
                ccas=[d.get("cca_anotado") for d in ok_items],
            )
        default_path = str(_get_last_download_dir() / zip_sugerido)
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Guardar lote comprimido (.zip)",
            default_path,
            "Archivo ZIP (*.zip)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".zip"):
            dest_path += ".zip"
        _set_last_download_dir(dest_path)

        self._btn_zip.setEnabled(False)
        self._lbl_status_dlg.setText("Generando archivo ZIP...")
        task = _DownloadZipTask(
            folios_ok,
            grupo_key=str(self._fila.get("grupo_key") or "").strip() or None,
            empresa=str(self._fila.get("empresa") or "").strip(),
            servicio=str(self._fila.get("tipo_servicio") or "").strip(),
            updated_by=self._updated_by,
            user_role=self._user_role,
        )
        task.signals.finished.connect(lambda res, p=dest_path, fls=folios_ok: self._on_zip_ok(res, p, fls))
        task.signals.error.connect(self._on_dlg_err)
        self._pool.start(task)

    def _on_zip_ok(self, res: dict[str, Any], dest_path: str, folios_ok: list[str]) -> None:
        self._btn_zip.setEnabled(self._pdfs_disp > 0)
        raw = bytes(res.get("bytes") or b"")
        Path(dest_path).write_bytes(raw)
        meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}
        ts_now = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        incluidos = [str(x) for x in (meta.get("folios_incluidos") or folios_ok)]
        for fl in incluidos:
            w = self._folio_widgets.get(fl)
            if w:
                w["item"]["ultimo_descargado_at"] = ts_now
                w["item"]["ultimo_descargado_por"] = self._updated_by
                w["item"]["total_descargas"] = int(w["item"].get("total_descargas") or 0) + 1
                w["lbl_dl"].setText(f"Última descarga: {ts_now}")
                self._style_folio_btn(w["btn"], downloaded=True, enabled=True)
        saved_name = Path(dest_path).name
        self._lbl_status_dlg.setText(f"✓ Guardado {saved_name} · {ts_now}")
        if callable(self._on_trace_updated):
            self._on_trace_updated(self._fila, ts_now, None, saved_name, incluidos)

    def _on_download_one(self, folio: str) -> None:
        from services.file_naming import construir_nombre_archivo_pdf

        w_info = self._folio_widgets.get(folio) or {}
        det_item = w_info.get("item") if isinstance(w_info.get("item"), dict) else {}
        sugerido = str(det_item.get("nombre_archivo_sugerido") or "").strip()
        if not sugerido:
            sugerido = construir_nombre_archivo_pdf(
                {
                    "folio_os": folio,
                    "empresa": self._fila.get("empresa") or "",
                    "id_instrumento": det_item.get("id_instrumento") or "",
                    "tipo_servicio": det_item.get("tipo_servicio") or self._fila.get("tipo_servicio") or "",
                    "numero_cca": det_item.get("cca_anotado") or "",
                },
                {"certificado_bs": self._fila.get("certificado_bs") or ""},
                es_lote=True,
            )
        default_path = str(_get_last_download_dir() / sugerido)
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Guardar PDF — {folio}",
            default_path,
            "Documento PDF (*.pdf)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".pdf"):
            dest_path += ".pdf"
        _set_last_download_dir(dest_path)

        w = self._folio_widgets.get(folio)
        if w:
            w["btn"].setEnabled(False)
        self._lbl_status_dlg.setText(f"Descargando {folio}...")
        task = _DownloadPdfTask(
            folio,
            grupo_key=str(self._fila.get("grupo_key") or "").strip() or None,
            updated_by=self._updated_by,
            user_role=self._user_role,
        )
        task.signals.finished.connect(lambda res, p=dest_path, f=folio: self._on_one_ok(res, p, f))
        task.signals.error.connect(lambda err, f=folio: self._on_one_err(err, f))
        self._pool.start(task)

    def _on_one_ok(self, res: dict[str, Any], dest_path: str, folio: str) -> None:
        raw = bytes(res.get("bytes") or b"")
        Path(dest_path).write_bytes(raw)
        meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}
        ts_now = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        w = self._folio_widgets.get(folio)
        if w:
            w["item"]["ultimo_descargado_at"] = ts_now
            w["item"]["ultimo_descargado_por"] = self._updated_by
            w["item"]["total_descargas"] = int(w["item"].get("total_descargas") or 0) + 1
            w["lbl_dl"].setText(f"Última descarga: {ts_now}")
            w["btn"].setEnabled(True)
            self._style_folio_btn(w["btn"], downloaded=True, enabled=True)
        saved_name = Path(dest_path).name
        self._lbl_status_dlg.setText(f"✓ Guardado {saved_name} · {ts_now}")
        if callable(self._on_trace_updated):
            self._on_trace_updated(self._fila, ts_now, folio, saved_name)

    def _on_one_err(self, err: str, folio: str) -> None:
        w = self._folio_widgets.get(folio)
        if w:
            w["btn"].setEnabled(True)
        self._on_dlg_err(err)

    def _on_dlg_err(self, err: str) -> None:
        self._btn_zip.setEnabled(self._pdfs_disp > 0)
        self._lbl_status_dlg.setText("Error descargando")
        QMessageBox.warning(self, "Error de descarga", f"No se pudo completar la descarga:\n{err}")


# ══════════════════════════════════════════════════════════════════════════════
# Historial de Descargas — Tarjetas Resumen y Delegate Minimalista (6 columnas)
# ══════════════════════════════════════════════════════════════════════════════
_HIST_COL_FECHA = 0
_HIST_COL_USUARIO = 1
_HIST_COL_TIPO = 2
_HIST_COL_FOLIOS = 3
_HIST_COL_EMPRESA = 4
_HIST_COL_ARCHIVO = 5

_HIST_HEADERS = [
    "FECHA Y HORA",
    "QUIÉN DESCARGÓ",
    "TIPO",
    "FOLIO(S)",
    "EMPRESA / SERVICIO",
    "ARCHIVO DESCARGADO",
]
_HIST_ROW_H = 48


class _HistSummaryCard(QFrame):
    """Tarjeta métrica minimalista para el resumen de Historial de Descargas."""

    def __init__(
        self,
        title: str,
        accent_role: str = "neutral",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setObjectName("hist_summary_card")
        self._accent_role = accent_role
        self.setMinimumHeight(68)
        self.setMaximumHeight(82)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)

        self._lbl_title = QLabel(title.upper())
        f_t = QFont()
        f_t.setPointSize(8)
        f_t.setWeight(QFont.Weight.DemiBold)
        self._lbl_title.setFont(f_t)
        lay.addWidget(self._lbl_title)

        self._lbl_val = QLabel("0")
        f_v = QFont()
        f_v.setPointSize(15)
        f_v.setWeight(QFont.Weight.Bold)
        self._lbl_val.setFont(f_v)
        lay.addWidget(self._lbl_val)

        self._lbl_sub = QLabel("—")
        f_s = QFont()
        f_s.setPointSize(8)
        self._lbl_sub.setFont(f_s)
        lay.addWidget(self._lbl_sub)

        self.apply_theme(False)

    def set_data(self, value: str, subtitle: str = "") -> None:
        self._lbl_val.setText(str(value or "0"))
        sub_txt = str(subtitle or "").strip() or "Sin actividad en el periodo"
        self._lbl_sub.setText(sub_txt)
        self._lbl_sub.setToolTip(f"{self._lbl_val.text()} — {sub_txt}")

    def apply_theme(self, is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P
        _ = is_dark
        accent_map = {
            "brand": _P["brand_accent"],
            "blue": _P["sem_blue_accent"],
            "green": _P["sem_green_accent"],
            "amber": _P["sem_amber_accent"],
            "neutral": _P["text_primary"],
        }
        val_color = accent_map.get(self._accent_role, _P["text_primary"])
        self.setStyleSheet(
            f"QFrame#hist_summary_card {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border']};"
            f" border-radius: 10px;"
            f"}}"
        )
        self._lbl_title.setStyleSheet(f"color: {_P['text_secondary']}; background: transparent; border: none;")
        self._lbl_val.setStyleSheet(f"color: {val_color}; background: transparent; border: none;")
        self._lbl_sub.setStyleSheet(f"color: {_P['text_tertiary']}; background: transparent; border: none;")


class HistorialDescargasCellDelegate(QStyledItemDelegate):
    """Delegate de dos niveles para las 6 columnas del Historial de Descargas."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(max(40, option.rect.width()), _HIST_ROW_H)

    def paint(self, painter: QPainter, option, index) -> None:
        from ui.theme import PALETTE as _P
        if not painter.isActive():
            return

        ev = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(ev, dict):
            ev = index.sibling(index.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not isinstance(ev, dict):
            super().paint(painter, option, index)
            return

        col = index.column()
        row = index.row()
        rect = option.rect
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            bg_key = "surface_hover" if hovered else ("surface" if row % 2 == 0 else "surface_muted")
            painter.fillRect(rect, QColor(_P[bg_key]))
            painter.setPen(QColor(_P["border"]))
            painter.drawLine(rect.bottomLeft(), rect.bottomRight())

            r = rect.adjusted(10, 5, -10, -5)
            f_main = QFont(option.font)
            f_main.setPointSizeF(9.0)
            f_main.setWeight(QFont.Weight.DemiBold)
            f_sub = QFont(option.font)
            f_sub.setPointSizeF(8.0)
            f_sub.setWeight(QFont.Weight.Normal)
            fm_main = QFontMetrics(f_main)
            fm_sub = QFontMetrics(f_sub)

            top_rect = QRect(r.left(), r.top() + 1, r.width(), 19)
            bot_rect = QRect(r.left(), r.top() + 20, r.width(), 17)

            if col == _HIST_COL_FECHA:
                l1 = str(ev.get("dia_legible") or ev.get("fecha_iso") or "").strip()
                l2 = str(ev.get("hora_str") or "").strip()
                if not l1:
                    raw_ts = str(ev.get("descargado_at_str") or "").strip()
                    parts = raw_ts.split()
                    l1 = parts[0] if parts else "—"
                    l2 = parts[1] if len(parts) > 1 else l2
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(l1 or "—", Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(l2 or "h.", Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _HIST_COL_USUARIO:
                usr = str(ev.get("descargado_por") or "Usuario").strip()
                rol = str(ev.get("descargado_por_rol") or "Control de Recepción").strip()
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(usr, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(rol, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _HIST_COL_TIPO:
                tipo = str(ev.get("tipo_descarga") or "PDF").strip().upper()
                if tipo == "ZIP":
                    bg_c, fg_c, dot_c, lbl = (
                        _P["sem_blue_bg"], _P["sem_blue_fg"], _P["sem_blue_accent"], "Lote ZIP"
                    )
                elif tipo == "EXCEL":
                    bg_c, fg_c, dot_c, lbl = (
                        _P["sem_green_bg"], _P["sem_green_fg"], _P["sem_green_accent"], "Excel"
                    )
                else:
                    bg_c, fg_c, dot_c, lbl = (
                        _P["sem_amber_bg"], _P["sem_amber_fg"], _P["brand_accent"], "PDF"
                    )
                f_pill = QFont(option.font)
                f_pill.setPointSizeF(8.3)
                f_pill.setWeight(QFont.Weight.DemiBold)
                fm_pill = QFontMetrics(f_pill)
                pw = min(r.width(), fm_pill.horizontalAdvance(lbl) + 24)
                ph = 22
                py = rect.top() + (rect.height() - ph) // 2
                pill_rect = QRectF(float(r.left()), float(py), float(max(pw, 56)), float(ph))
                painter.setBrush(QColor(bg_c))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(pill_rect, 11.0, 11.0)
                painter.setBrush(QColor(dot_c))
                painter.drawEllipse(QRectF(pill_rect.left() + 8.0, pill_rect.center().y() - 3.0, 6.0, 6.0))
                painter.setFont(f_pill)
                painter.setPen(QColor(fg_c))
                txt_r = QRectF(pill_rect.left() + 18.0, pill_rect.top(), pill_rect.width() - 22.0, pill_rect.height())
                painter.drawText(txt_r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lbl)

            elif col == _HIST_COL_FOLIOS:
                l1 = str(ev.get("folios_resumen") or ev.get("grupo_key") or "—").strip()
                cca = str(ev.get("cca_anotado") or "").strip()
                id_inst = str(ev.get("id_instrumento") or "").strip()
                sub_parts: list[str] = []
                if cca:
                    sub_parts.append(f"CCA: {cca}")
                if id_inst:
                    sub_parts.append(id_inst)
                if not sub_parts:
                    cant = int(ev.get("cantidad_archivos") or 1)
                    gk = str(ev.get("grupo_key") or "").strip()
                    if gk and gk != l1:
                        sub_parts.append(gk)
                    elif cant > 1:
                        sub_parts.append(f"{cant} archivos")
                l2 = " · ".join(sub_parts) if sub_parts else "Registro individual"
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(l1, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(l2, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _HIST_COL_EMPRESA:
                emp = str(ev.get("empresa") or "—").strip()
                srv = str(ev.get("servicio") or "Control de Recepción").strip()
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(emp, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(srv, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _HIST_COL_ARCHIVO:
                fname = str(ev.get("nombre_archivo") or "").strip()
                if not fname:
                    gk = str(ev.get("grupo_key") or ev.get("folios_resumen") or "documento").strip()
                    ext = {"ZIP": ".zip", "EXCEL": ".xlsx"}.get(
                        str(ev.get("tipo_descarga") or "PDF").upper(), ".pdf"
                    )
                    fname = f"{gk}{ext}"
                cant = int(ev.get("cantidad_archivos") or 1)
                tipo = str(ev.get("tipo_descarga") or "PDF").upper()
                sub_f = (
                    f"{cant} archivo(s) empaquetados"
                    if tipo == "ZIP" and cant > 1
                    else (f"{cant} grupo(s) exportados" if tipo == "EXCEL" else "Archivo descargado")
                )
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(fname, Qt.TextElideMode.ElideMiddle, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(sub_f, Qt.TextElideMode.ElideRight, r.width()),
                )
        finally:
            painter.restore()


# ══════════════════════════════════════════════════════════════════════════════
# Buscador de Facturas — Delegate Minimalista de 5 Columnas (54 px)
# ══════════════════════════════════════════════════════════════════════════════
_FACT_COL_FACTURA = 0
_FACT_COL_CLIENTE = 1
_FACT_COL_FOLIOS = 2
_FACT_COL_SERVICIO = 3
_FACT_COL_CERTBS = 4

_FACT_HEADERS = [
    "FACTURA",
    "CLIENTE / PLANTA",
    "FOLIOS",
    "SERVICIO / RESP.",
    "CERT. B&S",
]
_FACT_ROW_H = 54


class BuscadorFacturasCellDelegate(QStyledItemDelegate):
    """Delegate de dos niveles para las 5 columnas de Buscador de Facturas (Claro & Oscuro)."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(max(40, option.rect.width()), _FACT_ROW_H)

    def paint(self, painter: QPainter, option, index) -> None:
        from ui.theme import PALETTE as _P

        if not painter.isActive():
            return
        it = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(it, dict):
            it = index.sibling(index.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not isinstance(it, dict):
            super().paint(painter, option, index)
            return

        col = index.column()
        row = index.row()
        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        fue_dl = bool(it.get("fue_descargado"))

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if selected:
                bg = QColor(_P["surface_hover"])
            elif hovered:
                bg = QColor(_P["dl_row_hover"] if fue_dl else _P["surface_hover"])
            elif fue_dl:
                bg = QColor(_P["dl_row_bg"])
            else:
                bg = QColor(_P["surface"] if row % 2 == 0 else _P["surface_muted"])

            painter.fillRect(rect, bg)
            if selected and col == 0:
                painter.fillRect(QRect(rect.left(), rect.top() + 3, 4, rect.height() - 6), QColor(_P["brand_accent"]))
            elif fue_dl and col == 0:
                painter.fillRect(QRect(rect.left(), rect.top() + 3, 3, rect.height() - 6), QColor(_P["dl_bar_accent"]))

            painter.setPen(QColor(_P["border"]))
            painter.drawLine(rect.bottomLeft(), rect.bottomRight())

            r = rect.adjusted(10, 6, -10, -6)
            f_main = QFont(option.font)
            f_main.setPointSizeF(9.0)
            f_main.setWeight(QFont.Weight.DemiBold)
            f_sub = QFont(option.font)
            f_sub.setPointSizeF(8.0)
            f_sub.setWeight(QFont.Weight.Normal)
            fm_main = QFontMetrics(f_main)
            fm_sub = QFontMetrics(f_sub)

            top_rect = QRect(r.left(), r.top() + 1, r.width(), 20)
            bot_rect = QRect(r.left(), r.top() + 22, r.width(), 18)

            if col == _FACT_COL_FACTURA:
                tiene_f = bool(it.get("tiene_factura"))
                f_txt = str(it.get("factura") or "Pendiente").strip() if tiene_f else "Sin factura"
                f_fec = str(it.get("fecha_factura") or it.get("fecha_orden") or "—").strip()
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"] if tiene_f else _P["sem_amber_fg"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(f_txt, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(f"Fecha: {f_fec}", Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _FACT_COL_CLIENTE:
                cli = str(it.get("cliente") or "—").strip()
                pla = str(it.get("planta") or "Planta Principal").strip()
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(cli, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(pla, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _FACT_COL_FOLIOS:
                f_res = str(it.get("folios_resumen") or "—").strip()
                tot_o = int(it.get("total_ordenes") or 0)
                pdfs_ok = int(it.get("pdfs_disponibles") or 0)
                sub_f = f"{tot_o} orden(es) · {pdfs_ok}/{tot_o} PDF"
                if fue_dl:
                    sub_f += " · ✓ Desc."
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(f_res, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["dl_meta_fg"] if fue_dl else _P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(sub_f, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _FACT_COL_SERVICIO:
                srv = str(it.get("servicio") or "Servicio").strip()
                resp = str(it.get("responsable") or "Sin asignar").strip()
                painter.setFont(f_main)
                painter.setPen(QColor(_P["text_primary"]))
                painter.drawText(
                    top_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_main.elidedText(srv, Qt.TextElideMode.ElideRight, r.width()),
                )
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["text_secondary"]))
                painter.drawText(
                    bot_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    fm_sub.elidedText(resp, Qt.TextElideMode.ElideRight, r.width()),
                )

            elif col == _FACT_COL_CERTBS:
                cert = str(it.get("cert_bs_resumen") or "N/A").strip()
                c_up = cert.upper()
                if c_up == "N/A":
                    painter.setFont(f_sub)
                    painter.setPen(QColor(_P["sem_neutral_fg"]))
                    painter.drawText(top_rect, Qt.AlignmentFlag.AlignCenter, "N/A")
                else:
                    if c_up == "PENDIENTE":
                        p_bg, p_fg, lbl_c = QColor(_P["sem_blue_bg"]), QColor(_P["sem_blue_fg"]), "• Pendiente"
                    else:
                        p_bg, p_fg, lbl_c = QColor(_P["sem_green_bg"]), QColor(_P["sem_green_fg"]), f"✓ {cert}"
                    f_p = QFont(option.font)
                    f_p.setPointSizeF(8.0)
                    f_p.setWeight(QFont.Weight.DemiBold)
                    fm_p = QFontMetrics(f_p)
                    el_c = fm_p.elidedText(lbl_c, Qt.TextElideMode.ElideRight, max(36, r.width() - 12))
                    pw = min(r.width(), fm_p.horizontalAdvance(el_c) + 16)
                    pill_r = QRectF(r.left() + (r.width() - pw) / 2.0, top_rect.top(), pw, 20)
                    path = QPainterPath()
                    path.addRoundedRect(pill_r, 6.0, 6.0)
                    painter.fillPath(path, p_bg)
                    painter.setFont(f_p)
                    painter.setPen(p_fg)
                    painter.drawText(pill_r.toRect(), Qt.AlignmentFlag.AlignCenter, el_c)

                conf_txt = "OS Confirmada" if it.get("confirmada") else "Sin confirmar"
                painter.setFont(f_sub)
                painter.setPen(QColor(_P["sem_green_fg"] if it.get("confirmada") else _P["text_tertiary"]))
                painter.drawText(bot_rect, Qt.AlignmentFlag.AlignCenter, conf_txt)
        finally:
            painter.restore()


# ══════════════════════════════════════════════════════════════════════════════
# ControlRecepcionTab — Pestaña Principal
# ══════════════════════════════════════════════════════════════════════════════
class ControlRecepcionTab(QWidget):
    """Módulo operativo Control de Recepción (exclusivo ADMIN y RECEPCION)."""

    goto_escaneos = pyqtSignal(str)
    descarga_registrada = pyqtSignal(dict)
    factura_actualizada = pyqtSignal(dict)

    PAGE_SIZE = 35

    def __init__(self, parent: Optional[QWidget] = None, auto_load: bool = True):
        super().__init__(parent)
        self.setObjectName("control_recepcion_tab")
        self.setProperty("canvas", True)

        self._pool = QThreadPool.globalInstance()
        self._active_view: str = "seguimiento"  # seguimiento | descargas | historial | facturas
        self._all_filas: list[dict[str, Any]] = []
        self._filtered_filas: list[dict[str, Any]] = []
        self._preset_fecha: str = "mes"  # hoy | semana | mes | todo
        self._criterio_fecha: str = "creacion"  # creacion | firmado
        self._active_kpi: str = ""       # "" | factura | cert_bs | confirmacion | escaneo
        self._dl_filter: str = "todas"   # todas | por_descargar | descargadas | sin_pdf
        self._desc_compact_pane: str = "pendientes"  # pendientes | descargadas
        self._desc_incluir_parciales: bool = False
        self._desc_bulk_downloading: bool = False
        self._desc_pending_zip_items: list[tuple[dict[str, Any], list[str]]] = []
        self._desc_counts: dict[str, int] = {
            "todas": 0,
            "no_descargadas": 0,
            "parciales": 0,
            "descargadas": 0,
            "sin_pdf": 0,
            "listos": 0,
            "completas": 0,
        }
        self._current_page: int = 1
        self._total_pages: int = 1
        self._loading: bool = False
        self._fetch_seq: int = 0
        self._swr_cache: dict[tuple[str, Optional[str], Optional[str], str], dict[str, Any]] = {}
        self._last_cache_key: Optional[tuple[str, Optional[str], Optional[str], str]] = None

        # Estado de vista Historial de Descargas
        self._hist_items: list[dict[str, Any]] = []
        self._hist_resumen: dict[str, Any] = {}
        self._hist_usuarios: list[str] = []
        self._hist_periodo: str = "mes"  # hoy | semana | mes | todo
        self._hist_folio_filter: str = ""
        self._hist_page: int = 1
        self._hist_total_pages: int = 1
        self._hist_total: int = 0
        self._hist_loading: bool = False
        self._hist_fetch_seq: int = 0
        self._hist_swr_cache: dict[tuple[str, str, str, str, str, int], dict[str, Any]] = {}

        # Estado de vista Buscador de Facturas
        self._fact_items: list[dict[str, Any]] = []
        self._fact_resumen: dict[str, Any] = {}
        self._fact_clientes_catalog: list[dict[str, Any]] = []
        self._fact_servicios_catalog: list[str] = []
        self._fact_selected_key: str = ""
        self._fact_page: int = 1
        self._fact_total_pages: int = 1
        self._fact_total: int = 0
        self._fact_loading: bool = False
        self._fact_fetch_seq: int = 0
        self._fact_swr_cache: dict[tuple[Any, ...], dict[str, Any]] = {}

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._apply_local_filters)

        self._hist_search_timer = QTimer(self)
        self._hist_search_timer.setSingleShot(True)
        self._hist_search_timer.setInterval(300)
        self._hist_search_timer.timeout.connect(lambda: self.refresh_historial(page=1))

        self._fact_search_timer = QTimer(self)
        self._fact_search_timer.setSingleShot(True)
        self._fact_search_timer.setInterval(300)
        self._fact_search_timer.timeout.connect(lambda: self.refresh_facturas(page=1))

        self._build_ui()
        self.apply_theme()

        try:
            from ui.theme import theme_manager
            theme_manager.theme_changed.connect(self.apply_theme)
        except Exception:
            pass

        # Carga inicial diferida para cero freeze al abrir la pestaña
        if auto_load:
            QTimer.singleShot(40, self.refresh)

    def _build_ui(self) -> None:
        self._is_compact = False
        self._col_widths_map = dict(_FIXED_COL_WIDTHS)
        self._min_stretch_map = dict(_MIN_STRETCH_WIDTHS)
        root_outer = QVBoxLayout(self)
        self._root_outer_lay = root_outer
        root_outer.setContentsMargins(20, 16, 20, 14)
        root_outer.setSpacing(10)

        # ── 1. Cabecera con título + acciones ─────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._lbl_title = QLabel("Control de Recepción")
        self._lbl_title.setProperty("role", "pageTitle")
        title_col.addWidget(self._lbl_title)

        self._lbl_sub = QLabel(
            "Seguimiento automático por fecha de Factura, Certificado de B&S, "
            "Confirmación de OS, Escaneo y Conteo de OS realizadas vs. en blanco."
        )
        self._lbl_sub.setProperty("role", "muted")
        self._lbl_sub.setWordWrap(True)
        self._lbl_sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_col.addWidget(self._lbl_sub)
        hdr.addLayout(title_col, 1)

        self._lbl_status = QLabel("")
        self._lbl_status.setProperty("role", "muted")
        hdr.addWidget(self._lbl_status)

        self._btn_refresh = QPushButton("Actualizar")
        self._btn_refresh.setProperty("variant", "secondary")
        self._btn_refresh.setFixedHeight(36)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self._on_header_refresh_clicked)
        hdr.addWidget(self._btn_refresh)

        self._btn_export = QPushButton("Exportar Excel (.xlsx)")
        self._btn_export.setObjectName("btn_export_excel_sec")
        self._btn_export.setProperty("variant", "secondary")
        self._btn_export.setFixedHeight(36)
        self._btn_export.setIconSize(QSize(15, 15))
        self._btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_export.clicked.connect(self._on_export_excel)
        hdr.addWidget(self._btn_export)
        root_outer.addLayout(hdr)

        # ── 1B. Selector segmentado de sub-vista ──────────────────────────────
        seg_row = QHBoxLayout()
        seg_row.setSpacing(10)
        self._view_switch_frame = QFrame()
        self._view_switch_frame.setObjectName("control_rec_view_switch")
        sw_lay = QHBoxLayout(self._view_switch_frame)
        sw_lay.setContentsMargins(4, 4, 4, 4)
        sw_lay.setSpacing(4)

        self._btn_view_seg = QPushButton("Seguimiento Operativo")
        self._btn_view_seg.setCheckable(True)
        self._btn_view_seg.setChecked(True)
        self._btn_view_seg.setFixedHeight(30)
        self._btn_view_seg.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_view_seg.clicked.connect(lambda: self._switch_view("seguimiento"))
        sw_lay.addWidget(self._btn_view_seg)

        self._btn_view_desc = QPushButton("Descargadas / No Descargadas")
        self._btn_view_desc.setCheckable(True)
        self._btn_view_desc.setChecked(False)
        self._btn_view_desc.setFixedHeight(30)
        self._btn_view_desc.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_view_desc.clicked.connect(lambda: self._switch_view("descargas"))
        sw_lay.addWidget(self._btn_view_desc)

        self._btn_view_hist = QPushButton("Historial de Descargas")
        self._btn_view_hist.setCheckable(True)
        self._btn_view_hist.setChecked(False)
        self._btn_view_hist.setFixedHeight(30)
        self._btn_view_hist.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_view_hist.clicked.connect(lambda: self._switch_view("historial"))
        sw_lay.addWidget(self._btn_view_hist)

        self._btn_view_fact = QPushButton("Buscador de Facturas")
        self._btn_view_fact.setCheckable(True)
        self._btn_view_fact.setChecked(False)
        self._btn_view_fact.setFixedHeight(30)
        self._btn_view_fact.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_view_fact.clicked.connect(lambda: self._switch_view("facturas"))
        sw_lay.addWidget(self._btn_view_fact)

        seg_row.addWidget(self._view_switch_frame)
        seg_row.addStretch(1)
        root_outer.addLayout(seg_row)

        self._stacked = QStackedWidget()
        root_outer.addWidget(self._stacked, 1)

        # Página 0: Seguimiento Operativo (mismo layout operativo original)
        self._page_seguimiento = QWidget()
        root = QVBoxLayout(self._page_seguimiento)
        self._seg_lay = root
        root.setContentsMargins(0, 2, 0, 0)
        root.setSpacing(12)

        # ── 2. Barra de 4 KPIs clicables monocromáticos ───────────────────────
        kpi_row = QHBoxLayout()
        self._kpi_row_lay = kpi_row
        kpi_row.setSpacing(10)
        self._kpi_cards: dict[str, _KpiFilterCard] = {
            "factura": _KpiFilterCard("factura", "Pendientes de Factura", self),
            "cert_bs": _KpiFilterCard("cert_bs", "Certificados B&S Pendientes", self),
            "confirmacion": _KpiFilterCard("confirmacion", "Sin Confirmar OS", self),
            "escaneo": _KpiFilterCard("escaneo", "Faltan de Escaneo / PDF", self),
        }
        for card in self._kpi_cards.values():
            card.clicked.connect(self._on_kpi_clicked)
            kpi_row.addWidget(card)
        root.addLayout(kpi_row)

        # ── 3. Barra de filtros rápidos ───────────────────────────────────────
        self._filter_bar = QFrame()
        self._filter_bar.setObjectName("control_rec_filter_bar")
        fb = QHBoxLayout(self._filter_bar)
        self._fb_lay = fb
        fb.setContentsMargins(12, 8, 12, 8)
        fb.setSpacing(8)

        self._preset_btns: dict[str, QPushButton] = {}
        for key, lbl in (("hoy", "Hoy"), ("semana", "Esta Semana"), ("mes", "Este Mes"), ("todo", "Todo")):
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(key == self._preset_fecha)
            b.setFixedHeight(32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._on_preset_clicked(k))
            self._preset_btns[key] = b
            fb.addWidget(b)

        self._combo_criterio_fecha = QComboBox()
        self._combo_criterio_fecha.setObjectName("cmb_criterio_fecha_recep")
        self._combo_criterio_fecha.setFixedHeight(32)
        self._combo_criterio_fecha.setMinimumWidth(186)
        self._combo_criterio_fecha.addItem("Fecha: Creación", "creacion")
        self._combo_criterio_fecha.addItem("Fecha: Servicio", "servicio")
        self._combo_criterio_fecha.addItem("Fecha: Conclusión / Firma", "firmado")
        self._combo_criterio_fecha.setToolTip(
            "Define si el filtro de período y la agrupación usan Fecha de Creación, Fecha de Servicio o Fecha de Conclusión / Firma"
        )
        self._combo_criterio_fecha.currentIndexChanged.connect(self._on_criterio_fecha_changed)
        fb.addWidget(self._combo_criterio_fecha)

        self._chk_solo_pend = QCheckBox("Solo pendientes")
        self._chk_solo_pend.stateChanged.connect(lambda _: self._apply_local_filters())
        fb.addWidget(self._chk_solo_pend)

        self._combo_tecnico = QComboBox()
        self._combo_tecnico.setFixedHeight(32)
        self._combo_tecnico.setMinimumWidth(165)
        self._combo_tecnico.addItem("Todos los responsables", "")
        self._combo_tecnico.currentIndexChanged.connect(self._on_combo_tecnico_changed)
        fb.addWidget(self._combo_tecnico)

        self._inp_search = QLineEdit()
        self._inp_search.setFixedHeight(32)
        self._inp_search.setPlaceholderText("Buscar empresa, folio, servicio, factura...")
        self._inp_search.setClearButtonEnabled(True)
        self._inp_search.textChanged.connect(self._on_seg_search_text_changed)
        fb.addWidget(self._inp_search, 1)

        root.addWidget(self._filter_bar)

        # ── 3b. Banner no bloqueante de diagnóstico de error + Reintentar ──────
        self._error_banner = QFrame()
        self._error_banner.setObjectName("control_rec_error_banner")
        eb_lay = QHBoxLayout(self._error_banner)
        eb_lay.setContentsMargins(12, 8, 12, 8)
        eb_lay.setSpacing(10)

        self._error_dot = QFrame(self._error_banner)
        self._error_dot.setFixedSize(6, 6)
        eb_lay.addWidget(self._error_dot)

        self._lbl_error_msg = QLabel("")
        self._lbl_error_msg.setWordWrap(True)
        self._lbl_error_msg.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        eb_lay.addWidget(self._lbl_error_msg, 1)

        self._btn_retry = QPushButton("Reintentar")
        self._btn_retry.setProperty("variant", "secondary")
        self._btn_retry.setFixedHeight(30)
        self._btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_retry.clicked.connect(self.refresh)
        eb_lay.addWidget(self._btn_retry)

        self._error_banner.hide()
        root.addWidget(self._error_banner)

        # ── 3b-bis. Píldoras rápidas de estado de descarga + conteos en vivo ──
        self._dl_filter_row = QFrame()
        self._dl_filter_row.setObjectName("control_rec_dl_pills_bar")
        dlf_lay = QHBoxLayout(self._dl_filter_row)
        dlf_lay.setContentsMargins(2, 0, 2, 0)
        dlf_lay.setSpacing(6)
        self._dl_filter_btns: dict[str, QPushButton] = {}
        for dk, dlbl in (
            ("todas", "Todas (0)"),
            ("por_descargar", "Por descargar (0)"),
            ("descargadas", "✓ Descargadas (0)"),
            ("sin_pdf", "Sin PDF (0)"),
        ):
            dbtn = QPushButton(dlbl)
            dbtn.setProperty("pesa_skip_qss_adapt", True)
            dbtn.setCheckable(True)
            dbtn.setChecked(dk == self._dl_filter)
            dbtn.setFixedHeight(28)
            dbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            dbtn.clicked.connect(lambda _=False, k=dk: self._set_dl_filter(k))
            self._dl_filter_btns[dk] = dbtn
            dlf_lay.addWidget(dbtn)
        dlf_lay.addStretch(1)
        root.addWidget(self._dl_filter_row)

        # ── 3c. Leyenda minimalista semántica + indicador de filtro KPI activo ─
        legend_row = QHBoxLayout()
        legend_row.setContentsMargins(2, 0, 2, 0)
        legend_row.setSpacing(8)

        self._lbl_active_kpi_badge = QLabel("")
        self._lbl_active_kpi_badge.hide()
        legend_row.addWidget(self._lbl_active_kpi_badge)

        self._btn_clear_kpi = QPushButton("Quitar filtro")
        self._btn_clear_kpi.setProperty("variant", "secondary")
        self._btn_clear_kpi.setFixedHeight(24)
        self._btn_clear_kpi.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_kpi.clicked.connect(lambda: self._on_kpi_clicked(self._active_kpi) if self._active_kpi else None)
        self._btn_clear_kpi.hide()
        legend_row.addWidget(self._btn_clear_kpi)

        legend_row.addStretch()

        self._lbl_legend = QLabel("")
        self._lbl_legend.setTextFormat(Qt.TextFormat.RichText)
        legend_row.addWidget(self._lbl_legend)
        root.addLayout(legend_row)

        # ── 4. Tabla operativa agrupada por Fecha ─────────────────────────────
        self._table_frame = QFrame()
        self._table_frame.setObjectName("control_rec_table_frame")
        tf_lay = QVBoxLayout(self._table_frame)
        tf_lay.setContentsMargins(0, 0, 0, 0)
        tf_lay.setSpacing(0)

        self._table = QTableWidget(0, len(_HEADERS), self)
        for col_i, h_lbl in enumerate(_HEADERS):
            h_item = QTableWidgetItem(h_lbl)
            align_h = (
                (Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                if col_i in _LEFT_ALIGN_COLS
                else Qt.AlignmentFlag.AlignCenter
            )
            h_item.setTextAlignment(align_h)
            self._table.setHorizontalHeaderItem(col_i, h_item)

        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.setWordWrap(True)
        self._table.setMouseTracking(True)
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._table.setProperty("borderless", True)

        self._delegate = ControlRecepcionCellDelegate(self._table)
        self._table.setItemDelegate(self._delegate)
        self._table.cellClicked.connect(self._on_cell_clicked)

        hdr_view = self._table.horizontalHeader()
        hdr_view.setStretchLastSection(False)
        hdr_view.setFixedHeight(38)
        hdr_view.setMinimumSectionSize(60)
        hdr_font = QFont(hdr_view.font())
        hdr_font.setPixelSize(11)
        hdr_font.setWeight(QFont.Weight.DemiBold)
        hdr_view.setFont(hdr_font)
        for col_i in range(len(_HEADERS)):
            if col_i in _STRETCH_COLS:
                hdr_view.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Stretch)
            else:
                hdr_view.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Fixed)
                self._table.setColumnWidth(col_i, _FIXED_COL_WIDTHS[col_i])
        self._distribute_column_widths()

        tf_lay.addWidget(self._table, 1)
        root.addWidget(self._table_frame, 1)

        # ── 5. Barra de paginación (50 grupos por página) ─────────────────────
        pag = QHBoxLayout()
        pag.setSpacing(10)
        self._lbl_pag_info = QLabel("0 registros")
        self._lbl_pag_info.setProperty("role", "muted")
        pag.addWidget(self._lbl_pag_info)
        pag.addStretch()

        self._btn_prev = QPushButton("Anterior")
        self._btn_prev.setProperty("variant", "secondary")
        self._btn_prev.setFixedHeight(30)
        self._btn_prev.clicked.connect(self._on_prev_page)
        pag.addWidget(self._btn_prev)

        self._lbl_page = QLabel("Página 1 de 1")
        self._lbl_page.setProperty("role", "fieldLabel")
        pag.addWidget(self._lbl_page)

        self._btn_next = QPushButton("Siguiente")
        self._btn_next.setProperty("variant", "secondary")
        self._btn_next.setFixedHeight(30)
        self._btn_next.clicked.connect(self._on_next_page)
        pag.addWidget(self._btn_next)
        root.addLayout(pag)

        self._stacked.addWidget(self._page_seguimiento)

        # ══════════════════════════════════════════════════════════════════════
        # Página 1: Historial de Descargas (Auditoría PDF / ZIP / Excel)
        # ══════════════════════════════════════════════════════════════════════
        self._page_historial = QWidget()
        h_lay = QVBoxLayout(self._page_historial)
        h_lay.setContentsMargins(0, 2, 0, 0)
        h_lay.setSpacing(10)

        h_cards_row = QHBoxLayout()
        h_cards_row.setSpacing(12)
        self._hist_cards: dict[str, _HistSummaryCard] = {
            "eventos": _HistSummaryCard("Descargas Registradas", accent_role="brand"),
            "pdfs": _HistSummaryCard("PDF Individuales", accent_role="amber"),
            "zips": _HistSummaryCard("Lotes ZIP", accent_role="blue"),
            "ultima": _HistSummaryCard("Última Descarga", accent_role="green"),
        }
        for c in self._hist_cards.values():
            h_cards_row.addWidget(c, 1)
        h_lay.addLayout(h_cards_row)

        self._hist_filter_bar = QFrame()
        self._hist_filter_bar.setObjectName("hist_rec_filter_bar")
        hf_lay = QHBoxLayout(self._hist_filter_bar)
        hf_lay.setContentsMargins(12, 8, 12, 8)
        hf_lay.setSpacing(8)

        self._hist_preset_btns: dict[str, QPushButton] = {}
        for p_key, p_lbl in (
            ("hoy", "Hoy"),
            ("semana", "Esta Semana"),
            ("mes", "Este Mes"),
            ("todo", "Todo"),
        ):
            p_btn = QPushButton(p_lbl)
            p_btn.setCheckable(True)
            p_btn.setChecked(p_key == self._hist_periodo)
            p_btn.setFixedHeight(32)
            p_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            p_btn.clicked.connect(lambda _, k=p_key: self._on_hist_periodo_clicked(k))
            self._hist_preset_btns[p_key] = p_btn
            hf_lay.addWidget(p_btn)

        self._cmb_hist_usuario = QComboBox()
        self._cmb_hist_usuario.setMinimumWidth(165)
        self._cmb_hist_usuario.setFixedHeight(32)
        self._cmb_hist_usuario.addItem("Todos los usuarios", "")
        self._cmb_hist_usuario.currentIndexChanged.connect(self._on_hist_filter_changed)
        hf_lay.addWidget(self._cmb_hist_usuario)

        self._cmb_hist_tipo = QComboBox()
        self._cmb_hist_tipo.setMinimumWidth(145)
        self._cmb_hist_tipo.setFixedHeight(32)
        self._cmb_hist_tipo.addItem("Todos los tipos", "todos")
        self._cmb_hist_tipo.addItem("PDF Individual", "PDF")
        self._cmb_hist_tipo.addItem("Lote ZIP", "ZIP")
        self._cmb_hist_tipo.addItem("Excel (.xlsx)", "EXCEL")
        self._cmb_hist_tipo.currentIndexChanged.connect(self._on_hist_filter_changed)
        hf_lay.addWidget(self._cmb_hist_tipo)

        self._inp_hist_search = QLineEdit()
        self._inp_hist_search.setMinimumWidth(150)
        self._inp_hist_search.setFixedHeight(32)
        self._inp_hist_search.setClearButtonEnabled(True)
        self._inp_hist_search.setPlaceholderText("Buscar folio, usuario, empresa o archivo...")
        self._inp_hist_search.textChanged.connect(lambda _: self._hist_search_timer.start())
        hf_lay.addWidget(self._inp_hist_search, 1)

        self._btn_hist_refresh = QPushButton("↻")
        self._btn_hist_refresh.setToolTip("Actualizar bitácora de descargas")
        self._btn_hist_refresh.setProperty("variant", "secondary")
        self._btn_hist_refresh.setFixedSize(34, 32)
        self._btn_hist_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_hist_refresh.clicked.connect(lambda: self.refresh_historial(force_network=True))
        hf_lay.addWidget(self._btn_hist_refresh)

        self._btn_hist_export = QPushButton("Exportar Bitácora (.xlsx)")
        self._btn_hist_export.setObjectName("btn_export_hist_xlsx")
        self._btn_hist_export.setProperty("variant", "secondary")
        self._btn_hist_export.setFixedHeight(32)
        self._btn_hist_export.setIconSize(QSize(15, 15))
        self._btn_hist_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_hist_export.clicked.connect(self._on_export_historial)
        hf_lay.addWidget(self._btn_hist_export)
        h_lay.addWidget(self._hist_filter_bar)

        # Chip de folio filtrado (cuando se llega desde "Hist. (N)")
        self._hist_chip_bar = QFrame()
        self._hist_chip_bar.setObjectName("hist_rec_chip_bar")
        self._hist_chip_bar.setVisible(False)
        hc_lay = QHBoxLayout(self._hist_chip_bar)
        hc_lay.setContentsMargins(12, 6, 12, 6)
        hc_lay.setSpacing(8)
        self._lbl_hist_chip = QLabel("")
        hc_lay.addWidget(self._lbl_hist_chip)
        self._btn_hist_clear_folio = QPushButton("✕ Ver todos")
        self._btn_hist_clear_folio.setFixedHeight(24)
        self._btn_hist_clear_folio.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_hist_clear_folio.clicked.connect(self._on_clear_hist_folio_filter)
        hc_lay.addWidget(self._btn_hist_clear_folio)
        hc_lay.addStretch(1)
        h_lay.addWidget(self._hist_chip_bar)

        # Tabla de Historial
        self._hist_table_frame = QFrame()
        self._hist_table_frame.setObjectName("hist_rec_table_frame")
        htf_lay = QVBoxLayout(self._hist_table_frame)
        htf_lay.setContentsMargins(1, 1, 1, 1)
        htf_lay.setSpacing(0)

        self._hist_table = QTableWidget(0, len(_HIST_HEADERS))
        self._hist_table.setHorizontalHeaderLabels(_HIST_HEADERS)
        self._hist_table.verticalHeader().setVisible(False)
        self._hist_table.verticalHeader().setDefaultSectionSize(_HIST_ROW_H)
        self._hist_table.setAlternatingRowColors(False)
        self._hist_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._hist_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._hist_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._hist_table.setMouseTracking(True)
        self._hist_table.setShowGrid(False)
        self._hist_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._hist_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._hist_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._hist_table.horizontalHeader().setFixedHeight(34)
        self._hist_table.horizontalHeader().setHighlightSections(False)
        self._hist_delegate = HistorialDescargasCellDelegate(self._hist_table)
        self._hist_table.setItemDelegate(self._hist_delegate)
        htf_lay.addWidget(self._hist_table, 1)

        self._lbl_hist_empty = QLabel("Sin descargas registradas para los filtros seleccionados.")
        self._lbl_hist_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_hist_empty.setFixedHeight(36)
        self._lbl_hist_empty.setVisible(False)
        htf_lay.addWidget(self._lbl_hist_empty)
        h_lay.addWidget(self._hist_table_frame, 1)

        # Barra de paginación del historial
        h_pag = QHBoxLayout()
        h_pag.setSpacing(10)
        self._lbl_hist_pag_info = QLabel("0 eventos")
        self._lbl_hist_pag_info.setProperty("role", "muted")
        h_pag.addWidget(self._lbl_hist_pag_info)
        h_pag.addStretch(1)

        self._btn_hist_prev = QPushButton("Anterior")
        self._btn_hist_prev.setProperty("variant", "secondary")
        self._btn_hist_prev.setFixedHeight(30)
        self._btn_hist_prev.clicked.connect(self._on_hist_prev_page)
        h_pag.addWidget(self._btn_hist_prev)

        self._lbl_hist_page = QLabel("Página 1 de 1")
        self._lbl_hist_page.setProperty("role", "fieldLabel")
        h_pag.addWidget(self._lbl_hist_page)

        self._btn_hist_next = QPushButton("Siguiente")
        self._btn_hist_next.setProperty("variant", "secondary")
        self._btn_hist_next.setFixedHeight(30)
        self._btn_hist_next.clicked.connect(self._on_hist_next_page)
        h_pag.addWidget(self._btn_hist_next)
        h_lay.addLayout(h_pag)

        self._stacked.addWidget(self._page_historial)

        # ══════════════════════════════════════════════════════════════════════
        # Página 2: Buscador de Facturas (Master-Detail 60% / 40% + Cascada)
        # ══════════════════════════════════════════════════════════════════════
        self._page_facturas = QWidget()
        f_lay = QVBoxLayout(self._page_facturas)
        f_lay.setContentsMargins(0, 2, 0, 0)
        f_lay.setSpacing(10)

        f_cards_row = QHBoxLayout()
        f_cards_row.setSpacing(12)
        self._fact_cards: dict[str, _HistSummaryCard] = {
            "facturas": _HistSummaryCard("Facturas Encontradas", accent_role="brand"),
            "ordenes": _HistSummaryCard("Órdenes Amparadas", accent_role="blue"),
            "clientes": _HistSummaryCard("Clientes", accent_role="amber"),
            "pdf_listo": _HistSummaryCard("Con PDF Listo", accent_role="green"),
        }
        for c in self._fact_cards.values():
            f_cards_row.addWidget(c, 1)
        f_lay.addLayout(f_cards_row)

        self._fact_filter_bar = QFrame()
        self._fact_filter_bar.setObjectName("fact_rec_filter_bar")
        ffb_lay = QVBoxLayout(self._fact_filter_bar)
        ffb_lay.setContentsMargins(12, 8, 12, 8)
        ffb_lay.setSpacing(8)

        # Fila 1: No. Factura | Folio OS | Cliente (buscable) | Planta / Sucursal (cascada)
        f_row1 = QHBoxLayout()
        f_row1.setSpacing(8)

        self._inp_fact_num = QLineEdit()
        self._inp_fact_num.setFixedHeight(32)
        self._inp_fact_num.setMinimumWidth(145)
        self._inp_fact_num.setClearButtonEnabled(True)
        self._inp_fact_num.setPlaceholderText("No. de Factura (ej. F-4821)...")
        self._inp_fact_num.textChanged.connect(lambda _: self._fact_search_timer.start())
        f_row1.addWidget(self._inp_fact_num, 2)

        self._inp_fact_folio = QLineEdit()
        self._inp_fact_folio.setFixedHeight(32)
        self._inp_fact_folio.setMinimumWidth(135)
        self._inp_fact_folio.setClearButtonEnabled(True)
        self._inp_fact_folio.setPlaceholderText("Folio OS (ej. OS-26-...)...")
        self._inp_fact_folio.textChanged.connect(lambda _: self._fact_search_timer.start())
        f_row1.addWidget(self._inp_fact_folio, 2)

        self._cmb_fact_cliente = QComboBox()
        self._cmb_fact_cliente.setEditable(True)
        self._cmb_fact_cliente.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._cmb_fact_cliente.setFixedHeight(32)
        self._cmb_fact_cliente.setMinimumWidth(210)
        if self._cmb_fact_cliente.lineEdit():
            self._cmb_fact_cliente.lineEdit().setPlaceholderText("Cliente (todos)")
        self._cmb_fact_cliente.addItem("Todos los clientes", "")
        self._cmb_fact_cliente.currentIndexChanged.connect(self._on_fact_cliente_changed)
        f_row1.addWidget(self._cmb_fact_cliente, 3)

        self._cmb_fact_planta = QComboBox()
        self._cmb_fact_planta.setFixedHeight(32)
        self._cmb_fact_planta.setMinimumWidth(190)
        self._cmb_fact_planta.addItem("Todas las plantas", "")
        self._cmb_fact_planta.currentIndexChanged.connect(lambda: self.refresh_facturas(page=1))
        f_row1.addWidget(self._cmb_fact_planta, 3)
        ffb_lay.addLayout(f_row1)

        # Fila 2: Tipo de Servicio | Estado | Rango de fechas | Limpiar filtros
        f_row2 = QHBoxLayout()
        f_row2.setSpacing(8)

        self._cmb_fact_servicio = QComboBox()
        self._cmb_fact_servicio.setFixedHeight(32)
        self._cmb_fact_servicio.setMinimumWidth(175)
        self._cmb_fact_servicio.addItem("Todos los servicios", "")
        self._cmb_fact_servicio.currentIndexChanged.connect(lambda: self.refresh_facturas(page=1))
        f_row2.addWidget(self._cmb_fact_servicio, 2)

        self._cmb_fact_estado = QComboBox()
        self._cmb_fact_estado.setFixedHeight(32)
        self._cmb_fact_estado.setMinimumWidth(145)
        self._cmb_fact_estado.addItem("Facturadas", "facturadas")
        self._cmb_fact_estado.addItem("Sin factura", "sin_factura")
        self._cmb_fact_estado.addItem("Todas", "todas")
        self._cmb_fact_estado.currentIndexChanged.connect(lambda: self.refresh_facturas(page=1))
        f_row2.addWidget(self._cmb_fact_estado, 1)

        self._chk_fact_fechas = QCheckBox("Rango de fechas:")
        self._chk_fact_fechas.setChecked(False)
        self._chk_fact_fechas.toggled.connect(self._on_fact_fecha_toggle)
        f_row2.addWidget(self._chk_fact_fechas)

        self._de_fact_desde = QDateEdit()
        self._de_fact_desde.setCalendarPopup(True)
        self._de_fact_desde.setDisplayFormat("yyyy-MM-dd")
        self._de_fact_desde.setDate(QDate.currentDate().addMonths(-1))
        self._de_fact_desde.setFixedHeight(32)
        self._de_fact_desde.setEnabled(False)
        self._de_fact_desde.dateChanged.connect(lambda _: self._on_fact_date_changed())
        f_row2.addWidget(self._de_fact_desde)

        self._de_fact_hasta = QDateEdit()
        self._de_fact_hasta.setCalendarPopup(True)
        self._de_fact_hasta.setDisplayFormat("yyyy-MM-dd")
        self._de_fact_hasta.setDate(QDate.currentDate())
        self._de_fact_hasta.setFixedHeight(32)
        self._de_fact_hasta.setEnabled(False)
        self._de_fact_hasta.dateChanged.connect(lambda _: self._on_fact_date_changed())
        f_row2.addWidget(self._de_fact_hasta)

        f_row2.addStretch(1)

        self._btn_fact_clear = QPushButton("Limpiar filtros")
        self._btn_fact_clear.setProperty("variant", "secondary")
        self._btn_fact_clear.setFixedHeight(32)
        self._btn_fact_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_fact_clear.clicked.connect(self._on_clear_fact_filters)
        f_row2.addWidget(self._btn_fact_clear)

        ffb_lay.addLayout(f_row2)
        f_lay.addWidget(self._fact_filter_bar)

        # Workspace Split Master-Detail (60% Izquierda / 40% Derecha)
        self._fact_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._fact_splitter.setChildrenCollapsible(False)
        self._fact_splitter.setHandleWidth(8)

        fact_left = QWidget()
        fl_lay = QVBoxLayout(fact_left)
        fl_lay.setContentsMargins(0, 0, 0, 0)
        fl_lay.setSpacing(8)

        self._fact_table_frame = QFrame()
        self._fact_table_frame.setObjectName("fact_rec_table_frame")
        ftf_lay = QVBoxLayout(self._fact_table_frame)
        ftf_lay.setContentsMargins(1, 1, 1, 1)
        ftf_lay.setSpacing(0)

        self._fact_table = QTableWidget(0, len(_FACT_HEADERS))
        self._fact_table.setHorizontalHeaderLabels(_FACT_HEADERS)
        self._fact_table.verticalHeader().setVisible(False)
        self._fact_table.verticalHeader().setDefaultSectionSize(_FACT_ROW_H)
        self._fact_table.setAlternatingRowColors(False)
        self._fact_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._fact_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._fact_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._fact_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._fact_table.setMouseTracking(True)
        self._fact_table.setShowGrid(False)
        self._fact_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._fact_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._fact_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._fact_table.horizontalHeader().setFixedHeight(34)
        self._fact_table.horizontalHeader().setHighlightSections(False)
        self._fact_delegate = BuscadorFacturasCellDelegate(self._fact_table)
        self._fact_table.setItemDelegate(self._fact_delegate)
        self._fact_table.itemSelectionChanged.connect(self._on_fact_selection_changed)
        ftf_lay.addWidget(self._fact_table, 1)

        self._lbl_fact_empty = QLabel("Sin facturas o grupos para los filtros seleccionados.")
        self._lbl_fact_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_fact_empty.setFixedHeight(38)
        self._lbl_fact_empty.setVisible(False)
        ftf_lay.addWidget(self._lbl_fact_empty)
        fl_lay.addWidget(self._fact_table_frame, 1)

        f_pag = QHBoxLayout()
        f_pag.setSpacing(10)
        self._lbl_fact_pag_info = QLabel("0 registros")
        self._lbl_fact_pag_info.setProperty("role", "muted")
        f_pag.addWidget(self._lbl_fact_pag_info)
        f_pag.addStretch(1)

        self._btn_fact_prev = QPushButton("Anterior")
        self._btn_fact_prev.setProperty("variant", "secondary")
        self._btn_fact_prev.setFixedHeight(30)
        self._btn_fact_prev.clicked.connect(self._on_fact_prev_page)
        f_pag.addWidget(self._btn_fact_prev)

        self._lbl_fact_page = QLabel("Página 1 de 1")
        self._lbl_fact_page.setProperty("role", "fieldLabel")
        f_pag.addWidget(self._lbl_fact_page)

        self._btn_fact_next = QPushButton("Siguiente")
        self._btn_fact_next.setProperty("variant", "secondary")
        self._btn_fact_next.setFixedHeight(30)
        self._btn_fact_next.clicked.connect(self._on_fact_next_page)
        f_pag.addWidget(self._btn_fact_next)

        self._btn_fact_toggle_det = QPushButton("Ocultar detalle")
        self._btn_fact_toggle_det.setProperty("variant", "secondary")
        self._btn_fact_toggle_det.setFixedHeight(30)
        self._btn_fact_toggle_det.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_fact_toggle_det.clicked.connect(self._toggle_fact_detail_pane)
        f_pag.addWidget(self._btn_fact_toggle_det)
        fl_lay.addLayout(f_pag)

        # Panel Derecho: Detalle de Factura + Órdenes vinculadas
        self._fact_detail_frame = QFrame()
        self._fact_detail_frame.setObjectName("fact_rec_detail_card")
        self._fact_detail_frame.setMinimumWidth(330)
        fd_outer = QVBoxLayout(self._fact_detail_frame)
        fd_outer.setContentsMargins(0, 0, 0, 0)
        fd_outer.setSpacing(0)

        self._fact_detail_scroll = QScrollArea()
        self._fact_detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._fact_detail_scroll.setWidgetResizable(True)
        self._fact_detail_inner = QWidget()
        self._fact_detail_lay = QVBoxLayout(self._fact_detail_inner)
        self._fact_detail_lay.setContentsMargins(16, 14, 16, 16)
        self._fact_detail_lay.setSpacing(12)
        self._fact_detail_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._fact_detail_scroll.setWidget(self._fact_detail_inner)
        fd_outer.addWidget(self._fact_detail_scroll, 1)

        self._fact_splitter.addWidget(fact_left)
        self._fact_splitter.addWidget(self._fact_detail_frame)
        self._fact_splitter.setStretchFactor(0, 60)
        self._fact_splitter.setStretchFactor(1, 40)
        self._fact_splitter.setSizes([720, 480])
        f_lay.addWidget(self._fact_splitter, 1)

        self._stacked.addWidget(self._page_facturas)

        # Página 3: Apartado visual Descargadas / No Descargadas
        self._page_descargas = self._build_descargas_page()
        self._stacked.addWidget(self._page_descargas)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._distribute_column_widths()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._distribute_column_widths()

    def _distribute_column_widths(self) -> None:
        """Respeta anchos mínimos en laptops 1366×768 (scroll horizontal) y usa Stretch en 2560×1080."""
        if hasattr(self, "_table"):
            hdr = self._table.horizontalHeader()
            vp_w = self._table.viewport().width() if self._table.viewport() else self.width()
            cw_map = getattr(self, "_col_widths_map", _FIXED_COL_WIDTHS)
            ms_map = getattr(self, "_min_stretch_map", _MIN_STRETCH_WIDTHS)
            total_min_need = sum(cw_map.values()) + sum(ms_map.values())
            use_stretch = vp_w >= total_min_need

            for col_i in range(len(_HEADERS)):
                if col_i in _STRETCH_COLS:
                    if use_stretch:
                        if hdr.sectionResizeMode(col_i) != QHeaderView.ResizeMode.Stretch:
                            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Stretch)
                    else:
                        if hdr.sectionResizeMode(col_i) != QHeaderView.ResizeMode.Interactive:
                            hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Interactive)
                        self._table.setColumnWidth(col_i, ms_map[col_i])
                else:
                    if hdr.sectionResizeMode(col_i) != QHeaderView.ResizeMode.Fixed:
                        hdr.setSectionResizeMode(col_i, QHeaderView.ResizeMode.Fixed)
                    self._table.setColumnWidth(col_i, cw_map[col_i])
            hdr.resizeSections()

        if hasattr(self, "_hist_table"):
            hhdr = self._hist_table.horizontalHeader()
            h_vp_w = self._hist_table.viewport().width() if self._hist_table.viewport() else self.width()
            min_w = {
                _HIST_COL_FECHA: 140,
                _HIST_COL_USUARIO: 175,
                _HIST_COL_TIPO: 105,
                _HIST_COL_FOLIOS: 165,
                _HIST_COL_EMPRESA: 210,
                _HIST_COL_ARCHIVO: 220,
            }
            use_h_stretch = h_vp_w >= sum(min_w.values())
            for ci in range(len(_HIST_HEADERS)):
                if ci in (_HIST_COL_FECHA, _HIST_COL_TIPO):
                    if hhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Fixed:
                        hhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Fixed)
                    self._hist_table.setColumnWidth(ci, min_w[ci])
                elif use_h_stretch and ci in (_HIST_COL_EMPRESA, _HIST_COL_ARCHIVO):
                    if hhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Stretch:
                        hhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Stretch)
                else:
                    if hhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Interactive:
                        hhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Interactive)
                    extra_w = min_w[ci] + (20 if use_h_stretch and h_vp_w >= 1450 else 0)
                    self._hist_table.setColumnWidth(ci, extra_w)
            hhdr.resizeSections()

        if hasattr(self, "_fact_table"):
            fhdr = self._fact_table.horizontalHeader()
            f_vp_w = self._fact_table.viewport().width() if self._fact_table.viewport() else 600
            f_min = {
                _FACT_COL_FACTURA: 125,
                _FACT_COL_CLIENTE: 185,
                _FACT_COL_FOLIOS: 145,
                _FACT_COL_SERVICIO: 140,
                _FACT_COL_CERTBS: 112,
            }
            use_f_stretch = f_vp_w >= sum(f_min.values())
            for ci in range(len(_FACT_HEADERS)):
                if ci in (_FACT_COL_FACTURA, _FACT_COL_CERTBS):
                    if fhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Fixed:
                        fhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Fixed)
                    self._fact_table.setColumnWidth(ci, f_min[ci])
                elif use_f_stretch and ci in (_FACT_COL_CLIENTE, _FACT_COL_FOLIOS):
                    if fhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Stretch:
                        fhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Stretch)
                else:
                    if fhdr.sectionResizeMode(ci) != QHeaderView.ResizeMode.Interactive:
                        fhdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Interactive)
                    self._fact_table.setColumnWidth(ci, f_min[ci])
            fhdr.resizeSections()

    def apply_theme(self, is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        if hasattr(self, "_view_switch_frame"):
            pad_sw = "0 10px" if getattr(self, "_is_compact", False) else "0 14px"
            self._view_switch_frame.setStyleSheet(
                f"QFrame#control_rec_view_switch {{"
                f" background-color: {_P['surface_muted']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 9px;"
                f"}}"
            )
            for v_key, v_btn in (
                ("seguimiento", self._btn_view_seg),
                ("descargas", getattr(self, "_btn_view_desc", None)),
                ("historial", self._btn_view_hist),
                ("facturas", getattr(self, "_btn_view_fact", None)),
            ):
                if v_btn is None:
                    continue
                active = (v_key == self._active_view)
                if active:
                    v_btn.setStyleSheet(
                        f"QPushButton {{ background-color: {_P['brand_accent']}; color: #FFFFFF;"
                        f" border: none; border-radius: 7px; font-size: 12px; font-weight: 700; padding: {pad_sw}; }}"
                    )
                else:
                    v_btn.setStyleSheet(
                        f"QPushButton {{ background-color: transparent; color: {_P['text_secondary']};"
                        f" border: none; border-radius: 7px; font-size: 12px; font-weight: 600; padding: {pad_sw}; }}"
                        f"QPushButton:hover {{ background-color: {_P['surface_hover']}; color: {_P['text_primary']}; }}"
                    )

        self._filter_bar.setStyleSheet(
            f"QFrame#control_rec_filter_bar {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border']};"
            f" border-radius: 10px;"
            f"}}"
        )
        self._table_frame.setStyleSheet(
            f"QFrame#control_rec_table_frame {{"
            f" background-color: {_P['surface']};"
            f" border: 1px solid {_P['border']};"
            f" border-radius: 10px;"
            f"}}"
        )
        if hasattr(self, "_error_banner"):
            self._error_banner.setStyleSheet(
                f"QFrame#control_rec_error_banner {{"
                f" background-color: {_P['surface_muted']};"
                f" border: 1px solid {_P['brand_accent']};"
                f" border-radius: 10px;"
                f"}}"
            )
            self._error_dot.setStyleSheet(
                f"background-color: {_P['brand_accent']}; border-radius: 3px; border: none;"
            )
            self._lbl_error_msg.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {_P['text_primary']}; background: transparent; border: none;"
            )
        self._btn_export.setIcon(_make_export_icon(_P["text_primary"]))
        self._btn_export.setStyleSheet(
            f"QPushButton#btn_export_excel_sec {{"
            f" background-color: {_P['surface']};"
            f" color: {_P['text_primary']};"
            f" border: 1px solid {_P['border_strong']};"
            f" border-radius: 8px;"
            f" font-size: 12px; font-weight: 600; padding: 0 14px;"
            f"}}"
            f"QPushButton#btn_export_excel_sec:hover {{"
            f" background-color: {_P['surface_hover']};"
            f"}}"
        )
        self._table.horizontalHeader().setStyleSheet(
            f"QHeaderView::section {{"
            f" background-color: {_P['surface_muted']};"
            f" color: {_P['text_secondary']};"
            f" border: none;"
            f" border-bottom: 1px solid {_P['border']};"
            f" font-size: 11px; font-weight: 600;"
            f" padding: 0 4px;"
            f"}}"
        )
        for key, btn in self._preset_btns.items():
            active = (key == self._preset_fecha)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['brand_accent']}; color: #FFFFFF;"
                    f" border: 1px solid {_P['brand_accent']}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 700; padding: 0 12px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                    f" border: 1px solid {_P['border']}; border-radius: 7px;"
                    f" font-size: 12px; font-weight: 600; padding: 0 12px; }}"
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
                )
        for card in self._kpi_cards.values():
            card.apply_theme(is_dark)

        # Tema para sub-vista Historial de Descargas
        if hasattr(self, "_hist_cards"):
            for hcard in self._hist_cards.values():
                hcard.apply_theme(is_dark)
        if hasattr(self, "_hist_filter_bar"):
            self._hist_filter_bar.setStyleSheet(
                f"QFrame#hist_rec_filter_bar {{"
                f" background-color: {_P['surface']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 10px;"
                f"}}"
            )
            for hkey, hbtn in self._hist_preset_btns.items():
                h_act = (hkey == self._hist_periodo)
                if h_act:
                    hbtn.setStyleSheet(
                        f"QPushButton {{ background-color: {_P['brand_accent']}; color: #FFFFFF;"
                        f" border: 1px solid {_P['brand_accent']}; border-radius: 7px;"
                        f" font-size: 12px; font-weight: 700; padding: 0 11px; }}"
                    )
                else:
                    hbtn.setStyleSheet(
                        f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                        f" border: 1px solid {_P['border']}; border-radius: 7px;"
                        f" font-size: 12px; font-weight: 600; padding: 0 11px; }}"
                        f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
                    )
            self._btn_hist_export.setIcon(_make_export_icon(_P["text_primary"]))
            self._btn_hist_export.setStyleSheet(
                f"QPushButton#btn_export_hist_xlsx {{"
                f" background-color: {_P['surface']};"
                f" color: {_P['text_primary']};"
                f" border: 1px solid {_P['border_strong']};"
                f" border-radius: 8px;"
                f" font-size: 12px; font-weight: 600; padding: 0 12px;"
                f"}}"
                f"QPushButton#btn_export_hist_xlsx:hover {{ background-color: {_P['surface_hover']}; }}"
            )
        if hasattr(self, "_hist_chip_bar"):
            self._hist_chip_bar.setStyleSheet(
                f"QFrame#hist_rec_chip_bar {{"
                f" background-color: {_P['sem_blue_bg']};"
                f" border: 1px solid {_P['sem_blue_accent']};"
                f" border-radius: 8px;"
                f"}}"
            )
            self._lbl_hist_chip.setStyleSheet(
                f"color: {_P['sem_blue_fg']}; font-size: 12px; font-weight: 600; background: transparent; border: none;"
            )
            self._btn_hist_clear_folio.setStyleSheet(
                f"QPushButton {{ background-color: {_P['surface']}; color: {_P['sem_blue_fg']};"
                f" border: 1px solid {_P['sem_blue_accent']}; border-radius: 6px; font-size: 11px; font-weight: 600; padding: 0 8px; }}"
                f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
            )
        if hasattr(self, "_hist_table_frame"):
            self._hist_table_frame.setStyleSheet(
                f"QFrame#hist_rec_table_frame {{"
                f" background-color: {_P['surface']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 10px;"
                f"}}"
            )
            self._hist_table.setStyleSheet(
                f"QTableWidget {{ background-color: {_P['surface']}; border: none; color: {_P['text_primary']}; }}"
            )
            self._hist_table.horizontalHeader().setStyleSheet(
                f"QHeaderView::section {{"
                f" background-color: {_P['surface_muted']};"
                f" color: {_P['text_secondary']};"
                f" border: none;"
                f" border-bottom: 1px solid {_P['border']};"
                f" font-size: 11px; font-weight: 600;"
                f" padding: 0 8px;"
                f"}}"
            )
            self._lbl_hist_empty.setStyleSheet(
                f"color: {_P['text_secondary']}; font-size: 12px; background-color: {_P['surface']};"
                f" border-top: 1px solid {_P['border']};"
            )
            self._hist_table.viewport().update()

        if hasattr(self, "_lbl_legend"):
            self._lbl_legend.setText(
                f"<span style='font-size:11px; color:{_P['text_secondary']};'>"
                f"<span style='color:{_P['dl_bar_accent']}; font-weight:700;'>●</span> Descargado"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;"
                f"<span style='color:{_P['sem_green_accent']}; font-weight:700;'>●</span> Completo"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;"
                f"<span style='color:{_P['sem_amber_accent']}; font-weight:700;'>●</span> Pendiente admin"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;"
                f"<span style='color:{_P['sem_blue_accent']}; font-weight:700;'>●</span> Cert. B&amp;S"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;"
                f"<span style='color:{_P['sem_red_accent']}; font-weight:700;'>●</span> Faltan OS / Escaneo"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;"
                f"<span style='color:{_P['sem_neutral_fg']}; font-weight:600;'>N/A</span> No aplica"
                f"</span>"
            )
        if hasattr(self, "_dl_filter_btns"):
            for dk, dbtn in self._dl_filter_btns.items():
                d_act = (dk == self._dl_filter)
                if d_act:
                    if dk == "descargadas":
                        bg_p, fg_p, br_p = _P["sem_green_bg"], _P["sem_green_fg"], _P["sem_green_accent"]
                    elif dk == "por_descargar":
                        bg_p, fg_p, br_p = _P["sem_blue_bg"], _P["sem_blue_fg"], _P["sem_blue_accent"]
                    elif dk == "sin_pdf":
                        bg_p, fg_p, br_p = _P["sem_amber_bg"], _P["sem_amber_fg"], _P["sem_amber_accent"]
                    else:
                        bg_p, fg_p, br_p = _P["text_primary"], _P["surface"], _P["text_primary"]
                    dbtn.setStyleSheet(
                        f"QPushButton {{ background-color: {bg_p}; color: {fg_p};"
                        f" border: 1px solid {br_p}; border-radius: 14px;"
                        f" font-size: 11.5px; font-weight: 700; padding: 0 11px; }}"
                    )
                else:
                    dbtn.setStyleSheet(
                        f"QPushButton {{ background-color: {_P['surface']}; color: {_P['text_secondary']};"
                        f" border: 1px solid {_P['border']}; border-radius: 14px;"
                        f" font-size: 11.5px; font-weight: 600; padding: 0 11px; }}"
                        f"QPushButton:hover {{ background-color: {_P['surface_hover']}; color: {_P['text_primary']}; }}"
                    )
        if hasattr(self, "_lbl_active_kpi_badge"):
            self._sync_active_kpi_badge()
        if hasattr(self, "_table"):
            self._table.viewport().update()
        if hasattr(self, "_page_facturas"):
            self._apply_facturas_theme(is_dark)
        if hasattr(self, "_page_descargas"):
            self._apply_descargas_theme(is_dark)

    # ── Rango de fecha y carga asíncrona ──────────────────────────────────────
    def _get_date_range(self) -> tuple[Optional[str], Optional[str]]:
        hoy = date.today()
        if self._preset_fecha == "hoy":
            return hoy.isoformat(), hoy.isoformat()
        if self._preset_fecha == "semana":
            ini = hoy - timedelta(days=hoy.weekday())
            return ini.isoformat(), hoy.isoformat()
        if self._preset_fecha == "mes":
            ini = hoy.replace(day=1)
            return ini.isoformat(), hoy.isoformat()
        return None, None

    def _on_preset_clicked(self, key: str) -> None:
        self._preset_fecha = key
        for k, b in self._preset_btns.items():
            b.setChecked(k == key)
        if hasattr(self, "_desc_preset_btns"):
            for k, b in self._desc_preset_btns.items():
                b.setChecked(k == key)
        self.apply_theme()
        self.refresh()

    def _set_dl_filter(self, key: str) -> None:
        valid = ("todas", "por_descargar", "descargadas", "sin_pdf")
        self._dl_filter = key if key in valid else "todas"
        if hasattr(self, "_dl_filter_btns"):
            for dk, b in self._dl_filter_btns.items():
                b.setChecked(dk == self._dl_filter)
        self._current_page = 1
        self.apply_theme()
        self._apply_local_filters()

    def _on_combo_tecnico_changed(self) -> None:
        tec = str(self._combo_tecnico.currentData() or "")
        if hasattr(self, "_desc_combo_tecnico"):
            self._desc_combo_tecnico.blockSignals(True)
            idx = self._desc_combo_tecnico.findData(tec)
            self._desc_combo_tecnico.setCurrentIndex(idx if idx >= 0 else 0)
            self._desc_combo_tecnico.blockSignals(False)
        self._current_page = 1
        self._apply_local_filters()

    def _on_desc_combo_tecnico_changed(self) -> None:
        if not hasattr(self, "_desc_combo_tecnico"):
            return
        tec = str(self._desc_combo_tecnico.currentData() or "")
        self._combo_tecnico.blockSignals(True)
        idx = self._combo_tecnico.findData(tec)
        self._combo_tecnico.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo_tecnico.blockSignals(False)
        self._current_page = 1
        self._apply_local_filters()

    def _on_seg_search_text_changed(self, txt: str) -> None:
        if hasattr(self, "_desc_inp_search") and self._desc_inp_search.text() != txt:
            self._desc_inp_search.blockSignals(True)
            self._desc_inp_search.setText(txt)
            self._desc_inp_search.blockSignals(False)
        self._search_timer.start()

    def _on_desc_search_text_changed(self, txt: str) -> None:
        if self._inp_search.text() != txt:
            self._inp_search.blockSignals(True)
            self._inp_search.setText(txt)
            self._inp_search.blockSignals(False)
        self._search_timer.start()

    def _sync_active_kpi_badge(self) -> None:
        from ui.theme import PALETTE as _P
        if not hasattr(self, "_lbl_active_kpi_badge"):
            return
        if not self._active_kpi:
            self._lbl_active_kpi_badge.hide()
            self._btn_clear_kpi.hide()
            return
        titulo_f = _KPI_TITLES_CORTOS.get(self._active_kpi, self._active_kpi)
        self._lbl_active_kpi_badge.setText(f"Filtro rápido: {titulo_f}")
        self._lbl_active_kpi_badge.setStyleSheet(
            f"font-size: 11px; font-weight: 600; color: {_P['text_primary']};"
            f" background-color: {_P['surface_muted']}; border: 1px solid {_P['border_strong']};"
            f" border-radius: 6px; padding: 3px 8px;"
        )
        self._lbl_active_kpi_badge.show()
        self._btn_clear_kpi.show()

    def _on_kpi_clicked(self, key: str) -> None:
        self._active_kpi = "" if self._active_kpi == key else key
        for k, card in self._kpi_cards.items():
            card.set_active(k == self._active_kpi)
        self._sync_active_kpi_badge()
        self._current_page = 1
        self._apply_local_filters()

    def _on_criterio_fecha_changed(self) -> None:
        from services.control_recepcion_service import normalizar_criterio_fecha
        self._criterio_fecha = normalizar_criterio_fecha(self._combo_criterio_fecha.currentData())
        self._current_page = 1
        self.refresh()

    def refresh(self) -> None:
        desde, hasta = self._get_date_range()
        cache_key = (self._preset_fecha, desde, hasta, self._criterio_fecha)
        self._last_cache_key = cache_key
        self._fetch_seq += 1
        seq = self._fetch_seq
        self._loading = True
        self._btn_refresh.setEnabled(False)
        if hasattr(self, "_btn_retry"):
            self._btn_retry.setEnabled(False)

        cached = self._swr_cache.get(cache_key)
        if isinstance(cached, dict):
            self._apply_payload(cached, status_prefix="Actualizando en segundo plano")
        else:
            self._lbl_status.setText("Cargando...")
            self._lbl_status.setToolTip("")

        task = _FetchControlTask(
            desde=desde,
            hasta=hasta,
            periodo=self._preset_fecha,
            criterio_fecha=self._criterio_fecha,
        )
        task.signals.finished.connect(
            lambda data, s=seq, ck=cache_key: self._on_fetch_ok(data, seq=s, cache_key=ck)
        )
        task.signals.error.connect(
            lambda err, s=seq: self._on_fetch_err(err, seq=s)
        )
        self._pool.start(task)

    def _apply_payload(self, data: dict[str, Any], *, status_prefix: Optional[str] = None) -> None:
        self._all_filas = list(data.get("filas") or data.get("items") or [])
        if status_prefix:
            self._lbl_status.setText(f"{len(self._all_filas)} grupos · {status_prefix}...")
        else:
            self._lbl_status.setText(f"{len(self._all_filas)} grupos cargados")
        self._lbl_status.setToolTip("")
        if hasattr(self, "_error_banner"):
            self._error_banner.hide()
            self._error_banner.setToolTip("")

        # Actualizar combo de responsables preservando selección en ambas sub-vistas
        cur_tec = self._combo_tecnico.currentData() or ""
        tec_list = [str(t) for t in (data.get("tecnicos") or data.get("responsables") or [])]
        for cmb in (self._combo_tecnico, getattr(self, "_desc_combo_tecnico", None)):
            if cmb is None:
                continue
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItem("Todos los responsables", "")
            for t in tec_list:
                cmb.addItem(t, t)
            idx = cmb.findData(cur_tec)
            cmb.setCurrentIndex(idx if idx >= 0 else 0)
            cmb.blockSignals(False)

        self._update_kpis(data.get("kpis") or calcular_kpis_control_recepcion(self._all_filas))
        self._current_page = 1
        self._apply_local_filters()

    def _on_fetch_ok(
        self,
        data: dict[str, Any],
        *,
        seq: Optional[int] = None,
        cache_key: Optional[tuple[str, Optional[str], Optional[str], str]] = None,
    ) -> None:
        if seq is not None and seq != self._fetch_seq:
            return
        self._loading = False
        self._btn_refresh.setEnabled(True)
        if hasattr(self, "_btn_retry"):
            self._btn_retry.setEnabled(True)
        payload = dict(data or {})
        ck = cache_key or self._last_cache_key
        if ck is not None:
            self._swr_cache[ck] = payload
        self._apply_payload(payload)

    def _on_fetch_err(self, err: str, *, seq: Optional[int] = None) -> None:
        if seq is not None and seq != self._fetch_seq:
            return
        self._loading = False
        self._btn_refresh.setEnabled(True)
        if hasattr(self, "_btn_retry"):
            self._btn_retry.setEnabled(True)
        raw_err = str(err or "Error desconocido").strip()
        m_http = re.search(r"HTTP\s+(\d{3})", raw_err, flags=re.IGNORECASE)
        resumen_motivo = f"HTTP {m_http.group(1)}" if m_http else raw_err.splitlines()[0][:68]
        short_lbl = f"Error al cargar ({resumen_motivo} — clic en Actualizar)"
        self._lbl_status.setText(short_lbl)
        self._lbl_status.setToolTip(raw_err)
        if hasattr(self, "_error_banner"):
            self._lbl_error_msg.setText(f"No se pudo cargar Control de Recepción ({raw_err[:180]})")
            self._error_banner.setToolTip(raw_err)
            self._error_banner.show()
        logger.error("ControlRecepcionTab fetch error: %s", raw_err)

    def _update_kpis(self, kpis: dict[str, int]) -> None:
        self._kpi_cards["factura"].set_value(kpis.get("pendientes_factura", 0))
        self._kpi_cards["cert_bs"].set_value(
            kpis.get("certificados_bs_pendientes", kpis.get("cert_bs_pendientes", 0))
        )
        self._kpi_cards["confirmacion"].set_value(kpis.get("sin_confirmar_os", 0))
        self._kpi_cards["escaneo"].set_value(kpis.get("faltan_escaneo", 0))

    def _apply_local_filters(self, *, preserve_page: bool = False) -> None:
        q = self._inp_search.text().strip()
        solo_pend = self._chk_solo_pend.isChecked()
        tec = str(self._combo_tecnico.currentData() or "")
        base_filas = filtrar_filas_control_recepcion(
            self._all_filas,
            q=q,
            solo_pendientes=solo_pend,
            tecnico=tec,
            kpi_filter=self._active_kpi,
        )
        c_por_desc = 0
        c_desc = 0
        c_sin_pdf = 0
        out_dl: list[dict[str, Any]] = []
        for f in base_filas:
            est = clasificar_estado_descarga_grupo(f)
            if est == "NO_DESCARGADA":
                c_por_desc += 1
            elif est in ("DESCARGADA", "PARCIAL"):
                c_desc += 1
            else:
                c_sin_pdf += 1

            if self._dl_filter == "por_descargar" and est != "NO_DESCARGADA":
                continue
            if self._dl_filter == "descargadas" and est not in ("DESCARGADA", "PARCIAL"):
                continue
            if self._dl_filter == "sin_pdf" and est != "SIN_PDF":
                continue
            out_dl.append(f)

        if hasattr(self, "_dl_filter_btns"):
            labels_cnt = {
                "todas": f"Todas ({len(base_filas)})",
                "por_descargar": f"Por descargar ({c_por_desc})",
                "descargadas": f"✓ Descargadas ({c_desc})",
                "sin_pdf": f"Sin PDF ({c_sin_pdf})",
            }
            for dk, txt_lbl in labels_cnt.items():
                btn_dl = self._dl_filter_btns.get(dk)
                if btn_dl is not None:
                    btn_dl.setText(txt_lbl)

        self._filtered_filas = out_dl
        self._total_pages = max(1, math.ceil(len(self._filtered_filas) / self.PAGE_SIZE))
        if not preserve_page:
            if self._current_page > self._total_pages:
                self._current_page = self._total_pages
        elif self._current_page > self._total_pages:
            self._current_page = self._total_pages
        if self._current_page < 1:
            self._current_page = 1
        self._render_current_page()
        self._render_descargas_board()

    def set_filas_for_test(self, filas: list[dict[str, Any]]) -> None:
        """Permite inyectar filas en pruebas offscreen sin conexión a PostgreSQL."""
        self._all_filas = list(filas)
        tecs: list[str] = []
        seen_t: set[str] = set()
        for f in self._all_filas:
            rn = str(f.get("responsable") or "").strip()
            if rn and rn.lower() not in seen_t:
                seen_t.add(rn.lower())
                tecs.append(rn)
        for cmb in (self._combo_tecnico, getattr(self, "_desc_combo_tecnico", None)):
            if cmb is None:
                continue
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItem("Todos los responsables", "")
            for t in sorted(tecs):
                cmb.addItem(t, t)
            cmb.blockSignals(False)
        self._update_kpis(calcular_kpis_control_recepcion(self._all_filas))
        self._current_page = 1
        self._apply_local_filters()

    # ── Renderizado sin parpadeo (50 grupos/página agrupados por fecha) ───────
    def _render_current_page(self) -> None:
        start = (self._current_page - 1) * self.PAGE_SIZE
        end = start + self.PAGE_SIZE
        page_slice = self._filtered_filas[start:end]

        por_fecha: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        for f in page_slice:
            grp_f = (
                "PENDIENTE_FIRMA"
                if (bool(f.get("es_pendiente_firma_grupo")) or not str(f.get("fecha") or "").strip())
                else str(f.get("fecha"))
            )
            por_fecha.setdefault(grp_f, []).append(f)

        total_visual_rows = sum(1 + len(g) for g in por_fecha.values())

        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.clearSpans()
            self._table.setRowCount(total_visual_rows)

            r_idx = 0
            for fecha_iso, grupo in por_fecha.items():
                is_pend_hdr = (fecha_iso == "PENDIENTE_FIRMA")
                fecha_corta = (
                    "Pendientes de realización / firma"
                    if is_pend_hdr
                    else (grupo[0].get("fecha_corta") or formatear_fecha_corta_es(fecha_iso))
                )
                fecha_disp = "" if is_pend_hdr else fecha_iso
                os_dia = sum(int(x.get("cantidad_asignadas") or 0) for x in grupo)
                realizadas_dia = sum(int(x.get("no_os_realizadas") or 0) for x in grupo)
                hdr_txt = (
                    f"{fecha_corta}   —   {len(grupo)} registro(s) · {realizadas_dia} / {os_dia} OS realizadas"
                    if is_pend_hdr
                    else f"{fecha_corta} · {fecha_iso}   —   {len(grupo)} registro(s) · {realizadas_dia} / {os_dia} OS realizadas"
                )

                hdr_item = QTableWidgetItem(hdr_txt)
                hdr_item.setData(_ROLE_ROW_KIND, "date_header")
                hdr_item.setData(_ROLE_ROW_DATA, {
                    "fecha_corta": fecha_corta,
                    "fecha_iso": fecha_disp,
                    "es_pendiente_firma": is_pend_hdr,
                    "grupos": len(grupo),
                    "asignadas": os_dia,
                    "realizadas": realizadas_dia,
                })
                hdr_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self._table.setItem(r_idx, 0, hdr_item)
                self._table.setSpan(r_idx, 0, 1, len(_HEADERS))
                self._table.setRowHeight(r_idx, 36)
                r_idx += 1

                for f in grupo:
                    self._populate_data_row(r_idx, f)
                    r_idx += 1
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()

        total_f = len(self._filtered_filas)
        self._lbl_pag_info.setText(
            f"Mostrando {len(page_slice)} de {total_f} grupo(s) · Total en período: {len(self._all_filas)}"
        )
        self._lbl_page.setText(f"Página {self._current_page} de {self._total_pages}")
        self._btn_prev.setEnabled(self._current_page > 1)
        self._btn_next.setEnabled(self._current_page < self._total_pages)

    def _populate_data_row(self, r_idx: int, f: dict[str, Any]) -> None:
        factura_raw = str(f.get("factura") or "PENDIENTE").strip()
        fact_pend = factura_raw.upper() == "PENDIENTE"
        fact_na = factura_raw.upper() == "N/A"
        fact_disp = "Pendiente" if fact_pend else factura_raw
        fact_kind = "pendiente" if fact_pend else ("na" if fact_na else "ok")

        cert_raw = str(f.get("certificado_bs") or "N/A").strip()
        cert_pend = cert_raw.upper() == "PENDIENTE"
        cert_na = cert_raw.upper() == "N/A"
        cert_disp = "Pendiente" if cert_pend else cert_raw
        cert_kind = "pendiente" if cert_pend else ("na" if cert_na else "ok")

        conf_ok = bool(f.get("confirmacion_os"))
        conf_disp = "Sí" if conf_ok else ""
        conf_kind = "ok" if conf_ok else "neutral"

        esc_ok = bool(f.get("check_os_escaneada"))
        esc_lbl = str(f.get("check_os_escaneada_label") or "0/0")
        if "escaneadas_count" in f and f.get("escaneadas_count") is not None:
            esc_cnt = int(f.get("escaneadas_count") or 0)
        else:
            try:
                esc_cnt = int(esc_lbl.split("/", 1)[0]) if "/" in esc_lbl else (1 if esc_ok else 0)
            except Exception:
                esc_cnt = 1 if esc_ok else 0
        esc_disp = esc_lbl
        if esc_ok:
            esc_kind = "ok"
        elif esc_cnt > 0:
            esc_kind = "partial"
        else:
            esc_kind = "zero"

        cant_n = int(f.get("cantidad_asignadas") or 0)
        hechas_n = int(f.get("no_os_realizadas") or 0)
        if hechas_n >= cant_n and cant_n > 0:
            hechas_kind = "ok"
        elif hechas_n > 0:
            hechas_kind = "partial"
        else:
            hechas_kind = "zero"

        row_state = calcular_estado_semaforo_fila(f)

        folios_det, pdfs_disp = _normalize_folios_detalle(f)
        creado_lbl = str(f.get("creado_at") or f.get("fecha") or "").strip()
        firmado_lbl = str(f.get("firmado_at") or f.get("firmado_rango") or "Sin firmar").strip()
        ult_desc_lbl = str(f.get("ultimo_descargado_at") or "").strip()
        fechas_disp = f"{creado_lbl} | {firmado_lbl}"
        desc_disp = "Sin PDF" if pdfs_disp <= 0 else (f"Descargar otra vez {ult_desc_lbl}" if ult_desc_lbl else "Descargar")

        cells = [
            (_COL_EMPRESA, str(f.get("empresa") or ""), ""),
            (_COL_SERVICIO, str(f.get("tipo_servicio") or ""), ""),
            (_COL_CANT, str(cant_n), ""),
            (_COL_FOLIOS, str(f.get("folios_asignados") or ""), ""),
            (_COL_RESP, str(f.get("responsable") or ""), ""),
            (_COL_FACTURA, fact_disp, fact_kind),
            (_COL_CERT_BS, cert_disp, cert_kind),
            (_COL_CONF_OS, conf_disp, conf_kind),
            (_COL_ESCANEADA, esc_disp, esc_kind),
            (_COL_REALIZADAS, str(hechas_n), hechas_kind),
            (_COL_EN_BLANCO, str(int(f.get("no_os_en_blanco") or 0)), ""),
            (_COL_FECHAS, fechas_disp, str(f.get("nivel_fecha") or "")),
            (_COL_DESCARGA, desc_disp, "ok" if ult_desc_lbl else ("pendiente" if pdfs_disp > 0 else "na")),
        ]

        for col_i, txt, st_kind in cells:
            it = QTableWidgetItem(txt)
            it.setData(_ROLE_ROW_KIND, "data")
            it.setData(_ROLE_ROW_DATA, f)
            it.setData(_ROLE_ROW_STATE, row_state)
            if st_kind:
                it.setData(_ROLE_STATUS_KIND, st_kind)
            if col_i == _COL_FACTURA:
                it.setToolTip("Clic para capturar número de factura o cambiar estatus" + (f"\nNotas: {f.get('notas_recepcion')}" if f.get("notas_recepcion") else ""))
            elif col_i == _COL_FOLIOS:
                if f.get("es_lote_mixto"):
                    it.setToolTip(
                        f"Lote Mixto: {f.get('desglose_tipos') or ''}\n"
                        f"Folios: {', '.join(str(x) for x in (f.get('folios_lista') or []))}"
                    )
            elif col_i == _COL_CERT_BS:
                it.setToolTip("Clic para capturar folio o marcar Entregado / N/A")
            elif col_i == _COL_CONF_OS:
                if conf_ok and f.get("confirmacion_os_por"):
                    it.setToolTip(f"Confirmada por {f.get('confirmacion_os_por')} ({f.get('confirmacion_os_fecha')})\nClic para desmarcar")
                else:
                    it.setToolTip("Clic para confirmar recepción de OS en 1 toque")
            elif col_i == _COL_ESCANEADA:
                it.setToolTip("Clic para adjuntar escaneo o alternar validación manual")
            elif col_i == _COL_EN_BLANCO:
                n_bl = int(f.get("no_os_en_blanco") or 0)
                det_nu = f.get("detalle_no_utilizadas") or []
                if det_nu:
                    lineas_tt = [
                        f"{d.get('folio', '')}: {d.get('motivo', '')}"
                        for d in det_nu
                        if isinstance(d, dict) and d.get("folio")
                    ]
                    tt_bl = "\n".join(lineas_tt)
                    if n_bl > 0:
                        tt_bl += "\n(Clic para ver detalle completo)"
                else:
                    tt_bl = str(f.get("en_blanco_desglose") or "")
                    if n_bl > 0:
                        tt_bl += "\n(Clic para ver detalle)"
                it.setToolTip(tt_bl)
            elif col_i == _COL_FOLIOS:
                it.setToolTip(", ".join(f.get("folios_lista") or []))
            elif col_i == _COL_FECHAS:
                c_por = str(f.get("creado_por") or "").strip()
                delta_l = str(f.get("etiqueta_delta") or "").strip()
                tt_lines = [f"Creación formato: {creado_lbl or '—'}" + (f" (por {c_por})" if c_por else "")]
                tt_lines.append(f"Realizado / Firmado: {firmado_lbl}")
                if delta_l:
                    tt_lines.append(f"Tiempo: {delta_l}")
                it.setToolTip("\n".join(tt_lines))
            elif col_i == _COL_DESCARGA:
                if pdfs_disp <= 0:
                    it.setToolTip("Aún no hay PDF disponible para este folio/lote")
                elif ult_desc_lbl:
                    u_por = str(f.get("ultimo_descargado_por") or "").strip() or "Usuario"
                    tot_d = int(f.get("total_descargas") or 1)
                    it.setToolTip(
                        f"Última descarga: {ult_desc_lbl} por {u_por}\n"
                        f"Total de descargas registradas: {tot_d}\n"
                        "Clic para descargar otra vez"
                    )
                else:
                    it.setToolTip(f"{pdfs_disp}/{len(folios_det) or 1} PDF(s) listo(s) · Clic para descargar")
            self._table.setItem(r_idx, col_i, it)

        self._table.setRowHeight(r_idx, 56)

    # ── Edición en línea (Factura, Certificado B&S, Confirmación, Escaneo) ────
    def _current_user_name(self) -> str:
        try:
            from auth.session_context import session
            if session and session.is_authenticated:
                return session.nombre_completo or session.username or "Recepción"
        except Exception:
            pass
        return "Recepción"

    def _current_user_role(self) -> str:
        try:
            from auth.session_context import session
            if session and session.is_authenticated:
                return str(getattr(session, "role", "") or getattr(session, "rol", "") or "RECEPCION").upper()
        except Exception:
            pass
        return "RECEPCION"

    def _find_canonical_fila(self, gkey: str, folio: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Localiza el dict original en `_all_filas` / `_filtered_filas` (evita copias QVariantMap)."""
        gk_up = str(gkey or "").strip().upper()
        fol_up = str(folio or "").strip().upper()
        for src_list in (self._all_filas, self._filtered_filas):
            for row_dict in src_list:
                if not isinstance(row_dict, dict):
                    continue
                if gk_up and str(row_dict.get("grupo_key") or "").strip().upper() == gk_up:
                    return row_dict
                if fol_up:
                    fl_list = [str(x).strip().upper() for x in (row_dict.get("folios_lista") or [])]
                    if fol_up in fl_list:
                        return row_dict
        return None

    def _on_cell_clicked(self, row: int, col: int) -> None:
        item = self._table.item(row, col)
        if not item or item.data(_ROLE_ROW_KIND) != "data":
            return
        fila_raw = item.data(_ROLE_ROW_DATA)
        if not isinstance(fila_raw, dict):
            return
        gkey = str(fila_raw.get("grupo_key") or "").strip()
        if not gkey:
            return
        fila = self._find_canonical_fila(
            gkey,
            str((fila_raw.get("folios_lista") or [""])[0] or ""),
        ) or fila_raw

        if col == _COL_FACTURA:
            dlg = _EditarCampoRecepcionDialog(
                titulo=f"Factura — {fila.get('folios_asignados')}",
                subtitulo=f"Cliente: {fila.get('empresa')} · Responsable: {fila.get('responsable')}",
                valor_actual=str(fila.get("factura") or "PENDIENTE"),
                placeholder="Ej: F-12345 o Facturada",
                opciones_rapidas=[
                    ("Facturada", "FACTURADA"),
                    ("Pendiente", "PENDIENTE"),
                    ("N/A", "N/A"),
                ],
                notas_actuales=str(fila.get("notas_recepcion") or ""),
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                nuevo = dlg.get_value() or "PENDIENTE"
                notas = dlg.get_notas()
                self._apply_optimistic_and_save(
                    fila,
                    {"factura_estatus": nuevo, "notas_recepcion": notas},
                )

        elif col == _COL_CERT_BS:
            dlg = _EditarCampoRecepcionDialog(
                titulo=f"Certificado de B&S / Folio CCA — {fila.get('folios_asignados')}",
                subtitulo=f"Servicio: {fila.get('tipo_servicio')} · Cliente: {fila.get('empresa')}",
                valor_actual=str(fila.get("certificado_bs") or "N/A"),
                placeholder="Ej: CCA.26.01960 o Entregado",
                opciones_rapidas=[
                    ("Entregado", "ENTREGADO"),
                    ("Pendiente", "PENDIENTE"),
                    ("N/A", "N/A"),
                ],
                notas_actuales=str(fila.get("notas_recepcion") or ""),
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                nuevo = dlg.get_value() or ("PENDIENTE" if fila.get("certificado_bs_aplica") else "N/A")
                notas = dlg.get_notas()
                self._apply_optimistic_and_save(
                    fila,
                    {"certificado_bs": nuevo, "notas_recepcion": notas},
                )

        elif col == _COL_CONF_OS:
            nuevo_conf = not bool(fila.get("confirmacion_os"))
            self._apply_optimistic_and_save(fila, {"confirmacion_os": nuevo_conf})

        elif col == _COL_ESCANEADA:
            folios = fila.get("folios_lista") or []
            folio_ref = str(folios[0]) if folios else gkey
            es_fisico = "fisic" in str(fila.get("modalidad") or "").lower()
            if not bool(fila.get("check_os_escaneada")) and es_fisico:
                resp = QMessageBox.question(
                    self,
                    "OS Física sin Escaneo",
                    f"El grupo {fila.get('folios_asignados')} aún no tiene escaneo completo ({fila.get('check_os_escaneada_label')}).\n\n"
                    "¿Deseas ir a 'Adjuntar Escaneo' ahora?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if resp == QMessageBox.StandardButton.Yes:
                    self.goto_escaneos.emit(folio_ref)
                    return
            # Toggle override manual si el usuario lo desea
            nuevo_chk = not bool(fila.get("check_os_escaneada"))
            self._apply_optimistic_and_save(fila, {"check_escaneada_manual": nuevo_chk})

        elif col == _COL_EN_BLANCO:
            if int(fila.get("no_os_en_blanco") or 0) > 0:
                _DetalleEnBlancoDialog(fila, parent=self).exec()

        elif col == _COL_DESCARGA:
            has_trace = (
                bool(str(fila.get("ultimo_descargado_at") or "").strip())
                or int(fila.get("total_descargas") or 0) > 0
            )
            vp_pos = self._table.viewport().mapFromGlobal(QCursor.pos())
            cell_rect = self._table.visualItemRect(item)
            if (
                has_trace
                and cell_rect.contains(vp_pos)
                and vp_pos.y() >= cell_rect.top() + 31
                and vp_pos.x() >= cell_rect.center().x() - 6
            ):
                self.abrir_historial_para_fila(fila)
                return
            self._on_download_cell_clicked(fila)

    def _on_download_cell_clicked(self, fila: dict[str, Any]) -> None:
        folios_det, pdfs_disp = _normalize_folios_detalle(fila)
        if pdfs_disp <= 0:
            return
        if len(folios_det) > 1 or bool(fila.get("es_lote")):
            dlg = DescargarLoteDialog(
                fila,
                pool=self._pool,
                updated_by=self._current_user_name(),
                user_role=self._current_user_role(),
                on_trace_updated=self._on_descarga_trace_updated,
                parent=self,
            )
            dlg.exec()
            return

        folio_unico = (
            str(folios_det[0].get("folio") or "")
            if folios_det
            else str((fila.get("folios_lista") or [fila.get("grupo_key") or ""])[0])
        ).strip()
        if not folio_unico:
            return
        self._descargar_folio_individual(fila, folio_unico)

    def _descargar_folio_individual(self, fila: dict[str, Any], folio: str) -> None:
        from services.file_naming import construir_nombre_archivo_pdf

        folios_det, _ = _normalize_folios_detalle(fila)
        det_item = next(
            (d for d in folios_det if str(d.get("folio") or "").strip().upper() == folio.strip().upper()),
            {},
        )
        sugerido = str(det_item.get("nombre_archivo_sugerido") or "").strip()
        if not sugerido:
            sugerido = construir_nombre_archivo_pdf(
                {
                    "folio_os": folio,
                    "empresa": fila.get("empresa") or "",
                    "id_instrumento": det_item.get("id_instrumento") or "",
                    "tipo_servicio": det_item.get("tipo_servicio") or fila.get("tipo_servicio") or "",
                    "numero_cca": det_item.get("cca_anotado") or "",
                },
                {"certificado_bs": fila.get("certificado_bs") or ""},
                es_lote=bool(fila.get("es_lote")),
            )
        default_path = str(_get_last_download_dir() / sugerido)
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Guardar PDF — {folio}",
            default_path,
            "Documento PDF (*.pdf)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".pdf"):
            dest_path += ".pdf"
        _set_last_download_dir(dest_path)

        self._lbl_status.setText(f"Descargando PDF ({folio})...")
        task = _DownloadPdfTask(
            folio,
            grupo_key=str(fila.get("grupo_key") or "").strip() or None,
            updated_by=self._current_user_name(),
            user_role=self._current_user_role(),
        )
        task.signals.finished.connect(
            lambda res, f_row=fila, p=dest_path, fl=folio: self._on_single_pdf_ok(f_row, res, p, fl)
        )
        task.signals.error.connect(self._on_download_err)
        self._pool.start(task)

    def _on_single_pdf_ok(self, fila: dict[str, Any], res: dict[str, Any], dest_path: str, folio: str) -> None:
        raw = bytes(res.get("bytes") or b"")
        Path(dest_path).write_bytes(raw)
        meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}
        ts_now = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        saved_name = Path(dest_path).name
        self._on_descarga_trace_updated(fila, ts_now, folio, saved_name)

    def _on_download_err(self, err: str) -> None:
        raw_err = str(err or "Error desconocido").strip()
        self._lbl_status.setText("Error al descargar PDF")
        self._lbl_status.setToolTip(raw_err)
        QMessageBox.warning(self, "Error de descarga", f"No se pudo descargar el documento:\n{raw_err}")

    def invalidate_swr_cache(self) -> None:
        """Limpia la caché SWR en memoria para forzar recarga limpia desde Render."""
        self._swr_cache.clear()
        self._last_cache_key = None
        self._hist_swr_cache.clear()

    def _aplicar_marca_descarga_en_fila(
        self,
        target: dict[str, Any],
        *,
        ts_now: str,
        usr: str,
        folios_match: Optional[set[str]] = None,
    ) -> list[str]:
        """Actualiza un dict de fila (y sus folios_detalle coincidentes) tras una descarga."""
        target["ultimo_descargado_at"] = ts_now
        target["ultimo_descargado_por"] = usr
        target["total_descargas"] = int(target.get("total_descargas") or 0) + 1
        target["fue_descargado"] = True
        updated_folios: list[str] = []
        if isinstance(target.get("folios_detalle"), list):
            for det in target["folios_detalle"]:
                if not isinstance(det, dict):
                    continue
                f_det = str(det.get("folio") or "").strip().upper()
                if not f_det:
                    continue
                if folios_match is None or f_det in folios_match:
                    det["ultimo_descargado_at"] = ts_now
                    det["ultimo_descargado_por"] = usr
                    det["total_descargas"] = int(det.get("total_descargas") or 0) + 1
                    det["fue_descargado"] = True
                    updated_folios.append(str(det.get("folio") or "").strip())
        if not updated_folios:
            updated_folios = [str(f).strip() for f in (target.get("folios_lista") or []) if str(f).strip()]
        return updated_folios

    def notificar_descarga_externa(self, info: dict[str, Any]) -> None:
        """Sincroniza filas en memoria e invalida SWR cuando Dashboard/Buscar descarga un PDF/ZIP."""
        if not isinstance(info, dict):
            return
        folios_up = {str(f or "").strip().upper() for f in (info.get("folios") or []) if str(f or "").strip()}
        if not folios_up:
            return
        ts_now = str(info.get("ultimo_descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        usr = str(info.get("ultimo_descargado_por") or self._current_user_name()).strip()
        seen_objs: set[int] = set()
        touched = False
        for row_dict in (self._all_filas + self._filtered_filas):
            if not isinstance(row_dict, dict) or id(row_dict) in seen_objs:
                continue
            fls = {str(x).strip().upper() for x in (row_dict.get("folios_lista") or []) if str(x).strip()}
            gkey = str(row_dict.get("grupo_key") or "").strip().upper()
            if (fls & folios_up) or (gkey in folios_up):
                seen_objs.add(id(row_dict))
                self._aplicar_marca_descarga_en_fila(row_dict, ts_now=ts_now, usr=usr, folios_match=folios_up)
                touched = True
        self._swr_cache.clear()
        self._last_cache_key = None
        self._hist_swr_cache.clear()
        if touched:
            self._apply_local_filters(preserve_page=True)

    def notificar_factura_externa(self, info: dict[str, Any]) -> None:
        """Sincroniza actualizaciones de factura realizadas desde Dashboard Vendedores."""
        if not isinstance(info, dict):
            return
        folios_up = {str(f or "").strip().upper() for f in (info.get("folios") or []) if str(f or "").strip()}
        gkey_target = str(info.get("grupo_key") or "").strip().upper()
        if not folios_up and not gkey_target:
            return
        fac_raw = str(info.get("factura") or "").strip()
        if not fac_raw or fac_raw.upper() == "PENDIENTE":
            fac_val = "PENDIENTE"
            fac_pend = True
        else:
            fac_val = fac_raw
            fac_pend = False

        seen_objs: set[int] = set()
        touched = False
        for row_dict in (self._all_filas + self._filtered_filas):
            if not isinstance(row_dict, dict) or id(row_dict) in seen_objs:
                continue
            fls = {str(x).strip().upper() for x in (row_dict.get("folios_lista") or []) if str(x).strip()}
            dets = {
                str(d.get("folio") or "").strip().upper()
                for d in (row_dict.get("folios_detalle") or [])
                if isinstance(d, dict) and str(d.get("folio") or "").strip()
            }
            gkey_row = str(row_dict.get("grupo_key") or "").strip().upper()
            if (fls & folios_up) or (dets & folios_up) or (gkey_target and gkey_row == gkey_target):
                seen_objs.add(id(row_dict))
                row_dict["factura"] = fac_val
                row_dict["factura_pendiente"] = fac_pend
                touched = True

        self._swr_cache.clear()
        self._last_cache_key = None
        self._fact_swr_cache.clear()
        kpis_act = calcular_kpis_control_recepcion(self._all_filas)
        self._update_kpis(kpis_act)
        if touched:
            self._apply_local_filters(preserve_page=True)
        if getattr(self, "_active_view", "") == "facturas":
            self.refresh_facturas(page=self._fact_page, force_network=True)

    def _on_descarga_trace_updated(
        self,
        fila: dict[str, Any],
        ts_now: str,
        folio_single: Optional[str],
        saved_filename: Optional[str] = None,
        folios_lote: Optional[list[str]] = None,
    ) -> None:
        usr = self._current_user_name()
        gkey = str((fila or {}).get("grupo_key") or "").strip()
        canon = self._find_canonical_fila(gkey, folio_single)
        folios_match: Optional[set[str]] = None
        if folios_lote:
            folios_match = {str(f).strip().upper() for f in folios_lote if str(f).strip()}
        elif folio_single:
            folios_match = {str(folio_single).strip().upper()}

        updated_folios: list[str] = []
        seen_ids: set[int] = set()
        for cand in (canon, fila):
            if isinstance(cand, dict) and id(cand) not in seen_ids:
                seen_ids.add(id(cand))
                updated_folios = self._aplicar_marca_descarga_en_fila(
                    cand, ts_now=ts_now, usr=usr, folios_match=folios_match
                )
        for cand_f in self._filtered_filas:
            if isinstance(cand_f, dict) and id(cand_f) not in seen_ids:
                if gkey and str(cand_f.get("grupo_key") or "").strip().upper() == gkey.upper():
                    seen_ids.add(id(cand_f))
                    self._aplicar_marca_descarga_en_fila(
                        cand_f, ts_now=ts_now, usr=usr, folios_match=folios_match
                    )

        # Invalidar caché SWR para que futuros refrescos consulten Render fresco sin cache obsoleto
        self._swr_cache.clear()
        self._last_cache_key = None
        self._hist_swr_cache.clear()
        if saved_filename:
            self._lbl_status.setText(f"✓ Guardado {saved_filename}")
        self._apply_local_filters(preserve_page=True)
        self._table.viewport().update()
        if self._active_view == "historial":
            self.refresh_historial(force_network=True)
        try:
            self.descarga_registrada.emit({
                "folios": list(folios_match) if folios_match else updated_folios,
                "ultimo_descargado_at": ts_now,
                "ultimo_descargado_por": usr,
            })
        except Exception:
            pass

    def _apply_optimistic_and_save(self, fila: dict[str, Any], updates: dict[str, Any]) -> None:
        gkey = str(fila.get("grupo_key") or "").strip()
        user_name = self._current_user_name()
        cert_changed = "certificado_bs" in updates
        factura_changed = "factura_estatus" in updates

        # Actualización optimista inmediata en memoria (respuesta instantánea en UI)
        if factura_changed:
            val = str(updates["factura_estatus"]).strip() or "PENDIENTE"
            fila["factura"] = val
            fila["factura_pendiente"] = val.upper() == "PENDIENTE"
            self._fact_swr_cache.clear()
        if cert_changed:
            val = str(updates["certificado_bs"]).strip() or ("PENDIENTE" if fila.get("certificado_bs_aplica") else "N/A")
            fila["certificado_bs"] = val
            fila["certificado_bs_pendiente"] = val.upper() == "PENDIENTE"
            _recompute_fila_filenames(fila)
            self._swr_cache.clear()
        if "confirmacion_os" in updates:
            fila["confirmacion_os"] = bool(updates["confirmacion_os"])
            fila["confirmacion_os_por"] = user_name if fila["confirmacion_os"] else ""
        if "check_escaneada_manual" in updates:
            fila["check_escaneada_manual"] = updates["check_escaneada_manual"]
            fila["check_os_escaneada"] = bool(updates["check_escaneada_manual"])
        if "notas_recepcion" in updates:
            fila["notas_recepcion"] = str(updates["notas_recepcion"] or "")

        kpis_act = calcular_kpis_control_recepcion(self._all_filas)
        if not (cert_changed or factura_changed) and self._last_cache_key in self._swr_cache and isinstance(self._swr_cache[self._last_cache_key], dict):
            self._swr_cache[self._last_cache_key]["filas"] = list(self._all_filas)
            self._swr_cache[self._last_cache_key]["items"] = list(self._all_filas)
            self._swr_cache[self._last_cache_key]["kpis"] = dict(kpis_act)
        self._update_kpis(kpis_act)
        self._render_current_page()
        self._lbl_status.setText(f"Guardando {gkey}...")

        task = _PatchControlTask(gkey, updates, user_name)

        def _on_patch_done(
            _res,
            k=gkey,
            inv_swr=(cert_changed or factura_changed),
            f_chg=factura_changed,
            fls=list(fila.get("folios_lista") or []),
            fac_now=str(fila.get("factura") or "PENDIENTE"),
            fac_pend=bool(fila.get("factura_pendiente")),
        ):
            if inv_swr:
                self._swr_cache.clear()
                self._fact_swr_cache.clear()
            self._lbl_status.setText(f"Guardado ({k})")
            if f_chg:
                try:
                    self.factura_actualizada.emit({
                        "grupo_key": k,
                        "folios": fls,
                        "factura": fac_now,
                        "facturada": not fac_pend and fac_now.upper() != "PENDIENTE",
                    })
                except Exception:
                    pass
                if self._active_view == "facturas":
                    self.refresh_facturas(page=self._fact_page, force_network=True)

        task.signals.finished.connect(_on_patch_done)
        task.signals.error.connect(self._on_patch_err)
        self._pool.start(task)

    def _on_patch_err(self, err: str) -> None:
        raw_err = str(err or "Error desconocido").strip()
        m_http = re.search(r"HTTP\s+(\d{3})", raw_err, flags=re.IGNORECASE)
        resumen = f"HTTP {m_http.group(1)}" if m_http else raw_err.splitlines()[0][:60]
        self._lbl_status.setText(f"Error al guardar ({resumen})")
        self._lbl_status.setToolTip(raw_err)
        logger.error("ControlRecepcionTab patch error: %s", raw_err)
        QMessageBox.warning(self, "Error de guardado", f"No se pudo guardar el cambio en el servidor:\n{raw_err}")

    # ── Paginación ────────────────────────────────────────────────────────────
    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self._render_current_page()

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self._render_current_page()

    # ── Exportación Excel (.xlsx) ─────────────────────────────────────────────
    def _on_export_excel(self) -> None:
        if self._active_view == "historial":
            self._on_export_historial()
            return
        if self._active_view == "facturas":
            self._on_export_facturas()
            return
        filas_exp = self._filtered_filas or self._all_filas
        if not filas_exp:
            QMessageBox.information(self, "Sin registros", "No hay filas visibles para exportar a Excel.")
            return

        default_name = str(Path.home() / "Desktop" / f"Control_Recepcion_PESA_{date.today().isoformat()}.xlsx")
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Control de Recepción a Excel",
            default_name,
            "Libro de Excel (*.xlsx)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".xlsx"):
            dest_path += ".xlsx"

        self._last_export_count = len(filas_exp)
        self._last_export_resumen = f"{len(filas_exp)} grupo(s) ({self._preset_fecha})"
        self._btn_export.setEnabled(False)
        self._lbl_status.setText("Generando Excel (.xlsx)...")
        task = _ExportExcelTask(list(filas_exp), dest_path)
        task.signals.finished.connect(self._on_export_ok)
        task.signals.error.connect(self._on_export_err)
        self._pool.start(task)

    def _on_export_ok(self, out_path: str) -> None:
        self._btn_export.setEnabled(True)
        self._lbl_status.setText("Excel exportado")
        self._hist_swr_cache.clear()
        reg_task = _RegisterExcelExportTask(
            nombre_archivo=Path(out_path).name,
            folios_resumen=getattr(self, "_last_export_resumen", "Exportación Excel"),
            cantidad_archivos=max(1, int(getattr(self, "_last_export_count", 1))),
            updated_by=self._current_user_name(),
            user_role=self._current_user_role(),
        )
        self._pool.start(reg_task)
        QMessageBox.information(
            self,
            "Excel Exportado",
            f"Archivo de Control de Recepción guardado correctamente en:\n\n{out_path}",
        )

    def _on_export_err(self, err: str) -> None:
        self._btn_export.setEnabled(True)
        self._lbl_status.setText("Error exportando Excel")
        QMessageBox.critical(self, "Error al exportar", f"No se pudo generar el archivo .xlsx:\n{err}")

    # ── Sub-vista Historial de Descargas (Auditoría PDF / ZIP / Excel) ────────
    def _on_header_refresh_clicked(self) -> None:
        if self._active_view == "historial":
            self.refresh_historial(force_network=True)
        elif self._active_view == "facturas":
            self.refresh_facturas(force_network=True)
        else:
            self.refresh()

    def _switch_view(self, view: str, *, auto_refresh: bool = True) -> None:
        if view == "historial":
            target, idx = "historial", 1
        elif view == "facturas":
            target, idx = "facturas", 2
        elif view == "descargas":
            target, idx = "descargas", 3
        else:
            target, idx = "seguimiento", 0
        self._active_view = target
        self._btn_view_seg.setChecked(target == "seguimiento")
        if hasattr(self, "_btn_view_desc"):
            self._btn_view_desc.setChecked(target == "descargas")
        self._btn_view_hist.setChecked(target == "historial")
        if hasattr(self, "_btn_view_fact"):
            self._btn_view_fact.setChecked(target == "facturas")
        self._stacked.setCurrentIndex(idx)
        self.apply_theme()
        self._distribute_column_widths()
        if target == "historial" and auto_refresh:
            self.refresh_historial()
        elif target == "facturas" and auto_refresh:
            self.refresh_facturas()
        elif target == "descargas":
            self._render_descargas_board()
            self._sync_desc_responsive_layout()

    def abrir_historial_para_fila(self, fila: dict[str, Any]) -> None:
        folios_list = [str(f).strip() for f in (fila.get("folios_lista") or []) if str(f).strip()]
        folio_target = folios_list[0] if folios_list else str(fila.get("grupo_key") or "").strip()
        if not folio_target:
            return
        self._hist_folio_filter = folio_target
        self._hist_periodo = "todo"
        for k, b in self._hist_preset_btns.items():
            b.setChecked(k == "todo")
        self._lbl_hist_chip.setText(f"Filtrado por folio/grupo: {folio_target}")
        self._hist_chip_bar.setVisible(True)
        self._switch_view("historial", auto_refresh=False)
        self.refresh_historial(page=1, force_network=True)

    def _on_clear_hist_folio_filter(self) -> None:
        self._hist_folio_filter = ""
        self._hist_chip_bar.setVisible(False)
        self.refresh_historial(page=1)

    def _on_hist_periodo_clicked(self, key: str) -> None:
        self._hist_periodo = key
        for k, b in self._hist_preset_btns.items():
            b.setChecked(k == key)
        self.apply_theme()
        self.refresh_historial(page=1)

    def _on_hist_filter_changed(self) -> None:
        self.refresh_historial(page=1)

    def _on_hist_prev_page(self) -> None:
        if self._hist_page > 1:
            self._hist_page -= 1
            self.refresh_historial(page=self._hist_page)

    def _on_hist_next_page(self) -> None:
        if self._hist_page < self._hist_total_pages:
            self._hist_page += 1
            self.refresh_historial(page=self._hist_page)

    def refresh_historial(self, *, page: Optional[int] = None, force_network: bool = False) -> None:
        if not hasattr(self, "_hist_table"):
            return
        page_n = max(1, int(page if page is not None else self._hist_page))
        self._hist_page = page_n
        usuario = str(self._cmb_hist_usuario.currentData() or "").strip()
        tipo = str(self._cmb_hist_tipo.currentData() or "todos").strip()
        folio = str(self._hist_folio_filter or "").strip()
        q = self._inp_hist_search.text().strip()
        cache_key = (self._hist_periodo, usuario, tipo, folio, q, page_n)

        cached = self._hist_swr_cache.get(cache_key)
        if isinstance(cached, dict) and not force_network:
            self._apply_hist_payload(cached, status_prefix="Historial en caché")

        self._hist_fetch_seq += 1
        seq = self._hist_fetch_seq
        self._hist_loading = True
        self._lbl_status.setText("Cargando historial de descargas...")
        task = _FetchHistorialDescargasTask(
            periodo=self._hist_periodo,
            usuario=usuario,
            tipo=tipo,
            folio=folio,
            q=q,
            page=page_n,
            limit=self.PAGE_SIZE,
        )
        task.signals.finished.connect(
            lambda data, s=seq, ck=cache_key: self._on_hist_fetch_ok(data, seq=s, cache_key=ck)
        )
        task.signals.error.connect(lambda err, s=seq: self._on_hist_fetch_err(err, seq=s))
        self._pool.start(task)

    def _on_hist_fetch_ok(
        self,
        data: dict[str, Any],
        *,
        seq: int,
        cache_key: tuple[str, str, str, str, str, int],
    ) -> None:
        if seq != self._hist_fetch_seq:
            return
        self._hist_loading = False
        if isinstance(data, dict):
            self._hist_swr_cache[cache_key] = data
            self._apply_hist_payload(data)

    def _on_hist_fetch_err(self, err: str, *, seq: int) -> None:
        if seq != self._hist_fetch_seq:
            return
        self._hist_loading = False
        raw = str(err or "Error desconocido").strip()
        m_http = re.search(r"HTTP\s+(\d{3})", raw, flags=re.IGNORECASE)
        short = f"HTTP {m_http.group(1)}" if m_http else raw.splitlines()[0][:55]
        self._lbl_status.setText(f"Error historial ({short})")
        self._lbl_status.setToolTip(raw)

    def set_historial_for_test(self, payload: dict[str, Any]) -> None:
        """Permite inyectar un payload del historial en pruebas automatizadas PyQt6 Offscreen."""
        self._apply_hist_payload(payload, status_prefix="Historial (test)")

    def _apply_hist_payload(self, data: dict[str, Any], *, status_prefix: Optional[str] = None) -> None:
        items = list(data.get("items") or [])
        res = dict(data.get("resumen") or {})
        usuarios_raw = list(data.get("usuarios") or [])
        self._hist_items = items
        self._hist_resumen = res
        self._hist_total = int(data.get("total") or len(items))
        self._hist_page = max(1, int(data.get("page") or 1))
        self._hist_total_pages = max(1, int(data.get("total_pages") or 1))

        # 4 tarjetas de resumen
        tot_ev = int(res.get("total_eventos") or 0)
        hoy_ev = int(res.get("eventos_hoy") or 0)
        tot_pdf = int(res.get("total_pdfs") or 0)
        tot_zip = int(res.get("total_zips") or 0)
        tot_xls = int(res.get("total_excels") or 0)
        ult_usr = str(res.get("ultimo_usuario") or "").strip() or "—"
        ult_ts = str(res.get("ultima_fecha_hora") or "").strip()

        self._hist_cards["eventos"].set_data(f"{tot_ev:,}", f"{hoy_ev} hoy")
        self._hist_cards["pdfs"].set_data(f"{tot_pdf:,}", "Descargas 1 en 1")
        self._hist_cards["zips"].set_data(f"{tot_zip:,}", "Paquetes comprimidos")
        ult_sub = f"{ult_ts} · {tot_xls} Excel" if ult_ts else f"{tot_xls} Excel registrados"
        self._hist_cards["ultima"].set_data(ult_usr, ult_sub)

        # Repoblar combo de usuarios preservando selección actual
        prev_usr = str(self._cmb_hist_usuario.currentData() or "").strip()
        u_set: dict[str, str] = {}
        for u in usuarios_raw:
            us = str(u or "").strip()
            if us:
                u_set.setdefault(us.lower(), us)
        for ev in items:
            if isinstance(ev, dict):
                us = str(ev.get("descargado_por") or "").strip()
                if us:
                    u_set.setdefault(us.lower(), us)
        usuarios_sorted = sorted(u_set.values(), key=lambda s: s.lower())
        self._hist_usuarios = usuarios_sorted

        self._cmb_hist_usuario.blockSignals(True)
        try:
            self._cmb_hist_usuario.clear()
            self._cmb_hist_usuario.addItem("Todos los usuarios", "")
            for u_name in usuarios_sorted:
                self._cmb_hist_usuario.addItem(u_name, u_name)
            idx = self._cmb_hist_usuario.findData(prev_usr)
            self._cmb_hist_usuario.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._cmb_hist_usuario.blockSignals(False)

        self._lbl_status.setText(f"{status_prefix or 'Historial actualizado'} · {self._hist_total} evento(s)")
        self._render_hist_table()

    def _render_hist_table(self) -> None:
        items = list(self._hist_items or [])
        self._hist_table.setUpdatesEnabled(False)
        try:
            self._hist_table.setRowCount(len(items))
            for r_idx, ev in enumerate(items):
                self._hist_table.setRowHeight(r_idx, _HIST_ROW_H)
                tip = (
                    f"Fecha/Hora: {ev.get('descargado_at_str') or ev.get('fecha_iso') or '—'}\n"
                    f"Quién: {ev.get('descargado_por') or '—'} ({ev.get('descargado_por_rol') or '—'})\n"
                    f"Tipo: {ev.get('tipo_descarga') or 'PDF'}\n"
                    f"Folio(s): {ev.get('folios_resumen') or ev.get('grupo_key') or '—'}\n"
                    f"Empresa: {ev.get('empresa') or '—'}\n"
                    f"Servicio: {ev.get('servicio') or '—'}\n"
                    f"Archivo: {ev.get('nombre_archivo') or '—'}"
                )
                for col_i in range(len(_HIST_HEADERS)):
                    it = QTableWidgetItem("")
                    it.setData(Qt.ItemDataRole.UserRole, ev)
                    it.setToolTip(tip)
                    self._hist_table.setItem(r_idx, col_i, it)
        finally:
            self._hist_table.setUpdatesEnabled(True)

        self._lbl_hist_empty.setVisible(len(items) == 0)
        self._lbl_hist_pag_info.setText(f"Mostrando {len(items)} de {self._hist_total} evento(s)")
        self._lbl_hist_page.setText(f"Página {self._hist_page} de {self._hist_total_pages}")
        self._btn_hist_prev.setEnabled(self._hist_page > 1)
        self._btn_hist_next.setEnabled(self._hist_page < self._hist_total_pages)
        self._distribute_column_widths()
        self._hist_table.viewport().update()

    def _on_export_historial(self) -> None:
        items_exp = list(self._hist_items or [])
        if not items_exp:
            QMessageBox.information(
                self,
                "Sin registros",
                "No hay eventos visibles en el Historial de Descargas para exportar.",
            )
            return

        default_name = str(Path.home() / "Desktop" / f"Bitacora_Descargas_PESA_{date.today().isoformat()}.xlsx")
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Bitácora de Descargas a Excel",
            default_name,
            "Libro de Excel (*.xlsx)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".xlsx"):
            dest_path += ".xlsx"

        self._btn_hist_export.setEnabled(False)
        self._lbl_status.setText("Generando Bitácora (.xlsx)...")
        task = _ExportHistorialExcelTask(items_exp, dest_path)
        task.signals.finished.connect(self._on_export_hist_ok)
        task.signals.error.connect(self._on_export_hist_err)
        self._pool.start(task)

    def _on_export_hist_ok(self, out_path: str) -> None:
        self._btn_hist_export.setEnabled(True)
        self._lbl_status.setText("Bitácora Excel exportada")
        QMessageBox.information(
            self,
            "Bitácora Exportada",
            f"Bitácora de Descargas guardada correctamente en:\n\n{out_path}",
        )

    def _on_export_hist_err(self, err: str) -> None:
        self._btn_hist_export.setEnabled(True)
        self._lbl_status.setText("Error exportando Bitácora")
        QMessageBox.critical(self, "Error al exportar", f"No se pudo generar el archivo .xlsx:\n{err}")

    # ── Sub-vista Buscador de Facturas (Master-Detail + Cascada Cliente->Planta) ─
    def _apply_facturas_theme(self, is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        if hasattr(self, "_fact_cards"):
            for fcard in self._fact_cards.values():
                fcard.apply_theme(is_dark)
        if hasattr(self, "_fact_filter_bar"):
            self._fact_filter_bar.setStyleSheet(
                f"QFrame#fact_rec_filter_bar {{"
                f" background-color: {_P['surface']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 10px;"
                f"}}"
            )
        if hasattr(self, "_fact_table_frame"):
            self._fact_table_frame.setStyleSheet(
                f"QFrame#fact_rec_table_frame {{"
                f" background-color: {_P['surface']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 10px;"
                f"}}"
            )
            self._fact_table.setStyleSheet(
                f"QTableWidget {{ background-color: {_P['surface']}; border: none; color: {_P['text_primary']}; }}"
            )
            self._fact_table.horizontalHeader().setStyleSheet(
                f"QHeaderView::section {{"
                f" background-color: {_P['surface_muted']};"
                f" color: {_P['text_secondary']};"
                f" border: none;"
                f" border-bottom: 1px solid {_P['border']};"
                f" font-size: 11px; font-weight: 600;"
                f" padding: 0 8px;"
                f"}}"
            )
            self._lbl_fact_empty.setStyleSheet(
                f"color: {_P['text_secondary']}; font-size: 12px; background-color: {_P['surface']};"
                f" border-top: 1px solid {_P['border']};"
            )
            self._fact_table.viewport().update()
        if hasattr(self, "_fact_detail_frame"):
            self._fact_detail_frame.setStyleSheet(
                f"QFrame#fact_rec_detail_card {{"
                f" background-color: {_P['surface']};"
                f" border: 1px solid {_P['border']};"
                f" border-radius: 12px;"
                f"}}"
            )
            self._fact_detail_inner.setStyleSheet("background-color: transparent;")
            self._render_fact_detail()

    def _current_fact_cliente(self) -> str:
        if not hasattr(self, "_cmb_fact_cliente"):
            return ""
        data = str(self._cmb_fact_cliente.currentData() or "").strip()
        if data:
            return data
        txt = self._cmb_fact_cliente.currentText().strip()
        if not txt or txt.lower() == "todos los clientes":
            return ""
        return txt

    def _fact_item_key(self, it: dict[str, Any]) -> str:
        return (
            f"{str(it.get('factura') or '')}::{str(it.get('cliente') or '')}"
            f"::{str(it.get('planta') or '')}::{str(it.get('grupo_key') or '')}"
        )

    def _fact_filter_kwargs(self, *, page: Optional[int] = None) -> dict[str, Any]:
        desde_s = self._de_fact_desde.date().toString("yyyy-MM-dd") if self._chk_fact_fechas.isChecked() else None
        hasta_s = self._de_fact_hasta.date().toString("yyyy-MM-dd") if self._chk_fact_fechas.isChecked() else None
        return {
            "factura": self._inp_fact_num.text().strip(),
            "cliente": self._current_fact_cliente(),
            "planta": str(self._cmb_fact_planta.currentData() or "").strip(),
            "servicio": str(self._cmb_fact_servicio.currentData() or "").strip(),
            "folio": self._inp_fact_folio.text().strip(),
            "desde": desde_s,
            "hasta": hasta_s,
            "estado": str(self._cmb_fact_estado.currentData() or "facturadas").strip(),
            "page": max(1, int(page if page is not None else self._fact_page)),
            "limit": self.PAGE_SIZE,
        }

    def _sync_fact_plantas_combo(self, selected_cliente: str, *, preserve_planta: bool = False) -> None:
        prev_pl = str(self._cmb_fact_planta.currentData() or "").strip() if preserve_planta else ""
        plantas_set: set[str] = set()
        cli_low = selected_cliente.strip().lower()
        for c_entry in self._fact_clientes_catalog or []:
            if not isinstance(c_entry, dict):
                continue
            cname = str(c_entry.get("nombre") or "").strip()
            if cli_low and cli_low not in cname.lower():
                continue
            for pl in c_entry.get("plantas") or []:
                ps = str(pl or "").strip()
                if ps:
                    plantas_set.add(ps)

        self._cmb_fact_planta.blockSignals(True)
        try:
            self._cmb_fact_planta.clear()
            self._cmb_fact_planta.addItem("Todas las plantas", "")
            for pl in sorted(plantas_set, key=lambda s: s.lower()):
                self._cmb_fact_planta.addItem(pl, pl)
            if prev_pl:
                idx = self._cmb_fact_planta.findData(prev_pl)
                self._cmb_fact_planta.setCurrentIndex(idx if idx >= 0 else 0)
            else:
                self._cmb_fact_planta.setCurrentIndex(0)
        finally:
            self._cmb_fact_planta.blockSignals(False)

    def _on_fact_cliente_changed(self) -> None:
        sel_cli = self._current_fact_cliente()
        self._sync_fact_plantas_combo(sel_cli, preserve_planta=False)
        self.refresh_facturas(page=1)

    def _on_fact_fecha_toggle(self, checked: bool) -> None:
        self._de_fact_desde.setEnabled(bool(checked))
        self._de_fact_hasta.setEnabled(bool(checked))
        self.refresh_facturas(page=1)

    def _on_fact_date_changed(self) -> None:
        if self._chk_fact_fechas.isChecked():
            self.refresh_facturas(page=1)

    def _on_clear_fact_filters(self) -> None:
        for w in (
            self._inp_fact_num,
            self._inp_fact_folio,
            self._cmb_fact_cliente,
            self._cmb_fact_planta,
            self._cmb_fact_servicio,
            self._cmb_fact_estado,
            self._chk_fact_fechas,
        ):
            w.blockSignals(True)
        try:
            self._inp_fact_num.clear()
            self._inp_fact_folio.clear()
            self._cmb_fact_cliente.setCurrentIndex(0)
            self._sync_fact_plantas_combo("", preserve_planta=False)
            self._cmb_fact_servicio.setCurrentIndex(0)
            self._cmb_fact_estado.setCurrentIndex(0)
            self._chk_fact_fechas.setChecked(False)
            self._de_fact_desde.setEnabled(False)
            self._de_fact_hasta.setEnabled(False)
        finally:
            for w in (
                self._inp_fact_num,
                self._inp_fact_folio,
                self._cmb_fact_cliente,
                self._cmb_fact_planta,
                self._cmb_fact_servicio,
                self._cmb_fact_estado,
                self._chk_fact_fechas,
            ):
                w.blockSignals(False)
        self.refresh_facturas(page=1, force_network=True)

    def _on_fact_prev_page(self) -> None:
        if self._fact_page > 1:
            self._fact_page -= 1
            self.refresh_facturas(page=self._fact_page)

    def _on_fact_next_page(self) -> None:
        if self._fact_page < self._fact_total_pages:
            self._fact_page += 1
            self.refresh_facturas(page=self._fact_page)

    def refresh_facturas(self, *, page: Optional[int] = None, force_network: bool = False) -> None:
        if not hasattr(self, "_fact_table"):
            return
        kw = self._fact_filter_kwargs(page=page)
        self._fact_page = kw["page"]
        cache_key = (
            kw["factura"], kw["cliente"], kw["planta"], kw["servicio"],
            kw["folio"], kw["desde"], kw["hasta"], kw["estado"], kw["page"],
        )
        cached = self._fact_swr_cache.get(cache_key)
        if isinstance(cached, dict) and not force_network:
            self._apply_fact_payload(cached, status_prefix="Facturas en caché")

        self._fact_fetch_seq += 1
        seq = self._fact_fetch_seq
        self._fact_loading = True
        self._lbl_status.setText("Buscando facturas...")
        task = _FetchBuscarFacturasTask(**kw)
        task.signals.finished.connect(
            lambda data, s=seq, ck=cache_key: self._on_fact_fetch_ok(data, seq=s, cache_key=ck)
        )
        task.signals.error.connect(lambda err, s=seq: self._on_fact_fetch_err(err, seq=s))
        self._pool.start(task)

    def _on_fact_fetch_ok(
        self,
        data: dict[str, Any],
        *,
        seq: int,
        cache_key: tuple[Any, ...],
    ) -> None:
        if seq != self._fact_fetch_seq:
            return
        self._fact_loading = False
        if isinstance(data, dict):
            self._fact_swr_cache[cache_key] = data
            self._apply_fact_payload(data)

    def _on_fact_fetch_err(self, err: str, *, seq: int) -> None:
        if seq != self._fact_fetch_seq:
            return
        self._fact_loading = False
        raw = str(err or "Error desconocido").strip()
        m_http = re.search(r"HTTP\s+(\d{3})", raw, flags=re.IGNORECASE)
        short = f"HTTP {m_http.group(1)}" if m_http else raw.splitlines()[0][:55]
        self._lbl_status.setText(f"Error buscador facturas ({short})")
        self._lbl_status.setToolTip(raw)

    def set_facturas_for_test(self, payload: dict[str, Any]) -> None:
        """Permite inyectar resultados del Buscador de Facturas en PyQt6 Offscreen."""
        self._apply_fact_payload(payload, status_prefix="Facturas (test)")

    def _apply_fact_payload(self, data: dict[str, Any], *, status_prefix: Optional[str] = None) -> None:
        items = list(data.get("items") or [])
        res = dict(data.get("resumen") or {})
        filt = dict(data.get("filtros_disponibles") or {})
        self._fact_items = items
        self._fact_resumen = res
        self._fact_total = int(data.get("total") or len(items))
        self._fact_page = max(1, int(data.get("page") or 1))
        self._fact_total_pages = max(1, int(data.get("total_pages") or 1))

        # 4 tarjetas resumen
        tot_fact = int(res.get("total_facturas") or 0)
        tot_ord = int(res.get("total_ordenes_amparadas") or 0)
        tot_cli = int(res.get("clientes_distintos") or 0)
        con_pdf = int(res.get("con_pdf_listo") or 0)
        self._fact_cards["facturas"].set_data(f"{tot_fact:,}", "Agrupadas por factura y planta")
        self._fact_cards["ordenes"].set_data(f"{tot_ord:,}", "OS / Remisiones amparadas")
        self._fact_cards["clientes"].set_data(f"{tot_cli:,}", "Empresas distintas")
        self._fact_cards["pdf_listo"].set_data(f"{con_pdf:,}", "Listas para descargar / ZIP")

        # Repoblar catálogos Cliente -> Planta y Servicio conservando selección
        clientes_cat = list(filt.get("clientes") or [])
        servicios_cat = list(filt.get("servicios") or [])
        if clientes_cat:
            self._fact_clientes_catalog = clientes_cat
            prev_cli = self._current_fact_cliente()
            self._cmb_fact_cliente.blockSignals(True)
            try:
                self._cmb_fact_cliente.clear()
                self._cmb_fact_cliente.addItem("Todos los clientes", "")
                for c_obj in clientes_cat:
                    cname = str((c_obj or {}).get("nombre") or "").strip()
                    if cname:
                        self._cmb_fact_cliente.addItem(cname, cname)
                if prev_cli:
                    idx = self._cmb_fact_cliente.findData(prev_cli)
                    if idx >= 0:
                        self._cmb_fact_cliente.setCurrentIndex(idx)
                    else:
                        self._cmb_fact_cliente.setEditText(prev_cli)
                else:
                    self._cmb_fact_cliente.setCurrentIndex(0)
            finally:
                self._cmb_fact_cliente.blockSignals(False)
            self._sync_fact_plantas_combo(self._current_fact_cliente(), preserve_planta=True)

        if servicios_cat:
            self._fact_servicios_catalog = servicios_cat
            prev_srv = str(self._cmb_fact_servicio.currentData() or "").strip()
            self._cmb_fact_servicio.blockSignals(True)
            try:
                self._cmb_fact_servicio.clear()
                self._cmb_fact_servicio.addItem("Todos los servicios", "")
                for s_nom in servicios_cat:
                    sn = str(s_nom or "").strip()
                    if sn:
                        self._cmb_fact_servicio.addItem(sn, sn)
                idx = self._cmb_fact_servicio.findData(prev_srv)
                self._cmb_fact_servicio.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self._cmb_fact_servicio.blockSignals(False)

        self._lbl_status.setText(f"{status_prefix or 'Buscador de Facturas'} · {self._fact_total} resultado(s)")
        self._render_fact_table()

    def _render_fact_table(self) -> None:
        items = list(self._fact_items or [])
        prev_key = self._fact_selected_key
        row_to_select = 0 if items else -1

        self._fact_table.blockSignals(True)
        self._fact_table.setUpdatesEnabled(False)
        try:
            self._fact_table.setRowCount(len(items))
            for r_idx, it in enumerate(items):
                self._fact_table.setRowHeight(r_idx, _FACT_ROW_H)
                if prev_key and self._fact_item_key(it) == prev_key:
                    row_to_select = r_idx
                tip = (
                    f"Factura: {it.get('factura') or 'Pendiente'}\n"
                    f"Cliente: {it.get('cliente') or '—'}\n"
                    f"Planta: {it.get('planta') or '—'}\n"
                    f"Folios ({it.get('total_ordenes') or 0}): {', '.join(it.get('folios_lista') or [])}\n"
                    f"Servicio: {it.get('servicio') or '—'} · Resp: {it.get('responsable') or '—'}"
                )
                for col_i in range(len(_FACT_HEADERS)):
                    cell_it = QTableWidgetItem("")
                    cell_it.setData(Qt.ItemDataRole.UserRole, it)
                    cell_it.setToolTip(tip)
                    self._fact_table.setItem(r_idx, col_i, cell_it)
        finally:
            self._fact_table.setUpdatesEnabled(True)
            self._fact_table.blockSignals(False)

        self._lbl_fact_empty.setVisible(len(items) == 0)
        self._lbl_fact_pag_info.setText(f"Mostrando {len(items)} de {self._fact_total} factura(s)/grupo(s)")
        self._lbl_fact_page.setText(f"Página {self._fact_page} de {self._fact_total_pages}")
        self._btn_fact_prev.setEnabled(self._fact_page > 1)
        self._btn_fact_next.setEnabled(self._fact_page < self._fact_total_pages)

        if row_to_select >= 0 and items:
            self._fact_table.selectRow(row_to_select)
            self._fact_selected_key = self._fact_item_key(items[row_to_select])
            self._render_fact_detail(items[row_to_select])
        else:
            self._fact_selected_key = ""
            self._render_fact_detail(None)
        self._distribute_column_widths()
        self._fact_table.viewport().update()

    def _on_fact_selection_changed(self) -> None:
        sel = self._fact_table.selectedItems()
        if not sel:
            return
        row_idx = sel[0].row()
        if 0 <= row_idx < len(self._fact_items):
            it = self._fact_items[row_idx]
            self._fact_selected_key = self._fact_item_key(it)
            self._render_fact_detail(it)

    @staticmethod
    def _clear_layout_recursive(lay) -> None:
        if lay is None:
            return
        while lay.count():
            child = lay.takeAt(0)
            if child is None:
                continue
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif child.layout() is not None:
                ControlRecepcionTab._clear_layout_recursive(child.layout())

    def _render_fact_detail(self, item: Optional[dict[str, Any]] = None) -> None:
        from ui.theme import PALETTE as _P

        if not hasattr(self, "_fact_detail_lay"):
            return
        if item is None and self._fact_items:
            for cand in self._fact_items:
                if self._fact_item_key(cand) == self._fact_selected_key:
                    item = cand
                    break
            if item is None:
                item = self._fact_items[0]

        self._clear_layout_recursive(self._fact_detail_lay)
        if not isinstance(item, dict):
            lbl_empty = QLabel("Selecciona una factura de la tabla izquierda para ver sus órdenes vinculadas, certificados y descargas.")
            lbl_empty.setWordWrap(True)
            lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_empty.setStyleSheet(f"color: {_P['text_secondary']}; font-size: 12.5px; padding: 36px 16px;")
            self._fact_detail_lay.addWidget(lbl_empty)
            return

        # ── Encabezado de factura + CTA principal ─────────────────────────────
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        tiene_f = bool(item.get("tiene_factura"))
        fact_title = f"Factura {item.get('factura')}" if tiene_f else "Grupo sin factura asignada"
        lbl_f = QLabel(fact_title)
        lbl_f.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {_P['text_primary']};")
        title_col.addWidget(lbl_f)

        lbl_cli = QLabel(str(item.get("cliente") or "Sin cliente"))
        lbl_cli.setWordWrap(True)
        lbl_cli.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {_P['text_primary']};")
        title_col.addWidget(lbl_cli)

        lbl_pla = QLabel(f"Planta / Sucursal: {item.get('planta') or 'Planta Principal'}")
        lbl_pla.setWordWrap(True)
        lbl_pla.setStyleSheet(f"font-size: 12px; color: {_P['text_secondary']};")
        title_col.addWidget(lbl_pla)
        hdr_row.addLayout(title_col, 1)

        pdfs_disp = int(item.get("pdfs_disponibles") or 0)
        tot_ord = int(item.get("total_ordenes") or 0)
        folios_det = [d for d in (item.get("folios_detalle") or []) if isinstance(d, dict)]
        folios_con_pdf = [d for d in folios_det if d.get("tiene_pdf")]

        btn_dl_all = QPushButton("Descargar Todo (.zip)" if len(folios_con_pdf) > 1 else "Descargar PDF")
        btn_dl_all.setObjectName("btn_fact_download_all")
        btn_dl_all.setFixedHeight(34)
        btn_dl_all.setEnabled(len(folios_con_pdf) > 0)
        btn_dl_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dl_all.setStyleSheet(
            f"QPushButton {{ background-color: {_P['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 8px; font-size: 12px; font-weight: 700; padding: 0 14px; }}"
            f"QPushButton:hover {{ background-color: {_P['brand_hover']}; }}"
            f"QPushButton:disabled {{ background-color: {_P['surface_muted']}; color: {_P['text_tertiary']}; }}"
        )
        btn_dl_all.clicked.connect(lambda _, x=item: self._on_fact_download_all(x))
        hdr_row.addWidget(btn_dl_all, 0, Qt.AlignmentFlag.AlignTop)
        self._fact_detail_lay.addLayout(hdr_row)

        # Chips de estado rápidos
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        for ch_txt, bg_k, fg_k in (
            (f"{tot_ord} orden(es)", "surface_muted", "text_primary"),
            (f"{pdfs_disp}/{tot_ord} PDF(s)", "sem_green_bg" if pdfs_disp == tot_ord and tot_ord > 0 else "surface_muted", "sem_green_fg" if pdfs_disp == tot_ord and tot_ord > 0 else "text_secondary"),
            ("Confirmada" if item.get("confirmada") else "Sin confirmar", "sem_green_bg" if item.get("confirmada") else "sem_amber_bg", "sem_green_fg" if item.get("confirmada") else "sem_amber_fg"),
            (f"Cert. B&S: {item.get('cert_bs_resumen') or 'N/A'}", "sem_blue_bg" if str(item.get("cert_bs_resumen") or "").upper() == "PENDIENTE" else "surface_muted", "sem_blue_fg" if str(item.get("cert_bs_resumen") or "").upper() == "PENDIENTE" else "text_secondary"),
        ):
            chip = QLabel(ch_txt)
            chip.setStyleSheet(
                f"background-color: {_P[bg_k]}; color: {_P[fg_k]}; border: 1px solid {_P['border']};"
                f" border-radius: 6px; font-size: 11px; font-weight: 600; padding: 3px 8px;"
            )
            chips_row.addWidget(chip)
        chips_row.addStretch(1)
        self._fact_detail_lay.addLayout(chips_row)

        # Bloque de metadatos
        meta_box = QFrame()
        meta_box.setStyleSheet(
            f"QFrame {{ background-color: {_P['surface_muted']}; border: 1px solid {_P['border']}; border-radius: 9px; }}"
        )
        mb_lay = QVBoxLayout(meta_box)
        mb_lay.setContentsMargins(12, 10, 12, 10)
        mb_lay.setSpacing(4)
        dl_desc = (
            f"{item.get('ultimo_descargado_at') or '—'} · Por: {item.get('ultimo_descargado_por') or 'Recepción'}"
            if item.get("fue_descargado")
            else "Sin descargas previas"
        )
        for m_lbl, m_val in (
            ("Fecha de factura / ref.", str(item.get("fecha_factura") or item.get("fecha_orden") or "—")),
            ("Servicio(s)", str(item.get("servicio") or "—")),
            ("Responsable(s)", str(item.get("responsable") or "—")),
            ("Última descarga", dl_desc),
        ):
            r_l = QLabel(f"<b>{m_lbl}:</b> {m_val}")
            r_l.setWordWrap(True)
            r_l.setStyleSheet(f"color: {_P['text_primary']}; font-size: 12px; background: transparent; border: none;")
            mb_lay.addWidget(r_l)
        self._fact_detail_lay.addWidget(meta_box)

        lbl_sec = QLabel(f"Órdenes vinculadas ({len(folios_det)})")
        lbl_sec.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {_P['text_primary']}; margin-top: 2px;")
        self._fact_detail_lay.addWidget(lbl_sec)

        for det in folios_det:
            fol = str(det.get("folio") or "").strip()
            fue_d = bool(det.get("fue_descargado"))
            has_p = bool(det.get("tiene_pdf"))
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{"
                f" background-color: {_P['dl_row_bg'] if fue_d else _P['surface']};"
                f" border: 1px solid {_P['dl_bar_accent'] if fue_d else _P['border']};"
                f" border-radius: 9px;"
                f"}}"
            )
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(12, 10, 12, 10)
            c_lay.setSpacing(6)

            top_r = QHBoxLayout()
            top_r.setSpacing(6)
            lbl_fol = QLabel(fol)
            lbl_fol.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {_P['text_primary']}; border: none; background: transparent;")
            top_r.addWidget(lbl_fol)

            id_inst = str(det.get("id_instrumento") or "").strip()
            if id_inst:
                tag_id = QLabel(f"ID: {id_inst}")
                tag_id.setStyleSheet(
                    f"background-color: {_P['sem_chip_digital_bg']}; color: {_P['sem_chip_digital_fg']};"
                    f" border-radius: 5px; font-size: 10.5px; font-weight: 600; padding: 2px 6px; border: none;"
                )
                top_r.addWidget(tag_id)

            cca_val = str(det.get("cca_anotado") or "").strip()
            if cca_val:
                tag_cca = QLabel(cca_val)
                tag_cca.setStyleSheet(
                    f"background-color: {_P['sem_blue_bg']}; color: {_P['sem_blue_fg']};"
                    f" border-radius: 5px; font-size: 10.5px; font-weight: 600; padding: 2px 6px; border: none;"
                )
                top_r.addWidget(tag_cca)

            if fue_d:
                tag_dl = QLabel("✓ Descargado")
                tag_dl.setToolTip(
                    f"Descargado: {det.get('ultimo_descargado_at') or '—'} · "
                    f"Por: {det.get('ultimo_descargado_por') or 'Recepción'}"
                )
                tag_dl.setStyleSheet(
                    f"background-color: {_P['dl_btn_bg']}; color: #FFFFFF;"
                    f" border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 2px 7px; border: none;"
                )
                top_r.addWidget(tag_dl)
            top_r.addStretch(1)
            c_lay.addLayout(top_r)

            cre_s = str(det.get("creado_at") or "—")
            fir_s = str(det.get("firmado_at") or "Sin firmar")
            lbl_meta = QLabel(
                f"{det.get('tipo_servicio') or item.get('servicio') or 'Servicio'} · "
                f"Creado: {cre_s} · Firmado: {fir_s}"
            )
            lbl_meta.setWordWrap(True)
            lbl_meta.setStyleSheet(f"font-size: 11.5px; color: {_P['text_secondary']}; border: none; background: transparent;")
            c_lay.addWidget(lbl_meta)

            act_r = QHBoxLayout()
            act_r.setSpacing(8)
            btn_ver = QPushButton("Ver PDF")
            btn_ver.setProperty("variant", "secondary")
            btn_ver.setFixedHeight(28)
            btn_ver.setEnabled(has_p)
            btn_ver.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ver.clicked.connect(lambda _, d=det, it=item: self._on_fact_ver_pdf(d, it))
            act_r.addWidget(btn_ver)

            btn_dl = QPushButton("✓ Descargar otra vez" if fue_d else "Descargar")
            btn_dl.setFixedHeight(28)
            btn_dl.setEnabled(has_p)
            btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
            if fue_d:
                btn_dl.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['dl_btn_bg']}; color: {_P['dl_btn_fg']};"
                    f" border: 1px solid {_P['dl_btn_border']}; border-radius: 7px; font-size: 11.5px; font-weight: 700; padding: 0 11px; }}"
                    f"QPushButton:hover {{ background-color: {_P['dl_btn_hover']}; }}"
                )
            else:
                btn_dl.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                    f" border: 1px solid {_P['border_strong']}; border-radius: 7px; font-size: 11.5px; font-weight: 600; padding: 0 11px; }}"
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
                )
            btn_dl.clicked.connect(lambda _, d=det, it=item: self._on_fact_download_one(d, it))
            act_r.addWidget(btn_dl)
            act_r.addStretch(1)
            c_lay.addLayout(act_r)

            self._fact_detail_lay.addWidget(card)

    def _mark_fact_download(
        self,
        *,
        folios: list[str],
        descargado_at: str,
        descargado_por: str,
    ) -> None:
        fset = {str(f or "").strip().upper() for f in folios if str(f or "").strip()}
        for it in self._fact_items:
            hit_it = False
            for det in it.get("folios_detalle") or []:
                if str(det.get("folio") or "").strip().upper() in fset:
                    det["fue_descargado"] = True
                    det["ultimo_descargado_at"] = descargado_at
                    det["ultimo_descargado_por"] = descargado_por
                    det["total_descargas"] = int(det.get("total_descargas") or 0) + 1
                    hit_it = True
            if hit_it:
                it["fue_descargado"] = True
                it["ultimo_descargado_at"] = descargado_at
                it["ultimo_descargado_por"] = descargado_por
                it["total_descargas"] = int(it.get("total_descargas") or 0) + 1
        self._swr_cache.clear()
        self._hist_swr_cache.clear()
        self._fact_swr_cache.clear()
        self._render_fact_table()
        try:
            self.descarga_registrada.emit({
                "folios": list(folios),
                "descargado_at": descargado_at,
                "descargado_por": descargado_por,
            })
        except Exception:
            pass

    def _on_fact_download_all(self, item: dict[str, Any]) -> None:
        folios_con_pdf = [d for d in (item.get("folios_detalle") or []) if d.get("tiene_pdf")]
        if not folios_con_pdf:
            return
        if len(folios_con_pdf) == 1:
            self._on_fact_download_one(folios_con_pdf[0], item)
            return

        folios_list = [str(d.get("folio") or "").strip() for d in folios_con_pdf if str(d.get("folio") or "").strip()]
        from services.file_naming import construir_nombre_archivo_lote_zip
        sug_zip = str(item.get("nombre_zip_sugerido") or "").strip() or construir_nombre_archivo_lote_zip(
            folios_list, str(item.get("cliente") or ""), str(item.get("servicio") or ""),
        )
        if not sug_zip.lower().endswith(".zip"):
            sug_zip += ".zip"
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Guardar Lote Comprimido ({item.get('factura') or 'Factura'})",
            str(_get_last_download_dir() / sug_zip),
            "Archivo ZIP (*.zip)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".zip"):
            dest_path += ".zip"
        _set_last_download_dir(dest_path)

        self._lbl_status.setText(f"Empaquetando {len(folios_list)} PDF(s) en .zip...")
        task = _DownloadZipTask(
            folios_list,
            str(item.get("grupo_key") or "").strip(),
            str(item.get("cliente") or "").strip(),
            self._current_user_name(),
            self._current_user_role(),
            servicio=str(item.get("servicio") or "").strip(),
        )

        def _ok(res: dict[str, Any], out_p=dest_path, fl=folios_list):
            Path(out_p).write_bytes(res["bytes"])
            meta = dict(res.get("meta") or {})
            dl_at = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M"))
            dl_por = str(meta.get("descargado_por") or self._current_user_name())
            incl = list(meta.get("folios_incluidos") or fl)
            self._lbl_status.setText(f"✓ Guardado {Path(out_p).name}")
            self._mark_fact_download(folios=incl, descargado_at=dl_at, descargado_por=dl_por)

        task.signals.finished.connect(_ok)
        task.signals.error.connect(lambda err: self._on_fact_dl_err(err))
        self._pool.start(task)

    def _on_fact_download_one(self, det: dict[str, Any], item: dict[str, Any]) -> None:
        folio = str(det.get("folio") or "").strip()
        if not folio:
            return
        safe_fol = sanitizar_folio_archivo(folio)
        sug_raw = str(det.get("nombre_archivo_sugerido") or "").strip() or f"{safe_fol}.pdf"
        sug_name = sanitizar_folio_archivo(sug_raw) or f"{safe_fol}.pdf"
        if not sug_name.lower().endswith(".pdf"):
            sug_name += ".pdf"
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Guardar PDF oficial ({folio})",
            str(_get_last_download_dir() / sug_name),
            "Documento PDF (*.pdf)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".pdf"):
            dest_path += ".pdf"
        _set_last_download_dir(dest_path)

        self._lbl_status.setText(f"Descargando {folio}...")
        task = _DownloadPdfTask(
            folio,
            str(det.get("grupo_key") or item.get("grupo_key") or folio),
            self._current_user_name(),
            self._current_user_role(),
        )

        def _ok(res: dict[str, Any], out_p=dest_path, fol=folio):
            Path(out_p).write_bytes(res["bytes"])
            meta = dict(res.get("meta") or {})
            dl_at = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M"))
            dl_por = str(meta.get("descargado_por") or self._current_user_name())
            self._lbl_status.setText(f"✓ Guardado {Path(out_p).name}")
            self._mark_fact_download(folios=[fol], descargado_at=dl_at, descargado_por=dl_por)

        task.signals.finished.connect(_ok)
        task.signals.error.connect(lambda err: self._on_fact_dl_err(err))
        self._pool.start(task)

    def _on_fact_ver_pdf(self, det: dict[str, Any], item: dict[str, Any]) -> None:
        import os
        import tempfile

        folio = str(det.get("folio") or "").strip()
        if not folio:
            return
        self._lbl_status.setText(f"Abriendo {folio}...")
        task = _DownloadPdfTask(
            folio,
            str(det.get("grupo_key") or item.get("grupo_key") or folio),
            self._current_user_name(),
            self._current_user_role(),
        )

        def _ok(res: dict[str, Any], fol=folio):
            safe_fol = sanitizar_folio_archivo(fol)
            fd, tmp_path = tempfile.mkstemp(prefix=f"PESA_FACT_{safe_fol}_", suffix=".pdf")
            os.close(fd)
            Path(tmp_path).write_bytes(res["bytes"])
            QDesktopServices.openUrl(QUrl.fromLocalFile(tmp_path))
            meta = dict(res.get("meta") or {})
            dl_at = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M"))
            dl_por = str(meta.get("descargado_por") or self._current_user_name())
            self._lbl_status.setText(f"Abierto PDF: {fol}")
            self._mark_fact_download(folios=[fol], descargado_at=dl_at, descargado_por=dl_por)

        task.signals.finished.connect(_ok)
        task.signals.error.connect(lambda err: self._on_fact_dl_err(err))
        self._pool.start(task)

    def _on_fact_dl_err(self, err: str) -> None:
        self._lbl_status.setText("Error descargando archivo")
        QMessageBox.warning(self, "Descarga", f"No se pudo completar la descarga:\n{err}")

    def _on_export_facturas(self) -> None:
        items_exp = list(self._fact_items or [])
        if not items_exp:
            QMessageBox.information(self, "Sin registros", "No hay facturas visibles para exportar a Excel.")
            return

        default_name = str(Path.home() / "Desktop" / f"Facturas_PESA_{date.today().isoformat()}.xlsx")
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Buscador de Facturas a Excel",
            default_name,
            "Libro de Excel (*.xlsx)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".xlsx"):
            dest_path += ".xlsx"

        kw = self._fact_filter_kwargs(page=1)
        kw["resumen_str"] = f"{self._fact_total} factura(s)/grupo(s)"
        self._btn_export.setEnabled(False)
        self._lbl_status.setText("Generando Excel de Facturas (.xlsx)...")
        task = _ExportFacturasExcelTask(kw, items_exp, dest_path)

        def _ok(out_path: str):
            self._btn_export.setEnabled(True)
            self._lbl_status.setText("Excel de Facturas exportado")
            self._hist_swr_cache.clear()
            reg_task = _RegisterExcelExportTask(
                nombre_archivo=Path(out_path).name,
                folios_resumen=f"Buscador Facturas ({len(items_exp)})",
                cantidad_archivos=max(1, len(items_exp)),
                updated_by=self._current_user_name(),
                user_role=self._current_user_role(),
            )
            self._pool.start(reg_task)
            QMessageBox.information(
                self,
                "Excel Exportado",
                f"Archivo del Buscador de Facturas guardado en:\n\n{out_path}",
            )

        def _err(err: str):
            self._btn_export.setEnabled(True)
            self._lbl_status.setText("Error exportando Facturas")
            QMessageBox.critical(self, "Error al exportar", f"No se pudo generar el Excel:\n{err}")

        task.signals.finished.connect(_ok)
        task.signals.error.connect(_err)
        self._pool.start(task)

    def _toggle_fact_detail_pane(self) -> None:
        if not hasattr(self, "_fact_detail_frame") or self._fact_detail_frame is None:
            return
        will_show = not self._fact_detail_frame.isVisible()
        self._fact_detail_frame.setVisible(will_show)
        if hasattr(self, "_btn_fact_toggle_det") and self._btn_fact_toggle_det is not None:
            self._btn_fact_toggle_det.setText("Ocultar detalle" if will_show else "Mostrar detalle")
        QTimer.singleShot(0, self._distribute_column_widths)

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile, get_density_tokens

        is_compact = (profile == ResponsiveProfile.COMPACT)
        self._is_compact = is_compact
        tokens = get_density_tokens(profile)

        if hasattr(self, "_root_outer_lay") and self._root_outer_lay is not None:
            p = tokens["page_pad"]
            self._root_outer_lay.setContentsMargins(p, max(8, p - 4), p, max(8, p - 4))
            self._root_outer_lay.setSpacing(6 if is_compact else 10)
        if hasattr(self, "_lbl_sub") and self._lbl_sub is not None:
            self._lbl_sub.setVisible(not is_compact)
        for btn_attr in ("_btn_refresh", "_btn_export"):
            b = getattr(self, btn_attr, None)
            if b is not None:
                b.setFixedHeight(30 if is_compact else 36)
        if hasattr(self, "_seg_lay") and self._seg_lay is not None:
            self._seg_lay.setSpacing(8 if is_compact else 12)
        for card in getattr(self, "_kpi_cards", {}).values():
            if hasattr(card, "set_compact"):
                card.set_compact(is_compact)
        if hasattr(self, "_fb_lay") and self._fb_lay is not None:
            self._fb_lay.setContentsMargins(8 if is_compact else 12, 6 if is_compact else 8, 8 if is_compact else 12, 6 if is_compact else 8)
            self._fb_lay.setSpacing(6 if is_compact else 8)
        if hasattr(self, "_combo_criterio_fecha"):
            self._combo_criterio_fecha.setMinimumWidth(152 if is_compact else 186)
        if hasattr(self, "_combo_tecnico"):
            self._combo_tecnico.setMinimumWidth(135 if is_compact else 165)

        if is_compact:
            self._col_widths_map = {
                _COL_CANT: 46,
                _COL_FACTURA: 100,
                _COL_CERT_BS: 96,
                _COL_CONF_OS: 78,
                _COL_ESCANEADA: 74,
                _COL_REALIZADAS: 58,
                _COL_EN_BLANCO: 66,
                _COL_FECHAS: 150,
                _COL_DESCARGA: 154,
            }
            self._min_stretch_map = {
                _COL_EMPRESA: 140,
                _COL_SERVICIO: 105,
                _COL_FOLIOS: 135,
                _COL_RESP: 100,
            }
        else:
            self._col_widths_map = dict(_FIXED_COL_WIDTHS)
            self._min_stretch_map = dict(_MIN_STRETCH_WIDTHS)

        if hasattr(self, "_fact_detail_frame") and self._fact_detail_frame is not None:
            self._fact_detail_frame.setMinimumWidth(290 if is_compact else 330)
        if hasattr(self, "_fact_splitter") and self._fact_splitter is not None:
            self._fact_splitter.setSizes([680, 410] if is_compact else [720, 480])

        if hasattr(self, "_desc_fb_lay") and self._desc_fb_lay is not None:
            self._desc_fb_lay.setContentsMargins(8 if is_compact else 12, 6 if is_compact else 8, 8 if is_compact else 12, 6 if is_compact else 8)
            self._desc_fb_lay.setSpacing(6 if is_compact else 8)
        if hasattr(self, "_desc_combo_tecnico") and self._desc_combo_tecnico is not None:
            self._desc_combo_tecnico.setMinimumWidth(130 if is_compact else 160)
        self._sync_desc_responsive_layout()

        self._distribute_column_widths()

    # ── Sub-vista Descargadas / No Descargadas ───────────────────────────────
    def _build_descargas_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(10)

        # Barra de filtros sincronizada (Periodo, Responsable, Buscador, Parciales)
        self._desc_filter_bar = QFrame()
        self._desc_filter_bar.setObjectName("desc_rec_filter_bar")
        dfb = QHBoxLayout(self._desc_filter_bar)
        self._desc_fb_lay = dfb
        dfb.setContentsMargins(12, 8, 12, 8)
        dfb.setSpacing(8)

        self._desc_preset_btns: dict[str, QPushButton] = {}
        for key, lbl in (("hoy", "Hoy"), ("semana", "Esta Semana"), ("mes", "Este Mes"), ("todo", "Todo")):
            b = QPushButton(lbl)
            b.setProperty("pesa_skip_qss_adapt", True)
            b.setCheckable(True)
            b.setChecked(key == self._preset_fecha)
            b.setFixedHeight(30)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._on_preset_clicked(k))
            self._desc_preset_btns[key] = b
            dfb.addWidget(b)

        self._desc_combo_tecnico = QComboBox()
        self._desc_combo_tecnico.setFixedHeight(30)
        self._desc_combo_tecnico.setMinimumWidth(160)
        self._desc_combo_tecnico.addItem("Todos los responsables", "")
        self._desc_combo_tecnico.currentIndexChanged.connect(self._on_desc_combo_tecnico_changed)
        dfb.addWidget(self._desc_combo_tecnico)

        self._desc_inp_search = QLineEdit()
        self._desc_inp_search.setFixedHeight(30)
        self._desc_inp_search.setPlaceholderText("Buscar empresa, folio, servicio...")
        self._desc_inp_search.setClearButtonEnabled(True)
        self._desc_inp_search.textChanged.connect(self._on_desc_search_text_changed)
        dfb.addWidget(self._desc_inp_search, 1)

        self._chk_desc_incluir_parciales = QCheckBox("Incluir parciales")
        self._chk_desc_incluir_parciales.setToolTip(
            "Incluye lotes con descarga parcial (X/Y) también en No Descargadas para completar los PDFs faltantes."
        )
        self._chk_desc_incluir_parciales.toggled.connect(self._on_desc_incluir_parciales_changed)
        dfb.addWidget(self._chk_desc_incluir_parciales)
        lay.addWidget(self._desc_filter_bar)

        # Barra superior de progreso + sin PDF + descarga masiva .zip
        self._desc_progress_card = QFrame()
        self._desc_progress_card.setObjectName("desc_rec_progress_card")
        pc_lay = QHBoxLayout(self._desc_progress_card)
        pc_lay.setContentsMargins(14, 10, 14, 10)
        pc_lay.setSpacing(14)

        p_left = QVBoxLayout()
        p_left.setSpacing(6)
        p_top = QHBoxLayout()
        p_top.setSpacing(8)
        self._lbl_desc_progress = QLabel("0 de 0 grupos listos ya descargados · 0%")
        self._lbl_desc_progress.setMinimumWidth(0)
        self._lbl_desc_progress.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_desc_progress.setWordWrap(True)
        p_top.addWidget(self._lbl_desc_progress, 1)

        self._btn_desc_sin_pdf = QPushButton("0 sin PDF aún")
        self._btn_desc_sin_pdf.setProperty("pesa_skip_qss_adapt", True)
        self._btn_desc_sin_pdf.setFixedHeight(24)
        self._btn_desc_sin_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_desc_sin_pdf.setToolTip("Clic para ver en Seguimiento Operativo los registros que aún no tienen PDF")
        self._btn_desc_sin_pdf.clicked.connect(self._on_desc_sin_pdf_clicked)
        self._btn_desc_sin_pdf.hide()
        p_top.addWidget(self._btn_desc_sin_pdf)
        p_left.addLayout(p_top)

        self._desc_progress_bar = QProgressBar()
        self._desc_progress_bar.setRange(0, 100)
        self._desc_progress_bar.setValue(0)
        self._desc_progress_bar.setFixedHeight(8)
        self._desc_progress_bar.setTextVisible(False)
        p_left.addWidget(self._desc_progress_bar)
        pc_lay.addLayout(p_left, 1)

        self._btn_desc_all_zip = QPushButton("Descargar todos los pendientes (.zip)")
        self._btn_desc_all_zip.setProperty("pesa_skip_qss_adapt", True)
        self._btn_desc_all_zip.setFixedHeight(34)
        self._btn_desc_all_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_desc_all_zip.clicked.connect(self._on_download_all_pendientes_zip)
        pc_lay.addWidget(self._btn_desc_all_zip)
        lay.addWidget(self._desc_progress_card)

        # Toggle compacto para pantallas < 1380 px (oculta en STANDARD/ULTRAWIDE)
        self._desc_compact_switch = QFrame()
        self._desc_compact_switch.setObjectName("desc_rec_compact_switch")
        csw_lay = QHBoxLayout(self._desc_compact_switch)
        csw_lay.setContentsMargins(4, 4, 4, 4)
        csw_lay.setSpacing(6)
        self._btn_desc_tab_pend = QPushButton("No Descargadas (0)")
        self._btn_desc_tab_pend.setProperty("pesa_skip_qss_adapt", True)
        self._btn_desc_tab_pend.setCheckable(True)
        self._btn_desc_tab_pend.setChecked(True)
        self._btn_desc_tab_pend.setFixedHeight(28)
        self._btn_desc_tab_pend.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_desc_tab_pend.clicked.connect(lambda: self._on_desc_compact_pane_clicked("pendientes"))
        csw_lay.addWidget(self._btn_desc_tab_pend, 1)

        self._btn_desc_tab_done = QPushButton("✓ Descargadas (0)")
        self._btn_desc_tab_done.setProperty("pesa_skip_qss_adapt", True)
        self._btn_desc_tab_done.setCheckable(True)
        self._btn_desc_tab_done.setChecked(False)
        self._btn_desc_tab_done.setFixedHeight(28)
        self._btn_desc_tab_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_desc_tab_done.clicked.connect(lambda: self._on_desc_compact_pane_clicked("descargadas"))
        csw_lay.addWidget(self._btn_desc_tab_done, 1)
        self._desc_compact_switch.hide()
        lay.addWidget(self._desc_compact_switch)

        # Workspace Split 50% / 50%: Izquierda No Descargadas | Derecha ✓ Descargadas
        self._desc_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._desc_splitter.setChildrenCollapsible(False)
        self._desc_splitter.setHandleWidth(10)

        # ── Panel Izquierdo: No Descargadas ────────────────────────────────────
        self._desc_left_pane = QFrame()
        self._desc_left_pane.setObjectName("desc_rec_left_pane")
        self._desc_left_pane.setMinimumWidth(0)
        lp_lay = QVBoxLayout(self._desc_left_pane)
        lp_lay.setContentsMargins(12, 10, 12, 10)
        lp_lay.setSpacing(8)

        lh_row = QHBoxLayout()
        lh_row.setSpacing(8)
        self._desc_left_dot = QFrame()
        self._desc_left_dot.setFixedSize(8, 8)
        lh_row.addWidget(self._desc_left_dot)
        self._lbl_desc_left_title = QLabel("No Descargadas")
        self._lbl_desc_left_title.setMinimumWidth(0)
        lh_row.addWidget(self._lbl_desc_left_title)
        self._lbl_desc_left_cnt = QLabel("0")
        self._lbl_desc_left_cnt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_desc_left_cnt.setFixedHeight(22)
        lh_row.addWidget(self._lbl_desc_left_cnt)
        lh_row.addStretch(1)
        self._lbl_desc_left_sub = QLabel("PDF listo pendiente por bajar")
        self._lbl_desc_left_sub.setMinimumWidth(0)
        lh_row.addWidget(self._lbl_desc_left_sub)
        lp_lay.addLayout(lh_row)

        self._desc_left_scroll = QScrollArea()
        self._desc_left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._desc_left_scroll.setWidgetResizable(True)
        self._desc_left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_body = _NoHScrollBody()
        left_body.setStyleSheet("background: transparent;")
        self._desc_left_lay = QVBoxLayout(left_body)
        self._desc_left_lay.setContentsMargins(0, 2, 2, 4)
        self._desc_left_lay.setSpacing(8)
        self._desc_left_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._desc_left_scroll.setWidget(left_body)
        lp_lay.addWidget(self._desc_left_scroll, 1)

        # ── Panel Derecho: ✓ Descargadas ──────────────────────────────────────
        self._desc_right_pane = QFrame()
        self._desc_right_pane.setObjectName("desc_rec_right_pane")
        self._desc_right_pane.setMinimumWidth(0)
        rp_lay = QVBoxLayout(self._desc_right_pane)
        rp_lay.setContentsMargins(12, 10, 12, 10)
        rp_lay.setSpacing(8)

        rh_row = QHBoxLayout()
        rh_row.setSpacing(8)
        self._desc_right_dot = QFrame()
        self._desc_right_dot.setFixedSize(8, 8)
        rh_row.addWidget(self._desc_right_dot)
        self._lbl_desc_right_title = QLabel("✓ Descargadas")
        self._lbl_desc_right_title.setMinimumWidth(0)
        rh_row.addWidget(self._lbl_desc_right_title)
        self._lbl_desc_right_cnt = QLabel("0")
        self._lbl_desc_right_cnt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_desc_right_cnt.setFixedHeight(22)
        rh_row.addWidget(self._lbl_desc_right_cnt)
        rh_row.addStretch(1)
        self._lbl_desc_right_sub = QLabel("Fecha, hora y usuario")
        self._lbl_desc_right_sub.setMinimumWidth(0)
        rh_row.addWidget(self._lbl_desc_right_sub)
        rp_lay.addLayout(rh_row)

        self._desc_right_scroll = QScrollArea()
        self._desc_right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._desc_right_scroll.setWidgetResizable(True)
        self._desc_right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_body = _NoHScrollBody()
        right_body.setStyleSheet("background: transparent;")
        self._desc_right_lay = QVBoxLayout(right_body)
        self._desc_right_lay.setContentsMargins(0, 2, 2, 4)
        self._desc_right_lay.setSpacing(8)
        self._desc_right_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._desc_right_scroll.setWidget(right_body)
        rp_lay.addWidget(self._desc_right_scroll, 1)

        self._desc_splitter.addWidget(self._desc_left_pane)
        self._desc_splitter.addWidget(self._desc_right_pane)
        self._desc_splitter.setStretchFactor(0, 1)
        self._desc_splitter.setStretchFactor(1, 1)
        self._desc_splitter.setSizes([560, 560])
        lay.addWidget(self._desc_splitter, 1)
        return page

    def _on_desc_compact_pane_clicked(self, pane: str) -> None:
        self._desc_compact_pane = "descargadas" if pane == "descargadas" else "pendientes"
        if hasattr(self, "_btn_desc_tab_pend"):
            self._btn_desc_tab_pend.setChecked(self._desc_compact_pane == "pendientes")
        if hasattr(self, "_btn_desc_tab_done"):
            self._btn_desc_tab_done.setChecked(self._desc_compact_pane == "descargadas")
        self._sync_desc_responsive_layout()
        self._apply_descargas_theme()

    def _on_desc_incluir_parciales_changed(self, checked: bool) -> None:
        self._desc_incluir_parciales = bool(checked)
        self._render_descargas_board()

    def _on_desc_sin_pdf_clicked(self) -> None:
        self._set_dl_filter("sin_pdf")
        self._switch_view("seguimiento", auto_refresh=False)

    def _sync_desc_responsive_layout(self) -> None:
        if not hasattr(self, "_desc_splitter") or self._desc_splitter is None:
            return
        is_c = bool(getattr(self, "_is_compact", False))
        if hasattr(self, "_desc_compact_switch"):
            self._desc_compact_switch.setVisible(is_c)
        if is_c:
            show_pend = (self._desc_compact_pane != "descargadas")
            self._desc_left_pane.setVisible(show_pend)
            self._desc_right_pane.setVisible(not show_pend)
        else:
            self._desc_left_pane.setVisible(True)
            self._desc_right_pane.setVisible(True)
            tot_w = max(900, self._desc_splitter.width() or 1120)
            self._desc_splitter.setSizes([tot_w // 2, tot_w - (tot_w // 2)])

    def _apply_descargas_theme(self, is_dark: bool = False) -> None:
        from ui.theme import PALETTE as _P

        if not hasattr(self, "_desc_filter_bar"):
            return
        self._desc_filter_bar.setStyleSheet(
            f"QFrame#desc_rec_filter_bar {{"
            f" background-color: {_P['surface']}; border: 1px solid {_P['border']}; border-radius: 10px; }}"
        )
        for key, btn in self._desc_preset_btns.items():
            active = (key == self._preset_fecha)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['brand_accent']}; color: #FFFFFF;"
                    f" border: 1px solid {_P['brand_accent']}; border-radius: 7px; font-size: 12px; font-weight: 700; padding: 0 11px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_primary']};"
                    f" border: 1px solid {_P['border']}; border-radius: 7px; font-size: 12px; font-weight: 600; padding: 0 11px; }}"
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
                )
        self._desc_progress_card.setStyleSheet(
            f"QFrame#desc_rec_progress_card {{"
            f" background-color: {_P['surface']}; border: 1px solid {_P['border']}; border-radius: 10px; }}"
        )
        self._lbl_desc_progress.setStyleSheet(
            f"color: {_P['text_primary']}; font-size: 12.5px; font-weight: 700; background: transparent; border: none;"
        )
        self._btn_desc_sin_pdf.setStyleSheet(
            f"QPushButton {{ background-color: {_P['surface_muted']}; color: {_P['text_secondary']};"
            f" border: 1px solid {_P['border']}; border-radius: 12px; font-size: 11px; font-weight: 600; padding: 0 10px; }}"
            f"QPushButton:hover {{ background-color: {_P['surface_hover']}; color: {_P['text_primary']}; }}"
        )
        pct_now = int(self._desc_progress_bar.value() or 0)
        chunk_col = _P["dl_bar_accent"] if pct_now >= 75 else _P["sem_amber_accent"]
        self._desc_progress_bar.setStyleSheet(
            f"QProgressBar {{ background-color: {_P['surface_muted']}; border: none; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background-color: {chunk_col}; border-radius: 4px; }}"
        )
        self._btn_desc_all_zip.setStyleSheet(
            f"QPushButton {{ background-color: {_P['surface']}; color: {_P['text_primary']};"
            f" border: 1px solid {_P['border_strong']}; border-radius: 8px; font-size: 12px; font-weight: 600; padding: 0 14px; }}"
            f"QPushButton:hover {{ background-color: {_P['surface_hover']}; }}"
            f"QPushButton:disabled {{ background-color: {_P['surface_muted']}; color: {_P['text_tertiary']}; border-color: {_P['border']}; }}"
        )
        self._desc_compact_switch.setStyleSheet(
            f"QFrame#desc_rec_compact_switch {{"
            f" background-color: {_P['surface_muted']}; border: 1px solid {_P['border']}; border-radius: 8px; }}"
        )
        for p_key, p_btn in (("pendientes", self._btn_desc_tab_pend), ("descargadas", self._btn_desc_tab_done)):
            is_act = (p_key == self._desc_compact_pane)
            if is_act:
                bg_c = _P["dl_bar_accent"] if p_key == "descargadas" else _P["brand_accent"]
                p_btn.setStyleSheet(
                    f"QPushButton {{ background-color: {bg_c}; color: #FFFFFF; border: none; border-radius: 6px; font-size: 12px; font-weight: 700; }}"
                )
            else:
                p_btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; color: {_P['text_secondary']}; border: none; border-radius: 6px; font-size: 12px; font-weight: 600; }}"
                    f"QPushButton:hover {{ background-color: {_P['surface_hover']}; color: {_P['text_primary']}; }}"
                )

        self._desc_left_pane.setStyleSheet(
            f"QFrame#desc_rec_left_pane {{"
            f" background-color: {_P['surface']}; border: 1px solid {_P['border']}; border-radius: 10px; }}"
        )
        self._desc_right_pane.setStyleSheet(
            f"QFrame#desc_rec_right_pane {{"
            f" background-color: {_P['surface']}; border: 1px solid {_P['border']}; border-radius: 10px; }}"
        )
        self._desc_left_dot.setStyleSheet(f"background-color: {_P['sem_blue_accent']}; border-radius: 4px; border: none;")
        self._desc_right_dot.setStyleSheet(f"background-color: {_P['dl_bar_accent']}; border-radius: 4px; border: none;")
        self._lbl_desc_left_title.setStyleSheet(f"color: {_P['text_primary']}; font-size: 13px; font-weight: 700; background: transparent; border: none;")
        self._lbl_desc_right_title.setStyleSheet(f"color: {_P['dl_meta_fg']}; font-size: 13px; font-weight: 700; background: transparent; border: none;")
        self._lbl_desc_left_cnt.setStyleSheet(
            f"background-color: {_P['sem_blue_bg']}; color: {_P['sem_blue_fg']}; border-radius: 11px; padding: 0 9px; font-size: 11.5px; font-weight: 700;"
        )
        self._lbl_desc_right_cnt.setStyleSheet(
            f"background-color: {_P['sem_green_bg']}; color: {_P['sem_green_fg']}; border-radius: 11px; padding: 0 9px; font-size: 11.5px; font-weight: 700;"
        )
        self._lbl_desc_left_sub.setStyleSheet(f"color: {_P['text_secondary']}; font-size: 11px; background: transparent; border: none;")
        self._lbl_desc_right_sub.setStyleSheet(f"color: {_P['text_secondary']}; font-size: 11px; background: transparent; border: none;")
        self._render_descargas_board()

    def _render_descargas_board(self) -> None:
        if not hasattr(self, "_desc_left_lay") or not hasattr(self, "_desc_right_lay"):
            return
        from ui.theme import PALETTE as _P

        q = self._inp_search.text().strip()
        tec = str(self._combo_tecnico.currentData() or "")
        base_rows = filtrar_filas_control_recepcion(
            self._all_filas,
            q=q,
            solo_pendientes=False,
            tecnico=tec,
            kpi_filter="",
        )

        pendientes: list[tuple[dict[str, Any], str, int, int, list[dict[str, Any]]]] = []
        descargadas: list[tuple[dict[str, Any], str, int, int, list[dict[str, Any]]]] = []
        no_desc_cnt = 0
        parciales_cnt = 0
        completas_cnt = 0
        sin_pdf_cnt = 0

        for f in base_rows:
            est, desc_cnt, pdfs_disp, dets = _resumen_descarga_grupo(f)
            if est == "SIN_PDF":
                sin_pdf_cnt += 1
            elif est == "NO_DESCARGADA":
                no_desc_cnt += 1
                pendientes.append((f, est, desc_cnt, pdfs_disp, dets))
            elif est == "PARCIAL":
                parciales_cnt += 1
                descargadas.append((f, est, desc_cnt, pdfs_disp, dets))
                if self._desc_incluir_parciales:
                    pendientes.append((f, est, desc_cnt, pdfs_disp, dets))
            else:
                completas_cnt += 1
                descargadas.append((f, est, desc_cnt, pdfs_disp, dets))

        def _sort_pend_key(tup):
            f = tup[0]
            return (
                str(f.get("firmado_at") or f.get("fecha") or f.get("creado_at") or ""),
                str(f.get("grupo_key") or ""),
            )

        def _sort_done_key(tup):
            f = tup[0]
            return (
                str(f.get("ultimo_descargado_at") or f.get("fecha") or ""),
                str(f.get("grupo_key") or ""),
            )

        pendientes.sort(key=_sort_pend_key, reverse=True)
        descargadas.sort(key=_sort_done_key, reverse=True)

        listos_cnt = no_desc_cnt + parciales_cnt + completas_cnt
        pct = int(round((completas_cnt / listos_cnt) * 100)) if listos_cnt > 0 else 0
        self._desc_counts = {
            "todas": len(base_rows),
            "no_descargadas": no_desc_cnt,
            "parciales": parciales_cnt,
            "descargadas": len(descargadas),
            "sin_pdf": sin_pdf_cnt,
            "listos": listos_cnt,
            "completas": completas_cnt,
            "pendientes_panel": len(pendientes),
        }

        prog_txt = f"{completas_cnt} de {listos_cnt} grupos listos ya descargados · {pct}%"
        if parciales_cnt > 0:
            prog_txt += f"  ·  {parciales_cnt} parcial(es)"
        self._lbl_desc_progress.setText(prog_txt)
        self._desc_progress_bar.setValue(pct)
        chunk_col = _P["dl_bar_accent"] if pct >= 75 else _P["sem_amber_accent"]
        self._desc_progress_bar.setStyleSheet(
            f"QProgressBar {{ background-color: {_P['surface_muted']}; border: none; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background-color: {chunk_col}; border-radius: 4px; }}"
        )

        self._btn_desc_sin_pdf.setVisible(sin_pdf_cnt > 0)
        if sin_pdf_cnt > 0:
            self._btn_desc_sin_pdf.setText(f"{sin_pdf_cnt} sin PDF aún · Ver en Seguimiento")

        self._lbl_desc_left_cnt.setText(str(len(pendientes)))
        self._lbl_desc_right_cnt.setText(str(len(descargadas)))
        self._btn_desc_tab_pend.setText(f"No Descargadas ({len(pendientes)})")
        self._btn_desc_tab_done.setText(f"✓ Descargadas ({len(descargadas)})")

        # Recolectar folios pendientes reales para "Descargar todos los pendientes (.zip)"
        zip_items: list[tuple[dict[str, Any], list[str]]] = []
        tot_pdfs_pend = 0
        for f, est, _d_cnt, _p_disp, dets in pendientes:
            con_pdf = [d for d in dets if isinstance(d, dict) and d.get("tiene_pdf") and str(d.get("folio") or "").strip()]
            if est == "PARCIAL":
                pend_fls = [
                    str(d.get("folio") or "").strip()
                    for d in con_pdf
                    if not (
                        int(d.get("total_descargas") or 0) > 0
                        or bool(str(d.get("ultimo_descargado_at") or "").strip())
                        or bool(d.get("fue_descargado"))
                    )
                ]
            else:
                pend_fls = [str(d.get("folio") or "").strip() for d in con_pdf]
                if not pend_fls:
                    pend_fls = [str(x).strip() for x in (f.get("folios_lista") or []) if str(x).strip()]
            if pend_fls:
                zip_items.append((f, pend_fls))
                tot_pdfs_pend += len(pend_fls)

        self._desc_pending_zip_items = zip_items
        if tot_pdfs_pend > 0 and not self._desc_bulk_downloading:
            self._btn_desc_all_zip.setEnabled(True)
            self._btn_desc_all_zip.setText(f"Descargar todos los pendientes (.zip · {tot_pdfs_pend})")
        else:
            self._btn_desc_all_zip.setEnabled(False)
            self._btn_desc_all_zip.setText(
                "✓ Todo lo listo del periodo ya fue descargado" if listos_cnt > 0 else "Sin pendientes por descargar"
            )

        # Renderizar panel izquierdo
        self._desc_left_scroll.setUpdatesEnabled(False)
        try:
            self._clear_layout_recursive(self._desc_left_lay)
            if not pendientes:
                empty_l = QLabel("✓ Sin descargas pendientes en este periodo.")
                empty_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_l.setWordWrap(True)
                empty_l.setStyleSheet(
                    f"color: {_P['dl_meta_fg']}; background-color: {_P['dl_row_bg']};"
                    f" border: 1px solid {_P['border']}; border-radius: 9px; padding: 26px 14px; font-size: 12.5px; font-weight: 600;"
                )
                self._desc_left_lay.addWidget(empty_l)
            else:
                for f, est, desc_cnt, pdfs_disp, dets in pendientes:
                    self._desc_left_lay.addWidget(
                        self._build_desc_card_pendiente(f, est, desc_cnt, pdfs_disp, dets)
                    )
        finally:
            self._desc_left_scroll.setUpdatesEnabled(True)

        # Renderizar panel derecho
        self._desc_right_scroll.setUpdatesEnabled(False)
        try:
            self._clear_layout_recursive(self._desc_right_lay)
            if not descargadas:
                empty_r = QLabel("Aún no hay archivos descargados en este periodo.")
                empty_r.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_r.setWordWrap(True)
                empty_r.setStyleSheet(
                    f"color: {_P['text_secondary']}; background-color: {_P['surface_elevated']};"
                    f" border: 1px solid {_P['border']}; border-radius: 9px; padding: 26px 14px; font-size: 12.5px;"
                )
                self._desc_right_lay.addWidget(empty_r)
            else:
                for f, est, desc_cnt, pdfs_disp, dets in descargadas:
                    self._desc_right_lay.addWidget(
                        self._build_desc_card_descargada(f, est, desc_cnt, pdfs_disp, dets)
                    )
        finally:
            self._desc_right_scroll.setUpdatesEnabled(True)

    def _build_desc_card_pendiente(
        self,
        fila: dict[str, Any],
        estado: str,
        desc_cnt: int,
        pdfs_disp: int,
        folios_det: list[dict[str, Any]],
    ) -> QFrame:
        from ui.theme import PALETTE as _P

        card = QFrame()
        card.setObjectName("desc_item_pend")
        card.setMinimumWidth(0)
        card.setStyleSheet(
            f"QFrame#desc_item_pend {{"
            f" background-color: {_P['surface_elevated']};"
            f" border: 1px solid {_P['border']};"
            f" border-left: 3px solid {_P['sem_blue_accent']};"
            f" border-radius: 9px;"
            f"}}"
            f"QFrame#desc_item_pend:hover {{"
            f" background-color: {_P['surface_hover']};"
            f" border-color: {_P['border_strong']};"
            f"}}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(4)

        top_l = QHBoxLayout()
        top_l.setSpacing(6)
        emp = str(fila.get("empresa") or "Sin empresa").strip()
        lbl_emp = QLabel(emp)
        lbl_emp.setMinimumWidth(0)
        lbl_emp.setWordWrap(True)
        lbl_emp.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_emp.setStyleSheet(f"color: {_P['text_primary']}; font-size: 12.5px; font-weight: 700; background: transparent; border: none;")
        top_l.addWidget(lbl_emp, 1)

        es_lote = len(folios_det) > 1 or bool(fila.get("es_lote")) or int(fila.get("cantidad_asignadas") or 0) > 1
        es_mix = bool(fila.get("es_lote_mixto"))
        if es_lote:
            desg_t = str(fila.get("desglose_tipos") or "").strip()
            lbl_mix = f"Lote Mixto ({pdfs_disp} PDFs)" if es_mix else f"Lote ({pdfs_disp} PDFs)"
            b_lote = QLabel(lbl_mix)
            if desg_t:
                b_lote.setToolTip(f"Composición: {desg_t}")
            b_lote.setStyleSheet(
                f"background-color: {_P['sem_blue_bg']}; color: {_P['sem_blue_fg']};"
                f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
            )
            top_l.addWidget(b_lote)
        if estado == "PARCIAL":
            faltan = max(1, pdfs_disp - desc_cnt)
            b_par = QLabel(f"Faltan {faltan} de {pdfs_disp}")
            b_par.setStyleSheet(
                f"background-color: {_P['sem_amber_bg']}; color: {_P['sem_amber_fg']};"
                f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
            )
            top_l.addWidget(b_par)
        col.addLayout(top_l)

        folios_txt = str(
            fila.get("folios_asignados")
            or ", ".join(str(d.get("folio") or "") for d in folios_det if d.get("folio"))
            or fila.get("grupo_key")
            or "—"
        ).strip()
        srv_txt = str(fila.get("tipo_servicio") or "Servicio").strip()
        lbl_mid = QLabel(f"{folios_txt}  ·  {srv_txt}")
        lbl_mid.setMinimumWidth(0)
        lbl_mid.setWordWrap(True)
        lbl_mid.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_mid.setStyleSheet(f"color: {_P['text_primary']}; font-size: 11.5px; font-weight: 600; background: transparent; border: none;")
        col.addWidget(lbl_mid)

        resp_txt = str(fila.get("responsable") or "Sin asignar").strip()
        firmado_raw = str(fila.get("firmado_at") or "").strip()
        creado_raw = str(fila.get("creado_at") or fila.get("fecha") or "").strip()
        if firmado_raw and firmado_raw.lower() != "sin firmar":
            fecha_meta = f"Firmado: {formatear_fecha_hora_corta_es(firmado_raw)}"
        elif creado_raw:
            fecha_meta = f"Creado: {formatear_fecha_hora_corta_es(creado_raw)}"
        else:
            fecha_meta = "PDF disponible"
        lbl_meta = QLabel(f"{resp_txt}  ·  {fecha_meta}")
        lbl_meta.setMinimumWidth(0)
        lbl_meta.setWordWrap(True)
        lbl_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_meta.setStyleSheet(f"color: {_P['text_secondary']}; font-size: 11px; background: transparent; border: none;")
        col.addWidget(lbl_meta)
        row.addLayout(col, 1)

        btn_dl = QPushButton("Descargar")
        btn_dl.setProperty("pesa_skip_qss_adapt", True)
        btn_dl.setFixedHeight(30)
        btn_dl.setMinimumWidth(94)
        btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dl.setStyleSheet(
            f"QPushButton {{ background-color: {_P['brand']}; color: #FFFFFF; border: none;"
            f" border-radius: 7px; padding: 0 12px; font-size: 11.5px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {_P['brand_hover']}; }}"
        )
        btn_dl.clicked.connect(lambda _=False, x=fila: self._on_download_cell_clicked(x))
        row.addWidget(btn_dl, 0, Qt.AlignmentFlag.AlignVCenter)
        return card

    def _build_desc_card_descargada(
        self,
        fila: dict[str, Any],
        estado: str,
        desc_cnt: int,
        pdfs_disp: int,
        folios_det: list[dict[str, Any]],
    ) -> QFrame:
        from ui.theme import PALETTE as _P

        is_partial = (estado == "PARCIAL")
        bg_c = _P["dl_row_partial_bg"] if is_partial else _P["dl_row_bg"]
        hv_c = _P["dl_row_hover"]

        card = QFrame()
        card.setObjectName("desc_item_done")
        card.setMinimumWidth(0)
        card.setStyleSheet(
            f"QFrame#desc_item_done {{"
            f" background-color: {bg_c};"
            f" border: 1px solid {_P['border']};"
            f" border-left: 3px solid {_P['dl_bar_accent']};"
            f" border-radius: 9px;"
            f"}}"
            f"QFrame#desc_item_done:hover {{"
            f" background-color: {hv_c};"
            f"}}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(4)

        top_l = QHBoxLayout()
        top_l.setSpacing(6)
        emp = str(fila.get("empresa") or "Sin empresa").strip()
        lbl_emp = QLabel(emp)
        lbl_emp.setMinimumWidth(0)
        lbl_emp.setWordWrap(True)
        lbl_emp.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_emp.setStyleSheet(f"color: {_P['text_primary']}; font-size: 12.5px; font-weight: 700; background: transparent; border: none;")
        top_l.addWidget(lbl_emp, 1)

        if bool(fila.get("es_lote_mixto")):
            b_mix = QLabel("Lote Mixto")
            if fila.get("desglose_tipos"):
                b_mix.setToolTip(f"Composición: {fila.get('desglose_tipos')}")
            b_mix.setStyleSheet(
                f"background-color: {_P['sem_blue_bg']}; color: {_P['sem_blue_fg']};"
                f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
            )
            top_l.addWidget(b_mix)

        if is_partial:
            b_st = QLabel(f"Parcial {desc_cnt}/{pdfs_disp}")
            b_st.setStyleSheet(
                f"background-color: {_P['sem_amber_bg']}; color: {_P['sem_amber_fg']};"
                f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
            )
        else:
            b_st = QLabel("✓ Descargada")
            b_st.setStyleSheet(
                f"background-color: {_P['sem_green_bg']}; color: {_P['sem_green_fg']};"
                f" border-radius: 5px; padding: 1px 6px; font-size: 10.5px; font-weight: 700;"
            )
        top_l.addWidget(b_st)
        col.addLayout(top_l)

        folios_txt = str(
            fila.get("folios_asignados")
            or ", ".join(str(d.get("folio") or "") for d in folios_det if d.get("folio"))
            or fila.get("grupo_key")
            or "—"
        ).strip()
        srv_txt = str(fila.get("tipo_servicio") or "Servicio").strip()
        resp_txt = str(fila.get("responsable") or "Sin asignar").strip()
        lbl_mid = QLabel(f"{folios_txt}  ·  {srv_txt}  ·  {resp_txt}")
        lbl_mid.setMinimumWidth(0)
        lbl_mid.setWordWrap(True)
        lbl_mid.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_mid.setStyleSheet(f"color: {_P['text_primary']}; font-size: 11.5px; font-weight: 600; background: transparent; border: none;")
        col.addWidget(lbl_mid)

        aud_row = QHBoxLayout()
        aud_row.setSpacing(8)
        ts_raw = str(fila.get("ultimo_descargado_at") or "").replace("T", " ").strip()[:16] or "—"
        por_dl = str(fila.get("ultimo_descargado_por") or "Usuario").strip()
        lbl_aud = QLabel(f"Últ. descarga: {ts_raw} · {por_dl}")
        lbl_aud.setMinimumWidth(0)
        lbl_aud.setWordWrap(True)
        lbl_aud.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_aud.setStyleSheet(f"color: {_P['dl_meta_fg']}; font-size: 11px; font-weight: 600; background: transparent; border: none;")
        aud_row.addWidget(lbl_aud, 1)

        tot_dl = max(1, int(fila.get("total_descargas") or 1))
        btn_hist = QPushButton(f"Hist. ({tot_dl})")
        btn_hist.setProperty("pesa_skip_qss_adapt", True)
        btn_hist.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_hist.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {_P['dl_hist_link']}; border: none;"
            f" font-size: 11px; font-weight: 700; padding: 0 4px; text-decoration: underline; }}"
            f"QPushButton:hover {{ color: {_P['text_primary']}; }}"
        )
        btn_hist.clicked.connect(lambda _=False, x=fila: self.abrir_historial_para_fila(x))
        aud_row.addWidget(btn_hist)
        col.addLayout(aud_row)
        row.addLayout(col, 1)

        btn_re = QPushButton("✓ Descargar otra vez")
        btn_re.setProperty("pesa_skip_qss_adapt", True)
        btn_re.setFixedHeight(30)
        btn_re.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_re.setStyleSheet(
            f"QPushButton {{ background-color: {_P['dl_btn_bg']}; color: {_P['dl_btn_fg']};"
            f" border: 1px solid {_P['dl_btn_border']}; border-radius: 7px; padding: 0 11px; font-size: 11px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {_P['dl_btn_hover']}; }}"
        )
        btn_re.clicked.connect(lambda _=False, x=fila: self._on_download_cell_clicked(x))
        row.addWidget(btn_re, 0, Qt.AlignmentFlag.AlignVCenter)
        return card

    def _on_download_all_pendientes_zip(self) -> None:
        items = list(getattr(self, "_desc_pending_zip_items", []) or [])
        folios_all: list[str] = []
        seen_fl: set[str] = set()
        grupos_targets: list[tuple[dict[str, Any], list[str]]] = []
        for fila, fls in items:
            row_fls: list[str] = []
            for fl in fls:
                fk = str(fl or "").strip()
                if not fk or fk.upper() in seen_fl:
                    continue
                seen_fl.add(fk.upper())
                folios_all.append(fk)
                row_fls.append(fk)
            if row_fls:
                grupos_targets.append((fila, row_fls))
        if not folios_all:
            return

        zip_name = f"Pendientes_Recepcion_{self._preset_fecha}_{date.today().isoformat()}.zip"
        default_path = str(_get_last_download_dir() / zip_name)
        dest_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Descargar pendientes (.zip) — {len(folios_all)} PDF(s)",
            default_path,
            "Archivo ZIP (*.zip)",
        )
        if not dest_path:
            return
        if not dest_path.lower().endswith(".zip"):
            dest_path += ".zip"
        _set_last_download_dir(dest_path)

        self._desc_bulk_downloading = True
        if hasattr(self, "_btn_desc_all_zip"):
            self._btn_desc_all_zip.setEnabled(False)
        self._lbl_status.setText(f"Generando ZIP con {len(folios_all)} PDF(s) pendientes...")
        task = _DownloadZipTask(
            folios_all,
            grupo_key=None,
            empresa="",
            servicio="",
            updated_by=self._current_user_name(),
            user_role=self._current_user_role(),
        )
        task.signals.finished.connect(
            lambda res, p=dest_path, fls=folios_all, gts=grupos_targets: self._on_bulk_pendientes_zip_ok(res, p, fls, gts)
        )
        task.signals.error.connect(self._on_bulk_pendientes_zip_err)
        self._pool.start(task)

    def _on_bulk_pendientes_zip_ok(
        self,
        res: dict[str, Any],
        dest_path: str,
        folios_ok: list[str],
        grupos_targets: Optional[list[tuple[dict[str, Any], list[str]]]] = None,
    ) -> None:
        self._desc_bulk_downloading = False
        raw = bytes(res.get("bytes") or b"")
        if dest_path:
            Path(dest_path).write_bytes(raw)
        meta = res.get("meta") if isinstance(res.get("meta"), dict) else {}
        ts_now = str(meta.get("descargado_at") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")).strip()[:16]
        incluidos = [str(x).strip() for x in (meta.get("folios_incluidos") or folios_ok) if str(x).strip()]
        incluidos_up = {f.upper() for f in incluidos}
        usr = self._current_user_name()

        seen_objs: set[int] = set()
        for fila_x in (self._all_filas + self._filtered_filas):
            if not isinstance(fila_x, dict) or id(fila_x) in seen_objs:
                continue
            fls_row = {str(x).strip().upper() for x in (fila_x.get("folios_lista") or []) if str(x).strip()}
            dets_row = {
                str(d.get("folio") or "").strip().upper()
                for d in (fila_x.get("folios_detalle") or [])
                if isinstance(d, dict) and str(d.get("folio") or "").strip()
            }
            if (fls_row & incluidos_up) or (dets_row & incluidos_up):
                seen_objs.add(id(fila_x))
                self._aplicar_marca_descarga_en_fila(
                    fila_x,
                    ts_now=ts_now,
                    usr=usr,
                    folios_match=incluidos_up,
                )
        for fila_t, _fls_t in (grupos_targets or []):
            if isinstance(fila_t, dict) and id(fila_t) not in seen_objs:
                seen_objs.add(id(fila_t))
                self._aplicar_marca_descarga_en_fila(
                    fila_t,
                    ts_now=ts_now,
                    usr=usr,
                    folios_match=incluidos_up,
                )

        self._swr_cache.clear()
        self._last_cache_key = None
        self._hist_swr_cache.clear()
        saved_name = Path(dest_path).name if dest_path else "Pendientes.zip"
        self._lbl_status.setText(f"✓ Guardado {saved_name} ({len(incluidos)} PDF(s))")
        self._apply_local_filters(preserve_page=True)
        if self._active_view == "historial":
            self.refresh_historial(force_network=True)
        try:
            self.descarga_registrada.emit({
                "folios": list(incluidos_up),
                "ultimo_descargado_at": ts_now,
                "ultimo_descargado_por": usr,
            })
        except Exception:
            pass

    def _on_bulk_pendientes_zip_err(self, err: str) -> None:
        self._desc_bulk_downloading = False
        self._render_descargas_board()
        self._on_download_err(err)
