"""Isolated survey browser fixture; reuses the mail-free task test account."""
import json
from task_ui_app import app
from app.forms import clean_schema
from app import live as lv
from app.db import Form, LivePoll, LiveQuestion, SessionLocal, User, set_setting
from sqlalchemy import select

with SessionLocal() as db:
    set_setting(db,'module_polls','1')
    set_setting(db,'module_forms','1')
    user=db.scalar(select(User).where(User.email=='browser@example.org'))
    user.permissions='tasks,tasks_manage,votes,polls,forms,internal_forms'
    poll=LivePoll(owner_id=user.id,title='Feedback zur Bürgerversammlung',public_token='browser-survey-sample-token')
    db.add(poll);db.flush()
    question=LiveQuestion(poll_id=poll.id,position=0,title='',kind='single')
    assert not lv.apply_question(question,{'kind':'single','title':'Was ist Ihnen wichtig?','options':'Mobilität\nZusammenleben\nNatur'})
    db.add(question)
    db.add(Form(owner_id=user.id,title='Eigenständiges Formular',schema_json='[]',active=False))
    for kind, title in [('short', 'Kurze Rückmeldung'), ('address', 'Postanschrift')]:
        schema = clean_schema([{'id':'field', 'type':kind, 'title':title}])
        db.add(Form(owner_id=user.id, title=title, schema_json=json.dumps(schema),
                    public_token='browser-form-assets-'+kind, active=True))
    fields = clean_schema([{'id': 'purpose', 'type': 'short', 'title': 'Zweck', 'required': True},
                           {'type': 'pagebreak', 'title': 'Details'},
                           {'id': 'note', 'type': 'long', 'title': 'Notiz', 'required': True}])
    db.add(Form(owner_id=user.id, title='Interner Fortbildungsantrag', schema_json=json.dumps(fields),
                internal=True, active=True, draft_days=30, public_token='browser-form-draft-example'))
    public_fields = clean_schema([*fields, {'id': 'proof', 'type': 'file', 'title': 'Nachweis',
                                           'required': True, 'file_types': ['pdf']}])
    db.add(Form(owner_id=user.id, title='Öffentlicher Musterantrag', schema_json=json.dumps(public_fields),
                internal=False, active=True, draft_days=30, public_token='browser-form-public-draft'))
    db.commit()
