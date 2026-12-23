// lib/screens/observaciones_celda_screen.dart
// Pantalla Digital Homologada 1:1 con el Formato Oficial:
// "FORMATO DE DIAGNÓSTICO Y REVISIÓN DE CELDA DE CARGA" (OSOCC-26-001)
//
// Secciones exactas e inalterables (1 Celda Unitaria):
//   SECCIÓN 1. DATOS DE IDENTIFICACIÓN DE LA CELDA
//   SECCIÓN 2. INSPECCIÓN FÍSICA Y MECÁNICA DE LA CELDA (Puntos 1 al 6)
//   SECCIÓN 3. PRUEBAS Y MEDICIONES ELÉCTRICAS UNITARIAS (SIN CARGA) (11 parámetros)
//   SECCIÓN 4. DICTAMEN TÉCNICO Y OBSERVACIONES
//   SECCIÓN 5. FIRMAS DE RESPONSABILIDAD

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
import '../services/firma_tecnico_service.dart';
import '../services/local_db_service.dart';
import '../services/metrology_helper.dart';
import '../services/pdf_service.dart';
import '../services/sync_service.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../utils/osocc_helper.dart';
import '../utils/re_validator.dart';
import '../utils/fechas_trazabilidad.dart';
import '../utils/signature_png_exporter.dart';
import '../widgets/cliente_correo_poka_yoke.dart';
import '../widgets/equipo_expediente_widgets.dart';
import '../widgets/nombre_recibe.dart';
import '../widgets/pesa_components.dart';
import 'pdf_preview_aprobacion_screen.dart';
import '../widgets/signature_shield.dart';

class ObservacionesCeldaScreen extends StatefulWidget {
  final Map<String, dynamic> orden;
  const ObservacionesCeldaScreen({super.key, required this.orden});

  @override
  State<ObservacionesCeldaScreen> createState() => _ObservacionesCeldaScreenState();
}

class _ObservacionesCeldaScreenState extends State<ObservacionesCeldaScreen> {
  static const Color _pesaRed = PesaColors.brand;
  static const Color _osoccBlue = PesaColors.brand;

  static const Map<int, String> _checklistLabels = {
    1: 'Cuerpo metálico / Deformación',
    2: 'Roscas, barrenos y apoyos mecánicos',
    3: 'Sellos herméticos y encapsulado de galgas',
    4: 'Integridad del cable (sin cortes, aplastamientos ni empalmes)',
    5: 'Prensaestopas / Salida de cable',
    6: 'Evidencia de corrosión, humedad o sobrecarga térmica',
  };

  static const List<Map<String, String>> _pruebasElectricasSpec = [
    {'idx': '1', 'key': 'exc_pos_exc_neg', 'label': 'Excitación Exc+ / Exc-', 'unidad': 'Ohms'},
    {'idx': '2', 'key': 'sig_pos_sig_neg', 'label': 'Resistencia Sig+ / Sig-', 'unidad': 'Ohms'},
    {'idx': '3', 'key': 'exc_pos_sig_pos', 'label': 'Resistencia Exc+ / Sig+', 'unidad': 'Ohms'},
    {'idx': '4', 'key': 'exc_pos_sig_neg', 'label': 'Resistencia Exc+ / Sig-', 'unidad': 'Ohms'},
    {'idx': '5', 'key': 'exc_neg_sig_pos', 'label': 'Resistencia Exc- / Sig+', 'unidad': 'Ohms'},
    {'idx': '6', 'key': 'exc_neg_sig_neg', 'label': 'Resistencia Exc- / Sig-', 'unidad': 'Ohms'},
    {'idx': '7', 'key': 'sig_neg_mas_exc_pos', 'label': 'Resistencia Sig- + Exc+', 'unidad': 'Ohms'},
    {'idx': '8', 'key': 'sig_neg_mas_exc_neg', 'label': 'Resistencia Sig- + Exc-', 'unidad': 'Ohms'},
    {'idx': '9', 'key': 'exc_neg_pos_sig_pos', 'label': 'Resistencia Exc-+ / Sig+', 'unidad': 'Ohms'},
    {'idx': '10', 'key': 'exc_neg_pos_sig_neg', 'label': 'Resistencia Exc-+ / Sig-', 'unidad': 'Ohms'},
    {'idx': '11', 'key': 'senal_salida_mv', 'label': 'Señal de Salida (Milivoltaje)', 'unidad': 'mV'},
  ];

  // Cabecera de control
  final _ordenServicioRefCtrl = TextEditingController();
  String _destinoTipo = 'Stock'; // 'Cliente' | 'Stock'

  // Estado Multi-Celda (1..50 celdas en 1 folio/PDF)
  List<Map<String, dynamic>> _celdas = [];
  int _celdaActivaIdx = 0;
  bool _sincronizandoUiCelda = false;
  final _baseMarcaCtrl = TextEditingController();
  final _baseModeloCtrl = TextEditingController();
  final _baseCapCtrl = TextEditingController();
  String _baseUnidad = 'kg';

  // SECCIÓN 1: Datos de Identificación de la Celda Activa
  final _clienteDestinoCtrl = TextEditingController(text: 'Stock / Taller Básculas PESA');
  final _marcaCtrl = TextEditingController();
  final _modeloCtrl = TextEditingController();
  final _serieCtrl = TextEditingController();
  final _capMaxCtrl = TextEditingController();
  String _unidadCap = 'kg'; // 'kg' | 'lb' | 't'
  String _estadoCeldaActiva = 'OK'; // 'OK' | 'Falla'
  final _obsCeldaActivaCtrl = TextEditingController();
  final _sensibilidadCtrl = TextEditingController();
  final _resistenciaNomCtrl = TextEditingController();

  // Configuración de Cables / Colores
  final _colorExcPosCtrl = TextEditingController(text: 'Rojo');
  final _colorExcNegCtrl = TextEditingController(text: 'Negro');
  final _colorSigPosCtrl = TextEditingController(text: 'Verde');
  final _colorSigNegCtrl = TextEditingController(text: 'Blanco');
  final _colorBlindajeCtrl = TextEditingController(text: 'Malla');
  String _senseOption = 'No'; // 'Sí' | 'No'

  // SECCIÓN 2: Inspección Física y Mecánica (1..6)
  final Map<int, String> _chkEstado = {for (int i = 1; i <= 6; i++) i: 'B'};
  late final Map<int, TextEditingController> _chkObsCtrls;

  // SECCIÓN 3: Pruebas y Mediciones Eléctricas Unitarias (1..12)
  late final Map<int, TextEditingController> _pruebasValorCtrls;
  late final Map<int, FocusNode> _pruebasFocusNodes;
  final Map<int, String> _pruebasEstado = {
    for (int i = 1; i <= 11; i++) i: 'OK',
    12: '> 5000 MΩ (OK)',
  };

  // SECCIÓN 4: Dictamen Técnico y Observaciones
  final _obsTecnicasCtrl = TextEditingController();
  String _dictamenEstado = 'OPERATIVA'; // 'OPERATIVA' | 'REPARABLE' | 'DAÑADA'

  // SECCIÓN 5: Firmas de Responsabilidad
  final _tecNombreCtrl = TextEditingController();
  final _tecPuestoCtrl = TextEditingController(text: 'Técnico Especialista');
  final _cliNombreCtrl = TextEditingController();
  final _cliPuestoCtrl = TextEditingController();
  late final ClienteCorreoController _correoCtrl = ClienteCorreoController(esOpcional: _destinoTipo == 'Stock');

  List<String> _contactosSugeridos = [];

  // BLINDAJE DE FIRMA: tinta negra (#000000) fija sobre fondo blanco (#FFFFFF) incluso en Dark Mode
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
  final GlobalKey _firmaSectionKey = GlobalKey();
  bool _cargandoInicial = true;
  bool _finalizadaExitosamente = false;
  Timer? _autoSaveDebounce;

  Map<String, dynamic> _datosCombinados = {};
  List<Map<String, dynamic>> _equiposCliente = [];
  Map<String, dynamic>? _equipoCoincidente;

  @override
  void initState() {
    super.initState();
    _chkObsCtrls = {
      for (int i = 1; i <= 6; i++) i: TextEditingController(),
    };
    _pruebasValorCtrls = {
      for (int i = 1; i <= 12; i++) i: TextEditingController(),
    };
    _pruebasFocusNodes = {
      for (int i = 1; i <= 12; i++) i: FocusNode(),
    };
    _registrarListenersAutoGuardado();
    _cargarDatos();
  }

  void _registrarListenersAutoGuardado() {
    final ctrls = <TextEditingController>[
      _ordenServicioRefCtrl,
      _clienteDestinoCtrl,
      _marcaCtrl,
      _modeloCtrl,
      _serieCtrl,
      _capMaxCtrl,
      _obsCeldaActivaCtrl,
      _sensibilidadCtrl,
      _resistenciaNomCtrl,
      _colorExcPosCtrl,
      _colorExcNegCtrl,
      _colorSigPosCtrl,
      _colorSigNegCtrl,
      _colorBlindajeCtrl,
      ..._chkObsCtrls.values,
      ..._pruebasValorCtrls.values,
      _obsTecnicasCtrl,
      _tecNombreCtrl,
      _tecPuestoCtrl,
      _cliNombreCtrl,
      _cliPuestoCtrl,
    ];
    for (final c in ctrls) {
      c.addListener(_programarAutoGuardado);
    }
  }

  void _programarAutoGuardado() {
    if (_cargandoInicial || _finalizadaExitosamente || _sincronizandoUiCelda) return;
    _autoSaveDebounce?.cancel();
    _autoSaveDebounce = Timer(const Duration(milliseconds: 350), () {
      guardarBorrador();
    });
  }

  void _sincronizarUiHaciaCeldaActiva() {
    if (_celdas.isEmpty || _celdaActivaIdx < 0 || _celdaActivaIdx >= _celdas.length) return;
    final cel = _celdas[_celdaActivaIdx];
    cel['numero'] = _celdaActivaIdx + 1;
    cel['marca'] = _marcaCtrl.text.trim();
    cel['modelo'] = _modeloCtrl.text.trim();
    cel['numero_serie'] = _serieCtrl.text.trim();
    cel['capacidad'] = _capMaxCtrl.text.trim();
    cel['unidad_capacidad'] = _unidadCap;
    cel['estado'] = _estadoCeldaActiva;
    cel['observacion'] = _obsCeldaActivaCtrl.text.trim();
    final lect = <String, String>{};
    for (final spec in _pruebasElectricasSpec) {
      final int idx = int.parse(spec['idx']!);
      final String key = spec['key']!;
      lect[key] = _pruebasValorCtrls[idx]?.text.trim() ?? '';
    }
    cel['lecturas'] = lect;
  }

  void _cargarCeldaEnUi(int index) {
    if (index < 0 || index >= _celdas.length) return;
    _sincronizandoUiCelda = true;
    try {
      _celdaActivaIdx = index;
      final cel = _celdas[index];
      _marcaCtrl.text = (cel['marca'] ?? '').toString();
      _modeloCtrl.text = (cel['modelo'] ?? '').toString();
      _serieCtrl.text = (cel['numero_serie'] ?? cel['serie'] ?? '').toString();
      _capMaxCtrl.text = (cel['capacidad'] ?? '')
          .toString()
          .replaceAll(RegExp(r'\s*(kg|lb|t)$', caseSensitive: false), '')
          .trim();
      final uni = (cel['unidad_capacidad'] ?? 'kg').toString().trim().toLowerCase();
      _unidadCap = ['kg', 'lb', 't'].contains(uni) ? uni : 'kg';
      _estadoCeldaActiva =
          (cel['estado'] ?? 'OK').toString().toLowerCase().contains('falla') ? 'Falla' : 'OK';
      _obsCeldaActivaCtrl.text = (cel['observacion'] ?? '').toString();

      final rawLect = cel['lecturas'];
      for (int i = 0; i < _pruebasElectricasSpec.length; i++) {
        final spec = _pruebasElectricasSpec[i];
        final int idx = int.parse(spec['idx']!);
        final val = extraerLecturaOsocc(rawLect, kOsoccParametrosElectricos[i]);
        _pruebasValorCtrls[idx]?.text = val;
        if (idx == 12) {
          _pruebasEstado[12] = _estadoCeldaActiva == 'Falla' ? 'Fuga' : '> 5000 MΩ (OK)';
        } else {
          _pruebasEstado[idx] = _estadoCeldaActiva == 'Falla' ? 'Falla' : 'OK';
        }
      }
    } finally {
      _sincronizandoUiCelda = false;
    }
  }

  String _pickFromMap(Map<String, dynamic> m, List<String> keys, [String def = '']) {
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
      final rows = await db.query(
        'borradores_captura',
        where: 'folio_os = ?',
        whereArgs: [folio],
        limit: 1,
      );
      if (rows.isNotEmpty) {
        final rawDraftStr = (rows.first['draft_json'] ?? '').toString();
        if (rawDraftStr.isNotEmpty) {
          final draft = Map<String, dynamic>.from(jsonDecode(rawDraftStr) as Map);
          final bool esCorrupto =
              (draft.containsKey('partidas') || draft.containsKey('items')) &&
              !draft.containsKey('pruebas_electricas_celda') &&
              !draft.containsKey('checklist_celda');
          if (esCorrupto) {
            await eliminarBorrador(folio);
            return null;
          }
          return draft;
        }
      }
    } catch (_) {}
    return null;
  }

  Future<void> eliminarBorrador(String folio) async {
    if (folio.isEmpty) return;
    try {
      await LocalDbService.instance.deleteDraft(folio);
    } catch (_) {}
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

    final Map<String, dynamic> merged = Map<String, dynamic>.from(widget.orden);

    if (folio.isNotEmpty) {
      try {
        final dbRow = await LocalDbService.instance.getOsByFolio(folio);
        if (dbRow != null) {
          for (final entry in dbRow.entries) {
            if (entry.value != null && entry.value.toString().trim().isNotEmpty) {
              merged[entry.key] = entry.value;
            }
          }
        }
      } catch (_) {}
    }

    if (modoRecabar) {
      String? origSig = (merged['firma_tecnico'] ?? merged['firma_tecnico_b64'])?.toString().trim();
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

    void unpackJsonField(dynamic rawJson) {
      if (rawJson == null) return;
      try {
        final Map<String, dynamic> parsed = rawJson is String
            ? Map<String, dynamic>.from(jsonDecode(rawJson) as Map)
            : Map<String, dynamic>.from(rawJson as Map);
        if (parsed['equipos'] is List && (parsed['equipos'] as List).isNotEmpty) {
          final firstEq = parsed['equipos'][0];
          if (firstEq is Map) {
            for (final e in firstEq.entries) {
              if (e.value != null && e.value.toString().trim().isNotEmpty) {
                merged.putIfAbsent(e.key.toString(), () => e.value);
              }
            }
          }
        }
        for (final e in parsed.entries) {
          if (e.value != null && e.value.toString().trim().isNotEmpty) {
            merged[e.key] = e.value;
          }
        }
      } catch (_) {}
    }

    unpackJsonField(widget.orden['datos_tecnicos_json']);
    unpackJsonField(merged['datos_tecnicos_json']);

    final Map<String, dynamic>? loadedDraft = await obtenerBorrador(folio);
    if (loadedDraft != null) {
      for (final e in loadedDraft.entries) {
        if (e.value != null) {
          merged[e.key] = e.value;
        }
      }
    }

    _datosCombinados = merged;

    String pickField(List<String> keys, [String def = '']) {
      if (loadedDraft != null) {
        for (final k in keys) {
          if (loadedDraft.containsKey(k) && loadedDraft[k] != null) {
            final s = loadedDraft[k].toString().trim();
            if (s.toLowerCase() != 'null' && s.toLowerCase() != 'none') {
              return s;
            }
          }
        }
      }
      return _pickFromMap(merged, keys, def);
    }

    // Cabecera
    _ordenServicioRefCtrl.text = pickField(['orden_servicio_ref', 'ref_orden', 'orden_servicio']);

    final destRaw = pickField(['destino_celda', 'destino_tipo', 'destino']);
    final cliVal = pickField([
      'cliente_destino',
      'cliente',
      'razon_social',
      'cliente_nombre',
      'ubicacion',
    ]);
    if (destRaw.toLowerCase().contains('stock') ||
        destRaw.toLowerCase().contains('laboratorio') ||
        destRaw.toLowerCase().contains('interno') ||
        cliVal.toLowerCase().contains('stock / taller') ||
        cliVal.toLowerCase().contains('laboratorio de celdas') ||
        cliVal.isEmpty) {
      _destinoTipo = 'Stock';
    } else {
      _destinoTipo = 'Cliente';
    }

    // Sección 1
    _clienteDestinoCtrl.text = cliVal.isNotEmpty ? cliVal : 'Stock / Taller Básculas PESA';
    _marcaCtrl.text = pickField(['marca', 'equipo_marca', 'instrumento_marca']);
    _modeloCtrl.text = pickField(['modelo', 'equipo_modelo', 'instrumento_modelo']);
    _serieCtrl.text = pickField(['serie', 'ns', 'numero_serie', 'equipo_ns']);

    final rawCap = pickField(['capacidad_nominal', 'capacidad_maxima', 'alcance_max', 'instrumento_capacidad']);
    final rawUni = pickField(['unidad_capacidad', 'unidad_medida', 'unidad'], 'kg').toLowerCase();
    if (['kg', 'lb', 't'].contains(rawUni)) {
      _unidadCap = rawUni;
    }
    _capMaxCtrl.text = rawCap.replaceAll(RegExp(r'\s*(kg|lb|t)$', caseSensitive: false), '').trim();

    _sensibilidadCtrl.text = pickField(['sensibilidad_nominal', 'sensibilidad_mv_v', 'sensibilidad']);
    _resistenciaNomCtrl.text = pickField(['resistencia_nominal', 'resistencia_entrada_salida', 'impedancia']);

    try {
      final cid = int.tryParse('${merged['id_cliente'] ?? ''}');
      final sid = int.tryParse('${merged['sucursal_id'] ?? ''}');
      final cname = _clienteDestinoCtrl.text.trim();
      _equiposCliente = await LocalDbService.instance.getEquiposCliente(
        clienteId: cid,
        clienteNombre: cname,
        sucursalId: sid,
      );
      _equipoCoincidente = await LocalDbService.instance.buscarEquipoCoincidente(
        clienteId: cid,
        clienteNombre: cname,
        sucursalId: sid,
        numeroSerie: _serieCtrl.text.trim(),
        idEquipo: _pickFromMap(merged, ['id_equipo', 'id_indicador']),
      );
      if (_equipoCoincidente != null) {
        final cm = (_equipoCoincidente!['celda_marca'] ?? '').toString().trim();
        final cmod = (_equipoCoincidente!['celda_modelo'] ?? '').toString().trim();
        final ccap = (_equipoCoincidente!['celda_capacidad'] ?? '').toString().replaceAll(RegExp(r'[^0-9.]'), '').trim();
        if (_marcaCtrl.text.trim().isEmpty && cm.isNotEmpty) _marcaCtrl.text = cm;
        if (_modeloCtrl.text.trim().isEmpty && cmod.isNotEmpty) _modeloCtrl.text = cmod;
        if (_capMaxCtrl.text.trim().isEmpty && ccap.isNotEmpty) _capMaxCtrl.text = ccap;
      }
    } catch (_) {}

    final rawCables = merged['configuracion_cables'];
    if (rawCables is Map) {
      _colorExcPosCtrl.text = (rawCables['exc_pos'] ?? 'Rojo').toString().trim();
      _colorExcNegCtrl.text = (rawCables['exc_neg'] ?? 'Negro').toString().trim();
      _colorSigPosCtrl.text = (rawCables['sig_pos'] ?? 'Verde').toString().trim();
      _colorSigNegCtrl.text = (rawCables['sig_neg'] ?? 'Blanco').toString().trim();
      _colorBlindajeCtrl.text = (rawCables['blindaje'] ?? 'Malla').toString().trim();
      final sVal = (rawCables['sense'] ?? 'No').toString().trim().toLowerCase();
      _senseOption = (sVal == 'si' || sVal == 'sí' || sVal == 'true') ? 'Sí' : 'No';
    }

    // Sección 2: Checklist 1..6
    final rawChk = merged['checklist_celda'] ?? merged['checklist_inspeccion'];
    if (rawChk is Map) {
      for (int i = 1; i <= 6; i++) {
        final item = rawChk['$i'] ?? rawChk[i];
        if (item is Map) {
          final est = (item['estado'] ?? 'B').toString().trim().toUpperCase();
          if (['B', 'R', 'M', 'N/A'].contains(est)) {
            _chkEstado[i] = est;
          }
          _chkObsCtrls[i]?.text = (item['observaciones'] ?? '').toString().trim();
        }
      }
    }

    // Sección 3: Pruebas eléctricas 1..12 (compatibilidad unitaria)
    final rawPruebas = merged['pruebas_electricas_celda'] ?? merged['pruebas_electricas'];
    if (rawPruebas is Map) {
      for (final spec in _pruebasElectricasSpec) {
        final int idx = int.parse(spec['idx']!);
        final String key = spec['key']!;
        final item = rawPruebas['$idx'] ?? rawPruebas[idx] ?? rawPruebas[key];
        if (item is Map) {
          _pruebasValorCtrls[idx]?.text = (item['valor'] ?? item['valor_medido'] ?? '').toString().trim();
          final estRaw = (item['estado'] ?? '').toString().trim();
          if (idx == 12) {
            _pruebasEstado[12] = estRaw.toLowerCase().contains('fuga') || estRaw.toLowerCase().contains('falla')
                ? 'Fuga'
                : '> 5000 MΩ (OK)';
          } else {
            _pruebasEstado[idx] = estRaw.toLowerCase().contains('falla') ? 'Falla' : 'OK';
          }
        }
      }
    }

    // Normalizar lista de celdas 1..50 (retrocompatible con unitario N=1)
    _celdas = normalizarCeldasOsocc({
      ...merged,
      'marca': _marcaCtrl.text.trim(),
      'modelo': _modeloCtrl.text.trim(),
      'numero_serie': _serieCtrl.text.trim(),
      'capacidad': _capMaxCtrl.text.trim(),
      'unidad_capacidad': _unidadCap,
    });
    _celdaActivaIdx = 0;
    if (_celdas.isNotEmpty) {
      final c0 = _celdas.first;
      _baseMarcaCtrl.text = (c0['marca'] ?? '').toString();
      _baseModeloCtrl.text = (c0['modelo'] ?? '').toString();
      _baseCapCtrl.text = (c0['capacidad'] ?? '').toString();
      final u0 = (c0['unidad_capacidad'] ?? 'kg').toString().trim().toLowerCase();
      _baseUnidad = ['kg', 'lb', 't'].contains(u0) ? u0 : 'kg';
      _cargarCeldaEnUi(0);
    }

    // Sección 4: Dictamen Técnico y Observaciones
    _obsTecnicasCtrl.text = pickField(['observaciones', 'observaciones_tecnicas', 'observaciones_tecnico']);
    final rawDict = pickField(['dictamen_celda', 'dictamen_estado', 'dictamen'], 'OPERATIVA').toUpperCase();
    if (rawDict.contains('REPARABLE')) {
      _dictamenEstado = 'REPARABLE';
    } else if (rawDict.contains('DAÑAD') || rawDict.contains('DANAD') || rawDict.contains('DESCALIBRADA') || rawDict.contains('FUERA')) {
      _dictamenEstado = 'DAÑADA';
    } else {
      _dictamenEstado = 'OPERATIVA';
    }

    // Sección 5: Firmas
    String tecNom = pickField(['tecnico', 'tecnico_nombre']);
    if (tecNom.isEmpty && mounted) {
      try {
        final auth = context.read<AuthService>();
        tecNom = auth.nombreCompleto ?? auth.username ?? '';
      } catch (_) {}
    }
    _tecNombreCtrl.text = tecNom;
    _tecPuestoCtrl.text = pickField(['puesto_tecnico'], 'Técnico Especialista');

    final clienteNombre = _clienteDestinoCtrl.text.trim();
    for (final k in ['nombre_receptor', 'firma_cliente_nombre', 'nombre_quien_recibe', 'nombre_ing']) {
      final v = (merged[k] ?? '').toString().trim();
      if (v.isNotEmpty && !esRazonSocialEmpresa(v, clienteNombre)) {
        _cliNombreCtrl.text = v;
        break;
      }
    }
    _cliPuestoCtrl.text = pickField(['puesto_receptor', 'area_puesto_cliente', 'puesto_ing']);

    try {
      final cs = await LocalDbService.instance.getContactosPlanta(
        cliente: clienteNombre,
        planta: clienteNombre,
      );
      if (mounted) {
        setState(() {
          _contactosSugeridos = cs.where((c) => !esRazonSocialEmpresa(c, clienteNombre)).toList();
        });
      }
    } catch (_) {}

    if (_firmaTecPre == null) {
      try {
        String username = (merged['tecnico_username'] ?? '').toString();
        int idTec = int.tryParse('${merged['id_tecnico'] ?? ''}') ?? 0;
        if (mounted) {
          final auth = context.read<AuthService>();
          if (username.isEmpty) username = auth.username ?? '';
          if (idTec <= 0) idTec = auth.idTecnico ?? 0;
        }
        final savedFirmaTec = await FirmaTecnicoService.instance.getFirma(username, idTecnico: idTec);
        if (savedFirmaTec != null && savedFirmaTec.isNotEmpty) {
          final clean = savedFirmaTec.contains(',') ? savedFirmaTec.split(',').last : savedFirmaTec;
          _firmaTecPre = base64Decode(clean);
          _usarFirmaPre = true;
        }
      } catch (_) {}
    }

    _correoCtrl.esOpcional = (_destinoTipo == 'Stock');
    await _correoCtrl.inicializarDesdeOrden(_datosCombinados);
    _cargandoInicial = false;
    if (mounted) setState(() {});
  }

  Map<String, dynamic> _construirPayload({
    String? fechaEjecucionHoy,
    String? firmaTecB64,
    String? firmaCliB64,
    String? correoCliente,
  }) {
    _sincronizarUiHaciaCeldaActiva();
    final celdasOut = _celdas.asMap().entries.map((e) {
      final m = Map<String, dynamic>.from(e.value);
      m['numero'] = e.key + 1;
      return m;
    }).toList();
    final c0 = celdasOut.isNotEmpty
        ? celdasOut.first
        : crearCeldaOsocc(
            1,
            marca: _marcaCtrl.text.trim(),
            modelo: _modeloCtrl.text.trim(),
            capacidad: _capMaxCtrl.text.trim(),
            unidadCapacidad: _unidadCap,
            numeroSerie: _serieCtrl.text.trim(),
          );

    final checklistMap = <String, Map<String, String>>{};
    for (int i = 1; i <= 6; i++) {
      checklistMap['$i'] = {
        'estado': _chkEstado[i] ?? 'B',
        'observaciones': _chkObsCtrls[i]?.text.trim() ?? '',
      };
    }

    final pruebasMap = <String, Map<String, String>>{};
    for (final spec in _pruebasElectricasSpec) {
      final int idx = int.parse(spec['idx']!);
      final String key = spec['key']!;
      final entry = {
        'parametro': spec['label']!,
        'unidad': spec['unidad']!,
        'valor': _pruebasValorCtrls[idx]?.text.trim() ?? '',
        'estado': _pruebasEstado[idx] ?? 'OK',
      };
      pruebasMap['$idx'] = entry;
      pruebasMap[key] = entry;
    }

    final cablesMap = <String, String>{
      'exc_pos': _colorExcPosCtrl.text.trim(),
      'exc_neg': _colorExcNegCtrl.text.trim(),
      'sig_pos': _colorSigPosCtrl.text.trim(),
      'sig_neg': _colorSigNegCtrl.text.trim(),
      'blindaje': _colorBlindajeCtrl.text.trim(),
      'sense': _senseOption,
    };

    final capNum0 = (c0['capacidad'] ?? _capMaxCtrl.text.trim()).toString().trim();
    final uni0 = (c0['unidad_capacidad'] ?? _unidadCap).toString().trim();
    final capConUnidad = capNum0.isNotEmpty ? '$capNum0 $uni0' : '';

    final payload = Map<String, dynamic>.from(_datosCombinados);
    payload['tipo_documento'] = 'OSOCC';
    payload['tipo_servicio'] = 'Formato de Diagnóstico y Revisión de Celda de Carga';
    payload['orden_servicio_ref'] = _ordenServicioRefCtrl.text.trim();
    payload['ref_orden'] = _ordenServicioRefCtrl.text.trim();
    payload['destino_celda'] = _destinoTipo;

    // Multi-Celda (1..50 celdas en 1 folio/PDF)
    payload['cantidad_celdas'] = celdasOut.length;
    payload['celdas'] = celdasOut;
    payload['celdas_json'] = jsonEncode(celdasOut);

    // Sección 1 (espejo de celda 1 para columnas resumen y retrocompatibilidad N=1)
    final cliDest = _clienteDestinoCtrl.text.trim().isNotEmpty
        ? _clienteDestinoCtrl.text.trim()
        : 'Stock / Taller Básculas PESA';
    payload['cliente_destino'] = cliDest;
    payload['cliente'] = cliDest;
    payload['razon_social'] = cliDest;
    payload['ubicacion'] = cliDest;
    payload['marca'] = (c0['marca'] ?? '').toString();
    payload['modelo'] = (c0['modelo'] ?? '').toString();
    payload['serie'] = (c0['numero_serie'] ?? '').toString();
    payload['ns'] = (c0['numero_serie'] ?? '').toString();
    payload['numero_serie'] = (c0['numero_serie'] ?? '').toString();
    payload['id_equipo'] = (c0['numero_serie'] ?? '').toString();
    payload['capacidad_nominal'] = capConUnidad;
    payload['capacidad_maxima'] = capNum0;
    payload['alcance_max'] = capNum0;
    payload['instrumento_capacidad'] = capConUnidad;
    payload['unidad_capacidad'] = uni0;
    payload['unidad_medida'] = uni0;
    payload['sensibilidad_nominal'] = _sensibilidadCtrl.text.trim();
    payload['resistencia_nominal'] = _resistenciaNomCtrl.text.trim();
    payload['configuracion_cables'] = cablesMap;
    payload['tipo_instrumento'] = 'Celda de Carga';

    // Sección 2, 3, 4
    payload['checklist_celda'] = checklistMap;
    payload['pruebas_electricas_celda'] = pruebasMap;
    payload['observaciones'] = _obsTecnicasCtrl.text.trim();
    payload['observaciones_tecnicas'] = _obsTecnicasCtrl.text.trim();
    payload['observaciones_tecnico'] = _obsTecnicasCtrl.text.trim();
    payload['dictamen_celda'] = _dictamenEstado;
    payload['dictamen_estado'] = _dictamenEstado;
    payload['dictamen'] = _dictamenEstado;

    // Sección 5
    payload['tecnico'] = _tecNombreCtrl.text.trim();
    payload['tecnico_nombre'] = _tecNombreCtrl.text.trim();
    payload['puesto_tecnico'] = _tecPuestoCtrl.text.trim();
    payload['nombre_receptor'] = _cliNombreCtrl.text.trim();
    payload['firma_cliente_nombre'] = _cliNombreCtrl.text.trim();
    payload['nombre_ing'] = _cliNombreCtrl.text.trim();
    payload['puesto_receptor'] = _cliPuestoCtrl.text.trim();
    payload['puesto_ing'] = _cliPuestoCtrl.text.trim();

    if (correoCliente != null && correoCliente.isNotEmpty) {
      payload['correo_cliente'] = correoCliente;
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
      final origTec = (widget.orden['tecnico'] ?? widget.orden['tecnico_nombre'] ?? '').toString().trim();
      if (origTec.isNotEmpty) {
        payload['tecnico'] = origTec;
        payload['tecnico_nombre'] = origTec;
      }
    }
    return payload;
  }

  Future<void> _guardarPendienteDeFirmaOsocc() async {
    if (validarCamposObligatoriosOsocc().isNotEmpty) {
      return;
    }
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
      final fechaServPend = resolverFechaServicioPreservada({...widget.orden, ..._datosCombinados});
      final origenPend = ((_datosCombinados['fecha_servicio_origen'] ?? widget.orden['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase() == 'AJUSTE_ADMIN')
          ? 'AJUSTE_ADMIN'
          : 'PENDIENTE_FIRMA';
      final payload = _construirPayload(fechaEjecucionHoy: fechaServPend, firmaTecB64: firmaTecB64);
      payload['fecha_servicio_origen'] = origenPend;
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
          content: Text(
            synced
                ? 'Orden guardada en nube pendiente de firma del cliente'
                : 'Orden guardada localmente pendiente de firma (se subirá al reconectar)',
          ),
        ),
      );
      Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Error al guardar pendiente de firma: $e')),
        );
      }
    } finally {
      if (mounted) setState(() => _guardando = false);
    }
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
           SET marca = ?,
               modelo = ?,
               ns = ?,
               id_equipo = ?,
               alcance_max = ?,
               ubicacion = ?,
               observaciones = ?,
               dictamen = ?,
               cantidad_celdas = ?,
               celdas_json = ?,
               datos_tecnicos_json = ?
           WHERE folio_os = ? OR folio = ?''',
        [
          (payload['marca'] ?? '').toString(),
          (payload['modelo'] ?? '').toString(),
          (payload['ns'] ?? '').toString(),
          (payload['id_equipo'] ?? '').toString(),
          (payload['alcance_max'] ?? '').toString(),
          _clienteDestinoCtrl.text.trim(),
          _obsTecnicasCtrl.text.trim(),
          _dictamenEstado,
          _celdas.length,
          (payload['celdas_json'] ?? '[]').toString(),
          jsonStr,
          folio,
          folio,
        ],
      );
      try {
        widget.orden.addAll(payload);
        widget.orden['datos_tecnicos_json'] = jsonStr;
      } catch (_) {}
    } catch (_) {}
  }

  Set<String> _missingFieldKeys = <String>{};
  final Map<String, GlobalKey> _fieldKeys = {
    'cliente_destino': GlobalKey(),
    'marca': GlobalKey(),
    'modelo': GlobalKey(),
    'serie': GlobalKey(),
    'capacidad_nominal': GlobalKey(),
  };

  List<String> validarCamposObligatoriosOsocc({bool mostrarAviso = true}) {
    _sincronizarUiHaciaCeldaActiva();
    final res = validarCamposObligatoriosOsoccMap({
      'cliente_destino': _clienteDestinoCtrl.text.trim(),
      'marca': _marcaCtrl.text.trim(),
      'modelo': _modeloCtrl.text.trim(),
      'serie': _serieCtrl.text.trim(),
      'capacidad_nominal': _capMaxCtrl.text.trim(),
      'cantidad_celdas': _celdas.length,
      'celdas': _celdas,
    });
    String mappedFirstKey = res.missingKeys.isNotEmpty ? res.missingKeys.first : '';
    final setKeys = <String>{};
    for (final mk in res.missingKeys) {
      final m = RegExp(r'^celda_(\d+)_(.+)$').firstMatch(mk);
      if (m != null) {
        final celIdx = (int.tryParse(m.group(1)!) ?? 1) - 1;
        final subKey = m.group(2) == 'capacidad' ? 'capacidad_nominal' : m.group(2)!;
        if (mk == mappedFirstKey) {
          mappedFirstKey = subKey;
          if (celIdx >= 0 && celIdx < _celdas.length && celIdx != _celdaActivaIdx) {
            _cargarCeldaEnUi(celIdx);
          }
        }
        setKeys.add(subKey);
      } else {
        setKeys.add(mk);
      }
    }
    if (mounted) {
      setState(() => _missingFieldKeys = setKeys);
    }
    if (!res.isValid) {
      if (mostrarAviso && mounted) {
        final c = PesaColors.of(context);
        final errColor = c.isDark ? const Color(0xFFF03E55) : const Color(0xFFC8102E);
        ScaffoldMessenger.of(context).hideCurrentSnackBar();
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: errColor,
            duration: const Duration(seconds: 5),
            content: Text(
              res.mensajeResumen,
              style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600),
            ),
          ),
        );
      }
      if (mappedFirstKey.isNotEmpty) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          final ctx = _fieldKeys[mappedFirstKey]?.currentContext;
          if (ctx != null) {
            Scrollable.ensureVisible(
              ctx,
              duration: const Duration(milliseconds: 280),
              curve: Curves.easeOut,
              alignment: 0.2,
            );
          }
        });
      }
    }
    return res.faltantes;
  }

  Future<void> _abrirVistaPreviaSinFirma() async {
    if (validarCamposObligatoriosOsocc().isNotEmpty) {
      return;
    }
    final tieneFirmaTec = (_usarFirmaPre && _firmaTecPre != null) || _sigTecnicoCtrl.isNotEmpty;
    if (!tieneFirmaTec) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Falta la firma del técnico responsable antes de mostrar la vista previa.'),
          backgroundColor: Colors.orange,
        ),
      );
      return;
    }

    setState(() => _guardando = true);
    try {
      final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCC-26-001').toString().trim();
      final Uint8List? sigTecBytes =
          (_usarFirmaPre && _firmaTecPre != null) ? sanitizeSignaturePngBytes(_firmaTecPre) : await exportSignatureToCleanPng(_sigTecnicoCtrl);
      final String? firmaTecB64 = sigTecBytes != null ? base64Encode(sigTecBytes) : null;
      final String fechaEjecucionHoy = DateFormat('yyyy-MM-dd').format(DateTime.now());
      final payloadPreview = _construirPayload(
        fechaEjecucionHoy: fechaEjecucionHoy,
        firmaTecB64: firmaTecB64,
        firmaCliB64: null,
        correoCliente: _correoCtrl.emailTextCtrl.text.trim(),
      );
      final previewBytes = await PdfService.instance.buildPdfObservacionesCeldaBytes(
        osData: payloadPreview,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: null,
        modoPreviewSinFirma: true,
      );
      if (!mounted) return;
      setState(() => _guardando = false);

      final aprobado = await PdfPreviewAprobacionScreen.mostrar(
        context,
        folio: folio,
        pdfBytes: previewBytes,
        tipoDocumento: 'Diagnóstico y Revisión de Celda (OSOCC)',
      );
      if (aprobado && mounted) {
        setState(() => _vistaPreviaAprobada = true);
        WidgetsBinding.instance.addPostFrameCallback((_) {
          final ctx = _firmaSectionKey.currentContext;
          if (ctx != null) {
            Scrollable.ensureVisible(ctx, duration: const Duration(milliseconds: 300), curve: Curves.easeOut);
          }
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() => _guardando = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Error generando vista previa OSOCC: $e'), backgroundColor: _pesaRed),
        );
      }
    }
  }

  Future<void> _finalizar() async {
    if (validarCamposObligatoriosOsocc().isNotEmpty) {
      return;
    }
    if (!_vistaPreviaAprobada) {
      await _abrirVistaPreviaSinFirma();
      return;
    }
    final esStock = _destinoTipo == 'Stock';
    final cliente = _clienteDestinoCtrl.text.trim();
    final nombreReceptor = _cliNombreCtrl.text.trim();

    if (!esStock) {
      if (!exigirNombreRecibe(context, nombreReceptor, clienteEmpresa: cliente)) {
        return;
      }
      if (_sigClienteCtrl.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('La firma de recibido del cliente es obligatoria cuando el destino es Cliente.'),
            backgroundColor: Colors.orange,
          ),
        );
        return;
      }
    }

    final tieneFirmaTec = (_usarFirmaPre && _firmaTecPre != null) || _sigTecnicoCtrl.isNotEmpty;
    if (!tieneFirmaTec) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Falta la firma del técnico responsable que evaluó la celda.'),
          backgroundColor: Colors.orange,
        ),
      );
      return;
    }

    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCC-26-001').toString().trim();
    final loteId = _pickFromMap(_datosCombinados, ['id_lote', 'lote']);
    _correoCtrl.esOpcional = esStock;
    if (!_correoCtrl.isValido) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(kMsgPokaYokeCorreo),
          backgroundColor: PesaColors.brand,
        ),
      );
      return;
    }
    final String correoCapturado = await _correoCtrl.persistirEnOrdenYLote(
      folio: folio,
      loteId: loteId,
      ordenMutable: _datosCombinados,
    );

    setState(() => _guardando = true);
    try {
      final localId = widget.orden['local_id'] as int? ?? 0;
      final sigCliBytes = _sigClienteCtrl.isNotEmpty ? await exportSignatureToCleanPng(_sigClienteCtrl) : null;
      final Uint8List? sigTecBytes =
          (_usarFirmaPre && _firmaTecPre != null) ? sanitizeSignaturePngBytes(_firmaTecPre) : await exportSignatureToCleanPng(_sigTecnicoCtrl);

      final String? firmaCliB64 = sigCliBytes != null ? base64Encode(sigCliBytes) : null;
      final String? firmaTecB64 = sigTecBytes != null ? base64Encode(sigTecBytes) : null;

      final String fechaEjecucionHoy = DateFormat('yyyy-MM-dd').format(DateTime.now());
      final String fechaCierreIso = DateTime.now().toIso8601String();
      final String firmadoAtIso = capturarFirmadoAtIsoLocal();

      final fechaServFinal = resolverFechaServicioPreservada({...widget.orden, ..._datosCombinados}, fallback: fechaEjecucionHoy);
      final payload = _construirPayload(
        fechaEjecucionHoy: fechaServFinal,
        firmaTecB64: firmaTecB64,
        firmaCliB64: firmaCliB64,
        correoCliente: correoCapturado,
      );

      widget.orden['fecha_creacion_logistica'] ??= widget.orden['fecha'];
      widget.orden['fecha'] = fechaServFinal;
      widget.orden['fecha_servicio'] = fechaServFinal;
      widget.orden['fecha_cierre'] = fechaCierreIso;
      widget.orden['firmado_at'] = firmadoAtIso;
      widget.orden['fecha_conclusion'] = firmadoAtIso;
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

      final pdfPath = await PdfService.instance.generarPdfObservacionesCelda(
        osData: payload,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: firmaCliB64,
        modoPreviewSinFirma: false,
      );

      final pdfBytes = await File(pdfPath).readAsBytes();
      final pdfB64 = base64Encode(pdfBytes);
      final datosJsonStr = jsonEncode(payload);

      await LocalDbService.instance.saveDraft(folio, {
        ...payload,
        'pdf_path': pdfPath,
        'estado': 'FINALIZADA',
      });
      _finalizadaExitosamente = true;

      if (nombreReceptor.isNotEmpty) {
        await LocalDbService.instance.saveContactoPlanta(
          cliente: cliente,
          planta: cliente,
          nombreContacto: nombreReceptor,
        );
        if (loteId.isNotEmpty) {
          LoteSession.registrarResponsable(loteId, nombreReceptor, puesto: _cliPuestoCtrl.text.trim());
        }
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
             SET fecha = ?,
                 cliente = ?,
                 marca = ?,
                 modelo = ?,
                 ns = ?,
                 id_equipo = ?,
                 alcance_max = ?,
                 ubicacion = ?,
                 observaciones = ?,
                 dictamen = ?,
                 tipo_documento = 'OSOCC',
                 tipo_servicio = 'Formato de Diagnóstico y Revisión de Celda de Carga',
                 correo_cliente = ?,
                 cantidad_celdas = ?,
                 celdas_json = ?,
                 datos_tecnicos_json = ?
             WHERE folio_os = ? OR folio = ?''',
          [
            fechaServFinal,
            _clienteDestinoCtrl.text.trim(),
            (payload['marca'] ?? '').toString(),
            (payload['modelo'] ?? '').toString(),
            (payload['ns'] ?? '').toString(),
            (payload['id_equipo'] ?? '').toString(),
            (payload['alcance_max'] ?? '').toString(),
            _clienteDestinoCtrl.text.trim(),
            _obsTecnicasCtrl.text.trim(),
            _dictamenEstado,
            correoCapturado,
            _celdas.length,
            (payload['celdas_json'] ?? '[]').toString(),
            datosJsonStr,
            folio,
            folio,
          ],
        );
      } catch (_) {}

      final connResults = await Connectivity().checkConnectivity();
      final isOnline = connResults.any((r) => r != ConnectivityResult.none);

      bool subio = false;
      if (isOnline) {
        try {
          subio = await ApiService.instance.uploadPdf(
            folio,
            File(pdfPath),
            osId: localId,
            data: {
              ...payload,
              'tipo_documento': 'OSOCC',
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
        await LocalDbService.instance.updateEmailStatus(
          folio,
          enviado: true,
          correo: correoCapturado,
        );
      }

      if (mounted) {
        try {
          context.read<SyncService>().updateLocalOrder(folio, {
            'fecha': fechaServFinal,
            'fecha_servicio': fechaServFinal,
            'fecha_cierre': fechaCierreIso,
            'firmado_at': firmadoAtIso,
            'fecha_conclusion': firmadoAtIso,
            'cliente': _clienteDestinoCtrl.text.trim(),
            'marca': (payload['marca'] ?? '').toString(),
            'modelo': (payload['modelo'] ?? '').toString(),
            'ns': (payload['ns'] ?? '').toString(),
            'id_equipo': (payload['id_equipo'] ?? '').toString(),
            'alcance_max': (payload['alcance_max'] ?? '').toString(),
            'ubicacion': _clienteDestinoCtrl.text.trim(),
            'pdf_path_local': pdfPath,
            'cantidad_celdas': _celdas.length,
            'celdas_json': payload['celdas_json'],
            'datos_tecnicos_json': datosJsonStr,
            'correo_cliente': correoCapturado,
            'email_enviado': (subio && correoCapturado.isNotEmpty) ? 1 : 0,
            'estado': 'COMPLETADA_DIGITAL',
            'estatus': 'Cerrado',
            'sync_check_status': subio ? 'SUBIDA_SERVIDOR' : 'PENDIENTE_SUBIDA',
            'sync_status': subio ? 'SINCRONIZADO' : 'PENDIENTE',
            'needs_push': subio ? 0 : 1,
          });
          if (isOnline) {
            context.read<SyncService>().performSync();
          }
        } catch (_) {}
      }
      try {
        await LocalDbService.instance.sincronizarEquipoLocalDesdeOrden({
          ...widget.orden,
          'folio_os': folio,
          'tipo_documento': 'OSOCC',
          'fecha': fechaServFinal,
          'cliente': _clienteDestinoCtrl.text.trim(),
          'celda_marca': (payload['marca'] ?? '').toString(),
          'celda_modelo': (payload['modelo'] ?? '').toString(),
          'celda_capacidad': (payload['capacidad_nominal'] ?? '').toString(),
          'celda_cantidad': _celdas.length,
          'observaciones': _obsTecnicasCtrl.text.trim(),
        });
      } catch (_) {}

      if (mounted) {
        setState(() => _guardando = false);
        _mostrarDialogoExito(pdfPath, folio, subio, correoCapturado);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _guardando = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Error al finalizar formato $folio: $e'), backgroundColor: Colors.red),
        );
      }
    }
  }

  void _mostrarDialogoExito(String pdfPath, String folio, bool subio, String correo) {
    showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        title: const Row(
          children: [
            Icon(Icons.check_circle_rounded, color: Colors.green, size: 28),
            SizedBox(width: 8),
            Expanded(
              child: Text(
                'Diagnóstico de Celda Finalizado',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
              ),
            ),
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
                  ? 'El PDF oficial fue generado y sincronizado con el servidor central.'
                  : 'El PDF oficial fue guardado localmente y se sincronizará al conectar a internet.',
              style: const TextStyle(fontSize: 13),
            ),
            if (correo.isNotEmpty) ...[
              const SizedBox(height: 6),
              Text(
                'Correo destinatario: $correo\nCC: recepcion@basculaspesa.com.mx',
                style: const TextStyle(fontSize: 12, color: Color(0xFF4B5563)),
              ),
            ],
          ],
        ),
        actions: [
          TextButton.icon(
            onPressed: () => OpenFilex.open(pdfPath),
            icon: const Icon(Icons.picture_as_pdf_outlined, color: _pesaRed),
            label: const Text('Abrir PDF', style: TextStyle(color: _pesaRed)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: _osoccBlue,
              foregroundColor: Colors.white,
            ),
            onPressed: () {
              Navigator.of(ctx).pop();
              Navigator.of(context).pop(true);
            },
            child: const Text('Aceptar'),
          ),
        ],
      ),
    );
  }

  @override
  void dispose() {
    _autoSaveDebounce?.cancel();
    _ordenServicioRefCtrl.dispose();
    _baseMarcaCtrl.dispose();
    _baseModeloCtrl.dispose();
    _baseCapCtrl.dispose();
    _clienteDestinoCtrl.dispose();
    _marcaCtrl.dispose();
    _modeloCtrl.dispose();
    _serieCtrl.dispose();
    _capMaxCtrl.dispose();
    _obsCeldaActivaCtrl.dispose();
    _sensibilidadCtrl.dispose();
    _resistenciaNomCtrl.dispose();
    _colorExcPosCtrl.dispose();
    _colorExcNegCtrl.dispose();
    _colorSigPosCtrl.dispose();
    _colorSigNegCtrl.dispose();
    _colorBlindajeCtrl.dispose();
    for (final c in _chkObsCtrls.values) {
      c.dispose();
    }
    for (final c in _pruebasValorCtrls.values) {
      c.dispose();
    }
    for (final f in _pruebasFocusNodes.values) {
      f.dispose();
    }
    _obsTecnicasCtrl.dispose();
    _tecNombreCtrl.dispose();
    _tecPuestoCtrl.dispose();
    _cliNombreCtrl.dispose();
    _cliPuestoCtrl.dispose();
    _correoCtrl.dispose();
    _sigClienteCtrl.dispose();
    _sigTecnicoCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? 'OSOCC-26-001').toString();
    final fechaRaw = (widget.orden['fecha'] ?? DateFormat('dd/MM/yyyy').format(DateTime.now())).toString();

    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, result) async {
        if (didPop) return;
        await guardarBorrador();
        if (context.mounted) {
          Navigator.of(context).pop(result);
        }
      },
      child: Scaffold(
        backgroundColor: c.canvas,
        appBar: AppBar(
          backgroundColor: c.surface,
          foregroundColor: c.textPrimary,
          elevation: 0,
          bottom: PreferredSize(
            preferredSize: const Size.fromHeight(1),
            child: Divider(height: 1, color: c.border),
          ),
          leading: IconButton(
            icon: const Icon(Icons.arrow_back_rounded),
            tooltip: 'Guardar borrador y volver',
            onPressed: () async {
              await guardarBorrador();
              if (context.mounted) {
                Navigator.of(context).pop();
              }
            },
          ),
          title: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Diagnóstico de Celda de Carga',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary),
              ),
              Text(
                'Folio: $folio · $fechaRaw',
                style: TextStyle(
                  fontSize: 11.5,
                  color: c.textSecondary,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
          actions: [
            Padding(
              padding: const EdgeInsets.only(right: 12),
              child: Center(
                child: InkWell(
                  borderRadius: BorderRadius.circular(6),
                  onTap: _guardando
                      ? null
                      : () async {
                          await guardarBorrador();
                          if (!context.mounted) return;
                          ScaffoldMessenger.of(context).showSnackBar(
                            const SnackBar(
                              content: Text('Borrador de celda guardado localmente.'),
                              duration: Duration(seconds: 2),
                            ),
                          );
                        },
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
                  padding: EdgeInsets.fromLTRB(
                    foldableHorizontalPadding(ctx),
                    12,
                    foldableHorizontalPadding(ctx),
                    32,
                  ),
                  children: [
                    _buildHeaderControlCard(folio, fechaRaw),
                    const SizedBox(height: 12),
                    _buildMultiCeldaControlCard(),
                    const SizedBox(height: 12),
                    _buildSeccion1Card(),
                    if (_celdas.length <= 1) ...[
                      const SizedBox(height: 12),
                      _buildSeccion2Card(),
                    ],
                    const SizedBox(height: 12),
                    _buildSeccion3Card(),
                    const SizedBox(height: 12),
                    _buildSeccion4Card(),
                    const SizedBox(height: 12),
                    KeyedSubtree(key: _firmaSectionKey, child: _buildSeccion5Card()),
                    const SizedBox(height: 22),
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
                                  style: OutlinedButton.styleFrom(
                                    foregroundColor: c.textPrimary,
                                    side: BorderSide(color: c.borderStrong),
                                    minimumSize: const Size(0, 52),
                                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                                  ),
                                ),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: SizedBox(
                                    height: 52,
                                    child: ElevatedButton.icon(
                                      style: ElevatedButton.styleFrom(
                                        backgroundColor: _pesaRed,
                                        foregroundColor: Colors.white,
                                        disabledBackgroundColor: c.surfaceMuted,
                                        disabledForegroundColor: c.textTertiary,
                                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                                        elevation: 0,
                                      ),
                                      onPressed: (_guardando || !_correoCtrl.isValido) ? null : _finalizar,
                                      icon: _guardando
                                          ? const SizedBox(
                                              width: 20,
                                              height: 20,
                                              child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                                            )
                                          : Icon(!_correoCtrl.isValido ? Icons.lock_outline_rounded : Icons.assignment_turned_in_rounded),
                                      label: Text(
                                        _guardando
                                            ? 'Generando PDF Final...'
                                            : 'Confirmar Firma y Finalizar (OSOCC)',
                                        maxLines: 1,
                                        overflow: TextOverflow.ellipsis,
                                        style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.bold),
                                      ),
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ] else ...[
                            SizedBox(
                              height: 52,
                              child: ElevatedButton.icon(
                                style: ElevatedButton.styleFrom(
                                  backgroundColor: _pesaRed,
                                  foregroundColor: Colors.white,
                                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                                  elevation: 0,
                                ),
                                onPressed: _guardando ? null : _abrirVistaPreviaSinFirma,
                                icon: _guardando
                                    ? const SizedBox(
                                        width: 20,
                                        height: 20,
                                        child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2),
                                      )
                                    : const Icon(Icons.preview_outlined),
                                label: Text(
                                  _guardando
                                      ? 'Preparando Vista Previa...'
                                      : (SyncService.esModoRecabarFirmaParaUsuario(widget.orden)
                                          ? 'Abrir Vista Previa y Recabar Firma'
                                          : 'Revisar Vista Previa (Sin Firma)'),
                                  style: const TextStyle(fontSize: 14.5, fontWeight: FontWeight.bold),
                                ),
                              ),
                            ),
                            if (!SyncService.esModoRecabarFirmaParaUsuario(widget.orden)) ...[
                              const SizedBox(height: 8),
                              SizedBox(
                                height: 44,
                                child: OutlinedButton.icon(
                                  style: OutlinedButton.styleFrom(
                                    foregroundColor: c.textPrimary,
                                    backgroundColor: c.surface,
                                    side: BorderSide(color: c.borderStrong),
                                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                                  ),
                                  onPressed: _guardando ? null : _guardarPendienteDeFirmaOsocc,
                                  icon: Icon(Icons.schedule_send_outlined, size: 17, color: c.dotAmber),
                                  label: const Text(
                                    'Guardar Pendiente de Firma (Cliente ausente)',
                                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                                  ),
                                ),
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

  Widget _buildSectionHeader(String title, {String? subtitle}) {
    final c = PesaColors.of(context);
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: c.isDark ? c.elevated : PesaColors.textPrimary,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              title,
              style: const TextStyle(
                color: Colors.white,
                fontSize: 12.5,
                fontWeight: FontWeight.bold,
                letterSpacing: 0.3,
              ),
            ),
          ),
          if (subtitle != null)
            Text(
              subtitle,
              style: const TextStyle(
                color: Colors.white70,
                fontSize: 11,
                fontWeight: FontWeight.w600,
              ),
            ),
        ],
      ),
    );
  }

  Widget _buildHeaderControlCard(String folio, String fecha) {
    final c = PesaColors.of(context);
    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(10),
        side: BorderSide(color: c.border, width: 1),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Wrap(
              spacing: 8,
              runSpacing: 6,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                  decoration: BoxDecoration(
                    color: c.surfaceMuted,
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(color: c.borderStrong),
                  ),
                  child: Text(
                    'FOLIO: $folio',
                    style: TextStyle(
                      color: c.textPrimary,
                      fontWeight: FontWeight.w800,
                      fontSize: 13.5,
                    ),
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                  decoration: BoxDecoration(
                    color: c.surfaceMuted,
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(color: c.border),
                  ),
                  child: Text(
                    'Fecha: $fecha',
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                  decoration: BoxDecoration(
                    color: c.surfaceMuted,
                    borderRadius: BorderRadius.circular(4),
                    border: Border.all(color: c.borderStrong),
                  ),
                  child: Text(
                    _celdas.length > 1
                        ? 'OSOCC DIGITAL (${_celdas.length} CELDAS)'
                        : 'OSOCC DIGITAL (1 CELDA)',
                    style: TextStyle(
                      fontSize: 10.5,
                      fontWeight: FontWeight.bold,
                      color: c.textPrimary,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 12),
            FoldableTwoColumn(
              firstFlex: 2,
              secondFlex: 3,
              horizontalGap: 12,
              verticalGap: 10,
              first: _buildTextField(
                _ordenServicioRefCtrl,
                'Ref. / Orden',
                hint: 'Opcional (ej. OS-26-750)',
              ),
              second: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'Destino:',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: c.textPrimary),
                  ),
                  const SizedBox(height: 4),
                  Wrap(
                    spacing: 8,
                    runSpacing: 6,
                    children: [
                      ChoiceChip(
                        label: const Text('Stock / Laboratorio Interno'),
                        selected: _destinoTipo == 'Stock',
                        showCheckmark: false,
                        selectedColor: PesaColors.brand,
                        backgroundColor: c.elevated,
                        side: BorderSide(color: _destinoTipo == 'Stock' ? PesaColors.brand : c.borderStrong),
                        labelStyle: TextStyle(
                          fontSize: 12,
                          fontWeight: _destinoTipo == 'Stock' ? FontWeight.bold : FontWeight.normal,
                          color: _destinoTipo == 'Stock' ? Colors.white : c.textPrimary,
                        ),
                        onSelected: (_) {
                          setState(() {
                            _destinoTipo = 'Stock';
                            _correoCtrl.esOpcional = true;
                            if (_clienteDestinoCtrl.text.trim().isEmpty) {
                              _clienteDestinoCtrl.text = 'Stock / Taller Básculas PESA';
                            }
                          });
                          _programarAutoGuardado();
                        },
                      ),
                      ChoiceChip(
                        label: const Text('Cliente'),
                        selected: _destinoTipo == 'Cliente',
                        showCheckmark: false,
                        selectedColor: PesaColors.brand,
                        backgroundColor: c.elevated,
                        side: BorderSide(color: _destinoTipo == 'Cliente' ? PesaColors.brand : c.borderStrong),
                        labelStyle: TextStyle(
                          fontSize: 12,
                          fontWeight: _destinoTipo == 'Cliente' ? FontWeight.bold : FontWeight.normal,
                          color: _destinoTipo == 'Cliente' ? Colors.white : c.textPrimary,
                        ),
                        onSelected: (_) {
                          setState(() {
                            _destinoTipo = 'Cliente';
                            _correoCtrl.esOpcional = false;
                          });
                          _programarAutoGuardado();
                        },
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _confirmarQuitarUltimaCelda() async {
    if (_celdas.length <= 1) return;
    _sincronizarUiHaciaCeldaActiva();
    final ultima = _celdas.last;
    final lect = (ultima['lecturas'] is Map) ? ultima['lecturas'] as Map : const {};
    final tieneDatos = (ultima['numero_serie'] ?? '').toString().trim().isNotEmpty ||
        (ultima['observacion'] ?? '').toString().trim().isNotEmpty ||
        lect.values.any((v) => (v ?? '').toString().trim().isNotEmpty);
    if (tieneDatos) {
      final ok = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          title: const Text('Quitar última celda'),
          content: Text(
            'La celda C-${_celdas.length} ya tiene datos capturados. ¿Seguro que deseas quitarla?',
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancelar')),
            ElevatedButton(
              style: ElevatedButton.styleFrom(backgroundColor: _pesaRed, foregroundColor: Colors.white),
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Quitar'),
            ),
          ],
        ),
      );
      if (ok != true || !mounted) return;
    }
    setState(() {
      _celdas.removeLast();
      if (_celdaActivaIdx >= _celdas.length) {
        _cargarCeldaEnUi(_celdas.length - 1);
      }
    });
    _programarAutoGuardado();
  }

  Widget _buildMultiCeldaControlCard() {
    final c = PesaColors.of(context);
    final n = _celdas.isEmpty ? 1 : _celdas.length;
    final completas = contarCeldasOsoccCompletas(_celdas);
    final tituloProgreso = n == 1
        ? 'Diagnóstico de 1 Celda — $completas/1 completa'
        : 'Diagnóstico de $n Celdas — $completas/$n completas';

    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Wrap(
              spacing: 8,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              alignment: WrapAlignment.spaceBetween,
              children: [
                Text(
                  tituloProgreso,
                  style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: c.textPrimary),
                ),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    OutlinedButton.icon(
                      onPressed: n >= kMaxCeldasOsocc
                          ? null
                          : () {
                              _sincronizarUiHaciaCeldaActiva();
                              setState(() {
                                _celdas.add(
                                  crearCeldaOsocc(
                                    _celdas.length + 1,
                                    marca: _baseMarcaCtrl.text.trim(),
                                    modelo: _baseModeloCtrl.text.trim(),
                                    capacidad: _baseCapCtrl.text.trim(),
                                    unidadCapacidad: _baseUnidad,
                                  ),
                                );
                                _cargarCeldaEnUi(_celdas.length - 1);
                              });
                              _programarAutoGuardado();
                            },
                      icon: const Icon(Icons.add_rounded, size: 16),
                      label: const Text('+ Agregar celda', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600)),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: c.textPrimary,
                        side: BorderSide(color: c.borderStrong),
                        visualDensity: VisualDensity.compact,
                      ),
                    ),
                    if (n > 1)
                      OutlinedButton.icon(
                        onPressed: _confirmarQuitarUltimaCelda,
                        icon: const Icon(Icons.remove_circle_outline, size: 16),
                        label: const Text('Quitar última', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600)),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: _pesaRed,
                          side: BorderSide(color: c.borderStrong),
                          visualDensity: VisualDensity.compact,
                        ),
                      ),
                  ],
                ),
              ],
            ),
            if (n > 1) ...[
              const SizedBox(height: 10),
              Container(
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: c.surfaceMuted,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: c.border),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Acelerador: datos comunes para las $n celdas (conserva N/S y lecturas)',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textSecondary),
                    ),
                    const SizedBox(height: 8),
                    FoldableFormGrid(
                      unfoldedColumns: 2,
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        _buildTextField(_baseMarcaCtrl, 'Marca común'),
                        _buildTextField(_baseModeloCtrl, 'Modelo común'),
                        Row(
                          children: [
                            Expanded(
                              child: _buildTextField(
                                _baseCapCtrl,
                                'Capacidad',
                                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                              ),
                            ),
                            const SizedBox(width: 8),
                            SizedBox(
                              width: 78,
                              child: DropdownButtonFormField<String>(
                                value: _baseUnidad,
                                decoration: InputDecoration(
                                  labelText: 'Und',
                                  isDense: true,
                                  contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
                                ),
                                items: const [
                                  DropdownMenuItem(value: 'kg', child: Text('kg')),
                                  DropdownMenuItem(value: 'lb', child: Text('lb')),
                                  DropdownMenuItem(value: 't', child: Text('t')),
                                ],
                                onChanged: (v) {
                                  if (v != null) setState(() => _baseUnidad = v);
                                },
                              ),
                            ),
                          ],
                        ),
                        SizedBox(
                          height: 44,
                          child: OutlinedButton.icon(
                            onPressed: () {
                              _sincronizarUiHaciaCeldaActiva();
                              setState(() {
                                aplicarDatosBaseACeldas(
                                  _celdas,
                                  marca: _baseMarcaCtrl.text.trim(),
                                  modelo: _baseModeloCtrl.text.trim(),
                                  capacidad: _baseCapCtrl.text.trim(),
                                  unidad: _baseUnidad,
                                );
                                _cargarCeldaEnUi(_celdaActivaIdx);
                              });
                              _programarAutoGuardado();
                              ScaffoldMessenger.of(context).showSnackBar(
                                SnackBar(
                                  content: Text('Marca/Modelo/Capacidad aplicados a las $n celdas.'),
                                  duration: const Duration(seconds: 2),
                                ),
                              );
                            },
                            icon: const Icon(Icons.done_all_rounded, size: 16),
                            label: Text('Aplicar a las $n celdas', style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700)),
                            style: OutlinedButton.styleFrom(
                              foregroundColor: c.textPrimary,
                              side: BorderSide(color: c.borderStrong),
                              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 10),
              SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                child: Row(
                  children: List.generate(_celdas.length, (idx) {
                    final cel = _celdas[idx];
                    final sel = idx == _celdaActivaIdx;
                    final comp = esCeldaOsoccCompleta(cel);
                    final isFalla = (cel['estado'] ?? '').toString().toLowerCase().contains('falla');
                    return Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: ChoiceChip(
                        showCheckmark: false,
                        selected: sel,
                        selectedColor: PesaColors.brand,
                        backgroundColor: c.surfaceMuted,
                        side: BorderSide(color: sel ? PesaColors.brand : c.borderStrong),
                        label: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              'C-${idx + 1}',
                              style: TextStyle(
                                fontSize: 12,
                                fontWeight: FontWeight.w700,
                                color: sel ? Colors.white : c.textPrimary,
                              ),
                            ),
                            if (comp) ...[
                              const SizedBox(width: 4),
                              Icon(
                                Icons.check_rounded,
                                size: 14,
                                color: sel ? Colors.white : c.dotGreen,
                              ),
                            ],
                            if (isFalla) ...[
                              const SizedBox(width: 4),
                              Container(
                                width: 6,
                                height: 6,
                                decoration: BoxDecoration(
                                  color: sel ? Colors.white : PesaColors.brand,
                                  shape: BoxShape.circle,
                                ),
                              ),
                            ],
                          ],
                        ),
                        onSelected: (_) {
                          if (idx == _celdaActivaIdx) return;
                          _sincronizarUiHaciaCeldaActiva();
                          setState(() => _cargarCeldaEnUi(idx));
                        },
                      ),
                    );
                  }),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildSeccion1Card() {
    final c = PesaColors.of(context);
    final esMulti = _celdas.length > 1;
    final celdaNum = _celdaActivaIdx + 1;
    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSectionHeader(
              esMulti
                  ? '1. DATOS DE CELDA C-$celdaNum DE ${_celdas.length}'
                  : '1. DATOS DE IDENTIFICACIÓN DE LA CELDA',
            ),
            if (_equiposCliente.isNotEmpty) ...[
              const SizedBox(height: 8),
              OutlinedButton.icon(
                onPressed: () async {
                  final sel = await showSelectorBasculasSheet(
                    context,
                    _equiposCliente,
                    multiSelect: false,
                    title: 'Precargar desde báscula registrada (${_equiposCliente.length})',
                  );
                  if (sel != null && sel.isNotEmpty && mounted) {
                    final eq = sel.first;
                    setState(() {
                      _equipoCoincidente = eq;
                      final cm = (eq['celda_marca'] ?? '').toString().trim();
                      final cmod = (eq['celda_modelo'] ?? '').toString().trim();
                      final ccap = (eq['celda_capacidad'] ?? '').toString().replaceAll(RegExp(r'[^0-9.]'), '').trim();
                      if (cm.isNotEmpty) _marcaCtrl.text = cm;
                      if (cmod.isNotEmpty) _modeloCtrl.text = cmod;
                      if (ccap.isNotEmpty) _capMaxCtrl.text = ccap;
                    });
                    _programarAutoGuardado();
                  }
                },
                icon: const Icon(Icons.scale_outlined, size: 16),
                label: Text(
                  'Precargar celdas de báscula (${_equiposCliente.length})',
                  style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
                ),
              ),
            ],
            if (_equipoCoincidente != null) ...[
              const SizedBox(height: 6),
              EquipoExpedienteBanner(
                equipo: _equipoCoincidente!,
                onVerHistorial: () => showEquipoHistorialSheet(context, _equipoCoincidente!),
              ),
            ],
            const SizedBox(height: 12),
            _buildTextField(
              _clienteDestinoCtrl,
              'Cliente / Destino *',
              hint: 'Stock / Taller Básculas PESA o Razón Social del Cliente',
              fieldKey: 'cliente_destino',
            ),
            const SizedBox(height: 10),
            FoldableFormGrid(
              unfoldedColumns: 2,
              spacing: 10,
              runSpacing: 10,
              children: [
                _buildTextField(_marcaCtrl, 'Marca *', fieldKey: 'marca'),
                _buildTextField(_modeloCtrl, 'Modelo *', fieldKey: 'modelo'),
                _buildTextField(_serieCtrl, 'Número de Serie *', fieldKey: 'serie'),
                Row(
                  children: [
                    Expanded(
                      child: _buildTextField(
                        _capMaxCtrl,
                        'Capacidad Nominal (Max) *',
                        hint: 'Ej. 50000',
                        keyboardType: const TextInputType.numberWithOptions(decimal: true),
                        fieldKey: 'capacidad_nominal',
                      ),
                    ),
                    const SizedBox(width: 8),
                    SizedBox(
                      width: 88,
                      child: DropdownButtonFormField<String>(
                        value: _unidadCap,
                        decoration: InputDecoration(
                          labelText: 'Unidad',
                          isDense: true,
                          contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                          border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
                        ),
                        items: const [
                          DropdownMenuItem(value: 'kg', child: Text('kg')),
                          DropdownMenuItem(value: 'lb', child: Text('lb')),
                          DropdownMenuItem(value: 't', child: Text('t')),
                        ],
                        onChanged: (v) {
                          if (v != null) {
                            setState(() => _unidadCap = v);
                            _programarAutoGuardado();
                          }
                        },
                      ),
                    ),
                  ],
                ),
                _buildTextField(
                  _obsCeldaActivaCtrl,
                  'Observación de celda C-${_celdaActivaIdx + 1} (opcional)',
                  hint: 'Ej. Lectura fuera de rango o cable dañado',
                ),
                Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Estado de Celda C-${_celdaActivaIdx + 1}',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textSecondary),
                    ),
                    const SizedBox(height: 4),
                    Wrap(
                      spacing: 8,
                      children: ['OK', 'Falla'].map((opt) {
                        final sel = _estadoCeldaActiva == opt;
                        final activeColor = opt == 'Falla' ? _pesaRed : c.textPrimary;
                        return ChoiceChip(
                          label: Text(opt),
                          selected: sel,
                          showCheckmark: false,
                          selectedColor: activeColor,
                          backgroundColor: c.elevated,
                          side: BorderSide(color: sel ? activeColor : c.borderStrong),
                          labelStyle: TextStyle(
                            fontSize: 12,
                            fontWeight: FontWeight.w700,
                            color: sel ? Colors.white : c.textPrimary,
                          ),
                          onSelected: (_) {
                            setState(() {
                              _estadoCeldaActiva = opt;
                              _sincronizarUiHaciaCeldaActiva();
                            });
                            _programarAutoGuardado();
                          },
                        );
                      }).toList(),
                    ),
                  ],
                ),
                if (_celdas.length <= 1) ...[
                  _buildTextField(
                    _sensibilidadCtrl,
                    'Sensibilidad Nominal (mV/V)',
                    hint: 'Ej. 2.0 mV/V, 3.0 mV/V',
                  ),
                  _buildTextField(
                    _resistenciaNomCtrl,
                    'Resistencia Nominal Ent./Sal. (Ohms)',
                    hint: 'Ej. 350 Ω / 700 Ω',
                  ),
                ],
              ],
            ),
            if (_celdas.length <= 1) ...[
              const SizedBox(height: 12),
              Text(
                'Configuración de Cables / Colores:',
                style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.bold, color: c.textPrimary),
              ),
              const SizedBox(height: 8),
              FoldableFormGrid(
                unfoldedColumns: 3,
                spacing: 8,
                runSpacing: 8,
                children: [
                  _buildTextField(_colorExcPosCtrl, 'Exc+'),
                  _buildTextField(_colorExcNegCtrl, 'Exc-'),
                  _buildTextField(_colorSigPosCtrl, 'Sig+'),
                  _buildTextField(_colorSigNegCtrl, 'Sig-'),
                  _buildTextField(_colorBlindajeCtrl, 'Blindaje'),
                  DropdownButtonFormField<String>(
                    value: _senseOption,
                    decoration: InputDecoration(
                      labelText: 'Sense',
                      isDense: true,
                      contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                      border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                    items: const [
                      DropdownMenuItem(value: 'No', child: Text('No')),
                      DropdownMenuItem(value: 'Sí', child: Text('Sí')),
                    ],
                    onChanged: (v) {
                      if (v != null) {
                        setState(() => _senseOption = v);
                        _programarAutoGuardado();
                      }
                    },
                  ),
                ],
              ),
            ],
            const SizedBox(height: 12),
            SizedBox(
              width: double.infinity,
              height: 46,
              child: OutlinedButton.icon(
                style: OutlinedButton.styleFrom(
                  foregroundColor: c.textPrimary,
                  backgroundColor: c.surface,
                  side: BorderSide(color: c.borderStrong, width: 1.2),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                ),
                onPressed: () async {
                  final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? '').toString().trim();
                  if (folio.isEmpty) return;
                  _programarAutoGuardado();
                  final parcial = <String, dynamic>{
                    'marca': _marcaCtrl.text.trim(),
                    'modelo': _modeloCtrl.text.trim(),
                    'serie': _serieCtrl.text.trim(),
                    'ns': _serieCtrl.text.trim(),
                    'capacidad_maxima': '${_capMaxCtrl.text.trim()} $_unidadCap'.trim(),
                    'ubicacion': _clienteDestinoCtrl.text.trim(),
                    'tipo_instrumento': 'Celda de Carga',
                  };
                  final ok = await context.read<SyncService>().guardarYSincronizarInstrumentoParcial(
                        folio,
                        parcial,
                        localId: widget.orden['local_id'] as int?,
                      );
                  if (mounted) {
                    final etiq = construirEtiquetaInstrumento({'folio_os': folio, ...parcial});
                    ScaffoldMessenger.of(context).showSnackBar(
                      SnackBar(
                        backgroundColor: ok ? const Color(0xFF15803D) : const Color(0xFF1D1D1F),
                        content: Text(
                          ok
                              ? 'Equipo guardado y sincronizado (orden sigue En Proceso): $etiq'
                              : 'Equipo guardado localmente (se sincronizará al conectar): $etiq',
                        ),
                      ),
                    );
                  }
                },
                icon: const Icon(Icons.cloud_upload_outlined, size: 18),
                label: const Text(
                  'Guardar Datos de Equipo (Sin Finalizar)',
                  style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSeccion2Card() {
    final c = PesaColors.of(context);
    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSectionHeader(
              '2. INSPECCIÓN FÍSICA Y MECÁNICA DE LA CELDA',
              subtitle: 'Criterio: [B] Bueno  [R] Regular  [M] Malo  [N/A]',
            ),
            const SizedBox(height: 10),
            for (int i = 1; i <= 6; i++) _buildChecklistRow(i, _checklistLabels[i]!),
          ],
        ),
      ),
    );
  }

  Widget _buildChecklistRow(int numPt, String label) {
    final c = PesaColors.of(context);
    final currentVal = _chkEstado[numPt] ?? 'B';
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: numPt.isEven ? c.surfaceMuted : c.surface,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: c.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              Expanded(
                flex: 3,
                child: Text(
                  '$numPt. $label',
                  style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                ),
              ),
              const SizedBox(width: 8),
              Wrap(
                spacing: 6,
                children: ['B', 'R', 'M', 'N/A'].map((opt) {
                  final selected = currentVal == opt;
                  Color activeColor = _osoccBlue;
                  if (opt == 'B') activeColor = const Color(0xFF15803D);
                  if (opt == 'R') activeColor = const Color(0xFFB45309);
                  if (opt == 'M') activeColor = _pesaRed;
                  return InkWell(
                    onTap: () {
                      setState(() => _chkEstado[numPt] = opt);
                      _programarAutoGuardado();
                    },
                    borderRadius: BorderRadius.circular(6),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                      decoration: BoxDecoration(
                        color: selected ? activeColor : c.elevated,
                        borderRadius: BorderRadius.circular(6),
                        border: Border.all(
                          color: selected ? activeColor : c.borderStrong,
                        ),
                      ),
                      child: Text(
                        opt,
                        style: TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.bold,
                          color: selected ? Colors.white : c.textPrimary,
                        ),
                      ),
                    ),
                  );
                }).toList(),
              ),
            ],
          ),
          const SizedBox(height: 6),
          SizedBox(
            height: 36,
            child: TextField(
              controller: _chkObsCtrls[numPt],
              style: const TextStyle(fontSize: 12),
              decoration: InputDecoration(
                hintText: 'Obs. punto $numPt (opcional)',
                isDense: true,
                contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(6)),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildSeccion3Card() {
    final c = PesaColors.of(context);
    final cover = isCoverScreen(context);
    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSectionHeader(
              _celdas.length > 1
                  ? 'LECTURAS ELÉCTRICAS — CELDA C-${_celdaActivaIdx + 1} DE ${_celdas.length}'
                  : '3. PRUEBAS Y MEDICIONES ELÉCTRICAS UNITARIAS (SIN CARGA)',
              subtitle: _celdas.length > 1 ? 'Ohms / mV' : '1 Celda Unitaria',
            ),
            const SizedBox(height: 10),
            if (!cover) ...[
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
                decoration: BoxDecoration(
                  color: c.tableHead,
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(color: c.border),
                ),
                child: Row(
                  children: [
                    Expanded(
                      flex: 4,
                      child: Text(
                        'PARÁMETRO ELÉCTRICO',
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ),
                    SizedBox(
                      width: 55,
                      child: Text(
                        'UND',
                        textAlign: TextAlign.center,
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ),
                    Expanded(
                      flex: 3,
                      child: Text(
                        'VALOR MEDIDO',
                        textAlign: TextAlign.center,
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ),
                    Expanded(
                      flex: 3,
                      child: Text(
                        'ESTADO',
                        textAlign: TextAlign.center,
                        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 6),
            ],
            for (final spec in _pruebasElectricasSpec) _buildPruebaElectricaRow(spec, cover: cover),
          ],
        ),
      ),
    );
  }

  Widget _buildPruebaElectricaRow(Map<String, String> spec, {bool cover = false}) {
    final c = PesaColors.of(context);
    final int idx = int.parse(spec['idx']!);
    final String label = spec['label']!;
    final String unidad = spec['unidad']!;
    final List<String> opciones = idx == 12 ? ['> 5000 MΩ (OK)', 'Fuga'] : ['OK', 'Falla'];
    final String currentEst = _pruebasEstado[idx] ?? opciones.first;

    final valueInput = SizedBox(
      height: cover ? 44 : 38,
      child: TextField(
        controller: _pruebasValorCtrls[idx],
        focusNode: _pruebasFocusNodes[idx],
        keyboardType: const TextInputType.numberWithOptions(decimal: true, signed: true),
        textInputAction: idx < 12 ? TextInputAction.next : TextInputAction.done,
        onSubmitted: (_) {
          if (idx < 12) {
            _pruebasFocusNodes[idx + 1]?.requestFocus();
          } else {
            FocusScope.of(context).unfocus();
          }
        },
        textAlign: TextAlign.center,
        style: const TextStyle(
          fontSize: 13,
          fontWeight: FontWeight.w600,
          fontFeatures: [FontFeature.tabularFigures()],
        ),
        decoration: InputDecoration(
          hintText: 'Valor ($unidad)',
          isDense: true,
          contentPadding: const EdgeInsets.symmetric(horizontal: 8, vertical: 10),
          border: OutlineInputBorder(borderRadius: BorderRadius.circular(6)),
        ),
      ),
    );

    final statusControl = PesaSegmentedSelector<String>(
      options: opciones,
      selected: currentEst,
      labelBuilder: (opt) => opt,
      onChanged: (opt) {
        setState(() => _pruebasEstado[idx] = opt);
        _programarAutoGuardado();
      },
    );

    if (cover) {
      return Container(
        margin: const EdgeInsets.only(bottom: 8),
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: idx.isEven ? c.surfaceMuted : c.surface,
          borderRadius: BorderRadius.circular(8),
          border: Border.all(color: c.border),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    '$idx. $label',
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: c.textPrimary),
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                  decoration: BoxDecoration(
                    color: c.elevated,
                    borderRadius: BorderRadius.circular(5),
                    border: Border.all(color: c.borderStrong),
                  ),
                  child: Text(
                    unidad,
                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textSecondary),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            valueInput,
            const SizedBox(height: 8),
            statusControl,
          ],
        ),
      );
    }

    return Container(
      margin: const EdgeInsets.only(bottom: 6),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: idx.isEven ? c.surfaceMuted : c.surface,
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: c.border),
      ),
      child: Row(
        children: [
          Expanded(
            flex: 4,
            child: Text(
              '$idx. $label',
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textPrimary),
            ),
          ),
          SizedBox(
            width: 55,
            child: Text(
              unidad,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: c.textSecondary),
            ),
          ),
          Expanded(
            flex: 3,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 6),
              child: valueInput,
            ),
          ),
          Expanded(
            flex: 3,
            child: statusControl,
          ),
        ],
      ),
    );
  }

  Widget _buildSeccion4Card() {
    final c = PesaColors.of(context);
    final dictamenOptions = [
      {
        'val': 'OPERATIVA',
        'label': 'OPERATIVA / EN TOLERANCIA (Apta para instalación o calibración)',
        'color': c.dotGreen,
      },
      {
        'val': 'REPARABLE',
        'label': 'REPARABLE (Requiere reemplazo de cable, conector o reapriete)',
        'color': c.dotAmber,
      },
      {
        'val': 'DAÑADA',
        'label': 'DAÑADA / DESCALIBRADA (Sobrecarga, galgas abiertas o fuga - FUERA DE SERVICIO)',
        'color': c.brandAccent,
      },
    ];

    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSectionHeader('4. DICTAMEN TÉCNICO Y OBSERVACIONES'),
            const SizedBox(height: 12),
            Text(
              'Observaciones Técnicas y Diagnóstico:',
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.bold, color: c.textPrimary),
            ),
            const SizedBox(height: 6),
            TextField(
              controller: _obsTecnicasCtrl,
              maxLines: 4,
              style: const TextStyle(fontSize: 13),
              decoration: InputDecoration(
                hintText: 'Detalle el diagnóstico eléctrico y físico de la celda de carga...',
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
                contentPadding: const EdgeInsets.all(10),
              ),
            ),
            if (_celdas.length <= 1) ...[
              const SizedBox(height: 14),
              Text(
                'Dictamen Final de la Celda:',
                style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.bold, color: c.textPrimary),
              ),
              const SizedBox(height: 6),
              for (final opt in dictamenOptions)
                Container(
                  margin: const EdgeInsets.only(bottom: 6),
                  decoration: BoxDecoration(
                    color: _dictamenEstado == opt['val']
                        ? (opt['color'] as Color).withValues(alpha: c.isDark ? 0.16 : 0.1)
                        : c.surfaceMuted,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(
                      color: _dictamenEstado == opt['val']
                          ? (opt['color'] as Color)
                          : c.border,
                      width: _dictamenEstado == opt['val'] ? 1.5 : 1,
                    ),
                  ),
                  child: RadioListTile<String>(
                    dense: true,
                    value: opt['val'] as String,
                    groupValue: _dictamenEstado,
                    activeColor: opt['color'] as Color,
                    title: Text(
                      opt['label'] as String,
                      style: TextStyle(
                        fontSize: 12.5,
                        fontWeight: _dictamenEstado == opt['val'] ? FontWeight.bold : FontWeight.w500,
                        color: _dictamenEstado == opt['val'] ? (opt['color'] as Color) : c.textPrimary,
                      ),
                    ),
                    onChanged: (v) {
                      if (v != null) {
                        setState(() => _dictamenEstado = v);
                        _programarAutoGuardado();
                      }
                    },
                  ),
                ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildSeccion5Card() {
    final c = PesaColors.of(context);
    final esStock = _destinoTipo == 'Stock';
    return Card(
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildSectionHeader('5. FIRMAS DE RESPONSABILIDAD'),
            const SizedBox(height: 12),
            FoldableTwoColumn(
              horizontalGap: 14,
              verticalGap: 12,
              first: Container(
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: c.surfaceMuted,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: c.border),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Evaluó / Técnico Responsable',
                      style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: c.textPrimary),
                    ),
                    const SizedBox(height: 8),
                    _buildTextField(_tecNombreCtrl, 'Nombre del Técnico'),
                    const SizedBox(height: 8),
                    _buildTextField(_tecPuestoCtrl, 'Puesto'),
                    const SizedBox(height: 10),
                    if (_firmaTecPre != null && _usarFirmaPre) ...[
                      Container(
                        height: 120,
                        width: double.infinity,
                        decoration: BoxDecoration(
                          color: PesaColors.signatureCanvas,
                          borderRadius: BorderRadius.circular(8),
                          border: Border.all(color: c.borderStrong),
                        ),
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
                        height: 120,
                        decoration: BoxDecoration(
                          color: PesaColors.signatureCanvas,
                          borderRadius: BorderRadius.circular(8),
                          border: Border.all(color: c.borderStrong),
                        ),
                        child: ClipRRect(
                          borderRadius: BorderRadius.circular(8),
                          child: SignatureGestureShield(
                            child: Signature(
                              controller: _sigTecnicoCtrl,
                              height: 120,
                              backgroundColor: PesaColors.signatureCanvas,
                            ),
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
                decoration: BoxDecoration(
                  color: c.surfaceMuted,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: c.border),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      esStock
                          ? 'Recibió / Almacén o Laboratorio (Opcional en Stock)'
                          : 'Recibió / Cliente (Obligatorio)',
                      style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: c.textPrimary),
                    ),
                    const SizedBox(height: 8),
                    _buildTextField(
                      _cliNombreCtrl,
                      esStock ? 'Nombre de quien recibe (opcional)' : 'Nombre de quien recibe *',
                    ),
                    if (_contactosSugeridos.isNotEmpty) ...[
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        children: _contactosSugeridos.take(4).map((contacto) {
                          return ActionChip(
                            label: Text(contacto, style: const TextStyle(fontSize: 11)),
                            onPressed: () {
                              setState(() => _cliNombreCtrl.text = contacto);
                              _programarAutoGuardado();
                            },
                          );
                        }).toList(),
                      ),
                    ],
                    const SizedBox(height: 8),
                    _buildTextField(_cliPuestoCtrl, 'Puesto / Área'),
                    const SizedBox(height: 10),
                    ClienteCorreoPokaYokeCard(
                      controller: _correoCtrl,
                      loteId: _pickFromMap(_datosCombinados, ['id_lote', 'lote']),
                    ),
                    Container(
                      height: 120,
                      decoration: BoxDecoration(
                        color: PesaColors.signatureCanvas,
                        borderRadius: BorderRadius.circular(8),
                        border: Border.all(color: c.borderStrong),
                      ),
                      child: ClipRRect(
                        borderRadius: BorderRadius.circular(8),
                        child: SignatureGestureShield(
                          child: Signature(
                            controller: _sigClienteCtrl,
                            height: 120,
                            backgroundColor: PesaColors.signatureCanvas,
                          ),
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
    );
  }

  Widget _buildTextField(
    TextEditingController ctrl,
    String label, {
    String? hint,
    TextInputType keyboardType = TextInputType.text,
    String? fieldKey,
  }) {
    final c = PesaColors.of(context);
    final isMissing = fieldKey != null && _missingFieldKeys.contains(fieldKey);
    final errColor = c.isDark ? const Color(0xFFF03E55) : const Color(0xFFC8102E);
    final widgetField = TextField(
      controller: ctrl,
      keyboardType: keyboardType,
      style: const TextStyle(fontSize: 13),
      onChanged: (_) {
        if (fieldKey != null && _missingFieldKeys.contains(fieldKey)) {
          setState(() => _missingFieldKeys.remove(fieldKey));
        }
      },
      decoration: InputDecoration(
        labelText: label,
        labelStyle: isMissing ? TextStyle(color: errColor, fontWeight: FontWeight.w700) : null,
        hintText: hint,
        isDense: true,
        contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(8),
          borderSide: BorderSide(color: isMissing ? errColor : c.border, width: isMissing ? 1.8 : 1.0),
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(8),
          borderSide: BorderSide(color: isMissing ? errColor : c.border, width: isMissing ? 1.8 : 1.0),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(8),
          borderSide: BorderSide(color: isMissing ? errColor : c.brandAccent, width: 1.8),
        ),
      ),
    );
    if (fieldKey != null && _fieldKeys.containsKey(fieldKey)) {
      return KeyedSubtree(key: _fieldKeys[fieldKey], child: widgetField);
    }
    return widgetField;
  }
}
