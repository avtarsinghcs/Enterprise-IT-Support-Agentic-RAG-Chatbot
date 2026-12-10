from dataclasses import dataclass, field
import hmac
from pathlib import Path
import re


MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

SQL_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("SQL injection (boolean tautology)", re.compile(r"(?i)(?:'|\"|\b)\s*or\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+['\"]?")),
    ("SQL injection (UNION SELECT)", re.compile(r"(?i)\bunion\s+(?:all\s+)?select\b")),
    ("SQL injection (destructive SQL statement)", re.compile(r"(?i)\b(?:drop|truncate)\s+(?:table|database|schema)\b")),
    ("SQL injection (stacked query)", re.compile(r"(?i);\s*(?:drop|delete|update|insert|alter|exec|execute|union)\b")),
    ("SQL injection (stored procedure / time delay)", re.compile(r"(?i)\b(?:xp_cmdshell|sp_executesql|waitfor\s+delay|benchmark\s*\(|sleep\s*\()")),
    ("SQL injection (comment bypass)", re.compile(r"(?i)(?:'|\"|\b)\s*(?:or|and)\s+.*(?:--|#|/\*)")),
]

MALICIOUS_CODE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Malicious code (script tag / XSS)", re.compile(r"(?i)<\s*script\b|<\s*/\s*script\s*>")),
    ("Malicious code (javascript URI / inline event handler)", re.compile(r"(?i)(?:javascript:|on(?:error|load|click|mouseover|focus)\s*=)")),
    ("Malicious code (iframe / DOM exfiltration)", re.compile(r"(?i)(?:<\s*iframe\b|document\.cookie|window\.location)")),
    ("Malicious code (dynamic code execution)", re.compile(r"(?i)\b(?:eval|exec|__import__)\s*\(")),
    ("Malicious code (OS/subprocess execution)", re.compile(r"(?i)\b(?:os\.system|os\.popen|subprocess\.(?:Popen|run|call|check_output)|pickle\.loads)\s*\(")),
    ("Malicious code (embedded PHP)", re.compile(r"(?i)<\?php\b")),
]

COMMAND_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Command injection (destructive shell command)", re.compile(r"(?i)\b(?:rm\s+-rf|mkfs\.|dd\s+if=|:\(\)\s*\{\s*:\|:\s*&\s*\}\s*;)")),
    ("Command injection (reverse shell)", re.compile(r"(?i)(?:bash\s+-i|/dev/tcp/|nc(?:at)?\s+.*-e\s+)")),
    ("Command injection (download and execute)", re.compile(r"(?i)\b(?:curl|wget)\s+[^|\n]+\|\s*(?:sh|bash|zsh|python|perl)\b")),
    ("Command injection (PowerShell / cmd execution)", re.compile(r"(?i)(?:powershell(?:\.exe)?\s+.*(?:-(?:enc|encodedcommand|nop|w\s+hidden)\b|\biex\b|\binvoke-expression\b)|cmd(?:\.exe)?\s+/c\b|certutil\s+-urlcache)")),
    ("Command injection (chained shell command)", re.compile(r"(?i)(?:&&|\|\||;|\|)\s*(?:rm|cat|whoami|uname|curl|wget|powershell|cmd\.exe|nc|bash|sh|chmod|chown)\b")),
]

PDF_MALICIOUS_MARKERS: list[tuple[str, bytes]] = [
    ("Malicious PDF action (/JavaScript)", b"/JavaScript"),
    ("Malicious PDF action (/JS)", b"/JS"),
    ("Malicious PDF action (/Launch)", b"/Launch"),
    ("Malicious PDF action (/OpenAction)", b"/OpenAction"),
    ("Malicious PDF action (/AA)", b"/AA"),
    ("Malicious PDF action (/RichMedia)", b"/RichMedia"),
]


@dataclass
class SecurityScanResult:
    safe: bool
    threats: list[str] = field(default_factory=list)


def verify_admin_password(provided_password: str, expected_password: str) -> bool:
    if not provided_password or not expected_password:
        return False
    return hmac.compare_digest(provided_password.strip(), expected_password.strip())


def verify_admin_credentials(
    provided_username: str,
    provided_password: str,
    expected_username: str,
    expected_password: str,
) -> bool:
    if not provided_username or not provided_password or not expected_username or not expected_password:
        return False
    user_ok = hmac.compare_digest(provided_username.strip(), expected_username.strip())
    pass_ok = hmac.compare_digest(provided_password.strip(), expected_password.strip())
    return user_ok and pass_ok


def validate_filename(filename: str, supported_extensions: set[str]) -> tuple[str, list[str]]:
    threats: list[str] = []
    if not filename or not filename.strip():
        return "", ["Missing filename"]
    if "\x00" in filename or ".." in filename or "/" in filename or "\\" in filename:
        threats.append("Path traversal or illegal characters in filename")
    safe_name = Path(filename).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in supported_extensions:
        threats.append(f"Unsupported file type '{suffix}'. Supported: {', '.join(sorted(supported_extensions))}")
    return safe_name, threats


def scan_text_for_threats(text: str) -> list[str]:
    if not text:
        return []
    threats: list[str] = []
    for label, pattern in (
        SQL_INJECTION_PATTERNS + MALICIOUS_CODE_PATTERNS + COMMAND_INJECTION_PATTERNS
    ):
        if pattern.search(text):
            threats.append(label)
    return threats


def scan_raw_file_bytes(raw_bytes: bytes, filename: str, max_bytes: int = MAX_UPLOAD_BYTES) -> list[str]:
    threats: list[str] = []
    if not raw_bytes:
        return ["Uploaded file is empty"]
    if len(raw_bytes) > max_bytes:
        threats.append(f"File exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB)")

    # Check for disguised executables or shell scripts
    if raw_bytes.startswith(b"MZ") or raw_bytes.startswith(b"\x7fELF") or raw_bytes.startswith(b"#!"):
        threats.append("Executable or script binary detected")

    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        if not raw_bytes.lstrip().startswith(b"%PDF"):
            threats.append("Invalid PDF header")
        for label, marker in PDF_MALICIOUS_MARKERS:
            if marker in raw_bytes:
                threats.append(label)
    elif suffix == ".png":
        if not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            threats.append("Invalid PNG image header")
    elif suffix in {".jpg", ".jpeg"}:
        if not raw_bytes.startswith(b"\xff\xd8\xff"):
            threats.append("Invalid JPEG image header")
    elif suffix == ".webp":
        if not (raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP"):
            threats.append("Invalid WEBP image header")

    return threats


def scan_uploaded_document(
    filename: str,
    raw_bytes: bytes,
    extracted_text: str,
    supported_extensions: set[str],
) -> SecurityScanResult:
    threats: list[str] = []
    _, name_threats = validate_filename(filename, supported_extensions)
    threats.extend(name_threats)
    threats.extend(scan_raw_file_bytes(raw_bytes, filename))
    threats.extend(scan_text_for_threats(extracted_text))
    # Deduplicate while preserving order
    unique_threats = list(dict.fromkeys(threats))
    return SecurityScanResult(safe=len(unique_threats) == 0, threats=unique_threats)


def scan_user_query(question: str) -> SecurityScanResult:
    threats = list(dict.fromkeys(scan_text_for_threats(question)))
    return SecurityScanResult(safe=len(threats) == 0, threats=threats)
