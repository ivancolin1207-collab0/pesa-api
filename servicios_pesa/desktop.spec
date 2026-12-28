import os
import sys
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

_SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
if _SPEC_DIR not in sys.path:
    sys.path.insert(0, _SPEC_DIR)

hidden_reportlab = collect_submodules('reportlab')
datas_reportlab  = collect_data_files('reportlab')
datas_certifi    = collect_data_files('certifi')
hidden_openpyxl  = collect_submodules('openpyxl')

hidden_ui        = collect_submodules('ui')
hidden_services  = collect_submodules('services')
hidden_database  = collect_submodules('database')
hidden_auth      = collect_submodules('auth')
hidden_models    = collect_submodules('models')

all_hidden = sorted(list(set(
    hidden_ui + hidden_services + hidden_database + hidden_auth + hidden_models + hidden_reportlab + hidden_openpyxl + [
        'config',
        'ui',
        'ui.theme',
        'ui.responsive',
        'ui.main_window',
        'ui.tabs',
        'ui.tabs.dashboard_tab',
        'ui.tabs.dashboard_cca_tab',
        'ui.tabs.dashboard_vendedores_tab',
        'ui.tabs.informes_ajuste_tab',
        'ui.tabs.kpi_calidad_tab',
        'ui.tabs.kpi_global_tab',
        'ui.tabs.mi_firma_tab',
        'ui.widgets',
        'ui.widgets.dashboard_widget',
        'ui.widgets.batch_generator_widget',
        'ui.widgets.os_form_widget',
        'ui.widgets.lp_form_widget',
        'ui.widgets.lv_form_widget',
        'ui.widgets.recepcion_widget',
        'ui.widgets.control_recepcion_tab',
        'ui.widgets.scanner_widget',
        'ui.widgets.catalogos_widget',
        'ui.widgets.equipos_activos_tab',
        'ui.widgets.configuracion_widget',
        'ui.widgets.pruebas_metrologicas',
        'ui.widgets.equipo_search_widget',
        'ui.widgets.re_form_widget',
        'ui.widgets.rma_form_widget',
        'ui.widgets.captura_digital_dialog',
        'ui.widgets.firma_widget',
        'ui.widgets.informes_ajuste_tab',
        'ui.widgets.kpi_calidad_tab',
        'ui.widgets.intervalos_widget',
        'ui.widgets.kpi_charts',
        'ui.widgets.kpi_global_tab',
        'ui.widgets.organigrama_canvas',
        'ui.widgets.basculas_celdas_tab',
        'ui.widgets.patrones_pesas_tab',
        'ui.dialogs',
        'ui.dialogs.digital_service_dialog',
        'ui.dialogs.osob_digital_dialog',
        'ui.dialogs.osocc_digital_dialog',
        'ui.dialogs.osoi_digital_dialog',
        'ui.dialogs.osocs_digital_dialog',
        'ui.dialogs.rma_digital_dialog',
        'ui.dialogs.login_dialog',
        'ui.dialogs.modo_formato_dialog',
        'ui.dialogs.toma_digital_dialog',
        'ui.dialogs.kpi_matriz_dialogs',
        'ui.dialogs.admin_alertas_dialog',
        'ui.dialogs.ajustar_fecha_servicio_dialog',
        'services',
        'services.batch_pdf_generator',
        'services.folio_service',
        'services.folio_2027_service',
        'services.lote_format',
        'services.rma_utils',
        'services.lp_pdf_generator',
        'services.lv_pdf_generator',
        'services.metrology',
        'services.catalog_cache',
        'services.os_pdf_generator',
        'services.osoi_pdf_generator',
        'services.osocs_pdf_generator',
        'services.observaciones_equipos_utils',
        'services.osocc_utils',
        'services.file_naming',
        'services.pdf_generator',
        'services.pdf_router',
        'services.pdf_service',
        'services.re_pdf_generator',
        'services.rma_pdf_generator',
        'services.scanner_service',
        'services.control_recepcion_service',
        'services.dashboard_cca_service',
        'services.dashboard_vendedores_service',
        'services.equipo_service',
        'services.informe_ajuste_service',
        'services.kpi_calidad_service',
        'services.kpi_global_service',
        'services.kpi_matriz_engine',
        'services.entrenamiento_utils',
        'services.admin_alertas_service',
        'services.tipo_servicio_rules',
        'services.http_client',
        'services.api_client',
        'services.ui_perf',
        'kpi_telemetria_engine',
        'kpi_global_pdf',
        'kpi_matriz_export',
        'nom010_engine',
        'informe_ajuste_pdf',
        'database',
        'database.connection',
        'auth',
        'auth.session_context',
        'auth.session_store',
        'sync_manager',
        'utils_metrologia',
        'psycopg2',
        'psycopg2_binary',
        'bcrypt',
        'reportlab',
        'PIL',
        'pypdf',
        'fitz',
        'pymupdf',
        'openpyxl',
        'certifi',
        'requests',
        'urllib3',
        'charset_normalizer',
        'idna',
    ]
)))

a = Analysis(
    ['main.py'],
    pathex=[_SPEC_DIR],
    binaries=[],
    datas=[
        ('Img', 'Img'),
        ('data', 'data'),
        ('ui', 'ui'),
        ('services', 'services'),
        ('database', 'database'),
        ('auth', 'auth'),
        ('models', 'models'),
    ] + datas_reportlab + datas_certifi,
    hiddenimports=all_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['sqlalchemy', 'pandas', 'numpy', 'scipy', 'matplotlib', 'servicios_pesa', 'pesa_api'],
    noarchive=False,
    optimize=0,
)
# Filtrar bases de datos locales, .env, logs, __pycache__ y archivos AppleDouble ._*
_EXCLUDED_DATA_EXTS = ('.db', '.sqlite', '.sqlite3', '.log', '.env', '.pyc', '.pyo')
a.datas = [
    item for item in a.datas
    if not (
        os.path.basename(item[0]).startswith('._')
        or os.path.basename(item[0]).lower().endswith(_EXCLUDED_DATA_EXTS)
        or '__pycache__' in item[0].replace('\\', '/').split('/')
    )
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Servicios_PESA',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['Img/logo_pesa.png'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Servicios_PESA',
)
import sys
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='Servicios_PESA.app',
        icon='Img/logo_pesa.png',
        bundle_identifier='com.pesaservicios.erp',
    )
