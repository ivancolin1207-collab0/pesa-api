// lib/services/solicitudes_firma_service.dart
// Estado global de solicitudes de firma pendientes enviadas desde Windows hacia Tablet Android.
import 'package:flutter/foundation.dart';

import 'api_service.dart';

typedef SolicitudesFetcher = Future<List<Map<String, dynamic>>> Function();

class SolicitudesFirmaService extends ChangeNotifier {
  final SolicitudesFetcher _fetcher;

  SolicitudesFirmaService({SolicitudesFetcher? fetcher})
      : _fetcher = fetcher ?? (() => ApiService.instance.getSolicitudesFirmaTablet());

  List<Map<String, dynamic>> _solicitudes = <Map<String, dynamic>>[];
  bool _loading = false;
  DateTime? _lastFetch;
  bool _offlineError = false;

  List<Map<String, dynamic>> get solicitudes => List<Map<String, dynamic>>.unmodifiable(_solicitudes);
  bool get loading => _loading;
  bool get tienePendientes => _solicitudes.isNotEmpty;
  int get count => _solicitudes.length;
  bool get offlineError => _offlineError;

  static int? _parseInt(dynamic raw) {
    if (raw == null) return null;
    if (raw is int) return raw;
    return int.tryParse(raw.toString());
  }

  /// Retorna la solicitud pendiente dirigida específicamente al usuario en sesión, si existe.
  Map<String, dynamic>? solicitudPropia(int? currentUserId) {
    if (currentUserId == null || currentUserId <= 0) return null;
    for (final s in _solicitudes) {
      if (_parseInt(s['id']) == currentUserId) return s;
    }
    return null;
  }

  /// Prioriza solicitud propia; si Admin está autenticado y hay solicitudes de revisores, muestra la principal.
  Map<String, dynamic>? solicitudPrincipal({int? currentUserId, bool isAdmin = false}) {
    final own = solicitudPropia(currentUserId);
    if (own != null) return own;
    if (isAdmin && _solicitudes.isNotEmpty) {
      return _solicitudes.first;
    }
    return null;
  }

  Future<void> refrescar({bool force = false}) async {
    if (_loading) return;
    if (!force && _lastFetch != null && DateTime.now().difference(_lastFetch!).inSeconds < 8) {
      return;
    }
    _loading = true;
    try {
      final rows = await _fetcher();
      final filtered = rows
          .where((e) => e['firma_solicitada_tablet'] == true || !e.containsKey('firma_solicitada_tablet'))
          .toList();
      filtered.sort((a, b) {
        final ta = (a['firma_solicitada_at'] ?? '').toString();
        final tb = (b['firma_solicitada_at'] ?? '').toString();
        return tb.compareTo(ta);
      });
      _solicitudes = filtered;
      _offlineError = false;
      _lastFetch = DateTime.now();
    } catch (e) {
      debugPrint('[SolicitudesFirmaService] Error refrescando: $e');
      _offlineError = true;
    } finally {
      _loading = false;
      notifyListeners();
    }
  }

  /// Remueve optimísticamente al usuario tras firmar en Tablet para ocultar el banner de inmediato.
  void marcarCompletadaLocal(int usuarioId) {
    final before = _solicitudes.length;
    _solicitudes = _solicitudes.where((s) => _parseInt(s['id']) != usuarioId).toList();
    if (_solicitudes.length != before) {
      notifyListeners();
    }
  }
}
