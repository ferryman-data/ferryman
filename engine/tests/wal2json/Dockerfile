# Pinned: 16.15 added output_plugin_libraries (see conftest.py), which older servers
# reject as an unknown setting, so local runs and CI must use the same minor version.
FROM postgres:16.15
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16-wal2json \
    && rm -rf /var/lib/apt/lists/*
