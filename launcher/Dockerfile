FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app:/cblm HOME=/tmp/tesda-home XDG_CACHE_HOME=/tmp/tesda-home/.cache
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer fonts-liberation curl && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 tesda && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin tesda
WORKDIR /app
COPY module_builder/pyproject.toml ./
COPY module_builder/app ./app
RUN pip install --no-cache-dir .
COPY module_builder/templates ./templates
COPY module_builder/workflows ./workflows
COPY module_builder/template "/templates"
COPY launcher ./launcher
COPY saas ./saas
COPY ["CBLM_builder(non-quali)/cblm_app", "/cblm/cblm_app"]
COPY ["CBLM_builder(non-quali)/Templates", "/cblm/Templates"]
COPY ["CBLM_builder(non-quali)/Prompts.xlsx", "/cblm/Prompts.xlsx"]
COPY ["CBLM_builder(non-quali)/tests", "/cblm/tests"]
COPY --chmod=0555 launcher/scripts/container-entrypoint.sh /usr/local/bin/tesda-entrypoint
RUN mkdir -p /var/lib/tesda/checkpoints && chown -R 10001:10001 /home/tesda /var/lib/tesda
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=5 CMD ["/bin/sh", "-c", "if [ \"${TESDA_RUNTIME_COMPONENT:-web}\" = \"worker\" ]; then curl -fsS \"http://127.0.0.1:${TESDA_PORT:-8080}/health/worker\"; else curl -fsS \"http://127.0.0.1:${TESDA_PORT:-8080}/health/saas\"; fi"]
ENTRYPOINT ["/usr/local/bin/tesda-entrypoint"]
