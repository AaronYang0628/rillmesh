from __future__ import annotations

import json
import concurrent.futures
import pathlib
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import alidns_adapter as adapter
import controller


UUID1 = "9b4430a8-10f7-4db0-96d5-42018c6d42aa"
UUID2 = "b411cb90-06c5-49a6-b9dd-140e2f9bb7bb"


class Request:
    def __init__(self, **values):
        self.__dict__.update(values)


MODELS = types.SimpleNamespace(
    DescribeDomainRecordsRequest=Request,
    SetDomainRecordStatusRequest=Request,
    UpdateDNSSLBWeightRequest=Request,
)


def record(
    record_id: str,
    value: str,
    *,
    status: str,
    weight: int,
    ttl: int = 600,
    rr: str = "token",
    record_type: str = "A",
    line: str = "default",
    lba_status: bool = True,
    locked: bool = False,
):
    return types.SimpleNamespace(
        record_id=record_id,
        domain_name="72602.space",
        rr=rr,
        type=record_type,
        line=line,
        value=value,
        ttl=ttl,
        status=status,
        weight=weight,
        lba_status=lba_status,
        locked=locked,
    )


class FakeAliDNS:
    def __init__(
        self,
        *,
        secondary_enabled: bool = False,
        primary_weight: int = 100,
        secondary_weight: int = 10,
        weighted: bool = True,
        fail_after: set[str] | None = None,
        records: list[object] | None = None,
    ):
        self.records = records or [
            record(
                adapter.PRIMARY_RECORD_ID,
                "47.110.67.161",
                status="Enable",
                weight=primary_weight,
            ),
            record(
                adapter.SECONDARY_RECORD_ID,
                "115.29.224.174",
                status="Enable" if secondary_enabled else "Disable",
                weight=secondary_weight,
            ),
        ]
        self.weighted = weighted
        self.fail_after = set(fail_after or ())
        self.calls: list[tuple[str, str | None, object | None]] = []
        self.allocation_history: list[float] = []

    def _remember_allocation(self):
        primary = next(r for r in self.records if r.value == "47.110.67.161")
        secondary = next(r for r in self.records if r.value == "115.29.224.174")
        if secondary.status != "Enable":
            self.allocation_history.append(0.0)
        else:
            self.allocation_history.append(
                100 * secondary.weight / (primary.weight + secondary.weight)
            )

    def describe_domain_records(self, request):
        self.calls.append(("read_records", request.rrkey_word, None))
        records = [r for r in self.records if request.rrkey_word == r.rr]
        if not self.weighted:
            for r in records:
                r.lba_status = False
        return types.SimpleNamespace(
            body=types.SimpleNamespace(
                total_count=len(records),
                domain_records=types.SimpleNamespace(record=records),
            )
        )

    def set_domain_record_status(self, request):
        self.calls.append(("set_status", request.record_id, request.status))
        target = next(item for item in self.records if item.record_id == request.record_id)
        target.status = request.status
        self._remember_allocation()
        if "set_status" in self.fail_after:
            self.fail_after.remove("set_status")
            raise RuntimeError("simulated lost response")
        return types.SimpleNamespace(
            body=types.SimpleNamespace(record_id=request.record_id, status=request.status)
        )

    def update_dnsslbweight(self, request):
        self.calls.append(("set_weight", request.record_id, request.weight))
        target = next(item for item in self.records if item.record_id == request.record_id)
        target.weight = request.weight
        self._remember_allocation()
        if "set_weight" in self.fail_after:
            self.fail_after.remove("set_weight")
            raise RuntimeError("simulated lost response")
        return types.SimpleNamespace(
            body=types.SimpleNamespace(record_id=request.record_id, weight=request.weight)
        )

    def mutation_calls(self):
        return [
            name for name, _identity, _value in self.calls
            if name in {"set_status", "set_weight"}
        ]


class GateAndCoordinator:
    def __init__(self, directory: str, backend: FakeAliDNS):
        self.gate_path = pathlib.Path(directory) / "rollout-enabled"
        self.gate_path.write_bytes(b"enabled\n")
        self.gate_path.chmod(0o444)
        self.gate = adapter.AdministratorEnableFile(
            self.gate_path, root_uid=pathlib.Path(directory).stat().st_uid
        )
        self.backend = adapter.AliDNSBackend(
            backend, models=MODELS, primary_health=lambda: True, secondary_health=lambda: True
        )
        ledger = controller.SqliteReplayLedger(pathlib.Path(directory) / "replay.sqlite3")
        self.coordinator = adapter.MonotonicAdjustmentCoordinator(self.backend, ledger)
        self.application = adapter.RolloutApplication(self.gate, self.coordinator)

    @staticmethod
    def headers(body: bytes) -> dict[str, list[str]]:
        return {
            "content-type": ["application/json"],
            "content-length": [str(len(body))],
        }

    def apply(self, expected: int, target: int, request_id: str):
        body = json.dumps(
            {
                "expected": expected,
                "secondaryPercent": target,
                "requestId": request_id,
            },
            separators=(",", ":"),
        ).encode()
        return self.application.dispatch(
            "POST", "/apply", 65532, self.headers(body), body
        )


class AdapterProtocolTests(unittest.TestCase):
    def test_missing_enable_file_is_locked_and_status_has_exact_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "missing"
            gate = adapter.AdministratorEnableFile(path, root_uid=pathlib.Path(directory).stat().st_uid)
            app = adapter.RolloutApplication(gate, object())
            self.assertEqual(
                app.dispatch("GET", "/status", 65532),
                (200, {"enabled": False}),
            )
            body = json.dumps(
                {"expected": 0, "secondaryPercent": 10, "requestId": UUID1}
            ).encode()
            self.assertEqual(
                app.dispatch(
                    "POST",
                    "/apply",
                    65532,
                    GateAndCoordinator.headers(body),
                    body,
                ),
                (423, {"error": "disabled"}),
            )

    def test_only_uid_65532_can_read_status_or_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "enabled"
            path.write_bytes(b"enabled\n")
            path.chmod(0o444)
            gate = adapter.AdministratorEnableFile(
                path, root_uid=pathlib.Path(directory).stat().st_uid
            )
            app = adapter.RolloutApplication(gate, object())
            self.assertEqual(
                app.dispatch("GET", "/status", 1000),
                (403, {"error": "forbidden"}),
            )

    def test_apply_accepts_any_integer_percentage_from_zero_through_99(self):
        for expected, target, request_id in ((0, 10, UUID1), (10, 99, UUID2), (99, 0, UUID1)):
            valid = json.dumps(
                {
                    "expected": expected,
                    "secondaryPercent": target,
                    "requestId": request_id,
                }
            ).encode()
            self.assertEqual(
                adapter._parse_apply_body(valid), (expected, target, request_id)
            )
        for value in (
            {"expected": 100, "secondaryPercent": 0, "requestId": UUID1},
            {"expected": 10, "secondaryPercent": 100, "requestId": UUID1},
            {"expected": 10, "secondaryPercent": 0, "requestId": "not-a-uuid"},
            {"expected": True, "secondaryPercent": 10, "requestId": UUID1},
            {
                "expected": 0,
                "secondaryPercent": 10,
                "requestId": UUID1,
                "domain": "other.example",
            },
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                adapter._parse_apply_body(json.dumps(value).encode())

    def test_duplicate_json_keys_and_non_json_content_type_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS()
            setup = GateAndCoordinator(directory, fake)
            body = (
                b'{"expected":0,"expected":10,"secondaryPercent":10,'
                b'"requestId":"' + UUID1.encode() + b'"}'
            )
            self.assertEqual(
                setup.application.dispatch(
                    "POST",
                    "/apply",
                    65532,
                    {"content-type": ["text/plain"], "content-length": [str(len(body))]},
                    body,
                ),
                (400, {"error": "invalid_request"}),
            )
            self.assertEqual(
                setup.application.dispatch(
                    "POST",
                    "/apply",
                    65532,
                    {"content-type": ["application/json"], "content-length": [str(len(body))]},
                    body,
                ),
                (400, {"error": "invalid_request"}),
            )
            self.assertEqual(fake.mutation_calls(), [])


class SimulatedAliDNSWrites(unittest.TestCase):
    def test_initial_rollout_changes_only_the_two_preprovisioned_records(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS()
            setup = GateAndCoordinator(directory, fake)
            status, payload = setup.apply(0, 10, UUID1)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"secondaryPercent": 10, "primaryPercent": 90})
        self.assertEqual(
            fake.mutation_calls(),
            ["set_weight", "set_status"],
        )
        self.assertEqual(fake.records[0].status, "Enable")
        self.assertEqual(fake.records[0].weight, 90)
        self.assertEqual(fake.records[1].status, "Enable")
        self.assertEqual(fake.records[1].weight, 10)
        self.assertTrue(fake.weighted)

    def test_rollback_works_without_a_candidate_health_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(secondary_enabled=True, primary_weight=90)
            setup = GateAndCoordinator(directory, fake)
            setup.backend.secondary_health = lambda: False
            status, payload = setup.apply(10, 0, UUID1)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"secondaryPercent": 0, "primaryPercent": 100})
        self.assertEqual(fake.records[0].status, "Enable")
        self.assertEqual(fake.records[0].weight, 100)
        self.assertEqual(fake.records[1].status, "Disable")

    def test_unhealthy_candidate_blocks_increases_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(secondary_enabled=True, primary_weight=90)
            setup = GateAndCoordinator(directory, fake)
            setup.backend.secondary_health = lambda: False
            self.assertEqual(setup.apply(10, 20, UUID1)[0], 409)
            self.assertEqual(fake.mutation_calls(), [])

    def test_primary_health_is_required_before_any_dns_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(secondary_enabled=True, primary_weight=90)
            gate_path = pathlib.Path(directory) / "enabled"
            gate_path.write_bytes(b"enabled\n")
            gate_path.chmod(0o444)
            backend = adapter.AliDNSBackend(
                fake, models=MODELS, primary_health=lambda: False
            )
            coordinator = controller.AdjustmentCoordinator(
                backend,
                controller.SqliteReplayLedger(pathlib.Path(directory) / "replay.sqlite3"),
            )
            app = adapter.RolloutApplication(
                adapter.AdministratorEnableFile(
                    gate_path, root_uid=pathlib.Path(directory).stat().st_uid
                ),
                coordinator,
            )
            body = json.dumps(
                {"expected": 10, "secondaryPercent": 0, "requestId": UUID1}
            ).encode()
            status, payload = app.dispatch(
                "POST",
                "/apply",
                65532,
                GateAndCoordinator.headers(body),
                body,
            )
        self.assertEqual(status, 409)
        self.assertEqual(payload, {"error": "precondition_failed"})
        self.assertEqual(fake.mutation_calls(), [])

    def test_wrong_ttl_or_weighting_off_is_a_hard_precondition(self):
        bad_records = [
            record(
                adapter.PRIMARY_RECORD_ID,
                "47.110.67.161",
                status="Enable",
                weight=100,
                ttl=601,
            ),
            record(
                adapter.SECONDARY_RECORD_ID,
                "115.29.224.174",
                status="Disable",
                weight=10,
            ),
        ]
        polling_records = [
            record(
                adapter.PRIMARY_RECORD_ID,
                "47.110.67.161",
                status="Enable",
                weight=100,
                lba_status=False,
            ),
            record(
                adapter.SECONDARY_RECORD_ID,
                "115.29.224.174",
                status="Disable",
                weight=10,
                lba_status=False,
            ),
        ]
        conflicting_records = [
            record(
                adapter.PRIMARY_RECORD_ID,
                "47.110.67.161",
                status="Enable",
                weight=100,
            ),
            record(
                adapter.SECONDARY_RECORD_ID,
                "115.29.224.174",
                status="Disable",
                weight=10,
            ),
            record(
                "unrelated-id",
                "115.29.224.174",
                status="Disable",
                weight=10,
                line="cn",
            ),
        ]
        wrong_id_records = [
            record(
                "not-the-primary-record",
                "47.110.67.161",
                status="Enable",
                weight=100,
            ),
            record(
                adapter.SECONDARY_RECORD_ID,
                "115.29.224.174",
                status="Disable",
                weight=10,
            ),
        ]
        for fake in (
            FakeAliDNS(records=bad_records),
            FakeAliDNS(weighted=False),
            FakeAliDNS(records=polling_records),
            FakeAliDNS(records=conflicting_records),
            FakeAliDNS(records=wrong_id_records),
        ):
            with self.subTest(fake=fake):
                with tempfile.TemporaryDirectory() as directory:
                    setup = GateAndCoordinator(directory, fake)
                    status, payload = setup.apply(0, 10, UUID1)
                self.assertEqual(status, 409)
                self.assertEqual(payload, {"error": "precondition_failed"})
                self.assertEqual(fake.mutation_calls(), [])

    def test_sdk_response_loss_is_resolved_by_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(fail_after={"set_status"})
            setup = GateAndCoordinator(directory, fake)
            status, payload = setup.apply(0, 10, UUID1)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"secondaryPercent": 10, "primaryPercent": 90})
        self.assertEqual(fake.records[1].status, "Enable")

    def test_positive_share_changes_are_monotonic_and_stay_within_endpoints(self):
        for current, target, primary_weight, secondary_weight in (
            (0, 99, 100, 10),
            (10, 20, 90, 10),
            (20, 10, 80, 20),
            (10, 99, 90, 10),
            (99, 1, 1, 99),
        ):
            with self.subTest(current=current, target=target):
                with tempfile.TemporaryDirectory() as directory:
                    fake = FakeAliDNS(
                        secondary_enabled=current > 0,
                        primary_weight=primary_weight,
                        secondary_weight=secondary_weight,
                    )
                    setup = GateAndCoordinator(directory, fake)
                    status, payload = setup.apply(current, target, UUID1)
                self.assertEqual(status, 200)
                self.assertEqual(
                    payload,
                    {
                        "secondaryPercent": target,
                        "primaryPercent": 100 - target,
                    },
                )
                observed = [float(current), *fake.allocation_history]
                if target > current:
                    self.assertEqual(observed, sorted(observed))
                else:
                    self.assertEqual(observed, sorted(observed, reverse=True))
                self.assertTrue(all(min(current, target) <= x <= max(current, target) for x in observed))

    def test_noop_at_current_share_returns_success_without_dns_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(
                secondary_enabled=True,
                primary_weight=80,
                secondary_weight=20,
            )
            setup = GateAndCoordinator(directory, fake)
            status, payload = setup.apply(20, 20, UUID1)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"secondaryPercent": 20, "primaryPercent": 80})
        self.assertEqual(fake.mutation_calls(), [])

    def test_partial_positive_weight_write_recovers_primary_only(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(
                secondary_enabled=True,
                primary_weight=90,
                secondary_weight=10,
                fail_after={"set_weight"},
            )
            setup = GateAndCoordinator(directory, fake)
            status, payload = setup.apply(10, 20, UUID1)
        self.assertEqual(status, 502)
        self.assertEqual(payload, {"error": "primary_restored"})
        self.assertEqual(fake.records[0].status, "Enable")
        self.assertEqual(fake.records[0].weight, 100)
        self.assertEqual(fake.records[1].status, "Disable")

    def test_each_write_rechecks_the_live_cas_state_before_mutating(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS()
            setup = GateAndCoordinator(directory, fake)
            state = setup.backend.read_state()
            fake.records[0].weight = 80
            with self.assertRaises(adapter.AdapterFailure):
                setup.backend.write_allocation(10, state)
        self.assertEqual(fake.mutation_calls(), [])

    def test_concurrent_changes_use_live_cas_and_serialize(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(
                secondary_enabled=True,
                primary_weight=90,
                secondary_weight=10,
            )
            setup = GateAndCoordinator(directory, fake)
            requests = ((10, 20, UUID1), (10, 30, UUID2))
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda item: setup.apply(*item), requests))
        self.assertCountEqual([status for status, _payload in results], [200, 409])
        self.assertIn(fake.records[1].weight, {20, 30})
        self.assertEqual(fake.records[0].weight + fake.records[1].weight, 100)

    def test_disable_response_loss_finishes_primary_weight_restore_before_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS(
                secondary_enabled=True,
                primary_weight=90,
                fail_after={"set_status"},
            )
            setup = GateAndCoordinator(directory, fake)
            status, payload = setup.apply(10, 0, UUID1)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"secondaryPercent": 0, "primaryPercent": 100})
        self.assertEqual(fake.records[0].weight, 100)
        self.assertEqual(fake.records[1].status, "Disable")

    def test_replay_and_cas_conflict_never_repeat_a_write(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS()
            setup = GateAndCoordinator(directory, fake)
            first = setup.apply(0, 10, UUID1)
            call_count = len(fake.mutation_calls())
            replay = setup.apply(0, 10, UUID1)
            conflict = setup.apply(0, 10, UUID2)
        self.assertEqual(first[0], 200)
        self.assertEqual(replay, (409, {"error": "request_replayed"}))
        self.assertEqual(conflict, (409, {"error": "state_changed"}))
        self.assertEqual(len(fake.mutation_calls()), call_count)

    def test_preflight_scopes_and_never_calls_create_or_weight_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAliDNS()
            setup = GateAndCoordinator(directory, fake)
            status, _payload = setup.apply(0, 10, UUID1)
        self.assertEqual(status, 200)
        called = {name for name, _identity, _value in fake.calls}
        self.assertEqual(
            called,
            {"read_records", "set_weight", "set_status"},
        )


if __name__ == "__main__":
    unittest.main()
