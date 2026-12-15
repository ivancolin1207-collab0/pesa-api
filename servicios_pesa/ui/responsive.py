# -*- coding: utf-8 -*-
"""
responsive.py — Motor central Responsive y Multi-Monitor / Multi-DPI para Windows PyQt6.

Clasifica el ancho lógico de la ventana principal en 3 perfiles de densidad:
  - COMPACT   (width < 1380 px): laptops 13"-15" al 125%-150% DPI, 1280x720, 1366x768
  - STANDARD  (1380 <= width < 1800 px): monitores 1080p / 1440p escalado
  - ULTRAWIDE (width >= 1800 px): monitores 2560x1080 / 3440x1440

Incluye clamping automático de ventanas y QDialogs a la geometría disponible de la pantalla
(`fit_dialog_to_screen`, `clamp_window_to_screen`) más un eventFilter global ligero
que impide que cualquier modal se desborde al cambiar entre monitores externos y laptop.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QEvent, QObject, QRect, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QWidget,
)


class ResponsiveProfile:
    COMPACT = "compact"
    STANDARD = "standard"
    ULTRAWIDE = "ultrawide"
    ALL = (COMPACT, STANDARD, ULTRAWIDE)


_DENSITY_TOKENS: dict[str, dict[str, int]] = {
    ResponsiveProfile.COMPACT: {
        "page_pad": 12,
        "section_gap": 8,
        "card_pad": 10,
        "kpi_height": 66,
        "topbar_height": 48,
        "sidebar_expanded_w": 215,
        "sidebar_collapsed_w": 64,
        "input_height": 30,
        "table_row_h": 48,
        "form_max_w": 0,
        "font_delta": -1,
    },
    ResponsiveProfile.STANDARD: {
        "page_pad": 16,
        "section_gap": 12,
        "card_pad": 14,
        "kpi_height": 84,
        "topbar_height": 56,
        "sidebar_expanded_w": 215,
        "sidebar_collapsed_w": 64,
        "input_height": 34,
        "table_row_h": 54,
        "form_max_w": 1180,
        "font_delta": 0,
    },
    ResponsiveProfile.ULTRAWIDE: {
        "page_pad": 20,
        "section_gap": 14,
        "card_pad": 16,
        "kpi_height": 86,
        "topbar_height": 56,
        "sidebar_expanded_w": 224,
        "sidebar_collapsed_w": 64,
        "input_height": 36,
        "table_row_h": 56,
        "form_max_w": 1240,
        "font_delta": 0,
    },
}

_SIMULATED_AVAIL_RECT: Optional[QRect] = None


def set_simulated_screen_rect(rect: Optional[QRect]) -> None:
    """Permite fijar una geometría virtual de pantalla durante pruebas automatizadas Offscreen."""
    global _SIMULATED_AVAIL_RECT
    _SIMULATED_AVAIL_RECT = QRect(rect) if isinstance(rect, QRect) and rect.isValid() else None


def compute_profile(width: int) -> str:
    """Calcula el perfil responsive correspondiente al ancho lógico de ventana."""
    w = int(width or 0)
    if w < 1380:
        return ResponsiveProfile.COMPACT
    if w < 1800:
        return ResponsiveProfile.STANDARD
    return ResponsiveProfile.ULTRAWIDE


def get_density_tokens(profile: str) -> dict[str, int]:
    """Devuelve una copia de los tokens numéricos de espaciado/altura para un perfil."""
    prof = profile if profile in _DENSITY_TOKENS else ResponsiveProfile.STANDARD
    return dict(_DENSITY_TOKENS[prof])


class ResponsiveManager(QObject):
    """Singleton liviano que sigue el perfil responsive activo de la aplicación."""

    density_changed = pyqtSignal(str)

    def __init__(self, initial_profile: str = ResponsiveProfile.STANDARD) -> None:
        super().__init__()
        self._profile = (
            initial_profile if initial_profile in ResponsiveProfile.ALL else ResponsiveProfile.STANDARD
        )

    @property
    def current_profile(self) -> str:
        return self._profile

    @property
    def tokens(self) -> dict[str, int]:
        return get_density_tokens(self._profile)

    def update_for_width(self, width: int, *, force: bool = False) -> str:
        new_prof = compute_profile(width)
        changed = new_prof != self._profile
        self._profile = new_prof
        if changed or force:
            self.density_changed.emit(new_prof)
        return new_prof


responsive_manager = ResponsiveManager()


def get_available_screen_geometry(
    widget: Optional[QWidget] = None,
    avail_rect: Optional[QRect] = None,
) -> QRect:
    """Resuelve la geometría útil de la pantalla donde vive el widget (con fallback seguro)."""
    if isinstance(avail_rect, QRect) and avail_rect.isValid():
        return QRect(avail_rect)
    if _SIMULATED_AVAIL_RECT is not None and _SIMULATED_AVAIL_RECT.isValid():
        return QRect(_SIMULATED_AVAIL_RECT)

    scr = None
    try:
        if widget is not None:
            scr = widget.screen()
            if scr is None and widget.parentWidget() is not None:
                scr = widget.parentWidget().screen()
        if scr is None:
            app = QApplication.instance()
            if app is not None:
                scr = app.primaryScreen()
        if scr is not None:
            geo = scr.availableGeometry()
            if geo.isValid() and geo.width() > 0 and geo.height() > 0:
                return QRect(geo)
    except Exception:
        pass
    return QRect(0, 0, 1280, 720)


def clamp_window_to_screen(win: QWidget, *, avail_rect: Optional[QRect] = None) -> None:
    """Re-encuadra y ajusta una ventana principal cuando cambia de monitor o resolución."""
    if win is None:
        return
    geo = get_available_screen_geometry(win, avail_rect=avail_rect)
    if geo.width() <= 0 or geo.height() <= 0:
        return

    # Garantizar que minimumSize nunca bloquee encoger a la pantalla actual
    cur_min = win.minimumSize()
    if cur_min.width() > geo.width() or cur_min.height() > geo.height():
        win.setMinimumSize(
            min(cur_min.width(), geo.width()),
            min(cur_min.height(), geo.height()),
        )

    if win.isMaximized() or win.isFullScreen():
        return

    w = min(win.width(), geo.width())
    h = min(win.height(), geo.height())
    if w != win.width() or h != win.height():
        win.resize(w, h)

    x = max(geo.left(), min(win.x(), geo.right() - w + 1))
    y = max(geo.top(), min(win.y(), geo.bottom() - h + 1))
    if x != win.x() or y != win.y():
        win.move(x, y)


def fit_dialog_to_screen(
    dialog: QDialog,
    pref_w: int,
    pref_h: int,
    *,
    avail_rect: Optional[QRect] = None,
    max_w_ratio: float = 0.92,
    max_h_ratio: float = 0.90,
    center: bool = True,
) -> tuple[int, int]:
    """
    Ajusta un QDialog para que nunca exceda la pantalla activa (incluido 1280x720 al 150% DPI).

    Recorta primero `minimumSize` para que Qt permita encoger diálogos diseñados originalmente
    para monitores grandes, aplica `resize(tw, th)` y centra dentro del área útil del monitor.
    """
    if dialog is None:
        return (int(pref_w), int(pref_h))

    geo = get_available_screen_geometry(dialog, avail_rect=avail_rect)
    max_w = max(340, int(geo.width() * max_w_ratio))
    max_h = max(260, int(geo.height() * max_h_ratio))

    tw = max(320, min(int(pref_w), max_w))
    th = max(240, min(int(pref_h), max_h))

    cur_min = dialog.minimumSize()
    if cur_min.width() > tw or cur_min.height() > th:
        dialog.setMinimumSize(
            min(max(0, cur_min.width()), tw),
            min(max(0, cur_min.height()), th),
        )

    lay = dialog.layout()
    if lay is not None and lay.sizeConstraint() == QLayout.SizeConstraint.SetFixedSize:
        lay.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)

    dialog.resize(tw, th)
    dialog.setProperty("_pesa_fitted_dialog", True)

    if center:
        parent = dialog.parentWidget()
        if parent is not None and parent.isVisible():
            p_rect = parent.window().frameGeometry()
            cx = p_rect.center().x() - tw // 2
            cy = p_rect.center().y() - th // 2
        else:
            cx = geo.center().x() - tw // 2
            cy = geo.center().y() - th // 2
        cx = max(geo.left(), min(cx, geo.right() - tw + 1))
        cy = max(geo.top(), min(cy, geo.bottom() - th + 1))
        dialog.move(cx, cy)

    return (tw, th)


class _GlobalDialogFitter(QObject):
    """Red de seguridad global: al mostrarse cualquier QDialog, asegura que quepa en pantalla."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event is not None
            and event.type() == QEvent.Type.Show
            and isinstance(watched, QDialog)
            and not watched.property("_pesa_skip_autofit")
        ):
            geo = get_available_screen_geometry(watched)
            cur_w = max(watched.width(), watched.sizeHint().width(), watched.minimumWidth())
            cur_h = max(watched.height(), watched.sizeHint().height(), watched.minimumHeight())
            limit_w = int(geo.width() * 0.94)
            limit_h = int(geo.height() * 0.92)
            if cur_w > limit_w or cur_h > limit_h or watched.minimumWidth() > limit_w or watched.minimumHeight() > limit_h:
                fit_dialog_to_screen(watched, cur_w, cur_h, avail_rect=geo, center=True)
            else:
                # Re-encuadrar posición si quedó parcialmente fuera de pantalla
                w = max(1, watched.width())
                h = max(1, watched.height())
                x = max(geo.left(), min(watched.x(), geo.right() - w + 1))
                y = max(geo.top(), min(watched.y(), geo.bottom() - h + 1))
                if x != watched.x() or y != watched.y():
                    watched.move(x, y)
        return False


_GLOBAL_FITTER_PROP = "_pesa_global_dialog_fitter_installed"


def install_global_dialog_fitter(app: Optional[QApplication] = None) -> None:
    """Instala de manera idempotente el eventFilter global para todos los QDialogs."""
    app_obj = app or QApplication.instance()
    if app_obj is None:
        return
    if app_obj.property(_GLOBAL_FITTER_PROP):
        return
    fitter = _GlobalDialogFitter(app_obj)
    app_obj.installEventFilter(fitter)
    app_obj._pesa_dialog_fitter = fitter  # type: ignore[attr-defined]
    app_obj.setProperty(_GLOBAL_FITTER_PROP, True)


def make_vertical_scroll(
    content_widget: QWidget,
    *,
    object_name: str = "",
    allow_horizontal_scroll: bool = False,
) -> QScrollArea:
    """Envuelve un widget largo en un QScrollArea limpio alineado arriba-izquierda."""
    scroll = QScrollArea()
    if object_name:
        scroll.setObjectName(object_name)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    scroll.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded
        if allow_horizontal_scroll
        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    scroll.setWidget(content_widget)
    return scroll
