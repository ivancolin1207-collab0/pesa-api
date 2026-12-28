"""
pesa_api/routers/catalogos.py — Endpoints de catálogos de la tablet PESA.

Expone:
  GET  /api/v1/clientes           → Lista de clientes (cat_clientes)
  GET  /api/v1/tecnicos           → Lista de técnicos activos (cat_tecnicos)
  GET  /api/v1/tipos-servicio     → Tipos de servicio (cat_tipo_servicio)
  GET  /api/v1/tipos-instrumento  → Tipos de instrumento (cat_tipo_instrumento)
  POST /api/v1/ordenes            → Crear nueva Orden de Servicio
  POST /api/v1/ordenes/{id}/adjunto → Adjuntar escaneo a una OS
"""
from __future__ import annotations

import asyncio
import os
import json
import sys
import uuid
import base64
import logging
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

_SERVICIOS_DIR_CAT = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR_CAT not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR_CAT)

from services.control_recepcion_service import (  # noqa: E402
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.folio_2027_service import (  # noqa: E402
    asegurar_secuencias_folios_pg_async,
    normalizar_folio_param,
    previsualizar_folios_2027_async,
    reservar_folios_2027_async,
    resolver_anio_folio,
    sanitizar_folio_archivo,
)
from services.lote_format import formatear_resumen_lote  # noqa: E402
from nom010_engine import normalizar_intervalos, parse_intervalos_lista  # noqa: E402
from services.dashboard_vendedores_service import (  # noqa: E402
    DDL_VENDEDORES_PG,
    VENDEDOR_DEFAULT,
    VENDEDORES_OFICIALES,
    normalizar_vendedor_solicitante,
)

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Response, UploadFile, Request, status
from pydantic import BaseModel, ConfigDict, Field

from pesa_api.core.config import settings
from pesa_api.core.data_safety import (
    clean_non_empty_b64,
    clean_non_empty_str,
    guardar_respaldo_firma_inmutable,
    merge_datos_json_never_wipe,
    proteger_estado_no_downgrade,
    resolver_fecha_servicio_protegida,
)
from pesa_api.core.database import get_db
from pesa_api.core.security import (
    es_admin,
    get_current_user,
    get_optional_user,
    id_tecnico_de,
    require_roles,
    tiene_visibilidad_global,
    verificar_acceso_os,
)

logger = logging.getLogger("pesa_api.catalogos")
router = APIRouter()


# ── Schemas ────────────────────────────────────────────────────────────────────

class ClienteOut(BaseModel):
    id:                 int
    nombre:             str        # alias de razon_social
    razon_social:       str
    correo:             Optional[str] = ""
    email:              Optional[str] = ""
    correos_frecuentes: List[str] = []
    rfc:                Optional[str] = None
    telefono:           Optional[str] = None
    direccion:          Optional[str] = None
    activo:             bool = True
    sucursales:         List[Dict[str, Any]] = []


class TecnicoOut(BaseModel):
    id:              int
    nombre_completo: str
    usuario:         str
    rol:             Optional[str] = None
    activo:          bool = True


class TipoServicioOut(BaseModel):
    id:          int
    nombre:      str
    descripcion: Optional[str] = None


class TipoInstrumentoOut(BaseModel):
    id:          int
    nombre:      str
    descripcion: Optional[str] = None


class CrearOrdenBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    tipo:                    str = "Individual"   # Individual | Lote
    modalidad:               str = "Digital"      # Digital | Físico | Híbrido
    tipo_documento:          Optional[str] = None # OS | RMA | RE | OSOB | OSOCC | OSOI | OSOCS | LV | LP
    folio_inicial:           Optional[str] = None # Ej: OS-26-863 (editable)
    folio_base:              Optional[str] = None # Alias Windows
    id_cliente:              Optional[int] = None
    cliente_id:              Optional[int] = None
    sucursal_id:             Optional[int] = None
    sucursal:                Optional[str] = None
    direccion:               Optional[str] = None
    id_tecnico:              Optional[int] = None
    tecnico_id:              Optional[int] = None
    id_tipo_servicio:        Optional[int] = None
    tipo_servicio:           Optional[str] = None
    id_tipo_instrumento:     Optional[int] = None
    tipo_instrumento:        Optional[str] = None
    tipo_instrumento_otro:   Optional[str] = None
    fecha:                   Optional[str] = None
    observaciones:           Optional[str] = None
    observaciones_tecnico:   Optional[str] = None
    notas:                   Optional[str] = None
    cantidad:                int = 1              # 1..100
    # Datos RMA y campos genéricos
    partidas:                Optional[Any] = None
    refacciones:             Optional[Any] = None
    items:                   Optional[Any] = None
    datos_tecnicos_json:     Optional[Any] = None
    nombre_receptor:         Optional[str] = None
    puesto_receptor:         Optional[str] = None
    origen_celda:            Optional[str] = None
    # Soporte de compatibilidad para Lote Mixto vía /ordenes/lote
    items_lote:              Optional[List[Dict[str, Any]]] = None
    # Datos parciales o completos del instrumento (asignación temporal o completa)
    marca:                   Optional[str] = None
    modelo:                  Optional[str] = None
    serie:                   Optional[str] = None
    ns:                      Optional[str] = None
    id_indicador:            Optional[str] = None
    id_equipo:               Optional[str] = None
    capacidad_maxima:        Optional[Union[float, str]] = None
    division_minima:         Optional[Union[float, str]] = None
    ubicacion:               Optional[str] = None
    numero_cca:              Optional[str] = None
    numero_dve:              Optional[str] = None
    dve:                     Optional[str] = None
    inicial_calibrador:      Optional[str] = None
    holograma_anterior:      Optional[str] = None
    holograma_actualizado:   Optional[str] = None
    aplica_excentricidad:    Optional[bool] = True
    motivo_no_excentricidad: Optional[str] = None
    excentricidad_icono:     Optional[str] = None
    excentricidad_otro_especificacion: Optional[str] = None
    puntos_excentricidad:    Optional[int] = None
    filas_excentricidad:     Optional[int] = None
    puntos_exactitud:        Optional[int] = None
    pts_exactitud:           Optional[int] = None
    geometria_puntos:        Optional[str] = None
    geometria_plataforma:    Optional[str] = None
    num_secciones:           Optional[int] = None
    usa_sustitucion:         Optional[bool] = None
    aplica_sustitucion:      Optional[bool] = None
    aplica_cargas_sustitucion: Optional[bool] = None
    aplica_enlaces_sustitucion: Optional[bool] = None
    cantidad_enlaces:        Optional[int] = None
    num_enlaces_sustitucion: Optional[int] = None
    num_enlaces:             Optional[int] = None
    unidad_medida:           Optional[str] = "kg"
    es_multi_intervalo:      Optional[bool] = False
    intervalos:              Optional[List[dict]] = None
    intervalos_json:         Optional[Union[str, List[dict]]] = None
    correo_destino:          Optional[str] = None
    correo_cliente:          Optional[str] = None
    entrenamiento:           Optional[bool] = False
    es_entrenamiento:        Optional[bool] = False
    vendedor_solicitante:    Optional[str] = None
    # OSOCC multi-celda (1..50 celdas en 1 solo folio/PDF)
    cantidad_celdas:         Optional[int] = 1
    celda_marca:             Optional[str] = None
    celda_modelo:            Optional[str] = None
    celda_capacidad:         Optional[Union[float, str]] = None
    celda_unidad_capacidad:  Optional[str] = "kg"
    destino_celda:           Optional[str] = None
    cliente_destino:         Optional[str] = None
    celdas:                  Optional[List[Dict[str, Any]]] = None
    # OSOI / OSOCS multi-equipo (1..50 indicadores o cajas sumadoras en 1 folio/PDF)
    origen:                  Optional[str] = None
    referencia:              Optional[str] = None
    observaciones_generales: Optional[str] = None
    cantidad_indicadores:    Optional[int] = 1
    indicadores:             Optional[List[Dict[str, Any]]] = None
    cantidad_cajas:          Optional[int] = 1
    cajas_sumadoras:         Optional[List[Dict[str, Any]]] = None
    # Lista por instrumento para lotes 1:1 con Windows (Instrumento 1 .. N)
    equipos:                 Optional[list[dict]] = None


class CrearLoteMixtoItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    tipo_documento:          str
    cantidad:                int = 1
    tipo_servicio:           Optional[str] = None
    id_tipo_servicio:        Optional[int] = None
    observaciones:           Optional[str] = None
    observaciones_tecnico:   Optional[str] = None
    notas:                   Optional[str] = None
    partidas:                Optional[Any] = None
    refacciones:             Optional[Any] = None
    items:                   Optional[Any] = None
    equipos:                 Optional[List[Dict[str, Any]]] = None
    origen:                  Optional[str] = None
    destino_celda:           Optional[str] = None
    origen_celda:            Optional[str] = None
    cliente_destino:         Optional[str] = None
    referencia:              Optional[str] = None
    observaciones_generales: Optional[str] = None
    cantidad_celdas:         Optional[int] = 1
    celdas:                  Optional[List[Dict[str, Any]]] = None
    cantidad_indicadores:    Optional[int] = 1
    indicadores:             Optional[List[Dict[str, Any]]] = None
    cantidad_cajas:          Optional[int] = 1
    cajas_sumadoras:         Optional[List[Dict[str, Any]]] = None
    datos_tecnicos_json:     Optional[Any] = None


class CrearLoteMixtoBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    modalidad:               str = "DIGITAL"
    es_entrenamiento:        Optional[bool] = False
    entrenamiento:           Optional[bool] = False
    cliente_id:              Optional[int] = None
    id_cliente:              Optional[int] = None
    sucursal_id:             Optional[int] = None
    id_sucursal:             Optional[int] = None
    sucursal:                Optional[str] = None
    direccion:               Optional[str] = None
    tecnico_id:              Optional[int] = None
    id_tecnico:              Optional[int] = None
    fecha:                   Optional[str] = None
    correo_cliente:          Optional[str] = None
    correo_destino:          Optional[str] = None
    observaciones:           Optional[str] = None
    observaciones_tecnico:   Optional[str] = None
    notas:                   Optional[str] = None
    partidas:                Optional[Any] = None
    refacciones:             Optional[Any] = None
    origen:                  Optional[str] = None
    destino_celda:           Optional[str] = None
    origen_celda:            Optional[str] = None
    cliente_destino:         Optional[str] = None
    referencia:              Optional[str] = None
    observaciones_generales: Optional[str] = None
    vendedor_solicitante:    Optional[str] = None
    items:                   List[CrearLoteMixtoItem] = Field(default_factory=list)


class ActualizarInstrumentoBody(BaseModel):
    marca:                   Optional[str] = None
    modelo:                  Optional[str] = None
    serie:                   Optional[str] = None
    ns:                      Optional[str] = None
    id_indicador:            Optional[str] = None
    id_equipo:               Optional[str] = None
    capacidad_maxima:        Optional[Union[float, str]] = None
    alcance_max:             Optional[Union[float, str]] = None
    division_minima:         Optional[Union[float, str]] = None
    div_minima:              Optional[Union[float, str]] = None
    ubicacion:               Optional[str] = None
    tipo_instrumento:        Optional[str] = None
    tipo_instrumento_otro:   Optional[str] = None
    numero_cca:              Optional[str] = None
    cca:                     Optional[str] = None
    numero_dve:              Optional[str] = None
    folio_dve:               Optional[str] = None
    aplica_excentricidad:    Optional[bool] = None
    motivo_no_excentricidad: Optional[str] = None
    excentricidad_icono:     Optional[str] = None
    excentricidad_otro_especificacion: Optional[str] = None
    puntos_excentricidad:    Optional[int] = None
    filas_excentricidad:     Optional[int] = None
    puntos_exactitud:        Optional[int] = None
    pts_exactitud:           Optional[int] = None
    geometria_puntos:        Optional[str] = None
    geometria_plataforma:    Optional[str] = None
    usa_sustitucion:         Optional[bool] = None
    aplica_sustitucion:      Optional[bool] = None
    aplica_cargas_sustitucion: Optional[bool] = None
    aplica_enlaces_sustitucion: Optional[bool] = None
    cantidad_enlaces:        Optional[int] = None
    num_enlaces_sustitucion: Optional[int] = None
    num_enlaces:             Optional[int] = None
    unidad_medida:           Optional[str] = None
    es_multi_intervalo:      Optional[bool] = None
    intervalos:              Optional[List[dict]] = None
    intervalos_json:         Optional[Union[str, List[dict]]] = None
    holograma_anterior:      Optional[str] = None
    holograma_actualizado:   Optional[str] = None
    sucursal_id:             Optional[int] = None
    estatus:                 Optional[str] = None
    correo_destino:          Optional[str] = None
    correo_cliente:          Optional[str] = None
    sin_correo_cliente:      Optional[bool] = None
    motivo_sin_correo:       Optional[str] = None


def _limpiar_num_reg(val: Optional[str]) -> str:
    import re
    s = str(val or "").strip()
    if not s or s.lower() in {"none", "null", "n/a", "na", "--", "-"}:
        return ""
    if re.match(r"^(CCA|DVE)\.\d{2}\.?$", s, flags=re.IGNORECASE):
        return ""
    return s


def _norm_div_min_str(raw_val) -> str:
    if raw_val is None:
        return ""
    import re
    s = str(raw_val).strip()
    if not s:
        return ""
    m = re.match(r"^([+-]?\d+(?:[.,]\d+)?)\s*(.*)$", s)
    if not m:
        return s
    try:
        val = float(m.group(1).replace(",", "."))
    except ValueError:
        return s
    unidad = m.group(2).strip()
    limpio = f"{val:.6f}".rstrip("0").rstrip(".")
    return f"{limpio} {unidad}".strip() if unidad else limpio


def _parse_float_opt(raw_val) -> Optional[float]:
    if raw_val is None:
        return None
    import re
    s = str(raw_val).strip()
    if not s:
        return None
    m = re.match(r"^([+-]?\d+(?:[.,]\d+)?)", s)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _construir_etiqueta_instrumento_dict(orden: dict) -> str:
    folio = str(orden.get("folio") or orden.get("folio_os") or "").strip()
    invalidos = {"", "none", "null", "sin id", "sin modelo", "sin serie", "n/a", "na", "--"}
    partes = [folio] if folio else []
    for aliases in (
        ("marca",),
        ("modelo",),
        ("serie", "ns"),
        ("id_indicador", "id_equipo"),
        ("ubicacion",),
    ):
        val = ""
        for k in aliases:
            cand = str(orden.get(k) or "").strip()
            if cand and cand.lower() not in invalidos:
                val = cand
                break
        if val:
            partes.append(val)
    return " - ".join(partes)


# ── Catálogos ──────────────────────────────────────────────────────────────────

_EMAIL_VALID_RE = None


def _extraer_correos_validos_lista(raw_val: Any) -> list[str]:
    """Extrae correos válidos deduplicados separando por coma/punto y coma y excluyendo remitentes internos."""
    global _EMAIL_VALID_RE
    import re
    if _EMAIL_VALID_RE is None:
        _EMAIL_VALID_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
    if not raw_val:
        return []
    partes = re.split(r"[,;\s]+", str(raw_val).strip())
    excluidos = {
        "ivancolin1207@gmail.com",
        "recepcion@basculaspesa.com.mx",
    }
    vistos: set[str] = set()
    salida: list[str] = []
    for p in partes:
        cand = p.strip().strip("<>\"'()")
        low = cand.lower()
        if not cand or low in excluidos or low.startswith("pendiente"):
            continue
        if _EMAIL_VALID_RE.match(cand) and low not in vistos:
            vistos.add(low)
            salida.append(cand)
    return salida


async def obtener_clientes_con_sucursales_reales(
    db,
    activo: Optional[bool] = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Consulta exactamente las tablas reales de PostgreSQL usadas por el .exe de Windows
    (cat_clientes + cliente_sucursales), deduplicando registros repetidos y garantizando
    que cada cliente incluya sus llaves estándar:
      {id, nombre, razon_social, correo, email, rfc, telefono, direccion, activo, sucursales}
    y cada sucursal incluya:
      {id, sucursal_id, cliente_id, cliente_nombre, nombre, nombre_sucursal, planta,
       direccion, correo, contacto, contacto_nombre, telefono, contacto_telefono, activo}.
    Si un cliente tiene dirección en cat_clientes.direccion y no está repetida en
    cliente_sucursales, se incorpora automáticamente a su lista `sucursales`.
    """
    if activo is True:
        where_cli = "WHERE activo IS NOT FALSE"
    elif activo is False:
        where_cli = "WHERE activo = FALSE"
    else:
        where_cli = ""

    try:
        rows_cli = await db.fetch(
            f"""
            SELECT DISTINCT ON (id)
                   id,
                   COALESCE(razon_social, '')   AS razon_social,
                   COALESCE(direccion, '')      AS direccion,
                   COALESCE(municipio, '')      AS municipio,
                   COALESCE(estado_rep, '')     AS estado_rep,
                   COALESCE(codigo_postal, '')  AS codigo_postal,
                   COALESCE(telefono, '')       AS telefono,
                   COALESCE(email, '')          AS email,
                   COALESCE(rfc, '')            AS rfc,
                   COALESCE(contacto_nombre,'') AS contacto_nombre,
                   COALESCE(activo, TRUE)       AS activo
            FROM cat_clientes
            {where_cli}
            ORDER BY id ASC
            """
        )
    except Exception as exc_cli:
        logger.warning("[CLIENTES] Fallback consulta cat_clientes: %s", exc_cli)
        rows_cli = await db.fetch(
            f"""
            SELECT DISTINCT ON (id)
                   id,
                   COALESCE(razon_social, '') AS razon_social,
                   COALESCE(direccion, '')    AS direccion,
                   '' AS municipio, '' AS estado_rep, '' AS codigo_postal,
                   COALESCE(telefono, '')     AS telefono,
                   '' AS email,
                   COALESCE(rfc, '')          AS rfc,
                   '' AS contacto_nombre,
                   COALESCE(activo, TRUE)     AS activo
            FROM cat_clientes
            {where_cli}
            ORDER BY id ASC
            """
        )

    # Agrupar clientes por razon_social normalizada (igual que batch_generator_widget.py en Windows)
    # conservando el mapeo de todos los IDs duplicados hacia el cliente canónico.
    canonical_by_norm: dict[str, dict[str, Any]] = {}
    id_to_canonical_id: dict[int, int] = {}

    for r in rows_cli:
        cid = int(r["id"])
        razon = str(r["razon_social"] or "").strip()
        if not razon:
            continue
        norm_name = " ".join(razon.lower().split())

        dir_base = str(r["direccion"] or "").strip()
        muni = str(r["municipio"] or "").strip()
        edo = str(r["estado_rep"] or "").strip()
        cp = str(r["codigo_postal"] or "").strip()
        if not dir_base and (muni or edo or cp):
            dir_base = ", ".join(p for p in (muni, edo, f"C.P. {cp}" if cp else "") if p)

        correo_c = str(r["email"] or "").strip()
        rfc_c = str(r["rfc"] or "").strip()
        tel_c = str(r["telefono"] or "").strip()
        cont_c = str(r["contacto_nombre"] or "").strip()

        if norm_name not in canonical_by_norm:
            canonical_by_norm[norm_name] = {
                "id": cid,
                "nombre": razon,
                "razon_social": razon,
                "correo": correo_c,
                "email": correo_c,
                "rfc": rfc_c,
                "telefono": tel_c,
                "direccion": dir_base,
                "contacto_nombre": cont_c,
                "activo": bool(r["activo"]),
                "_all_dirs": [dir_base] if dir_base else [],
                "sucursales": [],
            }
            id_to_canonical_id[cid] = cid
        else:
            canon = canonical_by_norm[norm_name]
            id_to_canonical_id[cid] = int(canon["id"])
            if not canon["correo"] and correo_c:
                canon["correo"] = correo_c
                canon["email"] = correo_c
            if not canon["rfc"] and rfc_c:
                canon["rfc"] = rfc_c
            if not canon["telefono"] and tel_c:
                canon["telefono"] = tel_c
            if not canon["direccion"] and dir_base:
                canon["direccion"] = dir_base
            if dir_base and dir_base not in canon["_all_dirs"]:
                canon["_all_dirs"].append(dir_base)

    canon_by_id: dict[int, dict[str, Any]] = {int(c["id"]): c for c in canonical_by_norm.values()}
    seen_suc_per_cli: dict[int, set[tuple[str, str]]] = {cid: set() for cid in canon_by_id}
    flat_sucursales: list[dict[str, Any]] = []

    try:
        rows_suc = await db.fetch(
            """
            SELECT DISTINCT ON (cs.id)
                   cs.id,
                   cs.cliente_id,
                   COALESCE(cs.nombre_sucursal, '')   AS nombre_sucursal,
                   COALESCE(cs.direccion, '')         AS direccion,
                   COALESCE(cs.contacto_nombre, '')   AS contacto_nombre,
                   COALESCE(cs.contacto_telefono, '') AS contacto_telefono,
                   COALESCE(cs.email, '')             AS email,
                   COALESCE(cs.activo, TRUE)          AS activo
            FROM cliente_sucursales cs
            WHERE cs.activo IS NOT FALSE
            ORDER BY cs.id ASC
            """
        )
    except Exception:
        try:
            rows_suc = await db.fetch(
                """
                SELECT DISTINCT ON (cs.id)
                       cs.id,
                       cs.cliente_id,
                       COALESCE(cs.nombre_sucursal, '')   AS nombre_sucursal,
                       COALESCE(cs.direccion, '')         AS direccion,
                       COALESCE(cs.contacto_nombre, '')   AS contacto_nombre,
                       COALESCE(cs.contacto_telefono, '') AS contacto_telefono,
                       '' AS email,
                       COALESCE(cs.activo, TRUE)          AS activo
                FROM cliente_sucursales cs
                WHERE cs.activo IS NOT FALSE
                ORDER BY cs.id ASC
                """
            )
        except Exception as exc_s2:
            logger.warning("[CLIENTES] Error consultando cliente_sucursales: %s", exc_s2)
            rows_suc = []

    for rs in rows_suc:
        raw_cid = rs["cliente_id"]
        if raw_cid is None:
            continue
        target_cid = id_to_canonical_id.get(int(raw_cid), int(raw_cid))
        cli_obj = canon_by_id.get(target_cid)
        cli_nom = str(cli_obj["razon_social"]) if cli_obj else ""

        snom = str(rs["nombre_sucursal"] or "").strip()
        sdir = str(rs["direccion"] or "").strip()
        if not snom and not sdir:
            continue
        effective_nom = snom or sdir
        effective_dir = sdir or snom
        dedup_key = (effective_nom.lower(), effective_dir.lower())
        if target_cid in seen_suc_per_cli and dedup_key in seen_suc_per_cli[target_cid]:
            continue
        seen_suc_per_cli.setdefault(target_cid, set()).add(dedup_key)

        scorr = str(rs["email"] or (cli_obj["correo"] if cli_obj else "") or "").strip()
        scont = str(rs["contacto_nombre"] or "").strip()
        stel = str(rs["contacto_telefono"] or "").strip()
        sid = int(rs["id"])

        suc_entry = {
            "id": sid,
            "sucursal_id": sid,
            "cliente_id": target_cid,
            "cliente_nombre": cli_nom,
            "nombre": effective_nom,
            "nombre_sucursal": effective_nom,
            "planta": effective_nom,
            "direccion": effective_dir,
            "correo": scorr,
            "contacto": scont,
            "contacto_nombre": scont,
            "telefono": stel,
            "contacto_telefono": stel,
            "activo": bool(rs["activo"]),
        }
        flat_sucursales.append(suc_entry)
        if cli_obj is not None:
            cli_obj["sucursales"].append(suc_entry)

    # Incluir direcciones guardadas directamente en cat_clientes.direccion cuando no existan ya en cliente_sucursales
    for cid, cli_obj in canon_by_id.items():
        existing_dirs = {
            str(s.get("direccion") or "").strip().lower()
            for s in cli_obj["sucursales"]
            if str(s.get("direccion") or "").strip()
        } | {
            str(s.get("nombre") or "").strip().lower()
            for s in cli_obj["sucursales"]
            if str(s.get("nombre") or "").strip()
        }
        for idx_d, d_txt in enumerate(cli_obj.pop("_all_dirs", [])):
            d_clean = d_txt.strip()
            if not d_clean or d_clean.lower() in existing_dirs:
                continue
            existing_dirs.add(d_clean.lower())
            planta_lbl = "Matriz / Principal" if idx_d == 0 and not cli_obj["sucursales"] else d_clean
            fallback_suc = {
                "id": None,
                "sucursal_id": None,
                "cliente_id": cid,
                "cliente_nombre": cli_obj["razon_social"],
                "nombre": d_clean if len(d_clean) <= 80 else planta_lbl,
                "nombre_sucursal": planta_lbl,
                "planta": planta_lbl,
                "direccion": d_clean,
                "correo": cli_obj["correo"],
                "contacto": cli_obj.get("contacto_nombre", ""),
                "contacto_nombre": cli_obj.get("contacto_nombre", ""),
                "telefono": cli_obj["telefono"],
                "contacto_telefono": cli_obj["telefono"],
                "activo": True,
            }
            cli_obj["sucursales"].append(fallback_suc)
            flat_sucursales.append(fallback_suc)

        cli_obj["sucursales"].sort(key=lambda s: str(s.get("nombre") or "").lower())

    # Enriquecer clientes y sucursales con correos_frecuentes reales deduplicados
    # (cat_clientes.email + cliente_sucursales.email + últimos correos enviados en ordenes_servicio)
    hist_por_cid: dict[int, list[str]] = {}
    hist_por_nom: dict[str, list[str]] = {}
    hist_por_suc: dict[int, list[str]] = {}
    try:
        rows_hist_mail = await db.fetch(
            """
            SELECT id_cliente,
                   sucursal_id,
                   COALESCE(TRIM(cliente), '') AS cliente_txt,
                   COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) AS correo_raw
            FROM ordenes_servicio
            WHERE COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) LIKE '%@%'
              AND COALESCE(es_entrenamiento, FALSE) = FALSE
              AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
            ORDER BY fecha_envio_correo DESC NULLS LAST, updated_at DESC NULLS LAST, id DESC
            LIMIT 1500
            """
        )
        for rm in rows_hist_mail:
            validos = _extraer_correos_validos_lista(rm["correo_raw"])
            if not validos:
                continue
            raw_c = rm["id_cliente"]
            if raw_c is not None:
                c_canon = id_to_canonical_id.get(int(raw_c), int(raw_c))
                lst_c = hist_por_cid.setdefault(c_canon, [])
                for em in validos:
                    if em.lower() not in {x.lower() for x in lst_c} and len(lst_c) < 8:
                        lst_c.append(em)
            c_txt = " ".join(str(rm["cliente_txt"] or "").lower().split())
            if c_txt:
                lst_n = hist_por_nom.setdefault(c_txt, [])
                for em in validos:
                    if em.lower() not in {x.lower() for x in lst_n} and len(lst_n) < 8:
                        lst_n.append(em)
            raw_s = rm["sucursal_id"]
            if raw_s is not None:
                sid_m = int(raw_s)
                lst_s = hist_por_suc.setdefault(sid_m, [])
                for em in validos:
                    if em.lower() not in {x.lower() for x in lst_s} and len(lst_s) < 6:
                        lst_s.append(em)
    except Exception as exc_hm:
        logger.debug("[CLIENTES] Historial de correos frecuentes omitido: %s", exc_hm)

    for cid, cli_obj in canon_by_id.items():
        frec_cli: list[str] = []
        seen_frec: set[str] = set()

        def _push_mail(val_str: Any):
            for em in _extraer_correos_validos_lista(val_str):
                if em.lower() not in seen_frec and len(frec_cli) < 8:
                    seen_frec.add(em.lower())
                    frec_cli.append(em)

        _push_mail(cli_obj.get("correo"))
        for s in cli_obj["sucursales"]:
            _push_mail(s.get("correo"))
        for em in hist_por_cid.get(cid, []):
            _push_mail(em)
        norm_c = " ".join(str(cli_obj.get("razon_social") or "").lower().split())
        for em in hist_por_nom.get(norm_c, []):
            _push_mail(em)

        cli_obj["correos_frecuentes"] = frec_cli
        if not cli_obj.get("correo") and frec_cli:
            cli_obj["correo"] = frec_cli[0]
            cli_obj["email"] = frec_cli[0]

        for s in cli_obj["sucursales"]:
            frec_s: list[str] = []
            seen_s: set[str] = set()
            for em in _extraer_correos_validos_lista(s.get("correo")):
                if em.lower() not in seen_s:
                    seen_s.add(em.lower())
                    frec_s.append(em)
            sid_v = s.get("id")
            if sid_v is not None:
                for em in hist_por_suc.get(int(sid_v), []):
                    if em.lower() not in seen_s and len(frec_s) < 6:
                        seen_s.add(em.lower())
                        frec_s.append(em)
            for em in frec_cli:
                if em.lower() not in seen_s and len(frec_s) < 6:
                    seen_s.add(em.lower())
                    frec_s.append(em)
            s["correos_frecuentes"] = frec_s
            if not s.get("correo") and frec_s:
                s["correo"] = frec_s[0]

    clientes_sorted = sorted(canon_by_id.values(), key=lambda c: str(c["razon_social"]).lower())
    flat_sucursales.sort(key=lambda s: (str(s.get("cliente_nombre") or "").lower(), str(s.get("nombre") or "").lower()))
    return clientes_sorted, flat_sucursales


@router.get(
    "/clientes/{cliente_id}/correos",
    summary="Obtener correos frecuentes deduplicados de un cliente/sucursal",
    tags=["Catálogos"],
)
async def obtener_correos_frecuentes_cliente(
    cliente_id: int,
    sucursal_id: Optional[int] = None,
    cliente_nombre: Optional[str] = None,
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """
    Devuelve la lista deduplicada de correos frecuentes del cliente (cat_clientes.email,
    cliente_sucursales.email y los últimos correos enviados en ordenes_servicio).
    """
    from pesa_api.core.email_service import _ensure_email_columns
    await _ensure_email_columns(db)

    vistos: set[str] = set()
    frecuentes: list[str] = []

    def _agregar(raw_v: Any):
        for em in _extraer_correos_validos_lista(raw_v):
            if em.lower() not in vistos and len(frecuentes) < 10:
                vistos.add(em.lower())
                frecuentes.append(em)

    razon_lookup = (cliente_nombre or "").strip()
    if cliente_id > 0:
        try:
            r_cli = await db.fetchrow(
                "SELECT COALESCE(razon_social, '') AS razon_social, COALESCE(email, '') AS email FROM cat_clientes WHERE id = $1 LIMIT 1",
                cliente_id,
            )
            if r_cli:
                if not razon_lookup and r_cli["razon_social"]:
                    razon_lookup = str(r_cli["razon_social"]).strip()
                if sucursal_id is None:
                    _agregar(r_cli["email"])
        except Exception:
            pass

    if sucursal_id and sucursal_id > 0:
        try:
            r_suc = await db.fetchrow(
                "SELECT COALESCE(email, '') AS email FROM cliente_sucursales WHERE id = $1 LIMIT 1",
                sucursal_id,
            )
            if r_suc:
                _agregar(r_suc["email"])
            rows_os_suc = await db.fetch(
                """
                SELECT COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) AS correo
                FROM ordenes_servicio
                WHERE sucursal_id = $1
                  AND COALESCE(es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
                  AND COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) LIKE '%@%'
                ORDER BY fecha_envio_correo DESC NULLS LAST, updated_at DESC NULLS LAST, id DESC
                LIMIT 20
                """,
                sucursal_id,
            )
            for rs in rows_os_suc:
                _agregar(rs["correo"])
        except Exception:
            pass

    if cliente_id > 0:
        try:
            r_cli2 = await db.fetchrow("SELECT COALESCE(email, '') AS email FROM cat_clientes WHERE id = $1 LIMIT 1", cliente_id)
            if r_cli2:
                _agregar(r_cli2["email"])
            rows_sucs = await db.fetch(
                "SELECT COALESCE(email, '') AS email FROM cliente_sucursales WHERE cliente_id = $1 AND activo IS NOT FALSE",
                cliente_id,
            )
            for rs in rows_sucs:
                _agregar(rs["email"])
            rows_os_cli = await db.fetch(
                """
                SELECT COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) AS correo
                FROM ordenes_servicio
                WHERE id_cliente = $1
                  AND COALESCE(es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
                  AND COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) LIKE '%@%'
                ORDER BY fecha_envio_correo DESC NULLS LAST, updated_at DESC NULLS LAST, id DESC
                LIMIT 30
                """,
                cliente_id,
            )
            for ro in rows_os_cli:
                _agregar(ro["correo"])
        except Exception:
            pass

    if razon_lookup:
        try:
            rows_os_nom = await db.fetch(
                """
                SELECT COALESCE(NULLIF(TRIM(os.correo_destino), ''), NULLIF(TRIM(os.correo_cliente), '')) AS correo
                FROM ordenes_servicio os
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                WHERE (LOWER(TRIM(COALESCE(os.cliente, ''))) = LOWER(TRIM($1))
                       OR LOWER(TRIM(COALESCE(cl.razon_social, ''))) = LOWER(TRIM($1)))
                  AND COALESCE(os.es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
                  AND COALESCE(NULLIF(TRIM(os.correo_destino), ''), NULLIF(TRIM(os.correo_cliente), '')) LIKE '%@%'
                ORDER BY os.fecha_envio_correo DESC NULLS LAST, os.updated_at DESC NULLS LAST, os.id DESC
                LIMIT 30
                """,
                razon_lookup,
            )
            for rn in rows_os_nom:
                _agregar(rn["correo"])
        except Exception:
            pass

    return {
        "cliente_id": cliente_id,
        "cliente": razon_lookup,
        "correos_frecuentes": frecuentes,
        "correo_principal": frecuentes[0] if frecuentes else "",
    }


@router.get(
    "/clientes",
    response_model=list[ClienteOut],
    summary="Listar clientes con sus direcciones y sucursales",
    tags=["Catálogos"],
)
async def listar_clientes(
    activo: Optional[bool] = True,
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """
    Retorna todos los clientes de cat_clientes junto con sus sucursales/direcciones
    reales de cliente_sucursales y cat_clientes.direccion.
    """
    try:
        clientes_list, _ = await obtener_clientes_con_sucursales_reales(db, activo=activo)
        return clientes_list
    except Exception as exc:
        logger.error("[GET /clientes] Error al consultar clientes+direcciones: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Error al consultar catálogo de clientes: {exc}",
        )


@router.get(
    "/tecnicos",
    response_model=list[TecnicoOut],
    summary="Listar técnicos activos",
    tags=["Catálogos"],
)
async def listar_tecnicos(
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """Retorna los técnicos activos del sistema."""
    rows = await db.fetch(
        """
        SELECT DISTINCT ON (id)
               id,
               nombre_completo,
               COALESCE(usuario, '') AS usuario,
               rol,
               COALESCE(activo, TRUE) AS activo
        FROM cat_tecnicos
        WHERE activo IS NOT FALSE
        ORDER BY id, nombre_completo ASC
        """
    )
    return sorted([dict(r) for r in rows], key=lambda r: str(r.get("nombre_completo") or "").lower())


@router.get(
    "/tipos-servicio",
    response_model=list[TipoServicioOut],
    summary="Listar tipos de servicio",
    tags=["Catálogos"],
)
async def listar_tipos_servicio(
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """Retorna los tipos de servicio disponibles."""
    rows = await db.fetch(
        """
        SELECT DISTINCT ON (id) id, nombre, descripcion
        FROM cat_tipo_servicio
        ORDER BY id ASC
        """
    )
    return [dict(r) for r in rows]


@router.get(
    "/tipos-instrumento",
    response_model=list[TipoInstrumentoOut],
    summary="Listar tipos de instrumento",
    tags=["Catálogos"],
)
async def listar_tipos_instrumento(
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """Retorna los tipos de instrumento disponibles."""
    try:
        rows = await db.fetch(
            "SELECT DISTINCT ON (id) id, nombre, descripcion FROM cat_tipo_instrumento ORDER BY id, nombre ASC"
        )
    except Exception:
        rows = await db.fetch(
            """
            SELECT ROW_NUMBER() OVER (ORDER BY tipo_instrumento) AS id,
                   tipo_instrumento AS nombre,
                   NULL::text AS descripcion
            FROM (
                SELECT DISTINCT tipo_instrumento
                FROM ordenes_servicio
                WHERE tipo_instrumento IS NOT NULL
            ) t
            ORDER BY nombre ASC
            """
        )
    return sorted([dict(r) for r in rows], key=lambda r: str(r.get("nombre") or "").lower())


@router.get(
    "/catalogos/campo",
    summary="Catálogos de campo para todos los roles (incluye TÉCNICO, sin ruta admin)",
    tags=["Catálogos"],
)
async def obtener_catalogos_campo(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Devuelve en una sola llamada los catálogos de solo lectura necesarios para operar en campo:
    clientes, sucursales/direcciones, tipos de servicio, tipos de instrumento, patrones y marcas/modelos.
    Accesible con cualquier rol autenticado (incluido TECNICO) con tolerancia a tablas secundarias vacías.
    """
    clientes_list: list[dict[str, Any]] = []
    sucursales_list: list[dict[str, Any]] = []
    try:
        clientes_list, sucursales_list = await obtener_clientes_con_sucursales_reales(db, activo=True)
    except Exception as exc_cli:
        logger.warning("[CATALOGOS CAMPO] Error consultando clientes/sucursales: %s", exc_cli)

    tipos_servicio_list: list[dict[str, Any]] = []
    try:
        rows_ts = await db.fetch(
            "SELECT DISTINCT ON (id) id, nombre, COALESCE(descripcion, '') AS descripcion FROM cat_tipo_servicio ORDER BY id ASC"
        )
        tipos_servicio_list = [dict(r) for r in rows_ts]
    except Exception as exc_ts:
        logger.warning("[CATALOGOS CAMPO] Error consultando cat_tipo_servicio: %s", exc_ts)

    tipos_inst_list: list[dict[str, Any]] = []
    try:
        rows_ti = await db.fetch(
            "SELECT DISTINCT ON (id) id, nombre, COALESCE(descripcion, '') AS descripcion FROM cat_tipo_instrumento ORDER BY id, nombre ASC"
        )
        tipos_inst_list = sorted([dict(r) for r in rows_ti], key=lambda x: str(x.get("nombre") or "").lower())
    except Exception:
        try:
            rows_ti_fb = await db.fetch(
                """
                SELECT ROW_NUMBER() OVER (ORDER BY tipo_instrumento) AS id,
                       tipo_instrumento AS nombre,
                       '' AS descripcion
                FROM (
                    SELECT DISTINCT tipo_instrumento
                    FROM ordenes_servicio
                    WHERE tipo_instrumento IS NOT NULL AND TRIM(tipo_instrumento) <> ''
                ) t
                ORDER BY nombre ASC
                """
            )
            tipos_inst_list = [dict(r) for r in rows_ti_fb]
        except Exception as exc_ti:
            logger.warning("[CATALOGOS CAMPO] Error consultando tipos de instrumento: %s", exc_ti)

    patrones_list: list[dict[str, Any]] = []
    try:
        from services.informe_ajuste_service import asegurar_tablas_informes_async
        await asegurar_tablas_informes_async(db)
        rows_pat = await db.fetch(
            """
            SELECT id, numero_certificado, identificador, descripcion, clase_exactitud,
                   piezas, material, COALESCE(activo, TRUE) AS activo, vigencia
            FROM patrones_pesas
            WHERE COALESCE(activo, TRUE) = TRUE
            ORDER BY id ASC
            """
        )
        patrones_list = [
            {
                "id": r["id"],
                "numero_certificado": r["numero_certificado"],
                "identificador": r["identificador"],
                "descripcion": r["descripcion"],
                "clase_exactitud": r["clase_exactitud"],
                "piezas": r["piezas"] or "",
                "material": r["material"] or "",
                "activo": bool(r["activo"]),
                "vigencia": r["vigencia"].isoformat() if hasattr(r["vigencia"], "isoformat") else r["vigencia"],
            }
            for r in rows_pat
        ]
    except Exception as exc_pat:
        logger.warning("[CATALOGOS CAMPO] Error consultando patrones_pesas: %s", exc_pat)

    marcas_modelos_list: list[dict[str, Any]] = []
    try:
        rows_mm = await db.fetch(
            "SELECT id, marca, modelo FROM catalogo_marcas_modelos ORDER BY marca ASC, modelo ASC"
        )
        marcas_modelos_list = [dict(r) for r in rows_mm]
    except Exception as exc_mm:
        logger.warning("[CATALOGOS CAMPO] Error consultando marcas/modelos: %s", exc_mm)

    return {
        "ok": True,
        "clientes": clientes_list,
        "sucursales": sucursales_list,
        "tipos_servicio": tipos_servicio_list,
        "tipos_instrumento": tipos_inst_list,
        "patrones": patrones_list,
        "marcas_modelos": marcas_modelos_list,
    }


@router.get(
    "/catalogos/vendedores",
    summary="Listar vendedores solicitantes oficiales activos (uso interno)",
    tags=["Catálogos"],
)
async def get_vendedores_catalogo(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Devuelve los vendedores solicitantes activos ordenados (`César Colín`, `Iván Colín`, `Jessica Colín`, `Dulce Arias`)."""
    vendedores_rows: list[dict[str, Any]] = []
    try:
        rows_v = await db.fetch(
            "SELECT id, nombre, activo, orden FROM vendedores_solicitantes "
            "WHERE COALESCE(activo, TRUE) = TRUE ORDER BY orden ASC, id ASC"
        )
        vendedores_rows = [dict(r) for r in (rows_v or [])]
    except Exception:
        try:
            async with _db_tx(db):
                for ddl_v in DDL_VENDEDORES_PG[:4]:
                    await db.execute(ddl_v)
            rows_v = await db.fetch(
                "SELECT id, nombre, activo, orden FROM vendedores_solicitantes "
                "WHERE COALESCE(activo, TRUE) = TRUE ORDER BY orden ASC, id ASC"
            )
            vendedores_rows = [dict(r) for r in (rows_v or [])]
        except Exception:
            vendedores_rows = []
    if not vendedores_rows:
        vendedores_rows = [
            {"id": ord_i, "nombre": nom, "activo": True, "orden": ord_i}
            for nom, ord_i in VENDEDORES_OFICIALES
        ]
    return {
        "ok": True,
        "vendedores": vendedores_rows,
        "nombres": [str(r.get("nombre") or "").strip() for r in vendedores_rows if r.get("nombre")],
    }


# ── Listar Órdenes de Servicio ──────────────────────────────────────────────────

@router.get(
    "/ordenes",
    summary="Listar órdenes de servicio recientes o buscar con ?q=",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def get_ordenes(
    q: Optional[str] = None,
    tecnico_id: Optional[str] = None,
    tecnico_nombre: Optional[str] = None,
    updated_after: Optional[str] = None,
    since: Optional[str] = None,
    limit: Optional[int] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Retorna órdenes de servicio ordenadas por fecha DESC, id DESC.
    Si es Admin, devuelve todas las órdenes recientes sin filtrar por tecnico_id.
    Soporta ?q= para búsqueda directa por folio, cliente, marca, modelo, serie, CCA o DVE.
    """
    from datetime import datetime, timedelta, timezone
    from pesa_api.core.email_service import _ensure_email_columns, formatear_fecha_hora_mexico
    await _ensure_email_columns(db)

    select_inner = """
        SELECT DISTINCT ON (os.folio_os)
            os.id,
            os.fecha AS _fecha_sort,
            os.folio_os,
            COALESCE(os.tipo_documento, 'OS') AS tipo_documento,
            COALESCE(os.cantidad_celdas, 1) AS cantidad_celdas,
            os.celdas_json,
            COALESCE(os.datos_tecnicos_json, '{}') AS datos_tecnicos_json,
            os.id_tecnico,
            os.id_cliente,
            COALESCE(os.estado, 'PROCESO') AS estado,
            COALESCE(os.modalidad, 'DIGITAL') AS modalidad,
            os.fecha::text AS fecha,
            os.observaciones,
            COALESCE(os.marca, '') AS marca,
            COALESCE(os.modelo, '') AS modelo,
            COALESCE(os.ns, '') AS ns,
            COALESCE(os.ns, '') AS serie,
            COALESCE(os.ubicacion, '') AS ubicacion,
            COALESCE(os.alcance_max, 0) AS alcance_max_raw,
            os.alcance_max,
            os.div_minima,
            os.div_verificacion,
            COALESCE(os.id_equipo::text, '') AS id_equipo,
            COALESCE(os.id_equipo::text, '') AS id_indicador,
            COALESCE(os.numero_cca, '') AS numero_cca,
            COALESCE(os.numero_dve, '') AS numero_dve,
            COALESCE(os.motivo_no_excentricidad, '') AS motivo_no_excentricidad,
            COALESCE(os.id_lote, '') AS id_lote,
            COALESCE(os.rango_lote, '') AS rango_lote,
            os.orden_en_lote AS orden_en_lote,
            COALESCE(cs.direccion, cl.direccion, '') AS direccion,
            COALESCE(os.sync_version, 1) AS sync_version,
            COALESCE(os.updated_at, NOW()) AS updated_at,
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
            COALESCE(tc.nombre_completo, '') AS tecnico,
            COALESCE(tc.nombre_completo, '') AS tecnico_nombre,
            os.id_tipo_servicio,
            CASE
                WHEN os.folio_os ~* '^(ENT-)?OSOI-' THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Revisión Indicadores')
                WHEN os.folio_os ~* '^(ENT-)?OSOCS-' THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Revisión Caja Sumadora')
                WHEN os.folio_os ~* '^(ENT-)?OSOCC-' THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Observaciones Celda')
                WHEN os.folio_os ~* '^(ENT-)?RMA-' THEN COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), 'Remisión de Material')
                ELSE COALESCE(ts.nombre, os.tipo_servicio, '')
            END AS tipo_servicio,
            os.id_tipo_instrumento,
            COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre, '') AS tipo_instrumento,
            COALESCE(os.aplica_excentricidad, true) AS aplica_excentricidad,
            COALESCE(os.filas_excentricidad, 5) AS filas_excentricidad,
            COALESCE(os.puntos_excentricidad, os.filas_excentricidad, 5) AS puntos_excentricidad,
            COALESCE(os.puntos_exactitud, 5) AS puntos_exactitud,
            COALESCE(os.geometria_puntos, '') AS geometria_puntos,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS usa_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_cargas_sustitucion,
            COALESCE(os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion, FALSE) AS aplica_enlaces_sustitucion,
            os.cantidad_enlaces AS cantidad_enlaces,
            COALESCE(os.es_multi_intervalo, FALSE) AS es_multi_intervalo,
            COALESCE(os.intervalos_json, '') AS intervalos_json,
            COALESCE(os.num_secciones, 0) AS num_secciones,
            COALESCE(os.secciones_camionera, 0) AS secciones_camionera,
            COALESCE(os.instrumento_capacidad, '') AS instrumento_capacidad,
            COALESCE(os.instrumento_division, '') AS instrumento_division,
            os.sucursal_id,
            COALESCE(cs.nombre_sucursal, '') AS sucursal,
            COALESCE(cs.nombre_sucursal, '') AS sucursal_nombre,
            COALESCE(os.estatus, '') AS estatus,
            COALESCE(os.sync_check_status, 'ASIGNADA') AS sync_check_status,
            COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS correo_enviado,
            COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS email_enviado,
            COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_destino,
            COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
            CASE
                WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                  OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%'
                THEN COALESCE(os.correo_cc, '')
                ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
            END AS correo_cc,
            (COALESCE(os.es_entrenamiento, FALSE)
              OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%') AS es_entrenamiento,
            COALESCE(os.fecha_envio_correo, os.fecha_envio_email) AS fecha_envio_email,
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
            (os.firma_tecnico IS NOT NULL OR os.firma_tecnico_b64 IS NOT NULL) AS tiene_firma_tecnico,
            (os.firma_cliente IS NOT NULL OR os.firma_cliente_b64 IS NOT NULL) AS tiene_firma_cliente,
            CASE
                WHEN COALESCE(os.pendiente_firma, FALSE) IS TRUE
                  OR UPPER(TRIM(COALESCE(os.estado, ''))) = 'PENDIENTE_FIRMA'
                THEN COALESCE(NULLIF(os.firma_tecnico, ''), NULLIF(os.firma_tecnico_b64, ''), tc.firma_digital, '')
                ELSE NULL
            END AS firma_tecnico,
            CASE
                WHEN os.has_pdf IS TRUE
                  OR os.pdf_generado IS TRUE
                  OR UPPER(os.modalidad) = 'FISICO'
                  OR os.pdf_b64 IS NOT NULL
                  OR os.pdf_base64 IS NOT NULL
                  OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '')
                  OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '')
                THEN TRUE
                ELSE FALSE
            END AS has_pdf,
            CASE
                WHEN os.has_pdf IS TRUE
                  OR os.pdf_generado IS TRUE
                  OR os.pdf_b64 IS NOT NULL
                  OR os.pdf_base64 IS NOT NULL
                  OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '')
                  OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '')
                THEN TRUE
                ELSE FALSE
            END AS tiene_pdf,
            CASE
                WHEN UPPER(os.modalidad) = 'FISICO'
                  OR os.has_pdf IS TRUE
                  OR os.pdf_generado IS TRUE
                  OR os.pdf_b64 IS NOT NULL
                  OR os.pdf_base64 IS NOT NULL
                  OR (os.pdf_url IS NOT NULL AND os.pdf_url <> '')
                  OR (os.pdf_path IS NOT NULL AND os.pdf_path <> '')
                THEN '/api/v1/os/' || os.folio_os || '/pdf'
                ELSE NULL
            END AS pdf_url
        FROM ordenes_servicio os
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social, direccion FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
        LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) cs ON os.sucursal_id = cs.id
        WHERE (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))
          AND (os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))
    """
    params: list = []

    role_raw = str(current_user.get("role") or "").strip().lower()
    username_c = str(current_user.get("username") or "").strip().lower()
    is_admin = (
        tiene_visibilidad_global(current_user)
        or role_raw in {"admin", "administrador", "superadmin", "jefe", "gerente", "gerencia", "direccion"}
        or username_c == "ivancolin1207"
    )

    if not is_admin:
        mi_id = id_tecnico_de(current_user)
        if not mi_id:
            return []
        params.append(mi_id)
        select_inner += f" AND (os.id_tecnico = ${len(params)} OR os.tecnico_recaba_firma_id = ${len(params)})"
        tecnico_nombre = None
        tecnico_id = None

    if tecnico_nombre and str(tecnico_nombre).strip():
        nombre_limpio = f"%{str(tecnico_nombre).strip().lower()}%"
        params.append(nombre_limpio)
        select_inner += f" AND (LOWER(tc.nombre_completo) LIKE ${len(params)} OR LOWER(tc.usuario) LIKE ${len(params)} OR LOWER(COALESCE(os.cliente, '')) LIKE ${len(params)})"
    elif tecnico_id and str(tecnico_id).strip().isdigit():
        params.append(int(str(tecnico_id).strip()))
        select_inner += f" AND os.id_tecnico = ${len(params)}"

    q_clean = str(q).strip() if q and str(q).strip() else None
    if q_clean:
        params.append(f"%{q_clean}%")
        iq = len(params)
        select_inner += (
            f" AND ("
            f"os.folio_os ILIKE ${iq} "
            f"OR COALESCE(cl.razon_social, '') ILIKE ${iq} "
            f"OR COALESCE(os.cliente, '') ILIKE ${iq} "
            f"OR COALESCE(cs.nombre_sucursal, '') ILIKE ${iq} "
            f"OR COALESCE(cs.direccion, '') ILIKE ${iq} "
            f"OR COALESCE(tc.nombre_completo, '') ILIKE ${iq} "
            f"OR COALESCE(os.marca, '') ILIKE ${iq} "
            f"OR COALESCE(os.modelo, '') ILIKE ${iq} "
            f"OR COALESCE(os.ns, '') ILIKE ${iq} "
            f"OR COALESCE(os.id_equipo::text, '') ILIKE ${iq} "
            f"OR COALESCE(os.numero_cca, '') ILIKE ${iq} "
            f"OR COALESCE(os.numero_dve, '') ILIKE ${iq} "
            f"OR COALESCE(os.datos_tecnicos_json, '') ILIKE ${iq} "
            f"OR EXISTS ("
            f"  SELECT 1 FROM control_recepcion cr "
            f"  WHERE (cr.grupo_key = os.folio_os "
            f"     OR (COALESCE(TRIM(os.id_lote), '') <> '' AND cr.grupo_key = os.id_lote)) "
            f"    AND COALESCE(cr.factura_estatus, '') ILIKE ${iq}"
            f")"
            f")"
        )
    else:
        raw_date = updated_after or since
        if raw_date and str(raw_date).strip():
            try:
                clean_s = str(raw_date).strip().replace("Z", "+00:00")
                dt = datetime.fromisoformat(clean_s)
                if dt.tzinfo is not None:
                    dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
                params.append(dt - timedelta(hours=12))
                select_inner += f" AND (os.updated_at >= ${len(params)}::timestamp OR os.created_at >= ${len(params)}::timestamp)"
            except Exception:
                pass

    eff_limit = int(limit) if (limit and int(limit) > 0) else int(settings.SYNC_MAX_BATCH_SIZE)
    params.append(eff_limit)
    full_query = f"""
        SELECT * FROM (
            {select_inner}
            ORDER BY os.folio_os, os.id DESC
        ) AS dedup_os
        ORDER BY dedup_os._fecha_sort DESC NULLS LAST, dedup_os.id DESC
        LIMIT ${len(params)}
    """

    try:
        rows = await db.fetch(full_query, *params)
        resultado = []
        for r in rows:
            d = dict(r)
            d.pop("_fecha_sort", None)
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
                        for str_key in ("marca", "modelo", "ns", "serie", "ubicacion", "id_equipo", "numero_cca", "numero_dve", "motivo_no_excentricidad"):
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
                        _geo_v = d.get("geometria_puntos") or dt_obj.get("geometria_puntos") or dt_obj.get("geometria_plataforma")
                        if _geo_v:
                            d["geometria_puntos"] = str(_geo_v)
                            d["geometria_plataforma"] = str(_geo_v)
                        _pe = dt_obj.get("puntos_excentricidad") or dt_obj.get("filas_excentricidad")
                        if _pe is not None:
                            try:
                                d["puntos_excentricidad"] = int(_pe)
                                d["filas_excentricidad"] = int(_pe)
                            except Exception:
                                pass
                        _px = dt_obj.get("puntos_exactitud") or dt_obj.get("pts_exactitud")
                        if _px is not None:
                            try:
                                d["puntos_exactitud"] = int(_px)
                                d["pts_exactitud"] = int(_px)
                            except Exception:
                                pass
                        _sust_dt = (
                            dt_obj.get("aplica_cargas_sustitucion")
                            if dt_obj.get("aplica_cargas_sustitucion") is not None
                            else (
                                dt_obj.get("aplica_enlaces_sustitucion")
                                if dt_obj.get("aplica_enlaces_sustitucion") is not None
                                else (dt_obj.get("aplica_sustitucion") if dt_obj.get("aplica_sustitucion") is not None else dt_obj.get("usa_sustitucion"))
                            )
                        )
                        if _sust_dt is not None:
                            _sust_b = bool(_sust_dt)
                            d["usa_sustitucion"] = _sust_b
                            d["aplica_sustitucion"] = _sust_b
                            d["aplica_cargas_sustitucion"] = _sust_b
                            d["aplica_enlaces_sustitucion"] = _sust_b
                        _ne = d.get("cantidad_enlaces") or dt_obj.get("cantidad_enlaces") or dt_obj.get("num_enlaces_sustitucion") or dt_obj.get("num_enlaces")
                        if _ne is not None:
                            try:
                                d["cantidad_enlaces"] = int(_ne)
                                d["num_enlaces_sustitucion"] = int(_ne)
                                d["num_enlaces"] = int(_ne)
                            except Exception:
                                pass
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
                        _iv_dt_c = dt_obj.get("intervalos") if dt_obj.get("intervalos") is not None else dt_obj.get("intervalos_json")
                        if not d.get("intervalos_json") and _iv_dt_c is not None:
                            d["intervalos_json"] = _iv_dt_c if isinstance(_iv_dt_c, str) else json.dumps(_iv_dt_c, ensure_ascii=False)
                        if not d.get("es_multi_intervalo") and dt_obj.get("es_multi_intervalo") is True:
                            d["es_multi_intervalo"] = True
                except Exception:
                    pass
            _iv_ord = parse_intervalos_lista(d.get("intervalos") if d.get("intervalos") is not None else d.get("intervalos_json"))
            _mi_ord = bool(d.get("es_multi_intervalo")) and len(_iv_ord) >= 2
            d["es_multi_intervalo"] = _mi_ord
            d["intervalos"] = _iv_ord if _mi_ord else []
            d["intervalos_json"] = json.dumps(_iv_ord, ensure_ascii=False) if _mi_ord else "[]"
            d["pts_exactitud"] = d.get("pts_exactitud") or d.get("puntos_exactitud") or 5
            d["num_enlaces_sustitucion"] = d.get("num_enlaces_sustitucion") or d.get("cantidad_enlaces")
            d["num_enlaces"] = d.get("num_enlaces") or d.get("cantidad_enlaces")
            d["numero_cca"] = _limpiar_num_reg(d.get("numero_cca"))
            d["numero_dve"] = _limpiar_num_reg(d.get("numero_dve"))
            d["etiqueta_instrumento"] = _construir_etiqueta_instrumento_dict(d)
            d["fecha_envio_correo"] = formatear_fecha_hora_mexico(d.get("fecha_envio_email")) or None
            if (
                str(d.get("tipo_documento") or "").strip().upper() == "RMA"
                or str(d.get("folio_os") or "").strip().upper().startswith(("RMA-", "ENT-RMA-"))
            ):
                try:
                    from services.rma_utils import normalizar_datos_rma
                    _rma_n = normalizar_datos_rma(d)
                    if _rma_n.get("observaciones"):
                        d["observaciones"] = _rma_n["observaciones"]
                    if _rma_n.get("partidas"):
                        partidas_list = _rma_n["partidas"]
                    if _rma_n.get("datos_tecnicos_json"):
                        d["datos_tecnicos_json"] = json.dumps(_rma_n["datos_tecnicos_json"], ensure_ascii=False)
                except Exception:
                    pass
            d["partidas"] = partidas_list
            d["refacciones"] = partidas_list
            d["items"] = partidas_list
            resultado.append(d)
        return resultado
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[ORDENES GET ERROR] Falla al listar órdenes: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error en servidor al obtener órdenes: {e}",
        )


# ── Consecutivo Real de Folios (Paridad 1:1 con Windows batch_generator_widget) ──

_VALID_TIPOS_FOLIO = ("OS", "RMA", "RE", "LP", "LV", "OSOB", "OSOCC", "OSOI", "OSOCS")


def _formatear_folio_consecutivo(tipo: str, anio2: str, consec: int, entrenamiento: bool = False) -> str:
    t = str(tipo or "OS").strip().upper()
    if entrenamiento:
        return f"ENT-{t}-{anio2}-{int(consec):03d}"
    if t in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
        return f"{t}-{anio2}-{int(consec):03d}"
    return f"{t}-{anio2}-{int(consec)}"


async def _calcular_siguiente_folio(
    db,
    tipo: str = "OS",
    anio: Optional[int] = None,
    entrenamiento: bool = False,
) -> dict:
    """
    Calcula el siguiente folio consecutivo desde PostgreSQL:
      - Cuando `entrenamiento=True`: serie 100% aislada `ENT-{TIPO}-{AA}-{NNN}` (empieza en 001),
        consultando únicamente registros `ENT-` / `es_entrenamiento = TRUE` sin tocar `control_folios`.
      - Cuando `entrenamiento=False`: replica `_obtener_siguiente_folio()` de Windows ignorando
        estrictamente cualquier registro con `es_entrenamiento = TRUE` o folio `ENT-%`.
    """
    pref = str(tipo or "OS").strip().upper()
    if pref.startswith("ENT-"):
        pref = pref[4:]
    if pref not in _VALID_TIPOS_FOLIO:
        pref = "OS"
    anio_eff = int(anio or date.today().year)
    anio2 = str(anio_eff)[-2:]

    if entrenamiento:
        max_ent_parsed = 0
        max_ent_consec = 0
        try:
            row_e1 = await db.fetchrow(
                """
                SELECT COALESCE(MAX(CAST(SPLIT_PART(TRIM(folio_os), '-', 4) AS INT)), 0) AS mp
                FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) LIKE $1
                  AND SPLIT_PART(TRIM(folio_os), '-', 4) ~ '^[0-9]+$'
                """,
                f"ENT-{pref}-{anio2}-%",
            )
            if row_e1 and row_e1["mp"] is not None:
                max_ent_parsed = int(row_e1["mp"])
        except Exception as e_e1:
            logger.debug("[FOLIOS ENT] folio_os parse omitido: %s", e_e1)
        try:
            row_e2 = await db.fetchrow(
                """
                SELECT COALESCE(MAX(consecutivo), 0) AS mo
                FROM ordenes_servicio
                WHERE COALESCE(es_entrenamiento, FALSE) = TRUE
                  AND UPPER(TRIM(COALESCE(tipo_documento, ''))) = $1
                  AND EXTRACT(YEAR FROM fecha) = $2
                """,
                pref,
                anio_eff,
            )
            if row_e2 and row_e2["mo"] is not None:
                max_ent_consec = int(row_e2["mo"])
        except Exception as e_e2:
            logger.debug("[FOLIOS ENT] consecutivo lookup omitido: %s", e_e2)

        ultimo = max(max_ent_parsed, max_ent_consec)
        siguiente = ultimo + 1
        folio_str = _formatear_folio_consecutivo(pref, anio2, siguiente, entrenamiento=True)
        return {
            "tipo": pref,
            "anio": anio_eff,
            "entrenamiento": True,
            "es_entrenamiento": True,
            "folio_inicial": folio_str,
            "consecutivo": siguiente,
            "ultimo_consecutivo": ultimo,
        }

    max_control = 0
    max_os_consec = 0
    max_os_parsed = 0

    try:
        row_cf = await db.fetchrow(
            """
            SELECT COALESCE(MAX(ultimo_consecutivo), 0) AS mc
            FROM control_folios
            WHERE UPPER(TRIM(tipo_folio)) = $1 AND anio = $2
            """,
            pref,
            anio_eff,
        )
        if row_cf and row_cf["mc"] is not None:
            max_control = int(row_cf["mc"])
    except Exception as e_cf:
        logger.debug("[FOLIOS] control_folios lookup omitido: %s", e_cf)

    try:
        row_os1 = await db.fetchrow(
            """
            SELECT COALESCE(MAX(consecutivo), 0) AS mo
            FROM ordenes_servicio
            WHERE UPPER(TRIM(COALESCE(tipo_documento, ''))) = $1
              AND EXTRACT(YEAR FROM fecha) = $2
              AND COALESCE(es_entrenamiento, FALSE) = FALSE
              AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
            """,
            pref,
            anio_eff,
        )
        if row_os1 and row_os1["mo"] is not None:
            max_os_consec = int(row_os1["mo"])
    except Exception as e_os1:
        logger.debug("[FOLIOS] ordenes_servicio.consecutivo lookup omitido: %s", e_os1)

    try:
        row_os2 = await db.fetchrow(
            """
            SELECT COALESCE(MAX(CAST(SPLIT_PART(TRIM(folio_os), '-', 3) AS INT)), 0) AS mp
            FROM ordenes_servicio
            WHERE UPPER(TRIM(folio_os)) LIKE $1
              AND SPLIT_PART(TRIM(folio_os), '-', 3) ~ '^[0-9]+$'
              AND COALESCE(es_entrenamiento, FALSE) = FALSE
              AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
            """,
            f"{pref}-{anio2}-%",
        )
        if row_os2 and row_os2["mp"] is not None:
            max_os_parsed = int(row_os2["mp"])
    except Exception as e_os2:
        logger.debug("[FOLIOS] ordenes_servicio.folio_os parse omitido: %s", e_os2)

    ultimo = max(max_control, max_os_consec, max_os_parsed)
    siguiente = ultimo + 1
    folio_str = _formatear_folio_consecutivo(pref, anio2, siguiente, entrenamiento=False)
    return {
        "tipo": pref,
        "anio": anio_eff,
        "entrenamiento": False,
        "es_entrenamiento": False,
        "folio_inicial": folio_str,
        "consecutivo": siguiente,
        "ultimo_consecutivo": ultimo,
    }


@router.get(
    "/folios/siguiente",
    summary="Obtener el siguiente folio consecutivo real desde PostgreSQL sin consumirlo",
    tags=["Catálogos", "Folios"],
)
@router.get(
    "/ordenes/siguiente-folio",
    summary="Previsualizar el siguiente folio consecutivo (2026 clásico o 2027 dual OS)",
    tags=["Catálogos", "Folios", "Órdenes de Servicio"],
)
async def get_siguiente_folio(
    tipo: Optional[str] = None,
    tipo_documento: Optional[str] = None,
    cantidad: int = 1,
    fecha: Optional[str] = None,
    anio: Optional[int] = None,
    entrenamiento: bool = False,
    es_entrenamiento: Optional[bool] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Devuelve el folio inicial consecutivo real desde PostgreSQL sin consumirlo.
    - Para `anio >= 2027`: `OS` usa formato dual (`OS-27-001/01`, lote `OS-27-001/01-03`),
      y los demás formatos (`RMA`, `RE`, `LP`, `LV`, `OSOB`, `OSOCC`, `OSOI`, `OSOCS`)
      reinician en `-27-001`.
    - Para `anio <= 2026`: conserva las secuencias `-26-` sin alterar históricos.
    """
    pref = (tipo_documento or tipo or "OS").strip().upper()
    if pref.startswith("ENT-"):
        pref = pref[4:]
    if pref not in _VALID_TIPOS_FOLIO:
        pref = "OS"
    anio_eff = resolver_anio_folio(fecha=fecha, anio=anio)
    cant_eff = max(1, min(100, int(cantidad or 1)))
    ent_ok = bool(entrenamiento or es_entrenamiento) and es_admin(current_user)

    if anio_eff >= 2027:
        return await previsualizar_folios_2027_async(
            db,
            tipo=pref,
            cantidad=cant_eff,
            anio=anio_eff,
            entrenamiento=ent_ok,
        )

    res26 = await _calcular_siguiente_folio(db, tipo=pref, anio=anio_eff, entrenamiento=ent_ok)
    anio2 = str(anio_eff)[-2:]
    sig = int(res26["consecutivo"])
    folios_p = [
        _formatear_folio_consecutivo(pref, anio2, sig + i, entrenamiento=ent_ok)
        for i in range(cant_eff)
    ]
    resumen_p = folios_p[0] if cant_eff == 1 else f"{folios_p[0]} al {folios_p[-1]}"
    return {
        **res26,
        "tipo_documento": pref,
        "cantidad": cant_eff,
        "es_dual": False,
        "folios_preview": folios_p,
        "resumen_preview": resumen_p,
    }


# ── Crear Orden de Servicio ────────────────────────────────────────────────────

class _NoopAsyncCtx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *_args):
        return False


def _db_tx(db: Any):
    tx_fn = getattr(db, "transaction", None)
    return tx_fn() if callable(tx_fn) else _NoopAsyncCtx()


@router.post(
    "/ordenes",
    summary="Crear nueva Orden de Servicio desde la tablet (Admin / Técnico)",
    tags=["Catálogos"],
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/ordenes/lote",
    summary="Crear lote atómico de Órdenes de Servicio en una transacción única",
    tags=["Catálogos"],
    status_code=status.HTTP_201_CREATED,
)
async def crear_orden(
    body: CrearOrdenBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Crea una nueva OS (o lote atómico de N OS) en una sola transacción DB.
    Si recibe `items_lote` o `items` multi-documento con `tipo_documento`, crea un
    Lote Mixto atómico. Si cualquier folio del lote falla, revierte todo el lote.
    """
    raw_items_lote = body.items_lote
    if not raw_items_lote and isinstance(body.items, list) and body.items and isinstance(body.items[0], dict) and body.items[0].get("tipo_documento"):
        raw_items_lote = body.items
    if raw_items_lote:
        mix_body = CrearLoteMixtoBody(
            modalidad=body.modalidad,
            es_entrenamiento=body.es_entrenamiento or body.entrenamiento,
            entrenamiento=body.entrenamiento,
            cliente_id=body.cliente_id or body.id_cliente,
            id_cliente=body.id_cliente or body.cliente_id,
            sucursal_id=body.sucursal_id,
            sucursal=body.sucursal,
            direccion=body.direccion,
            tecnico_id=body.tecnico_id or body.id_tecnico,
            id_tecnico=body.id_tecnico or body.tecnico_id,
            fecha=body.fecha,
            correo_cliente=body.correo_cliente,
            correo_destino=body.correo_destino,
            observaciones=body.observaciones,
            observaciones_tecnico=body.observaciones_tecnico,
            notas=body.notas,
            partidas=body.partidas,
            refacciones=body.refacciones,
            origen=body.origen,
            destino_celda=body.destino_celda,
            origen_celda=body.origen_celda,
            cliente_destino=body.cliente_destino,
            referencia=body.referencia,
            observaciones_generales=body.observaciones_generales,
            vendedor_solicitante=body.vendedor_solicitante,
            items=[CrearLoteMixtoItem(**it) for it in raw_items_lote if isinstance(it, dict)],
        )
        async with _db_tx(db):
            return await _crear_lote_mixto_en_transaccion(body=mix_body, db=db, current_user=current_user)
    async with _db_tx(db):
        return await _crear_orden_en_transaccion(body=body, db=db, current_user=current_user)


@router.post(
    "/ordenes/lote-mixto",
    summary="Crear Lote Mixto Multi-Documento atómico en una sola transacción SQL",
    tags=["Catálogos", "Órdenes de Servicio"],
    status_code=status.HTTP_201_CREATED,
)
async def crear_lote_mixto_endpoint(
    body: CrearLoteMixtoBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Combina distintos tipos de documento (`OS`, `RMA`, `RE`, `LP`, `LV`, `OSOB`,
    `OSOCC`, `OSOI`, `OSOCS`) en 1 solo lote atómico compartiendo `id_lote` y
    guardando `orden_en_lote` + consecutivos independientes por prefijo.
    """
    async with _db_tx(db):
        return await _crear_lote_mixto_en_transaccion(body=body, db=db, current_user=current_user)


@router.get(
    "/ordenes/lote/{lote_id}/pdf",
    summary="Descargar PDF combinado de un Lote (homogéneo o mixto) en orden del lote",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def get_lote_pdf(
    lote_id: str,
    calca: bool = False,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    clean_lote = str(lote_id or "").strip()
    if not clean_lote:
        raise HTTPException(status_code=400, detail="id_lote vacío.")
    rows = await db.fetch(
        """
        SELECT os.*,
               COALESCE(NULLIF(TRIM(cl.razon_social), ''), os.cliente, '') AS cliente_nom,
               COALESCE(NULLIF(TRIM(cs.direccion), ''), NULLIF(TRIM(cl.direccion), ''), '') AS sucursal_dir,
               COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), '') AS sucursal_nom,
               COALESCE(NULLIF(TRIM(tc.nombre_completo), ''), os.tecnico, '') AS tecnico_nom,
               COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_srv_cat
        FROM ordenes_servicio os
        LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
        LEFT JOIN cliente_sucursales cs ON os.sucursal_id = cs.id
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
        WHERE UPPER(TRIM(COALESCE(os.id_lote, ''))) = UPPER(TRIM($1))
          AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA', 'CANCELADA', 'CANCELADO'))
        ORDER BY COALESCE(os.orden_en_lote, 999999) ASC, os.id ASC
        """,
        clean_lote,
    )
    if not rows:
        raise HTTPException(status_code=404, detail=f"Lote '{clean_lote}' no encontrado.")

    first_row = dict(rows[0])
    verificar_acceso_os(current_user, first_row.get("id_tecnico"), first_row.get("tecnico_recaba_firma_id"))

    from services.lote_format import ordenar_folios_lote
    from services.batch_pdf_generator import batch_pdf_generator
    import tempfile

    items_pdf: list[dict[str, Any]] = []
    for rx in rows:
        d = dict(rx)
        d["cliente"] = d.get("cliente_nom") or d.get("cliente") or ""
        d["direccion"] = d.get("sucursal_dir") or d.get("ubicacion") or ""
        d["sucursal_direccion"] = d["direccion"]
        d["sucursal"] = d.get("sucursal_nom") or d["direccion"]
        d["tecnico_nombre"] = d.get("tecnico_nom") or d.get("tecnico") or ""
        d["tipo_servicio"] = d.get("tipo_servicio") or d.get("tipo_srv_cat") or ""
        items_pdf.append(d)

    items_pdf = ordenar_folios_lote(items_pdf)
    with tempfile.TemporaryDirectory(prefix="pesa_api_lote_pdf_") as tmpdir:
        out_path = os.path.join(tmpdir, f"{clean_lote}.pdf")
        batch_pdf_generator.generate_lote_mixto(items_pdf, output_path=out_path, calca=bool(calca))
        with open(out_path, "rb") as fh:
            pdf_bytes = fh.read()

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{clean_lote}.pdf"',
            "Cache-Control": "no-store",
        },
    )


async def _crear_lote_mixto_en_transaccion(
    body: CrearLoteMixtoBody,
    db: Any,
    current_user: dict,
):
    """
    Crea un Lote Mixto Multi-Documento de 1 a N tipos distintos (`OS`, `RMA`, `RE`,
    `LP`, `LV`, `OSOB`, `OSOCC`, `OSOI`, `OSOCS`) dentro de una sola transacción SQL:
      - Lock advisory ordenado alfabéticamente por prefijo único (0 deadlocks).
      - Consecutivos independientes por prefijo y año.
      - Mismo `id_lote` y `orden_en_lote` (`1..N`) en todas las órdenes.
      - Consolidación canónica de RMA y formato seguro `formatear_resumen_lote`.
      - En modalidad FISICO o HIBRIDO, genera PDF combinado multi-documento.
    """
    from services.lote_format import DOC_PREFIX_ORDER, formatear_resumen_lote
    from services.rma_utils import normalizar_datos_rma

    if not body.items or len(body.items) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Debes incluir al menos 1 tipo de documento en 'items'.",
        )

    expanded_items: list[tuple[str, CrearLoteMixtoItem, int]] = []
    for raw_it in body.items:
        pref_it = str(raw_it.tipo_documento or "").strip().upper()
        if pref_it.startswith("ENT-"):
            pref_it = pref_it[4:]
        if pref_it not in _VALID_TIPOS_FOLIO:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Tipo de documento inválido en lote mixto: '{raw_it.tipo_documento}'.",
            )
        qty_it = int(raw_it.cantidad or 0)
        if qty_it < 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Cantidad inválida ({qty_it}) para {pref_it}; debe ser >= 1.",
            )
        for sub_idx in range(qty_it):
            expanded_items.append((pref_it, raw_it, sub_idx))

    total_solicitadas = len(expanded_items)
    if total_solicitadas < 1 or total_solicitadas > 50:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Total de documentos en lote mixto fuera de rango (1..50): {total_solicitadas}.",
        )

    today = now_mexico_naive().date()
    fecha_orden = today
    if body.fecha and str(body.fecha).strip():
        try:
            fecha_orden = date.fromisoformat(str(body.fecha).strip()[:10])
        except Exception:
            fecha_orden = today
    year_full = fecha_orden.year
    year_short = str(year_full)[-2:]

    es_entrenamiento_val = bool(body.entrenamiento or body.es_entrenamiento) and es_admin(current_user)
    id_cliente_eff = body.cliente_id if body.cliente_id is not None else body.id_cliente
    sucursal_id_eff = body.sucursal_id if body.sucursal_id is not None else body.id_sucursal
    id_tecnico_asignado = body.tecnico_id if body.tecnico_id is not None else body.id_tecnico
    if not tiene_visibilidad_global(current_user):
        id_tecnico_asignado = id_tecnico_de(current_user)

    modalidad_norm = _normalizar_modalidad(body.modalidad) or "DIGITAL"
    correo_in_list = _extraer_correos_validos_lista(body.correo_destino or body.correo_cliente)
    correo_in = ", ".join(correo_in_list) if correo_in_list else None

    # Locks advisory en orden alfabético por prefijo único para evitar deadlocks
    unique_prefixes = sorted({pref for pref, _, _ in expanded_items})
    if hasattr(db, "execute"):
        for pref_lk in unique_prefixes:
            await db.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))",
                f"folio:{pref_lk}:{year_full}:{int(es_entrenamiento_val)}",
            )

    # Ordenar ítems en orden lógico de documento preservando la agrupación del usuario dentro de cada prefijo
    rank_map = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
    ordered_expanded = sorted(
        enumerate(expanded_items),
        key=lambda pair: (rank_map.get(pair[1][0], 99), pair[0]),
    )

    siguiente_por_pref: dict[str, int] = {}
    offsets_pref: dict[str, int] = {p: 0 for p in unique_prefixes}
    plan_docs: list[dict[str, Any]] = []

    if year_full >= 2027:
        counts_pref: dict[str, int] = {p: 0 for p in unique_prefixes}
        for _orig_i, (pref_i, _item_obj, _sub_idx) in ordered_expanded:
            counts_pref[pref_i] += 1
        reserved_lists: dict[str, list[str]] = {}
        reserved_consecs: dict[str, list[int]] = {}
        for pref_q in unique_prefixes:
            res_mix = await reservar_folios_2027_async(
                db,
                tipo=pref_q,
                cantidad=counts_pref[pref_q],
                anio=year_full,
                entrenamiento=es_entrenamiento_val,
            )
            reserved_lists[pref_q] = list(res_mix["folios"])
            ini_q = int(res_mix["inicio_individual"])
            reserved_consecs[pref_q] = [ini_q + j for j in range(counts_pref[pref_q])]
            siguiente_por_pref[pref_q] = ini_q

        for orden_idx, (_orig_i, (pref_i, item_obj, sub_idx)) in enumerate(ordered_expanded, start=1):
            pos = offsets_pref[pref_i]
            offsets_pref[pref_i] += 1
            folio = reserved_lists[pref_i][pos]
            consec_num = reserved_consecs[pref_i][pos]
            plan_docs.append(
                {
                    "orden_en_lote": orden_idx,
                    "pref": pref_i,
                    "consec": consec_num,
                    "folio": folio,
                    "item": item_obj,
                    "sub_idx": sub_idx,
                }
            )
    else:
        for pref_q in unique_prefixes:
            seq_info = await _calcular_siguiente_folio(
                db, tipo=pref_q, anio=year_full, entrenamiento=es_entrenamiento_val
            )
            siguiente_por_pref[pref_q] = int(seq_info["consecutivo"])

        for orden_idx, (_orig_i, (pref_i, item_obj, sub_idx)) in enumerate(ordered_expanded, start=1):
            consec_num = siguiente_por_pref[pref_i] + offsets_pref[pref_i]
            offsets_pref[pref_i] += 1
            prefix_eff = f"ENT-{pref_i}-{year_short}" if es_entrenamiento_val else f"{pref_i}-{year_short}"
            is_padded_3 = es_entrenamiento_val or pref_i in ("OSOB", "OSOCC", "OSOI", "OSOCS")
            folio = f"{prefix_eff}-{consec_num:03d}" if is_padded_3 else f"{prefix_eff}-{consec_num}"
            plan_docs.append(
                {
                    "orden_en_lote": orden_idx,
                    "pref": pref_i,
                    "consec": consec_num,
                    "folio": folio,
                    "item": item_obj,
                    "sub_idx": sub_idx,
                }
            )

    folios_creados = [d["folio"] for d in plan_docs]
    if hasattr(db, "fetch"):
        dup_rows = await db.fetch(
            "SELECT folio_os FROM ordenes_servicio WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])",
            [f.upper() for f in folios_creados],
        )
        for _dr in (dup_rows or []):
            _fd = str(_dr["folio_os"] or "").strip()
            if _fd:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"El folio {_fd} ya existe en la base de datos.",
                )

    lote_prefix = "ENT-LOTE-" if es_entrenamiento_val else "LOTE-"
    id_lote_val = f"{lote_prefix}{uuid.uuid4().hex[:10].upper()}"

    cliente_nom = ""
    cliente_dir = (body.direccion or "").strip()
    sucursal_nom = (body.sucursal or "").strip()
    if id_cliente_eff:
        crow = await db.fetchrow(
            "SELECT razon_social, COALESCE(direccion, '') AS direccion FROM cat_clientes WHERE id = $1",
            id_cliente_eff,
        )
        if crow:
            cliente_nom = str(crow["razon_social"] or "")
            if not cliente_dir:
                cliente_dir = str(crow["direccion"] or "")
    if sucursal_id_eff:
        srow = await db.fetchrow(
            "SELECT COALESCE(nombre_sucursal, '') AS nombre_sucursal, COALESCE(direccion, '') AS direccion FROM cliente_sucursales WHERE id = $1",
            sucursal_id_eff,
        )
        if srow:
            if not sucursal_nom:
                sucursal_nom = str(srow["nombre_sucursal"] or "")
            if srow["direccion"]:
                cliente_dir = str(srow["direccion"])

    tecnico_nom = ""
    if id_tecnico_asignado:
        trow = await db.fetchrow("SELECT nombre_completo FROM cat_tecnicos WHERE id = $1", id_tecnico_asignado)
        if trow:
            tecnico_nom = str(trow["nombre_completo"] or "")

    # Precalcular servicios y resumen del lote
    servicios_map: dict[int, str] = {}
    servicios_name_to_id: dict[str, int] = {}
    ts_ids_needed = {int(d["item"].id_tipo_servicio) for d in plan_docs if d["item"].id_tipo_servicio}
    for ts_id in ts_ids_needed:
        ts_row = await db.fetchrow("SELECT nombre FROM cat_tipo_servicio WHERE id = $1", ts_id)
        if ts_row:
            servicios_map[ts_id] = str(ts_row["nombre"] or "")
    ts_names_needed = {
        str(d["item"].tipo_servicio or "").strip()
        for d in plan_docs
        if not d["item"].id_tipo_servicio and str(d["item"].tipo_servicio or "").strip()
    }
    for ts_name in ts_names_needed:
        ts_n_row = await db.fetchrow(
            "SELECT id, nombre FROM cat_tipo_servicio WHERE LOWER(TRIM(nombre)) = LOWER(TRIM($1)) LIMIT 1",
            ts_name,
        )
        if ts_n_row:
            servicios_name_to_id[ts_name.lower()] = int(ts_n_row["id"])
            servicios_map[int(ts_n_row["id"])] = str(ts_n_row["nombre"] or ts_name)

    default_srv_map = {
        "OSOB": "Formato de Inspección y Revisión de Básculas",
        "OSOCC": "Formato de Diagnóstico y Revisión de Celda de Carga",
        "OSOI": "Revisión Indicadores",
        "OSOCS": "Revisión Caja Sumadora",
        "RMA": "Remisión de Material",
        "RE": "Revisión de Báscula",
        "LP": "Levantamiento de Proyecto",
        "LV": "Levantamiento Metrológico",
        "OS": "Calibración",
    }

    servicios_por_folio: dict[str, str] = {}
    for d in plan_docs:
        it = d["item"]
        p = d["pref"]
        if not it.id_tipo_servicio and str(it.tipo_servicio or "").strip():
            it.id_tipo_servicio = servicios_name_to_id.get(str(it.tipo_servicio).strip().lower())
        srv_txt = (
            str(it.tipo_servicio or "").strip()
            or (servicios_map.get(int(it.id_tipo_servicio)) if it.id_tipo_servicio else "")
            or default_srv_map.get(p, "Servicio")
        )
        d["tipo_srv_txt"] = srv_txt
        servicios_por_folio[d["folio"]] = srv_txt

    resumen_lote = formatear_resumen_lote(
        [{"folio_os": d["folio"], "orden_en_lote": d["orden_en_lote"], "tipo_servicio": d["tipo_srv_txt"]} for d in plan_docs],
        servicios=servicios_por_folio,
        modalidad=modalidad_norm,
    )
    rango_lote_val = resumen_lote.get("rango_lote") or ""

    creado_now = now_mexico_naive()
    creado_por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or ""
    ).strip()

    ordenes_creadas: list[dict[str, Any]] = []
    for d in plan_docs:
        folio = d["folio"]
        pref = d["pref"]
        consec_num = d["consec"]
        orden_idx = d["orden_en_lote"]
        it = d["item"]
        sub_idx = d["sub_idx"]
        tipo_srv_txt = d["tipo_srv_txt"]

        it_extra = it.model_dump()
        eq_list = it.equipos if (isinstance(it.equipos, list) and it.equipos) else []
        eq_raw = dict(eq_list[sub_idx]) if sub_idx < len(eq_list) and isinstance(eq_list[sub_idx], dict) else {}

        f_marca = str(eq_raw.get("marca") or it_extra.get("marca") or "").strip() or None
        f_modelo = str(eq_raw.get("modelo") or it_extra.get("modelo") or "").strip() or None
        f_serie = str(eq_raw.get("serie") or eq_raw.get("ns") or it_extra.get("serie") or it_extra.get("ns") or "").strip() or None
        f_ideq = str(eq_raw.get("id_indicador") or eq_raw.get("id_equipo") or it_extra.get("id_indicador") or it_extra.get("id_equipo") or "").strip() or None
        f_ubic = str(eq_raw.get("ubicacion") or it_extra.get("ubicacion") or "").strip() or None
        f_cap_raw = eq_raw.get("capacidad_maxima") if eq_raw.get("capacidad_maxima") not in (None, "") else it_extra.get("capacidad_maxima")
        f_div_raw = eq_raw.get("division_minima") if eq_raw.get("division_minima") not in (None, "") else it_extra.get("division_minima")
        f_cap_str = str(f_cap_raw).strip() if f_cap_raw not in (None, "") else None
        f_div_str = _norm_div_min_str(f_div_raw) if f_div_raw not in (None, "") else None
        f_cap_num = _parse_float_opt(f_cap_raw)
        f_div_num = _parse_float_opt(f_div_str)
        f_es_multi_raw = bool(
            eq_raw.get("es_multi_intervalo")
            if eq_raw.get("es_multi_intervalo") is not None
            else (it_extra.get("es_multi_intervalo") if it_extra.get("es_multi_intervalo") is not None else getattr(body, "es_multi_intervalo", False))
        )
        f_iv_raw = (
            eq_raw.get("intervalos") if eq_raw.get("intervalos") is not None
            else (eq_raw.get("intervalos_json") if eq_raw.get("intervalos_json") is not None
                  else (it_extra.get("intervalos") if it_extra.get("intervalos") is not None else it_extra.get("intervalos_json")))
        )
        try:
            f_iv_norm = normalizar_intervalos(
                f_es_multi_raw,
                f_iv_raw,
                capacidad_max=f_cap_num if f_cap_num is not None else f_cap_raw,
                division_min=f_div_num if f_div_num is not None else f_div_raw,
            )
        except ValueError as e_iv_mix:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e_iv_mix))
        f_es_multi = bool(f_iv_norm.get("es_multi_intervalo"))
        f_iv_list = list(f_iv_norm.get("intervalos") or [])
        f_iv_json = json.dumps(f_iv_list, ensure_ascii=False) if f_es_multi else "[]"
        if f_es_multi and f_iv_list:
            f_cap_num = float(f_iv_norm["capacidad_max"])
            f_div_num = float(f_iv_norm["division_min"])
            f_cap_str = str(f_cap_num)
            f_div_str = _norm_div_min_str(f_div_num)
        f_cca = _limpiar_num_reg(eq_raw.get("numero_cca") or it_extra.get("numero_cca")) or None
        f_dve = _limpiar_num_reg(eq_raw.get("numero_dve") or it_extra.get("numero_dve")) or None
        f_obs_doc = str(
            it.observaciones or it.observaciones_tecnico or it.notas or body.observaciones or body.observaciones_tecnico or body.notas or ""
        ).strip()

        f_osocc_n_celdas = 1
        f_osocc_celdas = None
        f_osocc_celdas_json = None
        f_osocc_dest = None
        f_osocc_cli_dest = None
        f_osoi_indicadores = None
        f_osoi_n = 1
        f_osocs_cajas = None
        f_osocs_n = 1
        f_obs_origen = (it.origen or it.destino_celda or it.origen_celda or body.origen or body.destino_celda or body.origen_celda or "").strip() or None
        f_obs_ref = (it.referencia or body.referencia or "").strip() or None
        f_obs_gen = (it.observaciones_generales or body.observaciones_generales or f_obs_doc or "").strip() or None

        rma_partidas: list[dict[str, Any]] = []
        if pref == "RMA":
            rma_norm = normalizar_datos_rma(
                {
                    **it_extra,
                    "partidas": it.partidas if it.partidas is not None else body.partidas,
                    "refacciones": it.refacciones if it.refacciones is not None else body.refacciones,
                    "items": it.items,
                    "observaciones": f_obs_doc,
                    "folio_rma": folio,
                    "folio_os": folio,
                    "direccion": cliente_dir,
                    "sucursal": sucursal_nom,
                    "correo_destino": correo_in,
                    "correo_cliente": correo_in,
                }
            )
            f_obs_doc = rma_norm.get("observaciones") or ""
            rma_partidas = rma_norm.get("partidas") or []
            f_dt_dict = {
                k: v
                for k, v in {
                    **rma_norm.get("datos_tecnicos_json", {}),
                    "folio_os": folio,
                    "folio_rma": folio,
                    "orden_en_lote": orden_idx,
                    "direccion": cliente_dir,
                    "sucursal": sucursal_nom,
                    "correo_destino": correo_in,
                    "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                }.items()
                if v is not None and v != ""
            }
        elif pref == "OSOCC":
            from services.osocc_utils import normalizar_osocc_payload
            _raw_cel = it.celdas if isinstance(it.celdas, list) else eq_raw.get("celdas")
            f_osocc_n_celdas, f_osocc_celdas = normalizar_osocc_payload(
                {"celdas": _raw_cel, "cantidad_celdas": it.cantidad_celdas or 1},
                cantidad_celdas_hint=it.cantidad_celdas or 1,
                base_marca=f_marca or "",
                base_modelo=f_modelo or "",
                base_capacidad=f_cap_str or "",
                base_unidad=str(eq_raw.get("unidad_medida") or "kg"),
            )
            f_osocc_celdas_json = json.dumps(f_osocc_celdas, ensure_ascii=False)
            f_osocc_dest = (it.destino_celda or it.origen_celda or body.destino_celda or ("STOCK" if not id_cliente_eff else "CLIENTE")).strip()
            f_osocc_cli_dest = it.cliente_destino or body.cliente_destino or cliente_nom or ("Básculas PESA - Laboratorio de Celdas" if f_osocc_dest.upper() == "STOCK" else "")
            if not f_ubic and f_osocc_cli_dest:
                f_ubic = f_osocc_cli_dest
            f_dt_dict = {
                k: v for k, v in {
                    "folio_os": folio,
                    "orden_en_lote": orden_idx,
                    "marca": f_marca, "modelo": f_modelo, "serie": f_serie, "ns": f_serie,
                    "id_indicador": f_ideq, "id_equipo": f_ideq,
                    "capacidad_maxima": f_cap_str, "division_minima": f_div_str, "ubicacion": f_ubic,
                    "cantidad_celdas": f_osocc_n_celdas, "celdas": f_osocc_celdas, "celdas_json": f_osocc_celdas_json,
                    "destino_celda": f_osocc_dest, "cliente_destino": f_osocc_cli_dest,
                    "direccion": cliente_dir, "sucursal": sucursal_nom,
                    "correo_destino": correo_in, "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                }.items() if v is not None and v != ""
            }
        elif pref in ("OSOI", "OSOCS"):
            from services.observaciones_equipos_utils import normalizar_osocs_payload, normalizar_osoi_payload
            f_obs_origen = (it.origen or it.destino_celda or it.origen_celda or body.origen or body.destino_celda or ("STOCK" if not id_cliente_eff else "CLIENTE")).strip()
            f_osocc_cli_dest = it.cliente_destino or body.cliente_destino or cliente_nom or ("Stock / Laboratorio Interno Básculas PESA" if "STOCK" in f_obs_origen.upper() else "")
            if not f_ubic and f_osocc_cli_dest:
                f_ubic = f_osocc_cli_dest
            if pref == "OSOI":
                f_osoi_n, f_osoi_indicadores = normalizar_osoi_payload(
                    {"indicadores": it.indicadores or [], "cantidad_indicadores": it.cantidad_indicadores or len(it.indicadores or []) or 1},
                    cantidad_hint=it.cantidad_indicadores,
                    base_marca=f_marca or "", base_modelo=f_modelo or "",
                )
            else:
                f_osocs_n, f_osocs_cajas = normalizar_osocs_payload(
                    {"cajas_sumadoras": it.cajas_sumadoras or [], "cantidad_cajas": it.cantidad_cajas or len(it.cajas_sumadoras or []) or 1},
                    cantidad_hint=it.cantidad_cajas,
                    base_marca=f_marca or "", base_modelo=f_modelo or "",
                )
            f_dt_dict = {
                k: v for k, v in {
                    "folio_os": folio,
                    "orden_en_lote": orden_idx,
                    "ubicacion": f_ubic, "cliente_destino": f_osocc_cli_dest,
                    "origen": f_obs_origen, "referencia": f_obs_ref, "observaciones_generales": f_obs_gen,
                    "cantidad_indicadores": f_osoi_n if pref == "OSOI" else None,
                    "indicadores": f_osoi_indicadores if pref == "OSOI" else None,
                    "cantidad_cajas": f_osocs_n if pref == "OSOCS" else None,
                    "cajas_sumadoras": f_osocs_cajas if pref == "OSOCS" else None,
                    "direccion": cliente_dir, "sucursal": sucursal_nom,
                    "correo_destino": correo_in, "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                }.items() if v is not None and v != ""
            }
        else:
            f_dt_dict = {
                k: v for k, v in {
                    "folio_os": folio,
                    "orden_en_lote": orden_idx,
                    "marca": f_marca, "modelo": f_modelo, "serie": f_serie, "ns": f_serie,
                    "id_indicador": f_ideq, "id_equipo": f_ideq,
                    "capacidad_maxima": f_cap_str, "division_minima": f_div_str, "ubicacion": f_ubic,
                    "es_multi_intervalo": True if f_es_multi else None,
                    "intervalos": f_iv_list if f_es_multi else None,
                    "intervalos_json": f_iv_json if f_es_multi else None,
                    "numero_cca": f_cca, "cca": f_cca, "numero_dve": f_dve, "folio_dve": f_dve,
                    "direccion": cliente_dir, "sucursal": sucursal_nom,
                    "correo_destino": correo_in, "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                    **({} if not isinstance(it.datos_tecnicos_json, dict) else it.datos_tecnicos_json),
                }.items() if v is not None and v != ""
            }

        f_dt = json.dumps(f_dt_dict, ensure_ascii=False)
        await db.execute(
            """
            INSERT INTO ordenes_servicio (
                folio_os, consecutivo, tipo_documento, tipo_servicio,
                estado, estatus, modalidad, fecha,
                id_cliente, cliente, sucursal_id, id_tecnico,
                id_tipo_servicio, marca, modelo, ns, id_equipo, ubicacion,
                alcance_max, div_minima, instrumento_capacidad, instrumento_division,
                numero_cca, numero_dve,
                id_lote, rango_lote, datos_tecnicos_json,
                correo_destino, correo_cliente,
                observaciones, es_entrenamiento, sync_check_status, sync_version, updated_at
            ) VALUES (
                $1, $2, $3, $4,
                'PROCESO', 'Asignada', $5, $6,
                $7, $8, $9, $10,
                $11, $12, $13, $14, $15, $16,
                $17, $18, $19, $20,
                $21, $22,
                $23, $24, $25,
                $26, $27,
                $28, $29, 'ASIGNADA', 1, NOW()
            )
            """,
            folio,
            consec_num,
            pref,
            tipo_srv_txt,
            modalidad_norm,
            fecha_orden,
            id_cliente_eff,
            cliente_nom or None,
            sucursal_id_eff,
            id_tecnico_asignado,
            it.id_tipo_servicio,
            f_marca,
            f_modelo,
            f_serie,
            f_ideq,
            f_ubic,
            f_cap_num,
            f_div_num,
            f_cap_str,
            f_div_str,
            f_cca,
            f_dve,
            id_lote_val,
            rango_lote_val,
            f_dt,
            correo_in,
            correo_in,
            f_obs_doc,
            es_entrenamiento_val,
        )

        # Metadatos opcionales (savepoint para no abortar transacción si columna no existe aún)
        vendedor_eff_mix = normalizar_vendedor_solicitante(
            getattr(body, "vendedor_solicitante", None),
            default=VENDEDOR_DEFAULT,
        ) or VENDEDOR_DEFAULT
        try:
            async with _db_tx(db):
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET orden_en_lote        = $1,
                        creado_formato_at    = COALESCE(creado_formato_at, $2),
                        creado_por           = COALESCE(NULLIF(TRIM(creado_por), ''), $3),
                        firmado_at           = NULL,
                        vendedor_solicitante = $5
                    WHERE folio_os = $4
                    """,
                    orden_idx,
                    creado_now,
                    creado_por_nom or None,
                    folio,
                    vendedor_eff_mix,
                )
        except Exception:
            try:
                async with _db_tx(db):
                    await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS vendedor_solicitante TEXT")
                    await db.execute(
                        """
                        UPDATE ordenes_servicio
                        SET orden_en_lote        = $1,
                            creado_formato_at    = COALESCE(creado_formato_at, $2),
                            creado_por           = COALESCE(NULLIF(TRIM(creado_por), ''), $3),
                            firmado_at           = NULL,
                            vendedor_solicitante = $5
                        WHERE folio_os = $4
                        """,
                        orden_idx,
                        creado_now,
                        creado_por_nom or None,
                        folio,
                        vendedor_eff_mix,
                    )
            except Exception:
                pass

        if f_es_multi:
            try:
                async with _db_tx(db):
                    await db.execute(
                        "UPDATE ordenes_servicio SET es_multi_intervalo = TRUE, intervalos_json = $1 WHERE folio_os = $2",
                        f_iv_json,
                        folio,
                    )
            except Exception:
                pass

        if pref == "OSOCC" and f_osocc_celdas_json:
            try:
                async with _db_tx(db):
                    await db.execute(
                        "UPDATE ordenes_servicio SET cantidad_celdas = $1, celdas_json = $2 WHERE folio_os = $3",
                        f_osocc_n_celdas,
                        f_osocc_celdas_json,
                        folio,
                    )
            except Exception:
                pass

        orden_dict = {
            "folio_os": folio,
            "folio": folio,
            "folio_rma": folio if pref == "RMA" else None,
            "tipo_documento": pref,
            "orden_en_lote": orden_idx,
            "tipo_servicio": tipo_srv_txt,
            "id_tipo_servicio": it.id_tipo_servicio,
            "estado": "PROCESO",
            "estatus": "Asignada",
            "modalidad": modalidad_norm,
            "fecha": fecha_orden.isoformat(),
            "id_cliente": id_cliente_eff,
            "cliente": cliente_nom,
            "cliente_nombre": cliente_nom,
            "sucursal_id": sucursal_id_eff,
            "sucursal": sucursal_nom,
            "direccion": cliente_dir,
            "id_tecnico": id_tecnico_asignado,
            "tecnico": tecnico_nom,
            "marca": f_marca or "",
            "modelo": f_modelo or "",
            "ns": f_serie or "",
            "serie": f_serie or "",
            "id_equipo": f_ideq or "",
            "id_indicador": f_ideq or "",
            "ubicacion": f_ubic or "",
            "es_multi_intervalo": f_es_multi,
            "intervalos": f_iv_list,
            "intervalos_json": f_iv_json,
            "id_lote": id_lote_val,
            "rango_lote": rango_lote_val,
            "creado_formato_at": creado_now.strftime("%Y-%m-%d %H:%M"),
            "creado_por": creado_por_nom,
            "firmado_at": None,
            "correo_destino": correo_in or "",
            "correo_cliente": correo_in or "",
            "es_entrenamiento": es_entrenamiento_val,
            "datos_tecnicos_json": f_dt,
            "observaciones": f_obs_doc,
            "partidas": rma_partidas if pref == "RMA" else None,
            "refacciones": rma_partidas if pref == "RMA" else None,
            "items": rma_partidas if pref == "RMA" else None,
            "cantidad_celdas": f_osocc_n_celdas if pref == "OSOCC" else 1,
            "celdas": f_osocc_celdas if pref == "OSOCC" else None,
            "celdas_json": f_osocc_celdas_json if pref == "OSOCC" else None,
            "indicadores": f_osoi_indicadores if pref == "OSOI" else None,
            "cajas_sumadoras": f_osocs_cajas if pref == "OSOCS" else None,
        }
        orden_dict["etiqueta_instrumento"] = _construir_etiqueta_instrumento_dict(orden_dict)
        ordenes_creadas.append(orden_dict)

    if len(ordenes_creadas) != total_solicitadas:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Integridad de lote mixto violada: solicitadas={total_solicitadas}, creadas={len(ordenes_creadas)}.",
        )

    if not es_entrenamiento_val and year_full < 2027:
        for pref_u, used_cnt in offsets_pref.items():
            if used_cnt <= 0:
                continue
            ultimo_usado = siguiente_por_pref[pref_u] + used_cnt - 1
            try:
                async with _db_tx(db):
                    updated_cf = await db.execute(
                        """
                        UPDATE control_folios
                        SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, $1),
                            updated_at = NOW()
                        WHERE UPPER(TRIM(tipo_folio)) = $2 AND anio = $3
                        """,
                        ultimo_usado,
                        pref_u,
                        year_full,
                    )
                    if str(updated_cf or "").strip().endswith(" 0"):
                        await db.execute(
                            "INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at) VALUES ($1, $2, $3, NOW())",
                            pref_u,
                            year_full,
                            ultimo_usado,
                        )
            except Exception as exc_cf:
                logger.debug("[LOTE MIXTO] control_folios %s omitido: %s", pref_u, exc_cf)

    pdf_lote_b64: Optional[str] = None
    if modalidad_norm in ("FISICO", "HIBRIDO"):
        try:
            import tempfile
            from services.batch_pdf_generator import batch_pdf_generator
            with tempfile.TemporaryDirectory(prefix="pesa_mixto_resp_") as tmpdir:
                tmp_pdf = os.path.join(tmpdir, f"{id_lote_val}.pdf")
                items_pdf_in = [
                    {
                        **o,
                        "sucursal_direccion": cliente_dir,
                        "tecnico_nombre": tecnico_nom,
                    }
                    for o in ordenes_creadas
                ]
                batch_pdf_generator.generate_lote_mixto(
                    items_pdf_in,
                    output_path=tmp_pdf,
                    calca=(modalidad_norm == "FISICO"),
                )
                with open(tmp_pdf, "rb") as fh_p:
                    pdf_lote_b64 = base64.b64encode(fh_p.read()).decode("ascii")
        except Exception as exc_pdf_mix:
            logger.warning("[LOTE MIXTO] Error generando PDF combinado para %s: %s", id_lote_val, exc_pdf_mix)

    return {
        "ok": True,
        "lote_id": id_lote_val,
        "id_lote": id_lote_val,
        "es_lote_mixto": bool(resumen_lote.get("es_lote_mixto")),
        "es_entrenamiento": es_entrenamiento_val,
        "solicitadas": total_solicitadas,
        "creadas": len(ordenes_creadas),
        "folios": folios_creados,
        "folio": resumen_lote.get("folios_resumen") or folios_creados[0],
        "folio_os": resumen_lote.get("folios_resumen") or folios_creados[0],
        "resumen_lote": resumen_lote.get("etiqueta_lote") or "",
        "resumen_tipos": resumen_lote.get("desglose_tipos") or "",
        "rango_lote": rango_lote_val,
        "modalidad": modalidad_norm,
        "pdf_lote_url": f"/api/v1/ordenes/lote/{id_lote_val}/pdf",
        "pdf_base64": pdf_lote_b64,
        "ordenes": ordenes_creadas,
    }


async def _crear_orden_en_transaccion(
    body: CrearOrdenBody,
    db: Any,
    current_user: dict,
):
    """
    Crea una nueva OS (o lote de OS) directamente desde la tablet con paridad 1:1
    con el generador de formatos de Windows:
      - Todos los tipos de documento: OS, RMA, RE, LP, LV, OSOB, OSOCC, OSOI, OSOCS
      - Modalidad: Digital | Físico | Híbrido
      - Individual o Lote (con id_lote y rango_lote; cantidad == 1 -> id_lote = None)
      - Folio consecutivo real desde control_folios + ordenes_servicio (o folio_inicial manual)
      - Arreglo `equipos` por instrumento (Instrumento 1 .. N) con Excentricidad y Enlaces de Sustitución
    """
    import unicodedata as _ud_cat, re as _re_cat

    if body.id_cliente is None and body.cliente_id is not None:
        body.id_cliente = body.cliente_id
    if body.id_tecnico is None and body.tecnico_id is not None:
        body.id_tecnico = body.tecnico_id

    today = now_mexico_naive().date()
    fecha_orden = today
    if body.fecha and str(body.fecha).strip():
        try:
            fecha_orden = date.fromisoformat(str(body.fecha).strip()[:10])
        except Exception:
            fecha_orden = today
    year_full = fecha_orden.year
    year_short = str(year_full)[-2:]

    # [SEC] Modo Entrenamiento: únicamente permitido para Administrador; si no es Admin, forzar False.
    es_entrenamiento_val = bool(body.entrenamiento or body.es_entrenamiento) and es_admin(current_user)

    # [SEC] Un técnico solo puede crear OS asignadas a sí mismo; Admin/Logística a cualquiera.
    id_tecnico_asignado = body.id_tecnico
    if not tiene_visibilidad_global(current_user):
        id_tecnico_asignado = id_tecnico_de(current_user)

    pref = (body.tipo_documento or "OS").strip().upper()
    if pref.startswith("ENT-"):
        pref = pref[4:]
    if pref not in _VALID_TIPOS_FOLIO:
        pref = "OS"

    folio_req = str(body.folio_inicial or body.folio_base or "").strip()

    # Lock transaccional por tipo/año para serializar reserva atómica de lotes
    if hasattr(db, "execute"):
        try:
            async with _db_tx(db):
                await db.execute(
                    "SELECT pg_advisory_xact_lock(hashtext($1))",
                    f"folio:{pref}:{year_full}:{int(es_entrenamiento_val)}",
                )
        except Exception:
            pass

    cantidad = max(1, min(100, int(body.cantidad or 1)))
    if str(body.tipo or "").strip().lower() == "individual" and not (body.equipos and len(body.equipos) > 1):
        cantidad = max(1, cantidad)

    lote_prefix = "ENT-LOTE-" if es_entrenamiento_val else "LOTE-"
    id_lote_val = f"{lote_prefix}{uuid.uuid4().hex[:10].upper()}" if cantidad > 1 else None

    if year_full >= 2027:
        res_27 = await reservar_folios_2027_async(
            db,
            tipo=pref,
            cantidad=cantidad,
            anio=year_full,
            entrenamiento=es_entrenamiento_val,
            folio_inicial_manual=folio_req,
        )
        siguiente = int(res_27["inicio_individual"])
        folios_creados = list(res_27["folios"])
        rango_lote_val = res_27["rango_lote"]
    else:
        if es_entrenamiento_val:
            prefix_eff = f"ENT-{pref}-{year_short}"
        else:
            prefix_eff = f"{pref}-{year_short}"
        siguiente: Optional[int] = None
        if folio_req:
            parts = folio_req.upper().split("-")
            if len(parts) >= 2 and parts[-1].isdigit():
                cand_prefix = "-".join(parts[:-1]).upper()
                if es_entrenamiento_val:
                    if not cand_prefix.startswith("ENT-"):
                        cand_prefix = f"ENT-{cand_prefix}"
                    siguiente = int(parts[-1])
                    prefix_eff = cand_prefix
                elif not cand_prefix.startswith("ENT-"):
                    siguiente = int(parts[-1])
                    prefix_eff = cand_prefix

        if siguiente is None:
            seq_info = await _calcular_siguiente_folio(
                db, tipo=pref, anio=year_full, entrenamiento=es_entrenamiento_val
            )
            siguiente = int(seq_info["consecutivo"])
            prefix_eff = f"ENT-{pref}-{year_short}" if es_entrenamiento_val else f"{pref}-{year_short}"

        is_padded_3 = (
            es_entrenamiento_val
            or pref in ("OSOB", "OSOCC", "OSOI", "OSOCS")
            or prefix_eff.startswith(("OSOB", "OSOCC", "OSOI", "OSOCS", "ENT-"))
        )
        folios_creados = [
            f"{prefix_eff}-{siguiente + i:03d}" if is_padded_3 else f"{prefix_eff}-{siguiente + i}"
            for i in range(cantidad)
        ]
        rango_lote_val = f"{folios_creados[0]} al {folios_creados[-1]}" if cantidad > 1 else None

    modalidad_norm = _normalizar_modalidad(body.modalidad) or "DIGITAL"

    # Resolver nombres de cliente, sucursal y técnico para respuesta enriquecida
    cliente_nom = ""
    cliente_dir = (body.direccion or "").strip()
    sucursal_nom = (body.sucursal or "").strip()
    if body.id_cliente:
        try:
            async with _db_tx(db):
                crow = await db.fetchrow(
                    "SELECT razon_social, COALESCE(direccion, '') AS direccion FROM cat_clientes WHERE id = $1",
                    body.id_cliente,
                )
            if crow:
                cliente_nom = str(crow["razon_social"] or "")
                if not cliente_dir:
                    cliente_dir = str(crow["direccion"] or "")
        except Exception:
            pass
    if body.sucursal_id:
        try:
            async with _db_tx(db):
                srow = await db.fetchrow(
                    "SELECT COALESCE(nombre_sucursal, '') AS nombre_sucursal, COALESCE(direccion, '') AS direccion FROM cliente_sucursales WHERE id = $1",
                    body.sucursal_id,
                )
            if srow:
                if not sucursal_nom:
                    sucursal_nom = str(srow["nombre_sucursal"] or "")
                if srow["direccion"]:
                    cliente_dir = str(srow["direccion"])
        except Exception:
            pass

    tecnico_nom = ""
    if id_tecnico_asignado:
        try:
            async with _db_tx(db):
                trow = await db.fetchrow("SELECT nombre_completo FROM cat_tecnicos WHERE id = $1", id_tecnico_asignado)
            if trow:
                tecnico_nom = str(trow["nombre_completo"] or "")
        except Exception:
            pass

    tipo_srv_txt = None
    if pref == "OSOB":
        tipo_srv_txt = "Formato de Inspección y Revisión de Básculas"
    elif pref == "OSOCC":
        tipo_srv_txt = "Formato de Diagnóstico y Revisión de Celda de Carga"
    elif pref == "OSOI":
        tipo_srv_txt = "Revisión Indicadores"
    elif pref == "OSOCS":
        tipo_srv_txt = "Revisión Caja Sumadora"
    elif pref == "RMA":
        tipo_srv_txt = "Remisión de Material"
    elif pref == "RE":
        tipo_srv_txt = "Revisión de Báscula"
    elif pref == "LP":
        tipo_srv_txt = "Levantamiento de Proyecto"
    elif pref == "LV":
        tipo_srv_txt = "Levantamiento Metrológico"
    elif body.id_tipo_servicio:
        try:
            async with _db_tx(db):
                ts_row = await db.fetchrow("SELECT nombre FROM cat_tipo_servicio WHERE id = $1", body.id_tipo_servicio)
            if ts_row:
                tipo_srv_txt = str(ts_row["nombre"] or "")
        except Exception:
            pass

    _ts_norm_cat = "".join(
        c for c in _ud_cat.normalize("NFKD", str(tipo_srv_txt or "").lower())
        if not _ud_cat.combining(c)
    )
    _permite_cca = pref == "OS" and ("calibraci" in _ts_norm_cat or bool(_re_cat.search(r"\bcca\b", _ts_norm_cat)))
    _permite_dve = pref == "OS" and (
        "inspecc" in _ts_norm_cat
        or "verifica" in _ts_norm_cat
        or bool(_re_cat.search(r"\bdve\b", _ts_norm_cat))
    )
    correo_in_list = _extraer_correos_validos_lista(body.correo_destino or body.correo_cliente)
    correo_in = ", ".join(correo_in_list) if correo_in_list else None

    def _to_int_opt(v, default=None):
        if v is None or str(v).strip() == "":
            return default
        try:
            return int(float(str(v).strip()))
        except Exception:
            return default

    def _to_bool_opt(v, default=None):
        if v is None:
            return default
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in ("true", "1", "si", "sí", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return default

    # Mapa de respaldo global si no se envió lista `equipos` por tarjeta
    base_eq_fallback = {
        "marca": body.marca,
        "modelo": body.modelo,
        "serie": body.serie or body.ns,
        "id_indicador": body.id_indicador or body.id_equipo,
        "capacidad_maxima": body.capacidad_maxima,
        "division_minima": body.division_minima,
        "ubicacion": body.ubicacion,
        "id_tipo_instrumento": body.id_tipo_instrumento,
        "tipo_instrumento": body.tipo_instrumento,
        "numero_cca": body.numero_cca,
        "numero_dve": body.numero_dve,
        "dve": body.dve,
        "inicial_calibrador": body.inicial_calibrador,
        "holograma_anterior": body.holograma_anterior,
        "holograma_actualizado": body.holograma_actualizado,
        "aplica_excentricidad": body.aplica_excentricidad,
        "motivo_no_excentricidad": body.motivo_no_excentricidad,
        "puntos_excentricidad": body.puntos_excentricidad or body.filas_excentricidad,
        "puntos_exactitud": body.puntos_exactitud or body.pts_exactitud,
        "geometria_puntos": body.geometria_puntos or body.geometria_plataforma,
        "num_secciones": body.num_secciones,
        "aplica_enlaces_sustitucion": (
            body.aplica_enlaces_sustitucion
            if body.aplica_enlaces_sustitucion is not None
            else (body.aplica_sustitucion if body.aplica_sustitucion is not None else body.usa_sustitucion)
        ),
        "cantidad_enlaces": body.cantidad_enlaces or body.num_enlaces_sustitucion or body.num_enlaces,
        "unidad_medida": body.unidad_medida or "kg",
        "es_multi_intervalo": body.es_multi_intervalo,
        "intervalos": body.intervalos,
        "intervalos_json": body.intervalos_json,
    }
    equipos_in = body.equipos if (isinstance(body.equipos, list) and len(body.equipos) > 0) else None

    def _is_unique_violation(exc: Exception) -> bool:
        msg = str(exc or "").lower()
        sqlstate = str(getattr(exc, "sqlstate", "") or getattr(exc, "pgcode", "") or "")
        return (
            sqlstate == "23505"
            or "duplicate key" in msg
            or "unique constraint" in msg
            or "uq_ordenes_servicio_folio_os" in msg
        )

    async def _raise_folio_conflict(folio_dup: str) -> None:
        try:
            if year_full >= 2027:
                seq_sug = await previsualizar_folios_2027_async(
                    db, tipo=pref, cantidad=1, anio=year_full, entrenamiento=es_entrenamiento_val
                )
            else:
                seq_sug = await _calcular_siguiente_folio(
                    db, tipo=pref, anio=year_full, entrenamiento=es_entrenamiento_val
                )
            sug_str = str(seq_sug.get("folio_inicial") or "").strip()
        except Exception:
            sug_str = ""
        msg = f"El folio {folio_dup} ya existe."
        if sug_str:
            msg += f" Se sugiere el siguiente consecutivo disponible: {sug_str}."
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=msg)

    # Pre-validación de folios existentes -> HTTP 409 Conflict claro (nunca HTTP 500)
    if hasattr(db, "fetch"):
        import inspect as _insp_cat
        try:
            async with _db_tx(db):
                res_dup = db.fetch(
                    "SELECT folio_os FROM ordenes_servicio WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])",
                    [f.upper() for f in folios_creados],
                )
                if _insp_cat.isawaitable(res_dup):
                    dup_rows = await res_dup
                    for _dr in (dup_rows or []):
                        try:
                            _fd = str(_dr["folio_os"]).strip()
                        except Exception:
                            _fd = ""
                        if _fd:
                            await _raise_folio_conflict(_fd)
        except HTTPException:
            raise
        except Exception:
            pass

    ordenes_creadas = []
    creado_now = now_mexico_naive()
    creado_por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or ""
    ).strip()
    for idx, folio in enumerate(folios_creados):
        consec_num = siguiente + idx
        if equipos_in is not None:
            eq_raw = dict(equipos_in[idx]) if idx < len(equipos_in) and isinstance(equipos_in[idx], dict) else {}
            if idx == 0 and body.numero_cca and not (eq_raw.get("numero_cca") or eq_raw.get("cca")):
                eq_raw["numero_cca"] = body.numero_cca
        else:
            eq_raw = dict(base_eq_fallback)
            if cantidad > 1 and idx > 0:
                for unique_k in ("serie", "ns", "id_indicador", "id_equipo", "numero_cca", "numero_dve"):
                    eq_raw[unique_k] = None

        f_marca = str(eq_raw.get("marca") or "").strip() or None
        f_modelo = str(eq_raw.get("modelo") or "").strip() or None
        f_serie = str(eq_raw.get("serie") or eq_raw.get("ns") or "").strip() or None
        f_ideq = str(eq_raw.get("id_indicador") or eq_raw.get("id_equipo") or "").strip() or None
        f_ubic = str(eq_raw.get("ubicacion") or "").strip() or None
        f_cap_raw = eq_raw.get("capacidad_maxima") if eq_raw.get("capacidad_maxima") not in (None, "") else eq_raw.get("alcance_max")
        f_div_raw = eq_raw.get("division_minima") if eq_raw.get("division_minima") not in (None, "") else eq_raw.get("div_minima")
        f_cap_str = str(f_cap_raw).strip() if f_cap_raw is not None and str(f_cap_raw).strip() else None
        f_div_str = _norm_div_min_str(f_div_raw) if f_div_raw is not None and str(f_div_raw).strip() else None
        f_cap_num = _parse_float_opt(f_cap_raw)
        f_div_num = _parse_float_opt(f_div_str)
        f_es_multi_raw = bool(
            eq_raw.get("es_multi_intervalo")
            if eq_raw.get("es_multi_intervalo") is not None
            else body.es_multi_intervalo
        )
        f_iv_raw = (
            eq_raw.get("intervalos") if eq_raw.get("intervalos") is not None
            else (eq_raw.get("intervalos_json") if eq_raw.get("intervalos_json") is not None
                  else (body.intervalos if body.intervalos is not None else body.intervalos_json))
        )
        try:
            f_iv_norm = normalizar_intervalos(
                f_es_multi_raw,
                f_iv_raw,
                capacidad_max=f_cap_num if f_cap_num is not None else f_cap_raw,
                division_min=f_div_num if f_div_num is not None else f_div_raw,
            )
        except ValueError as e_iv_cr:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e_iv_cr))
        f_es_multi = bool(f_iv_norm.get("es_multi_intervalo"))
        f_iv_list = list(f_iv_norm.get("intervalos") or [])
        f_iv_json = json.dumps(f_iv_list, ensure_ascii=False) if f_es_multi else "[]"
        if f_es_multi and f_iv_list:
            f_cap_num = float(f_iv_norm["capacidad_max"])
            f_div_num = float(f_iv_norm["division_min"])
            f_cap_str = str(f_cap_num)
            f_div_str = _norm_div_min_str(f_div_num)
        f_tipo_inst_id = _to_int_opt(eq_raw.get("id_tipo_instrumento"), body.id_tipo_instrumento)
        _raw_ti_txt = str(eq_raw.get("tipo_instrumento") or body.tipo_instrumento or "").strip()
        if _raw_ti_txt.lower() in ("otro", "otro (especificar)"):
            _raw_ti_txt = str(
                eq_raw.get("tipo_instrumento_otro")
                or body.tipo_instrumento_otro
                or eq_raw.get("excentricidad_otro_especificacion")
                or body.excentricidad_otro_especificacion
                or ""
            ).strip()
        f_tipo_inst_txt = _raw_ti_txt or None
        if f_tipo_inst_txt:
            try:
                async with _db_tx(db):
                    if f_tipo_inst_id is not None:
                        _ti_chk = await db.fetchrow(
                            "SELECT id FROM cat_tipo_instrumento WHERE id = $1 AND LOWER(TRIM(nombre)) = LOWER(TRIM($2)) LIMIT 1",
                            int(f_tipo_inst_id),
                            f_tipo_inst_txt,
                        )
                        if not _ti_chk:
                            f_tipo_inst_id = None
                    if f_tipo_inst_id is None:
                        _ti_chk2 = await db.fetchrow(
                            "SELECT id FROM cat_tipo_instrumento WHERE LOWER(TRIM(nombre)) = LOWER(TRIM($1)) LIMIT 1",
                            f_tipo_inst_txt,
                        )
                        if _ti_chk2:
                            f_tipo_inst_id = int(_ti_chk2["id"])
            except Exception:
                pass

        _cca_raw_eq = eq_raw.get("numero_cca") or eq_raw.get("folio_cca") or eq_raw.get("cca") or (body.numero_cca if idx == 0 else None)
        _cca_cand = _limpiar_num_reg(_cca_raw_eq)
        f_cca = (_cca_cand or None) if (_permite_cca or not _ts_norm_cat or (pref == "OS" and bool(_cca_cand))) else None
        f_dve = (_limpiar_num_reg(eq_raw.get("numero_dve") or eq_raw.get("folio_dve")) or None) if (_permite_dve or not _ts_norm_cat) else None
        f_dve_div = str(eq_raw.get("dve") or "").strip() if _permite_dve else ""
        f_ini_cal = str(eq_raw.get("inicial_calibrador") or "").strip() if _permite_cca else ""
        f_holo_ant = str(eq_raw.get("holograma_anterior") or "").strip() if _permite_dve else ""
        f_holo_act = str(eq_raw.get("holograma_actualizado") or "").strip() if _permite_dve else ""

        f_aplica_exc = _to_bool_opt(eq_raw.get("aplica_excentricidad"), True)
        _mot_raw = str(
            eq_raw.get("motivo_no_excentricidad")
            or eq_raw.get("motivo_no_aplica")
            or eq_raw.get("tipo_no_apto")
            or ""
        ).strip()
        _ico_raw = str(
            eq_raw.get("excentricidad_icono")
            or body.excentricidad_icono
            or ""
        ).strip().upper()
        _esp_raw = str(
            eq_raw.get("excentricidad_otro_especificacion")
            or body.excentricidad_otro_especificacion
            or ""
        ).strip()
        if not f_aplica_exc:
            if _ico_raw == "OTRO" or _mot_raw.lower() in ("otro", "otro (especificar)", "otro (sin ícono — especificar)", "otro (sin icono — especificar)"):
                f_motivo_no = "otro"
                f_exc_icono = "OTRO"
                f_exc_otro = _esp_raw
            else:
                f_motivo_no = _mot_raw
                f_exc_icono = _ico_raw
                f_exc_otro = _esp_raw
        else:
            f_motivo_no = None
            f_exc_icono = None
            f_exc_otro = None
        f_pts_exc = _to_int_opt(
            eq_raw.get("puntos_excentricidad") or eq_raw.get("filas_excentricidad") or eq_raw.get("puntos_apoyo"),
            5,
        )
        f_pts_exact = _to_int_opt(
            eq_raw.get("puntos_exactitud") or eq_raw.get("pts_exactitud") or eq_raw.get("filas_exactitud"),
            5,
        )
        f_geo = str(
            eq_raw.get("geometria_puntos") or eq_raw.get("geometria_plataforma") or "Libre"
        ).strip() if f_aplica_exc else ""
        f_secciones = _to_int_opt(eq_raw.get("num_secciones") or eq_raw.get("secciones_camionera"), 0)

        f_aplica_enl = _to_bool_opt(
            eq_raw.get("aplica_cargas_sustitucion")
            if eq_raw.get("aplica_cargas_sustitucion") is not None
            else (
                eq_raw.get("aplica_enlaces_sustitucion")
                if eq_raw.get("aplica_enlaces_sustitucion") is not None
                else (
                    eq_raw.get("aplica_sustitucion")
                    if eq_raw.get("aplica_sustitucion") is not None
                    else eq_raw.get("usa_sustitucion")
                )
            ),
            False,
        )
        if f_aplica_exc:
            f_aplica_enl = False
        f_cant_enl = _to_int_opt(
            eq_raw.get("cantidad_enlaces") or eq_raw.get("num_enlaces_sustitucion") or eq_raw.get("num_enlaces"),
            3 if f_aplica_enl else 0,
        ) if f_aplica_enl else 0
        f_unidad = str(eq_raw.get("unidad_medida") or body.unidad_medida or "kg").strip() or "kg"

        f_osocc_n_celdas = 1
        f_osocc_celdas = None
        f_osocc_celdas_json = None
        f_osocc_dest = None
        f_osocc_cli_dest = None
        f_osoi_indicadores = None
        f_osoi_n = 1
        f_osocs_cajas = None
        f_osocs_n = 1
        f_obs_origen = (body.origen or body.destino_celda or "").strip() or None
        f_obs_ref = (body.referencia or "").strip() or None
        f_obs_gen = (body.observaciones_generales or body.observaciones or "").strip() or None
        if pref == "OSOCC":
            import sys as _sys_osocc
            from pathlib import Path as _Path_osocc
            _srv_dir_osocc = str(_Path_osocc(__file__).resolve().parents[2] / "servicios_pesa")
            if _srv_dir_osocc not in _sys_osocc.path:
                _sys_osocc.path.insert(0, _srv_dir_osocc)
            from services.osocc_utils import normalizar_osocc_payload
            _c_marca = str(body.celda_marca or eq_raw.get("celda_marca") or f_marca or "").strip()
            _c_modelo = str(body.celda_modelo or eq_raw.get("celda_modelo") or f_modelo or "").strip()
            _c_cap = str(body.celda_capacidad or eq_raw.get("celda_capacidad") or f_cap_str or "").strip()
            _c_uni = str(body.celda_unidad_capacidad or eq_raw.get("unidad_capacidad") or "kg").strip() or "kg"
            _raw_cel_seed = body.celdas if isinstance(body.celdas, list) else eq_raw.get("celdas")
            f_osocc_n_celdas, f_osocc_celdas = normalizar_osocc_payload(
                {"celdas": _raw_cel_seed, "cantidad_celdas": body.cantidad_celdas},
                cantidad_celdas_hint=body.cantidad_celdas,
                base_marca=_c_marca,
                base_modelo=_c_modelo,
                base_capacidad=_c_cap,
                base_unidad=_c_uni,
            )
            f_osocc_celdas_json = json.dumps(f_osocc_celdas, ensure_ascii=False)
            f_osocc_dest = (body.destino_celda or ("STOCK" if not body.id_cliente else "CLIENTE")).strip()
            f_osocc_cli_dest = (
                body.cliente_destino
                or cliente_nom
                or ("Básculas PESA - Laboratorio de Celdas" if f_osocc_dest.upper() == "STOCK" else "")
            )
            if not f_marca and _c_marca:
                f_marca = _c_marca
            if not f_modelo and _c_modelo:
                f_modelo = _c_modelo
            if not f_cap_str and _c_cap:
                f_cap_str = _c_cap
                f_cap_num = _parse_float_opt(_c_cap)
            if not f_ubic and f_osocc_cli_dest:
                f_ubic = f_osocc_cli_dest
        elif pref in ("OSOI", "OSOCS"):
            import sys as _sys_obs
            from pathlib import Path as _Path_obs
            _srv_dir_obs = str(_Path_obs(__file__).resolve().parents[2] / "servicios_pesa")
            if _srv_dir_obs not in _sys_obs.path:
                _sys_obs.path.insert(0, _srv_dir_obs)
            from services.observaciones_equipos_utils import normalizar_osocs_payload, normalizar_osoi_payload
            f_obs_origen = (body.origen or body.destino_celda or ("STOCK" if not body.id_cliente else "CLIENTE")).strip()
            f_osocc_cli_dest = (
                body.cliente_destino
                or cliente_nom
                or ("Stock / Laboratorio Interno Básculas PESA" if "STOCK" in f_obs_origen.upper() else "")
            )
            if not f_ubic and f_osocc_cli_dest:
                f_ubic = f_osocc_cli_dest
            if pref == "OSOI":
                _raw_ind = body.indicadores if isinstance(body.indicadores, list) else eq_raw.get("indicadores")
                f_osoi_n, f_osoi_indicadores = normalizar_osoi_payload(
                    {"indicadores": _raw_ind, "cantidad_indicadores": body.cantidad_indicadores or len(_raw_ind or []) or 1},
                    cantidad_hint=body.cantidad_indicadores,
                    base_marca=f_marca or "",
                    base_modelo=f_modelo or "",
                )
                if f_osoi_indicadores:
                    ind0 = f_osoi_indicadores[0]
                    f_marca = f_marca or ind0.get("marca") or None
                    f_modelo = f_modelo or ind0.get("modelo") or None
                    f_serie = f_serie or ind0.get("serie") or None
                    f_ideq = f_ideq or ind0.get("tag_bascula") or None
            else:
                _raw_caj = body.cajas_sumadoras if isinstance(body.cajas_sumadoras, list) else eq_raw.get("cajas_sumadoras")
                f_osocs_n, f_osocs_cajas = normalizar_osocs_payload(
                    {"cajas_sumadoras": _raw_caj, "cantidad_cajas": body.cantidad_cajas or len(_raw_caj or []) or 1},
                    cantidad_hint=body.cantidad_cajas,
                    base_marca=f_marca or "",
                    base_modelo=f_modelo or "",
                )
                if f_osocs_cajas:
                    caj0 = f_osocs_cajas[0]
                    f_marca = f_marca or caj0.get("marca") or None
                    f_modelo = f_modelo or caj0.get("modelo") or None
                    f_serie = f_serie or caj0.get("serie_id") or None
                    f_ideq = f_ideq or caj0.get("serie_id") or None

        obs_doc_final = str(
            body.observaciones or body.observaciones_tecnico or body.notas or ""
        ).strip()
        rma_partidas_list: list[dict[str, Any]] = []
        if pref == "RMA":
            from services.rma_utils import normalizar_datos_rma
            _rma_norm_cr = normalizar_datos_rma(
                {
                    **eq_raw,
                    "datos_tecnicos_json": body.datos_tecnicos_json,
                    "partidas": eq_raw.get("partidas") if eq_raw.get("partidas") is not None else body.partidas,
                    "refacciones": eq_raw.get("refacciones") if eq_raw.get("refacciones") is not None else body.refacciones,
                    "items": eq_raw.get("items") if eq_raw.get("items") is not None else body.items,
                    "observaciones": eq_raw.get("observaciones") or eq_raw.get("observaciones_tecnico") or obs_doc_final,
                    "folio_rma": folio,
                    "folio_os": folio,
                    "direccion": cliente_dir,
                    "sucursal": sucursal_nom,
                    "correo_destino": correo_in,
                    "correo_cliente": correo_in,
                }
            )
            obs_doc_final = _rma_norm_cr.get("observaciones") or obs_doc_final
            rma_partidas_list = _rma_norm_cr.get("partidas") or []
            f_dt_dict = {
                k: v
                for k, v in {
                    **_rma_norm_cr.get("datos_tecnicos_json", {}),
                    "folio_os": folio,
                    "folio_rma": folio,
                    "direccion": cliente_dir,
                    "sucursal": sucursal_nom,
                    "correo_destino": correo_in,
                    "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                }.items()
                if v is not None and v != ""
            }
        else:
            f_dt_dict = {
                k: v
                for k, v in {
                    "folio_os": folio,
                    "marca": f_marca,
                    "modelo": f_modelo,
                    "serie": f_serie,
                    "ns": f_serie,
                    "id_indicador": f_ideq,
                    "id_equipo": f_ideq,
                    "capacidad_maxima": f_cap_str,
                    "division_minima": f_div_str,
                    "ubicacion": f_ubic,
                    "tipo_instrumento": f_tipo_inst_txt,
                    "numero_cca": f_cca,
                    "cca": f_cca,
                    "numero_dve": f_dve,
                    "folio_dve": f_dve,
                    "dve": f_dve_div or None,
                    "inicial_calibrador": f_ini_cal or None,
                    "holograma_anterior": f_holo_ant or None,
                    "holograma_actualizado": f_holo_act or None,
                    "aplica_excentricidad": f_aplica_exc,
                    "motivo_no_excentricidad": f_motivo_no,
                    "motivo_no_aplica": f_motivo_no,
                    "tipo_no_apto": f_motivo_no,
                    "excentricidad_icono": f_exc_icono or None,
                    "excentricidad_otro_especificacion": f_exc_otro or None,
                    "puntos_excentricidad": f_pts_exc,
                    "filas_excentricidad": f_pts_exc,
                    "puntos_apoyo": f_pts_exc,
                    "puntos_exactitud": f_pts_exact,
                    "pts_exactitud": f_pts_exact,
                    "filas_exactitud": f_pts_exact,
                    "geometria_puntos": f_geo or None,
                    "geometria_plataforma": f_geo or None,
                    "num_secciones": f_secciones if f_secciones else None,
                    "usa_sustitucion": f_aplica_enl,
                    "aplica_sustitucion": f_aplica_enl,
                    "aplica_cargas_sustitucion": f_aplica_enl,
                    "aplica_enlaces_sustitucion": f_aplica_enl,
                    "es_enlace_sustitucion": f_aplica_enl,
                    "es_sustitucion": f_aplica_enl,
                    "cantidad_enlaces": f_cant_enl,
                    "num_enlaces_sustitucion": f_cant_enl,
                    "num_enlaces": f_cant_enl,
                    "direccion": cliente_dir,
                    "sucursal": sucursal_nom,
                    "unidad_medida": f_unidad,
                    "es_multi_intervalo": True if f_es_multi else None,
                    "intervalos": f_iv_list if f_es_multi else None,
                    "intervalos_json": f_iv_json if f_es_multi else None,
                    "correo_destino": correo_in,
                    "correo_cliente": correo_in,
                    "es_entrenamiento": es_entrenamiento_val if es_entrenamiento_val else None,
                    "cantidad_celdas": f_osocc_n_celdas if pref == "OSOCC" else None,
                    "celdas": f_osocc_celdas if pref == "OSOCC" else None,
                    "celdas_json": f_osocc_celdas_json if pref == "OSOCC" else None,
                    "destino_celda": f_osocc_dest if pref == "OSOCC" else None,
                    "cliente_destino": f_osocc_cli_dest if pref in ("OSOCC", "OSOI", "OSOCS") else None,
                    "origen": f_obs_origen if pref in ("OSOI", "OSOCS") else None,
                    "referencia": f_obs_ref if pref in ("OSOI", "OSOCS") else None,
                    "observaciones_generales": f_obs_gen if pref in ("OSOI", "OSOCS") else None,
                    "cantidad_indicadores": f_osoi_n if pref == "OSOI" else None,
                    "indicadores": f_osoi_indicadores if pref == "OSOI" else None,
                    "cantidad_cajas": f_osocs_n if pref == "OSOCS" else None,
                    "cajas_sumadoras": f_osocs_cajas if pref == "OSOCS" else None,
                }.items()
                if v is not None and v != ""
            }
        f_dt = json.dumps(f_dt_dict, ensure_ascii=False)

        try:
            async with _db_tx(db):
                await db.execute(
                    """
                    INSERT INTO ordenes_servicio (
                        folio_os, consecutivo, tipo_documento, tipo_servicio,
                        estado, estatus, modalidad, fecha,
                        id_cliente, cliente, sucursal_id, id_tecnico,
                        id_tipo_servicio, id_tipo_instrumento,
                        marca, modelo, ns, id_equipo, ubicacion,
                        alcance_max, div_minima, instrumento_capacidad, instrumento_division,
                        numero_cca, numero_dve, hologramas,
                        holograma_anterior, holograma_actualizado,
                        aplica_excentricidad, motivo_no_excentricidad,
                        filas_excentricidad, puntos_excentricidad, puntos_exactitud,
                        geometria_puntos, num_secciones,
                        usa_sustitucion, aplica_enlaces_sustitucion, cantidad_enlaces,
                        id_lote, rango_lote, datos_tecnicos_json,
                        correo_destino, correo_cliente,
                        observaciones, es_entrenamiento, sync_check_status, sync_version, updated_at
                    ) VALUES (
                        $1, $2, $3, $4,
                        'PROCESO', 'Asignada', $5, $6,
                        $7, $8, $9, $10,
                        $11, $12,
                        $13, $14, $15, $16, $17,
                        $18, $19, $20, $21,
                        $22, $23, $24,
                        $25, $26,
                        $27, $28,
                        $29, $30, $31,
                        $32, $33,
                        $34, $35, $36,
                        $37, $38, $39,
                        $40, $41,
                        $42, $43, 'ASIGNADA', 1, NOW()
                    )
                    """,
                    folio,
                    consec_num,
                    pref,
                    tipo_srv_txt,
                    modalidad_norm,
                    fecha_orden,
                    body.id_cliente,
                    cliente_nom or None,
                    body.sucursal_id,
                    id_tecnico_asignado,
                    body.id_tipo_servicio,
                    f_tipo_inst_id,
                    f_marca,
                    f_modelo,
                    f_serie,
                    f_ideq,
                    f_ubic,
                    f_cap_num,
                    f_div_num,
                    f_cap_str,
                    f_div_str,
                    f_cca,
                    f_dve,
                    (" / ".join(x for x in (f_holo_ant, f_holo_act) if x) or None),
                    f_holo_ant or None,
                    f_holo_act or None,
                    f_aplica_exc,
                    f_motivo_no,
                    f_pts_exc,
                    f_pts_exc,
                    f_pts_exact,
                    f_geo or None,
                    f_secciones,
                    f_aplica_enl,
                    f_aplica_enl,
                    f_cant_enl,
                    id_lote_val,
                    rango_lote_val,
                    f_dt,
                    correo_in,
                    correo_in,
                    obs_doc_final,
                    es_entrenamiento_val,
                )
        except Exception as exc_ins:
            if _is_unique_violation(exc_ins):
                await _raise_folio_conflict(folio)
            logger.warning("[CREAR ORDEN] INSERT extendido falló (%s), aplicando fallback compatible", exc_ins)
            try:
                await db.execute(
                    """
                    INSERT INTO ordenes_servicio (
                        folio_os, tipo_documento, tipo_servicio, estado, modalidad, fecha,
                        id_cliente, sucursal_id, id_tecnico, id_tipo_servicio,
                        marca, modelo, ns, id_equipo, ubicacion, numero_cca,
                        datos_tecnicos_json, observaciones, sync_version, updated_at
                    ) VALUES (
                        $1, $2, $3, 'PROCESO', $4, $5,
                        $6, $7, $8, $9,
                        $10, $11, $12, $13, $14, $15,
                        $16, $17, 1, NOW()
                    )
                    """,
                    folio,
                    pref,
                    tipo_srv_txt,
                    modalidad_norm,
                    fecha_orden,
                    body.id_cliente,
                    body.sucursal_id,
                    id_tecnico_asignado,
                    body.id_tipo_servicio,
                    f_marca,
                    f_modelo,
                    f_serie,
                    f_ideq,
                    f_ubic,
                    f_cca,
                    f_dt,
                    obs_doc_final,
                )
            except Exception as exc_fb:
                if _is_unique_violation(exc_fb):
                    await _raise_folio_conflict(folio)
                raise

        if f_es_multi:
            try:
                async with _db_tx(db):
                    await db.execute(
                        "UPDATE ordenes_servicio SET es_multi_intervalo = TRUE, intervalos_json = $1 WHERE folio_os = $2",
                        f_iv_json,
                        folio,
                    )
            except Exception:
                pass

        if correo_in:
            try:
                async with _db_tx(db):
                    await db.execute(
                        "UPDATE ordenes_servicio SET correo_destino = $1, correo_cliente = $1 WHERE folio_os = $2",
                        correo_in,
                        folio,
                    )
            except Exception:
                pass

        vendedor_eff_ord = normalizar_vendedor_solicitante(
            getattr(body, "vendedor_solicitante", None),
            default=VENDEDOR_DEFAULT,
        ) or VENDEDOR_DEFAULT
        try:
            async with _db_tx(db):
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET creado_formato_at    = COALESCE(creado_formato_at, $1),
                        creado_por           = COALESCE(NULLIF(TRIM(creado_por), ''), $2),
                        firmado_at           = NULL,
                        orden_en_lote        = COALESCE($4, orden_en_lote),
                        vendedor_solicitante = $5
                    WHERE folio_os = $3
                    """,
                    creado_now,
                    creado_por_nom or None,
                    folio,
                    (idx + 1 if cantidad > 1 else None),
                    vendedor_eff_ord,
                )
        except Exception:
            try:
                async with _db_tx(db):
                    await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS vendedor_solicitante TEXT")
                    await db.execute(
                        """
                        UPDATE ordenes_servicio
                        SET creado_formato_at    = COALESCE(creado_formato_at, $1),
                            creado_por           = COALESCE(NULLIF(TRIM(creado_por), ''), $2),
                            firmado_at           = NULL,
                            orden_en_lote        = COALESCE($4, orden_en_lote),
                            vendedor_solicitante = $5
                        WHERE folio_os = $3
                        """,
                        creado_now,
                        creado_por_nom or None,
                        folio,
                        (idx + 1 if cantidad > 1 else None),
                        vendedor_eff_ord,
                    )
            except Exception:
                pass

        if f_tipo_inst_txt or f_exc_icono or f_exc_otro:
            try:
                async with _db_tx(db):
                    await db.execute(
                        """
                        UPDATE ordenes_servicio
                        SET tipo_instrumento = COALESCE($1, tipo_instrumento),
                            excentricidad_icono = COALESCE($2, excentricidad_icono),
                            excentricidad_otro_especificacion = COALESCE($3, excentricidad_otro_especificacion)
                        WHERE folio_os = $4
                        """,
                        f_tipo_inst_txt,
                        f_exc_icono or None,
                        f_exc_otro or None,
                        folio,
                    )
            except Exception:
                if f_tipo_inst_txt:
                    try:
                        async with _db_tx(db):
                            await db.execute(
                                "UPDATE ordenes_servicio SET tipo_instrumento = $1 WHERE folio_os = $2",
                                f_tipo_inst_txt,
                                folio,
                            )
                    except Exception:
                        pass

        if pref == "OSOCC":
            try:
                async with _db_tx(db):
                    await db.execute(
                        "UPDATE ordenes_servicio SET cantidad_celdas = $1, celdas_json = $2 WHERE folio_os = $3",
                        f_osocc_n_celdas,
                        f_osocc_celdas_json,
                        folio,
                    )
            except Exception:
                try:
                    async with _db_tx(db):
                        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cantidad_celdas INTEGER DEFAULT 1")
                        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS celdas_json TEXT")
                        await db.execute(
                            "UPDATE ordenes_servicio SET cantidad_celdas = $1, celdas_json = $2 WHERE folio_os = $3",
                            f_osocc_n_celdas,
                            f_osocc_celdas_json,
                            folio,
                        )
                except Exception:
                    pass

        orden_dict = {
            "folio_os": folio,
            "folio": folio,
            "tipo_documento": pref,
            "cantidad_celdas": f_osocc_n_celdas if pref == "OSOCC" else 1,
            "celdas": f_osocc_celdas if pref == "OSOCC" else None,
            "celdas_json": f_osocc_celdas_json if pref == "OSOCC" else None,
            "destino_celda": f_osocc_dest if pref == "OSOCC" else None,
            "cliente_destino": f_osocc_cli_dest if pref in ("OSOCC", "OSOI", "OSOCS") else None,
            "origen": f_obs_origen if pref in ("OSOI", "OSOCS") else None,
            "cantidad_indicadores": f_osoi_n if pref == "OSOI" else None,
            "indicadores": f_osoi_indicadores if pref == "OSOI" else None,
            "cantidad_cajas": f_osocs_n if pref == "OSOCS" else None,
            "cajas_sumadoras": f_osocs_cajas if pref == "OSOCS" else None,
            "tipo_servicio": tipo_srv_txt or "",
            "id_tipo_servicio": body.id_tipo_servicio,
            "estado": "PROCESO",
            "estatus": "Asignada",
            "modalidad": modalidad_norm,
            "fecha": fecha_orden.isoformat(),
            "id_cliente": body.id_cliente,
            "cliente": cliente_nom,
            "cliente_nombre": cliente_nom,
            "sucursal_id": body.sucursal_id,
            "sucursal": sucursal_nom,
            "direccion": cliente_dir,
            "id_tecnico": id_tecnico_asignado,
            "tecnico": tecnico_nom,
            "marca": f_marca or "",
            "modelo": f_modelo or "",
            "ns": f_serie or "",
            "serie": f_serie or "",
            "id_equipo": f_ideq or "",
            "id_indicador": f_ideq or "",
            "ubicacion": f_ubic or "",
            "capacidad_maxima": f_cap_str or "",
            "division_minima": f_div_str or "",
            "tipo_instrumento": f_tipo_inst_txt or "",
            "numero_cca": f_cca or "",
            "numero_dve": f_dve or "",
            "holograma_anterior": f_holo_ant,
            "holograma_actualizado": f_holo_act,
            "aplica_excentricidad": f_aplica_exc,
            "motivo_no_excentricidad": f_motivo_no or "",
            "excentricidad_icono": f_exc_icono or "",
            "excentricidad_otro_especificacion": f_exc_otro or "",
            "filas_excentricidad": f_pts_exc,
            "puntos_excentricidad": f_pts_exc,
            "puntos_exactitud": f_pts_exact,
            "pts_exactitud": f_pts_exact,
            "geometria_puntos": f_geo,
            "geometria_plataforma": f_geo,
            "usa_sustitucion": f_aplica_enl,
            "aplica_sustitucion": f_aplica_enl,
            "aplica_enlaces_sustitucion": f_aplica_enl,
            "cantidad_enlaces": f_cant_enl,
            "num_enlaces_sustitucion": f_cant_enl,
            "num_enlaces": f_cant_enl,
            "id_lote": id_lote_val,
            "rango_lote": rango_lote_val,
            "creado_formato_at": creado_now.strftime("%Y-%m-%d %H:%M"),
            "creado_por": creado_por_nom,
            "firmado_at": None,
            "correo_destino": correo_in or "",
            "correo_cliente": correo_in or "",
            "es_entrenamiento": es_entrenamiento_val,
            "es_multi_intervalo": f_es_multi,
            "intervalos": f_iv_list,
            "intervalos_json": f_iv_json,
            "datos_tecnicos_json": f_dt,
            "observaciones": obs_doc_final,
            "partidas": rma_partidas_list if pref == "RMA" else None,
            "refacciones": rma_partidas_list if pref == "RMA" else None,
            "items": rma_partidas_list if pref == "RMA" else None,
            "orden_en_lote": (idx + 1 if cantidad > 1 else None),
        }
        orden_dict["etiqueta_instrumento"] = _construir_etiqueta_instrumento_dict(orden_dict)
        ordenes_creadas.append(orden_dict)

        if f_marca and f_modelo and not es_entrenamiento_val:
            try:
                async with _db_tx(db):
                    await db.execute(
                        "INSERT INTO catalogo_marcas_modelos (marca, modelo) VALUES ($1, $2) ON CONFLICT (marca, modelo) DO NOTHING",
                        f_marca,
                        f_modelo,
                    )
            except Exception:
                pass

    if len(folios_creados) != cantidad or len(ordenes_creadas) != cantidad:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Integridad de lote violada: se solicitaron {cantidad} orden(es) "
                f"pero se prepararon {len(ordenes_creadas)}."
            ),
        )

    # Actualizar control_folios atómicamente ÚNICAMENTE para producción (jamás en Modo Entrenamiento)
    if not es_entrenamiento_val:
        try:
            async with _db_tx(db):
                import sys as _sys
                from pathlib import Path as _Path
                _srv_dir = str(_Path(__file__).resolve().parents[2] / "servicios_pesa")
                if _srv_dir not in _sys.path:
                    _sys.path.insert(0, _srv_dir)
                from services.equipo_service import sincronizar_equipo_por_folio_async
                for _fl_sync in folios_creados:
                    await sincronizar_equipo_por_folio_async(db, _fl_sync)
        except Exception as _exc_eq_crea:
            logger.warning("[CREAR ORDEN] Auto-sync equipo omitido: %s", _exc_eq_crea)

    if not es_entrenamiento_val and year_full < 2027:
        ultimo_usado = siguiente + len(folios_creados) - 1
        try:
            async with _db_tx(db):
                updated_cf = await db.execute(
                    """
                    UPDATE control_folios
                    SET ultimo_consecutivo = GREATEST(ultimo_consecutivo, $1),
                        updated_at = NOW()
                    WHERE UPPER(TRIM(tipo_folio)) = $2 AND anio = $3
                    """,
                    ultimo_usado,
                    pref,
                    year_full,
                )
                if str(updated_cf or "").strip().endswith(" 0"):
                    await db.execute(
                        """
                        INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                        VALUES ($1, $2, $3, NOW())
                        """,
                        pref,
                        year_full,
                        ultimo_usado,
                    )
        except Exception as e_cf_up:
            logger.debug("[CREAR ORDEN] No se pudo actualizar control_folios: %s", e_cf_up)

    res_f27_lbl = formatear_resumen_lote(folios_creados)
    folio_resumen = (
        rango_lote_val
        or res_f27_lbl.get("folios_resumen")
        or (f"{folios_creados[0]} al {folios_creados[-1]}" if len(folios_creados) > 1 else folios_creados[0])
    )
    return {
        "ok": True,
        "solicitadas": cantidad,
        "creadas": len(ordenes_creadas),
        "es_entrenamiento": es_entrenamiento_val,
        "folio": folio_resumen,
        "folio_os": folio_resumen,
        "folios": folios_creados,
        "id_lote": id_lote_val,
        "rango_lote": rango_lote_val,
        "cantidad": len(ordenes_creadas),
        "tipo": body.tipo,
        "modalidad": modalidad_norm,
        "ordenes": ordenes_creadas,
    }


# ── Guardado Parcial de Datos de Instrumento (sin cerrar la orden) ────────────

@router.patch(
    "/ordenes/{folio:path}/instrumento",
    summary="Guardar y sincronizar datos parciales del instrumento sin finalizar la orden",
    tags=["Catálogos", "Órdenes de Servicio"],
)
@router.post(
    "/ordenes/{folio:path}/instrumento",
    summary="Alias POST para guardar datos parciales del instrumento sin finalizar la orden",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def actualizar_instrumento_parcial(
    folio: str,
    body: ActualizarInstrumentoBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Actualiza únicamente los datos del instrumento y números regulatorios (CCA / DVE)
    manteniendo la orden en estado 'EN_PROCESO' o 'ASIGNADA' (NUNCA la cierra).
    """
    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        """
        SELECT id, folio_os, id_tecnico, sucursal_id, estado, estatus,
               COALESCE(datos_tecnicos_json, '{}') AS datos_tecnicos_json,
               marca, modelo, ns, id_equipo, ubicacion,
               numero_cca, numero_dve,
               firma_cliente, firma_cliente_b64, firmado_at
        FROM ordenes_servicio
        WHERE folio_os = $1 OR id::text = $1
        """,
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Orden '{clean_folio}' no encontrada")

    verificar_acceso_os(current_user, row["id_tecnico"])

    actual_id = row["id"]
    actual_folio = row["folio_os"]
    req_est = str(body.estatus or "").strip().upper()
    if req_est == "ASIGNADA":
        cand_estado = "ASIGNADA"
        cand_estatus = "Asignada"
    else:
        cand_estado = "EN_PROCESO"
        cand_estatus = "En Proceso"

    # NEVER-WIPE: si la orden ya está firmada o cerrada, JAMÁS retroceder a estado abierto
    nuevo_estado, nuevo_estatus = proteger_estado_no_downgrade(
        row.get("estado"),
        row.get("estatus"),
        cand_estado,
        cand_estatus,
        actual_firma=row.get("firma_cliente") or row.get("firma_cliente_b64"),
        actual_firmado_at=row.get("firmado_at"),
    )

    # Resolver valores proporcionados (NEVER-WIPE en texto de equipo; permitir limpiar CCA/DVE explícitos)
    marca_val = clean_non_empty_str(body.marca)
    modelo_val = clean_non_empty_str(body.modelo)
    serie_raw = body.serie if body.serie is not None else body.ns
    serie_val = clean_non_empty_str(serie_raw)
    id_ind_raw = body.id_indicador if body.id_indicador is not None else body.id_equipo
    id_ind_val = clean_non_empty_str(id_ind_raw)
    ubic_val = clean_non_empty_str(body.ubicacion)
    tipo_inst_val = clean_non_empty_str(body.tipo_instrumento)
    if tipo_inst_val is not None and tipo_inst_val.lower() in ("otro", "otro (especificar)"):
        _otro_ti = str(body.tipo_instrumento_otro or body.excentricidad_otro_especificacion or "").strip()
        if _otro_ti and _otro_ti.lower() not in ("otro", "otro (especificar)"):
            tipo_inst_val = _otro_ti

    cap_raw = body.capacidad_maxima if body.capacidad_maxima is not None else body.alcance_max
    cap_str = str(cap_raw).strip() if cap_raw is not None else None
    cap_num = _parse_float_opt(cap_raw)

    div_raw = body.division_minima if body.division_minima is not None else body.div_minima
    div_str = _norm_div_min_str(div_raw) if div_raw is not None else None
    div_num = _parse_float_opt(div_str)

    cca_provided = (body.numero_cca is not None) or (body.cca is not None)
    cca_val = _limpiar_num_reg(body.numero_cca if body.numero_cca is not None else body.cca) if cca_provided else None

    dve_provided = (body.numero_dve is not None) or (body.folio_dve is not None)
    dve_val = _limpiar_num_reg(body.numero_dve if body.numero_dve is not None else body.folio_dve) if dve_provided else None

    aplica_exc_val = body.aplica_excentricidad
    motivo_no_val = body.motivo_no_excentricidad.strip() if body.motivo_no_excentricidad is not None else None
    exc_ico_val = body.excentricidad_icono.strip().upper() if body.excentricidad_icono is not None else None
    exc_otro_val = body.excentricidad_otro_especificacion.strip() if body.excentricidad_otro_especificacion is not None else None
    if aplica_exc_val is True:
        motivo_no_val = ""
        exc_ico_val = ""
        exc_otro_val = ""
    elif aplica_exc_val is False and (
        exc_ico_val == "OTRO"
        or (motivo_no_val or "").lower() in ("otro", "otro (especificar)", "otro (sin ícono — especificar)", "otro (sin icono — especificar)")
    ):
        motivo_no_val = "otro"
        exc_ico_val = "OTRO"

    # Fusionar en datos_tecnicos_json existente sin perder mediciones ni otros metadatos
    dt_existing: dict = {}
    try:
        raw_dt = row["datos_tecnicos_json"]
        if isinstance(raw_dt, dict):
            dt_existing = dict(raw_dt)
        elif isinstance(raw_dt, str) and raw_dt.strip():
            parsed = json.loads(raw_dt)
            if isinstance(parsed, dict):
                dt_existing = parsed
    except Exception:
        dt_existing = {}

    pts_exc_val = body.puntos_excentricidad if body.puntos_excentricidad is not None else body.filas_excentricidad
    pts_exact_val = body.puntos_exactitud if body.puntos_exactitud is not None else body.pts_exactitud
    geo_val = (body.geometria_puntos if body.geometria_puntos is not None else body.geometria_plataforma)
    if geo_val is not None:
        geo_val = geo_val.strip()
    aplica_enl_val = (
        body.aplica_cargas_sustitucion
        if body.aplica_cargas_sustitucion is not None
        else (
            body.aplica_enlaces_sustitucion
            if body.aplica_enlaces_sustitucion is not None
            else (body.aplica_sustitucion if body.aplica_sustitucion is not None else body.usa_sustitucion)
        )
    )
    cant_enl_val = (
        0
        if aplica_enl_val is False
        else (
            body.cantidad_enlaces
            if body.cantidad_enlaces is not None
            else (body.num_enlaces_sustitucion if body.num_enlaces_sustitucion is not None else body.num_enlaces)
        )
    )

    merge_updates = {
        "marca": marca_val,
        "modelo": modelo_val,
        "serie": serie_val,
        "ns": serie_val,
        "id_indicador": id_ind_val,
        "id_equipo": id_ind_val,
        "capacidad_maxima": cap_str,
        "division_minima": div_str,
        "ubicacion": ubic_val,
        "tipo_instrumento": tipo_inst_val,
        "aplica_excentricidad": aplica_exc_val,
        "motivo_no_excentricidad": motivo_no_val,
        "excentricidad_icono": exc_ico_val,
        "excentricidad_otro_especificacion": exc_otro_val,
        "puntos_excentricidad": pts_exc_val,
        "filas_excentricidad": pts_exc_val,
        "puntos_exactitud": pts_exact_val,
        "pts_exactitud": pts_exact_val,
        "geometria_puntos": geo_val,
        "geometria_plataforma": geo_val,
        "usa_sustitucion": aplica_enl_val,
        "aplica_sustitucion": aplica_enl_val,
        "aplica_cargas_sustitucion": aplica_enl_val,
        "aplica_enlaces_sustitucion": aplica_enl_val,
        "es_sustitucion": aplica_enl_val,
        "es_enlace_sustitucion": aplica_enl_val,
        "cantidad_enlaces": cant_enl_val,
        "num_enlaces_sustitucion": cant_enl_val,
        "num_enlaces": cant_enl_val,
        "unidad_medida": body.unidad_medida,
        "holograma_anterior": body.holograma_anterior,
        "holograma_actualizado": body.holograma_actualizado,
    }
    iv_patch_norm: Optional[dict[str, Any]] = None
    if body.es_multi_intervalo is not None or body.intervalos is not None or body.intervalos_json is not None:
        es_mi_req = bool(body.es_multi_intervalo) if body.es_multi_intervalo is not None else bool(dt_existing.get("es_multi_intervalo"))
        iv_in_patch = body.intervalos if body.intervalos is not None else body.intervalos_json
        try:
            iv_patch_norm = normalizar_intervalos(
                es_mi_req,
                iv_in_patch,
                capacidad_max=cap_num if cap_num is not None else cap_str,
                division_min=div_num if div_num is not None else div_str,
            )
        except ValueError as e_iv_patch:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e_iv_patch))
        if iv_patch_norm.get("es_multi_intervalo"):
            cap_num = float(iv_patch_norm["capacidad_max"])
            div_num = float(iv_patch_norm["division_min"])
            cap_str = str(cap_num)
            div_str = _norm_div_min_str(div_num)
            merge_updates["capacidad_maxima"] = cap_str
            merge_updates["division_minima"] = div_str
            merge_updates["es_multi_intervalo"] = True
            merge_updates["intervalos"] = list(iv_patch_norm["intervalos"])
            merge_updates["intervalos_json"] = json.dumps(iv_patch_norm["intervalos"], ensure_ascii=False)
        else:
            dt_existing["es_multi_intervalo"] = False
            dt_existing["es_multi_intervalo_clear"] = True
            dt_existing["intervalos"] = []
            dt_existing["intervalos_json"] = "[]"
    for k, v in merge_updates.items():
        if v is not None:
            dt_existing[k] = v
    if cca_provided:
        dt_existing["numero_cca"] = cca_val or ""
        dt_existing["cca"] = cca_val or ""
    if dve_provided:
        dt_existing["numero_dve"] = dve_val or ""
        dt_existing["folio_dve"] = dve_val or ""

    dt_json_final = merge_datos_json_never_wipe(row["datos_tecnicos_json"], dt_existing) or "{}"

    # Resolver id_tipo_instrumento si se proporcionó nombre (limpiar a NULL si es tipo personalizado "Otro")
    id_tipo_inst = None
    tipo_inst_provided = tipo_inst_val is not None
    if tipo_inst_val:
        try:
            ti_r = await db.fetchrow(
                "SELECT id FROM cat_tipo_instrumento WHERE LOWER(TRIM(nombre)) = LOWER(TRIM($1)) LIMIT 1",
                tipo_inst_val,
            )
            if ti_r:
                id_tipo_inst = int(ti_r["id"])
        except Exception:
            pass

    try:
        await db.execute(
            """
            UPDATE ordenes_servicio SET
                estado                  = $1,
                estatus                 = $2,
                marca                   = COALESCE($3, marca),
                modelo                  = COALESCE($4, modelo),
                ns                      = COALESCE($5, ns),
                id_equipo               = COALESCE($6, id_equipo),
                ubicacion               = COALESCE($7, ubicacion),
                alcance_max             = COALESCE($8, alcance_max),
                div_minima              = COALESCE($9, div_minima),
                instrumento_capacidad   = COALESCE($10, instrumento_capacidad),
                instrumento_division    = COALESCE($11, instrumento_division),
                id_tipo_instrumento     = CASE WHEN $30::boolean THEN $12 ELSE id_tipo_instrumento END,
                tipo_instrumento        = COALESCE($31, tipo_instrumento),
                numero_cca              = CASE WHEN $13::boolean THEN $14 ELSE numero_cca END,
                numero_dve              = CASE WHEN $15::boolean THEN $16 ELSE numero_dve END,
                aplica_excentricidad    = COALESCE($17, aplica_excentricidad),
                motivo_no_excentricidad = COALESCE($18, motivo_no_excentricidad),
                filas_excentricidad     = COALESCE($25, filas_excentricidad),
                puntos_excentricidad    = COALESCE($25, puntos_excentricidad),
                puntos_exactitud        = COALESCE($26, puntos_exactitud),
                geometria_puntos        = COALESCE($27, geometria_puntos),
                usa_sustitucion         = COALESCE($28, usa_sustitucion),
                aplica_cargas_sustitucion = COALESCE($28, aplica_cargas_sustitucion),
                aplica_enlaces_sustitucion = COALESCE($28, aplica_enlaces_sustitucion),
                cantidad_enlaces        = COALESCE($29, cantidad_enlaces),
                unidad_medida           = COALESCE($19, unidad_medida),
                holograma_anterior      = COALESCE($20, holograma_anterior),
                holograma_actualizado   = COALESCE($21, holograma_actualizado),
                sucursal_id             = COALESCE($22, sucursal_id),
                datos_tecnicos_json     = $23,
                sync_version            = COALESCE(sync_version, 0) + 1,
                updated_at              = NOW()
            WHERE id = $24
            """,
            nuevo_estado,
            nuevo_estatus,
            marca_val,
            modelo_val,
            serie_val,
            id_ind_val,
            ubic_val,
            cap_num,
            div_num,
            cap_str,
            div_str,
            id_tipo_inst,
            cca_provided,
            cca_val or "",
            dve_provided,
            dve_val or "",
            aplica_exc_val,
            motivo_no_val,
            body.unidad_medida,
            body.holograma_anterior,
            body.holograma_actualizado,
            body.sucursal_id,
            dt_json_final,
            actual_id,
            pts_exc_val,
            pts_exact_val,
            geo_val,
            aplica_enl_val,
            cant_enl_val,
            tipo_inst_provided,
            tipo_inst_val,
        )
    except Exception as exc_upd:
        logger.warning("[PATCH INSTRUMENTO] UPDATE completo falló (%s), usando fallback compatible", exc_upd)
        await db.execute(
            """
            UPDATE ordenes_servicio SET
                estado              = $1,
                estatus             = $2,
                marca               = COALESCE($3, marca),
                modelo              = COALESCE($4, modelo),
                ns                  = COALESCE($5, ns),
                id_equipo           = COALESCE($6, id_equipo),
                ubicacion           = COALESCE($7, ubicacion),
                alcance_max         = COALESCE($8, alcance_max),
                div_minima          = COALESCE($9, div_minima),
                numero_cca          = CASE WHEN $10::boolean THEN $11 ELSE numero_cca END,
                aplica_excentricidad= COALESCE($12, aplica_excentricidad),
                datos_tecnicos_json = $13,
                updated_at          = NOW()
            WHERE id = $14
            """,
            nuevo_estado,
            nuevo_estatus,
            marca_val,
            modelo_val,
            serie_val,
            id_ind_val,
            ubic_val,
            cap_num,
            div_num,
            cca_provided,
            cca_val or "",
            aplica_exc_val,
            dt_json_final,
            actual_id,
        )

    if iv_patch_norm is not None:
        try:
            _mi_p = bool(iv_patch_norm.get("es_multi_intervalo"))
            _ivj_p = json.dumps(iv_patch_norm.get("intervalos") or [], ensure_ascii=False) if _mi_p else "[]"
            await db.execute(
                "UPDATE ordenes_servicio SET es_multi_intervalo = $1, intervalos_json = $2 WHERE id = $3",
                _mi_p, _ivj_p, actual_id,
            )
        except Exception:
            pass

    if exc_ico_val is not None or exc_otro_val is not None:
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio
                SET excentricidad_icono = COALESCE($1, excentricidad_icono),
                    excentricidad_otro_especificacion = COALESCE($2, excentricidad_otro_especificacion)
                WHERE id = $3
                """,
                exc_ico_val,
                exc_otro_val,
                actual_id,
            )
        except Exception:
            pass

    # Registrar marca/modelo y equipo de sucursal para autocompletado futuro
    eff_marca = marca_val if marca_val is not None else str(row["marca"] or "").strip()
    eff_modelo = modelo_val if modelo_val is not None else str(row["modelo"] or "").strip()
    eff_serie = serie_val if serie_val is not None else str(row["ns"] or "").strip()
    eff_id_ind = id_ind_val if id_ind_val is not None else str(row["id_equipo"] or "").strip()
    eff_ubic = ubic_val if ubic_val is not None else str(row["ubicacion"] or "").strip()
    eff_cca = cca_val if cca_provided else _limpiar_num_reg(row["numero_cca"])
    eff_dve = dve_val if dve_provided else _limpiar_num_reg(row.get("numero_dve") if isinstance(row, dict) else row["numero_dve"])
    eff_suc_id = body.sucursal_id or row["sucursal_id"]

    if eff_marca and eff_modelo:
        try:
            await db.execute(
                "INSERT INTO catalogo_marcas_modelos (marca, modelo) VALUES ($1, $2) ON CONFLICT (marca, modelo) DO NOTHING",
                eff_marca, eff_modelo,
            )
        except Exception:
            pass

    if eff_suc_id and (eff_serie or eff_id_ind):
        _sn_invalid = {"", "s/n", "sn", "n/a", "na", "sin serie", "-", "--", "none", "null"}
        serie_real = None if str(eff_serie or "").strip().lower() in _sn_invalid else str(eff_serie or "").strip()
        ind_real = None if str(eff_id_ind or "").strip().lower() in _sn_invalid else str(eff_id_ind or "").strip()
        if serie_real or ind_real:
            try:
                eq_exist = None
                if serie_real:
                    eq_exist = await db.fetchrow(
                        """
                        SELECT id FROM cliente_equipos
                        WHERE sucursal_id = $1
                          AND UPPER(TRIM(COALESCE(numero_serie, ''))) = UPPER(TRIM($2))
                        ORDER BY id DESC LIMIT 1
                        """,
                        eff_suc_id,
                        serie_real,
                    )
                if eq_exist is None and ind_real:
                    eq_exist = await db.fetchrow(
                        """
                        SELECT id FROM cliente_equipos
                        WHERE sucursal_id = $1
                          AND UPPER(TRIM(COALESCE(id_indicador_equipo, ''))) = UPPER(TRIM($2))
                        ORDER BY id DESC LIMIT 1
                        """,
                        eff_suc_id,
                        ind_real,
                    )
                if eq_exist and dict(eq_exist).get("id"):
                    await db.execute(
                        """
                        UPDATE cliente_equipos SET
                            marca               = COALESCE(NULLIF($1, ''), marca),
                            modelo              = COALESCE(NULLIF($2, ''), modelo),
                            numero_serie        = COALESCE($3, numero_serie),
                            id_indicador_equipo = COALESCE($4, id_indicador_equipo),
                            ubicacion_interna   = COALESCE(NULLIF($5, ''), ubicacion_interna),
                            capacidad_maxima    = COALESCE(NULLIF($6, ''), capacidad_maxima),
                            division_minima     = COALESCE(NULLIF($7, ''), division_minima),
                            tipo_instrumento    = COALESCE(NULLIF($8, ''), tipo_instrumento),
                            activo              = TRUE
                        WHERE id = $9
                        """,
                        eff_marca, eff_modelo, serie_real, ind_real,
                        eff_ubic, cap_str, div_str, tipo_inst_val, dict(eq_exist)["id"],
                    )
                    if iv_patch_norm is not None:
                        try:
                            _ce_mi = bool(iv_patch_norm.get("es_multi_intervalo"))
                            _ce_ivj = json.dumps(iv_patch_norm.get("intervalos") or [], ensure_ascii=False) if _ce_mi else "[]"
                            await db.execute(
                                "UPDATE cliente_equipos SET es_multi_intervalo = $1, intervalos_json = $2 WHERE id = $3",
                                _ce_mi, _ce_ivj, dict(eq_exist)["id"],
                            )
                        except Exception:
                            pass
                else:
                    _new_ce_id = await db.fetchval(
                        """
                        INSERT INTO cliente_equipos (
                            sucursal_id, marca, modelo, numero_serie,
                            id_indicador_equipo, ubicacion_interna,
                            capacidad_maxima, division_minima, tipo_instrumento, activo
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, TRUE)
                        RETURNING id
                        """,
                        eff_suc_id, eff_marca, eff_modelo, serie_real,
                        ind_real, eff_ubic, cap_str, div_str, tipo_inst_val,
                    )
                    if iv_patch_norm is not None and _new_ce_id:
                        try:
                            _ce_mi = bool(iv_patch_norm.get("es_multi_intervalo"))
                            _ce_ivj = json.dumps(iv_patch_norm.get("intervalos") or [], ensure_ascii=False) if _ce_mi else "[]"
                            await db.execute(
                                "UPDATE cliente_equipos SET es_multi_intervalo = $1, intervalos_json = $2 WHERE id = $3",
                                _ce_mi, _ce_ivj, int(_new_ce_id),
                            )
                        except Exception:
                            pass
            except Exception as _ce_exc:
                logger.debug("[PATCH INSTRUMENTO] cliente_equipos sync omitido: %s", _ce_exc)

    resumen = {
        "ok": True,
        "folio_os": actual_folio,
        "folio": actual_folio,
        "estado": nuevo_estado,
        "estatus": nuevo_estatus,
        "marca": eff_marca,
        "modelo": eff_modelo,
        "serie": eff_serie,
        "id_indicador": eff_id_ind,
        "ubicacion": eff_ubic,
        "numero_cca": eff_cca or "",
        "numero_dve": eff_dve or "",
    }
    resumen["etiqueta_instrumento"] = _construir_etiqueta_instrumento_dict(resumen)
    try:
        import sys as _sys
        from pathlib import Path as _Path
        _srv_dir = str(_Path(__file__).resolve().parents[2] / "servicios_pesa")
        if _srv_dir not in _sys.path:
            _sys.path.insert(0, _srv_dir)
        from services.equipo_service import sincronizar_equipo_por_folio_async
        await sincronizar_equipo_por_folio_async(db, actual_folio)
    except Exception as _exc_eq_inst:
        logger.warning("[PATCH INSTRUMENTO] Auto-sync equipo omitido (%s): %s", actual_folio, _exc_eq_inst)
    return resumen


# ── Adjuntar escaneo ──────────────────────────────────────────────────────────

def _normalizar_modalidad(valor) -> Optional[str]:
    """'Físico' → 'FISICO'; 'Híbrido' → 'HIBRIDO'; 'Digital' → 'DIGITAL'; otro → None."""
    if valor is None:
        return None
    v = str(valor).strip().upper().replace("Í", "I")
    if v.startswith("FISIC"):
        return "FISICO"
    if v.startswith("HIBRID"):
        return "HIBRIDO"
    if v.startswith("DIGITAL"):
        return "DIGITAL"
    return None


@router.post(
    "/ordenes/{os_id}/adjunto",
    summary="Adjuntar escaneo a una OS",
    tags=["Catálogos"],
)
async def adjuntar_escaneo(
    os_id:    int,
    folio_os: str      = Form(...),
    archivo:  UploadFile = File(...),
    modalidad: Optional[str] = Form(None),
    estatus:   Optional[str] = Form(None),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Recibe un archivo (imagen/PDF) y lo adjunta como escaneo a la OS indicada.
    La OS se localiza PRIMERO por folio; os_id solo se usa como respaldo
    (la tablet no conoce el id del servidor). Si el archivo es PDF se guarda
    también en pdf_b64 (persistente) y se marca estatus 'Cerrado'.
    """
    clean_folio = (folio_os or "").strip()
    row = None
    if clean_folio:
        row = await db.fetchrow(
            "SELECT id, folio_os, id_tecnico, fecha, fecha_servicio, fecha_servicio_origen FROM ordenes_servicio WHERE folio_os = $1",
            clean_folio,
        )
    if row is None and os_id and os_id > 0:
        row = await db.fetchrow(
            "SELECT id, folio_os, id_tecnico, fecha, fecha_servicio, fecha_servicio_origen FROM ordenes_servicio WHERE id = $1",
            os_id,
        )
    if row is None:
        raise HTTPException(status_code=404, detail="Orden de servicio no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"])

    folio = row["folio_os"]
    actual_id = row["id"]

    # Guardar archivo
    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    os.makedirs(upload_dir, exist_ok=True)

    ext        = os.path.splitext(archivo.filename or "scan.jpg")[1] or ".jpg"
    folio_fs   = sanitizar_folio_archivo(folio) or "ORDEN"
    filename   = f"{folio_fs}-ESCANEADO-{uuid.uuid4().hex[:8]}{ext}"
    filepath   = os.path.join(upload_dir, filename)

    content    = await archivo.read()
    with open(filepath, "wb") as f:
        f.write(content)

    es_pdf     = ext.lower() == ".pdf" or content[:4] == b"%PDF"
    pdf_b64    = clean_non_empty_b64(base64.b64encode(content).decode("ascii")) if es_pdf else None
    modalidad_n = _normalizar_modalidad(modalidad) or "FISICO"
    estatus_n  = (estatus or "").strip() or "Cerrado"
    estado_n   = "Cerrado" if es_pdf else "ESCANEADA"
    firmado_now = now_mexico_naive()

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET estado       = $1,
            estatus      = $2,
            modalidad    = $3,
            pdf_url      = $4,
            pdf_b64      = COALESCE(NULLIF(TRIM($5), ''), pdf_b64),
            pdf_base64   = COALESCE(NULLIF(TRIM($5), ''), pdf_base64),
            pdf_generado = CASE WHEN $5::text IS NULL OR TRIM($5::text) = '' THEN pdf_generado ELSE TRUE END,
            has_pdf      = CASE WHEN $5::text IS NULL OR TRIM($5::text) = '' THEN has_pdf ELSE TRUE END,
            updated_at   = NOW()
        WHERE id = $6
        """,
        estado_n,
        estatus_n,
        modalidad_n,
        f"/uploads/{filename}",
        pdf_b64,
        actual_id,
    )
    if pdf_b64:
        await guardar_respaldo_firma_inmutable(
            db,
            id_os=actual_id,
            folio_os=folio,
            estado=estado_n,
            pdf_b64=pdf_b64,
            origen="adjuntar_escaneo",
            creado_por=str(current_user.get("nombre_completo") or current_user.get("username") or "").strip(),
        )
    _fs_adj, _orig_adj = resolver_fecha_servicio_protegida(
        row.get("fecha_servicio") or row.get("fecha"),
        row.get("fecha_servicio_origen"),
        None,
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
            firmado_now,
            _fs_adj or firmado_now.date(),
            _orig_adj,
            actual_id,
        )
    except Exception:
        pass

    return {
        "folio_os":  folio,
        "archivo":   filename,
        "estado":    estado_n,
        "estatus":   estatus_n,
        "modalidad": modalidad_n,
        "size_kb":   round(len(content) / 1024, 1),
    }


# ── Descarga de PDF de la OS ──────────────────────────────────────────────────

@router.get(
    "/ordenes/{folio:path}/pdf",
    summary="Descargar PDF de una OS",
    tags=["Catálogos", "Órdenes de Servicio"],
)
@router.get(
    "/ordenes/{folio:path}/download-pdf",
    summary="Descargar PDF de una OS (alias download-pdf)",
    tags=["Catálogos", "Órdenes de Servicio"],
)
@router.get(
    "/pdf/{folio:path}",
    summary="Descargar PDF vigente de una OS (alias corto, sin caché)",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def download_pdf_orden(
    folio: str,
    db=Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_user),
):
    from pesa_api.routers.os_router import download_pdf
    resp = await download_pdf(folio_os=normalizar_folio_param(folio), db=db, current_user=current_user)
    # Siempre la versión vigente (p. ej. tras re-estampar la firma del técnico)
    try:
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
    except Exception:
        pass
    return resp


# ── Subida directa de PDF generado desde la tablet ───────────────────────────

@router.post(
    "/ordenes/{folio:path}/upload-pdf",
    summary="Subir PDF generado por la tablet a Render",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def upload_pdf_tablet(
    folio: str,
    request: Request,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Recibe el archivo binario PDF generado por la tablet al finalizar el servicio.
    Soporta multipart/form-data (archivos directos) o JSON con payload base64.
    Guarda el archivo en el servidor, actualiza pdf_b64, pdf_base64, has_pdf, pdf_url y pdf_path en PostgreSQL,
    y marca la OS como COMPLETADA y SINCRONIZADA para que Windows/Mac habiliten
    de inmediato 'Ver PDF' / 'Descargar PDF'.
    """
    content: Optional[bytes] = None
    folio_os: Optional[str] = None
    os_id: Optional[int] = None
    data: Optional[str] = None
    content_type = request.headers.get("content-type", "").lower()

    correo_cliente: Optional[str] = None
    firmado_at_top: Optional[str] = None
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="JSON mal formado")
        folio_os = body.get("folio") or body.get("folio_os")
        correo_cliente = body.get("correo_cliente") or body.get("email_cliente") or body.get("correo")
        firmado_at_top = body.get("firmado_at") or body.get("fecha_cierre")
        if body.get("os_id"):
            try:
                os_id = int(body["os_id"])
            except Exception:
                pass
        b64_str = body.get("pdf_base64") or body.get("pdf_b64") or body.get("file_base64")
        if b64_str:
            try:
                content = base64.b64decode(b64_str.strip())
            except Exception as e_dec:
                raise HTTPException(status_code=400, detail=f"Base64 inválido: {e_dec}")
        data_val = body.get("data")
        if isinstance(data_val, dict):
            data = json.dumps(data_val)
            if not correo_cliente:
                correo_cliente = data_val.get("correo_cliente") or data_val.get("email_cliente") or data_val.get("correo")
            if not firmado_at_top:
                firmado_at_top = data_val.get("firmado_at") or data_val.get("fecha_cierre")
        elif isinstance(data_val, str):
            data = data_val
    else:
        form = await request.form()
        target_file = form.get("file") or form.get("archivo")
        if target_file and hasattr(target_file, "read"):
            content = await target_file.read()
        folio_os = form.get("folio_os") or form.get("folio")
        correo_cliente = form.get("correo_cliente") or form.get("email_cliente") or form.get("correo")
        firmado_at_top = form.get("firmado_at") or form.get("fecha_cierre")
        if form.get("os_id"):
            try:
                os_id = int(form.get("os_id"))
            except Exception:
                pass
        data_val = form.get("data")
        if isinstance(data_val, str):
            data = data_val
            try:
                dj = json.loads(data_val)
                if isinstance(dj, dict):
                    if not correo_cliente:
                        correo_cliente = dj.get("correo_cliente") or dj.get("email_cliente") or dj.get("correo")
                    if not firmado_at_top:
                        firmado_at_top = dj.get("firmado_at") or dj.get("fecha_cierre")
            except Exception:
                pass

    if not content:
        raise HTTPException(status_code=400, detail="No se proporcionó ningún archivo o base64 de PDF")

    clean_folio = normalizar_folio_param(folio_os or folio)
    row = await db.fetchrow(
        """
        SELECT id, folio_os, estado, estatus, id_tecnico, tecnico_recaba_firma_id,
               observaciones, datos_tecnicos_json, firmado_at,
               fecha, fecha_servicio, fecha_conclusion, fecha_servicio_origen,
               NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual,
               NULLIF(TRIM(COALESCE(firma_cliente, firma_cliente_b64, '')), '') AS firma_cliente_actual
        FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1
        """,
        clean_folio,
    )
    if row is None and os_id:
        row = await db.fetchrow(
            """
            SELECT id, folio_os, estado, estatus, id_tecnico, tecnico_recaba_firma_id,
                   observaciones, datos_tecnicos_json, firmado_at,
                   fecha, fecha_servicio, fecha_conclusion, fecha_servicio_origen,
                   NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual,
                   NULLIF(TRIM(COALESCE(firma_cliente, firma_cliente_b64, '')), '') AS firma_cliente_actual
            FROM ordenes_servicio WHERE id = $1
            """,
            os_id,
        )
    if row is None:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"], row.get("tecnico_recaba_firma_id"))

    mi_id_up = id_tecnico_de(current_user)
    rec_id_up = row.get("tecnico_recaba_firma_id")
    es_recabador_up = (
        mi_id_up is not None
        and rec_id_up is not None
        and int(rec_id_up) == int(mi_id_up)
        and row["id_tecnico"] != mi_id_up
    )
    recabada_por_up = (
        str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "").strip()
        if es_recabador_up else None
    )

    actual_folio = row["folio_os"]
    actual_id = row["id"]

    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    folio_fs = sanitizar_folio_archivo(actual_folio) or "ORDEN"
    filename = f"{folio_fs}.pdf"
    filepath = os.path.join(upload_dir, filename)

    # Escritura atómica sobrescribiendo siempre la versión anterior del folio
    tmp_filepath = f"{filepath}.tmp"
    with open(tmp_filepath, "wb") as f:
        f.write(content)
    os.replace(tmp_filepath, filepath)

    pdf_b64 = base64.b64encode(content).decode("ascii")

    # Actualizar estado, pdf_b64, pdf_base64, has_pdf, pdf_url, pdf_version y sync_status en PostgreSQL
    try:
        upd_status = await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado            = 'Cerrado',
                estatus           = 'Cerrado',
                pdf_b64           = $1,
                pdf_base64        = $1,
                pdf_url           = $2,
                pdf_path          = $3,
                pdf_descargado    = FALSE,
                pdf_generado      = TRUE,
                has_pdf           = TRUE,
                pdf_version       = COALESCE(pdf_version, 1) + 1,
                pendiente_firma   = FALSE,
                firma_recabada_por = COALESCE($5, firma_recabada_por),
                fecha_cierre      = NOW(),
                sync_check_status = 'SUBIDA_SERVIDOR',
                fecha_subida_servidor = NOW(),
                sync_status       = 'SINCRONIZADO',
                sync_version      = COALESCE(sync_version, 0) + 1,
                sync_at           = NOW(),
                updated_at        = NOW()
            WHERE id = $4
            """,
            pdf_b64,
            f"/uploads/{filename}",
            filepath,
            actual_id,
            recabada_por_up,
        )
    except Exception:
        upd_status = await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado            = 'Cerrado',
                estatus           = 'Cerrado',
                pdf_b64           = $1,
                pdf_base64        = $1,
                pdf_url           = $2,
                pdf_path          = $3,
                pdf_descargado    = FALSE,
                pdf_generado      = TRUE,
                has_pdf           = TRUE,
                sync_check_status = 'SUBIDA_SERVIDOR',
                fecha_subida_servidor = NOW(),
                sync_status       = 'SINCRONIZADO',
                sync_version      = COALESCE(sync_version, 0) + 1,
                sync_at           = NOW(),
                updated_at        = NOW()
            WHERE id = $4
            """,
            pdf_b64,
            f"/uploads/{filename}",
            filepath,
            actual_id,
        )

    if str(upd_status or "").strip().endswith(" 0"):
        raise HTTPException(
            status_code=409,
            detail=f"OS '{actual_folio}' no se pudo actualizar en el servidor (id={actual_id})",
        )

    firmado_dt_up = parsear_timestamp_mexico_naive(firmado_at_top) or now_mexico_naive()
    _fs_up_cat, _orig_up_cat = resolver_fecha_servicio_protegida(
        row.get("fecha_servicio") or row.get("fecha"),
        row.get("fecha_servicio_origen"),
        None,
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
            firmado_dt_up, _fs_up_cat, _orig_up_cat, actual_id,
        )
    except Exception as exc_fa:
        logger.debug("[UPLOAD-PDF] Actualización firmado_at/fecha_conclusion omitida: %s", exc_fa)

    if data:
        # Modalidad homologada enviada por la tablet (p. ej. escaneos 'FISICO').
        try:
            modalidad_n = _normalizar_modalidad(json.loads(data).get("modalidad"))
            if modalidad_n:
                await db.execute(
                    "UPDATE ordenes_servicio SET modalidad = $1 WHERE id = $2",
                    modalidad_n, actual_id,
                )
        except Exception as e_mod:
            logger.warning("[UPLOAD-PDF] No se pudo aplicar modalidad: %s", e_mod)

    f_cli_vault = clean_non_empty_b64(row.get("firma_cliente_actual"))
    f_tec_vault = clean_non_empty_b64(row.get("firma_tecnico_actual"))
    nom_ing_vault = None
    pto_ing_vault = None
    dt_vault = row.get("datos_tecnicos_json")

    if data:
        try:
            p = json.loads(data)
            dt_in = p.get("datos_tecnicos_json")
            dt_map = {}
            if isinstance(dt_in, dict):
                dt_map = dt_in
            elif isinstance(dt_in, str) and dt_in.strip():
                try:
                    dec_dt = json.loads(dt_in)
                    if isinstance(dec_dt, dict):
                        dt_map = dec_dt
                except Exception:
                    pass

            marca_up = clean_non_empty_str(p.get("marca") or dt_map.get("marca"))
            modelo_up = clean_non_empty_str(p.get("modelo") or dt_map.get("modelo"))
            id_eq_up = clean_non_empty_str(
                p.get("id_indicador") or p.get("id_equipo") or p.get("indicador_id")
                or dt_map.get("id_indicador") or dt_map.get("id_equipo")
            )
            ns_up = clean_non_empty_str(p.get("ns") or p.get("serie") or dt_map.get("ns") or dt_map.get("serie"))
            ubic_up = clean_non_empty_str(p.get("ubicacion") or dt_map.get("ubicacion"))
            cca_up = _limpiar_num_reg(
                p.get("numero_cca") or p.get("cca") or dt_map.get("numero_cca") or dt_map.get("cca")
            ) or None
            dve_up = _limpiar_num_reg(
                p.get("numero_dve") or p.get("folio_dve") or dt_map.get("numero_dve") or dt_map.get("folio_dve")
            ) or None

            firma_tec_p = clean_non_empty_b64(p.get("firma_tecnico") or dt_map.get("firma_tecnico") or dt_map.get("firma_tecnico_b64"))
            if es_recabador_up and row.get("firma_tecnico_actual"):
                firma_tec_p = None
            firma_cli_p = clean_non_empty_b64(p.get("firma_cliente") or p.get("firma_cliente_b64") or dt_map.get("firma_cliente_b64") or dt_map.get("firma_cliente"))
            obs_up = clean_non_empty_str(p.get("observaciones"))
            dic_up = clean_non_empty_str(p.get("dictamen"))
            nom_ing_p = clean_non_empty_str(
                p.get("nombre_ing") or p.get("firma_cliente_nombre") or p.get("nombre_receptor")
            )
            pto_ing_p = clean_non_empty_str(p.get("puesto_ing") or p.get("puesto_receptor"))
            uni_up = clean_non_empty_str(p.get("unidad_medida"))
            recab_por_p = clean_non_empty_str(p.get("firma_recabada_por") or recabada_por_up)

            es_rma_up = actual_folio.upper().startswith(("RMA-", "ENT-RMA-")) or any(
                k in p for k in ("partidas", "refacciones", "items", "observaciones_tecnico", "notas")
            )
            dt_src_up = p.get("datos_tecnicos_json")
            if es_rma_up:
                try:
                    from services.rma_utils import normalizar_datos_rma
                    _rma_u = normalizar_datos_rma(p, existente=dict(row))
                    if _rma_u.get("observaciones"):
                        obs_up = _rma_u["observaciones"]
                    if not nom_ing_p and _rma_u.get("nombre_receptor"):
                        nom_ing_p = _rma_u["nombre_receptor"]
                    if not pto_ing_p and _rma_u.get("puesto_receptor"):
                        pto_ing_p = _rma_u["puesto_receptor"]
                    if _rma_u.get("datos_tecnicos_json"):
                        dt_src_up = _rma_u["datos_tecnicos_json"]
                except Exception:
                    pass

            if firma_cli_p:
                f_cli_vault = firma_cli_p
            if firma_tec_p:
                f_tec_vault = firma_tec_p
            if nom_ing_p:
                nom_ing_vault = nom_ing_p
            if pto_ing_p:
                pto_ing_vault = pto_ing_p

            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    observaciones        = COALESCE(NULLIF(TRIM($1), ''), observaciones),
                    dictamen             = COALESCE(NULLIF(TRIM($2), ''), dictamen),
                    firma_tecnico        = COALESCE(NULLIF(TRIM($3), ''), firma_tecnico),
                    firma_tecnico_b64    = COALESCE(NULLIF(TRIM($3), ''), firma_tecnico_b64),
                    firma_cliente        = COALESCE(NULLIF(TRIM($4), ''), firma_cliente),
                    firma_cliente_b64    = COALESCE(NULLIF(TRIM($4), ''), firma_cliente_b64),
                    nombre_ing           = COALESCE(NULLIF(TRIM($5), ''), nombre_ing),
                    puesto_ing           = COALESCE(NULLIF(TRIM($6), ''), puesto_ing),
                    firma_cliente_nombre = COALESCE(NULLIF(TRIM($5), ''), firma_cliente_nombre),
                    unidad_medida        = COALESCE(NULLIF(TRIM($7), ''), unidad_medida),
                    marca                = COALESCE(NULLIF(TRIM($9), ''), marca),
                    modelo               = COALESCE(NULLIF(TRIM($10), ''), modelo),
                    id_equipo            = COALESCE(NULLIF(TRIM($11), ''), id_equipo),
                    indicador_id         = COALESCE(NULLIF(TRIM($11), ''), indicador_id),
                    ns                   = COALESCE(NULLIF(TRIM($12), ''), ns),
                    ubicacion            = COALESCE(NULLIF(TRIM($13), ''), ubicacion),
                    numero_cca           = COALESCE(NULLIF(TRIM($14), ''), numero_cca),
                    numero_dve           = COALESCE(NULLIF(TRIM($15), ''), numero_dve),
                    pendiente_firma      = FALSE,
                    firma_recabada_por   = COALESCE(NULLIF(TRIM($16), ''), firma_recabada_por)
                WHERE id = $8
                """,
                obs_up, dic_up,
                firma_tec_p, firma_cli_p,
                nom_ing_p, pto_ing_p,
                uni_up, actual_id,
                marca_up, modelo_up, id_eq_up, ns_up, ubic_up, cca_up, dve_up,
                recab_por_p,
            )
            dt_merged_up = merge_datos_json_never_wipe(row.get("datos_tecnicos_json"), dt_src_up)
            if dt_merged_up:
                dt_vault = dt_merged_up
                try:
                    await db.execute(
                        "UPDATE ordenes_servicio SET datos_tecnicos_json = COALESCE(NULLIF(TRIM($1), ''), datos_tecnicos_json) WHERE id = $2",
                        dt_merged_up, actual_id,
                    )
                except Exception as e_dt:
                    logger.warning("[UPLOAD-PDF] No se pudo guardar datos_tecnicos_json: %s", e_dt)
            try:
                _up_cel_raw = p.get("celdas_json") or p.get("celdas") or dt_map.get("celdas") or dt_map.get("celdas_json")
                _up_n_cel = p.get("cantidad_celdas") or dt_map.get("cantidad_celdas")
                if _up_cel_raw is not None or _up_n_cel is not None:
                    _up_cel_str = json.dumps(_up_cel_raw, ensure_ascii=False) if isinstance(_up_cel_raw, list) else (str(_up_cel_raw) if _up_cel_raw is not None else None)
                    _up_n_int = int(_up_n_cel) if _up_n_cel is not None else (len(_up_cel_raw) if isinstance(_up_cel_raw, list) else None)
                    await db.execute(
                        """
                        UPDATE ordenes_servicio SET
                            cantidad_celdas = COALESCE($1, cantidad_celdas),
                            celdas_json     = COALESCE($2, celdas_json)
                        WHERE id = $3
                        """,
                        _up_n_int, _up_cel_str, actual_id,
                    )
            except Exception as e_cel:
                logger.debug("[UPLOAD-PDF] Celdas multi-celda omitido: %s", e_cel)
            _fs_up_p2, _orig_up_p2 = resolver_fecha_servicio_protegida(
                row.get("fecha_servicio") or row.get("fecha"),
                row.get("fecha_servicio_origen"),
                p.get("fecha_servicio") or p.get("fecha"),
                es_firma_o_cierre=True,
                fallback_hoy_si_vacio=True,
            )
            if _fs_up_p2 is not None:
                try:
                    await db.execute(
                        "UPDATE ordenes_servicio SET fecha_servicio = $1, fecha = $1, fecha_servicio_origen = COALESCE(fecha_servicio_origen, $2) WHERE id = $3",
                        _fs_up_p2, _orig_up_p2, actual_id,
                    )
                except Exception as e_f:
                    logger.warning("[UPLOAD-PDF] No se pudo actualizar fecha_servicio: %s", e_f)
            for idx, r in enumerate(p.get("rep_rows", [])):
                pid = r.get("posicion_id") or (idx + 1)
                await db.execute(
                    """
                    INSERT INTO det_repetibilidad (id_os, posicion_id, lectura_inicial, lectura_final)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                        lectura_inicial = EXCLUDED.lectura_inicial,
                        lectura_final   = EXCLUDED.lectura_final
                    """,
                    actual_id, int(pid),
                    float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                    float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
                )
            for idx, r in enumerate(p.get("exc_rows", [])):
                pid = r.get("posicion_id") or (idx + 1)
                await db.execute(
                    """
                    INSERT INTO det_excentricidad (id_os, posicion_id, lectura_inicial, lectura_final)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                        lectura_inicial = EXCLUDED.lectura_inicial,
                        lectura_final   = EXCLUDED.lectura_final
                    """,
                    actual_id, int(pid),
                    float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                    float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
                )
            for idx, r in enumerate(p.get("exac_rows", [])):
                pid = r.get("punto_id") or r.get("posicion_id") or (idx + 1)
                await db.execute(
                    """
                    INSERT INTO det_exactitud (id_os, punto_id, valor_nominal, lectura_inicial, lectura_final)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (id_os, punto_id) DO UPDATE SET
                        valor_nominal   = EXCLUDED.valor_nominal,
                        lectura_inicial = EXCLUDED.lectura_inicial,
                        lectura_final   = EXCLUDED.lectura_final
                    """,
                    actual_id, int(pid),
                    float(r["valor_nominal"]) if r.get("valor_nominal") is not None else None,
                    float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                    float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
                )
        except Exception as e_json:
            logger.warning("[UPLOAD-PDF] Error procesando payload JSON: %s", e_json)

    if correo_cliente and str(correo_cliente).strip():
        try:
            await db.execute(
                "UPDATE ordenes_servicio SET correo_cliente = $1 WHERE id = $2",
                str(correo_cliente).strip(), actual_id,
            )
        except Exception as e_cc:
            logger.warning("[UPLOAD-PDF] No se pudo guardar correo_cliente: %s", e_cc)

    await guardar_respaldo_firma_inmutable(
        db,
        id_os=actual_id,
        folio_os=actual_folio,
        estado="Cerrado",
        firma_cliente_b64=f_cli_vault,
        firma_tecnico_b64=f_tec_vault,
        nombre_cliente_firma=nom_ing_vault,
        puesto_cliente_firma=pto_ing_vault,
        datos_tecnicos_json=dt_vault,
        pdf_b64=pdf_b64,
        origen="upload_pdf",
        creado_por=str(current_user.get("nombre_completo") or current_user.get("username") or "").strip(),
    )

    # Disparar envío de correo vía Gmail SMTP (asíncrono tolerante a fallos)
    try:
        from pesa_api.core.email_service import enviar_email_orden
        asyncio.create_task(enviar_email_orden(None, actual_folio, correo_override=correo_cliente, auto=True))
        logger.info("[UPLOAD-PDF] Envío automático de correo programado para %s", actual_folio)
    except Exception as e_mail:
        logger.warning("[UPLOAD-PDF] Error programando envío de correo: %s", e_mail)

    logger.info("[UPLOAD-PDF] PDF guardado y sincronizado para %s (%d bytes)", actual_folio, len(content))
    return {
        "ok": True,
        "folio_os": actual_folio,
        "id": actual_id,
        "size_bytes": len(content),
        "sync_status": "SINCRONIZADO",
        "firma_guardada": bool(f_cli_vault),
    }


# ── Envío manual / reintento de correo electrónico ──────────────────────────

class EnviarEmailBody(BaseModel):
    correo: Optional[str] = None
    forzar: Optional[bool] = False
    folios: Optional[List[str]] = None
    ordenes_meta: Optional[List[Dict[str, Any]]] = None
    sin_correo_cliente: Optional[bool] = False
    motivo_sin_correo: Optional[str] = None
    motivos_no_utilizadas: Optional[Dict[str, str]] = None
    folios_no_utilizadas: Optional[List[str]] = None

EnviarEmailBody.model_rebuild()


async def _aplicar_ordenes_meta_previo_correo(db, ordenes_meta: Optional[List[Dict[str, Any]]]) -> None:
    """Sincroniza marca, modelo, id_indicador, numero_cca y numero_dve de 1..N órdenes antes de enviar correo."""
    if not ordenes_meta or not isinstance(ordenes_meta, list):
        return
    for item in ordenes_meta:
        if not isinstance(item, dict):
            continue
        fol = str(item.get("folio") or item.get("folio_os") or "").strip()
        if not fol:
            continue
        marca_v = str(item.get("marca") or "").strip() or None
        modelo_v = str(item.get("modelo") or "").strip() or None
        id_v = str(item.get("id_indicador") or item.get("id_equipo") or item.get("indicador_id") or "").strip() or None
        cca_v = _limpiar_num_reg(item.get("numero_cca") or item.get("cca")) or None
        dve_v = _limpiar_num_reg(item.get("numero_dve") or item.get("folio_dve")) or None
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    marca        = COALESCE($1, marca),
                    modelo       = COALESCE($2, modelo),
                    id_equipo    = COALESCE($3, id_equipo),
                    indicador_id = COALESCE($3, indicador_id),
                    numero_cca   = COALESCE($4, numero_cca),
                    numero_dve   = COALESCE($5, numero_dve)
                WHERE folio_os = $6
                """,
                marca_v, modelo_v, id_v, cca_v, dve_v, fol,
            )
        except Exception as e_meta:
            logger.warning("[EMAIL META] No se pudo actualizar meta previa de %s: %s", fol, e_meta)


async def _resolver_correo_usuario_actual(db, current_user: Optional[dict]) -> Optional[str]:
    """Obtiene el correo del usuario autenticado para fallback en Modo Entrenamiento (nunca recepción)."""
    if not isinstance(current_user, dict):
        return None
    for k in ("email", "correo"):
        v = str(current_user.get(k) or "").strip()
        if "@" in v and v.lower() != "recepcion@basculaspesa.com.mx":
            return v
    uid = current_user.get("id_tecnico") or current_user.get("id")
    if uid:
        try:
            r = await db.fetchrow(
                "SELECT COALESCE(email, correo, '') AS em FROM cat_tecnicos WHERE id = $1 LIMIT 1",
                int(uid),
            )
            if r and "@" in str(r["em"] or "") and str(r["em"]).strip().lower() != "recepcion@basculaspesa.com.mx":
                return str(r["em"]).strip()
        except Exception:
            pass
    return None


@router.post(
    "/ordenes/{folio:path}/enviar-email",
    summary="Enviar o reintentar el envío por correo del PDF de la orden",
    tags=["Email", "Órdenes de Servicio"],
)
@router.post("/ordenes/{folio:path}/enviar-correo", include_in_schema=True, tags=["Email"])
async def api_enviar_email_orden(
    folio: str,
    body: Optional[EnviarEmailBody] = Body(default=None),
    db = Depends(get_db),
    current_user: dict = Depends(get_optional_user),
):
    from pesa_api.core.email_service import enviar_email_orden
    folio = normalizar_folio_param(folio)
    if body and body.ordenes_meta:
        await _aplicar_ordenes_meta_previo_correo(db, body.ordenes_meta)
    override = body.correo if body else None
    forzar = body.forzar if body else False
    sin_correo = bool(body.sin_correo_cliente) if body else False
    motivo_sc = body.motivo_sin_correo if body else None
    usuario_em = await _resolver_correo_usuario_actual(db, current_user)
    usuario_nom = (
        (current_user or {}).get("nombre_completo")
        or (current_user or {}).get("nombre")
        or (current_user or {}).get("username")
        or "Técnico"
    )
    resultado = await enviar_email_orden(
        db,
        folio,
        correo_override=override,
        forzar=forzar,
        sin_correo_cliente=sin_correo,
        motivo_sin_correo=motivo_sc,
        usuario_email=usuario_em,
        motivos_no_utilizadas=body.motivos_no_utilizadas if body else None,
        folios_no_utilizadas=body.folios_no_utilizadas if body else None,
        usuario_nombre=str(usuario_nom),
    )
    if not resultado.get("ok"):
        raise HTTPException(
            status_code=int(resultado.get("status_code") or 400),
            detail=resultado.get("motivo") or resultado.get("error") or "Error enviando correo",
        )
    return resultado


@router.post(
    "/lotes/{lote_id}/enviar-email",
    summary="Enviar o reintentar el envío agrupado por correo de todas las órdenes de un lote",
    tags=["Email", "Lotes"],
)
@router.post("/lotes/{lote_id}/enviar-correo", include_in_schema=True, tags=["Email"])
async def api_enviar_email_lote(
    lote_id: str,
    body: Optional[EnviarEmailBody] = Body(default=None),
    db = Depends(get_db),
    current_user: dict = Depends(get_optional_user),
):
    from pesa_api.core.email_service import enviar_email_orden
    if body and body.ordenes_meta:
        await _aplicar_ordenes_meta_previo_correo(db, body.ordenes_meta)
    override = body.correo if body else None
    forzar = body.forzar if body else True
    sin_correo = bool(body.sin_correo_cliente) if body else False
    motivo_sc = body.motivo_sin_correo if body else None
    usuario_em = await _resolver_correo_usuario_actual(db, current_user)
    usuario_nom = (
        (current_user or {}).get("nombre_completo")
        or (current_user or {}).get("nombre")
        or (current_user or {}).get("username")
        or "Técnico"
    )
    folios_in = body.folios if (body and body.folios) else None
    if folios_in:
        folios_in = list(dict.fromkeys([str(f).strip() for f in folios_in if str(f).strip()]))

    # Si vienen folios específicos en el body, usarlos directamente para agrupar el lote
    if folios_in and len(folios_in) > 0:
        resultado = await enviar_email_orden(
            db,
            folios_in[0],
            correo_override=override,
            forzar=forzar,
            folios_lista=folios_in,
            sin_correo_cliente=sin_correo,
            motivo_sin_correo=motivo_sc,
            usuario_email=usuario_em,
            motivos_no_utilizadas=body.motivos_no_utilizadas if body else None,
            folios_no_utilizadas=body.folios_no_utilizadas if body else None,
            usuario_nombre=str(usuario_nom),
        )
        if not resultado.get("ok"):
            raise HTTPException(
                status_code=int(resultado.get("status_code") or 400),
                detail=resultado.get("motivo") or resultado.get("error") or "Error enviando correo del lote",
            )
        return resultado

    row = await db.fetchrow(
        """
        SELECT folio_os FROM ordenes_servicio
        WHERE id_lote = $1
          AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
          AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
        LIMIT 1
        """,
        lote_id,
    )
    if not row:
        # Si todas las órdenes del lote fueron descartadas (0 realizadas), aún permitir aviso interno
        row = await db.fetchrow(
            "SELECT folio_os FROM ordenes_servicio WHERE id_lote = $1 ORDER BY id ASC LIMIT 1",
            lote_id,
        )
    if not row:
        clean = lote_id.replace("ENT-LOTE-", "").replace("LOTE-", "").strip()
        row = await db.fetchrow(
            "SELECT folio_os FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1 LIMIT 1",
            clean,
        )
    if not row:
        raise HTTPException(status_code=404, detail=f"Lote '{lote_id}' no encontrado")

    resultado = await enviar_email_orden(
        db,
        row["folio_os"],
        correo_override=override,
        forzar=forzar,
        sin_correo_cliente=sin_correo,
        motivo_sin_correo=motivo_sc,
        usuario_email=usuario_em,
        motivos_no_utilizadas=body.motivos_no_utilizadas if body else None,
        folios_no_utilizadas=body.folios_no_utilizadas if body else None,
        usuario_nombre=str(usuario_nom),
    )
    if not resultado.get("ok"):
        raise HTTPException(
            status_code=int(resultado.get("status_code") or 400),
            detail=resultado.get("motivo") or resultado.get("error") or "Error enviando correo del lote",
        )
    return resultado


class EnviarCorreoUniversalBody(BaseModel):
    folio: Optional[str] = None
    lote_id: Optional[str] = None
    correo: Optional[str] = None
    forzar: Optional[bool] = True
    folios: Optional[List[str]] = None
    ordenes_meta: Optional[List[Dict[str, Any]]] = None
    sin_correo_cliente: Optional[bool] = False
    motivo_sin_correo: Optional[str] = None
    motivos_no_utilizadas: Optional[Dict[str, str]] = None
    folios_no_utilizadas: Optional[List[str]] = None

EnviarCorreoUniversalBody.model_rebuild()


@router.post(
    "/correos/enviar",
    summary="Endpoint universal de envío de correo (orden individual o lote)",
    tags=["Email"],
)
async def api_enviar_correo_universal(
    body: EnviarCorreoUniversalBody = Body(...),
    db = Depends(get_db),
    current_user: dict = Depends(get_optional_user),
):
    from pesa_api.core.email_service import enviar_email_orden
    if body.ordenes_meta:
        await _aplicar_ordenes_meta_previo_correo(db, body.ordenes_meta)
    forzar = True if body.forzar is None else body.forzar
    folio_ref = (body.folio or "").strip()
    folios_in = body.folios if (body.folios and len(body.folios) > 0) else None
    if folios_in:
        folios_in = list(dict.fromkeys([str(f).strip() for f in folios_in if str(f).strip()]))

    if folios_in and len(folios_in) > 0 and not folio_ref:
        folio_ref = folios_in[0].strip()

    if body.lote_id and str(body.lote_id).strip() and not folio_ref:
        lid = str(body.lote_id).strip()
        row = await db.fetchrow(
            """
            SELECT folio_os FROM ordenes_servicio
            WHERE id_lote = $1
              AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
              AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
            LIMIT 1
            """,
            lid,
        )
        if not row:
            row = await db.fetchrow(
                "SELECT folio_os FROM ordenes_servicio WHERE id_lote = $1 ORDER BY id ASC LIMIT 1",
                lid,
            )
        if not row:
            clean = lid.replace("ENT-LOTE-", "").replace("LOTE-", "").strip()
            row = await db.fetchrow(
                "SELECT folio_os FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1 LIMIT 1",
                clean,
            )
        if row:
            folio_ref = row["folio_os"]

    if not folio_ref:
        raise HTTPException(status_code=422, detail="Debe indicar 'folio', 'lote_id' o 'folios'")

    usuario_em = await _resolver_correo_usuario_actual(db, current_user)
    usuario_nom = (
        (current_user or {}).get("nombre_completo")
        or (current_user or {}).get("nombre")
        or (current_user or {}).get("username")
        or "Técnico"
    )
    resultado = await enviar_email_orden(
        db,
        folio_ref,
        correo_override=body.correo,
        forzar=forzar,
        folios_lista=folios_in,
        sin_correo_cliente=bool(body.sin_correo_cliente),
        motivo_sin_correo=body.motivo_sin_correo,
        usuario_email=usuario_em,
        motivos_no_utilizadas=body.motivos_no_utilizadas,
        folios_no_utilizadas=body.folios_no_utilizadas,
        usuario_nombre=str(usuario_nom),
    )
    if not resultado.get("ok"):
        raise HTTPException(
            status_code=int(resultado.get("status_code") or 400),
            detail=resultado.get("motivo") or resultado.get("error") or "Error enviando correo",
        )
    return resultado


# ── Cancelar / Descartar orden sobrante y Reactivar orden (Poka-Yoke Lotes) ────

class CancelarOrdenBody(BaseModel):
    motivo_no_utilizada: Optional[str] = None
    motivo: Optional[str] = None
    usuario: Optional[str] = None
    enviar_aviso_interno: Optional[bool] = True


class DescartarSobrantesLoteBody(BaseModel):
    motivos: Dict[str, str] = {}
    usuario: Optional[str] = None
    enviar_aviso_interno: Optional[bool] = True


class ReactivarOrdenBody(BaseModel):
    usuario: Optional[str] = None


async def ejecutar_cancelar_orden(
    folio: str,
    body: Optional[CancelarOrdenBody],
    db,
    current_user: dict,
) -> dict[str, Any]:
    from datetime import datetime
    from pesa_api.core.email_service import (
        _ensure_email_columns,
        _obtener_tz_mexico,
        enviar_aviso_interno_no_utilizadas,
        validar_motivo_no_utilizada,
    )
    await _ensure_email_columns(db)

    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        """
        SELECT id, folio_os, id_lote, id_tecnico,
               COALESCE(estatus, '') AS estatus,
               COALESCE(estado, '') AS estado,
               COALESCE(es_entrenamiento, FALSE) AS es_entrenamiento,
               COALESCE(NULLIF(TRIM(motivo_no_utilizada), ''), NULLIF(TRIM(motivo_cancelacion), ''), '') AS motivo_previo
        FROM ordenes_servicio
        WHERE folio_os = $1 OR id::text = $1
        LIMIT 1
        """,
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Orden '{clean_folio}' no encontrada")

    verificar_acceso_os(current_user, row["id_tecnico"])

    motivo_raw = (
        (body.motivo_no_utilizada if body and body.motivo_no_utilizada is not None else None)
        or (body.motivo if body and body.motivo is not None else "")
    )
    try:
        motivo_txt = validar_motivo_no_utilizada(row["folio_os"], motivo_raw)
    except ValueError as exc_m:
        raise HTTPException(status_code=400, detail=str(exc_m))

    usuario_txt = (
        (body.usuario if body and body.usuario else None)
        or current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Técnico"
    )
    usuario_txt = str(usuario_txt).strip()

    now_mx = datetime.now(_obtener_tz_mexico())
    now_mx_naive = now_mx.replace(tzinfo=None)
    fecha_mx_fmt = now_mx.strftime("%d/%m/%Y %H:%M")

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET estatus                     = 'CANCELADA',
            estado                      = 'CANCELADA',
            motivo_no_utilizada         = $1,
            motivo_no_utilizada_por     = $2,
            motivo_no_utilizada_fecha   = $3,
            motivo_cancelacion          = $1,
            cancelada_por               = $2,
            fecha_cancelacion           = $3,
            aviso_no_utilizada_enviado  = FALSE,
            sync_version                = COALESCE(sync_version, 0) + 1,
            updated_at                  = NOW()
        WHERE id = $4
        """,
        motivo_txt,
        usuario_txt,
        now_mx_naive,
        row["id"],
    )

    # Si el técnico descartó TODAS las órdenes del lote (0 realizadas/activas restantes),
    # disparar Correo 2 interno a Recepción (nunca al cliente; nunca a recepción si entrenamiento).
    aviso_interno_res = None
    enviar_aviso_flag = True if (body is None or body.enviar_aviso_interno is None) else bool(body.enviar_aviso_interno)
    id_lote_row = str(row["id_lote"] or "").strip()
    if enviar_aviso_flag and id_lote_row:
        try:
            activas_rest = await db.fetchval(
                """
                SELECT COUNT(*)
                FROM ordenes_servicio
                WHERE id_lote = $1
                  AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
                  AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
                """,
                id_lote_row,
            )
            if int(activas_rest or 0) == 0:
                usuario_em = await _resolver_correo_usuario_actual(db, current_user)
                aviso_interno_res = await enviar_aviso_interno_no_utilizadas(
                    db,
                    id_lote=id_lote_row,
                    folios_ref=[str(row["folio_os"])],
                    realizadas_count=0,
                    es_entrenamiento=bool(row["es_entrenamiento"]),
                    usuario_email=usuario_em,
                )
        except Exception as exc_av:
            logger.warning("[CANCELAR ORDEN] No se pudo enviar aviso interno lote vacío %s: %s", id_lote_row, exc_av)

    logger.info(
        "[CANCELAR ORDEN] Folio %s marcado como CANCELADA por %s (%s) — consecutivo preservado",
        row["folio_os"], usuario_txt, motivo_txt,
    )
    return {
        "ok": True,
        "folio_os": row["folio_os"],
        "id": row["id"],
        "estatus": "CANCELADA",
        "estado": "CANCELADA",
        "motivo_no_utilizada": motivo_txt,
        "motivo_no_utilizada_por": usuario_txt,
        "motivo_no_utilizada_fecha": fecha_mx_fmt,
        "motivo_cancelacion": motivo_txt,
        "cancelada_por": usuario_txt,
        "fecha_cancelacion": fecha_mx_fmt,
        "aviso_interno_enviado": bool((aviso_interno_res or {}).get("enviado")),
    }


async def ejecutar_descartar_sobrantes_lote(
    lote_id: str,
    body: Optional[DescartarSobrantesLoteBody],
    db,
    current_user: dict,
) -> dict[str, Any]:
    from datetime import datetime
    from pesa_api.core.email_service import (
        _ensure_email_columns,
        _obtener_tz_mexico,
        enviar_aviso_interno_no_utilizadas,
        validar_motivo_no_utilizada,
    )
    await _ensure_email_columns(db)

    clean_lote = (lote_id or "").strip()
    if not body or not body.motivos:
        raise HTTPException(
            status_code=400,
            detail="Debes indicar el motivo de cada formato no realizado (mínimo 5 caracteres).",
        )

    usuario_txt = (
        (body.usuario if body.usuario else None)
        or current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Técnico"
    )
    usuario_txt = str(usuario_txt).strip()

    validados: Dict[str, str] = {}
    for fol_raw, mot_raw in body.motivos.items():
        fol_c = str(fol_raw or "").strip()
        if not fol_c:
            continue
        try:
            validados[fol_c] = validar_motivo_no_utilizada(fol_c, mot_raw)
        except ValueError as exc_m:
            raise HTTPException(status_code=400, detail=str(exc_m))

    if not validados:
        raise HTTPException(
            status_code=400,
            detail="Debes indicar al menos un folio no realizado con su motivo (mínimo 5 caracteres).",
        )

    now_mx = datetime.now(_obtener_tz_mexico())
    now_mx_naive = now_mx.replace(tzinfo=None)
    folios_act = []
    es_ent_lote = clean_lote.upper().startswith("ENT-")
    for fol_c, mot_ok in validados.items():
        row = await db.fetchrow(
            "SELECT id, folio_os, id_tecnico, COALESCE(es_entrenamiento, FALSE) AS es_entrenamiento FROM ordenes_servicio WHERE folio_os = $1 LIMIT 1",
            fol_c,
        )
        if not row:
            raise HTTPException(status_code=404, detail=f"Orden '{fol_c}' no encontrada")
        verificar_acceso_os(current_user, row["id_tecnico"])
        if bool(row["es_entrenamiento"]) or fol_c.upper().startswith("ENT-"):
            es_ent_lote = True
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET estatus                     = 'CANCELADA',
                estado                      = 'CANCELADA',
                motivo_no_utilizada         = $1,
                motivo_no_utilizada_por     = $2,
                motivo_no_utilizada_fecha   = $3,
                motivo_cancelacion          = $1,
                cancelada_por               = $2,
                fecha_cancelacion           = $3,
                aviso_no_utilizada_enviado  = FALSE,
                sync_version                = COALESCE(sync_version, 0) + 1,
                updated_at                  = NOW()
            WHERE id = $4
            """,
            mot_ok,
            usuario_txt,
            now_mx_naive,
            row["id"],
        )
        folios_act.append(fol_c)

    aviso_res = {"enviado": False, "folios_no_utilizados": folios_act}
    if body.enviar_aviso_interno is not False:
        activas_rest = await db.fetchval(
            """
            SELECT COUNT(*)
            FROM ordenes_servicio
            WHERE id_lote = $1
              AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
              AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADA', 'ELIMINADO')
            """,
            clean_lote,
        )
        if int(activas_rest or 0) == 0:
            usuario_em = await _resolver_correo_usuario_actual(db, current_user)
            aviso_res = await enviar_aviso_interno_no_utilizadas(
                db,
                id_lote=clean_lote,
                folios_ref=folios_act,
                realizadas_count=0,
                es_entrenamiento=es_ent_lote,
                usuario_email=usuario_em,
            )

    return {
        "ok": True,
        "id_lote": clean_lote,
        "folios_descartados": folios_act,
        "aviso_interno_enviado": bool(aviso_res.get("enviado")),
        "aviso_interno": aviso_res,
    }


async def ejecutar_reactivar_orden(
    folio: str,
    db,
    current_user: dict,
) -> dict[str, Any]:
    from pesa_api.core.email_service import _ensure_email_columns
    await _ensure_email_columns(db)

    role_raw = str(current_user.get("role") or "").strip().lower()
    username_c = str(current_user.get("username") or "").strip().lower()
    es_admin = (
        tiene_visibilidad_global(current_user)
        or role_raw in {"admin", "administrador", "superadmin", "jefe", "gerente", "logistica"}
        or username_c == "ivancolin1207"
    )
    if not es_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo un usuario Administrador o Logística puede reactivar una orden cancelada.",
        )

    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        "SELECT id, folio_os FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1 LIMIT 1",
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Orden '{clean_folio}' no encontrada")

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET estatus                     = 'Asignada',
            estado                      = 'EN_PROCESO',
            motivo_no_utilizada         = NULL,
            motivo_no_utilizada_por     = NULL,
            motivo_no_utilizada_fecha   = NULL,
            aviso_no_utilizada_enviado  = FALSE,
            motivo_cancelacion          = NULL,
            cancelada_por               = NULL,
            fecha_cancelacion           = NULL,
            sync_version                = COALESCE(sync_version, 0) + 1,
            updated_at                  = NOW()
        WHERE id = $1
        """,
        row["id"],
    )

    logger.info(
        "[REACTIVAR ORDEN] Folio %s reactivado a EN_PROCESO por %s",
        row["folio_os"], current_user.get("username"),
    )
    return {
        "ok": True,
        "folio_os": row["folio_os"],
        "id": row["id"],
        "estatus": "Asignada",
        "estado": "EN_PROCESO",
    }


@router.patch(
    "/ordenes/{folio:path}/cancelar",
    summary="Marcar orden sobrante no utilizada como CANCELADA con motivo obligatorio",
    tags=["Órdenes de Servicio", "Lotes"],
)
@router.post(
    "/ordenes/{folio:path}/cancelar",
    include_in_schema=False,
)
@router.patch(
    "/ordenes/{folio:path}/no-utilizada",
    summary="Marcar orden sobrante como no utilizada con motivo obligatorio",
    tags=["Órdenes de Servicio", "Lotes"],
)
@router.post(
    "/ordenes/{folio:path}/no-utilizada",
    include_in_schema=False,
)
async def cancelar_orden_endpoint(
    folio: str,
    body: Optional[CancelarOrdenBody] = Body(default=None),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_cancelar_orden(normalizar_folio_param(folio), body, db, current_user)


@router.post(
    "/lotes/{lote_id}/descartar-sobrantes",
    summary="Descartar formatos no realizados de un lote con motivo obligatorio por folio",
    tags=["Lotes"],
)
async def descartar_sobrantes_lote_endpoint(
    lote_id: str,
    body: Optional[DescartarSobrantesLoteBody] = Body(default=None),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_descartar_sobrantes_lote(lote_id, body, db, current_user)


@router.patch(
    "/ordenes/{folio:path}/reactivar",
    summary="Reactivar orden CANCELADA devolviéndola a EN_PROCESO (Solo Admin)",
    tags=["Órdenes de Servicio", "Admin"],
)
@router.post(
    "/ordenes/{folio:path}/reactivar",
    include_in_schema=False,
)
async def reactivar_orden_endpoint(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_reactivar_orden(normalizar_folio_param(folio), db, current_user)


def _eliminar_pdfs_folio_disco(folio: str, extra_path: Optional[str] = None) -> int:
    """Elimina archivos PDF cacheados en disco SOLO del folio indicado."""
    borrados = 0
    clean = str(folio or "").strip()
    if not clean:
        return 0
    clean_fs = sanitizar_folio_archivo(clean)
    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    candidatos = {
        os.path.join(upload_dir, f"{clean_fs}.pdf"),
        os.path.join(upload_dir, f"OS-{clean_fs}.pdf"),
        os.path.join(upload_dir, f"{clean_fs}_firmado.pdf"),
    }
    if clean_fs != clean:
        candidatos.update({
            os.path.join(upload_dir, f"{clean}.pdf"),
            os.path.join(upload_dir, f"OS-{clean}.pdf"),
            os.path.join(upload_dir, f"{clean}_firmado.pdf"),
        })
    if extra_path and str(extra_path).strip():
        p_ext = str(extra_path).strip()
        b_ext = os.path.basename(p_ext).lower()
        if clean.lower() in b_ext or clean_fs.lower() in b_ext:
            candidatos.add(p_ext)
    for fp in candidatos:
        try:
            if os.path.isfile(fp):
                os.remove(fp)
                borrados += 1
        except Exception as exc_rm:
            logger.warning("[REHACER/RESET] No se pudo eliminar caché PDF %s: %s", fp, exc_rm)
    return borrados


@router.post(
    "/ordenes/{folio:path}/rehacer",
    summary="Reabrir una orden cerrada/enviada para corregir pruebas, limpiar firma previa del cliente e invalidar PDF anterior",
    tags=["Catálogos", "Órdenes de Servicio"],
)
@router.patch(
    "/ordenes/{folio:path}/rehacer",
    summary="Alias PATCH para rehacer una orden cerrada/enviada",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def rehacer_orden(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Desbloquea una orden (aunque esté CERRADO, FIRMADA o ENVIADA) conservando sus
    lecturas técnicas y datos del equipo para que el técnico corrija solo lo necesario:
      - estatus = 'EN_PROCESO', estado = 'EN_PROCESO'
      - Limpia firma_cliente / firma_cliente_b64 (exige nueva conformidad y firma)
      - Invalida PDF previo en BD y disco (pdf_b64 = NULL, pdf_base64 = NULL, pdf_generado = FALSE, has_pdf = FALSE)
      - Incrementa pdf_version y updated_at para romper cualquier caché HTTP
      - Marca correo_enviado = FALSE / email_enviado = FALSE sin borrar historial previo
    """
    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        "SELECT id, folio_os, estado, id_tecnico, pdf_path FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1",
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"])

    actual_folio = row["folio_os"]
    actual_id = row["id"]

    try:
        new_ver = await db.fetchval(
            """
            UPDATE ordenes_servicio
            SET estado               = 'EN_PROCESO',
                estatus              = 'EN_PROCESO',
                firma_cliente        = NULL,
                firma_cliente_b64    = NULL,
                pdf_b64              = NULL,
                pdf_base64           = NULL,
                pdf_url              = NULL,
                pdf_path             = NULL,
                pdf_generado         = FALSE,
                has_pdf              = FALSE,
                pdf_descargado       = FALSE,
                correo_enviado       = FALSE,
                email_enviado        = FALSE,
                enviado_cliente_at   = NULL,
                enviado_cliente_canal = NULL,
                fecha_cierre         = NULL,
                firmado_at           = NULL,
                fecha_conclusion     = NULL,
                sync_check_status    = 'BORRADOR_LOCAL',
                sync_status          = 'PENDIENTE',
                pdf_version          = COALESCE(pdf_version, 1) + 1,
                sync_version         = COALESCE(sync_version, 0) + 1,
                updated_at           = NOW()
            WHERE id = $1
            RETURNING COALESCE(pdf_version, 1)
            """,
            actual_id,
        )
    except Exception:
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado               = 'EN_PROCESO',
                estatus              = 'EN_PROCESO',
                firma_cliente        = NULL,
                firma_cliente_b64    = NULL,
                pdf_b64              = NULL,
                pdf_url              = NULL,
                pdf_path             = NULL,
                pdf_generado         = FALSE,
                pdf_descargado       = FALSE,
                correo_enviado       = FALSE,
                fecha_cierre         = NULL,
                firmado_at           = NULL,
                sync_check_status    = 'BORRADOR_LOCAL',
                sync_status          = 'PENDIENTE',
                sync_version         = COALESCE(sync_version, 0) + 1,
                updated_at           = NOW()
            WHERE id = $1
            """,
            actual_id,
        )
        new_ver = 2

    borrados = _eliminar_pdfs_folio_disco(actual_folio, extra_path=row.get("pdf_path"))
    logger.info(
        "[REHACER] Orden %s (ID %s) reabierta a EN_PROCESO | pdf_version=%s | archivos_cache_eliminados=%d",
        actual_folio, actual_id, new_ver, borrados,
    )
    return {
        "ok": True,
        "folio_os": actual_folio,
        "id": actual_id,
        "estado": "EN_PROCESO",
        "estatus": "EN_PROCESO",
        "firma_cliente": None,
        "pdf_generado": False,
        "has_pdf": False,
        "correo_enviado": False,
        "pdf_version": int(new_ver or 2),
        "detail": "Orden desbloqueada para corrección. Firma previa del cliente y PDF anterior invalidados.",
    }


# ── Reset / Eliminar toma metrológica desde cero ──────────────────────────────

@router.delete(
    "/ordenes/{folio:path}/toma",
    summary="Eliminar lecturas metrológicas, dictamen y firmas para reiniciar orden",
    tags=["Catálogos", "Órdenes de Servicio"],
)
@router.post(
    "/ordenes/{folio:path}/reset-toma",
    summary="Alias POST para reiniciar orden metrológica desde cero",
    tags=["Catálogos", "Órdenes de Servicio"],
)
async def reset_toma_orden(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        "SELECT id, folio_os, estado, id_tecnico, pdf_path FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1",
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"])

    actual_folio = row["folio_os"]
    actual_id = row["id"]

    # 1. Purgar tablas de detalle de lecturas
    await db.execute("DELETE FROM det_repetibilidad WHERE id_os = $1", actual_id)
    await db.execute("DELETE FROM det_excentricidad WHERE id_os = $1", actual_id)
    await db.execute("DELETE FROM det_exactitud WHERE id_os = $1", actual_id)

    # 2. Resetear ordenes_servicio a estado inicial 'EN_PROCESO' invalidando pdf_b64 y pdf_base64
    try:
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado               = 'EN_PROCESO',
                estatus              = 'EN_PROCESO',
                dictamen             = NULL,
                observaciones        = NULL,
                valor_repetibilidad  = NULL,
                valor_excentricidad  = NULL,
                firma_tecnico        = NULL,
                firma_tecnico_b64    = NULL,
                firma_cliente        = NULL,
                firma_cliente_b64    = NULL,
                nombre_ing           = NULL,
                puesto_ing           = NULL,
                firma_cliente_nombre = NULL,
                pdf_b64              = NULL,
                pdf_base64           = NULL,
                pdf_url              = NULL,
                pdf_path             = NULL,
                pdf_generado         = FALSE,
                has_pdf              = FALSE,
                pdf_descargado       = FALSE,
                correo_enviado       = FALSE,
                email_enviado        = FALSE,
                enviado_cliente_at   = NULL,
                enviado_cliente_canal = NULL,
                sync_check_status    = 'BORRADOR_LOCAL',
                fecha_cierre         = NULL,
                firmado_at           = NULL,
                fecha_conclusion     = NULL,
                sync_status          = 'PENDIENTE',
                pdf_version          = COALESCE(pdf_version, 1) + 1,
                sync_version         = COALESCE(sync_version, 0) + 1,
                updated_at           = NOW()
            WHERE id = $1
            """,
            actual_id,
        )
    except Exception:
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado               = 'PROCESO',
                estatus              = 'Proceso',
                dictamen             = NULL,
                observaciones        = NULL,
                valor_repetibilidad  = NULL,
                valor_excentricidad  = NULL,
                firma_tecnico        = NULL,
                firma_tecnico_b64    = NULL,
                firma_cliente        = NULL,
                firma_cliente_b64    = NULL,
                nombre_ing           = NULL,
                puesto_ing           = NULL,
                firma_cliente_nombre = NULL,
                pdf_b64              = NULL,
                pdf_url              = NULL,
                pdf_path             = NULL,
                pdf_generado         = FALSE,
                pdf_descargado       = FALSE,
                correo_enviado       = FALSE,
                sync_check_status    = 'BORRADOR_LOCAL',
                fecha_cierre         = NULL,
                firmado_at           = NULL,
                fecha_conclusion     = NULL,
                sync_status          = 'PENDIENTE',
                sync_version         = COALESCE(sync_version, 0) + 1,
                updated_at           = NOW()
            WHERE id = $1
            """,
            actual_id,
        )

    # 3. Eliminar archivos PDF cacheados en disco solo para este folio
    _eliminar_pdfs_folio_disco(actual_folio, extra_path=row.get("pdf_path"))

    logger.info("[RESET TOMA] Orden %s (ID %s) reiniciada desde cero exitosamente", actual_folio, actual_id)
    return {
        "ok": True,
        "folio_os": actual_folio,
        "id": actual_id,
        "estado": "EN_PROCESO",
        "estatus": "EN_PROCESO",
        "detail": "Lecturas, dictamen y firmas eliminadas. Orden reseteada a estado inicial.",
    }


# ── Catálogo Marcas y Modelos Dinámico ─────────────────────────────────────────

class MarcaModeloItem(BaseModel):
    marca:  str
    modelo: str

class MarcaModeloOut(BaseModel):
    id:     int
    marca:  str
    modelo: str

@router.get(
    "/marcas-modelos",
    response_model=list[MarcaModeloOut],
    summary="Listar marcas y modelos consolidados",
    tags=["Catálogos"],
)
async def listar_marcas_modelos(
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """Retorna todas las marcas y modelos consolidados en Render."""
    rows = await db.fetch(
        """
        SELECT id, marca, modelo
        FROM catalogo_marcas_modelos
        ORDER BY marca ASC, modelo ASC
        """
    )
    return [dict(r) for r in rows]


@router.post(
    "/marcas-modelos",
    summary="Registrar nuevas marcas y modelos",
    tags=["Catálogos"],
)
async def registrar_marcas_modelos(
    items: Union[list[MarcaModeloItem], MarcaModeloItem],
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    """
    Registra nuevas combinaciones de marca y modelo.
    Usa ON CONFLICT (marca, modelo) DO NOTHING para idempotencia.
    """
    if isinstance(items, MarcaModeloItem):
        item_list = [items]
    else:
        item_list = items

    inserted = 0
    for it in item_list:
        m = it.marca.strip()
        mod = it.modelo.strip()
        if not m or not mod:
            continue
        try:
            res = await db.execute(
                """
                INSERT INTO catalogo_marcas_modelos (marca, modelo)
                VALUES ($1, $2)
                ON CONFLICT (marca, modelo) DO NOTHING
                """,
                m, mod,
            )
            if res and "INSERT 0 1" in res:
                inserted += 1
        except Exception as e:
            logger.warning("[MARCAS-MODELOS] Error insertando (%s, %s): %s", m, mod, e)

    return {"ok": True, "recibidos": len(item_list), "insertados": inserted}


# ── CRUD Administrativo de Clientes, Sucursales y Asignación de OS ────────────

class ClienteWriteBody(BaseModel):
    razon_social: Optional[str] = None
    nombre:       Optional[str] = None
    rfc:          Optional[str] = None
    telefono:     Optional[str] = None
    correo:       Optional[str] = None
    email:        Optional[str] = None
    direccion:    Optional[str] = None
    activo:       Optional[bool] = True


class SucursalWriteBody(BaseModel):
    nombre_sucursal:   Optional[str] = None
    nombre:            Optional[str] = None
    direccion:         Optional[str] = None
    contacto_nombre:   Optional[str] = None
    contacto_telefono: Optional[str] = None
    contacto_correo:   Optional[str] = None
    activo:            Optional[bool] = True


class AsignarOrdenBody(BaseModel):
    id_tecnico: int
    modalidad:  Optional[str] = None
    estatus:    Optional[str] = None


@router.get(
    "/sucursales",
    summary="Listar todas las sucursales/direcciones activas",
    tags=["Catálogos"],
)
async def listar_todas_sucursales(
    cliente_id: Optional[int] = None,
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    clientes_list, flat_sucs = await obtener_clientes_con_sucursales_reales(db, activo=True)
    if cliente_id is not None:
        for c in clientes_list:
            if int(c["id"]) == int(cliente_id):
                return c["sucursales"]
        return [s for s in flat_sucs if s.get("cliente_id") == int(cliente_id)]
    return flat_sucs


@router.get(
    "/clientes/{cliente_id}/sucursales",
    summary="Listar sucursales de un cliente",
    tags=["Catálogos"],
)
async def listar_sucursales_cliente(
    cliente_id: int,
    db=Depends(get_db),
    _=Depends(get_current_user),
):
    clientes_list, flat_sucs = await obtener_clientes_con_sucursales_reales(db, activo=True)
    for c in clientes_list:
        if int(c["id"]) == int(cliente_id):
            return c["sucursales"]
    return [s for s in flat_sucs if s.get("cliente_id") == int(cliente_id)]


@router.post(
    "/clientes",
    summary="Crear nuevo cliente (Admin)",
    tags=["Catálogos", "Admin"],
    status_code=status.HTTP_201_CREATED,
)
async def crear_cliente(
    body: ClienteWriteBody,
    db=Depends(get_db),
    _=Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    razon = (body.razon_social or body.nombre or "").strip()
    if not razon:
        raise HTTPException(status_code=400, detail="razon_social es obligatoria")
    rfc_val = (body.rfc or "").strip() or None
    tel_val = (body.telefono or "").strip() or None
    dir_val = (body.direccion or "").strip() or None
    correo_val = (body.correo or body.email or "").strip() or None

    existing = await db.fetchrow(
        "SELECT id, razon_social, COALESCE(rfc,'') AS rfc, COALESCE(telefono,'') AS telefono, COALESCE(direccion,'') AS direccion, COALESCE(activo, TRUE) AS activo "
        "FROM cat_clientes WHERE LOWER(TRIM(razon_social)) = LOWER(TRIM($1)) LIMIT 1",
        razon,
    )
    if existing:
        row = dict(existing)
        row["nombre"] = row["razon_social"]
        return row

    try:
        row = await db.fetchrow(
            """
            INSERT INTO cat_clientes (razon_social, rfc, telefono, correo, direccion, activo)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id, razon_social, COALESCE(rfc,'') AS rfc, COALESCE(telefono,'') AS telefono,
                      COALESCE(correo,'') AS correo, COALESCE(direccion,'') AS direccion, COALESCE(activo, TRUE) AS activo
            """,
            razon, rfc_val, tel_val, correo_val, dir_val,
            True if body.activo is None else bool(body.activo),
        )
    except Exception:
        row = await db.fetchrow(
            """
            INSERT INTO cat_clientes (razon_social, rfc, telefono, direccion, activo)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id, razon_social, COALESCE(rfc,'') AS rfc, COALESCE(telefono,'') AS telefono,
                      COALESCE(direccion,'') AS direccion, COALESCE(activo, TRUE) AS activo
            """,
            razon, rfc_val, tel_val, dir_val,
            True if body.activo is None else bool(body.activo),
        )
    out = dict(row)
    out["nombre"] = out["razon_social"]
    # Crear sucursal matriz inicial si se envió dirección
    if dir_val:
        try:
            await db.execute(
                """
                INSERT INTO cliente_sucursales (cliente_id, nombre_sucursal, direccion, activo)
                VALUES ($1, 'Matriz / Principal', $2, TRUE)
                ON CONFLICT DO NOTHING
                """,
                out["id"], dir_val,
            )
        except Exception:
            pass
    return out


@router.put(
    "/clientes/{cliente_id}",
    summary="Actualizar cliente existente (Admin)",
    tags=["Catálogos", "Admin"],
)
async def actualizar_cliente(
    cliente_id: int,
    body: ClienteWriteBody,
    db=Depends(get_db),
    _=Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    razon = (body.razon_social or body.nombre or "").strip() or None
    row = await db.fetchrow(
        """
        UPDATE cat_clientes
        SET razon_social = COALESCE($1, razon_social),
            rfc          = COALESCE($2, rfc),
            telefono     = COALESCE($3, telefono),
            direccion    = COALESCE($4, direccion),
            activo       = COALESCE($5, activo)
        WHERE id = $6
        RETURNING id, razon_social, COALESCE(rfc,'') AS rfc, COALESCE(telefono,'') AS telefono,
                  COALESCE(direccion,'') AS direccion, COALESCE(activo, TRUE) AS activo
        """,
        razon,
        (body.rfc or "").strip() or None,
        (body.telefono or "").strip() or None,
        (body.direccion or "").strip() or None,
        body.activo,
        cliente_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    out = dict(row)
    out["nombre"] = out["razon_social"]
    return out


@router.post(
    "/clientes/{cliente_id}/sucursales",
    summary="Crear sucursal/planta para un cliente (Admin)",
    tags=["Catálogos", "Admin"],
    status_code=status.HTTP_201_CREATED,
)
async def crear_sucursal_cliente(
    cliente_id: int,
    body: SucursalWriteBody,
    db=Depends(get_db),
    _=Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    nom = (body.nombre_sucursal or body.nombre or "").strip()
    dir_val = (body.direccion or "").strip()
    if not nom and not dir_val:
        raise HTTPException(status_code=400, detail="nombre_sucursal o direccion requerido")
    if not nom:
        nom = dir_val[:80]
    row = await db.fetchrow(
        """
        INSERT INTO cliente_sucursales (
            cliente_id, nombre_sucursal, direccion, contacto_nombre, contacto_telefono, activo
        ) VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, cliente_id,
                  COALESCE(nombre_sucursal,'') AS nombre_sucursal,
                  COALESCE(direccion,'') AS direccion,
                  COALESCE(contacto_nombre,'') AS contacto_nombre,
                  COALESCE(contacto_telefono,'') AS contacto_telefono,
                  COALESCE(activo, TRUE) AS activo
        """,
        cliente_id,
        nom,
        dir_val or "",
        (body.contacto_nombre or "").strip() or None,
        (body.contacto_telefono or "").strip() or None,
        True if body.activo is None else bool(body.activo),
    )
    return dict(row)


@router.put(
    "/clientes/{cliente_id}/sucursales/{sucursal_id}",
    summary="Actualizar sucursal de un cliente (Admin)",
    tags=["Catálogos", "Admin"],
)
async def actualizar_sucursal_cliente(
    cliente_id: int,
    sucursal_id: int,
    body: SucursalWriteBody,
    db=Depends(get_db),
    _=Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    nom = (body.nombre_sucursal or body.nombre or "").strip() or None
    row = await db.fetchrow(
        """
        UPDATE cliente_sucursales
        SET nombre_sucursal   = COALESCE($1, nombre_sucursal),
            direccion         = COALESCE($2, direccion),
            contacto_nombre   = COALESCE($3, contacto_nombre),
            contacto_telefono = COALESCE($4, contacto_telefono),
            activo            = COALESCE($5, activo)
        WHERE id = $6 AND cliente_id = $7
        RETURNING id, cliente_id,
                  COALESCE(nombre_sucursal,'') AS nombre_sucursal,
                  COALESCE(direccion,'') AS direccion,
                  COALESCE(contacto_nombre,'') AS contacto_nombre,
                  COALESCE(contacto_telefono,'') AS contacto_telefono,
                  COALESCE(activo, TRUE) AS activo
        """,
        nom,
        (body.direccion or "").strip() or None,
        (body.contacto_nombre or "").strip() or None,
        (body.contacto_telefono or "").strip() or None,
        body.activo,
        sucursal_id,
        cliente_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Sucursal no encontrada")
    return dict(row)


@router.patch(
    "/ordenes/{folio:path}/asignar",
    summary="Reasignar orden de servicio a técnico y/o modalidad (Admin)",
    tags=["Catálogos", "Admin", "Órdenes de Servicio"],
)
@router.post(
    "/ordenes/{folio:path}/asignar",
    summary="Reasignar orden de servicio a técnico y/o modalidad (Admin alias POST)",
    tags=["Catálogos", "Admin", "Órdenes de Servicio"],
)
async def asignar_orden_admin(
    folio: str,
    body: AsignarOrdenBody,
    db=Depends(get_db),
    _=Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    clean_folio = normalizar_folio_param(folio)
    trow = await db.fetchrow(
        "SELECT id, nombre_completo FROM cat_tecnicos WHERE id = $1",
        body.id_tecnico,
    )
    if not trow:
        raise HTTPException(status_code=404, detail=f"Técnico id={body.id_tecnico} no encontrado")

    mod_norm = _normalizar_modalidad(body.modalidad) if body.modalidad else None
    est_norm = (body.estatus or "").strip() or None
    row = await db.fetchrow(
        """
        UPDATE ordenes_servicio
        SET id_tecnico = $1,
            modalidad  = COALESCE($2, modalidad),
            estatus    = COALESCE($3, estatus),
            updated_at = NOW(),
            sync_version = COALESCE(sync_version, 0) + 1
        WHERE folio_os = $4 OR id::text = $4
        RETURNING id, folio_os, id_tecnico, modalidad, estado, estatus
        """,
        body.id_tecnico,
        mod_norm,
        est_norm,
        clean_folio,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"Orden {clean_folio} no encontrada")
    out = dict(row)
    out["tecnico"] = str(trow["nombre_completo"] or "")
    out["ok"] = True
    return out


# ══════════════════════════════════════════════════════════════════════════════
# v4.0.7 — Flujo "Pendiente de Firma" y "Asignar para recabar firma"
# REGLA INQUEBRANTABLE: jamás modificar id_tecnico ni firma_tecnico original.
# ══════════════════════════════════════════════════════════════════════════════

class PendienteFirmaBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    tipo_documento: Optional[str] = None
    modalidad: Optional[str] = None
    firma_tecnico: Optional[str] = None
    firma_tecnico_b64: Optional[str] = None
    observaciones: Optional[str] = None
    observaciones_tecnico: Optional[str] = None
    notas: Optional[str] = None
    partidas: Optional[Any] = None
    refacciones: Optional[Any] = None
    items: Optional[Any] = None
    nombre_receptor: Optional[str] = None
    puesto_receptor: Optional[str] = None
    dictamen: Optional[str] = None
    marca: Optional[str] = None
    indicador_marca: Optional[str] = None
    modelo: Optional[str] = None
    indicador_modelo: Optional[str] = None
    ns: Optional[str] = None
    serie: Optional[str] = None
    indicador_serie: Optional[str] = None
    ubicacion: Optional[str] = None
    id_equipo: Optional[str] = None
    id_indicador: Optional[str] = None
    indicador_id: Optional[str] = None
    alcance_max: Optional[Union[float, int, str]] = None
    capacidad_maxima: Optional[Union[float, int, str]] = None
    cap_maxima: Optional[Union[float, int, str]] = None
    div_minima: Optional[Union[float, int, str]] = None
    division_minima: Optional[Union[float, int, str]] = None
    unidad_medida: Optional[str] = None
    es_multi_intervalo: Optional[bool] = None
    intervalos: Optional[List[dict]] = None
    intervalos_json: Optional[Union[str, List[dict]]] = None
    tipo_instrumento: Optional[str] = None
    celda_a_marca: Optional[str] = None
    celda_a_modelo: Optional[str] = None
    celda_a_capacidad: Optional[str] = None
    celda_a_cantidad: Optional[int] = None
    celdas_mixtas: Optional[bool] = None
    celda_b_marca: Optional[str] = None
    celda_b_modelo: Optional[str] = None
    celda_b_capacidad: Optional[str] = None
    celda_b_cantidad: Optional[int] = None
    celdas_grupos: Optional[List[Dict[str, Any]]] = None
    num_celdas: Optional[int] = None
    tipo_estructura: Optional[str] = None
    numero_cca: Optional[str] = None
    numero_dve: Optional[str] = None
    holograma_anterior: Optional[str] = None
    holograma_actualizado: Optional[str] = None
    aplica_excentricidad: Optional[bool] = None
    motivo_no_excentricidad: Optional[str] = None
    aplica_cargas_sustitucion: Optional[bool] = None
    aplica_enlaces_sustitucion: Optional[bool] = None
    cantidad_enlaces: Optional[int] = None
    valor_repetibilidad: Optional[float] = None
    valor_excentricidad: Optional[float] = None
    correo_cliente: Optional[str] = None
    correo_destino: Optional[str] = None
    fecha: Optional[str] = None
    fecha_servicio: Optional[str] = None
    fecha_servicio_origen: Optional[str] = None
    datos_tecnicos_json: Optional[Any] = None
    repetibilidad: Optional[List[Dict[str, Any]]] = None
    excentricidad: Optional[List[Dict[str, Any]]] = None
    exactitud: Optional[List[Dict[str, Any]]] = None
    rep_rows: Optional[List[Dict[str, Any]]] = None
    exc_rows: Optional[List[Dict[str, Any]]] = None
    exac_rows: Optional[List[Dict[str, Any]]] = None


class AsignarFirmaBody(BaseModel):
    tecnico_recaba_firma_id: int
    tecnico_recaba_firma_nombre: Optional[str] = None
    asignado_por: Optional[str] = None


async def ejecutar_pendiente_firma(
    folio: str,
    body: PendienteFirmaBody,
    db,
    current_user: dict,
) -> dict:
    """
    Guarda datos del equipo, mediciones y la firma del técnico responsable original,
    marcando la OS como PENDIENTE_FIRMA (pendiente_firma = TRUE) en PostgreSQL.
    """
    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        """
        SELECT os.id, os.folio_os, os.id_tecnico, os.estado, os.tecnico_recaba_firma_id,
               os.tipo_documento, os.modalidad, os.observaciones, os.marca, os.modelo, os.ns, os.id_equipo, os.ubicacion,
               os.alcance_max, os.capacidad_maxima, os.div_minima, os.division_minima,
               os.celda_a_marca, os.celda_a_modelo, os.celda_a_capacidad,
               os.fecha, os.fecha_servicio, os.fecha_servicio_origen,
               os.datos_tecnicos_json, COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
               COALESCE(tc.nombre_completo, '') AS tecnico_nombre,
               tc.firma_digital AS perfil_firma_tecnico,
               NULLIF(TRIM(COALESCE(os.firma_tecnico, os.firma_tecnico_b64, '')), '') AS firma_tecnico_actual
        FROM ordenes_servicio os
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        WHERE os.folio_os = $1 OR os.id::text = $1
        """,
        clean_folio,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")

    verificar_acceso_os(current_user, row["id_tecnico"], row.get("tecnico_recaba_firma_id"))
    if str(row.get("estado") or "").upper() in ("CANCELADA", "CANCELADO"):
        raise HTTPException(status_code=400, detail="No se puede marcar como Pendiente de Firma una orden cancelada")

    actual_id = row["id"]
    actual_folio = row["folio_os"]

    from pesa_api.routers.equipos import (
        parse_opt_float_re,
        sincronizar_equipo_por_folio_async,
        validar_y_sincronizar_re_payload,
    )

    body_dict = body.model_dump(exclude_unset=True)
    await validar_y_sincronizar_re_payload(
        folio=actual_folio,
        tipo_documento=row.get("tipo_documento"),
        payload=body_dict,
        existing_row=dict(row),
        modalidad=body.modalidad or row.get("modalidad"),
    )

    # Asegurar firma del técnico responsable original (enviada o de su perfil en cat_tecnicos)
    firma_tec = (
        (body.firma_tecnico or body.firma_tecnico_b64 or "").strip()
        or (row.get("firma_tecnico_actual") or "").strip()
        or (row.get("perfil_firma_tecnico") or "").strip()
        or None
    )

    dt_src_pf = body.datos_tecnicos_json
    obs_pf_eff = clean_non_empty_str(body.observaciones or body.observaciones_tecnico or body.notas)
    if actual_folio.upper().startswith(("RMA-", "ENT-RMA-")) or any(
        getattr(body, k, None) is not None for k in ("partidas", "refacciones", "items", "observaciones_tecnico", "notas")
    ):
        try:
            from services.rma_utils import normalizar_datos_rma
            _rma_pf = normalizar_datos_rma(body_dict, existente=dict(row))
            if _rma_pf.get("observaciones"):
                obs_pf_eff = _rma_pf["observaciones"]
            if _rma_pf.get("datos_tecnicos_json"):
                dt_src_pf = _rma_pf["datos_tecnicos_json"]
        except Exception:
            pass
    _fs_pf_dt, _orig_pf = resolver_fecha_servicio_protegida(
        row.get("fecha_servicio") or row.get("fecha"),
        row.get("fecha_servicio_origen"),
        body.fecha_servicio or body.fecha,
        es_firma_o_cierre=False,
        origen_entrante=body.fecha_servicio_origen,
        fallback_hoy_si_vacio=True,
    )
    if _fs_pf_dt is not None:
        _pf_dt_patch = dict(dt_src_pf) if isinstance(dt_src_pf, dict) else {}
        if isinstance(dt_src_pf, str) and dt_src_pf.strip().startswith("{"):
            try:
                _pf_dt_patch = json.loads(dt_src_pf)
            except Exception:
                _pf_dt_patch = {}
        if isinstance(_pf_dt_patch, dict):
            _pf_dt_patch["fecha_servicio"] = _fs_pf_dt.isoformat()
            _pf_dt_patch["fecha"] = _fs_pf_dt.isoformat()
            if _orig_pf:
                _pf_dt_patch["fecha_servicio_origen"] = _orig_pf
            dt_src_pf = _pf_dt_patch
    dt_str: Optional[str] = merge_datos_json_never_wipe(row.get("datos_tecnicos_json"), dt_src_pf)
    _pf_dt = body.datos_tecnicos_json if isinstance(body.datos_tecnicos_json, dict) else {}
    _pf_cel_raw = _pf_dt.get("celdas") or _pf_dt.get("celdas_json")
    _pf_cel_str = json.dumps(_pf_cel_raw, ensure_ascii=False) if isinstance(_pf_cel_raw, list) else (str(_pf_cel_raw) if _pf_cel_raw else None)
    _pf_n_cel = _pf_dt.get("cantidad_celdas")
    try:
        _pf_n_int = int(_pf_n_cel) if _pf_n_cel is not None else (len(_pf_cel_raw) if isinstance(_pf_cel_raw, list) else None)
    except Exception:
        _pf_n_int = None

    marca_eff = (body.marca or body.indicador_marca or "").strip() or None
    modelo_eff = (body.modelo or body.indicador_modelo or "").strip() or None
    ns_eff = (body.ns or body.serie or body.indicador_serie or "").strip() or None
    id_eq_eff = (body.id_equipo or body.id_indicador or body.indicador_id or "").strip() or None
    cap_eff = parse_opt_float_re(
        body.alcance_max if body.alcance_max is not None else (
            body.capacidad_maxima if body.capacidad_maxima is not None else body.cap_maxima
        )
    )
    div_eff = parse_opt_float_re(body.div_minima if body.div_minima is not None else body.division_minima)
    iv_pf_norm: Optional[dict[str, Any]] = None
    if body.es_multi_intervalo is not None or body.intervalos is not None or body.intervalos_json is not None:
        _mi_pf = bool(body.es_multi_intervalo) if body.es_multi_intervalo is not None else False
        _iv_pf_in = body.intervalos if body.intervalos is not None else body.intervalos_json
        try:
            iv_pf_norm = normalizar_intervalos(
                _mi_pf,
                _iv_pf_in,
                capacidad_max=cap_eff,
                division_min=div_eff,
            )
            if iv_pf_norm.get("es_multi_intervalo"):
                cap_eff = float(iv_pf_norm["capacidad_max"])
                div_eff = float(iv_pf_norm["division_min"])
        except ValueError as e_iv_pf:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e_iv_pf))
    sust_eff = (
        body.aplica_cargas_sustitucion
        if body.aplica_cargas_sustitucion is not None
        else body.aplica_enlaces_sustitucion
    )
    corr_eff = (body.correo_destino or body.correo_cliente or "").strip() or None
    cca_eff = _limpiar_num_reg(body.numero_cca) or None if body.numero_cca is not None else None
    dve_eff = _limpiar_num_reg(body.numero_dve) or None if body.numero_dve is not None else None

    await db.execute(
        """
        UPDATE ordenes_servicio SET
            estado                     = 'PENDIENTE_FIRMA',
            estatus                    = 'Pendiente de Firma',
            pendiente_firma            = TRUE,
            firma_tecnico              = COALESCE($1, firma_tecnico),
            firma_tecnico_b64          = COALESCE($1, firma_tecnico_b64),
            observaciones              = COALESCE(NULLIF(TRIM($2), ''), observaciones),
            dictamen                   = COALESCE(NULLIF(TRIM($3), ''), dictamen),
            marca                      = COALESCE($4, marca),
            modelo                     = COALESCE($5, modelo),
            ns                         = COALESCE($6, ns),
            ubicacion                  = COALESCE($7, ubicacion),
            id_equipo                  = COALESCE($8, id_equipo),
            alcance_max                = COALESCE($9, alcance_max),
            capacidad_maxima           = COALESCE($9, capacidad_maxima),
            div_minima                 = COALESCE($10, div_minima),
            division_minima            = COALESCE($10, division_minima),
            unidad_medida              = COALESCE($11, unidad_medida),
            tipo_instrumento           = COALESCE($12, tipo_instrumento),
            numero_cca                 = COALESCE($13, numero_cca),
            numero_dve                 = COALESCE($14, numero_dve),
            holograma_anterior         = COALESCE($15, holograma_anterior),
            holograma_actualizado      = COALESCE($16, holograma_actualizado),
            aplica_excentricidad       = COALESCE($17, aplica_excentricidad),
            motivo_no_excentricidad    = COALESCE($18, motivo_no_excentricidad),
            usa_sustitucion            = COALESCE($19, usa_sustitucion),
            aplica_cargas_sustitucion  = COALESCE($19, aplica_cargas_sustitucion),
            aplica_enlaces_sustitucion = COALESCE($19, aplica_enlaces_sustitucion),
            cantidad_enlaces           = COALESCE($20, cantidad_enlaces),
            valor_repetibilidad        = COALESCE($21, valor_repetibilidad),
            valor_excentricidad        = COALESCE($22, valor_excentricidad),
            correo_cliente             = COALESCE($23, correo_cliente),
            correo_destino             = COALESCE($23, correo_destino),
            datos_tecnicos_json        = COALESCE(NULLIF(TRIM($24), ''), datos_tecnicos_json),
            fecha_servicio             = COALESCE($26, fecha_servicio),
            fecha                      = COALESCE(fecha_servicio, $26, fecha),
            fecha_servicio_origen      = COALESCE($27, fecha_servicio_origen),
            sync_status                = 'SINCRONIZADO',
            sync_check_status          = 'RECIBIDA_TABLET',
            sync_version               = COALESCE(sync_version, 0) + 1,
            sync_at                    = NOW(),
            updated_at                 = NOW()
        WHERE id = $25
        """,
        firma_tec,
        obs_pf_eff,
        body.dictamen,
        marca_eff,
        modelo_eff,
        ns_eff,
        body.ubicacion,
        id_eq_eff,
        cap_eff,
        div_eff,
        body.unidad_medida,
        body.tipo_instrumento,
        cca_eff,
        dve_eff,
        body.holograma_anterior,
        body.holograma_actualizado,
        body.aplica_excentricidad,
        body.motivo_no_excentricidad,
        sust_eff,
        body.cantidad_enlaces,
        body.valor_repetibilidad,
        body.valor_excentricidad,
        corr_eff,
        dt_str,
        actual_id,
        _fs_pf_dt,
        _orig_pf,
    )
    if _pf_n_int is not None or _pf_cel_str is not None:
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    cantidad_celdas = COALESCE($1, cantidad_celdas),
                    celdas_json     = COALESCE($2, celdas_json)
                WHERE id = $3
                """,
                _pf_n_int, _pf_cel_str, actual_id,
            )
        except Exception:
            pass
    if iv_pf_norm is not None:
        try:
            _mi_pfb = bool(iv_pf_norm.get("es_multi_intervalo"))
            _ivj_pf = json.dumps(iv_pf_norm.get("intervalos") or [], ensure_ascii=False) if _mi_pfb else "[]"
            await db.execute(
                "UPDATE ordenes_servicio SET es_multi_intervalo = $1, intervalos_json = $2 WHERE id = $3",
                _mi_pfb, _ivj_pf, actual_id,
            )
        except Exception:
            pass

    # Persistir filas de pruebas metrológicas si fueron enviadas
    for idx, r in enumerate(body.repetibilidad or body.rep_rows or []):
        pid = r.get("posicion_id") or (idx + 1)
        await db.execute(
            """
            INSERT INTO det_repetibilidad (id_os, posicion_id, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            actual_id, int(pid),
            float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
            float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
        )
    for idx, r in enumerate(body.excentricidad or body.exc_rows or []):
        pid = r.get("posicion_id") or (idx + 1)
        await db.execute(
            """
            INSERT INTO det_excentricidad (id_os, posicion_id, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            actual_id, int(pid),
            float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
            float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
        )
    for idx, r in enumerate(body.exactitud or body.exac_rows or []):
        pid = r.get("punto_id") or r.get("posicion_id") or (idx + 1)
        await db.execute(
            """
            INSERT INTO det_exactitud (id_os, punto_id, valor_nominal, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (id_os, punto_id) DO UPDATE SET
                valor_nominal   = EXCLUDED.valor_nominal,
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            actual_id, int(pid),
            float(r["valor_nominal"]) if r.get("valor_nominal") is not None else None,
            float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
            float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
        )

    # Guardar columnas específicas de celdas si fueron enviadas y sincronizar equipos_cliente
    dt_p = body.datos_tecnicos_json if isinstance(body.datos_tecnicos_json, dict) else {}
    celda_m = (body.celda_a_marca or dt_p.get("celda_a_marca") or "").strip() or None
    celda_mod = (body.celda_a_modelo or dt_p.get("celda_a_modelo") or "").strip() or None
    celda_cap = (body.celda_a_capacidad or dt_p.get("celda_a_capacidad") or "").strip() or None
    celda_cant = body.celda_a_cantidad or dt_p.get("celda_a_cantidad") or body.num_celdas
    if any(v is not None for v in (celda_m, celda_mod, celda_cap, celda_cant)):
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    celda_a_marca     = COALESCE($1, celda_a_marca),
                    celda_a_modelo    = COALESCE($2, celda_a_modelo),
                    celda_a_capacidad = COALESCE($3, celda_a_capacidad),
                    celda_a_cantidad  = COALESCE($4, celda_a_cantidad)
                WHERE id = $5
                """,
                celda_m,
                celda_mod,
                celda_cap,
                int(celda_cant) if celda_cant is not None else None,
                actual_id,
            )
        except Exception:
            pass

    if not row.get("es_entrenamiento") and not str(actual_folio or "").strip().upper().startswith("ENT-"):
        try:
            await sincronizar_equipo_por_folio_async(db, actual_folio)
        except Exception as exc_eq:
            logger.warning("[PENDIENTE_FIRMA] Auto-sync equipo omitido (%s): %s", actual_folio, exc_eq)

    logger.info(
        "[PENDIENTE_FIRMA] %s guardada pendiente de firma (responsable=%s, firma_tec=%s)",
        actual_folio, row["tecnico_nombre"], bool(firma_tec),
    )
    return {
        "ok": True,
        "folio_os": actual_folio,
        "id": actual_id,
        "estado": "PENDIENTE_FIRMA",
        "estatus": "Pendiente de Firma",
        "pendiente_firma": True,
        "fecha_servicio": _fs_pf_dt.isoformat() if _fs_pf_dt else None,
        "id_tecnico": row["id_tecnico"],
        "tecnico_responsable": row["tecnico_nombre"],
        "tiene_firma_tecnico": bool(firma_tec),
        "mensaje": "Orden guardada en nube pendiente de firma del cliente",
    }


async def ejecutar_asignar_firma_orden(
    folio: str,
    body: AsignarFirmaBody,
    db,
    current_user: dict,
) -> dict:
    """
    Asigna únicamente el técnico que recabará la firma del cliente en planta.
    REGLA INQUEBRANTABLE: JAMÁS modifica id_tecnico, tecnico ni firma_tecnico original.
    """
    clean_folio = normalizar_folio_param(folio)
    trow = await db.fetchrow(
        "SELECT id, nombre_completo FROM cat_tecnicos WHERE id = $1",
        int(body.tecnico_recaba_firma_id),
    )
    if not trow:
        raise HTTPException(
            status_code=404,
            detail=f"Técnico id={body.tecnico_recaba_firma_id} no encontrado",
        )
    recaba_nombre = (body.tecnico_recaba_firma_nombre or "").strip() or str(trow["nombre_completo"] or "").strip()
    asignado_por = (
        (body.asignado_por or "").strip()
        or str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "Admin").strip()
    )

    os_row = await db.fetchrow(
        """
        SELECT os.id, os.folio_os, os.id_tecnico, os.estado, os.estatus,
               COALESCE(tc.nombre_completo, '') AS tecnico_responsable,
               tc.firma_digital AS perfil_firma_original,
               NULLIF(TRIM(COALESCE(os.firma_tecnico, os.firma_tecnico_b64, '')), '') AS firma_tecnico_actual
        FROM ordenes_servicio os
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        WHERE os.folio_os = $1 OR os.id::text = $1
        """,
        clean_folio,
    )
    if not os_row:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")

    # Respaldo seguro: si el responsable original aún no tenía firma copiada en la OS,
    # copiar su propia firma de perfil (NUNCA la del técnico que recaba firma).
    backfill_firma_orig = (
        None if os_row.get("firma_tecnico_actual")
        else (os_row.get("perfil_firma_original") or None)
    )

    updated = await db.fetchrow(
        """
        UPDATE ordenes_servicio
        SET tecnico_recaba_firma_id     = $1,
            tecnico_recaba_firma_nombre = $2,
            asignado_firma_por          = $3,
            fecha_asignacion_firma      = NOW(),
            pendiente_firma             = TRUE,
            estado = CASE
                WHEN UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CERRADO','CERRADA','COMPLETADA','COMPLETADA_DIGITAL','COMPLETADA_FISICA','CANCELADA','CANCELADO')
                THEN 'PENDIENTE_FIRMA'
                ELSE estado
            END,
            estatus = CASE
                WHEN UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CERRADO','CERRADA','COMPLETADA','CANCELADA','CANCELADO')
                THEN 'Pendiente de Firma'
                ELSE estatus
            END,
            firma_tecnico     = COALESCE(NULLIF(firma_tecnico, ''), $4),
            firma_tecnico_b64 = COALESCE(NULLIF(firma_tecnico_b64, ''), $4),
            sync_version      = COALESCE(sync_version, 0) + 1,
            updated_at        = NOW()
        WHERE id = $5
        RETURNING id, folio_os, id_tecnico, estado, estatus, pendiente_firma,
                  tecnico_recaba_firma_id, tecnico_recaba_firma_nombre,
                  asignado_firma_por, fecha_asignacion_firma::text AS fecha_asignacion_firma
        """,
        int(trow["id"]),
        recaba_nombre,
        asignado_por,
        backfill_firma_orig,
        os_row["id"],
    )
    out = dict(updated)
    out["ok"] = True
    out["tecnico_responsable"] = os_row["tecnico_responsable"]
    out["tecnico"] = os_row["tecnico_responsable"]
    logger.info(
        "[ASIGNAR-FIRMA] %s: responsable=%s (intacto) | recaba=%s | asignado_por=%s",
        out["folio_os"], os_row["tecnico_responsable"], recaba_nombre, asignado_por,
    )
    return out


async def ejecutar_asignar_firma_lote(
    id_lote: str,
    body: AsignarFirmaBody,
    db,
    current_user: dict,
) -> dict:
    """
    Asigna técnico para recabar firma a todas las órdenes abiertas/pendientes de un lote,
    preservando estrictamente el técnico responsable original y su firma en cada orden.
    """
    clean_lote = (id_lote or "").strip()
    trow = await db.fetchrow(
        "SELECT id, nombre_completo FROM cat_tecnicos WHERE id = $1",
        int(body.tecnico_recaba_firma_id),
    )
    if not trow:
        raise HTTPException(
            status_code=404,
            detail=f"Técnico id={body.tecnico_recaba_firma_id} no encontrado",
        )
    recaba_nombre = (body.tecnico_recaba_firma_nombre or "").strip() or str(trow["nombre_completo"] or "").strip()
    asignado_por = (
        (body.asignado_por or "").strip()
        or str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "Admin").strip()
    )

    rows = await db.fetch(
        """
        SELECT os.id, os.folio_os, os.id_tecnico, os.estado, os.estatus,
               COALESCE(tc.nombre_completo, '') AS tecnico_responsable,
               tc.firma_digital AS perfil_firma_original,
               NULLIF(TRIM(COALESCE(os.firma_tecnico, os.firma_tecnico_b64, '')), '') AS firma_tecnico_actual
        FROM ordenes_servicio os
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        WHERE os.id_lote = $1
          AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'ELIMINADO', 'ELIMINADA', 'CERRADO', 'CERRADA', 'COMPLETADA', 'COMPLETADA_DIGITAL')
          AND UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'ELIMINADO', 'ELIMINADA', 'CERRADO', 'CERRADA', 'COMPLETADA')
        ORDER BY os.id ASC
        """,
        clean_lote,
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"No se encontraron órdenes abiertas/pendientes de firma en el lote '{clean_lote}'",
        )

    folios_actualizados = []
    for r in rows:
        backfill = None if r.get("firma_tecnico_actual") else (r.get("perfil_firma_original") or None)
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET tecnico_recaba_firma_id     = $1,
                tecnico_recaba_firma_nombre = $2,
                asignado_firma_por          = $3,
                fecha_asignacion_firma      = NOW(),
                pendiente_firma             = TRUE,
                estado                      = 'PENDIENTE_FIRMA',
                estatus                     = 'Pendiente de Firma',
                firma_tecnico               = COALESCE(NULLIF(firma_tecnico, ''), $4),
                firma_tecnico_b64           = COALESCE(NULLIF(firma_tecnico_b64, ''), $4),
                sync_version                = COALESCE(sync_version, 0) + 1,
                updated_at                  = NOW()
            WHERE id = $5
            """,
            int(trow["id"]),
            recaba_nombre,
            asignado_por,
            backfill,
            r["id"],
        )
        folios_actualizados.append(r["folio_os"])

    logger.info(
        "[ASIGNAR-FIRMA LOTE] lote=%s (%d órdenes) -> recaba=%s | asignado_por=%s",
        clean_lote, len(folios_actualizados), recaba_nombre, asignado_por,
    )
    return {
        "ok": True,
        "id_lote": clean_lote,
        "actualizadas": len(folios_actualizados),
        "folios": folios_actualizados,
        "tecnico_recaba_firma_id": int(trow["id"]),
        "tecnico_recaba_firma_nombre": recaba_nombre,
        "asignado_firma_por": asignado_por,
    }


@router.patch(
    "/ordenes/{folio:path}/pendiente-firma",
    summary="Guardar OS terminada como Pendiente de Firma (preservando firma del técnico responsable)",
    tags=["Órdenes de Servicio", "Firmas"],
)
@router.post("/ordenes/{folio:path}/pendiente-firma", include_in_schema=False)
async def pendiente_firma_endpoint(
    folio: str,
    body: Optional[PendienteFirmaBody] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_pendiente_firma(normalizar_folio_param(folio), body or PendienteFirmaBody(), db, current_user)


@router.patch(
    "/ordenes/{folio:path}/asignar-firma",
    summary="Asignar técnico para recabar firma del cliente sin alterar técnico responsable (Admin)",
    tags=["Órdenes de Servicio", "Admin", "Firmas"],
)
@router.post("/ordenes/{folio:path}/asignar-firma", include_in_schema=False)
async def asignar_firma_orden_endpoint(
    folio: str,
    body: AsignarFirmaBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    return await ejecutar_asignar_firma_orden(normalizar_folio_param(folio), body, db, current_user)


@router.patch(
    "/lotes/{id_lote}/asignar-firma",
    summary="Asignar técnico para recabar firma a todo un lote sin alterar técnicos responsables (Admin)",
    tags=["Órdenes de Servicio", "Admin", "Firmas"],
)
@router.post("/lotes/{id_lote}/asignar-firma", include_in_schema=False)
async def asignar_firma_lote_endpoint(
    id_lote: str,
    body: AsignarFirmaBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    return await ejecutar_asignar_firma_lote(id_lote, body, db, current_user)


@router.get(
    "/ordenes/{folio:path}/firma-tecnico",
    summary="Obtener bajo demanda la firma del técnico responsable original de una OS",
    tags=["Órdenes de Servicio", "Firmas"],
)
async def obtener_firma_tecnico_orden(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        """
        SELECT os.id, os.folio_os, os.id_tecnico, os.tecnico_recaba_firma_id,
               COALESCE(tc.nombre_completo, '') AS tecnico_responsable,
               COALESCE(NULLIF(os.firma_tecnico, ''), NULLIF(os.firma_tecnico_b64, ''), tc.firma_digital, '') AS firma_tecnico
        FROM ordenes_servicio os
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        WHERE os.folio_os = $1 OR os.id::text = $1
        """,
        clean_folio,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"], row.get("tecnico_recaba_firma_id"))
    return {
        "folio_os": row["folio_os"],
        "id_tecnico": row["id_tecnico"],
        "tecnico_responsable": row["tecnico_responsable"],
        "firma_tecnico": row["firma_tecnico"] or None,
    }


