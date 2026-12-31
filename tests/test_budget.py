"""Pure replay and selection tests. No loaded model, database or network required."""

import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.evaluation.budget import (
    ARMS,
    BUDGETS,
    paired_selection,
    ranked_pool,
    score_budgets,
    select,
)
from app.evaluation.cases import CASES
from app.scripts.evaluate_budget import REFERENCE, ScoreRecorder


class BudgetTests(unittest.TestCase):
    def test_max_score_not_number_or_order_of_hits(self):
        a, b, key = "fact_order.a", "fact_order.b", "fact_order.id"
        scores = [{a: 0.8, b: 0.7}, {b: 0.8000001}, {b: 0.65}]
        ranked = ranked_pool({key, a, b}, scores)
        self.assertEqual(list(ranked), [a, b, key])
        self.assertEqual(ranked, ranked_pool({key, b, a}, reversed(scores)))
        self.assertIsNone(ranked[key])
        self.assertEqual(select(dict(reversed(ranked.items())), 1), {a})
        with self.assertRaises(ValueError):
            ranked_pool({a}, scores)

    def test_join_requires_both_keys_in_pool_and_charges_them_once(self):
        dim, other = "dim_region.province", "dim_region.region_name"
        pk, fk = "dim_region.region_id", "fact_order.region_id"
        pool = {dim: 0.95, other: 0.8, pk: None, fk: None}
        self.assertEqual(select(pool, 3), {dim, pk, fk})
        self.assertEqual(select(pool, 4), set(pool))
        self.assertNotIn(dim, select(pool, 2))
        self.assertEqual(select({dim: 0.95, pk: None}, 4), set())
        self.assertEqual(select(pool, 0), set())
        with self.assertRaises(ValueError):
            select(pool, -1)

    def test_match_actual_count_when_short_or_empty(self):
        left = {"fact_order.a": 0.7}
        right = {**left, "fact_order.b": 0.9}
        arms = {"fields_only": left, "three_routes": right}
        self.assertEqual(paired_selection(arms, 6), (set(left), {"fact_order.b"}))
        arms["fields_only"] = {}
        self.assertEqual(paired_selection(arms, 6), (set(), set()))

    def test_selection_is_independent_of_labels_and_records_losses(self):
        a, b = "fact_order.a", "fact_order.b"
        case = replace(CASES[0], columns=(a,))
        arms = {"fields_only": {a: 0.7}, "three_routes": {a: 0.7, b: 0.9}}
        observations = {case.question: arms}
        before = score_budgets([case], observations)
        after = score_budgets([replace(case, columns=(b,))], observations)
        self.assertEqual(before["budgets"]["8"]["lost"], [case.id])
        self.assertEqual(after["budgets"]["8"]["gained"], [case.id])
        for arm in ARMS:
            left = before["records"][case.id]["8"][arm]
            right = after["records"][case.id]["8"][arm]
            self.assertEqual(left["selected"], right["selected"])
        self.assertEqual(
            before["records"][case.id]["8"]["three_routes"]["dropped"], [a]
        )
        self.assertEqual(
            after["records"][case.id]["8"]["fields_only"]["never_recalled"], [b]
        )
        with self.assertRaises(ValueError):
            score_budgets([case], {})

    def test_replay_every_committed_selection_from_scores(self):
        saved = json.loads(REFERENCE.with_name("budget.json").read_text("utf-8"))
        self.assertTrue(saved.pop("matches_unlimited_report"))
        pools = {r["question"]: r["pool"] for r in saved["records"].values()}
        self.assertEqual(score_budgets(CASES, pools), saved)
        for record in saved["records"].values():
            for cap in BUDGETS:
                left, right = (record[str(cap)][arm] for arm in ARMS)
                self.assertEqual(left["candidates"], right["candidates"])
                self.assertLessEqual(left["candidates"], cap)
                for arm in ARMS:
                    data = record[str(cap)][arm]
                    self.assertTrue(set(data["selected"]) <= record["pool"][arm].keys())
                    self.assertEqual(
                        data["complete"],
                        set(record["required"]) <= set(data["selected"]),
                    )


class ScoreRecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_qdrant_results_and_tracks_best_per_column(self):
        response = SimpleNamespace(
            points=[
                SimpleNamespace(payload={"columns": ["a", "b"]}, score=0.75),
                SimpleNamespace(payload={"columns": ["a"]}, score=0.85),
            ]
        )
        client = AsyncMock()
        client.query_points.return_value = response
        recorder = ScoreRecorder(client, lambda p: p["columns"])
        self.assertIs(await recorder.query_points(query=[1], limit=20), response)
        client.query_points.assert_awaited_once_with(query=[1], limit=20)
        self.assertEqual(recorder.scores, {"a": 0.85, "b": 0.75})
