"""Strict objective and structured admission regression tests; synthetic only."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json
from python_tools import wufi_legacy_objectives as O
from python_tools import wufi_evaluation as N
from python_tools import wufi_ranked_optimizer as R
from python_tools import wufi_project_serializer as S

class ObjectiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.d=Path(self.temp.name)
        self.p=self.d/"result.asc"
        self.t=("2026-01-01T00:00:00","2026-01-01T01:00:00","2026-01-01T02:00:00")
        self.c=O.ExportContract(self.t,4,(1,),(2,),(3,),4)
        self.raw="\n".join(f"{t} 20 60 {w} {w/10}" for t,w in zip(self.t,(10,14,8)))+"\n"
        self.p.write_text(self.raw,encoding="ascii")
    def test_summary_includes_IC_and_signed_accumulation(self):
        q=O.water_summary(self.p,self.c)
        self.assertAlmostEqual(q["Layer 1 mean water content"],32/3)
        self.assertEqual(q["Layer 1 maximum water content"],14)
        self.assertEqual(q["Layer 1 initial water content"],10)
        self.assertEqual(q["Layer 1 final water content"],8)
        self.assertEqual(q["Layer 1 water accumulation"],-2)
        self.assertAlmostEqual(q["Total construction water accumulation"],-.2)
    def test_invalid_export_axes_width_and_values(self):
        cases=[self.raw.replace(self.t[1],self.t[0]),self.raw.replace(self.t[1],"bad-date"),
               "\n".join(self.raw.splitlines()[:2])+"\n",self.raw+self.raw.splitlines()[0]+"\n",
               self.raw.replace("20 60","20",1),self.raw.replace("20 60","nan 60",1),
               self.raw.replace("20 60","20 invalid",1)]
        for raw in cases:
            with self.subTest(raw=raw):
                self.p.write_text(raw,encoding="ascii")
                with self.assertRaises((ValueError,N.EvaluationFailure)):O.water_summary(self.p,self.c)
    def test_registry_overlap(self):
        with self.assertRaises(N.EvaluationFailure):O.water_summary(self.p,replace(self.c,total_water_column=3))
    def test_lexicographic_order(self):
        q=O.water_summary(self.p,self.c)
        c=O.RankContract(.2,(O.LayerLimit(1,14,1),))
        self.assertEqual(O.rank_design(q,.2,.025,c),(0,.025,.2))
        self.assertLess(O.rank_design(q,.2,.025,c),O.rank_design(q,.19,.026,c))
        self.assertLess(O.rank_design(q,.2,.025,c),O.rank_design(q,.21,.01,c))
        self.assertEqual(O.rank_design(q,.4,.01,c),(1,1.,.01))
        with self.assertRaises(N.EvaluationFailure):O.rank_design(q,.2,.025,replace(c,limits=(O.LayerLimit(1,0,1),)))
    def test_rank_contract_anchor(self):
        p=self.d/"contract.json"
        p.write_text("{}")
        with self.assertRaises(N.EvaluationFailure):R.load_rank_contract(p,"0"*64)
    def test_sweep_stops_no_failed_rank(self):
        with patch.object(R,"evaluate_ranked_case",side_effect=N.EvaluationFailure("NATIVE_EXIT_ERROR","synthetic")) as m:
            with self.assertRaises(N.EvaluationFailure):list(R.evaluate_ranked_sweep([1,2],lambda x:None,"unused"))
            self.assertEqual(m.call_count,1)
    def test_structured_json_validation(self):
        # Exercise only the report normalization boundary; native checks have their own integration tests.
        with patch.object(N,"_evaluate_admitted",side_effect=lambda result,fn:fn(self.p)):
            self.assertEqual(N.report_admitted(None,lambda p:{"rank":[0,.025,.2]}),{"rank":[0,.025,.2]})
            for bad in ({},[],{"rank":[0,float("nan"),1]},{"value":float("inf")}):
                with self.assertRaises((ValueError,N.EvaluationFailure)):N.report_admitted(None,lambda p:bad)
if __name__=="__main__":unittest.main()
