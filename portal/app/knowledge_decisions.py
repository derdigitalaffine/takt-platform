"""Human-confirmed, exclusive BPMN routing over an interview's existing steps."""

import re
from collections import defaultdict

MAX_LABEL = 120
END = "end"


def _label(value, label):
    value = " ".join(str(value).split())
    if not value or len(value) > MAX_LABEL:
        raise ValueError(f"{label} muss zwischen 1 und {MAX_LABEL} Zeichen lang sein.")
    return value


def available_steps(state):
    return {i: step["action"] for i, step in enumerate(state.get("steps", []))
            if step.get("action") and f"step.{i}.action" not in state.get("conflicts", {})}


def _target(state, raw):
    if raw == END:
        return END
    if isinstance(raw, bool) or not re.fullmatch(r"[0-9]{1,2}", str(raw)):
        raise ValueError("Wähle für beide Ausgänge ein Ziel.")
    idx = int(raw)
    if idx not in available_steps(state):
        raise ValueError("Ein Zielschritt ist nicht vorhanden oder seine Tätigkeit ist noch nicht bestätigt.")
    return idx


def define(state, anchor, question, label_a, target_a, label_b, target_b):
    if anchor not in available_steps(state):
        raise ValueError("Die Entscheidung braucht einen bestätigten Ausgangsschritt.")
    question = _label(question, "Die Entscheidung")
    a, b = _label(label_a, "Ausgang A"), _label(label_b, "Ausgang B")
    if a.casefold() == b.casefold():
        raise ValueError("Die beiden Ausgänge brauchen unterschiedliche Bezeichnungen.")
    first, second = _target(state, target_a), _target(state, target_b)
    if first == second:
        raise ValueError("Die beiden Ausgänge müssen zu unterschiedlichen Zielen führen.")
    return {"question": question, "paths": [{"label": a, "target": first}, {"label": b, "target": second}]}


def effective(state):
    """A later action conflict must not silently keep a route active."""
    result = {}
    for key, row in state.get("decisions", {}).items():
        try:
            a, b = row["paths"]
            anchor = int(key)
            result[anchor] = define(state, anchor, row["question"], a["label"], a["target"], b["label"], b["target"])
        except (ValueError, KeyError, TypeError):
            continue
    return result


def define_next(state, anchor, target):
    if anchor not in available_steps(state):
        raise ValueError("Der Ausgangsschritt braucht eine bestätigte Tätigkeit.")
    if str(anchor) in state.get("decisions", {}):
        raise ValueError("Für diesen Schritt sind schon alternative Ausgänge hinterlegt.")
    return _target(state, target)


def continuations(state):
    result = {}
    for key, target in state.get("continuations", {}).items():
        try:
            result[int(key)] = define_next(state, int(key), target)
        except (ValueError, TypeError):
            continue
    return result


def problems(state):
    """Review blockers only, not a workflow engine or a guess at missing routes."""
    decisions = effective(state)
    pending = []
    hints = state.get("decision_hints", {})
    for key in sorted(set(hints) | set(state.get("decisions", {})), key=int):
        if int(key) not in decisions:
            pending.append((f"decision.{key}", f"Entscheidung nach Schritt {int(key) + 1}",
                            "Welche zwei Ausgänge gelten und wohin führt jeder davon?"))
    direct = continuations(state)
    for key in state.get("continuations", {}):
        if int(key) not in direct:
            pending.append((f"routing.next.{key}", f"Folgeschritt nach Schritt {int(key) + 1}",
                            "Bestätige die Tätigkeit des Ausgangs- und Zielschritts."))
    if not decisions and not direct:
        return pending
    count = len(state["steps"])
    edges = {i: [p["target"] for p in decisions[i]["paths"]] if i in decisions else
             [direct.get(i, i + 1 if i + 1 < count else END)] for i in range(count)}
    backlinks = defaultdict(list)
    for source, targets in edges.items():
        for target in targets:
            backlinks[target].append(source)

    def visit(seed, table):
        todo, seen = [seed], set()
        while todo:
            item = todo.pop()
            if item not in seen:
                seen.add(item)
                todo.extend(table.get(item, []))
        return seen

    reachable, terminating = visit(0, edges), visit(END, backlinks)
    known = available_steps(state)
    unreachable = sorted(known.keys() - reachable)
    no_exit = sorted((known.keys() & reachable) - terminating)
    if unreachable:
        steps = ", ".join(str(i + 1) for i in unreachable)
        pending.append(("routing.unreachable", "Nicht erreichbare Schritte",
                        f"Prüfe die Wege zu Schritt {steps}."))
    if no_exit:
        steps = ", ".join(str(i + 1) for i in no_exit)
        pending.append(("routing.no_exit", "Kein Weg zum Prozessende",
                        f"Prüfe den Ausgang ab Schritt {steps}."))
    return pending
