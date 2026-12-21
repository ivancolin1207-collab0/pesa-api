// lib/main.dart — Punto de entrada de la app PESA Tablet
// Flutter 3.22+  —  Servicios PESA v2.0
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'theme/pesa_theme.dart';
import 'services/auth_service.dart';
import 'services/sync_service.dart';
import 'services/local_db_service.dart';
import 'services/config_service.dart';
import 'services/api_service.dart';
import 'services/mi_calidad_service.dart';
import 'services/solicitudes_firma_service.dart';
import 'screens/login_screen.dart';
import 'screens/os_list_screen.dart';
import 'screens/captura_screen.dart';
import 'screens/firma_screen.dart';
import 'screens/settings_screen.dart';
import 'screens/attach_scan_screen.dart';
import 'screens/catalogos_screen.dart';
import 'screens/nuevo_doc_screen.dart';
import 'screens/buscar_historial_screen.dart';
import 'screens/control_recepcion_screen.dart';
import 'screens/mi_firma_screen.dart';
import 'screens/recabar_firmas_screen.dart';
import 'screens/informes_ajuste_screen.dart';
import 'screens/basculas_celdas_screen.dart';
import 'screens/mi_calidad_screen.dart';
import 'screens/pdf_viewer_screen.dart';
import 'screens/remision_captura_screen.dart';
import 'screens/revision_bascula_screen.dart';
import 'screens/observaciones_bascula_screen.dart';
import 'screens/observaciones_celda_screen.dart';
import 'screens/osoi_form_screen.dart';
import 'screens/osocs_form_screen.dart';
import 'screens/levantamiento_proyecto_screen.dart';
import 'screens/levantamiento_metrologico_screen.dart';
import 'widgets/captura_firma_tecnico_dialog.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();

  await SystemChrome.setPreferredOrientations([
    DeviceOrientation.portraitUp,
    DeviceOrientation.portraitDown,
    DeviceOrientation.landscapeLeft,
    DeviceOrientation.landscapeRight,
  ]);

  // Cargar preferencia de Modo Nocturno (default obligatorio: ThemeMode.system)
  try {
    await ThemeController.instance.load();
  } catch (e) {
    debugPrint('[PESA] Tema por defecto ThemeMode.system ($e)');
  }

  // Inicializar SQLite local
  try {
    await LocalDbService.instance.init();
  } catch (e, st) {
    debugPrint('[PESA] ERROR al inicializar SQLite: $e\n$st');
  }

  // Cargar configuración de red (aislado de token recovery para evitar saltos por Keystore)
  try {
    final cfg       = ConfigService.instance;
    final serverUrl = await cfg.getServerUrl();
    final connTmo   = await cfg.getConnTimeout();
    final syncTmo   = await cfg.getSyncTimeout();

    ApiService.instance.setBaseUrl(serverUrl);
    ApiService.instance.setTimeouts(
      connTimeout: Duration(seconds: connTmo.clamp(3, 60)),
      syncTimeout: Duration(seconds: syncTmo.clamp(10, 90)),
    );
  } catch (e, st) {
    ApiService.instance.setBaseUrl(ConfigService.defaultServerUrl);
    debugPrint('[PESA] ERROR al cargar config (usando default Render): $e\n$st');
  }

  // Restaurar JWT guardado → habilita auto-login
  try {
    await ApiService.instance.loadSavedToken();
    debugPrint('[PESA] URL base: ${ApiService.instance.baseUrl}');
    debugPrint('[PESA] Token: ${ApiService.instance.isAuthenticated ? "OK" : "NO (login requerido)"}');
  } catch (e, st) {
    debugPrint('[PESA] ERROR al restaurar token: $e\n$st');
  }

  runApp(const PesaTabletApp());
}

class PesaTabletApp extends StatelessWidget {
  const PesaTabletApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MultiProvider(
      providers: [
        ChangeNotifierProvider(create: (_) => AuthService()),
        ChangeNotifierProvider(create: (_) => SyncService()),
        ChangeNotifierProvider(create: (_) => MiCalidadService()),
        ChangeNotifierProvider(create: (_) => SolicitudesFirmaService()),
      ],
      child: ValueListenableBuilder<ThemeMode>(
        valueListenable: ThemeController.instance,
        builder: (_, themeMode, __) => MaterialApp.router(
          title: 'Básculas PESA',
          debugShowCheckedModeBanner: false,
          theme: PesaTheme.lightTheme,
          darkTheme: PesaTheme.darkTheme,
          themeMode: themeMode,
          routerConfig: _router,
        ),
      ),
    );
  }
}

// ── Router declarativo ─────────────────────────────────────────────────────
final _router = GoRouter(
  initialLocation: '/splash',
  routes: [
    // Splash — verifica sesión guardada
    GoRoute(
      path: '/splash',
      builder: (ctx, state) => const _SplashScreen(),
    ),
    GoRoute(
      path: '/login',
      builder: (ctx, state) => const LoginScreen(),
    ),
    GoRoute(
      path: '/os',
      builder: (ctx, state) => const OsListScreen(),
    ),
    GoRoute(
      path: '/control-recepcion',
      builder: (ctx, state) => const ControlRecepcionScreen(),
    ),
    GoRoute(
      path: '/captura/:osId',
      builder: (ctx, state) {
        final osId = int.tryParse(state.pathParameters['osId'] ?? '') ?? 0;
        final extra = state.extra as Map<String, dynamic>? ?? {'local_id': osId};
        final String rawFolioUpper = (extra['folio'] ?? extra['folio_os'] ?? extra['folio_rma'] ?? '').toString().trim().toUpperCase();
        final String folioUpper = rawFolioUpper.startsWith('ENT-') ? rawFolioUpper.substring(4) : rawFolioUpper;
        final String tipoDocUpper = (extra['tipo_documento'] ?? '').toString().trim().toUpperCase();
        final String tipoUpper = (extra['tipo_servicio'] ?? '').toString().trim().toUpperCase();

        if ((extra['folio'] == null || extra['folio'].toString().trim().isEmpty) && extra['folio_os'] != null) {
          extra['folio'] = extra['folio_os'];
        }
        if ((extra['folio_os'] == null || extra['folio_os'].toString().trim().isEmpty) && extra['folio'] != null) {
          extra['folio_os'] = extra['folio'];
        }

        if (folioUpper.startsWith('OSOI-') ||
            tipoDocUpper == 'OSOI' ||
            tipoUpper.contains('OSOI') ||
            ((tipoUpper.contains('REVISI') || tipoUpper.contains('OBSERVACION')) && tipoUpper.contains('INDICADOR'))) {
          return OsoiFormScreen(orden: extra);
        } else if (folioUpper.startsWith('OSOCS-') ||
            tipoDocUpper == 'OSOCS' ||
            tipoUpper.contains('OSOCS') ||
            tipoUpper.contains('CAJA SUMADORA') ||
            tipoUpper.contains('CAJAS SUMADORAS')) {
          return OsocsFormScreen(orden: extra);
        } else if (folioUpper.startsWith('OSOCC-') ||
            tipoDocUpper == 'OSOCC' ||
            tipoUpper.contains('OSOCC') ||
            tipoUpper.contains('OBSERVACIONES CELDA') ||
            (tipoUpper.contains('DIAGNOSTICO') && tipoUpper.contains('CELDA')) ||
            (tipoUpper.contains('DIAGNÓSTICO') && tipoUpper.contains('CELDA'))) {
          return ObservacionesCeldaScreen(orden: extra);
        } else if (folioUpper.startsWith('OSOB-') ||
            tipoDocUpper == 'OSOB' ||
            tipoUpper.contains('OSOB') ||
            tipoUpper.contains('OBSERVACION') ||
            (!folioUpper.startsWith('OS-') &&
                !folioUpper.startsWith('RMA-') &&
                !folioUpper.startsWith('RE-') &&
                (tipoUpper.contains('INSPECCION') || tipoUpper.contains('INSPECCIÓN')))) {
          return ObservacionesBasculaScreen(orden: extra);
        } else if (folioUpper.startsWith('RMA-') ||
            tipoDocUpper == 'RMA' ||
            tipoUpper.contains('REMISI') ||
            tipoUpper.contains('REFACCI')) {
          return RemisionCapturaScreen(orden: extra);
        } else if (folioUpper.startsWith('RE-') ||
            tipoDocUpper == 'RE' ||
            (!folioUpper.startsWith('OS-') && tipoUpper.contains('REVISI'))) {
          return RevisionBasculaScreen(orden: extra);
        } else if (folioUpper.startsWith('LP-') ||
            tipoDocUpper == 'LP' ||
            tipoUpper.contains('PROYECTO')) {
          return LevantamientoProyectoScreen(orden: extra);
        } else if (folioUpper.startsWith('LV-') ||
            tipoDocUpper == 'LV' ||
            tipoUpper.contains('METROL')) {
          return LevantamientoMetrologicoScreen(orden: extra);
        } else {
          return CapturaScreen(osId: osId, osData: extra);
        }
      },
    ),
    GoRoute(
      path: '/firma/:osId',
      builder: (ctx, state) {
        final osId = int.tryParse(state.pathParameters['osId'] ?? '') ?? 0;
        final extra = state.extra as Map<String, dynamic>?;
        return FirmaScreen(osId: osId, capturaData: extra ?? {});
      },
    ),
    GoRoute(
      path: '/settings',
      builder: (ctx, state) => const SettingsScreen(),
    ),
    // ── Módulos de Generación y Búsqueda / Historial ─────────────────────
    GoRoute(
      path: '/formatos',
      builder: (ctx, state) => const NuevoDocScreen(),
    ),
    GoRoute(
      path: '/historial',
      builder: (ctx, state) => const BuscarHistorialScreen(),
    ),
    GoRoute(
      path: '/escaneo',
      builder: (ctx, state) {
        final extra = state.extra as Map<String, dynamic>?;
        return AttachScanScreen(folioOs: extra?['folio_os'] as String?);
      },
    ),
    GoRoute(
      path: '/catalogos',
      builder: (ctx, state) => const CatalogosScreen(),
    ),
    GoRoute(
      path: '/mi-firma',
      builder: (ctx, state) {
        final extra = state.extra is Map ? state.extra as Map : null;
        return MiFirmaScreen(
          solicitadoDesdePc: extra?['solicitado_desde_pc'] == true,
        );
      },
    ),
    GoRoute(
      path: '/recabar-firmas',
      builder: (ctx, state) {
        final extra = state.extra is Map ? state.extra as Map : null;
        final rawId = extra?['usuario_id'];
        final uid = rawId is int ? rawId : int.tryParse('${rawId ?? ''}');
        return RecabarFirmasScreen(initialUsuarioId: uid);
      },
    ),
    GoRoute(
      path: '/informes-ajuste',
      builder: (ctx, state) => const InformesAjusteScreen(),
    ),
    GoRoute(
      path: '/basculas-celdas',
      builder: (ctx, state) => const BasculasCeldasScreen(),
    ),
    GoRoute(
      path: '/mi-calidad',
      builder: (ctx, state) => const MiCalidadScreen(),
    ),
    GoRoute(
      path: '/nuevo-doc',
      builder: (ctx, state) => const NuevoDocScreen(),
    ),
    GoRoute(
      path: '/pdf-viewer',
      builder: (ctx, state) {
        final extra = state.extra as Map<String, dynamic>? ?? {};
        return PdfViewerScreen(
          pdfPath: extra['pdfPath'] as String?,
          pdfBytes: extra['pdfBytes'] as Uint8List?,
          folio: extra['folio'] as String? ?? 'Documento',
        );
      },
    ),
  ],
);

// ── Splash Screen (auto-login) ─────────────────────────────────────────────
class _SplashScreen extends StatefulWidget {
  const _SplashScreen();
  @override
  State<_SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends State<_SplashScreen> {
  String? _splashError; // [FIX] Mostrar errores críticos en pantalla

  @override
  void initState() {
    super.initState();
    _checkSession();
  }

  Future<void> _checkSession() async {
    // Breve pausa para mostrar el splash
    await Future.delayed(const Duration(milliseconds: 800));
    if (!mounted) return;

    final auth = context.read<AuthService>();

    // ── Paso 1: si ya hay token válido en memoria → cargar sesión ──────────
    if (ApiService.instance.isAuthenticated) {
      try {
        await auth.loadSession();
      } catch (e, st) {
        debugPrint('[SPLASH] ERROR al cargar sesion: $e\n$st');
      }
    } else {
      // ── Paso 2: sin token en memoria → intentar silentRefresh ───────────
      // Ocurre cuando: app recién instalada en nuevo dispositivo, token expirado,
      // o el token fue rechazado por el servidor en loadSavedToken.
      debugPrint('[SPLASH] Sin token activo — intentando silentRefresh...');
      final refreshed = await ApiService.instance.silentRefresh();
      if (refreshed) {
        debugPrint('[SPLASH] silentRefresh OK — cargando sesión...');
        try {
          await auth.loadSession();
        } catch (e) {
          debugPrint('[SPLASH] Error tras silentRefresh: $e');
        }
      } else {
        // ── Paso 3: silentRefresh falló → intentar login offline automático ─
        // Usar las credenciales guardadas (SharedPreferences + SecureStorage)
        debugPrint('[SPLASH] silentRefresh falló — intentando auto-login offline...');
        try {
          final prefs = await SharedPreferences.getInstance();
          const storage = FlutterSecureStorage(
            aOptions: AndroidOptions(encryptedSharedPreferences: true),
          );
          final savedUser = prefs.getString('pesa_username') ??
              prefs.getString('pesa_cred_user') ??
              await storage.read(key: 'pesa_username');
          final savedPass = prefs.getString('pesa_cred_pass') ??
              await storage.read(key: 'pesa_cred_pass');
          if (savedUser != null && savedPass != null && savedUser.isNotEmpty) {
            final offlineErr = await auth.loginOffline(savedUser, savedPass);
            if (offlineErr == null) {
              debugPrint('[SPLASH] Auto-login offline OK para: $savedUser');
            } else {
              debugPrint('[SPLASH] Auto-login offline falló: $offlineErr');
            }
          }
        } catch (e) {
          debugPrint('[SPLASH] Error en auto-login offline: $e');
        }
      }
    }

    if (!mounted) return;

    // ── Verificar si logramos autenticar por alguna vía ────────────────────
    if (!auth.isAuthenticated) {
      // Ninguna estrategia funcionó → ir al login
      debugPrint('[SPLASH] Sin sesión disponible → Login');
      if (mounted) context.go('/login');
      return;
    }

    if (!mounted) return;

    // ── VERIFICACIÓN DE FIRMA DESDE EL SPLASH ────────────────────────
    final esTecnico = auth.isTecnico;
    final username  = auth.username ?? '';
    // [FIX] Garantizar idTecnico=8 para Daikki19 (Alan Guevara) aunque el
    // JWT antiguo no incluya el claim id_tecnico en el payload.
    final idTecnico = auth.idTecnico
        ?? (username.toLowerCase() == 'daikki19' ? 8 : 0);

    debugPrint('[SPLASH] Sesion: $username | esTecnico=$esTecnico | idTecnico=$idTecnico');

    if (esTecnico && username.isNotEmpty && mounted) {
      try {
        final tieneFirma = await auth.verificarFirmaEnServidor();
        debugPrint('[SPLASH] Tecnico: $username | idTecnico=$idTecnico | tieneFirma: $tieneFirma');
        if (!tieneFirma && mounted) {
          // Mostrar modal BLOQUEANTE antes de abrir el Dashboard
          await CapturFirmaTecnicoDialog.mostrarConSync(
            context,
            username:       username,
            nombreCompleto: auth.nombreCompleto ?? username,
            idTecnico:      idTecnico,
          );
        }
      } catch (e) {
        debugPrint('[SPLASH] Error verificando firma (no bloqueante): $e');
      }
    }

    if (mounted) context.go('/os');
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Scaffold(
      backgroundColor: c.canvas,
      body: Center(child: Column(mainAxisSize: MainAxisSize.min, children: [
        Container(
          padding: const EdgeInsets.all(20),
          decoration: BoxDecoration(
            color: c.brand,
            borderRadius: BorderRadius.circular(20),
          ),
          child: const Icon(Icons.scale, color: Colors.white, size: 48),
        ),
        const SizedBox(height: 20),
        Text('Servicios PESA',
            style: TextStyle(fontSize: 22, fontWeight: FontWeight.w800,
                color: c.textPrimary)),
        const SizedBox(height: 8),
        if (_splashError != null)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 32),
            child: Text(_splashError!,
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13, color: c.brandAccent)),
          )
        else
          Text('Cargando sesión...',
              style: TextStyle(fontSize: 13, color: c.textSecondary)),
        const SizedBox(height: 24),
        if (_splashError == null)
          SizedBox(width: 24, height: 24,
              child: CircularProgressIndicator(
                  strokeWidth: 2, color: c.brandAccent)),
      ])),
    );
  }
}
