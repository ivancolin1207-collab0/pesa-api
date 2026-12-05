# -*- coding: utf-8 -*-
"""Alias de pestaña Mi Firma (`MiFirmaTab` -> `FirmaWidget`) para consistencia modular."""
from __future__ import annotations

from ui.widgets.firma_widget import DrawingCanvas, FirmaWidget, PesaSignatureDialog

MiFirmaTab = FirmaWidget

__all__ = ["MiFirmaTab", "FirmaWidget", "DrawingCanvas", "PesaSignatureDialog"]
