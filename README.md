# rememberall

A self-hosted [MCP](https://modelcontextprotocol.io) server that gives AI assistants a long-term
memory you own. It stores facts in SQLite, dates each one, and finds them by keyword and by meaning.

**Status: prototype.** Run it on a private network only. See [Security](#security).

## Why

Assistant memory is often a set of Markdown files with one date per file. That makes it hard to
tell a fact from last year from one that changed yesterday, and loading a whole file to use one
line wastes context. `rememberall` fixes both:

- **Every fact has its own dates, source, and basis.** The basis is `stated` if the person said it
  and `inferred` if an assistant concluded it.
- **Search returns facts, not files.** A search for "spouse" finds a fact that says "husband".
- **Changes overwrite in place.** History is kept separately, and only `get_history` returns it.
- **Two chats can't overwrite each other.** A change to existing data names the version it read,
  and the server refuses it if the memory has moved on.
- **Forgetting is real.** `forget` erases the text from the database file, history included.

## Data model

A memory is a named subject, such as a person or a project. It holds facts.

| Memory        | Description                                                 |
| ------------- | ----------------------------------------------------------- |
| `id`          | Stable ID that survives a rename                            |
| `name`        | Short, unique name                                          |
| `description` | One sentence on what the memory covers                      |
| `aliases`     | Other names for the same subject                            |
| `topics`      | Labels that group memories, always lowercase                |
| `facts`       | The facts, in the order they were added                     |
| `version`     | Goes up by one with every change                            |

| Fact           | Description                                                |
| -------------- | ---------------------------------------------------------- |
| `id`           | Stable ID                                                  |
| `text`         | One self-contained statement                               |
| `basis`        | `stated` or `inferred`                                     |
| `source`       | Where it came from                                         |
| `created_at`   | When it was first recorded                                 |
| `updated_at`   | When it last changed                                       |
| `confirmed_at` | When it was last rechecked without changing                |
| `expires_at`   | When it stops being true. Empty means permanent.           |

The server sets every ID, version, and date except `expires_at`. It refuses the others from a
client.

## Tools

| Tool            | Purpose                                                            |
| --------------- | ------------------------------------------------------------------ |
| `list_topics`   | List every topic with its memories                                 |
| `search`        | Find facts, or whole memories with `detail: "full"`                |
| `get_memory`    | Read one memory by ID, name, or alias                              |
| `get_history`   | Show what changed in a memory                                      |
| `create_memory` | Create a memory, or return existing ones that look the same        |
| `update_memory` | Change the name, description, aliases, or topics                   |
| `add_fact`      | Add one fact                                                       |
| `update_fact`   | Correct, expire, or confirm one fact                               |
| `remove_fact`   | Remove one fact. `purge` erases it from history too.               |
| `forget`        | Permanently delete a memory with its history                       |

## Install with Docker

You need Docker Compose and an [Ollama](https://ollama.com) server that the container can reach.

1. Pull the embedding model on the Ollama host:

   ```bash
   ollama pull nomic-embed-text:v1.5
   ```

2. Create the config file, and set `server.token` to the output of `openssl rand -hex 32`:

   ```bash
   cp config.example.yml config.yml
   chmod 0600 config.yml
   ```

3. If your user or group ID isn't 1000, or you want the database on another disk, create `.env`.
   The user must own the data directory and be able to read `config.yml`:

   ```bash
   REMEMBERALL_UID=1001
   REMEMBERALL_GID=1001
   REMEMBERALL_DATA=/path/on/fast/disk
   # The docker0 address, so that containers such as Bifrost can connect.
   REMEMBERALL_BIND=172.17.0.1
   ```

4. Start the server:

   ```bash
   docker compose up --build
   ```

5. Check that it answers. If you set `REMEMBERALL_BIND`, use that address:

   ```bash
   curl http://127.0.0.1:8765/health
   ```

## Install without Docker

You need Python 3.12 or later. Put the config in `~/.config/rememberall/config.yml`, and set
`database.path` to a file you can write.

```bash
pip install .
rememberall serve
```

## Connect a client

The endpoint is `http://<host>:8765/mcp` over Streamable HTTP. Send the token with each request as
`Authorization: Bearer <token>`.

In Bifrost, add an MCP client of type HTTP with that URL and header. In Claude Code:

```bash
claude mcp add --transport http rememberall http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer <token>"
```

## Import Claude's memory

The importer reads a clone of the
[claude-memory](https://github.com/markizano/claude-memory) mirror. Clone it with its full history,
because the importer uses Git to date each line.

```bash
docker compose run --rm -v ~/git/markizano/claude-memory:/mirror:ro rememberall import /mirror
```

Run it again after the mirror changes. New lines become facts, facts whose line is gone are
removed, and facts from other sources stay. If you change an imported fact here, the next import
adds the mirror's wording back, so make corrections in Claude's memory until this server is the
authority.

The importer sets the topic from the folder, such as `people`. Change the topics as you like. A
later import keeps them.

## Commands

| Command                        | Purpose                                                    |
| ------------------------------ | ---------------------------------------------------------- |
| `rememberall serve`            | Run the MCP server                                         |
| `rememberall import DIRECTORY` | Load or refresh memories from the mirror                   |
| `rememberall search QUERY`     | Search and show the similarity of each result              |
| `rememberall misses`           | List the searches that found nothing                       |
| `rememberall reindex`          | Embed facts whose vector is missing or out of date         |

With Docker, put `docker compose run --rm` in front, such as
`docker compose run --rm rememberall search "printer defaults"`.

## Configuration

Settings load through [kizano](https://github.com/markizano/libkizano.py) from
`/etc/rememberall/config.yml`, then `~/.config/rememberall/config.yml` over it. The server checks
them at startup and stops on a missing, invalid, or misspelled one.

| Setting                       | Default                           | Description                    |
| ----------------------------- | --------------------------------- | ------------------------------ |
| `server.token`                | Required                          | Bearer token, 32+ characters   |
| `server.host`                 | `0.0.0.0`                         | Address to listen on           |
| `server.port`                 | `8765`                            | Port to listen on              |
| `server.path`                 | `/mcp`                            | Path of the endpoint           |
| `database.path`               | `/var/lib/rememberall/memory.db`  | SQLite file                    |
| `ollama.url`                  | `http://localhost:11434`          | Ollama server                  |
| `ollama.model`                | `nomic-embed-text:v1.5`           | Embedding model                |
| `ollama.query_prefix`         | `search_query: `                  | Text put before a query        |
| `ollama.document_prefix`      | `search_document: `               | Text put before a fact         |
| `ollama.timeout_seconds`      | `30`                              | Limit for one Ollama request   |
| `search.min_similarity`       | `0.55`                            | Drop weaker semantic matches   |
| `search.duplicate_similarity` | `0.85`                            | Report a possible duplicate    |

`LOG_LEVEL` sets the log level. Logs go to stderr, and to syslog if `/dev/log` exists. They hold
no queries or memory text.

## How search works

1. SQLite FTS5 ranks facts that share a word with the query.
2. Ollama turns the query into a vector, and the server ranks facts by cosine similarity.
3. Reciprocal rank fusion merges both rankings.

If Ollama is down, search returns keyword matches with a notice. Facts saved meanwhile are embedded
by the first search after it returns.

### Tune the search

The two similarity settings are starting points, not measured values. To tune them:

1. Run `rememberall search` with questions whose answers you know. The first column is the
   similarity, or `N/A` if only keywords matched.
2. If good results are missing, lower `min_similarity`. If unrelated facts appear, raise it.
3. Check `rememberall misses` now and then for questions that should have had an answer.

If you change the model or `document_prefix`, run `rememberall reindex`.

## Security

- **One token gives full access.** Every client that has it can read and change every memory. There
  is no per-client access control yet.
- **Don't expose the port to the internet.** The server has no TLS or rate limiting. Put a gateway
  that handles both in front of it.
- **The database isn't encrypted.** Keep it on an encrypted disk, and treat backups the same way.
- **Backups outlive `forget`.** It can't reach copies of the database, disk snapshots, or the
  claude-memory repository.

To back up a running server, use SQLite's backup command instead of copying the file:

```bash
sqlite3 data/memory.db ".backup 'memory-backup.db'"
```

## Development

```bash
uv sync
uv run pytest
```

The tests use made-up data and make no outside network calls. A stand-in for Ollama answers over
local HTTP. The code is in `lib/rememberall/`, one topic per module:

| Module          | Responsibility                                      |
| --------------- | --------------------------------------------------- |
| `types.py`      | Data structures                                     |
| `config.py`     | Load and validate settings                          |
| `store.py`      | SQLite storage, history, and keyword search         |
| `embeddings.py` | Ollama client                                       |
| `search.py`     | Semantic search and ranking                         |
| `service.py`    | Joins the store and the search engine               |
| `server.py`     | MCP tools                                           |
| `auth.py`       | Bearer token check                                  |
| `importer.py`   | Import from the claude-memory mirror                |
| `cli.py`        | The `rememberall` command                           |
| `healthcheck.py` | Docker health check                                |
