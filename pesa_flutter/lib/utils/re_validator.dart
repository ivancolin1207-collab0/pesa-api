/// Validador estricto Poka-Yoke para formatos de Revisión de Báscula / Celdas (RE)
/// y Observaciones de Celda (OSOCC).
///
/// Regla de negocio:
/// - No bloquea el guardado parcial de borrador mientras el técnico captura en campo.
/// - Bloquea avanzar a Vista Previa (Sin Firma), Guardar Pendiente de Firma o Finalizar
///   si falta alguno de los 10 campos obligatorios (o Grupo B en arreglo mixto).
class ReValidationResult {
  final List<String> faltantes;
  final List<String> missingKeys;

  const ReValidationResult({
    required this.faltantes,
    required this.missingKeys,
  });

  bool get isValid => faltantes.isEmpty;

  String get mensajeResumen => faltantes.isEmpty
      ? ''
      : 'Completa los datos obligatorios antes de continuar: ${faltantes.join(', ')}';
}

const Set<String> _rePlaceholders = {
  '',
  'na',
  'n/a',
  'n.a',
  'n.a.',
  'nd',
  'n/d',
  'sn',
  's/n',
  's.n',
  's/d',
  'sin sn',
  'sin s/n',
  'sin serie',
  'sin numero de serie',
  'sin no de serie',
  'sin no. de serie',
  'sin id',
  'sin modelo',
  'sin marca',
  'sin dato',
  'sin datos',
  'sin especificar',
  'sin registrar',
  'no aplica',
  'no tiene',
  'ninguno',
  'ninguna',
  'none',
  'null',
  'undefined',
  '-',
  '--',
  '---',
  '\u2014',
  '\u2013',
  '\u2212',
  '\u2022',
  '0',
  '0.0',
  'x',
  'xx',
  'xxx',
  '?',
  '??',
  '???',
  '????',
  'pendiente',
  'por definir',
};

final RegExp _reOnlyDashesOrSymbols = RegExp(r'^[-—–−_./•\s?]+$');
final RegExp _reLeadingMinus = RegExp(r'^\s*-\s*\d');
final RegExp _reThousands = RegExp(r'(?<=\d)[,\s](?=\d{3}(?:\D|$))');
final RegExp _reFirstNumber = RegExp(r'(\d+(?:\.\d+)?|\.\d+)');

String _stripBasicAccents(String s) {
  const from = 'áéíóúüñÁÉÍÓÚÜÑ';
  const to = 'aeiouunAEIOUUN';
  var out = s;
  for (var i = 0; i < from.length; i++) {
    out = out.replaceAll(from[i], to[i]);
  }
  return out;
}

bool esTextoObligatorioReValido(dynamic val) {
  if (val == null || val is bool) return false;
  final s = val.toString().replaceAll(RegExp(r'\s+'), ' ').trim();
  if (s.isEmpty) return false;
  if (_reOnlyDashesOrSymbols.hasMatch(s)) return false;
  final norm = _stripBasicAccents(s).toLowerCase().replaceAll(RegExp(r'^[ .,:;]+|[ .,:;]+$'), '');
  return !_rePlaceholders.contains(norm);
}

bool esNumeroPositivoReValido(dynamic val) {
  if (val == null || val is bool) return false;
  if (val is num) return val > 0;
  final s = val.toString().replaceAll(RegExp(r'\s+'), ' ').trim();
  if (s.isEmpty || _reOnlyDashesOrSymbols.hasMatch(s)) return false;
  if (_reLeadingMinus.hasMatch(s)) return false;
  var norm = s.replaceAll(_reThousands, '');
  if (norm.contains(',') && !norm.contains('.')) {
    norm = norm.replaceAll(',', '.');
  }
  final m = _reFirstNumber.firstMatch(norm);
  if (m == null) return false;
  final parsed = double.tryParse(m.group(1)!);
  return parsed != null && parsed > 0.0;
}

dynamic _pickFirstMap(Map<String, dynamic> data, List<String> keys) {
  for (final k in keys) {
    final v = data[k];
    if (v == null) continue;
    if (v is String && v.trim().isEmpty) continue;
    return v;
  }
  return null;
}

/// Valida los 10 campos obligatorios de Revisión de Báscula y Celdas (`RE`),
/// más los grupos adicionales si `celdas_mixtas == true` o `celdas_grupos` no está vacío.
ReValidationResult validarCamposObligatoriosReMap(Map<String, dynamic> data) {
  final faltantes = <String>[];
  final missingKeys = <String>[];

  void addMissing(String label, String key) {
    faltantes.add(label);
    missingKeys.add(key);
  }

  // Sección 2: Datos del Equipo / Indicador (7 campos)
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['indicador_marca', 'marca', 'instrumento_marca']))) {
    addMissing('Marca Indicador', 'indicador_marca');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['indicador_modelo', 'modelo', 'instrumento_modelo']))) {
    addMissing('Modelo Indicador', 'indicador_modelo');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['indicador_serie', 'indicador_sn', 'ns', 'serie', 'numero_serie', 'instrumento_serie']))) {
    addMissing('No. de Serie', 'indicador_serie');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['indicador_id', 'id_indicador', 'id_equipo', 'instrumento_id']))) {
    addMissing('ID Indicador', 'indicador_id');
  }
  if (!esNumeroPositivoReValido(_pickFirstMap(data, ['cap_maxima', 'capacidad_maxima', 'alcance_max', 'instrumento_capacidad', 'capacidad']))) {
    addMissing('Capacidad Máx.', 'cap_maxima');
  }
  if (!esNumeroPositivoReValido(_pickFirstMap(data, ['div_minima', 'division_minima', 'instrumento_division', 'division']))) {
    addMissing('División Mín. (d)', 'div_minima');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['ubicacion', 'ubicacion_interna']))) {
    addMissing('Ubicación', 'ubicacion');
  }

  // Sección Celdas de Carga (3 campos Grupo A / Homogéneo)
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['celda_a_marca', 'celdas_marca_1', 'celda_marca', 'marca_celda']))) {
    addMissing('Marca de Celdas', 'celda_a_marca');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['celda_a_modelo', 'celdas_modelo_1', 'celda_modelo', 'modelo_celda']))) {
    addMissing('Modelo de Celdas', 'celda_a_modelo');
  }
  if (!esNumeroPositivoReValido(_pickFirstMap(data, ['celda_a_capacidad', 'celdas_capacidad_1', 'celda_capacidad', 'capacidad_celda']))) {
    addMissing('Capacidad Indiv. de Celdas', 'celda_a_capacidad');
  }

  final rawMix = data['celdas_mixtas'];
  final esMixto = rawMix == true || rawMix == 1 || '${rawMix ?? ''}'.toLowerCase() == 'true';
  if (esMixto) {
    if (!esTextoObligatorioReValido(_pickFirstMap(data, ['celda_b_marca', 'celdas_marca_2']))) {
      addMissing('Marca de Celdas (Grupo B)', 'celda_b_marca');
    }
    if (!esTextoObligatorioReValido(_pickFirstMap(data, ['celda_b_modelo', 'celdas_modelo_2']))) {
      addMissing('Modelo de Celdas (Grupo B)', 'celda_b_modelo');
    }
    if (!esNumeroPositivoReValido(_pickFirstMap(data, ['celda_b_capacidad', 'celdas_capacidad_2']))) {
      addMissing('Capacidad Indiv. de Celdas (Grupo B)', 'celda_b_capacidad');
    }
  }

  final grupos = data['celdas_grupos'];
  if (grupos is List) {
    for (var i = 0; i < grupos.length; i++) {
      final g = grupos[i];
      if (g is! Map) continue;
      final n = i + 1;
      if (!esTextoObligatorioReValido(g['marca'])) {
        addMissing('Marca de Celdas (Grupo $n)', 'grupo_${n}_marca');
      }
      if (!esTextoObligatorioReValido(g['modelo'])) {
        addMissing('Modelo de Celdas (Grupo $n)', 'grupo_${n}_modelo');
      }
      if (!esNumeroPositivoReValido(g['capacidad'] ?? g['capacidad_indiv'])) {
        addMissing('Capacidad Indiv. de Celdas (Grupo $n)', 'grupo_${n}_capacidad');
      }
    }
  }

  return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
}

/// Valida los campos aplicables de identificación/celda en `OSOCC` (Observaciones Celda).
/// Soporta tanto formato unitario (N=1) como multi-celda (N=1..50).
ReValidationResult validarCamposObligatoriosOsoccMap(Map<String, dynamic> data) {
  final faltantes = <String>[];
  final missingKeys = <String>[];

  void addMissing(String label, String key) {
    faltantes.add(label);
    missingKeys.add(key);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['cliente_destino', 'cliente', 'ubicacion']))) {
    addMissing('Cliente / Destino', 'cliente_destino');
  }

  final rawCeldas = data['celdas'];
  if (rawCeldas is List && rawCeldas.length > 1) {
    for (var i = 0; i < rawCeldas.length; i++) {
      final rawCel = rawCeldas[i];
      if (rawCel is! Map) continue;
      final cel = Map<String, dynamic>.from(rawCel);
      final n = i + 1;
      if (!esTextoObligatorioReValido(cel['marca'])) {
        addMissing('Celda C-$n: Marca', 'celda_${n}_marca');
      }
      if (!esTextoObligatorioReValido(cel['modelo'])) {
        addMissing('Celda C-$n: Modelo', 'celda_${n}_modelo');
      }
      if (!esTextoObligatorioReValido(_pickFirstMap(cel, ['numero_serie', 'serie', 'ns']))) {
        addMissing('Celda C-$n: Número de Serie', 'celda_${n}_serie');
      }
      if (!esNumeroPositivoReValido(_pickFirstMap(cel, ['capacidad', 'capacidad_nominal', 'cap_maxima']))) {
        addMissing('Celda C-$n: Capacidad Nominal', 'celda_${n}_capacidad');
      }
    }
    return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['marca', 'celda_a_marca']))) {
    addMissing('Marca', 'marca');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['modelo', 'celda_a_modelo']))) {
    addMissing('Modelo', 'modelo');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['serie', 'ns', 'numero_serie']))) {
    addMissing('Número de Serie', 'serie');
  }
  if (!esNumeroPositivoReValido(_pickFirstMap(data, ['capacidad_nominal', 'cap_maxima', 'celda_a_capacidad']))) {
    addMissing('Capacidad Nominal (Max)', 'capacidad_nominal');
  }

  return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
}

/// Valida campos obligatorios de `OSOI` (Revisión de Indicador(es), N=1..50).
ReValidationResult validarCamposObligatoriosOsoiMap(Map<String, dynamic> data) {
  final faltantes = <String>[];
  final missingKeys = <String>[];

  void addMissing(String label, String key) {
    faltantes.add(label);
    missingKeys.add(key);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['cliente_destino', 'cliente', 'ubicacion']))) {
    addMissing('Cliente / Origen', 'cliente_destino');
  }

  final rawList = data['indicadores'];
  if (rawList is List && rawList.isNotEmpty) {
    for (var i = 0; i < rawList.length; i++) {
      final rawItem = rawList[i];
      if (rawItem is! Map) continue;
      final item = Map<String, dynamic>.from(rawItem);
      final n = i + 1;
      final pref = rawList.length > 1 ? 'Indicador I-$n: ' : '';
      if (!esTextoObligatorioReValido(item['marca'])) {
        addMissing('${pref}Marca', 'indicador_${n}_marca');
      }
      if (!esTextoObligatorioReValido(item['modelo'])) {
        addMissing('${pref}Modelo', 'indicador_${n}_modelo');
      }
      final serieOk = esTextoObligatorioReValido(_pickFirstMap(item, ['serie', 'numero_serie', 'ns']));
      final tagOk = esTextoObligatorioReValido(_pickFirstMap(item, ['tag_bascula', 'id_indicador', 'id_equipo', 'tag']));
      if (!serieOk && !tagOk) {
        addMissing('${pref}No. Serie o ID/Tag', 'indicador_${n}_serie');
      }
    }
    return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['marca', 'indicador_marca']))) {
    addMissing('Marca', 'marca');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['modelo', 'indicador_modelo']))) {
    addMissing('Modelo', 'modelo');
  }
  final serieOk = esTextoObligatorioReValido(_pickFirstMap(data, ['serie', 'ns', 'numero_serie']));
  final tagOk = esTextoObligatorioReValido(_pickFirstMap(data, ['tag_bascula', 'id_indicador', 'id_equipo']));
  if (!serieOk && !tagOk) {
    addMissing('No. Serie o ID/Tag', 'serie');
  }
  return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
}

/// Valida campos obligatorios de `OSOCS` (Revisión de Caja Sumadora(s), N=1..50).
ReValidationResult validarCamposObligatoriosOsocsMap(Map<String, dynamic> data) {
  final faltantes = <String>[];
  final missingKeys = <String>[];

  void addMissing(String label, String key) {
    faltantes.add(label);
    missingKeys.add(key);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['cliente_destino', 'cliente', 'ubicacion']))) {
    addMissing('Cliente / Origen', 'cliente_destino');
  }

  final rawList = data['cajas_sumadoras'];
  if (rawList is List && rawList.isNotEmpty) {
    for (var i = 0; i < rawList.length; i++) {
      final rawItem = rawList[i];
      if (rawItem is! Map) continue;
      final item = Map<String, dynamic>.from(rawItem);
      final n = i + 1;
      final pref = rawList.length > 1 ? 'Caja CS-$n: ' : '';
      if (!esTextoObligatorioReValido(item['marca'])) {
        addMissing('${pref}Marca', 'caja_${n}_marca');
      }
      if (!esTextoObligatorioReValido(item['modelo'])) {
        addMissing('${pref}Modelo', 'caja_${n}_modelo');
      }
      if (!esTextoObligatorioReValido(_pickFirstMap(item, ['serie_id', 'serie', 'numero_serie', 'ns', 'id_equipo']))) {
        addMissing('${pref}Serie / ID', 'caja_${n}_serie_id');
      }
    }
    return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
  }

  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['marca']))) {
    addMissing('Marca', 'marca');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['modelo']))) {
    addMissing('Modelo', 'modelo');
  }
  if (!esTextoObligatorioReValido(_pickFirstMap(data, ['serie_id', 'serie', 'ns', 'numero_serie', 'id_equipo']))) {
    addMissing('Serie / ID', 'serie_id');
  }
  return ReValidationResult(faltantes: faltantes, missingKeys: missingKeys);
}
