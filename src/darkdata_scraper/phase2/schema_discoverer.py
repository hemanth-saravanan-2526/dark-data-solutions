"""Dynamic Category & Shopper Attribute Schema discovery from Phase 1 artifacts."""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlparse

from darkdata_scraper.config import domain_key_from_url
from darkdata_scraper.phase2.llm_client import Phase2LLMClient, call_phase2_json, resolve_brain_model
from darkdata_scraper.phase2.models import AttributeSpec, CategorySchema

_NON_ATTRIBUTE_FILTER_NAMES = frozenset(
    {
        "price",
        "price range",
        "discount",
        "sale",
        "rating",
        "ratings",
        "review",
        "reviews",
        "sort",
        "sort by",
        "availability",
        "stock",
    }
)

_CURRENCY_SYMBOLS = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "Can$",
    "AUD": "A$",
    "INR": "₹",
}


def currency_symbol_for(code: str | None) -> str:
    if not code:
        return "$"
    return _CURRENCY_SYMBOLS.get(code.strip().upper(), code.strip().upper() + " ")


def _guess_retailer_name(domain: str) -> str:
    base = domain.split(".")[0] if domain else "Retailer"
    return re.sub(r"[-_]+", " ", base).strip().title() or "Retailer"


def _default_search_template(domain: str, input_url: str) -> str:
    parsed = urlparse(input_url)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or domain
    return f"{scheme}://{netloc}/search?q={{q}}"


_SCHEMA_SYSTEM_PROMPT = """You are an e-commerce merchandising & dark-data architect.
Given a retailer category URL, the Page-1 shopper filters captured from the listing, and 6 representative scraped Product Detail Page records, identify the dynamic attribute audit schema for this category.

Return ONLY a valid JSON object matching this exact schema:
{
  "retailer_name": "Brand/Retailer display name, e.g. Simons or Zalando",
  "category_name": "Clean category name, e.g. Women's Coats & Jackets or Handbags",
  "detected_language": "ISO 639-1 2-letter language code of the storefront catalog text, e.g. en, es, de, fr, it, pt",
  "detected_language_name": "English name of that language, e.g. English, Spanish, German, French",
  "search_url_template": "URL template with {q} placeholder for live keyword search if inferable, e.g. https://www.simons.ca/en/search--search?query={q} or https://www.zalando.ie/men/?q={q}",
  "filter_attrs": [
    {
      "name": "Short attribute name (e.g. Brand, Colour, Size, Material)",
      "label": "Display label (usually same as name)",
      "allowed_values": [],
      "multi_value": true,
      "applicability_note": null
    }
  ],
  "decision_attrs": [
    {
      "name": "Short attribute name shoppers actually decide on that is NOT reliably filterable today (e.g. Warmth, Weather protection, Hood, Length, Insulation, Closure, Fit, Season, Occasion, Size band, Laptop fit)",
      "label": "Display label (e.g. Season / fabric weight)",
      "allowed_values": ["Ordered canonical taxonomy values from lowest to highest or most common, e.g. Light, Mid, High, Extreme"],
      "multi_value": false,
      "applicability_note": "Optional note if attribute applies only to certain subtypes, else null"
    }
  ]
}

Rules:
- Include 3 to 5 `filter_attrs` corresponding to real baseline product-attribute filters present in the category (such as Brand, Colour, Size, Material, Product type) — strictly grounded in `listing_filters` or well-populated PDP fields. NEVER include transactional/sort/review facets (`Price`, `Discount`, `Sale`, `Rating`, `Reviews`, `Sort`) in `filter_attrs` or `decision_attrs`.
- Include 3 to 5 high-impact `decision_attrs` tailored specifically to THIS category and its scraped attributes/dark data.
- Never repeat the same attribute name in both `filter_attrs` and `decision_attrs`.
- Every `decision_attr` MUST define 2 to 8 clear canonical `allowed_values` (never include 'Need brand approval' or 'Not applicable' in allowed_values)."""


def _field_populated_ratio(products: list[dict[str, Any]], attr_name: str) -> float | None:
    """Estimate fraction of scraped products with data for common baseline filter_attrs (when unscraped)."""
    if not products:
        return None
    low = attr_name.strip().lower()
    total = len(products)
    if low == "brand":
        return sum(1 for p in products if p.get("brand")) / total
    if low in {"colour", "color"}:
        return sum(1 for p in products if p.get("colour") or p.get("available_colours")) / total
    if "size" in low:
        return sum(1 for p in products if p.get("sizes")) / total
    if "material" in low or "composition" in low or "fabric" in low:
        return sum(
            1
            for p in products
            if (p.get("extracted_fields") or {}).get("material_composition") or p.get("composition")
        ) / total
    if "product type" in low or low in {"type", "category", "style"}:
        return sum(1 for p in products if p.get("retailer_product_type")) / total
    if low == "fit":
        return sum(
            1
            for p in products
            if p.get("fit_and_sizing_notes") or (p.get("extracted_fields") or {}).get("fit_info")
        ) / total
    return None


def discover_category_schema(
    products: list[dict[str, Any]],
    listing_filters: list[dict[str, Any]],
    input_url: str,
    llm_client: Phase2LLMClient,
    on_event: Callable[[str], None] | None = None,
) -> CategorySchema:
    """Infer retailer, category, existing filters, and shopper decision attributes."""
    if on_event:
        on_event("Discovering category schema & shopper decision attributes...")

    domain = domain_key_from_url(input_url)
    currency_code = "USD"
    for p in products:
        if p.get("currency"):
            currency_code = str(p["currency"]).strip().upper()
            break
    currency_sym = currency_symbol_for(currency_code)

    # Select up to 6 diverse sample products (first 3 best sellers + 3 long tail)
    sample_indices: list[int] = []
    if len(products) <= 6:
        sample_indices = list(range(len(products)))
    else:
        sample_indices = [0, 1, 2, len(products) // 2, len(products) - 2, len(products) - 1]
    sample_compact = [
        {
            "product_name": products[i].get("product_name") or products[i].get("title"),
            "brand": products[i].get("brand"),
            "retailer_product_type": products[i].get("retailer_product_type"),
            "colour": products[i].get("colour"),
            "sizes": products[i].get("sizes", [])[:8],
            "kv_pairs": products[i].get("kv_pairs", [])[:15],
            "bullets": ((products[i].get("dark_data") or {}).get("product_bullets") or [])[:5],
            "description": (products[i].get("description") or "")[:300],
            "measurements": (products[i].get("measurements") or [])[:5],
            "fit_and_sizing_notes": (products[i].get("fit_and_sizing_notes") or [])[:3],
        }
        for i in sample_indices
    ]

    raw = call_phase2_json(
        llm_client,
        _SCHEMA_SYSTEM_PROMPT,
        {
            "input_url": input_url,
            "domain": domain,
            "listing_filters": [
                {"name": f.get("name"), "sample_options": (f.get("options") or [])[:10]}
                for f in listing_filters
            ],
            "sample_products": sample_compact,
        },
        step_key="dark_data_detection",
        operation="schema_discovery",
        model_override=resolve_brain_model(llm_client),
    )

    seen_names: set[str] = set()
    filter_specs: list[AttributeSpec] = []
    has_scraped_filters = bool(listing_filters)
    for item in raw.get("filter_attrs") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in seen_names or name.lower() in _NON_ATTRIBUTE_FILTER_NAMES:
            continue
        if not has_scraped_filters:
            pop_ratio = _field_populated_ratio(products, name)
            if pop_ratio is not None and pop_ratio < 0.15:
                continue
        seen_names.add(name.lower())
        filter_specs.append(
            AttributeSpec(
                name=name,
                label=str(item.get("label") or name).strip(),
                group="filter",
                allowed_values=[str(v).strip() for v in (item.get("allowed_values") or []) if str(v).strip()],
                multi_value=bool(item.get("multi_value", True)),
                applicability_note=item.get("applicability_note"),
            )
        )

    if not filter_specs:
        for fallback_name in ("Brand", "Colour", "Size"):
            seen_names.add(fallback_name.lower())
            filter_specs.append(
                AttributeSpec(name=fallback_name, label=fallback_name, group="filter", multi_value=True)
            )

    decision_specs: list[AttributeSpec] = []
    for item in raw.get("decision_attrs") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in seen_names or name.lower() in _NON_ATTRIBUTE_FILTER_NAMES:
            continue
        seen_names.add(name.lower())
        vals = [
            str(v).strip()
            for v in (item.get("allowed_values") or [])
            if str(v).strip() and str(v).strip().lower() not in {"need brand approval", "not applicable"}
        ]
        decision_specs.append(
            AttributeSpec(
                name=name,
                label=str(item.get("label") or name).strip(),
                group="decision",
                allowed_values=vals or ["Yes", "No"],
                multi_value=bool(item.get("multi_value", False)),
                applicability_note=item.get("applicability_note"),
            )
        )
        if len(decision_specs) >= 6:
            break

    if not decision_specs:
        decision_specs = [
            AttributeSpec(name="Material Grade", label="Material Grade", group="decision", allowed_values=["Standard", "Technical", "Natural"]),
            AttributeSpec(name="Occasion", label="Occasion", group="decision", allowed_values=["Everyday", "Work", "Outdoor", "Formal"]),
        ]

    search_tpl = raw.get("search_url_template")
    if not isinstance(search_tpl, str) or "{q}" not in search_tpl:
        search_tpl = _default_search_template(domain, input_url)

    raw_lang_code = str(raw.get("detected_language") or "en").strip().lower()
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", raw_lang_code):
        raw_lang_code = "en"
    else:
        raw_lang_code = raw_lang_code.split("-", 1)[0]
    raw_lang_name = str(raw.get("detected_language_name") or "").strip() or (
        "English" if raw_lang_code == "en" else raw_lang_code.upper()
    )

    return CategorySchema(
        retailer_name=str(raw.get("retailer_name") or _guess_retailer_name(domain)).strip(),
        domain=domain,
        category_name=str(raw.get("category_name") or "Product Catalog").strip(),
        currency_code=currency_code,
        currency_symbol=currency_sym,
        detected_language=raw_lang_code,
        detected_language_name=raw_lang_name,
        search_url_template=search_tpl,
        filter_attrs=filter_specs[:5],
        decision_attrs=decision_specs,
    )
