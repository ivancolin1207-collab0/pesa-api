import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/metrology_helper.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/widgets/intervalos_bascula_card.dart';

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

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const ivsCanon = <Map<String, double>>[
    {'desde': 0, 'hasta': 30, 'd': 0.001},
    {'desde': 30, 'hasta': 60, 'd': 0.002},
    {'desde': 60, 'hasta': 100, 'd': 0.005},
  ];

  group('v4.3.21+184 Multi-intervalo Metrológico, SQLite NEVER-WIPE, UI y PDF', () {
    test('obtenerDParaCarga y normalizarIntervalos cumplen fronteras NOM-010 y rechazan inválidos', () {
      final norm = normalizarIntervalos(esMultiIntervalo: true, intervalos: ivsCanon);
      expect(norm['es_multi_intervalo'], isTrue);
      expect(norm['es_valido'], isTrue);
      expect(norm['capacidad_max'], closeTo(100.0, 1e-9));
      expect(norm['division_min'], closeTo(0.001, 1e-9));
      expect(formatearResumenIntervalos(ivsCanon, unidad: 'kg'),
          '0–30 kg: d=0.001 kg · 30–60 kg: d=0.002 kg · 60–100 kg: d=0.005 kg');

      final fronteras = <double, double>{
        20: 0.001,
        30: 0.001,
        30.002: 0.002,
        60: 0.002,
        80: 0.005,
        100: 0.005,
      };
      for (final e in fronteras.entries) {
        expect(obtenerDParaCarga(e.key, ivsCanon), closeTo(e.value, 1e-9),
            reason: 'Frontera ${e.key} kg');
      }

      // Modo single-interval ("No") permanece limpio e inalterado
      final single = normalizarIntervalos(
        esMultiIntervalo: false,
        intervalos: const [],
        capacidadMax: 500,
        divisionMin: 0.1,
      );
      expect(single['es_multi_intervalo'], isFalse);
      expect(single['es_valido'], isTrue);
      expect(single['intervalos_json'], isNull);

      // Casos inválidos deben lanzar FormatException en modo strict
      final invalidos = [
        [
          {'desde': 0, 'hasta': 30, 'd': 0.001}
        ],
        [
          {'desde': 5, 'hasta': 30, 'd': 0.001},
          {'desde': 30, 'hasta': 60, 'd': 0.002}
        ],
        [
          {'desde': 0, 'hasta': 25, 'd': 0.001},
          {'desde': 30, 'hasta': 60, 'd': 0.002}
        ],
        [
          {'desde': 0, 'hasta': 30, 'd': 0.005},
          {'desde': 30, 'hasta': 60, 'd': 0.002}
        ],
      ];
      for (final bad in invalidos) {
        expect(
          () => normalizarIntervalos(esMultiIntervalo: true, intervalos: bad, strict: true),
          throwsFormatException,
        );
      }
    });

    test('SQLite schema incluye es_multi_intervalo/intervalos_json sin duplicados y NEVER-WIPE los conserva', () async {
      sqfliteFfiInit();
      databaseFactory = databaseFactoryFfi;
      SharedPreferences.setMockInitialValues({});
      final tmpDir = Directory.systemTemp.createTempSync('pesa_mi_v4321_');
      LocalDbService.testBackupDirOverride = tmpDir;
      addTearDown(() {
        LocalDbService.testBackupDirOverride = null;
        if (tmpDir.existsSync()) tmpDir.deleteSync(recursive: true);
      });

      final db = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
      LocalDbService.instance.attachTestDbForTesting(db);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await db.close();
      });
      await LocalDbService.instance.runOnCreateForTest(db, 14);
      await LocalDbService.instance.runOnOpenForTest(db);
      await LocalDbService.instance.ensureAllAuxTablesForTest(db);
      final colsOs = (await db.rawQuery('PRAGMA table_info(ordenes_servicio)'))
          .map((r) => r['name'].toString().toLowerCase())
          .toList();
      expect(colsOs.contains('es_multi_intervalo'), isTrue);
      expect(colsOs.contains('intervalos_json'), isTrue);
      expect(colsOs.toSet().length, colsOs.length, reason: 'Sin columnas duplicadas en ordenes_servicio');
      final colsEq = (await db.rawQuery('PRAGMA table_info(equipos_cliente)'))
          .map((r) => r['name'].toString().toLowerCase())
          .toList();
      expect(colsEq.contains('es_multi_intervalo'), isTrue);
      expect(colsEq.contains('intervalos_json'), isTrue);
      expect(colsEq.toSet().length, colsEq.length, reason: 'Sin columnas duplicadas en equipos_cliente');

      // mergeServerOrderPreservingLocal NEVER-WIPE
      final merged = LocalDbService.mergeServerOrderPreservingLocal(
        {
          'folio_os': 'OS-26-777',
          'estado': 'PROCESO',
          'es_multi_intervalo': 1,
          'intervalos_json': jsonEncode(ivsCanon),
        },
        {
          'folio_os': 'OS-26-777',
          'estado': 'PROCESO',
          'es_multi_intervalo': 0,
          'intervalos_json': null,
        },
      );
      expect(merged['es_multi_intervalo'], 1);
      expect(merged['intervalos_json'], jsonEncode(ivsCanon));
    });

    Future<void> pumpCardAtSize(WidgetTester tester, Size size, ThemeMode mode) async {
      await tester.binding.setSurfaceSize(size);
      addTearDown(() async => await tester.binding.setSurfaceSize(null));

      bool esM = false;
      List<Map<String, double>> ivs = [];

      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData.light(useMaterial3: true),
          darkTheme: ThemeData.dark(useMaterial3: true),
          themeMode: mode,
          home: Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(12),
              child: StatefulBuilder(
                builder: (ctx, setState) => IntervalosBasculaCard(
                  esMultiIntervalo: esM,
                  intervalos: ivs,
                  baseCapacidad: 100,
                  baseDivision: 0.001,
                  onChanged: (res) => setState(() {
                    esM = res.esMulti;
                    ivs = res.intervalos;
                  }),
                ),
              ),
            ),
          ),
        ),
      );

      expect(find.text('¿Es báscula de intervalos múltiples?'), findsOneWidget);
      expect(find.text('Agregar intervalo'), findsNothing); // Colapsado por defecto en "No"

      // Cambiar a "Sí"
      await tester.tap(find.text('Sí'));
      await tester.pumpAndSettle();
      expect(find.text('Agregar intervalo'), findsOneWidget);
      await tester.tap(find.text('Agregar intervalo'));
      await tester.pumpAndSettle();
      expect(find.text('R3'), findsOneWidget);
      expect(tester.takeException(), isNull);
    }

    testWidgets('IntervalosBasculaCard sin overflow en celular angosto 360x800 (Claro) y tablet 1024x768 (Oscuro)',
        (tester) async {
      await pumpCardAtSize(tester, const Size(360, 800), ThemeMode.light);
      await pumpCardAtSize(tester, const Size(1024, 768), ThemeMode.dark);
    });

    test('PdfService.buildPdfBytes imprime INTERVALOS y decimales por carga en Multi-intervalo y mantiene 1 página',
        () async {
      final rgba = img.Image(width: 80, height: 40, numChannels: 4);
      img.fill(rgba, color: img.ColorRgba8(0, 0, 0, 0));
      img.drawLine(rgba, x1: 8, y1: 20, x2: 70, y2: 18, color: img.ColorRgba8(0, 0, 0, 255), thickness: 2);
      final sigB64 = base64Encode(Uint8List.fromList(img.encodePng(rgba)));

      final pdfMulti = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'OS-26-888',
          'folio': 'OS-26-888',
          'modalidad': 'Digital',
          'tipo_servicio': 'Ajuste',
          'cliente': 'Laboratorio Multi SA',
          'direccion': 'Av. Industria 100',
          'marca': 'Mettler',
          'modelo': 'IND560',
          'ns': 'MI-001',
          'id_equipo': 'BM-01',
          'ubicacion': 'Pesaje Fino',
          'tipo_instrumento': 'Báscula de plataforma',
          'capacidad_maxima': 100,
          'alcance_max': 100,
          'div_minima': 0.001,
          'division_minima': 0.001,
          'unidad_medida': 'kg',
          'es_multi_intervalo': true,
          'intervalos': ivsCanon,
          'valor_repetibilidad': 50.0,
          'valor_excentricidad': 35.0,
          'aplica_excentricidad': true,
          'tecnico_nombre': 'Alan Terrazas',
          'firma_cliente_nombre': 'Juan Pérez',
        },
        repRows: const [
          {'valor_kg': 50.0, 'lectura_inicial': 50.002, 'lectura_final': 50.000},
          {'valor_kg': 50.0, 'lectura_inicial': 50.000, 'lectura_final': 50.002},
          {'valor_kg': 50.0, 'lectura_inicial': 50.002, 'lectura_final': 50.000},
        ],
        excRows: const [
          {'posicion_nombre': 'Centro', 'carga': 35.0, 'lectura_inicial': 35.002, 'lectura_final': 35.000},
          {'posicion_nombre': 'Esq 1', 'carga': 35.0, 'lectura_inicial': 35.002, 'lectura_final': 35.002},
        ],
        exacRows: const [
          {'valor_nominal': 20.0, 'lectura_inicial': 20.003, 'lectura_final': 20.001},
          {'valor_nominal': 40.0, 'lectura_inicial': 40.004, 'lectura_final': 40.002},
          {'valor_nominal': 80.0, 'lectura_inicial': 80.010, 'lectura_final': 80.005},
        ],
        firmaTecBase64: sigB64,
        firmaCliBase64: sigB64,
      );

      final rawMulti = latin1.decode(pdfMulti, allowInvalid: true);
      expect(RegExp(r'/Type\s*/Page(?!s)\b').allMatches(rawMulti).length, 1);
      final txtMulti = _extractPdfText(pdfMulti);
      expect(txtMulti, contains('INTERVALOS'));
      expect(txtMulti, contains('Multi-intervalo'));
      expect(txtMulti, contains('20.001'));
      expect(txtMulti, contains('40.002'));
      expect(txtMulti, contains('80.005'));

      // Regresión single-interval: NO debe mostrar sección INTERVALOS ni Multi-intervalo
      final pdfSingle = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'OS-26-889',
          'folio': 'OS-26-889',
          'modalidad': 'Digital',
          'tipo_servicio': 'Ajuste',
          'cliente': 'Cliente Single SA',
          'direccion': 'Av. Industria 100',
          'marca': 'Torrey',
          'modelo': 'L-EQ',
          'capacidad_maxima': 500,
          'div_minima': 0.1,
          'unidad_medida': 'kg',
          'es_multi_intervalo': false,
          'aplica_excentricidad': true,
        },
        repRows: const [],
        excRows: const [],
        exacRows: const [],
      );
      final txtSingle = _extractPdfText(pdfSingle);
      expect(txtSingle.contains('Multi-intervalo'), isFalse);
      expect(txtSingle.contains('INTERVALOS'), isFalse);
    });
  });
}
