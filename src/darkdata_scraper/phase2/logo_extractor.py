"""Dynamic website logo extraction and local caching from scraped HTML snapshots."""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag

from darkdata_scraper.config import RunContext
from darkdata_scraper.security import sanitize_svg_bytes, validate_public_http_url

_IMAGE_EXT_BY_CTYPE = {
    "image/png": "png",
    "image/svg+xml": "svg",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/x-icon": "ico",
    "image/vnd.microsoft.icon": "ico",
}


def _read_html(path: Path) -> str:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as gz:
            return gz.read()
    return path.read_text(encoding="utf-8", errors="replace")


def _domain_base_url(input_url: str) -> str:
    if not input_url:
        return ""
    parsed = urlparse(input_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return ""


_NOISE_LOGO_TERMS = (
    "onetrust",
    "cookielaw",
    "cookiebot",
    "trustpilot",
    "powered_by",
    "powered-by",
    "klarna",
    "afterpay",
    "paypal",
    "visa",
    "mastercard",
    "amex",
    "apple-pay",
    "google-pay",
)


def _is_noise_logo(blob: str) -> bool:
    low = (blob or "").lower()
    return any(term in low for term in _NOISE_LOGO_TERMS)


def _resolve_url(candidate: str, base_url: str) -> str | None:
    raw = (candidate or "").strip()
    if not raw or raw.startswith("data:") or _is_noise_logo(raw):
        return None
    if raw.startswith("//"):
        scheme = urlparse(base_url).scheme or "https"
        return f"{scheme}:{raw}"
    resolved = urljoin(base_url, raw) if base_url else raw
    parsed = urlparse(resolved)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return resolved
    return None


def _extract_logo_from_jsonld(soup: BeautifulSoup, base_url: str) -> list[str]:
    urls: list[str] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        text = script.string or script.get_text() or ""
        if not text.strip():
            continue
        try:
            payload = json.loads(text)
        except Exception:
            continue

        stack: list[Any] = payload if isinstance(payload, list) else [payload]
        while stack:
            item = stack.pop(0)
            if isinstance(item, dict):
                if isinstance(item.get("@graph"), list):
                    stack.extend(item["@graph"])
                item_type = str(item.get("@type") or "").lower()
                if any(t in item_type for t in ("organization", "website", "store", "brand")):
                    logo = item.get("logo")
                    if isinstance(logo, str):
                        u = _resolve_url(logo, base_url)
                        if u:
                            urls.append(u)
                    elif isinstance(logo, dict):
                        for key in ("url", "contentUrl"):
                            if isinstance(logo.get(key), str):
                                u = _resolve_url(logo[key], base_url)
                                if u:
                                    urls.append(u)
            elif isinstance(item, list):
                stack.extend(item)
    return urls


def _find_logo_candidates(html: str, base_url: str, domain_hint: str) -> tuple[list[str], str | None]:
    """Return ordered external logo image URLs and an optional inline SVG string fallback."""
    soup = BeautifulSoup(html, "lxml")
    candidates: list[str] = []

    # 1. JSON-LD Organization / WebSite logo
    candidates.extend(_extract_logo_from_jsonld(soup, base_url))

    # 2. og:logo / logo <meta>
    for prop in ("og:logo", "logo"):
        meta = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if isinstance(meta, Tag) and meta.get("content"):
            u = _resolve_url(str(meta["content"]), base_url)
            if u:
                candidates.append(u)

    # 3. Header / Nav / Logo-class <img> tags (with srcset fallback)
    brand_tokens = {
        tok
        for tok in re.split(r"[^a-z0-9]+", domain_hint.lower())
        if len(tok) >= 3 and tok not in {"www", "com", "org", "net", "co"}
    }
    inline_svg: str | None = None

    search_roots = soup.select("header, nav, [role='banner'], a[class*='logo' i], div[class*='logo' i]")
    if not search_roots:
        search_roots = [soup]

    for root in search_roots:
        for img in root.find_all("img"):
            attrs_blob = " ".join(
                str(img.get(k) or "") for k in ("alt", "class", "id", "aria-label", "src", "data-src")
            ).lower()
            if _is_noise_logo(attrs_blob):
                continue
            is_logo_like = (
                "logo" in attrs_blob
                or "brand" in attrs_blob
                or any(tok in attrs_blob for tok in brand_tokens)
            )
            parent_a = img.find_parent("a")
            if not is_logo_like and parent_a:
                pa_blob = " ".join(
                    str(parent_a.get(k) or "") for k in ("class", "id", "aria-label", "title", "href")
                ).lower()
                is_logo_like = "logo" in pa_blob or "home" in pa_blob or parent_a.get("href") in {"/", base_url}

            if is_logo_like:
                for attr_name in ("src", "data-src"):
                    raw_src = img.get(attr_name)
                    if isinstance(raw_src, str):
                        u = _resolve_url(raw_src, base_url)
                        if u:
                            candidates.append(u)
                srcset = img.get("srcset")
                if isinstance(srcset, str) and srcset.strip():
                    first_entry = srcset.split(",")[0].strip().split()[0]
                    u = _resolve_url(first_entry, base_url)
                    if u:
                        candidates.append(u)

        if inline_svg is None:
            for svg in root.find_all("svg"):
                parent = svg.find_parent(["a", "div", "span"])
                svg_blob = " ".join(
                    [
                        str(svg.get("class") or ""),
                        str(svg.get("id") or ""),
                        str(svg.get("aria-label") or ""),
                        str(parent.get("class") or "") if parent else "",
                        str(parent.get("aria-label") or "") if parent else "",
                        str(parent.get("href") or "") if parent else "",
                    ]
                ).lower()
                looks_like_brand_svg = (
                    "logo" in svg_blob
                    or "brand" in svg_blob
                    or any(tok in svg_blob for tok in brand_tokens)
                )
                if looks_like_brand_svg and len(svg.find_all(["path", "polygon", "rect", "circle", "text", "g"])) >= 1:
                    if not svg.get("xmlns"):
                        svg["xmlns"] = "http://www.w3.org/2000/svg"
                    raw_svg = str(svg)
                    if len(raw_svg) <= 250_000:
                        cleaned_bytes = sanitize_svg_bytes(raw_svg.encode("utf-8"))
                        if cleaned_bytes is not None:
                            inline_svg = cleaned_bytes.decode("utf-8", errors="replace")
                            break

    # 4. Icon links as reliable raster fallback (apple-touch-icon, high-res icon)
    for rel_key in ("apple-touch-icon", "apple-touch-icon-precomposed", "icon", "shortcut icon"):
        for link in soup.find_all("link", rel=lambda r: r and rel_key in " ".join(r).lower()):
            if isinstance(link, Tag) and link.get("href"):
                u = _resolve_url(str(link["href"]), base_url)
                if u:
                    candidates.append(u)

    # Deduplicate while preserving priority order
    seen: set[str] = set()
    ordered: list[str] = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            ordered.append(c)
    return ordered, inline_svg


def _collect_html_samples(run_ctx: RunContext, max_samples: int = 3) -> list[tuple[str, Path]]:
    samples: list[tuple[str, Path]] = []
    if run_ctx.fetch_manifest_path.exists():
        for line in run_ctx.fetch_manifest_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("ok") and rec.get("html_path"):
                html_path = run_ctx.run_dir / rec["html_path"]
                if html_path.exists():
                    samples.append((str(rec.get("final_url") or rec.get("url") or ""), html_path))
                    if len(samples) >= max_samples:
                        return samples
    if run_ctx.raw_html_dir.exists():
        for path in sorted(run_ctx.raw_html_dir.glob("*.html*"))[:max_samples]:
            samples.append(("", path))
    return samples


def _download_image(url: str, timeout_seconds: float = 8.0) -> tuple[bytes, str] | None:
    current_url = url
    resp: requests.Response | None = None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }
    for _ in range(4):
        ok_url, _ = validate_public_http_url(current_url, resolve_dns=True, fail_on_dns_error=True)
        if not ok_url:
            return None
        try:
            resp = requests.get(
                current_url,
                timeout=timeout_seconds,
                headers=headers,
                allow_redirects=False,
            )
        except requests.RequestException:
            return None
        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("Location")
            if not location:
                return None
            current_url = urljoin(current_url, location)
            continue
        break

    if resp is None or resp.status_code != 200 or not resp.content or len(resp.content) > 2 * 1024 * 1024:
        return None
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    ext = _IMAGE_EXT_BY_CTYPE.get(ctype)
    if ext is None:
        path_ext = Path(urlparse(current_url).path).suffix.lower().lstrip(".")
        if path_ext in {"png", "svg", "jpg", "jpeg", "webp", "ico"}:
            ext = "jpg" if path_ext == "jpeg" else path_ext
    if ext is None:
        return None
    content = resp.content
    if ext == "svg":
        cleaned = sanitize_svg_bytes(content)
        if cleaned is None:
            return None
        content = cleaned
    return content, ext


def extract_and_cache_retailer_logo(
    run_ctx: RunContext,
    input_url: str = "",
    *,
    allow_network: bool = True,
) -> Path | None:
    """
    Extract the retailer's logo from cached HTML snapshots and save it as
    `runs/<run_id>/retailer_logo.<ext>`. Returns the local Path or None.
    """
    existing = run_ctx.find_retailer_logo()
    if existing is not None:
        return existing

    base_url = _domain_base_url(input_url)
    domain_hint = urlparse(base_url).netloc if base_url else ""
    samples = _collect_html_samples(run_ctx)

    ordered_urls: list[str] = []
    inline_svg_fallback: str | None = None

    for sample_url, path in samples:
        effective_base = _domain_base_url(sample_url) or base_url
        if not domain_hint and effective_base:
            domain_hint = urlparse(effective_base).netloc
        try:
            html = _read_html(path)
        except OSError:
            continue
        urls, svg = _find_logo_candidates(html, effective_base, domain_hint)
        for u in urls:
            if u not in ordered_urls:
                ordered_urls.append(u)
        if svg and inline_svg_fallback is None:
            inline_svg_fallback = svg

    if allow_network:
        for candidate_url in ordered_urls[:6]:
            downloaded = _download_image(candidate_url)
            if downloaded is not None:
                data, ext = downloaded
                dest = run_ctx.run_dir / f"retailer_logo.{ext}"
                dest.write_bytes(data)
                return dest

    if inline_svg_fallback:
        dest = run_ctx.run_dir / "retailer_logo.svg"
        dest.write_text(inline_svg_fallback, encoding="utf-8")
        return dest

    return None


def ensure_retailer_logo_url(
    run_ctx: RunContext,
    input_url: str = "",
    *,
    allow_network: bool = True,
) -> str | None:
    """Ensure retailer logo is cached when possible and return relative API URL."""
    logo_path = extract_and_cache_retailer_logo(
        run_ctx,
        input_url=input_url,
        allow_network=allow_network,
    )
    if logo_path is None:
        return None
    return f"./api/runs/{run_ctx.run_id}/logo"
