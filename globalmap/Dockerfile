FROM python:3.11-slim-bookworm
WORKDIR /app
# --chmod so the non-root user can read the files regardless of the
# permissions they had in the build context / zip.
COPY --chmod=0644 app.py index.html ./
# Builtin per-type plane icons (user overrides live in /data/icons).
COPY --chmod=0644 icons/ ./icons/
USER nobody
EXPOSE 8081
CMD ["python3", "-u", "app.py"]
