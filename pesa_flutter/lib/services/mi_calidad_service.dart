// lib/services/mi_calidad_service.dart
// Estado reactivo de Notificaciones y Medidor Personal de Calidad del Técnico (v4.3.8+171)

import 'package:flutter/foundation.dart';
import '../models/mi_calidad_models.dart';
import 'api_service.dart';
import 'local_db_service.dart';

class MiCalidadService extends ChangeNotifier {
  MiCalidadResumen _resumen = MiCalidadResumen.empty;
  List<MiCalidadObservacion> _observaciones = [];
  bool _isLoading = false;
  bool _isSyncing = false;
  String? _error;

  MiCalidadResumen get resumen => _resumen;
  List<MiCalidadObservacion> get observaciones => List.unmodifiable(_observaciones);
  bool get isLoading => _isLoading;
  bool get isSyncing => _isSyncing;
  String? get error => _error;
  int get noLeidasFallas => _resumen.noLeidasFallas;
  int get noLeidasTotal => _resumen.noLeidasTotal;
  double get porcentajeCalidad => _resumen.porcentajeCalidad;

  Future<void> cargarCacheLocal() async {
    try {
      final cachedRes = await LocalDbService.instance.obtenerMiCalidadResumen();
      final cachedObs = await LocalDbService.instance.obtenerMiCalidadObservaciones();
      if (cachedObs.isNotEmpty) {
        _observaciones = cachedObs.map(MiCalidadObservacion.fromDbMap).toList();
      }
      if (cachedRes != null) {
        _resumen = MiCalidadResumen.fromJson(cachedRes);
      } else if (_observaciones.isNotEmpty) {
        _resumen = recalcularResumenLocal(_observaciones);
      }
      notifyListeners();
    } catch (e) {
      debugPrint('[MiCalidad] cargarCacheLocal error: $e');
    }
  }

  Future<void> _despacharPendientesEnterado() async {
    final pendientes = await LocalDbService.instance.obtenerEnteradosPendientes();
    for (final aid in pendientes) {
      try {
        final resp = await ApiService.instance.marcarMiCalidadEnterado(aid);
        if (resp != null && resp['ok'] == true) {
          await LocalDbService.instance.confirmarEnteradoSincronizado(
            aid,
            leidoAt: resp['leido_tecnico_at']?.toString(),
          );
        }
      } catch (_) {
        // Sin señal aún: permanece en cola offline
      }
    }
  }

  Future<void> sincronizarResumenYObservaciones({bool incluirLista = true}) async {
    if (_isSyncing) return;
    _isSyncing = true;
    _isLoading = _observaciones.isEmpty;
    _error = null;
    notifyListeners();

    try {
      await _despacharPendientesEnterado();

      final resMap = await ApiService.instance.fetchMiCalidadResumen();
      if (resMap != null) {
        _resumen = MiCalidadResumen.fromJson(resMap);
        await LocalDbService.instance.guardarMiCalidadResumen(_resumen.toJson());
      }

      if (incluirLista || _resumen.noLeidasFallas > 0 || _observaciones.isEmpty) {
        final listResp = await ApiService.instance.fetchMiCalidadObservaciones(
          filtro: 'TODAS',
          page: 1,
          limit: 50,
        );
        if (listResp != null) {
          final rawItems = (listResp['items'] as List?) ?? const [];
          final parsed = rawItems
              .whereType<Map>()
              .map((m) => MiCalidadObservacion.fromJson(Map<String, dynamic>.from(m)))
              .toList();
          await LocalDbService.instance.guardarMiCalidadObservaciones(
            parsed.map((e) => e.toDbMap()).toList(),
          );
          final cachedObs = await LocalDbService.instance.obtenerMiCalidadObservaciones();
          _observaciones = cachedObs.map(MiCalidadObservacion.fromDbMap).toList();
          if (listResp['resumen'] is Map) {
            _resumen = MiCalidadResumen.fromJson(Map<String, dynamic>.from(listResp['resumen'] as Map));
          }
          // Respetar enterados aún pendientes en cola offline al calcular contadores visibles
          if (_observaciones.any((o) => o.pendingEnterado)) {
            _resumen = recalcularResumenLocal(_observaciones);
          }
          await LocalDbService.instance.guardarMiCalidadResumen(_resumen.toJson());
        }
      }
    } catch (e) {
      debugPrint('[MiCalidad] sincronizarResumenYObservaciones aviso offline: $e');
      _error = 'Modo offline: mostrando caché local.';
    } finally {
      _isSyncing = false;
      _isLoading = false;
      notifyListeners();
    }
  }

  Future<bool> marcarEnterado(int auditoriaId) async {
    final nowIso = DateTime.now().toIso8601String();
    _observaciones = _observaciones
        .map((o) => o.id == auditoriaId
            ? o.copyWith(leidoTecnico: true, leidoTecnicoAt: nowIso, pendingEnterado: true)
            : o)
        .toList();
    _resumen = recalcularResumenLocal(_observaciones);
    notifyListeners();

    await LocalDbService.instance.marcarObservacionEnteradoLocal(
      auditoriaId,
      pendingSync: true,
      leidoAt: nowIso,
    );
    await LocalDbService.instance.guardarMiCalidadResumen(_resumen.toJson());

    try {
      final resp = await ApiService.instance.marcarMiCalidadEnterado(auditoriaId);
      if (resp != null && resp['ok'] == true) {
        final serverTs = resp['leido_tecnico_at']?.toString() ?? nowIso;
        await LocalDbService.instance.confirmarEnteradoSincronizado(
          auditoriaId,
          leidoAt: serverTs,
        );
        _observaciones = _observaciones
            .map((o) => o.id == auditoriaId
                ? o.copyWith(leidoTecnico: true, leidoTecnicoAt: serverTs, pendingEnterado: false)
                : o)
            .toList();
        if (resp['resumen'] is Map) {
          _resumen = MiCalidadResumen.fromJson(Map<String, dynamic>.from(resp['resumen'] as Map));
        } else {
          _resumen = recalcularResumenLocal(_observaciones);
        }
        await LocalDbService.instance.guardarMiCalidadResumen(_resumen.toJson());
        notifyListeners();
        return true;
      }
    } catch (e) {
      debugPrint('[MiCalidad] marcarEnterado encolado offline: $e');
    }
    return false;
  }

  Future<void> marcarTodasLeidas() async {
    final nowIso = DateTime.now().toIso8601String();
    _observaciones = _observaciones
        .map((o) => o.leidoTecnico
            ? o
            : o.copyWith(leidoTecnico: true, leidoTecnicoAt: nowIso, pendingEnterado: true))
        .toList();
    _resumen = recalcularResumenLocal(_observaciones);
    notifyListeners();

    await LocalDbService.instance.marcarTodasObservacionesLeidasLocal(nowIso, pendingSync: true);
    await LocalDbService.instance.guardarMiCalidadResumen(_resumen.toJson());

    try {
      final resp = await ApiService.instance.marcarTodasMiCalidadLeidas();
      if (resp != null && resp['ok'] == true) {
        final serverTs = resp['leido_tecnico_at']?.toString() ?? nowIso;
        for (final o in _observaciones) {
          if (o.pendingEnterado) {
            await LocalDbService.instance.confirmarEnteradoSincronizado(o.id, leidoAt: serverTs);
          }
        }
        _observaciones = _observaciones
            .map((o) => o.copyWith(pendingEnterado: false))
            .toList();
        notifyListeners();
      }
    } catch (e) {
      debugPrint('[MiCalidad] marcarTodasLeidas offline: $e');
    }
  }
}
