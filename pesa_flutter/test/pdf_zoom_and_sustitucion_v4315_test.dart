import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:pesa_tablet/screens/pdf_preview_aprobacion_screen.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/widgets/enlaces_sustitucion_table.dart';
import 'package:pesa_tablet/widgets/zoomable_pdf_preview.dart';

Uint8List _buildDummyPagePng() {
  final image = img.Image(width: 240, height: 310, numChannels: 3);
  img.fill(image, color: img.ColorRgb8(255, 255, 255));
  img.drawRect(image, x1: 12, y1: 12, x2: 228, y2: 298, color: img.ColorRgb8(200, 16, 46));
  return Uint8List.fromList(img.encodePng(image));
}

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

  group('v4.3.15+178: Zoom fluido en PDF y ERROR MÁXIMO ENCONTRADO en Sustitución', () {
    for (final size in const [Size(1024, 768), Size(360, 800)]) {
      testWidgets('PdfPreviewAprobacionScreen con zoom controles + doble toque a ${size.width.toInt()}x${size.height.toInt()}', (tester) async {
        tester.view.physicalSize = size;
        tester.view.devicePixelRatio = 1.0;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);

        final fakePng = _buildDummyPagePng();
        bool approved = false;

        await tester.pumpWidget(
          MaterialApp(
            home: Builder(
              builder: (context) => PdfPreviewAprobacionScreen(
                folio: 'OS-26-911',
                pdfBytes: Uint8List.fromList([1, 2, 3, 4]),
                tipoDocumento: 'Orden de Servicio (OS)',
                pageRasterizer: (_) async => [fakePng, fakePng],
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.byType(ZoomablePdfPreview), findsOneWidget);
        expect(find.text('100%'), findsOneWidget);
        expect(find.text('2 hojas'), findsOneWidget);
        expect(find.text('Volver a Corregir'), findsOneWidget);
        expect(find.text('Estoy de Acuerdo — Pasar a Firmar'), findsOneWidget);

        // Acercar con botón '+'
        await tester.tap(find.byKey(const Key('pdf_zoom_in')));
        await tester.pumpAndSettle();
        final iv = tester.widget<InteractiveViewer>(find.byKey(const Key('pdf_interactive_viewer')));
        expect(iv.transformationController!.value.getMaxScaleOnAxis(), greaterThan(1.15));

        // Alejar con botón '-'
        await tester.tap(find.byKey(const Key('pdf_zoom_out')));
        await tester.pumpAndSettle();
        expect(iv.transformationController!.value.getMaxScaleOnAxis(), closeTo(1.0, 0.05));

        // Doble toque acerca ~2.4x y vuelve a 1.0x al repetir
        final center = tester.getCenter(find.byKey(const Key('pdf_interactive_viewer')));
        await tester.tapAt(center);
        await tester.pump(const Duration(milliseconds: 40));
        await tester.tapAt(center);
        await tester.pumpAndSettle();
        expect(iv.transformationController!.value.getMaxScaleOnAxis(), closeTo(2.4, 0.1));

        // Resetear con Ajustar
        await tester.tap(find.byKey(const Key('pdf_zoom_fit')));
        await tester.pumpAndSettle();
        expect(iv.transformationController!.value.getMaxScaleOnAxis(), closeTo(1.0, 0.05));
        expect(approved, isFalse);
      });
    }

    test('PdfService Sustitución (OS-26-911) muestra ERROR MÁXIMO ENCONTRADO = 45 sin Inicial/Final en Linealidad', () async {
      final exacSust = <Map<String, dynamic>>[
        {'n': 1, 'pesas': 2000, 'agua': 0,     'agua_pesas': 2000,  'indicacion': 2000,  'regreso': 0,     'error': 0},
        {'n': 2, 'pesas': 2000, 'agua': 2000,  'agua_pesas': 4000,  'indicacion': 3975,  'regreso': 2000,  'error': -25},
        {'n': 3, 'pesas': 2000, 'agua': 3995,  'agua_pesas': 5995,  'indicacion': 5965,  'regreso': 3995,  'error': -30},
        {'n': 4, 'pesas': 2000, 'agua': 6000,  'agua_pesas': 8000,  'indicacion': 7955,  'regreso': 6000,  'error': -45},
        {'n': 5, 'pesas': 2000, 'agua': 7995,  'agua_pesas': 9995,  'indicacion': 9960,  'regreso': 7995,  'error': -35},
        {'n': 6, 'pesas': 2000, 'agua': 10005, 'agua_pesas': 12005, 'indicacion': 11960, 'regreso': 10005, 'error': -45},
      ];
      final repRows = <Map<String, dynamic>>[
        {'carga': 2000, 'l_inicial': 2015, 'l_final': 2000},
        {'carga': 2000, 'l_inicial': 2015, 'l_final': 2000},
        {'carga': 2000, 'l_inicial': 2015, 'l_final': 2000},
      ];
      final osSust = <String, dynamic>{
        'folio_os': 'OS-26-911',
        'folio': 'OS-26-911',
        'modalidad': 'Digital',
        'tipo_servicio': 'Calibración + Ajuste',
        'cliente': 'Thor Químicos de México S.A. De C.V.',
        'direccion': 'Autopista México - Querétaro km 182',
        'marca': 'Applied Weighing International',
        'modelo': 'Stratus 200P',
        'ns': '020635',
        'id_equipo': 'R-8401',
        'tipo_instrumento': 'Báscula tipo tanque',
        'alcance_max': 15000,
        'div_minima': 5,
        'puntos_apoyo': 4,
        'ubicacion': 'Odín',
        'numero_cca': 'CCA.26.02328',
        'aplica_excentricidad': false,
        'motivo_no_excentricidad': 'Báscula tipo: Tanque',
        'aplica_cargas_sustitucion': true,
        'observaciones': 'Se realiza prueba con enlaces de sustitución.',
      };

      final bytesSust = await PdfService.instance.buildPdfBytes(
        osData: osSust,
        repRows: repRows,
        excRows: const [],
        exacRows: exacSust,
        modoPreviewSinFirma: true,
      );
      expect(bytesSust.length, greaterThan(1000));
      final txtSust = _extractPdfText(bytesSust);
      expect(txtSust, contains('ERROR MÁXIMO ENCONTRADO:'));
      expect(txtSust, contains('45'));
      // Solo Repetibilidad lleva dual ERROR MÁX. INICIAL / FINAL (1 vez cada uno)
      expect(RegExp(r'ERROR MÁX\. INICIAL:').allMatches(txtSust).length, 1);
      expect(RegExp(r'ERROR MÁX\. FINAL:').allMatches(txtSust).length, 1);

      // Caso normal (sin sustitución) conserva 2 footers duales (Repetibilidad + Exactitud)
      final osNorm = Map<String, dynamic>.from(osSust)
        ..['folio_os'] = 'OS-26-912'
        ..['folio'] = 'OS-26-912'
        ..['aplica_cargas_sustitucion'] = false
        ..['aplica_enlaces_sustitucion'] = false;
      final bytesNorm = await PdfService.instance.buildPdfBytes(
        osData: osNorm,
        repRows: repRows,
        excRows: const [],
        exacRows: const [
          {'carga': 2000, 'l_inicial': 2015, 'l_final': 2000},
        ],
        modoPreviewSinFirma: true,
      );
      final txtNorm = _extractPdfText(bytesNorm);
      expect(txtNorm, isNot(contains('ERROR MÁXIMO ENCONTRADO:')));
      expect(RegExp(r'ERROR MÁX\. INICIAL:').allMatches(txtNorm).length, 2);
      expect(RegExp(r'ERROR MÁX\. FINAL:').allMatches(txtNorm).length, 2);
    });
  });

  group('v4.3.16+179: OS-26-921 Sustitución exclusiva ERROR MÁXIMO ENCONTRADO', () {
    final exac921 = <Map<String, dynamic>>[
      {'n': 1, 'pesas': 2000, 'agua': 0,    'agua_pesas': 2000,  'indicacion': 2010,  'regreso': 0,    'error': 10},
      {'n': 2, 'pesas': 2000, 'agua': 2000, 'agua_pesas': 4000,  'indicacion': 3990,  'regreso': 2000, 'error': -10},
      {'n': 3, 'pesas': 2000, 'agua': 4000, 'agua_pesas': 6000,  'indicacion': 6000,  'regreso': 4000, 'error': 0},
      {'n': 4, 'pesas': 2000, 'agua': 6000, 'agua_pesas': 8000,  'indicacion': 8020,  'regreso': 6000, 'error': 20},
      {'n': 5, 'pesas': 2000, 'agua': 8000, 'agua_pesas': 10000, 'indicacion': 10025, 'regreso': 8025, 'error': 25},
    ];
    final rep921 = <Map<String, dynamic>>[
      {'carga': 2000, 'l_inicial': 2010, 'l_final': 2000},
      {'carga': 2000, 'l_inicial': 2010, 'l_final': 2000},
      {'carga': 2000, 'l_inicial': 2010, 'l_final': 2000},
    ];
    final base921 = <String, dynamic>{
      'folio_os': 'OS-26-921',
      'folio': 'OS-26-921',
      'modalidad': 'Digital',
      'tipo_servicio': 'Calibración + Ajuste',
      'cliente': 'Cliente Tanque Industrial',
      'direccion': 'Querétaro, Qro.',
      'marca': 'Rice Lake',
      'modelo': '920i',
      'ns': '921001',
      'id_equipo': 'TQ-01',
      'tipo_instrumento': 'Báscula tipo tanque',
      'alcance_max': 14000,
      'div_minima': 5,
      'puntos_apoyo': 4,
      'ubicacion': 'Nave 1',
      'aplica_excentricidad': false,
      'motivo_no_excentricidad': 'Tanque',
      'observaciones': 'Prueba cargas de sustitución OS-26-921.',
    };

    test('OS-26-921 con errores [10, -10, 0, 20, 25] imprime ERROR MÁXIMO ENCONTRADO: 25 sin INICIAL/FINAL en Linealidad', () async {
      final osData = <String, dynamic>{...base921, 'aplica_cargas_sustitucion': true};
      final bytes = await PdfService.instance.buildPdfBytes(
        osData: osData,
        repRows: rep921,
        excRows: const [],
        exacRows: exac921,
        modoPreviewSinFirma: true,
      );
      final txt = _extractPdfText(bytes);
      expect(txt, contains('AGUA + PESAS'));
      expect(txt, contains('ERROR MÁXIMO ENCONTRADO:'));
      expect(txt, contains('25'));
      // Solo Repetibilidad lleva ERROR MÁX. INICIAL / ERROR MÁX. FINAL (1 vez cada uno)
      expect(RegExp(r'ERROR MÁX\. INICIAL:').allMatches(txt).length, 1);
      expect(RegExp(r'ERROR MÁX\. FINAL:').allMatches(txt).length, 1);
    });

    test('OS-26-921 SIN bandera explícita detecta sustitución por columnas agua/agua_pesas/regreso', () async {
      final osSinFlag = Map<String, dynamic>.from(base921);
      expect(PdfService.esLinealidadSustitucion(osSinFlag, exac921), isTrue);
      final bytes = await PdfService.instance.buildPdfBytes(
        osData: osSinFlag,
        repRows: rep921,
        excRows: const [],
        exacRows: exac921,
        modoPreviewSinFirma: true,
      );
      final txt = _extractPdfText(bytes);
      expect(txt, contains('ERROR MÁXIMO ENCONTRADO:'));
      expect(txt, contains('25'));
      expect(RegExp(r'ERROR MÁX\. INICIAL:').allMatches(txt).length, 1);
      expect(RegExp(r'ERROR MÁX\. FINAL:').allMatches(txt).length, 1);
    });

    test('Sustitución con d = 0.5 kg formatea ERROR MÁXIMO ENCONTRADO = 25.0', () async {
      final osHalf = <String, dynamic>{...base921, 'div_minima': 0.5, 'aplica_cargas_sustitucion': true};
      final bytes = await PdfService.instance.buildPdfBytes(
        osData: osHalf,
        repRows: rep921,
        excRows: const [],
        exacRows: exac921,
        modoPreviewSinFirma: true,
      );
      final txt = _extractPdfText(bytes);
      expect(txt, contains('ERROR MÁXIMO ENCONTRADO:'));
      expect(txt, contains('25.0'));
    });

    testWidgets('EnlacesSustitucionTable muestra únicamente ERROR MÁXIMO ENCONTRADO: 25 (sin INICIAL/FINAL)', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EnlacesSustitucionTable(
              rows: exac921,
              divMin: 5,
              numEnlaces: 5,
              onChanged: (_) {},
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('ERROR MÁXIMO ENCONTRADO:'), findsOneWidget);
      expect(find.text('25'), findsWidgets);
      expect(find.text('ERROR MÁX. INICIAL:'), findsNothing);
      expect(find.text('ERROR MÁX. FINAL:'), findsNothing);
    });
  });
}
