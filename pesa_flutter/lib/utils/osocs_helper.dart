import 'dart:convert';
import 'osoi_helper.dart' show kMaxEquiposObs, clampCantidadEquiposObs;

export 'osoi_helper.dart' show kMinEquiposObs, kMaxEquiposObs, clampCantidadEquiposObs, stripEntPrefix;

const List<String> kOsocsCanalesOpts = ['4', '6', '8', '10', 'Otro'];
const List<String> kOsocsTipoAjusteOpts = ['Señal', 'Excitación', 'Digital / Inteligente'];
const List<String> kOsocsGabinetes = ['Acero Inox', 'Fibra FRP', 'ABS / Policarbonato', 'Aluminio'];
const List<String> kOsocsEstadosFisicos = ['OK', 'Daño / Falla', 'N/A'];

const List<Map<String, String>> kOsocsInspeccionFisicaItems = [
  {'key': 'gabinete_tapa', 'label': 'Gabinete y tapa'},
  {'key': 'empaque_sello', 'label': 'Empaque / Sello hermético'},
  {'key': 'prensaestopas', 'label': 'Prensaestopas'},
  {'key': 'humedad_corrosion', 'label': 'Humedad / Corrosión interna'},
  {'key': 'clemas_bornes_soldadura', 'label': 'Clemas, bornes y soldadura'},
  {'key': 'proteccion_tierra_varistores', 'label': 'Protección a tierra / Varistores'},
];

const List<String> kOsocsAislamientoOpts = ['OK', 'Corto / Fuga', 'N/A'];
const List<String> kOsocsPotenciometrosOpts = ['OK', 'Desajustados', 'Dañados', 'N/A'];
const List<String> kOsocsCanalEstados = ['OK', 'Falla', 'Sin uso'];
const List<String> kOsocsMantenimientoTags = [
  'Limpieza',
  'Secado',
  'Resoldado',
  'Ajuste de esquinas',
];
const List<String> kOsocsDictamenes = [
  'APTA / OPERATIVA',
  'MANTENIMIENTO / AJUSTE',
  'DAÑADA / REEMPLAZO',
];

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

String _normEstadoFisico(dynamic val) {
  final s = (val ?? '').toString().trim().toLowerCase();
  if (s.isEmpty || s == 'ok' || s.contains('buen')) return 'OK';
  if (s.contains('n/a') || s == 'na' || s.contains('no aplica')) return 'N/A';
  if (s.contains('dañ') || s.contains('dan') || s.contains('falla') || s.contains('mal') || s.contains('roto') || s.contains('defect')) {
    return 'Daño / Falla';
  }
  return 'OK';
}

String _normDictamenOsocs(dynamic val) {
  final s = (val ?? '').toString().trim().toUpperCase();
  if (s.isEmpty) return 'APTA / OPERATIVA';
  if (s.contains('DAÑAD') || s.contains('DANAD') || s.contains('REEMPLAZ') || s.contains('FUERA')) {
    return 'DAÑADA / REEMPLAZO';
  }
  if (s.contains('MANTEN') || s.contains('AJUST') || s.contains('REPAR') || s.contains('REFACC')) {
    return 'MANTENIMIENTO / AJUSTE';
  }
  return 'APTA / OPERATIVA';
}

({String label, int numCanales}) parseNumCanalesOsocs(dynamic canalesVal, [dynamic explicitNum]) {
  if (explicitNum != null) {
    final parsed = int.tryParse(explicitNum.toString().trim()) ??
        num.tryParse(explicitNum.toString().trim())?.round();
    if (parsed != null && parsed >= 1 && parsed <= 16) {
      final lbl = ['4', '6', '8', '10'].contains(parsed.toString()) ? parsed.toString() : 'Otro';
      return (label: lbl, numCanales: parsed);
    }
  }
  final raw = (canalesVal ?? '4').toString().trim();
  if (['4', '6', '8', '10'].contains(raw)) {
    return (label: raw, numCanales: int.parse(raw));
  }
  final digits = raw.replaceAll(RegExp(r'[^0-9]'), '');
  final parsed = (int.tryParse(digits.isEmpty ? '4' : digits) ?? 4).clamp(1, 16);
  final lbl = ['4', '6', '8', '10'].contains(parsed.toString()) ? parsed.toString() : 'Otro';
  return (label: lbl, numCanales: parsed);
}

List<Map<String, dynamic>> normalizarRevisionCanales(dynamic rawCanales, {int numCanales = 4}) {
  final n = numCanales.clamp(1, 16);
  final src = _parseListSafe(rawCanales);
  final out = <Map<String, dynamic>>[];
  for (var i = 0; i < n; i++) {
    final row = i < src.length ? _parseMapSafe(src[i]) : <String, dynamic>{};
    final estRaw = (row['estado'] ?? 'OK').toString().trim().toLowerCase();
    String est;
    if (estRaw.contains('fall') || estRaw.contains('mal')) {
      est = 'Falla';
    } else if (estRaw.contains('sin') || estRaw.contains('libre') || estRaw.contains('n/a')) {
      est = 'Sin uso';
    } else {
      est = 'OK';
    }
    out.add(<String, dynamic>{
      'canal': i + 1,
      'estado': est,
      'lectura_nota': (row['lectura_nota'] ?? row['nota'] ?? row['lectura'] ?? '').toString().trim(),
    });
  }
  return out;
}

String _normTipoAjuste(dynamic val) {
  final raw = (val ?? 'Señal').toString().trim();
  if (kOsocsTipoAjusteOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('excit')) return 'Excitación';
  if (low.contains('digit') || low.contains('intel')) return 'Digital / Inteligente';
  return 'Señal';
}

String _normGabinete(dynamic val) {
  final raw = (val ?? 'Acero Inox').toString().trim();
  if (kOsocsGabinetes.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('frp') || low.contains('fibra')) return 'Fibra FRP';
  if (low.contains('abs') || low.contains('poli')) return 'ABS / Policarbonato';
  if (low.contains('alum')) return 'Aluminio';
  return 'Acero Inox';
}

String _normAislamiento(dynamic val) {
  final raw = (val ?? 'OK').toString().trim();
  if (kOsocsAislamientoOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('corto') || low.contains('fuga') || low.contains('fall')) return 'Corto / Fuga';
  if (low.contains('n/a')) return 'N/A';
  return 'OK';
}

String _normPotenciometros(dynamic val) {
  final raw = (val ?? 'OK').toString().trim();
  if (kOsocsPotenciometrosOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('desaj')) return 'Desajustados';
  if (low.contains('dañ') || low.contains('dan') || low.contains('fall')) return 'Dañados';
  if (low.contains('n/a')) return 'N/A';
  return 'OK';
}

Map<String, dynamic> crearCajaOsocs(int numero, {Map<String, dynamic>? base}) {
  final b = base ?? const <String, dynamic>{};
  final canalesRes = parseNumCanalesOsocs(b['canales'], b['num_canales']);
  final rawInsp = _parseMapSafe(b['inspeccion_fisica']);
  final insp = <String, String>{};
  for (final item in kOsocsInspeccionFisicaItems) {
    final k = item['key']!;
    insp[k] = _normEstadoFisico(rawInsp[k] ?? b[k] ?? 'OK');
  }
  final mantRaw = b['mantenimiento_realizado'];
  String mantStr;
  if (mantRaw is List) {
    mantStr = mantRaw.map((e) => e.toString().trim()).where((s) => s.isNotEmpty).join(', ');
  } else {
    mantStr = (mantRaw ?? '').toString().trim();
  }
  return <String, dynamic>{
    'numero': numero < 1 ? 1 : numero,
    'marca': (b['marca'] ?? '').toString().trim(),
    'modelo': (b['modelo'] ?? '').toString().trim(),
    'serie_id': (b['serie_id'] ?? b['serie'] ?? b['numero_serie'] ?? b['ns'] ?? b['id_equipo'] ?? '').toString().trim(),
    'canales': canalesRes.label,
    'num_canales': canalesRes.numCanales,
    'tipo_ajuste': _normTipoAjuste(b['tipo_ajuste']),
    'gabinete': _normGabinete(b['gabinete']),
    'inspeccion_fisica': insp,
    'voltaje_excitacion_entrada': (b['voltaje_excitacion_entrada'] ?? b['voltaje_excitacion'] ?? '').toString().trim(),
    'aislamiento_blindaje': _normAislamiento(b['aislamiento_blindaje']),
    'estado_potenciometros': _normPotenciometros(b['estado_potenciometros']),
    'revision_canales': normalizarRevisionCanales(b['revision_canales'], numCanales: canalesRes.numCanales),
    'mantenimiento_realizado': mantStr,
    'estado_dictamen': _normDictamenOsocs(b['estado_dictamen'] ?? b['dictamen']),
    'falla_observacion': (b['falla_observacion'] ?? b['observacion'] ?? '').toString().trim(),
    'refacciones_requeridas': (b['refacciones_requeridas'] ?? '').toString().trim(),
  };
}

List<Map<String, dynamic>> normalizarCajasOsocs(
  Map<String, dynamic> data, {
  int? cantidadHint,
  String baseMarca = '',
  String baseModelo = '',
  dynamic baseCanales,
}) {
  final dt = _parseMapSafe(data['datos_tecnicos_json']);
  final merged = <String, dynamic>{...dt, ...data};
  var rawList = _parseListSafe(merged['cajas_sumadoras']);
  if (rawList.isEmpty) {
    rawList = _parseListSafe(merged['partidas_json']);
  }

  final bMarca = (baseMarca.isNotEmpty
          ? baseMarca
          : (merged['base_marca'] ?? merged['marca'] ?? ''))
      .toString()
      .trim();
  final bModelo = (baseModelo.isNotEmpty
          ? baseModelo
          : (merged['base_modelo'] ?? merged['modelo'] ?? ''))
      .toString()
      .trim();
  final bCanales = baseCanales ?? merged['canales'];

  var targetN = clampCantidadEquiposObs(
    cantidadHint ??
        merged['cantidad_cajas'] ??
        merged['cantidad_equipos'] ??
        (rawList.isNotEmpty ? rawList.length : 1),
  );
  if (rawList.isNotEmpty && rawList.length > targetN && cantidadHint == null) {
    targetN = rawList.length > kMaxEquiposObs ? kMaxEquiposObs : rawList.length;
  }

  final out = <Map<String, dynamic>>[];
  if (rawList.isNotEmpty) {
    final lim = rawList.length > kMaxEquiposObs ? kMaxEquiposObs : rawList.length;
    for (var i = 0; i < lim; i++) {
      final it = _parseMapSafe(rawList[i]);
      if ((it['marca'] ?? '').toString().trim().isEmpty && bMarca.isNotEmpty) {
        it['marca'] = bMarca;
      }
      if ((it['modelo'] ?? '').toString().trim().isEmpty && bModelo.isNotEmpty) {
        it['modelo'] = bModelo;
      }
      if ((it['canales'] ?? '').toString().trim().isEmpty && bCanales != null) {
        it['canales'] = bCanales;
      }
      out.add(crearCajaOsocs(i + 1, base: it));
    }
  } else {
    out.add(
      crearCajaOsocs(
        1,
        base: {
          'marca': bMarca,
          'modelo': bModelo,
          'serie_id': merged['serie_id'] ?? merged['ns'] ?? merged['id_equipo'] ?? '',
          'canales': bCanales ?? '4',
        },
      ),
    );
  }

  while (out.length < targetN) {
    out.add(
      crearCajaOsocs(
        out.length + 1,
        base: {
          'marca': bMarca,
          'modelo': bModelo,
          'canales': bCanales ?? '4',
        },
      ),
    );
  }

  for (var i = 0; i < out.length; i++) {
    out[i]['numero'] = i + 1;
  }
  return out;
}

void aplicarDatosBaseACajas(
  List<Map<String, dynamic>> cajas, {
  String marca = '',
  String modelo = '',
  dynamic canales,
}) {
  final m = marca.trim();
  final mod = modelo.trim();
  for (var i = 0; i < cajas.length; i++) {
    cajas[i]['numero'] = i + 1;
    if (m.isNotEmpty) cajas[i]['marca'] = m;
    if (mod.isNotEmpty) cajas[i]['modelo'] = mod;
    if (canales != null && canales.toString().trim().isNotEmpty) {
      final res = parseNumCanalesOsocs(canales);
      cajas[i]['canales'] = res.label;
      cajas[i]['num_canales'] = res.numCanales;
      cajas[i]['revision_canales'] = normalizarRevisionCanales(
        cajas[i]['revision_canales'],
        numCanales: res.numCanales,
      );
    }
  }
}

bool esCajaOsocsCompleta(Map<String, dynamic> caja) {
  return (caja['marca'] ?? '').toString().trim().isNotEmpty &&
      (caja['modelo'] ?? '').toString().trim().isNotEmpty &&
      (caja['serie_id'] ?? caja['serie'] ?? '').toString().trim().isNotEmpty;
}

int contarCajasOsocsCompletas(List<Map<String, dynamic>> cajas) {
  var c = 0;
  for (final caja in cajas) {
    if (esCajaOsocsCompleta(caja)) c++;
  }
  return c;
}
