import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter_test/flutter_test.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/utils/metrologia_max_prima.dart';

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

  group("Metrología Max' v4.3.7+170 (Max = 1000 kg, d = 0.5 kg)", () {
    test('Cargas objetivo sugeridas NOM-010 (50% y 1/3 redondeado hacia arriba)', () {
      expect(sugerirCargaRepetibilidad(1000, d: 0.5), 500.0);
      expect(sugerirCargaExcentricidad(1000, d: 0.5), 340.0);
      expect(formatearCargaObjetivoHint(1000, unidad: 'kg'), '1 000 kg');
      expect(formatearCargaLeyenda(12.5, unidad: 'kg'), '12.5 kg');
    });

    test('Escenarios completos de leyenda Max\' con apóstrofo ASCII', () {
      // 1. Todas cumplen -> vacío
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 500,
          cargaExcentricidad: 340,
          cargaMaxLinealidad: 1000,
          aplicaExcentricidad: true,
        ),
        '',
      );

      // 2. Solo Repetibilidad
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 400,
          cargaExcentricidad: 340,
          cargaMaxLinealidad: 1000,
          aplicaExcentricidad: true,
        ),
        "Se realiza prueba de Repetibilidad con Max' = 400 kg en común acuerdo con el cliente.",
      );

      // 3. Repetibilidad + Excentricidad con distinto Max'
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 400,
          cargaExcentricidad: 300,
          cargaMaxLinealidad: 1000,
          aplicaExcentricidad: true,
        ),
        "Se realiza prueba de Repetibilidad con Max' = 400 kg y Excentricidad con Max' = 300 kg en común acuerdo con el cliente.",
      );

      // 4. Tres pruebas con distinto Max'
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 400,
          cargaExcentricidad: 300,
          cargaMaxLinealidad: 800,
          aplicaExcentricidad: true,
        ),
        "Se realiza prueba de Repetibilidad con Max' = 400 kg, Excentricidad con Max' = 300 kg y Linealidad con Max' = 800 kg en común acuerdo con el cliente.",
      );

      // 5. Mismo Max' (300 kg) en Repetibilidad y Excentricidad
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 300,
          cargaExcentricidad: 300,
          cargaMaxLinealidad: 1000,
          aplicaExcentricidad: true,
        ),
        "Se realiza prueba de Repetibilidad y Excentricidad con Max' = 300 kg en común acuerdo con el cliente.",
      );

      // 6. Tolva con aplica_excentricidad=false -> no menciona Excentricidad
      expect(
        generarLeyendaMaxPrima(
          capacidadMaxima: 1000,
          unidad: 'kg',
          d: 0.5,
          cargaRepetibilidad: 500,
          cargaExcentricidad: 100,
          cargaMaxLinealidad: 1000,
          aplicaExcentricidad: false,
        ),
        '',
      );
    });

    test('Fusión no destructiva, respeto a edición manual y generación PDF OS de 1 página', () async {
      const notaManual = 'Ajuste realizado en turno matutino.';
      const ley1 = "Se realiza prueba de Repetibilidad con Max' = 400 kg en común acuerdo con el cliente.";
      const ley2 = "Se realiza prueba de Repetibilidad con Max' = 400 kg y Excentricidad con Max' = 300 kg en común acuerdo con el cliente.";

      final merged1 = actualizarObservacionesConMaxPrima(
        textoActual: notaManual,
        leyendaAnterior: '',
        leyendaNueva: ley1,
      );
      expect(merged1.contains(notaManual), isTrue);
      expect(merged1.contains(ley1), isTrue);

      final merged2 = actualizarObservacionesConMaxPrima(
        textoActual: merged1,
        leyendaAnterior: ley1,
        leyendaNueva: ley2,
      );
      expect('Se realiza prueba de'.allMatches(merged2).length, 1);
      expect(merged2.contains(notaManual), isTrue);
      expect(merged2.contains(ley2), isTrue);

      // Edición manual bloquea sobrescritura
      final keepManual = actualizarObservacionesConMaxPrima(
        textoActual: 'Observación modificada manualmente por técnico.',
        leyendaAnterior: ley2,
        leyendaNueva: '',
        editadoManualmente: true,
      );
      expect(keepManual, 'Observación modificada manualmente por técnico.');

      final osData = <String, dynamic>{
        'folio_os': 'OS-26-995',
        'folio': 'OS-26-995',
        'modalidad': 'Digital',
        'tipo_servicio': 'Ajuste',
        'cliente': 'Cliente Industrial S.A.',
        'direccion': 'Querétaro',
        'marca': 'Rice Lake',
        'modelo': 'IQ355',
        'ns': '12345',
        'id_equipo': 'B-01',
        'ubicacion': 'Nave 1',
        'tipo_instrumento': 'Báscula de plataforma',
        'capacidad_maxima': 1000,
        'alcance_max': 1000,
        'div_minima': 0.5,
        'division_minima': 0.5,
        'unidad_medida': 'kg',
        'aplica_excentricidad': true,
        'carga_excentricidad': 300.0,
        'tecnico_nombre': 'Alan Terrazas',
        'firma_cliente_nombre': 'Carlos Pérez',
        'observaciones': merged2,
      };
      final pdfBytes = await PdfService.instance.buildPdfBytes(
        osData: osData,
        repRows: const [
          {'valor_kg': 400.0, 'lectura_inicial': 400.0, 'lectura_final': 400.0},
        ],
        excRows: const [
          {'posicion_label': 'Centro', 'carga': 300.0, 'lectura_inicial': 300.0, 'lectura_final': 300.0},
        ],
        exacRows: const [
          {'valor_nominal': 500.0, 'lectura_inicial': 500.0, 'lectura_final': 500.0},
          {'valor_nominal': 1000.0, 'lectura_inicial': 1000.0, 'lectura_final': 1000.0},
        ],
      );
      final rawLatin = latin1.decode(pdfBytes, allowInvalid: true);
      final pageMatches = RegExp(r'/Type\s*/Page(?!s)\b').allMatches(rawLatin).length;
      expect(pageMatches, 1);
      final pdfTxt = _extractPdfText(pdfBytes);
      expect(pdfTxt.contains("Max' = 400 kg"), isTrue);
      expect(pdfTxt.contains('■'), isFalse);
    });
  });
}
