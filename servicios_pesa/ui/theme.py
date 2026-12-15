# -*- coding: utf-8 -*-
"""
ui/theme.py — Sistema de Diseño Dual (Apple Light & Apple Dark) — Básculas PESA (PyQt6)
----------------------------------------------------------------------------------------
Centraliza:
  - Tokens oficiales Claro y Oscuro (Apple Dark: #121214 / #1C1C1E / #2C2C2E / #323236 / #38383A).
  - ThemeManager singleton con persistencia en QSettings("BasculasPESA", "ServiciosPESA")
    (default obligatorio: "system"), detección de tema Windows/Qt y suscripción en vivo a
    app.styleHints().colorSchemeChanged.
  - Adaptación hermética en vivo de QSS inline para widgets montados/lazy, blindando
    estrictamente los pads de firma (pesa_signature_canvas, pesa_signature_preview y
    propiedad pesa_force_light=True) para que SIEMPRE permanezcan con fondo #FFFFFF y trazo #000000.
  - Componentes reutilizables (PrimaryButton, SecondaryButton, OverflowMenuButton,
    StatusBadge, SectionCard, ToastNotification, LinearProgressBar) con QPainter seguro.
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QTimer, QRectF, QPoint, QSize, QSettings, QObject, QEvent
from PyQt6.QtGui import QColor, QPainter, QPen, QBrush, QPainterPath, QFont, QFontMetrics, QPalette
from PyQt6.QtWidgets import (
    QApplication, QWidget, QFrame, QPushButton, QLabel, QHBoxLayout, QVBoxLayout,
    QSizePolicy, QStyleFactory, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox,
    QTextEdit, QPlainTextEdit, QDateEdit,
)

from ui.styles.theme import (
    LIGHT_COLORS,
    DARK_COLORS,
    COLORS as _STYLES_COLORS,
    generate_stylesheet,
    resolve_mode,
)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# TOKENS OFICIALES — LIGHT & APPLE DARK (BÁSCULAS PESA v4.0.5)
# ──────────────────────────────────────────────────────────────────────────────
LIGHT_PALETTE: dict[str, str] = {
    "canvas":           "#F5F6F9",  # Porcelain Executive canvas
    "surface":          "#FFFFFF",  # Tarjetas, tablas, topbar
    "surface_elevated": "#F8FAFC",  # Inputs/badges/elevados
    "surface_muted":    "#F1F5F9",  # Badges neutros, cápsulas
    "surface_hover":    "#F1F5F9",  # Hover filas / botones secundarios
    "table_header":     "#F8FAFC",  # Encabezados de tabla
    "border":           "#E6E8EF",  # Borde principal 1px
    "border_strong":    "#D1D5DB",  # Borde inputs / botones secundarios
    "divider":          "#EEF2F6",  # Divisores horizontales
    "text_primary":     "#111827",  # Texto principal
    "text_secondary":   "#64748B",  # Texto secundario
    "text_tertiary":    "#94A3B8",  # Placeholders / hints
    "brand":            "#C8102E",  # Botón relleno principal (texto #FFFFFF)
    "brand_hover":      "#A60D26",  # Rojo hover
    "brand_pressed":    "#880B20",  # Rojo pressed
    "brand_accent":     "#C8102E",  # Texto/borde/ícono activo sobre superficie clara
    "dot_green":           "#16A34A",  # Cerrado / Conectado
    "dot_amber":           "#D97706",  # En proceso / Offline
    "dot_red":             "#C8102E",  # Pendiente / Alerta
    "dot_neutral":         "#64748B",  # Neutro / Cancelada
    "sem_green_fg":        "#15803D",  # Texto verde estado completo
    "sem_green_accent":    "#16A34A",  # Acento barra / borde / check verde
    "sem_green_bg":        "#DCFCE7",  # Fondo píldora verde suave
    "sem_amber_fg":        "#B45309",  # Texto ámbar pendiente administrativo
    "sem_amber_accent":    "#D97706",  # Acento ámbar KPI / progreso
    "sem_amber_bg":        "#FEF3C7",  # Fondo píldora ámbar suave
    "sem_orange_accent":   "#EA580C",  # Acento naranja Sin Confirmar OS
    "sem_blue_fg":         "#1D4ED8",  # Texto azul Cert. B&S
    "sem_blue_accent":     "#2563EB",  # Acento azul Cert. B&S
    "sem_blue_bg":         "#DBEAFE",  # Fondo píldora azul suave
    "sem_red_fg":          "#B91C1C",  # Texto rojo alerta / faltan OS
    "sem_red_accent":      "#C8102E",  # Acento rojo corporativo
    "sem_red_bg":          "#FEE2E2",  # Fondo píldora rojo suave
    "sem_neutral_fg":      "#9CA3AF",  # Texto apagado N/A
    "sem_muted_zero":      "#CBD5E1",  # Cero discreto en columna En blanco
    "sem_chip_digital_bg": "#EEF2F6",  # Chip folio Digital
    "sem_chip_digital_fg": "#475569",  # Texto chip Digital
    "sem_chip_fisico_bg":  "#FEF7E6",  # Chip folio Físico
    "sem_chip_fisico_fg":  "#A16207",  # Texto chip Físico
    "date_sep_bg":          "#F1F5F9",  # Separador de fecha tabla
    "date_sep_border":      "#E2E8F0",  # Borde separador de fecha
    "checkbox_border":      "#94A3B8",  # Borde visible checkbox en reposo
    "sem_green_btn_border": "#86EFAC",  # Borde botón Descargar otra vez
    "sem_green_btn_bg":     "#F0FDF4",  # Fondo botón Descargar otra vez
    "dl_row_bg":            "#ECFDF5",  # Fondo verde suave evidente fila descargada
    "dl_row_hover":         "#D1FAE5",  # Hover verde fila descargada
    "dl_row_partial_bg":    "#F0FDF4",  # Fondo verde muy tenue lote parcialmente descargado
    "dl_bar_accent":        "#16A34A",  # Barra lateral verde fila descargada
    "dl_btn_bg":            "#16A34A",  # Fondo botón verde relleno Descargar otra vez
    "dl_btn_hover":         "#15803D",  # Hover botón verde relleno
    "dl_btn_fg":            "#FFFFFF",  # Texto blanco contraste alto sobre botón verde
    "dl_btn_border":        "#15803D",  # Borde botón verde relleno
    "dl_meta_fg":           "#15803D",  # Leyenda fecha/hora verde oscuro legible
    "dl_hist_link":         "#166534",  # Link Hist. (N) sobre fila verde
    "dash_dl_row_bg":       "#F0FDF4",  # Tinte verde fila descargada en Dashboard/Historial
    "dash_dl_row_hover":    "#DCFCE7",  # Hover verde fila descargada en Dashboard/Historial
    "sidebar_bg":                    "#F3F4F6",  # Superficie clara Perla / Titanio
    "sidebar_border":                "#E2E5EC",  # Borde separador derecho 1px
    "sidebar_divider":               "#E5E7EB",  # Divisor interno horizontal 1px
    "sidebar_brand_title":           "#111827",  # Título marca Básculas PESA
    "sidebar_brand_sub":             "#6B7280",  # Subtítulo marca ERP Metrológico
    "sidebar_section_fg":            "#6B7280",  # Etiquetas de grupo (OPERACIÓN, ...)
    "sidebar_item_fg":               "#374151",  # Texto inactivo alto contraste (>7:1)
    "sidebar_item_icon":             "#6B7280",  # Ícono inactivo
    "sidebar_item_hover_bg":         "#E8ECF2",  # Hover sutil sobre Perla
    "sidebar_item_hover_fg":         "#111827",  # Texto hover
    "sidebar_item_hover_icon":       "#374151",  # Ícono hover
    "sidebar_item_pressed_bg":       "#DDE3EC",  # Pressed sutil
    "sidebar_item_active_bg":        "#FFFFFF",  # Tarjeta activa blanca
    "sidebar_item_active_border":    "#DDE1EA",  # Borde sutil tarjeta activa
    "sidebar_item_active_fg":        "#111827",  # Texto activo SemiBold
    "sidebar_item_active_accent":    "#C8102E",  # Barra lateral 3px + ícono activo
    "sidebar_footer_action_fg":      "#4B5563",  # Botón plano Oscuro / Salir
    "sidebar_footer_action_hover_bg":"#E5E9F0",  # Hover botón plano footer
    "sidebar_footer_action_hover_fg":"#111827",  # Texto hover botón plano footer
    "sidebar_logout_hover_bg":       "#FEE2E2",  # Hover suave botón Salir
    "sidebar_logout_hover_fg":       "#B91C1C",  # Texto/ícono hover Salir
    "sidebar_scroll_handle":         "#CBD5E1",  # Scrollbar 4px
}

DARK_PALETTE: dict[str, str] = {
    "canvas":              "#0E1117",  # Obsidian Telemetry canvas
    "surface":             "#151922",  # Tarjetas, tablas y topbar
    "surface_elevated":    "#1C2230",  # Inputs, encabezados de tabla, badges neutros
    "surface_muted":       "#1C2230",  # Cápsulas neutras
    "surface_hover":       "#202736",  # Hover de filas / botones secundarios
    "table_header":        "#1C2230",  # Encabezados de tabla
    "border":              "#232938",  # Bordes y divisores finos
    "border_strong":       "#2E3648",  # Bordes inputs / botones
    "divider":             "#232938",  # Divisores finos
    "text_primary":        "#F3F4F6",  # Texto primario
    "text_secondary":      "#9CA3AF",  # Texto secundario
    "text_tertiary":       "#6B7280",  # Placeholder
    "brand":               "#C8102E",  # Botón relleno principal (texto #FFFFFF)
    "brand_hover":         "#A60D26",  # Rojo hover
    "brand_pressed":       "#880B20",  # Rojo pressed
    "brand_accent":        "#F43F5E",  # Texto/borde/ícono activo sobre #151922 (contraste AA/AAA)
    "dot_green":           "#30D158",  # Cerrado / Conectado
    "dot_amber":           "#FF9F0A",  # En proceso
    "dot_red":             "#FF453A",  # Pendiente / Alerta
    "dot_neutral":         "#98989D",  # Neutro / Cancelada
    "sem_green_fg":        "#4ADE80",  # Texto verde estado completo
    "sem_green_accent":    "#4ADE80",  # Acento barra / borde / check verde
    "sem_green_bg":        "#123320",  # Fondo píldora verde oscuro
    "sem_amber_fg":        "#FBBF24",  # Texto ámbar pendiente administrativo
    "sem_amber_accent":    "#FBBF24",  # Acento ámbar KPI / progreso
    "sem_amber_bg":        "#3B2F13",  # Fondo píldora ámbar oscuro
    "sem_orange_accent":   "#FB923C",  # Acento naranja Sin Confirmar OS
    "sem_blue_fg":         "#60A5FA",  # Texto azul Cert. B&S
    "sem_blue_accent":     "#60A5FA",  # Acento azul Cert. B&S
    "sem_blue_bg":         "#172554",  # Fondo píldora azul oscuro
    "sem_red_fg":          "#F87171",  # Texto rojo alerta / faltan OS
    "sem_red_accent":      "#F87171",  # Acento rojo claro oscuro
    "sem_red_bg":          "#3F1518",  # Fondo píldora rojo oscuro
    "sem_neutral_fg":      "#6B7280",  # Texto apagado N/A
    "sem_muted_zero":      "#4B5563",  # Cero discreto en columna En blanco
    "sem_chip_digital_bg": "#27303F",  # Chip folio Digital oscuro
    "sem_chip_digital_fg": "#CBD5E1",  # Texto chip Digital oscuro
    "sem_chip_fisico_bg":  "#332914",  # Chip folio Físico oscuro
    "sem_chip_fisico_fg":  "#FCD34D",  # Texto chip Físico oscuro
    "date_sep_bg":          "#1F242D",  # Separador de fecha tabla oscuro
    "date_sep_border":      "#2D333F",  # Borde separador de fecha oscuro
    "checkbox_border":      "#64748B",  # Borde visible checkbox en reposo
    "sem_green_btn_border": "#22C55E",  # Borde botón Descargar otra vez oscuro
    "sem_green_btn_bg":     "#14291E",  # Fondo botón Descargar otra vez oscuro
    "dl_row_bg":            "#102A1E",  # Fondo verde oscuro evidente fila descargada
    "dl_row_hover":         "#143627",  # Hover verde oscuro fila descargada
    "dl_row_partial_bg":    "#0D2118",  # Fondo verde muy tenue lote parcialmente descargado oscuro
    "dl_bar_accent":        "#22C55E",  # Barra lateral verde fila descargada oscuro
    "dl_btn_bg":            "#15803D",  # Fondo botón verde relleno Descargar otra vez oscuro
    "dl_btn_hover":         "#16A34A",  # Hover botón verde relleno oscuro
    "dl_btn_fg":            "#FFFFFF",  # Texto blanco contraste alto sobre botón verde
    "dl_btn_border":        "#22C55E",  # Borde botón verde relleno oscuro
    "dl_meta_fg":           "#86EFAC",  # Leyenda fecha/hora verde claro legible oscuro
    "dl_hist_link":         "#4ADE80",  # Link Hist. (N) sobre fila verde oscuro
    "dash_dl_row_bg":       "#0F261C",  # Tinte verde fila descargada en Dashboard/Historial oscuro
    "dash_dl_row_hover":    "#143627",  # Hover verde fila descargada en Dashboard/Historial oscuro
    "sidebar_bg":                    "#13161D",  # Obsidiana Nítida
    "sidebar_border":                "#252A36",  # Borde separador derecho 1px
    "sidebar_divider":               "#232836",  # Divisor interno horizontal 1px
    "sidebar_brand_title":           "#F9FAFB",  # Título marca
    "sidebar_brand_sub":             "#9CA3AF",  # Subtítulo marca
    "sidebar_section_fg":            "#94A3B8",  # Etiquetas de grupo legibles
    "sidebar_item_fg":               "#D1D5DB",  # Plata clara (>10:1 sobre #13161D)
    "sidebar_item_icon":             "#9CA3AF",  # Ícono inactivo visible
    "sidebar_item_hover_bg":         "#1D222E",  # Hover sutil
    "sidebar_item_hover_fg":         "#FFFFFF",  # Texto hover
    "sidebar_item_hover_icon":       "#E5E7EB",  # Ícono hover
    "sidebar_item_pressed_bg":       "#262D3D",  # Pressed sutil
    "sidebar_item_active_bg":        "#222836",  # Tarjeta activa oscura elevada
    "sidebar_item_active_border":    "#333C50",  # Borde sutil tarjeta activa
    "sidebar_item_active_fg":        "#FFFFFF",  # Texto activo SemiBold
    "sidebar_item_active_accent":    "#F43F5E",  # Barra lateral 3px + ícono activo
    "sidebar_footer_action_fg":      "#D1D5DB",  # Botón plano Claro / Salir
    "sidebar_footer_action_hover_bg":"#1D222E",  # Hover botón plano footer
    "sidebar_footer_action_hover_fg":"#FFFFFF",  # Texto hover botón plano footer
    "sidebar_logout_hover_bg":       "#3B1820",  # Hover suave botón Salir oscuro
    "sidebar_logout_hover_fg":       "#FDA4AF",  # Texto/ícono hover Salir oscuro
    "sidebar_scroll_handle":         "#334155",  # Scrollbar 4px
}

# Diccionario mutable en vivo — leído por StatusBadge, delegates y vistas
PALETTE: dict[str, str] = dict(LIGHT_PALETTE)

FONT_FAMILY = '"Segoe UI Variable", "Segoe UI", "Inter", -apple-system, BlinkMacSystemFont, Arial, sans-serif'


def get_palette(modo: Optional[str] = None) -> dict[str, str]:
    """Retorna una copia o referencia de los tokens activos ('light' o 'dark')."""
    if modo is None:
        return PALETTE
    return DARK_PALETTE if resolve_mode(modo) == "dark" else LIGHT_PALETTE


def build_qpalette(modo: str) -> QPalette:
    """Construye una QPalette Fusion coherente con el modo resuelto ('light' o 'dark')."""
    is_dark = resolve_mode(modo) == "dark"
    p = DARK_PALETTE if is_dark else LIGHT_PALETTE
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window,          QColor(p["canvas"]))
    pal.setColor(QPalette.ColorRole.WindowText,      QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.Base,            QColor(p["surface_elevated"] if is_dark else p["surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase,   QColor(p["surface"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase,     QColor("#2C2C2E" if is_dark else "#1D1D1F"))
    pal.setColor(QPalette.ColorRole.ToolTipText,     QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Text,            QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.Button,          QColor(p["surface_elevated"] if is_dark else p["surface"]))
    pal.setColor(QPalette.ColorRole.ButtonText,      QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.BrightText,      QColor(p["brand_accent"]))
    pal.setColor(QPalette.ColorRole.Link,            QColor(p["brand_accent"]))
    pal.setColor(QPalette.ColorRole.Highlight,       QColor(p["surface_hover"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(p["text_tertiary"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       QColor(p["text_tertiary"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(p["text_tertiary"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base,       QColor(p["surface"] if is_dark else "#F5F5F7"))
    return pal


# ──────────────────────────────────────────────────────────────────────────────
# ADAPTADOR HERMÉTICO DE QSS INLINE (SIN TOCAR PADS DE FIRMA NI BOTONES ROJOS)
# ──────────────────────────────────────────────────────────────────────────────
_SHIELDED_NAMES = {"pesa_signature_canvas", "pesa_signature_preview"}

_BG_LIGHT_MAP = {
    "#ffffff": "#151922",
    "#fff":    "#151922",
    "white":   "#151922",
    "#fbfbfd": "#151922",
    "#fcfcfc": "#151922",
    "#fafafa": "#1C2230",
    "#fafafc": "#1C2230",
    "#fafbfc": "#1C2230",
    "#f9f9fb": "#1C2230",
    "#f7f8fa": "#1C2230",
    "#f8f9fb": "#1C2230",
    "#f5f5f7": "#0E1117",
    "#f5f6f9": "#0E1117",
    "#f0f2f5": "#0E1117",
    "#f0f0f5": "#1C2230",
    "#f9fafb": "#151922",
    "#f8fafc": "#1C2230",
    "#f2f2f7": "#1C2230",
    "#f3f4f6": "#1C2230",
    "#f1f5f9": "#1C2230",
    "#efeff4": "#1C2230",
    "#eaecef": "#202736",
    "#e5e5ea": "#232938",
    "#e5e7eb": "#232938",
    "#e6e8ef": "#232938",
    "#e2e8f0": "#232938",
    "#eef2f6": "#232938",
    "#fff5f6": "#1C2230",
    "#fff5f5": "#1C2230",
    "#fef2f2": "#1C2230",
    "#fff1f2": "#1C2230",
    "#ffe5e5": "#2A181C",
    "#f0fdf4": "#14261E",
    "#f0fff4": "#14261E",
    "#f0f7e8": "#1C2230",
    "#ecfdf5": "#14261E",
    "#d4f5da": "#1E3024",
    "#fffbeb": "#241F14",
    "#fff6e5": "#2E261A",
    "#fef3c7": "#2B2415",
    "#eff6ff": "#1C2230",
    "#f0f4ff": "#1C2230",
    "#f0f9ff": "#1C2230",
    "#ebf8ff": "#1C2230",
    "#ebf5ff": "#1C2230",
    "#e5f0ff": "#1F2937",
    "#dbeafe": "#1C2230",
}

_BG_INPUT_LIGHT_MAP = {
    **_BG_LIGHT_MAP,
    "#ffffff": "#1C2230",
    "#fff":    "#1C2230",
    "white":   "#1C2230",
    "#fbfbfd": "#2C2C2E",
    "#fcfcfc": "#2C2C2E",
    "#f8fafc": "#2C2C2E",
    "#f9fafb": "#2C2C2E",
    "#f5f5f7": "#2C2C2E",
}

_BORDER_LIGHT_MAP = {
    "#e5e5ea": "#232938",
    "#e6e8ef": "#232938",
    "#eef2f6": "#232938",
    "#d2d2d7": "#2E3648",
    "#d1d1d6": "#2E3648",
    "#e5e7eb": "#232938",
    "#e2e8f0": "#232938",
    "#cbd5e1": "#2E3648",
    "#d1d5db": "#2E3648",
    "#f2f2f7": "#232938",
    "#f3f4f6": "#232938",
    "#c7c7cc": "#3B4459",
    "#9ca3af": "#4B5563",
    "#8e8e93": "#4B5563",
    "#fecaca": "#F43F5E",
    "#fca5a5": "#F43F5E",
    "#bbf7d0": "#2E3648",
    "#fde68a": "#2E3648",
}

_TEXT_LIGHT_MAP = {
    "#1d1d1f": "#F3F4F6",
    "#111827": "#F3F4F6",
    "#0f172a": "#F3F4F6",
    "#1e293b": "#F3F4F6",
    "#334155": "#F3F4F6",
    "#374151": "#F3F4F6",
    "#1f2937": "#F3F4F6",
    "#000000": "#F3F4F6",
    "#000":    "#F3F4F6",
    "black":   "#F3F4F6",
    "#6e6e73": "#9CA3AF",
    "#6b7280": "#9CA3AF",
    "#475569": "#9CA3AF",
    "#64748b": "#9CA3AF",
    "#86868b": "#9CA3AF",
    "#4b5563": "#9CA3AF",
    "#8e8e93": "#9CA3AF",
    "#9ca3af": "#9CA3AF",
    "#94a3b8": "#9CA3AF",
    "#c7c7cc": "#6B7280",
    "#c8102e": "#F43F5E",
    "#b91c1c": "#F43F5E",
    "#dc2626": "#FF453A",
    "#16a34a": "#30D158",
    "#15803d": "#30D158",
    "#34c759": "#30D158",
    "#d97706": "#FBBF24",
    "#ff9500": "#FBBF24",
}

_RE_BG = re.compile(
    r"(background(?:-color)?\s*:\s*)(#[0-9a-fA-F]{3,6}|white|rgba\([^)]+\))",
    re.IGNORECASE,
)
_RE_BORDER = re.compile(
    r"(border(?:-(?:top|bottom|left|right))?(?:-color)?\s*:[^;{}]*?)(#[0-9a-fA-F]{3,6}|rgba\([^)]+\))",
    re.IGNORECASE,
)
_RE_COLOR = re.compile(
    r"((?:^|[;\s{])color\s*:\s*)(#[0-9a-fA-F]{3,6}|black)\b",
    re.IGNORECASE,
)


def adapt_inline_qss(qss: str, is_dark: bool, is_input_widget: bool = False) -> str:
    """
    Adapta una hoja QSS inline escrita para modo claro hacia los tokens Apple Dark
    sin alterar botones rojos sólidos (#C8102E + texto #FFFFFF).
    """
    if not is_dark or not qss:
        return qss

    bg_map = _BG_INPUT_LIGHT_MAP if is_input_widget else _BG_LIGHT_MAP

    def _repl_bg(m: re.Match) -> str:
        prefix, raw_val = m.group(1), m.group(2)
        low = raw_val.strip().lower()
        if low.startswith("rgba(0,") or low.startswith("rgba(0 ,"):
            return f"{prefix}#38383A"
        if low.startswith("rgba(245,") or low.startswith("rgba(255,"):
            return f"{prefix}#121214"
        mapped = bg_map.get(low)
        return f"{prefix}{mapped}" if mapped else m.group(0)

    def _repl_border(m: re.Match) -> str:
        prefix, raw_val = m.group(1), m.group(2)
        low = raw_val.strip().lower()
        if low.startswith("rgba(0,") or low.startswith("rgba(0 ,"):
            return f"{prefix}#38383A"
        mapped = _BORDER_LIGHT_MAP.get(low)
        return f"{prefix}{mapped}" if mapped else m.group(0)

    def _repl_color(m: re.Match) -> str:
        prefix, raw_val = m.group(1), m.group(2)
        low = raw_val.strip().lower()
        mapped = _TEXT_LIGHT_MAP.get(low)
        return f"{prefix}{mapped}" if mapped else m.group(0)

    out = _RE_BG.sub(_repl_bg, qss)
    out = _RE_BORDER.sub(_repl_border, out)
    out = _RE_COLOR.sub(_repl_color, out)
    return out


def _is_shielded_widget(w: QWidget) -> bool:
    try:
        if w.objectName() in _SHIELDED_NAMES:
            return True
        if bool(w.property("pesa_force_light")) or bool(w.property("pesa_skip_qss_adapt")):
            return True
    except Exception:
        pass
    return False


def _adapt_single_widget(w: QWidget, is_dark: bool) -> None:
    if w is None or _is_shielded_widget(w):
        return
    try:
        cur_qss = w.styleSheet()
    except Exception:
        return
    if not cur_qss:
        return

    base_qss = w.property("_pesa_base_qss")
    last_applied = w.property("_pesa_last_qss")
    if base_qss is None or (last_applied is not None and cur_qss != last_applied):
        base_qss = cur_qss
        w.setProperty("_pesa_base_qss", base_qss)

    is_input = isinstance(
        w, (QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit, QDateEdit)
    )
    target_qss = adapt_inline_qss(str(base_qss), is_dark, is_input_widget=is_input) if is_dark else str(base_qss)
    if cur_qss != target_qss:
        w.setProperty("_pesa_last_qss", target_qss)
        w.setStyleSheet(target_qss)
    else:
        w.setProperty("_pesa_last_qss", cur_qss)


_DYNAMIC_THEME_PROPS = (
    "card", "cardOption", "subCard", "equipoCard", "selected",
    "role", "stickyFooter", "variant", "class", "canvas",
)


def repolish_widget(w: QWidget) -> None:
    """Fuerza reevaluación de selectores QSS basados en propiedades dinámicas."""
    if w is None:
        return
    try:
        st = w.style()
        if st is not None:
            st.unpolish(w)
            st.polish(w)
        w.update()
    except Exception:
        pass


def _has_dynamic_theme_prop(w: QWidget) -> bool:
    for prop in _DYNAMIC_THEME_PROPS:
        try:
            if w.property(prop) is not None:
                return True
        except Exception:
            pass
    return False


def retheme_widget_tree(root: QWidget, is_dark: bool) -> None:
    """Reaplica el tema en vivo a todo el árbol de widgets, propiedades dinámicas y QPainters."""
    if root is None:
        return
    widgets = [root] + list(root.findChildren(QWidget))
    for w in widgets:
        if _is_shielded_widget(w):
            continue
        if hasattr(w, "apply_theme") and callable(getattr(w, "apply_theme")):
            try:
                w.apply_theme(is_dark)
            except Exception as exc:
                logger.debug("apply_theme error en %s: %s", type(w).__name__, exc)
        _adapt_single_widget(w, is_dark)
        if _has_dynamic_theme_prop(w):
            repolish_widget(w)
        else:
            try:
                w.update()
            except Exception:
                pass


class _ThemeAutoAdaptFilter(QObject):
    """Event filter global que adapta automáticamente diálogos, pestañas lazy, menús y widgets dinámicos."""

    def __init__(self, manager: "ThemeManager", parent: Optional[QObject] = None):
        super().__init__(parent)
        self._manager = manager
        self._adapting: set[int] = set()

    def _safe_adapt(self, w: QWidget, walk_children: bool) -> None:
        wid = id(w)
        if wid in self._adapting or _is_shielded_widget(w):
            return
        self._adapting.add(wid)
        try:
            if hasattr(w, "apply_theme") and callable(getattr(w, "apply_theme")):
                w.apply_theme(True)
            _adapt_single_widget(w, True)
            if _has_dynamic_theme_prop(w):
                repolish_widget(w)
            if walk_children:
                for child in w.findChildren(QWidget):
                    cid = id(child)
                    if cid in self._adapting or _is_shielded_widget(child):
                        continue
                    self._adapting.add(cid)
                    try:
                        if hasattr(child, "apply_theme") and callable(getattr(child, "apply_theme")):
                            child.apply_theme(True)
                        _adapt_single_widget(child, True)
                        if _has_dynamic_theme_prop(child):
                            repolish_widget(child)
                    finally:
                        self._adapting.discard(cid)
        except Exception:
            pass
        finally:
            self._adapting.discard(wid)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.Show, QEvent.Type.StyleChange) and isinstance(obj, QWidget):
            if self._manager.is_dark and not _is_shielded_widget(obj):
                self._safe_adapt(obj, walk_children=(etype == QEvent.Type.Show))
        return False


class ThemeManager:
    """
    Gestor singleton de tema Claro / Oscuro / Automático del Sistema para PyQt6.
    - Persiste en QSettings("BasculasPESA", "ServiciosPESA"), clave "ui/theme_mode".
    - Valor por defecto obligatorio en primera ejecución: "system".
    - Escucha app.styleHints().colorSchemeChanged para cambio automático en vivo.
    """

    SETTINGS_ORG = "BasculasPESA"
    SETTINGS_APP = "ServiciosPESA"
    SETTINGS_KEY = "ui/theme_mode"

    def __init__(self) -> None:
        self._preference: str = "system"
        self._resolved: str = "light"
        self._listeners: list[Callable[[bool], None]] = []
        self._app: Optional[QApplication] = None
        self._event_filter: Optional[_ThemeAutoAdaptFilter] = None
        self._signal_connected: bool = False

    @property
    def preference(self) -> str:
        """Preferencia del usuario: 'system', 'light' o 'dark'."""
        return self._preference

    @property
    def resolved_mode(self) -> str:
        """Modo efectivo aplicado: 'light' o 'dark'."""
        return self._resolved

    @property
    def is_dark(self) -> bool:
        return self._resolved == "dark"

    def load_preference(self) -> str:
        """Lee la preferencia persistida; default obligatorio: 'system'."""
        try:
            qs = QSettings(self.SETTINGS_ORG, self.SETTINGS_APP)
            raw = str(qs.value(self.SETTINGS_KEY, "system") or "system").strip().lower()
            if raw in ("light", "dark", "system"):
                self._preference = raw
            else:
                self._preference = "system"
        except Exception:
            self._preference = "system"
        return self._preference

    def save_preference(self, mode: str) -> None:
        m = str(mode or "system").strip().lower()
        if m not in ("light", "dark", "system"):
            m = "system"
        self._preference = m
        try:
            qs = QSettings(self.SETTINGS_ORG, self.SETTINGS_APP)
            qs.setValue(self.SETTINGS_KEY, m)
            qs.sync()
        except Exception as exc:
            logger.debug("No se pudo persistir preferencia de tema: %s", exc)

    def subscribe(self, callback: Callable[[bool], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[bool], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def init_app(self, app: QApplication) -> str:
        """Inicializa Fusion, lee preferencia ('system' por defecto), conecta colorSchemeChanged y aplica el tema."""
        self._app = app
        try:
            app.setStyle(QStyleFactory.create("Fusion"))
        except Exception:
            pass

        self.load_preference()

        if self._event_filter is None:
            self._event_filter = _ThemeAutoAdaptFilter(self, app)
            app.installEventFilter(self._event_filter)

        if not self._signal_connected:
            try:
                sh = app.styleHints()
                if hasattr(sh, "colorSchemeChanged"):
                    sh.colorSchemeChanged.connect(self._on_system_color_scheme_changed)
                    self._signal_connected = True
            except Exception as exc:
                logger.debug("colorSchemeChanged no disponible: %s", exc)

        return self.apply(self._preference, persist=False)

    def _on_system_color_scheme_changed(self, *_args) -> None:
        """Reacciona en vivo cuando Windows cambia entre Claro y Oscuro estando en modo 'system'."""
        if self._preference == "system":
            self.apply("system", persist=False)

    def set_mode(self, mode: str) -> str:
        """Cambia y persiste el modo ('light', 'dark' o 'system') aplicando inmediatamente en vivo."""
        return self.apply(mode, persist=True)

    def toggle_light_dark(self) -> str:
        """Alterna en 1 clic entre Claro y Oscuro desde el botón rápido del Sidebar."""
        next_mode = "light" if self.is_dark else "dark"
        return self.apply(next_mode, persist=True)

    def apply(self, mode: Optional[str] = None, persist: bool = False) -> str:
        if mode is not None:
            m = str(mode).strip().lower()
            if m in ("light", "dark", "system"):
                self._preference = m
        if persist:
            self.save_preference(self._preference)

        self._resolved = resolve_mode(self._preference)
        is_dark = (self._resolved == "dark")

        # Actualizar diccionarios compartidos PALETTE y COLORS in-place
        PALETTE.update(DARK_PALETTE if is_dark else LIGHT_PALETTE)
        _STYLES_COLORS.update(DARK_COLORS if is_dark else LIGHT_COLORS)

        qss = generate_stylesheet(self._resolved)
        try:
            import ui.styles.theme as _st_mod
            _st_mod.STYLESHEET = qss
        except Exception:
            pass

        app = self._app or QApplication.instance()
        if app is not None:
            try:
                app.setPalette(build_qpalette(self._resolved))
                app.setStyleSheet(qss)
            except Exception as exc:
                logger.warning("Error aplicando tema global (%s): %s", self._resolved, exc)

            # Reestilizar todas las ventanas abiertas en vivo sin cerrarlas
            for top in list(app.topLevelWidgets()):
                try:
                    retheme_widget_tree(top, is_dark)
                except Exception as exc:
                    logger.debug("Error re-estilizando ventana %s: %s", type(top).__name__, exc)

        # Notificar suscriptores explícitos
        for cb in list(self._listeners):
            try:
                cb(is_dark)
            except Exception as exc:
                logger.debug("Listener de tema omitido: %s", exc)

        return self._resolved


theme_manager = ThemeManager()


def get_sidebar_tokens(is_dark: Optional[bool] = None) -> dict[str, str]:
    """Retorna tokens cromáticos de alto contraste del Sidebar para Modo Claro u Oscuro."""
    is_d = bool(theme_manager.is_dark) if is_dark is None else bool(is_dark)
    pal = DARK_PALETTE if is_d else LIGHT_PALETTE
    return {k: v for k, v in pal.items() if k.startswith("sidebar_")}


# ──────────────────────────────────────────────────────────────────────────────
# HELPERS QSS DINÁMICOS PARA BOTONES/MENÚS (COMPATIBILIDAD)
# ──────────────────────────────────────────────────────────────────────────────
def get_btn_primary_qss() -> str:
    p = PALETTE
    return f"""
        QPushButton {{
            background-color: {p['brand']};
            color: #FFFFFF;
            border: 1px solid {p['brand']};
            border-radius: 10px;
            padding: 0 16px;
            font-size: 13px;
            font-weight: 600;
            min-height: 36px;
        }}
        QPushButton:hover {{ background-color: {p['brand_hover']}; border-color: {p['brand_hover']}; }}
        QPushButton:pressed {{ background-color: {p['brand_pressed']}; border-color: {p['brand_pressed']}; }}
        QPushButton:disabled {{ background-color: {p['surface_muted']}; color: {p['text_tertiary']}; border-color: {p['border']}; }}
        QPushButton::menu-indicator {{ image: none; width: 0px; }}
    """


def get_btn_secondary_qss() -> str:
    p = PALETTE
    bg = p["surface_elevated"] if theme_manager.is_dark else p["surface"]
    return f"""
        QPushButton {{
            background-color: {bg};
            color: {p['text_primary']};
            border: 1px solid {p['border_strong']};
            border-radius: 10px;
            padding: 0 14px;
            font-size: 13px;
            font-weight: 500;
            min-height: 36px;
        }}
        QPushButton:hover {{ background-color: {p['surface_hover']}; border-color: {p['text_secondary']}; }}
        QPushButton:disabled {{ background-color: {p['surface']}; color: {p['text_tertiary']}; border-color: {p['border']}; }}
        QPushButton::menu-indicator {{ image: none; width: 0px; }}
    """


BTN_PRIMARY_QSS = get_btn_primary_qss()
BTN_SECONDARY_QSS = get_btn_secondary_qss()

BTN_TABLE_PRIMARY_QSS = """
    QPushButton {
        background-color: #C8102E;
        color: #FFFFFF;
        border: 1px solid #C8102E;
        border-radius: 8px;
        padding: 0 10px;
        font-size: 11.5px;
        font-weight: 600;
        min-height: 28px;
    }
    QPushButton:hover { background-color: #A60D26; border-color: #A60D26; }
    QPushButton:pressed { background-color: #880B20; }
    QPushButton::menu-indicator { image: none; width: 0px; }
"""

BTN_TABLE_SECONDARY_QSS = ""

MENU_QSS = ""


# ──────────────────────────────────────────────────────────────────────────────
# COMPONENTES REUTILIZABLES (HEREDAN QSS GLOBAL — SIN FUGAS AL CAMBIAR DE TEMA)
# ──────────────────────────────────────────────────────────────────────────────
class PrimaryButton(QPushButton):
    """Botón de acción principal en Rojo Corporativo Básculas PESA (#C8102E)."""

    def __init__(self, text: str = "", height: int = 36, parent: Optional[QWidget] = None):
        super().__init__(text, parent if isinstance(parent, QWidget) else None)
        self.setFixedHeight(int(height))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("variant", "primary")


class SecondaryButton(QPushButton):
    """Botón secundario neutro adaptado automáticamente a modo Claro y Oscuro."""

    def __init__(self, text: str = "", height: int = 36, parent: Optional[QWidget] = None):
        super().__init__(text, parent if isinstance(parent, QWidget) else None)
        self.setFixedHeight(int(height))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("variant", "secondary")


class OverflowMenuButton(QPushButton):
    """Botón discreto '⋯' para agrupar acciones secundarias de fila sin saturar tablas."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__("⋯", parent if isinstance(parent, QWidget) else None)
        self.setFixedSize(30, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Más acciones")
        self.setProperty("variant", "overflow")


class StatusBadge(QWidget):
    """
    Etiqueta de estado neutra (cápsula #F2F2F7 en Claro / #2C2C2E en Oscuro)
    con punto semántico circular de 6px. Renderizado directo con QPainter (QRectF).
    """

    def __init__(
        self,
        text: str = "",
        dot_color: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self._text = str(text or "")
        self._dot_color = QColor(dot_color) if dot_color else None
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._sync_size()

    def set_status(self, text: str, dot_color: Optional[str] = None) -> None:
        self._text = str(text or "")
        self._dot_color = QColor(dot_color) if dot_color else None
        self._sync_size()
        self.update()

    def _sync_size(self) -> None:
        f = QFont("Segoe UI")
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        dot_w = 12 if self._dot_color is not None else 0
        w = int(fm.horizontalAdvance(self._text) + 18 + dot_w)
        self.setFixedSize(max(44, w), 24)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, float(self.width() - 1), float(self.height() - 1))

        path = QPainterPath()
        path.addRoundedRect(r, 8.0, 8.0)
        p.fillPath(path, QBrush(QColor(PALETTE["surface_muted"])))
        p.setPen(QPen(QColor(PALETTE["border"]), 1.0))
        p.drawPath(path)

        text_left = 9.0
        if self._dot_color is not None:
            dot_d = 6.0
            dot_y = (float(self.height()) - dot_d) / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._dot_color)
            p.drawEllipse(QRectF(9.0, dot_y, dot_d, dot_d))
            text_left = 20.0

        f = QFont("Segoe UI")
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(PALETTE["text_primary"]))
        text_rect = QRectF(text_left, 0.0, float(self.width()) - text_left - 8.0, float(self.height()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)
        p.end()


class SectionCard(QFrame):
    """Contenedor tarjeta corporativa (adaptado automáticamente a Claro y Oscuro)."""

    def __init__(self, padding: int = 20, spacing: int = 12, parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setObjectName("section_card")
        self.setProperty("card", True)
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(int(padding), int(padding), int(padding), int(padding))
        self.content_layout.setSpacing(int(spacing))


class LinearProgressBar(QWidget):
    """Barra de progreso lineal discreta (3px de alto) en Rojo Corporativo (#C8102E)."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.setFixedHeight(3)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._pos = 0.0
        self._running = False
        self._timer = QTimer(self)
        self._timer.setInterval(24)
        self._timer.timeout.connect(self._tick)
        self.setVisible(False)

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        if self._running:
            self.setVisible(True)
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self.setVisible(False)
        self.update()

    def _tick(self) -> None:
        self._pos = (self._pos + 0.028) % 1.35
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._running:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        p.fillRect(QRectF(0.0, 0.0, w, h), QColor(PALETTE["border"]))
        bar_w = max(40.0, w * 0.28)
        x = (self._pos - 0.30) * w
        p.fillRect(QRectF(x, 0.0, bar_w, h), QColor(PALETTE["brand"]))
        p.end()


class ToastNotification(QFrame):
    """Notificación flotante no bloqueante (esquina inferior derecha, autocierre 3s)."""

    def __init__(
        self,
        parent: QWidget,
        message: str,
        level: str = "success",
        duration_ms: int = 3200,
    ):
        super().__init__(parent)
        self.setObjectName("pesa_toast")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        bg = "#2C2C2E" if theme_manager.is_dark else "#1D1D1F"
        brd = "#38383A"
        self.setStyleSheet(f"""
            QFrame#pesa_toast {{
                background-color: {bg};
                border: 1px solid {brd};
                border-radius: 10px;
            }}
        """)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(10)

        dot_map = {
            "success": PALETTE["dot_green"],
            "warning": PALETTE["dot_amber"],
            "error":   PALETTE["dot_red"],
            "info":    PALETTE["text_secondary"],
        }
        dot_hex = dot_map.get(level, PALETTE["dot_green"])
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background-color: {dot_hex}; border-radius: 4px; border: none;")
        lay.addWidget(dot)

        lbl = QLabel(str(message or ""))
        lbl.setWordWrap(True)
        lbl.setMaximumWidth(360)
        lbl.setStyleSheet(
            "color: #FFFFFF; font-size: 12.5px; font-weight: 500; background: transparent; border: none;"
        )
        lay.addWidget(lbl)

        self.adjustSize()
        self._reposition(parent)
        self.show()
        self.raise_()

        QTimer.singleShot(int(duration_ms), self.close)

    def _reposition(self, parent: QWidget) -> None:
        if parent is None:
            return
        margin = 20
        x = max(margin, int(parent.width() - self.width() - margin))
        y = max(margin, int(parent.height() - self.height() - margin))
        self.move(QPoint(x, y))


def show_toast(
    parent: Optional[QWidget],
    message: str,
    level: str = "success",
    duration_ms: int = 3200,
) -> Optional[ToastNotification]:
    """Muestra un toast discreto anclado a la ventana principal o al widget padre."""
    if parent is None:
        return None
    anchor = parent.window() if hasattr(parent, "window") and parent.window() is not None else parent
    for old in anchor.findChildren(ToastNotification):
        try:
            old.close()
        except Exception:
            pass
    try:
        return ToastNotification(anchor, message, level=level, duration_ms=duration_ms)
    except Exception:
        return None
