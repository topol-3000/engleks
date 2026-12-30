# Remove LiteLLM: Design

Status: approved · Date: 2026-12-30 · Related: [MVP Architecture](../../architecture.md), [Core Slice](2026-11-01-core-slice-design.md), [Railway Deployment](2026-11-12-railway-deployment-design.md)

## 1. Goal

Simplify the app as far as possible. Engleks will use one provider, Anthropic, and one model,
Claude Haiku 5.5, so a proxy that routes between providers no longer earns its place. The API
calls Claude directly and LiteLLM disappears from code, local stack, production and docs.

Done means: no reference to LiteLLM or Ollama outside `docs/superpowers/` (historical records) and the
runbook's migration note,
`make lint && make test` pass, `make test-llm` passes against the real API, and `make up` starts
only `postgres`, `migrate`, `api` and `bot`.

**Non-goals:** other providers or models, prompt changes (`process_text.v6` stays), prompt
caching, streaming, DB or `/v1` contract changes, a replacement for the proxy's admin UI.

**Anti-goal:** a home-made provider abstraction or model registry that replaces the proxy.

## 2. Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Official `anthropic` Python SDK | One new runtime dependency; the SDK handles auth, timeouts, retries and response types |
| B | Anthropic's API over `httpx2` | No new dependency, but we keep our own envelope parsing, error mapping and retries |
| C | Anthropic's OpenAI-compatible endpoint | Smallest diff, but OpenAI-shaped code for a Claude-only app, and schema enforcement is unconfirmed |

A was picked because it leaves the least code to own.

## 3. The adapter

`infra/llm/proxy_rewriter.py` (`ProxyRewriter`) becomes `infra/llm/claude_rewriter.py`
(`ClaudeRewriter`). It still implements the `TextRewriter` port, so domain, use case, transport and
bot do not change.

- **Request:** `AsyncAnthropic.messages.create` with `model="claude-haiku-5-5"`,
  `max_tokens=16000`, the v6 prompt as `system`, the text as the only user message in `<text>` tags,
  and `output_config` holding `effort: "high"` and the JSON schema of `LLMRewrite`. No `temperature`
  (Haiku 5.5 rejects non-default values) and no `thinking` (adaptive by default).
- **Constants, not settings:** model, effort, `max_tokens` and prices live at the top of the module.
- **Response:** take the last `text` block (a `thinking` block can come first) and validate it with
  `LLMRewrite.model_validate_json`. `messages.parse()` is not used: it raises before we can read
  `usage`, and a billed call must still count towards the user's budget.
- **No corrective second call.** Claude enforces the schema. Output that is still unusable fails.
- **Retries:** `max_retries=1` in the SDK. Two 60 s attempts plus backoff fit the bot's 130 s timeout.
- **Cost:** `tokens_in × $0.10/1M + tokens_out × $0.50/1M`, as `Decimal`. These rates apply to
  prompts up to 100K tokens; ours are far below. `cost` stays nullable in the domain and DB.
- **Logging:** `llm_call` keeps its fields except `attempt`; `llm_cost_unknown` goes. The SDK's own
  logger is held at `WARNING`, so `API_LOG_LEVEL=DEBUG` can never log users' text.

Failures map to `RewriteFailed`, which the client still sees as `LLM_UNAVAILABLE`:

| Cause | `reason` | Usage recorded |
|---|---|---|
| Timeout | `timeout` | none |
| Connection failure | `connection_error` | none |
| HTTP error | `http_<status>` | none |
| `stop_reason` other than `end_turn` (`refusal`, `max_tokens`, ...) | the stop reason | yes |
| A 200 whose body is not a message | `malformed_response` | none |
| No text, invalid JSON or blank fields | `invalid_output` | yes |

## 4. Configuration

| Setting | Change |
|---|---|
| `API_LLM_API_KEY` | renamed `API_ANTHROPIC_API_KEY`: a real Anthropic key |
| `API_LLM_TIMEOUT_S` | kept |
| `API_LLM_BASE_URL`, `API_LLM_MODEL` | removed |
| `LLM_UPSTREAM_*`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LITELLM_*`, `COMPOSE_PROFILES` | removed |

The rename lets the new key be set in Railway before the merge, without touching the key the running
release uses.

## 5. Changes that need approval under AGENTS.md

Approving this document approves these:

- **Runtime dependency:** `anthropic>=2.25` in `engleks-api`. `httpx2` is dropped as a direct
  runtime dependency if nothing else in the API imports it.
- **`compose.yaml`:** remove the `litellm` and `ollama` services, the `llm` network, the `ollama`
  volume, the Postgres init script mount and every proxy secret; rename the key's secret.
- **`compose.prod.yaml`:** replace the three `API_LLM_*` entries with `API_ANTHROPIC_API_KEY`
  (on `migrate` too, which builds the full `Settings`).
- **`.railway/railway.ts`:** the same replacement, as `preserve()`.
- **import-linter:** `litellm` becomes `anthropic` in both forbidden lists. The rules stay as strict.
- **Lint tooling:** remove the shellcheck hook and its `make lint` line; no shell scripts remain.

## 6. Deletions and docs

- Delete `litellm/`, `postgres/` and their tests; drop `litellm/tests` from pytest's `testpaths`.
- Makefile: remove `litellm-image` and `llm-key`; `scan` keeps only the filesystem scan.
- Update `.env.example`, `README.md`, `AGENTS.md`, `docs/architecture.md` and
  `docs/deployment/railway.md`. Quick start becomes: put an Anthropic key in `.env`, then `make up`.

## 7. Testing

- Unit tests drive `ClaudeRewriter` through the SDK with an `httpx2.MockTransport`: request shape,
  a leading `thinking` block, cost, every row of the failure table, one retry then failure, and no
  user text in logs at `DEBUG`.
- Config tests cover the renamed key. `make test-llm` calls Haiku with the key from `.env`.

## 8. Rollout

1. Create an Anthropic key for production, ideally in its own workspace with a spend limit, which
   replaces the isolation the virtual key gave.
2. Set `API_ANTHROPIC_API_KEY` in Railway just before merging, then seal it.
3. Merge, then send the bot one message: `/readyz` does not check the LLM.
4. Once it works, shut down the external LiteLLM proxy and revoke its provider keys. This is manual;
   the repo does not manage that proxy. Keep it running until then, so a rollback stays possible.

The Railway apply removes the old `API_LLM_*` variables, so note their values before merging in case
of a rollback (a sealed value cannot be read back; keep the virtual key elsewhere).

Existing local volumes keep an unused `litellm` database and role. They do no harm;
`docker volume rm engleks_ollama` frees the models' disk space.
