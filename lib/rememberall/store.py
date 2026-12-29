'''
SQLite storage for memories, facts, their history, and their embeddings.

Changes overwrite in place. The `history` table keeps what each change replaced, and no read
returns it unless the caller asks for history.
'''
import json
import logging
import re
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from rememberall.errors import ConflictError, InvalidRequestError, NotFoundError
from rememberall.types import (
    DatedFact,
    Fact,
    FactBasis,
    FactHit,
    FactInput,
    HistoryAction,
    HistoryEntry,
    JsonObject,
    Memory,
    MemorySummary,
    MissedQuery,
    SearchMode,
    TopicSummary,
)

log: logging.Logger = logging.getLogger(__name__)

SCHEMA_VERSION: int = 1

# `seq` ties a fact to its row in the full-text index. It's a declared column because SQLite can
# renumber an implicit rowid during VACUUM, which would point the index at the wrong facts.
SCHEMA: str = '''
CREATE TABLE memories (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  description TEXT NOT NULL,
  version INTEGER NOT NULL
);
CREATE TABLE aliases (
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  alias TEXT NOT NULL COLLATE NOCASE,
  PRIMARY KEY (memory_id, alias)
);
CREATE TABLE topics (
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  topic TEXT NOT NULL,
  PRIMARY KEY (memory_id, topic)
);
CREATE INDEX topics_by_topic ON topics(topic);
CREATE TABLE facts (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  basis TEXT NOT NULL CHECK (basis IN ('stated', 'inferred')),
  source TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  confirmed_at TEXT,
  expires_at TEXT
);
CREATE INDEX facts_by_memory ON facts(memory_id);
CREATE TABLE history (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  action TEXT NOT NULL,
  fact_id TEXT,
  before TEXT,
  after TEXT,
  changed_at TEXT NOT NULL
);
CREATE INDEX history_by_memory ON history(memory_id);
CREATE TABLE embeddings (
  fact_id TEXT PRIMARY KEY REFERENCES facts(id) ON DELETE CASCADE,
  digest TEXT NOT NULL,
  vector BLOB NOT NULL
);
CREATE TABLE missed_queries (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT NOT NULL,
  topics TEXT NOT NULL,
  mode TEXT NOT NULL,
  searched_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE facts_fts USING fts5(
  text, name, aliases, topics, description, tokenize = 'porter unicode61'
);
-- Without this, the index keeps readable fragments of deleted text.
INSERT INTO facts_fts(facts_fts, rank) VALUES ('secure-delete', 1);
'''

# Weights for the columns of facts_fts, in order. A match in the fact itself counts most, because
# a match in the name applies equally to every fact of that memory.
FTS_WEIGHTS: str = '10.0, 4.0, 4.0, 2.0, 1.0'

# Words too common to say anything about which fact matches.
STOP_WORDS: frozenset[str] = frozenset(
    'a about an and are as at be by did do does for from had has have he her his how i in is it '
    'its me my of on or our she that the their they this to was we were what when where which who '
    'why will with you your'.split()
)

type Change = tuple[HistoryAction, str | None, JsonObject | None, JsonObject | None]


def utc_now() -> datetime:
    return datetime.now(UTC)


def encode_date(value: datetime | None) -> str | None:
    '''One fixed-width UTC format, so comparing the stored strings compares the dates.'''
    return None if value is None else value.astimezone(UTC).isoformat(timespec='microseconds')


def clean_labels(labels: Iterable[str]) -> list[str]:
    '''Trim and drop empty or repeated labels, ignoring case and keeping the order.'''
    seen: dict[str, str] = {}
    for label in labels:
        text: str = ' '.join(label.split())
        if text:
            seen.setdefault(text.casefold(), text)
    return list(seen.values())


def clean_topics(topics: Iterable[str]) -> list[str]:
    '''Topics are lowercase, so "Fitness" and "fitness" are the same topic.'''
    return sorted({label.casefold() for label in clean_labels(topics)})


def clean_text(value: str, field: str) -> str:
    text: str = value.strip()
    if not text:
        raise InvalidRequestError(f'{field} is empty.')
    return text


def keyword_query(text: str) -> str | None:
    '''
    Turn free text into an FTS5 query that matches any of its words. Quoting each word stops FTS5
    from reading user text as query syntax.
    '''
    words: list[str] = [word.casefold() for word in re.findall(r'[^\W_]+', text)]
    useful: list[str] = [word for word in words if word not in STOP_WORDS]
    return ' OR '.join(f'"{word}"' for word in dict.fromkeys(useful or words)) or None


class MemoryStore:
    '''
    Every public method is one transaction on its own connection, which keeps the store safe to
    call from the MCP server's worker threads.
    '''

    def __init__(self, path: Path) -> None:
        self.path: Path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    # Connections

    def _connect(self) -> sqlite3.Connection:
        connection: sqlite3.Connection = sqlite3.connect(
            self.path, timeout=10, isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        # Overwrite deleted rows with zeros, so forget() removes the text from the file as well.
        connection.execute('PRAGMA secure_delete = ON')
        return connection

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection = self._connect()
        try:
            # One transaction, so a memory and its facts come from the same moment.
            connection.execute('BEGIN')
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection = self._connect()
        try:
            # IMMEDIATE takes the write lock before the version check, so no other writer can
            # change the memory between the check and the update.
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            connection.execute('COMMIT')
        except BaseException:
            if connection.in_transaction:
                connection.execute('ROLLBACK')
            raise
        finally:
            connection.close()

    def _migrate(self) -> None:
        connection: sqlite3.Connection = self._connect()
        try:
            connection.execute('PRAGMA journal_mode = WAL')
            found: int = connection.execute('PRAGMA user_version').fetchone()[0]
            if found == 0:
                connection.executescript(
                    f'BEGIN IMMEDIATE; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;'
                )
                log.info('Created the database %s', self.path)
            elif found != SCHEMA_VERSION:
                raise InvalidRequestError(
                    f'{self.path} has schema version {found}, but this release needs '
                    f'{SCHEMA_VERSION}.'
                )
        finally:
            connection.close()

    # Reads

    def list_topics(self) -> list[TopicSummary]:
        with self._read() as db:
            topics: dict[str, TopicSummary] = {}
            for row in db.execute(
                'SELECT t.topic, m.id, m.name, m.description FROM topics t '
                'JOIN memories m ON m.id = t.memory_id ORDER BY t.topic, m.name'
            ):
                topic: TopicSummary = topics.setdefault(
                    row['topic'], TopicSummary(topic=row['topic'], memories=[]),
                )
                topic.memories.append(self._summary(row))
            return list(topics.values())

    def get_memory(self, memory_id: str, include_expired: bool = False) -> Memory:
        with self._read() as db:
            return self._load(db, memory_id, include_expired)

    def find_memory_ids(self, label: str) -> list[str]:
        '''
        The memories whose ID, name, or alias is exactly this label, ignoring case. An ID or a name
        is unique, so it wins over another memory's alias.
        '''
        text: str = ' '.join(label.split())
        with self._read() as db:
            for query in (
                'SELECT id FROM memories WHERE id = ?1 OR name = ?1 COLLATE NOCASE',
                'SELECT memory_id AS id FROM aliases WHERE alias = ?1 COLLATE NOCASE',
            ):
                found: list[str] = [row['id'] for row in db.execute(query, (text,))]
                if found:
                    return found
            return []

    def get_summaries(self, memory_ids: Iterable[str]) -> list[MemorySummary]:
        with self._read() as db:
            return [self._summary(self._row(db, memory_id)) for memory_id in memory_ids]

    def get_hits(self, fact_ids: Iterable[str]) -> list[FactHit]:
        '''The facts in the given order. Skips any that are gone.'''
        with self._read() as db:
            hits: list[FactHit] = []
            for fact_id in fact_ids:
                row: sqlite3.Row | None = db.execute(
                    'SELECT f.*, m.name, m.version FROM facts f '
                    'JOIN memories m ON m.id = f.memory_id WHERE f.id = ?', (fact_id,),
                ).fetchone()
                if row is not None:
                    hits.append(FactHit(
                        fact_id=row['id'], memory_id=row['memory_id'], memory_name=row['name'],
                        version=row['version'], text=row['text'], basis=row['basis'],
                        updated_at=row['updated_at'],
                    ))
            return hits

    def search_keywords(self, text: str, topics: list[str], limit: int) -> list[str]:
        '''Fact IDs that share a word with the text, best match first.'''
        query: str | None = keyword_query(text)
        if query is None:
            return []
        condition, values = self._visible(topics)
        with self._read() as db:
            return [row['id'] for row in db.execute(
                'SELECT f.id FROM facts_fts JOIN facts f ON f.seq = facts_fts.rowid '
                f'WHERE facts_fts MATCH ? AND {condition} '
                f'ORDER BY bm25(facts_fts, {FTS_WEIGHTS}), f.updated_at DESC LIMIT ?',
                (query, *values, limit),
            )]

    def visible_fact_ids(self, topics: list[str], limit: int = -1) -> list[str]:
        '''IDs of the facts that haven't expired, newest first. A limit of -1 means all.'''
        condition, values = self._visible(topics)
        with self._read() as db:
            return [row['id'] for row in db.execute(
                f'SELECT f.id FROM facts f WHERE {condition} '
                'ORDER BY f.updated_at DESC, f.seq LIMIT ?', (*values, limit),
            )]

    def get_history(self, memory_id: str, limit: int) -> list[HistoryEntry]:
        with self._read() as db:
            self._row(db, memory_id)
            return [
                HistoryEntry(
                    version=row['version'], action=row['action'], changed_at=row['changed_at'],
                    fact_id=row['fact_id'],
                    before=json.loads(row['before']) if row['before'] else None,
                    after=json.loads(row['after']) if row['after'] else None,
                )
                for row in db.execute(
                    'SELECT * FROM history WHERE memory_id = ? ORDER BY seq DESC LIMIT ?',
                    (memory_id, limit),
                )
            ]

    # Writes

    def create_memory(
        self, name: str, description: str, aliases: list[str], topics: list[str],
        facts: list[FactInput | DatedFact],
    ) -> Memory:
        memory_id: str = str(uuid.uuid4())
        name = clean_text(name, 'name')
        description = clean_text(description, 'description')
        with self._write() as db:
            self._require_free_name(db, name)
            db.execute(
                'INSERT INTO memories (id, name, description, version) VALUES (?, ?, ?, 0)',
                (memory_id, name, description),
            )
            self._set_labels(db, memory_id, aliases, topics)
            changes: list[Change] = [(
                HistoryAction.MEMORY_CREATED, None, None, self._metadata(db, memory_id),
            )]
            changes += [self._insert_fact(db, memory_id, fact) for fact in facts]
            self._commit_changes(db, memory_id, changes)
            return self._load(db, memory_id)

    def update_memory(
        self, memory_id: str, version: int, name: str | None = None,
        description: str | None = None, aliases: list[str] | None = None,
        topics: list[str] | None = None,
    ) -> Memory:
        with self._write() as db:
            row: sqlite3.Row = self._row(db, memory_id, version)
            before: JsonObject = self._metadata(db, memory_id)
            if name is not None:
                name = clean_text(name, 'name')
                self._require_free_name(db, name, memory_id)
            if description is not None:
                description = clean_text(description, 'description')
            db.execute(
                'UPDATE memories SET name = ?, description = ? WHERE id = ?',
                (name or row['name'], description or row['description'], memory_id),
            )
            self._set_labels(db, memory_id, aliases, topics)
            after: JsonObject = self._metadata(db, memory_id)
            if after != before:
                self._commit_changes(
                    db, memory_id, [(HistoryAction.MEMORY_UPDATED, None, before, after)],
                )
            return self._load(db, memory_id)

    def add_facts(self, memory_id: str, facts: list[FactInput | DatedFact]) -> Memory:
        '''Needs no version, because adding a fact can't overwrite someone else's change.'''
        with self._write() as db:
            self._row(db, memory_id)
            changes: list[Change] = [self._insert_fact(db, memory_id, fact) for fact in facts]
            if changes:
                self._commit_changes(db, memory_id, changes)
            return self._load(db, memory_id)

    def update_fact(
        self, fact_id: str, version: int, text: str | None = None, basis: FactBasis | None = None,
        source: str | None = None, expires_at: datetime | None = None,
        clear_expiry: bool = False, confirm: bool = False,
    ) -> Memory:
        with self._write() as db:
            before: Fact
            memory_id: str
            before, memory_id = self._fact(db, fact_id)
            self._row(db, memory_id, version)
            now: datetime = utc_now()
            changed: JsonObject = {}
            if text is not None:
                changed['text'] = clean_text(text, 'text')
                self._require_new_fact(db, memory_id, changed['text'], fact_id)
            if basis is not None:
                changed['basis'] = basis
            if source is not None:
                changed['source'] = clean_text(source, 'source')
            if expires_at is not None or clear_expiry:
                changed['expires_at'] = expires_at
            after: Fact = before.model_copy(update=changed)
            if after != before:
                after = after.model_copy(update={'updated_at': now})
            if confirm:
                after = after.model_copy(update={'confirmed_at': now})
            if after == before:
                return self._load(db, memory_id)
            db.execute(
                'UPDATE facts SET text = ?, basis = ?, source = ?, updated_at = ?, '
                'confirmed_at = ?, expires_at = ? WHERE id = ?',
                (
                    after.text, after.basis, after.source, encode_date(after.updated_at),
                    encode_date(after.confirmed_at), encode_date(after.expires_at), fact_id,
                ),
            )
            self._commit_changes(db, memory_id, [(
                HistoryAction.FACT_UPDATED, fact_id,
                before.model_dump(mode='json'), after.model_dump(mode='json'),
            )])
            return self._load(db, memory_id)

    def remove_fact(self, fact_id: str, version: int, purge: bool = False) -> Memory:
        '''
        Remove a fact. History keeps its text unless purge is true, which also erases every
        earlier version of it.
        '''
        with self._write() as db:
            before: Fact
            memory_id: str
            before, memory_id = self._fact(db, fact_id)
            self._row(db, memory_id, version)
            seq: int = db.execute('SELECT seq FROM facts WHERE id = ?', (fact_id,)).fetchone()[0]
            db.execute('DELETE FROM facts_fts WHERE rowid = ?', (seq,))
            db.execute('DELETE FROM facts WHERE id = ?', (fact_id,))
            if purge:
                db.execute('DELETE FROM history WHERE fact_id = ?', (fact_id,))
            self._commit_changes(db, memory_id, [(
                HistoryAction.FACT_REMOVED, fact_id,
                None if purge else before.model_dump(mode='json'), None,
            )])
            memory: Memory = self._load(db, memory_id)
        if purge:
            self._flush_deleted_text()
        return memory

    def forget(self, memory_id: str) -> MemorySummary:
        '''Delete a memory with its facts, embeddings, and history. This can't be undone.'''
        with self._write() as db:
            summary: MemorySummary = self._summary(self._row(db, memory_id))
            db.execute(
                'DELETE FROM facts_fts WHERE rowid IN (SELECT seq FROM facts WHERE memory_id = ?)',
                (memory_id,),
            )
            db.execute('DELETE FROM memories WHERE id = ?', (memory_id,))
        self._flush_deleted_text()
        return summary

    # Embeddings

    def embedding_texts(self) -> dict[str, str]:
        '''The text to embed for each fact. The name gives a short fact its subject.'''
        with self._read() as db:
            return {
                row['id']: f'{row["name"]}: {row["text"]}'
                for row in db.execute(
                    'SELECT f.id, f.text, m.name FROM facts f JOIN memories m ON m.id = f.memory_id'
                )
            }

    def load_embeddings(self) -> dict[str, tuple[str, bytes]]:
        with self._read() as db:
            return {
                row['fact_id']: (row['digest'], row['vector'])
                for row in db.execute('SELECT * FROM embeddings')
            }

    def save_embeddings(self, rows: list[tuple[str, str, bytes]]) -> None:
        '''Each row is a fact ID, the digest of what was embedded, and the vector.'''
        with self._write() as db:
            # Embedding takes time, so skip a fact that was removed meanwhile.
            db.executemany(
                'INSERT INTO embeddings (fact_id, digest, vector) '
                'SELECT ?1, ?2, ?3 WHERE EXISTS (SELECT 1 FROM facts WHERE id = ?1) '
                'ON CONFLICT (fact_id) DO UPDATE SET digest = ?2, vector = ?3', rows,
            )

    # Missed queries

    def record_miss(self, query: str, topics: list[str], mode: SearchMode) -> None:
        '''
        Remember a search that found nothing, to show where retrieval is weak. This goes in the
        database and not the log, because a query can hold private text.
        '''
        with self._write() as db:
            db.execute(
                'INSERT INTO missed_queries (query, topics, mode, searched_at) '
                'VALUES (?, ?, ?, ?)', (query, json.dumps(topics), mode, encode_date(utc_now())),
            )

    def list_misses(self) -> list[MissedQuery]:
        with self._read() as db:
            return [
                MissedQuery(
                    query=row['query'], topics=json.loads(row['topics']), mode=row['mode'],
                    searched_at=row['searched_at'],
                )
                for row in db.execute('SELECT * FROM missed_queries ORDER BY seq')
            ]

    # Helpers that run inside a transaction

    @staticmethod
    def _summary(row: sqlite3.Row) -> MemorySummary:
        return MemorySummary(id=row['id'], name=row['name'], description=row['description'])

    @staticmethod
    def _visible(topics: list[str]) -> tuple[str, list[str]]:
        '''A condition on `facts f` that hides expired facts and filters by any of the topics.'''
        condition: str = '(f.expires_at IS NULL OR f.expires_at > ?)'
        values: list[str] = [str(encode_date(utc_now()))]
        if topics:
            marks: str = ', '.join('?' * len(topics))
            condition += (
                f' AND f.memory_id IN (SELECT memory_id FROM topics WHERE topic IN ({marks}))'
            )
            values += topics
        return condition, values

    @staticmethod
    def _row(db: sqlite3.Connection, memory_id: str, version: int | None = None) -> sqlite3.Row:
        '''The memory's row, checked against the version the caller read if one is given.'''
        row: sqlite3.Row | None = db.execute(
            'SELECT * FROM memories WHERE id = ?', (memory_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f'No memory has the ID {memory_id}.')
        if version is not None and row['version'] != version:
            raise ConflictError(
                f'The memory "{row["name"]}" is at version {row["version"]}, not {version}. '
                'Read it again, then repeat the change if it still applies.'
            )
        return row

    @staticmethod
    def _to_fact(row: sqlite3.Row) -> Fact:
        return Fact(**{field: row[field] for field in Fact.model_fields})

    def _fact(self, db: sqlite3.Connection, fact_id: str) -> tuple[Fact, str]:
        row: sqlite3.Row | None = db.execute(
            'SELECT * FROM facts WHERE id = ?', (fact_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f'No fact has the ID {fact_id}.')
        return self._to_fact(row), row['memory_id']

    def _load(
        self, db: sqlite3.Connection, memory_id: str, include_expired: bool = False,
    ) -> Memory:
        row: sqlite3.Row = self._row(db, memory_id)
        metadata: JsonObject = self._metadata(db, memory_id)
        now: str = str(encode_date(utc_now()))
        return Memory(
            id=memory_id, version=row['version'], **metadata,
            facts=[
                self._to_fact(fact) for fact in db.execute(
                    'SELECT * FROM facts WHERE memory_id = ? '
                    'AND (? OR expires_at IS NULL OR expires_at > ?) ORDER BY seq',
                    (memory_id, include_expired, now),
                )
            ],
        )

    def _metadata(self, db: sqlite3.Connection, memory_id: str) -> JsonObject:
        row: sqlite3.Row = self._row(db, memory_id)
        return {
            'name': row['name'],
            'description': row['description'],
            'aliases': [alias['alias'] for alias in db.execute(
                'SELECT alias FROM aliases WHERE memory_id = ? ORDER BY alias', (memory_id,),
            )],
            'topics': [topic['topic'] for topic in db.execute(
                'SELECT topic FROM topics WHERE memory_id = ? ORDER BY topic', (memory_id,),
            )],
        }

    @staticmethod
    def _require_free_name(db: sqlite3.Connection, name: str, own_id: str = '') -> None:
        if db.execute(
            'SELECT 1 FROM memories WHERE name = ? COLLATE NOCASE AND id != ?', (name, own_id),
        ).fetchone():
            raise ConflictError(f'A memory named "{name}" already exists.')

    @staticmethod
    def _require_new_fact(
        db: sqlite3.Connection, memory_id: str, text: str, own_id: str = '',
    ) -> None:
        row: sqlite3.Row | None = db.execute(
            'SELECT id FROM facts WHERE memory_id = ? AND text = ? COLLATE NOCASE AND id != ?',
            (memory_id, text, own_id),
        ).fetchone()
        if row is not None:
            raise ConflictError(
                f'This memory already holds that fact as {row["id"]}. '
                'To record that it still holds, confirm it with update_fact.'
            )

    @staticmethod
    def _set_labels(
        db: sqlite3.Connection, memory_id: str, aliases: list[str] | None,
        topics: list[str] | None,
    ) -> None:
        '''Replace the aliases or topics. None leaves them alone.'''
        if aliases is not None:
            db.execute('DELETE FROM aliases WHERE memory_id = ?', (memory_id,))
            db.executemany(
                'INSERT OR IGNORE INTO aliases VALUES (?, ?)',
                [(memory_id, alias) for alias in clean_labels(aliases)],
            )
        if topics is not None:
            cleaned: list[str] = clean_topics(topics)
            if not cleaned:
                # list_topics is how a client finds a memory without knowing its name.
                raise InvalidRequestError('A memory needs at least one topic.')
            db.execute('DELETE FROM topics WHERE memory_id = ?', (memory_id,))
            db.executemany(
                'INSERT INTO topics VALUES (?, ?)', [(memory_id, topic) for topic in cleaned],
            )

    def _insert_fact(
        self, db: sqlite3.Connection, memory_id: str, new: FactInput | DatedFact,
    ) -> Change:
        dated: DatedFact = new if isinstance(new, DatedFact) else DatedFact(new, utc_now())
        fact: Fact = Fact(
            id=str(uuid.uuid4()),
            text=clean_text(dated.fact.text, 'text'),
            basis=dated.fact.basis,
            source=clean_text(dated.fact.source, 'source'),
            created_at=dated.recorded_at,
            updated_at=dated.recorded_at,
            expires_at=dated.fact.expires_at,
        )
        self._require_new_fact(db, memory_id, fact.text)
        db.execute(
            'INSERT INTO facts (id, memory_id, text, basis, source, created_at, updated_at, '
            'expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (
                fact.id, memory_id, fact.text, fact.basis, fact.source,
                encode_date(fact.created_at), encode_date(fact.updated_at),
                encode_date(fact.expires_at),
            ),
        )
        return HistoryAction.FACT_ADDED, fact.id, None, fact.model_dump(mode='json')

    def _commit_changes(
        self, db: sqlite3.Connection, memory_id: str, changes: list[Change],
    ) -> None:
        '''Raise the version once for the whole write, log the changes, and refresh the index.'''
        db.execute('UPDATE memories SET version = version + 1 WHERE id = ?', (memory_id,))
        version: int = self._row(db, memory_id)['version']
        now: str = str(encode_date(utc_now()))
        db.executemany(
            'INSERT INTO history (memory_id, version, action, fact_id, before, after, changed_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            [
                (
                    memory_id, version, action, fact_id,
                    None if before is None else json.dumps(before),
                    None if after is None else json.dumps(after), now,
                )
                for action, fact_id, before, after in changes
            ],
        )
        # Every fact's index row repeats the name, aliases, and topics, so rebuild them all.
        metadata: JsonObject = self._metadata(db, memory_id)
        facts: list[sqlite3.Row] = db.execute(
            'SELECT seq, text FROM facts WHERE memory_id = ?', (memory_id,),
        ).fetchall()
        db.executemany('DELETE FROM facts_fts WHERE rowid = ?', [(row['seq'],) for row in facts])
        db.executemany(
            'INSERT INTO facts_fts (rowid, text, name, aliases, topics, description) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            [
                (
                    row['seq'], row['text'], metadata['name'], ' '.join(metadata['aliases']),
                    ' '.join(metadata['topics']), metadata['description'],
                )
                for row in facts
            ],
        )

    def _flush_deleted_text(self) -> None:
        '''Empty the write-ahead log, which still holds pages from before the deletion.'''
        connection: sqlite3.Connection = self._connect()
        try:
            busy: int = connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]
            if busy:
                log.warning(
                    'Another connection is reading, so deleted text stays in %s-wal until the '
                    'next checkpoint.', self.path,
                )
        finally:
            connection.close()
