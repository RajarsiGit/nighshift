# nightshift

An incident responder built on LangGraph. An alert comes in, it pulls logs and metrics from
CloudWatch or Grafana, asks Claude for a root-cause hypothesis and posts it to Slack. Then it
**pauses**. When someone replies in the Slack thread, the graph picks up from its persistent
checkpoint, even after a restart or on another process.

```
START ─┬─> gather_logs ────┐
       └─> gather_metrics ─┴─> hypothesize ─> notify ─> await_human ─> triage ─> respond ─┐
            ^                                              ^   (interrupt)                  │
            │ investigate: new info, revise                 │ answer: question             │ resolve
            └───────────────────────────────────────────────┴──────────────────────────────┴─> END
```

* **thread_id = incident id.** Every incident is one LangGraph thread, checkpointed in SQLite
  by default or in Postgres.
* `await_human` calls `interrupt()`. The run stops there and the process can exit. A Slack
  reply resumes it with `Command(resume={"text", "user"})`.
* `triage` uses Claude to classify the reply. **resolve** closes the incident. **answer** replies
  in the thread and waits again. **investigate** gathers evidence again (optionally narrowed with
  a log filter), revises the hypothesis using the humans' notes, and posts a new round. Rounds
  are capped by `NIGHTSHIFT_MAX_ROUNDS`.
* Claude calls use structured outputs (`Hypothesis` and `ReplyDecision` Pydantic models) on
  `claude-opus-5-5`, with the server-side refusal fallback turned on (`fallbacks="default"`).
  If analysis fails for any reason, the bot still posts the raw evidence instead of going quiet.

## Layout

| File | What it does |
|---|---|
| `nightshift/graph.py` | State, nodes, edges |
| `nightshift/app.py` | `Responder`: start / resume / status, wiring, per-incident lock |
| `nightshift/normalize.py` | CloudWatch alarm (SNS), Grafana webhook and generic JSON → `Alert` |
| `nightshift/sources/` | `cloudwatch.py` (Logs Insights + GetMetricData), `grafana.py` (Loki + Prometheus via datasource proxy), `fake.py` (demo data) |
| `nightshift/llm.py` | Prompts, evidence rendering, Claude calls |
| `nightshift/notify.py` | Slack poster (console stand-in when no token) and message formatting |
| `nightshift/persistence.py` | Checkpointer factory and the Slack thread → incident index |
| `nightshift/server.py` | FastAPI: `POST /alerts`, `POST /slack/events`, `GET /incidents/{id}` |
| `nightshift/cli.py` | `nightshift serve / trigger / reply / status` |

## Quick start (no AWS, Grafana or Slack needed)

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
export ANTHROPIC_API_KEY=...          # or `ant auth login`
export NIGHTSHIFT_PROVIDER=fake       # synthetic "DB pool exhausted after deploy" evidence

nightshift trigger examples/generic_alert.json      # posts to console, then pauses
nightshift status  inc-xxxxxxxxxxxx
nightshift reply   inc-xxxxxxxxxxxx "we shrank the DB pool in v2.31.0"   # new process, resumes
nightshift reply   inc-xxxxxxxxxxxx "rolled back, all green"             # -> resolved
pytest
```

## Running for real

Copy `.env.example` and fill it in. Then run `nightshift serve` behind HTTPS.

**Alerts → `POST /alerts`** (set `NIGHTSHIFT_WEBHOOK_TOKEN` and pass it as the
`x-nightshift-token` header or `?token=`):
* *CloudWatch*: alarm → SNS topic → HTTPS subscription to `/alerts?token=...`. The subscription
  confirmation is handled automatically. The alarm's own metric is fetched; add more with
  `CW_EXTRA_METRICS`. Logs come from `CW_LOG_GROUPS` (`$service` is substituted).
  The IAM permissions needed are `logs:StartQuery`, `logs:GetQueryResults`, `logs:StopQuery`
  and `cloudwatch:GetMetricData`.
* *Grafana*: add a webhook contact point pointing at `/alerts?token=...`. You need a service
  account token with Viewer access, plus the UIDs of your Loki and Prometheus datasources. The
  queries are templates (`GRAFANA_LOKI_QUERY`, `GRAFANA_PROM_QUERIES`) using `$service` and
  alert labels.

**Slack app**: bot scopes `chat:write`, `channels:history` (add `groups:history` for private
channels). Invite the bot to `SLACK_CHANNEL`. Enable Event Subscriptions with the request URL
`https://<host>/slack/events` and subscribe to the `message.channels` bot event. Requests are
verified with `SLACK_SIGNING_SECRET`. Slack retries are ignored, and the resume runs after the
3-second ack.

**Persistence**: `NIGHTSHIFT_CHECKPOINT_URL=postgresql://...` with `pip install -e ".[postgres]"`
when you run more than one instance.

## Known limits

* Side effects aren't idempotent. If the process dies after a Slack post but before its
  checkpoint is written, re-running that step posts again.
* The per-incident lock only works within one process. With several workers, route each
  incident to one worker or add a DB advisory lock in `Responder.resume`.
* Only the first series of each Prometheus query is used, so write queries that aggregate to
  one series.
