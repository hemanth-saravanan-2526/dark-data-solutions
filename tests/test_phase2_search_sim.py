"""Tests for Phase 2 Dual-Index Offline Search Simulator (TODAY vs AFTER)."""

from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AttributeSpec,
    AuditedProduct,
    CategorySchema,
    SearchQueryResult,
    TodayAttributeState,
)
from darkdata_scraper.phase2.search_simulator import (
    grade_product_against_query,
    simulate_single_query,
)


def _jacket_schema() -> CategorySchema:
    return CategorySchema(
        retailer_name="OutdoorShop",
        domain="outdoorshop.example.com",
        category_name="Winter Jackets",
        filter_attrs=[
            AttributeSpec(name="Brand", label="Brand", group="filter"),
            AttributeSpec(name="Hood", label="Hood", group="filter"),
        ],
        decision_attrs=[
            AttributeSpec(name="Warmth", label="Warmth", group="decision", allowed_values=["Light", "Mid", "High"]),
            AttributeSpec(name="Hood detail", label="Hood detail", group="decision", allowed_values=["No hood", "Fixed", "Removable"]),
        ],
    )


def test_offline_simulator_reproduces_dark_data_misses_and_negation_trap():
    schema = _jacket_schema()
    # Product 1: Warmth is ONLY on description/specs (page), NOT in filter -> TODAY search misses it for "high warmth",
    # AND it has "Hood" in filter -> naive lexical search returns it for "jacket without hood" as Wrong!
    p1 = AuditedProduct(
        n=1,
        rank=1,
        seg="Best seller",
        brand="AlpineCo",
        name="AlpineCo Parka",
        url="https://outdoorshop.example.com/1",
        retailer_type="Winter jacket",
        col="black",
        today={
            "Brand": TodayAttributeState(st="filter", ev="AlpineCo"),
            "Hood": TodayAttributeState(st="filter", ev="Collar: Hood"),
            "Warmth": TodayAttributeState(st="page", ev="800 fill goose down insulation"),
            "Hood detail": TodayAttributeState(st="page", ev="Fixed hood"),
        },
        after={
            "Brand": AfterAttributeState(v="AlpineCo", status="Unchanged", conf=1.0),
            "Hood": AfterAttributeState(v="Fixed", status="Clarified", conf=0.95),
            "Warmth": AfterAttributeState(v="High", status="Added", conf=0.95),
            "Hood detail": AfterAttributeState(v="Fixed", status="Added", conf=0.95),
        },
    )
    # Product 2: Unpadded jacket WITHOUT hood, Warmth NBA (silent)
    p2 = AuditedProduct(
        n=2,
        rank=2,
        seg="Best seller",
        brand="DenimCo",
        name="DenimCo Barn Coat",
        url="https://outdoorshop.example.com/2",
        retailer_type="Light jacket",
        col="blue",
        today={
            "Brand": TodayAttributeState(st="filter", ev="DenimCo"),
            "Hood": TodayAttributeState(st="filter", ev="Contrasting collar"),
            "Warmth": TodayAttributeState(st="na", ev=""),
            "Hood detail": TodayAttributeState(st="filter", ev="No hood"),
        },
        after={
            "Brand": AfterAttributeState(v="DenimCo", status="Unchanged", conf=1.0),
            "Hood": AfterAttributeState(v="No hood", status="Clarified", conf=0.95),
            "Warmth": AfterAttributeState(v="Need brand approval", status="Need brand approval", nba=True),
            "Hood detail": AfterAttributeState(v="No hood", status="Unchanged", conf=1.0),
        },
    )

    # 1. Negative query: "winter jacket without hood" -> TODAY ranks p1 #1 because "Hood" matches lexically, graded 'W'
    q_neg = SearchQueryResult(
        id="Q1",
        attr="Hood detail",
        q="winter jacket without hood",
        kind="Detailed",
        required_criteria={"Hood detail": ["No hood"]},
        excluded_criteria={"Hood detail": ["Fixed", "Removable"]},
    )
    sim_neg = simulate_single_query(q_neg, [p1, p2], schema, total_catalog=50)
    assert sim_neg.rel == [2]
    assert sim_neg.after_found == [2]
    assert sim_neg.rows[0].pilot_n == 1
    assert sim_neg.rows[0].verdict == "W"

    # 2. Dark-data query: "high warmth jacket" -> Warmth=High is trapped in page dark data, so p1 is missed in TODAY pos
    #    while p2 (NBA) is never falsely counted in rel or after_found!
    q_warm = SearchQueryResult(
        id="Q2",
        attr="Warmth",
        q="high warmth thermal",
        kind="Short",
        required_criteria={"Warmth": ["High"]},
    )
    sim_warm = simulate_single_query(q_warm, [p1, p2], schema, total_catalog=50)
    assert sim_warm.rel == [1]
    assert sim_warm.pos.get("1") is None
    assert sim_warm.after_found == [1]
    assert grade_product_against_query(p2, q_warm)[0] == "N"
