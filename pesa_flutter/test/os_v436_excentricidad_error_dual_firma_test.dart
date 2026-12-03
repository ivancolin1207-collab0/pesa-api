import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:signature/signature.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/utils/signature_png_exporter.dart';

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

  group('OS v4.3.6+169: Excentricidad, Error Máx Inicial/Final y Firma RGB limpia', () {
    test('exportSignatureToCleanPng y sanitizeSignaturePngBytes producen PNG RGB 3 canales opaco sobre blanco', () async {
      // Simular trazo táctil + firma RGBA transparente externa
      final ctrl = SignatureController(
        points: [
          Point(const Offset(10, 20), PointType.tap, 1.0),
          Point(const Offset(80, 45), PointType.move, 1.0),
          Point(const Offset(170, 30), PointType.move, 1.0),
        ],
      );
      final png = await exportSignatureToCleanPng(ctrl);
      expect(png, isNotNull);
      expect(esPngValido(png), isTrue);
      final dec = img.decodePng(png!);
      expect(dec, isNotNull);
      expect(dec!.numChannels, 3);

      // Crear PNG RGBA transparente artificial y verificar aplanado a blanco RGB
      final rgba = img.Image(width: 60, height: 30, numChannels: 4);
      img.fill(rgba, color: img.ColorRgba8(0, 0, 0, 0));
      img.drawLine(rgba, x1: 5, y1: 15, x2: 55, y2: 15, color: img.ColorRgba8(0, 0, 0, 255), thickness: 3);
      final rawRgbaPng = Uint8List.fromList(img.encodePng(rgba));
      final clean = sanitizeSignaturePngBytes(rawRgbaPng);
      expect(clean, isNotNull);
      expect(esPngValido(clean), isTrue);
      final cleanImg = img.decodePng(clean!);
      expect(cleanImg, isNotNull);
      expect(cleanImg!.numChannels, 3);
      final corner = cleanImg.getPixel(0, 0);
      expect(corner.r.toInt(), 255);
      expect(corner.g.toInt(), 255);
      expect(corner.b.toInt(), 255);
      final ink = cleanImg.getPixel(25, 15);
      expect(ink.r.toInt(), lessThan(40));
    });

    test('PDF OS 1 página con carga_excentricidad 600.0, Error Máx Inicial/Final en 3 pruebas y firma RGBA saneada', () async {
      final rgbaCli = img.Image(width: 120, height: 60, numChannels: 4);
      img.fill(rgbaCli, color: img.ColorRgba8(0, 0, 0, 0));
      img.drawLine(rgbaCli, x1: 12, y1: 30, x2: 108, y2: 24, color: img.ColorRgba8(0, 0, 0, 255), thickness: 3);
      final cliB64 = base64Encode(Uint8List.fromList(img.encodePng(rgbaCli)));

      final osData = <String, dynamic>{
        'folio_os': 'OS-26-895',
        'folio': 'OS-26-895',
        'modalidad': 'Digital',
        'tipo_servicio': 'Ajuste',
        'cliente': 'Aditivos Mexicanos S.A. de C.V.',
        'direccion': 'Norte 3 13, San Juan del Río',
        'marca': 'Rice Lake',
        'modelo': 'IQ Plus 355 2A',
        'ns': '168063',
        'id_equipo': 'BP2',
        'ubicacion': 'Almacén de tambores',
        'tipo_instrumento': 'Báscula de plataforma',
        'capacidad_maxima': 2500,
        'alcance_max': 2500,
        'div_minima': 0.5,
        'division_minima': 0.5,
        'unidad_medida': 'kg',
        'valor_repetibilidad': 800.0,
        'valor_excentricidad': 600.0,
        'carga_excentricidad': 600.0,
        'aplica_excentricidad': true,
        'geometria_plataforma': 'Plataforma Cuadrada / Rectangular',
        'tecnico_nombre': 'Alan Terrazas',
        'firma_cliente_nombre': 'Oscar Rodríguez',
        'observaciones': 'Prueba de ajuste metrológico OS-26-895.',
      };
      final repRows = [
        {'valor_kg': 800.0, 'lectura_inicial': 800.5, 'lectura_final': 800.0},
        {'valor_kg': 800.0, 'lectura_inicial': 800.0, 'lectura_final': 800.0},
        {'valor_kg': 800.0, 'lectura_inicial': 800.0, 'lectura_final': 800.0},
      ];
      final excRows = [
        {'posicion_label': 'Centro', 'carga': 600.0, 'lectura_inicial': 600.0, 'lectura_final': 600.0},
        {'posicion_label': 'Esquina 1', 'carga': 600.0, 'lectura_inicial': 600.0, 'lectura_final': 600.0},
        {'posicion_label': 'Esquina 2', 'carga': 600.0, 'lectura_inicial': 600.5, 'lectura_final': 600.5},
        {'posicion_label': 'Esquina 3', 'carga': 600.0, 'lectura_inicial': 600.0, 'lectura_final': 600.0},
        {'posicion_label': 'Esquina 4', 'carga': 600.0, 'lectura_inicial': 600.5, 'lectura_final': 600.5},
      ];
      final exacRows = [
        {'valor_nominal': 500.0, 'lectura_inicial': 500.0, 'lectura_final': 500.0},
        {'valor_nominal': 1000.0, 'lectura_inicial': 1000.0, 'lectura_final': 1000.0},
        {'valor_nominal': 1500.0, 'lectura_inicial': 1500.0, 'lectura_final': 1500.0},
        {'valor_nominal': 2000.0, 'lectura_inicial': 2000.0, 'lectura_final': 2000.0},
        {'valor_nominal': 2500.0, 'lectura_inicial': 2500.0, 'lectura_final': 2500.0},
      ];

      final pdfBytes = await PdfService.instance.buildPdfBytes(
        osData: osData,
        repRows: repRows,
        excRows: excRows,
        exacRows: exacRows,
        firmaTecBase64: cliB64,
        firmaCliBase64: cliB64,
      );
      expect(pdfBytes.length, greaterThan(4000));
      final header = String.fromCharCodes(pdfBytes.take(5));
      expect(header, '%PDF-');
      final rawLatin = latin1.decode(pdfBytes, allowInvalid: true);
      // Validar 1 sola página
      final pageMatches = RegExp(r'/Type\s*/Page(?!s)\b').allMatches(rawLatin).length;
      expect(pageMatches, 1);

      final txt = _extractPdfText(pdfBytes);
      expect(txt.contains('EXCENTRICIDAD (Carga: 600.0 kg)'), isTrue);
      expect(RegExp(r'INICIAL:').allMatches(txt).length, greaterThanOrEqualTo(3));
      expect(RegExp(r'FINAL:').allMatches(txt).length, greaterThanOrEqualTo(3));
      expect(txt.contains('ERROR M'), isTrue);
      expect(txt.contains('0.5'), isTrue);
      expect(txt.contains('0.0'), isTrue);
      expect(txt.contains('Oscar Rodr'), isTrue);
    });
  });
}
