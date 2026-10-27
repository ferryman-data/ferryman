# Test data

`table-with-dv-small/` is a Delta table whose rows were deleted with a deletion vector (10 rows,
8 live), which deltalake can't write. It is copied unchanged from delta-rs
(`crates/test/tests/data/table-with-dv-small` in https://github.com/delta-io/delta-rs), which is
licensed under the Apache License 2.0.
