import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:pesa_tablet/screens/captura_screen.dart';
import 'package:pesa_tablet/services/auth_service.dart';
import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/theme/pesa_theme.dart';
import 'package:pesa_tablet/widgets/excentricidad_table.dart';

String _extractPdfText(Uint8List pdfBytes) {
  final raw = latin1.decode(pdfBytes, allowInvalid: true);
  final streams = StringBuffer();
  final reg = RegExp(r'stream\r?\n([\s\S]*?)\r?\nendstream');
  for (final m in reg.allMatches(raw)) {
    final chunk = m.group(1);
    if (chunk == null) continue;
    try {
      final inflated = zlib.decode(latin1.encode(chunk));
      streams.writeln(latin1.decode(inflated, allowInvalid: true));
    } catch (_) {
      streams.writeln(chunk);
    }
  }
  final litReg = RegExp(r'\(([^()\\]*(?:\\.[^()\\]*)*)\)');
  final tokens = <String>[];
  for (final m in litReg.allMatches(streams.toString())) {
    final tok = (m.group(1) ?? '')
        .replaceAll(r'\(', '(')
        .replaceAll(r'\)', ')')
        .replaceAll(r'\\', r'\')
        .trim();
    if (tok.isNotEmpty) tokens.add(tok);
  }
  return tokens.join(' ').replaceAll(RegExp(r'\s+'), ' ');
}

Future<Database> _openInMemoryAppDb(Directory tmpDir) async {
  sqfliteFfiInit();
  databaseFactory = databaseFactoryFfi;
  SharedPreferences.setMockInitialValues({});
  LocalDbService.testBackupDirOverride = tmpDir;
  final db = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
  LocalDbService.instance.attachTestDbForTesting(db);
  await LocalDbService.instance.runOnCreateForTest(db, 14);
  await LocalDbService.instance.runOnOpenForTest(db);
  await LocalDbService.instance.ensureAllAuxTablesForTest(db);
  return db;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('v4.3.22+185 Camionera Excentricidad — Borrador, SQLite, Reapertura y PDF', () {
    test('SQLite schema tiene excentricidad_secciones/num_secciones/geometria sin duplicados y NEVER-WIPE las preserva', () async {
      final tmpDir = Directory.systemTemp.createTempSync('pesa_cam_schema_');
      final db = await _openInMemoryAppDb(tmpDir);
      try {
        final colsOs = (await db.rawQuery('PRAGMA table_info(ordenes_servicio)'))
            .map((r) => r['name'].toString().toLowerCase())
            .toList();
        for (final col in const [
          'excentricidad_secciones',
          'num_secciones',
          'secciones_camionera',
          'geometria_excentricidad',
          'geometria_plataforma',
          'geometria_puntos',
        ]) {
          expect(colsOs.contains(col), isTrue, reason: 'Falta columna $col en ordenes_servicio');
        }
        expect(colsOs.toSet().length, colsOs.length, reason: 'Sin columnas duplicadas en ordenes_servicio');

        final exc3 = jsonEncode(const [
          {'posicion_id': 1, 'posicion_nombre': 'Sección 1', 'carga': 32640, 'lectura_inicial': 32640, 'lectura_final': 32640},
          {'posicion_id': 2, 'posicion_nombre': 'Sección 2', 'carga': 32640, 'lectura_inicial': 32630, 'lectura_final': 32640},
          {'posicion_id': 3, 'posicion_nombre': 'Sección 3', 'carga': 32640, 'lectura_inicial': 32640, 'lectura_final': 32640},
        ]);
        final merged = LocalDbService.mergeServerOrderPreservingLocal(
          {
            'folio_os': 'OS-26-979',
            'estado': 'PROCESO',
            'geometria_excentricidad': 'Camionera',
            'excentricidad_secciones': 3,
            'num_secciones': 3,
            'exc_json': exc3,
          },
          {
            'folio_os': 'OS-26-979',
            'estado': 'PROCESO',
            'geometria_excentricidad': 'Plataforma',
            'excentricidad_secciones': 0,
            'num_secciones': 0,
            'exc_json': null,
          },
        );
        expect(merged['geometria_excentricidad'], 'Camionera');
        expect(merged['excentricidad_secciones'], 3);
        expect(merged['num_secciones'], 3);
        expect(merged['exc_json'], exc3);
      } finally {
        LocalDbService.instance.attachTestDbForTesting(null);
        LocalDbService.testBackupDirOverride = null;
        await db.close();
        if (tmpDir.existsSync()) tmpDir.deleteSync(recursive: true);
      }
    });

    testWidgets(
      'Replica video OS-26-979: 4->3 sec., Sí Guardar Borrador, cerrar y reabrir mantiene 3 Secciones (sin Sección 4) y prueba 5/6 sec.',
      (tester) async {
        tester.view.physicalSize = const Size(1280, 900);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });

        final tmpDir = Directory.systemTemp.createTempSync('pesa_cam_widget_');
        Database? db;
        final sync = SyncService.forTest(
          isAuthenticated: () => true,
          userRole: () => 'TECNICO',
          pingServer: () async => false,
          pullOrders: (_) async => const [],
          pullCampoCatalogos: () async {},
          pullEquipos: () async {},
          pullFirma: () async {},
        );
        addTearDown(sync.dispose);

        final initialExc = [
          {'posicion_id': 1, 'posicion_nombre': 'Sección 1', 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
          {'posicion_id': 2, 'posicion_nombre': 'Sección 2', 'carga': 32640.0, 'lectura_inicial': 32630.0, 'lectura_final': 32640.0},
          {'posicion_id': 3, 'posicion_nombre': 'Sección 3', 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
          {'posicion_id': 4, 'posicion_nombre': 'Sección 4', 'carga': 32640.0, 'lectura_inicial': null, 'lectura_final': null},
        ];

        final initialOs = <String, dynamic>{
          'local_id': 979,
          'id': 979,
          'folio_os': 'OS-26-979',
          'folio': 'OS-26-979',
          'estado': 'PROCESO',
          'modalidad': 'Digital',
          'cliente': 'Transportes Camionera SA',
          'direccion': 'Patio Norte Km 5',
          'tipo_servicio': 'Calibración',
          'tipo_instrumento': 'Báscula camionera',
          'marca': 'Rice Lake',
          'modelo': '920i',
          'ns': 'RL-979',
          'id_equipo': 'CAM-01',
          'alcance_max': 80000.0,
          'capacidad_maxima': 80000.0,
          'div_minima': 10.0,
          'unidad_medida': 'kg',
          'aplica_excentricidad': 1,
          'geometria_excentricidad': 'Camionera',
          'geometria_plataforma': 'Camionera',
          'num_secciones': 4,
          'secciones_camionera': 4,
          'exc_json': jsonEncode(initialExc),
        };

        await tester.runAsync(() async {
          db = await _openInMemoryAppDb(tmpDir);
          await db!.insert('ordenes_servicio', {
            'local_id': 979,
            'id': 979,
            'folio_os': 'OS-26-979',
            'folio': 'OS-26-979',
            'estado': 'PROCESO',
            'cliente': 'Transportes Camionera SA',
            'direccion': 'Patio Norte Km 5',
            'tipo_servicio': 'Calibración',
            'tipo_instrumento': 'Báscula camionera',
            'alcance_max': 80000.0,
            'div_minima': 10.0,
            'unidad_medida': 'kg',
            'aplica_excentricidad': 1,
            'geometria_excentricidad': 'Camionera',
            'geometria_plataforma': 'Camionera',
            'geometria_puntos': 'Camionera',
            'num_secciones': 4,
            'secciones_camionera': 4,
            'excentricidad_secciones': 4,
            'exc_json': jsonEncode(initialExc),
          });
        });

        try {
          Future<void> flushRealAsync([int ms = 120]) async {
            await tester.runAsync(() async {
              await Future<void>.delayed(Duration(milliseconds: ms));
            });
            await tester.pump();
          }

          Future<void> openCaptura(Map<String, dynamic> osArg) async {
            final hostKey = GlobalKey<NavigatorState>();
            await tester.pumpWidget(
              MultiProvider(
                providers: [
                  ChangeNotifierProvider<AuthService>(create: (_) => AuthService()),
                  ChangeNotifierProvider<SyncService>.value(value: sync),
                ],
                child: MaterialApp(
                  navigatorKey: hostKey,
                  theme: PesaTheme.lightTheme,
                  home: Scaffold(
                    body: Center(
                      child: ElevatedButton(
                        onPressed: () {
                          hostKey.currentState!.push(
                            MaterialPageRoute<void>(
                              builder: (_) => CapturaScreen(osId: 979, osData: Map<String, dynamic>.from(osArg)),
                            ),
                          );
                        },
                        child: const Text('ABRIR_OS'),
                      ),
                    ),
                  ),
                ),
              ),
            );
            await tester.pump();
            await tester.tap(find.text('ABRIR_OS'));
            await tester.pump();
            await tester.pump(const Duration(milliseconds: 350));
            for (int i = 0; i < 40 && find.text('3. Excentricidad').evaluate().isEmpty; i++) {
              await flushRealAsync(80);
              await tester.pump(const Duration(milliseconds: 50));
            }
            expect(find.text('3. Excentricidad'), findsOneWidget);
          }

          Future<void> tapTabExcentricidad() async {
            final tab = find.text('3. Excentricidad');
            await tester.ensureVisible(tab);
            await tester.tap(tab);
            await tester.pump();
            await tester.pump(const Duration(milliseconds: 200));
            await tester.pump(const Duration(milliseconds: 250));
            await tester.pump(const Duration(milliseconds: 100));
          }

          Future<void> saveDraftAndExit() async {
            await tester.tap(find.byIcon(Icons.arrow_back_rounded));
            await tester.pump(const Duration(milliseconds: 250));
            expect(find.text('¿Guardar en borrador?'), findsOneWidget);
            await tester.tap(find.text('Sí, Guardar Borrador'));
            await tester.pump();
            for (int i = 0; i < 40 && find.text('ABRIR_OS').evaluate().isEmpty; i++) {
              await flushRealAsync(80);
              await tester.pump(const Duration(milliseconds: 80));
            }
            await flushRealAsync(120);
            expect(find.text('ABRIR_OS'), findsOneWidget);
          }

          // ── Paso 1: Abrir OS-26-979 (4 sec.) y cambiar a 3 sec. ──
          await openCaptura(initialOs);
          await tapTabExcentricidad();
          expect(find.text('4 Secciones'), findsOneWidget);
          expect(find.text('Sección 4'), findsOneWidget);
          expect(find.text('32640'), findsWidgets);
          expect(find.text('32630'), findsWidgets);

          final chip3 = find.byKey(const ValueKey('exc_sec_chip_3'));
          await tester.ensureVisible(chip3);
          await tester.tap(chip3);
          await tester.pump(const Duration(milliseconds: 150));

          expect(find.text('3 Secciones'), findsOneWidget);
          expect(find.text('Sección 1'), findsOneWidget);
          expect(find.text('Sección 2'), findsOneWidget);
          expect(find.text('Sección 3'), findsOneWidget);
          expect(find.text('Sección 4'), findsNothing);
          expect(find.text('32630'), findsWidgets);

          await saveDraftAndExit();

          // Verificar SQLite (borradores_captura + ordenes_servicio) dentro de runAsync
          Map<String, dynamic>? draftRow;
          Map<String, dynamic>? osRowAfterSave;
          await tester.runAsync(() async {
            draftRow = await LocalDbService.instance.getDraft('OS-26-979');
            osRowAfterSave = await LocalDbService.instance.getOsByFolio('OS-26-979');
          });
          expect(draftRow, isNotNull);
          expect(draftRow!['geometria_excentricidad'], 'Camionera');
          expect(draftRow!['excentricidad_secciones'], 3);
          expect(draftRow!['num_secciones'], 3);
          expect((draftRow!['exc_rows'] as List).length, 3);

          expect(osRowAfterSave, isNotNull);
          expect(osRowAfterSave!['excentricidad_secciones'], 3);
          expect(osRowAfterSave!['num_secciones'], 3);
          final savedExcList = jsonDecode(osRowAfterSave!['exc_json'].toString()) as List;
          expect(savedExcList.length, 3);

          // ── Paso 2: Reabrir con initialOs (4 sec.) para verificar que borrador gana ──
          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await openCaptura(initialOs);
          await tapTabExcentricidad();

          expect(find.text('3 Secciones'), findsOneWidget);
          expect(find.text('4 Secciones'), findsNothing);
          final ChoiceChip c3Reopen = tester.widget(find.byKey(const ValueKey('exc_sec_chip_3')));
          final ChoiceChip c4Reopen = tester.widget(find.byKey(const ValueKey('exc_sec_chip_4')));
          expect(c3Reopen.selected, isTrue);
          expect(c4Reopen.selected, isFalse);
          expect(find.text('Sección 1'), findsOneWidget);
          expect(find.text('Sección 2'), findsOneWidget);
          expect(find.text('Sección 3'), findsOneWidget);
          expect(find.text('Sección 4'), findsNothing);
          expect(find.text('32640'), findsWidgets);
          expect(find.text('32630'), findsWidgets);

          await saveDraftAndExit();

          // ── Paso 3: Fallback sin borradores_captura (solo fila SQLite ordenes_servicio) ──
          Map<String, dynamic>? osReloaded;
          await tester.runAsync(() async {
            await LocalDbService.instance.deleteDraft('OS-26-979');
            osReloaded = await LocalDbService.instance.getOsByFolio('OS-26-979');
          });
          expect(osReloaded, isNotNull);
          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await openCaptura(osReloaded!);
          await tapTabExcentricidad();

          expect(find.text('3 Secciones'), findsOneWidget);
          expect(find.text('Sección 4'), findsNothing);
          expect(find.text('32630'), findsWidgets);

          // ── Paso 4: Probar 5 sec., Agregar Sección (6 sec.), Quitar Sección (6->5->4->3) ──
          final chip5 = find.byKey(const ValueKey('exc_sec_chip_5'));
          await tester.ensureVisible(chip5);
          await tester.tap(chip5);
          await tester.pump(const Duration(milliseconds: 120));
          expect(find.text('5 Secciones'), findsOneWidget);
          expect(find.text('Sección 5'), findsOneWidget);
          expect(find.text('Sección 6'), findsNothing);
          await saveDraftAndExit();

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await openCaptura(initialOs);
          await tapTabExcentricidad();
          expect(find.text('5 Secciones'), findsOneWidget);
          expect(find.text('Sección 5'), findsOneWidget);

          final btnAdd = find.text('Agregar Sección');
          await tester.ensureVisible(btnAdd);
          await tester.tap(btnAdd);
          await tester.pump(const Duration(milliseconds: 120));
          expect(find.text('6 Secciones'), findsOneWidget);
          expect(find.text('Sección 6'), findsOneWidget);
          await saveDraftAndExit();

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await openCaptura(initialOs);
          await tapTabExcentricidad();
          expect(find.text('6 Secciones'), findsOneWidget);
          final ChoiceChip c6Reopen = tester.widget(find.byKey(const ValueKey('exc_sec_chip_6')));
          expect(c6Reopen.selected, isTrue);

          for (final expected in [5, 4, 3]) {
            final btnDel = find.text('Quitar Sección');
            await tester.ensureVisible(btnDel);
            await tester.tap(btnDel);
            await tester.pump(const Duration(milliseconds: 120));
            expect(find.text('$expected Secciones'), findsOneWidget);
          }
          expect(find.text('Sección 4'), findsNothing);
          await saveDraftAndExit();

          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await openCaptura(initialOs);
          await tapTabExcentricidad();
          expect(find.text('3 Secciones'), findsOneWidget);
          expect(find.text('Sección 4'), findsNothing);

          // Vaciar debounce/tareas pendientes antes de cerrar BD en memoria
          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          await flushRealAsync(300);
        } finally {
          await tester.runAsync(() async {
            await Future<void>.delayed(const Duration(milliseconds: 100));
            LocalDbService.instance.attachTestDbForTesting(null);
            LocalDbService.testBackupDirOverride = null;
            await db?.close();
            if (tmpDir.existsSync()) tmpDir.deleteSync(recursive: true);
          });
        }
      },
    );

    testWidgets('ExcentricidadTable widget respeta numSecciones=3 y 3 rows sin forzar 4 filas', (tester) async {
      tester.view.physicalSize = const Size(1280, 900);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
      });
      await tester.pumpWidget(
        MaterialApp(
          theme: PesaTheme.lightTheme,
          home: Scaffold(
            body: SingleChildScrollView(
              child: ExcentricidadTable(
                numCeldas: 0,
                numSecciones: 3,
                geometria: 'Camionera',
                tipoInstrumento: 'Báscula camionera',
                divMin: 10.0,
                rows: const [
                  {'posicion_id': 1, 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
                  {'posicion_id': 2, 'carga': 32640.0, 'lectura_inicial': 32630.0, 'lectura_final': 32640.0},
                  {'posicion_id': 3, 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
                ],
                onChanged: (_) {},
              ),
            ),
          ),
        ),
      );
      expect(find.text('3 Secciones'), findsOneWidget);
      expect(find.text('Sección 1'), findsOneWidget);
      expect(find.text('Sección 2'), findsOneWidget);
      expect(find.text('Sección 3'), findsOneWidget);
      expect(find.text('Sección 4'), findsNothing);
    });

    test('PdfService.buildPdfBytes genera Camionera 3 secciones exactas sin Sección 4 fantasma (incluso con num_secciones=0 o fila extra)', () async {
      final rgba = img.Image(width: 80, height: 40, numChannels: 4);
      img.fill(rgba, color: img.ColorRgba8(0, 0, 0, 0));
      img.drawLine(rgba, x1: 8, y1: 20, x2: 70, y2: 18, color: img.ColorRgba8(0, 0, 0, 255), thickness: 2);
      final sigB64 = base64Encode(Uint8List.fromList(img.encodePng(rgba)));

      final exc3Stale = const [
        {'posicion_id': 1, 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
        {'posicion_id': 2, 'carga': 32640.0, 'lectura_inicial': 32630.0, 'lectura_final': 32640.0},
        {'posicion_id': 3, 'carga': 32640.0, 'lectura_inicial': 32640.0, 'lectura_final': 32640.0},
        {'posicion_id': 4, 'carga': 32640.0, 'lectura_inicial': null, 'lectura_final': null},
      ];

      final pdf3 = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'OS-26-979',
          'folio': 'OS-26-979',
          'modalidad': 'Digital',
          'tipo_servicio': 'Calibración',
          'cliente': 'Transportes Camionera SA',
          'direccion': 'Patio Norte Km 5',
          'marca': 'Rice Lake',
          'modelo': '920i',
          'ns': 'RL-979',
          'id_equipo': 'CAM-01',
          'tipo_instrumento': 'Báscula camionera',
          'capacidad_maxima': 80000,
          'alcance_max': 80000,
          'div_minima': 10,
          'unidad_medida': 'kg',
          'aplica_excentricidad': true,
          'geometria_excentricidad': 'Camionera',
          'geometria_plataforma': 'Camionera',
          'excentricidad_secciones': 3,
          'num_secciones': 3,
          'tecnico_nombre': 'Alan Terrazas',
          'firma_cliente_nombre': 'Carlos López',
        },
        repRows: const [
          {'valor_kg': 40000.0, 'lectura_inicial': 40000.0, 'lectura_final': 40000.0},
          {'valor_kg': 40000.0, 'lectura_inicial': 40000.0, 'lectura_final': 40000.0},
          {'valor_kg': 40000.0, 'lectura_inicial': 40000.0, 'lectura_final': 40000.0},
        ],
        excRows: exc3Stale,
        exacRows: const [
          {'valor_nominal': 10000.0, 'lectura_inicial': 10000.0, 'lectura_final': 10000.0},
          {'valor_nominal': 40000.0, 'lectura_inicial': 40000.0, 'lectura_final': 40000.0},
          {'valor_nominal': 80000.0, 'lectura_inicial': 80000.0, 'lectura_final': 80000.0},
        ],
        firmaTecBase64: sigB64,
        firmaCliBase64: sigB64,
      );

      final raw3 = latin1.decode(pdf3, allowInvalid: true);
      expect(RegExp(r'/Type\s*/Page(?!s)\b').allMatches(raw3).length, 1);
      final txt3 = _extractPdfText(pdf3);
      expect(txt3, contains('Camionera (3 Sec.)'));
      expect(txt3.contains('32 640') || txt3.contains('32640'), isTrue);
      expect(txt3.contains('32 630') || txt3.contains('32630'), isTrue);
      expect(txt3.contains('Sección 1') || (txt3.contains('Secci') && txt3.contains('1')), isTrue);
      expect(txt3.contains('Sección 4'), isFalse);

      // Caso legacy con num_secciones: 0 y filas_excentricidad: 5 pero 3 filas capturadas
      final pdfLegacy3 = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'OS-26-979',
          'modalidad': 'Digital',
          'tipo_servicio': 'Calibración',
          'cliente': 'Transportes Camionera SA',
          'tipo_instrumento': 'Báscula camionera',
          'capacidad_maxima': 80000,
          'div_minima': 10,
          'unidad_medida': 'kg',
          'aplica_excentricidad': true,
          'geometria_plataforma': 'Camionera',
          'num_secciones': 0,
          'filas_excentricidad': 5,
          'tecnico_nombre': 'Alan Terrazas',
          'firma_cliente_nombre': 'Carlos López',
        },
        repRows: const [
          {'valor_kg': 40000.0, 'lectura_inicial': 40000.0, 'lectura_final': 40000.0},
        ],
        excRows: exc3Stale.sublist(0, 3),
        exacRows: const [
          {'valor_nominal': 10000.0, 'lectura_inicial': 10000.0, 'lectura_final': 10000.0},
        ],
        firmaTecBase64: sigB64,
        firmaCliBase64: sigB64,
      );
      final txtLegacy = _extractPdfText(pdfLegacy3);
      expect(txtLegacy, contains('Camionera (3 Sec.)'));
      expect(txtLegacy.contains('Sección 4'), isFalse);
    });
  });
}
