// lib/screens/informes_ajuste_screen.dart
// Revisión, estampado automático de firma de Logística/Recepción/Admin,
// vista previa PDF 2 páginas y envío por correo con CC a recepcion@basculaspesa.com.mx.
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../services/api_service.dart';
import '../services/auth_service.dart';
import '../theme/pesa_theme.dart';
import '../widgets/app_shell.dart';
import '../widgets/pesa_components.dart';

class InformesAjusteScreen extends StatefulWidget {
  const InformesAjusteScreen({super.key});

  @override
  State<InformesAjusteScreen> createState() => _InformesAjusteScreenState();
}

class _InformesAjusteScreenState extends State<InformesAjusteScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  bool _loading = true;
  bool _busyAction = false;
  List<Map<String, dynamic>> _informes = [];
  Map<String, dynamic>? _selected;

  @override
  void initState() {
    super.initState();
    _cargarInformes();
  }

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _cargarInformes() async {
    setState(() => _loading = true);
    final rows = await ApiService.instance.getInformesAjuste(filtro: _searchCtrl.text.trim());
    if (!mounted) return;
    setState(() {
      _informes = rows;
      _loading = false;
      if (_selected != null) {
        final sid = _selected!['id'];
        _selected = rows.firstWhere((e) => e['id'] == sid, orElse: () => _selected!);
      } else if (rows.isNotEmpty) {
        _selected = rows.first;
      }
    });
  }

  Future<void> _verPdf(Map<String, dynamic> inf) async {
    final id = int.tryParse(inf['id'].toString()) ?? 0;
    if (id <= 0) return;
    setState(() => _busyAction = true);
    try {
      final bytes = await ApiService.instance.descargarPdfInformeAjuste(id);
      if (!mounted) return;
      if (bytes == null || bytes.isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('No se pudo descargar el PDF del informe.')),
        );
        return;
      }
      context.push('/pdf-viewer', extra: {
        'pdfBytes': bytes,
        'folio': '${inf['numero_informe'] ?? 'Informe'} (${inf['folio_os'] ?? ''})',
      });
    } finally {
      if (mounted) setState(() => _busyAction = false);
    }
  }

  Future<void> _revisarYFirmar(Map<String, dynamic> inf) async {
    final id = int.tryParse(inf['id'].toString()) ?? 0;
    if (id <= 0) return;
    setState(() => _busyAction = true);
    try {
      final updated = await ApiService.instance.revisarFirmarInformeAjuste(id);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Informe ${updated['numero_informe'] ?? ''} revisado y firmado automáticamente.'),
          backgroundColor: const Color(0xFF16A34A),
        ),
      );
      await _cargarInformes();
    } catch (e) {
      if (!mounted) return;
      final msg = e.toString().replaceFirst('Exception: ', '');
      final faltaFirma = msg.toLowerCase().contains('no tiene firma');
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(msg),
          backgroundColor: const Color(0xFFC8102E),
          action: faltaFirma
              ? SnackBarAction(
                  label: 'Ir a Mi Firma',
                  textColor: Colors.white,
                  onPressed: () => context.go('/mi-firma'),
                )
              : null,
        ),
      );
    } finally {
      if (mounted) setState(() => _busyAction = false);
    }
  }

  Future<void> _enviarCorreoDialog(Map<String, dynamic> inf) async {
    final id = int.tryParse(inf['id'].toString()) ?? 0;
    if (id <= 0) return;
    final esEnt = inf['es_entrenamiento'] == true ||
        (inf['numero_informe'] ?? '').toString().startsWith('ENT-');
    final mailCtrl = TextEditingController(text: (inf['correo_destino'] ?? '').toString());
    final c = PesaColors.of(context);

    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: c.surface,
        surfaceTintColor: Colors.transparent,
        title: Text('Enviar Informe ${inf['numero_informe'] ?? ''}'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextField(
              controller: mailCtrl,
              keyboardType: TextInputType.emailAddress,
              decoration: const InputDecoration(
                labelText: 'Correo electrónico del cliente *',
                hintText: 'cliente@empresa.com',
              ),
            ),
            const SizedBox(height: 10),
            Text(
              esEnt
                  ? 'Modo Entrenamiento: NO enviará copia a recepción.'
                  : 'Se enviará automáticamente copia (CC) a recepcion@basculaspesa.com.mx',
              style: TextStyle(fontSize: 12.5, color: c.textSecondary),
            ),
          ],
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancelar')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Enviar')),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    final dest = mailCtrl.text.trim();
    if (!dest.contains('@')) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Ingresa un correo electrónico válido.')),
      );
      return;
    }

    setState(() => _busyAction = true);
    try {
      final res = await ApiService.instance.enviarInformeAjuste(id, dest);
      if (!mounted) return;
      final ccTxt = (res['correo_cc'] ?? '').toString();
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            ccTxt.isNotEmpty ? 'Enviado a $dest (CC: $ccTxt)' : 'Enviado a $dest',
          ),
          backgroundColor: const Color(0xFF16A34A),
        ),
      );
      await _cargarInformes();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(e.toString().replaceFirst('Exception: ', '')),
          backgroundColor: const Color(0xFFC8102E),
        ),
      );
    } finally {
      if (mounted) setState(() => _busyAction = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final auth = context.watch<AuthService>();
    final c = PesaColors.of(context);
    final isWide = MediaQuery.of(context).size.width >= 720;

    return AppShell(
      currentRoute: '/informes-ajuste',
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
                title: const Text('Informes de Ajuste'),
                actions: [
                  IconButton(
                    icon: Icon(Icons.sync_rounded, color: c.textPrimary),
                    onPressed: _loading ? null : _cargarInformes,
                  ),
                ],
              ),
        body: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('Informes de Servicio (Ajuste)', style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: c.textPrimary)),
                          Text(
                            'Revisión, estampado automático de firma y envío PDF NOM-010-SCFI-1994',
                            style: TextStyle(fontSize: 12.5, color: c.textSecondary),
                          ),
                        ],
                      ),
                    ),
                    IconButton(
                      onPressed: _loading ? null : _cargarInformes,
                      icon: Icon(Icons.refresh_rounded, color: c.textPrimary),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _searchCtrl,
                  onSubmitted: (_) => _cargarInformes(),
                  decoration: InputDecoration(
                    hintText: 'Buscar por informe (P2935), folio OS o cliente...',
                    prefixIcon: const Icon(Icons.search_rounded, size: 18),
                    suffixIcon: IconButton(
                      icon: const Icon(Icons.arrow_forward_rounded, size: 18),
                      onPressed: _cargarInformes,
                    ),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 12),
                Expanded(
                  child: _loading
                      ? const Center(child: CircularProgressIndicator())
                      : _informes.isEmpty
                          ? Center(child: Text('No hay informes de ajuste registrados aún.', style: TextStyle(fontSize: 12.5, color: c.textSecondary)))
                          : isWide
                              ? Row(
                                  crossAxisAlignment: CrossAxisAlignment.stretch,
                                  children: [
                                    SizedBox(width: 340, child: _buildList(c)),
                                    const SizedBox(width: 14),
                                    Expanded(child: _buildDetail(c, auth)),
                                  ],
                                )
                              : ListView.separated(
                                  itemCount: _informes.length,
                                  separatorBuilder: (_, __) => const SizedBox(height: 10),
                                  itemBuilder: (_, i) => _buildMobileCard(c, auth, _informes[i]),
                                ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildList(PesaPalette c) {
    return PesaCard(
      padding: const EdgeInsets.all(10),
      child: ListView.separated(
        itemCount: _informes.length,
        separatorBuilder: (_, __) => const SizedBox(height: 6),
        itemBuilder: (_, i) {
          final inf = _informes[i];
          final sel = _selected?['id'] == inf['id'];
          final firmado = inf['tiene_firma_revisor'] == true;
          return InkWell(
            borderRadius: BorderRadius.circular(8),
            onTap: () => setState(() => _selected = inf),
            child: Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: sel ? c.surfaceElevated : c.surface,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: sel ? c.brandAccent : c.border),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Container(
                        width: 7,
                        height: 7,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: firmado ? c.dotGreen : c.dotAmber,
                        ),
                      ),
                      const SizedBox(width: 8),
                      Text(
                        '${inf['numero_informe'] ?? ''} · ${inf['folio_os'] ?? ''}',
                        style: TextStyle(fontWeight: FontWeight.w700, color: c.textPrimary),
                      ),
                    ],
                  ),
                  const SizedBox(height: 4),
                  Text(inf['cliente_nombre']?.toString() ?? '', style: TextStyle(color: c.textPrimary, fontSize: 12.5)),
                  Text(
                    'Clase ${inf['clase_exactitud'] ?? 'III'} · ${inf['estado'] ?? 'Borrador'}',
                    style: TextStyle(fontSize: 12.5, color: c.textSecondary),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildDetail(PesaPalette c, AuthService auth) {
    final inf = _selected;
    if (inf == null) return const SizedBox.shrink();
    return SingleChildScrollView(child: _buildMobileCard(c, auth, inf));
  }

  Widget _buildMobileCard(PesaPalette c, AuthService auth, Map<String, dynamic> inf) {
    final rev = (inf['reviso_nombre'] ?? '').toString();
    final puedeFirmar = auth.puedeRevisarInforme;
    return PesaCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            '${inf['numero_informe'] ?? ''} — ${inf['cliente_nombre'] ?? ''}',
            style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.textPrimary),
          ),
          const SizedBox(height: 4),
          Text(
            'OS: ${inf['folio_os'] ?? ''}  ·  Clase NOM-010: ${inf['clase_exactitud'] ?? 'III'}  ·  Estado: ${inf['estado'] ?? ''}',
            style: TextStyle(fontSize: 12.5, color: c.textSecondary),
          ),
          const SizedBox(height: 8),
          Text(
            'Equipo: ${inf['marca'] ?? ''} ${inf['modelo'] ?? ''} · S/N ${inf['numero_serie'] ?? '—'}',
            style: TextStyle(color: c.textPrimary, fontSize: 13),
          ),
          const SizedBox(height: 4),
          Text(
            'Dictamen: ${inf['dictamen'] ?? '—'}',
            style: TextStyle(fontWeight: FontWeight.w600, color: c.textPrimary, fontSize: 13),
          ),
          const SizedBox(height: 4),
          Text(
            rev.isNotEmpty ? 'Revisó: $rev (${inf['reviso_puesto'] ?? ''})' : 'Revisó: Pendiente de firma',
            style: TextStyle(fontSize: 12.5, color: c.textSecondary),
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              OutlinedButton.icon(
                onPressed: _busyAction ? null : () => _verPdf(inf),
                icon: const Icon(Icons.picture_as_pdf_outlined, size: 18),
                label: const Text('PDF (2 págs)'),
              ),
              if (puedeFirmar)
                FilledButton.icon(
                  onPressed: _busyAction ? null : () => _revisarYFirmar(inf),
                  icon: const Icon(Icons.verified_outlined, size: 18),
                  label: const Text('Revisar y Estampar Mi Firma'),
                ),
              OutlinedButton.icon(
                onPressed: _busyAction ? null : () => _enviarCorreoDialog(inf),
                icon: const Icon(Icons.email_outlined, size: 18),
                label: const Text('Enviar Correo'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
