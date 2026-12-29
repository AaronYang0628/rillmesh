"""In-memory AliDNS responses only. Never construct a credentialed client."""
import concurrent.futures
from dataclasses import asdict
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alidns_adapter as adapter
import controller
from fleet import Fleet

# Existing three-entry regressions must still run after a fourth record is registered.
BASE = Fleet([asdict(n) for n in adapter.FLEET.nodes if n.id in {"47", "115", "120"}])

def weights(b, c):
    return {"47": 100-b-c, "115": b, "120": c}


START = weights(30, 10)
MODELS = Obj(DescribeDomainRecordsRequest=Obj, UpdateDNSSLBWeightRequest=Obj,
             SetDomainRecordStatusRequest=Obj)


def body(target, expected=START, inventory=BASE):
    return json.dumps({"target": target, "expected": expected, "requestId": str(uuid.uuid4()),
                       "fleet": inventory.revision}).encode()


class FakeCloud:
    def __init__(self, initial=START, inventory=BASE):
        self.inventory = inventory
        self.rows = {n: Obj(domain_name="gateway.invalid", rr="token", line="default", type="A",
                            record_id=rid, value=ip, status="ENABLE" if initial[n] else "DISABLE",
                            weight=initial[n] or 7, locked=False, lba_status=True, ttl=600)
                     for n, (ip, rid) in inventory.records.items()}
        self.writes = []
        self.states = []
        self.reads = 0
        self.fail_before = set()
        self.lose_response = set()
        self.fail_read = set()
        self.before_read = lambda _: None

    def describe_domain_records(self, r):
        assert (r.domain_name, r.rrkey_word, r.search_mode) == ("gateway.invalid", "token", "EXACT")
        self.reads += 1
        if self.reads in self.fail_read:
            raise RuntimeError("fixture unavailable")
        self.before_read(self.reads)
        return Obj(body=Obj(total_count=len(self.rows),
                            domain_records=Obj(record=list(reversed(list(self.rows.values()))))))

    def write(self, req, attr):
        node = next(n for n, (_, rid) in self.inventory.records.items() if rid == req.record_id)
        value = getattr(req, attr)
        self.writes.append((node, attr, value))
        if len(self.writes) in self.fail_before:
            raise OSError("failed before write")
        setattr(self.rows[node], attr, value)
        self.states.append({k: r.weight if r.status.upper()=="ENABLE" else 0 for k, r in self.rows.items()})
        if len(self.writes) in self.lose_response:
            raise TimeoutError("lost response")

    def update_dnsslbweight(self, r):
        self.write(r, "weight")

    def set_domain_record_status(self, r):
        self.write(r, "status")


class TestPublishing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.ledger = controller.SqliteReplayLedger(self.directory / "ledger.sqlite3")
        self.down = set()
        self.cloud = FakeCloud()
        self.writer = self.publisher(self.cloud)

    def publisher(self, cloud):
        return adapter.Publisher(adapter.AliDNSBackend(cloud, MODELS, cloud.inventory), self.ledger,
                                 lambda n: n not in self.down, lambda: True)

    def test_change_two_weights_keep_other_node_and_check_each_step(self):
        for start, end in [(START, weights(30, 20)), (START, weights(40, 5)),
                           (START, weights(0, 10)), (START, weights(30, 0)),
                           (weights(0, 0), weights(30, 10)), (weights(0, 90), weights(99, 0)),
                           (weights(49, 50), weights(0, 0)), (START, START)]:
            with self.subTest(start=start, end=end):
                cloud = FakeCloud(start)
                self.assertEqual(self.publisher(cloud).apply(body(end, start)), (200, {"weights": end}))
                self.assertEqual(cloud.states[-1] if cloud.states else start, end)
                self.assertEqual(cloud.reads, 1 + len(cloud.writes)*2)
                self.assertFalse(any(n=="47" and attr=="status" for n, attr, _ in cloud.writes))
                for intermediate in cloud.states:
                    self.assertGreater(intermediate["47"], 0)
                    for n, value in intermediate.items():
                        self.assertLessEqual(100*value, max(start[n],end[n])*sum(intermediate.values()))
                if start == end:
                    self.assertEqual(cloud.writes, [])

    def test_reject_legacy_or_incomplete_and_extra_keys(self):
        for invalid in [30, None, {"47":70,"115":30}, {**START,"extra":0}, weights(100,0),
                        weights(-1,2), weights(True,1), weights(3.5,5), {**START,"120":11}]:
            for raw in (body(invalid), body(START,invalid)):
                self.assertEqual(self.writer.apply(raw)[0],400)
        raw = body(weights(0,0))
        for bad in [raw.replace(b'"47":', b'"47": 1, "47":', 1), raw.replace(b'"target"',b'"rr"'),
                    raw.replace(b'"requestId": "', b'"requestId": "bad-'), b'{}', b'x'*1025]:
            self.assertEqual(self.writer.apply(bad)[0],400)
        self.assertEqual(self.cloud.reads,0)

    def test_bad_or_unexpected_records_block_all_writes(self):
        for key, value in [("value","192.0.2.1"), ("record_id","wrong"), ("status","inactive"),
                           ("locked",True), ("line","telecom"), ("type","AAAA"), ("rr","token-beta"),
                           ("ttl",60), ("lba_status",False), ("weight",True), ("domain_name","other.invalid")]:
            cloud = FakeCloud()
            setattr(cloud.rows["120"],key,value)
            self.assertEqual(self.publisher(cloud).apply(body(weights(10,25)))[0],409)
            self.assertFalse(cloud.writes)
        for action in ["missing","extra","disabled47","external"]:
            cloud = FakeCloud()
            if action=="missing":
                del cloud.rows["120"]
            elif action=="extra":
                cloud.rows["other"]=cloud.rows["120"]
            elif action=="disabled47":
                cloud.rows["47"].status="DISABLE"
            else:
                cloud.before_read=lambda i: setattr(cloud.rows["115"],"weight",31) if i==2 else None
            self.assertEqual(self.publisher(cloud).apply(body(weights(30,0)))[0],409)
            self.assertFalse(cloud.writes)

    def test_health_rollback_and_gate(self):
        self.down.update(["115","120"])
        for target in [weights(31,10),weights(30,11)]:
            self.assertEqual(self.writer.apply(body(target))[1]["error"], "health_check_failed")
        self.down.add("47")
        self.assertEqual(self.writer.apply(body(weights(0,0)))[0],409)
        self.assertFalse(self.cloud.writes)
        self.down.remove("47")
        self.assertEqual(self.writer.apply(body(weights(0,0)))[0],200)
        self.assertEqual(self.cloud.states[-1],weights(0, 0))
        self.writer.gate=lambda:False
        self.assertEqual(self.writer.apply(body(START,weights(0,0)))[0],423)

    def test_lost_response_and_failed_readback(self):
        self.cloud.lose_response.update([1,2,3])
        self.assertEqual(self.writer.apply(body(weights(0,0)))[0],200)
        self.assertEqual(len(self.cloud.writes),3)
        cloud = FakeCloud()
        cloud.fail_read.add(5)
        target = weights(30,20)
        self.assertEqual(self.publisher(cloud).apply(body(target)), (200, {"weights":target}))
        self.assertEqual(len(cloud.writes),2)

    def test_partial_write_recovers_only_owned_states(self):
        self.cloud.fail_before.add(2)
        self.assertEqual(self.writer.apply(body(weights(30,20))), (502, {"error":"previous_restored"}))
        self.assertEqual(self.cloud.states[-1], START)
        conflict=FakeCloud()
        conflict.before_read=lambda i: setattr(conflict.rows["115"],"weight",19) if i==4 else None
        self.assertEqual(self.publisher(conflict).apply(body(weights(30,20)))[0],409)
        self.assertEqual(len(conflict.writes),1)
        failed=FakeCloud()
        failed.fail_before.update([2,3])
        self.assertEqual(self.publisher(failed).apply(body(weights(30,20)))[1]["error"],"recovery_unverified")

    def test_restart_replay_and_concurrent_conflict(self):
        request = body(weights(20,20))
        self.assertEqual(self.writer.apply(request)[0],200)
        self.assertEqual(self.publisher(self.cloud).apply(request)[1]["error"],"request_replayed")
        cloud=FakeCloud()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.publisher(cloud).apply, [body(weights(25,15)),body(weights(10,20))]))
        self.assertCountEqual([r[0] for r in results],[200,409])
        # Same 115 share, different 120 share must also fail compare-and-swap.
        self.assertEqual(self.writer.apply(body(weights(30,5),weights(20,10)))[0],409)

    def test_exact_owner_across_broad_or_incomplete_provider_pages(self):
        other = [Obj(rr=f"token-other-{i}", record_id=f"other-{i}") for i in range(35)]
        records = [*other, *self.cloud.rows.values()]
        pages = [records[:36], records[36:]]

        def describe(req):
            batch = pages[req.page_number - 1] if req.page_number <= len(pages) else []
            return Obj(body=Obj(total_count=38, domain_records=Obj(record=batch)))

        self.cloud.describe_domain_records = describe
        self.assertEqual(adapter.allocation(self.writer.backend.read()), START)
        self.assertEqual(self.writer.apply(body(weights(30,20)))[0],200)
        self.assertEqual({w[0] for w in self.cloud.writes},{"47","120"})
        pages[0][0] = Obj(rr="token", record_id="unknown")
        with self.assertRaises(adapter.Conflict):
            self.writer.backend.read()
        pages[0][0] = other[0]
        pages[1].pop()
        with self.assertRaises(adapter.Conflict):
            self.writer.backend.read()

    def test_permissions_and_admin_enable_file(self):
        gate = self.directory / "gate"
        check=lambda:adapter.enabled(gate,self.directory.stat().st_uid)
        self.assertFalse(check())
        gate.write_bytes(b"enabled\n")
        gate.chmod(0o444)
        self.assertTrue(check())
        gate.chmod(0o666)
        self.assertFalse(check())
        gate.unlink()
        gate.symlink_to(self.directory/"other")
        self.assertFalse(check())
        handler=Obj(peer_uid=1, path="/apply", _reply=lambda status,body:status)
        self.assertEqual(adapter.Handler.do_POST(handler),403)
        handler.peer_uid=65532
        with patch.object(adapter,"enabled",return_value=False):
            self.assertEqual(adapter.Handler.do_POST(handler),423)
        handler.headers=Obj(get_all=lambda k, default=[]: ["12","12"] if k=="Content-Length" else [])
        handler.rfile=io.BytesIO(b"")
        with patch.object(adapter,"enabled",return_value=True):
            self.assertEqual(adapter.Handler.do_POST(handler),400)

    def test_triple_preview_requires_both_node_values_and_never_applies(self):
        s={"primary":controller.PRIMARY_ADDRESS,"weighted":True,"ttl":600,"primaryOnly":False,
           "primaryPercent":60,"secondaryPercent":30,"secondaryEnabled":True,"wrqPercent":10,
           "wrqEnabled":True,"weights":START,"observedAt":1000,"error":None,
           "enabled":dict.fromkeys(START,True),"shares":START,"fleet":BASE.revision}
        p=self.directory/"status.json"
        p.write_text(json.dumps(s))
        preview=lambda v:controller.preview_response(json.dumps(
            {**v, "fleet":BASE.revision} if "target" in v else v).encode(),p,1001,BASE)
        result=preview({"expected":START,"target":weights(20,5)})
        self.assertEqual(result[0],200)
        self.assertTrue(result[1]["locked"])
        self.assertEqual(preview({"expected":weights(30,20),"target":weights(20,5)})[0],409)
        self.assertEqual(preview({"expected":30,"secondaryPercent":5})[0],409)
        self.assertEqual(preview({"expected":START,"target":weights(50,50)})[0],400)
        self.assertEqual(self.cloud.writes,[])
