import 'dart:convert';

const int kMinCeldasOsocc = 1;
const int kMaxCeldasOsocc = 50;

/// Los 12 parámetros eléctricos canónicos para OSOCC (idénticos a Python osocc_utils.py).
const List<Map<String, String>> kOsoccParametrosElectricos = [
  {'num': '1', 'key_py': 'exc_pos_exc_neg', 'key_dart': 'exc_pos_exc_neg', 'label': 'Excitación Exc+ / Exc-', 'unidad': 'Ohms'},
  {'num': '2', 'key_py': 'sig_pos_sig_neg', 'key_dart': 'sig_pos_sig_neg', 'label': 'Resistencia Sig+ / Sig-', 'unidad': 'Ohms'},
  {'num': '3', 'key_py': 'exc_pos_sig_pos', 'key_dart': 'exc_pos_sig_pos', 'label': 'Resistencia Exc+ / Sig+', 'unidad': 'Ohms'},
  {'num': '4', 'key_py': 'exc_pos_sig_neg', 'key_dart': 'exc_pos_sig_neg', 'label': 'Resistencia Exc+ / Sig-', 'unidad': 'Ohms'},
  {'num': '5', 'key_py': 'exc_neg_sig_pos', 'key_dart': 'exc_neg_sig_pos', 'label': 'Resistencia Exc- / Sig+', 'unidad': 'Ohms'},
  {'num': '6', 'key_py': 'exc_neg_sig_neg', 'key_dart': 'exc_neg_sig_neg', 'label': 'Resistencia Exc- / Sig-', 'unidad': 'Ohms'},
  {'num': '7', 'key_py': 'sig_neg_exc_pos', 'key_dart': 'sig_neg_mas_exc_pos', 'label': 'Resistencia Sig- + Exc+', 'unidad': 'Ohms'},
  {'num': '8', 'key_py': 'sig_neg_exc_neg', 'key_dart': 'sig_neg_mas_exc_neg', 'label': 'Resistencia Sig- + Exc-', 'unidad': 'Ohms'},
  {'num': '9', 'key_py': 'exc_ambos_sig_pos', 'key_dart': 'exc_neg_pos_sig_pos', 'label': 'Resistencia Exc-+ / Sig+', 'unidad': 'Ohms'},
  {'num': '10', 'key_py': 'exc_ambos_sig_neg', 'key_dart': 'exc_neg_pos_sig_neg', 'label': 'Resistencia Exc-+ / Sig-', 'unidad': 'Ohms'},
  {'num': '11', 'key_py': 'senal_salida_mv', 'key_dart': 'senal_salida_mv', 'label': 'Señal de Salida (Milivoltaje)', 'unidad': 'mV'},
  {'num': '12', 'key_py': 'aislamiento_mohm', 'key_dart': 'resistencia_aislamiento', 'label': 'Resistencia de Aislamiento', 'unidad': 'MOhm'},
];

int clampCantidadCeldasOsocc(dynamic raw) {
  if (raw == null || raw is bool) return 1;
  int? n;
  if (raw is int) {
    n = raw;
  } else if (raw is double) {
    n = raw.round();
  } else {
    n = num.tryParse(raw.toString().trim())?.round();
  }
  if (n == null) return 1;
  if (n < kMinCeldasOsocc) return kMinCeldasOsocc;
  if (n > kMaxCeldasOsocc) return kMaxCeldasOsocc;
  return n;
}

Map<String, dynamic> _parseMapSafe(dynamic raw) {
  if (raw is Map<String, dynamic>) return Map<String, dynamic>.from(raw);
  if (raw is Map) {
    return raw.map((k, v) => MapEntry(k.toString(), v));
  }
  if (raw is String && raw.trim().isNotEmpty) {
    try {
      final decoded = jsonDecode(raw);
      if (decoded is Map) {
        return decoded.map((k, v) => MapEntry(k.toString(), v));
      }
    } catch (_) {}
  }
  return <String, dynamic>{};
}

List<dynamic> _parseListSafe(dynamic raw) {
  if (raw is List) return List<dynamic>.from(raw);
  if (raw is String && raw.trim().isNotEmpty) {
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) return List<dynamic>.from(decoded);
    } catch (_) {}
  }
  return <dynamic>[];
}

String extraerLecturaOsocc(dynamic rawLecturas, Map<String, String> param) {
  final m = _parseMapSafe(rawLecturas);
  if (m.isEmpty) return '';
  for (final k in [param['key_dart'], param['key_py'], param['num']]) {
    if (k == null) continue;
    final val = m[k];
    if (val != null) {
      final s = val.toString().trim();
      if (s.isNotEmpty && s.toLowerCase() != 'null' && s.toLowerCase() != 'none') {
        return s;
      }
    }
  }
  return '';
}

Map<String, String> _normalizarLecturasMap(dynamic rawLecturas) {
  final src = _parseMapSafe(rawLecturas);
  final out = <String, String>{};
  for (final p in kOsoccParametrosElectricos) {
    final kDart = p['key_dart']!;
    out[kDart] = extraerLecturaOsocc(src, p);
  }
  return out;
}

String _normalizarEstadoCelda(dynamic raw) {
  final s = (raw ?? '').toString().trim().toLowerCase();
  if (s.contains('falla') || s.contains('fail') || s.contains('mal') || s.contains('error') || s.contains('fuga')) {
    return 'Falla';
  }
  return 'OK';
}

Map<String, dynamic> crearCeldaOsocc(
  int numero, {
  String marca = '',
  String modelo = '',
  String capacidad = '',
  String unidadCapacidad = 'kg',
  String numeroSerie = '',
  String tipo = '',
  String estado = 'OK',
  String observacion = '',
  dynamic lecturas,
}) {
  final u = ['kg', 'lb', 't'].contains(unidadCapacidad.trim()) ? unidadCapacidad.trim() : 'kg';
  return <String, dynamic>{
    'numero': numero < 1 ? 1 : numero,
    'marca': marca.trim(),
    'modelo': modelo.trim(),
    'capacidad': capacidad.trim(),
    'unidad_capacidad': u,
    'numero_serie': numeroSerie.trim(),
    'tipo': tipo.trim(),
    'lecturas': _normalizarLecturasMap(lecturas),
    'estado': _normalizarEstadoCelda(estado),
    'observacion': observacion.trim(),
  };
}

/// Normaliza un registro OSOCC (legado unitario N=1 o multi-celda N=1..50) hacia lista ordenada de celdas.
List<Map<String, dynamic>> normalizarCeldasOsocc(
  Map<String, dynamic> data, {
  int? cantidadHint,
  String baseMarca = '',
  String baseModelo = '',
  String baseCapacidad = '',
  String baseUnidad = 'kg',
}) {
  final dt = _parseMapSafe(data['datos_tecnicos_json']);
  final merged = <String, dynamic>{...dt, ...data};

  var rawCeldas = _parseListSafe(merged['celdas']);
  if (rawCeldas.isEmpty) {
    rawCeldas = _parseListSafe(merged['celdas_json']);
  }

  final bMarca = (baseMarca.isNotEmpty
          ? baseMarca
          : (merged['celda_marca'] ?? merged['celda_a_marca'] ?? merged['marca'] ?? ''))
      .toString()
      .trim();
  final bModelo = (baseModelo.isNotEmpty
          ? baseModelo
          : (merged['celda_modelo'] ?? merged['celda_a_modelo'] ?? merged['modelo'] ?? ''))
      .toString()
      .trim();
  final bCap = (baseCapacidad.isNotEmpty
          ? baseCapacidad
          : (merged['celda_capacidad'] ??
              merged['celda_a_capacidad'] ??
              merged['capacidad_nominal'] ??
              merged['capacidad_maxima'] ??
              merged['alcance_max'] ??
              ''))
      .toString()
      .trim();
  final bUni = (baseUnidad.isNotEmpty
          ? baseUnidad
          : (merged['celda_unidad_capacidad'] ?? merged['unidad_capacidad'] ?? 'kg'))
      .toString()
      .trim();

  var targetN = clampCantidadCeldasOsocc(
    cantidadHint ?? merged['cantidad_celdas'] ?? (rawCeldas.isNotEmpty ? rawCeldas.length : 1),
  );
  if (rawCeldas.isNotEmpty && rawCeldas.length > targetN && cantidadHint == null) {
    targetN = rawCeldas.length > kMaxCeldasOsocc ? kMaxCeldasOsocc : rawCeldas.length;
  }

  final out = <Map<String, dynamic>>[];
  if (rawCeldas.isNotEmpty) {
    final lim = rawCeldas.length > kMaxCeldasOsocc ? kMaxCeldasOsocc : rawCeldas.length;
    for (var i = 0; i < lim; i++) {
      final cm = _parseMapSafe(rawCeldas[i]);
      out.add(
        crearCeldaOsocc(
          i + 1,
          marca: (cm['marca'] ?? bMarca).toString(),
          modelo: (cm['modelo'] ?? bModelo).toString(),
          capacidad: (cm['capacidad'] ?? cm['capacidad_nominal'] ?? bCap).toString(),
          unidadCapacidad: (cm['unidad_capacidad'] ?? bUni).toString(),
          numeroSerie: (cm['numero_serie'] ?? cm['serie'] ?? cm['ns'] ?? '').toString(),
          tipo: (cm['tipo'] ?? '').toString(),
          estado: (cm['estado'] ?? 'OK').toString(),
          observacion: (cm['observacion'] ?? cm['observaciones'] ?? '').toString(),
          lecturas: cm['lecturas'] ?? cm['pruebas_electricas'],
        ),
      );
    }
  } else {
    // Registro unitario legado (N = 1 sin lista celdas)
    final serieFlat = (merged['numero_serie'] ?? merged['serie'] ?? merged['ns'] ?? '').toString();
    final capFlat = (merged['capacidad'] ??
            merged['capacidad_nominal'] ??
            merged['capacidad_maxima'] ??
            merged['alcance_max'] ??
            bCap)
        .toString();
    final obsFlat = (merged['observacion'] ?? merged['observaciones_tecnicas'] ?? '').toString();
    final estFlat = (merged['estado_celda'] ?? merged['dictamen_celda'] ?? 'OK').toString();
    out.add(
      crearCeldaOsocc(
        1,
        marca: bMarca,
        modelo: bModelo,
        capacidad: capFlat,
        unidadCapacidad: bUni,
        numeroSerie: serieFlat,
        tipo: (merged['tipo'] ?? '').toString(),
        estado: estFlat,
        observacion: obsFlat,
        lecturas: merged['lecturas'] ?? merged['pruebas_electricas'],
      ),
    );
  }

  while (out.length < targetN) {
    out.add(
      crearCeldaOsocc(
        out.length + 1,
        marca: bMarca,
        modelo: bModelo,
        capacidad: bCap,
        unidadCapacidad: bUni,
      ),
    );
  }

  for (var i = 0; i < out.length; i++) {
    out[i]['numero'] = i + 1;
  }
  return out;
}

/// Copia Marca, Modelo y Capacidad base a todas las celdas SIN borrar numero_serie ni lecturas.
void aplicarDatosBaseACeldas(
  List<Map<String, dynamic>> celdas, {
  String marca = '',
  String modelo = '',
  String capacidad = '',
  String unidad = 'kg',
}) {
  final m = marca.trim();
  final mod = modelo.trim();
  final cap = capacidad.trim();
  final uni = ['kg', 'lb', 't'].contains(unidad.trim()) ? unidad.trim() : 'kg';
  for (var i = 0; i < celdas.length; i++) {
    celdas[i]['numero'] = i + 1;
    if (m.isNotEmpty) celdas[i]['marca'] = m;
    if (mod.isNotEmpty) celdas[i]['modelo'] = mod;
    if (cap.isNotEmpty) celdas[i]['capacidad'] = cap;
    celdas[i]['unidad_capacidad'] = uni;
  }
}

bool esCeldaOsoccCompleta(Map<String, dynamic> cel) {
  return (cel['marca'] ?? '').toString().trim().isNotEmpty &&
      (cel['modelo'] ?? '').toString().trim().isNotEmpty &&
      (cel['numero_serie'] ?? cel['serie'] ?? '').toString().trim().isNotEmpty &&
      (cel['capacidad'] ?? '').toString().trim().isNotEmpty;
}

int contarCeldasOsoccCompletas(List<Map<String, dynamic>> celdas) {
  var c = 0;
  for (final cel in celdas) {
    if (esCeldaOsoccCompleta(cel)) c++;
  }
  return c;
}
