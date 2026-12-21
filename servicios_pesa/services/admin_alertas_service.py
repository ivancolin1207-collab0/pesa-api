# -*- coding: utf-8 -*-
"""
admin_alertas_service.py — Lógica central y consultas para el Centro de Pendientes
de Envío ("OS Concluidas sin Enviar"), exclusivo para rol ADMIN.

Garantiza:
  - Fuente única compartida entre Backend FastAPI (Render) y Escritorio PyQt6.
  - Detección basada en `correo_enviado` / `email_enviado` y `enviado_cliente_canal`
    (compatible con envíos desde Tablet y desde PC).
  - Exclusión estricta de Modo Entrenamiento (`es_entrenamiento = TRUE` / `ENT-*`).
  - Agrupación automática por Lote (`id_lote`) o Individual.
  - Margen de gracia configurable desde cierre/firma (default 30 min) y ventana
    de vigilancia (default 30 días).
  - Cero dependencias de PyQt6 (headless-safe).
"""
from __future__ import annotations

import io
import json
import logging
import re
import unicodedata
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

from services.control_recepcion_service import (
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.file_naming import (
    construir_nombre_archivo_lote_zip,
    construir_nombre_archivo_pdf,
    desambiguar_nombre_en_zip,
    extraer_cca_anotado,
    extraer_id_instrumento,
)

logger = logging.getLogger(__name__)

RECEPCION_EMAIL = "recepcion@basculaspesa.com.mx"
AUTO_ZIP_MAX_BYTES = 18 * 1024 * 1024  # 18 MB

DDL_ALERTAS_ENVIO_PG: tuple[str, ...] = (
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_at TIMESTAMPTZ",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_a TEXT",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_canal TEXT",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_nota TEXT",
    (
        "CREATE INDEX IF NOT EXISTS idx_os_pendientes_envio_admin "
        "ON ordenes_servicio (firmado_at DESC, updated_at DESC) "
        "WHERE COALESCE(correo_enviado, FALSE) = FALSE AND COALESCE(es_entrenamiento, FALSE) = FALSE"
    ),
)

SQL_BACKFILL_ENVIADO_CLIENTE_PG = """
UPDATE ordenes_servicio os
SET
    enviado_cliente_at = COALESCE(os.enviado_cliente_at, os.fecha_envio_correo, os.fecha_envio_email),
    enviado_cliente_a = COALESCE(
        NULLIF(TRIM(os.enviado_cliente_a), ''),
        NULLIF(TRIM(os.correo_destino), ''),
        NULLIF(TRIM(os.correo_cliente), '')
    ),
    enviado_cliente_canal = COALESCE(
        NULLIF(TRIM(os.enviado_cliente_canal), ''),
        'TABLET'
    )
WHERE COALESCE(os.correo_enviado, os.email_enviado, FALSE) = TRUE
  AND os.enviado_cliente_at IS NULL
  AND COALESCE(os.fecha_envio_correo, os.fecha_envio_email) IS NOT NULL
"""

_CANCEL_OR_OPEN_TOKENS = (
    "CANCEL",
    "NO_UTILIZAD",
    "ELIMINAD",
    "REABIERT",
    "PENDIENTE_FIRMA",
    "PROCESO",
    "ASIGNAD",
    "BORRADOR",
)
_CONCLUIDA_TOKENS = (
    "CERRAD",
    "FINALIZ",
    "COMPLET",
    "FIRMAD",
    "TERMINAD",
    "ESCANEAD",
    "AUDITAD",
)
_INVALID_EMAIL_VALUES = frozenset({
    "",
    "cliente",
    "sin registrar",
    "destinatario registrado",
    "pendiente",
    "pendiente (solo recepción)",
    "pendiente (solo recepcion)",
    "none",
    "null",
    "n/a",
})


def _norm_txt(val: Any) -> str:
    s = str(val or "").strip().lower()
    if not s:
        return ""
    s = "".join(
        ch for ch in unicodedata.normalize("NFD", s)
        if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", s).strip()


def _parse_dtj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or "").strip().lower() in ("1", "true", "t", "si", "sí", "yes", "y")


def resolver_correo_sugerido(row: Mapping[str, Any]) -> str:
    """Devuelve el mejor correo válido del cliente/sucursal para precargar envíos."""
    for key in (
        "correo_cliente_sugerido",
        "correo_cliente",
        "correo_destino",
        "sucursal_email",
        "cliente_email",
    ):
        raw = str(row.get(key) or "").strip()
        if not raw:
            continue
        low = raw.lower()
        if low in _INVALID_EMAIL_VALUES or low.startswith("pendiente"):
            continue
        if "@" in raw:
            parts = [p.strip() for p in re.split(r"[,;]+", raw) if "@" in p.strip()]
            if parts:
                return ", ".join(dict.fromkeys(parts))
    return ""


def resolver_cerrado_at_mx(row: Mapping[str, Any]) -> Optional[datetime]:
    """
    Obtiene el timestamp naive en America/Mexico_City del cierre / firma de la OS.
    Prioriza `firmado_at`, luego `fecha_cierre`, `updated_at`, `created_at` y `fecha`.
    """
    for key in ("firmado_at", "fecha_cierre", "updated_at", "created_at", "fecha"):
        dt = parsear_timestamp_mexico_naive(row.get(key))
        if dt is not None:
            return dt
    return None


def formatear_tiempo_espera(minutos: int) -> str:
    """Formatea minutos transcurridos en una etiqueta humana compacta."""
    mins = max(0, int(minutos))
    if mins < 60:
        return f"Hace {mins} min"
    horas = mins // 60
    rem_min = mins % 60
    if horas < 24:
        return f"Hace {horas} h {rem_min} min" if rem_min > 0 else f"Hace {horas} h"
    dias = horas // 24
    return "Hace 1 día" if dias == 1 else f"Hace {dias} días"


def _es_estado_concluido(row: Mapping[str, Any]) -> bool:
    est1 = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    comb = f"{est1} {est2}".strip()

    if _as_bool(row.get("pendiente_firma")):
        return False
    for bad in ("CANCEL", "NO_UTILIZAD", "ELIMINAD", "REABIERT", "PENDIENTE_FIRMA"):
        if bad in comb:
            return False

    has_concluida = any(tok in comb for tok in _CONCLUIDA_TOKENS)
    if not has_concluida:
        # Si está explícitamente abierta sin estado de conclusión, excluir
        if any(op in comb for op in ("PROCESO", "ASIGNAD", "BORRADOR")):
            return False
        # Último recurso: firmado_at presente sin estar abierta
        return parsear_timestamp_mexico_naive(row.get("firmado_at")) is not None

    # Blindaje extra si el estado primario quedó como PROCESO sin cierre
    if "PROCESO" in est1 and not any(tok in est1 for tok in _CONCLUIDA_TOKENS) and not any(tok in est2 for tok in _CONCLUIDA_TOKENS):
        return False
    return True


def _tiene_pdf_disponible(row: Mapping[str, Any]) -> bool:
    if any(
        _as_bool(row.get(k))
        for k in ("tiene_pdf", "has_pdf", "pdf_generado", "tiene_adjunto")
    ):
        return True
    for k in ("pdf_path", "pdf_url", "pdf_b64", "pdf_base64"):
        if str(row.get(k) or "").strip():
            return True
    return False


def es_orden_concluida_sin_enviar(
    row: Mapping[str, Any],
    *,
    incluir_entrenamiento: bool = False,
) -> bool:
    """
    Retorna True si la OS está concluida con PDF disponible y aún NO se envió
    por correo (ni se marcó como enviada externamente).
    """
    folio = str(row.get("folio_os") or row.get("folio") or "").strip()
    if not folio:
        return False

    if not incluir_entrenamiento:
        if _as_bool(row.get("es_entrenamiento")) or folio.upper().startswith("ENT-"):
            return False

    if not _es_estado_concluido(row):
        return False

    if not _tiene_pdf_disponible(row):
        return False

    if _as_bool(row.get("correo_enviado")) or _as_bool(row.get("email_enviado")):
        return False

    canal = str(row.get("enviado_cliente_canal") or "").strip().upper()
    if canal == "EXTERNO":
        return False

    return True


def _folio_sort_key(folio: str) -> tuple[str, int, str]:
    s = str(folio or "").strip().upper()
    m = re.match(r"^([A-Z]+-\d+)-(\d+)$", s)
    if m:
        return (m.group(1), int(m.group(2)), s)
    return (s, 0, s)


def _resumir_folios(folios: Sequence[str]) -> str:
    from services.lote_format import formatear_resumen_lote, ordenar_folios_lote

    clean = ordenar_folios_lote(list({str(f).strip() for f in folios if str(f or "").strip()}))
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    res = formatear_resumen_lote(clean)
    if res.get("es_lote_mixto"):
        return res.get("folios_resumen") or ", ".join(clean)
    if len(clean) <= 3:
        return ", ".join(clean)
    return f"{clean[0]} al {clean[-1]}"


def construir_alertas_os_sin_enviar(
    rows: Sequence[Mapping[str, Any]],
    *,
    now_mx: Optional[datetime] = None,
    dias_ventana: int = 30,
    minutos_gracia: int = 30,
    tecnico_filtro: str = "",
    lote_totales: Optional[Mapping[str, Mapping[str, int]]] = None,
    incluir_entrenamiento: bool = False,
) -> dict[str, Any]:
    """
    Construye el resumen y la lista ordenada (más atrasados primero) de grupos
    (LOTE o INDIVIDUAL) concluidos con PDF listo que aún no se han enviado al cliente.
    """
    ahora = now_mx or now_mexico_naive()
    if ahora.tzinfo is not None:
        ahora = parsear_timestamp_mexico_naive(ahora) or now_mexico_naive()

    ventana_dias = max(0, int(dias_ventana or 0))
    gracia_min = max(0, int(minutos_gracia or 0))
    tec_filter_norm = _norm_txt(tecnico_filtro)

    grupos: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for raw in rows or []:
        r = dict(raw)
        if not es_orden_concluida_sin_enviar(r, incluir_entrenamiento=incluir_entrenamiento):
            continue
        cerrado_dt = resolver_cerrado_at_mx(r)
        if cerrado_dt is None:
            continue

        diff = ahora - cerrado_dt
        minutos_espera = max(0, int(diff.total_seconds() // 60))

        if ventana_dias > 0 and cerrado_dt < (ahora - timedelta(days=ventana_dias)):
            continue
        if minutos_espera < gracia_min:
            continue

        folio = str(r.get("folio_os") or r.get("folio") or "").strip()
        id_lote = str(r.get("id_lote") or "").strip()
        group_key = f"LOTE:{id_lote}" if id_lote else f"OS:{folio.upper()}"

        r["_cerrado_dt"] = cerrado_dt
        r["_minutos_espera"] = minutos_espera
        r["_folio"] = folio
        r["_id_lote"] = id_lote
        grupos[group_key].append(r)

    items_pre_tecnico: list[dict[str, Any]] = []
    por_tecnico_all: dict[str, int] = defaultdict(int)
    tecnicos_set: set[str] = set()

    for gkey, members in grupos.items():
        from services.lote_format import formatear_resumen_lote, ordenar_folios_lote
        members_sorted = ordenar_folios_lote(members)
        first = members_sorted[0]
        id_lote = first.get("_id_lote") or ""
        folios = [m["_folio"] for m in members_sorted]
        res_alert_lote = formatear_resumen_lote(folios)

        lote_meta = (lote_totales or {}).get(id_lote, {}) if id_lote else {}
        total_en_lote = int(lote_meta.get("total") or len(folios))
        faltan_por_cerrar = int(lote_meta.get("en_proceso") or 0)
        es_lote = bool(id_lote and (total_en_lote > 1 or len(folios) > 1))
        tipo = "LOTE" if es_lote else "INDIVIDUAL"

        if es_lote:
            if faltan_por_cerrar > 0:
                estado_lote_txt = f"{len(folios)} cerradas sin enviar · {faltan_por_cerrar} en proceso"
            else:
                estado_lote_txt = f"{len(folios)} cerradas sin enviar"
        else:
            estado_lote_txt = "Individual concluida sin enviar"

        cliente = ""
        planta = ""
        tecnico = ""
        servicio = ""
        correo_sugerido = ""
        ordenes_detalle: list[dict[str, Any]] = []

        for m in members_sorted:
            if not cliente:
                cliente = str(m.get("empresa") or m.get("cliente") or m.get("cliente_razon") or "Sin cliente").strip()
            if not planta:
                planta = str(m.get("planta") or m.get("sucursal_nombre") or m.get("sucursal") or m.get("direccion") or "").strip()
            if not tecnico:
                tecnico = str(m.get("tecnico_nombre") or m.get("tecnico") or m.get("responsable") or "Sin asignar").strip()
            if not servicio:
                servicio = str(m.get("tipo_servicio_nombre") or m.get("tipo_servicio") or m.get("servicio") or "Servicio").strip()
            if not correo_sugerido:
                correo_sugerido = resolver_correo_sugerido(m)

            dtj = _parse_dtj(m.get("datos_tecnicos_json"))
            ord_dict = dict(m)
            ord_dict["empresa"] = m.get("empresa") or m.get("cliente") or cliente
            ord_dict["tipo_servicio"] = m.get("tipo_servicio_nombre") or m.get("tipo_servicio") or m.get("servicio") or servicio
            ord_dict["datos_tecnicos_json"] = dtj
            rec_meta = {"certificado_bs": m.get("certificado_bs")} if m.get("certificado_bs") else None
            cca_real = extraer_cca_anotado(ord_dict, rec_meta, es_lote=es_lote) or ""
            id_inst = extraer_id_instrumento(ord_dict)
            nombre_sug = construir_nombre_archivo_pdf(ord_dict, rec_meta, es_lote=es_lote)

            ordenes_detalle.append({
                "id": m.get("id"),
                "folio": m["_folio"],
                "id_instrumento": id_inst,
                "cca_anotado": cca_real,
                "servicio": ord_dict["tipo_servicio"],
                "tecnico": str(m.get("tecnico_nombre") or m.get("tecnico") or tecnico).strip(),
                "cerrado_at": m["_cerrado_dt"].strftime("%Y-%m-%d %H:%M"),
                "minutos_espera": m["_minutos_espera"],
                "nombre_archivo_sugerido": nombre_sug,
            })

            tec_item = str(m.get("tecnico_nombre") or m.get("tecnico") or m.get("responsable") or "Sin asignar").strip() or "Sin asignar"
            por_tecnico_all[tec_item] += 1
            tecnicos_set.add(tec_item)

        max_min = max(m["_minutos_espera"] for m in members_sorted)
        min_dt = min(m["_cerrado_dt"] for m in members_sorted)
        severidad = "CRITICO" if max_min >= 1440 else "ADVERTENCIA"

        items_pre_tecnico.append({
            "key": gkey,
            "tipo": tipo,
            "es_lote_mixto": bool(res_alert_lote.get("es_lote_mixto")),
            "desglose_tipos": res_alert_lote.get("desglose_tipos") or "",
            "id_lote": id_lote or None,
            "folios": folios,
            "folios_resumen": res_alert_lote.get("folios_resumen") or _resumir_folios(folios),
            "total_en_lote": total_en_lote,
            "concluidas_sin_enviar": len(folios),
            "faltan_por_cerrar": faltan_por_cerrar,
            "estado_lote_texto": estado_lote_txt,
            "cliente": cliente or "Sin cliente",
            "planta": planta,
            "correo_cliente_sugerido": correo_sugerido,
            "tecnico": tecnico or "Sin asignar",
            "servicio": servicio or "Servicio",
            "cerrado_at": min_dt.strftime("%Y-%m-%d %H:%M"),
            "minutos_espera": max_min,
            "tiempo_espera_texto": formatear_tiempo_espera(max_min),
            "severidad": severidad,
            "ordenes_detalle": ordenes_detalle,
        })

    if tec_filter_norm and tec_filter_norm not in ("todos", "todos los tecnicos"):
        items = [
            it for it in items_pre_tecnico
            if _norm_txt(it.get("tecnico")) == tec_filter_norm
            or any(_norm_txt(od.get("tecnico")) == tec_filter_norm for od in it.get("ordenes_detalle", []))
        ]
    else:
        items = list(items_pre_tecnico)

    items.sort(key=lambda x: (-int(x.get("minutos_espera") or 0), x.get("cerrado_at") or "", x.get("folios_resumen") or ""))

    por_tecnico_list = [
        {"tecnico": k, "total_os": v}
        for k, v in sorted(por_tecnico_all.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    total_os = sum(int(it.get("concluidas_sin_enviar") or 0) for it in items)
    total_lotes = sum(1 for it in items if it.get("tipo") == "LOTE")
    total_ind = sum(1 for it in items if it.get("tipo") != "LOTE")
    criticas_24h = sum(1 for it in items if it.get("severidad") == "CRITICO")
    advertencia_hoy = sum(1 for it in items if it.get("severidad") != "CRITICO")

    return {
        "ok": True,
        "resumen": {
            "total_pendientes_grupos": len(items),
            "total_os_sin_enviar": total_os,
            "total_lotes": total_lotes,
            "total_individuales": total_ind,
            "criticas_24h": criticas_24h,
            "advertencia_hoy": advertencia_hoy,
            "por_tecnico": por_tecnico_list,
            "tecnicos_disponibles": sorted(tecnicos_set),
        },
        "items": items,
    }


def preparar_adjuntos_os_con_auto_zip(
    items_pdf: Sequence[tuple[str, bytes, Optional[str]]],
    *,
    empresa: str,
    servicio: str,
    ccas: Optional[Sequence[Any]] = None,
    max_bytes: int = AUTO_ZIP_MAX_BYTES,
) -> tuple[list[tuple[str, bytes]], bool]:
    """
    Prepara adjuntos PDF respetando `nombre_archivo_sugerido`. Si la suma de bytes
    supera `max_bytes` (default 18 MB), empaqueta automáticamente en un `.zip`.
    `items_pdf`: secuencia de `(folio, pdf_bytes, nombre_archivo_sugerido)`.
    """
    valid: list[tuple[str, bytes, str]] = []
    usados: dict[str, int] = {}
    for folio, raw_bytes, suggested in items_pdf:
        if not raw_bytes:
            continue
        raw_name = str(suggested or f"{folio}.pdf").strip() or f"{folio}.pdf"
        if not raw_name.lower().endswith(".pdf"):
            raw_name += ".pdf"
        uniq_name = desambiguar_nombre_en_zip(raw_name, usados)
        valid.append((folio, raw_bytes, uniq_name))

    if not valid:
        return [], False

    total_bytes = sum(len(b) for _, b, _ in valid)
    if total_bytes <= max_bytes:
        return [(name, raw) for _, raw, name in valid], False

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for _, raw, name in valid:
            zf.writestr(name, raw)

    zip_name = construir_nombre_archivo_lote_zip(
        [f for f, _, _ in valid],
        empresa or "Cliente",
        servicio or "Servicio",
        ccas=ccas,
    )
    return [(zip_name, buf.getvalue())], True


def consultar_alertas_os_sin_enviar_pg_sync(
    conn: Any,
    *,
    dias_ventana: int = 30,
    minutos_gracia: int = 30,
    tecnico: str = "",
) -> dict[str, Any]:
    """Consulta sincrónica en PostgreSQL para entorno Desktop con BD directa."""
    with conn.cursor() as cur:
        try:
            for ddl in DDL_ALERTAS_ENVIO_PG:
                cur.execute(ddl)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

        cur.execute(
            """
            SELECT sub.id,
                   sub.folio_os,
                   sub.id_lote,
                   sub.estado,
                   sub.estatus,
                   sub.pendiente_firma,
                   sub.es_entrenamiento,
                   sub.firmado_at,
                   sub.fecha_cierre,
                   sub.updated_at,
                   sub.created_at,
                   sub.fecha,
                   sub.correo_enviado,
                   sub.email_enviado,
                   sub.enviado_cliente_canal,
                   sub.correo_cliente,
                   sub.correo_destino,
                   sub.id_equipo,
                   sub.modelo,
                   sub.numero_cca,
                   sub.numero_dve,
                   sub.datos_tecnicos_json,
                   sub.tiene_pdf,
                   sub.tiene_adjunto,
                   sub.pdf_path,
                   sub.pdf_url,
                   sub.empresa,
                   sub.cliente_email,
                   sub.planta,
                   sub.sucursal_email,
                   sub.tecnico_nombre,
                   sub.tipo_servicio
            FROM (
                SELECT DISTINCT ON (os.folio_os)
                    os.id,
                    os.folio_os,
                    os.id_lote,
                    os.estado,
                    COALESCE(os.estatus, os.estado) AS estatus,
                    COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                    COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                    os.firmado_at,
                    to_jsonb(os)->>'fecha_cierre' AS fecha_cierre,
                    os.updated_at,
                    to_jsonb(os)->>'created_at' AS created_at,
                    os.fecha,
                    COALESCE(os.correo_enviado, FALSE) AS correo_enviado,
                    COALESCE(os.email_enviado, FALSE) AS email_enviado,
                    to_jsonb(os)->>'enviado_cliente_canal' AS enviado_cliente_canal,
                    os.correo_cliente,
                    os.correo_destino,
                    os.id_equipo,
                    os.modelo,
                    os.numero_cca,
                    os.numero_dve,
                    os.datos_tecnicos_json,
                    (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                     OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
                    EXISTS(SELECT 1 FROM adjuntos_os adj WHERE adj.id_os = os.id) AS tiene_adjunto,
                    os.pdf_path,
                    os.pdf_url,
                    COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS empresa,
                    cl.email AS cliente_email,
                    COALESCE(cs.nombre_sucursal, cs.direccion, '') AS planta,
                    cs.email AS sucursal_email,
                    COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico_nombre,
                    COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio
                FROM ordenes_servicio os
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social, email FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion, email FROM cliente_sucursales ORDER BY id) cs ON os.sucursal_id = cs.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON os.id_tipo_servicio = ts.id
                WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
                  AND COALESCE(os.correo_enviado, FALSE) = FALSE
                  AND COALESCE(os.email_enviado, FALSE) = FALSE
                  AND COALESCE(to_jsonb(os)->>'enviado_cliente_canal', '') <> 'EXTERNO'
                ORDER BY os.folio_os, os.id DESC
            ) sub
            ORDER BY COALESCE(sub.firmado_at, sub.updated_at) ASC NULLS LAST
            LIMIT 1000
            """
        )
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, rec)) for rec in cur.fetchall() or []]

        lote_ids = sorted({str(r.get("id_lote") or "").strip() for r in rows if str(r.get("id_lote") or "").strip()})
        lote_totales: dict[str, dict[str, int]] = {}
        if lote_ids:
            cur.execute(
                """
                SELECT id_lote,
                       COUNT(*)::int AS total,
                       COUNT(*) FILTER (
                           WHERE UPPER(TRIM(COALESCE(estado, ''))) IN ('PROCESO', 'EN_PROCESO', 'ASIGNADA', 'BORRADOR', 'PENDIENTE_FIRMA')
                              OR UPPER(TRIM(COALESCE(estatus, ''))) IN ('PROCESO', 'EN_PROCESO', 'ASIGNADA', 'BORRADOR', 'PENDIENTE_FIRMA')
                              OR COALESCE(pendiente_firma, FALSE) = TRUE
                       )::int AS en_proceso
                FROM ordenes_servicio
                WHERE id_lote = ANY(%s)
                  AND COALESCE(es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADO', 'ELIMINADA')
                GROUP BY id_lote
                """,
                (lote_ids,),
            )
            for lid, tot, en_proc in cur.fetchall() or []:
                lote_totales[str(lid)] = {"total": int(tot or 0), "en_proceso": int(en_proc or 0)}

    res = construir_alertas_os_sin_enviar(
        rows,
        dias_ventana=dias_ventana,
        minutos_gracia=minutos_gracia,
        tecnico_filtro=tecnico,
        lote_totales=lote_totales,
    )
    res["filtros"] = {
        "dias_ventana": int(dias_ventana),
        "minutos_gracia": int(minutos_gracia),
        "tecnico": str(tecnico or "").strip(),
    }
    return res
