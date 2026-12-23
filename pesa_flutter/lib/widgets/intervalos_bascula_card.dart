// lib/widgets/intervalos_bascula_card.dart
// Selector modular y captura de báscula de intervalos múltiples (OIML R 76 / NOM-010-SCFI)
// Por default: "No" (colapsado para no saturar instrumentos de un solo intervalo).
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../services/metrology_helper.dart';
import '../theme/pesa_theme.dart';
import 'pesa_components.dart';

typedef IntervalosChangedCallback = void Function(({
  bool esMulti,
  List<Map<String, double>> intervalos,
  String? intervalosJson,
  bool isValid,
  String? error,
  double? capMax,
  double? divMin,
}) value);

class _IntervaloRowCtrl {
  final TextEditingController desdeCtrl;
  final TextEditingController hastaCtrl;
  final TextEditingController dCtrl;

  _IntervaloRowCtrl({
    String desde = '',
    String hasta = '',
    String d = '',
  })  : desdeCtrl = TextEditingController(text: desde),
        hastaCtrl = TextEditingController(text: hasta),
        dCtrl = TextEditingController(text: d);

  void dispose() {
    desdeCtrl.dispose();
    hastaCtrl.dispose();
    dCtrl.dispose();
  }
}

class IntervalosBasculaCard extends StatefulWidget {
  final bool esMultiIntervalo;
  final List<Map<String, double>> intervalos;
  final double? baseCapacidad;
  final double? baseDivision;
  final String unidad;
  final bool readOnly;
  final IntervalosChangedCallback onChanged;

  const IntervalosBasculaCard({
    super.key,
    required this.esMultiIntervalo,
    required this.intervalos,
    required this.onChanged,
    this.baseCapacidad,
    this.baseDivision,
    this.unidad = 'kg',
    this.readOnly = false,
  });

  @override
  State<IntervalosBasculaCard> createState() => _IntervalosBasculaCardState();
}

class _IntervalosBasculaCardState extends State<IntervalosBasculaCard> {
  late bool _esMulti;
  final List<_IntervaloRowCtrl> _rows = [];
  String _lastEmittedSig = '';
  bool _internalMutating = false;

  @override
  void initState() {
    super.initState();
    _esMulti = widget.esMultiIntervalo;
    _loadRowsFromList(widget.intervalos);
    _lastEmittedSig = _signatureFor(_esMulti, widget.intervalos);
  }

  @override
  void didUpdateWidget(IntervalosBasculaCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    final incomingSig = _signatureFor(widget.esMultiIntervalo, widget.intervalos);
    if (incomingSig != _lastEmittedSig &&
        (widget.esMultiIntervalo != _esMulti ||
            jsonEncode(widget.intervalos) != jsonEncode(_collectRawList()))) {
      _internalMutating = true;
      _esMulti = widget.esMultiIntervalo;
      _loadRowsFromList(widget.intervalos);
      _lastEmittedSig = incomingSig;
      _internalMutating = false;
    }
  }

  @override
  void dispose() {
    for (final r in _rows) {
      r.dispose();
    }
    super.dispose();
  }

  String _fmtNum(double v) {
    final s = v.toStringAsFixed(6).replaceAll(RegExp(r'\.?0+$'), '');
    return s == '-0' ? '0' : s;
  }

  String _signatureFor(bool flag, List<Map<String, double>> ivs) =>
      '$flag|${jsonEncode(ivs)}';

  void _clearRows() {
    for (final r in _rows) {
      r.dispose();
    }
    _rows.clear();
  }

  void _loadRowsFromList(List<Map<String, double>> list) {
    _clearRows();
    if (!_esMulti && list.isEmpty) return;
    if (list.isNotEmpty) {
      for (final iv in list) {
        _rows.add(_IntervaloRowCtrl(
          desde: _fmtNum(iv['desde'] ?? 0),
          hasta: _fmtNum(iv['hasta'] ?? 0),
          d: _fmtNum(iv['d'] ?? 0),
        ));
      }
      if (_rows.isNotEmpty) {
        _rows.first.desdeCtrl.text = '0';
      }
      return;
    }
    _seedDefaultTwoRows();
  }

  void _seedDefaultTwoRows() {
    _clearRows();
    final cap = widget.baseCapacidad;
    final div = widget.baseDivision;
    if (cap != null && cap > 0 && div != null && div > 0) {
      final h1 = double.parse((cap * 0.5).toStringAsFixed(6));
      final d2 = double.parse((div * 2.0).toStringAsFixed(6));
      _rows.add(_IntervaloRowCtrl(desde: '0', hasta: _fmtNum(h1), d: _fmtNum(div)));
      _rows.add(_IntervaloRowCtrl(desde: _fmtNum(h1), hasta: _fmtNum(cap), d: _fmtNum(d2)));
    } else {
      _rows.add(_IntervaloRowCtrl(desde: '0', hasta: '', d: ''));
      _rows.add(_IntervaloRowCtrl(desde: '', hasta: '', d: ''));
    }
  }

  void _rechainDesde() {
    if (_rows.isEmpty) return;
    _rows.first.desdeCtrl.text = '0';
    for (int i = 1; i < _rows.length; i++) {
      final prevHasta = _rows[i - 1].hastaCtrl.text.trim();
      if (_rows[i].desdeCtrl.text != prevHasta) {
        _rows[i].desdeCtrl.text = prevHasta;
      }
    }
  }

  List<Map<String, double>> _collectRawList() {
    final out = <Map<String, double>>[];
    for (int i = 0; i < _rows.length; i++) {
      final d0 = double.tryParse(_rows[i].desdeCtrl.text.trim().replaceAll(',', '.'));
      final d1 = double.tryParse(_rows[i].hastaCtrl.text.trim().replaceAll(',', '.'));
      final dv = double.tryParse(_rows[i].dCtrl.text.trim().replaceAll(',', '.'));
      if (d0 != null && d1 != null && dv != null) {
        out.add({'desde': d0, 'hasta': d1, 'd': dv});
      }
    }
    return out;
  }

  ({
    bool esMulti,
    List<Map<String, double>> intervalos,
    String? intervalosJson,
    bool isValid,
    String? error,
    double? capMax,
    double? divMin,
  }) _evaluate() {
    if (!_esMulti) {
      return (
        esMulti: false,
        intervalos: const <Map<String, double>>[],
        intervalosJson: null,
        isValid: true,
        error: null,
        capMax: widget.baseCapacidad,
        divMin: widget.baseDivision,
      );
    }

    // Verificar primero que ninguna fila tenga campos incompletos
    if (_rows.length < 2) {
      return (
        esMulti: true,
        intervalos: const <Map<String, double>>[],
        intervalosJson: null,
        isValid: false,
        error: 'Captura al menos 2 intervalos encadenados.',
        capMax: null,
        divMin: null,
      );
    }
    for (int i = 0; i < _rows.length; i++) {
      final h = double.tryParse(_rows[i].hastaCtrl.text.trim().replaceAll(',', '.'));
      final d = double.tryParse(_rows[i].dCtrl.text.trim().replaceAll(',', '.'));
      if (h == null || d == null) {
        return (
          esMulti: true,
          intervalos: _collectRawList(),
          intervalosJson: null,
          isValid: false,
          error: 'Completa "Hasta" y división "d" del intervalo ${i + 1}.',
          capMax: null,
          divMin: null,
        );
      }
    }

    final norm = normalizarIntervalos(
      esMultiIntervalo: true,
      intervalos: _collectRawList(),
      capacidadMax: widget.baseCapacidad,
      divisionMin: widget.baseDivision,
      strict: false,
    );
    final ivs = (norm['intervalos'] as List<Map<String, double>>?) ?? const <Map<String, double>>[];
    return (
      esMulti: true,
      intervalos: ivs,
      intervalosJson: norm['intervalos_json'] as String?,
      isValid: norm['es_valido'] == true,
      error: norm['error']?.toString(),
      capMax: (norm['capacidad_max'] as num?)?.toDouble(),
      divMin: (norm['division_min'] as num?)?.toDouble(),
    );
  }

  void _emit() {
    if (_internalMutating) return;
    _rechainDesde();
    final res = _evaluate();
    _lastEmittedSig = _signatureFor(res.esMulti, res.intervalos);
    widget.onChanged(res);
    if (mounted) setState(() {});
  }

  void _setMode(bool multi) {
    if (widget.readOnly || _esMulti == multi) return;
    setState(() {
      _esMulti = multi;
      if (_esMulti && _rows.length < 2) {
        _seedDefaultTwoRows();
      }
    });
    _emit();
  }

  void _addRow() {
    if (widget.readOnly || _rows.length >= 6) return;
    final prevHasta = _rows.isNotEmpty ? _rows.last.hastaCtrl.text.trim() : '0';
    setState(() {
      _rows.add(_IntervaloRowCtrl(desde: prevHasta, hasta: '', d: ''));
    });
    _emit();
  }

  void _removeRow(int index) {
    if (widget.readOnly || _rows.length <= 2) return;
    setState(() {
      final r = _rows.removeAt(index);
      r.dispose();
      _rechainDesde();
    });
    _emit();
  }

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    final eval = _evaluate();
    final unit = widget.unidad.trim().isNotEmpty ? widget.unidad.trim() : 'kg';
    final resumen = eval.isValid && eval.intervalos.isNotEmpty
        ? formatearResumenIntervalos(eval.intervalos, unidad: unit)
        : '';

    return Card(
      margin: EdgeInsets.zero,
      elevation: 0,
      color: c.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(10),
        side: BorderSide(
          color: _esMulti
              ? (eval.isValid ? c.brandAccent.withValues(alpha: 0.45) : c.dotRed.withValues(alpha: 0.7))
              : c.border,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            LayoutBuilder(
              builder: (ctx, constraints) {
                final narrow = constraints.maxWidth < 430;
                final titleBlock = Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      '¿Es báscula de intervalos múltiples?',
                      style: TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 13.5,
                        color: c.textPrimary,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      _esMulti
                          ? 'Múltiples rangos encadenados (e₁, e₂, …) según NOM-010-SCFI'
                          : 'Por defecto “No” — instrumento con una sola división mínima (d)',
                      style: TextStyle(fontSize: 11.5, color: c.textSecondary),
                    ),
                  ],
                );
                final toggle = _ModeSegmented(
                  value: _esMulti,
                  readOnly: widget.readOnly,
                  onChanged: _setMode,
                );
                if (narrow) {
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      titleBlock,
                      const SizedBox(height: 8),
                      Align(alignment: Alignment.centerLeft, child: toggle),
                    ],
                  );
                }
                return Row(
                  children: [
                    Icon(
                      _esMulti ? Icons.linear_scale : Icons.straighten,
                      size: 20,
                      color: _esMulti ? c.brandAccent : c.textSecondary,
                    ),
                    const SizedBox(width: 12),
                    Expanded(child: titleBlock),
                    const SizedBox(width: 10),
                    toggle,
                  ],
                );
              },
            ),
            if (_esMulti) ...[
              const SizedBox(height: 12),
              Divider(height: 1, color: c.border),
              const SizedBox(height: 10),
              ...List.generate(_rows.length, (i) => _buildIntervalRow(context, i, unit, c)),
              const SizedBox(height: 6),
              Wrap(
                spacing: 8,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                alignment: WrapAlignment.spaceBetween,
                children: [
                  if (!widget.readOnly && _rows.length < 6)
                    OutlinedButton.icon(
                      onPressed: _addRow,
                      icon: const Icon(Icons.add, size: 16),
                      label: const Text('Agregar intervalo', style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600)),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: c.textPrimary,
                        side: BorderSide(color: c.borderStrong),
                        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                      ),
                    )
                  else
                    const SizedBox.shrink(),
                  Text(
                    '${_rows.length}/6 rangos · Cap. máx: ${eval.capMax != null ? '${_fmtNum(eval.capMax!)} $unit' : '—'}',
                    style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: c.textSecondary),
                  ),
                ],
              ),
              if (resumen.isNotEmpty) ...[
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                  decoration: BoxDecoration(
                    color: c.surfaceElevated,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: c.border),
                  ),
                  child: Row(
                    children: [
                      PesaSemanticDot(color: c.dotGreen, size: 6),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          resumen,
                          style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textPrimary),
                        ),
                      ),
                    ],
                  ),
                ),
              ] else if (eval.error != null) ...[
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                  decoration: BoxDecoration(
                    color: c.dotRed.withValues(alpha: 0.10),
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: c.dotRed.withValues(alpha: 0.35)),
                  ),
                  child: Row(
                    children: [
                      PesaSemanticDot(color: c.dotRed, size: 6),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          eval.error!,
                          style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.dotRed),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildIntervalRow(BuildContext context, int i, String unit, PesaPalette c) {
    final row = _rows[i];
    final canDelete = !widget.readOnly && _rows.length > 2;
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: LayoutBuilder(
        builder: (ctx, constraints) {
          final isCompact = constraints.maxWidth < 460;
          final badge = Container(
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
            decoration: BoxDecoration(
              color: c.surfaceElevated,
              borderRadius: BorderRadius.circular(6),
              border: Border.all(color: c.border),
            ),
            child: Text(
              'R${i + 1}',
              style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: c.textPrimary),
            ),
          );

          final desdeChip = Container(
            height: 40,
            padding: const EdgeInsets.symmetric(horizontal: 10),
            alignment: Alignment.centerLeft,
            decoration: BoxDecoration(
              color: c.surfaceElevated,
              borderRadius: BorderRadius.circular(8),
              border: Border.all(color: c.border),
            ),
            child: Text(
              row.desdeCtrl.text.trim().isEmpty ? 'Desde: —' : 'Desde: ${row.desdeCtrl.text.trim()} $unit',
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: c.textSecondary),
            ),
          );

          final hastaField = TextField(
            controller: row.hastaCtrl,
            enabled: !widget.readOnly,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[0-9.,]'))],
            style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: c.textPrimary),
            decoration: InputDecoration(
              labelText: 'Hasta ($unit) *',
              isDense: true,
              contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
              border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: c.borderStrong),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: c.brandAccent, width: 1.5),
              ),
            ),
            onChanged: (_) => _emit(),
          );

          final dField = TextField(
            controller: row.dCtrl,
            enabled: !widget.readOnly,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[0-9.,]'))],
            style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: c.textPrimary),
            decoration: InputDecoration(
              labelText: 'd ($unit) *',
              isDense: true,
              contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
              border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: c.borderStrong),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide(color: c.brandAccent, width: 1.5),
              ),
            ),
            onChanged: (_) => _emit(),
          );

          final deleteBtn = canDelete
              ? IconButton(
                  onPressed: () => _removeRow(i),
                  tooltip: 'Eliminar rango ${i + 1}',
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(minWidth: 32, minHeight: 32),
                  icon: Icon(Icons.close, size: 18, color: c.textSecondary),
                )
              : const SizedBox(width: 32);

          if (isCompact) {
            return Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: c.tableHeader,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: c.border),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Row(
                    children: [
                      badge,
                      const SizedBox(width: 8),
                      Expanded(child: Text(
                        row.desdeCtrl.text.trim().isEmpty ? 'Desde: —' : 'Desde ${row.desdeCtrl.text.trim()} $unit',
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: c.textSecondary),
                      )),
                      if (canDelete) deleteBtn,
                    ],
                  ),
                  const SizedBox(height: 8),
                  Row(
                    children: [
                      Expanded(child: hastaField),
                      const SizedBox(width: 8),
                      Expanded(child: dField),
                    ],
                  ),
                ],
              ),
            );
          }

          return Row(
            children: [
              badge,
              const SizedBox(width: 8),
              Expanded(flex: 3, child: desdeChip),
              const SizedBox(width: 8),
              Expanded(flex: 3, child: hastaField),
              const SizedBox(width: 8),
              Expanded(flex: 3, child: dField),
              const SizedBox(width: 4),
              deleteBtn,
            ],
          );
        },
      ),
    );
  }
}

class _ModeSegmented extends StatelessWidget {
  final bool value;
  final bool readOnly;
  final ValueChanged<bool> onChanged;

  const _ModeSegmented({
    required this.value,
    required this.readOnly,
    required this.onChanged,
  });

  @override
  Widget build(BuildContext context) {
    final c = PesaColors.of(context);
    Widget chip(String label, bool active, bool target) {
      return InkWell(
        onTap: readOnly ? null : () => onChanged(target),
        borderRadius: BorderRadius.circular(7),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
          decoration: BoxDecoration(
            color: active ? (target ? c.brand : c.surface) : Colors.transparent,
            borderRadius: BorderRadius.circular(7),
            border: active && !target ? Border.all(color: c.borderStrong) : null,
          ),
          child: Text(
            label,
            style: TextStyle(
              fontSize: 12.5,
              fontWeight: FontWeight.w700,
              color: active ? (target ? Colors.white : c.textPrimary) : c.textSecondary,
            ),
          ),
        ),
      );
    }

    return Container(
      padding: const EdgeInsets.all(3),
      decoration: BoxDecoration(
        color: c.surfaceElevated,
        borderRadius: BorderRadius.circular(9),
        border: Border.all(color: c.border),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          chip('No', !value, false),
          chip('Sí', value, true),
        ],
      ),
    );
  }
}
