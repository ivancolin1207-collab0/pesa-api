# -*- coding: utf-8 -*-
"""
dashboard_vendedores_service.py — Lógica headless compartida del flujo
"Vendedor Solicitante" y módulo "Dashboard Vendedores".

REGLA ESTRICTA DE CONFIDENCIALIDAD INTERNA:
  - `vendedor_solicitante` es únicamente para seguimiento interno y estadísticas.
  - JAMÁS debe inyectarse en `datos_tecnicos_json`, en generadores PDF ni en
    correos enviados a clientes.

Sin dependencias de PyQt6 (100% compatible con Linux / Render).
"""
from __future__ import annotations

import io
import json
import logging
import re
from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Optional

from services.control_recepcion_service import (
    DDL_CONTROL_RECEPCION_PG,
    _norm_txt,
    calcular_resumen_fechas,
    es_admin,
    es_logistica,
    es_recepcion,
    normalizar_criterio_fecha,
    normalizar_factura_estatus,
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.file_naming import extraer_cca_anotado
from services.lote_format import DOC_PREFIX_ORDER, extraer_prefijo_folio, formatear_resumen_lote, ordenar_folios_lote

logger = logging.getLogger(__name__)

# ── Catálogo Oficial de Vendedores Solicitantes ───────────────────────────────
VENDEDOR_DEFAULT = "Iván Colín"
VENDEDORES_OFICIALES: tuple[tuple[str, int], ...] = (
    ("César Colín", 1),
    ("Iván Colín", 2),
    ("Jessica Colín", 3),
    ("Dulce Arias", 4),
)
VENDEDORES_NOMBRES: list[str] = [n for n, _ in VENDEDORES_OFICIALES]
_VENDEDORES_ORDEN_MAP: dict[str, int] = {n: idx for n, idx in VENDEDORES_OFICIALES}

_VENDEDORES_USERNAMES_MAP: dict[str, str] = {
    "ivancolin1207": "Iván Colín",
    "ivan.colin": "Iván Colín",
    "ivan.arias": "Iván Colín",
    "cesar.colin": "César Colín",
    "cesar.aviles": "César Colín",
    "jessica.colin": "Jessica Colín",
    "dulce.arias": "Dulce Arias",
}

_MESES_ES = (
    "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)


def _norm_vendor_tokens(val: Any) -> tuple[str, set[str]]:
    s = _norm_txt(val)
    if not s:
        return "", set()
    toks = {t for t in re.split(r"[^a-z0-9]+", s) if t}
    return s, toks


def normalizar_vendedor_solicitante(
    raw: Any,
    *,
    default: Optional[str] = VENDEDOR_DEFAULT,
) -> Optional[str]:
    """
    Normaliza cualquier variante/alias/sin acentos hacia los 4 nombres oficiales:
      - 'César Colín' (Cesar Colin, etc.)
      - 'Iván Colín'  (Ivan Colin, Iván Arias, Ivan Arias, ivancolin1207, etc.)
      - 'Jessica Colín' (Jessica Colin, Jessica Isabel Colín Arias, etc.)
      - 'Dulce Arias' (Dulce Maria Arias Rivera, etc.)
    Si está vacío o es placeholder, retorna `default`.
    """
    s, toks = _norm_vendor_tokens(raw)
    if not s or "selecciona" in s or s in ("none", "null", "n/a", "-", "—", "sin asignar"):
        return default

    if s in _VENDEDORES_USERNAMES_MAP:
        return _VENDEDORES_USERNAMES_MAP[s]

    if "ivan" in toks and ("colin" in toks or "arias" in toks):
        return "Iván Colín"
    if "cesar" in toks and "colin" in toks and "ivan" not in toks:
        return "César Colín"
    if "jessica" in toks and ("colin" in toks or "arias" in toks):
        return "Jessica Colín"
    if "dulce" in toks and "arias" in toks:
        return "Dulce Arias"

    clean = str(raw).strip()
    return clean if clean else default


def _extraer_candidatos_usuario(user_o_dict: Any) -> tuple[list[str], list[str]]:
    names: list[str] = []
    users: list[str] = []
    if not user_o_dict:
        return names, users
    if isinstance(user_o_dict, Mapping):
        for k in ("nombre_completo", "nombre", "full_name"):
            v = user_o_dict.get(k)
            if v:
                names.append(str(v))
        for k in ("username", "usuario"):
            v = user_o_dict.get(k)
            if v:
                users.append(str(v))
    elif isinstance(user_o_dict, str):
        names.append(user_o_dict)
        users.append(user_o_dict)
    else:
        for k in ("nombre_completo", "nombre", "full_name"):
            v = getattr(user_o_dict, k, None)
            if v:
                names.append(str(v))
        for k in ("username", "usuario"):
            v = getattr(user_o_dict, k, None)
            if v:
                users.append(str(v))
    return names, users


def resolver_vendedor_para_usuario(
    user_o_dict: Any,
    *,
    default: str = VENDEDOR_DEFAULT,
) -> str:
    """
    Devuelve el vendedor oficial coincidente con el usuario logueado o `default` ('Iván Colín').
    Útil para preselección inteligente en Generar Formatos.
    """
    names, users = _extraer_candidatos_usuario(user_o_dict)
    for cand in (*users, *names):
        res = normalizar_vendedor_solicitante(cand, default=None)
        if res in _VENDEDORES_ORDEN_MAP:
            return res
    return default


def es_vendedor_oficial(user_o_dict: Any) -> bool:
    """True únicamente si el usuario corresponde a uno de los 4 vendedores solicitantes oficiales."""
    if not user_o_dict:
        return False
    names, users = _extraer_candidatos_usuario(user_o_dict)
    for cand in (*users, *names):
        res = normalizar_vendedor_solicitante(cand, default=None)
        if res in _VENDEDORES_ORDEN_MAP:
            return True
    return False


def puede_acceder_dashboard_vendedores(user_o_session: Any) -> bool:
    """
    RBAC estricto de Dashboard Vendedores:
      - Permitido para ADMIN, RECEPCION, LOGISTICA o usuarios vinculados a
        los 4 vendedores oficiales (César Colín, Iván Colín, Jessica Colín, Dulce Arias).
      - También honra el flag explícito `tiene_acceso_dashboard_vendedores` /
        `acceso_dashboard_vendedores`.
      - Bloqueado (HTTP 403 / oculto en sidebar) para técnicos operativos ajenos a ventas.
    """
    if not user_o_session:
        return False
    if es_admin(user_o_session) or es_recepcion(user_o_session) or es_logistica(user_o_session):
        return True
    if es_vendedor_oficial(user_o_session):
        return True
    if isinstance(user_o_session, Mapping):
        for k in ("tiene_acceso_dashboard_vendedores", "acceso_dashboard_vendedores"):
            val = user_o_session.get(k)
            if val is True or str(val).strip().lower() in ("1", "true", "t", "yes"):
                return True
    else:
        for k in ("_tiene_acceso_dashboard_vendedores", "tiene_acceso_dashboard_vendedores", "acceso_dashboard_vendedores"):
            if bool(getattr(user_o_session, k, False)):
                return True
    return False


# ── Migraciones Idempotentes PostgreSQL y SQLite ──────────────────────────────
DDL_VENDEDORES_PG: tuple[str, ...] = (
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS vendedor_solicitante TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_vendedor ON ordenes_servicio(vendedor_solicitante)",
    """
    CREATE TABLE IF NOT EXISTS vendedores_solicitantes (
        id     SERIAL PRIMARY KEY,
        nombre TEXT UNIQUE NOT NULL,
        activo BOOLEAN NOT NULL DEFAULT TRUE,
        orden  INTEGER DEFAULT 0
    )
    """,
    """
    INSERT INTO vendedores_solicitantes (nombre, activo, orden)
    VALUES
        ('César Colín', TRUE, 1),
        ('Iván Colín', TRUE, 2),
        ('Jessica Colín', TRUE, 3),
        ('Dulce Arias', TRUE, 4)
    ON CONFLICT (nombre) DO UPDATE
        SET activo = TRUE,
            orden = EXCLUDED.orden
    """,
    """
    UPDATE vendedores_solicitantes
    SET activo = FALSE
    WHERE LOWER(TRIM(nombre)) IN ('ivan arias', 'iván arias')
    """,
    """
    UPDATE ordenes_servicio
    SET vendedor_solicitante = 'Iván Colín'
    WHERE vendedor_solicitante IS NULL
       OR TRIM(vendedor_solicitante) = ''
       OR LOWER(TRIM(vendedor_solicitante)) IN (
           'ivan colin', 'iván colín', 'ivan colín', 'iván colin',
           'ivan arias', 'iván arias', 'ivancolin', 'ivancolin1207'
       )
    """,
    """
    UPDATE ordenes_servicio
    SET vendedor_solicitante = 'César Colín'
    WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('cesar colin', 'césar colin', 'cesar colín')
    """,
    """
    UPDATE ordenes_servicio
    SET vendedor_solicitante = 'Jessica Colín'
    WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('jessica colin', 'jessica colín', 'jessica arias')
    """,
    """
    UPDATE ordenes_servicio
    SET vendedor_solicitante = 'Dulce Arias'
    WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('dulce arias', 'dulce maria arias', 'dulce maria arias rivera')
    """,
)


def asegurar_schema_vendedores_sqlite(conn: Any) -> None:
    """Migración idempotente + catálogo y backfill para SQLite."""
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
            _ensure_col(tbl_ord, "vendedor_solicitante", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio", "TEXT")
            _ensure_col(tbl_ord, "fecha_conclusion", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_origen", "TEXT DEFAULT 'AUTO'")
            _ensure_col(tbl_ord, "fecha_servicio_ajustada_por", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_ajustada_at", "TEXT")
            _ensure_col(tbl_ord, "fecha_servicio_motivo_ajuste", "TEXT")
            cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl_ord}_vendedor ON {tbl_ord}(vendedor_solicitante)")
            cur.execute(
                f"""
                UPDATE {tbl_ord}
                SET vendedor_solicitante = 'Iván Colín'
                WHERE vendedor_solicitante IS NULL
                   OR TRIM(vendedor_solicitante) = ''
                   OR LOWER(TRIM(vendedor_solicitante)) IN (
                       'ivan colin', 'iván colín', 'ivan colín', 'iván colin',
                       'ivan arias', 'iván arias', 'ivancolin', 'ivancolin1207'
                   )
                """
            )
            cur.execute(
                f"UPDATE {tbl_ord} SET vendedor_solicitante = 'César Colín' "
                "WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('cesar colin', 'césar colin', 'cesar colín')"
            )
            cur.execute(
                f"UPDATE {tbl_ord} SET vendedor_solicitante = 'Jessica Colín' "
                "WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('jessica colin', 'jessica colín', 'jessica arias')"
            )
            cur.execute(
                f"UPDATE {tbl_ord} SET vendedor_solicitante = 'Dulce Arias' "
                "WHERE LOWER(TRIM(COALESCE(vendedor_solicitante, ''))) IN ('dulce arias', 'dulce maria arias', 'dulce maria arias rivera')"
            )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS vendedores_solicitantes (
            id     INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT UNIQUE NOT NULL,
            activo INTEGER NOT NULL DEFAULT 1,
            orden  INTEGER DEFAULT 0
        )
        """
    )
    for nom, ord_n in VENDEDORES_OFICIALES:
        cur.execute(
            """
            INSERT INTO vendedores_solicitantes (nombre, activo, orden)
            VALUES (?, 1, ?)
            ON CONFLICT(nombre) DO UPDATE SET activo = 1, orden = excluded.orden
            """,
            (nom, ord_n),
        )
    try:
        conn.commit()
    except Exception:
        pass


# ── Helpers de Fechas y Estado ────────────────────────────────────────────────

def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    return str(v).strip().lower() in ("1", "true", "t", "yes", "si", "sí")


def _parse_dt(val: Any) -> Optional[datetime]:
    return parsear_timestamp_mexico_naive(val)


def _fmt_dt_corta(raw: Any) -> str:
    dt = _parse_dt(raw)
    return dt.strftime("%Y-%m-%d %H:%M") if dt is not None else ""


def _fmt_fecha_corta_mx(raw: Any) -> str:
    dt = _parse_dt(raw)
    if dt is None:
        return "—"
    return f"{dt.day:02d}-{_MESES_ES[dt.month - 1]} {dt.strftime('%H:%M')}"


def _fmt_dia_label(dia_iso: str) -> str:
    try:
        d = date.fromisoformat(dia_iso[:10])
        return f"{d.day:02d}-{_MESES_ES[d.month - 1]} · {d.isoformat()}"
    except Exception:
        return dia_iso or "Sin fecha"


def _norm_estatus_os(raw_estado: Any, raw_estatus: Any, *, pendiente_firma: bool = False) -> tuple[str, str]:
    est = _norm_txt(raw_estado).upper()
    est2 = _norm_txt(raw_estatus).upper()
    if est.startswith("ELIMIN") or est2.startswith("ELIMIN"):
        return ("eliminada", "Eliminada")
    if "NO_UTILIZADA" in est or "CANCEL" in est or "CANCEL" in est2 or "NO_UTILIZADA" in est2:
        return ("cancelada", "Cancelada")
    if pendiente_firma or "PENDIENTE_FIRMA" in est or "PENDIENTE FIRMA" in est2 or "PENDIENTE_FIRMA" in est2:
        return ("pendiente_firma", "Pendiente Firma")
    cerrados = {
        "CERRADO", "CERRADA", "COMPLETADA", "COMPLETADO",
        "COMPLETADA_DIGITAL", "COMPLETADA_FISICA",
        "FIRMADA", "FIRMADO", "ESCANEADA", "TERMINADA", "FINALIZADA",
    }
    if est in cerrados or est2 in cerrados:
        return ("cerrado", "Cerrado")
    return ("proceso", "En Proceso")


def _normalizar_modalidad_label(raw: Any) -> str:
    s = _norm_txt(raw)
    if "hibrid" in s:
        return "Híbrido"
    if "fisic" in s:
        return "Físico"
    return "Digital"


def _es_entrenamiento_row(row: Mapping[str, Any]) -> bool:
    folio = str(row.get("folio") or row.get("folio_os") or "").strip().upper()
    return _as_bool(row.get("es_entrenamiento")) or folio.startswith("ENT-")


def _parse_datos_tecnicos(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _doc_prefix_canonico(row: Mapping[str, Any], folio: str) -> str:
    td = str(row.get("tipo_documento") or "").strip().upper()
    if td:
        return td
    pref, _, _, _ = extraer_prefijo_folio(folio)
    return pref or "OS"


def _factura_estado(raw_fac: Any) -> tuple[str, bool]:
    s = str(raw_fac or "").strip()
    n = _norm_txt(s)
    if not s or n in ("pendiente", "sin factura", "n/a", "no aplica", "none", "null", "-"):
        return ("Pendiente", False)
    return (s, True)


def _rango_fechas_filtro(periodo: str, desde: str = "", hasta: str = "") -> tuple[Optional[date], Optional[date]]:
    desde_d: Optional[date] = None
    hasta_d: Optional[date] = None
    if desde:
        try:
            desde_d = date.fromisoformat(str(desde).strip()[:10])
        except Exception:
            desde_d = None
    if hasta:
        try:
            hasta_d = date.fromisoformat(str(hasta).strip()[:10])
        except Exception:
            hasta_d = None
    if desde_d is not None or hasta_d is not None:
        return (desde_d, hasta_d)

    p = _norm_txt(periodo) or "mes"
    hoy = now_mexico_naive().date()
    if p == "hoy":
        return (hoy, hoy)
    if p in ("semana", "esta semana"):
        return (hoy - timedelta(days=hoy.weekday()), hoy)
    if p in ("mes", "este mes"):
        return (hoy.replace(day=1), hoy)
    return (None, None)


# ── Construcción del Payload Dashboard Vendedores ─────────────────────────────

def construir_dashboard_vendedores_payload(
    rows: Iterable[Mapping[str, Any]],
    *,
    recepcion_rows: Iterable[Mapping[str, Any]] = (),
    descargas_rows: Iterable[Mapping[str, Any]] = (),
    vendedor: str = "",
    cliente: str = "",
    planta: str = "",
    tipo_documento: str = "",
    servicio: str = "",
    tecnico: str = "",
    estatus: str = "",
    facturacion: str = "todas",
    q: str = "",
    es_entrenamiento: bool = False,
    total_entrenamiento_override: Optional[int] = None,
) -> dict[str, Any]:
    """
    Construye el payload unificado para `GET /api/dashboard-vendedores` y fallback PG:
      - `resumen_por_vendedor`: comparativo de los 4 vendedores en el periodo base.
      - `resumen_activo`: KPIs del vendedor activo (o consolidado si Todos).
      - `filtros`: clientes (+ plantas en cascada), tipos_documento, servicios y tecnicos.
      - `items`: grupos/lotes y órdenes individuales estructurados.
    """
    # Mapas auxiliares de Control de Recepción y Descargas (sin afectar rendimiento)
    recep_by_key: dict[str, str] = {}
    for rr in (recepcion_rows or ()):
        gk = str(rr.get("grupo_key") or "").strip().upper()
        if gk:
            recep_by_key[gk] = str(rr.get("factura_estatus") or "").strip()

    desc_folios: set[str] = set()
    desc_grupos: set[str] = set()
    for dr in (descargas_rows or ()):
        dfol = str(dr.get("folio") or "").strip().upper()
        dgk = str(dr.get("grupo_key") or "").strip().upper()
        if dfol:
            desc_folios.add(dfol)
        if dgk:
            desc_grupos.add(dgk)

    # Deduplicar por folio_os y separar Operación vs Entrenamiento
    seen_folios: set[str] = set()
    ent_count = 0
    raw_items: list[dict[str, Any]] = []

    for r in (rows or ()):
        fol = str(r.get("folio_os") or r.get("folio") or "").strip()
        if not fol or fol.upper() in seen_folios:
            continue
        seen_folios.add(fol.upper())

        st_key, st_lbl = _norm_estatus_os(
            r.get("estado"),
            r.get("estatus"),
            pendiente_firma=_as_bool(r.get("pendiente_firma")),
        )
        if st_key == "eliminada":
            continue

        is_ent = _es_entrenamiento_row(r)
        if is_ent:
            ent_count += 1
        if bool(es_entrenamiento) != is_ent:
            continue

        dt = _parse_datos_tecnicos(r.get("datos_tecnicos_json"))
        vend_nom = normalizar_vendedor_solicitante(r.get("vendedor_solicitante"), default=VENDEDOR_DEFAULT) or VENDEDOR_DEFAULT
        pref = _doc_prefix_canonico(r, fol)
        creado_raw = r.get("creado_formato_at") or r.get("created_at") or r.get("fecha")
        firmado_raw = r.get("fecha_conclusion") or r.get("firmado_at")
        serv_raw = r.get("fecha_servicio") or dt.get("fecha_servicio") or r.get("fecha")
        res_f = calcular_resumen_fechas(
            creado_raw,
            firmado_raw,
            fecha_servicio=serv_raw,
            fecha_conclusion=r.get("fecha_conclusion"),
            estado=st_lbl,
            pendiente_firma=(st_key == "pendiente_firma"),
            fecha_servicio_origen=r.get("fecha_servicio_origen"),
            fecha_servicio_ajustada_por=r.get("fecha_servicio_ajustada_por"),
            fecha_servicio_ajustada_at=r.get("fecha_servicio_ajustada_at"),
            fecha_servicio_motivo_ajuste=r.get("fecha_servicio_motivo_ajuste"),
        )
        creado_dt = _parse_dt(serv_raw) or _parse_dt(creado_raw)
        creado_dia = res_f["fecha_servicio"] or (creado_dt.strftime("%Y-%m-%d") if creado_dt else str(r.get("fecha") or "")[:10])

        cli_nom = str(r.get("cliente") or dt.get("cliente") or "Sin cliente").strip() or "Sin cliente"
        suc_nom = str(r.get("sucursal") or dt.get("sucursal") or "").strip()
        tec_nom = str(r.get("tecnico") or dt.get("tecnico") or "Sin asignar").strip() or "Sin asignar"
        srv_nom = str(r.get("tipo_servicio") or dt.get("tipo_servicio") or pref).strip() or pref
        cca_val = extraer_cca_anotado({**dict(r), **dt})

        lid = str(r.get("id_lote") or "").strip()
        if lid.lower() in ("none", "null", "0"):
            lid = ""
        raw_fac = recep_by_key.get(lid.upper()) if lid else ""
        if not raw_fac:
            raw_fac = recep_by_key.get(fol.upper()) or ""
        fac_txt, fac_ok = _factura_estado(raw_fac)

        fue_desc = (fol.upper() in desc_folios) or (bool(lid) and lid.upper() in desc_grupos) or _as_bool(r.get("pdf_descargado"))
        tiene_pdf = _as_bool(r.get("tiene_pdf")) or _as_bool(r.get("has_pdf")) or _as_bool(r.get("pdf_generado")) or bool(str(r.get("pdf_path") or "").strip())

        raw_items.append(
            {
                "id": r.get("id"),
                "folio": fol,
                "folio_os": fol,
                "id_lote": lid,
                "orden_en_lote": r.get("orden_en_lote"),
                "vendedor_solicitante": vend_nom,
                "tipo_documento": pref,
                "tipo_servicio": srv_nom,
                "cliente": cli_nom,
                "sucursal": suc_nom,
                "tecnico": tec_nom,
                "modalidad": _normalizar_modalidad_label(r.get("modalidad")),
                "estatus": st_lbl,
                "estatus_key": st_key,
                "creado_at": _fmt_dt_corta(creado_raw),
                "creado_label": _fmt_fecha_corta_mx(creado_raw),
                "creado_fecha_dia": creado_dia,
                "firmado_at": _fmt_dt_corta(firmado_raw),
                "firmado_label": _fmt_fecha_corta_mx(firmado_raw) if firmado_raw else "Sin firmar",
                "fecha_servicio": res_f["fecha_servicio"],
                "fecha_servicio_corta": res_f["fecha_servicio_corta"],
                "fecha_conclusion": res_f["fecha_conclusion"],
                "fecha_conclusion_fecha": res_f["fecha_conclusion_fecha"],
                "fecha_conclusion_corta": res_f["fecha_conclusion_corta"],
                "diferencia_dias_firma": res_f["diferencia_dias_firma"],
                "fecha_servicio_ajustada_por": res_f["fecha_servicio_ajustada_por"],
                "fecha_servicio_ajustada_at": res_f["fecha_servicio_ajustada_at"],
                "fecha_servicio_motivo_ajuste": res_f["fecha_servicio_motivo_ajuste"],
                "tooltip_doble_fecha": res_f["tooltip_doble_fecha"],
                "marca": str(r.get("marca") or dt.get("marca") or "").strip(),
                "modelo": str(r.get("modelo") or dt.get("modelo") or "").strip(),
                "serie": str(r.get("serie") or r.get("ns") or dt.get("serie") or "").strip(),
                "id_equipo": str(r.get("id_equipo") or dt.get("id_indicador") or "").strip(),
                "numero_cca": cca_val,
                "factura": fac_txt,
                "facturada": fac_ok,
                "fue_descargado": fue_desc,
                "tiene_pdf": tiene_pdf,
                "_sort_dt": creado_dt or datetime(2000, 1, 1),
            }
        )

    # Agrupar por lote cuando compartan id_lote (manteniendo cada orden en ordenes_detalle)
    grouped_map: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
    for it in raw_items:
        gkey = it["id_lote"] or it["folio"]
        grouped_map.setdefault(gkey, []).append(it)

    grupos_all: list[dict[str, Any]] = []
    for gkey, mems in grouped_map.items():
        mems_ord = ordenar_folios_lote(mems)
        lid = str(mems_ord[0].get("id_lote") or "").strip()
        es_lote = bool(lid) and len(mems_ord) > 1
        # Nota: un lote con 1 solo folio residual sigue mostrando etiqueta si tiene id_lote solo si >1
        res_lote = formatear_resumen_lote(mems_ord, modalidad=mems_ord[0]["modalidad"])
        es_mixto = bool(es_lote and res_lote.get("es_lote_mixto"))
        etiqueta_lote = res_lote["folios_resumen"] if es_lote else mems_ord[0]["folio"]

        vends_u: list[str] = []
        for m in mems_ord:
            if m["vendedor_solicitante"] not in vends_u:
                vends_u.append(m["vendedor_solicitante"])
        vendedor_grp = vends_u[0] if vends_u else VENDEDOR_DEFAULT

        clis_u = list(dict.fromkeys(m["cliente"] for m in mems_ord if m["cliente"]))
        sucs_u = list(dict.fromkeys(m["sucursal"] for m in mems_ord if m["sucursal"]))
        tecs_u = list(dict.fromkeys(m["tecnico"] for m in mems_ord if m["tecnico"]))
        srvs_u = list(dict.fromkeys(m["tipo_servicio"] for m in mems_ord if m["tipo_servicio"]))
        tipos_u = list(dict.fromkeys(m["tipo_documento"] for m in mems_ord if m["tipo_documento"]))

        st_keys = {m["estatus_key"] for m in mems_ord}
        if st_keys == {"cerrado"}:
            grp_st_key, grp_st_lbl = "cerrado", "Cerrado"
        elif st_keys == {"cancelada"}:
            grp_st_key, grp_st_lbl = "cancelada", "Cancelada"
        elif "cerrado" in st_keys:
            cerr_n = sum(1 for m in mems_ord if m["estatus_key"] == "cerrado")
            grp_st_key, grp_st_lbl = "proceso", f"Parcial ({cerr_n}/{len(mems_ord)})"
        elif "pendiente_firma" in st_keys:
            grp_st_key, grp_st_lbl = "pendiente_firma", "Pendiente Firma"
        else:
            grp_st_key, grp_st_lbl = "proceso", "En Proceso"

        # Facturación y descarga de lote
        fac_txt, fac_ok = _factura_estado(recep_by_key.get(gkey.upper()) or "")
        if not fac_ok:
            for m in mems_ord:
                if m["facturada"]:
                    fac_txt, fac_ok = m["factura"], True
                    break
        fue_desc_grp = (gkey.upper() in desc_grupos) or any(m["fue_descargado"] for m in mems_ord)
        tiene_pdf_grp = any(m["tiene_pdf"] for m in mems_ord)

        creado_vals = [m["creado_at"] for m in mems_ord if m.get("creado_at")]
        creado_g = min(creado_vals) if creado_vals else ""
        creado_lbl_g = _fmt_fecha_corta_mx(creado_g)
        creado_dia_g = max((m["creado_fecha_dia"] for m in mems_ord if m.get("creado_fecha_dia")), default="")
        firmado_vals = [m["firmado_at"] for m in mems_ord if m.get("firmado_at")]
        firmado_g = max(firmado_vals) if firmado_vals else ""
        firmado_lbl_g = _fmt_fecha_corta_mx(firmado_g) if firmado_g else "Sin firmar"
        serv_vals = [m["fecha_servicio"] for m in mems_ord if m.get("fecha_servicio")]
        serv_g = max(serv_vals) if serv_vals else ""
        adj_m = next((m for m in mems_ord if m.get("fecha_servicio_ajustada_por")), None)
        res_grp_v = calcular_resumen_fechas(
            creado_g,
            firmado_g,
            fecha_servicio=serv_g,
            estado=grp_st_lbl,
            pendiente_firma=(grp_st_key == "pendiente_firma"),
            fecha_servicio_ajustada_por=(adj_m or {}).get("fecha_servicio_ajustada_por"),
            fecha_servicio_ajustada_at=(adj_m or {}).get("fecha_servicio_ajustada_at"),
            fecha_servicio_motivo_ajuste=(adj_m or {}).get("fecha_servicio_motivo_ajuste"),
        )

        sort_dt = max((m["_sort_dt"] for m in mems_ord), default=datetime(2000, 1, 1))
        for m in mems_ord:
            m.pop("_sort_dt", None)

        tipo_doc_main = "MIXTO" if (es_mixto or len(tipos_u) > 1) else (tipos_u[0] if tipos_u else "OS")
        desglose_tipos = res_lote.get("desglose_tipos") or (
            f"{len(mems_ord)} {tipo_doc_main}" if es_lote else tipo_doc_main
        )

        grupos_all.append(
            {
                "grupo_key": gkey,
                "id_lote": lid or None,
                "es_lote": es_lote,
                "es_lote_mixto": es_mixto,
                "etiqueta_lote": etiqueta_lote,
                "folios": [m["folio"] for m in mems_ord],
                "cantidad_formatos": len(mems_ord),
                "vendedor_solicitante": vendedor_grp,
                "vendedores_presentes": vends_u,
                "tipo_documento": tipo_doc_main,
                "tipos_documento_list": tipos_u,
                "desglose_tipos": desglose_tipos,
                "tipo_servicio": srvs_u[0] if len(srvs_u) == 1 else " + ".join(srvs_u[:3]),
                "cliente": clis_u[0] if len(clis_u) == 1 else " / ".join(clis_u[:2]),
                "sucursal": sucs_u[0] if sucs_u else "",
                "tecnico": ", ".join(tecs_u) if tecs_u else "Sin asignar",
                "modalidad": mems_ord[0]["modalidad"],
                "estatus": grp_st_lbl,
                "estatus_key": grp_st_key,
                "creado_at": creado_g,
                "creado_label": creado_lbl_g,
                "creado_fecha_dia": creado_dia_g,
                "creado_fecha_dia_label": _fmt_dia_label(creado_dia_g),
                "firmado_at": firmado_g,
                "firmado_label": firmado_lbl_g,
                "fecha_servicio": res_grp_v["fecha_servicio"],
                "fecha_servicio_corta": res_grp_v["fecha_servicio_corta"],
                "fecha_conclusion": res_grp_v["fecha_conclusion"],
                "fecha_conclusion_fecha": res_grp_v["fecha_conclusion_fecha"],
                "fecha_conclusion_corta": res_grp_v["fecha_conclusion_corta"],
                "diferencia_dias_firma": res_grp_v["diferencia_dias_firma"],
                "fecha_servicio_ajustada_por": res_grp_v["fecha_servicio_ajustada_por"],
                "fecha_servicio_ajustada_at": res_grp_v["fecha_servicio_ajustada_at"],
                "fecha_servicio_motivo_ajuste": res_grp_v["fecha_servicio_motivo_ajuste"],
                "tooltip_doble_fecha": res_grp_v["tooltip_doble_fecha"],
                "factura": fac_txt,
                "facturada": fac_ok,
                "fue_descargado": fue_desc_grp,
                "tiene_pdf": tiene_pdf_grp,
                "ordenes_detalle": mems_ord,
                "_sort_dt": sort_dt,
            }
        )

    grupos_all.sort(key=lambda g: g["_sort_dt"], reverse=True)

    # 1) Resumen comparativo por los 4 vendedores en el periodo base
    resumen_por_vendedor: list[dict[str, Any]] = []
    for v_nom in VENDEDORES_NOMBRES:
        v_orders = [it for it in raw_items if it["vendedor_solicitante"] == v_nom]
        v_groups = [
            g for g in grupos_all
            if any(d["vendedor_solicitante"] == v_nom for d in g["ordenes_detalle"])
        ]
        tot_fmt = len(v_orders)
        cerr = sum(1 for it in v_orders if it["estatus_key"] == "cerrado")
        proc = sum(1 for it in v_orders if it["estatus_key"] in ("proceso", "pendiente_firma"))
        pct = round((cerr / tot_fmt) * 100.0, 1) if tot_fmt > 0 else 0.0
        clis_dist = len({it["cliente"] for it in v_orders if it.get("cliente") and it["cliente"] != "Sin cliente"})
        fac_si = sum(1 for it in v_orders if it["facturada"])
        fac_no = tot_fmt - fac_si
        resumen_por_vendedor.append(
            {
                "vendedor": v_nom,
                "total_formatos": tot_fmt,
                "total_grupos_lotes": len(v_groups),
                "cerrados": cerr,
                "en_proceso": proc,
                "pct_cerrados": pct,
                "clientes_distintos": clis_dist,
                "facturados": fac_si,
                "pendientes_factura": fac_no,
            }
        )

    # 2) Scope por vendedor seleccionado para construir filtros en cascada
    vendedor_norm = normalizar_vendedor_solicitante(vendedor, default="") or ""
    if _norm_txt(vendedor) in ("", "todos", "todos los vendedores"):
        vendedor_norm = ""

    if vendedor_norm:
        grupos_vend = [
            g for g in grupos_all
            if any(d["vendedor_solicitante"] == vendedor_norm for d in g["ordenes_detalle"])
        ]
    else:
        grupos_vend = list(grupos_all)

    # Construir filtros en cascada sobre `grupos_vend`
    cli_plantas_map: dict[str, set[str]] = {}
    tipos_doc_set: set[str] = set()
    servicios_set: set[str] = set()
    tecnicos_set: set[str] = set()
    for g in grupos_vend:
        for d in g["ordenes_detalle"]:
            if vendedor_norm and d["vendedor_solicitante"] != vendedor_norm:
                continue
            cn = str(d.get("cliente") or "").strip()
            sn = str(d.get("sucursal") or "").strip()
            if cn:
                s_set = cli_plantas_map.setdefault(cn, set())
                if sn:
                    s_set.add(sn)
            if d.get("tipo_documento"):
                tipos_doc_set.add(d["tipo_documento"])
            if d.get("tipo_servicio"):
                servicios_set.add(d["tipo_servicio"])
            if d.get("tecnico") and d["tecnico"] != "Sin asignar":
                tecnicos_set.add(d["tecnico"])

    clientes_opts = [
        {"nombre": cn, "plantas": sorted(pls, key=str.lower)}
        for cn, pls in sorted(cli_plantas_map.items(), key=lambda kv: kv[0].lower())
    ]
    rank_doc = {p: i for i, p in enumerate(DOC_PREFIX_ORDER)}
    tipos_doc_opts = sorted(tipos_doc_set, key=lambda t: (rank_doc.get(t, 99), t))
    servicios_opts = sorted(servicios_set, key=str.lower)
    tecnicos_opts = sorted(tecnicos_set, key=str.lower)

    # 3) Aplicar filtros combinables
    cli_f = _norm_txt(cliente)
    pla_f = _norm_txt(planta)
    tdoc_f = str(tipo_documento or "").strip().upper()
    srv_f = _norm_txt(servicio)
    tec_f = _norm_txt(tecnico)
    est_f = _norm_txt(estatus)
    fac_f = _norm_txt(facturacion) or "todas"
    q_f = _norm_txt(q)

    items_filtrados: list[dict[str, Any]] = []
    for g in grupos_vend:
        if cli_f and cli_f not in ("todos", "todos los clientes"):
            if not any(_norm_txt(d["cliente"]) == cli_f for d in g["ordenes_detalle"]):
                continue
        if pla_f and pla_f not in ("todas", "todas las plantas"):
            if not any(_norm_txt(d["sucursal"]) == pla_f for d in g["ordenes_detalle"]):
                continue
        if tdoc_f and tdoc_f not in ("TODOS", "TODOS LOS DOCUMENTOS"):
            if tdoc_f not in g["tipos_documento_list"]:
                continue
        if srv_f and srv_f not in ("todos", "todos los servicios"):
            if not any(_norm_txt(d["tipo_servicio"]) == srv_f for d in g["ordenes_detalle"]):
                continue
        if tec_f and tec_f not in ("todos", "todos los tecnicos"):
            if not any(_norm_txt(d["tecnico"]) == tec_f for d in g["ordenes_detalle"]):
                continue
        if est_f and est_f not in ("todos", "todos los estados"):
            if est_f in ("cerrado", "cerrada", "cerrados") and g["estatus_key"] != "cerrado":
                continue
            elif est_f in ("en proceso", "proceso") and g["estatus_key"] != "proceso":
                continue
            elif "pendiente" in est_f and g["estatus_key"] != "pendiente_firma":
                continue
            elif "cancel" in est_f and g["estatus_key"] != "cancelada":
                continue
        if fac_f in ("facturadas", "facturada"):
            if not g["facturada"]:
                continue
        elif fac_f in ("pendientes", "pendiente", "sin factura"):
            if g["facturada"]:
                continue

        if q_f:
            parts = [
                g["etiqueta_lote"],
                g["id_lote"] or "",
                g["vendedor_solicitante"],
                g["cliente"],
                g["sucursal"],
                g["tecnico"],
                g["tipo_servicio"],
                g["factura"],
            ]
            for d in g["ordenes_detalle"]:
                parts.extend([
                    d["folio"],
                    d["tipo_documento"],
                    d["tipo_servicio"],
                    d["numero_cca"],
                    d["marca"],
                    d["modelo"],
                    d["serie"],
                    d["id_equipo"],
                    d["factura"],
                ])
            if q_f not in _norm_txt(" ".join(str(x or "") for x in parts)):
                continue

        g_out = dict(g)
        g_out.pop("_sort_dt", None)
        items_filtrados.append(g_out)

    # Totales activos para cabecera y card "Todos los Vendedores"
    ord_activos = [
        d for g in items_filtrados for d in g["ordenes_detalle"]
        if not vendedor_norm or d["vendedor_solicitante"] == vendedor_norm
    ]
    tot_act = len(ord_activos)
    cerr_act = sum(1 for d in ord_activos if d["estatus_key"] == "cerrado")
    proc_act = sum(1 for d in ord_activos if d["estatus_key"] in ("proceso", "pendiente_firma"))
    fac_act = sum(1 for d in ord_activos if d["facturada"])
    clis_act = len({d["cliente"] for d in ord_activos if d.get("cliente") and d["cliente"] != "Sin cliente"})

    tot_global = len(raw_items)
    cerr_global = sum(1 for it in raw_items if it["estatus_key"] == "cerrado")
    proc_global = sum(1 for it in raw_items if it["estatus_key"] in ("proceso", "pendiente_firma"))
    clis_global = len({it["cliente"] for it in raw_items if it.get("cliente") and it["cliente"] != "Sin cliente"})
    ent_total_final = int(total_entrenamiento_override) if total_entrenamiento_override is not None else ent_count

    return {
        "ok": True,
        "vendedor_activo": vendedor_norm or "Todos",
        "vendedores": VENDEDORES_NOMBRES,
        "resumen_por_vendedor": resumen_por_vendedor,
        "resumen_todos": {
            "vendedor": "Todos los Vendedores",
            "total_formatos": tot_global,
            "total_grupos_lotes": len(grupos_all),
            "cerrados": cerr_global,
            "en_proceso": proc_global,
            "pct_cerrados": round((cerr_global / tot_global) * 100.0, 1) if tot_global > 0 else 0.0,
            "clientes_distintos": clis_global,
        },
        "resumen_activo": {
            "vendedor": vendedor_norm or "Todos los Vendedores",
            "total_formatos": tot_act,
            "total_grupos_lotes": len(items_filtrados),
            "cerrados": cerr_act,
            "en_proceso": proc_act,
            "pct_cerrados": round((cerr_act / tot_act) * 100.0, 1) if tot_act > 0 else 0.0,
            "clientes_distintos": clis_act,
            "facturados": fac_act,
            "pendientes_factura": tot_act - fac_act,
            "total_entrenamiento": ent_total_final,
        },
        "filtros": {
            "clientes": clientes_opts,
            "tipos_documento": tipos_doc_opts,
            "servicios": servicios_opts,
            "tecnicos": tecnicos_opts,
        },
        "items": items_filtrados,
    }


# ── Exportación Excel (.xlsx) ─────────────────────────────────────────────────

def generar_excel_dashboard_vendedores(payload: Mapping[str, Any]) -> bytes:
    """
    Genera archivo .xlsx corporativo con 2 hojas:
      1. `Resumen por Vendedor`: comparativo de los 4 vendedores + fila Total.
      2. `Detalle Clasificado`: ordenado por Vendedor -> Cliente -> Fecha desc -> Folio.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws_res = wb.active
    ws_res.title = "Resumen por Vendedor"
    ws_det = wb.create_sheet("Detalle Clasificado")

    thin = Side(style="thin", color="E5E7EB")
    border_cell = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill_hdr = PatternFill("solid", fgColor="111827")
    fill_accent = PatternFill("solid", fgColor="C8102E")
    fill_zebra = PatternFill("solid", fgColor="F8FAFC")
    fill_tot = PatternFill("solid", fgColor="F3F4F6")

    font_title = Font(name="Calibri", size=13, bold=True, color="111827")
    font_sub = Font(name="Calibri", size=10, italic=True, color="4B5563")
    font_hdr = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_body = Font(name="Calibri", size=10, color="111827")
    font_bold = Font(name="Calibri", size=10, bold=True, color="111827")

    # ── Hoja 1: Resumen por Vendedor ──────────────────────────────────────────
    ws_res["A1"] = "Básculas PESA — Dashboard Vendedores (Control Interno)"
    ws_res["A1"].font = font_title
    ws_res["A2"] = (
        f"Generado: {now_mexico_naive().strftime('%Y-%m-%d %H:%M')} · "
        f"Filtro vendedor activo: {payload.get('vendedor_activo', 'Todos')}"
    )
    ws_res["A2"].font = font_sub

    hdrs_res = [
        "Vendedor Solicitante",
        "Total Formatos",
        "Lotes / Grupos",
        "Cerrados",
        "En Proceso",
        "% Cierre",
        "Clientes Distintos",
        "Facturados",
        "Pendientes Factura",
    ]
    for col_idx, h_txt in enumerate(hdrs_res, 1):
        c = ws_res.cell(row=4, column=col_idx, value=h_txt)
        c.fill = fill_accent if col_idx == 1 else fill_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")
        c.border = border_cell
    ws_res.row_dimensions[4].height = 24

    resumen_list = list(payload.get("resumen_por_vendedor") or [])
    r_idx = 5
    tot_f = tot_g = tot_c = tot_p = tot_fac = tot_pf = 0
    for i, rv in enumerate(resumen_list):
        tf = int(rv.get("total_formatos") or 0)
        tg = int(rv.get("total_grupos_lotes") or 0)
        tc = int(rv.get("cerrados") or 0)
        tp = int(rv.get("en_proceso") or 0)
        pct = float(rv.get("pct_cerrados") or 0.0)
        cd = int(rv.get("clientes_distintos") or 0)
        fsi = int(rv.get("facturados") or 0)
        fno = int(rv.get("pendientes_factura") or 0)
        tot_f += tf
        tot_g += tg
        tot_c += tc
        tot_p += tp
        tot_fac += fsi
        tot_pf += fno
        vals = [rv.get("vendedor", ""), tf, tg, tc, tp, f"{pct:.1f}%", cd, fsi, fno]
        for ci, val in enumerate(vals, 1):
            c = ws_res.cell(row=r_idx, column=ci, value=val)
            c.font = font_bold if ci in (1, 2) else font_body
            if i % 2 == 1:
                c.fill = fill_zebra
            c.alignment = Alignment(horizontal="center" if ci > 1 else "left", vertical="center")
            c.border = border_cell
        ws_res.row_dimensions[r_idx].height = 20
        r_idx += 1

    pct_tot = round((tot_c / tot_f) * 100.0, 1) if tot_f > 0 else 0.0
    tot_vals = ["TOTAL CONSOLIDADO", tot_f, tot_g, tot_c, tot_p, f"{pct_tot:.1f}%", "", tot_fac, tot_pf]
    for ci, val in enumerate(tot_vals, 1):
        c = ws_res.cell(row=r_idx, column=ci, value=val)
        c.fill = fill_tot
        c.font = font_bold
        c.alignment = Alignment(horizontal="center" if ci > 1 else "left", vertical="center")
        c.border = border_cell
    ws_res.freeze_panes = "A5"

    widths_res = [24, 16, 16, 12, 14, 12, 18, 13, 19]
    for ci, w in enumerate(widths_res, 1):
        ws_res.column_dimensions[get_column_letter(ci)].width = w

    # ── Hoja 2: Detalle Clasificado (Vendedor -> Cliente -> Fecha -> Folio) ───
    ws_det["A1"] = "Detalle Clasificado de Formatos por Vendedor Solicitante"
    ws_det["A1"].font = font_title
    ws_det["A2"] = "Ordenado jerárquicamente por Vendedor -> Cliente / Razón Social -> Fecha -> Folio"
    ws_det["A2"].font = font_sub

    hdrs_det = [
        "Vendedor Solicitante",
        "Cliente / Razón Social",
        "Planta / Sucursal",
        "Fecha Servicio",
        "Fecha Conclusión",
        "Folio OS",
        "Lote ID",
        "Tipo Doc.",
        "Tipo Servicio",
        "Técnico Asignado",
        "Modalidad",
        "Estatus",
        "Factura",
        "Descargado",
    ]
    for ci, h_txt in enumerate(hdrs_det, 1):
        c = ws_det.cell(row=4, column=ci, value=h_txt)
        c.fill = fill_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="center" if ci in (4, 5, 8, 11, 12, 14) else "left", vertical="center")
        c.border = border_cell
    ws_det.row_dimensions[4].height = 24

    flat_rows: list[dict[str, Any]] = []
    for g in (payload.get("items") or []):
        for d in (g.get("ordenes_detalle") or []):
            flat_rows.append(d)

    flat_rows.sort(
        key=lambda d: (
            _VENDEDORES_ORDEN_MAP.get(d.get("vendedor_solicitante") or "", 99),
            _norm_txt(d.get("vendedor_solicitante")),
            _norm_txt(d.get("cliente")),
            # Fecha descendente
            "" if not d.get("creado_at") else "0",
            d.get("creado_at") or "",
            d.get("folio") or "",
        )
    )
    # Reordenar preservando fecha descendente dentro de cada (vendedor, cliente)
    flat_rows.sort(key=lambda d: d.get("folio") or "")
    flat_rows.sort(key=lambda d: d.get("creado_at") or "", reverse=True)
    flat_rows.sort(
        key=lambda d: (
            _VENDEDORES_ORDEN_MAP.get(d.get("vendedor_solicitante") or "", 99),
            _norm_txt(d.get("vendedor_solicitante")),
            _norm_txt(d.get("cliente")),
        )
    )

    row_d = 5
    for idx_f, d in enumerate(flat_rows):
        vals_d = [
            d.get("vendedor_solicitante") or VENDEDOR_DEFAULT,
            d.get("cliente") or "",
            d.get("sucursal") or "",
            d.get("fecha_servicio") or d.get("creado_fecha_dia") or d.get("creado_at") or "",
            d.get("fecha_conclusion") or d.get("firmado_at") or ("Pendiente de firma" if d.get("estatus_key") == "pendiente_firma" else "Sin firmar"),
            d.get("folio") or "",
            d.get("id_lote") or "Individual",
            d.get("tipo_documento") or "",
            d.get("tipo_servicio") or "",
            d.get("tecnico") or "",
            d.get("modalidad") or "",
            d.get("estatus") or "",
            d.get("factura") or "Pendiente",
            "Sí" if d.get("fue_descargado") else "No",
        ]
        for ci, val in enumerate(vals_d, 1):
            c = ws_det.cell(row=row_d, column=ci, value=val)
            c.font = font_bold if ci in (1, 6) else font_body
            if idx_f % 2 == 1:
                c.fill = fill_zebra
            c.alignment = Alignment(horizontal="center" if ci in (4, 5, 8, 11, 12, 14) else "left", vertical="center")
            c.border = border_cell
        ws_det.row_dimensions[row_d].height = 19
        row_d += 1

    ws_det.freeze_panes = "A5"
    widths_det = [20, 32, 26, 17, 17, 16, 18, 11, 24, 20, 11, 15, 16, 12]
    for ci, w in enumerate(widths_det, 1):
        ws_det.column_dimensions[get_column_letter(ci)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── Helpers Sync PostgreSQL (Fallback Escritorio cuando usa BD directa) ───────

_PG_VEND_SCHEMA_READY = False


def _asegurar_schema_pg_sync(conn: Any) -> None:
    global _PG_VEND_SCHEMA_READY
    if _PG_VEND_SCHEMA_READY:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'ordenes_servicio' AND column_name = 'vendedor_solicitante'
                    ),
                    EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = 'vendedores_solicitantes'
                    ),
                    NOT EXISTS (
                        SELECT 1 FROM ordenes_servicio
                        WHERE vendedor_solicitante IS NULL OR TRIM(vendedor_solicitante) = ''
                        LIMIT 1
                    )
                """
            )
            chk = cur.fetchone()
            if chk and bool(chk[0]) and bool(chk[1]) and bool(chk[2]):
                _PG_VEND_SCHEMA_READY = True
                return
    except Exception:
        pass

    prev_auto = bool(getattr(conn, "autocommit", False))
    tx_status = getattr(getattr(conn, "info", None), "transaction_status", None)
    if not prev_auto and tx_status == 0:
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                for stmt in DDL_VENDEDORES_PG:
                    try:
                        cur.execute(stmt)
                    except Exception as exc_s:
                        logger.debug("[Vendedores PG DDL] Omitido: %s", exc_s)
            _PG_VEND_SCHEMA_READY = True
            return
        finally:
            try:
                conn.autocommit = prev_auto
            except Exception:
                pass

    with conn.cursor() as cur:
        for stmt in DDL_VENDEDORES_PG:
            try:
                if not prev_auto:
                    cur.execute("SAVEPOINT sp_vend_ddl")
                cur.execute(stmt)
                if not prev_auto:
                    cur.execute("RELEASE SAVEPOINT sp_vend_ddl")
            except Exception as exc_s:
                logger.debug("[Vendedores PG DDL] Omitido: %s", exc_s)
                if not prev_auto:
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_vend_ddl")
                    except Exception:
                        pass
    if not prev_auto and tx_status == 0:
        try:
            conn.commit()
        except Exception:
            pass
    _PG_VEND_SCHEMA_READY = True


def listar_vendedores_pg(conn: Any) -> list[dict[str, Any]]:
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, nombre, activo, orden FROM vendedores_solicitantes "
            "WHERE COALESCE(activo, TRUE) = TRUE ORDER BY orden ASC, id ASC"
        )
        rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        return [{"id": i, "nombre": n, "activo": True, "orden": i} for n, i in VENDEDORES_OFICIALES]
    return rows


def consultar_dashboard_vendedores_pg(
    conn: Any,
    *,
    vendedor: str = "",
    periodo: str = "mes",
    desde: str = "",
    hasta: str = "",
    campo_fecha: str = "creacion",
    cliente: str = "",
    planta: str = "",
    tipo_documento: str = "",
    servicio: str = "",
    tecnico: str = "",
    estatus: str = "",
    facturacion: str = "todas",
    es_entrenamiento: bool = False,
    q: str = "",
) -> dict[str, Any]:
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    desde_dt, hasta_dt = _rango_fechas_filtro(periodo, desde=desde, hasta=hasta)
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
    elif desde_dt is not None:
        if crit == "servicio":
            where_parts.append("(COALESCE(os.fecha_servicio, os.fecha::date) >= %s)")
            params.append(desde_dt)
        elif crit == "firmado":
            where_parts.append("(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date >= %s)")
            params.append(desde_dt)
        else:
            where_parts.append(
                "((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= %s) "
                "OR (os.creado_formato_at IS NULL AND os.fecha::date >= %s))"
            )
            params.extend([desde_dt, desde_dt])
    elif hasta_dt is not None:
        if crit == "servicio":
            where_parts.append("(COALESCE(os.fecha_servicio, os.fecha::date) <= %s)")
            params.append(hasta_dt)
        elif crit == "firmado":
            where_parts.append("(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= %s)")
            params.append(hasta_dt)
        else:
            where_parts.append(
                "((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date <= %s) "
                "OR (os.creado_formato_at IS NULL AND os.fecha::date <= %s))"
            )
            params.extend([hasta_dt, hasta_dt])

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
                COALESCE(NULLIF(TRIM(os.vendedor_solicitante), ''), 'Iván Colín') AS vendedor_solicitante,
                COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico,
                COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS cliente,
                COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), NULLIF(TRIM(cs.direccion), ''), '') AS sucursal,
                COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
                COALESCE(os.marca, '') AS marca,
                COALESCE(os.modelo, '') AS modelo,
                COALESCE(os.ns, '') AS serie,
                COALESCE(os.id_equipo, '') AS id_equipo,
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
                COALESCE(os.pdf_descargado, FALSE) AS pdf_descargado,
                (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                 OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL
                 OR COALESCE(TRIM(os.pdf_path), '') <> '' OR COALESCE(TRIM(os.pdf_url), '') <> '') AS tiene_pdf,
                os.pdf_path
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
        recep_rows: list[dict[str, Any]] = []
        desc_rows: list[dict[str, Any]] = []
        ent_total = 0
        try:
            cur.execute("SELECT grupo_key, factura_estatus FROM control_recepcion")
            recep_rows = [dict(r) for r in cur.fetchall()]
        except Exception:
            pass
        try:
            cur.execute("SELECT DISTINCT folio, grupo_key FROM recepcion_descargas")
            desc_rows = [dict(r) for r in cur.fetchall()]
        except Exception:
            pass
        try:
            cur.execute(
                "SELECT COUNT(DISTINCT UPPER(TRIM(folio_os))) AS c FROM ordenes_servicio "
                "WHERE (COALESCE(es_entrenamiento, FALSE) = TRUE OR LEFT(UPPER(TRIM(COALESCE(folio_os, ''))), 4) = 'ENT-') "
                "AND (estado IS NULL OR UPPER(TRIM(estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))"
            )
            erow = cur.fetchone()
            ent_total = int(erow["c"] or 0) if erow else 0
        except Exception:
            ent_total = 0

    return construir_dashboard_vendedores_payload(
        rows,
        recepcion_rows=recep_rows,
        descargas_rows=desc_rows,
        vendedor=vendedor,
        cliente=cliente,
        planta=planta,
        tipo_documento=tipo_documento,
        servicio=servicio,
        tecnico=tecnico,
        estatus=estatus,
        facturacion=facturacion,
        q=q,
        es_entrenamiento=es_entrenamiento,
        total_entrenamiento_override=ent_total,
    )


def reasignar_vendedor_pg(
    conn: Any,
    *,
    folios: Iterable[str],
    vendedor_solicitante: str,
) -> dict[str, Any]:
    """Actualiza atómicamente únicamente `vendedor_solicitante` (NEVER-WIPE)."""
    from psycopg2.extras import RealDictCursor

    _asegurar_schema_pg_sync(conn)
    clean_folios = [str(f or "").strip().upper() for f in (folios or []) if str(f or "").strip()]
    if not clean_folios:
        raise ValueError("Debes indicar al menos un folio para reasignar.")
    vendedor_norm = normalizar_vendedor_solicitante(vendedor_solicitante, default=None)
    if not vendedor_norm:
        raise ValueError("Vendedor solicitante inválido.")

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            UPDATE ordenes_servicio
            SET vendedor_solicitante = %s
            WHERE UPPER(TRIM(folio_os)) = ANY(%s)
            RETURNING folio_os
            """,
            (vendedor_norm, clean_folios),
        )
        updated = [str(r["folio_os"]) for r in cur.fetchall() if r and r.get("folio_os")]
    conn.commit()
    return {
        "ok": True,
        "vendedor_solicitante": vendedor_norm,
        "folios_actualizados": updated,
        "total_actualizados": len(updated),
    }


def actualizar_factura_vendedores_pg(
    conn: Any,
    *,
    folios: Iterable[str],
    factura: Optional[str],
    updated_by: str,
    grupo_key: Optional[str] = None,
) -> dict[str, Any]:
    """
    Actualiza el número/estatus de factura en `control_recepcion` para 1 folio
    o lote completo desde Dashboard Vendedores (sincronizado 1:1 con Control de Recepción).
    Conserva intactas firmas, PDFs, lecturas y demás campos de control_recepcion (NEVER-WIPE).
    """
    _asegurar_schema_pg_sync(conn)
    clean_folios = [str(f or "").strip().upper() for f in (folios or []) if str(f or "").strip()]
    gkey_in = str(grupo_key or "").strip()
    if not clean_folios and not gkey_in:
        raise ValueError("Debes indicar al menos un folio o grupo_key para actualizar la factura.")

    factura_norm = normalizar_factura_estatus(factura)
    facturada = factura_norm.upper() not in ("PENDIENTE", "N/A")
    now_mx = now_mexico_naive()
    actor = str(updated_by or "Administrador").strip() or "Administrador"

    target_keys: list[str] = []
    if gkey_in:
        target_keys.append(gkey_in)

    with conn.cursor() as cur:
        cur.execute(DDL_CONTROL_RECEPCION_PG)
        if clean_folios:
            cur.execute(
                """
                SELECT folio_os, id_lote
                FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) = ANY(%s)
                """,
                (clean_folios,),
            )
            for row in cur.fetchall() or []:
                f_os = str(row[0] or "").strip()
                lid = str(row[1] or "").strip()
                if lid.lower() in ("none", "null", "0"):
                    lid = ""
                gk = lid or f_os
                if gk and gk not in target_keys:
                    target_keys.append(gk)
        if not target_keys:
            for f in (folios or []):
                s = str(f or "").strip()
                if s and s not in target_keys:
                    target_keys.append(s)

        for gk in target_keys:
            cur.execute(
                """
                INSERT INTO control_recepcion (
                    grupo_key, factura_estatus, updated_at, updated_by
                ) VALUES (%s, %s, %s, %s)
                ON CONFLICT (grupo_key) DO UPDATE SET
                    factura_estatus = EXCLUDED.factura_estatus,
                    updated_at      = EXCLUDED.updated_at,
                    updated_by      = EXCLUDED.updated_by
                """,
                (gk, factura_norm, now_mx, actor),
            )
    conn.commit()
    return {
        "ok": True,
        "grupo_keys": target_keys,
        "grupo_key": target_keys[0] if target_keys else "",
        "folios": [str(f or "").strip() for f in (folios or []) if str(f or "").strip()],
        "factura": "Pendiente" if factura_norm.upper() == "PENDIENTE" else factura_norm,
        "factura_estatus": factura_norm,
        "facturada": facturada,
        "updated_at": now_mx.isoformat(timespec="seconds"),
        "updated_by": actor,
    }
