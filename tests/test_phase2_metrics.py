"""Tests for Phase 2 deterministic mathematical formulas (metrics.py)."""

from darkdata_scraper.phase2.metrics import compute_summary_metrics, pct
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AttributeSpec,
    AuditedProduct,
    CategorySchema,
    SearchQueryResult,
    SearchResultRow,
    TodayAttributeState,
)


def _make_schema() -> CategorySchema:
    return CategorySchema(
        retailer_name="TestStore",
        domain="teststore.example.com",
        category_name="Test Handbags",
        currency_code="GBP",
        currency_symbol="£",
        filter_attrs=[
            AttributeSpec(name="Brand", label="Brand", group="filter"),
            AttributeSpec(name="Colour", label="Colour", group="filter"),
        ],
        decision_attrs=[
            AttributeSpec(name="Size", label="Size", group="decision", allowed_values=["Small", "Medium", "Large"]),
            AttributeSpec(name="Laptop fit", label="Laptop fit", group="decision", allowed_values=["Yes", "No"], applicability_note="Totes only"),
        ],
    )


def test_metrics_nap_exclusion_dark_data_and_pilot_lift():
    schema = _make_schema()
    products = [
        # 1: Tote — Size on page -> Small; Laptop fit missing -> NBA
        AuditedProduct(
            n=1,
            rank=1,
            seg="Best seller",
            brand="BrandA",
            name="Tote 1",
            url="https://teststore.example.com/1",
            subtype="Tote",
            today={
                "Brand": TodayAttributeState(st="filter", ev="BrandA"),
                "Colour": TodayAttributeState(st="filter", ev="Black"),
                "Size": TodayAttributeState(st="page", ev="22cm wide"),
                "Laptop fit": TodayAttributeState(st="na", ev=""),
            },
            after={
                "Brand": AfterAttributeState(v="BrandA", status="Unchanged", conf=1.0),
                "Colour": AfterAttributeState(v="Black", status="Unchanged", conf=1.0),
                "Size": AfterAttributeState(v="Small", status="Derived", conf=0.9),
                "Laptop fit": AfterAttributeState(v="Need brand approval", status="Need brand approval", nba=True),
            },
            issues=["Height and depth swapped"],
        ),
        # 2: Clutch — Size in name -> Small; Laptop fit Not Applicable (`nap`)
        AuditedProduct(
            n=2,
            rank=20,
            seg="Long tail",
            brand="BrandB",
            name="Small Clutch",
            url="https://teststore.example.com/2",
            subtype="Clutch",
            today={
                "Brand": TodayAttributeState(st="filter", ev="BrandB"),
                "Colour": TodayAttributeState(st="filter", ev="Brown"),
                "Size": TodayAttributeState(st="name", ev="Small in name"),
                "Laptop fit": TodayAttributeState(st="nap", ev="Clutch"),
            },
            after={
                "Brand": AfterAttributeState(v="BrandB", status="Unchanged", conf=1.0),
                "Colour": AfterAttributeState(v="Brown", status="Unchanged", conf=1.0),
                "Size": AfterAttributeState(v="Small", status="Added", conf=0.85),
                "Laptop fit": AfterAttributeState(v="Not applicable", status="Not applicable", nap=True),
            },
        ),
        # 3: Tote — Size on page -> Large; Laptop fit on page -> Yes
        AuditedProduct(
            n=3,
            rank=45,
            seg="Long tail",
            brand="BrandA",
            name="Laptop Tote",
            url="https://teststore.example.com/3",
            subtype="Tote",
            today={
                "Brand": TodayAttributeState(st="filter", ev="BrandA"),
                "Colour": TodayAttributeState(st="page", ev="Navy"),
                "Size": TodayAttributeState(st="page", ev="40cm wide"),
                "Laptop fit": TodayAttributeState(st="page", ev="Fits 13-inch laptop"),
            },
            after={
                "Brand": AfterAttributeState(v="BrandA", status="Unchanged", conf=1.0),
                "Colour": AfterAttributeState(v="Navy", status="Added", conf=0.95),
                "Size": AfterAttributeState(v="Large", status="Derived", conf=0.95),
                "Laptop fit": AfterAttributeState(v="Yes", status="Added", conf=0.95),
            },
        ),
    ]

    queries = [
        SearchQueryResult(
            id="Q1",
            attr="Size",
            q="small tote",
            kind="Short",
            rows=[
                SearchResultRow(rank=1, product_name="BrandA Tote 1", verdict="M", why="Small"),
                SearchResultRow(rank=2, product_name="BrandA Laptop Tote", verdict="W", why="Large"),
                SearchResultRow(rank=3, product_name="Unknown Tote", verdict="N", why="Silent"),
            ],
            rel=[1],
            pos={"1": 1},
            after_found=[1],
        ),
        SearchQueryResult(
            id="Q2",
            attr="Laptop fit",
            q="tote bag for laptop",
            kind="Detailed",
            rows=[
                SearchResultRow(rank=1, product_name="BrandA Tote 1", verdict="N", why="Not stated"),
            ],
            rel=[3],
            pos={"3": None},
            after_found=[3],
        ),
    ]

    m = compute_summary_metrics(schema, products, queries)
    # Applicable decision cells: Size=3, Laptop fit=2 (product 2 is nap) => total denom = 5
    # Today filterable: 0; After enriched: Size=3 + Laptop fit=1 => 4/5 = 80%
    assert m["kpi1"] == {"today_pct": 0, "after_pct": 80, "today_count": 0, "after_count": 4, "denom": 5}
    assert m["per_attribute"]["Laptop fit"]["applicable"] == 2
    assert m["per_attribute"]["Laptop fit"]["not_applicable"] == 1
    assert m["per_attribute"]["Laptop fit"]["need_brand_approval"] == 1
    assert m["per_attribute"]["Size"]["dark_data_on_page"] == 3
    assert m["kpi2_attr"]["name"] == "Size"
    assert m["search"]["all"]["not_matching_pct"] == pct(3, 4)  # 75%
    assert m["pilot_lift"]["total_pairs"] == 2
    assert m["pilot_lift"]["found_today"] == 1
    assert m["pilot_lift"]["found_after"] == 2
    assert m["issues_total"] == 1
