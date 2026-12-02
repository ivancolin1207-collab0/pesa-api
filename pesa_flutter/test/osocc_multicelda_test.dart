import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:signature/signature.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/utils/osocc_helper.dart';
import 'package:pesa_tablet/utils/re_validator.dart';
import 'package:pesa_tablet/utils/signature_png_exporter.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('OSOCC Multi-Celda (1..50)', () {
    test('11 parámetros eléctricos oficiales sin Resistencia de Aislamiento / MOhm', () {
      expect(kOsoccParametrosElectricos.length, 11);
      for (final p in kOsoccParametrosElectricos) {
        expect(p['key_dart'], isNot('resistencia_aislamiento'));
        expect(p['unidad'], isNot('MOhm'));
        expect((p['label'] ?? '').toLowerCase(), isNot(contains('aislamiento')));
      }
    });

    test('exportSignatureToCleanPng y sanitizeSignaturePngBytes generan PNG blanco/negro sin barras rojas', () async {
      final ctrl = SignatureController(
        points: [
          Point(const Offset(10, 20), PointType.tap, 1.0),
          Point(const Offset(60, 40), PointType.move, 1.0),
          Point(const Offset(140, 25), PointType.move, 1.0),
          Point(const Offset(210, 55), PointType.move, 1.0),
        ],
      );
      final Uint8List? pngBytes = await exportSignatureToCleanPng(ctrl);
      expect(pngBytes, isNotNull);
      expect(esPngValido(pngBytes), isTrue);

      final img.Image? decoded = img.decodePng(pngBytes!);
      expect(decoded, isNotNull);
      bool hasWhite = false;
      bool hasBlack = false;
      int redArtifactPixels = 0;
      for (int y = 0; y < decoded!.height; y++) {
        for (int x = 0; x < decoded.width; x++) {
          final p = decoded.getPixel(x, y);
          final r = p.r.toInt();
          final g = p.g.toInt();
          final b = p.b.toInt();
          if (r > 240 && g > 240 && b > 240) hasWhite = true;
          if (r < 30 && g < 30 && b < 30) hasBlack = true;
          if (r > 170 && g < 60 && b < 70) redArtifactPixels++;
        }
      }
      expect(hasWhite, isTrue);
      expect(hasBlack, isTrue);
      expect(redArtifactPixels, 0);

      final sanitized = sanitizeSignaturePngBytes(pngBytes);
      expect(sanitized, isNotNull);
      expect(esPngValido(sanitized), isTrue);
    });
    test('Retrocompatibilidad N=1 y normalización N=6 / N=10 + clamp 1..50', () {
      expect(clampCantidadCeldasOsocc(null), 1);
      expect(clampCantidadCeldasOsocc(0), 1);
      expect(clampCantidadCeldasOsocc(6), 6);
      expect(clampCantidadCeldasOsocc(99), 50);

      // Legado unitario sin lista celdas
      final legacy = normalizarCeldasOsocc({
        'marca': 'Mettler Toledo',
        'modelo': '0782',
        'ns': 'MT-100',
        'capacidad_nominal': '30000',
        'pruebas_electricas': {'exc_pos_exc_neg': '384.2', 'resistencia_aislamiento': '>5000'},
      });
      expect(legacy.length, 1);
      expect(legacy.first['marca'], 'Mettler Toledo');
      expect(legacy.first['numero_serie'], 'MT-100');
      expect((legacy.first['lecturas'] as Map)['exc_pos_exc_neg'], '384.2');

      // 6 celdas pre-inicializadas desde Admin
      final six = normalizarCeldasOsocc(
        {'cantidad_celdas': 6},
        baseMarca: 'Rice Lake',
        baseModelo: 'RL75058',
        baseCapacidad: '30000',
      );
      expect(six.length, 6);
      six[0]['numero_serie'] = 'SN-001';
      (six[0]['lecturas'] as Map)['exc_pos_exc_neg'] = '700.5';
      six[1]['numero_serie'] = 'SN-002';

      aplicarDatosBaseACeldas(six, marca: 'Flintec', modelo: 'RC3', capacidad: '40000', unidad: 'kg');
      expect(six[0]['marca'], 'Flintec');
      expect(six[5]['modelo'], 'RC3');
      expect(six[0]['numero_serie'], 'SN-001');
      expect((six[0]['lecturas'] as Map)['exc_pos_exc_neg'], '700.5');
      expect(six[1]['numero_serie'], 'SN-002');
    });

    test('Validador Poka-Yoke N=1 y N=6', () {
      final resN1 = validarCamposObligatoriosOsoccMap({
        'cliente_destino': 'Stock',
        'marca': 'Rice Lake',
        'modelo': 'RL75058',
        'serie': 'S1',
        'capacidad_nominal': '30000',
      });
      expect(resN1.isValid, isTrue);

      final celdas6 = normalizarCeldasOsocc(
        {'cantidad_celdas': 6},
        baseMarca: 'Rice Lake',
        baseModelo: 'RL75058',
        baseCapacidad: '30000',
      );
      for (int i = 0; i < 6; i++) {
        celdas6[i]['numero_serie'] = i == 2 ? '' : 'SN-${i + 1}';
      }
      final resN6 = validarCamposObligatoriosOsoccMap({
        'cliente_destino': 'AAK México',
        'cantidad_celdas': 6,
        'celdas': celdas6,
      });
      expect(resN6.isValid, isFalse);
      expect(resN6.faltantes, contains('Celda C-3: Número de Serie'));

      celdas6[2]['numero_serie'] = 'SN-3';
      final resN6Ok = validarCamposObligatoriosOsoccMap({
        'cliente_destino': 'AAK México',
        'cantidad_celdas': 6,
        'celdas': celdas6,
      });
      expect(resN6Ok.isValid, isTrue);
    });

    test('Generación PDF bytes OSOCC para N=1, N=6 y N=10', () async {
      List<Map<String, dynamic>> makeCeldas(int n) {
        return List.generate(n, (i) {
          final idx = i + 1;
          final lect = <String, String>{};
          for (final p in kOsoccParametrosElectricos) {
            lect[p['key_dart']!] = '${350 + idx}.$idx';
          }
          return crearCeldaOsocc(
            idx,
            marca: 'Rice Lake',
            modelo: 'RL75058',
            capacidad: '30000',
            unidadCapacidad: 'kg',
            numeroSerie: 'SN-$idx',
            estado: idx == 3 ? 'Falla' : 'OK',
            observacion: idx == 3 ? 'Aislamiento bajo' : 'En rango',
            lecturas: lect,
          );
        });
      }

      for (final n in [1, 6, 10]) {
        final Uint8List bytes = await PdfService.instance.buildPdfObservacionesCeldaBytes(
          osData: {
            'folio_os': n == 10 ? 'ENT-OSOCC-26-010' : 'OSOCC-26-00$n',
            'es_entrenamiento': n == 10,
            'cliente_destino': 'AAK México',
            'destino_celda': 'CLIENTE',
            'tecnico': 'Néstor Arias',
            'cantidad_celdas': n,
            'celdas': makeCeldas(n),
            'observaciones': 'Prueba multi-celda N=$n',
          },
          modoPreviewSinFirma: n == 6,
        );
        expect(bytes.length, greaterThan(1500), reason: 'PDF OSOCC N=$n inválido');
        expect(String.fromCharCodes(bytes.take(5)), '%PDF-');
      }
    });
  });
}
