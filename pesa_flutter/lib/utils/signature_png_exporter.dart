import 'dart:math' as math;
import 'dart:typed_data';
import 'package:image/image.dart' as img;
import 'package:signature/signature.dart';

/// Valida que un buffer comience con la cabecera mágica PNG (\x89PNG\r\n\x1a\n).
bool esPngValido(Uint8List? bytes) {
  if (bytes == null || bytes.length < 16) return false;
  return bytes[0] == 0x89 &&
      bytes[1] == 0x50 &&
      bytes[2] == 0x4E &&
      bytes[3] == 0x47 &&
      bytes[4] == 0x0D &&
      bytes[5] == 0x0A &&
      bytes[6] == 0x1A &&
      bytes[7] == 0x0A;
}

/// Exporta los trazos de un [SignatureController] 100% en CPU usando `package:image`
/// (evita por completo la lectura de texturas offscreen de Impeller en Android que
/// puede corromper el PNG con franjas de UI).
///
/// Siempre genera un PNG válido de tinta negra pura (#000000) sobre fondo blanco
/// opaco (#FFFFFF). Si se desea dimensiones fijas (ej. perfil 560x220), centrará
/// el trazo proporcionalmente dentro de [width] x [height].
Future<Uint8List?> exportSignatureToCleanPng(
  SignatureController ctrl, {
  int? width,
  int? height,
  double strokeWidth = 3.0,
}) async {
  if (ctrl.isEmpty) return null;
  final List<Point> pts = List<Point>.from(ctrl.points);
  if (pts.isEmpty) return null;

  double minX = pts.first.offset.dx;
  double maxX = minX;
  double minY = pts.first.offset.dy;
  double maxY = minY;
  for (final p in pts) {
    if (p.offset.dx < minX) minX = p.offset.dx;
    if (p.offset.dx > maxX) maxX = p.offset.dx;
    if (p.offset.dy < minY) minY = p.offset.dy;
    if (p.offset.dy > maxY) maxY = p.offset.dy;
  }

  final double pad = math.max(8.0, strokeWidth * 2.5);
  final double rawW = math.max(1.0, maxX - minX);
  final double rawH = math.max(1.0, maxY - minY);

  final int outW = width ?? math.max(120, (rawW + pad * 2).ceil());
  final int outH = height ?? math.max(60, (rawH + pad * 2).ceil());

  final double availW = math.max(1.0, outW - pad * 2);
  final double availH = math.max(1.0, outH - pad * 2);
  final double scale = (width != null || height != null)
      ? math.min(availW / rawW, availH / rawH)
      : 1.0;

  final double drawW = rawW * scale;
  final double drawH = rawH * scale;
  final double offsetX = (outW - drawW) / 2.0 - minX * scale;
  final double offsetY = (outH - drawH) / 2.0 - minY * scale;

  final img.Image canvasImg = img.Image(
    width: outW,
    height: outH,
    numChannels: 4,
  );
  final img.Color whiteBg = img.ColorRgba8(255, 255, 255, 255);
  final img.Color blackInk = img.ColorRgba8(0, 0, 0, 255);
  img.fill(canvasImg, color: whiteBg);

  final num effThickness = math.max(2.0, strokeWidth * (scale < 1.0 ? math.max(0.7, scale) : 1.0));
  final int dotRadius = math.max(1, (effThickness / 2.0).round());

  int tx(double x) => (x * scale + offsetX).round().clamp(0, outW - 1);
  int ty(double y) => (y * scale + offsetY).round().clamp(0, outH - 1);

  for (int i = 0; i < pts.length; i++) {
    final Point cur = pts[i];
    final int cx = tx(cur.offset.dx);
    final int cy = ty(cur.offset.dy);
    if (i + 1 < pts.length && pts[i + 1].type == PointType.move) {
      final Point nxt = pts[i + 1];
      final int nx = tx(nxt.offset.dx);
      final int ny = ty(nxt.offset.dy);
      img.drawLine(
        canvasImg,
        x1: cx,
        y1: cy,
        x2: nx,
        y2: ny,
        color: blackInk,
        antialias: true,
        thickness: effThickness,
      );
      img.fillCircle(canvasImg, x: cx, y: cy, radius: dotRadius, color: blackInk);
    } else {
      img.fillCircle(canvasImg, x: cx, y: cy, radius: dotRadius, color: blackInk);
    }
  }

  final Uint8List encoded = Uint8List.fromList(img.encodePng(canvasImg.convert(numChannels: 3)));
  return esPngValido(encoded) ? encoded : null;
}

/// Decodifica bytes PNG/imagen y aplana cualquier canal alfa sobre fondo blanco
/// opaco (#FFFFFF) en formato RGB (3 canales sin alfa) para garantizar impresión
/// limpia en PDF sin artefactos GPU ni SMask.
Uint8List? sanitizeSignaturePngBytes(Uint8List? rawBytes) {
  if (rawBytes == null || rawBytes.isEmpty) return null;
  try {
    final img.Image? decoded = img.decodeImage(rawBytes);
    if (decoded == null || decoded.width <= 0 || decoded.height <= 0) {
      return esPngValido(rawBytes) ? rawBytes : null;
    }
    final img.Image rgba = decoded.numChannels == 4
        ? decoded
        : decoded.convert(numChannels: 4);
    final img.Image flattened = img.Image(
      width: rgba.width,
      height: rgba.height,
      numChannels: 4,
    );
    img.fill(flattened, color: img.ColorRgba8(255, 255, 255, 255));
    img.compositeImage(flattened, rgba);
    final img.Image rgb = flattened.convert(numChannels: 3);
    final Uint8List out = Uint8List.fromList(img.encodePng(rgb));
    return esPngValido(out) ? out : rawBytes;
  } catch (_) {
    return esPngValido(rawBytes) ? rawBytes : null;
  }
}
