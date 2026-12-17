"""Tests for dynamic zero-hardcoding dashboard language detection & English translation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darkdata_scraper.config import LLMConfig, RunContext
from darkdata_scraper.phase2.approval_updater import apply_brand_approvals
from darkdata_scraper.phase2.dashboard_renderer import render_dashboard_html
from darkdata_scraper.phase2.metrics import compute_summary_metrics
from darkdata_scraper.phase2.models import (
    AfterAttributeState,
    AttributeSpec,
    AuditedProduct,
    BrandApprovalItem,
    CategorySchema,
    CompetitorAttributeScore,
    CompetitorBenchmarkSummary,
    DashboardDataset,
    DashboardMeta,
    ProductSearchRef,
    SearchQueryResult,
    SearchResultRow,
    TodayAttributeState,
)
from darkdata_scraper.phase2.translator import (
    detect_dataset_language,
    load_or_create_english_translation,
    translate_dashboard_dataset_to_english,
)
from darkdata_scraper.web.server import WebApp


def _make_spanish_dataset(run_id: str = "es-frigo-run") -> DashboardDataset:
    schema = CategorySchema(
        retailer_name="Tienda Ejemplo",
        domain="tiendaejemplo.es",
        category_name="Frigoríficos y neveras",
        currency_code="EUR",
        currency_symbol="€",
        detected_language="es",
        detected_language_name="Spanish",
        filter_attrs=[
            AttributeSpec(name="Marca", label="Marca", group="filter", multi_value=True),
        ],
        decision_attrs=[
            AttributeSpec(
                name="Ancho",
                label="Ancho del frigorífico (cm)",
                group="decision",
                allowed_values=["Menos de 60 cm", "De 60 a 70 cm"],
            ),
            AttributeSpec(
                name="Capacidad",
                label="Capacidad útil total (litros)",
                group="decision",
                allowed_values=["Menos de 250 L", "De 350 a menos de 450 L"],
            ),
        ],
    )
    products = [
        AuditedProduct(
            n=1,
            rank=1,
            seg="Best seller",
            brand="Bosch",
            name="Frigorífico combi Bosch Total No Frost",
            price=699.0,
            currency="EUR",
            url="https://www.tiendaejemplo.es/p/bosch-kgn36",
            col="Acero inoxidable",
            subtype="Frigorífico combi",
            description="Frigorífico combi de libre instalación con tecnología No Frost.",
            kv_pairs=["Ancho: 60 cm", "Capacidad útil: 368 L"],
            bullets=["Tecnología No Frost para evitar escarcha"],
            today={
                "Marca": TodayAttributeState(st="filter", ev="Filtro lateral: Bosch"),
                "Ancho": TodayAttributeState(st="page", ev="Ancho del producto: 60 cm"),
                "Capacidad": TodayAttributeState(st="na", ev=""),
            },
            after={
                "Marca": AfterAttributeState(v="Bosch", status="Confirmed", src="Filtro"),
                "Ancho": AfterAttributeState(v="De 60 a 70 cm", status="Added", src="Ficha técnica", ev="60 cm"),
                "Capacidad": AfterAttributeState(v="", status="Needs review", src="Sin confirmar", nba=True),
            },
            issues=["Falta capacidad en filtros"],
            fixes=[["Ancho", "Añadido desde la descripción de la ficha"]],
            sr=[ProductSearchRef(id="q1", q="frigorifico no frost ancho 60", attr="Ancho", rel=True, pos=None, after_found=True)],
        )
    ]
    queries = [
        SearchQueryResult(
            id="q1",
            attr="Ancho",
            q="frigorifico no frost ancho 60",
            kind="Detailed",
            rows=[SearchResultRow(rank=1, product_name="Frigorífico mini", verdict="W", why="Ancho distinto", pilot_n=None)],
            rel=[1],
            pos={"1": None},
            after_found=[1],
            reason="El filtro ancho no está indexado",
            simulated=False,
        )
    ]
    queue = [
        BrandApprovalItem(
            product_n=1,
            brand="Bosch",
            product_name="Frigorífico combi Bosch Total No Frost",
            attribute="Capacidad",
            action_type="missing_value",
            current_page_evidence="Capacidad útil: 368 L",
            reason="Confirmar banda de capacidad exacta",
            url="https://www.tiendaejemplo.es/p/bosch-kgn36",
        )
    ]
    sm = compute_summary_metrics(schema, products, queries)
    return DashboardDataset(
        meta=DashboardMeta(
            run_id=run_id,
            retailer_name="Tienda Ejemplo",
            domain="tiendaejemplo.es",
            category_name="Frigoríficos y neveras",
            input_url="https://www.tiendaejemplo.es/frigorificos/",
            captured_date="17 Dec 2026",
            sample_size=1,
            total_catalog_products=147,
            currency_code="EUR",
            currency_symbol="€",
            detected_language="es",
            detected_language_name="Spanish",
            search_mode="live",
            model_used="gpt-6-luna",
            generated_at="2026-12-17T04:00:00+00:00",
        ),
        schema=schema,
        products=products,
        queries=queries,
        key_findings=["El 100% de las fichas requiere mejoras de filtros."],
        listing_issues=["Pocos filtros técnicos en la categoría."],
        brand_approval_queue=queue,
        summary_metrics=sm,
        competitor_benchmark=CompetitorBenchmarkSummary(
            competitor_count=5,
            checked_count=5,
            market="España",
            category_label="Frigoríficos",
            checked_date="17 Dec 2026",
            attributes=[CompetitorAttributeScore(attribute="Ancho", yes=5, checked=5)],
        ),
    )


def test_detect_dataset_language_zero_hardcoding():
    ds = _make_spanish_dataset()
    raw = ds.model_dump(by_alias=True)
    # Remove explicit detected_language to simulate legacy saved runs
    raw["meta"]["detected_language"] = None
    raw["meta"]["detected_language_name"] = None
    code, name = detect_dataset_language(raw)
    assert code == "es"
    assert name == "Spanish"

    en_raw = {
        "meta": {"category_name": "Women's Ankle Boots"},
        "schema": {
            "filter_attrs": [{"name": "Brand", "label": "Brand", "allowed_values": []}],
            "decision_attrs": [{"name": "Heel height", "label": "Heel height", "allowed_values": ["Flat", "Mid heel"]}],
        },
        "products": [{"name": "Leather ankle boots for women with side zip", "subtype": "Chelsea boots"}],
        "queries": [{"q": "waterproof leather boots with flat heel"}],
    }
    assert detect_dataset_language(en_raw) == ("en", "English")


def test_translate_dashboard_preserves_keys_caches_and_invalidates_on_approvals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    run_id = "es-frigo-run"
    runs_root = tmp_path / "runs"
    run_ctx = RunContext(run_id=run_id, runs_root=runs_root)
    run_ctx.ensure_dirs()
    ds = _make_spanish_dataset(run_id=run_id)
    run_ctx.dashboard_data_path.write_text(ds.model_dump_json(indent=2, by_alias=True), encoding="utf-8")

    # Mock LLM translation call
    llm_calls = 0

    class _FakeLLMClient:
        config = LLMConfig(api_key="test-key", model="gpt-6-luna")

        def call_json(self, system_prompt, user_payload, **kwargs):
            nonlocal llm_calls
            llm_calls += 1
            strings = user_payload["strings"]
            translated = {}
            for sid, src in strings.items():
                translated[sid] = (
                    src.replace("Frigoríficos y neveras", "Refrigerators & Freezers")
                    .replace("Ancho del frigorífico (cm)", "Fridge width (cm)")
                    .replace("Capacidad útil total (litros)", "Total usable capacity (liters)")
                    .replace("Menos de 60 cm", "Under 60 cm")
                    .replace("Frigorífico combi Bosch Total No Frost", "Bosch Total No Frost Combi Fridge")
                    .replace("Confirmar banda de capacidad exacta", "Confirm exact capacity band")
                )
                if translated[sid] == src:
                    translated[sid] = f"EN: {src}"
            return {"translations": translated}

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        "darkdata_scraper.phase2.translator.Phase2LLMClient",
        lambda cfg, tracker=None: _FakeLLMClient(),
    )

    # Mock call_phase2_json to invoke client.call_json cleanly
    monkeypatch.setattr(
        "darkdata_scraper.phase2.translator.call_phase2_json",
        lambda client, sys_p, user_p, **kw: client.call_json(sys_p, user_p, **kw),
    )

    app = WebApp(runs_root=runs_root, require_auth=False)

    # 1. GET dashboard-data detects non-English language & reports not translated yet
    st_get, _, body_get, _ = app.handle_get(f"/api/runs/{run_id}/dashboard-data")
    assert st_get == 200
    meta_get = json.loads(body_get)["meta"]
    assert meta_get["detected_language"] == "es"
    assert meta_get["has_english_translation"] is False

    # 2. First POST /translate invokes LLM once and caches dashboard_data_en.json
    st_tr1, _, body_tr1, _ = app.handle_post(f"/api/runs/{run_id}/translate", b"{}")
    assert st_tr1 == 200
    assert llm_calls == 1
    assert run_ctx.dashboard_data_en_path.exists()
    tr1 = json.loads(body_tr1)
    assert tr1["meta"]["category_name"] == "Refrigerators & Freezers"
    assert tr1["meta"]["has_english_translation"] is True
    # Canonical attribute keys MUST stay untouched while labels are translated
    dec_names = [a["name"] for a in tr1["schema"]["decision_attrs"]]
    dec_labels = [a["label"] for a in tr1["schema"]["decision_attrs"]]
    assert dec_names == ["Ancho", "Capacidad"]
    assert dec_labels == ["Fridge width (cm)", "Total usable capacity (liters)"]
    assert tr1["brand_approval_queue"][0]["attribute"] == "Capacidad"
    assert tr1["brand_approval_queue"][0]["reason"] == "Confirm exact capacity band"
    assert "Ancho" in tr1["products"][0]["after"]
    assert tr1["products"][0]["name"] == "Bosch Total No Frost Combi Fridge"

    # 3. Second POST /translate serves disk cache with ZERO additional LLM calls
    st_tr2, _, body_tr2, _ = app.handle_post(f"/api/runs/{run_id}/translate", b"{}")
    assert st_tr2 == 200
    assert llm_calls == 1
    assert json.loads(body_tr2)["meta"]["category_name"] == "Refrigerators & Freezers"

    # 4. Standalone HTML embeds window.DASHBOARD_DATA_EN cleanly
    en_ds = load_or_create_english_translation(run_ctx)
    html_out = render_dashboard_html(ds, run_ctx.dashboard_html_path, en_dataset=en_ds)
    html_txt = html_out.read_text(encoding="utf-8")
    assert "window.DASHBOARD_DATA_EN = {" in html_txt
    assert "Fridge width (cm)" in html_txt

    # 5. Applying a Review approval invalidates dashboard_data_en.json so stale cache is cleared
    apply_brand_approvals(
        run_ctx,
        [{"product_n": 1, "attribute": "Capacidad", "value": "De 350 a menos de 450 L", "status": "approved"}],
        refresh_workbooks_async=False,
    )
    assert not run_ctx.dashboard_data_en_path.exists()
