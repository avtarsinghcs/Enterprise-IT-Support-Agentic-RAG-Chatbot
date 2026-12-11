"""Shared pytest fixtures using isolated temporary SQLite databases (never touches prod DB)."""
from pathlib import Path
import sys
import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """Redirect audit_db_path, database_url, and upload_dir to tmp_path for safe testing."""
    import app.core.config as cfg
    import app.services.audit as audit_mod
    import app.services.database as db_mod

    test_audit = str(tmp_path / "test_audit.db")
    test_ent_db = f"sqlite:///{(tmp_path / 'test_enterprise.db').as_posix()}"
    test_uploads = str(tmp_path / "uploads")

    settings = cfg.get_settings()
    monkeypatch.setattr(settings, "audit_db_path", test_audit)
    monkeypatch.setattr(settings, "database_url", test_ent_db)
    monkeypatch.setattr(settings, "upload_dir", test_uploads)
    monkeypatch.setattr(audit_mod, "settings", settings)
    monkeypatch.setattr(db_mod, "settings", settings)
    monkeypatch.setattr(db_mod, "_engine", None)

    audit_mod.init_db()
    db_mod.init_enterprise_db()
    yield {"audit_db": test_audit, "database_url": test_ent_db, "uploads": test_uploads}
    if db_mod._engine is not None:
        db_mod._engine.dispose()
        db_mod._engine = None


@pytest.fixture()
def api_client(isolated_env):
    from app.main import app
    with TestClient(app) as client:
        yield client
