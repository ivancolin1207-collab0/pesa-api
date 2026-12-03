// lib/models/mi_calidad_models.dart
// Modelos y helpers puros de "Mi Calidad y Observaciones" (v4.3.8+171)

class MiCalidadResumen {
  final int totalAuditados;
  final int bien;
  final int conFallas;
  final double porcentajeCalidad;
  final int noLeidasFallas;
  final int noLeidasTotal;

  const MiCalidadResumen({
    required this.totalAuditados,
    required this.bien,
    required this.conFallas,
    required this.porcentajeCalidad,
    required this.noLeidasFallas,
    required this.noLeidasTotal,
  });

  static const MiCalidadResumen empty = MiCalidadResumen(
    totalAuditados: 0,
    bien: 0,
    conFallas: 0,
    porcentajeCalidad: 0.0,
    noLeidasFallas: 0,
    noLeidasTotal: 0,
  );

  factory MiCalidadResumen.fromJson(Map<String, dynamic> json) {
    int toInt(dynamic v) => int.tryParse('${v ?? 0}') ?? 0;
    double toDouble(dynamic v) => double.tryParse('${v ?? 0.0}') ?? 0.0;
    return MiCalidadResumen(
      totalAuditados: toInt(json['total_auditados']),
      bien: toInt(json['bien']),
      conFallas: toInt(json['con_fallas']),
      porcentajeCalidad: toDouble(json['porcentaje_calidad']),
      noLeidasFallas: toInt(json['no_leidas_fallas']),
      noLeidasTotal: toInt(json['no_leidas_total']),
    );
  }

  Map<String, dynamic> toJson() => {
        'total_auditados': totalAuditados,
        'bien': bien,
        'con_fallas': conFallas,
        'porcentaje_calidad': porcentajeCalidad,
        'no_leidas_fallas': noLeidasFallas,
        'no_leidas_total': noLeidasTotal,
      };
}

class MiCalidadObservacion {
  final int id;
  final String origen;
  final String folio;
  final String tipoDocumento;
  final String clienteNombre;
  final String fechaDocumento;
  final String estatusAuditoria; // 'BIEN' | 'CON_FALLAS'
  final String observacionesFalla;
  final String auditadoPor;
  final String? auditadoAt;
  final bool leidoTecnico;
  final String? leidoTecnicoAt;
  final bool pendingEnterado;

  const MiCalidadObservacion({
    required this.id,
    required this.origen,
    required this.folio,
    required this.tipoDocumento,
    required this.clienteNombre,
    required this.fechaDocumento,
    required this.estatusAuditoria,
    required this.observacionesFalla,
    required this.auditadoPor,
    this.auditadoAt,
    required this.leidoTecnico,
    this.leidoTecnicoAt,
    this.pendingEnterado = false,
  });

  bool get isConFallas => estatusAuditoria.trim().toUpperCase() == 'CON_FALLAS';
  bool get isBien => estatusAuditoria.trim().toUpperCase() == 'BIEN';

  factory MiCalidadObservacion.fromJson(Map<String, dynamic> json) {
    bool toBool(dynamic v) {
      if (v is bool) return v;
      if (v is num) return v != 0;
      final s = '${v ?? ''}'.trim().toLowerCase();
      return s == 'true' || s == '1' || s == 't' || s == 'yes';
    }

    return MiCalidadObservacion(
      id: int.tryParse('${json['id'] ?? 0}') ?? 0,
      origen: '${json['origen'] ?? 'ORDEN'}'.trim().toUpperCase(),
      folio: '${json['folio'] ?? ''}'.trim(),
      tipoDocumento: '${json['tipo_documento'] ?? 'OS'}'.trim().toUpperCase(),
      clienteNombre: '${json['cliente_nombre'] ?? ''}'.trim(),
      fechaDocumento: '${json['fecha_documento'] ?? ''}'.trim(),
      estatusAuditoria: '${json['estatus_auditoria'] ?? 'BIEN'}'.trim().toUpperCase(),
      observacionesFalla: '${json['observaciones_falla'] ?? ''}'.trim(),
      auditadoPor: '${json['auditado_por'] ?? 'Administrador'}'.trim(),
      auditadoAt: json['auditado_at']?.toString(),
      leidoTecnico: toBool(json['leido_tecnico']),
      leidoTecnicoAt: json['leido_tecnico_at']?.toString(),
      pendingEnterado: toBool(json['pending_enterado']),
    );
  }

  Map<String, dynamic> toDbMap() => {
        'id': id,
        'origen': origen,
        'folio': folio,
        'tipo_documento': tipoDocumento,
        'cliente_nombre': clienteNombre,
        'fecha_documento': fechaDocumento,
        'estatus_auditoria': estatusAuditoria,
        'observaciones_falla': observacionesFalla,
        'auditado_por': auditadoPor,
        'auditado_at': auditadoAt ?? '',
        'leido_tecnico': leidoTecnico ? 1 : 0,
        'leido_tecnico_at': leidoTecnicoAt ?? '',
        'pending_enterado': pendingEnterado ? 1 : 0,
      };

  factory MiCalidadObservacion.fromDbMap(Map<String, dynamic> map) {
    final aAt = '${map['auditado_at'] ?? ''}'.trim();
    final lAt = '${map['leido_tecnico_at'] ?? ''}'.trim();
    return MiCalidadObservacion(
      id: int.tryParse('${map['id'] ?? 0}') ?? 0,
      origen: '${map['origen'] ?? 'ORDEN'}'.trim().toUpperCase(),
      folio: '${map['folio'] ?? ''}'.trim(),
      tipoDocumento: '${map['tipo_documento'] ?? 'OS'}'.trim().toUpperCase(),
      clienteNombre: '${map['cliente_nombre'] ?? ''}'.trim(),
      fechaDocumento: '${map['fecha_documento'] ?? ''}'.trim(),
      estatusAuditoria: '${map['estatus_auditoria'] ?? 'BIEN'}'.trim().toUpperCase(),
      observacionesFalla: '${map['observaciones_falla'] ?? ''}'.trim(),
      auditadoPor: '${map['auditado_por'] ?? 'Administrador'}'.trim(),
      auditadoAt: aAt.isNotEmpty ? aAt : null,
      leidoTecnico: (int.tryParse('${map['leido_tecnico'] ?? 0}') ?? 0) != 0,
      leidoTecnicoAt: lAt.isNotEmpty ? lAt : null,
      pendingEnterado: (int.tryParse('${map['pending_enterado'] ?? 0}') ?? 0) != 0,
    );
  }

  MiCalidadObservacion copyWith({
    bool? leidoTecnico,
    String? leidoTecnicoAt,
    bool? pendingEnterado,
  }) {
    return MiCalidadObservacion(
      id: id,
      origen: origen,
      folio: folio,
      tipoDocumento: tipoDocumento,
      clienteNombre: clienteNombre,
      fechaDocumento: fechaDocumento,
      estatusAuditoria: estatusAuditoria,
      observacionesFalla: observacionesFalla,
      auditadoPor: auditadoPor,
      auditadoAt: auditadoAt,
      leidoTecnico: leidoTecnico ?? this.leidoTecnico,
      leidoTecnicoAt: leidoTecnicoAt ?? this.leidoTecnicoAt,
      pendingEnterado: pendingEnterado ?? this.pendingEnterado,
    );
  }
}

MiCalidadResumen recalcularResumenLocal(List<MiCalidadObservacion> items) {
  int bien = 0;
  int conFallas = 0;
  int noLeidasFallas = 0;
  int noLeidasTotal = 0;

  for (final item in items) {
    if (item.isBien) {
      bien++;
    } else if (item.isConFallas) {
      conFallas++;
      if (!item.leidoTecnico) noLeidasFallas++;
    }
    if (!item.leidoTecnico) noLeidasTotal++;
  }
  final total = bien + conFallas;
  final pct = total > 0 ? double.parse(((bien / total) * 100.0).toStringAsFixed(1)) : 0.0;
  return MiCalidadResumen(
    totalAuditados: total,
    bien: bien,
    conFallas: conFallas,
    porcentajeCalidad: pct,
    noLeidasFallas: noLeidasFallas,
    noLeidasTotal: noLeidasTotal,
  );
}

List<MiCalidadObservacion> filtrarObservacionesCalidad(
  List<MiCalidadObservacion> items,
  String filtro,
) {
  final f = filtro.trim().toUpperCase();
  return items.where((o) {
    if (f == 'CON_FALLAS') return o.isConFallas;
    if (f == 'NO_LEIDAS') return !o.leidoTecnico;
    if (f == 'BIEN') return o.isBien;
    return true;
  }).toList();
}
