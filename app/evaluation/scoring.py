"""Score retrieval before table filtering and answers after execution separately."""

from collections import Counter
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def _rows(rows, *, grouped, money):
    """Ignore group order and SQL aliases, never drop duplicate rows or extra columns."""
    if not isinstance(rows, (list, tuple)):
        raise ValueError("Rows must be an array")
    keys = []
    for row in rows:
        if isinstance(row, dict):
            row = list(row.values())
        if not isinstance(row, (list, tuple)) or len(row) != (2 if grouped else 1):
            raise ValueError("Incorrect result shape")
        label = str(row[0]) if grouped else ""
        if grouped and (row[0] is None or isinstance(row[0], (dict, list, bool))):
            raise ValueError("Invalid group")
        if row[-1] is None:
            amount = None
        else:
            amount = Decimal(str(row[-1]))
            if not amount.is_finite():
                raise ValueError("Non-finite result")
            if money:
                amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        keys.append((label, amount))
    return Counter(keys)


def same_answer(case, expected, predicted):
    opts = {"grouped": case.grouped, "money": case.metric in ("GMV", "AOV")}
    gold = _rows(expected, **opts)
    try:
        return gold == _rows(predicted, **opts)
    except (ValueError, TypeError, InvalidOperation):
        return False


def score_answers(cases, gold, results):
    """Failed or missing predictions count against both all-question denominators."""
    known = {case.id for case in cases}
    if results.keys() - known:
        raise ValueError("Unknown question id")
    records = []
    for case in cases:
        result = results.get(case.id, {})
        rows = result.get("rows")
        executed = isinstance(rows, list) and not result.get("error")
        correct = executed and same_answer(case, gold[case.id], rows)
        status = "match" if correct else "wrong_answer" if executed else "failed"
        records.append(
            {
                "id": case.id,
                "group": case.group,
                "status": status,
                "repair_attempted": bool(result.get("repair_attempted")),
                "error": result.get("error")
                or ("missing" if case.id not in results else None),
            }
        )
    counts = Counter(row["status"] for row in records)
    n = len(records)
    ran = n - counts["failed"]
    return {
        "questions": n,
        "executed": ran,
        "matched": counts["match"],
        "execution_rate": round(ran / n, 4),
        "result_match_rate": round(counts["match"] / n, 4),
        "wrong_answers": counts["wrong_answer"],
        "failures": counts["failed"],
        "records": records,
    }


def describe_retrieval(case, baseline, merged, values, metrics):
    def coverage(names):
        need = set(case.columns)
        return {
            "missing": sorted(need - names),
            "candidates": len(names),
            "hits": len(need & names),
            "complete": need <= names,
        }

    return {
        "id": case.id,
        "group": case.group,
        "question": case.question,
        "required": len(set(case.columns)),
        "fields_only": coverage(set(baseline)),
        "three_routes": coverage(set(merged)),
        "value_hit": set(case.values) <= set(values) if case.values else None,
        "metric_hit": case.metric in metrics if case.metric else None,
    }


def score_retrieval(rows):
    def summarize(key):
        hits = sum(row[key]["hits"] for row in rows)
        candidates = sum(row[key]["candidates"] for row in rows)
        required = sum(row["required"] for row in rows)
        return {
            "all_fields_found": sum(row[key]["complete"] for row in rows),
            "mean_candidates": round(candidates / len(rows), 2),
            "micro_recall": round(hits / required, 4),
            "micro_precision": round(hits / candidates, 4) if candidates else 0.0,
            "miss_ids": [r["id"] for r in rows if not r[key]["complete"]],
        }

    def auxiliary(key):
        valid = [row for row in rows if row[key] is not None]
        return {"hit": sum(row[key] for row in valid), "applicable": len(valid)}

    return {
        "questions": len(rows),
        "failed_ids": [row["id"] for row in rows if row.get("error")],
        "fields_only": summarize("fields_only"),
        "three_routes": summarize("three_routes"),
        "all_values_found": auxiliary("value_hit"),
        "metric_found": auxiliary("metric_hit"),
        "groups": {
            g: {
                "n": len(items),
                **{
                    k: sum(i[k]["complete"] for i in items)
                    for k in ("fields_only", "three_routes")
                },
            }
            for g in sorted({r["group"] for r in rows})
            if (items := [r for r in rows if r["group"] == g])
        },
        "records": rows,
    }
