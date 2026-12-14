# mcp-guardrails

An MCP server that shows how to let AI agents use your data without trusting them blindly:

- every caller has its **own API key**, and each key can use **only the tools you allow**;
- keys are **stored as hashes**, **expire** and can be **revoked**;
- **every tool call is logged**, allowed or not;
- a **grounding check** flags any number or citation in an answer that didn't come from a tool result.

It's built on the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (v2) and works with Claude Desktop, Claude Code or any MCP client, over stdio or Streamable HTTP.

I build MCP servers and AI agents for production use; this repo shows the patterns I use, on sample data. The shop, products, sales and policies here are **fictional**.

## What it guards

| Guardrail | How |
|---|---|
| Access per key, denied by default | Each key has groups (`catalog`, `sales`, `docs`, `verify`). A tool runs only if the key has its group. A tool that isn't registered in `TOOL_GROUPS` can't be called by anyone. |
| Tool list per key | `tools/list` shows only the tools the key may call. With no valid key, the list is empty. |
| Keys stored as hashes | Keys are random 256-bit tokens, shown once. Only their SHA-256 hash is stored. They expire (30 days by default) and can be revoked at once. |
| Audit log | Every tool call: who, which tool, the arguments, the outcome (`ok`, `denied`, `error`), how long it took, and the result of allowed calls. |
| Answers grounded in tool results | `verify_answer` checks every number and `[source:...]` citation in an answer against the results **this key** received in the last hour. |

## How it works

```mermaid
flowchart LR
    C["MCP client<br/>(Claude Desktop, Claude Code, an agent)"] -->|"API key<br/>(Bearer header or stdio env)"| G["Guardrails middleware"]
    G -->|"no key, or expired / revoked"| X["Denied"]
    G -->|"tool outside the key's groups"| X
    G -->|"allowed"| T["Tools<br/>catalog · sales · docs"]
    X --> L[("Audit log<br/>SQLite")]
    T --> L
    V["verify_answer"] -->|"reads this key's results"| L
```

All the checks live in one server middleware (`Guardrails` in [`server.py`](src/mcp_guardrails/server.py)) that sees every request before any tool runs. A new tool can't skip them: if nobody registers a group for it, it's denied.

## Quick start

```bash
git clone https://github.com/surajsyadav/mcp-guardrails
cd mcp-guardrails
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest

# Create a key (it's printed once), then start the HTTP server
mcp-guardrails keys create --name my-laptop --groups catalog,sales,docs,verify --days 30
mcp-guardrails serve --http        # http://127.0.0.1:8000/mcp
```

### Claude Code

```bash
claude mcp add --transport http guardrails http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer mcpg_..."
```

### Claude Desktop (stdio)

```json
{
  "mcpServers": {
    "guardrails": {
      "command": "/path/to/mcp-guardrails/.venv/bin/mcp-guardrails",
      "args": ["--db", "/path/to/guardrails.db", "serve"],
      "env": { "MCP_GUARDRAILS_KEY": "mcpg_..." }
    }
  }
}
```

Over stdio the key comes from `MCP_GUARDRAILS_KEY`. Over HTTP only the request's `Authorization: Bearer` header counts.

### Docker

```bash
docker build -t mcp-guardrails .
docker run -d --name guardrails -p 8000:8000 -v guardrails-data:/data mcp-guardrails
docker exec guardrails mcp-guardrails keys create --name agent --groups catalog,sales,docs,verify
```

## Tools

| Tool | Group | Returns |
|---|---|---|
| `whoami` | any valid key | The key's name, groups and the tools it can call |
| `list_products` | `catalog` | Products with prices, optionally for one category |
| `monthly_sales` | `sales` | Units and revenue per product for a month from `2026-01` to `2026-06` |
| `search_docs` | `docs` | Matching policy documents (returns, shipping, warranty), each with a `source_id` |
| `verify_answer` | `verify` | Which numbers and citations in an answer are backed by this key's tool results |

Every result carries a `source_id` (`catalog`, `sales:2026-03`, `doc:returns`) for the model to cite as `[source:sales:2026-03]`.

## Example: catching a made-up number

A key with the `sales` and `verify` groups calls `monthly_sales` for `2026-05`, then checks two answers:

```text
verify_answer("May revenue: $21,298.80 [source:sales:2026-05]")
  -> ok: true,  supported: ["21,298.80"]

verify_answer("May revenue: $50,000 [source:sales:2026-05]")
  -> ok: false, unsupported: ["50,000"]
```

The check is strict on purpose:

- **Numbers:** a number must equal one the tools returned, or round to it at the precision written in the answer (`$12,346` for `12345.67`). Percentages also match their fraction form (`12.5%` for `0.125`).
- **Skipped:** ISO dates, and counting words from 0 to 10 ("the top 3 products").
- **Citations:** a citation must name a `source_id` the tools returned.
- **Per key:** results from other keys don't count.

## Keys and the audit log

```bash
mcp-guardrails keys create --name analyst --groups sales,verify --days 7
mcp-guardrails keys list
mcp-guardrails keys revoke key_1a2b3c4d
mcp-guardrails audit --limit 20
```

```text
2026-12-14 23:09 UTC  ok      claude-desktop   verify_answer  {"answer": "May revenue: $50,000 [source:sales:2026-05]"}
2026-12-14 23:09 UTC  denied  claude-desktop   list_products  {}  [key groups: docs, sales, verify]
2026-12-14 23:09 UTC  ok      claude-desktop   monthly_sales  {"month": "2026-05"}
```

Keys and the audit log are kept in one SQLite file: `guardrails.db`, or whatever `--db` / `MCP_GUARDRAILS_DB` names.

## Design notes

- **Why SHA-256 and not bcrypt for keys:** bcrypt and similar hashes slow down guessing of human-chosen passwords. These keys are 256-bit random tokens, so there's nothing to guess, and a fast hash keeps lookups cheap.
- **No identity from stdio over HTTP:** the server can be started with a stdio key, but an HTTP request without a valid `Authorization` header is still denied. The tests check this.
- **Results are stored for verification:** the audit log keeps the result of each allowed call, which is what `verify_answer` compares against. Size it, or prune it, to fit your retention rules.
- **What this doesn't do:**
  - **Rate limiting:** there is none.
  - **TLS:** run HTTP behind a proxy that provides it.
  - **Multiple instances:** SQLite fits one instance; use PostgreSQL for more.
  - **Signing in people:** use OAuth for that, which the MCP SDK supports. API keys suit agents, services and internal tools.

## Tests

```bash
pytest
```

24 tests:
- **API keys:** creation, hashing, expiry and revocation.
- **Grounding check:** how numbers and citations are matched.
- **End to end:** a real MCP client against the server, in-process and over HTTP. These cover the tool lists per key, denials, the audit log, `verify_answer`, and checking that keys can't see each other's results.

## License

MIT
