"""Isolated synthetic workflow fixture; never start workers or deliver mail."""
from app import main, workflow as wf
from app.db import SessionLocal, Organization, User, init_db, set_setting
from app.security import hash_password

init_db()
with SessionLocal() as db:
    set_setting(db, "module_forms", "1")
    set_setting(db, "module_applications", "1")
    admin = User(name="Importprüfung", email="workflow-browser@example.invalid",
                 password_hash=hash_password("browser-test-password"), is_admin=True)
    target = Organization(name="Zielorganisation", kind="abteilung", active=True)
    wrong = Organization(name="Fremde Zielorganisation", kind="abteilung", active=True)
    db.add_all([admin, target, wrong])
    db.flush()
    for profile in ("Desktop", "Mobil"):
        wf.import_process(db, {
            "name": f"Importprüfung {profile}",
            "definition": {"end_inform": False, "steps": [
                {"id": "automatic", "type": "auto", "name": "Zuständigkeit",
                 "actions": [{"type": "assign", "org_id": wrong.id}]}
            ]},
        }, admin)
    db.commit()
main._module_cache["at"] = 0
app = main.app
