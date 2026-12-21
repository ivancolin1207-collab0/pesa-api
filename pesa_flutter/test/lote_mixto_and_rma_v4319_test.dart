import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:pesa_tablet/screens/nuevo_doc_screen.dart';
import 'package:pesa_tablet/services/api_service.dart';
import 'package:pesa_tablet/services/auth_service.dart';
import 'package:pesa_tablet/services/mi_calidad_service.dart';
import 'package:pesa_tablet/services/rma_pdf_service.dart';
import 'package:pesa_tablet/services/solicitudes_firma_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/utils/lote_format_helper.dart';
import 'package:pesa_tablet/utils/rma_helper.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('LoteFormatHelper & RmaHelper v4.3.19', () {
    test('ordenarFoliosLote y formatearResumenLote para Lote Mixto respetan orden y rango <= 100', () {
      final sorted = ordenarFoliosLote<String>([
        'OSOI-26-004',
        'RMA-26-653',
        'OS-26-956',
        'ENT-OSOCC-26-002',
      ]);
      expect(sorted, ['OS-26-956', 'RMA-26-653', 'ENT-OSOCC-26-002', 'OSOI-26-004']);

      final res = LoteFormatHelper.formatearResumenLote(
        ['RMA-26-653', 'OS-26-956'],
        modalidad: 'Digital',
      );
      expect(res.esLoteMixto, isTrue);
      expect(res.total, 2);
      expect(res.etiquetaLote.contains('LOTE MIXTO'), isTrue);
      expect(res.desgloseTipos, '1 OS · 1 RMA');
      expect(res.rangoLote.length, lessThanOrEqualTo(100));
      expect(res.foliosResumen.contains('RMA-26-653 a OS-26-956'), isFalse);
    });

    test('RmaHelper conserva filas solo con serie y evita que "" sobrescriba observaciones reales', () {
      final partidas = RmaHelper.normalizarPartidasRma([
        {'cantidad': 1, 'no_parte': '', 'descripcion': '', 'serie': 'SN-UNICO-44'},
        {'cantidad': 1, 'no_parte': 'RL-000', 'descripcion': 'Descripción del material', 'serie': ''},
      ]);
      expect(partidas.length, 1);
      expect(partidas.first['serie'], 'SN-UNICO-44');

      final obs = RmaHelper.resolverObservacionesRma(
        {
          'observaciones': 'Nota capturada en oficina',
          'datos_tecnicos_json': {'observaciones': 'Backup DT'},
        },
        overrideObs: '',
      );
      expect(obs, 'Nota capturada en oficina');

      final mergedDt = RmaHelper.mergeDatosTecnicosJsonRma(
        '{"folio_os":"ENT-RMA-26-1"}',
        partidas: partidas,
        observaciones: obs,
        folio: 'ENT-RMA-26-1',
      );
      expect(mergedDt.contains('SN-UNICO-44'), isTrue);
      expect(mergedDt.contains('Nota capturada en oficina'), isTrue);
    });

    test('RmaPdfService genera PDF válido cuando observaciones override llega "" vs control vacío', () async {
      final bytesPrefill = await RmaPdfService.generate(
        rmaData: {
          'folio_rma': 'ENT-RMA-26-501',
          'cliente': 'Thor Químicos',
          'observaciones': 'Observación prellenada desde oficina',
        },
        items: const [
          {'cantidad': 1, 'no_parte': 'RL-420', 'descripcion': 'Celda', 'serie': 'SN-1'},
        ],
        observaciones: '',
        modoPreviewSinFirma: true,
      );
      expect(bytesPrefill.length, greaterThan(1200));
      expect(String.fromCharCodes(bytesPrefill.take(5)), '%PDF-');

      final bytesEmpty = await RmaPdfService.generate(
        rmaData: {
          'folio_rma': 'ENT-RMA-26-502',
          'cliente': 'Control Vacío',
        },
        items: const [],
        observaciones: '',
        modoPreviewSinFirma: true,
      );
      expect(bytesEmpty.length, greaterThan(1000));
      expect(String.fromCharCodes(bytesEmpty.take(5)), '%PDF-');
    });
  });

  group('NuevoDocScreen Lote Mixto & RMA Responsive', () {
    for (final size in [const Size(360, 800), const Size(1024, 768)]) {
      testWidgets('Soporta Un solo tipo <-> Lote Mixto y RMA sin overflow en ${size.width.toInt()}x${size.height.toInt()}', (tester) async {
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

        tester.view.physicalSize = size;
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        ApiService.instance.setTimeouts(
          connTimeout: const Duration(milliseconds: 50),
          syncTimeout: const Duration(milliseconds: 50),
        );

        final errors = <FlutterErrorDetails>[];
        final prevOnError = FlutterError.onError;
        FlutterError.onError = (d) => errors.add(d);
        addTearDown(() => FlutterError.onError = prevOnError);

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

        // 1. Cambiar a modo Lote Mixto
        final btnMixed = find.byKey(const Key('btn_mode_mixed'));
        await tester.ensureVisible(btnMixed);
        await tester.tap(btnMixed);
        await tester.pump(const Duration(milliseconds: 300));

        expect(find.text('Composición del Lote Mixto'), findsOneWidget);
        expect(find.byKey(const Key('mix_card_OS')), findsOneWidget);
        expect(find.byKey(const Key('mix_card_RMA')), findsOneWidget);

        // 2. Pulsar atajo + 1 OS + 1 RMA
        final presetBtn = find.text('+ 1 OS + 1 RMA');
        await tester.ensureVisible(presetBtn);
        await tester.tap(presetBtn);
        await tester.pump(const Duration(milliseconds: 300));

        expect(find.text('1 × OS'), findsOneWidget);
        expect(find.text('1 × RMA'), findsOneWidget);
        expect(find.text('Partidas / Refacciones a Entregar (RMA)'), findsOneWidget);

        // 3. Regresar a Un solo tipo y seleccionar RMA
        final btnSingle = find.byKey(const Key('btn_mode_single'));
        await tester.ensureVisible(btnSingle);
        await tester.tap(btnSingle);
        await tester.pump(const Duration(milliseconds: 300));

        final cardRma = find.text('Remisión de Material');
        await tester.ensureVisible(cardRma);
        await tester.tap(cardRma);
        await tester.pump(const Duration(milliseconds: 300));

        expect(find.text('Partidas / Refacciones a Entregar (RMA)'), findsOneWidget);

        // Drenar timers pendientes
        await tester.pumpWidget(const SizedBox.shrink());
        for (int i = 0; i < 45; i++) {
          await tester.pump(const Duration(milliseconds: 300));
        }

        final overflowErrors = errors
            .where((e) => e.toString().toLowerCase().contains('overflowed'))
            .toList();
        expect(overflowErrors, isEmpty, reason: overflowErrors.map((e) => e.exceptionAsString()).join('\n'));
      });
    }
  });
}
