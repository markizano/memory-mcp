FROM python:3.13-slim AS build

# setuptools-scm reads the version from Git tags, but .git isn't in the build context.
ARG VERSION=0.0.0
ENV SETUPTOOLS_SCM_PRETEND_VERSION_FOR_REMEMBERALL=${VERSION} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

RUN pip install --no-cache-dir uv
WORKDIR /app

# Dependencies first, so a source change doesn't install them again.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY lib ./lib
RUN uv sync --locked --no-dev --no-editable


FROM python:3.13-slim

# The importer uses git to date each fact.
RUN apt-get update \
  && apt-get install -y --no-install-recommends git \
  && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 1000 --create-home rememberall \
  && install -d -o rememberall -g rememberall /var/lib/rememberall

COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1

USER rememberall
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8765/health', timeout=3)"]

ENTRYPOINT ["rememberall"]
CMD ["serve"]
