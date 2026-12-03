# -*- coding: utf-8 -*-
"""
kpi_global_pdf.py — Exportador Ejecutivo ReportLab (PDF) y openpyxl (Excel)
para el módulo `KPI Global` (Cero dependencia de Matplotlib).
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any, Dict, List

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from services.kpi_global_service import ahora_mexico_naive


_BRAND_RED = colors.HexColor("#C8102E")
_TEXT_DARK = colors.HexColor("#1D1D1F")
_TEXT_MUTED = colors.HexColor("#6E6E73")
_BORDER_GRAY = colors.HexColor("#D2D2D7")
_BG_SOFT = colors.HexColor("#F5F5F7")
_BG_HEADER = colors.HexColor("#1D1D1F")
_COL_VERDE = colors.HexColor("#15803D")
_COL_AMARILLO = colors.HexColor("#B45309")
_COL_ROJO = colors.HexColor("#C8102E")


def _semaforo_color(sem: str):
    s = str(sem or "").upper()
    if s == "VERDE":
        return _COL_VERDE
    if s == "AMARILLO":
        return _COL_AMARILLO
    if s == "ROJO":
        return _COL_ROJO
    return _TEXT_MUTED


def _find_logo_path() -> str:
    base_dir = Path(__file__).resolve().parent
    candidates = [
        base_dir / "Img" / "logo_pesa.png",
        base_dir / "assets" / "logo_pesa.png",
        base_dir.parent / "Img" / "logo_pesa.png",
    ]
    for p in candidates:
        if p.exists() and p.is_file():
            return str(p)
    return ""


def _build_header_table(titulo: str, subtitulo: str, styles) -> Table:
    logo_path = _find_logo_path()
    logo_cell: Any = ""
    if logo_path and os.path.exists(logo_path):
        try:
            logo_cell = Image(logo_path, width=28 * mm, height=12 * mm, kind="proportional")
        except Exception:
            logo_cell = Paragraph("<b>BÁSCULAS PESA</b>", styles["Normal"])
    else:
        logo_cell = Paragraph("<b>BÁSCULAS PESA</b>", styles["Normal"])

    p_title = Paragraph(
        f"<font size='12'><b>PESAJE SISTEMAS Y AUTOMATIZACIÓN</b></font><br/>"
        f"<font size='9.5' color='#C8102E'><b>{titulo}</b></font><br/>"
        f"<font size='8' color='#6E6E73'>{subtitulo}</font>",
        styles["Normal"],
    )
    tbl = Table([[logo_cell, p_title]], colWidths=[34 * mm, 146 * mm])
    tbl.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, -1), 1.5, _BRAND_RED),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return tbl


def generar_pdf_kpi_global(
    resumen: Dict[str, Any],
    evaluaciones: List[Dict[str, Any]],
    periodo_label: str = "Todos los periodos",
    area_label: str = "Todas las áreas",
) -> bytes:
    """Genera PDF ejecutivo multipágina con ReportLab: Resumen + Ranking + Fichas Individuales."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title="Reporte Ejecutivo KPI Global — Pesaje Sistemas y Automatización",
    )
    base_styles = getSampleStyleSheet()
    st_cell = ParagraphStyle("cell", parent=base_styles["Normal"], fontSize=8, leading=10, textColor=_TEXT_DARK)
    st_cell_b = ParagraphStyle("cell_b", parent=st_cell, fontName="Helvetica-Bold")
    st_sec = ParagraphStyle(
        "sec", parent=base_styles["Heading3"], fontSize=10, textColor=_TEXT_DARK, spaceBefore=6, spaceAfter=4
    )
    st_small = ParagraphStyle("small", parent=base_styles["Normal"], fontSize=7.5, leading=9.5, textColor=_TEXT_MUTED)

    fecha_gen = ahora_mexico_naive().strftime("%Y-%m-%d %H:%M")
    story: List[Any] = [
        _build_header_table(
            "REPORTE EJECUTIVO — KPI GLOBAL DEL PERSONAL",
            f"Periodo: {periodo_label}  ·  Área: {area_label}  ·  Generado: {fecha_gen}",
            base_styles,
        ),
        Spacer(1, 8),
    ]

    # Tarjetas KPI resumen
    prom_eq = float(resumen.get("promedio_equipo") or 0.0)
    mejor = (resumen.get("mejor_desempeno") or {}).get("texto") or "—"
    p_eval = int(resumen.get("personal_evaluado") or 0)
    p_tot = int(resumen.get("total_personal_activo") or p_eval)
    t_evals = int(resumen.get("total_evaluaciones") or 0)
    dist = resumen.get("distribucion_semaforo") or {}

    kpi_cards = Table(
        [
            [
                Paragraph("<b>PROMEDIO DEL EQUIPO</b>", st_small),
                Paragraph("<b>MEJOR DESEMPEÑO</b>", st_small),
                Paragraph("<b>PERSONAL EVALUADO</b>", st_small),
                Paragraph("<b>SEMÁFORO GLOBAL</b>", st_small),
            ],
            [
                Paragraph(f"<font size='13'><b>{prom_eq:.2f}%</b></font>", st_cell_b),
                Paragraph(f"<font size='9'><b>{mejor}</b></font>", st_cell_b),
                Paragraph(f"<font size='12'><b>{p_eval} / {p_tot}</b></font><br/><font size='7'>{t_evals} evaluaciones</font>", st_cell),
                Paragraph(
                    f"<font color='#15803D'><b>Verde: {int(dist.get('verde', 0))}</b></font>  ·  "
                    f"<font color='#B45309'><b>Amarillo: {int(dist.get('amarillo', 0))}</b></font>  ·  "
                    f"<font color='#C8102E'><b>Rojo: {int(dist.get('rojo', 0))}</b></font>",
                    st_cell,
                ),
            ],
        ],
        colWidths=[35 * mm, 63 * mm, 37 * mm, 45 * mm],
    )
    kpi_cards.setStyle(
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
    story.append(kpi_cards)
    story.append(Spacer(1, 8))

    # Ranking Global
    story.append(Paragraph("1. Clasificación General de Colaboradores", st_sec))
    ranking = resumen.get("ranking") or []
    if ranking:
        rows_rk = [
            [
                Paragraph("<b>#</b>", st_cell_b),
                Paragraph("<b>Colaborador</b>", st_cell_b),
                Paragraph("<b>Puesto / Área</b>", st_cell_b),
                Paragraph("<b>Calif.</b>", st_cell_b),
                Paragraph("<b>Evals.</b>", st_cell_b),
                Paragraph("<b>Semáforo</b>", st_cell_b),
                Paragraph("<b>% Calidad PDF</b>", st_cell_b),
            ]
        ]
        for r in ranking:
            sem = str(r.get("semaforo") or "ROJO")
            pdf_pct = r.get("calidad_pdf_pct")
            pdf_txt = f"{float(pdf_pct):.1f}%" if pdf_pct is not None else "—"
            rows_rk.append(
                [
                    Paragraph(str(r.get("posicion") or ""), st_cell),
                    Paragraph(f"<b>{r.get('nombre_completo','')}</b>", st_cell),
                    Paragraph(f"{r.get('puesto','')} · {r.get('area','')}", st_cell),
                    Paragraph(f"<b>{float(r.get('calificacion') or 0.0):.2f}%</b>", st_cell),
                    Paragraph(str(int(r.get("total_evaluaciones") or 0)), st_cell),
                    Paragraph(f"<b>{sem}</b>", ParagraphStyle("sem", parent=st_cell, textColor=_semaforo_color(sem))),
                    Paragraph(pdf_txt, st_cell),
                ]
            )
        t_rk = Table(rows_rk, colWidths=[9 * mm, 52 * mm, 45 * mm, 18 * mm, 14 * mm, 21 * mm, 21 * mm], repeatRows=1)
        t_rk.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.6, _BORDER_GRAY),
                    ("LINEBELOW", (0, 0), (-1, 0), 1.0, _TEXT_DARK),
                    ("INNERGRID", (0, 0), (-1, -1), 0.35, _BORDER_GRAY),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(t_rk)
    else:
        story.append(Paragraph("Sin evaluaciones registradas en el periodo seleccionado.", st_small))

    # Faltas más frecuentes
    faltas = resumen.get("faltas_frecuentes") or []
    if faltas:
        story.append(Spacer(1, 8))
        story.append(Paragraph("2. Incidencias / Penalizaciones Más Frecuentes", st_sec))
        rows_f = [[Paragraph("<b>Criterio / Falta</b>", st_cell_b), Paragraph("<b>Incidencias</b>", st_cell_b), Paragraph("<b>Descuento Total</b>", st_cell_b)]]
        for f in faltas:
            rows_f.append(
                [
                    Paragraph(str(f.get("criterio_nombre") or ""), st_cell),
                    Paragraph(str(int(f.get("veces") or 0)), st_cell),
                    Paragraph(f"-{float(f.get('descuento_acumulado') or 0.0):g} pts", st_cell),
                ]
            )
        t_f = Table(rows_f, colWidths=[120 * mm, 30 * mm, 30 * mm], repeatRows=1)
        t_f.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.5, _BORDER_GRAY),
                    ("INNERGRID", (0, 0), (-1, -1), 0.35, _BORDER_GRAY),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(t_f)

    # Fichas individuales por colaborador
    evals_by_emp: Dict[int, List[Dict[str, Any]]] = {}
    for ev in evaluaciones or []:
        eid = ev.get("empleado_id")
        if eid is not None:
            evals_by_emp.setdefault(int(eid), []).append(ev)

    for person in ranking:
        story.append(PageBreak())
        eid = int(person.get("empleado_id") or 0)
        sem = str(person.get("semaforo") or "ROJO")
        story.append(
            _build_header_table(
                f"FICHA INDIVIDUAL — {person.get('nombre_completo','')}",
                f"{person.get('puesto','')} · Área: {person.get('area','')} · Periodo: {periodo_label}",
                base_styles,
            )
        )
        story.append(Spacer(1, 6))
        story.append(
            Paragraph(
                f"Calificación Global Ponderada: <b>{float(person.get('calificacion') or 0.0):.2f}%</b>  ·  "
                f"Estado: <b>{sem}</b>  ·  Total evaluaciones: <b>{int(person.get('total_evaluaciones') or 0)}</b>",
                st_cell,
            )
        )
        story.append(Spacer(1, 6))

        story.append(Paragraph("Desglose por KPI", st_sec))
        rows_k = [
            [
                Paragraph("<b>Código</b>", st_cell_b),
                Paragraph("<b>KPI</b>", st_cell_b),
                Paragraph("<b>Peso</b>", st_cell_b),
                Paragraph("<b>Meta</b>", st_cell_b),
                Paragraph("<b>Evals.</b>", st_cell_b),
                Paragraph("<b>Promedio</b>", st_cell_b),
                Paragraph("<b>Estado</b>", st_cell_b),
            ]
        ]
        for cod, kd in (person.get("desglose_kpis") or {}).items():
            ksem = str(kd.get("semaforo") or "")
            rows_k.append(
                [
                    Paragraph(str(cod), st_cell),
                    Paragraph(str(kd.get("nombre") or cod), st_cell),
                    Paragraph(f"{float(kd.get('peso_porcentaje') or 0):g}%", st_cell),
                    Paragraph(f"{float(kd.get('meta_objetivo') or 0):g}%", st_cell),
                    Paragraph(str(int(kd.get("n") or 0)), st_cell),
                    Paragraph(f"<b>{float(kd.get('promedio') or 0):.2f}%</b>", st_cell),
                    Paragraph(f"<b>{ksem}</b>", ParagraphStyle("ksem", parent=st_cell, textColor=_semaforo_color(ksem))),
                ]
            )
        tk = Table(rows_k, colWidths=[22 * mm, 64 * mm, 16 * mm, 16 * mm, 16 * mm, 22 * mm, 24 * mm], repeatRows=1)
        tk.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), _BG_SOFT),
                    ("BOX", (0, 0), (-1, -1), 0.5, _BORDER_GRAY),
                    ("INNERGRID", (0, 0), (-1, -1), 0.35, _BORDER_GRAY),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(tk)
        story.append(Spacer(1, 8))

        emp_recs = evals_by_emp.get(eid, [])[:14]
        if emp_recs:
            story.append(Paragraph("Registros Recientes", st_sec))
            rows_r = [
                [
                    Paragraph("<b>Fecha</b>", st_cell_b),
                    Paragraph("<b>KPI</b>", st_cell_b),
                    Paragraph("<b>Referencia</b>", st_cell_b),
                    Paragraph("<b>Puntaje</b>", st_cell_b),
                    Paragraph("<b>Evaluador</b>", st_cell_b),
                    Paragraph("<b>Observaciones</b>", st_cell_b),
                ]
            ]
            for ev in emp_recs:
                rows_r.append(
                    [
                        Paragraph(str(ev.get("fecha_evento") or "")[:10], st_cell),
                        Paragraph(str(ev.get("kpi_codigo") or ev.get("kpi_nombre") or ""), st_cell),
                        Paragraph(str(ev.get("referencia_externa") or "—"), st_cell),
                        Paragraph(f"<b>{float(ev.get('puntaje_normalizado') or 0):.1f}%</b>", st_cell),
                        Paragraph(str(ev.get("evaluado_por_nombre") or "—"), st_cell),
                        Paragraph(str(ev.get("comentario") or "—"), st_cell),
                    ]
                )
            tr = Table(rows_r, colWidths=[21 * mm, 24 * mm, 25 * mm, 17 * mm, 33 * mm, 60 * mm], repeatRows=1)
            tr.setStyle(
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
            story.append(tr)

        story.append(Spacer(1, 18))
        firmas = Table(
            [
                [
                    Paragraph("_______________________________<br/><b>Colaborador Evaluado</b>", st_small),
                    Paragraph("_______________________________<br/><b>Supervisor / Gerencia Operativa</b>", st_small),
                ]
            ],
            colWidths=[90 * mm, 90 * mm],
        )
        firmas.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER")]))
        story.append(firmas)

    doc.build(story)
    return buf.getvalue()


def generar_excel_kpi_global(
    resumen: Dict[str, Any],
    evaluaciones: List[Dict[str, Any]],
    periodo_label: str = "Todos los periodos",
    area_label: str = "Todas las áreas",
) -> bytes:
    """Genera libro Excel (.xlsx) con Ranking, Historial de Evaluaciones y Faltas Frecuentes."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    hdr_fill = PatternFill(start_color="1D1D1F", end_color="1D1D1F", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True)

    # Hoja 1: Ranking Global
    ws_rk = wb.active
    ws_rk.title = "Ranking Global"
    ws_rk.append([f"KPI Global — Pesaje Sistemas y Automatización ({periodo_label} · {area_label})"])
    ws_rk.append([])
    headers_rk = ["Posición", "Código", "Colaborador", "Área", "Puesto", "Calificación (%)", "Semáforo", "Evaluaciones", "% Calidad PDF"]
    ws_rk.append(headers_rk)
    for cell in ws_rk[3]:
        cell.fill = hdr_fill
        cell.font = hdr_font
    for r in resumen.get("ranking") or []:
        ws_rk.append(
            [
                int(r.get("posicion") or 0),
                r.get("codigo_empleado") or "",
                r.get("nombre_completo") or "",
                r.get("area") or "",
                r.get("puesto") or "",
                float(r.get("calificacion") or 0.0),
                r.get("semaforo") or "",
                int(r.get("total_evaluaciones") or 0),
                r.get("calidad_pdf_pct") if r.get("calidad_pdf_pct") is not None else "",
            ]
        )

    # Hoja 2: Historial de Evaluaciones
    ws_ev = wb.create_sheet("Historial Evaluaciones")
    headers_ev = ["ID", "Fecha", "Periodo", "Área", "Colaborador", "KPI", "Referencia", "Puntaje (%)", "Evaluador", "Rol Evaluador", "Observaciones"]
    ws_ev.append(headers_ev)
    for cell in ws_ev[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
    for ev in evaluaciones or []:
        ws_ev.append(
            [
                ev.get("id") or "",
                str(ev.get("fecha_evento") or "")[:10],
                f"{int(ev.get('anio') or 0):04d}-{int(ev.get('mes') or 0):02d}",
                ev.get("area_nombre") or "",
                ev.get("empleado_nombre") or "",
                ev.get("kpi_nombre") or ev.get("kpi_codigo") or "",
                ev.get("referencia_externa") or "",
                float(ev.get("puntaje_normalizado") or 0.0),
                ev.get("evaluado_por_nombre") or "",
                ev.get("evaluado_por_rol") or "",
                ev.get("comentario") or "",
            ]
        )

    # Hoja 3: Faltas Frecuentes
    ws_fl = wb.create_sheet("Faltas Frecuentes")
    ws_fl.append(["Criterio / Falta", "Incidencias", "Descuento Acumulado (pts)"])
    for cell in ws_fl[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
    for f in resumen.get("faltas_frecuentes") or []:
        ws_fl.append(
            [
                f.get("criterio_nombre") or "",
                int(f.get("veces") or 0),
                float(f.get("descuento_acumulado") or 0.0),
            ]
        )

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
