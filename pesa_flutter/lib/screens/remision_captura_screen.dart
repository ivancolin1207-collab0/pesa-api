// lib/screens/remision_captura_screen.dart
// Pantalla de Remisión Digital (RMA) — Captura de Refacciones y Firmas Obligatorias.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';
import '../widgets/nombre_recibe.dart';
import 'package:open_filex/open_filex.dart';
import 'package:path_provider/path_provider.dart';
import 'package:signature/signature.dart';

import '../services/api_service.dart';
import '../services/firma_tecnico_service.dart';
import '../services/local_db_service.dart';
import '../services/rma_pdf_service.dart';
import '../services/sync_service.dart';
import '../theme/foldable_layout.dart';
import '../theme/pesa_theme.dart';
import '../widgets/cliente_correo_poka_yoke.dart';
import '../widgets/signature_shield.dart';
import '../utils/fechas_trazabilidad.dart';
import '../utils/lote_format_helper.dart';
import '../utils/rma_helper.dart';
import '../utils/signature_png_exporter.dart';
import 'observaciones_bascula_screen.dart';
import 'observaciones_celda_screen.dart';
import 'osoi_form_screen.dart';
import 'osocs_form_screen.dart';
import 'pdf_preview_aprobacion_screen.dart';

class RemisionCapturaScreen extends StatefulWidget {
  final Map<String, dynamic> orden;

  const RemisionCapturaScreen({super.key, required this.orden});

  @override
  State<RemisionCapturaScreen> createState() => _RemisionCapturaScreenState();
}

class _PartidaItem {
  final TextEditingController cantidadCtrl;
  final TextEditingController parteCtrl;
  final TextEditingController descCtrl;
  final TextEditingController serieCtrl;

  _PartidaItem({
    String cantidad = '1',
    String parte = '',
    String desc = '',
    String serie = '',
  })  : cantidadCtrl = TextEditingController(text: cantidad),
        parteCtrl = TextEditingController(text: parte),
        descCtrl = TextEditingController(text: desc),
        serieCtrl = TextEditingController(text: serie);

  void dispose() {
    cantidadCtrl.dispose();
    parteCtrl.dispose();
    descCtrl.dispose();
    serieCtrl.dispose();
  }

  Map<String, dynamic> toMap() => {
        'cantidad': cantidadCtrl.text.trim(),
        'no_parte': parteCtrl.text.trim(),
        'numero_parte': parteCtrl.text.trim(),
        'descripcion': descCtrl.text.trim(),
        'serie': serieCtrl.text.trim(),
        'numero_serie': serieCtrl.text.trim(),
      };
}

class _RemisionCapturaScreenState extends State<RemisionCapturaScreen>
    with SingleTickerProviderStateMixin {
  static const Color _red = PesaColors.brand;

  final List<_PartidaItem> _partidas = [];
  final TextEditingController _observacionesCtrl = TextEditingController();
  final TextEditingController _nombreReceptorCtrl = TextEditingController();
  bool _errNombreRecibe = false;
  final TextEditingController _puestoReceptorCtrl = TextEditingController();

  // BLINDAJE DE FIRMA: tinta negra (#000000) fija sobre fondo blanco (#FFFFFF) incluso en Dark Mode
  final SignatureController _ctrlFirmaTecnico = SignatureController(
    penStrokeWidth: 3,
    penColor: PesaColors.signatureInk,
    exportPenColor: PesaColors.signatureInk,
  );
  final SignatureController _ctrlFirmaCliente = SignatureController(
    penStrokeWidth: 3,
    penColor: PesaColors.signatureInk,
    exportPenColor: PesaColors.signatureInk,
  );

  late final TabController _tabFirmasCtrl;
  late final ClienteCorreoController _correoCtrl = ClienteCorreoController();
  bool _saving = false;
  bool _vistaPreviaAprobada = false;
  bool _prellenadoDesdeOficina = false;
  Uint8List? _firmaTecnicoExistente;

  String get _cleanFolioUpper {
    final raw = (widget.orden['folio'] ?? widget.orden['folio_os'] ?? widget.orden['folio_rma'] ?? '').toString().trim().toUpperCase();
    return raw.startsWith('ENT-') ? raw.substring(4) : raw;
  }

  bool get _esOsoi {
    final folioUpper = _cleanFolioUpper;
    final tipoDocUpper = (widget.orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final tipoUpper = (widget.orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();
    return folioUpper.startsWith('OSOI-') ||
        tipoDocUpper == 'OSOI' ||
        tipoUpper.contains('OSOI') ||
        ((tipoUpper.contains('REVISI') || tipoUpper.contains('OBSERVACION')) && tipoUpper.contains('INDICADOR'));
  }

  bool get _esOsocs {
    final folioUpper = _cleanFolioUpper;
    final tipoDocUpper = (widget.orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final tipoUpper = (widget.orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();
    return folioUpper.startsWith('OSOCS-') ||
        tipoDocUpper == 'OSOCS' ||
        tipoUpper.contains('OSOCS') ||
        tipoUpper.contains('CAJA SUMADORA') ||
        tipoUpper.contains('CAJAS SUMADORAS');
  }

  bool get _esOsocc {
    final folioUpper = _cleanFolioUpper;
    final tipoDocUpper = (widget.orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final tipoUpper = (widget.orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();
    return !_esOsoi && !_esOsocs && (folioUpper.startsWith('OSOCC-') ||
        tipoDocUpper == 'OSOCC' ||
        tipoUpper.contains('OSOCC') ||
        tipoUpper.contains('OBSERVACIONES CELDA') ||
        (tipoUpper.contains('DIAGNOSTICO') && tipoUpper.contains('CELDA')) ||
        (tipoUpper.contains('DIAGNÓSTICO') && tipoUpper.contains('CELDA')));
  }

  bool get _esOsob {
    final folioUpper = _cleanFolioUpper;
    final tipoDocUpper = (widget.orden['tipo_documento'] ?? '').toString().trim().toUpperCase();
    final tipoUpper = (widget.orden['tipo_servicio'] ?? '').toString().trim().toUpperCase();
    return !_esOsoi && !_esOsocs && !_esOsocc && (folioUpper.startsWith('OSOB-') ||
        tipoDocUpper == 'OSOB' ||
        tipoUpper.contains('OSOB') ||
        tipoUpper.contains('OBSERVACION') ||
        (!folioUpper.startsWith('OS-') &&
            !folioUpper.startsWith('RMA-') &&
            !folioUpper.startsWith('RE-') &&
            (tipoUpper.contains('INSPECCION') || tipoUpper.contains('INSPECCIÓN'))));
  }

  @override
  void initState() {
    super.initState();
    _tabFirmasCtrl = TabController(length: 2, vsync: this);
    if (!_esOsoi && !_esOsocs && !_esOsocc && !_esOsob) {
      _cargarDatosIniciales();
      _correoCtrl.inicializarDesdeOrden(widget.orden);
    }
  }

  @override
  void dispose() {
    for (final p in _partidas) {
      p.dispose();
    }
    _observacionesCtrl.dispose();
    _nombreReceptorCtrl.dispose();
    _puestoReceptorCtrl.dispose();
    _ctrlFirmaTecnico.dispose();
    _ctrlFirmaCliente.dispose();
    _tabFirmasCtrl.dispose();
    _correoCtrl.dispose();
    super.dispose();
  }

  void _cargarDatosIniciales() async {
    final o = widget.orden;
    final folioInit = (o['folio_os'] ?? o['folio_rma'] ?? '').toString().trim();
    Map<String, dynamic>? draft;
    if (folioInit.isNotEmpty) {
      try {
        draft = await LocalDbService.instance.getDraft(folioInit);
      } catch (_) {}
    }

    // 1. Cargar observaciones previas (nunca truncar por "" y respetar prioridad datos_tecnicos_json / servidor)
    final obsInit = RmaHelper.resolverObservacionesRma(o, existente: draft);
    _observacionesCtrl.text = obsInit;

    // 2. Cargar receptor previo
    _nombreReceptorCtrl.text =
        (o['firma_cliente_nombre'] ?? o['nombre_ing'] ?? '').toString();
    _puestoReceptorCtrl.text = (o['puesto_ing'] ?? '').toString();

    // 3. Cargar refacciones / partidas (soporta solo N° Serie + todos los fallbacks JSON y borrador)
    final List<Map<String, dynamic>> listaPartidas = RmaHelper.extraerPartidasRma(
      o,
      draft: draft,
    );
    _prellenadoDesdeOficina = RmaHelper.tieneDatosRmaPrellenados(o);

    if (listaPartidas.isNotEmpty) {
      _partidas.clear();
      for (final item in listaPartidas) {
        final desc = (item['descripcion'] ?? '').toString().trim();
        final np = (item['no_parte'] ?? item['numero_parte'] ?? '').toString().trim();
        final serie = (item['serie'] ?? item['numero_serie'] ?? '').toString().trim();
        final cant = (item['cantidad'] ?? '1').toString().trim();

        if (desc.isEmpty && np.isEmpty && serie.isEmpty) continue;

        _partidas.add(_PartidaItem(
          cantidad: cant.isNotEmpty ? cant : '1',
          parte: np,
          desc: desc,
          serie: serie,
        ));
      }
    }

    // Si no hay partidas previas válidas, agregamos una vacía por defecto
    if (_partidas.isEmpty) {
      _partidas.add(_PartidaItem());
    }

    // 4. Cargar firma guardada del técnico (en Modo Recabar Firma NUNCA usar perfil del recabador)
    final bool modoRecabar = SyncService.esModoRecabarFirmaParaUsuario(o);
    if (!modoRecabar) {
      try {
        final username = (o['tecnico_username'] ?? o['tecnico'] ?? '').toString();
        final savedFirmaTec = await FirmaTecnicoService.instance.getFirma(username);
        if (savedFirmaTec != null && savedFirmaTec.isNotEmpty) {
          final clean = savedFirmaTec.contains(',')
              ? savedFirmaTec.split(',').last
              : savedFirmaTec;
          setState(() {
            _firmaTecnicoExistente = base64Decode(clean);
          });
        }
      } catch (_) {}
    }

    // Cargar firmas previas de la orden si existen (o bajo demanda si es Modo Recabar Firma)
    String? origSig = o['firma_tecnico']?.toString().trim();
    if (modoRecabar && (origSig == null || origSig.length <= 50)) {
      final f = (o['folio_os'] ?? o['folio_rma'] ?? '').toString().trim();
      if (f.isNotEmpty) {
        try {
          final srv = await ApiService.instance.obtenerFirmaTecnicoOrden(f);
          final s = (srv?['firma_tecnico'] ?? '').toString().trim();
          if (s.length > 50) {
            origSig = s;
            await LocalDbService.instance.actualizarFirmaTecnicoLocal(f, s);
          }
        } catch (_) {}
      }
    }
    if (origSig != null && origSig.isNotEmpty) {
      try {
        final raw = origSig.contains(',')
            ? origSig.split(',').last
            : origSig;
        setState(() {
          _firmaTecnicoExistente = base64Decode(raw);
        });
      } catch (_) {}
    }

    if (mounted) setState(() {});
  }

  void _agregarPartida() {
    setState(() {
      _partidas.add(_PartidaItem());
    });
  }

  Future<void> _guardarPendienteDeFirmaRma() async {
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio_rma'] ?? '').toString().trim();
    if (folio.isEmpty) return;
    setState(() => _saving = true);
    try {
      String? firmaTecB64;
      if (_ctrlFirmaTecnico.isNotEmpty) {
        final b = await exportSignatureToCleanPng(_ctrlFirmaTecnico);
        if (b != null && b.isNotEmpty) firmaTecB64 = base64Encode(b);
      } else if (_firmaTecnicoExistente != null && _firmaTecnicoExistente!.isNotEmpty) {
        firmaTecB64 = base64Encode(_firmaTecnicoExistente!);
      }
      final itemsRaw = _partidas.map((p) => p.toMap()).toList();
      final items = RmaHelper.normalizarPartidasRma(itemsRaw);
      final obsPend = _observacionesCtrl.text.trim();
      final dtMerged = RmaHelper.mergeDatosTecnicosJsonRma(
        widget.orden['datos_tecnicos_json'],
        partidas: items,
        observaciones: obsPend,
        folio: folio,
        nombreReceptor: _nombreReceptorCtrl.text.trim(),
        puestoReceptor: _puestoReceptorCtrl.text.trim(),
      );
      final payload = <String, dynamic>{
        'observaciones': obsPend,
        'observaciones_tecnico': obsPend,
        'partidas': items,
        'refacciones': items,
        'items': items,
        'datos_tecnicos_json': dtMerged,
        if (firmaTecB64 != null) 'firma_tecnico': firmaTecB64,
      };
      final synced = await context.read<SyncService>().guardarPendienteFirmaYSincronizar(
            folio: folio,
            payload: payload,
          );
      if (!mounted) return;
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
      if (mounted) setState(() => _saving = false);
    }
  }

  void _eliminarPartida(int index) {
    if (_partidas.length <= 1) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Debe existir al menos una partida.')),
      );
      return;
    }
    setState(() {
      final removed = _partidas.removeAt(index);
      removed.dispose();
    });
  }

  Future<void> _guardarBorrador() async {
    final localId = widget.orden['local_id'] as int? ?? 0;
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio_rma'] ?? '').toString();

    final draft = {
      'items': _partidas.map((p) => p.toMap()).toList(),
      'partidas': _partidas.map((p) => p.toMap()).toList(),
      'refacciones': _partidas.map((p) => p.toMap()).toList(),
      'observaciones': _observacionesCtrl.text.trim(),
      'nombre_ing': _nombreReceptorCtrl.text.trim(),
      'puesto_ing': _puestoReceptorCtrl.text.trim(),
    };

    await LocalDbService.instance.saveDraft(folio, draft);
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: Colors.teal,
          content: Text('Borrador de Remisión guardado localmente.'),
        ),
      );
    }
  }

  Future<void> _abrirVistaPreviaRma() async {
    final itemsValidos = _partidas
        .map((p) => p.toMap())
        .where((m) => (m['descripcion'] as String).isNotEmpty || (m['no_parte'] as String).isNotEmpty)
        .toList();

    if (itemsValidos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: _red,
          content: Text('Agrega al menos una partida con descripción antes de la vista previa.'),
        ),
      );
      return;
    }

    String? firmaTecB64;
    if (_ctrlFirmaTecnico.isNotEmpty) {
      final bytes = await exportSignatureToCleanPng(_ctrlFirmaTecnico);
      if (bytes != null) firmaTecB64 = base64Encode(bytes);
    } else if (_firmaTecnicoExistente != null) {
      firmaTecB64 = base64Encode(_firmaTecnicoExistente!);
    }

    if (firmaTecB64 == null || firmaTecB64.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: _red,
          content: Text('La Firma del Técnico Asignado es obligatoria antes de la vista previa.'),
        ),
      );
      _tabFirmasCtrl.animateTo(0);
      return;
    }

    setState(() => _saving = true);
    try {
      final folio = (widget.orden['folio_os'] ?? widget.orden['folio_rma'] ?? 'RMA').toString();
      final ordenPreview = Map<String, dynamic>.from(widget.orden);
      ordenPreview['firma_cliente_nombre'] = _nombreReceptorCtrl.text.trim();
      ordenPreview['puesto_ing'] = _puestoReceptorCtrl.text.trim();
      ordenPreview['observaciones'] = _observacionesCtrl.text.trim();

      final previewBytes = await RmaPdfService.generate(
        rmaData: ordenPreview,
        items: itemsValidos,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: null,
        observaciones: _observacionesCtrl.text.trim(),
        modoPreviewSinFirma: true,
      );
      if (!mounted) return;
      setState(() => _saving = false);

      final aprobado = await PdfPreviewAprobacionScreen.mostrar(
        context,
        folio: folio,
        pdfBytes: previewBytes,
        tipoDocumento: 'Remisión de Material (RMA)',
      );
      if (aprobado && mounted) {
        setState(() => _vistaPreviaAprobada = true);
        _tabFirmasCtrl.animateTo(1);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _saving = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(backgroundColor: _red, content: Text('Error generando vista previa RMA: $e')),
        );
      }
    }
  }

  Future<void> _finalizarRemision() async {
    if (!_vistaPreviaAprobada) {
      await _abrirVistaPreviaRma();
      return;
    }
    // 1. Validar partidas
    final itemsValidos = _partidas
        .map((p) => p.toMap())
        .where((m) =>
            (m['descripcion'] as String).isNotEmpty ||
            (m['no_parte'] as String).isNotEmpty ||
            (m['serie'] as String).isNotEmpty)
        .toList();

    if (itemsValidos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: _red,
          content: Text('Agrega al menos una partida con descripción, N° parte o serie.'),
        ),
      );
      return;
    }

    // 2. Validar firma del técnico
    String? firmaTecB64;
    if (_ctrlFirmaTecnico.isNotEmpty) {
      final bytes = await exportSignatureToCleanPng(_ctrlFirmaTecnico);
      if (bytes != null) firmaTecB64 = base64Encode(bytes);
    } else if (_firmaTecnicoExistente != null) {
      firmaTecB64 = base64Encode(_firmaTecnicoExistente!);
    }

    if (firmaTecB64 == null || firmaTecB64.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: _red,
          content: Text('La Firma del Técnico Asignado es obligatoria.'),
        ),
      );
      _tabFirmasCtrl.animateTo(0);
      return;
    }

    // 3. Validar receptor, correo poka-yoke y firma del cliente
    final nombreReceptor = _nombreReceptorCtrl.text.trim();
    if (!exigirNombreRecibe(context, nombreReceptor)) {
      setState(() => _errNombreRecibe = true);
      _tabFirmasCtrl.animateTo(1);
      return;
    }

    if (!_correoCtrl.isValido) {
      _tabFirmasCtrl.animateTo(1);
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          backgroundColor: _red,
          content: Text(kMsgPokaYokeCorreo),
        ),
      );
      return;
    }

    String? firmaCliB64;
    if (_ctrlFirmaCliente.isNotEmpty) {
      final bytes = await exportSignatureToCleanPng(_ctrlFirmaCliente);
      if (bytes != null) firmaCliB64 = base64Encode(bytes);
    }

    // Firma del cliente/receptor OPCIONAL (si no puede firmar en pantalla); el nombre es obligatorio.

    setState(() => _saving = true);

    try {
      final localId = widget.orden['local_id'] as int? ?? 0;
      final folio = (widget.orden['folio_os'] ?? widget.orden['folio_rma'] ?? 'RMA').toString();

      final String fechaEjecucionHoy = DateFormat('yyyy-MM-dd').format(DateTime.now());
      final String fechaServFinal = resolverFechaServicioPreservada(widget.orden, fallback: fechaEjecucionHoy);
      final String fechaCierreIso = DateTime.now().toIso8601String();
      final String firmadoAtIso = capturarFirmadoAtIsoLocal();

      final ordenMutable = Map<String, dynamic>.from(widget.orden);
      ordenMutable['fecha_creacion_logistica'] = ordenMutable['fecha_creacion_logistica'] ?? ordenMutable['fecha'];
      ordenMutable['fecha'] = fechaServFinal;
      ordenMutable['fecha_servicio'] = fechaServFinal;
      ordenMutable['fecha_cierre'] = fechaCierreIso;
      ordenMutable['firmado_at'] = firmadoAtIso;
      ordenMutable['fecha_conclusion'] = firmadoAtIso;
      ordenMutable['firma_cliente_nombre'] = nombreReceptor;
      ordenMutable['puesto_ing'] = _puestoReceptorCtrl.text.trim();
      final String obsFinal = _observacionesCtrl.text.trim();
      final String dtMergedStr = RmaHelper.mergeDatosTecnicosJsonRma(
        ordenMutable['datos_tecnicos_json'],
        partidas: itemsValidos,
        observaciones: obsFinal,
        folio: folio,
        nombreReceptor: nombreReceptor,
        puestoReceptor: _puestoReceptorCtrl.text.trim(),
      );
      ordenMutable['observaciones'] = obsFinal;
      ordenMutable['observaciones_tecnico'] = obsFinal;
      ordenMutable['partidas'] = itemsValidos;
      ordenMutable['refacciones'] = itemsValidos;
      ordenMutable['items'] = itemsValidos;
      ordenMutable['datos_tecnicos_json'] = dtMergedStr;
      final String loteIdRma = (widget.orden['id_lote'] ?? widget.orden['lote'] ?? '').toString().trim();
      final String correoCapturado = await _correoCtrl.persistirEnOrdenYLote(
        folio: folio,
        loteId: loteIdRma,
        ordenMutable: ordenMutable,
      );
      if (loteIdRma.isNotEmpty && nombreReceptor.isNotEmpty) {
        LoteSession.registrarResponsable(loteIdRma, nombreReceptor, puesto: _puestoReceptorCtrl.text.trim());
      }
      final rmaData = ordenMutable;

      widget.orden['fecha'] = fechaServFinal;
      widget.orden['fecha_servicio'] = fechaServFinal;
      widget.orden['fecha_cierre'] = fechaCierreIso;
      widget.orden['firmado_at'] = firmadoAtIso;
      widget.orden['fecha_conclusion'] = firmadoAtIso;
      widget.orden['observaciones'] = obsFinal;
      widget.orden['partidas'] = itemsValidos;
      widget.orden['datos_tecnicos_json'] = dtMergedStr;

      // Preservar fecha_servicio real y registrar fecha_conclusion al firmar
      await LocalDbService.instance.actualizarFechaEjecucionAlFinalizar(
        folio,
        fechaServFinal,
        localId: localId,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: ordenMutable['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );

      // Invalidar cualquier PDF anterior en caché local antes de emitir el definitivo
      await LocalDbService.instance.invalidarPdfLocal(folio);

      // Generar PDF
      final pdfBytes = await RmaPdfService.generate(
        rmaData: rmaData,
        items: itemsValidos,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: firmaCliB64,
        observaciones: _observacionesCtrl.text.trim(),
        modoPreviewSinFirma: false,
      );

      // Guardar PDF en disco local
      final dir = await getApplicationDocumentsDirectory();
      final pdfDir = Directory('${dir.path}/pdfs');
      if (!await pdfDir.exists()) await pdfDir.create(recursive: true);
      final pdfPath = '${pdfDir.path}/${sanitizarFolioArchivo(folio)}.pdf';
      final file = File(pdfPath);
      await file.writeAsBytes(pdfBytes, flush: true);

      final pdfB64 = base64Encode(pdfBytes);

      // Guardar firmas y estado cerrado en SQLite local
      await LocalDbService.instance.saveFirmas(
        localId: localId,
        folio: folio,
        firmaTecBase64: firmaTecB64,
        firmaCliBase64: firmaCliB64 ?? '',
        nombreIng: nombreReceptor,
        puestoIng: _puestoReceptorCtrl.text.trim(),
        correoCliente: correoCapturado.isNotEmpty ? correoCapturado : null,
        fechaEjecucion: fechaServFinal,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: ordenMutable['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );

      // Subir al servidor si hay conexión
      bool subio = false;
      try {
        subio = await ApiService.instance.uploadPdf(
          folio,
          file,
          osId: localId,
          data: {
            'tipo_documento': 'RMA',
            'fecha': fechaServFinal,
            'fecha_servicio': fechaServFinal,
            'fecha_cierre': fechaCierreIso,
            'firmado_at': firmadoAtIso,
            'fecha_conclusion': firmadoAtIso,
            'items': itemsValidos,
            'partidas': itemsValidos,
            'refacciones': itemsValidos,
            'observaciones': obsFinal,
            'observaciones_tecnico': obsFinal,
            'datos_tecnicos_json': dtMergedStr,
            'nombre_receptor': nombreReceptor,
            'puesto_receptor': _puestoReceptorCtrl.text.trim(),
            'firma_cliente_nombre': nombreReceptor,
            'firma_tecnico': firmaTecB64,
            if (firmaCliB64 != null && firmaCliB64.isNotEmpty) 'firma_cliente': firmaCliB64,
            'correo_cliente': correoCapturado,
            'correo_destino': correoCapturado,
          },
        );
      } catch (_) {}

      try {
        final db = await LocalDbService.instance.database;
        await db.rawUpdate(
          'UPDATE ordenes_servicio SET partidas = ?, observaciones = ?, datos_tecnicos_json = ?, tipo_documento = ?, fecha = ? WHERE folio_os = ? OR folio = ?',
          [jsonEncode(itemsValidos), obsFinal, dtMergedStr, 'RMA', fechaServFinal, folio, folio],
        );
      } catch (_) {}

      await LocalDbService.instance.savePdfPath(
        localId,
        pdfPath,
        folio: folio,
        pdfB64: pdfB64,
        isOnline: subio,
        uploadOk: subio,
        fechaEjecucion: fechaServFinal,
        fechaCierre: fechaCierreIso,
        fechaCreacionLogistica: ordenMutable['fecha_creacion_logistica']?.toString(),
        firmadoAt: firmadoAtIso,
      );

      if (mounted) {
        try {
          context.read<SyncService>().updateLocalOrder(folio, {
            'fecha': fechaServFinal,
            'fecha_servicio': fechaServFinal,
            'fecha_cierre': fechaCierreIso,
            'firmado_at': firmadoAtIso,
            'fecha_conclusion': firmadoAtIso,
            'pdf_path_local': pdfPath,
            'estado': 'COMPLETADA_DIGITAL',
            'estatus': 'Cerrado',
            'sync_check_status': subio ? 'SUBIDA_SERVIDOR' : 'PENDIENTE_SUBIDA',
            'sync_status': subio ? 'SINCRONIZADO' : 'PENDIENTE',
          });
        } catch (_) {}
      }

      if (mounted) {
        setState(() => _saving = false);
        _mostrarDialogoExito(pdfPath, folio);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _saving = false);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(backgroundColor: _red, content: Text('Error al generar remisión: $e')),
        );
      }
    }
  }

  void _mostrarDialogoExito(String pdfPath, String folio) {
    showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        title: Row(
          children: const [
            Icon(Icons.check_circle_rounded, color: Colors.green, size: 28),
            SizedBox(width: 8),
            Text('Remisión Finalizada', style: TextStyle(fontWeight: FontWeight.bold)),
          ],
        ),
        content: Text(
          'El documento $folio fue generado y firmado exitosamente en formato oficial calca.',
        ),
        actions: [
          TextButton.icon(
            onPressed: () {
              Navigator.pop(ctx);
              OpenFilex.open(pdfPath);
            },
            icon: const Icon(Icons.picture_as_pdf_outlined),
            label: const Text('Ver PDF'),
          ),
          ElevatedButton(
            style: ElevatedButton.styleFrom(
              backgroundColor: _red,
              foregroundColor: Colors.white,
            ),
            onPressed: () {
              Navigator.pop(ctx);
              Navigator.pop(context, true);
            },
            child: const Text('Volver al Listado'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_esOsoi) {
      return OsoiFormScreen(orden: widget.orden);
    }
    if (_esOsocs) {
      return OsocsFormScreen(orden: widget.orden);
    }
    if (_esOsocc) {
      return ObservacionesCeldaScreen(orden: widget.orden);
    }
    if (_esOsob) {
      return ObservacionesBasculaScreen(orden: widget.orden);
    }
    final c = PesaColors.of(context);
    final folio = (widget.orden['folio_os'] ?? widget.orden['folio'] ?? widget.orden['folio_rma'] ?? 'RMA').toString();
    final cliente = (widget.orden['cliente'] ?? widget.orden['cliente_nombre'] ?? '').toString();
    final direccion = (widget.orden['direccion'] ?? widget.orden['sucursal'] ?? '').toString();
    final tecnico = (widget.orden['tecnico'] ?? widget.orden['tecnico_nombre'] ?? '').toString();

    final bool cover = isCoverScreen(context);

    Widget buildFirmaTecContent() {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Entregado por: ${tecnico.isNotEmpty ? tecnico : "Técnico PESA"}',
            style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: c.textPrimary),
          ),
          const SizedBox(height: 6),
          SizedBox(
            height: 150,
            width: double.infinity,
            child: Container(
              decoration: BoxDecoration(
                border: Border.all(color: c.borderStrong),
                borderRadius: BorderRadius.circular(8),
                color: PesaColors.signatureCanvas,
              ),
              child: _firmaTecnicoExistente != null && _ctrlFirmaTecnico.isEmpty
                  ? Stack(
                      children: [
                        Center(child: Image.memory(_firmaTecnicoExistente!)),
                        Positioned(
                          top: 4,
                          right: 4,
                          child: OutlinedButton(
                            style: OutlinedButton.styleFrom(
                              backgroundColor: Colors.white,
                              foregroundColor: PesaColors.signatureInk,
                              side: const BorderSide(color: PesaColors.borderStrong),
                              minimumSize: const Size(0, 32),
                              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                            ),
                            onPressed: () {
                              setState(() => _firmaTecnicoExistente = null);
                            },
                            child: const Text('Re-firmar', style: TextStyle(fontSize: 11)),
                          ),
                        ),
                      ],
                    )
                  : ClipRRect(
                      borderRadius: BorderRadius.circular(8),
                      child: SignatureGestureShield(
                        child: Signature(
                          controller: _ctrlFirmaTecnico,
                          backgroundColor: PesaColors.signatureCanvas,
                        ),
                      ),
                    ),
            ),
          ),
          Align(
            alignment: Alignment.centerRight,
            child: TextButton.icon(
              onPressed: () => _ctrlFirmaTecnico.clear(),
              icon: const Icon(Icons.clear, size: 16),
              label: const Text('Limpiar Trazo'),
            ),
          ),
        ],
      );
    }

    Widget buildFirmaCliContent() {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          FoldableTwoColumn(
            horizontalGap: 8,
            verticalGap: 8,
            first: TextFormField(
              controller: _nombreReceptorCtrl,
              onChanged: (_) {
                if (_errNombreRecibe) setState(() => _errNombreRecibe = false);
              },
              decoration: InputDecoration(
                errorText: _errNombreRecibe ? kMsgNombreRecibeObligatorio : null,
                labelText: 'Nombre de quien recibe *',
                isDense: true,
                border: const OutlineInputBorder(),
              ),
            ),
            second: TextFormField(
              controller: _puestoReceptorCtrl,
              decoration: const InputDecoration(
                labelText: 'Puesto / Cargo',
                isDense: true,
                border: OutlineInputBorder(),
              ),
            ),
          ),
          const SizedBox(height: 10),
          ClienteCorreoPokaYokeCard(
            controller: _correoCtrl,
            loteId: (widget.orden['id_lote'] ?? widget.orden['lote'])?.toString(),
          ),
          SizedBox(
            height: 150,
            width: double.infinity,
            child: Container(
              decoration: BoxDecoration(
                border: Border.all(color: c.borderStrong),
                borderRadius: BorderRadius.circular(8),
                color: PesaColors.signatureCanvas,
              ),
              child: ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: SignatureGestureShield(
                  child: Signature(
                    controller: _ctrlFirmaCliente,
                    backgroundColor: PesaColors.signatureCanvas,
                  ),
                ),
              ),
            ),
          ),
          Align(
            alignment: Alignment.centerRight,
            child: TextButton.icon(
              onPressed: () => _ctrlFirmaCliente.clear(),
              icon: const Icon(Icons.clear, size: 16),
              label: const Text('Limpiar Trazo'),
            ),
          ),
        ],
      );
    }

    return Scaffold(
      backgroundColor: c.canvas,
      appBar: AppBar(
        backgroundColor: c.surface,
        foregroundColor: c.textPrimary,
        elevation: 0,
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(1),
          child: Divider(height: 1, color: c.border),
        ),
        title: Text(
          'Remisión de Material ($folio)',
          style: TextStyle(fontWeight: FontWeight.w700, fontSize: 16, color: c.textPrimary),
        ),
        actions: [
          TextButton.icon(
            onPressed: _saving ? null : _guardarBorrador,
            icon: Icon(Icons.save_outlined, color: c.textSecondary, size: 18),
            label: Text('Borrador', style: TextStyle(color: c.textPrimary)),
          ),
          const SizedBox(width: 8),
        ],
      ),
      bottomNavigationBar: AnimatedBuilder(
        animation: _correoCtrl,
        builder: (context, _) => SafeArea(
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            decoration: BoxDecoration(
              color: c.surface,
              border: Border(top: BorderSide(color: c.border)),
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_vistaPreviaAprobada) ...[
                  ClienteCorreoLockBanner(controller: _correoCtrl),
                  Row(
                    children: [
                      OutlinedButton.icon(
                        onPressed: _saving ? null : _abrirVistaPreviaRma,
                        icon: const Icon(Icons.preview_outlined, size: 18),
                        label: const Text('Vista Previa'),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: c.textPrimary,
                          side: BorderSide(color: c.borderStrong),
                          minimumSize: const Size(0, 48),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: ElevatedButton.icon(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: _red,
                            foregroundColor: Colors.white,
                            minimumSize: const Size.fromHeight(48),
                            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                          ),
                          onPressed: (_saving || !_correoCtrl.isValido) ? null : _finalizarRemision,
                          icon: _saving
                              ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2))
                              : const Icon(Icons.assignment_turned_in_rounded),
                          label: Text(
                            _saving ? 'Generando PDF Final...' : 'Confirmar Firma y Finalizar',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
                          ),
                        ),
                      ),
                    ],
                  ),
                ] else ...[
                  ElevatedButton.icon(
                    style: ElevatedButton.styleFrom(
                      backgroundColor: _red,
                      foregroundColor: Colors.white,
                      minimumSize: const Size.fromHeight(48),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                    ),
                    onPressed: _saving ? null : _abrirVistaPreviaRma,
                    icon: _saving
                        ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(color: Colors.white, strokeWidth: 2))
                        : const Icon(Icons.preview_outlined),
                    label: Text(
                      _saving
                          ? 'Preparando Vista Previa...'
                          : (SyncService.esModoRecabarFirmaParaUsuario(widget.orden)
                              ? 'Abrir Vista Previa y Recabar Firma'
                              : 'Revisar Vista Previa (Sin Firma)'),
                      style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 15),
                    ),
                  ),
                  if (!SyncService.esModoRecabarFirmaParaUsuario(widget.orden)) ...[
                    const SizedBox(height: 8),
                    OutlinedButton.icon(
                      style: OutlinedButton.styleFrom(
                        foregroundColor: c.textPrimary,
                        backgroundColor: c.surface,
                        side: BorderSide(color: c.borderStrong),
                        minimumSize: const Size.fromHeight(44),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      onPressed: _saving ? null : _guardarPendienteDeFirmaRma,
                      icon: Icon(Icons.schedule_send_outlined, size: 17, color: c.dotAmber),
                      label: const Text(
                        'Guardar Pendiente de Firma (Cliente ausente)',
                        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ],
                ],
              ],
            ),
          ),
        ),
      ),
      body: SigningScrollLock(
        builder: (ctx, physics, _) => ListView(
          physics: physics,
          padding: EdgeInsets.all(foldableHorizontalPadding(ctx)),
          children: [
          // ── Tarjeta de Datos Generales ──────────────────────────────────
          Card(
            color: c.surface,
            elevation: 0,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: c.border),
            ),
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Text(
                        'FOLIO: $folio',
                        style: TextStyle(fontWeight: FontWeight.bold, fontSize: 15, color: c.brandAccent),
                      ),
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                        decoration: BoxDecoration(
                          color: c.surfaceMuted,
                          borderRadius: BorderRadius.circular(8),
                          border: Border.all(color: c.border),
                        ),
                        child: Text(
                          'RMA DIGITAL',
                          style: TextStyle(color: c.brandAccent, fontWeight: FontWeight.w700, fontSize: 11),
                        ),
                      ),
                    ],
                  ),
                  Divider(height: 20, color: c.border),
                  _buildMetaRow(c, 'Cliente', cliente),
                  const SizedBox(height: 6),
                  _buildMetaRow(c, 'Dirección / Sucursal', direccion),
                  const SizedBox(height: 6),
                  _buildMetaRow(c, 'Técnico Asignado', tecnico),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),

          if (_prellenadoDesdeOficina) ...[
            Container(
              margin: const EdgeInsets.only(bottom: 12),
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
              decoration: BoxDecoration(
                color: c.surfaceElevated,
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: c.borderStrong),
              ),
              child: Row(
                children: [
                  Icon(Icons.info_outline_rounded, size: 17, color: c.brandAccent),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'Datos prellenados desde oficina — revisa y complementa.',
                      style: TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w600,
                        color: c.textPrimary,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],

          // ── Sección de Refacciones / Partidas ────────────────────────────
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'PARTIDAS / REFACCIONES A ENTREGAR',
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: c.textPrimary, letterSpacing: 0.5),
              ),
              ElevatedButton.icon(
                style: ElevatedButton.styleFrom(
                  backgroundColor: c.isDark ? c.elevated : PesaColors.textPrimary,
                  foregroundColor: Colors.white,
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                ),
                onPressed: _agregarPartida,
                icon: const Icon(Icons.add, size: 16),
                label: const Text('Agregar Partida', style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold)),
              ),
            ],
          ),
          const SizedBox(height: 10),

          ..._partidas.asMap().entries.map((entry) {
            final idx = entry.key;
            final item = entry.value;
            return Card(
              color: c.surface,
              elevation: 0,
              margin: const EdgeInsets.only(bottom: 12),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(10),
                side: BorderSide(color: c.border),
              ),
              child: Padding(
                padding: const EdgeInsets.all(12),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text(
                          'Partida #${idx + 1}',
                          style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: c.brandAccent),
                        ),
                        IconButton(
                          icon: Icon(Icons.delete_outline_rounded, color: c.dotRed),
                          onPressed: () => _eliminarPartida(idx),
                          tooltip: 'Eliminar partida',
                          constraints: const BoxConstraints(),
                          padding: EdgeInsets.zero,
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        SizedBox(
                          width: 80,
                          child: TextFormField(
                            controller: item.cantidadCtrl,
                            keyboardType: TextInputType.number,
                            decoration: const InputDecoration(
                              labelText: 'Cant. *',
                              isDense: true,
                              border: OutlineInputBorder(),
                            ),
                          ),
                        ),
                        const SizedBox(width: 8),
                        Expanded(
                          child: TextFormField(
                            controller: item.parteCtrl,
                            decoration: const InputDecoration(
                              labelText: 'N° de Parte (opcional)',
                              isDense: true,
                              border: OutlineInputBorder(),
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    TextFormField(
                      controller: item.descCtrl,
                      decoration: const InputDecoration(
                        labelText: 'Descripción del Material / Refacción *',
                        isDense: true,
                        border: OutlineInputBorder(),
                      ),
                    ),
                    const SizedBox(height: 8),
                    TextFormField(
                      controller: item.serieCtrl,
                      decoration: const InputDecoration(
                        labelText: 'N° de Serie (opcional)',
                        isDense: true,
                        border: OutlineInputBorder(),
                      ),
                    ),
                  ],
                ),
              ),
            );
          }),

          // ── Observaciones Generales ─────────────────────────────────────
          const SizedBox(height: 8),
          Card(
            color: c.surface,
            elevation: 0,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: c.border),
            ),
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'OBSERVACIONES GENERALES',
                    style: TextStyle(fontWeight: FontWeight.bold, fontSize: 12, color: c.textPrimary),
                  ),
                  const SizedBox(height: 8),
                  TextFormField(
                    controller: _observacionesCtrl,
                    maxLines: 3,
                    decoration: const InputDecoration(
                      hintText: 'Anotaciones adicionales sobre la entrega, estado de los componentes, etc.',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),

          // ── Sección de Firmas Obligatorias ──────────────────────────────
          Card(
            color: c.surface,
            elevation: 0,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: c.border),
            ),
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(Icons.draw_rounded, color: c.brandAccent, size: 20),
                      const SizedBox(width: 8),
                      Text(
                        'FIRMAS OBLIGATORIAS DE ENTREGA',
                        style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: c.textPrimary),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  if (cover) ...[
                    TabBar(
                      controller: _tabFirmasCtrl,
                      labelColor: c.brandAccent,
                      unselectedLabelColor: c.textSecondary,
                      indicatorColor: c.brandAccent,
                      tabs: const [
                        Tab(icon: Icon(Icons.engineering_rounded), text: '1. Técnico *'),
                        Tab(icon: Icon(Icons.person_pin_rounded), text: '2. Cliente *'),
                      ],
                    ),
                    SizedBox(
                      height: 330,
                      child: TabBarView(
                        controller: _tabFirmasCtrl,
                        physics: const NeverScrollableScrollPhysics(),
                        children: [
                          Padding(padding: const EdgeInsets.only(top: 12), child: buildFirmaTecContent()),
                          Padding(padding: const EdgeInsets.only(top: 12), child: buildFirmaCliContent()),
                        ],
                      ),
                    ),
                  ] else
                    FoldableTwoColumn(
                      horizontalGap: 16,
                      verticalGap: 12,
                      first: buildFirmaTecContent(),
                      second: buildFirmaCliContent(),
                    ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 30),
        ],
        ),
      ),
    );
  }

  Widget _buildMetaRow(PesaPalette c, String label, String value) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
          width: 140,
          child: Text(
            label,
            style: TextStyle(fontSize: 12, color: c.textSecondary, fontWeight: FontWeight.w600),
          ),
        ),
        Expanded(
          child: Text(
            value.isNotEmpty ? value : '—',
            style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: c.textPrimary),
          ),
        ),
      ],
    );
  }
}
