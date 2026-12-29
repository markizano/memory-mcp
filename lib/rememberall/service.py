'''
The operations that the MCP server and the command line share. This class joins the store and the
search engine and holds no storage or protocol code of its own.
'''
from datetime import datetime

from rememberall.config import AppConfig
from rememberall.embeddings import Embedder, OllamaEmbedder
from rememberall.errors import ConflictError, NotFoundError
from rememberall.search import SearchEngine
from rememberall.store import MemoryStore
from rememberall.types import (
    CreateResult,
    Fact,
    FactBasis,
    FactInput,
    HistoryEntry,
    Memory,
    MemorySummary,
    MissedQuery,
    SearchDetail,
    SearchResult,
    TopicSummary,
    WriteResult,
)


class MemoryService:

    def __init__(self, store: MemoryStore, engine: SearchEngine) -> None:
        self.store: MemoryStore = store
        self.engine: SearchEngine = engine

    @classmethod
    def from_config(cls, config: AppConfig, embedder: Embedder | None = None) -> 'MemoryService':
        store: MemoryStore = MemoryStore(config.database.path)
        return cls(store, SearchEngine(
            store, embedder or OllamaEmbedder(config.ollama), config.search,
        ))

    def list_topics(self) -> list[TopicSummary]:
        return self.store.list_topics()

    def search(
        self, query: str | None = None, topics: list[str] | None = None,
        detail: SearchDetail = SearchDetail.FACTS, limit: int = 10,
    ) -> SearchResult:
        return self.engine.search(query, topics or [], detail, limit)

    def get_memory(self, memory: str, include_expired: bool = False) -> Memory:
        '''Look a memory up by ID, name, or alias.'''
        return self.store.get_memory(self.resolve(memory), include_expired)

    def get_history(self, memory: str, limit: int = 20) -> list[HistoryEntry]:
        return self.store.get_history(self.resolve(memory), limit)

    def create_memory(
        self, name: str, description: str, topics: list[str], facts: list[FactInput],
        aliases: list[str] | None = None, allow_similar: bool = False,
    ) -> CreateResult:
        '''
        Create a memory, or return the existing ones that look like the same subject.
        allow_similar skips that check, but a name can't be used twice either way.
        '''
        if not allow_similar:
            similar: list[str] = self.engine.similar_memories(name, description, aliases or [])
            if similar:
                return CreateResult(similar=self.store.get_summaries(similar))
        return CreateResult(created=self.store.create_memory(
            name, description, aliases or [], topics, list(facts),
        ))

    def update_memory(
        self, memory_id: str, version: int, name: str | None = None,
        description: str | None = None, aliases: list[str] | None = None,
        topics: list[str] | None = None,
    ) -> WriteResult:
        return self._result(
            self.store.update_memory(memory_id, version, name, description, aliases, topics),
        )

    def add_fact(self, memory_id: str, fact: FactInput) -> WriteResult:
        memory: Memory = self.store.add_facts(memory_id, [fact])
        # Facts are in the order they were added. One that is already expired isn't listed.
        added: list[Fact] = [item for item in memory.facts if item.text == fact.text.strip()]
        return self._result(memory, added[-1] if added else None)

    def update_fact(
        self, fact_id: str, version: int, text: str | None = None, basis: FactBasis | None = None,
        source: str | None = None, expires_at: datetime | None = None,
        clear_expiry: bool = False, confirm: bool = False,
    ) -> WriteResult:
        memory: Memory = self.store.update_fact(
            fact_id, version, text, basis, source, expires_at, clear_expiry, confirm,
        )
        updated: list[Fact] = [item for item in memory.facts if item.id == fact_id]
        return self._result(memory, updated[0] if updated else None)

    def remove_fact(self, fact_id: str, version: int, purge: bool = False) -> WriteResult:
        return self._result(self.store.remove_fact(fact_id, version, purge))

    def forget(self, memory_id: str) -> MemorySummary:
        return self.store.forget(memory_id)

    def list_misses(self) -> list[MissedQuery]:
        return self.store.list_misses()

    @staticmethod
    def _result(memory: Memory, fact: Fact | None = None) -> WriteResult:
        return WriteResult(
            memory_id=memory.id, memory_name=memory.name, version=memory.version, fact=fact,
        )

    def resolve(self, memory: str) -> str:
        found: list[str] = self.store.find_memory_ids(memory)
        if not found:
            raise NotFoundError(
                f'No memory has the ID, name, or alias "{memory}". Try search or list_topics.'
            )
        if len(found) > 1:
            raise ConflictError(
                f'"{memory}" matches {len(found)} memories. Use one of these IDs: '
                f'{", ".join(found)}.'
            )
        return found[0]
