"""Shared security helpers: SSRF-safe public URL validation and SVG sanitization."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")
_DANGEROUS_SVG_TAGS = (
    "script",
    "foreignObject",
    "iframe",
    "object",
    "embed",
    "applet",
    "base",
    "meta",
    "link",
)
_URL_ATTRS = frozenset({"href", "xlink:href", "src", "action", "formaction"})


def _is_non_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_http_url(
    url: str,
    *,
    resolve_dns: bool = True,
    fail_on_dns_error: bool = False,
) -> tuple[bool, str | None]:
    """Validate that a URL uses http/https and does not target private/loopback/metadata IPs."""
    raw = (url or "").strip()
    if not raw:
        return False, "Empty URL"
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False, "Malformed URL"

    if parsed.scheme.lower() not in {"http", "https"}:
        return False, "Only http:// and https:// URLs are allowed"
    if parsed.username or parsed.password:
        return False, "Embedded URL credentials are not allowed"

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False, "Missing hostname"
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        return False, "Internal or loopback hostname is not allowed"

    # Reject literal private/loopback/link-local/metadata IPs immediately.
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_non_public_ip(str(literal_ip)):
            return False, "Private, loopback, or metadata IP addresses are not allowed"
        return True, None

    if not resolve_dns:
        return True, None

    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        if fail_on_dns_error:
            return False, "Could not resolve host"
        return True, None
    except OSError:
        if fail_on_dns_error:
            return False, "DNS lookup failed"
        return True, None

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        if _is_non_public_ip(ip_str):
            return False, "Host resolves to a private, loopback, or metadata IP address"
    return True, None


def sanitize_svg_bytes(raw: bytes) -> bytes | None:
    """Strip active script/handler/external-embed vectors from SVG content."""
    if not raw or len(raw) > 2 * 1024 * 1024:
        return None
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return None
    if "<svg" not in text.lower():
        return None

    try:
        soup = BeautifulSoup(text, "xml")
    except Exception:
        soup = BeautifulSoup(text, "lxml")

    svg_root = soup.find("svg")
    if svg_root is None or not isinstance(svg_root, Tag):
        return None

    lower_dangerous = {t.lower() for t in _DANGEROUS_SVG_TAGS}
    for el in list(svg_root.find_all(True)):
        if el.attrs is None:
            continue
        if el.name and el.name.lower() in lower_dangerous:
            el.decompose()
            continue
        for attr_name in list(el.attrs.keys()):
            low_attr = attr_name.lower()
            if low_attr.startswith("on"):
                del el.attrs[attr_name]
                continue
            if low_attr in _URL_ATTRS:
                val = el.attrs[attr_name]
                val_str = " ".join(val) if isinstance(val, list) else str(val or "")
                low_val = val_str.strip().lower()
                if low_val.startswith(("javascript:", "vbscript:", "data:text/html")):
                    del el.attrs[attr_name]

    # Also sanitize root <svg> attributes (e.g. onload=...)
    for attr_name in list(svg_root.attrs.keys()):
        low_attr = attr_name.lower()
        if low_attr.startswith("on"):
            del svg_root.attrs[attr_name]

    if not svg_root.get("xmlns"):
        svg_root["xmlns"] = "http://www.w3.org/2000/svg"
    return str(svg_root).encode("utf-8")
