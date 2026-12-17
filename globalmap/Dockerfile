FROM python:3.11-slim-bookworm
WORKDIR /app
# Storage-layer dependencies (see README "Storage architecture"):
# duckdb queries the cold Parquet archive in-process; psycopg talks
# to PostgreSQL/PostGIS. Pinned exactly; both ship cp311 manylinux
# wheels for x86_64 and arm64 (verified), so no compiler is needed.
# They add ~80 MB unpacked to the image (duckdb ~70 MB, psycopg
# binary ~11 MB) on top of the slim base. Everything else in
# globalmap is stdlib; QuestDB ingest/query is plain TCP/HTTP.
# postgresql-client provides pg_dump for the scheduled Postgres
# backup job (Phase 4); version tracks bookworm.
RUN apt-get update && apt-get install -y --no-install-recommends \
      postgresql-client \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --root-user-action=ignore \
      duckdb==2.0.1 \
      "psycopg[binary]==3.3.10"
# --chmod so the non-root user can read the files regardless of the
# permissions they had in the build context / zip.
COPY --chmod=0644 app.py index.html storage.py ./
# Bundled per-type icon pack (user overrides live in /data/icons
# and win over these; see README "Custom plane icons").
COPY --chmod=0644 assets/iconpack/ ./assets/iconpack/
USER nobody
EXPOSE 8081
CMD ["python3", "-u", "app.py"]
