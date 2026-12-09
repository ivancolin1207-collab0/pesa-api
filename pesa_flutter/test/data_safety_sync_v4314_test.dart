import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:pesa_tablet/screens/os_list_screen.dart';
import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Blindaje Anti-Pérdida v4.3.14+177', () {
    late Directory tempDir;

    setUp(() {
      SharedPreferences.setMockInitialValues({});
      tempDir = Directory.systemTemp.createTempSync('pesa_v4314_test_');
      LocalDbService.testBackupDirOverride = tempDir;
    });

    tearDown(() {
      LocalDbService.testBackupDirOverride = null;
      try {
        if (tempDir.existsSync()) tempDir.deleteSync(recursive: true);
      } catch (_) {}
    });

    test('NEVER-WIPE en Pull conserva orden firmada, lecturas y dirty flags', () {
      final local = <String, dynamic>{
        'folio_os': 'OS-26-855',
        'estado': 'FIRMADA',
        'estatus': 'Cerrado',
        'is_dirty': 1,
        'needs_push': 1,
        'sync_status': 'PENDIENTE',
        'pdf_path_local': '/tmp/OS-26-855.pdf',
        'firma_tecnico': 'iVBOR_TEC_REAL',
        'firma_cliente': 'iVBOR_CLI_REAL',
        'nombre_ing': 'Ing. Carlos',
        'rep_json': '[{"carga":500,"lectura_inicial":500,"lectura_final":500}]',
        'datos_tecnicos_json': '{"repetibilidad":[{"carga":500}]}',
      };

      final serverStale = <String, dynamic>{
        'folio_os': 'OS-26-855',
        'estado': 'ASIGNADA',
        'estatus': 'Asignada',
        'is_dirty': 0,
        'needs_push': 0,
        'firma_cliente': '',
        'firma_tecnico': '',
        'rep_json': '[]',
        'datos_tecnicos_json': '{}',
      };

      final merged = LocalDbService.mergeServerOrderPreservingLocal(local, serverStale);
      expect(merged['estado'], equals('FIRMADA'));
      expect(merged['estatus'], equals('Cerrado'));
      expect(merged['is_dirty'], equals(1));
      expect(merged['needs_push'], equals(1));
      expect(merged['firma_cliente'], equals('iVBOR_CLI_REAL'));
      expect(merged['firma_tecnico'], equals('iVBOR_TEC_REAL'));
      expect(merged['rep_json'], contains('500'));
      expect(merged['datos_tecnicos_json'], contains('repetibilidad'));
    });

    test('NEVER-WIPE protege orden PENDIENTE_FIRMA con needs_push=1 frente a PROCESO', () {
      final local = <String, dynamic>{
        'folio_os': 'OS-26-856',
        'estado': 'PENDIENTE_FIRMA',
        'estatus': 'PENDIENTE_FIRMA',
        'needs_push': 1,
        'is_dirty': 1,
        'exc_json': '[{"pos":1,"lectura":200}]',
      };
      final server = <String, dynamic>{
        'folio_os': 'OS-26-856',
        'estado': 'PROCESO',
        'estatus': 'Asignada',
        'needs_push': 0,
        'is_dirty': 0,
        'exc_json': '[]',
      };

      final merged = LocalDbService.mergeServerOrderPreservingLocal(local, server);
      expect(merged['estado'], equals('PENDIENTE_FIRMA'));
      expect(merged['estatus'], equals('PENDIENTE_FIRMA'));
      expect(merged['needs_push'], equals(1));
      expect(merged['exc_json'], contains('200'));
    });

    test('Respaldo de emergencia JSON en disco se crea antes de HTTP y se limpia al confirmar', () async {
      final file = await LocalDbService.instance.guardarRespaldoEmergenciaLocal(
        'OS-26-999',
        {
          'estado': 'COMPLETADA_DIGITAL',
          'firma_cliente': 'SIG_BASE64_TEST',
          'nombre_ing': 'Ing. Prueba',
        },
      );
      expect(file, isNotNull);
      expect(file!.existsSync(), isTrue);

      final loaded = await LocalDbService.instance.leerRespaldoEmergenciaLocal('OS-26-999');
      expect(loaded, isNotNull);
      expect(loaded!['firma_cliente'], equals('SIG_BASE64_TEST'));
      expect(loaded['estado'], equals('COMPLETADA_DIGITAL'));

      final list = await LocalDbService.instance.listarRespaldosEmergenciaLocal();
      expect(list.length, equals(1));

      await LocalDbService.instance.eliminarRespaldoEmergenciaLocal('OS-26-999');
      expect(file.existsSync(), isFalse);
      final afterDelete = await LocalDbService.instance.leerRespaldoEmergenciaLocal('OS-26-999');
      expect(afterDelete, isNull);
    });

    test('Push-before-Pull: performSync siempre ejecuta PUSH antes de PULL', () async {
      final events = <String>[];
      final sync = SyncService.forTest(
        isAuthenticated: () => true,
        pingServer: () async => true,
        userRole: () => 'tecnico',
        username: () => 'alan.terrazas',
        pushPending: () async {
          events.add('push');
          return 2;
        },
        pullOrders: (_) async {
          events.add('pull');
          return <Map<String, dynamic>>[];
        },
        pullCampoCatalogos: () async => {'clientes': [], 'sucursales': []},
      );

      await sync.performSync(forceFull: true);
      expect(events, containsAllInOrder(['push', 'pull']));
      expect(events.indexOf('push'), lessThan(events.indexOf('pull')));
    });

    testWidgets('PendientesSubidaBanner muestra alerta y ejecuta Subir ahora (Claro y Oscuro)', (tester) async {
      bool uploadedTapped = false;
      for (final brightness in [Brightness.light, Brightness.dark]) {
        uploadedTapped = false;
        await tester.pumpWidget(
          MaterialApp(
            theme: ThemeData(brightness: brightness),
            home: Scaffold(
              body: PendientesSubidaBanner(
                count: 2,
                syncing: false,
                onUploadNow: () => uploadedTapped = true,
              ),
            ),
          ),
        );

        expect(find.text('Tienes 2 orden(es) firmada(s) pendientes de subir al servidor'), findsOneWidget);
        expect(find.text('Subir ahora'), findsOneWidget);
        await tester.tap(find.text('Subir ahora'));
        await tester.pump();
        expect(uploadedTapped, isTrue);
      }

      // Con count == 0 no debe mostrarse
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: PendientesSubidaBanner(
              count: 0,
              syncing: false,
              onUploadNow: () {},
            ),
          ),
        ),
      );
      expect(find.byKey(const Key('pendientes_subida_banner')), findsNothing);
    });
  });
}
