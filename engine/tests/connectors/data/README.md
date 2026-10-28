# Test data

`table-with-dv-small/` is a Delta table whose rows were deleted with a deletion vector (10 rows,
8 live), which deltalake can't write. It is copied unchanged from delta-rs
(`crates/test/tests/data/table-with-dv-small` in https://github.com/delta-io/delta-rs), which is
licensed under the Apache License 2.0.

`table_with_partitioning_mapping/`, from the same place and under the same license, has column
mapping and deletion vectors and is partitioned by a renamed column (`newid`, stored as `id`).

`cdf-table-dv-multi-row-group/`, from the same place and under the same license, has its change
data feed and deletion vectors on: 300 rows in one file of several row groups, then two deletes by
deletion vector. Reading those deletes' changes crashes deltalake 1.6.6 (delta-io/delta-rs#4948).
