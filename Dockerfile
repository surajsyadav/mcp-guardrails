FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home --uid 1000 app && mkdir /data && chown app /data

USER app
ENV MCP_GUARDRAILS_DB=/data/guardrails.db
VOLUME /data
EXPOSE 8000

CMD ["mcp-guardrails", "serve", "--http", "--host", "0.0.0.0", "--port", "8000"]
