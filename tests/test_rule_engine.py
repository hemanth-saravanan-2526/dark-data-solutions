"""Tests for Stage 3 pre-extractors, rule inheritance, and sample_data rule packs."""

from pathlib import Path

from darkdata_scraper.config import PACKAGE_ROOT
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.extraction.rule_engine import evaluate_rules, load_rules, register_extractor

FIXTURES = Path(__file__).parent / "fixtures"
RULES_DIR = PACKAGE_ROOT / "configs" / "rules"


def test_parse_and_evaluate_default_rules():
    html = (
        (FIXTURES / "pdp_default.html")
        .read_text(encoding="utf-8")
        .replace("{{PRODUCT_URL}}", "https://shop.example.com/products/jacket-1")
        .replace("{{PRODUCT_SLUG}}", "Jacket 1")
    )
    page = parse_html_page("https://shop.example.com/products/jacket-1", html)
    rules = load_rules()
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["product_name"] == "NordicPeak Insulated Parka - Jacket 1"
    assert fields["brand"] == "NordicPeak"
    assert fields["sku"] == "NP-2026-001"
    assert fields["url_slug"] == "jacket-1"
    assert fields["price"] == 189.95
    assert fields["currency"] == "EUR"
    assert fields["colour"] == "Black"
    assert fields["available_colours"] == ["Black", "Navy"]
    assert fields["rating"] == 4.6
    assert fields["review_count"] == 42
    assert fields["retailer_product_type"] == "Winter jacket"
    assert page.sizes == ["S", "M", "L", "XL"]
    assert page.breadcrumbs == ["Men", "Winter Jackets"]
    assert "Padding type=Warm padding" in page.kv_pairs
    assert "Fit=Regular" in page.kv_pairs
    assert page.duplicate_spec_keys == {"Length": ["Normal length", "28 cm (Size XL)"]}
    assert "Padding type" in page.composition
    assert any("74 cm" in m for m in page.measurements)
    assert "10,000 mm" in (page.dark_data["description_text"] or "")
    # Prose excludes nested bullets cleanly
    assert "Warmth rating" not in (page.dark_data["description_text"] or "")
    assert any("Warmth rating" in b for b in page.dark_data["product_bullets"])
    assert page.dark_data["spec_pdf_links"] == [
        "https://shop.example.com/manuals/nordicpeak-care-guide.pdf"
    ]
    assert len(page.dark_data["accordions"]) == 1


def test_apparel_outerwear_rule_pack_extends_default():
    html = (
        (FIXTURES / "pdp_default.html")
        .read_text(encoding="utf-8")
        .replace("{{PRODUCT_URL}}", "https://shop.example.com/products/jacket-1")
        .replace("{{PRODUCT_SLUG}}", "Jacket 1")
    )
    page = parse_html_page("https://shop.example.com/products/jacket-1", html)
    rules = load_rules(RULES_DIR / "apparel_outerwear.yaml")
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["product_name"] == "NordicPeak Insulated Parka - Jacket 1"
    assert "Warm padding" in (fields["warmth_and_insulation_evidence"] or "")
    assert "Fixed, drawstring" in (fields["hood_evidence"] or "")
    assert "74 cm" in (fields["length_evidence"] or "")
    assert "waterproof" in (fields["weather_protection_evidence"] or "").lower()


def test_bags_accessories_rule_pack_on_handbag_fixture():
    html = (FIXTURES / "pdp_handbag.html").read_text(encoding="utf-8")
    page = parse_html_page("https://shop.example.com/handbags/heritage-tote", html)
    rules = load_rules(RULES_DIR / "bags_accessories.yaml")
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["sku"] == "JL-BAG-904"
    assert fields["price"] == 195.0
    assert fields["currency"] == "GBP"
    assert fields["bag_type"] == "Tote"
    assert "H28 x W35 x D12cm" in (fields["dimensions_evidence"] or "")
    assert "13-inch laptop" in (fields["laptop_fit_evidence"] or "")
    assert "25cm" in (fields["strap_drop_evidence"] or "")


def test_custom_extractor_hook():
    @register_extractor("test_water_col")
    def _water_col(page):
        for b in page.dark_data.get("product_bullets", []):
            if "Water column:" in b:
                return b.split(":", 1)[1].strip()
        return None

    html = (FIXTURES / "pdp_default.html").read_text(encoding="utf-8")
    page = parse_html_page("https://shop.example.com/products/jacket-1", html)
    custom_rules = {
        "fields": {
            "water_column": {
                "required": True,
                "sources": [{"type": "custom", "name": "test_water_col"}],
                "transforms": ["strip"],
            }
        }
    }
    fields, missing = evaluate_rules(page, custom_rules)
    assert missing == []
    assert fields["water_column"] == "10,000 mm"


def test_schema_org_product_group_with_has_variant():
    html = """
    <html><head><script type="application/ld+json">
    {
      "@context": "https://schema.org/",
      "@type": "ProductGroup",
      "name": "Alpine Shell Jacket",
      "productGroupID": "ALP-001",
      "brand": {"@type": "Brand", "name": "AlpineCo"},
      "color": "black",
      "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.7, "reviewCount": 118},
      "hasVariant": [
        {"@type": "Product", "sku": "ALP-001-S", "offers": {"@type": "Offer", "price": "84.95", "priceCurrency": "EUR"}}
      ]
    }
    </script></head><body><h1>Alpine Shell Jacket</h1></body></html>
    """
    page = parse_html_page("https://shop.example.com/alpine-shell-alp-001.html", html)
    rules = load_rules(RULES_DIR / "apparel_outerwear.yaml")
    fields, missing = evaluate_rules(page, rules)
    assert missing == []
    assert fields["brand"] == "AlpineCo"
    assert fields["sku"] == "ALP-001"
    assert fields["price"] == 84.95
    assert fields["currency"] == "EUR"
    assert fields["colour"] == "black"
    assert fields["rating"] == 4.7
    assert fields["review_count"] == 118


def test_heading_list_specs_tabs_swatches_entities_and_fit_extraction():
    html = """
    <html>
      <head>
        <title>Long puffer coat | Twik | Simons</title>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org/",
          "@type": "Product",
          "name": "Long puffer coat",
          "category": "Puffers &amp; Down Jackets",
          "description": "Twik exclusive - Wind-resistant nylon - EcoElite&trade; water-repellent finish",
          "brand": {"@type": "Brand", "name": "Twik"},
          "sku": "11843-223263",
          "offers": {"@type": "Offer", "price": "149.95", "priceCurrency": "CAD"}
        }
        </script>
      </head>
      <body>
        <span class="price strike listPrice">Can$199.00</span>
        <span class="price salePrice">Can$149.95</span>
        <fieldset class="swatches_fieldset">
          <label class="label_color">Colour: <span></span></label>
          <label class="swatch swatch_active" title="Chocolate/Espresso"><input type="checkbox"/></label>
          <label class="swatch" title="Black"><input type="checkbox"/></label>
        </fieldset>
        <ul class="sizes">
          <li><span class="size-name">SMALL</span></li>
          <li><span class="size-name">MEDIUM</span></li>
        </ul>
        <p class="productSizeInPhoto-mention">The size of the item pictured is SMALL</p>
        <div class="productDescription">
          <b>Twik by Simons</b>
          <ul>
            <li>Rugged water-repellent Teflon EcoElite&trade; finish</li>
            <li>Warm polyester insulation</li>
            <li>Large, cozy hood</li>
          </ul>
        </div>
        <button id="button-panel-1" role="tab">Composition &amp; care</button>
        <button id="button-panel-2" role="tab">Shipping &amp; returns</button>
        <div id="panel-1" class="tab_content">
          <div class="compositionAndCare">
            <div class="compositionAndCare-composition">
              <span class="compositionAndCare-title">Composition</span>
              <div class="compositionAndCare-wrapper">
                <b>Shell</b><ul><li>90% reprocessed nylon</li><li>10% spandex</li></ul>
                <b>Lining</b><ul><li>100% recycled polyester</li></ul>
              </div>
            </div>
            <div class="compositionAndCare-care">
              <span class="compositionAndCare-title">Care Instructions</span>
              <div class="compositionAndCare-wrapper">
                <p>Machine Wash</p>
                <p>Do not bleach</p>
              </div>
            </div>
          </div>
        </div>
        <div id="panel-2" class="tab_content">
          <p>Free shipping and winter returns available.</p>
        </div>
      </body>
    </html>
    """
    page = parse_html_page("https://www.simons.ca/en/p/long-puffer--11843-223263", html)
    rules = load_rules(RULES_DIR / "apparel_outerwear.yaml")
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["retailer_product_type"] == "Puffers & Down Jackets"
    assert fields["original_price"] == 199.0
    assert fields["colour"] == "Chocolate/Espresso"
    assert fields["available_colours"] == ["Chocolate/Espresso", "Black"]
    assert fields["sizes"] == ["SMALL", "MEDIUM"]
    assert page.specifications["Shell"] == "90% reprocessed nylon, 10% spandex"
    assert page.specifications["Lining"] == "100% recycled polyester"
    assert page.specifications["Care Instructions"] == "Machine Wash; Do not bleach"
    assert "90% reprocessed nylon" in (fields["material_composition"] or "")
    assert "Machine Wash" in (fields["care_instructions"] or "")
    assert "The size of the item pictured is SMALL" in page.fit_and_sizing_notes
    assert "water-repellent" in (fields["weather_protection_evidence"] or "").lower()
    assert "hood" in (fields["hood_evidence"] or "").lower()
    assert "polyester insulation" in (fields["warmth_and_insulation_evidence"] or "").lower()
    # Shipping & returns tab must NOT pollute product evidence zones
    assert "Free shipping" not in (fields["occasion_and_season_evidence"] or "")


def test_embedded_product_state_json_pre_extractor_without_site_hardcoding():
    html = """
    <html>
      <head>
        <title>Freya flat ankle boot | Vagabond | Store</title>
        <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Freya flat ankle boot",
          "brand": {"@type": "Brand", "name": "Vagabond"},
          "sku": "210868967",
          "offers": {"@type": "Offer", "price": "160.00", "priceCurrency": "GBP"}
        }
        </script>
        <script>
          window.store = window.store || {};
          window.store.product = {
            "id": 210868967,
            "productType": {"id": 8589, "name": "Boots"},
            "description": "<strong>Boots</strong> by Vagabond<ul><li>Zip-side fastening</li><li>Round toe</li></ul>",
            "variants": [
              {"colour": "Black", "brandSize": "UK 4"},
              {"colour": "Dark Brown", "brandSize": "UK 5"}
            ]
          };
          window.store.details = {
            "sizeAndFit": "Sole height: 2.5cm",
            "careInfo": "Wipe clean only",
            "aboutMe": "Matte upper<br><br>Lining: 100% Textile, Sole: 100% Thermoplastic Polyurethane, Upper: 100% Leather."
          };
        </script>
      </head>
      <body><h1>Freya flat ankle boot</h1></body>
    </html>
    """
    page = parse_html_page("https://store.example.com/vagabond/freya-boot/prd/210868967", html)
    rules = load_rules(RULES_DIR / "apparel_outerwear.yaml")
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["retailer_product_type"] == "Boots"
    assert fields["available_colours"] == ["Black", "Dark Brown"]
    assert fields["sizes"] == ["UK 4", "UK 5"]
    assert page.specifications["Sole height"] == "2.5cm"
    assert page.specifications["Lining"] == "100% Textile"
    assert page.specifications["Sole"] == "100% Thermoplastic Polyurethane"
    assert page.specifications["Upper"] == "100% Leather"
    assert page.specifications["Care"] == "Wipe clean only"
    assert "Sole height: 2.5cm" in page.measurements
    assert "Wipe clean only" in (fields["care_instructions"] or "")
    assert "100% Leather" in (fields["material_composition"] or "")
    assert "Zip-side fastening" in page.dark_data["product_bullets"]


def test_image_object_unwrapping_broken_https_repair_and_brand_spec_fallback():
    """Fixes Best Buy raw ImageObject + 'https:/' bug and Bosch blank brand from spec table."""
    from darkdata_scraper.extraction.content_extractor import build_product_record
    from darkdata_scraper.extraction.transforms import transform_absolute_url

    assert (
        transform_absolute_url(
            {"@type": "ImageObject", "url": "https://pisces.bbystatic.com/watch.jpg"},
            base_url="https://www.bestbuy.com/site/watch/123.p",
        )
        == "https://pisces.bbystatic.com/watch.jpg"
    )
    assert (
        transform_absolute_url(
            "https://www.bestbuy.com/site/watch/123.p{'@type':'ImageObject','url':'https:/pisces.bbystatic.com/watch.jpg'}",
            base_url="https://www.bestbuy.com/site/watch/123.p",
        )
        == "https://pisces.bbystatic.com/watch.jpg"
    )
    assert (
        transform_absolute_url(
            {"@type": "ImageObject", "caption": "No url here"},
            base_url="https://www.bestbuy.com/site/watch/123.p",
        )
        is None
    )

    html = """
    <html>
      <head>
        <title>VISIMOW 18V Lawnmower</title>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "Product",
          "name": "VISIMOW 18V Robotic Lawnmower",
          "image": [{"@type": "ImageObject", "url": "https://pisces.bbystatic.com/image2/visimow.jpg"}],
          "offers": {"@type": "Offer", "price": "599.00", "priceCurrency": "GBP"}
        }
        </script>
      </head>
      <body>
        <h1>VISIMOW 18V Robotic Lawnmower</h1>
        <table><tr><th>Brand name</th><td>Bosch</td></tr></table>
      </body>
    </html>
    """
    url = "https://www.diy.example.com/departments/visimow/12345.prd"
    page = parse_html_page(url, html)
    rules = load_rules()
    fields, _ = evaluate_rules(page, rules)
    assert fields["primary_image_url"] == "https://pisces.bbystatic.com/image2/visimow.jpg"
    assert fields["brand"] == "Bosch"

    rec = build_product_record(
        url,
        {"html_path": "raw_html/test.html", "final_url": url},
        page,
        {**fields, "primary_image_url": "{'@type':'ImageObject'}", "brand": {"@type": "Brand", "name": "Bosch"}},
        [],
        {},
    )
    assert rec.primary_image_url == "https://pisces.bbystatic.com/image2/visimow.jpg"
    assert rec.brand == "Bosch"
