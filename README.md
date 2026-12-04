# Business agent framework

A reusable FastAPI backend that runs ten business agents. Gemini is the model. Conversation history, memory, and approvals live in PostgreSQL on Render. SQLite is for local development and tests.

The core does not know about a particular company. Each agent is a Python dict with a model, instructions, and tools. Tools are Python functions in a registry. A later client project can add a tool or an agent without changing the runner.

## Request flow

`POST /agents/{agent_name}/chat` does the following:

1. Load the agent. Unknown names return 404.
2. Load memory notes: the newest notes, plus notes that share a keyword with the message.
3. Open the conversation, or create one.
4. Save the user message immediately.
5. Build a system instruction from the agent instructions plus that agent's memory notes.
6. Call Gemini with automatic function calling disabled. Loop at most `max_steps` times.
7. Run each requested tool only if that agent lists it. Validate the arguments. A side-effect tool creates an approval and does not run yet.
8. Save every model message and tool result.
9. Return the reply, the tool-step summaries, and any pending approval ids.

`POST /agents/{agent_name}/run` and `POST /jobs/{agent_name}` use the same runner for a task instead of a chat message. Each task opens its own conversation.

Customer-support scoping is enforced in the order and invoice tools. The tool uses `context.customer_id` and does not trust a customer id supplied by the model.

## Layout

```
app/main.py                 FastAPI app
app/config.py               settings and database URL normalization
app/db/                     models and repositories
app/llm/gemini_client.py    model calls
app/llm/history.py          neutral messages to and from Gemini
app/core/runner.py          the agent loop
app/agents/configurations.py  one dict per agent: model, instructions, tools
app/tools/                  tool implementations
app/connectors/             Drive, email, and the company API
static/ui/index.html        test console at /ui
```

## Add an agent

1. Add a dict in `app/agents/configurations.py` with `model`, `instructions`, and `tools`.
2. Register it in `AGENT_CONFIGS` under the endpoint name.
3. List only tool names that already exist in the registry.
4. Restart the process. The chat route is registered from that dict.

Each Gemini call receives that agent's instructions plus memory notes, the conversation contents, and those tools. The `model` value only selects which Gemini model is called.

## Add a tool

1. Write an async function that takes `ToolContext` and the arguments, and returns a dict.
2. Register a `ToolSpec` in the tool module's `register()` function.
3. Add the tool name to the agents that may use it.

Set `side_effect=True` when the tool sends, uploads, or changes an external system. The runner then stores an approval. The implementation runs only from `POST /approvals/{id}/approve`.

`company_api_request` is the exception: GET runs immediately, and every other method waits for approval.

## Local run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Set `API_KEY` in `.env`. Leave `DATABASE_URL` empty to use SQLite. Set `GEMINI_API_KEY` before you expect real answers. `COMPANY_API_MODE=mock` is enough for orders, customers, invoices, and purchase orders.

```bash
alembic upgrade head
python scripts/seed_mock_data.py
python -m scripts.seed_demo_company  # the Sunset Realty sales demo
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/ui`.

The seed script writes sample invoice, quote, and contract files under `fixtures/generated`. Upload those into the Drive folders named in `DRIVE_FOLDERS_JSON` when you connect a service account. Until then, Drive and email tools return a clear configuration error and the process still starts.

Run the tests:

```bash
pytest
```

A live smoke test calls Gemini only when `GEMINI_API_KEY` is set. Otherwise it is skipped.

## Render

`render.yaml` describes:

- a PostgreSQL database in Frankfurt
- a web service in Frankfurt
- a weekday cron job that calls `POST /jobs/executive-briefing`

Render injects `postgres://...`. The app rewrites that to `postgresql+psycopg://` for SQLAlchemy and psycopg 3.

The web service runs `alembic upgrade head` before it starts, and the blueprint also sets that command as the pre-deploy step.

The free web instance sleeps. Sleeping is a poor fit for inbound webhooks. The morning cron must set `APP_BASE_URL` to the public web URL. The first request after sleep can be slow.

Set `GEMINI_API_KEY` and `API_KEY` in the Render dashboard. Add Drive and mailbox variables only when those integrations are ready.

## Authentication

Every route except `GET /health` and `GET /ui` requires the header `X-API-Key`.

## Curl examples

Replace the key and host as needed.

```bash
curl http://127.0.0.1:8000/health

curl -H "X-API-Key: dev" http://127.0.0.1:8000/agents

curl -H "X-API-Key: dev" http://127.0.0.1:8000/agents/office-assistant

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"user_id\":\"dana\",\"message\":\"What is open for customer C-100?\"}" ^
  http://127.0.0.1:8000/agents/office-assistant/chat

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"task\":\"Prepare today's briefing\",\"user_id\":\"dana\"}" ^
  http://127.0.0.1:8000/agents/executive-briefing/run

curl -H "X-API-Key: dev" "http://127.0.0.1:8000/agents/office-assistant/conversations?user_id=dana"

curl -H "X-API-Key: dev" http://127.0.0.1:8000/conversations/CONVERSATION_ID/messages

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"title\":\"Haifa order\",\"status\":\"closed\"}" ^
  -X PATCH http://127.0.0.1:8000/conversations/CONVERSATION_ID

curl -H "X-API-Key: dev" http://127.0.0.1:8000/agents/office-assistant/notes

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"content\":\"Haifa Metals prefers morning deliveries.\",\"user_id\":\"dana\"}" ^
  http://127.0.0.1:8000/agents/office-assistant/notes

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"content\":\"Haifa Metals prefers afternoon deliveries.\"}" ^
  -X PATCH http://127.0.0.1:8000/agents/office-assistant/notes/NOTE_ID

curl -H "X-API-Key: dev" -X DELETE http://127.0.0.1:8000/notes/NOTE_ID

curl -H "X-API-Key: dev" http://127.0.0.1:8000/approvals?status=pending

curl -H "X-API-Key: dev" http://127.0.0.1:8000/approvals/APPROVAL_ID

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"decided_by\":\"dana\"}" ^
  http://127.0.0.1:8000/approvals/APPROVAL_ID/approve

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"decided_by\":\"dana\",\"reason\":\"Not now\"}" ^
  http://127.0.0.1:8000/approvals/APPROVAL_ID/reject

curl -H "X-API-Key: dev" http://127.0.0.1:8000/runs/RUN_ID

curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"task\":\"Prepare the weekday morning executive briefing.\"}" ^
  http://127.0.0.1:8000/jobs/executive-briefing
```

Customer support must send the customer in `context`:

```bash
curl -H "X-API-Key: dev" -H "Content-Type: application/json" ^
  -d "{\"user_id\":\"portal\",\"message\":\"Where is my order ORD-2401?\",\"context\":{\"customer_id\":\"C-100\"}}" ^
  http://127.0.0.1:8000/agents/customer-support/chat
```
