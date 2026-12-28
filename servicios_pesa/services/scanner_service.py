"""
Servicio de Escaneos.
Gestiona la copia, renombrado y registro de archivos escaneados
desde los clientes hacia la carpeta centralizada en el servidor.
"""
import hashlib
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import SERVER_FILES_BASE, ESCANEOS_DIR
from database.connection import db_pool

logger = logging.getLogger(__name__)

EXTENSIONES_PERMITIDAS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


class ScannerService:
    """
    Gestiona la adjunción de archivos escaneados a las OS.

    Flujo:
    1. Validar que el archivo de origen existe y es de tipo permitido.
    2. Construir el nombre de destino: OS-AA-NNN-ESCANEADO.{ext}
    3. Copiar el archivo a la ruta UNC del servidor.
    4. Calcular hash MD5 del archivo destino para integridad.
    5. Registrar en adjuntos_os y actualizar estado de OS a ESCANEADA.
    """

    def __init__(self, server_base: str = SERVER_FILES_BASE) -> None:
        self.server_base = Path(server_base)
        self.escaneos_dir = self.server_base / ESCANEOS_DIR

    def attach_scan(
        self,
        os_id: int,
        folio_os: str,
        source_path: str,
        tecnico_id: Optional[int] = None,
    ) -> dict:
        """
        Adjunta un archivo escaneado a una OS.

        Args:
            os_id:       ID de la Orden de Servicio en la BD.
            folio_os:    Folio de la OS (ej. 'OS-26-443').
            source_path: Ruta completa al archivo de origen en el cliente.
            tecnico_id:  ID del técnico que adjunta el archivo (opcional).

        Returns:
            Diccionario con la info del archivo adjuntado:
            {'nombre_archivo', 'ruta_completa', 'hash_md5', 'tamano_bytes'}

        Raises:
            FileNotFoundError: Si el archivo de origen no existe.
            ValueError:        Si la extensión no está permitida.
            OSError:           Si hay error al copiar el archivo (VPN caída, etc.).
        """
        source = Path(source_path)

        # 1. Validaciones
        if not source.exists():
            raise FileNotFoundError(f"El archivo no existe: {source_path}")

        ext = source.suffix.lower()
        if ext not in EXTENSIONES_PERMITIDAS:
            raise ValueError(
                f"Tipo de archivo no permitido: '{ext}'. "
                f"Permitidos: {', '.join(sorted(EXTENSIONES_PERMITIDAS))}"
            )

        # 2. En modo API Render, subir archivo directamente via multipart/form-data
        from services.api_client import api_client
        from services.folio_2027_service import sanitizar_folio_archivo
        folio_fs = sanitizar_folio_archivo(folio_os) or "ORDEN"
        if api_client.should_use_api():
            md5 = self._calculate_md5(source)
            tamano = source.stat().st_size
            nombre_destino = f"{folio_fs}-ESCANEADO{ext}"
            raw_bytes = source.read_bytes()
            resp = api_client.post(
                f"/api/ordenes/{int(os_id or 0)}/adjunto",
                data={
                    "folio_os": str(folio_os or "").strip(),
                    "modalidad": "FISICO",
                    "estatus": "Cerrado",
                },
                files={"archivo": (nombre_destino, raw_bytes)},
                timeout=(15.0, 60.0),
            )
            if getattr(resp, "status_code", 0) not in (200, 201):
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                raise RuntimeError(detail or f"Error subiendo escaneo a Render (HTTP {getattr(resp, 'status_code', 0)})")
            return {
                "nombre_archivo": nombre_destino,
                "ruta_completa": f"Render:/uploads/{nombre_destino}",
                "hash_md5": md5,
                "tamano_bytes": tamano,
            }

        # 2. Construir nombre y ruta de destino
        nombre_destino = f"{folio_fs}-ESCANEADO{ext}"
        dest_dir = self._ensure_dest_dir()
        dest_path = dest_dir / nombre_destino

        # 3. Copiar archivo
        logger.info(f"Copiando '{source_path}' → '{dest_path}'")
        try:
            shutil.copy2(str(source), str(dest_path))
        except OSError as exc:
            raise OSError(
                f"Error al copiar el archivo al servidor.\n"
                f"Verifique que la VPN esté activa y la ruta '{self.server_base}' sea accesible.\n"
                f"Detalle: {exc}"
            ) from exc

        # 4. Calcular hash MD5
        md5 = self._calculate_md5(dest_path)
        tamano = dest_path.stat().st_size

        logger.info(
            f"Archivo copiado exitosamente: {nombre_destino} "
            f"({tamano} bytes, MD5={md5})"
        )

        # 5. Registrar en BD y actualizar estado
        self._register_in_db(
            os_id=os_id,
            nombre_archivo=nombre_destino,
            ruta_completa=str(dest_path),
            hash_md5=md5,
            tipo_archivo=ext.lstrip("."),
            tamano_bytes=tamano,
            tecnico_id=tecnico_id,
        )

        return {
            "nombre_archivo": nombre_destino,
            "ruta_completa": str(dest_path),
            "hash_md5": md5,
            "tamano_bytes": tamano,
        }

    def _ensure_dest_dir(self) -> Path:
        """Crea el directorio de destino si no existe."""
        try:
            self.escaneos_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(
                f"No se puede acceder al directorio del servidor: {self.escaneos_dir}\n"
                f"Verifique la conexión VPN. Detalle: {exc}"
            ) from exc
        return self.escaneos_dir

    @staticmethod
    def _calculate_md5(file_path: Path, chunk_size: int = 65536) -> str:
        """Calcula el hash MD5 de un archivo."""
        hasher = hashlib.md5()
        with open(file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                hasher.update(chunk)
        return hasher.hexdigest()

    @staticmethod
    def _register_in_db(
        os_id: int,
        nombre_archivo: str,
        ruta_completa: str,
        hash_md5: str,
        tipo_archivo: str,
        tamano_bytes: int,
        tecnico_id: Optional[int],
    ) -> None:
        """Registra el adjunto en la BD y actualiza el estado de la OS."""
        with db_pool.transaction() as conn:
            with conn.cursor() as cur:
                # Insertar o actualizar adjunto existente sin depender de UNIQUE(id_os)
                cur.execute(
                    "SELECT id FROM adjuntos_os WHERE id_os = %s ORDER BY id DESC LIMIT 1",
                    (os_id,),
                )
                adj_row = cur.fetchone()
                if adj_row:
                    cur.execute(
                        """
                        UPDATE adjuntos_os
                        SET nombre_archivo        = %s,
                            ruta_completa         = %s,
                            hash_md5              = %s,
                            tipo_archivo          = %s,
                            tamano_bytes          = %s,
                            id_tecnico_cargador   = %s,
                            fecha_adjunto         = NOW()
                        WHERE id = %s
                        """,
                        (nombre_archivo, ruta_completa, hash_md5,
                         tipo_archivo, tamano_bytes, tecnico_id, adj_row[0]),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO adjuntos_os (
                            id_os, nombre_archivo, ruta_completa, hash_md5,
                            tipo_archivo, tamano_bytes, id_tecnico_cargador, fecha_adjunto
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                        """,
                        (os_id, nombre_archivo, ruta_completa, hash_md5,
                         tipo_archivo, tamano_bytes, tecnico_id),
                    )

                # Actualizar estado de OS a ESCANEADA + firmado_at/fecha_conclusion conservando fecha_servicio existente
                from services.control_recepcion_service import now_mexico_naive
                now_mx = now_mexico_naive()
                try:
                    cur.execute(
                        """
                        UPDATE ordenes_servicio
                        SET estado                = 'ESCANEADA',
                            firmado_at            = COALESCE(firmado_at, %s),
                            fecha_conclusion      = COALESCE(fecha_conclusion, firmado_at, %s),
                            fecha_servicio        = COALESCE(fecha_servicio, fecha, %s),
                            fecha_servicio_origen = COALESCE(fecha_servicio_origen, 'CAPTURA_TECNICO'),
                            updated_at            = NOW()
                        WHERE id = %s
                        """,
                        (now_mx, now_mx, now_mx.date(), os_id),
                    )
                except Exception:
                    try:
                        cur.execute(
                            """
                            UPDATE ordenes_servicio
                            SET estado = 'ESCANEADA',
                                firmado_at = COALESCE(firmado_at, %s),
                                updated_at = NOW()
                            WHERE id = %s
                            """,
                            (now_mx, os_id),
                        )
                    except Exception:
                        cur.execute(
                            "UPDATE ordenes_servicio SET estado = 'ESCANEADA' WHERE id = %s",
                            (os_id,),
                        )

        logger.info(f"OS ID={os_id} marcada como ESCANEADA en BD.")

    def verify_server_access(self) -> bool:
        """Verifica que la ruta del servidor es accesible (VPN activa)."""
        return self.server_base.exists()


# Instancia singleton
scanner_service = ScannerService()
