# The gate and the JPEG proxy of a KomaHon server of one's own (compose.yaml).
# Debian's packages, as on the reference server: graphql-core 2.x, psycopg2
# and avifdec exist there for every processor a home server may have.
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-graphql-core python3-psycopg2 libavif-bin \
 && rm -rf /var/lib/apt/lists/*
COPY suwayomi/suwayomi-public-gate suwayomi/suwayomi-jpeg-proxy selfhost/healthcheck.py /app/
USER nobody
CMD ["python3", "-I", "/app/suwayomi-public-gate"]
