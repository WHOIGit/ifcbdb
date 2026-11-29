FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1

# geospatial libraries
RUN apt-get update && \
    apt-get install -y binutils git libproj-dev libgdal-dev libpoppler-dev && \
    rm -rf /var/lib/apt/lists/*

# uv package manager (pinned to the version that generated uv.lock)
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache

# dependencies are installed into the project's virtual environment
ENV PATH="/build/.venv/bin:$PATH"

WORKDIR /ifcbdb
COPY ./ifcbdb .

WORKDIR /utilities
COPY ./utilities .

WORKDIR /ifcbdb

EXPOSE 8000

CMD gunicorn --bind :8000 ifcbdb.wsgi:application --reload
