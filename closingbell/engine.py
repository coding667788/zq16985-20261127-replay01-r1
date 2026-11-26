"""Core partial-order replay engine for closingbell.

The solver keeps immutable replay worlds and memoizes source-cursor/world
prefixes.  It never enumerates ordinary interleavings one by one; only the
small brute-force cross-check helper does that.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable

SCHEMA_VERSION = "closingbell/v1"

LOGIN = "login"
HEARTBEAT = "heartbeat"
EXPIRY = "expiry"
ACCESS = "access"
LOCK = "lock"
UNLOCK = "unlock"
RELOAD = "reload"
ROSTER = "roster"
ROLES = "roles"
NOTE = "note"

_EVENT_ALIASES = {
    "login": LOGIN,
    "signin": LOGIN,
    "logon": LOGIN,
    "sign_in": LOGIN,
    "heartbeat": HEARTBEAT,
    "hb": HEARTBEAT,
    "renew": HEARTBEAT,
    "keepalive": HEARTBEAT,
    "keep_alive": HEARTBEAT,
    "renewal": HEARTBEAT,
    "expiry": EXPIRY,
    "expire": EXPIRY,
    "expiration": EXPIRY,
    "session_expiry": EXPIRY,
    "access": ACCESS,
    "access_request": ACCESS,
    "authorization": ACCESS,
    "authz": ACCESS,
    "request": ACCESS,
    "lock": LOCK,
    "unlock": UNLOCK,
    "reload": RELOAD,
    "reinstall": RELOAD,
    "reseat": RELOAD,
    "generation_change": RELOAD,
    "roster": ROSTER,
    "roster_snapshot": ROSTER,
    "roster_update": ROSTER,
    "station_roster": ROSTER,
    "name_list": ROSTER,
    "roles": ROLES,
    "role_snapshot": ROLES,
    "permission_snapshot": ROLES,
    "post_snapshot": ROLES,
    "positions": ROLES,
    "note": NOTE,
    "comment": NOTE,
    "marker": NOTE,
}


class ClosingBellInputError(ValueError):
    """Raised when the synthetic record cannot define a replay problem."""

    def __init__(self, message: str, issues: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.issues = issues or [{"code": "invalid_input", "message": message}]


def first_key(obj: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return default


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def as_str_list(value: Any) -> list[str]:
    out: list[str] = []
    for item in as_list(value):
        if isinstance(item, dict):
            item = first_key(item, "id", "name", "permission", "role")
        if item is not None:
            out.append(str(item))
    return out


def normalize_kind(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _EVENT_ALIASES.get(text)


def coerce_generation(value: Any) -> int | str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    return text


def pairs_get(pairs: tuple[tuple[str, Any], ...], key: str) -> Any | None:
    for k, value in pairs:
        if k == key:
            return value
    return None


def pairs_set(
    pairs: tuple[tuple[str, Any], ...], key: str, value: Any
) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted([(k, v) for k, v in pairs if k != key] + [(key, value)]))


def upsert_sorted(items: tuple[Any, ...], attr: str, new_item: Any) -> tuple[Any, ...]:
    key = getattr(new_item, attr)
    kept = [item for item in items if getattr(item, attr) != key]
    kept.append(new_item)
    return tuple(sorted(kept, key=lambda item: getattr(item, attr)))


@dataclass(frozen=True)
class RosterEntry:
    employee_id: str
    roles: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Roster:
    roster_id: str
    station_id: str
    entries: tuple[RosterEntry, ...]


@dataclass(frozen=True)
class RoleSnapshot:
    snapshot_id: str
    station_id: str | None
    roles: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class Session:
    session_id: str
    login_event: str
    employee_id: str | None
    station_id: str | None
    generation: int | str | None
    permissions: tuple[str, ...]
    renewal: int
    generators: tuple[str, ...]
    accepted: bool
    alive: bool
    terminate_reason: str | None = None


@dataclass(frozen=True)
class Lock:
    lock_id: str
    lock_event: str
    active: bool
    target_type: str
    employee_id: str | None = None
    station_id: str | None = None
    generation: int | str | None = None


@dataclass(frozen=True)
class World:
    generations: tuple[tuple[str, int | str], ...] = ()
    sessions: tuple[Session, ...] = ()
    locks: tuple[Lock, ...] = ()
    rosters: tuple[Roster, ...] = ()
    current_rosters: tuple[tuple[str, str], ...] = ()
    snapshots: tuple[RoleSnapshot, ...] = ()
    current_roles: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Outcome:
    allowed: bool | None
    reason: str
    session_id: str | None = None


@dataclass
class Event:
    idx: int
    eid: str
    kind: str
    source_idx: int
    position: int
    data: dict[str, Any]


@dataclass
class Problem:
    document: dict[str, Any]
    events: list[Event]
    sources: list[dict[str, Any]]
    source_events: list[list[int]]
    prereq_masks: list[int]
    edges: list[tuple[int, int, str]]
    access_idxs: list[int]
    session_refs: dict[str, int]
    lock_refs: dict[str, int]
    default_generation: int
    initial_generations: dict[str, int | str]


def _issue(code: str, message: str, **details: Any) -> dict[str, Any]:
    item = {"code": code, "message": message}
    item.update(details)
    return item


def _target_of(data: dict[str, Any]) -> tuple[str | None, str | None, str | None, Any]:
    raw_target = first_key(data, "target", "target_ref", "lock_target")
    target: dict[str, Any] = {}
    target_hint: Any = None
    if isinstance(raw_target, dict):
        target = raw_target
    elif raw_target is not None:
        target_hint = raw_target

    def value(*keys: str) -> Any:
        direct = first_key(data, *keys)
        if direct is not None:
            return direct
        return first_key(target, *keys)

    target_type = (
        first_key(data, "target_type", "target_kind", "scope_type", "scope")
        or first_key(target, "type", "target_type", "kind", "scope_type", "scope")
        or target_hint
    )
    tt: str | None = None
    if target_type is not None:
        candidate = str(target_type).strip().lower().replace("-", "_")
        if candidate in {"emp", "employee", "user", "employee_id", "user_id"}:
            tt = "employee"
        elif candidate in {"station", "workstation", "ws"}:
            tt = "station"
        elif candidate in {"generation", "seat_generation", "gen"}:
            tt = "generation"

    employee = value("employee_id", "employee", "emp", "user_id", "user")
    station = value("station_id", "station", "workstation", "ws_id")
    generation = coerce_generation(value("generation", "seat_generation", "gen"))

    # Generic {"type": "...", "id": "..."} target objects.
    generic_id = first_key(target, "id", "key", "name") or first_key(data, "target_id")
    if tt == "employee" and employee is None and generic_id is not None:
        employee = generic_id
    if tt in {"station", "generation"} and station is None and generic_id is not None:
        station = generic_id

    if tt not in {"employee", "station", "generation"}:
        if employee is not None:
            tt = "employee"
        elif station is not None and generation is not None:
            tt = "generation"
        elif station is not None:
            tt = "station"
        else:
            tt = None

    return (
        tt,
        None if employee is None else str(employee),
        None if station is None else str(station),
        generation,
    )


def event_station(problem: Problem | None, event: Event, *, infer_untyped: bool = True) -> str | None:
    value = first_key(event.data, "station_id", "station", "workstation", "ws_id")
    if value is not None:
        return str(value)
    if problem is not None:
        source = problem.sources[event.source_idx]
        value = first_key(source, "station_id", "station", "workstation")
        if value is not None:
            return str(value)
        kind = str(first_key(source, "kind", "type", "source_kind", default="")).strip().lower()
        if kind in {"approval", "desk", "console", "approval_desk"}:
            return None
        if kind == "" and not infer_untyped:
            return None
        # An untyped source whose records contain a login/reload is normally
        # the workstation log itself; its stable source id is the station id.
        return str(source.get("id")) if source.get("id") is not None else None
    return None


def _source_has_station(source: dict[str, Any]) -> bool:
    if first_key(source, "station_id", "station", "workstation") is not None:
        return True
    kind = str(first_key(source, "kind", "type", "source_kind", default="")).strip().lower()
    return kind not in {"approval", "desk", "console", "approval_desk"} and source.get("id") is not None


def _collect_raw_sources(document: dict[str, Any]) -> list[dict[str, Any]]:
    raw_sources = first_key(document, "sources", "logs", "source_logs", "streams")
    sources: list[dict[str, Any]] = []
    if isinstance(raw_sources, dict):
        for source_id, value in raw_sources.items():
            if isinstance(value, list):
                sources.append({"id": str(source_id), "events": value})
            elif isinstance(value, dict):
                value.setdefault("id", str(source_id))
                sources.append(value)
            else:
                raise ClosingBellInputError(f"source {source_id} must be a list or object")
        return sources
    if raw_sources is not None:
        if not isinstance(raw_sources, list):
            raise ClosingBellInputError("sources must be a list, object, or omitted for flat events")
        for i, source in enumerate(raw_sources):
            if isinstance(source, list):
                source = {"id": f"source-{i + 1}", "events": source}
            if not isinstance(source, dict):
                raise ClosingBellInputError(f"source {i} must be an object")
            source.setdefault("id", f"source-{i + 1}")
            sources.append(source)
        return sources

    flat_events = document.get("events")
    if flat_events is None:
        raise ClosingBellInputError("input must contain sources or events")
    if not isinstance(flat_events, list):
        raise ClosingBellInputError("events must be a list")

    grouped: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for raw_event in flat_events:
        if not isinstance(raw_event, dict):
            raise ClosingBellInputError("every event must be an object")
        sid = str(first_key(raw_event, "source", "source_id", default="default"))
        if sid not in grouped:
            grouped[sid] = []
            order.append(sid)
        grouped[sid].append(raw_event)

    for sid in order:
        events = grouped[sid]
        if any(key in events[0] for key in ("seq", "sequence", "index", "position")):
            events.sort(
                key=lambda e: first_key(e, "seq", "sequence", "index", "position", default=0)
            )
        sources.append({"id": sid, "events": events})
    return sources


def build_problem(document: dict[str, Any]) -> Problem:
    if not isinstance(document, dict):
        raise ClosingBellInputError("top-level JSON value must be an object")

    issues: list[dict[str, Any]] = []
    raw_sources = _collect_raw_sources(document)
    events: list[Event] = []
    sources: list[dict[str, Any]] = []
    source_events: list[list[int]] = []
    seen_ids: set[str] = set()

    for s_idx, source in enumerate(raw_sources):
        sid = str(source.get("id") or f"source-{s_idx + 1}")
        source["id"] = sid
        raw_events = first_key(source, "events", "log", "records", default=[])
        if not isinstance(raw_events, list):
            issues.append(_issue("bad_source", f"source {sid} events must be a list"))
            continue
        idxs: list[int] = []
        for pos, raw_event in enumerate(raw_events):
            if not isinstance(raw_event, dict):
                issues.append(_issue("bad_event", "event must be an object", source=sid, position=pos))
                continue
            eid = raw_event.get("id")
            if eid is None or not str(eid):
                issues.append(_issue("missing_event_id", "event is missing a string id", source=sid, position=pos))
                continue
            eid = str(eid)
            if eid in seen_ids:
                issues.append(_issue("duplicate_event_id", f"duplicate event id {eid}", event=eid))
                continue
            kind = normalize_kind(first_key(raw_event, "type", "kind", "event_type"))
            if kind is None:
                issues.append(_issue("unknown_event_type", "unknown event type", event=eid, type=raw_event.get("type")))
                continue
            seen_ids.add(eid)
            idx = len(events)
            events.append(Event(idx, eid, kind, s_idx, pos, raw_event))
            idxs.append(idx)
        sources.append(source)
        source_events.append(idxs)

    if issues:
        raise ClosingBellInputError("invalid closingbell input", issues)

    id_to_idx = {event.eid: event.idx for event in events}
    n = len(events)
    prereq_masks = [0] * n
    edges: list[tuple[int, int, str]] = []

    def add_edge(a: Any, b: Any, reason: str) -> None:
        a_id = str(a)
        b_id = str(b)
        if a_id not in id_to_idx or b_id not in id_to_idx:
            issues.append(_issue("unknown_reference", f"edge endpoint does not exist: {a_id} -> {b_id}"))
            return
        ai, bi = id_to_idx[a_id], id_to_idx[b_id]
        prereq_masks[bi] |= 1 << ai
        edges.append((ai, bi, reason))

    # Known source-log order.
    for idxs in source_events:
        for prev, nxt in zip(idxs, idxs[1:]):
            prereq_masks[nxt] |= 1 << prev
            edges.append((prev, nxt, "source_order"))

    # Explicit event-local precedence.
    for event in events:
        data = event.data
        for key in ("after", "requires", "depends_on", "preceded_by", "after_events"):
            for ref in as_list(data.get(key)):
                add_edge(ref, event.eid, f"explicit:{key}")
        for key in ("before", "precedes", "then"):
            for ref in as_list(data.get(key)):
                add_edge(event.eid, ref, f"explicit:{key}")

    # Top-level precedence declarations.
    for pair in as_list(first_key(document, "precedence", "order", "edges", default=[])):
        if isinstance(pair, dict):
            a = first_key(pair, "before", "first", "from", "source")
            b = first_key(pair, "after", "then", "to", "target")
            if a is None or b is None:
                issues.append(_issue("bad_precedence", "precedence object needs before/after"))
                continue
            add_edge(a, b, "explicit:top_level")
        elif isinstance(pair, (list, tuple)) and len(pair) == 2:
            add_edge(pair[0], pair[1], "explicit:top_level")
        else:
            issues.append(_issue("bad_precedence", "precedence entries must be [before, after] or objects"))

    session_refs: dict[str, int] = {}
    lock_refs: dict[str, int] = {}

    def put_unique_ref(table: dict[str, int], key: str, idx: int, code: str, label: str) -> None:
        key = str(key)
        old = table.get(key)
        if old is not None and old != idx:
            issues.append(_issue(code, f"duplicate {label} reference {key}"))
        else:
            table[key] = idx

    for event in events:
        data = event.data
        if event.kind == LOGIN:
            sid = first_key(data, "session_id", "session", "key", default=event.eid)
            put_unique_ref(session_refs, event.eid, event.idx, "duplicate_session", "session id")
            put_unique_ref(session_refs, str(sid), event.idx, "duplicate_session", "session id")
        if event.kind == LOCK:
            lid = first_key(data, "lock_id", "name", default=event.eid)
            put_unique_ref(lock_refs, event.eid, event.idx, "duplicate_lock", "lock id")
            put_unique_ref(lock_refs, str(lid), event.idx, "duplicate_lock", "lock id")

    # Semantic prerequisites and payload validation.
    access_idxs: list[int] = []
    for event in events:
        data = event.data
        if event.kind == ACCESS:
            access_idxs.append(event.idx)

        if event.kind in {HEARTBEAT, EXPIRY}:
            ref = first_key(data, "session", "session_id", "session_ref", "login_ref", "login")
            if ref is None:
                issues.append(_issue("missing_session_ref", f"{event.eid} requires a session reference", event=event.eid))
            elif str(ref) not in session_refs:
                issues.append(_issue("unknown_session_ref", f"{event.eid} references undeclared session {ref}", event=event.eid))
            else:
                add_edge(events[session_refs[str(ref)]].eid, event.eid, "prerequisite:logged_in_session")

        if event.kind == UNLOCK:
            ref = first_key(data, "lock", "lock_ref", "lock_id")
            if ref is None:
                issues.append(_issue("missing_lock_ref", f"{event.eid} requires lock_ref", event=event.eid))
            elif str(ref) not in lock_refs:
                issues.append(_issue("unknown_lock_ref", f"{event.eid} references undeclared lock {ref}", event=event.eid))
            else:
                add_edge(events[lock_refs[str(ref)]].eid, event.eid, "prerequisite:occurred_lock")

        if event.kind == EXPIRY:
            number = first_key(data, "renewal", "renewal_number", "number", "sequence", "renewal_no")
            try:
                if number is None or int(number) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                issues.append(_issue("bad_renewal_number", f"expiry {event.eid} needs a nonnegative integer renewal number", event=event.eid))

        if event.kind == LOGIN:
            employee = first_key(data, "employee_id", "employee", "emp", "user_id", "user")
            if employee is None:
                issues.append(_issue("missing_employee", f"login {event.eid} needs employee_id", event=event.eid))
            if event_station(None, event) is None and not _source_has_station(source_for_event(sources, event)):
                issues.append(_issue("missing_station", f"login {event.eid} needs station_id", event=event.eid))

        if event.kind == LOCK:
            tt, employee, station, _gen = _target_of(data)
            if tt is None:
                issues.append(_issue("bad_lock_target", f"lock {event.eid} needs employee, station, or generation target", event=event.eid))
            elif tt == "employee" and employee is None:
                issues.append(_issue("bad_lock_target", "employee lock needs employee_id", event=event.eid))
            elif tt in {"station", "generation"} and station is None and tt == "station":
                issues.append(_issue("bad_lock_target", "station lock needs station_id", event=event.eid))

        if event.kind == RELOAD and event_station(None, event) is None and not _source_has_station(source_for_event(sources, event)):
            issues.append(_issue("missing_station", f"reload {event.eid} needs station_id", event=event.eid))

    if issues:
        raise ClosingBellInputError("invalid closingbell input", issues)

    initial_generations: dict[str, int | str] = {}
    raw_initial = document.get("initial_generations", {})
    if isinstance(raw_initial, dict):
        initial_generations = {str(k): coerce_generation(v) for k, v in raw_initial.items()}  # type: ignore[misc]
    default_generation = int(document.get("initial_generation", 1))

    problem = Problem(
        document=document,
        events=events,
        sources=sources,
        source_events=source_events,
        prereq_masks=prereq_masks,
        edges=edges,
        access_idxs=access_idxs,
        session_refs=session_refs,
        lock_refs=lock_refs,
        default_generation=default_generation,
        initial_generations=initial_generations,
    )

    cycle = find_precedence_cycle(events, prereq_masks)
    if cycle is not None:
        raise ClosingBellInputError(
            "precedence constraints contain a cycle",
            [_issue("precedence_cycle", "precedence constraints contain a cycle", cycle=cycle)],
        )
    return problem


def source_for_event(sources: list[dict[str, Any]], event: Event) -> dict[str, Any]:
    return sources[event.source_idx] if event.source_idx < len(sources) else {}


def find_precedence_cycle(events: list[Event], prereq_masks: list[int]) -> list[str] | None:
    n = len(events)
    dependents: list[list[int]] = [[] for _ in range(n)]
    indegree = [0] * n
    for b, mask in enumerate(prereq_masks):
        for a in range(n):
            if mask & (1 << a):
                dependents[a].append(b)
                indegree[b] += 1
    queue = [i for i, d in enumerate(indegree) if d == 0]
    seen = 0
    while queue:
        a = queue.pop()
        seen += 1
        for b in dependents[a]:
            indegree[b] -= 1
            if indegree[b] == 0:
                queue.append(b)
    if seen == n:
        return None

    # Deterministic DFS cycle for diagnostics.
    color = [0] * n
    stack: list[int] = []

    def dfs(u: int) -> list[str] | None:
        color[u] = 1
        stack.append(u)
        for v in dependents[u]:
            if color[v] == 0:
                found = dfs(v)
                if found:
                    return found
            elif color[v] == 1:
                start = stack.index(v)
                return [events[i].eid for i in stack[start:]] + [events[v].eid]
        stack.pop()
        color[u] = 2
        return None

    for i in range(n):
        if color[i] == 0:
            found = dfs(i)
            if found:
                return found
    return ["unknown_cycle"]


def station_generation(problem: Problem, world: World, station: str | None) -> int | str:
    if station is None:
        return problem.default_generation
    current = pairs_get(world.generations, station)
    if current is not None:
        return current
    return problem.initial_generations.get(station, problem.default_generation)


def find_session(problem: Problem, world: World, data: dict[str, Any]) -> Session | None:
    ref = first_key(data, "session", "session_id", "session_ref", "login_ref", "login")
    if ref is None:
        return None
    ref_text = str(ref)
    login_idx = problem.session_refs.get(ref_text)
    if login_idx is not None:
        login_eid = problem.events[login_idx].eid
        for session in world.sessions:
            if session.login_event == login_eid:
                return session
    for session in world.sessions:
        if session.session_id == ref_text:
            return session
    return None


def find_lock(problem: Problem, world: World, data: dict[str, Any]) -> Lock | None:
    ref = first_key(data, "lock", "lock_ref", "lock_id")
    if ref is None:
        return None
    ref_text = str(ref)
    lock_idx = problem.lock_refs.get(ref_text)
    lock_eid = problem.events[lock_idx].eid if lock_idx is not None else None
    for lock in world.locks:
        if lock.lock_id == ref_text or lock.lock_event == ref_text:
            return lock
        if lock_eid is not None and lock.lock_event == lock_eid:
            return lock
    return None


def lock_matches(lock: Lock, employee: str | None, station: str | None, generation: Any) -> bool:
    if not lock.active:
        return False
    if lock.target_type == "employee":
        return employee is not None and lock.employee_id == employee
    if lock.target_type == "station":
        return station is not None and lock.station_id == station
    if lock.target_type == "generation":
        if lock.generation != generation:
            return False
        return lock.station_id is None or station is None or lock.station_id == station
    return False


def _normalize_entries(raw: Any) -> tuple[RosterEntry, ...]:
    entries: list[RosterEntry] = []
    if isinstance(raw, dict):
        iterator: Iterable[tuple[Any, Any]] = raw.items()
        for employee, value in iterator:
            if isinstance(value, dict):
                roles = as_str_list(first_key(value, "roles", "role", "posts", "post"))
                perms = as_str_list(first_key(value, "permissions", "rights", "scopes"))
            else:
                roles = as_str_list(value)
                perms = []
            entries.append(RosterEntry(str(employee), tuple(sorted(set(roles))), tuple(sorted(set(perms)))))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            employee = first_key(item, "employee_id", "employee", "id", "emp", "user_id")
            if employee is None:
                continue
            roles = as_str_list(first_key(item, "roles", "role", "posts", "post"))
            perms = as_str_list(first_key(item, "permissions", "rights", "scopes"))
            entries.append(RosterEntry(str(employee), tuple(sorted(set(roles))), tuple(sorted(set(perms)))))
    return tuple(sorted(entries, key=lambda e: e.employee_id))


def _normalize_roles(raw: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    result: list[tuple[str, tuple[str, ...]]] = []
    if isinstance(raw, dict):
        for role, perms in raw.items():
            result.append((str(role), tuple(sorted(set(as_str_list(perms))))))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            role = first_key(item, "role", "name", "post")
            if role is None:
                continue
            perms = first_key(item, "permissions", "rights", "scopes", default=[])
            result.append((str(role), tuple(sorted(set(as_str_list(perms))))))
    return tuple(sorted(result, key=lambda pair: pair[0]))


def derive_permissions(
    problem: Problem, world: World, event: Event, station: str | None, employee: str | None
) -> tuple[str, ...]:
    permissions: set[str] = set(as_str_list(first_key(event.data, "permissions", "rights", "scopes")))
    roles = set(as_str_list(first_key(event.data, "roles", "role", "posts", "post")))

    roster_ref = first_key(event.data, "roster_ref", "name_list_ref", "roster_snapshot_ref")
    roster: Roster | None = None
    if roster_ref is not None:
        for candidate in world.rosters:
            if candidate.roster_id == str(roster_ref):
                roster = candidate
                break
    elif station is not None:
        roster_id = pairs_get(world.current_rosters, station)
        if roster_id is not None:
            roster = next((r for r in world.rosters if r.roster_id == roster_id), None)

    entry: RosterEntry | None = None
    if roster is not None and employee is not None:
        entry = next((e for e in roster.entries if e.employee_id == employee), None)
    if entry is not None:
        permissions.update(entry.permissions)
        if not roles:
            roles.update(entry.roles)

    snapshot_ref = first_key(
        event.data, "role_snapshot_ref", "snapshot_ref", "roles_ref", "post_snapshot_ref"
    )
    snapshot: RoleSnapshot | None = None
    if snapshot_ref is not None:
        snapshot = next((s for s in world.snapshots if s.snapshot_id == str(snapshot_ref)), None)
    else:
        scope_id = pairs_get(world.current_roles, station or "") if station else None
        if scope_id is None and station is not None:
            scope_id = pairs_get(world.current_roles, f"station:{station}")
        if scope_id is None:
            scope_id = pairs_get(world.current_roles, "*")
        if scope_id is not None:
            snapshot = next((s for s in world.snapshots if s.snapshot_id == scope_id), None)

    if snapshot is not None:
        role_map = dict(snapshot.roles)
        for role in roles:
            permissions.update(role_map.get(role, ()))

    return tuple(sorted(permissions))


def reload_plan(
    problem: Problem, world: World, event: Event
) -> tuple[str, int | str, int] | None:
    station = event_station(problem, event)
    if station is None:
        return None
    current = station_generation(problem, world, station)
    if not isinstance(current, int):
        return None
    old = coerce_generation(first_key(event.data, "from_generation", "old_generation", "current_generation"))
    if old is not None and old != current:
        return None
    requested = coerce_generation(
        first_key(event.data, "to_generation", "new_generation", "next_generation", "generation", "gen")
    )
    if requested is None:
        new_value = current + 1
    elif isinstance(requested, int) and requested == current + 1:
        new_value = requested
    else:
        return None
    return station, current, new_value


def dynamic_ready(problem: Problem, world: World, event: Event) -> bool:
    if event.kind == HEARTBEAT:
        return find_session(problem, world, event.data) is not None
    if event.kind == UNLOCK:
        return find_lock(problem, world, event.data) is not None
    if event.kind == EXPIRY:
        session = find_session(problem, world, event.data)
        if session is None:
            return False
        try:
            number = int(first_key(event.data, "renewal", "renewal_number", "number", "sequence", "renewal_no"))
        except (TypeError, ValueError):
            return False
        return 0 <= number < len(session.generators)
    if event.kind == RELOAD:
        return reload_plan(problem, world, event) is not None
    return True


def _permission_decision(session: Session, required: list[str], match_mode: str) -> tuple[bool, str]:
    if not session.accepted or not session.alive:
        return False, session.terminate_reason or "session_not_live"
    granted = set(session.permissions)
    if "*" in granted:
        return True, "allowed"
    if not required:
        return True, "allowed"
    if match_mode == "any":
        ok = any(p in granted for p in required)
    else:
        ok = all(p in granted for p in required)
    return (ok, "allowed" if ok else "missing_permission")


def evaluate_access(problem: Problem, world: World, event: Event) -> Outcome:
    required = as_str_list(
        first_key(event.data, "permissions", "required_permissions", default=[])
    )
    singular = first_key(event.data, "permission", "right", "action", "scope", "resource")
    if singular is not None:
        required.append(str(singular))
    required = sorted(set(required))
    match_mode = str(first_key(event.data, "match", "permission_match", default="all")).lower()

    ref = first_key(event.data, "session", "session_id", "session_ref", "login_ref", "login")
    explicit_session = find_session(problem, world, event.data) if ref is not None else None
    if ref is not None:
        if explicit_session is None:
            return Outcome(False, "no_live_session", str(ref))
        allowed, reason = _permission_decision(explicit_session, required, match_mode)
        return Outcome(allowed, reason, explicit_session.session_id)

    employee = first_key(event.data, "employee_id", "employee", "emp", "user_id", "user")
    station = event_station(problem, event)
    generation = coerce_generation(first_key(event.data, "generation", "seat_generation", "gen"))
    candidates: list[Session] = []
    for session in world.sessions:
        if employee is not None and session.employee_id != str(employee):
            continue
        if station is not None and session.station_id != station:
            continue
        if generation is not None and session.generation != generation:
            continue
        candidates.append(session)

    if not candidates:
        return Outcome(False, "no_live_session")

    last_reason = "no_live_session"
    chosen: Session | None = None
    for session in candidates:
        allowed, reason = _permission_decision(session, required, match_mode)
        if allowed:
            return Outcome(True, "allowed", session.session_id)
        last_reason = reason
        chosen = session
    return Outcome(False, last_reason, chosen.session_id if chosen else None)


def apply_event(problem: Problem, world: World, event: Event) -> tuple[World, Outcome | None]:
    data = event.data

    if event.kind == NOTE:
        return world, None

    if event.kind == ROSTER:
        station = event_station(problem, event)
        if station is None:
            raise ClosingBellInputError(f"roster {event.eid} needs station_id")
        roster_id = str(first_key(data, "roster_id", "name_list_id", default=event.eid))
        new_entries = _normalize_entries(first_key(data, "entries", "members", "roster", "employees"))
        op = str(first_key(data, "op", "mode", "operation", default="snapshot")).lower()
        if op in {"update", "merge", "patch"}:
            current_id = pairs_get(world.current_rosters, station)
            current = next((r for r in world.rosters if r.roster_id == current_id), None)
            if current is not None:
                merged = {e.employee_id: e for e in current.entries}
                merged.update({e.employee_id: e for e in new_entries})
                new_entries = tuple(sorted(merged.values(), key=lambda e: e.employee_id))
        roster = Roster(roster_id, station, new_entries)
        world = replace(
            world,
            rosters=upsert_sorted(world.rosters, "roster_id", roster),
            current_rosters=pairs_set(world.current_rosters, station, roster_id),
        )
        return world, None

    if event.kind == ROLES:
        snapshot_id = str(first_key(data, "snapshot_id", "role_snapshot_id", default=event.eid))
        # Role snapshots in an untyped mixed synthetic log are global unless
        # they explicitly name a station; do not infer the source id here.
        station = event_station(problem, event, infer_untyped=False)
        snapshot = RoleSnapshot(
            snapshot_id,
            station,
            _normalize_roles(first_key(data, "roles", "permissions", "matrix", "role_permissions")),
        )
        scope = f"station:{station}" if station is not None else "*"
        current_roles = pairs_set(world.current_roles, scope, snapshot_id)
        if station is not None:
            current_roles = pairs_set(current_roles, station, snapshot_id)
        world = replace(
            world,
            snapshots=upsert_sorted(world.snapshots, "snapshot_id", snapshot),
            current_roles=current_roles,
        )
        return world, None

    if event.kind == LOGIN:
        employee = str(first_key(data, "employee_id", "employee", "emp", "user_id", "user"))
        station = event_station(problem, event)
        current_generation = station_generation(problem, world, station)
        generation = coerce_generation(first_key(data, "generation", "seat_generation", "gen"))
        if generation is None:
            generation = current_generation
        sid = str(first_key(data, "session_id", "session", "key", default=event.eid))
        target = _target_of(data)

        matching_locks = [
            lock
            for lock in world.locks
            if lock_matches(lock, employee, station, generation)
        ]
        generation_ok = generation == current_generation
        locked = bool(matching_locks)

        if locked or not generation_ok:
            reason = "locked_login" if locked else "stale_generation_login"
            session = Session(
                session_id=sid,
                login_event=event.eid,
                employee_id=employee,
                station_id=station,
                generation=generation,
                permissions=(),
                renewal=0,
                generators=(event.eid,),
                accepted=False,
                alive=False,
                terminate_reason=reason,
            )
        else:
            permissions = derive_permissions(problem, world, event, station, employee)
            session = Session(
                session_id=sid,
                login_event=event.eid,
                employee_id=employee,
                station_id=station,
                generation=generation,
                permissions=permissions,
                renewal=0,
                generators=(event.eid,),
                accepted=True,
                alive=True,
            )
        world = replace(world, sessions=upsert_sorted(world.sessions, "session_id", session))
        return world, Outcome(None, "login_accepted" if session.alive else (session.terminate_reason or "login_denied"), sid)

    if event.kind == LOCK:
        tt, employee, station, generation = _target_of(data)
        lock_id = str(first_key(data, "lock_id", "name", default=event.eid))
        lock = Lock(lock_id, event.eid, True, tt or "employee", employee, station, generation)
        sessions: list[Session] = []
        for session in world.sessions:
            if session.alive and lock_matches(lock, session.employee_id, session.station_id, session.generation):
                session = replace(session, alive=False, terminate_reason=f"lock:{lock_id}")
            sessions.append(session)
        world = replace(
            world,
            locks=upsert_sorted(world.locks, "lock_id", lock),
            sessions=tuple(sorted(sessions, key=lambda s: s.session_id)),
        )
        return world, None

    if event.kind == UNLOCK:
        lock = find_lock(problem, world, data)
        if lock is not None and lock.active:
            updated = replace(lock, active=False)
            world = replace(world, locks=upsert_sorted(world.locks, "lock_id", updated))
        return world, None

    if event.kind == HEARTBEAT:
        session = find_session(problem, world, data)
        if session is not None and session.alive:
            session = replace(
                session,
                renewal=session.renewal + 1,
                generators=session.generators + (event.eid,),
            )
            world = replace(world, sessions=upsert_sorted(world.sessions, "session_id", session))
        return world, None

    if event.kind == EXPIRY:
        session = find_session(problem, world, data)
        number = int(first_key(data, "renewal", "renewal_number", "number", "sequence", "renewal_no"))
        if session is not None and session.alive and session.renewal == number:
            session = replace(session, alive=False, terminate_reason=f"expiry:{event.eid}")
            world = replace(world, sessions=upsert_sorted(world.sessions, "session_id", session))
        return world, None

    if event.kind == RELOAD:
        plan = reload_plan(problem, world, event)
        if plan is None:
            raise ClosingBellInputError(f"reload {event.eid} does not increment generation by one in this prefix")
        station, _old, new_generation = plan
        generations = pairs_set(world.generations, station, new_generation)
        sessions: list[Session] = []
        for session in world.sessions:
            if session.alive and session.station_id == station:
                session = replace(session, alive=False, terminate_reason=f"reload:{event.eid}")
            sessions.append(session)
        world = replace(
            world,
            generations=generations,
            sessions=tuple(sorted(sessions, key=lambda s: s.session_id)),
        )
        return world, None

    if event.kind == ACCESS:
        return world, evaluate_access(problem, world, event)

    return world, None


def legal_transitions(
    problem: Problem,
    cursors: tuple[int, ...],
    mask: int,
    world: World,
    result_cache: dict[tuple[int, World], tuple[World, Outcome | None]] | None = None,
) -> list[tuple[int, World, Outcome | None]]:
    """Return sorted locally-legal next events for a memoized prefix."""
    transitions: list[tuple[int, World, Outcome | None]] = []
    for source_idx, idxs in enumerate(problem.source_events):
        position = cursors[source_idx]
        if position >= len(idxs):
            continue
        event_idx = idxs[position]
        event = problem.events[event_idx]
        prereq_mask = problem.prereq_masks[event_idx]
        if prereq_mask & ~mask:
            continue
        if not dynamic_ready(problem, world, event):
            continue
        cache_key = (event_idx, world)
        cached = result_cache.get(cache_key) if result_cache is not None else None
        if cached is not None:
            next_world, outcome = cached
        else:
            next_world, outcome = apply_event(problem, world, event)
            if result_cache is not None:
                result_cache[cache_key] = (next_world, outcome)
        transitions.append((event_idx, next_world, outcome))
    transitions.sort(key=lambda item: problem.events[item[0]].eid)
    return transitions


def analyze_document(document: Any) -> dict[str, Any]:
    if isinstance(document, list):
        document = {"sources": document}
    try:
        problem = build_problem(document)
    except ClosingBellInputError as exc:
        return {
            "schema_version": SCHEMA_VERSION,
            "case_id": document.get("case_id") if isinstance(document, dict) else None,
            "status": "conflict",
            "legal": False,
            "accesses": [],
            "lexicographically_smallest_legal_order": None,
            "conflicts": exc.issues,
            "stats": {"timestamp_edges_added": 0},
        }
    return solve_problem(problem)


def solve_problem(problem: Problem) -> dict[str, Any]:
    source_count = len(problem.source_events)
    root_world = World()

    # Pack source cursors as mixed-radix positions.  A prefix is uniquely
    # represented by (packed cursors, canonical world).
    radices = [len(idxs) + 1 for idxs in problem.source_events]
    strides: list[int] = []
    stride = 1
    for radix in radices:
        strides.append(stride)
        stride *= radix
    full_code = stride - 1
    prefix_masks: list[tuple[int, ...]] = []
    for idxs in problem.source_events:
        masks = [0]
        mask = 0
        for event_idx in idxs:
            mask |= 1 << event_idx
            masks.append(mask)
        prefix_masks.append(tuple(masks))

    def decode_cursors(code: int) -> tuple[tuple[int, ...], int]:
        positions: list[int] = []
        mask = 0
        rest = code
        for s, radix in enumerate(radices):
            pos = rest % radix
            rest //= radix
            positions.append(pos)
            mask |= prefix_masks[s][pos]
        return tuple(positions), mask

    world_to_id: dict[World, int] = {}
    world_objects: list[World] = []

    def intern_world(world: World) -> int:
        wid = world_to_id.get(world)
        if wid is None:
            wid = len(world_objects)
            world_to_id[world] = wid
            world_objects.append(world)
        return wid

    # Key is (cursor_code << 32) | canonical_world_id.  Inputs have <=72
    # events, so the number of distinct worlds is far below 2**32.
    key_to_id: dict[int, int] = {}
    state_codes: list[int] = []
    state_worlds: list[World] = []
    feasibility = bytearray()  # 0=unknown, 1=false, 2=true

    def get_state(code: int, world: World) -> int:
        wid = intern_world(world)
        key = (code << 32) | wid
        existing = key_to_id.get(key)
        if existing is not None:
            return existing
        sid = len(state_codes)
        key_to_id[key] = sid
        state_codes.append(code)
        state_worlds.append(world)
        feasibility.append(0)
        return sid

    root = get_state(0, root_world)
    impossible: dict[int, set[bool]] = {idx: set() for idx in problem.access_idxs}
    deadlocks: list[dict[str, Any]] = []
    apply_cache: dict[tuple[int, World], tuple[World, Outcome | None]] = {}

    has_login_event = any(event.kind == LOGIN for event in problem.events)
    login_events = [event for event in problem.events if event.kind == LOGIN]
    has_permission_sources = any(event.kind in {ROSTER, ROLES} for event in problem.events)

    # Transitive static predecessor closure, used only for conservative
    # impossibility shortcuts.  The replay DP remains the source of truth.
    event_count = len(problem.events)
    ancestor_masks = problem.prereq_masks[:]
    for k in range(event_count):
        bit_k = 1 << k
        for i in range(event_count):
            if ancestor_masks[i] & bit_k:
                ancestor_masks[i] |= ancestor_masks[k]

    def static_precedes(first_idx: int, second_idx: int) -> bool:
        return bool(ancestor_masks[second_idx] & (1 << first_idx))

    def required_permissions_of(event: Event) -> set[str]:
        required = set(
            as_str_list(first_key(event.data, "permissions", "required_permissions", default=[]))
        )
        singular = first_key(
            event.data, "permission", "right", "action", "scope", "resource"
        )
        if singular is not None:
            required.add(str(singular))
        return required

    for access_idx in problem.access_idxs:
        access_event = problem.events[access_idx]
        ref = first_key(
            access_event.data, "session", "session_id", "session_ref", "login_ref", "login"
        )
        if not has_login_event:
            impossible[access_idx].add(True)
            continue
        if ref is not None:
            if str(ref) not in problem.session_refs:
                impossible[access_idx].add(True)
                continue

            login_idx = problem.session_refs.get(str(ref))
            permission_guaranteed = False
            if login_idx is not None:
                login_data = problem.events[login_idx].data
                granted = set(
                    as_str_list(first_key(login_data, "permissions", "rights", "scopes"))
                )
                required = required_permissions_of(access_event)
                mode = str(
                    first_key(access_event.data, "match", "permission_match", default="all")
                ).lower()
                if not required or "*" in granted:
                    permission_guaranteed = True
                elif mode == "any":
                    permission_guaranteed = any(p in granted for p in required)
                else:
                    permission_guaranteed = all(p in granted for p in required)

                if not permission_guaranteed and not has_permission_sources:
                    impossible[access_idx].add(True)

                # Conservative always-allow proof: login is forced first, its
                # direct issued permissions already satisfy the request, and
                # every possible lock/expiry/reload threat is forced after the
                # access.  This avoids a fruitless exponential search for a
                # deny witness in long fixed prefixes.
                if permission_guaranteed and static_precedes(login_idx, access_idx):
                    login_event = problem.events[login_idx]
                    employee = first_key(
                        login_event.data,
                        "employee_id",
                        "employee",
                        "emp",
                        "user_id",
                        "user",
                    )
                    station = event_station(problem, login_event)
                    generation = coerce_generation(
                        first_key(login_event.data, "generation", "seat_generation", "gen")
                    )
                    initial_generation = station_generation(problem, World(), station)
                    effective_generation = (
                        generation if generation is not None else initial_generation
                    )
                    safe_deny = effective_generation == initial_generation

                    if safe_deny:
                        for threat in problem.events:
                            if threat.kind == LOCK:
                                tt, lock_emp, lock_station, lock_generation = _target_of(
                                    threat.data
                                )
                                threat_lock = Lock(
                                    "static-threat",
                                    threat.eid,
                                    True,
                                    tt or "employee",
                                    lock_emp,
                                    lock_station,
                                    lock_generation,
                                )
                                if lock_matches(
                                    threat_lock,
                                    None if employee is None else str(employee),
                                    station,
                                    effective_generation,
                                ) and not static_precedes(access_idx, threat.idx):
                                    safe_deny = False
                                    break
                            elif threat.kind == EXPIRY:
                                expiry_ref = first_key(
                                    threat.data,
                                    "session",
                                    "session_id",
                                    "session_ref",
                                    "login_ref",
                                    "login",
                                )
                                threat_login_idx = (
                                    problem.session_refs.get(str(expiry_ref))
                                    if expiry_ref is not None
                                    else None
                                )
                                if threat_login_idx == login_idx and not static_precedes(
                                    access_idx, threat.idx
                                ):
                                    safe_deny = False
                                    break
                            elif threat.kind == RELOAD:
                                reload_station = event_station(problem, threat)
                                if (
                                    station is not None
                                    and reload_station == station
                                    and not static_precedes(access_idx, threat.idx)
                                ):
                                    safe_deny = False
                                    break

                    if safe_deny:
                        impossible[access_idx].add(False)

                    # A matching lock or station reload that is statically
                    # sandwiched between login and access certainly leaves the
                    # explicit session dead; unlock never revives it.
                    for threat in problem.events:
                        if threat.kind == LOCK:
                            tt, lock_emp, lock_station, lock_generation = _target_of(threat.data)
                            threat_lock = Lock(
                                "static-certain",
                                threat.eid,
                                True,
                                tt or "employee",
                                lock_emp,
                                lock_station,
                                lock_generation,
                            )
                            if (
                                lock_matches(
                                    threat_lock,
                                    None if employee is None else str(employee),
                                    station,
                                    effective_generation,
                                )
                                and static_precedes(login_idx, threat.idx)
                                and static_precedes(threat.idx, access_idx)
                            ):
                                impossible[access_idx].add(True)
                                break
                        if threat.kind == RELOAD:
                            reload_station = event_station(problem, threat)
                            if (
                                station is not None
                                and reload_station == station
                                and static_precedes(login_idx, threat.idx)
                                and static_precedes(threat.idx, access_idx)
                            ):
                                impossible[access_idx].add(True)
                                break
            continue

        employee = first_key(access_event.data, "employee_id", "employee", "emp", "user_id", "user")
        station = event_station(problem, access_event)
        matching_login = False
        for login_event in login_events:
            login_employee = first_key(
                login_event.data, "employee_id", "employee", "emp", "user_id", "user"
            )
            if employee is not None and login_employee is not None and str(login_employee) != str(employee):
                continue
            login_station = event_station(problem, login_event)
            if station is not None and login_station is not None and login_station != station:
                continue
            matching_login = True
            break
        if not matching_login:
            impossible[access_idx].add(True)
    cursor_cache: dict[int, tuple[tuple[int, ...], int]] = {}

    def cursors_and_mask(sid: int) -> tuple[tuple[int, ...], int]:
        code = state_codes[sid]
        cached = cursor_cache.get(code)
        if cached is None:
            cached = decode_cursors(code)
            cursor_cache[code] = cached
        return cached

    def transitions_for(sid: int) -> list[tuple[int, int, Outcome | None]]:
        result: list[tuple[int, int, Outcome | None]] = []
        cursors, mask = cursors_and_mask(sid)
        for event_idx, next_world, outcome in legal_transitions(
            problem,
            cursors,
            mask,
            state_worlds[sid],
            result_cache=apply_cache,
        ):
            event = problem.events[event_idx]
            child_code = state_codes[sid] + strides[event.source_idx]
            child = get_state(child_code, next_world)
            result.append((event_idx, child, outcome))
        return result

    def can_complete(sid: int) -> bool:
        cached = feasibility[sid]
        if cached == 2:
            return True
        if cached == 1:
            return False
        if state_codes[sid] == full_code:
            feasibility[sid] = 2
            return True

        transitions = transitions_for(sid)
        if not transitions:
            feasibility[sid] = 1
            if len(deadlocks) < 10:
                cursors, mask = cursors_and_mask(sid)
                remaining = [
                    problem.events[idxs[cursors[s]]].eid
                    for s, idxs in enumerate(problem.source_events)
                    if cursors[s] < len(idxs)
                ]
                deadlocks.append(
                    {
                        "code": "dynamic_prerequisite_deadlock",
                        "message": "no event is legally ready from a reachable prefix",
                        "next_source_events": remaining,
                        "executed": mask.bit_count(),
                    }
                )
            return False

        any_complete = False
        for event_idx, child, outcome in transitions:
            if can_complete(child):
                any_complete = True
                # Existence/feasibility only here.  Labels are obtained from
                # the lex-min complete order and targeted opposite searches;
                # this avoids a full label-collecting grid on ordinary cases.
                break
        feasibility[sid] = 2 if any_complete else 1
        return any_complete

    legal = can_complete(root)

    min_memo: dict[int, tuple[str, ...] | None] = {}

    def min_complete(sid: int) -> tuple[str, ...] | None:
        if sid in min_memo:
            return min_memo[sid]
        if state_codes[sid] == full_code:
            min_memo[sid] = ()
            return ()
        for event_idx, child, _outcome in transitions_for(sid):
            if can_complete(child):
                suffix = min_complete(child)
                if suffix is not None:
                    answer = (problem.events[event_idx].eid,) + suffix
                    min_memo[sid] = answer
                    return answer
        min_memo[sid] = None
        return None

    global_order = min_complete(root) if legal else None

    def deny_witness_impossible_now(sid: int, target_idx: int) -> bool:
        """Conservative prune: an allowed live session with no remaining
        threat that can occur before the access can never produce deny."""
        target_event = problem.events[target_idx]
        world = state_worlds[sid]
        session = find_session(problem, world, target_event.data)
        if session is None or not session.accepted or not session.alive:
            return False
        current = evaluate_access(problem, world, target_event)
        if not current.allowed:
            # Permissions are frozen; this explicit session will deny.
            return False

        _cursors, done_mask = cursors_and_mask(sid)
        for threat in problem.events:
            if (1 << threat.idx) & done_mask:
                continue
            if threat.kind == LOCK:
                tt, employee, station, generation = _target_of(threat.data)
                threat_lock = Lock(
                    "prune-threat",
                    threat.eid,
                    True,
                    tt or "employee",
                    employee,
                    station,
                    generation,
                )
                if lock_matches(
                    threat_lock,
                    session.employee_id,
                    session.station_id,
                    session.generation,
                ) and not static_precedes(target_idx, threat.idx):
                    return False
            elif threat.kind == EXPIRY:
                expiry_ref = first_key(
                    threat.data,
                    "session",
                    "session_id",
                    "session_ref",
                    "login_ref",
                    "login",
                )
                login_idx = (
                    problem.session_refs.get(str(expiry_ref))
                    if expiry_ref is not None
                    else None
                )
                if (
                    login_idx is not None
                    and session.login_event == problem.events[login_idx].eid
                    and not static_precedes(target_idx, threat.idx)
                ):
                    return False
            elif threat.kind == RELOAD:
                if (
                    session.station_id is not None
                    and event_station(problem, threat) == session.station_id
                    and not static_precedes(target_idx, threat.idx)
                ):
                    return False
        return True

    def allow_witness_impossible_now(sid: int, target_idx: int) -> bool:
        """Conservative prune for an explicit session that is already dead or
        already lacks frozen permissions; neither condition can recover."""
        target_event = problem.events[target_idx]
        ref = first_key(
            target_event.data, "session", "session_id", "session_ref", "login_ref", "login"
        )
        if ref is None:
            return False
        session = find_session(problem, state_worlds[sid], target_event.data)
        if session is None:
            return False
        if not session.accepted or not session.alive:
            return True
        decision = evaluate_access(problem, state_worlds[sid], target_event)
        return not decision.allowed and decision.reason == "missing_permission"

    def constrained_witness(target_idx: int, wanted: bool) -> tuple[str, ...] | None:
        memo: dict[int, tuple[str, ...] | None] = {}

        def best(sid: int) -> tuple[str, ...] | None:
            if sid in memo:
                return memo[sid]
            if not wanted and deny_witness_impossible_now(sid, target_idx):
                memo[sid] = None
                return None
            if wanted and allow_witness_impossible_now(sid, target_idx):
                memo[sid] = None
                return None
            for event_idx, child, outcome in transitions_for(sid):
                eid = problem.events[event_idx].eid
                if event_idx == target_idx:
                    if (
                        outcome is not None
                        and outcome.allowed == wanted
                        and can_complete(child)
                    ):
                        suffix = min_complete(child)
                        if suffix is not None:
                            answer = (eid,) + suffix
                            memo[sid] = answer
                            return answer
                    continue
                suffix = best(child)
                if suffix is not None:
                    answer = (eid,) + suffix
                    memo[sid] = answer
                    return answer
            memo[sid] = None
            return None

        return best(root)

    access_reports: list[dict[str, Any]] = []
    global_decisions: dict[int, bool] = {}
    if legal and global_order is not None:
        replay_world = World()
        eid_to_idx = {event.eid: event.idx for event in problem.events}
        for eid in global_order:
            event_idx = eid_to_idx[eid]
            event = problem.events[event_idx]
            replay_world, outcome = apply_event(problem, replay_world, event)
            if event.kind == ACCESS and outcome is not None:
                global_decisions[event_idx] = bool(outcome.allowed)

    if legal:
        for idx in problem.access_idxs:
            event = problem.events[idx]
            base_allowed = global_decisions[idx]
            opposite = not base_allowed

            # The unrestricted lex-min legal order is also the lex-min witness
            # for its own outcome.  Search only for the opposite outcome.
            opposite_witness = None
            if opposite not in impossible[idx]:
                opposite_witness = constrained_witness(idx, opposite)

            if opposite_witness is not None:
                classification = "ambiguous"
                allow_witness = global_order if base_allowed else opposite_witness
                deny_witness = opposite_witness if base_allowed else global_order
            elif base_allowed:
                classification = "always_allow"
                allow_witness = global_order
                deny_witness = None
            else:
                classification = "always_deny"
                allow_witness = None
                deny_witness = global_order

            allow_possible = allow_witness is not None
            deny_possible = deny_witness is not None
            witnesses = {
                "allow": list(allow_witness) if allow_witness is not None else None,
                "deny": list(deny_witness) if deny_witness is not None else None,
            }
            witness_choices = [
                (outcome, witness)
                for outcome, witness in (("allow", allow_witness), ("deny", deny_witness))
                if witness is not None
            ]
            witness_outcome, singular_witness = (
                min(witness_choices, key=lambda item: item[1]) if witness_choices else (None, None)
            )
            access_reports.append(
                {
                    "id": event.eid,
                    "verdict": classification,
                    "classification": classification,
                    "classification_zh": {
                        "always_allow": "所有合法全序均允许",
                        "always_deny": "所有合法全序均拒绝",
                        "ambiguous": "允许和拒绝两种结果皆可",
                    }.get(classification, classification),
                    "allow_possible": allow_possible,
                    "deny_possible": deny_possible,
                    "possible_decisions": [
                        name
                        for name, possible in (("allow", allow_possible), ("deny", deny_possible))
                        if possible
                    ],
                    "universal_decision": (
                        "allow" if classification == "always_allow"
                        else "deny" if classification == "always_deny"
                        else "both" if classification == "ambiguous"
                        else None
                    ),
                    "decision_in_all_legal_orders": (
                        "allow" if classification == "always_allow"
                        else "deny" if classification == "always_deny"
                        else None
                    ),
                    "witness_outcome": witness_outcome,
                    "witness": list(singular_witness) if singular_witness is not None else None,
                    "witness_allow": witnesses["allow"],
                    "witness_deny": witnesses["deny"],
                    "witnesses": witnesses,
                    "reason_hint": None,
                }
            )

    conflicts: list[dict[str, Any]] = []
    if not legal:
        conflicts.append(
            {
                "code": "no_legal_total_order",
                "message": "the records have no total order satisfying all prerequisites",
                "deadlocks": deadlocks,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": problem.document.get("case_id"),
        "status": "ok" if legal else "conflict",
        "legal": legal,
        "event_count": len(problem.events),
        "source_count": source_count,
        "access_count": len(access_reports),
        "stats": {
            "memoized_prefix_states": len(key_to_id),
            "canonical_world_states": len(world_objects),
            "timestamp_edges_added": 0,
            "open_session_limit_hint": problem.document.get("max_open_sessions", 8),
        },
        "lexicographically_smallest_legal_order": list(global_order) if global_order else None,
        "witness_order": list(global_order) if global_order else None,
        "witness": list(global_order) if global_order else None,
        "accesses": access_reports,
        "verdicts": access_reports,
        "decisions": access_reports,
        "conflicts": conflicts,
    }
