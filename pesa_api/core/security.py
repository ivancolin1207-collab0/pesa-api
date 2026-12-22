"""
pesa_api/core/security.py — JWT, hashing de contraseñas y RBAC.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext

from pesa_api.core.config import settings
from pesa_api.core.database import get_db

pwd_context = CryptContext(
    schemes=["bcrypt"],
    deprecated="auto",
    bcrypt__rounds=12,
)

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/login",
    auto_error=True,
)

SQL_CURRENT_USER = """
    SELECT id,
           usuario AS username,
           nombre_completo,
           activo,
           id AS id_tecnico,
           rol AS role,
           COALESCE((to_jsonb(cat_tecnicos)->>'acceso_dashboard_cca')::boolean, FALSE) AS acceso_dashboard_cca
    FROM cat_tecnicos
    WHERE id = $1
"""

# ── Resolución de la clave JWT ────────────────────────────────────────────────
# Fuente única de verdad: settings.JWT_SECRET (que lee PESA_JWT_SECRET del entorno).
# El fallback hardcoded es IDÉNTICO al de config.py para evitar discrepancias
# cuando Render no tiene PESA_JWT_SECRET configurado en Environment Variables.
# [FIX-401] Esta era la causa raíz del bucle 401: dos fallbacks distintos entre
#            config.py y security.py firmaban/validaban con claves diferentes.
SECRET_KEY = (os.getenv("PESA_JWT_SECRET") or settings.JWT_SECRET or "CAMBIAR-EN-PRODUCCION-secret-pesa-2026").strip()
_SECRET = SECRET_KEY
_ALGO   = settings.JWT_ALGORITHM
# Access token: 365 días (525,600 min) para que las tablets de campo nunca caduquen offline
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 365
DESKTOP_TOKEN_EXPIRE_DAYS = max(30, int(os.environ.get("PESA_DESKTOP_TOKEN_DAYS", "30")))
SLIDING_RENEW_THRESHOLD_DAYS = 7
_ACCESS_MINUTES = max(
    int(os.environ.get("PESA_JWT_EXPIRE_MINUTES", ACCESS_TOKEN_EXPIRE_MINUTES)),
    ACCESS_TOKEN_EXPIRE_MINUTES,
)
# Refresh token: 365 días
_REFRESH_DAYS = max(
    int(os.environ.get("PESA_REFRESH_EXPIRE_DAYS", 365)),
    365,
)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    delta = expires_delta if expires_delta is not None else timedelta(minutes=int(_ACCESS_MINUTES))
    expire = datetime.now(timezone.utc) + delta
    to_encode.update({"exp": expire, "type": "access"})
    return jwt.encode(to_encode, _SECRET, algorithm=_ALGO)


def create_refresh_token(user_id: int) -> str:
    expire = datetime.now(timezone.utc) + timedelta(days=int(_REFRESH_DAYS))
    payload = {
        "sub": str(user_id),
        "exp": expire,
        "type": "refresh",
    }
    return jwt.encode(payload, _SECRET, algorithm=_ALGO)


def decode_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(token, _SECRET, algorithms=[_ALGO])
        return payload
    except JWTError:
        return None


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db=Depends(get_db),
) -> dict:
    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token inválido o expirado",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token)
        if not payload or payload.get("type") != "access":
            raise credentials_exc
        user_id = int(payload.get("sub", 0))
        if not user_id:
            raise credentials_exc
        # role puede estar vacío en tokens legacy — se resuelve desde la BD más abajo
        role_from_token = payload.get("role", "")
    except Exception:
        raise credentials_exc

    row = await db.fetchrow(SQL_CURRENT_USER, user_id)

    if row is None:
        raise credentials_exc
    if not row["activo"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Usuario inactivo",
        )

    # Prioridad: rol de BD (siempre actualizado) > rol del token
    db_role = str(row["role"] or "").strip()
    effective_role = db_role if db_role else (str(role_from_token).strip() or "tecnico")

    row_d = dict(row)
    return {
        "id": row_d["id"],
        "username": row_d["username"],
        "nombre_completo": row_d["nombre_completo"],
        # [FIX-SYNC] Alias 'nombre' para compatibilidad con sync_pull y otros routers
        # que acceden a current_user.get('nombre'). Ambas claves apuntan al mismo valor.
        "nombre": row_d["nombre_completo"],
        "role": effective_role,
        "id_tecnico": row_d["id_tecnico"],
        "acceso_dashboard_cca": bool(row_d.get("acceso_dashboard_cca", False)),
    }


# ---------------------------------------------------------------------------
# Normalización robusta de roles — maneja tildes, mayúsculas y espacios
# ---------------------------------------------------------------------------
import unicodedata as _ud

def _normalizar_rol(rol: str) -> str:
    """Convierte rol a forma canónica: sin tildes, lowercase, sin espacios."""
    if not rol:
        return ""
    s = _ud.normalize('NFKD', str(rol)).encode('ASCII', 'ignore').decode('utf-8')
    return s.lower().strip().replace(" ", "_").replace("-", "_")


# Roles que son equivalentes a 'tecnico' para efectos de autorización
_TECNICO_ROLES = frozenset({
    "tecnico", "tecnico_campo", "tecnico_externo", "tecnico_de_campo",
    "servicio", "operativo", "calibrador", "inspector",
    "tecnico_calibrador", "tecnico_inspector",
})

# Mapa de roles normalizados con tildes → canónico
_ROL_MAP = {
    "tecnico":            "tecnico",
    "tecnico_campo":      "tecnico",
    "tecnico_de_campo":   "tecnico",
    "servicio":           "tecnico",
    "operativo":          "tecnico",
    "calibrador":         "tecnico",
    "inspector":          "tecnico",
    "tecnico_calibrador": "tecnico",
    "tecnico_inspector":  "tecnico",
    "admin":              "admin",
    "administrador":      "admin",
    "superadmin":         "admin",
    "jefe":               "admin",
    "gerente":            "admin",
    "gerencia":           "admin",
    "direccion":          "admin",
    "logistica":          "logistica",
    "recepcion":          "recepcion",
    "recepcionista":      "recepcion",
    "facturacion":        "recepcion",
}


_ADMIN_ROLES = frozenset({
    "admin", "administrador", "superadmin", "jefe", "gerente", "gerencia", "direccion",
})

_RECEPCION_ROLES = frozenset({
    "recepcion", "recepcionista", "facturacion",
})


def es_admin(rol_o_user: Any) -> bool:
    """
    Helper único RBAC: acepta string de rol o dict de usuario (incluyendo lista multi-rol `roles`).
    Retorna True insensiblemente a mayúsculas/acentos para:
    {'admin', 'administrador', 'superadmin', 'jefe', 'gerente', 'gerencia', 'direccion'}.
    """
    if not rol_o_user:
        return False

    def _is_admin_str(val: Any) -> bool:
        rol = _normalizar_rol(str(val or ""))
        if not rol:
            return False
        rol_canon = _ROL_MAP.get(rol, rol)
        return rol in _ADMIN_ROLES or rol_canon in _ADMIN_ROLES or "admin" in rol

    if isinstance(rol_o_user, dict):
        username = str(rol_o_user.get("username") or rol_o_user.get("usuario") or "").strip().lower()
        if username in _USUARIOS_VISIBILIDAD_GLOBAL:
            return True
        if _is_admin_str(rol_o_user.get("role") or rol_o_user.get("rol") or ""):
            return True
        roles_raw = rol_o_user.get("roles")
        if isinstance(roles_raw, str) and roles_raw.strip():
            try:
                import json as _json
                parsed = _json.loads(roles_raw)
                if isinstance(parsed, list):
                    roles_raw = parsed
                else:
                    roles_raw = [roles_raw]
            except Exception:
                roles_raw = [r.strip() for r in roles_raw.split(",") if r.strip()]
        if isinstance(roles_raw, (list, tuple, set)):
            return any(_is_admin_str(r) for r in roles_raw)
        return False

    return _is_admin_str(rol_o_user)


def es_rol_admin(user: Optional[dict]) -> bool:
    """Alias retrocompatible sobre es_admin(user)."""
    return es_admin(user)


def es_recepcion(rol_o_user: Any) -> bool:
    """
    Helper único RBAC: acepta string de rol o dict de usuario (incluyendo multi-rol `roles`).
    Retorna True para {'recepcion', 'recepción', 'recepcionista', 'facturacion', 'facturación'}.
    """
    if not rol_o_user:
        return False

    def _is_rec_str(val: Any) -> bool:
        rol = _normalizar_rol(str(val or ""))
        if not rol:
            return False
        rol_canon = _ROL_MAP.get(rol, rol)
        return rol in _RECEPCION_ROLES or rol_canon == "recepcion" or "recepcion" in rol or "facturacion" in rol

    if isinstance(rol_o_user, dict):
        if _is_rec_str(rol_o_user.get("role") or rol_o_user.get("rol") or ""):
            return True
        roles_raw = rol_o_user.get("roles")
        if isinstance(roles_raw, str) and roles_raw.strip():
            try:
                import json as _json
                parsed = _json.loads(roles_raw)
                roles_raw = parsed if isinstance(parsed, list) else [roles_raw]
            except Exception:
                roles_raw = [r.strip() for r in roles_raw.split(",") if r.strip()]
        if isinstance(roles_raw, (list, tuple, set)):
            return any(_is_rec_str(r) for r in roles_raw)
        return False

    return _is_rec_str(rol_o_user)


_LOGISTICA_ROLES = frozenset({
    "logistica", "logístico", "jefe_logistica", "coordinacion_logistica",
})


def es_logistica(rol_o_user: Any) -> bool:
    """Retorna True si el rol o dict corresponde a Logística."""
    def _is_log_str(val: Any) -> bool:
        rol = _normalizar_rol(str(val or ""))
        if not rol:
            return False
        return rol in _LOGISTICA_ROLES or "logist" in rol

    if isinstance(rol_o_user, dict):
        return _is_log_str(rol_o_user.get("role") or rol_o_user.get("rol") or "")
    return _is_log_str(rol_o_user)


def puede_ver_control_recepcion(rol_o_user: Any) -> bool:
    """Únicamente ADMIN y RECEPCION pueden consultar y operar Control de Recepción."""
    return es_admin(rol_o_user) or es_recepcion(rol_o_user)


def puede_descargar_recepcion(rol_o_user: Any) -> bool:
    """ADMIN, RECEPCION y LOGISTICA pueden descargar PDFs y lotes ZIP desde Recepción."""
    return es_admin(rol_o_user) or es_recepcion(rol_o_user) or es_logistica(rol_o_user)


def puede_revisar_informe(rol_o_user: Any) -> bool:
    """Únicamente ADMIN, LOGISTICA y RECEPCION pueden revisar y firmar Informes de Ajuste."""
    return es_admin(rol_o_user) or es_logistica(rol_o_user) or es_recepcion(rol_o_user)


def puede_acceder_kpi_global(rol_o_user: Any) -> bool:
    """Únicamente ADMIN, LOGISTICA y RECEPCION tienen acceso al módulo KPI Global."""
    return es_admin(rol_o_user) or es_logistica(rol_o_user) or es_recepcion(rol_o_user)


def puede_acceder_dashboard_cca(current_user: Any) -> bool:
    """Únicamente ADMIN o Alan Guevara (`acceso_dashboard_cca`) pueden acceder a Dashboard CCA."""
    try:
        from services.dashboard_cca_service import puede_acceder_dashboard_cca as _svc_cca
        return _svc_cca(current_user)
    except Exception:
        if es_admin(current_user):
            return True
        if isinstance(current_user, dict):
            if bool(current_user.get("acceso_dashboard_cca")) or bool(current_user.get("tiene_acceso_dashboard_cca")):
                return True
            nom = _normalizar_rol(str(current_user.get("nombre_completo") or current_user.get("nombre") or ""))
            usr = _normalizar_rol(str(current_user.get("username") or current_user.get("usuario") or "")).replace("_", "")
            return ("alan" in nom and "guevara" in nom) or usr in ("daikki19", "alan.guevara", "alanguevara")
        return False


async def require_dashboard_cca(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite únicamente ADMIN o Alan Guevara; HTTP 403 para el resto."""
    if not puede_acceder_dashboard_cca(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Dashboard CCA es exclusivo para Administrador y Alan Guevara.",
        )
    return current_user


def puede_acceder_dashboard_vendedores(current_user: Any) -> bool:
    """Permite ADMIN, RECEPCION, LOGISTICA o vendedores solicitantes oficiales."""
    try:
        from services.dashboard_vendedores_service import puede_acceder_dashboard_vendedores as _svc_vend
        return _svc_vend(current_user)
    except Exception:
        return es_admin(current_user) or es_recepcion(current_user) or es_logistica(current_user)


async def require_dashboard_vendedores(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite ADMIN, RECEPCION, LOGISTICA o vendedores oficiales; HTTP 403 otros."""
    if not puede_acceder_dashboard_vendedores(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Dashboard Vendedores es exclusivo para Administración, Ventas, Recepción y Logística.",
        )
    return current_user


async def require_kpi_global(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite únicamente ADMIN, LOGISTICA y RECEPCION; 403 para otros roles."""
    if not puede_acceder_kpi_global(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: KPI Global es exclusivo para Administrador, Logística y Recepción.",
        )
    return current_user


async def require_revisor_informe(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite únicamente ADMIN, LOGISTICA y RECEPCION."""
    if not puede_revisar_informe(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Logística o Recepción pueden revisar y firmar informes.",
        )
    return current_user


async def require_control_recepcion(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite únicamente ADMIN y RECEPCION; 403 Forbidden para técnicos."""
    if not puede_ver_control_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Control de Recepción es exclusivo para Administrador y Recepción.",
        )
    return current_user


async def require_descarga_recepcion(current_user: dict = Depends(get_current_user)) -> dict:
    """Dependencia FastAPI: permite ADMIN, RECEPCION y LOGISTICA descargar PDFs/ZIP en Recepción."""
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Administrador, Recepción o Logística pueden descargar documentos.",
        )
    return current_user


def require_roles(*roles: str):
    async def role_checker(current_user: dict = Depends(get_current_user)) -> dict:
        raw_role  = str(current_user.get("role", ""))
        user_role = _normalizar_rol(raw_role)
        # Mapear al rol canónico si existe
        user_role_canon = _ROL_MAP.get(user_role, user_role)

        allowed      = {_normalizar_rol(r) for r in roles}
        allowed_also = {_ROL_MAP.get(r, r) for r in allowed}

        # 1. Rol exacto (normalizado)
        if user_role in allowed or user_role_canon in allowed_also:
            return current_user

        # 2. Admin siempre puede
        if es_admin(current_user):
            return current_user

        # 3. Cualquier variante de técnico es válida cuando se acepta tecnico/servicio
        if user_role in _TECNICO_ROLES and (
            allowed & (_TECNICO_ROLES | {"tecnico", "servicio", "tecnico_campo", "operativo"})
        ):
            return current_user

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Acceso denegado. Se requiere uno de los siguientes roles: {list(roles)}",
        )

    return role_checker


# ---------------------------------------------------------------------------
# Privilegios mínimos por orden de servicio (v3.1.20+78)
# ---------------------------------------------------------------------------
# Roles con visibilidad GLOBAL de la papelería (consulta de todas las OS).
# Cualquier otro rol (técnicos) solo accede a las OS con su propio id_tecnico.
_ROLES_VISIBILIDAD_GLOBAL = frozenset({
    "admin", "administrador", "superadmin", "jefe", "gerente", "gerencia",
    "direccion", "logistica", "recepcion",
})
_USUARIOS_VISIBILIDAD_GLOBAL = frozenset({"ivancolin1207"})

oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl="/auth/login",
    auto_error=False,
)


async def get_optional_user(
    token: Optional[str] = Depends(oauth2_scheme_optional),
    db=Depends(get_db),
) -> Optional[dict]:
    """Usuario autenticado si se envía un Bearer válido; None en caso contrario.

    Solo para endpoints de lectura que el ERP de escritorio consume sin token
    (descarga de PDF). Con token de técnico se aplica el filtro de propietario.
    """
    if not token:
        return None
    try:
        return await get_current_user(token=token, db=db)
    except HTTPException:
        return None


def tiene_visibilidad_global(user: Optional[dict]) -> bool:
    """True para Administrador / Logística / Recepción (y la cuenta ivancolin1207)."""
    if not user:
        return False
    username = str(user.get("username") or "").strip().lower()
    if username in _USUARIOS_VISIBILIDAD_GLOBAL:
        return True
    rol = _normalizar_rol(str(user.get("role") or ""))
    rol_canon = _ROL_MAP.get(rol, rol)
    return rol_canon in _ROLES_VISIBILIDAD_GLOBAL or "admin" in rol_canon


def id_tecnico_de(user: Optional[dict]) -> Optional[int]:
    if not user:
        return None
    try:
        val = int(user.get("id_tecnico") or user.get("id") or 0)
    except (TypeError, ValueError):
        return None
    return val or None


def verificar_acceso_os(
    user: Optional[dict],
    id_tecnico_os,
    tecnico_recaba_firma_id=None,
) -> None:
    """
    Falla cerrado (403) si un técnico intenta operar una OS que no le corresponde.
    Permite acceso al técnico responsable original (`id_tecnico_os`) y al técnico
    asignado para recabar la firma del cliente (`tecnico_recaba_firma_id`).
    """
    if tiene_visibilidad_global(user):
        return
    mi_id = id_tecnico_de(user)
    try:
        dueno = int(id_tecnico_os) if id_tecnico_os is not None else None
    except (TypeError, ValueError):
        dueno = None
    try:
        recaba_id = int(tecnico_recaba_firma_id) if tecnico_recaba_firma_id is not None else None
    except (TypeError, ValueError):
        recaba_id = None
    if mi_id is None or (dueno != mi_id and (recaba_id is None or recaba_id != mi_id)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Esta orden de servicio no está asignada a tu usuario",
        )

