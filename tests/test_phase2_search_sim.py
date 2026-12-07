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


def test_found_today_distinguishes_title_hits_from_dark_data_misses():
    schema = CategorySchema(
        retailer_name="TestStore",
        domain="teststore.example.com",
        category_name="Women's Boots",
        filter_attrs=[
            AttributeSpec(name="Brand", label="Brand", group="filter"),
            AttributeSpec(name="Colour", label="Colour", group="filter"),
        ],
        decision_attrs=[
            AttributeSpec(name="Boot shaft height", label="Boot shaft height", group="decision", allowed_values=["Ankle", "Knee"]),
            AttributeSpec(name="Closure style", label="Closure style", group="decision", allowed_values=["Zip", "Pull-on"]),
        ],
    )
    boot1 = AuditedProduct(
        n=1,
        rank=1,
        seg="Best seller",
        brand="TestBrand",
        name="TestBrand Rivelle kitten heel ankle boots in burgundy",
        url="https://www.teststore.example.com/testbrand/rivelle-ankle-boots/prd/210808664",
        col="Burgundy",
        today={
            "Brand": TodayAttributeState(st="filter", ev="TestBrand"),
            "Colour": TodayAttributeState(st="filter", ev="Burgundy"),
            "Boot shaft height": TodayAttributeState(st="name", ev="ankle boots"),
            "Closure style": TodayAttributeState(st="page", ev="Side-zip fastening"),
        },
        after={
            "Brand": AfterAttributeState(v="TestBrand", status="Unchanged", conf=1.0),
            "Colour": AfterAttributeState(v="Burgundy", status="Unchanged", conf=1.0),
            "Boot shaft height": AfterAttributeState(v="Ankle", status="Added", conf=0.95),
            "Closure style": AfterAttributeState(v="Zip", status="Added", conf=0.95),
        },
    )

    q_ankle = SearchQueryResult(
        id="Q1",
        attr="Boot shaft height",
        q="ankle boots",
        kind="Short",
        required_criteria={"Boot shaft height": ["Ankle"]},
    )
    sim_ankle = simulate_single_query(q_ankle, [boot1], schema, total_catalog=100)
    assert sim_ankle.rel == [1]
    assert sim_ankle.pos.get("1") == 1

    q_zip = SearchQueryResult(
        id="Q2",
        attr="Closure style",
        q="zip boots",
        kind="Short",
        required_criteria={"Closure style": ["Zip"]},
    )
    sim_zip = simulate_single_query(q_zip, [boot1], schema, total_catalog=100)
    assert sim_zip.rel == [1]
    assert sim_zip.pos.get("1") is None


def test_live_search_excludes_cookiepedia_strips_fragment_and_preserves_real_pos():
    from types import SimpleNamespace
    from darkdata_scraper.phase2.search_simulator import _try_live_search_for_query

    schema = CategorySchema(
        retailer_name="ASOS",
        domain="asos.com",
        category_name="Women's Boots",
        search_url_template="https://www.asos.com/search/?q={q}",
        filter_attrs=[AttributeSpec(name="Brand", label="Brand", group="filter")],
        decision_attrs=[
            AttributeSpec(name="Boot shaft height", label="Boot shaft height", group="decision", allowed_values=["Ankle"]),
        ],
    )
    p1 = AuditedProduct(
        n=1,
        rank=1,
        seg="Best seller",
        brand="ASOS DESIGN",
        name="ASOS DESIGN Rivelle kitten heel ankle boots in burgundy",
        url="https://www.asos.com/asos-design/asos-design-rivelle-kitten-heel-ankle-boots-in-burgundy/prd/210808664",
        today={
            "Brand": TodayAttributeState(st="filter", ev="ASOS DESIGN"),
            "Boot shaft height": TodayAttributeState(st="name", ev="ankle boots"),
        },
        after={
            "Brand": AfterAttributeState(v="ASOS DESIGN", status="Unchanged", conf=1.0),
            "Boot shaft height": AfterAttributeState(v="Ankle", status="Added", conf=0.95),
        },
    )

    html = """
    <html><body>
      <p>1,250 styles found</p>
      <div><a href="https://cookiepedia.co.uk/giving-consent-to-cookies">More information</a></div>
      <main>
        <article>
          <a href="https://www.asos.com/asos-design/asos-design-rivelle-kitten-heel-ankle-boots-in-burgundy/prd/210808664#colourWayId-210808665">
            <h2>ASOS DESIGN Rivelle kitten heel ankle boots in burgundy</h2><span>£45.00</span>
          </a>
        </article>
        <article>
          <a href="https://www.asos.com/asos-design/asos-design-angus-flat-ankle-boots/prd/210848387#colourWayId-210848404">
            <h2>ASOS DESIGN Angus flat ankle boots</h2><span>£38.00</span>
          </a>
        </article>
        <article>
          <a href="https://www.asos.com/new-look/new-look-heeled-knee-boots/prd/211458801#colourWayId-211458802">
            <h2>New Look heeled knee boots</h2><span>£55.00</span>
          </a>
        </article>
      </main>
    </body></html>
    """

    class _StubOrch:
        def fetch_url(self, url: str, run_id: str):
            return SimpleNamespace(ok=True, html_content=html)

    captured_candidates: list[dict[str, str]] = []

    class _StubLLM:
        def complete_json(self, prompt: str, payload: dict):
            captured_candidates.extend(payload["candidates"])
            return {
                "rows": [
                    {"rank": 1, "product_name": "ASOS DESIGN Rivelle kitten heel ankle boots in burgundy", "verdict": "M", "why": "Matches Ankle boot"},
                    {"rank": 2, "product_name": "ASOS DESIGN Angus flat ankle boots", "verdict": "M", "why": "Matches Ankle boot"},
                    {"rank": 3, "product_name": "New Look heeled knee boots", "verdict": "W", "why": "Knee-high boot instead of ankle"},
                ]
            }

    q = SearchQueryResult(
        id="Q1",
        attr="Boot shaft height",
        q="ankle boots",
        kind="Short",
        required_criteria={"Boot shaft height": ["Ankle"]},
    )
    out = _try_live_search_for_query(q, schema, [p1], _StubLLM(), _StubOrch(), "test-live")
    assert out is not None
    assert out.simulated is False
    assert all("cookiepedia.co.uk" not in c["url"] for c in captured_candidates)
    assert out.pos.get("1") == 1
    assert out.rows[0].pilot_n == 1
    assert out.n_results == 1250
    assert out.reason == "Knee-high boot instead of ankle"


def test_audit_deterministically_promotes_storefront_filter_attrs():
    from darkdata_scraper.phase2.product_auditor import audit_and_enrich_products

    schema = CategorySchema(
        retailer_name="ASOS",
        domain="asos.com",
        category_name="Women's Boots",
        filter_attrs=[
            AttributeSpec(name="Brand", label="Brand", group="filter"),
            AttributeSpec(name="Colour", label="Colour", group="filter"),
            AttributeSpec(name="Size", label="Size", group="filter"),
        ],
        decision_attrs=[
            AttributeSpec(name="Material", label="Material", group="decision", allowed_values=["Leather", "Synthetic"]),
        ],
    )
    raw_products = [
        {
            "source_url": "https://www.asos.com/prd/101",
            "brand": "ASOS DESIGN",
            "product_name": "Leather Ankle Boot",
            "colour": "Black",
            "sizes": ["UK 4", "UK 5", "UK 6"],
            "kv_pairs": ["Upper: 100% Real leather"],
        }
    ]

    class _StubAuditLLM:
        def complete_json(self, prompt: str, payload: dict):
            return {
                "products": [
                    {
                        "n": 1,
                        "subtype": "Ankle boots",
                        "today": {
                            "Brand": {"st": "page", "ev": "ASOS DESIGN"},
                            "Colour": {"st": "name", "ev": "Black"},
                            "Size": {"st": "na", "ev": ""},
                            "Material": {"st": "page", "ev": "Upper: 100% Real leather"},
                        },
                        "after": {
                            "Brand": {"v": "ASOS DESIGN", "status": "Unchanged", "src": "Page", "ev": "ASOS DESIGN", "conf": 1.0, "nba": False, "nap": False},
                            "Colour": {"v": "Black", "status": "Unchanged", "src": "Name", "ev": "Black", "conf": 1.0, "nba": False, "nap": False},
                            "Size": {"v": "Need brand approval", "status": "Need brand approval", "src": "", "ev": "", "conf": None, "nba": True, "nap": False},
                            "Material": {"v": "Leather", "status": "Added", "src": "Composition panel", "ev": "Upper: 100% Real leather", "conf": 0.95, "nba": False, "nap": False},
                        },
                        "issues": [],
                        "fixes": [],
                    }
                ],
                "listing_issues": [],
            }

    products, queue, _ = audit_and_enrich_products(schema, raw_products, [], _StubAuditLLM())
    assert len(products) == 1
    assert products[0].today["Brand"].st == "filter"
    assert products[0].today["Colour"].st == "filter"
    assert products[0].today["Size"].st == "filter"
    assert products[0].after["Size"].nba is False
    assert "UK 4" in products[0].after["Size"].v
    assert queue == []


def test_schema_excludes_price_and_subtypes_normalize_singular_plural():
    """Price is excluded from filter_attrs/decision_attrs and singular/plural subtypes collapse cleanly."""
    from darkdata_scraper.phase2.product_auditor import _normalize_subtypes
    from darkdata_scraper.phase2.schema_discoverer import discover_category_schema

    class _BadSchemaStub:
        def complete_json(self, prompt: str, payload: dict):
            return {
                "retailer_name": "ASOS",
                "category_name": "Women's Boots",
                "filter_attrs": [
                    {"name": "Brand", "label": "Brand"},
                    {"name": "Price", "label": "Price"},
                    {"name": "Fit", "label": "Fit"},
                ],
                "decision_attrs": [
                    {"name": "Rating", "label": "Rating", "allowed_values": ["4+", "3+"]},
                    {"name": "Closure", "label": "Closure", "allowed_values": ["Zip", "Pull-on"]},
                ],
            }

    products = [
        {"brand": "ASOS DESIGN", "colour": "Black", "sizes": ["UK 5"], "price": None}
        for _ in range(5)
    ]
    schema = discover_category_schema(products, [], "https://www.asos.com/women/boots", _BadSchemaStub())
    assert [a.name for a in schema.filter_attrs] == ["Brand"]
    assert [a.name for a in schema.decision_attrs] == ["Closure"]

    sample_prods = [
        AuditedProduct(n=1, url="https://asos.com/1", subtype="Ankle boot"),
        AuditedProduct(n=2, url="https://asos.com/2", subtype="Ankle boots"),
        AuditedProduct(n=3, url="https://asos.com/3", subtype="Suede ankle boot with conflicting mid-cut description"),
    ]
    _normalize_subtypes(sample_prods)
    assert sample_prods[0].subtype == "Ankle boots"
    assert sample_prods[1].subtype == "Ankle boots"
    assert "conflicting" not in sample_prods[2].subtype.lower()
