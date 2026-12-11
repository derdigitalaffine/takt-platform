"""Explicit, non-public administration of duty details."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import organization, profiles, staff_profiles as sp
from .db import User
from .main import app, check_csrf, current_user, flash, get_db, redirect, render
from .org_models import OrgState


def _access(db, actor, uid):
    target = db.get(User, uid)
    permitted, org_id = sp.scope(db, actor, target)
    if not permitted:
        raise HTTPException(403, 'Für dieses Dienstprofil fehlt die Berechtigung.')
    return target, org_id


def _page(request, actor, target, org_id, error='', values=None):
    if values is None:
        data = profiles.read(target)
        values = {key: data.get(key, '') for key in sp.FIELDS}
    response = render(
        request, 'staff_profile.html', actor, staff_name=target.name, staff_id=target.id,
        field_groups=sp.FORM_GROUPS, values=values, error=error,
        revision=sp.revision(target.profile_data_enc),
        back_url='/admin/users' if actor.is_admin else f'/admin/organization?unit={org_id}#org-members',
    )
    response.headers['Cache-Control'] = 'private, no-store'
    if error:
        response.status_code = 422
    return response


@app.get('/admin/staff-profile/{uid:int}')
def staff_profile(request: Request, uid: int, actor: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    target, org_id = _access(db, actor, uid)
    return _page(request, actor, target, org_id)


@app.post('/admin/staff-profile/{uid:int}', dependencies=[Depends(check_csrf)])
async def staff_profile_save(request: Request, uid: int, actor: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    form = await request.form()
    # Coordinate with organization changes (assignment and grant removal).
    db.scalar(select(OrgState.id).where(OrgState.id == 1).with_for_update())
    target, org_id = _access(db, actor, uid)
    before = target.profile_data_enc
    if form.get('revision') != sp.revision(before):
        raise HTTPException(409, 'Das Profil wurde inzwischen geändert. Bitte neu laden.')
    try:
        after, fields = sp.updated(before, form)
    except ValueError as exc:
        data = profiles.read(target)
        values = {k: str(form.get(k, data.get(k, '')))[:f[3]] for k, f in sp.FIELDS.items()}
        return _page(request, actor, target, org_id, str(exc), values)
    if fields:
        result = db.execute(update(User).where(
            User.id == uid, User.profile_data_enc == before,
        ).values(profile_data_enc=after))
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(409, 'Das Profil wurde inzwischen geändert. Bitte neu laden.')
        organization.audit(db, actor, org_id, 'staff_profile_edit', user=uid, fields=sorted(fields))
        db.commit()
        flash(request, 'Dienstliche Angaben wurden gespeichert.')
    return redirect(f'/admin/staff-profile/{uid}')
