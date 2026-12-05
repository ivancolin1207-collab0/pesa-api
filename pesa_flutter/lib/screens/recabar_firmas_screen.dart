// lib/screens/recabar_firmas_screen.dart
// Pantalla exclusiva de Administrador para recabar la firma de cualquier usuario
// (Logística, Recepción, Técnicos, Admin) en el pad táctil del Z Fold8 Ultra / Tablet
// y guardarla en su perfil para uso inmediato al revisar Informes de Ajuste.
import 'dart:convert';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:signature/signature.dart';

import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../services/solicitudes_firma_service.dart';
import '../theme/pesa_theme.dart';
import '../widgets/app_shell.dart';
import '../widgets/pesa_components.dart';
import '../widgets/signature_shield.dart';
import '../utils/signature_png_exporter.dart';

class RecabarFirmasScreen extends StatefulWidget {
  final int? initialUsuarioId;
  const RecabarFirmasScreen({super.key, this.initialUsuarioId});

  @override
  State<RecabarFirmasScreen> createState() => _RecabarFirmasScreenState();
}

class _RecabarFirmasScreenState extends State<RecabarFirmasScreen> {
  final SignatureController _ctrl = SignatureController(
    penStrokeWidth: 3.2,
    penColor: PesaColors.signatureInk,
    exportPenColor: PesaColors.signatureInk,
    exportBackgroundColor: Colors.transparent,
  );
  final TextEditingController _puestoCtrl = TextEditingController();
  final TextEditingController _searchCtrl = TextEditingController();

  bool _loading = true;
  bool _saving = false;
  bool _hasStroke = false;
  String? _errorMsg;
  List<Map<String, dynamic>> _usuarios = [];
  Map<String, dynamic>? _seleccionado;

  @override
  void initState() {
    super.initState();
    _ctrl.addListener(_onDraw);
    _cargarUsuarios();
  }

  void _onDraw() {
    final has = _ctrl.isNotEmpty;
    if (has != _hasStroke && mounted) {
      setState(() => _hasStroke = has);
    }
  }

  @override
  void dispose() {
    _ctrl.removeListener(_onDraw);
    _ctrl.dispose();
    _puestoCtrl.dispose();
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _cargarUsuarios() async {
    setState(() {
      _loading = true;
      _errorMsg = null;
    });
    try {
      final list = await ApiService.instance.getAdminUsuariosFirmas();
      list.sort((a, b) {
        final sa = a['firma_solicitada_tablet'] == true ? 1 : 0;
        final sb = b['firma_solicitada_tablet'] == true ? 1 : 0;
        if (sa != sb) return sb.compareTo(sa);
        return (a['nombre_completo'] ?? '').toString().compareTo((b['nombre_completo'] ?? '').toString());
      });
      if (!mounted) return;
      setState(() {
        _usuarios = list;
        _loading = false;
        if (_seleccionado != null) {
          final idSel = _seleccionado!['id'];
          _seleccionado = list.firstWhere(
            (u) => u['id'] == idSel,
            orElse: () => list.isNotEmpty ? list.first : _seleccionado!,
          );
        } else if (list.isNotEmpty) {
          Map<String, dynamic> target = list.first;
          if (widget.initialUsuarioId != null) {
            target = list.firstWhere(
              (u) => int.tryParse('${u['id'] ?? ''}') == widget.initialUsuarioId,
              orElse: () => list.first,
            );
          }
          _seleccionarUsuario(target);
        }
      });
    } catch (e) {
      if (!mounted) return;
      final raw = e.toString().replaceFirst('Exception: ', '');
      setState(() {
        _loading = false;
        _errorMsg = raw.contains('SocketException') || raw.contains('TimeoutException')
            ? 'Sin conexión a Render. Verifica internet e intenta recargar.'
            : raw;
      });
    }
  }

  void _seleccionarUsuario(Map<String, dynamic> u) {
    _ctrl.clear();
    setState(() {
      _seleccionado = u;
      _hasStroke = false;
      _puestoCtrl.text = (u['puesto_firma'] ?? u['rol'] ?? '').toString();
    });
  }

  Future<void> _guardarFirmaSeleccionada() async {
    final u = _seleccionado;
    if (u == null) return;
    if (_ctrl.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Traza primero la firma sobre el recuadro blanco.')),
      );
      return;
    }
    setState(() => _saving = true);
    try {
      final Uint8List? png = await exportSignatureToCleanPng(_ctrl);
      if (png == null || png.isEmpty) {
        throw Exception('No se pudo exportar la imagen PNG de la firma.');
      }
      final b64 = base64Encode(png);
      final uid = int.tryParse(u['id'].toString()) ?? 0;
      final res = await ApiService.instance.guardarFirmaUsuarioAdmin(
        uid,
        firmaBase64: b64,
        puestoFirma: _puestoCtrl.text.trim(),
      );
      if (!mounted) return;
      _ctrl.clear();
      try {
        context.read<SolicitudesFirmaService>().marcarCompletadaLocal(uid);
      } catch (_) {}
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Firma de ${u['nombre_completo']} guardada y sincronizada hacia Windows.'),
          backgroundColor: const Color(0xFF16A34A),
        ),
      );
      if (res != null) {
        await _cargarUsuarios();
      }
    } catch (e) {
      if (!mounted) return;
      final raw = e.toString().replaceFirst('Exception: ', '');
      final msg = raw.contains('SocketException') || raw.contains('TimeoutException')
          ? 'Sin conexión a Render: verifica WiFi/datos para sincronizar la firma.'
          : 'Error al guardar firma: $raw';
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(msg),
          backgroundColor: const Color(0xFFC8102E),
        ),
      );
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final auth = context.watch<AuthService>();
    final c = PesaColors.of(context);
    final media = MediaQuery.of(context);
    final isWide = media.size.width >= 720;

    if (!auth.isAdmin) {
      return AppShell(
        currentRoute: '/recabar-firmas',
        child: Scaffold(
          backgroundColor: c.canvas,
          body: Center(
            child: PesaCard(
              padding: const EdgeInsets.all(24),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(Icons.lock_outline_rounded, size: 42, color: c.brandAccent),
                  const SizedBox(height: 12),
                  Text('Acceso exclusivo de Administrador', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary)),
                  const SizedBox(height: 6),
                  Text(
                    'Únicamente el Administrador puede recabar firmas de otros usuarios en su dispositivo.',
                    textAlign: TextAlign.center,
                    style: TextStyle(fontSize: 12.5, color: c.textSecondary),
                  ),
                ],
              ),
            ),
          ),
        ),
      );
    }

    final q = _searchCtrl.text.trim().toLowerCase();
    final filtrados = _usuarios.where((u) {
      if (q.isEmpty) return true;
      return u.values.any((v) => (v ?? '').toString().toLowerCase().contains(q));
    }).toList();

    return AppShell(
      currentRoute: '/recabar-firmas',
      child: Scaffold(
        backgroundColor: c.canvas,
        appBar: isWide
            ? null
            : AppBar(
                backgroundColor: c.surface,
                surfaceTintColor: Colors.transparent,
                elevation: 0,
                leading: IconButton(
                  icon: Icon(Icons.menu_rounded, color: c.textPrimary),
                  onPressed: () => AppShell.toggleMenu(context),
                ),
                title: const Text('Recabar Firmas de Usuarios'),
                actions: [
                  IconButton(
                    icon: Icon(Icons.refresh_rounded, color: c.textPrimary),
                    onPressed: _loading ? null : _cargarUsuarios,
                  ),
                ],
              ),
        body: SafeArea(
          child: SigningScrollLock(
            builder: (ctx, scrollPhysics, isSigning) {
              final listWidget = _buildUsersList(c, filtrados);
              final padWidget = _buildSignatureCollector(c);

              return SingleChildScrollView(
                physics: isSigning ? const NeverScrollableScrollPhysics() : scrollPhysics,
                padding: const EdgeInsets.all(18),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text('Recabar Firmas de Usuarios', style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: c.textPrimary)),
                              const SizedBox(height: 2),
                              Text(
                                'Captura en persona la firma de Logística, Recepción o Técnicos y guárdala directamente en su perfil.',
                                style: TextStyle(fontSize: 12.5, color: c.textSecondary),
                              ),
                            ],
                          ),
                        ),
                        IconButton(
                          tooltip: 'Actualizar lista',
                          onPressed: _loading ? null : _cargarUsuarios,
                          icon: Icon(Icons.sync_rounded, color: c.textPrimary),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),
                    if (_errorMsg != null)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 12),
                        child: PesaCard(
                          padding: const EdgeInsets.all(14),
                          child: Text(_errorMsg!, style: TextStyle(color: c.dotRed)),
                        ),
                      ),
                    if (isWide)
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          SizedBox(width: 340, child: listWidget),
                          const SizedBox(width: 16),
                          Expanded(child: padWidget),
                        ],
                      )
                    else ...[
                      listWidget,
                      const SizedBox(height: 16),
                      padWidget,
                    ],
                  ],
                ),
              );
            },
          ),
        ),
      ),
    );
  }

  Widget _buildUsersList(PesaPalette c, List<Map<String, dynamic>> filtrados) {
    return PesaCard(
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          TextField(
            controller: _searchCtrl,
            onChanged: (_) => setState(() {}),
            decoration: const InputDecoration(
              hintText: 'Buscar usuario o rol...',
              prefixIcon: Icon(Icons.search_rounded, size: 18),
              isDense: true,
            ),
          ),
          const SizedBox(height: 10),
          if (_loading)
            const Padding(
              padding: EdgeInsets.all(24),
              child: Center(child: CircularProgressIndicator()),
            )
          else if (_errorMsg != null)
            Padding(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    _errorMsg!,
                    style: TextStyle(color: c.brandAccent, fontSize: 12.5, fontWeight: FontWeight.w600),
                  ),
                  const SizedBox(height: 8),
                  OutlinedButton.icon(
                    onPressed: _cargarUsuarios,
                    icon: const Icon(Icons.refresh_rounded, size: 16),
                    label: const Text('Reintentar'),
                  ),
                ],
              ),
            )
          else
            ...filtrados.map((u) {
              final selected = _seleccionado?['id'] == u['id'];
              final tiene = u['tiene_firma'] == true;
              final solicitada = u['firma_solicitada_tablet'] == true;
              final rol = (u['rol'] ?? '').toString();
              return InkWell(
                borderRadius: BorderRadius.circular(8),
                onTap: () => _seleccionarUsuario(u),
                child: Container(
                  margin: const EdgeInsets.only(bottom: 6),
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                  decoration: BoxDecoration(
                    color: selected ? c.surfaceElevated : c.surface,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(
                      color: selected ? c.brandAccent : (solicitada ? c.brandAccent.withOpacity(0.55) : c.border),
                      width: selected ? 1.4 : 1.0,
                    ),
                  ),
                  child: Row(
                    children: [
                      Container(
                        width: 7,
                        height: 7,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: solicitada ? const Color(0xFFC8102E) : (tiene ? c.dotGreen : c.dotAmber),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    (u['nombre_completo'] ?? '').toString(),
                                    style: TextStyle(
                                      fontWeight: FontWeight.w600,
                                      color: c.textPrimary,
                                      fontSize: 13.5,
                                    ),
                                  ),
                                ),
                                if (solicitada)
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                                    decoration: BoxDecoration(
                                      color: const Color(0xFFC8102E),
                                      borderRadius: BorderRadius.circular(999),
                                    ),
                                    child: const Text(
                                      'Solicitada desde PC',
                                      style: TextStyle(
                                        color: Colors.white,
                                        fontSize: 10,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                              ],
                            ),
                            Text(
                              '$rol · ${tiene ? "Firma guardada" : "Sin firma"}',
                              style: TextStyle(color: c.textSecondary, fontSize: 11.5),
                            ),
                          ],
                        ),
                      ),
                      Icon(Icons.chevron_right_rounded, color: c.textTertiary, size: 18),
                    ],
                  ),
                ),
              );
            }),
        ],
      ),
    );
  }

  Widget _buildSignatureCollector(PesaPalette c) {
    final u = _seleccionado;
    if (u == null) {
      return PesaCard(
        padding: const EdgeInsets.all(24),
        child: Center(
          child: Text('Selecciona un usuario para capturar su firma.', style: TextStyle(fontSize: 12.5, color: c.textSecondary)),
        ),
      );
    }
    final b64Actual = (u['firma_base64'] ?? '').toString();
    Uint8List? previewBytes;
    if (b64Actual.isNotEmpty) {
      try {
        previewBytes = base64Decode(b64Actual);
      } catch (_) {}
    }

    return PesaCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(u['nombre_completo']?.toString() ?? '', style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary)),
          const SizedBox(height: 2),
          Text(
            'Rol: ${u['rol'] ?? ''}  ·  Usuario: ${u['usuario'] ?? ''}',
            style: TextStyle(fontSize: 12.5, color: c.textSecondary),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _puestoCtrl,
            decoration: const InputDecoration(
              labelText: 'Puesto / Cargo en Informe de Ajuste',
              isDense: true,
            ),
          ),
          const SizedBox(height: 14),
          if (previewBytes != null) ...[
            Text('Firma guardada actualmente en perfil:', style: TextStyle(fontSize: 12.5, color: c.textSecondary)),
            const SizedBox(height: 6),
            Container(
              height: 84,
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: PesaColors.signatureCanvas, // #FFFFFF blindado
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: c.borderStrong),
              ),
              child: Image.memory(previewBytes, fit: BoxFit.contain),
            ),
            const SizedBox(height: 14),
          ],
          Text('Nueva firma táctil (dedo o S Pen):', style: TextStyle(fontSize: 12.5, color: c.textSecondary)),
          const SizedBox(height: 6),
          PesaSignatureFrame(
            height: 195,
            hasSignature: _hasStroke,
            hintText: 'Firme aquí — ${u['nombre_completo'] ?? ''}',
            child: SignatureGestureShield(
              child: Signature(
                controller: _ctrl,
                backgroundColor: PesaColors.signatureCanvas,
              ),
            ),
          ),
          const SizedBox(height: 14),
          Row(
            children: [
              OutlinedButton.icon(
                onPressed: _saving ? null : () => _ctrl.clear(),
                icon: const Icon(Icons.cleaning_services_outlined, size: 18),
                label: const Text('Limpiar'),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: FilledButton.icon(
                  onPressed: _saving ? null : _guardarFirmaSeleccionada,
                  icon: _saving
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                        )
                      : const Icon(Icons.check_rounded, size: 18),
                  label: Text(_saving ? 'Guardando...' : 'Guardar Firma en Perfil'),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
