"""Inventory Master OS Web - Aplicación principal FastAPI."""
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app import models
from app.config import BASE_DIR, settings
from app.database import Base, SessionLocal, create_tenant_database, default_database_name, engine, slugify
from app.deps import require_valid_license
from app.routers import (
    ai as ai_router,
    appointments,
    assistant,
    audit,
    auth,
    backup,
    capture_admin,
    capture_public,
    calculator as calculator_router,
    dashboard,
    license as license_router,
    loans,
    notifications as notifications_router,
    products,
    prospects,
    reports,
    settings as settings_router,
    superadmin,
    temporary_storage,
    users,
    warehouse_transfers,
)
from app.utils.security import decode_access_token, hash_password
from app.utils import offline_license


def _migrate(db: Session) -> None:
    """Migraciones ligeras para bases existentes sin borrar datos."""
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("users")}
    except Exception:
        return
    if "must_change_password" not in columns:
        default = "1" if engine.dialect.name == "sqlite" else "TRUE"
        db.execute(text(f"ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT {default}"))
        # El admin que ya existía no se ve forzado a cambiar su contraseña.
        db.execute(text("UPDATE users SET must_change_password = 0 WHERE username = :u"), {"u": settings.admin_username})
        db.commit()


def _migrate_tenant_max_users(db: Session) -> None:
    """Agrega la columna max_users a la tabla tenants (limite por proveedor)."""
    if "max_users" not in _table_columns("tenants"):
        db.execute(text("ALTER TABLE tenants ADD COLUMN max_users INTEGER"))
    db.commit()


def _migrate_accept_terms(db: Session) -> None:
    """Agrega las columnas de aceptación de términos a la tabla users."""
    cols = _table_columns("users")
    if "accepted_terms" not in cols:
        default = "0" if engine.dialect.name == "sqlite" else "FALSE"
        db.execute(text(f"ALTER TABLE users ADD COLUMN accepted_terms BOOLEAN NOT NULL DEFAULT {default}"))
    if "accepted_terms_date" not in cols:
        db.execute(text("ALTER TABLE users ADD COLUMN accepted_terms_date TIMESTAMP"))
    db.commit()


def _migrate_user_modules(db: Session) -> None:
    """Agrega la columna modules y capture_token a la tabla users.

    Cada ALTER se commitea de inmediato para no dejar una transacción abierta
    sosteniendo un lock sobre ``users`` (que bloquearía el arranque si otra
    conexión intenta inspeccionar/alterar la tabla).
    """
    if not _table_columns("users"):
        return
    if engine.dialect.name == "postgresql":
        # Postgres admite IF NOT EXISTS: sin inspección previa ni lock largo.
        db.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS modules TEXT"))
        db.commit()
        db.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS capture_token VARCHAR(80)"))
        db.commit()
        db.execute(
            text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "session_close_pending_at TIMESTAMP"
            )
        )
        db.commit()
        return
    if "modules" not in _table_columns("users"):
        db.execute(text("ALTER TABLE users ADD COLUMN modules TEXT"))
        db.commit()
    if "capture_token" not in _table_columns("users"):
        db.execute(text("ALTER TABLE users ADD COLUMN capture_token VARCHAR(80)"))
        db.commit()
    if "session_close_pending_at" not in _table_columns("users"):
        db.execute(text("ALTER TABLE users ADD COLUMN session_close_pending_at TIMESTAMP"))
        db.commit()


def _migrate_tenant_modules(db: Session) -> None:
    """Agrega la columna modules a la tabla tenants (módulos por cliente).

    Cada ALTER se commitea de inmediato para no dejar una transacción abierta
    sosteniendo un lock sobre ``tenants``. También asegura una única vez que
    los clientes existentes antes de existir el módulo ``inventory`` lo
    conserven activo sin pisar cambios futuros del Super Admin.
    """
    cols = _table_columns("tenants")
    if not cols:
        return
    if engine.dialect.name == "postgresql":
        db.execute(text("ALTER TABLE tenants ADD COLUMN IF NOT EXISTS modules TEXT"))
        db.commit()
    elif "modules" not in cols:
        db.execute(text("ALTER TABLE tenants ADD COLUMN modules TEXT"))
        db.commit()

    cols = _table_columns("tenants")
    if "inventory_module_migrated" not in cols:
        default = "0" if engine.dialect.name == "sqlite" else "FALSE"
        db.execute(
            text(
                f"ALTER TABLE tenants ADD COLUMN inventory_module_migrated "
                f"BOOLEAN NOT NULL DEFAULT {default}"
            )
        )
        db.commit()

        from app.schemas import modules_from_raw, modules_to_raw

        for tenant in db.query(models.Tenant).all():
            if tenant.modules is not None:
                mods = modules_from_raw(tenant.modules)
                if "inventory" not in mods:
                    mods = ["inventory", *mods]
                tenant.modules = modules_to_raw(mods)
        db.execute(
            text(
                "UPDATE tenants SET inventory_module_migrated = "
                + ("1" if engine.dialect.name == "sqlite" else "TRUE")
            )
        )
        db.commit()


def _migrate_tenant_calculator_link_limit(db: Session) -> None:
    """Agrega el límite de enlaces públicos de la calculadora por cliente y
    la columna de vigencia ``expires_at`` en ``calculator_links``.

    El valor por defecto del límite es 10 y solo el Super Admin puede modificarlo.
    """
    if _table_columns("tenants"):
        if engine.dialect.name == "postgresql":
            db.execute(
                text(
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS "
                    "calculator_link_limit INTEGER NOT NULL DEFAULT 10"
                )
            )
            db.commit()
        elif "calculator_link_limit" not in _table_columns("tenants"):
            db.execute(
                text(
                    "ALTER TABLE tenants ADD COLUMN calculator_link_limit "
                    "INTEGER NOT NULL DEFAULT 10"
                )
            )
            db.commit()

    if _table_columns("calculator_links"):
        if engine.dialect.name == "postgresql":
            db.execute(
                text(
                    "ALTER TABLE calculator_links ADD COLUMN IF NOT EXISTS "
                    "expires_at TIMESTAMP"
                )
            )
            db.commit()
        elif "expires_at" not in _table_columns("calculator_links"):
            db.execute(
                text("ALTER TABLE calculator_links ADD COLUMN expires_at TIMESTAMP")
            )
            db.commit()

        if "seller_name" not in _table_columns("calculator_links"):
            db.execute(
                text("ALTER TABLE calculator_links ADD COLUMN seller_name VARCHAR(120)")
            )
            db.commit()
        if "kind" not in _table_columns("calculator_links"):
            db.execute(
                text("ALTER TABLE calculator_links ADD COLUMN kind VARCHAR(20) DEFAULT 'calculator'")
            )
            db.commit()

    if _table_columns("users") and "seller_name" not in _table_columns("users"):
        db.execute(text("ALTER TABLE users ADD COLUMN seller_name VARCHAR(120)"))
        db.commit()


def _migrate_tenant_calculator_products(db: Session) -> None:
    """Agrega la casilla y el catálogo JSON de productos personalizados de la
    calculadora en ``tenants`` (solo los define el Super Admin)."""
    if not _table_columns("tenants"):
        return
    cols = _table_columns("tenants")
    new_cols = {
        "calculator_custom_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
        "calculator_products": "TEXT",
    }
    for name, ddl in new_cols.items():
        if name in cols:
            continue
        if engine.dialect.name == "postgresql":
            db.execute(text(f"ALTER TABLE tenants ADD COLUMN IF NOT EXISTS {name} {ddl}"))
        else:
            db.execute(text(f"ALTER TABLE tenants ADD COLUMN {name} {ddl}"))
    db.commit()


def _migrate_tenant_ai(db: Session) -> None:
    """Agrega las columnas de IA (Recepción Inteligente) a la tabla tenants.

    Cada ALTER se commitea de inmediato para no dejar locks sobre ``tenants``.
    """
    if not _table_columns("tenants"):
        return
    cols = _table_columns("tenants")
    migrations = [
        ("ai_enabled", "BOOLEAN DEFAULT FALSE"),
        ("ai_provider", "VARCHAR(20)"),
        ("ai_api_key", "TEXT"),
        ("ai_model", "VARCHAR(120)"),
    ]
    for column, definition in migrations:
        if column in cols:
            continue
        try:
            db.execute(text(f"ALTER TABLE tenants ADD COLUMN {column} {definition}"))
            db.commit()
        except Exception as exc:  # no romper el arranque por una columna
            db.rollback()
            print(f"[AVISO] No se pudo agregar tenants.{column}: {exc}")


def _migrate_settings_warehouses(db: Session) -> None:
    """Agrega las columnas de nombres de almacenes a la tabla settings."""
    if not _table_columns("settings"):
        return
    cols = _table_columns("settings")
    migrations = [
        ("warehouse1_name", "VARCHAR(120)"),
        ("warehouse2_name", "VARCHAR(120)"),
        ("warehouse3_name", "VARCHAR(120)"),
    ]
    for column, definition in migrations:
        if column in cols:
            continue
        try:
            db.execute(text(f"ALTER TABLE settings ADD COLUMN {column} {definition}"))
            db.commit()
        except Exception as exc:
            db.rollback()
            print(f"[AVISO] No se pudo agregar settings.{column}: {exc}")
    try:
        db.execute(text("UPDATE settings SET warehouse1_name = COALESCE(NULLIF(warehouse1_name,''),'Almacén Principal')"))
        db.execute(text("UPDATE settings SET warehouse2_name = COALESCE(NULLIF(warehouse2_name,''),'Vehículo')"))
        db.execute(text("UPDATE settings SET warehouse3_name = COALESCE(NULLIF(warehouse3_name,''),'Almacén Secundario')"))
        db.commit()
    except Exception:
        db.rollback()


def _migrate_drive_per_tenant(db: Session) -> None:
    """Convierte drive_connection a conexión por proveedor (columna tenant_id)."""
    if "drive_connection" not in _table_names():
        return
    if "tenant_id" not in _table_columns("drive_connection"):
        db.execute(text("ALTER TABLE drive_connection ADD COLUMN tenant_id INTEGER"))
        db.commit()
    # La antigua conexión única (id=1) era del Super Admin global (tenant NULL);
    # ya queda así con tenant_id NULL, no requiere migración adicional.
    if engine.dialect.name == "postgresql":
        db.execute(
            text("ALTER TABLE drive_connection DROP CONSTRAINT IF EXISTS ck_drive_connection_single_row")
        )
        db.commit()
    elif engine.dialect.name == "sqlite":
        # SQLite no admite DROP CONSTRAINT; comprobamos si la restricción sigue
        # y, de existir, la quitamos reconstruyendo la tabla.
        row = db.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='drive_connection'"
            )
        ).fetchone()
        if row and row[0] and "ck_drive_connection_single_row" in row[0]:
            _rebuild_drive_connection_sqlite(db)


def _rebuild_drive_connection_sqlite(db: Session) -> None:
    """Reconstruye drive_connection sin la restricción de una sola fila (SQLite)."""
    db.execute(text("CREATE TABLE drive_connection_new ("
                    "id INTEGER NOT NULL PRIMARY KEY, "
                    "tenant_id INTEGER, "
                    "email VARCHAR(255), "
                    "refresh_token TEXT, "
                    "folder_id TEXT, "
                    "folder_name VARCHAR(255), "
                    "connected_at DATETIME, "
                    "UNIQUE (tenant_id))"))
    db.execute(text("INSERT INTO drive_connection_new (id, tenant_id, email, refresh_token, "
                    "folder_id, folder_name, connected_at) "
                    "SELECT id, tenant_id, email, refresh_token, folder_id, folder_name, "
                    "connected_at FROM drive_connection"))
    db.execute(text("DROP TABLE drive_connection"))
    db.execute(text("ALTER TABLE drive_connection_new RENAME TO drive_connection"))
    db.commit()


def _table_columns(table: str) -> set[str]:
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    except Exception:
        return set()


def _table_names() -> set[str]:
    try:
        return {t for t in inspect(engine).get_table_names()}
    except Exception:
        return set()


TENANT_TABLES = ("users", "products", "loans", "audit_logs")


def _migrate_tenant_columns(db: Session) -> None:
    """Agrega la columna tenant_id a las tablas que aún no la tienen."""
    for table in TENANT_TABLES:
        if "tenant_id" not in _table_columns(table):
            db.execute(text(f"ALTER TABLE {table} ADD COLUMN tenant_id INTEGER"))
    db.commit()


def _migrate_roles(db: Session) -> None:
    """Rol 'operador' pasa a llamarse 'user' (superadmin | admin | user)."""
    db.execute(text("UPDATE users SET role = 'user' WHERE role = 'operador'"))
    db.commit()


def _migrate_license_machine_code(db: Session) -> None:
    """Agrega columnas machine_code y last_key ampliado a la tabla licenses."""
    cols = _table_columns("licenses")
    if "machine_code" not in cols:
        db.execute(text("ALTER TABLE licenses ADD COLUMN machine_code VARCHAR(19)"))
    if "last_key" in cols:
        # Ampliar last_key a 500 caracteres para soportar claves offline (LIC....)
        if engine.dialect.name == "sqlite":
            row = db.execute(
                text("SELECT sql FROM sqlite_master WHERE type='table' AND name='licenses'")
            ).first()
            if row and "VARCHAR(20)" in (row[0] or ""):
                db.execute(
                    text(
                        """
                        CREATE TABLE licenses_new (
                            id INTEGER NOT NULL PRIMARY KEY,
                            is_active BOOLEAN NOT NULL DEFAULT 0,
                            activated_at TIMESTAMP,
                            expires_at DATE,
                            last_key VARCHAR(500),
                            machine_code VARCHAR(19)
                        );
                        INSERT INTO licenses_new (id, is_active, activated_at, expires_at, last_key, machine_code)
                        SELECT id, is_active, activated_at, expires_at, last_key, machine_code FROM licenses;
                        DROP TABLE licenses;
                        ALTER TABLE licenses_new RENAME TO licenses;
                        """
                    )
                )
        else:
            db.execute(text("ALTER TABLE licenses ALTER COLUMN last_key TYPE VARCHAR(500)"))
    db.commit()


def _migrate_loan_location_out(db: Session) -> None:
    """Agrega la columna location_out a la tabla loans (stock por ubicación)."""
    if "location_out" not in _table_columns("loans"):
        db.execute(text("ALTER TABLE loans ADD COLUMN location_out VARCHAR(255)"))
        db.commit()


def _migrate_loan_items(db: Session) -> None:
    """Migra los préstamos de 1 producto a un préstamo con N ítems.

    La tabla loan_items ya fue creada por Base.metadata.create_all. Para los
    préstamos existentes (y los restaurados desde respaldos antiguos) se crea
    un ítem por fila a partir de las columnas legacy de la tabla loans. Es
    idempotente: solo procesa préstamos que aún no tienen ítems.
    """
    cols = _table_columns("loan_items")
    if not cols or "loan_id" not in cols:
        return
    loan_cols = _table_columns("loans")
    if "product_id" not in loan_cols or "product_name" not in loan_cols:
        return
    db.execute(
        text(
            """
            INSERT INTO loan_items (loan_id, product_id, product_name, quantity, returned_qty, location_out)
            SELECT l.id, l.product_id, l.product_name, l.quantity, l.returned_qty, l.location_out
            FROM loans l
            WHERE l.product_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM loan_items li WHERE li.loan_id = l.id)
            """
        )
    )
    db.commit()


def _migrate_user_active_session(db: Session) -> None:
    """Agrega las columnas de sesión única a la tabla users."""
    cols = _table_columns("users")
    if "active_session" not in cols:
        db.execute(text("ALTER TABLE users ADD COLUMN active_session VARCHAR(64)"))
    if "session_expires_at" not in cols:
        db.execute(text("ALTER TABLE users ADD COLUMN session_expires_at TIMESTAMP"))
    db.commit()


def _migrate_user_subscription(db: Session) -> None:
    """Agrega la suscripción por usuario (30 días) a la tabla users.

    Los usuarios creados ANTES de este cambio (sin vigencia) reciben 30 días a
    partir de hoy. El Super Admin queda exento: su suscripción va a NULL y
    nunca bloquea.
    """
    cols = _table_columns("users")
    if "subscription_expires_at" not in cols:
        db.execute(text("ALTER TABLE users ADD COLUMN subscription_expires_at DATE"))
        db.commit()

    start = date.today() + timedelta(days=settings.subscription_days)
    pending = (
        db.query(models.User)
        .filter(
            models.User.role != "superadmin",
            models.User.subscription_expires_at.is_(None),
        )
        .all()
    )
    for u in pending:
        u.subscription_expires_at = start
    if pending:
        db.commit()


def _migrate_tenant_subscription(db: Session) -> None:
    """Agrega la licencia a nivel de cliente (tenants).

    Corre DESPUÉS de _migrate_user_subscription y de la creación del primer
    tenant. Hereda el vencimiento máximo de los usuarios del cliente (así no
    cambia fechas ya vigentes); si el cliente no tiene usuarios (DB nueva),
    queda la suscripción por defecto de 30 días.
    """
    cols = _table_columns("tenants")
    if "subscription_expires_at" not in cols:
        db.execute(text("ALTER TABLE tenants ADD COLUMN subscription_expires_at DATE"))
        db.commit()

    fallback = date.today() + timedelta(days=settings.subscription_days)
    pending = (
        db.query(models.Tenant)
        .filter(models.Tenant.subscription_expires_at.is_(None))
        .all()
    )
    for tnt in pending:
        row = (
            db.query(models.User.subscription_expires_at)
            .filter(models.User.tenant_id == tnt.id)
            .order_by(models.User.subscription_expires_at.desc())
            .first()
        )
        tnt.subscription_expires_at = row[0] if row and row[0] else fallback
    if pending:
        db.commit()


def _migrate_tenant_database_name(db: Session) -> None:
    """Agrega tenants.database_name y asigna un nombre único a cada cliente.

    Cada cliente tiene su PROPIA base de datos de negocio; este nombre la
    identifica en el servidor PostgreSQL (o el archivo SQLite en desarrollo).
    """
    if "database_name" not in _table_columns("tenants"):
        db.execute(text("ALTER TABLE tenants ADD COLUMN database_name VARCHAR(80)"))
        db.commit()
    for tnt in db.query(models.Tenant).all():
        if tnt.database_name:
            continue
        candidate = slugify(tnt.name) or default_database_name(tnt.id)
        base = candidate
        i = 1
        while (
            db.query(models.Tenant)
            .filter(models.Tenant.database_name == candidate, models.Tenant.id != tnt.id)
            .first()
        ):
            i += 1
            candidate = f"{base}_{i}"
        tnt.database_name = candidate
    db.commit()


def _migrate_product_stock_locations(db: Session) -> None:
    """Siembra/valida el stock por ubicación de los productos.

    - Productos sin filas de ubicación (creados antes del cambio): se crea una
      fila ("Principal" o su location1) con su stock total.
    - Productos con filas: se reconcilia products.stock = suma(filas).

    Debe correrse DESPUÉS de _backfill_tenant: hereda el tenant de las filas de
    stock que quedaron sin asignar y evita recrear filas ya existentes cuando el
    producto cambió de tenant (el UNIQUE de la tabla es (product_id, location)).
    """
    from app.utils import locations as loc_utils

    # Las filas sin tenant heredan el de su producto (productos recién asignados).
    db.execute(
        text(
            "UPDATE product_stock_locations SET tenant_id = "
            "(SELECT products.tenant_id FROM products "
            " WHERE products.id = product_stock_locations.product_id) "
            "WHERE tenant_id IS NULL"
        )
    )
    # Filas de productos que ya no existen (borrados por fusión de duplicados).
    db.execute(
        text(
            "DELETE FROM product_stock_locations "
            "WHERE product_id NOT IN (SELECT id FROM products)"
        )
    )
    db.commit()

    products = db.query(models.Product).all()
    for p in products:
        loc_utils.ensure_seed(db, p)
        loc_utils.reconcile_stock(db, p)
    db.commit()


def _get_or_create_first_tenant(db: Session) -> models.Tenant:
    tenant = db.query(models.Tenant).order_by(models.Tenant.id).first()
    if tenant is None:
        tenant = models.Tenant(
            name=settings.default_tenant_name,
            database_name=slugify(settings.default_tenant_name) or "im_cliente",
            # El primer cliente nace con la suscripción por defecto.
            subscription_expires_at=date.today() + timedelta(days=settings.subscription_days),
        )
        db.add(tenant)
        db.commit()
        db.refresh(tenant)
        if not tenant.database_name:
            tenant.database_name = default_database_name(tenant.id)
            db.commit()
    return tenant


def _backfill_tenant(db: Session, tenant_id: int) -> None:
    """Asigna el tenant principal a los datos existentes (los superadmins no).

    IMPORTANTE: debe correrse ANTES de _ensure_superadmin. Si se corre después,
    el superadmin (tenant_id=NULL) quedaría asignado al tenant principal y ya no
    sería un usuario global.

    Los productos sin tenant que ya tienen un gemelo con el mismo código en el
    tenant destino se FUSIONAN en lugar de romper la unicidad: se suma su stock
    al gemelo y se eliminan (junto con sus stock locations).
    """
    orphans = db.execute(
        text(
            "SELECT p.id, p.code, p.stock FROM products p "
            "WHERE p.tenant_id IS NULL "
            "AND EXISTS (SELECT 1 FROM products g "
            "            WHERE g.tenant_id = :tid AND g.code = p.code)"
        ),
        {"tid": tenant_id},
    ).fetchall()
    for pid, _code, stock in orphans:
        db.execute(
            text(
                "UPDATE products SET stock = stock + :s "
                "WHERE tenant_id = :tid AND code = :c"
            ),
            {"s": stock or 0, "tid": tenant_id, "c": _code},
        )
        db.execute(text("DELETE FROM product_stock_locations WHERE product_id = :pid"), {"pid": pid})
        db.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": pid})
    db.commit()

    for table in TENANT_TABLES:
        db.execute(
            text(f"UPDATE {table} SET tenant_id = :tid WHERE tenant_id IS NULL"),
            {"tid": tenant_id},
        )
    db.commit()


def _migrate_product_condition(db: Session) -> None:
    """Agrega la columna condition a la tabla products (buen_estado | incompleto | usado)."""
    if "condition" not in _table_columns("products"):
        db.execute(
            text("ALTER TABLE products ADD COLUMN condition VARCHAR(30) DEFAULT 'buen_estado'")
        )
        db.commit()


def _migrate_products_unique(db: Session) -> None:
    """Reemplaza el UNIQUE global de code por un UNIQUE compuesto (tenant_id, code).

    PostgreSQL: DROP del índice UNIQUE ix_products_code (o constraint) + ADD.
    SQLite: reconstruye la tabla (no se pueden quitar índices UNIQUE existentes).
    """
    dialect = engine.dialect.name
    if dialect == "postgresql":
        has_constraint = db.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = 'products_code_key'")
        ).first()
        if has_constraint:
            db.execute(text("ALTER TABLE products DROP CONSTRAINT products_code_key"))
        has_unique_idx = db.execute(
            text(
                "SELECT 1 FROM pg_indexes "
                "WHERE indexname = 'ix_products_code' AND indexdef ILIKE '%UNIQUE%'"
            )
        ).first()
        if has_unique_idx:
            db.execute(text("DROP INDEX IF EXISTS ix_products_code"))
        has_composite = db.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = 'uq_products_tenant_code'")
        ).first()
        if not has_composite:
            db.execute(
                text("ALTER TABLE products ADD CONSTRAINT uq_products_tenant_code UNIQUE (tenant_id, code)")
            )
        db.commit()
    elif dialect == "sqlite":
        row = db.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'ix_products_code'")
        ).first()
        current_idx = (row[0] if row else "") or ""
        if "UNIQUE" not in current_idx.upper():
            return  # ya es un índice normal (migración ya aplicada)
        db.execute(
            text(
                """
                CREATE TABLE products_new (
                    id INTEGER NOT NULL PRIMARY KEY,
                    tenant_id INTEGER,
                    code VARCHAR(50),
                    name VARCHAR(255),
                    stock INTEGER,
                    purchase_price NUMERIC(12, 2),
                    sale_price NUMERIC(12, 2),
                    location1 VARCHAR(255),
                    location2 VARCHAR(255),
                    location3 VARCHAR(255),
                    condition VARCHAR(30) DEFAULT 'buen_estado',
                    created_at DATETIME,
                    updated_at DATETIME,
                    UNIQUE (tenant_id, code)
                )
                """
            )
        )
        db.execute(
            text(
                """
                INSERT INTO products_new
                    (id, tenant_id, code, name, stock, purchase_price, sale_price,
                     location1, location2, location3, condition, created_at, updated_at)
                SELECT id, tenant_id, code, name, stock, purchase_price, sale_price,
                       location1, location2, location3, condition, created_at, updated_at
                FROM products
                """
            )
        )
        db.execute(text("DROP TABLE products"))
        db.execute(text("ALTER TABLE products_new RENAME TO products"))
        db.execute(text("CREATE INDEX ix_products_name ON products (name)"))
        db.execute(text("CREATE INDEX ix_products_code ON products (code)"))
        db.commit()


def _migrate_ensure_tenant_indexes(db: Session) -> None:
    for table in TENANT_TABLES:
        db.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)"))
    db.commit()


def _migrate_settings_per_tenant(db: Session) -> None:
    """Convierte 'settings' (1 fila global) a configuración por cliente (tenant).

    Mantiene la fila global (tenant_id NULL, Super Admin) como plantilla y crea
    una fila por tenant copiando nombre/logo/umbral existentes.
    """
    cols = _table_columns("settings")
    if "tenant_id" not in cols:
        db.execute(text("ALTER TABLE settings ADD COLUMN tenant_id INTEGER"))
        db.commit()
    if engine.dialect.name == "postgresql":
        db.execute(
            text("ALTER TABLE settings DROP CONSTRAINT IF EXISTS ck_settings_single_row")
        )
        db.commit()
    elif engine.dialect.name == "sqlite":
        row = db.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='settings'")
        ).fetchone()
        if row and row[0] and "ck_settings_single_row" in row[0]:
            db.execute(text("CREATE TABLE settings_new ("
                            "id INTEGER NOT NULL PRIMARY KEY, "
                            "tenant_id INTEGER, "
                            "company_name VARCHAR(120), "
                            "logo_path TEXT, "
                            "low_stock_threshold INTEGER)"))
            db.execute(text("INSERT INTO settings_new (id, tenant_id, company_name, logo_path, "
                            "low_stock_threshold) "
                            "SELECT id, tenant_id, company_name, logo_path, low_stock_threshold FROM settings"))
            db.execute(text("DROP TABLE settings"))
            db.execute(text("ALTER TABLE settings_new RENAME TO settings"))
            db.commit()
    # Fila global (plantilla del Super Admin) y una fila por tenant.
    global_setting = db.query(models.Setting).filter(models.Setting.tenant_id.is_(None)).order_by(models.Setting.id).first()
    if global_setting is None:
        global_setting = models.Setting(
            company_name="Mi Empresa",
            low_stock_threshold=settings.low_stock_threshold,
        )
        db.add(global_setting)
        db.commit()
        db.refresh(global_setting)
    tenant_ids = [r[0] for r in db.execute(text("SELECT id FROM tenants")).all()]
    for tid in tenant_ids:
        if not db.query(models.Setting).filter(models.Setting.tenant_id == tid).first():
            db.add(
                models.Setting(
                    tenant_id=tid,
                    company_name=global_setting.company_name,
                    logo_path=global_setting.logo_path,
                    low_stock_threshold=global_setting.low_stock_threshold,
                )
            )
    db.commit()


def _ensure_tenant_indexes(db: Session) -> None:
    for table in TENANT_TABLES:
        db.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)"))
    db.commit()


def _ensure_superadmin(db: Session) -> None:
    if settings.superadmin_username == settings.admin_username:
        return  # mismo usuario: el admin principal ya es el superadmin global
    user = db.query(models.User).filter(models.User.username == settings.superadmin_username).first()
    if user is not None:
        # El Super Admin es GLOBAL: nunca pertenece a un proveedor. El backfill
        # de tenants corre antes y podría haberle asignado el tenant principal.
        user.role = "superadmin"
        if user.tenant_id is not None:
            user.tenant_id = None
            db.commit()
        return
    db.add(
        models.User(
            username=settings.superadmin_username,
            email=settings.superadmin_email,
            password_hash=hash_password(settings.superadmin_password),
            role="superadmin",
            tenant_id=None,
            must_change_password=True,
        )
    )
    db.commit()


def init_db() -> None:
    """Crea las tablas de la PLATAFORMA y prepara la base de cada cliente.

    - Plataforma (una sola base): tenants, users, licenses, used_license_keys,
      drive_connection y platform_audit_logs.
    - Negocio: UNA base por cliente (se crea/verifica al final).
    """
    Base.metadata.create_all(bind=engine)
    db: Session = SessionLocal()
    try:
        _migrate(db)
        _migrate_roles(db)
        _migrate_license_machine_code(db)
        _migrate_accept_terms(db)
        _migrate_user_modules(db)
        _migrate_tenant_modules(db)
        _migrate_tenant_calculator_link_limit(db)
        _migrate_tenant_calculator_products(db)
        _migrate_tenant_ai(db)
        _migrate_settings_warehouses(db)
        _migrate_tenant_max_users(db)
        _migrate_drive_per_tenant(db)
        _migrate_user_active_session(db)
        _migrate_user_subscription(db)
        # database_name debe existir ANTES de cualquier consulta ORM a Tenant
        # (el modelo ya la incluye y la tabla puede no tenerla aún).
        _migrate_tenant_database_name(db)
        _migrate_tenant_subscription(db)

        # Cliente principal
        first_tenant = _get_or_create_first_tenant(db)

        _ensure_superadmin(db)

        # Usuario administrador del cliente principal
        if not db.query(models.User).filter(models.User.username == settings.admin_username).first():
            db.add(
                models.User(
                    username=settings.admin_username,
                    email=settings.admin_email,
                    password_hash=hash_password(settings.admin_password),
                    role="admin",
                    tenant_id=first_tenant.id,
                    must_change_password=False,
                    subscription_expires_at=date.today() + timedelta(days=settings.subscription_days),
                )
            )

        # Fila de licencia
        lic = db.get(models.License, 1)
        if lic is None:
            lic = models.License(id=1, is_active=False)
            db.add(lic)
        # Calcular y almacenar el código de activación de máquina UNA sola vez.
        # Render free cambia de instancia entre reinicios; si no se guarda en la
        # BD, el código puede cambiar y las licencias offline dejarían de
        # funcionar. Al guardarlo se usa siempre el mismo valor.
        if not lic.machine_code:
            lic.machine_code = offline_license.get_activation_code()

        db.commit()
    finally:
        db.close()

    # Crear/verificar la base de datos de negocio EXCLUSIVA de cada cliente.
    _ensure_tenant_databases()


def _tenant_table_columns(tenant_engine, table: str) -> set[str]:
    try:
        return {c["name"] for c in inspect(tenant_engine).get_columns(table)}
    except Exception:
        return set()


# Columnas agregadas a tablas de negocio DESPUÉS de su creación inicial.
# create_all solo crea tablas nuevas, no columnas: aquí se aplican a clientes
# ya existentes de forma idempotente. Formato: (tabla, columna, definición SQL).
TENANT_COLUMN_MIGRATIONS = [
    ("appointment_closures", "has_budget", "VARCHAR(20)"),
    ("appointment_closures", "is_decision_maker", "VARCHAR(30)"),
    ("appointment_closures", "close_probability", "INTEGER"),
    ("appointment_closures", "monthly_value", "NUMERIC(14, 2)"),
    ("appointment_closures", "setup_value", "NUMERIC(14, 2)"),
    ("appointment_closures", "lost_reason", "VARCHAR(40)"),
    ("appointment_closures", "lost_reason_detail", "TEXT"),
    ("prospects", "occupation", "VARCHAR(120)"),
    ("prospects", "prospector_name", "VARCHAR(120)"),
    ("temporary_storage_items", "description", "VARCHAR(255)"),
    ("temporary_storage_items", "pallets", "INTEGER DEFAULT 0"),
    ("settings", "warehouse1_name", "VARCHAR(120)"),
    ("settings", "warehouse2_name", "VARCHAR(120)"),
    ("settings", "warehouse3_name", "VARCHAR(120)"),
    ("settings", "itbis_rate", "NUMERIC(5, 2) DEFAULT 18"),
    ("settings", "currency", "VARCHAR(10) DEFAULT 'DOP'"),
    ("settings", "assistant_provider", "VARCHAR(20)"),
    ("settings", "assistant_api_key", "TEXT"),
    ("settings", "assistant_model", "VARCHAR(120)"),
    ("settings", "anthropic_api_key", "TEXT"),
    ("settings", "anthropic_model", "VARCHAR(120)"),
    ("visit_events", "approved", "BOOLEAN DEFAULT FALSE"),
    ("visit_events", "approved_by", "INTEGER"),
    ("visit_events", "approved_at", "TIMESTAMP"),
    ("visit_events", "source", "VARCHAR(20) DEFAULT 'calculadora'"),
]


def _migrate_tenant_columns(tenant_engine) -> None:
    """Agrega columnas nuevas a tablas de negocio de un cliente ya existente."""
    for table, column, definition in TENANT_COLUMN_MIGRATIONS:
        cols = _tenant_table_columns(tenant_engine, table)
        if not cols or column in cols:
            continue
        try:
            with tenant_engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
        except Exception as exc:  # no romper el arranque por una columna
            print(f"[AVISO] No se pudo agregar {table}.{column}: {exc}")


def _ensure_tenant_databases() -> None:
    """Crea (si falta) el esquema de negocio de cada cliente.

    Idempotente: si la base ya existe y tiene el esquema, no hace nada.
    Además aplica las tablas nuevas a clientes ya creados (create_tenant_database
    solo siembra el esquema cuando falta 'products'): el create_all de más abajo
    agrega únicamente las tablas que aún no existen, sin tocar datos.
    """
    from app.database import BaseBusiness, get_tenant_engine

    db: Session = SessionLocal()
    try:
        for tenant in db.query(models.Tenant).all():
            if not tenant.database_name:
                tenant.database_name = slugify(tenant.name) or default_database_name(tenant.id)
                db.commit()
            try:
                create_tenant_database(tenant)
                tenant_engine = get_tenant_engine(tenant)
                # Agrega tablas de módulos nuevos en clientes ya existentes.
                BaseBusiness.metadata.create_all(bind=tenant_engine)
                # Agrega columnas nuevas a tablas ya existentes.
                _migrate_tenant_columns(tenant_engine)
                # Siembra los 3 slots de almacén en productos existentes.
                try:
                    from sqlalchemy.orm import sessionmaker
                    from app.utils import locations as loc_utils
                    from app import models as _m

                    SessionT = sessionmaker(bind=tenant_engine)
                    s = SessionT()
                    try:
                        for p in s.query(_m.Product).all():
                            loc_utils.ensure_seed(s, p)
                            loc_utils.reconcile_stock(s, p)
                        s.commit()
                    finally:
                        s.close()
                except Exception as exc:
                    print(f"[AVISO] seed slots: {exc}")
            except Exception as exc:  # no romper el arranque por un cliente
                print(
                    f"[AVISO] No se pudo preparar la base de datos del cliente "
                    f"'{tenant.name}' ({tenant.database_name}): {exc}"
                )
    finally:
        db.close()


scheduler = BackgroundScheduler()


def schedule_backup_job() -> None:
    from app.services import backup as backup_service

    hour, minute = settings.backup_hour.split(":")
    scheduler.add_job(
        _run_scheduled_backup,
        trigger="cron",
        hour=int(hour),
        minute=int(minute),
        id="daily_backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Recordatorios de citas: revisa cada minuto si toca enviar alguno.
    scheduler.add_job(
        _run_appointment_reminders,
        trigger="interval",
        minutes=1,
        id="appointment_reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Alertas diarias (vencimientos del negocio + licencia por vencer):
    # 12:00 UTC ≈ 8:00 AM hora República Dominicana.
    scheduler.add_job(
        _run_daily_alerts,
        trigger="cron",
        hour=12,
        minute=0,
        id="daily_alerts",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    if not scheduler.running:
        scheduler.start()


def _run_scheduled_backup() -> None:
    from app.services import backup as backup_service

    db: Session = SessionLocal()
    try:
        # Plataforma + una copia por CADA cliente (bases separadas).
        backups = backup_service.create_all_backups(db)
        backup_service.cleanup_old_backups()
        if settings.google_drive_auto_upload:
            from app.services import gdrive

            if gdrive.active_mode(db, None):
                for _label, path, _kind in backups:
                    try:
                        gdrive.upload_file(path, db, None)
                    except Exception:
                        pass  # la copia local ya está a salvo; Drive se reintenta al día siguiente
    finally:
        db.close()


def _run_appointment_reminders() -> None:
    """Dispara los recordatorios de citas vencidos en la base de cada cliente."""
    from app.database import get_tenant_engine

    db: Session = SessionLocal()
    try:
        tenants = [t for t in db.query(models.Tenant).all() if t.database_name]
    finally:
        db.close()

    now = datetime.utcnow()
    for tenant in tenants:
        try:
            engine = get_tenant_engine(tenant)
            with Session(engine) as tdb:
                due = (
                    tdb.query(models.AppointmentReminder)
                    .filter(
                        models.AppointmentReminder.sent.is_(False),
                        models.AppointmentReminder.fire_at <= now,
                    )
                    .all()
                )
                for reminder in due:
                    appt = (
                        tdb.query(models.Appointment)
                        .filter(models.Appointment.id == reminder.appointment_id)
                        .first()
                    )
                    reminder.sent = True
                    reminder.sent_at = now
                    if appt is None or appt.status in ("cancelada", "completada"):
                        continue
                    prospect = (
                        tdb.query(models.Prospect)
                        .filter(models.Prospect.id == appt.prospect_id)
                        .first()
                    )
                    name = prospect.full_name if prospect else f"Prospecto #{appt.prospect_id}"
                    if reminder.minutes_before >= 60:
                        label = f"{reminder.minutes_before // 60} h"
                    else:
                        label = f"{reminder.minutes_before} min"
                    tdb.add(
                        models.Notification(
                            tenant_id=tenant.id,
                            user_id=appt.user_id,
                            kind="RECORDATORIO_CITA",
                            title=f"Cita en {label}",
                            body=f"{name} · {appt.start_at.strftime('%d/%m/%Y %H:%M')}",
                            entity="appointment",
                            entity_id=appt.id,
                        )
                    )
                tdb.commit()
        except Exception as exc:  # no romper el scheduler por un cliente
            print(f"[AVISO] Recordatorios de '{tenant.name}' fallaron: {exc}")


def _run_daily_alerts() -> None:
    """Alertas diarias por cliente: vencimientos del negocio + licencia.

    Crea notificaciones (campana) una sola vez al día por tipo de alerta.
    Negocio: préstamos vencidos/por vencer, recepciones por vencer, citas de
    mañana y ventas pendientes de aprobación. Licencia: recordatorio de pago
    cuando quedan 7 días o menos (o ya venció), dirigido al usuario afectado.
    """
    from app.database import get_tenant_engine

    today = date.today()
    day_start = datetime(today.year, today.month, today.day)
    in_3_days = today + timedelta(days=3)

    db: Session = SessionLocal()
    try:
        tenants = [t for t in db.query(models.Tenant).all() if t.database_name and t.is_active]

        # --- Licencia/suscripción (base de plataforma) ---
        license_alerts: dict[int, list[tuple[int, str, str, str]]] = {}
        users = (
            db.query(models.User)
            .filter(
                models.User.is_active.is_(True),
                models.User.subscription_expires_at.isnot(None),
                models.User.subscription_expires_at <= today + timedelta(days=7),
            )
            .all()
        )
        for u in users:
            if u.tenant_id is None:
                continue
            days_left = (u.subscription_expires_at - today).days
            if days_left < 0:
                kind = "LICENCIA_VENCIDA"
                title = "Suscripción vencida"
                body = (
                    f"Tu suscripción venció hace {abs(days_left)} día(s). "
                    "Regulariza el pago para recuperar el acceso."
                )
            elif days_left == 0:
                kind = "LICENCIA_POR_VENCER"
                title = "Suscripción vence hoy"
                body = "Tu suscripción vence hoy. Realiza el pago para no perder acceso."
            else:
                kind = "LICENCIA_POR_VENCER"
                title = f"Suscripción vence en {days_left} día(s)"
                body = (
                    f"Quedan {days_left} día(s) de suscripción. "
                    "Realiza el pago para evitar la suspensión del servicio."
                )
            license_alerts.setdefault(u.tenant_id, []).append((u.id, kind, title, body))
    finally:
        db.close()

    for tenant in tenants:
        try:
            engine = get_tenant_engine(tenant)
            with Session(engine) as tdb:
                alerts: list[tuple[str, str, str, int | None]] = []

                # Préstamos vencidos y por vencer (3 días)
                loans = (
                    tdb.query(models.Loan)
                    .filter(
                        models.Loan.tenant_id == tenant.id,
                        models.Loan.due_date <= in_3_days,
                    )
                    .all()
                )
                pending = [l for l in loans if not l.completed]
                overdue = [l for l in pending if l.due_date < today]
                due_soon = [l for l in pending if today <= l.due_date <= in_3_days]
                if overdue:
                    alerts.append((
                        "ALERTA_PRESTAMOS_VENCIDOS",
                        f"{len(overdue)} préstamo(s) vencido(s)",
                        "Hay mercancía en préstamos con fecha límite pasada. Revisa el módulo de Préstamos.",
                        None,
                    ))
                if due_soon:
                    alerts.append((
                        "ALERTA_PRESTAMOS_POR_VENCER",
                        f"{len(due_soon)} préstamo(s) vencen en 3 días",
                        "Revisa los préstamos próximos a vencer en el módulo de Préstamos.",
                        None,
                    ))

                # Recepciones de mercancía vencidas / por vencer
                storages = (
                    tdb.query(models.TemporaryStorage)
                    .filter(
                        models.TemporaryStorage.tenant_id == tenant.id,
                        models.TemporaryStorage.status.in_(["recibido", "almacenado"]),
                        models.TemporaryStorage.deadline_date <= in_3_days,
                    )
                    .all()
                )
                st_overdue = [s for s in storages if s.deadline_date < today]
                st_soon = [s for s in storages if today <= s.deadline_date <= in_3_days]
                if st_overdue:
                    alerts.append((
                        "ALERTA_RECEPCIONES_VENCIDAS",
                        f"{len(st_overdue)} recepción(es) vencida(s)",
                        "Hay mercancía de terceros con fecha límite pasada. Revisa Recepción de Mercancía.",
                        None,
                    ))
                if st_soon:
                    alerts.append((
                        "ALERTA_RECEPCIONES_POR_VENCER",
                        f"{len(st_soon)} recepción(es) vencen en 3 días",
                        "Revisa las recepciones próximas a vencer en Recepción de Mercancía.",
                        None,
                    ))

                # Citas de mañana
                tomorrow = today + timedelta(days=1)
                appts_tomorrow = (
                    tdb.query(models.Appointment)
                    .filter(
                        models.Appointment.tenant_id == tenant.id,
                        models.Appointment.status.in_(["programada", "confirmada", "en_proceso"]),
                        models.Appointment.start_at >= datetime.combine(tomorrow, datetime.min.time()),
                        models.Appointment.start_at < datetime.combine(tomorrow + timedelta(days=1), datetime.min.time()),
                    )
                    .count()
                )
                if appts_tomorrow:
                    alerts.append((
                        "ALERTA_CITAS_MANANA",
                        f"{appts_tomorrow} cita(s) mañana",
                        "Tienes citas programadas para mañana en el calendario.",
                        None,
                    ))

                # Ventas de la calculadora pendientes de aprobación
                pending_sales = (
                    tdb.query(models.VisitEvent)
                    .filter(
                        models.VisitEvent.tenant_id == tenant.id,
                        models.VisitEvent.result == "compra",
                        models.VisitEvent.approved.is_(False),
                    )
                    .count()
                )
                if pending_sales:
                    alerts.append((
                        "ALERTA_VENTAS_PENDIENTES",
                        f"{pending_sales} venta(s) pendiente(s) de aprobación",
                        "Hay compras registradas en la calculadora esperando aprobación en Reporte Mensual.",
                        None,
                    ))

                # Inserta solo las alertas que aún no se enviaron hoy
                for kind, title, body, uid in alerts:
                    exists = (
                        tdb.query(models.Notification.id)
                        .filter(
                            models.Notification.tenant_id == tenant.id,
                            models.Notification.kind == kind,
                            models.Notification.created_at >= day_start,
                        )
                        .first()
                    )
                    if exists:
                        continue
                    tdb.add(models.Notification(
                        tenant_id=tenant.id,
                        user_id=uid,
                        kind=kind,
                        title=title,
                        body=body,
                    ))

                # Alertas de licencia dirigidas a cada usuario
                for uid, kind, title, body in license_alerts.get(tenant.id, []):
                    exists = (
                        tdb.query(models.Notification.id)
                        .filter(
                            models.Notification.tenant_id == tenant.id,
                            models.Notification.user_id == uid,
                            models.Notification.kind == kind,
                            models.Notification.created_at >= day_start,
                        )
                        .first()
                    )
                    if exists:
                        continue
                    tdb.add(models.Notification(
                        tenant_id=tenant.id,
                        user_id=uid,
                        kind=kind,
                        title=title,
                        body=body,
                    ))

                tdb.commit()
        except Exception as exc:  # no romper el scheduler por un cliente
            print(f"[AVISO] Alertas diarias de '{tenant.name}' fallaron: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    schedule_backup_job()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


class TermsAcceptanceMiddleware:
    """Bloqueo global para usuarios que no han aceptado los términos legales.

    Middleware ASGI puro: cubre TODAS las rutas /api/* actuales y futuras en un
    único punto, sin depender de que cada router recuerde la dependencia. Solo
    quedan exentas las llamadas imprescindibles antes de aceptar: login,
    recuperación de cuenta, perfil, la propia aceptación, health-check,
    documentación y el flujo OAuth de Drive (que se valida por otros medios).
    """

    EXEMPT_PATHS = (
        "/api/health",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/me",
        "/api/auth/forgot-password",
        "/api/auth/reset-password",
        "/api/auth/accept-terms",
        "/api/backup/drive/oauth",
        "/docs",
        "/redoc",
        "/openapi.json",
    )

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] != "OPTIONS":
            path = scope["path"]
            exempt = any(path == p or path.startswith(p + "/") for p in self.EXEMPT_PATHS)
            if path.startswith("/api/") and not exempt:
                # Solo se bloquea a quien está AUTENTICADO y aún no aceptó.
                # Sin token o con token inválido no se toca: el 401 lo pone la
                # dependencia de autenticación de cada ruta.
                if self._authenticated_without_terms(scope):
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "detail": {
                                "code": "TERMS_NOT_ACCEPTED",
                                "message": (
                                    "Debes leer y aceptar los Términos y Condiciones "
                                    "y la Política de Privacidad para usar el sistema."
                                ),
                            }
                        },
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)

    def _authenticated_without_terms(self, scope) -> bool:
        """True solo con un token válido de un usuario activo que NO ha aceptado."""
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return False
        payload = decode_access_token(auth[len("Bearer "):].strip())
        if not payload or not payload.get("sub"):
            return False
        db: Session = SessionLocal()
        try:
            user = db.get(models.User, int(payload["sub"]))
            return user is not None and user.is_active and not user.accepted_terms
        except Exception:
            return False
        finally:
            db.close()


app = FastAPI(
    title="Inventory Master OS Web",
    description="Sistema de inventario con préstamos y licencias",
    version="2.0.0",
    lifespan=lifespan,
)

# El bloqueo por términos corre por DENTRO de CORS: registrado primero, CORS
# queda como capa más externa y los preflight OPTIONS no tocan la base de datos.
app.add_middleware(TermsAcceptanceMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==== Rutas de la API ====
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(license_router.router)
app.include_router(settings_router.router)
app.include_router(superadmin.router)

# Rutas de negocio bloqueadas si la licencia no está activa
business_deps = [Depends(require_valid_license)]
app.include_router(products.router, dependencies=business_deps)
app.include_router(loans.router, dependencies=business_deps)
app.include_router(dashboard.router, dependencies=business_deps)
app.include_router(reports.router, dependencies=business_deps)
app.include_router(temporary_storage.router, dependencies=business_deps)
app.include_router(prospects.router, dependencies=business_deps)
app.include_router(appointments.router, dependencies=business_deps)
app.include_router(notifications_router.router, dependencies=business_deps)
app.include_router(capture_admin.router, dependencies=business_deps)
# El router público de captación (tablet) NO usa license/JWT: se autentica con
# el token de jornada del propio endpoint.
app.include_router(capture_public.router)
# Enlaces públicos de la calculadora: la gestión (admin) valida licencia; el
# acceso público se identifica por token + aprobación manual del dispositivo.
app.include_router(calculator_router.admin_router, dependencies=business_deps)
app.include_router(calculator_router.public_router)
app.include_router(backup.router, dependencies=business_deps)
# El flujo OAuth de Drive lo inicia/retoma Google desde el navegador: sin
# bloqueo de licencia ni JWT (se valida por otros medios dentro de cada ruta).
app.include_router(backup.oauth_router)
app.include_router(audit.router, dependencies=business_deps)
app.include_router(ai_router.router, dependencies=business_deps)
app.include_router(assistant.router, dependencies=business_deps)
app.include_router(assistant.public_router)
app.include_router(warehouse_transfers.router, dependencies=business_deps)


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "2.0.0"}


# ==== Frontend estático (build de producción) ====
_dist = Path(BASE_DIR).parent / "frontend" / "dist"
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def serve_frontend(full_path: str):
        from fastapi.responses import FileResponse

        candidate = _dist / full_path
        if full_path and candidate.exists() and candidate.is_file():
            return FileResponse(candidate)
        index = _dist / "index.html"
        if index.exists():
            return FileResponse(index)
        return {"detail": "Frontend no compilado"}, 404
