// test/tecnico_sync_and_mobile_appbar_v4312_test.dart
import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:pesa_tablet/screens/os_list_screen.dart';
import 'package:pesa_tablet/services/api_service.dart';
import 'package:pesa_tablet/services/config_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/theme/pesa_theme.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('v4.3.12+175 Sync Técnico Nuevo & Clasificación de Errores', () {
    test('TECNICO nuevo con 0 órdenes y catálogos campo queda En línea y NUNCA llama /admin/catalogos', () async {
      bool adminCalled = false;
      bool campoCalled = false;
      final sync = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        username: () => 'nuevo.tecnico',
        pingServer: () async => true,
        pullOrders: (_) async => const <Map<String, dynamic>>[],
        pullCampoCatalogos: () async {
          campoCalled = true;
          return {
            'clientes': List.generate(134, (i) => {'id': i + 1, 'nombre': 'Cliente $i'}),
            'sucursales': List.generate(301, (i) => {'id': i + 1, 'nombre': 'Sucursal $i'}),
          };
        },
        pullAdminCatalogos: () async {
          adminCalled = true;
          throw ApiHttpException(403, '/api/admin/catalogos', 'Forbidden');
        },
        pullEquipos: () async {},
        pullFirma: () async {},
      );

      await sync.performSync();

      expect(campoCalled, isTrue);
      expect(adminCalled, isFalse);
      expect(sync.state, SyncState.success);
      expect(sync.isOffline, isFalse);
      expect(sync.syncedOrdersCount, 0);
      expect(sync.syncedClientesCount, 134);
      expect(sync.syncedSucursalesCount, 301);
      expect(sync.syncSummaryLabel, contains('0 órdenes · 134 clientes · 301 direcciones'));
    });

    test('SocketException y TimeoutException marcan SyncState.offline (Sin conexión real)', () async {
      final syncSock = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => false,
        pullOrders: (_) async => throw const SocketException('Failed host lookup'),
        pullCampoCatalogos: () async => throw const SocketException('Network is unreachable'),
        pullEquipos: () async {},
        pullFirma: () async {},
      );
      await syncSock.performSync();
      expect(syncSock.state, SyncState.offline);
      expect(syncSock.isOffline, isTrue);
      expect(syncSock.lastErrorKind, SyncErrorKind.networkOffline);

      final syncTmo = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => false,
        pullOrders: (_) async => throw TimeoutException('timeout'),
        pullCampoCatalogos: () async => throw TimeoutException('timeout'),
        pullEquipos: () async {},
        pullFirma: () async {},
      );
      await syncTmo.performSync();
      expect(syncTmo.state, SyncState.offline);
      expect(syncTmo.isOffline, isTrue);
      expect(syncTmo.lastErrorKind, SyncErrorKind.networkOffline);
    });

    test('HTTP 403 en bloque secundario no aborta sincronización principal ni marca Sin conexión', () async {
      final sync = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => true,
        pullOrders: (_) async => const <Map<String, dynamic>>[],
        pullCampoCatalogos: () async => {
          'clientes': [
            {'id': 1, 'nombre': 'Cliente Demo'},
          ],
          'sucursales': [
            {'id': 1, 'nombre': 'Planta Matriz'},
          ],
        },
        pullEquipos: () async => throw ApiHttpException(403, '/api/v1/sync/equipos', 'Forbidden'),
        pullFirma: () async => throw ApiHttpException(403, '/api/usuarios/mi-firma', 'Forbidden'),
      );

      await sync.performSync();

      expect(sync.state, SyncState.success);
      expect(sync.isOffline, isFalse);
      expect(sync.syncedClientesCount, 1);
      expect(sync.syncedSucursalesCount, 1);
      expect(sync.syncWarnings, isEmpty);
    });

    test('HTTP 500 se reporta como error de servidor y nunca miente Sin conexión', () async {
      final sync = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => true,
        pullOrders: (_) async => throw ApiHttpException(500, '/api/v1/ordenes', 'Internal Server Error'),
        pullCampoCatalogos: () async => throw ApiHttpException(500, '/api/v1/catalogos/campo', 'Internal Server Error'),
        pullEquipos: () async {},
        pullFirma: () async {},
      );

      await sync.performSync();

      expect(sync.state, SyncState.error);
      expect(sync.isOffline, isFalse);
      expect(sync.lastErrorKind, SyncErrorKind.serverError);
      expect(sync.errorMessage, contains('500'));
      expect(sync.errorMessage!.toLowerCase(), isNot(contains('sin conexión')));
    });

    test('HTTP 401 limpia token inválido, activa sessionExpired y emite evento de sesión', () async {
      bool tokenCleared = false;
      bool expiredEventFired = false;
      final sub = sessionExpiredEvents.stream.listen((_) {
        expiredEventFired = true;
      });
      addTearDown(sub.cancel);

      final sync = SyncService.forTest(
        isAuthenticated: () => true,
        refreshSession: () async => false,
        userRole: () => 'TECNICO',
        pingServer: () async => true,
        pullOrders: (_) async => throw ApiHttpException(401, '/api/v1/ordenes', 'Token inválido'),
        pullCampoCatalogos: () async => const {'clientes': [], 'sucursales': []},
        pullEquipos: () async {},
        pullFirma: () async {},
        clearInvalidToken: () async {
          tokenCleared = true;
        },
      );

      await sync.performSync();
      await Future<void>.delayed(Duration.zero);

      expect(sync.state, SyncState.error);
      expect(sync.isOffline, isFalse);
      expect(sync.sessionExpired, isTrue);
      expect(sync.lastErrorKind, SyncErrorKind.unauthorized);
      expect(tokenCleared, isTrue);
      expect(expiredEventFired, isTrue);
    });

    test('ConfigService.sanitizeServerUrl protege contra localhost/loopback/vacío', () {
      expect(ConfigService.sanitizeServerUrl(null), ConfigService.defaultServerUrl);
      expect(ConfigService.sanitizeServerUrl(''), ConfigService.defaultServerUrl);
      expect(ConfigService.sanitizeServerUrl('http://127.0.0.1:8000'), ConfigService.defaultServerUrl);
      expect(ConfigService.sanitizeServerUrl('http://localhost:8000/'), ConfigService.defaultServerUrl);
      expect(ConfigService.sanitizeServerUrl('http://10.0.2.2:8000'), ConfigService.defaultServerUrl);
      expect(
        ConfigService.sanitizeServerUrl('https://pesa-api-za9i.onrender.com/'),
        'https://pesa-api-za9i.onrender.com',
      );
    });

    test('classifySyncError distingue correctamente red vs HTTP 401/403/500', () {
      expect(classifySyncError(const SocketException('offline')), SyncErrorKind.networkOffline);
      expect(classifySyncError(TimeoutException('timeout')), SyncErrorKind.networkOffline);
      expect(classifySyncError(ApiHttpException(401, '/api/v1/ordenes')), SyncErrorKind.unauthorized);
      expect(classifySyncError(ApiHttpException(403, '/api/admin/catalogos')), SyncErrorKind.forbidden);
      expect(classifySyncError(ApiHttpException(502, '/api/v1/ordenes')), SyncErrorKind.serverError);
    });
  });

  group('v4.3.12+175 Responsive AppBar Celular Angosto (360x800)', () {
    Future<void> verifyMobileHeaderAt(
      WidgetTester tester, {
      required Size size,
      required ThemeData theme,
      required bool isAdmin,
      required bool hideTecnico,
      required SyncState syncState,
    }) async {
      tester.view.physicalSize = size;
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      await tester.pumpWidget(
        MaterialApp(
          theme: theme,
          home: Scaffold(
            body: SafeArea(
              child: Column(
                children: [
                  MobileDashboardHeader(
                    displayName: 'Iván Colín',
                    syncState: syncState,
                    hideTecnico: hideTecnico,
                    isAdmin: isAdmin,
                    puedeVerRepositorio: isAdmin,
                    vistaRepositorio: false,
                    unreadCalidadCount: hideTecnico ? 2 : 0,
                    onOpenMenu: () {},
                    onSync: () {},
                    onCancelSync: () {},
                    onNewDoc: () {},
                    onToggleRepositorio: (_) {},
                    onOpenMiCalidad: () {},
                    onToggleTheme: () {},
                  ),
                ],
              ),
            ),
          ),
        ),
      );
      await tester.pump();

      expect(tester.takeException(), isNull, reason: '0 RenderFlex overflow en $size');

      final titleFinder = find.byKey(const Key('mobile_dashboard_title'));
      expect(titleFinder, findsOneWidget);
      final titleWidget = tester.widget<Text>(titleFinder);
      expect(titleWidget.maxLines, 1);
      expect(titleWidget.softWrap, isFalse);
      expect(titleWidget.overflow, TextOverflow.ellipsis);
      final titleSize = tester.getSize(titleFinder);
      expect(titleSize.height, lessThan(36.0), reason: 'El título jamás debe apilarse verticalmente');

      if (size.width < 480) {
        expect(find.byKey(const Key('mobile_status_dot')), findsOneWidget);
        expect(find.byKey(const Key('dashboard_theme_toggle_mobile')), findsNothing);
      } else {
        expect(find.byKey(const Key('dashboard_theme_toggle_mobile')), findsOneWidget);
      }
    }

    testWidgets('Renderiza 1 sola línea sin overflow en 360x800 Claro/Oscuro (ADMIN y TECNICO)', (tester) async {
      await verifyMobileHeaderAt(
        tester,
        size: const Size(360, 800),
        theme: PesaTheme.lightTheme,
        isAdmin: true,
        hideTecnico: false,
        syncState: SyncState.success,
      );
      await verifyMobileHeaderAt(
        tester,
        size: const Size(360, 800),
        theme: PesaTheme.darkTheme,
        isAdmin: true,
        hideTecnico: false,
        syncState: SyncState.success,
      );
      await verifyMobileHeaderAt(
        tester,
        size: const Size(360, 800),
        theme: PesaTheme.darkTheme,
        isAdmin: false,
        hideTecnico: true,
        syncState: SyncState.offline,
      );
    });

    testWidgets('Renderiza header extendido sin apilar texto en 520x800', (tester) async {
      await verifyMobileHeaderAt(
        tester,
        size: const Size(520, 800),
        theme: PesaTheme.lightTheme,
        isAdmin: true,
        hideTecnico: false,
        syncState: SyncState.success,
      );
    });
  });
}
