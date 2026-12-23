// test/sqlite_schema_integrity_v4320_test.dart
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:pesa_tablet/screens/os_list_screen.dart';
import 'package:pesa_tablet/services/api_service.dart';
import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';

Directory _resolveLibDir() {
  final direct = Directory('lib');
  if (direct.existsSync()) return direct;
  final nested = Directory('pesa_flutter/lib');
  if (nested.existsSync()) return nested;
  throw StateError('No se encontró directorio lib/ desde ${Directory.current.path}');
}

class _ParsedCreateTable {
  final String filePath;
  final int startLine;
  final String tableName;
  final String ddl;
  final List<String> columns;
  final List<String> duplicates;

  _ParsedCreateTable({
    required this.filePath,
    required this.startLine,
    required this.tableName,
    required this.ddl,
    required this.columns,
    required this.duplicates,
  });
}

List<_ParsedCreateTable> _extractAllCreateTables(Directory libDir) {
  final out = <_ParsedCreateTable>[];
  final createRegex = RegExp(
    r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(',
    caseSensitive: false,
  );
  const constraintKeywords = {
    'primary',
    'unique',
    'foreign',
    'check',
    'constraint',
  };

  final dartFiles = libDir
      .listSync(recursive: true)
      .whereType<File>()
      .where((f) {
        final name = f.uri.pathSegments.isEmpty ? '' : f.uri.pathSegments.last;
        return name.toLowerCase().endsWith('.dart') && !name.startsWith('._');
      })
      .toList()
    ..sort((a, b) => a.path.compareTo(b.path));

  for (final file in dartFiles) {
    final txt = file.readAsStringSync();
    for (final m in createRegex.allMatches(txt)) {
      final tableName = m.group(1)!;
      final startLine = '\n'.allMatches(txt.substring(0, m.start)).length + 1;
      final openParenIdx = m.end - 1;
      int depth = 0;
      int endIdx = openParenIdx;
      while (endIdx < txt.length) {
        final ch = txt[endIdx];
        if (ch == '(') {
          depth++;
        } else if (ch == ')') {
          depth--;
          if (depth == 0) break;
        }
        endIdx++;
      }
      final body = txt.substring(openParenIdx + 1, endIdx);
      final ddl = txt.substring(m.start, endIdx + 1);

      // Split top-level comma-separated definitions (respecting nested parens).
      final parts = <String>[];
      final buf = StringBuffer();
      int parenDepth = 0;
      for (int i = 0; i < body.length; i++) {
        final ch = body[i];
        if (ch == '(') parenDepth++;
        if (ch == ')') parenDepth--;
        if (ch == ',' && parenDepth == 0) {
          parts.add(buf.toString());
          buf.clear();
        } else {
          buf.write(ch);
        }
      }
      if (buf.isNotEmpty) parts.add(buf.toString());

      final seen = <String>{};
      final cols = <String>[];
      final dups = <String>[];
      for (final rawPart in parts) {
        final cleaned = rawPart
            .split('\n')
            .map((l) => l.replaceAll(RegExp(r'--.*$'), '').trim())
            .where((l) => l.isNotEmpty)
            .join(' ')
            .trim();
        if (cleaned.isEmpty) continue;
        final token = cleaned
            .split(RegExp(r'\s+'))
            .first
            .replaceAll(RegExp(r'["`\[\]]'), '')
            .toLowerCase();
        if (token.isEmpty || constraintKeywords.contains(token)) continue;
        if (!seen.add(token)) {
          dups.add(token);
        } else {
          cols.add(token);
        }
      }

      out.add(
        _ParsedCreateTable(
          filePath: file.path,
          startLine: startLine,
          tableName: tableName,
          ddl: ddl,
          columns: cols,
          duplicates: dups,
        ),
      );
    }
  }
  return out;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  sqfliteFfiInit();

  Future<Database> openFreshInMemoryDb({int version = 15}) async {
    return databaseFactoryFfi.openDatabase(
      inMemoryDatabasePath,
      options: OpenDatabaseOptions(
        version: version,
        onConfigure: (db) async {
          await db.execute('PRAGMA foreign_keys = ON');
        },
        onCreate: (db, v) => LocalDbService.instance.runOnCreateForTest(db, v),
        onUpgrade: (db, oldV, newV) =>
            LocalDbService.instance.runOnUpgradeForTest(db, oldV, newV),
        onOpen: (db) => LocalDbService.instance.runOnOpenForTest(db),
      ),
    );
  }

  group('SQLite Schema Integrity & Idempotent Migrations v4.3.20+183', () {
    test('Auditoría DDL estática: 0 columnas duplicadas en TODOS los CREATE TABLE y sin ALTER directo', () async {
      final libDir = _resolveLibDir();
      final tables = _extractAllCreateTables(libDir);
      expect(tables, isNotEmpty);

      final ordenesDefs = tables
          .where((t) => t.tableName.toLowerCase() == 'ordenes_servicio')
          .toList();
      expect(ordenesDefs.length, 1, reason: 'Debe existir exactamente 1 DDL CREATE TABLE ordenes_servicio');
      expect(ordenesDefs.first.columns.contains('unidad_medida'), isTrue);
      expect(ordenesDefs.first.columns.contains('id_lote'), isTrue);
      expect(ordenesDefs.first.columns.contains('rango_lote'), isTrue);

      for (final t in tables) {
        expect(
          t.duplicates,
          isEmpty,
          reason: '${t.filePath}:${t.startLine} (${t.tableName}) tiene columnas duplicadas: ${t.duplicates}',
        );
        // Ejecutar también cada DDL CREATE TABLE aislado en SQLite FFI en memoria
        final mem = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
        try {
          await mem.execute(t.ddl);
        } finally {
          await mem.close();
        }
      }

      // Verificar que NO queden ALTER TABLE ... ADD COLUMN directos fuera de ensureColumn
      final dartFiles = libDir
          .listSync(recursive: true)
          .whereType<File>()
          .where((f) {
            final name = f.uri.pathSegments.isEmpty ? '' : f.uri.pathSegments.last;
            return name.toLowerCase().endsWith('.dart') && !name.startsWith('._');
          });
      for (final file in dartFiles) {
        final lines = file.readAsLinesSync();
        for (int i = 0; i < lines.length; i++) {
          final line = lines[i];
          if (line.toUpperCase().contains('ALTER TABLE')) {
            expect(
              line.contains(r'$table ADD COLUMN $column'),
              isTrue,
              reason: 'ALTER TABLE directo sin _ensureColumn encontrado en ${file.path}:${i + 1}: $line',
            );
          }
        }
      }
    });

    test('Ejecución real onCreate + onOpen + tablas auxiliares en SQLite FFI sin SQLITE_ERROR', () async {
      final db = await openFreshInMemoryDb(version: 15);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await db.close();
      });

      await LocalDbService.instance.ensureAllAuxTablesForTest(db);

      final info = await db.rawQuery('PRAGMA table_info(ordenes_servicio)');
      final colNames = info.map((r) => (r['name'] ?? '').toString().toLowerCase()).toList();
      expect(colNames.length, colNames.toSet().length, reason: 'PRAGMA table_info no debe tener duplicados');

      for (final requiredCol in const [
        'local_id',
        'folio_os',
        'unidad_medida',
        'id_lote',
        'rango_lote',
        'orden_en_lote',
        'partidas',
        'datos_tecnicos_json',
        'excentricidad_icono',
        'excentricidad_otro_especificacion',
        'email_status',
        'creado_formato_at',
        'firmado_at',
        'fecha_servicio',
        'fecha_conclusion',
        'fecha_servicio_origen',
        'fecha_servicio_ajustada_por',
        'fecha_servicio_ajustada_at',
        'fecha_servicio_motivo_ajuste',
      ]) {
        expect(colNames.contains(requiredCol), isTrue, reason: 'Falta columna $requiredCol en ordenes_servicio');
      }
    });

    test('Migraciones onUpgrade (v10 -> v15), onOpen y ensureColumn son 100% idempotentes en doble ejecución', () async {
      final legacyDb = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await legacyDb.close();
      });

      // Simular tabla v10 real sin columnas v11/v12/v13/v14/v15
      await legacyDb.execute('''
        CREATE TABLE IF NOT EXISTS ordenes_servicio (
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
          tipo_servicio TEXT
        )
      ''');

      // Ejecutar onUpgrade dos veces seguidas + ensureColumn dos veces + onOpen dos veces
      await LocalDbService.instance.runOnUpgradeForTest(legacyDb, 10, 15);
      await LocalDbService.instance.runOnUpgradeForTest(legacyDb, 10, 15);
      await LocalDbService.ensureColumn(legacyDb, 'ordenes_servicio', 'unidad_medida', "TEXT DEFAULT 'kg'");
      await LocalDbService.ensureColumn(legacyDb, 'ordenes_servicio', 'unidad_medida', "TEXT DEFAULT 'kg'");
      await LocalDbService.ensureColumn(legacyDb, 'ordenes_servicio', 'orden_en_lote', 'INTEGER');
      await LocalDbService.ensureColumn(legacyDb, 'ordenes_servicio', 'orden_en_lote', 'INTEGER');
      await LocalDbService.instance.runOnOpenForTest(legacyDb);
      await LocalDbService.instance.runOnOpenForTest(legacyDb);

      final info = await legacyDb.rawQuery('PRAGMA table_info(ordenes_servicio)');
      final cols = info.map((r) => (r['name'] ?? '').toString().toLowerCase()).toSet();
      expect(cols.contains('unidad_medida'), isTrue);
      expect(cols.contains('id_lote'), isTrue);
      expect(cols.contains('rango_lote'), isTrue);
      expect(cols.contains('orden_en_lote'), isTrue);
      expect(cols.contains('partidas'), isTrue);
      expect(cols.contains('email_status'), isTrue);
      expect(cols.contains('creado_formato_at'), isTrue);
      expect(cols.contains('excentricidad_icono'), isTrue);
      expect(cols.contains('fecha_servicio'), isTrue);
      expect(cols.contains('fecha_conclusion'), isTrue);
      expect(cols.contains('fecha_servicio_origen'), isTrue);
      expect(cols.contains('fecha_servicio_ajustada_por'), isTrue);
    });

    test('CRUD real en SQLite para OS, RMA, OSOI y OSOCS vía LocalDbService.upsertOs / getOsByFolio', () async {
      final db = await openFreshInMemoryDb(version: 15);
      LocalDbService.instance.attachTestDbForTesting(db);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await db.close();
      });

      final lotes = <Map<String, dynamic>>[
        {
          'folio_os': 'OS-26-990',
          'tipo_documento': 'OS',
          'id_tecnico': 9,
          'cliente': 'Thor Químicos',
          'sucursal': 'Planta Pedro Escobedo',
          'tipo_servicio': 'Calibración + Ajuste',
          'unidad_medida': 'kg',
          'id_lote': 'LOTE-MIX-4320',
          'rango_lote': '1 OS · 1 RMA · 1 OSOI · 1 OSOCS',
          'orden_en_lote': 1,
          'modalidad': 'Digital',
        },
        {
          'folio_os': 'RMA-26-660',
          'tipo_documento': 'RMA',
          'id_tecnico': 9,
          'cliente': 'Thor Químicos',
          'sucursal': 'Planta Pedro Escobedo',
          'tipo_servicio': 'Remisión de Material',
          'id_lote': 'LOTE-MIX-4320',
          'orden_en_lote': 2,
          'observaciones': 'Entrega de indicador RL-420 prellenada desde oficina',
          'partidas': const [
            {'cantidad': 1, 'no_parte': 'RL-420', 'descripcion': 'Indicador digital', 'serie': 'SN-RMA-99'},
          ],
          'modalidad': 'Digital',
        },
        {
          'folio_os': 'OSOI-26-010',
          'tipo_documento': 'OSOI',
          'id_tecnico': 9,
          'cliente': 'Thor Químicos',
          'sucursal': 'Planta Pedro Escobedo',
          'tipo_servicio': 'Revisión Indicadores',
          'id_lote': 'LOTE-MIX-4320',
          'orden_en_lote': 3,
          'datos_tecnicos_json': jsonEncode({
            'tipo_documento': 'OSOI',
            'indicadores': [
              {'marca': 'Rice Lake', 'modelo': '480', 'serie': 'IND-01'},
            ],
          }),
          'modalidad': 'Digital',
        },
        {
          'folio_os': 'OSOCS-26-011',
          'tipo_documento': 'OSOCS',
          'id_tecnico': 9,
          'cliente': 'Thor Químicos',
          'sucursal': 'Planta Pedro Escobedo',
          'tipo_servicio': 'Revisión Caja Sumadora',
          'id_lote': 'LOTE-MIX-4320',
          'orden_en_lote': 4,
          'datos_tecnicos_json': jsonEncode({
            'tipo_documento': 'OSOCS',
            'cajas': [
              {'marca': 'Rice Lake', 'modelo': 'JB4SS', 'canales': 4},
            ],
          }),
          'modalidad': 'Digital',
        },
      ];

      for (final item in lotes) {
        final ok = await LocalDbService.instance.upsertOs(item);
        expect(ok, isTrue, reason: 'Falló upsertOs para ${item['folio_os']}');
      }

      final osRow = await LocalDbService.instance.getOsByFolio('OS-26-990');
      final rmaRow = await LocalDbService.instance.getOsByFolio('RMA-26-660');
      final osoiRow = await LocalDbService.instance.getOsByFolio('OSOI-26-010');
      final osocsRow = await LocalDbService.instance.getOsByFolio('OSOCS-26-011');

      expect(osRow?['unidad_medida'], 'kg');
      expect(osRow?['orden_en_lote'], 1);
      expect(rmaRow?['orden_en_lote'], 2);
      expect(rmaRow?['observaciones'], contains('Entrega de indicador RL-420'));
      expect((rmaRow?['partidas'] ?? '').toString(), contains('SN-RMA-99'));
      expect(osoiRow?['orden_en_lote'], 3);
      expect((osoiRow?['datos_tecnicos_json'] ?? '').toString(), contains('IND-01'));
      expect(osocsRow?['orden_en_lote'], 4);
      expect((osocsRow?['datos_tecnicos_json'] ?? '').toString(), contains('JB4SS'));
    });
  });

  group('Separación Visual Error BD local vs Error servidor', () {
    setUp(() {
      SharedPreferences.setMockInitialValues({});
    });

    testWidgets('DatabaseException clasifica localDbError y SyncStatusChip + MobileDashboardHeader muestran "Error BD local" con detalle', (tester) async {
      // Provocar una DatabaseException real de SQLite (duplicate column name) en zona async real
      Object? realDbError;
      await tester.runAsync(() async {
        final badDb = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath);
        try {
          await badDb.execute('CREATE TABLE falla_test (unidad_medida TEXT, unidad_medida TEXT)');
        } catch (e) {
          realDbError = e;
        } finally {
          await badDb.close();
        }
      });
      expect(realDbError, isA<DatabaseException>());
      expect(classifySyncError(realDbError!), SyncErrorKind.localDbError);
      expect(
        classifySyncError(
          'DatabaseException(duplicate column name: unidad_medida (code 1 SQLITE_ERROR[1]))',
        ),
        SyncErrorKind.localDbError,
      );
      expect(
        classifySyncError(ApiHttpException(500, '/api/v1/ordenes', 'Internal Server Error')),
        SyncErrorKind.serverError,
      );

      final dbSync = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => true,
        pullOrders: (_) async => throw realDbError!,
        pullCampoCatalogos: () async => throw realDbError!,
        pullEquipos: () async {},
        pullFirma: () async {},
      );
      addTearDown(dbSync.dispose);
      await tester.runAsync(() => dbSync.performSync());
      expect(dbSync.state, SyncState.error);
      expect(dbSync.lastErrorKind, SyncErrorKind.localDbError);
      expect(dbSync.isLocalDbError, isTrue);
      expect(dbSync.errorMessage, contains('Error BD local'));
      expect(dbSync.errorMessage, contains('duplicate column name'));

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Column(
              children: [
                SyncStatusChip(sync: dbSync),
                MobileDashboardHeader(
                  displayName: 'Técnico Prueba',
                  syncState: dbSync.state,
                  syncErrorMessage: dbSync.errorMessage,
                  isLocalDbError: dbSync.isLocalDbError,
                  hideTecnico: true,
                  onOpenMenu: () {},
                  onSync: () {},
                  onCancelSync: () {},
                  onNewDoc: () {},
                  onOpenMiCalidad: () {},
                  onToggleTheme: () {},
                ),
              ],
            ),
          ),
        ),
      );

      expect(find.text('Error BD local'), findsNWidgets(2));
      expect(find.text('Error servidor'), findsNothing);

      // Contrastar contra error HTTP 500 real de servidor
      final srvSync = SyncService.forTest(
        isAuthenticated: () => true,
        userRole: () => 'TECNICO',
        pingServer: () async => true,
        pullOrders: (_) async => throw ApiHttpException(500, '/api/v1/ordenes', 'Boom'),
        pullCampoCatalogos: () async => throw ApiHttpException(500, '/api/v1/catalogos/campo', 'Boom'),
        pullEquipos: () async {},
        pullFirma: () async {},
      );
      addTearDown(srvSync.dispose);
      await tester.runAsync(() => srvSync.performSync());
      expect(srvSync.lastErrorKind, SyncErrorKind.serverError);
      expect(srvSync.isLocalDbError, isFalse);

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SyncStatusChip(sync: srvSync),
          ),
        ),
      );
      expect(find.text('Error servidor'), findsOneWidget);
      expect(find.text('Error BD local'), findsNothing);
    });
  });
}
