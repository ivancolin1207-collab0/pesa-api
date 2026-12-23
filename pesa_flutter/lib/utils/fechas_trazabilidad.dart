/// Utilidades de trazabilidad entre creación de formato (`creado_formato_at`)
/// y realización/firma en tablet (`firmado_at`) para Servicios PESA v4.3.10+173.
library;

const List<String> _mesesEsCortos = <String>[
  'ene',
  'feb',
  'mar',
  'abr',
  'may',
  'jun',
  'jul',
  'ago',
  'sep',
  'oct',
  'nov',
  'dic',
];

String _two(int v) => v.toString().padLeft(2, '0');

/// Captura la marca local del dispositivo en ISO-8601 con desplazamiento explícito,
/// ej. `2026-12-07T11:05:23-06:00`, ideal para enviarse al backend sin ambigüedad de zona horaria.
String capturarFirmadoAtIsoLocal([DateTime? now]) {
  final dt = (now ?? DateTime.now()).toLocal();
  final offset = dt.timeZoneOffset;
  final sign = offset.isNegative ? '-' : '+';
  final absMin = offset.inMinutes.abs();
  final offH = _two(absMin ~/ 60);
  final offM = _two(absMin % 60);
  return '${dt.year.toString().padLeft(4, '0')}-${_two(dt.month)}-${_two(dt.day)}'
      'T${_two(dt.hour)}:${_two(dt.minute)}:${_two(dt.second)}$sign$offH:$offM';
}

DateTime? _parseFechaIsoFlexible(String? raw) {
  final s = (raw ?? '').trim();
  if (s.isEmpty) return null;
  final mDate = RegExp(r'^(\d{4})-(\d{2})-(\d{2})$').firstMatch(s);
  if (mDate != null) {
    final y = int.tryParse(mDate.group(1)!);
    final mo = int.tryParse(mDate.group(2)!);
    final d = int.tryParse(mDate.group(3)!);
    if (y != null && mo != null && d != null) {
      return DateTime(y, mo, d);
    }
  }
  final parsed = DateTime.tryParse(s);
  if (parsed != null) {
    return parsed.isUtc ? parsed.toLocal() : parsed;
  }
  final norm = s.contains(' ') && !s.contains('T') ? s.replaceFirst(' ', 'T') : s;
  final parsedNorm = DateTime.tryParse(norm);
  if (parsedNorm != null) {
    return parsedNorm.isUtc ? parsedNorm.toLocal() : parsedNorm;
  }
  return null;
}

/// Convierte cualquier fecha/timestamp ISO (`2026-12-06T18:15:00-06:00` o `2026-12-06`) -> `06-dic`.
String formatearFechaCortaEs(String? raw) {
  final dt = _parseFechaIsoFlexible(raw);
  if (dt == null) return (raw ?? '').trim().isEmpty ? '—' : raw!.trim();
  final mes = _mesesEsCortos[(dt.month - 1).clamp(0, 11)];
  return '${_two(dt.day)}-$mes';
}

/// Convierte cualquier timestamp ISO (`2026-12-07 11:05` / `2026-12-07T11:05:00-06:00`) -> `07-dic 11:05`.
/// Si la entrada solo trae fecha sin hora (`2026-12-06`), devuelve `06-dic`.
String formatearFechaHoraCortaEs(String? raw) {
  final s = (raw ?? '').trim();
  if (s.isEmpty) return '—';
  final dt = _parseFechaIsoFlexible(s);
  if (dt == null) return s;
  final fecha = '${_two(dt.day)}-${_mesesEsCortos[(dt.month - 1).clamp(0, 11)]}';
  final tieneHora = s.contains(':') || (dt.hour != 0 || dt.minute != 0);
  if (!tieneHora) return fecha;
  return '$fecha ${_two(dt.hour)}:${_two(dt.minute)}';
}

/// Devuelve copia del payload de cierre/firma garantizando `'firmado_at'`
/// y dejando `'creado_formato_at'` intacto (nunca se sobrescribe desde tablet).
Map<String, dynamic> construirPayloadConFirmadoAt(
  Map<String, dynamic> base, {
  String? firmadoAt,
}) {
  final copy = Map<String, dynamic>.from(base);
  final ts = (firmadoAt ?? '').trim().isNotEmpty
      ? firmadoAt!.trim()
      : capturarFirmadoAtIsoLocal();
  copy['firmado_at'] = ts;
  copy['fecha_conclusion'] ??= ts;
  return copy;
}

/// Normaliza cualquier fecha/timestamp a `YYYY-MM-DD`, o cadena vacía si no es válida.
String normalizarFechaIso(dynamic raw) {
  final s = (raw ?? '').toString().trim();
  if (s.isEmpty) return '';
  final low = s.toLowerCase();
  if (low == 'null' || low == 'none') return '';
  final mIso = RegExp(r'^(\d{4}-\d{2}-\d{2})').firstMatch(s);
  if (mIso != null) return mIso.group(1)!;
  final mDmy = RegExp(r'^(\d{2})[/\-](\d{2})[/\-](\d{4})$').firstMatch(s);
  if (mDmy != null) return '${mDmy.group(3)}-${mDmy.group(2)}-${mDmy.group(1)}';
  final dt = _parseFechaIsoFlexible(s);
  if (dt == null) return '';
  return '${dt.year.toString().padLeft(4, '0')}-${_two(dt.month)}-${_two(dt.day)}';
}

/// True solo si la fila tiene al menos una lectura real capturada (NO meras filas de carga pre-pobladas).
bool tieneLecturaRealEnMapa(Map<String, dynamic> row) {
  const readingKeys = <String>[
    'lectura_inicial',
    'lectura_final',
    'indicacion',
    'lectura',
    'regreso',
    'regreso_kg',
  ];
  for (final k in readingKeys) {
    final v = row[k];
    if (v == null) continue;
    final s = v.toString().trim();
    if (s.isNotEmpty && s.toLowerCase() != 'null') {
      return true;
    }
  }
  return false;
}

bool tieneAlgunaLecturaReal(List<dynamic>? rows) {
  if (rows == null || rows.isEmpty) return false;
  for (final item in rows) {
    if (item is Map) {
      if (tieneLecturaRealEnMapa(Map<String, dynamic>.from(item))) {
        return true;
      }
    }
  }
  return false;
}

/// Resuelve `fecha_servicio` preservando cualquier fecha ya capturada o fijada por el usuario/servidor.
String resolverFechaServicioPreservada(
  Map<String, dynamic>? row, {
  String? fallback,
}) {
  if (row != null) {
    final fs = normalizarFechaIso(row['fecha_servicio']);
    if (fs.isNotEmpty) return fs;
    final orig = (row['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
    final f = normalizarFechaIso(row['fecha']);
    if (f.isNotEmpty && (orig == 'AJUSTE_ADMIN' || orig == 'CAPTURA' || orig == 'PENDIENTE_FIRMA')) {
      return f;
    }
    if (f.isNotEmpty &&
        (normalizarFechaIso(row['fecha_conclusion']).isNotEmpty ||
            normalizarFechaIso(row['firmado_at']).isNotEmpty)) {
      return f;
    }
  }
  final fb = normalizarFechaIso(fallback);
  if (fb.isNotEmpty) return fb;
  final fRow = row != null ? normalizarFechaIso(row['fecha']) : '';
  if (fRow.isNotEmpty) return fRow;
  final now = DateTime.now();
  return '${now.year.toString().padLeft(4, '0')}-${_two(now.month)}-${_two(now.day)}';
}

String resolverFechaConclusionRaw(Map<String, dynamic>? data) {
  if (data == null) return '';
  for (final k in const ['fecha_conclusion', 'firmado_at', 'fecha_cierre']) {
    final s = (data[k] ?? '').toString().trim();
    if (s.isNotEmpty && s.toLowerCase() != 'null' && s.toLowerCase() != 'none') {
      return s;
    }
  }
  return '';
}

String _formatearFechaDmy(String iso) {
  final clean = normalizarFechaIso(iso);
  if (clean.length < 10) return clean;
  final p = clean.split('-');
  if (p.length != 3) return clean;
  return '${p[2]} / ${p[1]} / ${p[0]}';
}

String _formatearTimestampConclusion(String raw) {
  final cleanRaw = raw.trim();
  if (!cleanRaw.endsWith('Z') && !cleanRaw.endsWith('z')) {
    final mWall = RegExp(r'^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})').firstMatch(cleanRaw);
    if (mWall != null) {
      return '${mWall.group(1)} ${mWall.group(2)}';
    }
  }
  final dt = _parseFechaIsoFlexible(cleanRaw);
  if (dt == null) return normalizarFechaIso(cleanRaw);
  final dateIso = '${dt.year.toString().padLeft(4, '0')}-${_two(dt.month)}-${_two(dt.day)}';
  final hasTime = cleanRaw.contains(':') || dt.hour != 0 || dt.minute != 0;
  return hasTime ? '$dateIso ${_two(dt.hour)}:${_two(dt.minute)}' : dateIso;
}

/// Resuelve Doble Fecha Metrológica para TODOS los PDFs en Dart (`pdf_service`, `rma_pdf_service`, `osoi`, `osocs`).
Map<String, String> resolverDobleFechaPdf(
  Map<String, dynamic> data, {
  bool modoPreviewSinFirma = false,
}) {
  final hoy = normalizarFechaIso(DateTime.now().toIso8601String());
  String servIso = normalizarFechaIso(data['fecha_servicio']);
  if (servIso.isEmpty) servIso = normalizarFechaIso(data['fecha']);
  if (servIso.isEmpty) servIso = hoy;
  final servDmy = _formatearFechaDmy(servIso);

  final estUp = (data['estatus'] ?? data['estado'] ?? '').toString().trim().toUpperCase();
  final bool hasCliSig = (data['firma_cliente'] ?? '').toString().trim().length > 20 ||
      (data['firma_cliente_b64'] ?? '').toString().trim().length > 20 ||
      (data['firma_receptor_b64'] ?? '').toString().trim().length > 20;
  final bool isPreview = modoPreviewSinFirma ||
      data['modo_preview_sin_firma'] == true ||
      estUp == 'PENDIENTE_FIRMA' ||
      estUp == 'PENDIENTE DE FIRMA';

  String concRaw = '';
  if (!isPreview) {
    concRaw = resolverFechaConclusionRaw(data);
    if (concRaw.isEmpty && hasCliSig) {
      concRaw = capturarFirmadoAtIsoLocal();
    }
  }

  final concIso = concRaw.isNotEmpty ? normalizarFechaIso(concRaw) : '';
  if (!isPreview && concIso.isNotEmpty) {
    final stampTs = _formatearTimestampConclusion(concRaw);
    return <String, String>{
      'servicioIso': servIso,
      'servicioDmy': servDmy,
      'conclusionIso': concIso,
      'conclusionDmy': _formatearFechaDmy(concIso),
      'conclusionStamp': 'Firmado el $stampTs',
      'signed': 'true',
    };
  }

  return <String, String>{
    'servicioIso': servIso,
    'servicioDmy': servDmy,
    'conclusionIso': 'Pendiente de firma',
    'conclusionDmy': 'Pendiente de firma',
    'conclusionStamp': '',
    'signed': 'false',
  };
}
