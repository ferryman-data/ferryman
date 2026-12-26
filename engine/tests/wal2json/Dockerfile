# Pinned: 16.15 added output_plugin_libraries (see conftest.py), which older servers
# reject as an unknown setting, so local runs and CI must use the same minor version.
FROM postgres:16.16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16-wal2json \
    && rm -rf /var/lib/apt/lists/*
