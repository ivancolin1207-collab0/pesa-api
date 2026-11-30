# -*- coding: utf-8 -*-
"""
entrenamiento_utils.py — Utilidades compartidas de Modo Entrenamiento (v4.1.2).

100% headless-safe (sin dependencias de PyQt6) para uso compartido entre:
  - Backend FastAPI (pesa_api/)
  - Escritorio Windows PyQt6 (servicios_pesa/)
  - Generadores PDF ReportLab (os_pdf_generator, rma, re, lp, lv, batch, pdf_generator)
"""
from __future__ import annotations

import json
import math
from typing import Any, Optional

MARCA_AGUA_ENTRENAMIENTO = "MODO ENTRENAMIENTO - SIN VALIDEZ OFICIAL"


def es_orden_entrenamiento(data_or_folio: Any) -> bool:
    """
    Detecta de forma segura si una orden/dict/folio corresponde a Modo Entrenamiento.
    Acepta: bool, str (folio), dict (orden / payload / datos_tecnicos_json).
    """
    if data_or_folio is None:
        return False
    if isinstance(data_or_folio, bool):
        return data_or_folio
    if isinstance(data_or_folio, str):
        s = data_or_folio.strip().upper()
        return s.startswith("ENT-")
    if isinstance(data_or_folio, dict):
        for k in ("es_entrenamiento", "entrenamiento"):
            v = data_or_folio.get(k)
            if isinstance(v, bool) and v:
                return True
            if str(v or "").strip().lower() in ("1", "true", "t", "si", "sí", "yes"):
                return True
        for fk in ("folio_os", "folio", "id_lote"):
            fv = str(data_or_folio.get(fk) or "").strip().upper()
            if fv.startswith("ENT-"):
                return True
        raw_dt = data_or_folio.get("datos_tecnicos_json")
        if isinstance(raw_dt, dict):
            if es_orden_entrenamiento(raw_dt):
                return True
        elif isinstance(raw_dt, str) and raw_dt.strip().startswith("{"):
            try:
                parsed = json.loads(raw_dt)
                if isinstance(parsed, dict) and es_orden_entrenamiento(parsed):
                    return True
            except Exception:
                pass
    return False


def formatear_folio_entrenamiento(tipo: str, anio2: str, consecutivo: int) -> str:
    """Genera folio aislado de entrenamiento: ENT-{TIPO}-{AA}-{NNN} (ej. ENT-OS-26-001)."""
    t = str(tipo or "OS").strip().upper()
    if t.startswith("ENT-"):
        t = t[4:]
    return f"ENT-{t}-{anio2}-{int(consecutivo):03d}"


def dibujar_marca_agua_entrenamiento(
    canvas_obj: Any,
    os_data_or_flag: Any,
    width: Optional[float] = None,
    height: Optional[float] = None,
) -> bool:
    """
    Dibuja una marca de agua diagonal sutil en el centro de la página ReportLab:
        'MODO ENTRENAMIENTO - SIN VALIDEZ OFICIAL'
    Opacity ~0.12 en gris neutro, sin obstaculizar la lectura de tablas ni firmas.
    Retorna True si se dibujó la marca de agua.
    """
    if canvas_obj is None or not es_orden_entrenamiento(os_data_or_flag):
        return False

    try:
        page_w = float(width) if width else float(getattr(canvas_obj, "_pagesize", (612.0, 792.0))[0])
        page_h = float(height) if height else float(getattr(canvas_obj, "_pagesize", (612.0, 792.0))[1])
    except Exception:
        page_w, page_h = 612.0, 792.0

    canvas_obj.saveState()
    try:
        canvas_obj.translate(page_w / 2.0, page_h / 2.0)
        canvas_obj.rotate(40)
        try:
            canvas_obj.setFillAlpha(0.12)
            canvas_obj.setFillColorRGB(0.22, 0.22, 0.25)
        except Exception:
            # Fallback sin canal alfa: gris muy suave que no bloquea lectura
            canvas_obj.setFillColorRGB(0.86, 0.86, 0.88)

        diag = math.hypot(page_w, page_h)
        font_size = max(20.0, min(28.0, diag / 36.0))
        canvas_obj.setFont("Helvetica-Bold", font_size)
        canvas_obj.drawCentredString(0, 0, MARCA_AGUA_ENTRENAMIENTO)
    finally:
        canvas_obj.restoreState()
    return True
