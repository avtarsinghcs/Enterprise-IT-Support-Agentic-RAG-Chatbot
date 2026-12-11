from datetime import datetime, timezone
from pathlib import Path
import re
import tempfile
import time
import uuid
from fastapi import APIRouter, UploadFile, File, Form, Header, HTTPException
from pydantic import BaseModel, Field
from app.core.config import get_settings
from app.rag.workflow import ask
from app.rag.vectorstore import add_documents
from app.services.ingestion import load_file, chunk_documents, SUPPORTED
from app.services.audit import write_audit, log_event, get_connection
from app.services.database import (
    get_database_overview,
    create_support_ticket,
    list_support_tickets,
    resolve_support_ticket,
    get_workspace_state,
    set_active_kb,
    reset_workspace_state,
    ingest_csv_to_postgres,
)
from app.services.guardrails import check_input_guardrail
from app.services.text_to_sql import _check_user_rbac
from app.services.memory import get_history, save_turn, list_messages
from app.services.hitl import detect_hitl_trigger, create_approval_request, list_approvals, decide_approval
from app.services.observability import new_request_id, get_observability_summary
from app.services.security import (
    validate_filename,
    scan_raw_file_bytes,
    scan_uploaded_document,
    scan_user_query,
)

router = APIRouter(prefix="/api")
settings = get_settings()

SAFE_NS_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}$")


def _normalize_user_namespace(ns: str | None) -> str:
    cleaned = (ns or "").strip()
    if cleaned and cleaned.startswith("user-") and SAFE_NS_RE.match(cleaned):
        return cleaned
    return f"user-{uuid.uuid4().hex[:10]}"


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=3000)
    conversation_id: str | None = None
    kb_namespace: str | None = None
    user_timezone: str | None = None
    user_role: str = "user"
    user_name: str = ""


class ApprovalDecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=500)


class FeedbackRequest(BaseModel):
    conversation_id: str = ""
    rating: int = Field(ge=-1, le=1)
    note: str = Field(default="", max_length=500)


class CreateTicketRequest(BaseModel):
    user_name: str = Field(default="User", min_length=1, max_length=120)
    question: str = Field(min_length=2, max_length=2000)


class ResolveTicketRequest(BaseModel):
    answer: str = Field(min_length=2, max_length=4000)


@router.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name}


@router.post("/chat")
def chat(payload: ChatRequest):
    t0 = time.perf_counter()
    new_request_id()
    conv_id = (payload.conversation_id or "").strip() or str(uuid.uuid4())
    ws = get_workspace_state()
    req_ns = (payload.kb_namespace or "").strip()
    if req_ns == settings.pinecone_namespace:
        active_ns = settings.pinecone_namespace
        is_strict_kb = False
    elif req_ns.startswith("user-") and bool(SAFE_NS_RE.match(req_ns)):
        active_ns = req_ns
        is_strict_kb = True
    else:
        active_ns = ws["active_kb_namespace"]
        is_strict_kb = bool(ws["is_custom_kb"])

    # 1. Security scan (SQLi / XSS / shell command injection)
    query_scan = scan_user_query(payload.question)
    if not query_scan.safe:
        log_event("user", "security_input_blocked", {"threats": query_scan.threats, "conversation_id": conv_id})
        raise HTTPException(
            status_code=400,
            detail=f"Security guardrail blocked unsafe input: {'; '.join(query_scan.threats)}",
        )

    # 2. AI Input Guardrail (prompt injection, secret extraction, destructive wipe)
    guard = check_input_guardrail(payload.question)
    if not guard.allowed:
        log_event("user", "guardrail_input_blocked", {"reason": guard.reason, "conversation_id": conv_id})
        write_audit(payload.question, "guardrail_blocked", [f"Input guardrail → BLOCKED ({guard.reason})"], (time.perf_counter() - t0) * 1000.0)
        raise HTTPException(
            status_code=400,
            detail=f"Input guardrail blocked this request ({guard.reason}).",
        )

    # 3. Human-in-the-Loop (HITL) gate for sensitive actions (User mode only; Admin can run CRUD directly)
    is_admin = (payload.user_role or "").lower() == "admin"
    if settings.hitl_enabled and not is_admin:
        hitl_reason = detect_hitl_trigger(payload.question)
        if hitl_reason:
            approval = create_approval_request(payload.question, hitl_reason, requester="user")
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            trace = [
                "Input guardrail → PASS",
                f"HITL gate → PENDING APPROVAL ({hitl_reason})",
            ]
            answer = (
                f"This request ({hitl_reason}) requires approval before any action can be taken.\n\n"
                f"**Approval ID:** `{approval['id']}`\n"
                f"Open **Upload & Console → Approvals** to approve or reject this request."
            )
            write_audit(payload.question, "pending_approval", trace, latency_ms)
            return {
                "answer": answer,
                "source_used": "pending_approval",
                "status": "pending_approval",
                "approval_id": approval["id"],
                "trace": trace,
                "citations": [],
                "rewritten_query": payload.question,
                "conversation_id": conv_id,
                "kb_namespace": active_ns,
                "latency_ms": latency_ms,
            }

    # 4. Pre-router User RBAC check (blocks cross-user / other-employee / EMP-ID requests immediately)
    if not is_admin:
        rbac_denied = _check_user_rbac(payload.question, payload.user_name or "Avtar")
        if rbac_denied:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            trace = ["Input guardrail → PASS", "RBAC Guardrail (USER) → BLOCKED"]
            log_event(payload.user_name or "user", "rbac_sql_blocked", {"question": payload.question[:200], "reason": rbac_denied})
            write_audit(payload.question, "rbac_blocked", trace, latency_ms)
            return {
                "answer": f"🔒 **Access Restricted (USER Mode)**\n\n{rbac_denied}",
                "source_used": "rbac_blocked",
                "status": "rbac_blocked",
                "trace": trace,
                "citations": [{"title": "RBAC Guardrail (USER Mode)", "url": "", "type": "sql"}],
                "rewritten_query": payload.question,
                "conversation_id": conv_id,
                "kb_namespace": active_ns,
                "latency_ms": latency_ms,
                "offer_ticket": False,
            }

    # 4. Run LangGraph workflow with persistent memory & namespace isolation
    try:
        security_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        prior = get_history(conv_id)
        result = ask(
            payload.question,
            history=prior,
            kb_namespace=active_ns,
            strict_user_kb=is_strict_kb,
            conversation_id=conv_id,
            user_timezone=payload.user_timezone or "Asia/Kolkata",
            user_role=payload.user_role,
            user_name=payload.user_name or "Avtar",
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stage_timings = {"security_guardrail_ms": security_ms, **(result.get("stage_timings_ms") or {})}

        trace = ["Input guardrail → PASS"]
        if prior:
            trace.append(f"Memory loaded → {len(prior)} prior messages")
        trace.extend(result.get("trace", []))

        if result.get("output_blocked"):
            log_event("assistant", "guardrail_output_blocked", {
                "reason": result.get("block_reason", ""),
                "conversation_id": conv_id,
            })

        save_turn(conv_id, payload.question, result["answer"])
        write_audit(payload.question, result["source_used"], trace, latency_ms)

        return {
            "answer": result["answer"],
            "source_used": result["source_used"],
            "status": "guardrail_blocked" if result.get("output_blocked") else "answered",
            "trace": trace,
            "citations": result.get("citations", []),
            "retrieved_contexts": [d.page_content[:1200] for d in result.get("kb_docs", [])],
            "rewritten_query": result.get("current_query", payload.question),
            "conversation_id": conv_id,
            "kb_namespace": active_ns,
            "latency_ms": latency_ms,
            "stage_timings_ms": stage_timings,
            "offer_ticket": result["source_used"] == "insufficient_evidence",
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/conversations/{conversation_id}/messages")
def conversation_messages(conversation_id: str):
    return {"conversation_id": conversation_id, "messages": list_messages(conversation_id)}


@router.post("/feedback")
def submit_feedback(payload: FeedbackRequest):
    con = get_connection()
    con.execute(
        "INSERT INTO feedback(created_at, conversation_id, rating, note) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), payload.conversation_id, payload.rating, payload.note),
    )
    con.commit()
    con.close()
    return {"saved": True}


@router.get("/approvals")
def get_approvals(x_user_role: str = Header(default="user")):
    if (x_user_role or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin mode required to view approvals")
    return {"approvals": list_approvals()}


@router.post("/approvals/{approval_id}/decision")
def review_approval(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    x_user_role: str = Header(default="user"),
):
    if (x_user_role or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin mode required to decide approvals")
    record = decide_approval(approval_id, payload.approve, reviewer="admin", note=payload.note)
    if not record:
        raise HTTPException(status_code=404, detail="Pending approval not found")
    return {"approval": record, "executed": False}


@router.get("/admin/observability")
def admin_observability():
    return get_observability_summary()


@router.get("/eval/reports")
def get_eval_reports():
    import json
    from app.core.config import BASE_DIR

    reports_dir = BASE_DIR / "tests" / "evaluation" / "reports"
    latest = None
    retrieval_experiments = None
    history: list[dict] = []

    if reports_dir.exists():
        latest_path = reports_dir / "latest_report.json"
        if latest_path.exists():
            try:
                latest = json.loads(latest_path.read_text(encoding="utf-8"))
            except Exception:
                latest = None

        ret_path = reports_dir / "retrieval_experiments.json"
        if ret_path.exists():
            try:
                retrieval_experiments = json.loads(ret_path.read_text(encoding="utf-8"))
            except Exception:
                retrieval_experiments = None

        for p in sorted(reports_dir.glob("eval-*.json"), reverse=True)[:10]:
            try:
                rep = json.loads(p.read_text(encoding="utf-8"))
                history.append({
                    "experiment_id": rep.get("experiment_id"),
                    "created_at": rep.get("created_at"),
                    "llm_model": rep.get("config", {}).get("llm_model"),
                    "top_k": rep.get("config", {}).get("top_k"),
                    "pass_rate": rep.get("summary", {}).get("pass_rate"),
                    "total_cases": rep.get("summary", {}).get("total_cases"),
                    "p95_latency_ms": rep.get("summary", {}).get("p95_latency_ms"),
                })
            except Exception:
                continue

    return {
        "latest_report": latest,
        "retrieval_experiments": retrieval_experiments,
        "experiment_history": history,
    }


@router.get("/db/overview")
def db_overview():
    return get_database_overview()


@router.get("/workspace")
def workspace_state():
    return get_workspace_state()


@router.post("/workspace/reset")
def workspace_reset():
    state = reset_workspace_state()
    log_event("admin", "workspace_reset", {})
    return {"workspace": state}


@router.post("/tickets")
def create_ticket(payload: CreateTicketRequest):
    ticket = create_support_ticket(payload.user_name, payload.question)
    log_event(payload.user_name, "support_ticket_created", {"ticket_id": ticket["id"]})
    return {"ticket": ticket}


@router.get("/tickets")
def get_tickets(
    x_user_role: str = Header(default="user"),
    x_user_name: str = Header(default=""),
):
    return {"tickets": list_support_tickets(user_role=x_user_role, user_name=x_user_name)}


@router.post("/tickets/{ticket_id}/resolve")
def resolve_ticket(
    ticket_id: int,
    payload: ResolveTicketRequest,
    x_user_role: str = Header(default="user"),
):
    if (x_user_role or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin mode required to resolve tickets")
    ticket = resolve_support_ticket(ticket_id, payload.answer, resolved_by="admin")
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    log_event("admin", "support_ticket_resolved", {"ticket_id": ticket_id})
    return {"ticket": ticket}


@router.post("/ingest")
async def ingest(
    files: list[UploadFile] = File(...),
    kb_namespace: str = Form(default=""),
    x_user_role: str = Header(default="user"),
):
    if not files:
        raise HTTPException(status_code=400, detail="Please upload at least one file.")

    is_admin = (x_user_role or "").lower() == "admin"
    if is_admin:
        # Admin upload creates a fresh shared company KB namespace for BOTH User and Admin
        target_ns = f"org-{uuid.uuid4().hex[:10]}"
    else:
        target_ns = _normalize_user_namespace(kb_namespace)

    upload_dir = Path(settings.upload_dir) / target_ns
    upload_dir.mkdir(parents=True, exist_ok=True)

    indexed_files: list[dict] = []
    csv_tables: list[dict] = []
    all_chunks = []

    for upload in files:
        safe_name, name_threats = validate_filename(upload.filename or "", SUPPORTED)
        if name_threats:
            raise HTTPException(status_code=400, detail=f"Blocked '{upload.filename}': {'; '.join(name_threats)}")

        raw_bytes = await upload.read()
        raw_threats = scan_raw_file_bytes(raw_bytes, safe_name)
        if raw_threats:
            log_event("user", "security_upload_blocked", {"file": safe_name, "threats": raw_threats})
            raise HTTPException(status_code=400, detail=f"Security scan failed for '{safe_name}': {'; '.join(raw_threats)}")

        suffix = Path(safe_name).suffix.lower()

        # CSV files go directly into PostgreSQL as real queryable SQL tables!
        if suffix == ".csv":
            csv_text = raw_bytes.decode("utf-8-sig", errors="replace")
            scan_result = scan_uploaded_document(safe_name, raw_bytes, csv_text, SUPPORTED)
            if not scan_result.safe:
                log_event("user", "security_upload_blocked", {"file": safe_name, "threats": scan_result.threats})
                raise HTTPException(
                    status_code=400,
                    detail=f"Security scan blocked '{safe_name}': {'; '.join(scan_result.threats)}",
                )
            try:
                csv_info = ingest_csv_to_postgres(safe_name, raw_bytes)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Failed to load CSV '{safe_name}' into PostgreSQL: {exc}") from exc
            dest = upload_dir / safe_name
            dest.write_bytes(raw_bytes)
            csv_tables.append({**csv_info, "file": safe_name})
            continue

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(raw_bytes)
            tmp_path = Path(tmp.name)

        try:
            docs = load_file(tmp_path)
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"Failed to parse '{safe_name}': {exc}") from exc
        finally:
            tmp_path.unlink(missing_ok=True)

        extracted_text = "\n".join(d.page_content for d in docs)
        scan_result = scan_uploaded_document(safe_name, raw_bytes, extracted_text, SUPPORTED)
        if not scan_result.safe:
            log_event("user", "security_upload_blocked", {"file": safe_name, "threats": scan_result.threats})
            raise HTTPException(
                status_code=400,
                detail=f"Security scan blocked '{safe_name}': {'; '.join(scan_result.threats)}",
            )

        dest = upload_dir / safe_name
        dest.write_bytes(raw_bytes)
        for d in docs:
            d.metadata["source"] = str(dest)

        file_chunks = chunk_documents(docs)
        all_chunks.extend(file_chunks)
        indexed_files.append({
            "file": safe_name,
            "chunks": len(file_chunks),
            "modalities": sorted({d.metadata.get("modality", "text") for d in docs}),
        })

    ids = []
    if all_chunks:
        ids = add_documents(all_chunks, namespace=target_ns)
        if is_admin:
            set_active_kb(target_ns, indexed_files, replace=True)

    log_event("admin" if is_admin else "user", "documents_indexed", {
        "namespace": target_ns if all_chunks else "",
        "files": [f["file"] for f in indexed_files],
        "csv_tables": [c["table"] for c in csv_tables],
        "chunks": len(all_chunks),
    })
    ws = get_workspace_state()
    return {
        "message": "Files scanned and processed (CSV saved to PostgreSQL, docs/images indexed into KB)",
        "scope": "shared_company" if is_admin else "user_session",
        "namespace": target_ns if all_chunks else ws["active_kb_namespace"],
        "files": indexed_files,
        "csv_tables": csv_tables,
        "total_chunks": len(all_chunks),
        "ids_created": len(ids),
        "workspace": ws,
    }
