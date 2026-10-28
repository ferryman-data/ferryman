# Changelog

## [0.2.0](https://github.com/nathan-sauer/DataRoute/compare/v0.1.0...v0.2.0) (2026-10-27)


### Features

* connector icons beside connections and pipelines ([85e72b8](https://github.com/nathan-sauer/DataRoute/commit/85e72b8cde16e9ac169bae6b1a55385fd52b7226))
* show a file-based pipeline's file format in its icon ([47bc1cd](https://github.com/nathan-sauer/DataRoute/commit/47bc1cd84bedeeabf7206aa4dd6e54f274ee8519))


### Bug fixes

* keep Blob Storage's connection open and retry what fails in passing ([c9d0f62](https://github.com/nathan-sauer/DataRoute/commit/c9d0f629900e6fc97a7ca2cd37c41b484451dd21))

## 0.1.0 (2026-10-27)


### ⚠ BREAKING CHANGES

* a Blob Storage pipeline on a folder above a Delta table no longer reads the table's files. Under REPLACE or a delete strategy, the next run removes the rows that came from them; read the table as its own stream.

### Features

* read JSON files, filter files by name and read a whole container ([05ea9f2](https://github.com/nathan-sauer/DataRoute/commit/05ea9f28ed4115219498455e582f317db8450393))
* read JSON objects whole into a payload column ([5b1c596](https://github.com/nathan-sauer/DataRoute/commit/5b1c596443f5ce32d50a7890268aac968ebccfc2))
* versioned releases with release-please and published images ([540a009](https://github.com/nathan-sauer/DataRoute/commit/540a009f8e35c3a3fcc045c4564ff2c1d10f8698))


### Bug fixes

* say when a source has no tables, instead of showing nothing ([5441583](https://github.com/nathan-sauer/DataRoute/commit/54415838a73ec1b2ff3d648cc89e7c0f9498f72d))
* start the first release at 0.1.0 and list each change once ([352f771](https://github.com/nathan-sauer/DataRoute/commit/352f771b79b0ccf949f0e59abb00222a71e6383d))
