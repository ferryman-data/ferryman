import itertools

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from ferryman.connectors.destinations.postgres import _is_widening, _widening_alter_keeps_values


def test_integer_family_widens_up_only():
    assert _is_widening("integer", "bigint")
    assert _is_widening("smallint", "integer")
    assert _is_widening("integer", "numeric")
    assert not _is_widening("bigint", "integer")
    assert not _is_widening("numeric", "integer")


def test_char_family():
    assert _is_widening("character varying(10)", "character varying(50)")
    assert _is_widening("character varying(50)", "text")
    assert _is_widening("character(5)", "text")
    assert not _is_widening("character varying(50)", "character varying(10)")
    assert not _is_widening("text", "character varying(50)")


def test_numeric_capacity():
    assert _is_widening("numeric(10,2)", "numeric(12,2)")  # more integer digits
    assert _is_widening("numeric(10,2)", "numeric(12,4)")  # both grow
    assert _is_widening("numeric(10,2)", "numeric")  # unbounded target
    assert not _is_widening("numeric(10,2)", "numeric(10,4)")  # integer digits shrink 8->6
    assert not _is_widening("numeric(10,2)", "numeric(10,1)")  # scale shrinks
    assert not _is_widening("numeric", "numeric(10,2)")  # unbounded -> bounded


def test_float_family():
    assert _is_widening("real", "double precision")
    assert not _is_widening("double precision", "real")


def test_integers_widen_into_numeric_only_when_their_digits_fit():
    # smallint holds 5 digits, integer 10, bigint 19. A numeric(p,s) holds p-s integer
    # digits: bigint into numeric(10,2) overflowed on any value past 99,999,999.
    assert _is_widening("smallint", "numeric(7,2)")
    assert not _is_widening("smallint", "numeric(6,2)")
    assert _is_widening("integer", "numeric(12,2)")
    assert not _is_widening("integer", "numeric(10,2)")
    assert _is_widening("integer", "numeric(10)")
    assert _is_widening("bigint", "numeric(19,0)")
    assert not _is_widening("bigint", "numeric(18,0)")
    assert not _is_widening("bigint", "numeric(10,2)")
    assert _is_widening("bigint", "numeric")
    assert _is_widening("integer", "decimal")


def test_an_alter_into_a_padded_char_type_does_not_keep_values():
    # ALTER ... TYPE character(n) space-pads every existing value.
    assert not _widening_alter_keeps_values("character varying(10)", "character(20)")
    assert not _widening_alter_keeps_values("text", "character(20)")
    assert _widening_alter_keeps_values("character(5)", "character(10)")
    assert _widening_alter_keeps_values("character varying(10)", "character varying(20)")
    assert _widening_alter_keeps_values("character(5)", "text")
    assert _widening_alter_keeps_values("integer", "bigint")


def test_array_type_change_is_not_widening():
    assert not _is_widening("integer[]", "bigint[]")
    assert not _is_widening("integer", "integer[]")
    assert not _is_widening("text[]", "text")


def test_cross_family_is_not_widening():
    assert not _is_widening("text", "integer")
    assert not _is_widening("integer", "text")
    assert not _is_widening("timestamp without time zone", "date")
    assert not _is_widening("boolean", "integer")


# --- Property tests -------------------------------------------------------

_TYPES = [
    "smallint",
    "integer",
    "bigint",
    "numeric",
    "numeric(10,2)",
    "numeric(12,4)",
    "real",
    "double precision",
    "character varying(10)",
    "character varying(50)",
    "character varying",
    "text",
    "character(5)",
    "boolean",
    "date",
    "timestamp with time zone",
    "uuid",
    "jsonb",
    "integer[]",
    "text[]",
]


@pytest.mark.parametrize("a,b", itertools.product(_TYPES, _TYPES))
def test_widening_is_boolean_and_antisymmetric(a, b):
    # Always returns a bool, and a strict widening is one-directional: distinct
    # types can never be a safe widening of each other in both directions.
    assert isinstance(_is_widening(a, b), bool)
    if a != b:
        assert not (_is_widening(a, b) and _is_widening(b, a))


@given(n=st.integers(min_value=1, max_value=10_000_000), m=st.integers(min_value=1, max_value=10_000_000))
def test_varchar_widens_iff_length_grows(n, m):
    a, b = f"character varying({n})", f"character varying({m})"
    assert _is_widening(a, b) is (m >= n)


@given(cp=st.integers(1, 100), cs=st.integers(0, 100), tp=st.integers(1, 100), ts=st.integers(0, 100))
def test_numeric_widens_iff_capacity_and_scale_do_not_shrink(cp, cs, tp, ts):
    assume(cs <= cp and ts <= tp)
    a, b = f"numeric({cp},{cs})", f"numeric({tp},{ts})"
    expected = (tp - ts) >= (cp - cs) and ts >= cs
    assert _is_widening(a, b) is expected


@given(lo=st.integers(0, 2), hi=st.integers(0, 2))
def test_integer_family_widens_up_only_property(lo, hi):
    ranks = ["smallint", "integer", "bigint"]
    assert _is_widening(ranks[lo], ranks[hi]) is (hi > lo)


@given(t=st.sampled_from(_TYPES), arr=st.sampled_from(["integer[]", "text[]", "numeric(10,2)[]"]))
def test_array_types_never_widen(t, arr):
    assert _is_widening(arr, t) is False
    assert _is_widening(t, arr) is False


@pytest.mark.parametrize("zone", ["without time zone", "with time zone"])
@pytest.mark.parametrize("family", ["timestamp", "time"])
def test_fractional_second_precision_widens_up_only(family, zone):
    # M-14: timestamp(0) -> timestamp(6) was rejected as an incompatible type change
    # (CONFIG_ERROR); _base_type cut "timestamp(0) without time zone" down to "timestamp".
    assert _is_widening(f"{family}(0) {zone}", f"{family}(3) {zone}")
    assert _is_widening(f"{family}(0) {zone}", f"{family} {zone}")  # no precision = 6
    assert not _is_widening(f"{family} {zone}", f"{family}(3) {zone}")
    assert not _is_widening(f"{family}(3) {zone}", f"{family}(0) {zone}")


def test_precision_never_crosses_a_time_zone_or_family():
    assert not _is_widening("timestamp(0) without time zone", "timestamp(6) with time zone")
    assert not _is_widening("time(0) without time zone", "timestamp(6) without time zone")
