"""
Configuración central de Servicios PESA.
Todas las variables sensibles se leen desde variables de entorno o archivo .env
Copiar .env.example a .env y ajustar los valores antes de ejecutar.

MULTIPLATAFORMA:
  - Windows : %%APPDATA%%\\PesaServicios\\
  - macOS   : ~/Library/Application Support/PesaServicios/
  - Linux   : ~/.pesaservicios/
"""
import os
import sys
import platform
from pathlib import Path
from dotenv import load_dotenv


# ══════════════════════════════════════════════════════════════════════════════
# DIRECTORIO DE DATOS DE USUARIO (con permisos de escritura garantizados)
# ══════════════════════════════════════════════════════════════════════════════

def get_app_data_dir() -> Path:
    """
    Devuelve la carpeta raíz de datos de la app según el sistema operativo.
    Siempre tiene permisos de escritura (nunca apunta al bundle ni al DMG).
    """
    sistema = platform.system()
    if sistema == "Darwin":                                      # macOS
        base = Path.home() / "Library" / "Application Support" / "PesaServicios"
    elif sistema == "Windows":
        local_app = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        base = Path(local_app) / "Servicios_PESA"
    else:                                                        # Linux / otros
        base = Path.home() / ".pesaservicios"

    try:
        base.mkdir(parents=True, exist_ok=True)
        # Verificar permiso de lectura/escritura
        test_env = base / ".env"
        if test_env.exists():
            with open(test_env, "r", encoding="utf-8"):
                pass
    except (PermissionError, OSError):
        base = Path("/tmp") / "PesaServicios"
        base.mkdir(parents=True, exist_ok=True)
    return base


APP_DATA_DIR: Path = get_app_data_dir()


# ══════════════════════════════════════════════════════════════════════════════
# CARGA DEL ARCHIVO .ENV (resiliente a bundles PyInstaller y DMG)
# ══════════════════════════════════════════════════════════════════════════════

def _cargar_env() -> None:
    """
    Busca el archivo .env en múltiples ubicaciones en orden de prioridad:
      1. APP_DATA_DIR (configuración del usuario en Application Support / AppData)
      2. Junto al ejecutable instalado (Windows: carpeta del .exe; macOS: fuera del .app)
      3. Directorio de desarrollo (servicios_pesa / os.getcwd)
      4. Dentro del bundle PyInstaller (sys._MEIPASS) — solo valores por defecto
    La configuración externa gana sobre la empaquetada para poder rotar
    credenciales sin recompilar ni redistribuir el ejecutable.
    """
    candidatos: list[Path] = []
    frozen = getattr(sys, "frozen", False)

    # ─ 1. Configuración del usuario (%LOCALAPPDATA%\Servicios_PESA\.env + legacy) ─
    candidatos.append(APP_DATA_DIR / ".env")
    if platform.system() == "Windows":
        legacy_app = os.environ.get("APPDATA")
        if legacy_app:
            candidatos.append(Path(legacy_app) / "PesaServicios" / ".env")

    # ─ 2. Junto al ejecutable instalado ──────────────────────────────────────
    if frozen:
        exe_dir = Path(sys.executable).parent
        candidatos.append(exe_dir / ".env")
        candidatos.append(exe_dir.parent / ".env")
        candidatos.append(exe_dir.parent.parent / ".env")
        candidatos.append(exe_dir.parent.parent.parent / ".env")  # junto al .app

    # ─ 3. Directorio de trabajo y código fuente (solo en modo desarrollo) ────
    if not frozen:
        candidatos.append(Path(__file__).parent / ".env")
        candidatos.append(Path(__file__).parent.parent / ".env")
    candidatos.append(Path(os.getcwd()) / ".env")

    # ─ 4. Bundle PyInstaller (valores empaquetados) ──────────────────────────
    _meipass = getattr(sys, "_MEIPASS", None)
    if frozen and _meipass:
        candidatos.append(Path(_meipass) / ".env")

    for ruta in candidatos:
        try:
            if ruta.exists():
                load_dotenv(ruta, override=True)
                return  # Carga solo el primero encontrado
        except (PermissionError, OSError):
            continue

    try:
        load_dotenv(override=True)   # no-op silencioso si no hay .env
    except (PermissionError, OSError):
        pass


_cargar_env()


# ══════════════════════════════════════════════════════════════════════════════
# APLICACIÓN
# ══════════════════════════════════════════════════════════════════════════════
APP_NAME         = "Servicios PESA"
APP_VERSION      = "1.0.0"
APP_ORGANIZATION = "Básculas PESA"
DEFAULT_RENDER_API_URL = "https://pesa-api-za9i.onrender.com"

_raw_api_url = (
    os.getenv("PESA_API_URL", "")
    or os.getenv("API_URL", "")
    or DEFAULT_RENDER_API_URL
).strip().rstrip("/")
if getattr(sys, "frozen", False) and os.getenv("PESA_ALLOW_LOCALHOST_API", "").strip() != "1":
    _low_url = _raw_api_url.lower()
    if (not _raw_api_url) or ("127.0.0.1" in _low_url) or ("localhost" in _low_url):
        _raw_api_url = DEFAULT_RENDER_API_URL
API_BASE_URL     = _raw_api_url or DEFAULT_RENDER_API_URL

_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
HAS_DIRECT_DB_CONFIG: bool = bool(
    _DATABASE_URL or os.getenv("PESA_DB_PASSWORD", "").strip()
)


# ══════════════════════════════════════════════════════════════════════════════
# BASE DE DATOS
# Prioridad:
#   1. DATABASE_URL (Render Production)  →  postgresql://user:pass@host:5432/db
#   2. Variables PESA_DB_* individuales  →  Render / Red local / VPN
#   3. Defaults hardcoded               →  Render PostgreSQL (producción nube)
# ══════════════════════════════════════════════════════════════════════════════

def _parse_db_url(url: str) -> dict:
    """Parsea un DATABASE_URL PostgreSQL en un dict compatible con psycopg2."""
    import urllib.parse
    p = urllib.parse.urlparse(url)
    return {
        "host":             p.hostname or "localhost",
        "port":             p.port or 5432,
        "database":         (p.path or "/pesa_db").lstrip("/"),
        "user":             p.username or "pesa_user",
        "password":         p.password or os.getenv("PESA_DB_PASSWORD", ""),
        "connect_timeout":  int(os.getenv("PESA_DB_CONNECT_TIMEOUT", "4")),
        "application_name": APP_NAME,
        "options":          "-c search_path=public",
        "sslmode":          "require" if p.hostname and (".render.com" in p.hostname or "sslmode=require" in url) else "require",
    }

_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if _DATABASE_URL:
    # Modo producción: Render PostgreSQL via DATABASE_URL
    DB_CONFIG: dict = _parse_db_url(_DATABASE_URL)
else:
    # Modo con variables PESA_DB_* o localhost por defecto
    db_host = os.getenv("PESA_DB_HOST", "127.0.0.1").strip()
    db_port = int(os.getenv("PESA_DB_PORT", "5432").strip())
    db_name = os.getenv("PESA_DB_NAME", "pesa_db").strip()
    db_user = os.getenv("PESA_DB_USER", "pesa_user").strip()
    db_pass = os.getenv("PESA_DB_PASSWORD", "").strip()  # nunca hardcodear: viene de .env
    ssl_mode = os.getenv("PESA_DB_SSLMODE", "require" if ".render.com" in db_host else "prefer").strip()

    DB_CONFIG: dict = {
        "host":             db_host,
        "port":             db_port,
        "database":         db_name,
        "user":             db_user,
        "password":         db_pass,
        "connect_timeout":  int(os.getenv("PESA_DB_CONNECT_TIMEOUT", "4")),
        "application_name": APP_NAME,
        "options":          "-c search_path=public",
        "sslmode":          ssl_mode,
    }



# ══════════════════════════════════════════════════════════════════════════════
# RUTAS DE ARCHIVOS (Servidor central via VPN/LAN)
# ══════════════════════════════════════════════════════════════════════════════

def _get_files_path() -> str:
    """
    Resuelve la ruta de archivos compartidos según el SO y disponibilidad.

    Prioridad:
      1. Variable de entorno PESA_FILES_PATH (si está definida)
      2. macOS: /Volumes/PesaServidorCentral (si el volumen SMB está montado)
      3. macOS fallback: ~/Library/Application Support/PesaServicios/archivos (local)
      4. Windows: ruta UNC \\\\192.168.0.9\\PesaServidorCentral
      5. Linux: ~/.pesaservicios/archivos
    """
    env_val = os.getenv("PESA_FILES_PATH", "").strip()
    if env_val:
        return env_val

    sistema = platform.system()
    if sistema == "Darwin":  # macOS
        smb_mount = Path("/Volumes/PesaServidorCentral")
        if smb_mount.exists() and smb_mount.is_dir():
            return str(smb_mount)  # Volumen SMB montado ✓
        # Fallback local: nunca crashea, siempre escribible
        local_files = APP_DATA_DIR / "archivos"
        local_files.mkdir(parents=True, exist_ok=True)
        return str(local_files)
    elif sistema == "Windows":
        return r"\\192.168.0.9\PesaServidorCentral"
    else:
        local_files = APP_DATA_DIR / "archivos"
        local_files.mkdir(parents=True, exist_ok=True)
        return str(local_files)


SERVER_FILES_BASE: str = _get_files_path()
ESCANEOS_DIR: str      = "Escaneos_OS"   # Subcarpeta para escaneos
PDF_DIR: str           = "PDF_OS"        # Subcarpeta para PDFs del servidor


# ══════════════════════════════════════════════════════════════════════════════
# RUTAS LOCALES (escritura garantizada en cualquier plataforma)
# ══════════════════════════════════════════════════════════════════════════════

# Directorio de PDFs generados localmente (modo campo / tablet / sin red)
PDFS_DIR: Path = APP_DATA_DIR / "formatos_generados"
PDFS_DIR.mkdir(parents=True, exist_ok=True)

# SQLite local para modo offline
LOCAL_DB_PATH: str = os.getenv(
    "PESA_LOCAL_DB",
    str(APP_DATA_DIR / "pesa_local.db"),
)

# Carpeta de PDFs en la tablet (compatible con ambos sistemas)
TABLET_PDF_DIR: str = os.getenv(
    "PESA_TABLET_PDF_DIR",
    str(Path.home() / "Documents" / "PESA_Tablet" / "Formatos_Generados"),
)

# Intervalo de auto-sincronización en background (ms). 5 minutos por defecto.
OFFLINE_SYNC_INTERVAL_MS: int = int(os.getenv("PESA_SYNC_INTERVAL_MS", "300000"))


# ══════════════════════════════════════════════════════════════════════════════
# LOGGING (siempre en APP_DATA_DIR, nunca junto al binario)
# ══════════════════════════════════════════════════════════════════════════════
LOG_DIR: Path = APP_DATA_DIR
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE  = APP_DATA_DIR / "pesa.log"
LOG_LEVEL = os.getenv("PESA_LOG_LEVEL", "INFO")


# ══════════════════════════════════════════════════════════════════════════════
# FOLIOS
# ══════════════════════════════════════════════════════════════════════════════
FOLIO_TIPOS: dict[str, str] = {
    "OS":    "Orden de Servicio",
    "RMA":   "Remisión",
    "RE":    "Revisión / Revisión Externa",
    "OSOB":  "Formato de Inspección y Revisión de Básculas (Observaciones)",
    "OSOCC": "Formato de Diagnóstico y Revisión de Celda de Carga (Observaciones Celda)",
    "OSOI":  "Formato de Revisión de Indicador(es) (OSOI)",
    "OSOCS": "Formato de Revisión de Caja Sumadora(s) (OSOCS)",
    "LP":    "Levantamiento de Proyecto",
    "LV":    "Levantamiento Metrológico y Logística de Pesas",
}


# ══════════════════════════════════════════════════════════════════════════════
# INTERFAZ DE USUARIO
# ══════════════════════════════════════════════════════════════════════════════
WINDOW_MIN_WIDTH  = 860
WINDOW_MIN_HEIGHT = 620
WINDOW_TITLE      = f"{APP_NAME}  —  v{APP_VERSION}"


# ══════════════════════════════════════════════════════════════════════════════
# TABLAS DE PRUEBAS METROLÓGICAS (número de filas por defecto)
# ══════════════════════════════════════════════════════════════════════════════
DEFAULT_REPETIBILIDAD_ROWS  = 3
DEFAULT_EXCENTRICIDAD_ROWS  = 6
DEFAULT_EXACTITUD_ROWS      = 10


# ══════════════════════════════════════════════════════════════════════════════
# ESTADOS DE OS
# ══════════════════════════════════════════════════════════════════════════════
ESTADO_PROCESO   = "PROCESO"
ESTADO_CANCELADA = "CANCELADA"
ESTADO_ESCANEADA = "ESCANEADA"

ESTADOS_OS: dict[str, str] = {
    ESTADO_PROCESO:   "En Proceso",
    ESTADO_CANCELADA: "Cancelada",
    ESTADO_ESCANEADA: "Escaneada / Terminada",
}
