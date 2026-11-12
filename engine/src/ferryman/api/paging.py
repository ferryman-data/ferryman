DEFAULT_LIMIT = 50
_MAX_LIMIT = 200
# No list is this long. Unbounded, an offset past bigint was a 500 from the database.
_MAX_OFFSET = 2**31 - 1


def page(limit: int, offset: int) -> tuple[int, int]:
    # One rule for every paged list: out-of-range paging is clamped, never refused.
    return max(1, min(limit, _MAX_LIMIT)), max(0, min(offset, _MAX_OFFSET))
