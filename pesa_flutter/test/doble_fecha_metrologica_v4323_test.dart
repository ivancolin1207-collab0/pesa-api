// test/doble_fecha_metrologica_v4323_test.dart
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/services/rma_pdf_service.dart';
import 'package:pesa_tablet/utils/fechas_trazabilidad.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// 1x1 PNG blanco/oscuro mínimo válido para firmas de prueba en memoria.
const String _kTinyPngB64 =
    'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAADklEQVR4nGNgYGBgYAAABQABDQottAAAAABJRU5ErkJggg==';

/// Extrae el conteo de páginas (/Pages ... /Count N) y todos los literales PDF
/// descomprimiendo los flujos FlateDecode de un PDF generado por Dart `pdf`.
({int pageCount, String text}) _inspectDartPdf(Uint8List bytes) {
  final rawLatin1 = latin1.decode(bytes, allowInvalid: true);
  final pagesCountMatch =
      RegExp(r'/Type\s*/Pages\b[^>]*?/Count\s+(\d+)').firstMatch(rawLatin1) ??
      RegExp(r'/Count\s+(\d+)\b[^>]*?/Type\s*/Pages').firstMatch(rawLatin1);
  final int pageCount = pagesCountMatch != null
      ? int.tryParse(pagesCountMatch.group(1)!) ?? 1
      : RegExp(r'/Type\s*/Page\b(?!s)').allMatches(rawLatin1).length;

  final streams = StringBuffer();
  final reg = RegExp(r'stream\r?\n([\s\S]*?)\r?\nendstream');
  for (final m in reg.allMatches(rawLatin1)) {
    final chunk = m.group(1);
    if (chunk == null) continue;
    try {
      final decoded = zlib.decode(latin1.encode(chunk));
      streams.writeln(latin1.decode(decoded, allowInvalid: true));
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
  return (pageCount: pageCount, text: tokens.join(' ').replaceAll(RegExp(r'\s+'), ' '));
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  sqfliteFfiInit();

  Future<Database> openDbV15() async {
    return databaseFactoryFfi.openDatabase(
      inMemoryDatabasePath,
      options: OpenDatabaseOptions(
        version: 15,
        onConfigure: (db) async => db.execute('PRAGMA foreign_keys = ON'),
        onCreate: (db, v) => LocalDbService.instance.runOnCreateForTest(db, v),
        onUpgrade: (db, o, n) => LocalDbService.instance.runOnUpgradeForTest(db, o, n),
        onOpen: (db) => LocalDbService.instance.runOnOpenForTest(db),
      ),
    );
  }

  group('Doble Fecha Metrológica v4.3.23+186', () {
    test('1) Detección de lectura real ignora filas de carga pre-pobladas vacías', () {
      final excSoloCargas = <Map<String, dynamic>>[
        {'posicion_id': 1, 'carga': 1000, 'lectura_inicial': null, 'lectura_final': null},
        {'posicion_id': 2, 'carga': 1000, 'lectura_inicial': '', 'lectura_final': ''},
      ];
      expect(tieneAlgunaLecturaReal(excSoloCargas), isFalse);

      final excConLectura = <Map<String, dynamic>>[
        {'posicion_id': 1, 'carga': 1000, 'lectura_inicial': '1000', 'lectura_final': null},
      ];
      expect(tieneAlgunaLecturaReal(excConLectura), isTrue);

      final linConSust = <Map<String, dynamic>>[
        {'carga': 500, 'indicacion': '500.0', 'regreso': '0.0'},
      ];
      expect(tieneAlgunaLecturaReal(linConSust), isTrue);
    });

    test('2) Migración SQLite v14 -> v15 preserva órdenes existentes sin pérdida y es idempotente', () async {
      final legacyDb = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await legacyDb.close();
      });

      await legacyDb.execute('''
        CREATE TABLE ordenes_servicio (
          local_id INTEGER PRIMARY KEY AUTOINCREMENT,
          folio_os TEXT UNIQUE NOT NULL,
          id_tecnico INTEGER,
          estado TEXT DEFAULT 'PROCESO',
          modalidad TEXT DEFAULT 'DIGITAL',
          fecha TEXT,
          cliente TEXT,
          sucursal TEXT,
          direccion TEXT,
          tecnico TEXT,
          tipo_servicio TEXT,
          firmado_at TEXT,
          creado_formato_at TEXT
        )
      ''');
      await legacyDb.insert('ordenes_servicio', {
        'folio_os': 'OS-26-950',
        'id_tecnico': 7,
        'estado': 'COMPLETADA_DIGITAL',
        'fecha': '2026-12-16',
        'cliente': 'Viridios S.A.',
        'firmado_at': '2026-12-21T16:50:00-06:00',
        'creado_formato_at': '2026-12-15 09:00:00',
      });

      await LocalDbService.instance.runOnUpgradeForTest(legacyDb, 14, 15);
      await LocalDbService.instance.runOnUpgradeForTest(legacyDb, 14, 15);
      await LocalDbService.instance.runOnOpenForTest(legacyDb);

      final rows = await legacyDb.query(
        'ordenes_servicio',
        where: 'folio_os = ?',
        whereArgs: ['OS-26-950'],
      );
      expect(rows.length, 1);
      expect(rows.first['fecha'], '2026-12-16');
      expect(rows.first['firmado_at'], '2026-12-21T16:50:00-06:00');
    });

    test('3) saveLecturas, Pendiente Firma, Firma días después y Rehacer respetan Doble Fecha', () async {
      final db = await openDbV15();
      LocalDbService.instance.attachTestDbForTesting(db);
      await LocalDbService.instance.ensureAllAuxTablesForTest(db);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await db.close();
      });

      await LocalDbService.instance.upsertOs({
        'folio_os': 'OS-26-950',
        'id_tecnico': 4,
        'tecnico': 'Alan Terrazas',
        'cliente': 'Thor Químicos',
        'sucursal': 'Planta Querétaro',
        'tipo_servicio': 'Calibración + Ajuste',
        'fecha': '2026-12-15',
        'creado_formato_at': '2026-12-15 08:30:00',
      });
      final inserted = await LocalDbService.instance.getOsByFolio('OS-26-950');
      expect(inserted, isNotNull);
      final int localId = inserted!['local_id'] as int;

      // Paso A: saveLecturas con filas pre-pobladas vacías NO debe congelar fecha_servicio
      await LocalDbService.instance.saveLecturas(
        localId: localId,
        repRows: const [
          {'valor_kg': 20, 'lectura_inicial': null, 'lectura_final': null},
        ],
        excRows: const [
          {'posicion_id': 1, 'carga': 20, 'lectura_inicial': '', 'lectura_final': ''},
        ],
        exacRows: const [],
        observaciones: 'Borrador vacío',
        isDraft: true,
      );
      final afterEmptyDraft = await LocalDbService.instance.getOsByFolio('OS-26-950');
      expect((afterEmptyDraft?['fecha_servicio'] ?? '').toString(), isEmpty);

      // Paso B: Captura real realizada el 2026-12-16 + Pendiente Firma -> congela fecha_servicio y encola
      await LocalDbService.instance.saveLecturas(
        localId: localId,
        repRows: const [
          {'valor_kg': 20, 'lectura_inicial': 20.1, 'lectura_final': 20.0},
        ],
        excRows: const [
          {'posicion_id': 1, 'carga': 20, 'lectura_inicial': 20.0, 'lectura_final': 20.0},
        ],
        exacRows: const [
          {'valor_nominal': 100, 'lectura_inicial': 100.0, 'lectura_final': 100.0},
        ],
        observaciones: 'Mediciones tomadas en planta',
        instrumentData: {
          'fecha_servicio': '2026-12-16',
          'fecha_servicio_origen': 'CAPTURA',
        },
        isDraft: true,
      );

      await LocalDbService.instance.guardarPendienteFirmaLocal(
        'OS-26-950',
        {
          'fecha_servicio': '2026-12-16',
          'fecha_servicio_origen': 'PENDIENTE_FIRMA',
          'observaciones': 'Listo para firma del gerente',
          'firma_tecnico': _kTinyPngB64,
        },
        sincronizadoServidor: false,
      );

      final pendRow = await LocalDbService.instance.getOsByFolio('OS-26-950');
      expect(pendRow?['fecha_servicio'], '2026-12-16');
      expect(pendRow?['pendiente_firma'], 1);

      final colaPend = await db.query(
        'cola_pendiente_firma',
        where: 'folio_os = ?',
        whereArgs: ['OS-26-950'],
      );
      expect(colaPend.length, 1);

      // Paso C: Cliente firma 5 días después (2026-12-21) pasando por los 3 métodos de cierre
      const firmadoTarde = '2026-12-21T14:25:00-06:00';
      // Aunque alguien pase fechaEjecucion='2026-12-21', resolverFechaServicioPreservada conserva '2026-12-16'
      final fsPreservada = resolverFechaServicioPreservada(pendRow, fallback: '2026-12-21');
      expect(fsPreservada, '2026-12-16');

      await LocalDbService.instance.actualizarFechaEjecucionAlFinalizar(
        'OS-26-950',
        '2026-12-21', // simular intento de sobrescritura tardía -> debe respetar 2026-12-16
        localId: localId,
        fechaCierre: firmadoTarde,
        firmadoAt: firmadoTarde,
      );
      await LocalDbService.instance.saveFirmas(
        localId: localId,
        folio: 'OS-26-950',
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        nombreIng: 'Ing. Roberto Méndez',
        puestoIng: 'Calidad',
        fechaEjecucion: '2026-12-21',
        fechaCierre: firmadoTarde,
        firmadoAt: firmadoTarde,
      );
      await LocalDbService.instance.savePdfPath(
        localId,
        '/tmp/OS-26-950.pdf',
        folio: 'OS-26-950',
        fechaEjecucion: '2026-12-21',
        fechaCierre: firmadoTarde,
        firmadoAt: firmadoTarde,
      );

      final signedRow = await LocalDbService.instance.getOsByFolio('OS-26-950');
      expect(signedRow?['fecha_servicio'], '2026-12-16');
      expect(signedRow?['fecha'], '2026-12-16');
      expect(signedRow?['fecha_conclusion'], firmadoTarde);
      expect(signedRow?['firmado_at'], firmadoTarde);

      // Paso D: Rehacer mantiene fecha_servicio intacta y limpia fecha_conclusion / firmado_at
      await LocalDbService.instance.rehacerOrdenLocal('OS-26-950');
      final rehacerRow = await LocalDbService.instance.getOsByFolio('OS-26-950');
      expect(rehacerRow?['fecha_servicio'], '2026-12-16');
      expect((rehacerRow?['fecha_conclusion'] ?? '').toString(), isEmpty);
      expect((rehacerRow?['firmado_at'] ?? '').toString(), isEmpty);
    });

    test('4) PDFs en Dart (OS normal, Camionera 6 sec., Preview, RMA, OSOI, OSOCS) renderizan Doble Fecha, 1 pág. y 0 vendedor_solicitante', () async {
      final osNormal = <String, dynamic>{
        'folio_os': 'OS-26-950',
        'cliente': 'Viridios S.A. de C.V.',
        'direccion': 'Carretera 100 Colorado',
        'tipo_servicio': 'Calibración + Ajuste',
        'vendedor_solicitante': 'Jessica Colín',
        'tecnico': 'Alan Terrazas',
        'nombre_ing': 'Ing. Roberto Méndez',
        'puesto_ing': 'Jefe de Mantenimiento',
        'marca': 'Rice Lake',
        'modelo': '880',
        'ns': 'RL-880-01',
        'id_equipo': 'BAS-01',
        'alcance_max': '100',
        'div_minima': '0.01',
        'unidad_medida': 'kg',
        'ubicacion': 'Pesaje',
        'geometria_excentricidad': 'Plataforma',
        'aplica_excentricidad': true,
        'fecha': '2026-12-16',
        'fecha_servicio': '2026-12-16',
        'fecha_conclusion': '2026-12-21T16:45:00-06:00',
        'firmado_at': '2026-12-21T16:45:00-06:00',
        'observaciones': 'Servicio ejecutado el 16-dic y firmado el 21-dic.',
      };

      final repRows = <Map<String, dynamic>>[
        {'valor_kg': 50, 'lectura_inicial': 50.0, 'lectura_final': 50.0},
      ];
      final excPlataforma = List<Map<String, dynamic>>.generate(
        5,
        (i) => {'posicion_id': i + 1, 'carga': 30, 'lectura_inicial': 30.0, 'lectura_final': 30.0},
      );
      final exacRows = List<Map<String, dynamic>>.generate(
        5,
        (i) => {'valor_nominal': (i + 1) * 20, 'lectura_inicial': (i + 1) * 20.0, 'lectura_final': (i + 1) * 20.0},
      );

      // 4a. OS Normal firmado
      final bytesOsSigned = await PdfService.instance.buildPdfBytes(
        osData: Map<String, dynamic>.from(osNormal),
        repRows: repRows,
        excRows: excPlataforma,
        exacRows: exacRows,
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        modoPreviewSinFirma: false,
      );
      final insOsSigned = _inspectDartPdf(bytesOsSigned);
      expect(insOsSigned.pageCount, 1);
      expect(insOsSigned.text, contains('2026-12-16'));
      expect(insOsSigned.text, contains('2026-12-21'));
      expect(insOsSigned.text, contains('Firmado el 2026-12-21 16:45'));
      expect(insOsSigned.text, isNot(contains('Jessica Colín')));

      // 4b. OS Camionera 6 secciones -> ESTRICTAMENTE 1 página
      final osCamionera = <String, dynamic>{
        ...osNormal,
        'folio_os': 'OS-26-960',
        'tipo_instrumento': 'Báscula camionera',
        'geometria_excentricidad': 'Camionera',
        'geometria_plataforma': 'Camionera',
        'excentricidad_secciones': 6,
        'num_secciones': 6,
        'alcance_max': '80000',
        'div_minima': '10',
      };
      final excCamionera6 = List<Map<String, dynamic>>.generate(
        6,
        (i) => {'posicion_id': i + 1, 'carga': 20000, 'lectura_inicial': 20000, 'lectura_final': 20000},
      );
      final bytesCam = await PdfService.instance.buildPdfBytes(
        osData: osCamionera,
        repRows: repRows,
        excRows: excCamionera6,
        exacRows: exacRows,
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        modoPreviewSinFirma: false,
      );
      final insCam = _inspectDartPdf(bytesCam);
      expect(insCam.pageCount, 1, reason: 'OS Camionera 6 secciones con Doble Fecha debe seguir siendo 1 página');
      expect(insCam.text, contains('2026-12-16'));
      expect(insCam.text, contains('2026-12-21'));

      // 4c. OS Preview sin firma -> muestra "Pendiente de firma" y sin sello "Firmado el"
      final bytesPreview = await PdfService.instance.buildPdfBytes(
        osData: Map<String, dynamic>.from(osNormal),
        repRows: repRows,
        excRows: excPlataforma,
        exacRows: exacRows,
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: null,
        modoPreviewSinFirma: true,
      );
      final insPreview = _inspectDartPdf(bytesPreview);
      expect(insPreview.pageCount, 1);
      expect(insPreview.text, contains('2026-12-16'));
      expect(insPreview.text, contains('Pendiente de firma'));
      expect(insPreview.text, isNot(contains('Firmado el 2026-12-21')));

      // 4d. RMA firmado -> preserva 2026-12-16 y muestra conclusión 2026-12-21 sin filtrar vendedor
      final rmaBytes = await RmaPdfService.generate(
        rmaData: <String, dynamic>{
          'folio_os': 'RMA-26-701',
          'cliente': 'Viridios S.A.',
          'direccion': 'Querétaro',
          'tecnico': 'Alan Terrazas',
          'vendedor_solicitante': 'Dulce Arias',
          'firma_cliente_nombre': 'Luis Pérez',
          'fecha': '2026-12-16',
          'fecha_servicio': '2026-12-16',
          'fecha_conclusion': '2026-12-21T11:30:00-06:00',
          'firmado_at': '2026-12-21T11:30:00-06:00',
        },
        items: const [
          {'equipo': 'Indicador', 'marca': 'Rice Lake', 'modelo': '1280', 'serie': 'SN1', 'notas': 'OK'},
        ],
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        observaciones: 'Entrega completa',
        modoPreviewSinFirma: false,
      );
      final insRma = _inspectDartPdf(rmaBytes);
      expect(insRma.text, contains('2026-12-16'));
      expect(insRma.text, contains('2026-12-21'));
      expect(insRma.text, contains('Firmado el 2026-12-21 11:30'));
      expect(insRma.text, isNot(contains('Dulce Arias')));

      // 4e. OSOI & OSOCS -> fechas en DD / MM / YYYY + sello sin vendedor
      final osoiBytes = await PdfService.instance.buildPdfOsoiBytes(
        osData: {
          'folio_os': 'OSOI-26-010',
          'cliente': 'Thor Químicos',
          'vendedor_solicitante': 'Jessica Colín',
          'tecnico': 'Néstor Arias',
          'nombre_receptor': 'Ana Gómez',
          'fecha': '2026-12-16',
          'fecha_servicio': '2026-12-16',
          'fecha_conclusion': '2026-12-21T09:15:00-06:00',
          'firmado_at': '2026-12-21T09:15:00-06:00',
        },
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        modoPreviewSinFirma: false,
      );
      final insOsoi = _inspectDartPdf(osoiBytes);
      expect(insOsoi.text, contains('16 / 12 / 2026'));
      expect(insOsoi.text, contains('21 / 12 / 2026'));
      expect(insOsoi.text, contains('Firmado el 2026-12-21 09:15'));
      expect(insOsoi.text, isNot(contains('Jessica Colín')));

      final osocsBytes = await PdfService.instance.buildPdfOsocsBytes(
        osData: {
          'folio_os': 'OSOCS-26-011',
          'cliente': 'Thor Químicos',
          'vendedor_solicitante': 'Jessica Colín',
          'tecnico': 'Néstor Arias',
          'nombre_receptor': 'Ana Gómez',
          'fecha': '2026-12-16',
          'fecha_servicio': '2026-12-16',
          'fecha_conclusion': '2026-12-21T10:05:00-06:00',
          'firmado_at': '2026-12-21T10:05:00-06:00',
        },
        firmaTecBase64: _kTinyPngB64,
        firmaCliBase64: _kTinyPngB64,
        modoPreviewSinFirma: false,
      );
      final insOsocs = _inspectDartPdf(osocsBytes);
      expect(insOsocs.text, contains('16 / 12 / 2026'));
      expect(insOsocs.text, contains('21 / 12 / 2026'));
      expect(insOsocs.text, contains('Firmado el 2026-12-21 10:05'));
      expect(insOsocs.text, isNot(contains('Jessica Colín')));
    });
  });
}
