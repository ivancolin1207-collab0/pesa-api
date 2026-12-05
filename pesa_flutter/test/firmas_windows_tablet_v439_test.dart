import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:pesa_tablet/services/solicitudes_firma_service.dart';
import 'package:pesa_tablet/utils/signature_png_exporter.dart';

void main() {
  group('v4.3.9+172 Windows ↔ Tablet signature workflow', () {
    test('SolicitudesFirmaService filters, prioritizes own request & clears locally', () async {
      final svc = SolicitudesFirmaService(
        fetcher: () async => [
          {
            'id': 12,
            'usuario': 'logistica',
            'nombre_completo': 'Carlos Logistica',
            'rol': 'LOGISTICA',
            'firma_solicitada_tablet': true,
            'firma_solicitada_at': '2026-12-04T10:00:00Z',
          },
          {
            'id': 1,
            'usuario': 'admin',
            'nombre_completo': 'Iván Colín',
            'rol': 'ADMIN',
            'firma_solicitada_tablet': true,
            'firma_solicitada_at': '2026-12-04T11:00:00Z',
          },
        ],
      );

      await svc.refrescar(force: true);
      expect(svc.tienePendientes, isTrue);
      expect(svc.count, equals(2));

      final own = svc.solicitudPrincipal(currentUserId: 12, isAdmin: false);
      expect(own?['usuario'], equals('logistica'));

      final adminTop = svc.solicitudPrincipal(currentUserId: 1, isAdmin: true);
      expect(adminTop?['usuario'], equals('admin'));

      svc.marcarCompletadaLocal(1);
      expect(svc.count, equals(1));
      final nextForAdmin = svc.solicitudPrincipal(currentUserId: 99, isAdmin: true);
      expect(nextForAdmin?['id'], equals(12));

      svc.marcarCompletadaLocal(12);
      expect(svc.tienePendientes, isFalse);
    });

    test('SolicitudesFirmaService sets offline flag instead of crashing on network failure', () async {
      final svc = SolicitudesFirmaService(
        fetcher: () async => throw Exception('SocketException: Failed host lookup'),
      );
      await svc.refrescar(force: true);
      expect(svc.offlineError, isTrue);
      expect(svc.tienePendientes, isFalse);
    });

    test('sanitizeSignaturePngBytes composites transparent PNG onto opaque #FFFFFF background', () {
      final transparent = img.Image(width: 20, height: 10, numChannels: 4);
      transparent.clear(img.ColorRgba8(0, 0, 0, 0));
      // Paint dark stroke pixel at (5,5)
      transparent.setPixelRgba(5, 5, 0, 0, 0, 255);
      final rawBytes = Uint8List.fromList(img.encodePng(transparent));

      final sanitized = sanitizeSignaturePngBytes(rawBytes);
      expect(sanitized, isNotNull);
      final decoded = img.decodePng(sanitized!);
      expect(decoded, isNotNull);
      final bg = decoded!.getPixel(0, 0);
      expect(bg.r.toInt(), equals(255));
      expect(bg.g.toInt(), equals(255));
      expect(bg.b.toInt(), equals(255));
      final stroke = decoded.getPixel(5, 5);
      expect(stroke.r.toInt(), lessThan(50));
      // Valid base64 PNG header check
      expect(base64Encode(sanitized).startsWith('iVBOR'), isTrue);
    });
  });
}
