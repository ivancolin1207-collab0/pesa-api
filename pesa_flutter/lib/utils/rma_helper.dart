// lib/utils/rma_helper.dart — Helper canónico RMA (partidas + observaciones + NEVER-WIPE)

import 'dart:convert';

class RmaHelper {
  static Map<String, dynamic>? _parseJsonMap(dynamic raw) {
    if (raw == null) return null;
    if (raw is Map) {
      return Map<String, dynamic>.from(raw);
    }
    if (raw is String) {
      final s = raw.trim();
      if (s.isEmpty || s == 'null' || s == '{}') return null;
      try {
        final dec = jsonDecode(s);
        if (dec is Map) return Map<String, dynamic>.from(dec);
      } catch (_) {}
    }
    return null;
  }

  static List<dynamic>? _parseJsonList(dynamic raw) {
    if (raw == null) return null;
    if (raw is List) return raw;
    if (raw is String) {
      final s = raw.trim();
      if (s.isEmpty || s == 'null' || s == '[]') return null;
      try {
        final dec = jsonDecode(s);
        if (dec is List) return dec;
        if (dec is Map) {
          final cand = dec['partidas'] ?? dec['refacciones'] ?? dec['items'];
          if (cand is List) return cand;
        }
      } catch (_) {}
    }
    return null;
  }

  static List<Map<String, dynamic>> normalizarPartidasRma(dynamic raw) {
    final list = _parseJsonList(raw);
    if (list == null || list.isEmpty) return <Map<String, dynamic>>[];

    final out = <Map<String, dynamic>>[];
    for (final entry in list) {
      if (entry is! Map) continue;
      final item = Map<String, dynamic>.from(entry);
      final desc = (item['descripcion'] ?? item['desc'] ?? item['material'] ?? '')
          .toString()
          .trim();
      final np = (item['no_parte'] ??
              item['numero_parte'] ??
              item['n_parte'] ??
              item['parte'] ??
              '')
          .toString()
          .trim();
      var serie = (item['serie'] ??
              item['numero_serie'] ??
              item['num_serie'] ??
              item['no_serie'] ??
              '')
          .toString()
          .trim();
      final serieLow = serie.toLowerCase();
      if (serieLow == 'n° serie (opcional)' || serieLow == 'no_serie') {
        serie = '';
      }

      if (desc.toLowerCase() == 'descripción del material' &&
          (np.isEmpty || np.toLowerCase() == 'rl-000') &&
          serie.isEmpty) {
        continue;
      }
      if (desc.isEmpty && np.isEmpty && serie.isEmpty) {
        continue;
      }

      final cantRaw = (item['cantidad'] ?? item['cant'] ?? '1').toString().trim();
      final cantInt = int.tryParse(cantRaw);
      final dynamic cantVal = cantInt ?? (cantRaw.isNotEmpty ? cantRaw : '1');
      final descClean = desc.toLowerCase() == 'descripción del material' ? '' : desc;

      out.add(<String, dynamic>{
        'cantidad': cantVal,
        'no_parte': np,
        'numero_parte': np,
        'descripcion': descClean,
        'serie': serie,
        'numero_serie': serie,
        'num_serie': serie,
      });
    }
    return out;
  }

  static String resolverObservacionesRma(
    Map<String, dynamic> data, {
    String? overrideObs,
    Map<String, dynamic>? existente,
  }) {
    final dt = _parseJsonMap(data['datos_tecnicos_json']);
    final dc = _parseJsonMap(data['datos_captura']);
    final dtEx = existente != null ? _parseJsonMap(existente['datos_tecnicos_json']) : null;

    final candidates = <dynamic>[
      overrideObs,
      data['observaciones'],
      data['observaciones_tecnico'],
      data['obs'],
      data['notas'],
      dt?['observaciones'],
      dt?['observaciones_tecnico'],
      dt?['obs'],
      dt?['notas'],
      dc?['observaciones'],
      dc?['observaciones_tecnico'],
      existente?['observaciones'],
      existente?['observaciones_tecnico'],
      dtEx?['observaciones'],
    ];

    for (final cand in candidates) {
      if (cand == null) continue;
      final txt = cand.toString().trim();
      if (txt.isEmpty) continue;
      final low = txt.toLowerCase();
      if (low == 'null' || low == 'none' || low == 'sin observaciones adicionales.') {
        continue;
      }
      return txt;
    }
    return '';
  }

  static List<Map<String, dynamic>> extraerPartidasRma(
    Map<String, dynamic> data, {
    Map<String, dynamic>? existente,
    Map<String, dynamic>? draft,
  }) {
    final dt = _parseJsonMap(data['datos_tecnicos_json']);
    final dc = _parseJsonMap(data['datos_captura']);
    final dtEx = existente != null ? _parseJsonMap(existente['datos_tecnicos_json']) : null;

    final sources = <dynamic>[
      data['partidas'],
      data['refacciones'],
      data['items'],
      dt?['partidas'],
      dt?['refacciones'],
      dt?['items'],
      dc?['partidas'],
      dc?['refacciones'],
      dc?['items'],
      existente?['partidas'],
      existente?['refacciones'],
      existente?['items'],
      dtEx?['partidas'],
      dtEx?['refacciones'],
      dtEx?['items'],
      draft?['partidas'],
      draft?['refacciones'],
      draft?['items'],
    ];

    for (final src in sources) {
      final norm = normalizarPartidasRma(src);
      if (norm.isNotEmpty) return norm;
    }
    return <Map<String, dynamic>>[];
  }

  static bool tieneDatosRmaPrellenados(Map<String, dynamic> data) {
    return extraerPartidasRma(data).isNotEmpty ||
        resolverObservacionesRma(data).isNotEmpty;
  }

  static String mergeDatosTecnicosJsonRma(
    dynamic rawExistingDt, {
    required List<Map<String, dynamic>> partidas,
    required String observaciones,
    String? folio,
    String? nombreReceptor,
    String? puestoReceptor,
  }) {
    final dt = _parseJsonMap(rawExistingDt) ?? <String, dynamic>{};
    if (folio != null && folio.trim().isNotEmpty) {
      dt['folio_os'] = dt['folio_os'] ?? folio.trim();
      dt['folio_rma'] = dt['folio_rma'] ?? folio.trim();
    }
    if (partidas.isNotEmpty) {
      dt['partidas'] = partidas;
      dt['refacciones'] = partidas;
      dt['items'] = partidas;
    }
    if (observaciones.trim().isNotEmpty) {
      dt['observaciones'] = observaciones.trim();
      dt['observaciones_tecnico'] = observaciones.trim();
    }
    if (nombreReceptor != null && nombreReceptor.trim().isNotEmpty) {
      dt['nombre_receptor'] = nombreReceptor.trim();
      dt['firma_cliente_nombre'] = nombreReceptor.trim();
    }
    if (puestoReceptor != null && puestoReceptor.trim().isNotEmpty) {
      dt['puesto_receptor'] = puestoReceptor.trim();
      dt['puesto_ing'] = puestoReceptor.trim();
    }
    return jsonEncode(dt);
  }
}
