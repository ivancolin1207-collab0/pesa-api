// lib/screens/basculas_celdas_screen.dart
// Módulo directo en menú principal: "Básculas y Celdas"
// Consulta por Cliente -> Planta -> Plataforma las celdas de carga, capacidad,
// caja de sumas y el historial cronológico de revisiones RE/OSOCC y OS (con PDF).
import 'dart:convert';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../services/api_service.dart';
import '../services/local_db_service.dart';
import '../services/metrology_helper.dart';
import '../theme/pesa_theme.dart';
import '../widgets/app_shell.dart';
import '../widgets/pesa_components.dart';

class BasculasCeldasScreen extends StatefulWidget {
  final List<Map<String, dynamic>>? initialEquipos;
  const BasculasCeldasScreen({super.key, this.initialEquipos});

  @override
  State<BasculasCeldasScreen> createState() => _BasculasCeldasScreenState();
}

class _BasculasCeldasScreenState extends State<BasculasCeldasScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  bool _loading = true;
  bool _loadingDetalle = false;
  bool _soloConCeldas = false;
  bool _offlineFallback = false;

  List<Map<String, dynamic>> _clientes = [];
  int? _clienteId;
  String? _clienteNombre;
  List<Map<String, dynamic>> _sucursales = [];
  int? _sucursalId;

  List<Map<String, dynamic>> _equipos = [];
  int _total = 0;
  Map<String, dynamic>? _selected;
  Map<String, dynamic>? _detalle;

  @override
  void initState() {
    super.initState();
    if (widget.initialEquipos != null) {
      _equipos = List<Map<String, dynamic>>.from(widget.initialEquipos!);
      _total = _equipos.length;
      _loading = false;
      if (_equipos.isNotEmpty) {
        _selected = _equipos.first;
        _detalle = _equipos.first;
      }
    } else {
      _cargarClientes();
      _cargarEquipos();
    }
  }

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _cargarClientes() async {
    try {
      final cls = await LocalDbService.instance.getCatalogoClientes();
      if (!mounted) return;
      setState(() => _clientes = cls);
    } catch (_) {}
  }

  Future<void> _onClienteChanged(int? cid) async {
    String? cname;
    List<Map<String, dynamic>> sucs = [];
    if (cid != null) {
      for (final c in _clientes) {
        final id = int.tryParse((c['id'] ?? '').toString());
        if (id == cid) {
          cname = (c['nombre'] ?? c['razon_social'] ?? '').toString();
          final rawS = c['sucursales'];
          if (rawS is List) {
            sucs = rawS.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
          }
          break;
        }
      }
      if (sucs.isEmpty) {
        try {
          sucs = await ApiService.instance.getSucursalesCliente(cid);
        } catch (_) {}
      }
    }
    if (!mounted) return;
    setState(() {
      _clienteId = cid;
      _clienteNombre = cname;
      _sucursales = sucs;
      _sucursalId = null;
    });
    _cargarEquipos();
  }

  Future<void> _cargarEquipos() async {
    setState(() => _loading = true);
    try {
      final res = await ApiService.instance.getEquipos(
        clienteId: _clienteId,
        sucursalId: _sucursalId,
        q: _searchCtrl.text.trim(),
        soloConCeldas: _soloConCeldas,
        limit: 180,
      );
      final list = (res['equipos'] is List)
          ? (res['equipos'] as List).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
          : <Map<String, dynamic>>[];

      if (list.isNotEmpty || (_total == 0 && mounted)) {
        if (!mounted) return;
        setState(() {
          _equipos = list;
          _total = int.tryParse((res['total'] ?? list.length).toString()) ?? list.length;
          _offlineFallback = false;
          _loading = false;
          if (_equipos.isNotEmpty) {
            final selId = _selected?['id'];
            _selected = _equipos.firstWhere((e) => e['id'] == selId, orElse: () => _equipos.first);
          } else {
            _selected = null;
            _detalle = null;
          }
        });
        if (_selected != null) _cargarDetalle(_selected!);
        return;
      }
    } catch (_) {}

    // Fallback offline SQLite
    try {
      final local = await LocalDbService.instance.getEquiposCliente(
        clienteId: _clienteId,
        clienteNombre: _clienteNombre,
        sucursalId: _sucursalId,
        query: _searchCtrl.text.trim(),
        soloConRevision: _soloConCeldas,
      );
      if (!mounted) return;
      setState(() {
        _equipos = local;
        _total = local.length;
        _offlineFallback = true;
        _loading = false;
        _selected = local.isNotEmpty ? local.first : null;
      });
      if (_selected != null) _cargarDetalle(_selected!);
    } catch (_) {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _cargarDetalle(Map<String, dynamic> eq) async {
    final id = int.tryParse((eq['id'] ?? '').toString()) ?? 0;
    setState(() {
      _selected = eq;
      _loadingDetalle = id > 0;
    });
    if (id <= 0) {
      setState(() {
        _detalle = eq;
        _loadingDetalle = false;
      });
      return;
    }

    Map<String, dynamic>? det;
    if (!_offlineFallback) {
      det = await ApiService.instance.getEquipoDetalle(id);
    }
    if (det == null) {
      try {
        final hist = await LocalDbService.instance.getEquipoHistorial(id);
        det = Map<String, dynamic>.from(eq)..['historial'] = hist;
      } catch (_) {
        det = Map<String, dynamic>.from(eq);
      }
    }
    if (!mounted) return;
    setState(() {
      _detalle = det;
      _loadingDetalle = false;
    });
  }

  Future<void> _abrirPdfFolio(String folio) async {
    if (folio.trim().isEmpty) return;
    try {
      final Uint8List? bytes = await ApiService.instance.fetchPdfFresco(folio.trim());
      if (!mounted) return;
      if (bytes == null || bytes.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('PDF no disponible todavía para $folio')),
        );
        return;
      }
      context.push('/pdf-viewer', extra: {'pdfBytes': bytes, 'folio': folio});
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('No se pudo abrir el PDF de $folio')),
      );
    }
  }

  String _resumenCeldasItem(Map<String, dynamic> eq) {
    final rc = (eq['resumen_celdas'] ?? '').toString().trim();
    if (rc.isNotEmpty && rc != '—') return rc;
    final parts = [
      (eq['celda_marca'] ?? '').toString().trim(),
      (eq['celda_modelo'] ?? '').toString().trim(),
    ].where((s) => s.isNotEmpty).toList();
    final cap = (eq['celda_capacidad'] ?? '').toString().trim();
    final cant = eq['celda_cantidad'];
    final sub = [
      if (cap.isNotEmpty) cap,
      if (cant != null && cant.toString() != '0') '×$cant',
    ].join(' ');
    if (parts.isEmpty && sub.isEmpty) return '—';
    return sub.isNotEmpty ? '${parts.join(' ')} ($sub)'.trim() : parts.join(' ');
  }

  void _openMobileDetailModal(Map<String, dynamic> eq) async {
    await _cargarDetalle(eq);
    if (!mounted) return;
    final c = PesaColors.of(context);
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: c.canvas,
      builder: (_) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.85,
        minChildSize: 0.5,
        maxChildSize: 0.95,
        builder: (_, sc) => SingleChildScrollView(
          controller: sc,
          padding: const EdgeInsets.all(16),
          child: _buildDetallePane(c),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final isWide = MediaQuery.of(context).size.width >= 720;

    return AppShell(
      currentRoute: '/basculas-celdas',
      child: Scaffold(
        backgroundColor: c.canvas,
        appBar: isWide
            ? null
            : AppBar(
                backgroundColor: c.surface,
                surfaceTintColor: Colors.transparent,
                elevation: 0,
                leading: IconButton(
                  icon: Icon(Icons.menu_rounded, color: c.textPrimary),
                  onPressed: () => AppShell.toggleMenu(context),
                ),
                title: const Text('Básculas y Celdas'),
                actions: [
                  IconButton(
                    icon: Icon(Icons.sync_rounded, color: c.textPrimary),
                    onPressed: _loading ? null : _cargarEquipos,
                  ),
                ],
              ),
        body: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                _buildHeader(c),
                const SizedBox(height: 12),
                _buildFilters(c, isWide),
                const SizedBox(height: 12),
                Expanded(
                  child: _loading
                      ? const Center(child: CircularProgressIndicator())
                      : _equipos.isEmpty
                          ? Center(
                              child: Text(
                                'No se encontraron plataformas o básculas con esos filtros.',
                                style: TextStyle(fontSize: 13, color: c.textSecondary),
                              ),
                            )
                          : isWide
                              ? Row(
                                  crossAxisAlignment: CrossAxisAlignment.stretch,
                                  children: [
                                    SizedBox(width: 360, child: _buildList(c, isWide: true)),
                                    const SizedBox(width: 14),
                                    Expanded(
                                      child: SingleChildScrollView(child: _buildDetallePane(c)),
                                    ),
                                  ],
                                )
                              : _buildList(c, isWide: false),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildHeader(PesaPalette c) {
    return Row(
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Básculas y Celdas por Cliente',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: c.textPrimary),
              ),
              Text(
                _offlineFallback
                    ? 'Modo local SQLite · $_total plataforma(s)'
                    : 'Expediente de celdas de carga e historial RE / OSOCC y OS · $_total plataforma(s)',
                style: TextStyle(fontSize: 12.5, color: c.textSecondary),
              ),
            ],
          ),
        ),
        IconButton(
          tooltip: 'Actualizar',
          onPressed: _loading ? null : _cargarEquipos,
          icon: Icon(Icons.refresh_rounded, color: c.textPrimary),
        ),
      ],
    );
  }

  Widget _buildFilters(PesaPalette c, bool isWide) {
    final cliItems = <DropdownMenuItem<int?>>[
      const DropdownMenuItem<int?>(value: null, child: Text('Todos los clientes')),
      ..._clientes.map((cl) {
        final id = int.tryParse((cl['id'] ?? '').toString());
        final nom = (cl['nombre'] ?? cl['razon_social'] ?? '').toString();
        return DropdownMenuItem<int?>(value: id, child: Text(nom, overflow: TextOverflow.ellipsis));
      }).where((item) => item.value != null),
    ];

    final sucItems = <DropdownMenuItem<int?>>[
      const DropdownMenuItem<int?>(value: null, child: Text('Todas las plantas')),
      ..._sucursales.map((s) {
        final id = int.tryParse((s['id'] ?? '').toString());
        final nom = (s['nombre_sucursal'] ?? s['nombre'] ?? '').toString();
        return DropdownMenuItem<int?>(value: id, child: Text(nom, overflow: TextOverflow.ellipsis));
      }).where((item) => item.value != null),
    ];

    return PesaCard(
      padding: const EdgeInsets.all(12),
      child: Column(
        children: [
          if (isWide)
            Row(
              children: [
                Expanded(
                  child: DropdownButtonFormField<int?>(
                    value: cliItems.any((i) => i.value == _clienteId) ? _clienteId : null,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'Cliente', isDense: true),
                    items: cliItems,
                    onChanged: _onClienteChanged,
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: DropdownButtonFormField<int?>(
                    value: sucItems.any((i) => i.value == _sucursalId) ? _sucursalId : null,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'Sucursal / Planta', isDense: true),
                    items: sucItems,
                    onChanged: (v) {
                      setState(() => _sucursalId = v);
                      _cargarEquipos();
                    },
                  ),
                ),
                const SizedBox(width: 10),
                FilterChip(
                  selected: _soloConCeldas,
                  label: const Text('Con rev. de celdas'),
                  onSelected: (v) {
                    setState(() => _soloConCeldas = v);
                    _cargarEquipos();
                  },
                ),
              ],
            )
          else ...[
            DropdownButtonFormField<int?>(
              value: cliItems.any((i) => i.value == _clienteId) ? _clienteId : null,
              isExpanded: true,
              decoration: const InputDecoration(labelText: 'Cliente', isDense: true),
              items: cliItems,
              onChanged: _onClienteChanged,
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                Expanded(
                  child: DropdownButtonFormField<int?>(
                    value: sucItems.any((i) => i.value == _sucursalId) ? _sucursalId : null,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'Planta', isDense: true),
                    items: sucItems,
                    onChanged: (v) {
                      setState(() => _sucursalId = v);
                      _cargarEquipos();
                    },
                  ),
                ),
                const SizedBox(width: 8),
                FilterChip(
                  selected: _soloConCeldas,
                  label: const Text('Celdas RE'),
                  onSelected: (v) {
                    setState(() => _soloConCeldas = v);
                    _cargarEquipos();
                  },
                ),
              ],
            ),
          ],
          const SizedBox(height: 8),
          TextField(
            controller: _searchCtrl,
            onSubmitted: (_) => _cargarEquipos(),
            decoration: InputDecoration(
              hintText: 'Buscar plataforma/ID, serie, marca, modelo de celda o folio RE...',
              prefixIcon: const Icon(Icons.search_rounded, size: 18),
              suffixIcon: IconButton(
                icon: const Icon(Icons.arrow_forward_rounded, size: 18),
                onPressed: _cargarEquipos,
              ),
              isDense: true,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildList(PesaPalette c, {required bool isWide}) {
    return PesaCard(
      padding: const EdgeInsets.all(10),
      child: ListView.separated(
        itemCount: _equipos.length,
        separatorBuilder: (_, __) => const SizedBox(height: 6),
        itemBuilder: (_, i) {
          final eq = _equipos[i];
          final sel = isWide && _selected?['id'] == eq['id'];
          final hasRev = (eq['ultima_revision_folio'] ?? '').toString().isNotEmpty;
          final plat = (eq['id_equipo'] ?? eq['numero_serie'] ?? 'Plataforma').toString();
          return InkWell(
            borderRadius: BorderRadius.circular(8),
            onTap: () => isWide ? _cargarDetalle(eq) : _openMobileDetailModal(eq),
            child: Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: sel ? c.surfaceElevated : c.surface,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: sel ? c.brandAccent : c.border),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Container(
                        width: 7,
                        height: 7,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: hasRev ? c.dotGreen : c.dotNeutral,
                        ),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          '$plat · ${eq['cliente_nombre'] ?? ''}',
                          style: TextStyle(fontWeight: FontWeight.w700, color: c.textPrimary, fontSize: 13),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 3),
                  Text(
                    '${eq['marca'] ?? '—'} ${eq['modelo'] ?? ''} · Cap: ${eq['capacidad_max'] ?? '—'} · Ubic: ${eq['ubicacion'] ?? '—'}',
                    style: TextStyle(fontSize: 12, color: c.textSecondary),
                  ),
                  if (extraerIntervalosDeMapa(eq).esMulti && extraerIntervalosDeMapa(eq).intervalos.isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 2, bottom: 2),
                      child: Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: c.brandSoft,
                              borderRadius: BorderRadius.circular(5),
                            ),
                            child: Text(
                              'Multi-intervalo',
                              style: TextStyle(fontSize: 10.5, fontWeight: FontWeight.w700, color: c.brandAccent),
                            ),
                          ),
                          const SizedBox(width: 6),
                          Expanded(
                            child: Text(
                              formatearResumenIntervalos(
                                extraerIntervalosDeMapa(eq).intervalos,
                                unidad: (eq['unidad'] ?? 'kg').toString(),
                                compacto: true,
                              ),
                              style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: c.textSecondary),
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                        ],
                      ),
                    ),
                  Text(
                    'Celdas: ${_resumenCeldasItem(eq)}'
                    '${hasRev ? "  ·  Rev: ${eq['ultima_revision_folio']}" : ""}',
                    style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildDetallePane(PesaPalette c) {
    final det = _detalle ?? _selected;
    if (det == null) {
      return PesaCard(
        padding: const EdgeInsets.all(24),
        child: Center(
          child: Text('Selecciona una plataforma para ver sus celdas y revisiones.', style: TextStyle(color: c.textSecondary)),
        ),
      );
    }

    final hist = (det['historial'] is List)
        ? (det['historial'] as List).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
        : <Map<String, dynamic>>[];
    final revCeldas = hist.where((h) => ['RE', 'OSOCC', 'OSOB'].contains((h['tipo_doc'] ?? '').toString().toUpperCase())).toList();
    final ordServ = hist.where((h) => !['RE', 'OSOCC', 'OSOB'].contains((h['tipo_doc'] ?? '').toString().toUpperCase())).toList();

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PesaCard(
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '${det['id_equipo'] ?? det['numero_serie'] ?? 'Plataforma'} — ${det['cliente_nombre'] ?? ''}',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: c.textPrimary),
              ),
              const SizedBox(height: 4),
              Text(
                'Planta: ${det['sucursal_nombre'] ?? '—'}  ·  Ubicación: ${det['ubicacion'] ?? '—'}  ·  Serie: ${det['numero_serie'] ?? '—'}',
                style: TextStyle(fontSize: 12, color: c.textSecondary),
              ),
              const Divider(height: 18),
              _kvRow(c, 'Báscula / Indicador', '${det['marca'] ?? '—'} ${det['modelo'] ?? ''} (Cap: ${det['capacidad_max'] ?? '—'}, d: ${det['division_min'] ?? '—'})'),
              if (extraerIntervalosDeMapa(det).esMulti && extraerIntervalosDeMapa(det).intervalos.isNotEmpty)
                _kvRow(
                  c,
                  'Intervalos (Multi)',
                  formatearResumenIntervalos(
                    extraerIntervalosDeMapa(det).intervalos,
                    unidad: (det['unidad'] ?? 'kg').toString(),
                  ),
                ),
              _kvRow(c, 'Celdas de Carga', _resumenCeldasItem(det)),
              _kvRow(c, 'Caja de Sumas', '${det['caja_sumas_marca'] ?? ''} ${det['caja_sumas_modelo'] ?? '—'}'.trim()),
              _kvRow(
                c,
                'Última Revisión Celdas',
                '${det['ultima_revision_folio'] ?? 'Sin revisión'} · ${det['ultima_revision_fecha'] ?? '—'} · ${det['ultima_revision_tecnico'] ?? '—'}',
              ),
            ],
          ),
        ),
        const SizedBox(height: 12),
        if (_loadingDetalle)
          const Padding(
            padding: EdgeInsets.all(16),
            child: Center(child: CircularProgressIndicator()),
          )
        else ...[
          _buildHistorialSection(c, 'Revisiones de Celdas RE / OSOCC (${revCeldas.length})', revCeldas),
          const SizedBox(height: 12),
          _buildHistorialSection(c, 'Órdenes de Servicio OS / RMA (${ordServ.length})', ordServ),
        ],
      ],
    );
  }

  Widget _kvRow(PesaPalette c, String label, String val) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 5),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 145,
            child: Text(label, style: TextStyle(fontSize: 12, color: c.textSecondary)),
          ),
          Expanded(
            child: Text(val, style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary)),
          ),
        ],
      ),
    );
  }

  Widget _buildHistorialSection(PesaPalette c, String title, List<Map<String, dynamic>> items) {
    return PesaCard(
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(title, style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.textPrimary)),
          const SizedBox(height: 8),
          if (items.isEmpty)
            Text('Sin registros en esta sección.', style: TextStyle(fontSize: 12, color: c.textSecondary))
          else
            ...items.map((ev) {
              final folio = (ev['folio'] ?? '').toString();
              dynamic detRaw = ev['detalle_celdas'] ?? ev['detalle_celdas_json'] ?? ev['celdas_snapshot'];
              Map<String, dynamic> detMap = {};
              if (detRaw is Map) {
                detMap = Map<String, dynamic>.from(detRaw);
              } else if (detRaw is String && detRaw.trim().startsWith('{')) {
                try {
                  final dec = jsonDecode(detRaw);
                  if (dec is Map) detMap = Map<String, dynamic>.from(dec);
                } catch (_) {}
              }
              final lect = (detMap['lecturas_ohms'] is List) ? detMap['lecturas_ohms'] as List : const [];

              return Container(
                margin: const EdgeInsets.only(bottom: 8),
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: c.surfaceElevated,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: c.border),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            '${ev['fecha'] ?? '—'} · $folio · ${ev['tecnico_nombre'] ?? '—'}',
                            style: TextStyle(fontWeight: FontWeight.w700, fontSize: 12.5, color: c.textPrimary),
                          ),
                        ),
                        if (folio.isNotEmpty)
                          TextButton.icon(
                            onPressed: () => _abrirPdfFolio(folio),
                            icon: const Icon(Icons.picture_as_pdf_outlined, size: 16),
                            label: const Text('Ver PDF'),
                          ),
                      ],
                    ),
                    if ((ev['resumen_tecnico'] ?? '').toString().trim().isNotEmpty)
                      Text(
                        ev['resumen_tecnico'].toString(),
                        style: TextStyle(fontSize: 12, color: c.textSecondary),
                      ),
                    if (lect.isNotEmpty) ...[
                      const SizedBox(height: 6),
                      Text(
                        'Lecturas registradas: ${lect.length} parámetros eléctricos (Ohms/mV)',
                        style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                      ),
                    ],
                  ],
                ),
              );
            }),
        ],
      ),
    );
  }
}
