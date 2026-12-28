// lib/utils/lote_format_helper.dart — Utilidad central de formato/agrupamiento para Lotes Mixtos y Folios 2027

String sanitizarFolioArchivo(String? folio) {
  final raw = (folio ?? '').trim();
  if (raw.isEmpty) return '';
  return raw
      .replaceAll('/', '_')
      .replaceAll(r'\', '_')
      .replaceAll(RegExp(r'[\\/:*?"<>|]'), '_');
}

const List<String> kDocPrefixOrder = <String>[
  'OS',
  'RMA',
  'RE',
  'LP',
  'LV',
  'OSOB',
  'OSOCC',
  'OSOI',
  'OSOCS',
];

final Map<String, int> _kPrefixRank = <String, int>{
  for (var i = 0; i < kDocPrefixOrder.length; i++) kDocPrefixOrder[i]: i,
};

const Map<String, String> kDefaultServiciosPorPrefijo = <String, String>{
  'OS': 'Servicio',
  'RMA': 'Entrega Refacciones',
  'RE': 'Revisión',
  'LP': 'Levantamiento de Proyecto',
  'LV': 'Levantamiento Metrológico',
  'OSOB': 'Observaciones',
  'OSOCC': 'Observaciones Celda',
  'OSOI': 'Revisión Indicadores',
  'OSOCS': 'Revisión Caja Sumadora',
};

class FolioParsed {
  final String prefix;
  final bool isEntrenamiento;
  final String year;
  final int num;
  final int? loteNum;
  final int? individualNum;
  final bool isDual;
  final String baseLote;
  final String raw;

  const FolioParsed({
    required this.prefix,
    required this.isEntrenamiento,
    required this.year,
    required this.num,
    this.loteNum,
    this.individualNum,
    this.isDual = false,
    this.baseLote = '',
    required this.raw,
  });
}

FolioParsed extraerPrefijoFolio(String? folio) {
  final raw = (folio ?? '').trim();
  if (raw.isEmpty) {
    return const FolioParsed(
      prefix: '',
      isEntrenamiento: false,
      year: '',
      num: 0,
      raw: '',
    );
  }
  final upper = raw.toUpperCase();
  var isEnt = false;
  var cleanBody = upper;
  if (cleanBody.startsWith('ENT-')) {
    isEnt = true;
    cleanBody = cleanBody.substring(4);
  }

  final mDual = RegExp(r'^([A-Z]+)-(\d{2})-(\d+)/(\d+)$').firstMatch(cleanBody);
  if (mDual != null) {
    final prefix = mDual.group(1)!;
    final year = mDual.group(2)!;
    final loteRaw = mDual.group(3)!;
    final indRaw = mDual.group(4)!;
    final loteVal = int.tryParse(loteRaw) ?? 0;
    final indVal = int.tryParse(indRaw) ?? 0;
    return FolioParsed(
      prefix: prefix,
      isEntrenamiento: isEnt,
      year: year,
      num: indVal,
      loteNum: loteVal,
      individualNum: indVal,
      isDual: true,
      baseLote: isEnt ? 'ENT-$prefix-$year-$loteRaw' : '$prefix-$year-$loteRaw',
      raw: raw,
    );
  }

  final parts = cleanBody.split('-');
  final prefix = parts.isNotEmpty ? parts.first.trim() : '';
  final year = parts.length >= 2 ? parts[1].trim() : '';
  int numVal = 0;
  if (parts.length >= 3) {
    final digits = RegExp(r'(\d+)').firstMatch(parts.last);
    if (digits != null) {
      numVal = int.tryParse(digits.group(1) ?? '0') ?? 0;
    }
  }
  return FolioParsed(
    prefix: prefix,
    isEntrenamiento: isEnt,
    year: year,
    num: numVal,
    loteNum: numVal,
    individualNum: numVal,
    isDual: false,
    raw: raw,
  );
}

List<T> ordenarFoliosLote<T>(
  List<T> items, {
  String Function(T item)? folioSelector,
  int? Function(T item)? ordenSelector,
}) {
  final indexed = items.asMap().entries.toList();
  indexed.sort((a, b) {
    final ordA = ordenSelector != null ? ordenSelector(a.value) : null;
    final ordB = ordenSelector != null ? ordenSelector(b.value) : null;
    if (ordA != null && ordB != null && ordA != ordB) {
      return ordA.compareTo(ordB);
    }
    if (ordA != null && ordB == null) return -1;
    if (ordA == null && ordB != null) return 1;

    String folioA;
    String folioB;
    if (folioSelector != null) {
      folioA = folioSelector(a.value);
      folioB = folioSelector(b.value);
    } else if (a.value is Map) {
      final mA = a.value as Map;
      final mB = b.value as Map;
      folioA = (mA['folio_os'] ?? mA['folio'] ?? mA['folio_rma'] ?? '').toString();
      folioB = (mB['folio_os'] ?? mB['folio'] ?? mB['folio_rma'] ?? '').toString();
    } else {
      folioA = a.value.toString();
      folioB = b.value.toString();
    }
    final pA = extraerPrefijoFolio(folioA);
    final pB = extraerPrefijoFolio(folioB);
    final rA = _kPrefixRank[pA.prefix] ?? 99;
    final rB = _kPrefixRank[pB.prefix] ?? 99;
    if (rA != rB) return rA.compareTo(rB);
    if (pA.year != pB.year) return pA.year.compareTo(pB.year);
    if (pA.isDual && pB.isDual) {
      final lc = (pA.loteNum ?? 0).compareTo(pB.loteNum ?? 0);
      if (lc != 0) return lc;
      final ic = (pA.individualNum ?? pA.num).compareTo(pB.individualNum ?? pB.num);
      if (ic != 0) return ic;
    }
    if (pA.num != pB.num) return pA.num.compareTo(pB.num);
    return a.key.compareTo(b.key);
  });
  return indexed.map((e) => e.value).toList();
}

String? _formatearMismoLoteDual(List<String> foliosGrupo) {
  if (foliosGrupo.length < 2) return null;
  final parsed = foliosGrupo.map(extraerPrefijoFolio).toList();
  if (parsed.any((p) => !p.isDual || p.baseLote.isEmpty)) return null;
  final base = parsed.first.baseLote;
  if (parsed.any((p) => p.baseLote != base)) return null;
  var minInd = parsed.first.individualNum ?? parsed.first.num;
  var maxInd = minInd;
  for (final p in parsed.skip(1)) {
    final v = p.individualNum ?? p.num;
    if (v < minInd) minInd = v;
    if (v > maxInd) maxInd = v;
  }
  return '$base/${minInd.toString().padLeft(2, '0')}-${maxInd.toString().padLeft(2, '0')}';
}

String _joinConPrefixSeguro(List<String> foliosGrupo) {
  if (foliosGrupo.isEmpty) return '';
  if (foliosGrupo.length == 1) return foliosGrupo.first;
  final dualCompact = _formatearMismoLoteDual(foliosGrupo);
  if (dualCompact != null) return dualCompact;
  if (foliosGrupo.length == 2) return '${foliosGrupo.first} + ${foliosGrupo.last}';
  return '${foliosGrupo.first} al ${foliosGrupo.last}';
}

String _truncarRangoSeguro(String text, {int maxLen = 100}) {
  final clean = text.trim();
  if (clean.length <= maxLen) return clean;
  return '${clean.substring(0, maxLen - 3).trimRight()}...';
}

class LoteResumen {
  final bool esLoteMixto;
  final int total;
  final List<String> foliosOrdenados;
  final Map<String, List<String>> gruposPorPrefijo;
  final String foliosResumen;
  final String etiquetaLote;
  final String rangoLote;
  final String desgloseTipos;
  final String servicioResumen;

  const LoteResumen({
    required this.esLoteMixto,
    required this.total,
    required this.foliosOrdenados,
    required this.gruposPorPrefijo,
    required this.foliosResumen,
    required this.etiquetaLote,
    required this.rangoLote,
    required this.desgloseTipos,
    required this.servicioResumen,
  });
}

class LoteFormatHelper {
  static LoteResumen formatearResumenLote(
    List<String> folios, {
    List<String>? servicios,
    String modalidad = '',
  }) {
    final cleanFolios = <String>[];
    final seen = <String>{};
    for (final raw in folios) {
      final f = raw.trim();
      if (f.isNotEmpty && !seen.contains(f.toUpperCase())) {
        seen.add(f.toUpperCase());
        cleanFolios.add(f);
      }
    }
    if (cleanFolios.isEmpty) {
      return const LoteResumen(
        esLoteMixto: false,
        total: 0,
        foliosOrdenados: [],
        gruposPorPrefijo: {},
        foliosResumen: '',
        etiquetaLote: '',
        rangoLote: '',
        desgloseTipos: '',
        servicioResumen: '',
      );
    }

    final foliosSorted = ordenarFoliosLote<String>(cleanFolios, folioSelector: (f) => f);
    final grupos = <String, List<String>>{};
    for (final f in foliosSorted) {
      final pref = extraerPrefijoFolio(f).prefix;
      final key = pref.isNotEmpty ? pref : 'OTRO';
      grupos.putIfAbsent(key, () => <String>[]).add(f);
    }

    final orderedPrefixes = grupos.keys.toList()
      ..sort((a, b) => (_kPrefixRank[a] ?? 99).compareTo(_kPrefixRank[b] ?? 99));

    final esMixto = orderedPrefixes.length > 1;
    final total = foliosSorted.length;

    String foliosResumen;
    String etiqueta;
    if (esMixto) {
      final segs = <String>[];
      for (final pref in orderedPrefixes) {
        segs.add(_joinConPrefixSeguro(grupos[pref]!));
      }
      if (segs.length <= 3) {
        foliosResumen = segs.join(' + ');
      } else {
        foliosResumen = '${segs.take(2).join(' + ')} +${segs.length - 2} tipos';
      }
      etiqueta = 'LOTE MIXTO · $foliosResumen';
    } else if (total == 1) {
      foliosResumen = foliosSorted.first;
      etiqueta = foliosResumen;
    } else {
      final dualCompact = _formatearMismoLoteDual(foliosSorted);
      foliosResumen = dualCompact ?? '${foliosSorted.first} al ${foliosSorted.last}';
      etiqueta = 'LOTE $foliosResumen';
    }

    final desglose = orderedPrefixes.map((p) => '${grupos[p]!.length} $p').join(' · ');

    String servicioResumen = '';
    if (esMixto) {
      servicioResumen = 'Lote Mixto ($desglose)';
    } else if (servicios != null && servicios.isNotEmpty) {
      final cleanSrvs = <String>[];
      for (final s in servicios) {
        final t = s.trim();
        if (t.isNotEmpty && !cleanSrvs.contains(t)) cleanSrvs.add(t);
      }
      servicioResumen = cleanSrvs.isNotEmpty
          ? cleanSrvs.first
          : (kDefaultServiciosPorPrefijo[orderedPrefixes.first] ?? 'Servicio');
    } else {
      servicioResumen = kDefaultServiciosPorPrefijo[orderedPrefixes.first] ?? 'Servicio';
    }

    final modClean = modalidad.trim().toLowerCase();
    final modSuffix = modClean.contains('hibrid') || modClean.contains('híbrid')
        ? ' (Híbrido)'
        : (modClean.contains('fisic') || modClean.contains('físic') ? ' (Físico)' : '');

    return LoteResumen(
      esLoteMixto: esMixto,
      total: total,
      foliosOrdenados: foliosSorted,
      gruposPorPrefijo: {for (final k in orderedPrefixes) k: grupos[k]!},
      foliosResumen: foliosResumen,
      etiquetaLote: '$etiqueta$modSuffix',
      rangoLote: _truncarRangoSeguro(esMixto ? 'LOTE MIXTO · $foliosResumen' : foliosResumen),
      desgloseTipos: desglose,
      servicioResumen: servicioResumen,
    );
  }
}
