// lib/utils/metrologia_max_prima.dart — Cargas objetivo NOM-010 y leyenda automática Max'
import 'dart:math' as math;

final RegExp leyendaMaxPrimaRegex = RegExp(
  r'Se\s+realiza\s+prueba\s+de\s+[^\r\n]*?\s+en\s+com[uú]n\s+acuerdo\s+con\s+el\s+cliente\.?',
  caseSensitive: false,
);

double? _toDouble(dynamic val) {
  if (val == null) return null;
  if (val is num) {
    final d = val.toDouble();
    return d.isNaN ? null : d;
  }
  final s = val.toString().trim().replaceAll(',', '.').replaceAll(' ', '');
  if (s.isEmpty || s == '-') return null;
  final direct = double.tryParse(s);
  if (direct != null) return direct;
  final m = RegExp(r'-?\d+(?:\.\d+)?').firstMatch(s);
  return m != null ? double.tryParse(m.group(0)!) : null;
}

double _pasoPracticoCarga(double capacidadMaxima, {double? d}) {
  double baseStep;
  if (capacidadMaxima >= 200.0) {
    baseStep = 10.0;
  } else if (capacidadMaxima >= 50.0) {
    baseStep = 5.0;
  } else if (capacidadMaxima >= 10.0) {
    baseStep = 1.0;
  } else if (d != null && d > 0) {
    baseStep = d;
  } else {
    baseStep = 0.1;
  }
  if (d != null && d > baseStep) {
    return d;
  }
  return baseStep;
}

double _round6(double v) => (v * 1000000).round() / 1000000.0;

double _ceilToStep(double rawVal, double step, double capMax) {
  if (step <= 0) {
    final r = _round6(rawVal);
    return r > capMax ? _round6(capMax) : r;
  }
  final q = ((rawVal / step) - 1e-9).ceil();
  final res = _round6(q * step);
  if (res > capMax) return _round6(capMax);
  return res;
}

/// Sugiere carga práctica mínima (>= 50% Máx) para Repetibilidad (ej. 1000 -> 500).
double? sugerirCargaRepetibilidad(double? capacidadMaxima, {double? d}) {
  if (capacidadMaxima == null || capacidadMaxima <= 0) return null;
  final dEff = (d != null && d > 0) ? d : null;
  final step = _pasoPracticoCarga(capacidadMaxima, d: dEff);
  return _ceilToStep(capacidadMaxima * 0.5, step, capacidadMaxima);
}

/// Sugiere carga práctica redondeada hacia arriba (>= 1/3 Máx) para Excentricidad (ej. 1000 -> 340).
double? sugerirCargaExcentricidad(double? capacidadMaxima, {double? d}) {
  if (capacidadMaxima == null || capacidadMaxima <= 0) return null;
  final dEff = (d != null && d > 0) ? d : null;
  final step = _pasoPracticoCarga(capacidadMaxima, d: dEff);
  return _ceilToStep(capacidadMaxima / 3.0, step, capacidadMaxima);
}

String _formatNumeroSinCeros(double valor) {
  String numTxt;
  if ((valor - valor.roundToDouble()).abs() < 1e-6) {
    numTxt = valor.round().toString();
  } else {
    numTxt = valor.toStringAsFixed(6).replaceFirst(RegExp(r'0+$'), '').replaceFirst(RegExp(r'\.$'), '');
    if (numTxt == '-0') numTxt = '0';
  }
  return numTxt;
}

/// Formatea un valor numérico para leyenda sin ceros decimales innecesarios (`400 kg` o `12.5 kg`).
String formatearCargaLeyenda(double valor, {String unidad = 'kg'}) {
  final u = unidad.trim().isEmpty ? 'kg' : unidad.trim();
  final numTxt = _formatNumeroSinCeros(valor);
  return '$numTxt $u'.trim();
}

/// Formatea carga sugerida para etiquetas informativas de UI (separador miles por espacio).
String formatearCargaObjetivoHint(double? valor, {String unidad = 'kg'}) {
  if (valor == null || valor <= 0) return '-';
  final base = _formatNumeroSinCeros(valor);
  final parts = base.split('.');
  final entFormatted = parts[0].replaceAllMapped(
    RegExp(r'(\d{1,3})(?=(\d{3})+(?!\d))'),
    (m) => '${m[1]} ',
  );
  final numStr = parts.length > 1 ? '$entFormatted.${parts[1]}' : entFormatted;
  final u = unidad.trim().isEmpty ? 'kg' : unidad.trim();
  return '$numStr $u';
}

double? _extraerCargaSubprueba(List<Map<String, dynamic>>? filas) {
  if (filas == null || filas.isEmpty) return null;
  double? maxVal;
  for (final row in filas) {
    for (final k in const ['carga', 'carga_conocida', 'valor', 'valor_kg', 'carga_kg']) {
      final cand = _toDouble(row[k]);
      if (cand != null && cand > 0) {
        maxVal = maxVal == null ? cand : math.max(maxVal, cand);
        break;
      }
    }
  }
  return maxVal;
}

double? _extraerCargaMaxLinealidad(
  List<Map<String, dynamic>>? filas, {
  bool aplicaCargasSustitucion = false,
}) {
  if (filas == null || filas.isEmpty) return null;
  double? maxVal;
  for (final row in filas) {
    final esSust = aplicaCargasSustitucion || row['es_sustitucion'] == true;
    double? val;
    if (esSust || row['agua_pesas'] != null || (row['agua'] != null && row['pesas'] != null)) {
      final ap = _toDouble(row['agua_pesas']);
      if (ap != null && ap > 0) {
        val = ap;
      } else {
        final agua = _toDouble(row['agua']);
        final pesas = _toDouble(row['pesas']);
        if (agua != null && pesas != null && (agua + pesas) > 0) {
          val = _round6(agua + pesas);
        }
      }
    }
    if (val == null) {
      for (final k in const ['carga_conocida', 'valor_nominal', 'carga', 'valor', 'nominal', 'pesas']) {
        final cand = _toDouble(row[k]);
        if (cand != null && cand > 0) {
          val = cand;
          break;
        }
      }
    }
    if (val != null && val > 0) {
      maxVal = maxVal == null ? val : math.max(maxVal, val);
    }
  }
  return maxVal;
}

/// Genera la leyenda automática editable de carga reducida (`Max'`) con apóstrofo ASCII simple.
String generarLeyendaMaxPrima({
  required double? capacidadMaxima,
  String unidad = 'kg',
  double? d,
  List<Map<String, dynamic>>? repetibilidad,
  List<Map<String, dynamic>>? excentricidad,
  List<Map<String, dynamic>>? linealidad,
  double? cargaRepetibilidad,
  double? cargaExcentricidad,
  double? cargaMaxLinealidad,
  bool aplicaExcentricidad = true,
  bool aplicaCargasSustitucion = false,
}) {
  if (capacidadMaxima == null || capacidadMaxima <= 0) return '';
  final u = unidad.trim().isEmpty ? 'kg' : unidad.trim();
  final _ = d;

  final cRep = cargaRepetibilidad ?? _extraerCargaSubprueba(repetibilidad);
  final cExc = aplicaExcentricidad
      ? (cargaExcentricidad ?? _extraerCargaSubprueba(excentricidad))
      : null;
  final cLin = cargaMaxLinealidad ??
      _extraerCargaMaxLinealidad(
        linealidad,
        aplicaCargasSustitucion: aplicaCargasSustitucion,
      );

  final List<({String nombre, double valor, String texto})> reducidas = [];
  if (cRep != null && cRep > 0 && cRep < (capacidadMaxima * 0.5) - 1e-6) {
    reducidas.add((
      nombre: 'Repetibilidad',
      valor: cRep,
      texto: formatearCargaLeyenda(cRep, unidad: u),
    ));
  }
  if (aplicaExcentricidad && cExc != null && cExc > 0 && cExc < (capacidadMaxima / 3.0) - 1e-6) {
    reducidas.add((
      nombre: 'Excentricidad',
      valor: cExc,
      texto: formatearCargaLeyenda(cExc, unidad: u),
    ));
  }
  if (cLin != null && cLin > 0 && cLin < capacidadMaxima - 1e-6) {
    reducidas.add((
      nombre: 'Linealidad',
      valor: cLin,
      texto: formatearCargaLeyenda(cLin, unidad: u),
    ));
  }

  if (reducidas.isEmpty) return '';

  if (reducidas.length == 1) {
    final r = reducidas.first;
    return "Se realiza prueba de ${r.nombre} con Max' = ${r.texto} en común acuerdo con el cliente.";
  }

  final mismoValor = reducidas.skip(1).every((r) => (r.valor - reducidas.first.valor).abs() <= 1e-6);
  if (mismoValor) {
    final nombres = reducidas.map((r) => r.nombre).toList();
    final listaPruebas = nombres.length == 2
        ? '${nombres[0]} y ${nombres[1]}'
        : '${nombres.sublist(0, nombres.length - 1).join(', ')} y ${nombres.last}';
    return "Se realiza prueba de $listaPruebas con Max' = ${reducidas.first.texto} en común acuerdo con el cliente.";
  }

  final partes = reducidas.map((r) => "${r.nombre} con Max' = ${r.texto}").toList();
  final cuerpo = partes.length == 2
      ? '${partes[0]} y ${partes[1]}'
      : '${partes.sublist(0, partes.length - 1).join(', ')} y ${partes.last}';
  return 'Se realiza prueba de $cuerpo en común acuerdo con el cliente.';
}

/// Fusiona de manera no destructiva la leyenda `Max'` en Observaciones sin duplicar ni borrar notas previas.
String actualizarObservacionesConMaxPrima({
  required String textoActual,
  required String leyendaAnterior,
  required String leyendaNueva,
  bool editadoManualmente = false,
}) {
  final actual = textoActual.replaceAll('\r\n', '\n');
  if (editadoManualmente) return actual;

  final prev = leyendaAnterior.trim();
  final nueva = leyendaNueva.trim();
  final lineasOrig = actual.isEmpty ? <String>[] : actual.split('\n');
  final nuevasLineas = <String>[];
  bool reemplazoHecho = false;

  for (final linea in lineasOrig) {
    final esPrev = prev.isNotEmpty && linea.contains(prev);
    final esRegex = leyendaMaxPrimaRegex.hasMatch(linea);
    if (esPrev || esRegex) {
      var limpia = linea;
      if (prev.isNotEmpty && limpia.contains(prev)) {
        limpia = limpia.replaceAll(prev, '');
      }
      limpia = limpia.replaceAll(leyendaMaxPrimaRegex, '').trim();
      if (limpia.isNotEmpty) {
        nuevasLineas.add(limpia);
      }
      if (!reemplazoHecho) {
        if (nueva.isNotEmpty) {
          nuevasLineas.add(nueva);
        }
        reemplazoHecho = true;
      }
    } else {
      nuevasLineas.add(linea);
    }
  }

  if (!reemplazoHecho && nueva.isNotEmpty) {
    while (nuevasLineas.isNotEmpty && nuevasLineas.last.trim().isEmpty) {
      nuevasLineas.removeLast();
    }
    nuevasLineas.add(nueva);
  }

  while (nuevasLineas.isNotEmpty && nuevasLineas.last.trim().isEmpty) {
    nuevasLineas.removeLast();
  }
  while (nuevasLineas.isNotEmpty && nuevasLineas.first.trim().isEmpty) {
    nuevasLineas.removeAt(0);
  }

  return nuevasLineas.join('\n');
}
