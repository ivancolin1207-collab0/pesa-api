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
  return copy;
}
