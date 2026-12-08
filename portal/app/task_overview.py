"""One permission-preserving view of work; each source remains responsible for actions."""
from datetime import date, datetime, timedelta
from .db import utcnow, to_local

SCOPES = {'all': 'Alle', 'personal': 'Persönlich', 'proxy': 'Vertretung', 'group': 'Gruppenaufgaben'}
SOURCES = {"kita_be": "Kita-Betriebserlaubnisse", 'all': 'Alle Bereiche', 'application': 'Anträge', 'circulation': 'Umläufe', 'resource': 'Ressourcenbuchung', 'native': 'Aufgaben', 'leave': 'Urlaubsplanung', 'anliegen': 'Interne Anliegen', 'anliegen_process': 'Anliegenprozesse', 'survey': 'Umfragen'}


def collect(db, user, modules, *, now=None):
    from . import workflow, circulations, resources
    now = now or utcnow()
    ready, pool, waiting, delegated, history, managed, archive = [], [], [], [], [], [], []
    source_modules = {"kita_be": "kita_be", 'application': 'applications', 'circulation': 'circulations', 'resource': 'resources', 'native': 'tasks', 'leave': 'calendars', 'anliegen': 'anliegen', 'anliegen_process': 'anliegen'}
    sources = {key: label for key, label in SOURCES.items() if key == 'all' or source_modules.get(key) in modules
               or (key == 'survey' and bool(modules & {'forms', 'polls'}))}

    from .kita_be_tasks import eligible as kita_eligible
    if "tasks" not in modules or not kita_eligible(user):
        sources.pop("kita_be", None)
    resource_scopes = {}

    def resource_scope(resource):
        # shares.access_level includes substitutions; inspect direct authority
        # here only to label existing permitted work, never to expand access.
        from sqlalchemy import or_, select
        from .db import GroupMember, ResourceShare
        if not getattr(resource, 'id', None):
            return 'personal'
        if resource.id in resource_scopes:
            return resource_scopes[resource.id]
        groups = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
        direct = bool(user.is_admin or resource.owner_id == user.id or resource.manager_user_id == user.id)
        if not direct:
            direct = max(db.scalars(select(ResourceShare.level).where(ResourceShare.resource_id == resource.id,
                         or_(ResourceShare.user_id == user.id, ResourceShare.group_id.in_(groups)))), default=0) >= 3
        if not direct and resource.manager_group_id:
            direct = bool(db.scalar(select(GroupMember.user_id).where(GroupMember.group_id == resource.manager_group_id,
                                                                     GroupMember.user_id == user.id)))
        resource_scopes[resource.id] = 'personal' if direct else 'proxy'
        return resource_scopes[resource.id]

    def entry(source, title, href, action, due=None, scope='personal', detail='', icon='fa-list-check', **extra):
        return dict(source=source, source_label=SOURCES[source], title=title, href=href, action=action,
                    due=due, scope=scope, detail=detail, icon=icon, late=bool(due and due < now), **extra)

    process_work = []
    shadow_case_ids = set()
    if 'anliegen' in modules:
        from . import anliegen_process_hub as process_hub
        process_work = process_hub.work_items(db, user)
        shadow_case_ids = {row["case"].id for row in process_work}
    if 'calendars' in modules:
        from sqlalchemy import select, or_
        from .leave_extensions import LeaveInbox
        from .leave_admin import removed_ids
        # Administrative deletions are audit notifications, not pending work.
        # Keep their receipt in the personal leave inbox, not in the task queue.
        notices = select(LeaveInbox).where(
            LeaveInbox.user_id == user.id, LeaveInbox.read.is_(False),
            or_(LeaveInbox.request_id.is_(None), LeaveInbox.request_id.not_in(removed_ids())),
            ~LeaveInbox.title.like('Urlaubsabwesenheit administrativ gelöscht%'),
        ).order_by(LeaveInbox.id.desc()).limit(200)
        for notice in db.scalars(notices):
            ready.append(entry('leave', notice.title,
                               f'/urlaub/vorgang/{notice.request_id}' if notice.request_id else '/urlaub',
                               'Ansehen', icon='fa-calendar-check', detail='Urlaubsplanung · neuer Hinweis',
                               leave_notice_id=notice.id))
    if 'tasks' in modules:
        from . import tasks as native
        from .task_models import Task, TaskCheck
        from sqlalchemy import func, select
        from sqlalchemy.orm import joinedload
        from .kita_be_tasks import represented as kita_represented, eligible as kita_eligible
        proxy_ids = kita_represented(db, user) if "kita_be" in modules and kita_eligible(user) else set()
        rows = db.scalars(native.visible_query(user).options(joinedload(Task.assignee))).all()
        visible_ids = {task.id for task in rows}
        predecessors_by_task = native.blockers_by_task(db, visible_ids)
        check_counts = {}
        ids = list(visible_ids)
        for offset in range(0, len(ids), 500):
            for task_id, total, done in db.execute(
                select(TaskCheck.task_id, func.count(), func.count().filter(TaskCheck.done.is_(True)))
                .where(TaskCheck.task_id.in_(ids[offset:offset + 500])).group_by(TaskCheck.task_id)
            ):
                check_counts[task_id] = (total, done)
        for task in rows:
            # A parent Anliegen task remains stored and retains its history,
            # but the actual open process step is the single actionable item
            # for this user in the combined view.
            if (task.source_type == 'anliegen'
                    and task.source_id.isdigit()
                    and int(task.source_id) in shadow_case_ids):
                continue
            predecessors = predecessors_by_task.get(task.id, [])
            blocked = bool(predecessors)
            proxy = task.source_type == "kita_be" and task.assignee_id in proxy_ids
            own = task.assignee_id == user.id or proxy
            review = task.status == 'review' and task.creator_id == user.id
            check_total, check_done = check_counts.get(task.id, (0, 0))
            may_plan = native.may_edit(user, task)
            detail = native.STATUSES[task.status] + ' · ' + task.responsible_name
            if task.creator_id == user.id and not own:
                detail += ' · ' + ('noch nicht geöffnet' if not task.seen_at else 'geöffnet')
            if task.starts_at and task.starts_at > now:
                detail += f' · Start am {to_local(task.starts_at):%d.%m.%Y}'
            item = entry(task.source_type if task.source_type in {'anliegen', 'kita_be'} else 'native', task.title, f'/aufgaben/{task.id}', 'Freigabe prüfen' if review else 'Öffnen', task.due_at,
                         scope="proxy" if proxy else "personal", detail=detail + (" · Vertretung" if proxy else ""), native_id=task.id, status=task.status, priority=task.priority, tags=task.tags,
                         assignee=task.responsible_name, due_has_time=task.due_has_time, updated_at=task.updated_at, seen_at=task.seen_at,
                         starts_at=task.starts_at, blocked=blocked, version=task.version, may_work=native.may_work(user,task), may_plan=(not task.archived_at and task.status not in {'done','cancelled'} and may_plan),
                         check_total=check_total, check_done=check_done, review_for_me=review and may_plan,
                         status_choices=native.status_choices(user,task,blocked=blocked,unfinished=check_done < check_total),
                         dependencies=[dict(id=b.id, title=b.title) for b in predecessors if b.id in visible_ids])
            if task.archived_at:
                item['late'] = False
                archive.append(item)
                continue
            if task.status in {'done', 'cancelled'}:
                item['late'] = False
            managed.append(dict(item))
            if task.status in {'done', 'cancelled'}:
                item['late'] = False
                history.append(item)
            if task.creator_id == user.id and not own:
                delegated.append(dict(item))
            if task.status in {'done', 'cancelled'}:
                continue
            if (own and task.status != 'review') or review:
                if blocked or (task.starts_at and task.starts_at > now):
                    item['late'] = False
                    waiting.append(item)
                else:
                    ready.append(item)
            elif own or task.creator_id == user.id or (task.source_type != "kita_be" and not native.manager(user)):
                item['late'] = False
                waiting.append(item)
    # Anliegen that are not represented by a native task remain actionable.
    # Avoid duplicate entries when an Anliegen already has a linked native task.
    if 'anliegen' in modules:
        from sqlalchemy import select
        from .anliegen_models import Anliegen
        from . import anliegen as intake
        for case in db.scalars(intake.visible_query(user).where(
            Anliegen.assignee_id == user.id,
            Anliegen.status.not_in(('done', 'closed')),
        ).order_by(Anliegen.updated_at.desc()).limit(250)):
            if (case.task_id and 'tasks' in modules) or case.id in shadow_case_ids:
                continue
            info = intake.STATUSES.get(case.status, 'Offen') + ' · ' + case.category.title
            item = entry('anliegen', case.display_title, f'/anliegen/{case.id}',
                         'Bearbeiten', detail=info,
                         icon='fa-lock' if case.confidential else 'fa-inbox',
                         status=case.status, priority='normal')
            (waiting if case.status == 'unassigned' else ready).append(item)
        for item in process_work:
            case, run, task = item["case"], item["run"], item["task"]
            # Only already authorized worker-visible steps are materialized;
            # the entry links to the real source, never a mirrored Task.
            detail = f'ANL-{case.id:06d} · {case.category.title} · Prozesslauf #{run.id}'
            scope = item["scope"]
            work = entry(
                'anliegen_process', task.name,
                f'/anliegen/{case.id}#prozess-schritt-{task.id}',
                'Bearbeiten', task.due_at, scope,
                detail=detail,
                icon='fa-stamp' if task.kind == 'approval' else 'fa-list-check',
                status='open', priority='normal', anliegen_process_task_id=task.id)
            (pool if scope == 'group' else ready).append(work)
    if 'applications' in modules:
        for task in workflow.my_tasks(db, user):
            response = task.response
            scope = 'group' if not task.assignee_id else 'personal' if task.assignee_id == user.id else 'proxy'
            detail = f'{response.ref_no} · {response.form.title}'
            if scope == 'group': detail += f' · {task.group.name if task.group else "Gruppenaufgabe"}'
            if scope == 'proxy': detail += f' · Als Vertretung für {task.assignee.name if task.assignee else "Beschäftigte"}'
            item = entry('application', task.name, f'/forms/{response.form_id}/applications/{response.id}#schritt',
                         'Bearbeiten', task.due_at, scope, detail, workflow.STEP_TYPES.get(task.kind, ('', 'fa-list-check'))[1],
                         claim_url=f'/forms/{response.form_id}/applications/{response.id}/task/{task.id}' if scope == 'group' else '')
            (pool if scope == 'group' else ready).append(item)
        for request in workflow.waiting_requests(db, user):
            response = request.response
            item = entry('application', request.title, f'/forms/{response.form_id}/applications/{response.id}#nachforderungen',
                         'Ansehen', request.due_at, detail=f'{response.ref_no} · wartet auf Antragsteller:innen', icon='fa-hourglass-half')
            item['late'] = False
            waiting.append(item)
    if modules & {'forms', 'polls'}:
        from . import my_surveys
        for participation in my_surveys.collect(db, user, modules):
            # Only genuinely open invitations are actionable; a submitted
            # answer never appears again in the outstanding task queue.
            if participation['status'] != 'open' or not participation['url']:
                continue
            label = {'form': 'Formularumfrage', 'poll': 'Terminumfrage',
                     'vote': 'Abstimmung'}[participation['kind']]
            ready.append(entry('survey', participation['title'], participation['url'],
                               participation['action'], participation['due'],
                               detail=label + ' · Persönliche Teilnahme',
                               icon={'form': 'fa-clipboard-list', 'poll': 'fa-calendar-check',
                                     'vote': 'fa-check-to-slot'}[participation['kind']]))
    if 'circulations' in modules:
        for task in circulations.pending_tasks(db, user):
            detail = task['action'] + f' · {task["done"]} / {task["required"]} Nachweise'
            detail += f' · als Vertretung für {task["recipient_name"]}' if task['proxy'] else ' · persönlich bestätigen'
            if not task['ready']:
                detail += ' · Umlauf nach Ablehnung gestoppt' if task['stopped'] else ' · Sie sind später an der Reihe – wartet auf vorherige Station'
            item = entry('circulation', task['title'], f'/umlaeufe/{task["row"].id}?recipient={task["recipient_id"]}',
                         'Bearbeiten' if task['ready'] else 'Ansehen', task['due'], 'proxy' if task['proxy'] else 'personal', detail,
                         'fa-user-check' if task['ready'] else 'fa-hourglass-half')
            if not task['ready']: item['late'] = False
            (ready if task['ready'] else waiting).append(item)
    if 'resources' in modules:
        for task in resources.booking_tasks(db, user):
            booking = task['booking']
            ready.append(entry('resource', task['label'] + ': ' + booking.resource.name, task['href'], 'Öffnen', task['due'], scope=resource_scope(booking.resource),
                               detail=f'{booking.ref} · {resources.when_text(booking)} · {booking.name}' + (f' · {task["note"]}' if task['note'] else ''), icon=task['icon']))
    def order(item): return (not item['late'], item['due'] or datetime.max, item['source'], item['title'], item['href'])
    for items in (ready, pool, waiting, delegated, history, managed, archive): items.sort(key=order)
    return dict(ready=ready, pool=pool, waiting=waiting, delegated=delegated, history=history, managed=managed, archive=archive, sources=sources, count=len(ready), overdue=sum(t['late'] for t in ready),
                group_count=len(pool), waiting_count=len(waiting), now=now, available=bool(modules & {'applications', 'resources', 'circulations', 'tasks', 'anliegen', 'forms', 'polls'}))


PERSPECTIVES = {'all': 'Jetzt bearbeiten', 'today': 'Heute', 'upcoming': 'Demnächst', 'overdue': 'Überfällig',
                'in_progress': 'In Bearbeitung', 'review': 'Freigaben prüfen', 'delegated': 'Delegiert von mir', 'group': 'Für meine Gruppen',
                'proxy': 'Vertretung', 'waiting': 'Wartet / geplant', 'history': 'Abgeschlossen', 'archive': 'Archiv', 'managed': 'Alle Aufgaben verwalten'}


DEADLINE_GROUPS = (
    ('overdue', 'Überfällig', 'fa-clock'),
    ('today', 'Heute fällig', 'fa-calendar-day'),
    ('week', 'Nächste 7 Tage', 'fa-calendar-week'),
    ('later', 'Später', 'fa-calendar-days'),
    ('undated', 'Ohne Frist', 'fa-inbox'),
)


def deadline_groups(items, now):
    """Group only actionable work; preserve sorting inside each time window."""
    today = to_local(now).date()
    buckets = {key: [] for key, _, _ in DEADLINE_GROUPS}
    for item in items:
        due = to_local(item['due']).date() if item['due'] else None
        if not due:
            key = 'undated'
        elif item['late']:
            key = 'overdue'
        elif due == today:
            key = 'today'
        elif due <= today + timedelta(days=7):
            key = 'week'
        else:
            key = 'later'
        buckets[key].append(item)
    return [dict(key=key, label=label, icon=icon, items=buckets[key])
            for key, label, icon in DEADLINE_GROUPS if buckets[key]]


def filtered(view, scope='all', source='all', *, perspective='all', priority='all', status='all', tag='', query='', sort='due', since='', until=''):
    scope = scope if scope in SCOPES else 'all'
    available_sources = view.get('sources', SOURCES)
    source = source if source in available_sources else 'all'
    perspective = perspective if perspective in PERSPECTIVES else 'all'
    today = to_local(view['now']).date()
    result = dict(view, scope=scope, source=source, scopes=SCOPES, sources=available_sources,
                  perspective=perspective, perspectives=PERSPECTIVES, priority=priority, status=status, tag=tag, query=query, sort=sort, since=since, until=until)
    for key in ('ready', 'pool', 'waiting', 'delegated', 'history', 'managed', 'archive'):
        result[key] = [dict(item) for item in view.get(key, []) if
                       (scope == 'all' or item['scope'] == scope) and (source == 'all' or item['source'] == source)
                       and (priority == 'all' or item.get('priority', 'normal') == priority)
                       and (status == 'all' or item.get('status', 'open') == status)
                       and (not tag or tag.casefold() in [t.casefold() for t in item.get('tags', '').split(',')])
                       and (not query or query.casefold() in (item['title'] + ' ' + item['detail']).casefold())
                       and (not since or (item['due'] and to_local(item['due']).date().isoformat() >= since))
                       and (not until or (item['due'] and to_local(item['due']).date().isoformat() <= until))]
        if sort == 'priority': result[key].sort(key=lambda t: {'urgent':0,'high':1,'normal':2,'low':3}.get(t.get('priority','normal'),2))
        elif sort == 'assignee': result[key].sort(key=lambda t: t.get('assignee','').casefold())
        elif sort == 'status': result[key].sort(key=lambda t: t.get('status','open'))
    result['perspective_counts'] = {
        'all': len(result['ready']), 'overdue': sum(bool(item['late']) for item in result['ready']),
        'today': sum(bool(item['due'] and to_local(item['due']).date() == today) for item in result['ready']),
        'group': len(result['pool']), 'waiting': len(result['waiting']),
        'review': sum(bool(item.get('review_for_me')) for item in result['ready']),
    }
    if perspective == 'group':
        result['ready'], result['pool'], result['waiting'] = result['pool'], [], []
    elif perspective == 'waiting':
        result['ready'], result['pool'], result['waiting'] = result['waiting'], [], []
    elif perspective in {'delegated', 'history', 'managed', 'archive'}:
        result['ready'], result['pool'], result['waiting'] = result[perspective], [], []
    elif perspective != 'all':
        def matches(t):
            due = to_local(t['due']).date() if t['due'] else None
            if perspective == 'today': return due == today
            if perspective == 'upcoming': return bool(due and due > today)
            if perspective == 'overdue': return t['late']
            if perspective == 'in_progress': return t.get('status') == 'in_progress'
            if perspective == 'review': return t.get('review_for_me', False)
            if perspective == 'proxy': return t['scope'] == 'proxy'
            return True
        result['ready'] = [t for t in result['ready'] if matches(t)]
        result['pool'], result['waiting'] = [], []
    result['result_count'] = sum(len(result[k]) for k in ('ready', 'pool', 'waiting'))
    return result


def planning_context(view, mode, chosen):
    """Project filtered work only into the selected planning view."""
    if mode not in {"calendar", "timeline"}:
        return {}

    items = list({item["href"]: item for key in ("ready", "pool", "waiting") for item in view[key]}.values())
    today = to_local(view["now"]).date()
    if mode == "timeline":
        timeline_start = today - timedelta(days=7)
        timeline_end = today + timedelta(days=28)
        timeline = []
        for item in items:
            due = to_local(item["due"]).date() if item["due"] else None
            start = to_local(item["starts_at"]).date() if item.get("starts_at") else due
            finish = due or start
            left = max(0, min(100, (start - timeline_start).days / 35 * 100)) if start else 0
            width = max(2, min(100 - left, ((finish - start).days + 1) / 35 * 100)) if start else 0
            timeline.append(dict(item=item, left=round(left, 2), width=round(width, 2)))
        return dict(timeline=timeline, timeline_start=timeline_start, timeline_end=timeline_end)

    from calendar import Calendar
    calendar = {}
    for item in items:
        day = to_local(item["due"]).date().isoformat() if item["due"] else ""
        calendar.setdefault(day, []).append(item)
    try:
        anchor = date.fromisoformat(chosen.get("date", ""))
    except ValueError:
        anchor = today
    period = "week" if chosen.get("period") == "week" else "month"
    if period == "week":
        first = anchor - timedelta(days=anchor.weekday())
        days = [first + timedelta(days=i) for i in range(7)]
        previous, following = first - timedelta(days=7), first + timedelta(days=7)
        period_label = first.strftime("%d.%m.") + " – " + days[-1].strftime("%d.%m.%Y")
    else:
        first = anchor.replace(day=1)
        days = list(Calendar().itermonthdates(first.year, first.month))
        previous = (first - timedelta(days=1)).replace(day=1)
        following = (first + timedelta(days=32)).replace(day=1)
        months = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
                  "September", "Oktober", "November", "Dezember")
        period_label = months[first.month - 1] + " " + str(first.year)
    calendar_days = [dict(day=d, items=calendar.get(d.isoformat(), []), outside=d.month != anchor.month, today=d == today)
                     for d in days]
    return dict(calendar_days=calendar_days, undated=calendar.get("", []), period=period,
                period_label=period_label, previous=previous.isoformat(), following=following.isoformat())
