# -*- coding: utf-8 -*-
"""Re-exportación de InformesAjusteTab para compatibilidad con rutas `ui.tabs.*`."""
from ui.widgets.informes_ajuste_tab import (
    DetalleLoteEnvioDialog,
    EnviarInformesCorreoDialog,
    InformesAjusteTab,
)

__all__ = ["InformesAjusteTab", "EnviarInformesCorreoDialog", "DetalleLoteEnvioDialog"]
