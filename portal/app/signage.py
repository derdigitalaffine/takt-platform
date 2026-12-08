"""Read-only, allowlisted projections for kiosk pages (privacy by default)."""
import hashlib
import heapq
import json
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone
from sqlalchemy import select
from fastapi import HTTPException
from .db import LOCAL_TZ, Resource, ResourceBooking, User, utcnow
from .signage_models import (SignageBuilding, SignageFloor, SignageOffice, SignageRoom, SignageScreen,
                             SignageWayNode, SignageWayEdge, SignageDisplayAnchor)
from .calendar_models import Calendar, CalendarEvent
from . import signage_passive, signage_designs

KINDS = {"agenda": "Terminübersicht", "room": "Digitales Türschild",
         "directory": "Personen und Büros", "wayfinder": "Wegweiser",
         "info": "Informationen", **signage_passive.KINDS}
WIDGETS = {"clock": "Uhrzeit & Datum", "status": "Raumstatus",
           "agenda": "Termine", "directory": "Personenverzeichnis",
           "wayfinder": "Wegweiser", "message": "Hinweistext"}
TEMPLATES = {
    "agenda": ["clock", "agenda", "message"],
    "room": ["clock", "status", "agenda"],
    "directory": ["clock", "directory"],
    "wayfinder": ["clock", "wayfinder"],
    "info": ["clock", "message"],
    **{kind: [] for kind in signage_passive.KINDS},
}
THEME_DEFAULTS = {"background": "#111e30", "foreground": "#f8fafc", "accent": "#42d4ad"}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def token() -> str:
    return secrets.token_urlsafe(32)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def theme(raw) -> dict[str, str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    colors = {key: value if isinstance((value := raw.get(key)), str) and HEX.fullmatch(value) else fallback
              for key, fallback in THEME_DEFAULTS.items()}
    # Old JSON and historical revisions intentionally keep the modern default.
    if "design" in raw:
        colors["design"] = signage_designs.key(raw["design"])
    return colors


def widgets(raw, kind="agenda") -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    if not isinstance(raw, list):
        return TEMPLATES.get(kind, TEMPLATES["agenda"])[:]
    chosen = [x for x in raw if isinstance(x, str) and x in WIDGETS]
    return list(dict.fromkeys(chosen))[:8] or TEMPLATES.get(kind, TEMPLATES["agenda"])[:]


def _local(dt):
    return dt.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ) if dt.tzinfo is None else dt.astimezone(LOCAL_TZ)


def _calendar_date(value: str) -> datetime:
    """Convert TAKT calendar ISO date/datetime values to the portal's local zone."""
    if len(value) == 10:
        return datetime.combine(date.fromisoformat(value), time.min, LOCAL_TZ)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=LOCAL_TZ) if parsed.tzinfo is None else parsed.astimezone(LOCAL_TZ)



def resource_binding(screen: SignageScreen, room: SignageRoom | None) -> tuple[str, int | None]:
    """Resolve the referenced resource without copying room assignments."""
    if screen.resource_id:
        return "screen", screen.resource_id
    if room and room.resource_id:
        return "room", room.resource_id
    return "none", None


def events(db, screen: SignageScreen, *, public=True, now=None, viewer=None, diagnostics=None) -> list[dict]:
    """Busy-only projection by default from canonical bookings and explicit room calendar.

    A manager must explicitly bind the room calendar. Its original owner must
    retain view permission; public/link readers can never see title or contact.
    """
    now = now or datetime.now(LOCAL_TZ)
    begin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = begin + timedelta(days=1)
    start_utc = begin.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end.astimezone(timezone.utc).replace(tzinfo=None)
    room = db.get(SignageRoom, screen.room_id) if screen.room_id else None
    _, resource_id = resource_binding(screen, room)
    result = []
    diagnostics = diagnostics if diagnostics is not None else {}
    diagnostics["configured"] = False
    diagnostics["complete"] = True

    if resource_id:
        from . import resources as resource_acl
        resource = db.get(Resource, resource_id)
        if resource:
            diagnostics["configured"] = True
            show_titles = bool(not public and viewer and screen.data_level == "title"
                               and resource_acl.level(db, viewer, resource) >= 2)
            rows = db.scalars(select(ResourceBooking).where(
                ResourceBooking.resource_id == resource_id,
                ResourceBooking.status == "confirmed",
                ResourceBooking.starts_at < end_utc,
                ResourceBooking.ends_at > start_utc
            ).order_by(ResourceBooking.starts_at, ResourceBooking.id).limit(1001)).all()
            if len(rows) > 1000:
                diagnostics["complete"] = False
            for row in rows[:1000]:
                result.append(dict(
                    start=_local(row.starts_at), end=_local(row.ends_at),
                    title=(row.title or "Belegt") if show_titles else "Belegt",
                    source="resource"))

    if room and room.calendar_id:
        from . import calendars, calendar_recurrence
        calendar = db.get(Calendar, room.calendar_id)
        # No birthdays, source projections or implicit publication of private
        # calendars: only an explicit free calendar whose active manager can read.
        manager = db.get(User, screen.owner_id) if screen.owner_id else None
        if (calendar and calendar.source == "free" and manager
                and manager.active and calendars.access(db, manager, calendar)):
            diagnostics["configured"] = True
            can_title = bool(not public and viewer and screen.data_level == "title"
                             and calendars.access(db, viewer, calendar))
            # recurrence.occurrences handles exceptions and exact day overlap.
            rows = db.scalars(select(CalendarEvent).where(
                CalendarEvent.calendar_id == calendar.id).order_by(CalendarEvent.id).limit(1001)).all()
            if len(rows) > 1000:
                diagnostics["complete"] = False
            for row in rows[:1000]:
                if not calendars.event_access(db, manager, calendar, row):
                    continue
                try:
                    occurrences = calendar_recurrence.occurrences(
                        row, begin.astimezone(timezone.utc), end.astimezone(timezone.utc))
                except (ValueError, TypeError, HTTPException):
                    # An unreadable event may conceal an active reservation.
                    diagnostics["complete"] = False
                    continue
                for event in occurrences:
                    start = _calendar_date(event["start"])
                    finish = _calendar_date(event["end"])
                    if start < end and finish > begin:
                        result.append(dict(
                            start=start, end=finish,
                            title=(event.get("title") or "Belegt") if can_title else "Belegt",
                            source="calendar"))
                    if len(result) >= 2000:
                        diagnostics["complete"] = False
                        break
                if len(result) >= 2000:
                    break

    # Overlapping bookings and events are both shown as occupancy; never
    # interpolate people, descriptions or raw iCalendar data into templates.
    result.sort(key=lambda ev: (ev["start"], ev["end"]))
    return [{**ev, "ongoing": ev["start"] <= now < ev["end"]} for ev in result]


def staff_directory(db, screen: SignageScreen) -> list[dict]:
    """Only explicit public staff opt-ins, independent from private profile_data_enc."""
    query = (select(SignageOffice, User, SignageRoom, SignageFloor, SignageBuilding)
        .join(User, User.id == SignageOffice.user_id)
        .join(SignageRoom, SignageRoom.id == SignageOffice.room_id)
        .join(SignageFloor, SignageFloor.id == SignageRoom.floor_id)
        .join(SignageBuilding, SignageBuilding.id == SignageFloor.building_id)
        .where(SignageOffice.public.is_(True), User.active.is_(True), SignageBuilding.active.is_(True)))
    if screen.org_id is not None:
        query = query.where(SignageBuilding.org_id == screen.org_id)
    rows = db.execute(query.order_by(User.name, User.id, SignageOffice.id).limit(200)).all()
    return [
        dict(name=user.name, building=building.name, floor=floor.name,
             room=room.number, room_name=room.name)
        for _, user, room, floor, building in rows
    ]


def shortest_paths(nodes, edges, start_id: int, *, barrier_free=False) -> dict[int, dict]:
    """Bounded Dijkstra with explicit one-way and accessibility rules.

    Works with SQLAlchemy node objects or simple test fixtures. Never route
    wheelchair users through stairs, regardless of edge configuration.
    """
    by_id = {node.id: node for node in nodes}
    if start_id not in by_id:
        return {}
    allowed = {node.id for node in nodes
               if not barrier_free or (node.accessible and node.kind != "stairs")}
    if start_id not in allowed:
        return {}
    adjacent = {nid: [] for nid in allowed}
    for edge in edges:
        if (edge.from_node_id not in allowed or edge.to_node_id not in allowed
                or barrier_free and not edge.accessible or not 1 <= edge.distance_m <= 5000):
            continue
        adjacent[edge.from_node_id].append((edge.to_node_id, edge.distance_m))
        if edge.bidirectional:
            adjacent[edge.to_node_id].append((edge.from_node_id, edge.distance_m))
    heap = [(0, start_id)]
    best = {start_id: 0}
    previous = {}
    while heap:
        distance, node_id = heapq.heappop(heap)
        if distance != best.get(node_id):
            continue
        for target, step in adjacent[node_id]:
            new_distance = distance + step
            if new_distance < best.get(target, 10**15):
                best[target] = new_distance
                previous[target] = node_id
                heapq.heappush(heap, (new_distance, target))
    result = {}
    for target, distance in best.items():
        sequence = [target]
        while sequence[-1] != start_id:
            sequence.append(previous[sequence[-1]])
        result[target] = {"distance_m": distance, "nodes": list(reversed(sequence))}
    return result


def waypoints(db, screen: SignageScreen) -> list[dict]:
    query = (select(SignageRoom, SignageFloor, SignageBuilding)
        .join(SignageFloor, SignageRoom.floor_id == SignageFloor.id)
        .join(SignageBuilding, SignageFloor.building_id == SignageBuilding.id)
        .where(SignageBuilding.active.is_(True)))
    if screen.org_id is not None:
        query = query.where(SignageBuilding.org_id == screen.org_id)
    rows = db.execute(query.order_by(SignageBuilding.name, SignageFloor.level, SignageRoom.number, SignageRoom.id).limit(150)).all()
    origin = db.get(SignageDisplayAnchor, screen.id)
    nodes_query = select(SignageWayNode).join(
        SignageFloor, SignageWayNode.floor_id == SignageFloor.id).join(
        SignageBuilding, SignageFloor.building_id == SignageBuilding.id).where(
        SignageBuilding.active.is_(True))
    if screen.org_id is not None:
        nodes_query = nodes_query.where(SignageBuilding.org_id == screen.org_id)
    nodes = db.scalars(nodes_query.order_by(SignageWayNode.id).limit(3001)).all() if origin else []
    if len(nodes) > 3000:
        nodes = []  # never calculate a misleading route on a truncated graph
    ids = nodes_query.with_only_columns(SignageWayNode.id)
    edge_rows = db.scalars(select(SignageWayEdge).where(
        SignageWayEdge.from_node_id.in_(ids), SignageWayEdge.to_node_id.in_(ids)
    ).order_by(SignageWayEdge.id).limit(7001)).all() if nodes else []
    if len(edge_rows) > 7000:
        edge_rows = []
    nodes_by_id = {node.id: node for node in nodes}
    simple_paths = shortest_paths(nodes, edge_rows, origin.node_id) if origin else {}
    accessible_paths = shortest_paths(nodes, edge_rows, origin.node_id,
                                      barrier_free=True) if origin else {}
    room_floors = {room.id: room.floor_id for room, _, _ in rows}
    room_nodes = {}
    for node in nodes:
        if node.room_id in room_floors and node.floor_id == room_floors[node.room_id]:
            room_nodes.setdefault(node.room_id, []).append(node.id)

    def best_path(room_id, paths):
        return min((paths[nid] for nid in room_nodes.get(room_id, []) if nid in paths),
                   key=lambda item: (item["distance_m"], item["nodes"]), default=None)

    def describe(info):
        if not info:
            return None
        sequence = [nodes_by_id[nid] for nid in info["nodes"]]
        return {
            "distance_m": info["distance_m"],
            "steps": [n.label for n in sequence[1:]] or ["Sie befinden sich bereits am Ziel"],
        }

    return [
        dict(number=room.number, label=room.name or "Raum", building=building.name,
             floor=floor.name, accessible=room.accessible,
             route=describe(best_path(room.id, simple_paths)),
             accessible_route=(describe(best_path(room.id, accessible_paths))
                               if room.accessible else None))
        for room, floor, building in rows
    ]


def occupancy(day, now):
    """Continuous occupancy includes overlapping and immediately adjacent reservations."""
    ordered = sorted((ev for ev in day if ev["end"] > now), key=lambda ev: (ev["start"], ev["end"]))
    busy = None
    for ev in ordered:
        if busy is None:
            if ev["start"] > now:
                return None, ev
            busy = dict(ev)
        elif ev["start"] <= busy["end"]:
            busy["end"] = max(busy["end"], ev["end"])
        else:
            return busy, ev
    return busy, None


def context(db, screen: SignageScreen, public=True, viewer=None) -> dict:
    now = datetime.now(LOCAL_TZ)
    passive = screen.kind in signage_passive.KINDS
    diagnostics = {}
    day = [] if passive else events(db, screen, public=public, now=now, viewer=viewer, diagnostics=diagnostics)
    destinations, special, manual = signage_passive.project(db, screen, now)
    groups = {}
    for point in destinations:
        heading = point["floor"] if screen.kind == "sign_building" else ""
        groups.setdefault(heading, []).append(point)
    busy, next_event = occupancy(day, now)
    room = db.get(SignageRoom, screen.room_id) if screen.room_id else None
    selected_theme=theme(screen.theme_json)
    design=signage_designs.resolve(selected_theme.get("design"))
    return dict(screen=screen, theme=selected_theme, design=design, design_key=signage_designs.key(selected_theme.get("design")),
                widgets=[] if passive else widgets(screen.layout_json, screen.kind),
                now=now, events=sorted(day, key=lambda ev: (ev["end"] <= now, ev["start"]))[:100], busy=busy, next_event=next_event,
                occupancy_known=diagnostics.get("configured", False) and diagnostics.get("complete", False),
                room=room, staff=staff_directory(db, screen) if screen.kind == "directory" else [],
                waypoints=waypoints(db, screen) if screen.kind == "wayfinder" else [],
                public=public, passive=passive, kind_label=KINDS[screen.kind],
                destinations=destinations, destination_groups=groups, special=special, manual_direction=manual)


def design_snapshot(screen: SignageScreen) -> str:
    """Only presentation state is versioned; publication/ACL/links are not."""
    return json.dumps({
        "name": screen.name,
        "kind": screen.kind,
        "subtitle": screen.subtitle,
        "direction": screen.direction,
        "theme": theme(screen.theme_json),
        "widgets": widgets(screen.layout_json, screen.kind),
    }, ensure_ascii=False, sort_keys=True)


def apply_design_snapshot(screen: SignageScreen, snapshot: str) -> None:
    """Restore allowlisted presentation fields, never visibility or source ACLs."""
    state = json.loads(snapshot)
    if not isinstance(state, dict):
        raise ValueError("Invalid design revision")
    kind = state.get("kind")
    if kind not in KINDS:
        raise ValueError("Invalid design revision kind")
    screen.kind = kind
    screen.name = str(state.get("name") or screen.name).strip()[:180] or screen.name
    screen.subtitle = str(state.get("subtitle") or "")[:250]
    screen.direction = str(state.get("direction") or "")[:100]
    screen.theme_json = json.dumps(theme(state.get("theme")))
    screen.layout_json = json.dumps(widgets(state.get("widgets"), kind))
