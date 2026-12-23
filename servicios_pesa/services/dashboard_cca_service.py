# -*- coding: utf-8 -*-
"""
dashboard_cca_service.py — Lógica headless compartida del módulo "Dashboard CCA".

Fuente única de verdad usada por:
  - Backend FastAPI (`pesa_api/routers/dashboard_cca_router.py`, `pesa_api/core/security.py`, `pesa_api/routers/auth.py`)
  - Escritorio Windows PyQt6 (`servicios_pesa/ui/tabs/dashboard_cca_tab.py`, `servicios_pesa/auth/session_context.py`)
  - Pruebas automatizadas

Sin dependencias de PyQt6 (100% compatible headless / Linux / Render).
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Optional

from services.control_recepcion_service import (
    _norm_txt,
    calcular_resumen_fechas,
    es_admin,
    normalizar_criterio_fecha,
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.file_naming import extraer_cca_anotado
from services.lote_format import formatear_resumen_lote, ordenar_folios_lote

logger = logging.getLogger(__name__)

# ── Migraciones Idempotentes PostgreSQL ───────────────────────────────────────
DDL_DASHBOARD_CCA_PG: tuple[str, ...] = (
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cca_revisado BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cca_revisado_at TIMESTAMP",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cca_revisado_por TEXT",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cca_revisado_nota TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_cca_revisado ON ordenes_servicio(cca_revisado)",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS acceso_dashboard_cca BOOLEAN NOT NULL DEFAULT FALSE",
    """
    UPDATE cat_tecnicos
    SET acceso_dashboard_cca = TRUE
    WHERE (
        LOWER(COALESCE(nombre_completo, '')) LIKE '%alan%'
        AND LOWER(COALESCE(nombre_completo, '')) LIKE '%guevara%'
    )
       OR LOWER(TRIM(COALESCE(usuario, ''))) IN ('daikki19', 'alan.guevara', 'alanguevara')
    """,
    """
    DO $$ BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'usuarios'
        ) THEN
            ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS acceso_dashboard_cca BOOLEAN NOT NULL DEFAULT FALSE;
            UPDATE usuarios
            SET acceso_dashboard_cca = TRUE
            WHERE (
                LOWER(COALESCE(to_jsonb(usuarios)->>'nombre', to_jsonb(usuarios)->>'nombre_completo', '')) LIKE '%alan%'
                AND LOWER(COALESCE(to_jsonb(usuarios)->>'nombre', to_jsonb(usuarios)->>'nombre_completo', '')) LIKE '%guevara%'
            )
               OR LOWER(TRIM(COALESCE(to_jsonb(usuarios)->>'username', to_jsonb(usuarios)->>'usuario', ''))) IN ('daikki19', 'alan.guevara', 'alanguevara');
        END IF;
    END; $$
    """,
)


def asegurar_schema_dashboard_cca_sqlite(conn: Any) -> None:
    """Migración idempotente equivalente para SQLite (checks PRAGMA table_info antes de ALTER)."""
    if conn is None:
        return
    cur = conn.cursor()

    def _table_exists(name: str) -> bool:
        row = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
        return row is not None

    def _ensure_col(table: str, col: str, col_def: str) -> None:
        if not _table_exists(table):
            return
        cols = {
            str(r[1]).strip().lower()
            for r in cur.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if col.lower() not in cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")

    for tbl_ord in ("ordenes_servicio", "ordenes"):
        if _table_exists(tbl_ord):
            _ensure_col(tbl_ord, "cca_revisado", "INTEGER NOT NULL DEFAULT 0")
            _ensure_col(tbl_ord, "cca_revisado_at", "TEXT")
            _ensure_col(tbl_ord, "cca_revisado_por", "TEXT")
            _ensure_col(tbl_ord, "cca_revisado_nota", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio", "TEXT")
            _ensure_col(tbl_ord, "fecha_conclusion", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_origen", "TEXT DEFAULT 'AUTO'")
            _ensure_col(tbl_ord, "fecha_servicio_ajustada_por", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_ajustada_at", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_motivo_ajuste", "TEXT")
            cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl_ord}_cca_revisado ON {tbl_ord}(cca_revisado)")

    for tbl_usr in ("usuarios", "cat_tecnicos"):
        if _table_exists(tbl_usr):
            _ensure_col(tbl_usr, "acceso_dashboard_cca", "INTEGER NOT NULL DEFAULT 0")
            cols = {
                str(r[1]).strip().lower()
                for r in cur.execute(f"PRAGMA table_info({tbl_usr})").fetchall()
            }
            name_expr = (
                "COALESCE(nombre_completo, '')"
                if "nombre_completo" in cols
                else ("COALESCE(nombre, '')" if "nombre" in cols else "''")
            )
            user_expr = (
                "COALESCE(usuario, '')"
                if "usuario" in cols
                else ("COALESCE(username, '')" if "username" in cols else "''")
            )
            cur.execute(
                f"""
                UPDATE {tbl_usr}
                SET acceso_dashboard_cca = 1
                WHERE (
                    LOWER({name_expr}) LIKE '%alan%'
                    AND LOWER({name_expr}) LIKE '%guevara%'
                ) OR LOWER(TRIM({user_expr})) IN ('daikki19', 'alan.guevara', 'alanguevara')
                """
            )
    try:
        conn.commit()
    except Exception:
        pass


# ── Helpers de Autorización Exclusiva ─────────────────────────────────────────

_ALAN_GUEVARA_USERNAMES = frozenset({"daikki19", "alan.guevara", "alanguevara"})


def es_alan_guevara(user_o_texto: Any) -> bool:
    """
    Retorna True únicamente si el usuario corresponde a Alan Guevara /
    Alan Alexis Guevara Villanueva (insensible a acentos y mayúsculas).
    Excluye explícitamente a otros homónimos como Alan Terrazas.
    """
    if not user_o_texto:
        return False

    candidates_name: list[str] = []
    candidates_user: list[str] = []

    if isinstance(user_o_texto, Mapping):
        for k in ("nombre_completo", "nombre", "full_name", "name"):
            v = user_o_texto.get(k)
            if v:
                candidates_name.append(str(v))
        for k in ("username", "usuario", "user"):
            v = user_o_texto.get(k)
            if v:
                candidates_user.append(str(v))
    elif isinstance(user_o_texto, str):
        candidates_name.append(user_o_texto)
        candidates_user.append(user_o_texto)
    else:
        for attr in ("nombre_completo", "nombre", "full_name", "name"):
            v = getattr(user_o_texto, attr, None)
            if v:
                candidates_name.append(str(v))
        for attr in ("username", "usuario", "user"):
            v = getattr(user_o_texto, attr, None)
            if v:
                candidates_user.append(str(v))

    for u in candidates_user:
        u_clean = re.sub(r"\s+", "", _norm_txt(u))
        if u_clean in _ALAN_GUEVARA_USERNAMES:
            return True

    for n in candidates_name:
        tokens = set(_norm_txt(n).split())
        if "alan" in tokens and "guevara" in tokens:
            return True
    return False


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in ("1", "true", "t", "yes", "si", "sí")


def puede_acceder_dashboard_cca(current_user: Any) -> bool:
    """
    Control estricto para Dashboard CCA:
      - True SOLO para ADMIN, usuario con `acceso_dashboard_cca=True` (`tiene_acceso_dashboard_cca=True`),
        o Alan Guevara / Alan Alexis Guevara Villanueva.
      - False para cualquier otro TECNICO, RECEPCION o LOGISTICA.
    """
    if not current_user:
        return False
    if es_admin(current_user):
        return True
    if isinstance(current_user, Mapping):
        if _as_bool(current_user.get("acceso_dashboard_cca")) or _as_bool(
            current_user.get("tiene_acceso_dashboard_cca")
        ):
            return True
    else:
        if hasattr(current_user, "has_role"):
            try:
                if current_user.has_role("admin"):
                    return True
            except Exception:
                pass
        if _as_bool(getattr(current_user, "acceso_dashboard_cca", False)) or _as_bool(
            getattr(current_user, "tiene_acceso_dashboard_cca", False)
        ):
            return True
    return es_alan_guevara(current_user)


# ── Helpers de Clasificación CCA y Normalización ──────────────────────────────

_CCA_TOKEN_RE = re.compile(r"(?<![a-z0-9])cca(?![a-z0-9])", re.IGNORECASE)


def _parse_datos_tecnicos(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except Exception:
            pass
    return {}


def extraer_numero_cca_orden(orden: Mapping[str, Any]) -> str:
    """Extrae número CCA limpio ignorando placeholders ('Pendiente', 'N/A', etc.)."""
    if not isinstance(orden, Mapping):
        return ""
    dt = _parse_datos_tecnicos(orden.get("datos_tecnicos_json"))
    val = extraer_cca_anotado(orden, orden, es_lote=False)
    if val:
        return val
    for src in (orden, dt):
        for k in ("numero_cca", "cca", "cca_anotado", "certificado_cca", "folio_cca"):
            raw = src.get(k)
            cand = extraer_cca_anotado({"numero_cca": raw}) if raw else ""
            if cand:
                return cand
    return ""


def es_orden_cca(orden: Mapping[str, Any]) -> bool:
    """
    True cuando la orden corresponde a un servicio que involucra calibración o CCA:
      - `tipo_servicio` / `servicio` contiene `"calibr"` (Calibración, Calibración + Ajuste,
        Inspección + Calibración, Combo Calibración Ajuste, Calibración y Mantenimiento, etc.)
      - O contiene token `"cca"` (Ajuste y CCA, Servicio CCA, etc.)
      - O tiene un número CCA capturado no vacío (`numero_cca` / `cca_anotado`).
    Excluye Ajuste puro, RMA o Revisiones sin calibración ni CCA.
    """
    if not isinstance(orden, Mapping):
        return False

    dt = _parse_datos_tecnicos(orden.get("datos_tecnicos_json"))
    svc_candidates = [
        orden.get("tipo_servicio"),
        orden.get("servicio"),
        orden.get("tipo_servicio_nombre"),
        dt.get("tipo_servicio"),
        dt.get("servicio"),
    ]
    for raw_svc in svc_candidates:
        svc_norm = _norm_txt(raw_svc)
        if not svc_norm:
            continue
        if "calibr" in svc_norm:
            return True
        if _CCA_TOKEN_RE.search(svc_norm):
            return True

    if extraer_numero_cca_orden(orden):
        return True
    return False


def _norm_estatus_os(raw_estado: Any, raw_estatus: Any, *, pendiente_firma: bool = False) -> tuple[str, str]:
    """Devuelve (clave_canonica, etiqueta_visual): cerrado | proceso | pendiente_firma | cancelada."""
    est = _norm_txt(raw_estado).upper()
    est2 = _norm_txt(raw_estatus).upper()
    if est.startswith("ELIMIN") or est2.startswith("ELIMIN"):
        return ("eliminada", "Eliminada")
    if "NO_UTILIZADA" in est or "CANCEL" in est or "CANCEL" in est2 or "NO_UTILIZADA" in est2:
        return ("cancelada", "Cancelada")
    if pendiente_firma or "PENDIENTE_FIRMA" in est or "PENDIENTE FIRMA" in est2 or "PENDIENTE_FIRMA" in est2:
        return ("pendiente_firma", "Pendiente Firma")
    cerrados = {
        "CERRADO",
        "CERRADA",
        "COMPLETADA",
        "COMPLETADO",
        "COMPLETADA_DIGITAL",
        "COMPLETADA_FISICA",
        "FIRMADA",
        "FIRMADO",
        "ESCANEADA",
        "TERMINADA",
        "FINALIZADA",
    }
    if est in cerrados or est2 in cerrados:
        return ("cerrado", "Cerrado")
    return ("proceso", "En Proceso")


def _fmt_dt_corta(raw: Any) -> str:
    dt = parsear_timestamp_mexico_naive(raw)
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M")


def _fmt_fecha_corta_mx(raw: Any) -> str:
    dt = parsear_timestamp_mexico_naive(raw)
    if dt is None:
        return "—"
    meses = (
        "ene", "feb", "mar", "abr", "may", "jun",
        "jul", "ago", "sep", "oct", "nov", "dic",
    )
    return f"{dt.day:02d}-{meses[dt.month - 1]} {dt.strftime('%H:%M')}"


def _delta_dias_label(creado_raw: Any, firmado_raw: Any) -> str:
    dc = parsear_timestamp_mexico_naive(creado_raw)
    df = parsear_timestamp_mexico_naive(firmado_raw)
    if dc is None or df is None:
        return ""
    diff_days = (df.date() - dc.date()).days
    if diff_days <= 0:
        return "Mismo día"
    return f"+{diff_days}d"


def _es_entrenamiento_row(row: Mapping[str, Any]) -> bool:
    folio = str(row.get("folio") or row.get("folio_os") or "").strip().upper()
    return _as_bool(row.get("es_entrenamiento")) or folio.startswith("ENT-")


def _resolver_campo(row: Mapping[str, Any], dt: Mapping[str, Any], *keys: str) -> str:
    for k in keys:
        v = row.get(k)
        if v is not None and str(v).strip() and str(v).strip().lower() not in ("none", "null"):
            return str(v).strip()
    for k in keys:
        v = dt.get(k)
        if v is not None and str(v).strip() and str(v).strip().lower() not in ("none", "null"):
            return str(v).strip()
    return ""


def _normalizar_modalidad_label(raw: Any) -> str:
    s = _norm_txt(raw)
    if "hibrid" in s:
        return "Híbrido"
    if "fisic" in s:
        return "Físico"
    return "Digital"


def _serializar_orden_cca(row: Mapping[str, Any]) -> dict[str, Any]:
    dt = _parse_datos_tecnicos(row.get("datos_tecnicos_json"))
    folio = str(row.get("folio") or row.get("folio_os") or "").strip()
    numero_cca = extraer_numero_cca_orden(row)
    est_key, est_label = _norm_estatus_os(
        row.get("estado"),
        row.get("estatus"),
        pendiente_firma=_as_bool(row.get("pendiente_firma")),
    )
    marca = _resolver_campo(row, dt, "marca")
    modelo = _resolver_campo(row, dt, "modelo")
    serie = _resolver_campo(row, dt, "serie", "ns")
    id_equipo = _resolver_campo(row, dt, "id_equipo", "id_indicador")
    ubicacion = _resolver_campo(row, dt, "ubicacion")
    cliente = _resolver_campo(row, dt, "cliente", "cliente_razon", "empresa") or "Sin cliente"
    sucursal = _resolver_campo(row, dt, "sucursal", "nombre_sucursal", "direccion")
    tecnico = _resolver_campo(row, dt, "tecnico", "responsable", "tecnico_nombre") or "Sin asignar"
    tipo_srv = _resolver_campo(row, dt, "tipo_servicio", "servicio", "tipo_servicio_nombre") or "Calibración"

    creado_raw = row.get("creado_formato_at") or row.get("created_at") or row.get("fecha")
    firmado_raw = row.get("fecha_conclusion") or row.get("firmado_at") or (
        row.get("fecha_cierre") if est_key == "cerrado" else None
    )
    serv_raw = row.get("fecha_servicio") or dt.get("fecha_servicio") or row.get("fecha")
    res_f = calcular_resumen_fechas(
        creado_raw,
        firmado_raw,
        fecha_servicio=serv_raw,
        fecha_conclusion=row.get("fecha_conclusion"),
        estado=est_label,
        pendiente_firma=(est_key == "pendiente_firma"),
        fecha_servicio_origen=row.get("fecha_servicio_origen"),
        fecha_servicio_ajustada_por=row.get("fecha_servicio_ajustada_por"),
        fecha_servicio_ajustada_at=row.get("fecha_servicio_ajustada_at"),
        fecha_servicio_motivo_ajuste=row.get("fecha_servicio_motivo_ajuste"),
    )
    cca_rev = _as_bool(row.get("cca_revisado"))
    cca_rev_at = _fmt_dt_corta(row.get("cca_revisado_at")) if cca_rev else None
    cca_rev_por = str(row.get("cca_revisado_por") or "").strip() if cca_rev else ""
    cca_rev_nota = str(row.get("cca_revisado_nota") or "").strip()

    tiene_pdf = bool(
        _as_bool(row.get("tiene_pdf"))
        or _as_bool(row.get("has_pdf"))
        or _as_bool(row.get("pdf_generado"))
        or _as_bool(row.get("tiene_adjunto"))
        or str(row.get("pdf_path") or "").strip()
        or str(row.get("pdf_url") or "").strip()
        or est_key == "cerrado"
    )

    return {
        "folio": folio,
        "folio_os": folio,
        "id_lote": str(row.get("id_lote") or "").strip(),
        "orden_en_lote": row.get("orden_en_lote"),
        "tipo_documento": str(row.get("tipo_documento") or "").strip().upper(),
        "numero_cca": numero_cca,
        "marca": marca,
        "modelo": modelo,
        "serie": serie,
        "id_equipo": id_equipo,
        "ubicacion": ubicacion,
        "cliente": cliente,
        "sucursal": sucursal,
        "tecnico": tecnico,
        "tipo_servicio": tipo_srv,
        "modalidad": _normalizar_modalidad_label(row.get("modalidad")),
        "estatus": est_label,
        "estatus_key": est_key,
        "tiene_pdf": tiene_pdf,
        "creado_at": _fmt_dt_corta(creado_raw) or None,
        "creado_label": _fmt_fecha_corta_mx(creado_raw),
        "firmado_at": _fmt_dt_corta(firmado_raw) or None,
        "firmado_label": _fmt_fecha_corta_mx(firmado_raw) if firmado_raw else "Sin firmar",
        "fecha_servicio": res_f["fecha_servicio"],
        "fecha_servicio_corta": res_f["fecha_servicio_corta"],
        "fecha_conclusion": res_f["fecha_conclusion"],
        "fecha_conclusion_fecha": res_f["fecha_conclusion_fecha"],
        "fecha_conclusion_corta": res_f["fecha_conclusion_corta"],
        "diferencia_dias_firma": res_f["diferencia_dias_firma"],
        "fecha_servicio_origen": res_f["fecha_servicio_origen"],
        "fecha_servicio_ajustada_por": res_f["fecha_servicio_ajustada_por"],
        "fecha_servicio_ajustada_at": res_f["fecha_servicio_ajustada_at"],
        "fecha_servicio_motivo_ajuste": res_f["fecha_servicio_motivo_ajuste"],
        "tooltip_doble_fecha": res_f["tooltip_doble_fecha"],
        "delta_dias_label": (
            f"+{res_f['diferencia_dias_firma']}d"
            if (res_f["diferencia_dias_firma"] is not None and res_f["diferencia_dias_firma"] > 0)
            else _delta_dias_label(creado_raw, firmado_raw)
        ),
        "es_entrenamiento": _es_entrenamiento_row(row),
        "cca_revisado": cca_rev,
        "cca_revisado_at": cca_rev_at,
        "cca_revisado_por": cca_rev_por or None,
        "cca_revisado_nota": cca_rev_nota,
        "_sort_dt": parsear_timestamp_mexico_naive(serv_raw) or parsear_timestamp_mexico_naive(creado_raw) or datetime(2000, 1, 1),
    }


def construir_dashboard_cca_payload(
    rows_raw: Iterable[Mapping[str, Any]],
    *,
    tecnico: str = "",
    servicio: str = "",
    estatus_os: str = "",
    estado_cca: str = "todos",
    q: str = "",
    es_entrenamiento: bool = False,
    page: int = 1,
    limit: int = 50,
) -> dict[str, Any]:
    """
    Construye el payload unificado para GET /api/dashboard-cca y modo BD directa.
    Agrupa por `id_lote`, filtra exclusivamente órdenes CCA, expone todos los
    técnicos y calcula KPIs y paginación limpia.
    """
    want_ent = bool(es_entrenamiento)
    lote_raw_counts: dict[str, int] = {}
    cca_rows_all: list[dict[str, Any]] = []
    seen_folios: set[str] = set()
    entrenamiento_cca_count = 0

    for raw in rows_raw or []:
        if not isinstance(raw, Mapping):
            continue
        folio = str(raw.get("folio") or raw.get("folio_os") or "").strip()
        if not folio:
            continue
        fk = folio.upper()
        if fk in seen_folios:
            continue
        est_key, _ = _norm_estatus_os(
            raw.get("estado"),
            raw.get("estatus"),
            pendiente_firma=_as_bool(raw.get("pendiente_firma")),
        )
        if est_key == "eliminada":
            continue
        is_ent_row = _es_entrenamiento_row(raw)
        if is_ent_row != want_ent:
            if is_ent_row and not want_ent and es_orden_cca(raw):
                entrenamiento_cca_count += 1
            continue
        if is_ent_row and want_ent and es_orden_cca(raw):
            entrenamiento_cca_count += 1
        seen_folios.add(fk)

        lote_id = str(raw.get("id_lote") or "").strip()
        if lote_id:
            lote_raw_counts[lote_id] = lote_raw_counts.get(lote_id, 0) + 1

        if not es_orden_cca(raw):
            continue
        cca_rows_all.append(_serializar_orden_cca(raw))

    # Opciones de filtros (todos los técnicos y servicios CCA del periodo)
    tecnicos_opts = sorted({r["tecnico"] for r in cca_rows_all if r["tecnico"] and r["tecnico"] != "Sin asignar"})
    servicios_opts = sorted({r["tipo_servicio"] for r in cca_rows_all if r["tipo_servicio"]})

    # Agrupación por id_lote (conservando lotes mixtos cuando al menos 1 orden es CCA)
    grouped_buckets: dict[str, list[dict[str, Any]]] = {}
    bucket_order: list[str] = []
    for r in cca_rows_all:
        lid = r["id_lote"]
        gkey = f"LOTE::{lid}" if lid else f"OS::{r['folio']}"
        if gkey not in grouped_buckets:
            grouped_buckets[gkey] = []
            bucket_order.append(gkey)
        grouped_buckets[gkey].append(r)

    grupos_base: list[dict[str, Any]] = []
    for gkey in bucket_order:
        det_list = ordenar_folios_lote(grouped_buckets[gkey])
        lid = det_list[0]["id_lote"]
        raw_total = lote_raw_counts.get(lid, len(det_list)) if lid else len(det_list)
        es_lote = bool(lid) and (len(det_list) >= 2 or raw_total >= 2)
        folios_list = [d["folio"] for d in det_list]

        res_lote = formatear_resumen_lote(
            det_list,
            modalidad=det_list[0]["modalidad"],
        )
        if es_lote:
            lbl_r = str(res_lote.get("folios_resumen") or folios_list[0]).strip()
            if "LOTE" not in lbl_r.upper():
                lbl_r = f"LOTE {lbl_r}"
            if raw_total > len(det_list):
                etiqueta_lote = f"{lbl_r} ({len(det_list)} OS CCA)"
            else:
                etiqueta_lote = lbl_r
        else:
            etiqueta_lote = folios_list[0]

        revisadas_count = sum(1 for d in det_list if d["cca_revisado"])
        cca_total = len(det_list)
        cca_completo = cca_total > 0 and revisadas_count == cca_total
        ultimo_rev_dt: Optional[datetime] = None
        ultimo_rev_at: Optional[str] = None
        ultimo_rev_por: Optional[str] = None
        for d in det_list:
            if d["cca_revisado"] and d["cca_revisado_at"]:
                pdt = parsear_timestamp_mexico_naive(d["cca_revisado_at"])
                if ultimo_rev_dt is None or (pdt is not None and pdt > ultimo_rev_dt):
                    ultimo_rev_dt = pdt
                    ultimo_rev_at = d["cca_revisado_at"]
                    ultimo_rev_por = d["cca_revisado_por"]

        # Estatus consolidado del grupo
        keys_st = [d["estatus_key"] for d in det_list]
        if all(k == "cerrado" for k in keys_st):
            grp_st_key, grp_st_lbl = "cerrado", "Cerrado"
        elif any(k == "pendiente_firma" for k in keys_st):
            grp_st_key, grp_st_lbl = "pendiente_firma", "Pendiente Firma"
        elif all(k == "cancelada" for k in keys_st):
            grp_st_key, grp_st_lbl = "cancelada", "Cancelada"
        elif any(k == "cerrado" for k in keys_st) and any(k == "proceso" for k in keys_st):
            cerr_n = sum(1 for k in keys_st if k == "cerrado")
            grp_st_key, grp_st_lbl = "proceso", f"En Proceso ({cerr_n}/{cca_total})"
        else:
            grp_st_key, grp_st_lbl = "proceso", "En Proceso"

        tecs_u = list(dict.fromkeys(d["tecnico"] for d in det_list if d["tecnico"]))
        srvs_u = list(dict.fromkeys(d["tipo_servicio"] for d in det_list if d["tipo_servicio"]))
        clis_u = list(dict.fromkeys(d["cliente"] for d in det_list if d["cliente"]))
        sucs_u = list(dict.fromkeys(d["sucursal"] for d in det_list if d["sucursal"]))

        creados_valid = [d for d in det_list if d["creado_at"]]
        firmados_valid = [d for d in det_list if d["firmado_at"]]
        servs_valid = [d["fecha_servicio"] for d in det_list if d.get("fecha_servicio")]
        creado_g = creados_valid[0]["creado_at"] if creados_valid else None
        creado_lbl_g = creados_valid[0]["creado_label"] if creados_valid else "—"
        firmado_g = firmados_valid[-1]["firmado_at"] if firmados_valid else None
        firmado_lbl_g = firmados_valid[-1]["firmado_label"] if firmados_valid else "Sin firmar"
        serv_g = max(servs_valid) if servs_valid else ""
        adj_det = next((d for d in det_list if d.get("fecha_servicio_ajustada_por")), None)
        res_grp_cca = calcular_resumen_fechas(
            creado_g,
            firmado_g,
            fecha_servicio=serv_g,
            estado=grp_st_lbl,
            pendiente_firma=(grp_st_key == "pendiente_firma"),
            fecha_servicio_ajustada_por=(adj_det or {}).get("fecha_servicio_ajustada_por"),
            fecha_servicio_ajustada_at=(adj_det or {}).get("fecha_servicio_ajustada_at"),
            fecha_servicio_motivo_ajuste=(adj_det or {}).get("fecha_servicio_motivo_ajuste"),
        )

        notas_u = [d["cca_revisado_nota"] for d in det_list if d.get("cca_revisado_nota")]
        ccas_u = [d["numero_cca"] for d in det_list if d.get("numero_cca")]

        for d in det_list:
            d.pop("_sort_dt", None)

        sort_dt = max((parsear_timestamp_mexico_naive(d.get("fecha_servicio") or d["creado_at"]) or datetime(2000, 1, 1)) for d in det_list)

        grupos_base.append(
            {
                "grupo_key": gkey,
                "es_lote": es_lote,
                "lote_id": lid or None,
                "etiqueta_lote": etiqueta_lote,
                "desglose_cca_label": f"{cca_total} OS CCA" if es_lote else "Individual",
                "folios": folios_list,
                "folios_resumen": res_lote["folios_resumen"],
                "numeros_cca": ccas_u,
                "cliente": clis_u[0] if len(clis_u) == 1 else " / ".join(clis_u[:2]),
                "sucursal": sucs_u[0] if sucs_u else "",
                "tecnico": ", ".join(tecs_u) if tecs_u else "Sin asignar",
                "tipo_servicio": srvs_u[0] if len(srvs_u) == 1 else " + ".join(srvs_u[:2]),
                "modalidad": det_list[0]["modalidad"],
                "estatus": grp_st_lbl,
                "estatus_key": grp_st_key,
                "creado_at": creado_g,
                "creado_label": creado_lbl_g,
                "firmado_at": firmado_g,
                "firmado_label": firmado_lbl_g,
                "fecha_servicio": res_grp_cca["fecha_servicio"],
                "fecha_servicio_corta": res_grp_cca["fecha_servicio_corta"],
                "fecha_conclusion": res_grp_cca["fecha_conclusion"],
                "fecha_conclusion_fecha": res_grp_cca["fecha_conclusion_fecha"],
                "fecha_conclusion_corta": res_grp_cca["fecha_conclusion_corta"],
                "diferencia_dias_firma": res_grp_cca["diferencia_dias_firma"],
                "fecha_servicio_ajustada_por": res_grp_cca["fecha_servicio_ajustada_por"],
                "fecha_servicio_ajustada_at": res_grp_cca["fecha_servicio_ajustada_at"],
                "fecha_servicio_motivo_ajuste": res_grp_cca["fecha_servicio_motivo_ajuste"],
                "tooltip_doble_fecha": res_grp_cca["tooltip_doble_fecha"],
                "delta_dias_label": (
                    f"+{res_grp_cca['diferencia_dias_firma']}d"
                    if (res_grp_cca["diferencia_dias_firma"] is not None and res_grp_cca["diferencia_dias_firma"] > 0)
                    else _delta_dias_label(creado_g, firmado_g)
                ),
                "cca_total": cca_total,
                "cca_revisadas_count": revisadas_count,
                "cca_completo": cca_completo,
                "ultimo_revisado_at": ultimo_rev_at,
                "ultimo_revisado_por": ultimo_rev_por,
                "tiene_notas": bool(notas_u),
                "ordenes_detalle": det_list,
                "_sort_dt": sort_dt,
            }
        )

    # Orden más reciente primero
    grupos_base.sort(key=lambda g: g["_sort_dt"], reverse=True)

    # Filtros de Técnico, Servicio, Estatus OS y Buscador q (previos a resumen + tab estado_cca)
    tec_norm = _norm_txt(tecnico)
    srv_norm = _norm_txt(servicio)
    est_norm = _norm_txt(estatus_os)
    q_norm = _norm_txt(q)

    grupos_filtrados_ctx: list[dict[str, Any]] = []
    for g in grupos_base:
        if tec_norm and tec_norm not in ("todos", "todos los tecnicos"):
            if not any(_norm_txt(d["tecnico"]) == tec_norm for d in g["ordenes_detalle"]):
                continue
        if srv_norm and srv_norm not in ("todos", "todos los servicios", "todos los servicios cca"):
            if not any(_norm_txt(d["tipo_servicio"]) == srv_norm for d in g["ordenes_detalle"]):
                continue
        if est_norm and est_norm not in ("todos", "todos los estados", "todos los estados os"):
            if est_norm in ("cerrado", "cerrada") and g["estatus_key"] != "cerrado":
                continue
            elif est_norm in ("en proceso", "proceso") and g["estatus_key"] != "proceso":
                continue
            elif "pendiente" in est_norm and g["estatus_key"] != "pendiente_firma":
                continue
            elif "cancel" in est_norm and g["estatus_key"] != "cancelada":
                continue
        if q_norm:
            haystack_parts = [
                g["etiqueta_lote"],
                g["lote_id"] or "",
                g["cliente"],
                g["sucursal"],
                g["tecnico"],
                g["tipo_servicio"],
            ]
            for d in g["ordenes_detalle"]:
                haystack_parts.extend([
                    d["folio"],
                    d["numero_cca"],
                    d["marca"],
                    d["modelo"],
                    d["serie"],
                    d["id_equipo"],
                    d["ubicacion"],
                    d["cca_revisado_nota"],
                    d["tipo_servicio"],
                    d["tecnico"],
                ])
            haystack = _norm_txt(" ".join(str(x or "") for x in haystack_parts))
            if q_norm not in haystack:
                continue
        grupos_filtrados_ctx.append(g)

    # Resumen KPI sobre los grupos que cumplen filtros operativos
    all_det_ctx = [d for g in grupos_filtrados_ctx for d in g["ordenes_detalle"]]
    total_os_cca = len(all_det_ctx)
    revisadas_cca = sum(1 for d in all_det_ctx if d["cca_revisado"])
    pendientes_cca = total_os_cca - revisadas_cca
    en_proceso_sin_firmar = sum(
        1 for d in all_det_ctx if d["estatus_key"] in ("proceso", "pendiente_firma")
    )
    pct_revisadas = round((revisadas_cca / total_os_cca) * 100.0, 1) if total_os_cca > 0 else 0.0

    # Filtro final de pestaña estado_cca (todos | pendientes | revisadas)
    estado_cca_norm = _norm_txt(estado_cca) or "todos"
    grupos_visibles: list[dict[str, Any]] = []
    for g in grupos_filtrados_ctx:
        if estado_cca_norm in ("pendientes", "pendiente"):
            if g["cca_revisadas_count"] >= g["cca_total"]:
                continue
        elif estado_cca_norm in ("revisadas", "revisada", "confirmadas"):
            if not g["cca_completo"]:
                continue
        g_out = dict(g)
        g_out.pop("_sort_dt", None)
        grupos_visibles.append(g_out)

    # Paginación limpia
    page_eff = max(1, int(page or 1))
    limit_eff = max(1, min(int(limit or 50), 500))
    total_items = len(grupos_visibles)
    total_pages = max(1, math.ceil(total_items / limit_eff))
    if page_eff > total_pages:
        page_eff = total_pages
    start_idx = (page_eff - 1) * limit_eff
    items_page = grupos_visibles[start_idx : start_idx + limit_eff]

    return {
        "ok": True,
        "resumen": {
            "total_os_cca": total_os_cca,
            "total_grupos": len(grupos_filtrados_ctx),
            "pendientes_revision_cca": pendientes_cca,
            "revisadas_cca": revisadas_cca,
            "en_proceso_sin_firmar": en_proceso_sin_firmar,
            "porcentaje_revisadas": pct_revisadas,
            "total_entrenamiento": entrenamiento_cca_count,
        },
        "filtros": {
            "tecnicos": tecnicos_opts,
            "servicios": servicios_opts,
        },
        "paginacion": {
            "page": page_eff,
            "limit": limit_eff,
            "total_items": total_items,
            "total_pages": total_pages,
        },
        "items": items_page,
    }


# ── Helpers Sync PostgreSQL (Fallback Escritorio cuando usa BD directa) ───────

def _rango_fechas_periodo(periodo: str) -> tuple[Optional[date], Optional[date]]:
    p = _norm_txt(periodo) or "mes"
    hoy = now_mexico_naive().date()
    if p == "hoy":
        return (hoy, hoy)
    if p in ("semana", "esta semana"):
        return (hoy - timedelta(days=hoy.weekday()), hoy)
    if p in ("mes", "este mes"):
        return (hoy.replace(day=1), hoy)
    return (None, None)


_PG_SYNC_SCHEMA_READY = False


def _asegurar_schema_pg_sync(conn: Any) -> None:
    global _PG_SYNC_SCHEMA_READY
    if _PG_SYNC_SCHEMA_READY:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'ordenes_servicio' AND column_name = 'cca_revisado'
                    ),
                    EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'cat_tecnicos' AND column_name = 'acceso_dashboard_cca'
                    )
                """
            )
            chk = cur.fetchone()
            if chk and bool(chk[0]) and bool(chk[1]):
                _PG_SYNC_SCHEMA_READY = True
                return
    except Exception:
        pass

    prev_auto = bool(getattr(conn, "autocommit", False))
    tx_status = getattr(getattr(conn, "info", None), "transaction_status", None)
    # Solo cambiar autocommit si no existe una transacción abierta (status == 0 IDLE)
    if not prev_auto and tx_status == 0:
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                for stmt in DDL_DASHBOARD_CCA_PG:
                    try:
                        cur.execute(stmt)
                    except Exception as exc_s:
                        logger.debug("[DashboardCCA PG DDL] Omitido: %s", exc_s)
            _PG_SYNC_SCHEMA_READY = True
            return
        finally:
            try:
                conn.autocommit = prev_auto
            except Exception:
                pass

    with conn.cursor() as cur:
        for stmt in DDL_DASHBOARD_CCA_PG:
            try:
                if not prev_auto:
                    cur.execute("SAVEPOINT sp_cca_ddl")
                cur.execute(stmt)
                if not prev_auto:
                    cur.execute("RELEASE SAVEPOINT sp_cca_ddl")
            except Exception as exc_s:
                logger.debug("[DashboardCCA PG DDL] Omitido: %s", exc_s)
                if not prev_auto:
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_cca_ddl")
                    except Exception:
                        pass
    if not prev_auto and tx_status == 0:
        try:
            conn.commit()
        except Exception:
            pass
    _PG_SYNC_SCHEMA_READY = True


def consultar_dashboard_cca_pg(
    conn: Any,
    *,
    periodo: str = "mes",
    campo_fecha: str = "servicio",
    tecnico: str = "",
    servicio: str = "",
    estatus_os: str = "",
    estado_cca: str = "todos",
    es_entrenamiento: bool = False,
    q: str = "",
    page: int = 1,
    limit: int = 50,
) -> dict[str, Any]:
    """Consulta directa síncrona en PostgreSQL para modo con `.env`."""
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    desde_dt, hasta_dt = _rango_fechas_periodo(periodo)
    crit = normalizar_criterio_fecha(campo_fecha)

    where_parts = [
        "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
        "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
    ]
    if es_entrenamiento:
        where_parts.append("(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR LEFT(UPPER(TRIM(COALESCE(os.folio_os, ''))), 4) = 'ENT-')")
    else:
        where_parts.append("(COALESCE(os.es_entrenamiento, FALSE) = FALSE AND LEFT(UPPER(TRIM(COALESCE(os.folio_os, ''))), 4) <> 'ENT-')")

    params: list[Any] = []
    if desde_dt is not None and hasta_dt is not None:
        if crit == "servicio":
            where_parts.append("(COALESCE(os.fecha_servicio, os.fecha::date) >= %s AND COALESCE(os.fecha_servicio, os.fecha::date) <= %s)")
            params.extend([desde_dt, hasta_dt])
        elif crit == "firmado":
            where_parts.append("(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date >= %s AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= %s)")
            params.extend([desde_dt, hasta_dt])
        else:
            where_parts.append(
                "((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= %s AND os.creado_formato_at::date <= %s) "
                "OR (os.creado_formato_at IS NULL AND os.fecha::date >= %s AND os.fecha::date <= %s))"
            )
            params.extend([desde_dt, hasta_dt, desde_dt, hasta_dt])

    where_sql = "WHERE " + " AND ".join(where_parts)
    sql = f"""
        SELECT sub.*
        FROM (
            SELECT DISTINCT ON (os.folio_os)
                os.id,
                os.folio_os,
                os.id_lote,
                os.orden_en_lote,
                os.tipo_documento,
                os.modalidad,
                os.estado,
                COALESCE(os.estatus, os.estado) AS estatus,
                COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico,
                COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS cliente,
                COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), NULLIF(TRIM(cs.direccion), ''), '') AS sucursal,
                COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
                COALESCE(os.marca, '') AS marca,
                COALESCE(os.modelo, '') AS modelo,
                COALESCE(os.ns, '') AS serie,
                COALESCE(os.id_equipo, '') AS id_equipo,
                COALESCE(os.ubicacion, '') AS ubicacion,
                COALESCE(os.numero_cca, '') AS numero_cca,
                os.datos_tecnicos_json,
                os.fecha::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
                os.firmado_at::text AS firmado_at,
                (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                 OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL
                 OR COALESCE(TRIM(os.pdf_path), '') <> '' OR COALESCE(TRIM(os.pdf_url), '') <> '') AS tiene_pdf,
                os.pdf_path,
                os.pdf_url,
                COALESCE(os.cca_revisado, FALSE) AS cca_revisado,
                os.cca_revisado_at::text AS cca_revisado_at,
                COALESCE(os.cca_revisado_por, '') AS cca_revisado_por,
                COALESCE(os.cca_revisado_nota, '') AS cca_revisado_nota
            FROM ordenes_servicio os
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = os.id_cliente
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) cs ON cs.id = os.sucursal_id
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON tc.id = os.id_tecnico
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON ts.id = os.id_tipo_servicio
            {where_sql}
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub.creado_formato_at DESC NULLS LAST, sub.id DESC
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, tuple(params))
        rows = [dict(r) for r in cur.fetchall()]

    return construir_dashboard_cca_payload(
        rows,
        tecnico=tecnico,
        servicio=servicio,
        estatus_os=estatus_os,
        estado_cca=estado_cca,
        q=q,
        es_entrenamiento=es_entrenamiento,
        page=page,
        limit=limit,
    )


def revisar_folio_cca_pg(
    conn: Any,
    *,
    folio: str,
    revisado: bool,
    usuario_nombre: str,
    nota: Optional[str] = None,
) -> dict[str, Any]:
    """Actualiza confirmación CCA de 1 folio en PostgreSQL respetando NEVER-WIPE."""
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    clean_folio = str(folio or "").strip()
    now_mx = now_mexico_naive() if revisado else None
    por_nom = str(usuario_nombre or "").strip() if revisado else None
    nota_clean = str(nota).strip() if nota is not None else None

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        if revisado:
            if nota_clean is not None:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = %s,
                        cca_revisado_por = %s,
                        cca_revisado_nota = %s
                    WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                    RETURNING folio_os, cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                              cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                    """,
                    (now_mx, por_nom, nota_clean, clean_folio),
                )
            else:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = %s,
                        cca_revisado_por = %s
                    WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                    RETURNING folio_os, cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                              cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                    """,
                    (now_mx, por_nom, clean_folio),
                )
        else:
            if nota_clean is not None:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL,
                        cca_revisado_nota = %s
                    WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                    RETURNING folio_os, cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                              cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                    """,
                    (nota_clean, clean_folio),
                )
            else:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL
                    WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                    RETURNING folio_os, cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                              cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                    """,
                    (clean_folio,),
                )
        updated = cur.fetchone()
    conn.commit()
    if not updated:
        raise ValueError(f"Orden '{clean_folio}' no encontrada.")
    rd = dict(updated)
    return {
        "ok": True,
        "folio": rd.get("folio_os") or clean_folio,
        "cca_revisado": bool(rd.get("cca_revisado")),
        "cca_revisado_at": _fmt_dt_corta(rd.get("cca_revisado_at")) if rd.get("cca_revisado") else None,
        "cca_revisado_por": rd.get("cca_revisado_por"),
        "cca_revisado_nota": rd.get("cca_revisado_nota") or "",
    }


def revisar_lote_cca_pg(
    conn: Any,
    *,
    folios: Iterable[str],
    revisado: bool,
    usuario_nombre: str,
    nota: Optional[str] = None,
) -> dict[str, Any]:
    """Actualiza atómicamente todos los folios CCA de un lote en PostgreSQL."""
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    clean_folios = [str(f or "").strip().upper() for f in (folios or []) if str(f or "").strip()]
    if not clean_folios:
        raise ValueError("Debes indicar al menos un folio del lote.")

    now_mx = now_mexico_naive() if revisado else None
    por_nom = str(usuario_nombre or "").strip() if revisado else None
    nota_clean = str(nota).strip() if nota is not None else None

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        if revisado:
            if nota_clean is not None:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = %s,
                        cca_revisado_por = %s,
                        cca_revisado_nota = %s
                    WHERE UPPER(TRIM(folio_os)) = ANY(%s)
                    RETURNING folio_os
                    """,
                    (now_mx, por_nom, nota_clean, clean_folios),
                )
            else:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = %s,
                        cca_revisado_por = %s
                    WHERE UPPER(TRIM(folio_os)) = ANY(%s)
                    RETURNING folio_os
                    """,
                    (now_mx, por_nom, clean_folios),
                )
        else:
            if nota_clean is not None:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL,
                        cca_revisado_nota = %s
                    WHERE UPPER(TRIM(folio_os)) = ANY(%s)
                    RETURNING folio_os
                    """,
                    (nota_clean, clean_folios),
                )
            else:
                cur.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL
                    WHERE UPPER(TRIM(folio_os)) = ANY(%s)
                    RETURNING folio_os
                    """,
                    (clean_folios,),
                )
        updated = [str(r["folio_os"]) for r in cur.fetchall() if r and r.get("folio_os")]
    conn.commit()
    return {
        "ok": True,
        "revisado": bool(revisado),
        "folios_actualizados": updated,
        "total_actualizados": len(updated),
        "cca_revisado_at": _fmt_dt_corta(now_mx) if revisado else None,
        "cca_revisado_por": por_nom if revisado else None,
        "cca_revisado_nota": nota_clean if nota_clean is not None else None,
    }
