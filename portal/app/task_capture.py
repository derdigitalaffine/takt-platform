"""Small German parser: proposals only, never writes or guesses ambiguous people."""
import re
from calendar import isleap
from datetime import date, timedelta

from . import tasks
from .db import to_local, utcnow

WEEKDAYS = ['montag', 'dienstag', 'mittwoch', 'donnerstag', 'freitag', 'samstag', 'sonntag']
PRIORITY = {'dringend': 'urgent', 'hoch': 'high', 'mittel': 'normal', 'normal': 'normal', 'niedrig': 'low'}
_DATE = re.compile(
    r"(?<!\w)(?P<deadline>bis\s+)?(?P<value>übermorgen|morgen|heute|(?:nächsten?\s+)?(?:"
    + "|".join(WEEKDAYS) + r")|\d{1,2}\.\d{1,2}\.(?:\d{4})?)(?!\w)",
    re.I,
)
_CLOCK = re.compile(r"(?<![\w:])(?:um\s+)?(\d{1,2})(?:(?::(\d{2}))(?:\s*Uhr)?|\s*Uhr)(?!\w)", re.I)


_MENTION = re.compile(r'(?<!\S)@(?:"([^"]+)"|([\w.\-]+))')


def _mask_mentions(text):
    # Keep offsets but keep dates/clocks inside quoted names out of the scan.
    return _MENTION.sub(lambda match: "\0" * len(match[0]), text)


def parse(text, people, user_id, *, now=None):
    original = text.strip()
    rest = original
    today = to_local(now or utcnow()).date()
    result = dict(title=original, assignee_id=str(user_id), priority='normal', tags='', due_date='', due_time='')
    notices, candidates = [], []
    tag_names = re.findall(r'(?<!\S)#([\w-]{1,40})(?=\s|$)', rest)
    if tag_names:
        result['tags'] = ','.join(dict.fromkeys(tag_names))
        rest = re.sub(r'(?<!\S)#[\w-]{1,40}(?=\s|$)', '', rest)
    priority = re.search(r'(?<!\S)!(' + '|'.join(PRIORITY) + r')(?=\s|$)', rest, re.I)
    if priority:
        result['priority'] = PRIORITY[priority[1].lower()]
        rest = rest[:priority.start()] + rest[priority.end():]
    # Full names can be quoted. Unquoted @Anna matches both first and complete names.
    mentions = list(_MENTION.finditer(rest))
    if len(mentions) > 1:
        result['assignee_id'] = ''
        notices.append('Im Text stehen mehrere Namensangaben. Bitte wähle aus, wer für die Aufgabe verantwortlich ist.')
    elif mentions:
        mention = mentions[0]
        name = (mention[1] or mention[2]).casefold()
        candidates = [u for u in people if u.name.casefold() == name or u.name.casefold().split()[0] == name or u.email.casefold() == name]
        if len(candidates) == 1:
            result['assignee_id'] = str(candidates[0].id)
            rest = rest[:mention.start()] + rest[mention.end():]
        else:
            result['assignee_id'] = ''
            notices.append('Der Name ist mehrdeutig. Bitte die verantwortliche Person auswählen.' if candidates else 'Zum Namen gibt es keinen aktiven Treffer. Bitte eine Person auswählen; der Name bleibt im Text erhalten.')
    dates = list(_DATE.finditer(_mask_mentions(rest)))
    explicit_deadlines = [match for match in dates if match["deadline"]]
    date_match = None
    clock_start = None
    if len(explicit_deadlines) > 1:
        notices.append('Im Text stehen mehrere Fristen. Bitte wähle das gewünschte Datum und ggf. die Uhrzeit unten aus.')
    elif dates:
        date_match = (explicit_deadlines or dates)[0]
    if date_match:
        token = date_match["value"].lower()
        try:
            if token in {'heute', 'morgen', 'übermorgen'}:
                day = today + timedelta(days={'heute': 0, 'morgen': 1, 'übermorgen': 2}[token])
            elif token.split()[-1] in WEEKDAYS:
                delta = (WEEKDAYS.index(token.split()[-1]) - today.weekday()) % 7
                # "nächsten" means the next occurrence, including next week on the same weekday.
                day = today + timedelta(days=delta or 7)
            else:
                pieces = token.rstrip('.').split('.')
                explicit = len(pieces) == 3
                month, day_of_month = int(pieces[1]), int(pieces[0])
                year = int(pieces[2]) if explicit else today.year + ((month, day_of_month) < (today.month, today.day))
                # An omitted year means the next actual calendar occurrence,
                # including leap days after skipped century years.
                if not explicit and (month, day_of_month) == (2, 29):
                    while year <= date.max.year and not isleap(year):
                        year += 1
                day = date(year, month, day_of_month)
            result['due_date'] = day.isoformat()
            clock_start = date_match.start()
            rest = rest[:clock_start] + rest[date_match.end():]
        except (ValueError, OverflowError):
            notices.append('Das Datum ist ungültig. Bitte die Fälligkeit korrigieren; der ursprüngliche Text bleibt erhalten.')
    # A clock directly following the recognized date belongs to that date.
    # With an explicit "bis" deadline, other times stay part of the task title.
    clock_text = _mask_mentions(rest)
    clock = _CLOCK.search(clock_text, clock_start) if clock_start is not None else None
    if clock and rest[clock_start:clock.start()].strip():
        clock = None
    if clock is None and not explicit_deadlines:
        clock = _CLOCK.search(clock_text)
    if clock:
        hour, minute = int(clock[1]), int(clock[2] or 0)
        if hour < 24 and minute < 60 and result['due_date']:
            result['due_time'] = f'{hour:02d}:{minute:02d}'
            rest = rest[:clock.start()] + rest[clock.end():]
            try:
                tasks.deadline_values(result["due_date"], result["due_time"], None)
            except tasks.Invalid as exc:
                # Do not silently drop the time: the form must still require
                # deliberate correction (or removing the time) before save.
                notices.append(f'Bitte korrigieren Sie die Uhrzeit. {exc}')
        else:
            notices.append('Zur Uhrzeit fehlt ein gültiges Datum oder die Uhrzeit ist ungültig. Bitte unten korrigieren.')
    result['title'] = re.sub(r'\s+', ' ', rest).strip() or original
    return result, notices, candidates
