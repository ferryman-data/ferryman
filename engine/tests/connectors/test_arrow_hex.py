import pyarrow as pa
import pytest

from ferryman.connectors.arrow_hex import bytes_of, hex_of

_VALUES = [b"\x00\xff", None, b"", b"\xde\xad\xbe\xef", b"plain text", bytes(range(256))]


@pytest.mark.parametrize("kind", [pa.binary(), pa.large_binary()])
def test_bytes_become_their_hex_and_back(kind):
    column = pa.array(_VALUES, kind)

    text = hex_of(column)

    assert text.to_pylist() == [None if v is None else v.hex() for v in _VALUES]
    assert bytes_of(text).to_pylist() == _VALUES


def test_hex_of_either_case_is_read():
    assert bytes_of(pa.array(["00FF", "00ff", "", None, "DeadBeef"])).to_pylist() == [
        b"\x00\xff",
        b"\x00\xff",
        b"",
        None,
        b"\xde\xad\xbe\xef",
    ]


def test_a_part_of_a_column_is_read_from_its_own_place():
    # A slice shares its column's buffer: only its own values are read, from where they begin.
    column = pa.array([b"aa", b"\x01", None, b"zz", b"\x02"], pa.large_binary()).slice(1, 3)

    assert hex_of(column).to_pylist() == ["01", None, "7a7a"]
    assert bytes_of(hex_of(column).slice(1, 2)).to_pylist() == [None, b"zz"]


def test_bytes_of_one_length_and_a_column_in_chunks_are_read():
    assert hex_of(pa.array([b"abcd", None], pa.binary(4))).to_pylist() == ["61626364", None]
    chunks = pa.chunked_array([pa.array([b"a"]), pa.array([None, b"b"], pa.binary())])
    assert hex_of(chunks).to_pylist() == ["61", None, "62"]


def test_a_column_of_nothing_is_a_column_of_nothing():
    assert hex_of(pa.array([], pa.binary())).to_pylist() == []
    assert bytes_of(pa.array([], pa.string())).to_pylist() == []
    assert bytes_of(pa.array([None, None], pa.string())).to_pylist() == [None, None]
    assert hex_of(pa.array([None], pa.binary())).to_pylist() == [None]
