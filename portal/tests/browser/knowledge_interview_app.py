"""Isolated test portal for the interview browser journey."""
import os

os.environ.update(PORTAL_BASE_URL="http://127.0.0.1:8782",
                  PORTAL_SECRET_KEY="knowledge-interview-browser-secret-longer-than-32",
                  JWT_APP_SECRET="knowledge-interview-browser-jwt-longer-than-32")
from app.db import SessionLocal, User, init_db, set_setting
from app.knowledge_models import KnowledgeSpace
from app.main import app
from app.security import hash_password

init_db()
with SessionLocal() as db:
    set_setting(db, "module_knowledge", "1")
    set_setting(db, "module_ai", "0")
    author = User(email="interview@example.org", name="Wissen Test",
                  permissions="knowledge_read,knowledge_edit",
                  password_hash=hash_password("test-browser-passwort"))
    db.add(author)
    db.flush()
    db.add(KnowledgeSpace(title="Test-Sachgebiet", description="", owner_id=author.id))
    db.commit()
