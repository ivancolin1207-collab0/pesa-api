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
import '../utils/osocs_helper.dart';
import '../utils/re_validator.dart';
import '../utils/signature_png_exporter.dart';
import '../widgets/cliente_correo_poka_yoke.dart';
import '../widgets/nombre_recibe.dart';
import '../widgets/pesa_components.dart';
import '../widgets/signature_shield.dart';
import 'pdf_preview_aprobacion_screen.dart';

class OsocsFormScreen extends StatefulWidget {
  final Map<String, dynamic> orden;
  const OsocsFormScreen({super.key, required this.orden});

  @override
  State<OsocsFormScreen> createState() => _OsocsFormScreenState();
}

class _OsocsFormScreenState extends State<OsocsFormScreen> {
  static const Color _pesaRed = PesaColors.brand;

  String _origenTipo = 'Cliente'; // 'Cliente' | 'Stock'
  final _clienteDestinoCtrl = TextEditingController();
  final _ordenServicioRefCtrl = TextEditingController();
  final _obsGenCtrl = TextEditingController();

  // Multi-Caja Sumadora (1..50)
  List<Map<String, dynamic>> _cajas = [];
  int _cajaActivaIdx = 0;
  bool _sincronizandoUi = false;
  final _baseMarcaCtrl = TextEditingController();
  final _baseModeloCtrl = TextEditingController();
  String _baseCanales = '4';

  // Campos de caja activa
  final _marcaCtrl = TextEditingController();
  final _modeloCtrl = TextEditingController();
  final _serieIdCtrl = TextEditingController();
  String _canalesLabel = '4';
  int _numCanales = 4;
  final _otroCanalesCtrl = TextEditingController(text: '12');
  String _tipoAjuste = 'Señal';
  String _gabinete = 'Acero Inox';

  final Map<String, String> _inspeccionFisica = {
    for (final it in kOsocsInspeccionFisicaItems) it['key']!: 'OK',
  };
  final _voltajeExcCtrl = TextEditingController();
  String _aislamiento = 'OK';
  String _potenciometros = 'OK';
  List<Map<String, dynamic>> _revisionCanales = [];
  final Map<int, TextEditingController> _canalNotaCtrls = {};
  final Set<String> _mantTagsSeleccionados = <String>{};
  final _mantOtroCtrl = TextEditingController();
  String _dictamen = 'APTA / OPERATIVA';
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
    'serie_id': GlobalKey(),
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
      _serieIdCtrl,
      _voltajeExcCtrl,
      _mantOtroCtrl,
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
      _serieIdCtrl,
      _otroCanalesCtrl,
      _voltajeExcCtrl,
      _mantOtroCtrl,
      _fallaObsCtrl,
      _refaccionesCtrl,
      _tecNombreCtrl,
      _tecPuestoCtrl,
      _cliNombreCtrl,
      _cliPuestoCtrl,
    ]) {
      c.dispose();
    }
    for (final nc in _canalNotaCtrls.values) {
      nc.dispose();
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
        if (s.isNotEmpty && s.toLowerCase() != 'null' && s.toLowerCase() != 'none') return s;
      }
    }
    return def;
  }

  TextEditingController _notaCtrlParaCanal(int canalNum) {
    return _canalNotaCtrls.putIfAbsent(canalNum, () {
      final tc = TextEditingController();
      tc.addListener(_programarAutoGuardado);
      return tc;
    });
  }

  void _sincronizarUiHaciaActiva() {
    if (_cajas.isEmpty || _cajaActivaIdx < 0 || _cajaActivaIdx >= _cajas.length) return;
    final caja = _cajas[_cajaActivaIdx];
    caja['numero'] = _cajaActivaIdx + 1;
    caja['marca'] = _marcaCtrl.text.trim();
    caja['modelo'] = _modeloCtrl.text.trim();
    caja['serie_id'] = _serieIdCtrl.text.trim();
    caja['canales'] = _canalesLabel;
    caja['num_canales'] = _numCanales;
    caja['tipo_ajuste'] = _tipoAjuste;
    caja['gabinete'] = _gabinete;
    caja['inspeccion_fisica'] = Map<String, String>.from(_inspeccionFisica);
    caja['voltaje_excitacion_entrada'] = _voltajeExcCtrl.text.trim();
    caja['aislamiento_blindaje'] = _aislamiento;
    caja['estado_potenciometros'] = _potenciometros;
    for (int i = 0; i < _revisionCanales.length; i++) {
      final ch = i + 1;
      _revisionCanales[i]['canal'] = ch;
      _revisionCanales[i]['lectura_nota'] = _notaCtrlParaCanal(ch).text.trim();
    }
    caja['revision_canales'] = _revisionCanales.map((e) => Map<String, dynamic>.from(e)).toList();

    final mantParts = <String>[
      for (final tag in kOsocsMantenimientoTags)
        if (_mantTagsSeleccionados.contains(tag)) tag,
      if (_mantOtroCtrl.text.trim().isNotEmpty) _mantOtroCtrl.text.trim(),
    ];
    caja['mantenimiento_realizado'] = mantParts.join(', ');
    caja['estado_dictamen'] = _dictamen;
    caja['falla_observacion'] = _fallaObsCtrl.text.trim();
    caja['refacciones_requeridas'] = _refaccionesCtrl.text.trim();
  }

  void _cargarCajaEnUi(int idx) {
    if (idx < 0 || idx >= _cajas.length) return;
    _sincronizandoUi = true;
    try {
      _cajaActivaIdx = idx;
      final caja = _cajas[idx];
      _marcaCtrl.text = (caja['marca'] ?? '').toString();
      _modeloCtrl.text = (caja['modelo'] ?? '').toString();
      _serieIdCtrl.text = (caja['serie_id'] ?? '').toString();

      final chRes = parseNumCanalesOsocs(caja['canales'], caja['num_canales']);
      _canalesLabel = chRes.label;
      _numCanales = chRes.numCanales;
      if (chRes.label == 'Otro') {
        _otroCanalesCtrl.text = '${chRes.numCanales}';
      }
      _tipoAjuste = kOsocsTipoAjusteOpts.contains(caja['tipo_ajuste']) ? caja['tipo_ajuste'].toString() : 'Señal';
      _gabinete = kOsocsGabinetes.contains(caja['gabinete']) ? caja['gabinete'].toString() : 'Acero Inox';

      final inspRaw = caja['inspeccion_fisica'] is Map
          ? Map<String, dynamic>.from(caja['inspeccion_fisica'] as Map)
          : <String, dynamic>{};
      for (final it in kOsocsInspeccionFisicaItems) {
        final k = it['key']!;
        final val = (inspRaw[k] ?? 'OK').toString();
        _inspeccionFisica[k] = kOsocsEstadosFisicos.contains(val) ? val : 'OK';
      }

      _voltajeExcCtrl.text = (caja['voltaje_excitacion_entrada'] ?? '').toString();
      _aislamiento = kOsocsAislamientoOpts.contains(caja['aislamiento_blindaje']) ? caja['aislamiento_blindaje'].toString() : 'OK';
      _potenciometros = kOsocsPotenciometrosOpts.contains(caja['estado_potenciometros']) ? caja['estado_potenciometros'].toString() : 'OK';

      _revisionCanales = normalizarRevisionCanales(caja['revision_canales'], numCanales: _numCanales);
      for (int i = 0; i < _revisionCanales.length; i++) {
        final chNum = i + 1;
        _notaCtrlParaCanal(chNum).text = (_revisionCanales[i]['lectura_nota'] ?? '').toString();
      }

      _mantTagsSeleccionados.clear();
      final mantRaw = (caja['mantenimiento_realizado'] ?? '').toString();
      final extras = <String>[];
      for (final p in mantRaw.split(',').map((s) => s.trim()).where((s) => s.isNotEmpty)) {
        if (kOsocsMantenimientoTags.contains(p)) {
          _mantTagsSeleccionados.add(p);
        } else {
          extras.add(p);
        }
      }
      _mantOtroCtrl.text = extras.join(', ');
      _dictamen = kOsocsDictamenes.contains(caja['estado_dictamen']) ? caja['estado_dictamen'].toString() : 'APTA / OPERATIVA';
      _fallaObsCtrl.text = (caja['falla_observacion'] ?? '').toString();
      _refaccionesCtrl.text = (caja['refacciones_requeridas'] ?? '').toString();
    } finally {
      _sincronizandoUi = false;
    }
  }

  void _cambiarCantidadCanales(String label, {int? otroNumero}) {
    _sincronizarUiHaciaActiva();
    final res = label == 'Otro'
        ? parseNumCanalesOsocs('Otro', otroNumero ?? int.tryParse(_otroCanalesCtrl.text.trim()) ?? 12)
        : parseNumCanalesOsocs(label);
    setState(() {
      _canalesLabel = res.label;
      _numCanales = res.numCanales;
      _revisionCanales = normalizarRevisionCanales(_revisionCanales, numCanales: _numCanales);
      for (int i = 0; i < _revisionCanales.length; i++) {
        _notaCtrlParaCanal(i + 1).text = (_revisionCanales[i]['lectura_nota'] ?? '').toString();
      }
    });
    _programarAutoGuardado();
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
        if (raw.isNotEmpty) return Map<String, dynamic>.from(jsonDecode(raw) as Map);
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
            if (e.value != null && e.value.toString().trim().isNotEmpty) merged[e.key] = e.value;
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
          if (e.value != null && e.value.toString().trim().isNotEmpty) merged[e.key] = e.value;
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

    _cajas = normalizarCajasOsocs(
      merged,
      baseMarca: _pick(merged, ['base_marca', 'marca']),
      baseModelo: _pick(merged, ['base_modelo', 'modelo']),
      baseCanales: merged['canales'],
    );
    _baseMarcaCtrl.text = (_cajas.first['marca'] ?? '').toString();
    _baseModeloCtrl.text = (_cajas.first['modelo'] ?? '').toString();
    _baseCanales = (_cajas.first['canales'] ?? '4').toString();
    _cargarCajaEnUi(0);

    final tecDef = AuthService.usuarioActual?.nombre ?? _pick(merged, ['tecnico', 'tecnico_nombre']);
    _tecNombreCtrl.text = _pick(merged, ['tecnico', 'tecnico_nombre'], tecDef);
    _tecPuestoCtrl.text = _pick(merged, ['puesto_tecnico'], 'Técnico de Servicio');
    _cliNombreCtrl.text = _pick(merged, ['nombre_receptor', 'firma_cliente_nombre', 'nombre_ing']);
    _cliPuestoCtrl.text = _pick(merged, ['puesto_receptor', 'area_puesto_cliente', 'puesto_ing']);

    _correoCtrl.esOpcional = _origenTipo == 'Stock';
    await _correoCtrl.inicializarDesdeOrden(merged);

    if (_clienteDestinoCtrl.text.trim().isNotEmpty && _origenTipo == 'Cliente') {
      try {
        _contactosSugeridos = await LocalDbService.instance.getContactosPlanta(
          cliente: _clienteDestinoCtrl.text.trim(),
          planta: _clienteDestinoCtrl.text.trim(),
        );
      } catch (_) {}
    }

    if (mounted) setState(() => _cargandoInicial = false);
  }

  Map<String, dynamic> _construirPayload({
    String? fechaEjecucionHoy,
    String? firmaTecB64,
    String? firmaCliB64,
    String? correoCliente,
  }) {
    _sincronizarUiHaciaActiva();
    final c0 = _cajas.isNotEmpty ? _cajas.first : <String, dynamic>{};
    final payload = <String, dynamic>{
      ..._datosCombinados,
      'folio': (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString(),
      'folio_os': (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString(),
      'tipo_documento': 'OSOCS',
      'tipo_servicio': 'Revisión Caja Sumadora',
      'origen': _origenTipo.toUpperCase(),
      'destino_tipo': _origenTipo,
      'cliente_destino': _clienteDestinoCtrl.text.trim(),
      'cliente': _clienteDestinoCtrl.text.trim(),
      'ubicacion': _clienteDestinoCtrl.text.trim(),
      'orden_servicio_ref': _ordenServicioRefCtrl.text.trim(),
      'cantidad_cajas': _cajas.length,
      'cantidad_equipos': _cajas.length,
      'cajas_sumadoras': _cajas,
      'partidas_json': jsonEncode(_cajas),
      'marca': (c0['marca'] ?? '').toString(),
      'modelo': (c0['modelo'] ?? '').toString(),
      'ns': (c0['serie_id'] ?? '').toString(),
      'serie_id': (c0['serie_id'] ?? '').toString(),
      'id_equipo': (c0['serie_id'] ?? '').toString(),
      'canales': (c0['canales'] ?? '4').toString(),
      'dictamen': (c0['estado_dictamen'] ?? 'APTA / OPERATIVA').toString(),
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
    _sincronizarUiHaciaActiva();
    final res = validarCamposObligatoriosOsocsMap({
      'cliente_destino': _clienteDestinoCtrl.text.trim(),
      'cajas_sumadoras': _cajas,
    });
    final keys = <String>{};
    var firstKey = res.missingKeys.isNotEmpty ? res.missingKeys.first : '';
    for (final mk in res.missingKeys) {
      final m = RegExp(r'^caja_(\d+)_(.+)$').firstMatch(mk);
      if (m != null) {
        final idx = (int.tryParse(m.group(1)!) ?? 1) - 1;
        final sub = m.group(2)!;
        if (mk == firstKey) {
          firstKey = sub;
          if (idx >= 0 && idx < _cajas.length && idx != _cajaActivaIdx) {
            _cargarCajaEnUi(idx);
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
          if (ctx != null) Scrollable.ensureVisible(ctx, duration: const Duration(milliseconds: 260), alignment: 0.2);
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
      final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCS-26-001').toString().trim();
      final sigTecBytes = (_usarFirmaPre && _firmaTecPre != null)
          ? sanitizeSignaturePngBytes(_firmaTecPre)
          : await exportSignatureToCleanPng(_sigTecnicoCtrl);
      final firmaTecB64 = sigTecBytes != null ? base64Encode(sigTecBytes) : null;
      final payload = _construirPayload(
        fechaEjecucionHoy: DateFormat('yyyy-MM-dd').format(DateTime.now()),
        firmaTecB64: firmaTecB64,
        correoCliente: _correoCtrl.emailTextCtrl.text.trim(),
      );
      final bytes = await PdfService.instance.buildPdfOsocsBytes(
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
        tipoDocumento: 'Revisión de Caja Sumadora(s) (OSOCS)',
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
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error vista previa OSOCS: $e'), backgroundColor: _pesaRed));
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
              ? 'Orden OSOCS guardada en nube pendiente de firma'
              : 'Orden OSOCS guardada localmente pendiente de firma'),
        ),
      );
      Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error: $e')));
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

    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCS-26-001').toString().trim();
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

      final pdfPath = await PdfService.instance.generarPdfOsocs(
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
                 ubicacion = ?, observaciones = ?, dictamen = ?, tipo_documento = 'OSOCS',
                 tipo_servicio = 'Revisión Caja Sumadora', correo_cliente = ?, datos_tecnicos_json = ?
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
              'tipo_documento': 'OSOCS',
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
                Expanded(child: Text('Revisión de Caja Sumadora Finalizada', style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold))),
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
                      ? 'El PDF OSOCS fue generado y sincronizado con el servidor.'
                      : 'El PDF OSOCS fue guardado localmente y se sincronizará al conectar a internet.',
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

  Widget _buildTextField(TextEditingController ctrl, String label, {String? hint, String? fieldKey, int maxLines = 1, TextInputType? keyboardType}) {
    final c = PesaColors.of(context);
    final isMissing = fieldKey != null && _missingFieldKeys.contains(fieldKey);
    final field = TextField(
      controller: ctrl,
      maxLines: maxLines,
      keyboardType: keyboardType,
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
            final isBad = opt.contains('Daño') || opt.contains('Falla') || opt.contains('Dañad') || opt.contains('DAÑAD') || opt.contains('REEMPLAZ') || opt.contains('Corto');
            final isWarn = opt.contains('Desaj') || opt.contains('MANTEN');
            Color activeBg = const Color(0xFF15803D);
            if (isBad) activeBg = _pesaRed;
            if (isWarn) activeBg = const Color(0xFFB45309);
            if (opt == 'N/A' || opt == 'Sin uso') activeBg = c.textSecondary;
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
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCS-26-001').toString();
    final n = _cajas.isEmpty ? 1 : _cajas.length;
    final completas = contarCajasOsocsCompletas(_cajas);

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
              Text('Revisión de Caja Sumadora(s)', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary)),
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
                            _buildSecHeader('ORIGEN Y CONTROL DE FORMATO OSOCS'),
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

                    // Multi-Caja bar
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
                                Text('Cajas sumadoras en este folio ($n) — $completas/$n completas', style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: c.textPrimary)),
                                Wrap(
                                  spacing: 8,
                                  children: [
                                    OutlinedButton.icon(
                                      onPressed: n >= kMaxEquiposObs
                                          ? null
                                          : () {
                                              _sincronizarUiHaciaActiva();
                                              setState(() {
                                                _cajas.add(crearCajaOsocs(_cajas.length + 1, base: {
                                                  'marca': _baseMarcaCtrl.text.trim(),
                                                  'modelo': _baseModeloCtrl.text.trim(),
                                                  'canales': _baseCanales,
                                                }));
                                                _cargarCajaEnUi(_cajas.length - 1);
                                              });
                                              _programarAutoGuardado();
                                            },
                                      icon: const Icon(Icons.add_rounded, size: 16),
                                      label: const Text('+ Agregar caja', style: TextStyle(fontSize: 12)),
                                    ),
                                    if (n > 1)
                                      OutlinedButton.icon(
                                        onPressed: () {
                                          _sincronizarUiHaciaActiva();
                                          setState(() {
                                            _cajas.removeLast();
                                            if (_cajaActivaIdx >= _cajas.length) _cajaActivaIdx = _cajas.length - 1;
                                            _cargarCajaEnUi(_cajaActivaIdx);
                                          });
                                          _programarAutoGuardado();
                                        },
                                        icon: const Icon(Icons.remove_circle_outline, size: 16, color: _pesaRed),
                                        label: const Text('Quitar última', style: TextStyle(fontSize: 12, color: _pesaRed)),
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
                                children: List.generate(_cajas.length, (idx) {
                                  final active = idx == _cajaActivaIdx;
                                  final ok = esCajaOsocsCompleta(_cajas[idx]);
                                  return ChoiceChip(
                                    label: Row(
                                      mainAxisSize: MainAxisSize.min,
                                      children: [
                                        Icon(ok ? Icons.check_circle : Icons.radio_button_unchecked, size: 14, color: active ? Colors.white : (ok ? Colors.green : c.textTertiary)),
                                        const SizedBox(width: 4),
                                        Text('CS-${idx + 1}', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: active ? Colors.white : c.textPrimary)),
                                      ],
                                    ),
                                    selected: active,
                                    selectedColor: c.textPrimary,
                                    backgroundColor: c.surfaceMuted,
                                    onSelected: (_) {
                                      _sincronizarUiHaciaActiva();
                                      setState(() => _cargarCajaEnUi(idx));
                                    },
                                  );
                                }),
                              ),
                              const SizedBox(height: 8),
                              FoldableFormGrid(
                                unfoldedColumns: 3,
                                spacing: 8,
                                children: [
                                  _buildTextField(_baseMarcaCtrl, 'Marca común'),
                                  _buildTextField(_baseModeloCtrl, 'Modelo común'),
                                  ElevatedButton.icon(
                                    onPressed: () {
                                      _sincronizarUiHaciaActiva();
                                      setState(() {
                                        aplicarDatosBaseACajas(_cajas, marca: _baseMarcaCtrl.text, modelo: _baseModeloCtrl.text, canales: _baseCanales);
                                        _cargarCajaEnUi(_cajaActivaIdx);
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

                    // Identificación + Inspección + Pruebas + Canales + Mantenimiento + Dictamen
                    Card(
                      elevation: 0,
                      color: c.surface,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: c.border)),
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            _buildSecHeader('1. IDENTIFICACIÓN DE LA CAJA SUMADORA #${_cajaActivaIdx + 1}'),
                            const SizedBox(height: 10),
                            FoldableFormGrid(
                              unfoldedColumns: 3,
                              spacing: 10,
                              children: [
                                _buildTextField(_marcaCtrl, 'Marca *', fieldKey: 'marca'),
                                _buildTextField(_modeloCtrl, 'Modelo *', fieldKey: 'modelo'),
                                _buildTextField(_serieIdCtrl, 'Serie / ID *', fieldKey: 'serie_id'),
                              ],
                            ),
                            const SizedBox(height: 10),
                            _buildChipGroup('Número de Canales', kOsocsCanalesOpts, _canalesLabel, (v) {
                              _cambiarCantidadCanales(v);
                            }),
                            if (_canalesLabel == 'Otro') ...[
                              const SizedBox(height: 8),
                              Row(
                                children: [
                                  SizedBox(
                                    width: 140,
                                    child: _buildTextField(
                                      _otroCanalesCtrl,
                                      'Canales (1..16)',
                                      keyboardType: TextInputType.number,
                                    ),
                                  ),
                                  const SizedBox(width: 8),
                                  OutlinedButton(
                                    onPressed: () => _cambiarCantidadCanales('Otro', otroNumero: int.tryParse(_otroCanalesCtrl.text.trim())),
                                    child: const Text('Aplicar canales'),
                                  ),
                                ],
                              ),
                            ],
                            const SizedBox(height: 10),
                            _buildChipGroup('Tipo de Ajuste', kOsocsTipoAjusteOpts, _tipoAjuste, (v) => setState(() => _tipoAjuste = v)),
                            const SizedBox(height: 10),
                            _buildChipGroup('Material de Gabinete', kOsocsGabinetes, _gabinete, (v) => setState(() => _gabinete = v)),
                            const SizedBox(height: 14),

                            _buildSecHeader('2. INSPECCIÓN FÍSICA Y HERMETICIDAD'),
                            const SizedBox(height: 8),
                            for (final it in kOsocsInspeccionFisicaItems)
                              Padding(
                                padding: const EdgeInsets.symmetric(vertical: 4),
                                child: _buildChipGroup(
                                  it['label']!,
                                  kOsocsEstadosFisicos,
                                  _inspeccionFisica[it['key']!] ?? 'OK',
                                  (v) => setState(() => _inspeccionFisica[it['key']!] = v),
                                ),
                              ),
                            const SizedBox(height: 14),

                            _buildSecHeader('3. PRUEBAS ELÉCTRICAS Y REVISIÓN POR CANAL ($_numCanales CANALES)'),
                            const SizedBox(height: 10),
                            _buildTextField(_voltajeExcCtrl, 'Voltaje de Excitación Entrada (ej. 5.0V DC / 10V DC)'),
                            const SizedBox(height: 10),
                            _buildChipGroup('Aislamiento / Blindaje', kOsocsAislamientoOpts, _aislamiento, (v) => setState(() => _aislamiento = v)),
                            const SizedBox(height: 10),
                            _buildChipGroup('Estado de Potenciómetros / Trimmers', kOsocsPotenciometrosOpts, _potenciometros, (v) => setState(() => _potenciometros = v)),
                            const SizedBox(height: 12),

                            Row(
                              mainAxisAlignment: MainAxisAlignment.spaceBetween,
                              children: [
                                Text('Revisión Canal por Canal (1..$_numCanales)', style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: c.textPrimary)),
                                TextButton(
                                  onPressed: () {
                                    setState(() {
                                      for (final row in _revisionCanales) {
                                        row['estado'] = 'OK';
                                      }
                                    });
                                    _programarAutoGuardado();
                                  },
                                  child: const Text('Todos OK', style: TextStyle(fontSize: 12)),
                                ),
                              ],
                            ),
                            for (int i = 0; i < _revisionCanales.length; i++) ...[
                              () {
                                final chNum = i + 1;
                                final row = _revisionCanales[i];
                                final est = (row['estado'] ?? 'OK').toString();
                                return Container(
                                  margin: const EdgeInsets.only(bottom: 8),
                                  padding: const EdgeInsets.all(8),
                                  decoration: BoxDecoration(color: c.surfaceMuted, borderRadius: BorderRadius.circular(8), border: Border.all(color: c.border)),
                                  child: Column(
                                    crossAxisAlignment: CrossAxisAlignment.start,
                                    children: [
                                      Wrap(
                                        spacing: 6,
                                        crossAxisAlignment: WrapCrossAlignment.center,
                                        children: [
                                          Text('CH-$chNum', style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800, color: c.textPrimary)),
                                          for (final opt in kOsocsCanalEstados)
                                            ChoiceChip(
                                              label: Text(opt, style: TextStyle(fontSize: 11, color: est == opt ? Colors.white : c.textPrimary)),
                                              selected: est == opt,
                                              selectedColor: opt == 'Falla' ? _pesaRed : (opt == 'Sin uso' ? c.textSecondary : const Color(0xFF15803D)),
                                              backgroundColor: c.surface,
                                              visualDensity: VisualDensity.compact,
                                              onSelected: (_) {
                                                setState(() => row['estado'] = opt);
                                                _programarAutoGuardado();
                                              },
                                            ),
                                        ],
                                      ),
                                      const SizedBox(height: 6),
                                      TextField(
                                        controller: _notaCtrlParaCanal(chNum),
                                        style: const TextStyle(fontSize: 12),
                                        decoration: const InputDecoration(
                                          hintText: 'Lectura mV / nota de canal',
                                          isDense: true,
                                          contentPadding: EdgeInsets.symmetric(horizontal: 8, vertical: 8),
                                          border: OutlineInputBorder(),
                                        ),
                                      ),
                                    ],
                                  ),
                                );
                              }(),
                            ],

                            const SizedBox(height: 10),
                            Text('Mantenimiento Realizado', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary)),
                            const SizedBox(height: 6),
                            Wrap(
                              spacing: 6,
                              runSpacing: 6,
                              children: kOsocsMantenimientoTags.map((tag) {
                                final sel = _mantTagsSeleccionados.contains(tag);
                                return FilterChip(
                                  label: Text(tag, style: TextStyle(fontSize: 11.5, color: sel ? Colors.white : c.textPrimary)),
                                  selected: sel,
                                  selectedColor: c.textPrimary,
                                  backgroundColor: c.surfaceMuted,
                                  onSelected: (v) {
                                    setState(() {
                                      if (v) {
                                        _mantTagsSeleccionados.add(tag);
                                      } else {
                                        _mantTagsSeleccionados.remove(tag);
                                      }
                                    });
                                    _programarAutoGuardado();
                                  },
                                );
                              }).toList(),
                            ),
                            const SizedBox(height: 8),
                            _buildTextField(_mantOtroCtrl, 'Otro mantenimiento / detalle adicional'),
                            const SizedBox(height: 14),

                            _buildSecHeader('4. DICTAMEN INDIVIDUAL Y OBSERVACIONES'),
                            const SizedBox(height: 10),
                            _buildChipGroup('Dictamen de la Caja #${_cajaActivaIdx + 1}', kOsocsDictamenes, _dictamen, (v) => setState(() => _dictamen = v)),
                            const SizedBox(height: 10),
                            _buildTextField(_fallaObsCtrl, 'Falla / Observación específica', maxLines: 2),
                            const SizedBox(height: 10),
                            _buildTextField(_refaccionesCtrl, 'Refacciones requeridas', maxLines: 2),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 12),

                    // Observaciones Generales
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

                    // Firmas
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
                                      label: Text(_guardando ? 'Generando PDF Final...' : 'Confirmar Firma y Finalizar (OSOCS)'),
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
