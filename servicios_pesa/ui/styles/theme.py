"""
ui/styles/theme.py — Sistema de diseño QSS Dual (Claro / Oscuro) v4.1
Servicios PESA — Apple Minimalist Industrial Enterprise UI (macOS Sequoia)

Paleta Light:
  - Canvas:       #F5F5F7 | Superficies: #FFFFFF | Neutro/Hover: #F2F2F7
  - Bordes:       #E5E5EA / #D2D2D7 | Texto: #1D1D1F / #6E6E73 / #8E8E93
  - Acento:       #C8102E (hover #A60D26, pressed #880B20)

Paleta Dark (Apple Dark — Básculas PESA):
  - Canvas:       #121214
  - Superficie:   #1C1C1E (tarjetas, tablas, sidebar)
  - Elevado:      #2C2C2E (inputs, encabezados de tabla, badges neutros)
  - Hover:        #323236 (hover de filas / botones secundarios)
  - Bordes:       #38383A
  - Texto:        #F5F5F7 (primario) | #98989D (secundario) | #636366 (placeholder)
  - Acento botón: #C8102E (hover #A60D26) con texto #FFFFFF
  - Acento sobre oscuro (texto/borde/ícono activo): #F03E55
  - Puntos semánticos 6px: #30D158 (verde) | #FF9F0A (ámbar) | #FF453A (rojo)
"""
from __future__ import annotations

import sys
from pathlib import Path


def _icons_dir() -> Path:
    """Resuelve la carpeta de iconos SVG tanto en desarrollo como en PyInstaller (_internal)."""
    candidates = [
        Path(__file__).resolve().parent.parent / "assets" / "icons",
        Path(getattr(sys, "_MEIPASS", "")) / "ui" / "assets" / "icons",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _svg_url(filename: str) -> str:
    p = _icons_dir() / filename
    return p.as_posix()


LIGHT_COLORS: dict[str, str] = {
    "bg_primary":          "#F5F6F9",
    "bg_surface":          "#F8FAFC",
    "bg_card":             "#FFFFFF",
    "bg_input":            "#FFFFFF",
    "bg_elevated":         "#F8FAFC",
    "bg_hover":            "#F1F5F9",
    "table_header":        "#F8FAFC",

    "accent_primary":      "#C8102E",
    "accent_hover":        "#A60D26",
    "accent_pressed":      "#880B20",
    "accent_active":       "#C8102E",
    "accent_muted":        "#F1F5F9",
    "accent_border":       "#D1D5DB",
    "navy":                "#111827",
    "focus_blue":          "#C8102E",

    "text_primary":        "#111827",
    "text_secondary":      "#64748B",
    "text_muted":          "#94A3B8",
    "text_disabled":       "#94A3B8",
    "text_on_red":         "#FFFFFF",

    "border_default":      "#E6E8EF",
    "border_strong":       "#D1D5DB",
    "border_focus":        "#C8102E",
    "divider":             "#EEF2F6",

    "success":             "#16A34A",
    "success_bg":          "#F0FDF4",
    "warning":             "#D97706",
    "warning_bg":          "#FFFBEB",
    "error":               "#C8102E",
    "error_bg":            "#FFFFFF",
    "info":                "#111827",
    "info_bg":             "#F8FAFC",

    "estado_proceso":      "#111827",
    "estado_proceso_bg":   "#F1F5F9",
    "estado_cancelada":    "#64748B",
    "estado_cancelada_bg": "#F1F5F9",
    "estado_escaneada":    "#111827",
    "estado_escaneada_bg": "#F1F5F9",
    "estado_fisico":       "#111827",
    "estado_fisico_bg":    "#F1F5F9",
}

DARK_COLORS: dict[str, str] = {
    "bg_primary":          "#0E1117",
    "bg_surface":          "#1C2230",
    "bg_card":             "#151922",
    "bg_input":            "#1C2230",
    "bg_elevated":         "#1C2230",
    "bg_hover":            "#202736",
    "table_header":        "#1C2230",

    "accent_primary":      "#C8102E",
    "accent_hover":        "#A60D26",
    "accent_pressed":      "#880B20",
    "accent_active":       "#F43F5E",
    "accent_muted":        "#1C2230",
    "accent_border":       "#2E3648",
    "navy":                "#F3F4F6",
    "focus_blue":          "#F43F5E",

    "text_primary":        "#F3F4F6",
    "text_secondary":      "#9CA3AF",
    "text_muted":          "#6B7280",
    "text_disabled":       "#6B7280",
    "text_on_red":         "#FFFFFF",

    "border_default":      "#232938",
    "border_strong":       "#2E3648",
    "border_focus":        "#F43F5E",
    "divider":             "#232938",

    "success":             "#30D158",
    "success_bg":          "#123320",
    "warning":             "#FBBF24",
    "warning_bg":          "#3B2F13",
    "error":               "#F87171",
    "error_bg":            "#151922",
    "info":                "#F3F4F6",
    "info_bg":             "#1C2230",

    "estado_proceso":      "#F3F4F6",
    "estado_proceso_bg":   "#1C2230",
    "estado_cancelada":    "#9CA3AF",
    "estado_cancelada_bg": "#1C2230",
    "estado_escaneada":    "#F3F4F6",
    "estado_escaneada_bg": "#1C2230",
    "estado_fisico":       "#F3F4F6",
    "estado_fisico_bg":    "#1C2230",
}

# Diccionario mutable en vivo (actualizado por theme_manager al cambiar de modo)
COLORS: dict[str, str] = dict(LIGHT_COLORS)


def resolve_mode(modo: str) -> str:
    """Resuelve 'light' | 'dark' | 'system' al modo efectivo ('light' o 'dark')."""
    m = str(modo or "system").strip().lower()
    if m in ("dark", "oscuro"):
        return "dark"
    if m in ("light", "claro"):
        return "light"
    # Detectar tema del sistema
    try:
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtCore import Qt
        app = QApplication.instance()
        if app is not None:
            sh = app.styleHints()
            if hasattr(sh, "colorScheme") and hasattr(Qt, "ColorScheme"):
                cs = sh.colorScheme()
                if cs == Qt.ColorScheme.Dark:
                    return "dark"
                if cs == Qt.ColorScheme.Light:
                    return "light"
    except Exception:
        pass
    # Respaldo directo al Registro de Windows
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "dark" if int(val) == 0 else "light"
        except Exception:
            pass
    return "light"


def generate_stylesheet(modo: str = "light") -> str:
    """Genera la hoja QSS hermética Apple Minimalist para modo 'light', 'dark' o 'system'."""
    effective = resolve_mode(modo)
    is_dark = (effective == "dark")
    c = DARK_COLORS if is_dark else LIGHT_COLORS

    chevron_svg = _svg_url("chevron_down_dark.svg" if is_dark else "chevron_down.svg")
    arrow_up_svg = _svg_url("arrow_up_dark.svg" if is_dark else "arrow_up.svg")
    arrow_down_svg = _svg_url("arrow_down_dark.svg" if is_dark else "arrow_down.svg")
    check_white_svg = _svg_url("check_white.svg")

    canvas = c["bg_primary"]
    surface = c["bg_card"]
    elevated = c["bg_elevated"]
    hover = c["bg_hover"]
    pressed = "#272F40" if is_dark else "#E2E8F0"
    border = c["border_default"]
    border_strong = c["border_strong"]
    border_hover = "#4B5563" if is_dark else "#94A3B8"
    divider = c["divider"]
    text_primary = c["text_primary"]
    text_secondary = c["text_secondary"]
    text_muted = c["text_muted"]
    brand = c["accent_primary"]
    brand_hover = c["accent_hover"]
    brand_pressed = c["accent_pressed"]
    brand_active = c["accent_active"]
    table_hdr = c["table_header"]
    scroll_handle = "#374151" if is_dark else "#CBD5E1"
    scroll_hover = "#4B5563" if is_dark else "#94A3B8"
    disabled_bg = "#151922" if is_dark else "#F8FAFC"
    success_btn_bg = "#27272A" if is_dark else "#18181B"
    success_btn_hover = "#323238" if is_dark else "#27272A"
    dark_act_bg = "#27272A" if is_dark else "#18181B"
    dark_act_hover = "#323238" if is_dark else "#27272A"
    dark_act_pressed = "#3F3F46" if is_dark else "#09090B"
    dark_act_border = "#3F3F46" if is_dark else "#18181B"
    tooltip_bg = "#1C2230" if is_dark else "#111827"
    tooltip_border = "1px solid #2E3648" if is_dark else "none"

    # Tokens refinados Apple Dark / Light para tarjetas, opciones seleccionables, inputs y footers
    card_border = "#232938" if is_dark else "#E6E8EF"
    card_disabled_bg = "#12161E" if is_dark else "#F8FAFC"
    card_disabled_border = "#1F2533" if is_dark else "#E6E8EF"
    subcard_bg = "#1C2230" if is_dark else "#F8FAFC"
    subcard_border = "#2E3648" if is_dark else "#E6E8EF"
    equipocard_bg = "#1C2230" if is_dark else "#FFFFFF"
    opt_bg = "#1C2230" if is_dark else "#FFFFFF"
    opt_border = "#2E3648" if is_dark else "#E6E8EF"
    opt_hover_bg = "#202736" if is_dark else "#F8FAFC"
    opt_hover_border = "#4B5563" if is_dark else "#CBD5E1"
    opt_sel_bg = "#26161C" if is_dark else "#FFFFFF"
    opt_sel_hover_bg = "#2E1A22" if is_dark else "#FFF8F9"
    opt_sel_border = "#F43F5E" if is_dark else "#C8102E"
    opt_sel_title = "#FFFFFF" if is_dark else "#C8102E"
    opt_desc = "#9CA3AF" if is_dark else "#64748B"
    opt_sel_desc = "#D1D5DB" if is_dark else "#374151"
    opt_badge_bg = "#1E2533" if is_dark else "#F1F5F9"
    opt_badge_fg = "#CBD5E1" if is_dark else "#475569"
    opt_sel_badge_bg = "#3D1520" if is_dark else "#FEE2E2"
    opt_sel_badge_fg = "#FCA5A5" if is_dark else "#C8102E"
    opt_sel_badge_bd = "#7F1D1D" if is_dark else "#FECACA"
    field_label_fg = "#D1D5DB" if is_dark else "#64748B"
    input_border = "#2E3648" if is_dark else "#D1D5DB"
    sep_color = "#232938" if is_dark else "#EEF2F6"
    chip_bg = "#1C2230" if is_dark else "#F8FAFC"
    chip_border = "#2E3648" if is_dark else "#E2E8F0"
    chip_hover_bg = "#272F40" if is_dark else "#F1F5F9"
    cb_border = "#4B5563" if is_dark else "#CBD5E1"
    cb_disabled_border = "#232938" if is_dark else "#E6E8EF"
    patron_row_sel_bg = "#202736" if is_dark else "#F1F5F9"
    patron_row_sel_border = brand_active

    return f"""
/* ═══════════════════════════════════════════════════════════════════════════
   SERVICIOS PESA — QSS Global Apple Minimalist Industrial v4.2 ({effective.upper()})
   ═══════════════════════════════════════════════════════════════════════════ */

QMainWindow, QDialog {{
    background-color: {canvas};
    color: {text_primary};
    font-family: 'Segoe UI Variable', 'Segoe UI', 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    font-size: 13px;
}}

QWidget[canvas="true"] {{
    background-color: {canvas};
    color: {text_primary};
}}

/* Regla hermética absoluta: nunca heredar bordes ni fondos hacia QLabel */
QLabel {{
    border: none;
    background-color: transparent;
    color: {text_primary};
}}

/* ─── Tarjetas principales y sub-tarjetas (declarativas por propiedad Qt) ─── */
QFrame[card="true"], QFrame#section_card {{
    background-color: {surface};
    border: 1px solid {card_border};
    border-radius: 12px;
}}
QFrame[card="true"]:disabled, QFrame#section_card:disabled {{
    background-color: {card_disabled_bg};
    border: 1px solid {card_disabled_border};
}}
QFrame[subCard="true"] {{
    background-color: {subcard_bg};
    border: 1px solid {subcard_border};
    border-radius: 12px;
}}
QFrame[equipoCard="true"] {{
    background-color: {equipocard_bg};
    border: 1px solid {subcard_border};
    border-radius: 12px;
}}
QFrame[card="true"] > QLabel, QFrame#section_card > QLabel,
QFrame[subCard="true"] > QLabel, QFrame[equipoCard="true"] > QLabel {{
    border: none;
    background-color: transparent;
}}

/* ─── Tarjetas seleccionables (Modalidad / Tipo de Documento / Opciones) ─── */
QPushButton[cardOption="true"] {{
    background-color: {opt_bg};
    border: 1px solid {opt_border};
    border-radius: 14px;
    min-height: 88px;
    padding: 0px;
    text-align: left;
    color: {text_primary};
}}
QPushButton[cardOption="true"]:hover {{
    background-color: {opt_hover_bg};
    border-color: {opt_hover_border};
}}
QPushButton[cardOption="true"]:disabled {{
    background-color: {card_disabled_bg};
    border-color: {card_disabled_border};
}}
QPushButton[cardOption="true"][selected="true"] {{
    background-color: {opt_sel_bg};
    border: 2px solid {opt_sel_border};
    border-radius: 14px;
}}
QPushButton[cardOption="true"][selected="true"]:hover {{
    background-color: {opt_sel_hover_bg};
    border: 2px solid {opt_sel_border};
}}
QPushButton[cardOption="true"] QLabel {{
    border: none;
    background-color: transparent;
}}
QPushButton[cardOption="true"] QLabel[role="cardTitle"] {{
    font-size: 13px;
    font-weight: 700;
    color: {text_primary};
}}
QPushButton[cardOption="true"][selected="true"] QLabel[role="cardTitle"] {{
    color: {opt_sel_title};
}}
QPushButton[cardOption="true"] QLabel[role="cardDesc"] {{
    font-size: 11.5px;
    color: {opt_desc};
}}
QPushButton[cardOption="true"][selected="true"] QLabel[role="cardDesc"] {{
    color: {opt_sel_desc};
}}
QPushButton[cardOption="true"] QLabel#select_card_badge,
QPushButton[cardOption="true"] QLabel[role="cardBadge"] {{
    background-color: {opt_badge_bg};
    color: {opt_badge_fg};
    border: 1px solid {opt_border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}}
QPushButton[cardOption="true"][selected="true"] QLabel#select_card_badge,
QPushButton[cardOption="true"][selected="true"] QLabel[role="cardBadge"],
QLabel[role="cardBadge"][selected="true"] {{
    background-color: {opt_sel_badge_bg};
    color: {opt_sel_badge_fg};
    border: 1px solid {opt_sel_badge_bd};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}}

/* Tarjetas de opción en QFrame (ej. ModoFormatoDialog) */
QFrame[cardOption="true"] {{
    background-color: {opt_bg};
    border: 1px solid {opt_border};
    border-radius: 12px;
}}
QFrame[cardOption="true"]:hover {{
    background-color: {opt_hover_bg};
    border-color: {opt_hover_border};
}}
QFrame[cardOption="true"][selected="true"] {{
    background-color: {opt_sel_bg};
    border: 2px solid {opt_sel_border};
    border-radius: 12px;
}}
QFrame[cardOption="true"] QLabel {{
    border: none;
    background-color: transparent;
}}
QFrame[cardOption="true"] QLabel#card_tag {{
    background-color: {opt_badge_bg};
    color: {opt_badge_fg};
    border-radius: 6px;
    padding: 3px 8px;
    font-size: 10px;
    font-weight: 700;
}}
QFrame[cardOption="true"][selected="true"] QLabel#card_tag {{
    background-color: {brand};
    color: #FFFFFF;
}}

/* Tarjetas KPI seleccionables (Dashboard) */
QFrame[kpiCard="true"] {{
    background-color: {surface};
    border: 1px solid {card_border};
    border-radius: 12px;
}}
QFrame[kpiCard="true"]:hover {{
    background-color: {opt_hover_bg};
    border-color: {opt_hover_border};
}}
QFrame[kpiCard="true"][active="true"] {{
    background-color: {opt_sel_bg};
    border: 1.5px solid {opt_sel_border};
    border-radius: 12px;
}}
QFrame[kpiCard="true"] QLabel {{
    border: none;
    background-color: transparent;
}}
QFrame[kpiCard="true"] QLabel#kpi_value {{
    font-size: 28px;
    font-weight: 700;
    color: {text_primary};
    letter-spacing: -0.5px;
}}
QFrame[kpiCard="true"] QLabel#kpi_title {{
    font-size: 10.5px;
    font-weight: 700;
    color: {text_secondary};
    letter-spacing: 0.6px;
}}
QFrame[kpiCard="true"] QLabel#kpi_subtitle {{
    font-size: 11px;
    color: {text_secondary};
}}

/* Segmented Control y cabecera de panel de tabla (Dashboard) */
QFrame[segmented="true"] {{
    background-color: {elevated};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 2px;
}}
QPushButton[segmentBtn="true"] {{
    background-color: transparent;
    color: {text_secondary};
    border: none;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    padding: 0px 12px;
    min-height: 28px;
}}
QPushButton[segmentBtn="true"]:checked {{
    background-color: {brand};
    color: #FFFFFF;
    font-weight: 700;
}}
QPushButton[segmentBtn="true"]:hover:!checked {{
    background-color: {hover};
    color: {text_primary};
}}
QWidget[tableHeaderBar="true"] {{
    background-color: {surface};
    border-top-left-radius: 12px;
    border-top-right-radius: 12px;
    border-bottom: 1px solid {border};
}}
QTreeWidget[borderless="true"] {{
    background-color: {surface};
    border: none;
    border-radius: 0px 0px 12px 12px;
    font-size: 13px;
    color: {text_primary};
    outline: none;
    selection-background-color: {hover};
    selection-color: {text_primary};
}}
QTreeWidget[borderless="true"]::item {{
    padding: 4px 10px;
    border-bottom: 1px solid {divider};
    min-height: 50px;
    font-size: 12.5px;
    color: {text_primary};
}}
QTreeWidget[borderless="true"]::item:hover,
QTreeWidget[borderless="true"]::item:selected {{
    background-color: {hover};
    color: {text_primary};
}}
QPushButton[variant="tableBtn"] {{
    background-color: {elevated if is_dark else surface};
    color: {text_primary};
    border: 1px solid {border_strong};
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 600;
    padding: 0px 10px;
    min-height: 26px;
}}
QPushButton[variant="tableBtn"]:hover {{
    background-color: {hover};
    border-color: {border_hover};
}}
QPushButton[variant="tableBtn"]:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}
QPushButton#btn_action_capturar {{
    background-color: {dark_act_bg};
    color: #FFFFFF;
    border: 1px solid {dark_act_border};
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 700;
    padding: 0px 10px;
    min-height: 26px;
}}
QPushButton#btn_action_capturar:hover {{
    background-color: {dark_act_hover};
    border-color: {dark_act_border};
    color: #FFFFFF;
}}
QPushButton#btn_action_capturar:pressed {{
    background-color: {dark_act_pressed};
    border-color: {dark_act_pressed};
    color: #FFFFFF;
}}
QPushButton[variant="tableDanger"] {{
    background-color: {elevated if is_dark else surface};
    color: {brand_active};
    border: 1px solid {brand_active};
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 600;
    padding: 0px 10px;
    min-height: 26px;
}}
QPushButton[variant="tableDanger"]:hover {{
    background-color: {hover};
}}
QPushButton[variant="link"] {{
    background: transparent;
    color: {brand_active};
    border: none;
    font-size: 12.5px;
    font-weight: 600;
    padding: 0px 8px;
    min-height: 24px;
}}
QPushButton[variant="link"]:hover {{
    color: {brand_hover};
}}

/* ─── Cabecera superior y Sticky Footer ─────────────────────────────────── */
QWidget#content_header, QFrame#content_header {{
    background-color: {surface};
    border-bottom: 1px solid {card_border};
}}
QWidget#content_header QLabel {{
    border: none;
    background-color: transparent;
}}
QWidget[stickyFooter="true"], QFrame[stickyFooter="true"] {{
    background-color: {surface};
    border-top: 1px solid {card_border};
}}

/* ─── Roles tipográficos y divisores ────────────────────────────────────── */
QLabel[role="pageTitle"] {{
    font-size: 20px;
    font-weight: 700;
    color: {text_primary};
    letter-spacing: -0.3px;
    background: transparent;
    border: none;
}}
QLabel[role="sectionTitle"] {{
    font-size: 14px;
    font-weight: 700;
    color: {text_primary};
    background: transparent;
    border: none;
}}
QLabel[role="subSectionTitle"] {{
    font-size: 12.5px;
    font-weight: 700;
    color: {text_primary};
    background: transparent;
    border: none;
}}
QLabel[role="fieldLabel"] {{
    font-size: 11.5px;
    font-weight: 600;
    color: {field_label_fg};
    letter-spacing: 0.2px;
    background: transparent;
    border: none;
}}
QLabel[role="muted"] {{
    font-size: 12px;
    color: {text_secondary};
    background: transparent;
    border: none;
}}
QLabel[role="hint"] {{
    font-size: 10.5px;
    color: {text_secondary};
    background: transparent;
    border: none;
}}
QLabel[role="stepBadge"] {{
    background-color: {brand};
    color: #FFFFFF;
    border-radius: 13px;
    border: none;
    font-size: 12px;
    font-weight: 700;
}}
QLabel[role="equipoBadge"] {{
    background-color: {brand};
    color: #FFFFFF;
    border-radius: 11px;
    border: none;
    font-size: 11px;
    font-weight: 700;
}}
QLabel[role="errorText"] {{
    font-size: 12px;
    font-weight: 600;
    color: {brand_active};
    background: transparent;
    border: none;
}}
QLabel[role="successText"] {{
    font-size: 12px;
    font-weight: 600;
    color: {c["success"]};
    background: transparent;
    border: none;
}}
QLabel[role="warningText"] {{
    font-size: 12px;
    font-weight: 600;
    color: {c["warning"]};
    background: transparent;
    border: none;
}}
QLabel[role="chip"] {{
    background-color: {elevated};
    color: {text_primary};
    border: 1px solid {border};
    font-size: 10.5px;
    font-weight: 700;
    border-radius: 8px;
    padding: 0px 12px;
    letter-spacing: 0.5px;
}}
QLabel[role="tableHdrBar"] {{
    background-color: {elevated};
    color: {text_primary};
    border: 1px solid {border};
    border-radius: 6px;
}}
QFrame[role="separator"] {{
    background-color: {sep_color};
    border: none;
    max-height: 1px;
}}

/* ─── Contenedores de Scroll ─────────────────────────────────────────────── */
QScrollArea {{
    border: none;
    background-color: {canvas};
}}
QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
    background-color: {canvas};
}}

/* ─── Barras de desplazamiento (Apple slim) ──────────────────────────────── */
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {scroll_handle};
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover   {{ background: {scroll_hover}; }}
QScrollBar::handle:vertical:pressed {{ background: {text_secondary}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none; border: none; height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::handle:horizontal:hover   {{ background: {scroll_hover}; }}
QScrollBar::handle:horizontal:pressed {{ background: {text_secondary}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none; border: none; width: 0px;
}}

/* ─── Campos de entrada uniformes (38px, border-radius 10px) ─────────────── */
QLineEdit, QSpinBox, QDoubleSpinBox {{
    background-color: {c["bg_input"]};
    color: {text_primary};
    border: 1px solid {input_border};
    border-radius: 10px;
    padding: 0px 12px;
    min-height: 36px;
    max-height: 38px;
    selection-background-color: {brand};
    selection-color: #FFFFFF;
    font-size: 13px;
}}
QTextEdit, QPlainTextEdit {{
    background-color: {c["bg_input"]};
    color: {text_primary};
    border: 1px solid {input_border};
    border-radius: 10px;
    padding: 8px 12px;
    min-height: 76px;
    selection-background-color: {brand};
    selection-color: #FFFFFF;
    font-size: 13px;
}}
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {border_hover};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border: 1.5px solid {brand_active};
    background-color: {c["bg_input"]};
}}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled,
QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    border-left: 1px solid {border};
    border-top-right-radius: 9px;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 24px;
    border: none;
    border-left: 1px solid {border};
    border-top: 1px solid {border};
    border-bottom-right-radius: 9px;
    background: transparent;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {hover};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{arrow_up_svg}");
    width: 10px;
    height: 10px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{arrow_down_svg}");
    width: 10px;
    height: 10px;
}}

/* ─── ComboBox con chevron SVG vectorial adaptado al tema ────────────────── */
QComboBox {{
    background-color: {c["bg_input"]};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 0px 30px 0px 12px;
    color: {text_primary};
    font-size: 13px;
    min-height: 36px;
    max-height: 38px;
}}
QComboBox:hover {{
    border-color: {border_hover};
}}
QComboBox:focus {{
    border: 1.5px solid {brand_active};
}}
QComboBox:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}
QComboBox::drop-down {{
    border: none;
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url("{chevron_svg}");
    width: 12px;
    height: 12px;
    border: none;
}}
QComboBox QAbstractItemView {{
    background-color: {surface};
    border: 1px solid {border};
    border-radius: 10px;
    selection-background-color: {hover};
    selection-color: {text_primary};
    color: {text_primary};
    outline: none;
    padding: 4px;
}}
QComboBox QAbstractItemView::item {{
    min-height: 32px;
    padding: 4px 10px;
    border-radius: 6px;
    color: {text_primary};
    background-color: {surface};
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: {hover};
    color: {text_primary};
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {hover};
    color: {text_primary};
}}
QComboBox QLineEdit {{
    color: {text_primary};
    background: transparent;
    border: none;
    padding: 0px 2px;
    margin: 0px;
    min-height: 0px;
    max-height: 36px;
    font-size: 13px;
}}

/* ─── DateEdit ────────────────────────────────────────────────────────────── */
QDateEdit {{
    background-color: {c["bg_input"]};
    color: {text_primary};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 0px 12px;
    min-height: 36px;
    max-height: 38px;
}}
QDateEdit:hover {{ border-color: {border_hover}; }}
QDateEdit:focus {{ border: 1.5px solid {brand_active}; }}
QDateEdit::drop-down {{
    border: none;
    width: 28px;
    border-left: 1px solid {border};
    background: transparent;
}}
QDateEdit::down-arrow {{
    image: url("{chevron_svg}");
    width: 12px;
    height: 12px;
}}
QCalendarWidget {{ background: {surface}; color: {text_primary}; border: 1px solid {border}; }}
QCalendarWidget QWidget {{ background-color: {surface}; alternate-background-color: {elevated}; color: {text_primary}; font-size: 12px; }}
QCalendarWidget QWidget#qt_calendar_navigationbar {{
    background-color: {brand};
    border-radius: 6px 6px 0 0;
    padding: 4px;
}}
QCalendarWidget QToolButton {{
    background: transparent; color: #FFFFFF; border: none;
    font-size: 13px; font-weight: 700;
    padding: 4px 8px; border-radius: 6px;
}}
QCalendarWidget QToolButton:hover {{ background: rgba(255,255,255,0.20); color: #FFFFFF; }}
QCalendarWidget QMenu {{
    background-color: {surface};
    color: {text_primary};
    border: 1px solid {border};
    border-radius: 6px;
}}
QCalendarWidget QSpinBox {{
    color: #FFFFFF;
    background: transparent;
    border: none;
    font-size: 13px;
    font-weight: 700;
}}
QCalendarWidget QSpinBox::up-button, QCalendarWidget QSpinBox::down-button {{ width: 0px; }}
QCalendarWidget QHeaderView::section {{
    background-color: {elevated};
    color: {text_secondary};
    font-size: 10px;
    font-weight: 700;
    border: none;
    padding: 4px 0;
}}
QCalendarWidget QAbstractItemView {{
    background: {surface};
    color: {text_primary};
    selection-background-color: {brand};
    selection-color: #FFFFFF;
    outline: none;
    border: none;
}}
QCalendarWidget QAbstractItemView:enabled {{ color: {text_primary}; }}
QCalendarWidget QAbstractItemView:disabled {{ color: {text_muted}; }}

/* ─── Botones (Apple neutral base + variantes declarativas) ──────────────── */
QPushButton {{
    background-color: {elevated if is_dark else surface};
    color: {text_primary};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 6px 16px;
    font-weight: 600;
    font-size: 12.5px;
    min-height: 34px;
}}
QPushButton:hover {{
    background-color: {hover};
    border-color: {border_hover};
}}
QPushButton:pressed {{
    background-color: {pressed};
    border-color: {text_secondary};
}}
QPushButton:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}
QPushButton::menu-indicator {{
    image: none;
    width: 0px;
}}

/* Botón Primario — Rojo PESA sólido */
QPushButton[class="primary"], QPushButton[variant="primary"] {{
    background-color: {brand};
    color: #FFFFFF;
    border: 1px solid {brand};
    font-weight: 600;
}}
QPushButton[class="primary"]:hover, QPushButton[variant="primary"]:hover {{
    background-color: {brand_hover};
    border-color: {brand_hover};
}}
QPushButton[class="primary"]:pressed, QPushButton[variant="primary"]:pressed {{
    background-color: {brand_pressed};
    border-color: {brand_pressed};
}}
QPushButton[class="primary"]:disabled, QPushButton[variant="primary"]:disabled {{
    background-color: {elevated};
    color: {text_muted};
    border-color: {border};
}}

/* Botón Overflow tabla ('⋯') */
QPushButton[variant="overflow"] {{
    background-color: {elevated if is_dark else surface};
    color: {text_secondary};
    border: 1px solid {border_strong};
    border-radius: 8px;
    font-size: 14px;
    font-weight: 700;
    padding: 0px;
    min-height: 28px;
}}
QPushButton[variant="overflow"]:hover {{
    background-color: {hover};
    color: {text_primary};
    border-color: {border_hover};
}}

/* Botón secundario compacto para celdas de tabla y acciones secundarias */
QPushButton[variant="tableBtn"] {{
    background-color: {elevated if is_dark else "#FFFFFF"};
    color: {text_primary};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
    min-height: 16px;
}}
QPushButton[variant="tableBtn"]:hover {{
    background-color: {hover};
    border-color: {border_hover};
}}
QPushButton[variant="tableBtn"]:pressed {{
    background-color: {pressed};
}}
QPushButton[variant="tableBtn"]:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}

/* Botón Carbón Ejecutivo (acciones de fila / Evaluar / Inspeccionar sin ruido rojo) */
QPushButton[variant="darkAction"] {{
    background-color: {dark_act_bg};
    color: #FFFFFF;
    border: 1px solid {dark_act_border};
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 600;
    min-height: 24px;
}}
QPushButton[variant="darkAction"]:hover {{
    background-color: {dark_act_hover};
    border-color: {border_hover if is_dark else dark_act_hover};
    color: #FFFFFF;
}}
QPushButton[variant="darkAction"]:pressed {{
    background-color: {dark_act_pressed};
    border-color: {dark_act_pressed};
    color: #FFFFFF;
}}
QPushButton[variant="darkAction"]:disabled {{
    background-color: {disabled_bg};
    color: {text_muted};
    border-color: {border};
}}

/* Botón Éxito */
QPushButton[class="success"], QPushButton[variant="success"] {{
    background-color: {success_btn_bg};
    color: #FFFFFF;
    border: 1px solid {border_strong if is_dark else success_btn_bg};
    font-weight: 600;
}}
QPushButton[class="success"]:hover, QPushButton[variant="success"]:hover {{
    background-color: {success_btn_hover};
}}

/* Botón Peligro (outlined limpio) */
QPushButton[class="danger"], QPushButton[variant="danger"] {{
    background-color: {surface};
    color: {brand_active};
    border: 1px solid {brand_active};
    font-weight: 600;
}}
QPushButton[class="danger"]:hover, QPushButton[variant="danger"]:hover {{
    background-color: {hover};
    border-color: {brand_active};
    color: {brand_active};
}}

/* Variantes adicionales: chip, ghost, ghostDanger, amber */
QPushButton[variant="chip"] {{
    background-color: {chip_bg};
    color: {text_primary};
    border: 1px solid {chip_border};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 11.5px;
    font-weight: 600;
    min-height: 24px;
}}
QPushButton[variant="chip"]:hover {{
    background-color: {chip_hover_bg};
    border-color: {text_secondary};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    color: {text_secondary};
    border: none;
    border-radius: 6px;
    padding: 0px;
    min-height: 20px;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {hover};
    color: {text_primary};
}}
QPushButton[variant="ghostDanger"] {{
    background-color: transparent;
    color: {text_secondary};
    border: none;
    border-radius: 6px;
    padding: 0px;
    min-height: 20px;
}}
QPushButton[variant="ghostDanger"]:hover {{
    background-color: {hover};
    color: {brand_active};
}}
QPushButton[variant="amber"] {{
    background-color: #D97706;
    color: #FFFFFF;
    border: 1px solid #D97706;
    font-weight: 700;
}}
QPushButton[variant="amber"]:hover {{
    background-color: #B45309;
    border-color: #B45309;
}}
QPushButton[variant="amber"]:disabled {{
    background-color: {elevated};
    color: {text_muted};
    border-color: {border};
}}

/* ─── QProgressBar ────────────────────────────────────────────────────────── */
QProgressBar {{
    border: none;
    border-radius: 2px;
    background-color: {border};
}}
QProgressBar::chunk {{
    background-color: {brand};
    border-radius: 2px;
}}

/* ─── QMenu ──────────────────────────────────────────────────────────────── */
QMenu {{
    background-color: {surface};
    color: {text_primary};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 4px;
    font-size: 12.5px;
}}
QMenu::item {{
    background-color: transparent;
    padding: 7px 14px;
    border-radius: 6px;
    color: {text_primary};
}}
QMenu::item:selected {{
    background-color: {hover};
    color: {text_primary};
}}
QMenu::item:disabled {{
    background-color: transparent;
    color: {text_muted};
}}
QMenu::separator {{
    height: 1px;
    background-color: {divider};
    margin: 4px 8px;
}}

/* ─── Etiquetas semánticas ────────────────────────────────────────────────── */
QLabel[class="title"] {{
    font-size: 22px; font-weight: 700;
    color: {text_primary}; letter-spacing: -0.4px;
}}
QLabel[class="section-header"] {{
    font-size: 11px; font-weight: 700;
    color: {text_secondary}; text-transform: uppercase; letter-spacing: 0.7px;
}}
QLabel[class="folio"] {{
    font-size: 26px; font-weight: 800;
    color: {text_primary}; letter-spacing: 0.5px;
}}
QLabel[class="muted"] {{
    color: {text_secondary}; font-size: 12px;
}}
QLabel[class="error-max"] {{
    font-size: 14px; font-weight: 700; color: {brand_active};
}}

/* ─── TreeWidget / Tabla principal de OS ────────────────────────────────── */
QTreeWidget {{
    background-color: {surface};
    color: {text_primary};
    border: 1px solid {border};
    border-radius: 12px;
    outline: none;
    alternate-background-color: {surface};
    gridline-color: transparent;
    font-size: 12.5px;
}}
QTreeWidget::item {{
    color: {text_primary};
    padding: 0px 6px;
    min-height: 36px;
    border-bottom: 1px solid {divider};
}}
QTreeWidget::item:hover {{
    background-color: {hover};
}}
QTreeWidget::item:selected {{
    background-color: {hover};
    color: {text_primary};
}}

/* Cabecera de tabla Apple */
QHeaderView::section {{
    background-color: {table_hdr};
    color: {text_secondary};
    font-weight: 700;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    border: none;
    border-bottom: 1px solid {border};
    border-right: none;
    padding: 8px 10px;
}}
QHeaderView::section:first {{ border-radius: 10px 0 0 0; }}
QHeaderView::section:last  {{ border-right: none; border-radius: 0 10px 0 0; }}
QHeaderView::section:hover {{ background-color: {hover}; color: {text_primary}; }}
QHeaderView {{ background: transparent; border: none; }}

/* ─── QTableWidget ────────────────────────────────────────────────────────── */
QTableWidget, QTableView {{
    background-color: {surface};
    color: {text_primary};
    gridline-color: {divider};
    border: 1px solid {border};
    border-radius: 12px;
    outline: none;
    alternate-background-color: {surface};
}}
QTableWidget::item, QTableView::item {{
    color: {text_primary};
    padding: 6px 10px;
    border: none;
}}
QTableWidget::item:hover, QTableView::item:hover {{ background-color: {hover}; }}
QTableWidget::item:selected, QTableView::item:selected {{
    background-color: {hover};
    color: {text_primary};
}}
QTableWidget QLineEdit {{
    color: {text_primary};
    background-color: {c["bg_input"]};
    border: 1px solid {input_border};
    border-radius: 6px;
    padding: 2px 8px;
    font-weight: 500;
}}
QTableWidget QLineEdit:hover {{
    border-color: {border_hover};
}}
QTableWidget QLineEdit:focus {{
    border: 1.5px solid {brand_active};
}}
QTableWidget QTableCornerButton::section {{ background: {table_hdr}; border: none; }}

/* ─── GroupBox ────────────────────────────────────────────────────────────── */
QGroupBox {{
    border: 1px solid {border};
    border-radius: 12px;
    margin-top: 22px;
    padding: 20px 14px 14px 14px;
    background-color: {surface};
    color: {text_primary};
}}
QGroupBox::title {{
    background-color: {elevated};
    color: {text_secondary};
    font-weight: 700;
    font-size: 10.5px;
    text-transform: uppercase;
    letter-spacing: 0.6px;
    padding: 4px 10px;
    border-radius: 6px;
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    top: 0px;
}}

/* ─── Tabs ────────────────────────────────────────────────────────────────── */
QTabWidget::pane {{
    border: 1px solid {border};
    border-radius: 0 12px 12px 12px;
    background: {surface};
    top: -1px;
}}
QTabBar::tab {{
    background: {elevated};
    color: {text_secondary};
    border: 1px solid {border};
    border-bottom: none;
    border-radius: 8px 8px 0 0;
    padding: 9px 18px;
    font-weight: 600;
    font-size: 12.5px;
    margin-right: 3px;
}}
QTabBar::tab:selected {{
    color: {text_primary};
    background: {surface};
    border-color: {border};
    border-bottom-color: {surface};
}}
QTabBar::tab:hover:!selected {{ color: {text_primary}; background: {hover}; }}

/* ─── Frame / Separadores ─────────────────────────────────────────────────── */
QFrame[frameShape="4"], QFrame[frameShape="5"] {{
    color: {border}; border: none; background: {border};
}}

/* ─── CheckBox y selectores de filas con icono check SVG nítido ────────────── */
QCheckBox {{ color: {text_primary}; spacing: 8px; background: transparent; border: none; }}
QCheckBox::indicator {{
    width: 18px; height: 18px;
    border: 1.5px solid {cb_border};
    border-radius: 5px;
    background: {c["bg_input"]};
}}
QCheckBox::indicator:checked {{
    background: {brand};
    border-color: {brand};
    image: url("{check_white_svg}");
}}
QCheckBox::indicator:hover:!checked {{ border-color: {text_primary}; }}
QCheckBox::indicator:disabled {{
    background: {disabled_bg};
    border-color: {cb_disabled_border};
}}
QCheckBox::indicator:checked:disabled {{
    background: {border_hover};
    border-color: {border_hover};
    image: url("{check_white_svg}");
}}

QListWidget::indicator, QAbstractItemView::indicator {{
    width: 18px; height: 18px;
    border: 1.5px solid {cb_border};
    border-radius: 5px;
    background: {c["bg_input"]};
}}
QListWidget::indicator:checked, QAbstractItemView::indicator:checked {{
    background: {brand};
    border-color: {brand};
    image: url("{check_white_svg}");
}}
QListWidget::indicator:hover:!checked, QAbstractItemView::indicator:hover:!checked {{
    border-color: {text_primary};
}}

/* ─── Lista interactiva de Pesas Patrón (Informes de Ajuste) ───────────────── */
QScrollArea#patrones_scroll {{
    background: {canvas};
    border: 1px solid {border};
    border-radius: 10px;
}}
QWidget#patrones_scroll_content {{
    background: transparent;
    border: none;
}}
QFrame[patronRow="true"] {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 8px;
}}
QFrame[patronRow="true"]:hover {{
    background: {hover};
    border-color: {cb_border};
}}
QFrame[patronRow="true"][selected="true"] {{
    background: {patron_row_sel_bg};
    border: 1.5px solid {patron_row_sel_border};
}}
QFrame[patronRow="true"][disabledRow="true"] {{
    background: {card_disabled_bg};
    border-color: {card_disabled_border};
}}

/* ─── RadioButton ─────────────────────────────────────────────────────────── */
QRadioButton {{ color: {text_primary}; spacing: 8px; background: transparent; border: none; }}
QRadioButton::indicator {{
    width: 17px; height: 17px;
    border: 1.5px solid {border_strong};
    border-radius: 9px;
    background: {c["bg_input"]};
}}
QRadioButton::indicator:checked {{ background: {brand}; border-color: {brand}; }}
QRadioButton::indicator:hover   {{ border-color: {border_hover}; }}

/* ─── Barra de estado ─────────────────────────────────────────────────────── */
QStatusBar {{
    background: {canvas};
    color: {text_secondary};
    border-top: 1px solid {border};
    font-size: 11px;
    padding: 2px 10px;
}}
QStatusBar::item {{ border: none; }}

/* ─── MessageBox ──────────────────────────────────────────────────────────── */
QMessageBox {{ background: {surface}; color: {text_primary}; }}
QMessageBox QLabel {{ color: {text_primary}; border: none; background: transparent; }}
QMessageBox QPushButton {{ min-width: 92px; }}

/* ─── Tooltip ─────────────────────────────────────────────────────────────── */
QToolTip {{
    background: {tooltip_bg};
    color: #FFFFFF;
    border: {tooltip_border};
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 11.5px;
}}

/* ─── Splitter ────────────────────────────────────────────────────────────── */
QSplitter::handle:vertical   {{ background: {border}; height: 1px; }}
QSplitter::handle:horizontal {{ background: {border}; width: 1px; }}

/* ─── Barra de herramientas ───────────────────────────────────────────────── */
QToolBar {{
    background: {surface};
    border-bottom: 1px solid {border};
    spacing: 4px;
    padding: 4px;
}}
QToolBar QToolButton {{
    background: transparent;
    color: {text_secondary};
    border: none;
    border-radius: 8px;
    padding: 6px 10px;
}}
QToolBar QToolButton:hover {{ background: {hover}; color: {text_primary}; }}

/* ─── Blindaje obligatorio para áreas de firma (siempre fondo blanco) ─────── */
QWidget#pesa_signature_canvas, QFrame#pesa_signature_canvas {{
    background-color: #FFFFFF;
    border: 1.5px solid {border_strong};
    border-radius: 8px;
}}
QLabel#pesa_signature_preview {{
    background-color: #FFFFFF;
    border: 1px dashed {border_strong};
    border-radius: 10px;
    color: #6E6E73;
}}
"""


STYLESHEET = generate_stylesheet("light")


def get_badge_style(estado: str, is_dark: bool | None = None) -> str:
    """Retorna el estilo CSS inline monocromático corporativo Apple PESA según el tema activo."""
    c = DARK_COLORS if (is_dark if is_dark is not None else (COLORS.get("bg_primary") == "#121214")) else LIGHT_COLORS
    est = str(estado or "").upper()
    base = (
        "border-radius: 6px; padding: 2px 8px; "
        "font-size: 11px; font-weight: 600; "
    )
    if est in ("PROCESO", "PENDING", "PENDIENTE"):
        return base + f"background-color: {c['bg_elevated']}; color: {c['text_primary']}; border: 1px solid {c['border_strong']};"
    if est in ("CANCELADA", "CANCELADO"):
        return base + f"background-color: {c['bg_elevated']}; color: {c['text_secondary']}; border: 1px solid {c['border_default']};"
    return base + f"background-color: {c['bg_elevated']}; color: {c['text_primary']}; border: 1px solid {c['border_default']};"
