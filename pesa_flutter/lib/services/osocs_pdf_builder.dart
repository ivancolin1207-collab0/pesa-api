import 'dart:convert';
import 'dart:typed_data';
import 'package:flutter/services.dart' show rootBundle;
import 'package:pdf/pdf.dart';
import 'package:pdf/widgets.dart' as pw;
import '../utils/fechas_trazabilidad.dart';
import '../utils/osocs_helper.dart';
import '../utils/signature_png_exporter.dart';

typedef OsocsPageThemeBuilder = pw.PageTheme Function({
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
  if (up.contains('MANTEN') || up.contains('AJUST') || up.contains('REPAR') || up.contains('REFACC')) {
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
  if (up.contains('DAÑ') || up.contains('DAN') || up.contains('FALLA') || up.contains('CORTO') || up.contains('FUGA')) {
    return const PdfColor.fromInt(0xFFB91C1C);
  }
  if (up.contains('DESAJ')) {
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

Future<Uint8List> buildOsocsPdfBytes({
  required Map<String, dynamic> osData,
  required OsocsPageThemeBuilder pageThemeBuilder,
  String? firmaTecBase64,
  String? firmaCliBase64,
  bool modoPreviewSinFirma = false,
}) async {
  final folio = _str(osData, 'folio_os', _str(osData, 'folio', 'OSOCS-26-001'));
  final doc = pw.Document(
    title: 'Revisión de Caja Sumadora(s) - $folio',
    author: 'Servicios PESA',
    subject: 'FORMATO OFICIAL DE REVISIÓN DE CAJA SUMADORA(S) OSOCS',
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

  final cajas = normalizarCajasOsocs(osData);
  final totalCajas = cajas.length;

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

  pw.Widget buildCajaCard(int idx, Map<String, dynamic> caja) {
    final dictVal = (caja['estado_dictamen'] ?? 'APTA / OPERATIVA').toString();
    final ds = _dictamenStyle(dictVal);
    final numCh = int.tryParse('${caja['num_canales'] ?? 4}') ?? 4;
    final canales = (caja['revision_canales'] is List)
        ? List<Map<String, dynamic>>.from(
            (caja['revision_canales'] as List).map((e) => Map<String, dynamic>.from(e as Map)),
          )
        : normalizarRevisionCanales(null, numCanales: numCh);
    final insp = (caja['inspeccion_fisica'] is Map)
        ? Map<String, dynamic>.from(caja['inspeccion_fisica'] as Map)
        : <String, dynamic>{};

    pw.Widget kvCell(String lbl, String val, {bool colorByState = false}) => pw.Padding(
          padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.8),
          child: pw.Column(
            crossAxisAlignment: pw.CrossAxisAlignment.start,
            children: [
              pw.Text(lbl, style: pw.TextStyle(fontSize: 5.2, fontWeight: pw.FontWeight.bold, color: _kGrayD)),
              pw.SizedBox(height: 1),
              pw.Text(
                val.isEmpty ? '-' : val,
                style: pw.TextStyle(
                  fontSize: 6.3,
                  fontWeight: colorByState ? pw.FontWeight.bold : pw.FontWeight.normal,
                  color: colorByState ? _estadoColor(val) : _kBlack,
                ),
              ),
            ],
          ),
        );

    final halfInsp = (kOsocsInspeccionFisicaItems.length / 2).ceil();
    final leftInsp = kOsocsInspeccionFisicaItems.take(halfInsp).toList();
    final rightInsp = kOsocsInspeccionFisicaItems.skip(halfInsp).toList();

    final chRowsCount = (canales.length + 1) ~/ 2;
    pw.Widget canalEstadoCell(Map<String, dynamic>? ch) {
      if (ch == null) return pw.SizedBox();
      final est = (ch['estado'] ?? 'OK').toString();
      return pw.Padding(
        padding: const pw.EdgeInsets.symmetric(horizontal: 3, vertical: 2),
        child: pw.Text(
          est,
          textAlign: pw.TextAlign.center,
          style: pw.TextStyle(fontSize: 5.8, fontWeight: pw.FontWeight.bold, color: _estadoColor(est)),
        ),
      );
    }

    pw.Widget canalNotaCell(Map<String, dynamic>? ch) {
      if (ch == null) return pw.SizedBox();
      final nota = (ch['lectura_nota'] ?? '').toString().trim();
      return pw.Padding(
        padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2),
        child: pw.Text(nota.isEmpty ? '-' : nota, style: const pw.TextStyle(fontSize: 5.8, color: _kBlack)),
      );
    }

    pw.Widget canalNumCell(Map<String, dynamic>? ch) {
      if (ch == null) return pw.SizedBox();
      return pw.Padding(
        padding: const pw.EdgeInsets.symmetric(horizontal: 3, vertical: 2),
        child: pw.Text(
          'CH-${ch['canal']}',
          textAlign: pw.TextAlign.center,
          style: pw.TextStyle(fontSize: 5.8, fontWeight: pw.FontWeight.bold, color: _kDark),
        ),
      );
    }

    final mantStr = (caja['mantenimiento_realizado'] ?? '').toString().trim();
    final fallaStr = (caja['falla_observacion'] ?? '').toString().trim();
    final refStr = (caja['refacciones_requeridas'] ?? '').toString().trim();

    return pw.Container(
      margin: const pw.EdgeInsets.only(bottom: 7),
      decoration: pw.BoxDecoration(border: pw.Border.all(color: _kBorder, width: 0.6)),
      child: pw.Column(
        crossAxisAlignment: pw.CrossAxisAlignment.stretch,
        children: [
          pw.Container(
            color: const PdfColor.fromInt(0xFFF3F4F6),
            padding: const pw.EdgeInsets.symmetric(horizontal: 6, vertical: 3.5),
            child: pw.Row(
              mainAxisAlignment: pw.MainAxisAlignment.spaceBetween,
              children: [
                pw.Text(
                  'CAJA SUMADORA #$idx DE $totalCajas  ·  $numCh CANALES',
                  style: pw.TextStyle(fontSize: 7.0, fontWeight: pw.FontWeight.bold, color: _kDark),
                ),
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
              0: pw.FlexColumnWidth(1.1),
              1: pw.FlexColumnWidth(1.1),
              2: pw.FlexColumnWidth(1.2),
              3: pw.FlexColumnWidth(0.75),
              4: pw.FlexColumnWidth(1.1),
              5: pw.FlexColumnWidth(1.0),
            },
            children: [
              pw.TableRow(
                children: [
                  kvCell('MARCA', (caja['marca'] ?? '').toString()),
                  kvCell('MODELO', (caja['modelo'] ?? '').toString()),
                  kvCell('SERIE / ID', (caja['serie_id'] ?? '').toString()),
                  kvCell('CANALES', '$numCh ch'),
                  kvCell('TIPO DE AJUSTE', (caja['tipo_ajuste'] ?? 'Señal').toString()),
                  kvCell('GABINETE', (caja['gabinete'] ?? 'Acero Inox').toString()),
                ],
              ),
            ],
          ),
          // 2. Inspección Física y Hermeticidad
          pw.Container(
            color: const PdfColor.fromInt(0xFF2B3548),
            padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 2),
            child: pw.Text('INSPECCIÓN FÍSICA Y HERMETICIDAD', style: pw.TextStyle(color: _kWhite, fontSize: 5.8, fontWeight: pw.FontWeight.bold)),
          ),
          pw.Table(
            border: pw.TableBorder.all(color: _kBorder, width: 0.35),
            columnWidths: const {
              0: pw.FlexColumnWidth(2.2),
              1: pw.FlexColumnWidth(1.0),
              2: pw.FlexColumnWidth(2.2),
              3: pw.FlexColumnWidth(1.0),
            },
            children: [
              for (int r = 0; r < leftInsp.length; r++)
                pw.TableRow(
                  decoration: pw.BoxDecoration(color: r.isEven ? _kBgMuted : _kWhite),
                  children: [
                    pw.Padding(
                      padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.1),
                      child: pw.Text(leftInsp[r]['label']!, style: const pw.TextStyle(fontSize: 5.8, color: _kBlack)),
                    ),
                    pw.Padding(
                      padding: const pw.EdgeInsets.symmetric(horizontal: 3, vertical: 2.1),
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
                        padding: const pw.EdgeInsets.symmetric(horizontal: 4, vertical: 2.1),
                        child: pw.Text(rightInsp[r]['label']!, style: const pw.TextStyle(fontSize: 5.8, color: _kBlack)),
                      ),
                      pw.Padding(
                        padding: const pw.EdgeInsets.symmetric(horizontal: 3, vertical: 2.1),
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
          // 3. Pruebas Eléctricas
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
                  kvCell('VOLTAJE EXCITACIÓN ENTRADA', (caja['voltaje_excitacion_entrada'] ?? '').toString()),
                  kvCell('AISLAMIENTO / BLINDAJE', (caja['aislamiento_blindaje'] ?? 'OK').toString(), colorByState: true),
                  kvCell('POTENCIÓMETROS / TRIMMERS', (caja['estado_potenciometros'] ?? 'OK').toString(), colorByState: true),
                ],
              ),
            ],
          ),
          // 4. Revisión por Canal (2 columnas dinámicas)
          pw.Container(
            color: const PdfColor.fromInt(0xFF2B3548),
            padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 2),
            child: pw.Text('REVISIÓN POR CANAL (${canales.length} CANALES)', style: pw.TextStyle(color: _kWhite, fontSize: 5.8, fontWeight: pw.FontWeight.bold)),
          ),
          pw.Table(
            border: pw.TableBorder.all(color: _kBorder, width: 0.35),
            columnWidths: const {
              0: pw.FixedColumnWidth(34),
              1: pw.FixedColumnWidth(46),
              2: pw.FlexColumnWidth(1.5),
              3: pw.FixedColumnWidth(34),
              4: pw.FixedColumnWidth(46),
              5: pw.FlexColumnWidth(1.5),
            },
            children: [
              pw.TableRow(
                decoration: const pw.BoxDecoration(color: PdfColor.fromInt(0xFFE5E7EB)),
                children: [
                  for (final h in ['CANAL', 'ESTADO', 'LECTURA / NOTA', 'CANAL', 'ESTADO', 'LECTURA / NOTA'])
                    pw.Padding(
                      padding: const pw.EdgeInsets.symmetric(horizontal: 3, vertical: 2),
                      child: pw.Text(
                        h,
                        textAlign: h.startsWith('LECT') ? pw.TextAlign.left : pw.TextAlign.center,
                        style: pw.TextStyle(fontSize: 5.4, fontWeight: pw.FontWeight.bold, color: _kDark),
                      ),
                    ),
                ],
              ),
              for (int r = 0; r < chRowsCount; r++) ...[
                () {
                  final leftIdx = r;
                  final rightIdx = r + chRowsCount;
                  final chL = leftIdx < canales.length ? canales[leftIdx] : null;
                  final chR = rightIdx < canales.length ? canales[rightIdx] : null;
                  return pw.TableRow(
                    decoration: pw.BoxDecoration(color: r.isEven ? _kBgMuted : _kWhite),
                    children: [
                      canalNumCell(chL),
                      canalEstadoCell(chL),
                      canalNotaCell(chL),
                      canalNumCell(chR),
                      canalEstadoCell(chR),
                      canalNotaCell(chR),
                    ],
                  );
                }(),
              ],
            ],
          ),
          if (mantStr.isNotEmpty || fallaStr.isNotEmpty || refStr.isNotEmpty)
            pw.Container(
              padding: const pw.EdgeInsets.symmetric(horizontal: 5, vertical: 3),
              decoration: const pw.BoxDecoration(
                color: _kBgMuted,
                border: pw.Border(top: pw.BorderSide(color: _kBorder, width: 0.35)),
              ),
              child: pw.Column(
                crossAxisAlignment: pw.CrossAxisAlignment.start,
                children: [
                  if (mantStr.isNotEmpty)
                    pw.Text('Mantenimiento realizado: $mantStr', style: pw.TextStyle(fontSize: 5.9, fontWeight: pw.FontWeight.bold, color: _kDark)),
                  if (fallaStr.isNotEmpty)
                    pw.Text('Falla / Observación: $fallaStr', style: const pw.TextStyle(fontSize: 5.9, color: _kBlack)),
                  if (refStr.isNotEmpty)
                    pw.Text('Refacciones requeridas: $refStr', style: pw.TextStyle(fontSize: 5.9, fontWeight: pw.FontWeight.bold, color: _kDark)),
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
                pw.Text('REVISIÓN DE CAJA SUMADORA(S)  ·  FORMATO OFICIAL OSOCS', style: pw.TextStyle(fontSize: 7.8, fontWeight: pw.FontWeight.bold, color: _kDark)),
                pw.Text('Folio: $folio  |  Total cajas: $totalCajas', style: const pw.TextStyle(fontSize: 6.8, color: _kGrayD)),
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
                            'REVISIÓN DE CAJA SUMADORA(S)',
                            textAlign: pw.TextAlign.center,
                            style: pw.TextStyle(fontSize: 9.0, fontWeight: pw.FontWeight.bold, color: _kDark),
                          ),
                          pw.Text(
                            'HERMETICIDAD, CANALES, POTENCIÓMETROS Y DICTAMEN  ·  OSOCS',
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
                          pw.Text('Total cajas: $totalCajas', style: pw.TextStyle(fontSize: 6.4, fontWeight: pw.FontWeight.bold, color: _kBlack)),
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
            pw.Text('BÁSCULAS PESA - Pesaje, Sistemas y Automatización  |  Formato Oficial OSOCS', style: const pw.TextStyle(fontSize: 5.9, color: _kGrayD)),
            pw.Text('Pág. ${ctx.pageNumber} de ${ctx.pagesCount}', style: const pw.TextStyle(fontSize: 6.1, color: _kGrayD)),
          ],
        ),
      ),
      build: (ctx) => [
        for (int i = 0; i < cajas.length; i++) buildCajaCard(i + 1, cajas[i]),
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
