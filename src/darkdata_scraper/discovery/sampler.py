"""Stratified 25-product sampling logic per Sample_Product_Logic.docx."""

from __future__ import annotations

from darkdata_scraper.models import TargetSlot


def compute_target_ranks(
    total_products: int,
    *,
    sample_size: int = 25,
    best_seller_pct: int = 20,
    best_seller_count: int = 10,
    long_tail_count: int = 15,
) -> list[TargetSlot]:
    """
    Compute stratified 1-based organic rank targets across a sorted product list.

    Implements Sample_Product_Logic.docx:
      N = total unique products in the sorted list
      C = floor(0.20 * N)
      Best seller targets = 1 + k * floor(C / 10),           k = 0..9
      Long tail targets   = (C + 1) + k * floor((N-C-1)/15), k = 0..14

    Includes safe edge-case handling when N <= 25 or 25 < N < 50 so every
    returned rank is unique and bounded within [1, N].
    """
    n = int(total_products)
    if n <= 0:
        return []

    cutoff = (best_seller_pct * n) // 100

    # Small catalog: keep every available product.
    if n <= sample_size:
        effective_cutoff = max(1, cutoff)
        return [
            TargetSlot(
                sample_index=idx,
                rank=idx,
                segment="Best seller" if idx <= effective_cutoff else "Long tail",
            )
            for idx in range(1, n + 1)
        ]

    # Standard Sample_Product_Logic.docx regime (C >= best_seller_count and long tail >= long_tail_count).
    if cutoff >= best_seller_count and (n - cutoff) >= long_tail_count:
        bs_step = cutoff // best_seller_count
        lt_step = max(1, (n - cutoff - 1) // long_tail_count)

        bs_ranks = [1 + k * bs_step for k in range(best_seller_count)]
        lt_ranks = [(cutoff + 1) + k * lt_step for k in range(long_tail_count)]

        slots: list[TargetSlot] = []
        for idx, rank in enumerate(bs_ranks, start=1):
            slots.append(TargetSlot(sample_index=idx, rank=rank, segment="Best seller"))
        for offset, rank in enumerate(lt_ranks, start=best_seller_count + 1):
            slots.append(TargetSlot(sample_index=offset, rank=min(rank, n), segment="Long tail"))
        return slots

    # Intermediate catalog (25 < N < 50): C < 10 so C // 10 would be 0.
    # Take all 1..cutoff as Best sellers and space the remaining slots across (cutoff+1)..N.
    bs_ranks = list(range(1, cutoff + 1))
    remaining = sample_size - len(bs_ranks)
    lt_span = n - cutoff
    lt_ranks: list[int] = []
    if remaining > 0 and lt_span > 0:
        if lt_span <= remaining:
            lt_ranks = list(range(cutoff + 1, n + 1))
        else:
            step = (lt_span - 1) / max(1, remaining - 1) if remaining > 1 else 0.0
            seen = set(bs_ranks)
            for k in range(remaining):
                candidate = cutoff + 1 + int(k * step)
                while candidate in seen and candidate < n:
                    candidate += 1
                if candidate not in seen:
                    lt_ranks.append(candidate)
                    seen.add(candidate)

    slots = [
        TargetSlot(sample_index=i, rank=r, segment="Best seller")
        for i, r in enumerate(bs_ranks, start=1)
    ]
    start_idx = len(slots) + 1
    for j, r in enumerate(lt_ranks):
        slots.append(TargetSlot(sample_index=start_idx + j, rank=r, segment="Long tail"))
    return slots
