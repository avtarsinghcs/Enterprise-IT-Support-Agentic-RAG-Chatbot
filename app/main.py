from pathlib import Path
import threading
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from app.api.routes import router
from app.core.config import get_settings, BASE_DIR
from app.core.logging import configure_logging
from app.services.audit import init_db, get_connection
from app.services.database import init_enterprise_db
from app.services.observability import initialize_observability


configure_logging()
initialize_observability()
settings = get_settings()
init_db()
init_enterprise_db()


def _warmup_vectorstore():
    """Pre-warm Pinecone index connection in background to eliminate first-request cold-start latency."""
    try:
        if settings.pinecone_api_key:
            from app.rag.vectorstore import get_vectorstore
            get_vectorstore(namespace=settings.pinecone_namespace)
    except Exception:
        pass


threading.Thread(target=_warmup_vectorstore, daemon=True).start()


app = FastAPI(title=settings.app_name, version="1.0.0")

app.include_router(router)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request, "app_name": settings.app_name})


@app.get("/health/live")
def health_live():
    return {"status": "alive"}


@app.get("/health/ready")
def health_ready():
    con = get_connection()
    con.execute("SELECT 1").fetchone()
    con.close()
    return {"status": "ready"}