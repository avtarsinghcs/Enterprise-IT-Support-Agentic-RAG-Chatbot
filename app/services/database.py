"""Enterprise PostgreSQL / SQLite database layer for structured HR & IT records."""
from datetime import datetime, timezone
import logging
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
    func,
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


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = settings.database_url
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


def get_schema_description() -> str:
    return (
        "Table: employees (id INTEGER PK, name TEXT, email TEXT, department TEXT, "
        "role_title TEXT, salary INTEGER, leave_balance INTEGER, manager TEXT, status TEXT)\n"
        "Table: it_tickets (id INTEGER PK, employee_name TEXT, title TEXT, priority TEXT, "
        "status TEXT, assigned_team TEXT, created_at TEXT)"
    )


def get_database_overview() -> dict:
    engine = get_engine()
    with engine.connect() as conn:
        emps = [dict(r._mapping) for r in conn.execute(select(employees_table).order_by(employees_table.c.id)).fetchall()]
        tkts = [dict(r._mapping) for r in conn.execute(select(it_tickets_table).order_by(it_tickets_table.c.id)).fetchall()]
    return {
        "dialect": get_db_dialect(),
        "employees": emps,
        "it_tickets": tkts,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def get_all_employee_names() -> list[str]:
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(select(employees_table.c.name)).fetchall()
    return [r[0] for r in rows]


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
