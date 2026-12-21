import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:pesa_tablet/screens/nuevo_doc_screen.dart';
import 'package:pesa_tablet/services/api_service.dart';
import 'package:pesa_tablet/services/auth_service.dart';
import 'package:pesa_tablet/services/mi_calidad_service.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/services/solicitudes_firma_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/services/tipo_servicio_rules.dart';
import 'package:pesa_tablet/utils/osocs_helper.dart';
import 'package:pesa_tablet/utils/osoi_helper.dart';
import 'package:pesa_tablet/utils/re_validator.dart';
import 'package:pesa_tablet/utils/signature_png_exporter.dart';
import 'package:signature/signature.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('OSOI & OSOCS reglas, helpers, validador y PDFs', () {
    test('detectarFormato y getRules reconocen OSOI / OSOCS con y sin ENT-', () {
      for (final f in ['OSOI-26-001', 'ENT-OSOI-26-001']) {
        final r = getRules(folio: f);
        expect(r.formato, FormatoDocumento.observacionesIndicador);
        expect(r.esObservacionesIndicador, isTrue);
        expect(r.esCualquierObservacion, isTrue);
        expect(r.pideCca, isFalse);
        expect(r.pideDve, isFalse);
        expect(r.etiquetaCorta, 'Revisión Indicadores');
      }

      for (final f in ['OSOCS-26-001', 'ENT-OSOCS-26-001']) {
        final r = getRules(folio: f);
        expect(r.formato, FormatoDocumento.observacionesCajaSumadora);
        expect(r.esObservacionesCaja, isTrue);
        expect(r.esCualquierObservacion, isTrue);
        expect(r.pideCca, isFalse);
        expect(r.pideDve, isFalse);
        expect(r.etiquetaCorta, 'Revisión Caja Sumadora');
      }

      expect(getRulesByName('Revisión Indicadores').esObservacionesIndicador, isTrue);
      expect(getRulesByName('Revisión Caja Sumadora').esObservacionesCaja, isTrue);
      // Asegurar que no regresione OSOB, OSOCC o RE
      expect(getRules(folio: 'OSOB-26-001').esObservaciones, isTrue);
      expect(getRules(folio: 'ENT-OSOCC-26-001').esObservacionesCelda, isTrue);
      expect(getRules(folio: 'RE-26-100').esRevisionCeldas, isTrue);
    });

    test('normalizarIndicadoresOsoi soporta 1..N indicadores y base común sin borrar serie', () {
      final list = normalizarIndicadoresOsoi(
        {'cantidad_indicadores': 3},
        baseMarca: 'Rice Lake',
        baseModelo: '920i',
      );
      expect(list.length, 3);
      expect(list[0]['marca'], 'Rice Lake');
      expect(list[2]['modelo'], '920i');
      list[0]['serie'] = 'SN-IND-1';
      list[1]['serie'] = 'SN-IND-2';

      aplicarDatosBaseAIndicadores(list, marca: 'Mettler', modelo: 'IND570');
      expect(list[0]['marca'], 'Mettler');
      expect(list[1]['modelo'], 'IND570');
      expect(list[0]['serie'], 'SN-IND-1');
    });

    test('normalizarCajasOsocs ajusta dinámicamente canales 4/8/Otro y mantiene notas', () {
      final chParsed = parseNumCanalesOsocs('Otro', 12);
      expect(chParsed.label, 'Otro');
      expect(chParsed.numCanales, 12);

      final cajas = normalizarCajasOsocs(
        {'cantidad_cajas': 2},
        baseMarca: 'Fairbanks',
        baseModelo: 'JB8',
        baseCanales: '8',
      );
      expect(cajas.length, 2);
      expect(cajas[0]['num_canales'], 8);
      expect((cajas[0]['revision_canales'] as List).length, 8);
      cajas[0]['serie_id'] = 'CS-A';
      (cajas[0]['revision_canales'] as List)[0]['lectura_nota'] = '10.0mV';

      aplicarDatosBaseACajas(cajas, marca: 'Rice Lake', modelo: 'JB4', canales: '4');
      expect(cajas[0]['num_canales'], 4);
      expect((cajas[0]['revision_canales'] as List).length, 4);
      expect((cajas[0]['revision_canales'] as List)[0]['lectura_nota'], '10.0mV');
      expect(cajas[0]['serie_id'], 'CS-A');
    });

    test('Validador Poka-Yoke OSOI & OSOCS multi-equipo', () {
      final resBadOi = validarCamposObligatoriosOsoiMap({
        'cliente_destino': 'Cliente SA',
        'indicadores': [
          {'marca': 'Rice Lake', 'modelo': '920i', 'serie': ''},
        ],
      });
      expect(resBadOi.isValid, isFalse);

      final resOkOi = validarCamposObligatoriosOsoiMap({
        'cliente_destino': 'Stock / Laboratorio',
        'indicadores': [
          {'marca': 'Rice Lake', 'modelo': '920i', 'serie': 'RL-001'},
          {'marca': 'Avery', 'modelo': 'ZM305', 'tag_bascula': 'IND-02'},
        ],
      });
      expect(resOkOi.isValid, isTrue);

      final resBadCs = validarCamposObligatoriosOsocsMap({
        'cliente_destino': 'Cliente SA',
        'cajas_sumadoras': [
          {'marca': 'Rice Lake', 'modelo': 'JB4', 'serie_id': ''},
        ],
      });
      expect(resBadCs.isValid, isFalse);

      final resOkCs = validarCamposObligatoriosOsocsMap({
        'cliente_destino': 'Cliente SA',
        'cajas_sumadoras': [
          {'marca': 'Rice Lake', 'modelo': 'JB4', 'serie_id': 'CS-1'},
          {'marca': 'Fairbanks', 'modelo': 'JB8', 'serie_id': 'CS-2'},
        ],
      });
      expect(resOkCs.isValid, isTrue);
    });

    test('Generación PDF bytes OSOI y OSOCS multi-equipo (con watermark ENT-)', () async {
      final sigCtrl = SignatureController(
        points: [
          Point(const Offset(10, 20), PointType.tap, 1.0),
          Point(const Offset(80, 45), PointType.move, 1.0),
        ],
      );
      final sigBytes = await exportSignatureToCleanPng(sigCtrl);
      expect(sigBytes, isNotNull);

      final Uint8List pdfOsoi = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'ENT-OSOI-26-001',
          'es_entrenamiento': true,
          'origen': 'CLIENTE',
          'cliente_destino': 'Planta Prueba SA',
          'tecnico': 'Alan Terrazas',
          'indicadores': [
            crearIndicadorOsoi(1, base: {'marca': 'Rice Lake', 'modelo': '920i', 'serie': 'RL-1', 'estado_dictamen': 'APTO / OPERATIVO'}),
            crearIndicadorOsoi(2, base: {'marca': 'Mettler', 'modelo': 'IND570', 'serie': 'MT-2', 'estado_dictamen': 'DAÑADO / REEMPLAZO'}),
          ],
          'observaciones': 'Prueba widget/unit PDF OSOI',
        },
        repRows: const [],
        excRows: const [],
        exacRows: const [],
        modoPreviewSinFirma: false,
      );
      expect(pdfOsoi.length, greaterThan(1500));
      expect(String.fromCharCodes(pdfOsoi.take(5)), '%PDF-');

      final Uint8List pdfOsocs = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'ENT-OSOCS-26-001',
          'es_entrenamiento': true,
          'origen': 'STOCK',
          'cliente_destino': 'Stock / Laboratorio Interno Básculas PESA',
          'tecnico': 'Jhonny Jiménez',
          'cajas_sumadoras': [
            crearCajaOsocs(1, base: {'marca': 'Rice Lake', 'modelo': 'JB4', 'serie_id': 'CS-1', 'canales': '4', 'estado_dictamen': 'APTA / OPERATIVA'}),
            crearCajaOsocs(2, base: {'marca': 'Fairbanks', 'modelo': 'JB8', 'serie_id': 'CS-2', 'canales': '8', 'estado_dictamen': 'MANTENIMIENTO / AJUSTE', 'mantenimiento_realizado': 'Limpieza, Resoldado'}),
          ],
          'observaciones': 'Prueba unit PDF OSOCS',
        },
        repRows: const [],
        excRows: const [],
        exacRows: const [],
        modoPreviewSinFirma: true,
      );
      expect(pdfOsocs.length, greaterThan(1500));
      expect(String.fromCharCodes(pdfOsocs.take(5)), '%PDF-');
    });

    testWidgets('NuevoDocScreen agrupa OBS en 6 tarjetas y despliega 4 subgrupos al seleccionar Observaciones', (tester) async {
      SharedPreferences.setMockInitialValues({});
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(
        const MethodChannel('plugins.it_nomads.com/flutter_secure_storage'),
        (_) async => null,
      );
      addTearDown(() {
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(
          const MethodChannel('plugins.it_nomads.com/flutter_secure_storage'),
          null,
        );
      });
      tester.view.physicalSize = const Size(1280, 900);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      ApiService.instance.setTimeouts(
        connTimeout: const Duration(milliseconds: 50),
        syncTimeout: const Duration(milliseconds: 50),
      );

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider(create: (_) => AuthService()),
            ChangeNotifierProvider(create: (_) => SyncService()),
            ChangeNotifierProvider(create: (_) => MiCalidadService()),
            ChangeNotifierProvider(create: (_) => SolicitudesFirmaService()),
          ],
          child: const MaterialApp(home: NuevoDocScreen()),
        ),
      );
      await tester.pump(const Duration(milliseconds: 400));

      // 6 tarjetas principales y subgrupos ocultos inicialmente
      expect(find.text('Orden de Servicio'), findsOneWidget);
      expect(find.text('Remisión de Material'), findsOneWidget);
      expect(find.text('Revisión de Báscula'), findsOneWidget);
      expect(find.text('Levantamiento de Proyecto'), findsOneWidget);
      expect(find.text('Levantamiento Metrológico'), findsOneWidget);
      expect(find.text('Observaciones'), findsOneWidget);
      expect(find.text('Subgrupo de Observaciones *'), findsNothing);

      // Seleccionar tarjeta Observaciones
      await tester.ensureVisible(find.text('Observaciones'));
      await tester.tap(find.text('Observaciones'));
      await tester.pump(const Duration(milliseconds: 300));

      expect(find.text('Subgrupo de Observaciones *'), findsOneWidget);
      expect(find.text('Revisión de Básculas'), findsOneWidget);
      expect(find.text('Observaciones de Celda(s)'), findsOneWidget);
      expect(find.text('Revisión de Indicador(es)'), findsOneWidget);
      expect(find.text('Revisión de Caja Sumadora(s)'), findsOneWidget);

      // Seleccionar OSOI
      await tester.ensureVisible(find.text('Revisión de Indicador(es)'));
      await tester.tap(find.text('Revisión de Indicador(es)'));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Configuración OSOI — Indicador(es)'), findsOneWidget);

      // Seleccionar OSOCS
      await tester.ensureVisible(find.text('Revisión de Caja Sumadora(s)'));
      await tester.tap(find.text('Revisión de Caja Sumadora(s)'));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Configuración OSOCS — Caja Sumadora(s)'), findsOneWidget);

      // Desmontar y drenar timers pendientes de ApiService
      await tester.pumpWidget(const SizedBox.shrink());
      for (int i = 0; i < 45; i++) {
        await tester.pump(const Duration(milliseconds: 300));
      }
    });
  });
}
