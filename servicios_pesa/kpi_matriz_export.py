# -*- coding: utf-8 -*-
"""
kpi_matriz_export.py — Exportador Excel (.xlsx sin #¡DIV/0!) y PDF ejecutivo
para el módulo `KPI Global` Multi-Puesto y Multi-Rama.
"""
from __future__ import annotations

import html as _html
import io
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from kpi_global_pdf import (
    _BG_SOFT,
    _BORDER_GRAY,
    _BRAND_RED,
    _TEXT_DARK,
    _TEXT_MUTED,
    _build_header_table,
    _semaforo_color,
)
from services.kpi_global_service import ahora_mexico_naive


def _safe_sheet_title(nombre: str, used: set[str]) -> str:
    clean = re.sub(r"[\\/*?:\[\]]+", " ", str(nombre or "Puesto")).strip()
    clean = re.sub(r"\s+", " ", clean) or "Puesto"
    base = clean[:31].strip()
    cand = base
    n = 2
    while cand.lower() in used:
        suf = f" ({n})"
        cand = base[: 31 - len(suf)].strip() + suf
        n += 1
    used.add(cand.lower())
    return cand


def _parse_rub(raw: Any) -> Dict[str, Any]:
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


def generar_excel_kpi_matriz(
    matriz_data: Mapping[str, Any],
    tablero_data: Mapping[str, Any],
    evaluaciones: Sequence[Mapping[str, Any]],
    periodo_label: str = "Todos los periodos",
    puesto_id: Optional[int] = None,
) -> bytes:
    """
    Genera Excel (.xlsx) corporativo Básculas PESA con hoja `Resumen y Escala` + 1 hoja por Puesto.
    Todas las fórmulas van protegidas con IFERROR(..., 0) / IF(COUNT(...)=0, 0, ...) — CERO #DIV/0!.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws_res = wb.active
    ws_res.title = "Resumen y Escala"
    ws_res.views.sheetView[0].showGridLines = True

    fill_crimson = PatternFill("solid", fgColor="C8102E")
    fill_navy = PatternFill("solid", fgColor="1E3A5F")
    fill_slate = PatternFill("solid", fgColor="2F5597")
    fill_soft = PatternFill("solid", fgColor="F5F5F7")
    fill_nr = PatternFill("solid", fgColor="E8EEF5")
    fill_green = PatternFill("solid", fgColor="DCFCE7")
    fill_amber = PatternFill("solid", fgColor="FEF3C7")
    fill_red = PatternFill("solid", fgColor="FEE2E2")

    f_title = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    f_sub = Font(name="Calibri", size=10, bold=True, color="1D1D1F")
    f_hdr_w = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    f_bold = Font(name="Calibri", size=10, bold=True, color="1D1D1F")
    f_norm = Font(name="Calibri", size=10, bold=False, color="1D1D1F")
    f_muted = Font(name="Calibri", size=9, italic=True, color="6E6E73")

    thin = Side(border_style="thin", color="D1D5DB")
    border_all = Border(left=thin, right=thin, top=thin, bottom=thin)

    # Mapear evaluaciones por puesto_id
    evals_by_puesto: Dict[int, List[Mapping[str, Any]]] = {}
    for ev in evaluaciones or []:
        pid = ev.get("puesto_id")
        if pid is not None:
            evals_by_puesto.setdefault(int(pid), []).append(ev)

    puestos_all = [dict(p) for p in (matriz_data.get("puestos") or []) if p.get("activo", True)]
    if puesto_id is not None:
        puestos_export = [p for p in puestos_all if int(p["id"]) == int(puesto_id)] or puestos_all
    else:
        puestos_export = puestos_all

    used_titles = {"resumen y escala"}
    sheet_refs: Dict[int, Dict[str, Any]] = {}

    # Primero generar las hojas de cada puesto para conocer referencias exactas (columna Prom. Global y rango filas)
    for puesto in puestos_export:
        pid = int(puesto["id"])
        stitle = _safe_sheet_title(str(puesto.get("nombre") or f"Puesto {pid}"), used_titles)
        ws = wb.create_sheet(title=stitle)
        ws.views.sheetView[0].showGridLines = True

        ramas = [dict(r) for r in (puesto.get("ramas") or []) if r.get("activo", True)]
        if not ramas:
            ramas = [dict(r) for r in (puesto.get("ramas") or [])]

        # Determinar columnas exactas: B, C, D = Datos del Colaborador; luego por cada rama: criterios + Promedio; luego Resultados (3 cols)
        col_cursor = 5  # E
        rama_spans: List[Dict[str, Any]] = []
        crit_col_map: Dict[int, Tuple[int, str]] = {}

        for rm in ramas:
            c_start = col_cursor
            crits = [dict(c) for c in (rm.get("criterios") or []) if c.get("activo", True)]
            for c_item in crits:
                crit_col_map[int(c_item["id"])] = (col_cursor, str(rm.get("tipo_captura") or "ESCALA_1_5"))
                col_cursor += 1
            prom_col = col_cursor
            col_cursor += 1
            rama_spans.append({
                "rama": rm,
                "criterios": crits,
                "col_start": c_start,
                "prom_col": prom_col,
                "prom_letter": get_column_letter(prom_col),
                "crit_start_letter": get_column_letter(c_start),
                "crit_end_letter": get_column_letter(max(c_start, prom_col - 1)),
            })

        res_start = col_cursor
        col_glob = res_start
        col_pct = res_start + 1
        col_obs = res_start + 2
        col_glob_l = get_column_letter(col_glob)
        col_pct_l = get_column_letter(col_pct)
        max_col = col_obs

        # Encabezado corporativo
        ws.merge_cells(start_row=2, start_column=2, end_row=2, end_column=max_col)
        ws.cell(2, 2, "BÁSCULAS PESA — Pesaje Sistemas y Automatización S. de R.L. de C.V.").font = f_title
        ws.cell(2, 2).fill = fill_crimson
        ws.cell(2, 2).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[2].height = 26

        ws.merge_cells(start_row=3, start_column=2, end_row=3, end_column=max_col)
        ws.cell(3, 2, f"MATRIZ DE COMPETENCIAS Y KPIs — {puesto.get('nombre', '')}  |  Periodo: {periodo_label}").font = f_bold
        ws.cell(3, 2).fill = fill_soft
        ws.cell(3, 2).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[3].height = 20

        ws.cell(4, 2, "Área:").font = f_bold
        ws.cell(4, 3, str(puesto.get("area") or "General")).font = f_norm
        ws.cell(4, 5, "Reporta a:").font = f_bold
        ws.cell(4, 6, str(puesto.get("reporta_a") or "—")).font = f_norm
        ws.cell(5, 2, "Nivel de Riesgo:").font = f_bold
        ws.cell(5, 3, str(puesto.get("nivel_riesgo") or "—")).font = f_norm
        ws.cell(5, 5, "Generado:").font = f_bold
        ws.cell(5, 6, ahora_mexico_naive().strftime("%Y-%m-%d %H:%M")).font = f_norm

        # Fila 8: Grupos / Ramas combinadas
        ws.row_dimensions[8].height = 22
        ws.row_dimensions[9].height = 38
        ws.merge_cells(start_row=8, start_column=2, end_row=8, end_column=4)
        c_g0 = ws.cell(8, 2, "Datos del Colaborador")
        c_g0.fill = fill_navy
        c_g0.font = f_hdr_w
        c_g0.alignment = Alignment(horizontal="center", vertical="center")

        for span in rama_spans:
            ws.merge_cells(start_row=8, start_column=span["col_start"], end_row=8, end_column=span["prom_col"])
            cg = ws.cell(8, span["col_start"], str(span["rama"].get("nombre") or "Rama"))
            cg.fill = fill_navy
            cg.font = f_hdr_w
            cg.alignment = Alignment(horizontal="center", vertical="center")

        ws.merge_cells(start_row=8, start_column=col_glob, end_row=8, end_column=col_obs)
        c_gr = ws.cell(8, col_glob, "Resultados")
        c_gr.fill = fill_navy
        c_gr.font = f_hdr_w
        c_gr.alignment = Alignment(horizontal="center", vertical="center")

        # Fila 9: Encabezados individuales
        headers_fixed = {2: "No.", 3: "Nombre del Colaborador", 4: "Puesto / Fecha", col_glob: "Promedio Global", col_pct: "% de Cumplimiento", col_obs: "Observaciones / Plan de Acción"}
        for c_idx, h_txt in headers_fixed.items():
            cell = ws.cell(9, c_idx, h_txt)
            cell.fill = fill_slate
            cell.font = f_hdr_w
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border_all

        for span in rama_spans:
            c_idx = span["col_start"]
            for cr in span["criterios"]:
                cell = ws.cell(9, c_idx, str(cr.get("nombre") or ""))
                cell.fill = fill_slate
                cell.font = f_hdr_w
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell.border = border_all
                ws.column_dimensions[get_column_letter(c_idx)].width = 20
                c_idx += 1
            cp = ws.cell(9, span["prom_col"], f"Promedio {span['rama'].get('codigo', '').title()}")
            cp.fill = fill_navy
            cp.font = f_hdr_w
            cp.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cp.border = border_all
            ws.column_dimensions[span["prom_letter"]].width = 16

        ws.column_dimensions["B"].width = 7
        ws.column_dimensions["C"].width = 30
        ws.column_dimensions["D"].width = 24
        ws.column_dimensions[col_glob_l].width = 16
        ws.column_dimensions[col_pct_l].width = 17
        ws.column_dimensions[get_column_letter(col_obs)].width = 36

        # Fila 10: Nivel Requerido (NR) con fórmulas protegidas IFERROR(..., 0)
        ws.row_dimensions[10].height = 22
        ws.cell(10, 2, "NR").alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(10, 3, "Nivel Requerido (NR)").font = f_bold
        ws.cell(10, 4, str(puesto.get("nombre") or "")).font = f_bold
        for col_i in range(2, max_col + 1):
            ws.cell(10, col_i).fill = fill_nr
            ws.cell(10, col_i).border = border_all

        prom_letters_r10: List[str] = []
        for span in rama_spans:
            c_idx = span["col_start"]
            for cr in span["criterios"]:
                nr_v = float(cr.get("nivel_requerido") if cr.get("nivel_requerido") is not None else 4.0)
                cell = ws.cell(10, c_idx, nr_v)
                cell.number_format = "0.0"
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.font = f_bold
                c_idx += 1
            if span["criterios"]:
                f_rama_10 = f"=IFERROR(AVERAGE({span['crit_start_letter']}10:{span['crit_end_letter']}10), 0)"
            else:
                f_rama_10 = 0
            cp10 = ws.cell(10, span["prom_col"], f_rama_10)
            cp10.number_format = "0.00"
            cp10.font = f_bold
            cp10.alignment = Alignment(horizontal="center", vertical="center")
            prom_letters_r10.append(f"{span['prom_letter']}10")

        cg10 = ws.cell(10, col_glob, f"=IFERROR(AVERAGE({','.join(prom_letters_r10)}), 0)" if prom_letters_r10 else 0)
        cg10.number_format = "0.00"
        cg10.font = f_bold
        cg10.alignment = Alignment(horizontal="center", vertical="center")

        cpct10 = ws.cell(10, col_pct, f"=IFERROR({col_glob_l}10/${col_glob_l}$10, 0)")
        cpct10.number_format = "0.0%"
        cpct10.font = f_bold
        cpct10.alignment = Alignment(horizontal="center", vertical="center")

        # Filas 11+: Evaluaciones reales del puesto en este periodo (CERO #DIV/0!)
        p_evals = evals_by_puesto.get(pid, [])
        row_start_eval = 11
        row_cur = row_start_eval
        for idx_ev, ev in enumerate(p_evals, 1):
            ws.row_dimensions[row_cur].height = 22
            ws.cell(row_cur, 2, idx_ev).alignment = Alignment(horizontal="center", vertical="center")
            ws.cell(row_cur, 3, str(ev.get("colaborador_nombre") or ev.get("nombre") or "—")).font = f_bold
            fecha_txt = str(ev.get("fecha") or ev.get("periodo") or "")[:10]
            ws.cell(row_cur, 4, f"{puesto.get('nombre', '')} · {fecha_txt}").font = f_norm

            det_map = {int(d["criterio_id"]): d for d in (ev.get("detalles") or []) if d.get("criterio_id") is not None}
            for span in rama_spans:
                c_idx = span["col_start"]
                for cr in span["criterios"]:
                    det = det_map.get(int(cr["id"]))
                    val = det.get("valor_numerico") if det else None
                    cell = ws.cell(row_cur, c_idx, float(val) if val is not None else None)
                    cell.number_format = "0.0"
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    cell.font = f_norm
                    c_idx += 1

                if span["criterios"]:
                    rng = f"{span['crit_start_letter']}{row_cur}:{span['crit_end_letter']}{row_cur}"
                    f_rm = f"=IF(COUNT({rng})>0, IFERROR(AVERAGE({rng}), 0), 0)"
                else:
                    f_rm = 0
                cp = ws.cell(row_cur, span["prom_col"], f_rm)
                cp.number_format = "0.00"
                cp.font = f_bold
                cp.alignment = Alignment(horizontal="center", vertical="center")

            prom_refs_r = ",".join(f"{s['prom_letter']}{row_cur}" for s in rama_spans if s["criterios"])
            cg = ws.cell(
                row_cur,
                col_glob,
                f"=IF(COUNT({prom_refs_r})>0, IFERROR(AVERAGE({prom_refs_r}), 0), 0)" if prom_refs_r else 0,
            )
            cg.number_format = "0.00"
            cg.font = f_bold
            cg.alignment = Alignment(horizontal="center", vertical="center")

            cpct = ws.cell(row_cur, col_pct, f"=IFERROR({col_glob_l}{row_cur}/${col_glob_l}$10, 0)")
            cpct.number_format = "0.0%"
            cpct.font = f_bold
            cpct.alignment = Alignment(horizontal="center", vertical="center")

            sem_ev = str(ev.get("semaforo") or "").upper()
            if sem_ev == "VERDE":
                cpct.fill = fill_green
            elif sem_ev == "AMARILLO":
                cpct.fill = fill_amber
            elif sem_ev == "ROJO":
                cpct.fill = fill_red

            obs_txt = str(ev.get("observaciones") or ev.get("folio_referencia") or "")
            ws.cell(row_cur, col_obs, obs_txt).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

            for c_i in range(2, max_col + 1):
                ws.cell(row_cur, c_i).border = border_all
            row_cur += 1

        row_end_eval = max(row_start_eval, row_cur - 1)
        sheet_refs[pid] = {
            "title": stitle,
            "glob_col": col_glob_l,
            "row_start": row_start_eval,
            "row_end": row_end_eval,
            "has_evals": len(p_evals) > 0,
        }

        # Guía Detallada de Criterios y Rúbricas 1..5 debajo de la tabla de evaluaciones
        rub_r = max(17, row_end_eval + 2)
        ws.merge_cells(start_row=rub_r, start_column=2, end_row=rub_r, end_column=13)
        r_hdr = ws.cell(rub_r, 2, "Guía Detallada de Indicadores, Criterios y Rúbrica (Niveles 1 a 5)")
        r_hdr.font = f_hdr_w
        r_hdr.fill = fill_navy
        r_hdr.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        rub_r += 1

        rub_cols = ["Rama", "Criterio / KPI", "Meta / NR", "Objetivo / Fórmula", "Fuente / Evidencia", "Nivel 1", "Nivel 2", "Nivel 3", "Nivel 4", "Nivel 5"]
        for i_h, ht in enumerate(rub_cols):
            ch = ws.cell(rub_r, 2 + i_h, ht)
            ch.font = f_hdr_w
            ch.fill = fill_slate
            ch.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ch.border = border_all
        rub_r += 1

        for span in rama_spans:
            rm_nom = str(span["rama"].get("nombre") or "")
            for cr in span["criterios"]:
                rub = _parse_rub(cr.get("rubrica_json"))
                meta_lbl = str(rub.get("meta") or f"NR: {float(cr.get('nivel_requerido') or 4.0):g}")
                obj_lbl = " / ".join(x for x in (str(rub.get("objetivo") or ""), str(rub.get("formula") or "")) if x) or "Evaluación por escala oficial 1 a 5"
                ev_lbl = str(rub.get("evidencia") or rub.get("frecuencia") or "Observación y registros de operación")
                vals_r = [
                    rm_nom,
                    str(cr.get("nombre") or ""),
                    meta_lbl,
                    obj_lbl,
                    ev_lbl,
                    str(rub.get("1") or ""),
                    str(rub.get("2") or ""),
                    str(rub.get("3") or ""),
                    str(rub.get("4") or ""),
                    str(rub.get("5") or ""),
                ]
                for i_v, v_txt in enumerate(vals_r):
                    cv = ws.cell(rub_r, 2 + i_v, v_txt)
                    cv.font = f_norm
                    cv.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
                    cv.border = border_all
                ws.row_dimensions[rub_r].height = 34
                rub_r += 1

    # Ahora construir Hoja 1: Resumen y Escala
    ws_res.merge_cells("B2:K2")
    ws_res["B2"] = "Pesaje Sistemas y Automatización S. de R.L. de C.V. — KPI Global Multi-Puesto"
    ws_res["B2"].font = f_title
    ws_res["B2"].fill = fill_crimson
    ws_res["B2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_res.row_dimensions[2].height = 26

    ws_res.merge_cells("B3:K3")
    ws_res["B3"] = f"Matriz de Competencias y KPIs por Puesto  |  Periodo: {periodo_label}  |  Generado: {ahora_mexico_naive().strftime('%Y-%m-%d %H:%M')}"
    ws_res["B3"].font = f_bold
    ws_res["B3"].fill = fill_soft
    ws_res.row_dimensions[3].height = 20

    # Escala 1..5 y Reglas de Cálculo
    for col_i, h in ((2, "Escala"), (3, "Nivel"), (4, "Descripción"), (6, "Concepto"), (8, "Regla de Cálculo")):
        c = ws_res.cell(5, col_i, h)
        c.fill = fill_navy
        c.font = f_hdr_w
        c.border = border_all
    ws_res.merge_cells("F5:G5")
    ws_res.merge_cells("H5:K5")

    escala_rows = matriz_data.get("escala_niveles") or [
        {"nivel": 1, "titulo": "Deficiente", "descripcion": "No cumple estándar."},
        {"nivel": 2, "titulo": "Básico", "descripcion": "Cumple parcialmente."},
        {"nivel": 3, "titulo": "Competente", "descripcion": "Desempeño consistente."},
        {"nivel": 4, "titulo": "Sobresaliente", "descripcion": "Trabaja con autonomía."},
        {"nivel": 5, "titulo": "Experto", "descripcion": "Referente técnico/operativo."},
    ]
    for i_e, esc in enumerate(escala_rows[:5], 6):
        ws_res.cell(i_e, 2, int(esc.get("nivel") or (i_e - 5))).alignment = Alignment(horizontal="center")
        ws_res.cell(i_e, 3, str(esc.get("titulo") or "")).font = f_bold
        ws_res.cell(i_e, 4, str(esc.get("descripcion") or "")).alignment = Alignment(wrap_text=True)
        for ci in (2, 3, 4):
            ws_res.cell(i_e, ci).border = border_all

    reglas_rows = matriz_data.get("reglas_calculo") or [
        {"concepto": "Nivel Requerido (NR)", "regla": "Puntuación mínima esperada (1 a 5) definida para cada indicador."},
        {"concepto": "Promedios por Rama", "regla": "Promedio aritmético de los criterios evaluados en cada rama (sin errores #DIV/0!)."},
        {"concepto": "Promedio Global", "regla": "Promedio de las ramas evaluadas del puesto."},
        {"concepto": "% de Cumplimiento", "regla": "(Promedio Global / Promedio Global NR) × 100%. Verde >= 100%; Amarillo 85%–99.9%; Rojo < 85%."},
    ]
    for i_rg, rg in enumerate(reglas_rows[:4], 6):
        ws_res.merge_cells(start_row=i_rg, start_column=6, end_row=i_rg, end_column=7)
        ws_res.merge_cells(start_row=i_rg, start_column=8, end_row=i_rg, end_column=11)
        ws_res.cell(i_rg, 6, str(rg.get("concepto") or "")).font = f_bold
        ws_res.cell(i_rg, 8, str(rg.get("regla") or "")).alignment = Alignment(wrap_text=True)
        for ci in range(6, 12):
            ws_res.cell(i_rg, ci).border = border_all

    # Tabla 1: Resumen de Puestos (con IFERROR protegido -> CERO #DIV/0!)
    r_p_hdr = 12
    hdrs_p = ["No.", "Pestaña / Puesto", "Área", "Reporta a", "Nivel de Riesgo", "KPIs Desempeño", "Habilidades", "Conocimientos", "Promedio NR Global", "Promedio Evaluado"]
    for idx_h, h_txt in enumerate(hdrs_p, 2):
        c = ws_res.cell(r_p_hdr, idx_h, h_txt)
        c.fill = fill_slate
        c.font = f_hdr_w
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = border_all

    rr = r_p_hdr + 1
    first_p_row = rr
    for idx_p, p in enumerate(puestos_export, 1):
        pid = int(p["id"])
        ramas = [r for r in (p.get("ramas") or []) if r.get("activo", True)]
        cnt_d = len(ramas[0].get("criterios") or []) if len(ramas) > 0 else 0
        cnt_h = len(ramas[1].get("criterios") or []) if len(ramas) > 1 else 0
        cnt_c = len(ramas[2].get("criterios") or []) if len(ramas) > 2 else 0
        ref = sheet_refs.get(pid)
        ws_res.cell(rr, 2, idx_p).alignment = Alignment(horizontal="center")
        ws_res.cell(rr, 3, str(p.get("nombre") or "")).font = f_bold
        ws_res.cell(rr, 4, str(p.get("area") or ""))
        ws_res.cell(rr, 5, str(p.get("reporta_a") or ""))
        ws_res.cell(rr, 6, str(p.get("nivel_riesgo") or ""))
        ws_res.cell(rr, 7, cnt_d).alignment = Alignment(horizontal="center")
        ws_res.cell(rr, 8, cnt_h).alignment = Alignment(horizontal="center")
        ws_res.cell(rr, 9, cnt_c).alignment = Alignment(horizontal="center")
        if ref:
            st = ref["title"].replace("'", "''")
            gc = ref["glob_col"]
            c_nr = ws_res.cell(rr, 10, f"=IFERROR('{st}'!{gc}10, 0)")
            if ref["has_evals"]:
                rng = f"'{st}'!{gc}{ref['row_start']}:{gc}{ref['row_end']}"
                c_ev = ws_res.cell(rr, 11, f"=IF(COUNT({rng})>0, IFERROR(AVERAGE({rng}), 0), 0)")
            else:
                c_ev = ws_res.cell(rr, 11, 0)
        else:
            c_nr = ws_res.cell(rr, 10, 0)
            c_ev = ws_res.cell(rr, 11, 0)
        c_nr.number_format = "0.00"
        c_ev.number_format = "0.00"
        for ci in range(2, 12):
            ws_res.cell(rr, ci).border = border_all
        rr += 1

    last_p_row = rr - 1
    ws_res.cell(rr, 3, "Promedio General de la Empresa").font = f_bold
    c_avg_nr = ws_res.cell(rr, 10, f"=IFERROR(AVERAGE(J{first_p_row}:J{last_p_row}), 0)")
    c_avg_ev = ws_res.cell(rr, 11, f"=IFERROR(AVERAGE(K{first_p_row}:K{last_p_row}), 0)")
    c_avg_nr.number_format = "0.00"
    c_avg_ev.number_format = "0.00"
    c_avg_nr.font = f_bold
    c_avg_ev.font = f_bold
    for ci in range(2, 12):
        ws_res.cell(rr, ci).fill = fill_soft
        ws_res.cell(rr, ci).border = border_all

    # Tabla 2 en Resumen: Ranking Consolidado Multi-Puesto de Colaboradores (3 Pilares + Objetividad)
    rr += 2
    ws_res.merge_cells(start_row=rr, start_column=2, end_row=rr, end_column=13)
    ws_res.cell(rr, 2, "Ranking Consolidado Multi-Puesto de Colaboradores (3 Pilares)").font = f_hdr_w
    ws_res.cell(rr, 2).fill = fill_navy
    rr += 1

    rk_hdrs = [
        "#", "Colaborador", "Puestos Asignados y Resultados", "Cobertura",
        "Pilar ERP", "Pilar Metas", "Pilar Comp.", "% Duros",
        "Prom. (1-5)", "% Cumplimiento", "Semáforo",
    ]
    rk_cols = [2, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13]
    ws_res.merge_cells(start_row=rr, start_column=4, end_row=rr, end_column=5)
    for col_i, ht in zip(rk_cols, rk_hdrs):
        c = ws_res.cell(rr, col_i, ht)
        c.fill = fill_slate
        c.font = f_hdr_w
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for ci in range(2, 14):
        ws_res.cell(rr, ci).border = border_all
    rr += 1

    for row_rk in tablero_data.get("ranking") or []:
        ws_res.merge_cells(start_row=rr, start_column=4, end_row=rr, end_column=5)
        cob = row_rk.get("cobertura_puestos") or {}
        p_txts = []
        for pd in row_rk.get("puestos_asignados") or []:
            if pd.get("estado") == "EVALUADO":
                p_txts.append(f"● {pd.get('puesto_nombre')}: {float(pd.get('porcentaje_cumplimiento') or 0):.1f}% ({float(pd.get('promedio_global') or 0):.2f}/5)")
            else:
                p_txts.append(f"○ {pd.get('puesto_nombre')}: Pendiente")
        ws_res.cell(rr, 2, int(row_rk.get("posicion") or 0)).alignment = Alignment(horizontal="center")
        ws_res.cell(rr, 3, str(row_rk.get("nombre") or "")).font = f_bold
        ws_res.cell(rr, 4, " | ".join(p_txts) or "Sin puestos asignados").alignment = Alignment(wrap_text=True)
        ws_res.cell(rr, 6, f"{int(cob.get('evaluados') or 0)}/{int(cob.get('asignados') or 0)}").alignment = Alignment(horizontal="center")
        for col_idx, val_p in (
            (7, row_rk.get("score_erp")),
            (8, row_rk.get("score_numerico")),
            (9, row_rk.get("score_comp")),
        ):
            cell_p = ws_res.cell(rr, col_idx, (float(val_p) / 100.0) if val_p is not None else "—")
            if val_p is not None:
                cell_p.number_format = "0.0%"
            cell_p.alignment = Alignment(horizontal="center")
        c_duros = ws_res.cell(rr, 10, float(row_rk.get("porcentaje_datos_duros") or 0.0) / 100.0)
        c_duros.number_format = "0.0%"
        c_duros.alignment = Alignment(horizontal="center")

        c_pc = ws_res.cell(rr, 11, float(row_rk.get("promedio_consolidado") or 0.0))
        c_pc.number_format = "0.00"
        c_cc = ws_res.cell(rr, 12, float(row_rk.get("cumplimiento_consolidado") or 0.0) / 100.0)
        c_cc.number_format = "0.0%"
        sem_c = str(row_rk.get("semaforo_consolidado") or "SIN_DATOS")
        ws_res.cell(rr, 13, sem_c).alignment = Alignment(horizontal="center")
        for ci in range(2, 14):
            ws_res.cell(rr, ci).border = border_all
        rr += 1

    col_w_res = {"B": 7, "C": 28, "D": 24, "E": 20, "F": 12, "G": 13, "H": 13, "I": 13, "J": 13, "K": 13, "L": 15, "M": 15}
    for letter, w_v in col_w_res.items():
        ws_res.column_dimensions[letter].width = w_v

    # Hoja dedicada: Evidencia Verificable, Real vs. Meta y Anexo Telemetría ERP
    ws_ev = wb.create_sheet(title="Evidencia y Telemetria ERP")
    ws_ev.views.sheetView[0].showGridLines = True
    ws_ev.merge_cells("B2:K2")
    ws_ev["B2"] = f"Auditoría Caja de Cristal — Evidencias, Metas Real vs. Meta y Telemetría ERP ({periodo_label})"
    ws_ev["B2"].font = f_title
    ws_ev["B2"].fill = fill_crimson
    ws_ev["B2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_ev.row_dimensions[2].height = 24

    ev_hdrs = [
        "Colaborador", "Puesto", "Periodo", "Pilar / Fuente",
        "Indicador / Criterio", "Real", "Meta", "% Cumpl.",
        "Evidencia / Folios Auditables", "Plan de Acción",
    ]
    for ci, h_txt in enumerate(ev_hdrs, 2):
        ch = ws_ev.cell(4, ci, h_txt)
        ch.fill = fill_navy
        ch.font = f_hdr_w
        ch.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ch.border = border_all
    ws_ev.row_dimensions[4].height = 24

    r_ev = 5
    for ev in evaluaciones or []:
        col_nom = str(ev.get("colaborador_nombre") or ev.get("nombre") or "—")
        p_nom = str(ev.get("puesto_nombre") or "—")
        per_ev = str(ev.get("periodo") or "")
        plan_ev = str(ev.get("plan_accion") or ev.get("observaciones") or "")
        pil_obj = ev.get("pilares") if isinstance(ev.get("pilares"), dict) else {}
        if not pil_obj and isinstance(ev.get("pilares_json"), str) and ev["pilares_json"].strip().startswith("{"):
            try:
                pil_obj = json.loads(ev["pilares_json"])
            except Exception:
                pil_obj = {}

        for ind in (pil_obj.get("erp_indicadores") or []):
            cum = [str(x.get("folio") or "") for x in (ind.get("cumplidos") or []) if x.get("folio")]
            inc = [str(x.get("folio") or "") for x in (ind.get("incumplidos") or []) if x.get("folio")]
            exc = [str(x.get("folio") or "") for x in (ind.get("excepciones") or []) if x.get("folio")]
            fol_res = f"OK({len(cum)}): {', '.join(cum[:6])} | Inc({len(inc)}): {', '.join(inc[:6])} | Exc({len(exc)})"
            real_s = f"{ind.get('numerador', 0)}/{ind.get('denominador', 0)}"
            pct_s = f"{float(ind['porcentaje']):.1f}%" if ind.get("porcentaje") is not None else "Sin muestra"
            vals_ev = [
                col_nom, p_nom, per_ev, "AUTO_ERP",
                str(ind.get("nombre") or ind.get("clave") or ""),
                real_s, f"{float(ind.get('meta') or 95.0):g}%", pct_s, fol_res, plan_ev,
            ]
            for ci, v in enumerate(vals_ev, 2):
                cell_v = ws_ev.cell(r_ev, ci, v)
                cell_v.font = f_norm
                cell_v.alignment = Alignment(horizontal="center" if ci in (4, 7, 8, 9) else "left", vertical="top", wrap_text=True)
                cell_v.border = border_all
            ws_ev.row_dimensions[r_ev].height = 28
            r_ev += 1

        for det in ev.get("detalles") or []:
            evid_s = str(det.get("evidencia_texto") or det.get("comentario") or "").strip()
            tm_d = str(det.get("fuente_datos") or det.get("tipo_medicion") or "EVALUACION_NR")
            if not evid_s and det.get("valor_real") is None:
                continue
            r_val = f"{float(det['valor_real']):g}" if det.get("valor_real") is not None else (
                f"{float(det['valor_numerico']):g}" if det.get("valor_numerico") is not None else "N/A"
            )
            m_val = f"{float(det['valor_meta']):g}" if det.get("valor_meta") is not None else f"NR {float(det.get('nivel_requerido_snap') or 4.0):g}"
            pct_d = f"{float(det['porcentaje_equivalente']):.1f}%" if det.get("porcentaje_equivalente") is not None else "N/A"
            vals_d = [
                col_nom, p_nom, per_ev, tm_d,
                str(det.get("criterio_nombre") or ""),
                r_val, m_val, pct_d, evid_s or "Sin observación", plan_ev,
            ]
            for ci, v in enumerate(vals_d, 2):
                cell_v = ws_ev.cell(r_ev, ci, v)
                cell_v.font = f_norm
                cell_v.alignment = Alignment(horizontal="center" if ci in (4, 7, 8, 9) else "left", vertical="top", wrap_text=True)
                cell_v.border = border_all
            ws_ev.row_dimensions[r_ev].height = 26
            r_ev += 1

    for col_l, wv in (("B", 24), ("C", 22), ("D", 10), ("E", 16), ("F", 30), ("G", 11), ("H", 11), ("I", 12), ("J", 42), ("K", 30)):
        ws_ev.column_dimensions[col_l].width = wv

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def generar_pdf_kpi_matriz(
    tablero_data: Mapping[str, Any],
    evaluaciones: Sequence[Mapping[str, Any]],
    periodo_label: str = "Todos los periodos",
    filtro_label: str = "Todos los puestos",
) -> bytes:
    """Genera PDF ejecutivo multipágina ReportLab con desglose Multi-Puesto y Multi-Rama."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title="Reporte Ejecutivo KPI Global Multi-Puesto — Básculas PESA",
    )
    styles = getSampleStyleSheet()
    st_cell = ParagraphStyle("mcell", parent=styles["Normal"], fontSize=8, leading=10, textColor=_TEXT_DARK)
    st_cell_b = ParagraphStyle("mcellb", parent=st_cell, fontName="Helvetica-Bold")
    st_sec = ParagraphStyle("msec", parent=styles["Heading3"], fontSize=10, textColor=_TEXT_DARK, spaceBefore=6, spaceAfter=4)
    st_small = ParagraphStyle("msmall", parent=styles["Normal"], fontSize=7.5, leading=9.5, textColor=_TEXT_MUTED)

    fecha_gen = ahora_mexico_naive().strftime("%Y-%m-%d %H:%M")
    story: List[Any] = [
        _build_header_table(
            "REPORTE EJECUTIVO — KPI GLOBAL MULTI-PUESTO",
            f"Periodo: {_html.escape(periodo_label)}  ·  Filtro: {_html.escape(filtro_label)}  ·  Generado: {fecha_gen}",
            styles,
        ),
        Spacer(1, 8),
    ]

    kpis = tablero_data.get("kpis") or {}
    prom_cump = float(kpis.get("promedio_cumplimiento") or 0.0)
    prom_esc = float(kpis.get("promedio_escala") or 0.0)
    erp_prom = kpis.get("cumplimiento_erp_promedio")
    obj_idx = float(kpis.get("indice_objetividad") or 0.0)
    mejor = (kpis.get("mejor_desempeno") or {}).get("texto") or "Sin evaluaciones"
    cob = kpis.get("cobertura_puestos") or {}
    dist = kpis.get("semaforo_global") or {}

    erp_txt = f"{float(erp_prom):.1f}%" if erp_prom is not None else "—"
    cards = Table(
        [
            [
                Paragraph("<b>CUMPLIMIENTO EQUIPO</b>", st_small),
                Paragraph("<b>DATOS DUROS ERP</b>", st_small),
                Paragraph("<b>ÍNDICE OBJETIVIDAD</b>", st_small),
                Paragraph("<b>COBERTURA &amp; SEMÁFORO</b>", st_small),
            ],
            [
                Paragraph(f"<font size='13'><b>{prom_cump:.1f}%</b></font><br/><font size='7'>Prom. {prom_esc:.2f}/5 · Líder: {_html.escape(str(mejor)[:26])}</font>", st_cell_b),
                Paragraph(f"<font size='13'><b>{erp_txt}</b></font><br/><font size='7'>Telemetría automática PostgreSQL</font>", st_cell_b),
                Paragraph(
                    f"<font size='13'><b>{obj_idx:.1f}%</b></font><br/>"
                    f"<font size='7'>Peso en ERP + Metas verificables</font>",
                    st_cell,
                ),
                Paragraph(
                    f"<font size='11'><b>{int(cob.get('evaluados') or 0)}/{int(cob.get('asignados') or 0)} puestos</b></font><br/>"
                    f"<font color='#15803D'><b>V:{int(dist.get('verde') or 0)}</b></font> · "
                    f"<font color='#B45309'><b>A:{int(dist.get('amarillo') or 0)}</b></font> · "
                    f"<font color='#C8102E'><b>R:{int(dist.get('rojo') or 0)}</b></font>",
                    st_cell,
                ),
            ],
        ],
        colWidths=[50 * mm, 42 * mm, 42 * mm, 48 * mm],
    )
    cards.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _BG_SOFT),
                ("BOX", (0, 0), (-1, -1), 0.6, _BORDER_GRAY),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, _BORDER_GRAY),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(cards)
    story.append(Spacer(1, 8))

    story.append(Paragraph("1. Clasificación Consolidada Multi-Puesto (3 Pilares)", st_sec))
    ranking = tablero_data.get("ranking") or []
    if ranking:
        rows_rk = [
            [
                Paragraph("<b>#</b>", st_cell_b),
                Paragraph("<b>Colaborador</b>", st_cell_b),
                Paragraph("<b>Puestos Asignados</b>", st_cell_b),
                Paragraph("<b>ERP</b>", st_cell_b),
                Paragraph("<b>Metas</b>", st_cell_b),
                Paragraph("<b>Comp.</b>", st_cell_b),
                Paragraph("<b>Duros</b>", st_cell_b),
                Paragraph("<b>Cumpl.</b>", st_cell_b),
                Paragraph("<b>Estado</b>", st_cell_b),
            ]
        ]
        for r in ranking:
            p_chips = []
            for pd in r.get("puestos_asignados") or []:
                nm = _html.escape(str(pd.get("puesto_nombre") or ""))
                if pd.get("estado") == "EVALUADO":
                    p_chips.append(f"• {nm} ({float(pd.get('porcentaje_cumplimiento') or 0):.1f}%)")
                else:
                    p_chips.append(f"◦ {nm} (Pend.)")
            sem = str(r.get("semaforo_consolidado") or "SIN_DATOS")
            erp_v = f"{float(r['score_erp']):.1f}%" if r.get("score_erp") is not None else "—"
            num_v = f"{float(r['score_numerico']):.1f}%" if r.get("score_numerico") is not None else "—"
            cmp_v = f"{float(r['score_comp']):.1f}%" if r.get("score_comp") is not None else "—"
            dur_v = f"{float(r.get('porcentaje_datos_duros') or 0):.0f}%"
            rows_rk.append([
                Paragraph(str(r.get("posicion") or ""), st_cell),
                Paragraph(f"<b>{_html.escape(str(r.get('nombre') or ''))}</b>", st_cell),
                Paragraph("<br/>".join(p_chips) or "Sin puestos", st_cell),
                Paragraph(erp_v, st_cell),
                Paragraph(num_v, st_cell),
                Paragraph(cmp_v, st_cell),
                Paragraph(dur_v, st_cell),
                Paragraph(f"<b>{float(r.get('cumplimiento_consolidado') or 0):.1f}%</b>", st_cell),
                Paragraph(f"<b>{sem}</b>", ParagraphStyle("s_c", parent=st_cell, textColor=_semaforo_color(sem))),
            ])
        trk = Table(rows_rk, colWidths=[7 * mm, 38 * mm, 46 * mm, 14 * mm, 14 * mm, 14 * mm, 13 * mm, 16 * mm, 20 * mm], repeatRows=1)
        trk.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.6, _BORDER_GRAY),
                    ("LINEBELOW", (0, 0), (-1, 0), 1.0, _TEXT_DARK),
                    ("INNERGRID", (0, 0), (-1, -1), 0.35, _BORDER_GRAY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(trk)
    else:
        story.append(Paragraph("No hay colaboradores ni evaluaciones en el filtro actual.", st_small))

    # Fichas por colaborador con desglose de 3 pilares, evidencia y anexo ERP
    evals_personas = [r for r in ranking if (r.get("cobertura_puestos") or {}).get("evaluados", 0) > 0]
    for person in evals_personas:
        story.append(PageBreak())
        rcob = person.get("cobertura_puestos") or {}
        story.append(
            _build_header_table(
                f"FICHA MULTI-PUESTO 3 PILARES — {_html.escape(str(person.get('nombre') or ''))}",
                f"Cobertura: {rcob.get('evaluados', 0)}/{rcob.get('asignados', 0)} · Consolidado: {float(person.get('cumplimiento_consolidado') or 0):.1f}% · Datos Duros: {float(person.get('porcentaje_datos_duros') or 0):.0f}% · Periodo: {_html.escape(periodo_label)}",
                styles,
            )
        )
        story.append(Spacer(1, 6))

        for pd in person.get("puestos_asignados") or []:
            p_nom = _html.escape(str(pd.get("puesto_nombre") or ""))
            if pd.get("estado") != "EVALUADO":
                story.append(Paragraph(f"<b>{p_nom}</b> — Pendiente de evaluación en este periodo.", st_small))
                story.append(Spacer(1, 4))
                continue
            s_erp_p = f"{float(pd['score_erp']):.1f}%" if pd.get("score_erp") is not None else "N/A"
            s_num_p = f"{float(pd['score_numerico']):.1f}%" if pd.get("score_numerico") is not None else "N/A"
            s_cmp_p = f"{float(pd['score_comp']):.1f}%" if pd.get("score_comp") is not None else "N/A"
            story.append(
                Paragraph(
                    f"<b>Puesto: {p_nom}</b> ({_html.escape(str(pd.get('area') or ''))})  ·  "
                    f"Cumplimiento: <b>{float(pd.get('porcentaje_cumplimiento') or 0):.1f}%</b> ({float(pd.get('promedio_global') or 0):.2f}/5)  ·  "
                    f"ERP: <b>{s_erp_p}</b> · Metas: <b>{s_num_p}</b> · Comp: <b>{s_cmp_p}</b>  ·  "
                    f"Datos Duros: <b>{float(pd.get('porcentaje_datos_duros') or 0):.0f}%</b>",
                    st_cell,
                )
            )
            story.append(Spacer(1, 3))
            rows_rm = [
                [
                    Paragraph("<b>Rama Evaluada</b>", st_cell_b),
                    Paragraph("<b>Criterios</b>", st_cell_b),
                    Paragraph("<b>Prom. (1-5)</b>", st_cell_b),
                    Paragraph("<b>NR Esperado</b>", st_cell_b),
                    Paragraph("<b>% Cumpl.</b>", st_cell_b),
                    Paragraph("<b>Brechas (&lt; NR)</b>", st_cell_b),
                ]
            ]
            for rm in pd.get("ramas_desglose") or []:
                brechas = rm.get("brechas") or []
                b_txt = ", ".join(f"{_html.escape(str(b.get('nombre') or ''))} ({b.get('valor')}/{b.get('nivel_requerido')})" for b in brechas) or "Sin brechas"
                rows_rm.append([
                    Paragraph(_html.escape(str(rm.get("nombre") or "")), st_cell),
                    Paragraph(f"{int(rm.get('evaluados') or 0)}/{int(rm.get('total_criterios') or 0)}", st_cell),
                    Paragraph(f"<b>{float(rm.get('promedio') or 0):.2f}</b>", st_cell),
                    Paragraph(f"{float(rm.get('nr_promedio') or 4):.2f}", st_cell),
                    Paragraph(f"<b>{float(rm.get('porcentaje') or 0):.1f}%</b>", st_cell),
                    Paragraph(b_txt, st_cell),
                ])
            trm = Table(rows_rm, colWidths=[42 * mm, 16 * mm, 18 * mm, 18 * mm, 18 * mm, 70 * mm], repeatRows=1)
            trm.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                        ("BOX", (0, 0), (-1, -1), 0.5, _BORDER_GRAY),
                        ("INNERGRID", (0, 0), (-1, -1), 0.35, _BORDER_GRAY),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ]
                )
            )
            story.append(trm)

            # Evidencias capturadas (Real vs. Meta y Competencias)
            evid_rows = []
            for det in pd.get("detalles_criterios") or []:
                ev_t = str(det.get("evidencia_texto") or det.get("comentario") or "").strip()
                if ev_t or det.get("valor_real") is not None:
                    r_s = f"{float(det['valor_real']):g}" if det.get("valor_real") is not None else (
                        f"{float(det['valor_numerico']):g}" if det.get("valor_numerico") is not None else "N/A"
                    )
                    m_s = f"{float(det['valor_meta']):g}" if det.get("valor_meta") is not None else f"NR {float(det.get('nivel_requerido_snap') or 4.0):g}"
                    pct_s = f"{float(det['porcentaje_equivalente']):.1f}%" if det.get("porcentaje_equivalente") is not None else "—"
                    evid_rows.append([
                        Paragraph(_html.escape(str(det.get("criterio_nombre") or "")), st_cell),
                        Paragraph(f"{r_s} / {m_s}", st_cell),
                        Paragraph(pct_s, st_cell),
                        Paragraph(_html.escape(ev_t or "—"), st_cell),
                    ])
            if evid_rows:
                story.append(Spacer(1, 3))
                t_ev = Table(
                    [[
                        Paragraph("<b>Indicador / Competencia</b>", st_cell_b),
                        Paragraph("<b>Real / Meta</b>", st_cell_b),
                        Paragraph("<b>%</b>", st_cell_b),
                        Paragraph("<b>Evidencia Verificable</b>", st_cell_b),
                    ]] + evid_rows[:18],
                    colWidths=[52 * mm, 24 * mm, 16 * mm, 90 * mm],
                    repeatRows=1,
                )
                t_ev.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.45, _BORDER_GRAY),
                    ("INNERGRID", (0, 0), (-1, -1), 0.3, _BORDER_GRAY),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]))
                story.append(t_ev)

            # Anexo ERP auditable del snapshot
            pil_d = pd.get("pilares") or {}
            erp_inds = pil_d.get("erp_indicadores") or []
            if erp_inds:
                story.append(Spacer(1, 3))
                erp_tbl_rows = [[
                    Paragraph("<b>Telemetría ERP (Caja de Cristal)</b>", st_cell_b),
                    Paragraph("<b>Muestra</b>", st_cell_b),
                    Paragraph("<b>Meta</b>", st_cell_b),
                    Paragraph("<b>%</b>", st_cell_b),
                    Paragraph("<b>Folios Auditados</b>", st_cell_b),
                ]]
                for ind in erp_inds:
                    cum = [str(x.get("folio") or "") for x in (ind.get("cumplidos") or []) if x.get("folio")]
                    inc = [str(x.get("folio") or "") for x in (ind.get("incumplidos") or []) if x.get("folio")]
                    exc = [str(x.get("folio") or "") for x in (ind.get("excepciones") or []) if x.get("folio")]
                    fol_s = f"OK({len(cum)}): {', '.join(cum[:4])} · Inc({len(inc)}): {', '.join(inc[:4])}"
                    if exc:
                        fol_s += f" · Exc({len(exc)})"
                    pct_i = f"{float(ind['porcentaje']):.1f}%" if ind.get("porcentaje") is not None else "Sin muestra"
                    erp_tbl_rows.append([
                        Paragraph(_html.escape(str(ind.get("nombre") or ind.get("clave") or "")), st_cell),
                        Paragraph(f"{int(ind.get('numerador') or 0)}/{int(ind.get('denominador') or 0)}", st_cell),
                        Paragraph(f"{float(ind.get('meta') or 95):.0f}%", st_cell),
                        Paragraph(f"<b>{pct_i}</b>", st_cell),
                        Paragraph(_html.escape(fol_s), st_cell),
                    ])
                t_erp = Table(erp_tbl_rows, colWidths=[50 * mm, 16 * mm, 14 * mm, 18 * mm, 84 * mm], repeatRows=1)
                t_erp.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.45, _BORDER_GRAY),
                    ("INNERGRID", (0, 0), (-1, -1), 0.3, _BORDER_GRAY),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]))
                story.append(t_erp)

            plan_txt = str(pd.get("plan_accion") or pd.get("observaciones") or "").strip()
            if plan_txt:
                story.append(Spacer(1, 3))
                story.append(Paragraph(f"<b>Plan de Acción / Acuerdos:</b> {_html.escape(plan_txt)}", st_small))
            story.append(Spacer(1, 6))

    doc.build(story)
    return buf.getvalue()
