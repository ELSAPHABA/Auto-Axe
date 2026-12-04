FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.10
COPY apps/backend/pyproject.toml apps/backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY apps/backend/src ./src
COPY apps/backend/alembic.ini ./
COPY apps/backend/migrations ./migrations
RUN uv sync --locked --no-dev && useradd --uid 10001 --no-create-home autoaxe
USER 10001
FROM backend AS pizzint-collector
COPY apps/scraper/src/autoaxe_scraper/__init__.py apps/scraper/src/autoaxe_scraper/policy.py apps/scraper/src/autoaxe_scraper/transport.py /opt/pizzint/autoaxe_scraper/
ENV PYTHONPATH=/opt/pizzint
CMD ["/app/.venv/bin/python", "-m", "autoaxe.entrypoints.pizzint_cli"]

# Optional, isolated Chromium-enabled PizzINT transport. Keep the backend
# database runtime and pinned scraper dependencies in separate locked venvs;
# only the vetted Scrapling fetcher packages join the import path. Chromium
# is never installed into the default backend/market collector image.
FROM pizzint-collector AS pizzint-collector-browser
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright HOME=/tmp
COPY apps/scraper/pyproject.toml apps/scraper/uv.lock /opt/pizzint-scraper/
RUN uv sync --project /opt/pizzint-scraper --locked --no-dev --group browser --no-install-project \
    && sed -i 's|http://deb.debian.org/|https://deb.debian.org/|g' /etc/apt/sources.list.d/debian.sources \
    && /opt/pizzint-scraper/.venv/bin/python -m playwright install --with-deps chromium
COPY apps/scraper/src/autoaxe_scraper/scrapling_chain.py /opt/pizzint/autoaxe_scraper/
ENV PYTHONPATH=/opt/pizzint:/opt/pizzint-scraper/.venv/lib/python3.12/site-packages
USER 10001

FROM backend AS equity-collector
USER root
RUN uv sync --locked --no-dev --group collection-smoke
USER 10001
CMD ["/app/.venv/bin/python", "-m", "autoaxe.entrypoints.equity_cli"]

FROM backend AS api
EXPOSE 8000
CMD ["/app/.venv/bin/uvicorn", "autoaxe.entrypoints.api:app", "--host", "0.0.0.0", "--port", "8000"]
