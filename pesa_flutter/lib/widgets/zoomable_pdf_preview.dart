// lib/widgets/zoomable_pdf_preview.dart
// Visor PDF con zoom fluido (Pinch-to-Zoom 1.0x–5.0x, Doble Toque 1.0x<->2.4x y barra flotante Apple/Linear).
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:printing/printing.dart';

typedef PdfPageRasterizer = Future<List<Uint8List>> Function(Uint8List pdfBytes);

class ZoomablePdfPreview extends StatefulWidget {
  final Uint8List pdfBytes;
  final double dpi;
  final Color? backgroundColor;
  final Color? toolbarSurfaceColor;
  final Color? toolbarBorderColor;
  final Color? toolbarForegroundColor;
  final PdfPageRasterizer? pageRasterizer;

  const ZoomablePdfPreview({
    super.key,
    required this.pdfBytes,
    this.dpi = 175.0,
    this.backgroundColor,
    this.toolbarSurfaceColor,
    this.toolbarBorderColor,
    this.toolbarForegroundColor,
    this.pageRasterizer,
  });

  @override
  State<ZoomablePdfPreview> createState() => _ZoomablePdfPreviewState();
}

class _ZoomablePdfPreviewState extends State<ZoomablePdfPreview>
    with SingleTickerProviderStateMixin {
  static const double _minScale = 1.0;
  static const double _maxScale = 5.0;
  static const double _doubleTapScale = 2.4;

  final TransformationController _transformController = TransformationController();
  late final AnimationController _animController;
  Animation<Matrix4>? _matrixAnimation;
  Offset? _doubleTapLocalPos;

  List<Uint8List> _pages = const <Uint8List>[];
  bool _loading = true;
  String? _error;
  int _loadToken = 0;

  @override
  void initState() {
    super.initState();
    _animController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 180),
    )..addListener(() {
        final anim = _matrixAnimation;
        if (anim != null) {
          _transformController.value = anim.value;
        }
      });
    _rasterizePdf();
  }

  @override
  void didUpdateWidget(covariant ZoomablePdfPreview oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.pdfBytes, widget.pdfBytes) &&
        oldWidget.pdfBytes.length != widget.pdfBytes.length) {
      _transformController.value = Matrix4.identity();
      _rasterizePdf();
    }
  }

  @override
  void dispose() {
    _animController.dispose();
    _transformController.dispose();
    super.dispose();
  }

  Future<void> _rasterizePdf() async {
    final int token = ++_loadToken;
    if (mounted) {
      setState(() {
        _loading = true;
        _error = null;
      });
    }
    try {
      final List<Uint8List> pngPages;
      if (widget.pageRasterizer != null) {
        pngPages = await widget.pageRasterizer!(widget.pdfBytes);
      } else {
        final collected = <Uint8List>[];
        await for (final raster in Printing.raster(widget.pdfBytes, dpi: widget.dpi)) {
          collected.add(await raster.toPng());
        }
        pngPages = collected;
      }
      if (!mounted || token != _loadToken) return;
      setState(() {
        _pages = pngPages;
        _loading = false;
      });
    } catch (e) {
      if (!mounted || token != _loadToken) return;
      setState(() {
        _error = e.toString();
        _loading = false;
      });
    }
  }

  double get _currentScale => _transformController.value.getMaxScaleOnAxis().clamp(_minScale, _maxScale);

  void _animateToMatrix(Matrix4 target) {
    _animController.stop();
    _matrixAnimation = Matrix4Tween(
      begin: _transformController.value.clone(),
      end: target,
    ).animate(CurvedAnimation(parent: _animController, curve: Curves.easeOutCubic));
    _animController.forward(from: 0.0);
  }

  void _setZoomScale(double targetScale, {Offset? focalPoint, Size? viewportSize}) {
    final double clamped = targetScale.clamp(_minScale, _maxScale);
    if ((clamped - _minScale).abs() < 0.02) {
      _animateToMatrix(Matrix4.identity());
      return;
    }

    final Matrix4 current = _transformController.value;
    final double currentScale = _currentScale;
    final Offset anchor = focalPoint ??
        (viewportSize != null
            ? Offset(viewportSize.width / 2.0, viewportSize.height / 2.0)
            : Offset.zero);

    final Matrix4 next;
    if (viewportSize == null && focalPoint == null) {
      next = Matrix4.identity()..scale(clamped);
    } else {
      final Matrix4 inv = Matrix4.inverted(current);
      final Offset scenePoint = MatrixUtils.transformPoint(inv, anchor);
      double tx = anchor.dx - scenePoint.dx * clamped;
      double ty = anchor.dy - scenePoint.dy * clamped;
      if (viewportSize != null && currentScale >= 1.0) {
        final double minX = viewportSize.width * (1.0 - clamped);
        final double minY = viewportSize.height * (1.0 - clamped);
        tx = tx.clamp(minX, 0.0);
        ty = ty.clamp(minY, 0.0);
      }
      next = Matrix4.identity()
        ..translate(tx, ty)
        ..scale(clamped);
    }
    _animateToMatrix(next);
  }

  void _zoomByFactor(double factor, Size viewportSize) {
    final double nextScale = (_currentScale * factor).clamp(_minScale, _maxScale);
    _setZoomScale(nextScale, viewportSize: viewportSize);
  }

  void _resetZoom() {
    _animateToMatrix(Matrix4.identity());
  }

  void _handleDoubleTap(Size viewportSize) {
    if (_currentScale > 1.25) {
      _resetZoom();
      return;
    }
    _setZoomScale(
      _doubleTapScale,
      focalPoint: _doubleTapLocalPos ?? Offset(viewportSize.width / 2.0, viewportSize.height / 2.0),
      viewportSize: viewportSize,
    );
  }

  @override
  Widget build(BuildContext context) {
    final bool isDark = Theme.of(context).brightness == Brightness.dark;
    final Color bg = widget.backgroundColor ?? (isDark ? const Color(0xFF121214) : const Color(0xFFF5F5F7));
    final Color tbBg = widget.toolbarSurfaceColor ??
        (isDark ? const Color(0xEB1C1C1E) : const Color(0xEBFFFFFF));
    final Color tbBorder = widget.toolbarBorderColor ??
        (isDark ? const Color(0xFF38383A) : const Color(0xFFD2D2D7));
    final Color tbFg = widget.toolbarForegroundColor ??
        (isDark ? const Color(0xFFF5F5F7) : const Color(0xFF1D1D1F));
    final Color tbMuted = isDark ? const Color(0xFF98989D) : const Color(0xFF6E6E73);

    if (_loading) {
      return Container(
        color: bg,
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              CircularProgressIndicator(color: tbFg),
              const SizedBox(height: 12),
              Text(
                'Preparando vista previa del documento...',
                style: TextStyle(fontSize: 13, color: tbMuted, fontWeight: FontWeight.w500),
              ),
            ],
          ),
        ),
      );
    }

    if (_error != null || _pages.isEmpty) {
      return Container(
        color: bg,
        padding: const EdgeInsets.all(24),
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.picture_as_pdf_outlined, size: 42, color: tbMuted),
              const SizedBox(height: 10),
              Text(
                _error != null
                    ? 'No se pudo renderizar la vista previa PDF.'
                    : 'El PDF no contiene páginas visibles.',
                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: tbFg),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 10),
              OutlinedButton.icon(
                onPressed: _rasterizePdf,
                icon: const Icon(Icons.refresh_rounded, size: 16),
                label: const Text('Reintentar'),
              ),
            ],
          ),
        ),
      );
    }

    return Container(
      color: bg,
      child: LayoutBuilder(
        builder: (context, constraints) {
          final Size viewportSize = Size(constraints.maxWidth, constraints.maxHeight);
          final double hPad = viewportSize.width >= 700 ? 28.0 : 12.0;

          return Stack(
            children: [
              Positioned.fill(
                child: GestureDetector(
                  behavior: HitTestBehavior.translucent,
                  onDoubleTapDown: (d) => _doubleTapLocalPos = d.localPosition,
                  onDoubleTap: () => _handleDoubleTap(viewportSize),
                  child: InteractiveViewer(
                    key: const Key('pdf_interactive_viewer'),
                    transformationController: _transformController,
                    constrained: false,
                    panEnabled: true,
                    scaleEnabled: true,
                    minScale: _minScale,
                    maxScale: _maxScale,
                    boundaryMargin: const EdgeInsets.all(24),
                    child: SizedBox(
                      width: viewportSize.width,
                      child: SingleChildScrollView(
                        padding: EdgeInsets.fromLTRB(hPad, 52, hPad, 24),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            for (int i = 0; i < _pages.length; i++) ...[
                              Container(
                                constraints: const BoxConstraints(maxWidth: 860),
                                decoration: BoxDecoration(
                                  color: Colors.white,
                                  borderRadius: BorderRadius.circular(4),
                                  border: Border.all(
                                    color: isDark ? const Color(0xFF38383A) : const Color(0xFFE5E5EA),
                                    width: 0.8,
                                  ),
                                  boxShadow: [
                                    BoxShadow(
                                      color: Colors.black.withValues(alpha: isDark ? 0.35 : 0.08),
                                      blurRadius: 12,
                                      offset: const Offset(0, 3),
                                    ),
                                  ],
                                ),
                                clipBehavior: Clip.antiAlias,
                                child: Image.memory(
                                  _pages[i],
                                  fit: BoxFit.fitWidth,
                                  gaplessPlayback: true,
                                  filterQuality: FilterQuality.medium,
                                ),
                              ),
                              if (i < _pages.length - 1) const SizedBox(height: 14),
                            ],
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ),

              if (_pages.length > 1)
                Positioned(
                  top: 10,
                  left: 12,
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                    decoration: BoxDecoration(
                      color: tbBg,
                      borderRadius: BorderRadius.circular(999),
                      border: Border.all(color: tbBorder, width: 0.9),
                    ),
                    child: Text(
                      '${_pages.length} hojas',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: tbFg),
                    ),
                  ),
                ),

              // Barra flotante minimalista Apple/Linear (- / 100% / + / Ajustar)
              Positioned(
                top: 10,
                right: 12,
                child: ValueListenableBuilder<Matrix4>(
                  valueListenable: _transformController,
                  builder: (context, matrix, _) {
                    final double sc = matrix.getMaxScaleOnAxis().clamp(_minScale, _maxScale);
                    final int pct = (sc * 100).round();
                    return Material(
                      color: Colors.transparent,
                      child: Container(
                        height: 36,
                        padding: const EdgeInsets.symmetric(horizontal: 4),
                        decoration: BoxDecoration(
                          color: tbBg,
                          borderRadius: BorderRadius.circular(10),
                          border: Border.all(color: tbBorder, width: 0.9),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: isDark ? 0.35 : 0.10),
                              blurRadius: 10,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            _ZoomBarIconBtn(
                              key: const Key('pdf_zoom_out'),
                              icon: Icons.remove_rounded,
                              tooltip: 'Alejar',
                              enabled: sc > _minScale + 0.02,
                              color: tbFg,
                              disabledColor: tbMuted,
                              onTap: () => _zoomByFactor(0.80, viewportSize),
                            ),
                            InkWell(
                              key: const Key('pdf_zoom_pct'),
                              onTap: _resetZoom,
                              borderRadius: BorderRadius.circular(6),
                              child: Padding(
                                padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 4),
                                child: Text(
                                  '$pct%',
                                  style: TextStyle(
                                    fontSize: 12,
                                    fontWeight: FontWeight.w700,
                                    color: tbFg,
                                    fontFeatures: const [FontFeature.tabularFigures()],
                                  ),
                                ),
                              ),
                            ),
                            _ZoomBarIconBtn(
                              key: const Key('pdf_zoom_in'),
                              icon: Icons.add_rounded,
                              tooltip: 'Acercar',
                              enabled: sc < _maxScale - 0.02,
                              color: tbFg,
                              disabledColor: tbMuted,
                              onTap: () => _zoomByFactor(1.25, viewportSize),
                            ),
                            Container(
                              width: 1,
                              height: 18,
                              margin: const EdgeInsets.symmetric(horizontal: 4),
                              color: tbBorder,
                            ),
                            InkWell(
                              key: const Key('pdf_zoom_fit'),
                              onTap: _resetZoom,
                              borderRadius: BorderRadius.circular(6),
                              child: Padding(
                                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                                child: Text(
                                  'Ajustar',
                                  style: TextStyle(
                                    fontSize: 11.5,
                                    fontWeight: FontWeight.w600,
                                    color: sc > 1.02 ? tbFg : tbMuted,
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),
            ],
          );
        },
      ),
    );
  }
}

class _ZoomBarIconBtn extends StatelessWidget {
  final IconData icon;
  final String tooltip;
  final bool enabled;
  final Color color;
  final Color disabledColor;
  final VoidCallback onTap;

  const _ZoomBarIconBtn({
    super.key,
    required this.icon,
    required this.tooltip,
    required this.enabled,
    required this.color,
    required this.disabledColor,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: InkWell(
        onTap: enabled ? onTap : null,
        borderRadius: BorderRadius.circular(7),
        child: SizedBox(
          width: 30,
          height: 30,
          child: Icon(
            icon,
            size: 17,
            color: enabled ? color : disabledColor.withValues(alpha: 0.45),
          ),
        ),
      ),
    );
  }
}
