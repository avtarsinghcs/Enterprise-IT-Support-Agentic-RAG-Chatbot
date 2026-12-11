from typing import List, Literal
from typing_extensions import TypedDict
from pydantic import BaseModel, Field
from langchain_core.documents import Document


class RouteDecision(BaseModel):
    route: Literal["kb", "direct", "datetime", "sql"] = Field(
        description="sql for employee data, salary, leave balance, IT tickets, highest earner, all employees, or database add/update/delete CRUD; datetime for current date/time/timezone/days between dates; kb for documents/policies/VPN/images; direct for greetings/thanks"
    )


class DateTimeToolCall(BaseModel):
    tool: Literal["get_current_datetime", "convert_timezone", "days_between_dates"] = Field(
        description="Which MCP DateTime tool to invoke"
    )
    arguments: dict = Field(default_factory=dict, description="Arguments object for the selected MCP tool")


class EvidenceGrade(BaseModel):
    grade: Literal["good", "weak"] = Field(description="Whether evidence is sufficient to answer")


class AgentState(TypedDict):
    question: str
    current_query: str
    kb_namespace: str
    strict_user_kb: bool
    user_timezone: str
    user_role: str
    user_name: str
    history: List[dict]
    kb_docs: List[Document]
    kb_confidence: str
    web_results: str
    kb_grade: str
    web_grade: str
    answer: str
    source_used: str
    retry_count: int
    trace: List[str]
    citations: List[dict]
    stage_timings_ms: dict
    output_blocked: bool
    block_reason: str