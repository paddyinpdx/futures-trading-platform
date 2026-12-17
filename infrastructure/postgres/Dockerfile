FROM postgres:16-alpine

HEALTHCHECK --interval=30s --timeout=45s --start-period=30s \
  CMD pg_isready -U keryx -h localhost -p 5432 || exit 1
