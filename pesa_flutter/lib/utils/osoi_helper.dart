import 'dart:convert';

const int kMinEquiposObs = 1;
const int kMaxEquiposObs = 50;

const List<String> kOsoiGabinetes = ['Inoxidable', 'ABS', 'Aluminio', 'Panel'];
const List<String> kOsoiEstadosFisicos = ['OK', 'Daño / Falla', 'N/A'];

const List<Map<String, String>> kOsoiInspeccionFisicaItems = [
  {'key': 'carcasa', 'label': 'Carcasa / Gabinete'},
  {'key': 'display_pantalla', 'label': 'Display / Pantalla'},
  {'key': 'teclado_membrana', 'label': 'Teclado / Membrana'},
  {'key': 'conectores_prensaestopas', 'label': 'Conectores y prensaestopas'},
  {'key': 'cable_alimentacion', 'label': 'Cable de alimentación'},
  {'key': 'sellado_humedad', 'label': 'Sellado / Humedad'},
];

const List<String> kOsoiEstadoBateriaOpts = ['OK', 'Baja', 'Dañada', 'N/A'];
const List<String> kOsoiSimuladorOpts = ['Estable', 'Inestable / Deriva', 'Sin respuesta', 'N/A'];
const List<String> kOsoiPcbOpts = ['Limpia / OK', 'Humedad / Sulfatación', 'Componente dañado', 'N/A'];
const List<String> kOsoiPuertosOpts = ['OK', 'Falla', 'N/A'];
const List<String> kOsoiDictamenes = [
  'APTO / OPERATIVO',
  'REPARABLE / REFACCIÓN',
  'DAÑADO / REEMPLAZO',
];

String stripEntPrefix(dynamic raw) {
  final s = (raw ?? '').toString().trim().toUpperCase();
  if (s.startsWith('ENT-')) return s.substring(4);
  return s;
}

int clampCantidadEquiposObs(dynamic raw) {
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
  if (n < kMinEquiposObs) return kMinEquiposObs;
  if (n > kMaxEquiposObs) return kMaxEquiposObs;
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

String _normEstadoFisico(dynamic val) {
  final s = (val ?? '').toString().trim().toLowerCase();
  if (s.isEmpty || s == 'ok' || s.contains('buen')) return 'OK';
  if (s.contains('n/a') || s == 'na' || s.contains('no aplica')) return 'N/A';
  if (s.contains('dañ') || s.contains('dan') || s.contains('falla') || s.contains('mal') || s.contains('roto') || s.contains('defect')) {
    return 'Daño / Falla';
  }
  return 'OK';
}

String _normDictamenOsoi(dynamic val) {
  final s = (val ?? '').toString().trim().toUpperCase();
  if (s.isEmpty) return 'APTO / OPERATIVO';
  if (s.contains('DAÑAD') || s.contains('DANAD') || s.contains('REEMPLAZ') || s.contains('FUERA')) {
    return 'DAÑADO / REEMPLAZO';
  }
  if (s.contains('REPAR') || s.contains('REFACC') || s.contains('MANTEN') || s.contains('AJUST')) {
    return 'REPARABLE / REFACCIÓN';
  }
  return 'APTO / OPERATIVO';
}

String _normGabinete(dynamic val) {
  var gab = (val ?? 'Inoxidable').toString().trim();
  if (gab.isEmpty) return 'Inoxidable';
  if (kOsoiGabinetes.contains(gab)) return gab;
  final low = gab.toLowerCase();
  if (low.contains('abs') || low.contains('plast')) return 'ABS';
  if (low.contains('alum')) return 'Aluminio';
  if (low.contains('panel')) return 'Panel';
  return 'Inoxidable';
}

String _normBateria(dynamic val) {
  final raw = (val ?? 'N/A').toString().trim();
  if (kOsoiEstadoBateriaOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('ok') || low.contains('buen')) return 'OK';
  if (low.contains('baja')) return 'Baja';
  if (low.contains('dañ') || low.contains('dan') || low.contains('mal')) return 'Dañada';
  return 'N/A';
}

String _normSimulador(dynamic val) {
  final raw = (val ?? 'Estable').toString().trim();
  if (kOsoiSimuladorOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('inest') || low.contains('deriv')) return 'Inestable / Deriva';
  if (low.contains('sin') || low.contains('no ')) return 'Sin respuesta';
  if (low.contains('n/a')) return 'N/A';
  return 'Estable';
}

String _normPcb(dynamic val) {
  final raw = (val ?? 'Limpia / OK').toString().trim();
  if (kOsoiPcbOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('humed') || low.contains('sulfat')) return 'Humedad / Sulfatación';
  if (low.contains('dañ') || low.contains('dan') || low.contains('quem')) return 'Componente dañado';
  if (low.contains('n/a')) return 'N/A';
  return 'Limpia / OK';
}

String _normPuertos(dynamic val) {
  final raw = (val ?? 'N/A').toString().trim();
  if (kOsoiPuertosOpts.contains(raw)) return raw;
  final low = raw.toLowerCase();
  if (low.contains('fall') || low.contains('mal') || low.contains('dañ') || low.contains('dan')) return 'Falla';
  if (low.contains('ok') || low.contains('bien')) return 'OK';
  return 'N/A';
}

Map<String, dynamic> crearIndicadorOsoi(int numero, {Map<String, dynamic>? base}) {
  final b = base ?? const <String, dynamic>{};
  final rawInsp = _parseMapSafe(b['inspeccion_fisica']);
  final insp = <String, String>{};
  for (final item in kOsoiInspeccionFisicaItems) {
    final k = item['key']!;
    insp[k] = _normEstadoFisico(rawInsp[k] ?? b[k] ?? 'OK');
  }
  return <String, dynamic>{
    'numero': numero < 1 ? 1 : numero,
    'marca': (b['marca'] ?? '').toString().trim(),
    'modelo': (b['modelo'] ?? '').toString().trim(),
    'serie': (b['serie'] ?? b['numero_serie'] ?? b['ns'] ?? '').toString().trim(),
    'tag_bascula': (b['tag_bascula'] ?? b['id_indicador'] ?? b['id_equipo'] ?? b['tag'] ?? '').toString().trim(),
    'gabinete': _normGabinete(b['gabinete']),
    'inspeccion_fisica': insp,
    'alimentacion_medida': (b['alimentacion_medida'] ?? '').toString().trim(),
    'estado_bateria': _normBateria(b['estado_bateria']),
    'voltaje_excitacion': (b['voltaje_excitacion'] ?? '').toString().trim(),
    'prueba_simulador_mv': _normSimulador(b['prueba_simulador_mv']),
    'revision_pcb': _normPcb(b['revision_pcb']),
    'comunicacion_puertos': _normPuertos(b['comunicacion_puertos']),
    'puertos_detalle': (b['puertos_detalle'] ?? 'RS-232 / RS-485 / Ethernet / 4-20 mA').toString().trim(),
    'estado_dictamen': _normDictamenOsoi(b['estado_dictamen'] ?? b['dictamen']),
    'falla_observacion': (b['falla_observacion'] ?? b['observacion'] ?? '').toString().trim(),
    'refacciones_requeridas': (b['refacciones_requeridas'] ?? '').toString().trim(),
  };
}

List<Map<String, dynamic>> normalizarIndicadoresOsoi(
  Map<String, dynamic> data, {
  int? cantidadHint,
  String baseMarca = '',
  String baseModelo = '',
}) {
  final dt = _parseMapSafe(data['datos_tecnicos_json']);
  final merged = <String, dynamic>{...dt, ...data};
  var rawList = _parseListSafe(merged['indicadores']);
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

  var targetN = clampCantidadEquiposObs(
    cantidadHint ??
        merged['cantidad_indicadores'] ??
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
      out.add(crearIndicadorOsoi(i + 1, base: it));
    }
  } else {
    out.add(
      crearIndicadorOsoi(
        1,
        base: {
          'marca': bMarca,
          'modelo': bModelo,
          'serie': merged['serie'] ?? merged['numero_serie'] ?? merged['ns'] ?? '',
          'tag_bascula': merged['tag_bascula'] ?? merged['id_indicador'] ?? merged['id_equipo'] ?? '',
          'falla_observacion': merged['falla_observacion'] ?? '',
        },
      ),
    );
  }

  while (out.length < targetN) {
    out.add(
      crearIndicadorOsoi(
        out.length + 1,
        base: {'marca': bMarca, 'modelo': bModelo},
      ),
    );
  }

  for (var i = 0; i < out.length; i++) {
    out[i]['numero'] = i + 1;
  }
  return out;
}

void aplicarDatosBaseAIndicadores(
  List<Map<String, dynamic>> indicadores, {
  String marca = '',
  String modelo = '',
}) {
  final m = marca.trim();
  final mod = modelo.trim();
  for (var i = 0; i < indicadores.length; i++) {
    indicadores[i]['numero'] = i + 1;
    if (m.isNotEmpty) indicadores[i]['marca'] = m;
    if (mod.isNotEmpty) indicadores[i]['modelo'] = mod;
  }
}

bool esIndicadorOsoiCompleto(Map<String, dynamic> ind) {
  return (ind['marca'] ?? '').toString().trim().isNotEmpty &&
      (ind['modelo'] ?? '').toString().trim().isNotEmpty &&
      ((ind['serie'] ?? '').toString().trim().isNotEmpty ||
          (ind['tag_bascula'] ?? '').toString().trim().isNotEmpty);
}

int contarIndicadoresOsoiCompletos(List<Map<String, dynamic>> indicadores) {
  var c = 0;
  for (final ind in indicadores) {
    if (esIndicadorOsoiCompleto(ind)) c++;
  }
  return c;
}
