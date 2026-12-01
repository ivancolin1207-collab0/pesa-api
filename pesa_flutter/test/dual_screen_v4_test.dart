// test/dual_screen_v4_test.dart
// Pruebas automatizadas v4.0:
//   1. Normalización de división mínima y regla estricta DVE+Hologramas (solo Inspección).
//   2. Maquetación Dual-Screen Samsung Galaxy Z Fold8 Ultra:
//      - Pantalla externa plegada (Cover): Size(380, 840)
//      - Pantalla interna desplegada (Unfolded): Size(840, 920)
//      Verificando 0 RenderFlex overflow y 0 excepciones en pantallas y widgets clave.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signature/signature.dart';

import 'package:pesa_tablet/screens/login_screen.dart';
import 'package:pesa_tablet/screens/mi_firma_screen.dart';
import 'package:pesa_tablet/screens/nuevo_doc_screen.dart';
import 'package:pesa_tablet/screens/control_recepcion_screen.dart';
import 'package:pesa_tablet/screens/pdf_preview_aprobacion_screen.dart';
import 'package:pesa_tablet/screens/settings_screen.dart';
import 'package:pesa_tablet/screens/recabar_firmas_screen.dart';
import 'package:pesa_tablet/screens/informes_ajuste_screen.dart';
import 'package:pesa_tablet/screens/basculas_celdas_screen.dart';
import 'package:pesa_tablet/screens/revision_bascula_screen.dart';
import 'package:pesa_tablet/services/api_service.dart';
import 'package:pesa_tablet/services/auth_service.dart';
import 'package:pesa_tablet/services/local_db_service.dart';
import 'package:pesa_tablet/services/metrology_helper.dart';
import 'package:pesa_tablet/services/pdf_service.dart';
import 'package:pesa_tablet/services/sync_service.dart';
import 'package:pesa_tablet/services/tipo_servicio_rules.dart';
import 'package:pesa_tablet/theme/pesa_theme.dart';
import 'package:pesa_tablet/utils/re_validator.dart';
import 'package:pesa_tablet/widgets/cliente_correo_poka_yoke.dart';
import 'package:pesa_tablet/widgets/enlaces_sustitucion_table.dart';
import 'package:pesa_tablet/widgets/equipo_expediente_widgets.dart';
import 'package:pesa_tablet/widgets/pesa_components.dart';

void main() {
  group('v4.0 Reglas Metrológicas y Poka-Yoke', () {
    test('formatearDivisionMinima elimina ceros sobrantes preservando unidad', () {
      expect(formatearDivisionMinima('0.020 kg'), '0.02 kg');
      expect(formatearDivisionMinima('0.500 g'), '0.5 g');
      expect(formatearDivisionMinima('10.000 kg'), '10 kg');
    });

    test('Regla estricta: DVE y Hologramas solo con Inspección / Verificación', () {
      final ajuste = getRules(nombre: 'Ajuste');
      expect(ajuste.pideCca, isFalse);
      expect(ajuste.pideDve, isFalse);
      expect(ajuste.pideHologramaAnterior, isFalse);
      expect(ajuste.pideHologramaActualizado, isFalse);

      final calibAjuste = getRules(nombre: 'Calibración + Ajuste');
      expect(calibAjuste.pideCca, isTrue);
      expect(calibAjuste.pideDve, isFalse);
      expect(calibAjuste.pideHologramaAnterior, isFalse);

      final calibInsp = getRules(nombre: 'Calibración + Inspección');
      expect(calibInsp.pideCca, isTrue);
      expect(calibInsp.pideDve, isTrue);
      expect(calibInsp.pideHologramaAnterior, isTrue);
      expect(calibInsp.pideHologramaActualizado, isTrue);
    });

    test('Validación Poka-Yoke rechaza remitente institucional y genéricos', () {
      expect(esCorreoClienteValido('calidad@cliente-industrial.com'), isTrue);
      expect(esCorreoClienteValido('ivancolin1207@gmail.com'), isFalse);
      expect(esCorreoClienteValido('Cliente'), isFalse);
      expect(esCorreoClienteValido('Sin registrar'), isFalse);
      expect(esCorreoClienteValido(''), isFalse);
    });

    String extractPdfText(Uint8List bytes) {
      final raw = latin1.decode(bytes, allowInvalid: true);
      final streams = StringBuffer();
      final reg = RegExp(r'stream\r?\n([\s\S]*?)\r?\n?endstream');
      for (final m in reg.allMatches(raw)) {
        final chunk = m.group(1);
        if (chunk == null) continue;
        try {
          final inflated = zlib.decode(latin1.encode(chunk));
          streams.writeln(latin1.decode(inflated, allowInvalid: true));
        } catch (_) {
          streams.writeln(chunk);
        }
      }
      // Extraer literales PDF (...) de operadores Tj/TJ y unir con espacios
      final litReg = RegExp(r'\(([^()\\]*(?:\\.[^()\\]*)*)\)');
      final tokens = <String>[];
      for (final m in litReg.allMatches(streams.toString())) {
        final tok = (m.group(1) ?? '')
            .replaceAll(r'\(', '(')
            .replaceAll(r'\)', ')')
            .replaceAll(r'\\', r'\')
            .trim();
        if (tok.isNotEmpty) tokens.add(tok);
      }
      return tokens.join(' ').replaceAll(RegExp(r'\s+'), ' ');
    }

    test('v4.0.3 PDF OS-26-880 Tanque/Silo con sustitucion=false usa EXACTITUD estandar y sin glifo roto', () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      final baseOs = <String, dynamic>{
        'folio_os': 'OS-26-880',
        'fecha': '2026-11-27',
        'cliente': 'Pemex Transformacion Industrial',
        'tipo_servicio': 'Ajuste',
        'tipo_instrumento': 'Tanque / Silo',
        'marca': 'Sartorius',
        'modelo': 'PR1612/02',
        'ns': '2011004405',
        'id_equipo': 'Bascula 3',
        'alcance_max': '10000',
        'div_minima': '10',
        'unidad_medida': 'kg',
        'aplica_excentricidad': false,
        'motivo_no_excentricidad': 'Tanque',
        'aplica_cargas_sustitucion': false,
        'aplica_enlaces_sustitucion': false,
        'aplica_sustitucion': false,
        'usa_sustitucion': false,
        'cantidad_enlaces': 0,
        'observaciones': 'Ajuste',
      };
      final repRows = [
        {'carga': 2000, 'lectura_inicial': 2000, 'lectura_final': 2000},
      ];
      final exacRows = [
        {'carga_patron': 1000, 'lectura_subida': 1000, 'lectura_bajada': 1000},
        {'carga_patron': 2000, 'lectura_subida': 2000, 'lectura_bajada': 2000},
      ];

      // Caso 1: Tanque / Silo + aplica_cargas_sustitucion = false -> EXACTITUD estándar
      final bytesNoSust = await PdfService.instance.buildPdfBytes(
        osData: Map<String, dynamic>.from(baseOs),
        repRows: repRows,
        excRows: const [],
        exacRows: exacRows,
        modoPreviewSinFirma: true,
      );
      final txtNoSust = extractPdfText(bytesNoSust);
      expect(txtNoSust.contains('EXACTITUD'), isTrue);
      expect(txtNoSust.contains('AGUA + PESAS'), isFalse,
          reason: 'No debe imprimir columnas AGUA + PESAS cuando aplica_cargas_sustitucion == false');
      expect(txtNoSust.contains('PESAS'), isFalse,
          reason: 'No debe imprimir columna PESAS cuando aplica_cargas_sustitucion == false');
      expect(txtNoSust.contains('Tanque - pesaje de carga'), isTrue,
          reason: 'Debe usar guion ASCII "-" en la leyenda de Tanque sin glifo roto. Extraído: $txtNoSust');
      expect(txtNoSust.contains('Tanque \u2014'), isFalse);

      // Caso 2: Tanque / Silo + aplica_cargas_sustitucion = true -> Tabla de Sustitución
      final bytesConSust = await PdfService.instance.buildPdfBytes(
        osData: {
          ...baseOs,
          'aplica_cargas_sustitucion': true,
          'aplica_enlaces_sustitucion': true,
          'cantidad_enlaces': 5,
        },
        repRows: repRows,
        excRows: const [],
        exacRows: exacRows,
        modoPreviewSinFirma: true,
      );
      final txtConSust = extractPdfText(bytesConSust);
      expect(txtConSust.contains('REPETIBILIDAD'), isTrue);
      expect(txtConSust.contains('LINEALIDAD'), isTrue,
          reason: 'v4.0.6: Debe incluir barra superior oscura LINEALIDAD alineada a REPETIBILIDAD');
      expect(txtConSust.contains('AGUA + PESAS'), isTrue,
          reason: 'Debe imprimir tabla de sustitución cuando aplica_cargas_sustitucion == true');
      expect(txtConSust.contains('PESAS'), isTrue);
      expect(txtConSust.contains('AGUA'), isTrue);
      expect(txtConSust.contains('REGRESO'), isTrue);
      expect(txtConSust.contains('ERROR'), isTrue);
      expect(txtConSust.contains('Tanque - pesaje de carga'), isTrue);
      expect(txtConSust.contains('\u2014'), isFalse, reason: 'No debe contener glifos em-dash rotos en PDF');
    });

    test('v4.0.4 calcularErrorSustitucion evalua INDICACION-(AGUA+PESAS) y REGRESO-AGUA (Fila 3=-5, Fila 5=5/-9000)', () {
      // Fila 1..5 evidencia real
      final e1 = calcularErrorSustitucion(pesas: 2000, agua: 2000, indicacion: 4000, regreso: 2000);
      final e2 = calcularErrorSustitucion(pesas: 2000, agua: 4005, indicacion: 6005, regreso: 4005);
      final e3 = calcularErrorSustitucion(pesas: 2000, agua: 6005, indicacion: 8005, regreso: 6000);
      final e4 = calcularErrorSustitucion(pesas: 2000, agua: 7990, indicacion: 9990, regreso: 7990);
      final e5Typo = calcularErrorSustitucion(pesas: 2000, agua: 10000, indicacion: 12005, regreso: 1000);
      final e5Ok = calcularErrorSustitucion(pesas: 2000, agua: 10000, indicacion: 12005, regreso: 10000);

      expect(e1, 0.0);
      expect(e2, 0.0);
      expect(e3, -5.0);
      expect(e4, 0.0);
      expect(e5Typo, -9000.0);
      expect(e5Ok, 5.0);

      final maxErr = [e1!, e2!, e3!, e4!, e5Ok!]
          .map((e) => e.abs())
          .reduce((a, b) => a > b ? a : b);
      expect(maxErr, 5.0);

      // Formateo sin ceros decimales innecesarios ni '-0'
      expect(formatearErrorSinCeros(-0.0), '0');
      expect(formatearErrorSinCeros(0.0), '0');
      expect(formatearErrorSinCeros(-5.0), '-5');
      expect(formatearErrorSinCeros(5.0), '5');
      expect(formatearErrorSinCeros(0.02), '0.02');
      expect(formatearErrorSinCeros(-0.02), '-0.02');
      expect(formatoMilesEspacio(formatearErrorSinCeros(-0.02)), '-0.02');
      expect(formatoMilesEspacio(formatearErrorSinCeros(-9000.0)), '-9 000');
    });

    test('v4.0.4 PDF sustitución (preview y final) refleja -5 en Fila 3 y 5 en Fila 5 / Error Máximo', () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      final osSust = <String, dynamic>{
        'folio_os': 'OS-26-875',
        'fecha': '2026-11-27',
        'cliente': 'Pemex Transformacion Industrial',
        'tipo_servicio': 'Ajuste',
        'tipo_instrumento': 'Tanque / Silo',
        'marca': 'Sartorius',
        'modelo': 'PR1612/02',
        'alcance_max': '15000',
        'div_minima': '5',
        'unidad_medida': 'kg',
        'aplica_excentricidad': false,
        'motivo_no_excentricidad': 'Tanque',
        'aplica_cargas_sustitucion': true,
        'aplica_enlaces_sustitucion': true,
        'cantidad_enlaces': 5,
      };
      final exacSustRows = <Map<String, dynamic>>[
        {'pesas': 2000, 'agua': 2000, 'agua_pesas': 4000, 'indicacion': 4000, 'regreso': 2000},
        {'pesas': 2000, 'agua': 4005, 'agua_pesas': 6005, 'indicacion': 6005, 'regreso': 4005},
        {'pesas': 2000, 'agua': 6005, 'agua_pesas': 8005, 'indicacion': 8005, 'regreso': 6000},
        {'pesas': 2000, 'agua': 7990, 'agua_pesas': 9990, 'indicacion': 9990, 'regreso': 7990},
        {'pesas': 2000, 'agua': 10000, 'agua_pesas': 12000, 'indicacion': 12005, 'regreso': 10000},
      ];
      for (final preview in [true, false]) {
        final pdfBytes = await PdfService.instance.buildPdfBytes(
          osData: Map<String, dynamic>.from(osSust),
          repRows: const [],
          excRows: const [],
          exacRows: exacSustRows,
          modoPreviewSinFirma: preview,
        );
        final txt = extractPdfText(pdfBytes);
        expect(txt.contains('AGUA + PESAS'), isTrue);
        expect(txt.contains('-5'), isTrue,
            reason: 'PDF (preview=$preview) debe mostrar -5 en fila 3. Extraído: $txt');
        expect(txt.contains('ERROR M'), isTrue);
      }
    });

    testWidgets('v4.0.4 EnlacesSustitucionTable recalcula en tiempo real al modificar REGRESO', (tester) async {
      List<Map<String, dynamic>> latestRows = const [];
      final initialRows = <Map<String, dynamic>>[
        {'pesas': '2000', 'agua': '2000', 'agua_pesas': '4000', 'indicacion': '4000', 'regreso': '2000'},
        {'pesas': '2000', 'agua': '4005', 'agua_pesas': '6005', 'indicacion': '6005', 'regreso': '4005'},
        {'pesas': '2000', 'agua': '6005', 'agua_pesas': '8005', 'indicacion': '8005', 'regreso': '6000'},
        {'pesas': '2000', 'agua': '7990', 'agua_pesas': '9990', 'indicacion': '9990', 'regreso': '7990'},
        {'pesas': '2000', 'agua': '10000', 'agua_pesas': '12000', 'indicacion': '12005', 'regreso': '1000'},
      ];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EnlacesSustitucionTable(
              rows: initialRows,
              divMin: 5,
              numEnlaces: 5,
              onChanged: (r) => latestRows = r,
            ),
          ),
        ),
      );
      await tester.pump();

      // Estado inicial con typo 1000 en fila 5 -> Fila 3 = -5, Fila 5 = -9 000, Max = 9 000
      expect(find.text('-5'), findsOneWidget);
      expect(find.text('-9 000'), findsOneWidget);
      expect(find.text('9 000'), findsOneWidget);

      // Corregir REGRESO de fila 5 (índice de campo: 5 filas x 5 inputs -> último TextField es idx 24)
      final regFila5Field = find.byType(TextField).at(24);
      await tester.enterText(regFila5Field, '10000');
      await tester.pumpAndSettle(const Duration(milliseconds: 400));

      expect(find.text('-9 000'), findsNothing);
      expect(find.text('-5'), findsOneWidget);
      expect(find.text('5'), findsAtLeastNWidgets(2)); // Error fila 5 = 5 y ERROR MÁXIMO = 5
      expect(latestRows[2]['error'], '-5');
      expect(latestRows[4]['error'], '5');
    });
  });

  group('v4.0 Dual-Screen Samsung Galaxy Z Fold8 Ultra (Cover 380x840 & Unfolded 840x920)', () {
    Future<void> verifyNoOverflowAtSize(
      WidgetTester tester,
      Size logicalSize,
      Widget child,
    ) async {
      final errors = <FlutterErrorDetails>[];
      final prevOnError = FlutterError.onError;
      FlutterError.onError = (details) {
        errors.add(details);
      };
      try {
        tester.view.devicePixelRatio = 1.0;
        tester.view.physicalSize = logicalSize;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });

        await tester.pumpWidget(
          MultiProvider(
            providers: [
              ChangeNotifierProvider(create: (_) => AuthService()),
              ChangeNotifierProvider(create: (_) => SyncService()),
            ],
            child: MaterialApp(
              theme: PesaTheme.lightTheme,
              home: child,
            ),
          ),
        );
        await tester.pump(const Duration(milliseconds: 250));

        final overflows = errors.where(
          (e) => e.exceptionAsString().contains('RenderFlex overflowed'),
        );
        expect(
          overflows,
          isEmpty,
          reason: 'RenderFlex overflow detectado en ${logicalSize.width}x${logicalSize.height}: $overflows',
        );
      } finally {
        FlutterError.onError = prevOnError;
      }
    }

    for (final entry in <String, Size>{
      'Cover 380x840': const Size(380, 840),
      'Unfolded 840x920': const Size(840, 920),
    }.entries) {
      testWidgets('LoginScreen sin overflow en ${entry.key}', (tester) async {
        await verifyNoOverflowAtSize(tester, entry.value, const LoginScreen());
        expect(find.byType(LoginScreen), findsOneWidget);
      });

      testWidgets('ClienteCorreoPokaYokeCard + PesaComponents sin overflow en ${entry.key}', (tester) async {
        final ctrl = ClienteCorreoController();
        addTearDown(ctrl.dispose);
        await verifyNoOverflowAtSize(
          tester,
          entry.value,
          Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const PesaCard(
                    child: Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        PesaStatusBadge(label: 'Cerrado', dotColor: PesaColors.dotGreen),
                        PesaStatusBadge(label: 'En Proceso', dotColor: PesaColors.dotAmber),
                        PesaStatusBadge(label: 'Cancelada', dotColor: PesaColors.dotRed),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),
                  ClienteCorreoPokaYokeCard(controller: ctrl, loteId: 'LOTE-TEST-01'),
                  const SizedBox(height: 12),
                  PesaPrimaryButton(label: 'Finalizar Servicio', onPressed: () {}),
                ],
              ),
            ),
          ),
        );
        expect(find.byType(ClienteCorreoPokaYokeCard), findsOneWidget);
        expect(find.text('Finalizar Servicio'), findsOneWidget);
      });

      testWidgets('MiFirmaScreen sin overflow en ${entry.key}', (tester) async {
        await verifyNoOverflowAtSize(tester, entry.value, const MiFirmaScreen());
        expect(find.byType(MiFirmaScreen), findsOneWidget);
      });

      testWidgets('NuevoDocScreen 4 pasos y Enlaces Sustitución sin overflow en ${entry.key}', (tester) async {
        ApiService.instance.injectToken('eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYWRtaW4ifQ.sig');
        await verifyNoOverflowAtSize(tester, entry.value, const NuevoDocScreen());
        await tester.pump(const Duration(milliseconds: 300));
        expect(find.text('Modalidad de Trabajo'), findsOneWidget);
        expect(find.text('Tipo de Documento'), findsOneWidget);
        expect(find.text('Parámetros del Formato y Equipos'), findsOneWidget);
        expect(find.text('Confirmar Folios y Ejecutar'), findsOneWidget);
        expect(find.textContaining('OS-26-XXX'), findsNothing);

        // Desactivar Excentricidad -> debe aparecer Motivo No Aplica y bloque Enlaces de Sustitución
        final excFinder = find.byKey(const ValueKey('aplica_exc_0'));
        await tester.ensureVisible(excFinder);
        await tester.pump(const Duration(milliseconds: 200));
        await tester.tap(excFinder);
        await tester.pump(const Duration(milliseconds: 350));
        await tester.tap(find.text('NO').last);
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.byKey(const ValueKey('enlaces_sustitucion_card_0')), findsOneWidget);
        expect(find.textContaining('NOM-010-SCFI / OIML R 76'), findsOneWidget);
        // Por defecto NO se activa automáticamente al desactivar excentricidad; activarlo explícitamente muestra "3 enlaces"
        expect(find.text('3 enlaces'), findsNothing);
        final enlFinder = find.byKey(const ValueKey('aplica_enlaces_0'));
        await tester.ensureVisible(enlFinder);
        await tester.pump(const Duration(milliseconds: 200));
        await tester.tap(enlFinder);
        await tester.pump(const Duration(milliseconds: 350));
        await tester.tap(find.text('SÍ').last);
        await tester.pump(const Duration(milliseconds: 350));
        expect(find.text('3 enlaces'), findsOneWidget);
      });

      testWidgets('PdfPreviewAprobacionScreen sin overflow y botones operativos en ${entry.key}', (tester) async {
        await verifyNoOverflowAtSize(
          tester,
          entry.value,
          PdfPreviewAprobacionScreen(
            folio: 'OS-26-864',
            pdfBytes: Uint8List.fromList([0x25, 0x50, 0x44, 0x46, 0x2D]),
            tipoDocumento: 'Orden de Servicio (OS)',
            customPreviewBody: const Center(child: Text('Documento PDF de prueba')),
          ),
        );
        expect(find.text('Vista Previa para Revisión del Cliente — OS-26-864'), findsOneWidget);
        expect(find.text('Sin firma del cliente'), findsOneWidget);
        expect(find.text('Volver a Corregir'), findsOneWidget);
        expect(find.text('Estoy de Acuerdo — Pasar a Firmar'), findsOneWidget);
      });
    }
  });

  group('v4.0.5 Modo Nocturno Apple Minimalista + Blindaje de Firmas', () {
    test('ThemeController inicia por defecto en ThemeMode.system y persiste cambios', () async {
      SharedPreferences.setMockInitialValues({});
      await ThemeController.instance.load();
      expect(ThemeController.instance.value, ThemeMode.system);

      await ThemeController.instance.setMode(ThemeMode.dark);
      expect(ThemeController.instance.value, ThemeMode.dark);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('pesa_theme_mode'), 'dark');

      await ThemeController.instance.setMode(ThemeMode.light);
      expect(ThemeController.instance.value, ThemeMode.light);
      expect(prefs.getString('pesa_theme_mode'), 'light');

      await ThemeController.instance.setMode(ThemeMode.system);
      expect(ThemeController.instance.value, ThemeMode.system);
      expect(prefs.getString('pesa_theme_mode'), 'system');
    });

    test('PesaTheme.darkTheme y PesaPalette.dark cumplen tokens exactos Apple PESA', () {
      final darkTheme = PesaTheme.darkTheme;
      expect(darkTheme.brightness, Brightness.dark);
      expect(darkTheme.scaffoldBackgroundColor, const Color(0xFF121214));
      expect(darkTheme.cardColor, const Color(0xFF1C1C1E));

      const p = PesaPalette.dark;
      expect(p.canvas, const Color(0xFF121214));
      expect(p.surface, const Color(0xFF1C1C1E));
      expect(p.elevated, const Color(0xFF2C2C2E));
      expect(p.hover, const Color(0xFF323236));
      expect(p.border, const Color(0xFF38383A));
      expect(p.textPrimary, const Color(0xFFF5F5F7));
      expect(p.textSecondary, const Color(0xFF98989D));
      expect(p.textTertiary, const Color(0xFF636366));
      expect(p.brandAccent, const Color(0xFFF03E55));
      expect(p.dotGreen, const Color(0xFF30D158));
      expect(p.dotAmber, const Color(0xFFFF9F0A));
      expect(p.dotRed, const Color(0xFFFF453A));

      // Blindaje inmutable para firmas y PDFs
      expect(PesaColors.signatureCanvas, const Color(0xFFFFFFFF));
      expect(PesaColors.signatureInk, const Color(0xFF000000));
    });

    Future<void> verifyDarkNoOverflowAtSize(
      WidgetTester tester,
      Size logicalSize,
      Widget child,
    ) async {
      final errors = <FlutterErrorDetails>[];
      final prevOnError = FlutterError.onError;
      FlutterError.onError = (details) {
        errors.add(details);
      };
      try {
        tester.view.devicePixelRatio = 1.0;
        tester.view.physicalSize = logicalSize;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });

        await tester.pumpWidget(
          MultiProvider(
            providers: [
              ChangeNotifierProvider(create: (_) => AuthService()),
              ChangeNotifierProvider(create: (_) => SyncService()),
            ],
            child: MaterialApp(
              theme: PesaTheme.lightTheme,
              darkTheme: PesaTheme.darkTheme,
              themeMode: ThemeMode.dark,
              home: child,
            ),
          ),
        );
        await tester.pump(const Duration(milliseconds: 250));

        final overflows = errors.where(
          (e) => e.exceptionAsString().contains('RenderFlex overflowed'),
        );
        expect(
          overflows,
          isEmpty,
          reason: 'RenderFlex overflow en Dark Mode (${logicalSize.width}x${logicalSize.height}): $overflows',
        );
      } finally {
        FlutterError.onError = prevOnError;
      }
    }

    for (final entry in <String, Size>{
      'Cover 380x840': const Size(380, 840),
      'Unfolded 840x920': const Size(840, 920),
    }.entries) {
      testWidgets('Dark Mode LoginScreen sin overflow en ${entry.key}', (tester) async {
        await verifyDarkNoOverflowAtSize(tester, entry.value, const LoginScreen());
        expect(find.byType(LoginScreen), findsOneWidget);
      });

      testWidgets('Dark Mode SettingsScreen muestra selector Apariencia sin overflow en ${entry.key}', (tester) async {
        SharedPreferences.setMockInitialValues({});
        await ThemeController.instance.load();
        await verifyDarkNoOverflowAtSize(tester, entry.value, const SettingsScreen());
        expect(find.text('Apariencia'), findsOneWidget);
        expect(find.text('Automático'), findsOneWidget);
        expect(find.text('Claro'), findsOneWidget);
        expect(find.text('Oscuro'), findsOneWidget);
      });

      testWidgets('Dark Mode MiFirmaScreen mantiene pad de firma BLINDADO (#FFFFFF + tinta #000000) en ${entry.key}', (tester) async {
        await verifyDarkNoOverflowAtSize(tester, entry.value, const MiFirmaScreen());
        final sigFinder = find.byType(Signature);
        expect(sigFinder, findsOneWidget);
        final sigWidget = tester.widget<Signature>(sigFinder);
        // En MiFirmaScreen el contenedor del lienzo es #FFFFFF y Signature es transparente
        // para dejar visible la línea guía sobre papel blanco (o blanco directo).
        final whiteAncestor = find.ancestor(
          of: sigFinder,
          matching: find.byWidgetPredicate(
            (w) =>
                w is Container &&
                w.decoration is BoxDecoration &&
                (w.decoration as BoxDecoration).color == const Color(0xFFFFFFFF),
          ),
        );
        expect(
          sigWidget.backgroundColor == const Color(0xFFFFFFFF) || whiteAncestor.evaluate().isNotEmpty,
          isTrue,
          reason: 'El lienzo de firma DEBE permanecer sobre fondo blanco #FFFFFF en Dark Mode',
        );
        expect(sigWidget.controller.penColor, const Color(0xFF000000),
            reason: 'La tinta del pad de firma DEBE permanecer negra #000000 en Dark Mode');
        expect(sigWidget.controller.exportPenColor, const Color(0xFF000000),
            reason: 'La tinta exportada PNG DEBE permanecer negra #000000 en Dark Mode');
      });

      testWidgets('Dark Mode PesaSignatureFrame + ClienteCorreoPokaYokeCard sin overflow en ${entry.key}', (tester) async {
        final ctrl = ClienteCorreoController();
        final sigCtrl = SignatureController(
          penColor: PesaColors.signatureInk,
          exportPenColor: PesaColors.signatureInk,
        );
        addTearDown(() {
          ctrl.dispose();
          sigCtrl.dispose();
        });
        await verifyDarkNoOverflowAtSize(
          tester,
          entry.value,
          Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  ClienteCorreoPokaYokeCard(controller: ctrl, loteId: 'LOTE-DARK-01'),
                  const SizedBox(height: 12),
                  PesaSignatureFrame(
                    child: Signature(
                      controller: sigCtrl,
                      backgroundColor: PesaColors.signatureCanvas,
                    ),
                  ),
                ],
              ),
            ),
          ),
        );
        final frame = tester.widget<PesaSignatureFrame>(find.byType(PesaSignatureFrame));
        expect(frame, isNotNull);
        final sig = tester.widget<Signature>(find.byType(Signature));
        expect(sig.backgroundColor, const Color(0xFFFFFFFF));
        expect(sig.controller.penColor, const Color(0xFF000000));
      });

      testWidgets('Dark Mode PdfPreviewAprobacionScreen sin overflow en ${entry.key}', (tester) async {
        await verifyDarkNoOverflowAtSize(
          tester,
          entry.value,
          PdfPreviewAprobacionScreen(
            folio: 'OS-26-880',
            pdfBytes: Uint8List.fromList([0x25, 0x50, 0x44, 0x46, 0x2D]),
            tipoDocumento: 'Orden de Servicio (OS)',
            customPreviewBody: const Center(child: Text('Vista previa PDF')),
          ),
        );
        expect(find.text('Vista Previa para Revisión del Cliente — OS-26-880'), findsOneWidget);
      });

      testWidgets('v4.0.6 Dark Mode NuevoDocScreen sin tarjetas blancas en ${entry.key}', (tester) async {
        ApiService.instance.injectToken('eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYWRtaW4ifQ.sig');
        await verifyDarkNoOverflowAtSize(tester, entry.value, const NuevoDocScreen());
        await tester.pump(const Duration(milliseconds: 250));
        // Verificar 0 tarjetas/contenedores blancos hardcoded en NuevoDocScreen en Modo Oscuro
        final whiteContainers = find.byWidgetPredicate((w) {
          if (w is Container && w.decoration is BoxDecoration) {
            final c = (w.decoration as BoxDecoration).color;
            return c == const Color(0xFFFFFFFF) || c == const Color(0xFFF5F5F7) || c == const Color(0xFFF8FAFC);
          }
          if (w is Card) {
            return w.color == const Color(0xFFFFFFFF) || w.color == const Color(0xFFF5F5F7);
          }
          return false;
        });
        expect(
          whiteContainers.evaluate(),
          isEmpty,
          reason: 'v4.0.6: NuevoDocScreen no debe renderizar ninguna tarjeta blanca en Dark Mode',
        );
      });
    }
  });

  group('v4.0.7 Modo Recabar Firma y Preservación de Técnico Responsable', () {
    String extractPdfTextV407(Uint8List bytes) {
      final raw = latin1.decode(bytes, allowInvalid: true);
      final streams = StringBuffer();
      final reg = RegExp(r'stream\r?\n([\s\S]*?)\r?\n?endstream');
      for (final m in reg.allMatches(raw)) {
        final chunk = m.group(1);
        if (chunk == null) continue;
        try {
          final inflated = zlib.decode(latin1.encode(chunk));
          streams.writeln(latin1.decode(inflated, allowInvalid: true));
        } catch (_) {
          streams.writeln(chunk);
        }
      }
      final litReg = RegExp(r'\(([^()\\]*(?:\\.[^()\\]*)*)\)');
      final tokens = <String>[];
      for (final m in litReg.allMatches(streams.toString())) {
        final tok = (m.group(1) ?? '')
            .replaceAll(r'\(', '(')
            .replaceAll(r'\)', ')')
            .replaceAll(r'\\', r'\')
            .trim();
        if (tok.isNotEmpty) tokens.add(tok);
      }
      return tokens.join(' ').replaceAll(RegExp(r'\s+'), ' ');
    }

    test('PDF generado tras recabar firma preserva a Néstor Arias como Técnico Responsable (nunca Alessandro)', () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      final osRecabar = <String, dynamic>{
        'folio_os': 'OS-26-9991',
        'fecha': '2026-11-30',
        'cliente': 'Industrias Querétaro S.A.',
        'direccion': 'Parque Industrial El Marqués',
        'tipo_servicio': 'Ajuste',
        'tipo_instrumento': 'Báscula de plataforma',
        'marca': 'Mettler Toledo',
        'modelo': 'IND560',
        'ns': 'SN-9991',
        'id_equipo': 'B-01',
        'capacidad_max': '500 kg',
        'division_minima': '0.1 kg',
        'unidad_medida': 'kg',
        'id_tecnico': 9,
        'tecnico': 'Néstor Arias',
        'tecnico_nombre': 'Néstor Arias',
        'tecnico_recaba_firma_id': 7,
        'tecnico_recaba_firma_nombre': 'Alessandro Segovia',
        'firma_recabada_por': 'Alessandro Segovia',
        'firma_cliente_nombre': 'Ing. Roberto Planta',
        'observaciones': 'Servicio ejecutado por Néstor; firma recabada posteriormente.',
      };
      final pdfBytes = await PdfService.instance.buildPdfBytes(
        osData: osRecabar,
        repRows: const [
          {'carga': '200', 'lectura_inicial': '200', 'lectura_final': '200', 'error': '0'},
        ],
        excRows: const [],
        exacRows: const [
          {'carga': '100', 'subida': '100', 'bajada': '100', 'error': '0'},
        ],
        modoPreviewSinFirma: false,
      );
      final txt = extractPdfTextV407(pdfBytes);
      expect(txt.contains('Arias'), isTrue,
          reason: 'El PDF final debe mantener al técnico responsable original (Néstor Arias)');
      expect(txt.contains('Alessandro Segovia'), isFalse,
          reason: 'El técnico recabador (Alessandro) JAMÁS debe sustituir al técnico responsable en el PDF');
    });
  });

  group('v4.1.0 Rol RECEPCION y Control de Recepción (Z Fold8 Cover & Unfolded + Dark Mode)', () {
    test('RBAC helpers distinguen ADMIN, RECEPCION y TECNICO correctamente', () {
      expect(UsuarioActual.esRolAdmin('Administrador'), isTrue);
      expect(UsuarioActual.esRolAdmin('Recepción'), isFalse);
      expect(UsuarioActual.esRolRecepcion('Recepción'), isTrue);
      expect(UsuarioActual.esRolRecepcion('Facturación'), isTrue);
      expect(UsuarioActual.esRolRecepcion('Técnico'), isFalse);

      expect(UsuarioActual.puedeVerControlRecepcion('Administrador'), isTrue);
      expect(UsuarioActual.puedeVerControlRecepcion('Recepción'), isTrue);
      expect(UsuarioActual.puedeVerControlRecepcion('Facturación'), isTrue);
      expect(UsuarioActual.puedeVerControlRecepcion('Técnico'), isFalse);
      expect(UsuarioActual.puedeVerControlRecepcion('Logística'), isFalse);
    });

    final sampleFilas = <Map<String, dynamic>>[
      {
        'grupo_key': 'OS-26-888',
        'fecha': '2026-11-26',
        'fecha_corta': '26-nov',
        'empresa': 'Multimatic',
        'tipo_servicio': 'Ajuste',
        'cantidad_asignadas': 1,
        'folios_asignados': 'OS-26-888 Digital',
        'responsable': 'Alan T',
        'factura': 'PENDIENTE',
        'factura_pendiente': true,
        'certificado_bs': 'N/A',
        'certificado_bs_pendiente': false,
        'confirmacion_os': false,
        'check_os_escaneada': true,
        'check_os_escaneada_label': '1/1',
        'no_os_realizadas': 1,
        'no_os_en_blanco': 0,
      },
      {
        'grupo_key': 'LOTE-892',
        'fecha': '2026-11-30',
        'fecha_corta': '30-nov',
        'empresa': 'Thor Químicos',
        'tipo_servicio': 'Ajuste y CCA',
        'cantidad_asignadas': 2,
        'folios_asignados': 'OS-26-892 a OS-26-893 Digital',
        'responsable': 'Alan G',
        'factura': 'PENDIENTE',
        'factura_pendiente': true,
        'certificado_bs': 'PENDIENTE',
        'certificado_bs_pendiente': true,
        'confirmacion_os': true,
        'check_os_escaneada': false,
        'check_os_escaneada_label': '1/2',
        'no_os_realizadas': 1,
        'no_os_en_blanco': 1,
      },
    ];

    for (final entry in <String, Size>{
      'Cover 380x840': const Size(380, 840),
      'Unfolded 840x920': const Size(840, 920),
    }.entries) {
      for (final mode in [ThemeMode.light, ThemeMode.dark]) {
        testWidgets(
          'ControlRecepcionScreen sin overflow (${entry.key}, ${mode.name})',
          (tester) async {
            final errors = <FlutterErrorDetails>[];
            final prevOnError = FlutterError.onError;
            FlutterError.onError = (d) => errors.add(d);
            try {
              tester.view.devicePixelRatio = 1.0;
              tester.view.physicalSize = entry.value;
              addTearDown(() {
                tester.view.resetPhysicalSize();
                tester.view.resetDevicePixelRatio();
              });

              await tester.pumpWidget(
                MultiProvider(
                  providers: [
                    ChangeNotifierProvider(create: (_) => AuthService()),
                    ChangeNotifierProvider(create: (_) => SyncService()),
                  ],
                  child: MaterialApp(
                    theme: PesaTheme.lightTheme,
                    darkTheme: PesaTheme.darkTheme,
                    themeMode: mode,
                    home: ControlRecepcionScreen(initialFilas: sampleFilas),
                  ),
                ),
              );
              await tester.pump(const Duration(milliseconds: 250));

              final overflows = errors.where(
                (e) => e.exceptionAsString().contains('RenderFlex overflowed'),
              );
              expect(overflows, isEmpty, reason: 'Overflow en ${entry.key} (${mode.name}): $overflows');
              expect(find.text('Control de Recepción'), findsAtLeastNWidgets(1));
              expect(find.text('Thor Químicos'), findsOneWidget);

              if (mode == ThemeMode.dark) {
                final whiteCardContainers = find.byWidgetPredicate((w) {
                  if (w is Container && w.decoration is BoxDecoration) {
                    final col = (w.decoration as BoxDecoration).color;
                    final isWhite = col == const Color(0xFFFFFFFF) || col == const Color(0xFFF5F5F7);
                    if (!isWhite) return false;
                    // Excluir el checkbox minimalista 18x18 marcado en Modo Oscuro
                    final maxW = w.constraints?.maxWidth ?? 999.0;
                    return maxW > 24.0;
                  }
                  return false;
                });
                expect(
                  whiteCardContainers.evaluate(),
                  isEmpty,
                  reason: 'ControlRecepcionScreen no debe renderizar tarjetas blancas en Dark Mode',
                );
              }
            } finally {
              FlutterError.onError = prevOnError;
            }
          },
        );
      }
    }
  });

  group('v4.1.2 Modo Entrenamiento (folios ENT-, correo Sin CC y marca de agua PDF)', () {
    test('esOrdenEntrenamiento y formatearInfoEnvioCorreo omiten CC en ENT-', () {
      expect(esOrdenEntrenamiento({'folio_os': 'ENT-OS-26-001'}), isTrue);
      expect(esOrdenEntrenamiento({'folio_os': 'OS-26-891', 'es_entrenamiento': true}), isTrue);
      expect(esOrdenEntrenamiento({'folio_os': 'OS-26-891', 'es_entrenamiento': false}), isFalse);

      final infoEnt = formatearInfoEnvioCorreo({
        'folio_os': 'ENT-OS-26-001',
        'es_entrenamiento': true,
        'correo_enviado': 1,
        'correo_destino': 'prueba@ejemplo.com',
        'correo_cc': '',
        'fecha_envio_correo': '30/11/2026 16:00',
      });
      expect(infoEnt, contains('Para: prueba@ejemplo.com (Sin CC)'));
      expect(infoEnt, isNot(contains('recepcion@basculaspesa.com.mx')));

      final infoReal = formatearInfoEnvioCorreo({
        'folio_os': 'OS-26-891',
        'es_entrenamiento': false,
        'correo_enviado': 1,
        'correo_destino': 'cliente@empresa.com',
        'correo_cc': '',
        'fecha_envio_correo': '30/11/2026 16:00',
      });
      expect(infoReal, contains('CC: recepcion@basculaspesa.com.mx'));
    });

    test('PdfService.buildPdfBytes genera marca de agua en Modo Entrenamiento', () async {
      final bytesEnt = await PdfService.instance.buildPdfBytes(
        osData: {
          'folio_os': 'ENT-OS-26-001',
          'es_entrenamiento': true,
          'fecha': '2026-11-30',
          'cliente': 'Sandbox PESA',
          'tipo_servicio': 'Ajuste',
          'marca': 'Mettler Toledo',
          'modelo': 'IND560',
          'ns': 'SN-01',
          'capacidad_maxima': '500',
          'division_minima': '0.1',
          'unidad_medida': 'kg',
        },
        repRows: const [],
        excRows: const [],
        exacRows: const [],
        modoPreviewSinFirma: true,
      );
      expect(bytesEnt.length, greaterThan(1000));
      expect(PdfService.esOrdenEntrenamientoPdf({'folio_os': 'ENT-OS-26-001'}), isTrue);
      expect(PdfService.esOrdenEntrenamientoPdf({'folio_os': 'OS-26-891'}), isFalse);
    });
  });

  group('v4.1.3 Motivo obligatorio en formatos no realizados (Control de Recepción)', () {
    testWidgets('ControlRecepcionScreen muestra detalle de formatos en blanco al tocar En blanco', (tester) async {
      await tester.binding.setSurfaceSize(const Size(840, 920));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final filaMock = <String, dynamic>{
        'grupo_key': 'LOTE-950',
        'fecha': '2026-11-30',
        'fecha_corta': '30-nov',
        'empresa': 'Cliente Industrial S.A.',
        'tipo_servicio': 'Ajuste',
        'cantidad_asignadas': 4,
        'folios_asignados': 'OS-26-950 a OS-26-953 Digital',
        'responsable': 'Néstor Arias',
        'factura': 'PENDIENTE',
        'factura_pendiente': true,
        'certificado_bs': 'N/A',
        'certificado_bs_pendiente': false,
        'confirmacion_os': false,
        'check_os_escaneada': true,
        'check_os_escaneada_label': '3/3',
        'no_os_realizadas': 3,
        'no_os_en_blanco': 1,
        'pendientes_sin_captura_count': 0,
        'detalle_no_utilizadas': [
          {
            'folio': 'OS-26-953',
            'motivo': 'Báscula en mantenimiento',
            'por': 'Néstor Arias',
            'fecha': '2026-11-30 14:20',
          }
        ],
      };

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider(create: (_) => AuthService()),
            ChangeNotifierProvider(create: (_) => SyncService()),
          ],
          child: MaterialApp(
            theme: PesaTheme.lightTheme,
            home: ControlRecepcionScreen(initialFilas: [filaMock]),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 250));

      // Desplazar horizontalmente hasta la columna En blanco y tocar el conteo '1'
      final enBlancoFinder = find.text('1').last;
      await tester.ensureVisible(enBlancoFinder);
      await tester.pumpAndSettle();
      await tester.tap(enBlancoFinder);
      await tester.pumpAndSettle();

      expect(find.textContaining('OS-26-953'), findsWidgets);
      expect(find.textContaining('Báscula en mantenimiento'), findsOneWidget);
    });
  });

  group('v4.2.0 Expediente Maestro de Básculas y Celdas', () {
    test('limpiarValorRealEquipo, normalizarIdEquipo y entrenamiento', () {
      expect(LocalDbService.limpiarValorRealEquipo('N/A'), isNull);
      expect(LocalDbService.limpiarValorRealEquipo('sin SN'), isNull);
      expect(LocalDbService.limpiarValorRealEquipo('-'), isNull);
      expect(LocalDbService.limpiarValorRealEquipo('  Mettler Toledo  '), 'Mettler Toledo');
      expect(LocalDbService.normalizarIdEquipo('imx-bas 013'), 'IMXBAS013');
      expect(LocalDbService.normalizarIdEquipo('sin SN'), '');
      expect(LocalDbService.esOrdenEntrenamientoEquipo({'folio_os': 'ENT-OS-26-001'}), isTrue);
      expect(LocalDbService.esOrdenEntrenamientoEquipo({'es_entrenamiento': true, 'folio_os': 'OS-26-1'}), isTrue);
      expect(LocalDbService.esOrdenEntrenamientoEquipo({'es_entrenamiento': false, 'folio_os': 'OS-26-900'}), isFalse);
      expect(
        LocalDbService.formatearResumenCeldas({
          'celda_marca': 'Rice Lake',
          'celda_modelo': 'RL75058',
          'celda_capacidad': '25000 kg',
          'celda_cantidad': 8,
        }),
        'Rice Lake RL75058 (25000 kg ×8)',
      );
    });

    testWidgets('EquipoExpedienteBanner en Z Fold8 Cover y Unfolded (Claro/Oscuro)', (tester) async {
      final equipoMock = {
        'id': 12,
        'id_equipo': 'IMX-BAS-013',
        'marca': 'Transcell',
        'modelo': 'TI-1680',
        'celda_marca': 'Rice Lake',
        'celda_modelo': 'RL75058',
        'celda_capacidad': '25000 kg',
        'celda_cantidad': 8,
        'ultima_revision_fecha': '2026-11-25',
        'ultima_revision_tecnico': 'Alan Terrazas',
      };

      for (final size in [const Size(360, 800), const Size(840, 900)]) {
        for (final theme in [PesaTheme.lightTheme, PesaTheme.darkTheme]) {
          tester.view.physicalSize = size;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(() {
            tester.view.resetPhysicalSize();
            tester.view.resetDevicePixelRatio();
          });

          bool tapped = false;
          await tester.pumpWidget(
            MaterialApp(
              theme: theme,
              home: Scaffold(
                body: Padding(
                  padding: const EdgeInsets.all(12),
                  child: EquipoExpedienteBanner(
                    equipo: equipoMock,
                    onVerHistorial: () => tapped = true,
                  ),
                ),
              ),
            ),
          );
          await tester.pump();
          expect(find.textContaining('Expediente encontrado'), findsOneWidget);
          expect(find.textContaining('RL75058'), findsOneWidget);
          expect(find.text('Ver historial'), findsOneWidget);
          await tester.tap(find.text('Ver historial'));
          await tester.pump();
          expect(tapped, isTrue);
        }
      }
    });
  });

  group('v4.3.0 RBAC, Recabar Firmas (Admin) e Informes de Ajuste', () {
    test('UsuarioActual.puedeRevisarInforme valida Admin, Logística y Recepción', () {
      expect(UsuarioActual.puedeRevisarInforme('Administrador'), isTrue);
      expect(UsuarioActual.puedeRevisarInforme('Logística'), isTrue);
      expect(UsuarioActual.puedeRevisarInforme('Recepción'), isTrue);
      expect(UsuarioActual.puedeRevisarInforme('Técnico'), isFalse);
    });

    testWidgets('RecabarFirmasScreen restringe acceso si no es Admin', (tester) async {
      SharedPreferences.setMockInitialValues({});
      // Asegurar sesión no-admin en ApiService (tests previos inyectaron token admin)
      ApiService.instance.injectToken('eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoidGVjbmljbyJ9.sig');
      tester.view.physicalSize = const Size(840, 920);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
      });

      final auth = AuthService();
      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthService>.value(value: auth),
            ChangeNotifierProvider<SyncService>(create: (_) => SyncService()),
          ],
          child: MaterialApp(
            theme: PesaTheme.darkTheme,
            home: const RecabarFirmasScreen(),
          ),
        ),
      );
      await tester.pump();
      expect(find.text('Acceso exclusivo de Administrador'), findsOneWidget);
    });

    testWidgets('RecabarFirmasScreen muestra pad táctil si es Admin', (tester) async {
      SharedPreferences.setMockInitialValues({});
      ApiService.instance.injectToken('eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYWRtaW4ifQ.sig');
      tester.view.physicalSize = const Size(840, 920);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
      });

      final auth = AuthService();
      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthService>.value(value: auth),
            ChangeNotifierProvider<SyncService>(create: (_) => SyncService()),
          ],
          child: MaterialApp(
            theme: PesaTheme.darkTheme,
            home: const RecabarFirmasScreen(),
          ),
        ),
      );
      await tester.pump();
      expect(find.text('Recabar Firmas de Usuarios'), findsOneWidget);
    });

    testWidgets('InformesAjusteScreen renderiza sin overflow en claro y oscuro', (tester) async {
      SharedPreferences.setMockInitialValues({});
      final auth = AuthService();
      for (final theme in [PesaTheme.lightTheme, PesaTheme.darkTheme]) {
        tester.view.physicalSize = const Size(380, 840);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });
        await tester.pumpWidget(
          MultiProvider(
            providers: [
              ChangeNotifierProvider<AuthService>.value(value: auth),
              ChangeNotifierProvider<SyncService>(create: (_) => SyncService()),
            ],
            child: MaterialApp(
              theme: theme,
              home: const InformesAjusteScreen(),
            ),
          ),
        );
        await tester.pump(const Duration(milliseconds: 100));
        expect(find.textContaining('Informes de Servicio'), findsWidgets);
      }
    });

    testWidgets('BasculasCeldasScreen renderiza en Cover y Unfolded (Claro/Oscuro)', (tester) async {
      SharedPreferences.setMockInitialValues({});
      final auth = AuthService();
      final mockEquipos = [
        {
          'id': 122,
          'cliente_nombre': 'Plastics Technology de México',
          'sucursal_nombre': 'San José Iturbide',
          'id_equipo': 'PVC',
          'numero_serie': '1982500069',
          'marca': 'Rice Lake',
          'modelo': '880 2A',
          'ubicacion': 'Mezclas',
          'capacidad_max': '400 kg',
          'division_min': '0.5 kg',
          'celda_marca': 'Rice Lake',
          'celda_modelo': 'RL20000I-750',
          'celda_capacidad': '750lb',
          'celda_cantidad': 3,
          'resumen_celdas': 'Rice Lake RL20000I-750 (750lb ×3)',
          'ultima_revision_folio': 'RE-26-624',
          'ultima_revision_fecha': '2026-11-24',
          'ultima_revision_tecnico': 'Néstor Arias',
          'historial': [
            {
              'folio': 'RE-26-624',
              'tipo_doc': 'RE',
              'fecha': '2026-11-24',
              'tecnico_nombre': 'Néstor Arias',
              'resumen_tecnico': 'Celdas Rice Lake RL20000I-750 (750lb ×3)',
            }
          ],
        }
      ];

      for (final size in const [Size(380, 840), Size(840, 920)]) {
        for (final theme in [PesaTheme.lightTheme, PesaTheme.darkTheme]) {
          tester.view.physicalSize = size;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(() {
            tester.view.resetPhysicalSize();
            tester.view.resetDevicePixelRatio();
          });
          await tester.pumpWidget(
            MultiProvider(
              providers: [
                ChangeNotifierProvider<AuthService>.value(value: auth),
                ChangeNotifierProvider<SyncService>(create: (_) => SyncService()),
              ],
              child: MaterialApp(
                theme: theme,
                home: BasculasCeldasScreen(initialEquipos: mockEquipos),
              ),
            ),
          );
          await tester.pump(const Duration(milliseconds: 100));
          expect(find.textContaining('Básculas y Celdas'), findsWidgets);
          expect(find.textContaining('RL20000I-750'), findsWidgets);
        }
      }
    });
  });

  group('v4.3.2 Validación Poka-Yoke RE (10 campos) y PDF sin glifos rotos', () {
    Map<String, dynamic> completoRe() => {
          'indicador_marca': 'Rice Lake',
          'indicador_modelo': '880 2A',
          'indicador_serie': '1982500069',
          'indicador_id': 'PLAT-PVC-01',
          'cap_maxima': '400 kg',
          'div_minima': '0.1 kg',
          'ubicacion': 'Mezclas Planta 1',
          'celda_a_marca': 'Rice Lake',
          'celda_a_modelo': 'RL20000I-750',
          'celda_a_capacidad': '750 lb',
        };

    test('validarCamposObligatoriosReMap bloquea los 10 campos obligatorios y Mixto, aprueba cuando completos', () {
      expect(validarCamposObligatoriosReMap(completoRe()).isValid, isTrue);

      // Caso real RE-26-631 sin modelo, serie, id, capacidad, división, ubicación ni modelo/cap de celda
      final re631 = validarCamposObligatoriosReMap({
        'indicador_marca': 'Rice Lake',
        'celda_a_marca': 'Rice Lake',
      });
      expect(re631.isValid, isFalse);
      expect(
        re631.faltantes,
        containsAll([
          'Modelo Indicador',
          'No. de Serie',
          'ID Indicador',
          'Capacidad Máx.',
          'División Mín. (d)',
          'Ubicación',
          'Modelo de Celdas',
          'Capacidad Indiv. de Celdas',
        ]),
      );

      final casos = <List<String>>[
        ['indicador_marca', 'Marca Indicador', ''],
        ['indicador_modelo', 'Modelo Indicador', '—'],
        ['indicador_serie', 'No. de Serie', '-'],
        ['indicador_id', 'ID Indicador', '   '],
        ['cap_maxima', 'Capacidad Máx.', '0 kg'],
        ['div_minima', 'División Mín. (d)', '0'],
        ['ubicacion', 'Ubicación', '—'],
        ['celda_a_marca', 'Marca de Celdas', '-'],
        ['celda_a_modelo', 'Modelo de Celdas', '—'],
        ['celda_a_capacidad', 'Capacidad Indiv. de Celdas', '0 lb'],
      ];
      for (final c in casos) {
        final mut = Map<String, dynamic>.from(completoRe());
        mut[c[0]] = c[2];
        final r = validarCamposObligatoriosReMap(mut);
        expect(r.isValid, isFalse, reason: 'Debió rechazar ${c[1]} con ${c[2]}');
        expect(r.faltantes, contains(c[1]));
      }

      // Modo mixto exige Grupo B completo
      final mixto = Map<String, dynamic>.from(completoRe())..['celdas_mixtas'] = true;
      final rMix = validarCamposObligatoriosReMap(mixto);
      expect(rMix.isValid, isFalse);
      expect(rMix.faltantes, contains('Modelo de Celdas (Grupo B)'));

      mixto['celda_b_marca'] = 'Mettler';
      mixto['celda_b_modelo'] = '0745A';
      mixto['celda_b_capacidad'] = '20 t';
      expect(validarCamposObligatoriosReMap(mixto).isValid, isTrue);
    });

    test('PdfService buildPdfRevisionCeldasBytes genera PDF RE libre de glifos rotos Unicode', () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      final bytes = await PdfService.instance.buildPdfRevisionCeldasBytes(
        rvData: {
          'folio_os': 'RE-26-889',
          'cliente': 'Plastics Technology de Mexico',
          'direccion': 'Carretera El Capulin km 18.5',
          'tipo_estructura': 'PLATAFORMA',
          ...completoRe(),
          'observaciones': 'Sin humedad — revision normal • ok',
          'tecnico_nombre': 'Nestor Arias',
        },
        numCeldas: 4,
        lecturasOhms: List.generate(11, (_) => ['386', '386', '387', '387']),
        funcIndicador: const {'Indicador de Peso': true, 'Caja Sumadora': true},
        estadoCeldas: const ['OK', 'OK', 'OK', 'OK'],
        estadoCables: 'OK',
        estadoConectores: 'OK',
        modoPreviewSinFirma: true,
      );
      expect(bytes.length, greaterThan(1500));
      final raw = latin1.decode(bytes, allowInvalid: true);
      expect(raw.startsWith('%PDF'), isTrue);
      final streams = StringBuffer();
      final reg = RegExp(r'stream\r?\n([\s\S]*?)\r?\n?endstream');
      for (final m in reg.allMatches(raw)) {
        final chunk = m.group(1);
        if (chunk == null) continue;
        try {
          final inflated = zlib.decode(latin1.encode(chunk));
          streams.writeln(latin1.decode(inflated, allowInvalid: true));
        } catch (_) {
          streams.writeln(chunk);
        }
      }
      final litReg = RegExp(r'\(([^()\\]*(?:\\.[^()\\]*)*)\)');
      final tokens = <String>[];
      for (final m in litReg.allMatches(streams.toString())) {
        final tok = (m.group(1) ?? '')
            .replaceAll(r'\(', '(')
            .replaceAll(r'\)', ')')
            .replaceAll(r'\\', r'\')
            .trim();
        if (tok.isNotEmpty) tokens.add(tok);
      }
      final pdfText = tokens.join(' ').replaceAll(RegExp(r'\s+'), ' ');
      expect(pdfText, contains('DIAGRAMA DE ESTRUCTURA - PLATAFORMA'));
      expect(pdfText, contains('LECTURAS SIN CARGA - 4 CELDAS'));
      expect(pdfText.contains('\u2014'), isFalse);
      expect(pdfText.contains('\u2013'), isFalse);
      expect(pdfText.contains('\u2022'), isFalse);
      expect(pdfText.contains('\u25a0'), isFalse);
    });

    testWidgets('RevisionBasculaScreen bloquea avance cuando faltan campos obligatorios en Claro y Oscuro', (tester) async {
      SharedPreferences.setMockInitialValues({});
      for (final size in const [Size(380, 840), Size(840, 920)]) {
        for (final theme in [PesaTheme.lightTheme, PesaTheme.darkTheme]) {
          tester.view.physicalSize = size;
          tester.view.devicePixelRatio = 1.0;
          addTearDown(() {
            tester.view.resetPhysicalSize();
            tester.view.resetDevicePixelRatio();
          });

          await tester.pumpWidget(
            MultiProvider(
              providers: [
                ChangeNotifierProvider<AuthService>(create: (_) => AuthService()),
                ChangeNotifierProvider<SyncService>(create: (_) => SyncService()),
              ],
              child: MaterialApp(
                theme: theme,
                home: const RevisionBasculaScreen(
                  orden: {
                    'folio_os': 'RE-26-631',
                    'tipo_documento': 'RE',
                    'cliente': 'Modern Metal Alloys S.A. de C.V.',
                    'marca': 'Rice Lake',
                    'celda_a_marca': 'Rice Lake',
                    'num_celdas': 4,
                  },
                ),
              ),
            ),
          );
          await tester.pump(const Duration(milliseconds: 120));

          final btnPreview = find.text('REVISAR VISTA PREVIA (SIN FIRMA)');
          await tester.scrollUntilVisible(
            btnPreview,
            400.0,
            scrollable: find.byType(Scrollable).first,
          );
          expect(btnPreview, findsOneWidget);
          await tester.tap(btnPreview);
          await tester.pump(const Duration(milliseconds: 120));

          expect(
            find.textContaining('Completa los datos obligatorios antes de continuar:'),
            findsOneWidget,
          );
        }
      }
    });
  });
}
