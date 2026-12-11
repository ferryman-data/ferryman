from typing import Any

# Bytes and their hexadecimal text, a whole Arrow column at a time. Arrow has no kernel for either
# way, and a batch's values are never read one by one into Python (records.Batch): the column's
# values lie end to end in one buffer, so the buffer is written or read as hex in one call and
# each value's place in it is twice, or half, what it was.


def _laid_out(column: Any) -> tuple[Any, Any, Any]:
    # A binary or string column with nothing where it is null: each value's length, the values
    # end to end, and which rows hold one.
    import pyarrow as pa
    import pyarrow.compute as pc

    if isinstance(column, pa.ChunkedArray):
        column = column.combine_chunks()
    held = pc.is_valid(column)
    empty = "" if pa.types.is_string(column.type) or pa.types.is_large_string(column.type) else b""
    filled = pc.fill_null(column, pa.scalar(empty, column.type)) if column.null_count else column
    wide = pa.types.is_large_binary(filled.type) or pa.types.is_large_string(filled.type)
    places = pa.Array.from_buffers(
        pa.int64() if wide else pa.int32(), len(filled) + 1, [None, filled.buffers()[1]], offset=filled.offset
    )
    first, last = (places[0].as_py(), places[-1].as_py()) if len(filled) else (0, 0)
    data = filled.buffers()[2]
    end_to_end = data.slice(first, last - first) if data is not None else pa.py_buffer(b"")
    return pc.binary_length(filled), end_to_end, held


def _values(kind: Any, lengths: Any, data: bytes, held: Any) -> Any:
    import pyarrow as pa
    import pyarrow.compute as pc

    count = len(lengths)
    ends = pc.cumulative_sum_checked(lengths.cast(pa.int64()))
    places = pa.concat_arrays([pa.array([0], pa.int64()), ends])
    made = pa.Array.from_buffers(kind, count, [None, places.buffers()[1], pa.py_buffer(data)])
    return made if pc.all(held, min_count=0).as_py() else pc.if_else(held, made, pa.scalar(None, kind))


def hex_of(column: Any) -> Any:
    # A column of bytes as a column of their hex text, two lower-case digits a byte.
    import pyarrow as pa
    import pyarrow.compute as pc

    if pa.types.is_fixed_size_binary(column.type):
        column = column.cast(pa.binary())
    lengths, data, held = _laid_out(column)
    return _values(pa.large_string(), pc.multiply_checked(lengths.cast(pa.int64()), 2), data.hex().lower(), held)


def bytes_of(column: Any) -> Any:
    # A column of hex text, every value an even number of hex digits and nothing else (the caller
    # has checked the whole column's form), as a column of the bytes it spells.
    import pyarrow as pa
    import pyarrow.compute as pc

    lengths, data, held = _laid_out(column)
    return _values(
        pa.large_binary(), pc.divide(lengths.cast(pa.int64()), 2), bytes.fromhex(data.to_pybytes().decode()), held
    )
