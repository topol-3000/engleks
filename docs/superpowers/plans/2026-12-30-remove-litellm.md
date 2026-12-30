# Remove LiteLLM Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The API calls Claude Haiku 5.5 directly, and LiteLLM and Ollama disappear from code, stacks and docs.

**Architecture:** A new `ClaudeRewriter` adapter implements the existing `TextRewriter` port with the official SDK. Domain, use case, transport, DB and bot are untouched. The adapter lands first beside the old one, then the app and its configuration switch, then the leftovers are deleted.

**Tech Stack:** Python 3.14, `anthropic` 2.x (built on `httpx2`), Pydantic, pytest, Docker Compose, Railway IaC.

**Spec:** [docs/superpowers/specs/2026-12-30-remove-litellm-design.md](../specs/2026-12-30-remove-litellm-design.md) (approved, including its section 5 changes)

## Global Constraints

- Branch `refactor/remove-litellm`. Follow `AGENTS.md`; add dependencies only with `uv add`.
- `model="claude-haiku-5-5"`, `max_tokens=16000`, effort `"high"`, `max_retries=1`; module constants, not settings.
- Prices: $0.10 / 1M input tokens, $0.50 / 1M output tokens, computed as `Decimal`.
- Never send `temperature` or `thinking`. Prompt stays `process_text.v6`, unedited.
- Never log the user's text or the model's output, at any log level.
- No DB migration and no change to `packages/contracts`.
- Files under `docs/superpowers/` are history: do not edit older ones.
- Never read or edit `.env`; the user updates it.

## Review Focus

Each line is pinned by a test in the task named.

1. Anthropic is overloaded (529) once, then answers: the user gets the result, and usage is counted once (Task 1).
2. A 200 whose body is not a message (the SDK returns a `str`, or a `Message` with `usage=None`): `RewriteFailed("malformed_response")`, not a 500 (Task 1).
3. Thinking uses up `max_tokens`, so there is no text block: reason `max_tokens`, tokens still counted (Task 1).
4. The user's text contains `</text>` or instructions: sent verbatim as the user message only (Task 1).
5. The key is missing or empty, for example only the old `API_LLM_API_KEY` is set: startup fails naming `anthropic_api_key` (Task 2).

---

### Task 1: `ClaudeRewriter`

**Files:**
- Create: `apps/api/src/engleks_api/infra/llm/claude_rewriter.py`, `apps/api/tests/unit/test_claude_rewriter.py`
- Modify: `apps/api/pyproject.toml`, `uv.lock` (via uv), `pyproject.toml` (import-linter), `apps/api/src/engleks_api/logging_setup.py`, `apps/api/src/engleks_api/infra/llm/schema.py` (comment only)
- Test: `apps/api/tests/unit/test_logging_setup.py`

**Interfaces:**
- Consumes: `LLMRewrite` from `infra/llm/schema.py`; `Language`, `RewriteFailed`, `RewriteOutcome`, `Usage` from `domain/text_processing.py`.
- Produces: `ClaudeRewriter(api_key: str, timeout_s: float, *, http_client: DefaultAsyncHttpxClient | None = None)` with `async rewrite(text: str) -> RewriteOutcome` and `async aclose() -> None`; constant `PROMPT_VERSION = "process_text.v6"`.

- [ ] **Step 1: Add the dependency**

Run: `uv add --package engleks-api 'anthropic>=2.25'`

- [ ] **Step 2: Write the failing adapter tests**

In `test_claude_rewriter.py`, reuse `Handler`, `TEXT`, `V6_PROMPT`, `VALID`, `recording` and `raises` from `test_proxy_rewriter.py` (copy them; that file is deleted in Task 2). New helpers:

```python
def message(
    text: str | None, *, stop_reason: str = "end_turn", tokens: tuple[int, int] = (100, 50)
) -> httpx2.Response:
    # Like the real API: a thinking block comes before the text.
    content: list[dict[str, str]] = [{"type": "thinking", "thinking": "", "signature": "s"}]
    if text is not None:
        content.append({"type": "text", "text": text})
    return httpx2.Response(
        200,
        json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1]},
        },
    )


def make(handler: Handler) -> ClaudeRewriter:
    client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    return ClaudeRewriter("sk-test", 5, http_client=client)
```

An autouse fixture removes the SDK's retry delay: `monkeypatch.setattr("anthropic._base_client.INITIAL_RETRY_DELAY", 0)`. If that has no effect in the installed version, accept the ~0.5 s delay instead of patching deeper.

Tests and assertions:

| Test | Asserts |
|---|---|
| `test_valid_reply` | same language, output, explanations and `llm_response` as the old test; `usage == Usage("claude-haiku-5-5", "process_text.v6", 100, 50, Decimal("0.000035"))` |
| `test_request_shape` | path `/v1/messages`; `sk-test` is in the auth header; body `model`, `max_tokens`, `output_config["effort"]` equal the constraints; `output_config["format"] == {"type": "json_schema", "schema": LLMRewrite.model_json_schema()}`; `"temperature"` and `"thinking"` not in body; `messages == [{"role": "user", "content": "<text>He go home.</text>"}]`; `TEXT not in body["system"]` |
| `test_user_text_is_wrapped_verbatim` | the old test's text, in `messages[0]["content"]` |
| `test_system_prompt_is_v6_verbatim` | `body["system"] == V6_PROMPT.read_text().rstrip("\n")` |
| `test_unusable_output_fails_and_counts_usage` | parametrized over the old `test_invalid_twice_fails` values; reason `invalid_output`; exactly 1 request; usage tokens `(100, 50)`, cost `Decimal("0.000035")` |
| `test_other_stop_reasons_fail_and_count_usage` | parametrized `refusal`, `max_tokens`, each with `message(None, stop_reason=...)`; reason equals the stop reason; usage tokens `(100, 50)` |
| `test_call_failures` | `ReadTimeout` → `timeout`, `ConnectError` → `connection_error`, 503 → `http_503`, 401 → `http_401`; `usage is None`; 2 requests each, but 1 for 401 |
| `test_malformed_success_body` | bodies `text="<html>oops</html>"` and `json={"hello": 1}` → `malformed_response`, `usage is None` |
| `test_overloaded_once_then_succeeds` | replies `[Response(529), message(VALID)]`; 2 requests; usage tokens `(100, 50)` |
| `test_logs_call_without_text` | one `llm_call` event with keys `model, prompt_version, tokens_in, tokens_out, cost, duration_ms`; neither `TEXT` nor `"He goes home"` in any log value |

- [ ] **Step 3: Write the failing log-privacy test**

In `test_logging_setup.py`, following that file's existing setup and cleanup style, add `test_sdk_debug_logs_never_contain_user_text`: call `configure_logging("json", "DEBUG", stream)`, run `ClaudeRewriter.rewrite("secret words")` against a mock transport returning a valid message, then assert `"secret words" not in stream.getvalue()`.

- [ ] **Step 4: Run them to see them fail**

Run: `uv run pytest apps/api/tests/unit/test_claude_rewriter.py apps/api/tests/unit/test_logging_setup.py -v`
Expected: import error for `claude_rewriter`.

- [ ] **Step 5: Implement `claude_rewriter.py`**

- Move the Jinja environment and prompt rendering over from `proxy_rewriter.py` unchanged.
- Client: `AsyncAnthropic(api_key=..., timeout=timeout_s, max_retries=1, http_client=http_client)`.
- Call `messages.create`, not `messages.parse`: `parse` raises before `usage` can be read. Leave a comment saying so.
- Map exceptions in this order: `APITimeoutError` → `timeout`; `APIConnectionError` → `connection_error` (it is the parent of the timeout error); `APIStatusError` → `http_<status_code>`. Raise `from None`.
- Before reading the reply, treat a non-`Message` or a missing `usage` as `malformed_response`.
- Build `Usage` (model from `message.model`), log `llm_call`, and only then check `stop_reason` and validate. Every later failure passes that `usage` to `RewriteFailed`.
- Validate the last `text` block, or `""` if there is none.

Update the comment in `schema.py` that mentions the proxy and OpenAI: the schema goes to Claude, and length rules stay on our side.

- [ ] **Step 6: Silence the SDK's logger**

At the end of `configure_logging`, beside the SQLAlchemy line: `logging.getLogger("anthropic").setLevel(logging.WARNING)`, with a comment that its DEBUG logs contain request bodies.

- [ ] **Step 7: Update import-linter**

In root `pyproject.toml`, replace `"litellm"` with `"anthropic"` in the "Pure core" and "Contracts depend only on pydantic" lists.

- [ ] **Step 8: Verify and commit**

Run: `uv run pytest apps/api/tests/unit -v && make lint`
Expected: all pass, import contracts kept.

```bash
git add apps/api pyproject.toml uv.lock
git commit -m "feat(llm): add an adapter that calls Claude directly"
```

---

### Task 2: Switch the app and its configuration

**Files:**
- Modify: `apps/api/src/engleks_api/config.py`, `apps/api/src/engleks_api/main.py`, `.env.example`, `compose.yaml`, `compose.prod.yaml`, `.railway/railway.ts`, `apps/api/pyproject.toml`, `pyproject.toml`, `uv.lock`
- Delete: `apps/api/src/engleks_api/infra/llm/proxy_rewriter.py`, `apps/api/tests/unit/test_proxy_rewriter.py`
- Test: `apps/api/tests/unit/test_config.py`; `apps/api/tests/integration/` `conftest.py`, `test_readyz.py`, `test_llm.py`, `test_redeem.py`, `test_repositories.py`, `test_texts.py`

**Interfaces:**
- Consumes: `ClaudeRewriter(api_key, timeout_s)` from Task 1.
- Produces: `Settings.anthropic_api_key: SecretStr` (env `API_ANTHROPIC_API_KEY`, secret file `api_anthropic_api_key`); `Settings.llm_timeout_s` unchanged; `llm_base_url`, `llm_model`, `llm_api_key` gone.

- [ ] **Step 1: Update the config tests**

Rename `llm_api_key` to `anthropic_api_key` (and the env and file names) throughout `test_config.py`. Reduce `test_llm_defaults` to `llm_timeout_s == 60`. Add:

```python
@pytest.mark.parametrize("value", [None, ""])
def test_anthropic_key_is_required(monkeypatch, value):
    monkeypatch.delenv("API_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("API_LLM_API_KEY", "old-key")
    if value is not None:
        monkeypatch.setenv("API_ANTHROPIC_API_KEY", value)
    with pytest.raises(ValidationError, match="anthropic_api_key"):
        Settings(
            db_connection_string=SecretStr(DB_URL), service_token=SecretStr("t"), _env_file=None
        )
```

Run: `uv run pytest apps/api/tests/unit/test_config.py -v`
Expected: FAIL on `anthropic_api_key`.

- [ ] **Step 2: Switch the code**

- `config.py`: `anthropic_api_key: SecretStr = Field(min_length=1)`; remove the three old fields.
- `main.py`: build `ClaudeRewriter(settings.anthropic_api_key.get_secret_value(), settings.llm_timeout_s)`.
- Delete the old adapter and its test.
- Run `uv remove --package engleks-api httpx2`, then `uv add --dev httpx2` (the API's tests import it).

- [ ] **Step 3: Update the integration tests**

- Rename the setting in `conftest.py` and `test_readyz.py`.
- Replace the `ollama...` model names in `test_redeem.py`, `test_repositories.py` and `test_texts.py` with `claude-haiku-5-5`.
- `test_llm.py`: build `ClaudeRewriter`; the comment says it calls the real API with `API_ANTHROPIC_API_KEY` from `.env`. Replace `test_stored_model_is_upstream_not_alias` with `test_usage_is_reported`, asserting `out.usage.model.startswith("claude-haiku-5-5")`, `tokens_in > 0` and `cost > 0`.

- [ ] **Step 4: Update the runtime configuration**

- `.env.example`: replace the three `API_LLM_*` connection lines with `API_ANTHROPIC_API_KEY=replace-with-anthropic-key`, keep `API_LLM_TIMEOUT_S`, and delete the whole "LiteLLM proxy" section. The `BOT_PROCESS_TIMEOUT_S` comment stays true (one retry).
- `compose.yaml`: apply spec section 5. The API secret becomes source `anthropic_api_key`, target `api_anthropic_api_key`, from `API_ANTHROPIC_API_KEY`. `postgres` keeps only the `postgres_password` secret and the `pgdata` volume. Remove the whole `networks` block.
- `compose.prod.yaml`: `API_ANTHROPIC_API_KEY: ${API_ANTHROPIC_API_KEY:?set API_ANTHROPIC_API_KEY}` on `migrate` and `api`; remove the `API_LLM_*` lines; fix the header comment.
- `.railway/railway.ts`: `API_ANTHROPIC_API_KEY: preserve()` replaces the three `API_LLM_*` entries.

- [ ] **Step 5: Verify**

```bash
docker compose --env-file .env.example config --services | sort
API_DB_CONNECTION_STRING=x API_SERVICE_TOKEN=x API_ANTHROPIC_API_KEY=x BOT_TELEGRAM_TOKEN=x BOT_SERVICE_TOKEN=x \
  docker compose --env-file /dev/null -f compose.prod.yaml config --quiet && echo prod-ok
make lint && make test
```

Expected: `api bot migrate postgres` only; `prod-ok`; lint and tests pass.

- [ ] **Step 6: Commit**

```bash
git add -A apps .env.example compose.yaml compose.prod.yaml .railway pyproject.toml uv.lock
git commit -m "feat(llm)!: call Claude Haiku directly instead of the LiteLLM proxy"
```

---

### Task 3: Delete the leftovers and update the docs

**Files:**
- Delete: `litellm/`, `postgres/`
- Modify: `Makefile`, `pyproject.toml`, `.pre-commit-config.yaml`, `AGENTS.md`, `README.md`, `docs/architecture.md`, `docs/deployment/railway.md`

- [ ] **Step 1: Delete code and tooling**

- `git rm -r litellm postgres`, then remove any leftover `__pycache__` in those two folders.
- `Makefile`: remove `litellm-image`, `llm-key`, their `.PHONY` names, `TRIVY_DOCKER`, the image scan and its comments, and the shellcheck line in `lint`.
- `pyproject.toml`: drop `litellm/tests` from `testpaths`.
- `.pre-commit-config.yaml`: remove the shellcheck repo.

- [ ] **Step 2: Update the docs**

- `README.md`: quick start is `make install`, copy `.env`, set `API_ANTHROPIC_API_KEY` and `BOT_TELEGRAM_TOKEN`, `make up`. Host runs need only `make dev-db`. Delete the Admin UI, Ollama and "Existing dev volume" parts.
- `AGENTS.md`: fix the test command, production row, layout and Compose lines. Rule 3 names `anthropic` in place of `litellm`. The "LLM-backed task" row says: adapter in `infra/llm/` that calls Claude through the `anthropic` SDK and validates into an infra Pydantic model (see `ClaudeRewriter`). The "OpenAI-compatible endpoint" rule becomes: the API calls only Claude, through the official `anthropic` SDK, inside `infra/llm/`; model, effort and prices are constants in the adapter, and prices change together with the model. Drop "(including the retry's schema correction)".
- `docs/architecture.md`: diagram, LLM Gateway bullets (schema enforced by Claude, validated with Pydantic, no corrective retry), the `down -v` warning (it now wipes only the local database) and the runtime section.
- `docs/deployment/railway.md`: diagram, prose, cost line and secrets table (`API_ANTHROPIC_API_KEY`, from the Claude Console, sealed). The final check becomes "Anthropic being unreachable does not fail a deploy". Add the spec's section 8 rollout as a short "Moving off LiteLLM" section, without naming the old product more than needed; it is the one allowed mention.

- [ ] **Step 3: Verify**

```bash
git grep -il 'litellm\|ollama' -- ':!docs/superpowers'   # expected: docs/deployment/railway.md only
git grep -n 'API_LLM_\(API_KEY\|BASE_URL\|MODEL\)' -- ':!docs/superpowers' ':!docs/deployment' # expected: only test_config.py
make lint && make test && make scan
```

- [ ] **Step 4: Commit**

```bash
git add -A litellm postgres Makefile pyproject.toml .pre-commit-config.yaml AGENTS.md README.md docs/architecture.md docs/deployment
git commit -m "chore: delete the LiteLLM proxy, its tooling and its docs"
```

- [ ] **Step 5: Check against the real API (needs the user)**

Ask the user to set `API_ANTHROPIC_API_KEY` in `.env`. Then run `make test-llm` (a few paid Haiku calls) and `make up`, and check that all services are healthy. If the key is not available, report this step as not done.
