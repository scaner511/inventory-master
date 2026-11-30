"""Asistente IA del sistema (Claude / Anthropic).

Chat interno que responde con datos reales del cliente usando *tool use*:
el modelo decide qué consultar (ventas, inventario, prospectos, citas) y el
backend ejecuta las consultas con la sesión del tenant, devolviendo el
resultado al modelo para que redacte la respuesta.

La configuración vive en ``tenants`` (la misma de la Recepción Inteligente):
``ai_enabled`` + ``ai_provider='anthropic'`` + ``ai_api_key`` + ``ai_model``
(opcional). La llave NUNCA sale del servidor: a diferencia de puter/gemini,
las llamadas a Anthropic se hacen aquí, por lo que no se expone en
``/api/ai/config``.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user, get_or_create_settings, get_tenant_db, require_admin
from app.models import Appointment, CalculatorLink, Product, Prospect, Tenant, User
from app.routers import reports as reports_router

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-4-5-20250929"
MAX_TOOL_ROUNDS = 6
MAX_HISTORY = 20

TOOLS = [
    {
        "name": "get_sales_report",
        "description": (
            "Reporte de ventas por vendedor/sección del cliente. Úsalo para "
            "preguntas sobre ventas, comisiones, vendedores, presentaciones, "
            "prospectos captados y clientes cerrados."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "period": {
                    "type": "string",
                    "enum": ["day", "week", "month", "year"],
                    "description": "day=diario, week=semanal, month=mensual, year=anual",
                },
                "on_date": {
                    "type": "string",
                    "description": "Fecha ancla AAAA-MM-DD (opcional, por defecto hoy)",
                },
                "commission_pct": {
                    "type": "number",
                    "description": "Porcentaje de comisión a aplicar (0-100, por defecto 10)",
                },
            },
            "required": ["period"],
        },
    },
    {
        "name": "get_inventory_summary",
        "description": (
            "Resumen del inventario: total de productos, productos con stock "
            "bajo o agotado, y los de menor stock."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "search_prospects",
        "description": (
            "Busca prospectos por nombre o teléfono. Devuelve los más "
            "parecidos con su etapa comercial."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Nombre o teléfono a buscar"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_appointments",
        "description": (
            "Lista las próximas citas del calendario (programadas o "
            "confirmadas) en los próximos N días."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "Días hacia adelante a consultar (1-60, por defecto 7)",
                },
            },
        },
    },
    {
        "name": "create_prospect",
        "description": (
            "Crea un nuevo prospecto en el CRM. SOLO úsalo después de que el "
            "usuario haya confirmado explícitamente los datos."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "full_name": {"type": "string", "description": "Nombre completo"},
                "phone": {"type": "string", "description": "Teléfono (opcional)"},
                "occupation": {"type": "string", "description": "Ocupación (opcional)"},
                "notes": {"type": "string", "description": "Notas (opcional)"},
            },
            "required": ["full_name"],
        },
    },
]

SYSTEM_PROMPT = """Eres el asistente interno de "Inventory Master OS", un sistema de \
gestión comercial con inventario, calculadora de financiamiento, CRM de \
prospectos, citas y reportes de ventas por vendedor.

Reglas:
- Responde siempre en español, de forma clara y breve.
- Para CUALQUIER dato del negocio (ventas, inventario, prospectos, citas, \
comisiones) DEBES usar las herramientas disponibles. Nunca inventes cifras.
- Si el usuario pide algo que requiere una acción (crear prospecto, etc.), \
primero confirma los datos con él; solo ejecuta la herramienta cuando haya \
confirmación explícita.
- Los montos están en la moneda configurada del cliente; las ventas del \
reporte ya vienen sin ITBIS para comisión.
- Si no sabes algo o la herramienta falla, dilo honestamente."""


ASSISTANT_PROVIDERS = ("anthropic", "openai", "gemini")
DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-4-5-20250929",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-3.8-flash",
}

# Modelos Gemini 2.x retirados para usuarios nuevos (error 404 de la API).
# Se redirigen al default actual para no romper configs guardadas.
_DEPRECATED_GEMINI_PREFIXES = ("gemini-2.",)


def _tenant_ai(tdb: Session, db: Session, tenant_id: int) -> tuple[str | None, str, str, str]:
    """Devuelve (provider, api_key, model, company_name) si el asistente está activo.

    Prioridad: la config del admin del cliente en Ajustes (settings.assistant_*).
    Compatibilidad: los campos legacy anthropic_* y la config del Super Admin
    (tenants.ai_* con provider 'anthropic').
    """
    company = ""
    provider = ""
    key = ""
    model = ""
    try:
        st = get_or_create_settings(tdb, tenant_id)
        company = (st.company_name or "").strip()
        provider = (st.assistant_provider or "").strip().lower()
        key = (st.assistant_api_key or "").strip()
        model = (st.assistant_model or "").strip()
        # Legacy: config Anthropic anterior a los campos genéricos.
        if not key and provider in ("", "anthropic"):
            key = (st.anthropic_api_key or "").strip()
            model = model or (st.anthropic_model or "").strip()
            provider = provider or ("anthropic" if key else "")
    except Exception:
        pass
    if not key:
        tenant = db.get(Tenant, tenant_id)
        if tenant is not None and tenant.ai_enabled and (tenant.ai_provider or "").strip().lower() == "anthropic":
            key = (tenant.ai_api_key or "").strip()
            provider = "anthropic"
            model = model or (tenant.ai_model or "").strip()
            company = company or (tenant.name or "")
    if not key or provider not in ASSISTANT_PROVIDERS:
        return None, "", "", company
    model = model or DEFAULT_MODELS[provider]
    if provider == "gemini" and model.startswith(_DEPRECATED_GEMINI_PREFIXES):
        model = DEFAULT_MODELS["gemini"]
    return provider, key, model, company


def _anthropic_call(api_key: str, model: str, system: str, messages: list, tools: list) -> dict:
    """Una llamada a la API de mensajes de Anthropic."""
    payload = {
        "model": model,
        "max_tokens": 1024,
        "system": system,
        "tools": tools,
        "messages": messages,
    }
    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise HTTPException(status_code=502, detail=f"Error de Anthropic ({exc.code}): {detail}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"No se pudo contactar a Anthropic: {exc}")


def _post_json(url: str, headers: dict, payload: dict, provider_label: str) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise HTTPException(status_code=502, detail=f"Error de {provider_label} ({exc.code}): {detail}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"No se pudo contactar a {provider_label}: {exc}")


def _openai_call(api_key: str, model: str, system: str, messages: list, tools: list) -> dict:
    """Chat Completions de OpenAI con function calling."""
    oai_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in tools
    ]
    payload = {
        "model": model,
        "max_completion_tokens": 1024,
        "messages": [{"role": "system", "content": system}, *messages],
        "tools": oai_tools,
        "tool_choice": "auto",
    }
    data = _post_json(
        "https://api.openai.com/v1/chat/completions",
        {"authorization": f"Bearer {api_key}"},
        payload,
        "OpenAI",
    )
    return (data.get("choices") or [{}])[0].get("message") or {}


def _gemini_call(api_key: str, model: str, system: str, contents: list) -> dict:
    """generateContent de Gemini con function calling."""
    declarations = [
        {
            "name": t["name"],
            "description": t["description"],
            "parameters": _gemini_schema(t["input_schema"]),
        }
        for t in TOOLS
    ]
    payload = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
        "tools": [{"function_declarations": declarations}],
        "generationConfig": {"maxOutputTokens": 1024},
    }
    return _gemini_generate(api_key, model, payload)


def _gemini_generate(api_key: str, model: str, payload: dict) -> dict:
    """Llama a Gemini pasando la key como query param (formato oficial).

    Reintenta errores transitorios (429/503 por saturación) y, si el modelo
    configurado es el default, prueba un modelo de respaldo antes de fallar.
    """
    models = [model]
    if model == DEFAULT_MODELS["gemini"]:
        models.append("gemini-3.1-flash-lite")
    last_detail = ""
    for m in models:
        safe_model = urllib.parse.quote(m, safe="")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{safe_model}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
        )
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"content-type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                last_detail = f"Error de Gemini ({exc.code}): {detail}"
                if exc.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                break
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"No se pudo contactar a Gemini: {exc}")
    raise HTTPException(status_code=502, detail=last_detail or "Error de Gemini")


def _gemini_schema(schema: dict) -> dict:
    """Adapta un JSON Schema a OpenAPI schema (subset que acepta Gemini)."""
    out = {"type": schema.get("type", "object")}
    if "description" in schema:
        out["description"] = schema["description"]
    props = schema.get("properties") or {}
    if props:
        out["properties"] = {k: _gemini_schema(v) for k, v in props.items()}
    if schema.get("required"):
        out["required"] = schema["required"]
    if schema.get("enum"):
        out["enum"] = schema["enum"]
    return out


# ------------------------------- herramientas -------------------------------


def _tool_get_sales_report(tdb: Session, tenant_id: int, args: dict, viewer_id: int, viewer_role: str) -> dict:
    period = args.get("period") or "month"
    commission = args.get("commission_pct")
    try:
        commission = float(commission) if commission is not None else 10.0
    except (TypeError, ValueError):
        commission = 10.0
    data = reports_router._build_sales_report(
        tdb, tenant_id, period, args.get("on_date"), commission,
        viewer_id=viewer_id, viewer_role=viewer_role,
    )
    # Recorta las listas de detalle para no inflar el contexto.
    for s in data.get("sellers", []):
        for key in ("closed_list", "captured_list", "presentation_list", "sales_list"):
            if isinstance(s.get(key), list):
                s[key] = s[key][:10]
    return data


def _tool_inventory_summary(tdb: Session, tenant_id: int, settings) -> dict:
    products = tdb.query(Product).filter(Product.tenant_id == tenant_id).all()
    threshold = int(settings.low_stock_threshold or 5) if settings else 5
    low = [p for p in products if 0 < p.stock <= threshold]
    out = [p for p in products if p.stock <= 0]
    low.sort(key=lambda p: p.stock)
    return {
        "total_products": len(products),
        "low_stock_threshold": threshold,
        "out_of_stock_count": len(out),
        "low_stock_count": len(low),
        "low_stock": [
            {"code": p.code, "name": p.name, "stock": p.stock} for p in low[:15]
        ],
    }


def _tool_search_prospects(tdb: Session, tenant_id: int, args: dict) -> list:
    q = (args.get("query") or "").strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    rows = (
        tdb.query(Prospect)
        .filter(
            Prospect.tenant_id == tenant_id,
            (Prospect.full_name.ilike(like)) | (Prospect.phone.ilike(like)),
        )
        .order_by(Prospect.created_at.desc())
        .limit(10)
        .all()
    )
    return [
        {
            "id": p.id,
            "name": p.full_name,
            "phone": p.phone,
            "stage": p.stage_slug,
            "status": p.status,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in rows
    ]


def _tool_list_appointments(tdb: Session, tenant_id: int, args: dict) -> list:
    try:
        days = max(1, min(60, int(args.get("days") or 7)))
    except (TypeError, ValueError):
        days = 7
    now = datetime.utcnow()
    rows = (
        tdb.query(Appointment, Prospect.full_name)
        .join(Prospect, Appointment.prospect_id == Prospect.id)
        .filter(
            Appointment.tenant_id == tenant_id,
            Appointment.start_at >= now,
            Appointment.start_at <= now + timedelta(days=days),
            Appointment.status.in_(["programada", "confirmada", "en_proceso"]),
        )
        .order_by(Appointment.start_at)
        .limit(30)
        .all()
    )
    return [
        {
            "id": a.id,
            "prospect": name,
            "start_at": a.start_at.isoformat() if a.start_at else None,
            "status": a.status,
            "phone": a.phone,
            "address": a.address,
        }
        for a, name in rows
    ]


def _tool_create_prospect(tdb: Session, tenant_id: int, args: dict, user: User) -> dict:
    name = (args.get("full_name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="full_name es obligatorio")
    p = Prospect(
        tenant_id=tenant_id,
        full_name=name[:200],
        phone=(args.get("phone") or "").strip()[:40] or None,
        occupation=(args.get("occupation") or "").strip()[:120] or None,
        notes=(args.get("notes") or "").strip()[:500] or None,
        status="nuevo",
        commercial_status="nuevo",
        stage_slug="nuevo",
        owner_id=user.id,
        created_by=user.id,
    )
    tdb.add(p)
    tdb.commit()
    tdb.refresh(p)
    return {"ok": True, "id": p.id, "name": p.full_name}


def _run_tool(tdb: Session, tenant_id: int, name: str, args: dict, user: User) -> str:
    try:
        if name == "get_sales_report":
            result = _tool_get_sales_report(tdb, tenant_id, args or {}, user.id, user.role)
        elif name == "get_inventory_summary":
            settings = get_or_create_settings(tdb, tenant_id)
            result = _tool_inventory_summary(tdb, tenant_id, settings)
        elif name == "search_prospects":
            result = _tool_search_prospects(tdb, tenant_id, args or {})
        elif name == "list_appointments":
            result = _tool_list_appointments(tdb, tenant_id, args or {})
        elif name == "create_prospect":
            result = _tool_create_prospect(tdb, tenant_id, args or {}, user)
        else:
            result = {"error": f"Herramienta desconocida: {name}"}
        return json.dumps(result, ensure_ascii=False, default=str)[:12000]
    except HTTPException:
        raise
    except Exception as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)


# -------------------------------- endpoints ---------------------------------


class AssistantMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class AssistantChatIn(BaseModel):
    messages: list[AssistantMessage] = Field(min_length=1, max_length=40)


def _chat_anthropic(api_key: str, model: str, system: str, messages: list,
                    tdb: Session, tenant_id: int, user: User) -> str:
    msgs = list(messages)
    for _ in range(MAX_TOOL_ROUNDS):
        resp = _anthropic_call(api_key, model, system, msgs, TOOLS)
        content = resp.get("content") or []
        if resp.get("stop_reason") != "tool_use":
            text = "".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
            return text or "(sin respuesta)"
        msgs.append({"role": "assistant", "content": content})
        tool_results = []
        for block in content:
            if block.get("type") != "tool_use":
                continue
            output = _run_tool(tdb, tenant_id, block.get("name", ""),
                               block.get("input") or {}, user)
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.get("id"),
                "content": output,
            })
        msgs.append({"role": "user", "content": tool_results})
    raise HTTPException(status_code=502, detail="El asistente excedió el máximo de pasos")


def _chat_openai(api_key: str, model: str, system: str, messages: list,
                 tdb: Session, tenant_id: int, user: User) -> str:
    msgs = [{"role": "system", "content": system}, *messages]
    for _ in range(MAX_TOOL_ROUNDS):
        # _openai_call antepone el system; msgs[0] ya es ese system message.
        msg = _openai_call(api_key, model, system, msgs[1:], TOOLS)
        tool_calls = msg.get("tool_calls") or []
        msgs.append(msg)
        if not tool_calls:
            return (msg.get("content") or "").strip() or "(sin respuesta)"
        for tc in tool_calls:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            output = _run_tool(tdb, tenant_id, fn.get("name", ""), args, user)
            msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": output})
    raise HTTPException(status_code=502, detail="El asistente excedió el máximo de pasos")


def _gemini_contents(messages: list) -> list:
    """Historial -> contents de Gemini (role user/model, parts de texto).

    Fusiona turnos consecutivos del mismo rol porque Gemini exige
    alternancia estricta.
    """
    contents = []
    for m in messages:
        role = "user" if m["role"] == "user" else "model"
        part = {"text": m["content"]}
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].append(part)
        else:
            contents.append({"role": role, "parts": [part]})
    # Gemini exige que el primer turno sea 'user'.
    if contents and contents[0]["role"] != "user":
        contents.insert(0, {"role": "user", "parts": [{"text": "Hola"}]})
    return contents


def _chat_gemini(api_key: str, model: str, system: str, messages: list,
                 tdb: Session, tenant_id: int, user: User) -> str:
    contents = _gemini_contents(messages)
    for _ in range(MAX_TOOL_ROUNDS):
        resp = _gemini_call(api_key, model, system, contents)
        cand = (resp.get("candidates") or [{}])[0]
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        fcalls = [p["functionCall"] for p in parts if p.get("functionCall")]
        if not fcalls:
            text = "".join(p.get("text", "") for p in parts).strip()
            return text or "(sin respuesta)"
        contents.append(content)
        fr_parts = []
        for fc in fcalls:
            output = _run_tool(
                tdb, tenant_id, fc.get("name", ""), fc.get("args") or {}, user
            )
            try:
                parsed = json.loads(output)
            except (TypeError, ValueError):
                parsed = {"result": output}
            fr_parts.append({
                "functionResponse": {
                    "name": fc.get("name", ""),
                    "response": {"result": parsed},
                }
            })
        contents.append({"role": "user", "parts": fr_parts})
    raise HTTPException(status_code=502, detail="El asistente excedió el máximo de pasos")


@router.get("/status")
def assistant_status(
    db: Session = Depends(get_db),
    tdb: Session = Depends(get_tenant_db),
    user: User = Depends(get_current_user),
):
    """Indica si el asistente está disponible para el cliente del usuario."""
    if user.tenant_id is None:
        return {"enabled": False, "provider": None, "model": None}
    provider, key, model, _name = _tenant_ai(tdb, db, user.tenant_id)
    return {"enabled": bool(key), "provider": provider or None, "model": model or None}


@router.post("/chat")
def assistant_chat(
    data: AssistantChatIn,
    db: Session = Depends(get_db),
    tdb: Session = Depends(get_tenant_db),
    user: User = Depends(get_current_user),
):
    """Chat con el proveedor de IA configurado usando herramientas del tenant.

    Loop de tool-use: el modelo pide consultas/acciones, el backend las
    ejecuta con la sesión del tenant y devuelve los resultados.
    """
    if user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Sin cliente asociado")
    provider, api_key, model, company = _tenant_ai(tdb, db, user.tenant_id)
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail=(
                "El asistente IA no está configurado para este cliente. "
                "Un administrador puede agregar su API key en "
                "Ajustes → Datos de la empresa → Asistente IA."
            ),
        )

    system = SYSTEM_PROMPT
    if company:
        system += f"\n\nEl cliente de este sistema es: {company}."

    # Historial acotado; el último mensaje debe ser del usuario.
    history = [m.model_dump() for m in data.messages[-MAX_HISTORY:]]
    if history[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="El último mensaje debe ser del usuario")
    messages = [{"role": m["role"], "content": m["content"]} for m in history]

    if provider == "openai":
        reply = _chat_openai(api_key, model, system, messages, tdb, user.tenant_id, user)
    elif provider == "gemini":
        reply = _chat_gemini(api_key, model, system, messages, tdb, user.tenant_id, user)
    else:
        reply = _chat_anthropic(api_key, model, system, messages, tdb, user.tenant_id, user)
    return {"reply": reply, "model": model, "provider": provider}


# ===================== ENLACES PÚBLICOS DEL ASISTENTE =====================
#
# Misma mecánica que los enlaces de la calculadora: el admin crea un enlace
# por dispositivo, el primer equipo que lo abre queda "pending" hasta que el
# administrador lo aprueba. El chat público NO usa sesión: las herramientas
# se ejecutan con la sesión del tenant y el actor es el creador del enlace.

ASSISTANT_LINK_LIMIT = 200


class AssistantLinkCreate(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class AssistantLinkExpirationUpdate(BaseModel):
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class AssistantAccessIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    device_name: str | None = Field(default=None, max_length=200)


class AssistantPublicChatIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    messages: list[AssistantMessage] = Field(min_length=1, max_length=40)


def _assistant_link_dict(link: CalculatorLink, tenant: Tenant | None = None) -> dict:
    return {
        "id": link.id,
        "token": link.token,
        "label": link.label,
        "status": link.status,
        "device_id": link.device_id,
        "device_name": link.device_name,
        "pending_device_id": link.pending_device_id,
        "pending_device_name": link.pending_device_name,
        "pending_requested_at": link.pending_requested_at.isoformat() if link.pending_requested_at else None,
        "created_at": link.created_at.isoformat() if link.created_at else None,
        "approved_at": link.approved_at.isoformat() if link.approved_at else None,
        "last_seen_at": link.last_seen_at.isoformat() if link.last_seen_at else None,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "tenant_name": tenant.name if tenant else None,
    }


def _get_assistant_link(db: Session, user: User, link_id: int) -> CalculatorLink:
    link = db.get(CalculatorLink, link_id)
    if link is None or link.tenant_id != user.tenant_id or link.kind != "assistant":
        raise HTTPException(status_code=404, detail="Enlace no encontrado")
    return link


def _assistant_links_used(db: Session, tenant_id: int) -> int:
    return (
        db.query(CalculatorLink)
        .filter(
            CalculatorLink.tenant_id == tenant_id,
            CalculatorLink.kind == "assistant",
            CalculatorLink.status != "revoked",
        )
        .count()
    )


@router.get("/links")
def list_assistant_links(
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Lista los enlaces públicos del asistente del cliente."""
    links = (
        db.query(CalculatorLink)
        .filter(
            CalculatorLink.tenant_id == user.tenant_id,
            CalculatorLink.kind == "assistant",
        )
        .order_by(CalculatorLink.created_at.desc())
        .all()
    )
    return {
        "limit": ASSISTANT_LINK_LIMIT,
        "used": _assistant_links_used(db, user.tenant_id),
        "links": [_assistant_link_dict(l) for l in links],
    }


@router.post("/links", status_code=201)
def create_assistant_link(
    data: AssistantLinkCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Crea un enlace público del asistente (dispositivo se aprueba luego)."""
    used = _assistant_links_used(db, user.tenant_id)
    if used >= ASSISTANT_LINK_LIMIT:
        raise HTTPException(status_code=400, detail=f"Límite de {ASSISTANT_LINK_LIMIT} enlaces alcanzado")
    from app.routers.calculator import _generate_token

    link = CalculatorLink(
        tenant_id=user.tenant_id,
        token=_generate_token(db),
        label=(data.label or "").strip()[:120] or None,
        kind="assistant",
        status="available",
        created_by=user.id,
        expires_at=(
            datetime.utcnow() + timedelta(days=int(data.expires_in_days))
            if data.expires_in_days is not None
            else None
        ),
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return _assistant_link_dict(link)


@router.post("/links/{link_id}/approve")
def approve_assistant_device(
    link_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    link = _get_assistant_link(db, user, link_id)
    if not link.pending_device_id:
        raise HTTPException(status_code=400, detail="Este enlace no tiene solicitudes pendientes")
    if link.status == "revoked":
        raise HTTPException(status_code=400, detail="El enlace está revocado")
    link.device_id = link.pending_device_id
    link.device_name = link.pending_device_name
    link.status = "active"
    link.approved_at = datetime.utcnow()
    link.pending_device_id = None
    link.pending_device_name = None
    link.pending_requested_at = None
    db.commit()
    return _assistant_link_dict(link)


@router.post("/links/{link_id}/reject")
def reject_assistant_device(
    link_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    link = _get_assistant_link(db, user, link_id)
    link.pending_device_id = None
    link.pending_device_name = None
    link.pending_requested_at = None
    if link.status == "pending":
        link.status = "available"
    db.commit()
    return _assistant_link_dict(link)


@router.post("/links/{link_id}/reset-device")
def reset_assistant_device(
    link_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    link = _get_assistant_link(db, user, link_id)
    if link.status == "revoked":
        raise HTTPException(status_code=400, detail="El enlace está revocado")
    link.device_id = None
    link.device_name = None
    link.approved_at = None
    link.pending_device_id = None
    link.pending_device_name = None
    link.pending_requested_at = None
    link.status = "available"
    db.commit()
    return _assistant_link_dict(link)


@router.post("/links/{link_id}/revoke")
def revoke_assistant_link(
    link_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    link = _get_assistant_link(db, user, link_id)
    link.status = "revoked"
    link.device_id = None
    link.device_name = None
    link.approved_at = None
    link.pending_device_id = None
    link.pending_device_name = None
    link.pending_requested_at = None
    db.commit()
    return _assistant_link_dict(link)


@router.delete("/links/{link_id}", status_code=204)
def delete_assistant_link(
    link_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    link = _get_assistant_link(db, user, link_id)
    db.delete(link)
    db.commit()


# ------------------------------ PÚBLICO ------------------------------

public_router = APIRouter(prefix="/api/assistant/public", tags=["assistant-public"])


def _assistant_public_link(db: Session, token: str) -> CalculatorLink:
    link = (
        db.query(CalculatorLink)
        .filter(CalculatorLink.token == token, CalculatorLink.kind == "assistant")
        .first()
    )
    if link is None:
        raise HTTPException(status_code=404, detail="Enlace del asistente no encontrado")
    return link


def _assistant_status_payload(link: CalculatorLink, tenant: Tenant | None, status: str, message: str | None = None, provider=None, model=None) -> dict:
    return {
        "status": status,
        "tenant_name": tenant.name if tenant else None,
        "label": link.label,
        "message": message,
        "provider": provider,
        "model": model,
    }


def _assistant_link_state(link: CalculatorLink, tenant: Tenant | None):
    """Validaciones comunes: devuelve (error_payload) o None si el enlace sirve."""
    if tenant is None or not tenant.is_active:
        return _assistant_status_payload(link, tenant, "disabled", "El cliente de este enlace está desactivado.")
    if link.status == "revoked":
        return _assistant_status_payload(link, tenant, "revoked", "Este enlace fue revocado por el administrador.")
    if link.expires_at is not None and datetime.utcnow() >= link.expires_at:
        return _assistant_status_payload(link, tenant, "expired", "Este enlace venció. Pide al administrador uno nuevo.")
    return None


@public_router.post("/{token}/access")
def assistant_public_access(token: str, data: AssistantAccessIn, db: Session = Depends(get_db)):
    """Solicita acceso (o consulta el estado) de un dispositivo al enlace."""
    link = _assistant_public_link(db, token)
    tenant = db.get(Tenant, link.tenant_id)
    err = _assistant_link_state(link, tenant)
    if err:
        return err

    device_id = data.device_id.strip()
    device_name = (data.device_name or "").strip() or None

    if link.status == "active":
        if link.device_id == device_id:
            link.last_seen_at = datetime.utcnow()
            db.commit()
            return _assistant_status_payload(link, tenant, "active")
        return _assistant_status_payload(link, tenant, "in_use", "Este enlace ya está vinculado a otro dispositivo.")

    if link.pending_device_id:
        if link.pending_device_id != device_id:
            return _assistant_status_payload(link, tenant, "in_use", "Otro dispositivo ya solicitó este enlace. Espera la decisión del administrador.")
        if device_name and link.pending_device_name != device_name:
            link.pending_device_name = device_name
        link.last_seen_at = datetime.utcnow()
        db.commit()
        return _assistant_status_payload(link, tenant, "pending", "Solicitud enviada. Espera a que el administrador apruebe este dispositivo.")

    link.status = "pending"
    link.pending_device_id = device_id
    link.pending_device_name = device_name
    link.pending_requested_at = datetime.utcnow()
    link.last_seen_at = datetime.utcnow()
    db.commit()
    return _assistant_status_payload(link, tenant, "pending", "Solicitud enviada. Espera a que el administrador apruebe este dispositivo.")


@public_router.get("/{token}/logo")
def assistant_public_logo(token: str, db: Session = Depends(get_db)):
    """Logo del cliente para la página pública del asistente."""
    link = _assistant_public_link(db, token)
    tenant = db.get(Tenant, link.tenant_id)
    if tenant is None or not tenant.is_active or link.status == "revoked":
        raise HTTPException(status_code=404, detail="No hay logo configurado")
    from app.database import get_tenant_session
    tdb = get_tenant_session(tenant.id)
    try:
        setting = get_or_create_settings(tdb, tenant.id)
        if not setting.logo_path or not Path(setting.logo_path).exists():
            raise HTTPException(status_code=404, detail="No hay logo configurado")
        return FileResponse(setting.logo_path)
    finally:
        tdb.close()


@public_router.get("/{token}/status")
def assistant_public_status(token: str, device_id: str, db: Session = Depends(get_db)):
    """Sondeo del estado sin reclamar el enlace."""
    link = _assistant_public_link(db, token)
    tenant = db.get(Tenant, link.tenant_id)
    err = _assistant_link_state(link, tenant)
    if err:
        return err
    device_id = device_id.strip()
    if link.status == "active":
        if link.device_id == device_id:
            return _assistant_status_payload(link, tenant, "active")
        return _assistant_status_payload(link, tenant, "in_use", "Este enlace ya está vinculado a otro dispositivo.")
    if link.pending_device_id:
        if link.pending_device_id == device_id:
            return _assistant_status_payload(link, tenant, "pending", "Solicitud enviada. Espera a que el administrador apruebe este dispositivo.")
        return _assistant_status_payload(link, tenant, "in_use", "Otro dispositivo ya solicitó este enlace.")
    return _assistant_status_payload(link, tenant, "available", "Este enlace no tiene un dispositivo autorizado.")


@public_router.post("/{token}/chat")
def assistant_public_chat(token: str, data: AssistantPublicChatIn, db: Session = Depends(get_db)):
    """Chat del asistente desde un dispositivo autorizado por el enlace."""
    link = _assistant_public_link(db, token)
    tenant = db.get(Tenant, link.tenant_id)
    err = _assistant_link_state(link, tenant)
    if err:
        return err
    if link.status != "active" or link.device_id != data.device_id.strip():
        raise HTTPException(status_code=403, detail="Este dispositivo no está autorizado en el enlace")

    history = [m.model_dump() for m in data.messages[-MAX_HISTORY:]]
    if history[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="El último mensaje debe ser del usuario")
    messages = [{"role": m["role"], "content": m["content"]} for m in history]

    from app.database import get_tenant_session
    import types

    tdb = get_tenant_session(tenant.id)
    try:
        provider, api_key, model, company = _tenant_ai(tdb, db, tenant.id)
        if not api_key:
            raise HTTPException(status_code=400, detail="El asistente IA no está configurado para este cliente")
        system = SYSTEM_PROMPT
        if company:
            system += f"\n\nEl cliente de este sistema es: {company}."
        # Actor del enlace público: el usuario que creó el enlace (o anónimo).
        actor_id = link.created_by
        actor = db.get(User, actor_id) if actor_id else None
        user_ctx = actor or types.SimpleNamespace(id=None, role="user", tenant_id=tenant.id)
        if provider == "openai":
            reply = _chat_openai(api_key, model, system, messages, tdb, tenant.id, user_ctx)
        elif provider == "gemini":
            reply = _chat_gemini(api_key, model, system, messages, tdb, tenant.id, user_ctx)
        else:
            reply = _chat_anthropic(api_key, model, system, messages, tdb, tenant.id, user_ctx)
        return {"reply": reply, "model": model, "provider": provider, "tenant_name": tenant.name}
    finally:
        tdb.close()
