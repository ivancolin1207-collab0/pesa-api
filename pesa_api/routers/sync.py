"""
pesa_api/routers/sync.py — Sincronización Offline-First para tablets Flutter.

Endpoints:
  GET  /api/v1/sync/pull          → Descarga OS asignadas al técnico autenticado
  POST /api/v1/sync/push          → Sube cambios del SQLite de la tablet
  POST /api/v1/sync/firmas/{folio}→ Sube las firmas digitales (PNG base64)
  GET  /api/v1/sync/folio-lock    → Reserva el siguiente folio offline

Protocolo Offline-First:
  1. Al conectar al WiFi, la tablet hace GET /sync/pull?since=<last_sync_at>
  2. Si hay cambios locales pendientes, hace POST /sync/push
  3. El servidor aplica los cambios, incrementa sync_version y retorna el nuevo estado
  4. Las firmas se suben con POST /sync/firmas/{folio}

Resolución de conflictos:
  - Si sync_version del servidor > sync_version enviado por la tablet: conflicto
  - Política: para datos metrológicos (pruebas), gana la tablet
  - Para cambios de estado administrativos (CANCELADA), gana el servidor
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

_SERVICIOS_DIR_SYNC = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR_SYNC not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR_SYNC)

from services.control_recepcion_service import (  # noqa: E402
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.folio_2027_service import (  # noqa: E402
    normalizar_folio_param,
    sanitizar_folio_archivo,
)

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pesa_api.core.data_safety import (
    clean_non_empty_b64,
    clean_non_empty_str,
    es_estado_cerrado_o_firmado,
    guardar_respaldo_firma_inmutable,
    merge_datos_json_never_wipe,
    parse_fecha_iso_date,
    proteger_estado_no_downgrade,
    resolver_fecha_servicio_protegida,
)
from pesa_api.core.database import get_db
from pesa_api.core.security import get_current_user, require_roles
from pesa_api.core.config   import settings

router = APIRouter()
logger = logging.getLogger("pesa_api.sync")

# Tipo de servicio efectivo. En formatos físicos RE (Revisión de Celdas),
# RMA (Remisión / Entrega Refacciones) y LV prevalece el texto capturado en
# os.tipo_servicio: existen órdenes con id_tipo_servicio erróneo (p. ej. 4 =
# "Calibración + Ajuste") que harían que la tablet exigiera CCA/DVE.
_TIPO_SERVICIO_SQL = """
            CASE
                WHEN UPPER(COALESCE(os.tipo_documento, '')) = 'OSOI'
                  OR os.folio_os ~* '^(ENT-)?OSOI-'
                THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Revisión Indicadores')
                WHEN UPPER(COALESCE(os.tipo_documento, '')) = 'OSOCS'
                  OR os.folio_os ~* '^(ENT-)?OSOCS-'
                THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Revisión Caja Sumadora')
                WHEN UPPER(COALESCE(os.tipo_documento, '')) = 'OSOCC'
                  OR os.folio_os ~* '^(ENT-)?OSOCC-'
                THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Observaciones Celda')
                WHEN UPPER(COALESCE(os.tipo_documento, '')) IN ('RE', 'RMA', 'LV', 'OSOB')
                  OR os.folio_os ~* '^(ENT-)?(RE|RMA|LV|OSOB)-'
                THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), ts.nombre, '')
                ELSE COALESCE(ts.nombre, os.tipo_servicio, '')
            END"""


# ── Schemas ────────────────────────────────────────────────────────────────────

class OSResumen(BaseModel):
    """Resumen de OS para la lista de la tablet."""
    folio_os:       str
    estado:         str
    cliente:        str
    tecnico:        str
    fecha:          str
    sync_version:   int
    updated_at:     datetime


class OSCompleta(BaseModel):
    """OS completa para descargar a la tablet.
    Todos los campos salvo folio_os son Optional para tolerar
    órdenes físicas con columnas NULL en la BD.
    """
    id:                    Optional[int]   = None
    folio_os:              str
    id_tecnico:            Optional[int]   = None
    id_cliente:            Optional[int]   = None
    estado:                Optional[str]   = 'PROCESO'
    estatus:               Optional[str]   = None
    has_pdf:               Optional[bool]  = None
    modalidad:             Optional[str]   = 'DIGITAL'
    fecha:                 Optional[str]   = None
    cliente:               Optional[str]   = None
    cliente_nombre:        Optional[str]   = None
    direccion:             Optional[str]   = None
    direccion_cliente:     Optional[str]   = None
    sucursal_id:           Optional[int]   = None
    sucursal:              Optional[str]   = None
    sucursal_nombre:       Optional[str]   = None
    tipo_servicio:         Optional[str]   = None
    tecnico:               Optional[str]   = None
    tecnico_nombre:        Optional[str]   = None
    marca:                 Optional[str]   = None
    modelo:                Optional[str]   = None
    ns:                    Optional[str]   = None
    serie:                 Optional[str]   = None
    ubicacion:             Optional[str]   = None
    alcance_max:           Optional[float] = None
    capacidad_maxima:      Optional[float] = None
    div_minima:            Optional[float] = None
    division_minima:       Optional[float] = None
    div_verificacion:      Optional[float] = None
    id_equipo:             Optional[str]   = None
    id_indicador:          Optional[str]   = None
    equipo_catalogo_id:    Optional[int]   = None
    tipo_instrumento:      Optional[str]   = None
    id_tipo_instrumento:   Optional[int]   = None
    numero_cca:            Optional[str]   = None
    numero_dve:            Optional[str]   = None
    holograma_anterior:    Optional[str]   = None
    holograma_actualizado: Optional[str]   = None
    valor_repetibilidad:   Optional[float] = None
    valor_excentricidad:   Optional[float] = None
    clase_exactitud_codigo: Optional[str]  = None
    observaciones:         Optional[str]   = None
    aplica_excentricidad:  Optional[bool]  = True
    motivo_no_excentricidad: Optional[str] = None
    excentricidad_icono: Optional[str] = None
    excentricidad_otro_especificacion: Optional[str] = None
    num_celdas_camionera:  Optional[int]   = 0
    secciones_camionera:   Optional[int]   = 0
    filas_excentricidad:   Optional[int]   = 5
    puntos_excentricidad:  Optional[int]   = 5
    puntos_exactitud:      Optional[int]   = 5
    pts_exactitud:         Optional[int]   = 5
    geometria_puntos:      Optional[str]   = None
    geometria_plataforma:  Optional[str]   = None
    geometria_excentricidad: Optional[str] = None
    excentricidad_secciones: Optional[int] = None
    usa_sustitucion:       Optional[bool]  = False
    aplica_sustitucion:    Optional[bool]  = False
    aplica_cargas_sustitucion: Optional[bool] = False
    aplica_enlaces_sustitucion: Optional[bool] = False
    cantidad_enlaces:      Optional[int]   = None
    num_enlaces_sustitucion: Optional[int] = None
    num_enlaces:           Optional[int]   = None
    es_multi_intervalo:    Optional[bool]  = False
    intervalos:            Optional[List[dict]] = None
    intervalos_json:       Optional[Union[str, List[dict]]] = None
    inicial_calibrador:    Optional[str]   = None
    dve:                   Optional[str]   = None
    num_secciones:         Optional[int]   = 0
    instrumento_capacidad: Optional[str]   = None
    instrumento_division:  Optional[str]   = None
    datos_tecnicos_json:   Optional[str]   = '{}'
    cantidad_celdas:       Optional[int]   = 1
    celdas_json:           Optional[Union[str, List[Any]]] = None
    partidas:              Optional[Union[List[dict], List[Any], str, Any]] = None
    refacciones:           Optional[Union[List[dict], List[Any], str, Any]] = None
    items:                 Optional[Union[List[dict], List[Any], str, Any]] = None
    nombre_receptor:       Optional[str]   = None
    puesto_receptor:       Optional[str]   = None
    tipo_documento:        Optional[str]   = None
    orden_en_lote:         Optional[int]   = None
    pdf_url:               Optional[str]   = None
    # Campos Offline-First v2
    pdf_b64:               Optional[str]   = None   # PDF en Base64 subido por la tablet
    firma_tecnico_descargada: Optional[str] = None  # Firma del técnico para uso offline
    unidad_medida:         Optional[str]   = 'kg'   # kg / g / t / lb
    id_lote:               Optional[str]   = None   # Identificador del lote
    rango_lote:            Optional[str]   = None   # Rango legible del lote
    sync_check_status:     Optional[str]   = 'ASIGNADA' # ASIGNADA | RECIBIDA_TABLET | SUBIDA_SERVIDOR | AUDITADA_ADMIN
    fecha_descarga_tablet: Optional[datetime] = None
    fecha_subida_servidor: Optional[datetime] = None
    fecha_apertura_admin:  Optional[datetime] = None
    firma_tecnico:         Optional[str]   = None
    firma_cliente:         Optional[str]   = None
    firma_tecnico_b64:     Optional[str]   = None
    firma_cliente_b64:     Optional[str]   = None
    firma_cliente_nombre:  Optional[str]   = None
    nombre_ing:            Optional[str]   = None
    puesto_ing:            Optional[str]   = None
    dictamen:              Optional[str]   = None
    correo_cliente:        Optional[str]   = None
    email_enviado:         Optional[bool]  = False
    fecha_envio_email:     Optional[Union[datetime, str]] = None
    correo_enviado:        Optional[bool]  = False
    correo_destino:        Optional[str]   = None
    correo_cc:             Optional[str]   = None
    fecha_envio_correo:    Optional[str]   = None
    motivo_cancelacion:    Optional[str]   = None
    cancelada_por:         Optional[str]   = None
    fecha_cancelacion:     Optional[str]   = None
    motivo_no_utilizada:   Optional[str]   = None
    motivo_no_utilizada_por: Optional[str] = None
    motivo_no_utilizada_fecha: Optional[str] = None
    aviso_no_utilizada_enviado: Optional[bool] = False
    sin_correo_cliente:    Optional[bool]  = False
    motivo_sin_correo:     Optional[str]   = None
    pendiente_firma:       Optional[bool]  = False
    tecnico_recaba_firma_id: Optional[int] = None
    tecnico_recaba_firma_nombre: Optional[str] = None
    asignado_firma_por:    Optional[str]   = None
    fecha_asignacion_firma: Optional[str]  = None
    firma_recabada_por:    Optional[str]   = None
    tiene_pdf:             Optional[bool]  = None
    tiene_firma_tecnico:   Optional[bool]  = None
    tiene_firma_cliente:   Optional[bool]  = None
    es_entrenamiento:      Optional[bool]  = False
    creado_formato_at:     Optional[Union[datetime, str]] = None
    creado_por:            Optional[str]   = None
    firmado_at:            Optional[Union[datetime, str]] = None
    fecha_servicio:        Optional[str]   = None
    fecha_conclusion:      Optional[Union[datetime, str]] = None
    diferencia_dias_firma: Optional[int]   = None
    fecha_servicio_origen: Optional[str]   = None
    fecha_servicio_ajustada_por: Optional[str] = None
    pdf_version:           Optional[int]   = 1
    sync_version:          Optional[int]   = 1
    updated_at:            Optional[datetime] = None


class PushDetalle(BaseModel):
    """Detalle metrológico de una prueba (fila de la tabla)."""
    posicion_id:     int
    lectura_inicial: Optional[float] = None
    lectura_final:   Optional[float] = None
    valor_nominal:   Optional[float] = None


class PushPayload(BaseModel):
    """Payload de sincronización enviado por la tablet."""
    model_config = ConfigDict(extra="allow")

    folio_os:           str
    device_id:          str = Field(..., description="UUID único del dispositivo tablet")
    sync_version_base:  int = Field(..., description="sync_version que tenía la tablet al empezar a editar")

    # Datos editables en campo
    observaciones:      Optional[str] = None
    observaciones_tecnico: Optional[str] = None
    notas:              Optional[str] = None
    partidas:           Optional[Any] = None
    refacciones:        Optional[Any] = None
    items:              Optional[Any] = None
    nombre_receptor:    Optional[str] = None
    puesto_receptor:    Optional[str] = None
    valor_repetibilidad: Optional[float] = None
    valor_excentricidad: Optional[float] = None
    clase_exactitud_codigo: Optional[str] = None

    # Datos del equipo (pueden cambiar en campo)
    marca:              Optional[str] = None
    modelo:             Optional[str] = None
    ns:                 Optional[str] = None
    serie:              Optional[str] = None
    ubicacion:          Optional[str] = None
    id_equipo:          Optional[str] = None
    id_indicador:       Optional[str] = None
    no_identificacion:  Optional[str] = None
    unidad_medida:      Optional[str] = None   # kg / g / t / lb
    numero_cca:         Optional[str] = None
    cca:                Optional[str] = None
    numero_dve:         Optional[str] = None
    folio_dve:          Optional[str] = None
    holograma_anterior: Optional[str] = None
    holograma_actualizado: Optional[str] = None
    aplica_excentricidad: Optional[bool] = None
    motivo_no_excentricidad: Optional[str] = None
    excentricidad_icono: Optional[str] = None
    excentricidad_otro_especificacion: Optional[str] = None
    tipo_instrumento_otro: Optional[str] = None
    filas_excentricidad: Optional[int] = None
    puntos_excentricidad: Optional[int] = None
    puntos_exactitud: Optional[int] = None
    geometria_puntos: Optional[str] = None
    geometria_plataforma: Optional[str] = None
    geometria_excentricidad: Optional[str] = None
    excentricidad_secciones: Optional[int] = None
    num_secciones: Optional[int] = None
    secciones_camionera: Optional[int] = None
    parcial_instrumento: Optional[bool] = False

    # Vinculación a catálogo de sucursales (v13)
    sucursal_id:        Optional[int] = None
    equipo_catalogo_id: Optional[int] = None

    # Tablas de pruebas
    repetibilidad:  list[PushDetalle] = Field(default_factory=list)
    excentricidad:  list[PushDetalle] = Field(default_factory=list)
    exactitud:      list[PushDetalle] = Field(default_factory=list)
    datos_captura:  Optional[str] = None
    datos_tecnicos_json: Optional[Union[str, dict]] = None
    cantidad_celdas: Optional[int] = None
    celdas_json:    Optional[Union[str, List[dict]]] = None
    celdas:         Optional[List[dict]] = None
    usa_sustitucion: Optional[bool] = None
    aplica_sustitucion: Optional[bool] = None
    aplica_cargas_sustitucion: Optional[bool] = None
    aplica_enlaces_sustitucion: Optional[bool] = None
    cantidad_enlaces: Optional[int] = None
    num_enlaces_sustitucion: Optional[int] = None
    num_enlaces: Optional[int] = None
    factor_sustitucion: Optional[str] = None
    es_multi_intervalo: Optional[bool] = None
    intervalos:         Optional[List[dict]] = None
    intervalos_json:    Optional[Union[str, List[dict]]] = None
    capacidad_maxima: Optional[Union[float, int, str]] = None
    alcance_max:      Optional[Union[float, int, str]] = None
    division_minima:  Optional[Union[float, int, str]] = None
    div_minima:       Optional[Union[float, int, str]] = None
    tipo_instrumento: Optional[str] = None
    cliente:          Optional[str] = None
    area_cliente:     Optional[str] = None
    puesto_tecnico:   Optional[str] = None

    # Estado solicitado por la tablet
    nuevo_estado:   Optional[str] = None
    # Estatus legible (Proceso/Cerrado) y modalidad enviados explícitamente por la tablet
    estatus:        Optional[str] = None
    modalidad:      Optional[str] = None

    # Fecha real de ejecución y cierre en campo
    fecha:                    Optional[str] = None
    fecha_servicio:           Optional[str] = None
    fecha_conclusion:         Optional[str] = None
    fecha_servicio_origen:    Optional[str] = None
    fecha_cierre:             Optional[str] = None
    fecha_creacion_logistica: Optional[str] = None
    firmado_at:               Optional[str] = None

    # Offline-First v2: PDF + firmas digitales
    pdf_b64:              Optional[str] = None  # PDF completo en Base64
    firma_tecnico:        Optional[str] = None  # PNG firma técnico en Base64
    firma_cliente:        Optional[str] = None  # PNG firma cliente en Base64
    nombre_ing:           Optional[str] = None
    puesto_ing:           Optional[str] = None
    firma_cliente_nombre: Optional[str] = None
    dictamen:             Optional[str] = None
    correo_cliente:       Optional[str] = None
    email_enviado:        Optional[bool] = None
    fecha_envio_email:    Optional[Union[datetime, str]] = None
    correo_enviado:       Optional[bool] = None
    correo_destino:       Optional[str] = None
    correo_cc:            Optional[str] = None
    fecha_envio_correo:   Optional[Union[datetime, str]] = None
    motivo_cancelacion:   Optional[str] = None
    cancelada_por:        Optional[str] = None
    fecha_cancelacion:    Optional[str] = None
    motivo_no_utilizada:  Optional[str] = None
    motivo_no_utilizada_por: Optional[str] = None
    motivo_no_utilizada_fecha: Optional[str] = None
    aviso_no_utilizada_enviado: Optional[bool] = None
    sin_correo_cliente:   Optional[bool] = None
    motivo_sin_correo:    Optional[str] = None
    pendiente_firma:      Optional[bool] = None
    firma_recabada_por:   Optional[str] = None
    tecnico_responsable_original: Optional[str] = None
    es_entrenamiento:     Optional[bool] = None


class PushResponse(BaseModel):
    ok:             bool = True
    folio_os:       str
    sync_version:   int
    estado:         str
    conflicto:      bool = False
    firma_guardada: bool = False
    mensaje:        str  = "Sincronización exitosa"


class FirmasPayload(BaseModel):
    firma_tecnico_png:    Optional[str] = None
    firma_cliente_png:    Optional[str] = None
    firma_tecnico:        Optional[str] = None
    firma_cliente:        Optional[str] = None
    nombre_ing:           Optional[str] = None
    puesto_ing:           Optional[str] = None
    firma_cliente_nombre: Optional[str] = None
    correo_cliente:       Optional[str] = None
    firmado_at:           Optional[str] = None

    @field_validator("firma_tecnico_png", "firma_cliente_png", "firma_tecnico", "firma_cliente", mode="before")
    @classmethod
    def validate_base64_size(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return v
        raw_size = len(v) * 3 // 4
        if raw_size > settings.FIRMA_MAX_SIZE_BYTES:
            raise ValueError(
                f"Firma demasiado grande: {raw_size} bytes "
                f"(máximo: {settings.FIRMA_MAX_SIZE_BYTES} bytes)"
            )
        return v


class FolioLockResponse(BaseModel):
    folio:      str
    tipo:       str
    reservado:  bool = True


# Reconstrucción explícita de modelos para resolver TypeAdapter y forward references en Pydantic v2
OSResumen.model_rebuild()
OSCompleta.model_rebuild()
PushDetalle.model_rebuild()
PushPayload.model_rebuild()
PushResponse.model_rebuild()
FirmasPayload.model_rebuild()
FolioLockResponse.model_rebuild()


# ── Endpoints ─────────────────────────────────────────────────────────────────

# Supervisores de calibración autorizados a consultar el repositorio global
# (solo lectura). Alan Guevara = cat_tecnicos.id 8 / usuario Daikki19.
_SUPERVISORES_CALIBRACION_IDS       = {8}
_SUPERVISORES_CALIBRACION_USERNAMES = {"daikki19", "ivancolin1207"}


@router.get(
    "/calibraciones-consulta",
    summary = "Repositorio de calibraciones concluidas (solo lectura, supervisión metrológica)",
)
async def calibraciones_consulta(
    db           = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> list[dict]:
    """
    Devuelve las OS concluidas cuyo tipo de servicio contiene 'Calibración' o 'Ajuste',
    de TODOS los técnicos, con el nombre del técnico ejecutor y si tienen PDF.
    Solo metadatos de consulta: no incluye mediciones, firmas ni PDF en Base64.
    """
    import unicodedata
    from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
    await _ensure_email_columns(db)
    role = "".join(
        c for c in unicodedata.normalize("NFKD", str(current_user.get("role", "")))
        if not unicodedata.combining(c)
    ).lower()
    username = str(current_user.get("username", "")).strip().lower()
    try:
        id_tec = int(current_user.get("id_tecnico") or 0)
    except (TypeError, ValueError):
        id_tec = 0

    autorizado = (
        "admin" in role
        or username in _SUPERVISORES_CALIBRACION_USERNAMES
        or id_tec in _SUPERVISORES_CALIBRACION_IDS
    )
    if not autorizado:
        raise HTTPException(
            status_code = status.HTTP_403_FORBIDDEN,
            detail      = "No autorizado para consultar el repositorio de calibraciones",
        )

    tipo_expr = _TIPO_SERVICIO_SQL
    try:
        rows = await db.fetch(
            """
            SELECT DISTINCT ON (os.folio_os)
                os.folio_os,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                CASE
                    WHEN COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL
                     AND COALESCE(os.fecha_servicio, os.fecha::date) IS NOT NULL
                    THEN GREATEST(0, (COALESCE(os.fecha_conclusion, os.firmado_at)::date - COALESCE(os.fecha_servicio, os.fecha::date)))
                    ELSE NULL
                END AS diferencia_dias_firma,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                COALESCE(cl.razon_social, os.cliente, '')        AS cliente,
                COALESCE(suc.nombre_sucursal, '')                AS sucursal,
                os.id_tecnico,
                COALESCE(tc.nombre_completo, '')                 AS tecnico,
                """ + tipo_expr + """                            AS tipo_servicio,
                COALESCE(os.estado, '')                          AS estado,
                COALESCE(os.estatus, '')                         AS estatus,
                COALESCE(os.modalidad, '')                       AS modalidad,
                COALESCE(os.marca, '')                           AS marca,
                COALESCE(os.modelo, '')                          AS modelo,
                COALESCE(os.ns, '')                              AS ns,
                COALESCE(os.ns, '')                              AS serie,
                COALESCE(os.id_equipo::text, '')                 AS id_equipo,
                COALESCE(os.id_equipo::text, '')                 AS id_indicador,
                COALESCE(os.ubicacion, '')                       AS ubicacion,
                COALESCE(os.numero_cca, '')                      AS numero_cca,
                COALESCE(os.numero_dve, '')                      AS numero_dve,
                COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS correo_enviado,
                COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_destino,
                COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx') AS correo_cc,
                COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
                (COALESCE(os.pdf_generado, FALSE)
                   OR COALESCE(os.pdf_url, '') <> ''
                   OR COALESCE(os.pdf_path, '') <> '')           AS tiene_pdf,
                COALESCE(os.updated_at, NOW())::text             AS updated_at
            FROM ordenes_servicio os
            LEFT JOIN cat_clientes       cl  ON os.id_cliente       = cl.id
            LEFT JOIN cliente_sucursales suc ON os.sucursal_id      = suc.id
            LEFT JOIN cat_tecnicos       tc  ON os.id_tecnico       = tc.id
            LEFT JOIN cat_tipo_servicio  ts  ON os.id_tipo_servicio = ts.id
            WHERE (
                    UPPER(TRIM(COALESCE(os.estado, ''))) IN
                        ('CERRADO','CERRADA','COMPLETADA','COMPLETADO','COMPLETADA_DIGITAL',
                         'COMPLETADA_FISICA','ESCANEADA','FIRMADA')
                 OR UPPER(TRIM(COALESCE(os.estatus, ''))) IN ('CERRADO','CERRADA','COMPLETADO','COMPLETADA')
              )
              AND LOWER(""" + tipo_expr + """) LIKE '%%calibraci%%'
              AND COALESCE(os.es_entrenamiento, FALSE) = FALSE
              AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'
            ORDER BY os.folio_os, os.updated_at DESC NULLS LAST
            """.replace("%%", "%"),
        )
        data = []
        for r in rows:
            dr = dict(r)
            dr["fecha_envio_correo"] = formatear_fecha_hora_mexico(dr.get("fecha_envio_email")) or None
            data.append(dr)
        data.sort(key=lambda r: (r.get("fecha") or "", r.get("folio_os") or ""), reverse=True)
        logger.info("[CALIBRACIONES CONSULTA] user=%s id_tec=%s → %d registros", username, id_tec, len(data))
        return data
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SYNC ERROR] Falla en calibraciones_consulta: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error en servidor al consultar calibraciones: {str(e)}",
        )


@router.get("", response_model=list[OSCompleta], summary="Sincronización de OS (alias de /pull)", tags=["Sincronización Offline"])
@router.get("/", response_model=list[OSCompleta], include_in_schema=False)
@router.get(
    "/pull",
    response_model = list[OSCompleta],
    summary        = "Descargar OS asignadas al técnico o todas las recientes para Admin",
)
async def sync_pull(
    q: Optional[str] = Query(
        default = None,
        description = "Búsqueda directa en servidor por folio, cliente, marca, modelo, serie, ID, CCA o DVE.",
    ),
    since: Optional[Union[datetime, str]] = Query(
        default = None,
        description = "Timestamp del último sync exitoso (ISO 8601).",
    ),
    tecnico_id: Optional[str] = Query(None, description="ID numérico del técnico (opcional)"),
    tecnico_nombre: Optional[str] = Query(None, description="Nombre o filtro de técnico (opcional)"),
    updated_after: Optional[str] = Query(None, description="Alias de since (opcional)"),
    limit: Optional[int] = Query(None, ge=1, le=2000, description="Límite máximo de registros"),
    db          = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Descarga de Órdenes de Servicio para Android / sincronización Offline-First:
    - Admin / Jefe / Gerente / Superadmin / Logística / Recepción: recibe TODAS las órdenes recientes
      de todos los técnicos ordenadas por fecha DESC, id DESC (sin filtrar por tecnico_id).
    - Técnico de campo: recibe únicamente sus órdenes asignadas (os.id_tecnico).
    - Parámetro opcional ?q= permite búsqueda directa en PostgreSQL sin restricción de since.
    """
    import unicodedata
    from datetime import timedelta
    from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
    await _ensure_email_columns(db)

    from pesa_api.core.security import es_admin, tiene_visibilidad_global

    id_tecnico = current_user.get("id_tecnico") or current_user.get("id")
    is_admin = es_admin(current_user) or tiene_visibilidad_global(current_user)

    q_clean = str(q).strip() if q and str(q).strip() else None

    # [FIX-422] Parseo tolerante de since / updated_after (ignorado cuando se busca con ?q=)
    raw_date = None if q_clean else (updated_after or since)
    since_dt: Optional[datetime] = None
    if raw_date is not None:
        if isinstance(raw_date, datetime):
            since_dt = raw_date
        elif isinstance(raw_date, str) and raw_date.strip():
            try:
                clean_s = raw_date.strip().replace("Z", "+00:00")
                since_dt = datetime.fromisoformat(clean_s)
            except Exception:
                try:
                    from email.utils import parsedate_to_datetime
                    since_dt = parsedate_to_datetime(raw_date.strip())
                except Exception:
                    logger.warning("[SYNC PULL] Fecha since no reconocible '%s', ignorando filtro temporal", raw_date)
                    since_dt = None

    if since_dt is not None and since_dt.tzinfo is not None:
        since_dt = since_dt.astimezone(timezone.utc).replace(tzinfo=None)
    # Margen de seguridad de 12h para absorber diferencias entre relojes naive UTC-6 (Windows) y UTC (Render)
    since_safe = (since_dt - timedelta(hours=12)) if (since_dt and since_dt.year > 2000) else None

    effective_limit = int(limit) if (limit and limit > 0) else int(settings.SYNC_MAX_BATCH_SIZE)

    _SELECT_INNER = """
        SELECT DISTINCT ON (os.folio_os)
            os.id,
            os.fecha AS _fecha_sort,
            os.folio_os,
            COALESCE(os.tipo_documento, 'OS') AS tipo_documento,
            os.id_tecnico,
            os.id_cliente,
            os.sucursal_id,
            COALESCE(os.estado,    'PROCESO') AS estado,
            COALESCE(os.estatus, os.estado, 'Proceso') AS estatus,
            (COALESCE(os.has_pdf, FALSE)
               OR COALESCE(os.pdf_generado, FALSE)
               OR os.pdf_b64 IS NOT NULL
               OR os.pdf_base64 IS NOT NULL
               OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '' AND os.pdf_url NOT LIKE '%/api/v1/os/%')
               OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '' AND os.pdf_path NOT LIKE '%.tmp%')) AS has_pdf,
            (COALESCE(os.has_pdf, FALSE)
               OR COALESCE(os.pdf_generado, FALSE)
               OR os.pdf_b64 IS NOT NULL
               OR os.pdf_base64 IS NOT NULL
               OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '' AND os.pdf_url NOT LIKE '%/api/v1/os/%')
               OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '' AND os.pdf_path NOT LIKE '%.tmp%')) AS tiene_pdf,
            COALESCE(os.modalidad, 'DIGITAL') AS modalidad,
            os.fecha::text AS fecha,
            os.observaciones,
            COALESCE(os.marca,    '') AS marca,
            COALESCE(os.modelo,   '') AS modelo,
            COALESCE(os.ns,       '') AS ns,
            COALESCE(os.ns,       '') AS serie,
            COALESCE(os.ubicacion,'') AS ubicacion,
            os.alcance_max,
            os.alcance_max AS capacidad_maxima,
            os.div_minima,
            os.div_minima AS division_minima,
            os.div_verificacion,
            COALESCE(os.id_equipo::text, '') AS id_equipo,
            COALESCE(os.id_equipo::text, '') AS id_indicador,
            COALESCE(os.numero_cca, '') AS numero_cca,
            COALESCE(os.numero_dve, '') AS numero_dve,
            os.holograma_anterior,
            os.holograma_actualizado,
            os.valor_repetibilidad, os.valor_excentricidad,
            COALESCE(os.aplica_excentricidad, true)  AS aplica_excentricidad,
            COALESCE(os.motivo_no_excentricidad, '') AS motivo_no_excentricidad,
            COALESCE(os.secciones_camionera,   0)    AS num_celdas_camionera,
            COALESCE(os.secciones_camionera,   0)    AS secciones_camionera,
            COALESCE(os.filas_excentricidad,   5)    AS filas_excentricidad,
            COALESCE(os.puntos_excentricidad, os.filas_excentricidad, 5) AS puntos_excentricidad,
            COALESCE(os.puntos_exactitud,      5)    AS puntos_exactitud,
            COALESCE(os.geometria_puntos,     '')    AS geometria_puntos,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS usa_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_cargas_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_enlaces_sustitucion,
            os.cantidad_enlaces                      AS cantidad_enlaces,
            COALESCE(os.es_multi_intervalo, FALSE)   AS es_multi_intervalo,
            COALESCE(os.intervalos_json, '')         AS intervalos_json,
            COALESCE(os.num_secciones,         0)    AS num_secciones,
            COALESCE(os.instrumento_capacidad, '')   AS instrumento_capacidad,
            COALESCE(os.instrumento_division,  '')   AS instrumento_division,
            COALESCE(os.datos_tecnicos_json,   '{}') AS datos_tecnicos_json,
            COALESCE(os.cantidad_celdas,       1)    AS cantidad_celdas,
            os.celdas_json                           AS celdas_json,
            os.id_tipo_instrumento,
            COALESCE(os.sync_version, 1)            AS sync_version,
            COALESCE(os.updated_at, NOW())          AS updated_at,
            COALESCE(os.id_lote, '')                AS id_lote,
            COALESCE(os.rango_lote, '')             AS rango_lote,
            os.orden_en_lote                        AS orden_en_lote,
            COALESCE(
                cl.razon_social,
                NULLIF(TRIM(os.cliente), ''),
                CASE WHEN os.folio_os ~* '^(ENT-)?(OSOCC|OSOI|OSOCS)-' THEN COALESCE(NULLIF(TRIM(os.ubicacion), ''), 'Stock / Taller Básculas PESA') ELSE '' END
            ) AS cliente,
            COALESCE(
                cl.razon_social,
                NULLIF(TRIM(os.cliente), ''),
                CASE WHEN os.folio_os ~* '^(ENT-)?(OSOCC|OSOI|OSOCS)-' THEN COALESCE(NULLIF(TRIM(os.ubicacion), ''), 'Stock / Taller Básculas PESA') ELSE '' END
            ) AS cliente_nombre,
            COALESCE(suc.direccion, cl.direccion, '') AS direccion,
            COALESCE(suc.direccion, cl.direccion, '') AS direccion_cliente,
            COALESCE(suc.nombre_sucursal, '') AS sucursal,
            COALESCE(suc.nombre_sucursal, '') AS sucursal_nombre,
            """ + _TIPO_SERVICIO_SQL + """ AS tipo_servicio,
            COALESCE(tc.nombre_completo, '') AS tecnico,
            COALESCE(tc.nombre_completo, '') AS tecnico_nombre,
            ce.codigo                        AS clase_exactitud_codigo,
            COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre, '') AS tipo_instrumento,
            NULL::text                       AS pdf_b64,
            NULL::text                       AS firma_tecnico_descargada,
            -- Proyección ligera (v4.0.7): NO enviar blobs Base64 de firmas en listados masivos.
            -- Solo se incluye firma_tecnico del responsable cuando la orden está PENDIENTE_FIRMA
            -- para que el técnico que recaba firma del cliente tenga la firma original offline.
            CASE
                WHEN COALESCE(os.pendiente_firma, FALSE) IS TRUE
                  OR UPPER(TRIM(COALESCE(os.estado, ''))) = 'PENDIENTE_FIRMA'
                  OR UPPER(TRIM(COALESCE(os.estatus, ''))) IN ('PENDIENTE_FIRMA', 'PENDIENTE DE FIRMA')
                THEN COALESCE(NULLIF(os.firma_tecnico, ''), NULLIF(os.firma_tecnico_b64, ''), tc.firma_digital, '')
                ELSE NULL
            END                              AS firma_tecnico,
            NULL::text                       AS firma_cliente,
            NULL::text                       AS firma_tecnico_b64,
            NULL::text                       AS firma_cliente_b64,
            (os.firma_tecnico IS NOT NULL OR os.firma_tecnico_b64 IS NOT NULL) AS tiene_firma_tecnico,
            (os.firma_cliente IS NOT NULL OR os.firma_cliente_b64 IS NOT NULL) AS tiene_firma_cliente,
            COALESCE(os.nombre_ing, os.firma_cliente_nombre, '') AS nombre_ing,
            COALESCE(os.puesto_ing, '') AS puesto_ing,
            COALESCE(os.firma_cliente_nombre, os.nombre_ing, '') AS firma_cliente_nombre,
            COALESCE(os.dictamen, '') AS dictamen,
            COALESCE(NULLIF(TRIM(os.unidad_medida), ''), 'kg') AS unidad_medida,
            COALESCE(os.sync_check_status, 'ASIGNADA') AS sync_check_status,
            os.fecha_descarga_tablet,
            os.fecha_subida_servidor,
            os.fecha_apertura_admin,
            (COALESCE(os.has_pdf, FALSE)
               OR COALESCE(os.pdf_generado, FALSE)
               OR os.pdf_b64 IS NOT NULL
               OR os.pdf_base64 IS NOT NULL
               OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '' AND os.pdf_url NOT LIKE '%/api/v1/os/%')) AS has_pdf_db,
            COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
            COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_destino,
            CASE
                WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                  OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%'
                THEN COALESCE(os.correo_cc, '')
                ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
            END AS correo_cc,
            (COALESCE(os.es_entrenamiento, FALSE)
              OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%') AS es_entrenamiento,
            COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS email_enviado,
            COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS correo_enviado,
            COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
            COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_correo_raw,
            COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
            COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_no_utilizada,
            COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
            COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS motivo_no_utilizada_por,
            COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS fecha_cancelacion,
            COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS motivo_no_utilizada_fecha,
            COALESCE(os.aviso_no_utilizada_enviado, FALSE) AS aviso_no_utilizada_enviado,
            COALESCE(os.sin_correo_cliente, FALSE) AS sin_correo_cliente,
            COALESCE(os.motivo_sin_correo, '') AS motivo_sin_correo,
            COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
            os.tecnico_recaba_firma_id,
            COALESCE(os.tecnico_recaba_firma_nombre, '') AS tecnico_recaba_firma_nombre,
            COALESCE(os.asignado_firma_por, '') AS asignado_firma_por,
            os.fecha_asignacion_firma::text AS fecha_asignacion_firma,
            COALESCE(os.firma_recabada_por, '') AS firma_recabada_por,
            COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
            COALESCE(os.creado_por, '') AS creado_por,
            os.firmado_at::text AS firmado_at,
            COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
            COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
            CASE
                WHEN COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL
                 AND COALESCE(os.fecha_servicio, os.fecha::date) IS NOT NULL
                THEN GREATEST(0, (COALESCE(os.fecha_conclusion, os.firmado_at)::date - COALESCE(os.fecha_servicio, os.fecha::date)))
                ELSE NULL
            END AS diferencia_dias_firma,
            COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
            NULLIF(TRIM(COALESCE(os.fecha_servicio_ajustada_por, '')), '') AS fecha_servicio_ajustada_por,
            COALESCE(os.pdf_version, 1) AS pdf_version,
            CASE
                WHEN COALESCE(os.has_pdf, FALSE)
                  OR COALESCE(os.pdf_generado, FALSE)
                  OR os.pdf_b64 IS NOT NULL
                  OR os.pdf_base64 IS NOT NULL
                  OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '' AND os.pdf_url NOT LIKE '%/api/v1/os/%')
                  OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '' AND os.pdf_path NOT LIKE '%.tmp%')
                THEN '/api/v1/os/' || os.folio_os || '/pdf'
                ELSE NULL
            END AS pdf_url
        FROM ordenes_servicio os
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social, direccion FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
        LEFT JOIN cat_tipo_servicio    ts ON os.id_tipo_servicio    = ts.id
        LEFT JOIN cat_tecnicos         tc ON os.id_tecnico          = tc.id
        LEFT JOIN cat_clase_exactitud  ce ON os.id_clase_exactitud  = ce.id
        LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) suc ON os.sucursal_id = suc.id
    """

    def _build_q_clause(param_index: int) -> str:
        return (
            f"("
            f"os.folio_os ILIKE ${param_index} "
            f"OR COALESCE(cl.razon_social, '') ILIKE ${param_index} "
            f"OR COALESCE(os.cliente, '') ILIKE ${param_index} "
            f"OR COALESCE(suc.nombre_sucursal, '') ILIKE ${param_index} "
            f"OR COALESCE(suc.direccion, '') ILIKE ${param_index} "
            f"OR COALESCE(tc.nombre_completo, '') ILIKE ${param_index} "
            f"OR COALESCE(os.marca, '') ILIKE ${param_index} "
            f"OR COALESCE(os.modelo, '') ILIKE ${param_index} "
            f"OR COALESCE(os.ns, '') ILIKE ${param_index} "
            f"OR COALESCE(os.id_equipo::text, '') ILIKE ${param_index} "
            f"OR COALESCE(os.indicador_id, '') ILIKE ${param_index} "
            f"OR COALESCE(os.ubicacion, '') ILIKE ${param_index} "
            f"OR COALESCE(os.numero_cca, '') ILIKE ${param_index} "
            f"OR COALESCE(os.numero_dve, '') ILIKE ${param_index} "
            f"OR COALESCE(os.id_lote, '') ILIKE ${param_index} "
            f"OR COALESCE(os.datos_tecnicos_json, '') ILIKE ${param_index}"
            f")"
        )

    param_tecnico_id: Optional[int] = None
    if tecnico_id is not None and str(tecnico_id).strip().isdigit():
        param_tecnico_id = int(str(tecnico_id).strip())

    param_tecnico_nombre: Optional[str] = None
    if tecnico_nombre is not None and str(tecnico_nombre).strip():
        param_tecnico_nombre = str(tecnico_nombre).strip()

    try:
        from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
        await _ensure_email_columns(db)
        if is_admin:
            where_admin = [
                "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
                "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
            ]
            params_admin: list = []

            if param_tecnico_nombre:
                params_admin.append(f"%{param_tecnico_nombre.lower()}%")
                idx = len(params_admin)
                where_admin.append(f"(LOWER(tc.nombre_completo) LIKE ${idx} OR LOWER(tc.usuario) LIKE ${idx} OR LOWER(COALESCE(os.cliente, '')) LIKE ${idx})")
            elif param_tecnico_id:
                params_admin.append(param_tecnico_id)
                idx = len(params_admin)
                where_admin.append(f"os.id_tecnico = ${idx}")

            if q_clean:
                params_admin.append(f"%{q_clean}%")
                where_admin.append(_build_q_clause(len(params_admin)))
            elif since_safe is not None:
                params_admin.append(since_safe)
                idx = len(params_admin)
                where_admin.append(f"(os.updated_at >= ${idx}::timestamp OR os.created_at >= ${idx}::timestamp)")

            params_admin.append(effective_limit)
            query_sql = f"""
                SELECT * FROM (
                    {_SELECT_INNER}
                    WHERE {" AND ".join(where_admin)}
                    ORDER BY os.folio_os, os.id DESC
                ) AS dedup_os
                ORDER BY dedup_os._fecha_sort DESC NULLS LAST, dedup_os.id DESC
                LIMIT ${len(params_admin)}
            """
            rows = await db.fetch(query_sql, *params_admin)
            _rol_log = current_user.get("role") or current_user.get("rol") or "admin"
            logger.info(
                "Sync PULL [ADMIN %s (rol=%s, q=%r)]: %d OS ordenadas por fecha DESC, id DESC",
                current_user.get("username"), _rol_log, q_clean, len(rows),
            )
        else:
            username_jwt = str(current_user.get("username") or "").strip()
            nombre_jwt   = str(current_user.get("nombre_completo") or current_user.get("nombre") or username_jwt).strip()

            if param_tecnico_id and id_tecnico and int(id_tecnico) != param_tecnico_id:
                logger.warning(
                    "[SYNC PULL] Técnico %s pidió tecnico_id=%s ajeno — ignorado.",
                    username_jwt, param_tecnico_id,
                )

            if not id_tecnico and username_jwt:
                tec_lookup = await db.fetchrow(
                    "SELECT id, nombre_completo FROM cat_tecnicos WHERE LOWER(TRIM(usuario)) = LOWER(TRIM($1)) LIMIT 1",
                    username_jwt,
                )
                if tec_lookup:
                    id_tecnico = int(tec_lookup["id"])
                    if not nombre_jwt:
                        nombre_jwt = str(tec_lookup["nombre_completo"] or "")

            if not id_tecnico:
                logger.warning("[SYNC PULL] Usuario %s no tiene id_tecnico asociado — retornando 0 órdenes.", username_jwt)
                return []

            where_clauses = [
                "(os.id_tecnico = $1 OR os.tecnico_recaba_firma_id = $1)",
                "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
                "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
            ]
            params: list = [int(id_tecnico)]

            if q_clean:
                params.append(f"%{q_clean}%")
                where_clauses.append(_build_q_clause(len(params)))
            elif since_safe is not None:
                params.append(since_safe)
                idx = len(params)
                where_clauses.append(f"(os.updated_at >= ${idx}::timestamp OR os.created_at >= ${idx}::timestamp)")

            params.append(effective_limit)
            query_sql = f"""
                SELECT * FROM (
                    {_SELECT_INNER}
                    WHERE {" AND ".join(where_clauses)}
                    ORDER BY os.folio_os, os.id DESC
                ) AS dedup_os
                ORDER BY dedup_os._fecha_sort DESC NULLS LAST, dedup_os.id DESC
                LIMIT ${len(params)}
            """

            rows = await db.fetch(query_sql, *params)
            logger.info(
                "Sync PULL [TECNICO id=%s user=%s q=%r]: %d OS encontradas",
                id_tecnico, username_jwt, q_clean, len(rows),
            )

        # ── Trazabilidad Estado 2: Doble palomita gris (Recibida en Tablet) ──────
        pulled_folios = [r["folio_os"] for r in rows if r.get("folio_os")]
        if not is_admin and pulled_folios:
            try:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET sync_check_status = 'RECIBIDA_TABLET',
                        fecha_descarga_tablet = COALESCE(fecha_descarga_tablet, NOW())
                    WHERE folio_os = ANY($1)
                      AND (sync_check_status IS NULL OR sync_check_status = 'ASIGNADA')
                    """,
                    pulled_folios,
                )
                logger.info(
                    "[SYNC PULL] %d OS marcadas como RECIBIDA_TABLET para usuario %s",
                    len(pulled_folios), username_jwt,
                )
            except Exception as e_pull_tr:
                logger.warning("[SYNC PULL] Error actualizando trazabilidad RECIBIDA_TABLET: %s", e_pull_tr)

        upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
        resultado = []
        for r in rows:
            try:
                d = dict(r)
                d.pop("_fecha_sort", None)
                folio = (d.get("folio_os") or "").strip()

                # Comprobar si realmente existe un archivo binario vigente en BD o en disco del servidor.
                # Si la orden fue reabierta con Rehacer (EN_PROCESO/PROCESO) y la BD ya no tiene PDF,
                # jamás usar un archivo huérfano en disco para marcarla con PDF vigente.
                _est_check = str(d.get("estatus") or d.get("estado") or "").strip().upper()
                _es_abierta = _est_check in ("EN_PROCESO", "EN PROCESO", "PROCESO", "PENDIENTE", "ASIGNADA")
                _tiene_pdf_bd = bool(
                    d.get("has_pdf_db") or
                    (d.get("pdf_b64") and len(str(d["pdf_b64"]).strip()) > 100)
                )
                _folio_fs_chk = sanitizar_folio_archivo(folio)
                has_pdf_binary = bool(
                    _tiene_pdf_bd or
                    (
                        not _es_abierta
                        and folio
                        and (
                            os.path.exists(os.path.join(upload_dir, f"{_folio_fs_chk}.pdf"))
                            or os.path.exists(os.path.join(upload_dir, f"{folio}.pdf"))
                        )
                    )
                )

                # Comprobar si cuenta con captura finalizada (firmas, dictamen, pruebas metrologicas, o datos tecnicos)
                has_capture = bool(
                    d.get("tiene_firma_tecnico") or
                    d.get("tiene_firma_cliente") or
                    d.get("pendiente_firma") or
                    (d.get("firma_tecnico") and len(str(d["firma_tecnico"]).strip()) > 20) or
                    (d.get("valor_repetibilidad") is not None) or
                    (d.get("valor_excentricidad") is not None) or
                    (d.get("dictamen") and str(d["dictamen"]).strip().upper() not in ("", "PENDIENTE")) or
                    (d.get("datos_tecnicos_json") and str(d["datos_tecnicos_json"]).strip() not in ("{}", "null", ""))
                )

                tiene_terminacion_real = has_pdf_binary or has_capture

                # Regla Estricta: Si no existe binario en disco ni BD, has_pdf es False y pdf_url es None
                if has_pdf_binary:
                    d["has_pdf"] = True
                    d["tiene_pdf"] = True
                    d["pdf_url"] = f"/api/v1/os/{folio}/pdf"
                else:
                    d["has_pdf"] = False
                    d["tiene_pdf"] = False
                    d["pdf_url"] = None

                # Si no se ha capturado en campo ni existe PDF generado, su estatus debe ser 'Asignada' o 'En Proceso'
                # (respetando estrictamente órdenes CANCELADA y PENDIENTE_FIRMA)
                estatus_actual = str(d.get("estatus") or d.get("estado") or "").strip().upper()
                estado_actual_col = str(d.get("estado") or "").strip().upper()
                if estatus_actual in ("CANCELADA", "CANCELADO") or estado_actual_col in ("CANCELADA", "CANCELADO"):
                    d["estatus"] = "CANCELADA"
                    d["estado"] = "CANCELADA"
                elif d.get("pendiente_firma") or estado_actual_col == "PENDIENTE_FIRMA" or estatus_actual in ("PENDIENTE_FIRMA", "PENDIENTE DE FIRMA"):
                    d["pendiente_firma"] = True
                    d["estado"] = "PENDIENTE_FIRMA"
                    d["estatus"] = "Pendiente de Firma"
                elif not tiene_terminacion_real:
                    if estatus_actual in ("CERRADO", "CERRADA", "COMPLETADO", "COMPLETADA", "COMPLETADA_DIGITAL", "COMPLETADA_FISICA", "FIRMADA", "ESCANEADA"):
                        d["estatus"] = "Asignada"
                        d["estado"] = "PROCESO"
                        if d.get("sync_check_status") in ("ENVIADA", "SUBIDA_SERVIDOR"):
                            d["sync_check_status"] = "ASIGNADA"

                if not is_admin and d.get("sync_check_status") == "ASIGNADA":
                    d["sync_check_status"] = "RECIBIDA_TABLET"
                d.pop("has_pdf_db", None)

                # Extraer partidas/refacciones y campos de instrumento de datos_tecnicos_json para entrega directa a la tablet
                raw_dt = d.get("datos_tecnicos_json")
                partidas_list = None
                if raw_dt:
                    try:
                        dt_obj = json.loads(raw_dt) if isinstance(raw_dt, str) else raw_dt
                        if isinstance(dt_obj, dict):
                            partidas_list = dt_obj.get("partidas") or dt_obj.get("refacciones") or dt_obj.get("items")
                            if not d.get("tipo_instrumento") and dt_obj.get("tipo_instrumento"):
                                d["tipo_instrumento"] = str(dt_obj.get("tipo_instrumento"))
                            if dt_obj.get("aplica_excentricidad") is not None:
                                d["aplica_excentricidad"] = bool(dt_obj.get("aplica_excentricidad"))
                            for str_key in (
                                "marca", "modelo", "ns", "serie", "ubicacion", "id_equipo",
                                "numero_cca", "numero_dve", "motivo_no_excentricidad",
                                "excentricidad_icono", "excentricidad_otro_especificacion",
                            ):
                                if not d.get(str_key) and dt_obj.get(str_key):
                                    d[str_key] = str(dt_obj.get(str_key))
                            if not d.get("id_equipo") and dt_obj.get("id_indicador"):
                                d["id_equipo"] = str(dt_obj.get("id_indicador"))
                            if not d.get("id_indicador") and d.get("id_equipo"):
                                d["id_indicador"] = str(d.get("id_equipo"))
                            if not d.get("numero_cca") and dt_obj.get("cca"):
                                d["numero_cca"] = str(dt_obj.get("cca"))
                            if not d.get("numero_dve") and dt_obj.get("folio_dve"):
                                d["numero_dve"] = str(dt_obj.get("folio_dve"))
                            if not d.get("motivo_no_excentricidad"):
                                _m_no = dt_obj.get("motivo_no_excentricidad") or dt_obj.get("motivo_no_aplica") or dt_obj.get("tipo_no_apto")
                                if _m_no:
                                    d["motivo_no_excentricidad"] = str(_m_no)
                            _p_exc = dt_obj.get("puntos_excentricidad") or dt_obj.get("filas_excentricidad") or dt_obj.get("puntos_apoyo")
                            if _p_exc is not None:
                                try:
                                    d["puntos_excentricidad"] = int(_p_exc)
                                    d["filas_excentricidad"] = int(_p_exc)
                                except Exception:
                                    pass
                            _p_exa = dt_obj.get("puntos_exactitud") or dt_obj.get("pts_exactitud") or dt_obj.get("filas_exactitud")
                            if _p_exa is not None:
                                try:
                                    d["puntos_exactitud"] = int(_p_exa)
                                    d["pts_exactitud"] = int(_p_exa)
                                except Exception:
                                    pass
                            _geo_v = (
                                dt_obj.get("geometria_excentricidad")
                                or dt_obj.get("geometria_plataforma")
                                or dt_obj.get("geometria_puntos")
                                or d.get("geometria_excentricidad")
                                or d.get("geometria_plataforma")
                                or d.get("geometria_puntos")
                            )
                            if _geo_v:
                                d["geometria_puntos"] = str(_geo_v)
                                d["geometria_plataforma"] = str(_geo_v)
                                d["geometria_excentricidad"] = str(_geo_v)
                            _n_sec_pull = None
                            for _sk_p in (
                                dt_obj.get("excentricidad_secciones"),
                                dt_obj.get("num_secciones"),
                                dt_obj.get("secciones_camionera"),
                                d.get("excentricidad_secciones"),
                                d.get("num_secciones"),
                                d.get("secciones_camionera"),
                            ):
                                try:
                                    _iv_s = int(_sk_p or 0)
                                    if _iv_s >= 2:
                                        _n_sec_pull = _iv_s
                                        break
                                except Exception:
                                    pass
                            if _n_sec_pull is not None:
                                d["excentricidad_secciones"] = _n_sec_pull
                                d["num_secciones"] = _n_sec_pull
                                d["secciones_camionera"] = _n_sec_pull
                            _sust_dt = (
                                dt_obj.get("aplica_cargas_sustitucion")
                                if dt_obj.get("aplica_cargas_sustitucion") is not None
                                else (
                                    dt_obj.get("aplica_enlaces_sustitucion")
                                    if dt_obj.get("aplica_enlaces_sustitucion") is not None
                                    else (
                                        dt_obj.get("aplica_sustitucion")
                                        if dt_obj.get("aplica_sustitucion") is not None
                                        else dt_obj.get("usa_sustitucion")
                                    )
                                )
                            )
                            if _sust_dt is not None:
                                _sust_b = bool(_sust_dt)
                                d["usa_sustitucion"] = _sust_b
                                d["aplica_sustitucion"] = _sust_b
                                d["aplica_cargas_sustitucion"] = _sust_b
                                d["aplica_enlaces_sustitucion"] = _sust_b
                            _n_enl = d.get("cantidad_enlaces") or dt_obj.get("cantidad_enlaces") or dt_obj.get("num_enlaces_sustitucion") or dt_obj.get("num_enlaces")
                            if _n_enl is not None:
                                try:
                                    _n_enl_i = int(_n_enl)
                                    d["cantidad_enlaces"] = _n_enl_i
                                    d["num_enlaces_sustitucion"] = _n_enl_i
                                    d["num_enlaces"] = _n_enl_i
                                except Exception:
                                    pass
                            if dt_obj.get("inicial_calibrador"):
                                d["inicial_calibrador"] = str(dt_obj.get("inicial_calibrador"))
                            if dt_obj.get("dve"):
                                d["dve"] = str(dt_obj.get("dve"))
                            _cc = dt_obj.get("cantidad_celdas")
                            if (d.get("cantidad_celdas") in (None, 1)) and _cc is not None:
                                try:
                                    d["cantidad_celdas"] = int(_cc)
                                except Exception:
                                    pass
                            if not d.get("celdas_json"):
                                _cj = dt_obj.get("celdas_json") or dt_obj.get("celdas")
                                if _cj is not None:
                                    d["celdas_json"] = _cj if isinstance(_cj, str) else json.dumps(_cj, ensure_ascii=False)
                            _iv_dt = dt_obj.get("intervalos") if dt_obj.get("intervalos") is not None else dt_obj.get("intervalos_json")
                            if not d.get("intervalos_json") and _iv_dt is not None:
                                d["intervalos_json"] = _iv_dt if isinstance(_iv_dt, str) else json.dumps(_iv_dt, ensure_ascii=False)
                            if not d.get("es_multi_intervalo") and dt_obj.get("es_multi_intervalo") is True:
                                d["es_multi_intervalo"] = True
                    except Exception:
                        pass
                try:
                    import sys as _sys_iv
                    from pathlib import Path as _Path_iv
                    _sd_iv = str(_Path_iv(__file__).resolve().parents[2] / "servicios_pesa")
                    if _sd_iv not in _sys_iv.path:
                        _sys_iv.path.insert(0, _sd_iv)
                    from nom010_engine import parse_intervalos_lista as _parse_iv_pull
                    _iv_pull = _parse_iv_pull(d.get("intervalos") if d.get("intervalos") is not None else d.get("intervalos_json"))
                    _mi_pull = bool(d.get("es_multi_intervalo")) and len(_iv_pull) >= 2
                    d["es_multi_intervalo"] = _mi_pull
                    d["intervalos"] = _iv_pull if _mi_pull else []
                    d["intervalos_json"] = json.dumps(_iv_pull, ensure_ascii=False) if _mi_pull else "[]"
                except Exception:
                    d["es_multi_intervalo"] = bool(d.get("es_multi_intervalo"))
                    d["intervalos"] = []
                    d["intervalos_json"] = str(d.get("intervalos_json") or "[]")
                d["pts_exactitud"] = d.get("pts_exactitud") or d.get("puntos_exactitud") or 5
                d["num_enlaces_sustitucion"] = d.get("num_enlaces_sustitucion") or d.get("cantidad_enlaces")
                d["num_enlaces"] = d.get("num_enlaces") or d.get("cantidad_enlaces")
                if (
                    str(d.get("tipo_documento") or "").strip().upper() == "RMA"
                    or folio.upper().startswith(("RMA-", "ENT-RMA-"))
                ):
                    try:
                        from services.rma_utils import normalizar_datos_rma
                        _rma_pull = normalizar_datos_rma(d)
                        if _rma_pull.get("observaciones"):
                            d["observaciones"] = _rma_pull["observaciones"]
                        if _rma_pull.get("partidas"):
                            partidas_list = _rma_pull["partidas"]
                        if _rma_pull.get("nombre_receptor") and not d.get("nombre_receptor"):
                            d["nombre_receptor"] = _rma_pull["nombre_receptor"]
                        if _rma_pull.get("puesto_receptor") and not d.get("puesto_receptor"):
                            d["puesto_receptor"] = _rma_pull["puesto_receptor"]
                        if _rma_pull.get("datos_tecnicos_json"):
                            d["datos_tecnicos_json"] = json.dumps(_rma_pull["datos_tecnicos_json"], ensure_ascii=False)
                    except Exception:
                        pass
                d["partidas"] = partidas_list
                d["refacciones"] = partidas_list
                d["items"] = partidas_list

                raw_fec_mail = d.pop("fecha_envio_correo_raw", None) or d.get("fecha_envio_email")
                fec_mail_local = formatear_fecha_hora_mexico(raw_fec_mail)
                d["fecha_envio_correo"] = fec_mail_local or None
                if fec_mail_local and not d.get("fecha_envio_email"):
                    d["fecha_envio_email"] = fec_mail_local

                resultado.append(OSCompleta(**d))
            except Exception as e_row:
                logger.warning("[SYNC PULL] Error serializando OS %s: %s", r.get("folio_os"), e_row)

        return resultado

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SYNC ERROR] Falla en sincronización: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code = status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail      = f"Error en servidor: {str(e)}",
        )




@router.post(
    "/push",
    response_model = PushResponse,
    summary        = "Subir cambios de la tablet al servidor",
)
@router.post(
    "/sync",
    response_model = PushResponse,
    summary        = "Subir cambios de la tablet al servidor (alias)",
)
async def sync_push(
    payload:      PushPayload,
    db            = Depends(get_db),
    current_user: dict = Depends(require_roles("servicio", "tecnico", "admin", "administrador", "logistica")),
) -> PushResponse:
    """
    La tablet envía los cambios acumulados en SQLite offline.

    Resolución de conflictos:
    - Si sync_version del servidor == payload.sync_version_base → sin conflicto, se aplica
    - Si sync_version del servidor > payload.sync_version_base → conflicto detectado
      → Para datos metrológicos: gana la tablet (campo = verdad)
      → Para estado: si servidor tiene CANCELADA/COMPLETADA, no se sobreescribe
    """
    try:
        id_tecnico = current_user.get("id_tecnico")

        # Obtener OS actual del servidor (incluyendo asignación para recabar firma)
        row = await db.fetchrow(
            """
            SELECT id, estado, estatus,
                   COALESCE(sync_version, 0) AS sync_version,
                   id_tecnico, id_tipo_servicio, id_clase_exactitud,
                   tecnico_recaba_firma_id,
                   COALESCE(pendiente_firma, FALSE) AS pendiente_firma,
                   tipo_documento, modalidad, observaciones, marca, modelo, ns, id_equipo, ubicacion,
                   alcance_max, capacidad_maxima, div_minima, division_minima,
                   COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
                   COALESCE(intervalos_json, '') AS intervalos_json,
                   celda_a_marca, celda_a_modelo, celda_a_capacidad, datos_tecnicos_json,
                   fecha, fecha_servicio, fecha_conclusion, fecha_servicio_origen,
                   firmado_at,
                   NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual,
                   NULLIF(TRIM(COALESCE(firma_cliente, firma_cliente_b64, '')), '') AS firma_cliente_actual,
                   NULLIF(TRIM(COALESCE(pdf_b64, pdf_base64, '')), '') AS pdf_actual
            FROM ordenes_servicio
            WHERE folio_os = $1
            """,
            payload.folio_os,
        )
        if row is None:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND,
                detail      = f"OS {payload.folio_os!r} no encontrada",
            )

        from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
        from pesa_api.core.security import tiene_visibilidad_global
        await _ensure_email_columns(db)
        is_admin = tiene_visibilidad_global(current_user)

        recaba_id = row.get("tecnico_recaba_firma_id")
        es_recabador = (
            id_tecnico is not None
            and recaba_id is not None
            and int(recaba_id) == int(id_tecnico)
            and row["id_tecnico"] != id_tecnico
        )

        # Verificar que la OS pertenece al técnico autenticado o al técnico asignado para recabar firma
        if not is_admin and row["id_tecnico"] != id_tecnico and not es_recabador:
            raise HTTPException(
                status_code = status.HTTP_403_FORBIDDEN,
                detail      = "Esta OS no está asignada a tu usuario",
            )

        os_id         = row["id"]
        server_version = row["sync_version"]
        conflicto     = server_version > payload.sync_version_base

        # Determinar estado final con protección estricta NEVER-WIPE / anti-downgrade
        estado_protegido = es_estado_cerrado_o_firmado(
            row.get("estado"),
            row.get("estatus"),
            row.get("firma_cliente_actual"),
            row.get("firmado_at"),
        ) or str(row.get("estado") or "").strip().upper() == "CANCELADA"
        nuevo_estado = row["estado"]

        if not estado_protegido and payload.nuevo_estado:
            # Acepta transiciones válidas + PENDIENTE_FIRMA + cierre digital desde tablet
            _TRANSICIONES_VALIDAS = {
                "ASIGNADA":          ["EN_CAMPO", "PENDIENTE_FIRMA", "COMPLETADA_DIGITAL"],
                "EN_CAMPO":          ["SYNC_PENDIENTE", "PENDIENTE_FIRMA", "FIRMADA", "COMPLETADA_DIGITAL"],
                "EN_PROCESO":        ["PENDIENTE_FIRMA", "FIRMADA", "COMPLETADA_DIGITAL"],
                "PROCESO":           ["PENDIENTE_FIRMA", "FIRMADA", "COMPLETADA_DIGITAL"],
                "SYNC_PENDIENTE":    ["EN_CAMPO", "PENDIENTE_FIRMA", "FIRMADA", "COMPLETADA_DIGITAL"],
                "PENDIENTE_FIRMA":   ["FIRMADA", "COMPLETADA_DIGITAL"],
                "FIRMADA":           ["COMPLETADA_DIGITAL"],
                "COMPLETADA_DIGITAL": [],  # estado final desde tablet
            }
            estados_siguientes = _TRANSICIONES_VALIDAS.get(row["estado"], [])
            if payload.nuevo_estado in estados_siguientes:
                nuevo_estado = payload.nuevo_estado
            elif payload.nuevo_estado in ("COMPLETADA_DIGITAL", "PENDIENTE_FIRMA"):
                nuevo_estado = payload.nuevo_estado

        # Si la tablet declara la orden Cancelada, Pendiente de Firma o Cerrada explícitamente
        _est_req_up = (payload.estatus or "").strip().upper()
        _nest_req_up = (payload.nuevo_estado or "").strip().upper()
        if (not estado_protegido
                and (_est_req_up in ("CANCELADA", "CANCELADO")
                     or _nest_req_up in ("CANCELADA", "CANCELADO"))):
            nuevo_estado = "CANCELADA"
        elif (not estado_protegido
                and (payload.pendiente_firma is True
                     or _nest_req_up == "PENDIENTE_FIRMA"
                     or _est_req_up in ("PENDIENTE_FIRMA", "PENDIENTE DE FIRMA"))):
            nuevo_estado = "PENDIENTE_FIRMA"
        elif (not estado_protegido
                and not payload.parcial_instrumento
                and _est_req_up in ("CERRADO", "CERRADA", "COMPLETADO", "COMPLETADA")):
            nuevo_estado = "COMPLETADA_DIGITAL"
        elif (not estado_protegido
              and (payload.parcial_instrumento
                   or _nest_req_up in ("EN_PROCESO", "PROCESO", "ASIGNADA"))
              and not estado_protegido):
            nuevo_estado = "EN_PROCESO" if _nest_req_up != "ASIGNADA" else "ASIGNADA"

        _CERRADOS = {"COMPLETADA", "COMPLETADA_DIGITAL", "CERRADO", "CERRADA", "ESCANEADA", "FIRMADA"}
        if str(nuevo_estado or "").upper() in ("CANCELADA", "CANCELADO"):
            nuevo_estatus = "CANCELADA"
        elif str(nuevo_estado or "").upper() == "PENDIENTE_FIRMA":
            nuevo_estatus = "Pendiente de Firma"
        elif str(nuevo_estado or "").upper() in _CERRADOS:
            nuevo_estatus = "Cerrado"
        elif str(nuevo_estado or "").upper() == "ASIGNADA":
            nuevo_estatus = "Asignada"
        elif str(nuevo_estado or "").upper() in ("EN_PROCESO", "PROCESO"):
            nuevo_estatus = "En Proceso"
        else:
            nuevo_estatus = None

        # Garantía final anti-downgrade: ninguna orden firmada/cerrada retrocede de estado
        nuevo_estado, nuevo_estatus = proteger_estado_no_downgrade(
            row.get("estado"),
            row.get("estatus"),
            nuevo_estado,
            nuevo_estatus,
            actual_firma=row.get("firma_cliente_actual"),
            actual_firmado_at=row.get("firmado_at"),
        )

        from pesa_api.routers.equipos import parse_opt_float_re, validar_y_sincronizar_re_payload

        if (
            not payload.parcial_instrumento
            and str(nuevo_estado or "").strip().upper() in (
                "PENDIENTE_FIRMA", "COMPLETADA", "COMPLETADA_DIGITAL", "CERRADO", "CERRADA", "FIRMADA"
            )
        ):
            await validar_y_sincronizar_re_payload(
                folio=payload.folio_os,
                tipo_documento=row.get("tipo_documento"),
                payload=payload.model_dump(exclude_unset=True),
                existing_row=dict(row),
                permitir_fisico_sin_campos=True,
                modalidad=payload.modalidad or row.get("modalidad"),
            )

        # REGLA INQUEBRANTABLE: Si quien cierra/envía es técnico que recaba firma (y NO el responsable
        # original), JAMÁS sobrescribir la firma_tecnico original ni id_tecnico.
        firma_tec_eff = payload.firma_tecnico
        if es_recabador and row.get("firma_tecnico_actual"):
            firma_tec_eff = None
        elif es_recabador and not row.get("firma_tecnico_actual") and not firma_tec_eff:
            # Respaldar con la firma de perfil del técnico responsable ORIGINAL (nunca del recabador)
            try:
                orig_f = await db.fetchval(
                    "SELECT firma_digital FROM cat_tecnicos WHERE id = $1",
                    row["id_tecnico"],
                )
                if orig_f:
                    firma_tec_eff = str(orig_f)
            except Exception:
                pass

        es_cierre_final = str(nuevo_estado or "").upper() in _CERRADOS
        pend_firma_final = (
            True if str(nuevo_estado or "").upper() == "PENDIENTE_FIRMA"
            else (False if es_cierre_final else None)
        )
        firma_recabada_por_eff = (
            (payload.firma_recabada_por or "").strip()
            or (
                str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "").strip()
                if (es_recabador and (es_cierre_final or payload.firma_cliente))
                else None
            )
            or None
        )

        if payload.serie and not payload.ns:
            payload.ns = payload.serie

        # Resolver clase de exactitud (si viene el código, buscar el ID)
        id_clase = row["id_clase_exactitud"]
        if payload.clase_exactitud_codigo:
            clase_row = await db.fetchrow(
                "SELECT id FROM cat_clase_exactitud WHERE codigo = $1",
                payload.clase_exactitud_codigo,
            )
            if clase_row:
                id_clase = clase_row["id"]

        # Resolver ID de equipo efectivo enviado desde la tablet
        effective_id_equipo = (payload.id_equipo or payload.id_indicador or payload.no_identificacion or None)
        if effective_id_equipo:
            effective_id_equipo = effective_id_equipo.strip()

        # Resolver cargas globales de Repetibilidad y Excentricidad si no vinieron explícitas
        effective_valor_rep = payload.valor_repetibilidad
        if effective_valor_rep is None:
            for _rr in (payload.repetibilidad or []):
                if isinstance(_rr, dict):
                    _cand_r = _rr.get("valor") if _rr.get("valor") is not None else (_rr.get("valor_kg") if _rr.get("valor_kg") is not None else _rr.get("carga"))
                    try:
                        _fv = float(str(_cand_r).replace(",", "."))
                        if _fv > 0:
                            effective_valor_rep = _fv
                            break
                    except Exception:
                        pass

        effective_valor_exc = payload.valor_excentricidad
        if effective_valor_exc is None and isinstance(payload.datos_tecnicos_json, dict):
            for _hk in ("carga_excentricidad", "valor_excentricidad", "carga_prueba_excentricidad"):
                try:
                    _fv = float(str(payload.datos_tecnicos_json.get(_hk)).replace(",", "."))
                    if _fv > 0:
                        effective_valor_exc = _fv
                        break
                except Exception:
                    pass
        if effective_valor_exc is None:
            for _er in (payload.excentricidad or []):
                if isinstance(_er, dict):
                    _cand_e = _er.get("carga") if _er.get("carga") is not None else _er.get("carga_kg")
                    try:
                        _fv = float(str(_cand_e).replace(",", "."))
                        if _fv > 0:
                            effective_valor_exc = _fv
                            break
                    except Exception:
                        pass

        # Sanitización estricta NEVER-WIPE: "" / "{}" / "null" jamás sobrescriben valores guardados
        obs_eff = clean_non_empty_str(payload.observaciones or payload.observaciones_tecnico or payload.notas)
        dic_eff = clean_non_empty_str(payload.dictamen)
        f_tec_eff = clean_non_empty_b64(firma_tec_eff)
        f_cli_eff = clean_non_empty_b64(payload.firma_cliente)
        pdf_b64_eff = clean_non_empty_b64(payload.pdf_b64)
        nom_ing_eff = clean_non_empty_str(payload.nombre_ing or payload.firma_cliente_nombre or payload.nombre_receptor)
        pto_ing_eff = clean_non_empty_str(payload.puesto_ing or payload.puesto_receptor)
        corr_cli_eff = clean_non_empty_str(payload.correo_cliente)
        mod_eff = clean_non_empty_str(payload.modalidad)
        marca_eff = clean_non_empty_str(payload.marca)
        modelo_eff = clean_non_empty_str(payload.modelo)
        ns_eff = clean_non_empty_str(payload.ns)
        ubic_eff = clean_non_empty_str(payload.ubicacion)
        id_eq_eff = clean_non_empty_str(effective_id_equipo)
        uni_eff = clean_non_empty_str(payload.unidad_medida)

        _payload_dump = payload.model_dump()
        _es_rma_push = (
            str(payload.folio_os or "").strip().upper().startswith(("RMA-", "ENT-RMA-"))
            or str(row.get("tipo_documento") or "").strip().upper() == "RMA"
            or any(_payload_dump.get(k) not in (None, "", []) for k in ("partidas", "refacciones", "items", "observaciones_tecnico", "notas"))
        )
        _dt_incoming_push = payload.datos_tecnicos_json or payload.datos_captura
        if _es_rma_push:
            try:
                from services.rma_utils import normalizar_datos_rma
                _rma_push = normalizar_datos_rma(_payload_dump, existente=dict(row))
                if _rma_push.get("observaciones"):
                    obs_eff = _rma_push["observaciones"]
                if not nom_ing_eff and _rma_push.get("nombre_receptor"):
                    nom_ing_eff = _rma_push["nombre_receptor"]
                if not pto_ing_eff and _rma_push.get("puesto_receptor"):
                    pto_ing_eff = _rma_push["puesto_receptor"]
                if _rma_push.get("datos_tecnicos_json"):
                    _dt_incoming_push = _rma_push["datos_tecnicos_json"]
            except Exception:
                pass

        # Actualizar OS en el servidor
        # [FIX] Primer intento con sync_version, sync_at, device_id, pdf_b64, unidad_medida.
        # Si alguna columna no existe (BD sin migrar), reintenta sin ellas.
        try:
            upd_status = await db.execute(
                """
                UPDATE ordenes_servicio SET
                    estado                = $1,
                    estatus               = COALESCE(NULLIF(TRIM($21), ''), estatus),
                    modalidad             = COALESCE(NULLIF(TRIM($22), ''), modalidad),
                    observaciones         = COALESCE(NULLIF(TRIM($2), ''), observaciones),
                    valor_repetibilidad   = COALESCE($3, valor_repetibilidad),
                    valor_excentricidad   = COALESCE($4, valor_excentricidad),
                    id_clase_exactitud    = COALESCE($5, id_clase_exactitud),
                    marca                 = COALESCE(NULLIF(TRIM($6), ''), marca),
                    modelo                = COALESCE(NULLIF(TRIM($7), ''), modelo),
                    ns                    = COALESCE(NULLIF(TRIM($8), ''), ns),
                    ubicacion             = COALESCE(NULLIF(TRIM($9), ''), ubicacion),
                    id_equipo             = COALESCE(NULLIF(TRIM($10), ''), id_equipo),
                    pdf_b64               = COALESCE(NULLIF(TRIM($11), ''), pdf_b64),
                    pdf_base64            = COALESCE(NULLIF(TRIM($11), ''), pdf_base64),
                    has_pdf               = CASE WHEN $11 IS NOT NULL AND $11 <> '' THEN TRUE ELSE has_pdf END,
                    unidad_medida         = COALESCE(NULLIF(TRIM($12), ''), unidad_medida),
                    firma_tecnico         = COALESCE(NULLIF(TRIM($13), ''), firma_tecnico),
                    firma_tecnico_b64     = COALESCE(NULLIF(TRIM($13), ''), firma_tecnico_b64),
                    firma_cliente         = COALESCE(NULLIF(TRIM($14), ''), firma_cliente),
                    firma_cliente_b64     = COALESCE(NULLIF(TRIM($14), ''), firma_cliente_b64),
                    nombre_ing            = COALESCE(NULLIF(TRIM($15), ''), nombre_ing),
                    puesto_ing            = COALESCE(NULLIF(TRIM($16), ''), puesto_ing),
                    firma_cliente_nombre  = COALESCE(NULLIF(TRIM($17), ''), firma_cliente_nombre),
                    dictamen              = COALESCE(NULLIF(TRIM($18), ''), dictamen),
                    correo_cliente        = COALESCE(NULLIF(TRIM($23), ''), correo_cliente),
                    sync_status           = 'SINCRONIZADO',
                    sync_version          = COALESCE(sync_version, 0) + 1,
                    sync_at               = NOW(),
                    device_id             = $19,
                    sync_check_status     = CASE
                        WHEN ($11 IS NOT NULL AND $11 <> '') OR $1 IN ('COMPLETADA', 'COMPLETADA_DIGITAL') THEN 'SUBIDA_SERVIDOR'
                        WHEN sync_check_status = 'AUDITADA_ADMIN' THEN 'AUDITADA_ADMIN'
                        ELSE COALESCE(sync_check_status, 'RECIBIDA_TABLET')
                    END,
                    fecha_subida_servidor = CASE
                        WHEN ($11 IS NOT NULL AND $11 <> '') OR $1 IN ('COMPLETADA', 'COMPLETADA_DIGITAL') THEN COALESCE(fecha_subida_servidor, NOW())
                        ELSE fecha_subida_servidor
                    END,
                    updated_at            = NOW()
                WHERE id = $20
                """,
                nuevo_estado,
                obs_eff,
                effective_valor_rep,
                effective_valor_exc,
                id_clase,
                marca_eff, modelo_eff, ns_eff, ubic_eff,
                id_eq_eff,
                pdf_b64_eff,            # $11
                uni_eff,                # $12
                f_tec_eff,              # $13 (protegida: jamás sobrescribe responsable original ni con vacío)
                f_cli_eff,              # $14
                nom_ing_eff,            # $15
                pto_ing_eff,            # $16
                nom_ing_eff,            # $17
                dic_eff,                # $18
                payload.device_id,      # $19
                os_id,                  # $20
                nuevo_estatus,          # $21
                mod_eff,                # $22
                corr_cli_eff,           # $23
            )
        except Exception as e_full:
            logger.warning("UPDATE con sync_version falló (%s) — reintentando sin columnas opcionales", e_full)
            # Fallback sin sync_version / sync_at / device_id (BD sin migración)
            upd_status = await db.execute(
                """
                UPDATE ordenes_servicio SET
                    estado               = $1,
                    observaciones        = COALESCE(NULLIF(TRIM($2), ''), observaciones),
                    valor_repetibilidad  = COALESCE($3, valor_repetibilidad),
                    valor_excentricidad  = COALESCE($4, valor_excentricidad),
                    id_clase_exactitud   = COALESCE($5, id_clase_exactitud),
                    marca                = COALESCE(NULLIF(TRIM($6), ''), marca),
                    modelo               = COALESCE(NULLIF(TRIM($7), ''), modelo),
                    ns                   = COALESCE(NULLIF(TRIM($8), ''), ns),
                    ubicacion            = COALESCE(NULLIF(TRIM($9), ''), ubicacion),
                    id_equipo            = COALESCE(NULLIF(TRIM($10), ''), id_equipo),
                    firma_tecnico        = COALESCE(NULLIF(TRIM($11), ''), firma_tecnico),
                    firma_tecnico_b64    = COALESCE(NULLIF(TRIM($11), ''), firma_tecnico_b64),
                    firma_cliente        = COALESCE(NULLIF(TRIM($12), ''), firma_cliente),
                    firma_cliente_b64    = COALESCE(NULLIF(TRIM($12), ''), firma_cliente_b64),
                    nombre_ing           = COALESCE(NULLIF(TRIM($13), ''), nombre_ing),
                    puesto_ing           = COALESCE(NULLIF(TRIM($14), ''), puesto_ing),
                    firma_cliente_nombre = COALESCE(NULLIF(TRIM($15), ''), firma_cliente_nombre),
                    dictamen             = COALESCE(NULLIF(TRIM($16), ''), dictamen),
                    estatus              = COALESCE(NULLIF(TRIM($18), ''), estatus),
                    sync_status          = 'SINCRONIZADO',
                    updated_at           = NOW()
                WHERE id = $17
                """,
                nuevo_estado,
                obs_eff,
                effective_valor_rep,
                effective_valor_exc,
                id_clase,
                marca_eff, modelo_eff, ns_eff, ubic_eff,
                id_eq_eff,
                f_tec_eff,
                f_cli_eff,
                nom_ing_eff,
                pto_ing_eff,
                nom_ing_eff,
                dic_eff,
                os_id,
                nuevo_estatus,
            )

        # Nunca devolver 200 si PostgreSQL no registró el cambio (p.ej. id NULL):
        # la tablet marcaría 'Enviada' mientras macOS sigue viendo 'Proceso'.
        if str(upd_status or "").strip().endswith(" 0"):
            logger.error("[SYNC PUSH] UPDATE afectó 0 filas para %s (id=%s)", payload.folio_os, os_id)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"OS {payload.folio_os!r} no se pudo actualizar en el servidor",
            )

        if pend_firma_final is not None or firma_recabada_por_eff is not None:
            try:
                await db.execute(
                    """
                    UPDATE ordenes_servicio SET
                        pendiente_firma    = COALESCE($1, pendiente_firma),
                        firma_recabada_por = COALESCE($2, firma_recabada_por)
                    WHERE id = $3
                    """,
                    pend_firma_final,
                    firma_recabada_por_eff,
                    os_id,
                )
            except Exception as e_pf:
                logger.warning("[SYNC PUSH] Error guardando pendiente_firma/firma_recabada_por para %s: %s", payload.folio_os, e_pf)

        if any(v is not None for v in (
            payload.correo_destino, payload.correo_cliente,
            payload.sin_correo_cliente, payload.motivo_sin_correo,
            payload.motivo_cancelacion, payload.cancelada_por,
            payload.motivo_no_utilizada, payload.motivo_no_utilizada_por,
        )):
            try:
                corr_eff = (payload.correo_destino or payload.correo_cliente or "").strip() or None
                mot_no_u = (payload.motivo_no_utilizada or payload.motivo_cancelacion or "").strip() or None
                por_no_u = (payload.motivo_no_utilizada_por or payload.cancelada_por or "").strip() or None
                await db.execute(
                    """
                    UPDATE ordenes_servicio SET
                        correo_destino             = COALESCE($1, correo_destino),
                        correo_cliente             = COALESCE($1, correo_cliente),
                        sin_correo_cliente         = COALESCE($2, sin_correo_cliente),
                        motivo_sin_correo          = COALESCE($3, motivo_sin_correo),
                        motivo_cancelacion         = COALESCE($4, motivo_cancelacion),
                        cancelada_por              = COALESCE($5, cancelada_por),
                        fecha_cancelacion          = CASE WHEN $4 IS NOT NULL THEN COALESCE(fecha_cancelacion, NOW()) ELSE fecha_cancelacion END,
                        motivo_no_utilizada        = COALESCE($4, motivo_no_utilizada),
                        motivo_no_utilizada_por    = COALESCE($5, motivo_no_utilizada_por),
                        motivo_no_utilizada_fecha  = CASE WHEN $4 IS NOT NULL THEN COALESCE(motivo_no_utilizada_fecha, NOW()) ELSE motivo_no_utilizada_fecha END,
                        aviso_no_utilizada_enviado = CASE WHEN $4 IS NOT NULL AND $4 <> COALESCE(motivo_no_utilizada, '') THEN FALSE ELSE aviso_no_utilizada_enviado END
                    WHERE id = $6
                    """,
                    corr_eff,
                    payload.sin_correo_cliente,
                    payload.motivo_sin_correo,
                    mot_no_u,
                    por_no_u,
                    os_id,
                )
            except Exception as e_mc:
                logger.warning("[SYNC PUSH] Error guardando correo/cancelación para %s: %s", payload.folio_os, e_mc)

        # Actualizar datos_tecnicos_json con regla estricta NEVER-WIPE ("{}" o "[]" jamás borra mediciones)
        _iv_push_raw = (
            payload.intervalos
            if payload.intervalos is not None
            else (payload.intervalos_json if payload.intervalos_json is not None else None)
        )
        _iv_norm_res: Optional[dict[str, Any]] = None
        try:
            import sys as _sys_ps
            from pathlib import Path as _Path_ps
            _sd_ps = str(_Path_ps(__file__).resolve().parents[2] / "servicios_pesa")
            if _sd_ps not in _sys_ps.path:
                _sys_ps.path.insert(0, _sd_ps)
            from nom010_engine import normalizar_intervalos as _norm_iv_push, parse_intervalos_lista as _parse_iv_push
            _dt_push_dict = {}
            if isinstance(_dt_incoming_push, dict):
                _dt_push_dict = _dt_incoming_push
            elif isinstance(_dt_incoming_push, str) and _dt_incoming_push.strip().startswith("{"):
                try:
                    _dt_push_dict = json.loads(_dt_incoming_push)
                except Exception:
                    _dt_push_dict = {}
            _iv_cand_push = (
                _iv_push_raw
                if _iv_push_raw is not None
                else (_dt_push_dict.get("intervalos") if _dt_push_dict.get("intervalos") is not None else _dt_push_dict.get("intervalos_json"))
            )
            _mi_flag_push = (
                payload.es_multi_intervalo
                if payload.es_multi_intervalo is not None
                else _dt_push_dict.get("es_multi_intervalo")
            )
            if _mi_flag_push is True or (_mi_flag_push is not False and _parse_iv_push(_iv_cand_push)):
                _iv_norm_res = _norm_iv_push(
                    True if _mi_flag_push is True or _parse_iv_push(_iv_cand_push) else False,
                    _iv_cand_push,
                    capacidad_max=payload.capacidad_maxima or payload.alcance_max,
                    division_min=payload.division_minima or payload.div_minima,
                )
            elif _mi_flag_push is False and _iv_cand_push is not None:
                _iv_norm_res = {"es_multi_intervalo": False, "intervalos": []}
        except ValueError as e_iv_push:
            raise HTTPException(status_code=400, detail=str(e_iv_push))
        except Exception:
            _iv_norm_res = None

        if _iv_norm_res is not None and isinstance(_dt_incoming_push, str):
            try:
                _tmp_dt = json.loads(_dt_incoming_push) if _dt_incoming_push.strip().startswith("{") else {}
                if isinstance(_tmp_dt, dict):
                    _tmp_dt["es_multi_intervalo"] = bool(_iv_norm_res["es_multi_intervalo"])
                    _tmp_dt["intervalos"] = _iv_norm_res["intervalos"]
                    if not _iv_norm_res["es_multi_intervalo"]:
                        _tmp_dt["es_multi_intervalo_clear"] = True
                    _dt_incoming_push = json.dumps(_tmp_dt, ensure_ascii=False)
            except Exception:
                pass
        elif _iv_norm_res is not None and isinstance(_dt_incoming_push, dict):
            _dt_incoming_push = dict(_dt_incoming_push)
            _dt_incoming_push["es_multi_intervalo"] = bool(_iv_norm_res["es_multi_intervalo"])
            _dt_incoming_push["intervalos"] = _iv_norm_res["intervalos"]
            if not _iv_norm_res["es_multi_intervalo"]:
                _dt_incoming_push["es_multi_intervalo_clear"] = True

        _dt_p = (
            _dt_incoming_push
            if isinstance(_dt_incoming_push, dict)
            else (json.loads(_dt_incoming_push) if isinstance(_dt_incoming_push, str) and _dt_incoming_push.strip().startswith("{") else {})
        )
        _geo_push = clean_non_empty_str(
            payload.geometria_excentricidad
            or payload.geometria_plataforma
            or payload.geometria_puntos
            or (_dt_p.get("geometria_excentricidad") if isinstance(_dt_p, dict) else None)
            or (_dt_p.get("geometria_plataforma") if isinstance(_dt_p, dict) else None)
            or (_dt_p.get("geometria_puntos") if isinstance(_dt_p, dict) else None)
        )
        _n_sec_push = None
        for _sk_cand in (
            payload.excentricidad_secciones,
            payload.num_secciones,
            payload.secciones_camionera,
            _dt_p.get("excentricidad_secciones") if isinstance(_dt_p, dict) else None,
            _dt_p.get("num_secciones") if isinstance(_dt_p, dict) else None,
            _dt_p.get("secciones_camionera") if isinstance(_dt_p, dict) else None,
        ):
            try:
                _iv_sc = int(_sk_cand or 0)
                if _iv_sc >= 2:
                    _n_sec_push = _iv_sc
                    break
            except Exception:
                pass
        _is_cam_push = any(
            k in str(_geo_push or payload.tipo_instrumento or row.get("tipo_instrumento") or "").lower()
            for k in ("camion", "ferro", "puente")
        )
        if _n_sec_push is None and _is_cam_push and len(payload.excentricidad or []) >= 2:
            _n_sec_push = len(payload.excentricidad)

        if _geo_push or _n_sec_push is not None:
            _dt_patch_exc = dict(_dt_p) if isinstance(_dt_p, dict) else {}
            if _geo_push:
                _dt_patch_exc["geometria_excentricidad"] = _geo_push
                _dt_patch_exc["geometria_plataforma"] = _geo_push
                _dt_patch_exc["geometria_puntos"] = _geo_push
            if _n_sec_push is not None:
                _dt_patch_exc["excentricidad_secciones"] = _n_sec_push
                _dt_patch_exc["num_secciones"] = _n_sec_push
                _dt_patch_exc["secciones_camionera"] = _n_sec_push
                if _is_cam_push:
                    if isinstance(_dt_patch_exc.get("excentricidad"), list) and len(_dt_patch_exc["excentricidad"]) > _n_sec_push:
                        _dt_patch_exc["excentricidad"] = _dt_patch_exc["excentricidad"][:_n_sec_push]
                    if isinstance(_dt_patch_exc.get("exc_rows"), list) and len(_dt_patch_exc["exc_rows"]) > _n_sec_push:
                        _dt_patch_exc["exc_rows"] = _dt_patch_exc["exc_rows"][:_n_sec_push]
            if isinstance(_dt_incoming_push, dict):
                _dt_incoming_push = _dt_patch_exc
            elif _dt_incoming_push is None or (isinstance(_dt_incoming_push, str) and (not _dt_incoming_push.strip() or _dt_incoming_push.strip().startswith("{"))):
                _dt_incoming_push = json.dumps(_dt_patch_exc, ensure_ascii=False)

        es_firma_o_cierre_sp = (
            str(nuevo_estado or "").strip().upper() != "PENDIENTE_FIRMA"
            and (
                es_cierre_final
                or bool(payload.pdf_b64)
                or bool(payload.firma_cliente)
                or bool(payload.firmado_at)
                or bool(payload.fecha_conclusion)
            )
        )
        _fs_in_sp = (payload.fecha_servicio or payload.fecha or "").strip()
        if isinstance(_dt_p, dict) and not _fs_in_sp:
            _fs_in_sp = str(_dt_p.get("fecha_servicio") or _dt_p.get("fecha") or "").strip()
        _fs_sp_dt, _orig_sp = resolver_fecha_servicio_protegida(
            row.get("fecha_servicio") or row.get("fecha"),
            row.get("fecha_servicio_origen"),
            _fs_in_sp,
            es_firma_o_cierre=es_firma_o_cierre_sp,
            origen_entrante=payload.fecha_servicio_origen,
            fallback_hoy_si_vacio=bool(
                es_firma_o_cierre_sp
                or str(nuevo_estado or "").strip().upper() == "PENDIENTE_FIRMA"
            ),
        )
        _fir_raw_sp = payload.fecha_conclusion or payload.firmado_at or payload.fecha_cierre
        _fir_dt_sp = parsear_timestamp_mexico_naive(_fir_raw_sp) or now_mexico_naive()

        if _fs_sp_dt is not None or es_firma_o_cierre_sp:
            _dt_f_patch = dict(_dt_p) if isinstance(_dt_p, dict) else {}
            if isinstance(_dt_incoming_push, dict):
                _dt_f_patch = dict(_dt_incoming_push)
            elif isinstance(_dt_incoming_push, str) and _dt_incoming_push.strip().startswith("{"):
                try:
                    _dt_f_patch = json.loads(_dt_incoming_push)
                except Exception:
                    _dt_f_patch = {}
            if isinstance(_dt_f_patch, dict):
                if _fs_sp_dt is not None:
                    _dt_f_patch["fecha_servicio"] = _fs_sp_dt.isoformat()
                    _dt_f_patch["fecha"] = _fs_sp_dt.isoformat()
                    if _orig_sp:
                        _dt_f_patch["fecha_servicio_origen"] = _orig_sp
                if es_firma_o_cierre_sp:
                    _dt_f_patch["fecha_conclusion"] = _fir_dt_sp.strftime("%Y-%m-%d %H:%M:%S")
                    _dt_f_patch["firmado_at"] = _fir_dt_sp.strftime("%Y-%m-%d %H:%M:%S")
                _dt_incoming_push = json.dumps(_dt_f_patch, ensure_ascii=False)

        dt_merged_str = merge_datos_json_never_wipe(
            row.get("datos_tecnicos_json"),
            _dt_incoming_push,
        )
        if dt_merged_str:
            try:
                await db.execute(
                    "UPDATE ordenes_servicio SET datos_tecnicos_json = COALESCE(NULLIF(TRIM($1), ''), datos_tecnicos_json) WHERE id = $2",
                    dt_merged_str, os_id,
                )
            except Exception as e_dtj:
                logger.warning("[SYNC PUSH] Error guardando datos_tecnicos_json para %s: %s", payload.folio_os, e_dtj)

        if _geo_push or _n_sec_push is not None:
            try:
                await db.execute(
                    """
                    UPDATE ordenes_servicio SET
                        geometria_puntos    = COALESCE(NULLIF(TRIM($1), ''), geometria_puntos),
                        num_secciones       = COALESCE($2, num_secciones),
                        secciones_camionera = COALESCE($2, secciones_camionera)
                    WHERE id = $3
                    """,
                    _geo_push, _n_sec_push, os_id,
                )
            except Exception as e_geo_c:
                logger.debug("[SYNC PUSH] Columnas geometria/secciones omitidas para %s: %s", payload.folio_os, e_geo_c)

        try:
            _dt_p = (
                payload.datos_tecnicos_json
                if isinstance(payload.datos_tecnicos_json, dict)
                else (json.loads(payload.datos_tecnicos_json) if isinstance(payload.datos_tecnicos_json, str) and payload.datos_tecnicos_json.strip().startswith("{") else {})
            )
            _cel_p = payload.celdas_json or payload.celdas or _dt_p.get("celdas") or _dt_p.get("celdas_json")
            _n_cel_p = payload.cantidad_celdas or _dt_p.get("cantidad_celdas")
            if _cel_p is not None or _n_cel_p is not None:
                _cel_p_str = json.dumps(_cel_p, ensure_ascii=False) if isinstance(_cel_p, list) else (str(_cel_p) if _cel_p is not None else None)
                _n_cel_int = int(_n_cel_p) if _n_cel_p is not None else (len(_cel_p) if isinstance(_cel_p, list) else None)
                await db.execute(
                    """
                    UPDATE ordenes_servicio SET
                        cantidad_celdas = COALESCE($1, cantidad_celdas),
                        celdas_json     = COALESCE($2, celdas_json)
                    WHERE id = $3
                    """,
                    _n_cel_int, _cel_p_str, os_id,
                )
        except Exception as e_cel_push:
            logger.debug("[SYNC PUSH] Celdas multi-celda omitido para %s: %s", payload.folio_os, e_cel_push)

        if any(v is not None for v in (
            payload.alcance_max, payload.capacidad_maxima,
            payload.div_minima, payload.division_minima,
            payload.cliente, payload.tipo_instrumento, payload.tipo_instrumento_otro,
            payload.numero_cca, payload.cca,
            payload.numero_dve, payload.folio_dve,
            payload.aplica_excentricidad, payload.motivo_no_excentricidad,
            payload.excentricidad_icono, payload.excentricidad_otro_especificacion,
            payload.holograma_anterior, payload.holograma_actualizado,
            payload.aplica_cargas_sustitucion, payload.aplica_enlaces_sustitucion,
            payload.aplica_sustitucion, payload.usa_sustitucion,
            payload.cantidad_enlaces, payload.num_enlaces_sustitucion,
        )):
            try:
                import re as _re
                cap_v = parse_opt_float_re(payload.alcance_max if payload.alcance_max is not None else payload.capacidad_maxima)
                div_v = parse_opt_float_re(payload.div_minima if payload.div_minima is not None else payload.division_minima)
                _ti_push = str(payload.tipo_instrumento).strip() if payload.tipo_instrumento is not None else None
                if _ti_push is not None and _ti_push.lower() in ("otro", "otro (especificar)"):
                    _ti_o = str(
                        payload.tipo_instrumento_otro
                        or _dt_p.get("tipo_instrumento_otro")
                        or payload.excentricidad_otro_especificacion
                        or _dt_p.get("excentricidad_otro_especificacion")
                        or ""
                    ).strip()
                    _ti_push = _ti_o if (_ti_o and _ti_o.lower() not in ("otro", "otro (especificar)")) else None
                _ti_push_provided = _ti_push is not None and _ti_push != ""
                _id_ti_push = None
                if _ti_push_provided:
                    try:
                        _ti_row = await db.fetchrow(
                            "SELECT id FROM cat_tipo_instrumento WHERE LOWER(TRIM(nombre)) = LOWER(TRIM($1)) LIMIT 1",
                            _ti_push,
                        )
                        if _ti_row:
                            _id_ti_push = int(_ti_row["id"])
                    except Exception:
                        _id_ti_push = None
                cca_raw = payload.numero_cca if payload.numero_cca is not None else payload.cca
                dve_raw = payload.numero_dve if payload.numero_dve is not None else payload.folio_dve
                cca_v = "" if (cca_raw is not None and _re.match(r"^(CCA|DVE)\.\d{2}\.?$", str(cca_raw).strip(), flags=_re.I)) else cca_raw
                dve_v = "" if (dve_raw is not None and _re.match(r"^(CCA|DVE)\.\d{2}\.?$", str(dve_raw).strip(), flags=_re.I)) else dve_raw
                sust_v = (
                    payload.aplica_cargas_sustitucion
                    if payload.aplica_cargas_sustitucion is not None
                    else (
                        payload.aplica_enlaces_sustitucion
                        if payload.aplica_enlaces_sustitucion is not None
                        else (
                            payload.aplica_sustitucion
                            if payload.aplica_sustitucion is not None
                            else payload.usa_sustitucion
                        )
                    )
                )
                cant_enl_v = (
                    0
                    if sust_v is False
                    else (
                        payload.cantidad_enlaces
                        if payload.cantidad_enlaces is not None
                        else (payload.num_enlaces_sustitucion if payload.num_enlaces_sustitucion is not None else payload.num_enlaces)
                    )
                )
                _mot_p = payload.motivo_no_excentricidad
                _ico_p = payload.excentricidad_icono.strip().upper() if payload.excentricidad_icono is not None else None
                _esp_p = payload.excentricidad_otro_especificacion.strip() if payload.excentricidad_otro_especificacion is not None else None
                if payload.aplica_excentricidad is True:
                    _mot_p = ""
                    _ico_p = ""
                    _esp_p = ""
                elif payload.aplica_excentricidad is False and (
                    _ico_p == "OTRO"
                    or str(_mot_p or "").strip().lower() in ("otro", "otro (especificar)", "otro (sin ícono — especificar)", "otro (sin icono — especificar)")
                ):
                    _mot_p = "otro"
                    _ico_p = "OTRO"
                try:
                    await db.execute(
                        """
                        UPDATE ordenes_servicio SET
                            alcance_max                = COALESCE($1, alcance_max),
                            capacidad_maxima           = COALESCE($1, capacidad_maxima),
                            div_minima                 = COALESCE($2, div_minima),
                            division_minima            = COALESCE($2, division_minima),
                            cliente                    = COALESCE($3, cliente),
                            tipo_instrumento           = COALESCE($4, tipo_instrumento),
                            id_tipo_instrumento        = CASE WHEN $13::boolean THEN $14 ELSE id_tipo_instrumento END,
                            numero_cca                 = COALESCE($5, numero_cca),
                            numero_dve                 = COALESCE($6, numero_dve),
                            aplica_excentricidad       = COALESCE($7, aplica_excentricidad),
                            motivo_no_excentricidad    = COALESCE($8, motivo_no_excentricidad),
                            holograma_anterior         = COALESCE($9, holograma_anterior),
                            holograma_actualizado      = COALESCE($10, holograma_actualizado),
                            usa_sustitucion            = COALESCE($11, usa_sustitucion),
                            aplica_cargas_sustitucion  = COALESCE($11, aplica_cargas_sustitucion),
                            aplica_enlaces_sustitucion = COALESCE($11, aplica_enlaces_sustitucion),
                            cantidad_enlaces           = COALESCE($12, cantidad_enlaces)
                        WHERE id = $15
                        """,
                        cap_v, div_v, payload.cliente, _ti_push,
                        cca_v, dve_v, payload.aplica_excentricidad, _mot_p,
                        payload.holograma_anterior, payload.holograma_actualizado,
                        sust_v, cant_enl_v, _ti_push_provided, _id_ti_push, os_id,
                    )
                except Exception:
                    await db.execute(
                        """
                        UPDATE ordenes_servicio SET
                            alcance_max                = COALESCE($1, alcance_max),
                            capacidad_maxima           = COALESCE($1, capacidad_maxima),
                            div_minima                 = COALESCE($2, div_minima),
                            division_minima            = COALESCE($2, division_minima),
                            cliente                    = COALESCE($3, cliente),
                            tipo_instrumento           = COALESCE($4, tipo_instrumento),
                            numero_cca                 = COALESCE($5, numero_cca),
                            numero_dve                 = COALESCE($6, numero_dve),
                            aplica_excentricidad       = COALESCE($7, aplica_excentricidad),
                            motivo_no_excentricidad    = COALESCE($8, motivo_no_excentricidad),
                            holograma_anterior         = COALESCE($9, holograma_anterior),
                            holograma_actualizado      = COALESCE($10, holograma_actualizado),
                            usa_sustitucion            = COALESCE($11, usa_sustitucion),
                            aplica_enlaces_sustitucion = COALESCE($11, aplica_enlaces_sustitucion),
                            cantidad_enlaces           = COALESCE($12, cantidad_enlaces)
                        WHERE id = $13
                        """,
                        cap_v, div_v, payload.cliente, _ti_push,
                        cca_v, dve_v, payload.aplica_excentricidad, _mot_p,
                        payload.holograma_anterior, payload.holograma_actualizado,
                        sust_v, cant_enl_v, os_id,
                    )
                if _ico_p is not None or _esp_p is not None:
                    try:
                        await db.execute(
                            """
                            UPDATE ordenes_servicio SET
                                excentricidad_icono = COALESCE($1, excentricidad_icono),
                                excentricidad_otro_especificacion = COALESCE($2, excentricidad_otro_especificacion)
                            WHERE id = $3
                            """,
                            _ico_p, _esp_p, os_id,
                        )
                    except Exception:
                        pass
            except Exception as e_ext:
                logger.warning("[SYNC PUSH] Error guardando campos extra de equipo para %s: %s", payload.folio_os, e_ext)

        if _iv_norm_res is not None:
            try:
                _ex_iv_has = bool(row.get("es_multi_intervalo")) and len(str(row.get("intervalos_json") or "").strip()) > 2
                if _iv_norm_res["es_multi_intervalo"]:
                    _iv_s = json.dumps(_iv_norm_res["intervalos"], ensure_ascii=False)
                    _cap_mi = _iv_norm_res.get("capacidad_max")
                    _div_mi = _iv_norm_res.get("division_min")
                    await db.execute(
                        """
                        UPDATE ordenes_servicio SET
                            es_multi_intervalo = TRUE,
                            intervalos_json    = $1,
                            alcance_max        = COALESCE($2, alcance_max),
                            capacidad_maxima   = COALESCE($2, capacidad_maxima),
                            div_minima         = COALESCE($3, div_minima),
                            division_minima    = COALESCE($3, division_minima)
                        WHERE id = $4
                        """,
                        _iv_s,
                        float(_cap_mi) if _cap_mi is not None else None,
                        float(_div_mi) if _div_mi is not None else None,
                        os_id,
                    )
                elif not _ex_iv_has or (payload.es_multi_intervalo is False and payload.intervalos is not None):
                    await db.execute(
                        "UPDATE ordenes_servicio SET es_multi_intervalo = FALSE, intervalos_json = '[]' WHERE id = $1",
                        os_id,
                    )
            except Exception as e_iv_col:
                logger.debug("[SYNC PUSH] Columnas multi-intervalo omitidas (%s): %s", payload.folio_os, e_iv_col)

        if _fs_sp_dt is not None:
            try:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET fecha_servicio        = $1,
                        fecha_servicio_origen = COALESCE($2, fecha_servicio_origen),
                        fecha                 = $1,
                        updated_at            = NOW()
                    WHERE id = $3
                    """,
                    _fs_sp_dt, _orig_sp, os_id,
                )
            except Exception:
                try:
                    await db.execute(
                        "UPDATE ordenes_servicio SET fecha = $1, updated_at = NOW() WHERE id = $2",
                        _fs_sp_dt, os_id,
                    )
                except Exception as e_fecha:
                    logger.warning("[SYNC PUSH] No se pudo actualizar fecha de OS %s: %s", payload.folio_os, e_fecha)

        if payload.fecha_cierre or nuevo_estado in ("COMPLETADA", "COMPLETADA_DIGITAL", "Cerrado", "CERRADO"):
            try:
                await db.execute(
                    "UPDATE ordenes_servicio SET fecha_cierre = COALESCE(fecha_cierre, NOW()) WHERE id = $1",
                    os_id,
                )
            except Exception:
                pass

        if es_firma_o_cierre_sp:
            try:
                if _fir_raw_sp:
                    await db.execute(
                        "UPDATE ordenes_servicio SET firmado_at = COALESCE(firmado_at, $1), fecha_conclusion = COALESCE(fecha_conclusion, $1) WHERE id = $2",
                        _fir_dt_sp, os_id,
                    )
                else:
                    await db.execute(
                        "UPDATE ordenes_servicio SET firmado_at = COALESCE(firmado_at, $1), fecha_conclusion = COALESCE(fecha_conclusion, $1) WHERE id = $2",
                        _fir_dt_sp, os_id,
                    )
            except Exception as _exc_fa_sp:
                logger.debug("[SYNC PUSH] firmado_at/fecha_conclusion omitido para %s: %s", payload.folio_os, _exc_fa_sp)

        # Upsert de pruebas metrológicas
        await _upsert_pruebas(db, os_id, payload)

        # Si viene el PDF en Base64 válido, sobrescribir atómicamente en disco y PostgreSQL
        if pdf_b64_eff:
            try:
                import os
                import base64
                upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
                os.makedirs(upload_dir, exist_ok=True)
                p_filename = f"{sanitizar_folio_archivo(payload.folio_os) or 'ORDEN'}.pdf"
                p_filepath = os.path.join(upload_dir, p_filename)
                p_tmp = p_filepath + ".tmp"
                p_bytes = base64.b64decode(pdf_b64_eff)
                with open(p_tmp, "wb") as pf:
                    pf.write(p_bytes)
                os.replace(p_tmp, p_filepath)
                try:
                    await db.execute(
                        """
                        UPDATE ordenes_servicio 
                        SET pdf_url = $1, pdf_path = $2, pdf_b64 = $4, pdf_base64 = $4,
                            pdf_generado = TRUE,
                            has_pdf = TRUE,
                            fecha_cierre = NOW(),
                            pdf_version = COALESCE(pdf_version, 1) + 1,
                            sync_check_status = CASE 
                                WHEN sync_check_status = 'AUDITADA_ADMIN' THEN 'AUDITADA_ADMIN' 
                                ELSE 'SUBIDA_SERVIDOR' 
                            END,
                            fecha_subida_servidor = NOW(),
                            updated_at = NOW()
                        WHERE id = $3
                        """,
                        f"/uploads/{p_filename}", p_filepath, os_id, pdf_b64_eff,
                    )
                except Exception:
                    await db.execute(
                        """
                        UPDATE ordenes_servicio 
                        SET pdf_url = $1, pdf_path = $2, pdf_b64 = $4,
                            pdf_generado = TRUE,
                            has_pdf = TRUE,
                            sync_check_status = CASE 
                                WHEN sync_check_status = 'AUDITADA_ADMIN' THEN 'AUDITADA_ADMIN' 
                                ELSE 'SUBIDA_SERVIDOR' 
                            END,
                            fecha_subida_servidor = NOW(),
                            updated_at = NOW()
                        WHERE id = $3
                        """,
                        f"/uploads/{p_filename}", p_filepath, os_id, pdf_b64_eff,
                    )
                logger.info("[SYNC PUSH] PDF sobrescrito atómicamente en disco y PostgreSQL para %s (%d bytes)", payload.folio_os, len(p_bytes))
                # Disparar envío automático de correo vía Gmail SMTP
                try:
                    import asyncio
                    from pesa_api.core.email_service import enviar_email_orden
                    asyncio.create_task(enviar_email_orden(None, payload.folio_os, correo_override=payload.correo_cliente, auto=True))
                    logger.info("[SYNC PUSH] Envío de correo programado para %s", payload.folio_os)
                except Exception as e_em:
                    logger.warning("[SYNC PUSH] Error programando correo: %s", e_em)
            except Exception as e_pdf_disk:
                logger.warning("[SYNC PUSH] Error guardando PDF en disco: %s", e_pdf_disk)

        # Respaldo inmutable INSERT-ONLY en bóveda (jamás se borra)
        await guardar_respaldo_firma_inmutable(
            db,
            id_os=os_id,
            folio_os=payload.folio_os,
            estado=nuevo_estado,
            firma_cliente_b64=f_cli_eff,
            firma_tecnico_b64=f_tec_eff,
            nombre_cliente_firma=nom_ing_eff,
            puesto_cliente_firma=pto_ing_eff,
            datos_tecnicos_json=dt_merged_str,
            pdf_b64=pdf_b64_eff,
            origen="sync_push",
            device_id=payload.device_id,
            creado_por=str(current_user.get("nombre_completo") or current_user.get("username") or "").strip(),
        )
        firma_guardada_flag = bool(f_cli_eff or row.get("firma_cliente_actual"))

        # ── Auto-registro de báscula (Modalidad DIGITAL) ──────────────────────────────
        # Si la tablet envía sucursal_id + número de serie, registramos el equipo
        # en cliente_equipos si es nuevo (UPSERT = nunca duplica).
        nuevo_equipo_id: Optional[int] = payload.equipo_catalogo_id
        if payload.sucursal_id and payload.ns:
            try:
                existing = await db.fetchrow(
                    "SELECT id FROM cliente_equipos "
                    "WHERE sucursal_id = $1 AND numero_serie = $2 AND activo = TRUE",
                    payload.sucursal_id, payload.ns,
                )
                if existing:
                    nuevo_equipo_id = existing["id"]
                else:
                    # Equipo nuevo: insertar vía función SQL
                    upsert_row = await db.fetchrow(
                        """
                        SELECT fn_upsert_equipo_desde_os(
                            $1, $2, $3, $4, $5, $6, NULL, NULL, NULL
                        ) AS equipo_id
                        """,
                        payload.sucursal_id,
                        payload.ns,
                        payload.marca,
                        payload.modelo,
                        payload.id_equipo,
                        payload.ubicacion,
                    )
                    if upsert_row:
                        nuevo_equipo_id = upsert_row["equipo_id"]
                        logger.info(
                            "Auto-registro báscula: sucursal=%d ns=%s → equipo_id=%s",
                            payload.sucursal_id, payload.ns, nuevo_equipo_id,
                        )
            except Exception as exc_eq:
                # Si la función SQL aún no existe (migración pendiente), no bloqueamos el push
                logger.warning("Auto-registro equipo: fn_upsert_equipo_desde_os no disponible (%s)", exc_eq)

        # Vincular OS al equipo y a la sucursal
        if payload.sucursal_id or nuevo_equipo_id:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    sucursal_id        = COALESCE($1, sucursal_id),
                    equipo_catalogo_id = COALESCE($2, equipo_catalogo_id)
                WHERE id = $3
                """,
                payload.sucursal_id,
                nuevo_equipo_id,
                os_id,
            )

        new_version = server_version + 1
        try:
            import sys as _sys
            from pathlib import Path as _Path
            _srv_dir = str(_Path(__file__).resolve().parents[2] / "servicios_pesa")
            if _srv_dir not in _sys.path:
                _sys.path.insert(0, _srv_dir)
            from services.equipo_service import sincronizar_equipo_por_folio_async
            await sincronizar_equipo_por_folio_async(db, payload.folio_os)
        except Exception as _exc_eq_auto:
            logger.warning("[SYNC PUSH] Auto-sync equipo omitido (%s): %s", payload.folio_os, _exc_eq_auto)

        logger.info(
            "Sync PUSH: folio=%s device=%s estado=%s sync_v=%d conflicto=%s",
            payload.folio_os, payload.device_id, nuevo_estado, new_version, conflicto
        )

        return PushResponse(
            ok             = True,
            folio_os       = payload.folio_os,
            sync_version   = new_version,
            estado         = nuevo_estado,
            conflicto      = conflicto,
            firma_guardada = firma_guardada_flag,
            mensaje        = (
                "Sincronización exitosa (conflicto resuelto: datos de tablet aplicados)"
                if conflicto else "Sincronización exitosa"
            ),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SYNC ERROR] Falla en sincronización push: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code = status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail      = f"Error en servidor: {str(e)}",
        )


async def _upsert_pruebas(db, os_id: int, payload: PushPayload) -> None:
    """Inserta o actualiza filas de repetibilidad, excentricidad y exactitud."""
    for fila in payload.repetibilidad:
        await db.execute(
            """
            INSERT INTO det_repetibilidad (id_os, posicion_id, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            os_id, fila.posicion_id, fila.lectura_inicial, fila.lectura_final,
        )
    if payload.excentricidad:
        max_pid_exc = max(int(fila.posicion_id) for fila in payload.excentricidad)
        for fila in payload.excentricidad:
            await db.execute(
                """
                INSERT INTO det_excentricidad (id_os, posicion_id, lectura_inicial, lectura_final)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                    lectura_inicial = EXCLUDED.lectura_inicial,
                    lectura_final   = EXCLUDED.lectura_final
                """,
                os_id, fila.posicion_id, fila.lectura_inicial, fila.lectura_final,
            )
        await db.execute(
            "DELETE FROM det_excentricidad WHERE id_os = $1 AND posicion_id > $2",
            os_id, max_pid_exc,
        )
    for fila in payload.exactitud:
        await db.execute(
            """
            INSERT INTO det_exactitud (id_os, punto_id, valor_nominal, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (id_os, punto_id) DO UPDATE SET
                valor_nominal   = EXCLUDED.valor_nominal,
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            os_id, fila.posicion_id, fila.valor_nominal,
            fila.lectura_inicial, fila.lectura_final,
        )


@router.post(
    "/firmas/{folio_os:path}",
    summary = "Subir firmas digitales PNG base64 de una OS",
)
async def upload_firmas(
    folio_os:     str,
    payload:      FirmasPayload,
    db            = Depends(get_db),
    current_user: dict = Depends(require_roles("servicio", "tecnico", "admin", "administrador", "logistica")),
):
    """
    Sube las firmas digitales del técnico y del cliente.
    Las firmas son PNG codificados en base64, capturadas en la tablet.
    Tamaño máximo: 500 KB por firma (suficiente para PNG de firma sobre WiFi LAN).

    Al recibir las firmas, el estado de la OS avanza automáticamente a FIRMADA.
    """
    try:
        folio_os = normalizar_folio_param(folio_os)
        id_tecnico = current_user.get("id_tecnico")

        row = await db.fetchrow(
            """
            SELECT id, id_tecnico, estado, tecnico_recaba_firma_id,
                   fecha, fecha_servicio, fecha_servicio_origen,
                   NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual
            FROM ordenes_servicio WHERE folio_os = $1
            """,
            folio_os,
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"OS {folio_os!r} no encontrada")

        from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
        from pesa_api.core.security import tiene_visibilidad_global
        await _ensure_email_columns(db)
        is_admin = tiene_visibilidad_global(current_user)

        recaba_id = row.get("tecnico_recaba_firma_id")
        es_recabador = (
            id_tecnico is not None
            and recaba_id is not None
            and int(recaba_id) == int(id_tecnico)
            and row["id_tecnico"] != id_tecnico
        )

        if not is_admin and row["id_tecnico"] != id_tecnico and not es_recabador:
            raise HTTPException(status_code=403, detail="OS no asignada a este usuario")
        if row["estado"] in ("CANCELADA", "COMPLETADA"):
            raise HTTPException(status_code=400, detail=f"OS en estado {row['estado']!r}, no se pueden añadir firmas")

        f_tec = clean_non_empty_b64(payload.firma_tecnico or payload.firma_tecnico_png)
        # REGLA INQUEBRANTABLE: quien recaba firma jamás sobrescribe la firma del técnico responsable original
        if es_recabador and row.get("firma_tecnico_actual"):
            f_tec = None
        f_cli = clean_non_empty_b64(payload.firma_cliente or payload.firma_cliente_png)
        nom_ing = clean_non_empty_str(payload.nombre_ing or payload.firma_cliente_nombre)
        puesto_ing = clean_non_empty_str(payload.puesto_ing)
        correo_cli = clean_non_empty_str(payload.correo_cliente)
        recabada_por = clean_non_empty_str(
            str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "").strip()
            if es_recabador else None
        )

        if correo_cli:
            try:
                await db.execute(
                    "UPDATE ordenes_servicio SET correo_cliente = COALESCE(NULLIF(TRIM($1), ''), correo_cliente) WHERE id = $2",
                    correo_cli, row["id"],
                )
            except Exception:
                pass

        # [FIX] Intenta con sync_version, sync_at, pendiente_firma y firma_recabada_por; si no existen, usa fallback
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    firma_tecnico        = COALESCE(NULLIF(TRIM($1), ''), firma_tecnico),
                    firma_tecnico_b64    = COALESCE(NULLIF(TRIM($1), ''), firma_tecnico_b64),
                    firma_cliente        = COALESCE(NULLIF(TRIM($2), ''), firma_cliente),
                    firma_cliente_b64    = COALESCE(NULLIF(TRIM($2), ''), firma_cliente_b64),
                    nombre_ing           = COALESCE(NULLIF(TRIM($3), ''), nombre_ing),
                    puesto_ing           = COALESCE(NULLIF(TRIM($4), ''), puesto_ing),
                    firma_cliente_nombre = COALESCE(NULLIF(TRIM($3), ''), firma_cliente_nombre),
                    pendiente_firma      = CASE WHEN $2 IS NOT NULL AND $2 <> '' THEN FALSE ELSE pendiente_firma END,
                    firma_recabada_por   = COALESCE(NULLIF(TRIM($6), ''), firma_recabada_por),
                    estado               = CASE WHEN UPPER(COALESCE(estado, '')) LIKE '%COMPLET%' OR UPPER(COALESCE(estado, '')) LIKE '%CERRAD%' THEN estado ELSE 'FIRMADA' END,
                    sync_version         = COALESCE(sync_version, 0) + 1,
                    sync_at              = NOW(),
                    updated_at           = NOW()
                WHERE id = $5
                """,
                f_tec,
                f_cli,
                nom_ing,
                puesto_ing,
                row["id"],
                recabada_por,
            )
        except Exception as e_firmas:
            logger.warning("UPDATE firmas con sync_version falló (%s) — reintentando sin columnas opcionales", e_firmas)
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    firma_tecnico        = COALESCE(NULLIF(TRIM($1), ''), firma_tecnico),
                    firma_tecnico_b64    = COALESCE(NULLIF(TRIM($1), ''), firma_tecnico_b64),
                    firma_cliente        = COALESCE(NULLIF(TRIM($2), ''), firma_cliente),
                    firma_cliente_b64    = COALESCE(NULLIF(TRIM($2), ''), firma_cliente_b64),
                    nombre_ing           = COALESCE(NULLIF(TRIM($3), ''), nombre_ing),
                    puesto_ing           = COALESCE(NULLIF(TRIM($4), ''), puesto_ing),
                    firma_cliente_nombre = COALESCE(NULLIF(TRIM($3), ''), firma_cliente_nombre),
                    estado               = CASE WHEN UPPER(COALESCE(estado, '')) LIKE '%COMPLET%' OR UPPER(COALESCE(estado, '')) LIKE '%CERRAD%' THEN estado ELSE 'FIRMADA' END,
                    updated_at           = NOW()
                WHERE id = $5
                """,
                f_tec,
                f_cli,
                nom_ing,
                puesto_ing,
                row["id"],
            )

        await guardar_respaldo_firma_inmutable(
            db,
            id_os=row["id"],
            folio_os=folio_os,
            estado="FIRMADA",
            firma_cliente_b64=f_cli,
            firma_tecnico_b64=f_tec,
            nombre_cliente_firma=nom_ing,
            puesto_cliente_firma=puesto_ing,
            origen="upload_firmas",
            creado_por=str(current_user.get("nombre_completo") or current_user.get("username") or "").strip(),
        )

        if f_cli and str(f_cli).strip():
            _fir_dt_uf = parsear_timestamp_mexico_naive(getattr(payload, "fecha_conclusion", None) or getattr(payload, "firmado_at", None)) or now_mexico_naive()
            _fs_uf, _orig_uf = resolver_fecha_servicio_protegida(
                row.get("fecha_servicio") or row.get("fecha"),
                row.get("fecha_servicio_origen"),
                getattr(payload, "fecha_servicio", None) or getattr(payload, "fecha", None),
                es_firma_o_cierre=True,
                fallback_hoy_si_vacio=True,
            )
            try:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET firmado_at            = COALESCE(firmado_at, $1),
                        fecha_conclusion      = COALESCE(fecha_conclusion, $1),
                        fecha_servicio        = COALESCE(fecha_servicio, $2),
                        fecha                 = COALESCE(fecha_servicio, $2, fecha),
                        fecha_servicio_origen = COALESCE(fecha_servicio_origen, $3)
                    WHERE id = $4
                    """,
                    _fir_dt_uf, _fs_uf, _orig_uf, row["id"],
                )
            except Exception:
                pass

        logger.info("Firmas subidas para folio=%s por tecnico_id=%s", folio_os, id_tecnico)
        return {
            "detail":       "Firmas registradas. Estado actualizado a FIRMADA.",
            "folio_os":     folio_os,
            "nuevo_estado": "FIRMADA",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SYNC ERROR] Falla en upload_firmas: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code = status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail      = f"Error en servidor: {str(e)}",
        )


@router.get(
    "/folio-lock",
    response_model = FolioLockResponse,
    summary        = "Reservar el siguiente folio para uso offline",
)
async def folio_lock(
    tipo:         str         = Query(..., pattern="^(OS|RMA|RE|OSOB|OSOCC|OSOI|OSOCS|LV|LP)$"),
    db            = Depends(get_db),
    current_user: dict = Depends(require_roles("servicio", "logistica", "admin")),
) -> FolioLockResponse:
    """
    Genera y reserva el siguiente folio consecutivo para que la tablet
    pueda asignárselo a una OS creada sin conexión.

    El folio se genera con la función generate_folio() de PostgreSQL
    (atómica, sin condición de carrera).

    La tablet debe almacenar este folio en su SQLite offline y enviarlo
    en el primer push de sync.
    """
    import datetime as dt
    anio = dt.date.today().year
    folio: str = await db.fetchval(
        "SELECT generate_folio($1::VARCHAR, $2::SMALLINT)",
        tipo, anio,
    )
    if tipo.upper() in ("OSOB", "OSOCC", "OSOI", "OSOCS") and folio:
        try:
            parts = str(folio).split("-")
            if len(parts) == 3:
                folio = f"{tipo.upper()}-{parts[1]}-{int(parts[2]):03d}"
        except Exception:
            pass
    logger.info(
        "Folio reservado offline: %s por usuario=%s",
        folio, current_user["username"]
    )
    return FolioLockResponse(folio=folio, tipo=tipo)


@router.patch("/{folio_os:path}/pendiente-firma", summary="Guardar OS terminada como Pendiente de Firma (alias)")
@router.post("/{folio_os:path}/pendiente-firma", include_in_schema=False)
async def sync_pendiente_firma_alias(
    folio_os: str,
    body: Optional[dict] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import PendienteFirmaBody, ejecutar_pendiente_firma
    parsed = PendienteFirmaBody(**(body or {}))
    return await ejecutar_pendiente_firma(normalizar_folio_param(folio_os), parsed, db, current_user)


@router.patch("/{folio_os:path}/asignar-firma", summary="Asignar técnico para recabar firma sin cambiar responsable (alias Admin)")
@router.post("/{folio_os:path}/asignar-firma", include_in_schema=False)
async def sync_asignar_firma_alias(
    folio_os: str,
    body: dict,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    from pesa_api.routers.catalogos import AsignarFirmaBody, ejecutar_asignar_firma_orden
    parsed = AsignarFirmaBody(**body)
    return await ejecutar_asignar_firma_orden(normalizar_folio_param(folio_os), parsed, db, current_user)


@router.get("/equipos", summary="Sincronización ligera del catálogo autónomo de básculas y su historial (Offline-First)")
async def sync_equipos_catalogo(
    limit: int = Query(2500, ge=1, le=5000),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retorna fichas activas de `equipos_cliente` y eventos recientes de
    `equipos_historial` sin blobs Base64 para cacheo SQLite en Android.
    """
    import datetime as _dt
    import sys as _sys
    from pathlib import Path as _Path
    _srv_dir = str(_Path(__file__).resolve().parents[2] / "servicios_pesa")
    if _srv_dir not in _sys.path:
        _sys.path.insert(0, _srv_dir)
    from services.equipo_service import asegurar_tablas_equipos_async, formatear_resumen_celdas

    await asegurar_tablas_equipos_async(db)
    eq_rows = await db.fetch(
        """
        SELECT
            ec.id, ec.cliente_id,
            COALESCE(NULLIF(TRIM(ec.cliente_nombre), ''), cl.razon_social, '') AS cliente_nombre,
            ec.sucursal_id,
            COALESCE(NULLIF(TRIM(ec.sucursal_nombre), ''), cs.nombre_sucursal, '') AS sucursal_nombre,
            ec.id_equipo, ec.id_equipo_norm, ec.numero_serie, ec.numero_serie_norm,
            ec.marca, ec.modelo, ec.ubicacion, ec.tipo_instrumento,
            ec.capacidad_max, ec.division_min, ec.unidad, ec.funcionamiento,
            ec.puntos_apoyo, ec.aplica_excentricidad, ec.motivo_no_excentricidad,
            ec.aplica_cargas_sustitucion,
            COALESCE(ec.es_multi_intervalo, FALSE) AS es_multi_intervalo,
            COALESCE(ec.intervalos_json, '') AS intervalos_json,
            ec.indicador_marca, ec.indicador_modelo, ec.indicador_sn,
            ec.celda_marca, ec.celda_modelo, ec.celda_capacidad, ec.celda_cantidad, ec.celda_tipo,
            ec.caja_sumas_marca, ec.caja_sumas_modelo, ec.caja_sumas_canales,
            ec.observaciones_tecnicas,
            ec.ultimo_folio, ec.ultimo_tipo_doc, ec.ultima_fecha_servicio,
            ec.ultimo_tecnico_id, ec.ultimo_tecnico_nombre,
            ec.ultima_revision_folio, ec.ultima_revision_fecha, ec.ultima_revision_tecnico,
            ec.total_servicios, ec.updated_at
        FROM equipos_cliente ec
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ec.cliente_id
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = ec.sucursal_id
        WHERE ec.activo IS NOT FALSE
        ORDER BY ec.ultima_fecha_servicio DESC NULLS LAST, ec.id DESC
        LIMIT $1
        """,
        limit,
    )
    equipos_out: list[dict[str, Any]] = []
    eq_ids: list[int] = []
    for r in eq_rows:
        d = dict(r)
        d["resumen_celdas"] = formatear_resumen_celdas(d)
        try:
            from nom010_engine import parse_intervalos_lista as _parse_iv_cat
            _iv_c = _parse_iv_cat(d.get("intervalos_json") or d.get("intervalos"))
            _mi_c = bool(d.get("es_multi_intervalo")) and len(_iv_c) >= 2
            d["es_multi_intervalo"] = _mi_c
            d["intervalos"] = _iv_c if _mi_c else []
            d["intervalos_json"] = json.dumps(_iv_c, ensure_ascii=False) if _mi_c else "[]"
        except Exception:
            d["es_multi_intervalo"] = bool(d.get("es_multi_intervalo"))
            d["intervalos"] = []
        for df in ("ultima_fecha_servicio", "ultima_revision_fecha", "updated_at"):
            v = d.get(df)
            if isinstance(v, _dt.datetime):
                d[df] = v.isoformat()
            elif isinstance(v, _dt.date):
                d[df] = v.isoformat()[:10]
        equipos_out.append(d)
        eq_ids.append(int(d["id"]))

    hist_out: list[dict[str, Any]] = []
    if eq_ids:
        hist_rows = await db.fetch(
            """
            SELECT id, equipo_id, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
                   tipo_servicio, estado, resumen_tecnico, celdas_snapshot, pdf_url
            FROM equipos_historial
            WHERE equipo_id = ANY($1::int[])
            ORDER BY fecha DESC NULLS LAST, id DESC
            LIMIT 6000
            """,
            eq_ids,
        )
        for h in hist_rows:
            hd = dict(h)
            if isinstance(hd.get("fecha"), _dt.datetime):
                hd["fecha"] = hd["fecha"].isoformat()[:10]
            elif isinstance(hd.get("fecha"), _dt.date):
                hd["fecha"] = hd["fecha"].isoformat()[:10]
            hist_out.append(hd)

    return {
        "total": len(equipos_out),
        "equipos": equipos_out,
        "historial": hist_out,
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }


OSCompleta.model_rebuild()
