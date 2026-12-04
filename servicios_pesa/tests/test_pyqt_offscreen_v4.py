# -*- coding: utf-8 -*-
"""
test_pyqt_offscreen_v4.py — Pruebas PyQt6 Offscreen (QT_QPA_PLATFORM=offscreen)
Verifica instanciación sin excepciones (0 errores QPainter/QSS) y ausencia de
recorte de altura (height() >= sizeHint().height()) en tarjetas clave.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
SERVICIOS_DIR = WORKSPACE_ROOT / "servicios_pesa"
for _p in (str(WORKSPACE_ROOT), str(SERVICIOS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication(sys.argv)


def _stop_child_threads(widget) -> None:
    """Detiene limpiamente hilos QThread hijos antes de destruir el widget en pruebas offscreen."""
    for th in widget.findChildren(QThread):
        if th.isRunning():
            th.requestInterruption()
            th.quit()
            if not th.wait(1500):
                th.terminate()
                th.wait(500)


class TestPyQtOffscreenV4(unittest.TestCase):
    """Instancia vistas y diálogos corporativos PyQt6 v4.0 en modo offscreen."""

    def test_theme_qss_loads_cleanly_with_valid_icons(self):
        from ui.styles.theme import STYLESHEET, COLORS
        from ui.theme import PALETTE, StatusBadge, LinearProgressBar, SectionCard, PrimaryButton, SecondaryButton

        self.assertNotIn("!important", STYLESHEET)
        self.assertNotIn("chevron_down.png", STYLESHEET)
        self.assertIn("#F5F5F7", STYLESHEET)
        self.assertIn("#C8102E", STYLESHEET)
        self.assertEqual(COLORS["accent_primary"], "#C8102E")
        self.assertEqual(PALETTE["brand"], "#C8102E")

        _APP.setStyleSheet(STYLESHEET)

        # Renderizar StatusBadge y LinearProgressBar (verifica seguridad QPainter float/QRectF)
        badge = StatusBadge("Cerrado", PALETTE["dot_green"])
        badge.show()
        badge.repaint()
        self.assertGreaterEqual(badge.width(), 44)
        self.assertEqual(badge.height(), 24)
        badge.close()

        bar = LinearProgressBar()
        bar.set_running(True)
        bar.resize(300, 3)
        bar.show()
        bar.repaint()
        bar.set_running(False)
        bar.close()

        card = SectionCard()
        btn_p = PrimaryButton("Guardar")
        btn_s = SecondaryButton("Cancelar")
        card.content_layout.addWidget(btn_p)
        card.content_layout.addWidget(btn_s)
        card.show()
        _APP.processEvents()
        card.close()

    def test_batch_generator_cards_no_clipping(self):
        from ui.widgets.batch_generator_widget import BatchGeneratorWidget, SelectCard

        w = BatchGeneratorWidget()
        w.resize(1280, 900)
        w.show()
        _APP.processEvents()
        _APP.processEvents()

        cards = w.findChildren(SelectCard)
        self.assertGreaterEqual(len(cards), 9, "Deben existir tarjetas de modalidad y tipo de documento")
        for c in cards:
            if c.isVisible():
                sh = c.sizeHint()
                self.assertGreaterEqual(
                    c.height(),
                    sh.height(),
                    f"SelectCard recortada: height={c.height()} < sizeHint={sh.height()}",
                )
        _stop_child_threads(w)
        w.close()

    def test_modo_formato_dialog_cards_no_clipping(self):
        from ui.dialogs.modo_formato_dialog import ModoFormatoDialog

        dlg = ModoFormatoDialog(tipo_formato="OS")
        dlg.show()
        _APP.processEvents()
        for card in (dlg.card_fisico, dlg.card_digital):
            sh = card.sizeHint()
            self.assertGreaterEqual(
                card.height(),
                sh.height(),
                f"ModoFormatoDialog card recortada: height={card.height()} < sizeHint={sh.height()}",
            )
        dlg.close()

    def test_firma_widget_and_dialogs_instantiate_without_errors(self):
        from ui.widgets.firma_widget import FirmaWidget
        from ui.widgets.catalogos_widget import CatalogosWidget
        from ui.dialogs.osob_digital_dialog import OsobDigitalDialog
        from ui.dialogs.osocc_digital_dialog import OsoccDigitalDialog
        from ui.dialogs.login_dialog import LoginDialog

        fw = FirmaWidget()
        fw.resize(800, 600)
        fw.show()
        _APP.processEvents()
        _stop_child_threads(fw)
        fw.close()

        cat = CatalogosWidget()
        cat.resize(1100, 720)
        cat.show()
        _APP.processEvents()
        _stop_child_threads(cat)
        cat.close()

        osob = OsobDigitalDialog(os_id=0, folio="OSOB-26-OFFSCREEN", orden_data={"cliente": "ACME"})
        osob.show()
        _APP.processEvents()
        osob.close()

        osocc = OsoccDigitalDialog(os_id=0, folio="OSOCC-26-OFFSCREEN", orden_data={"cliente": "Stock"})
        osocc.show()
        _APP.processEvents()
        osocc.close()

        login = LoginDialog()
        login.show()
        _APP.processEvents()
        _stop_child_threads(login)
        login.close()

    def test_main_window_and_dashboard_instantiate_offscreen(self):
        from ui.main_window import MainWindow
        from ui.widgets.dashboard_widget import DashboardWidget

        dash = DashboardWidget()
        dash.resize(1200, 780)
        dash.show()
        _APP.processEvents()
        _stop_child_threads(dash)
        dash.close()

        mw = MainWindow()
        mw.resize(1366, 840)
        mw.show()
        _APP.processEvents()
        self.assertIsNotNone(mw)
        _stop_child_threads(mw)
        mw.close()

    def test_osocc_multicelda_batch_generator_y_dialogo(self):
        from ui.dialogs.osocc_digital_dialog import OsoccDigitalDialog
        from ui.styles.theme import generate_stylesheet
        from ui.theme import theme_manager
        from ui.widgets.batch_generator_widget import BatchGeneratorWidget

        prev_pref = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                qss = generate_stylesheet(mode)
                self.assertIn('cardBadge"][selected="true"]', qss)
                self.assertIn("#C8102E", qss)
                self.assertIn("#FFFFFF", qss)

                bg = BatchGeneratorWidget()
                bg._on_modalidad("DIGITAL")
                bg._on_tipo_doc("OSOCC")
                _APP.processEvents()

                self.assertFalse(bg._frame_osocc_destino.isHidden())
                self.assertEqual(bg.spn_osocc_cantidad_celdas.minimum(), 1)
                self.assertEqual(bg.spn_osocc_cantidad_celdas.maximum(), 50)
                bg.spn_osocc_cantidad_celdas.setValue(6)
                bg._actualizar_resumen()
                self.assertIn("6 celda(s)", bg._lbl_resumen.text())
                self.assertTrue(bool(bg._card_osocc._lbl_badge.property("selected")))
                _stop_child_threads(bg)
                bg.close()

            # Diálogo digital OSOCC multi-celda (6 celdas) + botón acelerador
            dlg = OsoccDigitalDialog(
                os_id=0,
                folio="OSOCC-26-999",
                orden_data={"folio_os": "OSOCC-26-999", "cantidad_celdas": 6, "cliente": "AAK México"},
            )
            self.assertEqual(len(dlg._celdas), 6)
            self.assertIn("0/6", dlg.lbl_progreso_celdas.text())

            dlg.le_serie.setText("SER-C1")
            dlg._sec3_widgets["exc_pos_exc_neg"][0].setText("350.5")
            dlg._on_select_celda(1)
            dlg.le_serie.setText("SER-C2")
            dlg.le_base_marca.setText("Rice Lake")
            dlg.le_base_modelo.setText("RL75058")
            dlg.le_base_capacidad.setText("30000")
            dlg._on_aplicar_a_todas()

            self.assertEqual(dlg._celdas[0]["marca"], "Rice Lake")
            self.assertEqual(dlg._celdas[5]["modelo"], "RL75058")
            self.assertEqual(dlg._celdas[0]["numero_serie"], "SER-C1")
            self.assertEqual(dlg._celdas[0]["lecturas"]["exc_pos_exc_neg"], "350.5")
            self.assertEqual(dlg._celdas[1]["numero_serie"], "SER-C2")
            dlg.close()
        finally:
            theme_manager.apply(prev_pref, persist=False)

    def test_kpi_global_rbac_sidebar_y_vistas_claro_oscuro(self):
        from unittest.mock import patch
        from auth.session_context import session
        from ui.main_window import MainWindow
        from ui.theme import theme_manager
        from ui.widgets.kpi_global_tab import KpiGlobalTab

        prev_pref = getattr(theme_manager, "_preference", "light")
        try:
            # 1. Matriz de visibilidad en Sidebar por rol
            matriz = [
                ("Administrador", True, True),
                ("Logística", False, True),
                ("Recepción", False, True),
                ("Técnico", False, False),
            ]
            with patch.object(MainWindow, "_check_connection_bg", lambda _s: None), \
                 patch.object(MainWindow, "_verify_restored_session_bg", lambda _s: None), \
                 patch.object(MainWindow, "_warmup_catalogs_async", lambda _s: None):
                mw = MainWindow()
                for rol_lbl, exp_cal, exp_glob in matriz:
                    session.set(
                        user_id=99,
                        username="test_rbac",
                        nombre_completo="Usuario RBAC",
                        roles=[rol_lbl],
                        jwt_token="tok",
                    )
                    mw.aplicar_permisos_rol()
                    _APP.processEvents()
                    self.assertEqual(mw._nav_buttons["kpi_calidad"].isVisible(), exp_cal, rol_lbl)
                    self.assertEqual(mw._nav_buttons["kpi_global"].isVisible(), exp_glob, rol_lbl)
                    if not exp_glob:
                        self.assertIsNone(mw._create_page("kpi_global"), rol_lbl)
                _stop_child_threads(mw)
                mw.close()

            # 2. Instanciar KpiGlobalTab en Claro y Oscuro, RBAC de subpestaña Config y renderizado QPainter
            sample_cfg = {
                "areas": [{"id": 1, "nombre": "Servicio", "activa": True}],
                "personal": [{"id": 1, "area_id": 1, "codigo_empleado": "EMP-1", "nombre_completo": "Alan Guevara", "puesto": "Jefe", "activo": True}],
                "kpis": [{
                    "id": 1, "area_id": 1, "codigo": "DOC", "nombre": "Documentación",
                    "peso_porcentaje": 100.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True,
                    "criterios": [{"id": 1, "kpi_id": 1, "nombre_criterio": "Ortografía", "puntos_maximos": 10.0, "activo": True}],
                }],
                "periodos_disponibles": ["2026-12"],
                "permisos": {"puede_configurar": False, "puede_eliminar": False},
            }
            sample_res = {
                "promedio_equipo": 90.0,
                "mejor_desempeno": {"texto": "Alan Guevara (90.00)", "calificacion": 90.0, "lideres": ["Alan Guevara"]},
                "personal_evaluado": 1,
                "total_personal_activo": 1,
                "total_evaluaciones": 1,
                "distribucion_semaforo": {"verde": 1, "amarillo": 0, "rojo": 0},
                "faltas_frecuentes": [{"criterio_nombre": "Ortografía", "veces": 1, "descuento_acumulado": 10.0}],
                "ranking": [{
                    "posicion": 1, "empleado_id": 1, "codigo_empleado": "EMP-1",
                    "nombre_completo": "Alan Guevara", "area": "Servicio", "puesto": "Jefe",
                    "calificacion": 90.0, "semaforo": "VERDE", "total_evaluaciones": 1,
                    "calidad_pdf_pct": 100.0, "calidad_pdf_auditados": 2,
                    "desglose_kpis": {"DOC": {"nombre": "Documentación", "peso_porcentaje": 100.0, "n": 1, "promedio": 90.0, "semaforo": "VERDE"}},
                }],
            }
            sample_evals = {
                "items": [{
                    "id": 1, "area_id": 1, "empleado_id": 1, "empleado_nombre": "Alan Guevara",
                    "kpi_id": 1, "kpi_codigo": "DOC", "kpi_nombre": "Documentación",
                    "fecha_evento": "2026-12-03", "referencia_externa": "OS-26-893",
                    "puntaje_normalizado": 90.0, "evaluado_por_nombre": "Logística",
                    "evaluado_por_rol": "LOGISTICA", "comentario": "Faltas: Ortografía", "criterios_ids": [1],
                }],
                "page": 1, "total_pages": 1, "total": 1,
            }

            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                # Logística no ve tab Configuración
                session.set(user_id=2, username="logi", nombre_completo="Logística", roles=["Logística"], jwt_token="tok")
                tab_log = KpiGlobalTab(auto_load=False)
                tab_log.resize(1280, 800)
                tab_log.show()
                tab_log._aplicar_config(sample_cfg)
                tab_log.aplicar_datos_cargados(sample_res, sample_evals)
                _APP.processEvents()
                tab_log.ring_persona.repaint()
                tab_log.ring_captura.repaint()
                idx_cfg = tab_log.subtabs.indexOf(tab_log.tab_config_widget)
                self.assertFalse(tab_log.subtabs.isTabVisible(idx_cfg))
                tab_log.stop_background_tasks()
                tab_log.close()

                # Admin sí ve tab Configuración y verificamos combos/botones/ponderaciones/23 criterios sin recorte
                from services.kpi_global_service import SEED_CRITERIOS, SEED_KPIS
                session.set(user_id=1, username="admin", nombre_completo="Admin", roles=["Administrador"], jwt_token="tok")
                cfg_full = {
                    "areas": [{"id": 1, "nombre": "Servicio", "activa": True}],
                    "personal": sample_cfg["personal"],
                    "kpis": [
                        {
                            "id": idx + 1, "area_id": 1, "codigo": k["codigo"], "nombre": k["nombre"],
                            "peso_porcentaje": k["peso_porcentaje"], "meta_objetivo": k["meta_objetivo"],
                            "umbral_amarillo": k["umbral_amarillo"], "activo": True,
                            "criterios": [
                                {"id": ci + 1, "kpi_id": idx + 1, "nombre_criterio": c["nombre_criterio"], "puntos_maximos": c["puntos_maximos"], "activo": True}
                                for ci, c in enumerate(SEED_CRITERIOS) if c["kpi_codigo"] == k["codigo"]
                            ],
                        }
                        for idx, k in enumerate(SEED_KPIS)
                    ],
                    "periodos_disponibles": ["2026-12"],
                    "permisos": {"puede_configurar": True, "puede_eliminar": True},
                }
                tab_adm = KpiGlobalTab(auto_load=False)
                tab_adm.resize(1366, 820)
                tab_adm.show()
                tab_adm._aplicar_config(cfg_full)
                tab_adm.aplicar_datos_cargados(sample_res, sample_evals)
                _APP.processEvents()

                idx_cfg_a = tab_adm.subtabs.indexOf(tab_adm.tab_config_widget)
                self.assertTrue(tab_adm.subtabs.isTabVisible(idx_cfg_a))

                # Verificar combos sin recorte (>= 150 px) y diseño Tablero/Ranking sin colapsar COLABORADOR ni ESTADO
                self.assertGreaterEqual(tab_adm.cmb_periodo.width(), 150)
                self.assertGreaterEqual(tab_adm.cmb_area.width(), 150)
                from PyQt6.QtWidgets import QScrollArea
                self.assertIsInstance(tab_adm.right_scroll, QScrollArea)
                self.assertGreaterEqual(tab_adm.tbl_ranking.columnWidth(1), 180)
                idx_est = tab_adm.tbl_ranking.columnCount() - 2
                self.assertGreaterEqual(tab_adm.tbl_ranking.columnWidth(idx_est), 75)

                # Verificar Historial: fila >= 44px, KPI >= 175px, ACCIONES >= 168px y botones Editar/Eliminar sin recorte
                tab_adm.subtabs.setCurrentIndex(2)
                _APP.processEvents()
                self.assertGreaterEqual(tab_adm.tbl_historial.rowHeight(0), 44)
                self.assertGreaterEqual(tab_adm.tbl_historial.columnWidth(2), 175)
                self.assertGreaterEqual(tab_adm.tbl_historial.columnWidth(7), 168)
                acc_widget = tab_adm.tbl_historial.cellWidget(0, 7)
                self.assertIsNotNone(acc_widget)
                btns_hist = [acc_widget.layout().itemAt(i).widget() for i in range(acc_widget.layout().count())]
                self.assertEqual([b.text() for b in btns_hist], ["Editar", "Eliminar"])
                for b in btns_hist:
                    self.assertLessEqual(b.sizeHint().width(), b.width(), f"Botón recortado: {b.text()} {b.width()} < {b.sizeHint().width()}")

                # Verificar Ponderaciones, ancho UMBRAL AMARILLO (%) >= 130px, 0 borde rojo hardcoded en QTableWidget QLineEdit y bloqueo si suma != 100%
                from ui.styles.theme import generate_stylesheet
                qss_mode = generate_stylesheet(mode)
                qss_tbl_le = qss_mode.split("QTableWidget QLineEdit")[1].split("}")[0]
                self.assertNotIn("#C8102E", qss_tbl_le.upper())
                self.assertNotIn("#F03E55", qss_tbl_le.upper())

                tab_adm.subtabs.setCurrentIndex(3)
                _APP.processEvents()
                self.assertEqual(tab_adm.tbl_cfg_kpis.rowCount(), 4)
                self.assertGreaterEqual(tab_adm.tbl_cfg_kpis.columnWidth(4), 130)
                self.assertTrue(tab_adm.btn_guardar_pesos.isEnabled())
                first_kid = next(iter(tab_adm._cfg_weight_inputs))
                self.assertEqual(tab_adm._cfg_weight_inputs[first_kid][0].styleSheet(), "")
                tab_adm._cfg_weight_inputs[first_kid][1].setValue(10.0)
                _APP.processEvents()
                self.assertFalse(tab_adm.btn_guardar_pesos.isEnabled())

                # Verificar Catálogo de Personal Evaluado (7 columnas y 3 botones sin recorte)
                tab_adm.cfg_subtabs.setCurrentIndex(2)
                _APP.processEvents()
                self.assertEqual(tab_adm.tbl_personal.columnCount(), 7)
                acc_per = tab_adm.tbl_personal.cellWidget(0, 6)
                self.assertIsNotNone(acc_per)
                btns_per = [acc_per.layout().itemAt(i).widget() for i in range(acc_per.layout().count())]
                self.assertEqual([b.text() for b in btns_per], ["Editar", "Baja", "Eliminar"])
                for b in btns_per:
                    self.assertLessEqual(b.sizeHint().width(), b.width(), f"Botón Personal recortado: {b.text()} {b.width()} < {b.sizeHint().width()}")

                # Verificar resolución HD 1366x768 y FHD 1920x1080 manteniendo COLABORADOR >= 180px
                for w_res, h_res in ((1366, 768), (1920, 1080)):
                    tab_adm.subtabs.setCurrentIndex(0)
                    tab_adm.resize(w_res, h_res)
                    _APP.processEvents()
                    self.assertGreaterEqual(tab_adm.tbl_ranking.columnWidth(1), 180)
                    self.assertGreaterEqual(tab_adm.tbl_ranking.columnWidth(idx_est), 75)

                total_crit_loaded = sum(len(k.get("criterios") or []) for k in cfg_full["kpis"])
                self.assertEqual(total_crit_loaded, 23)

                tab_adm.stop_background_tasks()
                tab_adm.close()
        finally:
            session.logout()
            theme_manager.apply(prev_pref, persist=False)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestPyQtOffscreenV4)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    _APP.processEvents()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0 if result.wasSuccessful() else 1)
