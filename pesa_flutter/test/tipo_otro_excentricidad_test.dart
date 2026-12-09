import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pesa_tablet/services/metrology_helper.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/widgets/excentricidad_table.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Otro (Especificar) en Tipo de Instrumento y No-Excentricidad', () {
    test('Helpers metrológicos normalizan Otro sin caer en Tanque/Tolva/Otro literal', () {
      expect(kTiposNoAptosExcentricidad, contains('Otro'));
      expect(esMotivoExcentricidadOtro('otro'), isTrue);
      expect(esMotivoExcentricidadOtro('Otro (Especificar)'), isTrue);
      expect(esMotivoExcentricidadOtro('', excentricidadIcono: 'OTRO'), isTrue);
      expect(esMotivoExcentricidadOtro('Tolva'), isFalse);

      expect(
        inferirMotivoNoExcentricidad('otro', 'Termobalanza', 'OTRO'),
        equals('Otro'),
      );
      expect(
        inferirMotivoNoExcentricidad('', 'Termobalanza', 'OTRO'),
        equals('Otro'),
      );
      expect(
        resolverTipoInstrumentoLimpio('Otro', otroTexto: '  Termobalanza  '),
        equals('Termobalanza'),
      );
      expect(
        resolverTipoInstrumentoLimpio('Otro (Especificar)', otroTexto: 'Dinamómetro'),
        equals('Dinamómetro'),
      );
      expect(
        resolverTipoInstrumentoLimpio('Báscula de plataforma', otroTexto: 'Ignorado'),
        equals('Báscula de plataforma'),
      );
    });

    testWidgets('ExcentricidadTable muestra tarjeta Otro, campo de texto y leyenda exacta', (tester) async {
      String? lastMotivo;
      String? lastOtroTexto;

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: ExcentricidadTable(
                numCeldas: 4,
                rows: const [],
                onChanged: (_) {},
                aplicaExcentricidad: false,
                motivoNoExcentricidad: 'Otro',
                excentricidadOtroTexto: '',
                onMotivoNoChanged: (v) => lastMotivo = v,
                onExcentricidadOtroChanged: (v) => lastOtroTexto = v,
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Otro'), findsOneWidget);
      expect(find.byKey(const Key('exc_table_otro_input')), findsOneWidget);
      expect(find.textContaining(kLeyendaExcentricidadOtro), findsOneWidget);

      await tester.enterText(find.byKey(const Key('exc_table_otro_input')), 'Termobalanza analítica');
      await tester.pump();
      expect(lastOtroTexto, equals('Termobalanza analítica'));

      await tester.tap(find.text('Tanque'));
      await tester.pump();
      expect(lastMotivo, equals('Tanque'));
    });

    test('PdfService genera PDF válido para Tipo Otro (Termobalanza) + No-Excentricidad Otro sin ícono', () async {
      final osOtro = <String, dynamic>{
        'folio_os': 'OS-26-995',
        'tipo_documento': 'OS',
        'fecha': '2026-12-09',
        'cliente': 'Cliente Pruebas Metrológicas S.A.',
        'direccion': 'Av. Industrial 100',
        'marca': 'Ohaus',
        'modelo': 'MB120',
        'ns': 'TB-001',
        'id_equipo': 'TB-1',
        'tipo_instrumento': 'Termobalanza',
        'funcionamiento': 'Electrónico',
        'alcance_max': '120',
        'div_minima': '0.001',
        'unidad_medida': 'g',
        'puntos_apoyo': 1,
        'ubicacion': 'Laboratorio',
        'tipo_servicio': 'Ajuste',
        'aplica_excentricidad': false,
        'motivo_no_excentricidad': 'otro',
        'excentricidad_icono': 'OTRO',
        'excentricidad_otro_especificacion': 'Termobalanza de halógeno',
        'dictamen': 'APTO',
        'tecnico': 'Alan Terrazas',
        'firma_cliente_nombre': 'Ing. Calidad',
      };

      final repRows = <Map<String, dynamic>>[
        {'valor_kg': 50, 'lectura_inicial': 50.0, 'lectura_final': 50.0, 'error': 0.0},
      ];
      final exacRows = <Map<String, dynamic>>[
        {'punto': 1, 'carga_patron': 50, 'lectura_subida': 50.0, 'lectura_bajada': 50.0},
      ];

      final bytesOtro = await PdfService.instance.buildPdfBytes(
        osData: osOtro,
        repRows: repRows,
        excRows: const [],
        exacRows: exacRows,
        modoPreviewSinFirma: true,
      );

      expect(bytesOtro.length, greaterThan(5000));
      expect(latin1.decode(bytesOtro.take(8).toList()), startsWith('%PDF-'));

      // Guardar temporal para inspección vectorial con PyMuPDF en el entorno local si aplica
      final tmpDir = Directory.systemTemp;
      final outOtro = File('${tmpDir.path}${Platform.pathSeparator}flutter_os_otro_verify.pdf');
      outOtro.writeAsBytesSync(bytesOtro);

      final osTanque = Map<String, dynamic>.from(osOtro)
        ..['folio_os'] = 'OS-26-996'
        ..['tipo_instrumento'] = 'Báscula tipo tanque'
        ..['motivo_no_excentricidad'] = 'Tanque'
        ..remove('excentricidad_icono')
        ..remove('excentricidad_otro_especificacion');
      final bytesTanque = await PdfService.instance.buildPdfBytes(
        osData: osTanque,
        repRows: repRows,
        excRows: const [],
        exacRows: exacRows,
        modoPreviewSinFirma: true,
      );
      expect(bytesTanque.length, greaterThan(5000));
      File('${tmpDir.path}${Platform.pathSeparator}flutter_os_tanque_verify.pdf').writeAsBytesSync(bytesTanque);
    });
  });
}
