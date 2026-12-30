"""Frozen Chinese NL2SQL questions and annotations for data/dw_init.sql.

Only question is an input to the system under test. All other fields are labels.
The order fact table has one row per order. The sample clock ends on 2025-03-31.
"""

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    question: str
    sql: str
    columns: tuple[str, ...]
    values: tuple[tuple[str, str], ...]
    metric: str | None
    grouped: bool


_GROUPS = dict(
    M="metrics", F="filters", G="grouping", X="cross", T="time", H="challenge"
)
_MEASURES = {
    "GMV": ("ROUND(SUM(o.order_amount), 2)", "order_amount"),
    "AOV": ("ROUND(AVG(o.order_amount), 2)", "order_amount"),
    "orders": ("COUNT(o.order_id)", "order_id"),
    "buyers": ("COUNT(DISTINCT o.customer_id)", "customer_id"),
    "units": ("SUM(o.order_quantity)", "order_quantity"),
    "max": ("MAX(o.order_amount)", "order_amount"),
}
REGION = "dim_region.region_name"
PROVINCE = "dim_region.province"
CATEGORY = "dim_product.category"
BRAND = "dim_product.brand"
PRODUCT = "dim_product.product_name"
LEVEL = "dim_customer.member_level"
CUSTOMER = "dim_customer.customer_name"


def _case(
    key: str,
    question: str,
    measure: str,
    *filters: tuple[str, str],
    by: str | None = None,
    dates: tuple[int, int] | None = None,
) -> Case:
    """Compile fixed, developer-authored labels into a static SQLite reference."""
    expr, field = _MEASURES[measure]
    columns = {"fact_order." + field}
    dimensions = {k for k, _ in filters}
    if by:
        dimensions.add(by)
    columns.update(dimensions)
    select = f"{by}, {expr}" if by else expr
    sql = f"SELECT {select} FROM fact_order AS o"
    for table in sorted({d.split(".")[0] for d in dimensions}):
        fk = table.removeprefix("dim_") + "_id"
        columns.update((f"fact_order.{fk}", f"{table}.{fk}"))
        sql += f" JOIN {table} ON o.{fk} = {table}.{fk}"
    predicates = []
    for col, val in filters:
        escaped = val.replace("'", "''")
        predicates.append(f"{col} = '{escaped}'")
    if dates:
        columns.add("fact_order.date_id")
        predicates.append(f"o.date_id BETWEEN {dates[0]} AND {dates[1]}")
    if predicates:
        sql += " WHERE " + " AND ".join(predicates)
    if by:
        sql += f" GROUP BY {by} ORDER BY {by}"
    return Case(
        key,
        _GROUPS[key[0]],
        question,
        sql,
        tuple(sorted(columns)),
        filters,
        measure if measure in {"GMV", "AOV"} else None,
        bool(by),
    )


# Time labels use inclusive bounds. "本月" and "最近七天" use the last order date.
CASES = (
    _case("M01", "所有订单的成交总额是多少元？", "GMV"),
    _case("M02", "每笔订单平均多少钱？结果保留两位小数。", "AOV"),
    _case("M03", "一共收到了多少笔订单？", "orders"),
    _case("M04", "下过单的客户有多少人？重复购买只算一次。", "buyers"),
    _case("M05", "所有商品合计卖出多少件？", "units"),
    _case("F01", "华南的 GMV 是多少？", "GMV", (REGION, "华南")),
    _case("F02", "苹果品牌的商品一共卖了多少件？", "units", (BRAND, "苹果")),
    _case("F03", "铂金会员的平均订单金额是多少？保留到分。", "AOV", (LEVEL, "铂金")),
    _case("F04", "客户黄秀英总共下过几单？", "orders", (CUSTOMER, "黄秀英")),
    _case(
        "F05",
        "iPhone 15 Pro Max 的累计销售额是多少？",
        "GMV",
        (PRODUCT, "iPhone 15 Pro Max"),
    ),
    _case("G01", "按大区列出各自的订单总额。", "GMV", by=REGION),
    _case("G02", "不同商品品类的 AOV 分别是多少？保留两位小数。", "AOV", by=CATEGORY),
    _case("G03", "各个会员等级分别贡献了多少笔订单？", "orders", by=LEVEL),
    _case("G04", "按品牌统计售出的商品件数。", "units", by=BRAND),
    _case("G05", "按省份统计去重后的下单客户数。", "buyers", by=PROVINCE),
    _case(
        "X01",
        "华东地区各品类的成交总额分别是多少？",
        "GMV",
        (REGION, "华东"),
        by=CATEGORY,
    ),
    _case(
        "X02",
        "黄金会员购买苹果品牌商品的订单共有多少笔？",
        "orders",
        (LEVEL, "黄金"),
        (BRAND, "苹果"),
    ),
    _case(
        "X03",
        "买过手机的客户按大区去重后，各有多少人？",
        "buyers",
        (CATEGORY, "手机"),
        by=REGION,
    ),
    _case(
        "X04",
        "黄金会员的订单按品牌统计，每个品牌卖了多少件？",
        "units",
        (LEVEL, "黄金"),
        by=BRAND,
    ),
    _case(
        "X05",
        "华东各会员等级的平均每单金额，精确到分。",
        "AOV",
        (REGION, "华东"),
        by=LEVEL,
    ),
    _case("T01", "2025 年 1 月的订单总金额是多少？", "GMV", dates=(20250101, 20250131)),
    _case(
        "T02",
        "2025 年 2 月，手机品类平均每单多少元？四舍五入到分。",
        "AOV",
        (CATEGORY, "手机"),
        dates=(20250201, 20250228),
    ),
    _case(
        "T03",
        "本月华东地区的成交总额是多少？",
        "GMV",
        (REGION, "华东"),
        dates=(20250301, 20250331),
    ),
    _case(
        "T04",
        "含最新下单日的最近七天，总共卖了多少件商品？",
        "units",
        dates=(20250325, 20250331),
    ),
    _case(
        "T05",
        "2025 年 1 月 31 日至 2 月 2 日（含首尾），各大区有多少笔订单？",
        "orders",
        by=REGION,
        dates=(20250131, 20250202),
    ),
    _case(
        "H01",
        "华北地区相机品类有多少笔订单？无订单时返回零。",
        "orders",
        (REGION, "华北"),
        (CATEGORY, "相机"),
    ),
    _case(
        "H02",
        "买过 Apple Watch Ultra 的顾客去重后有多少位？",
        "buyers",
        (PRODUCT, "Apple Watch Ultra"),
    ),
    _case(
        "H03",
        "白银会员买耳机的订单中，金额最大的一单是多少钱？",
        "max",
        (LEVEL, "白银"),
        (CATEGORY, "耳机"),
    ),
    _case(
        "H04",
        "本月华东买家的平均每笔订单金额是多少？按订单而非人数计算，精确到分。",
        "AOV",
        (REGION, "华东"),
        dates=(20250301, 20250331),
    ),
    _case(
        "H05",
        "2025 年一季度，黄金会员在华东地区买了哪些品类，各品类合计销售额多少？",
        "GMV",
        (LEVEL, "黄金"),
        (REGION, "华东"),
        by=CATEGORY,
        dates=(20250101, 20250331),
    ),
)


def reference_rows(conn: sqlite3.Connection, case: Case) -> list[tuple]:
    """Execute only built-in reference queries against the demo warehouse."""
    if case not in CASES:
        raise ValueError("Unknown or modified reference case")
    return [tuple(row) for row in conn.execute(case.sql)]
