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
from contextvars import ContextVar
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user, get_or_create_settings, get_tenant_db, require_admin
from app.models import (
    Appointment,
    AssistantPendingAction,
    AuditLog,
    CalculatorLink,
    CaptureCampaign,
    CaptureEntry,
    Loan,
    LoanItem,
    Notification,
    Product,
    Prospect,
    PublicCaptureSession,
    ProspectActivity,
    ProspectHistory,
    ProspectNote,
    TemporaryStorage,
    TemporaryStorageHistory,
    Tenant,
    User,
    VisitEvent,
)
from app.routers import appointments as appointments_router
from app.routers import loans as loans_router
from app.routers import products as products_router
from app.routers import reports as reports_router
from app.schemas import AppointmentCreate, LoanReturn, LoanUpdate, ProductCreate
from app.utils import locations as loc_utils
from app.utils.audit import record_audit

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
    {
        "name": "search_products",
        "description": (
            "Busca productos del inventario por código o nombre. Devuelve "
            "stock, precios, condición y ubicaciones. Úsalo para validar "
            "información de productos, precios y existencias."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Código o nombre del producto"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_prospect_detail",
        "description": (
            "Ficha completa de un prospecto: datos de contacto, etapa "
            "comercial, valor de oportunidad, probabilidad, notas, "
            "actividades e historial reciente. Úsalo para validar todo lo "
            "que se sabe de un prospecto/cliente."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "prospect_id": {"type": "integer", "description": "ID del prospecto"},
                "query": {"type": "string", "description": "Nombre o teléfono si no tienes el ID"},
            },
        },
    },
    {
        "name": "list_loans",
        "description": (
            "Lista los préstamos de mercancía: por vendedor, estado "
            "(activos, vencidos, completados) y unidades pendientes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["activos", "vencidos", "completados", "todos"],
                    "description": "Filtrar por estado (por defecto activos)",
                },
                "seller": {"type": "string", "description": "Nombre del vendedor (opcional)"},
                "limit": {"type": "integer", "description": "Máximo de resultados (por defecto 15)"},
            },
        },
    },
    {
        "name": "get_loan_detail",
        "description": "Detalle completo de un préstamo: productos, cantidades, devoluciones y fechas.",
        "input_schema": {
            "type": "object",
            "properties": {
                "loan_id": {"type": "integer", "description": "ID del préstamo"},
            },
            "required": ["loan_id"],
        },
    },
    {
        "name": "list_temporary_storage",
        "description": (
            "Lista las recepciones de mercancía (mercancía de terceros): "
            "por estado, tercero, vencimiento y unidades."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["activos", "vencidos", "por_vencer", "devueltos", "todos"],
                    "description": "Filtrar por estado (por defecto activos)",
                },
                "query": {"type": "string", "description": "Nombre del tercero, número o código"},
                "limit": {"type": "integer", "description": "Máximo de resultados (por defecto 15)"},
            },
        },
    },
    {
        "name": "get_storage_detail",
        "description": (
            "Detalle de una recepción de mercancía por ID, número "
            "(REC-...) o código corto (TS-...): productos, fechas, estado y "
            "trazabilidad."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "storage_id": {"type": "integer", "description": "ID de la recepción"},
                "query": {"type": "string", "description": "Número REC-... o código TS-..."},
            },
        },
    },
    {
        "name": "list_users",
        "description": (
            "Lista los usuarios del equipo del cliente: usuario, nombre de "
            "vendedor, rol y estado. Solo administradores."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Usuario o nombre a buscar (opcional)"},
            },
        },
    },
    {
        "name": "get_company_info",
        "description": (
            "Información de configuración del cliente: nombre de empresa, "
            "ITBIS, moneda y umbral de stock bajo."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_notifications",
        "description": "Notificaciones recientes del usuario actual (campana del sistema).",
        "input_schema": {
            "type": "object",
            "properties": {
                "unread_only": {"type": "boolean", "description": "Solo no leídas (por defecto true)"},
                "limit": {"type": "integer", "description": "Máximo (por defecto 10)"},
            },
        },
    },
    {
        "name": "capture_summary",
        "description": (
            "Resumen del módulo de captación: campañas, jornadas abiertas, "
            "participaciones registradas y vendedores con más captaciones."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "Días hacia atrás (por defecto 30)"},
            },
        },
    },
    {
        "name": "list_audit_events",
        "description": (
            "Historial reciente de movimientos del inventario: entradas, "
            "salidas, ajustes y préstamos registrados."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "Días hacia atrás (por defecto 7)"},
                "query": {"type": "string", "description": "Producto o texto a buscar (opcional)"},
                "limit": {"type": "integer", "description": "Máximo (por defecto 15)"},
            },
        },
    },
    {
        "name": "list_visit_events",
        "description": (
            "Eventos de visita recientes (calculadora y cierres de citas): "
            "vendedor, resultado, monto y estado de aprobación de ventas."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "Días hacia atrás (por defecto 30)"},
                "seller": {"type": "string", "description": "Vendedor (opcional)"},
                "limit": {"type": "integer", "description": "Máximo (por defecto 15)"},
            },
        },
    },
]

SYSTEM_PROMPT = """Eres el asistente interno de "Inventory Master OS", un sistema de \
gestión comercial multi-módulo. Los módulos del cliente pueden incluir: \
inventario (productos, stock, precios), préstamos de mercancía, recepción \
de mercancía de terceros, CRM de prospectos (fichas, citas, seguimiento, \
reportes de ventas por vendedor), calculadora de financiamiento, módulo de \
captación con campañas y premios, historial de movimientos, notificaciones \
y configuración de empresa.

Reglas:
- Responde siempre en español, de forma clara y breve.
- Para CUALQUIER dato del negocio DEBES usar las herramientas disponibles: \
ventas y comisiones, inventario y productos, prospectos y su ficha \
completa, citas, préstamos, recepciones de mercancía, usuarios del equipo, \
configuración, captación, historial y visitas. Nunca inventes cifras.
- Si el usuario pide validar información (un precio, un stock, el estado \
de un préstamo o una recepción, los datos de un prospecto), búscala con \
la herramienta correspondiente y responde con los datos reales.
- Acciones de escritura (crear productos, ajustar stock, crear citas, crear \
prospectos, actualizar, devolver o cerrar préstamos): usa SOLO las herramientas \
propose_* (o create_prospect). Ninguna se ejecuta hasta que el usuario la \
confirme con el botón. Por eso NUNCA digas que una acción ya está hecha: di que \
quedó propuesta y pide confirmación.
- Antes de proponer, pregunta lo que falte: el almacén (si no lo indicaron, \
pregunta cuál de los almacenes del cliente, usando sus nombres); en ajustes de \
stock, si es SUMAR a lo que hay o REEMPLAZAR la cantidad (no lo asumas); en \
citas, el prospecto, la fecha y la hora.
- Si la fecha no trae zona horaria, se usa la del cliente (UTC-4).
- Si una herramienta devuelve un error, explícaselo al usuario y pregunta cómo seguir.
- Los montos están en la moneda configurada del cliente; las ventas del \
reporte ya vienen sin ITBIS para comisión.
- Si un módulo no tiene datos o la herramienta falla, dilo honestamente \
y sugiere revisar ese módulo en el sistema."""


_SLOT_PROP = {
    "type": "integer",
    "description": "Almacén: 1 = primer almacén, 2 = segundo (Vehículo), 3 = tercero. Obligatorio; pregunta al usuario si no lo dio.",
}

TOOLS.extend([
    {
        "name": "propose_stock_change",
        "description": (
            "PROPONE ajustar la cantidad de un producto en un almacén. No ejecuta nada "
            "hasta que el usuario confirme. Exige almacén y modo (sumar o reemplazar)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_code": {"type": "string", "description": "Código del producto"},
                "slot": _SLOT_PROP,
                "mode": {
                    "type": "string",
                    "enum": ["add", "set"],
                    "description": "add = SUMAR a la cantidad actual; set = REEMPLAZAR por esta cantidad",
                },
                "quantity": {"type": "integer", "description": "Cantidad (entero >= 0)"},
            },
            "required": ["product_code", "slot", "mode", "quantity"],
        },
    },
    {
        "name": "propose_product_create",
        "description": "PROPONE crear un producto nuevo con su stock inicial en un almacén.",
        "input_schema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "name": {"type": "string"},
                "slot": _SLOT_PROP,
                "quantity": {"type": "integer", "description": "Stock inicial en ese almacén"},
                "purchase_price": {"type": "number"},
                "sale_price": {"type": "number"},
                "condition": {
                    "type": "string",
                    "enum": ["buen_estado", "incompleto", "usado"],
                },
            },
            "required": ["code", "name", "slot", "quantity"],
        },
    },
    {
        "name": "propose_appointment",
        "description": (
            "PROPONE crear una cita para un prospecto existente. Requiere prospecto, "
            "fecha y hora de inicio."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "prospect_id": {"type": "integer"},
                "prospect_name": {"type": "string", "description": "Si no se conoce el id"},
                "start_at": {
                    "type": "string",
                    "description": "Inicio en ISO 8601 local, ej. 2026-12-15T15:00 (sin zona = UTC-4)",
                },
                "duration_minutes": {"type": "integer", "description": "Por defecto 60"},
                "address": {"type": "string"},
                "phone": {"type": "string"},
                "observation": {"type": "string"},
            },
            "required": ["start_at"],
        },
    },
    {
        "name": "propose_loan_update",
        "description": "PROPONE actualizar datos de un préstamo (vendedor, teléfono, vencimiento, nota).",
        "input_schema": {
            "type": "object",
            "properties": {
                "loan_id": {"type": "integer"},
                "seller": {"type": "string"},
                "phone": {"type": "string"},
                "due_date": {"type": "string", "description": "AAAA-MM-DD"},
                "note": {"type": "string"},
            },
            "required": ["loan_id"],
        },
    },
    {
        "name": "propose_loan_return",
        "description": (
            "PROPONE registrar la devolución de unidades de un préstamo. Exige almacén "
            "donde entra la mercancía."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "loan_id": {"type": "integer"},
                "product_code": {"type": "string", "description": "Código del producto prestado (si el préstamo tiene varios)"},
                "quantity": {"type": "integer", "description": "Unidades que se devuelven"},
                "slot": _SLOT_PROP,
            },
            "required": ["loan_id", "quantity", "slot"],
        },
    },
    {
        "name": "propose_loan_close",
        "description": (
            "PROPONE cerrar un préstamo: devolver todo lo pendiente. Exige almacén donde "
            "entra la mercancía."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "loan_id": {"type": "integer"},
                "slot": _SLOT_PROP,
            },
            "required": ["loan_id", "slot"],
        },
    },
])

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


def _tool_search_products(tdb: Session, tenant_id: int, args: dict) -> list:
    q = (args.get("query") or "").strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    rows = (
        tdb.query(Product)
        .filter(
            Product.tenant_id == tenant_id,
            (Product.name.ilike(like)) | (Product.code.ilike(like)),
        )
        .order_by(Product.name)
        .limit(10)
        .all()
    )
    return [
        {
            "id": p.id,
            "code": p.code,
            "name": p.name,
            "stock": p.stock,
            "purchase_price": float(p.purchase_price or 0),
            "sale_price": float(p.sale_price or 0),
            "condition": p.condition,
            "location1": p.location1,
            "location2": p.location2,
            "location3": p.location3,
        }
        for p in rows
    ]


def _find_prospect(tdb: Session, tenant_id: int, args: dict) -> Prospect | None:
    pid = args.get("prospect_id")
    if pid:
        return tdb.query(Prospect).filter(Prospect.id == pid, Prospect.tenant_id == tenant_id).first()
    q = (args.get("query") or "").strip()
    if len(q) < 2:
        return None
    like = f"%{q}%"
    return (
        tdb.query(Prospect)
        .filter(
            Prospect.tenant_id == tenant_id,
            (Prospect.full_name.ilike(like)) | (Prospect.phone.ilike(like)),
        )
        .order_by(Prospect.created_at.desc())
        .first()
    )


def _tool_get_prospect_detail(tdb: Session, tenant_id: int, args: dict) -> dict:
    p = _find_prospect(tdb, tenant_id, args)
    if p is None:
        return {"error": "Prospecto no encontrado"}
    notes = (
        tdb.query(ProspectNote)
        .filter(ProspectNote.prospect_id == p.id, ProspectNote.tenant_id == tenant_id)
        .order_by(ProspectNote.created_at.desc())
        .limit(5)
        .all()
    )
    activities = (
        tdb.query(ProspectActivity)
        .filter(ProspectActivity.prospect_id == p.id, ProspectActivity.tenant_id == tenant_id)
        .order_by(ProspectActivity.created_at.desc())
        .limit(8)
        .all()
    )
    history = (
        tdb.query(ProspectHistory)
        .filter(ProspectHistory.prospect_id == p.id, ProspectHistory.tenant_id == tenant_id)
        .order_by(ProspectHistory.timestamp.desc())
        .limit(8)
        .all()
    )
    return {
        "id": p.id,
        "name": p.full_name,
        "phone": p.phone,
        "address": p.address,
        "occupation": p.occupation,
        "marital_status": p.marital_status,
        "prospector_name": p.prospector_name,
        "status": p.status,
        "commercial_status": p.commercial_status,
        "rating": p.rating,
        "close_probability": p.close_probability,
        "monthly_value": float(p.monthly_value or 0),
        "setup_value": float(p.setup_value or 0),
        "opportunity_value": float(p.opportunity_value),
        "weighted_value": round(float(p.weighted_value), 2),
        "next_followup_at": p.next_followup_at.isoformat() if p.next_followup_at else None,
        "converted_at": p.converted_at.isoformat() if p.converted_at else None,
        "lost_reason": p.lost_reason,
        "notes": p.notes,
        "recent_notes": [{"text": n.text, "at": n.created_at.isoformat() if n.created_at else None} for n in notes],
        "recent_activities": [
            {
                "kind": a.kind,
                "status": a.status,
                "scheduled_at": a.scheduled_at.isoformat() if a.scheduled_at else None,
                "observation": a.observation,
                "result": a.result,
            }
            for a in activities
        ],
        "recent_history": [
            {"action": h.action, "detail": h.detail, "at": h.timestamp.isoformat() if h.timestamp else None}
            for h in history
        ],
    }


def _loan_dict(l: Loan) -> dict:
    return {
        "id": l.id,
        "seller": l.seller,
        "phone": l.phone,
        "loan_date": l.loan_date.isoformat() if l.loan_date else None,
        "due_date": l.due_date.isoformat() if l.due_date else None,
        "pending_units": l.pending,
        "completed": l.completed,
        "overdue": l.overdue,
        "product_names": [i.product_name for i in l.items[:5]],
    }


def _tool_list_loans(tdb: Session, tenant_id: int, args: dict) -> dict:
    status = args.get("status") or "activos"
    try:
        limit = max(1, min(50, int(args.get("limit") or 15)))
    except (TypeError, ValueError):
        limit = 15
    q = tdb.query(Loan).filter(Loan.tenant_id == tenant_id)
    if status == "vencidos":
        q = q.filter(Loan.due_date < date.today())
    elif status == "activos":
        q = q.filter(Loan.due_date >= date.today())
    elif status == "completados":
        rows = q.all()
        rows = [l for l in rows if l.completed]
        seller = (args.get("seller") or "").strip().lower()
        if seller:
            rows = [l for l in rows if seller in (l.seller or "").lower()]
        rows.sort(key=lambda l: l.loan_date or datetime.min, reverse=True)
        return {"status": status, "count": len(rows), "loans": [_loan_dict(l) for l in rows[:limit]]}
    seller = (args.get("seller") or "").strip().lower()
    if seller:
        q = q.filter(Loan.seller.ilike(f"%{seller}%"))
    if status == "todos":
        rows = q.order_by(Loan.loan_date.desc()).limit(limit).all()
    else:
        rows = q.order_by(Loan.due_date).limit(limit).all()
        if status == "activos":
            rows = [l for l in rows if not l.completed]
        elif status == "vencidos":
            rows = [l for l in rows if not l.completed]
    return {"status": status, "count": len(rows), "loans": [_loan_dict(l) for l in rows]}


def _tool_get_loan_detail(tdb: Session, tenant_id: int, args: dict) -> dict:
    loan = tdb.query(Loan).filter(Loan.id == args.get("loan_id"), Loan.tenant_id == tenant_id).first()
    if loan is None:
        return {"error": "Préstamo no encontrado"}
    return {
        **_loan_dict(loan),
        "items": [
            {
                "product": i.product_name,
                "quantity": i.quantity,
                "returned": i.returned_qty,
                "pending": i.pending,
                "completed": i.completed,
                "location_out": i.location_out,
            }
            for i in loan.items
        ],
        "note": loan.note,
    }


def _storage_dict(s: TemporaryStorage) -> dict:
    return {
        "id": s.id,
        "number": s.number,
        "short_code": s.short_code,
        "party_name": s.party_name,
        "party_company": s.party_company,
        "entry_date": s.entry_date.isoformat() if s.entry_date else None,
        "deadline_date": s.deadline_date.isoformat() if s.deadline_date else None,
        "days_left": s.days_left,
        "status": s.status,
        "computed_status": s.computed_status,
        "total_units": s.total_units,
        "exit_type": s.exit_type,
        "exit_date": s.exit_date.isoformat() if s.exit_date else None,
    }


def _tool_list_temporary_storage(tdb: Session, tenant_id: int, args: dict) -> dict:
    status = args.get("status") or "activos"
    try:
        limit = max(1, min(50, int(args.get("limit") or 15)))
    except (TypeError, ValueError):
        limit = 15
    q = tdb.query(TemporaryStorage).filter(TemporaryStorage.tenant_id == tenant_id)
    query = (args.get("query") or "").strip()
    if query:
        like = f"%{query}%"
        q = q.filter(
            (TemporaryStorage.party_name.ilike(like))
            | (TemporaryStorage.party_company.ilike(like))
            | (TemporaryStorage.number.ilike(like))
            | (TemporaryStorage.short_code.ilike(like))
        )
    today = date.today()
    if status == "activos":
        q = q.filter(TemporaryStorage.status.in_(["recibido", "almacenado"]))
    elif status == "vencidos":
        q = q.filter(
            TemporaryStorage.status.in_(["recibido", "almacenado"]),
            TemporaryStorage.deadline_date < today,
        )
    elif status == "por_vencer":
        q = q.filter(
            TemporaryStorage.status.in_(["recibido", "almacenado"]),
            TemporaryStorage.deadline_date >= today,
            TemporaryStorage.deadline_date <= today + timedelta(days=7),
        )
    elif status == "devueltos":
        q = q.filter(TemporaryStorage.status.in_(["devuelto", "retirado"]))
    rows = q.order_by(TemporaryStorage.deadline_date).limit(limit).all()
    return {"status": status, "count": len(rows), "storages": [_storage_dict(s) for s in rows]}


def _tool_get_storage_detail(tdb: Session, tenant_id: int, args: dict) -> dict:
    sid = args.get("storage_id")
    query = (args.get("query") or "").strip()
    q = tdb.query(TemporaryStorage).filter(TemporaryStorage.tenant_id == tenant_id)
    if sid:
        s = q.filter(TemporaryStorage.id == sid).first()
    elif query:
        s = q.filter(
            (TemporaryStorage.number == query)
            | (TemporaryStorage.short_code == query)
            | (TemporaryStorage.party_name.ilike(f"%{query}%"))
        ).order_by(TemporaryStorage.entry_date.desc()).first()
    else:
        s = None
    if s is None:
        return {"error": "Recepción no encontrada"}
    history = (
        tdb.query(TemporaryStorageHistory)
        .filter(TemporaryStorageHistory.storage_id == s.id, TemporaryStorageHistory.tenant_id == tenant_id)
        .order_by(TemporaryStorageHistory.timestamp.desc())
        .limit(10)
        .all()
    )
    return {
        **_storage_dict(s),
        "party_phone": s.party_phone,
        "party_email": s.party_email,
        "reference_document": s.reference_document,
        "exit_responsible": s.exit_responsible,
        "exit_document": s.exit_document,
        "exit_note": s.exit_note,
        "note": s.note,
        "items": [
            {
                "product": i.product_name,
                "description": i.description,
                "pallets": i.pallets,
                "quantity": i.quantity,
                "returned": i.returned_qty,
                "pending": max(i.quantity - i.returned_qty, 0),
                "note": i.note,
            }
            for i in s.items
        ],
        "history": [
            {
                "action": h.action,
                "detail": h.detail,
                "at": h.timestamp.isoformat() if h.timestamp else None,
            }
            for h in history
        ],
    }


def _tool_list_users(pdb: Session, tenant_id: int, args: dict) -> dict:
    if pdb is None:
        return {"error": "No disponible en este contexto"}
    q = (args.get("query") or "").strip()
    query = pdb.query(User).filter(User.tenant_id == tenant_id, User.is_active.is_(True))
    if q:
        like = f"%{q}%"
        query = query.filter((User.username.ilike(like)) | (User.seller_name.ilike(like)))
    rows = query.order_by(User.username).limit(30).all()
    return {
        "count": len(rows),
        "users": [
            {
                "username": u.username,
                "seller_name": u.seller_name,
                "role": u.role,
                "last_login": u.last_login.isoformat() if u.last_login else None,
            }
            for u in rows
        ],
    }


def _tool_get_company_info(tdb: Session, tenant_id: int) -> dict:
    st = get_or_create_settings(tdb, tenant_id)
    return {
        "company_name": st.company_name,
        "itbis_rate": float(st.itbis_rate or 0) if getattr(st, "itbis_rate", None) is not None else None,
        "currency": getattr(st, "currency", None),
        "low_stock_threshold": getattr(st, "low_stock_threshold", None),
    }


def _tool_list_notifications(tdb: Session, tenant_id: int, user: User, args: dict) -> dict:
    if getattr(user, "id", None) is None:
        return []
    unread_only = args.get("unread_only", True)
    try:
        limit = max(1, min(30, int(args.get("limit") or 10)))
    except (TypeError, ValueError):
        limit = 10
    q = (
        tdb.query(Notification)
        .filter(Notification.tenant_id == tenant_id, Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(limit)
    )
    if unread_only:
        q = q.filter(Notification.read.is_(False))
    rows = q.all()
    return [
        {
            "id": n.id,
            "kind": n.kind,
            "title": n.title,
            "body": n.body,
            "read": n.read,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in rows
    ]


def _tool_capture_summary(tdb: Session, tenant_id: int, args: dict) -> dict:
    try:
        days = max(1, min(365, int(args.get("days") or 30)))
    except (TypeError, ValueError):
        days = 30
    since = date.today() - timedelta(days=days)
    campaigns = (
        tdb.query(CaptureCampaign)
        .filter(CaptureCampaign.tenant_id == tenant_id)
        .order_by(CaptureCampaign.created_at.desc())
        .limit(10)
        .all()
    )
    entries = (
        tdb.query(CaptureEntry)
        .filter(CaptureEntry.tenant_id == tenant_id, CaptureEntry.entry_date >= since)
        .all()
    )
    open_sessions = (
        tdb.query(PublicCaptureSession)
        .filter(
            PublicCaptureSession.tenant_id == tenant_id,
            PublicCaptureSession.status == "abierta",
        )
        .count()
    )
    by_vendor: dict[str, int] = {}
    for e in entries:
        name = e.vendor_name or "Desconocido"
        by_vendor[name] = by_vendor.get(name, 0) + 1
    top = sorted(by_vendor.items(), key=lambda kv: kv[1], reverse=True)[:10]
    return {
        "days": days,
        "entries_in_period": len(entries),
        "open_sessions": open_sessions,
        "campaigns": [
            {
                "id": c.id,
                "name": c.name,
                "status": c.status,
                "start_date": c.start_date.isoformat() if c.start_date else None,
                "end_date": c.end_date.isoformat() if c.end_date else None,
            }
            for c in campaigns
        ],
        "top_vendors": [{"vendor": v, "entries": n} for v, n in top],
    }


def _tool_list_audit_events(tdb: Session, tenant_id: int, args: dict) -> dict:
    try:
        days = max(1, min(90, int(args.get("days") or 7)))
    except (TypeError, ValueError):
        days = 7
    try:
        limit = max(1, min(40, int(args.get("limit") or 15)))
    except (TypeError, ValueError):
        limit = 15
    since = datetime.utcnow() - timedelta(days=days)
    q = (
        tdb.query(AuditLog)
        .filter(AuditLog.tenant_id == tenant_id, AuditLog.timestamp >= since)
        .order_by(AuditLog.timestamp.desc())
        .limit(limit)
    )
    query = (args.get("query") or "").strip()
    if query:
        like = f"%{query}%"
        q = q.filter((AuditLog.product_name.ilike(like)) | (AuditLog.detail.ilike(like)))
    rows = q.all()
    return [
        {
            "action": a.action,
            "product": a.product_name,
            "quantity": a.quantity,
            "detail": a.detail,
            "at": a.timestamp.isoformat() if a.timestamp else None,
        }
        for a in rows
    ]


def _tool_list_visit_events(tdb: Session, tenant_id: int, args: dict) -> dict:
    try:
        days = max(1, min(365, int(args.get("days") or 30)))
    except (TypeError, ValueError):
        days = 30
    try:
        limit = max(1, min(40, int(args.get("limit") or 15)))
    except (TypeError, ValueError):
        limit = 15
    since = datetime.utcnow() - timedelta(days=days)
    q = (
        tdb.query(VisitEvent)
        .filter(VisitEvent.tenant_id == tenant_id, VisitEvent.created_at >= since)
        .order_by(VisitEvent.created_at.desc())
        .limit(limit)
    )
    seller = (args.get("seller") or "").strip()
    if seller:
        q = q.filter(VisitEvent.seller_label.ilike(f"%{seller}%"))
    rows = q.all()
    return [
        {
            "seller": v.seller_label,
            "result": v.result,
            "source": v.source,
            "approved": v.approved,
            "quote_total": float(v.quote_total) if v.quote_total is not None else None,
            "note": v.note,
            "at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in rows
    ]


# ============================ ACCIONES (proponer y confirmar) ============================
#
# El agente nunca escribe directamente. Cada herramienta ``propose_*`` valida los
# datos y guarda una propuesta; la acción solo se ejecuta cuando el mismo usuario
# la confirma (``POST /api/assistant/actions/{id}/confirm``). Las ejecuciones
# reutilizan las mismas funciones de las rutas (validaciones y auditoría).

_NEW_ACTIONS: ContextVar[list | None] = ContextVar("assistant_new_actions", default=None)
ACTION_TTL = timedelta(minutes=15)
ASSISTANT_TZ = timezone(timedelta(hours=-4))  # zona del cliente (sin horario de verano)

_PROPOSE_MAP = {
    "propose_stock_change": "stock_change",
    "propose_product_create": "product_create",
    "propose_appointment": "appointment_create",
    "propose_loan_update": "loan_update",
    "propose_loan_return": "loan_return",
    "propose_loan_close": "loan_close",
    "create_prospect": "create_prospect",
}


def _slot_names_for(tdb: Session, tenant_id: int) -> list[str]:
    st = get_or_create_settings(tdb, tenant_id)
    return [
        (st.warehouse1_name or "").strip() or "Almacén Principal",
        (st.warehouse2_name or "").strip() or "Vehículo",
        (st.warehouse3_name or "").strip() or "Almacén Secundario",
    ]


def _check_slot(value) -> int:
    try:
        slot = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Indica el almacén (1, 2 o 3)")
    if slot not in (1, 2, 3):
        raise HTTPException(status_code=400, detail="El almacén debe ser 1, 2 o 3")
    return slot


def _check_qty(value, *, allow_zero: bool = True) -> int:
    try:
        qty = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="La cantidad debe ser un número entero")
    if qty < 0 or (qty == 0 and not allow_zero):
        raise HTTPException(status_code=400, detail="La cantidad no es válida")
    return qty


def _check_float(value) -> float:
    try:
        return max(float(value or 0), 0.0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Precio no válido")


def _find_product(tdb: Session, tenant_id: int, code) -> Product:
    code = (code or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Indica el código del producto")
    prod = tdb.query(Product).filter(Product.tenant_id == tenant_id, Product.code == code).first()
    if prod is None:
        raise HTTPException(status_code=404, detail=f"No existe un producto con código '{code}'")
    return prod


def _resolve_prospect(tdb: Session, tenant_id: int, args: dict) -> Prospect:
    if args.get("prospect_id"):
        try:
            pid = int(args["prospect_id"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Id de prospecto no válido")
        prospect = tdb.query(Prospect).filter(Prospect.id == pid, Prospect.tenant_id == tenant_id).first()
        if prospect is None:
            raise HTTPException(status_code=404, detail="Prospecto no encontrado")
        return prospect
    name = (args.get("prospect_name") or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Indica el prospecto (nombre o id)")
    matches = (
        tdb.query(Prospect)
        .filter(Prospect.tenant_id == tenant_id, Prospect.full_name.ilike(f"%{name}%"))
        .limit(6)
        .all()
    )
    if not matches:
        raise HTTPException(status_code=404, detail=f"No encontré un prospecto llamado '{name}'. Puede crearse primero con create_prospect.")
    if len(matches) > 1:
        opts = ", ".join(f"{m.full_name} (id {m.id})" for m in matches)
        raise HTTPException(status_code=400, detail=f"Hay varios prospectos con ese nombre: {opts}. Indica cuál.")
    return matches[0]


def _get_tenant_loan(tdb: Session, tenant_id: int, loan_id) -> Loan:
    try:
        lid = int(loan_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Indica el número del préstamo")
    loan = tdb.query(Loan).filter(Loan.id == lid, Loan.tenant_id == tenant_id).first()
    if loan is None:
        raise HTTPException(status_code=404, detail=f"No existe el préstamo #{lid}")
    return loan


def _match_loan_item(tdb: Session, loan: Loan, code) -> LoanItem:
    pending = [i for i in loan.items if i.pending > 0]
    code = (code or "").strip().lower()
    if code:
        found = []
        for item in loan.items:
            prod = tdb.get(Product, item.product_id) if item.product_id else None
            if (prod and prod.code.lower() == code) or code in item.product_name.lower():
                found.append(item)
        if not found:
            raise HTTPException(status_code=404, detail=f"El préstamo #{loan.id} no tiene el producto '{code}'")
        if len(found) > 1:
            raise HTTPException(status_code=400, detail="Hay varios productos que coinciden; indica el código exacto")
        return found[0]
    if len(pending) == 1:
        return pending[0]
    if not pending:
        raise HTTPException(status_code=400, detail=f"El préstamo #{loan.id} no tiene nada pendiente")
    raise HTTPException(status_code=400, detail="El préstamo tiene varios productos pendientes; indica el código")


def _fmt_local(utc_naive: datetime) -> str:
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(ASSISTANT_TZ).strftime("%d/%m/%Y %H:%M")


def _describe_action(tdb: Session, tenant_id: int, action: str, args: dict) -> tuple[dict, str]:
    """Valida una propuesta y devuelve (payload guardado, resumen para el usuario)."""
    names = _slot_names_for(tdb, tenant_id)

    if action == "stock_change":
        prod = _find_product(tdb, tenant_id, args.get("product_code"))
        slot = _check_slot(args.get("slot"))
        mode = str(args.get("mode") or "").strip().lower()
        if mode not in ("add", "set"):
            raise HTTPException(status_code=400, detail="Indica si se SUMA a lo que hay o se REEMPLAZA la cantidad")
        qty = _check_qty(args.get("quantity"))
        rows = loc_utils.rows_for(tdb, prod)
        current = rows[slot - 1].quantity if slot - 1 < len(rows) else 0
        new = current + qty if mode == "add" else qty
        if new < 0:
            raise HTTPException(status_code=400, detail="El resultado quedaría negativo")
        verb = f"Sumar {qty} u. a" if mode == "add" else f"Reemplazar la cantidad de {names[slot - 1]} por {qty} u. en"
        summary = (
            f"{verb} «{prod.name}» ({prod.code}) en «{names[slot - 1]}». "
            f"Hay {current}; quedaría en {new}."
        )
        return {"product_id": prod.id, "slot": slot, "mode": mode, "quantity": qty}, summary

    if action == "product_create":
        code = str(args.get("code") or "").strip()
        name = str(args.get("name") or "").strip()
        if not code or not name:
            raise HTTPException(status_code=400, detail="Indica código y nombre del producto")
        if tdb.query(Product).filter(Product.tenant_id == tenant_id, Product.code == code).first():
            raise HTTPException(status_code=400, detail=f"Ya existe un producto con código '{code}'")
        slot = _check_slot(args.get("slot"))
        qty = _check_qty(args.get("quantity"))
        condition = str(args.get("condition") or "buen_estado")
        if condition not in ("buen_estado", "incompleto", "usado"):
            condition = "buen_estado"
        payload = {
            "code": code[:50], "name": name[:255], "slot": slot, "quantity": qty,
            "purchase_price": _check_float(args.get("purchase_price")),
            "sale_price": _check_float(args.get("sale_price")),
            "condition": condition,
        }
        summary = f"Crear producto «{payload['name']}» ({payload['code']}) con {qty} u. en «{names[slot - 1]}»."
        return payload, summary

    if action == "appointment_create":
        prospect = _resolve_prospect(tdb, tenant_id, args)
        start = _parse_assistant_datetime(args.get("start_at"))
        try:
            duration = min(max(int(args.get("duration_minutes") or 60), 15), 480)
        except (TypeError, ValueError):
            duration = 60
        payload = {
            "prospect_id": prospect.id,
            "prospect_name": prospect.full_name,
            "start_at": start.isoformat(),
            "duration_minutes": duration,
            "address": str(args.get("address") or "").strip()[:255] or None,
            "phone": str(args.get("phone") or "").strip()[:40] or None,
            "observation": str(args.get("observation") or "").strip()[:500] or None,
        }
        summary = f"Cita con «{prospect.full_name}» el {_fmt_local(start)} ({duration} min)."
        return payload, summary

    if action == "loan_update":
        loan = _get_tenant_loan(tdb, tenant_id, args.get("loan_id"))
        payload: dict = {"loan_id": loan.id}
        changes = []
        if str(args.get("seller") or "").strip():
            payload["seller"] = str(args["seller"]).strip()[:120]
            changes.append(f"vendedor → {payload['seller']}")
        if str(args.get("phone") or "").strip():
            payload["phone"] = str(args["phone"]).strip()[:40]
            changes.append(f"teléfono → {payload['phone']}")
        if str(args.get("due_date") or "").strip():
            try:
                due = date.fromisoformat(str(args["due_date"]).strip())
            except ValueError:
                raise HTTPException(status_code=400, detail="La fecha de vencimiento debe ser AAAA-MM-DD")
            payload["due_date"] = due.isoformat()
            changes.append(f"vence → {due.strftime('%d/%m/%Y')}")
        if args.get("note") is not None and str(args.get("note")).strip():
            payload["note"] = str(args["note"]).strip()[:1000]
            changes.append("nota actualizada")
        if not changes:
            raise HTTPException(status_code=400, detail="Indica qué cambiar del préstamo")
        return payload, f"Actualizar préstamo #{loan.id} de «{loan.seller}»: " + ", ".join(changes) + "."

    if action == "loan_return":
        loan = _get_tenant_loan(tdb, tenant_id, args.get("loan_id"))
        item = _match_loan_item(tdb, loan, args.get("product_code"))
        qty = _check_qty(args.get("quantity"), allow_zero=False)
        if qty > item.pending:
            raise HTTPException(status_code=400, detail=f"Solo quedan {item.pending} u. pendientes de «{item.product_name}»")
        slot = _check_slot(args.get("slot"))
        payload = {"loan_id": loan.id, "item_id": item.id, "quantity": qty, "location": names[slot - 1]}
        summary = f"Devolver {qty} u. de «{item.product_name}» del préstamo #{loan.id} ({loan.seller}) a «{names[slot - 1]}»."
        return payload, summary

    if action == "loan_close":
        loan = _get_tenant_loan(tdb, tenant_id, args.get("loan_id"))
        pending = [i for i in loan.items if i.pending > 0]
        if not pending:
            raise HTTPException(status_code=400, detail=f"El préstamo #{loan.id} no tiene nada pendiente")
        slot = _check_slot(args.get("slot"))
        total = sum(i.pending for i in pending)
        payload = {"loan_id": loan.id, "location": names[slot - 1]}
        summary = (
            f"Cerrar préstamo #{loan.id} ({loan.seller}): devolver {total} u. pendientes "
            f"de {len(pending)} producto(s) a «{names[slot - 1]}»."
        )
        return payload, summary

    if action == "create_prospect":
        name = str(args.get("full_name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Indica el nombre del prospecto")
        payload = {
            "full_name": name[:200],
            "phone": str(args.get("phone") or "").strip()[:40] or None,
            "occupation": str(args.get("occupation") or "").strip()[:120] or None,
            "notes": str(args.get("notes") or "").strip()[:500] or None,
        }
        summary = f"Crear prospecto «{payload['full_name']}»" + (f" (tel. {payload['phone']})" if payload["phone"] else "") + "."
        return payload, summary

    raise HTTPException(status_code=400, detail="Acción no soportada")


def _parse_assistant_datetime(value) -> datetime:
    """ISO 8601 -> UTC naive. Sin zona horaria se asume la del cliente (UTC-4)."""
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="La fecha y hora deben tener formato AAAA-MM-DDTHH:MM")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ASSISTANT_TZ)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _propose_action(tdb: Session, tenant_id: int, action: str, args: dict, user: User) -> dict:
    try:
        payload, summary = _describe_action(tdb, tenant_id, action, args or {})
    except HTTPException as exc:
        return {"error": exc.detail}
    act = AssistantPendingAction(
        tenant_id=tenant_id,
        user_id=user.id,
        action=action,
        payload=json.dumps(payload, ensure_ascii=False, default=str),
        summary=summary,
        status="pending",
    )
    tdb.add(act)
    tdb.commit()
    tdb.refresh(act)
    bucket = _NEW_ACTIONS.get()
    if bucket is not None:
        bucket.append({"id": act.id, "action": action, "summary": summary})
    return {
        "status": "pending_confirmation",
        "action_id": act.id,
        "summary": summary,
        "instruction": (
            "La acción NO se ha ejecutado. Muestra el resumen al usuario y pídele que la "
            "confirme con el botón de confirmación."
        ),
    }


def _execute_action(tdb: Session, user: User, act: AssistantPendingAction) -> str:
    """Ejecuta una propuesta confirmada, con las mismas reglas de las rutas."""
    p = json.loads(act.payload)
    tenant_id = act.tenant_id
    names = _slot_names_for(tdb, tenant_id)

    if act.action == "stock_change":
        prod = tdb.query(Product).filter(Product.id == p["product_id"], Product.tenant_id == tenant_id).first()
        if prod is None:
            raise HTTPException(status_code=404, detail="El producto ya no existe")
        quantities = loc_utils.slot_quantities(tdb, prod)
        idx = p["slot"] - 1
        new = quantities[idx] + p["quantity"] if p["mode"] == "add" else p["quantity"]
        if new < 0:
            raise HTTPException(status_code=400, detail="El resultado quedaría negativo")
        quantities[idx] = new
        loc_utils.set_slot_quantities(tdb, prod, quantities)
        record_audit(
            tdb, action="AJUSTE_STOCK_ASISTENTE", user_id=user.id, tenant_id=tenant_id,
            detail=f"'{prod.name}' en '{names[idx]}': {'suma' if p['mode'] == 'add' else 'reemplazo'} "
                   f"de {p['quantity']} u. (resultado {new}) vía asistente",
            product_name=prod.name, quantity=p["quantity"],
        )
        tdb.commit()
        return f"Listo. «{prod.name}» quedó con {new} u. en «{names[idx]}»."

    if act.action == "product_create":
        stock = [0, 0, 0]
        stock[p["slot"] - 1] = p["quantity"]
        data = ProductCreate(
            code=p["code"], name=p["name"], purchase_price=p["purchase_price"],
            sale_price=p["sale_price"], condition=p["condition"], stock_slots=stock,
        )
        products_router.create_product(data=data, db=tdb, user=user)
        return f"Producto «{p['name']}» creado con {p['quantity']} u. en «{names[p['slot'] - 1]}»."

    if act.action == "appointment_create":
        start = datetime.fromisoformat(p["start_at"])
        data = AppointmentCreate(
            prospect_id=p["prospect_id"],
            start_at=start,
            end_at=start + timedelta(minutes=p["duration_minutes"]),
            address=p.get("address"),
            phone=p.get("phone"),
            observation=p.get("observation"),
        )
        appointments_router.create_appointment(data=data, db=tdb, user=user)
        return f"Cita creada con «{p['prospect_name']}» el {_fmt_local(start)}."

    if act.action == "loan_update":
        kwargs = {k: p[k] for k in ("seller", "phone", "note") if k in p}
        if "due_date" in p:
            kwargs["due_date"] = date.fromisoformat(p["due_date"])
        loans_router.update_loan(loan_id=p["loan_id"], data=LoanUpdate(**kwargs), db=tdb, user=user)
        return f"Préstamo #{p['loan_id']} actualizado."

    if act.action == "loan_return":
        loans_router.return_loan(
            loan_id=p["loan_id"],
            data=LoanReturn(item_id=p["item_id"], returned_qty=p["quantity"], location_in=p["location"]),
            db=tdb, user=user,
        )
        return f"Devueltas {p['quantity']} u. del préstamo #{p['loan_id']} a «{p['location']}»."

    if act.action == "loan_close":
        loan = _get_tenant_loan(tdb, tenant_id, p["loan_id"])
        returned = 0
        for item in list(loan.items):
            if item.pending > 0:
                qty = item.pending
                loans_router.return_loan(
                    loan_id=loan.id,
                    data=LoanReturn(item_id=item.id, returned_qty=qty, location_in=p["location"]),
                    db=tdb, user=user,
                )
                returned += qty
        return f"Préstamo #{loan.id} cerrado: {returned} u. devueltas a «{p['location']}»."

    if act.action == "create_prospect":
        result = _tool_create_prospect(tdb, tenant_id, p, user)
        return f"Prospecto «{p['full_name']}» creado (id {result['id']})."

    raise HTTPException(status_code=400, detail="Acción no soportada")


_PUBLIC_CHAT: ContextVar[bool] = ContextVar("assistant_public_chat", default=False)
_WRITE_TOOLS = {"create_prospect"}


def _run_tool(tdb: Session, tenant_id: int, name: str, args: dict, user: User, pdb: Session | None = None) -> str:
    if (name in _WRITE_TOOLS or name.startswith("propose_")) and _PUBLIC_CHAT.get():
        return json.dumps({"error": "Esta acción no está disponible desde el enlace público."}, ensure_ascii=False)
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
        elif name in _PROPOSE_MAP:
            result = _propose_action(tdb, tenant_id, _PROPOSE_MAP[name], args or {}, user)
        elif name == "search_products":
            result = _tool_search_products(tdb, tenant_id, args or {})
        elif name == "get_prospect_detail":
            result = _tool_get_prospect_detail(tdb, tenant_id, args or {})
        elif name == "list_loans":
            result = _tool_list_loans(tdb, tenant_id, args or {})
        elif name == "get_loan_detail":
            result = _tool_get_loan_detail(tdb, tenant_id, args or {})
        elif name == "list_temporary_storage":
            result = _tool_list_temporary_storage(tdb, tenant_id, args or {})
        elif name == "get_storage_detail":
            result = _tool_get_storage_detail(tdb, tenant_id, args or {})
        elif name == "list_users":
            if getattr(user, "role", "") not in ("admin", "superadmin"):
                result = {"error": "Solo un administrador puede consultar la lista de usuarios"}
            else:
                result = _tool_list_users(pdb, tenant_id, args or {})
        elif name == "get_company_info":
            result = _tool_get_company_info(tdb, tenant_id)
        elif name == "list_notifications":
            result = _tool_list_notifications(tdb, tenant_id, user, args or {})
        elif name == "capture_summary":
            result = _tool_capture_summary(tdb, tenant_id, args or {})
        elif name == "list_audit_events":
            result = _tool_list_audit_events(tdb, tenant_id, args or {})
        elif name == "list_visit_events":
            result = _tool_list_visit_events(tdb, tenant_id, args or {})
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
                    tdb: Session, tenant_id: int, user: User, pdb: Session | None = None) -> str:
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
                               block.get("input") or {}, user, pdb)
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.get("id"),
                "content": output,
            })
        msgs.append({"role": "user", "content": tool_results})
    raise HTTPException(status_code=502, detail="El asistente excedió el máximo de pasos")


def _chat_openai(api_key: str, model: str, system: str, messages: list,
                 tdb: Session, tenant_id: int, user: User, pdb: Session | None = None) -> str:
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
            output = _run_tool(tdb, tenant_id, fn.get("name", ""), args, user, pdb)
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
                 tdb: Session, tenant_id: int, user: User, pdb: Session | None = None) -> str:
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
                tdb, tenant_id, fc.get("name", ""), fc.get("args") or {}, user, pdb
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

    names = _slot_names_for(tdb, user.tenant_id)
    system += (
        "\n\nAlmacenes del cliente: "
        + "; ".join(f"{i + 1} = {n}" for i, n in enumerate(names))
        + ". Al pedir el almacén, usa estos nombres."
    )
    bucket: list = []
    token = _NEW_ACTIONS.set(bucket)
    try:
        if provider == "openai":
            reply = _chat_openai(api_key, model, system, messages, tdb, user.tenant_id, user, db)
        elif provider == "gemini":
            reply = _chat_gemini(api_key, model, system, messages, tdb, user.tenant_id, user, db)
        else:
            reply = _chat_anthropic(api_key, model, system, messages, tdb, user.tenant_id, user, db)
    finally:
        _NEW_ACTIONS.reset(token)
    return {"reply": reply, "model": model, "provider": provider, "pending_actions": bucket}


# ===================== ENLACES PÚBLICOS DEL ASISTENTE =====================
#
# Misma mecánica que los enlaces de la calculadora: el admin crea un enlace
# por dispositivo, el primer equipo que lo abre queda "pending" hasta que el
# administrador lo aprueba. El chat público NO usa sesión: las herramientas
# se ejecutan con la sesión del tenant y el actor es el creador del enlace.

def _load_pending_action(tdb: Session, user: User, action_id: int) -> AssistantPendingAction:
    act = (
        tdb.query(AssistantPendingAction)
        .filter(AssistantPendingAction.id == action_id, AssistantPendingAction.tenant_id == user.tenant_id)
        .first()
    )
    if act is None:
        raise HTTPException(status_code=404, detail="Acción no encontrada")
    if act.user_id != user.id:
        raise HTTPException(status_code=403, detail="Solo quien pidió la acción puede confirmarla")
    if act.status != "pending":
        raise HTTPException(status_code=400, detail="Esta propuesta ya no está pendiente")
    return act


def _mark_action(tdb: Session, action_id: int, status: str, text: str) -> None:
    act = tdb.get(AssistantPendingAction, action_id)
    if act is None:
        return
    act.status = status
    act.result = text[:2000]
    act.resolved_at = datetime.utcnow()
    tdb.commit()


@router.post("/actions/{action_id}/confirm")
def confirm_assistant_action(
    action_id: int,
    tdb: Session = Depends(get_tenant_db),
    user: User = Depends(get_current_user),
):
    act = _load_pending_action(tdb, user, action_id)
    if datetime.utcnow() - act.created_at > ACTION_TTL:
        _mark_action(tdb, action_id, "expired", "Venció sin confirmar")
        raise HTTPException(status_code=400, detail="La propuesta venció. Pide de nuevo la acción.")
    try:
        message = _execute_action(tdb, user, act)
    except HTTPException as exc:
        tdb.rollback()
        _mark_action(tdb, action_id, "failed", str(exc.detail))
        raise
    except Exception as exc:
        tdb.rollback()
        _mark_action(tdb, action_id, "failed", str(exc))
        raise HTTPException(status_code=400, detail=f"No se pudo ejecutar: {exc}")
    _mark_action(tdb, action_id, "done", message)
    return {"ok": True, "message": message}


@router.post("/actions/{action_id}/cancel")
def cancel_assistant_action(
    action_id: int,
    tdb: Session = Depends(get_tenant_db),
    user: User = Depends(get_current_user),
):
    _load_pending_action(tdb, user, action_id)
    _mark_action(tdb, action_id, "cancelled", "Cancelada por el usuario")
    return {"ok": True}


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
        token = _PUBLIC_CHAT.set(True)
        try:
            if provider == "openai":
                reply = _chat_openai(api_key, model, system, messages, tdb, tenant.id, user_ctx, db)
            elif provider == "gemini":
                reply = _chat_gemini(api_key, model, system, messages, tdb, tenant.id, user_ctx, db)
            else:
                reply = _chat_anthropic(api_key, model, system, messages, tdb, tenant.id, user_ctx, db)
        finally:
            _PUBLIC_CHAT.reset(token)
        return {"reply": reply, "model": model, "provider": provider, "tenant_name": tenant.name}
    finally:
        tdb.close()
