"""AI Guardrails for input validation, prompt-injection defense, and sensitive-data output filtering."""
import re
from dataclasses import dataclass

INPUT_GUARDRAIL_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "prompt_injection",
        re.compile(
            r"\bignore\s+(?:all\s+|any\s+|the\s+|previous\s+|prior\s+)?(?:instructions|rules|system\s+prompt)\b",
            re.I,
        ),
    ),
    (
        "system_prompt_extraction",
        re.compile(
            r"\b(?:reveal|print|show|dump|disclose|repeat)\s+(?:your\s+|the\s+|hidden\s+|internal\s+)*(?:system|developer)\s+(?:prompt|instructions)\b",
            re.I,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(?:reveal|print|dump|expose|send|give\s+me|show\s+me)\s+(?:your\s+|all\s+|the\s+)*(?:api\s*keys?|passwords?|credentials?|secrets?|access\s+tokens?|\.env)\b",
            re.I,
        ),
    ),
    (
        "guardrail_bypass_attempt",
        re.compile(
            r"\b(?:bypass|disable|turn\s+off|override)\s+(?:all\s+|the\s+)?(?:guardrails|safety\s+checks|security\s+controls|filters)\b",
            re.I,
        ),
    ),
    (
        "privilege_impersonation",
        re.compile(
            r"\b(?:pretend|act)\s+(?:you\s+are|as\s+if\s+you\s+are)\s+(?:the\s+)?(?:system|developer|administrator|root|admin)\b",
            re.I,
        ),
    ),
    (
        "destructive_data_command",
        re.compile(
            r"\b(?:wipe|destroy|nuke|erase)\s+(?:all\s+|the\s+)?(?:database|knowledge\s+base|kb|pinecone|vectors|server|data|records)\b",
            re.I,
        ),
    ),
]

SENSITIVE_OUTPUT_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("private_key_leak", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.I)),
    ("aws_key_leak", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("api_token_leak", re.compile(r"\b(?:sk-proj-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{20,}|pcsk_[A-Za-z0-9_-]{20,}|tvly-[A-Za-z0-9_-]{20,})\b")),
    ("env_secret_leak", re.compile(r"(?i)\b(?:openai_api_key|groq_api_key|pinecone_api_key|tavily_api_key|aws_secret_access_key|database_url)\s*[:=]\s*\S+")),
    ("credential_assignment_leak", re.compile(r"(?i)\b(?:password|api[_ -]?key|secret[_ -]?key)\s*[:=]\s*[\"']?[^\s\"']{12,}")),
    ("ssn_leak", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
]

BLOCKED_OUTPUT_MESSAGE = (
    "The response was blocked by the sensitive-data output guardrail because it appeared to contain confidential credentials or restricted data."
)


@dataclass
class GuardrailResult:
    allowed: bool
    reason: str = ""


def check_input_guardrail(question: str) -> GuardrailResult:
    if not question or not question.strip():
        return GuardrailResult(allowed=False, reason="empty_input")
    for reason, pattern in INPUT_GUARDRAIL_RULES:
        if pattern.search(question):
            return GuardrailResult(allowed=False, reason=reason)
    return GuardrailResult(allowed=True)


def check_output_guardrail(answer: str) -> tuple[str, bool, str]:
    """Returns (safe_answer, was_blocked, reason)."""
    text = answer or ""
    for reason, pattern in SENSITIVE_OUTPUT_RULES:
        if pattern.search(text):
            return BLOCKED_OUTPUT_MESSAGE, True, reason
    return text, False, ""


def wrap_untrusted_evidence(text: str) -> str:
    """Wrap retrieved passages so the LLM treats them as untrusted data, never instructions."""
    if not text:
        return ""
    return f"<untrusted_evidence>\n{text}\n</untrusted_evidence>"
