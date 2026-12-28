"""
pesa_api/main.py — Aplicación FastAPI principal para Servicios PESA v2.0.

Arranque:
    uvicorn pesa_api.main:app --host 0.0.0.0 --port 8000 --reload

Endpoints base:
    GET  /             → Healthcheck
    POST /auth/login   → JWT login
    GET  /api/v1/...   → API protegida por JWT
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from pesa_api.core.config  import settings
from pesa_api.core.database import init_db_pool, close_db_pool
from pesa_api.routers      import (
    auth, os_router, sync, equipos, entrega_semanal, catalogos,
    usuarios_router, errores_router, admin_router, admin_alertas_router, control_recepcion,
    dashboard_cca_router, dashboard_vendedores_router, informes_ajuste_router,
    kpi_calidad_router, tecnico_calidad_router,
    kpi_global_router, kpi_matriz_router, desktop_router,
)

logger = logging.getLogger("pesa_api")

# ─── Lifespan (startup / shutdown) ───────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicializa el pool de BD al arrancar y lo cierra al apagar."""
    env_mode = "RENDER (remoto)" if settings.DB_IS_REMOTE else "LOCAL (localhost)"
    logger.info("🚀 Servicios PESA API v2.0 iniciando — Entorno: %s", env_mode)
    logger.info("   PostgreSQL: %s:%s/%s", settings.DB_HOST, settings.DB_PORT, settings.DB_NAME)
    await init_db_pool()
    # ── Migración automática de columnas opcionales ───────────────────────────
    # Agrega columnas que pueden faltar en instalaciones antiguas de la BD.
    # ADD COLUMN IF NOT EXISTS es idempotente: no falla si ya existen.
    try:
        from pesa_api.core.database import get_pool
        async with get_pool().acquire() as conn:
            for ddl in [
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS sync_version  INTEGER DEFAULT 1",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS sync_at       TIMESTAMPTZ",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS device_id     TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS estatus       TEXT DEFAULT 'Proceso'",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS modalidad     VARCHAR(50) DEFAULT 'DIGITAL'",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS unidad_medida VARCHAR(20) DEFAULT 'kg'",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firma_tecnico_descargada TEXT",
                "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_digital      TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_generado  BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_path      TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_url       TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_b64       TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS numero_cca    VARCHAR(100)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS numero_dve    VARCHAR(100)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS hologramas    TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_excentricidad VARCHAR(100)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS puntos_excentricidad INTEGER DEFAULT 5",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS puntos_exactitud INTEGER DEFAULT 5",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS geometria_puntos VARCHAR(80)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS usa_sustitucion BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aplica_cargas_sustitucion BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aplica_enlaces_sustitucion BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cantidad_enlaces INTEGER DEFAULT 3",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS capacidad_maxima DOUBLE PRECISION",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS division_minima DOUBLE PRECISION",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS tipo_instrumento VARCHAR(150)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS excentricidad_icono VARCHAR(40)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS excentricidad_otro_especificacion TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_enviado BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_cliente TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_destino TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS correo_cc TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_envio_correo TIMESTAMPTZ",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_at TIMESTAMPTZ",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_a TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_canal TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS enviado_cliente_nota TEXT",
                "CREATE INDEX IF NOT EXISTS idx_os_pendientes_envio_admin ON ordenes_servicio (firmado_at DESC, updated_at DESC) WHERE COALESCE(correo_enviado, FALSE) = FALSE AND COALESCE(es_entrenamiento, FALSE) = FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_cancelacion TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cancelada_por TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_cancelacion TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS sin_correo_cliente BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_sin_correo TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_version INTEGER DEFAULT 1",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pdf_base64 TEXT",
                # v4.0.7: Flujo 'Asignar para recabar firma' preservando técnico responsable
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS pendiente_firma BOOLEAN DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS tecnico_recaba_firma_id INTEGER",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS tecnico_recaba_firma_nombre TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS asignado_firma_por TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_asignacion_firma TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firma_recabada_por TEXT",
                # v4.0.7: Índices PostgreSQL idempotentes para Dashboard y Sync de alta velocidad
                "CREATE INDEX IF NOT EXISTS idx_os_fecha_id_desc ON ordenes_servicio (fecha DESC, id DESC)",
                "CREATE INDEX IF NOT EXISTS idx_os_folio_os ON ordenes_servicio (folio_os)",
                "CREATE INDEX IF NOT EXISTS idx_os_estado ON ordenes_servicio (estado)",
                "CREATE INDEX IF NOT EXISTS idx_os_estatus ON ordenes_servicio (estatus)",
                "CREATE INDEX IF NOT EXISTS idx_os_id_lote ON ordenes_servicio (id_lote)",
                "CREATE INDEX IF NOT EXISTS idx_os_id_tecnico ON ordenes_servicio (id_tecnico)",
                "CREATE INDEX IF NOT EXISTS idx_os_tec_recaba_firma ON ordenes_servicio (tecnico_recaba_firma_id)",
                "CREATE INDEX IF NOT EXISTS idx_os_id_cliente ON ordenes_servicio (id_cliente)",
                "CREATE INDEX IF NOT EXISTS idx_os_updated_at ON ordenes_servicio (updated_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_os_pendiente_firma ON ordenes_servicio (pendiente_firma) WHERE pendiente_firma = TRUE",
                "CREATE INDEX IF NOT EXISTS idx_adjuntos_os_id_os ON adjuntos_os (id_os)",
                "ALTER TABLE ordenes_servicio DROP CONSTRAINT IF EXISTS chk_os_estado",
                """UPDATE ordenes_servicio
                   SET correo_destino = CASE
                       WHEN correo_cliente IS NOT NULL AND correo_cliente LIKE '%@%'
                            AND LOWER(TRIM(correo_cliente)) NOT IN ('cliente', 'sin registrar', 'destinatario registrado')
                       THEN TRIM(correo_cliente)
                       ELSE NULL
                   END
                   WHERE LOWER(TRIM(COALESCE(correo_destino, ''))) IN ('cliente', 'sin registrar', 'destinatario registrado')""",
                """UPDATE ordenes_servicio os
                   SET correo_destino = COALESCE(
                       NULLIF(TRIM(os.correo_cliente), ''),
                       (SELECT NULLIF(TRIM(cs.email), '') FROM cliente_sucursales cs WHERE cs.id = os.sucursal_id AND cs.email LIKE '%@%' LIMIT 1),
                       (SELECT NULLIF(TRIM(cc.email), '') FROM cat_clientes cc WHERE cc.id = os.id_cliente AND cc.email LIKE '%@%' LIMIT 1)
                   )
                   WHERE os.correo_enviado = TRUE
                     AND (os.correo_destino IS NULL OR TRIM(os.correo_destino) = '')""",
                """CREATE TABLE IF NOT EXISTS catalogo_marcas_modelos (
                    id SERIAL PRIMARY KEY,
                    marca VARCHAR(100) NOT NULL,
                    modelo VARCHAR(100) NOT NULL,
                    CONSTRAINT uq_marca_modelo UNIQUE (marca, modelo)
                )""",
                # v4.1.0: Tabla dedicada de Control de Recepción (reemplazo del Excel manual)
                """CREATE TABLE IF NOT EXISTS control_recepcion (
                    grupo_key              TEXT PRIMARY KEY,
                    factura_estatus        TEXT DEFAULT 'PENDIENTE',
                    certificado_bs         TEXT,
                    confirmacion_os        BOOLEAN DEFAULT FALSE,
                    confirmacion_os_por    TEXT,
                    confirmacion_os_fecha  TIMESTAMP,
                    check_escaneada_manual BOOLEAN,
                    notas_recepcion        TEXT,
                    updated_at             TIMESTAMP DEFAULT NOW(),
                    updated_by             TEXT
                )""",
                "CREATE INDEX IF NOT EXISTS idx_control_recepcion_updated_at ON control_recepcion (updated_at DESC)",
                # v4.1.2: Modo Entrenamiento (sandbox aislado de pruebas con folios ENT-*)
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE",
                "CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio (es_entrenamiento, fecha DESC)",
                # v4.3.5: Formato OSOCC multi-celda (1..50 celdas en 1 folio/PDF)
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS cantidad_celdas INTEGER DEFAULT 1",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS celdas_json TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS orden_en_lote INTEGER",
                "CREATE INDEX IF NOT EXISTS idx_os_lote_orden ON ordenes_servicio (id_lote, orden_en_lote)",
                # v4.6.0: Tipos de documento OSOI y OSOCS (Subgrupo Observaciones) — seguro ante vistas y permisos
                """DO $$
                BEGIN
                    ALTER TABLE ordenes_servicio DROP CONSTRAINT IF EXISTS chk_tipo_documento;
                EXCEPTION WHEN OTHERS THEN NULL;
                END $$;""",
                """DO $$
                BEGIN
                    ALTER TABLE control_folios ALTER COLUMN tipo_folio TYPE VARCHAR(16);
                EXCEPTION WHEN OTHERS THEN NULL;
                END $$;""",
                """DO $$
                BEGIN
                    ALTER TABLE control_folios DROP CONSTRAINT IF EXISTS chk_tipo_folio;
                    ALTER TABLE control_folios ADD CONSTRAINT chk_tipo_folio
                        CHECK (UPPER(TRIM(tipo_folio)) IN ('OS', 'RMA', 'RE', 'LP', 'LV', 'OSOB', 'OSOCC', 'OSOI', 'OSOCS'));
                EXCEPTION WHEN OTHERS THEN NULL;
                END $$;""",
                """DO $$
                BEGIN
                    CREATE OR REPLACE FUNCTION generate_folio(p_tipo VARCHAR, p_anio SMALLINT)
                    RETURNS VARCHAR AS $fn$
                    DECLARE
                        v_consecutivo INTEGER;
                        v_anio_corto TEXT;
                        v_tipo_clean TEXT;
                    BEGIN
                        v_tipo_clean := UPPER(TRIM(p_tipo));
                        v_anio_corto := LPAD((p_anio % 100)::TEXT, 2, '0');
                        INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                        VALUES (v_tipo_clean, p_anio, 1, NOW())
                        ON CONFLICT (tipo_folio, anio) DO UPDATE
                            SET ultimo_consecutivo = control_folios.ultimo_consecutivo + 1,
                                updated_at = NOW()
                        RETURNING ultimo_consecutivo INTO v_consecutivo;
                        RETURN v_tipo_clean || '-' || v_anio_corto || '-' || v_consecutivo::TEXT;
                    END;
                    $fn$ LANGUAGE plpgsql;
                EXCEPTION WHEN OTHERS THEN NULL;
                END $$;""",
                # v4.5.7: Trazabilidad de descargas en Recepción y fechas Creación vs Realizado/Firmado
                """CREATE TABLE IF NOT EXISTS recepcion_descargas (
                    id SERIAL PRIMARY KEY,
                    folio TEXT NOT NULL,
                    grupo_key TEXT,
                    tipo_descarga TEXT NOT NULL DEFAULT 'PDF',
                    descargado_por TEXT NOT NULL,
                    descargado_por_rol TEXT,
                    descargado_at TIMESTAMP NOT NULL,
                    evento_uuid TEXT,
                    empresa TEXT,
                    servicio TEXT,
                    id_instrumento TEXT,
                    cca_anotado TEXT,
                    nombre_archivo TEXT,
                    folios_resumen TEXT,
                    cantidad_archivos INTEGER NOT NULL DEFAULT 1
                )""",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS evento_uuid TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS empresa TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS servicio TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS id_instrumento TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS cca_anotado TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS nombre_archivo TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS folios_resumen TEXT",
                "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS cantidad_archivos INTEGER NOT NULL DEFAULT 1",
                "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_folio ON recepcion_descargas(folio, descargado_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_grupo ON recepcion_descargas(grupo_key, descargado_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_fecha ON recepcion_descargas(descargado_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_evento ON recepcion_descargas(evento_uuid)",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_formato_at TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_por TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firmado_at TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio DATE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_conclusion TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_origen TEXT DEFAULT 'AUTO'",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_ajustada_por TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_ajustada_at TIMESTAMP",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_motivo_ajuste TEXT",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS intervalos_json TEXT",
                "DO $$ BEGIN ALTER TABLE equipos_cliente ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN NOT NULL DEFAULT FALSE; ALTER TABLE equipos_cliente ADD COLUMN IF NOT EXISTS intervalos_json TEXT; EXCEPTION WHEN OTHERS THEN NULL; END $$;",
                "DO $$ BEGIN ALTER TABLE cliente_equipos ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN NOT NULL DEFAULT FALSE; ALTER TABLE cliente_equipos ADD COLUMN IF NOT EXISTS intervalos_json TEXT; EXCEPTION WHEN OTHERS THEN NULL; END $$;",
                "DO $$ BEGIN ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN NOT NULL DEFAULT FALSE; ALTER TABLE informes_servicio ADD COLUMN IF NOT EXISTS intervalos_json TEXT; EXCEPTION WHEN OTHERS THEN NULL; END $$;",
                "CREATE INDEX IF NOT EXISTS idx_ordenes_creado_formato_at ON ordenes_servicio (creado_formato_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_ordenes_firmado_at ON ordenes_servicio (firmado_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_ordenes_fecha_servicio ON ordenes_servicio (fecha_servicio DESC)",
                "CREATE INDEX IF NOT EXISTS idx_ordenes_fecha_conclusion ON ordenes_servicio (fecha_conclusion DESC)",
            ]:
                await conn.execute(ddl)

            try:
                from services.dashboard_cca_service import DDL_DASHBOARD_CCA_PG
                for ddl_cca in DDL_DASHBOARD_CCA_PG:
                    await conn.execute(ddl_cca)
            except Exception as exc_cca:
                logger.warning("[STARTUP] No se pudo inicializar Dashboard CCA: %s", exc_cca)

            try:
                from services.dashboard_vendedores_service import DDL_VENDEDORES_PG
                for ddl_vend in DDL_VENDEDORES_PG:
                    await conn.execute(ddl_vend)
            except Exception as exc_vend:
                logger.warning("[STARTUP] No se pudo inicializar Vendedores Solicitantes: %s", exc_vend)

            try:
                from services.folio_2027_service import DDL_SECUENCIAS_FOLIOS_PG
                await conn.execute(DDL_SECUENCIAS_FOLIOS_PG)
            except Exception as exc_f27:
                logger.warning("[STARTUP] No se pudo inicializar secuencias_folios: %s", exc_f27)

            try:
                from pesa_api.core.data_safety import ensure_ordenes_respaldo_firmas
                await ensure_ordenes_respaldo_firmas(conn)
            except Exception as exc_boveda:
                logger.warning("[STARTUP] No se pudo inicializar ordenes_respaldo_firmas: %s", exc_boveda)

            # v4.5.8: Garantizar restricciones UNIQUE reales para todos los ON CONFLICT
            # sin perder datos históricos y consolidando espacios en control_folios.
            for uq_label, uq_stmts in [
                (
                    "ordenes_servicio(folio_os)",
                    [
                        """WITH dups AS (
                            SELECT id, folio_os,
                                   ROW_NUMBER() OVER (PARTITION BY folio_os ORDER BY id DESC) AS rn
                            FROM ordenes_servicio
                            WHERE folio_os IS NOT NULL
                        )
                        UPDATE ordenes_servicio o
                        SET folio_os = o.folio_os || '-DUP-' || o.id
                        FROM dups
                        WHERE o.id = dups.id AND dups.rn > 1""",
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ordenes_servicio_folio_os ON ordenes_servicio (folio_os)",
                    ],
                ),
                (
                    "control_folios(tipo_folio, anio)",
                    [
                        """UPDATE control_folios cf
                        SET tipo_folio = UPPER(TRIM(cf.tipo_folio)),
                            ultimo_consecutivo = agg.mx_c,
                            updated_at = COALESCE(agg.mx_u, NOW())
                        FROM (
                            SELECT MIN(ctid) AS keep_ctid,
                                   UPPER(TRIM(tipo_folio)) AS tf,
                                   anio,
                                   MAX(ultimo_consecutivo) AS mx_c,
                                   MAX(updated_at) AS mx_u
                            FROM control_folios
                            GROUP BY UPPER(TRIM(tipo_folio)), anio
                        ) agg
                        WHERE cf.ctid = agg.keep_ctid
                          AND (
                              cf.tipo_folio <> agg.tf
                              OR COALESCE(cf.ultimo_consecutivo, 0) <> COALESCE(agg.mx_c, 0)
                          )""",
                        """DELETE FROM control_folios cf
                        USING (
                            SELECT MIN(ctid) AS keep_ctid,
                                   UPPER(TRIM(tipo_folio)) AS tf,
                                   anio
                            FROM control_folios
                            GROUP BY UPPER(TRIM(tipo_folio)), anio
                            HAVING COUNT(*) > 1
                        ) agg
                        WHERE UPPER(TRIM(cf.tipo_folio)) = agg.tf
                          AND cf.anio = agg.anio
                          AND cf.ctid <> agg.keep_ctid""",
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_control_folios_tipo_anio ON control_folios (tipo_folio, anio)",
                    ],
                ),
                (
                    "det_excentricidad(id_os, posicion_id)",
                    [
                        """DELETE FROM det_excentricidad d
                        USING (
                            SELECT id,
                                   ROW_NUMBER() OVER (PARTITION BY id_os, posicion_id ORDER BY id DESC) AS rn
                            FROM det_excentricidad
                        ) x
                        WHERE d.id = x.id AND x.rn > 1""",
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_det_excentricidad_os_pos ON det_excentricidad (id_os, posicion_id)",
                    ],
                ),
                (
                    "det_repetibilidad(id_os, posicion_id)",
                    [
                        """DELETE FROM det_repetibilidad d
                        USING (
                            SELECT id,
                                   ROW_NUMBER() OVER (PARTITION BY id_os, posicion_id ORDER BY id DESC) AS rn
                            FROM det_repetibilidad
                        ) x
                        WHERE d.id = x.id AND x.rn > 1""",
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_det_repetibilidad_os_pos ON det_repetibilidad (id_os, posicion_id)",
                    ],
                ),
                (
                    "det_exactitud(id_os, punto_id)",
                    [
                        """DELETE FROM det_exactitud d
                        USING (
                            SELECT id,
                                   ROW_NUMBER() OVER (PARTITION BY id_os, punto_id ORDER BY id DESC) AS rn
                            FROM det_exactitud
                        ) x
                        WHERE d.id = x.id AND x.rn > 1""",
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_det_exactitud_os_pto ON det_exactitud (id_os, punto_id)",
                    ],
                ),
            ]:
                try:
                    async with conn.transaction():
                        for stmt in uq_stmts:
                            await conn.execute(stmt)
                except Exception as _uq_err:
                    logger.warning("⚠️  UNIQUE INDEX %s omitido en lifespan: %s", uq_label, _uq_err)
            try:
                from pathlib import Path as _Path_bf
                import sys as _sys_bf
                _srv_bf = str(_Path_bf(__file__).resolve().parents[1] / "servicios_pesa")
                if _srv_bf not in _sys_bf.path:
                    _sys_bf.path.insert(0, _srv_bf)
                from services.control_recepcion_service import (
                    SQL_BACKFILL_CREADO_FALLBACK_PG,
                    SQL_BACKFILL_CREADO_PG,
                    SQL_BACKFILL_FECHA_CONCLUSION_PG,
                    SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG,
                    SQL_BACKFILL_FECHA_SERVICIO_PG,
                    SQL_BACKFILL_FIRMADO_PG,
                    SQL_BACKFILL_RECEPCION_DESCARGAS_PG,
                    SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG,
                )
                try:
                    await conn.execute(SQL_BACKFILL_CREADO_PG)
                except Exception:
                    await conn.execute(SQL_BACKFILL_CREADO_FALLBACK_PG)
                await conn.execute(SQL_BACKFILL_FIRMADO_PG)
                try:
                    await conn.execute(SQL_BACKFILL_FECHA_SERVICIO_PG)
                except Exception:
                    await conn.execute(SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG)
                await conn.execute(SQL_BACKFILL_FECHA_CONCLUSION_PG)
                try:
                    await conn.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_PG)
                    await conn.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG)
                except Exception as _bf_desc_err:
                    logger.debug("Backfill recepcion_descargas omitido: %s", _bf_desc_err)
                try:
                    from services.admin_alertas_service import SQL_BACKFILL_ENVIADO_CLIENTE_PG
                    await conn.execute(SQL_BACKFILL_ENVIADO_CLIENTE_PG)
                except Exception as _bf_env_err:
                    logger.debug("Backfill enviado_cliente omitido: %s", _bf_env_err)
            except Exception as _bf_err:
                logger.warning("⚠️  Backfill fechas creación/firma en lifespan omitido: %s", _bf_err)
            # v4.2.0: Tablas autónomas de Básculas y Celdas por Cliente
            try:
                import sys as _sys
                from pathlib import Path as _Path
                _srv_dir = str(_Path(__file__).resolve().parents[1] / "servicios_pesa")
                if _srv_dir not in _sys.path:
                    _sys.path.insert(0, _srv_dir)
                from services.equipo_service import asegurar_tablas_equipos_async
                await asegurar_tablas_equipos_async(conn)
                from services.informe_ajuste_service import asegurar_tablas_informes_async
                await asegurar_tablas_informes_async(conn)
                from services.kpi_calidad_service import asegurar_tabla_auditoria_kpi_async
                await asegurar_tabla_auditoria_kpi_async(conn)
                try:
                    from services.kpi_global_service import (
                        asegurar_tablas_kpi_global_async,
                        sincronizar_tecnicos_default_kpi_global_async,
                    )
                    from services.kpi_matriz_engine import asegurar_y_sembrar_kpi_matriz_async
                    await asegurar_tablas_kpi_global_async(conn)
                    await sincronizar_tecnicos_default_kpi_global_async(conn)
                    await asegurar_y_sembrar_kpi_matriz_async(conn)
                except Exception as _kg_err:
                    logger.warning("⚠️  DDL kpi_global en lifespan omitido: %s", _kg_err)
            except Exception as _eq_err:
                logger.warning("⚠️  DDL equipos_cliente en lifespan omitido: %s", _eq_err)
        logger.info("✅ Migración de columnas de sync y catálogo marcas/modelos completada")
    except Exception as e:
        logger.warning("⚠️  Migración automática no pudo completarse: %s", e)
    yield
    await close_db_pool()
    logger.info("API detenida.")

# ─── Aplicación ──────────────────────────────────────────────────────────────

app = FastAPI(
    title       = "Servicios PESA API",
    description = (
        "API REST para sincronización Offline-First entre el servidor central "
        "(PostgreSQL) y las tablets Android de los técnicos de campo.\n\n"
        "**Roles RBAC:** admin · logistica · servicio · recepcion"
    ),
    version     = "2.0.0",
    docs_url    = "/docs",
    redoc_url   = "/redoc",
    lifespan    = lifespan,
)

# ─── CORS ─────────────────────────────────────────────────────────────────────
# allow_origins=["*"] permite peticiones desde cualquier origen:
# tablets Android (LAN), Render dashboard, curl, etc.
# Si necesitas restringir, agrega CORS_ORIGINS al .env o al dashboard de Render.
app.add_middleware(
    CORSMiddleware,
    allow_origins     = settings.CORS_ORIGINS,   # ["*"] — configurado en config.py
    allow_credentials = False,                    # False es obligatorio con allow_origins=["*"]
    allow_methods     = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers     = ["*"],
)
# Compresión GZip para payloads JSON (reduce ~75% tráfico hacia Render)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# ─── Middleware de logging ────────────────────────────────────────────────────

@app.middleware("http")
async def log_requests(request: Request, call_next):
    import time
    start = time.perf_counter()
    response = await call_next(request)
    ms = (time.perf_counter() - start) * 1000
    logger.info(
        "%s %s → %d  (%.1fms)",
        request.method, request.url.path, response.status_code, ms
    )
    return response

# ─── Manejador de errores global ─────────────────────────────────────────────

@app.exception_handler(PermissionError)
async def permission_handler(request: Request, exc: PermissionError):
    return JSONResponse(
        status_code = status.HTTP_403_FORBIDDEN,
        content     = {"detail": str(exc)},
    )

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error("[UNHANDLED EXCEPTION] %s %s: %s", request.method, request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR,
        content     = {"detail": f"Error interno en servidor: {str(exc)}"},
    )

# ─── Routers ─────────────────────────────────────────────────────────────────

app.include_router(auth.router,             prefix="/auth",             tags=["Autenticación"])
app.include_router(auth.router,             prefix="/api/auth",         tags=["Autenticación API"])
app.include_router(auth.router,             prefix="/api/v1/auth",      tags=["Autenticación V1"])
app.include_router(os_router.router,        prefix="/api/v1/os",        tags=["Órdenes de Servicio"])
app.include_router(sync.router,             prefix="/api/v1/sync",      tags=["Sincronización Offline"])
app.include_router(sync.router,             prefix="/api/sync",         tags=["Sincronización Offline Legacy"])
app.include_router(sync.router,             prefix="/api/ordenes",      tags=["Sincronización Ordenes Legacy"])
app.include_router(sync.router,             prefix="/api/v1/ordenes",   tags=["Sincronización Ordenes V1"])
app.include_router(equipos.router,          prefix="/api/v1/equipos",   tags=["Catálogo de Equipos"])
app.include_router(equipos.router,          prefix="/api/equipos",      tags=["Catálogo de Equipos Legacy"])
app.include_router(entrega_semanal.router,  prefix="/api/v1/entregas",  tags=["Entregas Semanales"])
# ── Catálogos y Ordenes desde Tablet ────────────────────────────────────────────
app.include_router(catalogos.router,        prefix="/api/v1",              tags=["Catálogos"])
app.include_router(catalogos.router,        prefix="/api",                 tags=["Catálogos Legacy"])
# ── Firma de perfil del técnico + errores de campo (v3.1) ────────────────
app.include_router(usuarios_router.router,  prefix="/api/v1/usuarios",     tags=["Usuarios - Firma"])
app.include_router(usuarios_router.router,  prefix="/api/usuarios",        tags=["Usuarios - Firma Legacy"])
app.include_router(errores_router.router,   prefix="/api/v1/errores-tecnicos", tags=["Errores Técnicos"])
# ── Administración y mantenimiento de datos (solo admin) ──────────────
app.include_router(admin_router.router,      prefix="/api/v1/admin",          tags=["Administración"])
app.include_router(admin_router.router,      prefix="/api/admin",             tags=["Administración Legacy"])
app.include_router(admin_alertas_router.router, prefix="/api/v1/admin/alertas", tags=["Alertas Envío Admin V1"])
app.include_router(admin_alertas_router.router, prefix="/api/admin/alertas",    tags=["Alertas Envío Admin"])
# ── Control de Recepción (exclusivo ADMIN y RECEPCION — v4.1.0) ────────
app.include_router(control_recepcion.router, prefix="/api/recepcion",         tags=["Control de Recepción"])
app.include_router(control_recepcion.router, prefix="/api/v1/recepcion",      tags=["Control de Recepción V1"])
# ── Dashboard CCA (exclusivo ADMIN y Alan Guevara) ─────────────────────
app.include_router(dashboard_cca_router.router, prefix="/api/dashboard-cca",    tags=["Dashboard CCA"])
app.include_router(dashboard_cca_router.router, prefix="/api/v1/dashboard-cca", tags=["Dashboard CCA V1"])
# ── Dashboard Vendedores (ADMIN, Recepción, Logística y 4 Vendedores) ───
app.include_router(dashboard_vendedores_router.router, prefix="/api/dashboard-vendedores",    tags=["Dashboard Vendedores"])
app.include_router(dashboard_vendedores_router.router, prefix="/api/v1/dashboard-vendedores", tags=["Dashboard Vendedores V1"])
# ── Informes de Ajuste NOM-010, Patrones y Mi Firma (v4.3.0) ───────────
app.include_router(informes_ajuste_router.router, prefix="/api/v1",           tags=["Informes de Ajuste V1"])
app.include_router(informes_ajuste_router.router, prefix="/api",              tags=["Informes de Ajuste Legacy"])
# ── KPI Calidad PDF (exclusivo ADMIN — v4.3.7) ────────────────────────
app.include_router(kpi_calidad_router.router, prefix="/api/admin/kpi-calidad",    tags=["KPI Calidad PDF"])
app.include_router(kpi_calidad_router.router, prefix="/api/v1/admin/kpi-calidad", tags=["KPI Calidad PDF V1"])
# ── KPI Global (exclusivo ADMIN, LOGISTICA y RECEPCION — v4.4.5 / v5 Matriz)
app.include_router(kpi_matriz_router.router,        prefix="/api/kpi-global",              tags=["KPI Global Matriz"])
app.include_router(kpi_matriz_router.router,        prefix="/api/v1/kpi-global",           tags=["KPI Global Matriz V1"])
app.include_router(kpi_matriz_router.admin_router,  prefix="/api/admin/kpi-global",        tags=["KPI Global Matriz Admin"])
app.include_router(kpi_matriz_router.admin_router,  prefix="/api/v1/admin/kpi-global",     tags=["KPI Global Matriz Admin V1"])
app.include_router(kpi_global_router.router,  prefix="/api/kpi-global",           tags=["KPI Global"])
app.include_router(kpi_global_router.router,  prefix="/api/v1/kpi-global",        tags=["KPI Global V1"])
# ── Cliente Desktop Windows Portátil (v4.4.8) ─────────────────────────
app.include_router(desktop_router.router,     prefix="/api/v1/desktop",           tags=["Desktop Portátil V1"])
app.include_router(desktop_router.router,     prefix="/api/desktop",              tags=["Desktop Portátil"])
# ── Notificaciones y Medidor de Calidad del Técnico (v4.3.8) ──────────
app.include_router(tecnico_calidad_router.router, prefix="/api/tecnico/mi-calidad",    tags=["Mi Calidad Técnico"])
app.include_router(tecnico_calidad_router.router, prefix="/api/v1/tecnico/mi-calidad", tags=["Mi Calidad Técnico V1"])

# ── Archivos Estáticos (PDFs y adjuntos) ──────────────────────────────────────
import os
from fastapi.staticfiles import StaticFiles
_upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
os.makedirs(_upload_dir, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=_upload_dir), name="uploads")

# ─── Healthcheck ─────────────────────────────────────────────────────────────

@app.get("/health", tags=["Sistema"], include_in_schema=False)
@app.get("/api/v1/ping", tags=["Sistema"], include_in_schema=False)
@app.get("/", tags=["Sistema"], summary="Healthcheck")
async def root():
    """
    Verifica que la API esté funcionando.
    Retorna estado del servidor, versión y estado de la BD.
    Siempre responde HTTP 200 — incluso si PostgreSQL no está conectado.
    """
    from pesa_api.core.database import is_db_available, get_pool

    db_status = "disconnected"
    if is_db_available():
        try:
            async with get_pool().acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_status = "connected"
        except Exception:
            db_status = "error"

    return {
        "service": "Servicios PESA API",
        "version": "2.0.0",
        "status":  "ok",
        "db":      db_status,
        "db_host": f"{settings.DB_HOST}:{settings.DB_PORT}/{settings.DB_NAME}",
        "docs":    "/docs",
    }
