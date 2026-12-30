"""Recompute the reference answers without using SQL joins or aggregates."""

import sqlite3
import unittest
from collections import Counter, defaultdict
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from app.evaluation.cases import CASES, reference_rows

SEED = Path(__file__).resolve().parents[1] / "data" / "dw_init.sql"

# These checks deliberately do not read the implementation's SQL expressions.
METRICS = {
    "GMV": "M01 F01 F05 G01 X01 T01 T03 H05",
    "AOV": "M02 F03 G02 X05 T02 H04",
    "orders": "M03 F04 G03 X02 T05 H01",
    "buyers": "M04 G05 X03 H02",
    "units": "M05 F02 G04 X04 T04",
    "max": "H03",
}
GROUP_BY = {
    "G01": "region_name",
    "G02": "category",
    "G03": "member_level",
    "G04": "brand",
    "G05": "province",
    "X01": "category",
    "X03": "region_name",
    "X04": "brand",
    "X05": "member_level",
    "T05": "region_name",
    "H05": "category",
}
PERIODS = {
    "T01": (20250101, 20250131),
    "T02": (20250201, 20250228),
    "T03": (20250301, 20250331),
    "T04": (20250325, 20250331),
    "T05": (20250131, 20250202),
    "H04": (20250301, 20250331),
    "H05": (20250101, 20250331),
}


def order_details(db):
    dimensions = {}
    for name in ("product", "customer", "region"):
        key = name + "_id"
        rows = db.execute(f"SELECT * FROM dim_{name}")
        dimensions[key] = {row[key]: dict(row) for row in rows}
    for row in db.execute("SELECT * FROM fact_order"):
        item = dict(row)
        for key, lookup in dimensions.items():
            item.update(lookup[item[key]])
        yield item


def aggregate(metric, rows):
    if metric == "orders":
        return len(rows)
    if metric == "buyers":
        return len({r["customer_id"] for r in rows})
    if metric == "units":
        return sum(r["order_quantity"] for r in rows)
    amounts = [Decimal(str(r["order_amount"])) for r in rows]
    if metric == "max":
        return float(max(amounts))
    money = sum(amounts)
    if metric == "AOV":
        money /= len(rows)
    return float(money.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class ReferenceCases(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SEED.read_text(encoding="utf-8"))
        self.db.execute("PRAGMA query_only = ON")
        self.rows = list(order_details(self.db))

    def test_coverage(self):
        self.assertEqual(len(CASES), 30)
        self.assertEqual(len({case.question for case in CASES}), 30)
        self.assertEqual(sorted(Counter(c.group for c in CASES).values()), [5] * 6)
        expected_ids = [k for keys in METRICS.values() for k in keys.split()]
        self.assertCountEqual((case.id for case in CASES), expected_ids)
        self.assertEqual(len(self.rows), 112)
        self.assertEqual(max(row["date_id"] for row in self.rows), 20250331)

    def test_all_reference_answers(self):
        for case in CASES:
            with self.subTest(case=case.id):
                metric = next(m for m, ids in METRICS.items() if case.id in ids.split())
                self.assertEqual(
                    case.metric, metric if metric in ("AOV", "GMV") else None
                )
                group = GROUP_BY.get(case.id)
                self.assertEqual(case.grouped, group is not None)
                lo, hi = PERIODS.get(case.id, (0, 99999999))
                rows = [r for r in self.rows if lo <= r["date_id"] <= hi]
                for col, value in case.values:
                    self.assertIn(col, case.columns)
                    field = col.split(".")[1]
                    self.assertIn(value, {r[field] for r in self.rows})
                    rows = [r for r in rows if r[field] == value]
                if group:
                    grouped = defaultdict(list)
                    for row in rows:
                        grouped[row[group]].append(row)
                    expected = [
                        (k, aggregate(metric, grouped[k])) for k in sorted(grouped)
                    ]
                else:
                    expected = [(aggregate(metric, rows),)]
                self.assertEqual(reference_rows(self.db, case), expected)

    def test_rounding_zero_and_grain(self):
        cases = {case.id: case for case in CASES}
        for key, expected in (("T02", 1986.63), ("H01", 0), ("H04", 1588.88)):
            self.assertEqual(reference_rows(self.db, cases[key]), [(expected,)])
        self.assertIn("fact_order.region_id", cases["H05"].columns)
        self.assertIn("dim_region.region_id", cases["H05"].columns)
        self.assertIn("dim_product.product_id", cases["H05"].columns)
        self.assertIn("dim_customer.customer_id", cases["H05"].columns)
        with self.assertRaises(ValueError):
            reference_rows(self.db, replace(cases["T02"], sql="SELECT 0"))
