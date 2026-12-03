// lib/screens/mi_calidad_screen.dart
// Notificaciones y Medidor de Calidad del Técnico ("Mi Calidad y Observaciones")
// Estética Apple/Linear 100% monocromática (Modo Claro y Modo Oscuro), responsive Samsung Galaxy Z Fold8 Ultra.

import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../models/mi_calidad_models.dart';
import '../services/api_service.dart';
import '../services/local_db_service.dart';
import '../services/mi_calidad_service.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../widgets/app_shell.dart';
import '../widgets/pesa_components.dart';

class MiCalidadScreen extends StatefulWidget {
  final MiCalidadService? serviceOverride;
  final bool autoSyncOnMount;

  const MiCalidadScreen({
    super.key,
    this.serviceOverride,
    this.autoSyncOnMount = true,
  });

  @override
  State<MiCalidadScreen> createState() => _MiCalidadScreenState();
}

class _MiCalidadScreenState extends State<MiCalidadScreen> {
  String _filtro = 'TODAS'; // CON_FALLAS | NO_LEIDAS | BIEN | TODAS
  int? _selectedId;
  bool _openingPdf = false;
  bool _initialized = false;

  MiCalidadService _svc(BuildContext context) =>
      widget.serviceOverride ?? context.watch<MiCalidadService>();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_initialized) return;
    _initialized = true;
    final svc = widget.serviceOverride ?? context.read<MiCalidadService>();
    if (widget.autoSyncOnMount) {
      Future.microtask(() async {
        await svc.cargarCacheLocal();
        if (mounted) {
          await svc.sincronizarResumenYObservaciones(incluirLista: true);
        }
      });
    }
    if (svc.resumen.noLeidasFallas > 0) {
      _filtro = 'CON_FALLAS';
    }
  }

  String _fmtFechaCorta(String? raw) {
    final s = (raw ?? '').trim();
    if (s.isEmpty) return '—';
    final clean = s.replaceAll('T', ' ');
    final d = clean.length >= 10 ? clean.substring(0, 10) : clean;
    final parts = d.split('-');
    if (parts.length == 3) {
      final hm = clean.length >= 16 ? ' ${clean.substring(11, 16)}' : '';
      return '${parts[2]}/${parts[1]}/${parts[0]}$hm';
    }
    return clean;
  }

  Future<void> _abrirPdfSoloLectura(MiCalidadObservacion obs) async {
    if (_openingPdf) return;
    setState(() => _openingPdf = true);
    try {
      Uint8List? bytes = await ApiService.instance.descargarPdfMiCalidad(obs.origen, obs.folio);
      String? localPath;

      if (bytes == null) {
        try {
          final orden = await LocalDbService.instance.getOsByFolio(obs.folio);
          final pLocal = '${orden?['pdf_path_local'] ?? ''}'.trim();
          if (pLocal.isNotEmpty && await File(pLocal).exists()) {
            localPath = pLocal;
          }
        } catch (_) {}
      }

      if (!mounted) return;
      if (bytes == null && localPath == null) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('PDF no disponible en caché offline o servidor en este momento.'),
          ),
        );
        return;
      }

      await context.push('/pdf-viewer', extra: {
        'pdfBytes': bytes,
        'pdfPath': localPath,
        'folio': obs.folio,
      });
    } finally {
      if (mounted) setState(() => _openingPdf = false);
    }
  }

  Future<void> _confirmarEnterado(MiCalidadService svc, MiCalidadObservacion obs) async {
    final synced = await svc.marcarEnterado(obs.id);
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          synced
              ? 'Confirmado Enterado para ${obs.folio}.'
              : 'Enterado guardado localmente; se sincronizará al recuperar conexión.',
        ),
      ),
    );
  }

  void _abrirBottomSheetDetalle(BuildContext context, MiCalidadService svc, MiCalidadObservacion obs) {
    final c = PesaColors.of(context);
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: c.surface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(18)),
      ),
      builder: (ctx) {
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Container(
                    width: 40,
                    height: 4,
                    margin: const EdgeInsets.only(bottom: 12),
                    decoration: BoxDecoration(
                      color: c.borderStrong,
                      borderRadius: BorderRadius.circular(2),
                    ),
                  ),
                  _DetalleObservacionCard(
                    obs: obs,
                    fmtFecha: _fmtFechaCorta,
                    openingPdf: _openingPdf,
                    onVerPdf: () async {
                      Navigator.of(ctx).pop();
                      await _abrirPdfSoloLectura(obs);
                    },
                    onEnterado: () async {
                      await _confirmarEnterado(svc, obs);
                      if (ctx.mounted) Navigator.of(ctx).pop();
                    },
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final svc = _svc(context);
    return ListenableBuilder(
      listenable: svc,
      builder: (context, _) {
        final c = PesaColors.of(context);
        final resumen = svc.resumen;
        final todas = svc.observaciones;
        final filtradas = filtrarObservacionesCalidad(todas, _filtro);
        final bool wideLayout = !isCoverScreen(context);

        MiCalidadObservacion? selected;
        if (filtradas.isNotEmpty) {
          selected = filtradas.firstWhere(
            (o) => o.id == _selectedId,
            orElse: () => filtradas.first,
          );
        }

        final content = Container(
      color: c.canvas,
      child: Column(
        children: [
          // Top bar
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            child: Row(
              children: [
                IconButton(
                  icon: Icon(Icons.menu_rounded, color: c.textPrimary, size: 22),
                  constraints: const BoxConstraints(minWidth: 40, minHeight: 40),
                  onPressed: () => AppShell.toggleMenu(context),
                  tooltip: 'Menú',
                ),
                const SizedBox(width: 4),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        'Mi Calidad y Observaciones',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: c.textPrimary,
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                          letterSpacing: -0.2,
                        ),
                      ),
                      Text(
                        'Revisión de calidad de formatos emitidos',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(color: c.textSecondary, fontSize: 11.5),
                      ),
                    ],
                  ),
                ),
                if (resumen.noLeidasTotal > 0)
                  TextButton(
                    onPressed: () => svc.marcarTodasLeidas(),
                    child: Text(
                      'Marcar leídas',
                      style: TextStyle(
                        color: c.brandAccent,
                        fontSize: 12,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                IconButton(
                  icon: svc.isSyncing
                      ? SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2, color: c.brandAccent),
                        )
                      : Icon(Icons.refresh_rounded, color: c.textPrimary, size: 21),
                  tooltip: 'Actualizar',
                  onPressed: svc.isSyncing
                      ? null
                      : () => svc.sincronizarResumenYObservaciones(incluirLista: true),
                ),
              ],
            ),
          ),

          Expanded(
            child: Column(
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(12, 12, 12, 8),
                  child: _QualityMeterHeader(resumen: resumen),
                ),
                // Filtros segmentados sin RenderFlex overflow
                SizedBox(
                  height: 40,
                  child: ListView(
                    scrollDirection: Axis.horizontal,
                    padding: const EdgeInsets.symmetric(horizontal: 12),
                    children: [
                      _FilterPill(
                        label: 'Con Fallas (${resumen.conFallas})',
                        active: _filtro == 'CON_FALLAS',
                        onTap: () => setState(() => _filtro = 'CON_FALLAS'),
                      ),
                      const SizedBox(width: 8),
                      _FilterPill(
                        label: 'No leídas (${resumen.noLeidasTotal})',
                        active: _filtro == 'NO_LEIDAS',
                        onTap: () => setState(() => _filtro = 'NO_LEIDAS'),
                      ),
                      const SizedBox(width: 8),
                      _FilterPill(
                        label: 'Bien (${resumen.bien})',
                        active: _filtro == 'BIEN',
                        onTap: () => setState(() => _filtro = 'BIEN'),
                      ),
                      const SizedBox(width: 8),
                      _FilterPill(
                        label: 'Todas (${resumen.totalAuditados})',
                        active: _filtro == 'TODAS',
                        onTap: () => setState(() => _filtro = 'TODAS'),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 8),

                Expanded(
                  child: svc.isLoading && filtradas.isEmpty
                      ? Center(child: CircularProgressIndicator(color: c.brandAccent))
                      : filtradas.isEmpty
                          ? _EmptyQualityState(filtro: _filtro)
                          : wideLayout
                              ? Row(
                                  crossAxisAlignment: CrossAxisAlignment.stretch,
                                  children: [
                                    Expanded(
                                      flex: 5,
                                      child: _ObservacionesList(
                                        items: filtradas,
                                        selectedId: selected?.id,
                                        fmtFecha: _fmtFechaCorta,
                                        onTap: (obs) => setState(() => _selectedId = obs.id),
                                      ),
                                    ),
                                    VerticalDivider(width: 1, thickness: 1, color: c.border),
                                    Expanded(
                                      flex: 6,
                                      child: SingleChildScrollView(
                                        padding: const EdgeInsets.all(14),
                                        child: selected == null
                                            ? const SizedBox.shrink()
                                            : _DetalleObservacionCard(
                                                obs: selected,
                                                fmtFecha: _fmtFechaCorta,
                                                openingPdf: _openingPdf,
                                                onVerPdf: () => _abrirPdfSoloLectura(selected!),
                                                onEnterado: () => _confirmarEnterado(svc, selected!),
                                              ),
                                      ),
                                    ),
                                  ],
                                )
                              : _ObservacionesList(
                                  items: filtradas,
                                  selectedId: null,
                                  fmtFecha: _fmtFechaCorta,
                                  onTap: (obs) {
                                    setState(() => _selectedId = obs.id);
                                    _abrirBottomSheetDetalle(context, svc, obs);
                                  },
                                ),
                ),
              ],
            ),
          ),
        ],
      ),
    );

    return AppShell(currentRoute: '/mi-calidad', child: content);
      },
    );
  }
}

class _QualityMeterHeader extends StatelessWidget {
  final MiCalidadResumen resumen;
  const _QualityMeterHeader({required this.resumen});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final pct = resumen.porcentajeCalidad.clamp(0.0, 100.0);
    final barColor = resumen.totalAuditados == 0 || pct >= 85.0 ? c.textPrimary : c.brandAccent;

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: c.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: c.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'MEDIDOR DE CALIDAD PERSONAL',
                      style: TextStyle(
                        color: c.textSecondary,
                        fontSize: 10.5,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 0.6,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      resumen.totalAuditados > 0
                          ? '${pct.toStringAsFixed(1)}%'
                          : '—',
                      style: TextStyle(
                        color: c.textPrimary,
                        fontSize: 28,
                        fontWeight: FontWeight.w800,
                        fontFeatures: const [FontFeature.tabularFigures()],
                        letterSpacing: -0.6,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 10),
              Flexible(
                child: Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  alignment: WrapAlignment.end,
                  children: [
                    _MiniMetric(label: 'Auditados', value: '${resumen.totalAuditados}'),
                    _MiniMetric(label: 'Bien', value: '${resumen.bien}', dotColor: c.dotGreen),
                    _MiniMetric(label: 'Con Fallas', value: '${resumen.conFallas}', dotColor: c.brandAccent),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          ClipRRect(
            borderRadius: BorderRadius.circular(3),
            child: LinearProgressIndicator(
              value: resumen.totalAuditados > 0 ? pct / 100.0 : 0.0,
              minHeight: 6,
              backgroundColor: c.surfaceElevated,
              valueColor: AlwaysStoppedAnimation<Color>(barColor),
            ),
          ),
          const SizedBox(height: 8),
          Text(
            'Retroalimentación de calidad de formatos ya emitidos para mejora continua en futuros servicios.',
            style: TextStyle(color: c.textSecondary, fontSize: 11.5, height: 1.3),
          ),
        ],
      ),
    );
  }
}

class _MiniMetric extends StatelessWidget {
  final String label;
  final String value;
  final Color? dotColor;
  const _MiniMetric({required this.label, required this.value, this.dotColor});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: c.surfaceElevated,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: c.border),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (dotColor != null) ...[
                Container(
                  width: 6,
                  height: 6,
                  decoration: BoxDecoration(color: dotColor, shape: BoxShape.circle),
                ),
                const SizedBox(width: 4),
              ],
              Text(
                value,
                style: TextStyle(
                  color: c.textPrimary,
                  fontSize: 13.5,
                  fontWeight: FontWeight.w700,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
          Text(
            label,
            style: TextStyle(color: c.textSecondary, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

class _FilterPill extends StatelessWidget {
  final String label;
  final bool active;
  final VoidCallback onTap;
  const _FilterPill({required this.label, required this.active, required this.onTap});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return InkWell(
      borderRadius: BorderRadius.circular(20),
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
        decoration: BoxDecoration(
          color: active ? c.brandAccent : c.surface,
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: active ? c.brandAccent : c.border),
        ),
        child: Text(
          label,
          style: TextStyle(
            color: active ? Colors.white : c.textPrimary,
            fontSize: 12,
            fontWeight: FontWeight.w600,
          ),
        ),
      ),
    );
  }
}

class _ObservacionesList extends StatelessWidget {
  final List<MiCalidadObservacion> items;
  final int? selectedId;
  final String Function(String?) fmtFecha;
  final ValueChanged<MiCalidadObservacion> onTap;

  const _ObservacionesList({
    required this.items,
    required this.selectedId,
    required this.fmtFecha,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return ListView.separated(
      padding: const EdgeInsets.fromLTRB(12, 4, 12, 20),
      itemCount: items.length,
      separatorBuilder: (_, __) => const SizedBox(height: 8),
      itemBuilder: (ctx, idx) {
        final item = items[idx];
        final isSelected = selectedId != null && selectedId == item.id;
        final isFalla = item.isConFallas;

        return InkWell(
          borderRadius: BorderRadius.circular(12),
          onTap: () => onTap(item),
          child: Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: isSelected ? c.surfaceElevated : c.surface,
              borderRadius: BorderRadius.circular(12),
              border: Border.all(
                color: isSelected ? c.brandAccent : c.border,
                width: isSelected ? 1.4 : 1,
              ),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    if (!item.leidoTecnico) ...[
                      Container(
                        width: 7,
                        height: 7,
                        decoration: BoxDecoration(color: c.brandAccent, shape: BoxShape.circle),
                      ),
                      const SizedBox(width: 6),
                    ],
                    Expanded(
                      child: Text(
                        '${item.folio} · ${item.tipoDocumento}',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: c.textPrimary,
                          fontSize: 13.5,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                    const SizedBox(width: 6),
                    PesaStatusBadge(
                      label: isFalla ? 'Con Fallas' : 'Bien',
                      dotColor: isFalla ? c.brandAccent : c.dotGreen,
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    ),
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  item.clienteNombre.isNotEmpty ? item.clienteNombre : 'Cliente registrado',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(color: c.textPrimary, fontSize: 12.5, fontWeight: FontWeight.w500),
                ),
                const SizedBox(height: 2),
                Text(
                  'Fecha doc: ${fmtFecha(item.fechaDocumento)}'
                  '${!item.leidoTecnico ? '  ·  Nueva' : '  ·  Enterado'}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(color: c.textSecondary, fontSize: 11),
                ),
                if (item.observacionesFalla.isNotEmpty) ...[
                  const SizedBox(height: 6),
                  Text(
                    item.observacionesFalla,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(color: c.textSecondary, fontSize: 12, height: 1.3),
                  ),
                ],
              ],
            ),
          ),
        );
      },
    );
  }
}

class _DetalleObservacionCard extends StatelessWidget {
  final MiCalidadObservacion obs;
  final String Function(String?) fmtFecha;
  final bool openingPdf;
  final VoidCallback onVerPdf;
  final VoidCallback onEnterado;

  const _DetalleObservacionCard({
    required this.obs,
    required this.fmtFecha,
    required this.openingPdf,
    required this.onVerPdf,
    required this.onEnterado,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final isFalla = obs.isConFallas;

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: c.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: c.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      obs.folio,
                      style: TextStyle(
                        color: c.textPrimary,
                        fontSize: 18,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    Text(
                      '${obs.tipoDocumento} · ${obs.clienteNombre}',
                      style: TextStyle(color: c.textSecondary, fontSize: 12.5),
                    ),
                  ],
                ),
              ),
              PesaStatusBadge(
                label: isFalla ? 'Con Fallas' : 'Bien',
                dotColor: isFalla ? c.brandAccent : c.dotGreen,
              ),
            ],
          ),
          const SizedBox(height: 10),
          Divider(color: c.border, height: 1),
          const SizedBox(height: 10),
          _MetaRow(label: 'Fecha de servicio', value: fmtFecha(obs.fechaDocumento)),
          const SizedBox(height: 4),
          _MetaRow(
            label: 'Revisado por',
            value: '${obs.auditadoPor.isNotEmpty ? obs.auditadoPor : 'Administrador'} · ${fmtFecha(obs.auditadoAt)}',
          ),
          const SizedBox(height: 12),

          Container(
            width: double.infinity,
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: c.surfaceElevated,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: isFalla ? c.brandAccent : c.border),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'OBSERVACIÓN DEL ADMINISTRADOR',
                  style: TextStyle(
                    color: isFalla ? c.brandAccent : c.textSecondary,
                    fontSize: 10.5,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 0.6,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  obs.observacionesFalla.isNotEmpty
                      ? obs.observacionesFalla
                      : (isFalla ? 'Sin observación detallada.' : 'Formato aprobado sin observaciones.'),
                  style: TextStyle(
                    color: c.textPrimary,
                    fontSize: 13.5,
                    fontWeight: FontWeight.w500,
                    height: 1.35,
                  ),
                ),
              ],
            ),
          ),

          const SizedBox(height: 10),
          Container(
            width: double.infinity,
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
            decoration: BoxDecoration(
              color: c.surfaceMuted,
              borderRadius: BorderRadius.circular(8),
              border: Border.all(color: c.border),
            ),
            child: Text(
              'Este documento ya fue cerrado/firmado y es de solo consulta. Toma en cuenta esta observación en tus próximos servicios.',
              style: TextStyle(color: c.textSecondary, fontSize: 11.5, height: 1.3),
            ),
          ),
          const SizedBox(height: 14),

          Wrap(
            spacing: 10,
            runSpacing: 8,
            alignment: WrapAlignment.end,
            children: [
              OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: c.textPrimary,
                  side: BorderSide(color: c.borderStrong),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                ),
                onPressed: openingPdf ? null : onVerPdf,
                icon: openingPdf
                    ? SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(strokeWidth: 2, color: c.textPrimary),
                      )
                    : const Icon(Icons.picture_as_pdf_outlined, size: 17),
                label: const Text('Ver PDF', style: TextStyle(fontWeight: FontWeight.w600)),
              ),
              if (!obs.leidoTecnico)
                ElevatedButton.icon(
                  style: ElevatedButton.styleFrom(
                    backgroundColor: c.brandAccent,
                    foregroundColor: Colors.white,
                    elevation: 0,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                  ),
                  onPressed: onEnterado,
                  icon: const Icon(Icons.check_rounded, size: 17),
                  label: const Text('Enterado', style: TextStyle(fontWeight: FontWeight.w700)),
                )
              else
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
                  decoration: BoxDecoration(
                    color: c.surfaceElevated,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: c.border),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(Icons.check_circle_outline, size: 15, color: c.dotGreen),
                      const SizedBox(width: 6),
                      Flexible(
                        child: Text(
                          obs.leidoTecnicoAt != null && obs.leidoTecnicoAt!.isNotEmpty
                              ? 'Enterado el ${fmtFecha(obs.leidoTecnicoAt)}'
                              : 'Enterado',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: c.textPrimary,
                            fontSize: 12,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

class _MetaRow extends StatelessWidget {
  final String label;
  final String value;
  const _MetaRow({required this.label, required this.value});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
          width: 112,
          child: Text(label, style: TextStyle(color: c.textSecondary, fontSize: 12)),
        ),
        Expanded(
          child: Text(
            value,
            style: TextStyle(color: c.textPrimary, fontSize: 12, fontWeight: FontWeight.w600),
          ),
        ),
      ],
    );
  }
}

class _EmptyQualityState extends StatelessWidget {
  final String filtro;
  const _EmptyQualityState({required this.filtro});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.verified_outlined, size: 42, color: c.textTertiary),
            const SizedBox(height: 10),
            Text(
              filtro == 'NO_LEIDAS'
                  ? 'No tienes observaciones pendientes por leer.'
                  : filtro == 'CON_FALLAS'
                      ? 'Sin observaciones con fallas registradas.'
                      : 'Aún no hay formatos evaluados en este apartado.',
              textAlign: TextAlign.center,
              style: TextStyle(color: c.textSecondary, fontSize: 13.5, fontWeight: FontWeight.w500),
            ),
          ],
        ),
      ),
    );
  }
}
