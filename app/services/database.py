"""Enterprise PostgreSQL / SQLite database layer for structured HR & IT records."""
import csv
from datetime import datetime, timezone
import io
import json
import logging
import re
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    inspect,
    select,
    func,
    text,
)
from sqlalchemy.engine import Engine
from app.core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

_engine: Engine | None = None
metadata = MetaData()

employees_table = Table(
    "employees",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", String(120), nullable=False),
    Column("email", String(160), nullable=False),
    Column("department", String(80), nullable=False),
    Column("role_title", String(120), nullable=False),
    Column("salary", Integer, nullable=False),
    Column("leave_balance", Integer, nullable=False, default=15),
    Column("manager", String(120), nullable=False),
    Column("status", String(40), nullable=False, default="active"),
)

it_tickets_table = Table(
    "it_tickets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("employee_name", String(120), nullable=False),
    Column("title", String(240), nullable=False),
    Column("priority", String(20), nullable=False),
    Column("status", String(40), nullable=False),
    Column("assigned_team", String(80), nullable=False),
    Column("created_at", String(40), nullable=False),
)

support_tickets_table = Table(
    "support_tickets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_name", String(120), nullable=False),
    Column("question", String(2000), nullable=False),
    Column("status", String(30), nullable=False, default="unresolved"),
    Column("admin_answer", String(4000), nullable=False, default=""),
    Column("resolved_by", String(120), nullable=False, default=""),
    Column("created_at", String(40), nullable=False),
    Column("resolved_at", String(40), nullable=False, default=""),
)

workspace_state_table = Table(
    "workspace_state",
    metadata,
    Column("key", String(80), primary_key=True),
    Column("value_json", String(4000), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

SEED_EMPLOYEES = [
    {"name": "Avtar Singh", "email": "avtar@enterprise.io", "department": "AI Engineering", "role_title": "Senior AI Engineer", "salary": 145000, "leave_balance": 14, "manager": "Sofia Rossi", "status": "active"},
    {"name": "Sofia Rossi", "email": "sofia@enterprise.io", "department": "Engineering", "role_title": "VP of Engineering", "salary": 210000, "leave_balance": 19, "manager": "CEO", "status": "active"},
    {"name": "Marcus Chen", "email": "marcus@enterprise.io", "department": "Security", "role_title": "Principal Security Architect", "salary": 185000, "leave_balance": 12, "manager": "Sofia Rossi", "status": "active"},
    {"name": "Priya Sharma", "email": "priya@enterprise.io", "department": "Cloud Platform", "role_title": "Staff DevOps Engineer", "salary": 162000, "leave_balance": 16, "manager": "Sofia Rossi", "status": "active"},
    {"name": "Elena Rodriguez", "email": "elena@enterprise.io", "department": "Data Science", "role_title": "Lead ML Scientist", "salary": 174000, "leave_balance": 11, "manager": "Sofia Rossi", "status": "active"},
    {"name": "Liam O'Connor", "email": "liam@enterprise.io", "department": "IT Operations", "role_title": "IT Support Lead", "salary": 118000, "leave_balance": 18, "manager": "Marcus Chen", "status": "active"},
    {"name": "Aisha Patel", "email": "aisha@enterprise.io", "department": "Product", "role_title": "Senior Product Manager", "salary": 158000, "leave_balance": 15, "manager": "CEO", "status": "active"},
    {"name": "David Kim", "email": "david@enterprise.io", "department": "AI Engineering", "role_title": "MLOps Engineer", "salary": 138000, "leave_balance": 10, "manager": "Avtar Singh", "status": "active"},
]

SEED_TICKETS = [
    {"employee_name": "Avtar Singh", "title": "Request GPU quota upgrade for RAG embeddings", "priority": "P2", "status": "in_progress", "assigned_team": "Cloud Platform", "created_at": "2026-12-08"},
    {"employee_name": "Avtar Singh", "title": "Renew corporate VPN certificate on laptop", "priority": "P3", "status": "resolved", "assigned_team": "Network Ops", "created_at": "2026-12-05"},
    {"employee_name": "Priya Sharma", "title": "Production Kubernetes ingress TLS alert", "priority": "P1", "status": "open", "assigned_team": "Cloud Platform", "created_at": "2026-12-10"},
    {"employee_name": "Elena Rodriguez", "title": "Configure MFA hardware key on MacBook", "priority": "P2", "status": "open", "assigned_team": "Security", "created_at": "2026-12-09"},
    {"employee_name": "David Kim", "title": "PostgreSQL read-replica latency spike", "priority": "P1", "status": "in_progress", "assigned_team": "Database Ops", "created_at": "2026-12-10"},
    {"employee_name": "Aisha Patel", "title": "Microsoft Teams screen-share permission issue", "priority": "P3", "status": "open", "assigned_team": "IT Support", "created_at": "2026-12-07"},
]


def _normalize_db_url(url: str) -> str:
    """Normalize Render / cloud postgres:// or postgresql:// URLs for psycopg v3."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = _normalize_db_url(settings.database_url)
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args)
    return _engine


def get_db_dialect() -> str:
    name = get_engine().dialect.name.lower()
    return "PostgreSQL" if "postgres" in name else "SQLite"


def init_enterprise_db() -> None:
    engine = get_engine()
    metadata.create_all(engine)
    with engine.begin() as conn:
        emp_count = conn.execute(select(func.count()).select_from(employees_table)).scalar_one()
        if emp_count == 0:
            conn.execute(employees_table.insert(), SEED_EMPLOYEES)
            logger.info("Seeded %d employees into %s", len(SEED_EMPLOYEES), get_db_dialect())
        tkt_count = conn.execute(select(func.count()).select_from(it_tickets_table)).scalar_one()
        if tkt_count == 0:
            conn.execute(it_tickets_table.insert(), SEED_TICKETS)
            logger.info("Seeded %d IT tickets into %s", len(SEED_TICKETS), get_db_dialect())


def _get_state(key: str, default):
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            select(workspace_state_table.c.value_json).where(workspace_state_table.c.key == key)
        ).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except Exception:
        return default


def _set_state(key: str, value) -> None:
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(value)
    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            select(workspace_state_table.c.key).where(workspace_state_table.c.key == key)
        ).fetchone()
        if existing:
            conn.execute(
                workspace_state_table.update()
                .where(workspace_state_table.c.key == key)
                .values(value_json=payload, updated_at=now)
            )
        else:
            conn.execute(
                workspace_state_table.insert().values(key=key, value_json=payload, updated_at=now)
            )


def get_workspace_state() -> dict:
    return {
        "active_kb_namespace": _get_state("active_kb_namespace", settings.pinecone_namespace),
        "is_custom_kb": _get_state("is_custom_kb", False),
        "active_kb_files": _get_state("active_kb_files", []),
        "active_csv_tables": _get_state("active_csv_tables", []),
    }


def set_active_kb(namespace: str, files: list[dict], replace: bool = False) -> dict:
    current_files = [] if replace else _get_state("active_kb_files", [])
    merged = current_files + files
    _set_state("active_kb_namespace", namespace)
    _set_state("is_custom_kb", True)
    _set_state("active_kb_files", merged)
    return get_workspace_state()


def reset_workspace_state() -> dict:
    _set_state("active_kb_namespace", settings.pinecone_namespace)
    _set_state("is_custom_kb", False)
    _set_state("active_kb_files", [])
    _set_state("active_csv_tables", [])
    return get_workspace_state()


def _safe_identifier(raw: str, prefix: str = "col") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (raw or "").strip().lower()).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"{prefix}_{cleaned}" if cleaned else prefix
    return cleaned[:55]


def _infer_sql_type(values: list[str]) -> str:
    non_empty = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not non_empty:
        return "TEXT"
    is_int = True
    is_float = True
    for v in non_empty:
        cleaned = v.replace(",", "").replace("$", "").strip()
        try:
            int(cleaned)
        except ValueError:
            is_int = False
        try:
            float(cleaned)
        except ValueError:
            is_float = False
    if is_int:
        return "INTEGER"
    if is_float:
        return "DOUBLE PRECISION"
    return "TEXT"


def _coerce_value(val: str, sql_type: str):
    if val is None or val.strip() == "":
        return None
    cleaned = val.replace(",", "").replace("$", "").strip()
    if sql_type == "INTEGER":
        try:
            return int(cleaned)
        except ValueError:
            return None
    if sql_type == "DOUBLE PRECISION":
        try:
            return float(cleaned)
        except ValueError:
            return None
    return val.strip()


def ingest_csv_to_postgres(filename: str, raw_bytes: bytes) -> dict:
    """Parse a CSV file, create/replace a real table in PostgreSQL/SQLite, and register it as active."""
    text_data = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text_data))
    if not reader.fieldnames:
        raise ValueError("CSV file has no header row")

    rows = list(reader)
    if not rows:
        raise ValueError("CSV file has no data rows")

    stem = filename.rsplit(".", 1)[0]
    table_name = _safe_identifier(stem, prefix="csv_data")
    # Avoid colliding with internal system tables
    if table_name in {"workspace_state", "support_tickets", "query_audit", "chat_messages", "approvals", "audit_events", "feedback", "trace_spans"}:
        table_name = f"csv_{table_name}"

    col_map: list[tuple[str, str, str]] = []
    seen_cols: set[str] = set()
    for orig in reader.fieldnames:
        cname = _safe_identifier(orig, prefix="col")
        if cname == "id":
            cname = "record_id"
        base_c = cname
        idx = 2
        while cname in seen_cols:
            cname = f"{base_c}_{idx}"
            idx += 1
        seen_cols.add(cname)
        col_vals = [r.get(orig, "") for r in rows]
        col_map.append((orig, cname, _infer_sql_type(col_vals)))

    engine = get_engine()
    col_defs = ", ".join(f'"{cname}" {ctype}' for _, cname, ctype in col_map)
    is_pg = get_db_dialect() == "PostgreSQL"
    id_col = "id SERIAL PRIMARY KEY" if is_pg else "id INTEGER PRIMARY KEY AUTOINCREMENT"

    with engine.begin() as conn:
        conn.execute(text(f'DROP TABLE IF EXISTS "{table_name}"'))
        conn.execute(text(f'CREATE TABLE "{table_name}" ({id_col}, {col_defs})'))

        cols_sql = ", ".join(f'"{cname}"' for _, cname, _ in col_map)
        params_sql = ", ".join(f":p{i}" for i in range(len(col_map)))
        insert_stmt = text(f'INSERT INTO "{table_name}" ({cols_sql}) VALUES ({params_sql})')

        batch = []
        for r in rows:
            item = {f"p{i}": _coerce_value(r.get(orig, ""), ctype) for i, (orig, _, ctype) in enumerate(col_map)}
            batch.append(item)
        conn.execute(insert_stmt, batch)

    active_csvs = _get_state("active_csv_tables", [])
    if table_name not in active_csvs:
        active_csvs.append(table_name)
    _set_state("active_csv_tables", active_csvs)

    return {
        "table": table_name,
        "rows_inserted": len(rows),
        "columns": [cname for _, cname, _ in col_map],
    }


def get_active_sql_tables() -> set[str]:
    """Return allowed SQL tables: uploaded CSV tables if present, otherwise default employees & it_tickets."""
    csv_tables = _get_state("active_csv_tables", [])
    insp = inspect(get_engine())
    existing = set(insp.get_table_names())
    valid_csvs = [t for t in csv_tables if t in existing]
    if valid_csvs:
        return set(valid_csvs) | {"employees", "it_tickets"}
    return {"employees", "it_tickets"}


def get_primary_sql_tables() -> list[str]:
    """Return primary tables (uploaded CSV tables first when uploaded, else default tables)."""
    csv_tables = _get_state("active_csv_tables", [])
    insp = inspect(get_engine())
    existing = set(insp.get_table_names())
    valid_csvs = [t for t in csv_tables if t in existing]
    return valid_csvs if valid_csvs else ["employees", "it_tickets"]


def get_schema_description() -> str:
    engine = get_engine()
    insp = inspect(engine)
    primary = get_primary_sql_tables()
    lines = []
    for tname in primary:
        cols = insp.get_columns(tname)
        col_str = ", ".join(f"{c['name']} {str(c['type']).upper()}" for c in cols)
        lines.append(f"Table: {tname} ({col_str})")
    return "\n".join(lines)


def get_database_overview() -> dict:
    engine = get_engine()
    insp = inspect(engine)
    primary = get_primary_sql_tables()
    tables_data: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        emps = [dict(r._mapping) for r in conn.execute(select(employees_table).order_by(employees_table.c.id)).fetchall()]
        tkts = [dict(r._mapping) for r in conn.execute(select(it_tickets_table).order_by(it_tickets_table.c.id)).fetchall()]
        for tname in primary:
            if tname in insp.get_table_names():
                res = conn.execute(text(f'SELECT * FROM "{tname}" ORDER BY id LIMIT 100'))
                tables_data[tname] = [dict(r._mapping) for r in res.fetchall()]
    return {
        "dialect": get_db_dialect(),
        "active_tables": primary,
        "custom_csv_tables": _get_state("active_csv_tables", []),
        "tables": tables_data,
        "employees": emps,
        "it_tickets": tkts,
        "workspace": get_workspace_state(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def get_all_employee_identities() -> list[dict]:
    """Return list of {'name': ..., 'employee_id': ...} from active SQL tables for strict RBAC."""
    engine = get_engine()
    insp = inspect(engine)
    identities: list[dict] = []
    with engine.connect() as conn:
        for tname in get_primary_sql_tables():
            if tname not in insp.get_table_names():
                continue
            cols = [c["name"] for c in insp.get_columns(tname)]
            name_col = next((c for c in cols if c.lower() in {"name", "employee_name", "full_name", "username", "employee", "user_name"}), None)
            id_col = next((c for c in cols if c.lower() in {"employee_id", "emp_id", "staff_id"}), None)
            if name_col:
                sel = f'"{name_col}", "{id_col}"' if id_col else f'"{name_col}", NULL'
                rows = conn.execute(text(f'SELECT DISTINCT {sel} FROM "{tname}" WHERE "{name_col}" IS NOT NULL')).fetchall()
                for r in rows:
                    identities.append({"name": str(r[0]), "employee_id": str(r[1]) if r[1] else ""})
    return identities


def get_all_employee_names() -> list[str]:
    return list(dict.fromkeys(x["name"] for x in get_all_employee_identities() if x["name"]))


def create_support_ticket(user_name: str, question: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    uname = (user_name or "User").strip()
    engine = get_engine()
    with engine.begin() as conn:
        res = conn.execute(
            support_tickets_table.insert()
            .values(
                user_name=uname,
                question=question.strip(),
                status="unresolved",
                admin_answer="",
                resolved_by="",
                created_at=now,
                resolved_at="",
            )
            .returning(support_tickets_table)
        )
        row = res.fetchone()
    return dict(row._mapping)


def list_support_tickets(user_role: str = "user", user_name: str = "") -> list[dict]:
    engine = get_engine()
    is_admin = (user_role or "").lower() == "admin"
    with engine.connect() as conn:
        stmt = select(support_tickets_table).order_by(
            support_tickets_table.c.status.desc(),  # 'unresolved' before 'resolved'
            support_tickets_table.c.id.desc(),
        )
        if not is_admin:
            me = (user_name or "User").strip().lower()
            stmt = stmt.where(func.lower(support_tickets_table.c.user_name) == me)
        rows = conn.execute(stmt).fetchall()
    return [dict(r._mapping) for r in rows]


def resolve_support_ticket(ticket_id: int, answer: str, resolved_by: str = "admin") -> dict | None:
    now = datetime.now(timezone.utc).isoformat()
    engine = get_engine()
    with engine.begin() as conn:
        res = conn.execute(
            support_tickets_table.update()
            .where(support_tickets_table.c.id == ticket_id)
            .values(
                status="resolved",
                admin_answer=answer.strip(),
                resolved_by=resolved_by,
                resolved_at=now,
            )
            .returning(support_tickets_table)
        )
        row = res.fetchone()
    return dict(row._mapping) if row else None
