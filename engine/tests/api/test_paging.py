from ferryman.api.paging import page


def test_paging_is_clamped_at_both_ends():
    assert page(50, 0) == (50, 0)
    assert page(0, -5) == (1, 0)
    assert page(10_000, 10**20) == (200, 2**31 - 1)
