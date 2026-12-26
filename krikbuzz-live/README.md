# Krikbuzz Live

Krikbuzz Live is a mobile-first T20 match centre with a live scoreboard and scorecard, delivery commentary, over predictions, a leaderboard, moderated fan chat, and match Q&A. The fictional Mumbai–Chennai demo starts with a recorded opening and produces a delivery every 2.5 seconds. A new match starts after every chase while the delivery sequence keeps increasing.

## Run locally

Use Python 3.10 or later. Run these commands from this folder on Windows.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m server
~~~

Open [Krikbuzz Live](http://127.0.0.1:8000). The same process serves the web app, API, and WebSocket. SQLite creates the database in `data/` on first start. Your account, score history, predictions, and chat survive a restart.

Create a fan account from **Sign in → Create account**. Fans can pick an open over and send messages. Anyone can watch the match, read chat, and ask about the scorecard.

### Admin and model configuration

Copy `.env.example` to `.env` and fill in the settings you want to use. Environment variables take precedence. The first startup with both `ADMIN_EMAIL` and `ADMIN_PASSWORD` creates a separate admin account. Sign in through the normal API to get its bearer token for the manual simulation endpoint. The admin password needs at least 12 characters. Signup always creates a fan account.

For model-driven commentary, Q&A routing, chat moderation, and summary ordering, set the provider URL, model, and key in your local `.env`. Gemini is supported through its OpenAI-compatible endpoint. [Gemini API compatibility](https://aistudio.google.com/docs/openai)

~~~dotenv
LLM_API_URL=https://generativelanguage.googleapis.com/v1beta/openai/chat/completions
LLM_MODEL=gemini-3.1-flash-lite
LLM_API_KEY=
~~~

Create a key in a Free-tier project, save it in `LLM_API_KEY`, and restart the server. After a live delivery, check `recentBalls` in `GET /api/matches/demo`. A delivery with `commentarySource: "llm"` confirms the provider supplied its commentary choice. At the default ball interval, commentary uses about 24 requests per minute. [Google AI Studio API keys](https://aistudio.google.com/apikey) · [Project rate limits](https://aistudio.google.com/rate-limit)

The app starts with local cricket phrases, fact lookup, and a chat abuse filter when model settings are blank. Those paths also handle provider timeouts and invalid replies. Local chat filtering covers common abuse patterns. Integration tests exercise the model protocol with a simulated provider.

## API contract

Requests with accounts use `Authorization: Bearer <token>`. Overs are one-based in prediction requests. Delivery labels use cricket notation, where `6.2` is the second ball of the seventh over.

| Method and path | Request and result | Access |
| --- | --- | --- |
| `GET /api/health` | `{"status":"ok"}` | Public |
| `POST /api/auth/signup` | `{email,password,name}` → `{token,user}` | Public |
| `POST /api/auth/login` | `{email,password}` → `{token,user}` | Public |
| `GET /api/matches` | `{matches:[...]}` | Public |
| `GET /api/matches/:id/balls?since=<seq>` | `{balls:[...]}` in ascending sequence, strictly after `since` | Public |
| `WS /ws?matchId=<id>&since=<seq>` | Replayed `ball` events, a `ready` event, then live updates | Public |
| `POST /api/matches/:id/predictions` | `{innings,over,bucket}` → `{prediction}` | Fan or admin |
| `GET /api/matches/:id/leaderboard` | `{leaderboard:[...]}` | Public |
| `POST /api/matches/:id/chat` | `{text}` → `{message}` | Fan or admin |
| `POST /api/matches/:id/ask` | `{question}` → `{answer}` | Public |
| `POST /api/matches/:id/simulate` | Adds one delivery and returns `{ball}` | Admin |

The client also uses `GET /api/matches/:id` for the opening snapshot, `GET /api/matches/:id/scorecard`, `GET /api/matches/:id/chat`, `GET /api/matches/:id/predictions` for personal picks, and the `/api/auth/me` and `/api/auth/logout` session endpoints.

Every delivery has `type:"ball"`, `seq`, `innings`, `over`, `createdAt`, the delivery outcome, and the updated score. The demo's `innings` identifier increases across matches to keep prediction keys unique. Use `inningsNumber` for the displayed first or second innings. Omit `since` on a WebSocket to start at the live head. Additional WebSocket event types are `commentary`, `chat`, `leaderboard`, and `innings_summary`.

### Scoring and moderation

- The open window targets the next over. The first delivery locks the over, including a wide or no-ball. An exact pick earns 10 points, an adjacent bucket earns 3, and the other bucket earns 0. A partial final over settles on its actual runs. A pick for an unplayed over is voided.
- Wides and no-balls contribute to the score and prediction totals. Legal deliveries determine overs and run rate. The simulator handles strike rotation, wickets, free hits, completed innings, wins and ties.
- Chat permits five submitted messages per fan in a rolling 10-second window, including attempts rejected by moderation. A rate-limited request gets HTTP `429` with `Retry-After`. Abusive chat gets HTTP `422` and stays out of the log.
- Browser sign-in uses a revocable session token. The database stores salted password hashes and token digests. Each privileged request checks the user's current server-side role.

## Verification

~~~powershell
python -m unittest discover -s test -v
python -m test.load_live http://127.0.0.1:8000 --clients 50 --balls 4
~~~

The first command tests the API, score calculations, prediction locks and scoring, persistence across restart, grounded question answering, and the model adapter. It also starts a temporary server for a 50-client WebSocket test. The second command checks any running instance. It measures time from each ball's server timestamp to receipt, then checks that a disconnected client gets ordered replay before a new live ball. Use synchronized clocks when measuring remote latency.

Open **Scorecard** online before going offline. The installed PWA can reopen the last saved scorecard and delivery feed while disconnected. The microphone appears when the browser supports speech recognition and uses the browser's microphone permission flow.

## Deploy

Build and run one long-lived container with a persistent volume. Serve it behind an HTTPS proxy that forwards WebSocket upgrades on `/ws`. Put admin and model credentials in the host's environment.

~~~powershell
docker build -t krikbuzz-live .
docker run -d --name krikbuzz-live -p 127.0.0.1:8000:8000 -v krikbuzz-data:/app/data krikbuzz-live
~~~

The current deployment model is one process with an in-memory WebSocket hub and a persistent SQLite database. Use a host that keeps the process and disk alive between requests.

## Walkthrough

**How does a fan catch up?** The browser sends the last applied sequence. The hub pages through stored deliveries in ascending order and checks the persisted head again after each page. On the same event loop, it switches the connection to live delivery after the final read. A slow client can reconnect from its own cursor. HTTP replay reads through the head captured at the start of the request.

**How does Q&A stay grounded?** The server computes facts from the stored scorecard and deliveries. The model can select a fact key or decline the question. The server prints the corresponding precomputed answer. Ball commentary works the same way with three factual calls per delivery. The committed ball is sent immediately, and the asynchronous model selection arrives as a separate update keyed by sequence.

**What breaks first at 100,000 fans?** A single hub's socket capacity and outbound bandwidth are likely bottlenecks. At 1.5 KB per event and one delivery every 2.5 seconds, 100,000 connections would consume about 60 MB/s for deliveries alone, before TLS, chat or reconnect bursts. Scale fan-out horizontally behind a WebSocket-capable balancer, use a shared database and one match sequencer, and publish committed events through Redis. Keep the database as the replay source and cache public scorecard reads.

## Stadium artwork

`public/assets/stadium.webp` was generated with the built-in ImageGen tool. The image prompt was:

> Generate a single wide panoramic photograph for the background of Krikbuzz Live's cricket scoreboard. A realistic Indian T20 cricket stadium, an elevated camera looking over the middle of the oval, a clearly recognisable cricket square and pitch with short green grass, a ring of spectator terraces, warm red and amber stadium seating, a few blazing floodlights and a hazy dusk sky. Dense architectural detail with a natural photographic texture. Deep burgundy and near black at the edges, restrained warm crimson grading, subtle dusty-green grass visible across the middle. The whole photograph is a dark textural backdrop meant to sit under white score UI, so no overexposed patches in the centre, put the strongest lamp on the upper far right. Wide horizontal composition designed to crop to a 4:1 banner. No lettering, no graphics, no scoreboard, no logos, no watermark.
