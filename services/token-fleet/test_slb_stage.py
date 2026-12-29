"""Do not allow a failed private staging change to strand the other test front."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import slb_stage as stage


class Staging(unittest.TestCase):
    def setUp(self):
        self.inventory = stage.slb.load()
        self.original = {n:stage.routes(self.inventory,n,["115"]) for n in ("47","120")}
        self.live = dict(self.original)
        self.writes = []
        self.fail = None
        self.probe = self.enterContext(patch.object(stage,"verify_path"))
        self.enterContext(patch.object(stage,"staged_routes",side_effect=lambda inv,k:self.live[k]))
        self.enterContext(patch.object(stage,"change_routes",side_effect=self.write))
        self.enterContext(patch.object(stage,"remote",side_effect=lambda n,cmd:stage.encoded(self.live[n])))

    def write(self,n,config):
        self.writes.append(n)
        self.live[n] = config
        if len(self.writes)==self.fail:
            raise TimeoutError()

    def test_each_direction_is_checked_before_either_change(self):
        self.probe.side_effect = [None,TimeoutError()]
        with self.assertRaises(TimeoutError):
            stage.extend(self.inventory,"47","120")
        self.assertFalse(self.writes)

    def test_add_reciprocal_once(self):
        stage.extend(self.inventory,"47","120")
        stage.extend(self.inventory,"47","120")
        self.assertEqual(self.writes,["47","120"])
        self.assertEqual(self.live["47"]["members"],["47","115","120"])
        self.assertEqual(self.live["120"]["members"],["120","115","47"])

    def test_second_failure_restores_each_side(self):
        self.fail = 2
        with self.assertRaises(TimeoutError):
            stage.extend(self.inventory,"47","120")
        self.assertEqual(self.live,self.original)
        self.assertEqual(self.writes,["47","120","120","47"])
