from __future__ import annotations

import concurrent.futures
import json
import pathlib
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import controller


NOW_MS = 1_800_000_000_000


def snapshot(*, secondary: float = 0, weighted: bool = False, observed_at: int = NOW_MS) -> dict:
    return {
        "observedAt": observed_at,
        "primary": controller.PRIMARY_ADDRESS,
        "primaryOnly": secondary == 0,
        "weighted": weighted,
        "ttl": 600,
        "secondaryEnabled": secondary > 0,
        "primaryPercent": 100 - secondary,
        "secondaryPercent": secondary,
        "error": None,
    }


def baseline_state(secondary: int = 0) -> controller.ControlState:
    if secondary == 0:
        return controller.ControlState(True, False, 100, 1)
    return controller.ControlState(True, True, 100 - secondary, secondary)


class LockedPreviewTests(unittest.TestCase):
    def write_snapshot(self, directory: str, value: dict) -> pathlib.Path:
        path = pathlib.Path(directory) / "status.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_status_is_locked_and_omits_record_and_address_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_snapshot(directory, snapshot())
            result = controller._status_payload(path, NOW_MS)
        self.assertTrue(result["locked"])
        self.assertEqual(result["reason"], "acceptance_required")
        self.assertTrue(result["snapshotAvailable"])
        self.assertNotIn("primary", result)
        self.assertNotIn("address", result)
        self.assertNotIn("recordId", result)
        self.assertNotIn("value", result)

    def test_preview_returns_target_and_never_unlocks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_snapshot(directory, snapshot())
            status, result = controller.preview_response(
                b'{"secondaryPercent":20,"expected":0}', path, NOW_MS
            )
        self.assertEqual(status, 200)
        self.assertEqual(result, {
            "locked": True,
            "reason": "acceptance_required",
            "primaryPercent": 80,
            "secondaryPercent": 20,
            "expected": 0,
        })

    def test_preview_checks_compare_and_swap(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_snapshot(directory, snapshot(secondary=20, weighted=True))
            status, result = controller.preview_response(
                b'{"secondaryPercent":30,"expected":10}', path, NOW_MS
            )
        self.assertEqual(status, 409)
        self.assertEqual(result, {"locked": True, "reason": "state_changed"})

    def test_preview_rejects_stale_and_non_integral_state(self):
        with tempfile.TemporaryDirectory() as directory:
            stale = self.write_snapshot(directory, snapshot(observed_at=NOW_MS - 300_001))
            stale_status, stale_result = controller.preview_response(
                b'{"secondaryPercent":20,"expected":0}', stale, NOW_MS
            )
            fractional = self.write_snapshot(directory, snapshot(secondary=33.333, weighted=True))
            fraction_status, fraction_result = controller.preview_response(
                b'{"secondaryPercent":40,"expected":33}', fractional, NOW_MS
            )
        self.assertEqual(stale_status, 409)
        self.assertEqual(stale_result["reason"], "snapshot_stale")
        self.assertEqual(fraction_status, 409)
        self.assertEqual(fraction_result["reason"], "state_unrepresentable")

    def test_preview_rejects_duplicate_keys_and_boolean_percentages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_snapshot(directory, snapshot())
            duplicate = controller.preview_response(
                b'{"secondaryPercent":20,"secondaryPercent":30,"expected":0}', path, NOW_MS
            )
            boolean = controller.preview_response(
                b'{"secondaryPercent":true,"expected":0}', path, NOW_MS
            )
        self.assertEqual(duplicate[0], 400)
        self.assertEqual(boolean[0], 400)

    def test_apply_is_always_locked_without_reading_a_snapshot(self):
        self.assertEqual(controller.apply_response(), (
            423, {"locked": True, "reason": "acceptance_required"}
        ))


class MockAdjustmentTests(unittest.TestCase):
    def make_coordinator(self, directory: str, backend: controller.MockBackend):
        ledger = controller.SqliteReplayLedger(pathlib.Path(directory) / "replay.sqlite3")
        return controller.AdjustmentCoordinator(backend, ledger)

    def test_concurrent_cas_allows_only_one_change_from_same_expected_state(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(baseline_state(20))
            coordinator = self.make_coordinator(directory, backend)
            requests = ((30, "request-concurrent-0001"), (40, "request-concurrent-0002"))
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(
                    lambda item: coordinator.apply(item[0], 20, item[1]), requests
                ))
        self.assertCountEqual([item.code for item in results], ["applied", "state_changed"])
        self.assertIn(backend.state.secondary_percent(), {30, 40})

    def test_request_id_cannot_be_replayed_after_process_recreation(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(baseline_state())
            request_id = "request-replay-00000001"
            first = self.make_coordinator(directory, backend).apply(25, 0, request_id)
            second = self.make_coordinator(directory, backend).apply(30, 25, request_id)
        self.assertEqual(first.code, "applied")
        self.assertEqual(second.code, "replayed")
        self.assertEqual(backend.state.secondary_percent(), 25)

    def test_lost_write_response_is_resolved_by_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(
                baseline_state(), fail_after={"enable_secondary"}
            )
            result = self.make_coordinator(directory, backend).apply(
                30, 0, "request-lost-response-0001"
            )
        self.assertEqual(result.code, "applied_confirmed_by_readback")
        self.assertEqual(result.secondary_percent, 30)

    def test_failed_write_and_failed_readback_restore_primary_and_verify(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(
                baseline_state(20),
                fail_before={"weight_secondary"},
                fail_read_calls={2},
            )
            result = self.make_coordinator(directory, backend).apply(
                30, 20, "request-failure-recovery-0001"
            )
        self.assertEqual(result.code, "failed_recovered_primary")
        self.assertTrue(backend.state.primary_enabled)
        self.assertFalse(backend.state.secondary_enabled)
        self.assertEqual(backend.state.primary_weight, 100)
        self.assertEqual(backend.state.secondary_percent(), 0)

    def test_unverifiable_recovery_is_reported_as_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(
                baseline_state(20),
                fail_before={"weight_secondary"},
                fail_read_calls={2, 3},
            )
            result = self.make_coordinator(directory, backend).apply(
                30, 20, "request-unknown-recovery-0001"
            )
        self.assertEqual(result.code, "failed_recovery_unverified")
        self.assertTrue(backend.state.primary_enabled)
        self.assertFalse(backend.state.secondary_enabled)

    def test_weighted_record_readiness_is_a_hard_precondition(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(
                controller.ControlState(True, False, 100, 1, weighted=False)
            )
            result = self.make_coordinator(directory, backend).apply(
                20, 0, "request-no-weight-policy-0001"
            )
        self.assertEqual(result.code, "precondition_failed")
        self.assertEqual(backend.calls, ["read"])

    def test_failed_primary_reactivation_never_disables_the_only_working_record(self):
        class BlockedPrimary(controller.MockBackend):
            def set_enabled(self, role, enabled):
                if role == "primary" and enabled:
                    raise RuntimeError("activation denied")
                super().set_enabled(role, enabled)

        with tempfile.TemporaryDirectory() as directory:
            backend = BlockedPrimary(controller.ControlState(False, True, 100, 100))
            result = self.make_coordinator(directory, backend).apply(
                0, 100, "request-denied-primary-0001"
            )
        self.assertEqual(result.code, "failed_recovery_unverified")
        self.assertTrue(backend.state.secondary_enabled)
        self.assertNotIn("disable_secondary", backend.calls)

    def test_zero_and_one_hundred_percent_keep_primary_recovery_path(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = controller.MockBackend(baseline_state())
            coordinator = self.make_coordinator(directory, backend)
            to_all_secondary = coordinator.apply(100, 0, "request-all-secondary-0001")
            all_secondary_state = backend.state
            to_primary = coordinator.apply(0, 100, "request-restore-primary-0001")
        self.assertEqual(to_all_secondary.code, "applied")
        self.assertFalse(all_secondary_state.primary_enabled)
        self.assertTrue(all_secondary_state.secondary_enabled)
        self.assertEqual(to_primary.code, "applied")
        self.assertTrue(backend.state.primary_enabled)
        self.assertFalse(backend.state.secondary_enabled)
        self.assertEqual(backend.state.secondary_percent(), 0)


if __name__ == "__main__":
    unittest.main()
