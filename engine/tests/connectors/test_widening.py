from dataroute.connectors.destinations.postgres import _is_widening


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
    assert _is_widening("numeric(10,2)", "numeric(12,2)")      # more integer digits
    assert _is_widening("numeric(10,2)", "numeric(12,4)")      # both grow
    assert _is_widening("numeric(10,2)", "numeric")            # unbounded target
    assert not _is_widening("numeric(10,2)", "numeric(10,4)")  # integer digits shrink 8->6
    assert not _is_widening("numeric(10,2)", "numeric(10,1)")  # scale shrinks
    assert not _is_widening("numeric", "numeric(10,2)")        # unbounded -> bounded


def test_float_family():
    assert _is_widening("real", "double precision")
    assert not _is_widening("double precision", "real")


def test_array_type_change_is_not_widening():
    assert not _is_widening("integer[]", "bigint[]")
    assert not _is_widening("integer", "integer[]")
    assert not _is_widening("text[]", "text")


def test_cross_family_is_not_widening():
    assert not _is_widening("text", "integer")
    assert not _is_widening("integer", "text")
    assert not _is_widening("timestamp without time zone", "date")
    assert not _is_widening("boolean", "integer")
