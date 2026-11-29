FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml ./
COPY podgraph ./podgraph
RUN pip install --no-cache-dir . && useradd --create-home podgraph

USER podgraph
ENV PODGRAPH_DB=/data/podgraph.db
VOLUME ["/data"]
ENTRYPOINT ["podgraph"]
CMD ["--help"]
