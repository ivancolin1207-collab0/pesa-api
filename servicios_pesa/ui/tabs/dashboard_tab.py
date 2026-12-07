# -*- coding: utf-8 -*-
"""Alias modular `DashboardTab` -> `DashboardWidget` para consistencia de pestañas."""
from __future__ import annotations

from ui.widgets.dashboard_widget import DashboardWidget, KPICard

DashboardTab = DashboardWidget

__all__ = ["DashboardTab", "DashboardWidget", "KPICard"]
