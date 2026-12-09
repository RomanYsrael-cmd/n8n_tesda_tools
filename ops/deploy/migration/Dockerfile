ARG FLYWAY_CLI_VERSION=11.14.1
FROM flyway/flyway:${FLYWAY_CLI_VERSION}-alpine

USER root
RUN apk add --no-cache postgresql-client

ARG OCI_REVISION
ARG FLYWAY_CLI_VERSION
LABEL org.opencontainers.image.source="https://github.com/RomanYsrael-cmd/n8n_tesda_tools" \
      org.opencontainers.image.revision="${OCI_REVISION}" \
      com.roman.platform.flyway.version="${FLYWAY_CLI_VERSION}"

COPY --chown=10001:10001 saas/migrations/ /flyway/sql/
COPY --chown=10001:10001 ops/deploy/migration/entrypoint.sh /usr/local/bin/tesda-flyway
RUN chmod 0555 /usr/local/bin/tesda-flyway
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/tesda-flyway"]
