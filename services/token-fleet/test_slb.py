"""Synthetic local inputs only. No cloud SDK, subprocess or network."""
import json
import io
import os
import fcntl
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slb
from slb_stream import enabled_nodes, narrow, project_dispatch, receive


class SLBProjection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.inventory = slb.load()
        self.now = 1800000000000
        self.policy = {"fleet": self.inventory.revision,
                       "weights": {n.id: 0 for n in slb.members(self.inventory)}}
        self.policy["weights"].update({"115": 4, "120": 5})
        self.sample = {"at": self.now, "history": [{"at": self.now, "tx": 2.85, "limit": 24, "active": 8}],
                       "totals": {"originLimit": 24, "originActive": 9}, "other": "omit"}
        slb.publish(self.directory / "secondary-load.json", self.sample)

    def result(self):
        return slb.project(self.inventory, self.policy, self.directory, self.now)

    def test_static_membership_and_independent_weights(self):
        routes = slb.routes(self.inventory, "115")
        self.assertNotIn("47", routes["members"])
        self.assertEqual(routes["local"], "115")
        state = self.result()
        self.assertEqual(set(routes["members"]), set(state["nodes"]))
        self.assertEqual(state["nodes"]["115"], {"at": self.now, "limit": 24, "active": 9,
                                                 "txKbps": 2850, "budgetKbps": 3000, "weight": 4})
        self.assertEqual(state["nodes"]["120"]["at"], 0)
        self.assertNotIn("omit", json.dumps(state))
        self.assertNotIn(self.inventory.records["115"][1], json.dumps([routes, state]))
        with self.assertRaises(ValueError):
            slb.routes(self.inventory, "47")
        self.policy["weights"]["115"] = 0
        self.assertEqual(self.result()["nodes"]["115"]["weight"], 0)

    def test_invalid_one_node_never_fills_from_another(self):
        for bad in [{"at": self.now - 36000}, {"history": []}, {"totals": {"originActive": None, "originLimit": 24}},
                    {"totals": {"originActive": 8, "originLimit": 12}}, {"at": self.now + 10000}]:
            slb.publish(self.directory / "wrq-load.json", {**self.sample, **bad})
            state = self.result()
            self.assertEqual(state["nodes"]["120"]["limit"], 0)
            self.assertEqual(state["nodes"]["115"]["limit"], 24)

    def test_invalid_pool_never_partially_applied(self):
        for bad in [{"fleet": "0" * 64}, {"weights": {"115": 4}},
                    {"weights": {**self.policy["weights"], "47": 1}},
                    {"weights": {**self.policy["weights"], "120": True}}, {"address": "example.invalid"}]:
            with self.assertRaises(ValueError):
                slb.project(self.inventory, {**self.policy, **bad}, self.directory, self.now)

    def test_private_network_is_complete_and_distinct(self):
        net = {key: f"10.2.0.{index}" for index, key in enumerate(self.policy["weights"], 1)}
        net["120"] = "172.20.0.1"
        self.assertEqual(slb.routes(self.inventory, "115", network=net)["network"], net)
        for missing in net:
            with self.assertRaises(ValueError):
                slb.routes(self.inventory, "115", network={k: v for k, v in net.items() if k != missing})
        for bad in [{}, {**net, "120": "192.0.2.152"}, {**net, "115": net["120"]}, {**net, "47": "10.1.2.3"}]:
            with self.assertRaises(ValueError):
                slb.routes(self.inventory, "115", network=bad)
        slb.publish(self.directory / "p47-load.json", self.sample)
        opt = {**self.policy, "weights": {**self.policy["weights"], "47": 1}}
        self.assertEqual(slb.project(self.inventory, opt, self.directory, self.now, True)["nodes"]["47"]["limit"], 24)

    def test_telemetry_stream_preserves_last_good_file_on_replay_and_injection(self):
        target = self.directory / "state.json"
        routes = slb.routes(self.inventory, "120")
        good = self.result()
        def push(data):
            receive(io.BytesIO(data), routes, target, lambda: self.now)
        raw = json.dumps(good).encode() + b"\n"
        push(raw)
        for bad in (raw, raw[:-1], b"x"*8193, raw.replace(b'"nodes"', b'"nodes":{},"nodes"'),
                    json.dumps({**good, "at": self.now + 4000}).encode() + b"\n",
                    json.dumps({**good, "at": self.now + 1, "destination": "other"}).encode() + b"\n"):
            with self.assertRaises(ValueError):
                push(bad)
            self.assertEqual(target.read_bytes(), raw)

    def test_stalled_writer_releases_lock_without_replacing_state(self):
        target = self.directory / "state.json"
        routes = slb.routes(self.inventory, "120")
        raw = json.dumps(self.result()).encode() + b"\n"
        push = lambda stream: receive(stream, routes, target, lambda: self.now, timeout=0.1)
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb") as out:
            out.write(raw + b"{")
            out.flush()
            with self.assertRaises(TimeoutError):
                push(stream)
        self.assertEqual(target.read_bytes(), raw)
        with (self.directory/"receiver.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                push(io.BytesIO(raw))
        with self.assertRaises(ValueError):
            push(io.BytesIO(raw))
        self.now += 1
        push(io.BytesIO(json.dumps(self.result()).encode() + b"\n"))
        self.assertEqual(json.loads(target.read_bytes())["at"], self.now)

    def test_invalid_snapshot_withdraws_all_then_recovers(self):
        weights = {k: 0 for k in self.inventory.ids}
        weights["47"] = 100
        ok = dict(fleet=self.inventory.revision, error=None, observedAt=self.now, ttl=600,
                  weighted=True, weights=weights, shares=weights, enabled={k:v>0 for k,v in weights.items()})
        path = self.directory / "status.json"
        for bad in ({"error":"offline"}, None, {**ok, "observedAt":self.now-360001}, {**ok,"fleet":"bad"}):
            slb.publish(path, bad)
            self.assertFalse(enabled_nodes(self.inventory, self.directory, self.now))
        slb.publish(path, ok)
        self.assertEqual(enabled_nodes(self.inventory, self.directory, self.now), {"47"})

    def test_expired_dns_is_local_only_without_reviving_drains_or_missing_telemetry(self):
        weights = dict.fromkeys(self.inventory.ids, 20)
        weights.update({"47": 40, "e04": 0})
        snap = dict(fleet=self.inventory.revision, error=None, observedAt=self.now-360001, ttl=600,
                    weighted=True, weights=weights, shares=weights, enabled={k:v>0 for k,v in weights.items()})
        policy = dict(fleet=self.inventory.revision, weights=dict.fromkeys(self.inventory.ids, 1))
        path = self.directory / "status.json"
        slb.publish(path, snap)

        def allowed(front):
            mode, state = project_dispatch(self.inventory, policy, self.directory, self.now, front)
            return mode, {k for k,v in state["nodes"].items() if v["weight"] and v["at"]}

        for n in ("p47", "e04", "e05"):
            slb.publish(self.directory / (n+"-load.json"), self.sample)
        self.assertEqual(allowed("115"), ("local", {"115"}))
        self.assertEqual(allowed("47"), ("local", {"47"}))
        self.assertEqual(allowed("120"), ("local", set()))
        self.assertEqual(allowed("e04"), ("local", set()))
        policy["weights"]["115"] = 0
        self.assertEqual(allowed("115"), ("local", set()))
        for bad in ({"error":"state_ambiguous"}, {"fleet":"other"}, {"enabled":None},
                    {"observedAt":self.now+9000}, {"enabled":{**snap["enabled"],"115":1}}):
            slb.publish(path, {**snap, **bad})
            self.assertEqual(allowed("47"), ("withdrawn", set()))
        slb.publish(path, {**snap, "observedAt": self.now})
        self.assertEqual(allowed("115"), ("pool", {"47", "e05"}))

    def test_direct_peers_are_not_transitive(self):
        state = self.result()
        routes = dict(fleet=self.inventory.revision, local="120", members=["120","115"],
                      network={"115": "10.8.1.1", "120": "10.8.2.1"})
        state["nodes"]["e99"] = self.sample
        subset = narrow(state, routes, "120")
        self.assertEqual(list(subset["nodes"]), ["120","115"])
        for change in ({"fleet":"0"*64}, {"local":"115"}, {"members":["115","115"]},
                       {"network":{"115":"10.8.1.1"}}, {"members":["120","e88"]}):
            with self.assertRaises(ValueError):
                narrow(state, {**routes,**change}, "120")
