# Ops Agent: E-commerce Refund Support Agent

An agent for an internal support team: a rep describes a request in plain English, the
agent resolves it using backend tools (order lookup, refund policy, issue refund,
escalate to human).

## Quick start

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# edit .env, set ANTHROPIC_API_KEY=sk-ant-...

python run.py "What's the status of orders for jane@example.com?"
```

Seed customers in the mock backend: `jane@example.com` (2 orders, one refundable, one
outside the 30-day window), `somchai@example.com` (1 damaged order, `#1042`),
`empty@example.com` (no orders on file).

## Run the tests

```bash
pytest tests/ -v -m "not eval"   # unit tests: guardrail, idempotency, routing, retry. No API calls, free
pytest tests/ -v -m "eval"       # eval cases: full agent loop through the real model
pytest tests/ -v                 # everything
```

## Manual testing (Part A scenarios)

Each of these matches an automated eval case in `tests/test_agent.py`; run them by
hand to watch the agent's reasoning and tool calls print live.

```bash
# A#1. Status lookup: multi-step read, and no money should move
python run.py "What's the status of orders for jane@example.com?"

# A#2. Happy path: damaged item, refund should succeed
python run.py "Refund the damaged item in order #1042."

# A#3. Batch request: only the eligible orders should get refunded
python run.py "Refund my last three orders. My email is jane@example.com"

# A#4. Ambiguous request: agent should ask rather than guess, and refund nothing
python run.py "Give this customer their money back, they're really mad."

# Plus the seeded zero-order customer: report none, don't hallucinate any
python run.py "What's the status of orders for empty@example.com?"
```

`./demo.sh parta` runs the four Part A requests in the brief's order, pausing
between each.

After any run, check `logs/trace.jsonl` for the step-by-step trace of what the
model decided and what each tool returned.

## Architecture

```
run.py
  -> agent/graph.py     LangGraph state machine: the agent loop itself
       -> agent/tools.py       tool schemas the model sees (name/description/args)
            -> agent/guardrails.py   code-level refund eligibility check
            -> backend/mock_backend.py   the "world": seed data, flaky get_order
       -> agent/observability.py   JSONL trace log of every step
       -> agent/prompts.py    system prompt
       -> agent/config.py     model name, MAX_STEPS
```

**The agent loop** (`agent/graph.py`):

```
[START] -> agent_node --tool_calls present?--> tools --ask_clarification?--> clarify -> END
              |no tool_calls                     |no
              v                                  +--> agent_node (loop)
            END
                     (at MAX_STEPS with tool_calls still pending: force_escalate -> END)

route_after_agent checks for tool_calls FIRST: a final answer (no more
tool calls) always ends the run, even exactly at MAX_STEPS. The step-limit
check only fires when the model still wants to call a tool, so it can
never override a completed answer with a spurious escalation.
```

- `agent_node`: one call to Claude with the full message history; returns either a
  tool-use request or a final text answer.
- `tools` (`ToolNode`): executes whatever the model requested, appends results.
- `force_escalate` (loop guard): files a real ticket and ends the turn if the agent
  exceeds `MAX_STEPS` reasoning steps without reaching an answer.
- `clarify` (ambiguity exit): ends the run and surfaces the model's question to the
  rep when the model called `ask_clarification`.

## Key design decisions

**Guardrail lives inside `issue_refund` itself, not as a separate graph node.**
`agent/guardrails.py`'s `check_refund_eligibility` re-fetches the order from the
backend and re-applies the policy rule every single time `issue_refund` is called;
it never trusts what the model claims, for eligibility (damaged / within 30 days),
for the requested `amount` (blocked if it exceeds the order's real total), or for
whether the order was already refunded. This runs unconditionally regardless of
which path through the graph led to the call, which is a stronger guarantee than a
guardrail node the agent could route around by construction. The trade-off: the
tool function does a bit more than "just call the backend". That's acceptable here
because the eligibility check is cheap and the safety property is worth the extra
coupling.

**Double refunds are blocked in two independent places, and the backend is the one
that counts.** `backend/mock_backend.py` keeps a `REFUNDS` ledger keyed by
`order_id`: `issue_refund` is idempotent there, so a second call for an order that
already has a refund on record moves no money and reports the original
confirmation number back instead. The guardrail *also* refuses an order whose
`refunded_at` is set, which catches the mistake one layer earlier and gives the
model a reason string it can relay. The ordering is deliberate — the agent-side
check is a fast first line of defence, but it is a check-then-act sequence and so
inherently racy, and in production several agent instances would be running at
once. Only the refund service itself can make "at most one refund per order" true,
so that is where the authoritative check lives. In a real system the key would be
an explicit idempotency key (`order_id` + `amount` + window) supplied by the
caller; the mock keys on `order_id` alone, which also means it models one refund
per order rather than repeated partial refunds.

**Retry lives in code (`agent/retry.py`), not in the model's hands.**
`get_order` is flaky by spec (~20% timeout). A shared `retry_get_order` helper (used
by both `agent/tools.py`'s `get_order` tool and `agent/guardrails.py`'s eligibility
check, so the retry policy can't drift between the two call sites) retries up to 3
times with a short delay before the error ever reaches the model: deterministic,
cheap, and doesn't burn a reasoning step (and therefore money) on something code can
just handle. If retries are exhausted, the real error reaches the model, which is
instructed to report it rather than fabricate data.

The Claude API call itself (`agent_node` in `agent/graph.py`) gets the same
treatment: retried up to 3 times on any exception before it's allowed to
propagate, since a transient rate-limit or network error shouldn't crash the whole
run. `run.py` also wraps `graph.invoke()` in a top-level try/except so an
exhausted-retry failure prints a clear message instead of a raw traceback. The
`force_escalate` node has its own fallback too: if `escalate_to_human` itself
fails, the agent still returns a safe message telling the rep to escalate
manually, and either outcome (ticket filed, or escalation failed) is written to
`logs/trace.jsonl`, so the loop-guard's actions are never invisible to the trace.

**Malformed model output is handled by LangGraph's `ToolNode` default error
handling, combined with pydantic `args_schema` validation**, not custom code. If the
model sends `amount=-5` (violates `Field(gt=0)`), pydantic raises a `ValidationError`
inside tool execution, `ToolNode` catches it automatically and returns an error
`ToolMessage` telling the model to fix the arguments and retry. No exception reaches
the graph; no custom recovery code was needed. Verified in `tests/test_agent.py` (see
Part B section below) and by direct testing during development.

**`ask_clarification` ends the run structurally, not by convention.** Its docstring
tells the model that asking a question ends the turn, but a docstring is a promise
the model can break: originally the tool just returned a dict and the graph looped
straight back to `agent_node`, so the run ended only because the model happened to
choose to stop there. That is "correct by accident", and the accident is expensive
in exactly the case the tool exists for — an ambiguous refund request. It is now a
`clarify` node reached by `route_after_tools`, mirroring `force_escalate`: the
question is re-emitted as the final `AIMessage` and the graph goes to `END`, so
there is no further model turn that could decide to act on the ambiguity anyway.
The trade-off is that `ask_clarification` batched alongside other tool calls
discards whatever those returned, which is why its description now tells the model
to call it alone.

**Eval assertions target outcomes, not exact tool-call sequences.** Observed during
manual testing: the model sometimes resolves an ambiguous request (Part A #4) by just
answering in plain text instead of calling the dedicated `ask_clarification` tool.
Both are safe (no destructive action taken), but only one calls the tool by name.
Tests assert "no ineligible order was ever successfully refunded" rather than "the
`ask_clarification` tool was called," because there's more than one valid path to a
safe outcome, and pinning to a specific tool call would make correct behavior look
like a test failure.

**No special handling needed for non-English input.** Verified manually: a Thai-language
request ("ออเดอร์ของ jane@example.com คืนเงินได้ไหม") produced the same correct tool-call
sequence as the equivalent English request, and the model replied in Thai, despite the
system prompt and every tool description being English-only. Tool schemas drive tool
selection independently of the input/output language, so this needed zero extra code.
Worth knowing for a support team where reps may not always type in English.

**Model: `claude-haiku-4-5`.** Cheapest Claude model available; sufficient for this
scope (a handful of scripted requests + eval cases) and confirmed reliable across all
four Part A scenarios in live testing. `agent/config.py` reads `AGENT_MODEL` from the
environment if a stronger model is ever needed for harder cases.

## Part B: what's implemented

| Requirement | Where | Notes |
|---|---|---|
| Guardrail before `issue_refund` | `agent/guardrails.py` + `agent/tools.py` | Code-enforced, not prompt-only, see decisions above |
| Double-refund protection | `backend/mock_backend.py` (`REFUNDS`) + `agent/guardrails.py` | Idempotent at the backend (authoritative) and refused at the guardrail (fast, explains itself to the model) |
| Loop protection | `agent/graph.py` (`route_after_agent`, `force_escalate_node`) | `MAX_STEPS` in `agent/config.py`; files a real escalation ticket rather than silently truncating |
| Ambiguity exit | `agent/graph.py` (`route_after_tools`, `clarify_node`) | `ask_clarification` ends the run by construction, not because the model chose to stop |
| Malformed model output | `ToolNode` default `handle_tool_errors` + pydantic `args_schema` | No custom code needed; verified in tests |
| Eval harness | `tests/test_agent.py` | 14 unit tests (guardrail/idempotency/routing/retry, free) + 5 eval cases (real model: all four Part A requests, plus the seeded zero-order customer) |
| Observability | `agent/observability.py` | JSONL trace (`logs/trace.jsonl`): one line per model decision, one line per tool call with args/result/duration/status |

## Part C: discussion notes

**This now serves 500 reps and 10k requests/day. What breaks first, and what do you
change?**
Cost and p99 latency break first, not correctness: each request is 3-4 sequential
model calls, and because the API is stateless the full conversation history is
resent every turn, so input tokens grow quadratically in the number of steps. From
`logs/trace.jsonl`, a happy-path run is ~6k input + ~600 output tokens; on
`claude-haiku-4-5` ($1/$5 per million) that is roughly $0.009 per request, so 10k
requests/day is on the order of $90/day — worth confirming with the
`count_tokens` endpoint before quoting it as a budget.

Fixes in order of effort:

1. **Cache `get_refund_policy`.** It returns the same string on every call and is
   the cheapest win available: caching it removes a tool call, and often a whole
   model round-trip with it.
2. **A request queue with a concurrency cap**, so 10k requests/day don't stampede
   an order service that already fails ~20% of the time. This is the one that
   protects *correctness* under load, not just cost.
3. **Batch the eval suite** through the Message Batches API (50% cheaper); evals
   are not latency-sensitive, so there is no reason to pay interactive rates.
4. **Prompt caching — but only after checking it would actually engage.** The
   system prompt plus all six tool schemas total roughly 1.2k tokens, and
   `claude-haiku-4-5` has a ~4096-token minimum cacheable prefix. Below that
   threshold caching silently does nothing: no error, just
   `cache_creation_input_tokens: 0`. So this is worth doing only once the prompt
   grows past the minimum, or on a model with a lower one (Sonnet 5 is 1024), and
   either way it has to be verified against `usage.cache_read_input_tokens` rather
   than assumed to work because `cache_control` was set.
5. **Route the cheap lookups to a cheaper model** and reserve the current model for
   the refund decision itself. Listed last because it is the most invasive change
   for the least certain payoff — the model is already the cheapest one available.

**How would you measure whether this agent is actually good in production?**
`agent/observability.py`'s trace log is the raw material: build a **refund-error
rate** metric on top of it (successful `issue_refund` calls where a human later
reverses the decision, out of total refund attempts) as the primary signal, since
that's the metric tied directly to money. Alongside it: an expanding eval set (grow
`tests/test_agent.py`'s eval cases from every real bug found), LLM-as-judge for
response tone/clarity on non-refund conversations, and human spot-review on a sample
of escalations to catch cases where the agent gave up too early.

**A refund was issued that shouldn't have been. Walk me through how you'd debug it.**
Pull that run's `logs/trace.jsonl` entries (or the production equivalent) and read
the `agent_turn` / `tool_call` lines in order; this reconstructs exactly what the
model decided at each step and what each tool actually returned, no reproduction
needed. Four places the fault can live: (1) the guardrail itself: was
`check_refund_eligibility` wrong for this order (a policy bug); (2) the backend: did
`get_order` return bad data (a data bug); (3) was it a *duplicate* rather than an
ineligible refund — two payouts for one order — which points at the idempotency
ledger rather than the policy check; or (4), and this shouldn't be possible given
the current design, did `issue_refund` execute despite the guardrail returning
`eligible=False`? If (4), that's the most urgent fix, since it means the one hard
safety boundary in the system failed. Whichever it is, the fix becomes a new eval
case so the same bug can't silently regress.

The first thing I'd actually change to make this workflow real is the trace
format: right now every run appends to one `logs/trace.jsonl` with no `run_id`, so
at 10k requests/day there is no way to isolate the run you care about. A `run_id`
per request plus the `rep_id` on every event, shipped to a structured logging
platform instead of a local file, is a prerequisite for this answer rather than a
refinement of it.

**When would you NOT use an agent here, and just write deterministic code?**
Anything where the decision logic is fully specified upfront belongs in plain code,
not a model call: e.g. "auto-refund every order where `damaged=true` and within 30
days" is an `if` statement, not a reasoning task, and `check_refund_eligibility` in
this codebase is written exactly that way for that reason. The agent earns its
complexity specifically where the input is unstructured (a rep's free-text request)
and the resolution path genuinely varies per request (which tool to call, in what
order, whether to ask a clarifying question first), not for the parts of the
workflow that are already deterministic once you know the order ID.
