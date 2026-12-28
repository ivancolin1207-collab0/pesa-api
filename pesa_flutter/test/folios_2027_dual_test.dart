// test/folios_2027_dual_test.dart
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/utils/lote_format_helper.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  sqfliteFfiInit();

  group('Sanitización y Nomenclatura Dual 2027', () {
    test('sanitizarFolioArchivo reemplaza / y \\ sin alterar folios estándar', () {
      expect(sanitizarFolioArchivo('OS-27-001/01'), 'OS-27-001_01');
      expect(sanitizarFolioArchivo('ENT-OS-27-001/01'), 'ENT-OS-27-001_01');
      expect(sanitizarFolioArchivo('RMA-27-001'), 'RMA-27-001');
      expect(sanitizarFolioArchivo('OS-26-991'), 'OS-26-991');
    });

    test('extraerPrefijoFolio y ordenarFoliosLote soportan OS-27-LLL/II', () {
      final pDual = extraerPrefijoFolio('OS-27-001/03');
      expect(pDual.prefix, 'OS');
      expect(pDual.year, '27');
      expect(pDual.isEntrenamiento, isFalse);
      expect(pDual.isDual, isTrue);
      expect(pDual.loteNum, 1);
      expect(pDual.individualNum, 3);
      expect(pDual.baseLote, 'OS-27-001');

      final pEnt = extraerPrefijoFolio('ENT-OS-27-002/04');
      expect(pEnt.isEntrenamiento, isTrue);
      expect(pEnt.isDual, isTrue);
      expect(pEnt.baseLote, 'ENT-OS-27-002');

      final ordenados = ordenarFoliosLote<String>(
        ['RMA-27-001', 'OS-27-002/04', 'OS-27-001/03', 'OS-27-001/01', 'OS-27-001/02'],
      );
      expect(ordenados, [
        'OS-27-001/01',
        'OS-27-001/02',
        'OS-27-001/03',
        'OS-27-002/04',
        'RMA-27-001',
      ]);
    });

    test('LoteFormatHelper agrupa lote dual homogéneo, lote mixto 2027, ENT y legado 2026', () {
      final homo = LoteFormatHelper.formatearResumenLote([
        'OS-27-001/03',
        'OS-27-001/01',
        'OS-27-001/02',
      ]);
      expect(homo.esLoteMixto, isFalse);
      expect(homo.foliosResumen, 'OS-27-001/01-03');
      expect(homo.etiquetaLote, 'LOTE OS-27-001/01-03');

      final mixto = LoteFormatHelper.formatearResumenLote([
        'RMA-27-001',
        'OS-27-001/02',
        'OS-27-001/01',
      ]);
      expect(mixto.esLoteMixto, isTrue);
      expect(mixto.foliosResumen, 'OS-27-001/01-02 + RMA-27-001');
      expect(mixto.etiquetaLote, 'LOTE MIXTO · OS-27-001/01-02 + RMA-27-001');

      final entHomo = LoteFormatHelper.formatearResumenLote([
        'ENT-OS-27-001/02',
        'ENT-OS-27-001/01',
      ]);
      expect(entHomo.foliosResumen, 'ENT-OS-27-001/01-02');

      final legacy26 = LoteFormatHelper.formatearResumenLote([
        'OS-26-979',
        'OS-26-977',
        'OS-26-978',
      ]);
      expect(legacy26.esLoteMixto, isFalse);
      expect(legacy26.foliosResumen, 'OS-26-977 al OS-26-979');
    });
  });

  group('LocalDbService.calcularSiguienteFolioLocal 2027', () {
    test('calcula contadores 2027 duales, reinicio no-OS, aislamiento ENT y legado 2026', () async {
      final db = await databaseFactoryFfi.openDatabase(
        inMemoryDatabasePath,
        options: OpenDatabaseOptions(
          version: 15,
          onCreate: (d, v) => LocalDbService.instance.runOnCreateForTest(d, v),
          onUpgrade: (d, o, n) => LocalDbService.instance.runOnUpgradeForTest(d, o, n),
          onOpen: (d) => LocalDbService.instance.runOnOpenForTest(d),
        ),
      );
      LocalDbService.instance.attachTestDbForTesting(db);
      addTearDown(() async {
        LocalDbService.instance.attachTestDbForTesting(null);
        await db.close();
      });

      final pvEmpty = await LocalDbService.instance.calcularSiguienteFolioLocal(
        'OS',
        anio: 2027,
        cantidad: 3,
      );
      expect(pvEmpty['es_dual'], isTrue);
      expect(pvEmpty['folio_inicial'], 'OS-27-001/01');
      expect(pvEmpty['resumen_preview'], 'OS-27-001/01-03');

      await db.insert('ordenes_servicio', {
        'folio_os': 'OS-26-991',
        'tipo_documento': 'OS',
        'fecha': '2026-12-28',
        'es_entrenamiento': 0,
      });
      for (final f in ['OS-27-001/01', 'OS-27-001/02', 'OS-27-001/03']) {
        await db.insert('ordenes_servicio', {
          'folio_os': f,
          'tipo_documento': 'OS',
          'fecha': '2027-01-02',
          'es_entrenamiento': 0,
        });
      }
      await db.insert('ordenes_servicio', {
        'folio_os': 'ENT-OS-27-001/01',
        'tipo_documento': 'OS',
        'fecha': '2027-01-02',
        'es_entrenamiento': 1,
      });

      final pvNextSingle = await LocalDbService.instance.calcularSiguienteFolioLocal(
        'OS',
        anio: 2027,
        cantidad: 1,
      );
      expect(pvNextSingle['folio_inicial'], 'OS-27-002/04');
      expect(pvNextSingle['consecutivo'], 4);

      final pvRma27 = await LocalDbService.instance.calcularSiguienteFolioLocal(
        'RMA',
        anio: 2027,
        cantidad: 1,
      );
      expect(pvRma27['folio_inicial'], 'RMA-27-001');

      final pvEnt27 = await LocalDbService.instance.calcularSiguienteFolioLocal(
        'OS',
        anio: 2027,
        entrenamiento: true,
        cantidad: 1,
      );
      expect(pvEnt27['folio_inicial'], 'ENT-OS-27-002/02');

      final pvLegacy26 = await LocalDbService.instance.calcularSiguienteFolioLocal(
        'OS',
        anio: 2026,
        cantidad: 1,
      );
      expect(pvLegacy26['folio_inicial'], 'OS-26-992');
      expect(pvLegacy26['es_dual'], isFalse);
    });
  });
}
