import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:open_filex/open_filex.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signature/signature.dart';

import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../services/local_db_service.dart';
import '../services/pdf_service.dart';
import '../services/sync_service.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../utils/fechas_trazabilidad.dart';
import '../utils/osoi_helper.dart';
import '../utils/re_validator.dart';
import '../utils/signature_png_exporter.dart';
import '../widgets/cliente_correo_poka_yoke.dart';
import '../widgets/nombre_recibe.dart';
import '../widgets/pesa_components.dart';
import '../widgets/signature_shield.dart';
import 'pdf_preview_aprobacion_screen.dart';

class OsoiFormScreen extends StatefulWidget {
  final Map<String, dynamic> orden;
  const OsoiFormScreen({super.key, required this.orden});

  @override
  State<OsoiFormScreen> createState() => _OsoiFormScreenState();
}

class _OsoiFormScreenState extends State<OsoiFormScreen> {
  static const Color _pesaRed = PesaColors.brand;

  String _origenTipo = 'Cliente'; // 'Cliente' | 'Stock'
  final _clienteDestinoCtrl = TextEditingController();
  final _ordenServicioRefCtrl = TextEditingController();
  final _obsGenCtrl = TextEditingController();

  // Multi-Indicador (1..50)
  List<Map<String, dynamic>> _indicadores = [];
  int _indActivoIdx = 0;
  bool _sincronizandoUi = false;
  final _baseMarcaCtrl = TextEditingController();
  final _baseModeloCtrl = TextEditingController();

  // Campos del indicador activo
  final _marcaCtrl = TextEditingController();
  final _modeloCtrl = TextEditingController();
  final _serieCtrl = TextEditingController();
  final _tagCtrl = TextEditingController();
  String _gabinete = 'Inoxidable';
  final Map<String, String> _inspeccionFisica = {
    for (final it in kOsoiInspeccionFisicaItems) it['key']!: 'OK',
  };
  final _alimCtrl = TextEditingController();
  String _estadoBateria = 'N/A';
  final _excitacionCtrl = TextEditingController();
  String _simuladorMv = 'Estable';
  String _revisionPcb = 'Limpia / OK';
  String _comPuertos = 'N/A';
  final _puertosDetalleCtrl = TextEditingController(text: 'RS-232 / RS-485 / Ethernet / 4-20 mA');
  String _dictamen = 'APTO / OPERATIVO';
  final _fallaObsCtrl = TextEditingController();
  final _refaccionesCtrl = TextEditingController();

  // Firmas y correo
  final _tecNombreCtrl = TextEditingController();
  final _tecPuestoCtrl = TextEditingController(text: 'Técnico de Servicio');
  final _cliNombreCtrl = TextEditingController();
  final _cliPuestoCtrl = TextEditingController();
  late final ClienteCorreoController _correoCtrl =
      ClienteCorreoController(esOpcional: _origenTipo == 'Stock');
  List<String> _contactosSugeridos = [];

  final _sigClienteCtrl = SignatureController(
    penStrokeWidth: 2.5,
    penColor: PesaColors.signatureInk,
    exportPenColor: PesaColors.signatureInk,
    exportBackgroundColor: PesaColors.signatureCanvas,
  );
  final _sigTecnicoCtrl = SignatureController(
    penStrokeWidth: 2.5,
    penColor: PesaColors.signatureInk,
    exportPenColor: PesaColors.signatureInk,
    exportBackgroundColor: PesaColors.signatureCanvas,
  );

  Uint8List? _firmaTecPre;
  bool _usarFirmaPre = false;
  bool _guardando = false;
  bool _vistaPreviaAprobada = false;
  bool _cargandoInicial = true;
  bool _finalizadaExitosamente = false;
  Timer? _autoSaveDebounce;
  final GlobalKey _firmaSectionKey = GlobalKey();
  Map<String, dynamic> _datosCombinados = {};
  Set<String> _missingFieldKeys = <String>{};
  final Map<String, GlobalKey> _fieldKeys = {
    'cliente_destino': GlobalKey(),
    'marca': GlobalKey(),
    'modelo': GlobalKey(),
    'serie': GlobalKey(),
  };

  @override
  void initState() {
    super.initState();
    for (final c in <TextEditingController>[
      _clienteDestinoCtrl,
      _ordenServicioRefCtrl,
      _obsGenCtrl,
      _marcaCtrl,
      _modeloCtrl,
      _serieCtrl,
      _tagCtrl,
      _alimCtrl,
      _excitacionCtrl,
      _puertosDetalleCtrl,
      _fallaObsCtrl,
      _refaccionesCtrl,
      _tecNombreCtrl,
      _tecPuestoCtrl,
      _cliNombreCtrl,
      _cliPuestoCtrl,
    ]) {
      c.addListener(_programarAutoGuardado);
    }
    _cargarDatos();
  }

  @override
  void dispose() {
    _autoSaveDebounce?.cancel();
    for (final c in <TextEditingController>[
      _clienteDestinoCtrl,
      _ordenServicioRefCtrl,
      _obsGenCtrl,
      _baseMarcaCtrl,
      _baseModeloCtrl,
      _marcaCtrl,
      _modeloCtrl,
      _serieCtrl,
      _tagCtrl,
      _alimCtrl,
      _excitacionCtrl,
      _puertosDetalleCtrl,
      _fallaObsCtrl,
      _refaccionesCtrl,
      _tecNombreCtrl,
      _tecPuestoCtrl,
      _cliNombreCtrl,
      _cliPuestoCtrl,
    ]) {
      c.dispose();
    }
    _sigClienteCtrl.dispose();
    _sigTecnicoCtrl.dispose();
    _correoCtrl.dispose();
    super.dispose();
  }

  void _programarAutoGuardado() {
    if (_cargandoInicial || _finalizadaExitosamente || _sincronizandoUi) return;
    _autoSaveDebounce?.cancel();
    _autoSaveDebounce = Timer(const Duration(milliseconds: 350), guardarBorrador);
  }

  String _pick(Map<String, dynamic> m, List<String> keys, [String def = '']) {
    for (final k in keys) {
      final v = m[k];
      if (v != null) {
        final s = v.toString().trim();
        if (s.isNotEmpty && s.toLowerCase() != 'null' && s.toLowerCase() != 'none') {
          return s;
        }
      }
    }
    return def;
  }

  void _sincronizarUiHaciaActivo() {
    if (_indicadores.isEmpty || _indActivoIdx < 0 || _indActivoIdx >= _indicadores.length) return;
    final ind = _indicadores[_indActivoIdx];
    ind['numero'] = _indActivoIdx + 1;
    ind['marca'] = _marcaCtrl.text.trim();
    ind['modelo'] = _modeloCtrl.text.trim();
    ind['serie'] = _serieCtrl.text.trim();
    ind['tag_bascula'] = _tagCtrl.text.trim();
    ind['gabinete'] = _gabinete;
    ind['inspeccion_fisica'] = Map<String, String>.from(_inspeccionFisica);
    ind['alimentacion_medida'] = _alimCtrl.text.trim();
    ind['estado_bateria'] = _estadoBateria;
    ind['voltaje_excitacion'] = _excitacionCtrl.text.trim();
    ind['prueba_simulador_mv'] = _simuladorMv;
    ind['revision_pcb'] = _revisionPcb;
    ind['comunicacion_puertos'] = _comPuertos;
    ind['puertos_detalle'] = _puertosDetalleCtrl.text.trim();
    ind['estado_dictamen'] = _dictamen;
    ind['falla_observacion'] = _fallaObsCtrl.text.trim();
    ind['refacciones_requeridas'] = _refaccionesCtrl.text.trim();
  }

  void _cargarIndicadorEnUi(int idx) {
    if (idx < 0 || idx >= _indicadores.length) return;
    _sincronizandoUi = true;
    try {
      _indActivoIdx = idx;
      final ind = _indicadores[idx];
      _marcaCtrl.text = (ind['marca'] ?? '').toString();
      _modeloCtrl.text = (ind['modelo'] ?? '').toString();
      _serieCtrl.text = (ind['serie'] ?? '').toString();
      _tagCtrl.text = (ind['tag_bascula'] ?? '').toString();
      _gabinete = kOsoiGabinetes.contains(ind['gabinete']) ? ind['gabinete'].toString() : 'Inoxidable';
      final inspRaw = ind['inspeccion_fisica'] is Map
          ? Map<String, dynamic>.from(ind['inspeccion_fisica'] as Map)
          : <String, dynamic>{};
      for (final it in kOsoiInspeccionFisicaItems) {
        final k = it['key']!;
        final val = (inspRaw[k] ?? 'OK').toString();
        _inspeccionFisica[k] = kOsoiEstadosFisicos.contains(val) ? val : 'OK';
      }
      _alimCtrl.text = (ind['alimentacion_medida'] ?? '').toString();
      _estadoBateria = kOsoiEstadoBateriaOpts.contains(ind['estado_bateria']) ? ind['estado_bateria'].toString() : 'N/A';
      _excitacionCtrl.text = (ind['voltaje_excitacion'] ?? '').toString();
      _simuladorMv = kOsoiSimuladorOpts.contains(ind['prueba_simulador_mv']) ? ind['prueba_simulador_mv'].toString() : 'Estable';
      _revisionPcb = kOsoiPcbOpts.contains(ind['revision_pcb']) ? ind['revision_pcb'].toString() : 'Limpia / OK';
      _comPuertos = kOsoiPuertosOpts.contains(ind['comunicacion_puertos']) ? ind['comunicacion_puertos'].toString() : 'N/A';
      _puertosDetalleCtrl.text = (ind['puertos_detalle'] ?? 'RS-232 / RS-485 / Ethernet / 4-20 mA').toString();
      _dictamen = kOsoiDictamenes.contains(ind['estado_dictamen']) ? ind['estado_dictamen'].toString() : 'APTO / OPERATIVO';
      _fallaObsCtrl.text = (ind['falla_observacion'] ?? '').toString();
      _refaccionesCtrl.text = (ind['refacciones_requeridas'] ?? '').toString();
    } finally {
      _sincronizandoUi = false;
    }
  }

  Future<Map<String, dynamic>?> obtenerBorrador(String folio) async {
    if (folio.isEmpty) return null;
    try {
      final db = await LocalDbService.instance.database;
      await db.execute('''
        CREATE TABLE IF NOT EXISTS borradores_captura (
          folio_os TEXT PRIMARY KEY,
          draft_json TEXT NOT NULL,
          updated_at TEXT NOT NULL
        )
      ''');
      final rows = await db.query('borradores_captura', where: 'folio_os = ?', whereArgs: [folio], limit: 1);
      if (rows.isNotEmpty) {
        final raw = (rows.first['draft_json'] ?? '').toString();
        if (raw.isNotEmpty) {
          return Map<String, dynamic>.from(jsonDecode(raw) as Map);
        }
      }
    } catch (_) {}
    return null;
  }

  Future<void> _cargarDatos() async {
    final bool modoRecabar = SyncService.esModoRecabarFirmaParaUsuario(widget.orden);
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString().trim();

    if (!modoRecabar) {
      final prefs = await SharedPreferences.getInstance();
      final b64 = prefs.getString('firma_tecnico_b64');
      if (b64 != null && b64.isNotEmpty) {
        try {
          final clean = b64.contains(',') ? b64.split(',').last : b64;
          _firmaTecPre = base64Decode(clean);
          _usarFirmaPre = true;
        } catch (_) {}
      }
    }

    final merged = Map<String, dynamic>.from(widget.orden);
    if (folio.isNotEmpty) {
      try {
        final dbRow = await LocalDbService.instance.getOsByFolio(folio);
        if (dbRow != null) {
          for (final e in dbRow.entries) {
            if (e.value != null && e.value.toString().trim().isNotEmpty) {
              merged[e.key] = e.value;
            }
          }
        }
      } catch (_) {}
    }

    if (modoRecabar) {
      var origSig = (merged['firma_tecnico'] ?? merged['firma_tecnico_b64'])?.toString().trim();
      if ((origSig == null || origSig.length <= 50) && folio.isNotEmpty) {
        try {
          final srv = await ApiService.instance.obtenerFirmaTecnicoOrden(folio);
          final s = (srv?['firma_tecnico'] ?? '').toString().trim();
          if (s.length > 50) {
            origSig = s;
            await LocalDbService.instance.actualizarFirmaTecnicoLocal(folio, s);
          }
        } catch (_) {}
      }
      if (origSig != null && origSig.length > 50) {
        try {
          final clean = origSig.contains(',') ? origSig.split(',').last : origSig;
          _firmaTecPre = base64Decode(clean);
          _usarFirmaPre = true;
        } catch (_) {}
      }
    }

    void unpackJson(dynamic raw) {
      if (raw == null) return;
      try {
        final parsed = raw is String ? Map<String, dynamic>.from(jsonDecode(raw) as Map) : Map<String, dynamic>.from(raw as Map);
        for (final e in parsed.entries) {
          if (e.value != null && e.value.toString().trim().isNotEmpty) {
            merged[e.key] = e.value;
          }
        }
      } catch (_) {}
    }

    unpackJson(widget.orden['datos_tecnicos_json']);
    unpackJson(merged['datos_tecnicos_json']);

    final draft = await obtenerBorrador(folio);
    if (draft != null) {
      for (final e in draft.entries) {
        if (e.value != null) merged[e.key] = e.value;
      }
    }
    _datosCombinados = merged;

    final origRaw = _pick(merged, ['origen', 'destino_celda', 'destino_tipo']).toUpperCase();
    final cliVal = _pick(merged, ['cliente_destino', 'cliente', 'razon_social', 'cliente_nombre', 'ubicacion']);
    if (origRaw.contains('STOCK') ||
        origRaw.contains('LAB') ||
        origRaw.contains('TALLER') ||
        cliVal.toLowerCase().contains('stock') ||
        cliVal.toLowerCase().contains('laboratorio') ||
        cliVal.isEmpty) {
      _origenTipo = 'Stock';
      _clienteDestinoCtrl.text = cliVal.isNotEmpty ? cliVal : 'Stock / Laboratorio Interno Básculas PESA';
    } else {
      _origenTipo = 'Cliente';
      _clienteDestinoCtrl.text = cliVal;
    }

    _ordenServicioRefCtrl.text = _pick(merged, ['orden_servicio_ref', 'ref_orden', 'orden_servicio']);
    _obsGenCtrl.text = _pick(merged, ['observaciones', 'observaciones_tecnicas']);

    _indicadores = normalizarIndicadoresOsoi(
      merged,
      baseMarca: _pick(merged, ['base_marca', 'marca']),
      baseModelo: _pick(merged, ['base_modelo', 'modelo']),
    );
    _baseMarcaCtrl.text = (_indicadores.first['marca'] ?? '').toString();
    _baseModeloCtrl.text = (_indicadores.first['modelo'] ?? '').toString();
    _cargarIndicadorEnUi(0);

    final tecDef = AuthService.usuarioActual?.nombre ?? _pick(merged, ['tecnico', 'tecnico_nombre']);
    _tecNombreCtrl.text = _pick(merged, ['tecnico', 'tecnico_nombre'], tecDef);
    _tecPuestoCtrl.text = _pick(merged, ['puesto_tecnico'], 'Técnico de Servicio');
    _cliNombreCtrl.text = _pick(merged, ['nombre_receptor', 'firma_cliente_nombre', 'nombre_ing']);
    _cliPuestoCtrl.text = _pick(merged, ['puesto_receptor', 'area_puesto_cliente', 'puesto_ing']);

    _correoCtrl.esOpcional = _origenTipo == 'Stock';
    await _correoCtrl.inicializarDesdeOrden(merged);

    if (_clienteDestinoCtrl.text.trim().isNotEmpty && _origenTipo == 'Cliente') {
      try {
        final sugs = await LocalDbService.instance.getContactosPlanta(
          cliente: _clienteDestinoCtrl.text.trim(),
          planta: _clienteDestinoCtrl.text.trim(),
        );
        _contactosSugeridos = sugs;
      } catch (_) {}
    }

    if (mounted) {
      setState(() => _cargandoInicial = false);
    }
  }

  Map<String, dynamic> _construirPayload({
    String? fechaEjecucionHoy,
    String? firmaTecB64,
    String? firmaCliB64,
    String? correoCliente,
  }) {
    _sincronizarUiHaciaActivo();
    final ind0 = _indicadores.isNotEmpty ? _indicadores.first : <String, dynamic>{};
    final payload = <String, dynamic>{
      ..._datosCombinados,
      'folio': (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString(),
      'folio_os': (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString(),
      'tipo_documento': 'OSOI',
      'tipo_servicio': 'Revisión Indicadores',
      'origen': _origenTipo.toUpperCase(),
      'destino_tipo': _origenTipo,
      'cliente_destino': _clienteDestinoCtrl.text.trim(),
      'cliente': _clienteDestinoCtrl.text.trim(),
      'ubicacion': _clienteDestinoCtrl.text.trim(),
      'orden_servicio_ref': _ordenServicioRefCtrl.text.trim(),
      'cantidad_indicadores': _indicadores.length,
      'cantidad_equipos': _indicadores.length,
      'indicadores': _indicadores,
      'partidas_json': jsonEncode(_indicadores),
      'marca': (ind0['marca'] ?? '').toString(),
      'modelo': (ind0['modelo'] ?? '').toString(),
      'ns': (ind0['serie'] ?? '').toString(),
      'serie': (ind0['serie'] ?? '').toString(),
      'id_equipo': (ind0['tag_bascula'] ?? '').toString(),
      'tag_bascula': (ind0['tag_bascula'] ?? '').toString(),
      'dictamen': (ind0['estado_dictamen'] ?? 'APTO / OPERATIVO').toString(),
      'observaciones': _obsGenCtrl.text.trim(),
      'observaciones_tecnicas': _obsGenCtrl.text.trim(),
      'tecnico': _tecNombreCtrl.text.trim(),
      'tecnico_nombre': _tecNombreCtrl.text.trim(),
      'puesto_tecnico': _tecPuestoCtrl.text.trim(),
      'nombre_receptor': _cliNombreCtrl.text.trim(),
      'firma_cliente_nombre': _cliNombreCtrl.text.trim(),
      'puesto_receptor': _cliPuestoCtrl.text.trim(),
      'area_puesto_cliente': _cliPuestoCtrl.text.trim(),
    };
    if (correoCliente != null) {
      payload['correo_cliente'] = correoCliente;
      payload['correo_destino'] = correoCliente;
    }
    if (fechaEjecucionHoy != null) {
      final fechaServPreservada = resolverFechaServicioPreservada(payload, fallback: fechaEjecucionHoy);
      payload['fecha_creacion_logistica'] ??= payload['fecha'];
      payload['fecha'] = fechaServPreservada;
      payload['fecha_servicio'] = fechaServPreservada;
      payload['fecha_cierre'] = DateTime.now().toIso8601String();
    }
    if (firmaTecB64 != null && firmaTecB64.isNotEmpty) {
      payload['firma_tecnico'] = firmaTecB64;
      payload['firma_tecnico_b64'] = firmaTecB64;
    }
    if (firmaCliB64 != null && firmaCliB64.isNotEmpty) {
      payload['firma_cliente'] = firmaCliB64;
      payload['firma_receptor_b64'] = firmaCliB64;
    }
    if (SyncService.esModoRecabarFirmaParaUsuario(widget.orden)) {
      final recab = (AuthService.usuarioActual?.nombre ?? '').trim();
      if (recab.isNotEmpty) payload['firma_recabada_por'] = recab;
    }
    return payload;
  }

  Future<void> guardarBorrador() async {
    if (_cargandoInicial || _finalizadaExitosamente) return;
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString().trim();
    if (folio.isEmpty) return;
    try {
      final payload = _construirPayload();
      final jsonStr = jsonEncode(payload);
      final nowIso = DateTime.now().toUtc().toIso8601String();
      final db = await LocalDbService.instance.database;
      await db.execute('''
        CREATE TABLE IF NOT EXISTS borradores_captura (
          folio_os TEXT PRIMARY KEY,
          draft_json TEXT NOT NULL,
          updated_at TEXT NOT NULL
        )
      ''');
      await db.rawInsert(
        'INSERT OR REPLACE INTO borradores_captura (folio_os, draft_json, updated_at) VALUES (?, ?, ?)',
        [folio, jsonStr, nowIso],
      );
      await db.rawUpdate(
        '''UPDATE ordenes_servicio
           SET marca = ?, modelo = ?, ns = ?, id_equipo = ?,
               ubicacion = ?, observaciones = ?, dictamen = ?,
               datos_tecnicos_json = ?
           WHERE folio_os = ? OR folio = ?''',
        [
          (payload['marca'] ?? '').toString(),
          (payload['modelo'] ?? '').toString(),
          (payload['ns'] ?? '').toString(),
          (payload['id_equipo'] ?? '').toString(),
          _clienteDestinoCtrl.text.trim(),
          _obsGenCtrl.text.trim(),
          (payload['dictamen'] ?? '').toString(),
          jsonStr,
          folio,
          folio,
        ],
      );
      widget.orden.addAll(payload);
      widget.orden['datos_tecnicos_json'] = jsonStr;
    } catch (_) {}
  }

  List<String> _validarCamposObligatorios({bool mostrarAviso = true}) {
    _sincronizarUiHaciaActivo();
    final res = validarCamposObligatoriosOsoiMap({
      'cliente_destino': _clienteDestinoCtrl.text.trim(),
      'indicadores': _indicadores,
    });
    final keys = <String>{};
    var firstKey = res.missingKeys.isNotEmpty ? res.missingKeys.first : '';
    for (final mk in res.missingKeys) {
      final m = RegExp(r'^indicador_(\d+)_(.+)$').firstMatch(mk);
      if (m != null) {
        final idx = (int.tryParse(m.group(1)!) ?? 1) - 1;
        final sub = m.group(2)!;
        if (mk == firstKey) {
          firstKey = sub;
          if (idx >= 0 && idx < _indicadores.length && idx != _indActivoIdx) {
            _cargarIndicadorEnUi(idx);
          }
        }
        keys.add(sub);
      } else {
        keys.add(mk);
      }
    }
    if (mounted) setState(() => _missingFieldKeys = keys);
    if (!res.isValid && mostrarAviso && mounted) {
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: _pesaRed,
          duration: const Duration(seconds: 4),
          content: Text(res.mensajeResumen, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600)),
        ),
      );
      if (firstKey.isNotEmpty) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          final ctx = _fieldKeys[firstKey]?.currentContext;
          if (ctx != null) {
            Scrollable.ensureVisible(ctx, duration: const Duration(milliseconds: 260), alignment: 0.2);
          }
        });
      }
    }
    return res.faltantes;
  }

  Future<void> _abrirVistaPreviaSinFirma() async {
    if (_validarCamposObligatorios().isNotEmpty) return;
    final tieneFirmaTec = (_usarFirmaPre && _firmaTecPre != null) || _sigTecnicoCtrl.isNotEmpty;
    if (!tieneFirmaTec) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Falta la firma del técnico responsable.'), backgroundColor: Colors.orange),
      );
      return;
    }

    setState(() => _guardando = true);
    try {
      final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOI-26-001').toString().trim();
      final sigTecBytes = (_usarFirmaPre && _firmaTecPre != null)
          ? sanitizeSignaturePngBytes(_firmaTecPre)
          : await exportSignatureToCleanPng(_sigTecnicoCtrl);
      final firmaTecB64 = sigTecBytes != null ? base64Encode(sigTecBytes) : null;
      final payload = _construirPayload(
        fechaEjecucionHoy: DateFormat('yyyy-MM-dd').format(DateTime.now()),
        firmaTecB64: firmaTecB64,
        correoCliente: _correoCtrl.emailTextCtrl.text.trim(),
      );
      final bytes = await PdfService.instance.buildPdfOsoiBytes(
        osData: payload,
        firmaTecBase64: firmaTecB64,
        modoPreviewSinFirma: true,
      );
      if (!mounted) return;
      setState(() => _guardando = false);

      final aprobado = await PdfPreviewAprobacionScreen.mostrar(
        context,
        folio: folio,
        pdfBytes: bytes,
        tipoDocumento: 'Revisión de Indicador(es) (OSOI)',
      );
      if (aprobado && mounted) {
        setState(() => _vistaPreviaAprobada = true);
        WidgetsBinding.instance.addPostFrameCallback((_) {
          final ctx = _firmaSectionKey.currentContext;
          if (ctx != null) Scrollable.ensureVisible(ctx, duration: const Duration(milliseconds: 280));
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() => _guardando = false);
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error vista previa OSOI: $e'), backgroundColor: _pesaRed));
      }
    }
  }

  Future<void> _guardarPendienteDeFirma() async {
    if (_validarCamposObligatorios().isNotEmpty) return;
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString().trim();
    if (folio.isEmpty) return;
    setState(() => _guardando = true);
    try {
      String? firmaTecB64;
      if (_usarFirmaPre && _firmaTecPre != null) {
        firmaTecB64 = base64Encode(_firmaTecPre!);
      } else if (_sigTecnicoCtrl.isNotEmpty) {
        final png = await exportSignatureToCleanPng(_sigTecnicoCtrl);
        if (png != null && png.isNotEmpty) firmaTecB64 = base64Encode(png);
      }
      final payload = _construirPayload(firmaTecB64: firmaTecB64);
      final synced = await context.read<SyncService>().guardarPendienteFirmaYSincronizar(
            folio: folio,
            payload: {
              ...payload,
              'datos_tecnicos_json': payload,
              if (firmaTecB64 != null) 'firma_tecnico': firmaTecB64,
            },
          );
      if (!mounted) return;
      _finalizadaExitosamente = true;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: synced ? const Color(0xFF1A7F64) : const Color(0xFFB45309),
          content: Text(synced
              ? 'Orden OSOI guardada en nube pendiente de firma'
              : 'Orden OSOI guardada localmente pendiente de firma'),
        ),
      );
      Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error: $e')));
      }
    } finally {
      if (mounted) setState(() => _guardando = false);
    }
  }

  Future<void> _finalizar() async {
    if (_validarCamposObligatorios().isNotEmpty) return;
    if (!_vistaPreviaAprobada) {
      await _abrirVistaPreviaSinFirma();
      return;
    }
    final esStock = _origenTipo == 'Stock';
    final cliente = _clienteDestinoCtrl.text.trim();
    final nombreReceptor = _cliNombreCtrl.text.trim();
    if (!esStock) {
      if (!exigirNombreRecibe(context, nombreReceptor, clienteEmpresa: cliente)) return;
      if (_sigClienteCtrl.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Falta la firma de recibido del cliente.'), backgroundColor: Colors.orange),
        );
        return;
      }
    }
    final tieneFirmaTec = (_usarFirmaPre && _firmaTecPre != null) || _sigTecnicoCtrl.isNotEmpty;
    if (!tieneFirmaTec) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Falta la firma del técnico responsable.'), backgroundColor: Colors.orange),
      );
      return;
    }

    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOI-26-001').toString().trim();
    final loteId = _pick(_datosCombinados, ['id_lote', 'lote']);
    _correoCtrl.esOpcional = esStock;
    if (!_correoCtrl.isValido) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text(kMsgPokaYokeCorreo), backgroundColor: _pesaRed));
      return;
    }
    final correoCapturado = await _correoCtrl.persistirEnOrdenYLote(
      folio: folio,
      loteId: loteId,
      ordenMutable: _datosCombinados,
    );

    setState(() => _guardando = true);
    try {
      final localId = widget.orden['local_id'] as int? ?? 0;
      final sigCliBytes = _sigClienteCtrl.isNotEmpty ? await exportSignatureToCleanPng(_sigClienteCtrl) : null;
      final sigTecBytes = (_usarFirmaPre && _firmaTecPre != null)
          ? sanitizeSignaturePngBytes(_firmaTecPre)
          : await exportSignatureToCleanPng(_sigTecnicoCtrl);
      final firmaCliB64 = sigCliBytes != null ? base64Encode(sigCliBytes) : null;
      final firmaTecB64 = sigTecBytes != null ? base64Encode(sigTecBytes) : null;
      final fechaEjecucionHoy = DateFormat('yyyy-MM-dd').format(DateTime.now());
      final fechaServFinal = resolverFechaServicioPreservada({...widget.orden, ..._datosCombinados}, fallback: fechaEjecucionHoy);
      final fechaCierreIso = DateTime.now().toIso8601String();
      final firmadoAtIso = capturarFirmadoAtIsoLocal();

      final payload = _construirPayload(
        fechaEjecucionHoy: fechaServFinal,
        firmaTecB64: firmaTecB64,
        firmaCliB64: firmaCliB64,
        correoCliente: correoCapturado,
      );
      payload['firmado_at'] = firmadoAtIso;
      payload['fecha_conclusion'] = firmadoAtIso;

      await LocalDbService.instance.actualizarFechaEjecucionAlFinalizar(
        folio,
        fechaServFinal,
        localId: localId,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: payload['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );
      await LocalDbService.instance.invalidarPdfLocal(folio);

      final pdfPath = await PdfService.instance.generarPdfOsoi(
        osData: payload,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: firmaCliB64,
        modoPreviewSinFirma: false,
      );
      final pdfBytes = await File(pdfPath).readAsBytes();
      final pdfB64 = base64Encode(pdfBytes);
      final datosJsonStr = jsonEncode(payload);

      await LocalDbService.instance.saveDraft(folio, {...payload, 'pdf_path': pdfPath, 'estado': 'FINALIZADA'});
      _finalizadaExitosamente = true;

      if (nombreReceptor.isNotEmpty) {
        await LocalDbService.instance.saveContactoPlanta(cliente: cliente, planta: cliente, nombreContacto: nombreReceptor);
        if (loteId.isNotEmpty) LoteSession.registrarResponsable(loteId, nombreReceptor, puesto: _cliPuestoCtrl.text.trim());
      }

      await LocalDbService.instance.saveFirmas(
        localId: localId,
        folio: folio,
        firmaTecBase64: firmaTecB64 ?? '',
        firmaCliBase64: firmaCliB64 ?? '',
        nombreIng: nombreReceptor,
        puestoIng: _cliPuestoCtrl.text.trim(),
        correoCliente: correoCapturado.isNotEmpty ? correoCapturado : null,
        fechaEjecucion: fechaServFinal,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: payload['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );

      try {
        final db = await LocalDbService.instance.database;
        await db.rawUpdate(
          '''UPDATE ordenes_servicio
             SET fecha = ?, cliente = ?, marca = ?, modelo = ?, ns = ?, id_equipo = ?,
                 ubicacion = ?, observaciones = ?, dictamen = ?, tipo_documento = 'OSOI',
                 tipo_servicio = 'Revisión Indicadores', correo_cliente = ?, datos_tecnicos_json = ?
             WHERE folio_os = ? OR folio = ?''',
          [
            fechaServFinal,
            cliente,
            (payload['marca'] ?? '').toString(),
            (payload['modelo'] ?? '').toString(),
            (payload['ns'] ?? '').toString(),
            (payload['id_equipo'] ?? '').toString(),
            cliente,
            _obsGenCtrl.text.trim(),
            (payload['dictamen'] ?? '').toString(),
            correoCapturado,
            datosJsonStr,
            folio,
            folio,
          ],
        );
      } catch (_) {}

      final connResults = await Connectivity().checkConnectivity();
      final isOnline = connResults.any((r) => r != ConnectivityResult.none);
      var subio = false;
      if (isOnline) {
        try {
          subio = await ApiService.instance.uploadPdf(
            folio,
            File(pdfPath),
            osId: localId,
            data: {
              ...payload,
              'tipo_documento': 'OSOI',
              'fecha': fechaServFinal,
              'fecha_servicio': fechaServFinal,
              'fecha_cierre': fechaCierreIso,
              'firmado_at': firmadoAtIso,
              'fecha_conclusion': firmadoAtIso,
              'correo_cliente': correoCapturado,
              'correo_destino': correoCapturado,
              'sin_correo_cliente': _correoCtrl.sinCorreoCliente,
              'motivo_sin_correo': _correoCtrl.motivoSinCorreoEfectivo,
              'datos_tecnicos_json': datosJsonStr,
            },
          );
        } catch (_) {}
      }

      await LocalDbService.instance.savePdfPath(
        localId,
        pdfPath,
        folio: folio,
        pdfB64: pdfB64,
        isOnline: isOnline,
        uploadOk: subio,
        fechaEjecucion: fechaServFinal,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: payload['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );
      if (subio && correoCapturado.isNotEmpty) {
        await LocalDbService.instance.updateEmailStatus(folio, enviado: true, correo: correoCapturado);
      }
      if (mounted) {
        try {
          context.read<SyncService>().updateLocalOrder(folio, {
            'fecha': fechaServFinal,
            'fecha_servicio': fechaServFinal,
            'fecha_cierre': fechaCierreIso,
            'firmado_at': firmadoAtIso,
            'fecha_conclusion': firmadoAtIso,
            'cliente': cliente,
            'marca': (payload['marca'] ?? '').toString(),
            'modelo': (payload['modelo'] ?? '').toString(),
            'ns': (payload['ns'] ?? '').toString(),
            'id_equipo': (payload['id_equipo'] ?? '').toString(),
            'ubicacion': cliente,
            'pdf_path_local': pdfPath,
            'datos_tecnicos_json': datosJsonStr,
            'correo_cliente': correoCapturado,
            'email_enviado': (subio && correoCapturado.isNotEmpty) ? 1 : 0,
            'estado': 'COMPLETADA_DIGITAL',
            'estatus': 'Cerrado',
            'sync_check_status': subio ? 'SUBIDA_SERVIDOR' : 'PENDIENTE_SUBIDA',
            'sync_status': subio ? 'SINCRONIZADO' : 'PENDIENTE',
            'needs_push': subio ? 0 : 1,
          });
          if (isOnline) context.read<SyncService>().performSync();
        } catch (_) {}

        setState(() => _guardando = false);
        showDialog(
          context: context,
          barrierDismissible: false,
          builder: (ctx) => AlertDialog(
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
            title: const Row(
              children: [
                Icon(Icons.check_circle_rounded, color: Colors.green, size: 28),
                SizedBox(width: 8),
                Expanded(child: Text('Revisión de Indicador(es) Finalizada', style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold))),
              ],
            ),
            content: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('Folio: $folio', style: const TextStyle(fontWeight: FontWeight.bold)),
                const SizedBox(height: 6),
                Text(
                  subio
                      ? 'El PDF OSOI fue generado y sincronizado con el servidor.'
                      : 'El PDF OSOI fue guardado localmente y se sincronizará al conectar a internet.',
                  style: const TextStyle(fontSize: 13),
                ),
              ],
            ),
            actions: [
              TextButton.icon(
                onPressed: () => OpenFilex.open(pdfPath),
                icon: const Icon(Icons.picture_as_pdf_outlined, color: _pesaRed),
                label: const Text('Abrir PDF', style: TextStyle(color: _pesaRed)),
              ),
              ElevatedButton(
                style: ElevatedButton.styleFrom(backgroundColor: _pesaRed, foregroundColor: Colors.white),
                onPressed: () {
                  Navigator.of(ctx).pop();
                  Navigator.of(context).pop(true);
                },
                child: const Text('Volver a Bandeja'),
              ),
            ],
          ),
        );
      }
    } catch (e) {
      if (mounted) {
        setState(() => _guardando = false);
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error al finalizar $folio: $e'), backgroundColor: Colors.red));
      }
    }
  }

  Widget _buildSecHeader(String title) {
    final c = PesaColors.of(context);
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(color: c.surfaceMuted, borderRadius: BorderRadius.circular(6), border: Border.all(color: c.border)),
      child: Text(title, style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800, color: c.textPrimary, letterSpacing: 0.2)),
    );
  }

  Widget _buildTextField(TextEditingController ctrl, String label, {String? hint, String? fieldKey, int maxLines = 1}) {
    final c = PesaColors.of(context);
    final isMissing = fieldKey != null && _missingFieldKeys.contains(fieldKey);
    final field = TextField(
      controller: ctrl,
      maxLines: maxLines,
      style: const TextStyle(fontSize: 13),
      onChanged: (_) {
        if (fieldKey != null && _missingFieldKeys.contains(fieldKey)) {
          setState(() => _missingFieldKeys.remove(fieldKey));
        }
      },
      decoration: InputDecoration(
        labelText: label,
        labelStyle: isMissing ? const TextStyle(color: _pesaRed, fontWeight: FontWeight.w700) : null,
        hintText: hint,
        isDense: true,
        contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: BorderSide(color: isMissing ? _pesaRed : c.border)),
        enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: BorderSide(color: isMissing ? _pesaRed : c.border, width: isMissing ? 1.8 : 1.0)),
      ),
    );
    if (fieldKey != null && _fieldKeys.containsKey(fieldKey)) {
      return KeyedSubtree(key: _fieldKeys[fieldKey], child: field);
    }
    return field;
  }

  Widget _buildChipGroup(String label, List<String> options, String selected, ValueChanged<String> onSelected) {
    final c = PesaColors.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(label, style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary)),
        const SizedBox(height: 6),
        Wrap(
          spacing: 6,
          runSpacing: 6,
          children: options.map((opt) {
            final active = opt == selected;
            final isBad = opt.contains('Daño') || opt.contains('Falla') || opt.contains('Dañad') || opt.contains('REEMPLAZ') || opt.contains('Sin resp') || opt.contains('Sulfat');
            final isWarn = opt.contains('Baja') || opt.contains('Inest') || opt.contains('REPAR');
            Color activeBg = const Color(0xFF15803D);
            if (isBad) activeBg = _pesaRed;
            if (isWarn) activeBg = const Color(0xFFB45309);
            if (opt == 'N/A') activeBg = c.textSecondary;
            return ChoiceChip(
              label: Text(opt, style: TextStyle(fontSize: 11.5, fontWeight: active ? FontWeight.w700 : FontWeight.w500, color: active ? Colors.white : c.textPrimary)),
              selected: active,
              selectedColor: activeBg,
              backgroundColor: c.surfaceMuted,
              side: BorderSide(color: active ? activeBg : c.border),
              visualDensity: VisualDensity.compact,
              onSelected: (_) {
                onSelected(opt);
                _programarAutoGuardado();
              },
            );
          }).toList(),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOI-26-001').toString();
    final n = _indicadores.isEmpty ? 1 : _indicadores.length;
    final completas = contarIndicadoresOsoiCompletos(_indicadores);

    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, result) async {
        if (didPop) return;
        await guardarBorrador();
        if (context.mounted) Navigator.of(context).pop(result);
      },
      child: Scaffold(
        backgroundColor: c.canvas,
        appBar: AppBar(
          backgroundColor: c.surface,
          foregroundColor: c.textPrimary,
          elevation: 0,
          bottom: PreferredSize(preferredSize: const Size.fromHeight(1), child: Divider(height: 1, color: c.border)),
          leading: IconButton(
            icon: const Icon(Icons.arrow_back_rounded),
            onPressed: () async {
              await guardarBorrador();
              if (context.mounted) Navigator.of(context).pop();
            },
          ),
          title: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('Revisión de Indicador(es)', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary)),
              Text('Folio: $folio', style: TextStyle(fontSize: 11.5, color: c.textSecondary)),
            ],
          ),
          actions: [
            Padding(
              padding: const EdgeInsets.only(right: 12),
              child: Center(
                child: InkWell(
                  onTap: _guardando ? null : guardarBorrador,
                  child: PesaDraftIndicator(saving: _guardando),
                ),
              ),
            ),
          ],
        ),
        body: _cargandoInicial
            ? const Center(child: CircularProgressIndicator(color: _pesaRed))
            : SigningScrollLock(
                builder: (ctx, physics, _) => ListView(
                  physics: physics,
                  padding: EdgeInsets.fromLTRB(foldableHorizontalPadding(ctx), 12, foldableHorizontalPadding(ctx), 32),
                  children: [
                    // Origen & Ref OS
                    Card(
                      elevation: 0,
                      color: c.surface,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            _buildSecHeader('ORIGEN Y CONTROL DE FORMATO OSOI'),
                            const SizedBox(height: 10),
                            _buildChipGroup('Origen del equipo *', const ['Cliente', 'Stock'], _origenTipo, (v) {
                              setState(() {
                                _origenTipo = v;
                                _correoCtrl.esOpcional = v == 'Stock';
                                if (v == 'Stock' && (_clienteDestinoCtrl.text.trim().isEmpty)) {
                                  _clienteDestinoCtrl.text = 'Stock / Laboratorio Interno Básculas PESA';
                                } else if (v == 'Cliente' && _clienteDestinoCtrl.text.toLowerCase().contains('stock / laboratorio')) {
                                  _clienteDestinoCtrl.clear();
                                }
                              });
                            }),
                            const SizedBox(height: 10),
                            FoldableFormGrid(
                              unfoldedColumns: 2,
                              spacing: 10,
                              children: [
                                _buildTextField(_clienteDestinoCtrl, _origenTipo == 'Stock' ? 'Área / Laboratorio Interno *' : 'Cliente / Empresa *', fieldKey: 'cliente_destino'),
                                _buildTextField(_ordenServicioRefCtrl, 'Orden de Servicio de Ref. (opcional)'),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Multi-indicador bar
                    Card(
                      elevation: 0,
                      color: c.surface,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Wrap(
                              spacing: 8,
                              runSpacing: 8,
                              alignment: WrapAlignment.spaceBetween,
                              children: [
                                Text('Indicadores en este folio ($n) — $completas/$n completos', style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: c.textPrimary)),
                                Wrap(
                                  spacing: 8,
                                  children: [
                                    OutlinedButton.icon(
                                      onPressed: n >= kMaxEquiposObs
                                          ? null
                                          : () {
                                              _sincronizarUiHaciaActivo();
                                              setState(() {
                                                _indicadores.add(crearIndicadorOsoi(_indicadores.length + 1, base: {
                                                  'marca': _baseMarcaCtrl.text.trim(),
                                                  'modelo': _baseModeloCtrl.text.trim(),
                                                }));
                                                _cargarIndicadorEnUi(_indicadores.length - 1);
                                              });
                                              _programarAutoGuardado();
                                            },
                                      icon: const Icon(Icons.add_rounded, size: 16),
                                      label: const Text('+ Agregar indicador', style: TextStyle(fontSize: 12)),
                                    ),
                                    if (n > 1)
                                      OutlinedButton.icon(
                                        onPressed: () {
                                          _sincronizarUiHaciaActivo();
                                          setState(() {
                                            _indicadores.removeLast();
                                            if (_indActivoIdx >= _indicadores.length) _indActivoIdx = _indicadores.length - 1;
                                            _cargarIndicadorEnUi(_indActivoIdx);
                                          });
                                          _programarAutoGuardado();
                                        },
                                        icon: const Icon(Icons.remove_circle_outline, size: 16, color: _pesaRed),
                                        label: const Text('Quitar último', style: TextStyle(fontSize: 12, color: _pesaRed)),
                                      ),
                                  ],
                                ),
                              ],
                            ),
                            if (n > 1) ...[
                              const SizedBox(height: 8),
                              Wrap(
                                spacing: 6,
                                runSpacing: 6,
                                children: List.generate(_indicadores.length, (idx) {
                                  final active = idx == _indActivoIdx;
                                  final ok = esIndicadorOsoiCompleto(_indicadores[idx]);
                                  return ChoiceChip(
                                    label: Row(
                                      mainAxisSize: MainAxisSize.min,
                                      children: [
                                        Icon(ok ? Icons.check_circle : Icons.radio_button_unchecked, size: 14, color: active ? Colors.white : (ok ? Colors.green : c.textTertiary)),
                                        const SizedBox(width: 4),
                                        Text('I-${idx + 1}', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: active ? Colors.white : c.textPrimary)),
                                      ],
                                    ),
                                    selected: active,
                                    selectedColor: c.textPrimary,
                                    backgroundColor: c.surfaceMuted,
                                    onSelected: (_) {
                                      _sincronizarUiHaciaActivo();
                                      setState(() => _cargarIndicadorEnUi(idx));
                                    },
                                  );
                                }),
                              ),
                              const SizedBox(height: 8),
                              FoldableFormGrid(
                                unfoldedColumns: 3,
                                spacing: 8,
                                children: [
                                  _buildTextField(_baseMarcaCtrl, 'Marca común (aplicar a todos)'),
                                  _buildTextField(_baseModeloCtrl, 'Modelo común (aplicar a todos)'),
                                  ElevatedButton.icon(
                                    onPressed: () {
                                      _sincronizarUiHaciaActivo();
                                      setState(() {
                                        aplicarDatosBaseAIndicadores(_indicadores, marca: _baseMarcaCtrl.text, modelo: _baseModeloCtrl.text);
                                        _cargarIndicadorEnUi(_indActivoIdx);
                                      });
                                      _programarAutoGuardado();
                                    },
                                    icon: const Icon(Icons.auto_fix_high, size: 16),
                                    label: const Text('Aplicar base'),
                                    style: ElevatedButton.styleFrom(backgroundColor: c.textPrimary, foregroundColor: c.surface),
                                  ),
                                ],
                              ),
                            ],
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Identificación + Inspección + Pruebas + Dictamen del Indicador Activo
                    Card(
                      elevation: 0,
                      color: c.surface,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            _buildSecHeader('1. IDENTIFICACIÓN DEL INDICADOR #${_indActivoIdx + 1}'),
                            const SizedBox(height: 10),
                            FoldableFormGrid(
                              unfoldedColumns: 2,
                              spacing: 10,
                              children: [
                                _buildTextField(_marcaCtrl, 'Marca *', fieldKey: 'marca'),
                                _buildTextField(_modeloCtrl, 'Modelo *', fieldKey: 'modelo'),
                                _buildTextField(_serieCtrl, 'No. de Serie *', fieldKey: 'serie'),
                                _buildTextField(_tagCtrl, 'ID / Tag de Báscula'),
                              ],
                            ),
                            const SizedBox(height: 10),
                            _buildChipGroup('Tipo de Gabinete', kOsoiGabinetes, _gabinete, (v) => setState(() => _gabinete = v)),
                            const SizedBox(height: 14),
                            _buildSecHeader('2. INSPECCIÓN FÍSICA'),
                            const SizedBox(height: 8),
                            for (final it in kOsoiInspeccionFisicaItems) ...[
                              Padding(
                                padding: const EdgeInsets.symmetric(vertical: 4),
                                child: _buildChipGroup(
                                  it['label']!,
                                  kOsoiEstadosFisicos,
                                  _inspeccionFisica[it['key']!] ?? 'OK',
                                  (v) => setState(() => _inspeccionFisica[it['key']!] = v),
                                ),
                              ),
                            ],
                            const SizedBox(height: 14),
                            _buildSecHeader('3. PRUEBAS ELÉCTRICAS Y FUNCIONALES'),
                            const SizedBox(height: 10),
                            FoldableFormGrid(
                              unfoldedColumns: 2,
                              spacing: 10,
                              children: [
                                _buildTextField(_alimCtrl, 'Alimentación Medida (ej. 120V AC / 12V DC)'),
                                _buildTextField(_excitacionCtrl, 'Voltaje de Excitación (ej. 5.0V DC / 10V DC)'),
                              ],
                            ),
                            const SizedBox(height: 10),
                            _buildChipGroup('Estado de Batería / Respaldo', kOsoiEstadoBateriaOpts, _estadoBateria, (v) => setState(() => _estadoBateria = v)),
                            const SizedBox(height: 10),
                            _buildChipGroup('Prueba con Simulador de mV', kOsoiSimuladorOpts, _simuladorMv, (v) => setState(() => _simuladorMv = v)),
                            const SizedBox(height: 10),
                            _buildChipGroup('Revisión de Tarjeta (PCB / Electrónica)', kOsoiPcbOpts, _revisionPcb, (v) => setState(() => _revisionPcb = v)),
                            const SizedBox(height: 10),
                            _buildChipGroup('Comunicación / Puertos (RS-232 / RS-485 / Ethernet / 4-20 mA)', kOsoiPuertosOpts, _comPuertos, (v) => setState(() => _comPuertos = v)),
                            const SizedBox(height: 10),
                            _buildTextField(_puertosDetalleCtrl, 'Detalle de puertos / comunicación'),
                            const SizedBox(height: 14),
                            _buildSecHeader('4. DICTAMEN INDIVIDUAL Y OBSERVACIONES'),
                            const SizedBox(height: 10),
                            _buildChipGroup('Dictamen del Indicador #${_indActivoIdx + 1}', kOsoiDictamenes, _dictamen, (v) => setState(() => _dictamen = v)),
                            const SizedBox(height: 10),
                            _buildTextField(_fallaObsCtrl, 'Falla / Observación específica del indicador', maxLines: 2),
                            const SizedBox(height: 10),
                            _buildTextField(_refaccionesCtrl, 'Refacciones requeridas', maxLines: 2),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Observaciones generales & Firmas
                    Card(
                      elevation: 0,
                      color: c.surface,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            _buildSecHeader('OBSERVACIONES GENERALES DEL SERVICIO'),
                            const SizedBox(height: 8),
                            _buildTextField(_obsGenCtrl, 'Observaciones generales / recomendaciones', maxLines: 3),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    KeyedSubtree(
                      key: _firmaSectionKey,
                      child: Card(
                        elevation: 0,
                        color: c.surface,
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                        child: Padding(
                          padding: const EdgeInsets.all(14),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              _buildSecHeader('5. FIRMAS DE RESPONSABILIDAD'),
                              const SizedBox(height: 12),
                              FoldableTwoColumn(
                                horizontalGap: 14,
                                verticalGap: 12,
                                first: Container(
                                  padding: const EdgeInsets.all(12),
                                  decoration: BoxDecoration(color: c.surfaceMuted, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.border)),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Text('Evaluó / Técnico Responsable', style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: c.textPrimary)),
                                      const SizedBox(height: 8),
                                      _buildTextField(_tecNombreCtrl, 'Nombre del Técnico'),
                                      const SizedBox(height: 8),
                                      _buildTextField(_tecPuestoCtrl, 'Puesto'),
                                      const SizedBox(height: 10),
                                      if (_firmaTecPre != null && _usarFirmaPre) ...[
                                        Container(
                                          height: 115,
                                          width: double.infinity,
                                          decoration: BoxDecoration(color: PesaColors.signatureCanvas, borderRadius: BorderRadius.circular(8), border: Border.all(color: c.borderStrong)),
                                          child: Image.memory(_firmaTecPre!, fit: BoxFit.contain),
                                        ),
                                        Align(
                                          alignment: Alignment.centerRight,
                                          child: TextButton.icon(
                                            onPressed: () => setState(() => _usarFirmaPre = false),
                                            icon: const Icon(Icons.edit_outlined, size: 16),
                                            label: const Text('Firmar manualmente', style: TextStyle(fontSize: 12)),
                                          ),
                                        ),
                                      ] else ...[
                                        Container(
                                          height: 115,
                                          decoration: BoxDecoration(color: PesaColors.signatureCanvas, borderRadius: BorderRadius.circular(8), border: Border.all(color: c.borderStrong)),
                                          child: ClipRRect(
                                            borderRadius: BorderRadius.circular(8),
                                            child: SignatureGestureShield(
                                              child: Signature(controller: _sigTecnicoCtrl, height: 115, backgroundColor: PesaColors.signatureCanvas),
                                            ),
                                          ),
                                        ),
                                        Align(
                                          alignment: Alignment.centerRight,
                                          child: TextButton.icon(
                                            onPressed: () => _sigTecnicoCtrl.clear(),
                                            icon: const Icon(Icons.clear, size: 16),
                                            label: const Text('Limpiar firma', style: TextStyle(fontSize: 12)),
                                          ),
                                        ),
                                      ],
                                    ],
                                  ),
                                ),
                                second: Container(
                                  padding: const EdgeInsets.all(12),
                                  decoration: BoxDecoration(color: c.surfaceMuted, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.border)),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        _origenTipo == 'Stock' ? 'Recibió / Almacén o Laboratorio (Opcional)' : 'Recibió / Cliente (Obligatorio)',
                                        style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: c.textPrimary),
                                      ),
                                      const SizedBox(height: 8),
                                      _buildTextField(_cliNombreCtrl, _origenTipo == 'Stock' ? 'Nombre (opcional)' : 'Nombre de quien recibe *'),
                                      if (_contactosSugeridos.isNotEmpty) ...[
                                        const SizedBox(height: 6),
                                        Wrap(
                                          spacing: 6,
                                          children: _contactosSugeridos.take(4).map((cnt) => ActionChip(
                                            label: Text(cnt, style: const TextStyle(fontSize: 11)),
                                            onPressed: () => setState(() => _cliNombreCtrl.text = cnt),
                                          )).toList(),
                                        ),
                                      ],
                                      const SizedBox(height: 8),
                                      _buildTextField(_cliPuestoCtrl, 'Puesto / Área'),
                                      const SizedBox(height: 10),
                                      ClienteCorreoPokaYokeCard(controller: _correoCtrl, loteId: _pick(_datosCombinados, ['id_lote', 'lote'])),
                                      Container(
                                        height: 115,
                                        decoration: BoxDecoration(color: PesaColors.signatureCanvas, borderRadius: BorderRadius.circular(8), border: Border.all(color: c.borderStrong)),
                                        child: ClipRRect(
                                          borderRadius: BorderRadius.circular(8),
                                          child: SignatureGestureShield(
                                            child: Signature(controller: _sigClienteCtrl, height: 115, backgroundColor: PesaColors.signatureCanvas),
                                          ),
                                        ),
                                      ),
                                      Align(
                                        alignment: Alignment.centerRight,
                                        child: TextButton.icon(
                                          onPressed: () => _sigClienteCtrl.clear(),
                                          icon: const Icon(Icons.clear, size: 16),
                                          label: const Text('Limpiar firma', style: TextStyle(fontSize: 12)),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 20),

                    AnimatedBuilder(
                      animation: _correoCtrl,
                      builder: (_, __) => Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          if (_vistaPreviaAprobada) ...[
                            ClienteCorreoLockBanner(controller: _correoCtrl),
                            Row(
                              children: [
                                OutlinedButton.icon(
                                  onPressed: _guardando ? null : _abrirVistaPreviaSinFirma,
                                  icon: const Icon(Icons.preview_outlined, size: 18),
                                  label: const Text('Vista Previa'),
                                ),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: SizedBox(
                                    height: 50,
                                    child: ElevatedButton.icon(
                                      style: ElevatedButton.styleFrom(backgroundColor: _pesaRed, foregroundColor: Colors.white),
                                      onPressed: (_guardando || !_correoCtrl.isValido) ? null : _finalizar,
                                      icon: const Icon(Icons.assignment_turned_in_rounded),
                                      label: Text(_guardando ? 'Generando PDF Final...' : 'Confirmar Firma y Finalizar (OSOI)'),
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ] else ...[
                            SizedBox(
                              height: 50,
                              child: ElevatedButton.icon(
                                style: ElevatedButton.styleFrom(backgroundColor: _pesaRed, foregroundColor: Colors.white),
                                onPressed: _guardando ? null : _abrirVistaPreviaSinFirma,
                                icon: const Icon(Icons.preview_outlined),
                                label: Text(_guardando ? 'Preparando Vista Previa...' : 'Revisar Vista Previa (Sin Firma)'),
                              ),
                            ),
                            if (!SyncService.esModoRecabarFirmaParaUsuario(widget.orden)) ...[
                              const SizedBox(height: 8),
                              OutlinedButton.icon(
                                onPressed: _guardando ? null : _guardarPendienteDeFirma,
                                icon: const Icon(Icons.cloud_upload_outlined, size: 18),
                                label: const Text('Guardar Pendiente de Firma'),
                              ),
                            ],
                          ],
                        ],
                      ),
                    ),
                  ],
                ),
              ),
      ),
    );
  }
}
