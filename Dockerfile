# Claims document extraction: the review screen and HTTP API, with the dev set in the queue.
#   docker build -t claims-extract .
#   docker run --rm -p 127.0.0.1:8010:8010 -e ANTHROPIC_API_KEY claims-extract
# then open http://localhost:8010. The queue is filled with the free rules strategy at build time;
# POST /api/extract with a model strategy calls Claude and needs credentials.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
ENV UV_SYSTEM_PYTHON=1 UV_NO_CACHE=1 PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv export --frozen --no-hashes --no-dev --extra llm --extra api --no-emit-project > /tmp/requirements.txt \
 && uv pip install -r /tmp/requirements.txt

# Editable install so the package finds prompts/ under /app.
COPY src ./src
COPY prompts ./prompts
COPY data ./data
RUN uv pip install --no-deps -e . && extract batch --set dev --strategy rules --mode live

RUN useradd --create-home app && mkdir -p logs evals && chown -R app:app /app
USER app
EXPOSE 8010
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/healthz')" || exit 1
CMD ["extract", "serve", "--host", "0.0.0.0", "--port", "8010"]
