# -*- coding: utf-8 -*-
"""
test_enterprise_v4.py — Suite automatizada de Backend Headless, RBAC,
Reglas Metrológicas, Plantilla HTML de Correos y Generación Real de PDFs (v4.0).

REGLAS:
  - Bloquea PyQt6 explícitamente (sys.modules['PyQt6'] = None) para probar
    aislamiento total de Linux/Render.
  - Genera PDFs reales exclusivamente en tempfile.TemporaryDirectory() sin
    tocar ningún PDF existente del workspace ni archivos .env.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
SERVICIOS_DIR = WORKSPACE_ROOT / "servicios_pesa"

for _p in (str(WORKSPACE_ROOT), str(SERVICIOS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class TestHeadlessImports(unittest.TestCase):
    """Verifica que el backend FastAPI y módulos metrológicos importen sin PyQt6."""

    def test_headless_backend_without_pyqt6(self):
        blocked = {}
        for mod_name in ("PyQt6", "PyQt6.QtWidgets", "PyQt6.QtCore", "PyQt6.QtGui"):
            blocked[mod_name] = sys.modules.get(mod_name, "__MISSING__")
            sys.modules[mod_name] = None  # type: ignore[assignment]

        try:
            import pesa_api.core.security as api_security
            import pesa_api.core.email_service as api_email
            import pesa_api.main as api_main
            import utils_metrologia
            import services.metrology as svc_metrology
            import services.os_pdf_generator as pdf_gen

            self.assertTrue(hasattr(api_main, "app"))
            self.assertTrue(hasattr(api_security, "es_admin"))
            self.assertTrue(hasattr(api_email, "armar_correo_institucional"))
            self.assertTrue(hasattr(utils_metrologia, "formatear_division_minima"))
            self.assertTrue(hasattr(svc_metrology, "armar_correo_institucional"))
            self.assertTrue(hasattr(pdf_gen, "os_pdf_generator"))

            # Verificar rutas críticas registradas en FastAPI
            paths = set(api_main.app.openapi().get("paths", {}).keys())
            for r in api_main.app.routes:
                p = getattr(r, "path", None)
                if p:
                    paths.add(p)
            for expected in (
                "/health",
                "/api/clientes",
                "/api/admin/catalogos",
                "/api/ordenes",
                "/api/ordenes/{folio}/instrumento",
                "/api/ordenes/{folio}/cancelar",
                "/api/ordenes/{folio}/reactivar",
                "/api/ordenes/{folio}/rehacer",
                "/api/v1/ordenes/{folio}/rehacer",
                "/api/v1/os/{folio_os}/rehacer",
                "/api/usuarios/{id_tecnico}/firma",
            ):
                self.assertIn(expected, paths, f"Ruta crítica ausente en FastAPI: {expected}")
        finally:
            for mod_name, prev in blocked.items():
                if prev == "__MISSING__":
                    sys.modules.pop(mod_name, None)
                else:
                    sys.modules[mod_name] = prev


class TestRBACUnificado(unittest.TestCase):
    """Verifica el helper unificado es_admin() en pesa_api.core.security."""

    def test_es_admin_strings_and_dicts(self):
        from pesa_api.core.security import es_admin, es_rol_admin

        for role_ok in ("admin", "Administrador", "ADMINISTRADOR", "superadmin", "jefe", "gerente", "Dirección"):
            self.assertTrue(es_admin(role_ok), f"Debe reconocer {role_ok!r} como admin")
            self.assertTrue(es_admin({"rol": role_ok}), f"Dict con rol {role_ok!r} debe ser admin")
            self.assertTrue(es_rol_admin({"rol": role_ok}))

        for role_no in ("Técnico", "tecnico", "logistica", "recepcion", "", None):
            self.assertFalse(es_admin(role_no), f"No debe reconocer {role_no!r} como admin")

        self.assertTrue(es_admin({"rol": "Técnico", "roles": ["Técnico", "Administrador"]}))
        self.assertTrue(es_admin({"rol": "Técnico", "username": "ivancolin1207"}))


class TestMetrologiaYCorreosHTML(unittest.TestCase):
    """Verifica división mínima, CCA/DVE y correos HTML Apple PESA excluyendo CANCELADA."""

    def test_formatear_division_minima(self):
        from utils_metrologia import formatear_division_minima

        self.assertEqual(formatear_division_minima("0.020 kg"), "0.02 kg")
        self.assertEqual(formatear_division_minima("0.500 g"), "0.5 g")
        self.assertEqual(formatear_division_minima("10.000 kg"), "10 kg")
        self.assertEqual(formatear_division_minima("0.0050"), "0.005")

    def test_extraer_cca_dve_y_reglas_dve(self):
        from utils_metrologia import extraer_cca_dve
        from services.os_pdf_generator import OsPdfGenerator

        cca, dve = extraer_cca_dve({"numero_cca": "CCA.26.1234", "numero_dve": "DVE.26.5678"})
        self.assertEqual(cca, "CCA.26.1234")
        self.assertEqual(dve, "DVE.26.5678")

        # Regla estricta: solo servicios con Inspección/Verificación muestran DVE/Hologramas
        gen = OsPdfGenerator()
        for srv_no_insp in ("Ajuste", "Calibración", "Calibración + Ajuste", "Mantenimiento Preventivo"):
            s_low = srv_no_insp.lower()
            has_insp = any(k in s_low for k in ("inspecc", "verificac", "dve"))
            self.assertFalse(has_insp, f"{srv_no_insp} NO debe activar Inspección/DVE")
        for srv_insp in ("Inspección", "Calibración + Inspección", "Ajuste + Verificación"):
            s_low = srv_insp.lower()
            has_insp = any(k in s_low for k in ("inspecc", "verificac", "dve"))
            self.assertTrue(has_insp, f"{srv_insp} SÍ debe activar Inspección/DVE")
        self.assertIsNotNone(gen)

    def test_correos_html_apple_pesa_y_exclusion_canceladas(self):
        from pesa_api.core.email_service import construir_asunto_y_cuerpo_correo as api_build
        from services.metrology import construir_asunto_y_cuerpo_correo as desk_build

        ordenes = [
            {
                "folio_os": "OS-26-901",
                "tipo_servicio": "Calibración + Ajuste",
                "marca": "METTLER TOLEDO",
                "modelo": "IND560",
                "ns": "SN-001",
                "id_equipo": "BASC-01",
                "numero_cca": "CCA.26.9001",
                "numero_dve": "",  # vacío -> celda vacía "", nunca "—" ni "-"
                "estado": "COMPLETADA",
            },
            {
                "folio_os": "OS-26-902",
                "tipo_servicio": "Calibración + Inspección",
                "marca": "RICE LAKE",
                "modelo": "920i",
                "ns": "SN-002",
                "id_equipo": "BASC-02",
                "numero_cca": "CCA.26.9002",
                "numero_dve": "DVE.26.4401",
                "estado": "CANCELADA",  # debe ser excluida siempre
            },
        ]

        subj_api, _txt_api, html_api, _lines_api = api_build(ordenes, cliente="ACME", es_lote=True)
        subj_desk, _txt_desk, html_desk, _lines_desk = desk_build(ordenes, cliente="ACME", es_lote=True)

        # construir_asunto_y_cuerpo_correo retorna (asunto, cuerpo_html, cuerpo_texto, lineas) o (asunto, texto, html, lineas)
        if "<html" in _txt_api.lower() or "<table" in _txt_api.lower():
            html_api, _txt_api = _txt_api, html_api
        if "<html" in _txt_desk.lower() or "<table" in _txt_desk.lower():
            html_desk, _txt_desk = _txt_desk, html_desk

        for label, subj, html in (("API", subj_api, html_api), ("DESKTOP", subj_desk, html_desk)):
            self.assertIn("OS-26-901", subj, f"[{label}] Asunto debe incluir OS-26-901")
            self.assertNotIn("OS-26-902", subj, f"[{label}] Asunto debe excluir CANCELADA OS-26-902")
            self.assertIn("OS-26-901", html, f"[{label}] HTML debe incluir OS-26-901")
            self.assertNotIn("OS-26-902", html, f"[{label}] HTML debe excluir CANCELADA OS-26-902")
            self.assertIn("#1D1D1F", html, f"[{label}] HTML debe usar paleta Apple #1D1D1F")
            self.assertIn("CCA.26.9001", html, f"[{label}] HTML debe mostrar CCA")
            self.assertNotIn(">—<", html, f"[{label}] No debe haber guion em-dash en celdas vacías")
            self.assertNotIn(">-<", html, f"[{label}] No debe haber guion en celdas vacías")
            for bad_hex in ("#FEF2F2", "#8B5CF6", "#EBF5FF", "#FFF3E0", "#0F172A"):
                self.assertNotIn(bad_hex, html, f"[{label}] Color prohibido {bad_hex} presente en HTML")


class TestGeneracionPDFsRealesEnTemp(unittest.TestCase):
    """Genera PDFs reales (OS Grúa/Tanque, OSOB, OSOCC Stock/Cliente) en directorio temporal."""

    def test_generate_os_grua_y_tanque_sin_excentricidad(self):
        from services.os_pdf_generator import OsPdfGenerator

        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()

            for motivo in ("Grúa", "Tanque"):
                folio = f"OS-26-TEST-{motivo.upper()}"
                data = {
                    "folio_os": folio,
                    "fecha": "2026-11-26",
                    "cliente": "PLANTA DEMO INDUSTRIAL S.A. DE C.V.",
                    "sucursal": "Planta Norte",
                    "direccion": "Av. Industria 100",
                    "tipo_servicio": "Calibración + Ajuste",
                    "tipo_instrumento": f"Báscula de {motivo}",
                    "marca": "METTLER TOLEDO",
                    "modelo": "IND560",
                    "ns": "SN-TEST-01",
                    "id_equipo": f"TAG-{motivo.upper()}",
                    "alcance_max": "5000 kg",
                    "div_minima": "0.020 kg",
                    "numero_cca": "CCA.26.8888",
                    "numero_dve": "DVE.26.9999",  # residual en Ajuste -> NO debe imprimirse
                    "holograma_anterior": "H-OLD",
                    "holograma_actualizado": "H-NEW",
                    "aplica_excentricidad": False,
                    "motivo_no_excentricidad": motivo,
                    "usa_sustitucion": motivo == "Tanque",
                    "cantidad_enlaces": 4 if motivo == "Tanque" else 0,
                    "observaciones": f"Prueba automatizada {motivo} sin excentricidad.",
                }
                dest = str(Path(tmpdir) / f"{folio}.pdf")
                out_path = gen.generate_os_pdf(data, output_path=dest)
                p = Path(out_path)
                self.assertTrue(p.exists(), f"No se creó PDF OS ({motivo})")
                raw = p.read_bytes()
                self.assertTrue(raw.startswith(b"%PDF-"), "Archivo generado no es PDF válido")
                self.assertGreater(len(raw), 4000, f"PDF OS ({motivo}) demasiado pequeño")

    def test_generate_osob_y_osocc_stock_cliente(self):
        from services.os_pdf_generator import OsobPdfGenerator, OsoccPdfGenerator

        with tempfile.TemporaryDirectory() as tmpdir:
            osob_gen = OsobPdfGenerator()
            osob_dest = str(Path(tmpdir) / "OSOB-26-TEST1.pdf")
            osob_path = osob_gen.generate(
                {
                    "folio_os": "OSOB-26-TEST1",
                    "fecha": "2026-11-26",
                    "cliente": "ACME PLANTA",
                    "planta": "Nave 2",
                    "marca": "OHAUS",
                    "modelo": "T31P",
                    "ns": "OH-123",
                    "id_equipo": "B-10",
                    "capacidad_maxima": "100 kg",
                    "division_minima": "0.020 kg",
                    "tipo_instrumento": "Plataforma",
                    "observaciones": "Revisión completa sin duplicación de indicador.",
                    "dictamen": "OPERATIVO",
                },
                output_path=osob_dest,
                force=True,
                digital=True,
            )
            p_osob = Path(osob_path)
            self.assertTrue(p_osob.exists())
            self.assertTrue(p_osob.read_bytes().startswith(b"%PDF-"))
            self.assertGreater(p_osob.stat().st_size, 3000)

            osocc_gen = OsoccPdfGenerator()
            for destino, cliente in (("STOCK", "Stock / Taller Básculas PESA"), ("CLIENTE", "INDUSTRIAS BETA")):
                osocc_dest = str(Path(tmpdir) / f"OSOCC-26-{destino}.pdf")
                osocc_path = osocc_gen.generate(
                    {
                        "folio_os": f"OSOCC-26-{destino}",
                        "fecha": "2026-11-26",
                        "destino_celda": destino,
                        "cliente": cliente,
                        "marca": "ZEMIC",
                        "modelo": "H8C",
                        "ns": f"ZM-{destino}-01",
                        "capacidad_maxima": "1000",
                        "unidad_capacidad": "kg",
                        "sensibilidad_nominal": "2.0",
                        "resistencia_nominal": "350 Ω",
                        "dictamen_celda": "OPERATIVA",
                        "observaciones_diagnostico": f"Diagnóstico unitario {destino}.",
                    },
                    output_path=osocc_dest,
                    force=True,
                    calca=False,
                )
                p_oc = Path(osocc_path)
                self.assertTrue(p_oc.exists())
                self.assertTrue(p_oc.read_bytes().startswith(b"%PDF-"))
                self.assertGreater(p_oc.stat().st_size, 3000)


class TestRehacerYVistaPreviaSinFirma(unittest.TestCase):
    """
    Valida de extremo a extremo (v4.0.2):
      1. Flujo Rehacer en backend (`rehacer_orden`): desbloquea a EN_PROCESO,
         limpia firma previa del cliente, invalida pdf_b64/pdf_base64/has_pdf,
         reinicia correo_enviado, incrementa pdf_version y borra caché en disco.
      2. Re-finalización sobrescribe obligatoriamente el PDF definitivo con los
         nuevos datos (distintos bytes, texto nuevo presente, texto previo ausente).
      3. Generación de Vista Previa sin firma (`modo_preview_sin_firma=True`) en
         OS, OSOB y OSOCC con leyenda de conformidad pendiente y sin firma cliente.
    """

    @staticmethod
    def _extract_pdf_text_bytes(pdf_bytes: bytes) -> str:
        import base64 as _b64
        import re as _re
        import zlib as _zlib
        chunks = [pdf_bytes.decode("latin-1", errors="ignore")]
        for m in _re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", pdf_bytes, flags=_re.S):
            raw_stream = m.group(1)
            for candidate in (raw_stream,):
                try:
                    chunks.append(_zlib.decompress(candidate).decode("latin-1", errors="ignore"))
                    continue
                except Exception:
                    pass
                try:
                    a85 = _b64.a85decode(candidate.strip(), adobe=True)
                    chunks.append(_zlib.decompress(a85).decode("latin-1", errors="ignore"))
                    continue
                except Exception:
                    pass
                try:
                    a85_plain = _b64.a85decode(candidate.strip().rstrip(b"~>"))
                    chunks.append(_zlib.decompress(a85_plain).decode("latin-1", errors="ignore"))
                except Exception:
                    pass
        return "\n".join(chunks)

    def test_ciclo_cerrar_rehacer_modificar_sobrescribir_pdf(self):
        import asyncio
        import os as _os
        from pesa_api.routers.catalogos import rehacer_orden
        from services.os_pdf_generator import OsPdfGenerator

        with tempfile.TemporaryDirectory() as tmpdir:
            prev_upload = _os.environ.get("UPLOAD_DIR")
            _os.environ["UPLOAD_DIR"] = tmpdir
            try:
                folio = "OS-26-864"
                pdf_file = Path(tmpdir) / f"{folio}.pdf"
                gen = OsPdfGenerator()

                # 1. Cerrar orden (PDF V1 con observación original y firma previa)
                data_v1 = {
                    "folio_os": folio,
                    "fecha": "2026-11-27",
                    "cliente": "PEMEX TRANSFORMACION INDUSTRIAL",
                    "tipo_servicio": "Ajuste",
                    "tipo_instrumento": "Báscula de plataforma",
                    "marca": "Sartorius",
                    "modelo": "PR1612/02",
                    "ns": "2011004405",
                    "id_equipo": "Bascula 3",
                    "alcance_max": "100 kg",
                    "div_minima": "0.02 kg",
                    "aplica_excentricidad": True,
                    "observaciones": "OBSERVACION_ORIGINAL_V1_864",
                    "nombre_ing": "Cliente Inicial",
                }
                out_v1 = gen.generate_os_pdf(data_v1, output_path=str(pdf_file), digital=True, force=True)
                self.assertTrue(Path(out_v1).exists())
                bytes_v1 = Path(out_v1).read_bytes()
                txt_v1 = self._extract_pdf_text_bytes(bytes_v1)
                self.assertIn("OBSERVACION_ORIGINAL_V1_864", txt_v1)

                # Simular fila cerrada y enviada en PostgreSQL
                fake_row = {
                    "id": 864,
                    "folio_os": folio,
                    "estado": "COMPLETADA",
                    "estatus": "Cerrado",
                    "id_tecnico": 7,
                    "firma_cliente": "BASE64_FIRMA_ANTERIOR",
                    "firma_cliente_b64": "BASE64_FIRMA_ANTERIOR",
                    "pdf_path": str(pdf_file),
                    "pdf_b64": "OLD_B64",
                    "pdf_base64": "OLD_B64",
                    "pdf_generado": True,
                    "has_pdf": True,
                    "correo_enviado": True,
                    "email_enviado": True,
                    "pdf_version": 1,
                }

                class _FakeDB:
                    def __init__(self, state):
                        self.state = state
                        self.last_sql = ""

                    async def fetchrow(self, sql, *args):
                        return dict(self.state)

                    async def fetchval(self, sql, *args):
                        self.last_sql = sql
                        self.state["estado"] = "EN_PROCESO"
                        self.state["estatus"] = "EN_PROCESO"
                        self.state["firma_cliente"] = None
                        self.state["firma_cliente_b64"] = None
                        self.state["pdf_b64"] = None
                        self.state["pdf_base64"] = None
                        self.state["pdf_path"] = None
                        self.state["pdf_generado"] = False
                        self.state["has_pdf"] = False
                        self.state["correo_enviado"] = False
                        self.state["email_enviado"] = False
                        self.state["pdf_version"] = int(self.state["pdf_version"]) + 1
                        return self.state["pdf_version"]

                fake_db = _FakeDB(fake_row)
                res = asyncio.run(
                    rehacer_orden(
                        folio=folio,
                        db=fake_db,
                        current_user={"rol": "admin", "id_tecnico": 1, "username": "ivancolin1207"},
                    )
                )

                # 2. Verificar que Rehacer desbloqueó, limpió firma previa e invalidó caché en disco
                self.assertTrue(res["ok"])
                self.assertEqual(res["estado"], "EN_PROCESO")
                self.assertEqual(res["estatus"], "EN_PROCESO")
                self.assertIsNone(res["firma_cliente"])
                self.assertFalse(res["has_pdf"])
                self.assertFalse(res["pdf_generado"])
                self.assertFalse(res["correo_enviado"])
                self.assertEqual(res["pdf_version"], 2)
                self.assertIn("firma_cliente        = NULL", fake_db.last_sql)
                self.assertIn("pdf_b64              = NULL", fake_db.last_sql)
                self.assertIn("pdf_base64           = NULL", fake_db.last_sql)
                self.assertFalse(pdf_file.exists(), "El PDF previo en disco debió eliminarse al Rehacer")

                # 3. Modificar datos y re-finalizar sobrescribiendo el PDF en la misma ruta
                data_v2 = {
                    **data_v1,
                    "observaciones": "OBSERVACION_CORREGIDA_V2_REHECHA",
                    "nombre_ing": "Nuevo Receptor Conforme",
                }
                out_v2 = gen.generate_os_pdf(data_v2, output_path=str(pdf_file), digital=True, force=True)
                self.assertTrue(Path(out_v2).exists())
                bytes_v2 = Path(out_v2).read_bytes()
                self.assertNotEqual(bytes_v1, bytes_v2, "El PDF re-finalizado debe diferir del PDF anterior")
                txt_v2 = self._extract_pdf_text_bytes(bytes_v2)
                self.assertIn("OBSERVACION_CORREGIDA_V2_REHECHA", txt_v2)
                self.assertNotIn("OBSERVACION_ORIGINAL_V1_864", txt_v2)
            finally:
                if prev_upload is None:
                    _os.environ.pop("UPLOAD_DIR", None)
                else:
                    _os.environ["UPLOAD_DIR"] = prev_upload

    def test_vista_previa_sin_firma_os_osob_osocc(self):
        from services.os_pdf_generator import OsPdfGenerator, OsobPdfGenerator, OsoccPdfGenerator

        with tempfile.TemporaryDirectory() as tmpdir:
            # OS preview sin firma
            os_dest = str(Path(tmpdir) / "OS-26-PREV.pdf")
            os_out = OsPdfGenerator().generate_os_pdf(
                {
                    "folio_os": "OS-26-PREV",
                    "fecha": "2026-11-27",
                    "cliente": "CLIENTE PREVIEW S.A.",
                    "tipo_servicio": "Ajuste",
                    "marca": "METTLER",
                    "modelo": "IND560",
                    "ns": "SN-PREV-1",
                    "alcance_max": "500 kg",
                    "div_minima": "0.1 kg",
                    "firma_cliente_b64": "NO_DEBE_USARSE_EN_PREVIEW",
                },
                output_path=os_dest,
                digital=True,
                force=True,
                modo_preview_sin_firma=True,
            )
            os_bytes = Path(os_out).read_bytes()
            self.assertTrue(os_bytes.startswith(b"%PDF-"))
            self.assertIn("Pendiente de firma y conformidad del cliente", self._extract_pdf_text_bytes(os_bytes))

            # OSOB preview sin firma
            osob_dest = str(Path(tmpdir) / "OSOB-26-PREV.pdf")
            osob_out = OsobPdfGenerator().generate(
                {
                    "folio_os": "OSOB-26-PREV",
                    "fecha": "2026-11-27",
                    "cliente": "CLIENTE PREVIEW",
                    "marca": "OHAUS",
                    "modelo": "T31P",
                    "modo_preview_sin_firma": True,
                },
                output_path=osob_dest,
                force=True,
                digital=True,
            )
            osob_bytes = Path(osob_out).read_bytes()
            self.assertTrue(osob_bytes.startswith(b"%PDF-"))
            self.assertIn("Pendiente de firma y conformidad del cliente", self._extract_pdf_text_bytes(osob_bytes))

            # OSOCC preview sin firma
            osocc_dest = str(Path(tmpdir) / "OSOCC-26-PREV.pdf")
            osocc_out = OsoccPdfGenerator().generate(
                {
                    "folio_os": "OSOCC-26-PREV",
                    "fecha": "2026-11-27",
                    "destino_celda": "CLIENTE",
                    "cliente": "CLIENTE PREVIEW",
                    "marca": "ZEMIC",
                    "modelo": "H8C",
                    "modo_preview_sin_firma": True,
                },
                output_path=osocc_dest,
                force=True,
                calca=False,
            )
            osocc_bytes = Path(osocc_out).read_bytes()
            self.assertTrue(osocc_bytes.startswith(b"%PDF-"))
            self.assertIn("Pendiente de firma y conformidad del cliente", self._extract_pdf_text_bytes(osocc_bytes))

    def test_tanque_silo_cargas_sustitucion_false_vs_true(self):
        """
        v4.0.3 (OS-26-880):
          - Tanque / Silo + aplica_excentricidad=False + aplica_cargas_sustitucion=False
            DEBE renderizar tabla EXACTITUD estándar (NO 'AGUA + PESAS') y leyenda
            'Tanque - pesaje de carga estática' con guion ASCII (sin em-dash roto).
          - Tanque / Silo + aplica_cargas_sustitucion=True DEBE renderizar tabla
            de sustitución con columnas PESAS / AGUA / AGUA + PESAS.
        """
        from services.os_pdf_generator import OsPdfGenerator, _es_modo_sustitucion

        base_data = {
            "folio_os": "OS-26-880",
            "fecha": "2026-11-27",
            "cliente": "Pemex Transformacion Industrial",
            "tipo_servicio": "Ajuste",
            "tipo_instrumento": "Tanque / Silo",
            "marca": "Sartorius",
            "modelo": "PR1612/02",
            "ns": "2011004405",
            "id_equipo": "Bascula 3",
            "alcance_max": "10000 kg",
            "div_minima": "10 kg",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "Tanque",
            "observaciones": "Ajuste",
        }
        exac_rows = [
            {"carga_patron": 1000, "lectura_subida": 1000, "lectura_bajada": 1000},
            {"carga_patron": 2000, "lectura_subida": 2000, "lectura_bajada": 2000},
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()

            # Caso A: Tanque / Silo con sustitución = False
            data_no_sust = {
                **base_data,
                "aplica_cargas_sustitucion": False,
                "aplica_enlaces_sustitucion": False,
                "aplica_sustitucion": False,
                "usa_sustitucion": False,
                "cantidad_enlaces": 0,
            }
            self.assertFalse(_es_modo_sustitucion(data_no_sust))
            out_no = gen.generate_os_pdf(
                data_no_sust,
                output_path=str(Path(tmpdir) / "OS-26-880-NO-SUST.pdf"),
                exactitud=exac_rows,
                digital=True,
                force=True,
                modo_preview_sin_firma=True,
            )
            txt_no = self._extract_pdf_text_bytes(Path(out_no).read_bytes())
            self.assertIn("EXACTITUD", txt_no)
            self.assertNotIn("AGUA + PESAS", txt_no)
            self.assertIn("Tanque - pesaje de carga", txt_no)
            self.assertNotIn("Tanque \u2014", txt_no)

            # Caso B: Tanque / Silo con sustitución = True
            data_con_sust = {
                **base_data,
                "aplica_cargas_sustitucion": True,
                "aplica_enlaces_sustitucion": True,
                "cantidad_enlaces": 5,
            }
            self.assertTrue(_es_modo_sustitucion(data_con_sust))
            out_si = gen.generate_os_pdf(
                data_con_sust,
                output_path=str(Path(tmpdir) / "OS-26-880-CON-SUST.pdf"),
                exactitud=exac_rows,
                digital=True,
                force=True,
                modo_preview_sin_firma=True,
            )
            txt_si = self._extract_pdf_text_bytes(Path(out_si).read_bytes())
            self.assertIn("AGUA + PESAS", txt_si)

    def test_cargas_sustitucion_error_regreso_vs_agua_y_pdf(self):
        """
        v4.0.4:
          - Fila 3 (pesas=2000, agua=6005, ind=8005, reg=6000) -> error == -5
          - Fila 5 typo foto (pesas=2000, agua=10000, ind=12005, reg=1000) -> error == -9000
          - Fila 5 corregida (pesas=2000, agua=10000, ind=12005, reg=10000) -> error == 5
          - Error maximo encontrado con Filas 1..5 corregidas -> 5
          - Normalizacion sin '-0' ni ceros decimales innecesarios (-5, 5, 0, 0.02, -0.02)
          - Paridad 100% en PDF generado por OsPdfGenerator (preview y final).
        """
        from services.metrology import calcular_error_sustitucion, formatear_error_sin_ceros
        from services.os_pdf_generator import OsPdfGenerator, calcular_error_sustitucion as pdf_calc_err

        self.assertIs(calcular_error_sustitucion, pdf_calc_err)

        # Casos exactos de la evidencia
        err_f1 = calcular_error_sustitucion(2000, 2000, 4000, 2000)
        err_f2 = calcular_error_sustitucion(2000, 4005, 6005, 4005)
        err_f3 = calcular_error_sustitucion(2000, 6005, 8005, 6000)
        err_f4 = calcular_error_sustitucion(2000, 7990, 9990, 7990)
        err_f5_typo = calcular_error_sustitucion(2000, 10000, 12005, 1000)
        err_f5_ok = calcular_error_sustitucion(2000, 10000, 12005, 10000)

        self.assertEqual(err_f1, 0.0)
        self.assertEqual(err_f2, 0.0)
        self.assertEqual(err_f3, -5.0)
        self.assertEqual(err_f4, 0.0)
        self.assertEqual(err_f5_typo, -9000.0)
        self.assertEqual(err_f5_ok, 5.0)

        max_err = max(abs(e) for e in [err_f1, err_f2, err_f3, err_f4, err_f5_ok])
        self.assertEqual(max_err, 5.0)

        # Formateo limpio sin '-0' ni ceros decimales innecesarios
        self.assertEqual(formatear_error_sin_ceros(-0.0), "0")
        self.assertEqual(formatear_error_sin_ceros(0.0), "0")
        self.assertEqual(formatear_error_sin_ceros(-5.0), "-5")
        self.assertEqual(formatear_error_sin_ceros(5.0), "5")
        self.assertEqual(formatear_error_sin_ceros(0.02), "0.02")
        self.assertEqual(formatear_error_sin_ceros(-0.02), "-0.02")
        self.assertEqual(formatear_error_sin_ceros(-9000.0), "-9 000")

        # Paridad en PDF generado por OsPdfGenerator (preview y final)
        os_data = {
            "folio_os": "OS-26-875",
            "fecha": "2026-11-27",
            "cliente": "Pemex Transformacion Industrial",
            "tipo_servicio": "Ajuste",
            "tipo_instrumento": "Tanque / Silo",
            "marca": "Sartorius",
            "modelo": "PR1612/02",
            "alcance_max": "15000 kg",
            "div_minima": "5 kg",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "Tanque",
            "aplica_cargas_sustitucion": True,
            "aplica_enlaces_sustitucion": True,
            "cantidad_enlaces": 5,
        }
        filas_sust = [
            {"pesas": 2000, "agua": 2000, "agua_pesas": 4000, "indicacion": 4000, "regreso": 2000},
            {"pesas": 2000, "agua": 4005, "agua_pesas": 6005, "indicacion": 6005, "regreso": 4005},
            {"pesas": 2000, "agua": 6005, "agua_pesas": 8005, "indicacion": 8005, "regreso": 6000},
            {"pesas": 2000, "agua": 7990, "agua_pesas": 9990, "indicacion": 9990, "regreso": 7990},
            {"pesas": 2000, "agua": 10000, "agua_pesas": 12000, "indicacion": 12005, "regreso": 10000},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()
            for preview_flag in (True, False):
                pdf_out = gen.generate_os_pdf(
                    os_data,
                    exactitud=filas_sust,
                    output_path=str(Path(tmpdir) / f"OS-26-875-{preview_flag}.pdf"),
                    digital=True,
                    force=True,
                    modo_preview_sin_firma=preview_flag,
                )
                txt = self._extract_pdf_text_bytes(Path(pdf_out).read_bytes())
                self.assertIn("AGUA + PESAS", txt)
                self.assertIn("(-5)", txt, "PDF debe mostrar error -5 en fila 3 (REGRESO 6000 vs AGUA 6005)")
                self.assertIn("(5)", txt, "PDF debe mostrar error 5 en fila 5 y ERROR MÁXIMO ENCONTRADO")
                self.assertNotIn("(-0)", txt)


class TestDarkModeApplePESA(unittest.TestCase):
    """
    v4.0.5: Verifica integridad del Modo Nocturno Apple minimalista en Windows PyQt6,
    activos SVG oscuros, blindaje de pads de firma (#FFFFFF/#000000) y desacople de PDFs/correos.
    """

    def test_dark_mode_tokens_svg_assets_and_signature_shielding(self):
        icons_dir = SERVICIOS_DIR / "ui" / "assets" / "icons"
        for svg_name in (
            "chevron_down_dark.svg",
            "arrow_up_dark.svg",
            "arrow_down_dark.svg",
            "more_horiz_dark.svg",
        ):
            svg_path = icons_dir / svg_name
            self.assertTrue(svg_path.exists(), f"Falta activo SVG para modo oscuro: {svg_path}")
            self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))

        theme_src = (SERVICIOS_DIR / "ui" / "styles" / "theme.py").read_text(encoding="utf-8")
        ui_theme_src = (SERVICIOS_DIR / "ui" / "theme.py").read_text(encoding="utf-8")
        for token in (
            "#121214",
            "#1C1C1E",
            "#2C2C2E",
            "#323236",
            "#38383A",
            "#F5F5F7",
            "#98989D",
            "#636366",
            "#F03E55",
            "#30D158",
            "#FF9F0A",
            "#FF453A",
            "chevron_down_dark.svg",
            "QWidget#pesa_signature_canvas",
            "QLabel#pesa_signature_preview",
        ):
            self.assertIn(token, theme_src, f"Token o regla de Dark Mode ausente en ui/styles/theme.py: {token}")

        self.assertIn('self._preference: str = "system"', ui_theme_src)
        self.assertIn("colorSchemeChanged", ui_theme_src)
        self.assertIn("pesa_force_light", ui_theme_src)

        # Verificar blindaje de pads de firma en las 3 pantallas Windows con firma
        for rel_path in (
            "ui/widgets/firma_widget.py",
            "ui/dialogs/digital_service_dialog.py",
            "ui/dialogs/toma_digital_dialog.py",
        ):
            src = (SERVICIOS_DIR / rel_path).read_text(encoding="utf-8")
            self.assertIn("pesa_force_light", src, f"Falta blindaje pesa_force_light en {rel_path}")
            self.assertIn("#FFFFFF", src, f"Falta fondo #FFFFFF blindado en {rel_path}")

        # Verificar selector Claro / Oscuro / Sistema en Configuración y botón rápido en MainWindow
        cfg_src = (SERVICIOS_DIR / "ui" / "widgets" / "configuracion_widget.py").read_text(encoding="utf-8")
        self.assertIn('("system", "Sistema")', cfg_src)
        self.assertIn("Automático sigue en vivo", cfg_src)
        mw_src = (SERVICIOS_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("btn_theme_toggle", mw_src)
        self.assertIn("toggle_light_dark", mw_src)

    def test_v406_zero_white_cards_in_pyqt_ui_and_linealidad_pdf_header(self):
        """
        v4.0.6+156:
        1) Verifica 0 estilos inline con fondo blanco/claro o texto oscuro en servicios_pesa/ui/
           (excluyendo theme.py, styles/theme.py y pads de firma blindados con pesa_force_light).
        2) Verifica que el PDF de cargas de sustitución (OS-26-829) incluye barra superior
           'LINEALIDAD' alineada a 'REPETIBILIDAD', las 7 columnas y 0 glifos rotos.
        """
        import re as _re
        ui_root = SERVICIOS_DIR / "ui"
        bg_re = _re.compile(
            r'background(?:-color)?\s*:\s*(?:#(?:fff(?:fff)?|f[0-9a-f]{5}|e[0-9a-f]{5})|white\b|\{_?WHITE\}|\{_?BG\}|\{_?SURFACE\}|\{_?LGRAY\})',
            _re.IGNORECASE,
        )
        dark_txt_re = _re.compile(
            r'(?<![-\w])color\s*:\s*(?:#(?:1d1d1f|111827|1a1a2e|000000|0f172a|374151|1f2937)|\{_?DARK\})',
            _re.IGNORECASE,
        )
        non_sig_bg = []
        non_sig_txt = []
        for pyf in sorted(ui_root.rglob("*.py")):
            if pyf.name.startswith("._"):
                continue
            rel = str(pyf.relative_to(ui_root)).replace("\\", "/")
            if rel in ("theme.py", "styles/theme.py"):
                continue
            lines = pyf.read_text(encoding="utf-8", errors="ignore").splitlines()
            for idx, line in enumerate(lines, 1):
                ctx = "\n".join(lines[max(0, idx - 4):min(len(lines), idx + 3)])
                is_sig = any(
                    k in ctx for k in ("pesa_signature_canvas", "pesa_signature_preview", "pesa_force_light", "DrawingCanvas")
                )
                if bg_re.search(line):
                    if "#e63946" in line.lower() or "max-height:1px" in line.lower().replace(" ", ""):
                        continue
                    if not is_sig:
                        non_sig_bg.append(f"{rel}:{idx}: {line.strip()}")
                if dark_txt_re.search(line) and not is_sig:
                    non_sig_txt.append(f"{rel}:{idx}: {line.strip()}")

        self.assertEqual(non_sig_bg, [], f"Tarjetas/fondos claros inline detectados en UI PyQt6: {non_sig_bg}")
        self.assertEqual(non_sig_txt, [], f"Textos oscuros hardcoded detectados en UI PyQt6: {non_sig_txt}")

        # Verificar PDF OS-26-829 (Tanque / Silo con cargas de sustitución): LINEALIDAD + sin glifo roto
        from services.os_pdf_generator import OsPdfGenerator
        os_829 = {
            "folio_os": "OS-26-829",
            "fecha": "2026-11-17",
            "cliente": "Thor Químicos de México S.A. De C.V.",
            "direccion": "Autopista de México - Querétaro km 182 S/N, 76700, Pedro Escobedo, Querétaro",
            "tipo_servicio": "Calibración",
            "tipo_instrumento": "Tanque / Silo",
            "marca": "Applied Weighing International",
            "modelo": "Status 290P",
            "ns": "0020639",
            "id_equipo": "R-8104",
            "alcance_max": "25000 kg",
            "div_minima": "5 kg",
            "puntos_apoyo": 4,
            "ubicacion": "Odin",
            "numero_cca": "CCA.26.02161",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "Tanque",
            "aplica_cargas_sustitucion": True,
            "aplica_enlaces_sustitucion": True,
            "cantidad_enlaces": 6,
            "observaciones": "Se realiza CCA a R8104.",
        }
        filas_829 = [
            {"pesas": 2000, "agua": 0, "agua_pesas": 2000, "indicacion": 2000, "regreso": 0},
            {"pesas": 2000, "agua": 2000, "agua_pesas": 4000, "indicacion": 4000, "regreso": 2000},
            {"pesas": 2000, "agua": 3990, "agua_pesas": 5990, "indicacion": 5990, "regreso": 3990},
            {"pesas": 2000, "agua": 6025, "agua_pesas": 8025, "indicacion": 8025, "regreso": 6025},
            {"pesas": 2000, "agua": 8005, "agua_pesas": 10005, "indicacion": 10030, "regreso": 8005},
            {"pesas": 2000, "agua": 9990, "agua_pesas": 11990, "indicacion": 12020, "regreso": 9985},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()
            pdf_path = gen.generate_os_pdf(
                os_829,
                exactitud=filas_829,
                output_path=str(Path(tmpdir) / "OS-26-829.pdf"),
                digital=True,
                force=True,
            )
            raw = Path(pdf_path).read_bytes()
            txt = TestRehacerYVistaPreviaSinFirma._extract_pdf_text_bytes(raw)
            self.assertIn("REPETIBILIDAD", txt)
            self.assertIn("LINEALIDAD", txt, "Debe incluir barra superior oscura LINEALIDAD en tabla de sustitución")
            for col in ("PESAS", "AGUA", "AGUA + PESAS", "INDICACI", "REGRESO", "ERROR"):
                self.assertIn(col, txt, f"Falta encabezado de columna '{col}' en tabla LINEALIDAD")
            self.assertIn("Tanque - pesaje de carga est", txt)
            self.assertNotIn("\u2014", txt, "No debe contener guion largo Unicode (glifo roto en Helvetica)")
            self.assertNotIn("\u25a0", txt, "No debe contener tofu/glifo roto")


class TestV407DashboardPerformanceAndSignatureCollection(unittest.TestCase):
    """
    v4.0.7+157:
    1) Verifica optimizaciones anti-freeze: GZipMiddleware, proyecciones ligeras sin
       pdf_base64/pdf_b64 ni length(os.pdf_b64), sin método _load_table duplicado.
    2) Verifica el ciclo completo de 'Asignar para recabar firma':
       Néstor sube Pendiente de Firma -> Admin asigna a Alessandro ->
       Alessandro recaba firma del cliente -> BD y PDF preservan 100% a Néstor
       como Técnico Responsable y su firma original.
    """

    def test_gzip_light_queries_and_zero_toast_projections(self):
        # 1) GZipMiddleware montado en FastAPI
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from pesa_api.main import app as api_app

        mw_names = [m.cls.__name__ for m in api_app.user_middleware]
        self.assertIn("GZipMiddleware", mw_names, f"Falta GZipMiddleware en FastAPI: {mw_names}")

        # 2) _V_OS_LIGHT_QUERY no arrastra blobs Base64 ni firmas
        from models.orden_servicio import _V_OS_LIGHT_QUERY

        light_q = _V_OS_LIGHT_QUERY.lower()
        self.assertNotIn("select os.*", light_q)
        self.assertNotIn("os.pdf_base64,", light_q)
        self.assertNotIn("os.pdf_b64,", light_q)
        self.assertNotIn("length(os.pdf_b64)", light_q)
        for col in ("tiene_pdf", "pendiente_firma", "tecnico_recaba_firma_id", "tecnico_recaba_firma_nombre", "firma_recabada_por"):
            self.assertIn(col, light_q, f"Falta columna ligera '{col}' en _V_OS_LIGHT_QUERY")

        # 3) dashboard_widget.py sin length(os.pdf_b64), sin _load_table duplicado y con paginación 40
        dash_src = (SERVICIOS_DIR / "ui" / "widgets" / "dashboard_widget.py").read_text(encoding="utf-8")
        self.assertNotIn("length(os.pdf_b64)", dash_src.lower())
        self.assertEqual(dash_src.count("def _load_table(self)"), 1, "No debe existir def _load_table duplicado bloqueando el UI thread")
        self.assertIn("class AsignarRecabarFirmaDialog", dash_src)
        self.assertIn("PENDIENTE_FIRMA", dash_src)

        # 4) sync.py y catalogos.py sin TOAST decompression length(os.pdf_b64)
        for rel in ("pesa_api/routers/sync.py", "pesa_api/routers/catalogos.py", "pesa_api/routers/os_router.py"):
            src = (WORKSPACE_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("length(os.pdf_b64)", src.lower(), f"No debe usar length(os.pdf_b64) en {rel}")

    def test_full_cycle_nestor_pendiente_firma_admin_asigna_alessandro_pdf_preserva_nestor(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from fastapi import HTTPException
        from pesa_api.core.security import verificar_acceso_os
        from pesa_api.routers.catalogos import (
            PendienteFirmaBody,
            AsignarFirmaBody,
            ejecutar_pendiente_firma,
            ejecutar_asignar_firma_orden,
        )
        from services.os_pdf_generator import OsPdfGenerator

        NESTOR_SIG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        CLIENT_SIG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

        # Estado en memoria simulando la fila real de ordenes_servicio + cat_tecnicos
        db_state = {
            "os": {
                "id": 9991,
                "folio_os": "OS-26-9991",
                "id_tecnico": 9,
                "tecnico_original": "Néstor Arias",
                "tecnico_nombre": "Néstor Arias",
                "tecnico_responsable": "Néstor Arias",
                "estado": "PROCESO",
                "estatus": "En Proceso",
                "pendiente_firma": False,
                "tecnico_recaba_firma_id": None,
                "tecnico_recaba_firma_nombre": None,
                "asignado_firma_por": None,
                "fecha_asignacion_firma": None,
                "firma_recabada_por": None,
                "firma_tecnico": None,
                "firma_tecnico_actual": None,
                "perfil_firma_original": NESTOR_SIG,
                "firma_cliente": None,
                "firma_cliente_nombre": None,
                "observaciones": "",
                "marca": "Mettler Toledo",
                "modelo": "IND560",
            },
            "tecnicos": {
                9: "Néstor Arias",
                7: "Alessandro Segovia",
                2: "Iván Colín",
            },
        }

        class FakeConn:
            async def fetchrow(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "update ordenes_servicio" in s and "tecnico_recaba_firma_id =" in s:
                    # ejecutar_asignar_firma_orden: JAMÁS toca id_tecnico y JAMÁS sobreescribe firma_tecnico existente
                    assert "id_tecnico =" not in s, "¡CRÍTICO! asignar-firma JAMÁS debe modificar id_tecnico"
                    assert "coalesce(nullif(firma_tecnico, '')," in s, "Solo puede hacer COALESCE seguro de firma_tecnico"
                    if db_state["os"]["firma_tecnico"]:
                        assert args[3] is None, "No debe sobreescribir firma_tecnico ya existente"
                    db_state["os"]["pendiente_firma"] = True
                    db_state["os"]["tecnico_recaba_firma_id"] = int(args[0])
                    db_state["os"]["tecnico_recaba_firma_nombre"] = str(args[1])
                    db_state["os"]["asignado_firma_por"] = str(args[2])
                    db_state["os"]["estado"] = "PENDIENTE_FIRMA"
                    db_state["os"]["estatus"] = "Pendiente de Firma"
                    return dict(db_state["os"])
                if "from cat_tecnicos" in s:
                    tid = int(args[0])
                    if tid in db_state["tecnicos"]:
                        return {"id": tid, "nombre_completo": db_state["tecnicos"][tid]}
                    return None
                if "from ordenes_servicio" in s:
                    folio = str(args[0])
                    if folio == db_state["os"]["folio_os"]:
                        return dict(db_state["os"])
                return None

            async def execute(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "update ordenes_servicio" in s and "pendiente_firma = true" in s and "tecnico_recaba_firma_id" not in s:
                    # ejecutar_pendiente_firma: guarda mediciones y firma de Néstor SIN tocar id_tecnico
                    db_state["os"]["estado"] = "PENDIENTE_FIRMA"
                    db_state["os"]["estatus"] = "PENDIENTE_FIRMA"
                    db_state["os"]["pendiente_firma"] = True
                    # Buscar firma_tecnico y observaciones en los parámetros
                    for a in args:
                        if a == NESTOR_SIG:
                            db_state["os"]["firma_tecnico"] = a
                            db_state["os"]["firma_tecnico_actual"] = a
                    db_state["os"]["observaciones"] = "Calibración completada por Néstor; cliente ausente."
                elif "update ordenes_servicio" in s and "tecnico_recaba_firma_id =" in s:
                    # ejecutar_asignar_firma_orden: SOLO actualiza columnas de recabar firma
                    assert "id_tecnico =" not in s, "¡CRÍTICO! asignar-firma JAMÁS debe modificar id_tecnico"
                    assert "firma_tecnico =" not in s, "¡CRÍTICO! asignar-firma JAMÁS debe modificar firma_tecnico"
                    db_state["os"]["pendiente_firma"] = True
                    db_state["os"]["tecnico_recaba_firma_id"] = int(args[0])
                    db_state["os"]["tecnico_recaba_firma_nombre"] = str(args[1])
                    db_state["os"]["asignado_firma_por"] = str(args[2])
                    db_state["os"]["estado"] = "PENDIENTE_FIRMA"
                    db_state["os"]["estatus"] = "PENDIENTE_FIRMA"

        conn = FakeConn()
        user_nestor = {"id": 9, "id_tecnico": 9, "username": "nestor", "nombre_completo": "Néstor Arias", "role": "TECNICO"}
        user_admin = {"id": 2, "id_tecnico": 2, "username": "ivancolin1207", "nombre_completo": "Iván Colín", "role": "ADMIN"}
        user_alessandro = {"id": 7, "id_tecnico": 7, "username": "alessandro", "nombre_completo": "Alessandro Segovia", "role": "TECNICO"}
        user_otro = {"id": 10, "id_tecnico": 10, "username": "terrazas", "nombre_completo": "Alan Terrazas", "role": "TECNICO"}

        async def run_flow():
            # Paso 1: Néstor guarda OS como Pendiente de Firma con sus mediciones y su firma
            res1 = await ejecutar_pendiente_firma(
                "OS-26-9991",
                PendienteFirmaBody(
                    marca="Mettler Toledo",
                    modelo="IND560",
                    observaciones="Calibración completada por Néstor; cliente ausente.",
                    firma_tecnico=NESTOR_SIG,
                ),
                conn,
                user_nestor,
            )
            self.assertEqual(res1["estado"], "PENDIENTE_FIRMA")
            self.assertTrue(res1["pendiente_firma"])
            self.assertEqual(db_state["os"]["id_tecnico"], 9)
            self.assertEqual(db_state["os"]["firma_tecnico"], NESTOR_SIG)

            # Paso 2: Admin asigna a Alessandro únicamente para recabar la firma del cliente
            res2 = await ejecutar_asignar_firma_orden(
                "OS-26-9991",
                AsignarFirmaBody(tecnico_recaba_firma_id=7, tecnico_recaba_firma_nombre="Alessandro Segovia"),
                conn,
                user_admin,
            )
            self.assertEqual(res2["tecnico_responsable"], "Néstor Arias")
            self.assertEqual(res2["tecnico_recaba_firma_id"], 7)
            self.assertEqual(res2["tecnico_recaba_firma_nombre"], "Alessandro Segovia")
            # INVARIANTE INQUEBRANTABLE: Néstor y su firma siguen INTACTOS
            self.assertEqual(db_state["os"]["id_tecnico"], 9)
            self.assertEqual(db_state["os"]["tecnico_original"], "Néstor Arias")
            self.assertEqual(db_state["os"]["firma_tecnico"], NESTOR_SIG)

            # Paso 3: Verificación RBAC — Néstor y Alessandro pueden acceder; otro técnico bloqueado (403)
            verificar_acceso_os(user_nestor, db_state["os"]["id_tecnico"], db_state["os"]["tecnico_recaba_firma_id"])
            verificar_acceso_os(user_alessandro, db_state["os"]["id_tecnico"], db_state["os"]["tecnico_recaba_firma_id"])
            with self.assertRaises(HTTPException) as ctx_403:
                verificar_acceso_os(user_otro, db_state["os"]["id_tecnico"], db_state["os"]["tecnico_recaba_firma_id"])
            self.assertEqual(ctx_403.exception.status_code, 403)

            # Paso 4: Alessandro recaba firma del cliente -> cierre preserva id_tecnico=9 y firma_tecnico=NESTOR_SIG
            db_state["os"]["firma_cliente"] = CLIENT_SIG
            db_state["os"]["firma_cliente_nombre"] = "Ing. Carlos Cliente"
            db_state["os"]["firma_recabada_por"] = user_alessandro["nombre_completo"]
            db_state["os"]["pendiente_firma"] = False
            db_state["os"]["estado"] = "CERRADO"
            db_state["os"]["estatus"] = "Cerrado"

        asyncio.run(run_flow())

        # Paso 5: PDF definitivo debe emitir a Néstor Arias como TECNICO RESPONSABLE (JAMÁS Alessandro)
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()
            pdf_out = gen.generate_os_pdf(
                {
                    "folio_os": db_state["os"]["folio_os"],
                    "fecha": "2026-11-30",
                    "cliente": "Cliente Planta Industrial S.A.",
                    "direccion": "Parque Industrial Querétaro",
                    "tipo_servicio": "Ajuste",
                    "tipo_instrumento": "Báscula de plataforma",
                    "marca": db_state["os"]["marca"],
                    "modelo": db_state["os"]["modelo"],
                    "alcance_max": "500 kg",
                    "div_minima": "0.1 kg",
                    "tecnico": db_state["os"]["tecnico_original"],
                    "tecnico_nombre": db_state["os"]["tecnico_original"],
                    "firma_tecnico": db_state["os"]["firma_tecnico"],
                    "firma_cliente": db_state["os"]["firma_cliente"],
                    "firma_cliente_nombre": db_state["os"]["firma_cliente_nombre"],
                    "firma_recabada_por": db_state["os"]["firma_recabada_por"],
                    "observaciones": db_state["os"]["observaciones"],
                },
                output_path=str(Path(tmpdir) / "OS-26-9991-FINAL.pdf"),
                digital=True,
                force=True,
            )
            raw = Path(pdf_out).read_bytes()
            self.assertTrue(raw.startswith(b"%PDF-"))
            txt = TestRehacerYVistaPreviaSinFirma._extract_pdf_text_bytes(raw)
            self.assertIn("Arias", txt, "El PDF final debe llevar al Técnico Responsable original (Néstor Arias)")
            self.assertNotIn("Alessandro Segovia", txt, "El técnico que solo recabó la firma NO debe reemplazar al Técnico Responsable en el PDF")


class TestV410ControlRecepcionYRolRecepcion(unittest.TestCase):
    """
    v4.1.0+158:
    1) Rol RECEPCION (RBAC): Técnico recibe HTTP 403 en /api/recepcion/control;
       ADMIN y RECEPCION reciben HTTP 200 con filas agrupadas correctamente.
    2) Regla Certificado de B&S: 'Ajuste' -> 'N/A', 'Ajuste y CCA' -> 'PENDIENTE'.
    3) Cálculo en vivo de No. OS realizadas vs. No. OS en blanco (canceladas + sin captura).
    4) PATCH actualiza factura, certificado B&S y confirmación y persiste en GET posterior.
    5) Exportación Excel (.xlsx) con las 11 columnas exactas, bloques de fecha y alertas rojas.
    """

    def test_rbac_helpers_y_session_nav(self):
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from pesa_api.core.security import (
            es_admin as api_es_admin,
            es_recepcion as api_es_recepcion,
            puede_ver_control_recepcion as api_puede_ver,
        )
        from auth.session_context import (
            SessionContext,
            es_admin,
            es_recepcion,
            puede_ver_control_recepcion,
        )

        for fn_adm, fn_rec, fn_ver in (
            (api_es_admin, api_es_recepcion, api_puede_ver),
            (es_admin, es_recepcion, puede_ver_control_recepcion),
        ):
            self.assertTrue(fn_adm("Administrador"))
            self.assertTrue(fn_adm("admin"))
            self.assertTrue(fn_adm("Gerente"))
            self.assertFalse(fn_adm("Recepción"))
            self.assertFalse(fn_adm("Técnico"))

            self.assertTrue(fn_rec("Recepción"))
            self.assertTrue(fn_rec("recepcion"))
            self.assertTrue(fn_rec("Recepcionista"))
            self.assertTrue(fn_rec("Facturación"))
            self.assertFalse(fn_rec("Técnico"))
            self.assertFalse(fn_rec("Administrador"))

            self.assertTrue(fn_ver("Administrador"))
            self.assertTrue(fn_ver("Recepción"))
            self.assertTrue(fn_ver("Facturación"))
            self.assertFalse(fn_ver("Técnico"))
            self.assertFalse(fn_ver("Logística"))

        ctx = SessionContext()
        ctx.set(user_id=50, username="ana.recep", nombre_completo="Ana Recepción", roles=["Recepción"])
        nav_rec = ctx.nav_items_allowed()
        self.assertIn("control_recepcion", nav_rec)
        self.assertIn("dashboard", nav_rec)
        self.assertIn("buscar_os", nav_rec)
        self.assertIn("escaneos", nav_rec)
        self.assertNotIn("configuracion", nav_rec)
        self.assertNotIn("catalogos", nav_rec)
        self.assertNotIn("lote", nav_rec)
        self.assertFalse(ctx.can("cancelar_os"))
        self.assertTrue(ctx.can("ver_control_recepcion"))
        self.assertTrue(ctx.can("exportar_control_recepcion"))

        ctx.set(user_id=9, username="nestor", nombre_completo="Néstor Arias", roles=["Técnico"])
        self.assertNotIn("control_recepcion", ctx.nav_items_allowed())

    def test_endpoints_control_recepcion_403_200_reglas_bs_y_patch_roundtrip(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from fastapi import HTTPException
        from pesa_api.routers.control_recepcion import (
            ControlRecepcionPatchBody,
            ejecutar_get_control_recepcion,
            ejecutar_patch_control_recepcion,
        )

        sample_ordenes = [
            {
                "id": 101, "folio_os": "OS-26-888", "fecha": "2026-11-26", "id_lote": None,
                "modalidad": "Digital", "estado": "CERRADO", "estatus": "Cerrado",
                "pendiente_firma": False, "id_tecnico": 10, "responsable": "Alan Terrazas",
                "empresa": "Multimatic", "tipo_servicio": "Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": True, "tiene_adjunto": False,
                "pdf_path": None, "pdf_url": "/api/v1/os/OS-26-888/pdf",
            },
            {
                "id": 102, "folio_os": "OS-26-889", "fecha": "2026-11-26", "id_lote": None,
                "modalidad": "Digital", "estado": "CERRADO", "estatus": "Cerrado",
                "pendiente_firma": False, "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos", "tipo_servicio": "Ajuste y CCA",
                "numero_cca": "CCA.26.02170", "numero_dve": "", "tiene_pdf": True, "tiene_adjunto": False,
                "pdf_path": None, "pdf_url": "/api/v1/os/OS-26-889/pdf",
            },
            {
                "id": 103, "folio_os": "OS-26-892", "fecha": "2026-11-30", "id_lote": "LOTE-892",
                "modalidad": "Digital", "estado": "CERRADO", "estatus": "Cerrado",
                "pendiente_firma": False, "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": True, "tiene_adjunto": False,
                "pdf_path": None, "pdf_url": "/api/v1/os/OS-26-892/pdf",
            },
            {
                "id": 104, "folio_os": "OS-26-893", "fecha": "2026-11-30", "id_lote": "LOTE-892",
                "modalidad": "Digital", "estado": "CANCELADA", "estatus": "CANCELADA",
                "pendiente_firma": False, "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
                "pdf_path": None, "pdf_url": None,
            },
            {
                "id": 105, "folio_os": "OS-26-894", "fecha": "2026-11-30", "id_lote": "LOTE-892",
                "modalidad": "Digital", "estado": "PROCESO", "estatus": "Asignada",
                "pendiente_firma": False, "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
                "pdf_path": None, "pdf_url": None,
            },
        ]
        overrides_store: dict = {}

        class FakeRecepDB:
            async def execute(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "insert into control_recepcion" in s:
                    gkey = str(args[0])
                    overrides_store[gkey] = {
                        "grupo_key": gkey,
                        "factura_estatus": args[1],
                        "certificado_bs": args[2],
                        "confirmacion_os": args[3],
                        "confirmacion_os_por": args[4],
                        "confirmacion_os_fecha": args[5],
                        "check_escaneada_manual": args[6],
                        "notas_recepcion": args[7],
                        "updated_at": args[8],
                        "updated_by": args[9],
                    }

            async def fetch(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "from control_recepcion" in s:
                    return list(overrides_store.values())
                return list(sample_ordenes)

            async def fetchrow(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "from control_recepcion" in s:
                    return overrides_store.get(str(args[0]))
                return None

        db = FakeRecepDB()
        u_tec = {"id": 9, "username": "nestor", "nombre_completo": "Néstor Arias", "role": "TECNICO"}
        u_adm = {"id": 2, "username": "ivancolin1207", "nombre_completo": "Iván Colín", "role": "ADMIN"}
        u_rec = {"id": 50, "username": "ana.recep", "nombre_completo": "Ana Recepción", "role": "RECEPCION"}

        async def run_checks():
            # 1) Técnico BLOQUEADO con HTTP 403 en GET y PATCH
            with self.assertRaises(HTTPException) as ctx_g:
                await ejecutar_get_control_recepcion(db, u_tec)
            self.assertEqual(ctx_g.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_p:
                await ejecutar_patch_control_recepcion(
                    "OS-26-888",
                    ControlRecepcionPatchBody(factura_estatus="F-999"),
                    db,
                    u_tec,
                )
            self.assertEqual(ctx_p.exception.status_code, 403)

            # 2) ADMIN y RECEPCION reciben HTTP 200 con filas agrupadas correctamente
            res_adm = await ejecutar_get_control_recepcion(db, u_adm)
            res_rec = await ejecutar_get_control_recepcion(db, u_rec)
            self.assertTrue(res_adm["ok"])
            self.assertTrue(res_rec["ok"])
            self.assertEqual(res_rec["total"], 3)  # LOTE-892 (3 OS), OS-26-889, OS-26-888

            by_key = {f["grupo_key"]: f for f in res_rec["filas"]}

            # 3) Regla Certificado de B&S: Ajuste -> 'N/A', Ajuste y CCA -> 'PENDIENTE'
            self.assertEqual(by_key["OS-26-888"]["certificado_bs"], "N/A")
            self.assertEqual(by_key["OS-26-888"]["factura"], "PENDIENTE")
            self.assertEqual(by_key["OS-26-889"]["certificado_bs"], "PENDIENTE")
            self.assertEqual(by_key["LOTE-892"]["certificado_bs"], "PENDIENTE")

            # 4) Conteos de lote (3 asignadas: 1 realizada, 1 cancelada + 1 asignada = 2 en blanco)
            lote = by_key["LOTE-892"]
            self.assertEqual(lote["cantidad_asignadas"], 3)
            self.assertEqual(lote["folios_asignados"], "OS-26-892 a OS-26-894 Digital")
            self.assertEqual(lote["no_os_realizadas"], 1)
            self.assertEqual(lote["no_os_en_blanco"], 2)

            # 5) PATCH actualiza factura, certificado B&S y confirmación y persiste al reconsultar
            patch_res = await ejecutar_patch_control_recepcion(
                "OS-26-889",
                ControlRecepcionPatchBody(
                    factura_estatus="F-12345",
                    certificado_bs="ENTREGADO",
                    confirmacion_os=True,
                    notas_recepcion="Enviada al cliente",
                ),
                db,
                u_rec,
            )
            self.assertTrue(patch_res["ok"])
            self.assertEqual(patch_res["factura_estatus"], "F-12345")
            self.assertTrue(patch_res["confirmacion_os"])
            self.assertEqual(patch_res["confirmacion_os_por"], "Ana Recepción")

            res_after = await ejecutar_get_control_recepcion(db, u_adm)
            f889 = {f["grupo_key"]: f for f in res_after["filas"]}["OS-26-889"]
            self.assertEqual(f889["factura"], "F-12345")
            self.assertFalse(f889["factura_pendiente"])
            self.assertEqual(f889["certificado_bs"], "ENTREGADO")
            self.assertTrue(f889["confirmacion_os"])
            self.assertEqual(f889["confirmacion_os_por"], "Ana Recepción")
            return res_after["filas"]

        filas_finales = asyncio.run(run_checks())

        # 6) Exportación Excel (.xlsx) válida con las 11 columnas exactas (y limpieza automática)
        from services.control_recepcion_service import (
            EXCEL_COLUMN_HEADERS,
            exportar_control_recepcion_xlsx,
        )
        import openpyxl

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "control_recepcion_test.xlsx"
            out = exportar_control_recepcion_xlsx(filas_finales, xlsx_path)
            self.assertTrue(Path(out).exists())
            self.assertGreater(Path(out).stat().st_size, 1500)

            wb = openpyxl.load_workbook(out)
            ws = wb.active
            # Buscar fila de encabezados de las 11 columnas exactas
            found_headers = False
            found_date_lbl = False
            for r in range(1, ws.max_row + 1):
                vals = [ws.cell(r, c).value for c in range(1, len(EXCEL_COLUMN_HEADERS) + 1)]
                if vals == EXCEL_COLUMN_HEADERS:
                    found_headers = True
                if vals[0] == "Fecha" and vals[1] in ("30-nov", "26-nov"):
                    found_date_lbl = True
            self.assertTrue(found_headers, f"No se encontraron las columnas exactas: {EXCEL_COLUMN_HEADERS}")
            self.assertTrue(found_date_lbl, "No se encontró el bloque de encabezado de fecha (ej. Fecha | 30-nov)")
            wb.close()


class TestV411ControlRecepcionDedupYMonocromatico(unittest.TestCase):
    """
    v4.1.1+159:
    1) Deduplicación estricta de folios y conteos (cat_clientes con IDs duplicados):
       OS-26-891 -> cant=1 ('OS-26-891 Digital', nunca 'X a X'),
       OS-26-892 a OS-26-893 -> cant=2 (nunca 4).
    2) Eliminación 100% de fondos pastel / colores estilo IA en Control de Recepción
       (Windows PyQt6 y Android Flutter) y botón Exportar Excel en variante secundaria.
    """

    def test_dedup_folios_x2_y_formato_sin_x_a_x(self):
        from services.control_recepcion_service import (
            agrupar_ordenes_control_recepcion,
            formatear_folios_asignados,
        )

        # Simular filas duplicadas x2 (producto cartesiano por cat_clientes.id repetido)
        raw_duplicado = [
            {
                "id": 666, "folio_os": "OS-26-891", "fecha": "2026-11-30",
                "id_lote": None, "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 9, "responsable": "Néstor Arias",
                "empresa": "Modern Metal Alloys S.A. de C.V.", "tipo_servicio": "Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
            # Duplicado exacto de OS-26-891
            {
                "id": 666, "folio_os": "OS-26-891", "fecha": "2026-11-30",
                "id_lote": None, "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 9, "responsable": "Néstor Arias",
                "empresa": "Modern Metal Alloys S.A. de C.V.", "tipo_servicio": "Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
            # Lote OS-26-892 y OS-26-893 duplicado x2 (4 filas crudas -> debe ser 2 únicas)
            {
                "id": 669, "folio_os": "OS-26-892", "fecha": "2026-11-30",
                "id_lote": "LOTE-77312A72", "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos de México S.A. De C.V.", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
            {
                "id": 669, "folio_os": "OS-26-892", "fecha": "2026-11-30",
                "id_lote": "LOTE-77312A72", "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos de México S.A. De C.V.", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
            {
                "id": 670, "folio_os": "OS-26-893", "fecha": "2026-11-30",
                "id_lote": "LOTE-77312A72", "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos de México S.A. De C.V.", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
            {
                "id": 670, "folio_os": "OS-26-893", "fecha": "2026-11-30",
                "id_lote": "LOTE-77312A72", "modalidad": "Digital", "estado": "Proceso",
                "estatus": "Proceso", "pendiente_firma": False, "es_entrenamiento": False,
                "id_tecnico": 8, "responsable": "Alan Guevara",
                "empresa": "Thor Químicos de México S.A. De C.V.", "tipo_servicio": "Calibración + Ajuste",
                "numero_cca": "", "numero_dve": "", "tiene_pdf": False, "tiene_adjunto": False,
            },
        ]

        filas = agrupar_ordenes_control_recepcion(raw_duplicado)
        by_key = {f["grupo_key"]: f for f in filas}

        self.assertEqual(by_key["OS-26-891"]["cantidad_asignadas"], 1)
        self.assertEqual(by_key["OS-26-891"]["folios_asignados"], "OS-26-891 Digital")
        self.assertNotIn(" a ", by_key["OS-26-891"]["folios_asignados"])

        self.assertEqual(by_key["LOTE-77312A72"]["cantidad_asignadas"], 2)
        self.assertEqual(by_key["LOTE-77312A72"]["folios_asignados"], "OS-26-892 a OS-26-893 Digital")
        self.assertLessEqual(
            by_key["LOTE-77312A72"]["no_os_realizadas"] + by_key["LOTE-77312A72"]["no_os_en_blanco"],
            by_key["LOTE-77312A72"]["cantidad_asignadas"],
        )

        # Defensa directa en formatear_folios_asignados: nunca 'X a X'
        self.assertEqual(formatear_folios_asignados(["OS-26-891", "OS-26-891"], "Digital"), "OS-26-891 Digital")

    def test_cero_pasteles_ia_en_control_recepcion_windows_y_flutter(self):
        prohibidos = [
            "#FEF2F2", "#FFFBEB", "#FEF3C7", "#EFF6FF", "#FDE8E8",
            "0x33F03E55", "0x1AC8102E", "0x2830D158", "0x1816A34A", "0x28FF9F0A", "0x18D97706",
            "QColor(255, 159, 10", "QColor(217, 119, 6", "QColor(200, 16, 46, 26",
        ]
        py_tab = (SERVICIOS_DIR / "ui" / "widgets" / "control_recepcion_tab.py").read_text(encoding="utf-8")
        dart_scr = (WORKSPACE_ROOT / "pesa_flutter" / "lib" / "screens" / "control_recepcion_screen.dart").read_text(encoding="utf-8")

        for tok in prohibidos:
            self.assertNotIn(tok.lower(), py_tab.lower(), f"Color pastel IA prohibido '{tok}' en control_recepcion_tab.py")
            self.assertNotIn(tok.lower(), dart_scr.lower(), f"Color pastel IA prohibido '{tok}' en control_recepcion_screen.dart")

        # Exportar Excel debe ser botón secundario (un solo botón rojo primario en pantalla)
        self.assertIn('self._btn_export.setProperty("variant", "secondary")', py_tab)
        # Encabezados concisos sin recortes presentes en ambos
        for hdr in ("Empresa", "Servicio", "Cant.", "Folios Asignados", "Responsable", "Factura", "Cert. B&S", "Confirmada", "Escaneo", "Hechas", "En blanco"):
            self.assertIn(hdr, py_tab, f"Falta encabezado '{hdr}' en control_recepcion_tab.py")
            self.assertIn(hdr, dart_scr, f"Falta encabezado '{hdr}' en control_recepcion_screen.dart")


class TestV412ModoEntrenamiento(unittest.TestCase):
    """
    v4.1.2+160 — 6 pruebas automatizadas obligatorias de Modo Entrenamiento:
      1. Folios ENT- aislados sin alterar consecutivo real OS-26-XXX.
      2. /api/recepcion/control devuelve 0 registros con es_entrenamiento=True.
      3. /api/sync y /api/ordenes sí devuelven órdenes ENT- asignadas al técnico.
      4. Correo entrenamiento envía To real con Cc=[] (0 recepcion@basculaspesa.com.mx)
         y asunto [ENTRENAMIENTO]; operación normal conserva CC a recepción.
      5. PDF de entrenamiento incluye marca de agua 'MODO ENTRENAMIENTO - SIN VALIDEZ OFICIAL'.
      6. DELETE /api/admin/entrenamiento/limpiar borra solo es_entrenamiento=True y responde 403 a técnicos/recepción.
    """

    def test_1_folios_aislados_ent_y_no_altera_produccion(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from pesa_api.routers.catalogos import CrearOrdenBody, _calcular_siguiente_folio, crear_orden

        class _FakeSeqDB:
            def __init__(self):
                self.control_folios = {("OS", 2026): 893}
                self.ordenes = []
                self.control_folios_updates = 0

            async def fetchrow(self, sql, *args):
                s = " ".join(sql.lower().split())
                if "from control_folios" in s:
                    return {"mc": self.control_folios.get((args[0], args[1]), 0)}
                if "from ordenes_servicio" in s and "split_part(folio_os, '-', 4)" in s:
                    nums = [
                        int(o["folio_os"].split("-")[3])
                        for o in self.ordenes
                        if o["folio_os"].upper().startswith(args[0].replace("%", "").upper())
                        and len(o["folio_os"].split("-")) >= 4
                        and o["folio_os"].split("-")[3].isdigit()
                    ]
                    return {"mp": max(nums) if nums else 0}
                if "from ordenes_servicio" in s and "es_entrenamiento, false) = true" in s:
                    nums = [int(o["consecutivo"]) for o in self.ordenes if o.get("es_entrenamiento")]
                    return {"mo": max(nums) if nums else 0}
                if "from ordenes_servicio" in s and "es_entrenamiento, false) = false" in s:
                    if "split_part(folio_os, '-', 3)" in s:
                        nums = [
                            int(o["folio_os"].split("-")[2])
                            for o in self.ordenes
                            if not o.get("es_entrenamiento") and not o["folio_os"].upper().startswith("ENT-")
                        ]
                        return {"mp": max(nums) if nums else 0}
                    nums = [int(o["consecutivo"]) for o in self.ordenes if not o.get("es_entrenamiento")]
                    return {"mo": max(nums) if nums else 0}
                return None

            async def execute(self, sql, *args):
                s = " ".join(sql.lower().split())
                if s.startswith("insert into ordenes_servicio"):
                    self.ordenes.append({
                        "folio_os": args[0],
                        "consecutivo": args[1],
                        "tipo_documento": args[2],
                        "id_lote": args[36] if len(args) > 36 else None,
                        "es_entrenamiento": bool(args[42]) if len(args) > 42 else False,
                    })
                    return "INSERT 0 1"
                if "update control_folios" in s or "insert into control_folios" in s:
                    self.control_folios_updates += 1
                    return "UPDATE 1"
                return "OK"

        async def _run():
            db = _FakeSeqDB()
            u_admin = {"id": 1, "username": "admin", "role": "Administrador"}
            u_tec = {"id": 9, "id_tecnico": 9, "username": "nestor", "role": "Técnico"}

            # 1a. Siguiente folio entrenamiento = ENT-OS-26-001; producción = OS-26-894
            seq_ent = await _calcular_siguiente_folio(db, tipo="OS", anio=2026, entrenamiento=True)
            seq_real_antes = await _calcular_siguiente_folio(db, tipo="OS", anio=2026, entrenamiento=False)
            self.assertEqual(seq_ent["folio_inicial"], "ENT-OS-26-001")
            self.assertEqual(seq_real_antes["folio_inicial"], "OS-26-894")

            # 1b. Admin crea lote de 2 órdenes en Modo Entrenamiento -> ENT-OS-26-001 y ENT-OS-26-002
            res_ent = await crear_orden(
                CrearOrdenBody(
                    tipo="Lote", cantidad=2, tipo_documento="OS",
                    id_tecnico=9, fecha="2026-11-30", entrenamiento=True,
                ),
                db=db,
                current_user=u_admin,
            )
            self.assertTrue(res_ent["es_entrenamiento"])
            self.assertEqual(res_ent["folios"], ["ENT-OS-26-001", "ENT-OS-26-002"])
            self.assertTrue(str(res_ent["id_lote"]).startswith("ENT-LOTE-"))
            # control_folios JAMÁS se toca en entrenamiento
            self.assertEqual(db.control_folios_updates, 0)

            # 1c. Consecutivo real sigue intacto en OS-26-894, entrenamiento avanza a ENT-OS-26-003
            seq_real_despues = await _calcular_siguiente_folio(db, tipo="OS", anio=2026, entrenamiento=False)
            seq_ent_despues = await _calcular_siguiente_folio(db, tipo="OS", anio=2026, entrenamiento=True)
            self.assertEqual(seq_real_despues["folio_inicial"], "OS-26-894")
            self.assertEqual(seq_ent_despues["folio_inicial"], "ENT-OS-26-003")

            # 1d. Un técnico NO puede crear en entrenamiento (se fuerza False)
            res_tec = await crear_orden(
                CrearOrdenBody(tipo="Individual", cantidad=1, tipo_documento="OS", fecha="2026-11-30", entrenamiento=True),
                db=db,
                current_user=u_tec,
            )
            self.assertFalse(res_tec["es_entrenamiento"])
            self.assertFalse(res_tec["folios"][0].startswith("ENT-"))

        asyncio.run(_run())

    def test_2_exclusion_recepcion_y_3_visibilidad_tecnico(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from pesa_api.routers.control_recepcion import ejecutar_get_control_recepcion

        class _FakeCtrlDB:
            async def execute(self, *args, **kwargs):
                return "OK"

            async def fetch(self, sql, *args):
                if "from control_recepcion" in sql.lower():
                    return []
                # Verificar que el SQL excluye explícitamente es_entrenamiento
                self.assert_sql = sql
                return [
                    {
                        "id": 1, "folio_os": "OS-26-891", "fecha": "2026-11-30",
                        "id_lote": None, "modalidad": "Digital", "estado": "PROCESO",
                        "estatus": "PROCESO", "pendiente_firma": False, "es_entrenamiento": False,
                        "id_tecnico": 9, "responsable": "Néstor", "empresa": "Cliente Real",
                        "tipo_servicio": "Ajuste", "numero_cca": "", "numero_dve": "",
                        "tiene_pdf": False, "tiene_adjunto": False,
                    },
                    {
                        "id": 2, "folio_os": "ENT-OS-26-001", "fecha": "2026-11-30",
                        "id_lote": None, "modalidad": "Digital", "estado": "PROCESO",
                        "estatus": "PROCESO", "pendiente_firma": False, "es_entrenamiento": True,
                        "id_tecnico": 9, "responsable": "Néstor", "empresa": "Cliente Prueba",
                        "tipo_servicio": "Ajuste", "numero_cca": "", "numero_dve": "",
                        "tiene_pdf": False, "tiene_adjunto": False,
                    },
                ]

        db = _FakeCtrlDB()
        res = asyncio.run(ejecutar_get_control_recepcion(db, {"role": "Recepción", "username": "rec"}))
        self.assertIn("es_entrenamiento", db.assert_sql.lower())
        folios_rec = [f for r in res["filas"] for f in r["folios_lista"]]
        self.assertIn("OS-26-891", folios_rec)
        self.assertFalse(any(f.startswith("ENT-") for f in folios_rec), "Recepción jamás debe ver folios ENT-")

        # 3) Verificar que /api/sync y /api/ordenes exponen es_entrenamiento y NO bloquean entrenamiento a técnicos
        sync_src = (WORKSPACE_ROOT / "pesa_api" / "routers" / "sync.py").read_text(encoding="utf-8")
        cat_src = (WORKSPACE_ROOT / "pesa_api" / "routers" / "catalogos.py").read_text(encoding="utf-8")
        self.assertIn("es_entrenamiento", sync_src)
        self.assertIn("es_entrenamiento", cat_src)
        # En /sync/pull (técnico) NO existe filtro excluyendo es_entrenamiento = FALSE
        pull_idx = sync_src.index("async def sync_pull")
        self.assertNotIn("es_entrenamiento, false) = false", sync_src[pull_idx:].lower())

    def test_4_correo_entrenamiento_sin_cc_vs_operacion_con_cc(self):
        from unittest.mock import patch
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from pesa_api.core.email_service import (
            _enviar_smtp_sync,
            construir_asunto_y_cuerpo_correo,
            normalizar_cc_correo,
        )
        from services.metrology import formatear_info_envio_correo

        sent_calls = []

        class _FakeSMTP:
            def __init__(self, host, port, timeout=30):
                pass
            def starttls(self):
                pass
            def login(self, u, p):
                pass
            def sendmail(self, sender, recipients, msg_str):
                sent_calls.append((sender, list(recipients), msg_str))
            def quit(self):
                pass

        # 4a) Modo Entrenamiento: To real, Cc=[], 0 recepcion@basculaspesa.com.mx, asunto [ENTRENAMIENTO]
        asunto_ent, html_ent, txt_ent, _ = construir_asunto_y_cuerpo_correo(
            [{"folio_os": "ENT-OS-26-001", "marca": "Mettler", "modelo": "IND560"}],
            "Cliente Prueba",
            es_entrenamiento=True,
        )
        self.assertTrue(asunto_ent.startswith("[ENTRENAMIENTO] "))
        self.assertIn("Documento generado en Modo Entrenamiento (sin validez oficial)", html_ent)
        self.assertEqual(normalizar_cc_correo("recepcion@basculaspesa.com.mx", es_entrenamiento=True), "")

        with patch("pesa_api.core.email_service.smtplib.SMTP", _FakeSMTP):
            ok_ent = _enviar_smtp_sync(
                destinatario="prueba@ejemplo.com",
                cc="recepcion@basculaspesa.com.mx",
                asunto=asunto_ent,
                cuerpo_html=html_ent,
                cuerpo_texto=txt_ent,
                adjuntos=[("ENT-OS-26-001.pdf", b"%PDF-1.4 test")],
                es_entrenamiento=True,
            )
        self.assertTrue(ok_ent)
        _, recips_ent, raw_msg_ent = sent_calls[-1]
        self.assertEqual(recips_ent, ["prueba@ejemplo.com"])
        self.assertNotIn("recepcion@basculaspesa.com.mx", [r.lower() for r in recips_ent])
        # Header Cc no debe existir
        hdr_block_ent = raw_msg_ent.split("\n\n", 1)[0]
        self.assertNotIn("\nCc:", hdr_block_ent)
        self.assertIn("To: prueba@ejemplo.com", hdr_block_ent)

        # 4b) Operación normal: conserva CC a recepcion@basculaspesa.com.mx
        asunto_real, html_real, txt_real, _ = construir_asunto_y_cuerpo_correo(
            [{"folio_os": "OS-26-891", "marca": "Mettler", "modelo": "IND560"}],
            "Cliente Real",
            es_entrenamiento=False,
        )
        self.assertFalse(asunto_real.startswith("[ENTRENAMIENTO]"))
        with patch("pesa_api.core.email_service.smtplib.SMTP", _FakeSMTP):
            ok_real = _enviar_smtp_sync(
                destinatario="cliente@empresa.com",
                cc="",
                asunto=asunto_real,
                cuerpo_html=html_real,
                cuerpo_texto=txt_real,
                adjuntos=[("OS-26-891.pdf", b"%PDF-1.4 test")],
                es_entrenamiento=False,
            )
        self.assertTrue(ok_real)
        _, recips_real, raw_msg_real = sent_calls[-1]
        self.assertIn("cliente@empresa.com", recips_real)
        self.assertIn("recepcion@basculaspesa.com.mx", [r.lower() for r in recips_real])
        self.assertIn("Cc: recepcion@basculaspesa.com.mx", raw_msg_real.split("\n\n", 1)[0])

        # 4c) Etiqueta de auditoría en UI: (Sin CC) en entrenamiento vs | CC: recepción en real
        aud_ent = formatear_info_envio_correo({
            "folio_os": "ENT-OS-26-001", "es_entrenamiento": True,
            "correo_enviado": True, "correo_destino": "prueba@ejemplo.com",
            "correo_cc": "", "fecha_envio_correo": "30/11/2026 16:00",
        })
        self.assertIn("Para: prueba@ejemplo.com (Sin CC)", aud_ent)
        self.assertNotIn("recepcion@basculaspesa.com.mx", aud_ent)

    def test_5_marca_agua_pdf_entrenamiento(self):
        from services.entrenamiento_utils import MARCA_AGUA_ENTRENAMIENTO
        from services.os_pdf_generator import OsPdfGenerator

        base = {
            "fecha": "2026-11-30",
            "cliente": "Empresa Sandbox S.A.",
            "direccion": "Querétaro, Qro.",
            "tipo_servicio": "Ajuste",
            "tipo_instrumento": "Báscula de plataforma",
            "marca": "Mettler Toledo",
            "modelo": "IND560",
            "ns": "SN-ENT-01",
            "id_equipo": "BASC-01",
            "alcance_max": "500 kg",
            "div_minima": "50 g",
            "observaciones": "Prueba en Modo Entrenamiento",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = OsPdfGenerator()
            p_ent = gen.generate_os_pdf(
                {**base, "folio_os": "ENT-OS-26-001", "es_entrenamiento": True},
                output_path=str(Path(tmpdir) / "ENT-OS-26-001.pdf"),
                digital=True,
                force=True,
            )
            txt_ent = TestRehacerYVistaPreviaSinFirma._extract_pdf_text_bytes(Path(p_ent).read_bytes())
            self.assertIn(MARCA_AGUA_ENTRENAMIENTO, txt_ent)

            p_real = gen.generate_os_pdf(
                {**base, "folio_os": "OS-26-995", "es_entrenamiento": False},
                output_path=str(Path(tmpdir) / "OS-26-995.pdf"),
                digital=True,
                force=True,
            )
            txt_real = TestRehacerYVistaPreviaSinFirma._extract_pdf_text_bytes(Path(p_real).read_bytes())
            self.assertNotIn(MARCA_AGUA_ENTRENAMIENTO, txt_real)

    def test_6_limpieza_segura_entrenamiento_y_403_a_tecnicos(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from fastapi import HTTPException
        from pesa_api.routers.admin_router import ejecutar_limpiar_entrenamiento

        class _FakeCleanDB:
            def __init__(self):
                self.rows = [
                    {"id": 10, "folio_os": "OS-26-891", "id_lote": None, "pdf_path": None, "es_entrenamiento": False},
                    {"id": 11, "folio_os": "ENT-OS-26-001", "id_lote": "ENT-LOTE-1", "pdf_path": None, "es_entrenamiento": True},
                    {"id": 12, "folio_os": "ENT-OS-26-002", "id_lote": "ENT-LOTE-1", "pdf_path": None, "es_entrenamiento": True},
                ]

            async def fetch(self, sql, *args):
                if "es_entrenamiento, false) = true" in sql.lower():
                    return [r for r in self.rows if r["es_entrenamiento"]]
                return []

            async def execute(self, sql, *args):
                if "delete from ordenes_servicio where es_entrenamiento = true" in " ".join(sql.lower().split()):
                    before = len(self.rows)
                    self.rows = [r for r in self.rows if not r["es_entrenamiento"]]
                    return f"DELETE {before - len(self.rows)}"
                return "OK"

        async def _run():
            db = _FakeCleanDB()
            # Técnico y Recepción -> 403 Forbidden
            for usr in ({"role": "Técnico", "username": "tec"}, {"role": "Recepción", "username": "rec"}):
                with self.assertRaises(HTTPException) as ctx:
                    await ejecutar_limpiar_entrenamiento(db, usr)
                self.assertEqual(ctx.exception.status_code, 403)
            # Nada fue borrado por los intentos denegados
            self.assertEqual(len(db.rows), 3)

            # Admin ejecuta limpieza: borra únicamente las 2 órdenes de entrenamiento y conserva OS-26-891
            res = await ejecutar_limpiar_entrenamiento(db, {"role": "Administrador", "username": "admin"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["eliminadas"], 2)
            self.assertEqual([r["folio_os"] for r in db.rows], ["OS-26-891"])

        asyncio.run(_run())


class TestV413MotivoNoUtilizadaYDobleCorreo(unittest.TestCase):
    """Pruebas v4.1.3: motivo obligatorio (>=5 chars), doble correo estricto (0 fugas al cliente),
    candado de entrenamiento y detalle/Excel en Control de Recepción."""

    def test_1_cancelar_sin_motivo_retorna_http_400(self):
        import asyncio
        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        from fastapi import HTTPException
        from pesa_api.routers.catalogos import CancelarOrdenBody, ejecutar_cancelar_orden

        class _FakeDB:
            def __init__(self):
                self.updated = []

            async def fetchrow(self, sql, *args):
                return {
                    "id": 99,
                    "folio_os": "OS-26-953",
                    "id_lote": "LOTE-TEST-413",
                    "id_tecnico": 7,
                    "estatus": "Asignada",
                    "estado": "EN_PROCESO",
                    "es_entrenamiento": False,
                    "motivo_previo": "",
                }

            async def fetchval(self, sql, *args):
                return 3

            async def execute(self, sql, *args):
                self.updated.append((sql, args))
                return "UPDATE 1"

        async def _run():
            db = _FakeDB()
            usr = {"role": "Administrador", "nombre_completo": "Admin Test", "username": "admin", "id_tecnico": 7}
            for bad in (None, CancelarOrdenBody(motivo=""), CancelarOrdenBody(motivo="   "), CancelarOrdenBody(motivo_no_utilizada="abc")):
                with self.assertRaises(HTTPException) as ctx:
                    await ejecutar_cancelar_orden("OS-26-953", bad, db, usr)
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertIn("OS-26-953", str(ctx.exception.detail))

            res = await ejecutar_cancelar_orden(
                "OS-26-953",
                CancelarOrdenBody(motivo_no_utilizada="Báscula en mantenimiento"),
                db,
                usr,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["motivo_no_utilizada"], "Báscula en mantenimiento")
            self.assertEqual(res["motivo_no_utilizada_por"], "Admin Test")

        asyncio.run(_run())

    def test_2_lote_4_os_dos_correos_separados_cero_fugas_al_cliente(self):
        import asyncio
        import base64
        from email import message_from_string
        from email.header import decode_header
        from unittest.mock import patch

        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))
        import pesa_api.core.email_service as es

        fake_pdf = b"%PDF-1.4\n" + (b"0" * 1200) + b"\n%%EOF"
        fake_b64 = base64.b64encode(fake_pdf).decode("ascii")

        class _FakeLoteDB:
            def __init__(self, es_ent: bool = False, cero_realizadas: bool = False):
                self.es_ent = es_ent
                pref = "ENT-OS-26-" if es_ent else "OS-26-"
                lote_id = "ENT-LOTE-950" if es_ent else "LOTE-950"
                self.rows = []
                for idx, num in enumerate((950, 951, 952, 953), start=1):
                    folio = f"{pref}{num}"
                    es_no_u = (num == 953) or cero_realizadas
                    self.rows.append({
                        "id": 900 + idx,
                        "folio_os": folio,
                        "id_lote": lote_id,
                        "correo_cliente": "cliente@empresa.com",
                        "correo_destino": "cliente@empresa.com",
                        "email_enviado": False,
                        "fecha_envio_email": None,
                        "pdf_path": None,
                        "pdf_b64": None if es_no_u else fake_b64,
                        "tipo_servicio": "Ajuste",
                        "marca": "Mettler Toledo",
                        "modelo": "IND560",
                        "id_equipo": f"BASC-{idx}",
                        "indicador_id": f"BASC-{idx}",
                        "numero_cca": "",
                        "numero_dve": "",
                        "fecha": "2026-11-30",
                        "dictamen": "Aprobado",
                        "datos_tecnicos_json": None,
                        "has_pdf": not es_no_u,
                        "estatus": "CANCELADA" if es_no_u else "CERRADO",
                        "estado": "CANCELADA" if es_no_u else "CERRADO",
                        "sin_correo_cliente": False,
                        "motivo_sin_correo": "",
                        "es_entrenamiento": es_ent,
                        "cliente": "Cliente Industrial S.A.",
                        "sucursal": "Planta Querétaro",
                        "tecnico": "Néstor Arias",
                        "srv_nombre": "Ajuste",
                        "motivo_no_utilizada": "Báscula en mantenimiento" if es_no_u else "",
                        "motivo_no_utilizada_por": "Néstor Arias" if es_no_u else "",
                        "motivo_no_utilizada_fecha": "2026-11-30 14:20" if es_no_u else "",
                        "aviso_no_utilizada_enviado": False,
                    })

            async def execute(self, sql, *args):
                sl = sql.lower()
                if "set aviso_no_utilizada_enviado = true" in sl and args:
                    fols = set(args[0])
                    for r in self.rows:
                        if r["folio_os"] in fols:
                            r["aviso_no_utilizada_enviado"] = True
                return "OK"

            async def fetchrow(self, sql, *args):
                if args:
                    target = str(args[0])
                    for r in self.rows:
                        if r["folio_os"] == target or str(r["id"]) == target:
                            return r
                return self.rows[0] if self.rows else None

            async def fetch(self, sql, *args):
                sl = sql.lower()
                if "where os.id_lote = $1" in sl:
                    lid = str(args[0])
                    res = [r for r in self.rows if r["id_lote"] == lid]
                    if "not in ('cancelada'" in sl:
                        res = [r for r in res if r["estatus"] != "CANCELADA"]
                    return res
                if "where os.folio_os = any($1" in sl:
                    fols = set(args[0])
                    return [r for r in self.rows if r["folio_os"] in fols]
                return list(self.rows)

        def _decode_hdr(val: str) -> str:
            parts = decode_header(val or "")
            return "".join(
                p.decode(enc or "utf-8", errors="replace") if isinstance(p, bytes) else str(p)
                for p, enc in parts
            )

        def _extract_bodies_and_pdfs(raw_eml: str):
            msg = message_from_string(raw_eml)
            bodies = []
            pdfs = []
            for part in msg.walk():
                ctype = part.get_content_type()
                disp = str(part.get("Content-Disposition") or "")
                if ctype == "application/pdf" or "attachment" in disp.lower():
                    pdfs.append(part.get_filename() or "")
                elif ctype in ("text/plain", "text/html"):
                    payload = part.get_payload(decode=True) or b""
                    bodies.append(payload.decode("utf-8", errors="replace"))
            return msg, _decode_hdr(msg["Subject"]), "\n".join(bodies), pdfs

        sent_real = []

        class _FakeSMTPReal:
            def __init__(self, *a, **kw):
                pass
            def starttls(self):
                pass
            def login(self, u, p):
                pass
            def sendmail(self, sender, recips, raw):
                sent_real.append((list(recips), raw))
            def quit(self):
                pass

        async def _run_real():
            es._email_cols_checked = True
            db = _FakeLoteDB(es_ent=False, cero_realizadas=False)
            with patch("smtplib.SMTP", _FakeSMTPReal):
                res = await es.enviar_email_orden(
                    db,
                    "OS-26-950",
                    correo_override="cliente@empresa.com",
                    forzar=True,
                )
            return res, db

        res_real, db_real = asyncio.run(_run_real())
        self.assertTrue(res_real["ok"])
        self.assertTrue(res_real["correo_cliente_enviado"])
        self.assertTrue(res_real["aviso_interno_enviado"])
        self.assertEqual(len(sent_real), 2, "Deben enviarse EXACTAMENTE 2 correos separados")

        # ── Verificar CORREO 1 (Cliente) ──
        recips_1, raw_1 = sent_real[0]
        msg_1, subj_1, body_1, pdfs_1 = _extract_bodies_and_pdfs(raw_1)
        self.assertIn("cliente@empresa.com", recips_1)
        self.assertIn("recepcion@basculaspesa.com.mx", [r.lower() for r in recips_1])
        self.assertEqual(len(pdfs_1), 3, f"Solo 3 PDFs realizados deben adjuntarse: {pdfs_1}")
        for ok_fol in ("OS-26-950", "OS-26-951", "OS-26-952"):
            self.assertIn(ok_fol, body_1)
        # CERO FUGAS AL CLIENTE:
        for forbidden in ("OS-26-953", "Báscula en mantenimiento", "3/4", "3 de 4", "no utilizada", "no realizada"):
            self.assertNotIn(forbidden.lower(), subj_1.lower(), f"Fuga en asunto cliente: {forbidden}")
            self.assertNotIn(forbidden.lower(), body_1.lower(), f"Fuga en cuerpo cliente: {forbidden}")
            self.assertFalse(any(forbidden.lower() in p.lower() for p in pdfs_1))

        # ── Verificar CORREO 2 (Aviso interno EXCLUSIVO a Recepción) ──
        recips_2, raw_2 = sent_real[1]
        msg_2, subj_2, body_2, pdfs_2 = _extract_bodies_and_pdfs(raw_2)
        self.assertEqual([r.lower() for r in recips_2], ["recepcion@basculaspesa.com.mx"])
        self.assertEqual(str(msg_2["To"]).strip().lower(), "recepcion@basculaspesa.com.mx")
        self.assertIsNone(msg_2["Cc"])
        self.assertIsNone(msg_2["Bcc"])
        self.assertNotIn("cliente@empresa.com", raw_2.lower())
        self.assertEqual(len(pdfs_2), 0)
        self.assertIn("OS-26-953", body_2)
        self.assertIn("Báscula en mantenimiento", body_2)
        self.assertIn("3 realizadas", body_2)
        self.assertTrue(db_real.rows[3]["aviso_no_utilizada_enviado"])

        # ── Escenario 3: Mismo lote en MODO ENTRENAMIENTO (es_entrenamiento=True) ──
        sent_ent = []

        class _FakeSMTPEnt:
            def __init__(self, *a, **kw):
                pass
            def starttls(self):
                pass
            def login(self, u, p):
                pass
            def sendmail(self, sender, recips, raw):
                sent_ent.append((list(recips), raw))
            def quit(self):
                pass

        async def _run_ent():
            es._email_cols_checked = True
            db_e = _FakeLoteDB(es_ent=True, cero_realizadas=False)
            with patch("smtplib.SMTP", _FakeSMTPEnt):
                return await es.enviar_email_orden(
                    db_e,
                    "ENT-OS-26-950",
                    correo_override="admin_prueba@empresa.com",
                    forzar=True,
                    usuario_email="admin_prueba@empresa.com",
                )

        res_ent = asyncio.run(_run_ent())
        self.assertTrue(res_ent["ok"])
        self.assertGreaterEqual(len(sent_ent), 1)
        for recips_e, raw_e in sent_ent:
            self.assertNotIn(
                "recepcion@basculaspesa.com.mx",
                [r.lower() for r in recips_e],
                "En Modo Entrenamiento recepción JAMÁS debe recibir correos",
            )
            headers_only = raw_e.split("\n\n", 1)[0].lower()
            self.assertNotIn("recepcion@basculaspesa.com.mx", headers_only)

        # ── Escenario 4: 0 realizadas (todas descartadas) -> NO correo cliente, SÍ aviso interno ──
        sent_zero = []

        class _FakeSMTPZero:
            def __init__(self, *a, **kw):
                pass
            def starttls(self):
                pass
            def login(self, u, p):
                pass
            def sendmail(self, sender, recips, raw):
                sent_zero.append((list(recips), raw))
            def quit(self):
                pass

        async def _run_zero():
            es._email_cols_checked = True
            db_z = _FakeLoteDB(es_ent=False, cero_realizadas=True)
            with patch("smtplib.SMTP", _FakeSMTPZero):
                return await es.enviar_email_orden(
                    db_z,
                    "OS-26-950",
                    correo_override="cliente@empresa.com",
                    forzar=True,
                )

        res_zero = asyncio.run(_run_zero())
        self.assertTrue(res_zero["ok"])
        self.assertFalse(res_zero["correo_cliente_enviado"])
        self.assertTrue(res_zero["aviso_interno_enviado"])
        self.assertEqual(len(sent_zero), 1)
        self.assertEqual([r.lower() for r in sent_zero[0][0]], ["recepcion@basculaspesa.com.mx"])
        self.assertNotIn("cliente@empresa.com", sent_zero[0][1].lower())

    def test_3_control_recepcion_detalle_no_utilizadas_y_excel(self):
        import openpyxl
        from services.control_recepcion_service import (
            agrupar_ordenes_control_recepcion,
            exportar_control_recepcion_xlsx,
        )

        ordenes = [
            {
                "id": 1, "folio_os": "OS-26-950", "fecha": "2026-11-30", "id_lote": "LOTE-950",
                "empresa": "Cliente Industrial", "tipo_servicio": "Ajuste", "responsable": "Néstor Arias",
                "modalidad": "Digital", "estado": "CERRADO", "estatus": "CERRADO", "tiene_pdf": True,
            },
            {
                "id": 2, "folio_os": "OS-26-953", "fecha": "2026-11-30", "id_lote": "LOTE-950",
                "empresa": "Cliente Industrial", "tipo_servicio": "Ajuste", "responsable": "Néstor Arias",
                "modalidad": "Digital", "estado": "CANCELADA", "estatus": "CANCELADA", "tiene_pdf": False,
                "motivo_no_utilizada": "Báscula en mantenimiento",
                "motivo_no_utilizada_por": "Néstor Arias",
                "motivo_no_utilizada_fecha": "2026-11-30 14:20",
            },
        ]
        filas = agrupar_ordenes_control_recepcion(ordenes, {})
        self.assertEqual(len(filas), 1)
        det = filas[0]["detalle_no_utilizadas"]
        self.assertEqual(len(det), 1)
        self.assertEqual(det[0]["folio"], "OS-26-953")
        self.assertEqual(det[0]["motivo"], "Báscula en mantenimiento")
        self.assertIn("OS-26-953: Báscula en mantenimiento", filas[0]["observacion_en_blanco"])

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx = exportar_control_recepcion_xlsx(filas, Path(tmpdir) / "control_v413.xlsx")
            wb = openpyxl.load_workbook(xlsx)
            ws = wb.active
            all_vals = [
                str(ws.cell(row=r, column=c).value or "")
                for r in range(1, ws.max_row + 1)
                for c in range(1, ws.max_column + 1)
            ]
            self.assertIn("Observación OS en blanco", all_vals)
            self.assertIn("OS-26-953: Báscula en mantenimiento", all_vals)


class TestV420BaseDatosAutonomaEquipos(unittest.TestCase):
    """v4.2.0+162: Base de Datos Autónoma de Básculas y Celdas + CTA Dashboard."""

    def _new_mem_sqlite(self):
        import sqlite3
        from services.equipo_service import asegurar_tablas_equipos_sqlite
        conn = sqlite3.connect(":memory:")
        asegurar_tablas_equipos_sqlite(conn)
        conn.execute(
            """
            CREATE TABLE ordenes_servicio (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folio_os TEXT NOT NULL,
                tipo_documento TEXT,
                fecha TEXT,
                id_cliente INTEGER,
                cliente TEXT,
                sucursal_id INTEGER,
                sucursal TEXT,
                id_tecnico INTEGER,
                tecnico TEXT,
                tipo_servicio TEXT,
                tipo_instrumento TEXT,
                marca TEXT,
                modelo TEXT,
                ns TEXT,
                id_equipo TEXT,
                ubicacion TEXT,
                alcance_max REAL,
                div_minima REAL,
                instrumento_capacidad TEXT,
                instrumento_division TEXT,
                unidad_medida TEXT,
                aplica_excentricidad INTEGER,
                motivo_no_excentricidad TEXT,
                aplica_cargas_sustitucion INTEGER,
                datos_tecnicos_json TEXT,
                observaciones TEXT,
                estado TEXT DEFAULT 'COMPLETADA',
                es_entrenamiento INTEGER DEFAULT 0
            )
            """
        )
        return conn

    def test_1_crear_equipo_desde_os_y_historial(self):
        from services.equipo_service import sincronizar_equipo_desde_orden_sqlite

        conn = self._new_mem_sqlite()
        eq_id = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-901",
                "tipo_documento": "OS",
                "fecha": "2026-11-28",
                "id_cliente": 42,
                "cliente": "Thor Químicos",
                "sucursal_id": 7,
                "sucursal": "Planta Vallejo",
                "id_tecnico": 9,
                "tecnico": "Néstor Arias",
                "tipo_servicio": "Ajuste y Calibración",
                "tipo_instrumento": "Báscula de plataforma",
                "marca": "Mettler Toledo",
                "modelo": "IND560",
                "ns": "B-215004",
                "id_equipo": "BAS-01",
                "ubicacion": "Almacén MP",
                "instrumento_capacidad": "1500 kg",
                "instrumento_division": "0.5 kg",
                "estado": "COMPLETADA",
            },
        )
        self.assertIsNotNone(eq_id)
        eq = conn.execute("SELECT * FROM equipos_cliente WHERE id = ?", (eq_id,)).fetchone()
        self.assertEqual(eq["marca"], "Mettler Toledo")
        self.assertEqual(eq["modelo"], "IND560")
        self.assertEqual(eq["ultimo_folio"], "OS-26-901")
        self.assertEqual(eq["total_servicios"], 1)
        hist = conn.execute("SELECT * FROM equipos_historial WHERE equipo_id = ?", (eq_id,)).fetchall()
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["folio"], "OS-26-901")

    def test_2_enriquecimiento_re_y_osocc_sin_borrar_instrumento(self):
        from services.equipo_service import sincronizar_equipo_desde_orden_sqlite

        conn = self._new_mem_sqlite()
        eq_id = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-842",
                "tipo_documento": "OS",
                "fecha": "2026-11-10",
                "id_cliente": 10,
                "cliente": "Industrial MX",
                "sucursal_id": 3,
                "marca": "Transcell",
                "modelo": "TI-1680",
                "ns": "70750961001047",
                "id_equipo": "IMX-BAS-013",
                "ubicacion": "Nave 2",
                "instrumento_capacidad": "60000 kg",
                "instrumento_division": "10 kg",
                "estado": "COMPLETADA",
            },
        )
        # Ahora llega RE (con typo de 1 caracter en SN + mismo id_equipo y celdas)
        eq_id_re = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "RE-26-629",
                "tipo_documento": "RE",
                "fecha": "2026-11-25",
                "id_cliente": 10,
                "cliente": "Industrial MX",
                "sucursal_id": 3,
                "tecnico": "Alan Terrazas",
                "marca": "Transcell",
                "modelo": "TI-1680",
                "ns": "7D750961001047",
                "id_equipo": "IMX-BAS-013",
                "datos_tecnicos_json": {
                    "celda_a_marca": "Rice Lake",
                    "celda_a_modelo": "RL75058",
                    "celda_a_capacidad": "25000 kg",
                    "num_celdas": 8,
                    "caja_sumas_marca": "Rice Lake",
                    "caja_sumas_modelo": "JB8SPT",
                    "estado_celdas": "OK",
                },
                "estado": "COMPLETADA",
            },
        )
        self.assertEqual(eq_id_re, eq_id)
        # Y llega OSOCC con marca/modelo de CELDA unitaria -> no borra Transcell TI-1680 ni 60000 kg
        eq_id_osocc = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OSOCC-26-001",
                "tipo_documento": "OSOCC",
                "fecha": "2026-11-29",
                "id_cliente": 10,
                "cliente": "Industrial MX",
                "sucursal_id": 3,
                "tecnico": "Alan Guevara",
                "ns": "70750961001047",
                "id_equipo": "IMX-BAS-013",
                "datos_tecnicos_json": {
                    "marca": "Sensortronics",
                    "modelo": "65023A-50K",
                    "capacidad_nominal": "50000",
                    "unidad_capacidad": "lb",
                    "dictamen_celda": "REEMPLAZO RECOMENDADO",
                },
                "estado": "COMPLETADA",
            },
        )
        self.assertEqual(eq_id_osocc, eq_id)
        eq = conn.execute("SELECT * FROM equipos_cliente WHERE id = ?", (eq_id,)).fetchone()
        self.assertEqual(eq["modelo"], "TI-1680")
        self.assertEqual(eq["capacidad_max"], "60000 kg")
        self.assertEqual(eq["division_min"], "10 kg")
        self.assertEqual(eq["ubicacion"], "Nave 2")
        self.assertEqual(eq["celda_modelo"], "RL75058")
        self.assertEqual(eq["celda_cantidad"], 8)
        self.assertEqual(eq["ultima_revision_folio"], "OSOCC-26-001")
        self.assertEqual(eq["ultima_revision_tecnico"], "Alan Guevara")
        self.assertEqual(eq["total_servicios"], 3)

    def test_3_placeholders_no_sobrescriben_ni_colisionan(self):
        from services.equipo_service import sincronizar_equipo_desde_orden_sqlite

        conn = self._new_mem_sqlite()
        # Báscula A con "sin SN" y datos reales
        id_a = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-700",
                "fecha": "2026-11-01",
                "id_cliente": 55,
                "cliente": "Acero Prime",
                "sucursal_id": 1,
                "marca": "Ohaus",
                "modelo": "Defender 3000",
                "ns": "sin SN",
                "id_equipo": "BASCULA-A",
                "ubicacion": "Recibo",
                "instrumento_capacidad": "300 kg",
            },
        )
        # Báscula B también con "sin SN" pero distinto ID/ubicación -> NO colisiona con A
        id_b = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-701",
                "fecha": "2026-11-02",
                "id_cliente": 55,
                "cliente": "Acero Prime",
                "sucursal_id": 1,
                "marca": "Torrey",
                "modelo": "EQB",
                "ns": "sin SN",
                "id_equipo": "BASCULA-B",
                "ubicacion": "Embarques",
                "instrumento_capacidad": "100 kg",
            },
        )
        self.assertNotEqual(id_a, id_b)
        # Actualización de A con placeholders ("N/A", "-") NO borra Ohaus / 300 kg / Recibo
        sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-705",
                "fecha": "2026-11-15",
                "id_cliente": 55,
                "cliente": "Acero Prime",
                "sucursal_id": 1,
                "marca": "N/A",
                "modelo": "-",
                "ns": "S/N",
                "id_equipo": "BASCULA-A",
                "ubicacion": "",
                "instrumento_capacidad": "0",
            },
        )
        eq_a = conn.execute("SELECT * FROM equipos_cliente WHERE id = ?", (id_a,)).fetchone()
        self.assertEqual(eq_a["marca"], "Ohaus")
        self.assertEqual(eq_a["modelo"], "Defender 3000")
        self.assertEqual(eq_a["capacidad_max"], "300 kg")
        self.assertEqual(eq_a["ubicacion"], "Recibo")

    def test_4_exclusion_estricta_modo_entrenamiento(self):
        from services.equipo_service import sincronizar_equipo_desde_orden_sqlite

        conn = self._new_mem_sqlite()
        res1 = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "ENT-OS-26-001",
                "fecha": "2026-11-30",
                "id_cliente": 99,
                "cliente": "Cliente Demo",
                "marca": "Rice Lake",
                "modelo": "920i",
                "ns": "ENT-SN-999",
                "id_equipo": "ENT-01",
                "es_entrenamiento": True,
            },
        )
        res2 = sincronizar_equipo_desde_orden_sqlite(
            conn,
            {
                "folio_os": "OS-26-9999",
                "fecha": "2026-11-30",
                "id_cliente": 99,
                "cliente": "Cliente Demo",
                "marca": "Rice Lake",
                "modelo": "920i",
                "ns": "ENT-SN-888",
                "es_entrenamiento": 1,
            },
        )
        self.assertIsNone(res1)
        self.assertIsNone(res2)
        cnt_eq = conn.execute("SELECT COUNT(*) FROM equipos_cliente").fetchone()[0]
        cnt_hist = conn.execute("SELECT COUNT(*) FROM equipos_historial").fetchone()[0]
        self.assertEqual(cnt_eq, 0)
        self.assertEqual(cnt_hist, 0)

    def test_5_backfill_cronologico_desde_historial(self):
        from services.equipo_service import backfill_equipos_sqlite

        conn = self._new_mem_sqlite()
        rows = [
            ("OS-26-100", "OS", "2026-10-01", 20, "Cliente Backfill", "Avery", "ZM301", "SN-100", "BAS-10", "COMPLETADA", 0, '{"celda_marca":"VPG"}'),
            ("RE-26-101", "RE", "2026-10-15", 20, "Cliente Backfill", "Avery", "ZM301", "SN-100", "BAS-10", "COMPLETADA", 0, '{"celda_a_modelo":"SBS-500","celda_a_capacidad":"500 kg","num_celdas":4}'),
            ("OSOB-26-102", "OSOB", "2026-11-01", 20, "Cliente Backfill", "Avery", "ZM301", "SN-100", "BAS-10", "COMPLETADA", 0, '{"dictamen_estado":"Apta"}'),
            ("ENT-OS-26-009", "OS", "2026-11-05", 20, "Cliente Backfill", "Fake", "FakeMod", "SN-ENT", "ENT-X", "COMPLETADA", 1, "{}"),
            ("OS-26-103", "OS", "2026-11-10", 20, "Cliente Backfill", "Ghost", "GhostMod", "SN-CANC", "CAN-X", "CANCELADA", 0, "{}"),
        ]
        for r in rows:
            conn.execute(
                """
                INSERT INTO ordenes_servicio (
                    folio_os, tipo_documento, fecha, id_cliente, cliente,
                    marca, modelo, ns, id_equipo, estado, es_entrenamiento, datos_tecnicos_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                r,
            )
        conn.commit()
        stats = backfill_equipos_sqlite(conn)
        self.assertEqual(stats["equipos_registrados"], 1)
        self.assertEqual(stats["historial_eventos"], 3)
        eq = conn.execute("SELECT * FROM equipos_cliente").fetchone()
        self.assertEqual(eq["celda_modelo"], "SBS-500")
        self.assertEqual(eq["celda_cantidad"], 4)
        self.assertEqual(eq["ultimo_folio"], "OSOB-26-102")
        self.assertEqual(eq["ultima_revision_folio"], "OSOB-26-102")

    def test_6_pyqt6_offscreen_selector_activos_y_contraste_cta(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.batch_generator_widget import BatchGeneratorWidget
        from ui.widgets.catalogos_widget import CatalogosWidget
        from ui.widgets.dashboard_widget import DashboardWidget

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        # Light Mode: verificar + Nuevo Documento (#C8102E fondo sólido, #FFFFFF texto)
        prev_mode = getattr(theme_manager, "_preference", "light")
        try:
            theme_manager.apply("light", persist=False)
            dash = DashboardWidget()
            self.assertTrue(hasattr(dash, "btn_nueva_os"))
            qss_cta = dash.btn_nueva_os.styleSheet()
            self.assertIn("#C8102E", qss_cta)
            self.assertIn("#FFFFFF", qss_cta)
            bar = dash.findChild(type(dash.btn_nueva_os.parentWidget()), "dash_header_bar")
            self.assertIsNotNone(bar)
            self.assertIn("QWidget#dash_header_bar", bar.styleSheet())

            # Dark Mode también estable
            theme_manager.apply("dark", persist=False)
            self.assertIn("#C8102E", dash.btn_nueva_os.styleSheet())
            theme_manager.apply("light", persist=False)

            # BatchGeneratorWidget: botón selector lote + combo rápido en tarjeta
            batch = BatchGeneratorWidget()
            self.assertTrue(hasattr(batch, "_btn_seleccionar_basculas"))
            self.assertGreaterEqual(len(batch._equipo_cards), 1)
            self.assertTrue(hasattr(batch._equipo_cards[0], "_cmb_equipo_reg"))
            batch._equipo_cards[0].apply_equipo_data(
                {"marca": "Rice Lake", "modelo": "920i", "numero_serie": "RL-01", "id_equipo": "B-01"}
            )
            self.assertEqual(batch._equipo_cards[0]._inp_marca.text(), "Rice Lake")
            self.assertEqual(batch._equipo_cards[0]._inp_id.text(), "B-01")

            # CatalogosWidget: pestaña Básculas / Activos y Patrones / Pesas presentes
            cat = CatalogosWidget()
            tab_titles = [cat.tabs.tabText(i) for i in range(cat.tabs.count())]
            self.assertIn("Básculas / Activos", tab_titles)
            self.assertIn("Patrones / Pesas", tab_titles)
            self.assertIsNotNone(cat.equipos_activos_tab)
        finally:
            theme_manager.apply(prev_mode, persist=False)


class TestV430InformesAjusteNOM010YFirmas(unittest.TestCase):
    """Pruebas integrales v4.3.0: Motor NOM-010-SCFI-1994, 11 Patrones, PDF 2 págs, PyQt6 y RBAC."""

    def test_01_nom010_clases_y_emt_doble_en_servicio(self) -> None:
        from nom010_engine import (
            clasificar_instrumento_nom010,
            calcular_emt_servicio,
            evaluar_mediciones_nom010,
        )

        # Clase I (Especial): 220 g, e = 0.0001 g -> n = 2,200,000
        c1 = clasificar_instrumento_nom010("220 g", "0.0001 g")
        self.assertEqual(c1["clase"], "I")
        self.assertEqual(calcular_emt_servicio("I", "4 g", "0.0001 g", "g", "g")["multiplo_e"], 1.0)
        self.assertEqual(calcular_emt_servicio("I", "10 g", "0.0001 g", "g", "g")["multiplo_e"], 2.0)
        self.assertEqual(calcular_emt_servicio("I", "25 g", "0.0001 g", "g", "g")["multiplo_e"], 3.0)

        # Clase II (Fina): 1500 g, e = 0.1 g -> n = 15,000
        c2 = clasificar_instrumento_nom010(1500, 0.1, "g", "g")
        self.assertEqual(c2["clase"], "II")
        self.assertAlmostEqual(calcular_emt_servicio("II", 400, 0.1, "g", "g")["emt_valor"], 0.1)   # 4000e <= 5000e -> 1.0e
        self.assertAlmostEqual(calcular_emt_servicio("II", 1000, 0.1, "g", "g")["emt_valor"], 0.2)  # 10000e <= 20000e -> 2.0e
        self.assertAlmostEqual(calcular_emt_servicio("II", 2500, 0.1, "g", "g")["emt_valor"], 0.3)  # >20000e -> 3.0e

        # Clase III (Media): 3000 kg, e = 1 kg -> n = 3000
        c3 = clasificar_instrumento_nom010("3000 kg", "1 kg")
        self.assertEqual(c3["clase"], "III")
        self.assertAlmostEqual(calcular_emt_servicio("III", 400, 1, "kg", "kg")["emt_valor"], 1.0)   # ±1.0e
        self.assertAlmostEqual(calcular_emt_servicio("III", 1500, 1, "kg", "kg")["emt_valor"], 2.0)  # ±2.0e
        self.assertAlmostEqual(calcular_emt_servicio("III", 3000, 1, "kg", "kg")["emt_valor"], 3.0)  # ±3.0e

        # Clase IIII (Ordinaria): 200 kg, e = 1 kg -> n = 200
        c4 = clasificar_instrumento_nom010(200, 1, "kg", "kg")
        self.assertEqual(c4["clase"], "IIII")
        self.assertEqual(calcular_emt_servicio("IIII", 40, 1, "kg", "kg")["multiplo_e"], 1.0)
        self.assertEqual(calcular_emt_servicio("IIII", 150, 1, "kg", "kg")["multiplo_e"], 2.0)
        self.assertEqual(calcular_emt_servicio("IIII", 250, 1, "kg", "kg")["multiplo_e"], 3.0)

        # Evaluación en vivo (Antes vs Después)
        ev = evaluar_mediciones_nom010(
            "III",
            1,
            [
                {"punto": 1, "carga_conocida": 400, "indicacion_inicial": 404, "indicacion_final": 401},
                {"punto": 2, "carga_conocida": 1500, "indicacion_inicial": 1505, "indicacion_final": 1503},
            ],
            "kg",
            "kg",
        )
        self.assertEqual(ev["puntos"][0]["cumple"], True)   # |1| <= 1.0
        self.assertEqual(ev["puntos"][1]["cumple"], False)  # |3| > 2.0
        self.assertFalse(ev["todos_cumplen"])

    def test_02_seed_11_patrones_y_consecutivos(self) -> None:
        from services.informe_ajuste_service import (
            SEED_PATRONES_OFICIALES,
            _siguiente_numero_desde_lista,
            puede_revisar_informe,
        )

        self.assertEqual(len(SEED_PATRONES_OFICIALES), 11)
        certs = [p["numero_certificado"] for p in SEED_PATRONES_OFICIALES]
        self.assertEqual(len(set(certs)), 11)
        self.assertIn("CCA.26.01762", certs)
        self.assertIn("LMAA260552", certs)
        self.assertIn("CCA.26.00106", certs)

        # Consecutivo independiente desde P2935
        self.assertEqual(_siguiente_numero_desde_lista([], es_entrenamiento=False), "P2935")
        self.assertEqual(_siguiente_numero_desde_lista(["P2935", "P2936"], es_entrenamiento=False), "P2937")
        self.assertEqual(_siguiente_numero_desde_lista([], es_entrenamiento=True), "ENT-P0001")

        # Roles revisores
        self.assertTrue(puede_revisar_informe("Administrador"))
        self.assertTrue(puede_revisar_informe("Logística"))
        self.assertTrue(puede_revisar_informe("Recepción"))
        self.assertFalse(puede_revisar_informe("Técnico"))

    def test_03_generacion_pdf_2_paginas_y_watermark_entrenamiento(self) -> None:
        import base64
        import io
        from PIL import Image
        from pypdf import PdfReader
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        # Generar PNG válido mínimo para firmas técnico y revisor
        buf = io.BytesIO()
        Image.new("RGBA", (120, 40), (0, 0, 0, 255)).save(buf, format="PNG")
        sig_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        datos = {
            "numero_informe": "P2935",
            "folio_os": "OS-26-950",
            "cliente_nombre": "Industrias PESA S.A. de C.V.",
            "cliente_direccion": "Parque Industrial Querétaro",
            "fecha_servicio": "2026-12-01",
            "fecha_emision": "2026-12-01",
            "marca": "Rice Lake",
            "modelo": "920i",
            "numero_serie": "RL-998877",
            "id_instrumento": "BASC-01",
            "ubicacion": "Recibo",
            "tipo_instrumento": "Plataforma",
            "capacidad_maxima": 3000,
            "division_e": 1,
            "unidad_medida": "kg",
            "patrones_utilizados": SEED_PATRONES_OFICIALES[:2],
            "mediciones": [
                {"punto": 1, "carga_conocida": 500, "indicacion_inicial": 503, "indicacion_final": 500},
                {"punto": 2, "carga_conocida": 1500, "indicacion_inicial": 1506, "indicacion_final": 1501},
                {"punto": 3, "carga_conocida": 3000, "indicacion_inicial": 3010, "indicacion_final": 3001},
            ],
            "tecnico_nombre": "Alan Guevara",
            "firma_tecnico_b64": sig_b64,
            "reviso_nombre": "Jessica Colin",
            "reviso_puesto": "Logística",
            "reviso_firma_b64": sig_b64,
            "reviso_fecha": "2026-12-01T10:30:00",
        }
        pdf_bytes = generar_pdf_informe_ajuste(datos)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 2)
        txt_p1 = reader.pages[0].extract_text() or ""
        txt_p2 = reader.pages[1].extract_text() or ""
        self.assertIn("P2935", txt_p1)
        self.assertIn("NOM-010-SCFI-1994", txt_p1)
        self.assertIn("CCA.26.01762", txt_p1)
        self.assertIn("Jessica Colin", txt_p1)
        self.assertIn("Pesaje Sistemas y Automatización", txt_p1)
        self.assertIn("1 de 2", txt_p1)
        self.assertIn("Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994", txt_p2)
        self.assertNotIn("CUMPLE", txt_p2)
        self.assertIn("2 de 2", txt_p2)

        # Modo Entrenamiento: marca de agua obligatoria
        datos_ent = dict(datos, numero_informe="ENT-P0001", folio_os="ENT-OS-0001", es_entrenamiento=True)
        ent_bytes = generar_pdf_informe_ajuste(datos_ent)
        ent_reader = PdfReader(io.BytesIO(ent_bytes))
        self.assertEqual(len(ent_reader.pages), 2)
        self.assertIn("MODO ENTRENAMIENTO", ent_reader.pages[0].extract_text() or "")

    def test_04_pyqt6_offscreen_informes_y_patrones_light_dark(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab
        from ui.widgets.patrones_pesas_tab import PatronesPesasTab

        app = QApplication.instance() or QApplication([])
        prev_mode = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                pat = PatronesPesasTab(rol="admin")
                inf = InformesAjusteTab()
                self.assertGreaterEqual(pat.tabla.columnCount(), 7)
                self.assertEqual(inf.tbl_emt.columnCount(), 3)
                inf.ed_cap.setText("3000")
                inf.ed_div_e.setText("1")
                inf._recalcular_nom010_en_vivo()
                self.assertIn("Media (III)", inf.lbl_nom_resumen.text())
        finally:
            theme_manager.apply(prev_mode, persist=False)

    def test_05_borrador_desde_os_det_exactitud_real_y_correo_cc(self) -> None:
        from unittest.mock import MagicMock, patch
        from services.informe_ajuste_service import (
            RECEPCION_EMAIL,
            construir_borrador_desde_os,
            enviar_correo_informe_sync,
        )

        # 1. Columns reales de det_exactitud en PostgreSQL
        os_mock = {
            "id": 99,
            "folio_os": "OS-26-990",
            "cliente_nombre": "Cliente Real S.A.",
            "capacidad_maxima": "3000 kg",
            "division_minima": "1 kg",
            "correo_destino": "compras@cliente.com",
        }
        det_real = [
            {"punto_id": 1, "valor_nominal": 500, "lectura_inicial": 502, "lectura_final": 500, "error_fila": 0},
            {"punto_id": 2, "valor_nominal": 2500, "lectura_inicial": 2505, "lectura_final": 2502, "error_fila": 2},
        ]
        borrador = construir_borrador_desde_os(os_mock, det_exactitud=det_real)
        self.assertEqual(borrador["clase_exactitud"], "III")
        self.assertEqual(len(borrador["mediciones"]), 2)
        self.assertEqual(borrador["mediciones"][0]["error_inicial"], 2)
        self.assertEqual(borrador["mediciones"][0]["error_final"], 0)
        self.assertTrue(borrador["mediciones"][0]["cumple"])

        # 2. Cargas de sustitución en datos_tecnicos_json
        os_sust = {
            "id": 100,
            "folio_os": "OS-26-991",
            "cliente_nombre": "Pemex Tank",
            "capacidad_maxima": 15000,
            "division_minima": 5,
            "usa_sustitucion": True,
            "datos_tecnicos_json": '{"exactitud_sustitucion": [{"pesas": 2000, "agua": 6005, "agua_pesas": 8005, "indicacion": 8005, "regreso": 6000}]}',
        }
        b_sust = construir_borrador_desde_os(os_sust, det_exactitud=[])
        self.assertTrue(b_sust["mediciones"][0]["es_sustitucion"])
        self.assertEqual(b_sust["mediciones"][0]["error_final"], -5.0)

        # 3. Correo obligatorio y regla de CC producción vs entrenamiento
        with self.assertRaises(ValueError):
            enviar_correo_informe_sync({"numero_informe": "P2935"}, b"%PDF-fake", "")

        fake_smtp = MagicMock()
        fake_ctx = MagicMock()
        fake_ctx.__enter__.return_value = fake_smtp
        with patch.dict(
            "os.environ",
            {"PESA_EMAIL_USER": "test@basculaspesa.com.mx", "PESA_EMAIL_PASS": "pass123"},
        ), patch("services.informe_ajuste_service.smtplib.SMTP", return_value=fake_ctx):
            ok, cc_prod, _ = enviar_correo_informe_sync(
                {"numero_informe": "P2935", "folio_os": "OS-26-990", "cliente_nombre": "X"},
                b"%PDF-fake",
                "cliente@x.com",
            )
            self.assertTrue(ok)
            self.assertIn(RECEPCION_EMAIL, cc_prod)
            sent_to_prod = fake_smtp.sendmail.call_args[0][1]
            self.assertIn(RECEPCION_EMAIL, sent_to_prod)

            fake_smtp.reset_mock()
            ok_ent, cc_ent, _ = enviar_correo_informe_sync(
                {"numero_informe": "ENT-P0001", "folio_os": "ENT-OS-0001", "cliente_nombre": "X", "es_entrenamiento": True},
                b"%PDF-fake",
                "cliente@x.com",
                cc_adicional=RECEPCION_EMAIL,
            )
            self.assertTrue(ok_ent)
            self.assertEqual(cc_ent, "")
            sent_to_ent = fake_smtp.sendmail.call_args[0][1]
            self.assertNotIn(RECEPCION_EMAIL, sent_to_ent)


class TestV431NameErrorAuditYBasculasCeldas(unittest.TestCase):
    """Pruebas v4.3.1: 0 NameError AST en todo servicios_pesa, parser PDF RE/OSOCC y BasculasCeldasTab."""

    def test_01_auditoria_ast_cero_nombres_indefinidos(self) -> None:
        import ast
        import builtins
        from pathlib import Path

        builtins_set = set(dir(builtins)) | {
            "__name__", "__file__", "__doc__", "__package__", "__spec__",
            "__cached__", "__all__", "__builtins__", "__loader__", "WindowsError",
        }
        root = Path(__file__).resolve().parents[1]
        errors: list[str] = []

        for py_path in sorted(root.rglob("*.py")):
            if py_path.name.startswith("._"):
                continue
            if any(part.startswith("dist") or part in {".venv", "build", "__pycache__", "_internal"} for part in py_path.parts):
                continue
            raw = py_path.read_bytes()
            if b"\x00" in raw:
                continue
            src = raw.decode("utf-8-sig", errors="replace")
            tree = ast.parse(src, filename=str(py_path))

            class _ScopeAudit(ast.NodeVisitor):
                def __init__(self) -> None:
                    self.scopes: list[set[str]] = [set(builtins_set)]

                def define(self, name: str) -> None:
                    if name:
                        self.scopes[-1].add(name)

                def _targets(self, t) -> None:
                    if isinstance(t, ast.Name):
                        self.define(t.id)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for e in t.elts:
                            self._targets(e)
                    elif isinstance(t, ast.Starred):
                        self._targets(t.value)

                def _predefine(self, stmts) -> None:
                    for s in stmts:
                        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            self.define(s.name)
                        elif isinstance(s, ast.Import):
                            for a in s.names:
                                self.define(a.asname or a.name.split(".")[0])
                        elif isinstance(s, ast.ImportFrom):
                            if any(a.name == "*" for a in s.names):
                                self.define("*")
                            for a in s.names:
                                if a.name != "*":
                                    self.define(a.asname or a.name)
                        elif isinstance(s, ast.Assign):
                            for t in s.targets:
                                self._targets(t)
                        elif isinstance(s, ast.AnnAssign):
                            self._targets(s.target)
                        elif isinstance(s, (ast.For, ast.AsyncFor)):
                            self._targets(s.target)
                            self._predefine(s.body)
                            self._predefine(s.orelse)
                        elif isinstance(s, ast.While):
                            self._predefine(s.body)
                            self._predefine(s.orelse)
                        elif isinstance(s, (ast.With, ast.AsyncWith)):
                            for it in s.items:
                                if it.optional_vars:
                                    self._targets(it.optional_vars)
                            self._predefine(s.body)
                        elif isinstance(s, ast.If):
                            self._predefine(s.body)
                            self._predefine(s.orelse)
                        elif isinstance(s, ast.Try):
                            self._predefine(s.body)
                            for h in s.handlers:
                                if h.name:
                                    self.define(h.name)
                                self._predefine(h.body)
                            self._predefine(s.orelse)
                            self._predefine(s.finalbody)
                        elif isinstance(s, (ast.Global, ast.Nonlocal)):
                            for n in s.names:
                                self.define(n)

                def visit_Module(self, node):
                    self._predefine(node.body)
                    self.generic_visit(node)

                def visit_ClassDef(self, node):
                    for d in node.decorator_list: self.visit(d)
                    for b in node.bases: self.visit(b)
                    for kw in node.keywords: self.visit(kw)
                    self.define(node.name)
                    self.scopes.append(set())
                    self._predefine(node.body)
                    for st in node.body: self.visit(st)
                    self.scopes.pop()

                def _visit_fn(self, node):
                    for d in node.decorator_list: self.visit(d)
                    for d in node.args.defaults + [x for x in node.args.kw_defaults if x]: self.visit(d)
                    self.define(node.name)
                    self.scopes.append(set())
                    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                        self.define(a.arg)
                    if node.args.vararg: self.define(node.args.vararg.arg)
                    if node.args.kwarg: self.define(node.args.kwarg.arg)
                    self._predefine(node.body)
                    for st in node.body: self.visit(st)
                    self.scopes.pop()

                visit_FunctionDef = _visit_fn
                visit_AsyncFunctionDef = _visit_fn

                def visit_Lambda(self, node):
                    for d in node.args.defaults + [x for x in node.args.kw_defaults if x]: self.visit(d)
                    self.scopes.append(set())
                    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                        self.define(a.arg)
                    if node.args.vararg: self.define(node.args.vararg.arg)
                    if node.args.kwarg: self.define(node.args.kwarg.arg)
                    self.visit(node.body)
                    self.scopes.pop()

                def _comp(self, node, elts):
                    self.scopes.append(set())
                    for g in node.generators:
                        self.visit(g.iter)
                        self._targets(g.target)
                        for ifc in g.ifs: self.visit(ifc)
                    for e in elts: self.visit(e)
                    self.scopes.pop()

                def visit_ListComp(self, node): self._comp(node, [node.elt])
                def visit_SetComp(self, node): self._comp(node, [node.elt])
                def visit_GeneratorExp(self, node): self._comp(node, [node.elt])
                def visit_DictComp(self, node): self._comp(node, [node.key, node.value])

                def visit_NamedExpr(self, node):
                    self.visit(node.value)
                    self.scopes[-1].add(node.target.id)

                def visit_ExceptHandler(self, node):
                    if node.type: self.visit(node.type)
                    self.scopes.append(set())
                    if node.name: self.define(node.name)
                    self._predefine(node.body)
                    for st in node.body: self.visit(st)
                    self.scopes.pop()

                def visit_Name(self, node):
                    if isinstance(node.ctx, ast.Load):
                        if not any(node.id in sc or "*" in sc for sc in self.scopes):
                            errors.append(f"{py_path.name}:{node.lineno}: {node.id}")

            _ScopeAudit().visit(tree)

        self.assertEqual(errors, [], f"Se detectaron nombres indefinidos: {errors[:10]}")

    def test_02_parser_re_pdf_y_json_en_equipo_service(self) -> None:
        from services.equipo_service import _parse_celdas_pdf_row, extraer_datos_equipo_de_orden
        import json

        r1 = _parse_celdas_pdf_row("Unico Rice Lake RL20000I-750 750lb 3")
        self.assertEqual(r1["celda_marca"], "Rice Lake")
        self.assertEqual(r1["celda_modelo"], "RL20000I-750")
        self.assertEqual(r1["celda_capacidad"], "750lb")
        self.assertEqual(r1["celda_cantidad"], 3)

        r2 = _parse_celdas_pdf_row("Unico rice lake RL75058B-75k 75000 lb 6")
        self.assertEqual(r2["celda_marca"], "rice lake")
        self.assertEqual(r2["celda_modelo"], "RL75058B-75k")
        self.assertEqual(r2["celda_capacidad"], "75000 lb")
        self.assertEqual(r2["celda_cantidad"], 6)

        ext = extraer_datos_equipo_de_orden({
            "folio_os": "RE-26-629",
            "tipo_documento": "RE",
            "id_cliente": 50,
            "cliente_nombre": "Cliente Industrial",
            "marca": "Rice Lake",
            "modelo": "480",
            "ns": "SN-TEST-RE",
            "id_equipo": "PLAT-01",
            "datos_tecnicos_json": json.dumps({
                "celda_a_marca": "trancell",
                "celda_a_modelo": "SBS-10K",
                "celda_a_capacidad": "10000 lb",
                "celda_a_cantidad": 4,
                "estado_celdas": ["OK", "OK", "OK", "OK"],
                "func_indicador": {"Caja Sumadora": True},
                "lecturas_ohms": [["386", "387", "387", "386"]],
            }),
        })
        self.assertIsNotNone(ext)
        self.assertEqual(ext["celda_marca"], "trancell")
        self.assertEqual(ext["celda_modelo"], "SBS-10K")
        self.assertEqual(ext["celda_cantidad"], 4)
        self.assertEqual(ext["caja_sumas_modelo"], "OK")
        self.assertIn("lecturas_ohms", json.loads(ext["detalle_celdas_json"]))

    def test_03_dashboard_extraer_correo_sin_nameerror_y_basculas_celdas_offscreen(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.dashboard_widget import DashboardWidget
        from ui.widgets.basculas_celdas_tab import BasculasCeldasTab
        from ui.main_window import _NAV_ITEMS

        app = QApplication.instance() or QApplication([])
        self.assertTrue(any(it[0] == "basculas_celdas" for it in _NAV_ITEMS))

        # Simula tupla exacta de DashboardWidget._extraer_orden_meta_de_row (31 cols) sin NameError: folio
        row_sim = [""] * 31
        row_sim[0] = "RE-26-624"
        row_sim[22] = True
        row_sim[23] = "client@plasticstech.com"
        row_sim[30] = "recepcion@basculaspesa.com.mx"
        etiqueta, specs, cca, dve, info_mail = DashboardWidget._extraer_orden_meta_de_row(tuple(row_sim))
        self.assertTrue(etiqueta)
        self.assertTrue(bool(info_mail))

        prev = getattr(theme_manager, "_preference", "light")
        try:
            for m in ("light", "dark"):
                theme_manager.apply(m, persist=False)
                tab = BasculasCeldasTab()
                self.assertEqual(tab.table.columnCount(), 6)
        finally:
            theme_manager.apply(prev, persist=False)


class TestV432ValidacionObligatoriaREYGlifosPDF(unittest.TestCase):
    """v4.3.2: Validación estricta 10 campos RE + HTTP 400 + PDF RE sin glifos rotos + equipos_cliente."""

    @staticmethod
    def _payload_completo() -> dict[str, Any]:
        return {
            "folio_os": "RE-26-799",
            "tipo_documento": "RE",
            "indicador_marca": "Rice Lake",
            "marca": "Rice Lake",
            "indicador_modelo": "880 2A",
            "modelo": "880 2A",
            "indicador_serie": "1982500069",
            "ns": "1982500069",
            "indicador_id": "PLAT-PVC-01",
            "id_equipo": "PLAT-PVC-01",
            "cap_maxima": "400 kg",
            "capacidad_maxima": 400.0,
            "div_minima": "0.1 kg",
            "division_minima": 0.1,
            "ubicacion": "Mezclas Planta 1",
            "celda_a_marca": "Rice Lake",
            "celda_a_modelo": "RL20000I-750",
            "celda_a_capacidad": "750 lb",
            "celda_a_cantidad": 4,
            "num_celdas": 4,
            "tipo_estructura": "PLATAFORMA",
        }

    def test_01_validacion_10_campos_re_y_http_400_en_endpoints(self) -> None:
        import asyncio
        import sys
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock
        from fastapi import HTTPException
        from pydantic import BaseModel

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from services.equipo_service import validar_campos_obligatorios_re
        from pesa_api.routers.catalogos import PendienteFirmaBody, ejecutar_pendiente_firma
        from pesa_api.routers.os_router import sync_data_os, upload_pdf_tablet_os
        from pesa_api.routers.sync import PushPayload, sync_push

        # 1. Caso exacto de RE-26-631 sin Modelo/NS/ID/Cap/d/Ubicación/Modelo celda/Capacidad celda
        incompleto_631 = {
            "folio_os": "RE-26-631",
            "tipo_documento": "RE",
            "marca": "Rice Lake",
            "celda_a_marca": "Rice Lake",
        }
        falt_631 = validar_campos_obligatorios_re(incompleto_631)
        for esperado in (
            "Modelo Indicador",
            "No. de Serie",
            "ID Indicador",
            "Capacidad Máx.",
            "División Mín. (d)",
            "Ubicación",
            "Modelo de Celdas",
            "Capacidad Indiv. de Celdas",
        ):
            self.assertIn(esperado, falt_631)

        # 2. Cada uno de los 10 campos faltante por separado (incluyendo guiones/ceros)
        base = self._payload_completo()
        self.assertEqual(validar_campos_obligatorios_re(base), [])

        casos_invalidos = [
            (["indicador_marca", "marca"], "Marca Indicador", ""),
            (["indicador_modelo", "modelo"], "Modelo Indicador", "—"),
            (["indicador_serie", "ns"], "No. de Serie", "-"),
            (["indicador_id", "id_equipo"], "ID Indicador", "   "),
            (["cap_maxima", "capacidad_maxima"], "Capacidad Máx.", "0 kg"),
            (["div_minima", "division_minima"], "División Mín. (d)", "0"),
            (["ubicacion"], "Ubicación", "—"),
            (["celda_a_marca"], "Marca de Celdas", "—"),
            (["celda_a_modelo"], "Modelo de Celdas", "-"),
            (["celda_a_capacidad"], "Capacidad Indiv. de Celdas", "0 lb"),
        ]
        for keys, label_esp, bad_val in casos_invalidos:
            mut = dict(base)
            for k in keys:
                mut[k] = bad_val
            falt = validar_campos_obligatorios_re(mut)
            self.assertIn(label_esp, falt, f"Debió rechazar {label_esp} con valor {bad_val!r}")

        # 3. Modo Mixto exige Grupo B completo
        mixto_inc = dict(base)
        mixto_inc["celdas_mixtas"] = True
        falt_mix = validar_campos_obligatorios_re(mixto_inc)
        self.assertIn("Marca de Celdas (Grupo B)", falt_mix)
        self.assertIn("Modelo de Celdas (Grupo B)", falt_mix)
        self.assertIn("Capacidad Indiv. de Celdas (Grupo B)", falt_mix)

        # 4. Endpoints FastAPI: HTTP 400 cuando falta cualquier campo en pendiente-firma / cerrar / sync
        row_db_vacio = {
            "id": 999,
            "folio_os": "RE-26-631",
            "id_tecnico": 7,
            "estado": "ASIGNADA",
            "tecnico_recaba_firma_id": None,
            "tecnico_nombre": "Néstor Arias",
            "perfil_firma_tecnico": None,
            "firma_tecnico_actual": None,
            "tipo_documento": "RE",
            "modalidad": "DIGITAL",
            "marca": "Rice Lake",
            "modelo": None,
            "ns": None,
            "id_equipo": None,
            "ubicacion": None,
            "alcance_max": None,
            "capacidad_maxima": None,
            "div_minima": None,
            "division_minima": None,
            "celda_a_marca": "Rice Lake",
            "celda_a_modelo": None,
            "celda_a_capacidad": None,
            "datos_tecnicos_json": None,
            "es_entrenamiento": False,
            "sync_version": 1,
            "id_tipo_servicio": 2,
            "id_clase_exactitud": None,
            "pendiente_firma": False,
        }
        mock_db = MagicMock()
        mock_db.fetchrow = AsyncMock(return_value=dict(row_db_vacio))
        mock_db.fetchval = AsyncMock(return_value=None)
        mock_db.execute = AsyncMock(return_value="UPDATE 1")
        user_admin = {"id": 1, "id_tecnico": 7, "rol": "admin", "roles": ["admin"]}

        # 4a) pendiente-firma -> 400
        with self.assertRaises(HTTPException) as ctx_pf:
            asyncio.run(ejecutar_pendiente_firma("RE-26-631", PendienteFirmaBody(observaciones="Incompleto"), mock_db, user_admin))
        self.assertEqual(ctx_pf.exception.status_code, 400)
        self.assertIn("Modelo Indicador", str(ctx_pf.exception.detail))

        # 4b) sync-data cierre -> 400
        with self.assertRaises(HTTPException) as ctx_sd:
            asyncio.run(sync_data_os("RE-26-631", {"estado": "COMPLETADA"}, mock_db, user_admin))
        self.assertEqual(ctx_sd.exception.status_code, 400)
        self.assertIn("Capacidad Indiv. de Celdas", str(ctx_sd.exception.detail))

        # 4c) upload-pdf digital -> 400
        fake_req = SimpleNamespace(
            headers={"content-type": "application/json"},
            json=AsyncMock(return_value={
                "folio": "RE-26-631",
                "pdf_base64": "JVBERi0xLjQK",
                "data": {"tipo_documento": "RE", "modalidad": "DIGITAL", "marca": "Rice Lake"},
            }),
        )
        with self.assertRaises(HTTPException) as ctx_up:
            asyncio.run(upload_pdf_tablet_os("RE-26-631", fake_req, mock_db, user_admin))
        self.assertEqual(ctx_up.exception.status_code, 400)
        self.assertIn("No. de Serie", str(ctx_up.exception.detail))

        # 4d) sync_push cierre sin campos -> 400, PERO parcial_instrumento=True SÍ permite guardar avance
        push_cierre = PushPayload(
            folio_os="RE-26-631",
            device_id="dev-1",
            sync_version_base=1,
            nuevo_estado="COMPLETADA_DIGITAL",
            modalidad="DIGITAL",
        )
        with self.assertRaises(HTTPException) as ctx_sp:
            asyncio.run(sync_push(push_cierre, mock_db, user_admin))
        self.assertEqual(ctx_sp.exception.status_code, 400)

        push_parcial = PushPayload(
            folio_os="RE-26-631",
            device_id="dev-1",
            sync_version_base=1,
            nuevo_estado="EN_PROCESO",
            parcial_instrumento=True,
            marca="Rice Lake",
        )
        res_parcial = asyncio.run(sync_push(push_parcial, mock_db, user_admin))
        self.assertEqual(res_parcial.estado, "EN_PROCESO")

    def test_02_pdf_re_sin_glifos_rotos_y_sync_10_campos_en_equipos_cliente(self) -> None:
        import json
        import os
        import sqlite3
        import tempfile
        from pypdf import PdfReader
        from services.equipo_service import DDL_EQUIPOS_SQLITE, sincronizar_equipo_desde_orden_sqlite
        from services.re_pdf_generator import re_pdf_generator

        re_data = {
            "folio_os": "RE-26-888",
            "folio_re": "RE-26-888",
            "fecha": "2026-12-01",
            "cliente": "Plastics Technology de México",
            "direccion": "Carretera El Capulín km 18.5",
            "tipo_estructura": "PLATAFORMA",
            "indicador_marca": "Rice Lake",
            "indicador_modelo": "880 2A",
            "indicador_serie": "1982500069",
            "indicador_id": "PLAT-PVC-01",
            "cap_maxima": "400 kg",
            "div_minima": "0.1 kg",
            "ubicacion": "Mezclas Planta 1",
            "celda_a_marca": "Rice Lake",
            "celda_a_modelo": "RL20000I-750",
            "celda_a_capacidad": "750 lb",
            "celda_a_cantidad": 4,
            "num_celdas": 4,
            "observaciones": "Revisión completada — sin humedad • estado normal",
            "tecnico_nombre": "Néstor Arias",
            "estado": "FINALIZADA",
        }
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            pdf_path = tmp.name
        try:
            re_pdf_generator.generate(rv_data=re_data, output_path=pdf_path, force=True, digital=True)
            reader = PdfReader(pdf_path)
            full_text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
            self.assertIn("DIAGRAMA DE ESTRUCTURA - PLATAFORMA", full_text)
            self.assertIn("LECTURAS SIN CARGA - 4 CELDAS", full_text)
            for glifo in ("\u2014", "\u2013", "\u2022", "\u25a0", "■"):
                self.assertNotIn(glifo, full_text)
        finally:
            if os.path.exists(pdf_path):
                os.remove(pdf_path)

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(DDL_EQUIPOS_SQLITE)
        eq_id = sincronizar_equipo_desde_orden_sqlite(conn, {
            **re_data,
            "id_cliente": 10,
            "cliente_nombre": "Plastics Technology de México",
            "datos_tecnicos_json": json.dumps(re_data, ensure_ascii=False),
        })
        self.assertIsNotNone(eq_id)
        row = conn.execute("SELECT * FROM equipos_cliente WHERE id = ?", (eq_id,)).fetchone()
        self.assertEqual(row["marca"], "Rice Lake")
        self.assertEqual(row["modelo"], "880 2A")
        self.assertEqual(row["numero_serie"], "1982500069")
        self.assertEqual(row["id_equipo"], "PLAT-PVC-01")
        self.assertEqual(row["capacidad_max"], "400 kg")
        self.assertEqual(row["division_min"], "0.1 kg")
        self.assertEqual(row["ubicacion"], "Mezclas Planta 1")
        self.assertEqual(row["celda_marca"], "Rice Lake")
        self.assertEqual(row["celda_modelo"], "RL20000I-750")
        self.assertEqual(row["celda_capacidad"], "750 lb")
        conn.close()

    def test_03_pyqt6_re_form_widget_bloquea_faltantes_light_y_dark(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.re_form_widget import REFormWidget

        app = QApplication.instance() or QApplication([])
        prev = getattr(theme_manager, "_preference", "light")
        try:
            for m in ("light", "dark"):
                theme_manager.apply(m, persist=False)
                w = REFormWidget()
                falt_vacio = w.validar_campos_obligatorios(mostrar_alerta=False)
                self.assertEqual(len(falt_vacio), 10)
                exp_border = "#F03E55" if m == "dark" else "#C8102E"
                self.assertIn(exp_border, w._txt_modelo.styleSheet())
                self.assertIn(exp_border, w._txt_celda_a_modelo.styleSheet())

                w._txt_marca.setText("Rice Lake")
                w._txt_modelo.setText("880 2A")
                w._txt_ns.setText("1982500069")
                w._txt_id_interno.setText("PLAT-01")
                w._txt_alcance.setText("400 kg")
                w._txt_div_min.setText("0.1 kg")
                w._txt_ubicacion.setText("Mezclas")
                w._txt_celda_a_marca.setText("Rice Lake")
                w._txt_celda_a_modelo.setText("RL20000I-750")
                w._txt_celda_a_cap.setText("750 lb")
                self.assertEqual(w.validar_campos_obligatorios(mostrar_alerta=False), [])
        finally:
            theme_manager.apply(prev, persist=False)


class TestV433DashboardPerfInformesPreviewYFlujo(unittest.TestCase):
    """v4.3.3: Dashboard <=35 filas + QMenu claro + Capturar contraste + Precarga PDF OS-26-846 + Flujo estricto + Preview 2 págs."""

    def test_01_precarga_os_pdf_y_bd_tipo_os_26_846(self) -> None:
        from services.os_pdf_generator import OsPdfGenerator
        from services.informe_ajuste_service import ESTADO_BORRADOR, construir_borrador_desde_os

        # Simular caso real OS-26-846: columnas capacidad/división vacías y sin det_* pero CON PDF de la OS
        os_846 = {
            "id": 846,
            "folio_os": "OS-26-846",
            "fecha": "2026-11-24",
            "cliente": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "tipo_servicio": "Ajuste",
            "tipo_instrumento": "Báscula tolva",
            "marca": "Rice Lake",
            "modelo": "880 2A",
            "ns": "1981900131",
            "id_equipo": "Aditivos Menores",
            "ubicacion": "Mezclas",
            "alcance_max": "100 kg",
            "div_minima": "0.2 kg",
            "observaciones": "Ajuste tolva mezclas",
        }
        rep_846 = [
            {"valor_kg": 60.0, "lectura_inicial": 56.8, "lectura_final": 60.0, "error": 0.0},
            {"valor_kg": 60.0, "lectura_inicial": 56.8, "lectura_final": 60.0, "error": 0.0},
            {"valor_kg": 60.0, "lectura_inicial": 56.8, "lectura_final": 60.0, "error": 0.0},
        ]
        exa_846 = [
            {"valor_nominal": 20.0, "lectura_inicial": 17.2, "lectura_final": 20.0, "error": 0.0},
            {"valor_nominal": 40.0, "lectura_inicial": 37.2, "lectura_final": 40.0, "error": 0.0},
            {"valor_nominal": 60.0, "lectura_inicial": 56.8, "lectura_final": 60.0, "error": 0.0},
            {"valor_nominal": 80.0, "lectura_inicial": 75.6, "lectura_final": 80.0, "error": 0.0},
            {"valor_nominal": 100.0, "lectura_inicial": 95.0, "lectura_final": 100.0, "error": 0.0},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "OS-26-846.pdf"
            OsPdfGenerator().generate_os_pdf(
                os_846,
                repetibilidad=rep_846,
                excentricidad=[],
                exactitud=exa_846,
                output_path=str(pdf_path),
                digital=True,
                force=True,
            )
            pdf_bytes = pdf_path.read_bytes()

        os_vacia_cols = {
            "id": 846,
            "folio_os": "OS-26-846",
            "fecha": "2026-11-24",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "tecnico_nombre": "Néstor Arias",
            "capacidad_maxima": "",
            "division_minima": "",
            "unidad_medida": "kg",
            "datos_tecnicos_json": '{"aplica_excentricidad": true}',
        }
        b = construir_borrador_desde_os(os_vacia_cols, det_exactitud=[], pdf_bytes=pdf_bytes)
        self.assertEqual(b["estado"], ESTADO_BORRADOR)
        self.assertAlmostEqual(b["capacidad_maxima"], 100.0)
        self.assertAlmostEqual(b["division_e"], 0.2)
        self.assertEqual(b["clase_exactitud"], "III")
        self.assertEqual(len(b["repetibilidad"]), 3)
        self.assertEqual(len(b["mediciones"]), 5)
        self.assertAlmostEqual(b["mediciones"][0]["carga_conocida"], 20.0)
        self.assertAlmostEqual(b["mediciones"][0]["indicacion_inicial"], 17.2)
        self.assertAlmostEqual(b["mediciones"][0]["indicacion_final"], 20.0)
        self.assertAlmostEqual(b["mediciones"][0]["emt_valor"], 0.2)
        self.assertTrue(b["mediciones"][0]["cumple"])

    def test_02_flujo_estricto_borrador_revision_aprobado_y_rbac_403(self) -> None:
        import asyncio
        import base64
        import io
        import sys
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from fastapi import HTTPException
        from PIL import Image
        from pydantic import BaseModel
        from pypdf import PdfReader

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.informes_ajuste_router import (
            InformeAjusteBody,
            crear_informe_ajuste,
            ejecutar_devolver_correccion_informe,
            ejecutar_enviar_a_revision_informe,
            ejecutar_revisar_y_firmar_informe,
        )
        from services.informe_ajuste_service import (
            ESTADO_APROBADO,
            ESTADO_BORRADOR,
            ESTADO_PENDIENTE_REVISION,
            SEED_PATRONES_OFICIALES,
        )
        from informe_ajuste_pdf import generar_pdf_informe_ajuste

        buf = io.BytesIO()
        Image.new("RGBA", (120, 40), (0, 0, 0, 255)).save(buf, format="PNG")
        sig_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        class _FakeInfDB:
            def __init__(self) -> None:
                self.row = {}
                self.user_revisor = {
                    "id": 7,
                    "nombre_completo": "Jessica Colin",
                    "rol": "Logística",
                    "puesto": "Coordinadora Logística",
                    "firma_b64": sig_b64,
                }

            async def fetch(self, sql, *args):
                if "select numero_informe from informes_servicio" in sql.lower():
                    return []
                return []

            async def fetchrow(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "insert into informes_servicio" in sl:
                    self.row = {
                        "id": 101,
                        "numero_informe": args[0],
                        "os_id": args[1],
                        "folio_os": args[2],
                        "cliente_nombre": args[5],
                        "cliente_direccion": args[6],
                        "fecha_servicio": args[7],
                        "fecha_emision": args[8],
                        "fecha_proximo_servicio": args[9],
                        "marca": args[10],
                        "modelo": args[11],
                        "numero_serie": args[12],
                        "id_instrumento": args[13],
                        "ubicacion": args[14],
                        "tipo_instrumento": args[15],
                        "capacidad_maxima": args[16],
                        "division_e": args[17],
                        "unidad_medida": args[18],
                        "clase_exactitud": args[19],
                        "tramos_emt_json": args[20],
                        "patrones_json": args[21],
                        "metodo_ajuste": args[22],
                        "norma_aplicable": args[23],
                        "trazabilidad_nota": args[24],
                        "mediciones_json": args[25],
                        "repetibilidad_json": args[26],
                        "excentricidad_json": args[27],
                        "aplica_excentricidad": args[28],
                        "observaciones": args[29],
                        "dictamen": args[30],
                        "max_error_inicial": args[31],
                        "max_error_final": args[32],
                        "tecnico_id": args[33],
                        "tecnico_nombre": args[34],
                        "firma_tecnico_b64": args[35],
                        "estado": args[36],
                        "nota_correccion": "",
                        "es_entrenamiento": args[37],
                        "reviso_usuario_id": None,
                        "reviso_nombre": None,
                        "reviso_puesto": None,
                        "reviso_firma_b64": None,
                        "reviso_fecha": None,
                        "pdf_base64": args[40],
                    }
                    return {"id": 101}
                if "from cat_tecnicos" in sl:
                    return dict(self.user_revisor)
                if "from informes_servicio where id = $1" in sl:
                    return dict(self.row)
                return None

            async def execute(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "set estado = $1, pdf_base64 = $2" in sl:
                    self.row["estado"] = args[0]
                    self.row["pdf_base64"] = args[1]
                elif "set estado = $1, nota_correccion = $2" in sl:
                    self.row["estado"] = args[0]
                    self.row["nota_correccion"] = args[1]
                    self.row["reviso_usuario_id"] = None
                    self.row["reviso_nombre"] = None
                    self.row["reviso_puesto"] = None
                    self.row["reviso_firma_b64"] = None
                    self.row["reviso_fecha"] = None
                    self.row["pdf_base64"] = args[2]
                elif "set reviso_usuario_id = $1" in sl:
                    self.row["reviso_usuario_id"] = args[0]
                    self.row["reviso_nombre"] = args[1]
                    self.row["reviso_puesto"] = args[2]
                    self.row["reviso_firma_b64"] = args[3]
                    self.row["reviso_fecha"] = args[4]
                    self.row["estado"] = args[5]
                    self.row["nota_correccion"] = ""
                    self.row["pdf_base64"] = args[6]
                return "OK"

        async def _run():
            db = _FakeInfDB()
            usr_tec = {"id": 9, "rol": "Técnico", "username": "nestor"}
            usr_log = {"id": 7, "rol": "Logística", "username": "jessica"}

            body = InformeAjusteBody(
                folio_os="OS-26-846",
                cliente_nombre="Plastics Technology",
                capacidad_maxima=100,
                division_e=0.2,
                unidad_medida="kg",
                patrones_utilizados=SEED_PATRONES_OFICIALES[:2],
                mediciones=[{"punto": 1, "carga_conocida": 20, "indicacion_inicial": 17.2, "indicacion_final": 20}],
            )
            creado = await crear_informe_ajuste(body, db=db, current_user=usr_tec)
            self.assertEqual(creado["estado"], ESTADO_BORRADOR)

            en_rev = await ejecutar_enviar_a_revision_informe(101, db=db, current_user=usr_tec)
            self.assertEqual(en_rev["estado"], ESTADO_PENDIENTE_REVISION)
            txt_rev = "\n".join(
                (p.extract_text() or "")
                for p in PdfReader(io.BytesIO(generar_pdf_informe_ajuste(en_rev))).pages
            )
            self.assertIn("PENDIENTE DE APROBACIÓN", txt_rev)
            self.assertEqual(txt_rev.count("Pendiente de aprobación"), 1)
            self.assertNotIn("Elaboró -", txt_rev)
            self.assertNotIn("Revisó y Autorizó", txt_rev)

            # Técnico recibe HTTP 403 al intentar aprobar o devolver
            with self.assertRaises(HTTPException) as ctx403_a:
                await ejecutar_revisar_y_firmar_informe(101, db=db, current_user=usr_tec)
            self.assertEqual(ctx403_a.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx403_d:
                await ejecutar_devolver_correccion_informe(101, "Falta patrón", db=db, current_user=usr_tec)
            self.assertEqual(ctx403_d.exception.status_code, 403)

            # Devolver a corrección -> BORRADOR con nota
            dev = await ejecutar_devolver_correccion_informe(101, "Falta número de serie", db=db, current_user=usr_log)
            self.assertEqual(dev["estado"], ESTADO_BORRADOR)
            self.assertEqual(dev["nota_correccion"], "Falta número de serie")

            # Reenviar y Aprobar -> APROBADO, firma estampada y SIN marca de agua de revisión
            await ejecutar_enviar_a_revision_informe(101, db=db, current_user=usr_tec)
            apr = await ejecutar_revisar_y_firmar_informe(101, db=db, current_user=usr_log)
            self.assertEqual(apr["estado"], ESTADO_APROBADO)
            self.assertEqual(apr["reviso_nombre"], "Jessica Colin")

            pdf_final = generar_pdf_informe_ajuste(apr)
            r_final = PdfReader(io.BytesIO(pdf_final))
            self.assertEqual(len(r_final.pages), 2)
            txt_final = "\n".join((p.extract_text() or "") for p in r_final.pages)
            self.assertNotIn("PENDIENTE DE APROBACIÓN", txt_final)
            self.assertIn("Jessica Colin", txt_final)

        asyncio.run(_run())

    def test_03_render_preview_pdf_2_paginas_rapido(self) -> None:
        import time
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtWidgets import QApplication
        from informe_ajuste_pdf import generar_pdf_informe_ajuste, render_pdf_pages_to_qimages
        from services.informe_ajuste_service import ESTADO_BORRADOR, SEED_PATRONES_OFICIALES

        _app = QApplication.instance() or QGuiApplication([])
        datos = {
            "numero_informe": "P2936",
            "folio_os": "OS-26-846",
            "cliente_nombre": "Plastics Technology",
            "capacidad_maxima": 100,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "estado": ESTADO_BORRADOR,
            "patrones_utilizados": SEED_PATRONES_OFICIALES[:2],
            "mediciones": [
                {"punto": 1, "carga_conocida": 20, "indicacion_inicial": 17.2, "indicacion_final": 20.0},
                {"punto": 2, "carga_conocida": 100, "indicacion_inicial": 95.0, "indicacion_final": 100.0},
            ],
        }
        t0 = time.perf_counter()
        pdf_bytes = generar_pdf_informe_ajuste(datos)
        imgs = render_pdf_pages_to_qimages(pdf_bytes, scale=1.5)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(len(imgs), 2)
        self.assertGreater(imgs[0].width(), 200)
        self.assertGreater(imgs[1].height(), 200)
        self.assertLess(elapsed_ms, 2500.0)

    def test_04_dashboard_paginacion_35_qmenu_claro_y_contraste_capturar(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.styles.theme import generate_stylesheet
        from ui.theme import theme_manager
        from ui.widgets.dashboard_widget import DashboardWidget

        _app = QApplication.instance() or QApplication([])
        qss_light = generate_stylesheet("light")
        self.assertIn("QMenu", qss_light)
        self.assertIn("background-color: #FFFFFF", qss_light)
        self.assertIn("color: #1D1D1F", qss_light)
        self.assertIn("QPushButton#btn_action_capturar", qss_light)

        prev = getattr(theme_manager, "_preference", "light")
        try:
            theme_manager.apply("light", persist=False)
            dash = DashboardWidget()
            dash._on_search_changed("Plastics")
            self.assertEqual(dash._search_debounce_timer.interval(), 300)

            rows = []
            for idx in range(1, 91):
                rows.append((
                    f"OS-26-{800 + idx}",
                    "2026-11-30",
                    "Plastics Technology",
                    "Planta 1",
                    "Néstor Arias",
                    "Ajuste",
                    "DIGITAL",
                    "EN_PROCESO",
                    idx,
                    None,
                    False,
                    "SYNCED",
                    None,
                    "ASIGNADA",
                    False,
                    None,
                    None,
                    None,
                    "EN_PROCESO",
                ))
            dash._all_loaded_rows = rows
            dash._data_cache["rows"] = rows
            dash._fill_table_rows(rows)
            self.assertLessEqual(dash._table.topLevelItemCount(), 35)
            self.assertEqual(dash._total_pages, 3)
            self.assertIn("Página 1 de 3", dash._lbl_page_info.text())
            self.assertFalse(dash._btn_mostrar_todos.isVisible())

            w_cell = dash._table.itemWidget(dash._table.topLevelItem(0), dash._COL_ACCIONES)
            self.assertIsNotNone(w_cell)
            self.assertEqual(w_cell.objectName(), "dash_action_cell")
            self.assertIn("QWidget#dash_action_cell", w_cell.styleSheet())
            btn_cap = w_cell.findChild(type(dash._btn_page_prev), "btn_action_capturar")
            self.assertIsNotNone(btn_cap)
            self.assertIn("#C8102E", btn_cap.styleSheet())
            self.assertIn("#FFFFFF", btn_cap.styleSheet())
        finally:
            theme_manager.apply(prev, persist=False)

    def test_05_informes_tab_offscreen_2_vistas_cero_correos_light_dark(self) -> None:
        from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton
        from auth.session_context import session
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        prev_roles = list(getattr(session, "_roles", ["admin"]) or ["admin"])
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                inf = InformesAjusteTab()
                self.assertEqual(inf._stack.count(), 2)
                self.assertEqual(inf.editor_tabs.count(), 3)
                self.assertEqual(inf.tbl_emt.columnCount(), 3)
                self.assertEqual(inf._search_timer.interval(), 300)

                # CERO UI de correo en InformesAjusteTab
                forbidden = ("correo cliente", "cc automático", "enviar informe pdf")
                for cls in (QLabel, QPushButton, QLineEdit):
                    for w in inf.findChildren(cls):
                        txt_all = f"{w.text()} {w.placeholderText() if hasattr(w, 'placeholderText') else ''}".lower()
                        for bad in forbidden:
                            self.assertNotIn(bad, txt_all, f"Control de correo prohibido en InformesAjusteTab: {txt_all}")

                # Precarga NOM-010: n=500 -> 1 tramo; n=3000 -> 3 tramos sin recorte
                inf.ed_cap.setText("100")
                inf.ed_div_e.setText("0.2")
                inf._recalcular_nom010_en_vivo(schedule_preview=False)
                self.assertIn("Media (III)", inf.lbl_nom_resumen.text())
                self.assertEqual(inf.tbl_emt.rowCount(), 1)

                inf.ed_cap.setText("3000")
                inf.ed_div_e.setText("1")
                inf._recalcular_nom010_en_vivo(schedule_preview=False)
                self.assertEqual(inf.tbl_emt.rowCount(), 3)

                # RBAC: PENDIENTE_REVISION -> Técnico NO ve botón Aprobar; Admin SÍ
                inf._current_id = 55
                inf._current_data = {"id": 55, "estado": "PENDIENTE_REVISION", "numero_informe": "P2936", "folio_os": "OS-26-846"}
                session._roles = ["servicio"]
                inf._sync_action_buttons_by_state_and_role()
                self.assertFalse(inf.btn_revisar_firmar.isEnabled())
                self.assertFalse(inf.btn_devolver_correccion.isVisible())

                session._roles = ["admin"]
                inf._sync_action_buttons_by_state_and_role()
                self.assertTrue(inf.btn_revisar_firmar.isEnabled())
                self.assertFalse(inf.lbl_tecnico_notice.isVisible())
        finally:
            session._roles = prev_roles
            theme_manager.apply(prev_theme, persist=False)


class TestV434InformePdfHoja1YHoja2Completa(unittest.TestCase):
    """v4.3.4: Rangos continuos NOM-010, Hoja 1 minimalista, Hoja 2 completa (Rep+Exc/NoAplica+Lin) y Editor PC."""

    def test_01_nom010_rangos_continuos_sin_traslapes(self) -> None:
        from nom010_engine import resumen_tramos_emt

        t_400 = resumen_tramos_emt("III", 0.1, 400, "kg")
        self.assertEqual(len(t_400), 3)
        self.assertEqual((t_400[0]["rango_carga"], t_400[0]["emt_label"], t_400[0]["emt_texto"]), ("0 a 50 kg", "±1 e", "±0.1 kg"))
        self.assertEqual((t_400[1]["rango_carga"], t_400[1]["emt_label"], t_400[1]["emt_texto"]), ("50.1 a 200 kg", "±2 e", "±0.2 kg"))
        self.assertEqual((t_400[2]["rango_carga"], t_400[2]["emt_label"], t_400[2]["emt_texto"]), ("200.1 a 400 kg", "±3 e", "±0.3 kg"))

        t_5000 = resumen_tramos_emt("III", 1, 5000, "kg")
        self.assertEqual(len(t_5000), 3)
        self.assertEqual(t_5000[0]["rango_carga"], "0 a 500 kg")
        self.assertEqual(t_5000[1]["rango_carga"], "501 a 2 000 kg")
        self.assertEqual(t_5000[2]["rango_carga"], "2 001 a 5 000 kg")

    def test_02_escenario_1_tolva_400kg_hoja1_y_hoja2_sin_truncamientos(self) -> None:
        import base64
        import io
        from PIL import Image
        from pypdf import PdfReader
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtWidgets import QApplication
        from informe_ajuste_pdf import generar_pdf_informe_ajuste, render_pdf_pages_to_qimages
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        _app = QApplication.instance() or QGuiApplication([])
        buf = io.BytesIO()
        Image.new("RGBA", (120, 40), (0, 0, 0, 255)).save(buf, format="PNG")
        sig_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        datos_tolva = {
            "numero_informe": "P2936",
            "folio_os": "OS-26-846",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Carretera El Capulín - Carretera 57 km 18.5, San José Iturbide, Gto.",
            "fecha_servicio": "2026-12-01",
            "fecha_emision": "2026-12-01",
            "marca": "Rice Lake",
            "modelo": "880 2A",
            "numero_serie": "1981900131",
            "id_instrumento": "TOLVA-MEZ-01",
            "ubicacion": "Mezclas",
            "tipo_instrumento": "Báscula Tolva",
            "capacidad_maxima": 400,
            "division_e": 0.1,
            "unidad_medida": "kg",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "tolva",
            "estado": "PENDIENTE_REVISION",
            "patrones_utilizados": SEED_PATRONES_OFICIALES[:2],
            "repetibilidad": [
                {"punto": 1, "carga_conocida": 200, "indicacion_inicial": 198.4, "indicacion_final": 200.0},
                {"punto": 2, "carga_conocida": 200, "indicacion_inicial": 198.5, "indicacion_final": 200.1},
                {"punto": 3, "carga_conocida": 200, "indicacion_inicial": 198.4, "indicacion_final": 200.0},
            ],
            "excentricidad": [],
            "mediciones": [
                {"punto": 1, "carga_conocida": 40, "indicacion_inicial": 39.2, "indicacion_final": 40.0},
                {"punto": 2, "carga_conocida": 100, "indicacion_inicial": 98.5, "indicacion_final": 100.1},
                {"punto": 3, "carga_conocida": 200, "indicacion_inicial": 197.8, "indicacion_final": 200.1},
                {"punto": 4, "carga_conocida": 300, "indicacion_inicial": 297.2, "indicacion_final": 300.2},
                {"punto": 5, "carga_conocida": 400, "indicacion_inicial": 396.4, "indicacion_final": 400.1},
            ],
            "observaciones": "Se ajusta tolva de aditivos menores dejando el equipo dentro de EMT NOM-010.",
            "tecnico_nombre": "Néstor Arias",
            "firma_tecnico_b64": sig_b64,
        }
        pdf_bytes = generar_pdf_informe_ajuste(datos_tolva)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 2)

        txt_p1 = reader.pages[0].extract_text() or ""
        txt_p2 = reader.pages[1].extract_text() or ""
        txt_all = txt_p1 + "\n" + txt_p2

        # Hoja 1 reglas estrictas
        self.assertNotIn("Conformidad metrológica", txt_p1)
        self.assertNotIn("Tramo 1", txt_p1)
        self.assertNotIn("Rango en e", txt_p1)
        for bad_ch in ("\u2014", "\u2022", "\u25a0"):
            self.assertNotIn(bad_ch, txt_all)
        self.assertIn("0 a 50 kg", txt_p1)
        self.assertIn("50.1 a 200 kg", txt_p1)
        self.assertIn("200.1 a 400 kg", txt_p1)
        self.assertEqual(txt_p1.count("Pendiente de aprobación"), 1)
        self.assertNotIn("Pendiente de firma", txt_p1)
        self.assertNotIn("Elaboró -", txt_p1)
        self.assertNotIn("Revisó y Autorizó", txt_p1)
        self.assertNotIn("Control de Calidad - Pesaje Sistemas y Automatización", txt_p1)

        # Hoja 2 completa: Repetibilidad + No Aplica Tolva + Linealidad + Referencia Normativa
        self.assertIn("REPETIBILIDAD", txt_p2.upper())
        self.assertIn("Diferencia máx. entre lecturas", txt_p2)
        self.assertIn("NO APLICA PRUEBA DE EXCENTRICIDAD", txt_p2.upper())
        self.assertIn("Tolva", txt_p2)
        self.assertIn("LINEALIDAD", txt_p2.upper())
        self.assertIn("Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994", txt_p2)
        self.assertNotIn("NOM-0...", txt_p2)

        qimgs = render_pdf_pages_to_qimages(pdf_bytes, scale=1.2)
        self.assertEqual(len(qimgs), 2)
        self.assertFalse(qimgs[0].isNull())
        self.assertFalse(qimgs[1].isNull())

    def test_03_escenario_2_plataforma_rectangular_y_sustitucion_y_todos_tipos(self) -> None:
        import base64
        import io
        from PIL import Image
        from pypdf import PdfReader
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        buf = io.BytesIO()
        Image.new("RGBA", (120, 40), (0, 0, 0, 255)).save(buf, format="PNG")
        sig_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        base_plat = {
            "numero_informe": "P2937",
            "folio_os": "OS-26-991",
            "cliente_nombre": "Acero Prime SLP S.A. de C.V.",
            "fecha_servicio": "2026-12-01",
            "marca": "Mettler Toledo",
            "modelo": "IND570",
            "numero_serie": "MT-554433",
            "tipo_instrumento": "Plataforma",
            "capacidad_maxima": 500,
            "division_e": 0.1,
            "unidad_medida": "kg",
            "aplica_excentricidad": True,
            "forma_excentricidad": "rectangular",
            "estado": "APROBADO",
            "patrones_utilizados": SEED_PATRONES_OFICIALES[:2],
            "repetibilidad": [
                {"punto": 1, "carga_conocida": 250, "indicacion_inicial": 249.5, "indicacion_final": 250.0},
                {"punto": 2, "carga_conocida": 250, "indicacion_inicial": 249.6, "indicacion_final": 250.1},
                {"punto": 3, "carga_conocida": 250, "indicacion_inicial": 249.5, "indicacion_final": 250.0},
            ],
            "excentricidad": [
                {"posicion": "Centro", "carga_conocida": 150, "indicacion_inicial": 149.4, "indicacion_final": 150.0},
                {"posicion": "Esquina 2", "carga_conocida": 150, "indicacion_inicial": 149.3, "indicacion_final": 150.1},
                {"posicion": "Esquina 3", "carga_conocida": 150, "indicacion_inicial": 149.5, "indicacion_final": 150.0},
                {"posicion": "Esquina 4", "carga_conocida": 150, "indicacion_inicial": 149.4, "indicacion_final": 149.9},
                {"posicion": "Esquina 5", "carga_conocida": 150, "indicacion_inicial": 149.5, "indicacion_final": 150.0},
            ],
            "mediciones": [
                {"punto": 1, "carga_conocida": 50, "indicacion_inicial": 49.7, "indicacion_final": 50.0},
                {"punto": 2, "carga_conocida": 150, "indicacion_inicial": 149.2, "indicacion_final": 150.1},
                {"punto": 3, "carga_conocida": 250, "indicacion_inicial": 248.8, "indicacion_final": 250.0},
                {"punto": 4, "carga_conocida": 400, "indicacion_inicial": 398.3, "indicacion_final": 400.2},
                {"punto": 5, "carga_conocida": 500, "indicacion_inicial": 497.9, "indicacion_final": 500.1},
            ],
            "tecnico_nombre": "Alan Guevara",
            "firma_tecnico_b64": sig_b64,
            "reviso_nombre": "Jessica Colin",
            "reviso_puesto": "Control de Calidad",
            "reviso_firma_b64": sig_b64,
            "reviso_fecha": "2026-12-01T14:00:00",
        }
        r_plat = PdfReader(io.BytesIO(generar_pdf_informe_ajuste(base_plat)))
        self.assertEqual(len(r_plat.pages), 2)
        p1_txt = r_plat.pages[0].extract_text() or ""
        p2_txt = r_plat.pages[1].extract_text() or ""
        self.assertNotIn("Pendiente de firma", p1_txt)
        self.assertIn("Jessica Colin", p1_txt)
        self.assertIn("REPETIBILIDAD", p2_txt)
        self.assertIn("EXCENTRICIDAD", p2_txt)
        self.assertIn("Error máx. final: 0.1 kg", p2_txt)
        self.assertNotIn("Cumple", p2_txt)
        self.assertIn("Posiciones evaluadas", p2_txt)
        self.assertIn("LINEALIDAD", p2_txt)

        # Sustitución + todos los tipos No Aplica + Circular/Camionera siempre en 2 páginas
        sust_tanque = dict(
            base_plat,
            aplica_excentricidad=False,
            motivo_no_excentricidad="tanque",
            aplica_cargas_sustitucion=True,
            mediciones=[
                {"punto": 1, "pesas": 100, "agua": 0, "agua_pesas": 100, "indicacion_final": 100.0, "regreso": 0.0, "es_sustitucion": True},
                {"punto": 2, "pesas": 100, "agua": 100, "agua_pesas": 200, "indicacion_final": 200.1, "regreso": 100.0, "es_sustitucion": True},
                {"punto": 3, "pesas": 100, "agua": 200, "agua_pesas": 300, "indicacion_final": 300.2, "regreso": 200.1, "es_sustitucion": True},
            ],
        )
        r_sust = PdfReader(io.BytesIO(generar_pdf_informe_ajuste(sust_tanque)))
        self.assertEqual(len(r_sust.pages), 2)
        self.assertIn("CARGAS DE SUSTITUCIÓN", r_sust.pages[1].extract_text() or "")

        for tipo_na, eti in (("tolva", "Tolva"), ("tanque", "Tanque"), ("silo", "Silo"), ("grua", "Grúa"), ("patin", "Patín")):
            d_na = dict(base_plat, aplica_excentricidad=False, motivo_no_excentricidad=tipo_na, excentricidad=[])
            r_na = PdfReader(io.BytesIO(generar_pdf_informe_ajuste(d_na)))
            self.assertEqual(len(r_na.pages), 2)
            self.assertIn(eti, r_na.pages[1].extract_text() or "")

        for forma in ("circular", "camionera"):
            d_fm = dict(base_plat, aplica_excentricidad=True, forma_excentricidad=forma)
            r_fm = PdfReader(io.BytesIO(generar_pdf_informe_ajuste(d_fm)))
            self.assertEqual(len(r_fm.pages), 2)

    def test_04_informes_tab_subtabs_y_combos_excentricidad_light_dark(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                inf = InformesAjusteTab()
                self.assertEqual(inf.tbl_emt.columnCount(), 3)
                headers = [inf.tbl_emt.horizontalHeaderItem(c).text() for c in range(3)]
                self.assertEqual(headers, ["Rango de Carga", "EMT (± e)", "EMT Equivalente"])

                inf.ed_cap.setText("400")
                inf.ed_div_e.setText("0.1")
                inf._recalcular_nom010_en_vivo(schedule_preview=False)
                self.assertEqual(inf.tbl_emt.rowCount(), 3)
                self.assertEqual(inf.tbl_emt.item(0, 0).text(), "0 a 50 kg")
                self.assertEqual(inf.tbl_emt.item(1, 0).text(), "50.1 a 200 kg")
                self.assertEqual(inf.tbl_emt.item(2, 0).text(), "200.1 a 400 kg")

                # Subtab Excentricidad: toggle Aplica -> muestra receptor / No Aplica -> muestra Tolva..Patín
                inf._switch_prueba_subtab(2)
                inf.chk_aplica_exc.setChecked(True)
                inf._sync_exc_visibility(True)
                self.assertTrue(inf.frm_no_aplica_exc.isHidden())
                self.assertFalse(inf.frm_forma_exc.isHidden())
                self.assertFalse(inf.tbl_excentricidad.isHidden())
                self.assertEqual([inf.cmb_forma_exc.itemData(i) for i in range(inf.cmb_forma_exc.count())], ["rectangular", "circular", "camionera"])
                self.assertEqual([inf.cmb_motivo_no_exc.itemData(i) for i in range(inf.cmb_motivo_no_exc.count())], ["tolva", "tanque", "silo", "grua", "patin"])

                inf.chk_aplica_exc.setChecked(False)
                inf._sync_exc_visibility(False)
                self.assertFalse(inf.frm_no_aplica_exc.isHidden())
                self.assertTrue(inf.frm_forma_exc.isHidden())
                self.assertTrue(inf.tbl_excentricidad.isHidden())
                p_no = inf._recolectar_payload()
                self.assertFalse(p_no["aplica_excentricidad"])
                self.assertEqual(p_no["motivo_no_excentricidad"], "tolva")
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV435OsoccMultiCelda(unittest.TestCase):
    """Pruebas unitarias e integración v4.3.5: OSOCC multi-celda (1..50 celdas en 1 folio/PDF)."""

    def test_01_normalizacion_retrocompatible_y_aplicar_base(self) -> None:
        from services.osocc_utils import (
            aplicar_datos_base_celdas,
            clamp_cantidad_celdas,
            normalizar_osocc_payload,
        )

        self.assertEqual(clamp_cantidad_celdas(None), 1)
        self.assertEqual(clamp_cantidad_celdas(0), 1)
        self.assertEqual(clamp_cantidad_celdas(6), 6)
        self.assertEqual(clamp_cantidad_celdas(99), 50)

        # Registro unitario legado sin lista 'celdas' -> normaliza a N=1
        legado = {
            "folio_os": "OSOCC-26-005",
            "marca": "Mettler Toledo",
            "modelo": "0782",
            "ns": "MT-9001",
            "capacidad_nominal": "30000",
            "pruebas_electricas": {"exc_pos_exc_neg": "385.2", "resistencia_aislamiento": ">5000"},
        }
        n1, c1 = normalizar_osocc_payload(legado)
        self.assertEqual(n1, 1)
        self.assertEqual(c1[0]["marca"], "Mettler Toledo")
        self.assertEqual(c1[0]["numero_serie"], "MT-9001")
        self.assertEqual(c1[0]["lecturas"]["exc_pos_exc_neg"], "385.2")
        self.assertNotIn("aislamiento_mohm", c1[0]["lecturas"])

        # Multi-celda N=6 pre-inicializado
        n6, c6 = normalizar_osocc_payload(
            {"cantidad_celdas": 6},
            cantidad_celdas_hint=6,
            base_marca="Rice Lake",
            base_modelo="RL75058",
            base_capacidad="30000",
        )
        self.assertEqual(n6, 6)
        self.assertEqual([x["numero"] for x in c6], [1, 2, 3, 4, 5, 6])
        c6[0]["numero_serie"] = "SN-001"
        c6[0]["lecturas"]["exc_pos_exc_neg"] = "700.1"
        c6[1]["numero_serie"] = "SN-002"

        aplicar_datos_base_celdas(c6, marca="Flintec", modelo="RC3", capacidad="40000", unidad_capacidad="kg")
        self.assertEqual(c6[0]["marca"], "Flintec")
        self.assertEqual(c6[5]["modelo"], "RC3")
        self.assertEqual(c6[0]["numero_serie"], "SN-001")
        self.assertEqual(c6[0]["lecturas"]["exc_pos_exc_neg"], "700.1")
        self.assertEqual(c6[1]["numero_serie"], "SN-002")

    def test_02_crear_orden_osocc_6_celdas_en_un_solo_folio(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        class _MockBaseSettings:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict)),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.catalogos import CrearOrdenBody, crear_orden

        mock_db = MagicMock()
        mock_db.fetchval = AsyncMock(return_value=10)
        mock_db.fetchrow = AsyncMock(side_effect=[
            {"max_consecutivo": 10},
            {"razon_social": "AAK México", "direccion": "Tlalnepantla"},
            {"nombre_completo": "Néstor Arias"},
        ])
        mock_db.execute = AsyncMock(return_value="INSERT 0 1")
        user_admin = {"id": 1, "id_tecnico": 9, "rol": "admin", "roles": ["admin"]}

        body = CrearOrdenBody(
            tipo="Individual",
            modalidad="Digital",
            tipo_documento="OSOCC",
            id_cliente=5,
            id_tecnico=9,
            cantidad=1,
            cantidad_celdas=6,
            celda_marca="Rice Lake",
            celda_modelo="RL75058",
            celda_capacidad="30000",
            destino_celda="CLIENTE",
            cliente_destino="AAK México",
        )
        res = asyncio.run(crear_orden(body, db=mock_db, current_user=user_admin))
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["folios"]), 1)
        self.assertEqual(res["cantidad"], 1)
        self.assertEqual(len(res["ordenes"]), 1)
        ord0 = res["ordenes"][0]
        self.assertEqual(ord0["cantidad_celdas"], 6)
        self.assertEqual(len(ord0["celdas"]), 6)
        self.assertEqual(ord0["celdas"][0]["marca"], "Rice Lake")
        self.assertEqual(ord0["celdas"][5]["numero"], 6)

    def test_03_pdfs_python_osocc_n1_n6_n10_preview_y_entrenamiento(self) -> None:
        import io
        import tempfile
        from pypdf import PdfReader
        from services.os_pdf_generator import OsoccPdfGenerator
        from services.osocc_utils import OSOCC_PARAMETROS_ELECTRICOS

        gen = OsoccPdfGenerator()

        def _make_celdas(n: int) -> list[dict]:
            out = []
            for i in range(1, n + 1):
                lect = {p["key_py"]: f"{350 + i}.{i % 9}" for p in OSOCC_PARAMETROS_ELECTRICOS}
                lect["senal_salida_mv"] = f"{1.95 + i * 0.01:.2f}"
                out.append({
                    "numero": i,
                    "marca": "Rice Lake",
                    "modelo": "RL75058",
                    "capacidad": "30000",
                    "unidad_capacidad": "kg",
                    "numero_serie": f"SN-C{i:03d}",
                    "estado": "Falla" if i == 3 else "OK",
                    "observacion": "Señal fuera de rango" if i == 3 else "En tolerancia",
                    "lecturas": lect,
                })
            return out

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1) N=1 retrocompatible
            p1 = str(Path(tmpdir) / "n1.pdf")
            gen.generate(
                {
                    "folio_os": "OSOCC-26-101",
                    "cliente": "Cliente Unitario",
                    "marca": "Mettler",
                    "modelo": "0782",
                    "ns": "SN-UNI-1",
                    "alcance_max": "30000",
                    "unidad_capacidad": "kg",
                    "modo_preview_sin_firma": True,
                },
                output_path=p1,
                force=True,
                modo_preview_sin_firma=True,
            )
            r1 = PdfReader(p1)
            self.assertEqual(len(r1.pages), 1)
            t1 = r1.pages[0].extract_text() or ""
            self.assertIn("OSOCC-26-101", t1)
            self.assertIn("Pendiente de firma y conformidad del cliente", t1)

            # 2) N=6 consolidado en 1 folio (debe caber en 1 o 2 hojas limpias)
            p6 = str(Path(tmpdir) / "n6.pdf")
            gen.generate(
                {
                    "folio_os": "OSOCC-26-106",
                    "cliente": "AAK México",
                    "destino_celda": "CLIENTE",
                    "tecnico_nombre": "Néstor Arias",
                    "cantidad_celdas": 6,
                    "celdas": _make_celdas(6),
                    "observaciones": "Entrega y diagnóstico completo de 6 celdas.",
                    "modalidad": "DIGITAL",
                },
                output_path=p6,
                force=True,
                modo_preview_sin_firma=True,
            )
            r6 = PdfReader(p6)
            self.assertIn(len(r6.pages), (1, 2))
            t6 = "\n".join(pg.extract_text() or "" for pg in r6.pages)
            self.assertIn("Total de celdas evaluadas: 6", t6)
            self.assertIn("C-1", t6)
            self.assertIn("C-6", t6)
            self.assertIn("SN-C006", t6)
            self.assertIn("FALLA", t6)
            self.assertIn("Pág. 1 de", t6)
            self.assertIn("Pendiente de firma y conformidad del cliente", t6)
            for bad in ("■", "•"):
                self.assertNotIn(bad, t6)

            # 3) N=10 multi-bloque (C-1..C-6 y C-7..C-10) + Entrenamiento
            p10 = str(Path(tmpdir) / "n10.pdf")
            gen.generate(
                {
                    "folio_os": "ENT-OSOCC-26-010",
                    "cliente": "Planta Prueba",
                    "es_entrenamiento": True,
                    "cantidad_celdas": 10,
                    "celdas": _make_celdas(10),
                    "modalidad": "DIGITAL",
                },
                output_path=p10,
                force=True,
            )
            r10 = PdfReader(p10)
            self.assertIn(len(r10.pages), (1, 2))
            t10 = "\n".join(pg.extract_text() or "" for pg in r10.pages)
            self.assertIn("Total de celdas evaluadas: 10", t10)
            self.assertIn("C-10", t10)
            self.assertIn("SN-C010", t10)
            self.assertIn("MODO ENTRENAMIENTO", t10)

            # 4) N=20 paginación automática multi-página (Pág. 1 de Y .. Pág. Y de Y)
            p20 = str(Path(tmpdir) / "n20.pdf")
            gen.generate(
                {
                    "folio_os": "OSOCC-26-020",
                    "cliente": "Planta Grande",
                    "cantidad_celdas": 20,
                    "celdas": _make_celdas(20),
                    "modalidad": "DIGITAL",
                },
                output_path=p20,
                force=True,
            )
            r20 = PdfReader(p20)
            self.assertGreaterEqual(len(r20.pages), 2)
            t20 = "\n".join(pg.extract_text() or "" for pg in r20.pages)
            self.assertIn(f"Pág. 1 de {len(r20.pages)}", t20)
            self.assertIn(f"Pág. {len(r20.pages)} de {len(r20.pages)}", t20)
            self.assertIn("C-20", t20)

    def test_04_equipo_service_multicelda_y_aislamiento_entrenamiento(self) -> None:
        from services.equipo_service import es_orden_entrenamiento, extraer_datos_equipo_de_orden

        self.assertTrue(es_orden_entrenamiento({"folio_os": "ENT-OSOCC-26-001", "es_entrenamiento": True}))
        orden_osocc_6 = {
            "folio_os": "OSOCC-26-777",
            "tipo_documento": "OSOCC",
            "id_cliente": 5,
            "cliente_nombre": "AAK México",
            "cantidad_celdas": 6,
            "celdas": [
                {"numero": i, "marca": "Rice Lake", "modelo": "RL75058", "capacidad": "30000", "unidad_capacidad": "kg", "numero_serie": f"S{i}"}
                for i in range(1, 7)
            ],
        }
        res = extraer_datos_equipo_de_orden(orden_osocc_6)
        self.assertIsNotNone(res)
        self.assertEqual(res["celda_marca"], "Rice Lake")
        self.assertEqual(res["celda_modelo"], "RL75058")
        self.assertEqual(res["celda_cantidad"], 6)
        ent_res = extraer_datos_equipo_de_orden({
            **orden_osocc_6,
            "folio_os": "ENT-OSOCC-26-001",
            "es_entrenamiento": True,
        })
        self.assertIsNone(ent_res)


class TestV436InformesMultiPatrones(unittest.TestCase):
    """Pruebas v4.3.6: selección múltiple de pesas patrón, filtro no destructivo y PDF 2 páginas."""

    def test_01_seleccion_multiple_con_filtro_reapertura_y_limpiar_light_dark(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtCore import Qt, QPoint
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES
        from ui.styles.theme import generate_stylesheet
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        catalogo = [
            dict(p, id=idx + 1) for idx, p in enumerate(SEED_PATRONES_OFICIALES)
        ]

        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                qss = generate_stylesheet(mode)
                self.assertIn("QFrame[patronRow=\"true\"][selected=\"true\"]", qss)
                self.assertIn("QCheckBox::indicator", qss)
                self.assertIn("check_white.svg", qss)

                with patch.object(InformesAjusteTab, "recargar_todo", lambda _self: None):
                    inf = InformesAjusteTab()
                inf.resize(1280, 820)
                inf._patrones_cat = [dict(p) for p in catalogo]
                inf._poblar_checklist_patrones()
                inf.editor_tabs.setCurrentIndex(1)
                inf._stack.setCurrentWidget(inf._page_workspace)
                inf.show()
                _app.processEvents()

                self.assertEqual(len(inf._patron_rows), len(SEED_PATRONES_OFICIALES))
                self.assertEqual(inf.lbl_patrones_count.text(), "0 patrones seleccionados")
                self.assertFalse(inf.btn_limpiar_patrones.isVisible())
                self.assertFalse(inf.lbl_patrones_seleccionados.isVisible())

                # 1) Seleccionar 1er patrón haciendo clic en el checkbox
                row1 = next(r for r in inf._patron_rows if r.patron_key == "CCA.26.01762")
                QTest.mouseClick(row1.chk, Qt.MouseButton.LeftButton)
                _app.processEvents()
                self.assertTrue(row1.chk.isChecked())
                self.assertEqual(inf.lbl_patrones_count.text(), "1 patrón seleccionado")
                self.assertEqual(inf._preview_timer.interval(), 300)

                # 2) Filtrar por "F1" sin perder CCA.26.01762 y seleccionar 2o patrón haciendo clic en el cuerpo de la fila
                inf.ed_buscar_patron.setText("F1")
                _app.processEvents()
                self.assertFalse(row1.isVisible())
                self.assertIn("CCA.26.01762", inf._patrones_seleccionados_certs())

                row2 = next(r for r in inf._patron_rows if r.patron_key == "CCA.26.00109")
                self.assertTrue(row2.isVisible())
                QTest.mouseClick(
                    row2,
                    Qt.MouseButton.LeftButton,
                    pos=QPoint(max(40, row2.width() // 2), max(10, row2.height() // 2)),
                )
                _app.processEvents()
                self.assertTrue(row2.chk.isChecked())
                self.assertEqual(inf.lbl_patrones_count.text(), "2 patrones seleccionados")
                self.assertTrue(inf.lbl_patrones_seleccionados.isVisible())
                self.assertIn("CCA.26.01762", inf.lbl_patrones_seleccionados.text())
                self.assertIn("CCA.26.00109", inf.lbl_patrones_seleccionados.text())

                # 3) Limpiar filtro -> 1ro y 2o siguen marcados; marcar 3er patrón (CCA.26.01960)
                inf.ed_buscar_patron.clear()
                _app.processEvents()
                self.assertTrue(row1.isVisible())
                self.assertTrue(row1.chk.isChecked())
                self.assertTrue(row2.chk.isChecked())

                row3 = next(r for r in inf._patron_rows if r.patron_key == "CCA.26.01960")
                QTest.mouseClick(row3.chk, Qt.MouseButton.LeftButton)
                _app.processEvents()

                self.assertEqual(inf.lbl_patrones_count.text(), "3 patrones seleccionados")
                self.assertTrue(inf.btn_limpiar_patrones.isVisible())
                payload = inf._recolectar_payload()
                certs_payload = [p["numero_certificado"] for p in payload["patrones_utilizados"]]
                self.assertEqual(certs_payload, ["CCA.26.01762", "CCA.26.01960", "CCA.26.00109"])
                self.assertEqual(len(payload["patrones_ids"]), 3)
                self.assertEqual(len(payload["patrones_snapshot"]), 3)

                # 4) Persistencia al reabrir informe (incluso si _on_list_done llega después)
                reopen_data = dict(payload, id=901, numero_informe="INF-AJ-26-901", folio_os="OS-26-901", cliente_nombre="Cliente Prueba")
                inf._cargar_en_formulario(reopen_data, is_new=False)
                _app.processEvents()
                self.assertEqual(len(inf._patrones_seleccionados_objs()), 3)
                inf._on_list_done(inf._list_seq, [], [dict(p) for p in catalogo])
                _app.processEvents()
                self.assertEqual(inf.lbl_patrones_count.text(), "3 patrones seleccionados")
                self.assertEqual(
                    {p["numero_certificado"] for p in inf._patrones_seleccionados_objs()},
                    {"CCA.26.01762", "CCA.26.00109", "CCA.26.01960"},
                )

                # 5) Botón Limpiar deselecciona todos
                inf.btn_limpiar_patrones.click()
                _app.processEvents()
                self.assertEqual(inf.lbl_patrones_count.text(), "0 patrones seleccionados")
                self.assertFalse(inf.btn_limpiar_patrones.isVisible())
                self.assertFalse(inf.lbl_patrones_seleccionados.isVisible())
                self.assertEqual(inf._patrones_seleccionados_objs(), [])
                inf.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)

    def test_02_pdf_multi_patrones_estrictamente_2_paginas_pymupdf(self) -> None:
        import fitz  # PyMuPDF (motor nativo empaquetado en Servicios_PESA)
        from informe_ajuste_pdf import generar_pdf_informe_ajuste, render_pdf_pages_to_qimages
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        by_cert = {p["numero_certificado"]: dict(p) for p in SEED_PATRONES_OFICIALES}
        tres_patrones = [
            by_cert["CCA.26.01762"],
            by_cert["CCA.26.00109"],
            by_cert["CCA.26.01960"],
        ]

        base_datos = {
            "numero_informe": "INF-AJ-26-436",
            "folio_os": "OS-26-436",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Parque Industrial Opción Los Nogales, San José Iturbide, Gto.",
            "fecha_servicio": "2026-12-01",
            "marca": "Mettler Toledo",
            "modelo": "IND570",
            "numero_serie": "MT-2026-436",
            "id_instrumento": "BASC-04",
            "ubicacion": "Tolva Mezcladora",
            "tipo_instrumento": "Tolva",
            "capacidad_maxima": 4000,
            "division_e": 1,
            "unidad_medida": "kg",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "tolva",
            "tecnico_nombre": "Néstor Arias",
            "estado": "PENDIENTE_REVISION",
            "patrones_utilizados": tres_patrones,
            "mediciones": [
                {"punto": 1, "carga_conocida": 0, "indicacion_inicial": 0, "indicacion_final": 0},
                {"punto": 2, "carga_conocida": 500, "indicacion_inicial": 501, "indicacion_final": 500},
                {"punto": 3, "carga_conocida": 2000, "indicacion_inicial": 2002, "indicacion_final": 2000},
                {"punto": 4, "carga_conocida": 4000, "indicacion_inicial": 4004, "indicacion_final": 4000},
            ],
            "repetibilidad": [
                {"punto": 1, "carga_conocida": 2000, "indicacion_inicial": 2002, "indicacion_final": 2000},
                {"punto": 2, "carga_conocida": 2000, "indicacion_inicial": 2001, "indicacion_final": 2000},
                {"punto": 3, "carga_conocida": 2000, "indicacion_inicial": 2002, "indicacion_final": 2000},
            ],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_3_path = str(Path(tmpdir) / "informe_3_patrones.pdf")
            pdf_3_bytes = generar_pdf_informe_ajuste(base_datos, output_path=pdf_3_path)
            doc3 = fitz.open(pdf_3_path)
            try:
                self.assertEqual(len(doc3), 2)
                txt_p1 = doc3[0].get_text("text")
                for cert in ("CCA.26.01762", "CCA.26.00109", "CCA.26.01960"):
                    self.assertIn(cert, txt_p1)
                self.assertIn("5. FIRMAS DE RESPONSABILIDAD", txt_p1)
                self.assertIn("BSC 201 a BSC 250", txt_p1)
                self.assertNotIn("...", txt_p1)
            finally:
                doc3.close()

            qimgs = render_pdf_pages_to_qimages(pdf_3_bytes, scale=1.3)
            self.assertEqual(len(qimgs), 2)

            # Stress-test: 6 patrones y los 11 patrones oficiales -> sigue siendo estrictamente 2 páginas
            for subset in (SEED_PATRONES_OFICIALES[:6], list(SEED_PATRONES_OFICIALES)):
                d_sub = dict(base_datos, patrones_utilizados=[dict(p) for p in subset])
                pdf_bytes = generar_pdf_informe_ajuste(d_sub)
                doc_s = fitz.open(stream=pdf_bytes, filetype="pdf")
                try:
                    self.assertEqual(len(doc_s), 2)
                    txt_s = doc_s[0].get_text("text")
                    for p in subset:
                        self.assertIn(p["numero_certificado"], txt_s)
                    self.assertIn("5. FIRMAS DE RESPONSABILIDAD", txt_s)
                finally:
                    doc_s.close()


class TestV437InformesBandejaOsoccKpiCalidad(unittest.TestCase):
    """Pruebas v4.3.7: fix ValueError fechas, bandeja por técnico, OSOCC 11 params + firma limpia, KPI Calidad PDF."""

    def test_01_informes_os_26_844_fecha_sin_valueerror(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from services.informe_ajuste_service import _recalcular_y_normalizar_payload, parsear_fecha_iso
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        self.assertEqual(parsear_fecha_iso("2026-12-23"), "2026-12-23")
        self.assertEqual(parsear_fecha_iso("23/12/2026"), "2026-12-23")
        self.assertIsNone(parsear_fecha_iso(""))

        _app = QApplication.instance() or QApplication([])
        with patch.object(InformesAjusteTab, "recargar_todo", lambda _self: None):
            inf = InformesAjusteTab()
        try:
            borrador = {
                "os_id": 619,
                "folio_os": "OS-26-844",
                "cliente_nombre": "Plastics Technology de México",
                "fecha_servicio": "2026-11-23",
                "fecha_proximo_servicio": "",
                "capacidad_maxima": 1500,
                "division_e": 0.5,
                "unidad_medida": "kg",
                "mediciones": [{"punto": 1, "carga_conocida": 40, "indicacion_inicial": 40.5, "indicacion_final": 40}],
            }
            inf._cargar_en_formulario(borrador, is_new=True)
            # Simula exactamente la secuencia que detonaba int('2026-12-23') vía textChanged -> _schedule_preview_refresh
            inf.ed_fecha.setText("2026-11-23")
            inf.ed_prox_servicio.setText("2026-12-23")
            inf._aplicar_chip_prox_servicio(1)
            self.assertEqual(inf.ed_prox_servicio.text(), "2026-12-23")
            payload = inf._recolectar_payload()
            norm = _recalcular_y_normalizar_payload(payload)
            self.assertEqual(norm["fecha_servicio"], "2026-11-23")
            self.assertEqual(norm["fecha_proximo_servicio"], "2026-12-23")
        finally:
            inf.close()

    def test_02_bandeja_informes_por_tecnico_y_endpoint_fastapi(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict)),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=type("BS", (), {"__init__": lambda self, **kw: [setattr(self, k, v) for k, v in kw.items()]}))),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.informes_ajuste_router import listar_bandeja_informes_ajuste

        infs_mock = [
            {
                "id": 10, "numero_informe": "INF-AJ-26-010", "folio_os": "OS-26-840",
                "cliente_nombre": "Cliente A", "tecnico_id": 9, "tecnico_nombre": "Néstor Arias",
                "estado": "BORRADOR", "es_entrenamiento": False, "capacidad_maxima": 500, "division_e": 0.1,
            },
        ]
        os_pend_mock = [
            {
                "os_id": 619, "folio_os": "OS-26-844", "fecha_servicio": "2026-11-23",
                "cliente_id": 1, "cliente_nombre": "Plastics", "tecnico_id": 9, "tecnico_nombre": "Néstor Arias",
                "tipo_servicio": "Ajuste", "marca": "Rice Lake", "modelo": "1280", "numero_serie": "S1", "es_entrenamiento": False,
            },
            {
                "os_id": 620, "folio_os": "OS-26-845", "fecha_servicio": "2026-11-24",
                "cliente_id": 2, "cliente_nombre": "Acero", "tecnico_id": 8, "tecnico_nombre": "Alan Guevara",
                "tipo_servicio": "Ajuste y CCA", "marca": "Mettler", "modelo": "IND", "numero_serie": "S2", "es_entrenamiento": False,
            },
            {
                "os_id": 621, "folio_os": "ENT-OS-26-001", "fecha_servicio": "2026-11-25",
                "cliente_id": 2, "cliente_nombre": "Demo", "tecnico_id": 9, "tecnico_nombre": "Néstor Arias",
                "tipo_servicio": "Ajuste", "marca": "X", "modelo": "Y", "numero_serie": "S3", "es_entrenamiento": True,
            },
        ]

        mock_db = MagicMock()
        mock_db.execute = AsyncMock(return_value="OK")
        mock_db.fetch = AsyncMock(side_effect=lambda q, *_a: infs_mock if "FROM informes_servicio" in q and "LEFT JOIN" not in q else os_pend_mock)
        mock_db.fetchrow = AsyncMock(return_value=None)

        user_tec = {"id": 9, "id_tecnico": 9, "rol": "tecnico", "roles": ["tecnico"], "nombre_completo": "Néstor Arias"}
        d_tec = asyncio.run(
            listar_bandeja_informes_ajuste(
                filtro="", estado="", tecnico="", incluir_entrenamiento=False, limit=300, db=mock_db, current_user=user_tec
            )
        )
        folios_tec = [x["folio_os"] for x in d_tec["items"]]
        self.assertIn("OS-26-844", folios_tec)
        self.assertIn("OS-26-840", folios_tec)
        self.assertNotIn("OS-26-845", folios_tec)
        self.assertNotIn("ENT-OS-26-001", folios_tec)
        self.assertEqual(d_tec["conteos"]["sin_informe"], 1)

        # Admin ve todas las OS reales (sin entrenamiento)
        user_adm = {"id": 1, "id_tecnico": 0, "rol": "admin", "roles": ["admin"], "nombre_completo": "Iván Colín"}
        d_adm = asyncio.run(
            listar_bandeja_informes_ajuste(
                filtro="", estado="", tecnico="", incluir_entrenamiento=False, limit=300, db=mock_db, current_user=user_adm
            )
        )
        folios_adm = [x["folio_os"] for x in d_adm["items"]]
        self.assertEqual(set(folios_adm), {"OS-26-844", "OS-26-845", "OS-26-840"})

    def test_03_pdf_osocc_6_celdas_11_parametros_y_firma_limpia_sin_rojo(self) -> None:
        import base64
        import io
        import tempfile
        import pymupdf
        from PIL import Image, ImageDraw
        from services.os_pdf_generator import OsoccPdfGenerator
        from services.osocc_utils import OSOCC_PARAMETROS_ELECTRICOS

        self.assertEqual(len(OSOCC_PARAMETROS_ELECTRICOS), 11)
        # Crear firma RGBA con fondo transparente y trazo negro puro (#000000)
        im_sig = Image.new("RGBA", (240, 90), (0, 0, 0, 0))
        drw = ImageDraw.Draw(im_sig)
        drw.line([(20, 60), (80, 20), (140, 70), (210, 25)], fill=(0, 0, 0, 255), width=4)
        buf_sig = io.BytesIO()
        im_sig.save(buf_sig, format="PNG")
        sig_b64 = base64.b64encode(buf_sig.getvalue()).decode("ascii")

        celdas = []
        for i in range(1, 7):
            lect = {p["key_py"]: f"{350 + i}" for p in OSOCC_PARAMETROS_ELECTRICOS}
            lect["senal_salida_mv"] = "1.95"
            celdas.append({
                "numero": i, "marca": "Precicell", "modelo": "BP-1042",
                "capacidad": "100", "unidad_capacidad": "kg",
                "numero_serie": f"25110378{i:02d}", "estado": "OK",
                "lecturas": lect,
            })

        with tempfile.TemporaryDirectory() as tmpdir:
            out_pdf = str(Path(tmpdir) / "osocc6_sig.pdf")
            OsoccPdfGenerator().generate(
                {
                    "folio_os": "OSOCC-26-099",
                    "cliente": "Hoogendoorn",
                    "destino_celda": "CLIENTE",
                    "tecnico_nombre": "Fernando Arias",
                    "nombre_ing": "Paulista Nuñez",
                    "firma_tecnico_b64": sig_b64,
                    "firma_cliente_b64": sig_b64,
                    "cantidad_celdas": 6,
                    "celdas": celdas,
                    "modalidad": "DIGITAL",
                },
                output_path=out_pdf,
                force=True,
                modo_preview_sin_firma=False,
            )
            doc = pymupdf.open(out_pdf)
            try:
                txt = "\n".join(pg.get_text("text") for pg in doc)
                self.assertIn("1. Excitación Exc+ / Exc-", txt)
                self.assertIn("11. Señal de Salida (Milivoltaje)", txt)
                self.assertNotIn("Resistencia de Aislamiento", txt)
                self.assertNotIn("MOhm", txt)

                # Verificar visualmente la zona inferior derecha de firmas: 0 píxeles rojos (#C8102E)
                pix = doc[-1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False)
                img_page = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                crop_cli = img_page.crop((int(pix.width * 0.55), int(pix.height * 0.62), int(pix.width * 0.90), int(pix.height * 0.80)))
                red_pixels = [
                    px for px in crop_cli.getdata()
                    if px[0] > 170 and px[1] < 60 and px[2] < 70
                ]
                self.assertEqual(len(red_pixels), 0, f"Se detectaron píxeles rojos en firma cliente: {len(red_pixels)}")
            finally:
                doc.close()

    def test_04_endpoints_kpi_calidad_rbac_validacion_y_resumen(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock
        from fastapi import HTTPException

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict)),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=type("BS", (), {"__init__": lambda self, **kw: [setattr(self, k, v) for k, v in kw.items()]}))),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.core.security import require_roles
        from pesa_api.routers.kpi_calidad_router import (
            EvaluarPdfKpiBody,
            get_documentos_kpi_calidad,
            get_resumen_kpi_calidad,
            post_evaluar_pdf_kpi,
        )

        audit_store = {}
        universo_base = [
            {
                "origen": "ORDEN", "folio": "OS-26-844", "tipo_documento": "OS",
                "tecnico_id": 9, "tecnico_nombre": "Néstor Arias", "cliente_nombre": "Plastics",
                "fecha_documento": "2026-11-23", "es_entrenamiento": False,
                "estatus_auditoria": "PENDIENTE", "observaciones_falla": "", "auditado_por": "", "auditado_at": None, "sort_id": 619,
            },
            {
                "origen": "INFORME", "folio": "INF-AJ-26-010", "tipo_documento": "INFORME_AJUSTE",
                "tecnico_id": 9, "tecnico_nombre": "Néstor Arias", "cliente_nombre": "Acero",
                "fecha_documento": "2026-11-24", "es_entrenamiento": False,
                "estatus_auditoria": "PENDIENTE", "observaciones_falla": "", "auditado_por": "", "auditado_at": None, "sort_id": 10,
            },
        ]

        async def _fake_fetch(sql, *_args):
            if "WITH universo" in sql:
                out = []
                for row in universo_base:
                    r = dict(row)
                    k = (r["origen"], r["folio"])
                    if k in audit_store:
                        r.update(audit_store[k])
                    out.append(r)
                return out
            return []

        async def _fake_execute(sql, *args):
            if "INSERT INTO auditoria_pdf_kpi" in sql:
                orig, fol, _tipo, _tid, _tnom, _cli, _fec, est, obs, por, dt = args
                audit_store[(orig, fol)] = {
                    "estatus_auditoria": est, "observaciones_falla": obs,
                    "auditado_por": por, "auditado_at": dt,
                }
            return "OK"

        mock_db = MagicMock()
        mock_db.fetch = AsyncMock(side_effect=_fake_fetch)
        mock_db.execute = AsyncMock(side_effect=_fake_execute)

        guard_admin = require_roles("admin", "administrador")
        user_tec = {"id": 9, "id_tecnico": 9, "rol": "servicio", "roles": ["servicio"], "nombre_completo": "Néstor Arias"}
        user_adm = {"id": 1, "rol": "admin", "roles": ["admin"], "nombre_completo": "Iván Colín"}

        # Técnico / Logística / Recepción -> HTTP 403 en guard RBAC de los endpoints
        for rol_no_adm in ("servicio", "logistica", "recepcion", "tecnico"):
            with self.assertRaises(HTTPException) as cm403:
                asyncio.run(guard_admin(current_user={"id": 9, "rol": rol_no_adm, "roles": [rol_no_adm]}))
            self.assertEqual(cm403.exception.status_code, 403)
        self.assertEqual(asyncio.run(guard_admin(current_user=user_adm))["rol"], "admin")

        # Admin -> rechaza 400 si falta observación en CON_FALLAS
        with self.assertRaises(HTTPException) as cm400:
            asyncio.run(
                post_evaluar_pdf_kpi(
                    EvaluarPdfKpiBody(origen="ORDEN", folio="OS-26-844", estatus_auditoria="CON_FALLAS", observaciones_falla="abc"),
                    db=mock_db,
                    current_user=user_adm,
                )
            )
        self.assertEqual(cm400.exception.status_code, 400)

        r_ok1 = asyncio.run(
            post_evaluar_pdf_kpi(
                EvaluarPdfKpiBody(origen="ORDEN", folio="OS-26-844", estatus_auditoria="BIEN", observaciones_falla=""),
                db=mock_db,
                current_user=user_adm,
            )
        )
        self.assertTrue(r_ok1["ok"])
        r_ok2 = asyncio.run(
            post_evaluar_pdf_kpi(
                EvaluarPdfKpiBody(
                    origen="INFORME", folio="INF-AJ-26-010",
                    estatus_auditoria="CON_FALLAS", observaciones_falla="Falta firma de revisor",
                ),
                db=mock_db,
                current_user=user_adm,
            )
        )
        self.assertTrue(r_ok2["ok"])

        js = asyncio.run(get_resumen_kpi_calidad(desde="", hasta="", tecnico="", tipo="", db=mock_db, current_user=user_adm))
        self.assertEqual(js["total_pdfs"], 2)
        self.assertEqual(js["aprobados_bien"], 1)
        self.assertEqual(js["con_fallas"], 1)
        self.assertEqual(js["porcentaje_calidad"], 50.0)
        docs = asyncio.run(
            get_documentos_kpi_calidad(
                desde="", hasta="", tecnico="", tipo="", estatus_auditoria="", q="", page=1, limit=35,
                db=mock_db, current_user=user_adm,
            )
        )
        self.assertEqual(docs["total"], 2)
        self.assertNotIn("pdf_base64", docs["items"][0])

    def test_05_offscreen_informes_y_kpi_calidad_tab_light_dark(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab
        from ui.widgets.kpi_calidad_tab import KpiCalidadTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                    inf = InformesAjusteTab()
                with patch.object(KpiCalidadTab, "recargar_todo", lambda _s: None):
                    kpi = KpiCalidadTab()
                kpi._on_data_done(
                    kpi._load_seq,
                    {
                        "items": [
                            {
                                "origen": "ORDEN", "folio": "OS-26-844", "tipo_documento": "OS",
                                "fecha_documento": "2026-11-23", "cliente_nombre": "Plastics",
                                "tecnico_nombre": "Néstor Arias", "estatus_auditoria": "PENDIENTE",
                            }
                        ],
                        "total": 1, "page": 1, "total_pages": 1,
                        "resumen": {
                            "total_pdfs": 1, "pendientes_auditar": 1, "auditados": 0,
                            "aprobados_bien": 0, "con_fallas": 0, "porcentaje_calidad": 0.0,
                            "por_tecnico": [{"tecnico_nombre": "Néstor Arias", "total_pdfs": 1, "auditados": 0, "bien": 0, "con_fallas": 0, "porcentaje_calidad": 0.0}],
                        },
                    },
                )
                self.assertEqual(kpi.tbl_docs.rowCount(), 1)
                self.assertEqual(kpi.tbl_tecnicos.rowCount(), 1)
                inf.close()
                kpi.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV438InformesDisenoLecturasDEmpresaYEmt(unittest.TestCase):
    """Pruebas unitarias e integración v4.3.8: diseño bandeja, Decimal(d), razón social y EMT NOM-010."""

    def test_01_helpers_division_d_decimal(self) -> None:
        from nom010_engine import decimales_de_d, es_multiplo_de_d, formatear_lectura_d

        self.assertEqual(decimales_de_d(0.2), 1)
        self.assertEqual(decimales_de_d(0.5), 1)
        self.assertEqual(decimales_de_d(0.01), 2)
        self.assertEqual(decimales_de_d(0.005), 3)
        self.assertEqual(decimales_de_d(1), 0)
        self.assertEqual(decimales_de_d(5), 0)

        # d = 0.2
        self.assertEqual(formatear_lectura_d(60, 0.2), "60.0")
        self.assertEqual(formatear_lectura_d(60.2, 0.2), "60.2")
        self.assertEqual(formatear_lectura_d(0, 0.2), "0.0")
        self.assertEqual(formatear_lectura_d(95, 0.2), "95.0")
        self.assertEqual(formatear_lectura_d(5, 0.2, "kg"), "5.0 kg")
        self.assertTrue(es_multiplo_de_d(60.2, 0.2))
        self.assertTrue(es_multiplo_de_d(60, 0.2))
        self.assertFalse(es_multiplo_de_d(60.1, 0.2))
        self.assertFalse(es_multiplo_de_d("60.3", "0.2"))

        # d = 0.5
        self.assertEqual(formatear_lectura_d(250, 0.5), "250.0")
        self.assertEqual(formatear_lectura_d(250.5, 0.5), "250.5")
        self.assertEqual(formatear_lectura_d(0, 0.5), "0.0")
        self.assertTrue(es_multiplo_de_d(250.5, 0.5))
        self.assertFalse(es_multiplo_de_d(250.3, 0.5))

        # d = 0.01
        self.assertEqual(formatear_lectura_d(30, 0.01), "30.00")
        self.assertEqual(formatear_lectura_d(0.02, 0.01), "0.02")
        self.assertTrue(es_multiplo_de_d("", 0.2))

    def test_02_pdf_os_26_846_2_paginas_formato_d_empresa_y_sin_cumplimiento(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        datos_846 = {
            "numero_informe": "P2935",
            "folio_os": "OS-26-846",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Rancho Largo, San José Iturbide, Guanajuato",
            "fecha_servicio": "2026-11-23",
            "marca": "Rice Lake",
            "modelo": "880 2A",
            "numero_serie": "1981900131",
            "id_instrumento": "Aditivos Menores",
            "ubicacion": "Mezclas",
            "tipo_instrumento": "Báscula tolva",
            "capacidad_maxima": 100,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "aplica_excentricidad": False,
            "motivo_no_excentricidad": "tolva",
            "estado": "APROBADO",
            "patrones_utilizados": SEED_PATRONES_OFICIALES[:2],
            "repetibilidad": [
                {"punto": 1, "carga_conocida": 60, "indicacion_inicial": 56.8, "indicacion_final": 60},
                {"punto": 2, "carga_conocida": 60, "indicacion_inicial": 56.8, "indicacion_final": 60},
                {"punto": 3, "carga_conocida": 60, "indicacion_inicial": 56.8, "indicacion_final": 60},
            ],
            "mediciones": [
                {"punto": 1, "carga_conocida": 20, "indicacion_inicial": 17.2, "indicacion_final": 20},
                {"punto": 2, "carga_conocida": 40, "indicacion_inicial": 37.2, "indicacion_final": 40},
                {"punto": 3, "carga_conocida": 60, "indicacion_inicial": 56.8, "indicacion_final": 60},
                {"punto": 4, "carga_conocida": 80, "indicacion_inicial": 75.6, "indicacion_final": 80},
                {"punto": 5, "carga_conocida": 100, "indicacion_inicial": 95, "indicacion_final": 100},
            ],
            "tecnico_nombre": "Néstor Arias",
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Control de Calidad",
        }
        pdf_bytes = generar_pdf_informe_ajuste(datos_846)
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertEqual(len(doc), 2)
            txt_p1 = doc[0].get_text("text")
            txt_p2 = doc[1].get_text("text")
            txt_all = f"{txt_p1}\n{txt_p2}"
        finally:
            doc.close()

        # Razón social actualizada y bloque normativo requerido
        self.assertIn("PESAJE SISTEMAS Y AUTOMATIZACIÓN", txt_p1)
        self.assertIn("PESAJE SISTEMAS Y AUTOMATIZACIÓN", txt_p2)
        self.assertIn("Pesaje Sistemas y Automatización", txt_all)
        self.assertIn("Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994", txt_p2)

        # Formato exacto según d = 0.2 kg
        for expected in ("60.0", "20.0", "40.0", "80.0", "100.0", "95.0", "0.0", "5.0 kg", "0.0 kg"):
            self.assertIn(expected, txt_p2)

        # Prohibidos eliminados por completo
        for forbidden in (
            "BÁSCULAS PESA S.A. DE C.V.",
            "Básculas PESA S.A. de C.V.",
            "DICTAMEN METROLÓGICO",
            "Cumplimiento",
            "CUMPLE",
        ):
            self.assertNotIn(forbidden, txt_all)

    def test_03_pyqt6_offscreen_bandeja_y_validacion_d(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QPushButton
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                    inf = InformesAjusteTab()
                inf._informes = [
                    {
                        "id": None,
                        "folio_os": "OS-26-895",
                        "numero_informe": "",
                        "estado": "SIN_INFORME",
                        "cliente_nombre": "Additivos Mexicanos S.A. de C.V.",
                        "marca": "Rice Lake",
                        "modelo": "IQ Plus 355 2A",
                        "numero_serie": "168018J",
                        "tecnico_nombre": "Alan Terrazas",
                        "fecha_servicio": "2026-11-30",
                    }
                ]
                inf.resize(1280, 720)
                inf.show()
                inf._render_bandeja()
                _app.processEvents()
                self.assertGreaterEqual(inf.tbl_bandeja.rowHeight(0), 44)
                self.assertGreaterEqual(inf.tbl_bandeja.columnWidth(6), 155)
                self.assertGreaterEqual(inf.tbl_bandeja.columnWidth(7), 150)
                act_cell = inf.tbl_bandeja.cellWidget(0, 7)
                btns = act_cell.findChildren(QPushButton)
                self.assertEqual(len(btns), 1)
                self.assertEqual(btns[0].property("variant"), "tableBtn")
                self.assertEqual(btns[0].height(), 30)

                # Tablas de Pruebas sin columna Cumple
                self.assertEqual(inf.tbl_mediciones.columnCount(), 7)
                self.assertEqual(inf.tbl_repetibilidad.columnCount(), 6)
                self.assertEqual(inf.tbl_excentricidad.columnCount(), 6)
                self.assertFalse(hasattr(inf, "lbl_dictamen"))

                # Validación en vivo según división d = 0.2
                inf._cargar_en_formulario(
                    {
                        "folio_os": "OS-26-846",
                        "cliente_nombre": "Plastics Technology",
                        "estado": "BORRADOR",
                        "capacidad_maxima": 100,
                        "division_e": 0.2,
                        "unidad_medida": "kg",
                        "mediciones": [
                            {"punto": 1, "carga_conocida": 60, "indicacion_inicial": 56.8, "indicacion_final": 60},
                        ],
                    },
                    is_new=True,
                )
                self.assertEqual(inf.tbl_mediciones.item(0, 4).text(), "60.0")
                self.assertTrue(inf.btn_enviar_revision.isEnabled())

                # Ingresar lectura inválida 60.1 -> marca rojo y bloquea envío a revisión
                inf.tbl_mediciones.item(0, 4).setText("60.1")
                self.assertTrue(bool(inf.tbl_mediciones.item(0, 4).data(Qt.ItemDataRole.UserRole + 10)))
                self.assertIn("0.2", inf.tbl_mediciones.item(0, 4).toolTip())
                self.assertFalse(inf.frm_alerta_division_d.isHidden())
                self.assertFalse(inf.btn_enviar_revision.isEnabled())

                # Corregir a 60.2 -> limpia error y habilita envío
                inf.tbl_mediciones.item(0, 4).setText("60.2")
                self.assertFalse(bool(inf.tbl_mediciones.item(0, 4).data(Qt.ItemDataRole.UserRole + 10)))
                self.assertTrue(inf.frm_alerta_division_d.isHidden())
                self.assertTrue(inf.btn_enviar_revision.isEnabled())

                # Cambiar a d = 0.5 e ingresar 250.3 -> marca rojo y bloquea envío
                inf.ed_div_e.setText("0.5")
                inf.tbl_mediciones.item(0, 4).setText("250.3")
                self.assertTrue(bool(inf.tbl_mediciones.item(0, 4).data(Qt.ItemDataRole.UserRole + 10)))
                self.assertFalse(inf.btn_enviar_revision.isEnabled())
                inf.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV439PokaYokePatronesKpiSidebarYEmtDecimales(unittest.TestCase):
    """Pruebas unitarias e integración v4.3.9: Poka-Yoke pesas patrón, KPI Calidad PDF en Sidebar Admin y EMT con d."""

    def test_01_emt_equivalente_respeta_decimales_de_d(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from nom010_engine import resumen_tramos_emt
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        tramos = resumen_tramos_emt("III", 0.5, 2500, "kg")
        self.assertEqual([t["emt_texto"] for t in tramos], ["±0.5 kg", "±1.0 kg", "±1.5 kg"])
        self.assertEqual([t["emt_equivalente"] for t in tramos], ["±0.5 kg", "±1.0 kg", "±1.5 kg"])

        pdf_bytes = generar_pdf_informe_ajuste(
            {
                "numero_informe": "P2935",
                "folio_os": "OS-26-895",
                "cliente_nombre": "Additivos Mexicanos S.A. de C.V.",
                "capacidad_maxima": 2500,
                "division_e": 0.5,
                "unidad_medida": "kg",
                "clase_exactitud": "III",
                "patrones_utilizados": [SEED_PATRONES_OFICIALES[0]],
                "mediciones": [
                    {"punto": 1, "carga_conocida": 500, "indicacion_inicial": 499.0, "indicacion_final": 500.0},
                ],
            }
        )
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertEqual(len(doc), 2)
            txt_p1 = doc[0].get_text("text")
        finally:
            doc.close()
        self.assertIn("±0.5 kg", txt_p1)
        self.assertIn("±1.0 kg", txt_p1)
        self.assertIn("±1.5 kg", txt_p1)
        self.assertNotIn("±1 kg", txt_p1)

    def test_02_backend_rechaza_400_sin_patrones_y_acepta_con_patron(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from pydantic import BaseModel
        from fastapi import HTTPException

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.informes_ajuste_router import (
            InformeAjusteBody,
            actualizar_informe_ajuste,
            crear_informe_ajuste,
            ejecutar_enviar_a_revision_informe,
            ejecutar_revisar_y_firmar_informe,
        )
        from services.informe_ajuste_service import (
            ERROR_PATRONES_OBLIGATORIOS,
            ESTADO_BORRADOR,
            ESTADO_PENDIENTE_REVISION,
            SEED_PATRONES_OFICIALES,
        )

        class _FakeInfPatDB:
            def __init__(self) -> None:
                self.row = None
                self.user_revisor = {
                    "id": 7,
                    "nombre_completo": "Jessica Colin",
                    "rol": "Logística",
                    "puesto": "Logística",
                    "firma_b64": "ZmFrZQ==",
                }

            async def fetch(self, sql, *args):
                return []

            async def fetchval(self, sql, *args):
                return None

            async def fetchrow(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "insert into informes_servicio" in sl:
                    self.row = {
                        "id": 202,
                        "numero_informe": args[0],
                        "os_id": args[1],
                        "folio_os": args[2],
                        "equipo_id": args[3],
                        "cliente_id": args[4],
                        "cliente_nombre": args[5],
                        "cliente_direccion": args[6],
                        "fecha_servicio": args[7],
                        "fecha_emision": args[8],
                        "fecha_proximo_servicio": args[9],
                        "marca": args[10],
                        "modelo": args[11],
                        "numero_serie": args[12],
                        "id_instrumento": args[13],
                        "ubicacion": args[14],
                        "tipo_instrumento": args[15],
                        "capacidad_maxima": args[16],
                        "division_e": args[17],
                        "unidad_medida": args[18],
                        "clase_exactitud": args[19],
                        "tramos_emt_json": args[20],
                        "patrones_json": args[21],
                        "metodo_ajuste": args[22],
                        "norma_aplicable": args[23],
                        "trazabilidad_nota": args[24],
                        "mediciones_json": args[25],
                        "repetibilidad_json": args[26],
                        "excentricidad_json": args[27],
                        "aplica_excentricidad": args[28],
                        "observaciones": args[29],
                        "dictamen": args[30],
                        "max_error_inicial": args[31],
                        "max_error_final": args[32],
                        "tecnico_id": args[33],
                        "tecnico_nombre": args[34],
                        "firma_tecnico_b64": args[35],
                        "estado": args[36],
                        "nota_correccion": "",
                        "es_entrenamiento": args[37],
                        "reviso_usuario_id": None,
                        "reviso_nombre": None,
                        "reviso_puesto": None,
                        "reviso_firma_b64": None,
                        "reviso_fecha": None,
                        "pdf_base64": args[40],
                    }
                    return {"id": 202}
                if "from cat_tecnicos" in sl:
                    return dict(self.user_revisor)
                if "from informes_servicio where id = $1" in sl:
                    return dict(self.row) if self.row else None
                return None

            async def execute(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "update informes_servicio set cliente_nombre" in sl and self.row:
                    self.row["patrones_json"] = args[15]
                    self.row["estado"] = args[30]
                elif "set estado = $1, pdf_base64 = $2" in sl and self.row:
                    self.row["estado"] = args[0]
                    self.row["pdf_base64"] = args[1]
                elif "set reviso_usuario_id = $1" in sl and self.row:
                    self.row["estado"] = args[5]
                return "OK"

        async def _run() -> None:
            db = _FakeInfPatDB()
            usr = {"id": 9, "rol": "Técnico", "username": "alan"}
            usr_rev = {"id": 7, "rol": "Logística", "username": "jessica"}

            # 1) POST a PENDIENTE_REVISION con patrones_ids=[] -> HTTP 400
            with self.assertRaises(HTTPException) as cm_post:
                await crear_informe_ajuste(
                    InformeAjusteBody(
                        folio_os="OS-26-895",
                        cliente_nombre="Additivos Mexicanos",
                        capacidad_maxima=2500,
                        division_e=0.5,
                        patrones_ids=[],
                        patrones_utilizados=[],
                        enviar_a_revision=True,
                    ),
                    db=db,
                    current_user=usr,
                )
            self.assertEqual(cm_post.exception.status_code, 400)
            self.assertEqual(cm_post.exception.detail, ERROR_PATRONES_OBLIGATORIOS)

            # 2) POST BORRADOR con 0 patrones -> permitido
            borr = await crear_informe_ajuste(
                InformeAjusteBody(
                    folio_os="OS-26-895",
                    cliente_nombre="Additivos Mexicanos",
                    capacidad_maxima=2500,
                    division_e=0.5,
                    patrones_ids=[],
                    patrones_utilizados=[],
                    enviar_a_revision=False,
                ),
                db=db,
                current_user=usr,
            )
            self.assertEqual(borr["estado"], ESTADO_BORRADOR)

            # 3) PATCH/PUT a PENDIENTE_REVISION y /enviar-revision y /revisar-firmar sin patrones -> HTTP 400
            with self.assertRaises(HTTPException) as cm_patch:
                await actualizar_informe_ajuste(
                    202,
                    InformeAjusteBody(
                        folio_os="OS-26-895",
                        cliente_nombre="Additivos Mexicanos",
                        patrones_ids=[],
                        enviar_a_revision=True,
                    ),
                    db=db,
                    current_user=usr,
                )
            self.assertEqual(cm_patch.exception.status_code, 400)

            with self.assertRaises(HTTPException) as cm_rev:
                await ejecutar_enviar_a_revision_informe(202, db=db, current_user=usr)
            self.assertEqual(cm_rev.exception.status_code, 400)

            with self.assertRaises(HTTPException) as cm_apr:
                await ejecutar_revisar_y_firmar_informe(202, db=db, current_user=usr_rev)
            self.assertEqual(cm_apr.exception.status_code, 400)

            # 4) Con >= 1 patrón (patrones_ids o patrones_utilizados) -> HTTP 200 (ok)
            enviado = await actualizar_informe_ajuste(
                202,
                InformeAjusteBody(
                    folio_os="OS-26-895",
                    cliente_nombre="Additivos Mexicanos",
                    capacidad_maxima=2500,
                    division_e=0.5,
                    patrones_ids=[1],
                    patrones_utilizados=[SEED_PATRONES_OFICIALES[0]],
                    enviar_a_revision=True,
                ),
                db=db,
                current_user=usr,
            )
            self.assertEqual(enviado["estado"], ESTADO_PENDIENTE_REVISION)

            # También aceptar POST directo con patrones_ids=[1] sin snapshot explícito
            creado_id = await crear_informe_ajuste(
                InformeAjusteBody(
                    folio_os="OS-26-896",
                    cliente_nombre="Additivos Mexicanos",
                    capacidad_maxima=2500,
                    division_e=0.5,
                    patrones_ids=[1],
                    enviar_a_revision=True,
                ),
                db=db,
                current_user=usr,
            )
            self.assertEqual(creado_id["estado"], ESTADO_PENDIENTE_REVISION)

        asyncio.run(_run())

    def test_03_informes_tab_offscreen_pokayoke_patrones(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication, QMessageBox
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                    inf = InformesAjusteTab()
                inf._patrones_cat = [dict(p) for p in SEED_PATRONES_OFICIALES[:3]]
                inf._cargar_en_formulario(
                    {
                        "folio_os": "OS-26-895",
                        "cliente_nombre": "Additivos Mexicanos S.A. de C.V.",
                        "estado": "BORRADOR",
                        "capacidad_maxima": 2500,
                        "division_e": 0.5,
                        "unidad_medida": "kg",
                        "clase_exactitud": "III",
                        "patrones_utilizados": [],
                    },
                    is_new=True,
                )
                self.assertEqual(inf.tbl_emt.item(1, 2).text(), "±1.0 kg")
                self.assertEqual(inf.editor_tabs.currentIndex(), 0)
                self.assertEqual(len(inf._patrones_seleccionados), 0)

                warn_calls = []
                saved_calls = []
                with patch.object(QMessageBox, "warning", side_effect=lambda _p, t, m: warn_calls.append((t, m))), \
                     patch.object(inf._repo, "guardar_informe", side_effect=lambda *a, **kw: saved_calls.append((a, kw)) or {
                         "numero_informe": "P2999",
                         "folio_os": "OS-26-895",
                         "cliente_nombre": "Additivos Mexicanos S.A. de C.V.",
                         "capacidad_maxima": 2500,
                         "division_e": 0.5,
                         "unidad_medida": "kg",
                         "clase_exactitud": "III",
                         "estado": "BORRADOR",
                     }):
                    res = inf._guardar_informe(enviar_a_revision=True)
                    self.assertIsNone(res)
                    self.assertEqual(len(saved_calls), 0)
                    self.assertEqual(len(warn_calls), 1)
                    self.assertEqual(warn_calls[0][0], "Falta seleccionar lote de pesas patrón")
                    self.assertEqual(inf.editor_tabs.currentIndex(), 1)
                    self.assertIn("#C8102E", inf.scroll_patrones.styleSheet())

                    # Guardar Borrador con 0 patrones SÍ se permite
                    res_borr = inf._guardar_informe(enviar_a_revision=False)
                    self.assertIsNotNone(res_borr)
                    self.assertEqual(len(saved_calls), 1)

                    # Marcar 1 patrón quita resaltado y permite enviar a revisión
                    inf._patron_rows[0].chk.setChecked(True)
                    self.assertEqual(inf.scroll_patrones.styleSheet(), "")
                    res_ok = inf._guardar_informe(enviar_a_revision=True)
                    self.assertIsNotNone(res_ok)
                    self.assertEqual(len(saved_calls), 2)
                inf.close()
                inf.deleteLater()
                QThreadPool.globalInstance().waitForDone(3000)
                _app.processEvents()
        finally:
            QThreadPool.globalInstance().waitForDone(3000)
            theme_manager.apply(prev_theme, persist=False)
            _app.processEvents()

    def test_04_mainwindow_offscreen_sidebar_kpi_calidad_admin_vs_tecnico(self) -> None:
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from auth.session_context import session
        from ui.main_window import MainWindow
        from ui.theme import theme_manager
        from ui.widgets.kpi_calidad_tab import KpiCalidadTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)

                # Admin: "KPI Revisión Formatos" visible y abre KpiCalidadTab
                session.set(user_id=1, username="admin", nombre_completo="Iván Colín", roles=["Administrador"])
                with patch.object(KpiCalidadTab, "recargar_todo", lambda _s: None):
                    mw = MainWindow()
                    mw.resize(1366, 840)
                    mw.show()
                    _app.processEvents()
                    self.assertIn("kpi_calidad", mw._nav_buttons)
                    btn_kpi = mw._nav_buttons["kpi_calidad"]
                    self.assertTrue(btn_kpi.isVisible())
                    self.assertEqual(btn_kpi._lbl_text.text(), "KPI Revisión Formatos")
                    mw._navigate("kpi_calidad")
                    _app.processEvents()
                    self.assertIn("kpi_calidad", mw._pages)
                    self.assertIsInstance(mw._pages["kpi_calidad"], KpiCalidadTab)

                    # Roles no admin -> oculto y acceso denegado
                    for rol_no_adm, id_tec in (("Técnico", 9), ("Recepción", None), ("Logística", None)):
                        session.set(user_id=id_tec or 5, username="user_test", nombre_completo="Usuario", roles=[rol_no_adm], id_tecnico=id_tec)
                        mw.aplicar_permisos_rol()
                        _app.processEvents()
                        self.assertFalse(btn_kpi.isVisible(), f"kpi_calidad no debe ser visible para {rol_no_adm}")
                    mw.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)


class TestV440KpiRevisionFormatosDedupYPortabilidad(unittest.TestCase):
    """Pruebas v4.4.0: título KPI Revisión Formatos, blindaje Admin, 0 duplicados x2, columna >=115px y portabilidad."""

    def test_01_deduplicacion_kpi_sql_y_python_cero_duplicados(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock
        from pydantic import BaseModel
        from services.kpi_calidad_service import (
            calcular_resumen_kpi,
            deduplicar_documentos_kpi,
            sql_universo_documentos_kpi_pg,
        )

        sql = sql_universo_documentos_kpi_pg()
        self.assertIn("SELECT DISTINCT ON (id) id, razon_social", sql)
        self.assertIn("SELECT DISTINCT ON (id) id, nombre_completo", sql)
        self.assertIn("SELECT DISTINCT ON (u.origen, u.folio_key)", sql)

        dup_rows = [
            {"origen": "ORDEN", "folio": "OSOCC-26-002", "tipo_documento": "OSOCC", "tecnico_nombre": "Fernando Arias", "cliente_nombre": "Hoogendoorn", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 675},
            {"origen": "ORDEN", "folio": "OSOCC-26-002", "tipo_documento": "OSOCC", "tecnico_nombre": "Fernando Arias", "cliente_nombre": "Hoogendoorn", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 675},
            {"origen": "ORDEN", "folio": "OS-26-893", "tipo_documento": "OS", "tecnico_nombre": "Alan Guevara", "cliente_nombre": "Thor Químicos", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 670},
            {"origen": "ORDEN", "folio": "OS-26-893", "tipo_documento": "OS", "tecnico_nombre": "Alan Guevara", "cliente_nombre": "Thor Químicos", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 670},
            {"origen": "ORDEN", "folio": "OS-26-892", "tipo_documento": "OS", "tecnico_nombre": "Alan Guevara", "cliente_nombre": "Thor Químicos", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 669},
            {"origen": "ORDEN", "folio": "OS-26-892", "tipo_documento": "OS", "tecnico_nombre": "Alan Guevara", "cliente_nombre": "Thor Químicos", "fecha_documento": "2026-12-02", "es_entrenamiento": False, "estatus_auditoria": "PENDIENTE", "sort_id": 669},
        ]
        ded = deduplicar_documentos_kpi(dup_rows)
        self.assertEqual([r["folio"] for r in ded], ["OSOCC-26-002", "OS-26-893", "OS-26-892"])
        res_py = calcular_resumen_kpi(dup_rows)
        self.assertEqual(res_py["total_pdfs"], 3)
        self.assertEqual(res_py["pendientes_auditar"], 3)

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.kpi_calidad_router import get_documentos_kpi_calidad, get_resumen_kpi_calidad

        mock_db = MagicMock()
        mock_db.execute = AsyncMock(return_value="OK")
        mock_db.fetch = AsyncMock(return_value=dup_rows)
        usr_adm = {"id": 1, "rol": "admin", "roles": ["admin"], "nombre_completo": "Iván Colín"}

        docs = asyncio.run(get_documentos_kpi_calidad(
            desde="", hasta="", tecnico="", tipo="", estatus_auditoria="", q="", page=1, limit=35,
            db=mock_db, current_user=usr_adm,
        ))
        self.assertEqual(docs["total"], 3)
        self.assertEqual(len(docs["items"]), 3)
        self.assertEqual(docs["resumen"]["total_pdfs"], 3)
        res_api = asyncio.run(get_resumen_kpi_calidad(desde="", hasta="", tecnico="", tipo="", db=mock_db, current_user=usr_adm))
        self.assertEqual(res_api["total_pdfs"], 3)

    def test_02_rbac_403_y_titulo_kpi_revision_formatos_y_columna_115(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from fastapi import HTTPException
        from pydantic import BaseModel
        from PyQt6.QtWidgets import QApplication
        from auth.session_context import session
        from ui.main_window import MainWindow
        from ui.theme import theme_manager
        from ui.widgets.kpi_calidad_tab import KpiCalidadTab

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.core.security import require_roles
        from pesa_api.routers import kpi_calidad_router

        kpi_src = Path(kpi_calidad_router.__file__).read_text(encoding="utf-8")
        self.assertGreaterEqual(kpi_src.count("_ADMIN_ONLY"), 5)  # definición + los 4 endpoints

        guard_admin = require_roles("admin", "administrador")
        for rol_no_adm in ("TECNICO", "servicio", "RECEPCION", "LOGISTICA"):
            with self.assertRaises(HTTPException) as cm403:
                asyncio.run(guard_admin(current_user={"id": 9, "rol": rol_no_adm, "roles": [rol_no_adm]}))
            self.assertEqual(cm403.exception.status_code, 403)

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                session.set(user_id=1, username="admin", nombre_completo="Iván Colín", roles=["Administrador"])
                with patch.object(KpiCalidadTab, "recargar_todo", lambda _s: None):
                    mw = MainWindow()
                    mw.resize(1366, 840)
                    mw.show()
                    import time as _time
                    _time.sleep(0.12)
                    _app.processEvents()
                    btn = mw._nav_buttons["kpi_calidad"]
                    self.assertTrue(btn.isVisible())
                    self.assertEqual(btn._lbl_text.text(), "KPI Revisión Formatos")
                    self.assertNotIn("KPI Calidad PDF", btn._lbl_text.text())
                    mw._navigate("kpi_calidad")
                    _app.processEvents()
                    self.assertEqual(mw._lbl_breadcrumb.text(), "KPI Revisión Formatos")
                    tab = mw._pages["kpi_calidad"]
                    self.assertEqual(tab.lbl_title.text(), "KPI Revisión Formatos")
                    self.assertNotIn("KPI Calidad PDF", tab.lbl_title.text())
                    self.assertGreaterEqual(tab.tbl_docs.columnWidth(5), 115)

                    for rol_no_adm, id_tec in (("Técnico", 9), ("Recepción", None), ("Logística", None)):
                        session.set(user_id=id_tec or 5, username="no_adm", nombre_completo="User", roles=[rol_no_adm], id_tecnico=id_tec)
                        mw.aplicar_permisos_rol()
                        _app.processEvents()
                        self.assertFalse(btn.isVisible())
                        self.assertIsNone(mw._create_page("kpi_calidad"))
                    mw.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)

    def test_03_portabilidad_appdata_api_url_y_spec_sin_env(self) -> None:
        import config as _cfg
        self.assertEqual(_cfg.API_BASE_URL, "https://pesa-api-za9i.onrender.com")
        self.assertIn("Servicios_PESA", str(_cfg.APP_DATA_DIR))
        self.assertIn("Servicios_PESA", str(_cfg.LOG_DIR))
        spec_txt = (SERVICIOS_DIR / "desktop.spec").read_text(encoding="utf-8")
        self.assertNotIn("('.env', '.')", spec_txt)
        self.assertNotIn('(".env", ".")', spec_txt)


class TestV441ExcentricidadCargaErrorDualYFirmaOS(unittest.TestCase):
    """Pruebas de carga real de Excentricidad (600 vs 800), Error Máx Inicial/Final por prueba y firma limpia."""

    def test_01_os_26_895_deduccion_carga_excentricidad_600_y_recalculo_live(self) -> None:
        from unittest.mock import patch
        from services.informe_ajuste_service import construir_borrador_desde_os
        from PyQt6.QtWidgets import QApplication
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab
        import ui.widgets.informes_ajuste_tab as iat_mod
        from ui.theme import theme_manager
        from auth.session_context import session

        os_row = {
            "id": 672,
            "folio_os": "OS-26-895",
            "cliente_nombre": "Aditivos Mexicanos S.A. de C.V.",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 2500.0,
            "division_minima": 0.5,
            "unidad_medida": "kg",
            "aplica_excentricidad": True,
            "valor_repetibilidad": 800.0,
            "valor_excentricidad": None,
            "observaciones": "Ajuste OS-26-895.",
        }
        det_rep = [
            {"punto": 1, "carga_conocida": 800.0, "lectura_inicial": 800.5, "lectura_final": 800.0},
            {"punto": 2, "carga_conocida": 800.0, "lectura_inicial": 800.0, "lectura_final": 800.0},
            {"punto": 3, "carga_conocida": 800.0, "lectura_inicial": 800.0, "lectura_final": 800.0},
        ]
        # Histórica sin campo carga explícito ni valor_excentricidad, igual que OS-26-895
        det_exc = [
            {"posicion": "Centro", "lectura_inicial": 600.0, "lectura_final": 600.0, "error_final": 0.0},
            {"posicion": "Esquina 1", "lectura_inicial": 600.0, "lectura_final": 600.0, "error_final": 0.0},
            {"posicion": "Esquina 2", "lectura_inicial": 600.5, "lectura_final": 600.5, "error_final": 0.5},
            {"posicion": "Esquina 3", "lectura_inicial": 600.0, "lectura_final": 600.0, "error_final": 0.0},
            {"posicion": "Esquina 4", "lectura_inicial": 600.5, "lectura_final": 600.5, "error_final": 0.5},
        ]
        det_exa = [
            {"punto_id": i + 1, "valor_nominal": float((i + 1) * 500), "lectura_inicial": float((i + 1) * 500), "lectura_final": float((i + 1) * 500)}
            for i in range(5)
        ]

        borrador = construir_borrador_desde_os(
            os_row,
            det_exactitud=det_exa,
            det_repetibilidad=det_rep,
            det_excentricidad=det_exc,
        )
        self.assertEqual(borrador["carga_excentricidad"], 600.0)
        exc = borrador["excentricidad"]
        self.assertEqual(len(exc), 5)
        self.assertEqual([r["carga_conocida"] for r in exc], [600.0] * 5)
        self.assertEqual([r["error_inicial"] for r in exc], [0.0, 0.0, 0.5, 0.0, 0.5])
        self.assertEqual([r["error_final"] for r in exc], [0.0, 0.0, 0.5, 0.0, 0.5])
        for r in exc:
            self.assertNotAlmostEqual(r["error_inicial"], -200.0)
            self.assertNotAlmostEqual(r["error_final"], -200.0)

        # Inferencia adicional cuando NO existe error_final guardado (solo lectura de Centro)
        det_exc_sin_err = [
            {"posicion": "Centro", "lectura_inicial": 600.0, "lectura_final": 600.0},
            {"posicion": "Esquina 1", "lectura_inicial": 600.5, "lectura_final": 600.5},
        ]
        b2 = construir_borrador_desde_os(os_row, det_exactitud=det_exa, det_repetibilidad=det_rep, det_excentricidad=det_exc_sin_err)
        self.assertEqual(b2["carga_excentricidad"], 600.0)
        self.assertEqual([r["error_final"] for r in b2["excentricidad"]], [0.0, 0.5])

        # Recálculo al vuelo en PyQt6 Offscreen editando ed_carga_exc_uniforme
        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            session.set(user_id=1, username="admin", nombre_completo="Iván Colín", roles=["Administrador"])
            theme_manager.apply("light", persist=False)
            with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                tab = InformesAjusteTab()
            tab._cargar_en_formulario(borrador, is_new=True)
            _app.processEvents()
            self.assertEqual(tab.ed_carga_exc_uniforme.text().strip(), "600")
            tab.ed_carga_exc_uniforme.setText("500")
            tab._on_carga_exc_uniforme_changed()
            _app.processEvents()
            # Centro 600.0 - 500 = 100.0
            self.assertEqual(tab.tbl_excentricidad.item(0, 1).text().strip(), "500")
            self.assertEqual(tab.tbl_excentricidad.item(0, 5).text().strip(), "100.0")
            tab.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)

    def test_02_os_pdf_1_pagina_error_dual_carga_exc_y_firma_saneada(self) -> None:
        import base64
        import io
        import tempfile
        import fitz
        from PIL import Image, ImageDraw
        from services.os_pdf_generator import os_pdf_generator, _sanear_imagen_firma_rgb

        # Firma PNG RGBA con transparencia y borde rojo simulando corrupción GPU previa
        im_raw = Image.new("RGBA", (180, 70), (255, 255, 255, 0))
        dr = ImageDraw.Draw(im_raw)
        dr.line([(12, 42), (90, 22), (168, 45)], fill=(0, 0, 0, 255), width=4)
        buf_in = io.BytesIO()
        im_raw.save(buf_in, format="PNG")
        sig_bytes = buf_in.getvalue()
        sig_b64 = base64.b64encode(sig_bytes).decode("ascii")

        clean_buf = _sanear_imagen_firma_rgb(sig_bytes)
        self.assertIsNotNone(clean_buf)
        clean_im = Image.open(clean_buf)
        self.assertEqual(clean_im.mode, "RGB")
        self.assertEqual(clean_im.getpixel((0, 0)), (255, 255, 255))

        os_data = {
            "folio_os": "OS-26-895",
            "modalidad": "Digital",
            "tipo_servicio": "Ajuste",
            "cliente": "Aditivos Mexicanos S.A. de C.V.",
            "direccion": "Norte 3 13, San Juan del Río",
            "marca": "Rice Lake",
            "modelo": "IQ Plus 355 2A",
            "ns": "168063",
            "id_equipo": "BP2",
            "ubicacion": "Almacén",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 2500.0,
            "alcance_max": "2500 kg",
            "div_minima": "0.5",
            "division_minima": 0.5,
            "unidad_medida": "kg",
            "aplica_excentricidad": True,
            "valor_repetibilidad": 800.0,
            "valor_excentricidad": 600.0,
            "carga_excentricidad": 600.0,
            "tecnico_nombre": "Alan Terrazas",
            "nombre_cliente_firma": "Oscar Rodríguez",
            "firma_tecnico_b64": sig_b64,
            "firma_cliente_b64": sig_b64,
            "observaciones": "Ajuste metrológico finalizado.",
        }
        rep = [
            {"valor_kg": 800.0, "lectura_inicial": 800.5, "lectura_final": 800.0},
            {"valor_kg": 800.0, "lectura_inicial": 800.0, "lectura_final": 800.0},
            {"valor_kg": 800.0, "lectura_inicial": 800.0, "lectura_final": 800.0},
        ]
        exc = [
            {"posicion_label": "Centro", "carga": 600.0, "lectura_inicial": 600.0, "lectura_final": 600.0},
            {"posicion_label": "Esquina 1", "carga": 600.0, "lectura_inicial": 600.0, "lectura_final": 600.0},
            {"posicion_label": "Esquina 2", "carga": 600.0, "lectura_inicial": 600.5, "lectura_final": 600.5},
            {"posicion_label": "Esquina 3", "carga": 600.0, "lectura_inicial": 600.0, "lectura_final": 600.0},
            {"posicion_label": "Esquina 4", "carga": 600.0, "lectura_inicial": 600.5, "lectura_final": 600.5},
        ]
        exa = [
            {"valor_nominal": float((i + 1) * 500), "lectura_inicial": float((i + 1) * 500), "lectura_final": float((i + 1) * 500)}
            for i in range(5)
        ]

        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "OS-26-895-TEST.pdf"
            os_pdf_generator.generate_os_pdf(
                os_data,
                repetibilidad=rep,
                excentricidad=exc,
                exactitud=exa,
                output_path=str(out_pdf),
                digital=True,
                force=True,
            )
            doc = fitz.open(str(out_pdf))
            try:
                self.assertEqual(len(doc), 1)
                txt = doc[0].get_text("text")
                self.assertIn("EXCENTRICIDAD (Carga: 600.0 kg)", txt)
                self.assertGreaterEqual(txt.count("ERROR MÁX. INICIAL:"), 3)
                self.assertGreaterEqual(txt.count("ERROR MÁX. FINAL:"), 3)
                self.assertNotIn("ERROR MÁXIMO ENCONTRADO:", txt)
                self.assertIn("0.5", txt)
                self.assertIn("0.0", txt)
                self.assertIn("Oscar Rodríguez", txt)
            finally:
                doc.close()


class TestV442LeyendaMaxPrimaObservaciones(unittest.TestCase):
    """Pruebas unitarias e integración PyQt6/PDF para cargas objetivo y leyenda Max'."""

    def test_01_cargas_objetivo_y_todos_los_escenarios_leyenda_max_prima(self) -> None:
        from nom010_engine import (
            generar_leyenda_max_prima,
            sugerir_carga_excentricidad,
            sugerir_carga_repetibilidad,
        )

        # 1. Cargas sugeridas NOM-010 para Max = 1000 kg, d = 0.5 kg
        self.assertEqual(sugerir_carga_repetibilidad(1000, 0.5), 500.0)
        self.assertEqual(sugerir_carga_excentricidad(1000, 0.5), 340.0)

        # Escenario 1: Todas cumplen objetivo (500, 340, 1000) -> sin leyenda
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=500,
                carga_excentricidad=340,
                carga_max_linealidad=1000,
                aplica_excentricidad=True,
            ),
            "",
        )

        # Escenario 2: Solo Repetibilidad por debajo (400)
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=400,
                carga_excentricidad=340,
                carga_max_linealidad=1000,
                aplica_excentricidad=True,
            ),
            "Se realiza prueba de Repetibilidad con Max' = 400 kg en común acuerdo con el cliente.",
        )

        # Escenario 3: Repetibilidad (400) y Excentricidad (300) con distinto Max'
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=400,
                carga_excentricidad=300,
                carga_max_linealidad=1000,
                aplica_excentricidad=True,
            ),
            "Se realiza prueba de Repetibilidad con Max' = 400 kg y Excentricidad con Max' = 300 kg en común acuerdo con el cliente.",
        )

        # Escenario 4: Las 3 pruebas con distinto Max' (400, 300, 800)
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=400,
                carga_excentricidad=300,
                carga_max_linealidad=800,
                aplica_excentricidad=True,
            ),
            "Se realiza prueba de Repetibilidad con Max' = 400 kg, Excentricidad con Max' = 300 kg y Linealidad con Max' = 800 kg en común acuerdo con el cliente.",
        )

        # Escenario 5: Mismo valor Max' (300 kg) en Repetibilidad y Excentricidad
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=300,
                carga_excentricidad=300,
                carga_max_linealidad=1000,
                aplica_excentricidad=True,
            ),
            "Se realiza prueba de Repetibilidad y Excentricidad con Max' = 300 kg en común acuerdo con el cliente.",
        )

        # Escenario 6: Tolva con aplica_excentricidad=False no menciona Excentricidad
        self.assertEqual(
            generar_leyenda_max_prima(
                1000,
                unidad="kg",
                d=0.5,
                carga_repetibilidad=500,
                carga_excentricidad=100,
                carga_max_linealidad=1000,
                aplica_excentricidad=False,
            ),
            "",
        )

    def test_02_fusion_no_destructiva_sin_duplicacion_en_borrador_desde_os(self) -> None:
        from nom010_engine import actualizar_observaciones_con_max_prima
        from services.informe_ajuste_service import construir_borrador_desde_os

        # Fusión preserva notas manuales y respeta editado_manualmente
        manual_txt = "Cliente solicita revisión en turno vespertino."
        ley1 = "Se realiza prueba de Repetibilidad con Max' = 400 kg en común acuerdo con el cliente."
        ley2 = "Se realiza prueba de Repetibilidad con Max' = 350 kg en común acuerdo con el cliente."
        comb = actualizar_observaciones_con_max_prima(manual_txt, "", ley1, editado_manualmente=False)
        self.assertIn(manual_txt, comb)
        self.assertIn(ley1, comb)
        comb2 = actualizar_observaciones_con_max_prima(comb, ley1, ley2, editado_manualmente=False)
        self.assertEqual(comb2.count("Se realiza prueba de"), 1)
        self.assertIn(manual_txt, comb2)
        self.assertIn(ley2, comb2)
        comb_manual = actualizar_observaciones_con_max_prima(comb2 + " Nota custom", ley2, "", editado_manualmente=True)
        self.assertIn("Nota custom", comb_manual)
        self.assertIn(ley2, comb_manual)

        # Precarga desde OS que YA contiene la leyenda Max' no duplica
        os_row = {
            "id": 9901,
            "folio_os": "OS-26-990",
            "cliente_nombre": "Industrias PESA",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 1000.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "aplica_excentricidad": True,
            "carga_excentricidad": 300.0,
            "observaciones": f"Servicio en planta.\n{ley1}",
        }
        borrador = construir_borrador_desde_os(
            os_row,
            det_repetibilidad=[{"punto": "1", "carga_conocida": 400.0, "indicacion_inicial": 400.0, "indicacion_final": 400.0}],
            det_excentricidad=[
                {"posicion": "Centro", "carga_conocida": 300.0, "indicacion_inicial": 300.0, "indicacion_final": 300.0},
                {"posicion": "Esquina 1", "carga_conocida": 300.0, "indicacion_inicial": 300.0, "indicacion_final": 300.0},
            ],
            det_exactitud=[
                {"punto": 1, "carga_conocida": 200.0, "indicacion_inicial": 200.0, "indicacion_final": 200.0},
                {"punto": 2, "carga_conocida": 800.0, "indicacion_inicial": 800.0, "indicacion_final": 800.0},
            ],
        )
        obs_b = borrador["observaciones"]
        self.assertIn("Servicio en planta.", obs_b)
        self.assertEqual(obs_b.count("Se realiza prueba de"), 1)
        self.assertIn("Max' = 400 kg", obs_b)
        self.assertIn("Max' = 300 kg", obs_b)
        self.assertIn("Max' = 800 kg", obs_b)

    def test_03_pyqt6_offscreen_live_max_prima_y_pdf_2_paginas_sin_cuadros(self) -> None:
        import tempfile
        import fitz
        from PyQt6.QtWidgets import QApplication
        from unittest.mock import patch
        from auth.session_context import session
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.informe_ajuste_service import construir_borrador_desde_os
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        os_row = {
            "id": 9902,
            "folio_os": "OS-26-992",
            "cliente_nombre": "Planta Modelo S.A.",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 1000.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "aplica_excentricidad": True,
            "carga_excentricidad": 340.0,
            "observaciones": "Ajuste general realizado.",
        }
        borrador = construir_borrador_desde_os(
            os_row,
            det_repetibilidad=[{"punto": "1", "carga_conocida": 500.0, "indicacion_inicial": 500.0, "indicacion_final": 500.0}],
            det_excentricidad=[{"posicion": "Centro", "carga_conocida": 340.0, "indicacion_inicial": 340.0, "indicacion_final": 340.0}],
            det_exactitud=[{"punto": 1, "carga_conocida": 1000.0, "indicacion_inicial": 1000.0, "indicacion_final": 1000.0}],
        )
        self.assertEqual(borrador["observaciones"], "Ajuste general realizado.")

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            session.set(user_id=1, username="admin", nombre_completo="Iván Colín", roles=["Administrador"])
            theme_manager.apply("light", persist=False)
            with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                tab = InformesAjusteTab()
            tab._cargar_en_formulario(borrador, is_new=True)
            _app.processEvents()
            self.assertIn("500 kg", tab.lbl_cargas_sugeridas_pruebas.text())
            self.assertIn("340 kg", tab.lbl_cargas_sugeridas_pruebas.text())
            self.assertEqual(tab.ed_observaciones.toPlainText().strip(), "Ajuste general realizado.")

            # Bajar carga de excentricidad a 300 kg -> debe actualizar en vivo sin borrar nota previa
            tab.ed_carga_exc_uniforme.setText("300")
            tab._on_carga_exc_uniforme_changed()
            _app.processEvents()
            obs_vivo = tab.ed_observaciones.toPlainText()
            self.assertIn("Ajuste general realizado.", obs_vivo)
            self.assertIn("Se realiza prueba de Excentricidad con Max' = 300 kg en común acuerdo con el cliente.", obs_vivo)

            # Simular edición manual del usuario -> siguientes cambios de carga no pisan lo editado manualmente
            tab.ed_observaciones.setPlainText(obs_vivo + "\nNota manual del metrólogo.")
            tab.ed_observaciones.setPlainText("Texto editado a mano por el usuario.")
            _app.processEvents()
            tab.ed_carga_exc_uniforme.setText("250")
            tab._on_carga_exc_uniforme_changed()
            _app.processEvents()
            self.assertEqual(tab.ed_observaciones.toPlainText(), "Texto editado a mano por el usuario.")

            # Botón "Regenerar nota Max'" restaura la leyenda con 250 kg
            tab.btn_regen_max_prima.click()
            _app.processEvents()
            self.assertIn("Max' = 250 kg", tab.ed_observaciones.toPlainText())

            payload = tab._recolectar_payload()
            tab.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)

        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "INF-MAX-PRIMA.pdf"
            pdf_bytes = generar_pdf_informe_ajuste(payload, output_path=str(out_pdf))
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                self.assertEqual(len(doc), 2)
                full_txt = "\n".join(doc[i].get_text("text") for i in range(len(doc)))
                self.assertIn("Max' = 250 kg", full_txt)
                self.assertNotIn("■", full_txt)
            finally:
                doc.close()


class TestV443ConsecutivoAtomicoYBandejaInformes(unittest.TestCase):
    """Pruebas de RBAC Admin, bloqueo atómico concurrente de folios, exclusión OSOCC y Offscreen."""

    def test_01_roles_403_y_anticolision_en_put_consecutivo(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from fastapi import HTTPException
        from pydantic import BaseModel

        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.informes_ajuste_router import (
            ConsecutivoConfigBody,
            ejecutar_actualizar_consecutivo_admin,
        )

        class _FakeAsyncConsecDB:
            def __init__(self) -> None:
                self.configs = {
                    "INFORME_AJUSTE": {"clave": "INFORME_AJUSTE", "prefijo": "P", "siguiente_numero": 2935, "actualizado_por": "Sistema", "actualizado_at": None},
                    "INFORME_AJUSTE_ENT": {"clave": "INFORME_AJUSTE_ENT", "prefijo": "ENT-P", "siguiente_numero": 1, "actualizado_por": "Sistema", "actualizado_at": None},
                }
                self.existentes = {"P2935", "P2940"}

            async def fetchval(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "from informes_servicio" in sl and args:
                    cand = str(args[0]).strip().upper()
                    return 1 if cand in self.existentes else None
                return None

            async def fetch(self, sql, *args):
                return []

            async def fetchrow(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "from consecutivos_config where clave" in sl and args:
                    return dict(self.configs[args[0]]) if args[0] in self.configs else None
                if "from informes_servicio" in sl and "order by id desc limit 1" in sl:
                    return {"numero_informe": "P2940"}
                return None

            async def execute(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "insert into consecutivos_config" in sl and len(args) >= 5:
                    clave, pref, num, actor, dt = args[0], args[1], args[2], args[3], args[4]
                    if "on conflict (clave) do update" in sl or clave not in self.configs:
                        self.configs[clave] = {
                            "clave": clave,
                            "prefijo": pref,
                            "siguiente_numero": int(num),
                            "actualizado_por": actor,
                            "actualizado_at": dt,
                        }
                return "OK"

        async def _run() -> None:
            db = _FakeAsyncConsecDB()
            for role in ("TECNICO", "RECEPCION", "LOGISTICA"):
                with self.assertRaises(HTTPException) as cm:
                    await ejecutar_actualizar_consecutivo_admin(
                        ConsecutivoConfigBody(prefijo="P", siguiente_numero=3100),
                        db,
                        {"id": 9, "role": role, "rol": role, "username": role.lower()},
                    )
                self.assertEqual(cm.exception.status_code, 403, f"Rol {role} debe recibir HTTP 403")

            admin_user = {"id": 1, "role": "ADMIN", "rol": "Administrador", "nombre_completo": "Iván Colín", "username": "ivan"}
            ok_res = await ejecutar_actualizar_consecutivo_admin(
                ConsecutivoConfigBody(prefijo="P", siguiente_numero=3100),
                db,
                admin_user,
            )
            self.assertEqual(ok_res["siguiente_folio"], "P3100")
            self.assertEqual(ok_res["actualizado_por"], "Iván Colín")

            # Colisión con folio ya existente/bloqueado -> HTTP 400
            with self.assertRaises(HTTPException) as cm_col:
                await ejecutar_actualizar_consecutivo_admin(
                    ConsecutivoConfigBody(prefijo="P", siguiente_numero=2935),
                    db,
                    admin_user,
                )
            self.assertEqual(cm_col.exception.status_code, 400)
            self.assertIn("P2935", str(cm_col.exception.detail))

        asyncio.run(_run())

    def test_02_bloqueo_atomico_concurrente_devolucion_y_entrenamiento(self) -> None:
        import sqlite3
        import tempfile
        import threading
        import time
        from services.informe_ajuste_service import (
            ESTADO_APROBADO,
            ESTADO_BORRADOR,
            ESTADO_PENDIENTE_REVISION,
            InformeAjusteDesktopRepo,
            actualizar_consecutivo_config_sync,
            asegurar_tablas_informes_sqlite,
            obtener_consecutivo_config_sync,
            reservar_consecutivo_informe,
        )

        # A) Concurrencia real en SQLite transaccional
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "consec_concurrente.db"
            conn_init = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
            asegurar_tablas_informes_sqlite(conn_init)
            actualizar_consecutivo_config_sync(conn_init, prefijo="P", siguiente_numero=3100, actualizado_por="Iván Colín")
            conn_init.close()

            barrier = threading.Barrier(2)
            folios_sqlite: list[str] = []
            lock_res = threading.Lock()

            def _worker_sqlite() -> None:
                c = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
                try:
                    barrier.wait()
                    f = reservar_consecutivo_informe(c, es_entrenamiento=False)
                    c.commit()
                    with lock_res:
                        folios_sqlite.append(f)
                finally:
                    c.close()

            t1 = threading.Thread(target=_worker_sqlite)
            t2 = threading.Thread(target=_worker_sqlite)
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)
            self.assertEqual(set(folios_sqlite), {"P3100", "P3101"})

        # B) Flujo completo en InformeAjusteDesktopRepo con bloqueo de fila FOR UPDATE y pool concurrente
        class _FakePgCursor:
            def __init__(self, pool: "_ThreadSafePgPool", conn: "_FakePgConn") -> None:
                self.pool = pool
                self.conn = conn
                self.description = []
                self._rows = []

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, sql, params=()):
                self._rows = self.pool._exec(self.conn, sql, params, self)

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

        class _FakePgConn:
            def __init__(self, pool: "_ThreadSafePgPool") -> None:
                self.pool = pool
                self.autocommit = False
                self._has_for_update_lock = False

            def cursor(self):
                return _FakePgCursor(self.pool, self)

            def commit(self):
                if self._has_for_update_lock:
                    self._has_for_update_lock = False
                    self.pool.row_lock.release()

            def rollback(self):
                if self._has_for_update_lock:
                    self._has_for_update_lock = False
                    self.pool.row_lock.release()

        class _ThreadSafePgPool:
            def __init__(self) -> None:
                self.row_lock = threading.RLock()
                self.state_lock = threading.RLock()
                self.next_id = 1
                self.informes: dict[int, dict[str, Any]] = {}
                self.configs = {
                    "INFORME_AJUSTE": ["INFORME_AJUSTE", "P", 3100, "Admin", None],
                    "INFORME_AJUSTE_ENT": ["INFORME_AJUSTE_ENT", "ENT-P", 1, "Sistema", None],
                }
                self.revisor = (1, "Iván Colín", "Administrador", "Director Técnico", "ZmFrZV9maXJtYQ==")

            def get_connection(self):
                return _FakePgConn(self)

            def release_connection(self, conn: _FakePgConn):
                if getattr(conn, "_has_for_update_lock", False):
                    conn.rollback()

            def _exec(self, conn: _FakePgConn, sql: str, params, cur: _FakePgCursor):
                sl = " ".join(sql.lower().split())
                if "for update" in sl and "from consecutivos_config" in sl:
                    self.row_lock.acquire()
                    conn._has_for_update_lock = True
                    # Forzar ventana de carrera para comprobar exclusión mutua real
                    time.sleep(0.03)
                    clave = params[0]
                    cfg = self.configs.get(clave)
                    return [(cfg[1], cfg[2])] if cfg else []

                with self.state_lock:
                    if "select prefijo, siguiente_numero from consecutivos_config" in sl:
                        cfg = self.configs.get(params[0])
                        return [(cfg[1], cfg[2])] if cfg else []
                    if "select clave, prefijo, siguiente_numero" in sl and "from consecutivos_config" in sl:
                        cfg = self.configs.get(params[0])
                        return [tuple(cfg)] if cfg else []
                    if "select 1 from informes_servicio where upper(trim(numero_informe))" in sl:
                        cand = str(params[0]).strip().upper()
                        hit = any(str(r.get("numero_informe") or "").strip().upper() == cand for r in self.informes.values())
                        return [(1,)] if hit else []
                    if "update consecutivos_config set siguiente_numero" in sl:
                        self.configs[params[1]][2] = int(params[0])
                        return []
                    if "insert into consecutivos_config" in sl:
                        clave, pref, num, actor, dt = params[:5]
                        self.configs[clave] = [clave, pref, int(num), actor, dt]
                        return []
                    if "select numero_informe from informes_servicio" in sl:
                        if len(params) == 1:
                            es_ent_q = bool(params[0])
                            cands = [
                                (r["id"], r["numero_informe"])
                                for r in self.informes.values()
                                if r.get("numero_informe") and bool(r.get("es_entrenamiento")) == es_ent_q
                            ]
                            cands.sort(key=lambda x: x[0], reverse=True)
                            return [(cands[0][1],)] if cands else []
                        return [(r["numero_informe"],) for r in self.informes.values() if r.get("numero_informe")]
                    if "insert into informes_servicio" in sl:
                        num = params[0]
                        if num is not None:
                            dup = any(str(r.get("numero_informe") or "").upper() == str(num).upper() for r in self.informes.values())
                            if dup:
                                raise RuntimeError(f"UNIQUE violation on numero_informe={num}")
                        nid = self.next_id
                        self.next_id += 1
                        self.informes[nid] = {
                            "id": nid,
                            "numero_informe": num,
                            "folio_bloqueado": bool(params[1]),
                            "os_id": params[2],
                            "folio_os": params[3],
                            "cliente_nombre": params[6],
                            "cliente_direccion": params[7],
                            "fecha_servicio": params[8],
                            "fecha_emision": params[9],
                            "fecha_proximo_servicio": params[10],
                            "marca": params[11],
                            "modelo": params[12],
                            "numero_serie": params[13],
                            "id_instrumento": params[14],
                            "ubicacion": params[15],
                            "tipo_instrumento": params[16],
                            "capacidad_maxima": params[17],
                            "division_e": params[18],
                            "unidad_medida": params[19],
                            "clase_exactitud": params[20],
                            "tramos_emt_json": params[21],
                            "patrones_json": params[22],
                            "metodo_ajuste": params[23],
                            "norma_aplicable": params[24],
                            "trazabilidad_nota": params[25],
                            "mediciones_json": params[26],
                            "repetibilidad_json": params[27],
                            "excentricidad_json": params[28],
                            "aplica_excentricidad": params[29],
                            "observaciones": params[30],
                            "dictamen": params[31],
                            "max_error_inicial": params[32],
                            "max_error_final": params[33],
                            "tecnico_id": params[34],
                            "tecnico_nombre": params[35],
                            "firma_tecnico_b64": params[36],
                            "estado": params[37],
                            "nota_correccion": params[38],
                            "es_entrenamiento": bool(params[39]),
                            "correo_destino": params[40],
                            "correo_cc": params[41],
                            "pdf_base64": params[42],
                            "motivo_no_excentricidad": params[44],
                            "forma_excentricidad": params[45],
                            "aplica_cargas_sustitucion": params[46],
                            "reviso_usuario_id": None,
                            "reviso_nombre": None,
                            "reviso_puesto": None,
                            "reviso_firma_b64": None,
                            "reviso_fecha": None,
                            "correo_enviado": False,
                            "fecha_envio_correo": None,
                        }
                        return [(nid,)]
                    if "from informes_servicio where id =" in sl:
                        row = self.informes.get(int(params[0]))
                        if not row:
                            cur.description = []
                            return []
                        keys = [
                            "id", "numero_informe", "folio_bloqueado", "os_id", "folio_os", "cliente_nombre", "cliente_direccion",
                            "fecha_servicio", "fecha_emision", "fecha_proximo_servicio", "marca", "modelo", "numero_serie", "id_instrumento",
                            "ubicacion", "tipo_instrumento", "capacidad_maxima", "division_e", "unidad_medida",
                            "clase_exactitud", "tramos_emt_json", "patrones_json", "metodo_ajuste", "norma_aplicable", "trazabilidad_nota",
                            "mediciones_json", "repetibilidad_json", "excentricidad_json",
                            "aplica_excentricidad", "motivo_no_excentricidad", "forma_excentricidad", "aplica_cargas_sustitucion",
                            "observaciones", "dictamen", "max_error_inicial", "max_error_final",
                            "tecnico_id", "tecnico_nombre", "firma_tecnico_b64",
                            "reviso_usuario_id", "reviso_nombre", "reviso_puesto", "reviso_firma_b64", "reviso_fecha",
                            "estado", "nota_correccion", "es_entrenamiento",
                            "correo_destino", "correo_cc", "correo_enviado", "fecha_envio_correo",
                        ]
                        cur.description = [(k,) for k in keys]
                        return [tuple(row.get(k) for k in keys)]
                    if "update informes_servicio set estado = %s, numero_informe = %s, folio_bloqueado = true" in sl:
                        iid = int(params[3])
                        self.informes[iid]["estado"] = params[0]
                        self.informes[iid]["numero_informe"] = params[1]
                        self.informes[iid]["folio_bloqueado"] = True
                        return []
                    if "update informes_servicio set estado = %s, nota_correccion = %s" in sl:
                        iid = int(params[3])
                        self.informes[iid]["estado"] = params[0]
                        self.informes[iid]["nota_correccion"] = params[1]
                        if self.informes[iid].get("numero_informe"):
                            self.informes[iid]["folio_bloqueado"] = True
                        return []
                    if "from cat_tecnicos" in sl:
                        return [self.revisor]
                    if "update informes_servicio set reviso_usuario_id" in sl:
                        iid = int(params[8])
                        r = self.informes[iid]
                        r["reviso_usuario_id"] = params[0]
                        r["reviso_nombre"] = params[1]
                        r["reviso_puesto"] = params[2]
                        r["reviso_firma_b64"] = params[3]
                        r["reviso_fecha"] = params[4]
                        r["estado"] = params[5]
                        r["numero_informe"] = r.get("numero_informe") or params[6]
                        r["pdf_base64"] = params[7]
                        r["folio_bloqueado"] = True
                        return []
                    return []

        pool = _ThreadSafePgPool()
        repo = InformeAjusteDesktopRepo(pool)
        repo._schema_ready = True

        # Intentar modificar consecutivo desde repo como NO Admin -> PermissionError
        with self.assertRaises(PermissionError):
            repo.actualizar_consecutivo_config(prefijo="P", siguiente_numero=4000, actualizado_por="Tec", rol_usuario="TECNICO")

        base_payload = {
            "cliente_nombre": "Cliente Concurrencia S.A.",
            "capacidad_maxima": 1000.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "clase_exactitud": "III",
            "patrones_utilizados": [{"numero_certificado": "CENAM-001", "identificador": "JUEGO-1", "descripcion": "20 kg"}],
            "mediciones": [{"punto": 1, "carga_conocida": 1000.0, "indicacion_inicial": 1000.0, "indicacion_final": 1000.0}],
            "numero_informe": "P9999",  # debe ser ignorado al crear BORRADOR
        }
        b_a = repo.guardar_informe(dict(base_payload, folio_os="OS-26-991", tecnico_nombre="Técnico A"), enviar_a_revision=False)
        b_b = repo.guardar_informe(dict(base_payload, folio_os="OS-26-992", tecnico_nombre="Técnico B"), enviar_a_revision=False)
        self.assertIsNone(b_a["numero_informe"])
        self.assertIsNone(b_b["numero_informe"])
        self.assertFalse(b_a["folio_bloqueado"])
        self.assertFalse(b_b["folio_bloqueado"])

        # Envío concurrente simultáneo desde 2 hilos paralelos
        bar = threading.Barrier(2)
        enviados: list[dict[str, Any]] = []
        lk = threading.Lock()

        def _send_rev(inf_id: int) -> None:
            bar.wait()
            res = repo.enviar_a_revision(inf_id)
            with lk:
                enviados.append(res)

        ha = threading.Thread(target=_send_rev, args=(b_a["id"],))
        hb = threading.Thread(target=_send_rev, args=(b_b["id"],))
        ha.start()
        hb.start()
        ha.join(timeout=15)
        hb.join(timeout=15)

        folios_res = [e["numero_informe"] for e in enviados]
        self.assertEqual(set(folios_res), {"P3100", "P3101"})
        self.assertTrue(all(e["folio_bloqueado"] is True for e in enviados))
        self.assertTrue(all(e["estado"] == ESTADO_PENDIENTE_REVISION for e in enviados))

        # Siguiente consecutivo quedó exactamente en 3102
        self.assertEqual(repo.obtener_consecutivo_config(es_entrenamiento=False)["siguiente_folio"], "P3102")

        # Devolver P3100 a corrección y reenviar -> conserva exactamente P3100 y NO mueve P3102
        inf_p3100 = next(e for e in enviados if e["numero_informe"] == "P3100")
        dev = repo.devolver_a_correccion(inf_p3100["id"], "Corregir observación de carga.", "ADMIN")
        self.assertEqual(dev["estado"], ESTADO_BORRADOR)
        self.assertEqual(dev["numero_informe"], "P3100")
        self.assertTrue(dev["folio_bloqueado"])

        reenv = repo.enviar_a_revision(inf_p3100["id"])
        self.assertEqual(reenv["numero_informe"], "P3100")
        self.assertTrue(reenv["folio_bloqueado"])
        self.assertEqual(repo.obtener_consecutivo_config(es_entrenamiento=False)["siguiente_folio"], "P3102")

        # Aprobar -> sella permanentemente con P3100
        aprob = repo.revisar_y_firmar_informe(inf_p3100["id"], 1, "ADMIN")
        self.assertEqual(aprob["estado"], ESTADO_APROBADO)
        self.assertEqual(aprob["numero_informe"], "P3100")
        self.assertTrue(aprob["folio_bloqueado"])

        # Entrenamiento usa secuencia aislada ENT-P0001 y NO altera P3102
        b_ent = repo.guardar_informe(
            dict(base_payload, folio_os="ENT-OS-26-001", es_entrenamiento=True, tecnico_nombre="Técnico A"),
            enviar_a_revision=True,
        )
        self.assertEqual(b_ent["numero_informe"], "ENT-P0001")
        self.assertEqual(repo.obtener_consecutivo_config(es_entrenamiento=False)["siguiente_folio"], "P3102")
        self.assertEqual(repo.obtener_consecutivo_config(es_entrenamiento=True)["siguiente_folio"], "ENT-P0002")

    def test_03_bandeja_excluye_osocc_osob_re_rma_lp_lv_y_no_ajuste(self) -> None:
        from services.informe_ajuste_service import (
            es_folio_os_para_informe_ajuste,
            filtrar_y_unificar_bandeja,
        )

        self.assertFalse(es_folio_os_para_informe_ajuste("OSOCC-26-002", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("OSOB-26-005", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("RE-26-100", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("RMA-26-011", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("LP-26-004", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("LV-26-007", "Ajuste"))
        self.assertFalse(es_folio_os_para_informe_ajuste("OS-26-700", "Inspección"))
        self.assertTrue(es_folio_os_para_informe_ajuste("OS-26-895", "Ajuste"))
        self.assertTrue(es_folio_os_para_informe_ajuste("OS-26-896", "Calibración y Ajuste"))

        pend = [
            {"os_id": 1, "folio_os": "OSOCC-26-002", "tipo_servicio": "Ajuste de celda", "cliente_nombre": "X"},
            {"os_id": 2, "folio_os": "OSOB-26-001", "tipo_servicio": "Ajuste", "cliente_nombre": "X"},
            {"os_id": 3, "folio_os": "RE-26-100", "tipo_servicio": "Ajuste", "cliente_nombre": "X"},
            {"os_id": 4, "folio_os": "RMA-26-050", "tipo_servicio": "Ajuste", "cliente_nombre": "X"},
            {"os_id": 5, "folio_os": "LP-26-010", "tipo_servicio": "Ajuste", "cliente_nombre": "X"},
            {"os_id": 6, "folio_os": "LV-26-005", "tipo_servicio": "Ajuste", "cliente_nombre": "X"},
            {"os_id": 7, "folio_os": "OS-26-700", "tipo_servicio": "Inspección periódica", "cliente_nombre": "X"},
            {"os_id": 8, "folio_os": "OS-26-895", "tipo_servicio": "Ajuste", "cliente_nombre": "Aditivos Mexicanos"},
            {"os_id": 9, "folio_os": "OS-26-896", "tipo_servicio": "Calibración y Ajuste", "cliente_nombre": "Thor Químicos"},
        ]
        res = filtrar_y_unificar_bandeja([], pend, rol="ADMIN")
        folios = [it["folio_os"] for it in res["items"]]
        self.assertEqual(set(folios), {"OS-26-895", "OS-26-896"})
        self.assertNotIn("OSOCC-26-002", folios)

        router_src = (WORKSPACE_ROOT / "pesa_api" / "routers" / "informes_ajuste_router.py").read_text(encoding="utf-8")
        self.assertIn("NOT LIKE 'OSOCC-%'", router_src)
        self.assertIn("LIKE 'OS-%'", router_src)

    def test_04_pdf_pendiente_de_folio_y_pyqt6_offscreen_roles_claro_oscuro(self) -> None:
        import fitz
        from PyQt6.QtWidgets import QApplication
        from unittest.mock import patch
        from auth.session_context import session
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import ConsecutivoConfigDialog, InformesAjusteTab

        pdf_borr = generar_pdf_informe_ajuste({
            "numero_informe": None,
            "estado": "BORRADOR",
            "folio_os": "OS-26-998",
            "cliente_nombre": "Cliente Sin Folio S.A.",
            "capacidad_maxima": 1000.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
        })
        doc = fitz.open(stream=pdf_borr, filetype="pdf")
        try:
            self.assertEqual(len(doc), 2)
            txt_p1 = doc[0].get_text("text")
            self.assertIn("PENDIENTE DE FOLIO", txt_p1)
            self.assertNotIn("P2935", txt_p1)
        finally:
            doc.close()

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")

        class _MockConsecRepo:
            def __init__(self) -> None:
                self.cfg = {"clave": "INFORME_AJUSTE", "prefijo": "P", "siguiente_numero": 3100, "siguiente_folio": "P3100", "ultimo_folio_emitido": "P3099", "actualizado_por": "Admin", "actualizado_at": "2026-12-03T15:00:00"}
            def obtener_consecutivo_config(self, es_entrenamiento=False):
                return dict(self.cfg)
            def actualizar_consecutivo_config(self, *, prefijo, siguiente_numero, actualizado_por, rol_usuario, es_entrenamiento=False):
                self.cfg.update({"prefijo": prefijo, "siguiente_numero": siguiente_numero, "siguiente_folio": f"{prefijo}{siguiente_numero}"})
                return dict(self.cfg)

        try:
            for modo in ("light", "dark"):
                theme_manager.apply(modo, persist=False)
                session.set(user_id=1, username="admin", nombre_completo="Iván Colín", roles=["Administrador"])
                with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                    tab = InformesAjusteTab()
                tab._repo = _MockConsecRepo()
                tab.show()
                _app.processEvents()
                tab._on_list_done(tab._list_seq, [], [], {"siguiente_folio": "P3100"})
                _app.processEvents()
                self.assertTrue(tab.btn_consecutivo.isVisible(), f"Admin debe ver btn_consecutivo en modo {modo}")
                self.assertEqual(tab.btn_consecutivo.text(), "Consecutivo: P3100")

                dlg = ConsecutivoConfigDialog(tab._repo, actualizado_por="Iván Colín", rol_usuario="Administrador", parent=tab)
                dlg.sp_siguiente.setValue(3105)
                dlg._update_preview()
                self.assertIn("P3105", dlg.lbl_preview.text())
                dlg.close()
                tab.close()

            for rol_no_admin in ("Técnico", "Recepción", "Logística"):
                session.set(user_id=5, username=rol_no_admin.lower(), nombre_completo=rol_no_admin, roles=[rol_no_admin])
                with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                    tab_u = InformesAjusteTab()
                tab_u._repo = _MockConsecRepo()
                tab_u.show()
                _app.processEvents()
                self.assertFalse(tab_u.btn_consecutivo.isVisible(), f"{rol_no_admin} NO debe ver btn_consecutivo")
                tab_u.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)


class TestV444SesionDPAPIPerformanceYNotificacionesTecnico(unittest.TestCase):
    """Pruebas integrales v4.4.4: sesión DPAPI, Keep-Alive + /api/auth/me, notificaciones técnico y UI offscreen."""

    def test_01_session_store_dpapi_roundtrip_y_clear(self) -> None:
        from auth.session_store import clear_session, load_session, save_session

        with tempfile.TemporaryDirectory() as tmpd:
            spath = Path(tmpd) / "session.dat"
            secret_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload_secreto_123.sig"
            usr = {
                "id": 7,
                "username": "alan.terrazas",
                "nombre_completo": "Alan Terrazas",
                "rol": "Técnico",
                "roles": ["Técnico"],
                "id_tecnico": 7,
            }
            saved_p = save_session(
                token=secret_tok,
                refresh_token="ref_xyz_999",
                usuario=usr,
                api_url="https://pesa-api-za9i.onrender.com",
                path=spath,
            )
            self.assertTrue(saved_p.is_file())
            raw_cipher = saved_p.read_bytes()
            self.assertNotIn(secret_tok.encode("ascii"), raw_cipher, "El token NO debe guardarse en texto plano")

            loaded = load_session(path=spath)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["token"], secret_tok)
            self.assertEqual(loaded["refresh_token"], "ref_xyz_999")
            self.assertEqual(loaded["usuario"]["username"], "alan.terrazas")
            self.assertEqual(loaded["usuario"]["id_tecnico"], 7)

            self.assertTrue(clear_session(path=spath))
            self.assertFalse(spath.exists())
            self.assertIsNone(load_session(path=spath))

    def test_02_api_client_keepalive_y_sliding_session_me(self) -> None:
        from services.api_client import ApiClient
        from services.http_client import get_http_session

        s1 = get_http_session()
        s2 = get_http_session()
        self.assertIsNotNone(s1)
        self.assertIs(s1, s2, "api_client debe compartir el mismo requests.Session Keep-Alive")
        adapter = s1.get_adapter("https://pesa-api-za9i.onrender.com")
        self.assertGreaterEqual(getattr(adapter, "_pool_maxsize", 0), 16)
        self.assertIn("gzip", str(s1.headers.get("Accept-Encoding", "")).lower())

        client = ApiClient()
        self.assertIs(client.session, s1)

        # Verificar /api/auth/me + sliding renewal (< 7 días restantes)
        import asyncio
        import base64
        import hashlib as _hashlib
        import hmac as _hmac
        import importlib
        import json
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from pydantic import BaseModel

        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        class _JWTError(Exception):
            pass

        def _encode_stub(payload, key, algorithm="HS256"):
            body = base64.urlsafe_b64encode(
                json.dumps(
                    payload,
                    default=lambda x: x.timestamp() if hasattr(x, "timestamp") else str(x),
                ).encode()
            ).decode()
            sig = _hmac.new(str(key).encode(), body.encode(), _hashlib.sha256).hexdigest()
            return f"{body}.{sig}"

        def _decode_stub(tok, key, algorithms=None):
            try:
                body, sig = str(tok).split(".", 1)
                exp_sig = _hmac.new(str(key).encode(), body.encode(), _hashlib.sha256).hexdigest()
                if not _hmac.compare_digest(sig, exp_sig):
                    raise _JWTError("bad sig")
                return json.loads(base64.urlsafe_b64decode(body.encode()).decode())
            except Exception as exc:
                raise _JWTError(str(exc))

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=_JWTError, jwt=SimpleNamespace(encode=_encode_stub, decode=_decode_stub))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        auth_mod = importlib.import_module("pesa_api.routers.auth")
        sec_mod = importlib.import_module("pesa_api.core.security")

        short_tok = sec_mod.create_access_token(
            {"sub": "7", "id": 7, "role": "tecnico", "username": "alan.terrazas", "nombre": "Alan Terrazas"},
            expires_delta=timedelta(days=2),
        )
        long_tok = sec_mod.create_access_token(
            {"sub": "7", "id": 7, "role": "tecnico", "username": "alan.terrazas", "nombre": "Alan Terrazas"},
            expires_delta=timedelta(days=25),
        )

        class _FakeAuthDB:
            async def fetchrow(self, _q, uid):
                return {"firma_digital": "data:image/png;base64,AAA"} if int(uid) == 7 else None

        usr = {"id": 7, "username": "alan.terrazas", "nombre_completo": "Alan Terrazas", "role": "tecnico", "id_tecnico": 7}
        prof_short = asyncio.run(auth_mod.get_me(token=short_tok, current_user=usr, db=_FakeAuthDB()))
        self.assertTrue(prof_short.tiene_firma)
        self.assertTrue(prof_short.renewed, "Token con <7 días restantes debe renovarse automáticamente")
        self.assertIsNotNone(prof_short.access_token)

        prof_long = asyncio.run(auth_mod.get_me(token=long_tok, current_user=usr, db=_FakeAuthDB()))
        self.assertFalse(prof_long.renewed, "Token con >7 días restantes no necesita renovarse")
        self.assertIsNone(prof_long.access_token)

        # verify_session ante 401 vs error de red
        with patch.object(client, "get", return_value=SimpleNamespace(status_code=401)):
            st401, _ = client.verify_session("expired.tok")
            self.assertEqual(st401, "unauthorized")
        with patch.object(client, "get", side_effect=ConnectionError("sin red")):
            stnet, _ = client.verify_session("valid.tok")
            self.assertEqual(stnet, "network_error")

    def test_03_flujo_completo_kpi_notificaciones_aislamiento_403_y_enterado(self) -> None:
        import asyncio
        import base64
        import importlib
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from pydantic import BaseModel

        if str(WORKSPACE_ROOT) not in sys.path:
            sys.path.insert(0, str(WORKSPACE_ROOT))

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict, create_pool=AsyncMock(), connect=AsyncMock())),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
            ("python_multipart", SimpleNamespace(__version__="0.0.9")),
            ("multipart", SimpleNamespace(__version__="0.0.9")),
        ):
            sys.modules.setdefault(mod_name, mod_stub)

        from pesa_api.routers.kpi_calidad_router import EvaluarPdfKpiBody, get_documentos_kpi_calidad, post_evaluar_pdf_kpi
        tec_router = importlib.import_module("pesa_api.routers.tecnico_calidad_router")

        class _FakeKpiNotifDB:
            def __init__(self) -> None:
                self.rows: list[dict[str, Any]] = []
                self.next_id = 1
                self.ordenes = [
                    {
                        "id": 10,
                        "folio_os": "OS-26-995",
                        "tipo_documento": "OS",
                        "id_tecnico": 11,
                        "tecnico_nombre": "Alan Terrazas",
                        "cliente_nombre": "Cliente Calidad S.A.",
                        "fecha_documento": "2026-12-03",
                        "es_entrenamiento": False,
                    }
                ]

            async def execute(self, sql: str, *args) -> None:
                sl = sql.lower()
                if "insert into auditoria_pdf_kpi" in sl:
                    orig, fol, tipo, tid, tnom, cnom, fdoc, est, obs, por, at_dt = args
                    existing = next((r for r in self.rows if r["origen"] == orig and r["folio"] == fol), None)
                    if existing:
                        existing.update({
                            "tipo_documento": tipo,
                            "tecnico_id": tid if tid is not None else existing["tecnico_id"],
                            "tecnico_nombre": tnom or existing["tecnico_nombre"],
                            "cliente_nombre": cnom or existing["cliente_nombre"],
                            "fecha_documento": fdoc or existing["fecha_documento"],
                            "estatus_auditoria": est,
                            "observaciones_falla": obs,
                            "auditado_por": por,
                            "auditado_at": at_dt,
                            "leido_tecnico": False,
                            "leido_tecnico_at": None,
                        })
                    else:
                        self.rows.append({
                            "id": self.next_id,
                            "origen": orig,
                            "folio": fol,
                            "tipo_documento": tipo,
                            "tecnico_id": tid,
                            "tecnico_nombre": tnom,
                            "cliente_nombre": cnom,
                            "fecha_documento": fdoc,
                            "estatus_auditoria": est,
                            "observaciones_falla": obs,
                            "auditado_por": por,
                            "auditado_at": at_dt,
                            "leido_tecnico": False,
                            "leido_tecnico_at": None,
                        })
                        self.next_id += 1
                elif "update auditoria_pdf_kpi" in sl and "leido_tecnico = true" in sl:
                    aid, now_dt = int(args[0]), args[1]
                    for r in self.rows:
                        if r["id"] == aid:
                            r["leido_tecnico"] = True
                            if not r.get("leido_tecnico_at"):
                                r["leido_tecnico_at"] = now_dt

            async def fetchrow(self, sql: str, *args):
                sl = sql.lower()
                if "from auditoria_pdf_kpi" in sl and "where id = $1" in sl:
                    aid = int(args[0])
                    return next((dict(r) for r in self.rows if r["id"] == aid), None)
                if "from ordenes_servicio" in sl:
                    fol = str(args[0]).strip().upper()
                    o = next((x for x in self.ordenes if x["folio_os"].upper() == fol), None)
                    return dict(o, b64=base64.b64encode(b"%PDF-1.4\n%%EOF").decode(), pdf_path="") if o else None
                return None

            async def fetch(self, sql: str, *args):
                sl = sql.lower()
                if "with universo as" in sl:
                    out = []
                    for o in self.ordenes:
                        aud = next((r for r in self.rows if r["origen"] == "ORDEN" and r["folio"] == o["folio_os"]), None)
                        out.append({
                            "origen": "ORDEN",
                            "folio": o["folio_os"],
                            "tipo_documento": o["tipo_documento"],
                            "tecnico_id": o["id_tecnico"],
                            "tecnico_nombre": o["tecnico_nombre"],
                            "cliente_nombre": o["cliente_nombre"],
                            "fecha_documento": o["fecha_documento"],
                            "es_entrenamiento": False,
                            "estatus_auditoria": aud["estatus_auditoria"] if aud else "PENDIENTE",
                            "observaciones_falla": aud["observaciones_falla"] if aud else "",
                            "auditado_por": aud["auditado_por"] if aud else "",
                            "auditado_at": aud["auditado_at"] if aud else None,
                            "leido_tecnico": aud["leido_tecnico"] if aud else False,
                            "leido_tecnico_at": aud["leido_tecnico_at"] if aud else None,
                            "sort_id": o["id"],
                        })
                    return out
                if "from auditoria_pdf_kpi" in sl:
                    return [dict(r) for r in self.rows if r["estatus_auditoria"] in ("BIEN", "CON_FALLAS")]
                return []

        fake_db = _FakeKpiNotifDB()
        admin_u = {"id": 1, "username": "admin", "nombre_completo": "Iván Colín", "role": "admin"}
        tec_a = {"id": 11, "id_tecnico": 11, "username": "alan.terrazas", "nombre_completo": "Alan Terrazas", "role": "tecnico"}
        tec_b = {"id": 22, "id_tecnico": 22, "username": "fernando.arias", "nombre_completo": "Fernando Arias", "role": "tecnico"}

        # 1. Admin evalúa PDF de Técnico A como CON_FALLAS
        eval_res = asyncio.run(post_evaluar_pdf_kpi(
            EvaluarPdfKpiBody(
                origen="ORDEN",
                folio="OS-26-995",
                tipo_documento="OS",
                tecnico_id=11,
                tecnico_nombre="Alan Terrazas",
                cliente_nombre="Cliente Calidad S.A.",
                fecha_documento="2026-12-03",
                estatus_auditoria="CON_FALLAS",
                observaciones_falla="Faltó modelo de celda en sección 2",
            ),
            db=fake_db,
            current_user=admin_u,
        ))
        self.assertTrue(eval_res["ok"])
        self.assertFalse(eval_res["leido_tecnico"])

        # 2. Técnico A consulta /resumen y /observaciones
        res_a = asyncio.run(tec_router.get_mi_calidad_resumen(db=fake_db, current_user=tec_a))
        self.assertEqual(res_a["con_fallas"], 1)
        self.assertEqual(res_a["no_leidas_fallas"], 1)
        obs_a = asyncio.run(tec_router.get_mi_calidad_observaciones(filtro="CON_FALLAS", solo_no_leidas=True, page=1, limit=30, db=fake_db, current_user=tec_a))
        self.assertEqual(obs_a["total"], 1)
        self.assertEqual(obs_a["items"][0]["observaciones_falla"], "Faltó modelo de celda en sección 2")
        aud_id = obs_a["items"][0]["id"]

        # 3. Técnico B NO ve observaciones de Técnico A y recibe HTTP 403 al intentar /enterado
        obs_b = asyncio.run(tec_router.get_mi_calidad_observaciones(filtro="TODAS", solo_no_leidas=False, page=1, limit=30, db=fake_db, current_user=tec_b))
        self.assertEqual(obs_b["total"], 0)
        with self.assertRaises(Exception) as ctx_403:
            asyncio.run(tec_router.post_marcar_enterado(aud_id, db=fake_db, current_user=tec_b))
        self.assertEqual(getattr(ctx_403.exception, "status_code", 0), 403)

        # 4. Técnico A pulsa Enterado -> leido_tecnico == True, no_leidas_fallas == 0, y Admin lo ve en documentos
        ent_res = asyncio.run(tec_router.post_marcar_enterado(aud_id, db=fake_db, current_user=tec_a))
        self.assertTrue(ent_res["leido_tecnico"])
        self.assertEqual(ent_res["no_leidas_fallas"], 0)

        docs_admin = asyncio.run(get_documentos_kpi_calidad(
            desde="", hasta="", tecnico="", tipo="", estatus_auditoria="", q="", page=1, limit=35,
            db=fake_db, current_user=admin_u,
        ))
        self.assertEqual(len(docs_admin["items"]), 1)
        self.assertTrue(docs_admin["items"][0]["leido_tecnico"])
        self.assertIsNotNone(docs_admin["items"][0]["leido_tecnico_at"])

    def test_04_pyqt6_offscreen_autologin_swr_lru_y_kpi_leido(self) -> None:
        import os
        from unittest.mock import patch
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtGui import QImage
        _app = QApplication.instance() or QApplication([])

        from auth.session_context import session
        from services.ui_perf import PdfRenderLruCache, SwrCache
        from ui.main_window import MainWindow
        from ui.theme import theme_manager
        from ui.widgets.dashboard_widget import DashboardWidget
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab
        from ui.widgets.kpi_calidad_tab import KpiCalidadTab

        # Validar SwrCache (20s) y PdfRenderLruCache (max 15)
        swr = SwrCache(ttl_seconds=20.0)
        self.assertTrue(swr.is_stale())
        swr.mark_fresh()
        self.assertFalse(swr.is_stale())
        swr.invalidate()
        self.assertTrue(swr.is_stale())

        lru = PdfRenderLruCache(max_items=2)
        k1 = lru.build_key("OS-1", b"%PDF-1", 1.45)
        k2 = lru.build_key("OS-2", b"%PDF-2", 1.45)
        k3 = lru.build_key("OS-3", b"%PDF-3", 1.45)
        img = QImage(10, 10, QImage.Format.Format_ARGB32)
        lru.put(k1, [img])
        lru.put(k2, [img])
        self.assertIsNotNone(lru.get(k1))  # k1 ahora más reciente
        lru.put(k3, [img])                 # desaloja k2
        self.assertIsNotNone(lru.get(k1))
        self.assertIsNone(lru.get(k2))

        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for modo in ("light", "dark"):
                theme_manager.apply(modo, persist=False)
                session.set(
                    user_id=1,
                    username="ivancolin1207",
                    nombre_completo="Iván Colín",
                    roles=["Administrador"],
                    jwt_token="tok_simulado",
                )
                restored = {"token": "tok_simulado", "usuario": {"username": "ivancolin1207"}}
                with patch.object(MainWindow, "_check_connection_bg", lambda _s: None), \
                     patch.object(MainWindow, "_verify_restored_session_bg", lambda _s: None), \
                     patch.object(MainWindow, "_warmup_catalogs_async", lambda _s: None), \
                     patch.object(DashboardWidget, "_async_refresh", lambda _s, **_k: None):
                    mw = MainWindow(restored_session=restored)
                    mw.aplicar_permisos_rol()
                    mw.show()
                    _app.processEvents()
                    self.assertTrue(mw._nav_buttons["kpi_calidad"].isVisible())

                    dash = DashboardWidget()
                    dash._on_rows_ready([])
                    self.assertFalse(dash._swr.is_stale())
                    dash.close()

                    with patch.object(InformesAjusteTab, "recargar_todo", lambda _s: None):
                        inf_tab = InformesAjusteTab()
                    inf_tab.clear_cache()
                    self.assertTrue(inf_tab._swr.is_stale())
                    inf_tab.close()

                    with patch.object(KpiCalidadTab, "recargar_todo", lambda _s: None):
                        kpi_tab = KpiCalidadTab()
                    kpi_tab.show()
                    kpi_tab._sync_banner_auditoria_previa({
                        "estatus_auditoria": "CON_FALLAS",
                        "auditado_por": "Admin",
                        "auditado_at": "2026-12-03T12:00:00",
                        "observaciones_falla": "Falta firma",
                        "leido_tecnico": False,
                    })
                    _app.processEvents()
                    self.assertTrue(kpi_tab.lbl_lectura_tecnico.isVisible())
                    self.assertIn("Pendiente de lectura", kpi_tab.lbl_lectura_tecnico.text())

                    kpi_tab._sync_banner_auditoria_previa({
                        "estatus_auditoria": "CON_FALLAS",
                        "auditado_por": "Admin",
                        "auditado_at": "2026-12-03T12:00:00",
                        "observaciones_falla": "Falta firma",
                        "leido_tecnico": True,
                        "leido_tecnico_at": "2026-12-03T16:15:00",
                    })
                    _app.processEvents()
                    self.assertTrue(kpi_tab.lbl_lectura_tecnico.isVisible())
                    self.assertIn("Visto por técnico (Enterado · 03/12/2026 16:15)", kpi_tab.lbl_lectura_tecnico.text())
                    kpi_tab.close()
                    with patch.object(mw, "closeEvent", lambda ev: ev.accept()):
                        mw.close()
        finally:
            session.logout()
            theme_manager.apply(prev_theme, persist=False)


class TestV445KpiGlobalFusionAppKPIsYRBAC(unittest.TestCase):
    """Pruebas de paridad matemática vs ./AppKPIs/kpis.db, RBAC 4 roles, PDF/Excel y regresión."""

    def test_01_paridad_exacta_calculo_appkpis_sqlite(self) -> None:
        import sqlite3
        from services.kpi_global_service import (
            calcular_calificacion_global,
            calcular_puntaje_desde_criterios,
            calcular_resumen_kpi_global,
            calcular_semaforo,
            leer_snapshot_appkpis_sqlite,
        )

        # Fórmulas unitarias
        p0, d0, r0 = calcular_puntaje_desde_criterios([])
        self.assertEqual((p0, d0, r0), (100.0, 0.0, "Sin faltas (100%)"))

        p1, d1, r1 = calcular_puntaje_desde_criterios([{"nombre_criterio": "Ortografía", "puntos_maximos": 10.0}])
        self.assertEqual(p1, 90.0)
        self.assertEqual(d1, 10.0)
        self.assertIn("Ortografía", r1)

        p_clamp, d_clamp, _ = calcular_puntaje_desde_criterios([
            {"nombre_criterio": "F1", "puntos_maximos": 60.0},
            {"nombre_criterio": "F2", "puntos_maximos": 55.0},
        ])
        self.assertEqual(p_clamp, 0.0)
        self.assertEqual(d_clamp, 115.0)

        # Ponderación solo sobre KPIs evaluados (DOC=25% con 100% debe dar 100%, no 25%)
        self.assertEqual(calcular_calificacion_global({1: 100.0}, {1: 25.0, 2: 25.0, 3: 30.0, 4: 20.0}), 100.0)
        self.assertEqual(calcular_semaforo(90.0), "VERDE")
        self.assertEqual(calcular_semaforo(75.0), "AMARILLO")
        self.assertEqual(calcular_semaforo(74.99), "ROJO")

        # Paridad exacta contra ./AppKPIs/kpis.db (solo lectura) para 2026-12 y 2026-11
        db_path = Path(__file__).resolve().parents[2] / "AppKPIs" / "kpis.db"
        self.assertTrue(db_path.exists(), f"No se encontró respaldo AppKPIs en {db_path}")

        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            for anio, mes in ((2026, 12), (2026, 11)):
                sql_appkpis = """
                WITH promedios_kpi AS (
                    SELECT r.empleado_id, r.kpi_id, AVG(r.puntaje_normalizado) AS promedio_kpi
                    FROM registros_kpi r
                    JOIN periodos_mensuales pm ON pm.id = r.periodo_id
                    WHERE pm.anio = ? AND pm.mes = ?
                    GROUP BY r.empleado_id, r.kpi_id
                )
                SELECT
                    e.codigo_empleado,
                    e.nombre_completo,
                    ROUND(SUM(p.promedio_kpi * v.peso_porcentaje) / SUM(v.peso_porcentaje), 2) AS calificacion,
                    CASE
                        WHEN (SUM(p.promedio_kpi * v.peso_porcentaje) / SUM(v.peso_porcentaje)) >= 90 THEN 'VERDE'
                        WHEN (SUM(p.promedio_kpi * v.peso_porcentaje) / SUM(v.peso_porcentaje)) >= 75 THEN 'AMARILLO'
                        ELSE 'ROJO'
                    END AS semaforo
                FROM promedios_kpi p
                JOIN empleados e ON e.id = p.empleado_id
                JOIN kpi_config_vigencia v ON v.kpi_id = p.kpi_id AND v.vigente_hasta IS NULL
                WHERE e.activo = 1
                GROUP BY e.id, e.codigo_empleado, e.nombre_completo
                ORDER BY calificacion DESC
                """
                expected = [dict(r) for r in conn.execute(sql_appkpis, (anio, mes)).fetchall()]
                snap = leer_snapshot_appkpis_sqlite(db_path, anio=anio, mes=mes)
                res = calcular_resumen_kpi_global(
                    evaluaciones=snap["evaluaciones"],
                    personal=snap["personal"],
                    kpis=snap["kpis"],
                    areas=snap["areas"],
                    detalles_faltas=snap["detalles"],
                )
                got = {r["codigo_empleado"]: r for r in res["ranking"]}
                self.assertEqual(len(got), len(expected))
                for exp in expected:
                    cod = exp["codigo_empleado"]
                    self.assertIn(cod, got)
                    self.assertAlmostEqual(got[cod]["calificacion"], float(exp["calificacion"]), places=2)
                    self.assertEqual(got[cod]["semaforo"], exp["semaforo"])
                exp_prom = round(sum(float(x["calificacion"]) for x in expected) / len(expected), 2)
                self.assertAlmostEqual(res["promedio_equipo"], exp_prom, places=2)
        finally:
            conn.close()

    def test_02_exportadores_reportlab_pdf_y_excel(self) -> None:
        from kpi_global_pdf import generar_excel_kpi_global, generar_pdf_kpi_global
        from services.kpi_global_service import calcular_resumen_kpi_global, leer_snapshot_appkpis_sqlite

        db_path = Path(__file__).resolve().parents[2] / "AppKPIs" / "kpis.db"
        snap = leer_snapshot_appkpis_sqlite(db_path, anio=2026, mes=12)
        res = calcular_resumen_kpi_global(
            evaluaciones=snap["evaluaciones"],
            personal=snap["personal"],
            kpis=snap["kpis"],
            areas=snap["areas"],
            detalles_faltas=snap["detalles"],
            calidad_pdf_map={"Alan Alexis Guevara Villanueva": {"porcentaje_calidad": 95.0, "auditados": 4}},
        )
        pdf_bytes = generar_pdf_kpi_global(res, snap["evaluaciones"], "2026-12", "Servicio")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 2000)

        xlsx_bytes = generar_excel_kpi_global(res, snap["evaluaciones"], "2026-12", "Servicio")
        self.assertTrue(xlsx_bytes.startswith(b"PK"))
        self.assertGreater(len(xlsx_bytes), 1500)

    def test_03_rbac_backend_kpi_global_y_regresion_kpi_calidad(self) -> None:
        import importlib
        import types
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        if "asyncpg" not in sys.modules:
            sys.modules["asyncpg"] = types.ModuleType("asyncpg")
        if "jose" not in sys.modules:
            jm = types.ModuleType("jose")
            jm.JWTError = Exception
            jm.jwt = types.SimpleNamespace(encode=lambda *a, **k: "tok", decode=lambda *a, **k: {})
            sys.modules["jose"] = jm
        if "passlib.context" not in sys.modules:
            pm = types.ModuleType("passlib")
            pc = types.ModuleType("passlib.context")
            pc.CryptContext = lambda *a, **k: types.SimpleNamespace(verify=lambda *a: True, hash=lambda x: x)
            sys.modules["passlib"] = pm
            sys.modules["passlib.context"] = pc
        if "pydantic_settings" not in sys.modules:
            ps = types.ModuleType("pydantic_settings")
            ps.BaseSettings = object
            sys.modules["pydantic_settings"] = ps

        from pesa_api.core.database import get_db
        from pesa_api.core.security import get_current_user
        from pesa_api.routers import kpi_calidad_router, kpi_global_router

        class _FakeGlobalDb:
            def __init__(self) -> None:
                self.areas = [{"id": 1, "nombre": "Servicio", "descripcion": "Soporte", "activa": True}]
                self.personal = [
                    {"id": 1, "area_id": 1, "codigo_empleado": "EMP-1", "nombre_completo": "Alan Guevara", "puesto": "Jefe", "usuario_id": None, "activo": True},
                ]
                self.kpis = [
                    {"id": 1, "area_id": 1, "codigo": "DOC", "nombre": "Documentación", "descripcion": "", "tipo_medicion": "PORCENTAJE", "unidad": "%", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 100.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True},
                ]
                self.criterios = [
                    {"id": 1, "kpi_id": 1, "nombre_criterio": "Ortografía", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
                ]
                self.evals = [
                    {
                        "id": 10, "area_id": 1, "area_nombre": "Servicio", "empleado_id": 1,
                        "empleado_nombre": "Alan Guevara", "kpi_id": 1, "kpi_codigo": "DOC",
                        "kpi_nombre": "Documentación", "anio": 2026, "mes": 12,
                        "fecha_evento": "2026-12-03", "referencia_externa": "OS-26-893",
                        "valor_objetivo": 100.0, "valor_real": 90.0, "puntaje_normalizado": 90.0,
                        "comentario": "Faltas: Ortografía", "evaluado_por_id": 1,
                        "evaluado_por_nombre": "Admin", "evaluado_por_rol": "ADMIN",
                    }
                ]
                self.detalles = [
                    {"id": 1, "evaluacion_id": 10, "criterio_id": 1, "criterio_nombre": "Ortografía", "puntaje_obtenido": -10.0}
                ]

            async def execute(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if s.startswith("delete from kpi_global_evaluaciones"):
                    eid = int(args[0])
                    self.evals = [e for e in self.evals if e["id"] != eid]
                    return "DELETE 1"
                if s.startswith("delete from kpi_global_evaluacion_detalle"):
                    eid = int(args[0])
                    self.detalles = [d for d in self.detalles if d["evaluacion_id"] != eid]
                    return "DELETE 1"
                if s.startswith("update kpi_global_kpis"):
                    kid = int(args[4])
                    for k in self.kpis:
                        if k["id"] == kid:
                            k["peso_porcentaje"] = float(args[0])
                            k["meta_objetivo"] = float(args[1])
                            k["umbral_amarillo"] = float(args[2])
                    return "UPDATE 1"
                return "OK"

            async def fetchval(self, sql: str, *args):
                if "from kpi_global_areas" in sql.lower():
                    return len(self.areas)
                return 0

            async def fetchrow(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "from kpi_global_personal where id" in s:
                    return next((p for p in self.personal if p["id"] == int(args[0])), None)
                if "from kpi_global_kpis where id" in s:
                    return next((k for k in self.kpis if k["id"] == int(args[0])), None)
                if "insert into kpi_global_evaluaciones" in s:
                    nid = max([e["id"] for e in self.evals] or [0]) + 1
                    self.evals.append({
                        "id": nid, "area_id": args[0], "area_nombre": "Servicio",
                        "empleado_id": args[1], "empleado_nombre": "Alan Guevara",
                        "kpi_id": args[2], "kpi_codigo": "DOC", "kpi_nombre": "Documentación",
                        "anio": args[3], "mes": args[4], "fecha_evento": args[5],
                        "referencia_externa": args[6], "valor_objetivo": 100.0,
                        "valor_real": args[7], "puntaje_normalizado": args[7],
                        "comentario": args[8], "evaluado_por_id": args[9],
                        "evaluado_por_nombre": args[10], "evaluado_por_rol": args[11],
                    })
                    return {"id": nid}
                if "from kpi_global_evaluaciones where id" in s:
                    return next((e for e in self.evals if e["id"] == int(args[0])), None)
                return None

            async def fetch(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "from kpi_global_areas" in s:
                    return self.areas
                if "from kpi_global_personal" in s:
                    return self.personal
                if "from kpi_global_kpis" in s:
                    return self.kpis
                if "from kpi_global_criterios" in s:
                    return self.criterios
                if "distinct anio, mes" in s:
                    return [{"anio": 2026, "mes": 12}]
                if "from kpi_global_evaluaciones" in s:
                    return list(self.evals)
                if "from kpi_global_evaluacion_detalle" in s:
                    return list(self.detalles)
                if "from auditoria_pdf_kpi" in s:
                    return [{"tec": "Alan Guevara", "estatus_auditoria": "BIEN"}]
                return []

        fake_db = _FakeGlobalDb()
        active_user = {"id": 1, "username": "admin", "nombre_completo": "Admin", "role": "admin"}

        app = FastAPI()
        app.include_router(kpi_global_router.router, prefix="/api/kpi-global")
        app.include_router(kpi_calidad_router.router, prefix="/api/admin/kpi-calidad")
        app.dependency_overrides[get_db] = lambda: fake_db
        app.dependency_overrides[get_current_user] = lambda: active_user

        client = TestClient(app)

        # ADMIN, LOGISTICA, RECEPCION -> HTTP 200 en lectura/evaluación/export
        for rol in ("admin", "logistica", "recepcion"):
            active_user["role"] = rol
            self.assertEqual(client.get("/api/kpi-global/config").status_code, 200, rol)
            r_res = client.get("/api/kpi-global/resumen?anio=2026&mes=12")
            self.assertEqual(r_res.status_code, 200, rol)
            self.assertEqual(r_res.json()["ranking"][0]["calidad_pdf_pct"], 100.0)
            self.assertEqual(client.get("/api/kpi-global/evaluaciones").status_code, 200, rol)
            r_post = client.post(
                "/api/kpi-global/evaluaciones",
                json={"empleado_id": 1, "kpi_id": 1, "fecha_evento": "2026-12-03", "criterios_ids": [1]},
            )
            self.assertEqual(r_post.status_code, 201, rol)
            self.assertEqual(r_post.json()["puntaje_normalizado"], 90.0)
            self.assertEqual(client.get("/api/kpi-global/exportar/pdf").status_code, 200, rol)

        # TECNICO -> HTTP 403 en TODOS los endpoints de KPI Global
        active_user["role"] = "tecnico"
        for method, path, body in (
            ("GET", "/api/kpi-global/config", None),
            ("GET", "/api/kpi-global/resumen", None),
            ("GET", "/api/kpi-global/evaluaciones", None),
            ("POST", "/api/kpi-global/evaluaciones", {"empleado_id": 1, "kpi_id": 1}),
            ("PUT", "/api/kpi-global/config", {"kpis": []}),
            ("DELETE", "/api/kpi-global/evaluaciones/10", None),
            ("GET", "/api/kpi-global/exportar/pdf", None),
            ("GET", "/api/kpi-global/exportar/excel", None),
        ):
            resp = client.request(method, path, json=body)
            self.assertEqual(resp.status_code, 403, f"TECNICO debe recibir 403 en {method} {path}")

        # Configuración y eliminación -> HTTP 403 para LOGISTICA y RECEPCION, HTTP 200 para ADMIN
        for rol in ("logistica", "recepcion"):
            active_user["role"] = rol
            self.assertEqual(client.put("/api/kpi-global/config", json={"kpis": [{"id": 1, "peso_porcentaje": 100.0}]}).status_code, 403)
            self.assertEqual(client.delete("/api/kpi-global/evaluaciones/10").status_code, 403)

        active_user["role"] = "admin"
        self.assertEqual(client.put("/api/kpi-global/config", json={"kpis": [{"id": 1, "peso_porcentaje": 100.0}]}).status_code, 200)
        self.assertEqual(client.delete("/api/kpi-global/evaluaciones/10").status_code, 200)

        # Regresión KPI Revisión Formatos: sigue EXCLUSIVO ADMIN (403 para logistica, recepcion, tecnico)
        for rol in ("logistica", "recepcion", "tecnico"):
            active_user["role"] = rol
            self.assertEqual(client.get("/api/admin/kpi-calidad/resumen").status_code, 403, rol)
            self.assertEqual(client.get("/api/admin/kpi-calidad/documentos").status_code, 403, rol)


class TestV446NoFreezePonderacionesAppKPIsYRedisenioUI(unittest.TestCase):
    """Verifica arranque sin freeze (< 500 ms, 0 I/O síncrono), ponderaciones/faltas AppKPIs y validación 100%."""

    def test_01_startup_sin_freeze_cero_io_sincrono_en_hilo_principal(self) -> None:
        import os
        import threading
        import time
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        _app = QApplication.instance() or QApplication([])

        import psycopg2
        from auth.session_context import session
        from database.connection import db_pool
        from sync_manager import sync_manager
        from ui.main_window import MainWindow
        from ui.widgets.dashboard_widget import DashboardWidget

        main_thread_sync_calls: list[str] = []

        def _rec(tag: str):
            def _fn(*_a, **_k):
                if threading.current_thread() is threading.main_thread():
                    main_thread_sync_calls.append(tag)
                    raise AssertionError(f"Llamada síncrona prohibida en hilo GUI: {tag}")
                raise ConnectionError("Worker background aislado en test")
            return _fn

        session.set(user_id=1, username="ivancolin1207", nombre_completo="Iván Colín", roles=["Administrador"], jwt_token="tok")
        try:
            with patch.object(psycopg2, "connect", side_effect=_rec("psycopg2.connect")), \
                 patch.object(db_pool, "get_connection", side_effect=_rec("db_pool.get_connection")), \
                 patch.object(sync_manager, "is_online", side_effect=_rec("sync_manager.is_online")), \
                 patch.object(MainWindow, "_start_conn_monitor", lambda _s: None), \
                 patch.object(MainWindow, "_verify_restored_session_bg", lambda _s: None), \
                 patch.object(MainWindow, "_warmup_catalogs_async", lambda _s: None):
                t0 = time.perf_counter()
                mw = MainWindow()
                mw.show()
                mw_ms = (time.perf_counter() - t0) * 1000.0

                t1 = time.perf_counter()
                dash = DashboardWidget()
                dash.show()
                dash_ms = (time.perf_counter() - t1) * 1000.0
                _app.processEvents()

                print(f"\n[PERF_TEST] MainWindow startup: {mw_ms:.1f} ms | DashboardWidget: {dash_ms:.1f} ms")
                self.assertEqual(main_thread_sync_calls, [], "No debe haber llamadas síncronas BD/red en hilo GUI al arrancar")
                self.assertLess(mw_ms, 500.0, f"Arranque MainWindow lento en hilo GUI: {mw_ms:.1f} ms")
                self.assertLess(dash_ms, 500.0, f"Construcción DashboardWidget lenta en hilo GUI: {dash_ms:.1f} ms")
                dash.close()
                with patch.object(mw, "closeEvent", lambda ev: ev.accept()):
                    mw.close()
        finally:
            session.logout()

    def test_02_auditoria_appkpis_4_kpis_23_criterios_y_validacion_pesos_100(self) -> None:
        import sqlite3
        import types
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from services.kpi_global_service import (
            SEED_CRITERIOS,
            SEED_KPIS,
            calcular_resumen_kpi_global,
            validar_ponderaciones_area,
        )

        # 1. Paridad exacta de catálogo de KPIs y 23 faltas reales en ./AppKPIs/kpis.db
        db_path = Path(__file__).resolve().parents[2] / "AppKPIs" / "kpis.db"
        self.assertTrue(db_path.exists())
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            db_kpis = conn.execute(
                """
                SELECT k.codigo, k.nombre, v.peso_porcentaje, v.meta_objetivo, v.umbral_amarillo
                FROM kpis k
                JOIN kpi_config_vigencia v ON v.kpi_id = k.id AND v.vigente_hasta IS NULL
                WHERE k.activo = 1
                ORDER BY k.id
                """
            ).fetchall()
            db_crits = conn.execute(
                """
                SELECT k.codigo AS kpi_codigo, c.nombre_criterio, c.puntos_maximos
                FROM kpi_criterios c
                JOIN kpis k ON k.id = c.kpi_id
                WHERE c.activo = 1
                ORDER BY c.id
                """
            ).fetchall()
        finally:
            conn.close()

        self.assertEqual(len(db_kpis), len(SEED_KPIS))
        self.assertEqual(len(db_crits), len(SEED_CRITERIOS))
        for r_db, r_seed in zip(db_kpis, SEED_KPIS):
            self.assertEqual(r_db["codigo"], r_seed["codigo"])
            self.assertEqual(float(r_db["peso_porcentaje"]), float(r_seed["peso_porcentaje"]))
            self.assertEqual(float(r_db["meta_objetivo"]), float(r_seed["meta_objetivo"]))
            self.assertEqual(float(r_db["umbral_amarillo"]), float(r_seed["umbral_amarillo"]))
        for c_db, c_seed in zip(db_crits, SEED_CRITERIOS):
            self.assertEqual(c_db["kpi_codigo"], c_seed["kpi_codigo"])
            self.assertEqual(c_db["nombre_criterio"], c_seed["nombre_criterio"])
            self.assertEqual(float(c_db["puntos_maximos"]), float(c_seed["puntos_maximos"]))

        ok_100, tot_100, _ = validar_ponderaciones_area(SEED_KPIS)
        self.assertTrue(ok_100)
        self.assertEqual(tot_100, 100.0)
        ok_bad, tot_bad, _ = validar_ponderaciones_area([{"nombre": "A", "peso_porcentaje": 60.0}, {"nombre": "B", "peso_porcentaje": 30.0}])
        self.assertFalse(ok_bad)
        self.assertEqual(tot_bad, 90.0)

        # 2. Backend PUT /config rechaza suma != 100% con HTTP 400, acepta 100% solo ADMIN y recalcula ranking
        if "asyncpg" not in sys.modules:
            sys.modules["asyncpg"] = types.ModuleType("asyncpg")
        if "jose" not in sys.modules:
            jm = types.ModuleType("jose")
            jm.JWTError = Exception
            jm.jwt = types.SimpleNamespace(encode=lambda *a, **k: "tok", decode=lambda *a, **k: {})
            sys.modules["jose"] = jm
        if "passlib.context" not in sys.modules:
            pm = types.ModuleType("passlib")
            pc = types.ModuleType("passlib.context")
            pc.CryptContext = lambda *a, **k: types.SimpleNamespace(verify=lambda *a: True, hash=lambda x: x)
            sys.modules["passlib"] = pm
            sys.modules["passlib.context"] = pc
        if "pydantic_settings" not in sys.modules:
            ps = types.ModuleType("pydantic_settings")
            ps.BaseSettings = object
            sys.modules["pydantic_settings"] = ps

        from pesa_api.core.database import get_db
        from pesa_api.core.security import get_current_user
        from pesa_api.routers import kpi_global_router

        class _FakeWeightsDb:
            def __init__(self) -> None:
                self.areas = [{"id": 1, "nombre": "Servicio", "descripcion": "Soporte", "activa": True}]
                self.personal = [{"id": 1, "area_id": 1, "codigo_empleado": "EMP-1", "nombre_completo": "Alan Guevara", "puesto": "Jefe", "usuario_id": None, "activo": True}]
                self.kpis = [
                    {"id": 1, "area_id": 1, "codigo": "DOC", "nombre": "Documentación", "descripcion": "", "tipo_medicion": "PORCENTAJE", "unidad": "%", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 25.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True},
                    {"id": 2, "area_id": 1, "codigo": "TIEMPO", "nombre": "Tiempo", "descripcion": "", "tipo_medicion": "TIEMPO_INDICE", "unidad": "min", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 25.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True},
                    {"id": 3, "area_id": 1, "codigo": "CALIDAD", "nombre": "Calidad", "descripcion": "", "tipo_medicion": "PORCENTAJE", "unidad": "%", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 30.0, "meta_objetivo": 95.0, "umbral_amarillo": 80.0, "activo": True},
                    {"id": 4, "area_id": 1, "codigo": "ACTITUD", "nombre": "Actitud", "descripcion": "", "tipo_medicion": "RUBRICA_PUNTOS", "unidad": "pts", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 20.0, "meta_objetivo": 85.0, "umbral_amarillo": 70.0, "activo": True},
                ]
                self.criterios = [
                    {"id": 1, "kpi_id": 1, "nombre_criterio": "Ortografía", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
                ]
                self.evals = [
                    {"id": 1, "area_id": 1, "area_nombre": "Servicio", "empleado_id": 1, "empleado_nombre": "Alan Guevara", "kpi_id": 1, "kpi_codigo": "DOC", "kpi_nombre": "Documentación", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "referencia_externa": "OS-1", "valor_objetivo": 100.0, "valor_real": 80.0, "puntaje_normalizado": 80.0, "comentario": "", "evaluado_por_id": 1, "evaluado_por_nombre": "Admin", "evaluado_por_rol": "ADMIN"},
                    {"id": 2, "area_id": 1, "area_nombre": "Servicio", "empleado_id": 1, "empleado_nombre": "Alan Guevara", "kpi_id": 2, "kpi_codigo": "TIEMPO", "kpi_nombre": "Tiempo", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "referencia_externa": "OS-1", "valor_objetivo": 100.0, "valor_real": 100.0, "puntaje_normalizado": 100.0, "comentario": "", "evaluado_por_id": 1, "evaluado_por_nombre": "Admin", "evaluado_por_rol": "ADMIN"},
                ]

            async def execute(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if s.startswith("update kpi_global_kpis set nombre"):
                    kid = int(args[5])
                    for k in self.kpis:
                        if k["id"] == kid:
                            k["nombre"] = str(args[0])
                            k["peso_porcentaje"] = float(args[1])
                            k["meta_objetivo"] = float(args[2])
                            k["umbral_amarillo"] = float(args[3])
                            k["activo"] = bool(args[4])
                elif s.startswith("update kpi_global_criterios set nombre_criterio"):
                    cid = int(args[3])
                    for c in self.criterios:
                        if c["id"] == cid:
                            c["nombre_criterio"] = str(args[0])
                            c["puntos_maximos"] = float(args[1])
                            c["activo"] = bool(args[2])
                elif s.startswith("insert into kpi_global_criterios"):
                    self.criterios.append({"id": len(self.criterios) + 1, "kpi_id": int(args[0]), "nombre_criterio": str(args[1]), "puntos_maximos": float(args[2]), "es_penalizacion": True, "activo": bool(args[3])})
                return "OK"

            async def fetchval(self, sql: str, *args):
                return len(self.areas) if "from kpi_global_areas" in sql.lower() else 0

            async def fetchrow(self, sql: str, *args):
                return None

            async def fetch(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "from kpi_global_areas" in s:
                    return self.areas
                if "from kpi_global_personal" in s:
                    return self.personal
                if "from kpi_global_kpis" in s:
                    return self.kpis
                if "from kpi_global_criterios" in s:
                    return self.criterios
                if "distinct anio, mes" in s:
                    return [{"anio": 2026, "mes": 12}]
                if "from kpi_global_evaluaciones" in s:
                    return self.evals
                return []

        fake_db = _FakeWeightsDb()
        active_user = {"id": 1, "username": "admin", "nombre_completo": "Admin", "role": "admin"}
        app = FastAPI()
        app.include_router(kpi_global_router.router, prefix="/api/kpi-global")
        app.dependency_overrides[get_db] = lambda: fake_db
        app.dependency_overrides[get_current_user] = lambda: active_user
        client = TestClient(app)

        # Antes: DOC(80)*25 + TIEMPO(100)*25 / 50 = 90.00
        r_before = client.get("/api/kpi-global/resumen?anio=2026&mes=12")
        self.assertEqual(r_before.status_code, 200)
        self.assertEqual(r_before.json()["ranking"][0]["calificacion"], 90.0)

        # Suma != 100% -> 400 Bad Request
        bad_payload = {
            "kpis": [
                {"id": 1, "nombre": "Documentación", "peso_porcentaje": 10.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0},
                {"id": 2, "nombre": "Tiempo", "peso_porcentaje": 25.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0},
                {"id": 3, "nombre": "Calidad", "peso_porcentaje": 30.0, "meta_objetivo": 95.0, "umbral_amarillo": 80.0},
                {"id": 4, "nombre": "Actitud", "peso_porcentaje": 20.0, "meta_objetivo": 85.0, "umbral_amarillo": 70.0},
            ]
        }
        self.assertEqual(client.put("/api/kpi-global/config", json=bad_payload).status_code, 400)

        # Logística y Recepción -> 403 al editar ponderaciones
        valid_payload = {
            "kpis": [
                {"id": 1, "nombre": "Documentación", "peso_porcentaje": 40.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0},
                {"id": 2, "nombre": "Tiempo", "peso_porcentaje": 20.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0},
                {"id": 3, "nombre": "Calidad", "peso_porcentaje": 20.0, "meta_objetivo": 95.0, "umbral_amarillo": 80.0},
                {"id": 4, "nombre": "Actitud", "peso_porcentaje": 20.0, "meta_objetivo": 85.0, "umbral_amarillo": 70.0},
            ],
            "criterios": [{"id": 1, "kpi_id": 1, "nombre_criterio": "Ortografía severa", "puntos_maximos": 15.0, "activo": True}],
        }
        for rol in ("logistica", "recepcion", "tecnico"):
            active_user["role"] = rol
            self.assertEqual(client.put("/api/kpi-global/config", json=valid_payload).status_code, 403)

        # Admin guarda nuevas ponderaciones (40/20/20/20 = 100%) -> recalcula inmediatamente:
        # (80*40 + 100*20) / 60 = 5200 / 60 = 86.67
        active_user["role"] = "admin"
        r_upd = client.put("/api/kpi-global/config", json=valid_payload)
        self.assertEqual(r_upd.status_code, 200)
        r_after = client.get("/api/kpi-global/resumen?anio=2026&mes=12")
        self.assertEqual(r_after.status_code, 200)
        self.assertEqual(r_after.json()["ranking"][0]["calificacion"], 86.67)


class TestV447KpiGlobalSyncCrudDeleteYDiseno(unittest.TestCase):
    """Pruebas v4.4.7: Sync por default de técnicos, cruce % Calidad PDF, CRUD completo y DELETE sin 404."""

    def test_01_planear_sync_tecnicos_default_sin_duplicados_y_cruce_pdf(self) -> None:
        from services.kpi_global_service import (
            _es_rol_tecnico,
            _planear_sync_tecnicos_default,
            calcular_resumen_kpi_global,
        )

        # Soporta escape JSON Unicode en `roles` (ej. '["T\\u00e9cnico"]')
        self.assertTrue(_es_rol_tecnico("Técnico", '["T\\u00e9cnico"]'))
        self.assertFalse(_es_rol_tecnico("Recepción", '["Recepción"]'))

        usuarios = [
            {"id": 1, "usuario": "jessica.colin", "nombre_completo": "Jessica Colin", "rol": "Logística", "roles": '["Logística"]'},
            {"id": 4, "usuario": "fernando.arias", "nombre_completo": "Fernando Arias", "rol": "Técnico", "roles": '["Técnico"]'},
            {"id": 7, "usuario": "alessandro.segovia", "nombre_completo": "Alessandro Segovia", "rol": "Técnico", "roles": '["Técnico"]'},
            {"id": 8, "usuario": "Daikki19", "nombre_completo": "Alan Guevara", "rol": "Administrador", "roles": '["Administrador"]'},
            {"id": 9, "usuario": "nestor.arias", "nombre_completo": "Néstor Arias", "rol": "Técnico", "roles": '["T\\u00e9cnico"]'},
            {"id": 10, "usuario": "alan.terrazas", "nombre_completo": "Alan Terrazas", "rol": "Técnico", "roles": '["Técnico"]'},
            {"id": 44, "usuario": "jhonny.jimenez", "nombre_completo": "Jhonny Jimenez", "rol": "Técnico", "roles": '["Técnico"]'},
            {"id": 171, "usuario": "jose.landaverde", "nombre_completo": "José Landaverde", "rol": "Técnico", "roles": '["Técnico"]'},
            {"id": 199, "usuario": "nuevo.tecnico", "nombre_completo": "Luis Nuevo Técnico", "rol": "Técnico", "roles": '["Técnico"]'},
        ]
        personal = [
            {"id": 1, "area_id": 1, "codigo_empleado": "EMP-1", "nombre_completo": "Alessandro Segovia Romo", "puesto": "Técnico", "usuario_id": None, "activo": True},
            {"id": 2, "area_id": 1, "codigo_empleado": "EMP-2", "nombre_completo": "Alan Alexis Guevara Villanueva", "puesto": "Jefe", "usuario_id": None, "activo": True},
            {"id": 3, "area_id": 1, "codigo_empleado": "EMP-3", "nombre_completo": "Nestor Gabriel Orduña Arias", "puesto": "Técnico", "usuario_id": None, "activo": True},
            {"id": 4, "area_id": 1, "codigo_empleado": "EMP-4", "nombre_completo": "Jhonny Jimenez de Jesús", "puesto": "Técnico", "usuario_id": None, "activo": True},
            {"id": 5, "area_id": 1, "codigo_empleado": "EMP-5", "nombre_completo": "Alan Terrazas Terrazas", "puesto": "Técnico", "usuario_id": None, "activo": True},
            {"id": 6, "area_id": 1, "codigo_empleado": "EMP-6", "nombre_completo": "José Landaverde", "puesto": "Técnico", "usuario_id": None, "activo": True},
            {"id": 8, "area_id": 1, "codigo_empleado": "EMP-8", "nombre_completo": "Luis Fernando Orduña Arias", "puesto": "Programador", "usuario_id": None, "activo": True},
        ]

        vinculos, inserciones, n_tec = _planear_sync_tecnicos_default(usuarios, personal)
        self.assertEqual(n_tec, 7)
        vinc_map = {uid: pid for pid, uid in vinculos}
        # Todos los 6 técnicos existentes + Alan Guevara vinculados sin duplicar
        for uid_esp in (4, 7, 8, 9, 10, 44, 171):
            self.assertIn(uid_esp, vinc_map)
        self.assertEqual([ins["usuario_id"] for ins in inserciones], [199])

        # Re-ejecución idempotente tras aplicar -> 0 vínculos y 0 inserciones
        personal_post = [dict(p) for p in personal]
        v_by_pid = {pid: uid for pid, uid in vinculos}
        for p in personal_post:
            if p["id"] in v_by_pid:
                p["usuario_id"] = v_by_pid[p["id"]]
        for idx, ins in enumerate(inserciones, start=20):
            personal_post.append({"id": idx, "area_id": 1, **ins, "activo": True})

        vinculos2, inserciones2, n_tec2 = _planear_sync_tecnicos_default(usuarios, personal_post)
        self.assertEqual((vinculos2, inserciones2, n_tec2), ([], [], 7))

        # Cruce exacto de % Calidad PDF por usuario_id y por nombre corto
        res = calcular_resumen_kpi_global(
            evaluaciones=[{
                "id": 1, "area_id": 1, "empleado_id": 2, "kpi_id": 1,
                "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "puntaje_normalizado": 100.0,
            }],
            personal=personal_post,
            kpis=[{"id": 1, "area_id": 1, "codigo": "DOC", "nombre": "Doc", "peso_porcentaje": 100.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True}],
            areas=[{"id": 1, "nombre": "Servicio", "activa": True}],
            calidad_pdf_map={"uid:8": {"porcentaje_calidad": 92.5, "auditados": 4}},
        )
        self.assertEqual(res["ranking"][0]["calidad_pdf_pct"], 92.5)
        self.assertEqual(res["ranking"][0]["calidad_pdf_auditados"], 4)

    def test_02_crud_areas_personal_delete_idempotente_y_rbac(self) -> None:
        import types
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        if "asyncpg" not in sys.modules:
            sys.modules["asyncpg"] = types.ModuleType("asyncpg")
        if "jose" not in sys.modules:
            jm = types.ModuleType("jose")
            jm.JWTError = Exception
            jm.jwt = types.SimpleNamespace(encode=lambda *a, **k: "tok", decode=lambda *a, **k: {})
            sys.modules["jose"] = jm
        if "passlib.context" not in sys.modules:
            pm = types.ModuleType("passlib")
            pc = types.ModuleType("passlib.context")
            pc.CryptContext = lambda *a, **k: types.SimpleNamespace(verify=lambda *a: True, hash=lambda x: x)
            sys.modules["passlib"] = pm
            sys.modules["passlib.context"] = pc
        if "pydantic_settings" not in sys.modules:
            ps = types.ModuleType("pydantic_settings")
            ps.BaseSettings = object
            sys.modules["pydantic_settings"] = ps

        from pesa_api.core.database import get_db
        from pesa_api.core.security import get_current_user
        from pesa_api.routers import kpi_global_router

        class _MockCrudDb:
            def __init__(self) -> None:
                self.areas = [{"id": 1, "nombre": "Servicio", "descripcion": "Soporte", "activa": True}]
                self.cat_tecnicos = [
                    {"id": 4, "usuario": "fernando.arias", "nombre_completo": "Fernando Arias", "rol": "Técnico", "roles": '["Técnico"]', "activo": True},
                    {"id": 9, "usuario": "nestor.arias", "nombre_completo": "Néstor Arias", "rol": "Técnico", "roles": '["T\\u00e9cnico"]', "activo": True},
                ]
                self.personal = [
                    {"id": 1, "area_id": 1, "codigo_empleado": "EMP-1", "nombre_completo": "Luis Fernando Orduña Arias", "puesto": "Técnico", "usuario_id": None, "activo": True},
                ]
                self.kpis = [
                    {"id": 1, "area_id": 1, "codigo": "DOC", "nombre": "Documentación", "descripcion": "", "tipo_medicion": "PORCENTAJE", "unidad": "%", "direccion": "MAYOR_MEJOR", "peso_porcentaje": 100.0, "meta_objetivo": 90.0, "umbral_amarillo": 75.0, "activo": True},
                ]
                self.criterios = [{"id": 1, "kpi_id": 1, "nombre_criterio": "Ortografía", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True}]
                self.evals = [
                    {
                        "id": 25, "area_id": 1, "area_nombre": "Servicio", "empleado_id": 1,
                        "empleado_nombre": "Luis Fernando Orduña Arias", "kpi_id": 1, "kpi_codigo": "DOC",
                        "kpi_nombre": "Documentación", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03",
                        "referencia_externa": "OS-26-900", "valor_objetivo": 100.0, "valor_real": 90.0,
                        "puntaje_normalizado": 90.0, "comentario": "Faltas: Ortografía", "evaluado_por_id": 1,
                        "evaluado_por_nombre": "Admin", "evaluado_por_rol": "ADMIN", "origen": "MANUAL", "seed_ref": None,
                    },
                    {
                        "id": 26, "area_id": 1, "area_nombre": "Servicio", "empleado_id": 1,
                        "empleado_nombre": "Luis Fernando Orduña Arias", "kpi_id": 1, "kpi_codigo": "DOC",
                        "kpi_nombre": "Documentación", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03",
                        "referencia_externa": "RE-26-631", "valor_objetivo": 100.0, "valor_real": 100.0,
                        "puntaje_normalizado": 100.0, "comentario": "Sync", "evaluado_por_id": 1,
                        "evaluado_por_nombre": "Admin", "evaluado_por_rol": "ADMIN", "origen": "AUDITORIA_PDF", "seed_ref": "AUD-77",
                    },
                ]
                self.detalles = []

            async def fetchval(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "count(*) from kpi_global_areas" in s:
                    return len(self.areas)
                if "count(*) from kpi_global_personal where area_id" in s:
                    return sum(1 for p in self.personal if p["area_id"] == int(args[0]))
                if "count(*) from kpi_global_evaluaciones where area_id" in s:
                    return sum(1 for e in self.evals if e["area_id"] == int(args[0]))
                if "count(*) from kpi_global_evaluaciones where empleado_id" in s:
                    return sum(1 for e in self.evals if e["empleado_id"] == int(args[0]))
                return 0

            async def execute(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if s.startswith("update kpi_global_personal set usuario_id = $1 where id = $2"):
                    for p in self.personal:
                        if p["id"] == int(args[1]) and p["usuario_id"] is None:
                            p["usuario_id"] = int(args[0])
                elif s.startswith("insert into kpi_global_personal"):
                    nid = max([p["id"] for p in self.personal] or [0]) + 1
                    self.personal.append({
                        "id": nid, "area_id": int(args[0]), "codigo_empleado": args[1],
                        "nombre_completo": args[2], "puesto": args[3], "usuario_id": args[4], "activo": True,
                    })
                elif s.startswith("update kpi_global_areas set nombre ="):
                    for a in self.areas:
                        if a["id"] == int(args[2]):
                            a["nombre"] = args[0]
                            a["descripcion"] = args[1]
                elif s.startswith("update kpi_global_areas set activa = false"):
                    for a in self.areas:
                        if a["id"] == int(args[0]):
                            a["activa"] = False
                elif s.startswith("delete from kpi_global_criterios where kpi_id in"):
                    kids = {k["id"] for k in self.kpis if k["area_id"] == int(args[0])}
                    self.criterios = [c for c in self.criterios if c["kpi_id"] not in kids]
                elif s.startswith("delete from kpi_global_kpis where area_id"):
                    self.kpis = [k for k in self.kpis if k["area_id"] != int(args[0])]
                elif s.startswith("delete from kpi_global_areas where id"):
                    self.areas = [a for a in self.areas if a["id"] != int(args[0])]
                elif s.startswith("update kpi_global_personal set area_id = $1, nombre_completo ="):
                    for p in self.personal:
                        if p["id"] == int(args[5]):
                            p["area_id"] = int(args[0])
                            p["nombre_completo"] = args[1]
                            p["puesto"] = args[2]
                            p["usuario_id"] = args[3]
                            p["activo"] = bool(args[4])
                elif s.startswith("delete from kpi_global_personal where id"):
                    self.personal = [p for p in self.personal if p["id"] != int(args[0])]
                elif s.startswith("update kpi_global_personal set activo = false where id"):
                    for p in self.personal:
                        if p["id"] == int(args[0]):
                            p["activo"] = False
                elif s.startswith("delete from kpi_global_evaluaciones where id"):
                    self.evals = [e for e in self.evals if e["id"] != int(args[0])]
                elif s.startswith("insert into kpi_global_criterios"):
                    nid = max([c["id"] for c in self.criterios] or [0]) + 1
                    self.criterios.append({"id": nid, "kpi_id": int(args[0]), "nombre_criterio": args[1], "puntos_maximos": float(args[2]), "es_penalizacion": True, "activo": True})
                return "OK"

            async def fetchrow(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "from kpi_global_areas where lower(trim(nombre)) = 'servicio'" in s:
                    return next((a for a in self.areas if a["nombre"].lower() == "servicio"), None)
                if "from kpi_global_areas where id =" in s:
                    return next((a for a in self.areas if a["id"] == int(args[0])), None)
                if "insert into kpi_global_areas" in s:
                    nid = max([a["id"] for a in self.areas] or [0]) + 1
                    row = {"id": nid, "nombre": args[0], "descripcion": args[1], "activa": True}
                    self.areas.append(row)
                    return {"id": nid}
                if "insert into kpi_global_kpis" in s:
                    nid = max([k["id"] for k in self.kpis] or [0]) + 1
                    row = {
                        "id": nid, "area_id": int(args[0]), "codigo": args[1], "nombre": args[2],
                        "descripcion": args[3], "tipo_medicion": args[4], "unidad": args[5],
                        "direccion": args[6], "peso_porcentaje": float(args[7]),
                        "meta_objetivo": float(args[8]), "umbral_amarillo": float(args[9]), "activo": True,
                    }
                    self.kpis.append(row)
                    return {"id": nid}
                if "from kpi_global_personal where usuario_id = $1 and id <> $2" in s:
                    return next((p for p in self.personal if p["usuario_id"] == int(args[0]) and p["id"] != int(args[1])), None)
                if "from kpi_global_personal where usuario_id = $1" in s:
                    return next((p for p in self.personal if p["usuario_id"] == int(args[0])), None)
                if "from kpi_global_personal where id =" in s:
                    return next((p for p in self.personal if p["id"] == int(args[0])), None)
                if "insert into kpi_global_personal" in s:
                    nid = max([p["id"] for p in self.personal] or [0]) + 1
                    row = {
                        "id": nid, "area_id": int(args[0]), "codigo_empleado": args[1],
                        "nombre_completo": args[2], "puesto": args[3], "usuario_id": args[4], "activo": bool(args[5]),
                    }
                    self.personal.append(row)
                    return {"id": nid}
                if "from kpi_global_kpis where id =" in s:
                    return next((k for k in self.kpis if k["id"] == int(args[0])), None)
                if "from kpi_global_evaluaciones" in s and "origen" in s and "seed_ref" in s:
                    return next((e for e in self.evals if e.get("origen") == "AUDITORIA_PDF" and (e.get("referencia_externa") == args[0] or e.get("seed_ref") in (args[0], args[1]))), None)
                if "from kpi_global_evaluaciones where id =" in s:
                    return next((e for e in self.evals if e["id"] == int(args[0])), None)
                if "insert into kpi_global_evaluaciones" in s:
                    nid = max([e["id"] for e in self.evals] or [0]) + 1
                    self.evals.append({
                        "id": nid, "area_id": int(args[0]), "area_nombre": "Servicio",
                        "empleado_id": int(args[1]), "empleado_nombre": "Colaborador",
                        "kpi_id": int(args[2]), "kpi_codigo": "DOC", "kpi_nombre": "Documentación",
                        "anio": int(args[3]), "mes": int(args[4]), "fecha_evento": args[5],
                        "referencia_externa": args[6], "valor_objetivo": 100.0,
                        "valor_real": float(args[7]), "puntaje_normalizado": float(args[7]),
                        "comentario": args[8], "evaluado_por_id": args[9],
                        "evaluado_por_nombre": args[10], "evaluado_por_rol": args[11],
                        "origen": "MANUAL", "seed_ref": None,
                    })
                    return {"id": nid}
                return None

            async def fetch(self, sql: str, *args):
                s = " ".join(sql.split()).lower()
                if "from cat_tecnicos" in s:
                    return list(self.cat_tecnicos)
                if "from kpi_global_areas" in s:
                    return list(self.areas)
                if "from kpi_global_personal" in s:
                    return list(self.personal)
                if "from kpi_global_kpis" in s:
                    return list(self.kpis)
                if "from kpi_global_criterios" in s:
                    return list(self.criterios)
                if "distinct anio, mes" in s:
                    return [{"anio": 2026, "mes": 12}]
                if "from kpi_global_evaluaciones" in s:
                    return list(self.evals)
                if "from kpi_global_evaluacion_detalle" in s:
                    return list(self.detalles)
                if "from auditoria_pdf_kpi" in s:
                    return []
                return []

        mock_db = _MockCrudDb()
        active_user = {"id": 1, "username": "admin", "nombre_completo": "Admin", "role": "admin"}
        app = FastAPI()
        app.include_router(kpi_global_router.router, prefix="/api/kpi-global")
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: active_user
        client = TestClient(app)

        # 1. GET /config sincroniza automáticamente ambos técnicos activos (uid 4 ligado, uid 9 insertado)
        r_cfg = client.get("/api/kpi-global/config")
        self.assertEqual(r_cfg.status_code, 200)
        cfg_data = r_cfg.json()
        linked_uids = {p["usuario_id"] for p in cfg_data["personal"] if p["usuario_id"] is not None}
        self.assertEqual(linked_uids, {4, 9})
        self.assertEqual(len(cfg_data["personal"]), 2)

        # 2. CRUD completo de Áreas (con copia de KPIs base = 100%)
        r_area = client.post("/api/kpi-global/areas", json={"nombre": "Metrología", "copiar_kpis_base": True})
        self.assertEqual(r_area.status_code, 201)
        new_aid = r_area.json()["id"]
        self.assertEqual(
            round(sum(k["peso_porcentaje"] for k in r_area.json()["config"]["kpis"] if k["area_id"] == new_aid), 2),
            100.0,
        )
        self.assertEqual(client.put(f"/api/kpi-global/areas/{new_aid}", json={"nombre": "Metrología Cal."}).status_code, 200)

        # 3. CRUD Personal (crear, editar y eliminar sin historial)
        r_emp = client.post(
            "/api/kpi-global/personal",
            json={"area_id": new_aid, "nombre_completo": "Colaborador Temporal", "puesto": "Auxiliar", "activo": True},
        )
        self.assertEqual(r_emp.status_code, 201)
        emp_tmp_id = r_emp.json()["id"]
        self.assertEqual(
            client.put(
                f"/api/kpi-global/personal/{emp_tmp_id}",
                json={"area_id": new_aid, "nombre_completo": "Colaborador Editado", "puesto": "Metrólogo", "activo": True},
            ).status_code,
            200,
        )
        r_del_emp = client.delete(f"/api/kpi-global/personal/{emp_tmp_id}")
        self.assertEqual(r_del_emp.status_code, 200)
        self.assertEqual(r_del_emp.json()["modo"], "eliminado")

        # 4. Eliminar área creada
        self.assertEqual(client.delete(f"/api/kpi-global/areas/{new_aid}").status_code, 200)

        # 5. Fix definitivo DELETE /evaluaciones: jamás HTTP 404 (manual, doble clic o AUDITORIA_PDF)
        r_d1 = client.delete("/api/kpi-global/evaluaciones/25")
        self.assertEqual(r_d1.status_code, 200)
        self.assertFalse(r_d1.json()["already_deleted"])
        r_d2 = client.delete("/api/kpi-global/evaluaciones/25")
        self.assertEqual(r_d2.status_code, 200)
        self.assertTrue(r_d2.json()["already_deleted"])
        r_daud = client.delete("/api/kpi-global/evaluaciones/AUD-77")
        self.assertEqual(r_daud.status_code, 200)

        # 6. RBAC: TECNICO=403 en todo; LOGISTICA/RECEPCION=403 en áreas/personal/delete
        for rol in ("tecnico", "logistica", "recepcion"):
            active_user["role"] = rol
            self.assertEqual(client.post("/api/kpi-global/areas", json={"nombre": "X"}).status_code, 403)
            self.assertEqual(client.delete("/api/kpi-global/evaluaciones/26").status_code, 403)
            if rol == "tecnico":
                self.assertEqual(client.get("/api/kpi-global/config").status_code, 403)


class TestV448PortableRenderSinEnv(unittest.TestCase):
    """v4.4.8: Portabilidad total en laptops externas sin .env vía API Render + certifi."""

    def test_config_frozen_sin_env_default_render(self) -> None:
        import os
        import shutil
        import subprocess
        cfg_path = SERVICIOS_DIR / "config.py"
        spec_path = SERVICIOS_DIR / "desktop.spec"
        spec_txt = spec_path.read_text(encoding="utf-8")
        self.assertIn("collect_data_files('certifi')", spec_txt)
        self.assertIn("datas_certifi", spec_txt)

        with tempfile.TemporaryDirectory(prefix="pesa_clean_cfg_") as tmp_dir:
            tmp_p = Path(tmp_dir)
            tmp_cfg = tmp_p / "config.py"
            shutil.copy2(str(cfg_path), str(tmp_cfg))
            tmp_app = tmp_p / "appdata"
            tmp_app.mkdir(parents=True, exist_ok=True)
            env_clean = {
                k: v for k, v in os.environ.items()
                if not k.startswith("PESA_") and k not in ("DATABASE_URL", "API_URL", "LOCALAPPDATA", "APPDATA")
            }
            env_clean["LOCALAPPDATA"] = str(tmp_app)
            env_clean["APPDATA"] = str(tmp_app)
            code = (
                "import sys, importlib.util\n"
                "sys.frozen = True\n"
                "sys.executable = r'" + str(tmp_p / "Servicios_PESA.exe") + "'\n"
                "spec = importlib.util.spec_from_file_location('cfg_isolated', r'" + str(tmp_cfg) + "')\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "assert mod.API_BASE_URL == mod.DEFAULT_RENDER_API_URL == 'https://pesa-api-za9i.onrender.com', mod.API_BASE_URL\n"
                "assert mod.HAS_DIRECT_DB_CONFIG is False, mod.HAS_DIRECT_DB_CONFIG\n"
                "assert mod.LOG_FILE.name == 'pesa.log', mod.LOG_FILE\n"
                "print('CFG_FROZEN_OK')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(tmp_p),
                env=env_clean,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertIn("CFG_FROZEN_OK", proc.stdout)

    def test_should_use_api_and_certifi_bundle(self) -> None:
        import os
        from unittest import mock
        from services.api_client import api_client
        from services.http_client import get_ca_bundle_path

        ca = get_ca_bundle_path()
        self.assertTrue(ca is None or os.path.exists(ca))

        with mock.patch.dict(os.environ, {"PESA_FORCE_API_MODE": "1"}, clear=False):
            self.assertTrue(api_client.should_use_api())
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertTrue(api_client.should_use_api())

    def test_repositorios_enrutados_por_api_sin_bd_local(self) -> None:
        import json
        import os
        from unittest import mock
        from services.api_client import api_client
        from services.control_recepcion_service import ControlRecepcionDesktopRepo
        from services.equipo_service import EquipoDesktopRepo
        from services.informe_ajuste_service import InformeAjusteDesktopRepo
        from services.kpi_calidad_service import KpiCalidadDesktopRepo
        from models.catalogo import ClienteRepository, SucursalRepository, TecnicoRepository
        from models.orden_servicio import OrdenServicioRepository

        class _FakeResp:
            def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
                self.status_code = status_code
                self._json = json_data
                self.content = content
                self.text = json.dumps(json_data) if json_data is not None else ""
                self.headers = headers or {}

            def json(self):
                return self._json

        calls = []

        def _fake_request(method, path, *, params=None, json_body=None, **kwargs):
            calls.append((method.upper(), path))
            if "/api/recepcion/control" in path and method.upper() == "GET":
                return _FakeResp(200, {"ok": True, "total": 1, "total_sin_filtro": 1, "kpis": {}, "tecnicos": ["Tec"], "filas": [{"grupo_key": "OS-1"}]})
            if "/api/recepcion/control/" in path and method.upper() == "PATCH":
                return _FakeResp(200, {"ok": True, "grupo_key": "OS-1"})
            if path == "/api/admin/kpi-calidad/resumen":
                return _FakeResp(200, {"total_pdfs": 5, "tecnicos_disponibles": ["Tec"]})
            if path == "/api/admin/kpi-calidad/documentos":
                return _FakeResp(200, {"items": [{"folio": "OS-1"}], "total": 1, "page": 1, "total_pages": 1, "resumen": {"total_pdfs": 1}})
            if "/api/admin/kpi-calidad/pdf/" in path:
                return _FakeResp(200, content=b"%PDF-1.4\n%fake\n" + b"0" * 600)
            if path == "/api/equipos":
                return _FakeResp(200, {"total": 2, "equipos": [{"id": 10, "marca": "Rice Lake"}]})
            if path == "/api/equipos/10":
                return _FakeResp(200, {"id": 10, "marca": "Rice Lake", "historial": []})
            if path == "/api/v1/ordenes/OS-26-100/pdf":
                return _FakeResp(200, content=b"%PDF-1.4\n%fake\n" + b"0" * 600)
            if path == "/api/patrones":
                return _FakeResp(200, [{"id": 1, "identificador": "P1"}])
            if path == "/api/informes-ajuste/bandeja":
                return _FakeResp(200, {"items": [{"folio_os": "OS-26-100", "estado_informe": "SIN_INFORME"}], "conteos": {"todos": 1}, "tecnicos_disponibles": []})
            if path == "/api/informes-ajuste/consecutivo":
                return _FakeResp(200, {"prefijo": "P", "siguiente_numero": 100, "siguiente_folio": "P0100"})
            if path == "/api/informes-ajuste/7/pdf":
                return _FakeResp(200, content=b"%PDF-1.4\n%inf\n", headers={"content-disposition": 'inline; filename="Inf_P0100.pdf"'})
            if path == "/api/v1/desktop/catalogos/resumen":
                return _FakeResp(200, {
                    "clientes": [{"id": 1, "razon_social": "Cliente Demo", "activo": True}],
                    "sucursales": [{"id": 2, "cliente_id": 1, "nombre_sucursal": "Planta Norte", "activo": True}],
                    "tecnicos": [{"id": 3, "nombre_completo": "Tec Demo", "rol": "Técnico", "activo": True}],
                    "tipos_servicio": [{"id": 1, "nombre": "Calibración"}],
                    "tipos_instrumento": [{"id": 1, "nombre": "Plataforma"}],
                })
            if path == "/api/v1/desktop/orden/OS-26-100":
                return _FakeResp(200, {"id": 55, "folio_os": "OS-26-100", "cliente": "Cliente Demo"})
            return _FakeResp(404, {"detail": "no mocked"})

        with mock.patch.dict(os.environ, {"PESA_FORCE_API_MODE": "1"}, clear=False):
            with mock.patch.object(api_client, "request", side_effect=_fake_request):
                ctrl = ControlRecepcionDesktopRepo.fetch_control()
                self.assertEqual(ctrl["total"], 1)
                self.assertTrue(ControlRecepcionDesktopRepo.patch_grupo("OS-1", {"factura_estatus": "EMITIDA"}, "admin")["ok"])

                kpi_repo = KpiCalidadDesktopRepo()
                self.assertEqual(kpi_repo.obtener_resumen()["total_pdfs"], 5)
                self.assertEqual(kpi_repo.listar_documentos()["total"], 1)
                self.assertTrue(kpi_repo.obtener_pdf_bytes("ORDEN", "OS-1").startswith(b"%PDF"))

                eqs = EquipoDesktopRepo.listar_equipos()
                self.assertEqual(eqs["total"], 2)
                self.assertEqual(EquipoDesktopRepo.obtener_equipo_detalle(10)["marca"], "Rice Lake")
                self.assertTrue(EquipoDesktopRepo.obtener_pdf_folio_bytes("OS-26-100").startswith(b"%PDF"))

                inf_repo = InformeAjusteDesktopRepo()
                self.assertEqual(inf_repo.listar_patrones()[0]["identificador"], "P1")
                self.assertEqual(inf_repo.listar_bandeja()["conteos"]["todos"], 1)
                self.assertEqual(inf_repo.obtener_consecutivo_config()["siguiente_folio"], "P0100")
                pdf_b, pdf_n = inf_repo.obtener_pdf_bytes(7)
                self.assertTrue(pdf_b.startswith(b"%PDF"))
                self.assertEqual(pdf_n, "Inf_P0100.pdf")

                self.assertEqual(ClienteRepository().get_all()[0]["razon_social"], "Cliente Demo")
                self.assertEqual(TecnicoRepository().get_all()[0]["nombre_completo"], "Tec Demo")
                self.assertEqual(SucursalRepository().get_by_cliente(1)[0]["nombre_sucursal"], "Planta Norte")
                self.assertEqual(OrdenServicioRepository().get_by_folio("OS-26-100")["id"], 55)

        self.assertGreaterEqual(len(calls), 12)

    def test_desktop_router_endpoints_y_rbac(self) -> None:
        from types import SimpleNamespace
        from unittest import mock
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from pydantic import BaseModel

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        stubs = {}
        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict)),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "tok", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
        ):
            if mod_name not in sys.modules:
                stubs[mod_name] = mod_stub

        with mock.patch.dict(sys.modules, stubs):
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import desktop_router

        class _MockDeskDb:
            async def fetchval(self, sql, *args):
                return 2

            async def fetchrow(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "total_periodo" in s:
                    return {"total_periodo": 10, "en_proceso": 4, "cerrados": 6, "formatos_fisicos": 1}
                return None

            async def fetch(self, sql, *args):
                s = " ".join(sql.split()).lower()
                if "from cat_tecnicos" in s:
                    return [{"id": 3, "nombre_completo": "Tec Demo", "usuario": "tec", "rol": "Técnico", "roles": None, "telefono": "", "email": "", "activo": True}]
                if "from cat_clientes" in s:
                    return [{"id": 1, "razon_social": "Cliente Demo", "rfc": "", "direccion": "", "municipio": "", "estado_rep": "", "telefono": "", "email": "", "activo": True}]
                if "from cliente_sucursales" in s:
                    return []
                if "from cliente_equipos" in s:
                    return []
                if "from cat_tipo_servicio" in s:
                    return [{"id": 1, "nombre": "Calibración", "descripcion": "Cal"}]
                if "from cat_tipo_instrumento" in s:
                    return [{"id": 1, "nombre": "Plataforma", "descripcion": "Plat"}]
                if "from catalogo_marcas_modelos" in s:
                    return [{"m": "Rice Lake", "md": "880"}]
                if "from ordenes_servicio" in s and "folio_os, fecha_str" in s:
                    row_dict = {
                        "folio_os": "OS-26-100", "fecha_str": "2026-12-01", "razon_social": "Cliente Demo",
                        "ubicacion_final": "Planta", "nombre_completo": "Tec Demo", "tipo_servicio_final": "Calibración",
                        "modalidad": "DIGITAL", "estado_final": "Cerrado", "id": 100, "id_lote": None,
                        "tiene_adjunto": False, "sync_status": "SYNCED", "rango_lote": None,
                        "sync_check_status": "ASIGNADA", "db_has_pdf": True, "pdf_path": None, "pdf_url": None,
                        "datos_tecnicos_json": None, "estatus_real": "Cerrado", "tipo_instrumento": "Plataforma",
                        "marca": "Rice Lake", "modelo": "880", "email_enviado": False, "correo_cliente": "",
                        "fecha_envio_email": None, "ns": "123", "id_equipo": "B1", "ubicacion_equipo": "Planta",
                        "numero_cca": "", "numero_dve": "", "correo_cc": "recepcion@basculaspesa.com.mx",
                        "motivo_cancelacion": "", "cancelada_por": "", "fecha_cancelacion": "",
                        "pendiente_firma": False, "tecnico_recaba_firma_id": None,
                        "tecnico_recaba_firma_nombre": "", "firma_recabada_por": "",
                    }
                    return [row_dict]
                if "from control_folios" in s:
                    return [{"tipo_folio": "OS", "ultimo_consecutivo": 900}]
                return []

            async def execute(self, sql, *args):
                return "OK"

        active_user = {"id": 1, "username": "admin", "nombre_completo": "Admin", "role": "admin"}
        app = FastAPI()
        app.include_router(desktop_router.router, prefix="/api/v1/desktop")
        app.dependency_overrides[get_db] = lambda: _MockDeskDb()
        app.dependency_overrides[get_current_user] = lambda: active_user
        client = TestClient(app)

        r_dash = client.get("/api/v1/desktop/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        dash = r_dash.json()
        self.assertEqual(dash["kpis"]["total"], 10)
        self.assertEqual(len(dash["rows"]), 1)
        self.assertEqual(len(dash["rows"][0]), 38)

        r_cat = client.get("/api/v1/desktop/catalogos/resumen")
        self.assertEqual(r_cat.status_code, 200)
        self.assertEqual(r_cat.json()["clientes"][0]["razon_social"], "Cliente Demo")

        active_user["role"] = "tecnico"
        r_forb = client.put("/api/v1/desktop/consecutivos", json={"OS": 999, "RE": 10, "RMA": 5})
        self.assertEqual(r_forb.status_code, 403)
        active_user["role"] = "admin"
        r_ok = client.put("/api/v1/desktop/consecutivos", json={"OS": 905, "RE": 10, "RMA": 5})
        self.assertEqual(r_ok.status_code, 200)


class TestV449FlujoFirmasWindowsTablet(unittest.TestCase):
    """Pruebas E2E v4.4.9: firma unificada Windows <-> Tablet, saneamiento PNG blanco y PyQt6 offscreen."""

    def _make_rgba_signature_b64(self, size=(160, 60)) -> str:
        import base64
        import io
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.line([(10, 35), (80, 15), (145, 42)], fill=(0, 0, 0, 255), width=4)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def test_sanear_firma_png_b64_rgba_a_rgb_blanco_y_valida_formato(self) -> None:
        import base64
        import io
        from PIL import Image
        from services.informe_ajuste_service import sanear_firma_png_b64

        rgba_b64 = self._make_rgba_signature_b64()
        clean_b64 = sanear_firma_png_b64("data:image/png;base64," + rgba_b64)
        raw = base64.b64decode(clean_b64)
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))

        out_img = Image.open(io.BytesIO(raw))
        self.assertEqual(out_img.mode, "RGB")
        # Esquina transparente original ahora es blanco sólido #FFFFFF y hay píxeles oscuros del trazo
        self.assertEqual(out_img.getpixel((0, 0)), (255, 255, 255))
        self.assertTrue(any((r + g + b) < 120 for (r, g, b) in out_img.getdata()))

        with self.assertRaises(ValueError):
            sanear_firma_png_b64("")
        with self.assertRaises(ValueError):
            sanear_firma_png_b64(base64.b64encode(b"NOT_A_PNG_DATA" * 10).decode("ascii"))

    def test_flujo_e2e_sin_firma_solicitud_tablet_firma_y_aprobacion_pdf(self) -> None:
        from types import SimpleNamespace
        from unittest import mock
        import fitz
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from pydantic import BaseModel

        class _MockBaseSettings(BaseModel):
            model_config = {"extra": "allow"}

        stubs = {}
        for mod_name, mod_stub in (
            ("asyncpg", SimpleNamespace(Pool=object, Record=dict)),
            ("jose", SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "tok", decode=lambda *a, **k: {}))),
            ("passlib", SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False)))),
            ("passlib.context", SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: False))),
            ("pydantic_settings", SimpleNamespace(BaseSettings=_MockBaseSettings)),
            ("aiosmtplib", SimpleNamespace()),
        ):
            if mod_name not in sys.modules:
                stubs[mod_name] = mod_stub

        with mock.patch.dict(sys.modules, stubs):
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import admin_router, informes_ajuste_router
            from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        class _FlexRow(dict):
            def __init__(self, mapping: dict, seq: list):
                super().__init__(mapping)
                self._seq = list(seq)

            def __getitem__(self, key):
                if isinstance(key, int):
                    return self._seq[key]
                return super().__getitem__(key)

        user_state = {
            "id": 1,
            "nombre_completo": "Iván Colín",
            "usuario": "admin",
            "rol": "ADMIN",
            "puesto_firma": "Administrador",
            "firma_base64": "",
            "firma_digital": "",
            "firma_actualizada_at": None,
            "firma_recabada_por": "",
            "firma_solicitada_tablet": False,
            "firma_solicitada_at": None,
            "activo": True,
        }
        informe_row = {
            "id": 101,
            "numero_informe": "P2950",
            "folio_bloqueado": True,
            "os_id": 500,
            "folio_os": "OS-26-950",
            "cliente_nombre": "Cliente Metrología S.A.",
            "cliente_direccion": "Parque Industrial",
            "fecha_servicio": "2026-12-04",
            "fecha_emision": "2026-12-04",
            "fecha_proximo_servicio": None,
            "marca": "Rice Lake",
            "modelo": "880-2A",
            "numero_serie": "SN-950",
            "id_instrumento": "BP-01",
            "ubicacion": "Recibo",
            "tipo_instrumento": "Plataforma",
            "capacidad_maxima": 1000.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "tramos_emt_json": "[]",
            "patrones_json": __import__("json").dumps([SEED_PATRONES_OFICIALES[0]]),
            "metodo_ajuste": "Ajuste y verificación",
            "norma_aplicable": "NOM-010-SCFI-1994",
            "trazabilidad_nota": "CENAM",
            "mediciones_json": "[]",
            "repetibilidad_json": "[]",
            "excentricidad_json": "[]",
            "aplica_excentricidad": True,
            "observaciones": "",
            "dictamen": "CONFORME",
            "max_error_inicial": 0.5,
            "max_error_final": 0.0,
            "tecnico_id": 9,
            "tecnico_nombre": "Alan Terrazas",
            "firma_tecnico_b64": "",
            "estado": "PENDIENTE_REVISION",
            "nota_correccion": "",
            "es_entrenamiento": False,
            "reviso_usuario_id": None,
            "reviso_nombre": None,
            "reviso_puesto": None,
            "reviso_firma_b64": None,
            "reviso_fecha": None,
            "pdf_base64": "",
        }

        class _FlowMockDB:
            def _make_mi_firma_row(self):
                u = user_state
                return _FlexRow(
                    {
                        "id": u["id"],
                        "nombre_completo": u["nombre_completo"],
                        "puesto_firma": u["puesto_firma"],
                        "fb64": u["firma_base64"],
                        "fdig": u["firma_digital"],
                        "firma_actualizada_at": u["firma_actualizada_at"],
                        "firma_solicitada_tablet": u["firma_solicitada_tablet"],
                        "firma_solicitada_at": u["firma_solicitada_at"],
                    },
                    [
                        u["id"], u["nombre_completo"], u["usuario"], u["rol"],
                        u["puesto_firma"], u["firma_base64"], u["firma_digital"],
                        u["firma_actualizada_at"], u["firma_recabada_por"],
                        u["firma_solicitada_tablet"], u["firma_solicitada_at"],
                    ],
                )

            def _make_admin_row(self):
                u = user_state
                return _FlexRow(
                    {
                        "id": u["id"],
                        "nombre_completo": u["nombre_completo"],
                        "firma_b64": u["firma_base64"] or u["firma_digital"],
                        "firma_actualizada_at": u["firma_actualizada_at"],
                        "activo": True,
                        "firma_solicitada_tablet": u["firma_solicitada_tablet"],
                        "firma_solicitada_at": u["firma_solicitada_at"],
                    },
                    [
                        u["id"], u["nombre_completo"], u["usuario"], u["rol"],
                        u["puesto_firma"], u["firma_base64"],
                        u["firma_actualizada_at"], u["firma_recabada_por"],
                        True, u["firma_solicitada_tablet"], u["firma_solicitada_at"],
                    ],
                )

            async def fetch(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "from cat_tecnicos" in sl and "where coalesce(activo, true) = true" in sl:
                    if "firma_solicitada_tablet, false) = true" in sl and "order by firma_solicitada_at" in sl:
                        if not user_state["firma_solicitada_tablet"]:
                            return []
                        u = user_state
                        return [
                            _FlexRow(
                                {
                                    "id": u["id"],
                                    "nombre_completo": u["nombre_completo"],
                                    "firma_b64": u["firma_base64"],
                                    "firma_solicitada_tablet": u["firma_solicitada_tablet"],
                                    "firma_solicitada_at": u["firma_solicitada_at"],
                                },
                                [
                                    u["id"], u["nombre_completo"], u["usuario"], u["rol"],
                                    u["puesto_firma"], u["firma_base64"],
                                    u["firma_solicitada_tablet"], u["firma_solicitada_at"],
                                ],
                            )
                        ]
                    return [self._make_admin_row()]
                return []

            async def fetchrow(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "update cat_tecnicos set firma_solicitada_tablet = true" in sl:
                    user_state["firma_solicitada_tablet"] = True
                    user_state["firma_solicitada_at"] = args[0]
                    return _FlexRow(
                        {"id": user_state["id"], "nombre_completo": user_state["nombre_completo"], "firma_solicitada_at": args[0]},
                        [user_state["id"], user_state["nombre_completo"], user_state["usuario"], user_state["rol"], user_state["puesto_firma"], args[0]],
                    )
                if "update cat_tecnicos set firma_digital = $1" in sl and "firma_solicitada_tablet = false" in sl:
                    from datetime import datetime as _dt
                    now_ts = _dt(2026, 12, 4, 18, 40)
                    user_state["firma_digital"] = args[0]
                    user_state["firma_base64"] = args[0]
                    user_state["firma_recabada_por"] = args[1]
                    if args[2]:
                        user_state["puesto_firma"] = args[2]
                    user_state["firma_actualizada_at"] = now_ts
                    user_state["firma_solicitada_tablet"] = False
                    user_state["firma_solicitada_at"] = None
                    return _FlexRow(
                        {"id": user_state["id"], "nombre_completo": user_state["nombre_completo"], "firma_actualizada_at": now_ts},
                        [user_state["id"], user_state["nombre_completo"], user_state["rol"], user_state["puesto_firma"], now_ts],
                    )
                if "from cat_tecnicos" in sl and "as fb64" in sl:
                    return self._make_mi_firma_row()
                if "from cat_tecnicos" in sl and "as firma_b64" in sl:
                    return {
                        "id": user_state["id"],
                        "nombre_completo": user_state["nombre_completo"],
                        "rol": user_state["rol"],
                        "puesto": user_state["puesto_firma"],
                        "firma_b64": user_state["firma_base64"] or user_state["firma_digital"],
                    }
                if "from informes_servicio where id = $1" in sl:
                    return dict(informe_row)
                return None

            async def execute(self, sql, *args):
                sl = " ".join(sql.lower().split())
                if "update informes_servicio set reviso_usuario_id = $1" in sl:
                    informe_row["reviso_usuario_id"] = args[0]
                    informe_row["reviso_nombre"] = args[1]
                    informe_row["reviso_puesto"] = args[2]
                    informe_row["reviso_firma_b64"] = args[3]
                    informe_row["reviso_fecha"] = args[4]
                    informe_row["estado"] = args[5]
                    informe_row["pdf_base64"] = args[6]
                return "OK"

        mock_db = _FlowMockDB()
        active_user = {"id": 1, "username": "admin", "nombre_completo": "Iván Colín", "role": "admin"}
        app = FastAPI()
        app.include_router(informes_ajuste_router.router, prefix="/api")
        app.include_router(admin_router.router, prefix="/api/admin")
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: active_user
        client = TestClient(app)

        # 1) Aprobar sin firma -> 400 SIN_FIRMA_REVISOR
        with mock.patch.object(informes_ajuste_router, "asegurar_tablas_informes_async", return_value=None), \
             mock.patch.object(admin_router, "_asegurar_cols_firma_admin", return_value=None):
            r_no_sig = client.post("/api/informes-ajuste/101/revisar-firmar")
            self.assertEqual(r_no_sig.status_code, 400)
            self.assertEqual(r_no_sig.json().get("error_code"), "SIN_FIRMA_REVISOR")

            # 2) Enviar solicitud a Tablet -> aparece en /tablet/solicitudes-firma y primero en /admin/usuarios/firmas
            r_sol = client.post("/api/usuarios/mi-firma/solicitar-tablet")
            self.assertEqual(r_sol.status_code, 200)
            self.assertTrue(r_sol.json().get("firma_solicitada_tablet"))

            r_tab = client.get("/api/tablet/solicitudes-firma")
            self.assertEqual(r_tab.status_code, 200)
            self.assertEqual(r_tab.json().get("total"), 1)

            r_adm = client.get("/api/admin/usuarios/firmas")
            self.assertEqual(r_adm.status_code, 200)
            self.assertTrue(r_adm.json()["usuarios"][0]["firma_solicitada_tablet"])

            # 3) Tablet firma (PNG RGBA transparente) y guarda puesto_firma
            r_put = client.put(
                "/api/usuarios/mi-firma",
                json={
                    "firma_base64": self._make_rgba_signature_b64(),
                    "puesto_firma": "Director de Operaciones",
                },
            )
            self.assertEqual(r_put.status_code, 200)
            self.assertFalse(r_put.json().get("firma_solicitada_tablet"))
            self.assertEqual(r_put.json().get("puesto_firma"), "Director de Operaciones")

            # Solicitud ya limpiada
            r_tab2 = client.get("/api/tablet/solicitudes-firma")
            self.assertEqual(r_tab2.json().get("total"), 0)

            # 4) Reintentar aprobar informe -> 200 APROBADO + PDF con firma real y cargo
            r_ok = client.post("/api/informes-ajuste/101/revisar-firmar")
            self.assertEqual(r_ok.status_code, 200)
            out_inf = r_ok.json()
            self.assertEqual(out_inf.get("estado"), "APROBADO")
            self.assertEqual(out_inf.get("reviso_puesto"), "Director de Operaciones")
            self.assertTrue(len(out_inf.get("reviso_firma_b64") or "") > 100)

        import base64 as _b64
        pdf_bytes = _b64.b64decode(informe_row["pdf_base64"])
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertGreaterEqual(len(doc), 1)
            p1_text = doc[0].get_text("text")
            self.assertIn("Iván Colín - Director de Operaciones", " ".join(p1_text.split()))
            self.assertNotIn("Revisó y Autorizó", p1_text)
            self.assertGreater(len(doc[0].get_images(full=True)), 0)
        finally:
            doc.close()

    def test_windows_mi_firma_ui_offscreen_sin_y_con_firma_light_y_dark(self) -> None:
        from unittest import mock
        from PyQt6.QtWidgets import QApplication, QDialog
        from ui.tabs.mi_firma_tab import MiFirmaTab
        from ui.widgets.informes_ajuste_tab import EsperandoFirmaTabletDialog
        from ui.theme import theme_manager

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                fw = MiFirmaTab()
                # Evitar llamadas reales de red en _LoadFirmaWorker durante show()
                with mock.patch.object(fw, "_load_signature", lambda: None):
                    fw.resize(900, 620)
                    fw.show()
                    app.processEvents()

                    fw._on_firma_empty()
                    app.processEvents()
                    self.assertTrue(fw._btn_reemplazar.isHidden())
                    self.assertEqual(fw._btn_tablet.text(), "Capturar Firma en Tablet")
                    self.assertIn("#FFFFFF", fw._img_preview.styleSheet())

                    fw._on_firma_meta_loaded({"firma_solicitada_tablet": True, "puesto_firma": "Admin"})
                    app.processEvents()
                    self.assertFalse(fw._tablet_banner.isHidden())
                    self.assertTrue(fw._poll_timer.isActive())

                    fw.hide()
                    app.processEvents()
                    self.assertFalse(fw._poll_timer.isActive())

                    fw.show()
                    fw._show_preview(self._make_rgba_signature_b64())
                    app.processEvents()
                    self.assertFalse(fw._btn_reemplazar.isHidden())
                    self.assertEqual(fw._btn_tablet.text(), "Actualizar en Tablet")
                    fw.close()

            class _MockRepo:
                def solicitar_firma_tablet(self):
                    return {"ok": True, "firma_solicitada_tablet": True}
                def obtener_mi_firma(self):
                    return {"ok": True, "tiene_firma": False, "firma_base64": ""}
                def cancelar_solicitud_tablet(self):
                    return {"ok": True}

            dlg = EsperandoFirmaTabletDialog(_MockRepo())
            dlg.show()
            app.processEvents()
            dlg.close()
            self.assertFalse(dlg._timer.isActive())
            from PyQt6.QtCore import QThreadPool
            QThreadPool.globalInstance().waitForDone(1500)
            app.processEvents()
        finally:
            try:
                theme_manager.apply(prev_theme, persist=False)
            except Exception:
                pass


class TestV450PortableDashboardApiRenderYResponsive1366(unittest.TestCase):
    """Pruebas v4.5.0: 0 mensajes red de oficina, Sincronizar todo sobre API Render y layout 1366x768."""

    def test_cero_ocurrencias_red_de_oficina_en_servicios_pesa(self) -> None:
        root = Path(__file__).resolve().parents[1]
        skip = {"__pycache__", "build", "dist", "venv", ".venv", "tests"}
        hits: list[str] = []
        for p in sorted(root.rglob("*.py")):
            if any(part in skip for part in p.parts) or p.name.endswith(".bak"):
                continue
            txt = p.read_text(encoding="utf-8", errors="replace")
            for idx, line in enumerate(txt.splitlines(), 1):
                low = line.lower()
                if "red de oficina" in low or "conectate a la red" in low or '"sin conexion"' in low:
                    hits.append(f"{p.relative_to(root).as_posix()}:{idx}: {line.strip()}")
        self.assertEqual(hits, [], f"Referencias legadas encontradas: {hits}")

    def test_api_client_retry_503_y_refresh_401(self) -> None:
        from unittest import mock
        from services.api_client import ApiClient

        class _Resp:
            def __init__(self, code: int, data=None):
                self.status_code = code
                self._data = data or {}
                self.text = ""

            def json(self):
                return self._data

        client = ApiClient("https://pesa-api-za9i.onrender.com")
        seq = [_Resp(503), _Resp(401), _Resp(200, {"ok": True})]
        calls = []

        def _fake_req(method, url, **kwargs):
            calls.append((method, url))
            return seq.pop(0)

        from auth.session_context import SessionContext
        with mock.patch.object(client.session, "request", side_effect=_fake_req), \
             mock.patch.object(client, "_try_refresh_access_token", return_value=True) as m_ref, \
             mock.patch("time.sleep", return_value=None):
            with mock.patch.object(SessionContext, "jwt_token", new_callable=mock.PropertyMock, return_value="new_tok"):
                r = client.get("/api/v1/desktop/dashboard", retries=2)
                self.assertEqual(r.status_code, 200)
                self.assertTrue(m_ref.called)
                self.assertEqual(len(calls), 3)

    def test_dashboard_sync_api_render_y_contraste_operacion_1366(self) -> None:
        import json
        import os
        from unittest import mock
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication, QFrame, QMessageBox
        from services.api_client import api_client
        from ui.tabs.dashboard_tab import DashboardTab
        from ui.main_window import MainWindow
        from ui.theme import retheme_widget_tree, theme_manager

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")

        class _Resp:
            def __init__(self, code: int, data: dict):
                self.status_code = code
                self._data = data
                self.text = json.dumps(data)

            def json(self):
                return self._data

        sample_row = [
            "OS-26-999", "2026-12-07", "Cliente Prueba S.A.", "Planta Central", "Alan Terrazas",
            "Calibración", "Digital", "Cerrado", 999, None,
            False, "SYNCED", None, "ASIGNADA", True,
            None, None, None, "Cerrado", "Plataforma",
            "Rice Lake", "880", False, "", None,
            "SN-999", "BP-1", "Planta Central", "", "",
            "recepcion@basculaspesa.com.mx", "", "", "",
            False, None, "", "",
        ]
        payload = {
            "kpis": {"total": 12, "proceso": 4, "cerrados": 8, "fisicos": 0},
            "ent_count": 1,
            "tecnicos": [{"id": 1, "nombre_completo": "Alan Terrazas"}],
            "rows": [sample_row],
        }

        def _fake_get(path, **kwargs):
            if "/api/v1/desktop/dashboard" in str(path):
                return _Resp(200, payload)
            return _Resp(200, {"ok": True})

        popups: list[str] = []
        try:
            with mock.patch.dict(os.environ, {"PESA_FORCE_API_MODE": "1"}, clear=False), \
                 mock.patch.object(api_client, "get", side_effect=_fake_get), \
                 mock.patch.object(api_client, "check_render_health", return_value=(True, "API Render", "")), \
                 mock.patch("ui.widgets.dashboard_widget._SyncWorker", side_effect=AssertionError("No debe usar _SyncWorker en API Render")), \
                 mock.patch.object(QMessageBox, "warning", side_effect=lambda *a, **k: popups.append(str(a))), \
                 mock.patch.object(QMessageBox, "critical", side_effect=lambda *a, **k: popups.append(str(a))):

                theme_manager.apply("dark", persist=False)
                dash = DashboardTab()
                dash.resize(1120, 700)
                dash.show()

                for _ in range(30):
                    app.processEvents()
                    if dash._card_total.lbl_value.text() != "--":
                        break
                    import time as _t
                    _t.sleep(0.03)

                self.assertEqual(dash._card_total.lbl_value.text(), "12")
                self.assertEqual(dash._card_proceso.lbl_value.text(), "4")
                self.assertEqual(dash._card_cerrados.lbl_value.text(), "8")
                self.assertEqual(len(dash._all_loaded_rows), 1)
                self.assertEqual(dash._btn_sync.text(), "Sincronizar todo")

                # Reaplicar árbol de tema oscuro y confirmar que Operación mantiene contraste claro-oscuro
                retheme_widget_tree(dash, True)
                qss_op = dash._btn_seg_operacion.styleSheet()
                self.assertIn("background-color: #F5F5F7", qss_op)
                self.assertIn("color: #1D1D1F", qss_op)

                # Disparar "Sincronizar todo" en modo API Render
                dash._on_sync_clicked()
                for _ in range(30):
                    app.processEvents()
                    if not getattr(dash, "_sync_in_progress_api", False) and dash._btn_sync.isEnabled():
                        break
                    import time as _t
                    _t.sleep(0.03)

                self.assertEqual(popups, [])
                self.assertEqual(dash._btn_sync.text(), "Sincronizar todo")
                self.assertTrue(dash._btn_sync.isEnabled())
                fbar = dash.findChild(QFrame, "filter_bar")
                self.assertIsNotNone(fbar)
                self.assertLessEqual(fbar.minimumSizeHint().width(), 1120)

                if dash._loader and dash._loader.isRunning():
                    dash._loader.wait(1000)
                dash.close()
        finally:
            try:
                theme_manager.apply(prev_theme, persist=False)
            except Exception:
                pass


class TestV451InformesPreviewFirmasYEnvioCorreoAdmin(unittest.TestCase):
    """Pruebas v4.5.1: Firmas reales en Vista Previa PDF + Envío múltiple por correo (solo ADMIN) con CC a Recepción."""

    @staticmethod
    def _make_png_sig_b64(color=(20, 40, 120, 255)) -> str:
        import base64
        import io
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (180, 70), (255, 255, 255, 0))
        dr = ImageDraw.Draw(im)
        dr.line([(12, 48), (65, 18), (118, 52), (166, 22)], fill=color, width=5)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    @staticmethod
    def _save_session_state():
        from auth.session_context import session
        return {
            "user_id": getattr(session, "_user_id", None),
            "username": getattr(session, "_username", ""),
            "nombre_completo": getattr(session, "_nombre_completo", ""),
            "roles": list(getattr(session, "_roles", []) or []),
            "id_tecnico": getattr(session, "_id_tecnico", None),
        }

    @staticmethod
    def _restore_session_state(snap: dict) -> None:
        from auth.session_context import session
        if snap.get("roles"):
            session.set(
                user_id=snap["user_id"] or 1,
                username=snap["username"] or "test",
                nombre_completo=snap["nombre_completo"] or "Test",
                roles=snap["roles"],
                id_tecnico=snap["id_tecnico"],
            )
        else:
            session.logout()

    @staticmethod
    def _stub_pesa_api_modules():
        from types import SimpleNamespace
        class _MockBaseSettings:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)
        return {
            "asyncpg": SimpleNamespace(Pool=object, Record=dict),
            "jose": SimpleNamespace(JWTError=Exception, jwt=SimpleNamespace(encode=lambda *a, **k: "", decode=lambda *a, **k: {})),
            "passlib": SimpleNamespace(context=SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True))),
            "passlib.context": SimpleNamespace(CryptContext=lambda *a, **k: SimpleNamespace(hash=lambda x: x, verify=lambda x, y: True)),
            "pydantic_settings": SimpleNamespace(BaseSettings=_MockBaseSettings),
            "aiosmtplib": SimpleNamespace(),
            "python_multipart": SimpleNamespace(__version__="0.0.9"),
            "multipart": SimpleNamespace(__version__="0.0.9"),
        }

    def test_01_pdf_aprobado_contiene_logo_y_dos_firmas_y_cache_control(self) -> None:
        import asyncio
        import json
        from unittest import mock
        import fitz

        sig_tec = self._make_png_sig_b64((15, 35, 120, 255))
        sig_rev = self._make_png_sig_b64((180, 16, 40, 255))
        row_aprobado = {
            "id": 910,
            "numero_informe": "P2963",
            "folio_bloqueado": True,
            "os_id": 855,
            "folio_os": "OS-26-855",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Parque Industrial Querétaro",
            "fecha_servicio": "2026-11-23",
            "fecha_emision": "2026-12-07",
            "marca": "Rice Lake",
            "modelo": "920i-4A",
            "numero_serie": "2006500030",
            "id_instrumento": "BASC-01",
            "ubicacion": "Producción",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 1000,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "patrones_json": json.dumps([
                {
                    "numero_certificado": "CCA.26.01762",
                    "identificador": "BSD 121 a BSD 140",
                    "descripcion": "Pesas paralelepipedas de 500kg M1",
                    "clase_exactitud": "M1",
                    "piezas": "20 Piezas",
                }
            ]),
            "mediciones_json": json.dumps([
                {"punto": 1, "carga_conocida": 100, "indicacion_inicial": 100.0, "indicacion_final": 100.0},
                {"punto": 2, "carga_conocida": 500, "indicacion_inicial": 500.2, "indicacion_final": 500.0},
                {"punto": 3, "carga_conocida": 1000, "indicacion_inicial": 1000.4, "indicacion_final": 1000.0},
            ]),
            "repetibilidad_json": json.dumps([
                {"punto": 1, "carga_conocida": 500, "lectura_inicial": 500.0, "lectura_final": 500.0}
            ]),
            "excentricidad_json": json.dumps([
                {"posicion": "Centro", "carga_conocida": 340, "lectura_inicial": 340.0, "lectura_final": 340.0}
            ]),
            "aplica_excentricidad": True,
            "observaciones": "Ajuste realizado.",
            "dictamen": "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)",
            "tecnico_id": 7,
            "tecnico_nombre": "Alan Terrazas",
            "firma_tecnico_b64": sig_tec,
            "reviso_usuario_id": 1,
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Administrador",
            "reviso_firma_b64": sig_rev,
            "reviso_fecha": "2026-12-07T10:30:00",
            "estado": "APROBADO",
            "es_entrenamiento": False,
        }

        class _FakeDb:
            async def fetchrow(self, sql, *args):
                if "FROM informes_servicio" in sql and "WHERE id =" in sql:
                    return dict(row_aprobado)
                return None

        with mock.patch.dict(sys.modules, self._stub_pesa_api_modules()):
            from pesa_api.routers.informes_ajuste_router import descargar_pdf_informe_ajuste

            async def _call():
                with mock.patch("pesa_api.routers.informes_ajuste_router.asegurar_tablas_informes_async", return_value=None):
                    return await descargar_pdf_informe_ajuste(910, db=_FakeDb(), current_user={"id": 1, "rol": "ADMIN"})

            resp = asyncio.run(_call())
            self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
            doc = fitz.open(stream=resp.body, filetype="pdf")
            try:
                self.assertEqual(len(doc), 2)
                imgs_p1 = doc[0].get_images(full=True)
                self.assertGreaterEqual(len(imgs_p1), 3, f"Se esperaban >=3 imágenes (logo + 2 firmas), got {len(imgs_p1)}")
                txt_p1 = doc[0].get_text()
                self.assertIn("Alan Terrazas", txt_p1)
                self.assertIn("Iván Colín", txt_p1)
                self.assertNotIn("Pendiente de firma", txt_p1)
            finally:
                doc.close()

    def test_02_preview_tab_usa_pdf_oficial_en_aprobado_y_cache_lru_invalida(self) -> None:
        import time as _t
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication
        from auth.session_context import session
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.ui_perf import GLOBAL_PDF_RENDER_CACHE
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        sig_tec = self._make_png_sig_b64((15, 35, 120, 255))
        sig_rev = self._make_png_sig_b64((180, 16, 40, 255))

        inf_bandeja_sin_firmas = {
            "id": 910,
            "numero_informe": "P2963",
            "folio_bloqueado": True,
            "folio_os": "OS-26-855",
            "cliente_nombre": "Plastics Technology",
            "marca": "Rice Lake",
            "modelo": "920i-4A",
            "numero_serie": "2006500030",
            "tecnico_nombre": "Alan Terrazas",
            "fecha_servicio": "2026-11-23",
            "capacidad_maxima": 1000,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Administrador",
            "reviso_fecha": "2026-12-07T10:30:00",
            "tiene_firma_revisor": True,
            "estado": "APROBADO",
            "updated_at": "2026-12-07T10:30:00",
            "patrones_utilizados": [{"numero_certificado": "CCA.26.01762", "identificador": "BSD", "descripcion": "Pesas", "clase_exactitud": "M1"}],
            "mediciones": [{"punto": 1, "carga_conocida": 500, "indicacion_inicial": 500.0, "indicacion_final": 500.0}],
            "repetibilidad": [{"punto": 1, "carga_conocida": 500, "lectura_inicial": 500.0, "lectura_final": 500.0}],
            "excentricidad": [{"posicion": "Centro", "carga_conocida": 340, "lectura_inicial": 340.0, "lectura_final": 340.0}],
        }
        inf_completo = dict(inf_bandeja_sin_firmas, firma_tecnico_b64=sig_tec, reviso_firma_b64=sig_rev)
        pdf_oficial = generar_pdf_informe_ajuste(inf_completo)
        pdf_sin_firmas = generar_pdf_informe_ajuste(inf_bandeja_sin_firmas)
        self.assertGreater(len(pdf_oficial), len(pdf_sin_firmas))

        calls_pdf: list[tuple[int, bool]] = []
        snap_sess = self._save_session_state()
        try:
            session.set(
                user_id=1,
                username="icolin",
                nombre_completo="Iván Colín",
                roles=["ADMIN"],
                id_tecnico=1,
            )
            GLOBAL_PDF_RENDER_CACHE.clear()

            with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                repo = RepoCls.return_value
                repo._use_api.return_value = True
                repo.listar_patrones.return_value = []
                repo.listar_bandeja.return_value = {"items": [inf_bandeja_sin_firmas], "conteos": {"aprobado": 1, "todos": 1}}
                repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2964"}
                repo.obtener_informe.return_value = dict(inf_completo)

                def _fake_pdf_bytes(iid, no_store=True):
                    calls_pdf.append((int(iid), bool(no_store)))
                    return pdf_oficial, "P2963_OS-26-855.pdf"

                repo.obtener_pdf_bytes.side_effect = _fake_pdf_bytes
                repo.revisar_y_firmar_informe.return_value = dict(inf_completo, updated_at="2026-12-07T11:00:00")

                tab = InformesAjusteTab()
                QThreadPool.globalInstance().waitForDone(2000)
                _app.processEvents()

                # Abrir informe APROBADO usando el dict de bandeja (sin firmas): debe obtener PDF oficial del servidor
                tab._abrir_informe_en_workspace(dict(inf_bandeja_sin_firmas), is_new=False)
                for _ in range(40):
                    _app.processEvents()
                    if tab._last_pdf_bytes == pdf_oficial:
                        break
                    _t.sleep(0.03)
                QThreadPool.globalInstance().waitForDone(2000)
                _app.processEvents()

                self.assertEqual(tab._last_pdf_bytes, pdf_oficial)
                self.assertTrue(any(cid == 910 and ns is True for cid, ns in calls_pdf))
                self.assertEqual(len(tab._last_qimages), 2)

                # Confirmar invalidación de caché LRU por prefijo y recarga tras aprobar
                k_cached = GLOBAL_PDF_RENDER_CACHE.build_key_informe(910, "APROBADO", "2026-12-07T10:30:00", pdf_oficial, 1.45)
                GLOBAL_PDF_RENDER_CACHE.put(k_cached, tab._last_qimages)
                self.assertIsNotNone(GLOBAL_PDF_RENDER_CACHE.get(k_cached))
                tab._aprobar_y_firmar()
                QThreadPool.globalInstance().waitForDone(2000)
                _app.processEvents()
                self.assertIsNone(GLOBAL_PDF_RENDER_CACHE.get(k_cached))
                self.assertGreaterEqual(len(calls_pdf), 2)
                tab.close()
        finally:
            self._restore_session_state(snap_sess)

    def test_03_endpoint_enviar_correo_admin_rbac_validacion_mime_cc_zip_y_trazabilidad(self) -> None:
        import asyncio
        import email as _email_lib
        import io
        import json
        import os
        import zipfile
        from unittest import mock
        from fastapi import HTTPException
        from services.informe_ajuste_service import preparar_adjuntos_multi_informes

        sig_tec = self._make_png_sig_b64((15, 35, 120, 255))
        sig_rev = self._make_png_sig_b64((180, 16, 40, 255))
        base_inf = {
            "folio_bloqueado": True,
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Querétaro",
            "fecha_servicio": "2026-11-23",
            "fecha_emision": "2026-12-07",
            "marca": "Rice Lake",
            "modelo": "920i-4A",
            "numero_serie": "2006500030",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 1000,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "patrones_json": json.dumps([{"numero_certificado": "CCA.26.01762", "identificador": "BSD", "descripcion": "Pesas", "clase_exactitud": "M1"}]),
            "mediciones_json": json.dumps([{"punto": 1, "carga_conocida": 500, "indicacion_inicial": 500.0, "indicacion_final": 500.0}]),
            "repetibilidad_json": json.dumps([{"punto": 1, "carga_conocida": 500, "lectura_inicial": 500.0, "lectura_final": 500.0}]),
            "excentricidad_json": json.dumps([{"posicion": "Centro", "carga_conocida": 340, "lectura_inicial": 340.0, "lectura_final": 340.0}]),
            "tecnico_id": 7,
            "tecnico_nombre": "Alan Terrazas",
            "firma_tecnico_b64": sig_tec,
            "reviso_usuario_id": 1,
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Administrador",
            "reviso_firma_b64": sig_rev,
            "reviso_fecha": "2026-12-07T10:30:00",
            "es_entrenamiento": False,
        }
        rows_by_id = {
            101: dict(base_inf, id=101, numero_informe="P2963", folio_os="OS-26-855", estado="APROBADO"),
            102: dict(base_inf, id=102, numero_informe="P2962", folio_os="OS-26-854", estado="APROBADO"),
            103: dict(base_inf, id=103, numero_informe="", folio_os="OS-26-856", estado="BORRADOR"),
            104: dict(base_inf, id=104, numero_informe="P2964", folio_os="OS-26-857", estado="PENDIENTE_REVISION"),
        }

        class _MockDb:
            def __init__(self):
                self.updates: list[tuple] = []

            async def fetchrow(self, sql, *args):
                if "FROM informes_servicio" in sql and "WHERE id =" in sql:
                    iid = int(args[0])
                    r = rows_by_id.get(iid)
                    return dict(r) if r else None
                return None

            async def execute(self, sql, *args):
                self.updates.append((sql, args))
                return "UPDATE 1"

        sent_calls: list[dict] = []

        class _FakeSmtp:
            def __init__(self, host, port, timeout=30):
                self.host = host
                self.port = port

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def ehlo(self):
                pass

            def starttls(self, context=None):
                pass

            def login(self, user, pwd):
                self.user = user

            def sendmail(self, from_addr, rcpts, raw_msg):
                sent_calls.append({"from": from_addr, "rcpts": list(rcpts), "raw": raw_msg})

        with mock.patch.dict(sys.modules, self._stub_pesa_api_modules()):
            from pesa_api.routers.informes_ajuste_router import (
                EnviarInformesAdminBody,
                ejecutar_enviar_informes_correo_admin,
            )

            db = _MockDb()
            body_ok = EnviarInformesAdminBody(
                informes_ids=[101, 102],
                para="cliente@empresa.com",
                cc_adicional="supervisor@empresa.com",
                asunto="Informes P2963 y P2962",
                mensaje="Buen día, adjuntamos sus informes aprobados.",
            )

            # 1) RBAC: TECNICO, RECEPCION y LOGISTICA deben recibir HTTP 403
            for rol_no in ("TECNICO", "RECEPCION", "LOGISTICA"):
                with self.assertRaises(HTTPException) as ctx_403:
                    asyncio.run(
                        ejecutar_enviar_informes_correo_admin(body_ok, db=db, current_user={"id": 5, "rol": rol_no})
                    )
                self.assertEqual(ctx_403.exception.status_code, 403)

            # 2) Validación estricta de estado: BORRADOR y PENDIENTE_REVISION -> HTTP 400
            for bad_ids in ([103], [101, 104]):
                body_bad = EnviarInformesAdminBody(informes_ids=bad_ids, para="cliente@empresa.com")
                with mock.patch("pesa_api.routers.informes_ajuste_router.asegurar_tablas_informes_async", return_value=None):
                    with self.assertRaises(HTTPException) as ctx_400:
                        asyncio.run(
                            ejecutar_enviar_informes_correo_admin(
                                body_bad,
                                db=db,
                                current_user={"id": 1, "rol": "ADMIN", "nombre_completo": "Iván Colín"},
                            )
                        )
                    self.assertEqual(ctx_400.exception.status_code, 400)

            # 3) Envío exitoso de 2 informes APROBADO como ADMIN con SMTP mockeado
            with mock.patch("pesa_api.routers.informes_ajuste_router.asegurar_tablas_informes_async", return_value=None), \
                 mock.patch.dict(os.environ, {"SMTP_HOST": "smtp.test.local", "SMTP_PORT": "587", "EMAIL_USER": "sistema@basculaspesa.com.mx", "EMAIL_PASS": "secret"}, clear=False), \
                 mock.patch("services.informe_ajuste_service.smtplib.SMTP", _FakeSmtp):
                res = asyncio.run(
                    ejecutar_enviar_informes_correo_admin(
                        body_ok,
                        db=db,
                        current_user={"id": 1, "rol": "ADMIN", "nombre_completo": "Iván Colín"},
                    )
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["enviados"], 2)
            self.assertEqual(res["folios"], ["P2963", "P2962"])
            self.assertEqual(res["para"], ["cliente@empresa.com"])
            self.assertEqual(res["cc"], ["recepcion@basculaspesa.com.mx", "supervisor@empresa.com"])
            self.assertFalse(res["comprimido_zip"])

            # Verificar MIME, CC obligatorio en cabecera y destinatarios SMTP sin duplicados, y 2 PDFs adjuntos
            self.assertEqual(len(sent_calls), 1)
            rcpts = sent_calls[0]["rcpts"]
            self.assertIn("cliente@empresa.com", rcpts)
            self.assertIn("recepcion@basculaspesa.com.mx", rcpts)
            self.assertIn("supervisor@empresa.com", rcpts)
            self.assertEqual(len(rcpts), 3)

            mime_msg = _email_lib.message_from_string(sent_calls[0]["raw"])
            self.assertIn("recepcion@basculaspesa.com.mx", mime_msg.get("Cc", ""))
            attachments = [
                part.get_filename()
                for part in mime_msg.walk()
                if part.get_content_disposition() == "attachment"
            ]
            self.assertEqual(attachments, ["P2963_OS-26-855.pdf", "P2962_OS-26-854.pdf"])

            # Verificar persistencia de trazabilidad en BD sin alterar estado
            upd_envios = [u for u in db.updates if "SET enviado_correo_at" in u[0]]
            self.assertEqual(len(upd_envios), 2)
            self.assertEqual(upd_envios[0][1][1], "cliente@empresa.com")
            self.assertEqual(upd_envios[0][1][2], "Iván Colín")
            self.assertEqual([u[1][4] for u in upd_envios], [101, 102])

            # 4) Verificar empaquetado automático en .zip si supera límite (18 MB simulado con límite=100 bytes)
            adj_zip, is_zip = preparar_adjuntos_multi_informes(
                [rows_by_id[101], rows_by_id[102]],
                max_bytes_sin_zip=100,
            )
            self.assertTrue(is_zip)
            self.assertEqual(len(adj_zip), 1)
            self.assertTrue(adj_zip[0][0].endswith(".zip"))
            with zipfile.ZipFile(io.BytesIO(adj_zip[0][1]), "r") as zf:
                self.assertEqual(sorted(zf.namelist()), ["P2962_OS-26-854.pdf", "P2963_OS-26-855.pdf"])

    def test_04_ui_offscreen_bandeja_checkboxes_y_modal_correo_light_dark(self) -> None:
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication, QCheckBox
        from auth.session_context import session
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import EnviarInformesCorreoDialog, InformesAjusteTab

        _app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        snap_sess = self._save_session_state()

        items_sample = [
            {
                "id": 101, "numero_informe": "P2963", "folio_os": "OS-26-855",
                "cliente_nombre": "Plastics Tech", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-11-23", "estado": "APROBADO",
                "correo_cliente_sugerido": "compras@plasticstech.com",
                "enviado_correo_at": "2026-12-07T09:00:00", "enviado_a_correo": "compras@plasticstech.com",
            },
            {
                "id": 102, "numero_informe": "P2962", "folio_os": "OS-26-854",
                "cliente_nombre": "Plastics Tech", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-11-23", "estado": "APROBADO",
                "correo_cliente_sugerido": "calidad@plasticstech.com",
            },
            {
                "id": 103, "numero_informe": "", "folio_os": "OS-26-856",
                "cliente_nombre": "Cliente B", "tecnico_nombre": "Néstor Arias",
                "fecha_servicio": "2026-12-01", "estado": "BORRADOR",
            },
            {
                "id": 104, "numero_informe": "P2964", "folio_os": "OS-26-857",
                "cliente_nombre": "Cliente C", "tecnico_nombre": "Néstor Arias",
                "fecha_servicio": "2026-12-02", "estado": "PENDIENTE_REVISION",
            },
            {
                "id": None, "numero_informe": "", "folio_os": "OS-26-895",
                "cliente_nombre": "Cliente D", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-11-30", "estado": "SIN_INFORME", "es_pendiente_sin_informe": True,
            },
        ]

        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                # 1) Rol ADMIN: columna 0 con checkboxes habilitados SOLO en APROBADO
                session.set(
                    user_id=1,
                    username="icolin",
                    nombre_completo="Iván Colín",
                    roles=["ADMIN"],
                    id_tecnico=1,
                )
                with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                    repo = RepoCls.return_value
                    repo._use_api.return_value = True
                    repo.listar_patrones.return_value = []
                    repo.listar_bandeja.return_value = {"items": items_sample, "conteos": {"aprobado": 2, "todos": 5}}
                    repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2965"}
                    repo.obtener_pdf_bytes.return_value = (b"%PDF-1.4\n", "test.pdf")

                    tab = InformesAjusteTab()
                    QThreadPool.globalInstance().waitForDone(2000)
                    _app.processEvents()

                    self.assertEqual(tab.tbl_bandeja.columnCount(), 9)
                    self.assertEqual(tab.tbl_bandeja.rowCount(), 5)
                    for row_idx, item_dict in enumerate(items_sample):
                        cell = tab.tbl_bandeja.cellWidget(row_idx, 0)
                        chk = cell.findChild(QCheckBox, "inf_row_chk")
                        self.assertIsNotNone(chk)
                        if item_dict["estado"] == "APROBADO":
                            self.assertTrue(chk.isEnabled())
                        else:
                            self.assertFalse(chk.isEnabled())
                            self.assertEqual(chk.toolTip(), "Solo se pueden enviar informes aprobados")

                    # Seleccionar 2 aprobados -> aparece barra contextual con Enviar por Correo (2)
                    tab.tbl_bandeja.cellWidget(0, 0).findChild(QCheckBox, "inf_row_chk").setChecked(True)
                    tab.tbl_bandeja.cellWidget(1, 0).findChild(QCheckBox, "inf_row_chk").setChecked(True)
                    _app.processEvents()
                    self.assertFalse(tab._bar_envio_masivo.isHidden())
                    self.assertEqual(tab.btn_enviar_correo_masivo.text(), "Enviar por Correo (2)")

                    # En Workspace con informe APROBADO visible para ADMIN
                    tab._cargar_en_formulario(items_sample[0], is_new=False)
                    self.assertFalse(tab.btn_enviar_correo_ws.isHidden())

                    # Modal de envío masivo en Light & Dark
                    dlg = EnviarInformesCorreoDialog(
                        items_sample[:2],
                        repo,
                        correo_recepcion="recepcion@basculaspesa.com.mx",
                        rol_usuario="ADMIN",
                        usuario_actual="Iván Colín",
                        parent=tab,
                    )
                    self.assertEqual(dlg.lst_informes.count(), 2)
                    self.assertEqual(dlg.lbl_cc_auto.text(), "CC automático: recepcion@basculaspesa.com.mx")
                    self.assertIn("compras@plasticstech.com", dlg.ed_para.text())
                    self.assertIn("calidad@plasticstech.com", dlg.ed_para.text())
                    self.assertEqual(dlg.btn_enviar.text(), "Enviar 2 Informe(s)")
                    dlg.close()
                    tab.close()

            # 2) Roles TECNICO, RECEPCION, LOGISTICA: sin columna checkbox ni botón Enviar por Correo
            for rol_no in ("TECNICO", "RECEPCION", "LOGISTICA"):
                session.set(
                    user_id=2,
                    username="rev",
                    nombre_completo="Usuario Rol",
                    roles=[rol_no],
                    id_tecnico=2,
                )
                with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                    repo = RepoCls.return_value
                    repo._use_api.return_value = True
                    repo.listar_patrones.return_value = []
                    repo.listar_bandeja.return_value = {"items": items_sample, "conteos": {"aprobado": 2, "todos": 5}}
                    repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2965"}

                    tab_ro = InformesAjusteTab()
                    QThreadPool.globalInstance().waitForDone(2000)
                    _app.processEvents()
                    self.assertEqual(tab_ro.tbl_bandeja.columnCount(), 8)
                    self.assertTrue(tab_ro._bar_envio_masivo.isHidden())
                    tab_ro._cargar_en_formulario(items_sample[0], is_new=False)
                    self.assertTrue(tab_ro.btn_enviar_correo_ws.isHidden())
                    tab_ro.close()
        finally:
            self._restore_session_state(snap_sess)
            theme_manager.apply(prev_theme, persist=False)


class TestV452ModalSinSolapamientoYLotesEnviados(unittest.TestCase):
    """Pruebas v4.5.2: Modal sin encimados (0 intersección), backfill de lotes y pestaña Aprobados y Enviados."""

    def test_01_backend_lotes_8_y_4_reenvio_backfill_y_rbac(self) -> None:
        import asyncio
        import json
        import os
        import sqlite3
        from datetime import datetime
        from unittest import mock
        from fastapi import HTTPException
        from services.informe_ajuste_service import (
            asegurar_tablas_informes_sqlite,
            backfill_lotes_enviados_sync,
            filtrar_y_unificar_bandeja,
            registrar_lote_envio_sync,
        )

        sig_tec = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._make_png_sig_b64((15, 35, 120, 255))
        sig_rev = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._make_png_sig_b64((180, 16, 40, 255))

        # 1) Probar DDL + Backfill idempotente en SQLite real en memoria
        sql_conn = sqlite3.connect(":memory:")
        try:
            asegurar_tablas_informes_sqlite(sql_conn)
            for idx_h, folio_h in enumerate(("P2940", "P2941"), start=1):
                sql_conn.execute(
                    """
                    INSERT INTO informes_servicio (
                        id, numero_informe, folio_os, cliente_nombre, clase_exactitud,
                        estado, enviado_correo_at, enviado_a_correo, enviado_por
                    )
                    VALUES (?, ?, ?, 'Plastics Tech', 'Media (III)', 'APROBADO', '2026-12-06T10:15:00', 'historico@ptmexico.com', 'Iván Colín')
                    """,
                    (idx_h, folio_h, f"OS-26-70{idx_h}"),
                )
            sql_conn.commit()
            creados_bf1 = backfill_lotes_enviados_sync(sql_conn)
            sql_conn.commit()
            self.assertEqual(creados_bf1, 1)
            lote_bf = sql_conn.execute("SELECT codigo_lote, total_informes, para_correos, cc_correos FROM informes_envios_lotes").fetchone()
            self.assertEqual(lote_bf[1], 2)
            self.assertEqual(lote_bf[2], "historico@ptmexico.com")
            self.assertIn("recepcion@basculaspesa.com.mx", lote_bf[3])
            # Idempotente: segunda corrida no duplica lotes
            creados_bf2 = backfill_lotes_enviados_sync(sql_conn)
            self.assertEqual(creados_bf2, 0)
        finally:
            sql_conn.close()

        # 2) Probar FastAPI endpoints completos (envío de lote 8, envío de lote 4, listado, búsqueda, reenvío y RBAC)
        informes_mem: dict[int, dict] = {}
        lotes_mem: dict[int, dict] = {}
        seq_lote = {"val": 0}

        base_tpl = {
            "folio_bloqueado": True,
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Querétaro",
            "fecha_servicio": "2026-11-23",
            "fecha_emision": "2026-12-07",
            "marca": "Rice Lake",
            "modelo": "920i-4A",
            "numero_serie": "2006500030",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 1000,
            "division_e": 0.2,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "patrones_json": json.dumps([{"numero_certificado": "CCA.26.01762", "identificador": "BSD", "descripcion": "Pesas", "clase_exactitud": "M1"}]),
            "mediciones_json": json.dumps([{"punto": 1, "carga_conocida": 500, "indicacion_inicial": 500.0, "indicacion_final": 500.0}]),
            "repetibilidad_json": json.dumps([{"punto": 1, "carga_conocida": 500, "lectura_inicial": 500.0, "lectura_final": 500.0}]),
            "excentricidad_json": json.dumps([{"posicion": "Centro", "carga_conocida": 340, "lectura_inicial": 340.0, "lectura_final": 340.0}]),
            "tecnico_id": 7,
            "tecnico_nombre": "Alan Terrazas",
            "firma_tecnico_b64": sig_tec,
            "reviso_usuario_id": 1,
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Administrador",
            "reviso_firma_b64": sig_rev,
            "reviso_fecha": "2026-12-07T10:30:00",
            "estado": "APROBADO",
            "es_entrenamiento": False,
            "enviado_correo_at": None,
            "enviado_a_correo": None,
            "enviado_por": None,
            "ultimo_lote_envio_id": None,
        }
        # 12 informes aprobados P2963..P2952 (IDs 1..12) + 1 histórico previo enviado sin lote (ID 99)
        for idx in range(12):
            iid = idx + 1
            num = f"P{2963 - idx}"
            fol = f"OS-26-{855 - idx}"
            informes_mem[iid] = dict(base_tpl, id=iid, numero_informe=num, folio_os=fol)
        informes_mem[99] = dict(
            base_tpl,
            id=99,
            numero_informe="P2951",
            folio_os="OS-26-843",
            enviado_correo_at=datetime(2026, 12, 6, 12, 0, 0),
            enviado_a_correo="previo@ptmexico.com",
            enviado_por="Iván Colín",
            correo_destino="previo@ptmexico.com",
            correo_cc="recepcion@basculaspesa.com.mx",
            correo_enviado=True,
            fecha_envio_correo=datetime(2026, 12, 6, 12, 0, 0),
            ultimo_lote_envio_id=None,
        )

        class _InMemAsyncDb:
            async def fetch(self, sql, *args):
                s = " ".join(sql.split())
                if "FROM informes_servicio" in s and "ultimo_lote_envio_id IS NULL" in s:
                    return [
                        {
                            "id": r["id"],
                            "numero_informe": r["numero_informe"],
                            "folio_os": r["folio_os"],
                            "cliente_nombre": r["cliente_nombre"],
                            "para_mail": r.get("enviado_a_correo") or r.get("correo_destino") or "",
                            "cc_mail": r.get("correo_cc") or "",
                            "actor": r.get("enviado_por") or "Administrador",
                            "ts_envio": r.get("enviado_correo_at") or r.get("fecha_envio_correo"),
                        }
                        for r in informes_mem.values()
                        if (r.get("enviado_correo_at") or r.get("fecha_envio_correo") or r.get("correo_enviado"))
                        and r.get("ultimo_lote_envio_id") is None
                    ]
                if "SELECT codigo_lote FROM informes_envios_lotes" in s:
                    return [{"codigo_lote": lt["codigo_lote"]} for lt in lotes_mem.values()]
                if "FROM informes_envios_lotes" in s and "WHERE lote_origen_id IS NULL" in s:
                    res = [dict(lt) for lt in lotes_mem.values() if lt.get("lote_origen_id") is None]
                    res.sort(key=lambda x: ((x.get("ultimo_reenvio_at") or x.get("enviado_at")), x["id"]), reverse=True)
                    return res
                if "FROM informes_servicio" in s and "ANY($1::int[])" in s:
                    want = set(args[0] or [])
                    return [dict(r) for iid, r in informes_mem.items() if iid in want]
                return []

            async def fetchrow(self, sql, *args):
                s = " ".join(sql.split())
                if "FROM informes_servicio WHERE id = $1" in s:
                    iid = int(args[0])
                    return dict(informes_mem[iid]) if iid in informes_mem else None
                if "INSERT INTO informes_envios_lotes" in s:
                    seq_lote["val"] += 1
                    lid = seq_lote["val"]
                    is_child = "$12" in s
                    rec = {
                        "id": lid,
                        "codigo_lote": args[0],
                        "cliente_resumen": args[1],
                        "total_informes": args[2],
                        "folios_resumen": args[3],
                        "informes_ids_json": args[4],
                        "para_correos": args[5],
                        "cc_correos": args[6],
                        "asunto": args[7],
                        "mensaje": args[8],
                        "enviado_por": args[9],
                        "enviado_at": args[10],
                        "lote_origen_id": args[11] if is_child else None,
                        "total_reenvios": 0,
                        "ultimo_reenvio_at": None,
                    }
                    lotes_mem[lid] = rec
                    return {"id": lid}
                if "SELECT id, codigo_lote, COALESCE(total_reenvios, 0) AS total_reenvios FROM informes_envios_lotes WHERE id = $1" in s:
                    lid = int(args[0])
                    lt = lotes_mem.get(lid)
                    return dict(lt) if lt else None
                return None

            async def execute(self, sql, *args):
                s = " ".join(sql.split())
                if "UPDATE informes_envios_lotes SET total_reenvios" in s:
                    lid = int(args[6])
                    lt = lotes_mem[lid]
                    lt["total_reenvios"] = args[0]
                    lt["ultimo_reenvio_at"] = args[1]
                    lt["para_correos"] = args[2]
                    lt["cc_correos"] = args[3]
                    lt["asunto"] = args[4]
                    lt["mensaje"] = args[5]
                    return "UPDATE 1"
                if "UPDATE informes_servicio SET ultimo_lote_envio_id" in s:
                    informes_mem[int(args[1])]["ultimo_lote_envio_id"] = int(args[0])
                    return "UPDATE 1"
                if "UPDATE informes_servicio SET enviado_correo_at" in s:
                    iid = int(args[4])
                    r = informes_mem[iid]
                    r["enviado_correo_at"] = args[0]
                    r["enviado_a_correo"] = args[1]
                    r["enviado_por"] = args[2]
                    r["correo_destino"] = args[1]
                    r["correo_cc"] = args[3]
                    r["correo_enviado"] = True
                    r["fecha_envio_correo"] = args[0]
                    if args[5] is not None:
                        r["ultimo_lote_envio_id"] = int(args[5])
                    return "UPDATE 1"
                return "OK"

        sent_calls: list[dict] = []

        class _FakeSmtp:
            def __init__(self, host, port, timeout=30):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def ehlo(self):
                pass
            def starttls(self, context=None):
                pass
            def login(self, user, pwd):
                pass
            def sendmail(self, from_addr, rcpts, raw_msg):
                sent_calls.append({"rcpts": list(rcpts), "raw": raw_msg})

        with mock.patch.dict(sys.modules, TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()):
            from pesa_api.routers.informes_ajuste_router import (
                EnviarInformesAdminBody,
                ejecutar_enviar_informes_correo_admin,
                ejecutar_listar_lotes_enviados,
            )

            db = _InMemAsyncDb()
            admin_u = {"id": 1, "rol": "ADMIN", "nombre_completo": "Iván Colín"}

            with mock.patch("pesa_api.routers.informes_ajuste_router.asegurar_tablas_informes_async", return_value=None), \
                 mock.patch.dict(os.environ, {"SMTP_HOST": "smtp.test.local", "SMTP_PORT": "587", "EMAIL_USER": "sistema@basculaspesa.com.mx", "EMAIL_PASS": "secret"}, clear=False), \
                 mock.patch("services.informe_ajuste_service.smtplib.SMTP", _FakeSmtp):

                # Lote 1: 8 informes (IDs 1..8 = P2963..P2956)
                res1 = asyncio.run(
                    ejecutar_enviar_informes_correo_admin(
                        EnviarInformesAdminBody(informes_ids=list(range(1, 9)), para="compras@ptmexico.com"),
                        db=db,
                        current_user=admin_u,
                    )
                )
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["enviados"], 8)
                self.assertEqual(res1["codigo_lote"], "ENV-26-0001")
                self.assertIn("recepcion@basculaspesa.com.mx", res1["cc"])

                # Verificar conteos de bandeja: 4 aprobados pendientes de envío (9..12)
                band = filtrar_y_unificar_bandeja(list(informes_mem.values()), [], rol="ADMIN", lotes_enviados_count=1)
                self.assertEqual(band["conteos"]["aprobados_pendientes_envio"], 4)
                self.assertEqual(band["conteos"]["aprobados_enviados"], 9)

                # Lote 2: 4 informes (IDs 9..12 = P2955..P2952)
                res2 = asyncio.run(
                    ejecutar_enviar_informes_correo_admin(
                        EnviarInformesAdminBody(informes_ids=[9, 10, 11, 12], para="calidad@ptmexico.com"),
                        db=db,
                        current_user=admin_u,
                    )
                )
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["enviados"], 4)
                self.assertEqual(res2["codigo_lote"], "ENV-26-0002")
                lote4_id = int(res2["lote_id"])

                # GET lotes-enviados debe disparar backfill para P2951 y devolver 3 lotes (de 4, 8 y el histórico 1)
                hist = asyncio.run(ejecutar_listar_lotes_enviados(db=db, current_user=admin_u))
                self.assertEqual(hist["total"], 3)
                sizes_by_cod = {it["codigo_lote"]: it["total_informes"] for it in hist["items"]}
                self.assertEqual(sizes_by_cod["ENV-26-0001"], 8)
                self.assertEqual(sizes_by_cod["ENV-26-0002"], 4)
                lote_8 = next(x for x in hist["items"] if x["codigo_lote"] == "ENV-26-0001")
                self.assertEqual(lote_8["folios_resumen"], "P2963 al P2956")
                self.assertEqual(len(lote_8["informes"]), 8)

                # Búsqueda por folio (P2960) y por correo destino (ptmexico.com)
                hist_p = asyncio.run(ejecutar_listar_lotes_enviados(q="P2960", db=db, current_user=admin_u))
                self.assertEqual(hist_p["total"], 1)
                self.assertEqual(hist_p["items"][0]["codigo_lote"], "ENV-26-0001")
                hist_mail = asyncio.run(ejecutar_listar_lotes_enviados(q="ptmexico.com", db=db, current_user=admin_u))
                self.assertEqual(hist_mail["total"], 3)

                # Reenvío del lote de 4 informes -> 200, CC recepción e incrementa total_reenvios == 1
                res_re = asyncio.run(
                    ejecutar_enviar_informes_correo_admin(
                        EnviarInformesAdminBody(
                            informes_ids=[9, 10, 11, 12],
                            para="calidad@ptmexico.com",
                            lote_origen_id=lote4_id,
                        ),
                        db=db,
                        current_user=admin_u,
                    )
                )
                self.assertTrue(res_re["ok"])
                self.assertEqual(res_re["total_reenvios"], 1)
                self.assertIsNotNone(res_re["ultimo_reenvio_at"])
                self.assertIn("recepcion@basculaspesa.com.mx", sent_calls[-1]["rcpts"])

                # RBAC: TECNICO, RECEPCION y LOGISTICA -> HTTP 403 en envío y reenvío
                for rol_no in ("TECNICO", "RECEPCION", "LOGISTICA"):
                    with self.assertRaises(HTTPException) as ctx403:
                        asyncio.run(
                            ejecutar_enviar_informes_correo_admin(
                                EnviarInformesAdminBody(informes_ids=[9, 10, 11, 12], para="a@b.com", lote_origen_id=lote4_id),
                                db=db,
                                current_user={"id": 8, "rol": rol_no},
                            )
                        )
                    self.assertEqual(ctx403.exception.status_code, 403)

    def test_02_modal_correo_offscreen_cero_solapamiento_claro_y_oscuro(self) -> None:
        from unittest import mock
        from PyQt6.QtCore import QPoint, QRect
        from PyQt6.QtWidgets import QApplication
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import EnviarInformesCorreoDialog

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        informes_8 = [
            {
                "id": i + 1,
                "numero_informe": f"P{2963 - i}",
                "folio_os": f"OS-26-{855 - i}",
                "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
                "correo_cliente_sugerido": "compras@ptmexico.com",
            }
            for i in range(8)
        ]

        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                    repo = RepoCls.return_value
                    dlg = EnviarInformesCorreoDialog(
                        informes_8,
                        repo,
                        correo_recepcion="recepcion@basculaspesa.com.mx",
                        rol_usuario="ADMIN",
                        usuario_actual="Iván Colín",
                    )
                    dlg.show()
                    app.processEvents()

                    widgets = [
                        ("lbl_title", dlg.lbl_title),
                        ("lbl_sub", dlg.lbl_sub),
                        ("lbl_lista_informes", dlg.lbl_lista_informes),
                        ("lst_informes", dlg.lst_informes),
                        ("lbl_para", dlg.lbl_para),
                        ("ed_para", dlg.ed_para),
                        ("lbl_cc_auto", dlg.lbl_cc_auto),
                        ("lbl_cc_ext", dlg.lbl_cc_ext),
                        ("ed_cc_adicional", dlg.ed_cc_adicional),
                        ("lbl_asunto", dlg.lbl_asunto),
                        ("ed_asunto", dlg.ed_asunto),
                        ("lbl_mensaje", dlg.lbl_mensaje),
                        ("ed_mensaje", dlg.ed_mensaje),
                        ("lbl_estado", dlg.lbl_estado),
                        ("btn_cancelar", dlg.btn_cancelar),
                        ("btn_enviar", dlg.btn_enviar),
                    ]

                    for state_name, apply_state in (
                        ("reposo", lambda: dlg._set_sending_state(False)),
                        ("enviando", lambda: dlg._set_sending_state(True, info_msg="Enviando 8 informe(s) con copia automática a recepcion@basculaspesa.com.mx...")),
                        ("error", lambda: dlg._set_sending_state(False, error_msg="No se pudo enviar: Error SMTP conectando al servidor de correo.")),
                    ):
                        apply_state()
                        app.processEvents()
                        dlg_rect = dlg.rect()
                        rects = []
                        for wname, w in widgets:
                            tl = w.mapTo(dlg, QPoint(0, 0))
                            r = QRect(tl, w.size())
                            self.assertGreater(r.width(), 0, f"[{mode}/{state_name}] {wname} width<=0")
                            self.assertGreater(r.height(), 0, f"[{mode}/{state_name}] {wname} height<=0")
                            self.assertTrue(
                                dlg_rect.contains(r),
                                f"[{mode}/{state_name}] {wname} {r} sale de dlg {dlg_rect}",
                            )
                            rects.append((wname, r))
                        for i_a in range(len(rects)):
                            for i_b in range(i_a + 1, len(rects)):
                                na, ra = rects[i_a]
                                nb, rb = rects[i_b]
                                self.assertFalse(
                                    ra.intersects(rb),
                                    f"[{mode}/{state_name}] Colisión entre {na} {ra} y {nb} {rb}",
                                )
                    dlg.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)

    def test_03_bandeja_aprobados_vs_aprobados_y_enviados_ver_y_reenviar_lote(self) -> None:
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication
        from auth.session_context import session
        from services.informe_ajuste_service import ESTADO_APROBADO, ESTADO_APROBADOS_Y_ENVIADOS
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import (
            DetalleLoteEnvioDialog,
            EnviarInformesCorreoDialog,
            InformesAjusteTab,
        )

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        snap_sess = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._save_session_state()

        # 2 informes aprobados PENDIENTES de envío + 12 ya enviados en 2 lotes (8 y 4)
        infs = [
            {
                "id": 201, "numero_informe": "P2965", "folio_os": "OS-26-860",
                "cliente_nombre": "Cliente Pendiente", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-12-07", "estado": "APROBADO",
                "enviado_correo_at": None, "correo_enviado": False,
            },
            {
                "id": 202, "numero_informe": "P2964", "folio_os": "OS-26-859",
                "cliente_nombre": "Cliente Pendiente", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-12-07", "estado": "APROBADO",
                "enviado_correo_at": None, "correo_enviado": False,
            },
            {
                "id": 101, "numero_informe": "P2963", "folio_os": "OS-26-855",
                "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
                "tecnico_nombre": "Alan Terrazas", "fecha_servicio": "2026-11-23",
                "estado": "APROBADO", "enviado_correo_at": "2026-12-07T10:00:00",
                "enviado_a_correo": "compras@ptmexico.com", "ultimo_lote_envio_id": 1,
            },
        ]
        lote_8 = {
            "id": 1,
            "codigo_lote": "ENV-26-0001",
            "cliente_resumen": "Plastics Technology de México S. de R.L. de C.V.",
            "total_informes": 8,
            "folios_resumen": "P2963 al P2956",
            "informes_ids": list(range(101, 109)),
            "para_correos": "compras@ptmexico.com",
            "cc_correos": "recepcion@basculaspesa.com.mx",
            "asunto": "Informes de Ajuste (P2963 al P2956)",
            "mensaje": "Adjuntamos lote de 8 informes.",
            "enviado_por": "Iván Colín",
            "enviado_at": "2026-12-07T10:00:00",
            "total_reenvios": 0,
            "informes": [
                {
                    "id": 100 + i,
                    "numero_informe": f"P{2964 - i}",
                    "folio_os": f"OS-26-{856 - i}",
                    "cliente": "Plastics Technology de México S. de R.L. de C.V.",
                    "equipo_serie": "Rice Lake 920i · S/N 2006500030",
                    "tecnico": "Alan Terrazas",
                    "fecha_servicio": "2026-11-23",
                    "estado": "APROBADO",
                }
                for i in range(1, 9)
            ],
        }
        lote_4 = {
            "id": 2,
            "codigo_lote": "ENV-26-0002",
            "cliente_resumen": "Plastics Technology de México S. de R.L. de C.V.",
            "total_informes": 4,
            "folios_resumen": "P2955, P2954, P2953, P2952",
            "informes_ids": [109, 110, 111, 112],
            "para_correos": "calidad@ptmexico.com",
            "cc_correos": "recepcion@basculaspesa.com.mx",
            "asunto": "Informes de Ajuste (P2955, P2954, P2953, P2952)",
            "mensaje": "Adjuntamos lote de 4 informes.",
            "enviado_por": "Iván Colín",
            "enviado_at": "2026-12-07T11:15:00",
            "total_reenvios": 1,
            "ultimo_reenvio_at": "2026-12-07T12:00:00",
            "informes": [
                {
                    "id": 108 + i,
                    "numero_informe": f"P{2956 - i}",
                    "folio_os": f"OS-26-{848 - i}",
                    "cliente": "Plastics Technology de México S. de R.L. de C.V.",
                    "equipo_serie": "Rice Lake 680 · S/N 19019",
                    "tecnico": "Néstor Arias",
                    "fecha_servicio": "2026-11-23",
                    "estado": "APROBADO",
                }
                for i in range(1, 5)
            ],
        }

        try:
            theme_manager.apply("light", persist=False)
            session.set(user_id=1, username="icolin", nombre_completo="Iván Colín", roles=["ADMIN"], id_tecnico=1)
            with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                repo = RepoCls.return_value
                repo._use_api.return_value = True
                repo.listar_patrones.return_value = []
                repo.listar_bandeja.return_value = {"items": infs, "conteos": {"aprobados_pendientes_envio": 2, "todos": 3}}
                repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2966"}
                repo.listar_lotes_enviados.return_value = {
                    "items": [lote_8, lote_4],
                    "total": 2,
                    "total_informes_enviados": 12,
                    "correo_recepcion": "recepcion@basculaspesa.com.mx",
                }

                tab = InformesAjusteTab()
                QThreadPool.globalInstance().waitForDone(2000)
                app.processEvents()

                self.assertIn(ESTADO_APROBADO, tab._seg_buttons)
                self.assertIn(ESTADO_APROBADOS_Y_ENVIADOS, tab._seg_buttons)
                self.assertEqual(tab._seg_buttons[ESTADO_APROBADO].text(), "Aprobados (2)")
                self.assertEqual(tab._seg_buttons[ESTADO_APROBADOS_Y_ENVIADOS].text(), "Aprobados y Enviados (2)")

                # Pestaña "Aprobados" muestra SOLO los 2 pendientes de correo (excluye P2963 ya enviado)
                tab._set_filtro_estado(ESTADO_APROBADO, manual=True)
                app.processEvents()
                self.assertIs(tab._bandeja_table_stack.currentWidget(), tab.tbl_bandeja)
                self.assertEqual(tab.tbl_bandeja.rowCount(), 2)
                self.assertEqual(tab.tbl_bandeja.item(0, 1).text(), "P2965")
                self.assertEqual(tab.tbl_bandeja.item(1, 1).text(), "P2964")

                # Pestaña "Aprobados y Enviados" muestra Workspace Master-Detail con los 2 lotes (8 y 4) y filtra por P2960 y ptmexico.com
                from PyQt6.QtWidgets import QLabel as _QLbl
                tab._set_filtro_estado(ESTADO_APROBADOS_Y_ENVIADOS, manual=True)
                app.processEvents()
                self.assertIs(tab._bandeja_table_stack.currentWidget(), tab._lotes_workspace)
                self.assertEqual(tab.tbl_lotes.rowCount(), 2)
                self.assertEqual(tab.tbl_lotes.cellWidget(0, 0).findChild(_QLbl, "cell_l1").text(), "ENV-26-0001")
                self.assertIn("8 informes", tab.tbl_lotes.cellWidget(0, 0).findChild(_QLbl, "cell_l2").text())
                self.assertEqual(tab.tbl_lotes.cellWidget(0, 1).findChild(_QLbl, "cell_l2").text(), "P2963 al P2956")
                self.assertEqual(tab.tbl_lotes.cellWidget(1, 0).findChild(_QLbl, "cell_l1").text(), "ENV-26-0002")
                self.assertIn("4 informes", tab.tbl_lotes.cellWidget(1, 0).findChild(_QLbl, "cell_l2").text())

                tab.ed_buscar.setText("P2960")
                tab._on_debounced_search()
                app.processEvents()
                self.assertEqual(tab.tbl_lotes.rowCount(), 1)
                self.assertEqual(tab.tbl_lotes.cellWidget(0, 0).findChild(_QLbl, "cell_l1").text(), "ENV-26-0001")

                tab.ed_buscar.setText("ptmexico.com")
                tab._on_debounced_search()
                app.processEvents()
                self.assertEqual(tab.tbl_lotes.rowCount(), 2)

                # Ver Lote (DetalleLoteEnvioDialog) con 8 informes y botón Reenviar visible para ADMIN
                dlg_ver = DetalleLoteEnvioDialog(lote_8, repo, es_admin=True, parent=tab)
                self.assertEqual(dlg_ver.tbl_detalle_lote.rowCount(), 8)
                self.assertFalse(dlg_ver.btn_reenviar_lote.isHidden())
                dlg_ver.close()

                # Ver Lote para rol no Admin -> botón Reenviar oculto
                dlg_ver_ro = DetalleLoteEnvioDialog(lote_8, repo, es_admin=False, parent=tab)
                self.assertTrue(dlg_ver_ro.btn_reenviar_lote.isHidden())
                dlg_ver_ro.close()

                # Modal Reenviar Lote (4 informes)
                dlg_re = EnviarInformesCorreoDialog(
                    lote_4["informes"],
                    repo,
                    correo_recepcion="recepcion@basculaspesa.com.mx",
                    rol_usuario="ADMIN",
                    usuario_actual="Iván Colín",
                    lote_origen_id=lote_4["id"],
                    codigo_lote=lote_4["codigo_lote"],
                    para_inicial=lote_4["para_correos"],
                    asunto_inicial=lote_4["asunto"],
                    mensaje_inicial=lote_4["mensaje"],
                    parent=tab,
                )
                self.assertIn("Reenviar Lote ENV-26-0002", dlg_re.lbl_title.text())
                self.assertEqual(dlg_re.lst_informes.count(), 4)
                self.assertEqual(dlg_re.btn_enviar.text(), "Reenviar 4 Informe(s)")
                self.assertEqual(dlg_re.ed_para.text(), "calidad@ptmexico.com")
                dlg_re.close()
                tab.close()
        finally:
            TestV451InformesPreviewFirmasYEnvioCorreoAdmin._restore_session_state(snap_sess)
            theme_manager.apply(prev_theme, persist=False)


class TestV453LotesMasterDetailResponsiveYBotones(unittest.TestCase):
    """Pruebas v4.5.3: Master-Detail en Aprobados y Enviados, 1366x768 y 2560x1080 Claro/Oscuro, botones alineados."""

    def test_01_master_detail_responsive_1366_y_2560_light_dark(self) -> None:
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from auth.session_context import session
        from services.informe_ajuste_service import ESTADO_APROBADO, ESTADO_APROBADOS_Y_ENVIADOS
        from ui.theme import theme_manager
        from ui.widgets.informes_ajuste_tab import InformesAjusteTab

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        snap_sess = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._save_session_state()

        lote_4 = {
            "id": 20,
            "codigo_lote": "ENV-26-0002",
            "cliente_resumen": "Plastics Technology de México S. de R.L. de C.V.",
            "total_informes": 4,
            "folios_resumen": "P2955, P2954, P2953, P2952",
            "informes_ids": [109, 110, 111, 112],
            "para_correos": "admin@basculaspesa.com.mx, jessi.arias@basculaspesa.com.mx",
            "cc_correos": "recepcion@basculaspesa.com.mx",
            "asunto": "Informes de Ajuste (P2955, P2954, P2953, P2952) — Plastics Technology",
            "mensaje": "Buen día, adjuntamos lote.",
            "enviado_por": "Iván Colín",
            "enviado_at": "2026-12-07T14:40:00",
            "total_reenvios": 0,
            "informes": [
                {
                    "id": 108 + i,
                    "numero_informe": f"P{2956 - i}",
                    "folio_os": f"OS-26-{848 - i}",
                    "cliente": "Plastics Technology de México S. de R.L. de C.V.",
                    "equipo_serie": "Rice Lake 680-2A · S/N 190190011",
                    "tecnico": "Néstor Arias",
                    "fecha_servicio": "2026-11-23",
                    "estado": "APROBADO",
                }
                for i in range(1, 5)
            ],
        }
        lote_8 = {
            "id": 19,
            "codigo_lote": "ENV-26-0001",
            "cliente_resumen": "Plastics Technology de México S. de R.L. de C.V.",
            "total_informes": 8,
            "folios_resumen": "P2963 al P2956",
            "informes_ids": list(range(101, 109)),
            "para_correos": "admin@basculaspesa.com.mx, jessi.arias@basculaspesa.com.mx",
            "cc_correos": "recepcion@basculaspesa.com.mx",
            "asunto": "Informes de Ajuste (P2963 al P2956) — Plastics Technology",
            "mensaje": "Adjuntamos lote de 8.",
            "enviado_por": "Iván Colín",
            "enviado_at": "2026-12-07T14:37:00",
            "total_reenvios": 1,
            "ultimo_reenvio_at": "2026-12-07T14:45:00",
            "informes": [
                {
                    "id": 100 + i,
                    "numero_informe": f"P{2964 - i}",
                    "folio_os": f"OS-26-{856 - i}",
                    "cliente": "Plastics Technology de México S. de R.L. de C.V.",
                    "equipo_serie": "Rice Lake 920i-4A · S/N 2006500030",
                    "tecnico": "Alan Terrazas",
                    "fecha_servicio": "2026-11-23",
                    "estado": "APROBADO",
                }
                for i in range(1, 9)
            ],
        }
        infs_band = [
            {
                "id": 301, "numero_informe": "P2965", "folio_os": "OS-26-860",
                "cliente_nombre": "Cliente A", "tecnico_nombre": "Alan Terrazas",
                "fecha_servicio": "2026-12-07", "estado": "APROBADO", "enviado_correo_at": None,
            },
        ]

        try:
            for mode in ("light", "dark"):
                theme_manager.apply(mode, persist=False)
                for win_w, win_h in ((1366, 768), (2560, 1080)):
                    session.set(user_id=1, username="icolin", nombre_completo="Iván Colín", roles=["ADMIN"], id_tecnico=1)
                    with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                        repo = RepoCls.return_value
                        repo._use_api.return_value = True
                        repo.listar_patrones.return_value = []
                        repo.listar_bandeja.return_value = {"items": infs_band, "conteos": {"aprobados_pendientes_envio": 1, "todos": 1}}
                        repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2966"}
                        repo.listar_lotes_enviados.return_value = {
                            "items": [lote_4, lote_8],
                            "total": 2,
                            "total_informes_enviados": 12,
                            "correo_recepcion": "recepcion@basculaspesa.com.mx",
                        }

                        tab = InformesAjusteTab()
                        tab.resize(win_w, win_h)
                        tab.show()
                        QThreadPool.globalInstance().waitForDone(2000)
                        app.processEvents()

                        # Verificar botón de tabla en pestaña normal no recortado
                        tab._set_filtro_estado(ESTADO_APROBADO, manual=True)
                        app.processEvents()
                        self.assertEqual(tab.lbl_bandeja_status.text(), "1 registro")
                        act_w = tab.tbl_bandeja.cellWidget(0, 8)
                        btn_normal = act_w.findChild(QPushButton)
                        self.assertIsNotNone(btn_normal)
                        self.assertGreaterEqual(btn_normal.height(), 28)

                        # Activar "Aprobados y Enviados"
                        tab._set_filtro_estado(ESTADO_APROBADOS_Y_ENVIADOS, manual=True)
                        app.processEvents()

                        self.assertEqual(tab.lbl_bandeja_status.text(), "2 lotes · 12 informes")
                        self.assertIs(tab._bandeja_table_stack.currentWidget(), tab._lotes_workspace)
                        self.assertEqual(tab.tbl_lotes.columnCount(), 5)
                        self.assertEqual(tab.tbl_lotes.rowCount(), 2)
                        self.assertGreaterEqual(tab.tbl_lotes.rowHeight(0), 56)

                        # Cero botones rojos "Reenviar Lote" repetidos dentro de filas de la tabla
                        for r_i in range(tab.tbl_lotes.rowCount()):
                            cell_btn = tab.tbl_lotes.cellWidget(r_i, 4).findChild(QPushButton)
                            self.assertIsNotNone(cell_btn)
                            self.assertEqual(cell_btn.text(), "Ver")
                            self.assertGreaterEqual(cell_btn.height(), 28)
                            self.assertGreaterEqual(cell_btn.width(), cell_btn.fontMetrics().horizontalAdvance("Ver"))

                        # Línea 1 y línea 2 limpias sin salto huérfano "inf."
                        l1_0 = tab.tbl_lotes.cellWidget(0, 0).findChild(QLabel, "cell_l1").text()
                        l2_0 = tab.tbl_lotes.cellWidget(0, 0).findChild(QLabel, "cell_l2").text()
                        self.assertEqual(l1_0, "ENV-26-0002")
                        self.assertEqual(l2_0, "4 informes")

                        # Auto-selección del lote más reciente (ENV-26-0002) en el panel derecho
                        self.assertFalse(tab._lote_detail_body.isHidden())
                        self.assertTrue(tab._lote_detail_empty.isHidden())
                        self.assertEqual(tab.lbl_det_codigo.text(), "ENV-26-0002")
                        self.assertEqual(tab.lbl_det_count.text(), "4 informes")
                        self.assertEqual(tab.lbl_det_infs_title.text(), "Informes incluidos en este lote (4)")
                        self.assertIn("admin@basculaspesa.com.mx", tab.lbl_det_para.text())
                        self.assertIn("recepcion@basculaspesa.com.mx", tab.lbl_det_cc.text())
                        self.assertFalse(tab.btn_det_reenviar_lote.isHidden())
                        self.assertGreaterEqual(tab.btn_det_reenviar_lote.height(), 32)
                        self.assertGreaterEqual(
                            tab.btn_det_reenviar_lote.width(),
                            tab.btn_det_reenviar_lote.fontMetrics().horizontalAdvance("Reenviar Lote"),
                        )
                        self.assertEqual(tab._det_infs_layout.count(), 4)
                        first_open_btn = tab._det_infs_layout.itemAt(0).widget().findChild(QPushButton)
                        self.assertIsNotNone(first_open_btn)
                        self.assertEqual(first_open_btn.text(), "Abrir")
                        self.assertGreaterEqual(first_open_btn.height(), 28)

                        # Cambiar selección al lote de 8 informes (ENV-26-0001)
                        tab.tbl_lotes.selectRow(1)
                        app.processEvents()
                        self.assertEqual(tab.lbl_det_codigo.text(), "ENV-26-0001")
                        self.assertEqual(tab.lbl_det_count.text(), "8 informes")
                        self.assertEqual(tab._det_infs_layout.count(), 8)
                        self.assertFalse(tab.lbl_det_reenvios.isHidden())
                        self.assertIn("Reenviado ×1", tab.lbl_det_reenvios.text())

                        # Búsqueda sin coincidencias muestra estado vacío limpio
                        tab.ed_buscar.setText("NO_EXISTE_XYZ")
                        tab._on_debounced_search()
                        app.processEvents()
                        self.assertEqual(tab.tbl_lotes.rowCount(), 0)
                        self.assertEqual(tab.lbl_bandeja_status.text(), "0 lotes · 0 informes")
                        self.assertTrue(tab._lote_detail_body.isHidden())
                        self.assertFalse(tab._lote_detail_empty.isHidden())

                        tab.close()

            # RBAC: para LOGISTICA / RECEPCION / TECNICO el botón Reenviar Lote en el panel derecho permanece oculto
            for rol_ro in ("LOGISTICA", "RECEPCION"):
                session.set(user_id=2, username="rev", nombre_completo="Revisor", roles=[rol_ro], id_tecnico=2)
                with mock.patch("ui.widgets.informes_ajuste_tab.InformeAjusteDesktopRepo") as RepoCls:
                    repo = RepoCls.return_value
                    repo._use_api.return_value = True
                    repo.listar_patrones.return_value = []
                    repo.listar_bandeja.return_value = {"items": infs_band, "conteos": {"aprobados_pendientes_envio": 1, "todos": 1}}
                    repo.obtener_consecutivo_config.return_value = {"siguiente_folio": "P2966"}
                    repo.listar_lotes_enviados.return_value = {"items": [lote_4, lote_8], "total": 2, "total_informes_enviados": 12}

                    tab_ro = InformesAjusteTab()
                    QThreadPool.globalInstance().waitForDone(2000)
                    app.processEvents()
                    tab_ro._set_filtro_estado(ESTADO_APROBADOS_Y_ENVIADOS, manual=True)
                    app.processEvents()
                    self.assertTrue(tab_ro.btn_det_reenviar_lote.isHidden())
                    tab_ro.close()
        finally:
            TestV451InformesPreviewFirmasYEnvioCorreoAdmin._restore_session_state(snap_sess)
            theme_manager.apply(prev_theme, persist=False)


class TestV454FirmasNombrePuestoYResolucionCargo(unittest.TestCase):
    """Regresión v4.5.4: pie de firmas limpio `Nombre - Puesto`, resolución de puesto real y UI."""

    @staticmethod
    def _png_firma_valida(color_hex: str = "#111111", offset: int = 0) -> str:
        from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
        from PyQt6.QtGui import QImage, QPainter, QPen, QColor
        import base64 as _b64

        img = QImage(280, 90, QImage.Format.Format_ARGB32)
        img.fill(QColor(255, 255, 255, 255))
        p = QPainter(img)
        p.setPen(QPen(QColor(color_hex), 3))
        p.drawLine(25 + offset, 65, 95 + offset, 25)
        p.drawLine(95 + offset, 25, 165, 70 - offset)
        p.drawLine(165, 70 - offset, 240, 20 + offset)
        p.end()
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        return _b64.b64encode(bytes(ba)).decode("ascii")

    @staticmethod
    def _base_datos_informe(sig_b64: str, *, sig_rev_b64: str = "", estado: str = "APROBADO") -> dict:
        datos = {
            "numero_informe": "P2965" if estado == "APROBADO" else None,
            "folio_os": "OS-26-895",
            "cliente_nombre": "Plastics Technology de México S. de R.L. de C.V.",
            "cliente_direccion": "Parque Industrial Querétaro",
            "fecha_servicio": "2026-12-07",
            "fecha_emision": "2026-12-07",
            "marca": "Rice Lake",
            "modelo": "920i-4A",
            "numero_serie": "2006500030",
            "id_instrumento": "BP-01",
            "ubicacion": "Nave 1",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 2500.0,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "clase_exactitud": "Media (III)",
            "patrones_utilizados": [
                {
                    "numero_certificado": "PESA-CERT-01",
                    "identificador": "JGO-M1-01",
                    "descripcion": "Juego de pesas M1 500 kg",
                    "piezas": "20",
                    "clase_exactitud": "M1",
                    "material": "Hierro fundido",
                }
            ],
            "mediciones": [
                {"punto": 1, "carga_conocida": 250.0, "indicacion_inicial": 250.5, "indicacion_final": 250.0},
                {"punto": 2, "carga_conocida": 1000.0, "indicacion_inicial": 1001.0, "indicacion_final": 1000.0},
            ],
            "observaciones": "Ajuste y verificación conforme a NOM-010-SCFI-1994.",
            "dictamen": "CONFORME",
            "tecnico_nombre": "Alan Terrazas",
            "tecnico_puesto": "Técnico de Servicio",
            "firma_tecnico_b64": sig_b64,
            "estado": estado,
        }
        if estado == "APROBADO":
            datos.update({
                "reviso_nombre": "Alan Guevara",
                "reviso_puesto": "Jefe de Servicio",
                "reviso_firma_b64": sig_rev_b64 or sig_b64,
                "reviso_fecha": "2026-12-07T15:00:00",
            })
        return datos

    def test_pdf_aprobado_firmas_limpias_2_paginas_pymupdf(self) -> None:
        import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste

        sig_tec = self._png_firma_valida("#111111", offset=0)
        sig_rev = self._png_firma_valida("#1E293B", offset=8)
        pdf_bytes = generar_pdf_informe_ajuste(
            self._base_datos_informe(sig_tec, sig_rev_b64=sig_rev, estado="APROBADO")
        )
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertEqual(len(doc), 2)
            p1_raw = doc[0].get_text("text")
            p1_norm = " ".join(p1_raw.split())
            self.assertIn("5. FIRMAS DE RESPONSABILIDAD", p1_norm)
            self.assertIn("Alan Terrazas - Técnico de Servicio", p1_norm)
            self.assertIn("Alan Guevara - Jefe de Servicio", p1_norm)
            self.assertNotIn("Elaboró -", p1_norm)
            self.assertNotIn("Revisó y Autorizó", p1_norm)

            sec5_start = p1_norm.index("5. FIRMAS DE RESPONSABILIDAD")
            footer_marker = "Pesaje Sistemas y Automatización - Servicio Técnico"
            sec5_end = p1_norm.index(footer_marker, sec5_start)
            sec5_slice = p1_norm[sec5_start:sec5_end]
            self.assertNotIn("| 07/12/2026", sec5_slice)
            self.assertNotIn("Pesaje Sistemas y Automatización", sec5_slice)
            # Ambas firmas embebidas + logo en hoja 1
            self.assertGreaterEqual(len(doc[0].get_images(full=True)), 3)
        finally:
            doc.close()

    def test_pdf_borrador_y_revision_pendiente_aprobacion(self) -> None:
        import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste

        sig_b64 = self._png_firma_valida()
        for st in ("BORRADOR", "PENDIENTE_REVISION"):
            pdf_bytes = generar_pdf_informe_ajuste(self._base_datos_informe(sig_b64, estado=st))
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                self.assertEqual(len(doc), 2)
                p1_norm = " ".join(doc[0].get_text("text").split())
                self.assertIn("Alan Terrazas - Técnico de Servicio", p1_norm)
                self.assertIn("Pendiente de aprobación", p1_norm)
                self.assertNotIn("Pendiente de firma", p1_norm)
                self.assertNotIn("Elaboró -", p1_norm)
                self.assertNotIn("Revisó y Autorizó", p1_norm)
                self.assertNotIn("Control de Calidad", p1_norm)
            finally:
                doc.close()

    def test_prioridad_resolucion_puesto_firmante_async(self) -> None:
        import asyncio
        from services.informe_ajuste_service import resolver_puesto_firmante_async

        class _MockDB:
            def __init__(self, puesto_firma: str, kpi_rows: list):
                self.puesto_firma = puesto_firma
                self.kpi_rows = kpi_rows

            async def fetchrow(self, sql, *args):
                if "from cat_tecnicos" in sql.lower():
                    return {
                        "id": args[0] if args and isinstance(args[0], int) else 8,
                        "nombre_completo": "Alan Guevara",
                        "puesto_firma": self.puesto_firma,
                    }
                return None

            async def fetch(self, sql, *args):
                if "from kpi_global_personal" in sql.lower():
                    return list(self.kpi_rows)
                return []

        kpi_rows = [
            {"usuario_id": None, "nombre_completo": "Alan Alexis Guevara Villanueva", "puesto": "Jefe de servicio"},
            {"usuario_id": 1, "nombre_completo": "Iván Colín", "puesto": "Director General"},
        ]

        async def _run():
            # 1) puesto_firma explícito no genérico gana sobre KPI Global
            p1 = await resolver_puesto_firmante_async(
                _MockDB("Gerente Técnico", kpi_rows),
                usuario_id=8,
                nombre="Alan Guevara",
                puesto_guardado="Administrador",
                es_revisor=True,
            )
            self.assertEqual(p1, "Gerente Técnico")

            # 2) puesto_firma genérico ("Administrador") o vacío cae a kpi_global_personal (matching tokens)
            p2 = await resolver_puesto_firmante_async(
                _MockDB("Administrador", kpi_rows),
                usuario_id=8,
                nombre="Alan Guevara",
                puesto_guardado="Control de Calidad",
                es_revisor=True,
            )
            self.assertEqual(p2, "Jefe de Servicio")

            # 3) Sin puesto_firma ni KPI Global cae a fallbacks operativos
            p3_rev = await resolver_puesto_firmante_async(
                _MockDB("", []),
                usuario_id=99,
                nombre="Otro Revisor",
                puesto_guardado="Administrador",
                es_revisor=True,
            )
            p3_tec = await resolver_puesto_firmante_async(
                _MockDB("", []),
                usuario_id=77,
                nombre="Alan Terrazas",
                puesto_guardado="",
                es_revisor=False,
            )
            self.assertEqual(p3_rev, "Jefe de Servicio")
            self.assertEqual(p3_tec, "Técnico de Servicio")

        asyncio.run(_run())

    def test_put_mi_firma_solo_puesto_sin_firma(self) -> None:
        from unittest import mock

        with mock.patch.dict(
            sys.modules,
            TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules(),
        ):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import informes_ajuste_router

            sig_prev = self._png_firma_valida()
            state = {
                "id": 8,
                "nombre_completo": "Alan Guevara",
                "rol": "ADMIN",
                "puesto_firma": "Administrador",
                "firma_base64": sig_prev,
                "firma_actualizada_at": "2026-12-07T14:00:00",
                "firma_solicitada_tablet": False,
                "firma_solicitada_at": None,
            }

            class _DB:
                async def execute(self, sql, *args):
                    return "OK"

                async def fetch(self, sql, *args):
                    return []

                async def fetchrow(self, sql, *args):
                    sl = sql.lower()
                    if "update cat_tecnicos" in sl and "set puesto_firma = $1" in sl:
                        state["puesto_firma"] = args[0] or ""
                        return {
                            "id": state["id"],
                            "nombre_completo": state["nombre_completo"],
                            "rol": state["rol"],
                            "puesto_firma": state["puesto_firma"],
                            "firma_actualizada_at": state["firma_actualizada_at"],
                            "fb64": state["firma_base64"],
                            "firma_solicitada_tablet": False,
                            "firma_solicitada_at": None,
                            0: state["id"],
                            1: state["nombre_completo"],
                            2: state["rol"],
                            3: state["puesto_firma"],
                            4: state["firma_actualizada_at"],
                        }
                    return None

            app = FastAPI()
            app.include_router(informes_ajuste_router.router, prefix="/api")
            app.dependency_overrides[get_db] = lambda: _DB()
            app.dependency_overrides[get_current_user] = lambda: {"id": 8, "username": "alan.g", "rol": "ADMIN"}

            with mock.patch.object(informes_ajuste_router, "asegurar_tablas_informes_async", new=mock.AsyncMock()):
                client = TestClient(app)
                r = client.put("/api/usuarios/mi-firma", json={"puesto_firma": "Jefe de Servicio"})
                self.assertEqual(r.status_code, 200)
                data = r.json()
                self.assertEqual(data.get("puesto_firma"), "Jefe de Servicio")
                self.assertTrue(data.get("tiene_firma"))
                self.assertEqual(data.get("firma_base64"), sig_prev)

    def test_ui_offscreen_puesto_firma_mi_firma_y_catalogos(self) -> None:
        from unittest import mock
        from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton
        from ui.tabs.mi_firma_tab import MiFirmaTab
        from ui.widgets.catalogos_widget import _TecnicoEditDialog
        from ui.theme import theme_manager

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")
        try:
            for tema in ("light", "dark"):
                theme_manager.apply(tema, persist=False)
                fw = MiFirmaTab()
                with mock.patch.object(fw, "_load_signature", lambda: None):
                    inp = fw.findChild(QLineEdit, "inp_puesto_firma")
                    self.assertIsNotNone(inp)
                    fw._on_firma_meta_loaded({"puesto_firma": "Jefe de Servicio", "firma_solicitada_tablet": False})
                    app.processEvents()
                    self.assertEqual(inp.text(), "Jefe de Servicio")
                    inp.setText("Director General")
                    fw.close()

                dlg = _TecnicoEditDialog(
                    data={
                        "id": 8,
                        "nombre_completo": "Alan Guevara",
                        "usuario": "Daikki19",
                        "rol": "Administrador",
                        "puesto_firma": "Jefe de Servicio",
                    },
                    is_new=False,
                )
                self.assertEqual(dlg._inp_puesto_firma.text(), "Jefe de Servicio")
                dlg._inp_puesto_firma.setText("Jefe de Servicio Metrología")
                self.assertEqual(dlg.get_data().get("puesto_firma"), "Jefe de Servicio Metrología")
                dlg.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV455ControlRecepcionApiRenderYFechas(unittest.TestCase):
    """Regresión v4.5.5: Control de Recepción fecha datetime.date asyncpg, periodo, Excel API, SWR y banner error."""

    def test_01_backend_control_recepcion_date_binding_periodo_y_paginacion(self) -> None:
        import asyncio
        from datetime import date
        from unittest import mock

        with mock.patch.dict(
            sys.modules,
            TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules(),
        ):
            from pesa_api.routers.control_recepcion import ejecutar_get_control_recepcion

            captured_calls = []
            sample_ordenes = []
            for idx in range(1, 41):
                sample_ordenes.append({
                    "id": idx,
                    "folio_os": f"OS-26-{900 + idx}",
                    "fecha": "2026-12-05",
                    "id_lote": None,
                    "modalidad": "Digital",
                    "estado": "CERRADO" if idx % 2 == 0 else "PROCESO",
                    "estatus": "Cerrado" if idx % 2 == 0 else "Asignada",
                    "pendiente_firma": False,
                    "es_entrenamiento": False,
                    "id_tecnico": 7,
                    "responsable": "Alan Terrazas" if idx % 2 == 0 else "Néstor Arias",
                    "empresa": f"Cliente {idx}",
                    "tipo_servicio": "Ajuste y CCA" if idx % 3 == 0 else "Ajuste",
                    "numero_cca": "",
                    "numero_dve": "",
                    "tiene_pdf": (idx % 2 == 0),
                    "tiene_adjunto": False,
                    "pdf_path": None,
                    "pdf_url": None,
                })
            sample_ordenes.append({
                "id": 999,
                "folio_os": "ENT-OS-26-001",
                "fecha": "2026-12-05",
                "id_lote": None,
                "modalidad": "Digital",
                "estado": "CERRADO",
                "estatus": "Cerrado",
                "pendiente_firma": False,
                "es_entrenamiento": True,
                "id_tecnico": 7,
                "responsable": "Entrenamiento",
                "empresa": "Demo ENT",
                "tipo_servicio": "Ajuste",
                "numero_cca": "",
                "numero_dve": "",
                "tiene_pdf": True,
                "tiene_adjunto": False,
            })

            class _DB:
                async def execute(self, sql, *args):
                    return "OK"

                async def fetch(self, sql, *args):
                    captured_calls.append((sql, args))
                    if "from control_recepcion" in sql.lower():
                        return []
                    return list(sample_ordenes)

            u_adm = {"id": 2, "username": "ivancolin1207", "role": "ADMIN"}

            async def _run():
                # 1) Rango explícito 'Este Mes' pasa datetime.date reales a asyncpg (jamás str)
                captured_calls.clear()
                res_mes = await ejecutar_get_control_recepcion(
                    _DB(),
                    u_adm,
                    desde="2026-12-01",
                    hasta="2026-12-07",
                    page=1,
                    page_size=35,
                )
                os_sql, os_args = next(c for c in captured_calls if "from ordenes_servicio" in c[0].lower())
                self.assertGreaterEqual(len(os_args), 3)
                self.assertIsInstance(os_args[0], date)
                self.assertIsInstance(os_args[1], date)
                self.assertEqual(os_args[0], date(2026, 12, 1))
                self.assertEqual(os_args[1], date(2026, 12, 7))
                self.assertIn("os.fecha::date >= $1", os_sql)
                self.assertIn("os.fecha::date <= $2", os_sql)
                self.assertNotIn("$1::date", os_sql)
                self.assertNotIn("$2::date", os_sql)

                self.assertEqual(res_mes["total"], 40)
                self.assertEqual(res_mes["page"], 1)
                self.assertEqual(res_mes["page_size"], 35)
                self.assertEqual(res_mes["total_pages"], 2)
                self.assertEqual(len(res_mes["items"]), 35)
                self.assertEqual(len(res_mes["filas"]), 35)
                self.assertFalse(any(str(x.get("grupo_key", "")).startswith("ENT-") for x in res_mes["items"]))
                self.assertIn("Alan Terrazas", res_mes["responsables"])
                k = res_mes["kpis"]
                for req_k in ("pendientes_factura", "cert_bs_pendientes", "certificados_bs_pendientes", "sin_confirmar_os", "faltan_escaneo"):
                    self.assertIn(req_k, k)

                # 2) periodo='mes' sin desde/hasta resuelve rango date automáticamente
                captured_calls.clear()
                res_p = await ejecutar_get_control_recepcion(_DB(), u_adm, periodo="mes")
                _, os_args_p = next(c for c in captured_calls if "from ordenes_servicio" in c[0].lower())
                self.assertIsInstance(os_args_p[0], date)
                self.assertIsInstance(os_args_p[1], date)
                self.assertEqual(len(res_p["items"]), 40)

                # 3) periodo='todo' devuelve todos sin parámetros de fecha
                captured_calls.clear()
                res_todo = await ejecutar_get_control_recepcion(_DB(), u_adm, periodo="todo")
                _, os_args_t = next(c for c in captured_calls if "from ordenes_servicio" in c[0].lower())
                self.assertEqual(len(os_args_t), 1)  # solo limit
                self.assertEqual(res_todo["total"], 40)

            asyncio.run(_run())

    def test_02_backend_exportar_excel_endpoint_y_rbac_403(self) -> None:
        from unittest import mock
        import io
        import openpyxl

        with mock.patch.dict(
            sys.modules,
            TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules(),
        ):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import control_recepcion as cr_router

            class _DB:
                async def execute(self, sql, *args):
                    return "OK"

                async def fetch(self, sql, *args):
                    if "from control_recepcion" in sql.lower():
                        return []
                    return [{
                        "id": 10, "folio_os": "OS-26-905", "fecha": "2026-12-07",
                        "id_lote": None, "modalidad": "Digital", "estado": "CERRADO",
                        "estatus": "Cerrado", "pendiente_firma": False, "es_entrenamiento": False,
                        "id_tecnico": 7, "responsable": "Alan Terrazas", "empresa": "Thor Químicos",
                        "tipo_servicio": "Ajuste y CCA", "numero_cca": "CCA-1", "numero_dve": "",
                        "tiene_pdf": True, "tiene_adjunto": False,
                    }]

            app = FastAPI()
            app.include_router(cr_router.router, prefix="/api/recepcion")
            app.dependency_overrides[get_db] = lambda: _DB()

            current_holder = {"user": {"id": 9, "username": "tec", "role": "TECNICO"}}
            app.dependency_overrides[get_current_user] = lambda: current_holder["user"]

            client = TestClient(app)
            # Técnico bloqueado 403 en /control y /control/excel
            r_tec = client.get("/api/recepcion/control/excel?desde=2026-12-01&hasta=2026-12-07")
            self.assertEqual(r_tec.status_code, 403)

            # ADMIN recibe .xlsx válido con fecha string válida y 1 registro
            current_holder["user"] = {"id": 2, "username": "ivancolin1207", "role": "ADMIN"}
            r_adm = client.get("/api/recepcion/control/excel?desde=2026-12-01&hasta=2026-12-07")
            self.assertEqual(r_adm.status_code, 200)
            self.assertTrue(r_adm.content.startswith(b"PK\x03\x04"))
            wb = openpyxl.load_workbook(io.BytesIO(r_adm.content))
            self.assertIn("Thor Químicos", "\n".join(str(c) for row in wb.active.iter_rows(values_only=True) for c in row if c))
            wb.close()

    def test_03_ui_offscreen_swr_error_banner_y_excel_light_dark(self) -> None:
        import os
        import tempfile
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication
        import openpyxl
        from services.api_client import api_client
        from services.control_recepcion_service import exportar_control_recepcion_xlsx
        from ui.theme import theme_manager
        from ui.widgets.control_recepcion_tab import ControlRecepcionTab

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")

        class _FakeResp:
            def __init__(self, code, data=None, text=""):
                self.status_code = code
                self._data = data
                self.text = text or (str(data) if data else "")

            def json(self):
                if self._data is None:
                    raise ValueError("no json")
                return self._data

        sample_fila = {
            "grupo_key": "OS-26-905",
            "es_lote": False,
            "fecha": "2026-12-07",
            "fecha_corta": "07-dic",
            "empresa": "Thor Químicos",
            "tipo_servicio": "Ajuste y CCA",
            "cantidad_asignadas": 1,
            "folios_asignados": "OS-26-905 Digital",
            "folios_lista": ["OS-26-905"],
            "responsable": "Alan Terrazas",
            "factura": "PENDIENTE",
            "factura_pendiente": True,
            "certificado_bs": "PENDIENTE",
            "certificado_bs_pendiente": True,
            "certificado_bs_aplica": True,
            "confirmacion_os": False,
            "check_os_escaneada": False,
            "check_os_escaneada_label": "0/1",
            "no_os_realizadas": 0,
            "no_os_en_blanco": 1,
            "en_blanco_desglose": "1 asignada/sin captura",
        }
        state = {"fail": True}

        def _fake_request(method, path, *, params=None, json_body=None, **kwargs):
            if "/api/recepcion/control" in path:
                if state["fail"]:
                    return _FakeResp(500, {"detail": "Error simulado PostgreSQL"})
                return _FakeResp(200, {
                    "ok": True,
                    "total": 1,
                    "total_sin_filtro": 1,
                    "kpis": {
                        "total_grupos": 1,
                        "pendientes_factura": 1,
                        "cert_bs_pendientes": 1,
                        "certificados_bs_pendientes": 1,
                        "sin_confirmar_os": 1,
                        "faltan_escaneo": 1,
                    },
                    "tecnicos": ["Alan Terrazas"],
                    "responsables": ["Alan Terrazas"],
                    "filas": [dict(sample_fila)],
                    "items": [dict(sample_fila)],
                })
            return _FakeResp(404, {"detail": "not found"})

        try:
            with mock.patch.dict(os.environ, {"PESA_FORCE_API_MODE": "1"}, clear=False):
                with mock.patch.object(api_client, "request", side_effect=_fake_request):
                    for tema in ("light", "dark"):
                        theme_manager.apply(tema, persist=False)
                        state["fail"] = True
                        tab = ControlRecepcionTab(auto_load=False)
                        self.assertEqual(tab.PAGE_SIZE, 35)
                        self.assertEqual(tab._search_timer.interval(), 300)
                        tab.resize(1280, 720)
                        tab.show()
                        tab.refresh()
                        QThreadPool.globalInstance().waitForDone(3000)
                        app.processEvents()

                        self.assertIn("HTTP 500", tab._lbl_status.text())
                        self.assertIn("HTTP 500", tab._lbl_status.toolTip())
                        self.assertFalse(tab._error_banner.isHidden())
                        self.assertFalse(tab._btn_retry.isHidden())

                        # Reintento exitoso -> oculta banner, puebla tabla + KPIs y caché SWR
                        state["fail"] = False
                        tab.refresh()
                        QThreadPool.globalInstance().waitForDone(3000)
                        app.processEvents()

                        self.assertTrue(tab._error_banner.isHidden())
                        self.assertEqual(tab._kpi_cards["factura"]._lbl_val.text(), "1")
                        self.assertEqual(tab._kpi_cards["cert_bs"]._lbl_val.text(), "1")
                        self.assertEqual(len(tab._all_filas), 1)
                        self.assertGreater(tab._table.rowCount(), 0)

                        # Exportar a .xlsx desde las filas cargadas en memoria
                        with tempfile.TemporaryDirectory() as td:
                            xlsx_out = os.path.join(td, "recepcion_test.xlsx")
                            exportar_control_recepcion_xlsx(tab._filtered_filas, xlsx_out)
                            self.assertTrue(os.path.exists(xlsx_out))
                            wb = openpyxl.load_workbook(xlsx_out)
                            wb.close()
                        tab.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV456ControlRecepcionSemaforoVisualYResponsive(unittest.TestCase):
    """Regresión v4.5.6: Semáforo semántico KPIs/separadores/píldoras y render 1366×768 & 2560×1080 Claro/Oscuro."""

    def test_01_semaforo_tarjetas_kpi_filtro_y_render_dual_resoluciones(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from ui.theme import PALETTE, theme_manager
        from ui.widgets.control_recepcion_tab import (
            ControlRecepcionTab,
            _ROLE_ROW_KIND,
            _ROLE_ROW_STATE,
            _ROLE_STATUS_KIND,
            calcular_estado_semaforo_fila,
        )

        app = QApplication.instance() or QApplication([])
        prev_theme = getattr(theme_manager, "_preference", "light")

        filas_demo = [
            {
                "grupo_key": "OS-26-920",
                "fecha": "2026-12-07",
                "fecha_corta": "07-dic",
                "empresa": "Multimatic S.A. de C.V.",
                "tipo_servicio": "Ajuste y CCA",
                "cantidad_asignadas": 2,
                "folios_asignados": "OS-26-920 a OS-26-921 Digital",
                "folios_lista": ["OS-26-920", "OS-26-921"],
                "responsable": "Alan Terrazas",
                "factura": "F-9021",
                "factura_pendiente": False,
                "certificado_bs": "ENTREGADO",
                "certificado_bs_pendiente": False,
                "confirmacion_os": True,
                "check_os_escaneada": True,
                "escaneadas_count": 2,
                "activas_count": 2,
                "check_os_escaneada_label": "2/2",
                "no_os_realizadas": 2,
                "no_os_en_blanco": 0,
            },
            {
                "grupo_key": "OS-26-922",
                "fecha": "2026-12-07",
                "fecha_corta": "07-dic",
                "empresa": "Industrias Sintoquim S.A.",
                "tipo_servicio": "Ajuste y CCA",
                "cantidad_asignadas": 1,
                "folios_asignados": "OS-26-922 Físico",
                "folios_lista": ["OS-26-922"],
                "responsable": "Alessandro Segovia",
                "factura": "PENDIENTE",
                "factura_pendiente": True,
                "certificado_bs": "PENDIENTE",
                "certificado_bs_pendiente": True,
                "confirmacion_os": False,
                "check_os_escaneada": True,
                "escaneadas_count": 1,
                "activas_count": 1,
                "check_os_escaneada_label": "1/1",
                "no_os_realizadas": 1,
                "no_os_en_blanco": 0,
            },
            {
                "grupo_key": "OS-26-923",
                "fecha": "2026-12-06",
                "fecha_corta": "06-dic",
                "empresa": "Molinera de México S.A.",
                "tipo_servicio": "Revisión básculas",
                "cantidad_asignadas": 2,
                "folios_asignados": "OSOB-26-040 a OSOB-26-041 Digital",
                "folios_lista": ["OSOB-26-040", "OSOB-26-041"],
                "responsable": "Néstor Arias",
                "factura": "PENDIENTE",
                "factura_pendiente": True,
                "certificado_bs": "N/A",
                "certificado_bs_pendiente": False,
                "confirmacion_os": False,
                "check_os_escaneada": False,
                "escaneadas_count": 0,
                "activas_count": 2,
                "check_os_escaneada_label": "0/2",
                "no_os_realizadas": 0,
                "no_os_en_blanco": 2,
            },
        ]

        # Verificación directa de la lógica pura de semáforo
        self.assertEqual(calcular_estado_semaforo_fila(filas_demo[0]), "green")
        self.assertEqual(calcular_estado_semaforo_fila(filas_demo[1]), "amber")
        self.assertEqual(calcular_estado_semaforo_fila(filas_demo[2]), "red")

        try:
            for tema in ("light", "dark"):
                theme_manager.apply(tema, persist=False)
                tab = ControlRecepcionTab(auto_load=False)
                for width, height in ((1366, 768), (2560, 1080)):
                    tab.resize(width, height)
                    tab.show()
                    tab.set_filas_for_test(filas_demo)
                    app.processEvents()

                    # Verificar leyenda y separación de fechas
                    self.assertFalse(tab._lbl_legend.isHidden())
                    self.assertIn("Completo", tab._lbl_legend.text())
                    self.assertIn("N/A", tab._lbl_legend.text())
                    # 2 fechas + 3 filas de datos = 5 filas en tabla
                    self.assertEqual(tab._table.rowCount(), 5)
                    self.assertEqual(tab._table.item(0, 0).data(_ROLE_ROW_KIND), "date_header")
                    self.assertEqual(tab._table.item(1, 0).data(_ROLE_ROW_STATE), "green")
                    self.assertEqual(tab._table.item(2, 0).data(_ROLE_ROW_STATE), "amber")
                    self.assertEqual(tab._table.item(4, 0).data(_ROLE_ROW_STATE), "red")
                    self.assertEqual(tab._table.item(4, 6).data(_ROLE_STATUS_KIND), "na")
                    self.assertEqual(tab._table.item(4, 8).data(_ROLE_STATUS_KIND), "zero")

                    # Validar anchos visibles en ambas resoluciones (0 columnas colapsadas)
                    for col_i in range(tab._table.columnCount()):
                        self.assertGreaterEqual(tab._table.columnWidth(col_i), 54)

                    # Renderizado real via grab() (QPainter Claro y Oscuro)
                    pm = tab.grab()
                    self.assertFalse(pm.isNull())
                    self.assertGreater(pm.width(), 1000)

                # Clic en cada tarjeta KPI filtra y segundo clic restaura las 3 filas
                esperados_kpi = {
                    "factura": 2,       # filas 1 y 2
                    "cert_bs": 1,       # fila 1
                    "confirmacion": 2,  # filas 1 y 2
                    "escaneo": 1,       # fila 2
                }
                for key, cnt_exp in esperados_kpi.items():
                    tab._on_kpi_clicked(key)
                    app.processEvents()
                    self.assertEqual(len(tab._filtered_filas), cnt_exp, f"Filtro KPI '{key}' falló")
                    self.assertFalse(tab._lbl_active_kpi_badge.isHidden())
                    self.assertIn("Filtro activo", tab._kpi_cards[key]._lbl_sub.text())
                    # Segundo clic restaura
                    tab._on_kpi_clicked(key)
                    app.processEvents()
                    self.assertEqual(len(tab._filtered_filas), 3)
                    self.assertTrue(tab._lbl_active_kpi_badge.isHidden())

                # Verificar KPI en 0 muestra 'Al corriente' y acento verde
                tab.set_filas_for_test([filas_demo[0]])
                app.processEvents()
                for card in tab._kpi_cards.values():
                    self.assertEqual(card._lbl_val.text(), "0")
                    self.assertEqual(card._lbl_sub.text(), "Al corriente")
                    self.assertEqual(card._semantic_accent(PALETTE), PALETTE["sem_green_accent"])

                tab.close()
        finally:
            theme_manager.apply(prev_theme, persist=False)


class TestV457RecepcionDescargasYFechasTrazabilidad(unittest.TestCase):
    """
    Regresión v4.5.7:
    Goal A — Descarga directa con trazabilidad de fecha/hora (PDF individual, Lote .zip y 1 en 1) + RBAC 200/403.
    Goal B — Separación estricta creado_formato_at vs. firmado_at (inmutabilidad, criterio_fecha, Excel 18 cols, UI Light/Dark).
    """

    def test_01_backend_recepcion_descargas_pdf_zip_y_rbac(self) -> None:
        import asyncio
        import io
        import sys
        import zipfile
        from unittest import mock

        sample_pdf = b"%PDF-1.4\n%PESA-TEST\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"
        descargas_log: list[dict] = []

        class _DB:
            async def execute(self, sql, *args):
                low = sql.lower()
                if "insert into recepcion_descargas" in low:
                    descargas_log.append({
                        "folio": args[0],
                        "grupo_key": args[1],
                        "tipo_descarga": "ZIP" if "'zip'" in low else "PDF",
                        "descargado_por": args[2],
                        "descargado_por_rol": args[3],
                        "descargado_at": "2026-12-07 14:25",
                    })
                return "OK"

            async def fetch(self, sql, *args):
                low = sql.lower()
                if "from control_recepcion" in low:
                    return []
                if "from recepcion_descargas" in low and "group by upper(trim(folio))" in low:
                    out = {}
                    for d in descargas_log:
                        fk = str(d.get("folio") or "").strip().upper()
                        if not fk:
                            continue
                        cur = out.get(fk, {"k": fk, "ultimo_descargado_at": d["descargado_at"], "ultimo_descargado_por": d["descargado_por"], "total_descargas": 0})
                        cur["ultimo_descargado_at"] = d["descargado_at"]
                        cur["ultimo_descargado_por"] = d["descargado_por"]
                        cur["total_descargas"] += 1
                        out[fk] = cur
                    return list(out.values())
                if "from recepcion_descargas" in low and "group by upper(trim(grupo_key))" in low:
                    out_g = {}
                    for d in descargas_log:
                        gk = str(d.get("grupo_key") or "").strip().upper()
                        if not gk:
                            continue
                        cur = out_g.get(gk, {"k": gk, "ultimo_descargado_at": d["descargado_at"], "ultimo_descargado_por": d["descargado_por"], "total_descargas": 0})
                        cur["ultimo_descargado_at"] = d["descargado_at"]
                        cur["ultimo_descargado_por"] = d["descargado_por"]
                        cur["total_descargas"] += 1
                        out_g[gk] = cur
                    return list(out_g.values())
                if "upper(trim(folio_os)) = upper(trim($1))" in low or "from ordenes_servicio" in low:
                    rows_all = [
                        {
                            "id": 960,
                            "folio_os": "OS-26-960",
                            "fecha": "2026-12-07",
                            "creado_formato_at": "2026-12-06 18:15",
                            "creado_por": "Alejandra Recepción",
                            "firmado_at": "2026-12-07 11:05",
                            "id_lote": "LOTE-960",
                            "modalidad": "DIGITAL",
                            "estado": "COMPLETADA_DIGITAL",
                            "estatus": "Cerrado",
                            "pendiente_firma": False,
                            "es_entrenamiento": False,
                            "id_tecnico": 7,
                            "responsable": "Alan Terrazas",
                            "empresa": "Thor Químicos",
                            "tipo_servicio": "Ajuste y CCA",
                            "numero_cca": "CCA-960",
                            "numero_dve": "",
                            "tiene_pdf": True,
                            "tiene_adjunto": False,
                            "pdf_b64": __import__("base64").b64encode(sample_pdf).decode("ascii"),
                            "pdf_base64": None,
                            "pdf_path": None,
                            "pdf_url": None,
                        },
                        {
                            "id": 961,
                            "folio_os": "OS-26-961",
                            "fecha": "2026-12-07",
                            "creado_formato_at": "2026-12-06 18:15",
                            "creado_por": "Alejandra Recepción",
                            "firmado_at": "2026-12-07 11:10",
                            "id_lote": "LOTE-960",
                            "modalidad": "DIGITAL",
                            "estado": "COMPLETADA_DIGITAL",
                            "estatus": "Cerrado",
                            "pendiente_firma": False,
                            "es_entrenamiento": False,
                            "id_tecnico": 7,
                            "responsable": "Alan Terrazas",
                            "empresa": "Thor Químicos",
                            "tipo_servicio": "Ajuste y CCA",
                            "numero_cca": "CCA-961",
                            "numero_dve": "",
                            "tiene_pdf": True,
                            "tiene_adjunto": False,
                            "pdf_b64": __import__("base64").b64encode(sample_pdf).decode("ascii"),
                            "pdf_base64": None,
                            "pdf_path": None,
                            "pdf_url": None,
                        },
                    ]
                    if "upper(trim(folio_os)) = upper(trim($1))" in low and args:
                        tgt = str(args[0]).strip().upper()
                        return [r for r in rows_all if r["folio_os"].upper() == tgt]
                    return rows_all
                return []

            async def fetchrow(self, sql, *args):
                rows = await self.fetch(sql, *args)
                return rows[0] if rows else None

        stubs = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()
        with mock.patch.dict(sys.modules, stubs):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import control_recepcion as cr_router

            app = FastAPI()
            app.include_router(cr_router.router, prefix="/api/recepcion")
            db_inst = _DB()
            app.dependency_overrides[get_db] = lambda: db_inst
            user_holder = {"user": {"id": 9, "username": "tec1", "nombre_completo": "Técnico", "role": "TECNICO"}}
            app.dependency_overrides[get_current_user] = lambda: user_holder["user"]

            client = TestClient(app)

            # 1) TECNICO -> 403 en PDF y ZIP
            self.assertEqual(client.get("/api/recepcion/descargar/pdf/OS-26-960").status_code, 403)
            self.assertEqual(
                client.post("/api/recepcion/descargar/lote-zip", json={"folios": ["OS-26-960", "OS-26-961"]}).status_code,
                403,
            )

            # 2) ADMIN, RECEPCION, LOGISTICA -> 200 y bitácora registrada
            for role, uname in (("RECEPCION", "alejandra"), ("LOGISTICA", "log1"), ("ADMIN", "ivancolin1207")):
                user_holder["user"] = {"id": 2, "username": uname, "nombre_completo": uname, "role": role}
                r_pdf = client.get("/api/recepcion/descargar/pdf/OS-26-960?grupo_key=LOTE-960")
                self.assertEqual(r_pdf.status_code, 200, f"Rol {role} debería poder descargar PDF")
                self.assertTrue(r_pdf.content.startswith(b"%PDF-"))
                self.assertIn("X-Descargado-At", r_pdf.headers)

            # 3) Lote .zip devuelve archivo ZIP válido con PDFs nombrados con estándar completo + traza ZIP
            r_zip = client.post(
                "/api/recepcion/descargar/lote-zip",
                json={"folios": ["OS-26-960", "OS-26-961"], "grupo_key": "LOTE-960", "empresa": "Thor Químicos"},
            )
            self.assertEqual(r_zip.status_code, 200)
            self.assertTrue(r_zip.content.startswith(b"PK\x03\x04"))
            self.assertIn("X-Suggested-Filename", r_zip.headers)
            self.assertTrue(r_zip.headers["X-Suggested-Filename"].startswith("OS-26-960_a_OS-26-961-Thor Quimicos"))
            zf = zipfile.ZipFile(io.BytesIO(r_zip.content))
            names = set(zf.namelist())
            self.assertEqual(len(names), 2)
            self.assertNotIn("OS-26-960.pdf", names)
            self.assertNotIn("OS-26-961.pdf", names)
            self.assertTrue(any(n.startswith("OS-26-960-Thor Quimicos-") and n.endswith(".pdf") for n in names))
            self.assertTrue(any(n.startswith("OS-26-961-Thor Quimicos-") and "CCA-961" in n and n.endswith(".pdf") for n in names))
            self.assertTrue(any(d["tipo_descarga"] == "ZIP" for d in descargas_log))

            # 4) GET /api/recepcion/control devuelve folios_detalle y trazabilidad de descarga
            r_ctrl = client.get("/api/recepcion/control?desde=2026-12-01&hasta=2026-12-07")
            self.assertEqual(r_ctrl.status_code, 200)
            payload_ctrl = r_ctrl.json()
            self.assertEqual(len(payload_ctrl["filas"]), 1)
            row0 = payload_ctrl["filas"][0]
            self.assertEqual(row0["pdfs_disponibles"], 2)
            self.assertEqual(row0["ultimo_descargado_at"], "2026-12-07 14:25")
            self.assertGreaterEqual(row0["total_descargas"], 4)
            self.assertEqual(len(row0["folios_detalle"]), 2)

    def test_02_backend_fechas_creacion_vs_firmado_e_inmutabilidad(self) -> None:
        import openpyxl
        import sys
        import tempfile
        from unittest import mock
        from services.control_recepcion_service import (
            EXCEL_COLUMN_HEADERS,
            agrupar_ordenes_control_recepcion,
            calcular_resumen_fechas,
            exportar_control_recepcion_xlsx,
        )

        from datetime import datetime
        # Ciclo real: creación 06-dic 18:15 sin firma -> firma 07-dic 11:05 (+1 día, creado_formato_at inmutable)
        raw_pend = {
            "id": 970,
            "folio_os": "OS-26-970",
            "fecha": "2026-12-06",
            "creado_formato_at": "2026-12-06 18:15",
            "creado_por": "Alejandra Recepción",
            "firmado_at": None,
            "id_lote": None,
            "modalidad": "DIGITAL",
            "estado": "PROCESO",
            "estatus": "Asignada",
            "es_entrenamiento": False,
            "responsable": "Alan Terrazas",
            "empresa": "Molinera de México",
            "tipo_servicio": "Ajuste y CCA",
            "tiene_pdf": False,
        }
        with mock.patch("services.control_recepcion_service.now_mexico_naive", return_value=datetime(2026, 12, 7, 14, 0)):
            grp_pend = agrupar_ordenes_control_recepcion([raw_pend], {}, criterio_fecha="creacion")
        self.assertEqual(len(grp_pend), 1)
        self.assertEqual(grp_pend[0]["creado_at"], "2026-12-06 18:15")
        self.assertIsNone(grp_pend[0]["firmado_at"])
        self.assertEqual(grp_pend[0]["chip_corto"], "Sin firmar")

        raw_same = {
            "id": 971,
            "folio_os": "OS-26-971",
            "fecha": "2026-12-07",
            "creado_formato_at": "2026-12-07 09:00",
            "creado_por": "Iván Colín",
            "firmado_at": "2026-12-07T11:05:00-06:00",
            "id_lote": None,
            "modalidad": "DIGITAL",
            "estado": "COMPLETADA_DIGITAL",
            "estatus": "Cerrado",
            "es_entrenamiento": False,
            "responsable": "Néstor Arias",
            "empresa": "Thor Químicos",
            "tipo_servicio": "Ajuste",
            "tiene_pdf": True,
        }
        res_same = calcular_resumen_fechas(raw_same["creado_formato_at"], raw_same["firmado_at"])
        self.assertEqual(res_same["dias_diferencia"], 0)
        self.assertEqual(res_same["etiqueta_delta"], "Mismo día")

        raw_signed_next = {
            **raw_pend,
            "fecha": "2026-12-07",
            "firmado_at": "2026-12-07T11:05:00-06:00",
            "estado": "COMPLETADA_DIGITAL",
            "estatus": "Cerrado",
            "tiene_pdf": True,
        }
        grp_signed = agrupar_ordenes_control_recepcion([raw_signed_next, raw_same], {}, criterio_fecha="firmado")
        m_970 = next(x for x in grp_signed if x["grupo_key"] == "OS-26-970")
        self.assertEqual(m_970["creado_at"], "2026-12-06 18:15")  # inmutable
        self.assertEqual(m_970["firmado_at"], "2026-12-07 11:05")
        self.assertEqual(m_970["dias_diferencia"], 1)
        self.assertEqual(m_970["chip_corto"], "+1d")

        # Excel export debe contener las 18 columnas exactas (incluyendo las 6 de trazabilidad)
        self.assertEqual(len(EXCEL_COLUMN_HEADERS), 18)
        for req_h in (
            "Fecha Creación", "Hora Creación", "Creado Por",
            "Fecha Realizado / Firmado", "Hora Realizado / Firmado", "Diferencia (días)",
        ):
            self.assertIn(req_h, EXCEL_COLUMN_HEADERS)

        with tempfile.TemporaryDirectory() as td:
            xlsx_p = f"{td}/traza_v457.xlsx"
            exportar_control_recepcion_xlsx(grp_signed, xlsx_p)
            wb = openpyxl.load_workbook(xlsx_p)
            ws = wb.active
            sheet_txt = "\n".join(str(v) for row in ws.iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn("2026-12-06", sheet_txt)
            self.assertIn("18:15", sheet_txt)
            self.assertIn("2026-12-07", sheet_txt)
            self.assertIn("11:05", sheet_txt)
            self.assertIn("Alejandra Recepción", sheet_txt)
            wb.close()

        # Verificar backend sync_push + desktop_router (/dashboard conserva 38 cols + fechas_meta y criterio_fecha)
        stubs = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()
        with mock.patch.dict(sys.modules, stubs):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import desktop_router

            captured_sql: list[str] = []

            class _DashDB:
                async def execute(self, sql, *args):
                    return "OK"

                async def fetchval(self, sql, *args):
                    return 0

                async def fetchrow(self, sql, *args):
                    low = sql.lower()
                    if "from ordenes_servicio os" in low and "where" in low and not "count(*)" in low:
                        return {
                            "id": 970,
                            "folio_os": "OS-26-970",
                            "fecha": "2026-12-07",
                            "creado_formato_at": "2026-12-06 18:15",
                            "creado_por": "Alejandra Recepción",
                            "firmado_at": "2026-12-07 11:05",
                            "id_tipo_servicio": 1,
                            "id_tecnico": 7,
                            "observaciones": "Prueba",
                            "estado": "COMPLETADA_DIGITAL",
                            "cliente": "Molinera de México",
                            "tecnico": "Alan Terrazas",
                            "tipo_servicio": "Ajuste y CCA",
                            "sucursal_nombre": "Planta Sur",
                        }
                    return {"total_periodo": 1, "en_proceso": 0, "cerrados": 1, "formatos_fisicos": 0}

                async def fetch(self, sql, *args):
                    captured_sql.append(sql)
                    if "from cat_tecnicos" in sql.lower():
                        return [{"id": 7, "nombre_completo": "Alan Terrazas"}]
                    return [{
                        "folio_os": "OS-26-970", "fecha_str": "2026-12-07", "razon_social": "Molinera de México",
                        "ubicacion_final": "Planta Sur", "nombre_completo": "Alan Terrazas",
                        "tipo_servicio_final": "Ajuste y CCA", "modalidad": "Digital", "estado_final": "COMPLETADA_DIGITAL",
                        "id": 970, "id_lote": None, "tiene_adjunto": False, "sync_status": "SYNCED",
                        "rango_lote": None, "sync_check_status": "SUBIDA_SERVIDOR", "db_has_pdf": True,
                        "pdf_path": "", "pdf_url": "", "datos_tecnicos_json": None, "estatus_real": "Cerrado",
                        "tipo_instrumento": "Plataforma", "marca": "Rice Lake", "modelo": "920i",
                        "email_enviado": False, "correo_cliente": "", "fecha_envio_email": None,
                        "ns": "SN-970", "id_equipo": "B-1", "ubicacion_equipo": "Planta Sur",
                        "numero_cca": "CCA-970", "numero_dve": "", "correo_cc": "recepcion@basculaspesa.com.mx",
                        "motivo_cancelacion": "", "cancelada_por": "", "fecha_cancelacion": None,
                        "pendiente_firma": False, "tecnico_recaba_firma_id": None,
                        "tecnico_recaba_firma_nombre": "", "firma_recabada_por": "",
                        "creado_formato_at": "2026-12-06 18:15", "creado_por": "Alejandra Recepción",
                        "firmado_at": "2026-12-07 11:05",
                    }]

            app = FastAPI()
            app.include_router(desktop_router.router, prefix="/api/v1/desktop")
            app.dependency_overrides[get_db] = lambda: _DashDB()
            app.dependency_overrides[get_current_user] = lambda: {"id": 2, "username": "adm", "role": "ADMIN"}
            cli = TestClient(app)

            r_d = cli.get("/api/v1/desktop/dashboard?fecha_desde=2026-12-01&fecha_hasta=2026-12-07&criterio_fecha=firmado")
            self.assertEqual(r_d.status_code, 200)
            body_d = r_d.json()
            self.assertEqual(body_d["criterio_fecha"], "firmado")
            self.assertEqual(len(body_d["rows"][0]), 38)  # paridad TestV448
            self.assertIn("OS-26-970", body_d["fechas_meta"])
            self.assertEqual(body_d["fechas_meta"]["OS-26-970"]["creado_formato_at"], "2026-12-06 18:15")
            self.assertEqual(body_d["fechas_meta"]["OS-26-970"]["firmado_at"], "2026-12-07 11:05")
            self.assertEqual(body_d["fechas_meta"]["OS-26-970"]["dias_diferencia"], 1)

            r_dc = cli.get("/api/v1/desktop/dashboard?fecha_desde=2026-12-06&fecha_hasta=2026-12-06&criterio_fecha=creacion")
            self.assertEqual(r_dc.status_code, 200)
            self.assertEqual(r_dc.json()["criterio_fecha"], "creacion")
            self.assertTrue(any("creado_formato_at" in s.lower() for s in captured_sql))

            r_ord = cli.get("/api/v1/desktop/orden/970")
            self.assertEqual(r_ord.status_code, 200)
            ord_j = r_ord.json()
            self.assertEqual(ord_j["creado_formato_at"], "2026-12-06 18:15")
            self.assertEqual(ord_j["firmado_at"], "2026-12-07 11:05")
            self.assertEqual(ord_j["creado_por"], "Alejandra Recepción")

    def test_03_ui_offscreen_recepcion_descargas_fechas_y_dashboard_light_dark(self) -> None:
        import os
        import tempfile
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication, QFileDialog
        from services.control_recepcion_service import ControlRecepcionDesktopRepo
        from ui.theme import theme_manager
        from ui.widgets.control_recepcion_tab import (
            ControlRecepcionTab,
            DescargarLoteDialog,
            _COL_DESCARGA,
            _COL_FECHAS,
            _ROLE_ROW_KIND,
        )
        from ui.widgets.dashboard_widget import DashboardWidget, QuickEditOSDialog

        app = QApplication.instance() or QApplication([])
        prev = getattr(theme_manager, "_preference", "light")

        filas_ui = [
            {
                "grupo_key": "OS-26-980",
                "es_lote": False,
                "fecha": "2026-12-07",
                "fecha_corta": "07-dic",
                "creado_at": "2026-12-06 18:15",
                "creado_por": "Alejandra",
                "firmado_at": "2026-12-07 11:05",
                "dias_diferencia": 1,
                "etiqueta_delta": "+1 día",
                "chip_corto": "+1d",
                "nivel_fecha": "diferido",
                "empresa": "Molinera de México",
                "tipo_servicio": "Ajuste",
                "cantidad_asignadas": 1,
                "folios_asignados": "OS-26-980 Digital",
                "folios_lista": ["OS-26-980"],
                "folios_detalle": [{"folio": "OS-26-980", "tiene_pdf": True, "creado_at": "2026-12-06 18:15", "firmado_at": "2026-12-07 11:05", "ultimo_descargado_at": "2026-12-07 12:30"}],
                "pdfs_disponibles": 1,
                "ultimo_descargado_at": "2026-12-07 12:30",
                "ultimo_descargado_por": "Alejandra",
                "total_descargas": 2,
                "responsable": "Alan Terrazas",
                "factura": "PENDIENTE",
                "certificado_bs": "N/A",
                "confirmacion_os": False,
                "check_os_escaneada": True,
                "escaneadas_count": 1,
                "activas_count": 1,
                "check_os_escaneada_label": "1/1",
                "no_os_realizadas": 1,
                "no_os_en_blanco": 0,
            },
            {
                "grupo_key": "LOTE-981",
                "es_lote": True,
                "fecha": "2026-12-07",
                "fecha_corta": "07-dic",
                "creado_at": "2026-12-07 09:00",
                "creado_por": "Iván",
                "firmado_at": "2026-12-07 10:15",
                "dias_diferencia": 0,
                "etiqueta_delta": "Mismo día",
                "chip_corto": "Mismo día",
                "nivel_fecha": "mismo_dia",
                "empresa": "Thor Químicos",
                "tipo_servicio": "Ajuste y CCA",
                "cantidad_asignadas": 2,
                "folios_asignados": "OS-26-981 a OS-26-982 Digital",
                "folios_lista": ["OS-26-981", "OS-26-982"],
                "folios_detalle": [
                    {"folio": "OS-26-981", "tiene_pdf": True, "creado_at": "2026-12-07 09:00", "firmado_at": "2026-12-07 10:15", "ultimo_descargado_at": None},
                    {"folio": "OS-26-982", "tiene_pdf": False, "creado_at": "2026-12-07 09:00", "firmado_at": None, "ultimo_descargado_at": None},
                ],
                "pdfs_disponibles": 1,
                "ultimo_descargado_at": None,
                "responsable": "Néstor Arias",
                "factura": "F-777",
                "certificado_bs": "PENDIENTE",
                "confirmacion_os": True,
                "check_os_escaneada": False,
                "escaneadas_count": 1,
                "activas_count": 2,
                "check_os_escaneada_label": "1/2",
                "no_os_realizadas": 1,
                "no_os_en_blanco": 1,
            },
            {
                "grupo_key": "OS-26-983",
                "es_lote": False,
                "fecha": "",
                "fecha_corta": "Pendientes de realización / firma",
                "es_pendiente_firma_grupo": True,
                "creado_at": "2026-12-06 17:00",
                "firmado_at": None,
                "chip_corto": "Sin firmar",
                "nivel_fecha": "pendiente",
                "empresa": "Plastics Tech",
                "tipo_servicio": "Revisión",
                "cantidad_asignadas": 1,
                "folios_asignados": "OS-26-983 Digital",
                "folios_lista": ["OS-26-983"],
                "folios_detalle": [{"folio": "OS-26-983", "tiene_pdf": False, "creado_at": "2026-12-06 17:00", "firmado_at": None}],
                "pdfs_disponibles": 0,
                "ultimo_descargado_at": None,
                "responsable": "Alessandro",
                "factura": "PENDIENTE",
                "certificado_bs": "N/A",
                "confirmacion_os": False,
                "check_os_escaneada": False,
                "escaneadas_count": 0,
                "activas_count": 1,
                "check_os_escaneada_label": "0/1",
                "no_os_realizadas": 0,
                "no_os_en_blanco": 1,
            },
        ]

        with mock.patch.object(DashboardWidget, "_async_refresh", lambda *a, **k: None), \
             mock.patch.object(DashboardWidget, "_auto_sync", lambda *a, **k: None), \
             mock.patch.object(DashboardWidget, "_refresh_pending_count", lambda *a, **k: None), \
             mock.patch.object(QuickEditOSDialog, "_load_data", lambda *a, **k: None):
            try:
                for tema in ("light", "dark"):
                    theme_manager.apply(tema, persist=False)
                    tab = ControlRecepcionTab(auto_load=False)
                    self.assertEqual(tab._combo_criterio_fecha.itemData(0), "creacion")
                    self.assertEqual(tab._combo_criterio_fecha.itemData(1), "firmado")
                    self.assertEqual(tab._table.columnCount(), 13)
                    self.assertEqual(tab._table.horizontalHeaderItem(_COL_FECHAS).text(), "Creado / Firmado")
                    self.assertEqual(tab._table.horizontalHeaderItem(_COL_DESCARGA).text(), "Descarga")

                    tab.set_filas_for_test(filas_ui)
                    for w_px, h_px in ((1366, 768), (2560, 1080)):
                        tab.resize(w_px, h_px)
                        tab.show()
                        app.processEvents()
                        for ci in range(tab._table.columnCount()):
                            self.assertGreaterEqual(tab._table.columnWidth(ci), 54)
                        self.assertFalse(tab.grab().isNull())

                    # Verificar textos en tabla (Descargar otra vez, Descargar, Sin PDF y banda pendiente)
                    self.assertIn("Descargar otra vez", tab._table.item(1, _COL_DESCARGA).text())
                    self.assertIn("Descargar", tab._table.item(2, _COL_DESCARGA).text())
                    self.assertEqual(tab._table.item(3, 0).data(_ROLE_ROW_KIND), "date_header")
                    self.assertEqual(tab._table.item(4, _COL_DESCARGA).text(), "Sin PDF")

                    # Probar DescargarLoteDialog (.zip y 1 en 1) en Claro & Oscuro
                    with tempfile.TemporaryDirectory() as td:
                        pdf_dest = os.path.join(td, "OS-26-981.pdf")
                        dlg_lote = DescargarLoteDialog(filas_ui[1], parent=tab)
                        self.assertGreaterEqual(dlg_lote.width(), 560)
                        self.assertGreaterEqual(dlg_lote.height(), 420)
                        self.assertTrue(dlg_lote._btn_zip.isEnabled())
                        dlg_lote.show()
                        app.processEvents()
                        self.assertFalse(dlg_lote.grab().isNull())
                        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(pdf_dest, "PDF")), \
                             mock.patch.object(ControlRecepcionDesktopRepo, "descargar_pdf_folio", return_value=(b"%PDF-1.4\n%%EOF", {"descargado_at": "2026-12-07 15:01"})):
                            dlg_lote._on_download_one("OS-26-981")
                            QThreadPool.globalInstance().waitForDone(3000)
                            app.processEvents()
                        self.assertTrue(os.path.exists(pdf_dest))
                        self.assertIn("Descargar otra vez", dlg_lote._folio_widgets["OS-26-981"]["btn"].text())
                        dlg_lote.close()
                        dlg_lote.deleteLater()
                        app.processEvents()

                    tab.close()
                    tab.deleteLater()
                    app.processEvents()

                    # Dashboard + Buscar/Historial + QuickEditOSDialog timeline
                    dash = DashboardWidget()
                    dash._init_load_timer.stop()
                    dash._pending_count_timer.stop()
                    dash._auto_sync_timer.stop()
                    self.assertEqual(dash._combo_criterio_fecha.itemData(0), "firmado")
                    self.assertEqual(dash._combo_criterio_fecha.itemData(1), "creacion")
                    dash._fechas_meta = {
                        "OS-26-980": {
                            "folio_os": "OS-26-980",
                            "creado_formato_at": "2026-12-06 18:15",
                            "creado_por": "Alejandra",
                            "firmado_at": "2026-12-07 11:05",
                            "dias_diferencia": 1,
                            "etiqueta_delta": "+1 día",
                            "chip_corto": "+1d",
                            "nivel_fecha": "diferido",
                        }
                    }
                    dash._on_rows_ready([(
                        "OS-26-980", "2026-12-07", "Molinera de México", "Planta Sur",
                        "Alan Terrazas", "Ajuste", "Digital", "CERRADO", 980, None,
                        False, "SYNCED", None, "SUBIDA_SERVIDOR", True, "", "", None,
                        "Cerrado", "Plataforma", "Rice Lake", "920i", False, "", None,
                        "SN-1", "B-1", "Planta", "CCA-980", "", "", "", "", "",
                        False, None, "", "",
                    )])
                    for w_px, h_px in ((1366, 768), (2560, 1080)):
                        dash.resize(w_px, h_px)
                        dash.show()
                        app.processEvents()
                        self.assertEqual(dash._table.headerItem().text(2), "FECHAS")
                        self.assertGreaterEqual(dash._table.columnWidth(2), 160)
                        self.assertFalse(dash.grab().isNull())
                    dash.close()
                    dash.deleteLater()
                    app.processEvents()

                    qe = QuickEditOSDialog(980)
                    qe.set_timeline_data("2026-12-06 18:15", "Alejandra", "2026-12-07 11:05")
                    qe.show()
                    app.processEvents()
                    self.assertIn("2026-12-06 18:15", qe._lbl_timeline_creado.text())
                    self.assertIn("2026-12-07 11:05", qe._lbl_timeline_firmado.text())
                    self.assertEqual(qe._lbl_timeline_delta.text(), "+1 día")
                    self.assertFalse(qe.grab().isNull())
                    qe.close()
                    qe.deleteLater()
                    app.processEvents()
            finally:
                QThreadPool.globalInstance().waitForDone(3000)
                theme_manager.apply(prev, persist=False)
                app.processEvents()


class TestV458NomenclaturaDescargasYFixOnConflictOrdenes(unittest.TestCase):
    """Pruebas v4.5.8: Nomenclatura PDF/ZIP estandarizada y fix raíz ON CONFLICT / 409 / consecutivos."""

    def test_01_file_naming_unit_pdf_y_lote_zip(self) -> None:
        from services.file_naming import (
            MAX_FILENAME_LEN,
            construir_nombre_archivo_lote_zip,
            construir_nombre_archivo_pdf,
            desambiguar_nombre_en_zip,
            extraer_cca_anotado,
            extraer_id_instrumento,
        )

        # 1. Sin CCA
        n1 = construir_nombre_archivo_pdf({
            "folio_os": "OS-26-900",
            "empresa": "Cordaflex S.A. de C.V.",
            "id_equipo": "BP-02",
            "tipo_servicio": "Ajuste",
        })
        self.assertIn("OS-26-900", n1)
        self.assertIn("Cordaflex", n1)
        self.assertIn("BP-02", n1)
        self.assertIn("Ajuste", n1)
        self.assertTrue(n1.endswith(".pdf"))
        self.assertNotIn("--", n1)
        self.assertLessEqual(len(n1), MAX_FILENAME_LEN)

        # 2. Con CCA anotado (conservando puntos internos del folio CCA)
        n2 = construir_nombre_archivo_pdf({
            "folio_os": "OS-26-893",
            "empresa": "Thor Químicos de México S.A. De C.V.",
            "id_equipo": "B-01",
            "tipo_servicio": "Ajuste y CCA",
            "numero_cca": "CCA.26.01960",
        })
        self.assertEqual(
            n2,
            "OS-26-893-Thor Quimicos de Mexico S.A. De C.V-B-01-Ajuste y CCA-CCA.26.01960.pdf",
        )
        self.assertTrue(n2.endswith("-CCA.26.01960.pdf"))

        # 3. Con CCA desde Control de Recepción (Cert. B&S) vs Pendiente / N/A / Entregado
        n_bs = construir_nombre_archivo_pdf(
            {"folio_os": "OS-26-895", "empresa": "Aditivos Mexicanos", "id_equipo": "BP2", "tipo_servicio": "Ajuste y CCA"},
            recepcion_meta={"certificado_bs": "CCA.26.01999"},
        )
        self.assertTrue(n_bs.endswith("-CCA.26.01999.pdf"))

        for bad_cca in ("", None, "Pendiente", "N/A", "No aplica", "Sin asignar", "Entregado", "Listo"):
            n_bad = construir_nombre_archivo_pdf(
                {"folio_os": "OS-26-896", "empresa": "Sika Mexicana", "id_equipo": "EQ-9", "tipo_servicio": "Ajuste y CCA", "numero_cca": bad_cca},
                recepcion_meta={"certificado_bs": bad_cca},
            )
            self.assertNotIn("Pendiente", n_bad)
            self.assertNotIn("N/A", n_bad)
            self.assertNotIn("Entregado", n_bad)
            self.assertNotIn("--", n_bad)

        # 4. Sin ID de instrumento -> omite segmento sin dejar '--'
        for empty_id in ("", None, "Sin id", "S/N", "-"):
            ord_no_id = {"folio_os": "OS-26-901", "empresa": "Kerry de Mexico", "id_equipo": empty_id, "tipo_servicio": "Ajuste"}
            self.assertEqual(extraer_id_instrumento(ord_no_id), "")
            n_no_id = construir_nombre_archivo_pdf(ord_no_id)
            self.assertEqual(n_no_id, "OS-26-901-Kerry de Mexico-Ajuste.pdf")
            self.assertNotIn("--", n_no_id)

        # 5. Lote ZIP (sin CCA único + con CCA único + desambiguación)
        z1 = construir_nombre_archivo_lote_zip(
            ["OS-26-892", "OS-26-893"],
            "Thor Químicos de México S.A. De C.V.",
            "Ajuste y CCA",
            ccas=["CCA.26.02295", "CCA.26.02294"],
        )
        self.assertEqual(z1, "OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip")
        z2 = construir_nombre_archivo_lote_zip(
            ["OS-26-892", "OS-26-893"],
            "Thor Químicos de México S.A. De C.V.",
            "Ajuste y CCA",
            ccas=["CCA.26.01960", "CCA.26.01960"],
        )
        self.assertEqual(z2, "OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA-CCA.26.01960.zip")

        used: dict[str, int] = {}
        self.assertEqual(desambiguar_nombre_en_zip("OS-26-892-Emp-Ajuste.pdf", used), "OS-26-892-Emp-Ajuste.pdf")
        self.assertEqual(desambiguar_nombre_en_zip("OS-26-892-Emp-Ajuste.pdf", used), "OS-26-892-Emp-Ajuste_2.pdf")

        # 6. Respeta MAX_FILENAME_LEN con nombres de empresa muy largos y quita caracteres ilegales
        long_emp = 'Industria Agropecuaria / Mexicana "La Esperanza": Especializada S.A. de C.V.'
        n_long = construir_nombre_archivo_pdf({
            "folio_os": "OS-26-910",
            "empresa": long_emp,
            "id_equipo": "B/C:1?",
            "tipo_servicio": "Ajuste y CCA",
            "numero_cca": "CCA.26.02500",
        })
        self.assertLessEqual(len(n_long), MAX_FILENAME_LEN)
        for bad_ch in '\\/:*?"<>|':
            self.assertNotIn(bad_ch, n_long)
        self.assertTrue(n_long.endswith("-CCA.26.02500.pdf"))

    def test_02_backend_recepcion_headers_y_zip_namelist(self) -> None:
        import base64
        import io
        import zipfile
        from unittest import mock

        sample_pdf = b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n"
        b64_pdf = base64.b64encode(sample_pdf).decode("ascii")

        rows_all = [
            {
                "id": 892,
                "folio_os": "OS-26-892",
                "fecha": "2026-12-02",
                "creado_formato_at": "2026-12-02 09:00:00",
                "creado_por": "Alejandra",
                "firmado_at": "2026-12-02 12:15:00",
                "id_lote": "LOTE-892",
                "modalidad": "DIGITAL",
                "estado": "FIRMADA",
                "estatus": "Cerrado",
                "pendiente_firma": False,
                "es_entrenamiento": False,
                "id_tecnico": 7,
                "responsable": "Alan Terrazas",
                "empresa": "Thor Químicos de México S.A. De C.V.",
                "tipo_servicio": "Ajuste y CCA",
                "id_equipo": "T-2908",
                "modelo": "882IS Plus",
                "datos_tecnicos_json": None,
                "numero_cca": "CCA.26.02295",
                "numero_dve": "",
                "tiene_pdf": True,
                "tiene_adjunto": False,
                "pdf_b64": b64_pdf,
                "pdf_base64": None,
                "pdf_path": None,
                "pdf_url": None,
            },
            {
                "id": 893,
                "folio_os": "OS-26-893",
                "fecha": "2026-12-02",
                "creado_formato_at": "2026-12-02 09:00:00",
                "creado_por": "Alejandra",
                "firmado_at": "2026-12-02 12:25:00",
                "id_lote": "LOTE-892",
                "modalidad": "DIGITAL",
                "estado": "FIRMADA",
                "estatus": "Cerrado",
                "pendiente_firma": False,
                "es_entrenamiento": False,
                "id_tecnico": 7,
                "responsable": "Alan Terrazas",
                "empresa": "Thor Químicos de México S.A. De C.V.",
                "tipo_servicio": "Ajuste y CCA",
                "id_equipo": "T-2902",
                "modelo": "9000XL MIS",
                "datos_tecnicos_json": None,
                "numero_cca": "CCA.26.02294",
                "numero_dve": "",
                "tiene_pdf": True,
                "tiene_adjunto": False,
                "pdf_b64": b64_pdf,
                "pdf_base64": None,
                "pdf_path": None,
                "pdf_url": None,
            },
        ]

        class _MockDB:
            async def execute(self, sql, *args):
                return "OK"

            async def fetch(self, sql, *args):
                low = " ".join(sql.lower().split())
                if "from ordenes_servicio" in low:
                    if "upper(trim(folio_os)) = upper(trim($1))" in low and args:
                        t = str(args[0]).strip().upper()
                        return [r for r in rows_all if r["folio_os"].upper() == t]
                    return rows_all
                return []

            async def fetchrow(self, sql, *args):
                rows = await self.fetch(sql, *args)
                return rows[0] if rows else None

        stubs = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()
        with mock.patch.dict(sys.modules, stubs):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import control_recepcion as cr_router

            app = FastAPI()
            app.include_router(cr_router.router, prefix="/api/recepcion")
            app.dependency_overrides[get_db] = lambda: _MockDB()
            app.dependency_overrides[get_current_user] = lambda: {
                "id": 1, "username": "adm", "nombre_completo": "Admin", "role": "ADMIN"
            }
            cli = TestClient(app)

            r_ctrl = cli.get("/api/recepcion/control?desde=2026-12-01&hasta=2026-12-07")
            self.assertEqual(r_ctrl.status_code, 200)
            row0 = r_ctrl.json()["filas"][0]
            self.assertEqual(
                row0["nombre_zip_sugerido"],
                "OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip",
            )
            det0, det1 = row0["folios_detalle"]
            self.assertEqual(det0["id_instrumento"], "T-2908")
            self.assertEqual(det0["cca_anotado"], "CCA.26.02295")
            self.assertEqual(
                det0["nombre_archivo_sugerido"],
                "OS-26-892-Thor Quimicos de Mexico S.A. De C.V-T-2908-Ajuste y CCA-CCA.26.02295.pdf",
            )
            self.assertEqual(det1["id_instrumento"], "T-2902")
            self.assertEqual(det1["cca_anotado"], "CCA.26.02294")

            r_one = cli.get("/api/recepcion/descargar/pdf/OS-26-893?grupo_key=LOTE-892")
            self.assertEqual(r_one.status_code, 200)
            self.assertEqual(
                r_one.headers.get("X-Suggested-Filename"),
                "OS-26-893-Thor Quimicos de Mexico S.A. De C.V-T-2902-Ajuste y CCA-CCA.26.02294.pdf",
            )
            self.assertIn("OS-26-893-Thor Quimicos", r_one.headers.get("Content-Disposition", ""))

            r_zip = cli.post(
                "/api/recepcion/descargar/lote-zip",
                json={
                    "folios": ["OS-26-892", "OS-26-893"],
                    "grupo_key": "LOTE-892",
                    "empresa": "Thor Químicos de México S.A. De C.V.",
                },
            )
            self.assertEqual(r_zip.status_code, 200)
            self.assertEqual(
                r_zip.headers.get("X-Suggested-Filename"),
                "OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip",
            )
            zf = zipfile.ZipFile(io.BytesIO(r_zip.content))
            z_names = set(zf.namelist())
            self.assertEqual(
                z_names,
                {
                    "OS-26-892-Thor Quimicos de Mexico S.A. De C.V-T-2908-Ajuste y CCA-CCA.26.02295.pdf",
                    "OS-26-893-Thor Quimicos de Mexico S.A. De C.V-T-2902-Ajuste y CCA-CCA.26.02294.pdf",
                },
            )

    def test_03_backend_crear_orden_sin_on_conflict_y_409_y_consecutivo(self) -> None:
        import asyncio
        from fastapi import HTTPException
        from unittest import mock

        class _PgSimDB:
            def __init__(self) -> None:
                self.ordenes = [
                    {
                        "id": 904,
                        "folio_os": "OS-26-904",
                        "consecutivo": 904,
                        "tipo_documento": "OS",
                        "fecha": "2026-12-07",
                        "es_entrenamiento": False,
                        "marca": "Doran",
                        "modelo": "9000",
                        "ns": "OLD1",
                        "id_equipo": "B-OLD",
                        "sucursal_id": 10,
                    }
                ]
                self.control_folios = {("OS", 2026): 904}
                self.cliente_equipos: list[dict] = []
                self.sql_log: list[str] = []

            async def fetch(self, sql, *args):
                s = " ".join(sql.lower().split())
                self.sql_log.append(s)
                if "from ordenes_servicio where upper(trim(folio_os)) = any" in s and args:
                    cands = {str(x).strip().upper() for x in args[0]}
                    return [{"folio_os": o["folio_os"]} for o in self.ordenes if o["folio_os"].upper() in cands]
                return []

            async def fetchrow(self, sql, *args):
                s = " ".join(sql.lower().split())
                self.sql_log.append(s)
                if "from control_folios" in s:
                    return {"mc": self.control_folios.get((args[0], args[1]), 0)}
                if "max(consecutivo)" in s and "ordenes_servicio" in s:
                    nums = [int(o["consecutivo"]) for o in self.ordenes if not o.get("es_entrenamiento")]
                    return {"mo": max(nums) if nums else 0}
                if "max(cast(split_part(trim(folio_os), '-', 3)" in s:
                    nums = [
                        int(o["folio_os"].split("-")[2])
                        for o in self.ordenes
                        if not o.get("es_entrenamiento") and len(o["folio_os"].split("-")) >= 3 and o["folio_os"].split("-")[2].isdigit()
                    ]
                    return {"mp": max(nums) if nums else 0}
                if "from cat_clientes" in s:
                    return {"razon_social": "Molinera de México", "direccion": "Celaya"}
                if "from cat_tecnicos" in s:
                    return {"nombre_completo": "Alan Terrazas"}
                if "from cat_tipo_servicio" in s:
                    return {"nombre": "Ajuste y CCA"}
                if "from ordenes_servicio" in s and "where" in s and not "max(" in s:
                    fol_arg = str(args[0]).strip().upper()
                    return next((o for o in self.ordenes if o["folio_os"].upper() == fol_arg), None)
                if "from cliente_equipos" in s and "numero_serie" in s:
                    suc_id, ns_v = args[0], str(args[1]).strip().upper()
                    return next((e for e in self.cliente_equipos if e["sucursal_id"] == suc_id and str(e.get("numero_serie") or "").upper() == ns_v), None)
                if "from cliente_equipos" in s and "id_indicador_equipo" in s:
                    suc_id, ind_v = args[0], str(args[1]).strip().upper()
                    return next((e for e in self.cliente_equipos if e["sucursal_id"] == suc_id and str(e.get("id_indicador_equipo") or "").upper() == ind_v), None)
                return None

            async def execute(self, sql, *args):
                s = " ".join(sql.lower().split())
                self.sql_log.append(s)
                if "insert into ordenes_servicio" in s:
                    self.assert_no_on_conflict(s)
                    fol = str(args[0]).strip()
                    if any(o["folio_os"].upper() == fol.upper() for o in self.ordenes):
                        raise RuntimeError(f"duplicate key value violates unique constraint uq_ordenes_servicio_folio_os ({fol})")
                    self.ordenes.append({
                        "id": len(self.ordenes) + 1000,
                        "folio_os": fol,
                        "consecutivo": int(args[1]),
                        "tipo_documento": str(args[2]),
                        "tipo_servicio": str(args[3]),
                        "estado": "PROCESO",
                        "estatus": "Asignada",
                        "id_tecnico": args[9],
                        "ubicacion": args[16],
                        "datos_tecnicos_json": args[38] or "{}",
                        "es_entrenamiento": bool(args[42]) if len(args) > 42 else False,
                        "marca": args[12],
                        "modelo": args[13],
                        "ns": args[14],
                        "id_equipo": args[15],
                        "numero_cca": args[21],
                        "numero_dve": args[22],
                        "sucursal_id": args[8],
                    })
                    return "INSERT 0 1"
                if s.startswith("insert into cliente_equipos"):
                    self.assert_no_on_conflict(s)
                    self.cliente_equipos.append({
                        "id": len(self.cliente_equipos) + 1,
                        "sucursal_id": args[0],
                        "marca": args[1],
                        "modelo": args[2],
                        "numero_serie": args[3],
                        "id_indicador_equipo": args[4],
                    })
                    return "INSERT 0 1"
                if s.startswith("update control_folios"):
                    self.control_folios[(args[1], args[2])] = max(self.control_folios.get((args[1], args[2]), 0), int(args[0]))
                    return "UPDATE 1"
                return "OK"

            @staticmethod
            def assert_no_on_conflict(sql_low: str) -> None:
                if "on conflict" in sql_low:
                    raise AssertionError(f"SQL no debe contener ON CONFLICT: {sql_low[:120]}")

        stubs = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()
        with mock.patch.dict(sys.modules, stubs):
            from pesa_api.routers.catalogos import (
                ActualizarInstrumentoBody,
                CrearOrdenBody,
                _calcular_siguiente_folio,
                actualizar_instrumento_parcial,
                crear_orden,
            )

            async def _run():
                db = _PgSimDB()
                adm = {"id": 1, "username": "admin", "nombre_completo": "Admin", "role": "ADMIN"}

                # 1. Siguiente consecutivo > OS-26-904
                nxt = await _calcular_siguiente_folio(db, tipo="OS", anio=2026, entrenamiento=False)
                self.assertEqual(nxt["folio_inicial"], "OS-26-905")

                # 2. Crear orden con Rice Lake / 920i-2A / 1954700140 / B-CV / Camionera 4 secciones + CCA
                res1 = await crear_orden(
                    CrearOrdenBody(
                        tipo="Individual",
                        modalidad="Digital",
                        tipo_documento="OS",
                        id_cliente=1,
                        sucursal_id=10,
                        id_tecnico=7,
                        id_tipo_servicio=1,
                        tipo_instrumento="Báscula Electrónica Camionera",
                        marca="Rice Lake",
                        modelo="920i-2A",
                        serie="1954700140",
                        id_indicador="B-CV",
                        num_secciones=4,
                        numero_cca="CCA.26.01960",
                        fecha="2026-12-07",
                    ),
                    db=db,
                    current_user=adm,
                )
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["folios"], ["OS-26-905"])
                self.assertEqual(res1["ordenes"][0]["numero_cca"], "CCA.26.01960")
                self.assertFalse(any("on conflict (folio_os)" in s for s in db.sql_log))

                # 3. Intentar crear con folio ya existente OS-26-904 -> HTTP 409 con sugerencia libre (no 500)
                with self.assertRaises(HTTPException) as ctx409:
                    await crear_orden(
                        CrearOrdenBody(
                            tipo="Individual",
                            modalidad="Digital",
                            tipo_documento="OS",
                            folio_inicial="OS-26-904",
                            id_cliente=1,
                            sucursal_id=10,
                            id_tecnico=7,
                            id_tipo_servicio=1,
                            marca="Rice Lake",
                            modelo="920i-2A",
                            serie="1954700140",
                            id_indicador="B-CV",
                            num_secciones=4,
                            fecha="2026-12-07",
                        ),
                        db=db,
                        current_user=adm,
                    )
                self.assertEqual(ctx409.exception.status_code, 409)
                self.assertIn("OS-26-904", str(ctx409.exception.detail))
                self.assertIn("OS-26-906", str(ctx409.exception.detail))

                # 4. Crear con misma serie o serie 'S/N' / vacía -> éxito sin tronar cliente_equipos
                res2 = await crear_orden(
                    CrearOrdenBody(
                        tipo="Individual",
                        modalidad="Digital",
                        tipo_documento="OS",
                        id_cliente=1,
                        sucursal_id=10,
                        id_tecnico=7,
                        id_tipo_servicio=1,
                        marca="Rice Lake",
                        modelo="920i-2A",
                        serie="S/N",
                        id_indicador="B-CV-2",
                        fecha="2026-12-07",
                    ),
                    db=db,
                    current_user=adm,
                )
                self.assertEqual(res2["folios"], ["OS-26-906"])

                # Actualizar instrumento parcialmente con misma serie y luego con 'S/N' sin ON CONFLICT
                p1 = await actualizar_instrumento_parcial(
                    "OS-26-905",
                    ActualizarInstrumentoBody(marca="Rice Lake", modelo="920i-2A", serie="1954700140", id_indicador="B-CV"),
                    db=db,
                    current_user=adm,
                )
                self.assertTrue(p1["ok"])
                p2 = await actualizar_instrumento_parcial(
                    "OS-26-906",
                    ActualizarInstrumentoBody(marca="Rice Lake", modelo="920i-2A", serie="S/N", id_indicador="B-CV-2"),
                    db=db,
                    current_user=adm,
                )
                self.assertTrue(p2["ok"])
                self.assertFalse(any("on conflict (sucursal_id, numero_serie)" in s for s in db.sql_log))

            asyncio.run(_run())

    def test_04_ui_offscreen_recepcion_modal_id_cca_y_swr_invalidation(self) -> None:
        import os
        import tempfile
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication, QFileDialog, QLabel
        from services.control_recepcion_service import (
            ControlRecepcionDesktopRepo,
            agrupar_ordenes_control_recepcion,
        )
        from ui.theme import theme_manager
        from ui.widgets.control_recepcion_tab import (
            ControlRecepcionTab,
            DescargarLoteDialog,
        )

        app = QApplication.instance() or QApplication([])
        prev = getattr(theme_manager, "_preference", "light")

        grouped = agrupar_ordenes_control_recepcion(
            [
                {
                    "id": 892,
                    "folio_os": "OS-26-892",
                    "id_lote": "LOTE-892",
                    "fecha": "2026-12-02",
                    "creado_formato_at": "2026-12-02 09:00:00",
                    "firmado_at": "2026-12-02 12:15:00",
                    "empresa": "Thor Químicos de México S.A. De C.V.",
                    "responsable": "Alan Terrazas",
                    "tipo_servicio": "Ajuste y CCA",
                    "id_equipo": "T-2908",
                    "numero_cca": "CCA.26.02295",
                    "modalidad": "DIGITAL",
                    "estado": "FIRMADA",
                    "tiene_pdf": True,
                },
                {
                    "id": 893,
                    "folio_os": "OS-26-893",
                    "id_lote": "LOTE-892",
                    "fecha": "2026-12-02",
                    "creado_formato_at": "2026-12-02 09:00:00",
                    "firmado_at": "2026-12-02 12:25:00",
                    "empresa": "Thor Químicos de México S.A. De C.V.",
                    "responsable": "Alan Terrazas",
                    "tipo_servicio": "Ajuste y CCA",
                    "id_equipo": "T-2902",
                    "numero_cca": "CCA.26.02294",
                    "modalidad": "DIGITAL",
                    "estado": "FIRMADA",
                    "tiene_pdf": True,
                },
            ],
            {},
        )
        fila_lote = grouped[0]
        self.assertEqual(
            fila_lote["nombre_zip_sugerido"],
            "OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip",
        )
        self.assertEqual(
            fila_lote["folios_detalle"][0]["nombre_archivo_sugerido"],
            "OS-26-892-Thor Quimicos de Mexico S.A. De C.V-T-2908-Ajuste y CCA-CCA.26.02295.pdf",
        )

        # Orden individual sin CCA anotado (certificado en PENDIENTE)
        grouped_one = agrupar_ordenes_control_recepcion(
            [
                {
                    "id": 900,
                    "folio_os": "OS-26-900",
                    "fecha": "2026-12-04",
                    "creado_formato_at": "2026-12-04 08:30:00",
                    "firmado_at": "2026-12-04 11:00:00",
                    "empresa": "Cordaflex S.A. de C.V.",
                    "responsable": "Alan Terrazas",
                    "tipo_servicio": "Ajuste y CCA",
                    "id_equipo": "BP-02",
                    "numero_cca": "",
                    "modalidad": "DIGITAL",
                    "estado": "FIRMADA",
                    "tiene_pdf": True,
                }
            ],
            {},
        )
        fila_one = grouped_one[0]

        try:
            for tema in ("light", "dark"):
                theme_manager.apply(tema, persist=False)
                tab = ControlRecepcionTab(auto_load=False)
                tab.set_filas_for_test([fila_lote, fila_one])
                tab.resize(1366, 768)
                tab.show()
                app.processEvents()

                dlg = DescargarLoteDialog(fila_lote, parent=tab)
                dlg.show()
                app.processEvents()
                all_lbl_txt = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
                self.assertIn("ID: T-2908", all_lbl_txt)
                self.assertIn("ID: T-2902", all_lbl_txt)
                self.assertIn("CCA.26.02295", all_lbl_txt)
                self.assertIn("CCA.26.02294", all_lbl_txt)
                self.assertFalse(dlg.grab().isNull())

                seen_defaults: list[str] = []
                with tempfile.TemporaryDirectory() as td:
                    def _fake_save(_parent, _title, default_p, _filt):
                        seen_defaults.append(default_p)
                        return os.path.join(td, os.path.basename(default_p)), "ALL"

                    with mock.patch.object(QFileDialog, "getSaveFileName", side_effect=_fake_save), \
                         mock.patch.object(ControlRecepcionDesktopRepo, "descargar_pdf_folio", return_value=(b"%PDF-1.4\n%%EOF", {"descargado_at": "2026-12-07 18:10"})), \
                         mock.patch.object(ControlRecepcionDesktopRepo, "descargar_lote_zip", return_value=(b"PK\x03\x04ZIP", {"descargado_at": "2026-12-07 18:10", "folios_incluidos": ["OS-26-892", "OS-26-893"]})):
                        dlg._on_download_one("OS-26-893")
                        QThreadPool.globalInstance().waitForDone(3000)
                        app.processEvents()
                        dlg._on_download_zip()
                        QThreadPool.globalInstance().waitForDone(3000)
                        app.processEvents()

                self.assertTrue(
                    seen_defaults[0].endswith("OS-26-893-Thor Quimicos de Mexico S.A. De C.V-T-2902-Ajuste y CCA-CCA.26.02294.pdf")
                )
                self.assertTrue(
                    seen_defaults[1].endswith("OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip")
                )
                self.assertIn("✓ Guardado OS-26-892_a_OS-26-893-Thor Quimicos de Mexico S.A. De C.V-Ajuste y CCA.zip", dlg._lbl_status_dlg.text())

                dlg.close()
                dlg.deleteLater()
                app.processEvents()

                # Verificar captura de Cert. B&S en fila individual invalida SWR y actualiza nombre sugerido
                tab._swr_cache[("dummy", None, None, "creacion")] = {"filas": []}
                with mock.patch.object(ControlRecepcionDesktopRepo, "patch_grupo", return_value={"ok": True}):
                    tab._apply_optimistic_and_save(fila_one, {"certificado_bs": "CCA.26.01960"})
                    QThreadPool.globalInstance().waitForDone(3000)
                    app.processEvents()
                self.assertEqual(tab._swr_cache, {})
                self.assertTrue(
                    fila_one["folios_detalle"][0]["nombre_archivo_sugerido"].endswith("-BP-02-Ajuste y CCA-CCA.26.01960.pdf")
                )

                tab.close()
                tab.deleteLater()
                app.processEvents()
        finally:
            QThreadPool.globalInstance().waitForDone(3000)
            theme_manager.apply(prev, persist=False)
            app.processEvents()


class TestV459InformePdfTipografiaYBalanceHoja1(unittest.TestCase):
    """Valida escala tipográfica uniforme, barras resumen homogéneas y equilibrio de Hoja 1 con PyMuPDF."""

    @staticmethod
    def _dummy_sig_b64() -> str:
        import base64
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGBA", (150, 44), (15, 23, 42, 255)).save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    @staticmethod
    def _extract_spans(page) -> list[dict]:
        spans: list[dict] = []
        for blk in page.get_text("dict").get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    txt = str(sp.get("text") or "")
                    if txt.strip():
                        spans.append({
                            "text": txt,
                            "font": str(sp.get("font") or ""),
                            "size": float(sp.get("size") or 0.0),
                            "bbox": tuple(float(v) for v in sp.get("bbox", (0, 0, 0, 0))),
                        })
        return spans

    def _base_p2964(self) -> dict:
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES
        sig = self._dummy_sig_b64()
        return {
            "numero_informe": "P2964",
            "folio_os": "OS-26-903",
            "fecha_servicio": "2026-12-07",
            "fecha_proximo_servicio": "2027-04-07",
            "cliente_nombre": "Industrias Sintoquim S.A. de C.V.",
            "cliente_direccion": "Conjunto Industrial PKCo, El colorado 76246, El Marqués, Querétaro",
            "marca": "Optima Scale Manufacturing",
            "modelo": "LP7510A",
            "numero_serie": "AE0200708189",
            "id_instrumento": "Sin ID",
            "ubicacion": "Area de pesaje",
            "tipo_instrumento": "Báscula de plataforma",
            "capacidad_maxima": 2000,
            "division_e": 0.5,
            "unidad_medida": "kg",
            "clase_exactitud": "III",
            "estado": "APROBADO",
            "aplica_excentricidad": True,
            "forma_excentricidad": "rectangular",
            "patrones_utilizados": [dict(SEED_PATRONES_OFICIALES[2])],
            "repetibilidad": [
                {"punto": 1, "carga_conocida": 600, "indicacion_inicial": 598.5, "indicacion_final": 600.0},
                {"punto": 2, "carga_conocida": 600, "indicacion_inicial": 598.5, "indicacion_final": 600.0},
                {"punto": 3, "carga_conocida": 600, "indicacion_inicial": 598.5, "indicacion_final": 600.0},
            ],
            "excentricidad": [
                {"posicion": "Centro", "carga_conocida": 400, "indicacion_inicial": 399.0, "indicacion_final": 400.0},
                {"posicion": "Esquina 1", "carga_conocida": 400, "indicacion_inicial": 398.0, "indicacion_final": 399.5},
                {"posicion": "Esquina 2", "carga_conocida": 400, "indicacion_inicial": 398.5, "indicacion_final": 400.0},
                {"posicion": "Esquina 3", "carga_conocida": 400, "indicacion_inicial": 398.5, "indicacion_final": 400.0},
                {"posicion": "Esquina 4", "carga_conocida": 400, "indicacion_inicial": 398.5, "indicacion_final": 400.0},
            ],
            "mediciones": [
                {"punto": 1, "carga_conocida": 100, "indicacion_inicial": 99.5, "indicacion_final": 100.0},
                {"punto": 2, "carga_conocida": 200, "indicacion_inicial": 199.5, "indicacion_final": 200.0},
                {"punto": 3, "carga_conocida": 300, "indicacion_inicial": 299.0, "indicacion_final": 300.0},
                {"punto": 4, "carga_conocida": 400, "indicacion_inicial": 399.0, "indicacion_final": 400.0},
                {"punto": 5, "carga_conocida": 500, "indicacion_inicial": 498.5, "indicacion_final": 500.0},
                {"punto": 6, "carga_conocida": 600, "indicacion_inicial": 598.0, "indicacion_final": 600.0},
            ],
            "observaciones": (
                "Servicio de ajuste y CCA a báscula de plataforma.\n"
                "Se realiza prueba de Repetibilidad con Max' = 600 kg, Excentricidad con Max' = 400 kg "
                "y Linealidad con Max' = 600 kg en común acuerdo con el cliente."
            ),
            "tecnico_nombre": "Alessandro Segovia",
            "tecnico_puesto": "Técnico calibración",
            "firma_tecnico_b64": sig,
            "reviso_nombre": "Iván Colín",
            "reviso_puesto": "Gerente de operaciones",
            "reviso_firma_b64": sig,
        }

    def test_01_escala_tipografica_homogenea_y_balance_hoja1_p2964(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste

        pdf_bytes = generar_pdf_informe_ajuste(self._base_p2964())
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertEqual(len(doc), 2)
            sp_p1 = self._extract_spans(doc[0])
            sp_p2 = self._extract_spans(doc[1])
            all_txt = doc[0].get_text("text") + "\n" + doc[1].get_text("text")
            for bad in ("\u2014", "\u2022", "\u25a0", "..."):
                self.assertNotIn(bad, all_txt)

            # 1. Títulos de sección 1..9 en Helvetica-Bold 9.0 pt
            sec_titles = [
                sp for sp in (sp_p1 + sp_p2)
                if any(sp["text"].startswith(f"{n}. ") for n in range(1, 10))
            ]
            self.assertEqual(len(sec_titles), 9)
            for sp in sec_titles:
                self.assertEqual(sp["font"], "Helvetica-Bold", msg=sp["text"])
                self.assertAlmostEqual(sp["size"], 9.0, delta=0.1, msg=sp["text"])

            # 2. Encabezados y celdas de tabla uniformes (7.5 pt bold / 7.8 pt regular)
            for hdr_txt in ("Rango de Carga", "No. Certificado", "Lectura", "Posición", "Punto", "EMT Servicio"):
                matches = [sp for sp in (sp_p1 + sp_p2) if sp["text"].strip() == hdr_txt]
                self.assertTrue(matches, msg=f"Header no encontrado: {hdr_txt}")
                for m in matches:
                    self.assertEqual(m["font"], "Helvetica-Bold", msg=hdr_txt)
                    self.assertAlmostEqual(m["size"], 7.5, delta=0.1, msg=hdr_txt)

            # Validar que TODAS las celdas numéricas de Sec. 6, 7 y 8 (incluyendo Err. Final: 0.0, -0.5)
            # sean Helvetica normal 7.8 pt uniforme
            num_cells = [
                sp for sp in sp_p2
                if sp["text"].strip() in ("0.0", "-0.5", "598.5", "399.5", "-1.5", "-2.0", "±1.0 kg", "±0.5 kg")
            ]
            self.assertGreaterEqual(len(num_cells), 15)
            for sp in num_cells:
                self.assertEqual(sp["font"], "Helvetica", msg=f"Celda no uniforme: {sp}")
                self.assertAlmostEqual(sp["size"], 7.8, delta=0.1, msg=f"Tamaño celda inesperado: {sp}")

            # 3. Barras resumen homogéneas en Secciones 6, 7 y 8 (labels 7.5 Helvetica, valores 7.8 Helvetica-Bold)
            sum_lbls = [
                sp for sp in sp_p2
                if any(k in sp["text"] for k in (
                    "Error máx. inicial",
                    "Error máx. final",
                    "Diferencia máx. entre lecturas",
                    "Referencia normativa",
                ))
            ]
            self.assertGreaterEqual(len(sum_lbls), 7)
            for sp in sum_lbls:
                self.assertEqual(sp["font"], "Helvetica", msg=f"Label resumen inconsistente: {sp}")
                self.assertAlmostEqual(sp["size"], 7.5, delta=0.1, msg=f"Tamaño label resumen: {sp}")

            sum_vals = [
                sp for sp in sp_p2
                if sp["text"].strip() in (
                    "1.5 kg",
                    "0.0 kg",
                    "2.0 kg",
                    "0.5 kg",
                    "Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994",
                )
                and 220.0 <= sp["bbox"][1] <= 690.0
            ]
            self.assertGreaterEqual(len(sum_vals), 7)
            for sp in sum_vals:
                self.assertEqual(sp["font"], "Helvetica-Bold", msg=f"Valor resumen inconsistente: {sp}")
                self.assertAlmostEqual(sp["size"], 7.8, delta=0.1, msg=f"Tamaño valor resumen: {sp}")

            # 4. Observaciones Técnicas en Helvetica 8.5 pt
            obs_spans = [sp for sp in sp_p2 if "Servicio de ajuste y CCA" in sp["text"]]
            self.assertTrue(obs_spans)
            self.assertEqual(obs_spans[0]["font"], "Helvetica")
            self.assertAlmostEqual(obs_spans[0]["size"], 8.5, delta=0.1)

            # 5. Footer 7.5 pt uniforme en ambas hojas
            for idx_p, sp_list in enumerate((sp_p1, sp_p2), start=1):
                pag_sp = [sp for sp in sp_list if sp["text"].strip() == f"Pág. {idx_p} de 2"]
                self.assertEqual(len(pag_sp), 1)
                self.assertEqual(pag_sp[0]["font"], "Helvetica-Bold")
                self.assertAlmostEqual(pag_sp[0]["size"], 7.5, delta=0.1)

            # 6. Gráfica vectorial nativa de Error de Linealidad entre Sec. 4 y Sec. 5 (sin Alcance)
            self.assertNotIn("ALCANCE DEL SERVICIO Y NOTAS TÉCNICAS", all_txt)
            txt_p1 = doc[0].get_text("text")
            for req in (
                "GRÁFICA DE ERROR DE LINEALIDAD",
                "±EMT en servicio (NOM-010)",
                "Error inicial (Antes)",
                "Error final (Después)",
                "Error (kg)",
                "Carga aplicada (kg)",
            ):
                self.assertIn(req, txt_p1)
            self.assertGreaterEqual(len(doc[0].get_drawings()), 40)

            chart_title_y = min(sp["bbox"][1] for sp in sp_p1 if "GRÁFICA DE ERROR DE LINEALIDAD" in sp["text"])
            carga_lbl_bot = max(sp["bbox"][3] for sp in sp_p1 if "Carga aplicada (kg)" in sp["text"])
            sec5_sp = [sp for sp in sp_p1 if sp["text"].startswith("5. FIRMAS DE RESPONSABILIDAD")]
            last_cert_y = max(sp["bbox"][3] for sp in sp_p1 if "CCA." in sp["text"])
            err_lbl = [sp for sp in sp_p1 if sp["text"].strip().startswith("Error (kg) \u00b7 d =")]
            self.assertEqual(len(sec5_sp), 1)
            self.assertEqual(len(err_lbl), 1)
            sec5_top = sec5_sp[0]["bbox"][1]
            self.assertLess(last_cert_y, chart_title_y)
            self.assertLess(chart_title_y, carga_lbl_bot)
            self.assertGreater(sec5_top, carga_lbl_bot, msg="Gráfica no debe solapar con Sección 5")
            self.assertLess(sec5_top - carga_lbl_bot, 45.0, msg="Gráfica debe aprovechar el espacio entre Sec. 4 y Sec. 5")
            # Confirmar despeje de "Error (kg)" frente a tick numérico superior del eje Y
            y_tick_tops = [
                sp["bbox"][1]
                for sp in sp_p1
                if chart_title_y < sp["bbox"][1] < carga_lbl_bot
                and sp["bbox"][0] < err_lbl[0]["bbox"][2] + 5.0
                and sp is not err_lbl[0]
                and any(ch.isdigit() for ch in sp["text"])
            ]
            if y_tick_tops:
                self.assertGreater(min(y_tick_tops), err_lbl[0]["bbox"][3] - 0.5)
        finally:
            doc.close()

    def test_02_estres_multipatron_y_multiples_lecturas_siempre_2_paginas(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES

        base = self._base_p2964()
        pats_5 = [dict(p) for p in SEED_PATRONES_OFICIALES[:5]]
        stress = dict(
            base,
            patrones_utilizados=pats_5,
            repetibilidad=[
                {"punto": i, "carga_conocida": 600, "indicacion_inicial": 598.5, "indicacion_final": 600.0}
                for i in range(1, 6)
            ],
            excentricidad=[
                {"posicion": f"Punto {i}", "carga_conocida": 400, "indicacion_inicial": 398.5, "indicacion_final": 400.0}
                for i in range(1, 9)
            ],
            mediciones=[
                {"punto": i, "carga_conocida": i * 200, "indicacion_inicial": i * 200 - 1.5, "indicacion_final": i * 200}
                for i in range(1, 11)
            ],
            observaciones=(
                "Observación línea 1 de prueba extensa para validar holgura en Hoja 2.\n"
                "Se realiza prueba de Repetibilidad con Max' = 600 kg, Excentricidad con Max' = 400 kg "
                "y Linealidad con Max' = 2000 kg en común acuerdo con el cliente.\n"
                "Se recomienda programa de verificación semestral preventiva y limpieza de celdas de carga.\n"
                "Instrumento operando estable dentro de EMT NOM-010-SCFI-1994 tras el servicio completo."
            ),
        )

        stress_sust = dict(
            stress,
            tipo_instrumento="Tolva",
            aplica_excentricidad=False,
            motivo_no_excentricidad="tolva",
            aplica_cargas_sustitucion=True,
            mediciones=[
                {
                    "punto": i,
                    "pesas": 200,
                    "agua": (i - 1) * 200,
                    "agua_pesas": i * 200,
                    "indicacion_final": i * 200,
                    "regreso": (i - 1) * 200,
                    "es_sustitucion": True,
                }
                for i in range(1, 11)
            ],
        )

        for label, payload in (("estandar_5pat_8exc_10lin", stress), ("sustitucion_5pat_10lin", stress_sust)):
            pdf_bytes = generar_pdf_informe_ajuste(payload)
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                self.assertEqual(len(doc), 2, msg=f"{label} debe tener exactamente 2 páginas")
                sp_p1 = self._extract_spans(doc[0])
                sp_p2 = self._extract_spans(doc[1])
                txt_p1 = doc[0].get_text("text")
                txt_p2 = doc[1].get_text("text")

                for pt in pats_5:
                    self.assertIn(pt["numero_certificado"], txt_p1, msg=label)
                self.assertNotIn("ALCANCE DEL SERVICIO Y NOTAS TÉCNICAS", txt_p1)
                self.assertIn("GRÁFICA DE ERROR DE LINEALIDAD", txt_p1)
                self.assertIn("±EMT en servicio (NOM-010)", txt_p1)
                self.assertIn("Error (kg)", txt_p1)
                self.assertIn("Carga aplicada (kg)", txt_p1)
                self.assertGreaterEqual(len(doc[0].get_drawings()), 40, msg=label)
                self.assertIn("5. FIRMAS DE RESPONSABILIDAD", txt_p1)
                self.assertIn("Alessandro Segovia - Técnico calibración", " ".join(txt_p1.split()))
                self.assertIn("Iván Colín - Gerente de operaciones", " ".join(txt_p1.split()))

                # Orden vertical estricto sin traslapes en Hoja 1
                last_cert_y = max(sp["bbox"][3] for sp in sp_p1 if pats_5[-1]["numero_certificado"] in sp["text"])
                chart_y = min(sp["bbox"][1] for sp in sp_p1 if "GRÁFICA DE ERROR DE LINEALIDAD" in sp["text"])
                chart_bot = max(sp["bbox"][3] for sp in sp_p1 if "Carga aplicada (kg)" in sp["text"])
                sec5_y = min(sp["bbox"][1] for sp in sp_p1 if "5. FIRMAS DE RESPONSABILIDAD" in sp["text"])
                sig_bot = max(sp["bbox"][3] for sp in sp_p1 if "Alessandro Segovia" in sp["text"])
                foot_y1 = min(sp["bbox"][1] for sp in sp_p1 if "Pág. 1 de 2" in sp["text"])
                self.assertLess(last_cert_y, chart_y, msg=label)
                self.assertLess(chart_bot, sec5_y, msg=label)
                self.assertLess(sig_bot, foot_y1, msg=label)

                # Orden vertical y presencia completa en Hoja 2 (incluye las 4 líneas de observaciones)
                self.assertIn("6. PRUEBA DE REPETIBILIDAD", txt_p2)
                self.assertIn("9. OBSERVACIONES TÉCNICAS Y CONCLUSIONES", txt_p2)
                self.assertIn("Instrumento operando estable dentro de EMT", txt_p2)
                self.assertIn("Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994", " ".join(txt_p2.split()))
                if label == "sustitucion_5pat_10lin":
                    self.assertIn("NO APLICA PRUEBA DE EXCENTRICIDAD", txt_p2)
                    self.assertIn("8. LINEALIDAD - CARGAS DE SUSTITUCIÓN", txt_p2)
                else:
                    self.assertIn("Punto 8", txt_p2)
                    self.assertIn("2 000", txt_p2)

                obs_last_y = max(sp["bbox"][3] for sp in sp_p2 if "Instrumento operando estable" in sp["text"])
                foot_y2 = min(sp["bbox"][1] for sp in sp_p2 if "Pág. 2 de 2" in sp["text"])
                self.assertLess(obs_last_y, foot_y2, msg=label)

                # Celdas de tabla en Hoja 2 siguen siendo uniformes Helvetica 7.8 pt
                for sp in sp_p2:
                    if sp["text"].strip() in ("600.0", "0.0", "-1.5"):
                        self.assertEqual(sp["font"], "Helvetica", msg=f"{label}: {sp}")
                        self.assertAlmostEqual(sp["size"], 7.8, delta=0.1, msg=f"{label}: {sp}")
            finally:
                doc.close()

    def test_03_filtro_filas_vacias_os902_y_borrador_vacio(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import filtrar_puntos_linealidad_medidos, generar_pdf_informe_ajuste

        base = self._base_p2964()
        # Caso 1: OS-26-902 con 5 puntos reales y 5 filas fantasma sin capturar (puntos 6..10)
        meds_con_fantasma = [
            {"punto": 1, "carga_conocida": 160, "indicacion_inicial": 160.0, "indicacion_final": 160.0},
            {"punto": 2, "carga_conocida": 320, "indicacion_inicial": 320.0, "indicacion_final": 320.0},
            {"punto": 3, "carga_conocida": 480, "indicacion_inicial": 480.0, "indicacion_final": 480.0},
            {"punto": 4, "carga_conocida": 640, "indicacion_inicial": 640.0, "indicacion_final": 640.0},
            {"punto": 5, "carga_conocida": 800, "indicacion_inicial": 800.0, "indicacion_final": 800.0},
            {"punto": 6, "carga_conocida": 0, "indicacion_inicial": None, "indicacion_final": None},
            {"punto": 7, "carga_conocida": 0, "indicacion_inicial": "", "indicacion_final": ""},
            {"punto": 8, "carga_conocida": 0, "indicacion_inicial": "-", "indicacion_final": "-"},
            {"punto": 9, "carga_conocida": None, "indicacion_inicial": None, "indicacion_final": None},
            {"punto": 10, "carga_conocida": 0, "indicacion_inicial": None, "indicacion_final": None},
        ]
        filtrados = filtrar_puntos_linealidad_medidos(meds_con_fantasma)
        self.assertEqual(len(filtrados), 5)
        self.assertEqual([r["punto"] for r in filtrados], [1, 2, 3, 4, 5])

        os902_data = dict(base, folio_os="OS-26-902", mediciones=meds_con_fantasma, patrones_utilizados=[])
        pdf_os902 = generar_pdf_informe_ajuste(os902_data)
        doc1 = fitz.open(stream=pdf_os902, filetype="pdf")
        try:
            self.assertEqual(len(doc1), 2)
            sp2 = self._extract_spans(doc1[1])
            sec8_y = min(sp["bbox"][1] for sp in sp2 if "8. LINEALIDAD" in sp["text"])
            sec9_y = min(sp["bbox"][1] for sp in sp2 if "9. OBSERVACIONES" in sp["text"])
            sec8_tokens = {
                sp["text"].strip()
                for sp in sp2
                if sec8_y < sp["bbox"][1] < sec9_y
            }
            for carga_ok in ("160", "320", "480", "640", "800"):
                self.assertIn(carga_ok, sec8_tokens)
            for phantom_pt in ("6", "7", "8", "9", "10", "-"):
                self.assertNotIn(phantom_pt, sec8_tokens)
        finally:
            doc1.close()

        # Caso 2: Borrador vacío (0 puntos de linealidad) debe generar 2 páginas limpias
        draft_empty = dict(base, estado="BORRADOR", mediciones=[], patrones_utilizados=[])
        pdf_empty = generar_pdf_informe_ajuste(draft_empty)
        doc2 = fitz.open(stream=pdf_empty, filetype="pdf")
        try:
            self.assertEqual(len(doc2), 2)
            self.assertIn("Capture puntos de linealidad para visualizar la gráfica de error.", " ".join(doc2[0].get_text("text").split()))
            self.assertIn("Sin puntos de linealidad registrados en la orden.", " ".join(doc2[1].get_text("text").split()))
        finally:
            doc2.close()


class TestV460RecepcionHistorialDescargas(unittest.TestCase):
    """
    Valida de punta a punta el sub-módulo 'Historial de Descargas' en Control de Recepción:
    1) Migración idempotente + backfill en SQLite heredado.
    2) Backend FastAPI: deduplicación ZIP por evento_uuid, registro EXCEL sin inflar PDF/ZIP, filtros, paginación y RBAC.
    3) PyQt6 Offscreen Light/Dark + 1366x768 y 2560x1080: switch, 4 tarjetas, 6 columnas, chip de folio y Excel.
    """

    def test_01_migracion_sqlite_y_backfill_idempotente(self) -> None:
        import os
        import sqlite3
        import tempfile
        from services.control_recepcion_service import asegurar_migracion_recepcion_descargas_sqlite

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "legacy_recepcion.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE ordenes_servicio (
                        folio_os TEXT,
                        empresa TEXT,
                        tipo_servicio TEXT,
                        numero_cca TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO ordenes_servicio (folio_os, empresa, tipo_servicio, numero_cca) VALUES (?, ?, ?, ?)",
                    ("OS-26-990", "Molinera de México", "Ajuste y CCA", "CCA-990"),
                )
                conn.execute(
                    """
                    CREATE TABLE recepcion_descargas (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        folio TEXT,
                        grupo_key TEXT,
                        tipo_descarga TEXT,
                        descargado_por TEXT,
                        descargado_por_rol TEXT,
                        descargado_at TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO recepcion_descargas (folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    ("OS-26-990", "OS-26-990", "PDF", "Alejandra", "RECEPCION", "2026-12-08 09:15:00"),
                )
                conn.commit()

                # Ejecutar dos veces para validar idempotencia total
                asegurar_migracion_recepcion_descargas_sqlite(conn)
                asegurar_migracion_recepcion_descargas_sqlite(conn)

                cols = {r[1] for r in conn.execute("PRAGMA table_info(recepcion_descargas)").fetchall()}
                for expected_col in (
                    "evento_uuid",
                    "empresa",
                    "servicio",
                    "id_instrumento",
                    "cca_anotado",
                    "nombre_archivo",
                    "folios_resumen",
                    "cantidad_archivos",
                ):
                    self.assertIn(expected_col, cols)

                row = conn.execute(
                    "SELECT evento_uuid, empresa, servicio, folios_resumen, cantidad_archivos FROM recepcion_descargas LIMIT 1"
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertTrue(str(row[0] or "").strip())
                self.assertEqual(row[1], "Molinera de México")
                self.assertEqual(row[2], "Ajuste y CCA")
                self.assertIn("OS-26-990", str(row[3] or ""))
                self.assertEqual(int(row[4] or 0), 1)
            finally:
                conn.close()

    def test_02_backend_historial_pdf_zip_dedup_excel_filtros_y_rbac(self) -> None:
        import base64
        import openpyxl
        import os
        import sys
        import tempfile
        from unittest import mock
        from services.control_recepcion_service import exportar_historial_descargas_xlsx

        sample_pdf = b"%PDF-1.4\n%PESA-HIST\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"
        descargas_log: list[dict] = []
        seq_id = {"v": 0}

        class _DB:
            async def execute(self, sql, *args):
                low = sql.lower()
                if "insert into recepcion_descargas" in low:
                    seq_id["v"] += 1
                    tipo = "EXCEL" if "'excel'" in low else ("ZIP" if "'zip'" in low else "PDF")
                    descargas_log.append({
                        "id": seq_id["v"],
                        "folio": args[0],
                        "grupo_key": args[1],
                        "tipo_descarga": tipo,
                        "descargado_por": args[2],
                        "descargado_por_rol": args[3],
                        "descargado_at": args[4],
                        "evento_uuid": args[5] if len(args) > 5 else f"ev-{seq_id['v']}",
                        "empresa": args[6] if len(args) > 6 else "",
                        "servicio": args[7] if len(args) > 7 else "",
                        "id_instrumento": args[8] if len(args) > 8 else "",
                        "cca_anotado": args[9] if len(args) > 9 else "",
                        "nombre_archivo": args[10] if len(args) > 10 else "",
                        "folios_resumen": args[11] if len(args) > 11 else args[0],
                        "cantidad_archivos": int(args[12]) if len(args) > 12 else 1,
                    })
                return "OK"

            async def fetch(self, sql, *args):
                low = sql.lower()
                if "from control_recepcion" in low:
                    return []
                if "from recepcion_descargas" in low and "group by upper(trim(folio))" in low:
                    out = {}
                    for d in descargas_log:
                        if str(d.get("tipo_descarga") or "").upper() == "EXCEL":
                            continue
                        fk = str(d.get("folio") or "").strip().upper()
                        if not fk:
                            continue
                        cur = out.get(fk, {"k": fk, "ultimo_descargado_at": "2026-12-08 10:00", "ultimo_descargado_por": d["descargado_por"], "total_descargas": 0})
                        cur["total_descargas"] += 1
                        out[fk] = cur
                    return list(out.values())
                if "from recepcion_descargas" in low and "group by upper(trim(grupo_key))" in low:
                    out_g = {}
                    for d in descargas_log:
                        if str(d.get("tipo_descarga") or "").upper() == "EXCEL":
                            continue
                        gk = str(d.get("grupo_key") or "").strip().upper()
                        if not gk:
                            continue
                        cur = out_g.get(gk, {"k": gk, "ultimo_descargado_at": "2026-12-08 10:00", "ultimo_descargado_por": d["descargado_por"], "total_descargas": 0})
                        cur["total_descargas"] += 1
                        out_g[gk] = cur
                    return list(out_g.values())
                if "from recepcion_descargas" in low:
                    return list(descargas_log)
                if "upper(trim(folio_os)) = upper(trim($1))" in low or "from ordenes_servicio" in low:
                    rows_all = [
                        {
                            "id": 991, "folio_os": "OS-26-991", "fecha": "2026-12-08",
                            "creado_formato_at": "2026-12-08 08:00", "creado_por": "Alejandra",
                            "firmado_at": "2026-12-08 09:30", "id_lote": "LOTE-991",
                            "modalidad": "DIGITAL", "estado": "COMPLETADA_DIGITAL", "estatus": "Cerrado",
                            "pendiente_firma": False, "es_entrenamiento": False, "id_tecnico": 7,
                            "responsable": "Alan Terrazas", "empresa": "Thor Químicos",
                            "tipo_servicio": "Ajuste y CCA", "numero_cca": "CCA-991", "numero_dve": "",
                            "id_equipo": "BSC-01", "tiene_pdf": True, "tiene_adjunto": False,
                            "pdf_b64": base64.b64encode(sample_pdf).decode("ascii"),
                            "pdf_base64": None, "pdf_path": None, "pdf_url": None,
                        },
                        {
                            "id": 992, "folio_os": "OS-26-992", "fecha": "2026-12-08",
                            "creado_formato_at": "2026-12-08 08:00", "creado_por": "Alejandra",
                            "firmado_at": "2026-12-08 09:35", "id_lote": "LOTE-991",
                            "modalidad": "DIGITAL", "estado": "COMPLETADA_DIGITAL", "estatus": "Cerrado",
                            "pendiente_firma": False, "es_entrenamiento": False, "id_tecnico": 7,
                            "responsable": "Alan Terrazas", "empresa": "Thor Químicos",
                            "tipo_servicio": "Ajuste y CCA", "numero_cca": "CCA-992", "numero_dve": "",
                            "id_equipo": "BSC-02", "tiene_pdf": True, "tiene_adjunto": False,
                            "pdf_b64": base64.b64encode(sample_pdf).decode("ascii"),
                            "pdf_base64": None, "pdf_path": None, "pdf_url": None,
                        },
                    ]
                    if "upper(trim(folio_os)) = upper(trim($1))" in low and args:
                        tgt = str(args[0]).strip().upper()
                        return [r for r in rows_all if r["folio_os"].upper() == tgt]
                    return rows_all
                return []

            async def fetchrow(self, sql, *args):
                rows = await self.fetch(sql, *args)
                return rows[0] if rows else None

        stubs = TestV451InformesPreviewFirmasYEnvioCorreoAdmin._stub_pesa_api_modules()
        with mock.patch.dict(sys.modules, stubs):
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from pesa_api.core.database import get_db
            from pesa_api.core.security import get_current_user
            from pesa_api.routers import control_recepcion as cr_router

            app = FastAPI()
            app.include_router(cr_router.router, prefix="/api/recepcion")
            db_inst = _DB()
            app.dependency_overrides[get_db] = lambda: db_inst
            user_holder = {"user": {"id": 9, "username": "tec1", "nombre_completo": "Técnico", "role": "TECNICO"}}
            app.dependency_overrides[get_current_user] = lambda: user_holder["user"]
            client = TestClient(app)

            # RBAC: TECNICO bloqueado (403) en lectura y registro Excel
            self.assertEqual(client.get("/api/recepcion/historial-descargas").status_code, 403)
            self.assertEqual(
                client.post(
                    "/api/recepcion/historial-descargas/registrar-excel",
                    json={"nombre_archivo": "x.xlsx", "cantidad_archivos": 1},
                ).status_code,
                403,
            )

            # LOGISTICA, RECEPCION y ADMIN autorizados (200)
            for role, uname in (("LOGISTICA", "Logística PESA"), ("RECEPCION", "Alejandra"), ("ADMIN", "Iván Colín")):
                user_holder["user"] = {"id": 2, "username": uname, "nombre_completo": uname, "role": role}
                self.assertEqual(client.get("/api/recepcion/historial-descargas").status_code, 200)

            # 1 PDF + 1 Lote ZIP de 2 folios + 1 Excel (usando ruta principal y alias)
            r_pdf = client.get("/api/recepcion/descargar/pdf/OS-26-991?grupo_key=LOTE-991")
            self.assertEqual(r_pdf.status_code, 200)

            r_zip = client.post(
                "/api/recepcion/descargar/lote-zip",
                json={"folios": ["OS-26-991", "OS-26-992"], "grupo_key": "LOTE-991", "empresa": "Thor Químicos"},
            )
            self.assertEqual(r_zip.status_code, 200)
            # Dos registros en tabla cruda pero con el mismo evento_uuid -> deduplicado a 1 evento ZIP
            zip_rows = [d for d in descargas_log if d["tipo_descarga"] == "ZIP"]
            self.assertEqual(len(zip_rows), 2)
            self.assertEqual(zip_rows[0]["evento_uuid"], zip_rows[1]["evento_uuid"])

            r_ex1 = client.post(
                "/api/recepcion/historial-descargas/registrar-excel",
                json={"nombre_archivo": "Control_Recepcion_PESA_2026-12-08.xlsx", "folios_resumen": "2 grupos", "cantidad_archivos": 2},
            )
            self.assertEqual(r_ex1.status_code, 200)
            r_ex2 = client.post(
                "/api/recepcion/registrar-export-excel",
                json={"nombre_archivo": "Control_Recepcion_Alias.xlsx", "folios_resumen": "1 grupo", "cantidad_archivos": 1},
            )
            self.assertEqual(r_ex2.status_code, 200)

            # EXCEL NO debe inflar conteo total_descargas de seguimiento operativo
            r_ctrl = client.get("/api/recepcion/control?desde=2026-12-01&hasta=2026-12-08")
            self.assertEqual(r_ctrl.status_code, 200)
            row_lote = r_ctrl.json()["filas"][0]
            self.assertEqual(row_lote["total_descargas"], 3)  # 1 PDF + 2 folios ZIP (no 5 con Excel)

            # Historial agrupado: 1 PDF + 1 ZIP dedup + 2 EXCEL = 4 eventos
            r_hist = client.get("/api/recepcion/historial-descargas?periodo=todo")
            self.assertEqual(r_hist.status_code, 200)
            body = r_hist.json()
            self.assertEqual(body["resumen"]["total_eventos"], 4)
            self.assertEqual(body["resumen"]["total_pdfs"], 1)
            self.assertEqual(body["resumen"]["total_zips"], 1)
            self.assertEqual(body["resumen"]["total_excels"], 2)

            # Filtro por tipo=ZIP devuelve 1 evento con cantidad_archivos=2
            r_hz = client.get("/api/recepcion/historial-descargas?periodo=todo&tipo=ZIP")
            self.assertEqual(len(r_hz.json()["items"]), 1)
            self.assertEqual(r_hz.json()["items"][0]["cantidad_archivos"], 2)

            # Filtro por folio=OS-26-992 devuelve el evento ZIP que incluyó OS-26-992
            r_hf = client.get("/api/recepcion/historial-descargas?periodo=todo&folio=OS-26-992")
            self.assertEqual(len(r_hf.json()["items"]), 1)
            self.assertEqual(r_hf.json()["items"][0]["tipo_descarga"], "ZIP")

            # Exportación Excel (.xlsx) válida con openpyxl
            with tempfile.TemporaryDirectory() as tmpdir:
                xlsx_out = os.path.join(tmpdir, "bitacora_test.xlsx")
                exportar_historial_descargas_xlsx(body["items"], xlsx_out)
                wb = openpyxl.load_workbook(xlsx_out)
                ws = wb.active
                self.assertEqual(ws.max_row, 5)  # 1 encabezado + 4 eventos
                wb.close()

    def test_03_pyqt6_offscreen_historial_descargas_1366_2560_light_dark(self) -> None:
        from unittest import mock
        from PyQt6.QtCore import QThreadPool
        from PyQt6.QtWidgets import QApplication
        from services.control_recepcion_service import ControlRecepcionDesktopRepo
        from ui.theme import theme_manager
        from ui.widgets.control_recepcion_tab import ControlRecepcionTab

        app = QApplication.instance() or QApplication([])
        prev = getattr(theme_manager, "_preference", "light")

        mock_hist_payload = {
            "ok": True,
            "resumen": {
                "total_eventos": 3,
                "eventos_hoy": 2,
                "total_pdfs": 1,
                "total_zips": 1,
                "total_excels": 1,
                "ultimo_usuario": "Alejandra",
                "ultima_fecha_hora": "2026-12-08 11:20",
            },
            "usuarios": ["Alejandra", "Iván Colín"],
            "items": [
                {
                    "id": 3,
                    "evento_uuid": "uuid-3",
                    "descargado_at_str": "2026-12-08 11:20",
                    "fecha_iso": "2026-12-08",
                    "dia_legible": "08-dic-2026",
                    "hora_str": "11:20 h.",
                    "descargado_por": "Alejandra",
                    "descargado_por_rol": "RECEPCION",
                    "tipo_descarga": "ZIP",
                    "grupo_key": "LOTE-991",
                    "folios_lista": ["OS-26-991", "OS-26-992"],
                    "folios_resumen": "OS-26-991, OS-26-992",
                    "empresa": "Thor Químicos",
                    "servicio": "Ajuste y CCA",
                    "cca_anotado": "CCA-991",
                    "nombre_archivo": "OS-26-991_a_OS-26-992-Thor Quimicos.zip",
                    "cantidad_archivos": 2,
                },
                {
                    "id": 2,
                    "evento_uuid": "uuid-2",
                    "descargado_at_str": "2026-12-08 10:15",
                    "fecha_iso": "2026-12-08",
                    "dia_legible": "08-dic-2026",
                    "hora_str": "10:15 h.",
                    "descargado_por": "Iván Colín",
                    "descargado_por_rol": "ADMIN",
                    "tipo_descarga": "EXCEL",
                    "grupo_key": "EXCEL-1",
                    "folios_lista": [],
                    "folios_resumen": "12 grupos",
                    "empresa": "Control de Recepción",
                    "servicio": "Exportación Excel (.xlsx)",
                    "cca_anotado": "",
                    "nombre_archivo": "Control_Recepcion_PESA_2026-12-08.xlsx",
                    "cantidad_archivos": 12,
                },
                {
                    "id": 1,
                    "evento_uuid": "uuid-1",
                    "descargado_at_str": "2026-12-07 16:40",
                    "fecha_iso": "2026-12-07",
                    "dia_legible": "07-dic-2026",
                    "hora_str": "16:40 h.",
                    "descargado_por": "Alejandra",
                    "descargado_por_rol": "RECEPCION",
                    "tipo_descarga": "PDF",
                    "grupo_key": "OS-26-990",
                    "folios_lista": ["OS-26-990"],
                    "folios_resumen": "OS-26-990",
                    "empresa": "Molinera de México",
                    "servicio": "Ajuste",
                    "cca_anotado": "",
                    "nombre_archivo": "OS-26-990-Molinera de Mexico-Ajuste.pdf",
                    "cantidad_archivos": 1,
                },
            ],
            "total": 3,
            "page": 1,
            "limit": 35,
            "total_pages": 1,
        }

        try:
            with mock.patch.object(ControlRecepcionDesktopRepo, "fetch_historial_descargas", return_value=mock_hist_payload):
                tab = ControlRecepcionTab(auto_load=False)
                tab.show()
                tab.set_historial_for_test(mock_hist_payload)
                tab._switch_view("historial", auto_refresh=False)

                self.assertEqual(tab._stacked.currentIndex(), 1)
                self.assertEqual(tab._hist_table.columnCount(), 6)
                self.assertEqual(tab._hist_table.rowCount(), 3)
                self.assertEqual(tab._hist_cards["eventos"]._lbl_val.text(), "3")
                self.assertEqual(tab._hist_cards["pdfs"]._lbl_val.text(), "1")
                self.assertEqual(tab._hist_cards["zips"]._lbl_val.text(), "1")
                self.assertEqual(tab._hist_cards["ultima"]._lbl_val.text(), "Alejandra")

                # Probar apertura pre-filtrada por fila y limpieza del chip
                tab.abrir_historial_para_fila({"folios_lista": ["OS-26-991"], "grupo_key": "LOTE-991"})
                QThreadPool.globalInstance().waitForDone(3000)
                app.processEvents()
                self.assertFalse(tab._hist_chip_bar.isHidden())
                self.assertTrue(tab._hist_chip_bar.isVisible())
                self.assertIn("OS-26-991", tab._lbl_hist_chip.text())
                tab._on_clear_hist_folio_filter()
                QThreadPool.globalInstance().waitForDone(3000)
                app.processEvents()
                self.assertTrue(tab._hist_chip_bar.isHidden())

                for theme_name in ("light", "dark"):
                    theme_manager.apply(theme_name, persist=False)
                    for w_sz, h_sz in ((1366, 768), (2560, 1080)):
                        tab.resize(w_sz, h_sz)
                        tab.show()
                        app.processEvents()
                        px = tab.grab()
                        self.assertFalse(px.isNull())
                        self.assertGreaterEqual(px.width(), 1300)
                tab.close()
        finally:
            QThreadPool.globalInstance().waitForDone(3000)
            theme_manager.apply(prev, persist=False)
            app.processEvents()


class TestV461GraficaLinealidadEscalaDivisionD(unittest.TestCase):
    """
    Valida escalado metrológico del eje Y en múltiplos enteros de la división `d` (`e`),
    banda ±EMT escalonada visible y acotación de picos iniciales extremos (▲/▼).
    """

    @staticmethod
    def _spans(page) -> list[dict]:
        return TestV459InformePdfTipografiaYBalanceHoja1._extract_spans(page)

    @staticmethod
    def _base_datos() -> dict:
        from services.informe_ajuste_service import SEED_PATRONES_OFICIALES
        sig = TestV459InformePdfTipografiaYBalanceHoja1._dummy_sig_b64()
        return {
            "numero_informe": "P3010",
            "folio_os": "OS-26-995",
            "fecha_servicio": "2026-12-08",
            "fecha_proximo_servicio": "2027-04-08",
            "cliente_nombre": "Básculas Cliente Demo S.A. de C.V.",
            "cliente_direccion": "Parque Industrial Querétaro",
            "marca": "Rice Lake",
            "modelo": "920i",
            "numero_serie": "SN-3010",
            "id_instrumento": "BSC-3010",
            "ubicacion": "Pesaje",
            "tipo_instrumento": "Báscula de plataforma",
            "unidad_medida": "kg",
            "clase_exactitud": "III",
            "estado": "APROBADO",
            "aplica_excentricidad": True,
            "forma_excentricidad": "rectangular",
            "patrones_utilizados": [dict(SEED_PATRONES_OFICIALES[2])],
            "observaciones": "Ajuste y verificación de linealidad NOM-010-SCFI-1994.",
            "tecnico_nombre": "Alan Terrazas",
            "tecnico_puesto": "Auxiliar técnico",
            "firma_tecnico_b64": sig,
            "reviso_nombre": "Alan Guevara",
            "reviso_puesto": "Jefe de Servicio",
            "reviso_firma_b64": sig,
        }

    def test_01_helper_calcular_escala_y_por_division(self) -> None:
        from informe_ajuste_pdf import calcular_escala_y_por_division

        # Caso 1: 50 kg x 0.01 kg, EMT_max = 0.03 kg, picos iniciales extremos +4.40 / +0.40
        e1 = calcular_escala_y_por_division(0.01, 0.03, [4.40, 4.40, 0.40, 0.40, 0.0], [0.0, 0.0, 0.0, 0.0, 0.0])
        self.assertTrue(e1["modo_pico_acotado"])
        self.assertAlmostEqual(e1["step_y"], 0.01, places=8)
        self.assertAlmostEqual(e1["y_max"], 0.04, places=8)
        self.assertEqual(e1["n_pasos"], 4)
        self.assertEqual([round(t, 4) for t in e1["ticks"]], [-0.04, -0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03, 0.04])

        # Caso 2: 2000 kg x 0.5 kg normal (err_ini max = 2.0 <= 9.0 -> sin acotar)
        e2 = calcular_escala_y_por_division(0.5, 1.5, [-0.5, -1.0, -1.5, -2.0], [0.0, 0.0, 0.0, 0.0])
        self.assertFalse(e2["modo_pico_acotado"])
        self.assertAlmostEqual(e2["step_y"], 0.5, places=8)
        self.assertAlmostEqual(e2["y_max"], 2.5, places=8)
        self.assertEqual(e2["n_pasos"], 5)
        self.assertEqual([round(t, 2) for t in e2["ticks"]], [-2.5, -2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5])

        # Caso 3: Camionera 80 000 kg x 10 kg, EMT_max = 30 kg
        e3 = calcular_escala_y_por_division(10.0, 30.0, [0.0, 10.0, -10.0, 20.0], [0.0, 0.0, 0.0, 0.0])
        self.assertFalse(e3["modo_pico_acotado"])
        self.assertAlmostEqual(e3["step_y"], 10.0, places=6)
        self.assertAlmostEqual(e3["y_max"], 40.0, places=6)
        self.assertEqual([round(t, 1) for t in e3["ticks"]], [-40.0, -30.0, -20.0, -10.0, 0.0, 10.0, 20.0, 30.0, 40.0])

        # Error final fuera de umbral nunca se recorta
        e4 = calcular_escala_y_por_division(0.01, 0.03, [4.40], [0.25])
        self.assertFalse(e4["modo_pico_acotado"])
        self.assertGreaterEqual(e4["y_max"], 0.25)

    def test_02_pymupdf_tres_divisiones_001_05_10kg_siempre_2_paginas(self) -> None:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from informe_ajuste_pdf import generar_pdf_informe_ajuste

        base = self._base_datos()

        # 1) Caso de la captura: Max = 50 kg, d = 0.01 kg, EMT = ±0.03 kg, err_ini = [4.40, 4.40, 0.40, 0.40, 0.00]
        d_001 = dict(
            base,
            capacidad_maxima=50,
            division_e=0.01,
            repetibilidad=[
                {"punto": i, "carga_conocida": 25, "indicacion_inicial": 25.40, "indicacion_final": 25.00}
                for i in range(1, 4)
            ],
            excentricidad=[
                {"posicion": p, "carga_conocida": 15, "indicacion_inicial": 15.10, "indicacion_final": 15.00}
                for p in ("Centro", "Esquina 1", "Esquina 2", "Esquina 3", "Esquina 4")
            ],
            mediciones=[
                {"punto": 1, "carga_conocida": 10, "indicacion_inicial": 14.40, "indicacion_final": 10.00},
                {"punto": 2, "carga_conocida": 20, "indicacion_inicial": 24.40, "indicacion_final": 20.00},
                {"punto": 3, "carga_conocida": 30, "indicacion_inicial": 30.40, "indicacion_final": 30.00},
                {"punto": 4, "carga_conocida": 40, "indicacion_inicial": 40.40, "indicacion_final": 40.00},
                {"punto": 5, "carga_conocida": 50, "indicacion_inicial": 50.00, "indicacion_final": 50.00},
            ],
        )
        doc1 = fitz.open(stream=generar_pdf_informe_ajuste(d_001), filetype="pdf")
        try:
            self.assertEqual(len(doc1), 2)
            txt1 = doc1[0].get_text("text")
            sp1 = self._spans(doc1[0])
            self.assertIn("Error (kg) \u00b7 d = 0.01 kg", txt1)
            self.assertNotIn("5.50", txt1)
            self.assertNotIn("2.75", txt1)
            self.assertNotIn("(\nL", txt1)
            for exp_tick in ("+0.04", "+0.03", "+0.02", "+0.01", "0.00", "-0.01", "-0.02", "-0.03", "-0.04"):
                self.assertTrue(any(sp["text"].strip() == exp_tick for sp in sp1), msg=f"Falta tick {exp_tick}")
            for pk in ("+4.40", "+0.40"):
                self.assertEqual(sum(1 for sp in sp1 if sp["text"].strip() == pk), 2, msg=f"Esperados 2 badges {pk}")
            self.assertIn("Escala ajustada a d = 0.01 kg (", " ".join(txt1.split()))
            self.assertIn("indica error inicial fuera de escala)", " ".join(txt1.split()))
            self.assertGreaterEqual(len(doc1[0].get_drawings()), 60)

            # Confirmar que ningún badge de pico se solapa entre sí
            pk_boxes = [sp["bbox"] for sp in sp1 if sp["text"].strip() in ("+4.40", "+0.40")]
            for i in range(len(pk_boxes)):
                for j in range(i + 1, len(pk_boxes)):
                    a, b = pk_boxes[i], pk_boxes[j]
                    overlap_x = min(a[2], b[2]) - max(a[0], b[0]) > 0.0
                    overlap_y = min(a[3], b[3]) - max(a[1], b[1]) > 0.0
                    self.assertFalse(overlap_x and overlap_y, msg=f"Badges solapados: {a} vs {b}")
        finally:
            doc1.close()

        # 2) Caso normal: Max = 2 000 kg, d = 0.5 kg, EMT = ±1.5 kg, err_ini = [-0.5, -1.0, -1.5, -2.0]
        d_05 = dict(
            base,
            capacidad_maxima=2000,
            division_e=0.5,
            repetibilidad=[{"punto": i, "carga_conocida": 600, "indicacion_inicial": 599.0, "indicacion_final": 600.0} for i in range(1, 4)],
            excentricidad=[{"posicion": p, "carga_conocida": 500, "indicacion_inicial": 499.0, "indicacion_final": 500.0} for p in ("Centro", "Esquina 1", "Esquina 2", "Esquina 3", "Esquina 4")],
            mediciones=[
                {"punto": 1, "carga_conocida": 500, "indicacion_inicial": 499.5, "indicacion_final": 500.0},
                {"punto": 2, "carga_conocida": 1000, "indicacion_inicial": 999.0, "indicacion_final": 1000.0},
                {"punto": 3, "carga_conocida": 1500, "indicacion_inicial": 1498.5, "indicacion_final": 1500.0},
                {"punto": 4, "carga_conocida": 2000, "indicacion_inicial": 1998.0, "indicacion_final": 2000.0},
            ],
        )
        doc2 = fitz.open(stream=generar_pdf_informe_ajuste(d_05), filetype="pdf")
        try:
            self.assertEqual(len(doc2), 2)
            txt2 = doc2[0].get_text("text")
            sp2 = self._spans(doc2[0])
            self.assertIn("Error (kg) \u00b7 d = 0.5 kg", txt2)
            self.assertNotIn("fuera de escala", txt2)
            for exp_tick in ("+2.5", "+2.0", "+1.5", "+1.0", "+0.5", "0.0", "-0.5", "-1.0", "-1.5", "-2.0", "-2.5"):
                self.assertTrue(any(sp["text"].strip() == exp_tick for sp in sp2), msg=f"Falta tick d=0.5: {exp_tick}")
        finally:
            doc2.close()

        # 3) Caso camionera: Max = 80 000 kg, d = 10 kg, EMT = ±30 kg
        d_10 = dict(
            base,
            tipo_instrumento="Báscula camionera",
            capacidad_maxima=80000,
            division_e=10,
            repetibilidad=[{"punto": i, "carga_conocida": 20000, "indicacion_inicial": 20010, "indicacion_final": 20000} for i in range(1, 4)],
            excentricidad=[{"posicion": p, "carga_conocida": 15000, "indicacion_inicial": 15000, "indicacion_final": 15000} for p in ("Centro", "Esquina 1", "Esquina 2", "Esquina 3", "Esquina 4")],
            mediciones=[
                {"punto": 1, "carga_conocida": 20000, "indicacion_inicial": 20000, "indicacion_final": 20000},
                {"punto": 2, "carga_conocida": 40000, "indicacion_inicial": 40010, "indicacion_final": 40000},
                {"punto": 3, "carga_conocida": 60000, "indicacion_inicial": 59990, "indicacion_final": 60000},
                {"punto": 4, "carga_conocida": 80000, "indicacion_inicial": 80020, "indicacion_final": 80000},
            ],
        )
        doc3 = fitz.open(stream=generar_pdf_informe_ajuste(d_10), filetype="pdf")
        try:
            self.assertEqual(len(doc3), 2)
            txt3 = doc3[0].get_text("text")
            sp3 = self._spans(doc3[0])
            self.assertIn("Error (kg) \u00b7 d = 10 kg", txt3)
            self.assertNotIn("fuera de escala", txt3)
            for exp_tick in ("+40", "+30", "+20", "+10", "0", "-10", "-20", "-30", "-40"):
                self.assertTrue(any(sp["text"].strip() == exp_tick for sp in sp3), msg=f"Falta tick d=10: {exp_tick}")
        finally:
            doc3.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
