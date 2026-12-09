# PostgreSQL 18 with PostGIS available but not enabled, for amd64 and arm64.
# postgis/postgis publishes amd64 only; the official image already carries the PGDG apt source.
FROM postgres:18-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-18-postgis-3 postgresql-18-postgis-3-scripts \
 && rm -rf /var/lib/apt/lists/*
