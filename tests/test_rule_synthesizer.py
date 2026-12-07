"""Tests for Hybrid Layer 1 + Layer 2 LLM Rule Synthesizer and site overrides."""

from __future__ import annotations

import json
from pathlib import Path

import responses

from darkdata_scraper.config import (
    PACKAGE_ROOT,
    LLMConfig,
    RunContext,
    load_local_env,
)
from darkdata_scraper.extraction.content_extractor import extract_run_contents
from darkdata_scraper.extraction.pre_extractors import parse_html_page
from darkdata_scraper.extraction.rule_engine import (
    apply_site_kv_rules,
    evaluate_rules,
    load_rules,
)
from darkdata_scraper.extraction.rule_synthesizer import (
    prune_html_for_llm,
    should_synthesize,
    validate_and_sanitize_override,
)
from darkdata_scraper.models import ExtractionQAReport

RULES_DIR = PACKAGE_ROOT / "configs" / "rules"

_CUSTOM_STOREFRONT_HTML = """
<!doctype html>
<html>
  <head>
    <title>StormParka Pro | TrailGear</title>
    <script id="productState" type="application/json">
      {
        "product": {
          "title": "StormParka Pro",
          "brand": "TrailGear",
          "sku": "TG-8801",
          "pricing": {"amount": 245.0, "currency": "USD"},
          "activeColor": "Forest Moss"
        }
      }
    </script>
  </head>
  <body>
    <header><nav><a href="/cart">Cart</a><div class="spec-line"><span class="k">Ignore</span><span class="v">Nav</span></div></nav></header>
    <main>
      <div class="hero">
        <span class="hero-title">StormParka Pro</span>
        <span class="hero-price">$245.00</span>
      </div>
      <div class="size-pills">
        <span class="pill">S</span>
        <span class="pill">M</span>
        <span class="pill">L</span>
      </div>
      <div class="custom-specs">
        <div class="spec-line"><span class="k">Shell Fabric</span><span class="v">100% Recycled Ripstop Nylon</span></div>
        <div class="spec-line"><span class="k">Waterproofing</span><span class="v">20,000 mm breathable membrane</span></div>
        <div class="spec-line"><span class="k">Care</span><span class="v">Machine wash cold, line dry</span></div>
      </div>
    </main>
    <footer><p>Footer links</p></footer>
  </body>
</html>
"""


def test_load_local_env_and_llm_config(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        'OPENAI_API_KEY="sk-test-secret"\nOPENAI_MODEL=gpt-6-luna\nLLM_AUTO_SYNTHESIZE=true\n',
        encoding="utf-8",
    )
    load_local_env(env_file)
    cfg = LLMConfig()
    assert cfg.configured is True
    assert cfg.api_key == "sk-test-secret"
    assert cfg.model == "gpt-6-luna"
    assert cfg.reasoning_effort == "medium"
    assert cfg.auto_synthesize is True

    # Blank key keeps configured=False
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    assert LLMConfig().configured is False


def test_prune_html_strips_chrome_and_preserves_scripts():
    pruned = prune_html_for_llm(_CUSTOM_STOREFRONT_HTML)
    assert "<nav" not in pruned["dom_html"].lower()
    assert "<footer" not in pruned["dom_html"].lower()
    assert 'class="spec-line"' in pruned["dom_html"] or "spec-line" in pruned["dom_html"]
    assert any(s["id"] == "productState" for s in pruned["data_scripts"])


def test_rule_engine_new_sources_and_site_override_merge(tmp_path: Path):
    override_path = tmp_path / "customstore.example.com.yaml"
    override_path.write_text(
        """
spec_kv_rules:
  - container: ".custom-specs .spec-line"
    key_selector: ".k"
    value_selector: ".v"
fields:
  product_name:
    sources:
      - { type: script_json, script_id: "productState", path: "product.title" }
  price:
    sources:
      - { type: script_json, script_id: "productState", path: "product.pricing.amount" }
  currency:
    sources:
      - { type: script_json, script_id: "productState", path: "product.pricing.currency" }
  brand:
    sources:
      - { type: script_json, script_id: "productState", path: "product.brand" }
  sku:
    sources:
      - { type: script_json, script_id: "productState", path: "product.sku" }
  colour:
    sources:
      - { type: script_json, script_id: "productState", path: "product.activeColor" }
  sizes:
    sources:
      - { type: css_all, selector: ".size-pills .pill" }
""",
        encoding="utf-8",
    )

    rules = load_rules(RULES_DIR / "apparel_outerwear.yaml", site_override_path=override_path)
    page = parse_html_page("https://customstore.example.com/p/storm-parka", _CUSTOM_STOREFRONT_HTML)
    apply_site_kv_rules(page, rules)
    fields, missing = evaluate_rules(page, rules)

    assert missing == []
    assert fields["product_name"] == "StormParka Pro"
    assert fields["brand"] == "TrailGear"
    assert fields["sku"] == "TG-8801"
    assert fields["price"] == 245.0
    assert fields["currency"] == "USD"
    assert fields["colour"] == "Forest Moss"
    assert fields["sizes"] == ["S", "M", "L"]
    assert page.specifications["Shell Fabric"] == "100% Recycled Ripstop Nylon"
    assert "Ignore" not in page.specifications
    assert "100% Recycled Ripstop Nylon" in (fields["material_composition"] or "")
    assert "Machine wash cold" in (fields["care_instructions"] or "")


def test_validate_and_sanitize_override_blocks_custom_and_bad_selectors():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup("<html><body><div class='ok'>Hi</div></body></html>", "lxml")
    sanitized = validate_and_sanitize_override(
        {
            "notes": "blocked unsafe hook",
            "fields": {
                "product_name": {
                    "sources": [
                        {"type": "custom", "name": "evil_hook"},
                        {"type": "css", "selector": "div[[[bad"},
                        {"type": "css", "selector": ".ok"},
                    ],
                    "transforms": ["strip", "unknown_transform"],
                }
            },
        },
        [soup],
    )
    assert sanitized["fields"]["product_name"]["sources"] == [{"type": "css", "selector": ".ok"}]
    assert sanitized["fields"]["product_name"]["transforms"] == ["strip"]


def test_should_synthesize_thresholds():
    qa_good = ExtractionQAReport(
        total_pages=25,
        pages_with_missing_required=0,
        field_fill_rates_pct={
            "product_name": 100.0,
            "price": 100.0,
            "colour": 100.0,
            "sizes": 100.0,
            "material_composition": 100.0,
            "care_instructions": 100.0,
            "specifications": 100.0,
            "description": 100.0,
        },
    )
    assert should_synthesize(qa_good) is False

    qa_no_specs = ExtractionQAReport(
        total_pages=25,
        pages_with_missing_required=0,
        field_fill_rates_pct={"product_name": 100.0, "price": 100.0, "specifications": 0.0},
    )
    assert should_synthesize(qa_no_specs) is True


@responses.activate
def test_hybrid_synthesis_end_to_end_and_cache_reuse(tmp_path: Path):
    run_ctx = RunContext(run_id="hybrid-e2e", runs_root=tmp_path / "runs")
    run_ctx.ensure_dirs()
    html_file = run_ctx.raw_html_dir / "item1.html"
    html_file.write_text(_CUSTOM_STOREFRONT_HTML, encoding="utf-8")
    pdp_url = "https://www.trailgear.example.com/p/storm-parka"
    run_ctx.fetch_manifest_path.write_text(
        json.dumps(
            {
                "url": pdp_url,
                "ok": True,
                "agent_result": "success",
                "html_path": "raw_html/item1.html",
                "timestamp": "2026-11-27T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    site_rules_dir = tmp_path / "site_rules"

    # Without API key: skips cleanly without failing extraction
    qa_no_key = extract_run_contents(
        run_ctx,
        rules_path=RULES_DIR / "apparel_outerwear.yaml",
        auto_synthesize=True,
        site_rules_dir=site_rules_dir,
        llm_config=LLMConfig(api_key=""),
    )
    assert qa_no_key.llm_synthesis_status == "skipped_no_api_key"
    assert qa_no_key.pages_with_missing_required == 1

    # Mock OpenAI gpt-6-luna synthesis endpoint (only 1 call expected across both runs)
    llm_rule_payload = {
        "notes": "Extracts TrailGear custom spec lines, script JSON state, and size pills",
        "spec_kv_rules": [
            {
                "container": ".custom-specs .spec-line",
                "key_selector": ".k",
                "value_selector": ".v",
            }
        ],
        "fields": {
            "product_name": {
                "sources": [{"type": "script_json", "script_id": "productState", "path": "product.title"}]
            },
            "price": {
                "sources": [{"type": "script_json", "script_id": "productState", "path": "product.pricing.amount"}]
            },
            "currency": {
                "sources": [{"type": "script_json", "script_id": "productState", "path": "product.pricing.currency"}]
            },
            "brand": {
                "sources": [{"type": "script_json", "script_id": "productState", "path": "product.brand"}]
            },
            "colour": {
                "sources": [{"type": "script_json", "script_id": "productState", "path": "product.activeColor"}]
            },
            "sizes": {"sources": [{"type": "css_all", "selector": ".size-pills .pill"}]},
        },
    }
    responses.add(
        responses.POST,
        "https://api.openai.com/v1/chat/completions",
        json={"choices": [{"message": {"content": json.dumps(llm_rule_payload)}}]},
        status=200,
    )

    qa_synth = extract_run_contents(
        run_ctx,
        rules_path=RULES_DIR / "apparel_outerwear.yaml",
        auto_synthesize=True,
        site_rules_dir=site_rules_dir,
        llm_config=LLMConfig(api_key="sk-mock-key", model="gpt-6-luna"),
    )
    assert len(responses.calls) == 1
    req_body = json.loads(responses.calls[0].request.body)
    assert req_body["model"] == "gpt-6-luna"
    assert req_body["reasoning_effort"] == "medium"

    cached_yaml = site_rules_dir / "trailgear.example.com.yaml"
    assert cached_yaml.exists()
    assert qa_synth.llm_synthesis_status == "synthesized"
    assert qa_synth.site_rules_used == "trailgear.example.com.yaml"
    assert qa_synth.pages_with_missing_required == 0
    assert qa_synth.field_fill_rates_pct["specifications"] == 100.0
    assert qa_synth.field_fill_rates_pct["sizes"] == 100.0
    assert qa_synth.field_fill_rates_pct["material_composition"] == 100.0

    # Second run on same domain reuses cached YAML with 0 LLM API calls
    qa_cached = extract_run_contents(
        run_ctx,
        rules_path=RULES_DIR / "apparel_outerwear.yaml",
        auto_synthesize=True,
        site_rules_dir=site_rules_dir,
        llm_config=LLMConfig(api_key="sk-mock-key", model="gpt-6-luna"),
    )
    assert len(responses.calls) == 1
    assert qa_cached.llm_synthesis_status == "cached_override"
    assert qa_cached.site_rules_used == "trailgear.example.com.yaml"


def test_sanitizer_blocks_non_kv_specifications_and_coerces_list_safely(tmp_path: Path):
    from darkdata_scraper.extraction.content_extractor import build_product_record

    # 1. validate_and_sanitize_override drops css_all / css for specifications
    soup = parse_html_page("https://shop.example.com/prd/1", "<html><body><ul><li>Zip fastening</li></ul></body></html>").soup
    sanitized = validate_and_sanitize_override(
        {
            "notes": "bad spec list",
            "spec_kv_rules": [],
            "fields": {
                "specifications": {"sources": [{"type": "css_all", "selector": "ul li"}]},
                "sizes": {"sources": [{"type": "css_all", "selector": "ul li"}]},
            },
        },
        [soup],
    )
    assert "specifications" not in sanitized["fields"]
    assert "sizes" in sanitized["fields"]

    # 2. Even if an older/hand-edited rule passes list[str] into specifications, build_product_record coerces safely
    page = parse_html_page(
        "https://shop.example.com/prd/1",
        "<html><head><title>Boot | Shop</title></head><body><h1>Boot</h1></body></html>",
    )
    rec = build_product_record(
        "https://shop.example.com/prd/1",
        {"html_path": "raw_html/001.html", "final_url": "https://shop.example.com/prd/1"},
        page,
        {
            "product_name": "Boot",
            "specifications": ["Heel Height: Low block heel", "Zip-side fastening", "Round toe"],
        },
        [],
        {"sample_index": 1},
    )
    assert rec.specifications == {"Heel Height": "Low block heel"}
    assert "Zip-side fastening" in rec.dark_data["product_bullets"]
    assert "Round toe" in rec.dark_data["product_bullets"]
    assert "Heel Height=Low block heel" in rec.kv_pairs


def test_prune_preserves_late_script_details_and_blocks_brittle_text_xpaths():
    big_padding = '"filler": "' + ("x" * 5200) + '",'
    late_script_html = (
        '<html><body><script id="appState">window.__STATE__ = {"sku":"123",'
        + big_padding
        + '"sizeAndFit":"Heel height: 5cm","careInfo":"Wipe clean","aboutMe":"Upper: 100% Leather"};</script>'
        '<div data-testid="specs">Details</div></body></html>'
    )
    pruned = prune_html_for_llm(late_script_html)
    joined = " ".join(s["snippet"] for s in pruned["data_scripts"])
    assert "sizeAndFit" in joined
    assert "careInfo" in joined
    assert "aboutMe" in joined

    soup = parse_html_page("https://shop.example.com/prd/1", late_script_html).soup
    sanitized = validate_and_sanitize_override(
        {
            "notes": "reject brittle text xpath",
            "fields": {
                "care_instructions": {
                    "sources": [
                        {"type": "xpath", "expr": '//div[contains(normalize-space(text()), "Treat with")][1]'},
                        {"type": "xpath", "expr": '//div[@data-testid="specs"]'},
                    ]
                }
            },
        },
        [soup],
    )
    kept_exprs = [s["expr"] for s in sanitized["fields"]["care_instructions"]["sources"]]
    assert kept_exprs == ['//div[@data-testid="specs"]']


def test_numeric_price_sanitizes_parse_currency_to_parse_float_and_qa_rejects_currency_code(tmp_path: Path):
    """parse_currency on numeric price fields must be converted to parse_float, and QA must never count 'GBP' as filled."""
    from darkdata_scraper.extraction.content_extractor import build_product_record
    from darkdata_scraper.extraction.exporters import build_qa_report

    soup = parse_html_page(
        "https://shop.example.com/prd/1",
        "<html><body><span data-testid='current-price'>£48.00</span></body></html>",
    ).soup
    sanitized = validate_and_sanitize_override(
        {
            "notes": "bad price transform",
            "fields": {
                "price": {
                    "sources": [{"type": "css", "selector": "[data-testid='current-price']"}],
                    "transforms": ["strip", "parse_currency"],
                },
                "original_price": {
                    "sources": [{"type": "css", "selector": "[data-testid='previous-price']"}],
                    "transforms": ["parse_currency"],
                },
                "currency": {
                    "sources": [{"type": "css", "selector": "[data-testid='current-price']"}],
                    "transforms": ["parse_currency", "parse_float"],
                },
            },
        },
        [soup],
    )
    assert sanitized["fields"]["price"]["transforms"] == ["strip", "parse_float"]
    assert sanitized["fields"]["original_price"]["transforms"] == ["parse_float"]
    assert sanitized["fields"]["currency"]["transforms"] == ["parse_currency"]

    # Default LLMConfig routes brain synthesis to gpt-6.2-sol while explicit LLMConfig(model=...) preserves override
    default_cfg = LLMConfig(api_key="sk-test")
    assert default_cfg.effective_phase2_model == "gpt-6-luna"
    assert default_cfg.effective_brain_model == "gpt-6.2-sol"
    override_cfg = LLMConfig(api_key="sk-test", model="gpt-6-luna")
    assert override_cfg.effective_brain_model == "gpt-6-luna"

    # QA report must report 0% filled when price is non-numeric ("GBP") vs 100% when numeric (48.0)
    page = parse_html_page("https://shop.example.com/prd/1", "<html><body><h1>Boot</h1></body></html>")
    rec_bad = build_product_record(
        "https://shop.example.com/prd/1",
        {"html_path": "raw_html/1.html", "final_url": "https://shop.example.com/prd/1"},
        page,
        {"product_name": "Boot", "price": "GBP"},
        [],
        {"sample_index": 1},
    )
    assert rec_bad.price is None
    qa_bad = build_qa_report([rec_bad], ["product_name", "price"])
    assert qa_bad.field_fill_counts["price"] == 0
    assert qa_bad.field_fill_rates_pct["price"] == 0.0
    assert "price" in qa_bad.missing_required_by_url["https://shop.example.com/prd/1"]

    rec_ok = build_product_record(
        "https://shop.example.com/prd/2",
        {"html_path": "raw_html/2.html", "final_url": "https://shop.example.com/prd/2"},
        page,
        {"product_name": "Boot 2", "price": 48.0},
        [],
        {"sample_index": 2},
    )
    assert rec_ok.price == 48.0
    qa_mix = build_qa_report([rec_bad, rec_ok], ["product_name", "price"])
    assert qa_mix.field_fill_counts["price"] == 1
    assert qa_mix.field_fill_rates_pct["price"] == 50.0
