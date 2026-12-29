"""Tests for dynamic full-catalog category relevance, pollution findings, and brand backfill."""

from __future__ import annotations

from unittest.mock import patch

from darkdata_scraper.discovery.category_relevance import analyze_catalog_category_relevance
from darkdata_scraper.models import CatalogListItem
from darkdata_scraper.phase2.models import (
    AttributeSpec,
    AuditedProduct,
    CategorySchema,
    SearchQueryResult,
)
from darkdata_scraper.phase2.pipeline import _generate_executive_findings
from darkdata_scraper.phase2.product_auditor import audit_and_enrich_products


def _make_lawnmower_items(total: int = 10) -> list[CatalogListItem]:
    titles = [
        "Bosch Rotak 320ER Electric Lawnmower",
        "Makita DLM382 Cordless Lawnmower",
        "Honda Izy HRG 416 Petrol Lawnmower",
        "Mountfield HP45 Petrol Lawnmower",
        "Flymo EasiStore 300R Electric Lawnmower",
        "Stihl RMA 235 Cordless Lawnmower",
        "4-Stroke Engine Oil 1L",
        "Lawn Roller 50cm Steel",
        "Replacement Drive Belt 754-04001",
        "Pull Cord Recoil Starter Assembly",
    ]
    return [
        CatalogListItem(
            rank=i + 1,
            product_id=str(100 + i),
            url=f"https://www.diy.example.com/p/{i + 1}",
            listing_page=1,
            position_on_page=i + 1,
            title=titles[i % len(titles)],
        )
        for i in range(total)
    ]


def test_category_relevance_computes_pollution_and_examples():
    items = _make_lawnmower_items(10)

    def _fake_llm(_client, _sys_prompt, _payload, **kwargs):
        if kwargs.get("operation") == "category_core_profile":
            return {
                "category_label": "Lawnmowers",
                "core_types": ["Electric lawnmowers", "Cordless lawnmowers", "Petrol lawnmowers"],
                "non_core_hints": ["Engine oil", "Lawn rollers", "Drive belts", "Pull cords"],
            }
        return {
            "non_core": [
                {"r": 7, "type": "Engine oil", "reason": "Consumable lubricant"},
                {"r": 8, "type": "Lawn rollers", "reason": "Lawn tool, not a mower"},
                {"r": 9, "type": "Drive belts", "reason": "Spare part"},
                {"r": 10, "type": "Pull cords", "reason": "Replacement part"},
            ]
        }

    with patch("darkdata_scraper.discovery.category_relevance.call_phase2_json", side_effect=_fake_llm):
        result = analyze_catalog_category_relevance(
            input_url="https://www.diy.example.com/departments/lawnmowers",
            page1_h1="Lawnmowers",
            page1_title="Lawnmowers | DIY",
            page1_breadcrumbs=["Garden", "Lawnmowers"],
            catalog_items=items,
            llm_config=None,
            llm_client=object(),  # type: ignore[arg-type]
        )

    assert result is not None
    nc_map, core_types, summary = result
    assert len(nc_map) == 4
    assert summary.non_core_count == 4
    assert summary.total_catalog_items == 10
    assert summary.pollution_pct == 40.0
    assert summary.is_major_finding is True
    assert summary.filtering_applied is True
    assert "Engine oil" in {e["type"] for e in summary.examples}
    assert "Electric lawnmowers" in core_types


def test_category_relevance_umbrella_safety_valve_and_under_threshold():
    items = _make_lawnmower_items(10)

    def _too_many(_client, _sys_prompt, _payload, **kwargs):
        if kwargs.get("operation") == "category_core_profile":
            return {"category_label": "Garden", "core_types": ["Lawnmowers"], "non_core_hints": []}
        return {"non_core": [{"r": r, "type": "Other", "reason": "Unrelated"} for r in range(1, 10)]}

    with patch("darkdata_scraper.discovery.category_relevance.call_phase2_json", side_effect=_too_many):
        nc_map, _, summary = analyze_catalog_category_relevance(
            input_url="https://www.diy.example.com/garden",
            page1_h1="Garden",
            page1_title="Garden",
            page1_breadcrumbs=[],
            catalog_items=items,
            llm_config=None,
            llm_client=object(),  # type: ignore[arg-type]
        )  # type: ignore[misc]

    assert summary.pollution_pct == 90.0
    assert summary.filtering_applied is False
    assert nc_map == {}

    # Below 10% threshold -> is_major_finding is False
    items_20 = _make_lawnmower_items(20)

    def _low(_client, _sys_prompt, _payload, **kwargs):
        if kwargs.get("operation") == "category_core_profile":
            return {"category_label": "Lawnmowers", "core_types": ["Lawnmowers"], "non_core_hints": []}
        return {"non_core": [{"r": 1, "type": "Oil", "reason": "Consumable"}]}

    with patch("darkdata_scraper.discovery.category_relevance.call_phase2_json", side_effect=_low):
        _, _, summary_low = analyze_catalog_category_relevance(
            input_url="https://www.diy.example.com/lawnmowers",
            page1_h1="Lawnmowers",
            page1_title="Lawnmowers",
            page1_breadcrumbs=[],
            catalog_items=items_20,
            llm_config=None,
            llm_client=object(),  # type: ignore[arg-type]
        )  # type: ignore[misc]

    assert summary_low.pollution_pct == 5.0
    assert summary_low.is_major_finding is False


def test_executive_findings_deterministically_promotes_major_pollution():
    schema = CategorySchema(
        retailer_name="DIY Store",
        domain="diy.example.com",
        category_name="Lawnmowers",
        filter_attrs=[AttributeSpec(name="Brand", label="Brand", group="filter")],
        decision_attrs=[AttributeSpec(name="Deck width", label="Deck width", group="decision", allowed_values=["32cm", "40cm"])],
    )
    products = [
        AuditedProduct(n=1, name="Bosch Rotak 32", url="https://diy.example.com/p/1"),
    ]
    queries = [SearchQueryResult(id="q1", attr="Deck width", q="40cm lawnmower")]
    cp = {
        "category_label": "Lawnmowers",
        "total_catalog_items": 767,
        "non_core_count": 290,
        "pollution_pct": 37.8,
        "threshold_pct": 10.0,
        "is_major_finding": True,
        "filtering_applied": True,
        "top_non_core_types": [
            {"type": "Drive belts", "count": 90},
            {"type": "Engine oil", "count": 40},
            {"type": "Lawn rollers", "count": 20},
        ],
    }

    with patch(
        "darkdata_scraper.phase2.pipeline.call_phase2_json",
        return_value={"key_findings": ["Deck width is missing from filters across all audited mowers."], "listing_issues": []},
    ):
        findings, li = _generate_executive_findings(
            schema,
            products,
            queries,
            {"kpi1": {"today_pct": 0, "after_pct": 80}},
            [],
            object(),  # type: ignore[arg-type]
            category_pollution=cp,
        )

    assert "Category pollution: 38%" in findings[0]
    assert "290 of 767" in findings[0]
    assert "drive belts" in findings[0].lower()
    assert any("category pollution" in x.lower() for x in li)


def test_product_auditor_backfills_blank_brand_from_kv_pairs():
    schema = CategorySchema(
        retailer_name="DIY Store",
        domain="diy.example.com",
        category_name="Lawnmowers",
        filter_attrs=[AttributeSpec(name="Brand", label="Brand", group="filter")],
        decision_attrs=[AttributeSpec(name="Power source", label="Power source", group="decision", allowed_values=["Cordless", "Electric"])],
    )
    raw_products = [
        {
            "source_url": "https://diy.example.com/p/visimow",
            "product_name": "VISIMOW 18V Robotic Lawnmower",
            "brand": "",
            "kv_pairs": ["Brand name=Bosch", "Voltage=18V"],
            "description": "Automatic cordless robotic lawnmower.",
        }
    ]
    with patch(
        "darkdata_scraper.phase2.product_auditor.call_phase2_json",
        return_value={
            "products": [
                {
                    "n": 1,
                    "subtype": "Robotic lawnmowers",
                    "today": {
                        "Brand": {"st": "na", "ev": ""},
                        "Power source": {"st": "name", "ev": "18V"},
                    },
                    "after": {
                        "Brand": {"v": "Bosch", "status": "Added", "src": "Spec table", "ev": "Brand name=Bosch", "conf": 1.0, "nba": False, "nap": False},
                        "Power source": {"v": "Cordless", "status": "Added", "src": "Title", "ev": "18V", "conf": 0.95, "nba": False, "nap": False},
                    },
                    "issues": [],
                    "fixes": [],
                }
            ]
        },
    ):
        audited, _, _ = audit_and_enrich_products(
            schema,
            raw_products,
            [],
            object(),  # type: ignore[arg-type]
        )
    assert audited[0].brand == "Bosch"
