// lib/screens/os_list_screen.dart — Dashboard corporativo responsive Flutter PESA (Apple HIG Compliant)
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/foundation.dart' show compute;
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';
import 'package:path_provider/path_provider.dart';
import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:open_filex/open_filex.dart';
import 'package:file_picker/file_picker.dart';
import 'package:provider/provider.dart';
import 'package:intl/intl.dart';
import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../services/firma_tecnico_service.dart';
import '../services/local_db_service.dart';
import '../services/metrology_helper.dart';
import '../services/mi_calidad_service.dart';
import '../services/pdf_service.dart';
import '../services/pdf_storage_service.dart';
import '../services/solicitudes_firma_service.dart';
import '../services/sync_service.dart';
import '../services/tipo_servicio_rules.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../utils/fechas_trazabilidad.dart';
import '../utils/lote_format_helper.dart';
import '../widgets/app_shell.dart';
import '../widgets/captura_firma_tecnico_dialog.dart';
import '../widgets/cliente_correo_poka_yoke.dart';
import '../widgets/pesa_components.dart';
import '../widgets/sync_check_badge.dart';
import 'calibraciones_repositorio_view.dart';
import 'captura_screen.dart';
import 'remision_captura_screen.dart';
import 'revision_bascula_screen.dart';
import 'observaciones_bascula_screen.dart';
import 'observaciones_celda_screen.dart';
import 'osoi_form_screen.dart';
import 'osocs_form_screen.dart';
import 'levantamiento_proyecto_screen.dart';
import 'levantamiento_metrologico_screen.dart';

/// Formatea fecha y hora de entrega por correo (dd/MM/yyyy HH:mm) en hora local de México/Querétaro
String formatearFechaHoraEnvio(dynamic val) {
  final fmt = formatearFechaHoraMexico(val);
  return fmt.isNotEmpty ? fmt : 'Reciente';
}

/// Banner institucional neutro minimalista de trazabilidad de envío de correo.
Widget buildEmailAuditBanner(String infoCorreo, {EdgeInsetsGeometry? margin}) {
  if (infoCorreo.trim().isEmpty) return const SizedBox.shrink();
  return Builder(
    builder: (context) {
      final c = PesaColors.of(context);
      return Container(
        width: double.infinity,
        margin: margin ?? const EdgeInsets.only(top: 6),
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(
          color: c.surfaceMuted,
          borderRadius: BorderRadius.circular(8),
          border: Border.all(color: c.border),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(top: 1.5, right: 6),
              child: Icon(Icons.mark_email_read_outlined, size: 13, color: c.textSecondary),
            ),
            Expanded(
              child: Text(
                infoCorreo,
                softWrap: true,
                style: TextStyle(
                  fontSize: 10.5,
                  fontWeight: FontWeight.w600,
                  color: c.textPrimary,
                  height: 1.3,
                ),
              ),
            ),
          ],
        ),
      );
    },
  );
}

/// Función auxiliar de normalización de cadenas (remover diacríticos/acentos y minúsculas)
String normalizarTexto(String texto) {
  var conAcentos = 'ÁÉÍÓÚáéíóúÀÈÌÒÙàèìòùÄËÏÖÜäëïöüÑñ';
  var sinAcentos = 'AEIOUaeiouAEIOUaeiouAEIOUaeiouNn';
  String resultado = texto.trim().toLowerCase();
  for (int i = 0; i < conAcentos.length; i++) {
    resultado = resultado.replaceAll(conAcentos[i], sinAcentos[i]);
  }
  return resultado;
}

// ── Design Tokens — Básculas PESA Minimalista Corporativo (Dual Light/Dark v4.0.5) ──
const _kCarmineRed = PesaColors.brand;

/// Enrutador dinámico por tipo de documento:
/// OSOB -> ObservacionesBasculaScreen (PRIMERA condición prioritaria)
/// RMA  -> RemisionCapturaScreen
/// RE   -> RevisionBasculaScreen
/// LP   -> LevantamientoProyectoScreen
/// LV   -> LevantamientoMetrologicoScreen
/// Resto (OS-) -> CalibracionAjusteScreen (CapturaScreen)
Future<void> navegarCapturaSegunTipo(BuildContext context, Map<String, dynamic> orden) async {
  final String rawFolioUpper = (orden['folio'] ?? orden['folio_os'] ?? orden['folio_rma'] ?? '').toString().trim().toUpperCase();
  final String folioUpper = rawFolioUpper.startsWith('ENT-') ? rawFolioUpper.substring(4) : rawFolioUpper;
  final String tipoDocUpper = (orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
  final String tipoUpper = (orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();

  if ((orden['folio'] == null || orden['folio'].toString().trim().isEmpty) && orden['folio_os'] != null) {
    orden['folio'] = orden['folio_os'];
  }
  if ((orden['folio_os'] == null || orden['folio_os'].toString().trim().isEmpty) && orden['folio'] != null) {
    orden['folio_os'] = orden['folio'];
  }

  Widget targetScreen;
  if (folioUpper.startsWith('OSOI-') ||
      tipoDocUpper == 'OSOI' ||
      tipoUpper.contains('OSOI') ||
      ((tipoUpper.contains('REVISI') || tipoUpper.contains('OBSERVACION')) && tipoUpper.contains('INDICADOR'))) {
    targetScreen = OsoiFormScreen(orden: orden);
  } else if (folioUpper.startsWith('OSOCS-') ||
      tipoDocUpper == 'OSOCS' ||
      tipoUpper.contains('OSOCS') ||
      tipoUpper.contains('CAJA SUMADORA') ||
      tipoUpper.contains('CAJAS SUMADORAS')) {
    targetScreen = OsocsFormScreen(orden: orden);
  } else if (folioUpper.startsWith('OSOCC-') ||
      tipoDocUpper == 'OSOCC' ||
      tipoUpper.contains('OSOCC') ||
      tipoUpper.contains('OBSERVACIONES CELDA') ||
      (tipoUpper.contains('DIAGNOSTICO') && tipoUpper.contains('CELDA')) ||
      (tipoUpper.contains('DIAGNÓSTICO') && tipoUpper.contains('CELDA'))) {
    targetScreen = ObservacionesCeldaScreen(orden: orden);
  } else if (folioUpper.startsWith('OSOB-') ||
      tipoDocUpper == 'OSOB' ||
      tipoUpper.contains('OSOB') ||
      tipoUpper.contains('OBSERVACION') ||
      (!folioUpper.startsWith('OS-') &&
          !folioUpper.startsWith('RMA-') &&
          !folioUpper.startsWith('RE-') &&
          (tipoUpper.contains('INSPECCION') || tipoUpper.contains('INSPECCIÓN')))) {
    targetScreen = ObservacionesBasculaScreen(orden: orden);
  } else if (folioUpper.startsWith('RMA-') ||
      tipoDocUpper == 'RMA' ||
      tipoUpper.contains('REMISI') ||
      tipoUpper.contains('REFACCI')) {
    targetScreen = RemisionCapturaScreen(orden: orden);
  } else if (folioUpper.startsWith('RE-') ||
      tipoDocUpper == 'RE' ||
      (!folioUpper.startsWith('OS-') && tipoUpper.contains('REVISI'))) {
    targetScreen = RevisionBasculaScreen(orden: orden);
  } else if (folioUpper.startsWith('LP-') ||
      tipoDocUpper == 'LP' ||
      tipoUpper.contains('PROYECTO')) {
    targetScreen = LevantamientoProyectoScreen(orden: orden);
  } else if (folioUpper.startsWith('LV-') ||
      tipoDocUpper == 'LV' ||
      tipoUpper.contains('METROL')) {
    targetScreen = LevantamientoMetrologicoScreen(orden: orden);
  } else {
    targetScreen = CalibracionAjusteScreen(orden: orden);
  }

  await Navigator.push(
    context,
    MaterialPageRoute(builder: (_) => targetScreen),
  );
  if (context.mounted) {
    try {
      await context.read<SyncService>().cargarOrdenes();
    } catch (_) {}
  }
}

/// Retorna true si la modalidad del documento es explícitamente física.
/// Las remisiones (RMA-) y revisiones pueden ser tanto Digitales como Físicas,
/// según se defina en el backend / logística.
bool esModalidadFisica(String? modalidad) {
  final m = (modalidad ?? '').trim().toLowerCase();
  return m.contains('fisic') || m.contains('físic');
}

class OsListScreen extends StatefulWidget {
  const OsListScreen({super.key});
  @override
  State<OsListScreen> createState() => _OsListScreenState();
}

class _OsListScreenState extends State<OsListScreen> with WidgetsBindingObserver {
  List<Map<String, dynamic>> _all      = [];
  List<Map<String, dynamic>> _filtered = [];
  bool _loading = true;
  bool _syncDialogOpen = false;

  // ── Cerrojo de Despacho de Correo (Debounce) ──────────────────────────────
  bool _estaEnviandoEmail = false;

  // ── Filters ───────────────────────────────────────────────────────────────
  String  _periodo   = 'Todo';
  String  _modalidad = 'Todas las Modalidades';
  String? _tecnico;
  String? _estado;
  String  _quickStatus = 'Todas'; // 'Todas' | 'Pendientes' | 'En Proceso' | 'Cerradas'
  String  _filtroTipoServicio = 'Todos los Servicios';
  String  _filtroEmpresa = 'Todas las Empresas';
  List<String> _listaEmpresas = ['Todas las Empresas'];
  List<String> _listaTiposServicio = ['Todos los Servicios'];
  String  _query     = '';
  final   _searchCtrl = TextEditingController();
  Timer?  _searchDebounceTimer;
  Timer?  _remoteSearchDebounceTimer;
  bool    _searchingRemote = false;

  // ── Vista: Mis Órdenes vs Repositorio de Calibraciones (solo supervisión) ──
  bool _vistaRepositorio = false;
  // ── Vista Admin: Operación (KPIs reales limpios) vs Entrenamiento (ENT-*) ──
  bool _vistaEntrenamiento = false;
  bool _limpiandoEntrenamiento = false;
  int _seqCorreosVisto = 0;

  int get _entrenamientoCount => _all.where(esOrdenEntrenamiento).length;

  Future<void> _limpiarPruebasEntrenamiento(BuildContext ctx) async {
    final auth = ctx.read<AuthService>();
    final esAdmin = auth.isAdmin || AuthService.usuarioActual?.isAdmin == true;
    if (!esAdmin || _limpiandoEntrenamiento) return;

    final int nEnt = _entrenamientoCount;
    final confirmar = await showDialog<bool>(
      context: ctx,
      builder: (dlgCtx) {
        final dc = PesaColors.of(dlgCtx);
        return AlertDialog(
          backgroundColor: dc.surface,
          surfaceTintColor: Colors.transparent,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: dc.border),
          ),
          title: Text(
            'Limpiar órdenes de entrenamiento',
            style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: dc.textPrimary),
          ),
          content: Text(
            '¿Eliminar permanentemente las $nEnt orden(es) de Modo Entrenamiento (folios ENT-)?\n\n'
            'Las órdenes reales de producción NO se verán afectadas.',
            style: TextStyle(fontSize: 13.5, color: dc.textSecondary, height: 1.4),
          ),
          actions: [
            OutlinedButton(
              onPressed: () => Navigator.of(dlgCtx).pop(false),
              child: const Text('Cancelar'),
            ),
            ElevatedButton(
              style: ElevatedButton.styleFrom(
                backgroundColor: dc.brandAccent,
                foregroundColor: Colors.white,
                elevation: 0,
              ),
              onPressed: () => Navigator.of(dlgCtx).pop(true),
              child: const Text('Limpiar pruebas'),
            ),
          ],
        );
      },
    );
    if (confirmar != true || !mounted) return;

    setState(() => _limpiandoEntrenamiento = true);
    int eliminadasSrv = 0;
    try {
      final res = await ApiService.instance.limpiarEntrenamiento();
      eliminadasSrv = int.tryParse('${res['eliminadas'] ?? 0}') ?? 0;
    } catch (e) {
      debugPrint('[ENTRENAMIENTO] Limpieza remota aviso: $e');
    }
    int eliminadasLoc = 0;
    try {
      eliminadasLoc = await LocalDbService.instance.limpiarOrdenesEntrenamientoLocal();
    } catch (e) {
      debugPrint('[ENTRENAMIENTO] Limpieza local aviso: $e');
    }
    if (mounted) {
      try {
        await context.read<SyncService>().cargarOrdenes();
      } catch (_) {}
      await _loadLocal();
      setState(() => _limpiandoEntrenamiento = false);
      final totalEl = eliminadasSrv > 0 ? eliminadasSrv : eliminadasLoc;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            'Limpieza completada ($totalEl orden(es) de entrenamiento eliminada(s)). Operación real intacta.',
          ),
        ),
      );
    }
  }

  Widget _buildAdminEntrenamientoBar(BuildContext ctx) {
    final auth = ctx.watch<AuthService>();
    final bool esAdmin = auth.isAdmin || AuthService.usuarioActual?.isAdmin == true;
    if (!esAdmin) return const SizedBox.shrink();
    final c = PesaColors.of(ctx);
    final int nEnt = _entrenamientoCount;
    final Color activeBg = c.textPrimary;
    final Color activeFg = c.isDark ? const Color(0xFF111113) : Colors.white;

    Widget segBtn(String label, bool active, VoidCallback onTap) {
      return InkWell(
        borderRadius: BorderRadius.circular(7),
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
          decoration: BoxDecoration(
            color: active ? activeBg : c.surface,
            borderRadius: BorderRadius.circular(7),
            border: Border.all(color: active ? activeBg : c.border),
          ),
          child: Text(
            label,
            style: TextStyle(
              fontSize: 12,
              fontWeight: active ? FontWeight.w600 : FontWeight.w500,
              color: active ? activeFg : c.textPrimary,
            ),
          ),
        ),
      );
    }

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: c.canvas,
        border: Border(bottom: BorderSide(color: c.border)),
      ),
      child: Wrap(
        spacing: 8,
        runSpacing: 6,
        crossAxisAlignment: WrapCrossAlignment.center,
        alignment: WrapAlignment.spaceBetween,
        children: [
          Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              segBtn('Operación', !_vistaEntrenamiento, () {
                if (_vistaEntrenamiento) {
                  setState(() => _vistaEntrenamiento = false);
                  _applyFilters();
                }
              }),
              const SizedBox(width: 6),
              segBtn('Entrenamiento ($nEnt)', _vistaEntrenamiento, () {
                if (!_vistaEntrenamiento) {
                  setState(() => _vistaEntrenamiento = true);
                  _applyFilters();
                }
              }),
            ],
          ),
          if (_vistaEntrenamiento)
            OutlinedButton.icon(
              key: const Key('btn_limpiar_pruebas_ent'),
              onPressed: _limpiandoEntrenamiento ? null : () => _limpiarPruebasEntrenamiento(ctx),
              icon: _limpiandoEntrenamiento
                  ? const SizedBox(width: 13, height: 13, child: CircularProgressIndicator(strokeWidth: 2))
                  : Icon(Icons.cleaning_services_outlined, size: 14, color: c.textPrimary),
              label: Text(
                'Limpiar pruebas',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textPrimary),
              ),
              style: OutlinedButton.styleFrom(
                backgroundColor: c.surface,
                side: BorderSide(color: c.borderStrong),
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                minimumSize: const Size(0, 32),
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
              ),
            ),
        ],
      ),
    );
  }

  // ── Selección Master–Detail en Samsung Galaxy Z Fold8 Ultra (>= 600dp) ────
  String? _selectedGroupKey;

  void _actualizarListasFiltros() {
    final empresasSet = <String>{};
    final tiposSet = <String>{
      'Calibración + Ajuste',
      'Ajuste',
      'Revisión',
      'Remisión',
      'Inspección',
      'Levantamiento',
      'Calibración',
      'Mantenimiento',
      'Observaciones',
      'Observaciones Celda',
    };

    for (final o in _all) {
      final cli = (o['cliente'] ?? '').toString().trim();
      if (cli.isNotEmpty &&
          cli.toLowerCase() != 'none' &&
          cli.toLowerCase() != 'null' &&
          cli.toLowerCase() != '--' &&
          cli.toLowerCase() != 'cliente' &&
          cli.toLowerCase() != 'empresa') {
        empresasSet.add(cli);
      }
      final ts = (o['tipo_servicio'] ?? '').toString().trim();
      if (ts.isNotEmpty &&
          ts.toLowerCase() != 'none' &&
          ts.toLowerCase() != 'null' &&
          ts.toLowerCase() != '--') {
        tiposSet.add(ts);
      }
    }

    final listaEmpresasSorted = empresasSet.toList()..sort((a, b) => a.toLowerCase().compareTo(b.toLowerCase()));
    final listaTiposSorted = tiposSet.toList()..sort((a, b) => a.toLowerCase().compareTo(b.toLowerCase()));

    _listaEmpresas = ['Todas las Empresas', ...listaEmpresasSorted];
    _listaTiposServicio = ['Todos los Servicios', ...listaTiposSorted];

    if (!_listaEmpresas.contains(_filtroEmpresa)) {
      _filtroEmpresa = 'Todas las Empresas';
    }
    if (!_listaTiposServicio.contains(_filtroTipoServicio)) {
      _filtroTipoServicio = 'Todos los Servicios';
    }
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    final auth = context.read<AuthService>();
    final usuario = AuthService.usuarioActual;
    final isAdmin = auth.isAdmin || (usuario != null && usuario.isAdmin);
    if (isAdmin) {
      _vistaRepositorio = false;
      _tecnico = null;
    }

    final sync = context.read<SyncService>();
    sync.startNetworkMonitor();
    _seqCorreosVisto = sync.correosDespachadosSeq;
    sync.addListener(_onSyncChanged);

    if (sync.orders.isNotEmpty) {
      _all = List<Map<String, dynamic>>.from(sync.orders);
      _loading = false;
      _actualizarListasFiltros();
      _applyFilters();
    } else {
      _loadLocal();
    }

    WidgetsBinding.instance.addPostFrameCallback((_) {
      _comprobarFirmaYDescargar();
      try {
        final qSvc = context.read<MiCalidadService>();
        qSvc.cargarCacheLocal().then((_) {
          if (mounted) qSvc.sincronizarResumenYObservaciones(incluirLista: false);
        });
      } catch (_) {}
      try {
        context.read<SolicitudesFirmaService>().refrescar(force: true);
      } catch (_) {}
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed && mounted) {
      try {
        context.read<SolicitudesFirmaService>().refrescar(force: true);
      } catch (_) {}
    }
  }

  Future<void> _comprobarFirmaYDescargar() async {
    if (!mounted) return;
    final auth = context.read<AuthService>();
    final isTecnico = auth.isTecnico;

    if (isTecnico && mounted) {
      final username = auth.username ?? '';
      final nombre   = auth.nombreCompleto ?? username;
      final idTec    = auth.idTecnico ?? 0;

      bool tieneFirmaLocal = false;
      try {
        tieneFirmaLocal = await FirmaTecnicoService.instance.tieneFirma(username);
      } catch (e) {
        debugPrint('[Dashboard] Error verificando firma local: $e');
      }

      if (!tieneFirmaLocal && mounted) {
        await showDialog(
          context: context,
          barrierDismissible: false,
          builder: (ctx) => PopScope(
            canPop: false,
            child: CapturFirmaTecnicoDialog(
              username:       username,
              nombreCompleto: nombre,
              idTecnico:      idTec,
            ),
          ),
        );
      }
    }

    if (mounted) await _sincronizarOrdenesServidor();
  }

  // _syncDialogOpen: guard de doble llamada (sin modal visible)
  void _closeSyncDialog() {
    _syncDialogOpen = false;
    // Sin modal que cerrar — sync corre completamente en segundo plano.
  }

  /// Sincronización completamente silenciosa — SIN modal bloqueante.
  /// El usuario puede seguir navegando sin interrupciones.
  /// Al terminar muestra un SnackBar compacto flotante (3-4s).
  Future<void> _sincronizarOrdenesServidor({
    bool forceFull = false,
    bool manual = false,
  }) async {
    if (!mounted) return;
    if (_syncDialogOpen) return; // guard doble-llamada

    final syncCheck = context.read<SyncService>();
    if ((syncCheck.state == SyncState.syncing || syncCheck.isSyncing) &&
        !forceFull &&
        !manual) {
      return;
    }

    _syncDialogOpen = true;

    // Fire-and-forget: no bloquea el hilo principal de la UI
    () async {
      try {
        final syncSvc = context.read<SyncService>();
        if (syncSvc.state == SyncState.syncing && (forceFull || manual)) {
          syncSvc.forceResetSync();
          await Future.delayed(const Duration(milliseconds: 100));
        }

        await context.read<SyncService>().performSync(forceFull: forceFull);

        if (!mounted) return;

        // Refrescar dashboard incondicionalmente leyendo directo de SQLite
        await context.read<SyncService>().cargarOrdenes();
        await _loadLocal();
        try {
          if (mounted) {
            await context.read<MiCalidadService>().sincronizarResumenYObservaciones(incluirLista: false);
          }
        } catch (_) {}
        try {
          if (mounted) {
            await context.read<SolicitudesFirmaService>().refrescar(force: true);
          }
        } catch (_) {}

        if (!mounted) return;

        final sync = context.read<SyncService>();
        final isMobileViewport = MediaQuery.sizeOf(context).width < kFoldableCoverBreakpoint;

        // ── SnackBar flotante: éxito o sincronización parcial ────────────
        if (sync.state == SyncState.success) {
          final hasWarn = sync.syncWarnings.isNotEmpty;
          // En celular durante sync automático la franja superior ya indica estado;
          // reservamos el SnackBar para sync manual, tablet o avisos parciales.
          if (manual || hasWarn || !isMobileViewport) {
            final msgText = hasWarn
                ? 'Sincronizado (${sync.syncedOrdersCount} órdenes · ${sync.syncedClientesCount} clientes · ${sync.syncedSucursalesCount} direcciones) · Aviso: ${sync.syncWarnings.join(" · ")}'
                : sync.syncSummaryLabel;
            ScaffoldMessenger.of(context).showSnackBar(SnackBar(
              content: Row(children: [
                Icon(
                  hasWarn ? Icons.info_outline_rounded : Icons.check_circle_outline,
                  color: Colors.white,
                  size: 16,
                ),
                const SizedBox(width: 8),
                Expanded(child: Text(
                  msgText,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(fontSize: 12.5),
                )),
              ]),
              backgroundColor: hasWarn ? const Color(0xFFB45309) : const Color(0xFF2E7D32),
              duration: Duration(seconds: hasWarn ? 4 : 2),
              behavior: SnackBarBehavior.floating,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
              margin: const EdgeInsets.all(12),
            ));
          }
        } else if (sync.state == SyncState.error || sync.state == SyncState.offline) {
          // ── SnackBar flotante: distinguir 401 vs Sin conexión vs Error 500 ──
          final bool isAuthExpired = sync.sessionExpired;
          final bool isRealOffline = sync.state == SyncState.offline;
          final errText = isAuthExpired
              ? 'Sesión expirada (HTTP 401). Inicia sesión nuevamente.'
              : (isRealOffline
                  ? (sync.message.isNotEmpty ? sync.message : 'Sin conexión a la red — modo local activo')
                  : ((sync.errorMessage != null && sync.errorMessage!.isNotEmpty)
                      ? sync.errorMessage!
                      : (sync.message.isNotEmpty ? sync.message : 'Error al sincronizar')));
          ScaffoldMessenger.of(context).showSnackBar(SnackBar(
            content: Row(children: [
              Icon(
                isRealOffline ? Icons.wifi_off_rounded : Icons.error_outline,
                color: Colors.white,
                size: 16,
              ),
              const SizedBox(width: 8),
              Expanded(child: Text(
                errText,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 12),
              )),
            ]),
            backgroundColor: const Color(0xFFB81D24),
            duration: const Duration(seconds: 6),
            behavior: SnackBarBehavior.floating,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
            margin: const EdgeInsets.all(12),
            action: SnackBarAction(
              label: isAuthExpired ? 'Iniciar sesión' : 'Reintentar',
              textColor: Colors.white70,
              onPressed: isAuthExpired
                  ? () => context.go('/login')
                  : () => _sincronizarOrdenesServidor(forceFull: true, manual: true),
            ),
          ));
          if (mounted) await _loadLocal();
        }

      } catch (e) {
        debugPrint('[Sync UI] Error silencioso: $e');
        if (mounted) await _loadLocal();
      } finally {
        _syncDialogOpen = false;
      }
    }();
  }

  void _mostrarMenuSincronizacion(BuildContext context) {
    showModalBottomSheet(
      context: context,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) {
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 16, horizontal: 12),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Padding(
                  padding: EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                  child: Text(
                    'Opciones Avanzadas de Sincronización',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                  ),
                ),
                ListTile(
                  leading: const Icon(Icons.cloud_upload_rounded, color: Color(0xFF2563EB), size: 28),
                  title: const Text('Forzar reenvío de órdenes cerradas', style: TextStyle(fontWeight: FontWeight.w600)),
                  subtitle: const Text('Marca órdenes cerradas como pendientes y las sube forzosamente a PostgreSQL.'),
                  onTap: () async {
                    Navigator.of(ctx).pop();
                    final sync = context.read<SyncService>();
                    final n = await sync.forzarReenvioOrdenesCerradas();
                    if (context.mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        SnackBar(
                          backgroundColor: Colors.green.shade700,
                          content: Text('Se forzó el reenvío de $n órdenes cerradas al servidor.'),
                        ),
                      );
                      await _loadLocal();
                    }
                  },
                ),
                const Divider(),
                ListTile(
                  leading: const Icon(Icons.sync_problem_rounded, color: Color(0xFFD97706), size: 28),
                  title: const Text('Resincronización completa (PULL total)', style: TextStyle(fontWeight: FontWeight.w600)),
                  subtitle: const Text('Descarga nuevamente todas las órdenes desde el servidor sin usar caché de fecha.'),
                  onTap: () async {
                    Navigator.of(ctx).pop();
                    final sync = context.read<SyncService>();
                    await sync.resincronizacionCompleta();
                    if (context.mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(
                          backgroundColor: Color(0xFF2563EB),
                          content: Text('Resincronización completa ejecutada.'),
                        ),
                      );
                      await _loadLocal();
                    }
                  },
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _searchDebounceTimer?.cancel();
    _remoteSearchDebounceTimer?.cancel();
    context.read<SyncService>().removeListener(_onSyncChanged);
    _searchCtrl.dispose();
    super.dispose();
  }

  void _onSearchQueryChanged(String value) {
    _searchDebounceTimer?.cancel();
    _searchDebounceTimer = Timer(const Duration(milliseconds: 200), () {
      if (!mounted) return;
      setState(() => _query = value);
      _applyFilters();
    });

    _remoteSearchDebounceTimer?.cancel();
    final trimmed = value.trim();
    if (trimmed.length >= 2) {
      _remoteSearchDebounceTimer = Timer(const Duration(milliseconds: 450), () async {
        if (!mounted) return;
        setState(() => _searchingRemote = true);
        try {
          final hits = await ApiService.instance.buscarOrdenesServidor(trimmed, limit: 80);
          if (hits.isNotEmpty && mounted) {
            await LocalDbService.instance.insertOrdenesBatch(hits);
            if (mounted) {
              await context.read<SyncService>().cargarOrdenes();
              await _loadLocal();
            }
          }
        } catch (e) {
          debugPrint('[Dashboard Remote Search] $e');
        } finally {
          if (mounted) setState(() => _searchingRemote = false);
        }
      });
    } else if (_searchingRemote && mounted) {
      setState(() => _searchingRemote = false);
    }
  }

  void _onSyncChanged() {
    final syncCorreos = context.read<SyncService>();
    if (syncCorreos.correosDespachadosSeq != _seqCorreosVisto) {
      _seqCorreosVisto = syncCorreos.correosDespachadosSeq;
      final n = syncCorreos.ultimosCorreosDespachados;
      if (n > 0) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (!mounted) return;
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              backgroundColor: const Color(0xFF2E7D32),
              content: Text('Se enviaron los correos pendientes con éxito ($n)'),
            ),
          );
        });
      }
    }
    final sync = context.read<SyncService>();
    final auth = context.read<AuthService>();
    final usuario = AuthService.usuarioActual;
    final isAdmin = auth.isAdmin || (usuario != null && usuario.isAdmin);
    final isTecnico = !isAdmin && (auth.isTecnico || (usuario != null && usuario.isTecnico));
    final currentIdTecnico = usuario?.id ?? auth.idTecnico;
    final currentNombre = (usuario?.nombre ?? auth.displayName).toLowerCase().trim();

    if (sync.orders.isNotEmpty && mounted) {
      final ordersToShow = isTecnico
          ? sync.orders.where((o) {
              final userNorm = normalizarTexto(currentNombre);
              final idTec = int.tryParse(o['id_tecnico']?.toString() ?? '');
              // ID match takes priority (authoritative)
              if (idTec != null && idTec > 0) {
                if (currentIdTecnico != null && currentIdTecnico > 0) {
                  return idTec == currentIdTecnico;
                }
              }
              // Name-based matching with normalizarTexto
              final bool esMiOrden = normalizarTexto(o['tecnico'] as String? ?? '') == userNorm ||
                                     normalizarTexto(o['tecnico_nombre'] as String? ?? '') == userNorm;
              if (esMiOrden) return true;
              final tec = normalizarTexto(o['tecnico'] as String? ?? o['tecnico_nombre'] as String? ?? '');
              if (tec.isEmpty || userNorm.isEmpty) return false;
              final tp = tec.split(RegExp(r'\s+')); final mp = userNorm.split(RegExp(r'\s+'));
              if (tp.length >= 2 && mp.length >= 2 && tp[0] == mp[0] && tp[1] != mp[1]) return false;
              return tec.contains(userNorm) || userNorm.contains(tec);
            }).toList()
          : sync.orders;

      setState(() {
        _all = List<Map<String, dynamic>>.from(ordersToShow);
        _loading = false;
      });
      _actualizarListasFiltros();
      _applyFilters();
    } else if (sync.state == SyncState.success || sync.state == SyncState.error) {
      _loadLocal();
    }
  }

  Future<void> _loadLocal() async {
    final sync = context.read<SyncService>();
    final auth = context.read<AuthService>();
    final usuario = AuthService.usuarioActual;
    final isAdmin = auth.isAdmin || (usuario != null && usuario.isAdmin);
    final isTecnico = !isAdmin && (auth.isTecnico || (usuario != null && usuario.isTecnico));
    final currentIdTecnico = usuario?.id ?? auth.idTecnico;
    final currentNombre = usuario?.nombre ?? auth.displayName;

    if (isTecnico) {
      await LocalDbService.instance.purgarOrdenesDeOtrosTecnicos(
        currentIdTecnico: currentIdTecnico,
        currentNombre: currentNombre,
        isAdmin: false,
      );
    }
    // Órdenes históricas que quedaron sin tipo de servicio → rellenar (solo vacíos)
    await LocalDbService.instance.parchearTiposServicioConocidos();

    List<Map<String, dynamic>> filterMem(List<Map<String, dynamic>> src) {
      if (!isTecnico) return src;
      final userNorm = normalizarTexto(currentNombre);
      return src.where((o) {
        final idTec = int.tryParse(o['id_tecnico']?.toString() ?? '');
        // ID match takes priority
        if (idTec != null && idTec > 0 && currentIdTecnico != null && currentIdTecnico > 0) {
          return idTec == currentIdTecnico;
        }
        // Name fallback with normalizarTexto
        final bool esMiOrden = normalizarTexto(o['tecnico'] as String? ?? '') == userNorm ||
                               normalizarTexto(o['tecnico_nombre'] as String? ?? '') == userNorm;
        if (esMiOrden) return true;
        final tec = normalizarTexto(o['tecnico'] as String? ?? o['tecnico_nombre'] as String? ?? '');
        if (tec.isEmpty || userNorm.isEmpty) return false;
        final tp = tec.split(RegExp(r'\s+')); final mp = userNorm.split(RegExp(r'\s+'));
        if (tp.length >= 2 && mp.length >= 2 && tp[0] == mp[0] && tp[1] != mp[1]) return false;
        return tec.contains(userNorm) || userNorm.contains(tec);
      }).toList();
    }

    final memFiltered = filterMem(sync.orders);

    if (memFiltered.isNotEmpty && _all.isEmpty) {
      if (mounted) {
        setState(() {
          _all = List<Map<String, dynamic>>.from(memFiltered);
          _loading = false;
        });
        await _applyFilters();
      }
    } else if (_all.isEmpty) {
      if (mounted) setState(() => _loading = true);
    }

    try {
      var list = isTecnico
          ? await LocalDbService.instance.getOsForTecnico(
              nombreTecnico: currentNombre,
              idTecnico: currentIdTecnico,
            )
          : await LocalDbService.instance.getAllOs();

      if (list.isEmpty && isTecnico) {
        final all = await LocalDbService.instance.getAllOs();
        if (all.isNotEmpty) {
          list = filterMem(all);
        }
      }

      if (mounted) {
        final mutableList = list.map((m) => Map<String, dynamic>.from(m)).toList();
        if (mutableList.isNotEmpty) {
          setState(() { _all = mutableList; _loading = false; });
          _actualizarListasFiltros();
          await _applyFilters();
        } else if (memFiltered.isNotEmpty) {
          setState(() { _all = memFiltered.map((m) => Map<String, dynamic>.from(m)).toList(); _loading = false; });
          _actualizarListasFiltros();
          await _applyFilters();
        } else if (_all.isNotEmpty) {
          // Resguardo de base local: no vaciar si ya tenemos datos en memoria
          setState(() { _loading = false; });
          _actualizarListasFiltros();
          await _applyFilters();
        } else {
          setState(() { _all = []; _loading = false; });
          _actualizarListasFiltros();
        }
      }
    } catch (e) {
      debugPrint('[Dashboard] Error en _loadLocal: $e');
      if (mounted) {
        if (memFiltered.isNotEmpty) {
          setState(() { _all = memFiltered.map((m) => Map<String, dynamic>.from(m)).toList(); _loading = false; });
          _actualizarListasFiltros();
          await _applyFilters();
        } else if (_all.isNotEmpty) {
          setState(() { _loading = false; });
          _actualizarListasFiltros();
          await _applyFilters();
        } else {
          setState(() { _all = []; _loading = false; });
          _actualizarListasFiltros();
        }
      }
    }
  }

  Future<void> _applyFilters() async {
    final now = DateTime.now();
    final auth = context.read<AuthService>();
    final usuario = AuthService.usuarioActual;
    final isAdmin = auth.isAdmin || (usuario != null && usuario.isAdmin);
    final isTecnico = !isAdmin && (auth.isTecnico || (usuario != null && usuario.isTecnico));
    final currentIdTecnico = usuario?.id ?? auth.idTecnico;
    final currentNombre = usuario?.nombre ?? auth.displayName;

    final params = _FilterParams(
      all: _all,
      periodo: _periodo,
      modalidad: _modalidad,
      tecnico: _tecnico,
      estado: _estado,
      quickStatus: _quickStatus,
      tipoServicio: _filtroTipoServicio,
      empresa: _filtroEmpresa,
      query: _query,
      nowYear: now.year,
      nowMonth: now.month,
      nowDay: now.day,
      isTecnico: isTecnico,
      currentTecnicoNombre: currentNombre,
      currentTecnicoId: currentIdTecnico,
      soloEntrenamiento: !isTecnico && _vistaEntrenamiento,
      excluirEntrenamiento: !isTecnico && !_vistaEntrenamiento,
    );

    final List<Map<String, dynamic>> result = _all.length > 20
        ? await compute(_filterIsolate, params)
        : _filterIsolate(params);

    if (mounted) setState(() => _filtered = result);
  }

  // ── Helpers de Estado de Ordenes ──────────────────────────────────────────
  static bool esCancelada(Map<String, dynamic> o) {
    final e = (o['estado'] ?? '').toString().trim().toUpperCase();
    final est = (o['estatus'] ?? '').toString().trim().toUpperCase();
    return e == 'CANCELADA' || e == 'CANCELADO' || est == 'CANCELADA' || est == 'CANCELADO';
  }

  static bool tieneDocumento(Map<String, dynamic> o) {
    if (esCancelada(o)) return false;
    final folioStr = (o['folio_os'] as String? ?? o['folio'] as String? ?? '').trim();
    final String? pdfPath = (o['pdf_path'] ?? o['pdf_path_local'])?.toString().trim();
    final String? pdfUrl = o['pdf_url']?.toString().trim();
    final bool hasPdfFlag = (o['has_pdf'] == 1 || o['has_pdf'] == '1' || o['has_pdf'] == true || o['pdf_subido'] == 1);
    // 1. Archivo físico existente en disco local (con tamaño válido)
    bool fileExiste = false;
    final String? localPath = o['pdf_path_local']?.toString().trim();
    if (localPath != null && localPath.isNotEmpty) {
      try {
        final f = File(localPath);
        fileExiste = f.existsSync() && f.lengthSync() > 500;
      } catch (_) {}
    }
    if (!fileExiste && pdfPath != null && pdfPath.isNotEmpty) {
      try {
        final f = File(pdfPath);
        fileExiste = f.existsSync() && f.lengthSync() > 500;
      } catch (_) {}
    }
    if (!fileExiste && folioStr.isNotEmpty) {
      fileExiste = LocalDbService.instance.checkPdfExistsOnDiskSync(folioStr, localPath ?? pdfPath);
    }
    if (fileExiste) return true;

    // 2. Base64 de PDF válido presente
    final bool hasB64 = (o['pdf_b64_local']?.toString().length ?? 0) > 100 || (o['pdf_base64']?.toString().length ?? 0) > 100;
    if (hasB64) return true;

    // 3. Confirmación explícita del servidor con URL de PDF real y bandera has_pdf
    if (hasPdfFlag && pdfUrl != null && pdfUrl.isNotEmpty && !pdfUrl.contains('null') && !pdfUrl.contains('404')) return true;

    // 4. Captura metrológica completa con firmas guardadas
    final metro = o['metrologia_data'] ?? o['rep_json'] ?? o['exac_json'];
    final bool tieneMetrologia = metro != null &&
        metro.toString().trim().isNotEmpty &&
        metro.toString().trim() != '{}' &&
        metro.toString().trim() != '[]' &&
        metro.toString().trim() != 'null';
    final bool hasFirmas = (o['firma_tecnico']?.toString().length ?? 0) > 20 || (o['firma_cliente']?.toString().length ?? 0) > 20;

    return (tieneMetrologia && hasFirmas);
  }

  /// Alias para retrocompatibilidad
  static bool tienePdfReal(Map<String, dynamic> orden) => tieneDocumento(orden);

  static bool sinIniciar(Map<String, dynamic> orden) => !tieneDocumento(orden);

  static bool esPendienteFirma(Map<String, dynamic> orden) {
    if (esCancelada(orden) || tienePdfReal(orden)) return false;
    final est = '${orden['estado'] ?? ''} ${orden['estatus'] ?? ''}'.toUpperCase();
    return orden['pendiente_firma'] == true ||
        orden['pendiente_firma'] == 1 ||
        est.contains('PENDIENTE_FIRMA') ||
        est.contains('PENDIENTE FIRMA');
  }

  // ── KPIs ─────────────────────────────────────────────────────────────────
  int get _kpiTotal => _filtered.length;

  int get _kpiProceso => _filtered.where((o) {
    if (tienePdfReal(o) || esCancelada(o)) return false;
    return true;
  }).length;

  int get _kpiCerrado => _filtered.where((o) => tienePdfReal(o)).length;

  int get _kpiFisico => _filtered.where((o) => esModalidadFisica(o['modalidad'] as String?)).length;

  List<String> get _tecnicos => _all
      .map((o) => o['tecnico'] as String? ?? '').where((t) => t.isNotEmpty)
      .toSet().toList()..sort();
  List<String> get _estados => _all
      .map((o) => o['estado'] as String? ?? '').where((e) => e.isNotEmpty)
      .toSet().toList()..sort();

  List<_OsGroup> _groupByLote(List<Map<String, dynamic>> list) {
    final Map<String, List<Map<String, dynamic>>> buckets = {};
    for (final os in list) {
      // Criterio estricto: únicamente agrupar cuando existe un id_lote explícito del servidor.
      // Las órdenes individuales (id_lote nulo o vacío) NUNCA se agrupan en lotes.
      final lote = ((os['id_lote'] as String?) ?? (os['lote'] as String?) ?? '').trim();
      String key;
      if (lote.isNotEmpty && lote.toLowerCase() != 'null' && lote.toLowerCase() != 'none') {
        key = lote;
      } else {
        key = 'solo_${os['folio_os'] ?? os['folio'] ?? os['local_id']}';
      }
      buckets.putIfAbsent(key, () => []).add(os);
    }
    return buckets.entries.map((e) {
      final isLote = !e.key.startsWith('solo_') && e.value.length > 1;
      final sortedItems = isLote
          ? ordenarFoliosLote<Map<String, dynamic>>(
              e.value,
              folioSelector: (m) => (m['folio_os'] ?? m['folio'] ?? '').toString(),
              ordenSelector: (m) => int.tryParse('${m['orden_en_lote'] ?? ''}'),
            )
          : e.value;
      return _OsGroup(loteKey: e.key, items: sortedItems, isLote: isLote);
    }).toList();
  }

  // ── Actions Handlers ──────────────────────────────────────────────────────
  /// True si la OS ya fue enviada al servidor (su PDF oficial vive en PostgreSQL).
  static bool _pdfEnServidor(Map<String, dynamic> os) {
    final st = (os['sync_check_status'] ?? '').toString().toUpperCase();
    final est = (os['estatus'] ?? os['estado'] ?? '').toString().toUpperCase();
    final hasPdf = os['has_pdf'] == 1 || os['has_pdf'] == '1' || os['has_pdf'] == true;
    final hasUrl = (os['pdf_url'] ?? '').toString().isNotEmpty;
    return st == 'SUBIDA_SERVIDOR' || st == 'AUDITADA_ADMIN' || st == 'ABIERTO' ||
        st == 'ENVIADA' || st == 'SINCRONIZADO' ||
        est.contains('CERRAD') || est.contains('COMPLET') ||
        hasPdf || hasUrl ||
        os['pdf_subido'] == 1 || os['pdf_subido'] == true;
  }

  /// Invalida la caché local y descarga la versión VIGENTE del PDF del servidor
  /// (p. ej. tras regenerar la firma en backend). Retorna la ruta nueva o null.
  Future<String?> _refrescarPdfDesdeServidor(Map<String, dynamic> os) async {
    final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    if (folio.isEmpty || !_pdfEnServidor(os)) return null;
    try {
      final conn = await Connectivity().checkConnectivity();
      if (!conn.any((r) => r != ConnectivityResult.none)) return null;
      final bytes = await ApiService.instance.fetchPdfFresco(folio);
      if (bytes == null) return null;

      // PRESERVACIÓN: NO borrar ni sobreescribir copias locales firmadas.
      // La versión del servidor se guarda en una caché de solo-visualización
      // separada (no registrada en SQLite ni usada para subir/enviar).
      final dir = await getApplicationDocumentsDirectory();
      final cacheDir = Directory('${dir.path}/pdfs_servidor_cache');
      if (!await cacheDir.exists()) await cacheDir.create(recursive: true);
      final safe = folio.replaceAll(RegExp(r'[\\/:*?"<>|]'), '_');
      final file = File('${cacheDir.path}/$safe.pdf');
      await file.writeAsBytes(bytes, flush: true, mode: FileMode.write);
      debugPrint('[Dashboard] PDF vigente del servidor de $folio → ${file.path} (${bytes.length} B, solo vista)');
      return file.path;
    } catch (e) {
      debugPrint('[Dashboard] No se pudo refrescar PDF de $folio: $e');
      return null;
    }
  }

  Future<void> _abrirPdf(BuildContext context, Map<String, dynamic> os) async {
    final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    final ctx = context;
    if (folio.isEmpty) return;

    if (!_OsListScreenState.tieneDocumento(os)) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('El formato aún no ha sido capturado ni generado en campo.'),
          backgroundColor: Color(0xFFD97706),
          duration: Duration(seconds: 4),
        ),
      );
      return;
    }

    // Si el dispositivo acaba de regenerar un PDF localmente (aún pendiente de subir),
    // priorizar esa versión local recién emitida en lugar de descargar una copia anterior del servidor.
    final memPath = (os['pdf_path_local'] as String? ?? '').trim();
    final tieneCambiosLocalesPendientes =
        os['is_dirty'] == 1 || os['is_dirty'] == true ||
        os['pdf_subido'] == 0 || os['pdf_subido'] == false;
    String? pathToOpen;
    if (tieneCambiosLocalesPendientes &&
        memPath.isNotEmpty &&
        File(memPath).existsSync() &&
        File(memPath).lengthSync() > 500) {
      pathToOpen = memPath;
    } else {
      // Si la OS ya está sincronizada en el servidor, mostrar siempre la versión vigente
      // descargada sin caché (evita abrir una copia local estancada).
      pathToOpen = await _refrescarPdfDesdeServidor(os);
    }

    if (pathToOpen == null && memPath.isNotEmpty && File(memPath).existsSync() && File(memPath).lengthSync() > 500) {
      pathToOpen = memPath;
    }

    if (pathToOpen == null) {
      try {
        final localOs = await LocalDbService.instance.getOsByFolio(folio);
        if (localOs != null) {
          final dbPath = (localOs['pdf_path_local'] as String? ?? '').trim();
          if (dbPath.isNotEmpty && File(dbPath).existsSync() && File(dbPath).lengthSync() > 500) {
            pathToOpen = dbPath;
            try { os['pdf_path_local'] = dbPath; } catch (_) {}
          } else {
            final b64 = localOs['pdf_b64_local'] as String?;
            if (b64 != null && b64.trim().isNotEmpty) {
              final docDir = await getApplicationDocumentsDirectory();
              final pdfDir = Directory('${docDir.path}/pdfs');
              if (!await pdfDir.exists()) await pdfDir.create(recursive: true);
              final sf = sanitizarFolioArchivo(folio);
              final restored = File('${pdfDir.path}/$sf.pdf');
              await restored.writeAsBytes(base64Decode(b64.trim()), flush: true, mode: FileMode.write);
              if (restored.existsSync() && restored.lengthSync() > 500) {
                pathToOpen = restored.path;
                try { os['pdf_path_local'] = restored.path; } catch (_) {}
                await LocalDbService.instance.updatePdfPathLocal(folio, restored.path);
              }
            }
          }
        }
      } catch (e) {
        debugPrint('[Dashboard] Error revisando SQLite para PDF de $folio: $e');
      }
    }

    if (pathToOpen == null) {
      final diskPath = await LocalDbService.instance.resolvePdfPathFromDisk(folio);
      if (diskPath != null && File(diskPath).existsSync() && File(diskPath).lengthSync() > 500) {
        pathToOpen = diskPath;
        try { os['pdf_path_local'] = diskPath; } catch (_) {}
      }
    }

    if (pathToOpen != null && File(pathToOpen).existsSync()) {
      try {
        final openRes = await OpenFilex.open(pathToOpen);
        if (openRes.type == ResultType.noAppToOpen || openRes.type == ResultType.error) {
          if (ctx.mounted) {
            ctx.push('/pdf-viewer', extra: {
              'pdfPath': pathToOpen,
              'pdfBytes': File(pathToOpen).readAsBytesSync(),
              'folio': folio,
            });
          }
        }
      } catch (_) {
        if (ctx.mounted) {
          ctx.push('/pdf-viewer', extra: {
            'pdfPath': pathToOpen,
            'pdfBytes': File(pathToOpen).readAsBytesSync(),
            'folio': folio,
          });
        }
      }
      return;
    }

    final connResults = await Connectivity().checkConnectivity();
    final isOnline = connResults.any((r) => r != ConnectivityResult.none);

    if (!isOnline) {
      if (ctx.mounted) {
        ScaffoldMessenger.of(ctx).showSnackBar(
          const SnackBar(
            content: Text('El archivo no está en este dispositivo y no hay conexión a internet.'),
            backgroundColor: _kCarmineRed,
            duration: Duration(seconds: 4),
          ),
        );
      }
      return;
    }

    try {
      if (ctx.mounted) {
        ScaffoldMessenger.of(ctx).showSnackBar(
          const SnackBar(
            content: Row(
              children: [
                SizedBox(
                  width: 16, height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                ),
                SizedBox(width: 10),
                Text('Descargando PDF oficial desde el servidor...'),
              ],
            ),
            duration: Duration(seconds: 3),
            backgroundColor: Color(0xFF2563EB),
          ),
        );
      }

      final safeFolDl = sanitizarFolioArchivo(folio);
      final downloadedPath = await ApiService.instance.downloadPdf(
        '/api/v1/ordenes/${Uri.encodeComponent(folio)}/download-pdf',
        targetFileName: '$safeFolDl.pdf',
      );

      await LocalDbService.instance.updatePdfPathLocal(folio, downloadedPath);
      try {
        os['pdf_path_local'] = downloadedPath;
      } catch (_) {}

      if (ctx.mounted) {
        final bytes = await File(downloadedPath).readAsBytes();
        ctx.push('/pdf-viewer', extra: {
          'pdfPath': downloadedPath,
          'pdfBytes': bytes,
          'folio': folio,
        });
      }
    } catch (e) {
      if (ctx.mounted) {
        final openedLocal = await _abrirFallbackLocalPdf(
          ctx,
          folio,
          os,
          reason: e.toString().contains('404')
              ? 'Vista local — pendiente de sincronizar con servidor'
              : 'Vista local — sin conexión con servidor',
        );
        if (openedLocal) return;
      }
      if (e.toString().contains('404')) {
        if (ctx.mounted) {
          ScaffoldMessenger.of(ctx).showSnackBar(
            SnackBar(
              backgroundColor: Colors.orange.shade800,
              content: Text('La orden $folio aún no tiene PDF en servidor ni copia local. Los datos capturados se conservan intactos.'),
              duration: const Duration(seconds: 4),
            ),
          );
        }
        return;
      }
      if (e.toString().contains('read-only')) {
        final diskPath = await LocalDbService.instance.resolvePdfPathFromDisk(folio);
        if (diskPath != null && File(diskPath).existsSync() && ctx.mounted) {
          final bytes = await File(diskPath).readAsBytes();
          ctx.push('/pdf-viewer', extra: {
            'pdfPath': diskPath,
            'pdfBytes': bytes,
            'folio': folio,
          });
          return;
        }
      }
      if (ctx.mounted) {
        showDialog(
          context: ctx,
          builder: (dialogCtx) => AlertDialog(
            title: const Text('PDF no disponible'),
            content: Text(
              'No se pudo recuperar el PDF de la orden $folio.\n\n$e',
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.of(dialogCtx).pop(),
                child: const Text('Entendido'),
              ),
              ElevatedButton.icon(
                style: ElevatedButton.styleFrom(
                  backgroundColor: const Color(0xFF2563EB),
                  foregroundColor: Colors.white,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                ),
                onPressed: () {
                  Navigator.of(dialogCtx).pop();
                  PdfStorageService.instance.subirRespaldoManual(
                    context: ctx,
                    folio: folio,
                    osData: os,
                  );
                },
                icon: const Icon(Icons.file_upload_outlined, size: 16),
                label: const Text('Vincular PDF Manual'),
              ),
            ],
          ),
        );
      }
    }
  }

  Future<bool> _abrirFallbackLocalPdf(
    BuildContext ctx,
    String folio,
    Map<String, dynamic> os, {
    String reason = 'Vista local — pendiente de sincronizar con servidor',
  }) async {
    try {
      String? localPath;
      final memP = (os['pdf_path_local'] as String? ?? '').trim();
      if (memP.isNotEmpty && File(memP).existsSync() && File(memP).lengthSync() > 500) {
        localPath = memP;
      }
      final localOs = await LocalDbService.instance.getOsByFolio(folio);
      if (localPath == null && localOs != null) {
        final dbP = (localOs['pdf_path_local'] as String? ?? '').trim();
        if (dbP.isNotEmpty && File(dbP).existsSync() && File(dbP).lengthSync() > 500) {
          localPath = dbP;
        } else {
          final b64 = (localOs['pdf_b64_local'] as String? ?? '').trim();
          if (b64.isNotEmpty) {
            final docDir = await getApplicationDocumentsDirectory();
            final pdfDir = Directory('${docDir.path}/pdfs');
            if (!await pdfDir.exists()) await pdfDir.create(recursive: true);
            final sf2 = sanitizarFolioArchivo(folio);
            final restored = File('${pdfDir.path}/$sf2.pdf');
            await restored.writeAsBytes(base64Decode(b64), flush: true, mode: FileMode.write);
            if (restored.existsSync() && restored.lengthSync() > 500) {
              localPath = restored.path;
            }
          }
        }
      }
      localPath ??= await LocalDbService.instance.resolvePdfPathFromDisk(folio);

      // Si no existe archivo en disco aún, regenerar en memoria local desde SQLite si hay datos/firma
      if (localPath == null || !File(localPath).existsSync() || File(localPath).lengthSync() <= 500) {
        final src = <String, dynamic>{...os, ...?localOs};
        final fTec = (src['firma_tecnico'] ?? '').toString().trim();
        final fCli = (src['firma_cliente'] ?? src['firma_cliente_b64'] ?? '').toString().trim();
        List<Map<String, dynamic>> _decList(dynamic raw) {
          if (raw == null) return const [];
          try {
            final dec = raw is String ? jsonDecode(raw) : raw;
            if (dec is List) {
              return dec.whereType<Map>().map((m) => Map<String, dynamic>.from(m)).toList();
            }
          } catch (_) {}
          return const [];
        }
        final repRows = _decList(src['rep_json']);
        final excRows = _decList(src['exc_json']);
        final exacRows = _decList(src['exac_json']);
        if (fCli.isNotEmpty || repRows.isNotEmpty || excRows.isNotEmpty || exacRows.isNotEmpty) {
          final gen = await PdfService.instance.generarPdfFinal(
            osData: src,
            repRows: repRows,
            excRows: excRows,
            exacRows: exacRows,
            firmaTecBase64: fTec.isNotEmpty ? fTec : null,
            firmaCliBase64: fCli.isNotEmpty ? fCli : null,
            modoPreviewSinFirma: fCli.isEmpty,
          );
          if (File(gen).existsSync() && File(gen).lengthSync() > 500) {
            localPath = gen;
          }
        }
      }

      if (localPath == null || !File(localPath).existsSync() || File(localPath).lengthSync() <= 500) {
        return false;
      }
      if (!ctx.mounted) return true;
      ScaffoldMessenger.of(ctx).showSnackBar(
        SnackBar(
          backgroundColor: const Color(0xFFD97706),
          content: Text(reason),
          duration: const Duration(seconds: 4),
        ),
      );
      try {
        final openRes = await OpenFilex.open(localPath);
        if ((openRes.type == ResultType.noAppToOpen || openRes.type == ResultType.error) && ctx.mounted) {
          ctx.push('/pdf-viewer', extra: {
            'pdfPath': localPath,
            'pdfBytes': File(localPath).readAsBytesSync(),
            'folio': folio,
          });
        }
      } catch (_) {
        if (ctx.mounted) {
          ctx.push('/pdf-viewer', extra: {
            'pdfPath': localPath,
            'pdfBytes': File(localPath).readAsBytesSync(),
            'folio': folio,
          });
        }
      }
      return true;
    } catch (e) {
      debugPrint('[Dashboard] Fallback local PDF error para $folio: $e');
      return false;
    }
  }

  Future<void> _descargarPdfConNomenclatura(BuildContext context, Map<String, dynamic> os) async {
    final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    if (folio.isEmpty) return;

    if (!_OsListScreenState.tieneDocumento(os)) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('El formato aún no ha sido capturado ni generado en campo.'),
          backgroundColor: Color(0xFFD97706),
          duration: Duration(seconds: 4),
        ),
      );
      return;
    }

    // Priorizar el PDF local si acaba de regenerarse y aún no termina de subirse;
    // de lo contrario descargar siempre la versión fresca del servidor.
    final memLocalPath = (os['pdf_path_local'] as String? ?? '').trim();
    final localMasNuevo =
        (os['is_dirty'] == 1 || os['is_dirty'] == true || os['pdf_subido'] == 0 || os['pdf_subido'] == false) &&
        memLocalPath.isNotEmpty &&
        File(memLocalPath).existsSync() &&
        File(memLocalPath).lengthSync() > 500;
    final fresco = localMasNuevo ? memLocalPath : await _refrescarPdfDesdeServidor(os);
    if (!context.mounted) return;

    String? sourcePath = fresco ?? (memLocalPath.isNotEmpty ? memLocalPath : null);
    if (sourcePath == null || sourcePath.isEmpty || !File(sourcePath).existsSync() || File(sourcePath).lengthSync() < 100) {
      try {
        final safeFol2 = sanitizarFolioArchivo(folio);
        final downloaded = await ApiService.instance.downloadPdf(
          '/api/v1/ordenes/${Uri.encodeComponent(folio)}/download-pdf',
          targetFileName: '$safeFol2.pdf',
        );
        if (File(downloaded).existsSync() && File(downloaded).lengthSync() > 100) {
          sourcePath = downloaded;
          await LocalDbService.instance.updatePdfPathLocal(folio, downloaded);
          os['pdf_path_local'] = downloaded;
        }
      } catch (e) {
        if (context.mounted) {
          final openedLocal = await _abrirFallbackLocalPdf(
            context,
            folio,
            os,
            reason: e.toString().contains('404')
                ? 'Vista local — pendiente de sincronizar con servidor'
                : 'Vista local — sin conexión con servidor',
          );
          if (openedLocal) return;
        }
        if (e.toString().contains('404')) {
          if (context.mounted) {
            ScaffoldMessenger.of(context).showSnackBar(
              SnackBar(
                backgroundColor: Colors.orange.shade800,
                content: Text('La orden $folio aún no tiene PDF en servidor ni copia local. Los datos capturados se conservan intactos.'),
                duration: const Duration(seconds: 4),
              ),
            );
          }
          return;
        }
      }
    }

    if (sourcePath == null || sourcePath.isEmpty || !File(sourcePath).existsSync() || File(sourcePath).lengthSync() < 100) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('El formato aún no ha sido capturado ni generado en campo.'),
          backgroundColor: Color(0xFFD97706),
          duration: Duration(seconds: 4),
        ),
      );
      return;
    }

    await PdfStorageService.instance.exportToDownloads(
      folio: folio,
      cliente: (os['cliente'] ?? os['razon_social'] ?? os['cliente_nombre'])?.toString(),
      idIndicador: (os['id_indicador'] ?? os['id_instrumento'] ?? os['no_serie'])?.toString(),
      tipoServicio: (os['tipo_servicio'] ?? os['servicio'])?.toString(),
      osData: os,
      sourcePdfPath: sourcePath,
      context: context,
    );
  }

  void _mostrarDialogoRehacerToma(BuildContext context, Map<String, dynamic> os) {
    final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    showDialog<void>(
      context: context,
      builder: (dialogCtx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: Row(
          children: [
            const Icon(Icons.edit_note_rounded, color: Color(0xFFF57C00), size: 28),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                'Reabrir toma: $folio',
                style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
              ),
            ),
          ],
        ),
        content: Text(
          '¿Deseas rehacer y corregir la orden $folio?\n\n'
          '• Se desbloqueará la captura conservando las pruebas técnicas y datos del equipo.\n'
          '• Se limpiará la firma previa del cliente y se invalidará el PDF anterior (local y servidor).\n'
          '• Antes de volver a firmar podrás revisar la Vista Previa del nuevo PDF y al finalizar se sobrescribirá el PDF definitivo.',
          style: const TextStyle(fontSize: 13, height: 1.4),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogCtx).pop(),
            child: const Text('Cancelar'),
          ),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFFC8102E),
              foregroundColor: Colors.white,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            ),
            icon: const Icon(Icons.edit_outlined, size: 16),
            label: const Text('Rehacer y Editar'),
            onPressed: () async {
              Navigator.of(dialogCtx).pop();
              final syncSvc = context.read<SyncService>();
              await syncSvc.rehacerOrdenYSincronizar(folio, os);

              final editOs = Map<String, dynamic>.from(os);
              editOs['estado'] = 'EN_PROCESO';
              editOs['estatus'] = 'EN_PROCESO';
              editOs['firma_cliente'] = null;
              editOs['firma_cliente_b64'] = null;
              editOs['pdf_path_local'] = null;
              editOs['pdf_path'] = null;
              editOs['pdf_b64_local'] = null;
              editOs['pdf_url'] = null;
              editOs['has_pdf'] = 0;
              editOs['pdf_subido'] = 0;
              editOs['correo_enviado'] = 0;
              editOs['email_enviado'] = 0;
              editOs['reabierta_rehacer'] = true;

              try {
                os['estado'] = 'EN_PROCESO';
                os['estatus'] = 'EN_PROCESO';
                os['firma_cliente'] = null;
                os['firma_cliente_b64'] = null;
                os['pdf_path_local'] = null;
                os['pdf_path'] = null;
                os['pdf_b64_local'] = null;
                os['pdf_url'] = null;
                os['has_pdf'] = 0;
                os['pdf_subido'] = 0;
                os['correo_enviado'] = 0;
                os['email_enviado'] = 0;
              } catch (_) {}

              if (!context.mounted) return;
              await navegarCapturaSegunTipo(context, editOs);
              if (mounted) {
                await _loadLocal();
              }
            },
          ),
        ],
      ),
    );
  }

  Future<void> _mostrarDialogoEliminarDatosDesdeCero(BuildContext context, Map<String, dynamic> os) async {
    final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
    if (folio.isEmpty) return;

    final confirmar = await showDialog<bool>(
      context: context,
      builder: (dialogCtx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: Row(
          children: [
            const Icon(Icons.warning_amber_rounded, color: Color(0xFFC62828), size: 28),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                'Reiniciar orden: $folio',
                style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
              ),
            ),
          ],
        ),
        content: const Text(
          '¿Deseas reiniciar por completo esta orden? Se borrarán todas las lecturas (Repetibilidad, Excentricidad, Exactitud), dictamen y firmas guardadas para comenzar desde cero.',
          style: TextStyle(fontSize: 13, height: 1.4),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogCtx).pop(false),
            child: const Text('Cancelar'),
          ),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFFC62828),
              foregroundColor: Colors.white,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            ),
            icon: const Icon(Icons.delete_forever_rounded, size: 16),
            label: const Text('Eliminar datos desde 0'),
            onPressed: () => Navigator.of(dialogCtx).pop(true),
          ),
        ],
      ),
    );

    if (confirmar != true) return;

    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text('Reiniciando orden $folio...'),
        duration: const Duration(seconds: 2),
      ),
    );

    final syncService = context.read<SyncService>();
    final ok = await syncService.resetearOrdenDesdeCero(folio, os);

    if (context.mounted) {
      if (ok) {
        // Recargar la lista local de órdenes para refrescar la pantalla y contadores
        await _loadLocal();

        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            backgroundColor: Color(0xFF2E7D32),
            content: Text('Orden reiniciada correctamente. Lista para nueva captura.'),
          ),
        );
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFFC62828),
            content: Text('No se pudo resetear la orden $folio por completo.'),
          ),
        );
      }
    }
  }

  Future<void> _mostrarDialogoReasignarOrden(BuildContext context, Map<String, dynamic> os) async {
    final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
    if (folio.isEmpty) return;
    final tecnicos = await LocalDbService.instance.getCatalogoTecnicos();
    if (!context.mounted) return;
    if (tecnicos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Sincroniza catálogos para ver la lista de técnicos.')),
      );
      return;
    }

    int? tecSel = int.tryParse('${os['id_tecnico'] ?? ''}');
    if (tecSel == null || !tecnicos.any((t) => int.tryParse('${t['id']}') == tecSel)) {
      tecSel = int.tryParse('${tecnicos.first['id']}');
    }
    String modSel = (os['modalidad'] ?? 'Digital').toString().trim();
    if (modSel.toUpperCase().contains('FISIC')) {
      modSel = 'Físico';
    } else if (modSel.toUpperCase().contains('HIBRID')) {
      modSel = 'Híbrido';
    } else {
      modSel = 'Digital';
    }
    bool saving = false;

    final updated = await showDialog<bool>(
      context: context,
      builder: (dlgCtx) => StatefulBuilder(
        builder: (ctx, setDlg) {
          final dc = PesaColors.of(ctx);
          return AlertDialog(
            backgroundColor: dc.surface,
            surfaceTintColor: Colors.transparent,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: dc.border),
            ),
            title: Text('Reasignar $folio', style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: dc.textPrimary)),
            content: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                DropdownButtonFormField<int>(
                  value: tecSel,
                  decoration: const InputDecoration(labelText: 'Técnico Asignado'),
                  items: tecnicos.map((t) {
                    final id = int.tryParse('${t['id']}') ?? 0;
                    final nom = (t['nombre'] ?? t['nombre_completo'] ?? 'Técnico').toString();
                    return DropdownMenuItem<int>(value: id, child: Text(nom));
                  }).toList(),
                  onChanged: (v) => setDlg(() => tecSel = v),
                ),
                const SizedBox(height: 12),
                DropdownButtonFormField<String>(
                  value: modSel,
                  decoration: const InputDecoration(labelText: 'Modalidad'),
                  items: const ['Digital', 'Físico', 'Híbrido']
                      .map((m) => DropdownMenuItem<String>(value: m, child: Text(m)))
                      .toList(),
                  onChanged: (v) {
                    if (v != null) setDlg(() => modSel = v);
                  },
                ),
              ],
            ),
            actions: [
              TextButton(
                onPressed: saving ? null : () => Navigator.of(dlgCtx).pop(false),
                child: const Text('Cancelar'),
              ),
              ElevatedButton(
                onPressed: saving || tecSel == null
                    ? null
                    : () async {
                        setDlg(() => saving = true);
                        try {
                          await ApiService.instance.asignarOrdenAdmin(
                            folio,
                            idTecnico: tecSel!,
                            modalidad: modSel,
                          );
                          if (context.mounted) Navigator.of(dlgCtx).pop(true);
                        } catch (e) {
                          setDlg(() => saving = false);
                          if (context.mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(backgroundColor: _kCarmineRed, content: Text('Error al reasignar: $e')),
                            );
                          }
                        }
                      },
                child: Text(saving ? 'Guardando...' : 'Reasignar Orden'),
              ),
            ],
          );
        },
      ),
    );

    if (updated == true && context.mounted) {
      await _sincronizarOrdenesServidor();
      await _loadLocal();
    }
  }

  /// Admin: asigna a un técnico únicamente para recabar la firma del cliente
  /// (individual o por lote) SIN modificar jamás al técnico responsable original ni su firma.
  Future<void> _mostrarDialogoAsignarRecabarFirma(
    BuildContext context, {
    Map<String, dynamic>? os,
    String? idLote,
    List<Map<String, dynamic>>? loteItems,
  }) async {
    final bool esLote = (idLote != null && idLote.trim().isNotEmpty);
    final String folio = ((os?['folio_os'] ?? os?['folio']) as String? ?? '').trim();
    if (!esLote && folio.isEmpty) return;

    final tecnicos = await LocalDbService.instance.getCatalogoTecnicos();
    if (!context.mounted) return;
    if (tecnicos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Sincroniza catálogos para ver la lista de técnicos.')),
      );
      return;
    }

    final Map<String, dynamic>? ref = os ?? (loteItems != null && loteItems.isNotEmpty ? loteItems.first : null);
    final String tecOriginal = (ref?['tecnico'] ?? ref?['tecnico_nombre'] ?? 'Técnico original').toString().trim();
    int? tecSel = int.tryParse('${ref?['tecnico_recaba_firma_id'] ?? ''}');
    if (tecSel == null || !tecnicos.any((t) => int.tryParse('${t['id']}') == tecSel)) {
      tecSel = int.tryParse('${tecnicos.first['id']}');
    }
    bool saving = false;

    final String objetivoTitulo = esLote
        ? 'Lote (${loteItems?.length ?? 0} órdenes)'
        : folio;

    final updated = await showDialog<bool>(
      context: context,
      builder: (dlgCtx) => StatefulBuilder(
        builder: (ctx, setDlg) {
          final dc = PesaColors.of(ctx);
          return AlertDialog(
            backgroundColor: dc.surface,
            surfaceTintColor: Colors.transparent,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(14),
              side: BorderSide(color: dc.border),
            ),
            title: Text(
              'Asignar para recabar firma · $objetivoTitulo',
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: dc.textPrimary),
            ),
            content: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: dc.surfaceMuted,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: dc.border),
                    ),
                    child: Text(
                      'El técnico responsable original ($tecOriginal) y su firma NO se modificarán; el técnico elegido solo recabará la firma del cliente en planta.',
                      style: TextStyle(fontSize: 12.5, color: dc.textPrimary, height: 1.35),
                    ),
                  ),
                  const SizedBox(height: 14),
                  DropdownButtonFormField<int>(
                    value: tecSel,
                    decoration: const InputDecoration(
                      labelText: 'Técnico que recabará la firma del cliente',
                    ),
                    items: tecnicos.map((t) {
                      final id = int.tryParse('${t['id']}') ?? 0;
                      final nom = (t['nombre'] ?? t['nombre_completo'] ?? 'Técnico').toString();
                      return DropdownMenuItem<int>(value: id, child: Text(nom));
                    }).toList(),
                    onChanged: (v) => setDlg(() => tecSel = v),
                  ),
                ],
              ),
            ),
            actions: [
              TextButton(
                onPressed: saving ? null : () => Navigator.of(dlgCtx).pop(false),
                child: const Text('Cancelar'),
              ),
              ElevatedButton(
                style: ElevatedButton.styleFrom(
                  backgroundColor: _kCarmineRed,
                  foregroundColor: Colors.white,
                  elevation: 0,
                ),
                onPressed: saving || tecSel == null
                    ? null
                    : () async {
                        setDlg(() => saving = true);
                        try {
                          final selObj = tecnicos.firstWhere(
                            (t) => int.tryParse('${t['id']}') == tecSel,
                            orElse: () => <String, dynamic>{},
                          );
                          final selNom = (selObj['nombre'] ?? selObj['nombre_completo'] ?? '').toString().trim();
                          final syncSvc = context.read<SyncService>();
                          if (esLote) {
                            await syncSvc.asignarParaRecabarFirmaLoteYSincronizar(
                              idLote: idLote.trim(),
                              tecnicoId: tecSel!,
                              tecnicoNombre: selNom,
                            );
                          } else {
                            await syncSvc.asignarParaRecabarFirmaOrdenYSincronizar(
                              folio: folio,
                              tecnicoId: tecSel!,
                              tecnicoNombre: selNom,
                            );
                          }
                          if (context.mounted) Navigator.of(dlgCtx).pop(true);
                        } catch (e) {
                          setDlg(() => saving = false);
                          if (context.mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                backgroundColor: _kCarmineRed,
                                content: Text('Error al asignar firma: $e'),
                              ),
                            );
                          }
                        }
                      },
                child: Text(saving ? 'Asignando...' : 'Asignar para recabar firma'),
              ),
            ],
          );
        },
      ),
    );

    if (updated == true && context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: const Color(0xFF1A7F64),
          content: Text(
            'Asignado para recabar firma en $objetivoTitulo. Técnico responsable original ($tecOriginal) preservado.',
          ),
        ),
      );
      await _loadLocal();
    }
  }

  Future<void> _subirPdfManual(BuildContext context, Map<String, dynamic> os) async {
    final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
    if (folio.isEmpty) return;

    try {
      final result = await FilePicker.platform.pickFiles(
        type: FileType.custom,
        allowedExtensions: ['pdf'],
      );

      if (result == null || result.files.isEmpty) return;
      final pickedPath = result.files.single.path;
      if (pickedPath == null || pickedPath.isEmpty) return;

      final pickedFile = File(pickedPath);
      if (!await pickedFile.exists()) {
        if (context.mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('El archivo seleccionado no existe.')),
          );
        }
        return;
      }

      final appDocDir = await getApplicationDocumentsDirectory();
      final pdfsDir = Directory('${appDocDir.path}/Pesa_PDFs');
      if (!await pdfsDir.exists()) {
        await pdfsDir.create(recursive: true);
      }

      final safeFolio = folio.replaceAll(RegExp(r'[\\/:*?"<>|]'), '_');
      final targetFile = File('${pdfsDir.path}/$safeFolio.pdf');
      final targetBytes = await pickedFile.readAsBytes();
      await targetFile.writeAsBytes(targetBytes, flush: true);

      final pdfB64 = base64Encode(targetBytes);

      // Guardar en SQLite local
      await LocalDbService.instance.saveManualPdf(
        folio,
        targetFile.path,
        pdfB64: pdfB64,
      );

      // Actualizar estado en memoria reactivo
      if (context.mounted) {
        context.read<SyncService>().updateLocalOrder(folio, {
          'pdf_path_local': targetFile.path,
          'pdf_b64_local': pdfB64,
          'estado': 'Cerrado',
          'estatus': 'Cerrado',
          'sync_status': 'PENDIENTE',
          'is_dirty': 1,
          'has_pdf': 1,
          'pdf_tipo': 'MANUAL',
        });

        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFF1D1D1F),
            content: Text('PDF manual asignado a $folio. Subiendo al servidor...'),
          ),
        );
      }

      // Subida inmediata hacia Render / PostgreSQL
      try {
        final uploadOk = await ApiService.instance.uploadPdf(
          folio,
          targetFile,
          osId: os['local_id'] as int?,
        ).timeout(const Duration(seconds: 20));

        if (uploadOk) {
          await LocalDbService.instance.markPdfSubido(
            os['local_id'] as int? ?? 0,
            folio: folio,
          );
          await LocalDbService.instance.clearDirty(folio);
          if (context.mounted) {
            context.read<SyncService>().updateLocalOrder(folio, {
              'is_dirty': 0,
              'sync_status': 'SINCRONIZADO',
              'sync_check_status': 'SUBIDA_SERVIDOR',
              'pdf_subido': 1,
            });
            ScaffoldMessenger.of(context).showSnackBar(
              SnackBar(
                backgroundColor: const Color(0xFF1D1D1F),
                content: Text('PDF de $folio sincronizado correctamente en el servidor.'),
              ),
            );
          }
        }
      } catch (e) {
        debugPrint('[MANUAL PDF] Subida inmediata falló (se enviará en sync PUSH): $e');
      }
    } catch (e) {
      debugPrint('[MANUAL PDF] Error al seleccionar/guardar PDF: $e');
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFFC62828),
            content: Text('Error al cargar PDF: $e'),
          ),
        );
      }
    }
  }

  /// Función universal de captura y envío de correo para órdenes individuales y lotes
  Future<void> _procesarEnvioCorreo({required dynamic item, required bool esLote}) async {
    if (_estaEnviandoEmail) {
      debugPrint('[ENVIO CORREO] Clic ignorado: despacho de correo en progreso.');
      return;
    }
    try {
      await _procesarEnvioCorreoImpl(item: item, esLote: esLote);
    } catch (e, st) {
      debugPrint('[ENVIO CORREO] Error no controlado: $e\n$st');
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: const Color(0xFFD97706),
            content: Text('No se pudo procesar el envío de correo: $e'),
          ),
        );
      }
    }
  }

  Future<void> _procesarEnvioCorreoImpl({required dynamic item, required bool esLote}) async {
    List<Map<String, dynamic>> items = [];
    String loteId = '';
    String folio = '';

    String folioDe(dynamic m) {
      if (m is Map) {
        return ((m['folio_os'] ?? m['folio'])?.toString() ?? '').trim();
      }
      return m?.toString().trim() ?? '';
    }

    if (esLote) {
      if (item is _OsGroup) {
        items = item.items.map((m) => Map<String, dynamic>.from(m)).toList();
        final rawLote = items.isNotEmpty
            ? (items.first['id_lote'] ?? items.first['lote'])?.toString().trim()
            : null;
        if (rawLote != null && rawLote.isNotEmpty) {
          loteId = rawLote;
        } else if (item.loteKey.isNotEmpty && !item.loteKey.startsWith('solo_')) {
          loteId = item.loteKey;
        }
      } else if (item is Map) {
        final itemMap = Map<String, dynamic>.from(item);
        final rawLote = (itemMap['id_lote'] ?? itemMap['lote'] ?? itemMap['id'] ?? itemMap['lote_id'])?.toString().trim();
        if (rawLote != null && rawLote.isNotEmpty) {
          loteId = rawLote;
        }
        if (itemMap['ordenes'] is List) {
          items = (itemMap['ordenes'] as List)
              .map((e) => e is Map ? Map<String, dynamic>.from(e) : <String, dynamic>{'folio': e.toString()})
              .toList();
        } else if (itemMap['hijos'] is List) {
          items = (itemMap['hijos'] as List)
              .map((e) => e is Map ? Map<String, dynamic>.from(e) : <String, dynamic>{'folio': e.toString()})
              .toList();
        } else if (itemMap['items'] is List) {
          items = (itemMap['items'] as List)
              .map((e) => e is Map ? Map<String, dynamic>.from(e) : <String, dynamic>{'folio': e.toString()})
              .toList();
        }
        if (items.isEmpty && loteId.isNotEmpty) {
          items = _filtered
              .where((o) => (o['id_lote'] ?? o['lote'])?.toString().trim() == loteId)
              .map((m) => Map<String, dynamic>.from(m))
              .toList();
        }
      }

      List<String> folios = items.map(folioDe).where((f) => f.isNotEmpty).toList();

      // Búsqueda de respaldo en SQLite si folios viene vacío
      if (folios.isEmpty) {
        final cliente = (item is Map
            ? (item['cliente'] ?? '')
            : (item is _OsGroup && item.items.isNotEmpty ? item.items.first['cliente'] : ''))?.toString().trim() ?? '';
        final fecha = (item is Map
            ? (item['fecha_servicio'] ?? item['fecha_os'] ?? item['fecha'] ?? '')
            : (item is _OsGroup && item.items.isNotEmpty
                ? (item.items.first['fecha_servicio'] ?? item.items.first['fecha_os'] ?? item.items.first['fecha'] ?? '')
                : ''))?.toString().split('T').first.trim() ?? '';
        final sqlRows = await LocalDbService.instance.obtenerFoliosPorLoteOCliente(
          loteId: loteId,
          cliente: cliente,
          fecha: fecha,
        );
        if (sqlRows.isNotEmpty) {
          items = sqlRows.map((m) => Map<String, dynamic>.from(m)).toList();
          folios = items.map(folioDe).where((f) => f.isNotEmpty).toList();
        }
      }

      if (loteId.isEmpty && folios.isNotEmpty) {
        loteId = 'LOTE-${folios.first}';
      }
      folio = loteId;

      if (folios.isEmpty && items.isEmpty) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('No se pudo identificar el lote (sin id de lote u órdenes).')),
          );
        }
        return;
      }
    } else {
      final Map<String, dynamic> osMap;
      if (item is Map) {
        osMap = Map<String, dynamic>.from(item);
      } else if (item is _OsGroup && item.items.isNotEmpty) {
        osMap = Map<String, dynamic>.from(item.items.first);
      } else {
        return;
      }
      items = [Map<String, dynamic>.from(osMap)];
      folio = ((osMap['folio_os'] ?? osMap['folio']) as String? ?? '').trim();
      loteId = '';
      if (folio.isEmpty) return;
    }

    // REGLA ESTRICTA DE LOTES Y ÓRDENES SOBRANTES:
    // 1) Las órdenes CANCELADAS nunca se adjuntan ni aparecen en el correo.
    // 2) Si en un lote hay completadas > 0 y pendientes sin usar > 0, ofrecer
    //    Cierre Inteligente en 1 Toque para descartar las sobrantes y enviar las listas.
    final List<Map<String, dynamic>> itemsBase =
        esLote ? await _hijasLoteDesdeSqlite(loteId, items) : items;

    final vistosUnicos = <String>{};
    final List<Map<String, dynamic>> itemsUnicos = [];
    for (final o in itemsBase) {
      final f = folioDe(o);
      if (f.isNotEmpty && vistosUnicos.add(f)) {
        itemsUnicos.add(o);
      }
    }

    // Ordenar naturalmente del 1 al N por número de folio
    int compararFolioNatural(String a, String b) {
      final reg = RegExp(r'(\d+|\D+)');
      final pa = reg.allMatches(a.toUpperCase()).map((m) => m.group(0)!).toList();
      final pb = reg.allMatches(b.toUpperCase()).map((m) => m.group(0)!).toList();
      final len = pa.length < pb.length ? pa.length : pb.length;
      for (int i = 0; i < len; i++) {
        final na = int.tryParse(pa[i]);
        final nb = int.tryParse(pb[i]);
        final cmp = (na != null && nb != null) ? na.compareTo(nb) : pa[i].compareTo(pb[i]);
        if (cmp != 0) return cmp;
      }
      return pa.length.compareTo(pb.length);
    }

    itemsUnicos.sort((a, b) => compararFolioNatural(folioDe(a), folioDe(b)));

    int canceladasCount = itemsUnicos.where(esCancelada).length;
    final List<Map<String, dynamic>> activas = itemsUnicos.where((o) => !esCancelada(o)).toList();
    final List<Map<String, dynamic>> completadas = activas.where(tieneDocumento).toList();
    final List<Map<String, dynamic>> pendientes = activas.where((o) => !tieneDocumento(o)).toList();

    if (!esLote && itemsUnicos.isNotEmpty && esCancelada(itemsUnicos.first)) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Esta orden fue marcada como no utilizada (Cancelada) y no se envía por correo.'),
            backgroundColor: PesaColors.textSecondary,
          ),
        );
      }
      return;
    }

    if (esLote && completadas.isEmpty) {
      if (mounted) {
        await showDialog<void>(
          context: context,
          builder: (ctx) {
            final dc = PesaColors.of(ctx);
            return AlertDialog(
              backgroundColor: dc.surface,
              surfaceTintColor: Colors.transparent,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
              title: Row(
                children: [
                  Icon(Icons.info_outline_rounded, color: dc.brandAccent, size: 24),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      'Lote sin órdenes listas para enviar',
                      style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: dc.textPrimary),
                    ),
                  ),
                ],
              ),
              content: Text(
                activas.isEmpty
                    ? 'Todas las órdenes de este lote están marcadas como no utilizadas ($canceladasCount canceladas).'
                    : 'Aún no hay ninguna orden completada con PDF firmado en este lote (${activas.length} activas pendientes).',
                style: TextStyle(fontSize: 13.5, height: 1.4, color: dc.textSecondary),
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.of(ctx).pop(),
                  child: const Text('Entendido'),
                ),
              ],
            );
          },
        );
      }
      return;
    }

    // ── MODAL POKA-YOKE DE JUSTIFICACIÓN OBLIGATORIA (completadas > 0 y pendientes > 0 en Lote) ──
    if (esLote && completadas.isNotEmpty && pendientes.isNotEmpty) {
      if (!mounted) return;
      final foliosPendientes = pendientes.map(folioDe).where((f) => f.isNotEmpty).toList();
      final Map<String, TextEditingController> motivoCtrls = {
        for (final fp in foliosPendientes) fp: TextEditingController(),
      };
      bool procesandoDescarteMasivo = false;

      bool motivoValido(String raw) {
        final limpio = raw.trim().replaceAll(RegExp(r'\s+'), ' ');
        return limpio.length >= 5 && limpio.replaceAll(' ', '').length >= 5;
      }

      final bool? descartarYEnviar = await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (sCtx) => StatefulBuilder(
          builder: (ctx, setSmartState) {
            final dc = PesaColors.of(ctx);
            final bool todosValidos = foliosPendientes.isNotEmpty &&
                foliosPendientes.every((fp) => motivoValido(motivoCtrls[fp]!.text));

            return AlertDialog(
              backgroundColor: dc.surface,
              surfaceTintColor: Colors.transparent,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
              title: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Icon(Icons.layers_clear_outlined, color: dc.brandAccent, size: 24),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      'Justificar ${pendientes.length} formato(s) no realizado(s)',
                      style: TextStyle(fontSize: 16.5, fontWeight: FontWeight.w800, color: dc.textPrimary),
                    ),
                  ),
                ],
              ),
              content: SizedBox(
                width: 480,
                child: SingleChildScrollView(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Antes de enviar las ${completadas.length} orden(es) realizada(s), indica por qué no se realizó cada formato restante (mínimo 5 caracteres):',
                        style: TextStyle(fontSize: 13, height: 1.4, color: dc.textSecondary),
                      ),
                      const SizedBox(height: 12),
                      for (final fp in foliosPendientes) ...[
                        Container(
                          margin: const EdgeInsets.only(bottom: 12),
                          padding: const EdgeInsets.all(12),
                          decoration: BoxDecoration(
                            color: dc.surfaceMuted,
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: dc.border),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                fp,
                                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: dc.textPrimary),
                              ),
                              const SizedBox(height: 8),
                              Wrap(
                                spacing: 6,
                                runSpacing: 6,
                                children: _motivosCancelacionRapidos.map((op) {
                                  final sel = motivoCtrls[fp]!.text.trim() == op;
                                  return ActionChip(
                                    label: Text(
                                      op,
                                      style: TextStyle(
                                        fontSize: 11.5,
                                        fontWeight: sel ? FontWeight.w700 : FontWeight.w500,
                                        color: sel ? (dc.isDark ? dc.canvas : Colors.white) : dc.textPrimary,
                                      ),
                                    ),
                                    backgroundColor: sel ? dc.textPrimary : dc.surface,
                                    side: BorderSide(color: sel ? dc.textPrimary : dc.borderStrong),
                                    onPressed: procesandoDescarteMasivo
                                        ? null
                                        : () {
                                            motivoCtrls[fp]!.text = op;
                                            motivoCtrls[fp]!.selection = TextSelection.fromPosition(
                                              TextPosition(offset: op.length),
                                            );
                                            setSmartState(() {});
                                          },
                                  );
                                }).toList(),
                              ),
                              const SizedBox(height: 8),
                              TextField(
                                controller: motivoCtrls[fp],
                                enabled: !procesandoDescarteMasivo,
                                onChanged: (_) => setSmartState(() {}),
                                maxLines: 2,
                                minLines: 1,
                                style: TextStyle(fontSize: 13, color: dc.textPrimary),
                                decoration: InputDecoration(
                                  labelText: 'Motivo por el que no se realizó *',
                                  hintText: 'Ej. Báscula en mantenimiento / fuera de planta',
                                  filled: true,
                                  fillColor: dc.surface,
                                  isDense: true,
                                  border: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(8),
                                    borderSide: BorderSide(color: dc.borderStrong),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                        decoration: BoxDecoration(
                          color: dc.surfaceMuted,
                          borderRadius: BorderRadius.circular(8),
                          border: Border.all(color: dc.border),
                        ),
                        child: Text(
                          'Esta observación es solo uso interno (App y Recepción). El cliente recibirá sus órdenes realizadas y NO verá esta explicación.',
                          style: TextStyle(fontSize: 12, height: 1.35, color: dc.textSecondary),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              actionsPadding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
              actions: [
                Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    SizedBox(
                      height: 48,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: _kCarmineRed,
                          foregroundColor: Colors.white,
                          disabledBackgroundColor: dc.surfaceMuted,
                          disabledForegroundColor: dc.textTertiary,
                          elevation: 0,
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                        ),
                        icon: procesandoDescarteMasivo
                            ? const SizedBox(
                                width: 16,
                                height: 16,
                                child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                              )
                            : const Icon(Icons.check_circle_outline_rounded, size: 18),
                        label: Text(
                          procesandoDescarteMasivo
                              ? 'Registrando motivos…'
                              : 'Confirmar motivos y Enviar ${completadas.length}',
                          style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700),
                        ),
                        onPressed: (procesandoDescarteMasivo || !todosValidos)
                            ? null
                            : () async {
                                setSmartState(() => procesandoDescarteMasivo = true);
                                final auth = context.read<AuthService>();
                                final syncSvc = context.read<SyncService>();
                                final usuarioNom = (auth.displayName.isNotEmpty
                                        ? auth.displayName
                                        : (auth.username ?? 'Técnico'))
                                    .trim();
                                for (final pOrd in pendientes) {
                                  final fPend = folioDe(pOrd);
                                  if (fPend.isEmpty) continue;
                                  final motTxt = (motivoCtrls[fPend]?.text ?? '').trim();
                                  await syncSvc.cancelarOrdenYSincronizar(
                                    folio: fPend,
                                    motivo: motTxt,
                                    usuario: usuarioNom,
                                  );
                                }
                                if (ctx.mounted) {
                                  Navigator.of(ctx).pop(true);
                                }
                              },
                      ),
                    ),
                    const SizedBox(height: 8),
                    SizedBox(
                      height: 42,
                      child: OutlinedButton(
                        style: OutlinedButton.styleFrom(
                          foregroundColor: dc.textPrimary,
                          side: BorderSide(color: dc.borderStrong),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                        ),
                        onPressed: procesandoDescarteMasivo ? null : () => Navigator.of(ctx).pop(false),
                        child: const Text(
                          'Volver para llenarlas',
                          style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            );
          },
        ),
      );

      for (final ctrl in motivoCtrls.values) {
        ctrl.dispose();
      }
      if (descartarYEnviar != true) {
        await _loadLocal();
        return;
      }
      canceladasCount += pendientes.length;
      await _loadLocal();
    }

    final List<Map<String, dynamic>> itemsEnvio = esLote ? completadas : activas;
    if (itemsEnvio.isEmpty) return;

    final List<String> foliosEnvio = itemsEnvio.map(folioDe).where((f) => f.isNotEmpty).toList();
    final List<String> etiquetasEnvio = itemsEnvio
        .map(formatearLineaCorreoOrden)
        .where((e) => e.isNotEmpty)
        .toList();
    final List<Map<String, dynamic>> ordenesMetaEnvio = itemsEnvio
        .map(extraerMetaCorreoOrden)
        .toList();

    final bool yaEnviado = itemsEnvio.isNotEmpty && itemsEnvio.any(esCorreoEnviadoOrden);

    // 1. Obtener correo capturado en firma poka-yoke o catálogo frecuente
    String correoActual = '';
    bool soloRecepcionInicial = false;
    String motivoSinCorreoInicial = '';

    for (final it in itemsEnvio) {
      final bool sinC = it['sin_correo_cliente'] == true ||
          it['sin_correo_cliente'] == 1 ||
          it['sin_correo_cliente'] == '1';
      final String motC = (it['motivo_sin_correo'] ?? '').toString().trim();
      for (final k in const ['correo_destino', 'correo_cliente', 'email_cliente']) {
        final c = (it[k] ?? '').toString().trim();
        if (c.toUpperCase().startsWith('PENDIENTE')) {
          soloRecepcionInicial = true;
          if (motC.isNotEmpty) motivoSinCorreoInicial = motC;
          break;
        }
        if (esCorreoClienteValido(c)) {
          correoActual = normalizarCorreosCliente(c);
          break;
        }
      }
      if (sinC && correoActual.isEmpty) {
        soloRecepcionInicial = true;
        if (motC.isNotEmpty) motivoSinCorreoInicial = motC;
      }
      if (correoActual.isNotEmpty) {
        soloRecepcionInicial = false;
        break;
      }
    }

    final firstItem = itemsEnvio.first;
    final String clientePreview = (firstItem['cliente'] ?? 'Cliente').toString().trim();
    final int? clienteIdPreview = int.tryParse('${firstItem['id_cliente'] ?? firstItem['cliente_id'] ?? ''}');
    final int? sucursalIdPreview = int.tryParse('${firstItem['sucursal_id'] ?? firstItem['id_sucursal'] ?? ''}');
    final String sucursalNomPreview = (firstItem['sucursal'] ?? firstItem['direccion'] ?? '').toString().trim();

    final List<String> correosFrecuentes = await LocalDbService.instance.getCorreosFrecuentesCliente(
      clienteId: clienteIdPreview,
      clienteNombre: clientePreview,
      sucursalId: sucursalIdPreview,
      sucursalNombre: sucursalNomPreview,
    );

    if (correoActual.isEmpty && !soloRecepcionInicial && correosFrecuentes.isNotEmpty) {
      correoActual = correosFrecuentes.first;
    }

    final (asuntoPreview, _) = armarCorreoInstitucional(
      itemsEnvio,
      clientePreview,
      esLote: esLote,
    );

    final formKey = GlobalKey<FormState>();
    final emailCtrl = TextEditingController(text: correoActual);
    bool soloRecepcionModal = soloRecepcionInicial;
    String motivoSinCorreoModal = motivoSinCorreoInicial.isNotEmpty
        ? motivoSinCorreoInicial
        : 'Cliente sin correo en planta';
    bool isSendingModal = false;

    // Encolado offline en SQLite (email_status = 'cola')
    Future<void> encolarLocal(String motivo, String destino) async {
      debugPrint('[ENVIO CORREO] Encolando localmente (${esLote ? 'lote $loteId' : folio}): $motivo');
      await LocalDbService.instance.encolarCorreo(
        tipo: esLote ? 'lote' : 'orden',
        referencia: esLote ? (foliosEnvio.isNotEmpty ? 'LOTE-${foliosEnvio.first}' : loteId) : folio,
        correo: destino,
        folios: foliosEnvio,
      );
      for (final it in itemsEnvio) {
        final f = folioDe(it);
        if (f.isEmpty) continue;
        await LocalDbService.instance.updateEmailStatus(f, enviado: false, status: 'cola', correo: destino);
        if (mounted) {
          context.read<SyncService>().updateLocalOrder(f, {
            'email_enviado': 0,
            'email_status': 'cola',
            'correo_cliente': destino,
            'correo_destino': destino,
          });
        }
      }
      if (mounted) {
        final foliosSet = foliosEnvio.toSet();
        setState(() {
          _all = _all.map((m) {
            final f = folioDe(m);
            if (foliosSet.contains(f)) {
              return {...m, 'email_enviado': 0, 'email_status': 'cola', 'correo_cliente': destino, 'correo_destino': destino};
            }
            return m;
          }).toList();
          _filtered = _filtered.map((m) {
            final f = folioDe(m);
            if (foliosSet.contains(f)) {
              return {...m, 'email_enviado': 0, 'email_status': 'cola', 'correo_cliente': destino, 'correo_destino': destino};
            }
            return m;
          }).toList();
        });
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            backgroundColor: Color(0xFFD97706),
            content: Text('Guardado en cola offline. Se enviará al sincronizar con internet.'),
          ),
        );
        await _loadLocal();
      }
    }

    if (!mounted) return;
    await showDialog<void>(
      context: context,
      barrierDismissible: !isSendingModal,
      builder: (dialogCtx) => StatefulBuilder(
        builder: (ctx, setModalState) {
          final dc = PesaColors.of(ctx);
          final Color activeChipFg = dc.isDark ? dc.canvas : Colors.white;
          return PopScope(
            canPop: !isSendingModal,
            child: AlertDialog(
              backgroundColor: dc.surface,
              surfaceTintColor: Colors.transparent,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
              title: Row(
                children: [
                  Icon(
                    yaEnviado ? Icons.mark_email_read_rounded : Icons.mail_outline_rounded,
                    color: dc.brandAccent,
                    size: 24,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      esLote
                          ? (yaEnviado ? 'Reenviar Lote por Correo' : 'Confirmación Final de Envío de Lote')
                          : (yaEnviado ? 'Reenviar Reporte — $folio' : 'Confirmar Envío de Reporte — $folio'),
                      style: TextStyle(fontSize: 16.5, fontWeight: FontWeight.w800, color: dc.textPrimary),
                    ),
                  ),
                ],
              ),
              content: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 520),
                child: SingleChildScrollView(
                  child: Form(
                    key: formKey,
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        if (esLote) ...[
                          Text(
                            'Se enviará un SOLO correo institucional con ${itemsEnvio.length} reporte(s) PDF firmado(s).'
                            '${canceladasCount > 0 ? ' ($canceladasCount orden(es) no utilizada(s) excluida(s)).' : ''}',
                            style: TextStyle(fontSize: 13, height: 1.4, color: dc.textSecondary),
                          ),
                          const SizedBox(height: 10),
                        ],
                        if (foliosEnvio.isNotEmpty) ...[
                          Container(
                            width: double.infinity,
                            constraints: const BoxConstraints(maxHeight: 160),
                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                            decoration: BoxDecoration(
                              color: dc.surfaceMuted,
                              borderRadius: BorderRadius.circular(10),
                              border: Border.all(color: dc.border),
                            ),
                            child: SingleChildScrollView(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text(
                                    'ASUNTO Y FOLIOS ACTIVOS A ENVIAR',
                                    style: TextStyle(
                                      fontSize: 10.5,
                                      fontWeight: FontWeight.w700,
                                      color: dc.textSecondary,
                                      letterSpacing: 0.4,
                                    ),
                                  ),
                                  const SizedBox(height: 3),
                                  Text(
                                    asuntoPreview,
                                    style: TextStyle(
                                      fontSize: 12.5,
                                      fontWeight: FontWeight.w700,
                                      color: dc.textPrimary,
                                      height: 1.35,
                                    ),
                                  ),
                                  const SizedBox(height: 6),
                                  Text(
                                    etiquetasEnvio.isNotEmpty
                                        ? etiquetasEnvio.join('\n')
                                        : 'Folios (${foliosEnvio.length}): ${foliosEnvio.join(', ')}',
                                    style: TextStyle(
                                      fontSize: 12,
                                      fontWeight: FontWeight.w600,
                                      color: dc.textPrimary,
                                      height: 1.4,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                          const SizedBox(height: 12),
                        ],
                        if (!soloRecepcionModal) ...[
                          TextFormField(
                            controller: emailCtrl,
                            keyboardType: TextInputType.emailAddress,
                            enabled: !isSendingModal,
                            style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: dc.textPrimary),
                            validator: (val) {
                              if (soloRecepcionModal) return null;
                              final v = (val ?? '').trim();
                              if (v.isEmpty) return 'Ingresa o selecciona el correo del cliente';
                              if (!esCorreoClienteValido(v)) {
                                return 'Ingresa un correo válido del cliente (puedes separar varios con coma)';
                              }
                              return null;
                            },
                            decoration: InputDecoration(
                              labelText: 'Destinatario (Cliente)',
                              hintText: 'cliente@empresa.com',
                              prefixIcon: Icon(Icons.alternate_email_rounded, color: dc.brandAccent, size: 19),
                              suffixIcon: emailCtrl.text.isNotEmpty
                                  ? IconButton(
                                      icon: const Icon(Icons.clear_rounded, size: 17),
                                      onPressed: isSendingModal
                                          ? null
                                          : () => setModalState(() => emailCtrl.clear()),
                                    )
                                  : null,
                              border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                            ),
                            onChanged: (_) => setModalState(() {}),
                          ),
                          if (correosFrecuentes.isNotEmpty) ...[
                            const SizedBox(height: 8),
                            Text(
                              'Correos frecuentes del cliente (toca para elegir):',
                              style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: dc.textSecondary),
                            ),
                            const SizedBox(height: 5),
                            Wrap(
                              spacing: 6,
                              runSpacing: 6,
                              children: correosFrecuentes.map((mail) {
                                final activo = emailCtrl.text.trim().toLowerCase() == mail.toLowerCase();
                                return ActionChip(
                                  visualDensity: VisualDensity.compact,
                                  backgroundColor: activo ? dc.textPrimary : dc.surfaceMuted,
                                  side: BorderSide(color: activo ? dc.textPrimary : dc.borderStrong),
                                  label: Text(
                                    mail,
                                    style: TextStyle(
                                      fontSize: 11.5,
                                      fontWeight: activo ? FontWeight.w700 : FontWeight.w500,
                                      color: activo ? activeChipFg : dc.textPrimary,
                                    ),
                                  ),
                                  onPressed: isSendingModal
                                      ? null
                                      : () => setModalState(() {
                                            emailCtrl.text = mail;
                                          }),
                                );
                              }).toList(),
                            ),
                          ],
                          const SizedBox(height: 8),
                          Builder(
                            builder: (_) {
                              final bool esEntModal = foliosEnvio.any((f) => f.toUpperCase().startsWith('ENT-'));
                              return Text(
                                esEntModal
                                    ? 'Sin CC a recepción (Modo Entrenamiento)'
                                    : 'CC institucional automática: recepcion@basculaspesa.com.mx',
                                style: TextStyle(fontSize: 11.5, color: dc.textSecondary),
                              );
                            },
                          ),
                        ] else ...[
                          Builder(
                            builder: (_) {
                              final bool esEntModal = foliosEnvio.any((f) => f.toUpperCase().startsWith('ENT-'));
                              return Container(
                                width: double.infinity,
                                padding: const EdgeInsets.all(10),
                                decoration: BoxDecoration(
                                  color: dc.surfaceMuted,
                                  borderRadius: BorderRadius.circular(8),
                                  border: Border.all(color: dc.borderStrong),
                                ),
                                child: Text(
                                  esEntModal
                                      ? 'Modo Entrenamiento: respaldo solo al correo del usuario autenticado (Sin CC a recepción)\n'
                                        'Motivo registrado: $motivoSinCorreoModal'
                                      : 'Envío exclusivo de respaldo a recepcion@basculaspesa.com.mx\n'
                                        'Motivo registrado: $motivoSinCorreoModal',
                                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: dc.textPrimary, height: 1.35),
                                ),
                              );
                            },
                          ),
                        ],
                        const SizedBox(height: 6),
                        InkWell(
                          borderRadius: BorderRadius.circular(6),
                          onTap: isSendingModal
                              ? null
                              : () => setModalState(() => soloRecepcionModal = !soloRecepcionModal),
                          child: Padding(
                            padding: const EdgeInsets.symmetric(vertical: 4),
                            child: Row(
                              children: [
                                SizedBox(
                                  width: 20,
                                  height: 20,
                                  child: Checkbox(
                                    value: soloRecepcionModal,
                                    activeColor: dc.brand,
                                    onChanged: isSendingModal
                                        ? null
                                        : (v) => setModalState(() => soloRecepcionModal = v ?? false),
                                  ),
                                ),
                                const SizedBox(width: 8),
                                Expanded(
                                  child: Text(
                                    'El cliente no cuenta con correo (enviar respaldo solo a recepción)',
                                    style: TextStyle(fontSize: 11.5, color: dc.textSecondary, fontWeight: FontWeight.w500),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
              actionsPadding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
              actions: [
                TextButton(
                  onPressed: isSendingModal ? null : () => Navigator.of(ctx).pop(),
                  child: const Text('Cancelar'),
                ),
                SizedBox(
                  height: 46,
                  child: ElevatedButton.icon(
                    style: ElevatedButton.styleFrom(
                      backgroundColor: _kCarmineRed,
                      foregroundColor: Colors.white,
                      elevation: 0,
                      padding: const EdgeInsets.symmetric(horizontal: 18),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                    ),
                    icon: isSendingModal
                        ? const SizedBox(
                            width: 15,
                            height: 15,
                            child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                          )
                        : Icon(yaEnviado ? Icons.mark_email_read_rounded : Icons.send_rounded, size: 17),
                    label: Text(
                      isSendingModal
                          ? 'Enviando reportes…'
                          : (yaEnviado ? 'Confirmar y Reenviar Reportes' : 'Confirmar y Enviar Reportes'),
                      style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700),
                    ),
                    onPressed: isSendingModal
                        ? null
                        : () async {
                            if (!soloRecepcionModal && !(formKey.currentState?.validate() ?? true)) return;
                            final String destino = soloRecepcionModal
                                ? kDestinoSoloRecepcion
                                : normalizarCorreosCliente(emailCtrl.text.trim());

                            setModalState(() => isSendingModal = true);
                            setState(() => _estaEnviandoEmail = true);

                            try {
                              if (foliosEnvio.isNotEmpty) {
                                await LocalDbService.instance.guardarCorreoEnOrdenYLote(
                                  folio: foliosEnvio.first,
                                  loteId: esLote ? loteId : null,
                                  correo: destino,
                                  sinCorreoCliente: soloRecepcionModal,
                                  motivoSinCorreo: soloRecepcionModal ? motivoSinCorreoModal : null,
                                );
                              }

                              for (final f in foliosEnvio) {
                                await LocalDbService.instance.updateEmailStatus(f, enviado: false, status: 'enviando', correo: destino);
                              }

                              final connResults = await Connectivity().checkConnectivity();
                              final isOnline = connResults.any((r) => r != ConnectivityResult.none);
                              if (!isOnline) {
                                if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                                await encolarLocal('sin conectividad', destino);
                                return;
                              }

                              await context.read<SyncService>().asegurarPdfsVigentesEnServidor(foliosEnvio);

                              final Map<String, dynamic> res = esLote
                                  ? await ApiService.instance.enviarEmailLote(
                                      loteId,
                                      correo: soloRecepcionModal ? '' : destino,
                                      forzar: true,
                                      folios: foliosEnvio,
                                      ordenesMeta: ordenesMetaEnvio,
                                      sinCorreoCliente: soloRecepcionModal,
                                      motivoSinCorreo: soloRecepcionModal ? motivoSinCorreoModal : null,
                                      timeout: const Duration(seconds: 25),
                                    )
                                  : await ApiService.instance.enviarEmailOrden(
                                      folio,
                                      correo: soloRecepcionModal ? '' : destino,
                                      forzar: true,
                                      ordenesMeta: ordenesMetaEnvio,
                                      sinCorreoCliente: soloRecepcionModal,
                                      motivoSinCorreo: soloRecepcionModal ? motivoSinCorreoModal : null,
                                      timeout: const Duration(seconds: 25),
                                    );

                              if (Navigator.of(ctx).canPop()) {
                                Navigator.of(ctx).pop();
                              }

                              final bool exitoEnvio = res['ok'] == true || res['status'] == 'already_sent';
                              if (!exitoEnvio) {
                                throw CorreoRechazadoException((res['motivo'] ?? res['error'] ?? 'Error desconocido').toString());
                              }

                              final List<String> confirmados = (res['folios'] is List && (res['folios'] as List).isNotEmpty)
                                  ? (res['folios'] as List).map((e) => e.toString()).toSet().toList()
                                  : foliosEnvio.toSet().toList();

                              final nowStr = (res['fecha_envio_correo']?.toString().trim().isNotEmpty == true)
                                  ? formatearFechaHoraMexico(res['fecha_envio_correo'])
                                  : formatearFechaHoraMexico(DateTime.now().toUtc());
                              final bool esEntEnvioResp = res['es_entrenamiento'] == true ||
                                  confirmados.any((f) => f.toUpperCase().startsWith('ENT-'));
                              final String ccResp = esEntEnvioResp
                                  ? (res['correo_cc']?.toString().trim() ?? '')
                                  : ((res['correo_cc']?.toString().trim().isNotEmpty == true)
                                      ? res['correo_cc'].toString().trim()
                                      : 'recepcion@basculaspesa.com.mx');
                              final String destinoMostrar = soloRecepcionModal
                                  ? (esEntEnvioResp
                                      ? '${(res['correo_destino'] ?? destino).toString()} (Sin CC)'
                                      : 'recepcion@basculaspesa.com.mx (respaldo recepción)')
                                  : (esEntEnvioResp ? '$destino (Sin CC)' : destino);

                              for (final f in confirmados) {
                                await LocalDbService.instance.updateEmailStatus(
                                  f,
                                  enviado: true,
                                  status: 'enviado',
                                  correo: destino,
                                  fechaEnvio: nowStr,
                                  cc: ccResp,
                                );
                                if (mounted) {
                                  context.read<SyncService>().updateLocalOrder(f, {
                                    'email_enviado': 1,
                                    'correo_enviado': 1,
                                    'email_status': 'enviado',
                                    'fecha_envio_email': nowStr,
                                    'fecha_envio_correo': nowStr,
                                    'correo_cliente': destino,
                                    'correo_destino': destino,
                                    'correo_cc': ccResp,
                                  });
                                }
                              }

                              if (mounted) {
                                final confirmadosSet = confirmados.toSet();
                                setState(() {
                                  _all = _all.map((m) {
                                    final f = folioDe(m);
                                    if (confirmadosSet.contains(f)) {
                                      return {
                                        ...m,
                                        'email_enviado': 1,
                                        'correo_enviado': 1,
                                        'email_status': 'enviado',
                                        'fecha_envio_email': nowStr,
                                        'fecha_envio_correo': nowStr,
                                        'correo_cliente': destino,
                                        'correo_destino': destino,
                                        'correo_cc': ccResp,
                                      };
                                    }
                                    return m;
                                  }).toList();
                                  _filtered = _filtered.map((m) {
                                    final f = folioDe(m);
                                    if (confirmadosSet.contains(f)) {
                                      return {
                                        ...m,
                                        'email_enviado': 1,
                                        'correo_enviado': 1,
                                        'email_status': 'enviado',
                                        'fecha_envio_email': nowStr,
                                        'fecha_envio_correo': nowStr,
                                        'correo_cliente': destino,
                                        'correo_destino': destino,
                                        'correo_cc': ccResp,
                                      };
                                    }
                                    return m;
                                  }).toList();
                                });
                                ScaffoldMessenger.of(context).showSnackBar(
                                  SnackBar(
                                    backgroundColor: const Color(0xFF2E7D32),
                                    content: Text(
                                      'Correo enviado con éxito a $destinoMostrar'
                                      '${esLote ? ' (${confirmados.length} órdenes activas)' : ''}',
                                    ),
                                  ),
                                );
                                await _loadLocal();
                              }
                            } on TimeoutException {
                              if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                              for (final f in foliosEnvio) {
                                await LocalDbService.instance.updateEmailStatus(f, enviado: false, status: 'cola', correo: destino);
                              }
                              if (mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  const SnackBar(
                                    content: Text('Tiempo de espera agotado con el servidor al enviar correo (25s).'),
                                    backgroundColor: Colors.deepOrange,
                                  ),
                                );
                              }
                            } on CorreoSinConexionException catch (e) {
                              if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                              await encolarLocal(e.mensaje, destino);
                            } on CorreoEndpointNoDisponibleException catch (e) {
                              if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                              await encolarLocal(e.mensaje, destino);
                            } on CorreoRechazadoException catch (e) {
                              if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                              for (final f in foliosEnvio) {
                                await LocalDbService.instance.updateEmailStatus(f, enviado: false, status: 'cola', correo: destino);
                              }
                              if (mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  SnackBar(
                                    backgroundColor: Colors.redAccent,
                                    content: Text('Error al enviar: ${e.mensaje}'),
                                  ),
                                );
                              }
                            } catch (e) {
                              if (Navigator.of(ctx).canPop()) Navigator.of(ctx).pop();
                              for (final f in foliosEnvio) {
                                await LocalDbService.instance.updateEmailStatus(f, enviado: false, status: 'cola', correo: destino);
                              }
                              if (mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  SnackBar(
                                    content: Text('Tiempo de espera agotado o error de red: $e'),
                                    backgroundColor: Colors.deepOrange,
                                  ),
                                );
                              }
                            } finally {
                              if (mounted) {
                                setState(() => _estaEnviandoEmail = false);
                              } else {
                                _estaEnviandoEmail = false;
                              }
                            }
                          },
                  ),
                ),
              ],
            ),
          );
        },
      ),
    );
  }

  static const List<String> _motivosCancelacionRapidos = [
    'Equipo fuera de servicio',
    'No se encontraba el equipo',
    'Cliente solicitó menos equipos',
    'Reprogramado',
  ];

  /// Modal Poka-Yoke estilo Apple para marcar una orden sobrante como "No utilizada" (CANCELADA)
  /// exigiendo un motivo obligatorio (>= 5 caracteres útiles).
  Future<void> _mostrarModalDescartarOrden(BuildContext context, Map<String, dynamic> os) async {
    final String folio = ((os['folio_os'] ?? os['folio'])?.toString() ?? '').trim();
    if (folio.isEmpty) return;
    if (tieneDocumento(os)) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('No se puede marcar como no utilizada una orden que ya tiene PDF firmado.')),
      );
      return;
    }

    final motivoCtrl = TextEditingController();

    final String? motivoConfirmado = await showDialog<String>(
      context: context,
      builder: (dCtx) => StatefulBuilder(
        builder: (ctx, setModalSt) {
          final dc = PesaColors.of(ctx);
          final String motFinal = motivoCtrl.text.trim().replaceAll(RegExp(r'\s+'), ' ');
          final bool valido = motFinal.length >= 5 && motFinal.replaceAll(' ', '').length >= 5;

          return AlertDialog(
            backgroundColor: dc.surface,
            surfaceTintColor: Colors.transparent,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
            title: Row(
              children: [
                Icon(Icons.remove_circle_outline_rounded, color: dc.brandAccent, size: 22),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'Marcar $folio como no utilizada',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800, color: dc.textPrimary),
                  ),
                ),
              ],
            ),
            content: SizedBox(
              width: 440,
              child: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'El folio conservará su consecutivo para auditoría, se excluirá del correo del cliente y se notificará internamente a Recepción.',
                      style: TextStyle(fontSize: 12.5, height: 1.4, color: dc.textSecondary),
                    ),
                    const SizedBox(height: 12),
                    Text(
                      'Opciones rápidas (editables):',
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: dc.textPrimary),
                    ),
                    const SizedBox(height: 8),
                    Wrap(
                      spacing: 6,
                      runSpacing: 6,
                      children: _motivosCancelacionRapidos.map((op) {
                        final sel = motivoCtrl.text.trim() == op;
                        return ActionChip(
                          label: Text(
                            op,
                            style: TextStyle(
                              fontSize: 11.5,
                              fontWeight: sel ? FontWeight.w700 : FontWeight.w500,
                              color: sel ? (dc.isDark ? dc.canvas : Colors.white) : dc.textPrimary,
                            ),
                          ),
                          backgroundColor: sel ? dc.textPrimary : dc.surfaceMuted,
                          side: BorderSide(color: sel ? dc.textPrimary : dc.borderStrong),
                          onPressed: () {
                            motivoCtrl.text = op;
                            motivoCtrl.selection = TextSelection.fromPosition(TextPosition(offset: op.length));
                            setModalSt(() {});
                          },
                        );
                      }).toList(),
                    ),
                    const SizedBox(height: 12),
                    TextField(
                      controller: motivoCtrl,
                      onChanged: (_) => setModalSt(() {}),
                      maxLines: 2,
                      minLines: 1,
                      style: TextStyle(fontSize: 13, color: dc.textPrimary),
                      decoration: InputDecoration(
                        labelText: 'Motivo por el que no se realizó *',
                        hintText: 'Escribe al menos 5 caracteres…',
                        isDense: true,
                        border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
                      ),
                    ),
                    const SizedBox(height: 12),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                      decoration: BoxDecoration(
                        color: dc.surfaceMuted,
                        borderRadius: BorderRadius.circular(8),
                        border: Border.all(color: dc.border),
                      ),
                      child: Text(
                        'Esta observación es solo uso interno (App y Recepción). El cliente recibirá sus órdenes realizadas y NO verá esta explicación.',
                        style: TextStyle(fontSize: 11.5, height: 1.35, color: dc.textSecondary),
                      ),
                    ),
                  ],
                ),
              ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.of(ctx).pop(),
                child: const Text('Volver'),
              ),
              ElevatedButton(
                style: ElevatedButton.styleFrom(
                  backgroundColor: _kCarmineRed,
                  foregroundColor: Colors.white,
                  disabledBackgroundColor: dc.surfaceMuted,
                  disabledForegroundColor: dc.textTertiary,
                  elevation: 0,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                ),
                onPressed: !valido ? null : () => Navigator.of(ctx).pop(motFinal),
                child: const Text('Confirmar No Utilizada'),
              ),
            ],
          );
        },
      ),
    );

    motivoCtrl.dispose();
    if (motivoConfirmado == null || motivoConfirmado.isEmpty || !mounted) return;

    final auth = context.read<AuthService>();
    final usuarioNom = (auth.displayName.isNotEmpty ? auth.displayName : (auth.username ?? 'Técnico')).trim();
    final okServer = await context.read<SyncService>().cancelarOrdenYSincronizar(
          folio: folio,
          motivo: motivoConfirmado,
          usuario: usuarioNom,
        );

    if (!mounted) return;
    setState(() {
      _all = _all.map((m) {
        final f = ((m['folio_os'] ?? m['folio'])?.toString() ?? '').trim();
        if (f == folio) {
          return {
            ...m,
            'estatus': 'CANCELADA',
            'estado': 'CANCELADA',
            'motivo_no_utilizada': motivoConfirmado,
            'motivo_no_utilizada_por': usuarioNom,
            'motivo_cancelacion': motivoConfirmado,
            'cancelada_por': usuarioNom,
          };
        }
        return m;
      }).toList();
    });
    await _applyFilters();
    await _loadLocal();
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: const Color(0xFF1C1C1E),
          content: Text(
            okServer
                ? 'Orden $folio marcada como no utilizada ($motivoConfirmado)'
                : 'Orden $folio marcada como no utilizada (se sincronizará al conectar)',
          ),
        ),
      );
    }
  }

  /// Reactiva una orden previamente marcada como CANCELADA (solo Administradores).
  Future<void> _reactivarOrdenCancelada(BuildContext context, Map<String, dynamic> os) async {
    final String folio = ((os['folio_os'] ?? os['folio'])?.toString() ?? '').trim();
    if (folio.isEmpty) return;

    final bool? conf = await showDialog<bool>(
      context: context,
      builder: (ctx) {
        final dc = PesaColors.of(ctx);
        return AlertDialog(
          backgroundColor: dc.surface,
          surfaceTintColor: Colors.transparent,
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
          title: Text('Reactivar $folio', style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800, color: dc.textPrimary)),
          content: Text(
            '¿Deseas reactivar esta orden para que vuelva a estar disponible para captura?',
            style: TextStyle(fontSize: 13.5, color: dc.textSecondary),
          ),
          actions: [
            TextButton(onPressed: () => Navigator.of(ctx).pop(false), child: const Text('Cancelar')),
            ElevatedButton(
              style: ElevatedButton.styleFrom(
                backgroundColor: _kCarmineRed,
                foregroundColor: Colors.white,
                elevation: 0,
              ),
              onPressed: () => Navigator.of(ctx).pop(true),
              child: const Text('Reactivar Orden'),
            ),
          ],
        );
      },
    );
    if (conf != true || !mounted) return;

    final okServer = await context.read<SyncService>().reactivarOrdenYSincronizar(folio);
    if (!mounted) return;
    setState(() {
      _all = _all.map((m) {
        final f = ((m['folio_os'] ?? m['folio'])?.toString() ?? '').trim();
        if (f == folio) {
          return {
            ...m,
            'estatus': 'Asignada',
            'estado': 'EN_PROCESO',
            'motivo_cancelacion': '',
          };
        }
        return m;
      }).toList();
    });
    await _applyFilters();
    await _loadLocal();
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: const Color(0xFF2E7D32),
          content: Text(okServer ? 'Orden $folio reactivada con éxito' : 'Orden $folio reactivada localmente'),
        ),
      );
    }
  }

  /// Órdenes hijas del lote leídas de SQLite local (PDF/estatus frescos), fusionadas con memoria.
  Future<List<Map<String, dynamic>>> _hijasLoteDesdeSqlite(
      String loteId, List<Map<String, dynamic>> enMemoria) async {
    String fol(Map m) => ((m['folio_os'] ?? m['folio'])?.toString() ?? '').trim();
    try {
      final db = await LocalDbService.instance.database;
      final foliosEnMemoria = enMemoria.map(fol).where((f) => f.isNotEmpty).toList();
      final List<Map<String, dynamic>> rows;
      if (loteId.isNotEmpty && !loteId.startsWith('grp_') && !loteId.startsWith('LOTE-') && !loteId.startsWith('solo_')) {
        rows = await db.query('ordenes_servicio', where: 'id_lote = ? OR lote = ?', whereArgs: [loteId, loteId]);
      } else if (foliosEnMemoria.isNotEmpty) {
        final qMarks = List.filled(foliosEnMemoria.length, '?').join(',');
        rows = await db.query('ordenes_servicio',
            where: 'folio_os IN ($qMarks) OR folio IN ($qMarks)',
            whereArgs: [...foliosEnMemoria, ...foliosEnMemoria]);
      } else {
        rows = [];
      }
      if (rows.isEmpty) return enMemoria.map((m) => Map<String, dynamic>.from(m)).toList();
      final porFolio = <String, Map<String, dynamic>>{for (final m in enMemoria) fol(m): Map<String, dynamic>.from(m)};
      final vistos = <String>{};
      final out = <Map<String, dynamic>>[];
      for (final r in rows) {
        final f = fol(r);
        if (f.isEmpty || !vistos.add(f)) continue;
        final merged = <String, dynamic>{...?porFolio[f]};
        r.forEach((k, v) {
          if (v != null && v.toString().isNotEmpty) merged[k] = v;
        });
        out.add(Map<String, dynamic>.from(merged));
      }
      for (final m in enMemoria) {
        final f = fol(m);
        if (f.isNotEmpty && !vistos.contains(f)) out.add(Map<String, dynamic>.from(m));
      }
      debugPrint('[ENVIO CORREO] Lote $loteId: ${out.length} órdenes hijas (SQLite: ${rows.length})');
      return out;
    } catch (e) {
      debugPrint('[ENVIO CORREO] No se pudieron leer hijas del lote $loteId en SQLite: $e');
      return enMemoria.map((m) => Map<String, dynamic>.from(m)).toList();
    }
  }

  Future<void> _manejarAccionEmail(BuildContext context, Map<String, dynamic> os) =>
      _procesarEnvioCorreo(item: Map<String, dynamic>.from(os), esLote: false);

  Future<void> _manejarEnvioCorreoOrden(Map<String, dynamic> orden) =>
      _procesarEnvioCorreo(item: Map<String, dynamic>.from(orden), esLote: false);

  Future<void> _manejarEnvioCorreoLote(dynamic lote) =>
      _procesarEnvioCorreo(item: (lote is Map) ? Map<String, dynamic>.from(lote) : lote, esLote: true);

  @override
  Widget build(BuildContext context) {
    final sync        = context.watch<SyncService>();
    final auth        = context.watch<AuthService>();
    final hideTecnico = auth.isTecnico;

    final u = AuthService.usuarioActual;
    final String rol = (auth.role ?? u?.rol ?? '').toString().toLowerCase();
    final String nombre = (auth.displayName.isNotEmpty ? auth.displayName : (u?.nombre ?? '')).toString().toLowerCase();
    final String user = (auth.username ?? u?.username ?? '').toString().toLowerCase();
    final bool puedeVerRepositorio = rol == 'admin' ||
        rol == 'administrador' ||
        auth.isAdmin ||
        auth.esSupervisorCalibracion ||
        nombre.contains('alan guevara') ||
        nombre.contains('ivan colin') ||
        nombre.contains('iván colín') ||
        user == 'ivancolin1207' ||
        user == 'daikki19';

    if (!puedeVerRepositorio && _vistaRepositorio) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) setState(() => _vistaRepositorio = false);
      });
    }
    final repoActivo = puedeVerRepositorio && _vistaRepositorio;

    final dashboard = LayoutBuilder(
      builder: (context, constraints) {
        if (constraints.maxWidth < kFoldableCoverBreakpoint) {
          return _MobilePhoneDashboard(
            state: this,
            sync: sync,
            hideTecnico: hideTecnico,
            puedeVerRepositorio: puedeVerRepositorio,
            vistaRepositorio: repoActivo,
            onToggleRepositorio: (v) => setState(() => _vistaRepositorio = v),
          );
        } else {
          return _FoldableMasterDetailDashboard(
            state: this,
            sync: sync,
            hideTecnico: hideTecnico,
            puedeVerRepositorio: puedeVerRepositorio,
            vistaRepositorio: repoActivo,
            onToggleRepositorio: (v) => setState(() => _vistaRepositorio = v),
          );
        }
      },
    );

    final c = PesaColors.of(context);
    final content = Scaffold(
      backgroundColor: c.canvas,
      body: SafeArea(
        bottom: false,
        child: repoActivo
            ? Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Builder(builder: (hdrCtx) {
                    if (MediaQuery.sizeOf(hdrCtx).width < kFoldableCoverBreakpoint) {
                      int unread = 0;
                      try {
                        unread = hdrCtx.watch<MiCalidadService>().noLeidasFallas;
                      } catch (_) {}
                      return MobileDashboardHeader(
                        displayName: auth.displayName,
                        syncState: sync.state,
                        syncErrorMessage: sync.errorMessage,
                        isLocalDbError: sync.isLocalDbError,
                        hideTecnico: hideTecnico,
                        isAdmin: auth.isAdmin,
                        puedeVerRepositorio: puedeVerRepositorio,
                        vistaRepositorio: true,
                        unreadCalidadCount: unread,
                        onOpenMenu: () => AppShell.toggleMenu(hdrCtx),
                        onSync: () => _sincronizarOrdenesServidor(forceFull: true, manual: true),
                        onCancelSync: sync.forceResetSync,
                        onLongPressSync: () => _mostrarMenuSincronizacion(hdrCtx),
                        onNewDoc: () async {
                          await hdrCtx.push('/nuevo-doc');
                          await _loadLocal();
                        },
                        onToggleRepositorio: (v) => setState(() => _vistaRepositorio = v),
                        onOpenMiCalidad: () => hdrCtx.go('/mi-calidad'),
                        onToggleTheme: () => ThemeController.instance.toggleLightDark(hdrCtx),
                      );
                    }
                    return _Header(
                      sync: sync,
                      onSync: () => _sincronizarOrdenesServidor(forceFull: true, manual: true),
                      onLongPressSync: () => _mostrarMenuSincronizacion(hdrCtx),
                      onRefresh: _loadLocal,
                      puedeVerRepositorio: puedeVerRepositorio,
                      vistaRepositorio: true,
                      onToggleRepositorio: (v) => setState(() => _vistaRepositorio = v),
                    );
                  }),
                  const Expanded(child: CalibracionesRepositorioView()),
                ],
              )
            : dashboard,
      ),
    );
    return AppShell(currentRoute: '/os', child: content);
  }
}

// ── Filter Isolate Model & Logic ───────────────────────────────────────────
class _FilterParams {
  final List<Map<String, dynamic>> all;
  final String periodo;
  final String modalidad;
  final String? tecnico;
  final String? estado;
  final String quickStatus;
  final String tipoServicio;
  final String empresa;
  final String query;
  final int nowYear, nowMonth, nowDay;
  final bool isTecnico;
  final String currentTecnicoNombre;
  final int? currentTecnicoId;
  final bool soloEntrenamiento;
  final bool excluirEntrenamiento;

  const _FilterParams({
    required this.all,
    required this.periodo,
    required this.modalidad,
    required this.tecnico,
    required this.estado,
    this.quickStatus = 'Todas',
    this.tipoServicio = 'Todos los Servicios',
    this.empresa = 'Todas las Empresas',
    required this.query,
    required this.nowYear,
    required this.nowMonth,
    required this.nowDay,
    this.isTecnico = false,
    this.currentTecnicoNombre = '',
    this.currentTecnicoId,
    this.soloEntrenamiento = false,
    this.excluirEntrenamiento = false,
  });
}

DateTime? _parseFecha(String s) {
  if (s.isEmpty) return null;
  final d = DateTime.tryParse(s);
  if (d != null) return d;
  if (s.contains('/')) {
    final parts = s.split('/');
    if (parts.length == 3) {
      if (parts[0].length == 4) {
        return DateTime.tryParse('${parts[0]}-${parts[1].padLeft(2, '0')}-${parts[2].padLeft(2, '0')}');
      } else {
        return DateTime.tryParse('${parts[2]}-${parts[1].padLeft(2, '0')}-${parts[0].padLeft(2, '0')}');
      }
    }
  }
  return null;
}

/// Compara la fecha de una orden contra el periodo seleccionado.
/// Soporta strings con formato YYYY-MM-DD y DD/MM/YYYY sin tronar.
bool coincidePeriodo(String fechaStr, String periodo, [DateTime? ahoraRef]) {
  if (periodo == 'Todo') return true;
  if (fechaStr.trim().isEmpty) return false;
  try {
    DateTime? fechaOrden;
    try {
      fechaOrden = DateTime.parse(fechaStr.trim());
    } catch (_) {
      fechaOrden = _parseFecha(fechaStr);
    }
    if (fechaOrden == null) return true;

    final ahora = ahoraRef ?? DateTime.now();
    final f = DateTime(fechaOrden.year, fechaOrden.month, fechaOrden.day);
    final hoy = DateTime(ahora.year, ahora.month, ahora.day);
    final diffDays = hoy.difference(f).inDays;

    if (periodo == 'Hoy') {
      return diffDays == 0 ||
          (fechaOrden.year == ahora.year && fechaOrden.month == ahora.month && fechaOrden.day == ahora.day);
    } else if (periodo == 'Semana') {
      // Órdenes de los últimos 7 días móviles (ej. del 25 de septiembre al 2 de octubre)
      return (diffDays >= 0 && diffDays <= 7) ||
          (ahora.difference(fechaOrden).inDays <= 7 && ahora.difference(fechaOrden).inDays >= 0);
    } else if (periodo == 'Mes') {
      // Ventana de 30 días para evitar que el cambio de mes vacíe la tabla
      final mismoMes = fechaOrden.year == ahora.year && fechaOrden.month == ahora.month;
      final ventana30 = (diffDays >= 0 && diffDays <= 30) ||
          (ahora.difference(fechaOrden).inDays <= 30 && ahora.difference(fechaOrden).inDays >= 0);
      return mismoMes || ventana30;
    }
  } catch (_) {}
  return true;
}

List<Map<String, dynamic>> _filterIsolate(_FilterParams p) {
  final now = DateTime(p.nowYear, p.nowMonth, p.nowDay);

  // Pre-computar IDs de lotes que coinciden con los filtros de Tipo de Servicio y Empresa
  final matchingLoteIds = <String>{};
  final bool filtrarTipo = p.tipoServicio.isNotEmpty && p.tipoServicio != 'Todos los Servicios';
  final bool filtrarEmpresa = p.empresa.isNotEmpty && p.empresa != 'Todas las Empresas';

  if (filtrarTipo || filtrarEmpresa) {
    for (final os in p.all) {
      String lid = (os['id_lote'] ?? os['lote'])?.toString().trim() ?? '';
      if (lid.isEmpty) {
        final c = (os['cliente'] as String? ?? '').trim();
        final s = (os['sucursal'] as String? ?? '').trim();
        final f = (os['fecha_servicio'] as String? ?? os['fecha_os'] as String? ?? os['fecha'] as String? ?? '').split('T').first.trim();
        if (c.isNotEmpty && f.isNotEmpty) {
          lid = 'grp_${c}_${s}_$f';
        }
      }
      if (lid.isEmpty) continue;
      final matchServicio = !filtrarTipo ||
          (os['tipo_servicio']?.toString().trim().toLowerCase() == p.tipoServicio.trim().toLowerCase());
      final matchEmpresa = !filtrarEmpresa ||
          (os['cliente']?.toString().trim().toLowerCase() == p.empresa.trim().toLowerCase());
      if (matchServicio && matchEmpresa) {
        matchingLoteIds.add(lid);
      }
    }
  }

  final filtered = p.all.where((os) {
    // 0. Separación Admin Operación vs Entrenamiento (técnicos ven sus órdenes ENT- directamente)
    final bool esEnt = esOrdenEntrenamiento(os);
    if (p.soloEntrenamiento && !esEnt) return false;
    if (p.excluirEntrenamiento && esEnt) return false;

    // 1. REGLA ESTRICTA DE AISLAMIENTO POR TÉCNICO:
    // No mostrar bajo ninguna circunstancia órdenes de otros técnicos en la vista del técnico
    if (p.isTecnico) {
      final userNorm = normalizarTexto(p.currentTecnicoNombre);
      final idTec = int.tryParse(os['id_tecnico']?.toString() ?? '');
      final idRecaba = int.tryParse(os['tecnico_recaba_firma_id']?.toString() ?? '');
      final myId  = p.currentTecnicoId;

      // ── Caso A: La orden tiene id_tecnico válido ──────────────────────────
      if (idTec != null && idTec > 0) {
        if (myId != null && myId > 0) {
          // Ambos IDs conocidos: incluir si es técnico responsable O asignado para recabar firma.
          if (idTec != myId && idRecaba != myId) return false;
          // IDs iguales → incluir; ir directo a los demás filtros.
        } else if (userNorm.isNotEmpty) {
          // No tenemos ID de usuario en sesión → comparar por nombre normalizado
          final bool esMiOrden = normalizarTexto(os['tecnico'] as String? ?? '') == userNorm ||
                                 normalizarTexto(os['tecnico_nombre'] as String? ?? '') == userNorm;
          if (!esMiOrden) {
            final tecNorm = normalizarTexto(os['tecnico'] as String? ?? os['tecnico_nombre'] as String? ?? '');
            if (tecNorm.isEmpty) return true;
            final tecParts = tecNorm.split(RegExp(r'\s+'));
            final myParts  = userNorm.split(RegExp(r'\s+'));
            // Mismo primer nombre pero apellido diferente → personas distintas
            if (tecParts.length >= 2 && myParts.length >= 2 &&
                tecParts[0] == myParts[0] && tecParts[1] != myParts[1]) return false;
            if (!tecNorm.contains(userNorm) && !userNorm.contains(tecNorm)) return false;
          }
        }
      } else {
        // ── Caso B: Orden sin id_tecnico (formatos físicos o legacy) ─────────
        if (userNorm.isNotEmpty) {
          final bool esMiOrden = normalizarTexto(os['tecnico'] as String? ?? '') == userNorm ||
                                 normalizarTexto(os['tecnico_nombre'] as String? ?? '') == userNorm;
          if (!esMiOrden) {
            final tecNorm = normalizarTexto(os['tecnico'] as String? ?? os['tecnico_nombre'] as String? ?? '');
            // Sin técnico asignado → excluir para evitar fugas entre técnicos
            if (tecNorm.isEmpty) return false;
            final tecParts = tecNorm.split(RegExp(r'\s+'));
            final myParts  = userNorm.split(RegExp(r'\s+'));
            // Mismo primer nombre pero apellido diferente → personas distintas → excluir
            if (tecParts.length >= 2 && myParts.length >= 2 &&
                tecParts[0] == myParts[0] && tecParts[1] != myParts[1]) return false;
            // Verificación por nombre completo
            if (!tecNorm.contains(userNorm) && !userNorm.contains(tecNorm)) return false;
          }
        }
      }
    }

    // 2. REPARACIÓN DEL FILTRO TEMPORAL (HOY / SEMANA / MES / TODO)
    if (!p.soloEntrenamiento && p.periodo != 'Todo') {
      final fechaStr = (os['fecha'] as String? ?? '').trim();
      if (!coincidePeriodo(fechaStr, p.periodo, now)) {
        return false;
      }
    }

    if (p.modalidad.isNotEmpty && p.modalidad != 'Todas las Modalidades') {
      final isFisico = esModalidadFisica(os['modalidad'] as String?);
      if (p.modalidad == 'Solo Físicos' && !isFisico) return false;
      if (p.modalidad == 'Solo Digitales' && isFisico) return false;
    }

    if (p.tecnico != null && p.tecnico!.isNotEmpty) {
      final tecFilter = normalizarTexto(p.tecnico!);
      final tecVal = normalizarTexto(os['tecnico'] as String? ?? os['tecnico_nombre'] as String? ?? '');
      if (!tecVal.contains(tecFilter)) return false;
    }

    if (p.estado != null && p.estado!.isNotEmpty &&
        (os['estado'] as String? ?? '') != p.estado) return false;

    if (p.quickStatus != 'Todas') {
      final estUp = '${os['estado'] ?? ''} ${os['estatus'] ?? ''}'.toUpperCase();
      final bool isCanc = estUp.contains('CANCEL');
      final bool hasPdf = !isCanc && (os['has_pdf'] == 1 ||
          os['has_pdf'] == '1' ||
          os['has_pdf'] == true ||
          os['pdf_subido'] == 1 ||
          (os['pdf_path_local']?.toString().trim().isNotEmpty ?? false) ||
          (os['pdf_b64_local']?.toString().length ?? 0) > 100 ||
          (os['pdf_base64']?.toString().length ?? 0) > 100 ||
          estUp.contains('CERRAD') ||
          estUp.contains('COMPLET') ||
          estUp.contains('FINALIZ') ||
          estUp.contains('ESCAN'));
      final bool isPendFirma = !isCanc && !hasPdf && (os['pendiente_firma'] == true ||
          os['pendiente_firma'] == 1 ||
          estUp.contains('PENDIENTE_FIRMA') ||
          estUp.contains('PENDIENTE FIRMA'));
      if (p.quickStatus == 'Cerradas' && !hasPdf) return false;
      if (p.quickStatus == 'Pendiente Firma' && !isPendFirma) return false;
      if (p.quickStatus == 'Pendientes' && (hasPdf || isCanc)) return false;
      if (p.quickStatus == 'En Proceso' && (hasPdf || isCanc)) return false;
    }

    // 3. Filtros por Tipo de Servicio y Empresa / Cliente (con soporte de Lotes)
    String lid = (os['id_lote'] ?? os['lote'])?.toString().trim() ?? '';
    if (lid.isEmpty) {
      final c = (os['cliente'] as String? ?? '').trim();
      final s = (os['sucursal'] as String? ?? '').trim();
      final f = (os['fecha_servicio'] as String? ?? os['fecha_os'] as String? ?? os['fecha'] as String? ?? '').split('T').first.trim();
      if (c.isNotEmpty && f.isNotEmpty) {
        lid = 'grp_${c}_${s}_$f';
      }
    }
    final perteneceALoteCoincidente = lid.isNotEmpty && matchingLoteIds.contains(lid);

    if (!perteneceALoteCoincidente) {
      if (filtrarTipo &&
          (os['tipo_servicio']?.toString().trim().toLowerCase() != p.tipoServicio.trim().toLowerCase())) {
        return false;
      }
      if (filtrarEmpresa &&
          (os['cliente']?.toString().trim().toLowerCase() != p.empresa.trim().toLowerCase())) {
        return false;
      }
    }

    if (p.query.isNotEmpty) {
      final q = normalizarTexto(p.query);
      final etiqueta = normalizarTexto(construirEtiquetaInstrumento(os));
      final cca = normalizarTexto(extraerNumeroCca(os));
      final dve = normalizarTexto(extraerNumeroDve(os));
      final ok = etiqueta.contains(q) ||
          cca.contains(q) ||
          dve.contains(q) ||
          [
            'folio_os', 'cliente', 'sucursal', 'direccion', 'tecnico',
            'tipo_servicio', 'id_lote', 'lote', 'marca', 'modelo',
            'ns', 'serie', 'id_equipo', 'id_indicador', 'ubicacion',
          ].any((k) => normalizarTexto(os[k]?.toString() ?? '').contains(q));
      if (!ok) return false;
    }

    return true;
  }).toList();

  final uniqueMap = <String, Map<String, dynamic>>{};
  for (final os in filtered) {
    final folio = (os['folio_os'] as String? ?? '').trim();
    final key = folio.isNotEmpty
        ? folio
        : (os['local_id'] ?? os['id'] ?? '').toString();
    if (key.isNotEmpty) uniqueMap[key] = os;
  }
  return uniqueMap.values.toList();
}

// ═══════════════════════════════════════════════════════════════════════════
// VISTA PARA CELULARES (MobilePhoneDashboard - < 650px)
// ═══════════════════════════════════════════════════════════════════════════
class MobileDashboardHeader extends StatelessWidget {
  final String displayName;
  final SyncState syncState;
  final String? syncErrorMessage;
  final bool isLocalDbError;
  final bool hideTecnico;
  final bool isAdmin;
  final bool puedeVerRepositorio;
  final bool vistaRepositorio;
  final int unreadCalidadCount;
  final VoidCallback onOpenMenu;
  final VoidCallback onSync;
  final VoidCallback onCancelSync;
  final VoidCallback? onLongPressSync;
  final VoidCallback onNewDoc;
  final ValueChanged<bool>? onToggleRepositorio;
  final VoidCallback onOpenMiCalidad;
  final VoidCallback onToggleTheme;

  const MobileDashboardHeader({
    super.key,
    required this.displayName,
    required this.syncState,
    this.syncErrorMessage,
    this.isLocalDbError = false,
    required this.hideTecnico,
    this.isAdmin = false,
    this.puedeVerRepositorio = false,
    this.vistaRepositorio = false,
    this.unreadCalidadCount = 0,
    required this.onOpenMenu,
    required this.onSync,
    required this.onCancelSync,
    this.onLongPressSync,
    required this.onNewDoc,
    this.onToggleRepositorio,
    required this.onOpenMiCalidad,
    required this.onToggleTheme,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final screenWidth = MediaQuery.sizeOf(context).width;
    final isNarrowPhone = screenWidth < 480.0;

    final rawName = displayName.trim();
    final firstName = rawName.isNotEmpty ? rawName.split(RegExp(r'\s+')).first : 'Técnico';

    final isOffline = syncState == SyncState.offline;
    final isServerError = syncState == SyncState.error;
    final isSyncing = syncState == SyncState.syncing;
    final Color statusDotColor = isOffline
        ? const Color(0xFFEF4444)
        : (isServerError || isSyncing ? c.dotAmber : const Color(0xFF22C55E));
    final String statusTooltip = isOffline
        ? 'Sin conexión'
        : (isServerError
            ? (syncErrorMessage?.isNotEmpty == true
                ? syncErrorMessage!
                : (isLocalDbError ? 'Error BD local' : 'Error del servidor'))
            : (isSyncing ? 'Sincronizando…' : 'En línea'));

    return Container(
      padding: EdgeInsets.symmetric(
        horizontal: isNarrowPhone ? 8 : 12,
        vertical: isNarrowPhone ? 6 : 10,
      ),
      decoration: BoxDecoration(
        color: c.surface,
        border: Border(bottom: BorderSide(color: c.border)),
      ),
      child: Row(
        children: [
          IconButton(
            icon: Icon(Icons.menu_rounded, color: c.textPrimary, size: 24),
            constraints: BoxConstraints(
              minWidth: isNarrowPhone ? 40 : 44,
              minHeight: 44,
            ),
            padding: EdgeInsets.zero,
            onPressed: onOpenMenu,
            tooltip: 'Menú',
          ),
          const SizedBox(width: 4),
          Expanded(
            child: isNarrowPhone
                ? Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Flexible(
                        child: Text(
                          vistaRepositorio ? 'Calibraciones' : 'Órdenes',
                          key: const Key('mobile_dashboard_title'),
                          maxLines: 1,
                          softWrap: false,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: c.textPrimary,
                            fontWeight: FontWeight.w700,
                            fontSize: 16,
                            letterSpacing: -0.2,
                          ),
                        ),
                      ),
                      const SizedBox(width: 7),
                      Tooltip(
                        message: statusTooltip,
                        child: Container(
                          key: const Key('mobile_status_dot'),
                          width: 8,
                          height: 8,
                          decoration: BoxDecoration(
                            color: statusDotColor,
                            shape: BoxShape.circle,
                          ),
                        ),
                      ),
                    ],
                  )
                : Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        'Hola, $firstName',
                        maxLines: 1,
                        softWrap: false,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: c.textPrimary,
                          fontWeight: FontWeight.w700,
                          fontSize: 16,
                          letterSpacing: -0.2,
                        ),
                      ),
                      Text(
                        vistaRepositorio ? 'Repositorio de Calibraciones' : 'Básculas PESA · Órdenes',
                        key: const Key('mobile_dashboard_title'),
                        maxLines: 1,
                        softWrap: false,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(color: c.textSecondary, fontSize: 11.5),
                      ),
                    ],
                  ),
          ),
          if (!isNarrowPhone) ...[
            Tooltip(
              message: statusTooltip,
              child: PesaStatusBadge(
                label: isOffline
                    ? 'Offline'
                    : (isServerError
                        ? (isLocalDbError ? 'Error BD local' : 'Error')
                        : (isSyncing ? 'Sincronizando' : 'En línea')),
                dotColor: statusDotColor,
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
              ),
            ),
            const SizedBox(width: 2),
          ],
          if (!isNarrowPhone || !isAdmin || unreadCalidadCount > 0)
            IconButton(
              key: const Key('btn_mi_calidad_bell_mobile'),
              constraints: BoxConstraints(minWidth: isNarrowPhone ? 36 : 40, minHeight: 40),
              padding: EdgeInsets.zero,
              tooltip: unreadCalidadCount > 0
                  ? 'Mi Calidad: $unreadCalidadCount observación(es) sin leer'
                  : 'Mi Calidad y Observaciones',
              onPressed: onOpenMiCalidad,
              icon: Stack(
                clipBehavior: Clip.none,
                children: [
                  Icon(
                    unreadCalidadCount > 0
                        ? Icons.notifications_active_outlined
                        : Icons.notifications_outlined,
                    color: unreadCalidadCount > 0 ? c.brandAccent : c.textPrimary,
                    size: isNarrowPhone ? 20 : 21,
                  ),
                  if (unreadCalidadCount > 0)
                    Positioned(
                      top: -4,
                      right: -6,
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                        constraints: const BoxConstraints(minWidth: 16, minHeight: 15),
                        decoration: BoxDecoration(
                          color: _kCarmineRed,
                          borderRadius: BorderRadius.circular(8),
                        ),
                        alignment: Alignment.center,
                        child: Text(
                          unreadCalidadCount > 99 ? '99+' : '$unreadCalidadCount',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 9.5,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
            ),
          if (!isNarrowPhone)
            IconButton(
              key: const Key('dashboard_theme_toggle_mobile'),
              constraints: const BoxConstraints(minWidth: 40, minHeight: 44),
              icon: Icon(
                c.isDark ? Icons.light_mode_outlined : Icons.dark_mode_outlined,
                color: c.textPrimary,
                size: 20,
              ),
              tooltip: c.isDark ? 'Cambiar a Modo Claro' : 'Cambiar a Modo Oscuro',
              onPressed: onToggleTheme,
            ),
          GestureDetector(
            onLongPress: onLongPressSync,
            child: IconButton(
              constraints: BoxConstraints(
                minWidth: isNarrowPhone ? 40 : 44,
                minHeight: 44,
              ),
              padding: EdgeInsets.zero,
              icon: isSyncing
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2, color: _kCarmineRed),
                    )
                  : Icon(Icons.sync_rounded, color: c.textPrimary, size: 22),
              onPressed: isSyncing ? onCancelSync : onSync,
              tooltip: isSyncing ? 'Toca para cancelar' : 'Sincronizar',
            ),
          ),
          if (!hideTecnico)
            IconButton(
              constraints: BoxConstraints(
                minWidth: isNarrowPhone ? 40 : 44,
                minHeight: 44,
              ),
              padding: EdgeInsets.zero,
              icon: Icon(Icons.add_circle_rounded, color: c.brandAccent, size: 25),
              tooltip: 'Nuevo Documento',
              onPressed: onNewDoc,
            ),
          if (!isNarrowPhone && puedeVerRepositorio && onToggleRepositorio != null)
            IconButton(
              key: const Key('os_vista_selector'),
              constraints: const BoxConstraints(minWidth: 44, minHeight: 44),
              icon: Icon(
                vistaRepositorio ? Icons.assignment_outlined : Icons.folder_copy_outlined,
                color: vistaRepositorio ? c.brandAccent : c.textPrimary,
                size: 21,
              ),
              tooltip: vistaRepositorio ? 'Ver Órdenes' : 'Repositorio Calibraciones',
              onPressed: () => onToggleRepositorio!(!vistaRepositorio),
            ),
        ],
      ),
    );
  }
}

class _MobilePhoneDashboard extends StatelessWidget {
  final _OsListScreenState state;
  final SyncService sync;
  final bool hideTecnico;
  final bool puedeVerRepositorio;
  final bool vistaRepositorio;
  final ValueChanged<bool>? onToggleRepositorio;

  const _MobilePhoneDashboard({
    required this.state,
    required this.sync,
    required this.hideTecnico,
    this.puedeVerRepositorio = false,
    this.vistaRepositorio = false,
    this.onToggleRepositorio,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final bottom = MediaQuery.of(context).viewPadding.bottom;
    final auth = context.watch<AuthService>();
    final isNarrowPhone = MediaQuery.sizeOf(context).width < 480.0;
    int unreadCalidad = 0;
    try {
      unreadCalidad = context.watch<MiCalidadService>().noLeidasFallas;
    } catch (_) {}

    return Container(
      color: c.canvas,
      child: Column(
        children: [
          // ── 1. HEADER LIMPIO RESPONSIVE (1 sola línea en celular angosto) ─
          MobileDashboardHeader(
            displayName: auth.displayName,
            syncState: sync.state,
            syncErrorMessage: sync.errorMessage,
            isLocalDbError: sync.isLocalDbError,
            hideTecnico: hideTecnico,
            isAdmin: auth.isAdmin,
            puedeVerRepositorio: puedeVerRepositorio,
            vistaRepositorio: vistaRepositorio,
            unreadCalidadCount: unreadCalidad,
            onOpenMenu: () => AppShell.toggleMenu(context),
            onSync: () => state._sincronizarOrdenesServidor(manual: true),
            onCancelSync: sync.forceResetSync,
            onLongPressSync: () => state._mostrarMenuSincronizacion(context),
            onNewDoc: () async {
              await context.push('/nuevo-doc');
              await state._loadLocal();
            },
            onToggleRepositorio: onToggleRepositorio,
            onOpenMiCalidad: () => context.go('/mi-calidad'),
            onToggleTheme: () => ThemeController.instance.toggleLightDark(context),
          ),

          // ── 1.4 CONTROL SEGMENTADO ADMIN: Operación | Entrenamiento (N) ──
          state._buildAdminEntrenamientoBar(context),

          if (isNarrowPhone && puedeVerRepositorio && onToggleRepositorio != null)
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
              decoration: BoxDecoration(
                color: c.surface,
                border: Border(bottom: BorderSide(color: c.border)),
              ),
              child: Row(
                children: [
                  OutlinedButton.icon(
                    key: const Key('os_vista_selector'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: vistaRepositorio ? Colors.white : c.textPrimary,
                      backgroundColor: vistaRepositorio ? _kCarmineRed : c.surface,
                      side: BorderSide(color: vistaRepositorio ? _kCarmineRed : c.border),
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                      minimumSize: const Size(0, 30),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
                    ),
                    onPressed: () => onToggleRepositorio!(!vistaRepositorio),
                    icon: Icon(
                      vistaRepositorio ? Icons.assignment_outlined : Icons.folder_copy_outlined,
                      size: 14,
                    ),
                    label: Text(
                      vistaRepositorio ? 'Ver Órdenes' : 'Repositorio Calibraciones',
                      style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
                    ),
                  ),
                ],
              ),
            ),

          // ── 1.5 BARRA DE ESTADO DE SINCRONIZACIÓN + ACCIÓN MANUAL ────────
          Container(
            width: double.infinity,
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
            decoration: BoxDecoration(
              color: c.canvas,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            child: Row(
              children: [
                Icon(
                  sync.state == SyncState.offline
                      ? Icons.wifi_off_rounded
                      : (sync.syncWarnings.isNotEmpty || sync.state == SyncState.error
                          ? Icons.warning_amber_rounded
                          : Icons.cloud_done_outlined),
                  size: 14,
                  color: sync.state == SyncState.offline || sync.state == SyncState.error
                      ? _kCarmineRed
                      : (sync.syncWarnings.isNotEmpty ? c.dotAmber : c.textSecondary),
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    sync.state == SyncState.offline
                        ? 'Sin conexión a la red · ${sync.syncSummaryLabel}'
                        : (sync.state == SyncState.error && (sync.errorMessage ?? '').isNotEmpty
                            ? sync.errorMessage!
                            : (sync.syncWarnings.isNotEmpty
                                ? '${sync.syncSummaryLabel} · ${sync.syncWarnings.first}'
                                : sync.syncSummaryLabel)),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      fontSize: 11.5,
                      color: (sync.state == SyncState.offline || sync.state == SyncState.error)
                          ? c.brandAccent
                          : c.textSecondary,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                InkWell(
                  borderRadius: BorderRadius.circular(6),
                  onTap: sync.state == SyncState.syncing
                      ? null
                      : () => state._sincronizarOrdenesServidor(forceFull: true, manual: true),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
                    child: Text(
                      sync.state == SyncState.syncing ? 'Sincronizando…' : 'Sincronizar ahora',
                      style: TextStyle(
                        fontSize: 11.5,
                        color: c.brandAccent,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          if (state._searchingRemote)
            LinearProgressIndicator(
              minHeight: 2,
              color: _kCarmineRed,
              backgroundColor: c.border,
            ),
          const _PendientesSubidaBanner(),
          const _SolicitudFirmaWindowsBanner(),
          const _MiCalidadAlertCard(),

          // ── 2. KPI SUMMARY (Grid 2x2 Corporativo — cifras en tabular) ───
          Container(
            padding: const EdgeInsets.fromLTRB(12, 12, 12, 8),
            child: Row(
              children: [
                Expanded(
                  child: Column(
                    children: [
                      _buildMobileKpiCard(
                        context,
                        'TOTAL PERÍODO',
                        state._kpiTotal,
                        active: state._quickStatus == 'Todas',
                        onTap: () {
                          state.setState(() => state._quickStatus = 'Todas');
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(height: 8),
                      _buildMobileKpiCard(
                        context,
                        'CERRADAS',
                        state._kpiCerrado,
                        dotColor: c.dotGreen,
                        active: state._quickStatus == 'Cerradas',
                        onTap: () {
                          state.setState(() => state._quickStatus = state._quickStatus == 'Cerradas' ? 'Todas' : 'Cerradas');
                          state._applyFilters();
                        },
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Column(
                    children: [
                      _buildMobileKpiCard(
                        context,
                        'EN PROCESO',
                        state._kpiProceso,
                        dotColor: c.dotAmber,
                        active: state._quickStatus == 'En Proceso',
                        onTap: () {
                          state.setState(() => state._quickStatus = state._quickStatus == 'En Proceso' ? 'Todas' : 'En Proceso');
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(height: 8),
                      _buildMobileKpiCard(
                        context,
                        'FORMATOS FÍSICOS',
                        state._kpiFisico,
                        dotColor: c.dotNeutral,
                        active: state._modalidad == 'Solo Físicos',
                        onTap: () {
                          state.setState(() => state._modalidad = state._modalidad == 'Solo Físicos' ? 'Todas las Modalidades' : 'Solo Físicos');
                          state._applyFilters();
                        },
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),

          // ── 3. CHIPS DE ESTADO RÁPIDOS + BÚSQUEDA (48dp) ─────────────────
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
            child: Column(
              children: [
                SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  padding: const EdgeInsets.only(right: 20),
                  physics: const BouncingScrollPhysics(),
                  child: Row(
                    children: [
                      for (final st in ['Todas', 'Pendientes', 'En Proceso', 'Pendiente Firma', 'Cerradas']) ...[
                        ChoiceChip(
                          label: Text(st),
                          selected: state._quickStatus == st,
                          selectedColor: _kCarmineRed,
                          showCheckmark: false,
                          materialTapTargetSize: MaterialTapTargetSize.padded,
                          labelStyle: TextStyle(
                            fontSize: 12.5,
                            fontWeight: FontWeight.w600,
                            color: state._quickStatus == st ? Colors.white : c.textPrimary,
                          ),
                          backgroundColor: c.surface,
                          side: BorderSide(
                            color: state._quickStatus == st ? _kCarmineRed : c.border,
                          ),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                          onSelected: (_) {
                            state.setState(() => state._quickStatus = st);
                            state._applyFilters();
                          },
                        ),
                        const SizedBox(width: 6),
                      ],
                      _buildMobileChipDropdown(
                        context: context,
                        label: state._periodo == 'Todo' ? 'Periodo' : state._periodo,
                        items: const ['Todo', 'Hoy', 'Semana', 'Mes'],
                        onSelected: (val) {
                          state.setState(() => state._periodo = val);
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(width: 6),
                      _buildMobileChipDropdown(
                        context: context,
                        label: state._modalidad,
                        items: const ['Todas las Modalidades', 'Solo Físicos', 'Solo Digitales'],
                        onSelected: (val) {
                          state.setState(() => state._modalidad = val);
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(width: 6),
                      _buildMobileChipDropdown(
                        context: context,
                        label: state._filtroTipoServicio,
                        items: state._listaTiposServicio,
                        onSelected: (val) {
                          state.setState(() => state._filtroTipoServicio = val);
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(width: 6),
                      _buildMobileChipDropdown(
                        context: context,
                        label: state._filtroEmpresa,
                        items: state._listaEmpresas,
                        onSelected: (val) {
                          state.setState(() => state._filtroEmpresa = val);
                          state._applyFilters();
                        },
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 8),
                ConstrainedBox(
                  constraints: const BoxConstraints(minHeight: 44),
                  child: TextField(
                    controller: state._searchCtrl,
                    style: TextStyle(fontSize: 13.5, color: c.textPrimary),
                    decoration: InputDecoration(
                      hintText: 'Buscar folio, cliente, marca, modelo, serie, CCA/DVE…',
                      hintStyle: TextStyle(color: c.textTertiary, fontSize: 13),
                      prefixIcon: Icon(Icons.search_rounded, size: 20, color: c.textSecondary),
                      suffixIcon: state._query.isNotEmpty
                          ? IconButton(
                              icon: Icon(Icons.close_rounded, size: 18, color: c.textSecondary),
                              onPressed: () {
                                state._searchDebounceTimer?.cancel();
                                state._searchCtrl.clear();
                                state.setState(() => state._query = '');
                                state._applyFilters();
                              },
                            )
                          : null,
                      isDense: true,
                      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                      filled: true,
                      fillColor: c.isDark ? c.surfaceElevated : c.surface,
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.borderStrong),
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.borderStrong),
                      ),
                      focusedBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.brandAccent, width: 1.5),
                      ),
                    ),
                    onChanged: state._onSearchQueryChanged,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 6),

          // ── 4. LISTA DE TARJETAS TÉCNICAS ────────────────────────────────
          Expanded(
            child: state._loading
                ? const Center(child: CircularProgressIndicator(color: _kCarmineRed))
                : state._filtered.isEmpty
                    ? _EmptyState(onSync: () => context.read<SyncService>().performSync())
                    : _buildMobileCardList(context),
          ),
          SizedBox(height: bottom > 0 ? bottom : 8),
        ],
      ),
    );
  }

  Widget _buildMobileKpiCard(
    BuildContext context,
    String label,
    int value, {
    Color? dotColor,
    bool active = false,
    VoidCallback? onTap,
  }) {
    final c = PesaColors.of(context);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(12),
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(
          color: c.surface,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(
            color: active ? c.brandAccent : c.border,
            width: active ? 1.5 : 1,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Row(
              children: [
                if (dotColor != null) ...[
                  PesaSemanticDot(color: dotColor, size: 6),
                  const SizedBox(width: 6),
                ],
                Expanded(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: c.textSecondary,
                      fontSize: 10.5,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 0.4,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 4),
            Text(
              value.toString(),
              maxLines: 1,
              style: TextStyle(
                color: c.textPrimary,
                fontSize: 22,
                fontWeight: FontWeight.w700,
                height: 1.1,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildMobileChipDropdown({
    required BuildContext context,
    required String label,
    required List<String> items,
    required ValueChanged<String> onSelected,
  }) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10),
      height: 32,
      decoration: BoxDecoration(
        color: c.surface,
        border: Border.all(color: c.border),
        borderRadius: BorderRadius.circular(16),
      ),
      child: DropdownButtonHideUnderline(
        child: DropdownButton<String>(
          dropdownColor: c.surface,
          hint: Text(label, style: TextStyle(fontSize: 12, color: c.textPrimary)),
          isDense: true,
          icon: Icon(Icons.arrow_drop_down, size: 18, color: c.textSecondary),
          items: items.map((item) {
            return DropdownMenuItem<String>(
              value: item,
              child: Text(item, style: TextStyle(fontSize: 12, color: c.textPrimary)),
            );
          }).toList(),
          onChanged: (v) {
            if (v != null) onSelected(v);
          },
        ),
      ),
    );
  }

  Widget _buildMobileCardList(BuildContext context) {
    final groups = state._groupByLote(state._filtered);

    return ListView.builder(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
      itemCount: groups.length,
      itemBuilder: (ctx, i) {
        final group = groups[i];
        if (group.isLote) {
          return RepaintBoundary(
            key: ValueKey('mob_lote_${group.loteKey}'),
            child: _MobileLoteCard(
              group: group,
              state: state,
              onCaptura: (os) async {
                await navegarCapturaSegunTipo(ctx, Map<String, dynamic>.from(os));
                await state._loadLocal();
              },
            ),
          );
        }
        final os = group.items.first;
        return RepaintBoundary(
          key: ValueKey('mob_os_${os['folio_os'] ?? os['folio'] ?? i}'),
          child: _MobileOsCard(
            os: os,
            onCaptura: () async {
              await navegarCapturaSegunTipo(ctx, Map<String, dynamic>.from(os));
              await state._loadLocal();
            },
            onAbrirPdf: state._abrirPdf,
            onDescargarPdf: state._descargarPdfConNomenclatura,
            onRehacer: state._mostrarDialogoRehacerToma,
            onEliminarDatos: state._mostrarDialogoEliminarDatosDesdeCero,
            onSubirPdfManual: state._subirPdfManual,
            onEmail: state._manejarAccionEmail,
          ),
        );
      },
    );
  }
}

// ── Mobile Individual Technical Card ───────────────────────────────────────
class _MobileOsCard extends StatelessWidget {
  final Map<String, dynamic> os;
  final VoidCallback onCaptura;
  final Function(BuildContext, Map<String, dynamic>) onAbrirPdf;
  final Function(BuildContext, Map<String, dynamic>) onDescargarPdf;
  final Function(BuildContext, Map<String, dynamic>) onRehacer;
  final Function(BuildContext, Map<String, dynamic>) onEliminarDatos;
  final Function(BuildContext, Map<String, dynamic>) onSubirPdfManual;
  final Function(BuildContext, Map<String, dynamic>) onEmail;

  const _MobileOsCard({
    required this.os,
    required this.onCaptura,
    required this.onAbrirPdf,
    required this.onDescargarPdf,
    required this.onRehacer,
    required this.onEliminarDatos,
    required this.onSubirPdfManual,
    required this.onEmail,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final folioStr  = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    final syncSt    = (os['sync_status'] as String? ?? '');

    final bool isCancelada = _OsListScreenState.esCancelada(os);
    final bool pdfReal = !isCancelada && _OsListScreenState.tienePdfReal(os);
    final bool isPendFirma = _OsListScreenState.esPendienteFirma(os);
    final bool esModoRecabar = SyncService.esModoRecabarFirmaParaUsuario(os);
    final String tecOrigNombre = (os['tecnico'] ?? os['tecnico_nombre'] ?? '').toString().trim();
    final String recabaFirmaNombre = (os['tecnico_recaba_firma_nombre'] ?? '').toString().trim();
    final bool noIniciada = !isCancelada && _OsListScreenState.sinIniciar(os);
    final bool isFisico = esModalidadFisica(os['modalidad'] as String?);
    final String loteRef = ((os['id_lote'] ?? os['lote'])?.toString() ?? '').trim();
    final bool perteneceALote = loteRef.isNotEmpty && loteRef.toLowerCase() != 'null' && loteRef.toLowerCase() != 'none';
    final bool esAdmin = AuthService.usuarioActual?.isAdmin == true || context.read<AuthService>().isAdmin;

    final String estatusRemoto = (os['estatus'] ?? os['estado'] ?? '').toString().trim();
    final bool isCerrado = pdfReal;

    final String estatusLabel = isCancelada
        ? 'Cancelada'
        : (isCerrado
            ? (estatusRemoto.isNotEmpty && !estatusRemoto.toLowerCase().contains('sin formato') && !estatusRemoto.toLowerCase().contains('asignada') ? estatusRemoto : 'Cerrado')
            : (isPendFirma ? 'Pendiente Firma' : (noIniciada ? 'Sin Formato' : 'En Proceso')));
    final Color estatusFg = isCancelada ? c.textSecondary : c.textPrimary;
    final Color estatusBg = c.surfaceMuted;

    final bool isSincronizado = syncSt == 'SINCRONIZADO' ||
        syncSt == 'SINCRONIZADO_RENDER' ||
        os['is_synced'] == 1 ||
        os['is_synced'] == '1' ||
        os['sync_check_status'] == 'SUBIDA_SERVIDOR' ||
        os['sync_check_status'] == 'AUDITADA_ADMIN' ||
        os['sync_check_status'] == 'ABIERTO' ||
        (pdfReal && syncSt != 'PENDIENTE_ACTUALIZAR');

    final fechaStr = (os['fecha'] as String? ?? '').split('T').first.split(' ').first;
    final ButtonStyle secondaryBtnStyle = ElevatedButton.styleFrom(
      backgroundColor: c.isDark ? c.surfaceElevated : c.surface,
      foregroundColor: c.textPrimary,
      elevation: 0,
      padding: const EdgeInsets.symmetric(horizontal: 4),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(6),
        side: BorderSide(color: c.borderStrong),
      ),
    );

    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: isCancelada ? c.surfaceMuted : c.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: c.border, width: 1),
        boxShadow: (isCancelada || c.isDark)
            ? const []
            : [
                BoxShadow(
                  color: Colors.black.withValues(alpha: 0.02),
                  blurRadius: 4,
                  offset: const Offset(0, 2),
                ),
              ],
      ),
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Fila Superior: Folio + Chips CCA/DVE en Wrap + Especificaciones multilínea sin truncar
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(
                child: Builder(
                  builder: (context) {
                    final ccaVal = extraerNumeroCca(os);
                    final dveVal = extraerNumeroDve(os);
                    final specsStr = construirEspecificacionesInstrumento(os);
                    return Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Wrap(
                          spacing: 6,
                          runSpacing: 4,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Text(
                              folioStr.isNotEmpty ? folioStr : '—',
                              style: TextStyle(
                                fontSize: 13.5,
                                fontWeight: FontWeight.w800,
                                color: isCancelada ? c.textTertiary : c.textPrimary,
                                decoration: isCancelada ? TextDecoration.lineThrough : null,
                                height: 1.25,
                              ),
                            ),
                            if (esOrdenEntrenamiento(os))
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: c.surfaceMuted,
                                  borderRadius: BorderRadius.circular(5),
                                  border: Border.all(color: c.borderStrong),
                                ),
                                child: Text(
                                  'Entrenamiento',
                                  style: TextStyle(
                                    fontSize: 10,
                                    fontWeight: FontWeight.w600,
                                    color: c.textPrimary,
                                  ),
                                ),
                              ),
                          ],
                        ),
                        if (ccaVal.isNotEmpty || dveVal.isNotEmpty) ...[
                          const SizedBox(height: 4),
                          Wrap(
                            spacing: 6,
                            runSpacing: 4,
                            children: [
                              if (ccaVal.isNotEmpty)
                                _RegPillChip(prefix: 'CCA', value: ccaVal),
                              if (dveVal.isNotEmpty)
                                _RegPillChip(prefix: 'DVE', value: dveVal),
                            ],
                          ),
                        ],
                        if (esModoRecabar || recabaFirmaNombre.isNotEmpty) ...[
                          const SizedBox(height: 5),
                          PesaStatusBadge(
                            label: esModoRecabar
                                ? 'Recabar firma · Realizó: ${tecOrigNombre.isNotEmpty ? tecOrigNombre : 'Técnico'}'
                                : 'Recaba firma: $recabaFirmaNombre',
                            dotColor: c.dotAmber,
                            padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                          ),
                        ],
                        if (specsStr.isNotEmpty) ...[
                          const SizedBox(height: 4),
                          Text(
                            specsStr,
                            softWrap: true,
                            maxLines: 3,
                            style: TextStyle(
                              fontSize: 12,
                              color: c.textSecondary,
                              height: 1.35,
                            ),
                          ),
                        ],
                      ],
                    );
                  },
                ),
              ),
              const SizedBox(width: 8),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: estatusBg,
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(color: c.border),
                ),
                child: Text(
                  estatusLabel,
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.bold,
                    color: estatusFg,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),

          // Fila Media: Cliente (14px semi-bold) + Sucursal multilínea sin cortar
          Text(
            os['cliente'] as String? ?? 'Sin cliente',
            softWrap: true,
            maxLines: 2,
            style: TextStyle(
              fontSize: 14,
              fontWeight: FontWeight.w600,
              color: c.textPrimary,
            ),
          ),
          if ((os['sucursal'] ?? '').toString().isNotEmpty) ...[
            const SizedBox(height: 2),
            Text(
              os['sucursal'].toString(),
              softWrap: true,
              maxLines: 3,
              style: TextStyle(
                fontSize: 12,
                color: c.textSecondary,
                height: 1.3,
              ),
            ),
          ],
          const SizedBox(height: 4),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
            decoration: BoxDecoration(
              color: c.surfaceMuted,
              borderRadius: BorderRadius.circular(4),
              border: Border.all(color: c.border, width: 0.8),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.person_outline, size: 13, color: c.textSecondary),
                const SizedBox(width: 4),
                Flexible(
                  child: Text(
                    'Técnico: ${os['tecnico_nombre'] ?? os['tecnico'] ?? 'Sin asignar'}',
                    style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w600,
                      color: c.textPrimary,
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 8),

          // Fila de Metadatos (Wrap: se reacomoda en Fold doblado sin recortes)
          Wrap(
            spacing: 6,
            runSpacing: 6,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                decoration: BoxDecoration(
                  color: c.surfaceElevated,
                  borderRadius: BorderRadius.circular(4),
                ),
                child: Text(
                  os['tipo_servicio'] as String? ?? 'Servicio',
                  style: TextStyle(
                    fontSize: 11,
                    color: c.textPrimary,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Builder(
                builder: (_) {
                  final creRaw = (os['creado_formato_at'] ?? os['fecha'] ?? fechaStr).toString();
                  final servRaw = (os['fecha_servicio'] ?? '').toString().trim();
                  final firRaw = resolverFechaConclusionRaw(os);
                  final creCorto = formatearFechaCortaEs(creRaw);
                  final servCorto = servRaw.isNotEmpty ? formatearFechaCortaEs(servRaw) : '';
                  final firCorto = firRaw.isNotEmpty ? formatearFechaHoraCortaEs(firRaw) : '';
                  return Wrap(
                    spacing: 6,
                    runSpacing: 2,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      Text(
                        'Asignado: $creCorto',
                        style: TextStyle(
                          fontSize: 11.5,
                          color: c.textSecondary,
                        ),
                      ),
                      if (servCorto.isNotEmpty)
                        Text(
                          '· Servicio: $servCorto',
                          style: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: c.textPrimary,
                          ),
                        ),
                      if (firCorto.isNotEmpty)
                        Text(
                          '· Conclusión: $firCorto',
                          style: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: c.dotGreen,
                          ),
                        )
                      else if (isPendFirma)
                        Text(
                          '· Pend. firma',
                          style: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: c.dotAmber,
                          ),
                        ),
                    ],
                  );
                },
              ),
              EmailStatusBadge(
                enviado: estadoCorreoOs(os) == 'enviado',
                enCola: estadoCorreoOs(os) == 'cola',
                correo: (os['correo_cliente'] ?? '').toString(),
                onTap: () => onEmail(context, os),
              ),
              const SizedBox(width: 6),
              SyncCheckBadge(
                status: (os['sync_check_status'] as String?)?.isNotEmpty == true
                    ? os['sync_check_status'] as String
                    : (isSincronizado ? 'SUBIDA_SERVIDOR' : 'RECIBIDA_TABLET'),
                showLabel: true,
              ),
            ],
          ),
          const SizedBox(height: 12),

          // Fila Inferior (Acciones ergonómicas táctiles — paleta corporativa minimalista Básculas PESA)
          if (isCancelada) ...[
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
              decoration: BoxDecoration(
                color: c.surface,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: c.border),
              ),
              child: Row(
                children: [
                  Icon(Icons.remove_circle_outline_rounded, size: 15, color: c.textSecondary),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      'No utilizada · Motivo: ${((os['motivo_no_utilizada'] ?? os['motivo_cancelacion']) ?? '').toString().trim().isNotEmpty ? ((os['motivo_no_utilizada'] ?? os['motivo_cancelacion'])).toString().trim() : 'Descartada del lote'}',
                      style: TextStyle(fontSize: 11.5, color: c.textSecondary, fontWeight: FontWeight.w600),
                    ),
                  ),
                  if (esAdmin)
                    TextButton.icon(
                      style: TextButton.styleFrom(
                        foregroundColor: c.textPrimary,
                        visualDensity: VisualDensity.compact,
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                      ),
                      onPressed: () => context.findAncestorStateOfType<_OsListScreenState>()?._reactivarOrdenCancelada(context, os),
                      icon: const Icon(Icons.restore_rounded, size: 15),
                      label: const Text('Reactivar', style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700)),
                    ),
                ],
              ),
            ),
          ] else if (isCerrado) ...[
            // A) TIENE PDF REAL GENERADO O ADJUNTADO
            Row(
              children: [
                Expanded(
                  child: SizedBox(
                    height: 44,
                    child: ElevatedButton.icon(
                      style: secondaryBtnStyle,
                      onPressed: () => onAbrirPdf(context, os),
                      icon: const Icon(Icons.picture_as_pdf_outlined, size: 15),
                      label: const Text(
                        'Ver PDF',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: SizedBox(
                    height: 44,
                    child: ElevatedButton.icon(
                      style: secondaryBtnStyle,
                      onPressed: () => onDescargarPdf(context, os),
                      icon: const Icon(Icons.download_outlined, size: 15),
                      label: const Text(
                        'Descargar',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: SizedBox(
                    height: 44,
                    child: ElevatedButton.icon(
                      style: secondaryBtnStyle,
                      onPressed: () => onRehacer(context, os),
                      icon: const Icon(Icons.refresh_rounded, size: 15),
                      label: const Text(
                        'Rehacer',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                Expanded(
                  child: SizedBox(
                    height: 40,
                    child: Builder(
                      builder: (context) {
                        final item = os;
                        final String estCorreo = estadoCorreoOs(item);
                        final bool correoEnviado = estCorreo == 'enviado';
                        final bool enCola = estCorreo == 'cola';
                        final st = context.findAncestorStateOfType<_OsListScreenState>();
                        final bool enviando = st != null && st._estaEnviandoEmail;
                        return ElevatedButton.icon(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: enviando ? c.surfaceMuted : (c.isDark ? c.surfaceElevated : c.surface),
                            foregroundColor: enviando ? c.textTertiary : c.textPrimary,
                            elevation: 0,
                            side: BorderSide(color: c.borderStrong),
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
                            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                          ),
                          icon: Icon(enviando ? Icons.hourglass_top_rounded : (correoEnviado ? Icons.mark_email_read : (enCola ? Icons.schedule_send : Icons.mail_outline)), size: 14),
                          label: Text(
                            enviando ? "Enviando..." : (correoEnviado ? "Reenviar" : (enCola ? "En cola" : "Correo")),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                          ),
                          onPressed: enviando ? null : () => onEmail(context, os),
                        );
                      },
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: SizedBox(
                    height: 40,
                    child: ElevatedButton.icon(
                      style: secondaryBtnStyle,
                      onPressed: () => onSubirPdfManual(context, os),
                      icon: const Icon(Icons.upload_file_rounded, size: 16),
                      label: const Text(
                        'Subir PDF',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ),
                ),
                if (!(AuthService.usuarioActual?.isRecepcion == true)) ...[
                  const SizedBox(width: 8),
                  Expanded(
                    child: SizedBox(
                      height: 40,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: c.isDark ? c.surfaceElevated : c.surface,
                          foregroundColor: c.brandAccent,
                          elevation: 0,
                          padding: const EdgeInsets.symmetric(horizontal: 4),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(6),
                            side: BorderSide(color: c.brandAccent),
                          ),
                        ),
                        onPressed: () => onEliminarDatos(context, os),
                        icon: const Icon(Icons.delete_forever_rounded, size: 16),
                        label: const Text(
                          'Eliminar',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                        ),
                      ),
                    ),
                  ),
                ],
              ],
            ),
          ] else ...[
            // B) SIN PDF / SIN INICIAR / PENDIENTE (botón primario en Rojo Corporativo #C8102E)
            if (isFisico) ...[
              SizedBox(
                width: double.infinity,
                height: 44,
                child: ElevatedButton.icon(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: _kCarmineRed,
                    foregroundColor: Colors.white,
                    elevation: 0,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(6),
                    ),
                  ),
                  onPressed: () => context.push('/escaneo', extra: {'folio_os': os['folio_os'] ?? ''}),
                  icon: const Icon(Icons.camera_alt_rounded, size: 18),
                  label: const Text(
                    'Adjuntar PDF / Escaneo',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
            ] else ...[
              SizedBox(
                width: double.infinity,
                height: 44,
                child: ElevatedButton.icon(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: _kCarmineRed,
                    foregroundColor: Colors.white,
                    elevation: 0,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(6),
                    ),
                  ),
                  onPressed: onCaptura,
                  icon: Icon(
                    esModoRecabar ? Icons.draw_outlined : (noIniciada ? Icons.edit : Icons.edit_document),
                    size: 18,
                  ),
                  label: Text(
                    esModoRecabar
                        ? 'Abrir Vista Previa y Recabar Firma del Cliente'
                        : (noIniciada ? 'Iniciar Captura' : 'Continuar Toma de Datos'),
                    style: const TextStyle(fontSize: 13, fontWeight: FontWeight.bold),
                  ),
                ),
              ),
              if (esAdmin && !isCerrado && !isCancelada) ...[
                const SizedBox(height: 8),
                SizedBox(
                  width: double.infinity,
                  height: 40,
                  child: ElevatedButton.icon(
                    style: secondaryBtnStyle,
                    onPressed: () => context.findAncestorStateOfType<_OsListScreenState>()?._mostrarDialogoAsignarRecabarFirma(context, os: os),
                    icon: const Icon(Icons.assignment_ind_outlined, size: 16),
                    label: const Text(
                      'Asignar para recabar firma',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
                    ),
                  ),
                ),
              ],
            ],
            const SizedBox(height: 8),
            Row(
              children: [
                Expanded(
                  child: SizedBox(
                    height: 40,
                    child: ElevatedButton.icon(
                      style: secondaryBtnStyle,
                      onPressed: () => onSubirPdfManual(context, os),
                      icon: const Icon(Icons.upload_file_rounded, size: 16),
                      label: const Text(
                        'Subir PDF manual',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ),
                ),
                if (perteneceALote || esAdmin) ...[
                  const SizedBox(width: 8),
                  Expanded(
                    child: SizedBox(
                      height: 40,
                      child: ElevatedButton.icon(
                        style: secondaryBtnStyle,
                        onPressed: () => context.findAncestorStateOfType<_OsListScreenState>()?._mostrarModalDescartarOrden(context, os),
                        icon: const Icon(Icons.remove_circle_outline_rounded, size: 15),
                        label: const Text(
                          'No se usó',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                        ),
                      ),
                    ),
                  ),
                ],
                if (!noIniciada) ...[
                  const SizedBox(width: 8),
                  Expanded(
                    child: SizedBox(
                      height: 40,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: c.isDark ? c.surfaceElevated : c.surface,
                          foregroundColor: c.brandAccent,
                          elevation: 0,
                          padding: const EdgeInsets.symmetric(horizontal: 4),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(6),
                            side: BorderSide(color: c.brandAccent),
                          ),
                        ),
                        onPressed: () => onEliminarDatos(context, os),
                        icon: const Icon(Icons.delete_forever_rounded, size: 16),
                        label: const Text(
                          'Eliminar datos',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                        ),
                      ),
                    ),
                  ),
                ],
              ],
            ),
          ],
          buildEmailAuditBanner(
            formatearInfoEnvioCorreo(os),
            margin: const EdgeInsets.only(top: 8.0),
          ),
        ],
      ),
    );
  }
}

// ── Mobile Lote Card ───────────────────────────────────────────────────────
class _MobileLoteCard extends StatefulWidget {
  final _OsGroup group;
  final _OsListScreenState state;
  final void Function(Map<String, dynamic> os) onCaptura;

  const _MobileLoteCard({
    required this.group,
    required this.state,
    required this.onCaptura,
  });

  @override
  State<_MobileLoteCard> createState() => _MobileLoteCardState();
}

class _MobileLoteCardState extends State<_MobileLoteCard> {
  bool _expanded = false;

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final count = widget.group.items.length;
    final cancelledCount = widget.group.items.where(_OsListScreenState.esCancelada).length;
    final activeCount = (count - cancelledCount).clamp(0, count);
    final doneCount = widget.group.items
        .where((o) => !_OsListScreenState.esCancelada(o) && _OsListScreenState.tienePdfReal(o))
        .length;
    final first = widget.group.items.first;
    final resLote = LoteFormatHelper.formatearResumenLote(
      widget.group.items.map((m) => (m['folio_os'] ?? m['folio'] ?? '').toString()).toList(),
      modalidad: (first['modalidad'] ?? '').toString(),
    );

    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: c.surface,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: c.border, width: 1),
      ),
      child: Column(
        children: [
          InkWell(
            onTap: () => setState(() => _expanded = !_expanded),
            borderRadius: BorderRadius.circular(10),
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Row(
                children: [
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                    decoration: BoxDecoration(
                      color: c.surfaceMuted,
                      borderRadius: BorderRadius.circular(4),
                      border: Border.all(color: c.borderStrong),
                    ),
                    child: Text(
                      resLote.esLoteMixto
                          ? (cancelledCount > 0 ? 'LOTE MIXTO · $activeCount/$count' : 'LOTE MIXTO · $count')
                          : (cancelledCount > 0 ? 'LOTE · $activeCount/$count activas' : 'LOTE · $count OS'),
                      style: TextStyle(color: c.textPrimary, fontSize: 10, fontWeight: FontWeight.w700),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(
                          first['cliente'] as String? ?? 'Cliente del Lote',
                          style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: c.textPrimary),
                          overflow: TextOverflow.ellipsis,
                        ),
                        const SizedBox(height: 2),
                        Text(
                          resLote.esLoteMixto
                              ? '${resLote.foliosResumen} · ${resLote.desgloseTipos}'
                              : 'Técnico: ${first['tecnico_nombre'] ?? first['tecnico'] ?? 'Sin asignar'}',
                          style: TextStyle(fontSize: 10, fontWeight: FontWeight.w600, color: c.textSecondary),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ],
                    ),
                  ),
                  Builder(
                    builder: (context) {
                      final item = widget.group;
                      final String estLote = estadoCorreoLote(widget.group.items);
                      final bool loteEnviado = estLote == 'enviado';
                      final bool loteEnCola = estLote == 'cola';
                      final bool enviando = widget.state._estaEnviandoEmail;
                      return ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: enviando ? c.surfaceMuted : (c.isDark ? c.surfaceElevated : c.surface),
                          foregroundColor: enviando ? c.textTertiary : c.textPrimary,
                          elevation: 0,
                          side: BorderSide(color: c.borderStrong),
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                        ),
                        icon: Icon(enviando ? Icons.hourglass_top_rounded : (loteEnviado ? Icons.mark_email_read : (loteEnCola ? Icons.schedule_send : Icons.mail_outline)), size: 14),
                        label: Text(
                          enviando ? "Enviando..." : (loteEnviado ? "Reenviar Lote" : (loteEnCola ? "En cola" : "Finalizar y Enviar Lote")),
                          style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                        ),
                        onPressed: enviando ? null : () => widget.state._procesarEnvioCorreo(item: item, esLote: true),
                      );
                    },
                  ),
                  if ((AuthService.usuarioActual?.isAdmin == true || context.read<AuthService>().isAdmin) && doneCount < (count - cancelledCount)) ...[
                    const SizedBox(width: 4),
                    IconButton(
                      tooltip: 'Asignar lote para recabar firma',
                      visualDensity: VisualDensity.compact,
                      onPressed: () => widget.state._mostrarDialogoAsignarRecabarFirma(
                        context,
                        idLote: widget.group.loteKey,
                        loteItems: widget.group.items,
                      ),
                      icon: Icon(Icons.assignment_ind_outlined, size: 18, color: c.textPrimary),
                    ),
                  ],
                  const SizedBox(width: 4),
                  Icon(
                    _expanded ? Icons.keyboard_arrow_up : Icons.keyboard_arrow_down,
                    color: c.brandAccent,
                  ),
                ],
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 0, 12, 10),
            child: PesaBatchProgressBar(
              completed: doneCount,
              total: count,
              cancelled: cancelledCount,
            ),
          ),
          Builder(
            builder: (context) {
              final infoLote = formatearInfoEnvioCorreoLote(widget.group.items);
              if (infoLote.isEmpty) return const SizedBox.shrink();
              return buildEmailAuditBanner(
                infoLote,
                margin: const EdgeInsets.only(left: 12.0, right: 12.0, bottom: 8.0),
              );
            },
          ),
          if (_expanded)
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
              child: Column(
                children: widget.group.items.map((os) {
                  return _MobileOsCard(
                    os: os,
                    onCaptura: () => widget.onCaptura(os),
                    onAbrirPdf: widget.state._abrirPdf,
                    onDescargarPdf: widget.state._descargarPdfConNomenclatura,
                    onRehacer: widget.state._mostrarDialogoRehacerToma,
                    onEliminarDatos: widget.state._mostrarDialogoEliminarDatosDesdeCero,
                    onSubirPdfManual: widget.state._subirPdfManual,
                    onEmail: widget.state._manejarAccionEmail,
                  );
                }).toList(),
              ),
            ),
        ],
      ),
    );
  }
}

// ═══════════════════════════════════════════════════════════════════════════
// VISTA MASTER–DETAIL PARA SAMSUNG GALAXY Z FOLD8 ULTRA / TABLETS (>= 600dp)
// Panel izquierdo (42%): búsqueda, filtros y lista de órdenes/lotes
// Panel derecho (58%): detalle instantáneo con acciones o resumen KPI 2x2
// Conciencia de bisagra nativa vía FoldableTwoPane
// ═══════════════════════════════════════════════════════════════════════════
class _FoldableMasterDetailDashboard extends StatelessWidget {
  final _OsListScreenState state;
  final SyncService sync;
  final bool hideTecnico;
  final bool puedeVerRepositorio;
  final bool vistaRepositorio;
  final ValueChanged<bool>? onToggleRepositorio;

  const _FoldableMasterDetailDashboard({
    required this.state,
    required this.sync,
    required this.hideTecnico,
    this.puedeVerRepositorio = false,
    this.vistaRepositorio = false,
    this.onToggleRepositorio,
  });

  @override
  Widget build(BuildContext context) {
    final groups = state._groupByLote(state._filtered);
    _OsGroup? selectedGroup;
    if (state._selectedGroupKey != null) {
      for (final g in groups) {
        if (g.loteKey == state._selectedGroupKey) {
          selectedGroup = g;
          break;
        }
      }
    }

    return Column(
      children: [
        _Header(
          sync: sync,
          onSync: () => state._sincronizarOrdenesServidor(forceFull: true),
          onLongPressSync: () => state._mostrarMenuSincronizacion(context),
          onRefresh: state._loadLocal,
          puedeVerRepositorio: puedeVerRepositorio,
          vistaRepositorio: vistaRepositorio,
          onToggleRepositorio: onToggleRepositorio,
        ),
        state._buildAdminEntrenamientoBar(context),
        const _PendientesSubidaBanner(),
        const _SolicitudFirmaWindowsBanner(),
        const _MiCalidadAlertCard(),
        if (state._searchingRemote)
          LinearProgressIndicator(
            minHeight: 2,
            color: _kCarmineRed,
            backgroundColor: PesaColors.of(context).border,
          ),
        Expanded(
          child: FoldableTwoPane(
            startFraction: 0.42,
            minStartWidth: 280,
            maxStartWidth: 440,
            startPane: _buildMasterPane(context, groups, selectedGroup),
            endPane: _buildDetailPane(context, selectedGroup),
          ),
        ),
      ],
    );
  }

  Widget _buildMasterPane(
    BuildContext context,
    List<_OsGroup> groups,
    _OsGroup? selectedGroup,
  ) {
    final c = PesaColors.of(context);
    return Container(
      color: c.canvas,
      child: Column(
        children: [
          // ── Barra de búsqueda y filtros rápidos ─────────────────────────
          Container(
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            child: Column(
              children: [
                ConstrainedBox(
                  constraints: const BoxConstraints(minHeight: 42),
                  child: TextField(
                    controller: state._searchCtrl,
                    style: TextStyle(fontSize: 13, color: c.textPrimary),
                    decoration: InputDecoration(
                      hintText: 'Buscar folio, cliente, serie, CCA/DVE…',
                      hintStyle: TextStyle(color: c.textTertiary, fontSize: 12.5),
                      prefixIcon: Icon(Icons.search_rounded, size: 19, color: c.textSecondary),
                      suffixIcon: state._query.isNotEmpty
                          ? IconButton(
                              icon: Icon(Icons.close_rounded, size: 17, color: c.textSecondary),
                              onPressed: () {
                                state._searchDebounceTimer?.cancel();
                                state._searchCtrl.clear();
                                state.setState(() => state._query = '');
                                state._applyFilters();
                              },
                            )
                          : null,
                      isDense: true,
                      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                      filled: true,
                      fillColor: c.surfaceMuted,
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.border),
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.border),
                      ),
                      focusedBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(8),
                        borderSide: BorderSide(color: c.brandAccent, width: 1.5),
                      ),
                    ),
                    onChanged: state._onSearchQueryChanged,
                  ),
                ),
                const SizedBox(height: 8),
                SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  padding: const EdgeInsets.only(right: 20),
                  physics: const BouncingScrollPhysics(),
                  child: Row(
                    children: [
                      for (final st in const ['Todas', 'Pendientes', 'En Proceso', 'Pendiente Firma', 'Cerradas']) ...[
                        ChoiceChip(
                          label: Text(st),
                          selected: state._quickStatus == st,
                          showCheckmark: false,
                          selectedColor: _kCarmineRed,
                          backgroundColor: c.surface,
                          side: BorderSide(
                            color: state._quickStatus == st ? _kCarmineRed : c.border,
                          ),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
                          materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                          visualDensity: VisualDensity.compact,
                          labelStyle: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: state._quickStatus == st ? Colors.white : c.textPrimary,
                          ),
                          onSelected: (_) {
                            state.setState(() => state._quickStatus = st);
                            state._applyFilters();
                          },
                        ),
                        const SizedBox(width: 6),
                      ],
                      _compactFilterPill(
                        context: context,
                        label: state._periodo == 'Todo' ? 'Periodo' : state._periodo,
                        items: const ['Todo', 'Hoy', 'Semana', 'Mes'],
                        onSelected: (v) {
                          state.setState(() => state._periodo = v);
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(width: 6),
                      _compactFilterPill(
                        context: context,
                        label: state._modalidad == 'Todas las Modalidades' ? 'Modalidad' : state._modalidad,
                        items: const ['Todas las Modalidades', 'Solo Físicos', 'Solo Digitales'],
                        onSelected: (v) {
                          state.setState(() => state._modalidad = v);
                          state._applyFilters();
                        },
                      ),
                      const SizedBox(width: 6),
                      _compactFilterPill(
                        context: context,
                        label: state._filtroEmpresa == 'Todas las Empresas' ? 'Cliente' : state._filtroEmpresa,
                        items: state._listaEmpresas,
                        onSelected: (v) {
                          state.setState(() => state._filtroEmpresa = v);
                          state._applyFilters();
                        },
                      ),
                      if (!hideTecnico && state._tecnicos.isNotEmpty) ...[
                        const SizedBox(width: 6),
                        _compactFilterPill(
                          context: context,
                          label: state._tecnico ?? 'Técnico',
                          items: ['Todos los Técnicos', ...state._tecnicos],
                          onSelected: (v) {
                            state.setState(() => state._tecnico = v == 'Todos los Técnicos' ? null : v);
                            state._applyFilters();
                          },
                        ),
                      ],
                    ],
                  ),
                ),
              ],
            ),
          ),

          // ── Contador discreto + acceso rápido a Resumen KPI ─────────────
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
            decoration: BoxDecoration(
              color: c.canvas,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            child: Row(
              children: [
                Text(
                  '${groups.length} ${groups.length == 1 ? "registro" : "registros"} (${state._filtered.length} OS)',
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                    color: c.textSecondary,
                    fontFeatures: const [FontFeature.tabularFigures()],
                  ),
                ),
                const Spacer(),
                if (selectedGroup != null)
                  InkWell(
                    borderRadius: BorderRadius.circular(6),
                    onTap: () => state.setState(() => state._selectedGroupKey = null),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                      child: Text(
                        'Ver resumen KPI',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                          color: c.brandAccent,
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),

          // ── Lista Master de Órdenes y Lotes ──────────────────────────────
          Expanded(
            child: state._loading
                ? const Center(child: CircularProgressIndicator(color: _kCarmineRed))
                : groups.isEmpty
                    ? _EmptyState(onSync: () => context.read<SyncService>().performSync())
                    : ListView.separated(
                        padding: const EdgeInsets.all(10),
                        itemCount: groups.length,
                        separatorBuilder: (_, __) => const SizedBox(height: 8),
                        itemBuilder: (ctx, i) {
                          final group = groups[i];
                          final isSel = selectedGroup?.loteKey == group.loteKey;
                          return RepaintBoundary(
                            key: ValueKey('md_${group.loteKey}'),
                            child: _buildMasterTile(ctx, group, isSelected: isSel),
                          );
                        },
                      ),
          ),
        ],
      ),
    );
  }

  Widget _compactFilterPill({
    required BuildContext context,
    required String label,
    required List<String> items,
    required ValueChanged<String> onSelected,
  }) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9),
      height: 30,
      decoration: BoxDecoration(
        color: c.surface,
        border: Border.all(color: c.border),
        borderRadius: BorderRadius.circular(7),
      ),
      child: DropdownButtonHideUnderline(
        child: DropdownButton<String>(
          dropdownColor: c.surface,
          hint: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 120),
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 11.5, color: c.textPrimary, fontWeight: FontWeight.w500),
            ),
          ),
          isDense: true,
          icon: Icon(Icons.keyboard_arrow_down_rounded, size: 16, color: c.textSecondary),
          items: items.map((item) {
            return DropdownMenuItem<String>(
              value: item,
              child: Text(item, style: TextStyle(fontSize: 12, color: c.textPrimary)),
            );
          }).toList(),
          onChanged: (v) {
            if (v != null) onSelected(v);
          },
        ),
      ),
    );
  }

  Widget _buildMasterTile(BuildContext context, _OsGroup group, {required bool isSelected}) {
    final c = PesaColors.of(context);
    final first = group.items.first;
    final cliente = (first['cliente'] ?? 'Sin cliente').toString().trim();
    final sucursal = (first['sucursal'] ?? '').toString().trim();
    final fechaStr = (first['fecha'] as String? ?? '').split('T').first.split(' ').first;
    final tec = (first['tecnico_nombre'] ?? first['tecnico'] ?? '').toString().trim();

    if (group.isLote) {
      final count = group.items.length;
      final cancelledCount = group.items.where(_OsListScreenState.esCancelada).length;
      final activeCount = (count - cancelledCount).clamp(0, count);
      final done = group.items
          .where((o) => !_OsListScreenState.esCancelada(o) && _OsListScreenState.tienePdfReal(o))
          .length;
      final resLoteM = LoteFormatHelper.formatearResumenLote(
        group.items.map((m) => (m['folio_os'] ?? m['folio'] ?? '').toString()).toList(),
        modalidad: (first['modalidad'] ?? '').toString(),
      );
      final rangoRawM = (first['rango_lote'] ?? '').toString().trim();
      final rango = resLoteM.esLoteMixto
          ? resLoteM.foliosResumen
          : (rangoRawM.isNotEmpty ? rangoRawM : resLoteM.foliosResumen);
      final estLote = estadoCorreoLote(group.items);

      return InkWell(
        borderRadius: BorderRadius.circular(10),
        onTap: () => state.setState(() => state._selectedGroupKey = group.loteKey),
        child: Container(
          padding: const EdgeInsets.all(11),
          decoration: BoxDecoration(
            color: isSelected ? c.surfaceMuted : c.surface,
            borderRadius: BorderRadius.circular(10),
            border: Border(
              left: BorderSide(color: isSelected ? c.brandAccent : c.textPrimary, width: 3.5),
              top: BorderSide(color: c.border),
              right: BorderSide(color: c.border),
              bottom: BorderSide(color: c.border),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                    decoration: BoxDecoration(
                      color: c.surfaceMuted,
                      borderRadius: BorderRadius.circular(4),
                      border: Border.all(color: c.borderStrong),
                    ),
                    child: Text(
                      resLoteM.esLoteMixto
                          ? (cancelledCount > 0 ? 'MIXTO · $activeCount/$count' : 'LOTE MIXTO · $count')
                          : (cancelledCount > 0 ? 'LOTE · $activeCount/$count activas' : 'LOTE · $count OS'),
                      style: TextStyle(fontSize: 10, fontWeight: FontWeight.w800, color: c.textPrimary),
                    ),
                  ),
                  if (rango.isNotEmpty) ...[
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        rango,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ),
                  ] else
                    const Spacer(),
                  Text(fechaStr, style: TextStyle(fontSize: 10.5, color: c.textSecondary)),
                ],
              ),
              const SizedBox(height: 5),
              Text(
                cliente,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: c.textPrimary),
              ),
              if (sucursal.isNotEmpty)
                Text(
                  sucursal,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 11, color: c.textSecondary),
                ),
              if (tec.isNotEmpty) ...[
                const SizedBox(height: 2),
                Text(
                  'Técnico: $tec',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 10.5, color: c.textSecondary),
                ),
              ],
              const SizedBox(height: 7),
              PesaBatchProgressBar(completed: done, total: count, cancelled: cancelledCount),
              if (estLote == 'enviado') ...[
                const SizedBox(height: 5),
                PesaStatusBadge(
                  label: 'Correo de lote enviado',
                  dotColor: c.dotGreen,
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                ),
              ],
            ],
          ),
        ),
      );
    }

    // Orden individual
    final os = first;
    final folioStr = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    final isCancelada = _OsListScreenState.esCancelada(os);
    final isCerrado = !isCancelada && _OsListScreenState.tienePdfReal(os);
    final isPendFirma = _OsListScreenState.esPendienteFirma(os);
    final esModoRecabar = SyncService.esModoRecabarFirmaParaUsuario(os);
    final tecOrigNom = (os['tecnico'] ?? os['tecnico_nombre'] ?? '').toString().trim();
    final recabaNom = (os['tecnico_recaba_firma_nombre'] ?? '').toString().trim();
    final noIniciada = !isCancelada && _OsListScreenState.sinIniciar(os);
    final ccaVal = extraerNumeroCca(os);
    final dveVal = extraerNumeroDve(os);
    final specsStr = construirEspecificacionesInstrumento(os);

    return InkWell(
      borderRadius: BorderRadius.circular(10),
      onTap: () => state.setState(() => state._selectedGroupKey = group.loteKey),
      child: Container(
        padding: const EdgeInsets.all(11),
        decoration: BoxDecoration(
          color: isSelected ? c.surfaceMuted : (isCancelada ? c.surfaceMuted : c.surface),
          borderRadius: BorderRadius.circular(10),
          border: Border(
            left: BorderSide(
              color: isSelected ? c.brandAccent : c.border,
              width: isSelected ? 3.5 : 1,
            ),
            top: BorderSide(color: c.border),
            right: BorderSide(color: c.border),
            bottom: BorderSide(color: c.border),
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    folioStr.isNotEmpty ? folioStr : '—',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      fontSize: 13.5,
                      fontWeight: FontWeight.w800,
                      color: isCancelada ? c.textTertiary : c.textPrimary,
                      decoration: isCancelada ? TextDecoration.lineThrough : null,
                    ),
                  ),
                ),
                const SizedBox(width: 6),
                PesaStatusBadge(
                  label: isCancelada
                      ? 'Cancelada'
                      : (isCerrado
                          ? 'Cerrado'
                          : (isPendFirma ? 'Pendiente Firma' : (noIniciada ? 'Sin Formato' : 'En Proceso'))),
                  dotColor: isCancelada
                      ? c.dotNeutral
                      : (isCerrado
                          ? c.dotGreen
                          : (isPendFirma ? c.dotAmber : (noIniciada ? c.dotRed : c.dotAmber))),
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                ),
              ],
            ),
            if (esModoRecabar || recabaNom.isNotEmpty) ...[
              const SizedBox(height: 5),
              PesaStatusBadge(
                label: esModoRecabar
                    ? 'Recabar firma · Realizó: ${tecOrigNom.isNotEmpty ? tecOrigNom : 'Técnico'}'
                    : 'Recaba firma: $recabaNom',
                dotColor: c.dotAmber,
                padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
              ),
            ],
            if (ccaVal.isNotEmpty || dveVal.isNotEmpty) ...[
              const SizedBox(height: 4),
              Wrap(
                spacing: 5,
                runSpacing: 4,
                children: [
                  if (ccaVal.isNotEmpty)
                    _RegPillChip(prefix: 'CCA', value: ccaVal),
                  if (dveVal.isNotEmpty)
                    _RegPillChip(prefix: 'DVE', value: dveVal),
                ],
              ),
            ],
            if (specsStr.isNotEmpty) ...[
              const SizedBox(height: 4),
              Text(
                specsStr,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 11.5, color: c.textSecondary, height: 1.3),
              ),
            ],
            const SizedBox(height: 5),
            Row(
              children: [
                Expanded(
                  child: Text(
                    cliente,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                  ),
                ),
                const SizedBox(width: 6),
                Text(fechaStr, style: TextStyle(fontSize: 10.5, color: c.textSecondary)),
              ],
            ),
            if (sucursal.isNotEmpty)
              Text(
                sucursal,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 11, color: c.textSecondary),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildDetailPane(BuildContext context, _OsGroup? selectedGroup) {
    if (selectedGroup == null) {
      return _buildOverviewPane(context);
    }
    if (selectedGroup.isLote) {
      return _buildLoteDetailPane(context, selectedGroup);
    }
    return _buildSingleOsDetailPane(context, selectedGroup.items.first);
  }

  Widget _buildOverviewPane(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      color: c.canvas,
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Resumen Operativo del Período',
              style: TextStyle(
                fontSize: 18,
                fontWeight: FontWeight.w800,
                color: c.textPrimary,
                letterSpacing: -0.2,
              ),
            ),
            const SizedBox(height: 4),
            Text(
              'Toca cualquier tarjeta para filtrar o selecciona una orden en el panel izquierdo para abrir su detalle inmediato.',
              style: TextStyle(fontSize: 12.5, color: c.textSecondary),
            ),
            const SizedBox(height: 16),
            // Rejilla KPI 2x2 corporativa
            FoldableFormGrid(
              unfoldedColumns: 2,
              spacing: 12,
              runSpacing: 12,
              children: [
                _overviewKpiCard(
                  context: context,
                  label: 'TOTAL PERÍODO',
                  value: state._kpiTotal,
                  subtitle: 'Registros visibles con filtros actuales',
                  active: state._quickStatus == 'Todas',
                  onTap: () {
                    state.setState(() => state._quickStatus = 'Todas');
                    state._applyFilters();
                  },
                ),
                _overviewKpiCard(
                  context: context,
                  label: 'EN PROCESO',
                  value: state._kpiProceso,
                  subtitle: 'Órdenes pendientes de captura o cierre',
                  dotColor: c.dotAmber,
                  active: state._quickStatus == 'En Proceso',
                  onTap: () {
                    state.setState(() => state._quickStatus =
                        state._quickStatus == 'En Proceso' ? 'Todas' : 'En Proceso');
                    state._applyFilters();
                  },
                ),
                _overviewKpiCard(
                  context: context,
                  label: 'CERRADAS',
                  value: state._kpiCerrado,
                  subtitle: 'Con PDF oficial firmado y disponible',
                  dotColor: c.dotGreen,
                  active: state._quickStatus == 'Cerradas',
                  onTap: () {
                    state.setState(() => state._quickStatus =
                        state._quickStatus == 'Cerradas' ? 'Todas' : 'Cerradas');
                    state._applyFilters();
                  },
                ),
                _overviewKpiCard(
                  context: context,
                  label: 'FORMATOS FÍSICOS',
                  value: state._kpiFisico,
                  subtitle: 'Pendientes o con escaneo adjunto',
                  dotColor: c.dotNeutral,
                  active: state._modalidad == 'Solo Físicos',
                  onTap: () {
                    state.setState(() => state._modalidad =
                        state._modalidad == 'Solo Físicos'
                            ? 'Todas las Modalidades'
                            : 'Solo Físicos');
                    state._applyFilters();
                  },
                ),
              ],
            ),
            const SizedBox(height: 18),
            PesaCard(
              padding: const EdgeInsets.all(18),
              child: Row(
                children: [
                  Container(
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(
                      color: c.surfaceMuted,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: c.border),
                    ),
                    child: Icon(Icons.touch_app_outlined, color: c.textPrimary, size: 22),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Vista Master–Detail activa',
                          style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.textPrimary),
                        ),
                        const SizedBox(height: 3),
                        Text(
                          'Selecciona una orden individual o un lote en el panel izquierdo para iniciar captura, abrir el PDF o despachar correos sin perder tu lugar en la lista.',
                          style: TextStyle(fontSize: 12, color: c.textSecondary, height: 1.4),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _overviewKpiCard({
    required BuildContext context,
    required String label,
    required int value,
    required String subtitle,
    Color? dotColor,
    bool active = false,
    required VoidCallback onTap,
  }) {
    final c = PesaColors.of(context);
    return PesaCard(
      onTap: onTap,
      borderColor: active ? c.brandAccent : c.border,
      borderWidth: active ? 1.5 : 1,
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              if (dotColor != null) ...[
                PesaSemanticDot(color: dotColor, size: 6),
                const SizedBox(width: 6),
              ],
              Expanded(
                child: Text(
                  label,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 10.5,
                    fontWeight: FontWeight.w700,
                    color: c.textSecondary,
                    letterSpacing: 0.5,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            value.toString(),
            style: TextStyle(
              fontSize: 30,
              fontWeight: FontWeight.w800,
              color: c.textPrimary,
              height: 1.0,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
          const SizedBox(height: 6),
          Text(
            subtitle,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(fontSize: 11.5, color: c.textSecondary),
          ),
        ],
      ),
    );
  }

  Widget _buildSingleOsDetailPane(BuildContext context, Map<String, dynamic> os) {
    final c = PesaColors.of(context);
    final folioStr = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    final isCancelada = _OsListScreenState.esCancelada(os);
    final isCerrado = !isCancelada && _OsListScreenState.tienePdfReal(os);
    final noIniciada = !isCancelada && _OsListScreenState.sinIniciar(os);
    final esAdmin = AuthService.usuarioActual?.isAdmin == true || context.read<AuthService>().isAdmin;
    final loteRef = ((os['id_lote'] ?? os['lote'])?.toString() ?? '').trim();
    final perteneceALote = loteRef.isNotEmpty && loteRef.toLowerCase() != 'null' && loteRef.toLowerCase() != 'none';
    final isFisico = esModalidadFisica(os['modalidad'] as String?);
    final ccaVal = extraerNumeroCca(os);
    final dveVal = extraerNumeroDve(os);
    final specsStr = construirEspecificacionesInstrumento(os);
    final fechaStr = (os['fecha'] as String? ?? '').split('T').first.split(' ').first;
    final infoCorreo = formatearInfoEnvioCorreo(os);
    final estCorreo = estadoCorreoOs(os);
    final enviando = state._estaEnviandoEmail;

    final syncSt = (os['sync_status'] as String? ?? '');
    final isSincronizado = syncSt == 'SINCRONIZADO' ||
        syncSt == 'SINCRONIZADO_RENDER' ||
        os['is_synced'] == 1 ||
        os['is_synced'] == '1' ||
        os['sync_check_status'] == 'SUBIDA_SERVIDOR' ||
        os['sync_check_status'] == 'AUDITADA_ADMIN' ||
        os['sync_check_status'] == 'ABIERTO' ||
        (isCerrado && syncSt != 'PENDIENTE_ACTUALIZAR');

    Widget metaField(String k, String v) => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              k.toUpperCase(),
              style: TextStyle(
                fontSize: 10,
                fontWeight: FontWeight.w700,
                color: c.textSecondary,
                letterSpacing: 0.5,
              ),
            ),
            const SizedBox(height: 3),
            Text(
              v.isNotEmpty ? v : '—',
              style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: c.textPrimary),
            ),
          ],
        );

    return Container(
      color: c.canvas,
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // ── Tarjeta Principal + Acciones Directas ─────────────────────
            PesaCard(
              padding: const EdgeInsets.all(18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              folioStr.isNotEmpty ? folioStr : '—',
                              style: TextStyle(
                                fontSize: 22,
                                fontWeight: FontWeight.w800,
                                color: c.textPrimary,
                                letterSpacing: -0.3,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Wrap(
                              spacing: 6,
                              runSpacing: 6,
                              crossAxisAlignment: WrapCrossAlignment.center,
                              children: [
                                PesaStatusBadge(
                                  label: isCancelada
                                      ? 'Cancelada'
                                      : (isCerrado
                                          ? 'Cerrado'
                                          : (_OsListScreenState.esPendienteFirma(os)
                                              ? 'Pendiente de Firma'
                                              : (noIniciada ? 'Sin Formato' : 'En Proceso'))),
                                  dotColor: isCancelada
                                      ? c.dotNeutral
                                      : (isCerrado
                                          ? c.dotGreen
                                          : (_OsListScreenState.esPendienteFirma(os)
                                              ? c.dotAmber
                                              : (noIniciada ? c.dotRed : c.dotAmber))),
                                ),
                                TipoServicioBadge(os: os),
                                SyncCheckBadge(
                                  status: (os['sync_check_status'] as String?)?.isNotEmpty == true
                                      ? os['sync_check_status'] as String
                                      : (isSincronizado ? 'SUBIDA_SERVIDOR' : 'RECIBIDA_TABLET'),
                                  showLabel: true,
                                ),
                                EmailStatusBadge(
                                  enviado: estCorreo == 'enviado',
                                  enCola: estCorreo == 'cola',
                                  correo: (os['correo_cliente'] ?? '').toString(),
                                  onTap: () => state._manejarAccionEmail(context, os),
                                ),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                  if (ccaVal.isNotEmpty || dveVal.isNotEmpty) ...[
                    const SizedBox(height: 10),
                    Wrap(
                      spacing: 6,
                      runSpacing: 4,
                      children: [
                        if (ccaVal.isNotEmpty)
                          _RegPillChip(prefix: 'CCA', value: ccaVal),
                        if (dveVal.isNotEmpty)
                          _RegPillChip(prefix: 'DVE', value: dveVal),
                      ],
                    ),
                  ],
                  if (SyncService.esModoRecabarFirmaParaUsuario(os)) ...[
                    const SizedBox(height: 12),
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                      decoration: BoxDecoration(
                        color: c.surfaceMuted,
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: c.border),
                      ),
                      child: Row(
                        children: [
                          Container(
                            width: 8,
                            height: 8,
                            decoration: BoxDecoration(color: c.dotAmber, shape: BoxShape.circle),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Text(
                              'Modo Recabar Firma — Servicio realizado por ${(os['tecnico'] ?? os['tecnico_nombre'] ?? 'Técnico responsable')}. Su nombre y firma se mantendrán como Técnico Responsable.',
                              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ] else if ((os['tecnico_recaba_firma_nombre'] ?? '').toString().trim().isNotEmpty) ...[
                    const SizedBox(height: 10),
                    PesaStatusBadge(
                      label: 'Recaba firma: ${(os['tecnico_recaba_firma_nombre'] ?? '').toString().trim()}',
                      dotColor: c.dotAmber,
                    ),
                  ],
                  const SizedBox(height: 16),
                  // Botonera ergonómica 48dp
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      if (isCancelada) ...[
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                          decoration: BoxDecoration(
                            color: c.surfaceMuted,
                            borderRadius: BorderRadius.circular(8),
                            border: Border.all(color: c.border),
                          ),
                          child: Text(
                            'No utilizada · Motivo: ${((os['motivo_no_utilizada'] ?? os['motivo_cancelacion']) ?? '').toString().trim().isNotEmpty ? ((os['motivo_no_utilizada'] ?? os['motivo_cancelacion'])).toString().trim() : 'Descartada del lote'}',
                            style: TextStyle(fontSize: 12.5, color: c.textSecondary, fontWeight: FontWeight.w600),
                          ),
                        ),
                        if (esAdmin)
                          OutlinedButton.icon(
                            onPressed: () => state._reactivarOrdenCancelada(context, os),
                            icon: const Icon(Icons.restore_rounded, size: 17),
                            label: const Text('Reactivar orden'),
                          ),
                      ] else if (!isCerrado) ...[
                        if (isFisico)
                          ElevatedButton.icon(
                            style: ElevatedButton.styleFrom(
                              backgroundColor: _kCarmineRed,
                              foregroundColor: Colors.white,
                            ),
                            onPressed: () => context.push('/escaneo', extra: {'folio_os': folioStr}),
                            icon: const Icon(Icons.camera_alt_rounded, size: 18),
                            label: const Text('Adjuntar PDF / Escaneo'),
                          )
                        else
                          ElevatedButton.icon(
                            style: ElevatedButton.styleFrom(
                              backgroundColor: _kCarmineRed,
                              foregroundColor: Colors.white,
                            ),
                            onPressed: () async {
                              await navegarCapturaSegunTipo(context, Map<String, dynamic>.from(os));
                              await state._loadLocal();
                            },
                            icon: Icon(
                              SyncService.esModoRecabarFirmaParaUsuario(os)
                                  ? Icons.draw_outlined
                                  : (noIniciada ? Icons.edit : Icons.edit_document),
                              size: 18,
                            ),
                            label: Text(
                              SyncService.esModoRecabarFirmaParaUsuario(os)
                                  ? 'Abrir Vista Previa y Recabar Firma del Cliente'
                                  : (noIniciada ? 'Iniciar Captura' : 'Continuar Toma de Datos'),
                            ),
                          ),
                        if (esAdmin)
                          OutlinedButton.icon(
                            onPressed: () => state._mostrarDialogoAsignarRecabarFirma(context, os: os),
                            icon: const Icon(Icons.assignment_ind_outlined, size: 17),
                            label: const Text('Asignar para recabar firma'),
                          ),
                        OutlinedButton.icon(
                          onPressed: () => state._subirPdfManual(context, os),
                          icon: const Icon(Icons.upload_file_rounded, size: 17),
                          label: const Text('Subir PDF manual'),
                        ),
                        if (perteneceALote || esAdmin)
                          OutlinedButton.icon(
                            onPressed: () => state._mostrarModalDescartarOrden(context, os),
                            icon: const Icon(Icons.remove_circle_outline_rounded, size: 17),
                            label: const Text('No se usó'),
                          ),
                        if (!noIniciada && !(AuthService.usuarioActual?.isRecepcion == true))
                          OutlinedButton.icon(
                            style: OutlinedButton.styleFrom(
                              foregroundColor: c.brandAccent,
                              side: BorderSide(color: c.brandAccent),
                            ),
                            onPressed: () => state._mostrarDialogoEliminarDatosDesdeCero(context, os),
                            icon: const Icon(Icons.delete_forever_rounded, size: 17),
                            label: const Text('Eliminar datos'),
                          ),
                      ] else ...[
                        ElevatedButton.icon(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: _kCarmineRed,
                            foregroundColor: Colors.white,
                          ),
                          onPressed: () => state._abrirPdf(context, os),
                          icon: const Icon(Icons.picture_as_pdf_outlined, size: 18),
                          label: const Text('Ver PDF'),
                        ),
                        OutlinedButton.icon(
                          onPressed: () => state._descargarPdfConNomenclatura(context, os),
                          icon: const Icon(Icons.download_outlined, size: 17),
                          label: const Text('Descargar'),
                        ),
                        OutlinedButton.icon(
                          onPressed: enviando ? null : () => state._manejarAccionEmail(context, os),
                          icon: Icon(
                            enviando
                                ? Icons.hourglass_top_rounded
                                : (estCorreo == 'enviado'
                                    ? Icons.mark_email_read_outlined
                                    : Icons.mail_outline),
                            size: 17,
                          ),
                          label: Text(
                            enviando
                                ? 'Enviando…'
                                : (estCorreo == 'enviado' ? 'Reenviar Correo' : 'Enviar Correo'),
                          ),
                        ),
                        if (!(AuthService.usuarioActual?.isRecepcion == true))
                          OutlinedButton.icon(
                            onPressed: () => state._mostrarDialogoRehacerToma(context, os),
                            icon: const Icon(Icons.refresh_rounded, size: 17),
                            label: const Text('Rehacer'),
                          ),
                        if (esAdmin)
                          OutlinedButton.icon(
                            onPressed: () => state._mostrarDialogoReasignarOrden(context, os),
                            icon: const Icon(Icons.swap_horiz_rounded, size: 17),
                            label: const Text('Reasignar'),
                          ),
                        OutlinedButton.icon(
                          onPressed: () => state._subirPdfManual(context, os),
                          icon: const Icon(Icons.upload_file_rounded, size: 17),
                          label: const Text('Subir PDF'),
                        ),
                        if (!(AuthService.usuarioActual?.isRecepcion == true))
                          OutlinedButton.icon(
                            style: OutlinedButton.styleFrom(
                              foregroundColor: c.brandAccent,
                              side: BorderSide(color: c.brandAccent),
                            ),
                            onPressed: () => state._mostrarDialogoEliminarDatosDesdeCero(context, os),
                            icon: const Icon(Icons.delete_forever_rounded, size: 17),
                            label: const Text('Eliminar'),
                          ),
                      ],
                    ],
                  ),
                  if (infoCorreo.isNotEmpty)
                    buildEmailAuditBanner(infoCorreo, margin: const EdgeInsets.only(top: 14)),
                ],
              ),
            ),

            const SizedBox(height: 14),

            // ── Tarjeta de Datos Operativos (2 columnas) ──────────────────
            PesaCard(
              padding: const EdgeInsets.all(18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'INFORMACIÓN DEL SERVICIO',
                    style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                      color: c.textSecondary,
                      letterSpacing: 0.6,
                    ),
                  ),
                  const SizedBox(height: 12),
                  FoldableFormGrid(
                    unfoldedColumns: 2,
                    spacing: 14,
                    runSpacing: 12,
                    children: [
                      metaField('Cliente', (os['cliente'] ?? '').toString().trim()),
                      metaField('Sucursal / Planta', (os['sucursal'] ?? os['direccion'] ?? '').toString().trim()),
                      metaField('Técnico', (os['tecnico_nombre'] ?? os['tecnico'] ?? 'Sin asignar').toString().trim()),
                      metaField(
                        'Asignado / Creación',
                        formatearFechaHoraCortaEs((os['creado_formato_at'] ?? os['fecha'] ?? fechaStr).toString()),
                      ),
                      metaField(
                        'Fecha de Servicio',
                        normalizarFechaIso(os['fecha_servicio']).isNotEmpty
                            ? normalizarFechaIso(os['fecha_servicio'])
                            : formatearFechaCortaEs((os['fecha'] ?? fechaStr).toString()),
                      ),
                      metaField(
                        'Conclusión / Firma',
                        resolverFechaConclusionRaw(os).isNotEmpty
                            ? formatearFechaHoraCortaEs(resolverFechaConclusionRaw(os))
                            : 'Pendiente de firma',
                      ),
                      metaField('Tipo de servicio', (os['tipo_servicio'] ?? 'Servicio').toString().trim()),
                      metaField('Modalidad', isFisico ? 'Físico' : 'Digital'),
                    ],
                  ),
                ],
              ),
            ),

            if (specsStr.isNotEmpty) ...[
              const SizedBox(height: 14),
              PesaCard(
                padding: const EdgeInsets.all(18),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'INSTRUMENTO / EQUIPO',
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w700,
                        color: c.textSecondary,
                        letterSpacing: 0.6,
                      ),
                    ),
                    const SizedBox(height: 8),
                    Text(
                      specsStr,
                      style: TextStyle(fontSize: 13.5, color: c.textPrimary, height: 1.45),
                    ),
                  ],
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildLoteDetailPane(BuildContext context, _OsGroup group) {
    final c = PesaColors.of(context);
    final first = group.items.first;
    final count = group.items.length;
    final cancelledCount = group.items.where(_OsListScreenState.esCancelada).length;
    final activeCount = (count - cancelledCount).clamp(0, count);
    final done = group.items
        .where((o) => !_OsListScreenState.esCancelada(o) && _OsListScreenState.tienePdfReal(o))
        .length;
    final cliente = (first['cliente'] ?? 'Cliente del Lote').toString().trim();
    final sucursal = (first['sucursal'] ?? '').toString().trim();
    final tec = (first['tecnico_nombre'] ?? first['tecnico'] ?? 'Sin asignar').toString().trim();
    final resLoteD = LoteFormatHelper.formatearResumenLote(
      group.items.map((m) => (m['folio_os'] ?? m['folio'] ?? '').toString()).toList(),
      modalidad: (first['modalidad'] ?? '').toString(),
    );
    final rangoRawD = (first['rango_lote'] ?? '').toString().trim();
    final rango = resLoteD.esLoteMixto
        ? resLoteD.foliosResumen
        : (rangoRawD.isNotEmpty ? rangoRawD : resLoteD.foliosResumen);
    final estLote = estadoCorreoLote(group.items);
    final infoLote = formatearInfoEnvioCorreoLote(group.items);
    final enviando = state._estaEnviandoEmail;

    return Container(
      color: c.canvas,
      child: ListView(
        padding: const EdgeInsets.all(18),
        children: [
          PesaCard(
            padding: const EdgeInsets.all(18),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Wrap(
                            spacing: 8,
                            runSpacing: 6,
                            crossAxisAlignment: WrapCrossAlignment.center,
                            children: [
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                                decoration: BoxDecoration(
                                  color: c.surfaceMuted,
                                  borderRadius: BorderRadius.circular(5),
                                  border: Border.all(color: c.borderStrong),
                                ),
                                child: Text(
                                  resLoteD.esLoteMixto
                                      ? (cancelledCount > 0 ? 'LOTE MIXTO · $activeCount/$count' : 'LOTE MIXTO · $count docs')
                                      : (cancelledCount > 0 ? 'LOTE · $activeCount/$count activas' : 'LOTE · $count OS'),
                                  style: TextStyle(
                                    fontSize: 11,
                                    fontWeight: FontWeight.w800,
                                    color: c.textPrimary,
                                  ),
                                ),
                              ),
                              if (resLoteD.esLoteMixto && resLoteD.desgloseTipos.isNotEmpty)
                                Container(
                                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                                  decoration: BoxDecoration(
                                    color: c.surfaceElevated,
                                    borderRadius: BorderRadius.circular(5),
                                    border: Border.all(color: c.border),
                                  ),
                                  child: Text(
                                    resLoteD.desgloseTipos,
                                    style: TextStyle(
                                      fontSize: 11,
                                      fontWeight: FontWeight.w600,
                                      color: c.textSecondary,
                                    ),
                                  ),
                                ),
                              if (rango.isNotEmpty)
                                Text(
                                  rango,
                                  style: TextStyle(
                                    fontSize: 16,
                                    fontWeight: FontWeight.w800,
                                    color: c.textPrimary,
                                  ),
                                ),
                            ],
                          ),
                          const SizedBox(height: 6),
                          Text(
                            cliente,
                            style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: c.textPrimary),
                          ),
                          if (sucursal.isNotEmpty)
                            Text(sucursal, style: TextStyle(fontSize: 12.5, color: c.textSecondary)),
                          const SizedBox(height: 3),
                          Text('Técnico: $tec', style: TextStyle(fontSize: 12, color: c.textSecondary)),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                PesaBatchProgressBar(completed: done, total: count, cancelled: cancelledCount),
                const SizedBox(height: 14),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    SizedBox(
                      height: 46,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: done > 0 ? _kCarmineRed : c.surfaceMuted,
                          foregroundColor: done > 0 ? Colors.white : c.textSecondary,
                          elevation: 0,
                        ),
                        icon: Icon(
                          enviando
                              ? Icons.hourglass_top_rounded
                              : (estLote == 'enviado'
                                  ? Icons.mark_email_read_outlined
                                  : (estLote == 'cola' ? Icons.schedule_send : Icons.mail_outline)),
                          size: 18,
                        ),
                        label: Text(
                          enviando
                              ? 'Enviando correo del lote…'
                              : (estLote == 'enviado'
                                  ? 'Reenviar Lote ($done PDFs)'
                                  : (estLote == 'cola'
                                      ? 'Lote en cola (Offline)'
                                      : 'Finalizar y Enviar Lote ($done/$activeCount)')),
                        ),
                        onPressed: enviando ? null : () => state._procesarEnvioCorreo(item: group, esLote: true),
                      ),
                    ),
                    if ((AuthService.usuarioActual?.isAdmin == true || context.read<AuthService>().isAdmin) && done < activeCount)
                      SizedBox(
                        height: 46,
                        child: OutlinedButton.icon(
                          onPressed: () => state._mostrarDialogoAsignarRecabarFirma(
                            context,
                            idLote: group.loteKey,
                            loteItems: group.items,
                          ),
                          icon: const Icon(Icons.assignment_ind_outlined, size: 18),
                          label: const Text('Asignar lote para recabar firma'),
                        ),
                      ),
                  ],
                ),
                if (infoLote.isNotEmpty)
                  buildEmailAuditBanner(infoLote, margin: const EdgeInsets.only(top: 12)),
              ],
            ),
          ),
          const SizedBox(height: 14),
          Padding(
            padding: const EdgeInsets.only(left: 2, bottom: 8),
            child: Text(
              'ÓRDENES DEL LOTE ($count)',
              style: TextStyle(
                fontSize: 11,
                fontWeight: FontWeight.w700,
                color: c.textSecondary,
                letterSpacing: 0.6,
              ),
            ),
          ),
          for (final os in group.items)
            _MobileOsCard(
              os: os,
              onCaptura: () async {
                await navegarCapturaSegunTipo(context, Map<String, dynamic>.from(os));
                await state._loadLocal();
              },
              onAbrirPdf: state._abrirPdf,
              onDescargarPdf: state._descargarPdfConNomenclatura,
              onRehacer: state._mostrarDialogoRehacerToma,
              onEliminarDatos: state._mostrarDialogoEliminarDatosDesdeCero,
              onSubirPdfManual: state._subirPdfManual,
              onEmail: state._manejarAccionEmail,
            ),
        ],
      ),
    );
  }
}

// ═══════════════════════════════════════════════════════════════════════════
// VISTA PARA TABLETS Y PANTALLAS ANCHAS (TabletDesktopDashboard - respaldo)
// ═══════════════════════════════════════════════════════════════════════════
class _TabletDesktopDashboard extends StatelessWidget {
  final _OsListScreenState state;
  final SyncService sync;
  final bool hideTecnico;

  const _TabletDesktopDashboard({
    required this.state,
    required this.sync,
    required this.hideTecnico,
  });

  @override
  Widget build(BuildContext context) {
    final bottom = MediaQuery.of(context).viewPadding.bottom;

    return Column(
      children: [
        // Top Header
        _Header(
          sync: sync,
          onSync: state._sincronizarOrdenesServidor,
          onLongPressSync: () => state._mostrarMenuSincronizacion(context),
          onRefresh: state._loadLocal,
        ),
        // 4 KPI Cards horizontally balanced
        _KpiBar(
          total: state._kpiTotal,
          proceso: state._kpiProceso,
          cerrado: state._kpiCerrado,
          fisico: state._kpiFisico,
        ),
        // Filter Bar
        _FilterBar(
          periodo:        state._periodo,
          modalidad:      state._modalidad,
          tecnico:        state._tecnico,
          estado:         state._estado,
          tipoServicio:   state._filtroTipoServicio,
          empresa:        state._filtroEmpresa,
          tecnicos:       state._tecnicos,
          estados:        state._estados,
          tiposServicio:  state._listaTiposServicio,
          empresas:       state._listaEmpresas,
          searchCtrl:     state._searchCtrl,
          query:          state._query,
          hideTecnico:    hideTecnico,
          onPeriodo:      (v) { state.setState(() => state._periodo = v); state._applyFilters(); },
          onModalidad:    (v) { state.setState(() => state._modalidad = v); state._applyFilters(); },
          onTecnico:      (v) { state.setState(() => state._tecnico = v); state._applyFilters(); },
          onEstado:       (v) { state.setState(() => state._estado = v); state._applyFilters(); },
          onTipoServicio: (v) { state.setState(() => state._filtroTipoServicio = v); state._applyFilters(); },
          onEmpresa:      (v) { state.setState(() => state._filtroEmpresa = v); state._applyFilters(); },
          onSearch:       state._onSearchQueryChanged,
          onClear:        ()  { state._searchDebounceTimer?.cancel(); state._searchCtrl.clear(); state.setState(() => state._query = ''); state._applyFilters(); },
        ),
        // Table Header & Rows con Scroll Horizontal y Ancho Mínimo Garantizado
        Expanded(
          child: LayoutBuilder(
            builder: (context, constraints) {
              const double minTableWidth = 860.0;
              final double effectiveWidth = constraints.maxWidth > minTableWidth
                  ? constraints.maxWidth
                  : minTableWidth;

              return Scrollbar(
                notificationPredicate: (n) => n.depth == 0,
                child: SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                physics: const BouncingScrollPhysics(),
                child: SizedBox(
                  width: effectiveWidth,
                  child: Column(
                    children: [
                      _TableHeader(hideTecnico: hideTecnico),
                      Expanded(
                        child: state._loading
                            ? const Center(child: CircularProgressIndicator(color: _kCarmineRed))
                            : state._filtered.isEmpty
                                ? _EmptyState(onSync: () => context.read<SyncService>().performSync())
                                : _buildTabletGroupedList(context),
                      ),
                    ],
                  ),
                ),
                ),
              );
            },
          ),
        ),
        SizedBox(height: bottom > 0 ? bottom : 8),
      ],
    );
  }

  Widget _buildTabletGroupedList(BuildContext context) {
    final groups = state._groupByLote(state._filtered);

    return ListView.builder(
      itemCount: groups.length,
      itemBuilder: (ctx, i) {
        final group = groups[i];
        if (group.isLote) {
          return RepaintBoundary(
            key: ValueKey('tab_lote_${group.loteKey}'),
            child: _LoteRow(
              group: group,
              onEnviarLote: state._estaEnviandoEmail ? null : () => state._procesarEnvioCorreo(item: group, esLote: true),
              hideTecnico: hideTecnico,
              onCaptura: (os) async {
                await navegarCapturaSegunTipo(ctx, Map<String, dynamic>.from(os));
                await state._loadLocal();
              },
            ),
          );
        }
        final os = group.items.first;
        return RepaintBoundary(
          key: ValueKey('tab_os_${os['folio_os'] ?? os['folio'] ?? i}'),
          child: _OsRow(
            os: os,
            index: i,
            hideTecnico: hideTecnico,
            onCaptura: () async {
              await navegarCapturaSegunTipo(ctx, Map<String, dynamic>.from(os));
              await state._loadLocal();
            },
            onAbrirPdf: state._abrirPdf,
            onDescargarPdf: state._descargarPdfConNomenclatura,
            onRehacer: state._mostrarDialogoRehacerToma,
            onEliminarDatos: state._mostrarDialogoEliminarDatosDesdeCero,
            onSubirPdfManual: state._subirPdfManual,
            onEmail: (ctx, os) => state._manejarEnvioCorreoOrden(os),
          ),
        );
      },
    );
  }
}

// ── Header (Tablet / Desktop) ──────────────────────────────────────────────
class _Header extends StatelessWidget {
  final SyncService sync;
  final VoidCallback onSync;
  final VoidCallback? onLongPressSync;
  final VoidCallback onRefresh;
  final bool puedeVerRepositorio;
  final bool vistaRepositorio;
  final ValueChanged<bool>? onToggleRepositorio;
  const _Header({
    required this.sync,
    required this.onSync,
    this.onLongPressSync,
    required this.onRefresh,
    this.puedeVerRepositorio = false,
    this.vistaRepositorio = false,
    this.onToggleRepositorio,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.fromLTRB(12, 10, 14, 10),
      decoration: BoxDecoration(
        color: c.surface,
        border: Border(bottom: BorderSide(color: c.border)),
      ),
      child: Row(
        children: [
          IconButton(
            icon: Icon(Icons.menu_rounded, color: c.textPrimary, size: 22),
            tooltip: 'Alternar menú lateral',
            onPressed: () => AppShell.toggleMenu(context),
          ),
          const SizedBox(width: 4),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  vistaRepositorio ? 'Repositorio de Calibraciones' : 'Resumen Operativo de Servicios',
                  style: TextStyle(color: c.textPrimary, fontWeight: FontWeight.w700, fontSize: 15.5),
                  maxLines: 1,
                  softWrap: false,
                  overflow: TextOverflow.ellipsis,
                ),
                Text(
                  sync.syncSummaryLabel,
                  style: TextStyle(color: c.textSecondary, fontSize: 11.5),
                  maxLines: 1,
                  softWrap: false,
                  overflow: TextOverflow.ellipsis,
                ),
              ],
            ),
          ),
          if (puedeVerRepositorio && onToggleRepositorio != null) ...[
            OutlinedButton.icon(
              key: const Key('os_vista_selector'),
              style: OutlinedButton.styleFrom(
                foregroundColor: vistaRepositorio ? Colors.white : c.textPrimary,
                backgroundColor: vistaRepositorio ? _kCarmineRed : c.surface,
                side: BorderSide(color: vistaRepositorio ? _kCarmineRed : c.border),
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
              ),
              onPressed: () => onToggleRepositorio!(!vistaRepositorio),
              icon: Icon(
                vistaRepositorio ? Icons.assignment_outlined : Icons.folder_copy_outlined,
                size: 14,
              ),
              label: Text(
                vistaRepositorio ? 'Ver Órdenes' : 'Calibraciones',
                style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
              ),
            ),
            const SizedBox(width: 6),
          ],
          SyncStatusChip(sync: sync),
          const SizedBox(width: 4),
          const _MiCalidadBellButton(),
          IconButton(
            key: const Key('dashboard_theme_toggle_header'),
            visualDensity: VisualDensity.compact,
            icon: Icon(
              c.isDark ? Icons.light_mode_outlined : Icons.dark_mode_outlined,
              color: c.textPrimary,
              size: 19,
            ),
            tooltip: c.isDark ? 'Cambiar a Modo Claro' : 'Cambiar a Modo Oscuro',
            onPressed: () => ThemeController.instance.toggleLightDark(context),
          ),
          const SizedBox(width: 4),
          OutlinedButton.icon(
            style: OutlinedButton.styleFrom(
              foregroundColor: c.textPrimary,
              side: BorderSide(color: c.border),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
            ),
            onPressed: () {
              if (sync.state == SyncState.syncing) {
                sync.forceResetSync();
              } else {
                onSync();
              }
            },
            onLongPress: onLongPressSync,
            icon: sync.state == SyncState.syncing
                ? const SizedBox(
                    width: 13, height: 13,
                    child: CircularProgressIndicator(strokeWidth: 2, color: _kCarmineRed),
                  )
                : const Icon(Icons.sync_rounded, size: 15),
            label: Text(
              sync.state == SyncState.syncing ? 'Cancelar' : 'Sincronizar',
              style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
            ),
          ),
          Builder(builder: (ctx) {
            final isTecnico = ctx.watch<AuthService>().isTecnico;
            if (isTecnico) return const SizedBox.shrink();
            return Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                const SizedBox(width: 6),
                ElevatedButton.icon(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: _kCarmineRed,
                    foregroundColor: Colors.white,
                    elevation: 0,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
                  ),
                  onPressed: () async {
                    await context.push('/nuevo-doc');
                    onRefresh();
                  },
                  icon: const Icon(Icons.add_rounded, size: 15),
                  label: const Text(
                    'Nuevo Documento',
                    style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700),
                  ),
                ),
              ],
            );
          }),
        ],
      ),
    );
  }
}

class _MiCalidadBellButton extends StatelessWidget {
  const _MiCalidadBellButton();

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    int unread = 0;
    try {
      unread = context.watch<MiCalidadService>().noLeidasFallas;
    } catch (_) {
      unread = 0;
    }
    return IconButton(
      key: const Key('btn_mi_calidad_bell'),
      constraints: const BoxConstraints(minWidth: 40, minHeight: 40),
      tooltip: unread > 0
          ? 'Mi Calidad: $unread observación(es) sin leer'
          : 'Mi Calidad y Observaciones',
      onPressed: () => context.go('/mi-calidad'),
      icon: Stack(
        clipBehavior: Clip.none,
        children: [
          Icon(
            unread > 0 ? Icons.notifications_active_outlined : Icons.notifications_outlined,
            color: unread > 0 ? c.brandAccent : c.textPrimary,
            size: 21,
          ),
          if (unread > 0)
            Positioned(
              top: -4,
              right: -6,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                constraints: const BoxConstraints(minWidth: 16, minHeight: 15),
                decoration: BoxDecoration(
                  color: _kCarmineRed,
                  borderRadius: BorderRadius.circular(8),
                ),
                alignment: Alignment.center,
                child: Text(
                  unread > 99 ? '99+' : '$unread',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 9.5,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _SolicitudFirmaWindowsBanner extends StatelessWidget {
  const _SolicitudFirmaWindowsBanner();

  @override
  Widget build(BuildContext context) {
    SolicitudesFirmaService? sigSvc;
    AuthService? auth;
    try {
      sigSvc = context.watch<SolicitudesFirmaService>();
      auth = context.watch<AuthService>();
    } catch (_) {
      return const SizedBox.shrink();
    }
    final username = auth.username ?? '';
    final uid = auth.idTecnico ?? AuthService.usuarioActual?.id ?? AuthService.resolveKnownIdTecnico(username);
    final sol = sigSvc.solicitudPrincipal(currentUserId: uid, isAdmin: auth.isAdmin);
    if (sol == null) return const SizedBox.shrink();

    final c = PesaColors.of(context);
    final solId = int.tryParse('${sol['id'] ?? ''}');
    final esPropia = uid != null && solId == uid;
    final nombre = (sol['nombre_completo'] ?? sol['usuario'] ?? '').toString().trim();
    final rol = (sol['rol'] ?? '').toString().trim();
    final extraPend = sigSvc.count > 1 ? ' (+${sigSvc.count - 1} más)' : '';
    final titulo = esPropia
        ? 'Firma solicitada desde Windows · $nombre$extraPend'
        : 'Firma solicitada desde Windows para $nombre ($rol)$extraPend';

    return InkWell(
      onTap: () {
        if (esPropia || !auth!.isAdmin) {
          context.go('/mi-firma', extra: {'solicitado_desde_pc': true});
        } else {
          context.go('/recabar-firmas', extra: {'usuario_id': solId});
        }
      },
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.fromLTRB(12, 8, 12, 2),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(
          color: c.surface,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: _kCarmineRed, width: 1.2),
        ),
        child: Row(
          children: [
            Container(
              width: 8,
              height: 8,
              decoration: const BoxDecoration(color: _kCarmineRed, shape: BoxShape.circle),
            ),
            const SizedBox(width: 9),
            Expanded(
              child: Text(
                titulo,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: c.textPrimary,
                  fontSize: 12.5,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
            const SizedBox(width: 10),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
              decoration: BoxDecoration(
                color: _kCarmineRed,
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Text(
                'Firmar y Sincronizar',
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 11.5,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// Banner ámbar reutilizable y testeable para alertar cuando existen órdenes firmadas
/// o con PDF pendientes de subir al servidor, evitando cualquier pérdida de información.
class PendientesSubidaBanner extends StatelessWidget {
  final int count;
  final bool syncing;
  final VoidCallback onUploadNow;

  const PendientesSubidaBanner({
    super.key,
    required this.count,
    required this.syncing,
    required this.onUploadNow,
  });

  @override
  Widget build(BuildContext context) {
    if (count <= 0) return const SizedBox.shrink();
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final bg = isDark ? const Color(0xFF3B2F13) : const Color(0xFFFEF3C7);
    final border = isDark ? const Color(0xFFFBBF24) : const Color(0xFFD97706);
    final fg = isDark ? const Color(0xFFFDE68A) : const Color(0xFF92400E);

    return Container(
      key: const Key('pendientes_subida_banner'),
      width: double.infinity,
      margin: const EdgeInsets.fromLTRB(12, 8, 12, 2),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: border, width: 1.2),
      ),
      child: Row(
        children: [
          Icon(Icons.cloud_upload_outlined, color: border, size: 18),
          const SizedBox(width: 9),
          Expanded(
            child: Text(
              'Tienes $count orden(es) firmada(s) pendientes de subir al servidor',
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: fg,
                fontSize: 12.5,
                fontWeight: FontWeight.w700,
              ),
            ),
          ),
          const SizedBox(width: 10),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: border,
              foregroundColor: Colors.white,
              elevation: 0,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              minimumSize: const Size(0, 34),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
            ),
            onPressed: syncing ? null : onUploadNow,
            child: Text(
              syncing ? 'Subiendo…' : 'Subir ahora',
              style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700),
            ),
          ),
        ],
      ),
    );
  }
}

class _PendientesSubidaBanner extends StatelessWidget {
  const _PendientesSubidaBanner();

  @override
  Widget build(BuildContext context) {
    SyncService? sync;
    try {
      sync = context.watch<SyncService>();
    } catch (_) {
      return const SizedBox.shrink();
    }
    return PendientesSubidaBanner(
      count: sync.pendingSignedCount,
      syncing: sync.state == SyncState.syncing || sync.isSyncing,
      onUploadNow: () => sync!.performSync(forceFull: false),
    );
  }
}

class _MiCalidadAlertCard extends StatelessWidget {
  const _MiCalidadAlertCard();

  @override
  Widget build(BuildContext context) {
    MiCalidadService? qSvc;
    try {
      qSvc = context.watch<MiCalidadService>();
    } catch (_) {
      return const SizedBox.shrink();
    }
    final unread = qSvc.noLeidasFallas;
    if (unread <= 0) return const SizedBox.shrink();

    final c = PesaColors.of(context);
    final pct = qSvc.porcentajeCalidad.toStringAsFixed(1);
    return InkWell(
      onTap: () => context.go('/mi-calidad'),
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.fromLTRB(12, 8, 12, 2),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
        decoration: BoxDecoration(
          color: c.surface,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: c.brandAccent),
        ),
        child: Row(
          children: [
            Container(
              width: 7,
              height: 7,
              decoration: const BoxDecoration(color: _kCarmineRed, shape: BoxShape.circle),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                '$unread observación${unread == 1 ? '' : 'es'} de revisión sin leer · Mi Calidad $pct%',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: c.textPrimary,
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
            const SizedBox(width: 8),
            Text(
              'Revisar',
              style: TextStyle(
                color: c.brandAccent,
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class SyncStatusChip extends StatelessWidget {
  final SyncService sync;
  const SyncStatusChip({super.key, required this.sync});
  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    switch (sync.state) {
      case SyncState.syncing:
        return PesaStatusBadge(label: 'Sincronizando…', dotColor: c.dotAmber);
      case SyncState.success:
        return PesaStatusBadge(label: 'Sincronizado', dotColor: c.dotGreen);
      case SyncState.error:
        final errText = (sync.errorMessage != null && sync.errorMessage!.isNotEmpty)
            ? sync.errorMessage!
            : (sync.message.isNotEmpty ? sync.message : 'Error al sincronizar');
        final chipLabel = sync.sessionExpired
            ? 'Sesión expirada'
            : (sync.isLocalDbError ? 'Error BD local' : 'Error servidor');
        return Tooltip(
          message: errText,
          child: PesaStatusBadge(label: chipLabel, dotColor: c.dotAmber, textColor: c.brandAccent),
        );
      case SyncState.offline:
        return PesaStatusBadge(label: 'Sin conexión', dotColor: c.dotRed, textColor: c.brandAccent);
      default:
        return PesaStatusBadge(label: 'En línea', dotColor: c.dotGreen);
    }
  }
}

// ── KPI Bar (Tablet / Desktop - 4 horizontal cards) ───────────────────────
class _KpiBar extends StatelessWidget {
  final int total, proceso, cerrado, fisico;
  const _KpiBar({
    required this.total,
    required this.proceso,
    required this.cerrado,
    required this.fisico,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      color: c.canvas,
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
      child: Row(
        children: [
          _KpiCard(
            label: 'TOTAL PERIODO',
            value: total,
            sub: '${total == 1 ? "1 orden" : "$total órdenes"} en el periodo',
            color: c.textPrimary,
          ),
          const SizedBox(width: 12),
          _KpiCard(
            label: 'EN PROCESO',
            value: proceso,
            sub: 'órdenes pendientes de cerrar',
            color: c.textPrimary,
            dotColor: c.dotAmber,
          ),
          const SizedBox(width: 12),
          _KpiCard(
            label: 'CERRADOS',
            value: cerrado,
            sub: 'Total cerradas',
            color: c.textPrimary,
            dotColor: c.dotGreen,
          ),
          const SizedBox(width: 12),
          _KpiCard(
            label: 'FORMATOS FÍSICOS',
            value: fisico,
            sub: 'órdenes en formato físico',
            color: c.textPrimary,
            dotColor: c.dotNeutral,
          ),
        ],
      ),
    );
  }
}

class _KpiCard extends StatelessWidget {
  final String label, sub;
  final int value;
  final Color color;
  final Color? dotColor;
  const _KpiCard({
    required this.label,
    required this.value,
    required this.sub,
    required this.color,
    this.dotColor,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Expanded(
      child: Container(
        padding: const EdgeInsets.all(16),
        decoration: BoxDecoration(
          color: c.surface,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: c.border),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                if (dotColor != null) ...[
                  PesaSemanticDot(color: dotColor!, size: 6),
                  const SizedBox(width: 6),
                ],
                Expanded(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: c.textSecondary,
                      fontSize: 10.5,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 0.6,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Text(
              value.toString(),
              style: TextStyle(
                color: color,
                fontSize: 28,
                fontWeight: FontWeight.w700,
                height: 1.0,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
            const SizedBox(height: 4),
            Text(
              sub,
              style: TextStyle(color: c.textSecondary, fontSize: 10),
              overflow: TextOverflow.ellipsis,
            ),
          ],
        ),
      ),
    );
  }
}

// ── Filter Bar (Tablet / Desktop) ─────────────────────────────────────────
class _FilterBar extends StatelessWidget {
  final String periodo;
  final String modalidad;
  final String? tecnico, estado;
  final String tipoServicio;
  final String empresa;
  final List<String> tecnicos, estados;
  final List<String> tiposServicio, empresas;
  final TextEditingController searchCtrl;
  final String query;
  final ValueChanged<String> onPeriodo;
  final ValueChanged<String> onModalidad;
  final ValueChanged<String?> onTecnico, onEstado;
  final ValueChanged<String> onTipoServicio;
  final ValueChanged<String> onEmpresa;
  final ValueChanged<String> onSearch;
  final VoidCallback onClear;
  final bool hideTecnico;

  const _FilterBar({
    required this.periodo,
    required this.modalidad,
    required this.tecnico,
    required this.estado,
    required this.tipoServicio,
    required this.empresa,
    required this.tecnicos,
    required this.estados,
    required this.tiposServicio,
    required this.empresas,
    required this.searchCtrl,
    required this.query,
    this.hideTecnico = false,
    required this.onPeriodo,
    required this.onModalidad,
    required this.onTecnico,
    required this.onEstado,
    required this.onTipoServicio,
    required this.onEmpresa,
    required this.onSearch,
    required this.onClear,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.fromLTRB(16, 6, 16, 12),
      decoration: BoxDecoration(
        color: c.surface,
        border: Border(bottom: BorderSide(color: c.border)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              // 1. Período
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  for (final p in ['Hoy', 'Semana', 'Mes', 'Todo'])
                    Padding(
                      padding: const EdgeInsets.only(right: 4),
                      child: FilterChip(
                        label: Text(
                          p,
                          style: TextStyle(
                            fontSize: 12,
                            color: periodo == p ? c.brandAccent : c.textSecondary,
                            fontWeight: periodo == p ? FontWeight.w700 : FontWeight.w500,
                          ),
                        ),
                        selected: periodo == p,
                        selectedColor: c.brandAccent.withValues(alpha: c.isDark ? 0.18 : 0.10),
                        checkmarkColor: c.brandAccent,
                        side: BorderSide(color: periodo == p ? c.brandAccent : c.border),
                        backgroundColor: c.surface,
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                        materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        visualDensity: VisualDensity.compact,
                        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 0),
                        onSelected: (_) => onPeriodo(p),
                      ),
                    ),
                ],
              ),
              // 2. Tipo de Servicio
              _buildDropdownFilter(
                context: context,
                label: 'Tipo de Servicio',
                value: tipoServicio,
                items: tiposServicio,
                onChanged: onTipoServicio,
                width: 175,
              ),
              // 3. Empresa / Cliente
              _buildDropdownFilter(
                context: context,
                label: 'Empresa / Cliente',
                value: empresa,
                items: empresas,
                onChanged: onEmpresa,
                width: 215,
              ),
              // 4. Modalidad
              _buildDropdownFilter(
                context: context,
                label: 'Modalidad',
                value: modalidad,
                items: const ['Todas las Modalidades', 'Solo Físicos', 'Solo Digitales'],
                onChanged: onModalidad,
                width: 165,
              ),
              // 5. Estado
              _buildDropdownFilter(
                context: context,
                label: 'Estado',
                value: estado ?? 'Todos los Estados',
                items: ['Todos los Estados', ...estados],
                onChanged: (v) => onEstado(v == 'Todos los Estados' ? null : v),
                width: 165,
              ),
              // 6. Técnico
              if (!hideTecnico)
                _buildDropdownFilter(
                  context: context,
                  label: 'Técnico',
                  value: tecnico ?? 'Todos los Técnicos',
                  items: ['Todos los Técnicos', ...tecnicos],
                  onChanged: (v) => onTecnico(v == 'Todos los Técnicos' ? null : v),
                  width: 170,
                ),
            ],
          ),
          const SizedBox(height: 8),
          SizedBox(
            child: TextField(
              controller: searchCtrl,
              style: TextStyle(fontSize: 13, color: c.textPrimary),
              decoration: InputDecoration(
                hintText: 'Buscar por folio, cliente, sucursal o técnico...',
                hintStyle: TextStyle(color: c.textSecondary, fontSize: 12),
                prefixIcon: Icon(Icons.search, size: 16, color: c.textSecondary),
                suffixIcon: query.isNotEmpty
                    ? IconButton(icon: const Icon(Icons.close, size: 14), onPressed: onClear)
                    : null,
                isDense: true,
                contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(8),
                  borderSide: BorderSide(color: c.border),
                ),
                focusedBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(8),
                  borderSide: BorderSide(color: c.brandAccent),
                ),
                filled: true,
                fillColor: c.isDark ? c.surfaceElevated : c.surface,
              ),
              onChanged: onSearch,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildDropdownFilter({
    required BuildContext context,
    required String label,
    required String value,
    required List<String> items,
    required ValueChanged<String> onChanged,
    required double width,
  }) {
    final c = PesaColors.of(context);
    final effectiveValue = items.contains(value) ? value : (items.isNotEmpty ? items.first : '');
    return SizedBox(
      width: width,
      child: DropdownButtonFormField<String>(
        value: effectiveValue.isNotEmpty ? effectiveValue : null,
        isDense: true,
        isExpanded: true,
        dropdownColor: c.surface,
        icon: Icon(Icons.keyboard_arrow_down_rounded, size: 16, color: c.textSecondary),
        style: TextStyle(fontSize: 12, color: c.textPrimary, fontWeight: FontWeight.w500),
        decoration: InputDecoration(
          labelText: label,
          labelStyle: TextStyle(fontSize: 11, color: c.textSecondary, fontWeight: FontWeight.w600),
          contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
          border: OutlineInputBorder(borderRadius: BorderRadius.circular(6), borderSide: BorderSide(color: c.border)),
          enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(6), borderSide: BorderSide(color: c.border)),
          focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(6), borderSide: BorderSide(color: c.brandAccent)),
          filled: true,
          fillColor: c.isDark ? c.surfaceElevated : c.surface,
        ),
        items: items.map((item) {
          return DropdownMenuItem<String>(
            value: item,
            child: Text(
              item,
              style: TextStyle(fontSize: 12, color: c.textPrimary),
              overflow: TextOverflow.ellipsis,
            ),
          );
        }).toList(),
        onChanged: (val) {
          if (val != null) onChanged(val);
        },
      ),
    );
  }
}

// ── Table Header (Tablet / Desktop - 6 Columnas Nivel 1) ─────────────────
class _TableHeader extends StatelessWidget {
  final bool hideTecnico;
  const _TableHeader({this.hideTecnico = false});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 9),
      decoration: BoxDecoration(
        color: c.tableHeader,
        border: Border(bottom: BorderSide(color: c.border)),
      ),
      child: Row(
        children: [
          const SizedBox(width: 335, child: _TH('FOLIO / INSTRUMENTO')),
          const SizedBox(width: 85, child: _TH('FECHA')),
          Expanded(
            flex: 3,
            child: ConstrainedBox(
              constraints: const BoxConstraints(minWidth: 160),
              child: Text(
                'CLIENTE / SUCURSAL',
                softWrap: false,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w700,
                  color: c.textPrimary,
                  letterSpacing: 0.5,
                ),
              ),
            ),
          ),
          const SizedBox(width: 8),
          const SizedBox(width: 135, child: _TH('TIPO SERVICIO')),
          const SizedBox(width: 80, child: _TH('MODALIDAD')),
          const SizedBox(width: 95, child: _TH('ESTATUS')),
          const SizedBox(width: 85, child: _TH('SYNC')),
        ],
      ),
    );
  }
}

class _TH extends StatelessWidget {
  final String label;
  const _TH(this.label);
  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Text(
      label,
      style: TextStyle(
        fontSize: 10,
        fontWeight: FontWeight.w700,
        color: c.textPrimary,
        letterSpacing: 0.5,
      ),
    );
  }
}

// ─── Table Row (Tablet / Desktop - Layout Reorganizado con Barra de Acciones Inferior) ─────
class _OsRow extends StatelessWidget {
  final Map<String, dynamic> os;
  final int index;
  final VoidCallback onCaptura;
  final Function(BuildContext, Map<String, dynamic>) onAbrirPdf;
  final Function(BuildContext, Map<String, dynamic>) onDescargarPdf;
  final Function(BuildContext, Map<String, dynamic>) onRehacer;
  final Function(BuildContext, Map<String, dynamic>) onEliminarDatos;
  final Function(BuildContext, Map<String, dynamic>) onSubirPdfManual;
  final Function(BuildContext, Map<String, dynamic>) onEmail;
  final bool indent;
  final bool hideTecnico;

  const _OsRow({
    required this.os,
    required this.index,
    required this.onCaptura,
    required this.onAbrirPdf,
    required this.onDescargarPdf,
    required this.onRehacer,
    required this.onEliminarDatos,
    required this.onSubirPdfManual,
    required this.onEmail,
    this.indent = false,
    this.hideTecnico = false,
  });

  Widget _buildBtnAccion({
    required String label,
    required IconData icon,
    required Color color,
    required VoidCallback? onPressed,
    Color fg = Colors.white,
    BorderSide side = BorderSide.none,
  }) {
    return SizedBox(
      height: 29,
      child: ElevatedButton.icon(
        style: ElevatedButton.styleFrom(
          backgroundColor: color,
          foregroundColor: fg,
          elevation: 0,
          side: side,
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
          minimumSize: const Size(0, 29),
          visualDensity: VisualDensity.compact,
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
        ),
        icon: Icon(icon, size: 14),
        label: Text(
          label,
          style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
        ),
        onPressed: onPressed,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final folioStr  = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    final syncSt    = (os['sync_status'] as String? ?? '');
    final isFisico  = esModalidadFisica(os['modalidad'] as String?);
    final isEven    = index % 2 == 0;
    final String tecnicoNombre = (os['tecnico_nombre'] ?? os['tecnico'] ?? '').toString().trim();

    final bool isCancelada = _OsListScreenState.esCancelada(os);
    final bool hasDoc = !isCancelada && _OsListScreenState.tieneDocumento(os);
    final bool isPendFirma = _OsListScreenState.esPendienteFirma(os);
    final bool esModoRecabar = SyncService.esModoRecabarFirmaParaUsuario(os);
    final String tecOrigNombre = tecnicoNombre;
    final String recabaFirmaNombre = (os['tecnico_recaba_firma_nombre'] ?? '').toString().trim();
    final bool esAdmin = AuthService.usuarioActual?.isAdmin == true || context.read<AuthService>().isAdmin;
    final String loteRef = ((os['id_lote'] ?? os['lote'])?.toString() ?? '').trim();
    final bool perteneceALote = loteRef.isNotEmpty && loteRef.toLowerCase() != 'null' && loteRef.toLowerCase() != 'none';

    final String estatusRemoto = (os['estatus'] ?? os['estado'] ?? '').toString().trim();
    final bool isCerrado = hasDoc;

    final String estatusLabel = isCancelada
        ? 'Cancelada'
        : (isCerrado
            ? (estatusRemoto.isNotEmpty && !estatusRemoto.toLowerCase().contains('sin formato') && !estatusRemoto.toLowerCase().contains('asignada') ? estatusRemoto : 'Cerrado')
            : (isPendFirma ? 'Pendiente Firma' : 'Pend. Formato'));
    final Color estatusFg = isCancelada ? c.textSecondary : c.textPrimary;
    final Color estatusBg = c.surfaceMuted;

    final bool isSincronizado = syncSt == 'SINCRONIZADO' ||
        syncSt == 'SINCRONIZADO_RENDER' ||
        os['is_synced'] == 1 ||
        os['is_synced'] == '1' ||
        os['sync_check_status'] == 'SUBIDA_SERVIDOR' ||
        os['sync_check_status'] == 'AUDITADA_ADMIN' ||
        os['sync_check_status'] == 'ABIERTO' ||
        (hasDoc && syncSt != 'PENDIENTE_ACTUALIZAR');

    String effectiveSyncStatus;
    final rawSync = (os['sync_check_status'] as String? ?? '').trim().toUpperCase();
    if (!hasDoc) {
      if (rawSync == 'AUDITADA_ADMIN' || rawSync == 'ABIERTO') {
        effectiveSyncStatus = 'AUDITADA_ADMIN';
      } else {
        effectiveSyncStatus = 'ASIGNADA';
      }
    } else {
      if (rawSync == 'SUBIDA_SERVIDOR' || rawSync == 'ENVIADA' || rawSync == 'AUDITADA_ADMIN' || rawSync == 'ABIERTO') {
        effectiveSyncStatus = rawSync;
      } else {
        effectiveSyncStatus = isSincronizado ? 'SUBIDA_SERVIDOR' : 'RECIBIDA_TABLET';
      }
    }

    final fechaStr = (os['fecha'] as String? ?? '').split('T').first.split(' ').first;
    final Color secBg = c.isDark ? c.surfaceElevated : c.surface;
    final Color altRowBg = c.isDark ? const Color(0xFF222226) : const Color(0xFFFAFAFA);

    return Container(
      decoration: BoxDecoration(
        color: isEven ? c.surface : altRowBg,
        border: Border(
          bottom: BorderSide(color: c.border),
          left: indent ? BorderSide(color: c.borderStrong, width: 3.5) : BorderSide.none,
        ),
      ),
      padding: EdgeInsets.only(
        left: indent ? 24.0 : 16.0,
        right: 16.0,
        top: 8.0,
        bottom: 8.0,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          // ── Bloque 1: Datos Principales de la Orden ──
          Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              // [FOLIO / INSTRUMENTO MULTILÍNEA + CCA/DVE] (335px)
              SizedBox(
                width: 335,
                child: Padding(
                  padding: const EdgeInsets.only(right: 8.0),
                  child: Builder(
                    builder: (context) {
                      final ccaVal = extraerNumeroCca(os);
                      final dveVal = extraerNumeroDve(os);
                      final specsStr = construirEspecificacionesInstrumento(os);
                      return Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Wrap(
                            spacing: 6,
                            runSpacing: 4,
                            crossAxisAlignment: WrapCrossAlignment.center,
                            children: [
                              Text(
                                folioStr.isNotEmpty ? folioStr : '—',
                                style: TextStyle(
                                  fontWeight: FontWeight.w800,
                                  fontSize: 12,
                                  color: c.textPrimary,
                                  height: 1.25,
                                ),
                              ),
                              if (ccaVal.isNotEmpty)
                                _RegPillChip(prefix: 'CCA', value: ccaVal),
                              if (dveVal.isNotEmpty)
                                _RegPillChip(prefix: 'DVE', value: dveVal),
                            ],
                          ),
                          if (esModoRecabar || recabaFirmaNombre.isNotEmpty) ...[
                          const SizedBox(height: 5),
                          PesaStatusBadge(
                            label: esModoRecabar
                                ? 'Recabar firma · Realizó: ${tecOrigNombre.isNotEmpty ? tecOrigNombre : 'Técnico'}'
                                : 'Recaba firma: $recabaFirmaNombre',
                            dotColor: c.dotAmber,
                            padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                          ),
                        ],
                        if (specsStr.isNotEmpty) ...[
                            const SizedBox(height: 3),
                            Text(
                              specsStr,
                              softWrap: true,
                              maxLines: 3,
                              style: TextStyle(
                                fontSize: 11,
                                color: c.textSecondary,
                                height: 1.32,
                              ),
                            ),
                          ],
                        ],
                      );
                    },
                  ),
                ),
              ),
              // [FECHA] (85px)
              SizedBox(
                width: 85,
                child: Text(
                  fechaStr,
                  style: TextStyle(fontSize: 11, color: c.textPrimary),
                ),
              ),
              // [CLIENTE / SUCURSAL] (Expanded, flex: 3 con word-wrap en 2-3 líneas)
              Expanded(
                flex: 3,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(minWidth: 160),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisAlignment: MainAxisAlignment.center,
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        os['cliente'] ?? '—',
                        style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                        softWrap: true,
                        maxLines: 2,
                      ),
                      if ((os['sucursal'] ?? '').toString().trim().isNotEmpty)
                        Text(
                          os['sucursal'].toString().trim(),
                          style: TextStyle(fontSize: 10.5, color: c.textSecondary, height: 1.3),
                          softWrap: true,
                          maxLines: 3,
                        ),
                      if (tecnicoNombre.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 2.0),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.person_outline, size: 13, color: c.textSecondary),
                              const SizedBox(width: 3),
                              Flexible(
                                child: Text(
                                  'Técnico: $tecnicoNombre',
                                  style: TextStyle(fontSize: 10.5, color: c.textSecondary, fontWeight: FontWeight.w500),
                                  overflow: TextOverflow.ellipsis,
                                  maxLines: 1,
                                ),
                              ),
                            ],
                          ),
                        )
                      else
                        Padding(
                          padding: const EdgeInsets.only(top: 2.0),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.person_outline, size: 12, color: c.textTertiary),
                              const SizedBox(width: 3),
                              Text(
                                'Sin técnico asignado',
                                style: TextStyle(fontSize: 9.5, color: c.textTertiary, fontStyle: FontStyle.italic),
                              ),
                            ],
                          ),
                        ),
                    ],
                  ),
                ),
              ),
              const SizedBox(width: 8),
              // [TIPO SERVICIO] (135px)
              SizedBox(
                width: 135,
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: TipoServicioBadge(os: os),
                ),
              ),
              // [MODALIDAD] (80px)
              SizedBox(
                width: 80,
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: _Badge(
                    label: isFisico ? 'Físico' : 'Digital',
                    fg: c.textPrimary,
                    bg: c.surfaceMuted,
                  ),
                ),
              ),
              // [ESTATUS] (95px)
              SizedBox(
                width: 95,
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: _Badge(
                    label: estatusLabel,
                    fg: estatusFg,
                    bg: estatusBg,
                  ),
                ),
              ),
              // [SYNC] (85px)
              SizedBox(
                width: 85,
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: SyncCheckBadge(
                    status: effectiveSyncStatus,
                    showLabel: true,
                  ),
                ),
              ),
            ],
          ),

          // ── Bloque 2: Divisor ligero ──
          const SizedBox(height: 6),
          Divider(height: 1, thickness: 0.5, color: c.divider),
          const SizedBox(height: 6),

          // ── Bloque 3: Barra Inferior de Acciones ──
          Padding(
            padding: const EdgeInsets.only(top: 6.0, bottom: 4.0, right: 8.0),
            child: Align(
              alignment: Alignment.centerRight,
              child: Wrap(
                alignment: WrapAlignment.end,
                crossAxisAlignment: WrapCrossAlignment.center,
                spacing: 6.0,
                runSpacing: 6.0,
                children: [
                  if (isCancelada) ...[
                    Text(
                      'No utilizada · Motivo: ${((os['motivo_no_utilizada'] ?? os['motivo_cancelacion']) ?? '').toString().trim().isNotEmpty ? ((os['motivo_no_utilizada'] ?? os['motivo_cancelacion'])).toString().trim() : 'Descartada del lote'}',
                      style: TextStyle(fontSize: 11, color: c.textSecondary, fontWeight: FontWeight.w600),
                    ),
                    if (esAdmin)
                      _buildBtnAccion(
                        label: "Reactivar",
                        icon: Icons.restore_rounded,
                        color: secBg,
                        fg: c.textPrimary,
                        side: BorderSide(color: c.borderStrong),
                        onPressed: () => context.findAncestorStateOfType<_OsListScreenState>()?._reactivarOrdenCancelada(context, os),
                      ),
                  ] else if (isCerrado) ...[
                    _buildBtnAccion(
                      label: "Ver PDF",
                      icon: Icons.picture_as_pdf_outlined,
                      color: secBg,
                      fg: c.textPrimary,
                      side: BorderSide(color: c.borderStrong),
                      onPressed: () => onAbrirPdf(context, os),
                    ),
                    _buildBtnAccion(
                      label: "Descargar",
                      icon: Icons.download_outlined,
                      color: secBg,
                      fg: c.textPrimary,
                      side: BorderSide(color: c.borderStrong),
                      onPressed: () => onDescargarPdf(context, os),
                    ),
                    _buildBtnAccion(
                      label: "Rehacer",
                      icon: Icons.replay,
                      color: secBg,
                      fg: c.textPrimary,
                      side: BorderSide(color: c.borderStrong),
                      onPressed: () => onRehacer(context, os),
                    ),
                    _buildBtnAccion(
                      label: "Subir PDF",
                      icon: Icons.upload_file_outlined,
                      color: secBg,
                      fg: c.textPrimary,
                      side: BorderSide(color: c.borderStrong),
                      onPressed: () => onSubirPdfManual(context, os),
                    ),
                    Builder(
                      builder: (context) {
                        final item = os;
                        final String estCorreo = estadoCorreoOs(item);
                        final bool correoEnviado = estCorreo == 'enviado';
                        final bool enCola = estCorreo == 'cola';
                        final st = context.findAncestorStateOfType<_OsListScreenState>();
                        final bool enviando = st != null && st._estaEnviandoEmail;
                        return _buildBtnAccion(
                          label: enviando
                              ? "Enviando..."
                              : (correoEnviado ? "Reenviar Correo" : (enCola ? "En cola (Offline)" : "Enviar Correo")),
                          icon: enviando
                              ? Icons.hourglass_top_rounded
                              : (correoEnviado ? Icons.mark_email_read_outlined : (enCola ? Icons.schedule_send : Icons.mail_outline)),
                          color: enviando ? c.surfaceMuted : secBg,
                          fg: enviando ? c.textTertiary : c.textPrimary,
                          side: BorderSide(color: c.borderStrong),
                          onPressed: enviando ? null : () {
                            if (st != null) {
                              st._procesarEnvioCorreo(item: item, esLote: false);
                            } else {
                              onEmail(context, os);
                            }
                          },
                        );
                      },
                    ),
                    _buildBtnAccion(
                      label: "Eliminar",
                      icon: Icons.delete_forever_outlined,
                      color: secBg,
                      fg: c.brandAccent,
                      side: BorderSide(color: c.brandAccent),
                      onPressed: () => onEliminarDatos(context, os),
                    ),
                  ] else ...[
                    if (isFisico) ...[
                      _buildBtnAccion(
                        label: "Adjuntar PDF / Escaneo",
                        icon: Icons.camera_alt_rounded,
                        color: _kCarmineRed,
                        fg: Colors.white,
                        onPressed: () => context.push('/escaneo', extra: {'folio_os': os['folio_os'] ?? ''}),
                      ),
                    ] else ...[
                      _buildBtnAccion(
                        label: "Iniciar Captura",
                        icon: Icons.edit,
                        color: _kCarmineRed,
                        fg: Colors.white,
                        onPressed: onCaptura,
                      ),
                    ],
                    _buildBtnAccion(
                      label: "Subir PDF",
                      icon: Icons.upload_file_outlined,
                      color: secBg,
                      fg: c.textPrimary,
                      side: BorderSide(color: c.borderStrong),
                      onPressed: () => onSubirPdfManual(context, os),
                    ),
                    if (perteneceALote || esAdmin)
                      _buildBtnAccion(
                        label: "No se usó",
                        icon: Icons.remove_circle_outline_rounded,
                        color: secBg,
                        fg: c.textPrimary,
                        side: BorderSide(color: c.borderStrong),
                        onPressed: () => context.findAncestorStateOfType<_OsListScreenState>()?._mostrarModalDescartarOrden(context, os),
                      ),
                  ],
                ],
              ),
            ),
          ),
          buildEmailAuditBanner(
            formatearInfoEnvioCorreo(os),
            margin: const EdgeInsets.only(top: 2.0, bottom: 6.0, left: 16.0, right: 16.0),
          ),
        ],
      ),
    );
  }
}

// ─── Tablet Lote Row (Layout Reorganizado con Botón de Correo Destacado Abajo) ─────────────
class _LoteRow extends StatefulWidget {
  final _OsGroup group;
  final void Function(Map<String, dynamic> os) onCaptura;
  final bool hideTecnico;
  final VoidCallback? onEnviarLote;
  const _LoteRow({
    required this.group,
    required this.onCaptura,
    this.hideTecnico = false,
    this.onEnviarLote,
  });

  @override
  State<_LoteRow> createState() => _LoteRowState();
}

class _LoteRowState extends State<_LoteRow> {
  bool _expanded = false;

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final first = widget.group.items.first;
    final count = widget.group.items.length;
    final cancelledCount = widget.group.items.where(_OsListScreenState.esCancelada).length;
    final activeCount = (count - cancelledCount).clamp(0, count);
    final doneCount = widget.group.items
        .where((o) => !_OsListScreenState.esCancelada(o) && _OsListScreenState.tienePdfReal(o))
        .length;
    final String tecnicoNombre = (first['tecnico_nombre'] ?? first['tecnico'] ?? '').toString().trim();

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        InkWell(
          onTap: () => setState(() => _expanded = !_expanded),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(
                bottom: BorderSide(color: c.border),
                left: BorderSide(color: c.textPrimary, width: 3),
              ),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                // ── Bloque 1: Datos del Lote ──
                Row(
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Builder(builder: (_) {
                      final resRow = LoteFormatHelper.formatearResumenLote(
                        widget.group.items.map((m) => (m['folio_os'] ?? m['folio'] ?? '').toString()).toList(),
                        modalidad: (first['modalidad'] ?? '').toString(),
                      );
                      final rangoRawRow = (first['rango_lote'] ?? '').toString().trim();
                      final rangoRow = resRow.esLoteMixto
                          ? resRow.foliosResumen
                          : (rangoRawRow.isNotEmpty ? rangoRawRow : resRow.foliosResumen);
                      return SizedBox(
                        width: 335,
                        child: Row(
                          children: [
                            Icon(_expanded ? Icons.keyboard_arrow_down : Icons.chevron_right, size: 18, color: c.textPrimary),
                            const SizedBox(width: 4),
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                              decoration: BoxDecoration(
                                color: c.surfaceMuted,
                                borderRadius: BorderRadius.circular(4),
                                border: Border.all(color: c.borderStrong),
                              ),
                              child: Text(
                                resRow.esLoteMixto
                                    ? (cancelledCount > 0 ? 'MIXTO • $activeCount/$count' : 'LOTE MIXTO • $count')
                                    : (cancelledCount > 0 ? 'LOTE • $activeCount/$count activas' : 'LOTE • $count OS'),
                                style: TextStyle(color: c.textPrimary, fontSize: 9.5, fontWeight: FontWeight.w700),
                              ),
                            ),
                            if (rangoRow.isNotEmpty) ...[
                              const SizedBox(width: 6),
                              Expanded(
                                child: Text(
                                  rangoRow,
                                  style: TextStyle(fontSize: 10.5, fontWeight: FontWeight.w700, color: c.textPrimary),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                            ],
                          ],
                        ),
                      );
                    }),
                    SizedBox(
                      width: 85,
                      child: Text(
                        (first['fecha'] as String? ?? '').split('T').first,
                        style: TextStyle(fontSize: 11, color: c.textPrimary),
                      ),
                    ),
                    Expanded(
                      flex: 3,
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(minWidth: 160),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          mainAxisAlignment: MainAxisAlignment.center,
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              first['cliente'] ?? '—',
                              style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.bold, color: c.textPrimary),
                              maxLines: 1,
                              softWrap: false,
                              overflow: TextOverflow.ellipsis,
                            ),
                            if (tecnicoNombre.isNotEmpty)
                              Padding(
                                padding: const EdgeInsets.only(top: 2.0),
                                child: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Icon(Icons.person_outline, size: 13, color: c.textSecondary),
                                    const SizedBox(width: 3),
                                    Flexible(
                                      child: Text(
                                        'Técnico: $tecnicoNombre',
                                        style: TextStyle(fontSize: 10.5, color: c.textSecondary, fontWeight: FontWeight.w500),
                                        overflow: TextOverflow.ellipsis,
                                        maxLines: 1,
                                      ),
                                    ),
                                  ],
                                ),
                              )
                            else
                              Padding(
                                padding: const EdgeInsets.only(top: 2.0),
                                child: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Icon(Icons.person_outline, size: 12, color: c.textTertiary),
                                    const SizedBox(width: 3),
                                    Text(
                                      'Sin técnico asignado',
                                      style: TextStyle(fontSize: 9.5, color: c.textTertiary),
                                    ),
                                  ],
                                ),
                              ),
                            Padding(
                              padding: const EdgeInsets.only(top: 6.0),
                              child: SizedBox(
                                width: 200,
                                child: PesaBatchProgressBar(
                                  completed: doneCount,
                                  total: count,
                                  cancelled: cancelledCount,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    SizedBox(width: 135, child: Align(alignment: Alignment.centerLeft, child: TipoServicioBadge(os: first))),
                    SizedBox(width: 80, child: Text('Lote', style: TextStyle(fontSize: 11, color: c.textPrimary))),
                    SizedBox(width: 95, child: Text('Lote', style: TextStyle(fontSize: 11, color: c.brandAccent))),
                    const SizedBox(width: 85),
                  ],
                ),

                // ── Bloque 2: Divisor ligero ──
                const SizedBox(height: 6),
                Divider(height: 1, thickness: 0.5, color: c.border),
                const SizedBox(height: 6),

                // ── Bloque 3: Barra de Acciones del Lote ──
                Padding(
                  padding: const EdgeInsets.only(top: 6.0, bottom: 4.0, right: 8.0),
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.layers_outlined, size: 14, color: c.textSecondary),
                          const SizedBox(width: 5),
                          Text(
                            '$count órdenes en este lote • Toca para ${_expanded ? "contraer" : "expandir"}',
                            style: TextStyle(fontSize: 11, color: c.textSecondary, fontWeight: FontWeight.w500),
                          ),
                        ],
                      ),
                      Builder(
                        builder: (context) {
                          final item = widget.group;
                          final String estLote = estadoCorreoLote(widget.group.items);
                          final bool loteEnviado = estLote == 'enviado';
                          final bool loteEnCola = estLote == 'cola';
                          final st = context.findAncestorStateOfType<_OsListScreenState>();
                          final bool enviando = st != null && st._estaEnviandoEmail;
                          return SizedBox(
                            height: 29,
                            child: ElevatedButton.icon(
                              style: ElevatedButton.styleFrom(
                                backgroundColor: enviando ? c.surfaceMuted : (c.isDark ? c.surfaceElevated : c.surface),
                                foregroundColor: enviando ? c.textTertiary : c.textPrimary,
                                side: BorderSide(color: c.borderStrong),
                                elevation: 0,
                                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                                minimumSize: const Size(0, 29),
                                visualDensity: VisualDensity.compact,
                                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                              ),
                              icon: Icon(enviando ? Icons.hourglass_top_rounded : (loteEnviado ? Icons.mark_email_read : (loteEnCola ? Icons.schedule_send : Icons.mail_outline)), size: 14),
                              label: Text(
                                enviando
                                    ? "Enviando..."
                                    : (loteEnviado ? "Reenviar Lote" : (loteEnCola ? "Lote en cola (Offline)" : "Finalizar y Enviar Lote")),
                                style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                              ),
                              onPressed: enviando ? null : () {
                                if (widget.onEnviarLote != null) {
                                  widget.onEnviarLote!();
                                  return;
                                }
                                if (st != null) {
                                  st._procesarEnvioCorreo(item: item, esLote: true);
                                } else {
                                  ScaffoldMessenger.maybeOf(context)?.showSnackBar(
                                    const SnackBar(content: Text('No se pudo abrir el envío del lote. Recarga el tablero e intenta de nuevo.')),
                                  );
                                }
                              },
                            ),
                          );
                        },
                      ),
                    ],
                  ),
                ),
                Builder(
                  builder: (context) {
                    final infoLote = formatearInfoEnvioCorreoLote(widget.group.items);
                    if (infoLote.isEmpty) return const SizedBox.shrink();
                    return buildEmailAuditBanner(
                      infoLote,
                      margin: const EdgeInsets.only(top: 4.0, bottom: 4.0, right: 8.0),
                    );
                  },
                ),
              ],
            ),
          ),
        ),
        if (_expanded)
          for (int i = 0; i < widget.group.items.length; i++)
            _OsRow(
              os: widget.group.items[i],
              index: i,
              hideTecnico: widget.hideTecnico,
              onCaptura: () => widget.onCaptura(widget.group.items[i]),
              onAbrirPdf: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._abrirPdf(ctx, os),
              onDescargarPdf: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._descargarPdfConNomenclatura(ctx, os),
              onRehacer: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._mostrarDialogoRehacerToma(ctx, os),
              onEliminarDatos: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._mostrarDialogoEliminarDatosDesdeCero(ctx, os),
              onSubirPdfManual: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._subirPdfManual(ctx, os),
              onEmail: (ctx, os) => (context.findAncestorStateOfType<_OsListScreenState>())?._manejarEnvioCorreoOrden(os),
              indent: true,
            ),
      ],
    );
  }
}

// ─── Shared Helpers ─────────────────────────────────────────────────────────
class TipoServicioBadge extends StatelessWidget {
  final Map<String, dynamic> os;
  const TipoServicioBadge({super.key, required this.os});

  static int? _int(dynamic v) => v is int ? v : int.tryParse(v?.toString() ?? '');

  static String? _nombre(Map<String, dynamic> os) {
    for (final k in const ['tipo_servicio', 'tipo_servicio_nombre', 'tipo']) {
      final v = os[k]?.toString().trim() ?? '';
      if (v.isNotEmpty) return v;
    }
    return null;
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final rules = getRules(
      id: _int(os['id_tipo_servicio']) ?? _int(os['tipo_servicio_id']),
      nombre: _nombre(os),
      folio: (os['folio_os'] ?? os['folio'])?.toString(),
    );
    final label = rules.etiquetaCorta;
    final Color fg = rules.sinTipo ? c.textSecondary : c.textPrimary;
    return Tooltip(
      message: rules.etiquetaLarga,
      child: _Badge(label: label, fg: fg, bg: c.surfaceMuted),
    );
  }
}

class _RegPillChip extends StatelessWidget {
  final String prefix;
  final String value;
  final Color? fg;
  final Color? bg;
  final Color? border;

  const _RegPillChip({
    required this.prefix,
    required this.value,
    this.fg,
    this.bg,
    this.border,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final bool hasPref = value.toUpperCase().startsWith(prefix.toUpperCase());
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1.5),
      decoration: BoxDecoration(
        color: bg ?? c.surfaceElevated,
        borderRadius: BorderRadius.circular(4),
        border: Border.all(color: border ?? c.borderStrong),
      ),
      child: Text(
        hasPref ? value : '$prefix: $value',
        style: TextStyle(
          fontSize: 10,
          fontWeight: FontWeight.w700,
          color: fg ?? c.textPrimary,
        ),
      ),
    );
  }
}

class _Badge extends StatelessWidget {
  final String label;
  final Color fg, bg;
  const _Badge({required this.label, required this.fg, required this.bg});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(4),
        border: Border.all(color: c.borderStrong),
      ),
      child: Text(
        label,
        style: TextStyle(fontSize: 10, color: fg, fontWeight: FontWeight.w600, height: 1.2),
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
      ),
    );
  }
}

class EmailStatusBadge extends StatelessWidget {
  final bool enviado;
  final bool enCola;
  final String correo;
  final VoidCallback onTap;

  const EmailStatusBadge({
    super.key,
    required this.enviado,
    this.enCola = false,
    required this.correo,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    if (enviado) {
      return InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(4),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
          decoration: BoxDecoration(
            color: c.surfaceMuted,
            borderRadius: BorderRadius.circular(4),
            border: Border.all(color: c.borderStrong),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.mark_email_read_outlined, size: 13, color: c.textPrimary),
              const SizedBox(width: 4),
              Text(
                'Enviado',
                style: TextStyle(
                  fontSize: 10.5,
                  fontWeight: FontWeight.w600,
                  color: c.textPrimary,
                ),
              ),
            ],
          ),
        ),
      );
    } else {
      return InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(4),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
          decoration: BoxDecoration(
            color: c.surfaceMuted,
            borderRadius: BorderRadius.circular(4),
            border: Border.all(color: c.borderStrong),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 5,
                height: 5,
                decoration: BoxDecoration(
                  color: c.dotRed,
                  shape: BoxShape.circle,
                ),
              ),
              const SizedBox(width: 5),
              Text(
                enCola ? 'En cola (Offline)' : 'Envío pendiente',
                style: TextStyle(
                  fontSize: 10.5,
                  fontWeight: FontWeight.w600,
                  color: c.textSecondary,
                ),
              ),
            ],
          ),
        ),
      );
    }
  }
}


class _EmptyState extends StatelessWidget {
  final VoidCallback onSync;
  const _EmptyState({required this.onSync});

  @override
  Widget build(BuildContext context) => PesaEmptyState(
        icon: Icons.assignment_outlined,
        title: 'No hay órdenes para este filtro',
        subtitle: 'Prueba cambiar el estado seleccionado o sincroniza para descargar órdenes del servidor.',
        actionLabel: 'Sincronizar ahora',
        onAction: onSync,
      );
}

class _OsGroup {
  final String loteKey;
  final List<Map<String, dynamic>> items;
  final bool isLote;
  const _OsGroup({
    required this.loteKey,
    required this.items,
    required this.isLote,
  });
}

// ── Estado visual del correo (✓ Enviado / ⏳ En cola (Offline) / ✉ Enviar) ──
/// 'enviado' | 'cola' | 'ninguno'
String estadoCorreoOs(Map<String, dynamic> o) {
  if (esCorreoEnviadoOrden(o)) return 'enviado';
  final st = (o['email_status'] ?? '').toString().trim().toLowerCase();
  if (st == 'cola' || st == 'pendiente') return 'cola';
  return 'ninguno';
}

/// Estado del lote considerando solo las órdenes listas (con PDF); si ninguna lo está, todas.
String estadoCorreoLote(List<Map<String, dynamic>> items) {
  final listas = items.where(_OsListScreenState.tieneDocumento).toList();
  final base = listas.isNotEmpty ? listas : items;
  if (base.isNotEmpty && base.every((o) => estadoCorreoOs(o) == 'enviado')) return 'enviado';
  if (base.any((o) => estadoCorreoOs(o) == 'cola')) return 'cola';
  return 'ninguno';
}
