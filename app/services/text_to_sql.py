"""Role-Based Text-to-SQL & Admin CRUD engine over PostgreSQL / SQLite."""
from dataclasses import dataclass, field
import re
from pydantic import BaseModel, Field
from sqlalchemy import text
from app.services.audit import log_event
from app.services.database import (
    get_all_employee_names,
    get_db_dialect,
    get_engine,
    get_schema_description,
)

USER_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("cross-user / full-table access", re.compile(r"\b(?:all\s+(?:data|employees|records|users|salaries|tickets|staff)|everyone|every\s+employee|whole\s+table|entire\s+database|list\s+all)\b", re.I)),
    ("ranking / highest-earner query", re.compile(r"\b(?:highest|biggest|largest|top|max|maximum|lowest|min|minimum|most\s+paid|best\s+paid)\s+(?:earner|salary|salaries|paid|pay|compensation|employee|leave)\b|\bwho\s+(?:earns|makes)\s+(?:the\s+)?(?:most|highest|least)\b", re.I)),
    ("company-wide salary aggregation", re.compile(r"\b(?:average|avg|sum|total|compare|ranking|rank)\s+(?:of\s+)?(?:all\s+)?(?:salar|pay|compensation|employees|departments)\b", re.I)),
    ("database write/mutation in User mode", re.compile(r"\b(?:insert|add\s+(?:employee|user|record|ticket)|update|change\s+(?:my\s+)?salary|modify|delete|remove|drop|truncate|alter)\b", re.I)),
]

DANGEROUS_SQL_RE = re.compile(
    r"\b(?:drop|truncate|alter|create|grant|revoke|copy|attach|detach|pragma|vacuum|execute|exec)\b",
    re.I,
)
MUTATION_SQL_RE = re.compile(r"\b(?:insert|update|delete)\b", re.I)
ALLOWED_TABLES = {"employees", "it_tickets"}


class GeneratedSQL(BaseModel):
    sql: str = Field(description="Single valid SQL statement for PostgreSQL/SQLite without trailing semicolon")
    operation: str = Field(default="SELECT", description="SELECT, INSERT, UPDATE, or DELETE")


@dataclass
class SQLResult:
    ok: bool
    blocked: bool = False
    block_reason: str = ""
    sql: str = ""
    operation: str = "SELECT"
    rows: list[dict] = field(default_factory=list)
    affected_rows: int = 0
    error: str = ""


def _check_user_rbac(question: str, user_name: str) -> str | None:
    q = question or ""
    for reason, pat in USER_FORBIDDEN_PATTERNS:
        if pat.search(q):
            return f"Restricted User Mode blocked {reason}. Switch to Admin Mode to run company-wide analytics or database modifications."

    # Block asking about any other employee by name
    me = (user_name or "").strip().lower()
    for emp_name in get_all_employee_names():
        emp_low = emp_name.lower()
        first = emp_low.split()[0]
        if me and (me in emp_low or emp_low in me or me == first):
            continue
        if re.search(rf"\b{re.escape(emp_low)}\b", q, re.I) or (len(first) >= 4 and re.search(rf"\b{re.escape(first)}\b", q, re.I)):
            return f"Restricted User Mode: as '{user_name}', you can only view your own records — access to '{emp_name}' is restricted to Admin Mode."
    return None


def _clean_sql(raw_sql: str) -> str:
    s = (raw_sql or "").strip()
    s = re.sub(r"^```(?:sql)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    return s.strip().rstrip(";").strip()


def _validate_sql(sql: str, user_role: str, user_name: str) -> str | None:
    if not sql:
        return "Empty SQL generated"
    if ";" in sql or "--" in sql or "/*" in sql:
        return "Stacked queries and SQL comments are not allowed"
    if DANGEROUS_SQL_RE.search(sql):
        return "Schema-modifying or administrative SQL commands (DROP/ALTER/TRUNCATE/etc.) are blocked"

    first_word = sql.split()[0].upper()
    if user_role != "admin":
        if first_word != "SELECT" or MUTATION_SQL_RE.search(sql):
            return "User Mode only allows read-only SELECT queries on your own data"
        # Ensure the SQL actually filters by the user's name
        me = (user_name or "").strip().lower()
        if not me or me.split()[0] not in sql.lower():
            return f"User Mode SQL must filter strictly to '{user_name}'"
    else:
        if first_word not in {"SELECT", "INSERT", "UPDATE", "DELETE"}:
            return f"Unsupported SQL operation: {first_word}"
    return None


def run_text_to_sql(question: str, llm_client, user_role: str = "user", user_name: str = "Avtar") -> SQLResult:
    role = "admin" if (user_role or "").lower() == "admin" else "user"
    uname = (user_name or "Avtar").strip()

    # 1. Pre-check RBAC for normal User mode
    if role == "user":
        denied = _check_user_rbac(question, uname)
        if denied:
            log_event(uname, "rbac_sql_blocked", {"role": role, "question": question[:200]})
            return SQLResult(ok=False, blocked=True, block_reason=denied)

    # 2. Ask LLM to generate a single SQL statement
    dialect = get_db_dialect()
    schema = get_schema_description()
    if role == "user":
        role_rules = (
            f"USER ROLE: RESTRICTED USER ('{uname}').\n"
            f"- You MUST ONLY generate a single SELECT query.\n"
            f"- You MUST filter rows to ONLY this user using LOWER(name) LIKE '%{uname.lower()}%' (for employees) "
            f"or LOWER(employee_name) LIKE '%{uname.lower()}%' (for it_tickets).\n"
            f"- NEVER return other employees, rankings, or aggregates across the whole company.\n"
        )
    else:
        role_rules = (
            "USER ROLE: ADMIN (FULL ACCESS + CRUD).\n"
            "- You may generate SELECT (including aggregations, ORDER BY, GROUP BY, JOINs, LIMIT 50), "
            "INSERT INTO, UPDATE, or DELETE FROM on employees or it_tickets.\n"
            "- For INSERT into employees, fill any omitted fields with sensible defaults (e.g. email '<first>@enterprise.io', manager 'Sofia Rossi', leave_balance 15, status 'active', role_title 'Engineer').\n"
            "- For INSERT into it_tickets, default status='open', priority='P2', assigned_team='IT Support', created_at='2026-12-11'.\n"
            "- NEVER use DROP, TRUNCATE, ALTER, or multiple statements.\n"
        )

    planner = llm_client.with_structured_output(GeneratedSQL, method="json_mode")
    plan = planner.invoke(f"""
You are a precise {dialect} Text-to-SQL engine.
Database schema:
{schema}

{role_rules}
User request: {question}
Return ONLY valid JSON: {{"sql": "...", "operation": "SELECT|INSERT|UPDATE|DELETE"}}.
""")
    sql = _clean_sql(plan.sql)
    op = (plan.operation or sql.split()[0]).upper()

    # 3. Validate generated SQL against role rules
    err = _validate_sql(sql, role, uname)
    if err:
        log_event(uname if role == "user" else "admin", "rbac_sql_blocked", {"role": role, "sql": sql, "reason": err})
        return SQLResult(ok=False, blocked=True, block_reason=err, sql=sql, operation=op)

    # 4. Execute against PostgreSQL / SQLite
    engine = get_engine()
    try:
        if op == "SELECT":
            with engine.connect() as conn:
                res = conn.execute(text(sql))
                rows = [dict(r._mapping) for r in res.fetchmany(50)]
            # Defense-in-depth: in User mode, verify every returned row belongs to uname
            if role == "user":
                me_token = uname.lower().split()[0]
                filtered = []
                for r in rows:
                    owner = str(r.get("name") or r.get("employee_name") or "").lower()
                    if not owner or me_token in owner:
                        filtered.append(r)
                rows = filtered
            return SQLResult(ok=True, sql=sql, operation="SELECT", rows=rows, affected_rows=len(rows))
        else:
            with engine.begin() as conn:
                res = conn.execute(text(sql))
                affected = res.rowcount or 0
            log_event("admin", "admin_sql_crud", {"operation": op, "sql": sql, "affected_rows": affected})
            return SQLResult(ok=True, sql=sql, operation=op, rows=[], affected_rows=affected)
    except Exception as exc:
        return SQLResult(ok=False, sql=sql, operation=op, error=str(exc))
