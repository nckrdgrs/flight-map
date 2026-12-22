FROM python:3.11-slim-bookworm
WORKDIR /app
# Storage-layer dependencies (see README "Storage architecture"):
# duckdb queries the cold Parquet archive in-process; psycopg talks
# to PostgreSQL/PostGIS. Pinned exactly; both ship cp311 manylinux
# wheels for x86_64 and arm64 (verified), so no compiler is needed.
# They add ~80 MB unpacked to the image (duckdb ~70 MB, psycopg
# binary ~11 MB) on top of the slim base. Everything else in
# globalmap is stdlib; QuestDB ingest/query is plain TCP/HTTP.
# pg_dump for the scheduled Postgres backup job. It must be >= the
# server major (postgis/postgis:18-3.7 in compose): bookworm's
# postgresql-client is PG15 and pg_dump 15 refuses to dump a PG18
# server, so install postgresql-client-18 from the official PGDG
# apt repo (wiki.postgresql.org/wiki/Apt). If PGDG is unreachable
# at build time, fall back to the bookworm client so the image
# still builds (scheduled dumps then fail loudly in the log until
# rebuilt; `docker compose exec postgis pg_dump` always works).
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
    && { install -d /usr/share/postgresql-common/pgdg \
      && curl -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
           --fail https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      && printf 'Types: deb\nURIs: https://apt.postgresql.org/pub/repos/apt\nSuites: bookworm-pgdg\nComponents: main\nSigned-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc\n' \
           > /etc/apt/sources.list.d/pgdg.sources \
      && apt-get update \
      && apt-get install -y --no-install-recommends postgresql-client-18 \
      || { echo "WARNING: PGDG client-18 install failed; falling back to bookworm postgresql-client (pg_dump may be older than the PG18 server)"; \
           apt-get install -y --no-install-recommends postgresql-client; }; } \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --root-user-action=ignore \
      duckdb==2.0.1 \
      "psycopg[binary]==3.3.10"
# --chmod so the non-root user can read the files regardless of the
# permissions they had in the build context / zip.
# Every module (app.py plus the modules it is split into) and the
# historydb and httpapi packages; globs, so a new module cannot be missed.
COPY --chmod=0644 *.py index.html style.css pages.html pages.css ./
COPY --chmod=0644 historydb/*.py ./historydb/
COPY --chmod=0644 httpapi/*.py ./httpapi/
COPY --chmod=0644 storage/*.py ./storage/
# The map's scripts (index.html loads js/**/*.js in order); the
# chmod -R a+rX below makes the js/ subfolders traversable.
COPY --chmod=0644 js/ ./js/
# Bundled per-type icon pack (user overrides live in /data/icons
# and win over these; see README "Custom plane icons").
COPY --chmod=0644 assets/iconpack/ ./assets/iconpack/
COPY --chmod=0644 assets/airport.svg ./assets/airport.svg
COPY --chmod=0644 assets/heliport.svg ./assets/heliport.svg
# Vendored Leaflet (served at /leaflet/; no CDN at runtime).
COPY --chmod=0644 assets/leaflet/ ./assets/leaflet/
# COPY --chmod fixes file modes but NOT directory modes: the
# build context's assets/ dir can be 2770 (setgid, no other-x),
# and copied as root:root that makes /app/assets untraversable
# for nobody even though every file inside is 0644 -- the
# airport.svg Permission denied of 2026-12-18, and the iconpack
# had the same latent risk. Force a+rX over the whole app tree.
RUN chmod -R a+rX /app
USER nobody
EXPOSE 8081
CMD ["python3", "-u", "app.py"]
