// lib/widgets/equipo_expediente_widgets.dart
// Expediente Maestro de Básculas y Celdas por Cliente (v4.2.0):
// - EquipoExpedienteBanner: banner monocromático Apple con datos de celdas y última revisión
// - showEquipoHistorialSheet: historial cronológico + ficha técnica completa (responsive Z Fold8 Cover & Unfolded)
// - showSelectorBasculasSheet: selector individual o múltiple de básculas registradas del cliente

import 'package:flutter/material.dart';
import '../services/local_db_service.dart';
import '../theme/pesa_theme.dart';

class EquipoExpedienteBanner extends StatelessWidget {
  final Map<String, dynamic> equipo;
  final VoidCallback onVerHistorial;

  const EquipoExpedienteBanner({
    super.key,
    required this.equipo,
    required this.onVerHistorial,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final celdas = LocalDbService.formatearResumenCeldas(equipo);
    final ultRevFecha = (equipo['ultima_revision_fecha'] ?? '').toString().trim();
    final ultRevTec = (equipo['ultima_revision_tecnico'] ?? '').toString().trim();
    final ultFolio = (equipo['ultimo_folio'] ?? '').toString().trim();

    final parts = <String>['Expediente encontrado'];
    if (celdas != '—') {
      parts.add('Celdas: $celdas');
    }
    if (ultRevFecha.isNotEmpty) {
      parts.add(
        ultRevTec.isNotEmpty
            ? 'Última rev: $ultRevFecha por $ultRevTec'
            : 'Última rev: $ultRevFecha',
      );
    } else if (ultFolio.isNotEmpty) {
      final ultFec = (equipo['ultima_fecha_servicio'] ?? '').toString().trim();
      parts.add(ultFec.isNotEmpty ? 'Última OS: $ultFolio ($ultFec)' : 'Última OS: $ultFolio');
    }

    return Container(
      margin: const EdgeInsets.only(top: 10, bottom: 4),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: c.surfaceMuted,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: c.border),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          Icon(Icons.history_edu_outlined, size: 18, color: c.textSecondary),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              parts.join(' · '),
              style: TextStyle(
                fontSize: 12.2,
                fontWeight: FontWeight.w600,
                color: c.textPrimary,
                height: 1.35,
              ),
            ),
          ),
          const SizedBox(width: 8),
          TextButton(
            onPressed: onVerHistorial,
            style: TextButton.styleFrom(
              foregroundColor: c.textPrimary,
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
              minimumSize: Size.zero,
              tapTargetSize: MaterialTapTargetSize.shrinkWrap,
              side: BorderSide(color: c.borderStrong),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
            ),
            child: const Text(
              'Ver historial',
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
            ),
          ),
        ],
      ),
    );
  }
}

Future<void> showEquipoHistorialSheet(
  BuildContext context,
  Map<String, dynamic> equipo,
) async {
  final int? eqId = int.tryParse('${equipo['id'] ?? ''}');
  final List<Map<String, dynamic>> historial =
      (eqId != null && eqId > 0)
          ? await LocalDbService.instance.getEquipoHistorial(eqId)
          : const <Map<String, dynamic>>[];

  if (!context.mounted) return;
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    backgroundColor: Colors.transparent,
    builder: (ctx) {
      final c = PesaColors.of(ctx);
      final idEq = (equipo['id_equipo'] ?? equipo['id_indicador'] ?? '').toString().trim();
      final mkMd = [equipo['marca'], equipo['modelo']]
          .map((e) => (e ?? '').toString().trim())
          .where((e) => e.isNotEmpty)
          .join(' ');
      final sn = (equipo['numero_serie'] ?? '').toString().trim();
      final celdas = LocalDbService.formatearResumenCeldas(equipo);
      final ind = [equipo['indicador_marca'], equipo['indicador_modelo']]
          .map((e) => (e ?? '').toString().trim())
          .where((e) => e.isNotEmpty)
          .join(' ');
      final caja = [equipo['caja_sumas_marca'], equipo['caja_sumas_modelo']]
          .map((e) => (e ?? '').toString().trim())
          .where((e) => e.isNotEmpty)
          .join(' ');

      return DraggableScrollableSheet(
        initialChildSize: 0.78,
        minChildSize: 0.45,
        maxChildSize: 0.94,
        builder: (_, scrollCtrl) => Container(
          decoration: BoxDecoration(
            color: c.surface,
            borderRadius: const BorderRadius.vertical(top: Radius.circular(18)),
            border: Border.all(color: c.border),
          ),
          child: Column(
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 12, 10),
                child: Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            idEq.isNotEmpty
                                ? '$idEq · ${mkMd.isNotEmpty ? mkMd : 'Expediente'}'
                                : (mkMd.isNotEmpty ? mkMd : 'Expediente de Báscula'),
                            style: TextStyle(
                              fontSize: 15.5,
                              fontWeight: FontWeight.w800,
                              color: c.textPrimary,
                            ),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            [
                              (equipo['cliente_nombre'] ?? '').toString().trim(),
                              if (sn.isNotEmpty) 'SN: $sn',
                              if ((equipo['ubicacion'] ?? '').toString().trim().isNotEmpty)
                                equipo['ubicacion'].toString().trim(),
                            ].where((e) => e.isNotEmpty).join(' · '),
                            style: TextStyle(fontSize: 12, color: c.textSecondary),
                          ),
                        ],
                      ),
                    ),
                    IconButton(
                      onPressed: () => Navigator.of(ctx).pop(),
                      icon: Icon(Icons.close, color: c.textSecondary),
                    ),
                  ],
                ),
              ),
              Divider(height: 1, color: c.divider),
              Expanded(
                child: ListView(
                  controller: scrollCtrl,
                  padding: const EdgeInsets.all(16),
                  children: [
                    Container(
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: c.surfaceMuted,
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: c.border),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          _SpecLine(label: 'Capacidad / Div.', value: [
                            equipo['capacidad_max'] ?? '',
                            equipo['division_min'] ?? '',
                          ].map((e) => e.toString().trim()).where((e) => e.isNotEmpty).join(' / ')),
                          _SpecLine(label: 'Celdas de carga', value: celdas),
                          if (ind.isNotEmpty) _SpecLine(label: 'Indicador', value: ind),
                          if (caja.isNotEmpty) _SpecLine(label: 'Caja de sumas', value: caja),
                          if ((equipo['ultima_revision_folio'] ?? '').toString().trim().isNotEmpty)
                            _SpecLine(
                              label: 'Última revisión',
                              value:
                                  '${equipo['ultima_revision_folio']} (${equipo['ultima_revision_fecha'] ?? '—'}) · ${equipo['ultima_revision_tecnico'] ?? ''}',
                            ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),
                    Text(
                      'Historial Técnico (${historial.length})',
                      style: TextStyle(
                        fontSize: 13.5,
                        fontWeight: FontWeight.w800,
                        color: c.textPrimary,
                      ),
                    ),
                    const SizedBox(height: 8),
                    if (historial.isEmpty)
                      Text(
                        'Sin eventos históricos sincronizados en caché local para este equipo.',
                        style: TextStyle(fontSize: 12.5, color: c.textSecondary),
                      )
                    else
                      for (final h in historial)
                        Container(
                          margin: const EdgeInsets.only(bottom: 8),
                          padding: const EdgeInsets.all(11),
                          decoration: BoxDecoration(
                            color: c.surface,
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: c.border),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Expanded(
                                    child: Text(
                                      '${h['folio'] ?? ''} · ${h['tipo_doc'] ?? ''}',
                                      style: TextStyle(
                                        fontSize: 13,
                                        fontWeight: FontWeight.w700,
                                        color: c.textPrimary,
                                      ),
                                    ),
                                  ),
                                  Text(
                                    (h['fecha'] ?? '—').toString(),
                                    style: TextStyle(fontSize: 11.5, color: c.textSecondary),
                                  ),
                                ],
                              ),
                              if ((h['tecnico_nombre'] ?? '').toString().trim().isNotEmpty ||
                                  (h['tipo_servicio'] ?? '').toString().trim().isNotEmpty)
                                Padding(
                                  padding: const EdgeInsets.only(top: 3),
                                  child: Text(
                                    [h['tipo_servicio'] ?? '', h['tecnico_nombre'] ?? '']
                                        .map((e) => e.toString().trim())
                                        .where((e) => e.isNotEmpty)
                                        .join(' · '),
                                    style: TextStyle(fontSize: 11.8, color: c.textSecondary),
                                  ),
                                ),
                              if ((h['resumen_tecnico'] ?? '').toString().trim().isNotEmpty)
                                Padding(
                                  padding: const EdgeInsets.only(top: 4),
                                  child: Text(
                                    h['resumen_tecnico'].toString().trim(),
                                    style: TextStyle(fontSize: 12, color: c.textPrimary),
                                  ),
                                ),
                            ],
                          ),
                        ),
                  ],
                ),
              ),
            ],
          ),
        ),
      );
    },
  );
}

class _SpecLine extends StatelessWidget {
  final String label;
  final String value;
  const _SpecLine({required this.label, required this.value});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2.5),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 115,
            child: Text(
              label,
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary),
            ),
          ),
          Expanded(
            child: Text(
              value.isEmpty ? '—' : value,
              style: TextStyle(fontSize: 12.2, fontWeight: FontWeight.w600, color: c.textPrimary),
            ),
          ),
        ],
      ),
    );
  }
}

Future<List<Map<String, dynamic>>?> showSelectorBasculasSheet(
  BuildContext context,
  List<Map<String, dynamic>> equipos, {
  bool multiSelect = false,
  String title = 'Seleccionar báscula registrada',
}) async {
  if (equipos.isEmpty) return null;
  final searchCtrl = TextEditingController();
  final selectedIds = <int>{};

  final result = await showModalBottomSheet<List<Map<String, dynamic>>>(
    context: context,
    isScrollControlled: true,
    backgroundColor: Colors.transparent,
    builder: (ctx) => StatefulBuilder(
      builder: (ctx2, setSheetState) {
        final c = PesaColors.of(ctx2);
        final q = searchCtrl.text.trim().toLowerCase();
        final filtered = equipos.where((e) {
          if (q.isEmpty) return true;
          final hay = [
            e['id_equipo'],
            e['numero_serie'],
            e['marca'],
            e['modelo'],
            e['ubicacion'],
            e['celda_modelo'],
            e['celda_marca'],
          ].map((x) => (x ?? '').toString().toLowerCase()).join(' ');
          return hay.contains(q);
        }).toList();

        return DraggableScrollableSheet(
          initialChildSize: 0.78,
          minChildSize: 0.48,
          maxChildSize: 0.94,
          builder: (_, scrollCtrl) => Container(
            decoration: BoxDecoration(
              color: c.surface,
              borderRadius: const BorderRadius.vertical(top: Radius.circular(18)),
              border: Border.all(color: c.border),
            ),
            child: Column(
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 14, 12, 8),
                  child: Row(
                    children: [
                      Expanded(
                        child: Text(
                          title,
                          style: TextStyle(
                            fontSize: 15.5,
                            fontWeight: FontWeight.w800,
                            color: c.textPrimary,
                          ),
                        ),
                      ),
                      IconButton(
                        onPressed: () => Navigator.of(ctx2).pop(),
                        icon: Icon(Icons.close, color: c.textSecondary),
                      ),
                    ],
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
                  child: TextField(
                    controller: searchCtrl,
                    onChanged: (_) => setSheetState(() {}),
                    decoration: InputDecoration(
                      hintText: 'Buscar por ID, SN, marca, modelo, ubicación o celda...',
                      prefixIcon: const Icon(Icons.search, size: 18),
                      isDense: true,
                      border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                    ),
                  ),
                ),
                Divider(height: 1, color: c.divider),
                Expanded(
                  child: ListView.separated(
                    controller: scrollCtrl,
                    padding: const EdgeInsets.all(12),
                    itemCount: filtered.length,
                    separatorBuilder: (_, __) => const SizedBox(height: 6),
                    itemBuilder: (_, idx) {
                      final eq = filtered[idx];
                      final originalIdx = equipos.indexOf(eq);
                      final isChecked = selectedIds.contains(originalIdx);
                      final idEq = (eq['id_equipo'] ?? eq['id_indicador'] ?? '').toString().trim();
                      final mkMd = [eq['marca'], eq['modelo']]
                          .map((x) => (x ?? '').toString().trim())
                          .where((x) => x.isNotEmpty)
                          .join(' ');
                      final sn = (eq['numero_serie'] ?? '').toString().trim();
                      final ub = (eq['ubicacion'] ?? '').toString().trim();
                      final cap = (eq['capacidad_max'] ?? '').toString().trim();
                      final celdas = LocalDbService.formatearResumenCeldas(eq);

                      return InkWell(
                        onTap: () {
                          if (!multiSelect) {
                            Navigator.of(ctx2).pop([eq]);
                          } else {
                            setSheetState(() {
                              if (isChecked) {
                                selectedIds.remove(originalIdx);
                              } else {
                                selectedIds.add(originalIdx);
                              }
                            });
                          }
                        },
                        borderRadius: BorderRadius.circular(10),
                        child: Container(
                          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                          decoration: BoxDecoration(
                            color: isChecked ? c.surfaceMuted : c.surface,
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: isChecked ? c.textPrimary : c.border),
                          ),
                          child: Row(
                            children: [
                              if (multiSelect)
                                Padding(
                                  padding: const EdgeInsets.only(right: 10),
                                  child: Icon(
                                    isChecked ? Icons.check_box : Icons.check_box_outline_blank,
                                    size: 20,
                                    color: isChecked ? c.textPrimary : c.textSecondary,
                                  ),
                                ),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      [
                                        if (idEq.isNotEmpty) idEq,
                                        mkMd.isNotEmpty ? mkMd : 'Báscula registrada',
                                        if (sn.isNotEmpty) 'SN: $sn',
                                      ].join(' · '),
                                      style: TextStyle(
                                        fontSize: 13.2,
                                        fontWeight: FontWeight.w700,
                                        color: c.textPrimary,
                                      ),
                                    ),
                                    const SizedBox(height: 2),
                                    Text(
                                      [
                                        if (ub.isNotEmpty) ub,
                                        if (cap.isNotEmpty) cap,
                                        if (celdas != '—') 'Celdas: $celdas',
                                      ].join(' · '),
                                      style: TextStyle(fontSize: 11.8, color: c.textSecondary),
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
                ),
                if (multiSelect)
                  Container(
                    padding: const EdgeInsets.fromLTRB(16, 10, 16, 16),
                    decoration: BoxDecoration(
                      border: Border(top: BorderSide(color: c.divider)),
                    ),
                    child: Row(
                      children: [
                        Expanded(
                          child: Text(
                            '${selectedIds.length} seleccionada(s)',
                            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: c.textSecondary),
                          ),
                        ),
                        ElevatedButton(
                          onPressed: selectedIds.isEmpty
                              ? null
                              : () {
                                  final sortedIdx = selectedIds.toList()..sort();
                                  Navigator.of(ctx2).pop(sortedIdx.map((i) => equipos[i]).toList());
                                },
                          style: ElevatedButton.styleFrom(
                            backgroundColor: const Color(0xFFC8102E),
                            foregroundColor: Colors.white,
                          ),
                          child: Text('Aplicar (${selectedIds.length})'),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
          ),
        );
      },
    ),
  );
  searchCtrl.dispose();
  return result;
}
