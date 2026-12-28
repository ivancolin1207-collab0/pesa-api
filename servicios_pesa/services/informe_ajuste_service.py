# -*- coding: utf-8 -*-
"""Servicio y repositorios para Informes de Servicio (Ajuste) y Catálogo de Patrones.

Compartido entre FastAPI (`pesa_api`) y Desktop PyQt6 (`servicios_pesa`).
Gestiona:
  - DDL idempotente PostgreSQL y SQLite (`cat_tecnicos` columnas de firma,
    `patrones_pesas`, `informes_servicio`) + seed oficial de 11 juegos de pesas.
  - Consecutivo independiente de informes (`P2935`+, `ENT-P0001`+ en entrenamiento).
  - Precarga automática desde una Orden de Servicio de Ajuste existente.
  - Revisión y estampado automático de la firma guardada del revisor (Admin / Logística / Recepción).
  - Generación de PDF de 2 páginas (`informe_ajuste_pdf.py`) y envío por correo con CC a recepción.
"""
from __future__ import annotations

import base64
import html as _html
import io
import json
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import threading
import unicodedata
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
from decimal import Decimal, ROUND_HALF_UP
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple

from nom010_engine import (
    _to_decimal_flexible,
    actualizar_observaciones_con_max_prima,
    clasificar_instrumento_nom010,
    evaluar_mediciones_nom010,
    generar_leyenda_max_prima,
    normalizar_clase_exactitud,
    normalizar_intervalos,
    parse_intervalos_lista,
)
from informe_ajuste_pdf import generar_pdf_informe_ajuste

logger = logging.getLogger("informe_ajuste_service")

RECEPCION_EMAIL = "recepcion@basculaspesa.com.mx"
CORREO_RECEPCION_DEFAULT = RECEPCION_EMAIL


def obtener_correo_recepcion() -> str:
    """Retorna el correo configurado para copia automática a Recepción."""
    val = str(os.getenv("CORREO_RECEPCION") or os.getenv("PESA_CORREO_RECEPCION") or "").strip()
    return val or CORREO_RECEPCION_DEFAULT
DEFAULT_TRAZABILIDAD = (
    "Trazabilidad metrológica al CENAM mediante certificados de calibración vigentes conforme a NMX-CH-7550 / NOM-EM-020-SE-2020."
)
DEFAULT_METODO_AJUSTE = "Comparación directa con pesas patrón"
DEFAULT_NORMA_APLICABLE = "NOM-010-SCFI-1994"

ESTADO_BORRADOR = "BORRADOR"
ESTADO_PENDIENTE_REVISION = "PENDIENTE_REVISION"
ESTADO_APROBADO = "APROBADO"
ESTADO_SIN_INFORME = "SIN_INFORME"
ESTADO_APROBADOS_Y_ENVIADOS = "APROBADOS_Y_ENVIADOS"

CLAVE_CONSECUTIVO_PROD = "INFORME_AJUSTE"
CLAVE_CONSECUTIVO_ENT = "INFORME_AJUSTE_ENT"
DEFAULT_PREFIJO_PROD = "P"
DEFAULT_SIGUIENTE_PROD = 2935
DEFAULT_PREFIJO_ENT = "ENT-P"
DEFAULT_SIGUIENTE_ENT = 1
_SQLITE_CONSECUTIVO_LOCK = threading.RLock()
_PREFIJOS_DOCUMENTO_EXCLUIDOS = (
    "OSOCC-",
    "OSOB-",
    "OSOI-",
    "OSOCS-",
    "RE-",
    "RMA-",
    "LP-",
    "LV-",
    "ENT-OSOCC-",
    "ENT-OSOB-",
    "ENT-OSOI-",
    "ENT-OSOCS-",
    "ENT-RE-",
    "ENT-RMA-",
    "ENT-LP-",
    "ENT-LV-",
)


def ahora_mexico_naive() -> datetime:
    """Retorna fecha/hora actual en America/Mexico_City sin tzinfo para PostgreSQL TIMESTAMP."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("America/Mexico_City")).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.now(timezone(timedelta(hours=-6))).replace(tzinfo=None)


class SinFirmaRevisorError(ValueError):
    """Error explícito cuando el revisor (Admin/Logística/Recepción) aún no tiene firma."""


_PUESTOS_GENERICOS_FIRMA = frozenset({
    "",
    "administrador",
    "admin",
    "superadmin",
    "usuario",
    "control de calidad",
    "recepcion",
    "logistica",
    "tecnico",
    "servicio",
    "revisor",
})


def _norm_txt_sin_acentos(val: Optional[str]) -> str:
    txt = unicodedata.normalize("NFD", str(val or "").strip())
    ascii_txt = "".join(ch for ch in txt if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", ascii_txt).strip().lower()


def es_puesto_generico_firma(val: Optional[str]) -> bool:
    return _norm_txt_sin_acentos(val) in _PUESTOS_GENERICOS_FIRMA


def _embellecer_puesto_kpi(val: Optional[str]) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    norm = _norm_txt_sin_acentos(s)
    if norm == "jefe de servicio":
        return "Jefe de Servicio"
    if norm == "tecnico de servicio":
        return "Técnico de Servicio"
    return s


def _match_kpi_puesto_en_filas(
    rows: Any,
    usuario_id: Optional[int],
    nombre: Optional[str],
) -> str:
    if not rows:
        return ""
    uid_int: Optional[int] = None
    try:
        if usuario_id is not None and int(usuario_id) > 0:
            uid_int = int(usuario_id)
    except Exception:
        uid_int = None

    items = []
    for r in rows:
        try:
            d = dict(r)
        except Exception:
            d = {
                "usuario_id": r[0] if len(r) > 0 else None,
                "nombre_completo": r[1] if len(r) > 1 else "",
                "puesto": r[2] if len(r) > 2 else "",
            }
        items.append(d)

    if uid_int is not None:
        for d in items:
            try:
                if d.get("usuario_id") is not None and int(d["usuario_id"]) == uid_int:
                    p = str(d.get("puesto") or "").strip()
                    if p:
                        return p
            except Exception:
                pass

    nom_norm = _norm_txt_sin_acentos(nombre)
    if not nom_norm:
        return ""

    for d in items:
        if _norm_txt_sin_acentos(d.get("nombre_completo")) == nom_norm:
            p = str(d.get("puesto") or "").strip()
            if p:
                return p

    toks_q = {t for t in nom_norm.split() if len(t) >= 2}
    if len(toks_q) >= 2:
        for d in items:
            toks_r = {t for t in _norm_txt_sin_acentos(d.get("nombre_completo")).split() if len(t) >= 2}
            if toks_r and (toks_q <= toks_r or toks_r <= toks_q):
                p = str(d.get("puesto") or "").strip()
                if p:
                    return p
    return ""


def seleccionar_puesto_firmante(
    *,
    puesto_firma: Optional[str],
    kpi_puesto: Optional[str],
    puesto_guardado: Optional[str] = None,
    es_revisor: bool = False,
) -> str:
    """Prioridad: puesto_firma no genérico -> kpi_global_personal.puesto -> puesto_guardado no genérico -> fallback."""
    pf = str(puesto_firma or "").strip()
    if pf and not es_puesto_generico_firma(pf):
        return _embellecer_puesto_kpi(pf)

    kp = str(kpi_puesto or "").strip()
    if kp and not es_puesto_generico_firma(kp):
        return _embellecer_puesto_kpi(kp)

    pg = str(puesto_guardado or "").strip()
    if pg and not es_puesto_generico_firma(pg):
        return _embellecer_puesto_kpi(pg)

    return "Jefe de Servicio" if es_revisor else "Técnico de Servicio"


async def resolver_puesto_firmante_async(
    db: Any,
    *,
    usuario_id: Optional[int] = None,
    nombre: Optional[str] = None,
    puesto_guardado: Optional[str] = None,
    es_revisor: bool = False,
) -> str:
    puesto_firma = ""
    uid_lookup = usuario_id
    nom_clean = str(nombre or "").strip()

    try:
        row_t = None
        if uid_lookup is not None and int(uid_lookup) > 0:
            row_t = await db.fetchrow(
                "SELECT id, COALESCE(nombre_completo, '') AS nombre_completo, "
                "COALESCE(NULLIF(TRIM(puesto_firma), ''), '') AS puesto_firma "
                "FROM cat_tecnicos WHERE id = $1 LIMIT 1",
                int(uid_lookup),
            )
        if not row_t and nom_clean:
            row_t = await db.fetchrow(
                "SELECT id, COALESCE(nombre_completo, '') AS nombre_completo, "
                "COALESCE(NULLIF(TRIM(puesto_firma), ''), '') AS puesto_firma "
                "FROM cat_tecnicos WHERE LOWER(TRIM(nombre_completo)) = LOWER(TRIM($1)) LIMIT 1",
                nom_clean,
            )
        if row_t:
            row_d = dict(row_t)
            if not uid_lookup and row_d.get("id"):
                uid_lookup = int(row_d["id"])
            if not nom_clean and row_d.get("nombre_completo"):
                nom_clean = str(row_d["nombre_completo"]).strip()
            puesto_firma = str(row_d.get("puesto_firma") or "").strip()
    except Exception:
        puesto_firma = ""

    if puesto_firma and not es_puesto_generico_firma(puesto_firma):
        return seleccionar_puesto_firmante(
            puesto_firma=puesto_firma,
            kpi_puesto="",
            puesto_guardado=puesto_guardado,
            es_revisor=es_revisor,
        )

    kpi_puesto = ""
    try:
        k_rows = await db.fetch(
            "SELECT usuario_id, COALESCE(nombre_completo, '') AS nombre_completo, "
            "COALESCE(NULLIF(TRIM(puesto), ''), '') AS puesto "
            "FROM kpi_global_personal WHERE COALESCE(activo, TRUE) = TRUE"
        )
        kpi_puesto = _match_kpi_puesto_en_filas(k_rows, uid_lookup, nom_clean)
    except Exception:
        kpi_puesto = ""

    return seleccionar_puesto_firmante(
        puesto_firma=puesto_firma,
        kpi_puesto=kpi_puesto,
        puesto_guardado=puesto_guardado,
        es_revisor=es_revisor,
    )


def resolver_puesto_firmante_sync(
    conn: Any,
    *,
    usuario_id: Optional[int] = None,
    nombre: Optional[str] = None,
    puesto_guardado: Optional[str] = None,
    es_revisor: bool = False,
) -> str:
    puesto_firma = ""
    uid_lookup = usuario_id
    nom_clean = str(nombre or "").strip()

    if conn is not None:
        try:
            with conn.cursor() as cur:
                row_t = None
                if uid_lookup is not None and int(uid_lookup) > 0:
                    cur.execute(
                        "SELECT id, COALESCE(nombre_completo, ''), COALESCE(NULLIF(TRIM(puesto_firma), ''), '') "
                        "FROM cat_tecnicos WHERE id = %s LIMIT 1",
                        (int(uid_lookup),),
                    )
                    row_t = cur.fetchone()
                if not row_t and nom_clean:
                    cur.execute(
                        "SELECT id, COALESCE(nombre_completo, ''), COALESCE(NULLIF(TRIM(puesto_firma), ''), '') "
                        "FROM cat_tecnicos WHERE LOWER(TRIM(nombre_completo)) = LOWER(TRIM(%s)) LIMIT 1",
                        (nom_clean,),
                    )
                    row_t = cur.fetchone()
                if row_t:
                    if not uid_lookup and row_t[0]:
                        uid_lookup = int(row_t[0])
                    if not nom_clean and row_t[1]:
                        nom_clean = str(row_t[1]).strip()
                    puesto_firma = str(row_t[2] or "").strip()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            puesto_firma = ""

    if puesto_firma and not es_puesto_generico_firma(puesto_firma):
        return seleccionar_puesto_firmante(
            puesto_firma=puesto_firma,
            kpi_puesto="",
            puesto_guardado=puesto_guardado,
            es_revisor=es_revisor,
        )

    kpi_puesto = ""
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT usuario_id, COALESCE(nombre_completo, ''), COALESCE(NULLIF(TRIM(puesto), ''), '') "
                    "FROM kpi_global_personal WHERE COALESCE(activo, TRUE) = TRUE"
                )
                k_rows = cur.fetchall() or []
            kpi_puesto = _match_kpi_puesto_en_filas(k_rows, uid_lookup, nom_clean)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            kpi_puesto = ""

    return seleccionar_puesto_firmante(
        puesto_firma=puesto_firma,
        kpi_puesto=kpi_puesto,
        puesto_guardado=puesto_guardado,
        es_revisor=es_revisor,
    )

    error_code = "SIN_FIRMA_REVISOR"


def sanear_firma_png_b64(raw_b64: Any, *, max_bytes: int = 2 * 1024 * 1024) -> str:
    """Valida encabezado PNG (\\x89PNG) y aplana alfa sobre fondo #FFFFFF RGB."""
    s = str(raw_b64 or "").strip()
    if not s:
        raise ValueError("Se requiere una firma válida en formato Base64 PNG.")
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    s = re.sub(r"\s+", "", s)
    if not s:
        raise ValueError("La imagen de firma está vacía.")
    pad = (-len(s)) % 4
    if pad:
        s = s + ("=" * pad)
    try:
        raw_bytes = base64.b64decode(s, validate=False)
    except Exception as exc:
        raise ValueError(f"Firma Base64 inválida: {exc}") from exc
    if len(raw_bytes) > max_bytes:
        raise ValueError("La firma excede 2 MB.")
    if len(raw_bytes) < 24 or not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("La firma debe ser una imagen PNG válida (\\x89PNG).")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as im:
            im.load()
            if im.mode != "RGB":
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                flat = Image.alpha_composite(bg, rgba).convert("RGB")
            else:
                flat = im.copy()
            out_buf = io.BytesIO()
            flat.save(out_buf, format="PNG", optimize=True)
            return base64.b64encode(out_buf.getvalue()).decode("ascii")
    except Exception as exc:
        raise ValueError(f"No se pudo procesar el PNG de firma: {exc}") from exc


def parsear_fecha_iso(valor: Any) -> Optional[str]:
    """Convierte fecha/datetime o texto ('YYYY-MM-DD', 'DD/MM/YYYY', 'DD-MM-YYYY', ISO) a 'YYYY-MM-DD' seguro sin int(cadena)."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    s = str(valor).strip()
    if not s or s.lower() in ("none", "null", "nat", "-"):
        return None
    head = s[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(head, fmt).date().isoformat()
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except Exception:
            return None
    m2 = re.search(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", s)
    if m2:
        try:
            return date(int(m2.group(3)), int(m2.group(2)), int(m2.group(1))).isoformat()
        except Exception:
            return None
    return None


def parsear_float_seguro(valor: Any, default: Optional[float] = None) -> Optional[float]:
    if valor is None or isinstance(valor, bool):
        return default
    if isinstance(valor, (int, float)):
        return float(valor)
    s = str(valor).strip().replace(",", "")
    if not s:
        return default
    try:
        return float(s)
    except Exception:
        return default


def parsear_int_seguro(valor: Any, default: Optional[int] = None) -> Optional[int]:
    if valor is None or isinstance(valor, bool):
        return default
    if isinstance(valor, int):
        return valor
    s = str(valor).strip().replace(",", "")
    if not s:
        return default
    try:
        return int(s)
    except Exception:
        try:
            return int(float(s))
        except Exception:
            return default


def normalizar_nombre_tecnico(nombre: Any) -> str:
    s = str(nombre or "").strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u"), ("ñ", "n")):
        s = s.replace(a, b)
    return " ".join(s.split())


def coincide_tecnico_usuario(
    row_tec_id: Any,
    row_tec_nombre: Any,
    user_tec_id: Any = None,
    user_nombre: Any = "",
) -> bool:
    """Determina si una orden o informe pertenece al técnico autenticado."""
    rid = parsear_int_seguro(row_tec_id)
    uid = parsear_int_seguro(user_tec_id)
    if uid is not None and uid > 0 and rid is not None and rid > 0:
        if rid == uid:
            return True
    rn = normalizar_nombre_tecnico(row_tec_nombre)
    un = normalizar_nombre_tecnico(user_nombre)
    if un and rn:
        if rn == un or un in rn or rn in un:
            return True
    return False


def normalizar_estado_informe(estado: Any) -> str:
    """Normaliza estados actuales y heredados al flujo estricto SIN_INFORME / BORRADOR -> PENDIENTE_REVISION -> APROBADO."""
    s = str(estado or "").strip().upper()
    for a, b in (("Á", "A"), ("É", "E"), ("Í", "I"), ("Ó", "O"), ("Ú", "U")):
        s = s.replace(a, b)
    if s in ("SIN_INFORME", "SIN INFORME", "PENDIENTE_INFORME", "PENDIENTE DE INFORME"):
        return ESTADO_SIN_INFORME
    if s in ("APROBADO", "REVISADO Y FIRMADO", "REVISADO_Y_FIRMADO", "ENVIADO"):
        return ESTADO_APROBADO
    if s in ("PENDIENTE_REVISION", "PENDIENTE DE REVISION", "EN REVISION", "EN_REVISION"):
        return ESTADO_PENDIENTE_REVISION
    return ESTADO_BORRADOR


def _normalizar_rol_texto(rol_o_user: Any) -> str:
    if isinstance(rol_o_user, dict):
        raw = rol_o_user.get("rol") or rol_o_user.get("role") or rol_o_user.get("roles") or ""
    else:
        raw = str(rol_o_user or "")
    s = raw.strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        s = s.replace(a, b)
    if "admin" in s or "administrador" in s or "jefe" in s:
        return "admin"
    if "logist" in s:
        return "logistica"
    if "recep" in s:
        return "recepcion"
    if "calibr" in s:
        return "calibrador"
    if "inspect" in s:
        return "inspector"
    if "tec" in s or "serv" in s:
        return "servicio"
    return s


def puede_revisar_informe(rol_o_user: Any) -> bool:
    """Permite revisar/firmar informes únicamente a ADMIN, LOGÍSTICA y RECEPCIÓN."""
    return _normalizar_rol_texto(rol_o_user) in ("admin", "logistica", "recepcion")


def puede_gestionar_patrones(rol_o_user: Any) -> bool:
    """Permite crear/editar/desactivar patrones de referencia a ADMIN y LOGÍSTICA."""
    return _normalizar_rol_texto(rol_o_user) in ("admin", "logistica")


def es_admin_informes(rol_o_user: Any) -> bool:
    """Retorna True estrictamente para rol ADMIN / ADMINISTRADOR."""
    return _normalizar_rol_texto(rol_o_user) == "admin"


def formatear_folio_consecutivo(prefijo: str, numero: int, es_entrenamiento: bool = False) -> str:
    pref = str(prefijo or (DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD)).strip().upper()
    num = int(numero)
    if es_entrenamiento or pref.startswith("ENT-"):
        return f"{pref}{num:04d}"
    return f"{pref}{num}"


def validar_config_consecutivo(
    prefijo: Any,
    siguiente_numero: Any,
    *,
    es_entrenamiento: bool = False,
) -> Tuple[str, int]:
    """Valida formato estricto de prefijo alfanumérico corto y número inicial >= 1."""
    raw_pref = str(prefijo or "").strip().upper()
    if not raw_pref:
        raw_pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
    if not re.fullmatch(r"[A-Z0-9-]{1,12}", raw_pref):
        raise ValueError("El prefijo debe ser alfanumérico corto de 1 a 12 caracteres (ej. P o P-26-).")
    if es_entrenamiento and not raw_pref.startswith("ENT-"):
        raise ValueError("El consecutivo de entrenamiento debe comenzar con 'ENT-'.")
    if not es_entrenamiento and raw_pref.startswith("ENT-"):
        raise ValueError("El prefijo de producción no puede iniciar con 'ENT-'.")
    try:
        num = int(siguiente_numero)
    except (TypeError, ValueError):
        raise ValueError("El siguiente número consecutivo debe ser un entero positivo.")
    if num < 1 or num > 9_999_999:
        raise ValueError("El siguiente número consecutivo debe estar entre 1 y 9 999 999.")
    return raw_pref, num


def es_folio_os_para_informe_ajuste(
    folio_os: Any,
    tipo_servicio: Any = None,
    *,
    exigir_tipo_ajuste: bool = True,
) -> bool:
    """Acepta únicamente folios OS- / ENT-OS- reales cuyo tipo de servicio incluya Ajuste.

    Excluye explícitamente OSOCC, OSOB, RE, RMA, LP y LV.
    """
    fol = str(folio_os or "").strip().upper()
    if not fol:
        return False
    if any(fol.startswith(pref) for pref in _PREFIJOS_DOCUMENTO_EXCLUIDOS):
        return False
    if not (fol.startswith("OS-") or fol.startswith("ENT-OS-")):
        return False
    if exigir_tipo_ajuste and tipo_servicio is not None:
        ts = str(tipo_servicio).strip().lower()
        for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
            ts = ts.replace(a, b)
        if "ajuste" not in ts:
            return False
    return True


def es_informe_enviado_por_correo(row: Dict[str, Any]) -> bool:
    """Retorna True si el informe ya fue enviado al menos una vez por correo."""
    if not isinstance(row, dict):
        return False
    if bool(row.get("enviado_por_correo_flag")):
        return True
    if str(row.get("enviado_correo_at") or "").strip():
        return True
    if str(row.get("fecha_envio_correo") or "").strip():
        return True
    if bool(row.get("correo_enviado")):
        return True
    if row.get("ultimo_lote_envio_id") not in (None, "", 0, "0"):
        return True
    return False


def formatear_folios_resumen(folios: List[str]) -> str:
    """Resume los folios del lote de forma legible (`P2963 al P2956` o `P2955, P2954, ...`)."""
    limpios = [str(f or "").strip() for f in (folios or []) if str(f or "").strip()]
    if not limpios:
        return "—"
    if len(limpios) <= 4:
        return ", ".join(limpios)
    nums: List[Optional[int]] = []
    prefs: set[str] = set()
    for f in limpios:
        m = re.match(r"^([A-Za-z-]+?)(\d+)$", f.upper())
        if m:
            prefs.add(m.group(1))
            nums.append(int(m.group(2)))
        else:
            nums.append(None)
    if len(prefs) == 1 and all(n is not None for n in nums):
        ints = [int(n) for n in nums if n is not None]
        diffs = {ints[i + 1] - ints[i] for i in range(len(ints) - 1)}
        if diffs in ({-1}, {1}):
            return f"{limpios[0]} al {limpios[-1]}"
    return f"{limpios[0]} – {limpios[-1]} ({len(limpios)})"


def formatear_cliente_resumen(informes: List[Dict[str, Any]]) -> str:
    """Obtiene el cliente principal del lote y si hay más de uno agrega `(+N más)`."""
    clientes: List[str] = []
    vistos: set[str] = set()
    for inf in informes or []:
        c = str(inf.get("cliente_nombre") or inf.get("cliente") or "").strip()
        if not c:
            continue
        cl = c.lower()
        if cl not in vistos:
            vistos.add(cl)
            clientes.append(c)
    if not clientes:
        return "Cliente sin especificar"
    if len(clientes) == 1:
        return clientes[0]
    return f"{clientes[0]} (+{len(clientes) - 1} más)"


def generar_siguiente_codigo_lote_desde_lista(
    codigos_existentes: List[str],
    year_2d: Optional[str] = None,
) -> str:
    """Genera el siguiente código secuencial `ENV-{YY}-{NNNN}` sin colisión."""
    yy = str(year_2d or ahora_mexico_naive().strftime("%y")).strip()[-2:]
    prefix = f"ENV-{yy}-"
    max_seq = 0
    for c in codigos_existentes or []:
        cu = str(c or "").strip().upper()
        m = re.match(rf"^{re.escape(prefix)}(\d+)$", cu)
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def filtrar_y_unificar_bandeja(
    informes: List[Dict[str, Any]],
    os_pendientes: List[Dict[str, Any]],
    *,
    rol: str = "admin",
    user_tecnico_id: Optional[int] = None,
    user_nombre: str = "",
    filtro_texto: str = "",
    tecnico_filtro: str = "",
    estado_filtro: str = "",
    incluir_entrenamiento: bool = False,
    lotes_enviados_count: int = 0,
) -> Dict[str, Any]:
    """Unifica informes existentes y OS de Ajuste sin informe aplicando RBAC por rol y técnico."""
    es_revisor = puede_revisar_informe(rol)
    folios_con_informe: set[str] = set()
    unificados: List[Dict[str, Any]] = []

    for inf in informes or []:
        row = dict(inf)
        fol = str(row.get("folio_os") or "").strip().upper()
        num = str(row.get("numero_informe") or "").strip().upper()
        es_ent = bool(row.get("es_entrenamiento")) or fol.startswith("ENT-") or num.startswith("ENT-")
        if not incluir_entrenamiento and es_ent:
            continue
        if fol:
            folios_con_informe.add(fol)
        row["estado"] = normalizar_estado_informe(row.get("estado"))
        row["es_pendiente_sin_informe"] = False
        unificados.append(row)

    vistos_pend: set[str] = set()
    for os_r in os_pendientes or []:
        row_os = dict(os_r)
        fol_raw = str(row_os.get("folio_os") or "").strip()
        fol_up = fol_raw.upper()
        if not es_folio_os_para_informe_ajuste(fol_raw, row_os.get("tipo_servicio"), exigir_tipo_ajuste=True):
            continue
        if fol_up in folios_con_informe or fol_up in vistos_pend:
            continue
        es_ent = bool(row_os.get("es_entrenamiento")) or fol_up.startswith("ENT-")
        if not incluir_entrenamiento and es_ent:
            continue
        vistos_pend.add(fol_up)
        f_serv = parsear_fecha_iso(row_os.get("fecha_servicio") or row_os.get("fecha")) or ""
        unificados.append({
            "id": None,
            "os_id": row_os.get("os_id") or row_os.get("id"),
            "numero_informe": "",
            "folio_os": fol_raw,
            "cliente_id": row_os.get("cliente_id") or row_os.get("id_cliente"),
            "cliente_nombre": str(row_os.get("cliente_nombre") or row_os.get("cliente") or ""),
            "tecnico_id": row_os.get("tecnico_id") or row_os.get("id_tecnico"),
            "tecnico_nombre": str(row_os.get("tecnico_nombre") or row_os.get("tecnico") or ""),
            "tipo_servicio": str(row_os.get("tipo_servicio") or "Ajuste"),
            "marca": str(row_os.get("marca") or ""),
            "modelo": str(row_os.get("modelo") or ""),
            "numero_serie": str(row_os.get("numero_serie") or row_os.get("serie") or ""),
            "fecha_servicio": f_serv,
            "fecha_emision": f_serv,
            "estado": ESTADO_SIN_INFORME,
            "es_entrenamiento": es_ent,
            "es_pendiente_sin_informe": True,
        })

    # Regla estricta por rol: TECNICO solo ve lo propio (OS e informes); ADMIN/LOGÍSTICA/RECEPCIÓN ven todo
    if not es_revisor:
        unificados = [
            r for r in unificados
            if coincide_tecnico_usuario(r.get("tecnico_id"), r.get("tecnico_nombre"), user_tecnico_id, user_nombre)
        ]

    tecnicos_set = sorted(
        {str(r.get("tecnico_nombre") or "").strip() for r in unificados if str(r.get("tecnico_nombre") or "").strip()},
        key=lambda x: normalizar_nombre_tecnico(x),
    )

    # Filtro opcional por técnico (solo si el caller pidió filtrar y tiene permiso o coincide)
    tf_norm = normalizar_nombre_tecnico(tecnico_filtro)
    if tf_norm and tf_norm not in ("todos", "todos los tecnicos"):
        unificados = [
            r for r in unificados
            if normalizar_nombre_tecnico(r.get("tecnico_nombre")) == tf_norm
            or tf_norm in normalizar_nombre_tecnico(r.get("tecnico_nombre"))
        ]

    q = str(filtro_texto or "").strip().lower()
    if q:
        unificados = [
            r for r in unificados
            if any(
                q in str(r.get(k) or "").lower()
                for k in ("numero_informe", "folio_os", "cliente_nombre", "tecnico_nombre", "numero_serie", "marca", "modelo")
            )
        ]

    conteos = {
        "sin_informe": sum(1 for r in unificados if r.get("estado") == ESTADO_SIN_INFORME),
        "borrador": sum(1 for r in unificados if r.get("estado") == ESTADO_BORRADOR),
        "pendiente_revision": sum(1 for r in unificados if r.get("estado") == ESTADO_PENDIENTE_REVISION),
        "aprobado": sum(1 for r in unificados if r.get("estado") == ESTADO_APROBADO),
        "aprobados_pendientes_envio": sum(
            1 for r in unificados if r.get("estado") == ESTADO_APROBADO and not es_informe_enviado_por_correo(r)
        ),
        "aprobados_enviados": sum(
            1 for r in unificados if r.get("estado") == ESTADO_APROBADO and es_informe_enviado_por_correo(r)
        ),
        "aprobados_y_enviados_lotes": int(lotes_enviados_count or 0),
        "todos": len(unificados),
    }

    est_q = str(estado_filtro or "").strip().upper()
    if est_q and est_q != "TODOS":
        if est_q == ESTADO_APROBADOS_Y_ENVIADOS:
            unificados = [
                r for r in unificados
                if r.get("estado") == ESTADO_APROBADO and es_informe_enviado_por_correo(r)
            ]
        else:
            est_norm = normalizar_estado_informe(est_q)
            unificados = [r for r in unificados if r.get("estado") == est_norm]

    # Orden: SIN_INFORME primero por fecha/folio descendente, luego informes por id/fecha descendente
    unificados.sort(
        key=lambda r: (
            0 if r.get("estado") == ESTADO_SIN_INFORME else 1,
            -(parsear_int_seguro(r.get("id") or r.get("os_id"), 0) or 0),
        )
    )
    return {
        "items": unificados,
        "conteos": conteos,
        "tecnicos_disponibles": tecnicos_set,
        "correo_recepcion": obtener_correo_recepcion(),
    }


# ══════════════════════════════════════════════════════════════════════════════
# Catálogo Oficial Precargado: 11 Juegos de Pesas Patrón (Básculas PESA)
# ══════════════════════════════════════════════════════════════════════════════
SEED_PATRONES_OFICIALES: List[Dict[str, Any]] = [
    {
        "numero_certificado": "CCA.26.01762",
        "descripcion": "Pesas paralelepipedas de 500kg M1",
        "identificador": "BSD 121 a BSD 140",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "20 Piezas",
        "material": "Acero al carbon",
    },
    {
        "numero_certificado": "CCA.26.01246",
        "descripcion": "Pesas paralelepipedas de 1000kg M1",
        "identificador": "BSE 021 a BSE 026",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "6 Piezas",
        "material": "Acero al carbón",
    },
    {
        "numero_certificado": "CCA.26.02127",
        "descripcion": "Juego de pesas de 1g a 5kg identificadas como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T18",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "16 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.01962",
        "descripcion": "Pesas 10 y 5 kg Cada personal de Inspección",
        "identificador": "BSB 011- BSB 014 BSA 011 -BSA 014",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "8 piezas",
        "material": "Fundición gris",
    },
    {
        "numero_certificado": "CCA.26.01960",
        "descripcion": "Pesas paralelepipedas de 20kg, 10kg y 5kg M1 (NOM-EM-020-SE-2020)",
        "identificador": "BSC 201 a BSC 250, BSB 005 y BSA 005",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "52 Piezas",
        "material": "Fundición gris",
    },
    {
        "numero_certificado": "CCA.26.00109",
        "descripcion": "Pesa individual de 5kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T15",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.00108",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T12",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "LMAA260552",
        "descripcion": "Pesa individual de 20kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T13",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "LMA260551",
        "descripcion": "Pesa individual de 10kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T14",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.25.00107",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T26",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.00106",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T25",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
]


# ══════════════════════════════════════════════════════════════════════════════
# DDLs PostgreSQL & SQLite (Idempotentes)
# ══════════════════════════════════════════════════════════════════════════════
DDL_INFORMES_PG_STATEMENTS: List[str] = [
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_digital TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_base64 TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_actualizada_at TIMESTAMP;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_recabada_por TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS puesto_firma TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_solicitada_tablet BOOLEAN NOT NULL DEFAULT FALSE;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_solicitada_at TIMESTAMP;",
    """UPDATE cat_tecnicos
       SET firma_base64 = firma_digital
       WHERE (firma_base64 IS NULL OR TRIM(firma_base64) = '')
         AND firma_digital IS NOT NULL AND TRIM(firma_digital) <> '';""",
    """CREATE TABLE IF NOT EXISTS patrones_pesas (
        id SERIAL PRIMARY KEY,
        numero_certificado TEXT UNIQUE NOT NULL,
        identificador TEXT NOT NULL,
        descripcion TEXT NOT NULL,
        clase_exactitud TEXT NOT NULL DEFAULT 'M1 (NOM-EM-020-SE-2020)',
        piezas TEXT,
        material TEXT,
        activo BOOLEAN DEFAULT TRUE,
        vigencia DATE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );""",
    """CREATE TABLE IF NOT EXISTS informes_servicio (
        id SERIAL PRIMARY KEY,
        numero_informe TEXT UNIQUE,
        folio_bloqueado BOOLEAN DEFAULT FALSE,
        os_id INTEGER,
        folio_os TEXT NOT NULL,
        equipo_id INTEGER,
        cliente_id INTEGER,
        cliente_nombre TEXT NOT NULL,
        cliente_direccion TEXT,
        fecha_servicio DATE,
        fecha_emision DATE DEFAULT CURRENT_DATE,
        marca TEXT,
        modelo TEXT,
        numero_serie TEXT,
        id_instrumento TEXT,
        ubicacion TEXT,
        tipo_instrumento TEXT,
        capacidad_maxima DOUBLE PRECISION,
        division_e DOUBLE PRECISION,
        unidad_medida TEXT DEFAULT 'kg',
        clase_exactitud TEXT NOT NULL,
        tramos_emt_json TEXT,
        patrones_json TEXT,
        trazabilidad_nota TEXT,
        mediciones_json TEXT,
        observaciones TEXT,
        dictamen TEXT,
        max_error_inicial DOUBLE PRECISION DEFAULT 0,
        max_error_final DOUBLE PRECISION DEFAULT 0,
        tecnico_id INTEGER,
        tecnico_nombre TEXT,
        firma_tecnico_b64 TEXT,
        reviso_usuario_id INTEGER,
        reviso_nombre TEXT,
        reviso_puesto TEXT,
        reviso_firma_b64 TEXT,
        reviso_fecha TIMESTAMP,
        estado TEXT DEFAULT 'BORRADOR',
        es_entrenamiento BOOLEAN DEFAULT FALSE,
        correo_destino TEXT,
        correo_cc TEXT,
        correo_enviado BOOLEAN DEFAULT FALSE,
        fecha_envio_correo TIMESTAMP,
        enviado_correo_at TIMESTAMP,
        enviado_a_correo TEXT,
        enviado_por TEXT,
        ultimo_lote_envio_id INTEGER,
        fecha_proximo_servicio DATE,
        metodo_ajuste TEXT,
        norma_aplicable TEXT,
        repetibilidad_json TEXT,
        excentricidad_json TEXT,
        aplica_excentricidad BOOLEAN DEFAULT TRUE,
        motivo_no_excentricidad TEXT,
        excentricidad_icono TEXT,
        excentricidad_otro_especificacion TEXT,
        forma_excentricidad TEXT,
        aplica_cargas_sustitucion BOOLEAN DEFAULT FALSE,
        es_multi_intervalo BOOLEAN DEFAULT FALSE,
        intervalos_json TEXT,
        nota_correccion TEXT,
        pdf_base64 TEXT,
        created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );""",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS fecha_proximo_servicio DATE;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS metodo_ajuste TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS norma_aplicable TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS repetibilidad_json TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS excentricidad_json TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS aplica_excentricidad BOOLEAN DEFAULT TRUE;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS motivo_no_excentricidad TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS excentricidad_icono TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS excentricidad_otro_especificacion TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS forma_excentricidad TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS aplica_cargas_sustitucion BOOLEAN DEFAULT FALSE;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN DEFAULT FALSE;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS intervalos_json TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS nota_correccion TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS folio_bloqueado BOOLEAN DEFAULT FALSE;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS tecnico_puesto TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS enviado_correo_at TIMESTAMP;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS enviado_a_correo TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS enviado_por TEXT;",
    "ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS ultimo_lote_envio_id INTEGER;",
    "ALTER TABLE informes_servicio ALTER COLUMN numero_informe DROP NOT NULL;",
    """UPDATE informes_servicio
       SET folio_bloqueado = TRUE
       WHERE numero_informe IS NOT NULL
         AND TRIM(numero_informe) <> ''
         AND UPPER(COALESCE(estado, '')) <> 'BORRADOR'
         AND COALESCE(folio_bloqueado, FALSE) = FALSE;""",
    """CREATE TABLE IF NOT EXISTS consecutivos_config (
        clave TEXT PRIMARY KEY,
        prefijo TEXT NOT NULL DEFAULT 'P',
        siguiente_numero INTEGER NOT NULL,
        actualizado_por TEXT,
        actualizado_at TIMESTAMP
    );""",
    """CREATE TABLE IF NOT EXISTS informes_envios_lotes (
        id SERIAL PRIMARY KEY,
        codigo_lote TEXT UNIQUE NOT NULL,
        cliente_resumen TEXT NOT NULL,
        total_informes INTEGER NOT NULL,
        folios_resumen TEXT NOT NULL,
        informes_ids_json TEXT NOT NULL,
        para_correos TEXT NOT NULL,
        cc_correos TEXT NOT NULL,
        asunto TEXT,
        mensaje TEXT,
        enviado_por TEXT NOT NULL,
        enviado_at TIMESTAMP NOT NULL,
        lote_origen_id INTEGER,
        total_reenvios INTEGER NOT NULL DEFAULT 0,
        ultimo_reenvio_at TIMESTAMP
    );""",
    "CREATE INDEX IF NOT EXISTS idx_informes_envios_lotes_fecha ON informes_envios_lotes(enviado_at DESC);",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_informes_servicio_numero_informe ON informes_servicio (numero_informe) WHERE numero_informe IS NOT NULL;",
    "CREATE INDEX IF NOT EXISTS idx_informes_folio_os ON informes_servicio (folio_os);",
    "CREATE INDEX IF NOT EXISTS idx_informes_estado ON informes_servicio (estado);",
    "CREATE INDEX IF NOT EXISTS idx_informes_fecha_desc ON informes_servicio (id DESC);",
    "CREATE INDEX IF NOT EXISTS idx_patrones_activo ON patrones_pesas (activo, id);",
]

DDL_INFORMES_SQLITE: str = """
CREATE TABLE IF NOT EXISTS consecutivos_config (
    clave TEXT PRIMARY KEY,
    prefijo TEXT NOT NULL DEFAULT 'P',
    siguiente_numero INTEGER NOT NULL,
    actualizado_por TEXT,
    actualizado_at TEXT
);
CREATE TABLE IF NOT EXISTS patrones_pesas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero_certificado TEXT UNIQUE NOT NULL,
    identificador TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    clase_exactitud TEXT NOT NULL DEFAULT 'M1 (NOM-EM-020-SE-2020)',
    piezas TEXT,
    material TEXT,
    activo INTEGER DEFAULT 1,
    vigencia TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS informes_servicio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero_informe TEXT UNIQUE,
    folio_bloqueado INTEGER DEFAULT 0,
    os_id INTEGER,
    folio_os TEXT NOT NULL,
    equipo_id INTEGER,
    cliente_id INTEGER,
    cliente_nombre TEXT NOT NULL,
    cliente_direccion TEXT,
    fecha_servicio TEXT,
    fecha_emision TEXT,
    marca TEXT,
    modelo TEXT,
    numero_serie TEXT,
    id_instrumento TEXT,
    ubicacion TEXT,
    tipo_instrumento TEXT,
    capacidad_maxima REAL,
    division_e REAL,
    unidad_medida TEXT DEFAULT 'kg',
    clase_exactitud TEXT NOT NULL,
    tramos_emt_json TEXT,
    patrones_json TEXT,
    trazabilidad_nota TEXT,
    mediciones_json TEXT,
    observaciones TEXT,
    dictamen TEXT,
    max_error_inicial REAL DEFAULT 0,
    max_error_final REAL DEFAULT 0,
    tecnico_id INTEGER,
    tecnico_nombre TEXT,
    firma_tecnico_b64 TEXT,
    reviso_usuario_id INTEGER,
    reviso_nombre TEXT,
    reviso_puesto TEXT,
    reviso_firma_b64 TEXT,
    reviso_fecha TEXT,
    estado TEXT DEFAULT 'BORRADOR',
    es_entrenamiento INTEGER DEFAULT 0,
    correo_destino TEXT,
    correo_cc TEXT,
    correo_enviado INTEGER DEFAULT 0,
    fecha_envio_correo TEXT,
    enviado_correo_at TEXT,
    enviado_a_correo TEXT,
    enviado_por TEXT,
    ultimo_lote_envio_id INTEGER,
    fecha_proximo_servicio TEXT,
    metodo_ajuste TEXT,
    norma_aplicable TEXT,
    repetibilidad_json TEXT,
    excentricidad_json TEXT,
    aplica_excentricidad INTEGER DEFAULT 1,
    motivo_no_excentricidad TEXT,
    excentricidad_icono TEXT,
    excentricidad_otro_especificacion TEXT,
    forma_excentricidad TEXT,
    aplica_cargas_sustitucion INTEGER DEFAULT 0,
    es_multi_intervalo INTEGER DEFAULT 0,
    intervalos_json TEXT,
    nota_correccion TEXT,
    pdf_base64 TEXT,
    created_by TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS informes_envios_lotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo_lote TEXT UNIQUE NOT NULL,
    cliente_resumen TEXT NOT NULL,
    total_informes INTEGER NOT NULL,
    folios_resumen TEXT NOT NULL,
    informes_ids_json TEXT NOT NULL,
    para_correos TEXT NOT NULL,
    cc_correos TEXT NOT NULL,
    asunto TEXT,
    mensaje TEXT,
    enviado_por TEXT NOT NULL,
    enviado_at TEXT NOT NULL,
    lote_origen_id INTEGER,
    total_reenvios INTEGER NOT NULL DEFAULT 0,
    ultimo_reenvio_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_informes_envios_lotes_fecha ON informes_envios_lotes(enviado_at DESC);
"""


async def _inicializar_consecutivos_async(conn) -> None:
    """Inicializa de forma idempotente consecutivos_config sin pisar configuración existente."""
    try:
        rows = await conn.fetch(
            "SELECT numero_informe FROM informes_servicio WHERE numero_informe IS NOT NULL AND TRIM(numero_informe) <> ''"
        )
        existentes = [r["numero_informe"] if isinstance(r, dict) else r[0] for r in (rows or [])]
    except Exception:
        existentes = []
    max_prod = 2934
    max_ent = 0
    for num in existentes:
        s = str(num or "").strip().upper()
        m_ent = re.match(r"^ENT-P(\d+)$", s)
        if m_ent:
            max_ent = max(max_ent, int(m_ent.group(1)))
            continue
        m_prod = re.match(r"^P(\d+)$", s)
        if m_prod:
            max_prod = max(max_prod, int(m_prod.group(1)))
    sig_prod = max(DEFAULT_SIGUIENTE_PROD, max_prod + 1)
    sig_ent = max(DEFAULT_SIGUIENTE_ENT, max_ent + 1)
    now_mx = ahora_mexico_naive()
    for clave, pref, sig in (
        (CLAVE_CONSECUTIVO_PROD, DEFAULT_PREFIJO_PROD, sig_prod),
        (CLAVE_CONSECUTIVO_ENT, DEFAULT_PREFIJO_ENT, sig_ent),
    ):
        try:
            await conn.execute(
                """
                INSERT INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
                VALUES ($1, $2, $3, 'Sistema', $4)
                ON CONFLICT (clave) DO NOTHING
                """,
                clave,
                pref,
                sig,
                now_mx,
            )
        except Exception as exc:
            logger.debug("Seed consecutivos async (%s): %s", clave, exc)


def _inicializar_consecutivos_sync(conn) -> None:
    """Inicializa consecutivos_config de forma idempotente en PostgreSQL sync o SQLite."""
    is_sqlite = isinstance(conn, sqlite3.Connection)
    if is_sqlite:
        rows = conn.execute(
            "SELECT numero_informe FROM informes_servicio WHERE numero_informe IS NOT NULL AND TRIM(numero_informe) <> ''"
        ).fetchall()
    else:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT numero_informe FROM informes_servicio WHERE numero_informe IS NOT NULL AND TRIM(numero_informe) <> ''"
            )
            rows = cur.fetchall() or []
    existentes = [r[0] if isinstance(r, (tuple, list)) else r.get("numero_informe") for r in rows]
    max_prod = 2934
    max_ent = 0
    for num in existentes:
        s = str(num or "").strip().upper()
        m_ent = re.match(r"^ENT-P(\d+)$", s)
        if m_ent:
            max_ent = max(max_ent, int(m_ent.group(1)))
            continue
        m_prod = re.match(r"^P(\d+)$", s)
        if m_prod:
            max_prod = max(max_prod, int(m_prod.group(1)))
    sig_prod = max(DEFAULT_SIGUIENTE_PROD, max_prod + 1)
    sig_ent = max(DEFAULT_SIGUIENTE_ENT, max_ent + 1)
    now_mx = ahora_mexico_naive()

    for clave, pref, sig in (
        (CLAVE_CONSECUTIVO_PROD, DEFAULT_PREFIJO_PROD, sig_prod),
        (CLAVE_CONSECUTIVO_ENT, DEFAULT_PREFIJO_ENT, sig_ent),
    ):
        if is_sqlite:
            conn.execute(
                """
                INSERT OR IGNORE INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
                VALUES (?, ?, ?, 'Sistema', ?)
                """,
                (clave, pref, sig, now_mx.isoformat()),
            )
        else:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
                    VALUES (%s, %s, %s, 'Sistema', %s)
                    ON CONFLICT (clave) DO NOTHING
                    """,
                    (clave, pref, sig, now_mx),
                )


def asegurar_tablas_informes_sqlite(conn: sqlite3.Connection) -> None:
    """Inicializa esquema SQLite idempotente con consecutivos_config e informes_servicio."""
    with _SQLITE_CONSECUTIVO_LOCK:
        conn.executescript(DDL_INFORMES_SQLITE)
        try:
            cols_info = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(informes_servicio)").fetchall()}
            for col_name, col_type in (
                ("enviado_correo_at", "TEXT"),
                ("enviado_a_correo", "TEXT"),
                ("enviado_por", "TEXT"),
                ("ultimo_lote_envio_id", "INTEGER"),
                ("excentricidad_icono", "TEXT"),
                ("excentricidad_otro_especificacion", "TEXT"),
                ("es_multi_intervalo", "INTEGER DEFAULT 0"),
                ("intervalos_json", "TEXT"),
            ):
                if col_name not in cols_info:
                    conn.execute(f"ALTER TABLE informes_servicio ADD COLUMN {col_name} {col_type}")
        except Exception as exc:
            logger.debug("Migración SQLite informes omitida: %s", exc)
        _inicializar_consecutivos_sync(conn)
        backfill_lotes_enviados_sync(conn)
        conn.commit()


def _parse_dt_para_agrupacion(raw_val: Any) -> datetime:
    if isinstance(raw_val, datetime):
        return raw_val.replace(tzinfo=None)
    s = str(raw_val or "").strip()
    if s:
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            pass
    return ahora_mexico_naive()


async def backfill_lotes_enviados_async(conn) -> int:
    """Agrupa de forma idempotente informes ya enviados sin lote previo en `informes_envios_lotes`."""
    try:
        rows = await conn.fetch(
            """
            SELECT id, numero_informe, folio_os, cliente_nombre,
                   COALESCE(NULLIF(TRIM(enviado_a_correo), ''), NULLIF(TRIM(correo_destino), ''), '') AS para_mail,
                   COALESCE(NULLIF(TRIM(correo_cc), ''), '') AS cc_mail,
                   COALESCE(NULLIF(TRIM(enviado_por), ''), 'Administrador') AS actor,
                   COALESCE(enviado_correo_at, fecha_envio_correo, updated_at, created_at) AS ts_envio
            FROM informes_servicio
            WHERE (
                enviado_correo_at IS NOT NULL
                OR fecha_envio_correo IS NOT NULL
                OR COALESCE(correo_enviado, FALSE) = TRUE
            )
              AND ultimo_lote_envio_id IS NULL
            ORDER BY COALESCE(enviado_correo_at, fecha_envio_correo, updated_at, created_at) ASC, id DESC
            """
        )
    except Exception as exc:
        logger.debug("Backfill lotes async omitido: %s", exc)
        return 0
    if not rows:
        return 0

    try:
        cod_rows = await conn.fetch("SELECT codigo_lote FROM informes_envios_lotes")
        codigos = [str(r["codigo_lote"]) for r in (cod_rows or []) if r and r.get("codigo_lote")]
    except Exception:
        codigos = []

    grupos: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        rd = dict(r)
        para_norm = str(rd.get("para_mail") or "").strip().lower()
        dt_obj = _parse_dt_para_agrupacion(rd.get("ts_envio"))
        min_key = dt_obj.strftime("%Y-%m-%d %H:%M")
        rd["_dt_env"] = dt_obj
        grupos.setdefault((para_norm, min_key), []).append(rd)

    creados = 0
    recep = obtener_correo_recepcion()
    for (_para_norm, _min_key), items in sorted(grupos.items(), key=lambda kv: (kv[1][0]["_dt_env"], kv[1][0]["id"])):
        dt_env = items[0]["_dt_env"]
        yy = dt_env.strftime("%y")
        cod = generar_siguiente_codigo_lote_desde_lista(codigos, year_2d=yy)
        codigos.append(cod)

        folios = [str(x.get("numero_informe") or x.get("folio_os") or f"#{x['id']}") for x in items]
        folios_res = formatear_folios_resumen(folios)
        cli_res = formatear_cliente_resumen(items)
        ids_list = [int(x["id"]) for x in items]
        para_txt = str(items[0].get("para_mail") or "").strip() or recep
        cc_txt = str(items[0].get("cc_mail") or "").strip()
        if recep.lower() not in cc_txt.lower():
            cc_txt = f"{recep}, {cc_txt}".strip(", ") if cc_txt else recep
        actor = str(items[0].get("actor") or "Administrador").strip() or "Administrador"
        asunto_hist = (
            f"Informe de Ajuste {folios[0]} — {items[0].get('folio_os') or ''} — Básculas PESA"
            if len(items) == 1
            else f"Informes de Ajuste ({folios_res}) — Básculas PESA"
        )
        ins_row = await conn.fetchrow(
            """
            INSERT INTO informes_envios_lotes (
                codigo_lote, cliente_resumen, total_informes, folios_resumen,
                informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NULL, 0, NULL)
            RETURNING id
            """,
            cod,
            cli_res,
            len(ids_list),
            folios_res,
            json.dumps(ids_list),
            para_txt,
            cc_txt,
            asunto_hist,
            "Envío histórico agrupado automáticamente.",
            actor,
            dt_env,
        )
        lote_id = int(ins_row["id"]) if ins_row and ins_row.get("id") is not None else None
        if lote_id is not None:
            for iid in ids_list:
                await conn.execute(
                    "UPDATE informes_servicio SET ultimo_lote_envio_id = $1 WHERE id = $2",
                    lote_id,
                    iid,
                )
            creados += 1
    return creados


def backfill_lotes_enviados_sync(conn) -> int:
    """Versión síncrona idempotente (psycopg2 / SQLite) del backfill de lotes enviados."""
    is_sqlite = isinstance(conn, sqlite3.Connection)
    try:
        sql_sel = """
            SELECT id, numero_informe, folio_os, cliente_nombre,
                   COALESCE(NULLIF(TRIM(enviado_a_correo), ''), NULLIF(TRIM(correo_destino), ''), '') AS para_mail,
                   COALESCE(NULLIF(TRIM(correo_cc), ''), '') AS cc_mail,
                   COALESCE(NULLIF(TRIM(enviado_por), ''), 'Administrador') AS actor,
                   COALESCE(enviado_correo_at, fecha_envio_correo, updated_at, created_at) AS ts_envio
            FROM informes_servicio
            WHERE (
                enviado_correo_at IS NOT NULL
                OR fecha_envio_correo IS NOT NULL
                OR COALESCE(correo_enviado, {false_lit}) = {true_lit}
            )
              AND ultimo_lote_envio_id IS NULL
            ORDER BY COALESCE(enviado_correo_at, fecha_envio_correo, updated_at, created_at) ASC, id DESC
        """.format(false_lit="0" if is_sqlite else "FALSE", true_lit="1" if is_sqlite else "TRUE")
        if is_sqlite:
            cur = conn.execute(sql_sel)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        else:
            with conn.cursor() as cur:
                cur.execute(sql_sel)
                cols = [d[0] for d in cur.description]
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:
        logger.debug("Backfill lotes sync omitido: %s", exc)
        return 0

    if not rows:
        return 0

    try:
        if is_sqlite:
            codigos = [str(r[0]) for r in conn.execute("SELECT codigo_lote FROM informes_envios_lotes").fetchall()]
        else:
            with conn.cursor() as cur:
                cur.execute("SELECT codigo_lote FROM informes_envios_lotes")
                codigos = [str(r[0]) for r in cur.fetchall()]
    except Exception:
        codigos = []

    grupos: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for rd in rows:
        para_norm = str(rd.get("para_mail") or "").strip().lower()
        dt_obj = _parse_dt_para_agrupacion(rd.get("ts_envio"))
        min_key = dt_obj.strftime("%Y-%m-%d %H:%M")
        rd["_dt_env"] = dt_obj
        grupos.setdefault((para_norm, min_key), []).append(rd)

    creados = 0
    recep = obtener_correo_recepcion()
    for (_para_norm, _min_key), items in sorted(grupos.items(), key=lambda kv: (kv[1][0]["_dt_env"], kv[1][0]["id"])):
        dt_env = items[0]["_dt_env"]
        cod = generar_siguiente_codigo_lote_desde_lista(codigos, year_2d=dt_env.strftime("%y"))
        codigos.append(cod)
        folios = [str(x.get("numero_informe") or x.get("folio_os") or f"#{x['id']}") for x in items]
        folios_res = formatear_folios_resumen(folios)
        cli_res = formatear_cliente_resumen(items)
        ids_list = [int(x["id"]) for x in items]
        para_txt = str(items[0].get("para_mail") or "").strip() or recep
        cc_txt = str(items[0].get("cc_mail") or "").strip()
        if recep.lower() not in cc_txt.lower():
            cc_txt = f"{recep}, {cc_txt}".strip(", ") if cc_txt else recep
        actor = str(items[0].get("actor") or "Administrador").strip() or "Administrador"
        asunto_hist = (
            f"Informe de Ajuste {folios[0]} — {items[0].get('folio_os') or ''} — Básculas PESA"
            if len(items) == 1
            else f"Informes de Ajuste ({folios_res}) — Básculas PESA"
        )
        if is_sqlite:
            cur = conn.execute(
                """
                INSERT INTO informes_envios_lotes (
                    codigo_lote, cliente_resumen, total_informes, folios_resumen,
                    informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                    enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL)
                """,
                (
                    cod, cli_res, len(ids_list), folios_res,
                    json.dumps(ids_list), para_txt, cc_txt, asunto_hist,
                    "Envío histórico agrupado automáticamente.", actor, dt_env.isoformat(),
                ),
            )
            lote_id = int(cur.lastrowid)
            for iid in ids_list:
                conn.execute("UPDATE informes_servicio SET ultimo_lote_envio_id = ? WHERE id = ?", (lote_id, iid))
        else:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO informes_envios_lotes (
                        codigo_lote, cliente_resumen, total_informes, folios_resumen,
                        informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                        enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, 0, NULL)
                    RETURNING id
                    """,
                    (
                        cod, cli_res, len(ids_list), folios_res,
                        json.dumps(ids_list), para_txt, cc_txt, asunto_hist,
                        "Envío histórico agrupado automáticamente.", actor, dt_env,
                    ),
                )
                lote_id = int(cur.fetchone()[0])
                for iid in ids_list:
                    cur.execute("UPDATE informes_servicio SET ultimo_lote_envio_id = %s WHERE id = %s", (lote_id, iid))
        creados += 1
    return creados


async def registrar_lote_envio_async(
    conn,
    *,
    informes: List[Dict[str, Any]],
    para_list: List[str],
    cc_list: List[str],
    asunto: str,
    mensaje: str,
    enviado_por: str,
    enviado_at: datetime,
    lote_origen_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Registra un lote nuevo o incrementa el contador de reenvíos del lote padre."""
    para_txt = ", ".join(para_list)
    cc_txt = ", ".join(cc_list)
    ids_list = [int(inf["id"]) for inf in informes if inf.get("id") is not None]
    folios = [str(inf.get("numero_informe") or inf.get("folio_os") or f"#{inf.get('id')}") for inf in informes]
    folios_res = formatear_folios_resumen(folios)
    cli_res = formatear_cliente_resumen(informes)
    actor = str(enviado_por or "Administrador").strip() or "Administrador"

    if lote_origen_id is not None:
        padre = await conn.fetchrow(
            "SELECT id, codigo_lote, COALESCE(total_reenvios, 0) AS total_reenvios FROM informes_envios_lotes WHERE id = $1",
            int(lote_origen_id),
        )
        if padre:
            padre_id = int(padre["id"])
            padre_cod = str(padre["codigo_lote"])
            new_total = int(padre.get("total_reenvios") or 0) + 1
            await conn.execute(
                """
                UPDATE informes_envios_lotes
                SET total_reenvios = $1,
                    ultimo_reenvio_at = $2,
                    para_correos = $3,
                    cc_correos = $4,
                    asunto = $5,
                    mensaje = $6
                WHERE id = $7
                """,
                new_total,
                enviado_at,
                para_txt,
                cc_txt,
                asunto,
                mensaje,
                padre_id,
            )
            try:
                cod_hijo = f"{padre_cod}-R{new_total}"
                await conn.execute(
                    """
                    INSERT INTO informes_envios_lotes (
                        codigo_lote, cliente_resumen, total_informes, folios_resumen,
                        informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                        enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, 0, NULL)
                    """,
                    cod_hijo,
                    cli_res,
                    len(ids_list),
                    folios_res,
                    json.dumps(ids_list),
                    para_txt,
                    cc_txt,
                    asunto,
                    mensaje,
                    actor,
                    enviado_at,
                    padre_id,
                )
            except Exception:
                pass
            return {
                "lote_id": padre_id,
                "codigo_lote": padre_cod,
                "total_reenvios": new_total,
                "ultimo_reenvio_at": enviado_at.isoformat(),
            }

    cod_rows = await conn.fetch("SELECT codigo_lote FROM informes_envios_lotes")
    codigos = [str(r["codigo_lote"]) for r in (cod_rows or []) if r and r.get("codigo_lote")]
    codigo_lote = generar_siguiente_codigo_lote_desde_lista(codigos, year_2d=enviado_at.strftime("%y"))
    row_ins = await conn.fetchrow(
        """
        INSERT INTO informes_envios_lotes (
            codigo_lote, cliente_resumen, total_informes, folios_resumen,
            informes_ids_json, para_correos, cc_correos, asunto, mensaje,
            enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NULL, 0, NULL)
        RETURNING id
        """,
        codigo_lote,
        cli_res,
        len(ids_list),
        folios_res,
        json.dumps(ids_list),
        para_txt,
        cc_txt,
        asunto,
        mensaje,
        actor,
        enviado_at,
    )
    lote_id = int(row_ins["id"]) if row_ins and row_ins.get("id") is not None else None
    return {
        "lote_id": lote_id,
        "codigo_lote": codigo_lote,
        "total_reenvios": 0,
        "ultimo_reenvio_at": None,
    }


def registrar_lote_envio_sync(
    conn,
    *,
    informes: List[Dict[str, Any]],
    para_list: List[str],
    cc_list: List[str],
    asunto: str,
    mensaje: str,
    enviado_por: str,
    enviado_at: datetime,
    lote_origen_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Versión síncrona (psycopg2 / SQLite) de registro de lote enviado y reenvíos."""
    is_sqlite = isinstance(conn, sqlite3.Connection)
    para_txt = ", ".join(para_list)
    cc_txt = ", ".join(cc_list)
    ids_list = [int(inf["id"]) for inf in informes if inf.get("id") is not None]
    folios = [str(inf.get("numero_informe") or inf.get("folio_os") or f"#{inf.get('id')}") for inf in informes]
    folios_res = formatear_folios_resumen(folios)
    cli_res = formatear_cliente_resumen(informes)
    actor = str(enviado_por or "Administrador").strip() or "Administrador"

    if lote_origen_id is not None:
        if is_sqlite:
            padre = conn.execute(
                "SELECT id, codigo_lote, COALESCE(total_reenvios, 0) FROM informes_envios_lotes WHERE id = ?",
                (int(lote_origen_id),),
            ).fetchone()
        else:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, codigo_lote, COALESCE(total_reenvios, 0) FROM informes_envios_lotes WHERE id = %s",
                    (int(lote_origen_id),),
                )
                padre = cur.fetchone()
        if padre:
            padre_id, padre_cod, old_tot = int(padre[0]), str(padre[1]), int(padre[2] or 0)
            new_tot = old_tot + 1
            if is_sqlite:
                conn.execute(
                    "UPDATE informes_envios_lotes SET total_reenvios = ?, ultimo_reenvio_at = ?, para_correos = ?, cc_correos = ?, asunto = ?, mensaje = ? WHERE id = ?",
                    (new_tot, enviado_at.isoformat(), para_txt, cc_txt, asunto, mensaje, padre_id),
                )
            else:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE informes_envios_lotes SET total_reenvios = %s, ultimo_reenvio_at = %s, para_correos = %s, cc_correos = %s, asunto = %s, mensaje = %s WHERE id = %s",
                        (new_tot, enviado_at, para_txt, cc_txt, asunto, mensaje, padre_id),
                    )
            return {
                "lote_id": padre_id,
                "codigo_lote": padre_cod,
                "total_reenvios": new_tot,
                "ultimo_reenvio_at": enviado_at.isoformat(),
            }

    if is_sqlite:
        codigos = [str(r[0]) for r in conn.execute("SELECT codigo_lote FROM informes_envios_lotes").fetchall()]
        codigo_lote = generar_siguiente_codigo_lote_desde_lista(codigos, year_2d=enviado_at.strftime("%y"))
        cur = conn.execute(
            """
            INSERT INTO informes_envios_lotes (
                codigo_lote, cliente_resumen, total_informes, folios_resumen,
                informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL)
            """,
            (
                codigo_lote, cli_res, len(ids_list), folios_res,
                json.dumps(ids_list), para_txt, cc_txt, asunto, mensaje, actor, enviado_at.isoformat(),
            ),
        )
        lote_id = int(cur.lastrowid)
    else:
        with conn.cursor() as cur:
            cur.execute("SELECT codigo_lote FROM informes_envios_lotes")
            codigos = [str(r[0]) for r in cur.fetchall()]
            codigo_lote = generar_siguiente_codigo_lote_desde_lista(codigos, year_2d=enviado_at.strftime("%y"))
            cur.execute(
                """
                INSERT INTO informes_envios_lotes (
                    codigo_lote, cliente_resumen, total_informes, folios_resumen,
                    informes_ids_json, para_correos, cc_correos, asunto, mensaje,
                    enviado_por, enviado_at, lote_origen_id, total_reenvios, ultimo_reenvio_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, 0, NULL)
                RETURNING id
                """,
                (
                    codigo_lote, cli_res, len(ids_list), folios_res,
                    json.dumps(ids_list), para_txt, cc_txt, asunto, mensaje, actor, enviado_at,
                ),
            )
            lote_id = int(cur.fetchone()[0])
    return {
        "lote_id": lote_id,
        "codigo_lote": codigo_lote,
        "total_reenvios": 0,
        "ultimo_reenvio_at": None,
    }


async def asegurar_tablas_informes_async(conn) -> None:
    """Ejecuta DDL idempotente en PostgreSQL (asyncpg) y realiza seed de patrones y consecutivos."""
    for stmt in DDL_INFORMES_PG_STATEMENTS:
        try:
            await conn.execute(stmt)
        except Exception as exc:
            logger.debug("DDL informes async omitido (%s): %s", stmt[:48], exc)

    for p in SEED_PATRONES_OFICIALES:
        try:
            await conn.execute(
                """
                INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                VALUES ($1, $2, $3, $4, $5, $6, TRUE)
                ON CONFLICT (numero_certificado) DO NOTHING
                """,
                p["numero_certificado"],
                p["identificador"],
                p["descripcion"],
                p["clase_exactitud"],
                p["piezas"],
                p["material"],
            )
        except Exception as exc:
            logger.debug("Seed patrón async (%s): %s", p["numero_certificado"], exc)

    await _inicializar_consecutivos_async(conn)
    await backfill_lotes_enviados_async(conn)


def asegurar_tablas_y_seed_pg_sync(conn) -> None:
    """Ejecuta DDL idempotente en PostgreSQL (psycopg2) y seed oficial de patrones y consecutivos."""
    with conn.cursor() as cur:
        for stmt in DDL_INFORMES_PG_STATEMENTS:
            try:
                cur.execute(stmt)
            except Exception as exc:
                logger.debug("DDL informes sync omitido: %s", exc)
        for p in SEED_PATRONES_OFICIALES:
            try:
                cur.execute(
                    """
                    INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                    VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (numero_certificado) DO NOTHING
                    """,
                    (
                        p["numero_certificado"],
                        p["identificador"],
                        p["descripcion"],
                        p["clase_exactitud"],
                        p["piezas"],
                        p["material"],
                    ),
                )
            except Exception as exc:
                logger.debug("Seed patrón sync (%s): %s", p["numero_certificado"], exc)
    try:
        _inicializar_consecutivos_sync(conn)
    except Exception as exc:
        logger.debug("Seed consecutivos sync omitido: %s", exc)
    try:
        backfill_lotes_enviados_sync(conn)
    except Exception as exc:
        logger.debug("Backfill lotes sync omitido: %s", exc)


def _siguiente_numero_desde_lista(existentes: List[str], es_entrenamiento: bool = False) -> str:
    if es_entrenamiento:
        max_n = 0
        for num in existentes:
            m = re.match(r"^ENT-P(\d+)$", str(num or "").strip().upper())
            if m:
                max_n = max(max_n, int(m.group(1)))
        return f"ENT-P{max_n + 1:04d}"

    max_n = 2934  # Garantiza arranque en P2935
    for num in existentes:
        m = re.match(r"^P(\d+)$", str(num or "").strip().upper())
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"P{max_n + 1}"


async def generar_siguiente_numero_informe_async(conn, es_entrenamiento: bool = False) -> str:
    rows = await conn.fetch("SELECT numero_informe FROM informes_servicio WHERE numero_informe IS NOT NULL")
    existentes = [r["numero_informe"] for r in rows]
    return _siguiente_numero_desde_lista(existentes, es_entrenamiento=es_entrenamiento)


def generar_siguiente_numero_informe_sync(cur, es_entrenamiento: bool = False) -> str:
    cur.execute("SELECT numero_informe FROM informes_servicio WHERE numero_informe IS NOT NULL")
    rows = cur.fetchall() or []
    existentes = [r[0] if isinstance(r, (tuple, list)) else r.get("numero_informe") for r in rows]
    return _siguiente_numero_desde_lista(existentes, es_entrenamiento=es_entrenamiento)


async def reservar_consecutivo_informe_async(conn, es_entrenamiento: bool = False) -> str:
    """Reserva atómicamente el siguiente folio libre en PostgreSQL (SELECT ... FOR UPDATE)."""
    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    def_pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
    def_num = DEFAULT_SIGUIENTE_ENT if es_entrenamiento else DEFAULT_SIGUIENTE_PROD

    row = await conn.fetchrow(
        "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = $1 FOR UPDATE",
        clave,
    )
    if row is None:
        await _inicializar_consecutivos_async(conn)
        row = await conn.fetchrow(
            "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = $1 FOR UPDATE",
            clave,
        )

    if row is not None:
        pref = str(row["prefijo"] if isinstance(row, dict) else row[0] or def_pref).strip().upper()
        try:
            num = int(row["siguiente_numero"] if isinstance(row, dict) else row[1])
        except Exception:
            num = def_num
    else:
        # Compatibilidad con mocks ligeros que no simulan consecutivos_config
        return await generar_siguiente_numero_informe_async(conn, es_entrenamiento=es_entrenamiento)

    if num < 1:
        num = def_num
    candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
    while await conn.fetchval(
        "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM($1)) LIMIT 1",
        candidato,
    ):
        num += 1
        candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)

    await conn.execute(
        "UPDATE consecutivos_config SET siguiente_numero = $1 WHERE clave = $2",
        num + 1,
        clave,
    )
    return candidato


def reservar_consecutivo_informe(conn, es_entrenamiento: bool = False) -> str:
    """Reserva atómicamente el siguiente folio dentro de la transacción activa (PostgreSQL FOR UPDATE o SQLite serializado)."""
    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    def_pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
    def_num = DEFAULT_SIGUIENTE_ENT if es_entrenamiento else DEFAULT_SIGUIENTE_PROD

    if isinstance(conn, sqlite3.Connection):
        with _SQLITE_CONSECUTIVO_LOCK:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = ?",
                (clave,),
            ).fetchone()
            if not row:
                _inicializar_consecutivos_sync(conn)
                row = conn.execute(
                    "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = ?",
                    (clave,),
                ).fetchone()
            pref = str((row[0] if row else def_pref) or def_pref).strip().upper()
            num = int(row[1]) if row and row[1] is not None else def_num
            if num < 1:
                num = def_num
            candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
            while conn.execute(
                "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM(?)) LIMIT 1",
                (candidato,),
            ).fetchone():
                num += 1
                candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
            conn.execute(
                "UPDATE consecutivos_config SET siguiente_numero = ? WHERE clave = ?",
                (num + 1, clave),
            )
            return candidato

    with conn.cursor() as cur:
        cur.execute(
            "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = %s FOR UPDATE",
            (clave,),
        )
        row = cur.fetchone()
        if not row:
            _inicializar_consecutivos_sync(conn)
            cur.execute(
                "SELECT prefijo, siguiente_numero FROM consecutivos_config WHERE clave = %s FOR UPDATE",
                (clave,),
            )
            row = cur.fetchone()
        pref = str((row[0] if row else def_pref) or def_pref).strip().upper()
        num = int(row[1]) if row and row[1] is not None else def_num
        if num < 1:
            num = def_num
        candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
        while True:
            cur.execute(
                "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM(%s)) LIMIT 1",
                (candidato,),
            )
            if not cur.fetchone():
                break
            num += 1
            candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
        cur.execute(
            "UPDATE consecutivos_config SET siguiente_numero = %s WHERE clave = %s",
            (num + 1, clave),
        )
        return candidato


async def obtener_consecutivo_config_async(conn, es_entrenamiento: bool = False) -> Dict[str, Any]:
    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    def_pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
    def_num = DEFAULT_SIGUIENTE_ENT if es_entrenamiento else DEFAULT_SIGUIENTE_PROD
    row = await conn.fetchrow(
        "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = $1",
        clave,
    )
    if not row:
        await _inicializar_consecutivos_async(conn)
        row = await conn.fetchrow(
            "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = $1",
            clave,
        )
    pref = str((row["prefijo"] if row else def_pref) or def_pref).strip().upper()
    num = int(row["siguiente_numero"]) if row and row["siguiente_numero"] is not None else def_num
    upd_por = str((row["actualizado_por"] if row else "") or "")
    upd_at = row["actualizado_at"] if row else None
    if hasattr(upd_at, "isoformat"):
        upd_at = upd_at.isoformat()

    ultimo_row = await conn.fetchrow(
        f"""
        SELECT numero_informe
        FROM informes_servicio
        WHERE numero_informe IS NOT NULL
          AND TRIM(numero_informe) <> ''
          AND COALESCE(es_entrenamiento, FALSE) = $1
        ORDER BY id DESC
        LIMIT 1
        """,
        bool(es_entrenamiento),
    )
    ultimo = str(ultimo_row["numero_informe"]) if ultimo_row and ultimo_row.get("numero_informe") else ""
    return {
        "clave": clave,
        "prefijo": pref,
        "siguiente_numero": num,
        "siguiente_folio": formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento),
        "ultimo_folio_emitido": ultimo,
        "actualizado_por": upd_por,
        "actualizado_at": upd_at,
        "es_entrenamiento": bool(es_entrenamiento),
    }


def obtener_consecutivo_config_sync(conn, es_entrenamiento: bool = False) -> Dict[str, Any]:
    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    def_pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
    def_num = DEFAULT_SIGUIENTE_ENT if es_entrenamiento else DEFAULT_SIGUIENTE_PROD

    if isinstance(conn, sqlite3.Connection):
        row = conn.execute(
            "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = ?",
            (clave,),
        ).fetchone()
        if not row:
            _inicializar_consecutivos_sync(conn)
            conn.commit()
            row = conn.execute(
                "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = ?",
                (clave,),
            ).fetchone()
        ultimo_row = conn.execute(
            """
            SELECT numero_informe FROM informes_servicio
            WHERE numero_informe IS NOT NULL AND TRIM(numero_informe) <> ''
              AND COALESCE(es_entrenamiento, 0) = ?
            ORDER BY id DESC LIMIT 1
            """,
            (1 if es_entrenamiento else 0,),
        ).fetchone()
    else:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = %s",
                (clave,),
            )
            row = cur.fetchone()
            if not row:
                _inicializar_consecutivos_sync(conn)
                conn.commit()
                cur.execute(
                    "SELECT clave, prefijo, siguiente_numero, actualizado_por, actualizado_at FROM consecutivos_config WHERE clave = %s",
                    (clave,),
                )
                row = cur.fetchone()
            cur.execute(
                """
                SELECT numero_informe FROM informes_servicio
                WHERE numero_informe IS NOT NULL AND TRIM(numero_informe) <> ''
                  AND COALESCE(es_entrenamiento, FALSE) = %s
                ORDER BY id DESC LIMIT 1
                """,
                (bool(es_entrenamiento),),
            )
            ultimo_row = cur.fetchone()

    pref = str((row[1] if row else def_pref) or def_pref).strip().upper()
    num = int(row[2]) if row and row[2] is not None else def_num
    upd_por = str((row[3] if row else "") or "")
    upd_at = row[4] if row else None
    if hasattr(upd_at, "isoformat"):
        upd_at = upd_at.isoformat()
    ultimo = str(ultimo_row[0]) if ultimo_row and ultimo_row[0] else ""
    return {
        "clave": clave,
        "prefijo": pref,
        "siguiente_numero": num,
        "siguiente_folio": formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento),
        "ultimo_folio_emitido": ultimo,
        "actualizado_por": upd_por,
        "actualizado_at": upd_at,
        "es_entrenamiento": bool(es_entrenamiento),
    }


async def actualizar_consecutivo_config_async(
    conn,
    *,
    prefijo: Any,
    siguiente_numero: Any,
    actualizado_por: str,
    es_entrenamiento: bool = False,
) -> Dict[str, Any]:
    pref, num = validar_config_consecutivo(prefijo, siguiente_numero, es_entrenamiento=es_entrenamiento)
    candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
    existe = await conn.fetchval(
        "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM($1)) LIMIT 1",
        candidato,
    )
    if existe:
        raise ValueError(f"El folio {candidato} ya existe o está bloqueado en otro informe.")

    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    now_mx = ahora_mexico_naive()
    actor = str(actualizado_por or "Admin").strip() or "Admin"
    await conn.execute(
        """
        INSERT INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (clave) DO UPDATE
        SET prefijo = EXCLUDED.prefijo,
            siguiente_numero = EXCLUDED.siguiente_numero,
            actualizado_por = EXCLUDED.actualizado_por,
            actualizado_at = EXCLUDED.actualizado_at
        """,
        clave,
        pref,
        num,
        actor,
        now_mx,
    )
    return await obtener_consecutivo_config_async(conn, es_entrenamiento=es_entrenamiento)


def actualizar_consecutivo_config_sync(
    conn,
    *,
    prefijo: Any,
    siguiente_numero: Any,
    actualizado_por: str,
    es_entrenamiento: bool = False,
) -> Dict[str, Any]:
    pref, num = validar_config_consecutivo(prefijo, siguiente_numero, es_entrenamiento=es_entrenamiento)
    candidato = formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento)
    clave = CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD
    now_mx = ahora_mexico_naive()
    actor = str(actualizado_por or "Admin").strip() or "Admin"

    if isinstance(conn, sqlite3.Connection):
        with _SQLITE_CONSECUTIVO_LOCK:
            existe = conn.execute(
                "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM(?)) LIMIT 1",
                (candidato,),
            ).fetchone()
            if existe:
                raise ValueError(f"El folio {candidato} ya existe o está bloqueado en otro informe.")
            conn.execute(
                """
                INSERT INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(clave) DO UPDATE SET
                    prefijo = excluded.prefijo,
                    siguiente_numero = excluded.siguiente_numero,
                    actualizado_por = excluded.actualizado_por,
                    actualizado_at = excluded.actualizado_at
                """,
                (clave, pref, num, actor, now_mx.isoformat()),
            )
            conn.commit()
        return obtener_consecutivo_config_sync(conn, es_entrenamiento=es_entrenamiento)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM(%s)) LIMIT 1",
            (candidato,),
        )
        if cur.fetchone():
            raise ValueError(f"El folio {candidato} ya existe o está bloqueado en otro informe.")
        cur.execute(
            """
            INSERT INTO consecutivos_config (clave, prefijo, siguiente_numero, actualizado_por, actualizado_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (clave) DO UPDATE
            SET prefijo = EXCLUDED.prefijo,
                siguiente_numero = EXCLUDED.siguiente_numero,
                actualizado_por = EXCLUDED.actualizado_por,
                actualizado_at = EXCLUDED.actualizado_at
            """,
            (clave, pref, num, actor, now_mx),
        )
    conn.commit()
    return obtener_consecutivo_config_sync(conn, es_entrenamiento=es_entrenamiento)


def _json_loads_safe(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _json_dumps_safe(val: Any) -> str:
    try:
        return json.dumps(val, ensure_ascii=False, default=str)
    except Exception:
        return "[]"


def _to_float_opt(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s in ("/", "-", "—", "N/A", "NA", "n/a"):
        return None
    s_clean = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", s)
    s_clean = s_clean.replace(",", "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s_clean)
    if not m:
        return None
    try:
        return float(m.group(0))
    except Exception:
        return None


def _split_4_cols_pdf(rest: str) -> Optional[Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]]:
    """Separa los 4 valores numéricos/slash de una fila PDF (Carga/Ind.Ini/Ind.Fin/Error)."""
    raw = re.findall(r"/|[-+]?\d+(?:\.\d+)?", rest or "")
    if len(raw) < 2:
        return None
    # Si hay >4 tokens, unir grupos de miles separados por espacio (ej. "22" + "480" -> "22480")
    tokens = list(raw)
    if len(tokens) > 4:
        merged: List[str] = []
        i = 0
        # Cuántas uniones de miles necesitamos como máximo para aproximarnos a 4 columnas
        while i < len(tokens):
            cur = tokens[i]
            if (
                i + 1 < len(tokens)
                and cur != "/"
                and tokens[i + 1] != "/"
                and "." not in cur
                and "." not in tokens[i + 1]
                and re.fullmatch(r"[-+]?[1-9]\d{0,2}", cur)
                and re.fullmatch(r"\d{3}", tokens[i + 1])
                and (len(merged) + (len(tokens) - i - 1)) >= 4
            ):
                merged.append(cur + tokens[i + 1])
                i += 2
            else:
                merged.append(cur)
                i += 1
        tokens = merged

    if len(tokens) == 1:
        return None
    if len(tokens) == 2:
        # Ej. "Esquina 1 /" o similar parcial
        return (_to_float_opt(tokens[0]), _to_float_opt(tokens[1]), None, None)
    if len(tokens) == 3:
        # En Excentricidad real: Posición + L.Inicial + L.Final + Error (si falta carga conocida)
        return (_to_float_opt(tokens[0]), _to_float_opt(tokens[1]), _to_float_opt(tokens[2]), None)
    return (
        _to_float_opt(tokens[0]),
        _to_float_opt(tokens[1]),
        _to_float_opt(tokens[2]),
        _to_float_opt(tokens[3]),
    )


def extraer_datos_os_desde_pdf_bytes(pdf_bytes: Optional[bytes]) -> Dict[str, Any]:
    """Extrae especificaciones del instrumento y pruebas metrológicas desde el PDF generado de una OS.

    Sirve como respaldo automático para órdenes históricas donde `ordenes_servicio` o `det_*`
    no almacenaron columnas planas (ej. OS-26-846, OS-26-844, OS-26-767).
    """
    out: Dict[str, Any] = {
        "marca": "",
        "modelo": "",
        "numero_serie": "",
        "id_instrumento": "",
        "ubicacion": "",
        "tipo_instrumento": "",
        "capacidad_maxima": None,
        "division_e": None,
        "unidad_medida": "",
        "clase_exactitud": None,
        "observaciones": "",
        "aplica_excentricidad": True,
        "motivo_no_excentricidad": "",
        "forma_excentricidad": "",
        "aplica_cargas_sustitucion": False,
        "repetibilidad": [],
        "excentricidad": [],
        "exactitud": [],
    }
    if not pdf_bytes or len(pdf_bytes) < 50:
        return out
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
    except Exception:
        return out
    if not full_text.strip():
        return out

    # Metadatos de cabecera
    m_cap = re.search(
        r"CAPACIDAD\s+M[ÁA]XIMA:\s*([0-9][0-9\s,\.]*)\s*(kg|g|mg|lb|t|ton)\b",
        full_text,
        re.IGNORECASE,
    )
    if m_cap:
        out["capacidad_maxima"] = _to_float_opt(m_cap.group(1))
        out["unidad_medida"] = m_cap.group(2).lower()

    m_div = re.search(
        r"DIVISI[ÓO]N\s+M[ÍI]NIMA:\s*([0-9][0-9\s,\.]*)\s*(kg|g|mg|lb|t|ton)?\b",
        full_text,
        re.IGNORECASE,
    )
    if m_div:
        out["division_e"] = _to_float_opt(m_div.group(1))
        if m_div.group(2) and not out["unidad_medida"]:
            out["unidad_medida"] = m_div.group(2).lower()

    for key, pat in (
        ("marca", r"MARCA:\s*(.+?)(?=\s+MODELO:|\s+SERIE|\n|$)"),
        ("modelo", r"MODELO:\s*(.+?)(?=\s+SERIE|\n|$)"),
        ("numero_serie", r"SERIE\s*/\s*N/S:\s*(.+?)(?=\s+ID\s+INDICADOR|\n|$)"),
        ("id_instrumento", r"ID\s+INDICADOR\s*/\s*EQUIPO:\s*(.+?)(?=\s+TIPO\s+DE|\n|$)"),
        ("tipo_instrumento", r"TIPO\s+DE\s+INSTRUMENTO:\s*(.+?)(?=\s+FUNCIONAMIENTO|\n|$)"),
        ("ubicacion", r"UBICACI[ÓO]N:\s*(.+?)(?=\s+N[ÚU]MERO|\n|$)"),
    ):
        mm = re.search(pat, full_text, re.IGNORECASE)
        if mm:
            out[key] = mm.group(1).strip()

    m_cls = re.search(r"EXACTITUD\s*-\s*Clase\s+(IIII|III|II|I)\b", full_text, re.IGNORECASE)
    if m_cls:
        out["clase_exactitud"] = m_cls.group(1).upper()

    # Secciones de tablas metrológicas
    section = ""
    obs_lines: List[str] = []
    exc_any_valid = False
    exc_no_aplica = False
    rep_cell_buf: List[str] = []
    exa_cell_buf: List[str] = []

    def _flush_cell_buf(buf: List[str], dest: List[Dict[str, Any]]) -> None:
        i = 0
        while i + 4 < len(buf):
            head = buf[i]
            if re.fullmatch(r"\d{1,2}", head):
                dest.append({
                    "punto": int(head),
                    "carga_conocida": _to_float_opt(buf[i + 1]),
                    "indicacion_inicial": _to_float_opt(buf[i + 2]),
                    "indicacion_final": _to_float_opt(buf[i + 3]),
                    "error_final": _to_float_opt(buf[i + 4]),
                })
                i += 5
            else:
                i += 1
        buf.clear()

    for raw_line in full_text.splitlines():
        line = " ".join(raw_line.split()).strip()
        if not line:
            continue
        up = line.upper()
        if up.startswith("REPETIBILIDAD"):
            _flush_cell_buf(exa_cell_buf, out["exactitud"])
            section = "REP"
            continue
        if up.startswith("EXCENTRICIDAD") and not up.startswith("POSICIONES DE EXCENTRICIDAD"):
            _flush_cell_buf(rep_cell_buf, out["repetibilidad"])
            _flush_cell_buf(exa_cell_buf, out["exactitud"])
            m_ce = re.search(r"\(\s*Carga\s*:\s*([0-9][0-9\s,\.]*)", line, re.IGNORECASE)
            if m_ce:
                ce_val = _to_float_opt(m_ce.group(1))
                if ce_val is not None and ce_val > 0:
                    out["carga_excentricidad"] = ce_val
            section = "EXC"
            continue
        if up.startswith("EXACTITUD"):
            _flush_cell_buf(rep_cell_buf, out["repetibilidad"])
            section = "EXA"
            continue
        if up.startswith("POSICIONES DE EXCENTRICIDAD"):
            _flush_cell_buf(rep_cell_buf, out["repetibilidad"])
            _flush_cell_buf(exa_cell_buf, out["exactitud"])
            section = ""
            continue
        if up.startswith("OBSERVACIONES"):
            _flush_cell_buf(rep_cell_buf, out["repetibilidad"])
            _flush_cell_buf(exa_cell_buf, out["exactitud"])
            section = "OBS"
            continue
        if up.startswith("TECNICO RESPONSABLE") or up.startswith("TÉCNICO RESPONSABLE") or up.startswith("NOMBRE Y FIRMA"):
            section = ""
            continue

        if section == "OBS":
            obs_lines.append(line)
            continue

        if up.startswith("ERROR MÁX") or up.startswith("ERROR MAX"):
            continue
        if (
            up in ("N", "CARGA (KG)", "NOMINAL (KG)", "L. INICIAL (KG)", "L. FINAL (KG)", "ERROR (KG)", "POSICION")
            or up.startswith("N CARGA")
            or up.startswith("N NOMINAL")
            or up.startswith("POSICION ")
        ):
            continue

        if section == "REP":
            m_row = re.match(r"^(\d{1,2})\s+(.+)$", line)
            if m_row:
                vals = _split_4_cols_pdf(m_row.group(2))
                if vals and vals[0] is not None:
                    carga, ini, fin, err = vals
                    out["repetibilidad"].append({
                        "punto": int(m_row.group(1)),
                        "carga_conocida": carga,
                        "indicacion_inicial": ini,
                        "indicacion_final": fin,
                        "error_final": err,
                    })
            elif re.fullmatch(r"/|[-+]?(?:\d{1,3}(?:[ ,]\d{3})+|\d+)(?:\.\d+)?", line):
                rep_cell_buf.append(line)
        elif section == "EXC":
            if "NO APLICA" in up:
                exc_no_aplica = True
                continue
            m_exc = re.match(r"^((?:Secci[óo]n|Esquina|Punto)\s+\d+|Centro|[A-Za-z]\d?)\s+(.+)$", line, re.IGNORECASE)
            if m_exc:
                pos = m_exc.group(1).strip()
                rest = m_exc.group(2).strip()
                if rest == "/":
                    out["excentricidad"].append({
                        "posicion": pos,
                        "indicacion_inicial": None,
                        "indicacion_final": None,
                        "error_final": None,
                    })
                else:
                    raw_toks = re.findall(r"/|[-+]?\d+(?:\.\d+)?", rest)
                    # En PDF de excentricidad las columnas son: L.INICIAL | L.FINAL | ERROR (3 valores)
                    if len(raw_toks) > 3:
                        merged_e: List[str] = []
                        i = 0
                        while i < len(raw_toks):
                            cur = raw_toks[i]
                            if (
                                i + 1 < len(raw_toks)
                                and cur != "/" and raw_toks[i + 1] != "/"
                                and "." not in cur and "." not in raw_toks[i + 1]
                                and re.fullmatch(r"[-+]?[1-9]\d{0,2}", cur)
                                and re.fullmatch(r"\d{3}", raw_toks[i + 1])
                                and (len(merged_e) + (len(raw_toks) - i - 1)) >= 3
                            ):
                                merged_e.append(cur + raw_toks[i + 1])
                                i += 2
                            else:
                                merged_e.append(cur)
                                i += 1
                        raw_toks = merged_e
                    ini_e = _to_float_opt(raw_toks[0]) if len(raw_toks) >= 1 else None
                    fin_e = _to_float_opt(raw_toks[1]) if len(raw_toks) >= 2 else None
                    err_e = _to_float_opt(raw_toks[2]) if len(raw_toks) >= 3 else None
                    if ini_e is not None or fin_e is not None:
                        exc_any_valid = True
                    out["excentricidad"].append({
                        "posicion": pos,
                        "indicacion_inicial": ini_e,
                        "indicacion_final": fin_e,
                        "error_final": err_e,
                    })
        elif section == "EXA":
            m_row = re.match(r"^(\d{1,2})\s+(.+)$", line)
            if m_row:
                vals = _split_4_cols_pdf(m_row.group(2))
                if vals and vals[0] is not None:
                    carga, ini, fin, err = vals
                    out["exactitud"].append({
                        "punto": int(m_row.group(1)),
                        "carga_conocida": carga,
                        "indicacion_inicial": ini,
                        "indicacion_final": fin,
                        "error_final": err,
                    })
            elif re.fullmatch(r"/|[-+]?(?:\d{1,3}(?:[ ,]\d{3})+|\d+)(?:\.\d+)?", line):
                exa_cell_buf.append(line)

    if not out["repetibilidad"] and rep_cell_buf:
        _flush_cell_buf(rep_cell_buf, out["repetibilidad"])
    if not out["exactitud"] and exa_cell_buf:
        _flush_cell_buf(exa_cell_buf, out["exactitud"])

    if "CARGAS DE SUSTITUCI" in full_text.upper() or "AGUA + PESAS" in full_text.upper():
        out["aplica_cargas_sustitucion"] = True

    if exc_no_aplica or (out["excentricidad"] and not exc_any_valid):
        out["aplica_excentricidad"] = False
    if not out["aplica_excentricidad"] or not out["excentricidad"]:
        ft_low = full_text.lower()
        for kw, code in (
            ("grua", "grua"), ("grúa", "grua"), ("gancho", "grua"), ("colgante", "grua"),
            ("patin", "patin"), ("patín", "patin"), ("transpaleta", "patin"),
            ("silo", "silo"), ("tanque", "tanque"), ("tolva", "tolva"),
        ):
            if kw in ft_low and ("no aplica" in ft_low or kw in (out.get("tipo_instrumento") or "").lower()):
                out["motivo_no_excentricidad"] = code
                break
    pos_all = " ".join(str(r.get("posicion") or "") for r in out["excentricidad"]).lower()
    if "seccion" in pos_all or "sección" in pos_all:
        out["forma_excentricidad"] = "camionera"
    elif "circular" in (out.get("tipo_instrumento") or "").lower():
        out["forma_excentricidad"] = "circular"
    if obs_lines:
        out["observaciones"] = " ".join(obs_lines).strip()
    return out


def _normalizar_forma_exc(raw: Any, tipo_inst: str = "", exc_rows: Optional[List[Dict[str, Any]]] = None) -> str:
    txt = f"{raw or ''} {tipo_inst or ''}".lower()
    if any(k in txt for k in ("camion", "ferro", "puente", "secci")):
        return "camionera"
    if "circular" in txt or "redond" in txt:
        return "circular"
    if exc_rows:
        pos_txt = " ".join(str(r.get("posicion") or r.get("punto") or "") for r in exc_rows).lower()
        if "seccion" in pos_txt or "sección" in pos_txt:
            return "camionera"
    return "rectangular"


def _normalizar_motivo_no_exc(raw: Any, tipo_inst: str = "") -> str:
    raw_s = str(raw or "").strip()
    raw_low = raw_s.lower()
    if raw_low in (
        "otro",
        "otro (especificar)",
        "otro (sin ícono — especificar)",
        "otro (sin icono — especificar)",
    ):
        return "otro"
    for src in (raw_s, str(tipo_inst or "").strip()):
        s = src.lower()
        if not s:
            continue
        if any(k in s for k in ("grua", "grúa", "gancho", "colgante")):
            return "grua"
        if any(k in s for k in ("patin", "patín", "transpaleta")):
            return "patin"
        if "silo" in s and "tanque" not in s:
            return "silo"
        if "tanque" in s:
            return "tanque"
        if "tolva" in s:
            return "tolva"
    if raw_s:
        return "otro"
    return ""


def _resolver_tipo_instrumento_str(raw: Any, *, otro_spec: Any = None, default: str = "") -> str:
    txt = str(raw or "").strip()
    if txt.lower() in ("otro", "otro (especificar)"):
        esp = str(otro_spec or "").strip()
        if esp and esp.lower() not in ("otro", "otro (especificar)"):
            return esp
        return default
    return txt or default


def _normalizar_excentricidad_no_aplica_meta(
    *,
    aplica_exc: bool,
    motivo_raw: Any,
    icono_raw: Any,
    otro_esp_raw: Any,
    tipo_inst: str = "",
) -> Tuple[str, str, str]:
    """Devuelve `(motivo_no_excentricidad, excentricidad_icono, excentricidad_otro_especificacion)` coherentes."""
    esp = str(otro_esp_raw or "").strip()
    ico = str(icono_raw or "").strip().upper()
    mot_raw_s = str(motivo_raw or "").strip()
    if not aplica_exc:
        if ico == "OTRO" or mot_raw_s.lower() in (
            "otro",
            "otro (especificar)",
            "otro (sin ícono — especificar)",
            "otro (sin icono — especificar)",
        ):
            return ("otro", "OTRO", esp)
        if ico in ("GRUA", "PATIN", "TANQUE", "TOLVA", "SILO"):
            return (ico.lower(), ico, "")
        mot_n = _normalizar_motivo_no_exc(mot_raw_s, tipo_inst)
        if not mot_n:
            mot_n = "otro" if esp else "tolva"
        if mot_n == "otro":
            return ("otro", "OTRO", esp or mot_raw_s)
        return (mot_n, mot_n.upper(), "")
    return ("", "", "")


def _snap_decimal_d(val: Decimal, d_dec: Optional[Decimal]) -> Decimal:
    """Cuantiza un Decimal al múltiplo más cercano de d (si d > 0)."""
    if d_dec is not None and d_dec > 0:
        return (val / d_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * d_dec
    return val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize()


def deducir_carga_excentricidad(
    os_row: Optional[Dict[str, Any]] = None,
    dt_json: Optional[Dict[str, Any]] = None,
    pdf_meta: Optional[Dict[str, Any]] = None,
    raw_exc: Optional[List[Dict[str, Any]]] = None,
    division_e: Any = 1,
    capacidad_maxima: Any = 0,
) -> Optional[float]:
    """Determina la carga real de Excentricidad sin recurrir a la carga de Repetibilidad.

    Prioridad estricta:
      1. Campo explícito numérico > 0 en filas de excentricidad (`carga`, `carga_conocida`,
         `carga_kg`, `valor_nominal`) o en encabezado OS/JSON/PDF (`carga_excentricidad`,
         `carga_exc`, `carga_prueba_excentricidad`, `valor_excentricidad`).
      2. Inferencia desde las lecturas de excentricidad:
         a) Si existe lectura final y error (`lectura_final - error`), usa moda/mediana
            cuantizada al múltiplo más cercano de `d`.
         b) Si no hay error guardado, usa la lectura del Centro (Posición 1) o mediana de
            lecturas disponibles redondeada al escalón cercano.
      3. ÚNICAMENTE si no hay lecturas de excentricidad capturadas, `capacidad_maxima / 3`
         redondeado al múltiplo de `d`.
    """
    os_d = os_row or {}
    dt_d = dt_json or {}
    pm_d = pdf_meta or {}
    rows = [r for r in (raw_exc or []) if isinstance(r, dict)]
    d_dec = _to_decimal_flexible(division_e)
    if d_dec is not None and d_dec <= 0:
        d_dec = None

    # 1. Campo explícito en filas o bloque de excentricidad
    for r in rows:
        for fk in ("carga_conocida", "carga", "carga_kg", "valor_nominal"):
            c_dec = _to_decimal_flexible(r.get(fk))
            if c_dec is not None and c_dec > 0:
                return float(c_dec)

    for src in (os_d, dt_d, pm_d):
        if not isinstance(src, dict):
            continue
        for hk in (
            "carga_excentricidad",
            "carga_exc",
            "carga_prueba_excentricidad",
            "valor_excentricidad",
        ):
            c_dec = _to_decimal_flexible(src.get(hk))
            if c_dec is not None and c_dec > 0:
                return float(c_dec)

    # 2a. Inferencia desde (L. Final - Error) con Decimal
    cands_from_err: List[Decimal] = []
    lecturas_centro: List[Decimal] = []
    lecturas_todas: List[Decimal] = []

    for idx, r in enumerate(rows):
        ind_f_raw = (
            r.get("indicacion_final")
            if r.get("indicacion_final") is not None
            else (r.get("lectura_final") if r.get("lectura_final") is not None else r.get("indicacion"))
        )
        ind_i_raw = (
            r.get("indicacion_inicial")
            if r.get("indicacion_inicial") is not None
            else r.get("lectura_inicial")
        )
        err_f_raw = (
            r.get("error_final")
            if r.get("error_final") is not None
            else (r.get("error") if r.get("error") is not None else r.get("error_fila"))
        )
        f_dec = _to_decimal_flexible(ind_f_raw)
        i_dec = _to_decimal_flexible(ind_i_raw)
        e_dec = _to_decimal_flexible(err_f_raw)

        if f_dec is not None and f_dec > 0 and e_dec is not None:
            cand = _snap_decimal_d(f_dec - e_dec, d_dec)
            if cand > 0:
                cands_from_err.append(cand)
        elif i_dec is not None and i_dec > 0:
            err_i_dec = _to_decimal_flexible(r.get("error_inicial"))
            if err_i_dec is not None:
                cand_i = _snap_decimal_d(i_dec - err_i_dec, d_dec)
                if cand_i > 0:
                    cands_from_err.append(cand_i)

        pos_txt = str(r.get("posicion") or r.get("posicion_label") or r.get("posicion_nombre") or "").strip().lower()
        pos_id = parsear_int_seguro(r.get("posicion_id") or r.get("punto"), None)
        best_l = f_dec if (f_dec is not None and f_dec > 0) else (i_dec if (i_dec is not None and i_dec > 0) else None)
        if best_l is not None:
            lecturas_todas.append(best_l)
            if "centro" in pos_txt or pos_id == 1 or (idx == 0 and not pos_txt):
                lecturas_centro.append(best_l)

    if cands_from_err:
        counts = Counter(cands_from_err).most_common()
        max_freq = counts[0][1]
        top_vals = sorted([val for val, freq in counts if freq == max_freq])
        chosen = top_vals[len(top_vals) // 2]
        return float(chosen)

    # 2b. Centro o mediana de lecturas disponibles
    if lecturas_centro:
        c0 = lecturas_centro[0]
        snapped = _snap_decimal_d(c0, d_dec) if d_dec is not None else c0.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        if snapped > 0:
            return float(snapped)

    if lecturas_todas:
        s_vals = sorted(lecturas_todas)
        med = s_vals[len(s_vals) // 2]
        snapped = _snap_decimal_d(med, d_dec) if d_dec is not None else med.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        if snapped > 0:
            return float(snapped)

    # 3. Fallback solo si NO hay ninguna lectura capturada todavía
    cap_dec = _to_decimal_flexible(capacidad_maxima)
    if cap_dec is not None and cap_dec > 0:
        tercio = _snap_decimal_d(cap_dec / Decimal("3"), d_dec)
        if tercio > 0:
            return float(tercio)
    return None


def _evaluar_subpruebas_nom010(
    rows: List[Dict[str, Any]],
    clase: str,
    division_e: Any,
    unidad: str,
    carga_default: Optional[float] = None,
    *,
    es_multi_intervalo: bool = False,
    intervalos: Any = None,
) -> List[Dict[str, Any]]:
    """Normaliza filas de Repetibilidad / Excentricidad y calcula error inicial, final y EMT 2×."""
    if not rows:
        return []
    prepared: List[Dict[str, Any]] = []
    for idx, r in enumerate(rows, start=1):
        carga = None
        for fk in ("carga_conocida", "valor_nominal", "carga", "carga_kg"):
            cand_c = r.get(fk)
            cand_num = parsear_float_seguro(cand_c)
            if cand_num is not None and cand_num > 0:
                carga = cand_c
                break
        if carga is None:
            carga = carga_default
        ind_i = r.get("indicacion_inicial") if r.get("indicacion_inicial") is not None else r.get("lectura_inicial")
        ind_f = r.get("indicacion_final") if r.get("indicacion_final") is not None else r.get("lectura_final")
        has_carga = parsear_float_seguro(carga) is not None and (parsear_float_seguro(carga) or 0.0) > 0
        # Recalcular siempre con Decimal desde Indicación - Carga cuando existan lecturas y carga real
        err_i = None if (has_carga and parsear_float_seguro(ind_i) is not None) else r.get("error_inicial")
        err_f_raw = r.get("error_final") if r.get("error_final") is not None else (r.get("error") if r.get("error") is not None else r.get("error_fila"))
        err_f = None if (has_carga and parsear_float_seguro(ind_f) is not None) else err_f_raw
        item = {
            "punto": r.get("posicion") or r.get("punto") or r.get("punto_id") or idx,
            "posicion": r.get("posicion") or str(r.get("punto") or idx),
            "carga_conocida": carga if carga is not None else (ind_f if ind_f is not None else 0),
            "indicacion_inicial": ind_i,
            "error_inicial": err_i,
            "indicacion_final": ind_f,
            "error_final": err_f,
        }
        prepared.append(item)
    if not prepared:
        return []
    ev = evaluar_mediciones_nom010(
        clase=clase,
        division_e=division_e or 1,
        puntos=prepared,
        unidad_carga=unidad,
        unidad_division=unidad,
        es_multi_intervalo=es_multi_intervalo,
        intervalos=intervalos,
    )
    out: List[Dict[str, Any]] = []
    for orig, calc in zip(prepared, ev["puntos"]):
        merged = dict(calc)
        if orig.get("posicion"):
            merged["posicion"] = orig["posicion"]
        out.append(merged)
    return out


def construir_borrador_desde_os(
    os_row: Dict[str, Any],
    det_exactitud: Optional[List[Dict[str, Any]]] = None,
    patrones_default: Optional[List[Dict[str, Any]]] = None,
    *,
    det_repetibilidad: Optional[List[Dict[str, Any]]] = None,
    det_excentricidad: Optional[List[Dict[str, Any]]] = None,
    pdf_bytes: Optional[bytes] = None,
    equipo_fallback: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construye el payload inicial de un Informe de Ajuste a partir de una OS existente.

    Extrae especificaciones y mediciones en cascada:
      1) Columnas planas + det_exactitud / det_repetibilidad / det_excentricidad
      2) datos_tecnicos_json
      3) PDF generado de la OS (respaldo histórico ej. OS-26-846)
      4) Catálogo equipos_cliente
    """
    folio = str(os_row.get("folio_os") or "").strip()
    es_ent = bool(os_row.get("es_entrenamiento")) or folio.upper().startswith("ENT-")
    dt_json = _json_loads_safe(os_row.get("datos_tecnicos_json"), {})
    if not isinstance(dt_json, dict):
        dt_json = {}

    raw_pdf_bytes = pdf_bytes
    if raw_pdf_bytes is None:
        raw_b64 = os_row.get("pdf_base64") or os_row.get("pdf_b64") or ""
        if isinstance(raw_b64, str) and raw_b64.strip():
            try:
                raw_pdf_bytes = base64.b64decode(raw_b64.split(",", 1)[-1].strip())
            except Exception:
                raw_pdf_bytes = None
    pdf_meta = extraer_datos_os_desde_pdf_bytes(raw_pdf_bytes) if raw_pdf_bytes else {}
    eq_fb = dict(equipo_fallback or {})

    unidad = str(
        os_row.get("unidad_medida")
        or dt_json.get("unidad_medida")
        or pdf_meta.get("unidad_medida")
        or "kg"
    ).strip() or "kg"

    cap_raw = (
        os_row.get("capacidad_maxima")
        or os_row.get("alcance_max")
        or os_row.get("cap_maxima")
        or os_row.get("instrumento_capacidad")
        or dt_json.get("capacidad_maxima")
        or dt_json.get("alcance_max")
        or dt_json.get("cap_maxima")
        or dt_json.get("capacidad")
        or pdf_meta.get("capacidad_maxima")
        or eq_fb.get("capacidad_max")
        or 0
    )
    cap_num = _to_float_opt(cap_raw) or 0.0
    if isinstance(cap_raw, str) and not os_row.get("unidad_medida"):
        m_u = re.search(r"\b(kg|g|mg|lb|t|ton)\b", cap_raw, re.IGNORECASE)
        if m_u:
            unidad = m_u.group(1).lower()

    div_raw = (
        os_row.get("division_minima")
        or os_row.get("div_verificacion")
        or os_row.get("div_minima")
        or os_row.get("instrumento_division")
        or dt_json.get("division_minima")
        or dt_json.get("div_minima")
        or dt_json.get("division_e")
        or pdf_meta.get("division_e")
        or eq_fb.get("division_min")
        or 1
    )
    div_e_num = _to_float_opt(div_raw) or 1.0

    clase_forzada = normalizar_clase_exactitud(
        os_row.get("clase_exactitud")
        or dt_json.get("clase_exactitud")
        or pdf_meta.get("clase_exactitud")
    )
    raw_intervalos_os = (
        os_row.get("intervalos")
        or os_row.get("intervalos_json")
        or dt_json.get("intervalos")
        or dt_json.get("intervalos_json")
        or pdf_meta.get("intervalos")
        or eq_fb.get("intervalos_json")
        or eq_fb.get("intervalos")
    )
    parsed_iv_os = parse_intervalos_lista(raw_intervalos_os)
    es_multi_os = bool(
        os_row.get("es_multi_intervalo")
        or dt_json.get("es_multi_intervalo")
        or eq_fb.get("es_multi_intervalo")
        or len(parsed_iv_os) >= 2
    )
    iv_norm_ok = False
    iv_norm_list: List[Dict[str, Any]] = []
    if es_multi_os and len(parsed_iv_os) >= 2:
        try:
            _iv_res = normalizar_intervalos(
                True,
                parsed_iv_os,
                capacidad_max=cap_num if cap_num > 0 else cap_raw,
                division_min=div_e_num if div_e_num > 0 else div_raw,
            )
            iv_norm_ok = bool(_iv_res.get("es_multi_intervalo"))
            iv_norm_list = list(_iv_res.get("intervalos") or [])
            if iv_norm_ok and iv_norm_list:
                cap_num = float(_iv_res["capacidad_max"])
                div_e_num = float(_iv_res["division_min"])
        except Exception:
            iv_norm_ok = False
            iv_norm_list = []

    nom = clasificar_instrumento_nom010(
        capacidad_maxima=cap_num if cap_num > 0 else cap_raw,
        division_e=div_e_num if div_e_num > 0 else div_raw,
        unidad_capacidad=unidad,
        unidad_division=unidad,
        clase_forzada=clase_forzada,
        es_multi_intervalo=iv_norm_ok,
        intervalos=iv_norm_list,
    )

    puntos: List[Dict[str, Any]] = []
    raw_ex = list(det_exactitud or [])
    usa_sust = bool(
        os_row.get("usa_sustitucion")
        or os_row.get("aplica_cargas_sustitucion")
        or os_row.get("aplica_enlaces_sustitucion")
        or dt_json.get("aplica_cargas_sustitucion")
        or pdf_meta.get("aplica_cargas_sustitucion")
    )
    if isinstance(dt_json, dict) and (usa_sust or not raw_ex):
        for k_dt in ("exactitud_sustitucion", "cargas_sustitucion", "sustitucion", "exactitud", "linealidad", "puntos_exactitud"):
            cand = dt_json.get(k_dt)
            if isinstance(cand, list) and cand:
                raw_ex = cand
                if "sust" in k_dt:
                    usa_sust = True
                break
    if not raw_ex and pdf_meta.get("exactitud"):
        raw_ex = list(pdf_meta["exactitud"])

    for idx, row in enumerate(raw_ex, start=1):
        carga = (
            row.get("valor_nominal")
            if row.get("valor_nominal") is not None
            else (row.get("carga_kg") if row.get("carga_kg") is not None else row.get("carga_conocida"))
        )
        agua = row.get("agua_kg") if row.get("agua_kg") is not None else row.get("agua")
        pesas = row.get("pesas_kg") if row.get("pesas_kg") is not None else row.get("pesas")
        agua_pesas = row.get("agua_pesas_kg") if row.get("agua_pesas_kg") is not None else row.get("agua_pesas")
        regreso = row.get("regreso_kg") if row.get("regreso_kg") is not None else row.get("regreso")
        if usa_sust and agua_pesas is not None:
            carga_ref = agua_pesas
        else:
            carga_ref = carga if carga is not None else (pesas or 0)
        ind_ini = (
            row.get("lectura_inicial")
            if row.get("lectura_inicial") is not None
            else (row.get("lectura_antes") if row.get("lectura_antes") is not None else row.get("indicacion_inicial"))
        )
        ind_fin = (
            row.get("lectura_final")
            if row.get("lectura_final") is not None
            else (
                row.get("indicacion")
                if row.get("indicacion") is not None
                else (row.get("lectura_despues") if row.get("lectura_despues") is not None else row.get("indicacion_final"))
            )
        )
        err_ini = row.get("error_antes") if row.get("error_antes") is not None else row.get("error_inicial")
        err_fin = (
            row.get("error_fila")
            if row.get("error_fila") is not None
            else (
                row.get("error")
                if row.get("error") is not None
                else (row.get("error_despues") if row.get("error_despues") is not None else row.get("error_final"))
            )
        )
        puntos.append({
            "punto": row.get("punto_id") or row.get("num_punto") or row.get("punto") or idx,
            "carga_conocida": carga_ref,
            "indicacion_inicial": ind_ini,
            "error_inicial": err_ini,
            "indicacion_final": ind_fin,
            "error_final": err_fin,
            "agua": agua,
            "pesas": pesas,
            "agua_pesas": agua_pesas,
            "regreso": regreso,
            "es_sustitucion": bool(usa_sust or (agua is not None and regreso is not None)),
        })

    if not puntos and nom["capacidad_maxima"] > 0:
        cap_f = float(nom["capacidad_maxima"])
        for idx, pct in enumerate((0.1, 0.25, 0.5, 0.75, 1.0), start=1):
            c_val = round(cap_f * pct, 4)
            puntos.append({
                "punto": idx,
                "carga_conocida": c_val,
                "indicacion_inicial": c_val,
                "indicacion_final": c_val,
            })

    eval_res = evaluar_mediciones_nom010(
        clase=nom["clase"],
        division_e=nom["division_e"],
        puntos=puntos,
        unidad_carga=unidad,
        unidad_division=unidad,
        es_multi_intervalo=iv_norm_ok,
        intervalos=iv_norm_list,
    )

    # Repetibilidad y Excentricidad
    raw_rep = list(det_repetibilidad or [])
    if not raw_rep and isinstance(dt_json.get("repetibilidad"), list):
        raw_rep = list(dt_json.get("repetibilidad") or [])
    if not raw_rep and pdf_meta.get("repetibilidad"):
        raw_rep = list(pdf_meta["repetibilidad"])
    carga_rep_def = _to_float_opt(
        os_row.get("valor_repetibilidad") or dt_json.get("valor_repetibilidad") or dt_json.get("carga_repetibilidad")
    )
    rep_eval = _evaluar_subpruebas_nom010(
        raw_rep, nom["clase"], nom["division_e"], unidad, carga_default=carga_rep_def,
        es_multi_intervalo=iv_norm_ok, intervalos=iv_norm_list,
    )

    raw_exc = list(det_excentricidad or [])
    if not raw_exc and isinstance(dt_json.get("excentricidad"), list):
        raw_exc = list(dt_json.get("excentricidad") or [])
    if not raw_exc and pdf_meta.get("excentricidad"):
        raw_exc = list(pdf_meta["excentricidad"])
    tipo_inst_final = _resolver_tipo_instrumento_str(
        os_row.get("tipo_instrumento")
        or os_row.get("bascula_tipo")
        or pdf_meta.get("tipo_instrumento"),
        otro_spec=os_row.get("tipo_instrumento_otro")
        or dt_json.get("tipo_instrumento_otro")
        or os_row.get("excentricidad_otro_especificacion")
        or dt_json.get("excentricidad_otro_especificacion"),
        default="Báscula electrónica",
    )
    motivo_no_exc = str(
        os_row.get("motivo_no_excentricidad")
        or dt_json.get("motivo_no_excentricidad")
        or pdf_meta.get("motivo_no_excentricidad")
        or ""
    ).strip()
    exc_icono_raw = str(
        os_row.get("excentricidad_icono")
        or dt_json.get("excentricidad_icono")
        or pdf_meta.get("excentricidad_icono")
        or ""
    ).strip()
    exc_otro_raw = str(
        os_row.get("excentricidad_otro_especificacion")
        or dt_json.get("excentricidad_otro_especificacion")
        or pdf_meta.get("excentricidad_otro_especificacion")
        or ""
    ).strip()

    aplica_exc = os_row.get("aplica_excentricidad")
    if pdf_meta and pdf_meta.get("aplica_excentricidad") is False:
        aplica_exc = False
    elif aplica_exc is None:
        aplica_exc = dt_json.get("aplica_excentricidad")
    if aplica_exc is None:
        aplica_exc = True
    elif isinstance(aplica_exc, str):
        aplica_exc = aplica_exc.strip().upper() not in ("NO", "N", "0", "FALSE")
    else:
        aplica_exc = bool(aplica_exc)

    any_exc_lectura = any(
        r.get("indicacion_inicial") is not None
        or r.get("lectura_inicial") is not None
        or r.get("indicacion_final") is not None
        or r.get("lectura_final") is not None
        for r in raw_exc
    )
    if raw_exc and not any_exc_lectura:
        aplica_exc = False
        raw_exc = []
    if not raw_exc and (
        exc_icono_raw.upper() == "OTRO"
        or bool(exc_otro_raw)
        or _normalizar_motivo_no_exc(motivo_no_exc, tipo_inst_final)
    ):
        aplica_exc = False

    motivo_no_exc, exc_icono, exc_otro_esp = _normalizar_excentricidad_no_aplica_meta(
        aplica_exc=bool(aplica_exc),
        motivo_raw=motivo_no_exc,
        icono_raw=exc_icono_raw,
        otro_esp_raw=exc_otro_raw,
        tipo_inst=tipo_inst_final,
    )

    forma_exc = _normalizar_forma_exc(
        os_row.get("forma_excentricidad")
        or os_row.get("geometria_excentricidad")
        or os_row.get("geometria_puntos")
        or dt_json.get("forma_excentricidad")
        or dt_json.get("geometria_excentricidad")
        or dt_json.get("geometria_plataforma")
        or pdf_meta.get("forma_excentricidad"),
        tipo_inst=tipo_inst_final,
        exc_rows=raw_exc,
    )

    carga_exc_def = deducir_carga_excentricidad(
        os_row=os_row,
        dt_json=dt_json,
        pdf_meta=pdf_meta,
        raw_exc=raw_exc,
        division_e=nom["division_e"],
        capacidad_maxima=nom["capacidad_maxima"],
    )
    exc_eval = _evaluar_subpruebas_nom010(
        raw_exc, nom["clase"], nom["division_e"], unidad, carga_default=carga_exc_def,
        es_multi_intervalo=iv_norm_ok, intervalos=iv_norm_list,
    ) if aplica_exc else []

    correo_cliente = str(os_row.get("correo_destino") or os_row.get("correo_cliente") or "").strip()
    direccion = str(os_row.get("cliente_direccion") or os_row.get("sucursal_nombre") or os_row.get("direccion") or "").strip()
    fecha_serv = os_row.get("fecha_servicio") or os_row.get("fecha") or date.today().isoformat()
    if hasattr(fecha_serv, "isoformat"):
        fecha_serv = fecha_serv.isoformat()[:10]
    obs_val = str(
        os_row.get("observaciones")
        or pdf_meta.get("observaciones")
        or "Se realiza ajuste metrológico dejando el instrumento operando dentro de EMT en servicio conforme a NOM-010-SCFI-1994."
    ).strip()
    leyenda_max_prima = generar_leyenda_max_prima(
        nom["capacidad_maxima"],
        unidad=unidad,
        d=nom["division_e"],
        repetibilidad=rep_eval,
        excentricidad=exc_eval,
        linealidad=eval_res["puntos"],
        carga_excentricidad=carga_exc_def,
        aplica_excentricidad=bool(aplica_exc),
        aplica_cargas_sustitucion=bool(usa_sust),
    )
    obs_val = actualizar_observaciones_con_max_prima(
        obs_val,
        "",
        leyenda_max_prima,
        editado_manualmente=False,
    )

    return {
        "os_id": os_row.get("id"),
        "folio_os": folio,
        "equipo_id": os_row.get("equipo_id") or eq_fb.get("id"),
        "cliente_id": os_row.get("id_cliente") or os_row.get("cliente_id"),
        "cliente_nombre": str(os_row.get("cliente_nombre") or os_row.get("empresa") or ""),
        "cliente_direccion": direccion,
        "fecha_servicio": str(fecha_serv)[:10],
        "fecha_emision": date.today().isoformat(),
        "fecha_proximo_servicio": "",
        "marca": str(os_row.get("marca") or pdf_meta.get("marca") or eq_fb.get("marca") or ""),
        "modelo": str(os_row.get("modelo") or pdf_meta.get("modelo") or eq_fb.get("modelo") or ""),
        "numero_serie": str(os_row.get("serie") or os_row.get("numero_serie") or pdf_meta.get("numero_serie") or eq_fb.get("numero_serie") or ""),
        "id_instrumento": str(os_row.get("id_equipo") or os_row.get("id_instrumento") or pdf_meta.get("id_instrumento") or eq_fb.get("id_equipo") or ""),
        "ubicacion": str(os_row.get("ubicacion") or pdf_meta.get("ubicacion") or eq_fb.get("ubicacion") or ""),
        "tipo_instrumento": tipo_inst_final,
        "capacidad_maxima": nom["capacidad_maxima"],
        "division_e": nom["division_e"],
        "unidad_medida": nom["unidad_capacidad"],
        "clase_exactitud": nom["clase"],
        "tramos_emt": nom["tramos"],
        "es_multi_intervalo": iv_norm_ok,
        "intervalos": iv_norm_list,
        "intervalos_json": _json_dumps_safe(iv_norm_list) if iv_norm_ok else "[]",
        "patrones_utilizados": patrones_default or [],
        "metodo_ajuste": DEFAULT_METODO_AJUSTE,
        "norma_aplicable": DEFAULT_NORMA_APLICABLE,
        "trazabilidad_nota": DEFAULT_TRAZABILIDAD,
        "mediciones": eval_res["puntos"],
        "repetibilidad": rep_eval,
        "excentricidad": exc_eval,
        "carga_excentricidad": carga_exc_def,
        "aplica_excentricidad": bool(aplica_exc),
        "motivo_no_excentricidad": motivo_no_exc,
        "excentricidad_icono": exc_icono,
        "excentricidad_otro_especificacion": exc_otro_esp,
        "forma_excentricidad": forma_exc,
        "aplica_cargas_sustitucion": bool(usa_sust),
        "max_error_inicial": eval_res["max_error_inicial"],
        "max_error_final": eval_res["max_error_final"],
        "dictamen": (
            "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)"
            if eval_res["todos_cumplen"] is True
            else ("NO CUMPLE CON EMT EN SERVICIO" if eval_res["todos_cumplen"] is False else "PENDIENTE DE EVALUACIÓN")
        ),
        "observaciones": obs_val,
        "leyenda_max_prima_auto": leyenda_max_prima,
        "tecnico_id": os_row.get("id_tecnico") or os_row.get("tecnico_id"),
        "tecnico_nombre": str(os_row.get("tecnico_nombre") or ""),
        "firma_tecnico_b64": os_row.get("firma_tecnico_b64") or os_row.get("firma_tecnico_descargada") or os_row.get("firma_digital") or "",
        "estado": ESTADO_BORRADOR,
        "nota_correccion": "",
        "es_entrenamiento": es_ent,
        "correo_destino": correo_cliente if "@" in correo_cliente else "",
        "correo_cc": "" if es_ent else RECEPCION_EMAIL,
    }


def _recalcular_y_normalizar_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(payload)
    unidad = str(data.get("unidad_medida") or "kg").strip() or "kg"
    raw_intervalos = data.get("intervalos") if data.get("intervalos") is not None else data.get("intervalos_json")
    es_multi = bool(data.get("es_multi_intervalo"))
    iv_norm = normalizar_intervalos(
        es_multi,
        raw_intervalos,
        capacidad_max=data.get("capacidad_maxima") or 0,
        division_min=data.get("division_e") or data.get("division_minima") or 1,
    )
    es_multi_eff = bool(iv_norm.get("es_multi_intervalo"))
    intervalos_eff = list(iv_norm.get("intervalos") or [])
    cap_in = iv_norm["capacidad_max"] if es_multi_eff else (data.get("capacidad_maxima") or 0)
    div_in = iv_norm["division_min"] if es_multi_eff else (data.get("division_e") or data.get("division_minima") or 1)
    nom = clasificar_instrumento_nom010(
        capacidad_maxima=cap_in,
        division_e=div_in,
        unidad_capacidad=unidad,
        unidad_division=unidad,
        clase_forzada=data.get("clase_exactitud"),
        es_multi_intervalo=es_multi_eff,
        intervalos=intervalos_eff,
    )
    meds = data.get("mediciones")
    if isinstance(meds, str):
        meds = _json_loads_safe(meds, [])
    eval_res = evaluar_mediciones_nom010(
        clase=nom["clase"],
        division_e=nom["division_e"],
        puntos=meds or [],
        unidad_carga=unidad,
        unidad_division=unidad,
        es_multi_intervalo=es_multi_eff,
        intervalos=intervalos_eff,
    )
    rep = data.get("repetibilidad")
    if isinstance(rep, str):
        rep = _json_loads_safe(rep, [])
    exc = data.get("excentricidad")
    if isinstance(exc, str):
        exc = _json_loads_safe(exc, [])
    pats = data.get("patrones_utilizados")
    if isinstance(pats, str):
        pats = _json_loads_safe(pats, [])
    if not pats:
        pats = data.get("patrones_snapshot")
        if isinstance(pats, str):
            pats = _json_loads_safe(pats, [])
    pat_ids = data.get("patrones_ids")
    if isinstance(pat_ids, str):
        pat_ids = _json_loads_safe(pat_ids, [])

    data["capacidad_maxima"] = nom["capacidad_maxima"]
    data["division_e"] = nom["division_e"]
    data["unidad_medida"] = nom["unidad_capacidad"]
    data["clase_exactitud"] = nom["clase"]
    data["tramos_emt"] = nom["tramos"]
    data["es_multi_intervalo"] = es_multi_eff
    data["intervalos"] = intervalos_eff
    data["intervalos_json"] = _json_dumps_safe(intervalos_eff) if es_multi_eff else "[]"
    data["patrones_utilizados"] = pats or []
    if pat_ids is not None:
        data["patrones_ids"] = [pid for pid in pat_ids if pid is not None]
    data["mediciones"] = eval_res["puntos"]
    data["repetibilidad"] = _evaluar_subpruebas_nom010(
        rep or [], nom["clase"], nom["division_e"], unidad,
        es_multi_intervalo=es_multi_eff, intervalos=intervalos_eff,
    )
    data["excentricidad"] = _evaluar_subpruebas_nom010(
        exc or [], nom["clase"], nom["division_e"], unidad,
        es_multi_intervalo=es_multi_eff, intervalos=intervalos_eff,
    )
    data["tipo_instrumento"] = _resolver_tipo_instrumento_str(
        data.get("tipo_instrumento"),
        otro_spec=data.get("tipo_instrumento_otro") or data.get("excentricidad_otro_especificacion"),
        default="",
    )
    data["aplica_excentricidad"] = bool(data.get("aplica_excentricidad", True))
    _mot_n, _ico_n, _esp_n = _normalizar_excentricidad_no_aplica_meta(
        aplica_exc=data["aplica_excentricidad"],
        motivo_raw=data.get("motivo_no_excentricidad"),
        icono_raw=data.get("excentricidad_icono"),
        otro_esp_raw=data.get("excentricidad_otro_especificacion"),
        tipo_inst=str(data.get("tipo_instrumento") or ""),
    )
    data["motivo_no_excentricidad"] = _mot_n
    data["excentricidad_icono"] = _ico_n
    data["excentricidad_otro_especificacion"] = _esp_n
    data["forma_excentricidad"] = _normalizar_forma_exc(
        data.get("forma_excentricidad"),
        tipo_inst=str(data.get("tipo_instrumento") or ""),
        exc_rows=data["excentricidad"],
    )
    data["aplica_cargas_sustitucion"] = bool(
        data.get("aplica_cargas_sustitucion")
        or any(bool(p.get("es_sustitucion")) for p in eval_res["puntos"])
    )
    data["metodo_ajuste"] = str(data.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE)
    data["norma_aplicable"] = str(data.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE)
    data["fecha_servicio"] = parsear_fecha_iso(data.get("fecha_servicio")) or date.today().isoformat()
    data["fecha_emision"] = parsear_fecha_iso(data.get("fecha_emision")) or date.today().isoformat()
    data["fecha_proximo_servicio"] = parsear_fecha_iso(data.get("fecha_proximo_servicio")) or ""
    data["max_error_inicial"] = eval_res["max_error_inicial"]
    data["max_error_final"] = eval_res["max_error_final"]
    if not data.get("dictamen") or str(data.get("dictamen")).strip() in (
        "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)",
        "NO CUMPLE CON EMT EN SERVICIO",
        "PENDIENTE DE EVALUACIÓN",
    ):
        if eval_res["todos_cumplen"] is True:
            data["dictamen"] = "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)"
        elif eval_res["todos_cumplen"] is False:
            data["dictamen"] = "NO CUMPLE CON EMT EN SERVICIO"
        else:
            data["dictamen"] = "PENDIENTE DE EVALUACIÓN"
    data["estado"] = normalizar_estado_informe(data.get("estado"))
    return data


ERROR_PATRONES_OBLIGATORIOS = (
    "Debes seleccionar al menos un lote de pesas patrón antes de enviar el informe a revisión."
)


def tiene_patrones_seleccionados(payload: Dict[str, Any]) -> bool:
    """Retorna True si el payload contiene al menos 1 juego/lote de pesas patrón."""
    if not isinstance(payload, dict):
        return False
    for key in ("patrones_utilizados", "patrones_snapshot", "patrones_ids"):
        raw = payload.get(key)
        if isinstance(raw, str):
            raw = _json_loads_safe(raw, [])
        if isinstance(raw, (list, tuple, set)):
            items = [x for x in raw if x not in (None, "", {})]
            if items:
                return True
    return False


def validar_patrones_para_estado(payload: Dict[str, Any], estado_dest: str) -> None:
    """Exige al menos 1 juego/lote de pesas patrón al pasar a PENDIENTE_REVISION o APROBADO."""
    if normalizar_estado_informe(estado_dest) in (ESTADO_PENDIENTE_REVISION, ESTADO_APROBADO):
        if not tiene_patrones_seleccionados(payload):
            raise ValueError(ERROR_PATRONES_OBLIGATORIOS)


def _hidrata_row_informe(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["tramos_emt"] = _json_loads_safe(out.get("tramos_emt_json"), [])
    iv_parsed = parse_intervalos_lista(out.get("intervalos") if out.get("intervalos") is not None else out.get("intervalos_json"))
    es_mi_row = bool(out.get("es_multi_intervalo")) and len(iv_parsed) >= 2
    out["es_multi_intervalo"] = es_mi_row
    out["intervalos"] = iv_parsed if es_mi_row else []
    out["intervalos_json"] = _json_dumps_safe(iv_parsed) if es_mi_row else "[]"
    out["patrones_utilizados"] = _json_loads_safe(out.get("patrones_json"), [])
    out["mediciones"] = _json_loads_safe(out.get("mediciones_json"), [])
    out["repetibilidad"] = _json_loads_safe(out.get("repetibilidad_json"), [])
    out["excentricidad"] = _json_loads_safe(out.get("excentricidad_json"), [])
    out["aplica_excentricidad"] = True if out.get("aplica_excentricidad") is None else bool(out.get("aplica_excentricidad"))
    _mot_h, _ico_h, _esp_h = _normalizar_excentricidad_no_aplica_meta(
        aplica_exc=out["aplica_excentricidad"],
        motivo_raw=out.get("motivo_no_excentricidad"),
        icono_raw=out.get("excentricidad_icono"),
        otro_esp_raw=out.get("excentricidad_otro_especificacion"),
        tipo_inst=str(out.get("tipo_instrumento") or "") if not out["aplica_excentricidad"] else "",
    )
    out["motivo_no_excentricidad"] = _mot_h
    out["excentricidad_icono"] = _ico_h
    out["excentricidad_otro_especificacion"] = _esp_h
    out["forma_excentricidad"] = _normalizar_forma_exc(
        out.get("forma_excentricidad"),
        tipo_inst=str(out.get("tipo_instrumento") or ""),
        exc_rows=out["excentricidad"],
    )
    out["aplica_cargas_sustitucion"] = bool(
        out.get("aplica_cargas_sustitucion")
        or any(bool(p.get("es_sustitucion")) for p in out["mediciones"])
    )
    out["metodo_ajuste"] = str(out.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE)
    out["norma_aplicable"] = str(out.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE)
    out["nota_correccion"] = str(out.get("nota_correccion") or "")
    out["estado_raw"] = out.get("estado")
    out["estado"] = normalizar_estado_informe(out.get("estado"))
    num_txt = str(out.get("numero_informe") or "").strip()
    out["numero_informe"] = num_txt or None
    out["folio_bloqueado"] = bool(out.get("folio_bloqueado")) or (
        bool(num_txt) and out["estado"] in (ESTADO_PENDIENTE_REVISION, ESTADO_APROBADO)
    )
    if out.get("capacidad_maxima") or not out["tramos_emt"]:
        nom = clasificar_instrumento_nom010(
            out.get("capacidad_maxima") or 0,
            out.get("division_e") or 1,
            unidad_capacidad=out.get("unidad_medida") or "kg",
            clase_forzada=out.get("clase_exactitud"),
            es_multi_intervalo=bool(out.get("es_multi_intervalo")),
            intervalos=out.get("intervalos") or [],
        )
        out["tramos_emt"] = nom["tramos"]
    for k in ("fecha_servicio", "fecha_emision", "fecha_proximo_servicio", "reviso_fecha", "fecha_envio_correo", "enviado_correo_at", "created_at", "updated_at"):
        v = out.get(k)
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        elif v is None and k == "fecha_proximo_servicio":
            out[k] = ""
    firma_tec = str(out.get("firma_tecnico_b64") or out.get("firma_tecnico_base64") or "").strip()
    firma_rev = str(out.get("reviso_firma_b64") or out.get("firma_revisor_base64") or "").strip()
    out["firma_tecnico_b64"] = firma_tec
    out["firma_tecnico_base64"] = firma_tec
    out["reviso_firma_b64"] = firma_rev
    out["firma_revisor_base64"] = firma_rev

    if not out.get("enviado_correo_at") and out.get("fecha_envio_correo"):
        out["enviado_correo_at"] = out.get("fecha_envio_correo")
    if not out.get("enviado_a_correo") and out.get("correo_enviado") and out.get("correo_destino"):
        out["enviado_a_correo"] = str(out.get("correo_destino") or "").strip()
    out["enviado_a_correo"] = str(out.get("enviado_a_correo") or "").strip()
    out["enviado_por"] = str(out.get("enviado_por") or "").strip()
    out["enviado_por_correo_flag"] = es_informe_enviado_por_correo(out)
    out["correo_cliente_sugerido"] = str(
        out.get("correo_cliente_sugerido")
        or out.get("enviado_a_correo")
        or out.get("correo_destino")
        or ""
    ).strip()
    out["correo_recepcion"] = obtener_correo_recepcion()
    out["es_entrenamiento"] = bool(out.get("es_entrenamiento")) or str(out.get("numero_informe") or "").startswith("ENT-")
    return out


def construir_cuerpo_correo_informe_html(informe: Dict[str, Any]) -> str:
    num = informe.get("numero_informe") or ""
    folio = informe.get("folio_os") or ""
    cliente = informe.get("cliente_nombre") or ""
    equipo = f"{informe.get('marca') or ''} {informe.get('modelo') or ''}".strip() or "Báscula"
    serie = informe.get("numero_serie") or "S/D"
    clase = informe.get("clase_exactitud") or "III"
    dictamen = informe.get("dictamen") or "CUMPLE CON EMT EN SERVICIO"
    revisor = informe.get("reviso_nombre") or "Control de Calidad"
    return f"""
    <html>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; color:#1D1D1F; background:#FFFFFF; margin:0; padding:24px;">
      <div style="max-width:620px; margin:0 auto; border:1px solid #E5E5EA; border-radius:10px; overflow:hidden;">
        <div style="background:#C8102E; color:#FFFFFF; padding:16px 20px;">
          <div style="font-size:12px; letter-spacing:0.6px; text-transform:uppercase; opacity:0.9;">Básculas PESA S.A. de C.V.</div>
          <div style="font-size:18px; font-weight:700; margin-top:4px;">Informe de Servicio — Ajuste Metrológico {num}</div>
        </div>
        <div style="padding:20px; font-size:14px; line-height:1.5;">
          <p>Estimado cliente <strong>{cliente}</strong>,</p>
          <p>Adjuntamos su <strong>Informe de Servicio de Ajuste Metrológico ({num})</strong> correspondiente a la Orden de Servicio <strong>{folio}</strong>.</p>
          <table style="width:100%; border-collapse:collapse; margin:14px 0; font-size:13px;">
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Equipo / Serie</td><td style="padding:6px 8px; border:1px solid #E5E5EA; font-weight:600;">{equipo} · S/N {serie}</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Clase NOM-010-SCFI-1994</td><td style="padding:6px 8px; border:1px solid #E5E5EA;">Clase {clase} (EMT en servicio ±1.0e / ±2.0e / ±3.0e)</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Dictamen</td><td style="padding:6px 8px; border:1px solid #E5E5EA; font-weight:600;">{dictamen}</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Revisó / Autorizó</td><td style="padding:6px 8px; border:1px solid #E5E5EA;">{revisor}</td></tr>
          </table>
          <p style="color:#5C5C62; font-size:12px;">Cualquier duda técnica o seguimiento con gusto le atendemos.</p>
        </div>
      </div>
    </body>
    </html>
    """


def enviar_correo_informe_sync(
    informe: Dict[str, Any],
    pdf_bytes: bytes,
    correo_destino: str,
    cc_adicional: str = "",
) -> Tuple[bool, str, str]:
    """Envía por SMTP el PDF de 2 páginas. CC automático a recepcion@basculaspesa.com.mx en producción."""
    dest = str(correo_destino or "").strip()
    if "@" not in dest:
        raise ValueError("El correo electrónico del cliente es obligatorio y debe ser válido.")

    es_ent = bool(informe.get("es_entrenamiento")) or str(informe.get("numero_informe") or "").startswith("ENT-")
    cc_parts: List[str] = []
    if not es_ent:
        cc_parts.append(RECEPCION_EMAIL)
    for raw_c in re.split(r"[;,]", str(cc_adicional or "")):
        c_clean = raw_c.strip()
        if c_clean and "@" in c_clean and c_clean.lower() not in [x.lower() for x in cc_parts]:
            if es_ent and c_clean.lower() == RECEPCION_EMAIL:
                continue
            cc_parts.append(c_clean)
    cc_final = ", ".join(cc_parts)

    host = os.environ.get("PESA_SMTP_HOST") or os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("PESA_SMTP_PORT") or os.environ.get("SMTP_PORT") or "587")
    user = os.environ.get("PESA_EMAIL_USER") or os.environ.get("SMTP_USER") or os.environ.get("EMAIL_USER") or ""
    password = os.environ.get("PESA_EMAIL_PASS") or os.environ.get("SMTP_PASSWORD") or os.environ.get("EMAIL_PASS") or ""
    if not user or not password:
        raise RuntimeError("Credenciales SMTP no configuradas en variables de entorno.")

    num = informe.get("numero_informe") or "Informe"
    folio = informe.get("folio_os") or ""
    asunto = f"Informe de Ajuste {num} — OS {folio} — {informe.get('cliente_nombre', '')}".strip(" —")
    if es_ent:
        asunto = f"[ENTRENAMIENTO] {asunto}"

    msg = MIMEMultipart("mixed")
    msg["From"] = f"Básculas PESA Servicio Técnico <{user}>"
    msg["To"] = dest
    if cc_final:
        msg["Cc"] = cc_final
    msg["Subject"] = asunto

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(f"Adjuntamos Informe de Ajuste {num} (OS {folio}).", "plain", "utf-8"))
    alt.attach(MIMEText(construir_cuerpo_correo_informe_html(informe), "html", "utf-8"))
    msg.attach(alt)

    from services.folio_2027_service import sanitizar_folio_archivo
    adj = MIMEApplication(pdf_bytes, _subtype="pdf")
    adj_name = f"Informe_Ajuste_{sanitizar_folio_archivo(num)}_{sanitizar_folio_archivo(folio)}.pdf".replace(" ", "_")
    adj.add_header("Content-Disposition", "attachment", filename=adj_name)
    msg.attach(adj)

    destinos_smtp = [d.strip() for d in re.split(r"[;,]", dest) if "@" in d] + cc_parts
    if es_ent:
        destinos_smtp = [r for r in destinos_smtp if r.lower() != RECEPCION_EMAIL]

    ctx = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=30) as srv:
        srv.ehlo()
        srv.starttls(context=ctx)
        srv.ehlo()
        srv.login(user, password)
        srv.sendmail(user, destinos_smtp, msg.as_string())

    return True, cc_final, f"Correo enviado a {dest}" + (f" (CC: {cc_final})" if cc_final else "")


EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def parsear_y_validar_correos(raw: Any, *, obligatorio: bool = True) -> List[str]:
    """Separa correos por coma o punto y coma, deduplica y valida sintaxis estricta."""
    texto = str(raw or "").strip()
    if not texto:
        if obligatorio:
            raise ValueError("Debes ingresar al menos un correo destinatario válido en «Para».")
        return []
    partes = [p.strip() for p in re.split(r"[,;\s]+", texto) if p.strip()]
    if not partes and obligatorio:
        raise ValueError("Debes ingresar al menos un correo destinatario válido en «Para».")
    vistos: set[str] = set()
    validos: List[str] = []
    invalidos: List[str] = []
    for p in partes:
        if not EMAIL_RE.match(p):
            invalidos.append(p)
            continue
        k = p.lower()
        if k not in vistos:
            vistos.add(k)
            validos.append(p)
    if invalidos:
        raise ValueError(f"Formato de correo inválido: {', '.join(invalidos)}")
    if not validos and obligatorio:
        raise ValueError("Debes ingresar al menos un correo destinatario válido en «Para».")
    return validos


def construir_destinatarios_con_cc_recepcion(
    para_raw: Any,
    cc_adicional_raw: Any = "",
    correo_recepcion: Optional[str] = None,
) -> Tuple[List[str], List[str], List[str]]:
    """Construye `(para_list, cc_list, smtp_recipients)` incluyendo siempre a Recepción sin duplicados."""
    para_list = parsear_y_validar_correos(para_raw, obligatorio=True)
    cc_extra = parsear_y_validar_correos(cc_adicional_raw, obligatorio=False)
    recep = str(correo_recepcion or obtener_correo_recepcion()).strip() or CORREO_RECEPCION_DEFAULT

    para_lower = {e.lower() for e in para_list}
    cc_list: List[str] = []
    cc_lower: set[str] = set()

    if recep.lower() not in para_lower:
        cc_list.append(recep)
        cc_lower.add(recep.lower())

    for c in cc_extra:
        cl = c.lower()
        if cl in para_lower or cl in cc_lower:
            continue
        cc_list.append(c)
        cc_lower.add(cl)

    smtp_recipients: List[str] = []
    seen_smtp: set[str] = set()
    for e in [*para_list, recep, *cc_list]:
        el = e.lower()
        if el not in seen_smtp:
            seen_smtp.add(el)
            smtp_recipients.append(e)
    return para_list, cc_list, smtp_recipients


def construir_nombre_adjunto_informe(inf: Dict[str, Any]) -> str:
    """Genera nombre estándar `{numero_informe}_{folio_os}.pdf` saneado para adjunto."""
    num = str(inf.get("numero_informe") or f"INF_{inf.get('id') or ''}").strip()
    fol = str(inf.get("folio_os") or "OS").strip()
    base = f"{num}_{fol}".strip("_")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("_") or "Informe_Ajuste"
    return f"{safe}.pdf"


def construir_cuerpo_correo_multi_informes_html(
    informes: List[Dict[str, Any]],
    mensaje_personalizado: str = "",
) -> str:
    """Construye el HTML corporativo PESA para envío individual o masivo de informes aprobados."""
    msg_txt = str(mensaje_personalizado or "").strip()
    if msg_txt:
        msg_html = "<p style='margin:0 0 14px 0; color:#1D1D1F;'>" + _html.escape(msg_txt).replace("\n", "<br>") + "</p>"
    else:
        msg_html = (
            "<p style='margin:0 0 14px 0; color:#1D1D1F;'>"
            "Estimado cliente, adjuntamos los Informes de Servicio (Ajuste Metrológico NOM-010-SCFI-1994) "
            "debidamente revisados y autorizados correspondientes a los servicios indicados en la siguiente relación:</p>"
        )

    filas_html: List[str] = []
    for inf in informes:
        num = _html.escape(str(inf.get("numero_informe") or f"INF-{inf.get('id') or ''}"))
        fol = _html.escape(str(inf.get("folio_os") or "-"))
        cli = _html.escape(str(inf.get("cliente_nombre") or "-"))
        marca_mod = f"{inf.get('marca') or ''} {inf.get('modelo') or ''}".strip()
        serie = str(inf.get("numero_serie") or "").strip()
        eq_txt = f"{marca_mod} · S/N {serie}".strip(" ·") if (marca_mod or serie) else "-"
        eq_html = _html.escape(eq_txt)
        fecha_srv = _html.escape(str(inf.get("fecha_servicio") or inf.get("fecha_emision") or "-")[:10])
        filas_html.append(
            "<tr>"
            f"<td style='padding:8px 10px; border:1px solid #E5E5EA; font-weight:700; color:#C8102E;'>{num}</td>"
            f"<td style='padding:8px 10px; border:1px solid #E5E5EA; font-weight:600;'>{fol}</td>"
            f"<td style='padding:8px 10px; border:1px solid #E5E5EA;'>{cli}</td>"
            f"<td style='padding:8px 10px; border:1px solid #E5E5EA;'>{eq_html}</td>"
            f"<td style='padding:8px 10px; border:1px solid #E5E5EA; white-space:nowrap;'>{fecha_srv}</td>"
            "</tr>"
        )

    titulo = (
        f"Informe de Ajuste Metrológico { _html.escape(str(informes[0].get('numero_informe') or '')) }"
        if len(informes) == 1
        else f"Informes de Ajuste Metrológico ({len(informes)} documentos)"
    )
    return f"""
    <html>
    <body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;color:#1D1D1F;background:#F7F7F8;margin:0;padding:24px;">
      <div style="max-width:680px;margin:0 auto;background:#FFFFFF;border:1px solid #E5E5EA;border-radius:10px;overflow:hidden;">
        <div style="background:#C8102E;color:#FFFFFF;padding:18px 22px;">
          <div style="font-size:11px;letter-spacing:0.8px;text-transform:uppercase;opacity:0.92;">Pesaje Sistemas y Automatización · Básculas PESA</div>
          <div style="font-size:18px;font-weight:700;margin-top:4px;">{titulo}</div>
        </div>
        <div style="padding:22px;font-size:13.5px;line-height:1.55;">
          {msg_html}
          <table style="width:100%;border-collapse:collapse;margin:12px 0 18px 0;font-size:12.5px;">
            <thead>
              <tr style="background:#F3F4F6;color:#374151;text-align:left;">
                <th style="padding:8px 10px;border:1px solid #E5E5EA;">N° Informe</th>
                <th style="padding:8px 10px;border:1px solid #E5E5EA;">Folio OS</th>
                <th style="padding:8px 10px;border:1px solid #E5E5EA;">Cliente</th>
                <th style="padding:8px 10px;border:1px solid #E5E5EA;">Equipo / Serie</th>
                <th style="padding:8px 10px;border:1px solid #E5E5EA;">Fecha</th>
              </tr>
            </thead>
            <tbody>
              {''.join(filas_html)}
            </tbody>
          </table>
          <p style="color:#5C5C62;font-size:12px;margin:0;">
            Cada informe adjunto incluye las firmas digitales de elaboración y revisión conforme a la NOM-010-SCFI-1994.
            Cualquier duda técnica o seguimiento, quedamos a su disposición.
          </p>
        </div>
        <div style="background:#FAFAFB;border-top:1px solid #E5E5EA;padding:12px 22px;font-size:11px;color:#6B7280;">
          Pesaje Sistemas y Automatización S.A. de C.V. · Copia interna automática: {_html.escape(obtener_correo_recepcion())}
        </div>
      </div>
    </body>
    </html>
    """


def preparar_adjuntos_multi_informes(
    informes: List[Dict[str, Any]],
    *,
    max_bytes_sin_zip: int = 18 * 1024 * 1024,
) -> Tuple[List[Tuple[str, bytes, str]], bool]:
    """Genera los PDFs oficiales de 2 páginas; si exceden `max_bytes_sin_zip`, empaqueta en un `.zip`."""
    pdfs: List[Tuple[str, bytes, str]] = []
    used_names: set[str] = set()
    total_bytes = 0
    for inf in informes:
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        fname = construir_nombre_adjunto_informe(inf)
        if fname.lower() in used_names:
            stem = fname[:-4] if fname.lower().endswith(".pdf") else fname
            fname = f"{stem}_{inf.get('id') or len(pdfs) + 1}.pdf"
        used_names.add(fname.lower())
        pdfs.append((fname, pdf_bytes, "application/pdf"))
        total_bytes += len(pdf_bytes)

    if total_bytes > max_bytes_sin_zip and pdfs:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname, data, _mime in pdfs:
                zf.writestr(fname, data)
        zip_name = f"Informes_Ajuste_{ahora_mexico_naive().strftime('%Y%m%d_%H%M')}.zip"
        return ([(zip_name, buf.getvalue(), "application/zip")], True)
    return (pdfs, False)


def _resolver_config_smtp() -> Tuple[str, int, str, str]:
    host = ""
    port = 587
    user = ""
    password = ""
    try:
        from pesa_api.core.config import settings as _pesa_settings  # type: ignore
        host = str(getattr(_pesa_settings, "SMTP_HOST", "") or "")
        port = int(getattr(_pesa_settings, "SMTP_PORT", 587) or 587)
        user = str(getattr(_pesa_settings, "EMAIL_USER", "") or "")
        password = str(getattr(_pesa_settings, "EMAIL_PASS", "") or "")
    except Exception:
        pass
    host = host or os.environ.get("PESA_SMTP_HOST") or os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    try:
        port = int(os.environ.get("PESA_SMTP_PORT") or os.environ.get("SMTP_PORT") or port or 587)
    except Exception:
        port = 587
    user = user or os.environ.get("PESA_EMAIL_USER") or os.environ.get("SMTP_USER") or os.environ.get("EMAIL_USER") or ""
    password = (
        password
        or os.environ.get("PESA_EMAIL_PASS")
        or os.environ.get("SMTP_PASSWORD")
        or os.environ.get("EMAIL_PASS")
        or ""
    )
    if not user or not password:
        raise RuntimeError("Credenciales SMTP no configuradas en el servidor (EMAIL_USER / EMAIL_PASS).")
    return host, port, user, password


def enviar_correo_multi_informes_smtp_sync(
    *,
    para: List[str],
    cc: List[str],
    smtp_recipients: List[str],
    asunto: str,
    html_body: str,
    adjuntos: List[Tuple[str, bytes, str]],
) -> None:
    """Envía el correo multipart con 1 o más adjuntos PDF/ZIP por SMTP TLS/SSL."""
    host, port, user, password = _resolver_config_smtp()

    msg = MIMEMultipart("mixed")
    msg["From"] = f"Básculas PESA Servicio Técnico <{user}>"
    msg["To"] = ", ".join(para)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = str(asunto or "Informes de Servicio - Básculas PESA").strip()

    alt = MIMEMultipart("alternative")
    plain_text = (
        "Adjuntamos los Informes de Ajuste Metrológico solicitados.\n"
        f"Copia automática: {', '.join(cc) if cc else obtener_correo_recepcion()}"
    )
    alt.attach(MIMEText(plain_text, "plain", "utf-8"))
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt)

    for fname, data, mime_type in adjuntos:
        subtype = "zip" if mime_type == "application/zip" or fname.lower().endswith(".zip") else "pdf"
        part = MIMEApplication(data, _subtype=subtype, Name=fname)
        part.add_header("Content-Disposition", "attachment", filename=fname)
        msg.attach(part)

    ctx = ssl.create_default_context()
    if int(port) == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30, context=ctx) as srv:
            srv.ehlo()
            srv.login(user, password)
            srv.sendmail(user, smtp_recipients, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as srv:
            srv.ehlo()
            srv.starttls(context=ctx)
            srv.ehlo()
            srv.login(user, password)
            srv.sendmail(user, smtp_recipients, msg.as_string())


# ══════════════════════════════════════════════════════════════════════════════
# Repositorio Desktop (PostgreSQL + SQLite fallback)
# ══════════════════════════════════════════════════════════════════════════════
class InformeAjusteDesktopRepo:
    """Capa de acceso a datos para Informes de Ajuste y Patrones en Desktop PyQt6."""

    def __init__(self, db_conn=None) -> None:
        self._db = db_conn
        self._explicit_db = db_conn is not None
        self._schema_ready = False

    def _use_api(self) -> bool:
        if getattr(self, "_explicit_db", False):
            return False
        from services.api_client import api_client
        return api_client.should_use_api()

    @staticmethod
    def _raise_api_error(resp, default_msg: str) -> None:
        code = int(getattr(resp, "status_code", 0) or 0)
        detail = ""
        err_code = ""
        try:
            j = resp.json() or {}
            detail = str(j.get("detail") or "")
            err_code = str(j.get("error_code") or "").strip().upper()
        except Exception:
            detail = str(getattr(resp, "text", "") or "")[:240]
        msg = detail or f"{default_msg} (HTTP {code})"
        if code == 400 and (err_code == "SIN_FIRMA_REVISOR" or "no tiene firma" in msg.lower()):
            raise SinFirmaRevisorError(msg)
        if code == 400:
            raise ValueError(msg)
        if code == 403:
            raise PermissionError(msg)
        raise RuntimeError(msg)

    def _get_pg_conn(self):
        if self._db is None:
            from database.connection import db_pool
            self._db = db_pool
        try:
            conn = self._db.get_connection()
            if not self._schema_ready:
                conn.autocommit = True
                asegurar_tablas_y_seed_pg_sync(conn)
                conn.autocommit = False
                self._schema_ready = True
            return conn
        except Exception:
            return None

    def _put_pg_conn(self, conn) -> None:
        if conn is not None and self._db is not None:
            try:
                self._db.release_connection(conn)
            except Exception:
                pass

    # ── Patrones de pesas ────────────────────────────────────────────────────
    def listar_patrones(self, solo_activos: bool = False) -> List[Dict[str, Any]]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get("/api/patrones", params={"solo_activos": bool(solo_activos)}, timeout=(10.0, 30.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error listando patrones")
            return list(resp.json() or [])
        conn = self._get_pg_conn()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    where = "WHERE COALESCE(activo, TRUE) = TRUE" if solo_activos else ""
                    cur.execute(
                        f"SELECT id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, COALESCE(activo, TRUE), vigencia "
                        f"FROM patrones_pesas {where} ORDER BY id ASC"
                    )
                    cols = ["id", "numero_certificado", "identificador", "descripcion", "clase_exactitud", "piezas", "material", "activo", "vigencia"]
                    return [dict(zip(cols, r)) for r in cur.fetchall()]
            finally:
                self._put_pg_conn(conn)
        return [dict(p, id=i + 1, activo=True, vigencia=None) for i, p in enumerate(SEED_PATRONES_OFICIALES)]

    def guardar_patron(self, datos: Dict[str, Any], patron_id: Optional[int] = None) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            body = {
                "numero_certificado": str(datos.get("numero_certificado") or ""),
                "identificador": str(datos.get("identificador") or ""),
                "descripcion": str(datos.get("descripcion") or ""),
                "clase_exactitud": str(datos.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)"),
                "piezas": str(datos.get("piezas") or ""),
                "material": str(datos.get("material") or ""),
                "activo": bool(datos.get("activo", True)),
                "vigencia": datos.get("vigencia"),
            }
            if patron_id:
                resp = api_client.put(f"/api/patrones/{int(patron_id)}", json_body=body, timeout=(10.0, 30.0))
            else:
                resp = api_client.post("/api/patrones", json_body=body, timeout=(10.0, 30.0))
            if getattr(resp, "status_code", 0) not in (200, 201):
                self._raise_api_error(resp, "Error guardando patrón")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Se requiere conexión a PostgreSQL para editar el catálogo de patrones.")
        try:
            with conn.cursor() as cur:
                if patron_id:
                    cur.execute(
                        """
                        UPDATE patrones_pesas
                        SET numero_certificado = %s, identificador = %s, descripcion = %s,
                            clase_exactitud = %s, piezas = %s, material = %s,
                            activo = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo
                        """,
                        (
                            datos["numero_certificado"],
                            datos["identificador"],
                            datos["descripcion"],
                            datos.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)",
                            datos.get("piezas") or "",
                            datos.get("material") or "",
                            bool(datos.get("activo", True)),
                            int(patron_id),
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo
                        """,
                        (
                            datos["numero_certificado"],
                            datos["identificador"],
                            datos["descripcion"],
                            datos.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)",
                            datos.get("piezas") or "",
                            datos.get("material") or "",
                            bool(datos.get("activo", True)),
                        ),
                    )
                row = cur.fetchone()
                conn.commit()
                cols = ["id", "numero_certificado", "identificador", "descripcion", "clase_exactitud", "piezas", "material", "activo"]
                return dict(zip(cols, row)) if row else {}
        finally:
            self._put_pg_conn(conn)

    # ── OS -> Borrador e Informes ────────────────────────────────────────────
    def listar_os_ajuste_elegibles(self, incluir_entrenamiento: bool = False, limit: int = 80) -> List[Dict[str, Any]]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get(
                "/api/informes-ajuste/bandeja",
                params={
                    "estado": "SIN_INFORME",
                    "incluir_entrenamiento": bool(incluir_entrenamiento),
                    "limit": int(limit),
                },
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error listando OS elegibles")
            data = resp.json() or {}
            out: List[Dict[str, Any]] = []
            for it in (data.get("items") or []):
                out.append({
                    "id": it.get("os_id") or it.get("id"),
                    "folio_os": it.get("folio_os") or "",
                    "fecha": it.get("fecha_servicio") or "",
                    "cliente_nombre": it.get("cliente_nombre") or "",
                    "tecnico_nombre": it.get("tecnico_nombre") or "",
                    "tipo_servicio": it.get("tipo_servicio") or "Ajuste",
                    "marca": it.get("marca") or "",
                    "modelo": it.get("modelo") or "",
                    "serie": it.get("numero_serie") or "",
                    "capacidad_maxima": it.get("capacidad_maxima") or "",
                    "division_minima": it.get("division_e") or "",
                    "unidad_medida": it.get("unidad_medida") or "kg",
                })
            return out
        conn = self._get_pg_conn()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                filtro_ent = "" if incluir_entrenamiento else "AND COALESCE(os.es_entrenamiento, FALSE) = FALSE AND os.folio_os NOT LIKE 'ENT-%%'"
                cur.execute(
                    f"""
                    SELECT os.id, os.folio_os, os.fecha, COALESCE(c.razon_social, os.cliente, ''),
                           COALESCE(t.nombre_completo, os.tecnico, ''), COALESCE(ts.nombre, os.tipo_servicio, 'Ajuste'),
                           COALESCE(os.marca, ''), COALESCE(os.modelo, ''),
                           COALESCE(os.ns, os.indicador_sn, os.indicador_serie, ''),
                           COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), ''),
                           COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), ''),
                           COALESCE(os.unidad_medida, 'kg')
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                    LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
                    LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
                    WHERE os.folio_os IS NOT NULL
                      AND LOWER(COALESCE(os.estado, '')) <> 'cancelada'
                      {filtro_ent}
                      AND (
                          UPPER(TRIM(os.folio_os)) LIKE 'OS-%%'
                          OR UPPER(TRIM(os.folio_os)) LIKE 'ENT-OS-%%'
                      )
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCC-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOB-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOI-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCS-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCC-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOB-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOI-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCS-%%'
                      AND LOWER(COALESCE(ts.nombre, os.tipo_servicio, '')) LIKE '%%ajuste%%'
                    ORDER BY os.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                cols = [
                    "id", "folio_os", "fecha", "cliente_nombre", "tecnico_nombre", "tipo_servicio",
                    "marca", "modelo", "serie", "capacidad_maxima", "division_minima", "unidad_medida",
                ]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            self._put_pg_conn(conn)

    def preparar_desde_os(self, folio_os: str) -> Dict[str, Any]:
        if self._use_api():
            from urllib.parse import quote
            from services.api_client import api_client
            resp = api_client.get(
                f"/api/informes-ajuste/desde-os/{quote(str(folio_os or '').strip(), safe='')}",
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) == 404:
                raise ValueError(f"OS {folio_os} no encontrada.")
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, f"Error precargando OS {folio_os}")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT os.id, os.folio_os, os.fecha, os.id_cliente, os.id_tecnico,
                           COALESCE(c.razon_social, os.cliente, ''),
                           COALESCE(cs.nombre_sucursal, c.direccion, ''),
                           COALESCE(cs.direccion, c.direccion, ''),
                           COALESCE(t.nombre_completo, os.tecnico, ''),
                           COALESCE(os.firma_tecnico_b64, os.firma_tecnico_descargada, t.firma_base64, t.firma_digital, ''),
                           os.marca, os.modelo, COALESCE(os.ns, os.indicador_sn, os.indicador_serie, ''),
                           os.id_equipo, os.ubicacion, COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre, ''),
                           COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), ''),
                           COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), ''),
                           COALESCE(os.unidad_medida, 'kg'),
                           COALESCE(os.observaciones_tecnico, os.observaciones, ''),
                           os.correo_destino, os.correo_cliente,
                           COALESCE(os.usa_sustitucion, FALSE),
                           COALESCE(os.aplica_cargas_sustitucion, FALSE),
                           COALESCE(os.aplica_enlaces_sustitucion, FALSE),
                           COALESCE(os.es_entrenamiento, FALSE),
                           os.aplica_excentricidad,
                           COALESCE(os.motivo_no_excentricidad, ''),
                           COALESCE(os.geometria_puntos, ''),
                           os.valor_repetibilidad,
                           os.valor_excentricidad,
                           os.datos_tecnicos_json,
                           COALESCE(os.es_multi_intervalo, FALSE),
                           COALESCE(os.intervalos_json, '')
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                    LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
                    LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
                    LEFT JOIN cat_tipo_instrumento ti ON ti.id = os.id_tipo_instrumento
                    WHERE UPPER(os.folio_os) = UPPER(%s)
                    LIMIT 1
                    """,
                    (folio_os.strip(),),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"No se encontró la OS {folio_os}.")
                cols = [
                    "id", "folio_os", "fecha", "id_cliente", "id_tecnico",
                    "cliente_nombre", "sucursal_nombre", "cliente_direccion",
                    "tecnico_nombre", "firma_tecnico_b64",
                    "marca", "modelo", "serie", "id_equipo", "ubicacion", "tipo_instrumento",
                    "capacidad_maxima", "division_minima", "unidad_medida",
                    "observaciones", "correo_destino", "correo_cliente",
                    "usa_sustitucion", "aplica_cargas_sustitucion", "aplica_enlaces_sustitucion",
                    "es_entrenamiento", "aplica_excentricidad", "motivo_no_excentricidad",
                    "geometria_puntos", "valor_repetibilidad", "valor_excentricidad",
                    "datos_tecnicos_json", "es_multi_intervalo", "intervalos_json",
                ]
                os_dict = dict(zip(cols, row))
                det_rows: List[Dict[str, Any]] = []
                try:
                    cur.execute(
                        """
                        SELECT punto_id, valor_nominal, lectura_inicial, lectura_final
                        FROM det_exactitud
                        WHERE id_os = %s
                        ORDER BY punto_id ASC
                        """,
                        (os_dict["id"],),
                    )
                    det_rows = [
                        {
                            "punto_id": r[0], "valor_nominal": r[1], "lectura_inicial": r[2],
                            "lectura_final": r[3],
                        }
                        for r in cur.fetchall()
                    ]
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                det_rep: List[Dict[str, Any]] = []
                try:
                    cur.execute(
                        "SELECT posicion_id, lectura_inicial, lectura_final "
                        "FROM det_repetibilidad WHERE id_os = %s ORDER BY posicion_id ASC",
                        (os_dict["id"],),
                    )
                    val_rep_def = _to_float_opt(os_dict.get("valor_repetibilidad"))
                    det_rep = [
                        {
                            "punto": r[0],
                            "carga_conocida": val_rep_def,
                            "lectura_inicial": r[1],
                            "lectura_final": r[2],
                        }
                        for r in cur.fetchall()
                    ]
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                det_exc: List[Dict[str, Any]] = []
                try:
                    cur.execute(
                        "SELECT posicion_id, lectura_inicial, lectura_final "
                        "FROM det_excentricidad WHERE id_os = %s ORDER BY posicion_id ASC",
                        (os_dict["id"],),
                    )
                    val_exc_def = _to_float_opt(os_dict.get("valor_excentricidad"))
                    es_cam_os = any(
                        k in f"{os_dict.get('geometria_puntos') or ''} {os_dict.get('tipo_instrumento') or ''}".lower()
                        for k in ("camion", "ferro", "puente", "secci")
                    )
                    det_exc = [
                        {
                            "posicion": (f"Sección {r[0]}" if es_cam_os else ("Centro" if r[0] == 1 else f"Esquina {r[0]}")),
                            "carga_conocida": val_exc_def,
                            "lectura_inicial": r[1],
                            "lectura_final": r[2],
                        }
                        for r in cur.fetchall()
                    ]
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass

                pdf_bytes: Optional[bytes] = None
                if not det_rows or not det_rep or not det_exc or not os_dict.get("capacidad_maxima") or not os_dict.get("division_minima"):
                    try:
                        cur.execute(
                            "SELECT COALESCE(pdf_base64, pdf_b64, '') FROM ordenes_servicio WHERE id = %s",
                            (os_dict["id"],),
                        )
                        pr = cur.fetchone()
                        raw_b64 = str(pr[0] or "").strip() if pr else ""
                        if raw_b64:
                            pdf_bytes = base64.b64decode(raw_b64.split(",", 1)[-1].strip())
                    except Exception:
                        pdf_bytes = None

                eq_fb: Optional[Dict[str, Any]] = None
                if (not os_dict.get("capacidad_maxima") or not os_dict.get("division_minima")) and os_dict.get("id_cliente"):
                    try:
                        cur.execute(
                            """
                            SELECT id, marca, modelo, numero_serie, id_equipo, ubicacion, capacidad_max, division_min,
                                   COALESCE(es_multi_intervalo, FALSE), COALESCE(intervalos_json, '')
                            FROM equipos_cliente
                            WHERE id_cliente = %s
                              AND (
                                  (COALESCE(%s, '') <> '' AND LOWER(numero_serie) = LOWER(%s))
                                  OR (COALESCE(%s, '') <> '' AND LOWER(id_equipo) = LOWER(%s))
                              )
                            ORDER BY id DESC
                            LIMIT 1
                            """,
                            (
                                os_dict["id_cliente"],
                                os_dict.get("serie") or "", os_dict.get("serie") or "",
                                os_dict.get("id_equipo") or "", os_dict.get("id_equipo") or "",
                            ),
                        )
                        er = cur.fetchone()
                        if er:
                            eq_fb = {
                                "id": er[0], "marca": er[1], "modelo": er[2], "numero_serie": er[3],
                                "id_equipo": er[4], "ubicacion": er[5], "capacidad_max": er[6], "division_min": er[7],
                                "es_multi_intervalo": bool(er[8]), "intervalos_json": er[9] or "",
                            }
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass

                return construir_borrador_desde_os(
                    os_dict,
                    det_exactitud=det_rows,
                    det_repetibilidad=det_rep,
                    det_excentricidad=det_exc,
                    pdf_bytes=pdf_bytes,
                    equipo_fallback=eq_fb,
                )
        finally:
            self._put_pg_conn(conn)

    def listar_informes(self, filtro_texto: str = "", solo_entrenamiento: Optional[bool] = None, limit: int = 120) -> List[Dict[str, Any]]:
        if self._use_api():
            from services.api_client import api_client
            params: Dict[str, Any] = {"filtro": filtro_texto or "", "limit": int(limit)}
            if solo_entrenamiento is not None:
                params["es_entrenamiento"] = bool(solo_entrenamiento)
            resp = api_client.get("/api/informes-ajuste", params=params, timeout=(10.0, 35.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error listando informes de ajuste")
            return list(resp.json() or [])
        conn = self._get_pg_conn()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                clauses = ["1=1"]
                params: List[Any] = []
                if filtro_texto.strip():
                    like = f"%{filtro_texto.strip()}%"
                    clauses.append("(numero_informe ILIKE %s OR folio_os ILIKE %s OR cliente_nombre ILIKE %s OR COALESCE(numero_serie,'') ILIKE %s)")
                    params.extend([like, like, like, like])
                if solo_entrenamiento is True:
                    clauses.append("(COALESCE(es_entrenamiento, FALSE) = TRUE OR COALESCE(numero_informe, '') LIKE 'ENT-%%')")
                elif solo_entrenamiento is False:
                    clauses.append("(COALESCE(es_entrenamiento, FALSE) = FALSE AND COALESCE(numero_informe, '') NOT LIKE 'ENT-%%')")
                params.append(limit)
                cur.execute(
                    f"""
                    SELECT id, numero_informe, COALESCE(folio_bloqueado, FALSE) AS folio_bloqueado,
                           os_id, folio_os, cliente_nombre, cliente_direccion,
                           fecha_servicio, fecha_emision, fecha_proximo_servicio, marca, modelo, numero_serie, id_instrumento,
                           ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
                           clase_exactitud, tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
                           mediciones_json, repetibilidad_json, excentricidad_json,
                           COALESCE(aplica_excentricidad, TRUE) AS aplica_excentricidad,
                           COALESCE(motivo_no_excentricidad, '') AS motivo_no_excentricidad,
                           COALESCE(excentricidad_icono, '') AS excentricidad_icono,
                           COALESCE(excentricidad_otro_especificacion, '') AS excentricidad_otro_especificacion,
                           COALESCE(forma_excentricidad, '') AS forma_excentricidad,
                           COALESCE(aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
                           COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
                           COALESCE(intervalos_json, '') AS intervalos_json,
                           observaciones, dictamen, max_error_inicial, max_error_final,
                           tecnico_id, tecnico_nombre, firma_tecnico_b64,
                           reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_firma_b64, reviso_fecha,
                           estado, COALESCE(nota_correccion, '') AS nota_correccion, es_entrenamiento,
                           correo_destino, correo_cc, correo_enviado, fecha_envio_correo,
                           enviado_correo_at, enviado_a_correo, enviado_por, ultimo_lote_envio_id, updated_at
                    FROM informes_servicio
                    WHERE {' AND '.join(clauses)}
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                cols = [d[0] for d in cur.description]
                return [_hidrata_row_informe(dict(zip(cols, r))) for r in cur.fetchall()]
        finally:
            self._put_pg_conn(conn)

    def listar_bandeja(
        self,
        *,
        rol: str = "admin",
        user_tecnico_id: Optional[int] = None,
        user_nombre: str = "",
        filtro_texto: str = "",
        tecnico_filtro: str = "",
        estado_filtro: str = "",
        incluir_entrenamiento: bool = False,
        limit: int = 300,
    ) -> Dict[str, Any]:
        """Obtiene informes reales + OS de Ajuste cerradas/con PDF sin informe (SIN_INFORME)."""
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get(
                "/api/informes-ajuste/bandeja",
                params={
                    "filtro": filtro_texto or "",
                    "estado": estado_filtro or "",
                    "tecnico": tecnico_filtro or "",
                    "incluir_entrenamiento": bool(incluir_entrenamiento),
                    "limit": int(limit),
                },
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error cargando bandeja de informes")
            return resp.json() or {"items": [], "conteos": {"sin_informe": 0, "borrador": 0, "pendiente_revision": 0, "aprobado": 0, "todos": 0}, "tecnicos_disponibles": []}
        conn = self._get_pg_conn()
        if conn is None:
            return {"items": [], "conteos": {"sin_informe": 0, "borrador": 0, "pendiente_revision": 0, "aprobado": 0, "todos": 0}, "tecnicos_disponibles": []}
        try:
            solo_ent_arg = None if incluir_entrenamiento else False
            informes = self.listar_informes(solo_entrenamiento=solo_ent_arg, limit=max(limit, 300))
            with conn.cursor() as cur:
                filtro_ent = (
                    ""
                    if incluir_entrenamiento
                    else "AND COALESCE(os.es_entrenamiento, FALSE) = FALSE AND os.folio_os NOT LIKE 'ENT-%%'"
                )
                cur.execute(
                    f"""
                    SELECT os.id AS os_id, os.folio_os, COALESCE(os.fecha_servicio, os.fecha) AS fecha_servicio,
                           os.id_cliente AS cliente_id,
                           COALESCE(c.razon_social, os.cliente, '') AS cliente_nombre,
                           os.id_tecnico AS tecnico_id,
                           COALESCE(t.nombre_completo, os.tecnico, '') AS tecnico_nombre,
                           COALESCE(ts.nombre, os.tipo_servicio, 'Ajuste') AS tipo_servicio,
                           COALESCE(os.marca, '') AS marca,
                           COALESCE(os.modelo, '') AS modelo,
                           COALESCE(os.ns, os.indicador_sn, os.indicador_serie, '') AS numero_serie,
                           COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                    LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
                    LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
                    LEFT JOIN informes_servicio inf ON UPPER(TRIM(inf.folio_os)) = UPPER(TRIM(os.folio_os))
                    WHERE inf.id IS NULL
                      AND os.folio_os IS NOT NULL
                      AND LOWER(COALESCE(os.estado, '')) NOT IN ('cancelada', 'cancelado', 'anulada')
                      {filtro_ent}
                      AND (
                          UPPER(TRIM(os.folio_os)) LIKE 'OS-%%'
                          OR UPPER(TRIM(os.folio_os)) LIKE 'ENT-OS-%%'
                      )
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCC-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOB-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOI-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCS-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCC-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOB-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOI-%%'
                      AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCS-%%'
                      AND LOWER(COALESCE(ts.nombre, os.tipo_servicio, '')) LIKE '%%ajuste%%'
                      AND (
                          UPPER(COALESCE(os.estado, '')) IN ('FIRMADA', 'CERRADA', 'CERRADO', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'FINALIZADA', 'ESCANEADA')
                          OR COALESCE(os.pdf_generado, FALSE) = TRUE
                          OR COALESCE(os.has_pdf, FALSE) = TRUE
                      )
                    ORDER BY os.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                cols_os = [d[0] for d in cur.description]
                os_pendientes = [dict(zip(cols_os, r)) for r in cur.fetchall()]
                lotes_cnt = 0
                try:
                    cur.execute("SELECT COUNT(*) FROM informes_envios_lotes WHERE lote_origen_id IS NULL")
                    row_lc = cur.fetchone()
                    lotes_cnt = int((row_lc[0] if row_lc else 0) or 0)
                except Exception:
                    lotes_cnt = 0
            return filtrar_y_unificar_bandeja(
                informes,
                os_pendientes,
                rol=rol,
                user_tecnico_id=user_tecnico_id,
                user_nombre=user_nombre,
                filtro_texto=filtro_texto,
                tecnico_filtro=tecnico_filtro,
                estado_filtro=estado_filtro,
                incluir_entrenamiento=incluir_entrenamiento,
                lotes_enviados_count=lotes_cnt,
            )
        finally:
            self._put_pg_conn(conn)

    def obtener_informe(self, informe_id: int) -> Optional[Dict[str, Any]]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get(f"/api/informes-ajuste/{int(informe_id)}", timeout=(10.0, 30.0))
            if getattr(resp, "status_code", 0) == 404:
                return None
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error obteniendo informe")
            return resp.json() or None
        conn = self._get_pg_conn()
        if conn is None:
            return None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, numero_informe, COALESCE(folio_bloqueado, FALSE) AS folio_bloqueado,
                           os_id, folio_os, cliente_nombre, cliente_direccion,
                           fecha_servicio, fecha_emision, fecha_proximo_servicio, marca, modelo, numero_serie, id_instrumento,
                           ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
                           clase_exactitud, tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
                           mediciones_json, repetibilidad_json, excentricidad_json,
                           COALESCE(aplica_excentricidad, TRUE) AS aplica_excentricidad,
                           COALESCE(motivo_no_excentricidad, '') AS motivo_no_excentricidad,
                           COALESCE(excentricidad_icono, '') AS excentricidad_icono,
                           COALESCE(excentricidad_otro_especificacion, '') AS excentricidad_otro_especificacion,
                           COALESCE(forma_excentricidad, '') AS forma_excentricidad,
                           COALESCE(aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
                           COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
                           COALESCE(intervalos_json, '') AS intervalos_json,
                           observaciones, dictamen, max_error_inicial, max_error_final,
                           tecnico_id, tecnico_nombre, firma_tecnico_b64,
                           reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_firma_b64, reviso_fecha,
                           estado, COALESCE(nota_correccion, '') AS nota_correccion, es_entrenamiento,
                           correo_destino, correo_cc, correo_enviado, fecha_envio_correo,
                           enviado_correo_at, enviado_a_correo, enviado_por, ultimo_lote_envio_id, updated_at
                    FROM informes_servicio
                    WHERE id = %s
                    """,
                    (int(informe_id),),
                )
                row = cur.fetchone()
                if not row:
                    return None
                cols = [d[0] for d in cur.description]
                out = _hidrata_row_informe(dict(zip(cols, row)))
                out["tecnico_puesto"] = resolver_puesto_firmante_sync(
                    conn,
                    usuario_id=out.get("tecnico_id"),
                    nombre=out.get("tecnico_nombre") or "",
                    puesto_guardado=out.get("tecnico_puesto") or "",
                    es_revisor=False,
                )
                if normalizar_estado_informe(out.get("estado")) == ESTADO_APROBADO or str(out.get("reviso_nombre") or "").strip():
                    out["reviso_puesto"] = resolver_puesto_firmante_sync(
                        conn,
                        usuario_id=out.get("reviso_usuario_id"),
                        nombre=out.get("reviso_nombre") or "",
                        puesto_guardado=out.get("reviso_puesto") or "",
                        es_revisor=True,
                    )
                return out
        finally:
            self._put_pg_conn(conn)

    def obtener_consecutivo_config(self, es_entrenamiento: bool = False) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get(
                "/api/informes-ajuste/consecutivo",
                params={"es_entrenamiento": bool(es_entrenamiento)},
                timeout=(10.0, 30.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error consultando consecutivo")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            pref = DEFAULT_PREFIJO_ENT if es_entrenamiento else DEFAULT_PREFIJO_PROD
            num = DEFAULT_SIGUIENTE_ENT if es_entrenamiento else DEFAULT_SIGUIENTE_PROD
            return {
                "clave": CLAVE_CONSECUTIVO_ENT if es_entrenamiento else CLAVE_CONSECUTIVO_PROD,
                "prefijo": pref,
                "siguiente_numero": num,
                "siguiente_folio": formatear_folio_consecutivo(pref, num, es_entrenamiento=es_entrenamiento),
                "ultimo_folio_emitido": "",
                "actualizado_por": "",
                "actualizado_at": None,
                "es_entrenamiento": bool(es_entrenamiento),
            }
        try:
            return obtener_consecutivo_config_sync(conn, es_entrenamiento=es_entrenamiento)
        finally:
            self._put_pg_conn(conn)

    def actualizar_consecutivo_config(
        self,
        *,
        prefijo: str,
        siguiente_numero: int,
        actualizado_por: str,
        rol_usuario: str,
        es_entrenamiento: bool = False,
    ) -> Dict[str, Any]:
        if not es_admin_informes(rol_usuario):
            raise PermissionError("Acceso denegado: solo el rol ADMIN puede modificar el consecutivo.")
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.put(
                "/api/admin/informes-ajuste/consecutivo",
                json_body={
                    "prefijo": str(prefijo or "P"),
                    "siguiente_numero": int(siguiente_numero),
                    "es_entrenamiento": bool(es_entrenamiento),
                },
                timeout=(10.0, 30.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error actualizando consecutivo")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Se requiere conexión a PostgreSQL para actualizar el consecutivo.")
        try:
            return actualizar_consecutivo_config_sync(
                conn,
                prefijo=prefijo,
                siguiente_numero=siguiente_numero,
                actualizado_por=actualizado_por,
                es_entrenamiento=es_entrenamiento,
            )
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._put_pg_conn(conn)

    def guardar_informe(
        self,
        payload: Dict[str, Any],
        informe_id: Optional[int] = None,
        usuario_actual: Optional[str] = None,
        enviar_a_revision: bool = False,
    ) -> Dict[str, Any]:
        norm = _recalcular_y_normalizar_payload(payload)
        if self._use_api():
            from services.api_client import api_client
            body = dict(norm)
            for dt_k in ("fecha_servicio", "fecha_emision", "fecha_proximo_servicio"):
                if dt_k in body and body[dt_k] is not None:
                    body[dt_k] = parsear_fecha_iso(body[dt_k])
            body["enviar_a_revision"] = bool(enviar_a_revision)
            if not enviar_a_revision and payload.get("estado"):
                body["estado"] = payload.get("estado")
            # Evitar campos no JSON o reservados del esquema
            body.pop("pdf_base64", None)
            if informe_id:
                resp = api_client.put(f"/api/informes-ajuste/{int(informe_id)}", json_body=body, timeout=(10.0, 40.0))
            else:
                resp = api_client.post("/api/informes-ajuste", json_body=body, timeout=(10.0, 40.0))
            if getattr(resp, "status_code", 0) not in (200, 201):
                self._raise_api_error(resp, "Error guardando informe de ajuste")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Se requiere conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                es_ent = bool(norm.get("es_entrenamiento")) or str(norm.get("folio_os") or "").upper().startswith("ENT-")
                prox_date = parsear_fecha_iso(norm.get("fecha_proximo_servicio"))
                f_serv_iso = parsear_fecha_iso(norm.get("fecha_servicio")) or date.today().isoformat()
                f_emis_iso = parsear_fecha_iso(norm.get("fecha_emision")) or date.today().isoformat()
                if not informe_id:
                    estado_inicial = ESTADO_PENDIENTE_REVISION if enviar_a_revision else normalizar_estado_informe(payload.get("estado") or ESTADO_BORRADOR)
                    validar_patrones_para_estado(norm, estado_inicial)
                    if estado_inicial == ESTADO_PENDIENTE_REVISION:
                        num = reservar_consecutivo_informe(conn, es_entrenamiento=es_ent)
                        folio_bloq = True
                    else:
                        num = None
                        folio_bloq = False
                    norm["numero_informe"] = num
                    norm["folio_bloqueado"] = folio_bloq
                    norm["estado"] = estado_inicial
                    pdf_bytes = generar_pdf_informe_ajuste(norm)
                    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                    cur.execute(
                        """
                        INSERT INTO informes_servicio (
                            numero_informe, folio_bloqueado, os_id, folio_os, equipo_id, cliente_id, cliente_nombre, cliente_direccion,
                            fecha_servicio, fecha_emision, fecha_proximo_servicio,
                            marca, modelo, numero_serie, id_instrumento, ubicacion,
                            tipo_instrumento, capacidad_maxima, division_e, unidad_medida, clase_exactitud,
                            tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
                            mediciones_json, repetibilidad_json, excentricidad_json, aplica_excentricidad,
                            observaciones, dictamen, max_error_inicial, max_error_final,
                            tecnico_id, tecnico_nombre, firma_tecnico_b64,
                            estado, nota_correccion, es_entrenamiento, correo_destino, correo_cc, pdf_base64, created_by,
                            motivo_no_excentricidad, excentricidad_icono, excentricidad_otro_especificacion,
                            forma_excentricidad, aplica_cargas_sustitucion,
                            es_multi_intervalo, intervalos_json
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s
                        )
                        RETURNING id
                        """,
                        (
                            num, folio_bloq, norm.get("os_id"), norm.get("folio_os") or "", norm.get("equipo_id"), norm.get("cliente_id"),
                            norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "",
                            f_serv_iso,
                            f_emis_iso,
                            prox_date,
                            norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
                            norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
                            norm["capacidad_maxima"], norm["division_e"], norm["unidad_medida"], norm["clase_exactitud"],
                            _json_dumps_safe(norm["tramos_emt"]), _json_dumps_safe(norm["patrones_utilizados"]),
                            norm.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE,
                            norm.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE,
                            norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD,
                            _json_dumps_safe(norm["mediciones"]),
                            _json_dumps_safe(norm.get("repetibilidad") or []),
                            _json_dumps_safe(norm.get("excentricidad") or []),
                            bool(norm.get("aplica_excentricidad", True)),
                            norm.get("observaciones") or "", norm.get("dictamen") or "",
                            norm["max_error_inicial"], norm["max_error_final"],
                            norm.get("tecnico_id"), norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "",
                            estado_inicial, "", es_ent,
                            norm.get("correo_destino") or "", norm.get("correo_cc") or ("" if es_ent else RECEPCION_EMAIL),
                            pdf_b64, usuario_actual or "",
                            norm.get("motivo_no_excentricidad") or "",
                            norm.get("excentricidad_icono") or "",
                            norm.get("excentricidad_otro_especificacion") or "",
                            norm.get("forma_excentricidad") or "rectangular",
                            bool(norm.get("aplica_cargas_sustitucion", False)),
                            bool(norm.get("es_multi_intervalo", False)),
                            norm.get("intervalos_json") or "[]",
                        ),
                    )
                    new_id = cur.fetchone()[0]
                    conn.commit()
                    return self.obtener_informe(new_id) or norm

                actual = self.obtener_informe(informe_id) or {}
                if normalizar_estado_informe(actual.get("estado")) == ESTADO_APROBADO:
                    raise ValueError("El informe ya está APROBADO. Un Administrador debe reabrirlo a corrección antes de editarlo.")
                estado_dest = ESTADO_PENDIENTE_REVISION if enviar_a_revision else normalizar_estado_informe(actual.get("estado"))
                merged = dict(actual, **norm)
                merged["estado"] = estado_dest
                num_existente = str(actual.get("numero_informe") or "").strip() or None
                folio_bloq = bool(actual.get("folio_bloqueado")) or bool(num_existente)
                if estado_dest == ESTADO_PENDIENTE_REVISION and not num_existente:
                    num_existente = reservar_consecutivo_informe(conn, es_entrenamiento=es_ent)
                    folio_bloq = True
                merged["numero_informe"] = num_existente
                merged["folio_bloqueado"] = folio_bloq
                validar_patrones_para_estado(merged, estado_dest)
                pdf_bytes = generar_pdf_informe_ajuste(merged)
                pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                cur.execute(
                    """
                    UPDATE informes_servicio
                    SET cliente_nombre = %s, cliente_direccion = %s, fecha_servicio = %s, fecha_proximo_servicio = %s,
                        marca = %s, modelo = %s, numero_serie = %s, id_instrumento = %s, ubicacion = %s,
                        tipo_instrumento = %s, capacidad_maxima = %s, division_e = %s, unidad_medida = %s,
                        clase_exactitud = %s, tramos_emt_json = %s, patrones_json = %s,
                        metodo_ajuste = %s, norma_aplicable = %s, trazabilidad_nota = %s,
                        mediciones_json = %s, repetibilidad_json = %s, excentricidad_json = %s, aplica_excentricidad = %s,
                        motivo_no_excentricidad = %s, excentricidad_icono = %s, excentricidad_otro_especificacion = %s,
                        forma_excentricidad = %s, aplica_cargas_sustitucion = %s,
                        es_multi_intervalo = %s, intervalos_json = %s,
                        observaciones = %s, dictamen = %s,
                        max_error_inicial = %s, max_error_final = %s,
                        tecnico_nombre = %s, firma_tecnico_b64 = %s, correo_destino = %s,
                        estado = %s, numero_informe = %s, folio_bloqueado = %s, pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (
                        merged.get("cliente_nombre") or "", merged.get("cliente_direccion") or "",
                        f_serv_iso,
                        prox_date,
                        merged.get("marca") or "", merged.get("modelo") or "", merged.get("numero_serie") or "",
                        merged.get("id_instrumento") or "", merged.get("ubicacion") or "", merged.get("tipo_instrumento") or "",
                        merged["capacidad_maxima"], merged["division_e"], merged["unidad_medida"],
                        merged["clase_exactitud"], _json_dumps_safe(merged["tramos_emt"]),
                        _json_dumps_safe(merged["patrones_utilizados"]),
                        merged.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE,
                        merged.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE,
                        merged.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD,
                        _json_dumps_safe(merged["mediciones"]),
                        _json_dumps_safe(merged.get("repetibilidad") or []),
                        _json_dumps_safe(merged.get("excentricidad") or []),
                        bool(merged.get("aplica_excentricidad", True)),
                        merged.get("motivo_no_excentricidad") or "",
                        merged.get("excentricidad_icono") or "",
                        merged.get("excentricidad_otro_especificacion") or "",
                        merged.get("forma_excentricidad") or "rectangular",
                        bool(merged.get("aplica_cargas_sustitucion", False)),
                        bool(merged.get("es_multi_intervalo", False)),
                        merged.get("intervalos_json") or "[]",
                        merged.get("observaciones") or "",
                        merged.get("dictamen") or "", merged["max_error_inicial"], merged["max_error_final"],
                        merged.get("tecnico_nombre") or "", merged.get("firma_tecnico_b64") or "",
                        merged.get("correo_destino") or "", estado_dest, num_existente, folio_bloq, pdf_b64, int(informe_id),
                    ),
                )
                conn.commit()
                return self.obtener_informe(informe_id) or merged
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._put_pg_conn(conn)

    def enviar_a_revision(self, informe_id: int) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.post(f"/api/informes-ajuste/{int(informe_id)}/enviar-revision", timeout=(10.0, 40.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error enviando informe a revisión")
            return resp.json() or {}
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        if normalizar_estado_informe(inf.get("estado")) == ESTADO_APROBADO:
            raise ValueError("El informe ya está APROBADO.")
        validar_patrones_para_estado(inf, ESTADO_PENDIENTE_REVISION)
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            es_ent = bool(inf.get("es_entrenamiento")) or str(inf.get("folio_os") or "").upper().startswith("ENT-")
            num = str(inf.get("numero_informe") or "").strip() or None
            if not num:
                num = reservar_consecutivo_informe(conn, es_entrenamiento=es_ent)
            inf["numero_informe"] = num
            inf["folio_bloqueado"] = True
            inf["estado"] = ESTADO_PENDIENTE_REVISION
            pdf_bytes = generar_pdf_informe_ajuste(inf)
            pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE informes_servicio SET estado = %s, numero_informe = %s, folio_bloqueado = TRUE, pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                    (ESTADO_PENDIENTE_REVISION, num, pdf_b64, int(informe_id)),
                )
                conn.commit()
            return self.obtener_informe(informe_id) or inf
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._put_pg_conn(conn)

    def devolver_a_correccion(self, informe_id: int, nota: str, revisor_rol: str) -> Dict[str, Any]:
        if not puede_revisar_informe(revisor_rol):
            raise PermissionError("Solo Admin, Recepción o Logística pueden devolver un informe a corrección.")
        nota_clean = str(nota or "").strip()
        if not nota_clean:
            raise ValueError("Indica el motivo o nota de corrección.")
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.post(
                f"/api/informes-ajuste/{int(informe_id)}/devolver-correccion",
                json_body={"nota": nota_clean},
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error devolviendo informe a corrección")
            return resp.json() or {}
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        inf["estado"] = ESTADO_BORRADOR
        inf["nota_correccion"] = nota_clean
        inf["reviso_usuario_id"] = None
        inf["reviso_nombre"] = ""
        inf["reviso_puesto"] = ""
        inf["reviso_firma_b64"] = ""
        inf["reviso_fecha"] = None
        if inf.get("numero_informe"):
            inf["folio_bloqueado"] = True
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE informes_servicio
                    SET estado = %s, nota_correccion = %s,
                        folio_bloqueado = CASE WHEN numero_informe IS NOT NULL AND TRIM(numero_informe) <> '' THEN TRUE ELSE COALESCE(folio_bloqueado, FALSE) END,
                        reviso_usuario_id = NULL, reviso_nombre = NULL, reviso_puesto = NULL,
                        reviso_firma_b64 = NULL, reviso_fecha = NULL,
                        pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (ESTADO_BORRADOR, nota_clean, pdf_b64, int(informe_id)),
                )
                conn.commit()
            return self.obtener_informe(informe_id) or inf
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._put_pg_conn(conn)

    def revisar_y_firmar_informe(self, informe_id: int, revisor_id: int, revisor_rol: str) -> Dict[str, Any]:
        if not puede_revisar_informe(revisor_rol):
            raise PermissionError("Solo Admin, Logística o Recepción pueden revisar y autorizar informes.")
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.post(f"/api/informes-ajuste/{int(informe_id)}/revisar-firmar", timeout=(10.0, 40.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error al revisar y firmar informe")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, nombre_completo, COALESCE(rol, 'Usuario'),
                           COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                           COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '')
                    FROM cat_tecnicos
                    WHERE id = %s
                    """,
                    (int(revisor_id),),
                )
                u = cur.fetchone()
                if not u:
                    raise ValueError("Usuario revisor no encontrado.")
                firma_b64 = u[4] or ""
                if not firma_b64.strip():
                    raise SinFirmaRevisorError(
                        "Tu usuario aún no tiene firma registrada. Solicítala en la tablet para firmar y sincronizar antes de autorizar el informe."
                    )
                try:
                    firma_b64 = sanear_firma_png_b64(firma_b64)
                except Exception:
                    pass
                inf = self.obtener_informe(informe_id)
                if not inf:
                    raise ValueError("Informe no encontrado.")
                validar_patrones_para_estado(inf, ESTADO_APROBADO)

                reviso_puesto_real = resolver_puesto_firmante_sync(
                    conn,
                    usuario_id=u[0],
                    nombre=u[1],
                    puesto_guardado=u[3],
                    es_revisor=True,
                )

                es_ent = bool(inf.get("es_entrenamiento")) or str(inf.get("folio_os") or "").upper().startswith("ENT-")
                num = str(inf.get("numero_informe") or "").strip() or None
                if not num:
                    num = reservar_consecutivo_informe(conn, es_entrenamiento=es_ent)
                now_dt = datetime.now()
                inf["numero_informe"] = num
                inf["folio_bloqueado"] = True
                inf["reviso_usuario_id"] = u[0]
                inf["reviso_nombre"] = u[1]
                inf["reviso_puesto"] = reviso_puesto_real
                inf["reviso_firma_b64"] = firma_b64
                inf["reviso_fecha"] = now_dt.isoformat()
                inf["nota_correccion"] = ""
                inf["estado"] = ESTADO_APROBADO

                pdf_bytes = generar_pdf_informe_ajuste(inf)
                pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                cur.execute(
                    """
                    UPDATE informes_servicio
                    SET reviso_usuario_id = %s, reviso_nombre = %s, reviso_puesto = %s,
                        reviso_firma_b64 = %s, reviso_fecha = %s, estado = %s,
                        numero_informe = COALESCE(numero_informe, %s), folio_bloqueado = TRUE,
                        nota_correccion = '', pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (u[0], u[1], reviso_puesto_real, firma_b64, now_dt, ESTADO_APROBADO, num, pdf_b64, int(informe_id)),
                )
            conn.commit()
            return self.obtener_informe(informe_id) or inf
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self._put_pg_conn(conn)

    def obtener_pdf_bytes(self, informe_id: int, *, no_store: bool = True) -> Tuple[bytes, str]:
        if self._use_api():
            from services.api_client import api_client
            hdrs = {"Cache-Control": "no-store"} if no_store else None
            resp = api_client.get(
                f"/api/informes-ajuste/{int(informe_id)}/pdf",
                headers=hdrs,
                timeout=(10.0, 40.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error descargando PDF de informe")
            cd = str(resp.headers.get("content-disposition") or "")
            fname = f"Informe_Ajuste_{int(informe_id)}.pdf"
            if 'filename="' in cd:
                fname = cd.split('filename="', 1)[1].split('"', 1)[0] or fname
            return resp.content or b"", fname
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        from services.folio_2027_service import sanitizar_folio_archivo
        num_lbl = inf.get("numero_informe") or "BORRADOR"
        fname = f"Informe_Ajuste_{sanitizar_folio_archivo(num_lbl)}_{sanitizar_folio_archivo(inf.get('folio_os'))}.pdf".replace(" ", "_")
        return pdf_bytes, fname

    def enviar_informe_por_correo(self, informe_id: int, correo_destino: str, cc_adicional: str = "") -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.post(
                f"/api/informes-ajuste/{int(informe_id)}/enviar",
                json_body={"correo_destino": str(correo_destino or "").strip(), "cc_adicional": str(cc_adicional or "").strip()},
                timeout=(10.0, 45.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "No se pudo enviar el correo del informe")
            res = resp.json() or {}
            return {
                "ok": bool(res.get("ok", True)),
                "mensaje": f"Correo enviado a {correo_destino}",
                "cc": res.get("correo_cc") or "",
                "informe": self.obtener_informe(informe_id),
            }
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        ok, cc_final, msg = enviar_correo_informe_sync(inf, pdf_bytes, correo_destino, cc_adicional=cc_adicional)
        if not ok:
            raise RuntimeError("No se pudo enviar el correo del informe.")

        conn = self._get_pg_conn()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    now_dt = datetime.now()
                    cur.execute(
                        """
                        UPDATE informes_servicio
                        SET correo_destino = %s, correo_cc = %s, correo_enviado = TRUE,
                            fecha_envio_correo = %s,
                            estado = CASE WHEN reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '' THEN 'Enviado' ELSE estado END,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (correo_destino.strip(), cc_final, now_dt, int(informe_id)),
                    )
                    conn.commit()
            finally:
                self._put_pg_conn(conn)
        return {"ok": True, "mensaje": msg, "cc": cc_final, "informe": self.obtener_informe(informe_id)}

    def enviar_informes_correo_admin(
        self,
        *,
        informes_ids: List[int],
        para: str,
        cc_adicional: str = "",
        asunto: str = "",
        mensaje: str = "",
        rol_usuario: str = "admin",
        enviado_por: str = "",
        lote_origen_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Envía 1 o más informes APROBADO por correo con CC automático a Recepción (solo ADMIN)."""
        if not es_admin_informes(rol_usuario):
            raise PermissionError("Acceso denegado: solo el rol ADMIN puede enviar Informes de Ajuste por correo.")
        ids_clean: List[int] = []
        seen_ids: set[int] = set()
        for raw_id in informes_ids or []:
            iid = int(raw_id)
            if iid not in seen_ids:
                seen_ids.add(iid)
                ids_clean.append(iid)
        if not ids_clean:
            raise ValueError("Debes seleccionar al menos un informe aprobado para enviar.")

        if self._use_api():
            from services.api_client import api_client
            body_req: Dict[str, Any] = {
                "informes_ids": ids_clean,
                "para": str(para or "").strip(),
                "cc_adicional": str(cc_adicional or "").strip(),
                "asunto": str(asunto or "").strip(),
                "mensaje": str(mensaje or "").strip(),
            }
            if lote_origen_id is not None:
                body_req["lote_origen_id"] = int(lote_origen_id)
            resp = api_client.post(
                "/api/admin/informes-ajuste/enviar-correo",
                json_body=body_req,
                timeout=(10.0, 60.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "No se pudieron enviar los informes por correo")
            return resp.json() or {}

        para_list, cc_list, smtp_recipients = construir_destinatarios_con_cc_recepcion(para, cc_adicional)
        informes: List[Dict[str, Any]] = []
        no_aprobados: List[str] = []
        for iid in ids_clean:
            inf = self.obtener_informe(iid)
            if not inf:
                raise ValueError(f"Informe #{iid} no encontrado.")
            if normalizar_estado_informe(inf.get("estado")) != ESTADO_APROBADO:
                lbl = inf.get("numero_informe") or inf.get("folio_os") or f"#{iid}"
                no_aprobados.append(str(lbl))
            informes.append(inf)
        if no_aprobados:
            raise ValueError(
                f"Solo se pueden enviar informes en estado APROBADO. No aprobados: {', '.join(no_aprobados)}"
            )

        adjuntos, comprimido_zip = preparar_adjuntos_multi_informes(informes)
        folios = [str(inf.get("numero_informe") or inf.get("folio_os") or f"#{inf.get('id')}") for inf in informes]
        asunto_final = str(asunto or "").strip()
        if not asunto_final:
            if len(informes) == 1:
                asunto_final = f"Informe de Ajuste {folios[0]} — {informes[0].get('folio_os') or ''} — Básculas PESA"
            else:
                asunto_final = f"Informes de Ajuste ({', '.join(folios)}) — Básculas PESA"
        html_body = construir_cuerpo_correo_multi_informes_html(informes, mensaje_personalizado=mensaje)

        enviar_correo_multi_informes_smtp_sync(
            para=para_list,
            cc=cc_list,
            smtp_recipients=smtp_recipients,
            asunto=asunto_final,
            html_body=html_body,
            adjuntos=adjuntos,
        )

        lote_info: Dict[str, Any] = {}
        now_mx = ahora_mexico_naive()
        conn = self._get_pg_conn()
        if conn is not None:
            try:
                para_txt = ", ".join(para_list)
                cc_txt = ", ".join(cc_list)
                actor_txt = str(enviado_por or "Admin").strip()
                lote_info = registrar_lote_envio_sync(
                    conn,
                    informes=informes,
                    para_list=para_list,
                    cc_list=cc_list,
                    asunto=asunto_final,
                    mensaje=str(mensaje or "").strip(),
                    enviado_por=actor_txt,
                    enviado_at=now_mx,
                    lote_origen_id=lote_origen_id,
                )
                lote_id = lote_info.get("lote_id")
                with conn.cursor() as cur:
                    for iid in ids_clean:
                        cur.execute(
                            """
                            UPDATE informes_servicio
                            SET enviado_correo_at = %s,
                                enviado_a_correo = %s,
                                enviado_por = %s,
                                correo_destino = %s,
                                correo_cc = %s,
                                correo_enviado = TRUE,
                                fecha_envio_correo = %s,
                                ultimo_lote_envio_id = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                            """,
                            (now_mx, para_txt, actor_txt, para_txt, cc_txt, now_mx, lote_id, int(iid)),
                        )
                    conn.commit()
            finally:
                self._put_pg_conn(conn)

        return {
            "ok": True,
            "enviados": len(informes),
            "folios": folios,
            "para": para_list,
            "cc": cc_list,
            "comprimido_zip": comprimido_zip,
            "lote_id": lote_info.get("lote_id"),
            "codigo_lote": lote_info.get("codigo_lote"),
            "total_reenvios": lote_info.get("total_reenvios", 0),
            "enviado_at": now_mx.isoformat(),
        }

    def listar_lotes_enviados(
        self,
        *,
        q: str = "",
        desde: str = "",
        hasta: str = "",
        page: int = 1,
        limit: int = 35,
    ) -> Dict[str, Any]:
        """Lista los lotes enviados (agrupación exacta de Aprobados y Enviados)."""
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get(
                "/api/admin/informes-ajuste/lotes-enviados",
                params={
                    "q": str(q or "").strip(),
                    "desde": str(desde or "").strip(),
                    "hasta": str(hasta or "").strip(),
                    "page": int(page),
                    "limit": int(limit),
                },
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error cargando historial de lotes enviados")
            return resp.json() or {"items": [], "total": 0, "total_informes_enviados": 0, "page": 1, "limit": limit, "pages": 1}

        conn = self._get_pg_conn()
        if conn is None:
            return {"items": [], "total": 0, "total_informes_enviados": 0, "page": 1, "limit": limit, "pages": 1}
        try:
            backfill_lotes_enviados_sync(conn)
            conn.commit()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, codigo_lote, cliente_resumen, total_informes, folios_resumen,
                           informes_ids_json, para_correos, cc_correos, COALESCE(asunto, '') AS asunto,
                           COALESCE(mensaje, '') AS mensaje, enviado_por, enviado_at,
                           lote_origen_id, COALESCE(total_reenvios, 0) AS total_reenvios, ultimo_reenvio_at
                    FROM informes_envios_lotes
                    WHERE lote_origen_id IS NULL
                    ORDER BY COALESCE(ultimo_reenvio_at, enviado_at) DESC, id DESC
                    """
                )
                cols_l = [d[0] for d in cur.description]
                lotes_raw = [dict(zip(cols_l, r)) for r in cur.fetchall()]
                all_ids: List[int] = []
                for lt in lotes_raw:
                    raw_ids = _json_loads_safe(lt.get("informes_ids_json"), [])
                    lt["_ids"] = [int(x) for x in raw_ids if str(x).isdigit()]
                    all_ids.extend(lt["_ids"])
                infs_by_id: Dict[int, Dict[str, Any]] = {}
                if all_ids:
                    cur.execute(
                        """
                        SELECT id, numero_informe, folio_os, cliente_nombre, marca, modelo,
                               numero_serie, tecnico_nombre, fecha_servicio, fecha_emision, estado
                        FROM informes_servicio
                        WHERE id = ANY(%s)
                        """,
                        (list(set(all_ids)),),
                    )
                    cols_i = [d[0] for d in cur.description]
                    for row in cur.fetchall():
                        d = dict(zip(cols_i, row))
                        marca_mod = f"{d.get('marca') or ''} {d.get('modelo') or ''}".strip()
                        serie = str(d.get("numero_serie") or "").strip()
                        eq = f"{marca_mod} · S/N {serie}".strip(" ·") if (marca_mod or serie) else "—"
                        f_srv = d.get("fecha_servicio") or d.get("fecha_emision") or ""
                        if hasattr(f_srv, "isoformat"):
                            f_srv = f_srv.isoformat()[:10]
                        infs_by_id[int(d["id"])] = {
                            "id": int(d["id"]),
                            "numero_informe": str(d.get("numero_informe") or f"INF-{d['id']}"),
                            "folio_os": str(d.get("folio_os") or ""),
                            "cliente": str(d.get("cliente_nombre") or ""),
                            "cliente_nombre": str(d.get("cliente_nombre") or ""),
                            "equipo_serie": eq,
                            "tecnico": str(d.get("tecnico_nombre") or ""),
                            "tecnico_nombre": str(d.get("tecnico_nombre") or ""),
                            "fecha_servicio": str(f_srv)[:10],
                            "estado": normalizar_estado_informe(d.get("estado")),
                        }
                out_items: List[Dict[str, Any]] = []
                q_low = str(q or "").strip().lower()
                for lt in lotes_raw:
                    infs = [infs_by_id[iid] for iid in lt["_ids"] if iid in infs_by_id]
                    env_at = lt.get("enviado_at")
                    ult_r = lt.get("ultimo_reenvio_at")
                    if hasattr(env_at, "isoformat"):
                        env_at = env_at.isoformat()
                    if hasattr(ult_r, "isoformat"):
                        ult_r = ult_r.isoformat()
                    fecha_cmp = str(env_at or "")[:10]
                    if desde and fecha_cmp and fecha_cmp < str(desde)[:10]:
                        continue
                    if hasta and fecha_cmp and fecha_cmp > str(hasta)[:10]:
                        continue
                    rec = {
                        "id": int(lt["id"]),
                        "codigo_lote": str(lt.get("codigo_lote") or ""),
                        "cliente_resumen": str(lt.get("cliente_resumen") or ""),
                        "total_informes": int(lt.get("total_informes") or len(infs)),
                        "folios_resumen": str(lt.get("folios_resumen") or ""),
                        "informes_ids": lt["_ids"],
                        "para_correos": str(lt.get("para_correos") or ""),
                        "cc_correos": str(lt.get("cc_correos") or ""),
                        "asunto": str(lt.get("asunto") or ""),
                        "mensaje": str(lt.get("mensaje") or ""),
                        "enviado_por": str(lt.get("enviado_por") or ""),
                        "enviado_at": env_at,
                        "total_reenvios": int(lt.get("total_reenvios") or 0),
                        "ultimo_reenvio_at": ult_r,
                        "informes": infs,
                    }
                    if q_low:
                        hay = " ".join([
                            rec["codigo_lote"],
                            rec["cliente_resumen"],
                            rec["folios_resumen"],
                            rec["para_correos"],
                            rec["cc_correos"],
                            rec["enviado_por"],
                            " ".join(f"{x['numero_informe']} {x['folio_os']} {x['cliente']} {x['equipo_serie']}" for x in infs),
                        ]).lower()
                        if q_low not in hay:
                            continue
                    out_items.append(rec)
                total = len(out_items)
                pages = max(1, (total + limit - 1) // max(1, limit))
                p_cur = max(1, min(int(page), pages))
                start = (p_cur - 1) * int(limit)
                return {
                    "items": out_items[start:start + int(limit)],
                    "total": total,
                    "total_informes_enviados": sum(int(x["total_informes"]) for x in out_items),
                    "page": p_cur,
                    "limit": int(limit),
                    "pages": pages,
                    "correo_recepcion": obtener_correo_recepcion(),
                }
        finally:
            self._put_pg_conn(conn)

    # ── Handoff Mi Firma <-> Tablet ──────────────────────────────────────────
    def obtener_mi_firma(self, uid: Optional[int] = None) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.get("/api/usuarios/mi-firma", timeout=(10.0, 25.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error consultando firma en Render")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                           COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                           COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), ''),
                           firma_actualizada_at, COALESCE(firma_recabada_por, ''),
                           COALESCE(firma_solicitada_tablet, FALSE), firma_solicitada_at
                    FROM cat_tecnicos
                    WHERE id = %s
                    """,
                    (int(uid or 0),),
                )
                r = cur.fetchone()
                if not r:
                    raise ValueError("Usuario no encontrado.")
                b64 = str(r[5] or "").strip()
                puesto_raw = str(r[4] or "").strip()
                puesto_res = ""
                if puesto_raw and not es_puesto_generico_firma(puesto_raw):
                    puesto_res = puesto_raw
                else:
                    try:
                        cur.execute(
                            "SELECT usuario_id, COALESCE(nombre_completo, ''), COALESCE(NULLIF(TRIM(puesto), ''), '') "
                            "FROM kpi_global_personal WHERE COALESCE(activo, TRUE) = TRUE"
                        )
                        kpi_p = _match_kpi_puesto_en_filas(cur.fetchall() or [], r[0], r[1])
                        puesto_res = _embellecer_puesto_kpi(kpi_p) if not es_puesto_generico_firma(kpi_p) else puesto_raw
                    except Exception:
                        puesto_res = puesto_raw
                return {
                    "ok": True,
                    "usuario_id": r[0],
                    "id": r[0],
                    "nombre": r[1],
                    "nombre_completo": r[1],
                    "usuario": r[2],
                    "rol": r[3],
                    "puesto_firma": puesto_res,
                    "tiene_firma": bool(b64),
                    "firma_base64": b64,
                    "firma_actualizada_at": r[6].isoformat() if hasattr(r[6], "isoformat") else r[6],
                    "firma_recabada_por": r[7],
                    "firma_solicitada_tablet": bool(r[8]),
                    "firma_solicitada_at": r[9].isoformat() if hasattr(r[9], "isoformat") else r[9],
                }
        finally:
            self._put_pg_conn(conn)

    def guardar_puesto_firma(self, puesto_firma: str, uid: Optional[int] = None) -> Dict[str, Any]:
        puesto_clean = str(puesto_firma or "").strip()
        if not puesto_clean:
            raise ValueError("Ingresa un puesto para firma válido (ej. Jefe de Servicio, Director General).")
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.put(
                "/api/usuarios/mi-firma",
                json_body={"puesto_firma": puesto_clean},
                timeout=(10.0, 25.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "Error actualizando puesto de firma en Render")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE cat_tecnicos
                    SET puesto_firma = %s
                    WHERE id = %s
                    RETURNING id, nombre_completo, COALESCE(rol, 'Usuario'),
                              COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                              COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), ''),
                              firma_actualizada_at
                    """,
                    (puesto_clean, int(uid or 0)),
                )
                r = cur.fetchone()
                conn.commit()
                if not r:
                    raise ValueError("Usuario no encontrado.")
                b64 = str(r[4] or "").strip()
                return {
                    "ok": True,
                    "usuario_id": r[0],
                    "id": r[0],
                    "nombre": r[1],
                    "nombre_completo": r[1],
                    "rol": r[2],
                    "puesto_firma": r[3],
                    "tiene_firma": bool(b64),
                    "firma_base64": b64,
                    "firma_actualizada_at": r[5].isoformat() if hasattr(r[5], "isoformat") else r[5],
                }
        finally:
            self._put_pg_conn(conn)

    def solicitar_firma_tablet(self, uid: Optional[int] = None) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.post("/api/usuarios/mi-firma/solicitar-tablet", timeout=(10.0, 25.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "No se pudo enviar la solicitud a la Tablet")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            now_mx = ahora_mexico_naive()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE cat_tecnicos
                    SET firma_solicitada_tablet = TRUE,
                        firma_solicitada_at = %s
                    WHERE id = %s
                    RETURNING id, nombre_completo, COALESCE(rol, 'Usuario')
                    """,
                    (now_mx, int(uid or 0)),
                )
                r = cur.fetchone()
                conn.commit()
                if not r:
                    raise ValueError("Usuario no encontrado.")
                return {
                    "ok": True,
                    "usuario_id": r[0],
                    "nombre": r[1],
                    "rol": r[2],
                    "firma_solicitada_tablet": True,
                    "firma_solicitada_at": now_mx.isoformat(),
                }
        finally:
            self._put_pg_conn(conn)

    def cancelar_solicitud_tablet(self, uid: Optional[int] = None) -> Dict[str, Any]:
        if self._use_api():
            from services.api_client import api_client
            resp = api_client.delete("/api/usuarios/mi-firma/solicitar-tablet", timeout=(10.0, 25.0))
            if getattr(resp, "status_code", 0) != 200:
                self._raise_api_error(resp, "No se pudo cancelar la solicitud")
            return resp.json() or {}
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE cat_tecnicos SET firma_solicitada_tablet = FALSE, firma_solicitada_at = NULL WHERE id = %s",
                    (int(uid or 0),),
                )
                conn.commit()
            return {"ok": True, "usuario_id": uid, "firma_solicitada_tablet": False}
        finally:
            self._put_pg_conn(conn)
