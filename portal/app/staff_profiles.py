"""Scoped service-only edits of the existing encrypted user profile."""
import hashlib
import json

from sqlalchemy import select

from . import organization, profiles
from .org_models import OrgMembership
from .security import decrypt, encrypt

ROLE = organization.STAFF_PROFILE_ROLE
# Organization, leadership, cost allocation and rooms have separate authoritative editors.
GROUPS = (
    ('Dienstkontakt', ('work_phone', 'job_title')),
    ('Dienstanschrift', ('work_street', 'work_house_no', 'work_zip', 'work_city',
                        'work_district', 'work_region', 'work_country')),
)
FIELDS = {k: profiles.FIELDS[k] for _, keys in GROUPS for k in keys}
FORM_GROUPS = [(title, [FIELDS[k] for k in keys]) for title, keys in GROUPS]
PROTECTED_ROLES = {'lead', 'deputy', ROLE}
PROTECTED_PERMISSIONS = {'users', 'orgs', 'org_roles', 'org_members'}


def target_allowed(actor, target, roles=()):
    if not actor.active or not target or not target.active:
        return False
    if actor.is_admin:
        return True
    return (actor.id != target.id and not target.is_admin
            and not target.perms.intersection(PROTECTED_PERMISSIONS)
            and not PROTECTED_ROLES.intersection(roles))


def scope(db, actor, target):
    """Primary active unit only, never inferred from personal text or secondary/group roles."""
    if not target_allowed(actor, target):
        return False, None
    oid = db.scalar(select(OrgMembership.org_id).where(
        OrgMembership.user_id == target.id, OrgMembership.is_primary.is_(True)))
    if actor.is_admin:
        return True, oid
    if oid is None or not organization.allows(db, actor, oid, ROLE):
        return False, None
    return target_allowed(actor, target, (grant.role for grant in organization.grants(db, target))), oid


def revision(ciphertext):
    return hashlib.sha256((ciphertext or '').encode()).hexdigest()


def updated(ciphertext, raw):
    """Change only submitted public-service fields; preserve even unknown private keys."""
    try:
        values = json.loads(decrypt(ciphertext) if ciphertext else '{}')
    except (ValueError, TypeError):
        values = None
    if not isinstance(values, dict):
        raise ValueError('Das Profil kann nicht sicher gelesen werden. Es wurde nichts gespeichert.')
    supplied = {key: raw[key] for key in FIELDS if key in raw}
    if not supplied:
        raise ValueError('Es wurden keine dienstlichen Angaben übermittelt.')
    clean = profiles.clean(supplied)
    changed = []
    for key in supplied:
        value = clean.get(key, '')
        if value == values.get(key, ''):
            continue
        changed.append(key)
        if value:
            values[key] = value
        else:
            values.pop(key, None)
    if not changed:
        return ciphertext, []
    return encrypt(json.dumps(values, ensure_ascii=False)), changed
