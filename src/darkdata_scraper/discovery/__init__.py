"""Stage 1 discovery package: auto-sort, PDP classification, sampling, and link extraction."""

from darkdata_scraper.discovery.link_extractor import discover_pdp_links
from darkdata_scraper.discovery.sampler import compute_target_ranks

__all__ = ["compute_target_ranks", "discover_pdp_links"]
