# The cookie-free planner (`gplanner plan --serve`) for the Google Cloud VM.
#
# Built from the repo root (.dockerignore keeps only pyproject.toml, README.md, src/
# and data/). It holds no HoYoLAB cookies and no Notion token: the collector on the
# PC reads the account, and this plans from what it pushed (DESIGN.md, M11b phase 3).

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GPLANNER_HOME=/home/planner/app \
    GPLANNER_PLANNER_ONLY=1

RUN useradd --create-home --uid 10001 planner
WORKDIR /home/planner/app

COPY pyproject.toml README.md ./
COPY src ./src
COPY data ./data
RUN pip install . \
    && rm -rf src \
    && mkdir -p .cache out logs \
    && chown -R planner:planner .cache out logs

USER planner
ENTRYPOINT ["gplanner"]
CMD ["plan", "--serve", "--no-log"]
