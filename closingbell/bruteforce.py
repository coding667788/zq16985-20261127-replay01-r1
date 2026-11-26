"""Exhaustive small-graph oracle used by unit tests."""

from __future__ import annotations

from typing import Any

from .engine import (
    ACCESS,
    World,
    ClosingBellInputError,
    analyze_document,
    build_problem,
    legal_transitions,
)


def brute_force_problem(problem, max_orders: int | None = None):
    """Enumerate every legal total order, one recursive branch per order.

    Returns ``[(event_id_tuple, {access_event_id: allowed_bool}), ...]``.
    The production solver deliberately does not call this on full cases.
    """
    n = len(problem.events)
    full_mask = (1 << n) - 1
    root_cursors = tuple(0 for _ in problem.source_events)
    orders: list[tuple[tuple[str, ...], dict[str, bool]]] = []

    def visit(cursors: tuple[int, ...], mask: int, world: World,
              order: list[str], decisions: dict[str, bool]) -> None:
        if max_orders is not None and len(orders) >= max_orders:
            return
        if mask == full_mask:
            orders.append((tuple(order), dict(decisions)))
            return

        transitions = legal_transitions(problem, cursors, mask, world)
        for event_idx, next_world, outcome in transitions:
            event = problem.events[event_idx]
            next_cursors = list(cursors)
            next_cursors[event.source_idx] += 1
            next_mask = mask | (1 << event_idx)
            next_decisions = decisions
            if event.kind == ACCESS and outcome is not None:
                next_decisions = dict(decisions)
                next_decisions[event.eid] = bool(outcome.allowed)
            order.append(event.eid)
            visit(tuple(next_cursors), next_mask, next_world, order, next_decisions)
            order.pop()

    visit(root_cursors, 0, World(), [], {})
    return orders


def brute_force_document(document: dict[str, Any], max_orders: int | None = None):
    problem = build_problem(document)
    return brute_force_problem(problem, max_orders=max_orders)


def compare_report_to_bruteforce(document: dict[str, Any]) -> dict[str, Any]:
    """Test helper: compare all outcome sets and both lexicographic witnesses."""
    report = analyze_document(document)
    if not report.get("legal"):
        return {"report": report, "orders": []}

    orders = brute_force_document(document)
    by_access: dict[str, dict[bool, list[tuple[str, ...]]]] = {}
    for order, decisions in orders:
        for access_id, allowed in decisions.items():
            bucket = by_access.setdefault(access_id, {True: [], False: []})
            bucket[allowed].append(order)

    errors: list[str] = []
    for access_report in report["accesses"]:
        aid = access_report["id"]
        brute_allow = sorted(by_access.get(aid, {}).get(True, []))
        brute_deny = sorted(by_access.get(aid, {}).get(False, []))
        if bool(brute_allow) != access_report["allow_possible"]:
            errors.append(f"{aid}: allow existence mismatch")
        if bool(brute_deny) != access_report["deny_possible"]:
            errors.append(f"{aid}: deny existence mismatch")

        for wanted, key, candidates in (
            (True, "allow", brute_allow),
            (False, "deny", brute_deny),
        ):
            witness = access_report["witnesses"][key]
            if witness is None:
                continue
            witness_tuple = tuple(witness)
            if witness_tuple not in candidates:
                errors.append(f"{aid}: {key} witness is not a brute-force legal order")
            elif witness_tuple != min(candidates):
                errors.append(f"{aid}: {key} witness is not lexicographically smallest")

    all_orders = [order for order, _ in orders]
    if report["lexicographically_smallest_legal_order"] is not None:
        global_witness = tuple(report["lexicographically_smallest_legal_order"])
        if not all_orders or global_witness != min(all_orders):
            errors.append("global lexicographic witness mismatch")

    return {"report": report, "orders": orders, "errors": errors}
