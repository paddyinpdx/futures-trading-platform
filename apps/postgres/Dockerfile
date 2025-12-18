FROM postgres:16-alpine

# Copy init script
COPY init.sql /docker-entrypoint-initdb.d/

# Set permissions
RUN chmod 644 /docker-entrypoint-initdb.d/init.sql

ENV POSTGRES_USER=keryx
ENV POSTGRES_PASSWORD=keryx_dev
ENV POSTGRES_DB=keryx

HEALTHCHECK --interval=30s --timeout=45s --start-period=30s \
 CMD pg_isready -U keryx -h localhost -p 5432 || exit 1