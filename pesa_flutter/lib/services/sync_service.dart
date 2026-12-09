// lib/services/sync_service.dart — Motor Offline-First con detección automática de red
// v3.1.20+58: Sincronización diferencial ultra rápida con SharedPreferences como
//             caché de timestamp, catálogos 24h, PUSH concurrente y timeout garantizado.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:flutter/foundation.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite/sqflite.dart';
import 'package:http/http.dart' as http;
import 'api_service.dart';
import 'auth_service.dart';
import 'local_db_service.dart';
import 'firma_tecnico_service.dart';
import 'metrology_helper.dart';
export 'metrology_helper.dart' show formatearLineaCorreoOrden, extraerMetaCorreoOrden;
import '../utils/fechas_trazabilidad.dart';
import 'package:intl/intl.dart';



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

/// Evento global que dispara cuando el servidor responde 401 (sesión expirada).
/// El AppShell o el Router escuchan este stream para redirigir al Login.
/// IMPORTANTE: solo se emite desde login/refresh explícito, NO desde sync de fondo.
final sessionExpiredEvents = StreamController<void>.broadcast();

enum SyncState { idle, syncing, success, error, offline }

class SyncService extends ChangeNotifier {
  SyncState _state     = SyncState.idle;
  bool      isSyncing  = false;
  String    _message   = '';
  String?   _errorMessage;
  SyncErrorKind? _lastErrorKind;
  bool      _sessionExpired = false;
  int       _pending   = 0;
  DateTime? _lastSync;
  int       _clientesCount = 0;
  int       _sucursalesCount = 0;
  List<String> _syncWarnings = [];
  StreamSubscription? _connSub;
  Timer?    _syncWatchdog;  // [FIX-CUELGUE] Watchdog: libera el lock si sync excede 90s

  // Hooks opcionales para pruebas unitarias determinísticas sin plugins nativos
  final bool _testMode;
  final bool Function()? _testIsAuthenticated;
  final Future<bool> Function()? _testRestoreToken;
  final Future<bool> Function()? _testRefreshSession;
  final String? Function()? _testUserRole;
  final String? Function()? _testUsername;
  final Future<bool> Function()? _testPingServer;
  final Future<List<Map<String, dynamic>>> Function(String? updatedAfter)? _testPullOrders;
  final Future<Map<String, dynamic>?> Function()? _testPullCampoCatalogos;
  final Future<Map<String, dynamic>?> Function()? _testPullAdminCatalogos;
  final Future<void> Function()? _testPullEquipos;
  final Future<void> Function()? _testPullFirma;
  final Future<void> Function()? _testClearInvalidToken;

  String? get errorMessage => _errorMessage;
  SyncErrorKind? get lastErrorKind => _lastErrorKind;
  bool get isOffline => _state == SyncState.offline;
  bool get sessionExpired => _sessionExpired;
  int get syncedOrdersCount => _orders.length;
  int get syncedClientesCount => _clientesCount;
  int get syncedSucursalesCount => _sucursalesCount;
  List<String> get syncWarnings => List.unmodifiable(_syncWarnings);

  String get syncSummaryLabel {
    final hhmm = _lastSync != null ? DateFormat('HH:mm').format(_lastSync!.toLocal()) : null;
    final prefix = hhmm != null ? 'Última sincronización: $hhmm' : 'Caché local';
    return '$prefix (${_orders.length} órdenes · $_clientesCount clientes · $_sucursalesCount direcciones)';
  }

  // ── Aviso de correos despachados desde la cola offline ──
  int _correosDespachadosSeq = 0;
  int _ultimosCorreosDespachados = 0;
  int get correosDespachadosSeq => _correosDespachadosSeq;
  int get ultimosCorreosDespachados => _ultimosCorreosDespachados;

  // ── Cerrojo estático en memoria contra envíos de correo duplicados ──
  static bool _procesandoColaEmail = false;
  static bool get isSyncingEmail => _procesandoColaEmail;

  /// Exposición pública para despachar la cola offline manualmente o desde listeners
  Future<int> procesarColaCorreosPendientes() async {
    return await _pushEmailsPendientes();
  }

  SyncService({bool autoStartMonitor = true})
      : _testMode = false,
        _testIsAuthenticated = null,
        _testRestoreToken = null,
        _testRefreshSession = null,
        _testUserRole = null,
        _testUsername = null,
        _testPingServer = null,
        _testPullOrders = null,
        _testPullCampoCatalogos = null,
        _testPullAdminCatalogos = null,
        _testPullEquipos = null,
        _testPullFirma = null,
        _testClearInvalidToken = null {
    if (autoStartMonitor) {
      startNetworkMonitor();
    }
  }

  @visibleForTesting
  SyncService.forTest({
    bool Function()? isAuthenticated,
    Future<bool> Function()? restoreToken,
    Future<bool> Function()? refreshSession,
    String? Function()? userRole,
    String? Function()? username,
    Future<bool> Function()? pingServer,
    Future<List<Map<String, dynamic>>> Function(String? updatedAfter)? pullOrders,
    Future<Map<String, dynamic>?> Function()? pullCampoCatalogos,
    Future<Map<String, dynamic>?> Function()? pullAdminCatalogos,
    Future<void> Function()? pullEquipos,
    Future<void> Function()? pullFirma,
    Future<void> Function()? clearInvalidToken,
    List<Map<String, dynamic>> initialOrders = const [],
    int initialClientesCount = 0,
    int initialSucursalesCount = 0,
  })  : _testMode = true,
        _testIsAuthenticated = isAuthenticated,
        _testRestoreToken = restoreToken,
        _testRefreshSession = refreshSession,
        _testUserRole = userRole,
        _testUsername = username,
        _testPingServer = pingServer,
        _testPullOrders = pullOrders,
        _testPullCampoCatalogos = pullCampoCatalogos,
        _testPullAdminCatalogos = pullAdminCatalogos,
        _testPullEquipos = pullEquipos,
        _testPullFirma = pullFirma,
        _testClearInvalidToken = clearInvalidToken {
    _orders = List<Map<String, dynamic>>.from(initialOrders);
    _clientesCount = initialClientesCount;
    _sucursalesCount = initialSucursalesCount;
  }

  /// Limpia todo estado en memoria al cambiar o cerrar sesión de usuario.
  void resetForUserSwitch() {
    _syncWatchdog?.cancel();
    _syncWatchdog = null;
    isSyncing = false;
    _orders = [];
    _kpiTotal = 0;
    _kpiProceso = 0;
    _kpiCerrado = 0;
    _kpiFisico = 0;
    _pending = 0;
    _clientesCount = 0;
    _sucursalesCount = 0;
    _lastSync = null;
    _state = SyncState.idle;
    _message = '';
    _errorMessage = null;
    _lastErrorKind = null;
    _sessionExpired = false;
    _syncWarnings = [];
    notifyListeners();
  }

  List<Map<String, dynamic>> _orders = [];
  List<Map<String, dynamic>> get orders => _orders;

  // ── Contadores reactivos del Dashboard ───────────────────────────────────
  int _kpiTotal   = 0;
  int _kpiProceso = 0;
  int _kpiCerrado = 0;
  int _kpiFisico  = 0;

  int get kpiTotal   => _kpiTotal;
  int get kpiProceso => _kpiProceso;
  int get kpiCerrado => _kpiCerrado;
  int get kpiFisico  => _kpiFisico;

  /// Alias de conveniencia para sincronizar todo
  Future<void> sincronizarTodo() => performSync();

  /// Recarga incondicionalmente las órdenes desde SQLite hacia la memoria del servicio y actualiza contadores
  Future<void> cargarOrdenes() async {
    try {
      final db = LocalDbService.instance;
      final usuario = AuthService.usuarioActual;
      final userRole = (usuario?.rol ?? ApiService.instance.userRole ?? '').toLowerCase();
      final isTecnicoUser = (usuario != null && (usuario.rol.toUpperCase() == "TECNICO" || usuario.isTecnico)) ||
          (userRole.contains('tec') || userRole.contains('serv') || userRole.contains('oper'));
      final idTecnico = usuario?.id ?? ApiService.instance.lastIdTecnico;
      final currentNombre = usuario?.nombre ?? ApiService.instance.lastNombre;
      final isAdmin = !isTecnicoUser && (userRole.contains('admin') || userRole.contains('logist') || userRole.contains('recep') || (usuario?.username.toLowerCase() == 'ivancolin1207'));

      var localDbOrders = (isAdmin || !isTecnicoUser)
          ? await db.getAllOs()
          : await db.getOsForTecnico(
              nombreTecnico: currentNombre,
              idTecnico: idTecnico,
            );

      if (localDbOrders.isEmpty && isTecnicoUser && !isAdmin) {
        final all = await db.getAllOs();
        if (all.isNotEmpty) {
          final userNorm = normalizarTexto(currentNombre ?? '');
          localDbOrders = all.where((o) {
            final oId = int.tryParse(o['id_tecnico']?.toString() ?? '');
            final recabaId = int.tryParse(o['tecnico_recaba_firma_id']?.toString() ?? '');
            final recabaNorm = normalizarTexto(o['tecnico_recaba_firma_nombre']?.toString() ?? '');
            if (idTecnico != null && idTecnico > 0 && recabaId != null && recabaId > 0 && recabaId == idTecnico) return true;
            if (userNorm.isNotEmpty && recabaNorm.isNotEmpty && (recabaNorm == userNorm || recabaNorm.contains(userNorm) || userNorm.contains(recabaNorm))) return true;
            if (oId != null && oId > 0 && idTecnico != null && idTecnico > 0 && oId == idTecnico) return true;
            final bool esMiOrden = normalizarTexto(o['tecnico']?.toString() ?? '') == userNorm ||
                                   normalizarTexto(o['tecnico_nombre']?.toString() ?? '') == userNorm;
            if (esMiOrden) return true;
            final t = normalizarTexto(o['tecnico']?.toString() ?? o['tecnico_nombre']?.toString() ?? '');
            if (t.isNotEmpty && userNorm.isNotEmpty) {
              return t == userNorm || t.contains(userNorm) || userNorm.contains(t);
            }
            return false;
          }).toList();
        }
      }

      setOrdersFromPull(localDbOrders);
      _clientesCount = await db.getConteoCatalogoClientes();
      _sucursalesCount = await db.getConteoCatalogoSucursales();
      debugPrint('[Sync] Dashboard recargado incondicionalmente desde SQLite: ${localDbOrders.length} OS, $_clientesCount clientes, $_sucursalesCount direcciones');
      notifyListeners();
    } catch (e) {
      debugPrint('[Sync cargarOrdenes] Error: $e');
    }
  }

  /// Resguardo de base local: si la red falla o retorna error,
  /// muestra de inmediato los datos locales de SQLite para que nunca quede en ceros.
  Future<void> _fallbackCargarLocal() => cargarOrdenes();

  /// Asigna directamente la lista de órdenes recibidas en memoria
  /// y actualiza de inmediato las variables reactivas de los contadores.
  void setOrdersFromPull(List<Map<String, dynamic>> osList) {
    _orders = osList.map((m) => Map<String, dynamic>.from(m)).toList();
    _updateCounters(_orders);
    notifyListeners();
  }

  /// Actualiza en memoria los datos de una orden específica de forma reactiva
  void updateLocalOrder(String folio, Map<String, dynamic> updates) {
    final folioTrim = folio.trim();
    final idx = _orders.indexWhere((o) =>
        (o['folio_os']?.toString().trim() == folioTrim) ||
        (o['folio']?.toString().trim() == folioTrim));
    if (idx >= 0) {
      _orders[idx] = {..._orders[idx], ...updates};
      _updateCounters(_orders);
      notifyListeners();
    }
  }

  void _updateCounters(List<Map<String, dynamic>> list) {
    _kpiTotal = list.length;
    int proceso = 0;
    int cerrado = 0;
    int fisico  = 0;

    final db = LocalDbService.instance;

    for (final o in list) {
      final estado = (o['estado'] as String? ?? '').trim().toUpperCase();
      final estatus = (o['estatus'] as String? ?? '').trim().toUpperCase();
      final modalidad = (o['modalidad'] as String? ?? '').trim().toUpperCase();
      final pdfPath = (o['pdf_path_local'] as String? ?? '').trim();
      final folio = (o['folio_os'] as String? ?? o['folio'] as String? ?? '').trim();

      final bool hasLocalPdf = (pdfPath.isNotEmpty && File(pdfPath).existsSync()) ||
          db.checkPdfExistsOnDiskSync(folio, pdfPath);

      final isCerrada = estado == 'CERRADA' ||
          estado == 'CERRADO' ||
          estado == 'COMPLETADA' ||
          estado == 'COMPLETADA_DIGITAL' ||
          estado == 'COMPLETADA_FISICA' ||
          estado == 'FIRMADA' ||
          estatus == 'CERRADO' ||
          estatus == 'CERRADA' ||
          estatus == 'COMPLETADA' ||
          hasLocalPdf;

      final isCancelada = estado == 'CANCELADA' || estado == 'CANCELADO' || estatus == 'CANCELADA' || estatus == 'CANCELADO';

      if (isCerrada) {
        cerrado++;
      } else if (!isCancelada) {
        proceso++;
      }

      if (modalidad.contains('FISIC') || modalidad.contains('FÍSIC')) {
        fisico++;
      }
    }

    _kpiProceso = proceso;
    _kpiCerrado = cerrado;
    _kpiFisico  = fisico;
  }

  SyncState get state         => _state;
  String    get message       => _message;
  String    get statusMessage => _message;
  int       get pending       => _pending;
  DateTime? get lastSync => _lastSync;

  // ── Iniciar monitor de red ────────────────────────────────────────────────

  void startNetworkMonitor() {
    _connSub?.cancel();
    _connSub = Connectivity().onConnectivityChanged.listen((results) {
      final online = results.any((r) => r != ConnectivityResult.none);
      if (online &&
          _state != SyncState.syncing &&
          !isSyncing &&
          (ApiService.instance.isAuthenticated || AuthService.usuarioActual != null)) {
        debugPrint('[Sync] 🌐 Red detectada activa (Wi-Fi/Datos móviles) — sincronizando automáticamente en segundo plano');
        sincronizarTodo();
      } else if (!online) {
        _setState(SyncState.offline, 'Sin conexión a la red');
      }
    });
    // Verificar estado inicial solo si ya existe sesión cargada
    _checkAndSync();
  }

  void stopNetworkMonitor() {
    _connSub?.cancel();
    _connSub = null;
  }

  Future<void> _checkAndSync() async {
    if (!ApiService.instance.isAuthenticated && AuthService.usuarioActual == null) {
      return;
    }
    final results = await Connectivity().checkConnectivity();
    final online  = results.any((r) => r != ConnectivityResult.none);
    if (online) await performSync();
  }

  // ── Ciclo de sincronización completo ──────────────────────────────────────

  /// Fuerza el reseteo del estado si quedó trabado en "Sincronizando..."
  void forceResetSync() {
    debugPrint('[Sync] forceResetSync() llamado manualmente — liberando lock');
    _syncWatchdog?.cancel();
      isSyncing = false;
    _syncWatchdog = null;
    _state = SyncState.idle;
    _message = 'Listo';
    notifyListeners();
  }

  /// Descarga el repositorio de calibraciones concluidas (todos los técnicos)
  /// a la tabla local `calibraciones_consulta`. Solo lectura; errores ignorados.
  Future<void> _refrescarRepositorioCalibraciones() async {
    try {
      final rows = await ApiService.instance
          .getCalibracionesConsulta()
          .timeout(const Duration(seconds: 10));
      await LocalDbService.instance.guardarCalibracionesConsulta(rows);
      debugPrint('[Sync CALIB] Repositorio de calibraciones: ${rows.length} órdenes en caché');
    } catch (e) {
      debugPrint('[Sync CALIB] Refresco de repositorio ignorado: $e');
    }
  }

  /// Forzar reenvío de órdenes cerradas:
  /// cambia en SQLite sync_status = 'PENDIENTE', needs_push = 1 para todas las órdenes que tengan
  /// estatus = 'Cerrado' y reejecuta el PUSH hacia PostgreSQL para que lo que esté atorado en la tablet
  /// se suba forzosamente.
  Future<int> forzarReenvioOrdenesCerradas() async {
    final count = await LocalDbService.instance.forzarReenvioOrdenesCerradas();
    debugPrint('[Sync] 🚀 Reenvío forzado de $count órdenes cerradas iniciado...');
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('last_sync_timestamp');
      await LocalDbService.instance.resetLastSyncTime();
    } catch (_) {}
    await performSync(forceFull: true);
    return count;
  }

  /// Resincronización completa (PULL total):
  /// Elimina last_sync_timestamp y descarga todas las órdenes del servidor.
  Future<void> resincronizacionCompleta() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('last_sync_timestamp');
      await LocalDbService.instance.resetLastSyncTime();
    } catch (_) {}
    await performSync(forceFull: true);
  }

  Future<void> performSync({bool forceFull = false}) async {
    // ═══════════════════════════════════════════════════════════════════════
    //  GUARD: un solo sync activo a la vez; el watchdog libera si se cuelga.
    // ═══════════════════════════════════════════════════════════════════════
    if (_state == SyncState.syncing || isSyncing) {
      debugPrint('[Sync] Ya en curso — ignorando solicitud duplicada');
      return;
    }

    if (forceFull && !_testMode) {
      try {
        final prefs = await SharedPreferences.getInstance();
        await prefs.remove('last_sync_timestamp');
        await LocalDbService.instance.resetLastSyncTime();
      } catch (_) {}
    }

    // Marcar estado Y bandera de forma atómica ANTES de cualquier await
    _state = SyncState.syncing;
    _message = 'Sincronizando...';
    _errorMessage = null;
    _lastErrorKind = null;
    _sessionExpired = false;
    isSyncing = true;
    notifyListeners();

    // Watchdog de 90s — tolera cold-start de Render sin cortar descargas legítimas
    _syncWatchdog?.cancel();
    _syncWatchdog = Timer(const Duration(seconds: 90), () {
      if (_state == SyncState.syncing || isSyncing) {
        debugPrint('[Sync] ⚠️ WATCHDOG 90s: forzando liberación del lock');
        _state = SyncState.offline;
        _lastErrorKind = SyncErrorKind.networkOffline;
        _message = 'Tiempo agotado (90s). Toca para reintentar.';
        isSyncing = false;
        notifyListeners();
      }
    });

    try {
      // ── Fase 0: Despertar servidor (Cold Start Render) ────────────────────
      try {
        _message = 'Despertando servidor...';
        notifyListeners();
        final pingFn = _testPingServer ?? ApiService.instance.pingServer;
        await pingFn().timeout(const Duration(seconds: 3), onTimeout: () => false);
      } catch (_) {
        debugPrint('[Sync] pingServer ignorado — continuando');
      }

      final isAuthFn = _testIsAuthenticated;
      bool hasAuthNow() => isAuthFn != null
          ? isAuthFn()
          : ApiService.instance.isAuthenticated;

      // ── Fase 0.5: Autenticación (SharedPreferences -> SecureStorage -> Refresh) ─
      if (!hasAuthNow()) {
        _message = 'Obteniendo sesión...';
        notifyListeners();

        bool tokenLoaded = false;
        try {
          final restoreFn = _testRestoreToken;
          if (restoreFn != null) {
            tokenLoaded = await restoreFn();
          } else if (!_testMode) {
            tokenLoaded = await ApiService.instance
                .restoreTokenFromStorage()
                .timeout(const Duration(seconds: 5), onTimeout: () => false);
          }
          if (tokenLoaded) {
            debugPrint('[SYNC] Token restaurado desde almacenamiento persistente');
          }
        } catch (e) {
          debugPrint('[SYNC] Error restaurando token de storage: $e');
        }

        if (!tokenLoaded && !hasAuthNow()) {
          try {
            final refreshFn = _testRefreshSession ?? _renovarSesionSilenciosa;
            await refreshFn().timeout(const Duration(seconds: 25), onTimeout: () => false);
          } catch (e) {
            debugPrint('[SYNC] Error en _renovarSesionSilenciosa inicial: $e');
          }
        }

        if (!hasAuthNow()) {
          if (!_testMode) await _fallbackCargarLocal();
          final authKind = _testMode
              ? SyncErrorKind.unauthorized
              : ApiService.instance.lastAuthErrorKind;
          if (authKind == SyncErrorKind.unauthorized) {
            final clearFn = _testClearInvalidToken;
            await (clearFn != null
                ? clearFn()
                : ApiService.instance.clearInvalidToken());
            _state = SyncState.error;
            _lastErrorKind = SyncErrorKind.unauthorized;
            _sessionExpired = true;
            _errorMessage = 'Sesión expirada (HTTP 401). Inicia sesión nuevamente.';
            _message = _errorMessage!;
            sessionExpiredEvents.add(null);
          } else if (authKind == SyncErrorKind.serverError) {
            _state = SyncState.error;
            _lastErrorKind = SyncErrorKind.serverError;
            _sessionExpired = false;
            _errorMessage = 'Error del servidor al autenticar. Toca Reintentar.';
            _message = _errorMessage!;
          } else {
            _state = SyncState.offline;
            _lastErrorKind = SyncErrorKind.networkOffline;
            _sessionExpired = false;
            _errorMessage = null;
            _message = 'Sin conexión a la red — modo local activo';
          }
          return; // el finally liberará isSyncing
        }
      }

      // ── Fase 1: PUSH — cada sub-operación aislada con timeout propio ──────
      if (!_testMode) {
        _message = 'Subiendo cambios locales...';
        notifyListeners();

        try {
          final prefsRec = await SharedPreferences.getInstance();
          if (!(prefsRec.getBool('reconcile_estatus_v73_done') ?? false)) {
            final n = await LocalDbService.instance.marcarCerradasParaReenvio(dias: 30);
            await prefsRec.setBool('reconcile_estatus_v73_done', true);
            debugPrint('[Sync] ♻️ Reconciliación v73: $n órdenes cerradas re-encoladas para PUSH');
          }
        } catch (e) {
          debugPrint('[Sync] Reconciliación v73 ignorada: $e');
        }

        try {
          final parcialesOk = await _pushInstrumentosParcialesPendientes()
              .timeout(const Duration(seconds: 15), onTimeout: () => 0);
          if (parcialesOk > 0) {
            debugPrint('[Sync PUSH Parcial] $parcialesOk actualizaciones de instrumento enviadas');
          }
        } catch (e) {
          debugPrint('[Sync PUSH Parcial] Error ignorado: $e');
        }

        try {
          final pushed = await _pushPendientes()
              .timeout(const Duration(seconds: 25), onTimeout: () => 0);
          debugPrint('[Sync PUSH] $pushed OS subidas');
        } catch (e) {
          debugPrint('[Sync PUSH pendientes] Error ignorado: $e');
        }

        try {
          final rehacerOk = await _pushRehacerPendientes()
              .timeout(const Duration(seconds: 12), onTimeout: () => 0);
          if (rehacerOk > 0) debugPrint('[Sync PUSH REHACER] $rehacerOk reaperturas propagadas al servidor');
        } catch (e) {
          debugPrint('[Sync PUSH REHACER] Error ignorado: $e');
        }

        try {
          final resets = await _pushResetsPendientes()
              .timeout(const Duration(seconds: 10), onTimeout: () => 0);
          if (resets > 0) debugPrint('[Sync PUSH RESET] $resets resets propagados al servidor');
        } catch (e) {
          debugPrint('[Sync PUSH RESET] Error ignorado: $e');
        }

        try {
          final canc = await _pushCancelacionesPendientes()
              .timeout(const Duration(seconds: 12), onTimeout: () => 0);
          if (canc > 0) debugPrint('[Sync PUSH CANCELAR] $canc cancelaciones/reactivaciones sincronizadas');
        } catch (e) {
          debugPrint('[Sync PUSH CANCELAR] Error ignorado: $e');
        }

        try {
          final pfPushed = await _pushPendienteFirmaPendientes()
              .timeout(const Duration(seconds: 20), onTimeout: () => 0);
          if (pfPushed > 0) debugPrint('[Sync PUSH PENDIENTE_FIRMA] $pfPushed órdenes pendientes de firma subidas');
        } catch (e) {
          debugPrint('[Sync PUSH PENDIENTE_FIRMA] Error ignorado: $e');
        }

        try {
          final pdfsPushed = await _subirPdfsPendientes()
              .timeout(const Duration(seconds: 90), onTimeout: () => 0);
          debugPrint('[Sync PUSH PDF] $pdfsPushed PDFs subidos');
        } catch (e) {
          debugPrint('[Sync PUSH PDF] Error ignorado: $e');
        }

        try {
          final emailsPushed = await _pushEmailsPendientes()
              .timeout(const Duration(seconds: 180), onTimeout: () => 0);
          if (emailsPushed > 0) {
            debugPrint('[Sync PUSH Email] $emailsPushed correos despachados');
            _ultimosCorreosDespachados = emailsPushed;
            _correosDespachadosSeq++;
            notifyListeners();
          }
        } catch (e) {
          debugPrint('[Sync PUSH Email] Error ignorado: $e');
        }
      }

      bool catalogStale = forceFull;
      String? updatedAfter;
      final usuarioSync = AuthService.usuarioActual;
      final currentUsername = (_testUsername?.call() ?? usuarioSync?.username ?? '').trim().toLowerCase();
      final rolSync = (_testUserRole?.call() ?? usuarioSync?.rol ?? ApiService.instance.userRole ?? '').trim().toLowerCase();
      final bool esRolGlobal = UsuarioActual.esRolAdmin(rolSync, currentUsername) ||
          rolSync.contains('logist') ||
          rolSync.contains('recep');
      final bool isTecnicoRole = !esRolGlobal;

      if (!_testMode) {
        final lastCatSync = await LocalDbService.instance.getLastCatalogSyncTime();
        catalogStale = forceFull ||
            lastCatSync == null ||
            DateTime.now().toUtc().difference(lastCatSync).inHours >= 24;

        if (catalogStale) {
          try {
            await _pushMarcasModelos()
                .timeout(const Duration(seconds: 8), onTimeout: () {});
          } catch (e) {
            debugPrint('[Sync PUSH Marcas/Modelos] Error ignorado: $e');
          }
        } else {
          debugPrint('[Sync] Catálogos frescos (< 24h) — skip PUSH marcas/modelos');
        }

        try {
          await _pushFirmasPendientes()
              .timeout(const Duration(seconds: 10), onTimeout: () {});
        } catch (e) {
          debugPrint('[Sync PUSH Firmas] Error ignorado: $e');
        }

        final db = await LocalDbService.instance.database;
        final prefs = await SharedPreferences.getInstance();

        int conteoLocal = 0;
        try {
          conteoLocal = Sqflite.firstIntValue(
            await db.rawQuery('SELECT COUNT(*) FROM ordenes')
          ) ?? 0;
        } catch (_) {
          conteoLocal = Sqflite.firstIntValue(
            await db.rawQuery('SELECT COUNT(*) FROM ordenes_servicio')
          ) ?? 0;
        }

        if (conteoLocal > 0) {
          updatedAfter = prefs.getString('last_sync_timestamp');
          await LocalDbService.instance.parchearTiposServicioConocidos();
          final sinTipo = await LocalDbService.instance.contarSinTipoServicio();
          if (sinTipo > 0) {
            debugPrint('[SYNC] $sinTipo OS sin tipo_servicio → PULL completo');
            updatedAfter = null;
            await prefs.remove('last_sync_timestamp');
          }
        } else {
          debugPrint('[SYNC] Base local vacía (0 registros). Forzando PULL completo sin updated_after.');
          await prefs.remove('last_sync_timestamp');
          await LocalDbService.instance.resetLastSyncTime();
          updatedAfter = null;
        }

        final prevSyncUser = prefs.getString('last_sync_user') ?? '';
        if (forceFull ||
            (currentUsername.isNotEmpty && prevSyncUser != currentUsername) ||
            (esRolGlobal && conteoLocal < 20)) {
          updatedAfter = null;
          await prefs.remove('last_sync_timestamp');
        }
      } else {
        catalogStale = true;
      }

      _message = 'Descargando órdenes y catálogos...';
      notifyListeners();

      final moduleWarnings = <String>[];
      int pullCount = 0;
      bool ordersOnlineOk = false;
      bool catalogOnlineOk = false;
      bool unauthorizedFailure = false;
      Object? ordersFailure;
      Object? catalogFailure;

      // ── Módulo 2.1: Órdenes de Servicio (bloque independiente) ────────────
      try {
        if (_testMode) {
          final fetched = await (_testPullOrders?.call(updatedAfter) ?? Future.value(const <Map<String, dynamic>>[]))
              .timeout(const Duration(seconds: 40));
          setOrdersFromPull(fetched);
          pullCount = fetched.length;
        } else {
          pullCount = await _pullNuevos(updatedAfter: updatedAfter)
              .timeout(const Duration(seconds: 40));
          if (currentUsername.isNotEmpty) {
            final prefs = await SharedPreferences.getInstance();
            await prefs.setString('last_sync_user', currentUsername);
          }
        }
        ordersOnlineOk = true;
      } catch (e) {
        final kind = classifySyncError(e);
        if (kind == SyncErrorKind.unauthorized) {
          final refreshFn = _testRefreshSession ?? _renovarSesionSilenciosa;
          final refreshed = await refreshFn()
              .timeout(const Duration(seconds: 25), onTimeout: () => false);
          if (refreshed) {
            try {
              if (_testMode) {
                final fetched = await (_testPullOrders?.call(updatedAfter) ?? Future.value(const <Map<String, dynamic>>[]))
                    .timeout(const Duration(seconds: 35));
                setOrdersFromPull(fetched);
                pullCount = fetched.length;
              } else {
                pullCount = await _pullNuevos(updatedAfter: updatedAfter)
                    .timeout(const Duration(seconds: 35));
              }
              ordersOnlineOk = true;
            } catch (eRetry) {
              if (classifySyncError(eRetry) == SyncErrorKind.unauthorized) {
                unauthorizedFailure = true;
              }
              ordersFailure = eRetry;
            }
          } else {
            unauthorizedFailure = true;
            ordersFailure = e;
          }
        } else if (kind == SyncErrorKind.forbidden) {
          debugPrint('[Sync órdenes] HTTP 403 ignorado: $e');
        } else {
          ordersFailure = e;
          moduleWarnings.add(_formatoWarningModulo('órdenes', e, kind));
          if (!_testMode) await _fallbackCargarLocal();
        }
      }

      // ── Módulo 2.2: Catálogos por rol (TECNICO -> /catalogos/campo; ADMIN -> /admin/catalogos) ─
      try {
        int existingCliCount = _clientesCount;
        int existingSucCount = _sucursalesCount;
        if (!_testMode) {
          existingCliCount = await LocalDbService.instance.getConteoCatalogoClientes();
          existingSucCount = await LocalDbService.instance.getConteoCatalogoSucursales();
        }
        final bool requiereCat = forceFull ||
            catalogStale ||
            existingCliCount == 0 ||
            existingSucCount == 0 ||
            esRolGlobal;

        if (requiereCat) {
          Map<String, dynamic>? catData;
          if (_testMode) {
            catData = isTecnicoRole
                ? await (_testPullCampoCatalogos?.call() ?? Future.value(null))
                : await (_testPullAdminCatalogos?.call() ?? Future.value(null));
          } else {
            catData = isTecnicoRole
                ? await ApiService.instance.getCampoCatalogos().timeout(const Duration(seconds: 35))
                : await ApiService.instance.getAdminCatalogos().timeout(const Duration(seconds: 35));
          }

          if (catData != null && catData.isNotEmpty) {
            final cliList = (catData['clientes'] as List?) ?? const [];
            final sucList = (catData['sucursales'] as List?) ?? (catData['direcciones'] as List?) ?? const [];
            if (!_testMode) {
              await LocalDbService.instance.guardarCatalogosAdmin(catData);
              await LocalDbService.instance.setLastCatalogSyncTime(DateTime.now().toUtc());
              _clientesCount = await LocalDbService.instance.getConteoCatalogoClientes();
              _sucursalesCount = await LocalDbService.instance.getConteoCatalogoSucursales();
            } else {
              _clientesCount = cliList.length;
              _sucursalesCount = sucList.length;
            }
            catalogOnlineOk = true;
          } else if (ApiService.instance.lastCatalogError != null && !isTecnicoRole) {
            moduleWarnings.add('Sync clientes: ${ApiService.instance.lastCatalogError}');
          }
        } else {
          _clientesCount = existingCliCount;
          _sucursalesCount = existingSucCount;
          catalogOnlineOk = true;
        }
      } catch (e) {
        final kind = classifySyncError(e);
        if (kind == SyncErrorKind.unauthorized) {
          final refreshFn = _testRefreshSession ?? _renovarSesionSilenciosa;
          final refreshed = await refreshFn()
              .timeout(const Duration(seconds: 25), onTimeout: () => false);
          if (!refreshed) {
            unauthorizedFailure = true;
          }
          catalogFailure = e;
        } else if (kind == SyncErrorKind.forbidden) {
          // Un 403 en un sub-catálogo nunca debe marcar sin conexión ni cancelar el sync principal
          debugPrint('[Sync clientes] HTTP 403 omitido sin marcar offline: $e');
        } else {
          catalogFailure = e;
          moduleWarnings.add(_formatoWarningModulo('clientes', e, kind));
        }
      }

      // ── Módulo 2.2b: Expediente Maestro de Básculas y Celdas (aislado) ────
      if (catalogStale || forceFull) {
        try {
          if (_testMode) {
            await (_testPullEquipos?.call() ?? Future.value())
                .timeout(const Duration(seconds: 22));
          } else {
            await _pullEquiposCliente().timeout(const Duration(seconds: 22));
          }
        } catch (e) {
          final kind = classifySyncError(e);
          if (kind == SyncErrorKind.forbidden) {
            debugPrint('[Sync Equipos] HTTP 403 omitido');
          } else {
            debugPrint('[Sync Equipos] Aviso: $e');
          }
        }
      }

      // ── Módulo 2.3: Marcas y Modelos (aislado) ────────────────────────────
      if (!_testMode && (catalogStale || forceFull)) {
        try {
          await _pullMarcasModelos().timeout(const Duration(seconds: 12));
          await LocalDbService.instance.setLastCatalogSyncTime(DateTime.now().toUtc());
        } catch (e) {
          debugPrint('[Sync Marcas/Modelos] Aviso: $e');
        }
      }

      // ── Módulo 2.4: Perfil y Firma Digital (aislado) ──────────────────────
      try {
        if (_testMode) {
          await (_testPullFirma?.call() ?? Future.value())
              .timeout(const Duration(seconds: 12));
        } else {
          final idTecSync = usuarioSync?.id ?? ApiService.instance.lastIdTecnico ?? 0;
          if (currentUsername.isNotEmpty || idTecSync > 0) {
            await FirmaTecnicoService.instance
                .syncFirmaFromCloud(currentUsername, idTecSync)
                .timeout(const Duration(seconds: 12), onTimeout: () => null);
          }
        }
      } catch (e) {
        final kind = classifySyncError(e);
        if (kind == SyncErrorKind.forbidden) {
          debugPrint('[Sync firma] HTTP 403 omitido');
        } else {
          debugPrint('[Sync firma] Aviso no bloqueante: $e');
        }
      }

      if (!_testMode) {
        await cargarOrdenes();
        _clientesCount = await LocalDbService.instance.getConteoCatalogoClientes();
        _sucursalesCount = await LocalDbService.instance.getConteoCatalogoSucursales();
        await _refreshPending();
      }

      _syncWarnings = moduleWarnings;
      _lastSync = DateTime.now();

      // ── Resolución estricta de estado post-sync ───────────────────────────
      if (unauthorizedFailure) {
        final clearFn = _testClearInvalidToken;
        await (clearFn != null
            ? clearFn()
            : ApiService.instance.clearInvalidToken());
        _state = SyncState.error;
        _lastErrorKind = SyncErrorKind.unauthorized;
        _sessionExpired = true;
        _errorMessage = 'Sesión expirada (HTTP 401). Inicia sesión nuevamente.';
        _message = _errorMessage!;
        sessionExpiredEvents.add(null);
      } else if (ordersOnlineOk || catalogOnlineOk) {
        // Tener 0 órdenes asignadas con HTTP 200 ES sincronización exitosa en línea.
        _state = SyncState.success;
        _lastErrorKind = null;
        _sessionExpired = false;
        _errorMessage = moduleWarnings.isNotEmpty ? moduleWarnings.join(' · ') : null;
        _message = moduleWarnings.isEmpty
            ? (pullCount > 0
                ? 'Sincronizado ($pullCount OS actualizadas · $_clientesCount clientes · $_sucursalesCount direcciones)'
                : syncSummaryLabel)
            : 'Sincronización parcial: $_errorMessage';
      } else {
        final failures = <Object>[
          if (ordersFailure != null) ordersFailure,
          if (catalogFailure != null) catalogFailure,
        ];
        final kinds = failures.map(classifySyncError).toSet();
        if (failures.isNotEmpty &&
            kinds.every((k) => k == SyncErrorKind.networkOffline)) {
          _state = SyncState.offline;
          _lastErrorKind = SyncErrorKind.networkOffline;
          _errorMessage = null;
          _message = 'Sin conexión a la red — modo local activo';
        } else if (kinds.contains(SyncErrorKind.serverError)) {
          _state = SyncState.error;
          _lastErrorKind = SyncErrorKind.serverError;
          final detail = moduleWarnings.isNotEmpty
              ? moduleWarnings.join(' · ')
              : failures.map((e) => e.toString()).join(' · ');
          _errorMessage = 'Error del servidor al sincronizar: $detail';
          _message = _errorMessage!;
        } else {
          _state = SyncState.error;
          _lastErrorKind = kinds.isNotEmpty ? kinds.first : SyncErrorKind.other;
          _errorMessage = moduleWarnings.isNotEmpty
              ? moduleWarnings.join(' · ')
              : 'Error al sincronizar. Toca Reintentar.';
          _message = _errorMessage!;
        }
      }
      notifyListeners();

      if (!_testMode && AuthService.esSupervisorCalibracionActual) {
        unawaited(_refrescarRepositorioCalibraciones());
      }
    } catch (e, st) {
      final kind = classifySyncError(e);
      debugPrint('[SYNC ERROR] EXCEPCIÓN GENERAL ($kind): $e\n$st');
      if (kind == SyncErrorKind.networkOffline) {
        _state = SyncState.offline;
        _lastErrorKind = SyncErrorKind.networkOffline;
        _errorMessage = null;
        _message = 'Sin conexión a la red — modo local activo';
      } else {
        _state = SyncState.error;
        _lastErrorKind = kind;
        _errorMessage = 'Excepción: $e';
        _message = _errorMessage!;
      }
      notifyListeners();
      if (!_testMode) await _fallbackCargarLocal();
    } finally {
      _syncWatchdog?.cancel();
      _syncWatchdog = null;
      isSyncing = false;
      if (_state == SyncState.syncing) {
        _state = SyncState.error;
        _lastErrorKind = SyncErrorKind.other;
        _message = _errorMessage ?? 'Sincronización interrumpida. Toca para reintentar.';
      }
      notifyListeners();
      if (!_testMode && _state == SyncState.success) {
        try {
          final countNow = await LocalDbService.instance.getConteoTotal();
          final catNow = _clientesCount;
          if (countNow > 0 || catNow > 0) {
            final prefs = await SharedPreferences.getInstance();
            await prefs.setString('last_sync_timestamp', DateTime.now().toUtc().toIso8601String());
          }
        } catch (_) {}
      }
      debugPrint('[Sync] finally → isSyncing=false, estado=${_state.name}, kind=${_lastErrorKind?.name}');
    }
  }

  static String _formatoWarningModulo(String modulo, Object error, SyncErrorKind kind) {
    switch (kind) {
      case SyncErrorKind.networkOffline:
        return 'Sin red en $modulo (${error is TimeoutException ? 'timeout' : 'conexión'})';
      case SyncErrorKind.serverError:
        return 'Error servidor en $modulo: $error';
      case SyncErrorKind.unauthorized:
        return 'Sesión expirada en $modulo (HTTP 401)';
      case SyncErrorKind.forbidden:
        return 'Acceso restringido en $modulo (HTTP 403)';
      case SyncErrorKind.other:
        return 'Error en $modulo: $error';
    }
  }


  /// Invoca la renovación silenciosa de sesión cuando una petición devuelve 401.
  Future<bool> _renovarSesionSilenciosa() {
    return ApiService.instance.renovarSesionSilenciosa();
  }

  /// Alias para sincronizar todo el flujo (push órdenes, PDFs, correos y pull).
  Future<void> sincronizar() => performSync();

  // ── Push: Subir OS con estado is_dirty=1 (solo las sucias) ─────────────────
  //   Concurrencia: Future.wait envía hasta 3 órdenes en paralelo.

  Future<int> _pushPendientes() async {
    final db      = LocalDbService.instance;
    // Consulta estricta: SOLO registros con cambios locales no sincronizados
    // (is_dirty = 1 OR sync_status = 'PENDIENTE')
    final pending = await db.getOsPendientes();

    if (pending.isEmpty) {
      debugPrint('[Sync PUSH] Sin órdenes sucias — skip PUSH directo a PULL');
      return 0;
    }

    debugPrint('[Sync PUSH] ${pending.length} pendientes → subida concurrente (lotes de 3)');

    // Lotes de 3 en paralelo con timeout 10s por orden — según spec v3.1.20
    const batchSize = 3;
    int uploaded = 0;

    for (int i = 0; i < pending.length; i += batchSize) {
      final batch = pending.sublist(
          i, (i + batchSize) > pending.length ? pending.length : (i + batchSize));

      final results = await Future.wait(
        batch.map((os) =>
            _subirUnaOrden(os)
                .timeout(const Duration(seconds: 25), onTimeout: () => false)
                .catchError((_) => false)),
      );
      uploaded += results.where((ok) => ok == true).length;
    }
    return uploaded;
  }

  /// Reintenta los resets de toma que fallaron en un ciclo anterior (sin red).
  /// Busca OSs con sync_status = 'PENDIENTE_RESET' y llama al endpoint correspondiente.
  Future<int> _pushResetsPendientes() async {
    try {
      final db   = LocalDbService.instance;
      final rows = await db.getOrdenesConSyncStatus('PENDIENTE_RESET');
      if (rows.isEmpty) return 0;
      int ok = 0;
      for (final os in rows) {
        final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
        if (folio.isEmpty) continue;
        try {
          final success = await ApiService.instance
              .resetTomaEnServidor(folio)
              .timeout(const Duration(seconds: 8));
          if (success) {
            await db.updateSyncStatus(folio, 'SINCRONIZADO');
            updateLocalOrder(folio, {'sync_status': 'SINCRONIZADO'});
            ok++;
          }
        } catch (e) {
          debugPrint('[SYNC PUSH RESET] Reintentar $folio falló: $e');
        }
      }
      if (ok > 0) notifyListeners();
      return ok;
    } catch (e) {
      debugPrint('[SYNC PUSH RESET] Error en _pushResetsPendientes: $e');
      return 0;
    }
  }

  /// Sincroniza en segundo plano las cancelaciones/reactivaciones encoladas sin red.
  Future<int> _pushCancelacionesPendientes() async {
    try {
      final db = LocalDbService.instance;
      final cola = await db.getColaCancelaciones();
      if (cola.isEmpty) return 0;
      int ok = 0;
      for (final item in cola) {
        final folio = (item['folio_os'] ?? '').toString().trim();
        final accion = (item['accion'] ?? 'cancelar').toString().trim().toLowerCase();
        if (folio.isEmpty) continue;
        try {
          if (accion == 'reactivar') {
            await ApiService.instance.reactivarOrden(folio).timeout(const Duration(seconds: 10));
          } else {
            await ApiService.instance.cancelarOrden(
              folio,
              motivo: (item['motivo'] ?? 'Se asignaron folios de más').toString(),
              usuario: item['usuario']?.toString(),
              timeout: const Duration(seconds: 10),
            );
          }
          await db.eliminarDeColaCancelaciones(folio);
          ok++;
        } catch (e) {
          debugPrint('[SYNC PUSH CANCELAR] Pendiente $folio ($accion): $e');
        }
      }
      if (ok > 0) notifyListeners();
      return ok;
    } catch (e) {
      debugPrint('[SYNC PUSH CANCELAR] Error: $e');
      return 0;
    }
  }

  /// Marca una orden sobrante como CANCELADA en SQLite local y en Render (o encola offline si no hay red).
  Future<bool> cancelarOrdenYSincronizar({
    required String folio,
    required String motivo,
    required String usuario,
  }) async {
    final cleanFolio = folio.trim();
    if (cleanFolio.isEmpty) return false;
    final nowFmt = DateFormat('dd/MM/yyyy HH:mm').format(DateTime.now());

    await LocalDbService.instance.cancelarOrdenLocal(
      folio: cleanFolio,
      motivo: motivo,
      usuario: usuario,
      sincronizadoServidor: false,
    );
    updateLocalOrder(cleanFolio, {
      'estatus': 'CANCELADA',
      'estado': 'CANCELADA',
      'motivo_cancelacion': motivo,
      'cancelada_por': usuario,
      'fecha_cancelacion': nowFmt,
      'motivo_no_utilizada': motivo,
      'motivo_no_utilizada_por': usuario,
      'motivo_no_utilizada_fecha': nowFmt,
      'aviso_no_utilizada_enviado': 0,
    });

    bool serverOk = false;
    try {
      final conn = await Connectivity().checkConnectivity();
      if (conn.any((r) => r != ConnectivityResult.none)) {
        await ApiService.instance.cancelarOrden(
          cleanFolio,
          motivo: motivo,
          usuario: usuario,
        );
        await LocalDbService.instance.eliminarDeColaCancelaciones(cleanFolio);
        serverOk = true;
      }
    } catch (e) {
      debugPrint('[Sync cancelarOrdenYSincronizar] Encolada offline para $cleanFolio: $e');
    }
    return serverOk;
  }

  /// Reactiva una orden CANCELADA devolviéndola a EN_PROCESO (Solo Admin).
  Future<bool> reactivarOrdenYSincronizar(String folio) async {
    final cleanFolio = folio.trim();
    if (cleanFolio.isEmpty) return false;
    await LocalDbService.instance.reactivarOrdenLocal(
      folio: cleanFolio,
      sincronizadoServidor: false,
    );
    updateLocalOrder(cleanFolio, {
      'estatus': 'Asignada',
      'estado': 'EN_PROCESO',
      'motivo_cancelacion': '',
      'cancelada_por': '',
      'fecha_cancelacion': null,
      'motivo_no_utilizada': '',
      'motivo_no_utilizada_por': '',
      'motivo_no_utilizada_fecha': null,
      'aviso_no_utilizada_enviado': 0,
    });

    bool serverOk = false;
    try {
      final conn = await Connectivity().checkConnectivity();
      if (conn.any((r) => r != ConnectivityResult.none)) {
        await ApiService.instance.reactivarOrden(cleanFolio);
        await LocalDbService.instance.eliminarDeColaCancelaciones(cleanFolio);
        serverOk = true;
      }
    } catch (e) {
      debugPrint('[Sync reactivarOrdenYSincronizar] Encolada offline para $cleanFolio: $e');
    }
    return serverOk;
  }

  /// Sube UNA orden al servidor. Retorna true si fue confirmada por Render.
  Future<bool> _subirUnaOrden(Map<String, dynamic> os) async {
    final db    = LocalDbService.instance;
    final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
    if (folio.isEmpty) return false;

    try {
      // Resolver PDF físico en disco con máxima tolerancia de rutas
      final pdfFile = await _resolveLocalPdfFile(os);
      String? pdfB64;
      if (pdfFile != null && await pdfFile.exists()) {
        try {
          final bytes = await pdfFile.readAsBytes();
          if (bytes.length > 500) {
            pdfB64 = base64Encode(bytes);
          }
        } catch (e) {
          debugPrint('[PUSH] Error codificando PDF a base64 para $folio: $e');
        }
      }
      if (pdfB64 == null && os['pdf_b64_local'] != null) {
        pdfB64 = (os['pdf_b64_local'] as String?).toString().trim();
      }
      if (pdfB64 == null && os['pdf_path_local'] != null) {
        pdfB64 = await _readPdfBase64(os['pdf_path_local'] as String?);
      }

      final estLocal     = (os['estado']  as String? ?? '').toUpperCase().trim();
      final estatusLocal = (os['estatus'] as String? ?? '').toUpperCase().trim();
      if (estLocal == 'CANCELADA' || estLocal == 'CANCELADO' || estatusLocal == 'CANCELADA' || estatusLocal == 'CANCELADO') {
        await _pushCancelacionesPendientes();
        return true;
      }
      if (estLocal == 'PENDIENTE_FIRMA' || estatusLocal == 'PENDIENTE_FIRMA') {
        await _pushPendienteFirmaPendientes();
        return true;
      }
      final cerradaLocal = {'CERRADO','CERRADA','COMPLETADA','COMPLETADA_DIGITAL','COMPLETADA_FISICA','FIRMADA'}.contains(estLocal)
                        || {'CERRADO','CERRADA','COMPLETADA'}.contains(estatusLocal);

      final fechaStr = (os['fecha'] ?? os['fecha_servicio'])?.toString().trim();

      final payload = <String, dynamic>{
        'folio_os':          folio,
        'device_id':         await db.getDeviceId(),
        'sync_version_base': os['sync_version'] ?? 0,
        'nuevo_estado':      cerradaLocal ? 'COMPLETADA_DIGITAL' : 'EN_PROCESO',
        'estatus':           cerradaLocal ? 'Cerrado' : 'En Proceso',
        if (!cerradaLocal) 'parcial_instrumento': true,
        if ((os['modalidad'] as String?)?.isNotEmpty == true) 'modalidad': os['modalidad'],
        if (fechaStr != null && fechaStr.isNotEmpty) 'fecha': fechaStr,
        if (fechaStr != null && fechaStr.isNotEmpty) 'fecha_servicio': fechaStr,
        if ((os['fecha_cierre'] as String?)?.isNotEmpty == true) 'fecha_cierre': os['fecha_cierre'],
        if ((os['firmado_at'] as String?)?.isNotEmpty == true)
          'firmado_at': os['firmado_at']
        else if (cerradaLocal)
          'firmado_at': (os['fecha_cierre'] as String?)?.isNotEmpty == true
              ? os['fecha_cierre']
              : capturarFirmadoAtIsoLocal(),
        if ((os['fecha_creacion_logistica'] as String?)?.isNotEmpty == true)
          'fecha_creacion_logistica': os['fecha_creacion_logistica'],
        'observaciones':     os['observaciones'],
        'datos_captura':     os['datos_captura'],
        'aplica_cargas_sustitucion':  (() {
          final v = os['aplica_cargas_sustitucion'] ?? os['aplica_enlaces_sustitucion'] ?? os['aplica_sustitucion'] ?? os['usa_sustitucion'];
          return v == 1 || v == '1' || v == 'true' || v == true;
        })(),
        'aplica_enlaces_sustitucion': (() {
          final v = os['aplica_cargas_sustitucion'] ?? os['aplica_enlaces_sustitucion'] ?? os['aplica_sustitucion'] ?? os['usa_sustitucion'];
          return v == 1 || v == '1' || v == 'true' || v == true;
        })(),
        'aplica_sustitucion':         (() {
          final v = os['aplica_cargas_sustitucion'] ?? os['aplica_enlaces_sustitucion'] ?? os['aplica_sustitucion'] ?? os['usa_sustitucion'];
          return v == 1 || v == '1' || v == 'true' || v == true;
        })(),
        'usa_sustitucion':            (() {
          final v = os['aplica_cargas_sustitucion'] ?? os['aplica_enlaces_sustitucion'] ?? os['aplica_sustitucion'] ?? os['usa_sustitucion'];
          return v == 1 || v == '1' || v == 'true' || v == true;
        })(),
        'cantidad_enlaces':           (() {
          final v = os['aplica_cargas_sustitucion'] ?? os['aplica_enlaces_sustitucion'] ?? os['aplica_sustitucion'] ?? os['usa_sustitucion'];
          final on = v == 1 || v == '1' || v == 'true' || v == true;
          return on ? (int.tryParse('${os['cantidad_enlaces'] ?? os['num_enlaces_sustitucion'] ?? 5}') ?? 5) : 0;
        })(),
        'factor_sustitucion': os['factor_sustitucion']?.toString(),
        'repetibilidad':     _decodeJson(os['rep_json']),
        'excentricidad':     _decodeJson(os['exc_json']),
        'exactitud':         _decodeJson(os['exac_json']),
        if (_extractCargaPush(os, 'valor_repetibilidad', _decodeJson(os['rep_json']), const ['valor_kg', 'valor', 'carga']) != null)
          'valor_repetibilidad': _extractCargaPush(os, 'valor_repetibilidad', _decodeJson(os['rep_json']), const ['valor_kg', 'valor', 'carga']),
        if (_extractCargaPush(os, 'valor_excentricidad', _decodeJson(os['exc_json']), const ['carga', 'carga_kg', 'carga_conocida']) != null)
          'valor_excentricidad': _extractCargaPush(os, 'valor_excentricidad', _decodeJson(os['exc_json']), const ['carga', 'carga_kg', 'carga_conocida']),
        if (pdfB64 != null && pdfB64.isNotEmpty) 'pdf_b64': pdfB64,
        if ((os['firma_tecnico']        as String?)?.isNotEmpty == true) 'firma_tecnico': os['firma_tecnico'],
        if ((os['firma_cliente']        as String?)?.isNotEmpty == true) 'firma_cliente': os['firma_cliente'],
        if ((os['firma_cliente_nombre'] as String?)?.isNotEmpty == true) 'firma_cliente_nombre': os['firma_cliente_nombre'],
        if ((os['firma_recabada_por']   as String?)?.isNotEmpty == true) 'firma_recabada_por': os['firma_recabada_por'],
        if ((os['nombre_ing']           as String?)?.isNotEmpty == true) 'nombre_ing': os['nombre_ing'],
        if ((os['puesto_ing']           as String?)?.isNotEmpty == true) 'puesto_ing': os['puesto_ing'],
        if ((os['dictamen']             as String?)?.isNotEmpty == true) 'dictamen': os['dictamen'],
        if ((os['id_equipo']            as String?)?.isNotEmpty == true) 'id_equipo': os['id_equipo'],
        if ((os['id_equipo']            as String?)?.isNotEmpty == true) 'id_indicador': os['id_equipo'],
        if ((os['marca']                as String?)?.isNotEmpty == true) 'marca': os['marca'],
        if ((os['modelo']               as String?)?.isNotEmpty == true) 'modelo': os['modelo'],
        if ((os['ns']                   as String?)?.isNotEmpty == true) 'ns': os['ns'],
        if ((os['ns']                   as String?)?.isNotEmpty == true) 'serie': os['ns'],
        if ((os['ubicacion']            as String?)?.isNotEmpty == true) 'ubicacion': os['ubicacion'],
        if ((os['tipo_instrumento']     as String?)?.isNotEmpty == true) 'tipo_instrumento': os['tipo_instrumento'],
        if (extraerCcaDve(os).$1.isNotEmpty) ...{
          'numero_cca': extraerCcaDve(os).$1,
          'cca': extraerCcaDve(os).$1,
        },
        if (extraerCcaDve(os).$2.isNotEmpty) ...{
          'numero_dve': extraerCcaDve(os).$2,
          'folio_dve': extraerCcaDve(os).$2,
        },
        if ((os['motivo_no_excentricidad'] as String?)?.isNotEmpty == true)
          'motivo_no_excentricidad': os['motivo_no_excentricidad'],
        if ((os['excentricidad_icono'] as String?)?.isNotEmpty == true)
          'excentricidad_icono': os['excentricidad_icono'],
        if ((os['excentricidad_otro_especificacion'] as String?)?.isNotEmpty == true)
          'excentricidad_otro_especificacion': os['excentricidad_otro_especificacion'],
        if (os['aplica_excentricidad'] != null)
          'aplica_excentricidad': os['aplica_excentricidad'] == 1 || os['aplica_excentricidad'] == true,
        'unidad_medida': os['unidad_medida'] ?? 'kg',
        if (os['datos_tecnicos_json'] != null)
          'datos_tecnicos_json': os['datos_tecnicos_json'],
        if (os['cantidad_celdas'] != null)
          'cantidad_celdas': int.tryParse('${os['cantidad_celdas']}') ?? 1,
        if (os['celdas_json'] != null)
          'celdas_json': os['celdas_json'],
      };

      final backendUrl = ApiService.instance.baseUrl;

      http.Response? response;
      try {
        response = await ApiService.instance.postJsonWithAuthRetry(
          Uri.parse('$backendUrl/api/ordenes/sync'),
          payload,
          timeout: const Duration(seconds: 30),
        );
      } catch (e) {
        debugPrint('[PUSH] Intento /api/ordenes/sync para $folio: $e');
      }

      if (response == null || response.statusCode == 404) {
        try {
          response = await ApiService.instance.postJsonWithAuthRetry(
            Uri.parse('$backendUrl/api/v1/sync/push'),
            payload,
            timeout: const Duration(seconds: 30),
          );
        } catch (e) {
          debugPrint('[PUSH] Intento /api/v1/sync/push para $folio: $e');
        }
      }

      if (response != null && (response.statusCode == 200 || response.statusCode == 201)) {
        bool pdfUploadedOk = false;
        if (pdfFile != null && await pdfFile.exists()) {
          try {
            pdfUploadedOk = await ApiService.instance.uploadPdf(
              folio, pdfFile,
              osId: os['local_id'] as int?,
              data: payload,
            ).timeout(const Duration(seconds: 25), onTimeout: () => false);
          } catch (_) {}
        }

        final sqldb = await db.database;
        // Solo aquí marcar como enviada en vista 'ordenes'
        try {
          await sqldb.update(
            'ordenes',
            {'sync_status': 'Enviada', 'needs_push': 0},
            where: 'folio = ?',
            whereArgs: [folio],
          );
        } catch (e) {
          debugPrint('[PUSH] sqldb.update ordenes: $e');
        }

        // Y en tabla ordenes_servicio
        await sqldb.update(
          'ordenes_servicio',
          {
            'sync_status': cerradaLocal ? 'Enviada' : 'SINCRONIZADO',
            'needs_push': 0,
            'is_dirty': 0,
            'is_synced': 1,
            if (cerradaLocal) 'sync_check_status': 'SUBIDA_SERVIDOR',
            if (pdfUploadedOk) 'pdf_subido': 1,
          },
          where: 'folio_os = ? OR folio = ?',
          whereArgs: [folio, folio],
        );

        updateLocalOrder(folio, {
          'is_dirty': 0,
          if (cerradaLocal) 'sync_check_status': 'SUBIDA_SERVIDOR',
          'is_synced': 1,
          'sync_status': cerradaLocal ? 'Enviada' : 'SINCRONIZADO',
          'needs_push': 0,
          if (pdfUploadedOk) 'pdf_subido': 1,
        });
        debugPrint('[PUSH] ✅ Folio $folio confirmado por backend (HTTP ${response.statusCode}) → Marcada como Enviada');
        return true;
      } else {
        // Mantener en pendiente y arrojar log
        debugPrint('Error sincronizando folio $folio: ${response?.statusCode} - ${response?.body}');
        return false;
      }
    } catch (e) {
      debugPrint('[PUSH] Error al subir $folio: $e');
      return false;
    }
  }

  /// Helper global: retorna true si el usuario actual fue asignado ÚNICAMENTE
  /// para recabar la firma del cliente de [os] (es distinto al técnico responsable original).
  static bool esModoRecabarFirmaParaUsuario(Map<String, dynamic> os) {
    final usuario = AuthService.usuarioActual;
    if (usuario == null) return false;
    final int myId = usuario.id ?? 0;
    final String myNorm = normalizarTexto(usuario.nombre);
    final int? origId = int.tryParse('${os['id_tecnico'] ?? ''}');
    final int? recabaId = int.tryParse('${os['tecnico_recaba_firma_id'] ?? ''}');
    final String origNorm = normalizarTexto('${os['tecnico'] ?? os['tecnico_nombre'] ?? ''}');
    final String recabaNorm = normalizarTexto('${os['tecnico_recaba_firma_nombre'] ?? ''}');

    final bool soyRecabador = (recabaId != null && recabaId > 0 && myId > 0 && recabaId == myId) ||
        (myNorm.isNotEmpty && recabaNorm.isNotEmpty && (recabaNorm == myNorm || recabaNorm.contains(myNorm) || myNorm.contains(recabaNorm)));
    if (!soyRecabador) return false;

    final bool soyResponsableOriginal = (origId != null && origId > 0 && myId > 0 && origId == myId) ||
        (myNorm.isNotEmpty && origNorm.isNotEmpty && origNorm == myNorm);
    return !soyResponsableOriginal;
  }

  /// Guarda una orden terminada en estado PENDIENTE_FIRMA (cliente ausente) con
  /// todos los datos técnicos y la firma del técnico responsable original, y sube a Render.
  Future<bool> guardarPendienteFirmaYSincronizar({
    required String folio,
    required Map<String, dynamic> payload,
  }) async {
    final f = folio.trim();
    if (f.isEmpty) return false;
    final db = LocalDbService.instance;
    bool synced = false;
    try {
      await ApiService.instance.guardarPendienteFirma(f, payload);
      synced = true;
    } catch (e) {
      debugPrint('[Sync PENDIENTE_FIRMA] Sin red o error temporal para $f, encolando offline: $e');
    }

    await db.guardarPendienteFirmaLocal(f, payload, sincronizadoServidor: synced);
    updateLocalOrder(f, {
      'estado': 'PENDIENTE_FIRMA',
      'estatus': 'PENDIENTE_FIRMA',
      'pendiente_firma': 1,
      'sync_status': synced ? 'SINCRONIZADO' : 'PENDIENTE_FIRMA',
      if (payload['firma_tecnico'] != null && payload['firma_tecnico'].toString().trim().isNotEmpty)
        'firma_tecnico': payload['firma_tecnico'].toString().trim(),
      if (payload['correo_cliente'] != null && payload['correo_cliente'].toString().trim().isNotEmpty) ...{
        'correo_cliente': payload['correo_cliente'].toString().trim(),
        'correo_destino': payload['correo_cliente'].toString().trim(),
      },
      if (payload['observaciones'] != null) 'observaciones': payload['observaciones'],
      if (payload['datos_tecnicos_json'] != null)
        'datos_tecnicos_json': payload['datos_tecnicos_json'] is String
            ? payload['datos_tecnicos_json']
            : jsonEncode(payload['datos_tecnicos_json']),
    });
    return synced;
  }

  Future<int> _pushPendienteFirmaPendientes() async {
    final db = LocalDbService.instance;
    final cola = await db.getColaPendienteFirma();
    if (cola.isEmpty) return 0;
    int ok = 0;
    for (final row in cola) {
      final f = (row['folio_os'] ?? '').toString().trim();
      final pStr = (row['payload_json'] ?? '').toString();
      if (f.isEmpty || pStr.isEmpty) continue;
      try {
        final payload = Map<String, dynamic>.from(jsonDecode(pStr) as Map);
        await ApiService.instance.guardarPendienteFirma(f, payload);
        await db.eliminarDeColaPendienteFirma(f);
        await db.guardarPendienteFirmaLocal(f, payload, sincronizadoServidor: true);
        updateLocalOrder(f, {
          'estado': 'PENDIENTE_FIRMA',
          'estatus': 'PENDIENTE_FIRMA',
          'pendiente_firma': 1,
          'sync_status': 'SINCRONIZADO',
          'is_dirty': 0,
          'needs_push': 0,
        });
        ok++;
      } catch (e) {
        debugPrint('[Sync PUSH PENDIENTE_FIRMA] Reintento falló para $f: $e');
      }
    }
    return ok;
  }

  /// Admin: asigna a un técnico únicamente para recabar la firma del cliente en una OS
  /// SIN alterar al técnico responsable original.
  Future<Map<String, dynamic>> asignarParaRecabarFirmaOrdenYSincronizar({
    required String folio,
    required int tecnicoId,
    required String tecnicoNombre,
  }) async {
    final res = await ApiService.instance.asignarParaRecabarFirmaOrden(
      folio,
      tecnicoRecabaFirmaId: tecnicoId,
      tecnicoRecabaFirmaNombre: tecnicoNombre,
    );
    final asignador = AuthService.usuarioActual?.nombre ?? 'Admin';
    await LocalDbService.instance.actualizarAsignacionFirmaLocal(
      folio: folio,
      tecnicoId: tecnicoId,
      tecnicoNombre: tecnicoNombre,
      asignadoPor: asignador,
    );
    updateLocalOrder(folio, {
      'pendiente_firma': 1,
      'tecnico_recaba_firma_id': tecnicoId,
      'tecnico_recaba_firma_nombre': tecnicoNombre.trim(),
      'asignado_firma_por': asignador,
      'fecha_asignacion_firma': DateTime.now().toUtc().toIso8601String(),
    });
    return res;
  }

  /// Admin: asigna a un técnico únicamente para recabar la firma del cliente en todo un lote
  /// SIN alterar al técnico responsable original de ninguna OS.
  Future<Map<String, dynamic>> asignarParaRecabarFirmaLoteYSincronizar({
    required String idLote,
    required int tecnicoId,
    required String tecnicoNombre,
  }) async {
    final res = await ApiService.instance.asignarParaRecabarFirmaLote(
      idLote,
      tecnicoRecabaFirmaId: tecnicoId,
      tecnicoRecabaFirmaNombre: tecnicoNombre,
    );
    final asignador = AuthService.usuarioActual?.nombre ?? 'Admin';
    await LocalDbService.instance.actualizarAsignacionFirmaLocal(
      idLote: idLote,
      tecnicoId: tecnicoId,
      tecnicoNombre: tecnicoNombre,
      asignadoPor: asignador,
    );
    await cargarOrdenes();
    return res;
  }

  /// Desbloquea una orden cerrada/enviada para "Rehacer" conservando lecturas técnicas:
  ///   1. Actualiza SQLite (`estado=EN_PROCESO`, limpia `firma_cliente` y PDF local/caché).
  ///   2. Actualiza estado reactivo en memoria.
  ///   3. Propaga `POST /ordenes/{folio}/rehacer` al servidor inmediatamente (o queda
  ///      encolado como `PENDIENTE_REHACER` si no hay red).
  Future<bool> rehacerOrdenYSincronizar(String folio, Map<String, dynamic> os) async {
    final folioKey = folio.trim();
    if (folioKey.isEmpty) return false;
    try {
      final db = LocalDbService.instance;
      final ok = await db.rehacerOrdenLocal(
        folioKey,
        localId: os['local_id'] as int?,
        pathExtra: (os['pdf_path_local'] ?? os['pdf_path'])?.toString(),
      );

      updateLocalOrder(folioKey, {
        'estado': 'EN_PROCESO',
        'estatus': 'EN_PROCESO',
        'firma_cliente': null,
        'firma_cliente_b64': null,
        'pdf_path': null,
        'pdf_path_local': null,
        'pdf_b64_local': null,
        'pdf_url': null,
        'has_pdf': 0,
        'pdf_subido': 0,
        'correo_enviado': 0,
        'email_enviado': 0,
        'fecha_cierre': null,
        'firmado_at': null,
        'sync_check_status': 'BORRADOR_LOCAL',
        'sync_status': 'PENDIENTE_REHACER',
        'is_dirty': 1,
      });

      // Intentar propagación inmediata al servidor (si falla queda PENDIENTE_REHACER)
      try {
        final serverOk = await ApiService.instance
            .rehacerOrdenEnServidor(folioKey)
            .timeout(const Duration(seconds: 10));
        if (serverOk) {
          await LocalDbService.instance.updateSyncStatus(folioKey, 'BORRADOR');
          updateLocalOrder(folioKey, {'sync_status': 'BORRADOR'});
          debugPrint('[SYNC] ✅ rehacerOrdenEnServidor confirmado para $folioKey');
        } else {
          debugPrint('[SYNC] Servidor no confirmó rehacer para $folioKey — reintentará en PUSH');
        }
      } catch (e) {
        debugPrint('[SYNC] rehacerOrdenEnServidor offline/error ($folioKey): $e');
      }

      notifyListeners();
      return ok;
    } catch (e) {
      debugPrint('[SYNC] Error en rehacerOrdenYSincronizar($folioKey): $e');
      return false;
    }
  }

  Future<int> _pushRehacerPendientes() async {
    final pendientes = await LocalDbService.instance.getOrdenesPendientesRehacer();
    if (pendientes.isEmpty) return 0;
    int enviados = 0;
    for (final os in pendientes) {
      final folio = ((os['folio_os'] ?? os['folio']) as String? ?? '').trim();
      if (folio.isEmpty) continue;
      try {
        final ok = await ApiService.instance
            .rehacerOrdenEnServidor(folio)
            .timeout(const Duration(seconds: 10));
        if (ok) {
          await LocalDbService.instance.updateSyncStatus(folio, 'BORRADOR');
          updateLocalOrder(folio, {'sync_status': 'BORRADOR'});
          enviados++;
        }
      } catch (e) {
        debugPrint('[Sync PUSH REHACER] Error para $folio: $e');
      }
    }
    return enviados;
  }

  /// Reset completo de la orden desde cero (SQLite local + Render PostgreSQL)
  Future<bool> resetearOrdenDesdeCero(String folio, Map<String, dynamic> os) async {
    final folioKey = folio.trim();
    if (folioKey.isEmpty) return false;
    try {
      final db = LocalDbService.instance;
      // 1. Reset atómico Offline-First en SQLite local
      final ok = await db.resetearOrdenLocal(folioKey, localId: os['local_id'] as int?);

      // 2. Notificar actualización reactiva en memoria / Provider
      updateLocalOrder(folioKey, {
        'metrologia_data': null,
        'rep_json': null,
        'exc_json': null,
        'exac_json': null,
        'observaciones': null,
        'dictamen': null,
        'firma_tecnico': null,
        'firma_tecnico_b64': null,
        'firma_cliente': null,
        'firma_cliente_b64': null,
        'firma_cliente_nombre': null,
        'puesto_ing': null,
        'nombre_ing': null,
        'pdf_path': null,
        'pdf_path_local': null,
        'pdf_b64_local': null,
        'pdf_url': null,
        'has_pdf': 0,
        'pdf_subido': 0,
        'estado': 'PROCESO',
        'estatus': 'Proceso',
        'sync_status': 'PENDIENTE_RESET',
        'sync_check_status': 'ASIGNADA',
        'is_dirty': 1,
      });

      // 3. Reset en Backend si hay red en segundo plano (no bloqueante).
      //    Si falla (sin red), queda marcado PENDIENTE_RESET y el próximo
      //    ciclo de PUSH lo reintentará automáticamente.
      unawaited(
        Future(() async {
          try {
            final serverOk = await ApiService.instance
                .resetTomaEnServidor(folioKey)
                .timeout(const Duration(seconds: 10));
            if (serverOk) {
              debugPrint('[SYNC BG] Reset en servidor exitoso para $folioKey');
              // Actualizar sync_status a SINCRONIZADO una vez que el servidor confirmó
              await LocalDbService.instance.updateSyncStatus(folioKey, 'SINCRONIZADO');
              updateLocalOrder(folioKey, {'sync_status': 'SINCRONIZADO'});
              notifyListeners();
            } else {
              debugPrint('[SYNC BG] Servidor rechazó el reset de $folioKey — reintentará en PUSH');
            }
          } catch (e) {
            debugPrint('[SYNC BG] Reset en servidor falló o sin red para $folioKey: $e');
            // Asegurar que quede marcado para reintento en el próximo PUSH
            try {
              await LocalDbService.instance.updateSyncStatus(folioKey, 'PENDIENTE_RESET');
              updateLocalOrder(folioKey, {'sync_status': 'PENDIENTE_RESET'});
            } catch (_) {}
          }
        }),
      );

      notifyListeners();
      return ok;
    } catch (e) {
      debugPrint('[SYNC] Error al resetear orden $folioKey desde cero: $e');
      return false;
    }
  }



  /// Encuentra o reconstruye el archivo binario PDF en el disco de la tablet.
  Future<File?> _resolveLocalPdfFile(Map<String, dynamic> os) async {
    final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
    if (folio.isEmpty) return null;

    // 1-3. Reunir TODAS las copias del folio y quedarse con la MÁS RECIENTE
    //      (LastWriteTime). Evita adjuntar un borrador / versión previa en caché
    //      de una remisión editada o re-firmada. SOLO LECTURA: no se borra nada.
    final elegido = await _pdfMasReciente(folio, [
      (os['pdf_path_local'] as String?)?.trim(),
      (os['pdf_path'] as String?)?.trim(),
    ]);
    if (elegido != null) {
      final registrado = (os['pdf_path_local'] as String? ?? '').trim();
      if (registrado != elegido.path) {
        // Limpiar referencia estática en caché que apuntaba a la ruta previa/temporal
        try {
          final sqldb = await LocalDbService.instance.database;
          await sqldb.rawUpdate(
            'UPDATE ordenes_servicio SET pdf_path_local = ? WHERE folio_os = ? OR folio = ?',
            [elegido.path, folio, folio],
          );
          updateLocalOrder(folio, {'pdf_path_local': elegido.path});
          debugPrint('[Sync] Referencia PDF de $folio actualizada → ${elegido.path} (antes: $registrado)');
        } catch (e) {
          debugPrint('[Sync] No se pudo actualizar referencia PDF de $folio: $e');
        }
      }
      return elegido;
    }

    // 4. Reconstrucción desde pdf_b64_local almacenado en SQLite
    final b64 = os['pdf_b64_local'] as String?;
    if (b64 != null && b64.trim().isNotEmpty) {
      try {
        final appDocDir = await getApplicationDocumentsDirectory();
        final dir = Directory('${appDocDir.path}/PESA_Tablet/PDF_OS');
        await dir.create(recursive: true);
        final restored = File('${dir.path}/$folio.pdf');
        await restored.writeAsBytes(base64Decode(b64.trim()));
        debugPrint('[Sync] PDF reconstruido desde Base64 local para $folio (${await restored.length()} bytes)');
        return restored;
      } catch (e) {
        debugPrint('[Sync] Error al reconstruir PDF desde Base64 para $folio: $e');
      }
    }

    return null;
  }

  /// Antes de un envío de correo (individual o LOTE de 1..N órdenes): garantiza que
  /// el servidor tenga tanto los campos actualizados (marca, modelo, id_indicador,
  /// numero_cca, numero_dve) como la versión FINAL del PDF de cada folio.
  /// Nunca borra ni modifica archivos locales.
  Future<void> asegurarPdfsVigentesEnServidor(List<String> folios) async {
    for (final folio in folios.toSet()) {
      try {
        final os = await LocalDbService.instance.getOsByFolio(folio);
        if (os == null) continue;
        final metaEquipo = extraerMetaCorreoOrden(os);
        final uploadData = <String, dynamic>{
          ...metaEquipo,
          if (os['ns'] != null) 'ns': os['ns'],
          if (os['ubicacion'] != null) 'ubicacion': os['ubicacion'],
          if (os['datos_tecnicos_json'] != null) 'datos_tecnicos_json': os['datos_tecnicos_json'],
        };

        final local = await _pdfMasReciente(folio, [
          (os['pdf_path_local'] as String?)?.trim(),
          (os['pdf_path'] as String?)?.trim(),
        ]);
        if (local == null) {
          if (metaEquipo.length > 2) {
            await ApiService.instance
                .patchInstrumentoOrden(folio, metaEquipo, timeout: const Duration(seconds: 10))
                .catchError((_) => false);
          }
          continue;
        }
        final localBytes = await local.readAsBytes();
        final serverBytes = await ApiService.instance
            .fetchPdfFresco(folio)
            .timeout(const Duration(seconds: 15), onTimeout: () => null);
        if (serverBytes != null && serverBytes.length == localBytes.length) {
          bool iguales = true;
          for (int i = 0; i < localBytes.length; i++) {
            if (localBytes[i] != serverBytes[i]) { iguales = false; break; }
          }
          if (iguales) {
            if (metaEquipo.length > 2) {
              await ApiService.instance
                  .patchInstrumentoOrden(folio, metaEquipo, timeout: const Duration(seconds: 10))
                  .catchError((_) => false);
            }
            continue; // el servidor ya tiene la versión final del PDF
          }
        }
        final bool localPendienteSubida =
            os['is_dirty'] == 1 || os['is_dirty'] == true ||
            os['pdf_subido'] == 0 || os['pdf_subido'] == false;
        final tsServidor = DateTime.tryParse((os['fecha_subida_servidor'] ?? '').toString());
        final mtimeLocal = local.lastModifiedSync();
        if (!localPendienteSubida && serverBytes != null && tsServidor != null && !mtimeLocal.isAfter(tsServidor)) {
          if (metaEquipo.length > 2) {
            await ApiService.instance
                .patchInstrumentoOrden(folio, metaEquipo, timeout: const Duration(seconds: 10))
                .catchError((_) => false);
          }
          continue; // la versión del servidor es posterior (p.ej. regenerada en escritorio)
        }
        final ok = await ApiService.instance
            .uploadPdf(folio, local, osId: os['local_id'] as int?, data: uploadData)
            .timeout(const Duration(seconds: 25), onTimeout: () => false);
        debugPrint('[LOTE] $folio: versión final ${local.path} + metadatos re-subida antes del envío → $ok');
      } catch (e) {
        debugPrint('[LOTE] No se pudo verificar PDF/metadatos vigentes de $folio: $e');
      }
    }
  }

  /// Devuelve la copia más reciente (LastWriteTime) del PDF de [folio] entre las
  /// rutas registradas y las carpetas conocidas. Excluye borradores/temporales
  /// por nombre; en empate prefiere '_firmado'. SOLO LECTURA.
  Future<File?> _pdfMasReciente(String folio, List<String?> rutasRegistradas) async {
    final candidatos = <String, File>{};
    void addFile(File f) {
      try {
        if (f.existsSync() && f.lengthSync() > 500) candidatos[f.absolute.path] = f;
      } catch (_) {}
    }

    for (final r in rutasRegistradas) {
      if (r != null && r.isNotEmpty) addFile(File(r));
    }

    final folioL = folio.toLowerCase();
    bool coincide(String nombre) {
      final n = nombre.toLowerCase();
      if (!n.endsWith('.pdf')) return false;
      for (final pref in [folioL, 'os-$folioL']) {
        if (n.startsWith(pref)) {
          final resto = n.substring(pref.length);
          // Evita que 'RMA-26-64' coincida con 'RMA-26-640'
          if (resto.isEmpty || '._- ('.contains(resto[0])) return true;
        }
      }
      return false;
    }

    final dirs = <Directory>[];
    try {
      final doc = await getApplicationDocumentsDirectory();
      dirs.addAll([
        Directory('${doc.path}/pdfs'),
        Directory('${doc.path}/Pesa_PDFs'),
        Directory('${doc.path}/PESA_Tablet/PDF_OS'),
      ]);
    } catch (_) {}
    try {
      final tmp = await getTemporaryDirectory();
      dirs.addAll([Directory('${tmp.path}/PESA_Tablet/PDF_OS'), tmp]);
    } catch (_) {}

    for (final d in dirs) {
      try {
        if (!d.existsSync()) continue;
        for (final f in d.listSync().whereType<File>()) {
          if (coincide(f.uri.pathSegments.isNotEmpty ? f.uri.pathSegments.last : f.path)) addFile(f);
        }
      } catch (_) {}
    }

    const borrador = ['borrador', 'draft', 'preview', 'tmp_', '_tmp', 'temp_'];
    final lista = candidatos.values.where((f) {
      final n = f.uri.pathSegments.last.toLowerCase();
      return !borrador.any(n.contains);
    }).toList();
    if (lista.isEmpty) return null;

    lista.sort((a, b) {
      final c = b.lastModifiedSync().compareTo(a.lastModifiedSync());
      if (c != 0) return c;
      final fa = a.path.toLowerCase().contains('_firmado') ? 1 : 0;
      final fb = b.path.toLowerCase().contains('_firmado') ? 1 : 0;
      return fb - fa;
    });
    if (lista.length > 1) {
      debugPrint('[Sync] $folio: ${lista.length} copias PDF → se usa la más reciente ${lista.first.path}');
    }
    return lista.first;
  }

  /// Clave de lote igual a la del tablero (_groupByLote): únicamente id_lote explícito.
  static String _claveLote(Map<String, dynamic> os) {
    final lote = (os['id_lote'] ?? os['lote'])?.toString().trim() ?? '';
    if (lote.isNotEmpty && lote.toLowerCase() != 'null' && lote.toLowerCase() != 'none') {
      return lote;
    }
    return 'solo_${os['folio_os'] ?? os['folio'] ?? os['local_id']}';
  }

  /// Folios que forman parte de un lote (id_lote explícito o ≥2 órdenes agrupadas).
  Future<Set<String>> _foliosEnLote() async {
    final out = <String>{};
    try {
      final sqldb = await LocalDbService.instance.database;
      final rows = await sqldb.query('ordenes_servicio');
      final buckets = <String, List<String>>{};
      for (final r in rows) {
        final f = ((r['folio_os'] ?? r['folio'])?.toString() ?? '').trim();
        if (f.isEmpty) continue;
        final key = _claveLote(Map<String, dynamic>.from(r));
        final explicito = ((r['id_lote'] ?? r['lote'])?.toString().trim() ?? '').isNotEmpty;
        if (explicito) out.add(f);
        buckets.putIfAbsent(key, () => []).add(f);
      }
      for (final e in buckets.entries) {
        if (!e.key.startsWith('solo_') && e.value.toSet().length > 1) out.addAll(e.value);
      }
    } catch (e) {
      debugPrint('[Sync PUSH Email] No se pudo calcular pertenencia a lotes: $e');
    }
    return out;
  }

  /// Sube los PDFs binarios pendientes de órdenes completadas/cerradas a Render.
  /// Obligatorio: envía HTTP Multipart POST a /api/v1/ordenes/{folio}/upload-pdf.
  /// Solo al recibir HTTP 200 OK marca el PDF como subido en SQLite.
  Future<int> _subirPdfsPendientes() async {
    final db = LocalDbService.instance;
    final pendentesPdf = await db.getOsParaSubirPdf();
    int subidos = 0;

    for (final os in pendentesPdf) {
      final folio = (os['folio_os'] as String? ?? '').trim();
      if (folio.isEmpty) continue;

      try {
        final pdfFile = await _resolveLocalPdfFile(os);
        if (pdfFile == null || !await pdfFile.exists()) {
          debugPrint('[Sync] ⚠️ No se encontró PDF local en tablet para folio $folio');
          continue;
        }

        final osId = os['local_id'] as int? ?? os['id'] as int?;
        final metaEquipo = extraerMetaCorreoOrden(os);
        debugPrint('[Sync] Subiendo binario PDF para $folio (${await pdfFile.length()} bytes)...');
        final uploadOk = await ApiService.instance.uploadPdf(
          folio,
          pdfFile,
          osId: osId,
          data: {
            'folio_os': folio,
            ...metaEquipo,
            'ns': os['ns'] ?? os['serie'],
            'ubicacion': os['ubicacion'],
            'datos_tecnicos_json': os['datos_tecnicos_json'],
            'fecha': os['fecha'],
            'fecha_servicio': os['fecha_servicio'] ?? os['fecha'],
            'fecha_cierre': os['fecha_cierre'],
            'firmado_at': (os['firmado_at'] as String?)?.isNotEmpty == true
                ? os['firmado_at']
                : ((os['fecha_cierre'] as String?)?.isNotEmpty == true
                    ? os['fecha_cierre']
                    : capturarFirmadoAtIsoLocal()),
            'fecha_creacion_logistica': os['fecha_creacion_logistica'],
            'observaciones': os['observaciones'],
            'rep_rows': _decodeJson(os['rep_json']),
            'exc_rows': _decodeJson(os['exc_json']),
            'exac_rows': _decodeJson(os['exac_json']),
            'firma_tecnico': os['firma_tecnico'],
            'firma_cliente': os['firma_cliente'],
            'firma_cliente_nombre': os['firma_cliente_nombre'],
            'nombre_ing': os['nombre_ing'],
            'puesto_ing': os['puesto_ing'],
            'dictamen': os['dictamen'],
            'unidad_medida': os['unidad_medida'] ?? 'kg',
          },
        ).timeout(
          const Duration(seconds: 30),
          onTimeout: () {
            debugPrint('[Sync] ⏱ TIMEOUT 30s al subir PDF para $folio');
            return false;
          },
        );

        if (uploadOk) {
          debugPrint('[Sync] ✅ PDF binario subido exitosamente a Render para $folio');
          await db.markPdfSubido(osId ?? 0, folio: folio);
          await db.updateOsSyncCheckStatus(folio, 'SUBIDA_SERVIDOR', isSynced: 1, pdfSubido: 1);
          updateLocalOrder(folio, {
            'sync_check_status': 'SUBIDA_SERVIDOR',
            'is_synced': 1,
            'sync_status': 'SINCRONIZADO',
            'pdf_subido': 1,
          });
          subidos++;
        } else {
          debugPrint('[Sync] ❌ Subida multipart de PDF falló para $folio');
        }
      } catch (e) {
        debugPrint('[Sync] Error subiendo PDF para $folio (continuando): $e');
      }
    }

    return subidos;
  }

  /// Despacha correos pendientes al sincronizar (se ejecuta DESPUÉS de subir datos y PDFs):
  ///  1) Cola explícita offline `cola_correos` (email_status = 'pendiente' / 'cola') — órdenes y lotes.
  ///  2) Órdenes cerradas con correo capturado y email_enviado = 0 (flujo legacy).
  /// Al confirmar el backend (o si ya fue enviado previamente), se marca email_status = 'enviado' / email_enviado = 1.
  Future<int> _pushEmailsPendientes() async {
    if (_procesandoColaEmail) {
      debugPrint('[Sync PUSH Email] 🔒 Procesamiento de cola de correos ya en curso. Omitiendo llamada duplicada.');
      return 0;
    }
    _procesandoColaEmail = true;

    try {
      final db = LocalDbService.instance;
      int enviados = 0;
      final manejados = <String>{};

      void marcarUi(List<String> folios, String correo) {
        final nowMx = formatearFechaHoraMexico(DateTime.now().toUtc());
        for (final f in folios) {
          updateLocalOrder(f, {
            'email_enviado': 1,
            'correo_enviado': 1,
            'email_status': 'enviado',
            'correo_cliente': correo,
            'correo_destino': correo,
            'correo_cc': 'recepcion@basculaspesa.com.mx',
            'fecha_envio_email': nowMx,
            'fecha_envio_correo': nowMx,
          });
          manejados.add(f);
        }
      }

      // ── 1) Cola explícita ──
      List<Map<String, dynamic>> cola = const [];
      try {
        cola = await db.getCorreosPendientes();
      } catch (e) {
        debugPrint('[Sync PUSH Email] No se pudo leer cola_correos: $e');
      }
      if (cola.isNotEmpty) debugPrint('[Sync PUSH Email] ${cola.length} envío(s) en cola offline');

      for (final job in cola) {
        final int id = (job['id'] as num?)?.toInt() ?? 0;
        final String tipo = (job['tipo'] ?? 'orden').toString();
        final String ref = (job['referencia'] ?? '').toString().trim();
        final String correo = (job['correo'] ?? '').toString().trim();
        final int intentos = (job['intentos'] as num?)?.toInt() ?? 0;
        final List<String> folios = (job['folios'] ?? '')
            .toString()
            .split(',')
            .map((s) => s.trim())
            .where((s) => s.isNotEmpty)
            .toList();
        manejados.addAll(folios);
        manejados.add(ref);

        if (ref.isEmpty || correo.isEmpty) {
          await db.marcarCorreoFallido(id, 'Datos incompletos', descartar: true);
          continue;
        }
        final foliosAEnviar = folios.isNotEmpty ? folios : [ref];

        // 2. Marcar INMEDIATAMENTE como 'enviando' en SQLite para que ningún otro hilo lo tome
        await db.marcarColaCorreoEnviando(id, foliosAEnviar, correo);

        try {
          await asegurarPdfsVigentesEnServidor(foliosAEnviar);
          final metasCola = <Map<String, dynamic>>[];
          for (final fMeta in foliosAEnviar) {
            final rowMeta = await db.getOsByFolio(fMeta);
            if (rowMeta != null) metasCola.add(extraerMetaCorreoOrden(rowMeta));
          }
          final res = tipo == 'lote'
              ? await ApiService.instance.enviarEmailLote(
                  ref,
                  correo: correo,
                  forzar: true,
                  folios: folios,
                  ordenesMeta: metasCola,
                )
              : await ApiService.instance.enviarEmailOrden(
                  ref,
                  correo: correo,
                  forzar: true,
                  ordenesMeta: metasCola,
                );
          
          final bool exito = res['ok'] == true || res['status'] == 'already_sent';
          if (exito) {
            final confirmados = (res['folios'] is List && (res['folios'] as List).isNotEmpty)
                ? (res['folios'] as List).map((e) => e.toString()).toList()
                : (folios.isNotEmpty ? folios : [ref]);
            await db.marcarCorreoEnviado(id, confirmados, correo);
            marcarUi(confirmados, correo);
            enviados++;
            debugPrint('[Sync PUSH Email] ✅ Cola: $tipo $ref enviado a $correo ($confirmados)');
          } else {
            // Revertir a cola solo si falló la conexión
            await db.revertirColaCorreoACola(id, foliosAEnviar, correo);
            await db.marcarCorreoFallido(id, (res['motivo'] ?? res['error'] ?? 'Respuesta no OK').toString(),
                descartar: intentos + 1 >= 5);
          }
        } on CorreoSinConexionException catch (e) {
          await db.revertirColaCorreoACola(id, foliosAEnviar, correo);
          await db.marcarCorreoFallido(id, e.mensaje);
          debugPrint('[Sync PUSH Email] Sin conexión, la cola se conserva: $e');
          return enviados; // sin red: no tiene sentido seguir intentando
        } on CorreoEndpointNoDisponibleException catch (e) {
          await db.revertirColaCorreoACola(id, foliosAEnviar, correo);
          await db.marcarCorreoFallido(id, e.mensaje);
          debugPrint('[Sync PUSH Email] Endpoint no disponible, se reintentará: $e');
        } on CorreoRechazadoException catch (e) {
          await db.revertirColaCorreoACola(id, foliosAEnviar, correo);
          await db.marcarCorreoFallido(id, e.mensaje, descartar: intentos + 1 >= 5);
          debugPrint('[Sync PUSH Email] Rechazado ($ref): ${e.mensaje}');
        } catch (e) {
          await db.revertirColaCorreoACola(id, foliosAEnviar, correo);
          await db.marcarCorreoFallido(id, e.toString());
          debugPrint('[Sync PUSH Email] Error en cola ($ref): $e');
        }
      }

      // ── 2) Legacy: órdenes cerradas con correo y sin enviar ──
      List<Map<String, dynamic>> pendientesEmail = const [];
      try {
        pendientesEmail = await db.getOsParaEnviarEmail();
      } catch (e) {
        debugPrint('[Sync PUSH Email] getOsParaEnviarEmail error: $e');
      }
      // Órdenes de un lote: NUNCA envío automático individual. El lote viaja
      // únicamente con la acción "Enviar/Reenviar Lote" en un solo correo.
      final foliosLote = pendientesEmail.isEmpty ? <String>{} : await _foliosEnLote();
      for (final os in pendientesEmail) {
        final folio = (os['folio_os'] as String? ?? os['folio'] as String? ?? '').trim();
        final correo = (os['correo_cliente'] as String? ?? '').trim();
        if (folio.isEmpty || correo.isEmpty || manejados.contains(folio)) continue;
        if (foliosLote.contains(folio)) {
          debugPrint('[Sync PUSH Email] $folio pertenece a un lote → se omite envío automático individual');
          continue;
        }

        // 2. Marcar INMEDIATAMENTE como 'enviando' para que ningún otro hilo lo tome
        await db.updateEmailStatus(folio, enviado: false, status: 'enviando', correo: correo);
        try {
          await asegurarPdfsVigentesEnServidor([folio]);
          final metaOrden = extraerMetaCorreoOrden(os);
          final res = await ApiService.instance.enviarEmailOrden(
            folio,
            correo: correo,
            forzar: true,
            ordenesMeta: [metaOrden],
          );
          final bool exito = res['ok'] == true || res['status'] == 'already_sent';
          if (exito) {
            // Si el backend agrupó un lote, marcar todos los folios realmente enviados (evita reenvíos).
            final confirmados = (res['folios'] is List && (res['folios'] as List).isNotEmpty)
                ? (res['folios'] as List).map((e) => e.toString()).toList()
                : [folio];
            final nowStr = DateFormat('dd/MM/yyyy HH:mm').format(DateTime.now());
            for (final f in confirmados) {
              await db.updateEmailStatus(f, enviado: true, status: 'enviado', correo: correo, fechaEnvio: nowStr);
            }
            marcarUi(confirmados, correo);
            enviados++;
            debugPrint('[Sync PUSH Email] ✅ Correo despachado para $confirmados a $correo');
          } else {
            // Revertir a cola solo si falló la conexión
            await db.updateEmailStatus(folio, enviado: false, status: 'cola', correo: correo);
          }
        } on CorreoSinConexionException catch (e) {
          await db.updateEmailStatus(folio, enviado: false, status: 'cola', correo: correo);
          debugPrint('[Sync PUSH Email] Sin conexión: $e');
          break;
        } on CorreoEndpointNoDisponibleException catch (e) {
          await db.updateEmailStatus(folio, enviado: false, status: 'cola', correo: correo);
          debugPrint('[Sync PUSH Email] Endpoint no disponible: $e');
          break;
        } catch (e) {
          await db.updateEmailStatus(folio, enviado: false, status: 'cola', correo: correo);
          debugPrint('[Sync PUSH Email] Error enviando correo para $folio: $e');
        }
      }

      return enviados;
    } finally {
      _procesandoColaEmail = false;
    }
  }

  /// Lee el archivo PDF local y lo convierte a Base64 para el push.
  Future<String?> _readPdfBase64(String? pdfPath) async {
    if (pdfPath == null || pdfPath.isEmpty) return null;
    try {
      final file = File(pdfPath);
      if (!await file.exists()) return null;
      final bytes = await file.readAsBytes();
      return base64Encode(bytes);
    } catch (e) {
      debugPrint('[Sync] No se pudo leer PDF local ($pdfPath): $e');
      return null;
    }
  }

  // ── Pull: Descargar nuevas OS asignadas al técnico ────────────────────────

  // ── Pull Incremental: solo OS modificadas después del último sync ────────────
  //   Si lastSync existe → ?since=timestamp → backend retorna 2-3 OS en vez de 235.
  //   Si es primera vez → since=null → pull completo.

  Future<int> _pullNuevos({String? updatedAfter}) async {
    final db = LocalDbService.instance;
    final prefs = await SharedPreferences.getInstance();

    final usuario       = AuthService.usuarioActual;
    final userRole      = (usuario?.rol ?? ApiService.instance.userRole ?? '').toLowerCase();
    final isTecnicoUser = (usuario != null && (usuario.rol.toUpperCase() == "TECNICO" || usuario.isTecnico)) ||
        (userRole.contains('tec') || userRole.contains('serv') || userRole.contains('oper'));
    final idTecnico     = usuario?.id ?? ApiService.instance.lastIdTecnico;
    final currentNombre = usuario?.nombre ?? ApiService.instance.lastNombre;
    final isAdmin       = !isTecnicoUser && (userRole.contains('admin') || userRole.contains('logist') || userRole.contains('recep') || (usuario?.username.toLowerCase() == 'ivancolin1207'));

    // Si no se proporcionó updatedAfter, verificar conteo local en SQLite
    String? effectiveUpdatedAfter = updatedAfter;
    if (effectiveUpdatedAfter == null) {
      final conteoLocal = await db.getConteoTotal();
      if (conteoLocal > 0) {
        effectiveUpdatedAfter = prefs.getString('last_sync_timestamp');
      } else {
        debugPrint("[SYNC] Base local vacía (0 registros). Forzando PULL completo sin updated_after.");
        await prefs.remove('last_sync_timestamp');
        await db.resetLastSyncTime();
        effectiveUpdatedAfter = null;
      }
    }

    final isFirstSync = effectiveUpdatedAfter == null;

    debugPrint('[Sync PULL] ${isFirstSync ? "CARGA INICIAL COMPLETA" : "INCREMENTAL desde $effectiveUpdatedAfter"}');
    debugPrint('[Sync PULL] isAdmin=$isAdmin | isTecnicoUser=$isTecnicoUser | id_tecnico=$idTecnico | nombre=$currentNombre');

    try {
      // Para Administrador (Iván Colín): NO enviar ningún parámetro tecnico en el query string. Traer todo el lote.
      // Si updatedAfter == null: Traer sin parámetros de fecha.
      final osList = await ApiService.instance.syncPull(
        updatedAfter: effectiveUpdatedAfter,
        since: effectiveUpdatedAfter != null ? DateTime.tryParse(effectiveUpdatedAfter) : null,
        tecnicoId: (isAdmin || !isTecnicoUser) ? null : idTecnico,
        tecnicoNombre: (isAdmin || !isTecnicoUser) ? null : currentNombre,
      ).timeout(
        const Duration(seconds: 25),
        onTimeout: () {
          debugPrint('[Sync PULL] ⏱ TIMEOUT 25s — abortando pull');
          throw TimeoutException('PULL timeout 25s');
        },
      );
      debugPrint('[Sync PULL] RECIBIDAS: ${osList.length} OS del servidor');

      // ── Privacidad estricta: purgar órdenes de otros técnicos si no es admin ──
      if (isTecnicoUser && !isAdmin) {
        await db.purgarOrdenesDeOtrosTecnicos(
          currentIdTecnico: idTecnico,
          currentNombre: currentNombre,
          isAdmin: false,
        );
      }

      // Si el servidor retorna 0 en pull:
      if (osList.isEmpty) {
        debugPrint('[Sync PULL] Sin cambios nuevos desde $effectiveUpdatedAfter');
        final conteoLocal = await db.getConteoTotal();
        if (conteoLocal == 0) {
          debugPrint('[Sync PULL] Base local vacía (0 registros) pero server retornó 0. Removiendo timestamp.');
          await prefs.remove('last_sync_timestamp');
          await db.resetLastSyncTime();
        }
        await cargarOrdenes();
        return 0;
      }

      // Filtrar por técnico en memoria (solo si es técnico y no admin)
      // Incluye tanto órdenes donde es técnico responsable como donde fue asignado para recabar firma.
      final userNorm = normalizarTexto(currentNombre ?? '');
      final filteredList = (isTecnicoUser && !isAdmin)
          ? osList.where((o) {
              final oId = int.tryParse(o['id_tecnico']?.toString() ?? '');
              final recabaId = int.tryParse(o['tecnico_recaba_firma_id']?.toString() ?? '');
              final recabaNorm = normalizarTexto(o['tecnico_recaba_firma_nombre'] as String? ?? '');
              if (idTecnico != null && idTecnico > 0 && recabaId != null && recabaId > 0 && recabaId == idTecnico) {
                return true;
              }
              if (userNorm.isNotEmpty && recabaNorm.isNotEmpty && (recabaNorm == userNorm || recabaNorm.contains(userNorm) || userNorm.contains(recabaNorm))) {
                return true;
              }
              if (oId != null && oId > 0 && idTecnico != null && idTecnico > 0) {
                if (oId == idTecnico) return true;
                return false;
              }
              final bool esMiOrden = normalizarTexto(o['tecnico'] as String? ?? '') == userNorm ||
                                     normalizarTexto(o['tecnico_nombre'] as String? ?? '') == userNorm;
              if (esMiOrden) return true;
              final tec = normalizarTexto(o['tecnico'] as String? ?? o['tecnico_nombre'] as String? ?? '');
              if (tec.isNotEmpty && userNorm.isNotEmpty) {
                final tp = tec.split(RegExp(r'\s+'));
                final mp = userNorm.split(RegExp(r'\s+'));
                if (tp.length >= 2 && mp.length >= 2 && tp[0] == mp[0] && tp[1] != mp[1]) return false;
                return tec.contains(userNorm) || userNorm.contains(tec);
              }
              return true;
            }).toList()
          : osList;

      // ── Inserción en bloque con transacción atómica en SQLite ──────────────
      final insertedCount = await db.insertOrdenesBatch(filteredList);
      debugPrint('[Sync PULL] ✅ Guardadas $insertedCount órdenes en bloque atómico en SQLite');

      // ── UPDATE directo obligatorio en SQLite local (PULL) ────────────────
      final sqldb = await db.database;
      final foliosColaParcial = await db.getFoliosEnColaInstrumentoParcial();
      for (final remota in filteredList) {
        final folio = (remota['folio_os'] ?? remota['folio'])?.toString().trim();
        if (folio == null || folio.isEmpty) continue;
        final bool tieneParcialPendiente = foliosColaParcial.contains(folio);

        final String estatusRemoto = (remota['estatus'] ?? remota['estado'] ?? 'Asignada').toString();
        final String estadoRemotoRaw = (remota['estado'] ?? '').toString().trim();
        final String? pdfUrl = remota['pdf_url']?.toString().trim();
        final bool esPendienteFirma = remota['pendiente_firma'] == true ||
            remota['pendiente_firma'] == 1 ||
            estadoRemotoRaw.toUpperCase() == 'PENDIENTE_FIRMA' ||
            estatusRemoto.toUpperCase() == 'PENDIENTE_FIRMA';

        final localPdf = await db.resolvePdfPathFromDisk(folio);
        final bool localPdfFile = !esPendienteFirma &&
            localPdf != null &&
            File(localPdf).existsSync() &&
            File(localPdf).lengthSync() > 500;

        // Comprobar existencia real de PDF sin descargar blobs Base64 en listado
        final bool tienePdfRemoto = !esPendienteFirma &&
            ((remota['tiene_pdf'] == true || remota['tiene_pdf'] == 1) ||
                (remota['has_pdf'] == true || remota['has_pdf'] == 1) ||
                (pdfUrl != null && pdfUrl.isNotEmpty && !pdfUrl.contains('null') && !pdfUrl.contains('404')));
        final bool tienePdf = localPdfFile || tienePdfRemoto;

        final int hasPdfVal = tienePdf ? 1 : 0;
        final String estatusFinal = esPendienteFirma
            ? 'PENDIENTE_FIRMA'
            : (tienePdf
                ? (estatusRemoto.isNotEmpty ? estatusRemoto : 'Cerrado')
                : (estatusRemoto.isNotEmpty ? estatusRemoto : 'Asignada'));
        final String estadoFinal = esPendienteFirma
            ? 'PENDIENTE_FIRMA'
            : (tienePdf
                ? 'COMPLETADA_DIGITAL'
                : (estadoRemotoRaw.isNotEmpty ? estadoRemotoRaw : 'PROCESO'));
        final String tecnicoFinal = (remota['tecnico'] ?? remota['tecnico_nombre'] ?? '').toString();
        final String modalidadFinal = (remota['modalidad'] ?? 'Digital').toString();
        final String? pdfUrlFinal = tienePdf ? pdfUrl : null;
        final int pendienteFirmaInt = esPendienteFirma ? 1 : 0;
        final int? recabaIdVal = int.tryParse('${remota['tecnico_recaba_firma_id'] ?? ''}');
        final String? recabaNomVal = remota['tecnico_recaba_firma_nombre']?.toString().trim();
        final String? asignadoFirmaPorVal = remota['asignado_firma_por']?.toString().trim();
        final String? fechaAsigFirmaVal = remota['fecha_asignacion_firma']?.toString().trim();
        final String? firmaRecabadaPorVal = remota['firma_recabada_por']?.toString().trim();
        final String? firmaTecRemota = (remota['firma_tecnico'] ?? remota['firma_tecnico_b64'])?.toString().trim();

        final rawIdTec = int.tryParse(remota['id_tecnico']?.toString() ?? remota['tecnico_id']?.toString() ?? '');
        int? idTecnicoVal = rawIdTec;
        if (idTecnicoVal == null || idTecnicoVal <= 0) {
          final tecNorm = normalizarTexto(tecnicoFinal);
          if (tecNorm.contains('nestor')) idTecnicoVal = 9;
          else if (tecNorm.contains('terrazas')) idTecnicoVal = 10;
          else if (tecNorm.contains('guevara') || tecNorm.contains('daikki')) idTecnicoVal = 8;
          else if (tecNorm.contains('fernando')) idTecnicoVal = 4;
          else if (tecNorm.contains('segovia') || tecNorm.contains('alessandro')) idTecnicoVal = 7;
          else if (tecNorm.contains('jimenez') || tecNorm.contains('jhonny')) idTecnicoVal = 44;
          else if (tecNorm.contains('landaverde')) idTecnicoVal = 171;
          else if (tecNorm.contains('adriana')) idTecnicoVal = 11;
          else if (tecNorm.contains('jessica')) idTecnicoVal = 1;
          else if (tecNorm.contains('ivan')) idTecnicoVal = 2;
        }

        String? partidasVal;
        final rawPartidas = remota['partidas'] ?? remota['refacciones'] ?? remota['items'];
        if (rawPartidas is String && rawPartidas.trim().isNotEmpty) {
          partidasVal = rawPartidas;
        } else if (rawPartidas is List && rawPartidas.isNotEmpty) {
          partidasVal = jsonEncode(rawPartidas);
        } else if (remota['datos_tecnicos_json'] != null) {
          try {
            final dtObj = remota['datos_tecnicos_json'] is String
                ? jsonDecode(remota['datos_tecnicos_json'])
                : remota['datos_tecnicos_json'];
            if (dtObj is Map) {
              final cand = dtObj['partidas'] ?? dtObj['refacciones'] ?? dtObj['items'];
              if (cand is List) {
                partidasVal = jsonEncode(cand);
              } else if (cand is String) {
                partidasVal = cand;
              }
            }
          } catch (_) {}
        }
        final String? tipoDocVal = (remota['tipo_documento'] ?? (folio.toUpperCase().startsWith('OSOCC') ? 'OSOCC' : (folio.toUpperCase().startsWith('OSOB') ? 'OSOB' : (folio.startsWith('RMA') ? 'RMA' : (folio.startsWith('RE') ? 'RE' : (folio.startsWith('LP') ? 'LP' : (folio.startsWith('LV') ? 'LV' : 'OS')))))))?.toString();
        final String? dtVal = remota['datos_tecnicos_json']?.toString();

        // 1. UPDATE directo en 'ordenes' (mediante trigger INSTEAD OF UPDATE) exactamente como pide el spec
        try {
          await sqldb.rawUpdate('''
            UPDATE ordenes 
            SET estatus = ?, 
                tecnico = ?, 
                has_pdf = ?, 
                pdf_url = ?, 
                modalidad = ?,
                sync_status = 'Sincronizado'
            WHERE folio = ?
          ''', [
            estatusFinal,
            tecnicoFinal,
            hasPdfVal,
            pdfUrlFinal,
            modalidadFinal,
            folio,
          ]);
        } catch (e) {
          debugPrint('[Sync PULL rawUpdate ordenes] Error: $e');
        }

        final int srvCorreoEnv = (remota['correo_enviado'] == true || remota['correo_enviado'] == 1 || remota['correo_enviado'] == '1' || remota['email_enviado'] == true || remota['email_enviado'] == 1 || remota['email_enviado'] == '1') ? 1 : 0;
        final String? srvCorreoDest = (remota['correo_destino'] ?? remota['correo_cliente'])?.toString().trim();
        final String srvCorreoCc = (remota['correo_cc']?.toString().trim().isNotEmpty == true)
            ? remota['correo_cc'].toString().trim()
            : 'recepcion@basculaspesa.com.mx';
        final String srvFechaCorreo = formatearFechaHoraMexico(
          remota['fecha_envio_correo'] ?? remota['fecha_envio_email'],
        );

        final int? srvId = int.tryParse('${remota['id'] ?? ''}');
        final String? srvFecha = remota['fecha']?.toString();
        final String? srvDireccion = remota['direccion']?.toString();

        // 2. UPDATE directo en ordenes_servicio
        final updatedCount = await sqldb.rawUpdate('''
          UPDATE ordenes_servicio 
          SET id = COALESCE(?, id),
              fecha = COALESCE(NULLIF(?, ''), fecha),
              direccion = COALESCE(NULLIF(?, ''), direccion),
              estatus = ?, 
              estado = CASE WHEN ? = 1 THEN 'COMPLETADA_DIGITAL' ELSE COALESCE(?, estado) END,
              tecnico = ?, 
              id_tecnico = COALESCE(?, id_tecnico),
              has_pdf = ?, 
              pdf_url = ?, 
              modalidad = ?,
              sync_status = 'Sincronizado',
              sync_check_status = CASE WHEN ? = 1 THEN 'SUBIDA_SERVIDOR' ELSE sync_check_status END,
              is_synced = 1,
              is_dirty = 0,
              needs_push = 0,
              partidas = COALESCE(?, partidas),
              tipo_documento = COALESCE(?, tipo_documento),
              cantidad_celdas = COALESCE(?, cantidad_celdas),
              celdas_json = CASE WHEN ? = 1 THEN celdas_json ELSE COALESCE(?, celdas_json) END,
              datos_tecnicos_json = CASE WHEN ? = 1 THEN datos_tecnicos_json ELSE COALESCE(?, datos_tecnicos_json) END,
              correo_enviado = CASE WHEN ? = 1 THEN 1 ELSE COALESCE(correo_enviado, 0) END,
              email_enviado = CASE WHEN ? = 1 THEN 1 ELSE COALESCE(email_enviado, 0) END,
              correo_destino = COALESCE(NULLIF(?, ''), correo_destino, correo_cliente),
              correo_cliente = COALESCE(NULLIF(?, ''), correo_cliente, correo_destino),
              correo_cc = COALESCE(NULLIF(?, ''), correo_cc, 'recepcion@basculaspesa.com.mx'),
              fecha_envio_correo = COALESCE(NULLIF(?, ''), fecha_envio_correo, fecha_envio_email),
              fecha_envio_email = COALESCE(NULLIF(?, ''), fecha_envio_email, fecha_envio_correo),
              pendiente_firma = ?,
              tecnico_recaba_firma_id = ?,
              tecnico_recaba_firma_nombre = NULLIF(?, ''),
              asignado_firma_por = COALESCE(NULLIF(?, ''), asignado_firma_por),
              fecha_asignacion_firma = COALESCE(NULLIF(?, ''), fecha_asignacion_firma),
              firma_recabada_por = COALESCE(NULLIF(?, ''), firma_recabada_por),
              firma_tecnico = COALESCE(NULLIF(?, ''), firma_tecnico)
          WHERE folio_os = ? OR folio = ?
        ''', [
          srvId,
          srvFecha ?? '',
          srvDireccion ?? '',
          estatusFinal,
          hasPdfVal,
          estadoFinal,
          tecnicoFinal,
          idTecnicoVal,
          hasPdfVal,
          pdfUrlFinal,
          modalidadFinal,
          hasPdfVal,
          partidasVal,
          tipoDocVal,
          int.tryParse('${remota['cantidad_celdas'] ?? ''}'),
          tieneParcialPendiente ? 1 : 0,
          remota['celdas_json']?.toString(),
          tieneParcialPendiente ? 1 : 0,
          dtVal,
          srvCorreoEnv,
          srvCorreoEnv,
          srvCorreoDest ?? '',
          srvCorreoDest ?? '',
          srvCorreoCc,
          srvFechaCorreo,
          srvFechaCorreo,
          pendienteFirmaInt,
          recabaIdVal,
          recabaNomVal ?? '',
          asignadoFirmaPorVal ?? '',
          fechaAsigFirmaVal ?? '',
          firmaRecabadaPorVal ?? '',
          firmaTecRemota ?? '',
          folio,
          folio,
        ]);

        // Si la orden viene en ASIGNADA / En Proceso (no cerrada) y el servidor trae datos de instrumento vacíos,
        // sobrescribir las columnas locales incluso si vienen vacías ('') o null y limpiar borrador viejo,
        // EXCEPTO cuando hay datos parciales de instrumento pendientes de subir.
        if (hasPdfVal == 0 && !tieneParcialPendiente && !esPendienteFirma) {
          final String srvMarca = (remota['marca'] ?? '').toString().trim();
          final String srvModelo = (remota['modelo'] ?? '').toString().trim();
          final String srvNs = (remota['ns'] ?? remota['serie'] ?? '').toString().trim();
          final String srvIdEq = (remota['id_equipo'] ?? '').toString().trim();
          final String srvUbic = (remota['ubicacion'] ?? '').toString().trim();
          final String srvTipoInst = (remota['tipo_instrumento'] ?? '').toString().trim();
          final bool srvLimpio = (dtVal != null && dtVal.contains('instrumento_limpio_manual')) ||
              (srvMarca.isEmpty && srvModelo.isEmpty && srvTipoInst.isEmpty);
          if (srvLimpio) {
            try {
              await sqldb.rawUpdate('''
                UPDATE ordenes_servicio
                SET marca = ?,
                    modelo = ?,
                    ns = ?,
                    id_equipo = ?,
                    ubicacion = ?,
                    tipo_instrumento = ?,
                    alcance_max = NULL,
                    div_minima = NULL,
                    instrumento_capacidad = '',
                    instrumento_division = '',
                    aplica_excentricidad = 1,
                    usa_sustitucion = 0
                WHERE (folio_os = ? OR folio = ?)
                  AND UPPER(COALESCE(estado, '')) NOT IN ('CERRADO','CERRADA','COMPLETADA','COMPLETADA_DIGITAL','COMPLETADA_FISICA','FIRMADA')
                  AND COALESCE(pdf_path_local, '') = ''
              ''', [srvMarca, srvModelo, srvNs, srvIdEq, srvUbic, srvTipoInst, folio, folio]);
              await sqldb.delete('borradores_captura', where: 'folio_os = ?', whereArgs: [folio]);
            } catch (e) {
              debugPrint('[Sync PULL] Limpieza de instrumento vacío ($folio): $e');
            }
          }
        }

        if (updatedCount == 0) {
          await sqldb.insert('ordenes_servicio', {
            'id': srvId,
            'folio_os': folio,
            'folio': folio,
            'fecha': srvFecha,
            'estatus': estatusFinal,
            'estado': estadoFinal,
            'tecnico': tecnicoFinal,
            'id_tecnico': idTecnicoVal,
            'cliente': (remota['cliente'] ?? remota['cliente_nombre'] ?? '').toString(),
            'sucursal': (remota['sucursal'] ?? remota['sucursal_nombre'] ?? '').toString(),
            'direccion': srvDireccion,
            'tipo_servicio': (remota['tipo_servicio'] ?? remota['tipo_servicio_nombre'] ?? '').toString(),
            'has_pdf': hasPdfVal,
            'pdf_url': pdfUrlFinal,
            'modalidad': modalidadFinal,
            'sync_status': 'Sincronizado',
            'sync_check_status': tienePdf ? 'SUBIDA_SERVIDOR' : 'ASIGNADA',
            'is_synced': 1,
            'is_dirty': 0,
            'needs_push': 0,
            'partidas': partidasVal,
            'tipo_documento': tipoDocVal,
            if (remota['cantidad_celdas'] != null) 'cantidad_celdas': int.tryParse('${remota['cantidad_celdas']}') ?? 1,
            if (remota['celdas_json'] != null) 'celdas_json': remota['celdas_json'].toString(),
            'datos_tecnicos_json': dtVal,
            'pendiente_firma': pendienteFirmaInt,
            if (recabaIdVal != null) 'tecnico_recaba_firma_id': recabaIdVal,
            if (recabaNomVal != null && recabaNomVal.isNotEmpty) 'tecnico_recaba_firma_nombre': recabaNomVal,
            if (asignadoFirmaPorVal != null && asignadoFirmaPorVal.isNotEmpty) 'asignado_firma_por': asignadoFirmaPorVal,
            if (fechaAsigFirmaVal != null && fechaAsigFirmaVal.isNotEmpty) 'fecha_asignacion_firma': fechaAsigFirmaVal,
            if (firmaRecabadaPorVal != null && firmaRecabadaPorVal.isNotEmpty) 'firma_recabada_por': firmaRecabadaPorVal,
            if (firmaTecRemota != null && firmaTecRemota.isNotEmpty) 'firma_tecnico': firmaTecRemota,
            'updated_at': remota['updated_at']?.toString() ?? DateTime.now().toUtc().toIso8601String(),
          });
        }
      }

      // Solo DESPUÉS de confirmar que se insertaron registros con éxito, actualizar en UTC:
      if (insertedCount > 0) {
        await prefs.setString('last_sync_timestamp', DateTime.now().toUtc().toIso8601String());
        await db.setLastSyncTime(DateTime.now().toUtc());
      }

      // ── Refrescar dashboard incondicionalmente desde SQLite ──────────────
      await cargarOrdenes();

      return insertedCount;

    } catch (e, st) {
      debugPrint('[Sync PULL] ERROR: $e\n$st');
      rethrow;
    }
  }




  // ── Push firmas pendientes (concurrente con Future.wait) ─────────────────

  Future<void> _pushFirmasPendientes() async {
    final db         = LocalDbService.instance;
    final firmasPend = await db.getFirmasPendientes();

    if (firmasPend.isEmpty) {
      debugPrint('[Sync PUSH Firmas] Sin firmas pendientes — skip');
      return;
    }

    debugPrint('[Sync PUSH Firmas] ${firmasPend.length} firmas → subida concurrente (timeout 10s/firma)');

    // Subida paralela de todas las firmas pendientes con aislamiento total por ítem
    await Future.wait(
      firmasPend.map((f) async {
        try {
          await ApiService.instance.pushFirmas(
            f['folio_os'] as String,
            f['firma_tecnico'] as String,
            f['firma_cliente'] as String,
            nombreIng: f['nombre_ing'] as String? ?? '',
            puestoIng: f['puesto_ing'] as String? ?? '',
          ).timeout(
            const Duration(seconds: 10),
            onTimeout: () {
              debugPrint('[Sync] TIMEOUT 10s al subir firma para ${f['folio_os']}');
              throw TimeoutException('Timeout 10s al subir firma para ${f['folio_os']}');
            },
          );
          await db.markFirmaSincronizada(f['local_id'] as int);
        } catch (e) {
          debugPrint('[Sync PUSH Firmas] Error aislado en ${f['folio_os']}: $e');
        }
      }),
      eagerError: false,
    );
  }

  // ── Sincronización Catálogo Dinámico Marcas / Modelos ─────────────────────

  Future<void> _pushMarcasModelos() async {
    try {
      final db = LocalDbService.instance;
      final localPairs = await db.getAllMarcasModelos();
      if (localPairs.isNotEmpty) {
        await ApiService.instance.pushMarcasModelos(localPairs);
      }
    } catch (e) {
      debugPrint('[Sync] Error _pushMarcasModelos: $e');
    }
  }

  Future<void> _pullMarcasModelos() async {
    try {
      final db = LocalDbService.instance;
      final remoteList = await ApiService.instance.getMarcasModelos();
      if (remoteList.isNotEmpty) {
        final count = await db.insertMarcasModelosBatch(remoteList);
        debugPrint('[Sync] PULL Marcas/Modelos: $count registros actualizados en SQLite local');
      }
    } catch (e) {
      debugPrint('[Sync] Error _pullMarcasModelos: $e');
    }
  }


  // ── Guardado Parcial de Equipo (Sin Finalizar) + Catálogos Admin ─────────

  /// Guarda inmediatamente los datos de instrumento (y CCA/DVE) en SQLite local,
  /// actualiza en tiempo real el Dashboard en memoria y envía `PATCH /api/ordenes/{folio}/instrumento`
  /// (o encola automáticamente en modo offline) manteniendo la orden abierta (`En Proceso`).
  /// Retorna `true` si ya quedó sincronizado con el servidor, `false` si quedó guardado offline en cola.
  Future<bool> guardarYSincronizarInstrumentoParcial(
    String folio,
    Map<String, dynamic> datos, {
    int? localId,
  }) async {
    final folioKey = folio.trim();
    if (folioKey.isEmpty) return false;
    final db = LocalDbService.instance;

    final updates = await db.guardarInstrumentoParcialLocal(
      folioKey,
      datos,
      localId: localId,
      encolarSync: true,
    );
    if (updates.isNotEmpty) {
      updateLocalOrder(folioKey, updates);
    }

    try {
      final onlineOk = await ApiService.instance
          .patchInstrumentoOrden(folioKey, {
            'folio_os': folioKey,
            ...datos,
          })
          .timeout(const Duration(seconds: 12), onTimeout: () => false);
      if (onlineOk) {
        await db.eliminarDeColaInstrumentoParcial(folioKey);
        await _refreshPending();
        notifyListeners();
        return true;
      }
    } catch (e) {
      debugPrint('[Sync] Guardado parcial offline para $folioKey (en cola): $e');
    }
    await _refreshPending();
    notifyListeners();
    return false;
  }

  Future<int> _pushInstrumentosParcialesPendientes() async {
    final db = LocalDbService.instance;
    final cola = await db.getColaInstrumentoParcial();
    if (cola.isEmpty) return 0;
    int enviados = 0;
    for (final row in cola) {
      final folio = (row['folio_os'] ?? '').toString().trim();
      final rawJson = (row['payload_json'] ?? '').toString().trim();
      if (folio.isEmpty || rawJson.isEmpty) continue;
      try {
        final payload = jsonDecode(rawJson) as Map<String, dynamic>;
        final ok = await ApiService.instance
            .patchInstrumentoOrden(folio, payload, timeout: const Duration(seconds: 10));
        if (ok) {
          await db.eliminarDeColaInstrumentoParcial(folio);
          enviados++;
        }
      } catch (e) {
        debugPrint('[Sync PUSH Parcial] Falló reintento para $folio: $e');
      }
    }
    return enviados;
  }

  /// Sincroniza explícitamente todos los catálogos completos de Administración
  /// (clientes + direcciones/sucursales + técnicos + historial de instrumentos).
  Future<bool> sincronizarCatalogosAdmin() => _pullAdminCatalogos();

  Future<bool> _pullAdminCatalogos() async {
    try {
      final data = await ApiService.instance.getAdminCatalogos();
      if (data != null && data.isNotEmpty) {
        await LocalDbService.instance.guardarCatalogosAdmin(data);
        await LocalDbService.instance.setLastCatalogSyncTime(DateTime.now().toUtc());
        try {
          await _pullEquiposCliente().timeout(const Duration(seconds: 18));
        } catch (_) {}
        return true;
      }
    } catch (e) {
      debugPrint('[Sync] _pullAdminCatalogos error: $e');
    }
    return false;
  }

  Future<bool> _pullEquiposCliente() async {
    try {
      final data = await ApiService.instance.getSyncEquipos();
      if (data != null && data['equipos'] is List) {
        await LocalDbService.instance.upsertEquiposDesdeSync(
          data['equipos'] as List,
          (data['historial'] is List) ? data['historial'] as List : const [],
        );
        return true;
      }
    } catch (e) {
      debugPrint('[Sync] _pullEquiposCliente error: $e');
    }
    return false;
  }

  // ── Utilidades ────────────────────────────────────────────────────────────

  Future<void> _refreshPending() async {
    final osPend = await LocalDbService.instance.getPendingCount();
    final parciales = await LocalDbService.instance.getFoliosEnColaInstrumentoParcial();
    _pending = osPend + parciales.length;
    notifyListeners();
  }

  void _setState(SyncState s, String msg) {
    _state   = s;
    _message = msg;
    notifyListeners();
  }

  static double? _extractCargaPush(
    Map<String, dynamic> os,
    String osKey,
    dynamic rowsRaw,
    List<String> rowKeys,
  ) {
    final direct = osKey == 'valor_excentricidad'
        ? double.tryParse('${os['valor_excentricidad'] ?? os['carga_excentricidad'] ?? ''}'.replaceAll(',', '.').trim())
        : double.tryParse('${os['valor_repetibilidad'] ?? ''}'.replaceAll(',', '.').trim());
    if (direct != null && direct > 0) return direct;
    if (rowsRaw is List) {
      for (final item in rowsRaw) {
        if (item is Map) {
          for (final rk in rowKeys) {
            final v = double.tryParse('${item[rk] ?? ''}'.replaceAll(',', '.').trim());
            if (v != null && v > 0) return v;
          }
        }
      }
    }
    return null;
  }

  dynamic _decodeJson(dynamic raw) {
    if (raw == null || raw == '') return [];
    if (raw is List) return raw;
    try {
      return jsonDecode(raw as String);
    } catch (_) {
      return [];
    }
  }
}