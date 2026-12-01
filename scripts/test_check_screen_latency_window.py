import unittest

from scripts.check_screen_latency_window import LEGACY_ROUTES, ROUTES, audit


def _example():
    return {
        "schema_version": 2, "kind": "approved", "evidence": "approved-fixture-id",
        "deployment": "deploy-a", "deployed_at": "2026-11-20T09:00:00+09:00",
        "coverage": [{
            "start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
            "deployment": "deploy-a", "process": "process-a",
            "routes": {
                route: {"requests": 2, "measured": 2, "over_1000ms": 0, "indeterminate": 0}
                for route in ROUTES
            },
        }],
    }


def _legacy_example():
    return {
        "schema_version": 1, "kind": "approved", "evidence": "approved-fixture-id",
        "deployment": "deploy-a", "deployed_at": "2026-11-20T09:00:00+09:00",
        "coverage": [{"start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z", "deployment": "deploy-a"}],
        "routes": {route: {"requests": 2, "over_1000ms": 0, "indeterminate": 0} for route in LEGACY_ROUTES},
    }


class ScreenLatencyWindowTest(unittest.TestCase):
    def test_complete_window_uses_exactly_24h_from_deployment_in_utc(self):
        data = _example()
        part = data["coverage"][0]
        data["coverage"] = [{**part, "start": "2026-11-20T12:00:00Z", "process": "process-b"},
                            {**part, "end": "2026-11-20T21:00:00+09:00"}]
        result = audit(data)
        self.assertEqual(result["start_utc"], "2026-11-20T00:00:00+00:00")
        self.assertEqual(result["end_utc"], "2026-11-21T00:00:00+00:00")
        self.assertEqual(result["window_status"], "complete")
        self.assertEqual(result["operational_status"], "pass")

    def test_synthetic_pass_does_not_count_as_operational_evidence(self):
        data = _example()
        data["kind"] = "synthetic"
        result = audit(data)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["operational_status"], "synthetic_only")

    def test_clipped_or_missing_coverage_is_unverified(self):
        for edge, value in (("start", "2026-11-20T00:00:01Z"), ("end", "2026-11-20T23:59:59Z")):
            with self.subTest(edge=edge):
                data = _example()
                data["coverage"][0][edge] = value
                result = audit(data)
                self.assertEqual((result["window_status"], result["status"]), ("partial", "unverified"))
        data = _example()
        data["coverage"] = []
        self.assertEqual(audit(data)["window_status"], "partial")

    def test_restart_gap_in_same_deployment_cannot_be_hidden_by_correct_outer_endpoints(self):
        data = _example()
        part = data["coverage"][0]
        data["coverage"] = [{**part, "end": "2026-11-20T12:00:00Z"},
                            {**part, "start": "2026-11-20T12:00:01Z", "process": "process-b"}]
        result = audit(data)
        self.assertEqual((result["window_status"], result["operational_status"]), ("partial", "unverified"))

    def test_deployment_change_blocks_pass_even_with_complete_time_coverage(self):
        data = _example()
        part = data["coverage"][0]
        data["coverage"] = [{**part, "end": "2026-11-20T12:00:00Z"},
                            {**part, "start": "2026-11-20T12:00:00Z", "deployment": "deploy-b"}]
        result = audit(data)
        self.assertEqual((result["window_status"], result["status"]), ("deployment_changed", "unverified"))

    def test_zero_missing_and_rounded_samples_are_distinct(self):
        data = _example()
        empty, missing, uncertain, fine = ROUTES[:4]
        data["coverage"][0]["routes"][empty].update(requests=0, measured=0)
        del data["coverage"][0]["routes"][missing]
        data["coverage"][0]["routes"][uncertain]["indeterminate"] = 1
        result = audit(data)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual([result["routes"][route]["status"] for route in (empty, missing, uncertain, fine)],
                         ["no_samples", "missing", "indeterminate", "within_limit"])

    def test_an_observed_violation_is_retained_even_in_a_partial_window(self):
        data = _example()
        data["coverage"][0]["routes"][ROUTES[0]]["over_1000ms"] = 1
        self.assertEqual(audit(data)["status"], "over_limit")
        data["coverage"][0]["end"] = "2026-11-20T20:00:00Z"
        result = audit(data)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["routes"][ROUTES[0]]["status"], "over_limit")

    def test_batch_and_estimates_are_out_of_scope(self):
        data = _example()
        for route in ("GET /api/batch/{kind}", "GET /api/estimates"):
            data["coverage"][0]["routes"][route] = {"requests": 1, "over_1000ms": 1, "indeterminate": 0}
        result = audit(data)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(tuple(result["routes"]), ROUTES)

    def test_rejects_inconsistent_counts_and_ambiguous_windows(self):
        data = _example()
        data["coverage"][0]["routes"][ROUTES[0]]["over_1000ms"] = 3
        with self.assertRaisesRegex(ValueError, "route counts"):
            audit(data)
        data = _example()
        data["coverage"].append(data["coverage"][0])
        with self.assertRaisesRegex(ValueError, "overlap"):
            audit(data)
        data = _example()
        data["deployed_at"] = "2026-11-20T09:00:00"
        with self.assertRaisesRegex(ValueError, "offset"):
            audit(data)

    def test_route_evidence_missing_only_after_restart_blocks_pass(self):
        data = _example()
        part = data["coverage"][0]
        route = "GET /api/health"
        remaining = {key: row for key, row in part["routes"].items() if key != route}
        data["coverage"] = [
            {**part, "end": "2026-11-20T12:00:00Z"},
            {**part, "start": "2026-11-20T12:00:00Z", "process": "process-b", "routes": remaining},
        ]
        result = audit(data)
        self.assertEqual((result["window_status"], result["operational_status"]), ("complete", "unverified"))
        self.assertEqual(result["routes"][route]["status"], "missing")
        self.assertEqual(result["routes"][route]["missing_intervals"], 1)
        self.assertEqual(result["routes"][route]["measured"], 2)

        remaining[route] = {"requests": 0, "measured": 0, "over_1000ms": 0, "indeterminate": 0}
        self.assertEqual(audit(data)["status"], "pass")

    def test_some_missing_samples_block_pass_even_when_route_has_measurements(self):
        data = _example()
        route = "GET /api/calendar"
        data["coverage"][0]["routes"][route]["measured"] = 1
        result = audit(data)
        self.assertEqual((result["window_status"], result["operational_status"]), ("complete", "unverified"))
        self.assertEqual(result["routes"][route]["status"], "missing_samples")

    def test_legacy_aggregate_retains_findings_but_cannot_pass(self):
        data = _legacy_example()
        result = audit(data)
        self.assertEqual((result["window_status"], result["operational_status"]), ("complete", "unverified"))
        data["routes"][LEGACY_ROUTES[0]]["over_1000ms"] = 1
        self.assertEqual(audit(data)["operational_status"], "over_limit")

    def test_rejects_missing_process_id_and_inconsistent_measurement_count(self):
        data = _example()
        data["coverage"][0]["process"] = " "
        with self.assertRaisesRegex(ValueError, "process ID"):
            audit(data)
        data = _example()
        data["coverage"][0]["routes"][ROUTES[0]]["measured"] = 3
        with self.assertRaisesRegex(ValueError, "route counts"):
            audit(data)
