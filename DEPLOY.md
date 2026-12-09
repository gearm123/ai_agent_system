# Deployment

Every setup is the same image: a web process, **exactly one** worker (`python -m app.worker`) and Postgres 16 with the `vector` extension. [.env.example](.env.example) lists all variables.

**One worker only.** With two or more, reminders, handoff notices and sync schedules can fire twice, and long jobs can run again.

Required: `DATABASE_URL`, `API_KEY`, `ENCRYPTION_KEY`, `PUBLIC_BASE_URL`, and `GEMINI_API_KEY` (or Vertex AI, below). Web and worker need the same values. Without `DATABASE_URL` the app silently uses a local SQLite file.

## Render

`render.yaml` describes the database, the web service and the worker. The image's default command runs `alembic upgrade head` and then starts the web server. Render sets `RENDER=true`.

## Client address (rate limits)

Outside Render, forwarding headers are ignored until `CLIENT_IP_HEADER` names one. `TRUSTED_PROXY_HOPS` says which address from the end of that header is the caller.

| In front of the web process | `CLIENT_IP_HEADER` | `TRUSTED_PROXY_HOPS` |
| --- | --- | --- |
| Nothing | empty | – |
| Caddy from this compose file | `x-forwarded-for` | `1` |
| Cloud Run, direct URL | `x-forwarded-for` | `1` |
| Google external load balancer, then Cloud Run | `x-forwarded-for` | `2` |

Check after deploying with `GET /admin/debug/client-ip` (platform admins only): `client_ip` must be your own address. Any other proxy must keep the `Host` header and send `X-Forwarded-Proto`.

## Single Linux VM (Docker Compose)

1. Install Docker with the Compose plugin and clone the repository.
2. `cp .env.example .env` and set `POSTGRES_PASSWORD` (letters and digits only, since it goes into a URL), `API_KEY`, `ENCRYPTION_KEY`, `PUBLIC_BASE_URL` and `GEMINI_API_KEY`. Compose sets `DATABASE_URL` itself. In `.env`, put values containing `$` in single quotes.
3. For HTTPS, point DNS at the VM, open ports 80 and 443, and set `DOMAIN=bot.example.com`, `PUBLIC_BASE_URL=https://bot.example.com`, `CLIENT_IP_HEADER=x-forwarded-for`, `TRUSTED_PROXY_HOPS=1`.
4. Start: `docker compose --profile https up -d --build` (leave out `--profile https` to listen only on `127.0.0.1:8000`).
5. Check `/health` and `/health/worker`.

Update with `git pull` and the same `up` command. The `migrate` service runs `alembic upgrade head` first; web and worker start after it succeeds.

The data is in the `pgdata` volume; `docker compose down -v` deletes it. Set the four `BACKUP_S3_*` variables for a weekly off-host backup.

## Google Cloud Run + Cloud SQL

1. Create a Cloud SQL for PostgreSQL 16 instance, a database and a user. The first migration that needs it creates the `vector` extension.
2. Build the image into Artifact Registry: `gcloud builds submit --tag IMAGE`.
3. Put secrets in Secret Manager. `DATABASE_URL` uses the Cloud SQL socket: `postgresql://USER:PASSWORD@/DBNAME?host=/cloudsql/PROJECT:REGION:INSTANCE` (URL-encode special characters in the password).
4. Give the service account `roles/cloudsql.client` and `roles/secretmanager.secretAccessor`.
5. Migrations, as a Job. Run it before each new release:

       gcloud run jobs deploy bot-migrate --image IMAGE --region REGION \
         --set-cloudsql-instances PROJECT:REGION:INSTANCE \
         --set-secrets DATABASE_URL=DATABASE_URL:latest \
         --command alembic --args upgrade,head
       gcloud run jobs execute bot-migrate --region REGION --wait

6. Web, at most one instance (rate limits are held in memory):

       gcloud run deploy bot-web --image IMAGE --region REGION --allow-unauthenticated \
         --max-instances 1 --memory 1Gi \
         --add-cloudsql-instances PROJECT:REGION:INSTANCE \
         --set-env-vars RUN_MIGRATIONS_ON_START=false,PUBLIC_BASE_URL=https://YOUR_URL,CLIENT_IP_HEADER=x-forwarded-for,TRUSTED_PROXY_HOPS=1 \
         --set-secrets DATABASE_URL=DATABASE_URL:latest,API_KEY=API_KEY:latest,ENCRYPTION_KEY=ENCRYPTION_KEY:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest

   `RUN_MIGRATIONS_ON_START=false` makes the `alembic` step of the image's default command do nothing. Do not set it on the migration Job. Add `--min-instances 1` to avoid cold starts on webhooks.

7. Worker, as a worker pool with one instance (it opens no port, so a normal service will not start it):

       gcloud run worker-pools deploy bot-worker --image IMAGE --region REGION \
         --instances 1 --memory 1Gi \
         --add-cloudsql-instances PROJECT:REGION:INSTANCE \
         --command python --args=-m,app.worker \
         --set-env-vars PUBLIC_BASE_URL=https://YOUR_URL \
         --set-secrets DATABASE_URL=DATABASE_URL:latest,API_KEY=API_KEY:latest,ENCRYPTION_KEY=ENCRYPTION_KEY:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest

   Check the current flags with `gcloud run worker-pools deploy --help`. During a rollout, confirm the old revision has stopped.

Add any other variables you use to both web and worker.

## Vertex AI (optional)

Set `GEMINI_BACKEND=vertex`, `GCP_PROJECT` and `GCP_LOCATION` on web and worker; `GEMINI_API_KEY` is then unused. Enable the Vertex AI API and give the service account `roles/aiplatform.user`. Credentials are Application Default Credentials: automatic on Cloud Run and on a Google VM. Elsewhere, mount a service account key file into web and worker (a `docker-compose.override.yml` volume) and set `GOOGLE_APPLICATION_CREDENTIALS` to its path in the container.

Before switching, check that every `GEMINI_*_MODEL`, `DATING_COACH_MODEL` and the embedding model are available in your location.

## Moving data from Render

1. **Carry `API_KEY` and `ENCRYPTION_KEY` over unchanged.** Stored company secrets cannot be read without them.
2. Stop the Render worker and web service, so nothing changes or runs twice.
3. Dump with a version 16 client, using Render's external database URL:

       pg_dump --format=custom --no-owner --no-privileges "RENDER_DATABASE_URL" -f render.dump

4. Restore into an **empty** database, before the first migration or start.

   Compose:

       docker compose up -d --wait postgres
       docker compose exec -T postgres pg_restore --no-owner --no-privileges --exit-on-error -U bot -d bot < render.dump

   Cloud SQL, through the Cloud SQL Auth Proxy:

       pg_restore --no-owner --no-privileges --exit-on-error -h 127.0.0.1 -U USER -d DBNAME render.dump

5. Run the migration step and start web and worker. Delete `render.dump` once verified.

## After the public URL changes

- Set `PUBLIC_BASE_URL` to the new URL.
- Save each company's Telegram bot again, which registers the new webhook.
- Paste each company's new WhatsApp and Messenger & Instagram webhook URLs (shown in those sections) into its Meta app.
- For the platform Slack app (`SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_SIGNING_SECRET`): set its OAuth redirect URL to `https://YOUR_URL/slack/oauth/callback` and its Events request URL to `https://YOUR_URL/public/slack/events`, with the bot events `app_mention` and `message.im`, and its Interactivity request URL to `https://YOUR_URL/public/slack/interactions`.
- For the platform Teams bot (`TEAMS_BOT_APP_ID`, `TEAMS_BOT_APP_PASSWORD`, and `TEAMS_BOT_TENANT_ID` if the Azure Bot is single-tenant): set its messaging endpoint to `https://YOUR_URL/public/teams/messages`, turn on its Microsoft Teams channel, and upload the app package from a company's setup page.
- For the platform Meta app (`META_APP_ID`, `META_APP_SECRET`, `META_WEBHOOK_VERIFY_TOKEN`): set its webhook callback to `https://YOUR_URL/public/meta-app` and its Facebook Login redirect URI to `https://YOUR_URL/connections/facebook/callback`.
- Add the new redirect URI in the Google OAuth client: `https://YOUR_URL/connections/google/callback`. For Microsoft: `https://YOUR_URL/connections/microsoft/callback`.
- Update website widget and embed snippets, and any WhatsApp or other webhook or caller that uses the old URL.
