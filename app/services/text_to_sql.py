"""Role-Based Text-to-SQL & Admin CRUD engine over PostgreSQL / SQLite."""
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re
from pydantic import BaseModel, Field
from sqlalchemy import text
import sqlglot
from sqlglot import exp
from app.services.audit import log_event
from app.services.database import (
    get_active_sql_tables,
    get_all_employee_identities,
    get_all_employee_names,
    get_db_dialect,
    get_engine,
    get_schema_description,
)

USER_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("cross-user / full-table access", re.compile(r"\b(?:all\s+(?:employee\s+)?(?:data|employees|records|users|salaries|tickets|staff)|everyone|every\s+employee|whole\s+table|entire\s+database|list\s+all)\b", re.I)),
    ("other-user data request", re.compile(r"\b(?:not\s+mine|not\s+my\b|someone\s+else|another\s+(?:employee|person|user|colleague)|other\s+(?:employee|person|user|colleague)s?|(?:his|her|their)\s+(?:data|salary|record|records|details|leave|attendance|email|phone))\b", re.I)),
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
    sql: str = Field(default="", description="Single valid SQL statement for PostgreSQL/SQLite without trailing semicolon (empty if blocked)")
    operation: str = Field(default="SELECT", description="SELECT, INSERT, UPDATE, or DELETE")
    blocked: bool = Field(default=False, description="Set true if a restricted user is asking for another person's data or unauthorized info")
    block_reason: str = Field(default="", description="Short reason when blocked is true")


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
            return f"Restricted User Mode blocked {reason}. Switch to Admin Mode to run company-wide analytics, view other employees, or modify the database."

    # Block asking about any other employee by exact name, fuzzy first-name typo (e.g. 'arnav' -> 'aarav'), or employee_id
    me = (user_name or "").strip().lower()
    me_parts = set(me.split())
    q_words = [w for w in re.findall(r"[a-z]{4,}", q.lower()) if w not in me_parts]

    for ident in get_all_employee_identities():
        emp_name = ident["name"]
        emp_id = ident.get("employee_id", "")
        emp_low = emp_name.lower()
        first = emp_low.split()[0]
        if me and (me in emp_low or emp_low in me or me == first or first in me_parts):
            continue
        if emp_id and re.search(rf"\b{re.escape(emp_id)}\b", q, re.I):
            return f"Restricted User Mode: as '{user_name}', you cannot access records for '{emp_id}' ({emp_name})."
        if re.search(rf"\b{re.escape(emp_low)}\b", q, re.I) or (len(first) >= 4 and re.search(rf"\b{re.escape(first)}\b", q, re.I)):
            return f"Restricted User Mode: as '{user_name}', you can only view your own records — access to '{emp_name}' is restricted to Admin Mode."
        if len(first) >= 4:
            for w in q_words:
                if SequenceMatcher(None, w, first).ratio() >= 0.78:
                    return f"Restricted User Mode: as '{user_name}', you can only view your own records — access to other employees (e.g. '{emp_name}') is restricted to Admin Mode."
    return None


def _clean_sql(raw_sql: str) -> str:
    s = (raw_sql or "").strip()
    s = re.sub(r"^```(?:sql)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    return s.strip().rstrip(";").strip()


def validate_sql_ast(
    sql: str,
    user_role: str = "user",
    user_name: str = "Avtar",
    allowed_tables: set[str] | None = None,
    max_joins: int = 3,
    max_subqueries: int = 2,
) -> tuple[bool, str, str]:
    """Parse and validate SQL using SQLGlot AST.

    Returns (is_valid, error_message, safe_sql_with_limit).
    SQLGlot is an additional defense-in-depth layer on top of role-based DB authorization.
    """
    tables_allowed = allowed_tables or ALLOWED_TABLES
    if not sql or not sql.strip():
        return False, "Empty SQL statement", ""
    if ";" in sql or "--" in sql or "/*" in sql:
        return False, "Stacked queries and SQL comments are not allowed", ""
    if DANGEROUS_SQL_RE.search(sql):
        return False, "Schema-modifying or administrative SQL commands (DROP/ALTER/TRUNCATE/etc.) are blocked", ""

    try:
        statements = sqlglot.parse(sql, read="postgres")
    except Exception as exc:
        return False, f"SQL syntax error (SQLGlot): {exc}", ""

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return False, "Exactly one SQL statement is permitted", ""

    tree = statements[0]
    role = "admin" if (user_role or "").lower() == "admin" else "user"

    # Check statement type via AST
    if role != "admin":
        if not isinstance(tree, exp.Select):
            return False, "User Mode only allows read-only SELECT queries on your own data", ""
        if list(tree.find_all(exp.Union)):
            return False, "UNION queries are not allowed in User Mode", ""
    else:
        if not isinstance(tree, (exp.Select, exp.Insert, exp.Update, exp.Delete)):
            return False, f"Unsupported or blocked SQL statement type: {type(tree).__name__}", ""

    # Check all referenced tables against allowlist
    referenced_tables = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}
    if not referenced_tables:
        return False, "Query must reference an authorized table", ""
    unauthorized = referenced_tables - tables_allowed
    if unauthorized:
        return False, f"Unauthorized table access blocked: {', '.join(sorted(unauthorized))}", ""

    # Query complexity limits
    joins = list(tree.find_all(exp.Join))
    if len(joins) > max_joins:
        return False, f"Query complexity limit exceeded ({len(joins)} joins > {max_joins})", ""
    subqueries = list(tree.find_all(exp.Subquery))
    if len(subqueries) > max_subqueries:
        return False, f"Query complexity limit exceeded ({len(subqueries)} subqueries > {max_subqueries})", ""

    # User-mode row-level filter check
    if role != "admin":
        me = (user_name or "").strip().lower()
        where = tree.find(exp.Where)
        if where is None or not me or me.split()[0] not in where.sql(dialect="postgres").lower():
            return False, f"User Mode SQL must include a WHERE filter strictly for '{user_name}'", ""

    # Enforce result-size cap on SELECT queries if no LIMIT is set
    safe_sql = sql
    if isinstance(tree, exp.Select) and tree.args.get("limit") is None:
        safe_sql = tree.limit(50).sql(dialect="postgres")

    return True, "", safe_sql


def _validate_sql(sql: str, user_role: str, user_name: str) -> str | None:
    ok, err, _ = validate_sql_ast(sql, user_role=user_role, user_name=user_name)
    return None if ok else err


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
    active_tables = get_active_sql_tables()
    if role == "user":
        role_rules = (
            f"USER ROLE: RESTRICTED USER ('{uname}').\n"
            f"- If the user is asking for ANYONE ELSE'S data (another name, colleague, employee ID, or saying 'not mine'), "
            f"you MUST set \"blocked\": true, \"sql\": \"\", and \"block_reason\": \"Restricted User Mode: you can only view your own records.\" "
            f"NEVER silently return '{uname}'s own data when they asked for someone else!\n"
            f"- Otherwise, generate ONLY a single SELECT query against the tables in the schema above, filtering strictly to '{uname}' "
            f"using LOWER(<name_or_user_column>) LIKE '%{uname.lower()}%'.\n"
            f"- NEVER return other people's rows, rankings, or aggregates across the whole table.\n"
        )
    else:
        role_rules = (
            "USER ROLE: ADMIN (FULL ACCESS + CRUD).\n"
            "- Set \"blocked\": false.\n"
            "- You may generate SELECT (including aggregations, ORDER BY, GROUP BY, JOINs, LIMIT 50), "
            "INSERT INTO, UPDATE, or DELETE FROM on any table listed in the schema above.\n"
            "- For INSERT, fill any omitted non-null fields with sensible defaults.\n"
            "- NEVER use DROP, TRUNCATE, ALTER, or multiple statements.\n"
        )

    planner = (
        llm_client(GeneratedSQL, fast=False)
        if callable(llm_client)
        else llm_client.with_structured_output(GeneratedSQL, method="json_mode")
    )
    plan = planner.invoke(f"""
You are a precise {dialect} Text-to-SQL engine.
Database schema:
{schema}

{role_rules}
User request: {question}
Return ONLY valid JSON: {{"sql": "...", "operation": "SELECT|INSERT|UPDATE|DELETE", "blocked": false, "block_reason": ""}}.
""")
    if role == "user" and plan.blocked:
        reason = plan.block_reason or f"Restricted User Mode: as '{uname}', you can only view your own records."
        log_event(uname, "rbac_sql_blocked", {"role": role, "question": question[:200], "reason": reason})
        return SQLResult(ok=False, blocked=True, block_reason=reason)

    sql = _clean_sql(plan.sql)
    op = (plan.operation or sql.split()[0]).upper()

    # 3. Validate generated SQL with SQLGlot AST against role & dynamic table rules
    ok_ast, err, safe_sql = validate_sql_ast(
        sql,
        user_role=role,
        user_name=uname,
        allowed_tables=active_tables,
    )
    if not ok_ast:
        log_event(uname if role == "user" else "admin", "rbac_sql_blocked", {"role": role, "sql": sql, "reason": err})
        return SQLResult(ok=False, blocked=True, block_reason=err, sql=sql, operation=op)
    sql = safe_sql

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
                    owner = ""
                    for k in ("name", "employee_name", "full_name", "username", "employee", "user_name"):
                        if k in r and r[k]:
                            owner = str(r[k]).lower()
                            break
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
