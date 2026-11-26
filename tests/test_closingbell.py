import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from closingbell import analyze_document, brute_force_document
from closingbell.bruteforce import compare_report_to_bruteforce
from closingbell.engine import World, apply_event, build_problem

EXAMPLES = ROOT / "examples"


def check_small_case(testcase, document):
    comparison = compare_report_to_bruteforce(document)
    testcase.assertEqual(comparison["errors"], [], comparison["errors"])
    return comparison


def one_source(events):
    return {"sources": [{"id": "only", "events": events}]}


class TopologyOracleTests(unittest.TestCase):
    def test_reload_small_topology(self):
        doc = {
            "initial_generation": 1,
            "sources": [
                {
                    "id": "ws",
                    "events": [
                        {"id": "L", "type": "login", "employee_id": "E",
                         "session_id": "S", "station_id": "W", "generation": 1,
                         "permissions": ["p"]},
                        {"id": "R", "type": "reload", "station_id": "W",
                         "to_generation": 2},
                    ],
                },
                {
                    "id": "desk",
                    "events": [
                        {"id": "A", "type": "access", "after": ["L"],
                         "session_id": "S", "permission": "p"}
                    ],
                },
            ],
        }
        comp = check_small_case(self, doc)
        orders = [order for order, _ in comp["orders"]]
        self.assertEqual(orders, [("L", "A", "R"), ("L", "R", "A")])
        access = comp["report"]["accesses"][0]
        self.assertEqual(access["classification"], "ambiguous")
        self.assertEqual(access["witnesses"]["allow"], ["L", "A", "R"])
        self.assertEqual(access["witnesses"]["deny"], ["L", "R", "A"])

    def test_two_simultaneous_locks_small_topology(self):
        doc = {
            "sources": [
                {
                    "id": "ws",
                    "events": [
                        {"id": "L", "type": "login", "employee_id": "E",
                         "session_id": "S", "station_id": "W", "permissions": ["p"]}
                    ],
                },
                {
                    "id": "desk",
                    "events": [
                        {"id": "LA", "type": "lock", "lock_id": "la",
                         "target_type": "employee", "employee_id": "E"},
                        {"id": "LB", "type": "lock", "lock_id": "lb",
                         "target_type": "station", "station_id": "W"},
                        {"id": "UA", "type": "unlock", "lock_id": "la"},
                        {"id": "A", "type": "access", "session_id": "S",
                         "permission": "p"},
                    ],
                },
            ],
        }
        comp = check_small_case(self, doc)
        # Login can occupy any of five positions against the four-event chain.
        self.assertEqual(len(comp["orders"]), 5)
        access = comp["report"]["accesses"][0]
        self.assertEqual(access["classification"], "always_deny")
        self.assertFalse(access["allow_possible"])

        problem = build_problem(doc)
        by_id = {e.eid: e for e in problem.events}
        world = World()
        for eid in ("L", "LA", "LB"):
            world, _ = apply_event(problem, world, by_id[eid])
        active = [lock.lock_id for lock in world.locks if lock.active]
        self.assertEqual(sorted(active), ["la", "lb"])

        world, _ = apply_event(problem, world, by_id["UA"])
        active = [lock.lock_id for lock in world.locks if lock.active]
        self.assertEqual(active, ["lb"])
        outcome = apply_event(problem, world, by_id["A"])[1]
        self.assertFalse(outcome.allowed)

    def test_repeated_heartbeats_topology(self):
        doc = {
            "sources": [
                {
                    "id": "ws",
                    "events": [
                        {"id": "L", "type": "login", "session_id": "S",
                         "employee_id": "E", "station_id": "W", "permissions": ["p"]},
                        {"id": "H1", "type": "heartbeat", "session_id": "S"},
                        {"id": "H2", "type": "heartbeat", "session_id": "S"},
                    ],
                },
                {
                    "id": "desk",
                    "events": [
                        {"id": "X", "type": "expiry", "session_id": "S", "renewal": 1},
                        {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
                    ],
                },
            ],
        }
        comp = check_small_case(self, doc)
        access = comp["report"]["accesses"][0]
        self.assertEqual(access["classification"], "ambiguous")
        # Expiry 1 after both heartbeats is stale; between H1 and H2 it fires.
        self.assertEqual(access["witnesses"]["allow"],
                         ["L", "H1", "H2", "X", "A"])
        self.assertEqual(access["witnesses"]["deny"],
                         ["L", "H1", "X", "A", "H2"])
        self.assertEqual(comp["report"]["lexicographically_smallest_legal_order"],
                         ["L", "H1", "H2", "X", "A"])

    def test_duplicate_or_repeated_heartbeats_keep_monotone_renewal(self):
        doc = one_source([
            {"id": "L", "type": "login", "session_id": "S",
             "employee_id": "E", "station_id": "W", "permissions": ["p"]},
            {"id": "H1", "type": "heartbeat", "session_id": "S"},
            {"id": "H2", "type": "heartbeat", "session_id": "S"},
            {"id": "H3", "type": "heartbeat", "session_id": "S"},
            {"id": "X2", "type": "expiry", "session_id": "S", "renewal": 2},
            {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
        ])
        comp = check_small_case(self, doc)
        # Totally ordered: X2 sees renewal 3 and is stale, so access allows.
        self.assertEqual(len(comp["orders"]), 1)
        self.assertEqual(comp["report"]["accesses"][0]["classification"], "always_allow")

    def test_locked_login_is_denied_but_replay_continues(self):
        doc = one_source([
            {"id": "K", "type": "lock", "target_type": "employee", "employee_id": "E"},
            {"id": "L", "type": "login", "session_id": "S",
             "employee_id": "E", "station_id": "W", "permissions": ["p"]},
            {"id": "H", "type": "heartbeat", "session_id": "S"},
            {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
        ])
        report = analyze_document(doc)
        self.assertTrue(report["legal"])
        self.assertEqual(report["accesses"][0]["classification"], "always_deny")
        self.assertEqual(len(brute_force_document(doc)), 1)

    def test_heartbeat_does_not_refresh_role_snapshot(self):
        doc = one_source([
            {"id": "R", "type": "roster", "station_id": "W",
             "entries": [{"employee_id": "E", "roles": ["cashier"]}]},
            {"id": "P", "type": "role_snapshot",
             "roles": {"cashier": ["p"]}},
            {"id": "L", "type": "login", "session_id": "S",
             "employee_id": "E", "station_id": "W"},
            {"id": "P2", "type": "role_snapshot",
             "roles": {"cashier": ["other"]}},
            {"id": "H", "type": "heartbeat", "session_id": "S"},
            {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
        ])
        comp = check_small_case(self, doc)
        self.assertEqual(comp["report"]["accesses"][0]["classification"], "always_allow")

    def test_anonymous_access_before_login_is_legal_denial(self):
        doc = {
            "sources": [
                {"id": "ws", "events": [
                    {"id": "L", "type": "login", "session_id": "S",
                     "employee_id": "E", "station_id": "W", "permissions": ["p"]}
                ]},
                {"id": "desk", "events": [
                    {"id": "A", "type": "access", "session_id": "S", "permission": "p"}
                ]},
            ]
        }
        comp = check_small_case(self, doc)
        self.assertEqual(len(comp["orders"]), 2)
        self.assertEqual(comp["report"]["accesses"][0]["classification"], "ambiguous")

    def test_timestamps_do_not_change_order_or_verdict(self):
        base = {
            "sources": [
                {"id": "ws", "events": [
                    {"id": "L", "type": "login", "session_id": "S",
                     "employee_id": "E", "station_id": "W", "permissions": ["p"],
                     "at": "1999-01-01T00:00:00"},
                    {"id": "R", "type": "reload", "station_id": "W", "to_generation": 2},
                ]},
                {"id": "desk", "events": [
                    {"id": "A", "type": "access", "after": ["L"],
                     "session_id": "S", "permission": "p",
                     "at": "2099-01-01T00:00:00"}
                ]},
            ]
        }
        changed = json.loads(json.dumps(base))
        for source in changed["sources"]:
            for event in source["events"]:
                event["at"] = "1900-01-01T00:00:00"
        first = analyze_document(base)
        second = analyze_document(changed)
        self.assertEqual(first["accesses"], second["accesses"])
        self.assertEqual(
            first["lexicographically_smallest_legal_order"],
            second["lexicographically_smallest_legal_order"],
        )
        self.assertEqual(first["stats"]["timestamp_edges_added"], 0)

    def test_explicit_ordered_segment_keeps_historical_decision(self):
        doc = {
            "sources": [
                {"id": "ws", "events": [
                    {"id": "L", "type": "login", "session_id": "S",
                     "employee_id": "E", "station_id": "W", "permissions": ["p"]},
                    {"id": "H", "type": "heartbeat", "session_id": "S"},
                    {"id": "X", "type": "expiry", "session_id": "S", "renewal": 1},
                    {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
                ]},
                {"id": "noise", "events": [
                    {"id": "N1", "type": "note"},
                    {"id": "N2", "type": "note"},
                ]},
            ]
        }
        comp = check_small_case(self, doc)
        self.assertEqual(len(comp["orders"]), 15)
        access = comp["report"]["accesses"][0]
        self.assertEqual(access["classification"], "always_deny")
        witness = access["witness_deny"]
        self.assertLess(witness.index("L"), witness.index("H"))
        self.assertLess(witness.index("H"), witness.index("X"))
        self.assertLess(witness.index("X"), witness.index("A"))

    def test_precedence_cycle_reported_separately(self):
        doc = {
            "precedence": [["A", "B"], ["B", "A"]],
            "sources": [{"id": "s", "events": [
                {"id": "A", "type": "note"},
                {"id": "B", "type": "note"},
            ]}],
        }
        report = analyze_document(doc)
        self.assertFalse(report["legal"])
        self.assertEqual(report["status"], "conflict")
        self.assertTrue(any(c["code"] == "precedence_cycle" for c in report["conflicts"]))

    def test_expiry_for_unreachable_renewal_is_conflict(self):
        doc = one_source([
            {"id": "L", "type": "login", "session_id": "S",
             "employee_id": "E", "station_id": "W"},
            {"id": "H", "type": "heartbeat", "session_id": "S"},
            {"id": "X", "type": "expiry", "session_id": "S", "renewal": 2},
        ])
        report = analyze_document(doc)
        self.assertFalse(report["legal"])
        self.assertEqual(report["conflicts"][0]["code"], "no_legal_total_order")

    def test_full_six_by_twelve_scale_is_memoized_not_factorial(self):
        document = {
            "sources": [
                {
                    "id": f"source-{i}",
                    "events": [
                        {
                            "id": f"a{i:02d}-{j:02d}",
                            "type": "access",
                            "employee_id": f"nobody-{i}",
                            "station_id": f"NOWHERE-{i}",
                            "permission": "p",
                        }
                        for j in range(12)
                    ],
                }
                for i in range(6)
            ]
        }
        report = analyze_document(document)
        self.assertTrue(report["legal"])
        self.assertEqual(len(report["accesses"]), 72)
        self.assertTrue(all(a["classification"] == "always_deny" for a in report["accesses"]))
        self.assertEqual(len(report["lexicographically_smallest_legal_order"]), 72)
        # Static identity mismatch closes the allow side immediately; only a
        # compact memoized frontier is materialized, not 72!/(12!^6) orders.
        self.assertLess(report["stats"]["memoized_prefix_states"], 1000)

    def test_eight_live_sessions_six_by_twelve_scale(self):
        sources = []
        next_session = 0
        login_slots = [2, 2, 2, 1, 1, 0]
        for source_idx in range(6):
            events = []
            for _ in range(login_slots[source_idx]):
                sid = next_session
                next_session += 1
                events.append({
                    "id": f"L{sid}", "type": "login", "session_id": f"S{sid}",
                    "employee_id": f"E{sid}", "station_id": f"W{source_idx}",
                    "permissions": ["p"],
                })
            j = 0
            while len(events) < 12:
                events.append({
                    "id": f"A{source_idx}-{j}", "type": "access",
                    "session_id": f"S{j % 8}", "permission": "p",
                })
                j += 1
            sources.append({"id": f"src{source_idx}", "events": events})

        report = analyze_document({"sources": sources})
        self.assertTrue(report["legal"])
        self.assertEqual(next_session, 8)
        self.assertEqual(len(report["accesses"]), 64)
        self.assertIn("ambiguous", {a["classification"] for a in report["accesses"]})
        self.assertLess(report["stats"]["memoized_prefix_states"], 20000)

    def test_explicit_unlock_cannot_unlock_other_lock(self):
        doc = one_source([
            {"id": "L", "type": "login", "session_id": "S",
             "employee_id": "E", "station_id": "W", "permissions": ["p"]},
            {"id": "K1", "type": "lock", "lock_id": "one",
             "target_type": "employee", "employee_id": "E"},
            {"id": "K2", "type": "lock", "lock_id": "two",
             "target_type": "employee", "employee_id": "E"},
            {"id": "U", "type": "unlock", "lock_id": "one"},
            {"id": "A", "type": "access", "session_id": "S", "permission": "p"},
        ])
        report = analyze_document(doc)
        self.assertEqual(report["accesses"][0]["classification"], "always_deny")


class ExampleAndCliTests(unittest.TestCase):
    def test_all_examples_match_bruteforce(self):
        for path in sorted(EXAMPLES.glob("*.json")):
            with self.subTest(example=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                comparison = compare_report_to_bruteforce(document)
                self.assertEqual(comparison["errors"], [], comparison["errors"])

    def test_cli_json_output(self):
        path = EXAMPLES / "reload_generation.json"
        proc = subprocess.run(
            [sys.executable, "-m", "closingbell", str(path), "--compact"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["legal"])
        self.assertEqual(report["schema_version"], "closingbell/v1")
        self.assertTrue(report["accesses"][0]["witnesses"]["allow"])
        self.assertTrue(report["accesses"][0]["witnesses"]["deny"])


if __name__ == "__main__":
    unittest.main()
