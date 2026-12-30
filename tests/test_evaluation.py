"""Regression checks for the evaluator, independent of models and network."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.evaluation.cases import CASES
from app.evaluation.scoring import (
    describe_retrieval,
    same_answer,
    score_answers,
    score_retrieval,
)
from app.scripts.evaluate import SEED, read_predictions, reference


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gold = reference()
        cls.by_id = {c.id: c for c in CASES}

    def test_groups_ignore_order_only(self):
        case = self.by_id["G01"]
        gold = self.gold[case.id]
        self.assertTrue(
            same_answer(
                case, gold, [{"name": label, "total": v} for label, v in reversed(gold)]
            )
        )
        self.assertFalse(same_answer(case, gold, gold + [gold[0]]))
        self.assertFalse(same_answer(case, gold, gold[:-1]))
        self.assertFalse(same_answer(case, gold, [(*x, 0) for x in gold]))

    def test_rounding_and_zero(self):
        avg = self.by_id["T02"]
        self.assertTrue(same_answer(avg, self.gold[avg.id], [["1986.625"]]))
        self.assertFalse(same_answer(avg, self.gold[avg.id], [["1986.62"]]))
        zero = self.by_id["H01"]
        for predicted in ([], [[None]], [[False]], [["NaN"]], [[0.001]], [[0, 0]]):
            self.assertFalse(same_answer(zero, [(0,)], predicted))
        self.assertTrue(same_answer(zero, [(0,)], [[0]]))

    def test_execution_is_not_correctness(self):
        # H04's SQL is executable even if the denominator is unique buyers.
        wrong_sql = """SELECT ROUND(SUM(order_amount)/COUNT(DISTINCT customer_id),2)
            FROM fact_order JOIN dim_region USING(region_id)
            WHERE region_name='华东' AND date_id BETWEEN 20250301 AND 20250331"""
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(SEED.read_text("utf8"))
            wrong = db.execute(wrong_sql).fetchall()
        self.assertEqual(wrong, [(3376.38,)])
        self.assertEqual(self.gold["H04"], [(1588.88,)])
        predicted = {
            "H04": {"rows": wrong},
            "H01": {"rows": [[0]]},
            "M01": {"error": "timeout"},
        }
        subset = [self.by_id[k] for k in ("H04", "H01", "M01", "M02")]
        report = score_answers(subset, self.gold, predicted)
        self.assertEqual(report["execution_rate"], 0.5)
        self.assertEqual(report["result_match_rate"], 0.25)
        self.assertEqual(report["failures"], 2)

    def test_duplicates_and_unknown_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "predictions.jsonl"
            file.write_text(
                (json.dumps({"id": "M01", "rows": [[0]]}) + "\n") * 2, encoding="utf8"
            )
            with self.assertRaises(ValueError):
                read_predictions(file)
        with self.assertRaises(ValueError):
            score_answers(CASES, self.gold, {"unknown": {"rows": []}})

    def test_missing_join_key_and_value(self):
        c = self.by_id["F01"]
        full = set(c.columns)
        partial = full - {"dim_region.region_id"}
        first = describe_retrieval(c, partial, full, set(), {c.metric})
        self.assertEqual(first["fields_only"]["missing"], ["dim_region.region_id"])
        second = self.by_id["M03"]
        other = describe_retrieval(second, second.columns, second.columns, set(), set())
        result = score_retrieval([first, other])
        self.assertEqual(result["fields_only"]["all_fields_found"], 1)
        self.assertEqual(result["three_routes"]["all_fields_found"], 2)
        self.assertEqual(result["all_values_found"], {"hit": 0, "applicable": 1})
        self.assertEqual(result["metric_found"], {"hit": 1, "applicable": 1})

    def test_reference_is_scored_separately(self):
        perfect = {k: {"rows": rows} for k, rows in self.gold.items()}
        self.assertEqual(score_answers(CASES, self.gold, perfect)["matched"], 30)
        self.assertEqual(score_answers(CASES, self.gold, {})["matched"], 0)
