// lib/screens/captura_screen.dart — Captura metrológica digital interactiva
// v4.0: Lógica condicional estricta NOM-010-SCFI-2020 (lookup dual ID+nombre)
//       DVE dentro de sección Inspección · Precarga completa desde OS backend
import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';
import '../utils/fechas_trazabilidad.dart';
import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../services/firma_tecnico_service.dart';
import '../services/local_db_service.dart';
import '../services/pdf_service.dart';
import '../services/sync_service.dart';
import 'pdf_preview_aprobacion_screen.dart';
import '../services/tipo_servicio_rules.dart';
import '../services/metrology_helper.dart';
import '../utils/metrologia_max_prima.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../widgets/pesa_components.dart';
import '../widgets/repetibilidad_table.dart';
import '../widgets/excentricidad_table.dart';
import '../widgets/exactitud_table.dart';
import '../widgets/enlaces_sustitucion_table.dart';
import '../widgets/intervalos_bascula_card.dart';
import '../widgets/nombre_recibe.dart';
import '../widgets/sync_check_badge.dart';
import '../widgets/equipo_expediente_widgets.dart';
import 'remision_captura_screen.dart';
import 'revision_bascula_screen.dart';
import 'levantamiento_proyecto_screen.dart';
import 'levantamiento_metrologico_screen.dart';
import 'observaciones_bascula_screen.dart';
import 'observaciones_celda_screen.dart';
import 'osoi_form_screen.dart';
import 'osocs_form_screen.dart';

class CalibracionAjusteScreen extends StatelessWidget {
  final Map<String, dynamic> orden;
  const CalibracionAjusteScreen({super.key, required this.orden});

  @override
  Widget build(BuildContext context) {
    final String rawFolioUpper = (orden['folio'] ?? orden['folio_os'] ?? orden['folio_rma'] ?? '').toString().trim().toUpperCase();
    final String folioUpper = rawFolioUpper.startsWith('ENT-') ? rawFolioUpper.substring(4) : rawFolioUpper;
    final String tipoDocUpper = (orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final String tipoUpper = (orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();

    if (folioUpper.startsWith('OSOI-') ||
        tipoDocUpper == 'OSOI' ||
        tipoUpper.contains('OSOI') ||
        ((tipoUpper.contains('REVISI') || tipoUpper.contains('OBSERVACION')) && tipoUpper.contains('INDICADOR'))) {
      return OsoiFormScreen(orden: orden);
    }
    if (folioUpper.startsWith('OSOCS-') ||
        tipoDocUpper == 'OSOCS' ||
        tipoUpper.contains('OSOCS') ||
        tipoUpper.contains('CAJA SUMADORA') ||
        tipoUpper.contains('CAJAS SUMADORAS')) {
      return OsocsFormScreen(orden: orden);
    }
    if (folioUpper.startsWith('OSOCC-') ||
        tipoDocUpper == 'OSOCC' ||
        tipoUpper.contains('OSOCC') ||
        tipoUpper.contains('OBSERVACIONES CELDA') ||
        (tipoUpper.contains('DIAGNOSTICO') && tipoUpper.contains('CELDA')) ||
        (tipoUpper.contains('DIAGNÓSTICO') && tipoUpper.contains('CELDA'))) {
      return ObservacionesCeldaScreen(orden: orden);
    }
    if (folioUpper.startsWith('OSOB-') ||
        tipoDocUpper == 'OSOB' ||
        tipoUpper.contains('OSOB') ||
        tipoUpper.contains('OBSERVACION') ||
        (!folioUpper.startsWith('OS-') &&
            !folioUpper.startsWith('RMA-') &&
            !folioUpper.startsWith('RE-') &&
            (tipoUpper.contains('INSPECCION') || tipoUpper.contains('INSPECCIÓN')))) {
      return ObservacionesBasculaScreen(orden: orden);
    }
    final osId = orden['local_id'] as int? ?? 0;
    return CapturaScreen(osId: osId, osData: orden);
  }
}

// ── Constantes de estilo Apple Minimalist (iOS / iPadOS v3.3.1) ────────────
const _kRed  = Color(0xFFC8102E);
const _kDark = Color(0xFF1D1D1F);

// Tipos de instrumento que metrológicamente aplican excentricidad.
const _kExcInstrumentos = {
  'Báscula de plataforma',
  'Báscula camionera',
  'Báscula de ferrocarril',
  'Báscula tolva',
  'Báscula circular',
};

class CapturaScreen extends StatefulWidget {
  final int osId;
  final Map<String, dynamic> osData;
  const CapturaScreen({super.key, required this.osId, required this.osData});

  @override
  State<CapturaScreen> createState() => _CapturaScreenState();
}

class _CapturaScreenState extends State<CapturaScreen>
    with SingleTickerProviderStateMixin {
  late final TabController _tabCtrl;
  Map<String, dynamic> _os = {};

  // ── Reglas metrológicas (formato/folio → nombre → ID) ─────────────────────────
  static int? _intOrNull(dynamic v) =>
      v is int ? v : int.tryParse(v?.toString() ?? '');

  ServiceRules get _rules => getRules(
    id: _intOrNull(_os['id_tipo_servicio']) ?? _intOrNull(_os['tipo_servicio_id']),
    nombre: _os['tipo_servicio']?.toString(),
    folio: (_os['folio_os'] ?? widget.osData['folio_os'])?.toString(),
  );

  /// CCA (+ Inicial J/I/A) solo si el tipo contiene "Calibración" o "CCA".
  bool get _aplicaCCA => _rules.tieneCalibracion;
  /// DVE + Hologramas solo si el tipo contiene "DVE", "Inspección" o "Verificación".
  bool get _aplicaDVE => _rules.tieneInspeccion;

  String get _anioDosDigitos => (DateTime.now().year % 100).toString().padLeft(2, '0');
  String get _prefijoCca => "CCA.$_anioDosDigitos.";
  String get _prefijoDve => "DVE.$_anioDosDigitos.";
  String get _prefijoActivo {
    final bool esDve = (!_rules.tieneCalibracion && _rules.tieneInspeccion) ||
        (_os['tipo_servicio']?.toString().toLowerCase().contains('dve') ?? false);
    return esDve ? _prefijoDve : _prefijoCca;
  }

  // Valores efectivos: regla estricta — CCA solo con Calibración; DVE + Hologramas solo con Inspección/Verificación.
  String get _ccaEf       => _aplicaCCA ? limpiarNumeroRegulatorio(_ccaCtrl.text) : '';
  String get _numeroDveEf => _aplicaDVE ? limpiarNumeroRegulatorio(_numeroDveCtrl.text) : '';
  bool   get _jEf         => _aplicaCCA && _jChecked;
  bool   get _iEf         => _aplicaCCA && _iChecked;
  bool   get _aEf         => _aplicaCCA && _aChecked;
  String get _dveEf       => _aplicaDVE ? _divVerCtrl.text.trim() : '';
  String get _holoAntEf   => _aplicaDVE ? _holoAntCtrl.text.trim() : '';
  String get _holoActEf   => _aplicaDVE ? _holoActCtrl.text.trim() : '';

  /// Carga de sustitución OPCIONAL: solo aplica si el técnico eligió "Sí"
  /// y capturó un valor > 0. Vacío / 0 / "No" ⇒ aplica_sustitucion = false.
  double? get _pesoSustituto {
    final v = double.tryParse(_masaPatronCtrl.text.trim().replaceAll(',', '.'));
    return (v != null && v > 0) ? v : null;
  }
  double? get _factorSustituto {
    final v = double.tryParse(_factorSustCtrl.text.trim().replaceAll(',', '.'));
    return (v != null && v > 0) ? v : null;
  }
  bool get _hasValidSustitutos {
    for (final s in _sustitutosRows) {
      final p = double.tryParse((s['peso'] ?? '').toString().replaceAll(',', '.').replaceAll(' ', ''));
      if (p != null && p > 0) return true;
    }
    return false;
  }
  bool get _aplicaSustitucion => _usaSustitucion;

  // ── Controladores Paso 0 — Instrumento ───────────────────────────────────
  final _marcaCtrl      = TextEditingController();
  final _modeloCtrl     = TextEditingController();
  final _marcaFocusNode    = FocusNode();
  final _modeloFocusNode   = FocusNode();
  final _nsFocusNode       = FocusNode();
  final _idEquipoFocusNode = FocusNode();
  List<String> _marcasSugeridas  = [];
  List<String> _modelosSugeridos = [];
  List<Map<String, dynamic>> _historialInstrumentos = [];
  List<Map<String, dynamic>> _equiposCliente = [];
  Map<String, dynamic>? _equipoCoincidente;
  bool _savingParcial = false;
  final _nsCtrl         = TextEditingController();
  final _idEquipoCtrl   = TextEditingController();
  final _capMaxCtrl     = TextEditingController();
  final _divMinCtrl     = TextEditingController();
  final _divVerCtrl     = TextEditingController(); // Div. Verificación (e) en kg
  final _ubicCtrl       = TextEditingController();
  final _ccaCtrl        = TextEditingController(); // Número CCA independiente (ej. CCA.26.02163)
  final _numeroDveCtrl  = TextEditingController(); // Número DVE independiente (ej. DVE.26.00412)
  final _holoAntCtrl    = TextEditingController();
  final _holoActCtrl    = TextEditingController();
  final _masaPatronCtrl = TextEditingController();
  final _factorSustCtrl = TextEditingController();
  final _tipoInstOtroCtrl = TextEditingController();
  final _excOtroCtrl      = TextEditingController();

  String? _tipoInstrumento;
  String  _funcionamiento = 'Electrónico'; // nuevo campo
  int     _puntosApoyo    = 4;               // nuevo campo
  String  _unidadMedida   = 'kg';            // selector 'kg' o 'g'
  String  _geometriaExcentricidad = 'Plataforma'; // Plataforma | Circular | Camionera
  int     _numSeccionesExc = 4;              // para Camionera (3, 4, 5, 6...)
  bool    _jChecked = false, _iChecked = false, _aChecked = false;
  bool    _usaSustitucion = false;
  int     _numEnlacesSustitucion = 5;
  bool    _esMultiIntervalo = false;
  List<Map<String, double>> _intervalos = [];
  String? _intervalosError;
  bool?   _aplExcOverride;  // null = auto-determinar por instrumento
  String  _motivoNoExcentricidad = 'Tolva'; // Grúa | Patín | Tanque | Tolva | Silo | Otro
  String  _fechaServicioIso = '';

  bool get _fechaServicioBloqueada {
    final orig = (_os['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
    if (orig == 'AJUSTE_ADMIN') return true;
    if (resolverFechaConclusionRaw(_os).isNotEmpty) return true;
    final est = (_os['estatus'] ?? _os['estado'] ?? '').toString().trim().toUpperCase();
    if (est.contains('CERRAD') || est.contains('COMPLETAD') || est.contains('FIRMAD')) {
      return true;
    }
    return false;
  }

  void _sincronizarFechaServicioInicial() {
    final fs = normalizarFechaIso(_os['fecha_servicio']);
    if (fs.isNotEmpty) {
      _fechaServicioIso = fs;
      return;
    }
    final orig = (_os['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
    final f = normalizarFechaIso(_os['fecha']);
    if (f.isNotEmpty &&
        (orig == 'AJUSTE_ADMIN' || orig == 'CAPTURA' || orig == 'PENDIENTE_FIRMA' || resolverFechaConclusionRaw(_os).isNotEmpty)) {
      _fechaServicioIso = f;
      _os['fecha_servicio'] = f;
      return;
    }
    _fechaServicioIso = '';
  }

  void _autoCongelarFechaServicioSiHayLecturas() {
    if (_fechaServicioIso.isNotEmpty || _fechaServicioBloqueada) return;
    if (!tieneAlgunaLecturaReal(_repRows) &&
        !tieneAlgunaLecturaReal(_excRows) &&
        !tieneAlgunaLecturaReal(_exacRows)) {
      return;
    }
    final hoy = normalizarFechaIso(DateTime.now().toIso8601String());
    if (hoy.isEmpty) return;
    if (!mounted) return;
    setState(() {
      _fechaServicioIso = hoy;
      _os['fecha_servicio'] = hoy;
      _os['fecha'] = hoy;
      final orig = (_os['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
      if (orig != 'AJUSTE_ADMIN') {
        _os['fecha_servicio_origen'] = 'CAPTURA';
      }
    });
  }

  Future<void> _seleccionarFechaServicio() async {
    if (_fechaServicioBloqueada) return;
    final now = DateTime.now();
    DateTime initial = now;
    if (_fechaServicioIso.length >= 10) {
      final parsed = DateTime.tryParse(_fechaServicioIso);
      if (parsed != null && !parsed.isAfter(now)) initial = parsed;
    }
    final picked = await showDatePicker(
      context: context,
      initialDate: initial,
      firstDate: DateTime(2020),
      lastDate: now,
      helpText: 'Fecha real de ejecución del servicio en planta',
    );
    if (picked == null || !mounted) return;
    final iso = '${picked.year.toString().padLeft(4, '0')}-'
        '${picked.month.toString().padLeft(2, '0')}-'
        '${picked.day.toString().padLeft(2, '0')}';
    setState(() {
      _fechaServicioIso = iso;
      _os['fecha_servicio'] = iso;
      _os['fecha'] = iso;
      _os['fecha_servicio_origen'] = 'CAPTURA';
    });
    _programarAutoGuardadoBorrador();
  }

  bool get _esTipoInstOtro => (_tipoInstrumento ?? '').trim().toLowerCase() == 'otro';

  String get _tipoInstrumentoEfectivo => resolverTipoInstrumentoLimpio(
        _tipoInstrumento,
        otroTexto: _tipoInstOtroCtrl.text,
      );

  bool get _esMotivoExcOtro => esMotivoExcentricidadOtro(
        _motivoNoExcentricidad,
        excentricidadIcono: _os['excentricidad_icono']?.toString(),
      );

  String get _excentricidadIconoEfectivo =>
      _aplExc ? '' : (_esMotivoExcOtro ? 'OTRO' : '');

  String get _excentricidadOtroEfectivo =>
      (!_aplExc && _esMotivoExcOtro) ? _excOtroCtrl.text.trim() : '';

  void _syncMotivoNoExcToOs(String mot, {bool clear = false}) {
    if (clear) {
      _os['motivo_no_excentricidad'] = '';
      _os['tipo_no_apto'] = '';
      _os['motivo_no_aplica'] = '';
      _os['tipo_no_aplica_exc'] = null;
      _os['excentricidad_icono'] = '';
      _os['excentricidad_otro_especificacion'] = '';
      return;
    }
    final isOtro = esMotivoExcentricidadOtro(mot);
    _motivoNoExcentricidad = isOtro ? 'Otro' : mot;
    final motVal = isOtro ? 'otro' : _motivoNoExcentricidad;
    _os['motivo_no_excentricidad'] = motVal;
    _os['tipo_no_apto'] = motVal;
    _os['motivo_no_aplica'] = motVal;
    _os['tipo_no_aplica_exc'] = motVal.toLowerCase();
    _os['excentricidad_icono'] = isOtro ? 'OTRO' : '';
    _os['excentricidad_otro_especificacion'] = isOtro ? _excOtroCtrl.text.trim() : '';
  }

  void _asignarTipoInstrumentoDesdeRaw(String? tiRaw) {
    final raw = (tiRaw ?? '').trim();
    if (raw.isEmpty) {
      _tipoInstrumento = null;
      _tipoInstOtroCtrl.clear();
      return;
    }
    final norm = _normalizarNombreTipoInstrumento(raw);
    if (norm != null) {
      _tipoInstrumento = norm;
      if (norm.toLowerCase() != 'otro') {
        _tipoInstOtroCtrl.clear();
      }
    } else {
      _tipoInstrumento = 'Otro';
      _tipoInstOtroCtrl.text = raw;
    }
  }

  // ── Lecturas de medición ─────────────────────────────────────────────────
  List<Map<String, dynamic>> _repRows  = [];
  List<Map<String, dynamic>> _excRows  = [];
  List<Map<String, dynamic>> _exacRows = [];
  List<Map<String, dynamic>> _sustitutosRows = [];
  final _obsCtrl                = TextEditingController();
  final _obsFocusNode           = FocusNode();
  final _firmaClienteNombreCtrl = TextEditingController();  // nombre cliente — obligatorio
  final _firmaClienteFocusNode  = FocusNode();
  List<String> _contactosSugeridos = [];
  double? _cargaRepAutoCalculada;
  double? _cargaExcAutoCalculada;
  String _dictamen = 'APTO';
  bool   _saving   = false;
  Timer? _autoSaveDraftTimer;
  bool   _permitirSalida = false;
  bool   _dataLoaded = false;
  int    _dataVersion = 0;
  bool   _mostrarErroresInstrumento = false;
  String _ultimaLeyendaMaxPrima = '';
  bool   _obsMaxPrimaManual = false;
  bool   _actualizandoObsAuto = false;

  static const _tiposInstrumento = [
    'Báscula de plataforma',
    'Báscula camionera',
    'Báscula de ferrocarril',
    'Báscula tolva',
    'Báscula colgante / grúa',
    'Patín hidráulico',
    'Báscula tipo tanque',
    'Báscula tipo silo',
    'Báscula analítica',
    'Báscula de piso',
    'Báscula de mostrador',
    'Báscula circular',
    'Pesa patrón',
    'Tanque / Silo',
    'Otro',
  ];

  // ──────────────────────────────────────────────────────────────────────────

  @override
  void initState() {
    super.initState();
    _tabCtrl = TabController(length: 4, vsync: this);
    _tabCtrl.addListener(() {
      if (mounted) setState(() {});
    });
    _os = Map<String, dynamic>.from(widget.osData);
    _divMinCtrl.addListener(() {
      if (mounted) setState(() {});
    });
    _obsCtrl.addListener(_onObsManualCheck);
    _precargaCampos();
    _normalizarTipoServicio(); // garantiza que id_tipo_servicio nunca quede null si hay nombre
    _loadLocalData();
    _cargarMarcasModelos();
  }

  Future<void> _cargarMarcasModelos() async {
    try {
      final marcas = await LocalDbService.instance.getMarcas();
      final modelos = await LocalDbService.instance.getModelos(marca: _marcaCtrl.text.trim());
      final hist = await LocalDbService.instance.getHistorialInstrumentos(
        clienteId: _intOrNull(_os['id_cliente']),
        cliente: (_os['cliente'] ?? _os['cliente_nombre'])?.toString(),
        sucursalId: _intOrNull(_os['sucursal_id']),
        sucursal: (_os['sucursal'] ?? _os['direccion'])?.toString(),
      );
      final eqReg = await LocalDbService.instance.getEquiposCliente(
        clienteId: _intOrNull(_os['id_cliente']),
        clienteNombre: (_os['cliente'] ?? _os['cliente_nombre'])?.toString(),
        sucursalId: _intOrNull(_os['sucursal_id']),
      );
      final match = await LocalDbService.instance.buscarEquipoCoincidente(
        clienteId: _intOrNull(_os['id_cliente']),
        clienteNombre: (_os['cliente'] ?? _os['cliente_nombre'])?.toString(),
        sucursalId: _intOrNull(_os['sucursal_id']),
        numeroSerie: _nsCtrl.text.trim(),
        idEquipo: _idEquipoCtrl.text.trim(),
      );
      if (mounted) {
        setState(() {
          _marcasSugeridas = marcas;
          _modelosSugeridos = modelos;
          _historialInstrumentos = hist;
          _equiposCliente = eqReg;
          _equipoCoincidente = match;
        });
      }
    } catch (e) {
      debugPrint('[Captura] Error cargando marcas/modelos/historial sugeridos: $e');
    }
  }

  void _aplicarInstrumentoDelHistorial(Map<String, dynamic> inst) {
    setState(() {
      final m = (inst['marca'] ?? '').toString().trim();
      final mod = (inst['modelo'] ?? '').toString().trim();
      final ser = (inst['numero_serie'] ?? inst['serie'] ?? inst['ns'] ?? '').toString().trim();
      final idEq = (inst['id_indicador'] ?? inst['id_equipo'] ?? '').toString().trim();
      final cap = (inst['capacidad_max'] ?? inst['capacidad_maxima'] ?? '').toString().replaceAll(RegExp(r'[^0-9.]'), '').trim();
      final div = formatearDivisionMinima(inst['division_min'] ?? inst['division_minima']).replaceAll(RegExp(r'[^0-9.]'), '').trim();
      final ubic = (inst['ubicacion'] ?? '').toString().trim();
      final tInst = _normalizarNombreTipoInstrumento(inst['tipo_instrumento']?.toString());
      if (inst['id'] != null) {
        _equipoCoincidente = inst;
      }

      if (m.isNotEmpty) {
        _marcaCtrl.text = m;
        _os['marca'] = m;
      }
      if (mod.isNotEmpty) {
        _modeloCtrl.text = mod;
        _os['modelo'] = mod;
      }
      if (ser.isNotEmpty) {
        _nsCtrl.text = ser;
        _os['ns'] = ser;
      }
      if (idEq.isNotEmpty) {
        _idEquipoCtrl.text = idEq;
        _os['id_equipo'] = idEq;
      }
      if (cap.isNotEmpty) {
        _capMaxCtrl.text = cap;
      }
      if (div.isNotEmpty) {
        _divMinCtrl.text = div;
      }
      if (ubic.isNotEmpty) {
        _ubicCtrl.text = ubic;
        _os['ubicacion'] = ubic;
      }
      if (inst['tipo_instrumento'] != null && inst['tipo_instrumento'].toString().trim().isNotEmpty) {
        _asignarTipoInstrumentoDesdeRaw(inst['tipo_instrumento'].toString());
        _os['tipo_instrumento'] = _tipoInstrumentoEfectivo;
        _aplicarParametrosPostTipoInstrumento();
      }
      final ivInfoInst = extraerIntervalosDeMapa(inst);
      _esMultiIntervalo = ivInfoInst.esMulti;
      _intervalos = List<Map<String, double>>.from(ivInfoInst.intervalos);
      _os['es_multi_intervalo'] = _esMultiIntervalo;
      _os['intervalos'] = _esMultiIntervalo ? _intervalos : const <Map<String, double>>[];
      _os['intervalos_json'] = (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null;
      _actualizarCargasSugeridas(force: false);
    });
    if (_marcaCtrl.text.trim().isNotEmpty) {
      _actualizarModelosParaMarca(_marcaCtrl.text.trim());
    }
  }

  Future<void> _guardarEquipoSinFinalizar() async {
    if (_savingParcial) return;
    _guardarDatosInstrumento();
    final folio = (_os['folio_os'] ?? widget.osData['folio_os'] ?? widget.osId.toString()).toString().trim();
    if (folio.isEmpty) return;

    setState(() => _savingParcial = true);
    try {
      final rulesParcial = _rules;
      if (!rulesParcial.esRemision && !rulesParcial.esRevisionCeldas && _esMultiIntervalo) {
        final normParcial = normalizarIntervalos(
          esMultiIntervalo: true,
          intervalos: _intervalos,
          capacidadMax: _capMaxDouble,
          divisionMin: _dValue,
        );
        if (normParcial['es_valido'] != true) {
          _showError(normParcial['error']?.toString() ?? 'Revisa los intervalos múltiples capturados.');
          return;
        }
      }
      final divNorm = formatearDivisionMinima(_divMinCtrl.text.trim());
      final payloadParcial = <String, dynamic>{
        'marca': _marcaCtrl.text.trim(),
        'modelo': _modeloCtrl.text.trim(),
        'serie': _nsCtrl.text.trim(),
        'ns': _nsCtrl.text.trim(),
        'id_indicador': _idEquipoCtrl.text.trim(),
        'id_equipo': _idEquipoCtrl.text.trim(),
        'capacidad_maxima': _capMaxCtrl.text.trim(),
        'division_minima': divNorm,
        'ubicacion': _ubicCtrl.text.trim(),
        'tipo_instrumento': _tipoInstrumentoEfectivo,
        'numero_cca': _ccaEf,
        'numero_dve': _numeroDveEf,
        'aplica_excentricidad': _aplExc,
        'motivo_no_excentricidad': _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'excentricidad_icono': _excentricidadIconoEfectivo,
        'excentricidad_otro_especificacion': _excentricidadOtroEfectivo,
        'es_multi_intervalo': _esMultiIntervalo,
        'intervalos': _esMultiIntervalo ? _intervalos : const <Map<String, double>>[],
        'intervalos_json': (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null,
      };

      await _guardarBorrador(mostrarSnackbar: false);
      bool onlineOk = false;
      if (mounted) {
        onlineOk = await context.read<SyncService>().guardarYSincronizarInstrumentoParcial(
              folio,
              payloadParcial,
              localId: widget.osId,
            );
      } else {
        await LocalDbService.instance.guardarInstrumentoParcialLocal(
          folio,
          payloadParcial,
          localId: widget.osId,
          encolarSync: true,
        );
      }
      await _cargarMarcasModelos();
      try {
        await LocalDbService.instance.sincronizarEquipoLocalDesdeOrden({
          ..._os,
          'folio_os': folio,
          ...payloadParcial,
          'capacidad_max': _capMaxCtrl.text.trim(),
          'division_min': divNorm,
        });
      } catch (_) {}

      if (mounted) {
        final etiq = construirEtiquetaInstrumento({
          'folio_os': folio,
          ...payloadParcial,
        });
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            backgroundColor: onlineOk ? const Color(0xFF15803D) : const Color(0xFF1D4ED8),
            duration: const Duration(seconds: 3),
            content: Text(
              onlineOk
                  ? 'Equipo guardado y sincronizado (orden sigue En Proceso): $etiq'
                  : 'Equipo guardado localmente (se sincronizará al conectar): $etiq',
            ),
          ),
        );
      }
    } catch (e) {
      _showError('No se pudo guardar temporalmente el equipo: $e');
    } finally {
      if (mounted) setState(() => _savingParcial = false);
    }
  }

  /// Diagnóstico del tipo de servicio. Ya NO reescribe `id_tipo_servicio`:
  /// la numeración local no debe viajar al servidor y el nombre/folio tienen
  /// prioridad sobre el ID (hay IDs inconsistentes en PostgreSQL).
  void _normalizarTipoServicio() {
    final r = _rules;
    debugPrint('[Captura] TipoServicio → folio=${_os['folio_os']}  '
        'nombre="${_os['tipo_servicio'] ?? ''}"  id=${_os['id_tipo_servicio']}  '
        '→ formato=${r.formato.name}  CCA=${r.tieneCalibracion}  DVE=${r.tieneInspeccion}');
  }

  Future<void> _actualizarModelosParaMarca(String marca) async {
    try {
      final modelos = await LocalDbService.instance.getModelos(marca: marca.trim());
      if (mounted) {
        setState(() {
          _modelosSugeridos = modelos;
        });
      }
    } catch (e) {
      debugPrint('[Captura] Error actualizando modelos sugeridos: $e');
    }
  }

  /// Precarga TODOS los campos del instrumento con datos que ya vienen
  /// asignados desde Logística / Backend al crear la OS.
  void _precargaCampos() {
    _marcaCtrl.text      = _str('marca');
    _modeloCtrl.text     = _str('modelo');
    // ns / serie: varios alias posibles
    _nsCtrl.text         = _str('ns').isNotEmpty ? _str('ns') : _str('serie');
    _idEquipoCtrl.text   = _str('id_equipo').isNotEmpty ? _str('id_equipo') : _str('id_indicador');
    _ubicCtrl.text       = _str('ubicacion');

    final rawCca = _aplicaCCA ? extraerNumeroCca(_os) : '';
    if (_aplicaCCA && rawCca.isNotEmpty) {
      _ccaCtrl.text = rawCca;
    } else if (_aplicaCCA) {
      _ccaCtrl.text = _prefijoCca;
    } else {
      _ccaCtrl.text = '';
    }
    _ccaCtrl.selection = TextSelection.fromPosition(TextPosition(offset: _ccaCtrl.text.length));

    final rawNumDve = _aplicaDVE ? extraerNumeroDve(_os) : '';
    if (_aplicaDVE && rawNumDve.isNotEmpty) {
      _numeroDveCtrl.text = rawNumDve;
    } else if (_aplicaDVE && !_aplicaCCA) {
      _numeroDveCtrl.text = _prefijoDve;
    } else {
      _numeroDveCtrl.text = '';
    }
    _numeroDveCtrl.selection = TextSelection.fromPosition(TextPosition(offset: _numeroDveCtrl.text.length));

    _holoAntCtrl.text    = _aplicaDVE ? _str('holograma_anterior') : '';
    _holoActCtrl.text    = _aplicaDVE ? _str('holograma_actualizado') : '';

    // Capacidad máxima, división mínima y tipo de instrumento prellenados desde logística
    dynamic dj;
    if (_os['datos_tecnicos_json'] != null) {
      try {
        dj = _os['datos_tecnicos_json'] is String
            ? jsonDecode(_os['datos_tecnicos_json'])
            : _os['datos_tecnicos_json'];
      } catch (_) {}
    }

    final max = _os['capacidad_maxima'] ?? _os['alcance_max'] ?? _os['capacidad_max'] ?? _os['cap_max'] ??
                (dj is Map ? (dj['capacidad_maxima'] ?? dj['alcance_max'] ?? dj['capacidad_max']) : null);
    final div = _os['division_minima']  ?? _os['div_minima'] ?? _os['division'] ?? _os['div_min'] ??
                (dj is Map ? (dj['division_minima'] ?? dj['div_minima'] ?? dj['division']) : null);
    final dve = _os['div_verificacion'] ?? (dj is Map ? dj['div_verificacion'] : null);

    if (max != null && max.toString().trim().isNotEmpty) {
      final s = max.toString().replaceAll(RegExp(r'[^0-9.]'), '').trim();
      _capMaxCtrl.text = s;
    } else {
      final capStr = _str('instrumento_capacidad');
      _capMaxCtrl.text = capStr.isNotEmpty
          ? capStr.replaceAll(RegExp(r'[^0-9.]'), '').trim()
          : '';
    }

    if (div != null && div.toString().trim().isNotEmpty) {
      final s = formatearDivisionMinima(div).replaceAll(RegExp(r'[^0-9.]'), '').trim();
      _divMinCtrl.text = s;
    } else {
      final divStr = _str('instrumento_division');
      _divMinCtrl.text = divStr.isNotEmpty
          ? formatearDivisionMinima(divStr).replaceAll(RegExp(r'[^0-9.]'), '').trim()
          : '';
    }
    _divVerCtrl.text = dve != null ? dve.toString() : '';

    // Tipo de instrumento prellenado desde logística (o null si viene vacío para captura manual)
    final tiRaw = _str('tipo_instrumento').isNotEmpty
        ? _str('tipo_instrumento')
        : (_str('tipo_bascula').isNotEmpty
            ? _str('tipo_bascula')
            : (dj is Map ? (dj['tipo_instrumento'] ?? dj['tipo_bascula'])?.toString() : ''));

    _asignarTipoInstrumentoDesdeRaw(tiRaw);
    final ivInit = extraerIntervalosDeMapa(_os);
    _esMultiIntervalo = ivInit.esMulti;
    _intervalos = List<Map<String, double>>.from(ivInit.intervalos);
    _aplicarParametrosPostTipoInstrumento();
    _sincronizarFechaServicioInicial();
  }

  String? _normalizarNombreTipoInstrumento(String? tiRaw) {
    if (tiRaw == null || tiRaw.trim().isEmpty) return null;
    final ti = tiRaw.trim();
    if (_tiposInstrumento.contains(ti)) return ti;
    final tiLower = ti.toLowerCase();
    if (tiLower == 'otro' || tiLower == 'otro (especificar)' || tiLower == '__otro__') {
      return 'Otro';
    }
    for (final item in _tiposInstrumento) {
      if (item.toLowerCase() == tiLower) return item;
    }
    if (tiLower.contains('tanque') && tiLower.contains('silo')) {
      return 'Tanque / Silo';
    } else if (tiLower.contains('silo')) {
      return 'Báscula tipo silo';
    } else if (tiLower.contains('tanque')) {
      return 'Báscula tipo tanque';
    } else if (tiLower.contains('patin') || tiLower.contains('patín') || tiLower.contains('transpaleta')) {
      return 'Patín hidráulico';
    } else if (tiLower.contains('camion') || tiLower.contains('puente')) {
      return 'Báscula camionera';
    } else if (tiLower.contains('ferrocarril') || tiLower.contains('ferrovi')) {
      return 'Báscula de ferrocarril';
    } else if (tiLower.contains('plataforma')) {
      return 'Báscula de plataforma';
    } else if (tiLower.contains('circular')) {
      return 'Báscula circular';
    } else if (tiLower.contains('tolva')) {
      return 'Báscula tolva';
    } else if (tiLower.contains('colgante') || tiLower.contains('grúa') || tiLower.contains('grua')) {
      return 'Báscula colgante / grúa';
    } else if (tiLower.contains('analit') || tiLower.contains('analít')) {
      return 'Báscula analítica';
    } else if (tiLower.contains('piso')) {
      return 'Báscula de piso';
    } else if (tiLower.contains('mostrador')) {
      return 'Báscula de mostrador';
    } else if (tiLower.contains('patron') || tiLower.contains('patrón')) {
      return 'Pesa patrón';
    }
    return _tiposInstrumento.contains(ti) ? ti : null;
  }

  void _aplicarParametrosPostTipoInstrumento() {

    // Nuevos campos: Funcionamiento y Puntos de Apoyo
    final func = _str('funcionamiento');
    if (func.isNotEmpty) _funcionamiento = func;
    final pa = _os['puntos_apoyo'];
    if (pa != null && pa != 0 && pa != '') {
      _puntosApoyo = (pa is int) ? pa : int.tryParse(pa.toString()) ?? getPuntosApoyoPorDefecto(_tipoInstrumento, fallback: 4);
    } else {
      _puntosApoyo = getPuntosApoyoPorDefecto(_tipoInstrumento, fallback: 4);
    }

    // Geometría de excentricidad y secciones
    final rawGeo = _str('geometria_excentricidad').isNotEmpty
        ? _str('geometria_excentricidad')
        : _str('geometria_plataforma');
    if (rawGeo.isNotEmpty) {
      final g = rawGeo.toLowerCase().trim();
      if (g.contains('camion') || g.contains('ferro') || g.contains('puente')) {
        _geometriaExcentricidad = 'Camionera';
      } else if (g.contains('circ')) {
        _geometriaExcentricidad = 'Circular';
      } else {
        _geometriaExcentricidad = 'Plataforma';
      }
    } else {
      _geometriaExcentricidad = getGeometriaPorDefecto(_tipoInstrumento);
    }

    final nSec = _resolverSeccionesDeMapa(
      _os,
      excRows: _geometriaExcentricidad == 'Camionera' ? _excRows : null,
      fallback: 4,
    );
    if (_geometriaExcentricidad == 'Camionera') {
      _numSeccionesExc = nSec;
    } else if (_parseValidSecciones(_os['excentricidad_secciones'] ?? _os['num_secciones'] ?? _os['secciones_camionera']) != null) {
      _numSeccionesExc = _parseValidSecciones(_os['excentricidad_secciones'] ?? _os['num_secciones'] ?? _os['secciones_camionera'])!;
    }
    _os['geometria_excentricidad'] = _geometriaExcentricidad;
    _os['geometria_plataforma']    = _geometriaExcentricidad;
    _os['geometria_puntos']        = _geometriaExcentricidad;
    _os['excentricidad_secciones'] = _numSeccionesExc;
    _os['num_secciones']           = _numSeccionesExc;
    _os['secciones_camionera']     = _numSeccionesExc;
    _recortarExcRowsSiCamionera();

    // JIA — pueden venir como bool o int (SQLite)
    _jChecked = _asBool(_os['jia_j']);
    _iChecked = _asBool(_os['jia_i']);
    _aChecked = _asBool(_os['jia_a']);

    // Unidad de medida (kg / g)
    final u = _str('unidad_medida').toLowerCase();
    if (u == 'kg' || u == 'g') {
      _unidadMedida = u;
    }

    // Carga de sustitución: herencia estricta desde Logística o Tanque
    final tLowInit = (_tipoInstrumento ?? '').toLowerCase();
    final bool isTanque = tLowInit.contains('tanque');
    final bool isSilo   = tLowInit.contains('silo') && !isTanque;
    final bool isColg   = tLowInit.contains('colgante') || tLowInit.contains('grúa') || tLowInit.contains('grua') || tLowInit.contains('gancho');
    final bool isPatin  = tLowInit.contains('patin') || tLowInit.contains('patín') || tLowInit.contains('transpaleta');
    final bool isTolva  = tLowInit.contains('tolva');

    Map<String, dynamic> dtInit = const {};
    try {
      final rawDt = _os['datos_tecnicos_json'];
      if (rawDt is String && rawDt.trim().isNotEmpty) {
        final dec = jsonDecode(rawDt);
        if (dec is Map) dtInit = Map<String, dynamic>.from(dec);
      } else if (rawDt is Map) {
        dtInit = Map<String, dynamic>.from(rawDt);
      }
    } catch (_) {}

    final dynamic rawSustInit = _os['aplica_cargas_sustitucion'] ??
        _os['aplica_enlaces_sustitucion'] ??
        dtInit['aplica_cargas_sustitucion'] ??
        dtInit['aplica_enlaces_sustitucion'] ??
        _os['aplica_sustitucion'] ??
        dtInit['aplica_sustitucion'] ??
        _os['usa_sustitucion'] ??
        dtInit['usa_sustitucion'];
    _usaSustitucion = _asBool(rawSustInit);

    final rawEnlInit = _os['cantidad_enlaces'] ??
        _os['num_enlaces_sustitucion'] ??
        _os['num_enlaces'] ??
        dtInit['cantidad_enlaces'] ??
        dtInit['num_enlaces_sustitucion'] ??
        dtInit['num_enlaces'];
    final parsedEnlInit = int.tryParse(rawEnlInit?.toString() ?? '');
    if (parsedEnlInit != null && parsedEnlInit >= 1 && parsedEnlInit <= 20) {
      _numEnlacesSustitucion = parsedEnlInit;
    }

    final rawMotivoInit = (_os['motivo_no_excentricidad'] ??
        _os['tipo_no_apto'] ??
        _os['motivo_no_aplica'] ??
        _os['tipo_no_aplica_exc'])?.toString();
    final rawIconoInit = (_os['excentricidad_icono'] ??
        dtInit['excentricidad_icono'])?.toString();
    final rawExcOtroInit = (_os['excentricidad_otro_especificacion'] ??
        dtInit['excentricidad_otro_especificacion'])?.toString() ?? '';
    if (rawExcOtroInit.trim().isNotEmpty) {
      _excOtroCtrl.text = rawExcOtroInit.trim();
    }
    _motivoNoExcentricidad = inferirMotivoNoExcentricidad(
      rawMotivoInit,
      _tipoInstrumentoEfectivo.isNotEmpty ? _tipoInstrumentoEfectivo : _tipoInstrumento,
      rawIconoInit,
    );

    if (esMotivoExcentricidadOtro(rawMotivoInit, excentricidadIcono: rawIconoInit)) {
      _aplExcOverride = false;
      _os['aplica_excentricidad'] = false;
      _syncMotivoNoExcToOs('Otro');
    } else if (isTanque || isSilo || isColg || isPatin || isTolva) {
      _aplExcOverride = false;
      _os['aplica_excentricidad'] = false;
      final mot = isTanque
          ? 'Tanque'
          : isSilo
              ? 'Silo'
              : isColg
                  ? 'Grúa'
                  : isPatin
                      ? 'Patín'
                      : 'Tolva';
      _syncMotivoNoExcToOs(mot);
    } else if (tLowInit.contains('plataforma') ||
               tLowInit.contains('camion') ||
               tLowInit.contains('puente') ||
               tLowInit.contains('ferro')) {
      _aplExcOverride = true;
      _os['aplica_excentricidad'] = true;
      _syncMotivoNoExcToOs('', clear: true);
    }

    if (_os['sustitutos'] is List) {
      _sustitutosRows = List<Map<String, dynamic>>.from(
        (_os['sustitutos'] as List).map((x) => Map<String, dynamic>.from(x as Map)),
      );
    }
  }

  /// Determina si aplica excentricidad:
  ///   1. Override manual / dinámico del técnico (`_aplExcOverride`)
  ///   2. Flag asignado por Logística (`aplica_excentricidad`)
  ///   3. Inferencia por tipo de instrumento (Tanque y Colgante no aplican por defecto)
  bool get _aplExc {
    if (_aplExcOverride != null) return _aplExcOverride!;
    final tipoLow = (_tipoInstrumento ?? '').toLowerCase();
    if (tipoLow.contains('tanque') || tipoLow.contains('silo') ||
        tipoLow.contains('colgante') || tipoLow.contains('grúa') ||
        tipoLow.contains('grua') || tipoLow.contains('gancho') ||
        tipoLow.contains('patin') || tipoLow.contains('patín') ||
        tipoLow.contains('tolva')) {
      return false;
    }
    if (tipoLow.contains('plataforma') || tipoLow.contains('camion') ||
        tipoLow.contains('puente') || tipoLow.contains('ferro') ||
        tipoLow.contains('piso')) {
      return true;
    }
    final raw = _os['aplica_excentricidad'];
    if (raw != null) {
      if (raw is bool)   return raw;
      if (raw is int)    return raw == 1;
      if (raw is String) {
        final s = raw.toLowerCase().trim();
        return s == '1' || s == 'true' || s == 'si' || s == 'sí';
      }
    }
    // Inferir por tipo de instrumento
    if (_tipoInstrumento != null) {
      return _kExcInstrumentos.contains(_tipoInstrumento);
    }
    return true; // default conservador: sí aplica
  }

  @override
  void dispose() {
    _autoSaveDraftTimer?.cancel();
    _tabCtrl.dispose();
    _firmaClienteFocusNode.dispose();
    _obsFocusNode.dispose();
    _marcaFocusNode.dispose();
    _modeloFocusNode.dispose();
    _nsFocusNode.dispose();
    _idEquipoFocusNode.dispose();
    for (final c in [
      _marcaCtrl, _modeloCtrl, _nsCtrl, _idEquipoCtrl,
      _capMaxCtrl, _divMinCtrl, _divVerCtrl, _ubicCtrl,
      _ccaCtrl, _numeroDveCtrl, _holoAntCtrl, _holoActCtrl,
      _masaPatronCtrl, _factorSustCtrl, _tipoInstOtroCtrl, _excOtroCtrl, _obsCtrl,
      _firmaClienteNombreCtrl,
    ]) { c.dispose(); }
    super.dispose();
  }

  // ── Utilidades metrológicas OIML R 76 ─────────────────────────────────

  /// Parsea d desde el texto del controlador (soporta 'kg' y 'g').
  double? get _dValue {
    final raw = _divMinCtrl.text.trim().replaceAll(',', '.');
    final match = RegExp(r'[\d]+(?:[.][\d]+)?').firstMatch(raw);
    if (match == null) return null;
    final v = double.tryParse(match.group(0) ?? '');
    if (v == null || v <= 0) return null;
    // Si la cadena contiene 'g' pero NO 'kg', convertir gramos a kg
    final unit = raw.substring(match.end).trim().toLowerCase();
    return (unit.contains('g') && !unit.contains('k')) ? v / 1000 : v;
  }

  Future<void> _loadLocalData() async {
    final folio = (_os['folio_os'] ?? widget.osData['folio_os'] ?? widget.osId.toString()).toString().trim();

    // 1. Cargar borrador persistido indexado por folio (ej. draft_OS-26-570)
    final draft = await LocalDbService.instance.getDraft(folio);
    if (draft != null) {
      debugPrint('[Captura] Rehidratando formulario desde borrador para $folio');
      if (mounted) {
        setState(() {
          if (draft['marca'] != null && draft['marca'].toString().isNotEmpty) {
            _marcaCtrl.text = draft['marca'].toString();
            _os['marca'] = _marcaCtrl.text;
          }
          if (draft['modelo'] != null && draft['modelo'].toString().isNotEmpty) {
            _modeloCtrl.text = draft['modelo'].toString();
            _os['modelo'] = _modeloCtrl.text;
          }
          if (draft['ns'] != null && draft['ns'].toString().isNotEmpty) {
            _nsCtrl.text = draft['ns'].toString();
            _os['ns'] = _nsCtrl.text;
          }
          if (draft['id_equipo'] != null && draft['id_equipo'].toString().isNotEmpty) {
            _idEquipoCtrl.text = draft['id_equipo'].toString();
            _os['id_equipo'] = _idEquipoCtrl.text;
          }
          if (draft['ubicacion'] != null && draft['ubicacion'].toString().isNotEmpty) {
            _ubicCtrl.text = draft['ubicacion'].toString();
            _os['ubicacion'] = _ubicCtrl.text;
          }
          if (draft['cap_max'] != null && draft['cap_max'].toString().isNotEmpty) {
            _capMaxCtrl.text = draft['cap_max'].toString();
            _os['alcance_max'] = _capMaxCtrl.text;
          }
          if (draft['div_min'] != null && draft['div_min'].toString().isNotEmpty) {
            _divMinCtrl.text = formatearDivisionMinima(draft['div_min']).replaceAll(RegExp(r'[^0-9.]'), '').trim();
            _os['div_minima'] = _divMinCtrl.text;
          }
          if (draft['div_ver'] != null && draft['div_ver'].toString().isNotEmpty) {
            _divVerCtrl.text = draft['div_ver'].toString();
            _os['div_verificacion'] = _divVerCtrl.text;
          }
          final draftCca = extraerNumeroCca(draft);
          if (draftCca.isNotEmpty) {
            _ccaCtrl.text = draftCca;
            _os['numero_cca'] = draftCca;
          }
          final draftDve = extraerNumeroDve(draft);
          if (draftDve.isNotEmpty) {
            _numeroDveCtrl.text = draftDve;
            _os['numero_dve'] = draftDve;
          }
          if (draft['holograma_anterior'] != null && draft['holograma_anterior'].toString().isNotEmpty) {
            _holoAntCtrl.text = draft['holograma_anterior'].toString();
            _os['holograma_anterior'] = _holoAntCtrl.text;
          }
          if (draft['holograma_actualizado'] != null && draft['holograma_actualizado'].toString().isNotEmpty) {
            _holoActCtrl.text = draft['holograma_actualizado'].toString();
            _os['holograma_actualizado'] = _holoActCtrl.text;
          }
          if (draft['observaciones'] != null && draft['observaciones'].toString().isNotEmpty) {
            _obsCtrl.text = draft['observaciones'].toString();
            _os['observaciones'] = _obsCtrl.text;
          }
          if (draft['firma_cliente_nombre'] != null && draft['firma_cliente_nombre'].toString().isNotEmpty) {
            _firmaClienteNombreCtrl.text = draft['firma_cliente_nombre'].toString();
            _os['firma_cliente_nombre'] = _firmaClienteNombreCtrl.text;
          }
          final draftFs = normalizarFechaIso(draft['fecha_servicio']);
          if (draftFs.isNotEmpty) {
            _os['fecha_servicio'] = draftFs;
            _os['fecha'] = draftFs;
            _fechaServicioIso = draftFs;
          }
          if (draft['fecha_servicio_origen'] != null && draft['fecha_servicio_origen'].toString().trim().isNotEmpty) {
            _os['fecha_servicio_origen'] = draft['fecha_servicio_origen'].toString().trim();
          }
          if (draft['masa_patron'] != null && draft['masa_patron'].toString().isNotEmpty) {
            _masaPatronCtrl.text = draft['masa_patron'].toString();
          }
          if (draft['factor_sustitucion'] != null && draft['factor_sustitucion'].toString().isNotEmpty) {
            _factorSustCtrl.text = draft['factor_sustitucion'].toString();
          }
          if (draft['tipo_instrumento'] != null && draft['tipo_instrumento'].toString().trim().isNotEmpty) {
            _asignarTipoInstrumentoDesdeRaw(draft['tipo_instrumento'].toString());
            _os['tipo_instrumento'] = _tipoInstrumentoEfectivo;
          }
          if (draft['funcionamiento'] != null && draft['funcionamiento'].toString().isNotEmpty) {
            _funcionamiento = draft['funcionamiento'].toString();
            _os['funcionamiento'] = _funcionamiento;
          }
          if (draft['puntos_apoyo'] != null) {
            _puntosApoyo = int.tryParse(draft['puntos_apoyo'].toString()) ?? _puntosApoyo;
            _os['puntos_apoyo'] = _puntosApoyo;
          }
          if (draft['jia_j'] != null) _jChecked = draft['jia_j'] == true;
          if (draft['jia_i'] != null) _iChecked = draft['jia_i'] == true;
          if (draft['jia_a'] != null) _aChecked = draft['jia_a'] == true;
          if (draft['aplica_excentricidad'] != null) {
            final tLowDraft = _tipoInstrumentoEfectivo.toLowerCase();
            if (tLowDraft.contains('plataforma') || tLowDraft.contains('camion') ||
                tLowDraft.contains('puente') || tLowDraft.contains('ferro')) {
              _aplExcOverride = true;
              _os['aplica_excentricidad'] = true;
            } else {
              _aplExcOverride = draft['aplica_excentricidad'] == true;
            }
          }
          final rawOtroExcDraft = draft['excentricidad_otro_especificacion']?.toString().trim() ?? '';
          if (rawOtroExcDraft.isNotEmpty) {
            _excOtroCtrl.text = rawOtroExcDraft;
          }
          final rawMotDraft = (draft['motivo_no_excentricidad'] ??
              draft['tipo_no_apto'] ??
              draft['motivo_no_aplica'] ??
              draft['tipo_no_aplica_exc'])?.toString();
          final rawIconoDraft = draft['excentricidad_icono']?.toString();
          if ((rawMotDraft != null && rawMotDraft.trim().isNotEmpty) ||
              (rawIconoDraft != null && rawIconoDraft.trim().isNotEmpty)) {
            _motivoNoExcentricidad = inferirMotivoNoExcentricidad(
              rawMotDraft,
              _tipoInstrumentoEfectivo,
              rawIconoDraft,
            );
            _syncMotivoNoExcToOs(_motivoNoExcentricidad);
          }
          if (draft['aplica_cargas_sustitucion'] != null ||
              draft['aplica_enlaces_sustitucion'] != null ||
              draft['aplica_sustitucion'] != null ||
              draft['usa_sustitucion'] != null) {
            final rawSustDraft = draft['aplica_cargas_sustitucion'] ??
                draft['aplica_enlaces_sustitucion'] ??
                draft['aplica_sustitucion'] ??
                draft['usa_sustitucion'];
            _usaSustitucion = _asBool(rawSustDraft);
          }
          final rawEnlDraft = draft['cantidad_enlaces'] ?? draft['num_enlaces_sustitucion'] ?? draft['num_enlaces'];
          final parsedEnlDraft = int.tryParse(rawEnlDraft?.toString() ?? '');
          if (_usaSustitucion && parsedEnlDraft != null && parsedEnlDraft >= 1 && parsedEnlDraft <= 20) {
            _numEnlacesSustitucion = parsedEnlDraft;
          } else if (!_usaSustitucion) {
            _numEnlacesSustitucion = 0;
          }
          if (draft['sustitutos'] is List) {
            _sustitutosRows = List<Map<String, dynamic>>.from(
              (draft['sustitutos'] as List).map((x) => Map<String, dynamic>.from(x as Map)),
            );
          }
          if (draft['unidad_medida'] != null && draft['unidad_medida'].toString().isNotEmpty) {
            _unidadMedida = draft['unidad_medida'].toString();
            _os['unidad_medida'] = _unidadMedida;
          }
          if (draft.containsKey('es_multi_intervalo') ||
              draft.containsKey('intervalos') ||
              draft.containsKey('intervalos_json')) {
            final ivDraft = extraerIntervalosDeMapa(draft);
            _esMultiIntervalo = ivDraft.esMulti;
            _intervalos = List<Map<String, double>>.from(ivDraft.intervalos);
            _os['es_multi_intervalo'] = _esMultiIntervalo;
            _os['intervalos'] = _esMultiIntervalo ? _intervalos : const <Map<String, double>>[];
            _os['intervalos_json'] = (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null;
          }
          if (draft['dictamen'] != null) {
            _dictamen = draft['dictamen'].toString();
          }
          if (draft['exc_rows'] is List && (draft['exc_rows'] as List).isNotEmpty) {
            _excRows = (draft['exc_rows'] as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
          } else if (draft['excentricidad'] is List && (draft['excentricidad'] as List).isNotEmpty) {
            _excRows = (draft['excentricidad'] as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
          }
          if (draft['geometria_excentricidad'] != null || draft['geometria_plataforma'] != null || draft['geometria_puntos'] != null) {
            final geo = (draft['geometria_excentricidad'] ?? draft['geometria_plataforma'] ?? draft['geometria_puntos']).toString();
            if (geo.isNotEmpty) {
              final g = geo.toLowerCase();
              if (g.contains('camion') || g.contains('ferro') || g.contains('puente')) {
                _geometriaExcentricidad = 'Camionera';
              } else if (g.contains('circ')) {
                _geometriaExcentricidad = 'Circular';
              } else {
                _geometriaExcentricidad = 'Plataforma';
              }
              _os['geometria_excentricidad'] = _geometriaExcentricidad;
              _os['geometria_plataforma'] = _geometriaExcentricidad;
              _os['geometria_puntos'] = _geometriaExcentricidad;
            }
          }
          _numSeccionesExc = _resolverSeccionesDeMapa(
            draft,
            excRows: _geometriaExcentricidad == 'Camionera' ? _excRows : null,
            fallback: _parseValidSecciones(_numSeccionesExc) ?? 4,
          );
          _os['excentricidad_secciones'] = _numSeccionesExc;
          _os['num_secciones'] = _numSeccionesExc;
          _os['secciones_camionera'] = _numSeccionesExc;
          _recortarExcRowsSiCamionera();

          if (draft['rep_rows'] is List && (draft['rep_rows'] as List).isNotEmpty) {
            _repRows = (draft['rep_rows'] as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
          }
          if (draft['exac_rows'] is List && (draft['exac_rows'] as List).isNotEmpty) {
            _exacRows = (draft['exac_rows'] as List).map((e) => Map<String, dynamic>.from(e as Map)).toList();
          }
        });
      }
    } else {
      // 2. Fallback: cargar desde SQLite ordenes_servicio
      final saved = (widget.osId > 0
              ? await LocalDbService.instance.getOs(widget.osId)
              : null) ??
          (folio.isNotEmpty
              ? await LocalDbService.instance.getOsByFolio(folio)
              : null);
      if (saved != null && mounted) {
        const instrumentKeys = {
          'marca', 'modelo', 'ns', 'serie', 'id_equipo', 'ubicacion',
          'tipo_instrumento', 'alcance_max', 'div_minima',
          'instrumento_capacidad', 'instrumento_division',
          'aplica_excentricidad', 'usa_sustitucion', 'datos_tecnicos_json',
          'geometria_excentricidad', 'geometria_plataforma', 'geometria_puntos',
          'excentricidad_secciones', 'num_secciones', 'secciones_camionera',
          'fecha_servicio', 'fecha_conclusion', 'firmado_at',
          'fecha_servicio_origen', 'fecha_servicio_ajustada_por',
          'fecha_servicio_ajustada_at', 'fecha_servicio_motivo_ajuste',
        };
        setState(() {
          for (final k in saved.keys) {
            if (instrumentKeys.contains(k) || (saved[k] != null && saved[k] != '')) {
              _os[k] = saved[k];
            }
          }
          try {
            final dtRawS = saved['datos_tecnicos_json'];
            final dtMapS = dtRawS is Map
                ? Map<String, dynamic>.from(dtRawS)
                : (dtRawS is String && dtRawS.trim().startsWith('{')
                    ? Map<String, dynamic>.from(jsonDecode(dtRawS) as Map)
                    : const <String, dynamic>{});
            for (final sk in const [
              'geometria_excentricidad',
              'geometria_plataforma',
              'geometria_puntos',
              'excentricidad_secciones',
              'num_secciones',
              'secciones_camionera',
            ]) {
              if ((_os[sk] == null || _os[sk].toString().trim().isEmpty || _os[sk] == 0) &&
                  dtMapS[sk] != null && dtMapS[sk].toString().trim().isNotEmpty && dtMapS[sk] != 0) {
                _os[sk] = dtMapS[sk];
              }
            }
          } catch (_) {}
          if (saved['unidad_medida'] != null && saved['unidad_medida'].toString().isNotEmpty) {
            _unidadMedida = saved['unidad_medida'].toString();
            _os['unidad_medida'] = _unidadMedida;
          }
          _obsCtrl.text = saved['observaciones'] ?? _obsCtrl.text;
          try {
            if (saved['rep_json'] != null && saved['rep_json'] != '')
              _repRows = (_jsonSafe(saved['rep_json']) as List).cast<Map<String, dynamic>>();
            if (saved['exc_json'] != null && saved['exc_json'] != '')
              _excRows = (_jsonSafe(saved['exc_json']) as List).cast<Map<String, dynamic>>();
            if (saved['exac_json'] != null && saved['exac_json'] != '')
              _exacRows = (_jsonSafe(saved['exac_json']) as List).cast<Map<String, dynamic>>();
          } catch (_) {}
          _precargaCampos();
          _recortarExcRowsSiCamionera();
        });
      }
    }

    // 3. Contactos históricos para autocompletado y memoria por planta/cliente
    final String cliente = (_os['cliente'] ?? _os['cliente_nombre'] ?? widget.osData['cliente'] ?? '').toString();
    final String planta  = (_os['direccion'] ?? _os['direccion_cliente'] ?? _os['sucursal'] ?? _os['planta'] ?? widget.osData['direccion'] ?? '').toString();
    final contactos = await LocalDbService.instance.getContactosPlanta(cliente: cliente, planta: planta);
    final filtered = contactos.where((c) => !esRazonSocialEmpresa(c, cliente)).toList();

    if (mounted) {
      setState(() {
        _contactosSugeridos = filtered;
        // Nombre de quien recibe debe comenzar VACÍO y no precargar razón social de la empresa
        if (esRazonSocialEmpresa(_firmaClienteNombreCtrl.text, cliente)) {
          _firmaClienteNombreCtrl.text = '';
          _os['firma_cliente_nombre'] = '';
        }
      });
    }

    // 4. Calcular cargas sugeridas si rep_rows o exc_rows aún no tienen valor
    final bool repVacia = _repRows.isEmpty || (_repRows.first['valor'] == null || _repRows.first['valor'] == 0);
    final bool excVacia = _excRows.isEmpty || (_excRows.first['carga'] == null || _excRows.first['carga'] == 0);
    if (repVacia || excVacia) {
      _actualizarCargasSugeridas(force: false);
    }

    // Inicializar estado de leyenda Max' sin sobrescribir notas históricas editadas
    final leyendaInit = _calcularLeyendaMaxPrimaActual();
    final txtInit = _obsCtrl.text;
    final matchInit = leyendaMaxPrimaRegex.firstMatch(txtInit);
    if (matchInit != null) {
      _ultimaLeyendaMaxPrima = matchInit.group(0)!.trim();
      _obsMaxPrimaManual = leyendaInit.isNotEmpty && _ultimaLeyendaMaxPrima != leyendaInit;
    } else if (leyendaInit.isNotEmpty && txtInit.trim().isNotEmpty) {
      _ultimaLeyendaMaxPrima = leyendaInit;
      _obsMaxPrimaManual = true;
    } else if (leyendaInit.isNotEmpty && txtInit.trim().isEmpty) {
      _ultimaLeyendaMaxPrima = leyendaInit;
      _actualizandoObsAuto = true;
      try {
        _obsCtrl.text = leyendaInit;
      } finally {
        _actualizandoObsAuto = false;
      }
      _obsMaxPrimaManual = false;
    }

    if (mounted) {
      setState(() {
        _dataLoaded = true;
        _dataVersion++;
      });
    }
  }

  double? get _capMaxDouble => double.tryParse(_capMaxCtrl.text.trim().replaceAll(',', '.'));

  String? get _cargaSugeridaRepHint {
    final sug = sugerirCargaRepetibilidad(_capMaxDouble, d: _dValue);
    if (sug == null || sug <= 0) return null;
    return 'Carga sugerida (50% Máx): ${formatearCargaObjetivoHint(sug, unidad: _unidadMedida)}';
  }

  String? get _cargaSugeridaExcHint {
    if (!_aplExc) return null;
    final sug = sugerirCargaExcentricidad(_capMaxDouble, d: _dValue);
    if (sug == null || sug <= 0) return null;
    return 'Carga sugerida (1/3 Máx): ${formatearCargaObjetivoHint(sug, unidad: _unidadMedida)}';
  }

  String? get _cargaSugeridaLinHint {
    final cap = _capMaxDouble;
    if (cap == null || cap <= 0) return null;
    return 'Alcance objetivo (100% Máx): ${formatearCargaObjetivoHint(cap, unidad: _unidadMedida)}';
  }

  String _calcularLeyendaMaxPrimaActual() {
    return generarLeyendaMaxPrima(
      capacidadMaxima: _capMaxDouble,
      unidad: _unidadMedida,
      d: _dValue,
      repetibilidad: _repRows,
      excentricidad: _excRows,
      linealidad: _exacRows,
      aplicaExcentricidad: _aplExc,
      aplicaCargasSustitucion: _usaSustitucion,
    );
  }

  void _onObsManualCheck() {
    if (_actualizandoObsAuto || !_dataLoaded) return;
    final txt = _obsCtrl.text;
    if (_ultimaLeyendaMaxPrima.isNotEmpty) {
      if (!txt.contains(_ultimaLeyendaMaxPrima)) {
        if (!_obsMaxPrimaManual && mounted) {
          setState(() => _obsMaxPrimaManual = true);
        } else {
          _obsMaxPrimaManual = true;
        }
      }
    } else {
      final m = leyendaMaxPrimaRegex.firstMatch(txt);
      if (m != null) {
        _ultimaLeyendaMaxPrima = m.group(0)!.trim();
      }
    }
  }

  void _sincronizarNotaMaxPrimaObservaciones({bool forzar = false}) {
    if (!_dataLoaded && !forzar) return;
    final prevManual = _obsMaxPrimaManual;
    final prevUltima = _ultimaLeyendaMaxPrima;
    if (forzar) {
      _obsMaxPrimaManual = false;
    }
    final nueva = _calcularLeyendaMaxPrimaActual();
    final actual = _obsCtrl.text;
    final nuevoTxt = actualizarObservacionesConMaxPrima(
      textoActual: actual,
      leyendaAnterior: _ultimaLeyendaMaxPrima,
      leyendaNueva: nueva,
      editadoManualmente: _obsMaxPrimaManual,
    );
    if (!_obsMaxPrimaManual) {
      _ultimaLeyendaMaxPrima = nueva;
      if (nuevoTxt != actual) {
        _actualizandoObsAuto = true;
        try {
          _obsCtrl.text = nuevoTxt;
        } finally {
          _actualizandoObsAuto = false;
        }
      }
    }
    if (mounted && (forzar || prevManual != _obsMaxPrimaManual || prevUltima != _ultimaLeyendaMaxPrima)) {
      setState(() {});
    }
  }

  /// Calcula y sugiere automáticamente las cargas de prueba de Repetibilidad y Excentricidad
  /// al cambiar o ingresar la Capacidad Máxima del instrumento.
  void _actualizarCargasSugeridas({bool force = false}) {
    final raw = _capMaxCtrl.text.trim().replaceAll(',', '.');
    final capMax = double.tryParse(raw);
    if (capMax == null || capMax <= 0) return;

    final d = _dValue;
    final cargaRep = calcularCargaSugeridaRepetibilidad(capMax, divMin: d, unidad: _unidadMedida);
    final cargaExc = calcularCargaSugeridaExcentricidad(capMax, divMin: d, unidad: _unidadMedida);
    final cargaRepStr = formatearCargaSugerida(cargaRep, divMin: d, capMax: capMax);
    final cargaExcStr = formatearCargaSugerida(cargaExc, divMin: d, capMax: capMax);
    final cargaRepNum = double.tryParse(cargaRepStr) ?? cargaRep;
    final cargaExcNum = double.tryParse(cargaExcStr) ?? cargaExc;

    // 1. Repetibilidad (>= 50% Cap. Máx): propagar a los 3 renglones
    if (_repRows.isEmpty) {
      _repRows = List.generate(3, (i) => {
        'posicion_id':     i + 1,
        'valor':           cargaRepNum,
        'valor_kg':        cargaRepNum,
        'lectura_inicial': null,
        'lectura_final':   null,
        'error':           null,
        'valido_d':        true,
      });
    } else {
      _repRows = _repRows.map((r) {
        final m = Map<String, dynamic>.from(r);
        final prevCarga = double.tryParse((m['valor'] ?? m['valor_kg'] ?? '').toString().replaceAll(',', '.'));
        if (force || prevCarga == null || prevCarga == 0 || _cargaRepAutoCalculada == prevCarga) {
          m['valor'] = cargaRepNum;
          m['valor_kg'] = cargaRepNum;
          if (m['lectura_final'] != null) {
            final fin = double.tryParse(m['lectura_final']?.toString() ?? '');
            if (fin != null) {
              m['error'] = fin - cargaRepNum;
            }
          }
        }
        return m;
      }).toList();
    }
    _cargaRepAutoCalculada = cargaRepNum;

    // 2. Excentricidad (>= 1/3 Cap. Máx): colocar en campo Carga de Prueba SOLO si no ha sido editada activamente
    final nSec = _parseValidSecciones(_numSeccionesExc) ??
        _resolverSeccionesDeMapa(_os, excRows: _excRows, fallback: 4);
    final isCam = _geometriaExcentricidad == 'Camionera' ||
        (_tipoInstrumento ?? '').toLowerCase().contains('camion') ||
        (_tipoInstrumento ?? '').toLowerCase().contains('ferro') ||
        (_tipoInstrumento ?? '').toLowerCase().contains('puente');
    final numPos = isCam ? nSec.clamp(2, 50) : 5;

    final bool excYaEditada = _excRows.any((r) =>
        r['lectura_inicial'] != null ||
        r['lectura_final'] != null ||
        (r['carga'] != null && r['carga'] != 0 && r['carga'] != _cargaExcAutoCalculada));

    if (!excYaEditada) {
      if (_excRows.isEmpty) {
        _excRows = List.generate(numPos, (i) => {
          'posicion_id': i + 1,
          'carga': cargaExcNum,
          'lectura_inicial': null,
          'lectura_final': null,
          'error': null,
          'valido_d': true,
        });
      } else {
        _excRows = _excRows.map((r) {
          final m = Map<String, dynamic>.from(r);
          final prevCarga = double.tryParse((m['carga'] ?? '').toString().replaceAll(',', '.'));
          if (force || prevCarga == null || prevCarga == 0 || _cargaExcAutoCalculada == prevCarga) {
            m['carga'] = cargaExcNum;
            if (m['lectura_final'] != null) {
              final fin = double.tryParse(m['lectura_final']?.toString() ?? '');
              if (fin != null) {
                m['error'] = fin - cargaExcNum;
              }
            }
          }
          return m;
        }).toList();
      }
      _cargaExcAutoCalculada = cargaExcNum;
    }

    _dataVersion++;
    if (mounted) setState(() {});
  }

  // ── BUILD ─────────────────────────────────────────────────────────────────

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    if (!_dataLoaded) {
      return Scaffold(
        backgroundColor: c.canvas,
        body: const Center(
          child: CircularProgressIndicator(color: _kRed),
        ),
      );
    }

    final docData = _os.isNotEmpty ? _os : widget.osData;
    final String rawFolioUpper = (docData['folio'] ?? docData['folio_os'] ?? docData['folio_rma'] ?? '').toString().trim().toUpperCase();
    final String folioUpper = rawFolioUpper.startsWith('ENT-') ? rawFolioUpper.substring(4) : rawFolioUpper;
    final String tipoDocUpper = (docData['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final String tipoUpper = (docData['tipo_servicio'] ?? '').toString().trim().toUpperCase();

    if (folioUpper.startsWith('OSOI-') ||
        tipoDocUpper == 'OSOI' ||
        tipoUpper.contains('OSOI') ||
        ((tipoUpper.contains('REVISI') || tipoUpper.contains('OBSERVACION')) && tipoUpper.contains('INDICADOR'))) {
      return OsoiFormScreen(orden: docData);
    } else if (folioUpper.startsWith('OSOCS-') ||
        tipoDocUpper == 'OSOCS' ||
        tipoUpper.contains('OSOCS') ||
        tipoUpper.contains('CAJA SUMADORA') ||
        tipoUpper.contains('CAJAS SUMADORAS')) {
      return OsocsFormScreen(orden: docData);
    } else if (folioUpper.startsWith('OSOCC-') ||
        tipoDocUpper == 'OSOCC' ||
        tipoUpper.contains('OSOCC') ||
        tipoUpper.contains('OBSERVACIONES CELDA') ||
        (tipoUpper.contains('DIAGNOSTICO') && tipoUpper.contains('CELDA')) ||
        (tipoUpper.contains('DIAGNÓSTICO') && tipoUpper.contains('CELDA'))) {
      return ObservacionesCeldaScreen(orden: docData);
    } else if (folioUpper.startsWith('OSOB-') ||
        tipoDocUpper == 'OSOB' ||
        tipoUpper.contains('OSOB') ||
        tipoUpper.contains('OBSERVACION') ||
        (!folioUpper.startsWith('OS-') &&
            !folioUpper.startsWith('RMA-') &&
            !folioUpper.startsWith('RE-') &&
            (tipoUpper.contains('INSPECCION') || tipoUpper.contains('INSPECCIÓN')))) {
      return ObservacionesBasculaScreen(orden: docData);
    } else if (folioUpper.startsWith('RMA-') ||
        tipoDocUpper == 'RMA' ||
        tipoUpper.contains('REMISI') ||
        tipoUpper.contains('REFACCI')) {
      return RemisionCapturaScreen(orden: docData);
    } else if (folioUpper.startsWith('RE-') ||
        tipoDocUpper == 'RE' ||
        (!folioUpper.startsWith('OS-') && tipoUpper.contains('REVISI'))) {
      return RevisionBasculaScreen(orden: docData);
    } else if (folioUpper.startsWith('LP-') ||
        tipoDocUpper == 'LP' ||
        tipoUpper.contains('PROYECTO')) {
      return LevantamientoProyectoScreen(orden: docData);
    } else if (folioUpper.startsWith('LV-') ||
        tipoDocUpper == 'LV' ||
        tipoUpper.contains('METROL')) {
      return LevantamientoMetrologicoScreen(orden: docData);
    }

    final folio   = _os['folio_os'] ?? widget.osId.toString();
    final nPuntos = (_os['num_puntos_exactitud'] as int?) ?? 10;
    final nCeldas = _os['num_celdas_camionera'] is int
        ? _os['num_celdas_camionera'] as int
        : int.tryParse(_os['num_celdas_camionera']?.toString() ?? '0') ?? 0;

    return PopScope(
      canPop: _permitirSalida,
      onPopInvokedWithResult: (didPop, result) async {
        if (didPop || _permitirSalida) return;
        await _mostrarDialogoSalida(context);
      },
      child: SafeArea(
        bottom: false,
        child: Scaffold(
          resizeToAvoidBottomInset: true,
          backgroundColor: c.canvas,
          appBar: AppBar(
            backgroundColor: c.surface,
            foregroundColor: c.textPrimary,
            elevation: 0,
            leading: IconButton(
              icon: const Icon(Icons.arrow_back_rounded),
              onPressed: () async {
                await _mostrarDialogoSalida(context);
              },
            ),
            title: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(
                folio,
                style: TextStyle(
                  fontWeight: FontWeight.w700,
                  fontSize: 16.5,
                  color: c.textPrimary,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
              ),
              Text(
                _os['cliente'] ?? '',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 11.5, color: c.textSecondary),
              ),
            ]),
            actions: [
              Padding(
                padding: const EdgeInsets.only(right: 6),
                child: InkWell(
                  borderRadius: BorderRadius.circular(6),
                  onTap: () => _guardarBorrador(mostrarSnackbar: true),
                  child: PesaDraftIndicator(saving: _saving || _savingParcial),
                ),
              ),
              Padding(
                padding: const EdgeInsets.only(right: 12),
                child: Center(
                  child: SyncCheckBadge(
                    status: (_os['sync_check_status'] as String?) ?? 'RECIBIDA_TABLET',
                    showLabel: true,
                    fontSize: 11,
                    iconSize: 13,
                  ),
                ),
              ),
            ],
            bottom: PreferredSize(
              preferredSize: const Size.fromHeight(88),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Divider(height: 1, color: c.divider),
                  PesaStepProgressBar(
                    currentStep: _tabCtrl.index + 1,
                    totalSteps: 4,
                    stepLabel: const [
                      'Paso 1 de 4 · Datos del Equipo',
                      'Paso 2 de 4 · Repetibilidad',
                      'Paso 3 de 4 · Excentricidad',
                      'Paso 4 de 4 · Exactitud y Cierre',
                    ][_tabCtrl.index.clamp(0, 3)],
                  ),
                  Container(
                    decoration: BoxDecoration(
                      color: c.surface,
                      border: Border(
                        top: BorderSide(color: c.divider),
                        bottom: BorderSide(color: c.border),
                      ),
                    ),
                    child: TabBar(
                      controller: _tabCtrl,
                      indicatorColor: c.brandAccent,
                      indicatorWeight: 2.5,
                      labelColor: c.brandAccent,
                      unselectedLabelColor: c.textSecondary,
                      isScrollable: true,
                      tabAlignment: TabAlignment.start,
                      labelStyle: const TextStyle(fontWeight: FontWeight.w700, fontSize: 12.5),
                      tabs: const [
                        Tab(text: '1. Equipo'),
                        Tab(text: '2. Repetibilidad'),
                        Tab(text: '3. Excentricidad'),
                        Tab(text: '4. Exactitud'),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
          body: Column(
            children: [
              if (esOrdenEntrenamiento(_os))
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                  decoration: BoxDecoration(
                    color: c.surface,
                    border: Border(bottom: BorderSide(color: c.borderStrong)),
                  ),
                  child: Row(
                    children: [
                      Container(
                        width: 6,
                        height: 6,
                        decoration: BoxDecoration(color: c.brandAccent, shape: BoxShape.circle),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          'MODO ENTRENAMIENTO — Folio ${(_os['folio_os'] ?? _os['folio'] ?? '').toString()}, envío sin CC a recepción',
                          style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textPrimary),
                        ),
                      ),
                    ],
                  ),
                ),
              if (SyncService.esModoRecabarFirmaParaUsuario(_os))
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                  decoration: BoxDecoration(
                    color: c.surfaceMuted,
                    border: Border(bottom: BorderSide(color: c.border)),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Row(
                        children: [
                          Container(
                            width: 8,
                            height: 8,
                            decoration: BoxDecoration(color: c.dotAmber, shape: BoxShape.circle),
                          ),
                          const SizedBox(width: 8),
                          Expanded(
                            child: Text(
                              'Modo Recabar Firma — Servicio realizado por ${(_os['tecnico'] ?? _os['tecnico_nombre'] ?? 'Técnico responsable')}. Su nombre y firma se mantendrán como Técnico Responsable.',
                              style: TextStyle(
                                fontSize: 12.5,
                                fontWeight: FontWeight.w600,
                                color: c.textPrimary,
                              ),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      SizedBox(
                        height: 44,
                        child: ElevatedButton.icon(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: _kRed,
                            foregroundColor: Colors.white,
                            elevation: 0,
                            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                          ),
                          onPressed: _saving ? null : () => _irAFirma(folio),
                          icon: const Icon(Icons.draw_outlined, size: 18),
                          label: const Text(
                            'Abrir Vista Previa y Recabar Firma del Cliente',
                            style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              Expanded(
                child: TabBarView(
                  controller: _tabCtrl,
                  children: [
                    _buildTabInstrumento(),
                    _buildRepetibilidadTab(),
                    _buildExcentricidadTab(nCeldas),
                    _buildExactitudTab(nPuntos, folio),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  // ── Tab 0: Datos del Instrumento ──────────────────────────────────────────
  Widget _buildTabInstrumento() {
    final c = PesaColors.of(context);
    final rules = _rules;
    return SingleChildScrollView(
      physics: const BouncingScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [

        // ── Banner: tipo de servicio + badges condicionales ────────────────
        _ServicioBanner(rules: rules, tipoServicioNombre: _os['tipo_servicio'] as String?),
        const SizedBox(height: 12),

        // ── Doble Fecha Metrológica (Fecha de Servicio + Fecha Conclusión) ──
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: c.surface,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: c.border),
          ),
          child: Row(
            children: [
              Expanded(
                child: InkWell(
                  key: const Key('captura_fecha_servicio_picker'),
                  onTap: _fechaServicioBloqueada ? null : _seleccionarFechaServicio,
                  borderRadius: BorderRadius.circular(8),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Icon(
                            _fechaServicioBloqueada ? Icons.lock_outline : Icons.event_available_outlined,
                            size: 14,
                            color: _fechaServicioBloqueada ? c.textSecondary : c.brandAccent,
                          ),
                          const SizedBox(width: 5),
                          Text(
                            'Fecha de Servicio',
                            style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textSecondary),
                          ),
                        ],
                      ),
                      const SizedBox(height: 3),
                      Text(
                        _fechaServicioIso.isNotEmpty
                            ? _fechaServicioIso
                            : 'Se fijará al capturar lecturas (hoy)',
                        style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w700,
                          color: _fechaServicioIso.isNotEmpty ? c.textPrimary : c.textSecondary,
                        ),
                      ),
                      if (_fechaServicioBloqueada)
                        Text(
                          (_os['fecha_servicio_origen'] ?? '').toString().toUpperCase() == 'AJUSTE_ADMIN'
                              ? 'Ajustada por Admin'
                              : 'Bloqueada tras firma · Solo Admin',
                          style: TextStyle(fontSize: 10, color: c.textSecondary),
                        )
                      else
                        Text(
                          'Toca para elegir fecha real en planta',
                          style: TextStyle(fontSize: 10, color: c.textSecondary),
                        ),
                    ],
                  ),
                ),
              ),
              Container(width: 1, height: 34, color: c.divider, margin: const EdgeInsets.symmetric(horizontal: 10)),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Icon(Icons.verified_outlined, size: 14, color: resolverFechaConclusionRaw(_os).isNotEmpty ? c.dotGreen : c.textSecondary),
                        const SizedBox(width: 5),
                        Text(
                          'Fecha de Conclusión',
                          style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: c.textSecondary),
                        ),
                      ],
                    ),
                    const SizedBox(height: 3),
                    Builder(builder: (_) {
                      final concRaw = resolverFechaConclusionRaw(_os);
                      return Text(
                        concRaw.isNotEmpty ? formatearFechaHoraCortaEs(concRaw) : 'Pendiente de firma',
                        style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w700,
                          color: concRaw.isNotEmpty ? c.dotGreen : c.dotAmber,
                        ),
                      );
                    }),
                    Text(
                      'Automática al firmar cliente',
                      style: TextStyle(fontSize: 10, color: c.textSecondary),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),

        // ── Identificación del instrumento (con autocompletado + expediente) ─
        Row(
          children: [
            const Expanded(child: _SectionTitle('Identificación del Instrumento')),
            if (_equiposCliente.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(right: 6),
                child: OutlinedButton.icon(
                  onPressed: () async {
                    final sel = await showSelectorBasculasSheet(
                      context,
                      _equiposCliente,
                      multiSelect: false,
                      title: 'Básculas registradas (${_equiposCliente.length})',
                    );
                    if (sel != null && sel.isNotEmpty && mounted) {
                      _aplicarInstrumentoDelHistorial(sel.first);
                    }
                  },
                  icon: const Icon(Icons.scale_outlined, size: 15),
                  label: Text(
                    'Elegir (${_equiposCliente.length})',
                    style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700),
                  ),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: c.textPrimary,
                    side: BorderSide(color: c.borderStrong),
                    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
                    minimumSize: Size.zero,
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                ),
              ),
            if (_historialInstrumentos.isNotEmpty)
              PesaStatusBadge(
                label: 'Autocompletado (${_historialInstrumentos.length} eq.)',
                dotColor: c.dotGreen,
              ),
          ],
        ),
        if (_equipoCoincidente != null)
          EquipoExpedienteBanner(
            equipo: _equipoCoincidente!,
            onVerHistorial: () => showEquipoHistorialSheet(context, _equipoCoincidente!),
          ),
        const SizedBox(height: 10),
        FoldableFormGrid(
          unfoldedColumns: 2,
          spacing: 12,
          runSpacing: 10,
          children: [
            _EquipoHistorialAutocomplete(
              label: 'Marca',
              ctrl: _marcaCtrl,
              focusNode: _marcaFocusNode,
              fieldKey: 'marca',
              historial: _historialInstrumentos,
              fallbackStrings: _marcasSugeridas,
              hint: 'Rice Lake, Mettler...',
              required: true,
              hasError: _mostrarErroresInstrumento && _marcaCtrl.text.trim().isEmpty,
              onChanged: (val) {
                _actualizarModelosParaMarca(val);
                if (_mostrarErroresInstrumento) setState(() {});
              },
              onSelectedInstrument: _aplicarInstrumentoDelHistorial,
            ),
            _EquipoHistorialAutocomplete(
              label: 'Modelo',
              ctrl: _modeloCtrl,
              focusNode: _modeloFocusNode,
              fieldKey: 'modelo',
              historial: _historialInstrumentos,
              fallbackStrings: _modelosSugeridos,
              hint: '920i-4A, IND560...',
              required: true,
              hasError: _mostrarErroresInstrumento && _modeloCtrl.text.trim().isEmpty,
              onChanged: (_) { if (_mostrarErroresInstrumento) setState(() {}); },
              onSelectedInstrument: _aplicarInstrumentoDelHistorial,
            ),
            _EquipoHistorialAutocomplete(
              label: 'N° de Serie',
              ctrl: _nsCtrl,
              focusNode: _nsFocusNode,
              fieldKey: 'serie',
              historial: _historialInstrumentos,
              fallbackStrings: const [],
              hint: '1318400062',
              onSelectedInstrument: _aplicarInstrumentoDelHistorial,
            ),
            _EquipoHistorialAutocomplete(
              label: 'ID Indicador / Equipo',
              ctrl: _idEquipoCtrl,
              focusNode: _idEquipoFocusNode,
              fieldKey: 'id_indicador',
              historial: _historialInstrumentos,
              fallbackStrings: const [],
              hint: 'Trailer A, Báscula 3...',
              required: true,
              hasError: _mostrarErroresInstrumento && _idEquipoCtrl.text.trim().isEmpty,
              onChanged: (_) { if (_mostrarErroresInstrumento) setState(() {}); },
              onSelectedInstrument: _aplicarInstrumentoDelHistorial,
            ),
            _Field(
              'Ubicación',
              _ubicCtrl,
              hint: 'Taller, Planta Norte...',
              required: true,
              hasError: _mostrarErroresInstrumento && _ubicCtrl.text.trim().isEmpty,
              onChanged: (_) { if (_mostrarErroresInstrumento) setState(() {}); },
            ),
            DropdownButtonFormField<String>(
              value: _tipoInstrumento,
              decoration: _kInputDeco(context, 'Tipo de Instrumento'),
              hint: const Text('Seleccionar...', style: TextStyle(fontSize: 13)),
              items: _tiposInstrumento.map((t) => DropdownMenuItem(
                    value: t,
                    child: Text(
                      t == 'Otro' ? 'Otro (Especificar)' : t,
                      style: const TextStyle(fontSize: 13),
                    ),
                  )).toList(),
              onChanged: (v) => setState(() {
                _tipoInstrumento = v;
                if ((v ?? '').trim().toLowerCase() != 'otro') {
                  _tipoInstOtroCtrl.clear();
                }
                _os['tipo_instrumento'] = _tipoInstrumentoEfectivo;
                final vLow = (v ?? '').toLowerCase();
                final isSilo     = vLow.contains('silo') && !vLow.contains('tanque');
                final isTanque   = vLow.contains('tanque');
                final isColgante = vLow.contains('colgante') || vLow.contains('grúa') || vLow.contains('grua') || vLow.contains('gancho');
                final isPatin    = vLow.contains('patin') || vLow.contains('patín') || vLow.contains('transpaleta');
                final isTolva    = vLow.contains('tolva');

                if (isTanque || isSilo) {
                  _usaSustitucion = false;
                  _aplExcOverride = false;
                  _os['aplica_excentricidad'] = false;
                  _syncMotivoNoExcToOs(isSilo ? 'Silo' : 'Tanque');
                  _os['aplica_cargas_sustitucion'] = false;
                  _os['aplica_enlaces_sustitucion'] = false;
                  _os['aplica_sustitucion'] = false;
                  _os['usa_sustitucion'] = false;
                  _os['es_sustitucion'] = false;
                  _os['es_enlace_sustitucion'] = false;
                  _os['cantidad_enlaces'] = 0;
                  _os['num_enlaces_sustitucion'] = 0;
                  _os['num_enlaces'] = 0;
                } else if (isColgante || isPatin || isTolva) {
                  _usaSustitucion = false;
                  _aplExcOverride = false;
                  _os['aplica_excentricidad'] = false;
                  _syncMotivoNoExcToOs(
                    isColgante ? 'Grúa' : (isPatin ? 'Patín' : 'Tolva'),
                  );
                  _os['aplica_cargas_sustitucion'] = false;
                  _os['aplica_enlaces_sustitucion'] = false;
                  _os['usa_sustitucion'] = false;
                  _os['aplica_sustitucion'] = false;
                  _os['es_sustitucion'] = false;
                  _os['es_enlace_sustitucion'] = false;
                  _os['cantidad_enlaces'] = 0;
                  _os['num_enlaces_sustitucion'] = 0;
                  _os['num_enlaces'] = 0;
                } else if (vLow == 'otro') {
                  _usaSustitucion = false;
                  _aplExcOverride ??= true;
                  _os['aplica_excentricidad'] = _aplExcOverride;
                  if (_aplExcOverride == true) {
                    _syncMotivoNoExcToOs('', clear: true);
                  }
                  _os['aplica_cargas_sustitucion'] = false;
                  _os['aplica_enlaces_sustitucion'] = false;
                  _os['usa_sustitucion'] = false;
                  _os['aplica_sustitucion'] = false;
                  _os['es_sustitucion'] = false;
                  _os['es_enlace_sustitucion'] = false;
                  _os['cantidad_enlaces'] = 0;
                  _os['num_enlaces_sustitucion'] = 0;
                  _os['num_enlaces'] = 0;
                } else {
                  _usaSustitucion = false;
                  _aplExcOverride = true;
                  _os['aplica_excentricidad'] = true;
                  _syncMotivoNoExcToOs('', clear: true);
                  _os['aplica_cargas_sustitucion'] = false;
                  _os['aplica_enlaces_sustitucion'] = false;
                  _os['usa_sustitucion'] = false;
                  _os['aplica_sustitucion'] = false;
                  _os['es_sustitucion'] = false;
                  _os['es_enlace_sustitucion'] = false;
                  _os['cantidad_enlaces'] = 0;
                  _os['num_enlaces_sustitucion'] = 0;
                  _os['num_enlaces'] = 0;
                }

                _puntosApoyo = getPuntosApoyoPorDefecto(v, fallback: (_puntosApoyo > 1 ? _puntosApoyo : 5));
                if (_aplExc && _puntosApoyo < 4) {
                  _puntosApoyo = (vLow.contains('camion') || vLow.contains('ferro') || vLow.contains('puente')) ? 4 : 5;
                }
                _os['puntos_apoyo'] = _puntosApoyo;
                _geometriaExcentricidad = getGeometriaPorDefecto(v);
                _os['geometria_excentricidad'] = _geometriaExcentricidad;
                _os['geometria_plataforma']    = _geometriaExcentricidad;
                _os['geometria_puntos']        = _geometriaExcentricidad;
                if (_geometriaExcentricidad == 'Camionera' && _numSeccionesExc < 2) {
                  _numSeccionesExc = 4;
                }
                _os['excentricidad_secciones'] = _numSeccionesExc;
                _os['num_secciones']           = _numSeccionesExc;
                _os['secciones_camionera']     = _numSeccionesExc;

                if (_aplExc) {
                  final numPos = _geometriaExcentricidad == 'Camionera' ? _numSeccionesExc.clamp(2, 50) : 5;
                  if (_excRows.isEmpty) {
                    _excRows = List.generate(numPos, (i) => {
                      'posicion_id': i + 1,
                      'carga': _cargaExcAutoCalculada,
                      'lectura_inicial': null,
                      'lectura_final': null,
                      'error': null,
                      'valido_d': true,
                    });
                  }
                  _actualizarCargasSugeridas(force: false);
                }
                _dataVersion++;
              }),
            ),
            if (_esTipoInstOtro)
              TextFormField(
                key: const Key('captura_tipo_otro_input'),
                controller: _tipoInstOtroCtrl,
                decoration: _kInputDeco(
                  context,
                  'Especificar Tipo de Instrumento *',
                  hint: 'Ej: Termobalanza, mezclador...',
                ),
                onChanged: (val) {
                  _os['tipo_instrumento'] = val.trim();
                  if (_mostrarErroresInstrumento) setState(() {});
                },
              ),
          ],
        ),
        const SizedBox(height: 16),

        // ── Parámetros metrológicos base (Cap + Div + Unidad) ────────
        _SectionTitle('Parámetros Metrológicos'),
        const SizedBox(height: 10),
        FoldableFormGrid(
          unfoldedColumns: 2,
          spacing: 12,
          runSpacing: 10,
          children: [
            _NumField(
              'Capacidad Máx. ($_unidadMedida) *',
              _capMaxCtrl,
              hasError: _mostrarErroresInstrumento && _capMaxCtrl.text.trim().isEmpty,
              onChanged: (_) {
                _actualizarCargasSugeridas();
                _sincronizarNotaMaxPrimaObservaciones();
                if (mounted) setState(() {});
              },
            ),
            Row(
              children: [
                Expanded(
                  flex: 3,
                  child: _NumField(
                    'División Mín. ($_unidadMedida) *',
                    _divMinCtrl,
                    hasError: _mostrarErroresInstrumento && _divMinCtrl.text.trim().isEmpty,
                    onChanged: (_) {
                      _actualizarCargasSugeridas();
                      _sincronizarNotaMaxPrimaObservaciones();
                      if (_mostrarErroresInstrumento) setState(() {});
                    },
                  ),
                ),
                const SizedBox(width: 10),
                SizedBox(
                  width: 96,
                  child: DropdownButtonFormField<String>(
                    value: _unidadMedida,
                    decoration: _kInputDeco(context, 'Unidad'),
                    items: const [
                      DropdownMenuItem(value: 'kg', child: Text('kg', style: TextStyle(fontWeight: FontWeight.bold))),
                      DropdownMenuItem(value: 'g',  child: Text('g',  style: TextStyle(fontWeight: FontWeight.bold))),
                    ],
                    onChanged: (v) {
                      setState(() {
                        _unidadMedida = v ?? 'kg';
                        _os['unidad_medida'] = _unidadMedida;
                        _dataVersion++;
                        _actualizarCargasSugeridas();
                      });
                      _sincronizarNotaMaxPrimaObservaciones();
                    },
                  ),
                ),
              ],
            ),
          ],
        ),
        const SizedBox(height: 12),

        IntervalosBasculaCard(
          esMultiIntervalo: _esMultiIntervalo,
          intervalos: _intervalos,
          baseCapacidad: _capMaxDouble,
          baseDivision: _dValue,
          unidad: _unidadMedida,
          onChanged: (res) {
            setState(() {
              _esMultiIntervalo = res.esMulti;
              _intervalos = List<Map<String, double>>.from(res.intervalos);
              _intervalosError = res.error;
              _os['es_multi_intervalo'] = _esMultiIntervalo;
              _os['intervalos'] = _esMultiIntervalo ? _intervalos : const <Map<String, double>>[];
              _os['intervalos_json'] = res.intervalosJson;
              if (_esMultiIntervalo && res.isValid) {
                if (res.capMax != null && res.capMax! > 0) {
                  _capMaxCtrl.text = res.capMax!.toStringAsFixed(6).replaceAll(RegExp(r'\.?0+$'), '');
                }
                if (res.divMin != null && res.divMin! > 0) {
                  _divMinCtrl.text = res.divMin!.toStringAsFixed(6).replaceAll(RegExp(r'\.?0+$'), '');
                }
              }
            });
            if (_esMultiIntervalo && res.isValid) {
              _actualizarCargasSugeridas(force: false);
              _sincronizarNotaMaxPrimaObservaciones();
            }
          },
        ),
        const SizedBox(height: 12),

        // ¿Aplica Excentricidad? — SIEMPRE editable por el técnico en campo
        Card(
          margin: EdgeInsets.zero,
          elevation: 0,
          color: c.surface,
          shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(10),
              side: BorderSide(color: _aplExc
                  ? c.brandAccent.withValues(alpha: 0.45)
                  : c.border)),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            child: Row(
              children: [
                Icon(
                  _aplExc ? Icons.center_focus_strong : Icons.center_focus_weak,
                  color: _aplExc ? c.brandAccent : c.textSecondary,
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '¿Aplica Excentricidad?',
                        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: c.textPrimary),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        _aplExc
                            ? 'Sí — Prueba de excentricidad habilitada en pestaña Excentricidad'
                            : 'No — Prueba de excentricidad omitida (puedes activarla si aplica)',
                        style: TextStyle(fontSize: 11, color: c.textSecondary),
                      ),
                    ],
                  ),
                ),
                SegmentedButton<bool>(
                  key: const Key('captura_excentricidad_selector'),
                  showSelectedIcon: false,
                  segments: const [
                    ButtonSegment(value: false, label: Text('No')),
                    ButtonSegment(value: true,  label: Text('Sí')),
                  ],
                  selected: {_aplExc},
                  onSelectionChanged: (s) {
                    setState(() {
                      final nuevoVal = s.first;
                      _aplExcOverride = nuevoVal;
                      _os['aplica_excentricidad'] = nuevoVal;
                      if (nuevoVal) {
                        _syncMotivoNoExcToOs('', clear: true);
                        if (_puntosApoyo < 4) {
                          _puntosApoyo = getPuntosApoyoPorDefecto(_tipoInstrumento, fallback: 5);
                          if (_puntosApoyo < 4) _puntosApoyo = 5;
                          _os['puntos_apoyo'] = _puntosApoyo;
                        }
                        _geometriaExcentricidad = getGeometriaPorDefecto(_tipoInstrumento);
                        _os['geometria_excentricidad'] = _geometriaExcentricidad;
                        _os['geometria_plataforma']    = _geometriaExcentricidad;
                        if (_geometriaExcentricidad == 'Camionera' && _numSeccionesExc < 2) {
                          _numSeccionesExc = 4;
                        }
                        _os['num_secciones']       = _numSeccionesExc;
                        _os['secciones_camionera'] = _numSeccionesExc;
                        final numPos = _geometriaExcentricidad == 'Camionera' ? _numSeccionesExc.clamp(2, 50) : 5;
                        if (_excRows.isEmpty) {
                          _excRows = List.generate(numPos, (i) => {
                            'posicion_id': i + 1,
                            'carga': _cargaExcAutoCalculada,
                            'lectura_inicial': null,
                            'lectura_final': null,
                            'error': null,
                            'valido_d': true,
                          });
                        }
                        _actualizarCargasSugeridas(force: false);
                      } else {
                        final motInf = inferirMotivoNoExcentricidad(
                          _motivoNoExcentricidad,
                          _tipoInstrumentoEfectivo.isNotEmpty ? _tipoInstrumentoEfectivo : _tipoInstrumento,
                          _os['excentricidad_icono']?.toString(),
                        );
                        _syncMotivoNoExcToOs(motInf);
                      }
                      _dataVersion++;
                    });
                    _sincronizarNotaMaxPrimaObservaciones();
                  },
                  style: const ButtonStyle(visualDensity: VisualDensity.compact),
                ),
              ],
            ),
          ),
        ),
        if (!_aplExc) ...[
          const SizedBox(height: 10),
          Card(
            margin: EdgeInsets.zero,
            elevation: 0,
            color: c.isDark ? c.surfaceElevated : const Color(0xFFFFF8F8),
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(10),
              side: BorderSide(color: c.brandAccent.withValues(alpha: 0.45), width: 1.2),
            ),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(Icons.category_outlined, size: 18, color: c.brandAccent),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          'Motivo / Tipo de Instrumento No Apto para Excentricidad *',
                          style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: c.brandAccent),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: const <Map<String, dynamic>>[
                      {'key': 'Grúa',   'sub': 'Báscula de grúa / colgante',     'icon': Icons.precision_manufacturing_outlined},
                      {'key': 'Patín',  'sub': 'Patín hidráulico / transpaleta', 'icon': Icons.rv_hookup_outlined},
                      {'key': 'Tanque', 'sub': 'Báscula tipo tanque',            'icon': Icons.propane_tank_outlined},
                      {'key': 'Tolva',  'sub': 'Báscula tipo tolva',             'icon': Icons.filter_alt_outlined},
                      {'key': 'Silo',   'sub': 'Báscula tipo silo',              'icon': Icons.factory_outlined},
                      {'key': 'Otro',   'sub': 'Especificar (sin ícono PDF)',    'icon': Icons.edit_note_outlined},
                    ].map((opt) {
                      final String k = opt['key'] as String;
                      final String sub = opt['sub'] as String;
                      final IconData ic = opt['icon'] as IconData;
                      final bool active = _motivoNoExcentricidad.toLowerCase() == k.toLowerCase();
                      return InkWell(
                        borderRadius: BorderRadius.circular(8),
                        onTap: () => setState(() {
                          _syncMotivoNoExcToOs(k);
                          _dataVersion++;
                        }),
                        child: AnimatedContainer(
                          duration: const Duration(milliseconds: 150),
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                          decoration: BoxDecoration(
                            color: active
                                ? c.brandAccent.withValues(alpha: c.isDark ? 0.18 : 0.12)
                                : c.surface,
                            borderRadius: BorderRadius.circular(8),
                            border: Border.all(
                              color: active ? c.brandAccent : c.borderStrong,
                              width: active ? 1.6 : 1.0,
                            ),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(ic, size: 18, color: active ? c.brandAccent : c.textSecondary),
                              const SizedBox(width: 6),
                              Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text(
                                    k,
                                    style: TextStyle(
                                      fontSize: 12,
                                      fontWeight: FontWeight.w700,
                                      color: active ? c.brandAccent : c.textPrimary,
                                    ),
                                  ),
                                  Text(
                                    sub,
                                    style: TextStyle(fontSize: 9.5, color: c.textSecondary),
                                  ),
                                ],
                              ),
                            ],
                          ),
                        ),
                      );
                    }).toList(),
                  ),
                  if (_esMotivoExcOtro) ...[
                    const SizedBox(height: 10),
                    TextFormField(
                      key: const Key('captura_exc_otro_input'),
                      controller: _excOtroCtrl,
                      decoration: _kInputDeco(
                        context,
                        'Especificar instrumento / figura geométrica *',
                        hint: 'Ej: Termobalanza, mezclador, dinamómetro...',
                      ),
                      onChanged: (val) => setState(() {
                        _os['motivo_no_excentricidad'] = 'otro';
                        _os['excentricidad_icono'] = 'OTRO';
                        _os['excentricidad_otro_especificacion'] = val.trim();
                      }),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      'En PDF se omitirá cualquier ícono y se imprimirá: "$kLeyendaExcentricidadOtro"',
                      style: TextStyle(fontSize: 10.5, fontStyle: FontStyle.italic, color: c.textSecondary),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ],
        if (rules.tieneCalibracion || rules.tieneInspeccion) ...[
          const SizedBox(height: 16),

          // ── Números Regulatorios Condicionales (CCA / DVE) ─────────────
          _SectionTitle('Números Regulatorios'),
          const SizedBox(height: 8),
          if (rules.tieneCalibracion && rules.tieneInspeccion)
            FoldableTwoColumn(
              horizontalGap: 12,
              verticalGap: 10,
              first: _Field(
                'Número CCA',
                _ccaCtrl,
                hint: '${_prefijoCca}02163',
                required: rules.tieneCalibracion,
                keyboardType: TextInputType.text,
                textCapitalization: TextCapitalization.characters,
              ),
              second: _Field(
                'Número DVE',
                _numeroDveCtrl,
                hint: '${_prefijoDve}00412',
                required: rules.tieneInspeccion && !rules.tieneCalibracion,
                keyboardType: TextInputType.text,
                textCapitalization: TextCapitalization.characters,
              ),
            )
          else if (rules.tieneCalibracion)
            _Field(
              'Número CCA',
              _ccaCtrl,
              hint: '${_prefijoCca}02163',
              required: true,
              keyboardType: TextInputType.text,
              textCapitalization: TextCapitalization.characters,
            )
          else if (rules.tieneInspeccion)
            _Field(
              'Número DVE',
              _numeroDveCtrl,
              hint: '${_prefijoDve}00412',
              required: true,
              keyboardType: TextInputType.text,
              textCapitalization: TextCapitalization.characters,
            ),
        ],
        if (rules.tieneCalibracion) ...[
          const SizedBox(height: 10),
          Text('Inicial del Calibrador (NOM-010-SCFI-2020):',
              style: TextStyle(fontSize: 12, color: c.textSecondary,
                  fontWeight: FontWeight.w600)),
          const SizedBox(height: 6),
          Row(children: [
            _JiaToggle('J', _jChecked, (v) => setState(() => _jChecked = v)),
            const SizedBox(width: 8),
            _JiaToggle('I', _iChecked, (v) => setState(() => _iChecked = v)),
            const SizedBox(width: 8),
            _JiaToggle('A', _aChecked, (v) => setState(() => _aChecked = v)),
            const SizedBox(width: 12),
            Flexible(child: Text(
              _jChecked ? 'Jefe Laboratorio'
                  : _iChecked ? 'Inspector EMA'
                  : _aChecked ? 'Auxiliar'
                  : '— Sin selección',
              style: TextStyle(fontSize: 11, color: c.textSecondary),
              overflow: TextOverflow.ellipsis,
            )),
          ]),
        ],
        const SizedBox(height: 16),

        // ── CASO C/D: Sección Inspección + DVE (solo si incluye Inspección) ─
        if (rules.tieneInspeccion) ...[
          _SectionTitle('Inspección / Verificación Metrológica'),
          const SizedBox(height: 10),
          _NumField('Div. Verificación e (kg)', _divVerCtrl),
          const SizedBox(height: 10),
          FoldableTwoColumn(
            horizontalGap: 12,
            verticalGap: 10,
            first: _Field('Holograma Anterior', _holoAntCtrl,
                hint: '2025-XXXX', required: true),
            second: _Field('Holograma Actualizado', _holoActCtrl,
                hint: '2026-XXXX', required: true),
          ),
          const SizedBox(height: 16),
        ],

        // ── Cargas de sustitución — COMPLETAMENTE OPCIONAL ─────────────────
        Card(
          margin: EdgeInsets.zero,
          elevation: 0,
          color: c.surface,
          shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(10),
              side: BorderSide(color: _usaSustitucion
                  ? c.brandAccent.withValues(alpha: 0.45)
                  : c.border)),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            child: Row(
              children: [
                Icon(Icons.swap_horiz, color: _usaSustitucion ? c.brandAccent : c.textSecondary),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '¿Aplica cargas de sustitución?',
                        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: c.textPrimary),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        'Si eliges "Sí", se habilita la tabla de cargas de sustitución en la pestaña de Exactitud.',
                        style: TextStyle(fontSize: 11, color: c.textSecondary),
                      ),
                    ],
                  ),
                ),
                SegmentedButton<bool>(
                  key: const Key('captura_sustitucion_selector'),
                  showSelectedIcon: false,
                  segments: const [
                    ButtonSegment(value: false, label: Text('No')),
                    ButtonSegment(value: true,  label: Text('Sí')),
                  ],
                  selected: {_usaSustitucion},
                  onSelectionChanged: (s) {
                    setState(() {
                      _usaSustitucion = s.first;
                      if (_usaSustitucion && _numEnlacesSustitucion < 1) {
                        _numEnlacesSustitucion = 5;
                      }
                      final int cantEnl = _usaSustitucion ? _numEnlacesSustitucion : 0;
                      _os['aplica_cargas_sustitucion'] = _usaSustitucion;
                      _os['aplica_enlaces_sustitucion'] = _usaSustitucion;
                      _os['aplica_sustitucion'] = _usaSustitucion;
                      _os['usa_sustitucion'] = _usaSustitucion;
                      _os['es_sustitucion'] = _usaSustitucion;
                      _os['es_enlace_sustitucion'] = _usaSustitucion;
                      _os['cantidad_enlaces'] = cantEnl;
                      _os['num_enlaces_sustitucion'] = cantEnl;
                      _os['num_enlaces'] = cantEnl;
                      if (!_usaSustitucion) {
                        _os['aplica_sustituto'] = false;
                        _os['sustitutos'] = const <Map<String, dynamic>>[];
                      }
                      _dataVersion++;
                    });
                    _sincronizarNotaMaxPrimaObservaciones();
                  },
                  style: const ButtonStyle(visualDensity: VisualDensity.compact),
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 16),

        // ── Nuevos campos: Funcionamiento y Puntos de Apoyo ────────────────────
        _SectionTitle('Parámetros del Instrumento'),
        const SizedBox(height: 10),
        FoldableTwoColumn(
          horizontalGap: 12,
          verticalGap: 12,
          first: DropdownButtonFormField<String>(
            value: _funcionamiento,
            decoration: _kInputDeco(context, 'Funcionamiento'),
            items: ['Electrónico', 'Mecánico', 'Electromecánico']
                .map((f) => DropdownMenuItem(value: f, child: Text(f, style: const TextStyle(fontSize: 13))))
                .toList(),
            onChanged: (v) => setState(() => _funcionamiento = v ?? _funcionamiento),
          ),
          second: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: Text('Puntos de Apoyo',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary)),
              ),
              Row(children: [
                IconButton(
                  icon: const Icon(Icons.remove_circle_outline),
                  color: c.brandAccent,
                  onPressed: () => setState(() {
                    if (_puntosApoyo > 1) {
                      _puntosApoyo--;
                      _os['puntos_apoyo'] = _puntosApoyo;
                    }
                  }),
                ),
                Text('$_puntosApoyo',
                    style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold, color: c.textPrimary)),
                IconButton(
                  icon: const Icon(Icons.add_circle_outline),
                  color: c.brandAccent,
                  onPressed: () => setState(() {
                    if (_puntosApoyo < 30) {
                      _puntosApoyo++;
                      _os['puntos_apoyo'] = _puntosApoyo;
                    }
                  }),
                ),
              ]),
            ],
          ),
        ),
        const SizedBox(height: 20),

        // ── Botón Guardar Datos de Equipo (Sin Finalizar) ──────────────────
        SizedBox(
          width: double.infinity,
          height: 48,
          child: OutlinedButton.icon(
            style: OutlinedButton.styleFrom(
              foregroundColor: c.textPrimary,
              backgroundColor: c.surface,
              side: BorderSide(color: c.borderStrong, width: 1.2),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
            ),
            onPressed: _savingParcial ? null : _guardarEquipoSinFinalizar,
            icon: _savingParcial
                ? const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(strokeWidth: 2, color: _kRed),
                  )
                : const Icon(Icons.cloud_upload_outlined, size: 19),
            label: Text(
              _savingParcial
                  ? 'Guardando y sincronizando equipo...'
                  : 'Guardar Datos de Equipo (Sin Finalizar)',
              style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w700),
            ),
          ),
        ),
        const SizedBox(height: 10),

        // ── Botón continuar a mediciones ───────────────────────────────────
        SizedBox(
          width: double.infinity,
          height: 50,
          child: ElevatedButton.icon(
            style: ElevatedButton.styleFrom(
              backgroundColor: _kRed,
              foregroundColor: Colors.white,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
            ),
            onPressed: () {
              _guardarDatosInstrumento();
              _tabCtrl.animateTo(1);
            },
            icon: const Icon(Icons.arrow_forward),
            label: const Text('Continuar → Mediciones',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700)),
          ),
        ),
        const SizedBox(height: 8),
      ]),
    );
  }

  // ── Tab 1: Repetibilidad ──────────────────────────────────────────────────
  Widget _buildRepetibilidadTab() {
    return RepetibilidadTable(
      key: ValueKey('rep_${_dataVersion}_$_dValue'),
      rows: _repRows,
      divMin: _dValue,
      intervalos: _esMultiIntervalo ? _intervalos : const [],
      cargaSugeridaHint: _cargaSugeridaRepHint,
      onChanged: (r) {
        _repRows = r;
        _autoCongelarFechaServicioSiHayLecturas();
        _sincronizarNotaMaxPrimaObservaciones();
      },
      footer: SizedBox(
        width: double.infinity,
        height: 50,
        child: ElevatedButton.icon(
          style: ElevatedButton.styleFrom(
            backgroundColor: _kRed,
            foregroundColor: Colors.white,
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
            elevation: 2,
          ),
          icon: const Icon(Icons.arrow_forward),
          label: Text(
            _aplExc
                ? 'Continuar con Prueba de Excentricidad →'
                : 'Continuar con Prueba de Exactitud →',
            style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
          ),
          onPressed: () {
            _guardarBorrador(mostrarSnackbar: false);
            if (_aplExc) {
              _tabCtrl.animateTo(2); // Excentricidad
            } else {
              _tabCtrl.animateTo(3); // Exactitud
            }
          },
        ),
      ),
    );
  }

  // ── Tab 2: Excentricidad ──────────────────────────────────────────────────
  Widget _buildExcentricidadTab(int nCeldas) {
    final c = PesaColors.of(context);
    return SingleChildScrollView(
      physics: const BouncingScrollPhysics(),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(bottom: BorderSide(color: c.border)),
            ),
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            child: Row(children: [
              PesaSemanticDot(
                color: _aplExc ? c.dotGreen : c.dotAmber,
                size: 6,
              ),
              const SizedBox(width: 8),
              Expanded(child: Text(
                _aplExc
                    ? 'Prueba de Excentricidad activa — captura los valores de cada posición.'
                    : 'Excentricidad marcada como No Aplica.',
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w500,
                  color: c.textPrimary,
                ),
              )),
              if (!_aplExc)
                TextButton.icon(
                  onPressed: () => setState(() {
                    _aplExcOverride = true;
                    _os['aplica_excentricidad'] = true;
                    _os['motivo_no_aplica'] = '';
                    _os['tipo_no_aplica_exc'] = null;
                    if (_puntosApoyo < 4) {
                      _puntosApoyo = getPuntosApoyoPorDefecto(_tipoInstrumento, fallback: 5);
                      if (_puntosApoyo < 4) _puntosApoyo = 5;
                      _os['puntos_apoyo'] = _puntosApoyo;
                    }
                    _geometriaExcentricidad = getGeometriaPorDefecto(_tipoInstrumento);
                    _os['geometria_excentricidad'] = _geometriaExcentricidad;
                    _os['geometria_plataforma']    = _geometriaExcentricidad;
                    _os['geometria_puntos']        = _geometriaExcentricidad;
                    if (_geometriaExcentricidad == 'Camionera' && _numSeccionesExc < 2) {
                      _numSeccionesExc = 4;
                    }
                    _os['excentricidad_secciones'] = _numSeccionesExc;
                    _os['num_secciones']           = _numSeccionesExc;
                    _os['secciones_camionera']     = _numSeccionesExc;
                    final numPos = _geometriaExcentricidad == 'Camionera' ? _numSeccionesExc.clamp(2, 50) : 5;
                    if (_excRows.isEmpty) {
                      _excRows = List.generate(numPos, (i) => {
                        'posicion_id': i + 1,
                        'carga': _cargaExcAutoCalculada,
                        'lectura_inicial': null,
                        'lectura_final': null,
                        'error': null,
                        'valido_d': true,
                      });
                    }
                    _actualizarCargasSugeridas(force: false);
                    _dataVersion++;
                  }),
                  icon: Icon(Icons.lock_open, size: 15, color: c.brandAccent),
                  label: Text('Habilitar Excentricidad',
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: c.brandAccent)),
                ),
            ]),
          ),
          ExcentricidadTable(
            key: ValueKey('exc_${_dataVersion}_${_aplExc}_${_tipoInstrumento}_${_geometriaExcentricidad}_${_motivoNoExcentricidad}_$_dValue'),
            numCeldas: nCeldas,
            numSecciones: _numSeccionesExc,
            rows: _excRows,
            divMin: _dValue,
            intervalos: _esMultiIntervalo ? _intervalos : const [],
            geometria: _geometriaExcentricidad,
            tipoInstrumento: _tipoInstrumentoEfectivo.isNotEmpty ? _tipoInstrumentoEfectivo : _tipoInstrumento,
            aplicaExcentricidad: _aplExc,
            motivoNoExcentricidad: _motivoNoExcentricidad,
            excentricidadOtroTexto: _excOtroCtrl.text,
            cargaSugeridaHint: _cargaSugeridaExcHint,
            onMotivoNoChanged: (mot) {
              setState(() {
                _syncMotivoNoExcToOs(mot);
              });
            },
            onExcentricidadOtroChanged: (txt) {
              _os['motivo_no_excentricidad'] = 'otro';
              _os['excentricidad_icono'] = 'OTRO';
              _os['excentricidad_otro_especificacion'] = txt.trim();
            },
            onGeometriaChanged: (geo) {
              setState(() {
                _geometriaExcentricidad = geo;
                _os['geometria_excentricidad'] = geo;
                _os['geometria_plataforma']    = geo;
                _os['geometria_puntos']        = geo;
                final gLow = geo.toLowerCase();
                if (gLow.contains('plataforma') || gLow.contains('camion')) {
                  _aplExcOverride = true;
                  _os['aplica_excentricidad'] = true;
                  _os['motivo_no_aplica'] = '';
                  _os['tipo_no_aplica_exc'] = null;
                }
              });
              _programarAutoGuardadoBorrador();
            },
            onNumSeccionesChanged: (sec) {
              setState(() {
                _numSeccionesExc = sec.clamp(2, 50);
                _os['excentricidad_secciones'] = _numSeccionesExc;
                _os['num_secciones']           = _numSeccionesExc;
                _os['secciones_camionera']     = _numSeccionesExc;
                _recortarExcRowsSiCamionera();
              });
              _programarAutoGuardadoBorrador();
            },
            onChanged: (r) {
              _excRows = List<Map<String, dynamic>>.from(r);
              _recortarExcRowsSiCamionera();
              _autoCongelarFechaServicioSiHayLecturas();
              _sincronizarNotaMaxPrimaObservaciones();
              _programarAutoGuardadoBorrador();
            },
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
            child: SizedBox(
              width: double.infinity,
              height: 50,
              child: ElevatedButton.icon(
                style: ElevatedButton.styleFrom(
                  backgroundColor: _kRed,
                  foregroundColor: Colors.white,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  elevation: 2,
                ),
                icon: const Icon(Icons.arrow_forward),
                label: const Text(
                  'Continuar con Prueba de Exactitud →',
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
                ),
                onPressed: () {
                  _guardarBorrador(mostrarSnackbar: false);
                  _tabCtrl.animateTo(3); // Exactitud
                },
              ),
            ),
          ),
        ],
      ),
    );
  }

  // ── Tab 3: Exactitud (Fin de las pruebas) ──────────────────────────────────
  Widget _buildExactitudTab(int nPuntos, String folio) {
    if (_usaSustitucion) {
      return EnlacesSustitucionTable(
        key: ValueKey('exac_${_dataVersion}_${_dValue}_$_numEnlacesSustitucion'),
        numEnlaces: _numEnlacesSustitucion,
        rows: _exacRows,
        divMin: _dValue,
        sustitutos: _sustitutosRows,
        unidadMedida: _unidadMedida,
        cargaSugeridaHint: _cargaSugeridaLinHint,
        onChanged: (r) {
          _exacRows = r;
          _autoCongelarFechaServicioSiHayLecturas();
          _sincronizarNotaMaxPrimaObservaciones();
        },
        onSustitutosChanged: (s) => _sustitutosRows = s,
        footer: _buildExactitudFooter(folio),
      );
    }
    return ExactitudTable(
      key: ValueKey('exac_${_dataVersion}_$_dValue'),
      numPuntos: nPuntos,
      rows: _exacRows,
      divMin: _dValue,
      intervalos: _esMultiIntervalo ? _intervalos : const [],
      cargaSugeridaHint: _cargaSugeridaLinHint,
      onChanged: (r) {
        _exacRows = r;
        _autoCongelarFechaServicioSiHayLecturas();
        _sincronizarNotaMaxPrimaObservaciones();
      },
      footer: _buildExactitudFooter(folio),
    );
  }

  // ── Footer de Exactitud: Observaciones del Servicio + Dictamen + Botón a Firmas ──
  Widget _buildExactitudFooter(String folio) {
    final c = PesaColors.of(context);
    final nombreVacio = _firmaClienteNombreCtrl.text.trim().isEmpty;
    final leyendaActual = _calcularLeyendaMaxPrimaActual();
    final obsTextoActual = _obsCtrl.text;
    final notaAutoActiva =
        leyendaActual.isNotEmpty && obsTextoActual.contains(leyendaActual) && !_obsMaxPrimaManual;
    final mostrarRegenerar =
        _obsMaxPrimaManual && (leyendaActual.isNotEmpty || leyendaMaxPrimaRegex.hasMatch(obsTextoActual));
    return Card(
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: c.border),
      ),
      color: c.surface,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(Icons.notes, color: c.brandAccent, size: 20),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'Observaciones del Servicio',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.textPrimary),
                  ),
                ),
                if (mostrarRegenerar)
                  TextButton.icon(
                    onPressed: () => _sincronizarNotaMaxPrimaObservaciones(forzar: true),
                    icon: Icon(Icons.refresh, size: 14, color: c.textSecondary),
                    label: Text(
                      "Regenerar nota Max'",
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textSecondary),
                    ),
                    style: TextButton.styleFrom(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                      visualDensity: VisualDensity.compact,
                    ),
                  ),
              ],
            ),
            if (notaAutoActiva || mostrarRegenerar) ...[
              const SizedBox(height: 4),
              Text(
                notaAutoActiva
                    ? "Nota Max' generada automáticamente · Editable"
                    : "Observaciones editadas manualmente",
                style: TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: c.textSecondary),
              ),
            ],
            const SizedBox(height: 10),
            TextField(
              controller: _obsCtrl,
              focusNode: _obsFocusNode,
              minLines: 3,
              maxLines: 5,
              decoration: const InputDecoration(
                hintText: 'Ingrese observaciones metrológicas o detalles del servicio...',
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.all(Radius.circular(8)),
                ),
                contentPadding: EdgeInsets.all(12),
              ),
            ),
            const SizedBox(height: 16),
            Row(
              children: [
                Text(
                  'Dictamen: ',
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: c.textPrimary),
                ),
                const SizedBox(width: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: c.borderStrong),
                    color: c.isDark ? c.surfaceElevated : c.surface,
                  ),
                  child: DropdownButtonHideUnderline(
                    child: DropdownButton<String>(
                      value: _dictamen,
                      dropdownColor: c.surface,
                      items: ['APTO', 'NO APTO', 'CONDICIONADO']
                          .map((d) => DropdownMenuItem(value: d, child: Text(d, style: TextStyle(fontWeight: FontWeight.bold, color: c.textPrimary))))
                          .toList(),
                      onChanged: (v) => setState(() => _dictamen = v!),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 16),
            // Nombre del cliente receptor
            RawAutocomplete<String>(
              textEditingController: _firmaClienteNombreCtrl,
              focusNode: _firmaClienteFocusNode,
              optionsBuilder: (TextEditingValue textEditingValue) {
                if (_contactosSugeridos.isEmpty) return const Iterable<String>.empty();
                if (textEditingValue.text.isEmpty) return _contactosSugeridos;
                return _contactosSugeridos.where((ct) =>
                    ct.toLowerCase().contains(textEditingValue.text.toLowerCase()));
              },
              onSelected: (String selection) {
                setState(() {
                  _firmaClienteNombreCtrl.text = selection;
                });
              },
              fieldViewBuilder: (ctx, controller, focusNode, onFieldSubmitted) {
                final fc = PesaColors.of(ctx);
                return TextField(
                  controller: controller,
                  focusNode: focusNode,
                  decoration: InputDecoration(
                    labelText: 'Nombre de quien recibe / Conforme Cliente *',
                    labelStyle: TextStyle(
                        color: fc.brandAccent, fontWeight: FontWeight.w600),
                    hintText: 'Nombre completo del receptor (ej. Janeth Lopez)',
                    border: OutlineInputBorder(
                        borderRadius: const BorderRadius.all(Radius.circular(8)),
                        borderSide: BorderSide(
                            color: nombreVacio ? fc.brandAccent : fc.borderStrong)),
                    enabledBorder: OutlineInputBorder(
                        borderRadius: const BorderRadius.all(Radius.circular(8)),
                        borderSide: BorderSide(
                            color: nombreVacio ? fc.brandAccent : fc.borderStrong)),
                    focusedBorder: OutlineInputBorder(
                        borderRadius: const BorderRadius.all(Radius.circular(8)),
                        borderSide: BorderSide(color: fc.brandAccent, width: 2)),
                    isDense: true,
                    prefixIcon: Icon(Icons.person_outline, color: fc.brandAccent, size: 18),
                    suffixIcon: _contactosSugeridos.isNotEmpty
                        ? PopupMenuButton<String>(
                            icon: Icon(Icons.arrow_drop_down, color: fc.brandAccent),
                            tooltip: 'Contactos registrados para esta planta',
                            onSelected: (val) {
                              setState(() {
                                _firmaClienteNombreCtrl.text = val;
                              });
                            },
                            itemBuilder: (context) => _contactosSugeridos.map((ct) => PopupMenuItem(
                              value: ct,
                              child: Row(
                                children: [
                                  Icon(Icons.history, size: 16, color: fc.textSecondary),
                                  const SizedBox(width: 8),
                                  Text(ct, style: TextStyle(fontSize: 13, color: fc.textPrimary)),
                                ],
                              ),
                            )).toList(),
                          )
                        : null,
                  ),
                  maxLines: 1,
                  onChanged: (_) => setState(() {}),
                );
              },
              optionsViewBuilder: (ctx, onSelected, options) {
                final oc = PesaColors.of(ctx);
                return Align(
                  alignment: Alignment.topLeft,
                  child: Material(
                    elevation: 6,
                    color: oc.surface,
                    borderRadius: BorderRadius.circular(8),
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxHeight: 200, maxWidth: 350),
                      child: ListView.builder(
                        padding: EdgeInsets.zero,
                        shrinkWrap: true,
                        itemCount: options.length,
                        itemBuilder: (context, i) {
                          final opt = options.elementAt(i);
                          return ListTile(
                            dense: true,
                            leading: Icon(Icons.person, size: 16, color: oc.brandAccent),
                            title: Text(opt, style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: oc.textPrimary)),
                            subtitle: Text('Contacto registrado en planta', style: TextStyle(fontSize: 10, color: oc.textSecondary)),
                            onTap: () => onSelected(opt),
                          );
                        },
                      ),
                    ),
                  ),
                );
              },
            ),
            if (_contactosSugeridos.isNotEmpty) ...[
              const SizedBox(height: 8),
              Row(
                children: [
                  Icon(Icons.history, size: 14, color: c.textSecondary),
                  const SizedBox(width: 4),
                  Text('Historial planta: ',
                      style: TextStyle(fontSize: 11, color: c.textSecondary, fontWeight: FontWeight.w500)),
                  Expanded(
                    child: SingleChildScrollView(
                      scrollDirection: Axis.horizontal,
                      child: Row(
                        children: _contactosSugeridos.map((contacto) {
                          final isSelected = _firmaClienteNombreCtrl.text.trim().toLowerCase() == contacto.toLowerCase();
                          return Padding(
                            padding: const EdgeInsets.only(right: 6),
                            child: ActionChip(
                              visualDensity: VisualDensity.compact,
                              backgroundColor: isSelected
                                  ? c.brandAccent.withValues(alpha: c.isDark ? 0.2 : 0.12)
                                  : c.surfaceElevated,
                              side: BorderSide(color: isSelected ? c.brandAccent : c.borderStrong),
                              avatar: Icon(Icons.person, size: 12, color: isSelected ? c.brandAccent : c.textSecondary),
                              label: Text(contacto, style: TextStyle(fontSize: 11, color: isSelected ? c.brandAccent : c.textPrimary, fontWeight: isSelected ? FontWeight.bold : FontWeight.normal)),
                              onPressed: () {
                                setState(() {
                                  _firmaClienteNombreCtrl.text = contacto;
                                });
                              },
                            ),
                          );
                        }).toList(),
                      ),
                    ),
                  ),
                ],
              ),
            ],
            const SizedBox(height: 24),
            SizedBox(
              height: 52,
              child: ElevatedButton.icon(
                style: ElevatedButton.styleFrom(
                  backgroundColor: const Color(0xFFC8102E),
                  foregroundColor: Colors.white,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  elevation: 0,
                ),
                icon: _saving
                    ? const SizedBox(width: 18, height: 18,
                        child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white))
                    : const Icon(Icons.preview_outlined),
                label: Text(
                  _saving ? 'Preparando Vista Previa...' : 'Revisar Vista Previa (Sin Firma)',
                  style: const TextStyle(fontSize: 15.5, fontWeight: FontWeight.w700),
                ),
                onPressed: _saving ? null : () => _irAFirma(folio),
              ),
            ),
            if (!SyncService.esModoRecabarFirmaParaUsuario(_os)) ...[
              const SizedBox(height: 10),
              SizedBox(
                height: 48,
                child: OutlinedButton.icon(
                  style: OutlinedButton.styleFrom(
                    foregroundColor: c.textPrimary,
                    backgroundColor: c.surface,
                    side: BorderSide(color: c.borderStrong),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  ),
                  icon: Icon(Icons.schedule_send_outlined, size: 18, color: c.dotAmber),
                  label: const Text(
                    'Guardar Pendiente de Firma (Cliente ausente)',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600),
                  ),
                  onPressed: _saving ? null : () => _guardarPendienteDeFirma(folio),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  // ── Lógica de guardado ────────────────────────────────────────────────────

  void _guardarDatosInstrumento() {
    final rules = _rules;
    _os['marca']                 = _marcaCtrl.text.trim();
    _os['modelo']                = _modeloCtrl.text.trim();
    // Persistir combinación de marca y modelo en catálogo local SQLite
    LocalDbService.instance.saveMarcaModelo(_marcaCtrl.text, _modeloCtrl.text);
    _os['ns']                    = _nsCtrl.text.trim();
    _os['serie']                 = _nsCtrl.text.trim();
    _os['id_equipo']             = _idEquipoCtrl.text.trim();
    _os['id_indicador']          = _idEquipoCtrl.text.trim();
    _os['ubicacion']             = _ubicCtrl.text.trim();
    _os['tipo_instrumento']      = _tipoInstrumentoEfectivo;
    _os['jia_j']                 = _jEf;
    _os['jia_i']                 = _iEf;
    _os['jia_a']                 = _aEf;
    final divNorm = formatearDivisionMinima(_divMinCtrl.text.trim());
    if (_divMinCtrl.text.trim() != divNorm && divNorm.isNotEmpty) {
      _divMinCtrl.text = divNorm;
    }
    _os['aplica_excentricidad']  = _aplExc;
    if (_aplExc) {
      _syncMotivoNoExcToOs('', clear: true);
    } else {
      final motInf = inferirMotivoNoExcentricidad(
        _motivoNoExcentricidad,
        _tipoInstrumentoEfectivo.isNotEmpty ? _tipoInstrumentoEfectivo : _tipoInstrumento,
        _os['excentricidad_icono']?.toString(),
      );
      _syncMotivoNoExcToOs(motInf);
    }
    _os['aplica_cargas_sustitucion']  = _usaSustitucion;
    _os['aplica_enlaces_sustitucion'] = _usaSustitucion;
    _os['aplica_sustitucion']         = _usaSustitucion;
    _os['usa_sustitucion']            = _usaSustitucion;
    _os['es_sustitucion']             = _usaSustitucion;
    _os['es_enlace_sustitucion']      = _usaSustitucion;
    _os['cantidad_enlaces']           = _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0;
    _os['num_enlaces_sustitucion']    = _os['cantidad_enlaces'];
    _os['num_enlaces']                = _os['cantidad_enlaces'];
    _os['funcionamiento']        = _funcionamiento;
    _os['puntos_apoyo']          = _puntosApoyo;
    _os['geometria_excentricidad'] = _geometriaExcentricidad;
    _os['geometria_plataforma']    = _geometriaExcentricidad;
    _os['geometria_puntos']        = _geometriaExcentricidad;
    _os['excentricidad_secciones'] = _numSeccionesExc;
    _os['num_secciones']           = _numSeccionesExc;
    _os['secciones_camionera']     = _numSeccionesExc;
    _recortarExcRowsSiCamionera();
    _os['unidad_medida']         = _unidadMedida;
    _os['capacidad_max']         = _capMaxCtrl.text.trim();
    _os['division_minima']       = divNorm;
    _os['es_multi_intervalo']    = _esMultiIntervalo;
    _os['intervalos']            = _esMultiIntervalo ? _intervalos : const <Map<String, double>>[];
    _os['intervalos_json']       = (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null;
    if (_fechaServicioIso.isNotEmpty) {
      _os['fecha_servicio'] = _fechaServicioIso;
      _os['fecha'] = _fechaServicioIso;
      final orig = (_os['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
      if (orig.isEmpty) _os['fecha_servicio_origen'] = 'CAPTURA';
    }

    // Números regulatorios condicionales estrictos (CCA solo Calibración; DVE + Hologramas solo Inspección)
    final ccaClean = rules.tieneCalibracion ? _ccaEf : '';
    final numDveClean = rules.tieneInspeccion ? _numeroDveEf : '';
    _os['numero_cca'] = ccaClean;
    _os['cca']        = ccaClean;
    _os['cca_aplica'] = rules.tieneCalibracion;
    _os['numero_dve'] = numDveClean;
    _os['folio_dve']  = numDveClean;

    if (rules.tieneInspeccion) {
      _os['holograma_anterior']    = _holoAntCtrl.text.trim();
      _os['holograma_actualizado'] = _holoActCtrl.text.trim();
      _os['div_verificacion']      = double.tryParse(_divVerCtrl.text.replaceAll(',', '.'));
    } else {
      _os['holograma_anterior']    = '';
      _os['holograma_actualizado'] = '';
      _os['holograma_nuevo']       = '';
      _os['div_ver']               = '';
      _os['div_verificacion']      = null;
    }
    // Sustitución opcional: "No" ⇒ todas las banderas en false y cantidad_enlaces = 0.
    if (_usaSustitucion) {
      _os['masa_patron_disponible'] = _pesoSustituto;
      _os['peso_sustituto']         = _pesoSustituto;
      _os['factor_sustitucion']     = _factorSustituto;
      _os['sustitutos']             = _sustitutosRows;
      _os['aplica_sustituto']       = _hasValidSustitutos;
    } else {
      _os['masa_patron_disponible'] = null;
      _os['peso_sustituto']         = null;
      _os['factor_sustitucion']     = null;
      _os['sustitutos']             = const <Map<String, dynamic>>[];
      _os['aplica_sustituto']       = false;
    }

    final maxV = double.tryParse(_capMaxCtrl.text.replaceAll(',', '.'));
    final divV = double.tryParse(_divMinCtrl.text.replaceAll(',', '.'));
    if (maxV != null) _os['alcance_max'] = maxV;
    if (divV != null) _os['div_minima']  = divV;
    // Nombre del cliente — siempre persiste en el mapa
    _os['firma_cliente_nombre'] = _firmaClienteNombreCtrl.text.trim();
  }

  Future<void> _mostrarDialogoSalida(BuildContext context) async {
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (dialogCtx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: const Row(
          children: [
            Icon(Icons.save_outlined, color: Color(0xFFC8102E), size: 28),
            SizedBox(width: 10),
            Expanded(
              child: Text(
                '¿Guardar en borrador?',
                style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
              ),
            ),
          ],
        ),
        content: const Text(
          '¿Deseas guardar en borrador antes de salir?\n\n'
          '• [Sí, Guardar Borrador]: Guarda tu avance localmente y sale.\n'
          '• [No]: Descarta los cambios no guardados y sale.\n'
          '• [Cancelar]: Permanece en la pantalla de captura.',
          style: TextStyle(fontSize: 13, height: 1.4),
        ),
        actionsPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
        actions: [
          TextButton(
            onPressed: () {
              Navigator.of(dialogCtx).pop(); // Cierra únicamente el modal
            },
            child: const Text('Cancelar', style: TextStyle(color: Colors.grey)),
          ),
          TextButton(
            onPressed: () {
              Navigator.of(dialogCtx).pop(); // Cierra el modal
              _permitirSalida = true;
              if (context.mounted) {
                Navigator.of(context).pop(); // Sale sin persistir cambios
              }
            },
            child: const Text('No (Descartar)', style: TextStyle(color: Colors.red)),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFF1A7F64),
              foregroundColor: Colors.white,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
            ),
            onPressed: () async {
              await _guardarBorrador(mostrarSnackbar: false);
              if (dialogCtx.mounted) {
                Navigator.of(dialogCtx).pop(); // Cierra el modal
              }
              _permitirSalida = true;
              if (context.mounted) {
                Navigator.of(context).pop(); // Sale al Dashboard con datos guardados
              }
            },
            child: const Text('Sí, Guardar Borrador'),
          ),
        ],
      ),
    );
  }

  int? _parseValidSecciones(dynamic v) {
    if (v == null) return null;
    final parsed = v is int ? v : int.tryParse(v.toString().trim());
    if (parsed == null || parsed < 2 || parsed > 50) return null;
    return parsed;
  }

  int _resolverSeccionesDeMapa(
    Map<String, dynamic> src, {
    List<Map<String, dynamic>>? excRows,
    int fallback = 4,
  }) {
    Map<String, dynamic> dtMap = const {};
    final rawDt = src['datos_tecnicos_json'];
    if (rawDt is Map) {
      dtMap = Map<String, dynamic>.from(rawDt);
    } else if (rawDt is String && rawDt.trim().startsWith('{')) {
      try {
        final dec = jsonDecode(rawDt);
        if (dec is Map) dtMap = Map<String, dynamic>.from(dec);
      } catch (_) {}
    }
    for (final m in [src, dtMap]) {
      for (final k in const ['excentricidad_secciones', 'num_secciones', 'secciones_camionera']) {
        final parsed = _parseValidSecciones(m[k]);
        if (parsed != null) return parsed;
      }
    }
    if (excRows != null && excRows.length >= 2) {
      return excRows.length.clamp(2, 50);
    }
    final candList = src['exc_rows'] ?? src['excentricidad'] ?? dtMap['exc_rows'] ?? dtMap['excentricidad'];
    if (candList is List && candList.length >= 2) {
      return candList.length.clamp(2, 50);
    }
    return fallback.clamp(2, 50);
  }

  List<Map<String, dynamic>> _excRowsActivas() {
    if (_geometriaExcentricidad == 'Camionera' && _numSeccionesExc >= 2) {
      if (_excRows.length > _numSeccionesExc) {
        return _excRows.sublist(0, _numSeccionesExc).map((e) => Map<String, dynamic>.from(e)).toList();
      }
    }
    return _excRows.map((e) => Map<String, dynamic>.from(e)).toList();
  }

  void _recortarExcRowsSiCamionera() {
    if (_geometriaExcentricidad == 'Camionera' && _numSeccionesExc >= 2 && _excRows.length > _numSeccionesExc) {
      _excRows = _excRows.sublist(0, _numSeccionesExc);
    }
  }

  void _programarAutoGuardadoBorrador() {
    _autoSaveDraftTimer?.cancel();
    _autoSaveDraftTimer = Timer(const Duration(milliseconds: 600), () {
      if (!mounted || _saving) return;
      _guardarBorrador(mostrarSnackbar: false);
    });
  }

  Future<void> _guardarBorrador({bool mostrarSnackbar = true}) async {
    _autoSaveDraftTimer?.cancel();
    _guardarDatosInstrumento();
    final excActivas = _excRowsActivas();
    _excRows = excActivas;
    final rules = _rules;
    final folio = (_os['folio_os'] ?? widget.osData['folio_os'] ?? widget.osId.toString()).toString().trim();
    setState(() => _saving = true);
    try {
      final draftMap = <String, dynamic>{
        'folio_os':              folio,
        'marca':                 _marcaCtrl.text.trim(),
        'modelo':                _modeloCtrl.text.trim(),
        'ns':                    _nsCtrl.text.trim(),
        'serie':                 _nsCtrl.text.trim(),
        'id_equipo':             _idEquipoCtrl.text.trim(),
        'id_indicador':          _idEquipoCtrl.text.trim(),
        'ubicacion':             _ubicCtrl.text.trim(),
        'cap_max':               _capMaxCtrl.text.trim(),
        'capacidad_max':         _capMaxCtrl.text.trim(),
        'div_min':               formatearDivisionMinima(_divMinCtrl.text.trim()),
        'division_minima':       formatearDivisionMinima(_divMinCtrl.text.trim()),
        'div_ver':               _dveEf,
        'div_verificacion':      _dveEf,
        'folio_dve':             _numeroDveEf,
        'numero_dve':            _numeroDveEf,
        'numero_cca':            _ccaEf,
        'cca':                   _ccaEf,
        'cca_aplica':            rules.tieneCalibracion || _ccaEf.isNotEmpty,
        'calibrado_por':         _os['calibrado_por'] ?? 'PESA BÁSCULAS',
        'holograma_anterior':    _holoAntEf,
        'holograma_actualizado': _holoActEf,
        'holograma_nuevo':       _holoActEf,
        'tipo_instrumento':      _tipoInstrumentoEfectivo,
        'funcionamiento':        _funcionamiento,
        'puntos_apoyo':          _puntosApoyo,
        'geometria_excentricidad': _geometriaExcentricidad,
        'geometria_plataforma':    _geometriaExcentricidad,
        'geometria_puntos':        _geometriaExcentricidad,
        'excentricidad_secciones': _numSeccionesExc,
        'num_secciones':           _numSeccionesExc,
        'secciones_camionera':     _numSeccionesExc,
        'unidad_medida':         _unidadMedida,
        'jia_j':                 _jEf,
        'jia_i':                 _iEf,
        'jia_a':                 _aEf,
        'aplica_excentricidad':  _aplExc,
        'apl_exc_override':      _aplExcOverride,
        'motivo_no_excentricidad': _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'tipo_no_apto':            _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'motivo_no_aplica':        _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'tipo_no_aplica_exc':      _aplExc ? null : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad.toLowerCase()),
        'excentricidad_icono':     _excentricidadIconoEfectivo,
        'excentricidad_otro_especificacion': _excentricidadOtroEfectivo,
        'aplica_cargas_sustitucion':  _usaSustitucion,
        'aplica_enlaces_sustitucion': _usaSustitucion,
        'aplica_sustitucion':         _usaSustitucion,
        'usa_sustitucion':            _usaSustitucion,
        'es_sustitucion':             _usaSustitucion,
        'es_enlace_sustitucion':      _usaSustitucion,
        'cantidad_enlaces':           _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
        'num_enlaces_sustitucion':    _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
        'num_enlaces':                _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
        'aplica_sustituto':           _usaSustitucion && _hasValidSustitutos,
        'sustitutos':                 _usaSustitucion ? _sustitutosRows : const <Map<String, dynamic>>[],
        'masa_patron':           _masaPatronCtrl.text.trim(),
        'factor_sustitucion':    _factorSustCtrl.text.trim(),
        'rep_rows':              _repRows,
        'exc_rows':              excActivas,
        'excentricidad':         excActivas,
        'exac_rows':             _exacRows,
        'es_multi_intervalo':    _esMultiIntervalo,
        'intervalos':            _esMultiIntervalo ? _intervalos : const <Map<String, double>>[],
        'intervalos_json':       (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null,
        'observaciones':         _obsCtrl.text.trim(),
        'firma_cliente_nombre':  _firmaClienteNombreCtrl.text.trim(),
        'dictamen':              _dictamen,
        if (_fechaServicioIso.isNotEmpty) ...{
          'fecha_servicio': _fechaServicioIso,
          'fecha': _fechaServicioIso,
          'fecha_servicio_origen': (_os['fecha_servicio_origen'] ?? 'CAPTURA').toString(),
        },
      };

      // Asegurar también persistencia en datos_tecnicos_json de ordenes_servicio
      Map<String, dynamic> dtMergeBorrador = <String, dynamic>{};
      final rawDtCur = _os['datos_tecnicos_json'];
      if (rawDtCur is Map) {
        dtMergeBorrador = Map<String, dynamic>.from(rawDtCur);
      } else if (rawDtCur is String && rawDtCur.trim().startsWith('{')) {
        try {
          dtMergeBorrador = Map<String, dynamic>.from(jsonDecode(rawDtCur) as Map);
        } catch (_) {}
      }
      dtMergeBorrador['geometria_excentricidad'] = _geometriaExcentricidad;
      dtMergeBorrador['geometria_plataforma']    = _geometriaExcentricidad;
      dtMergeBorrador['geometria_puntos']        = _geometriaExcentricidad;
      dtMergeBorrador['excentricidad_secciones'] = _numSeccionesExc;
      dtMergeBorrador['num_secciones']           = _numSeccionesExc;
      dtMergeBorrador['secciones_camionera']     = _numSeccionesExc;
      dtMergeBorrador['exc_rows']                = excActivas;
      dtMergeBorrador['excentricidad']           = excActivas;
      _os['datos_tecnicos_json'] = jsonEncode(dtMergeBorrador);

      await LocalDbService.instance.saveDraft(folio, draftMap);

      await LocalDbService.instance.saveLecturas(
        localId:              widget.osId,
        repRows:              _repRows,
        excRows:              excActivas,
        exacRows:             _exacRows,
        observaciones:        _obsCtrl.text.trim(),
        firmaClienteNombre:   _firmaClienteNombreCtrl.text.trim(),
        isDraft:              true,
        instrumentData:       _os,
        unidadMedida:         _unidadMedida,
      );

      // Guardar contacto asociado a la planta/cliente para memoria futura
      final nomCli = _firmaClienteNombreCtrl.text.trim();
      if (nomCli.isNotEmpty) {
        final cli = (_os['cliente'] ?? _os['cliente_nombre'] ?? widget.osData['cliente'] ?? '').toString();
        final pla = (_os['direccion'] ?? _os['direccion_cliente'] ?? _os['sucursal'] ?? _os['planta'] ?? widget.osData['direccion'] ?? '').toString();
        LocalDbService.instance.saveContactoPlanta(cliente: cli, planta: pla, nombreContacto: nomCli);
      }
      if (mounted && mostrarSnackbar) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Borrador guardado ✓'),
              backgroundColor: Colors.green),
        );
      }
    } catch (e) {
      debugPrint('[Captura] Error guardando borrador: $e');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _irAFirma(String folio) async {
    _guardarDatosInstrumento();
    final rules = _rules;

    // ── CANDADO POR FORMATO ────────────────────────────────────────────────
    //  • Orden de Servicio: 6 campos obligatorios del instrumento.
    //  • Revisión de Celdas: solo identificación del instrumento.
    //  • Remisión: solo datos comerciales/operativos (sin candado metrológico).
    final List<String> faltantes = [];
    if (!rules.esRemision) {
      if (_marcaCtrl.text.trim().isEmpty)    faltantes.add('Marca');
      if (_modeloCtrl.text.trim().isEmpty)   faltantes.add('Modelo');
      if (_idEquipoCtrl.text.trim().isEmpty) faltantes.add('ID Indicador / Equipo');
    }
    if (!rules.esRemision && !rules.esRevisionCeldas) {
      if (_capMaxCtrl.text.trim().isEmpty)   faltantes.add('Capacidad Máxima');
      if (_divMinCtrl.text.trim().isEmpty)   faltantes.add('División Mínima (d)');
      if (_ubicCtrl.text.trim().isEmpty)     faltantes.add('Ubicación');
    }

    if (faltantes.isNotEmpty) {
      setState(() => _mostrarErroresInstrumento = true);
      _tabCtrl.animateTo(0);
      await _mostrarDialogoCandadoInstrumento(faltantes);
      return;
    }

    if (!rules.esRemision && !rules.esRevisionCeldas && _esMultiIntervalo) {
      final normIv = normalizarIntervalos(
        esMultiIntervalo: true,
        intervalos: _intervalos,
        capacidadMax: _capMaxDouble,
        divisionMin: _dValue,
      );
      if (normIv['es_valido'] != true) {
        _tabCtrl.animateTo(0);
        _showError(normIv['error']?.toString() ?? _intervalosError ?? 'Revisa los intervalos múltiples capturados.');
        return;
      }
    }

    // ── Validaciones metrológicas de división mínima (d) ───────────────
    // La exactitud se valida solo con las cargas patrón capturadas; la
    // sustitución (opcional) no interviene en esta validación.
    final d = rules.esRemision ? null : _dValue;
    double? _dForVal(double? cargaRef) => (_esMultiIntervalo && _intervalos.isNotEmpty)
        ? obtenerDParaCarga(cargaRef, _intervalos, dDefault: d)
        : d;
    if ((d != null && d > 0) || (_esMultiIntervalo && _intervalos.isNotEmpty)) {
      for (int i = 0; i < _repRows.length; i++) {
        final r = _repRows[i];
        final cargaRef = double.tryParse('${r['valor_kg'] ?? r['valor'] ?? ''}'.replaceAll(',', '.'));
        final dRow = _dForVal(cargaRef);
        if (dRow == null || dRow <= 0) continue;
        for (final k in ['valor_kg', 'lectura_inicial', 'lectura_final']) {
          final s = r[k]?.toString().trim() ?? '';
          if (s.isEmpty) continue;
          final v = double.tryParse(s.replaceAll(',', '.'));
          if (v != null && v > 0 && !isValidDivMin(v, dRow)) {
            _tabCtrl.animateTo(1);
            _showError('Repetibilidad (Fila ${i + 1}): El valor $v debe ser múltiplo de la división mínima ($dRow).');
            return;
          }
        }
      }
      if (_aplExc) {
        for (int i = 0; i < _excRows.length; i++) {
          final r = _excRows[i];
          final cargaRef = double.tryParse('${r['carga_kg'] ?? r['carga'] ?? ''}'.replaceAll(',', '.'));
          final dRow = _dForVal(cargaRef);
          if (dRow == null || dRow <= 0) continue;
          for (final k in ['carga_kg', 'carga', 'lectura_inicial', 'lectura_final']) {
            final s = r[k]?.toString().trim() ?? '';
            if (s.isEmpty) continue;
            final v = double.tryParse(s.replaceAll(',', '.'));
            if (v != null && v > 0 && !isValidDivMin(v, dRow)) {
              _tabCtrl.animateTo(2);
              _showError('Excentricidad (${r['posicion'] ?? r['posicion_nombre'] ?? 'Pos ${i + 1}'}): El valor $v debe ser múltiplo de la división mínima ($dRow).');
              return;
            }
          }
        }
      }
      for (int i = 0; i < _exacRows.length; i++) {
        final r = _exacRows[i];
        final nomRef = double.tryParse('${r['valor_nominal'] ?? r['carga_patron'] ?? r['carga'] ?? ''}'.replaceAll(',', '.'));
        final dRow = _dForVal(nomRef);
        if (dRow == null || dRow <= 0) continue;
        for (final k in ['valor_nominal', 'carga_patron', 'lectura_inicial', 'lectura_final', 'lectura_subida', 'lectura_bajada']) {
          final s = r[k]?.toString().trim() ?? '';
          if (s.isEmpty) continue;
          final v = double.tryParse(s.replaceAll(',', '.'));
          if (v != null && v > 0 && !isValidDivMin(v, dRow)) {
            _tabCtrl.animateTo(3);
            _showError('Exactitud (Punto ${i + 1}): El valor $v debe ser múltiplo de la división mínima ($dRow).');
            return;
          }
        }
      }
    }

    // ── Validaciones obligatorias de "Otro (Especificar)" ───────────────────
    if (_esTipoInstOtro && _tipoInstOtroCtrl.text.trim().isEmpty) {
      _tabCtrl.animateTo(0);
      _showError('Especifica cuál es el Tipo de Instrumento (ej. Termobalanza).');
      return;
    }
    if (!_aplExc && _esMotivoExcOtro && _excOtroCtrl.text.trim().isEmpty) {
      _tabCtrl.animateTo(0);
      _showError('Especifica el tipo de instrumento o figura geométrica en Excentricidad ("Otro").');
      return;
    }

    // ── Validaciones obligatorias de servicio (solo si la sección aplica) ──
    //  !_aplicaCCA → se omiten "Número de CCA" e "Inicial del Calibrador".
    //  !_aplicaDVE → se omiten "División de Verificación" y hologramas.
    if (_aplicaCCA && _ccaEf.isEmpty) {
      _tabCtrl.animateTo(0);
      _showError('Ingresa el Número de CCA completo (ej: ${_prefijoCca}001).');
      return;
    }
    if (_aplicaDVE && !_aplicaCCA && _numeroDveEf.isEmpty) {
      _tabCtrl.animateTo(0);
      _showError('Ingresa el Número de DVE completo (ej: ${_prefijoDve}001).');
      return;
    }
    if (_aplicaDVE && _holoAntCtrl.text.trim().isEmpty) {
      _tabCtrl.animateTo(0);
      _showError('El Holograma Anterior es obligatorio para este tipo de servicio.');
      return;
    }
    if (_aplicaCCA && rules.pideInicialJia && !_jChecked && !_iChecked && !_aChecked) {
      _tabCtrl.animateTo(0);
      _showError('Selecciona la Inicial del Calibrador (J, I o A).');
      return;
    }

    // Nombre del cliente — si no se ingresó, usar el cliente de la OS para no bloquear
    String nombreCliente = _firmaClienteNombreCtrl.text.trim();
    if (nombreCliente.isEmpty) {
      nombreCliente = _os['cliente']?.toString().trim() ?? 'Cliente en Sitio';
      if (nombreCliente.isEmpty) nombreCliente = 'Cliente en Sitio';
      _firmaClienteNombreCtrl.text = nombreCliente;
      _showInfo('Se asignó "$nombreCliente" como receptor.');
    }

    await _guardarBorrador(mostrarSnackbar: false);

    final nomCli = _firmaClienteNombreCtrl.text.trim();
    if (nomCli.isNotEmpty) {
      final cli = (_os['cliente'] ?? _os['cliente_nombre'] ?? widget.osData['cliente'] ?? '').toString();
      final pla = (_os['direccion'] ?? _os['direccion_cliente'] ?? _os['sucursal'] ?? _os['planta'] ?? widget.osData['direccion'] ?? '').toString();
      LocalDbService.instance.saveContactoPlanta(cliente: cli, planta: pla, nombreContacto: nomCli);
    }

    final String fechaActual = resolverFechaServicioPreservada({
      ..._os,
      if (_fechaServicioIso.isNotEmpty) 'fecha_servicio': _fechaServicioIso,
    });
    _fechaServicioIso = fechaActual;
    _os['fecha_servicio'] = fechaActual;
    _os['fecha'] = fechaActual;
    final String fechaServOrigenEff = (_os['fecha_servicio_origen'] ?? '').toString().trim().isNotEmpty
        ? _os['fecha_servicio_origen'].toString().trim()
        : 'CAPTURA';
    _os['fecha_servicio_origen'] = fechaServOrigenEff;
    final String clienteFinal = (_os['cliente'] ?? _os['cliente_nombre'] ?? _os['razon_social'] ?? '').toString();
    String direccionFinal = (_os['direccion'] ?? _os['direccion_cliente'] ?? _os['sucursal'] ?? _os['planta'] ?? _os['sucursal_nombre'] ?? '').toString().trim();
    if (direccionFinal.isEmpty || direccionFinal == '-') {
      final histDir = await LocalDbService.instance.getDireccionCliente(clienteFinal);
      if (histDir != null && histDir.isNotEmpty) {
        direccionFinal = histDir;
      }
    }

    double? _extractCargaPos(List<Map<String, dynamic>> rows, List<String> keys) {
      for (final r in rows) {
        for (final k in keys) {
          final v = double.tryParse('${r[k] ?? ''}'.replaceAll(',', '.').trim());
          if (v != null && v > 0) return v;
        }
      }
      return null;
    }
    final excActivasPreview = _excRowsActivas();
    final double? _cargaRepEff = _extractCargaPos(_repRows, const ['valor_kg', 'valor', 'carga']);
    final double? _cargaExcEff = _aplExc ? _extractCargaPos(excActivasPreview, const ['carga', 'carga_kg', 'carga_conocida']) : null;

    if (!mounted) return;
    final extraPayload = <String, dynamic>{
      ..._os,
      'folio_os':              folio,
      'tecnico':               _os['tecnico'] ?? '',
      'tecnico_nombre':        _os['tecnico_nombre'] ?? _os['tecnico'] ?? '',
      'cliente':               clienteFinal,
      'cliente_nombre':        clienteFinal,
      'direccion':             direccionFinal,
      'direccion_cliente':     direccionFinal,
      'sucursal':              _os['sucursal'] ?? direccionFinal,
      'fecha':                 fechaActual,
      'fecha_servicio':        fechaActual,
      'fecha_servicio_origen': fechaServOrigenEff,
      'rep_rows':              _repRows,
      'exc_rows':              excActivasPreview,
      'excentricidad':         excActivasPreview,
      'exac_rows':             _exacRows,
      if (_cargaRepEff != null) 'valor_repetibilidad': _cargaRepEff,
      if (_cargaExcEff != null) ...{
        'valor_excentricidad': _cargaExcEff,
        'carga_excentricidad': _cargaExcEff,
        'carga_prueba_excentricidad': _cargaExcEff,
      },
      'observaciones':         _obsCtrl.text.trim(),
      'firma_cliente_nombre':  nombreCliente,
      'nombre_ing':            nombreCliente,
      'dictamen':              _dictamen,
      'jia_j':                 _jEf,
      'jia_i':                 _iEf,
      'jia_a':                 _aEf,
      'marca':                 _marcaCtrl.text.trim(),
      'equipo_marca':          _marcaCtrl.text.trim(),
      'modelo':                _modeloCtrl.text.trim(),
      'equipo_modelo':         _modeloCtrl.text.trim(),
      'ns':                    _nsCtrl.text.trim(),
      'serie':                 _nsCtrl.text.trim(),
      'equipo_ns':             _nsCtrl.text.trim(),
      'id_equipo':             _idEquipoCtrl.text.trim(),
      'id_indicador':          _idEquipoCtrl.text.trim(),
      'ubicacion':             _ubicCtrl.text.trim(),
      'equipo_ubicacion':      _ubicCtrl.text.trim(),
      'capacidad_max':         _capMaxCtrl.text.trim(),
      'alcance_max':           _capMaxCtrl.text.trim(),
      'equipo_alcance':        _capMaxCtrl.text.trim(),
      'division_minima':       formatearDivisionMinima(_divMinCtrl.text.trim()),
      'div_minima':            formatearDivisionMinima(_divMinCtrl.text.trim()),
      'equipo_division':       formatearDivisionMinima(_divMinCtrl.text.trim()),
      'div_verificacion':      _dveEf,
      'div_ver':               _dveEf,
      'folio_dve':             _numeroDveEf,
      'numero_dve':            _numeroDveEf,
      'numero_cca':            _ccaEf,
      'cca':                   _ccaEf,
      'cca_aplica':            _aplicaCCA || _ccaEf.isNotEmpty,
      'aplica_cca':            _aplicaCCA || _ccaEf.isNotEmpty,
      'aplica_dve':            _aplicaDVE || _numeroDveEf.isNotEmpty,
      'calibrado_por':         _os['calibrado_por'] ?? 'PESA BÁSCULAS',
      'unidad_medida':         _unidadMedida,
      'holograma_anterior':    _holoAntEf,
      'holograma_actualizado': _holoActEf,
      'holograma_nuevo':       _holoActEf,
      'aplica_cargas_sustitucion':  _usaSustitucion,
      'aplica_enlaces_sustitucion': _usaSustitucion,
      'aplica_sustitucion':         _usaSustitucion,
      'usa_sustitucion':            _usaSustitucion,
      'es_sustitucion':             _usaSustitucion,
      'es_enlace_sustitucion':      _usaSustitucion,
      'cantidad_enlaces':           _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
      'num_enlaces_sustitucion':    _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
      'num_enlaces':                _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
      'aplica_sustituto':           _usaSustitucion && _hasValidSustitutos,
      'sustitutos':                 _usaSustitucion ? _sustitutosRows : const <Map<String, dynamic>>[],
      'peso_sustituto':             _usaSustitucion ? _pesoSustituto : null,
      'factor_sustitucion':         _usaSustitucion ? _factorSustituto : null,
      'tipo_instrumento':      _tipoInstrumentoEfectivo,
      'tipo_servicio':         _os['tipo_servicio'] ?? '',
      'funcionamiento':        _funcionamiento,
      'puntos_apoyo':          _puntosApoyo,
      'geometria_excentricidad': _geometriaExcentricidad,
      'geometria_plataforma':    _geometriaExcentricidad,
      'geometria_puntos':        _geometriaExcentricidad,
      'excentricidad_secciones': _numSeccionesExc,
      'num_secciones':           _numSeccionesExc,
      'secciones_camionera':     _numSeccionesExc,
      'aplica_excentricidad':  _aplExc,
      'motivo_no_excentricidad': _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
      'tipo_no_apto':            _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
      'motivo_no_aplica':        _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
      'tipo_no_aplica_exc':      _aplExc ? null : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad.toLowerCase()),
      'excentricidad_icono':     _excentricidadIconoEfectivo,
      'excentricidad_otro_especificacion': _excentricidadOtroEfectivo,
      'es_multi_intervalo':      _esMultiIntervalo,
      'intervalos':              _esMultiIntervalo ? _intervalos : const <Map<String, double>>[],
      'intervalos_json':         (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null,
    };
    if (widget.osData['reabierta_rehacer'] == true || _os['reabierta_rehacer'] == true) {
      extraPayload['reabierta_rehacer'] = true;
      extraPayload['firma_cliente'] = null;
      extraPayload['firma_cliente_b64'] = null;
    }

    // ── Paso Obligatorio: Vista Previa del PDF (Sin Firma del Cliente) ────────
    try {
      await LocalDbService.instance.sincronizarEquipoLocalDesdeOrden(extraPayload);
    } catch (_) {}
    final bool modoRecabarFirma = SyncService.esModoRecabarFirmaParaUsuario(_os);
    if (modoRecabarFirma) {
      extraPayload['modo_recabar_firma'] = true;
    }
    setState(() => _saving = true);
    Uint8List? previewBytes;
    try {
      String? firmaTecPreview;
      if (modoRecabarFirma) {
        // En Modo Recabar Firma JAMÁS usar la firma del recabador: cargar solo la del técnico responsable original
        final rawOrig = (_os['firma_tecnico'] ?? _os['firma_tecnico_b64'] ?? '').toString().trim();
        if (rawOrig.length > 50) {
          firmaTecPreview = rawOrig;
        } else {
          final dbRow = await LocalDbService.instance.getOsByFolio(folio);
          final dbSig = (dbRow?['firma_tecnico'] ?? dbRow?['firma_tecnico_b64'] ?? '').toString().trim();
          if (dbSig.length > 50) {
            firmaTecPreview = dbSig;
          } else {
            try {
              final srv = await ApiService.instance.obtenerFirmaTecnicoOrden(folio);
              final srvSig = (srv?['firma_tecnico'] ?? '').toString().trim();
              if (srvSig.length > 50) {
                firmaTecPreview = srvSig;
                _os['firma_tecnico'] = srvSig;
                await LocalDbService.instance.actualizarFirmaTecnicoLocal(folio, srvSig);
              }
            } catch (_) {}
          }
        }
        if (firmaTecPreview != null && firmaTecPreview.length > 50) {
          extraPayload['firma_tecnico'] = firmaTecPreview;
        }
      } else {
        try {
          final auth = context.read<AuthService>();
          final username = auth.username ?? '';
          final idLogeado = auth.idTecnico ?? 0;
          final idOrden = int.tryParse('${_os['id_tecnico'] ?? ''}') ?? 0;
          if (idOrden <= 0 || idLogeado <= 0 || idOrden == idLogeado) {
            final perfil = await FirmaTecnicoService.instance.getFirma(username, idTecnico: idLogeado);
            if (perfil != null && perfil.trim().length > 50) firmaTecPreview = perfil.trim();
          }
        } catch (_) {}
        firmaTecPreview ??= (_os['firma_tecnico'] ?? _os['firma_tecnico_b64'] ?? '').toString().trim();
        if (firmaTecPreview.length <= 50) firmaTecPreview = null;
      }

      previewBytes = await PdfService.instance.buildPdfBytes(
        osData: Map<String, dynamic>.from(extraPayload),
        repRows: _repRows,
        excRows: excActivasPreview,
        exacRows: _exacRows,
        firmaTecBase64: firmaTecPreview,
        firmaCliBase64: null,
        modoPreviewSinFirma: true,
      );
    } catch (e) {
      if (mounted) {
        _showError('No se pudo generar la vista previa del PDF: $e');
      }
      if (mounted) setState(() => _saving = false);
      return;
    } finally {
      if (mounted) setState(() => _saving = false);
    }

    if (!mounted) return;
    final aprobado = await PdfPreviewAprobacionScreen.mostrar(
      context,
      folio: folio,
      pdfBytes: previewBytes,
      tipoDocumento: 'Orden de Servicio (OS)',
    );
    if (!aprobado || !mounted) return;

    context.push('/firma/${widget.osId}', extra: extraPayload);
  }

  /// Guarda las mediciones + firma del técnico responsable en estado PENDIENTE_FIRMA
  /// y las sincroniza a la nube para que otro técnico (o el mismo después) recabe la firma del cliente.
  Future<void> _guardarPendienteDeFirma(String folio) async {
    _guardarDatosInstrumento();
    final rules = _rules;
    final List<String> faltantes = [];
    if (!rules.esRemision) {
      if (_marcaCtrl.text.trim().isEmpty)    faltantes.add('Marca');
      if (_modeloCtrl.text.trim().isEmpty)   faltantes.add('Modelo');
      if (_idEquipoCtrl.text.trim().isEmpty) faltantes.add('ID Indicador / Equipo');
    }
    if (!rules.esRemision && !rules.esRevisionCeldas) {
      if (_capMaxCtrl.text.trim().isEmpty)   faltantes.add('Capacidad Máxima');
      if (_divMinCtrl.text.trim().isEmpty)   faltantes.add('División Mínima (d)');
      if (_ubicCtrl.text.trim().isEmpty)     faltantes.add('Ubicación');
    }
    if (faltantes.isNotEmpty) {
      setState(() => _mostrarErroresInstrumento = true);
      _tabCtrl.animateTo(0);
      await _mostrarDialogoCandadoInstrumento(faltantes);
      return;
    }

    if (!rules.esRemision && !rules.esRevisionCeldas && _esMultiIntervalo) {
      final normIvPf = normalizarIntervalos(
        esMultiIntervalo: true,
        intervalos: _intervalos,
        capacidadMax: _capMaxDouble,
        divisionMin: _dValue,
      );
      if (normIvPf['es_valido'] != true) {
        _tabCtrl.animateTo(0);
        _showError(normIvPf['error']?.toString() ?? _intervalosError ?? 'Revisa los intervalos múltiples capturados.');
        return;
      }
    }

    setState(() => _saving = true);
    try {
      await _guardarBorrador(mostrarSnackbar: false);

      // Resolver firma del técnico responsable (perfil oficial > OS actual)
      String? firmaTec;
      try {
        final auth = context.read<AuthService>();
        final username = auth.username ?? '';
        final idLogeado = auth.idTecnico ?? 0;
        final perfil = await FirmaTecnicoService.instance.getFirma(username, idTecnico: idLogeado);
        if (perfil != null && perfil.trim().length > 50) firmaTec = perfil.trim();
      } catch (_) {}
      firmaTec ??= (_os['firma_tecnico'] ?? _os['firma_tecnico_b64'] ?? '').toString().trim();
      if (firmaTec.length <= 50) firmaTec = null;

      final excActivasPend = _excRowsActivas();
      await LocalDbService.instance.saveLecturas(
        localId: widget.osId,
        repRows: _repRows,
        excRows: excActivasPend,
        exacRows: _exacRows,
        observaciones: _obsCtrl.text.trim(),
        dictamen: _dictamen,
        firmaClienteNombre: _firmaClienteNombreCtrl.text.trim(),
        instrumentData: _os,
        unidadMedida: _unidadMedida,
      );

      double? _extractCargaLista(List<Map<String, dynamic>> rows, List<String> keys) {
        for (final r in rows) {
          for (final k in keys) {
            final v = double.tryParse('${r[k] ?? ''}'.replaceAll(',', '.').trim());
            if (v != null && v > 0) return v;
          }
        }
        return null;
      }
      final double? cargaRepEff = _extractCargaLista(_repRows, const ['valor_kg', 'valor', 'carga']);
      final double? cargaExcEff = _aplExc ? _extractCargaLista(excActivasPend, const ['carga', 'carga_kg', 'carga_conocida']) : null;

      final String fechaServPend = resolverFechaServicioPreservada({
        ..._os,
        if (_fechaServicioIso.isNotEmpty) 'fecha_servicio': _fechaServicioIso,
      });
      _fechaServicioIso = fechaServPend;
      _os['fecha_servicio'] = fechaServPend;
      _os['fecha'] = fechaServPend;
      final String origenActual = (_os['fecha_servicio_origen'] ?? '').toString().trim().toUpperCase();
      final String origenPend = (origenActual == 'AJUSTE_ADMIN' || origenActual == 'CAPTURA')
          ? origenActual
          : 'PENDIENTE_FIRMA';
      _os['fecha_servicio_origen'] = origenPend;

      final datosTecnicos = <String, dynamic>{
        'fecha': fechaServPend,
        'fecha_servicio': fechaServPend,
        'fecha_servicio_origen': origenPend,
        'marca': _marcaCtrl.text.trim(),
        'modelo': _modeloCtrl.text.trim(),
        'ns': _nsCtrl.text.trim(),
        'id_equipo': _idEquipoCtrl.text.trim(),
        'ubicacion': _ubicCtrl.text.trim(),
        'tipo_instrumento': _tipoInstrumentoEfectivo,
        'funcionamiento': _funcionamiento,
        'puntos_apoyo': _puntosApoyo,
        'geometria_excentricidad': _geometriaExcentricidad,
        'geometria_plataforma': _geometriaExcentricidad,
        'geometria_puntos': _geometriaExcentricidad,
        'excentricidad_secciones': _numSeccionesExc,
        'num_secciones': _numSeccionesExc,
        'secciones_camionera': _numSeccionesExc,
        'unidad_medida': _unidadMedida,
        'capacidad_max': _capMaxCtrl.text.trim(),
        'division_minima': formatearDivisionMinima(_divMinCtrl.text.trim()),
        'es_multi_intervalo': _esMultiIntervalo,
        'intervalos': _esMultiIntervalo ? _intervalos : const <Map<String, double>>[],
        'intervalos_json': (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null,
        'aplica_excentricidad': _aplExc,
        'motivo_no_excentricidad': _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'excentricidad_icono': _excentricidadIconoEfectivo,
        'excentricidad_otro_especificacion': _excentricidadOtroEfectivo,
        if (cargaRepEff != null) 'valor_repetibilidad': cargaRepEff,
        if (cargaExcEff != null) ...{
          'valor_excentricidad': cargaExcEff,
          'carga_excentricidad': cargaExcEff,
          'carga_prueba_excentricidad': cargaExcEff,
        },
        'aplica_cargas_sustitucion': _usaSustitucion,
        'aplica_enlaces_sustitucion': _usaSustitucion,
        'cantidad_enlaces': _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
        'sustitutos': _usaSustitucion ? _sustitutosRows : const <Map<String, dynamic>>[],
        'peso_sustituto': _usaSustitucion ? _pesoSustituto : null,
        'factor_sustitucion': _usaSustitucion ? _factorSustituto : null,
        'numero_cca': _ccaEf,
        'numero_dve': _numeroDveEf,
        'holograma_anterior': _holoAntEf,
        'holograma_actualizado': _holoActEf,
        'jia_j': _jEf,
        'jia_i': _iEf,
        'jia_a': _aEf,
        'rep_rows': _repRows,
        'exc_rows': excActivasPend,
        'excentricidad': excActivasPend,
        'exac_rows': _exacRows,
        'dictamen': _dictamen,
      };

      final payload = <String, dynamic>{
        'fecha': fechaServPend,
        'fecha_servicio': fechaServPend,
        'fecha_servicio_origen': origenPend,
        'marca': _marcaCtrl.text.trim(),
        'modelo': _modeloCtrl.text.trim(),
        'ns': _nsCtrl.text.trim(),
        'id_equipo': _idEquipoCtrl.text.trim(),
        'ubicacion': _ubicCtrl.text.trim(),
        'tipo_instrumento': _tipoInstrumentoEfectivo,
        'funcionamiento': _funcionamiento,
        'puntos_apoyo': _puntosApoyo,
        'geometria_excentricidad': _geometriaExcentricidad,
        'geometria_plataforma': _geometriaExcentricidad,
        'geometria_puntos': _geometriaExcentricidad,
        'excentricidad_secciones': _numSeccionesExc,
        'num_secciones': _numSeccionesExc,
        'secciones_camionera': _numSeccionesExc,
        'alcance_max': double.tryParse(_capMaxCtrl.text.replaceAll(',', '.')),
        'div_minima': double.tryParse(_divMinCtrl.text.replaceAll(',', '.')),
        'unidad_medida': _unidadMedida,
        'es_multi_intervalo': _esMultiIntervalo,
        'intervalos': _esMultiIntervalo ? _intervalos : const <Map<String, double>>[],
        'intervalos_json': (_esMultiIntervalo && _intervalos.isNotEmpty) ? jsonEncode(_intervalos) : null,
        'aplica_excentricidad': _aplExc,
        'motivo_no_excentricidad': _aplExc ? '' : (_esMotivoExcOtro ? 'otro' : _motivoNoExcentricidad),
        'excentricidad_icono': _excentricidadIconoEfectivo,
        'excentricidad_otro_especificacion': _excentricidadOtroEfectivo,
        if (cargaRepEff != null) 'valor_repetibilidad': cargaRepEff,
        if (cargaExcEff != null) 'valor_excentricidad': cargaExcEff,
        'aplica_cargas_sustitucion': _usaSustitucion,
        'aplica_enlaces_sustitucion': _usaSustitucion,
        'cantidad_enlaces': _usaSustitucion ? (_numEnlacesSustitucion > 0 ? _numEnlacesSustitucion : 5) : 0,
        'numero_cca': _ccaEf,
        'numero_dve': _numeroDveEf,
        'observaciones': _obsCtrl.text.trim(),
        'repetibilidad': _repRows,
        'excentricidad': excActivasPend,
        'exactitud': _exacRows,
        'rep_json': jsonEncode(_repRows),
        'exc_json': jsonEncode(excActivasPend),
        'exac_json': jsonEncode(_exacRows),
        'datos_tecnicos_json': datosTecnicos,
        if (firmaTec != null) 'firma_tecnico': firmaTec,
        if ((_os['correo_cliente'] ?? '').toString().trim().isNotEmpty)
          'correo_cliente': _os['correo_cliente'].toString().trim(),
      };

      final synced = await context.read<SyncService>().guardarPendienteFirmaYSincronizar(
            folio: folio,
            payload: payload,
          );
      try {
        await LocalDbService.instance.sincronizarEquipoLocalDesdeOrden({
          ..._os,
          'folio_os': folio,
          ...payload,
          'capacidad_max': _capMaxCtrl.text.trim(),
          'division_min': formatearDivisionMinima(_divMinCtrl.text.trim()),
        });
      } catch (_) {}

      if (!mounted) return;
      _permitirSalida = true;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          backgroundColor: synced ? const Color(0xFF1A7F64) : const Color(0xFFB45309),
          content: Text(
            synced
                ? 'Orden guardada pendiente de firma (Fecha de Servicio: $fechaServPend) — sincronizando con servidor...'
                : 'Orden guardada localmente pendiente de firma (se subirá al reconectar)',
          ),
        ),
      );
      Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) _showError('Error al guardar pendiente de firma: $e');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _mostrarDialogoCandadoInstrumento(List<String> faltantes) async {
    final listaStr = faltantes.map((f) => '• $f').join('\n');
    _showError('Faltan datos obligatorios del instrumento: ${faltantes.join(", ")}');
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: const Row(
          children: [
            Icon(Icons.warning_amber_rounded, color: _kRed, size: 28),
            SizedBox(width: 10),
            Expanded(
              child: Text(
                'Datos Obligatorios Incompletos',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
              ),
            ),
          ],
        ),
        content: Text(
          'Faltan datos obligatorios del instrumento:\n\n'
          '$listaStr\n\n'
          'Complétalos en la pestaña \'Instrumento\' para poder firmar y generar el documento.',
          style: const TextStyle(fontSize: 13, height: 1.4),
        ),
        actions: [
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: _kRed,
              foregroundColor: Colors.white,
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
            ),
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text('Completar Datos'),
          ),
        ],
      ),
    );
  }

  void _showError(String msg) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
      content: Text(msg),
      backgroundColor: Colors.red.shade700,
      duration: const Duration(seconds: 4),
    ));
  }

  void _showInfo(String msg) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(
      content: Text(msg),
      backgroundColor: const Color(0xFF2563EB),
      duration: const Duration(seconds: 3),
    ));
  }

  // ── Helpers ───────────────────────────────────────────────────────────────
  String _str(String k) => _os[k]?.toString() ?? '';
  bool _asBool(dynamic v) {
    if (v == null)   return false;
    if (v is bool)   return v;
    if (v is int)    return v == 1;
    if (v is String) {
      final s = v.toLowerCase();
      return s == '1' || s == 'true' || s == 'si' || s == 'sí';
    }
    return false;
  }
  dynamic _jsonSafe(String s) {
    try { return jsonDecode(s); } catch (_) { return []; }
  }
}

// ── Widget: Banner de tipo de servicio ────────────────────────────────────
class _ServicioBanner extends StatelessWidget {
  final ServiceRules rules;
  final String?      tipoServicioNombre;
  const _ServicioBanner({required this.rules, this.tipoServicioNombre});

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final nombreReal = (tipoServicioNombre ?? '').trim();
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: c.surface,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: rules.sinTipo ? c.borderStrong : c.border),
      ),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(rules.sinTipo ? Icons.warning_amber_rounded : Icons.rule, size: 18,
            color: c.brandAccent),
        const SizedBox(width: 10),
        Expanded(child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Tipo de Servicio: ${rules.etiquetaLarga}',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13, color: c.textPrimary),
            ),
            if (nombreReal.isNotEmpty && nombreReal != rules.etiquetaLarga)
              Padding(
                padding: const EdgeInsets.only(top: 2),
                child: Text('Asignado por logística: $nombreReal',
                    style: TextStyle(fontSize: 11, color: c.textSecondary)),
              ),
            const SizedBox(height: 6),
            Wrap(spacing: 6, runSpacing: 4, children: [
              if (rules.esRemision)
                _Badge('Remisión — solo datos operativos', c.textPrimary),
              if (rules.esRevisionCeldas)
                _Badge('Revisión de Celdas', c.textPrimary),
              if (rules.tieneCalibracion)
                _Badge('CCA requerido', c.textPrimary),
              if (rules.tieneInspeccion)
                _Badge('Hologramas + DVE', c.textPrimary),
              if (rules.sinTipo)
                _Badge('Sin tipo — sincroniza antes de capturar', c.textSecondary)
              else if (rules.esSoloAjuste && !rules.esRemision && !rules.esRevisionCeldas)
                _Badge('Solo Ajuste — sin CCA ni DVE', c.textSecondary),
            ]),
          ],
        )),
      ]),
    );
  }
}

class _Badge extends StatelessWidget {
  final String text;
  final Color  color;
  const _Badge(this.text, this.color);

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: c.surfaceElevated,
        border: Border.all(color: c.borderStrong),
        borderRadius: BorderRadius.circular(4),
      ),
      child: Text(text, style: TextStyle(fontSize: 10, color: color,
          fontWeight: FontWeight.w700)),
    );
  }
}

// ── Widgets de formulario ─────────────────────────────────────────────────

class _SectionTitle extends StatelessWidget {
  final String text;
  const _SectionTitle(this.text);
  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return Text(text,
        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w800,
            color: c.textSecondary, letterSpacing: 0.5));
  }
}

class _EquipoHistorialAutocomplete extends StatelessWidget {
  final String label;
  final TextEditingController ctrl;
  final FocusNode focusNode;
  final String fieldKey;
  final List<Map<String, dynamic>> historial;
  final List<String> fallbackStrings;
  final String? hint;
  final bool required;
  final bool hasError;
  final ValueChanged<String>? onChanged;
  final ValueChanged<Map<String, dynamic>> onSelectedInstrument;

  const _EquipoHistorialAutocomplete({
    required this.label,
    required this.ctrl,
    required this.focusNode,
    required this.fieldKey,
    required this.historial,
    required this.fallbackStrings,
    required this.onSelectedInstrument,
    this.hint,
    this.required = false,
    this.hasError = false,
    this.onChanged,
  });

  @override
  Widget build(BuildContext context) {
    return RawAutocomplete<Map<String, dynamic>>(
      textEditingController: ctrl,
      focusNode: focusNode,
      displayStringForOption: (opt) => (opt[fieldKey] ?? '').toString(),
      optionsBuilder: (TextEditingValue tev) {
        final q = LocalDbService.normalizarTexto(tev.text);
        final out = <Map<String, dynamic>>[];
        final seen = <String>{};

        for (final inst in historial) {
          final v = (inst[fieldKey] ?? '').toString().trim();
          if (v.isEmpty) continue;
          final blob = LocalDbService.normalizarTexto(
            '${inst['marca']} ${inst['modelo']} ${inst['serie']} ${inst['id_indicador']} ${inst['ubicacion']}',
          );
          if (q.isEmpty || blob.contains(q)) {
            final key = '${inst['marca']}|${inst['modelo']}|${inst['serie']}|${inst['id_indicador']}|${inst['ubicacion']}'.toLowerCase();
            if (seen.add(key)) out.add(inst);
          }
          if (out.length >= 16) break;
        }

        if (out.length < 16 && fallbackStrings.isNotEmpty) {
          for (final s in fallbackStrings) {
            final st = s.trim();
            if (st.isEmpty) continue;
            if (q.isEmpty || LocalDbService.normalizarTexto(st).contains(q)) {
              final key = '$fieldKey:$st'.toLowerCase();
              if (seen.add(key)) {
                out.add({fieldKey: st});
              }
            }
            if (out.length >= 16) break;
          }
        }
        return out;
      },
      onSelected: (Map<String, dynamic> selection) {
        final v = (selection[fieldKey] ?? '').toString().trim();
        if (v.isNotEmpty) ctrl.text = v;
        onSelectedInstrument(selection);
      },
      optionsViewBuilder: (ctx, onSelect, options) {
        final oc = PesaColors.of(ctx);
        return Align(
          alignment: Alignment.topLeft,
          child: Material(
            elevation: 6.0,
            borderRadius: BorderRadius.circular(8),
            color: oc.surface,
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxHeight: 240, maxWidth: 360),
              child: ListView.separated(
                padding: const EdgeInsets.symmetric(vertical: 4),
                shrinkWrap: true,
                itemCount: options.length,
                separatorBuilder: (_, __) => Divider(height: 1, color: oc.divider),
                itemBuilder: (BuildContext context, int index) {
                  final opt = options.elementAt(index);
                  final titleParts = [
                    opt['marca'],
                    opt['modelo'],
                    if ((opt['serie'] ?? '').toString().trim().isNotEmpty) 'SN: ${opt['serie']}',
                    if ((opt['id_indicador'] ?? '').toString().trim().isNotEmpty) 'ID: ${opt['id_indicador']}',
                  ].where((e) => e != null && e.toString().trim().isNotEmpty).join(' • ');
                  final subParts = [
                    if ((opt['ubicacion'] ?? '').toString().trim().isNotEmpty) opt['ubicacion'],
                    if ((opt['capacidad_maxima'] ?? '').toString().trim().isNotEmpty) 'Cap: ${opt['capacidad_maxima']}',
                    if ((opt['division_minima'] ?? '').toString().trim().isNotEmpty) 'd: ${opt['division_minima']}',
                  ].join(' · ');

                  return InkWell(
                    onTap: () => onSelect(opt),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            titleParts.isNotEmpty ? titleParts : (opt[fieldKey] ?? '').toString(),
                            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: oc.textPrimary),
                          ),
                          if (subParts.isNotEmpty)
                            Text(
                              subParts,
                              style: TextStyle(fontSize: 10.5, color: oc.textSecondary),
                            ),
                        ],
                      ),
                    ),
                  );
                },
              ),
            ),
          ),
        );
      },
      fieldViewBuilder: (ctx, controller, fNode, onFieldSubmitted) {
        return TextFormField(
          controller: controller,
          focusNode: fNode,
          onChanged: onChanged,
          decoration: _kInputDeco(ctx, label + (required ? ' *' : ''), hint: hint, hasError: hasError),
          style: const TextStyle(fontSize: 13),
        );
      },
    );
  }
}

class _AutocompleteField extends StatelessWidget {
  final String                label;
  final TextEditingController ctrl;
  final FocusNode             focusNode;
  final List<String>          suggestions;
  final String?               hint;
  final bool                  required;
  final bool                  hasError;
  final ValueChanged<String>? onChanged;
  final ValueChanged<String>? onSelected;

  const _AutocompleteField({
    required this.label,
    required this.ctrl,
    required this.focusNode,
    required this.suggestions,
    this.hint,
    this.required = false,
    this.hasError = false,
    this.onChanged,
    this.onSelected,
  });

  @override
  Widget build(BuildContext context) {
    return RawAutocomplete<String>(
      textEditingController: ctrl,
      focusNode: focusNode,
      optionsBuilder: (TextEditingValue textEditingValue) {
        final query = textEditingValue.text.trim().toLowerCase();
        if (query.isEmpty) {
          return suggestions.take(15);
        }
        return suggestions
            .where((s) => s.toLowerCase().contains(query))
            .take(15);
      },
      onSelected: (String selection) {
        ctrl.text = selection;
        onSelected?.call(selection);
      },
      optionsViewBuilder: (ctx, onSelect, options) {
        final oc = PesaColors.of(ctx);
        return Align(
          alignment: Alignment.topLeft,
          child: Material(
            elevation: 6.0,
            borderRadius: BorderRadius.circular(8),
            color: oc.surface,
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxHeight: 220, maxWidth: 280),
              child: ListView.separated(
                padding: const EdgeInsets.symmetric(vertical: 4),
                shrinkWrap: true,
                itemCount: options.length,
                separatorBuilder: (_, __) => Divider(height: 1, color: oc.divider),
                itemBuilder: (BuildContext context, int index) {
                  final String option = options.elementAt(index);
                  return InkWell(
                    onTap: () => onSelect(option),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                      child: Text(
                        option,
                        style: TextStyle(fontSize: 13, color: oc.textPrimary),
                      ),
                    ),
                  );
                },
              ),
            ),
          ),
        );
      },
      fieldViewBuilder: (ctx, controller, fNode, onFieldSubmitted) {
        return TextFormField(
          controller: controller,
          focusNode: fNode,
          onChanged: onChanged,
          decoration: _kInputDeco(ctx, label + (required ? ' *' : ''), hint: hint, hasError: hasError),
          style: const TextStyle(fontSize: 13),
        );
      },
    );
  }
}

/// Formateador que protege el prefijo del Certificado de Calibración o Dictamen (ej. "CCA.26." / "DVE.26.")
class CcaDvePrefixFormatter extends TextInputFormatter {
  final String defaultPrefix;

  CcaDvePrefixFormatter({required this.defaultPrefix});

  @override
  TextEditingValue formatEditUpdate(
    TextEditingValue oldValue,
    TextEditingValue newValue,
  ) {
    final matchOld = RegExp(r'^(CCA|DVE)\.\d{2}\.').firstMatch(oldValue.text);
    final matchNew = RegExp(r'^(CCA|DVE)\.\d{2}\.').firstMatch(newValue.text);

    String prefix = defaultPrefix;
    if (matchOld != null) {
      prefix = matchOld.group(0)!;
    } else if (matchNew != null) {
      prefix = matchNew.group(0)!;
    }

    if (newValue.text.isEmpty) {
      return TextEditingValue(
        text: prefix,
        selection: TextSelection.collapsed(offset: prefix.length),
      );
    }

    if (newValue.text.startsWith(prefix)) {
      if (newValue.selection.baseOffset < prefix.length) {
        return newValue.copyWith(
          selection: TextSelection.collapsed(offset: prefix.length),
        );
      }
      return newValue;
    }

    String cleanContent = newValue.text.toUpperCase();
    if (cleanContent.startsWith('CCA') || cleanContent.startsWith('DVE')) {
      cleanContent = cleanContent.replaceFirst(RegExp(r'^(CCA|DVE)(\.\d{0,2})?\.?'), '');
    }
    if (cleanContent.isEmpty) {
      if (oldValue.text.startsWith(prefix) &&
          oldValue.text.length > prefix.length &&
          oldValue.selection.baseOffset > prefix.length) {
        cleanContent = oldValue.text.substring(prefix.length);
      }
    }

    final newText = '$prefix$cleanContent';
    final offset = (newValue.selection.baseOffset < prefix.length)
        ? prefix.length
        : (newValue.selection.baseOffset > newText.length ? newText.length : newValue.selection.baseOffset);

    return TextEditingValue(
      text: newText,
      selection: TextSelection.collapsed(offset: offset),
    );
  }
}

class _Field extends StatelessWidget {
  final String                  label;
  final TextEditingController   ctrl;
  final String?                 hint;
  final bool                    required;
  final bool                    hasError;
  final ValueChanged<String>?   onChanged;
  final List<TextInputFormatter>? inputFormatters;
  final TextInputType?          keyboardType;
  final TextCapitalization      textCapitalization;
  const _Field(
    this.label,
    this.ctrl, {
    this.hint,
    this.required = false,
    this.hasError = false,
    this.onChanged,
    this.inputFormatters,
    this.keyboardType,
    this.textCapitalization = TextCapitalization.none,
  });

  @override
  Widget build(BuildContext context) => TextFormField(
    controller: ctrl,
    onChanged: onChanged,
    inputFormatters: inputFormatters,
    keyboardType: keyboardType,
    textCapitalization: textCapitalization,
    decoration: _kInputDeco(context, label + (required ? ' *' : ''), hint: hint, hasError: hasError),
    style: const TextStyle(fontSize: 13),
  );
}

class _NumField extends StatelessWidget {
  final String                  label;
  final TextEditingController   ctrl;
  final ValueChanged<String>?   onChanged;
  final bool                    hasError;
  const _NumField(this.label, this.ctrl, {this.onChanged, this.hasError = false});

  @override
  Widget build(BuildContext context) => TextFormField(
    controller: ctrl,
    onChanged: onChanged,
    keyboardType: const TextInputType.numberWithOptions(decimal: true),
    inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[\d.]'))],
    decoration: _kInputDeco(context, label, hasError: hasError),
    style: const TextStyle(fontSize: 13),
  );
}

class _JiaToggle extends StatelessWidget {
  final String             label;
  final bool               val;
  final ValueChanged<bool> onChanged;
  const _JiaToggle(this.label, this.val, this.onChanged);

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    return GestureDetector(
      onTap: () => onChanged(!val),
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 180),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
        decoration: BoxDecoration(
          color: val ? _kRed : c.surfaceElevated,
          borderRadius: BorderRadius.circular(8),
          border: Border.all(color: val ? _kRed : c.border),
        ),
        child: Text(label, style: TextStyle(
            color: val ? Colors.white : c.textPrimary,
            fontWeight: FontWeight.w800, fontSize: 14)),
      ),
    );
  }
}

InputDecoration _kInputDeco(BuildContext context, String label, {String? hint, bool hasError = false}) {
  final c = PesaColors.of(context);
  final Color errFill = c.isDark ? const Color(0xFF34181D) : const Color(0xFFFFEBEE);
  return InputDecoration(
    labelText: label,
    hintText:  hint,
    hintStyle: TextStyle(color: c.textTertiary, fontSize: 12),
    enabledBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(
        color: hasError ? c.brandAccent : c.borderStrong,
        width: hasError ? 2.0 : 1.0,
      ),
    ),
    border: OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(
        color: hasError ? c.brandAccent : c.borderStrong,
        width: hasError ? 2.0 : 1.0,
      ),
    ),
    focusedBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(color: c.brandAccent, width: 2),
    ),
    isDense:    true,
    filled:     true,
    fillColor:  hasError ? errFill : (c.isDark ? c.surfaceElevated : c.surface),
    contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
  );
}