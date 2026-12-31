"""Offline column-budget replay on the fixed shopkeeper star schema."""

from app.evaluation.scoring import describe_retrieval, score_retrieval

BUDGETS = (6, 8, 10)
ARMS = ("fields_only", "three_routes")


def _order(pool):
    # Direct cosine scores lie in [-1, 1]. Join keys with no score come last.
    return sorted(
        pool, key=lambda name: (-pool[name] if pool[name] is not None else 2, name)
    )


def ranked_pool(candidates, signals):
    """Merge repeated aliases, keywords and routes by maximum cosine score."""
    scores = dict.fromkeys(candidates)
    for signal in signals:
        for name, score in signal.items():
            if name not in candidates:
                raise ValueError(f"Signal outside merged candidate pool: {name}")
            previous = scores[name]
            if previous is None or score > previous:
                scores[name] = round(score, 6)
    return {name: scores[name] for name in _order(scores)}


def select(pool, cap):
    """Choose by score, accounting for both ends of each join."""
    if cap < 0:
        raise ValueError("Negative column budget")
    selected = set()
    for name in _order(pool):
        table, _ = name.split(".", 1)
        bundle = {name}
        if table.startswith("dim_"):
            key = table.removeprefix("dim_") + "_id"
            bundle.update((f"{table}.{key}", f"fact_order.{key}"))
        elif table != "fact_order":
            raise ValueError(f"Unsupported star-schema table: {table}")
        if bundle <= pool.keys() and len(selected | bundle) <= cap:
            selected |= bundle
    return selected


def paired_selection(pools, cap):
    """Match actual counts too. Never pad either arm with unrelated columns."""
    while True:
        left, right = (select(pools[arm], cap) for arm in ARMS)
        if len(left) == len(right):
            return left, right
        # At least one arm used strictly fewer than cap slots.
        cap = min(len(left), len(right))


def summarize(cases, pools, cap):
    rows = []
    for case in cases:
        left, right = paired_selection(pools[case.question], cap)
        row = describe_retrieval(case, left, right, (), ())
        for arm, selected in zip(ARMS, (left, right), strict=True):
            missing = set(row[arm].pop("missing"))
            candidates = pools[case.question][arm].keys()
            row[arm].update(
                selected=sorted(selected),
                never_recalled=sorted(missing - candidates),
                dropped=sorted(missing & candidates),
            )
        rows.append(row)
    report = score_retrieval(rows)
    return {
        **{key: report[key] for key in (*ARMS, "groups")},
        "both_at_cap": sum(row["fields_only"]["candidates"] == cap for row in rows),
        "insufficient_slots": [
            r["id"] for r in rows if r["required"] > r["fields_only"]["candidates"]
        ],
        "gained": [
            r["id"]
            for r in rows
            if r["three_routes"]["complete"] and not r["fields_only"]["complete"]
        ],
        "lost": [
            r["id"]
            for r in rows
            if r["fields_only"]["complete"] and not r["three_routes"]["complete"]
        ],
    }, rows


def score_budgets(cases, pools):
    """Only this scoring stage sees the references. Never drop a failed question."""
    if len(cases) != len(pools) or {c.question for c in cases} != pools.keys():
        raise ValueError("Expected exactly one observation per question")
    details = {
        c.id: {
            "question": c.question,
            "required": list(c.columns),
            "pool": pools[c.question],
        }
        for c in cases
    }
    summaries = {}
    for cap in BUDGETS:
        summaries[str(cap)], rows = summarize(cases, pools, cap)
        for row in rows:
            details[row["id"]][str(cap)] = {key: row[key] for key in ARMS}
    return {
        "mode": "retrieval_no_llm_matched_columns",
        "questions": len(cases),
        "budgets": summaries,
        "records": details,
    }
