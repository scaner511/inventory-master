"""Configuración de la IA de Recepción Inteligente.

La configuración (habilitado, proveedor, token y modelo) la define el Super
Admin por cliente y vive en la tabla ``tenants`` de la base de plataforma. Estos
endpoints exponen SOLO la config del cliente del usuario autenticado:

- ``GET /api/ai/config``  -> {enabled, provider, token, model} para que el
  navegador llame al proveedor (Puter o Gemini) con el token del cliente.
- ``GET /api/ai/models``  -> lista de modelos sugeridos (con marca de si son
  gratuitos) para poblar el selector del Super Admin.

Proveedores soportados:
- ``puter``  : token personal de puter.com (llegada REST a api.puter.com).
- ``gemini`` : API key de Google AI Studio (generativelanguage.googleapis.com).
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models import Tenant, User
from app.schemas import AiConfigOut, AiModelOut

router = APIRouter(prefix="/api/ai", tags=["ai"])

# Catálogo curado de modelos con visión (leen imágenes) para OCR/documentos.
# El campo ``id`` es el valor EXACTO que se envía a Puter (puterId) o a Gemini.
# ``free=True`` = variante sin costo (sufijo :free de Puter/OpenRouter).
CURATED_MODELS: list[tuple[str, str, str, bool]] = [
    # --- GRATIS (Puter) ---
    ("openrouter:google/gemma-4-31b-it:free", "Gemma 4 31B — GRATIS (Puter/OpenRouter)", "puter", True),
    ("openrouter:google/gemma-4-26b-a4b-it:free", "Gemma 4 26B A4B — GRATIS (Puter/OpenRouter)", "puter", True),
    ("openrouter:nvidia/nemotron-3.5-super-vl:free", "Nemotron 3.5 Super VL — GRATIS (Puter/OpenRouter)", "puter", True),
    ("openrouter:thinkingmachines/inkling:free", "Inkling — GRATIS (Puter/OpenRouter)", "puter", True),
    ("openrouter:thinkingmachines/inkling-small:free", "Inkling Small — GRATIS (Puter/OpenRouter)", "puter", True),
    ("openrouter:minimax/minimax-m3.1-flash:free", "MiniMax M3.1 Flash — GRATIS (Puter/OpenRouter)", "puter", True),
    # --- Puter (de pago, buena calidad) ---
    ("google:google/gemini-3.8-flash", "Gemini 3.8 Flash (Puter)", "puter", False),
    ("google:google/gemini-2.5-flash", "Gemini 2.5 Flash (Puter)", "puter", False),
    ("azure:openai/gpt-5.4-nano", "GPT-5.4 Nano (Puter)", "puter", False),
    ("azure:openai/gpt-4o-mini", "GPT-4o mini (Puter)", "puter", False),
    ("anthropic:anthropic/claude-haiku-4-5", "Claude Haiku 4.5 (Puter)", "puter", False),
    # --- Anthropic directo (API key de console.anthropic.com; lo usa el
    #     Asistente IA del backend, NO el navegador) ---
    ("claude-sonnet-4-5-20250929", "Claude Sonnet 4.5 (Anthropic)", "anthropic", False),
    ("claude-haiku-4-5-20251001", "Claude Haiku 4.5 (Anthropic)", "anthropic", False),
    # --- Gemini directo (API key de Google AI Studio) ---
    ("gemini-2.5-flash", "Gemini 2.5 Flash (Google)", "gemini", False),
    ("gemini-2.0-flash", "Gemini 2.0 Flash (Google)", "gemini", False),
    ("gemini-2.5-flash-lite", "Gemini 2.5 Flash Lite (Google)", "gemini", False),
]

VALID_PROVIDERS = ("puter", "gemini", "anthropic")


@router.get("/models", response_model=list[AiModelOut])
def list_ai_models(user: User = Depends(get_current_user)):
    """Catálogo de modelos sugeridos para el selector de IA (Super Admin)."""
    if user.role != "superadmin":
        raise HTTPException(status_code=403, detail="Solo el Super Admin puede ver los modelos")
    return [AiModelOut(id=m, name=n, provider=p, free=f) for m, n, p, f in CURATED_MODELS]


@router.get("/config", response_model=AiConfigOut)
def get_ai_config(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Devuelve la config de IA del cliente del usuario autenticado.

    Si el usuario es superadmin (sin tenant), devuelve el estado deshabilitado.
    """
    if user.tenant_id is None:
        return AiConfigOut(enabled=False, provider=None, token=None, model=None)
    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
    if tenant is None:
        return AiConfigOut(enabled=False, provider=None, token=None, model=None)
    provider = (tenant.ai_provider or "puter").strip().lower()
    if provider not in VALID_PROVIDERS:
        provider = "puter"
    token = (tenant.ai_api_key or "").strip() or None
    # Con Anthropic las llamadas las hace el backend (Asistente IA), así que
    # la llave no se expone al navegador.
    if provider == "anthropic":
        token = None
    return AiConfigOut(
        enabled=bool(tenant.ai_enabled) and bool(token),
        provider=provider,
        token=token,
        model=tenant.ai_model or None,
    )
