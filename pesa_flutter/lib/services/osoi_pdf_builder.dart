import 'dart:convert';
import 'dart:typed_data';
import 'package:flutter/services.dart' show rootBundle;
import 'package:pdf/pdf.dart';
import 'package:pdf/widgets.dart' as pw;
import '../utils/fechas_trazabilidad.dart';
import '../utils/osoi_helper.dart';
import '../utils/signature_png_exporter.dart';

typedef OsoiPageThemeBuilder = pw.PageTheme Function({
  required Map<String, dynamic> osData,
  required pw.EdgeInsets margin,
  PdfPageFormat pageFormat,
});

const _kRed = PdfColor.fromInt(0xFFC8102E);
const _kDark = PdfColor.fromInt(0xFF1F2937);
const _kBlack = PdfColors.black;
const _kWhite = PdfColors.white;
const _kGray = PdfColor.fromInt(0xFF777777);
const _kGrayD = PdfColor.fromInt(0xFF555555);
const _kBorder = PdfColor.fromInt(0xFFD1D5DB);
const _kBgMuted = PdfColor.fromInt(0xFFF9FAFB);

String _str(Map<String, dynamic> m, String k, [String def = '']) {
  final v = m[k];
  if (v == null) return def;
  final s = v.toString().trim();
  if (s.isEmpty || s.toLowerCase() == 'null' || s.toLowerCase() == 'none') {
    return def;
  }
  return s;
}

({PdfColor fg, PdfColor bg, PdfColor bd}) _dictamenStyle(String dictamen) {
  final up = dictamen.toUpperCase();
  if (up.contains('DAÑAD') || up.contains('DANAD') || up.contains('REEMPLAZ')) {
    return (
      fg: const PdfColor.fromInt(0xFFB91C1C),
      bg: const PdfColor.fromInt(0xFFFEE2E2),
      bd: const PdfColor.fromInt(0xFFFCA5A5),
    );
  }
  if (up.contains('REPAR') || up.contains('REFACC') || up.contains('MANTEN') || up.contains('AJUST')) {
    return (
      fg: const PdfColor.fromInt(0xFFB45309),
      bg: const PdfColor.fromInt(0xFFFEF3C7),
      bd: const PdfColor.fromInt(0xFFFCD34D),
    );
  }
  return (
    fg: const PdfColor.fromInt(0xFF15803D),
    bg: const PdfColor.fromInt(0xFFDCFCE7),
    bd: const PdfColor.fromInt(0xFF86EFAC),
  );
}

PdfColor _estadoColor(String val) {
  final up = val.toUpperCase();
  if (up.contains('DAÑ') || up.contains('DAN') || up.contains('FALLA') || up.contains('SIN RESP') || up.contains('INEST') || up.contains('SULFAT') || up.contains('DERIVA')) {
    return const PdfColor.fromInt(0xFFB91C1C);
  }
  if (up.contains('BAJA') || up.contains('DESAJ')) {
    return const PdfColor.fromInt(0xFFB45309);
  }
  if (up == 'N/A' || up == 'SIN USO') {
    return _kGrayD;
  }
  return const PdfColor.fromInt(0xFF15803D);
}

pw.Widget _logoWidget(pw.ImageProvider? img, String fallbackText, double w, double h) {
  if (img != null) {
    return pw.SizedBox(width: w, height: h, child: pw.Image(img, fit: pw.BoxFit.contain));
  }
  return pw.Container(
    width: w,
    height: h,
    decoration: pw.BoxDecoration(border: pw.Border.all(color: _kBorder, width: 0.5)),
    child: pw.Center(
      child: pw.Text(fallbackText, style: pw.TextStyle(fontSize: 6.2, fontWeight: pw.FontWeight.bold, color: _kGrayD)),
    ),
  );
}

Future<pw.ImageProvider?> _loadAssetLogo(List<String> paths) async {
  for (final p in paths) {
    try {
      final b = await rootBundle.load(p);
      return pw.MemoryImage(b.buffer.asUint8List());
    } catch (_) {}
  }
  return null;
}

pw.ImageProvider? _decodeSig(String? raw) {
  if (raw == null || raw.trim().isEmpty) return null;
  try {
    final clean = raw.contains(',') ? raw.split(',').last : raw;
    final cleanBytes = sanitizeSignaturePngBytes(base64Decode(clean.trim()));
    if (cleanBytes != null) return pw.MemoryImage(cleanBytes);
  } catch (_) {}
  return null;
}

Future<Uint8List> buildOsoiPdfBytes({
  required Map<String, dynamic> osData,
  required OsoiPageThemeBuilder pageThemeBuilder,
  String? firmaTecBase64,
  String? firmaCliBase64,
  bool modoPreviewSinFirma = false,
}) async {
  final folio = _str(osData, 'folio_os', _str(osData, 'folio', 'OSOI-26-001'));
  final doc = pw.Document(
    title: 'Revisión de Indicador(es) - $folio',
    author: 'Servicios PESA',
    subject: 'FORMATO OFICIAL DE REVISIÓN DE INDICADOR(ES) OSOI',
    creator: 'PESA Tablet App v4',
  );

  final logoPesa = await _loadAssetLogo(['Img/logo_pesa.png', 'assets/logo_pesa.png']);
  final logoRl = await _loadAssetLogo(['Img/RiceLake.png', 'assets/RiceLake.png']);

  final rawTec = (firmaTecBase64 != null && firmaTecBase64.isNotEmpty)
      ? firmaTecBase64
      : _str(osData, 'firma_tecnico', _str(osData, 'firma_tecnico_b64'));
  final rawCli = modoPreviewSinFirma
      ? ''
      : ((firmaCliBase64 != null && firmaCliBase64.isNotEmpty)
          ? firmaCliBase64
          : _str(osData, 'firma_cliente', _str(osData, 'firma_receptor_b64')));
  final firmaTecImg = _decodeSig(rawTec);
  final firmaCliImg = modoPreviewSinFirma ? null : _decodeSig(rawCli);

  final df = resolverDobleFechaPdf(osData, modoPreviewSinFirma: modoPreviewSinFirma);
  final fechaFmt = df['servicioDmy']!;
  final fechaConclusFmt = df['conclusionDmy']!;

  final origenRaw = _str(osData, 'origen', _str(osData, 'destino_celda', _str(osData, 'destino_tipo'))).toUpperCase();
  final cliDest = _str(osData, 'cliente_destino', _str(osData, 'cliente', _str(osData, 'razon_social')));
  final isStock = origenRaw.contains('STOCK') ||
      origenRaw.contains('LAB') ||
      origenRaw.contains('TALLER') ||
      cliDest.toLowerCase().contains('stock') ||
      cliDest.toLowerCase().contains('laboratorio') ||
      cliDest.isEmpty;
  final destLabel = isStock
      ? 'Stock: ${cliDest.isNotEmpty ? cliDest : "Stock / Laboratorio Interno Básculas PESA"}'
      : 'Cliente: $cliDest';

  final indicadores = normalizarIndicadoresOsoi(osData);
  final totalInd = indicadores.length;

  final refOrden = _str(osData, 'orden_servicio_ref', _str(osData, 'ref_orden'));
  final obsGen = _str(osData, 'observaciones', _str(osData, 'observaciones_tecnicas'));
  final tecNombre = _str(osData, 'tecnico', _str(osData, 'tecnico_nombre'));
  final tecPuesto = _str(osData, 'puesto_tecnico', 'Técnico de Servicio');
  final cliNombre = _str(osData, 'nombre_receptor', _str(osData, 'firma_cliente_nombre', _str(osData, 'nombre_ing')));
  final cliPuesto = _str(osData, 'puesto_receptor', _str(osData, 'area_puesto_cliente', _str(osData, 'puesto_ing')));

  pw.Widget secHeader(String title) => pw.Container(
        width: double.infinity,
        color: _kDark,
        padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 2.8),
        child: pw.Text(
          title,
          style: pw.TextStyle(color: _kWhite, fontSize: 7.2, fontWeight: pw.FontWeight.bold),
        ),
      );

  pw.Widget buildIndicadorCard(int idx, Map<String, dynamic> ind) {
    final dictVal = (ind['estado_dictamen'] ?? 'APTO / OPERATIVO').toString();
    final ds = _dictamenStyle(dictVal);
    final tagTxt = (ind['tag_bascula'] ?? '').toString().trim();
    final titleTxt = 'INDICADOR #$idx DE $totalInd${tagTxt.isNotEmpty ? "  ·  $tagTxt" : ""}';
    final insp = (ind['inspeccion_fisica'] is Map)
        ? Map<String, dynamic>.from(ind['inspeccion_fisica'] as Map)
        : <String, dynamic>{};

    pw.Widget kvCell(String lbl, String val, {bool colorByState = false}) => pw.Padding(
          padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 3),
          child: pw.Column(
            crossAxisAlignment: pw.CrossAxisAlignment.start,
            children: [
              pw.Text(lbl, style: pw.TextStyle(fontSize: 5.2, fontWeight: pw.FontWeight.bold, color: _kGrayD)),
              pw.SizedBox(height: 1),
              pw.Text(
                val.isEmpty ? '-' : val,
                style: pw.TextStyle(
                  fontSize: 6.4,
                  fontWeight: colorByState ? pw.FontWeight.bold : pw.FontWeight.normal,
                  color: colorByState ? _estadoColor(val) : _kBlack,
                ),
              ),
            ],
          ),
        );

    final half = (kOsoiInspeccionFisicaItems.length / 2).ceil();
    final leftInsp = kOsoiInspeccionFisicaItems.take(half).toList();
    final rightInsp = kOsoiInspeccionFisicaItems.skip(half).toList();

    return pw.Container(
      margin: const pw.EdgeInsets.only(bottom: 7),
      decoration: pw.BoxDecoration(
        border: pw.Border.all(color: _kBorder, width: 0.6),
      ),
      child: pw.Column(
        crossAxisAlignment: pw.CrossAxisAlignment.stretch,
        children: [
          // Encabezado del indicador + Dictamen semántico
          pw.Container(
            color: const PdfColor.fromInt(0xFFF3F4F6),
            padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 3.5),
            child: pw.Row(
              mainAxisAlignment: pw.MainAxisAlignment.spaceBetween,
              children: [
                pw.Text(titleTxt, style: pw.TextStyle(fontSize: 7.0, fontWeight: pw.FontWeight.bold, color: _kDark)),
                pw.Container(
                  padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 1.8),
                  decoration: pw.BoxDecoration(
                    color: ds.bg,
                    border: pw.Border.all(color: ds.bd, width: 0.5),
                    borderRadius: pw.BorderRadius.circular(3),
                  ),
                  child: pw.Text(
                    dictVal,
                    style: pw.TextStyle(fontSize: 5.8, fontWeight: pw.FontWeight.bold, color: ds.fg),
                  ),
                ),
              ],
            ),
          ),
          // 1. Identificación
          pw.Table(
            border: pw.TableBorder.all(color: _kBorder, width: 0.4),
            columnWidths: const {
              0: pw.FlexColumnWidth(1.2),
              1: pw.FlexColumnWidth(1.2),
              2: pw.FlexColumnWidth(1.3),
              3: pw.FlexColumnWidth(1.2),
              4: pw.FlexColumnWidth(1.0),
            },
            children: [
              pw.TableRow(
                children: [
                  kvCell('MARCA', (ind['marca'] ?? '').toString()),
                  kvCell('MODELO', (ind['modelo'] ?? '').toString()),
                  kvCell('NO. DE SERIE', (ind['serie'] ?? '').toString()),
                  kvCell('ID / TAG BÁSCULA', tagTxt),
                  kvCell('GABINETE', (ind['gabinete'] ?? 'Inoxidable').toString()),
                ],
              ),
            ],
          ),
          // 2. Inspección Física
          pw.Container(
            color: const PdfColor.fromInt(0xFF2B3548),
            padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 2),
            child: pw.Text('INSPECCIÓN FÍSICA', style: pw.TextStyle(color: _kWhite, fontSize: 5.8, fontWeight: pw.FontWeight.bold)),
          ),
          pw.Table(
            border: pw.TableBorder.all(color: _kBorder, width: 0.35),
            columnWidths: const {
              0: pw.FlexColumnWidth(2.2),
              1: pw.FlexColumnWidth(1.1),
              2: pw.FlexColumnWidth(2.2),
              3: pw.FlexColumnWidth(1.1),
            },
            children: [
              for (int r = 0; r < leftInsp.length; r++)
                pw.TableRow(
                  decoration: pw.BoxDecoration(color: r.isEven ? _kBgMuted : _kWhite),
                  children: [
                    pw.Padding(
                      padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.2),
                      child: pw.Text(leftInsp[r]['label']!, style: const pw.TextStyle(fontSize: 5.8, color: _kBlack)),
                    ),
                    pw.Padding(
                      padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.2),
                      child: pw.Text(
                        (insp[leftInsp[r]['key']] ?? 'OK').toString(),
                        textAlign: pw.TextAlign.center,
                        style: pw.TextStyle(
                          fontSize: 5.8,
                          fontWeight: pw.FontWeight.bold,
                          color: _estadoColor((insp[leftInsp[r]['key']] ?? 'OK').toString()),
                        ),
                      ),
                    ),
                    if (r < rightInsp.length) ...[
                      pw.Padding(
                        padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.2),
                        child: pw.Text(rightInsp[r]['label']!, style: const pw.TextStyle(fontSize: 5.8, color: _kBlack)),
                      ),
                      pw.Padding(
                        padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.2),
                        child: pw.Text(
                          (insp[rightInsp[r]['key']] ?? 'OK').toString(),
                          textAlign: pw.TextAlign.center,
                          style: pw.TextStyle(
                            fontSize: 5.8,
                            fontWeight: pw.FontWeight.bold,
                            color: _estadoColor((insp[rightInsp[r]['key']] ?? 'OK').toString()),
                          ),
                        ),
                      ),
                    ] else ...[
                      pw.SizedBox(),
                      pw.SizedBox(),
                    ],
                  ],
                ),
            ],
          ),
          // 3. Pruebas Eléctricas y Funcionales
          pw.Container(
            color: const PdfColor.fromInt(0xFF2B3548),
            padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 2),
            child: pw.Text('PRUEBAS ELÉCTRICAS Y FUNCIONALES', style: pw.TextStyle(color: _kWhite, fontSize: 5.8, fontWeight: pw.FontWeight.bold)),
          ),
          pw.Table(
            border: pw.TableBorder.all(color: _kBorder, width: 0.35),
            columnWidths: const {
              0: pw.FlexColumnWidth(1.0),
              1: pw.FlexColumnWidth(1.0),
              2: pw.FlexColumnWidth(1.0),
            },
            children: [
              pw.TableRow(
                children: [
                  kvCell('ALIMENTACIÓN MEDIDA', (ind['alimentacion_medida'] ?? '').toString()),
                  kvCell('ESTADO DE BATERÍA', (ind['estado_bateria'] ?? 'N/A').toString(), colorByState: true),
                  kvCell('VOLTAJE DE EXCITACIÓN', (ind['voltaje_excitacion'] ?? '').toString()),
                ],
              ),
              pw.TableRow(
                children: [
                  kvCell('PRUEBA SIMULADOR mV', (ind['prueba_simulador_mv'] ?? 'Estable').toString(), colorByState: true),
                  kvCell('REVISIÓN DE PCB', (ind['revision_pcb'] ?? 'Limpia / OK').toString(), colorByState: true),
                  kvCell(
                    'COMUNICACIÓN / PUERTOS',
                    '${ind['comunicacion_puertos'] ?? 'N/A'}'
                    '${(ind['puertos_detalle'] ?? '').toString().trim().isNotEmpty ? " (${ind['puertos_detalle']})" : ""}',
                    colorByState: true,
                  ),
                ],
              ),
            ],
          ),
          if ((ind['falla_observacion'] ?? '').toString().trim().isNotEmpty ||
              (ind['refacciones_requeridas'] ?? '').toString().trim().isNotEmpty)
            pw.Container(
              padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 3),
              decoration: const pw.BoxDecoration(
                color: _kBgMuted,
                border: pw.Border(top: pw.BorderSide(color: _kBorder, width: 0.35)),
              ),
              child: pw.Column(
                crossAxisAlignment: pw.CrossAxisAlignment.start,
                children: [
                  if ((ind['falla_observacion'] ?? '').toString().trim().isNotEmpty)
                    pw.Text(
                      'Falla / Observación: ${ind['falla_observacion']}',
                      style: const pw.TextStyle(fontSize: 5.9, color: _kBlack),
                    ),
                  if ((ind['refacciones_requeridas'] ?? '').toString().trim().isNotEmpty)
                    pw.Text(
                      'Refacciones requeridas: ${ind['refacciones_requeridas']}',
                      style: pw.TextStyle(fontSize: 5.9, fontWeight: pw.FontWeight.bold, color: _kDark),
                    ),
                ],
              ),
            ),
        ],
      ),
    );
  }

  doc.addPage(
    pw.MultiPage(
      pageTheme: pageThemeBuilder(
        osData: osData,
        margin: const pw.EdgeInsets.fromLTRB(24, 18, 24, 24),
      ),
      header: (ctx) {
        if (ctx.pageNumber > 1) {
          return pw.Container(
            margin: const pw.EdgeInsets.only(bottom: 6),
            padding: const pw.EdgeInsets.only(bottom: 4),
            decoration: const pw.BoxDecoration(
              border: pw.Border(bottom: pw.BorderSide(color: _kBorder, width: 0.6)),
            ),
            child: pw.Row(
              mainAxisAlignment: pw.MainAxisAlignment.spaceBetween,
              children: [
                pw.Text('REVISIÓN DE INDICADOR(ES)  ·  FORMATO OFICIAL OSOI', style: pw.TextStyle(fontSize: 7.8, fontWeight: pw.FontWeight.bold, color: _kDark)),
                pw.Text('Folio: $folio  |  Total indicadores: $totalInd', style: const pw.TextStyle(fontSize: 6.8, color: _kGrayD)),
              ],
            ),
          );
        }
        return pw.Container(
          margin: const pw.EdgeInsets.only(bottom: 8),
          decoration: pw.BoxDecoration(border: pw.Border.all(color: PdfColors.grey400, width: 0.6)),
          child: pw.Column(
            children: [
              pw.Container(height: 3, color: _kRed),
              pw.Padding(
                padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 5),
                child: pw.Row(
                  crossAxisAlignment: pw.CrossAxisAlignment.center,
                  children: [
                    _logoWidget(logoPesa, 'BÁSCULAS PESA', 84, 24),
                    pw.Expanded(
                      child: pw.Column(
                        mainAxisSize: pw.MainAxisSize.min,
                        children: [
                          if (logoRl != null) pw.Container(height: 13, child: pw.Image(logoRl, fit: pw.BoxFit.contain)),
                          pw.SizedBox(height: 2),
                          pw.Text(
                            'REVISIÓN DE INDICADOR(ES)',
                            textAlign: pw.TextAlign.center,
                            style: pw.TextStyle(fontSize: 9.0, fontWeight: pw.FontWeight.bold, color: _kDark),
                          ),
                          pw.Text(
                            'INSPECCIÓN FÍSICA, PRUEBAS ELÉCTRICAS Y DICTAMEN TÉCNICO  ·  OSOI',
                            textAlign: pw.TextAlign.center,
                            style: const pw.TextStyle(fontSize: 5.6, color: _kGrayD),
                          ),
                        ],
                      ),
                    ),
                    pw.Container(
                      width: 174,
                      padding: const pw.EdgeInsets.all(5),
                      decoration: pw.BoxDecoration(
                        color: const PdfColor.fromInt(0xFFF4F4F5),
                        border: pw.Border.all(color: PdfColors.grey400, width: 0.4),
                      ),
                      child: pw.Column(
                        crossAxisAlignment: pw.CrossAxisAlignment.start,
                        children: [
                          pw.Text('FOLIO: $folio', style: pw.TextStyle(fontSize: 8.2, fontWeight: pw.FontWeight.bold, color: _kRed)),
                          pw.SizedBox(height: 1.5),
                          pw.Text('Servicio: $fechaFmt', style: const pw.TextStyle(fontSize: 6.1, color: _kDark)),
                          pw.Text('Conclusión: $fechaConclusFmt', style: pw.TextStyle(fontSize: 6.0, color: df['signed'] == 'true' ? _kDark : _kGrayD)),
                          pw.Text(destLabel, maxLines: 2, style: const pw.TextStyle(fontSize: 6.1, color: _kDark)),
                          if (refOrden.isNotEmpty)
                            pw.Text('Ref. OS: $refOrden', style: const pw.TextStyle(fontSize: 6.0, color: _kGrayD)),
                          pw.Text('Total indicadores: $totalInd', style: pw.TextStyle(fontSize: 6.4, fontWeight: pw.FontWeight.bold, color: _kBlack)),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        );
      },
      footer: (ctx) => pw.Container(
        margin: const pw.EdgeInsets.only(top: 6),
        child: pw.Row(
          mainAxisAlignment: pw.MainAxisAlignment.spaceBetween,
          children: [
            pw.Text('BÁSCULAS PESA - Pesaje, Sistemas y Automatización  |  Formato Oficial OSOI', style: const pw.TextStyle(fontSize: 5.9, color: _kGrayD)),
            pw.Text('Pág. ${ctx.pageNumber} de ${ctx.pagesCount}', style: const pw.TextStyle(fontSize: 6.1, color: _kGrayD)),
          ],
        ),
      ),
      build: (ctx) => [
        for (int i = 0; i < indicadores.length; i++) buildIndicadorCard(i + 1, indicadores[i]),
        pw.SizedBox(height: 2),
        secHeader('OBSERVACIONES GENERALES Y FIRMAS DE CONFORMIDAD'),
        pw.SizedBox(height: 3),
        pw.Container(
          width: double.infinity,
          constraints: const pw.BoxConstraints(minHeight: 28),
          padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 5),
          decoration: pw.BoxDecoration(border: pw.Border.all(color: _kBorder, width: 0.5)),
          child: pw.Column(
            crossAxisAlignment: pw.CrossAxisAlignment.start,
            children: [
              pw.Text('Observaciones Generales:', style: pw.TextStyle(fontSize: 6.1, fontWeight: pw.FontWeight.bold, color: _kDark)),
              pw.SizedBox(height: 2),
              pw.Text(obsGen.isEmpty ? 'Sin observaciones adicionales.' : obsGen, style: const pw.TextStyle(fontSize: 6.3, color: _kBlack)),
            ],
          ),
        ),
        pw.SizedBox(height: 10),
        pw.Row(
          crossAxisAlignment: pw.CrossAxisAlignment.end,
          children: [
            pw.Expanded(
              child: pw.Column(
                children: [
                  pw.SizedBox(
                    height: 30,
                    child: firmaTecImg != null
                        ? pw.Center(child: pw.Image(firmaTecImg, fit: pw.BoxFit.contain))
                        : pw.SizedBox(),
                  ),
                  pw.Container(height: 0.6, color: _kGrayD, margin: const pw.EdgeInsets.symmetric(horizontal: 14)),
                  pw.SizedBox(height: 3),
                  pw.Text('Técnico Responsable', style: pw.TextStyle(fontSize: 6.5, fontWeight: pw.FontWeight.bold, color: _kDark)),
                  pw.Text(
                    [tecNombre, tecPuesto].where((e) => e.isNotEmpty).join(' - '),
                    textAlign: pw.TextAlign.center,
                    style: const pw.TextStyle(fontSize: 5.9, color: _kGrayD),
                  ),
                ],
              ),
            ),
            pw.SizedBox(width: 24),
            pw.Expanded(
              child: pw.Column(
                children: [
                  pw.SizedBox(
                    height: 30,
                    child: (!modoPreviewSinFirma && firmaCliImg != null)
                        ? pw.Center(child: pw.Image(firmaCliImg, fit: pw.BoxFit.contain))
                        : (modoPreviewSinFirma
                            ? pw.Center(
                                child: pw.Text(
                                  'Pendiente de firma y conformidad del cliente',
                                  textAlign: pw.TextAlign.center,
                                  style: pw.TextStyle(fontSize: 6.0, fontStyle: pw.FontStyle.italic, color: _kGray),
                                ),
                              )
                            : pw.SizedBox()),
                  ),
                  pw.Container(height: 0.6, color: _kGrayD, margin: const pw.EdgeInsets.symmetric(horizontal: 14)),
                  pw.SizedBox(height: 3),
                  pw.Text(isStock ? 'Recibió / Laboratorio o Almacén' : 'Cliente / Recibe', style: pw.TextStyle(fontSize: 6.5, fontWeight: pw.FontWeight.bold, color: _kDark)),
                  if (!modoPreviewSinFirma && (cliNombre.isNotEmpty || cliPuesto.isNotEmpty))
                    pw.Text(
                      [cliNombre, cliPuesto].where((e) => e.isNotEmpty).join(' - '),
                      textAlign: pw.TextAlign.center,
                      style: const pw.TextStyle(fontSize: 5.9, color: _kGrayD),
                    ),
                  if (!modoPreviewSinFirma && (df['conclusionStamp'] ?? '').isNotEmpty)
                    pw.Text(
                      df['conclusionStamp']!,
                      textAlign: pw.TextAlign.center,
                      style: const pw.TextStyle(fontSize: 5.4, color: _kGrayD),
                    ),
                ],
              ),
            ),
          ],
        ),
      ],
    ),
  );

  return doc.save();
}
