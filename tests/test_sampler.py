"""Tests for Sample_Product_Logic.docx stratified sampling math and edge cases."""

from darkdata_scraper.discovery.sampler import compute_target_ranks


def test_sample_product_logic_exact_n300_example():
    """Matches the worked example in Sample_Product_Logic.docx (N=300 -> C=60, last=271)."""
    slots = compute_target_ranks(300)
    assert len(slots) == 25

    best_sellers = [s for s in slots if s.segment == "Best seller"]
    long_tail = [s for s in slots if s.segment == "Long tail"]
    assert len(best_sellers) == 10
    assert len(long_tail) == 15

    # C = 60, floor(60/10) = 6 -> 1, 7, 13, ..., 55
    assert [s.rank for s in best_sellers] == [1 + 6 * k for k in range(10)]
    # floor((300 - 60 - 1) / 15) = 15 -> 61, 76, ..., 271
    assert [s.rank for s in long_tail] == [61 + 15 * k for k in range(15)]
    assert long_tail[-1].rank == 271


def test_sampler_large_catalogs_n506_and_n1797():
    for total in (506, 1797, 2500):
        slots = compute_target_ranks(total)
        ranks = [s.rank for s in slots]
        assert len(slots) == 25
        assert len(set(ranks)) == 25
        assert all(1 <= r <= total for r in ranks)
        assert ranks == sorted(ranks)


def test_sampler_n60_multi_page_fixture():
    # N=60 -> C=12, bs_step=1 -> 1..10; lt_step=(60-12-1)//15=3 -> 13, 16, ..., 55
    slots = compute_target_ranks(60)
    assert len(slots) == 25
    assert [s.rank for s in slots[:10]] == list(range(1, 11))
    assert [s.rank for s in slots[10:]] == [13 + 3 * k for k in range(15)]


def test_sampler_intermediate_small_catalog_n40():
    # 25 < N < 50: C = 8 (< 10), must still return 25 unique ranks without colliding on rank 1
    slots = compute_target_ranks(40)
    ranks = [s.rank for s in slots]
    assert len(slots) == 25
    assert len(set(ranks)) == 25
    assert all(1 <= r <= 40 for r in ranks)
    assert sum(1 for s in slots if s.segment == "Best seller") == 8
    assert sum(1 for s in slots if s.segment == "Long tail") == 17


def test_sampler_tiny_catalogs():
    assert compute_target_ranks(0) == []
    slots_12 = compute_target_ranks(12)
    assert [s.rank for s in slots_12] == list(range(1, 13))
    slots_25 = compute_target_ranks(25)
    assert [s.rank for s in slots_25] == list(range(1, 26))
