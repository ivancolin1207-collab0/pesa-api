// lib/screens/pdf_viewer_screen.dart
// Visor integrado de PDF para revisión local de órdenes de servicio y certificados.
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:printing/printing.dart';
import '../services/pdf_storage_service.dart';
import '../utils/lote_format_helper.dart';
import '../widgets/zoomable_pdf_preview.dart';

class PdfViewerScreen extends StatelessWidget {
  final String? pdfPath;
  final Uint8List? pdfBytes;
  final String folio;
  final PdfPageRasterizer? pageRasterizer;

  const PdfViewerScreen({
    super.key,
    this.pdfPath,
    this.pdfBytes,
    required this.folio,
    this.pageRasterizer,
  });

  Future<Uint8List?> _resolvePdfBytes() async {
    if (pdfBytes != null) return pdfBytes;
    if (pdfPath != null) {
      final f = File(pdfPath!);
      if (await f.exists()) {
        return await f.readAsBytes();
      }
    }
    return null;
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF121214),
      appBar: AppBar(
        backgroundColor: const Color(0xFF1C1C1E),
        foregroundColor: Colors.white,
        title: Text(
          folio.trim().isEmpty ? 'Vista PDF' : folio.trim(),
          style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
          overflow: TextOverflow.ellipsis,
        ),
        actions: [
          IconButton(
            tooltip: 'Compartir PDF',
            icon: const Icon(Icons.share_outlined, size: 20),
            onPressed: () async {
              final bytes = await _resolvePdfBytes();
              if (bytes != null) {
                await Printing.sharePdf(bytes: bytes, filename: '${sanitizarFolioArchivo(folio)}.pdf');
              }
            },
          ),
          IconButton(
            tooltip: 'Imprimir',
            icon: const Icon(Icons.print_outlined, size: 20),
            onPressed: () async {
              final bytes = await _resolvePdfBytes();
              if (bytes != null) {
                await Printing.layoutPdf(onLayout: (_) async => bytes, name: '${sanitizarFolioArchivo(folio)}.pdf');
              }
            },
          ),
          Padding(
            padding: const EdgeInsets.only(right: 12.0),
            child: ElevatedButton.icon(
              style: ElevatedButton.styleFrom(
                backgroundColor: const Color(0xFF16A34A),
                foregroundColor: Colors.white,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(6)),
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              ),
              onPressed: () {
                PdfStorageService.instance.exportToDownloads(
                  folio: folio,
                  sourcePdfPath: pdfPath,
                  pdfBytes: pdfBytes,
                  context: context,
                );
              },
              icon: const Icon(Icons.download_for_offline_outlined, size: 18),
              label: const Text(
                'Guardar en Descargas',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
              ),
            ),
          ),
        ],
      ),
      body: pdfBytes != null
          ? ZoomablePdfPreview(
              pdfBytes: pdfBytes!,
              backgroundColor: const Color(0xFF121214),
              toolbarSurfaceColor: const Color(0xEB1C1C1E),
              toolbarBorderColor: const Color(0xFF38383A),
              toolbarForegroundColor: Colors.white,
              pageRasterizer: pageRasterizer,
            )
          : FutureBuilder<Uint8List?>(
              future: _resolvePdfBytes(),
              builder: (context, snapshot) {
                if (snapshot.connectionState == ConnectionState.waiting) {
                  return const Center(child: CircularProgressIndicator(color: Colors.white));
                }
                if (snapshot.hasError || snapshot.data == null) {
                  return Center(
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.error_outline, color: Colors.red, size: 54),
                        const SizedBox(height: 12),
                        const Text(
                          'No se encontró el archivo PDF localmente',
                          style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.bold),
                        ),
                        const SizedBox(height: 6),
                        Text(
                          pdfPath ?? 'Ruta no especificada',
                          style: const TextStyle(color: Colors.white60, fontSize: 11),
                          textAlign: TextAlign.center,
                        ),
                        const SizedBox(height: 16),
                        ElevatedButton.icon(
                          onPressed: () => Navigator.of(context).pop(),
                          icon: const Icon(Icons.arrow_back),
                          label: const Text('Regresar'),
                        ),
                      ],
                    ),
                  );
                }

                return ZoomablePdfPreview(
                  pdfBytes: snapshot.data!,
                  backgroundColor: const Color(0xFF121214),
                  toolbarSurfaceColor: const Color(0xEB1C1C1E),
                  toolbarBorderColor: const Color(0xFF38383A),
                  toolbarForegroundColor: Colors.white,
                  pageRasterizer: pageRasterizer,
                );
              },
            ),
    );
  }
}
