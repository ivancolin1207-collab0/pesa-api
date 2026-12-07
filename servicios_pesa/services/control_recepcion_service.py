# -*- coding: utf-8 -*-
"""
control_recepcion_service.py — Lógica de negocio, RBAC, consultas ligeras y
exportación Excel (.xlsx) del módulo "Control de Recepción" (Servicios PESA v4.1.0).

Fuente única de verdad compartida entre:
  - Backend FastAPI (pesa_api/routers/control_recepcion.py)
  - Escritorio Windows PyQt6 (servicios_pesa/ui/widgets/control_recepcion_tab.py)
  - Pruebas automatizadas

Sin dependencias de PyQt6 (100% headless-safe para Linux/Render).
"""
from __future__ import annotations

import logging
import re
import unicodedata
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Zona horaria corporativa (America/Mexico_City) ────────────────────────────
try:
    from zoneinfo import ZoneInfo
    _TZ_MX = ZoneInfo("America/Mexico_City")
except Exception:
    _TZ_MX = None


def now_mexico_naive() -> datetime:
    """Retorna fecha/hora local de Ciudad de México (naive para TIMESTAMP PostgreSQL)."""
    if _TZ_MX is not None:
        return datetime.now(_TZ_MX).replace(tzinfo=None)
    return datetime.now()


def now_mexico_iso() -> str:
    """Retorna fecha/hora actual de Ciudad de México en formato ISO."""
    if _TZ_MX is not None:
        return datetime.now(_TZ_MX).isoformat(timespec="seconds")
    return datetime.now().isoformat(timespec="seconds")


# ── Helpers RBAC unificados ──────────────────────────────────────────────────
_ADMIN_ROLES_SET = frozenset({
    "admin", "administrador", "superadmin", "jefe", "gerente", "gerencia", "direccion",
})
_RECEPCION_ROLES_SET = frozenset({
    "recepcion", "recepcionista", "facturacion",
})
_GLOBAL_ADMIN_USERNAMES = frozenset({"ivancolin1207"})


def _norm_txt(val: Any) -> str:
    s = str(val or "").strip().lower()
    if not s:
        return ""
    s = "".join(
        ch for ch in unicodedata.normalize("NFD", s)
        if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", s).strip()


def _extract_role_tokens(rol_o_user: Any) -> tuple[str, list[str]]:
    """Extrae (username, lista_de_roles_normalizados) de un str o dict de usuario."""
    if not rol_o_user:
        return "", []
    if isinstance(rol_o_user, dict):
        username = str(rol_o_user.get("username") or rol_o_user.get("usuario") or "").strip().lower()
        raw_list: list[str] = []
        for k in ("role", "rol"):
            v = rol_o_user.get(k)
            if v:
                raw_list.append(str(v))
        roles_raw = rol_o_user.get("roles")
        if isinstance(roles_raw, str) and roles_raw.strip():
            s = roles_raw.strip()
            if s.startswith("["):
                try:
                    import json as _json
                    parsed = _json.loads(s)
                    if isinstance(parsed, list):
                        raw_list.extend(str(x) for x in parsed if x)
                except Exception:
                    raw_list.append(s)
            elif s.startswith("{"):
                raw_list.extend(p.strip().strip('"') for p in s.strip("{}").split(",") if p.strip())
            else:
                raw_list.extend(p.strip() for p in s.split(",") if p.strip())
        elif isinstance(roles_raw, (list, tuple, set)):
            raw_list.extend(str(x) for x in roles_raw if x)
        return username, [_norm_txt(r) for r in raw_list if _norm_txt(r)]
    if isinstance(rol_o_user, (list, tuple, set)):
        return "", [_norm_txt(r) for r in rol_o_user if _norm_txt(r)]
    tok = _norm_txt(rol_o_user)
    return "", ([tok] if tok else [])


def es_admin(rol_o_user: Any) -> bool:
    """True para {'admin', 'administrador', 'superadmin', 'jefe', 'gerente'} (sin distinción de acentos)."""
    username, tokens = _extract_role_tokens(rol_o_user)
    if username in _GLOBAL_ADMIN_USERNAMES:
        return True
    return any(t in _ADMIN_ROLES_SET or "admin" in t for t in tokens)


def es_recepcion(rol_o_user: Any) -> bool:
    """True para {'recepcion', 'recepción', 'recepcionista', 'facturacion', 'facturación'}."""
    _, tokens = _extract_role_tokens(rol_o_user)
    return any(t in _RECEPCION_ROLES_SET or "recepcion" in t or "facturacion" in t for t in tokens)


def puede_ver_control_recepcion(rol_o_user: Any) -> bool:
    """Únicamente ADMIN y RECEPCION pueden ver y operar Control de Recepción."""
    return es_admin(rol_o_user) or es_recepcion(rol_o_user)


# ── DDL idempotente (PostgreSQL y SQLite) ─────────────────────────────────────
DDL_CONTROL_RECEPCION_PG = """
CREATE TABLE IF NOT EXISTS control_recepcion (
    grupo_key             TEXT PRIMARY KEY,
    factura_estatus       TEXT DEFAULT 'PENDIENTE',
    certificado_bs        TEXT,
    confirmacion_os       BOOLEAN DEFAULT FALSE,
    confirmacion_os_por   TEXT,
    confirmacion_os_fecha TIMESTAMP,
    check_escaneada_manual BOOLEAN,
    notas_recepcion       TEXT,
    updated_at            TIMESTAMP DEFAULT NOW(),
    updated_by            TEXT
)
"""

DDL_CONTROL_RECEPCION_IDX_PG = (
    "CREATE INDEX IF NOT EXISTS idx_control_recepcion_updated_at ON control_recepcion (updated_at DESC)"
)

DDL_CONTROL_RECEPCION_SQLITE = """
CREATE TABLE IF NOT EXISTS control_recepcion (
    grupo_key              TEXT PRIMARY KEY,
    factura_estatus        TEXT DEFAULT 'PENDIENTE',
    certificado_bs         TEXT,
    confirmacion_os        INTEGER DEFAULT 0,
    confirmacion_os_por    TEXT,
    confirmacion_os_fecha  TEXT,
    check_escaneada_manual INTEGER,
    notas_recepcion        TEXT,
    updated_at             TEXT,
    updated_by             TEXT
)
"""

# ── Reglas de Certificado de B&S y Etiquetas ──────────────────────────────────
_MESES_ES = (
    "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)

_CERRADAS_SET = frozenset({
    "CERRADO", "CERRADA", "COMPLETADA", "COMPLETADA_DIGITAL",
    "COMPLETADA_FISICA", "ESCANEADA", "FIRMADA", "TERMINADA",
})
_CANCELADAS_SET = frozenset({"CANCELADA", "CANCELADO", "NO_UTILIZADA"})


def formatear_fecha_corta_es(fecha_raw: Any) -> str:
    """Convierte '2026-11-30' / date -> '30-nov'."""
    if not fecha_raw:
        return "—"
    if isinstance(fecha_raw, datetime):
        d = fecha_raw.date()
    elif isinstance(fecha_raw, date):
        d = fecha_raw
    else:
        s = str(fecha_raw).strip().split("T")[0].split(" ")[0]
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
        if not m:
            return s or "—"
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return s
    return f"{d.day:02d}-{_MESES_ES[d.month - 1]}"


def normalizar_fecha_iso(fecha_raw: Any) -> str:
    """Convierte cualquier representación de fecha a 'YYYY-MM-DD'."""
    if not fecha_raw:
        return ""
    if isinstance(fecha_raw, datetime):
        return fecha_raw.date().isoformat()
    if isinstance(fecha_raw, date):
        return fecha_raw.isoformat()
    s = str(fecha_raw).strip()
    if "T" in s:
        s = s.split("T")[0]
    if " " in s:
        s = s.split(" ")[0]
    return s


def requiere_certificado_bs(
    tipo_servicio: Any,
    folio_os: str = "",
    numero_cca: Any = "",
    numero_dve: Any = "",
) -> bool:
    """
    Regla oficial Básculas PESA:
      - Devuelve True si el servicio incluye Calibración, CCA, Inspección o DVE
        (o si ya posee folio CCA/DVE capturado).
      - Devuelve False para Ajuste puro, Revisión de básculas/celdas, Remisión de
        refacciones (RMA), Observaciones (OSOB/OSOCC) y Levantamientos (LP/LV).
    """
    folio_up = str(folio_os or "").strip().upper()
    if folio_up.startswith(("RMA-", "RE-", "OSOB-", "OSOCC-", "LP-", "LV-")):
        return False

    if str(numero_cca or "").strip() or str(numero_dve or "").strip():
        return True

    ts = _norm_txt(tipo_servicio)
    if not ts:
        return False

    # Palabras clave que SIEMPRE implican emisión de certificado B&S (CCA / DVE)
    if any(k in ts for k in ("calibrac", "inspecc", "verificac")):
        return True
    if re.search(r"\b(cca|dve)\b", ts):
        return True
    return False


def calcular_certificado_bs(
    valor_guardado: Any,
    tipo_servicio: Any,
    folio_os: str = "",
    numero_cca: Any = "",
    numero_dve: Any = "",
) -> str:
    """
    Calcula el valor visible/operativo de 'Certificado de B&S':
      - Si el usuario ya capturó un valor explícito en control_recepcion (folio, 'ENTREGADO', 'N/A', etc.),
        se respeta ese valor.
      - Si está vacío / NULL:
          * 'PENDIENTE' si requiere_certificado_bs(...) es True.
          * 'N/A' en caso contrario.
    """
    val = str(valor_guardado or "").strip()
    if val:
        up = val.upper()
        if up in ("N/A", "NA", "NO APLICA"):
            return "N/A"
        if up == "PENDIENTE":
            return "PENDIENTE"
        return val
    return "PENDIENTE" if requiere_certificado_bs(tipo_servicio, folio_os, numero_cca, numero_dve) else "N/A"


def normalizar_factura_estatus(valor_guardado: Any) -> str:
    """Normaliza el campo Factura (default 'PENDIENTE')."""
    val = str(valor_guardado or "").strip()
    if not val:
        return "PENDIENTE"
    up = val.upper()
    if up in ("PENDIENTE", "SIN FACTURAR"):
        return "PENDIENTE"
    if up in ("NA", "N/A", "NO APLICA"):
        return "N/A"
    return val


def formatear_tipo_servicio_recepcion(tipo_servicio: Any, folio_os: str = "") -> str:
    """Etiqueta descriptiva limpia compatible 1:1 con la hoja de Excel de Recepción."""
    folio_up = str(folio_os or "").strip().upper()
    raw = str(tipo_servicio or "").strip()
    ts = _norm_txt(raw)

    if folio_up.startswith("RMA-") or "remision" in ts or "refaccion" in ts:
        return "Remisión Refacciones"
    if folio_up.startswith("OSOCC-") or ("celda" in ts and ("observac" in ts or "diagnost" in ts or "revis" in ts)):
        return "Revisión Celdas"
    if folio_up.startswith("RE-"):
        return "Revisión básculas" if "bascula" in ts else "Revisión Celdas"
    if folio_up.startswith("OSOB-") or ("observac" in ts and "bascula" in ts):
        return "Revisión básculas"
    if folio_up.startswith("LP-"):
        return "Levantamiento Proyecto"
    if folio_up.startswith("LV-"):
        return "Levantamiento Metrológico"

    has_cal = "calibrac" in ts or bool(re.search(r"\bcca\b", ts))
    has_aju = "ajuste" in ts
    has_ins = "inspecc" in ts or bool(re.search(r"\bdve\b", ts))

    if has_cal and has_aju and has_ins:
        return "Ajuste, CCA y DVE"
    if has_cal and has_aju:
        return "Ajuste y CCA"
    if has_cal and has_ins:
        return "CCA y DVE"
    if has_aju and has_ins:
        return "Ajuste y DVE"
    if has_cal:
        return "Calibración (CCA)"
    if has_ins:
        return "Inspección (DVE)"
    if has_aju:
        return "Ajuste"
    if "revis" in ts and "bascula" in ts:
        return "Revisión básculas"
    if "revis" in ts and "celda" in ts:
        return "Revisión Celdas"
    return raw or "Servicio"


def _extraer_consecutivo_num(folio: str) -> int:
    m = re.search(r"-(\d+)$", str(folio or "").strip())
    return int(m.group(1)) if m else 0


def _normalizar_modalidad_label(modalidad: Any) -> str:
    m = _norm_txt(modalidad)
    if "fisic" in m:
        return "Físico"
    if "hibrid" in m:
        return "Híbrido"
    return "Digital"


def formatear_folios_asignados(folios: list[str], modalidad: Any = "Digital") -> str:
    """
    Formatea los folios únicos del grupo igual que la hoja de Excel:
      - 1 folio (o inicio == fin): 'OS-26-887 Físico' / 'OS-26-891 Digital' (NUNCA 'X a X')
      - N folios distintos:        'OS-26-892 a OS-26-893 Digital'
    """
    seen: dict[str, str] = {}
    for f in folios:
        s = str(f or "").strip()
        if s and s.upper() not in seen:
            seen[s.upper()] = s
    limpios = sorted(
        seen.values(),
        key=lambda f: (_extraer_consecutivo_num(f), f.upper()),
    )
    if not limpios:
        return "—"
    mod = _normalizar_modalidad_label(modalidad)
    if len(limpios) == 1 or limpios[0].upper() == limpios[-1].upper():
        return f"{limpios[0]} {mod}"
    return f"{limpios[0]} a {limpios[-1]} {mod}"


def _es_orden_cancelada(row: dict[str, Any]) -> bool:
    est = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    return est in _CANCELADAS_SET or est2 in _CANCELADAS_SET or est.startswith("CANCEL") or est2.startswith("CANCEL")


def _es_orden_cerrada(row: dict[str, Any]) -> bool:
    if _es_orden_cancelada(row):
        return False
    est = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    pend_firma = bool(row.get("pendiente_firma")) or est == "PENDIENTE_FIRMA" or est2 == "PENDIENTE_FIRMA"
    if pend_firma:
        return False
    return (
        est in _CERRADAS_SET
        or est2 in _CERRADAS_SET
        or bool(row.get("tiene_pdf"))
        or bool(row.get("tiene_adjunto"))
    )


def _orden_tiene_escaneo_o_pdf(row: dict[str, Any]) -> bool:
    if _es_orden_cancelada(row):
        return False
    if bool(row.get("tiene_pdf")) or bool(row.get("tiene_adjunto")):
        return True
    if str(row.get("pdf_url") or "").strip() or str(row.get("pdf_path") or "").strip():
        return True
    return False


def _es_orden_entrenamiento(row: dict[str, Any]) -> bool:
    """True si la orden pertenece a Modo Entrenamiento (debe excluirse de Recepción)."""
    val = row.get("es_entrenamiento")
    if isinstance(val, bool) and val:
        return True
    if str(val or "").strip().lower() in ("1", "true", "t", "si", "sí", "yes"):
        return True
    folio = str(row.get("folio_os") or row.get("folio") or "").strip().upper()
    if folio.startswith("ENT-"):
        return True
    id_lote = str(row.get("id_lote") or "").strip().upper()
    if id_lote.startswith("ENT-"):
        return True
    return False


# ── Agrupación automática de órdenes -> filas de Control de Recepción ────────
def agrupar_ordenes_control_recepcion(
    ordenes_rows: list[dict[str, Any]],
    overrides_by_key: Optional[dict[str, dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """
    Agrupa órdenes ligeras de PostgreSQL/SQLite por `grupo_key` (`id_lote` si pertenece
    a lote, o `folio_os` si es orden individual) y combina los campos administrativos
    guardados en `control_recepcion`.

    Garantiza:
      - Deduplicación estricta por `folio_os` (evita duplicación x2 por JOINs de catálogos).
      - Exclusión total de órdenes de Modo Entrenamiento (`es_entrenamiento=True` o `ENT-*`).
      - Conteos exactos (`no_os_realizadas + no_os_en_blanco <= cantidad_asignadas`).

    Retorna filas ordenadas por Fecha DESC y consecutivo DESC.
    """
    overrides = overrides_by_key or {}

    # 1) Deduplicación estricta por folio normalizado antes de agrupar
    dedup_by_folio: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for r in ordenes_rows:
        if not isinstance(r, dict):
            continue
        folio = str(r.get("folio_os") or r.get("folio") or "").strip()
        if not folio:
            continue
        if _es_orden_entrenamiento(r):
            continue
        fkey = folio.upper()
        prev = dedup_by_folio.get(fkey)
        if prev is None:
            dedup_by_folio[fkey] = r
        else:
            # Preferir la fila con mayor id o con PDF/adjunto/estado cerrado
            prev_score = (
                int(bool(prev.get("tiene_pdf") or prev.get("tiene_adjunto"))),
                int(_es_orden_cerrada(prev)),
                int(prev.get("id") or 0),
            )
            cur_score = (
                int(bool(r.get("tiene_pdf") or r.get("tiene_adjunto"))),
                int(_es_orden_cerrada(r)),
                int(r.get("id") or 0),
            )
            if cur_score > prev_score:
                dedup_by_folio[fkey] = r

    grupos: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for r in dedup_by_folio.values():
        folio = str(r.get("folio_os") or r.get("folio") or "").strip()
        id_lote = str(r.get("id_lote") or "").strip()
        if id_lote.lower() in ("none", "null", "0"):
            id_lote = ""
        gkey = id_lote if id_lote else folio
        grupos.setdefault(gkey, []).append(r)

    filas: list[dict[str, Any]] = []
    for gkey, items in grupos.items():
        # Ordenar las órdenes del grupo por consecutivo ascendente
        items_sorted = sorted(
            items,
            key=lambda x: (_extraer_consecutivo_num(str(x.get("folio_os") or "")), str(x.get("folio_os") or "")),
        )
        first = items_sorted[0]
        folios_lista = [str(x.get("folio_os") or x.get("folio") or "").strip() for x in items_sorted]
        es_lote = len(folios_lista) > 1 or bool(str(first.get("id_lote") or "").strip())

        # Fecha representativa: la más reciente del grupo
        fechas_iso = [normalizar_fecha_iso(x.get("fecha")) for x in items_sorted if normalizar_fecha_iso(x.get("fecha"))]
        fecha_iso = max(fechas_iso) if fechas_iso else ""
        fecha_corta = formatear_fecha_corta_es(fecha_iso)

        empresa = str(first.get("empresa") or first.get("cliente") or first.get("razon_social") or "Sin cliente").strip()
        responsable = str(first.get("responsable") or first.get("tecnico") or first.get("tecnico_nombre") or "Sin asignar").strip()
        modalidad_raw = str(first.get("modalidad") or "Digital").strip()
        modalidad_label = _normalizar_modalidad_label(modalidad_raw)

        # Tipo de servicio descriptivo (unir distintos si en el lote hubiese mixtos)
        tipos_raw = []
        for x in items_sorted:
            t_raw = str(x.get("tipo_servicio") or "").strip()
            if t_raw and t_raw not in tipos_raw:
                tipos_raw.append(t_raw)
        tipo_raw_ref = tipos_raw[0] if tipos_raw else ""
        tipo_servicio_label = formatear_tipo_servicio_recepcion(tipo_raw_ref, folios_lista[0] if folios_lista else "")

        # Detectar si CUALQUIER orden del grupo requiere Certificado de B&S
        alguno_requiere_bs = any(
            requiere_certificado_bs(
                x.get("tipo_servicio") or tipo_raw_ref,
                str(x.get("folio_os") or ""),
                x.get("numero_cca") or "",
                x.get("numero_dve") or "",
            )
            for x in items_sorted
        )
        cca_ref = next((str(x.get("numero_cca") or "").strip() for x in items_sorted if str(x.get("numero_cca") or "").strip()), "")
        dve_ref = next((str(x.get("numero_dve") or "").strip() for x in items_sorted if str(x.get("numero_dve") or "").strip()), "")

        # Conteos en vivo
        cantidad_asignadas = len(items_sorted)
        realizadas = 0
        canceladas = 0
        pendientes_sin_captura = 0
        pendientes_firma = 0
        escaneadas = 0
        activas = 0
        detalle_no_utilizadas: list[dict[str, str]] = []

        for x in items_sorted:
            if _es_orden_cancelada(x):
                canceladas += 1
                fol_c = str(x.get("folio_os") or x.get("folio") or "").strip()
                mot_c = str(
                    x.get("motivo_no_utilizada")
                    or x.get("motivo_cancelacion")
                    or ""
                ).strip()
                por_c = str(
                    x.get("motivo_no_utilizada_por")
                    or x.get("cancelada_por")
                    or ""
                ).strip()
                fec_raw = x.get("motivo_no_utilizada_fecha") or x.get("fecha_cancelacion") or ""
                fec_c = str(fec_raw).strip()[:16] if fec_raw else ""
                if fol_c:
                    detalle_no_utilizadas.append({
                        "folio": fol_c,
                        "motivo": mot_c or "Sin motivo registrado",
                        "por": por_c,
                        "fecha": fec_c,
                    })
                continue
            activas += 1
            if _orden_tiene_escaneo_o_pdf(x):
                escaneadas += 1
            if _es_orden_cerrada(x):
                realizadas += 1
            else:
                est_up = str(x.get("estado") or x.get("estatus") or "").strip().upper()
                if bool(x.get("pendiente_firma")) or est_up == "PENDIENTE_FIRMA":
                    pendientes_firma += 1
                else:
                    pendientes_sin_captura += 1

        no_os_en_blanco = canceladas + pendientes_sin_captura
        en_blanco_parts = []
        if canceladas:
            en_blanco_parts.append(f"{canceladas} cancelada(s)/no usada(s)")
        if pendientes_sin_captura:
            en_blanco_parts.append(f"{pendientes_sin_captura} asignada(s)/sin captura")
        if pendientes_firma:
            en_blanco_parts.append(f"{pendientes_firma} pendiente(s) de firma")
        observacion_en_blanco = " | ".join(
            f"{d['folio']}: {d['motivo']}" for d in detalle_no_utilizadas
        )
        en_blanco_desglose = " · ".join(en_blanco_parts) if en_blanco_parts else "Sin órdenes en blanco"
        if detalle_no_utilizadas:
            lineas_mot = "\n".join(f"• {d['folio']}: {d['motivo']}" for d in detalle_no_utilizadas)
            en_blanco_desglose = f"{en_blanco_desglose}\n{lineas_mot}"

        # Combinar con override administrativo en control_recepcion (buscar por gkey o primer folio)
        ov = overrides.get(gkey) or (overrides.get(folios_lista[0]) if folios_lista else None) or {}

        factura_val = normalizar_factura_estatus(ov.get("factura_estatus"))
        cert_bs_guardado = ov.get("certificado_bs")
        if cert_bs_guardado is not None and str(cert_bs_guardado).strip():
            cert_bs_val = calcular_certificado_bs(cert_bs_guardado, tipo_raw_ref, folios_lista[0] if folios_lista else "", cca_ref, dve_ref)
        else:
            cert_bs_val = "PENDIENTE" if alguno_requiere_bs else "N/A"

        confirmacion_os = bool(ov.get("confirmacion_os"))
        confirmacion_por = str(ov.get("confirmacion_os_por") or "").strip()
        confirmacion_fecha = str(ov.get("confirmacion_os_fecha") or "").strip()

        check_manual = ov.get("check_escaneada_manual")
        auto_escaneada = (activas > 0 and escaneadas >= activas)
        if check_manual is None:
            check_os_escaneada = auto_escaneada
        else:
            check_os_escaneada = bool(check_manual)

        check_escaneada_label = f"{escaneadas}/{activas}" if activas > 0 else "0/0"
        tiene_pdf_any = escaneadas > 0
        os_ids = [int(x["id"]) for x in items_sorted if x.get("id") is not None]
        max_cons = max((_extraer_consecutivo_num(f) for f in folios_lista), default=0)

        filas.append({
            "grupo_key": gkey,
            "es_lote": es_lote,
            "fecha": fecha_iso,
            "fecha_corta": fecha_corta,
            "empresa": empresa,
            "tipo_servicio": tipo_servicio_label,
            "tipo_servicio_raw": tipo_raw_ref,
            "cantidad_asignadas": cantidad_asignadas,
            "folios_asignados": formatear_folios_asignados(folios_lista, modalidad_label),
            "folios_lista": folios_lista,
            "os_ids": os_ids,
            "modalidad": modalidad_label,
            "responsable": responsable,
            "id_tecnico": first.get("id_tecnico"),
            "factura": factura_val,
            "factura_pendiente": factura_val.upper() == "PENDIENTE",
            "certificado_bs": cert_bs_val,
            "certificado_bs_pendiente": cert_bs_val.upper() == "PENDIENTE",
            "certificado_bs_aplica": alguno_requiere_bs,
            "confirmacion_os": confirmacion_os,
            "confirmacion_os_por": confirmacion_por,
            "confirmacion_os_fecha": confirmacion_fecha,
            "check_os_escaneada": check_os_escaneada,
            "check_escaneada_manual": check_manual,
            "escaneadas_count": escaneadas,
            "activas_count": activas,
            "check_os_escaneada_label": check_escaneada_label,
            "no_os_realizadas": realizadas,
            "no_os_en_blanco": no_os_en_blanco,
            "canceladas_count": canceladas,
            "pendientes_sin_captura_count": pendientes_sin_captura,
            "pendientes_firma_count": pendientes_firma,
            "en_blanco_desglose": en_blanco_desglose,
            "detalle_no_utilizadas": detalle_no_utilizadas,
            "observacion_en_blanco": observacion_en_blanco,
            "tiene_pdf": tiene_pdf_any,
            "notas_recepcion": str(ov.get("notas_recepcion") or "").strip(),
            "updated_at": str(ov.get("updated_at") or "").strip(),
            "updated_by": str(ov.get("updated_by") or "").strip(),
            "_sort_cons": max_cons,
        })

    # Ordenar por Fecha DESC y consecutivo DESC
    filas.sort(key=lambda f: (f["fecha"] or "", f["_sort_cons"], f["grupo_key"]), reverse=True)
    for f in filas:
        f.pop("_sort_cons", None)
    return filas


def calcular_kpis_control_recepcion(filas: list[dict[str, Any]]) -> dict[str, int]:
    """Calcula los 4 KPIs operativos del tablero Control de Recepción."""
    pend_factura = 0
    pend_cert_bs = 0
    sin_confirmar = 0
    faltan_escaneo = 0
    for f in filas:
        if f.get("factura_pendiente") or str(f.get("factura") or "").upper() == "PENDIENTE":
            pend_factura += 1
        if f.get("certificado_bs_pendiente") or str(f.get("certificado_bs") or "").upper() == "PENDIENTE":
            pend_cert_bs += 1
        if not bool(f.get("confirmacion_os")):
            sin_confirmar += 1
        if not bool(f.get("check_os_escaneada")):
            faltan_escaneo += 1
    return {
        "total_grupos": len(filas),
        "pendientes_factura": pend_factura,
        "certificados_bs_pendientes": pend_cert_bs,
        "cert_bs_pendientes": pend_cert_bs,
        "sin_confirmar_os": sin_confirmar,
        "faltan_escaneo": faltan_escaneo,
    }


def filtrar_filas_control_recepcion(
    filas: list[dict[str, Any]],
    q: str = "",
    solo_pendientes: bool = False,
    tecnico: str = "",
    kpi_filter: str = "",
) -> list[dict[str, Any]]:
    """Aplica búsqueda de texto, filtro de pendientes, técnico y filtro KPI en memoria."""
    q_norm = _norm_txt(q)
    tec_norm = _norm_txt(tecnico)
    out = []
    for f in filas:
        if solo_pendientes:
            es_pend = (
                bool(f.get("factura_pendiente"))
                or bool(f.get("certificado_bs_pendiente"))
                or not bool(f.get("confirmacion_os"))
                or not bool(f.get("check_os_escaneada"))
            )
            if not es_pend:
                continue
        if kpi_filter == "factura" and not bool(f.get("factura_pendiente")):
            continue
        if kpi_filter == "cert_bs" and not bool(f.get("certificado_bs_pendiente")):
            continue
        if kpi_filter == "confirmacion" and bool(f.get("confirmacion_os")):
            continue
        if kpi_filter == "escaneo" and bool(f.get("check_os_escaneada")):
            continue
        if tec_norm and tec_norm not in _norm_txt(f.get("responsable")):
            continue
        if q_norm:
            haystack = _norm_txt(
                f"{f.get('empresa', '')} {f.get('tipo_servicio', '')} "
                f"{f.get('folios_asignados', '')} {f.get('responsable', '')} "
                f"{f.get('factura', '')} {f.get('certificado_bs', '')} "
                f"{f.get('fecha', '')} {f.get('fecha_corta', '')} "
                f"{' '.join(f.get('folios_lista') or [])}"
            )
            if q_norm not in haystack:
                continue
        out.append(f)
    return out


# ── Exportación Excel (.xlsx) fiel 1:1 al formato de Recepción ───────────────
EXCEL_COLUMN_HEADERS = [
    "Empresa",
    "Tipo de Servicio",
    "Cantidad de OS asignadas",
    "Folio de OS asignados",
    "Responsable",
    "Factura",
    "Certificado de B&S",
    "Confirmación de OS",
    "Check OS escaneada",
    "No. OS realizadas",
    "No. OS en blanco",
    "Observación OS en blanco",
]


def exportar_control_recepcion_xlsx(filas: list[dict[str, Any]], output_path: str | Path) -> str:
    """
    Exporta las filas de Control de Recepción a un archivo Excel (.xlsx) con
    la estructura exacta de la hoja corporativa:
      - Filas separadoras por fecha (`Fecha | 30-nov`)
      - Las 11 columnas exactas (celeste en 1..7, verde claro en 8..11)
      - Celdas en rojo corporativo cuando Factura o Certificado de B&S estén pendientes
      - 'N/A' centrado neutro donde no aplica Certificado de B&S
      - Anchos de columna autoajustados.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Control de Recepción"
    ws.views.sheetView[0].showGridLines = True

    thin_side = Side(style="thin", color="333333")
    med_side = Side(style="medium", color="1D1D1F")
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    border_header = Border(left=thin_side, right=thin_side, top=med_side, bottom=med_side)

    fill_hdr_blue = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")
    fill_hdr_green = PatternFill(start_color="C6E0B4", end_color="C6E0B4", fill_type="solid")
    fill_date_lbl = PatternFill(start_color="F2F2F7", end_color="F2F2F7", fill_type="solid")
    fill_red_pend = PatternFill(start_color="E11D48", end_color="E11D48", fill_type="solid")
    fill_ok_soft = PatternFill(start_color="E8F5E9", end_color="E8F5E9", fill_type="solid")

    font_header = Font(name="Calibri", size=11, bold=True, color="111827")
    font_date = Font(name="Calibri", size=11, bold=True, color="111827")
    font_data = Font(name="Calibri", size=10, bold=False, color="111827")
    font_pend_white = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_na = Font(name="Calibri", size=10, bold=False, color="4B5563")
    font_ok = Font(name="Calibri", size=10, bold=True, color="166534")

    align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    # Agrupar filas por fecha manteniendo el orden recibido
    por_fecha: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for f in filas:
        key_f = f.get("fecha") or "Sin fecha"
        por_fecha.setdefault(key_f, []).append(f)

    row_idx = 1
    if not por_fecha:
        # Hoja vacía con encabezados exactos
        for col_i, h in enumerate(EXCEL_COLUMN_HEADERS, start=1):
            c = ws.cell(row=row_idx, column=col_i, value=h)
            c.font = font_header
            c.fill = fill_hdr_blue if col_i <= 7 else fill_hdr_green
            c.alignment = align_center
            c.border = border_header
        ws.row_dimensions[row_idx].height = 24
    else:
        for fecha_iso, grupo_filas in por_fecha.items():
            fecha_corta = grupo_filas[0].get("fecha_corta") or formatear_fecha_corta_es(fecha_iso)

            # Bloque de encabezado de fecha: Col 1 = "Fecha", Col 2 = "30-nov"
            c_lbl = ws.cell(row=row_idx, column=1, value="Fecha")
            c_val = ws.cell(row=row_idx, column=2, value=fecha_corta)
            c_lbl.font = font_date
            c_val.font = font_date
            c_lbl.fill = fill_date_lbl
            c_val.fill = fill_date_lbl
            c_lbl.alignment = align_center
            c_val.alignment = align_center
            c_lbl.border = border_cell
            c_val.border = border_cell
            ws.row_dimensions[row_idx].height = 21
            row_idx += 1

            # Fila de encabezados de las 11 columnas exactas
            for col_i, h in enumerate(EXCEL_COLUMN_HEADERS, start=1):
                c = ws.cell(row=row_idx, column=col_i, value=h)
                c.font = font_header
                c.fill = fill_hdr_blue if col_i <= 7 else fill_hdr_green
                c.alignment = align_center
                c.border = border_header
            ws.row_dimensions[row_idx].height = 26
            row_idx += 1

            # Filas de datos del día
            for f in grupo_filas:
                factura_raw = str(f.get("factura") or "PENDIENTE").strip()
                factura_pend = factura_raw.upper() == "PENDIENTE"
                cert_raw = str(f.get("certificado_bs") or "N/A").strip()
                cert_pend = cert_raw.upper() == "PENDIENTE"
                conf_ok = bool(f.get("confirmacion_os"))
                esc_ok = bool(f.get("check_os_escaneada"))
                esc_lbl = str(f.get("check_os_escaneada_label") or "")

                det_no_u = f.get("detalle_no_utilizadas") or []
                obs_blanco = str(f.get("observacion_en_blanco") or "").strip()
                if not obs_blanco and det_no_u:
                    obs_blanco = " | ".join(
                        f"{d.get('folio', '')}: {d.get('motivo', '')}"
                        for d in det_no_u
                        if isinstance(d, dict) and d.get("folio")
                    )

                vals = [
                    str(f.get("empresa") or ""),
                    str(f.get("tipo_servicio") or ""),
                    int(f.get("cantidad_asignadas") or 0),
                    str(f.get("folios_asignados") or ""),
                    str(f.get("responsable") or ""),
                    "Pendiente" if factura_pend else factura_raw,
                    "Pendiente" if cert_pend else cert_raw,
                    "Sí" if conf_ok else "",
                    (f"Sí ({esc_lbl})" if esc_lbl else "Sí") if esc_ok else (esc_lbl or ""),
                    int(f.get("no_os_realizadas") or 0),
                    int(f.get("no_os_en_blanco") or 0),
                    obs_blanco,
                ]
                for col_i, val in enumerate(vals, start=1):
                    cell = ws.cell(row=row_idx, column=col_i, value=val)
                    cell.border = border_cell
                    cell.font = font_data
                    cell.alignment = align_left if col_i in (1, 2, 4, 12) else align_center

                    if col_i == 6:  # Factura
                        if factura_pend:
                            cell.fill = fill_red_pend
                            cell.font = font_pend_white
                        elif factura_raw.upper() == "N/A":
                            cell.font = font_na
                        else:
                            cell.fill = fill_ok_soft
                            cell.font = font_ok
                    elif col_i == 7:  # Certificado de B&S
                        if cert_pend:
                            cell.fill = fill_red_pend
                            cell.font = font_pend_white
                        elif cert_raw.upper() == "N/A":
                            cell.font = font_na
                        else:
                            cell.fill = fill_ok_soft
                            cell.font = font_ok
                    elif col_i == 8 and conf_ok:
                        cell.fill = fill_ok_soft
                        cell.font = font_ok
                    elif col_i == 9 and esc_ok:
                        cell.fill = fill_ok_soft
                        cell.font = font_ok

                ws.row_dimensions[row_idx].height = 24
                row_idx += 1

            # Fila en blanco separadora entre días
            row_idx += 1

    # Autoajustar anchos de columna con límites ergonómicos
    min_widths = [24, 20, 14, 28, 18, 16, 18, 16, 18, 14, 14, 28]
    max_widths = [42, 28, 22, 38, 26, 24, 24, 20, 22, 18, 18, 52]
    for col_i in range(1, len(EXCEL_COLUMN_HEADERS) + 1):
        col_letter = get_column_letter(col_i)
        best = min_widths[col_i - 1]
        for r_i in range(1, ws.max_row + 1):
            v = ws.cell(row=r_i, column=col_i).value
            if v is not None:
                best = max(best, min(max_widths[col_i - 1], len(str(v)) + 4))
        ws.column_dimensions[col_letter].width = best

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    return str(out)


def exportar_control_recepcion_xlsx_bytes(filas: list[dict[str, Any]]) -> bytes:
    """Genera el libro .xlsx en memoria (mediante archivo temporal aislado) para descarga vía API."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_xlsx = Path(tmpdir) / "control_recepcion.xlsx"
        exportar_control_recepcion_xlsx(filas, tmp_xlsx)
        return tmp_xlsx.read_bytes()


# ── Repositorio síncrono PostgreSQL (para Windows PyQt6 en QThreadPool) ──────
_SQL_ORDENES_CONTROL_PG = """
SELECT sub.id,
       sub.folio_os,
       sub.fecha,
       sub.id_lote,
       sub.modalidad,
       sub.estado,
       sub.estatus,
       sub.pendiente_firma,
       sub.es_entrenamiento,
       sub.id_tecnico,
       sub.responsable,
       sub.empresa,
       sub.tipo_servicio,
       sub.numero_cca,
       sub.numero_dve,
       sub.tiene_pdf,
       sub.tiene_adjunto,
       sub.pdf_path,
       sub.pdf_url,
       sub.motivo_no_utilizada,
       sub.motivo_no_utilizada_por,
       sub.motivo_no_utilizada_fecha
FROM (
    SELECT DISTINCT ON (os.folio_os)
        os.id,
        os.folio_os,
        os.fecha,
        os.id_lote,
        os.modalidad,
        os.estado,
        COALESCE(os.estatus, os.estado) AS estatus,
        COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
        COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
        os.id_tecnico,
        COALESCE(tc.nombre_completo, 'Sin asignar') AS responsable,
        COALESCE(cl.razon_social, CASE WHEN os.folio_os ILIKE 'OSOCC-%%' THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA') ELSE 'Sin cliente' END) AS empresa,
        COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
        COALESCE(os.numero_cca, '') AS numero_cca,
        COALESCE(os.numero_dve, '') AS numero_dve,
        (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
         OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
        EXISTS(SELECT 1 FROM adjuntos_os adj WHERE adj.id_os = os.id) AS tiene_adjunto,
        os.pdf_path,
        os.pdf_url,
        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_no_utilizada,
        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS motivo_no_utilizada_por,
        COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS motivo_no_utilizada_fecha
    FROM ordenes_servicio os
    LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON os.id_tipo_servicio = ts.id
    WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
      AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'
      AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))
      AND (os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))
      {extra_where}
    ORDER BY os.folio_os, os.id DESC
) sub
ORDER BY sub.fecha DESC NULLS LAST, sub.id DESC
LIMIT %s
"""


class ControlRecepcionDesktopRepo:
    """Acceso ligero y thread-safe a PostgreSQL para la pestaña Control de Recepción en Windows."""

    _ddl_done: bool = False

    @classmethod
    def asegurar_tabla(cls, conn) -> None:
        if cls._ddl_done:
            return
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE")
            cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT")
            cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT")
            cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP")
            cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio(es_entrenamiento, fecha DESC)")
            cur.execute(DDL_CONTROL_RECEPCION_PG)
            cur.execute(DDL_CONTROL_RECEPCION_IDX_PG)
        conn.commit()
        cls._ddl_done = True

    @classmethod
    def fetch_control(
        cls,
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        q: str = "",
        solo_pendientes: bool = False,
        tecnico: str = "",
        kpi_filter: str = "",
        limit: int = 1200,
        periodo: Optional[str] = None,
        page: Optional[int] = None,
        page_size: int = 35,
    ) -> dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            params: dict[str, Any] = {
                "q": q or "",
                "solo_pendientes": bool(solo_pendientes),
                "tecnico": tecnico or "",
                "kpi_filter": kpi_filter or "",
                "limit": int(limit),
            }
            if periodo:
                params["periodo"] = str(periodo).strip().lower()
            if desde:
                params["desde"] = str(desde)[:10]
            if hasta:
                params["hasta"] = str(hasta)[:10]
            if page is not None:
                params["page"] = int(page)
                params["page_size"] = int(page_size)
            resp = api_client.get("/api/recepcion/control", params=params, timeout=(10.0, 35.0))
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                logger.error(
                    "Error Control de Recepción API GET /api/recepcion/control params=%s HTTP %s: %s",
                    params,
                    code,
                    detail or str(getattr(resp, "text", "") or "")[:300],
                )
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error al cargar Control de Recepción'}")
            payload = resp.json() or {}
            filas_res = list(payload.get("filas") or payload.get("items") or [])
            tec_res = list(payload.get("tecnicos") or payload.get("responsables") or [])
            payload.setdefault("filas", filas_res)
            payload.setdefault("items", filas_res)
            payload.setdefault("tecnicos", tec_res)
            payload.setdefault("responsables", tec_res)
            return payload

        from database.connection import db_pool

        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            where_parts: list[str] = []
            params: list[Any] = []
            if desde:
                where_parts.append("os.fecha::date >= %s::date")
                params.append(str(desde)[:10])
            if hasta:
                where_parts.append("os.fecha::date <= %s::date")
                params.append(str(hasta)[:10])
            extra_where = ("AND " + " AND ".join(where_parts)) if where_parts else ""
            params.append(int(limit))

            with conn.cursor() as cur:
                cur.execute(_SQL_ORDENES_CONTROL_PG.format(extra_where=extra_where), tuple(params))
                cols = [d[0] for d in cur.description]
                ordenes_rows = [dict(zip(cols, row)) for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os,
                           confirmacion_os_por, confirmacion_os_fecha, check_escaneada_manual,
                           notas_recepcion, updated_at, updated_by
                    FROM control_recepcion
                    """
                )
                ov_cols = [d[0] for d in cur.description]
                overrides = {
                    str(r[0]): dict(zip(ov_cols, r))
                    for r in cur.fetchall()
                    if r and r[0]
                }

            all_filas = agrupar_ordenes_control_recepcion(ordenes_rows, overrides)
            kpis = calcular_kpis_control_recepcion(all_filas)
            tecnicos_unicos = sorted({f["responsable"] for f in all_filas if f.get("responsable")})
            filas_filtradas = filtrar_filas_control_recepcion(
                all_filas,
                q=q,
                solo_pendientes=solo_pendientes,
                tecnico=tecnico,
                kpi_filter=kpi_filter,
            )
            p_size = max(1, int(page_size or 35))
            total_f = len(filas_filtradas)
            total_pages = max(1, (total_f + p_size - 1) // p_size)
            if page is not None:
                p_cur = max(1, min(int(page), total_pages))
                start = (p_cur - 1) * p_size
                filas_out = filas_filtradas[start:start + p_size]
            else:
                p_cur = 1
                filas_out = filas_filtradas
            return {
                "ok": True,
                "total": total_f,
                "total_sin_filtro": len(all_filas),
                "page": p_cur,
                "page_size": p_size,
                "total_pages": total_pages,
                "kpis": kpis,
                "tecnicos": tecnicos_unicos,
                "responsables": tecnicos_unicos,
                "filas": filas_out,
                "items": filas_out,
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def patch_grupo(
        cls,
        grupo_key: str,
        updates: dict[str, Any],
        updated_by: str,
    ) -> dict[str, Any]:
        gkey = str(grupo_key or "").strip()
        if not gkey:
            raise ValueError("grupo_key vacío")

        from services.api_client import api_client
        if api_client.should_use_api():
            from urllib.parse import quote
            path = f"/api/recepcion/control/{quote(gkey, safe='')}"
            resp = api_client.patch(
                path,
                json_body=dict(updates or {}),
                timeout=(10.0, 30.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                logger.error(
                    "Error Control de Recepción API PATCH %s HTTP %s: %s",
                    path,
                    code,
                    detail or str(getattr(resp, "text", "") or "")[:300],
                )
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error actualizando grupo'}")
            return resp.json() or {}

        from database.connection import db_pool

        now_mx = now_mexico_naive()
        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT factura_estatus, certificado_bs, confirmacion_os,
                           confirmacion_os_por, confirmacion_os_fecha,
                           check_escaneada_manual, notas_recepcion
                    FROM control_recepcion
                    WHERE grupo_key = %s
                    """,
                    (gkey,),
                )
                prev = cur.fetchone()
                cur_factura = prev[0] if prev else "PENDIENTE"
                cur_cert = prev[1] if prev else None
                cur_conf = bool(prev[2]) if prev else False
                cur_conf_por = prev[3] if prev else None
                cur_conf_fecha = prev[4] if prev else None
                cur_chk = prev[5] if prev else None
                cur_notas = prev[6] if prev else None

                if "factura_estatus" in updates:
                    cur_factura = normalizar_factura_estatus(updates["factura_estatus"])
                if "certificado_bs" in updates:
                    raw_c = updates["certificado_bs"]
                    cur_cert = (str(raw_c).strip() or None) if raw_c is not None else None
                if "confirmacion_os" in updates:
                    cur_conf = bool(updates["confirmacion_os"])
                    if cur_conf:
                        cur_conf_por = updated_by
                        cur_conf_fecha = now_mx
                    else:
                        cur_conf_por = None
                        cur_conf_fecha = None
                if "check_escaneada_manual" in updates:
                    raw_chk = updates["check_escaneada_manual"]
                    cur_chk = None if raw_chk is None else bool(raw_chk)
                if "notas_recepcion" in updates:
                    raw_n = updates["notas_recepcion"]
                    cur_notas = str(raw_n).strip() if raw_n is not None else ""

                cur.execute(
                    """
                    INSERT INTO control_recepcion (
                        grupo_key, factura_estatus, certificado_bs,
                        confirmacion_os, confirmacion_os_por, confirmacion_os_fecha,
                        check_escaneada_manual, notas_recepcion, updated_at, updated_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (grupo_key) DO UPDATE SET
                        factura_estatus        = EXCLUDED.factura_estatus,
                        certificado_bs         = EXCLUDED.certificado_bs,
                        confirmacion_os        = EXCLUDED.confirmacion_os,
                        confirmacion_os_por    = EXCLUDED.confirmacion_os_por,
                        confirmacion_os_fecha  = EXCLUDED.confirmacion_os_fecha,
                        check_escaneada_manual = EXCLUDED.check_escaneada_manual,
                        notas_recepcion        = EXCLUDED.notas_recepcion,
                        updated_at             = EXCLUDED.updated_at,
                        updated_by             = EXCLUDED.updated_by
                    """,
                    (
                        gkey, cur_factura, cur_cert,
                        cur_conf, cur_conf_por, cur_conf_fecha,
                        cur_chk, cur_notas, now_mx, updated_by,
                    ),
                )
            conn.commit()
            return {
                "ok": True,
                "grupo_key": gkey,
                "factura_estatus": cur_factura,
                "certificado_bs": cur_cert,
                "confirmacion_os": cur_conf,
                "confirmacion_os_por": cur_conf_por or "",
                "confirmacion_os_fecha": cur_conf_fecha.isoformat(timespec="seconds") if cur_conf_fecha else "",
                "check_escaneada_manual": cur_chk,
                "notas_recepcion": cur_notas or "",
                "updated_at": now_mx.isoformat(timespec="seconds"),
                "updated_by": updated_by,
            }
        finally:
            db_pool.release_connection(conn)
