import 'package:flutter_test/flutter_test.dart';
import 'package:pesa_tablet/utils/fechas_trazabilidad.dart';

void main() {
  group('Trazabilidad fechas v4.3.10+173', () {
    test('capturarFirmadoAtIsoLocal genera ISO-8601 con desplazamiento horario explícito', () {
      final sample = DateTime(2026, 12, 7, 11, 5, 42);
      final iso = capturarFirmadoAtIsoLocal(sample);
      expect(iso, matches(RegExp(r'^2026-12-07T11:05:42[+-]\d{2}:\d{2}$')));
    });

    test('formatearFechaCortaEs y formatearFechaHoraCortaEs formatean fechas sin alterar hora', () {
      expect(formatearFechaCortaEs('2026-12-06 18:15'), equals('06-dic'));
      expect(formatearFechaCortaEs('2026-12-07'), equals('07-dic'));
      expect(formatearFechaHoraCortaEs('2026-12-06 18:15'), equals('06-dic 18:15'));
      expect(formatearFechaHoraCortaEs('2026-12-07T11:05:00'), equals('07-dic 11:05'));
      expect(formatearFechaHoraCortaEs('2026-12-06'), equals('06-dic'));
    });

    test('construirPayloadConFirmadoAt fija firmado_at y nunca sobreescribe creado_formato_at', () {
      final base = <String, dynamic>{
        'folio_os': 'OS-26-950',
        'creado_formato_at': '2026-12-06 18:15',
        'fecha': '2026-12-07',
      };
      final out = construirPayloadConFirmadoAt(base, firmadoAt: '2026-12-07T11:05:00-06:00');
      expect(out['firmado_at'], equals('2026-12-07T11:05:00-06:00'));
      expect(out['creado_formato_at'], equals('2026-12-06 18:15'));
      expect(base.containsKey('firmado_at'), isFalse);
    });
  });
}
