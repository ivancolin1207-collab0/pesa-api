# -*- coding: utf-8 -*-
"""
folio_2027_service.py — Motor centralizado para:
  1. Contadores anuales atómicos (`secuencias_folios`) en PostgreSQL y SQLite.
  2. Nomenclatura dual de OS a partir de 2027 (`YY >= 27`):
       - Lote de N OS:  OS-27-001/01, OS-27-001/02, OS-27-001/03 -> resumen OS-27-001/01-03
       - Siguiente indiv: OS-27-002/04
       - Entrenamiento:  ENT-OS-27-001/01 (contador 100% aislado)
  3. Reinicio anual en 001 para todos los demás formatos (`RMA`, `RE`, `LP`, `LV`, `OSOB`, `OSOCC`, `OSOI`, `OSOCS`):
       - RMA-27-001, RE-27-001, OSOCC-27-001, OSOI-27-001, OSOCS-27-001, etc.
  4. Sanitización segura de `/` -> `_` exclusivamente para archivos, discos, adjuntos y ZIPs
     (`sanitizar_folio_archivo`), conservando intacto `OS-27-001/01` en BD/UI/PDF/Correo.
  5. Normalización segura de parámetros de ruta URL (`normalizar_folio_param`).

100% headless (sin dependencias de PyQt6). Compartido entre `pesa_api` y `servicios_pesa`.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any, Optional
from urllib.parse import unquote

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
    _TZ_MX = ZoneInfo("America/Mexico_City")
except Exception:
    _TZ_MX = None

VALID_TIPOS_FOLIO: tuple[str, ...] = (
    "OS",
    "RMA",
    "RE",
    "LP",
    "LV",
    "OSOB",
    "OSOCC",
    "OSOI",
    "OSOCS",
)

_FOLIO_DUAL_RE = re.compile(
    r"^(ENT-)?(OS)-(\d{2,4})-(\d+)/(\d+)$",
    re.IGNORECASE,
)
_FOLIO_STD_RE = re.compile(
    r"^(ENT-)?([A-Z]+)-(\d{2,4})-(\d+)$",
    re.IGNORECASE,
)
_ILLEGAL_WIN_PATH_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')

DDL_SECUENCIAS_FOLIOS_PG = """
CREATE TABLE IF NOT EXISTS secuencias_folios (
    anio INTEGER NOT NULL,
    tipo_documento TEXT NOT NULL,
    es_entrenamiento BOOLEAN NOT NULL DEFAULT FALSE,
    ultimo_lote INTEGER NOT NULL DEFAULT 0,
    ultimo_individual INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP,
    PRIMARY KEY (anio, tipo_documento, es_entrenamiento)
)
"""

DDL_SECUENCIAS_FOLIOS_SQLITE = """
CREATE TABLE IF NOT EXISTS secuencias_folios (
    anio INTEGER NOT NULL,
    tipo_documento TEXT NOT NULL,
    es_entrenamiento INTEGER NOT NULL DEFAULT 0,
    ultimo_lote INTEGER NOT NULL DEFAULT 0,
    ultimo_individual INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (anio, tipo_documento, es_entrenamiento)
)
"""


def _now_mx_naive() -> datetime:
    if _TZ_MX is not None:
        return datetime.now(_TZ_MX).replace(tzinfo=None)
    return datetime.now()


def sanitizar_folio_archivo(folio: Any) -> str:
    """
    Reemplaza `/` y `\\` (y caracteres inválidos de Windows) por `_` únicamente
    para nombres de archivo, rutas locales, adjuntos y empaquetados `.zip`.
    Ejemplo: 'OS-27-001/01' -> 'OS-27-001_01'.
    Nunca modifica guiones ni el contenido lógico del folio en BD/UI/PDF.
    """
    raw = str(folio or "").strip()
    if not raw:
        return ""
    cleaned = _ILLEGAL_WIN_PATH_RE.sub("_", raw)
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned.strip(" .")


def normalizar_folio_param(folio: Any) -> str:
    """
    Decodifica `%2F` (y doble encoding `%252F` de proxies) devolviendo el folio limpio.
    Ejemplo: 'OS-27-001%2F01' -> 'OS-27-001/01'.
    """
    s = str(folio or "").strip()
    for _ in range(2):
        if "%" not in s:
            break
        dec = unquote(s)
        if dec == s:
            break
        s = dec
    return s.strip()


def normalizar_tipo_documento(tipo: Any) -> str:
    t = str(tipo or "OS").strip().upper()
    if t.startswith("ENT-"):
        t = t[4:]
    if t in VALID_TIPOS_FOLIO:
        return t
    return "OS"


def resolver_anio_folio(fecha: Any = None, anio: Optional[int] = None) -> int:
    """
    Determina el año calendario para generación de folios a partir de `fecha`
    (o `anio` explícito, o la fecha actual en America/Mexico_City).
    """
    if isinstance(fecha, datetime):
        return int(fecha.year)
    if isinstance(fecha, date):
        return int(fecha.year)
    if isinstance(fecha, str) and fecha.strip():
        s = fecha.strip()
        try:
            return date.fromisoformat(s[:10]).year
        except ValueError:
            m = re.match(r"^(\d{4})[-/]", s)
            if m:
                y = int(m.group(1))
                if 2000 <= y <= 2100:
                    return y
    if anio is not None:
        try:
            y = int(anio)
            if 2000 <= y <= 2100:
                return y
        except (TypeError, ValueError):
            pass
    return _now_mx_naive().year


def es_os_dual(tipo: Any, anio: int) -> bool:
    """A partir de 2027 (YY >= 27), solo 'OS' usa nomenclatura dual LLL/II."""
    return normalizar_tipo_documento(tipo) == "OS" and int(anio) >= 2027


def parsear_folio_dual(folio: Any) -> Optional[dict[str, Any]]:
    """
    Parsea 'OS-27-001/01' o 'ENT-OS-27-001/01'.
    Retorna None si no coincide con el formato dual.
    """
    raw = str(folio or "").strip().upper()
    if not raw:
        return None
    m = _FOLIO_DUAL_RE.match(raw)
    if not m:
        return None
    es_ent = bool(m.group(1))
    pref = m.group(2).upper()
    anio2 = m.group(3)[-2:]
    lote_str = m.group(4)
    ind_str = m.group(5)
    try:
        lote_num = int(lote_str)
        ind_num = int(ind_str)
    except ValueError:
        return None
    prefix_ent = "ENT-" if es_ent else ""
    base_lote = f"{prefix_ent}{pref}-{anio2}-{lote_num:03d}"
    return {
        "es_entrenamiento": es_ent,
        "tipo": pref,
        "anio2": anio2,
        "lote": lote_num,
        "individual": ind_num,
        "lote_str": f"{lote_num:03d}",
        "ind_str": f"{ind_num:02d}",
        "base_lote": base_lote,
    }


def parsear_folio_anual(folio: Any) -> Optional[dict[str, Any]]:
    """Parsea un folio PESA (dual 2027 OS o estándar TIPO-AA-N)."""
    dual = parsear_folio_dual(folio)
    if dual is not None:
        return {**dual, "is_dual": True}
    raw = str(folio or "").strip().upper()
    m = _FOLIO_STD_RE.match(raw)
    if not m:
        return None
    es_ent = bool(m.group(1))
    pref = m.group(2).upper()
    anio2 = m.group(3)[-2:]
    try:
        consec = int(m.group(4))
    except ValueError:
        return None
    return {
        "is_dual": False,
        "es_entrenamiento": es_ent,
        "tipo": pref,
        "anio2": anio2,
        "lote": consec,
        "individual": consec,
        "lote_str": m.group(4),
        "ind_str": m.group(4),
        "base_lote": f"{'ENT-' if es_ent else ''}{pref}-{anio2}",
    }


def formatear_folio_os_dual(
    anio: int,
    num_lote: int,
    num_ind: int,
    *,
    entrenamiento: bool = False,
) -> str:
    yy = int(anio) % 100
    pref = "ENT-OS" if entrenamiento else "OS"
    return f"{pref}-{yy:02d}-{int(num_lote):03d}/{int(num_ind):02d}"


def formatear_resumen_os_dual(
    anio: int,
    num_lote: int,
    inicio_ind: int,
    fin_ind: int,
    *,
    entrenamiento: bool = False,
) -> str:
    yy = int(anio) % 100
    pref = "ENT-OS" if entrenamiento else "OS"
    if int(inicio_ind) >= int(fin_ind):
        return f"{pref}-{yy:02d}-{int(num_lote):03d}/{int(inicio_ind):02d}"
    return f"{pref}-{yy:02d}-{int(num_lote):03d}/{int(inicio_ind):02d}-{int(fin_ind):02d}"


def formatear_folio_anual(
    tipo: str,
    anio: int,
    consec: int,
    *,
    entrenamiento: bool = False,
) -> str:
    """Formatea folios no-duales (todos los formatos en >=2027 usan 3 dígitos 001)."""
    t = normalizar_tipo_documento(tipo)
    yy = f"{int(anio) % 100:02d}"
    c = int(consec)
    if entrenamiento:
        return f"ENT-{t}-{yy}-{c:03d}"
    if int(anio) >= 2027 or t in ("OSOB", "OSOCC", "OSOI", "OSOCS"):
        return f"{t}-{yy}-{c:03d}"
    return f"{t}-{yy}-{c}"


def formatear_lista_y_resumen_2027(
    tipo: str,
    anio: int,
    *,
    lote_num: int,
    inicio_ind: int,
    cantidad: int,
    entrenamiento: bool = False,
) -> tuple[list[str], str]:
    """Construye (folios_preview, resumen_preview) determinísticamente."""
    cant = max(1, int(cantidad or 1))
    t = normalizar_tipo_documento(tipo)
    if es_os_dual(t, anio):
        folios = [
            formatear_folio_os_dual(anio, lote_num, inicio_ind + i, entrenamiento=entrenamiento)
            for i in range(cant)
        ]
        resumen = (
            folios[0]
            if cant == 1
            else formatear_resumen_os_dual(
                anio, lote_num, inicio_ind, inicio_ind + cant - 1, entrenamiento=entrenamiento
            )
        )
        return folios, resumen

    folios = [
        formatear_folio_anual(t, anio, inicio_ind + i, entrenamiento=entrenamiento)
        for i in range(cant)
    ]
    resumen = folios[0] if cant == 1 else f"{folios[0]} al {folios[-1]}"
    return folios, resumen


# ── Migración Idempotente ─────────────────────────────────────────────────────

async def asegurar_secuencias_folios_pg_async(db: Any) -> None:
    try:
        await db.execute(DDL_SECUENCIAS_FOLIOS_PG)
    except Exception as exc:
        logger.debug("[secuencias_folios PG async] omitido: %s", exc)


def asegurar_secuencias_folios_pg_sync(conn: Any) -> None:
    if conn is None:
        return
    with conn.cursor() as cur:
        cur.execute(DDL_SECUENCIAS_FOLIOS_PG)


def asegurar_secuencias_folios_sqlite(conn: Any) -> None:
    if conn is None:
        return
    cur = conn.cursor()
    cur.execute(DDL_SECUENCIAS_FOLIOS_SQLITE)
    try:
        conn.commit()
    except Exception:
        pass


# ── Resolución de máximos existentes en `ordenes_servicio` (defensivo) ────────

def _max_desde_lista_folios(
    folios: list[str],
    *,
    tipo: str,
    anio: int,
    entrenamiento: bool,
) -> tuple[int, int]:
    """
    Inspecciona una lista de `folio_os` del año/tipo dado y devuelve
    `(max_lote, max_individual)` encontrados en BD.
    """
    t = normalizar_tipo_documento(tipo)
    yy = f"{int(anio) % 100:02d}"
    max_lote = 0
    max_ind = 0
    dual_mode = es_os_dual(t, anio)
    for raw in folios:
        p = parsear_folio_anual(raw)
        if not p:
            continue
        if bool(p["es_entrenamiento"]) != bool(entrenamiento):
            continue
        if p["tipo"] != t or p["anio2"] != yy:
            continue
        if dual_mode and p.get("is_dual"):
            max_lote = max(max_lote, int(p["lote"]))
            max_ind = max(max_ind, int(p["individual"]))
        elif not dual_mode and not p.get("is_dual"):
            max_ind = max(max_ind, int(p["individual"]))
    return max_lote, max_ind


async def _leer_max_ordenes_pg_async(
    db: Any, *, tipo: str, anio: int, entrenamiento: bool
) -> tuple[int, int]:
    t = normalizar_tipo_documento(tipo)
    yy = f"{int(anio) % 100:02d}"
    pat = f"ENT-{t}-{yy}-%" if entrenamiento else f"{t}-{yy}-%"
    try:
        rows = await db.fetch(
            """
            SELECT folio_os
            FROM ordenes_servicio
            WHERE UPPER(TRIM(folio_os)) LIKE $1
              AND COALESCE(es_entrenamiento, FALSE) = $2
            """,
            pat,
            bool(entrenamiento),
        )
        return _max_desde_lista_folios(
            [str(r["folio_os"]) for r in (rows or []) if r and r.get("folio_os")],
            tipo=t,
            anio=anio,
            entrenamiento=entrenamiento,
        )
    except Exception as exc:
        logger.debug("[secuencias_folios] lectura ordenes_servicio omitida: %s", exc)
        return 0, 0


def _leer_max_ordenes_pg_sync(
    conn: Any, *, tipo: str, anio: int, entrenamiento: bool
) -> tuple[int, int]:
    t = normalizar_tipo_documento(tipo)
    yy = f"{int(anio) % 100:02d}"
    pat = f"ENT-{t}-{yy}-%" if entrenamiento else f"{t}-{yy}-%"
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT folio_os
                FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) LIKE %s
                  AND COALESCE(es_entrenamiento, FALSE) = %s
                """,
                (pat, bool(entrenamiento)),
            )
            rows = cur.fetchall() or []
        return _max_desde_lista_folios(
            [str(r[0]) for r in rows if r and r[0]],
            tipo=t,
            anio=anio,
            entrenamiento=entrenamiento,
        )
    except Exception as exc:
        logger.debug("[secuencias_folios PG sync] lectura ordenes_servicio omitida: %s", exc)
        return 0, 0


def _leer_max_ordenes_sqlite(
    conn: Any, *, tipo: str, anio: int, entrenamiento: bool
) -> tuple[int, int]:
    t = normalizar_tipo_documento(tipo)
    yy = f"{int(anio) % 100:02d}"
    pat = f"ENT-{t}-{yy}-%" if entrenamiento else f"{t}-{yy}-%"
    try:
        cur = conn.cursor()
        has_tbl = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ordenes_servicio'"
        ).fetchone()
        if not has_tbl:
            return 0, 0
        cols = {str(r[1]).strip().lower() for r in cur.execute("PRAGMA table_info(ordenes_servicio)").fetchall()}
        if "es_entrenamiento" in cols:
            rows = cur.execute(
                """
                SELECT folio_os FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) LIKE ?
                  AND COALESCE(es_entrenamiento, 0) = ?
                """,
                (pat, 1 if entrenamiento else 0),
            ).fetchall()
        else:
            rows = cur.execute(
                "SELECT folio_os FROM ordenes_servicio WHERE UPPER(TRIM(folio_os)) LIKE ?",
                (pat,),
            ).fetchall()
        return _max_desde_lista_folios(
            [str(r[0]) for r in (rows or []) if r and r[0]],
            tipo=t,
            anio=anio,
            entrenamiento=entrenamiento,
        )
    except Exception as exc:
        logger.debug("[secuencias_folios SQLite] lectura ordenes_servicio omitida: %s", exc)
        return 0, 0


def _payload_preview(
    *,
    tipo: str,
    anio: int,
    entrenamiento: bool,
    cantidad: int,
    ul: int,
    ui: int,
) -> dict[str, Any]:
    lote_sig = ul + 1
    ind_sig = ui + 1
    folios, resumen = formatear_lista_y_resumen_2027(
        tipo,
        anio,
        lote_num=lote_sig,
        inicio_ind=ind_sig,
        cantidad=cantidad,
        entrenamiento=entrenamiento,
    )
    return {
        "ok": True,
        "tipo": tipo,
        "tipo_documento": tipo,
        "anio": int(anio),
        "entrenamiento": bool(entrenamiento),
        "es_entrenamiento": bool(entrenamiento),
        "cantidad": int(cantidad),
        "es_dual": es_os_dual(tipo, anio),
        "ultimo_lote": int(ul),
        "ultimo_individual": int(ui),
        "siguiente_lote": int(lote_sig),
        "consecutivo": int(ind_sig),
        "ultimo_consecutivo": int(ui),
        "folio_inicial": folios[0],
        "resumen_preview": resumen,
        "folios_preview": folios,
    }


def _resolver_inicio_manual_seguro(
    *,
    tipo: str,
    anio: int,
    entrenamiento: bool,
    ul: int,
    ui: int,
    folio_inicial_manual: Optional[str],
) -> tuple[int, int]:
    """
    Calcula `(lote_use, inicio_ind)` garantizando nunca retroceder ni colisionar
    ante concurrencia o folios viejos de otro año (ej. -26- en fecha 2027).
    Permite saltos explícitos hacia adelante si Admin los captura manualmente.
    """
    default_lote = ul + 1
    default_ind = ui + 1
    if not folio_inicial_manual or not str(folio_inicial_manual).strip():
        return default_lote, default_ind

    yy = f"{int(anio) % 100:02d}"
    parsed = parsear_folio_anual(folio_inicial_manual)
    if not parsed:
        return default_lote, default_ind
    if parsed["tipo"] != tipo or parsed["anio2"] != yy:
        return default_lote, default_ind
    if bool(parsed["es_entrenamiento"]) != bool(entrenamiento):
        return default_lote, default_ind

    if es_os_dual(tipo, anio):
        if not parsed.get("is_dual"):
            return default_lote, default_ind
        cand_lote = int(parsed["lote"])
        cand_ind = int(parsed["individual"])
        if cand_lote > ul and cand_ind > ui:
            return cand_lote, cand_ind
        return default_lote, default_ind

    cand_ind = int(parsed["individual"])
    if cand_ind > ui:
        return default_lote, cand_ind
    return default_lote, default_ind


# ── API Async PostgreSQL (`asyncpg` / `pesa_api`) ─────────────────────────────

async def previsualizar_folios_2027_async(
    db: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
) -> dict[str, Any]:
    """Previsualiza los próximos folios para `anio >= 2027` SIN consumir contadores."""
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)

    ul = 0
    ui = 0
    try:
        row = await db.fetchrow(
            """
            SELECT ultimo_lote, ultimo_individual
            FROM secuencias_folios
            WHERE anio = $1 AND tipo_documento = $2 AND es_entrenamiento = $3
            """,
            anio_eff,
            t,
            ent,
        )
        if row:
            ul = int(row["ultimo_lote"] or 0)
            ui = int(row["ultimo_individual"] or 0)
    except Exception as exc:
        logger.debug("[previsualizar 2027 PG async] secuencias_folios no listo: %s", exc)

    ord_ul, ord_ui = await _leer_max_ordenes_pg_async(db, tipo=t, anio=anio_eff, entrenamiento=ent)
    ul = max(ul, ord_ul)
    ui = max(ui, ord_ui)

    return _payload_preview(
        tipo=t,
        anio=anio_eff,
        entrenamiento=ent,
        cantidad=cant,
        ul=ul,
        ui=ui,
    )


async def reservar_folios_2027_async(
    db: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
    folio_inicial_manual: Optional[str] = None,
) -> dict[str, Any]:
    """
    Reserva atómicamente N folios en PostgreSQL con `SELECT ... FOR UPDATE` sobre
    `secuencias_folios`. Debe invocarse dentro de la transacción de creación.
    """
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)
    now_mx = _now_mx_naive()

    await asegurar_secuencias_folios_pg_async(db)
    await db.execute(
        """
        INSERT INTO secuencias_folios (
            anio, tipo_documento, es_entrenamiento, ultimo_lote, ultimo_individual, updated_at
        ) VALUES ($1, $2, $3, 0, 0, $4)
        ON CONFLICT (anio, tipo_documento, es_entrenamiento) DO NOTHING
        """,
        anio_eff,
        t,
        ent,
        now_mx,
    )
    row = await db.fetchrow(
        """
        SELECT ultimo_lote, ultimo_individual
        FROM secuencias_folios
        WHERE anio = $1 AND tipo_documento = $2 AND es_entrenamiento = $3
        FOR UPDATE
        """,
        anio_eff,
        t,
        ent,
    )
    ul = int(row["ultimo_lote"] or 0) if row else 0
    ui = int(row["ultimo_individual"] or 0) if row else 0

    ord_ul, ord_ui = await _leer_max_ordenes_pg_async(db, tipo=t, anio=anio_eff, entrenamiento=ent)
    ul = max(ul, ord_ul)
    ui = max(ui, ord_ui)

    lote_use, inicio_ind = _resolver_inicio_manual_seguro(
        tipo=t,
        anio=anio_eff,
        entrenamiento=ent,
        ul=ul,
        ui=ui,
        folio_inicial_manual=folio_inicial_manual,
    )
    fin_ind = inicio_ind + cant - 1

    await db.execute(
        """
        UPDATE secuencias_folios
        SET ultimo_lote = GREATEST(ultimo_lote, $4),
            ultimo_individual = GREATEST(ultimo_individual, $5),
            updated_at = $6
        WHERE anio = $1 AND tipo_documento = $2 AND es_entrenamiento = $3
        """,
        anio_eff,
        t,
        ent,
        lote_use,
        fin_ind,
        now_mx,
    )

    if not ent:
        try:
            await db.execute(
                """
                INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                VALUES ($1, $2, $3, NOW())
                ON CONFLICT (tipo_folio, anio) DO UPDATE
                    SET ultimo_consecutivo = GREATEST(control_folios.ultimo_consecutivo, EXCLUDED.ultimo_consecutivo),
                        updated_at = NOW()
                """,
                t,
                anio_eff,
                fin_ind,
            )
        except Exception:
            pass

    folios, resumen = formatear_lista_y_resumen_2027(
        t,
        anio_eff,
        lote_num=lote_use,
        inicio_ind=inicio_ind,
        cantidad=cant,
        entrenamiento=ent,
    )
    return {
        "ok": True,
        "tipo": t,
        "tipo_documento": t,
        "anio": anio_eff,
        "entrenamiento": ent,
        "es_entrenamiento": ent,
        "cantidad": cant,
        "es_dual": es_os_dual(t, anio_eff),
        "lote_numero": lote_use,
        "inicio_individual": inicio_ind,
        "fin_individual": fin_ind,
        "folios": folios,
        "folios_preview": folios,
        "folio_inicial": folios[0],
        "resumen_preview": resumen,
        "rango_lote": resumen if cant > 1 else None,
    }


# ── API Sync PostgreSQL (`psycopg2` / Desktop) ────────────────────────────────

def previsualizar_folios_2027_pg_sync(
    conn: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
) -> dict[str, Any]:
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)

    ul = 0
    ui = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ultimo_lote, ultimo_individual
                FROM secuencias_folios
                WHERE anio = %s AND tipo_documento = %s AND es_entrenamiento = %s
                """,
                (anio_eff, t, ent),
            )
            row = cur.fetchone()
            if row:
                ul = int(row[0] or 0)
                ui = int(row[1] or 0)
    except Exception as exc:
        logger.debug("[previsualizar 2027 PG sync] secuencias_folios no listo: %s", exc)

    ord_ul, ord_ui = _leer_max_ordenes_pg_sync(conn, tipo=t, anio=anio_eff, entrenamiento=ent)
    ul = max(ul, ord_ul)
    ui = max(ui, ord_ui)

    return _payload_preview(
        tipo=t,
        anio=anio_eff,
        entrenamiento=ent,
        cantidad=cant,
        ul=ul,
        ui=ui,
    )


def reservar_folios_2027_pg_sync(
    conn: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
    folio_inicial_manual: Optional[str] = None,
) -> dict[str, Any]:
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)
    now_mx = _now_mx_naive()

    asegurar_secuencias_folios_pg_sync(conn)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO secuencias_folios (
                anio, tipo_documento, es_entrenamiento, ultimo_lote, ultimo_individual, updated_at
            ) VALUES (%s, %s, %s, 0, 0, %s)
            ON CONFLICT (anio, tipo_documento, es_entrenamiento) DO NOTHING
            """,
            (anio_eff, t, ent, now_mx),
        )
        cur.execute(
            """
            SELECT ultimo_lote, ultimo_individual
            FROM secuencias_folios
            WHERE anio = %s AND tipo_documento = %s AND es_entrenamiento = %s
            FOR UPDATE
            """,
            (anio_eff, t, ent),
        )
        row = cur.fetchone()
        ul = int(row[0] or 0) if row else 0
        ui = int(row[1] or 0) if row else 0

        ord_ul, ord_ui = _leer_max_ordenes_pg_sync(conn, tipo=t, anio=anio_eff, entrenamiento=ent)
        ul = max(ul, ord_ul)
        ui = max(ui, ord_ui)

        lote_use, inicio_ind = _resolver_inicio_manual_seguro(
            tipo=t,
            anio=anio_eff,
            entrenamiento=ent,
            ul=ul,
            ui=ui,
            folio_inicial_manual=folio_inicial_manual,
        )
        fin_ind = inicio_ind + cant - 1

        cur.execute(
            """
            UPDATE secuencias_folios
            SET ultimo_lote = GREATEST(ultimo_lote, %s),
                ultimo_individual = GREATEST(ultimo_individual, %s),
                updated_at = %s
            WHERE anio = %s AND tipo_documento = %s AND es_entrenamiento = %s
            """,
            (lote_use, fin_ind, now_mx, anio_eff, t, ent),
        )
        if not ent:
            try:
                cur.execute(
                    """
                    INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (tipo_folio, anio) DO UPDATE
                        SET ultimo_consecutivo = GREATEST(control_folios.ultimo_consecutivo, EXCLUDED.ultimo_consecutivo),
                            updated_at = NOW()
                    """,
                    (t, anio_eff, fin_ind),
                )
            except Exception:
                pass

    folios, resumen = formatear_lista_y_resumen_2027(
        t,
        anio_eff,
        lote_num=lote_use,
        inicio_ind=inicio_ind,
        cantidad=cant,
        entrenamiento=ent,
    )
    return {
        "ok": True,
        "tipo": t,
        "tipo_documento": t,
        "anio": anio_eff,
        "entrenamiento": ent,
        "es_entrenamiento": ent,
        "cantidad": cant,
        "es_dual": es_os_dual(t, anio_eff),
        "lote_numero": lote_use,
        "inicio_individual": inicio_ind,
        "fin_individual": fin_ind,
        "folios": folios,
        "folios_preview": folios,
        "folio_inicial": folios[0],
        "resumen_preview": resumen,
        "rango_lote": resumen if cant > 1 else None,
    }


# ── API SQLite (Pruebas aisladas / Soporte local) ─────────────────────────────

def previsualizar_folios_2027_sqlite(
    conn: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
) -> dict[str, Any]:
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)
    ent_i = 1 if ent else 0

    ul = 0
    ui = 0
    try:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT ultimo_lote, ultimo_individual
            FROM secuencias_folios
            WHERE anio = ? AND tipo_documento = ? AND es_entrenamiento = ?
            """,
            (anio_eff, t, ent_i),
        ).fetchone()
        if row:
            ul = int(row[0] or 0)
            ui = int(row[1] or 0)
    except Exception:
        pass

    ord_ul, ord_ui = _leer_max_ordenes_sqlite(conn, tipo=t, anio=anio_eff, entrenamiento=ent)
    ul = max(ul, ord_ul)
    ui = max(ui, ord_ui)

    return _payload_preview(
        tipo=t,
        anio=anio_eff,
        entrenamiento=ent,
        cantidad=cant,
        ul=ul,
        ui=ui,
    )


def reservar_folios_2027_sqlite(
    conn: Any,
    *,
    tipo: str = "OS",
    cantidad: int = 1,
    anio: int = 2027,
    entrenamiento: bool = False,
    folio_inicial_manual: Optional[str] = None,
) -> dict[str, Any]:
    t = normalizar_tipo_documento(tipo)
    anio_eff = int(anio)
    cant = max(1, min(100, int(cantidad or 1)))
    ent = bool(entrenamiento)
    ent_i = 1 if ent else 0
    now_str = _now_mx_naive().isoformat(timespec="seconds")

    asegurar_secuencias_folios_sqlite(conn)
    cur = conn.cursor()
    started_tx = False
    if not getattr(conn, "in_transaction", False):
        cur.execute("BEGIN IMMEDIATE")
        started_tx = True

    try:
        cur.execute(
            """
            INSERT OR IGNORE INTO secuencias_folios (
                anio, tipo_documento, es_entrenamiento, ultimo_lote, ultimo_individual, updated_at
            ) VALUES (?, ?, ?, 0, 0, ?)
            """,
            (anio_eff, t, ent_i, now_str),
        )
        row = cur.execute(
            """
            SELECT ultimo_lote, ultimo_individual
            FROM secuencias_folios
            WHERE anio = ? AND tipo_documento = ? AND es_entrenamiento = ?
            """,
            (anio_eff, t, ent_i),
        ).fetchone()
        ul = int(row[0] or 0) if row else 0
        ui = int(row[1] or 0) if row else 0

        ord_ul, ord_ui = _leer_max_ordenes_sqlite(conn, tipo=t, anio=anio_eff, entrenamiento=ent)
        ul = max(ul, ord_ul)
        ui = max(ui, ord_ui)

        lote_use, inicio_ind = _resolver_inicio_manual_seguro(
            tipo=t,
            anio=anio_eff,
            entrenamiento=ent,
            ul=ul,
            ui=ui,
            folio_inicial_manual=folio_inicial_manual,
        )
        fin_ind = inicio_ind + cant - 1

        cur.execute(
            """
            UPDATE secuencias_folios
            SET ultimo_lote = MAX(ultimo_lote, ?),
                ultimo_individual = MAX(ultimo_individual, ?),
                updated_at = ?
            WHERE anio = ? AND tipo_documento = ? AND es_entrenamiento = ?
            """,
            (lote_use, fin_ind, now_str, anio_eff, t, ent_i),
        )
        if started_tx:
            conn.commit()
    except Exception:
        if started_tx:
            try:
                conn.rollback()
            except Exception:
                pass
        raise

    folios, resumen = formatear_lista_y_resumen_2027(
        t,
        anio_eff,
        lote_num=lote_use,
        inicio_ind=inicio_ind,
        cantidad=cant,
        entrenamiento=ent,
    )
    return {
        "ok": True,
        "tipo": t,
        "tipo_documento": t,
        "anio": anio_eff,
        "entrenamiento": ent,
        "es_entrenamiento": ent,
        "cantidad": cant,
        "es_dual": es_os_dual(t, anio_eff),
        "lote_numero": lote_use,
        "inicio_individual": inicio_ind,
        "fin_individual": fin_ind,
        "folios": folios,
        "folios_preview": folios,
        "folio_inicial": folios[0],
        "resumen_preview": resumen,
        "rango_lote": resumen if cant > 1 else None,
    }
