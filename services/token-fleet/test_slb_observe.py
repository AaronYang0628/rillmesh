"""No networking; verify the monitoring projection with synthetic counters."""
from collections import deque
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from slb_observe import project


class Observation(unittest.TestCase):
    cfg = {"fleet":"f"*64, "local":"115", "members":["115","120"]}

    def sample(self, count, generation="a"):
        lines = ["slb_waiting 1", "slb_queued_total 4", "slb_rejected_total 0"]
        for node in self.cfg["members"]:
            for name, value in [("ready",1), ("inflight",2), ("requests_total",count if node=="120" else 2),
                                ("diverted_total",0), ("backend_503_total",1), ("transport_failures_total",0)]:
                lines.append(f'slb_{name}{{node="{node}"}} {value}')
        return ["direct",generation*32,self.cfg["fleet"],90000,{"115":1,"120":1},"\n".join(lines)]

    def test_only_contiguous_same_process_counts(self):
        history=deque()
        for i in range(40):
            result=project(history,self.cfg,self.sample(100+i),100000+10000*i)
        self.assertEqual(result["windows"]["5"]["nodes"]["120"]["requests"],30)
        self.assertEqual(result["windows"]["20"]["nodes"]["120"]["requests"],39)
        self.assertNotIn("a"*32,str(result))
        for t,row in [(500000,self.sample(150,"b")), (510000,self.sample(1,"b")), (555000,self.sample(30,"b"))]:
            self.assertEqual(project(history,self.cfg,row,t)["windows"],{})

    def test_identity_and_partial_rows_fail_closed(self):
        for index,bad in [(2,"b"*64),(4,{"115":1}), (5,"slb_waiting 1"),(5,self.sample(1)[5]+"\nslb_waiting 1")]:
            row=self.sample(1)
            row[index]=bad
            with self.assertRaises((KeyError,ValueError)):
                project(deque(),self.cfg,row,100000)
