// lib/screens/control_recepcion_screen.dart — Módulo "Control de Recepción" (v4.1.0)
// Paridad 1:1 con Windows PyQt6 y hoja corporativa de seguimiento por fecha.
// Exclusivo para roles ADMIN y RECEPCION.
// Adaptativo Samsung Galaxy Z Fold8 Ultra:
//   - Pantalla externa (< 600dp): tarjetas compactas por fecha con edición en 1 toque.
//   - Pantalla desplegada / Tablet (>= 600dp): tabla horizontal agrupada por fecha (11 columnas).
import 'dart:async';
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';
import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../widgets/app_shell.dart';
import '../widgets/pesa_components.dart';

class ControlRecepcionScreen extends StatefulWidget {
  /// Permite inyectar filas de prueba en tests sin red.
  final List<Map<String, dynamic>>? initialFilas;

  const ControlRecepcionScreen({super.key, this.initialFilas});

  @override
  State<ControlRecepcionScreen> createState() => _ControlRecepcionScreenState();
}

class _ControlRecepcionScreenState extends State<ControlRecepcionScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  Timer? _searchDebounce;

  bool _loading = false;
  String? _error;
  String _preset = 'mes'; // hoy | semana | mes | todo
  bool _soloPendientes = false;
  String _kpiFilter = ''; // '' | factura | cert_bs | confirmacion | escaneo
  String _searchQuery = '';

  List<Map<String, dynamic>> _allFilas = [];
  Map<String, int> _kpis = const {
    'pendientes_factura': 0,
    'certificados_bs_pendientes': 0,
    'sin_confirmar_os': 0,
    'faltan_escaneo': 0,
  };

  @override
  void initState() {
    super.initState();
    if (widget.initialFilas != null) {
      _allFilas = widget.initialFilas!.map((e) => Map<String, dynamic>.from(e)).toList();
      _recalcularKpis();
    } else {
      WidgetsBinding.instance.addPostFrameCallback((_) => _cargarDatos());
    }
  }

  @override
  void dispose() {
    _searchDebounce?.cancel();
    _searchCtrl.dispose();
    super.dispose();
  }

  (String?, String?) _rangoFechas() {
    final now = DateTime.now();
    String fmt(DateTime d) =>
        '${d.year.toString().padLeft(4, '0')}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';
    if (_preset == 'hoy') {
      final h = fmt(now);
      return (h, h);
    }
    if (_preset == 'semana') {
      final ini = now.subtract(Duration(days: now.weekday - 1));
      return (fmt(ini), fmt(now));
    }
    if (_preset == 'mes') {
      final ini = DateTime(now.year, now.month, 1);
      return (fmt(ini), fmt(now));
    }
    return (null, null);
  }

  Future<void> _cargarDatos() async {
    if (!mounted) return;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final (desde, hasta) = _rangoFechas();
      final res = await ApiService.instance.getControlRecepcion(
        desde: desde,
        hasta: hasta,
      );
      if (!mounted) return;
      final rawList = (res['filas'] as List?) ?? const [];
      _allFilas = rawList
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
      _recalcularKpis();
      setState(() => _loading = false);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = e.toString().contains('403')
            ? 'Acceso restringido a Administrador y Recepción.'
            : 'No se pudo cargar Control de Recepción: $e';
      });
    }
  }

  void _recalcularKpis() {
    int pFact = 0, pBs = 0, sinConf = 0, sinEsc = 0;
    for (final f in _allFilas) {
      final factUp = (f['factura'] ?? 'PENDIENTE').toString().trim().toUpperCase();
      final certUp = (f['certificado_bs'] ?? 'N/A').toString().trim().toUpperCase();
      if (factUp == 'PENDIENTE') pFact++;
      if (certUp == 'PENDIENTE') pBs++;
      if (f['confirmacion_os'] != true) sinConf++;
      if (f['check_os_escaneada'] != true) sinEsc++;
    }
    _kpis = {
      'pendientes_factura': pFact,
      'certificados_bs_pendientes': pBs,
      'sin_confirmar_os': sinConf,
      'faltan_escaneo': sinEsc,
    };
  }

  List<Map<String, dynamic>> get _filasVisibles {
    final q = _searchQuery.trim().toLowerCase();
    return _allFilas.where((f) {
      final factPend = (f['factura'] ?? 'PENDIENTE').toString().trim().toUpperCase() == 'PENDIENTE';
      final certPend = (f['certificado_bs'] ?? 'N/A').toString().trim().toUpperCase() == 'PENDIENTE';
      final confOk = f['confirmacion_os'] == true;
      final escOk = f['check_os_escaneada'] == true;

      if (_soloPendientes && !factPend && !certPend && confOk && escOk) {
        return false;
      }
      if (_kpiFilter == 'factura' && !factPend) return false;
      if (_kpiFilter == 'cert_bs' && !certPend) return false;
      if (_kpiFilter == 'confirmacion' && confOk) return false;
      if (_kpiFilter == 'escaneo' && escOk) return false;
      if (q.isNotEmpty) {
        final blob = '${f['empresa'] ?? ''} ${f['tipo_servicio'] ?? ''} '
                '${f['folios_asignados'] ?? ''} ${f['responsable'] ?? ''} '
                '${f['factura'] ?? ''} ${f['certificado_bs'] ?? ''} '
                '${f['fecha'] ?? ''} ${f['fecha_corta'] ?? ''}'
            .toLowerCase();
        if (!blob.contains(q)) return false;
      }
      return true;
    }).toList();
  }

  Future<void> _guardarCambio(Map<String, dynamic> fila, Map<String, dynamic> updates) async {
    final gkey = (fila['grupo_key'] ?? '').toString().trim();
    if (gkey.isEmpty) return;

    // Actualización optimista inmediata
    setState(() {
      if (updates.containsKey('factura_estatus')) {
        final v = (updates['factura_estatus'] ?? 'PENDIENTE').toString().trim();
        fila['factura'] = v.isEmpty ? 'PENDIENTE' : v;
        fila['factura_pendiente'] = fila['factura'].toString().toUpperCase() == 'PENDIENTE';
      }
      if (updates.containsKey('certificado_bs')) {
        final v = (updates['certificado_bs'] ?? '').toString().trim();
        fila['certificado_bs'] = v.isEmpty
            ? ((fila['certificado_bs_aplica'] == true) ? 'PENDIENTE' : 'N/A')
            : v;
        fila['certificado_bs_pendiente'] = fila['certificado_bs'].toString().toUpperCase() == 'PENDIENTE';
      }
      if (updates.containsKey('confirmacion_os')) {
        fila['confirmacion_os'] = updates['confirmacion_os'] == true;
      }
      if (updates.containsKey('check_escaneada_manual')) {
        fila['check_escaneada_manual'] = updates['check_escaneada_manual'];
        fila['check_os_escaneada'] = updates['check_escaneada_manual'] == true;
      }
      if (updates.containsKey('notas_recepcion')) {
        fila['notas_recepcion'] = updates['notas_recepcion']?.toString() ?? '';
      }
      _recalcularKpis();
    });

    if (widget.initialFilas != null) return;

    try {
      await ApiService.instance.patchControlRecepcion(gkey, updates);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          duration: Duration(seconds: 2),
          backgroundColor: Color(0xFF1A7F64),
          content: Text('Cambio guardado en Control de Recepción'),
        ),
      );
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: const Color(0xFFC8102E),
          content: Text('Error al guardar: $e'),
        ),
      );
    }
  }

  Future<void> _abrirEditorCampo(
    Map<String, dynamic> fila, {
    required String campo, // 'factura' | 'cert_bs'
  }) async {
    final esFactura = campo == 'factura';
    final curVal = esFactura
        ? (fila['factura'] ?? 'PENDIENTE').toString()
        : (fila['certificado_bs'] ?? 'N/A').toString();
    final ctrlVal = TextEditingController(
      text: curVal.toUpperCase() == 'PENDIENTE' ? '' : curVal,
    );
    final ctrlNotas = TextEditingController(
      text: (fila['notas_recepcion'] ?? '').toString(),
    );

    final opciones = esFactura
        ? const [('Facturada', 'FACTURADA'), ('Pendiente', 'PENDIENTE'), ('N/A', 'N/A')]
        : const [('Entregado', 'ENTREGADO'), ('Pendiente', 'PENDIENTE'), ('N/A', 'N/A')];

    final saved = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (sheetCtx) {
        final sc = PesaColors.of(sheetCtx);
        return Padding(
          padding: EdgeInsets.only(bottom: MediaQuery.of(sheetCtx).viewInsets.bottom),
          child: Container(
            decoration: BoxDecoration(
              color: sc.surface,
              borderRadius: const BorderRadius.vertical(top: Radius.circular(18)),
              border: Border(top: BorderSide(color: sc.border)),
            ),
            padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  esFactura
                      ? 'Factura · ${fila['folios_asignados'] ?? ''}'
                      : 'Certificado de B&S · ${fila['folios_asignados'] ?? ''}',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: sc.textPrimary),
                ),
                const SizedBox(height: 4),
                Text(
                  '${fila['empresa'] ?? ''} · ${fila['tipo_servicio'] ?? ''}',
                  style: TextStyle(fontSize: 12.5, color: sc.textSecondary),
                ),
                const SizedBox(height: 12),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: opciones.map((opt) {
                    return ActionChip(
                      backgroundColor: sc.surfaceMuted,
                      side: BorderSide(color: sc.borderStrong),
                      label: Text(
                        opt.$1,
                        style: TextStyle(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w600,
                          color: sc.textPrimary,
                        ),
                      ),
                      onPressed: () => ctrlVal.text = opt.$2,
                    );
                  }).toList(),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: ctrlVal,
                  decoration: InputDecoration(
                    labelText: esFactura ? 'Folio / estatus de factura' : 'Folio o estatus de Certificado B&S',
                    hintText: esFactura ? 'Ej: F-12345 o Facturada' : 'Ej: CCA.26.012 o Entregado',
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: ctrlNotas,
                  decoration: const InputDecoration(
                    labelText: 'Notas de recepción (opcional)',
                    hintText: 'Comentarios de seguimiento...',
                  ),
                ),
                const SizedBox(height: 16),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.of(sheetCtx).pop(false),
                        child: const Text('Cancelar'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: ElevatedButton(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFFC8102E),
                          foregroundColor: Colors.white,
                          elevation: 0,
                        ),
                        onPressed: () => Navigator.of(sheetCtx).pop(true),
                        child: const Text('Guardar'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        );
      },
    );

    if (saved == true) {
      final v = ctrlVal.text.trim();
      final notas = ctrlNotas.text.trim();
      if (esFactura) {
        await _guardarCambio(fila, {
          'factura_estatus': v.isEmpty ? 'PENDIENTE' : v,
          'notas_recepcion': notas,
        });
      } else {
        await _guardarCambio(fila, {
          'certificado_bs': v.isEmpty ? ((fila['certificado_bs_aplica'] == true) ? 'PENDIENTE' : 'N/A') : v,
          'notas_recepcion': notas,
        });
      }
    }
    ctrlVal.dispose();
    ctrlNotas.dispose();
  }

  void _mostrarDetalleEnBlanco(Map<String, dynamic> fila) {
    final c = PesaColors.of(context);
    final foliosLbl = (fila['folios_asignados'] ?? fila['grupo_key'] ?? '').toString();
    final empresa = (fila['empresa'] ?? '').toString();
    final resp = (fila['responsable'] ?? '').toString();
    final enBlanco = (fila['no_os_en_blanco'] ?? 0);
    final pendSinCap = (fila['pendientes_sin_captura_count'] is num)
        ? (fila['pendientes_sin_captura_count'] as num).toInt()
        : 0;
    final rawDet = fila['detalle_no_utilizadas'];
    final List<Map<String, dynamic>> detalle = (rawDet is List)
        ? rawDet.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
        : const [];

    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: c.surface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(18)),
      ),
      builder: (ctx) {
        final dc = PesaColors.of(ctx);
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(20, 14, 20, 20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Center(
                  child: Container(
                    width: 36,
                    height: 4,
                    margin: const EdgeInsets.only(bottom: 14),
                    decoration: BoxDecoration(
                      color: dc.borderStrong,
                      borderRadius: BorderRadius.circular(2),
                    ),
                  ),
                ),
                Text(
                  'Formatos en blanco ($enBlanco) — $foliosLbl',
                  style: TextStyle(fontSize: 15.5, fontWeight: FontWeight.w700, color: dc.textPrimary),
                ),
                const SizedBox(height: 3),
                Text(
                  '$empresa  ·  $resp',
                  style: TextStyle(fontSize: 12.5, color: dc.textSecondary),
                ),
                const SizedBox(height: 14),
                if (detalle.isNotEmpty)
                  ConstrainedBox(
                    constraints: const BoxConstraints(maxHeight: 320),
                    child: ListView.separated(
                      shrinkWrap: true,
                      itemCount: detalle.length,
                      separatorBuilder: (_, __) => const SizedBox(height: 8),
                      itemBuilder: (_, idx) {
                        final item = detalle[idx];
                        final fol = (item['folio'] ?? '').toString().trim();
                        final mot = (item['motivo'] ?? 'Sin motivo registrado').toString().trim();
                        final por = (item['por'] ?? '').toString().trim();
                        final fec = (item['fecha'] ?? '').toString().trim();
                        final meta = [if (por.isNotEmpty) por, if (fec.isNotEmpty) fec].join(' · ');
                        return Container(
                          padding: const EdgeInsets.all(12),
                          decoration: BoxDecoration(
                            color: dc.surfaceMuted,
                            borderRadius: BorderRadius.circular(10),
                            border: Border.all(color: dc.border),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Expanded(
                                    child: Text(
                                      fol.isNotEmpty ? fol : 'Sin folio',
                                      style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: dc.textPrimary),
                                    ),
                                  ),
                                  if (meta.isNotEmpty)
                                    Text(
                                      meta,
                                      style: TextStyle(fontSize: 11, color: dc.textSecondary),
                                    ),
                                ],
                              ),
                              const SizedBox(height: 4),
                              Text(
                                'Motivo: $mot',
                                style: TextStyle(fontSize: 13, height: 1.35, color: dc.textPrimary),
                              ),
                            ],
                          ),
                        );
                      },
                    ),
                  ),
                if (pendSinCap > 0) ...[
                  if (detalle.isNotEmpty) const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                    decoration: BoxDecoration(
                      color: dc.surfaceMuted,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: dc.border),
                    ),
                    child: Text(
                      'Además hay $pendSinCap formato(s) asignado(s) sin captura en campo.',
                      style: TextStyle(fontSize: 12.5, color: dc.textSecondary),
                    ),
                  ),
                ],
                if (detalle.isEmpty && pendSinCap <= 0)
                  Text(
                    (fila['en_blanco_desglose'] ?? 'Sin motivos registrados.').toString(),
                    style: TextStyle(fontSize: 13, color: dc.textSecondary),
                  ),
                const SizedBox(height: 14),
                Align(
                  alignment: Alignment.centerRight,
                  child: OutlinedButton(
                    style: OutlinedButton.styleFrom(
                      foregroundColor: dc.textPrimary,
                      side: BorderSide(color: dc.borderStrong),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                    onPressed: () => Navigator.of(ctx).pop(),
                    child: const Text('Cerrar'),
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final auth = context.watch<AuthService>();
    final bool autorizado = widget.initialFilas != null || auth.puedeVerControlRecepcion;
    final bool coverMode = isCoverScreen(context);

    if (!autorizado) {
      return AppShell(
        currentRoute: '/control-recepcion',
        child: Center(
          child: PesaCard(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.lock_outline_rounded, size: 36, color: c.brandAccent),
                const SizedBox(height: 10),
                Text(
                  'Módulo exclusivo de Recepción y Administración',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary),
                ),
                const SizedBox(height: 12),
                ElevatedButton(
                  onPressed: () => context.go('/os'),
                  child: const Text('Volver al Dashboard'),
                ),
              ],
            ),
          ),
        ),
      );
    }

    final visibles = _filasVisibles;
    final Map<String, List<Map<String, dynamic>>> porFecha = {};
    for (final f in visibles) {
      final key = (f['fecha'] ?? 'Sin fecha').toString();
      porFecha.putIfAbsent(key, () => []).add(f);
    }

    return AppShell(
      currentRoute: '/control-recepcion',
      child: Column(
        children: [
          // ── Barra superior corporativa ──────────────────────────────────
          Container(
            padding: EdgeInsets.symmetric(horizontal: coverMode ? 12 : 18, vertical: 10),
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            child: Row(
              children: [
                IconButton(
                  onPressed: () => AppShell.toggleMenu(context),
                  icon: Icon(Icons.menu_rounded, color: c.textPrimary),
                  tooltip: 'Menú',
                ),
                const SizedBox(width: 4),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Control de Recepción',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          fontSize: coverMode ? 16 : 18,
                          fontWeight: FontWeight.w800,
                          color: c.textPrimary,
                        ),
                      ),
                      Text(
                        '${visibles.length} grupo(s) · Seguimiento automático por fecha',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 11.5, color: c.textSecondary),
                      ),
                    ],
                  ),
                ),
                IconButton(
                  onPressed: _loading ? null : _cargarDatos,
                  icon: _loading
                      ? SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2, color: c.brandAccent),
                        )
                      : Icon(Icons.refresh_rounded, color: c.textPrimary),
                  tooltip: 'Actualizar',
                ),
              ],
            ),
          ),

          // ── Contenido desplazable ───────────────────────────────────────
          Expanded(
            child: RefreshIndicator(
              onRefresh: _cargarDatos,
              child: ListView(
                padding: EdgeInsets.all(coverMode ? 12 : 18),
                children: [
                  _buildKpiGrid(context, coverMode),
                  const SizedBox(height: 12),
                  _buildFilterBar(context, coverMode),
                  const SizedBox(height: 14),
                  if (_error != null)
                    PesaCard(
                      padding: const EdgeInsets.all(16),
                      child: Text(_error!, style: TextStyle(color: c.brandAccent, fontWeight: FontWeight.w600)),
                    )
                  else if (_loading && _allFilas.isEmpty)
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 48),
                      child: Center(child: CircularProgressIndicator()),
                    )
                  else if (visibles.isEmpty)
                    PesaCard(
                      padding: const EdgeInsets.all(24),
                      child: Center(
                        child: Text(
                          'No hay registros para los filtros seleccionados.',
                          style: TextStyle(color: c.textSecondary, fontSize: 13.5),
                        ),
                      ),
                    )
                  else if (coverMode)
                    ..._buildCoverCards(context, porFecha)
                  else
                    ..._buildUnfoldedTables(context, porFecha),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildKpiGrid(BuildContext context, bool coverMode) {
    final c = PesaColors.of(context);
    final items = [
      ('factura', 'Pend. Factura', _kpis['pendientes_factura'] ?? 0),
      ('cert_bs', 'Cert. B&S Pend.', _kpis['certificados_bs_pendientes'] ?? 0),
      ('confirmacion', 'Sin Confirmar', _kpis['sin_confirmar_os'] ?? 0),
      ('escaneo', 'Falta Escaneo', _kpis['faltan_escaneo'] ?? 0),
    ];

    return LayoutBuilder(
      builder: (ctx, box) {
        final int cols = coverMode ? 2 : 4;
        const double gap = 8.0;
        final double w = (box.maxWidth - gap * (cols - 1)) / cols;
        return Wrap(
          spacing: gap,
          runSpacing: gap,
          children: items.map((it) {
            final active = _kpiFilter == it.$1;
            return InkWell(
              borderRadius: BorderRadius.circular(10),
              onTap: () => setState(() => _kpiFilter = active ? '' : it.$1),
              child: Container(
                width: w,
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                decoration: BoxDecoration(
                  color: active ? c.surfaceMuted : c.surface,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(
                    color: active ? c.brandAccent : c.border,
                    width: active ? 1.8 : 1,
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      it.$2.toUpperCase(),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 10,
                        fontWeight: FontWeight.w600,
                        color: c.textSecondary,
                        letterSpacing: 0.4,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      '${it.$3}',
                      style: TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.w700,
                        color: c.textPrimary,
                        fontFeatures: const [FontFeature.tabularFigures()],
                      ),
                    ),
                  ],
                ),
              ),
            );
          }).toList(),
        );
      },
    );
  }

  Widget _buildFilterBar(BuildContext context, bool coverMode) {
    final c = PesaColors.of(context);
    return PesaCard(
      padding: const EdgeInsets.all(10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: [
                for (final p in const [
                  ('hoy', 'Hoy'),
                  ('semana', 'Semana'),
                  ('mes', 'Este Mes'),
                  ('todo', 'Todo'),
                ]) ...[
                  ChoiceChip(
                    label: Text(p.$2),
                    selected: _preset == p.$1,
                    selectedColor: c.brandAccent,
                    showCheckmark: false,
                    labelStyle: TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w600,
                      color: _preset == p.$1 ? Colors.white : c.textPrimary,
                    ),
                    backgroundColor: c.surfaceMuted,
                    side: BorderSide(color: _preset == p.$1 ? c.brandAccent : c.border),
                    onSelected: (_) {
                      setState(() => _preset = p.$1);
                      if (widget.initialFilas == null) _cargarDatos();
                    },
                  ),
                  const SizedBox(width: 6),
                ],
                FilterChip(
                  label: const Text('Solo pendientes'),
                  selected: _soloPendientes,
                  selectedColor: c.surfaceElevated,
                  checkmarkColor: c.brandAccent,
                  labelStyle: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                    color: _soloPendientes ? c.brandAccent : c.textPrimary,
                  ),
                  backgroundColor: c.surfaceMuted,
                  side: BorderSide(color: _soloPendientes ? c.brandAccent : c.border),
                  onSelected: (v) => setState(() => _soloPendientes = v),
                ),
              ],
            ),
          ),
          const SizedBox(height: 8),
          TextField(
            controller: _searchCtrl,
            decoration: InputDecoration(
              isDense: true,
              prefixIcon: Icon(Icons.search_rounded, size: 18, color: c.textSecondary),
              hintText: 'Buscar empresa, folio, servicio, responsable...',
              suffixIcon: _searchQuery.isNotEmpty
                  ? IconButton(
                      icon: Icon(Icons.close_rounded, size: 16, color: c.textSecondary),
                      onPressed: () {
                        _searchCtrl.clear();
                        setState(() => _searchQuery = '');
                      },
                    )
                  : null,
            ),
            onChanged: (val) {
              _searchDebounce?.cancel();
              _searchDebounce = Timer(const Duration(milliseconds: 250), () {
                if (mounted) setState(() => _searchQuery = val);
              });
            },
          ),
        ],
      ),
    );
  }

  /// Celda monocromática Apple/Linear para Factura y Cert. B&S (0 píldoras pastel).
  Widget _monoStatusCell(
    BuildContext context, {
    required String label,
    required String kind, // 'pendiente' | 'ok' | 'na'
    String? prefixLabel,
    VoidCallback? onTap,
  }) {
    final c = PesaColors.of(context);
    final Color txtPrimary = c.isDark ? const Color(0xFFF5F5F7) : const Color(0xFF1D1D1F);
    final Color dotRed = c.isDark ? const Color(0xFFF03E55) : const Color(0xFFC8102E);
    const Color txtNa = Color(0xFF8E8E93);

    Widget content;
    if (kind == 'pendiente') {
      content = Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (prefixLabel != null) ...[
            Text(
              '$prefixLabel ',
              style: TextStyle(fontSize: 11.5, color: c.textSecondary),
            ),
          ],
          Container(
            width: 6,
            height: 6,
            decoration: BoxDecoration(color: dotRed, shape: BoxShape.circle),
          ),
          const SizedBox(width: 6),
          Flexible(
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: txtPrimary),
            ),
          ),
        ],
      );
    } else if (kind == 'na') {
      content = Text(
        prefixLabel != null ? '$prefixLabel N/A' : 'N/A',
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w400, color: txtNa),
      );
    } else {
      content = Text(
        prefixLabel != null ? '$prefixLabel $label' : label,
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: txtPrimary),
      );
    }

    if (onTap == null) return content;
    return InkWell(
      borderRadius: BorderRadius.circular(6),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
        child: content,
      ),
    );
  }

  /// Checkbox minimalista centrado para Confirmación de OS (0 píldora amarilla).
  Widget _monoConfirmCheckbox(
    BuildContext context, {
    required bool checked,
    String tooltip = '',
    String? trailingLabel,
    required VoidCallback onTap,
  }) {
    final c = PesaColors.of(context);
    final Color fillChecked = c.isDark ? const Color(0xFFF5F5F7) : const Color(0xFF1D1D1F);
    final Color iconChecked = c.isDark ? const Color(0xFF111113) : Colors.white;
    final Color brdUnchecked = c.isDark ? const Color(0xFF48484A) : const Color(0xFFD2D2D7);

    final box = Container(
      width: 18,
      height: 18,
      decoration: BoxDecoration(
        color: checked ? fillChecked : Colors.transparent,
        borderRadius: BorderRadius.circular(4),
        border: Border.all(
          color: checked ? fillChecked : brdUnchecked,
          width: 1.4,
        ),
      ),
      child: checked
          ? Icon(Icons.check_rounded, size: 13, color: iconChecked)
          : null,
    );

    final inner = InkWell(
      borderRadius: BorderRadius.circular(6),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
        child: trailingLabel == null
            ? box
            : Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  box,
                  const SizedBox(width: 6),
                  Text(
                    trailingLabel,
                    style: TextStyle(
                      fontSize: 12,
                      fontWeight: checked ? FontWeight.w600 : FontWeight.w400,
                      color: checked ? c.textPrimary : c.textSecondary,
                    ),
                  ),
                ],
              ),
      ),
    );

    return tooltip.isNotEmpty ? Tooltip(message: tooltip, child: inner) : inner;
  }

  /// Texto tabular limpio para Escaneo (0/2 en gris o ✓ 2/2 con icono #34C759 sin caja).
  Widget _monoEscaneoCell(
    BuildContext context, {
    required bool completo,
    required String label,
    String? prefixLabel,
    required VoidCallback onTap,
  }) {
    final c = PesaColors.of(context);
    final Color txtPrimary = c.isDark ? const Color(0xFFF5F5F7) : const Color(0xFF1D1D1F);
    final Color txtMuted = c.isDark ? const Color(0xFF98989D) : const Color(0xFF6E6E73);

    return InkWell(
      borderRadius: BorderRadius.circular(6),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (prefixLabel != null) ...[
              Text('$prefixLabel ', style: TextStyle(fontSize: 11.5, color: txtMuted)),
            ],
            if (completo) ...[
              const Icon(Icons.check_rounded, size: 13, color: Color(0xFF34C759)),
              const SizedBox(width: 4),
            ],
            Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: completo ? FontWeight.w600 : FontWeight.w400,
                color: completo ? txtPrimary : txtMuted,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ),
      ),
    );
  }

  // ── Vista Cover (< 600dp): Tarjetas compactas monocromáticas agrupadas por fecha ─
  List<Widget> _buildCoverCards(
    BuildContext context,
    Map<String, List<Map<String, dynamic>>> porFecha,
  ) {
    final c = PesaColors.of(context);
    final widgets = <Widget>[];
    for (final entry in porFecha.entries) {
      final fechaCorta = (entry.value.first['fecha_corta'] ?? entry.key).toString();
      widgets.add(
        Padding(
          padding: const EdgeInsets.only(top: 6, bottom: 8),
          child: Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: c.surfaceMuted,
                  borderRadius: BorderRadius.circular(7),
                  border: Border.all(color: c.border),
                ),
                child: Text(
                  'Fecha · $fechaCorta',
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: c.textPrimary),
                ),
              ),
              const SizedBox(width: 8),
              Text(
                '${entry.value.length} registro(s)',
                style: TextStyle(fontSize: 11.5, color: c.textSecondary),
              ),
            ],
          ),
        ),
      );

      for (final f in entry.value) {
        final factRaw = (f['factura'] ?? 'PENDIENTE').toString().trim();
        final factPend = factRaw.toUpperCase() == 'PENDIENTE';
        final factKind = factPend ? 'pendiente' : (factRaw.toUpperCase() == 'N/A' ? 'na' : 'ok');

        final certRaw = (f['certificado_bs'] ?? 'N/A').toString().trim();
        final certPend = certRaw.toUpperCase() == 'PENDIENTE';
        final certKind = certPend ? 'pendiente' : (certRaw.toUpperCase() == 'N/A' ? 'na' : 'ok');

        final confOk = f['confirmacion_os'] == true;
        final confPor = (f['confirmacion_os_por'] ?? '').toString().trim();
        final confFecha = (f['confirmacion_os_fecha'] ?? '').toString().trim();
        final confTip = confOk && confPor.isNotEmpty
            ? 'Confirmada por $confPor ($confFecha)'
            : 'Toca para confirmar OS';
        final escOk = f['check_os_escaneada'] == true;
        final escLbl = (f['check_os_escaneada_label'] ?? '0/0').toString();

        widgets.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: PesaCard(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(
                        child: Text(
                          (f['empresa'] ?? 'Sin cliente').toString(),
                          style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.textPrimary),
                        ),
                      ),
                      const SizedBox(width: 8),
                      Text(
                        '${f['cantidad_asignadas'] ?? 1} OS',
                        style: TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.w600,
                          color: c.textSecondary,
                          fontFeatures: const [FontFeature.tabularFigures()],
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 3),
                  Text(
                    '${f['folios_asignados'] ?? ''} · ${f['tipo_servicio'] ?? ''}',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary),
                  ),
                  const SizedBox(height: 2),
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          'Responsable: ${f['responsable'] ?? ''}  ·  Hechas: ${f['no_os_realizadas'] ?? 0}',
                          style: TextStyle(fontSize: 11.5, color: c.textSecondary),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      const SizedBox(width: 6),
                      InkWell(
                        borderRadius: BorderRadius.circular(6),
                        onTap: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                            ? () => _mostrarDetalleEnBlanco(f)
                            : null,
                        child: Padding(
                          padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                          child: Text(
                            'En blanco: ${f['no_os_en_blanco'] ?? 0}',
                            style: TextStyle(
                              fontSize: 11.5,
                              fontWeight: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                  ? FontWeight.w600
                                  : FontWeight.w400,
                              decoration: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                  ? TextDecoration.underline
                                  : TextDecoration.none,
                              color: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                  ? c.textPrimary
                                  : c.textSecondary,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Divider(height: 1, color: c.border),
                  const SizedBox(height: 4),
                  Wrap(
                    spacing: 10,
                    runSpacing: 2,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      _monoStatusCell(
                        context,
                        prefixLabel: 'Factura:',
                        label: factPend ? 'Pendiente' : factRaw,
                        kind: factKind,
                        onTap: () => _abrirEditorCampo(f, campo: 'factura'),
                      ),
                      _monoStatusCell(
                        context,
                        prefixLabel: 'B&S:',
                        label: certPend ? 'Pendiente' : certRaw,
                        kind: certKind,
                        onTap: () => _abrirEditorCampo(f, campo: 'cert_bs'),
                      ),
                      _monoConfirmCheckbox(
                        context,
                        checked: confOk,
                        tooltip: confTip,
                        trailingLabel: 'Confirmada',
                        onTap: () => _guardarCambio(f, {'confirmacion_os': !confOk}),
                      ),
                      _monoEscaneoCell(
                        context,
                        completo: escOk,
                        prefixLabel: 'Escaneo:',
                        label: escLbl,
                        onTap: () => _guardarCambio(f, {'check_escaneada_manual': !escOk}),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        );
      }
    }
    return widgets;
  }

  // ── Vista Desplegada / Tablet (>= 600dp): Tabla monocromática agrupada por fecha ─
  List<Widget> _buildUnfoldedTables(
    BuildContext context,
    Map<String, List<Map<String, dynamic>>> porFecha,
  ) {
    final c = PesaColors.of(context);
    final Color txtPrimary = c.isDark ? const Color(0xFFF5F5F7) : const Color(0xFF1D1D1F);
    final Color txtMuted = c.isDark ? const Color(0xFF98989D) : const Color(0xFF6E6E73);
    final widgets = <Widget>[];
    for (final entry in porFecha.entries) {
      final fechaCorta = (entry.value.first['fecha_corta'] ?? entry.key).toString();
      widgets.add(
        Padding(
          padding: const EdgeInsets.only(bottom: 14),
          child: PesaCard(
            padding: EdgeInsets.zero,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
                  decoration: BoxDecoration(
                    color: c.surfaceMuted,
                    borderRadius: const BorderRadius.vertical(top: Radius.circular(11)),
                    border: Border(bottom: BorderSide(color: c.border)),
                  ),
                  child: Text(
                    'Fecha · $fechaCorta (${entry.key})   —   ${entry.value.length} registro(s)',
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: txtPrimary),
                  ),
                ),
                SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  child: DataTable(
                    headingRowHeight: 38,
                    dataRowMinHeight: 46,
                    dataRowMaxHeight: 58,
                    horizontalMargin: 12,
                    columnSpacing: 16,
                    headingTextStyle: TextStyle(
                      fontSize: 11.5,
                      fontWeight: FontWeight.w600,
                      color: txtMuted,
                    ),
                    columns: const [
                      DataColumn(label: Text('Empresa')),
                      DataColumn(label: Text('Servicio')),
                      DataColumn(label: Text('Cant.'), numeric: true),
                      DataColumn(label: Text('Folios Asignados')),
                      DataColumn(label: Text('Responsable')),
                      DataColumn(label: Text('Factura')),
                      DataColumn(label: Text('Cert. B&S')),
                      DataColumn(label: Text('Confirmada')),
                      DataColumn(label: Text('Escaneo')),
                      DataColumn(label: Text('Hechas'), numeric: true),
                      DataColumn(label: Text('En blanco'), numeric: true),
                    ],
                    rows: entry.value.map((f) {
                      final factRaw = (f['factura'] ?? 'PENDIENTE').toString().trim();
                      final factPend = factRaw.toUpperCase() == 'PENDIENTE';
                      final factKind = factPend ? 'pendiente' : (factRaw.toUpperCase() == 'N/A' ? 'na' : 'ok');

                      final certRaw = (f['certificado_bs'] ?? 'N/A').toString().trim();
                      final certPend = certRaw.toUpperCase() == 'PENDIENTE';
                      final certKind = certPend ? 'pendiente' : (certRaw.toUpperCase() == 'N/A' ? 'na' : 'ok');

                      final confOk = f['confirmacion_os'] == true;
                      final confPor = (f['confirmacion_os_por'] ?? '').toString().trim();
                      final confFecha = (f['confirmacion_os_fecha'] ?? '').toString().trim();
                      final confTip = confOk && confPor.isNotEmpty
                          ? 'Confirmada por $confPor ($confFecha)'
                          : 'Confirmar OS';
                      final escOk = f['check_os_escaneada'] == true;
                      final escLbl = (f['check_os_escaneada_label'] ?? '0/0').toString();

                      return DataRow(
                        cells: [
                          DataCell(
                            ConstrainedBox(
                              constraints: const BoxConstraints(maxWidth: 190),
                              child: Text(
                                (f['empresa'] ?? '').toString(),
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: txtPrimary),
                              ),
                            ),
                          ),
                          DataCell(
                            Text(
                              (f['tipo_servicio'] ?? '').toString(),
                              style: TextStyle(fontSize: 12, color: txtMuted),
                            ),
                          ),
                          DataCell(
                            Text(
                              '${f['cantidad_asignadas'] ?? 0}',
                              style: TextStyle(
                                fontSize: 12.5,
                                fontWeight: FontWeight.w600,
                                color: txtPrimary,
                                fontFeatures: const [FontFeature.tabularFigures()],
                              ),
                            ),
                          ),
                          DataCell(
                            Text(
                              (f['folios_asignados'] ?? '').toString(),
                              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: txtPrimary),
                            ),
                          ),
                          DataCell(
                            Text(
                              (f['responsable'] ?? '').toString(),
                              style: TextStyle(fontSize: 12, color: txtMuted),
                            ),
                          ),
                          DataCell(
                            _monoStatusCell(
                              context,
                              label: factPend ? 'Pendiente' : factRaw,
                              kind: factKind,
                              onTap: () => _abrirEditorCampo(f, campo: 'factura'),
                            ),
                          ),
                          DataCell(
                            _monoStatusCell(
                              context,
                              label: certPend ? 'Pendiente' : certRaw,
                              kind: certKind,
                              onTap: () => _abrirEditorCampo(f, campo: 'cert_bs'),
                            ),
                          ),
                          DataCell(
                            Center(
                              child: _monoConfirmCheckbox(
                                context,
                                checked: confOk,
                                tooltip: confTip,
                                onTap: () => _guardarCambio(f, {'confirmacion_os': !confOk}),
                              ),
                            ),
                          ),
                          DataCell(
                            _monoEscaneoCell(
                              context,
                              completo: escOk,
                              label: escLbl,
                              onTap: () => _guardarCambio(f, {'check_escaneada_manual': !escOk}),
                            ),
                          ),
                          DataCell(
                            Text(
                              '${f['no_os_realizadas'] ?? 0}',
                              style: TextStyle(
                                fontSize: 12.5,
                                fontWeight: FontWeight.w600,
                                color: txtPrimary,
                                fontFeatures: const [FontFeature.tabularFigures()],
                              ),
                            ),
                          ),
                          DataCell(
                            InkWell(
                              borderRadius: BorderRadius.circular(6),
                              onTap: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                  ? () => _mostrarDetalleEnBlanco(f)
                                  : null,
                              child: Padding(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 4),
                                child: Text(
                                  '${f['no_os_en_blanco'] ?? 0}',
                                  style: TextStyle(
                                    fontSize: 12.5,
                                    fontWeight: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                        ? FontWeight.w600
                                        : FontWeight.w400,
                                    decoration: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                        ? TextDecoration.underline
                                        : TextDecoration.none,
                                    color: ((f['no_os_en_blanco'] is num ? (f['no_os_en_blanco'] as num).toInt() : 0) > 0)
                                        ? txtPrimary
                                        : txtMuted,
                                    fontFeatures: const [FontFeature.tabularFigures()],
                                  ),
                                ),
                              ),
                            ),
                          ),
                        ],
                      );
                    }).toList(),
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }
    return widgets;
  }
}
