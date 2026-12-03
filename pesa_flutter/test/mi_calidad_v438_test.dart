// test/mi_calidad_v438_test.dart
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:pesa_tablet/models/mi_calidad_models.dart';
import 'package:pesa_tablet/screens/mi_calidad_screen.dart';
import 'package:pesa_tablet/services/auth_service.dart';
import 'package:pesa_tablet/services/mi_calidad_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/theme/pesa_theme.dart';

class _FakeMiCalidadService extends MiCalidadService {
  MiCalidadResumen _fakeResumen;
  List<MiCalidadObservacion> _fakeObs;

  _FakeMiCalidadService(this._fakeResumen, this._fakeObs);

  @override
  MiCalidadResumen get resumen => _fakeResumen;

  @override
  List<MiCalidadObservacion> get observaciones => List.unmodifiable(_fakeObs);

  @override
  int get noLeidasFallas => _fakeResumen.noLeidasFallas;

  @override
  int get noLeidasTotal => _fakeResumen.noLeidasTotal;

  @override
  double get porcentajeCalidad => _fakeResumen.porcentajeCalidad;

  @override
  Future<void> cargarCacheLocal() async {}

  @override
  Future<void> sincronizarResumenYObservaciones({bool incluirLista = true}) async {}

  @override
  Future<bool> marcarEnterado(int auditoriaId) async {
    _fakeObs = _fakeObs
        .map((o) => o.id == auditoriaId
            ? o.copyWith(leidoTecnico: true, leidoTecnicoAt: '2026-12-03T16:15:00')
            : o)
        .toList();
    _fakeResumen = recalcularResumenLocal(_fakeObs);
    notifyListeners();
    return true;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('v4.3.8 Mi Calidad y Notificaciones KPI', () {
    test('Parsing JSON y recálculo local de resumen + confirmación Enterado', () {
      final resumen = MiCalidadResumen.fromJson({
        'total_auditados': 10,
        'bien': 9,
        'con_fallas': 1,
        'porcentaje_calidad': 90.0,
        'no_leidas_fallas': 1,
        'no_leidas_total': 1,
      });
      expect(resumen.totalAuditados, 10);
      expect(resumen.porcentajeCalidad, 90.0);
      expect(resumen.noLeidasFallas, 1);

      final obs1 = MiCalidadObservacion.fromJson({
        'id': 101,
        'origen': 'ORDEN',
        'folio': 'OS-26-895',
        'tipo_documento': 'OS',
        'cliente_nombre': 'Additivos Mexicanos S.A. de C.V.',
        'fecha_documento': '2026-12-02',
        'estatus_auditoria': 'CON_FALLAS',
        'observaciones_falla': 'Faltó modelo de celda en sección 2',
        'auditado_por': 'Iván Colín',
        'auditado_at': '2026-12-03T10:15:00',
        'leido_tecnico': false,
      });
      final obs2 = MiCalidadObservacion.fromJson({
        'id': 102,
        'origen': 'INFORME',
        'folio': 'P2935',
        'tipo_documento': 'INFORME_AJUSTE',
        'cliente_nombre': 'Plastics Technology S.A.',
        'fecha_documento': '2026-12-01',
        'estatus_auditoria': 'BIEN',
        'observaciones_falla': '',
        'auditado_por': 'Iván Colín',
        'auditado_at': '2026-12-03T10:20:00',
        'leido_tecnico': true,
      });

      final all = [obs1, obs2];
      expect(filtrarObservacionesCalidad(all, 'CON_FALLAS').length, 1);
      expect(filtrarObservacionesCalidad(all, 'NO_LEIDAS').length, 1);
      expect(filtrarObservacionesCalidad(all, 'BIEN').length, 1);
      expect(recalcularResumenLocal(all).porcentajeCalidad, 50.0);
      expect(recalcularResumenLocal(all).noLeidasFallas, 1);

      final updated = [obs1.copyWith(leidoTecnico: true, leidoTecnicoAt: '2026-12-03T16:15:00'), obs2];
      final newRes = recalcularResumenLocal(updated);
      expect(newRes.noLeidasFallas, 0);
      expect(newRes.noLeidasTotal, 0);
    });

    testWidgets('MiCalidadScreen renderiza sin overflow en Cover Z Fold (380x840) y Unfolded (840x900) Claro y Oscuro y ejecuta Enterado', (tester) async {
      final initialObs = [
        MiCalidadObservacion.fromJson({
          'id': 77,
          'origen': 'ORDEN',
          'folio': 'OSOCC-26-002',
          'tipo_documento': 'OSOCC',
          'cliente_nombre': 'Hoogendoorn Latin América S.A. de C.V.',
          'fecha_documento': '2026-12-02',
          'estatus_auditoria': 'CON_FALLAS',
          'observaciones_falla': 'Faltó modelo de celda en sección 2',
          'auditado_por': 'Administrador',
          'auditado_at': '2026-12-03T12:00:00',
          'leido_tecnico': false,
        }),
      ];
      final fakeSvc = _FakeMiCalidadService(recalcularResumenLocal(initialObs), initialObs);

      for (final mode in [ThemeMode.light, ThemeMode.dark]) {
        for (final size in [const Size(380, 840), const Size(840, 900)]) {
          tester.view.physicalSize = size;
          tester.view.devicePixelRatio = 1.0;

          await tester.pumpWidget(
            MultiProvider(
              providers: [
                ChangeNotifierProvider(create: (_) => AuthService()),
                ChangeNotifierProvider(create: (_) => SyncService()),
                ChangeNotifierProvider<MiCalidadService>.value(value: fakeSvc),
              ],
              child: MaterialApp(
                theme: PesaTheme.lightTheme,
                darkTheme: PesaTheme.darkTheme,
                themeMode: mode,
                home: MiCalidadScreen(serviceOverride: fakeSvc, autoSyncOnMount: false),
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(find.text('Mi Calidad y Observaciones'), findsOneWidget);
          expect(find.textContaining('Faltó modelo de celda en sección 2'), findsAtLeastNWidgets(1));
          expect(tester.takeException(), isNull);
        }
      }

      // En Unfolded (840x900), pulsar Enterado actualiza badge a 0 sin errores
      final btnEnterado = find.text('Enterado');
      await tester.ensureVisible(btnEnterado);
      await tester.tap(btnEnterado);
      await tester.pumpAndSettle();
      expect(fakeSvc.noLeidasFallas, 0);
      expect(find.textContaining('Enterado el'), findsOneWidget);

      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
  });
}
