from datetime import datetime, timezone

from ferryman import data_loss

CUT = {"column": "at", "kind": "FRACTION_CUT", "from": "timestamp(7) without time zone", "to": "t", "key": False}
ROUNDED = {"column": "n", "kind": "NUMERIC_ROUNDED", "from": "numeric", "to": "decimal(38,18)", "key": False}


class _Destination:
    @classmethod
    def lossy_columns(cls, columns, key):
        return [CUT, ROUNDED]


def test_found_names_each_loss_once_in_column_order():
    columns = {"n": "numeric", "at": "timestamp(7) without time zone"}
    assert data_loss.found(_Destination, columns, [], against_table=[CUT]) == [ROUNDED, CUT]


def test_an_acknowledgement_covers_only_the_same_column_kind_types_and_key():
    accepted = [{**CUT, "by": "a", "at": "2026-11-19T00:00:00+00:00"}]
    assert data_loss.unacknowledged([CUT, ROUNDED], accepted) == [ROUNDED]
    # Joining the key, or another type, is a loss to accept again: a cut key can make rows one.
    assert data_loss.unacknowledged([{**CUT, "key": True}], accepted) == [{**CUT, "key": True}]
    assert data_loss.unacknowledged([{**CUT, "from": "time(7) without time zone"}], accepted) != []


def test_accepted_adds_who_and_when_and_keeps_the_first_record():
    at = datetime(2026, 11, 19, tzinfo=timezone.utc)
    first = data_loss.accepted(None, [CUT], "a@example.com", at)
    assert first == [{**CUT, "by": "a@example.com", "at": "2026-11-19T00:00:00+00:00"}]
    again = data_loss.accepted(first, [CUT, ROUNDED], "b@example.com", at)
    assert again[0]["by"] == "a@example.com" and again[1]["by"] == "b@example.com"


def test_same_ignores_order_and_who_accepted():
    assert data_loss.same([CUT, ROUNDED], [ROUNDED, {**CUT, "by": "x"}])
    assert not data_loss.same([CUT], [])
    assert data_loss.same(None, [])
