# Autodev

An autonomous software engineering agent with a web UI. Give it a task and it writes a plan, then works
in its own Docker sandbox with a shell, a file editor, git and a Chromium browser, while every step
streams to the page.

![Session view](docs/screenshot.png)

## What it does

- **Plans** the task and keeps the plan current as it works.
- **Runs commands and edits files** in a per-session container. The workspace lives on a named volume,
  so it survives restarts.
- **Drives a browser**: opens pages, clicks, types and reads them, with a screenshot of each step.
- **Works on GitHub repositories**: clones, pushes a branch and opens a pull request.
- **Takes messages mid-task**, can be stopped, and continues from where it was.

## Run it

Requirements: Docker with Compose, and an API key for an OpenAI-compatible endpoint whose model
supports tool calling.

```bash
cp .env.example .env      # set LLM_API_KEY, optionally GITHUB_TOKEN
docker compose up --build
```

Open http://localhost:3000. The first build downloads the sandbox image base (about 2 GB).

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Chat completions endpoint |
| `LLM_API_KEY` | | Key for that endpoint |
| `LLM_MODEL` | `nvidia/nemotron-3.5-lightning-30b-a3b` | Model; must support tool calling |
| `GITHUB_TOKEN` | | Needed to push and open pull requests, and to clone private repositories |
| `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL` | | Identity on the agent's commits |
| `MAX_STEPS` | `60` | Model turns per run before the agent pauses |
| `COMMAND_TIMEOUT` | `180` | Default seconds before a shell command is killed |
| `SANDBOX_MEMORY` | `2g` | Memory limit per sandbox |
| `PORT` | `3000` | Port for the web UI |

## How it fits together

```
frontend/   React + Vite UI, served by nginx, which proxies /api to the backend
backend/    FastAPI: sessions, the agent loop, tools, SQLite event log, WebSocket stream
sandbox/    Image for the per-session container, with the browser server
```

The backend talks to the Docker daemon through the mounted socket and starts one sandbox container
per session. Each model turn either calls tools or replies in plain text, which ends the run and
hands the turn to the user. Every message, tool call and result is stored as a numbered event, so
the page can reconnect and resume from the last event it saw.

Tools: `update_plan`, `shell`, `read_file`, `write_file`, `edit_file`, `browser`, `git_clone`,
`git_push`, `create_pull_request`.

## Security

- The agent runs arbitrary commands, but only inside its sandbox container.
- The backend has the Docker socket, which is root-equivalent on the host. Run this on a machine you
  control, and do not expose the UI to the internet; it has no login.
- The GitHub token is passed only to the `git clone` and `git push` commands and to the GitHub API
  call. It is not in the sandbox environment or the repository config. A repository's own git hooks
  run during a push and could read it, so use a token scoped to the repositories you work on.

## Development

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest          # sandbox tests are skipped unless the image is built
.venv/bin/ruff check app tests

docker build -t autodev-sandbox:latest sandbox    # enables the sandbox and browser tests

cd frontend && npm install && npm run dev          # proxies /api to localhost:8000
```
