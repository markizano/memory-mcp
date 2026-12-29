'''
Find facts by keyword and by meaning, and merge both rankings into one.

Keywords catch exact names and numbers. Embeddings catch a fact that says "husband" when the query
says "spouse". When Ollama is down, keyword results still come back, with a notice.
'''
import hashlib
import logging

import numpy as np

from rememberall.config import SearchConfig
from rememberall.embeddings import Embedder, Vector
from rememberall.errors import EmbeddingError, InvalidRequestError
from rememberall.store import MemoryStore, clean_topics
from rememberall.types import FactHit, Memory, SearchDetail, SearchMode, SearchResult

log: logging.Logger = logging.getLogger(__name__)

# How many facts each ranking contributes before merging.
CANDIDATES: int = 50

# The constant from the reciprocal rank fusion paper (Cormack et al., 2009). It keeps one first
# place from outweighing a good place in both rankings.
RRF_K: int = 60


def merge_rankings(rankings: list[list[str]]) -> list[str]:
    '''
    Reciprocal rank fusion. It uses only positions, because a BM25 score and a cosine similarity
    aren't on the same scale and can't be added.
    '''
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, fact_id in enumerate(ranking, start=1):
            scores[fact_id] = scores.get(fact_id, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda fact_id: -scores[fact_id])


class SearchEngine:

    def __init__(self, store: MemoryStore, embedder: Embedder, config: SearchConfig) -> None:
        self.store: MemoryStore = store
        self.embedder: Embedder = embedder
        self.config: SearchConfig = config

    def refresh(self) -> int:
        '''
        Embed every fact whose vector is missing or out of date, and return how many there were.

        A write doesn't embed, so saving a fact works while Ollama is down. The next search
        catches up.
        '''
        texts: dict[str, str] = self.store.embedding_texts()
        saved: dict[str, tuple[str, bytes]] = self.store.load_embeddings()
        # The digest covers the model too, so changing the model re-embeds everything.
        digests: dict[str, str] = {
            fact_id: hashlib.sha256(f'{self.embedder.fingerprint}\n{text}'.encode()).hexdigest()
            for fact_id, text in texts.items()
        }
        stale: list[str] = [
            fact_id for fact_id, digest in digests.items()
            if fact_id not in saved or saved[fact_id][0] != digest
        ]
        if stale:
            vectors: list[Vector] = self.embedder.embed_documents(
                [texts[fact_id] for fact_id in stale],
            )
            self.store.save_embeddings([
                (fact_id, digests[fact_id], vector.astype(np.float32).tobytes())
                for fact_id, vector in zip(stale, vectors, strict=True)
            ])
            log.info('Embedded %d facts', len(stale))
        return len(stale)

    def similarities(self, vector: Vector, fact_ids: list[str]) -> dict[str, float]:
        '''
        Cosine similarity of each fact to the vector, highest first.

        This compares every fact. At thousands of facts that takes milliseconds, so a vector
        database would add a dependency and no speed.
        '''
        saved: dict[str, tuple[str, bytes]] = self.store.load_embeddings()
        # A fact added since refresh() has no vector yet, or one from another model.
        usable: list[str] = [
            fact_id for fact_id in fact_ids
            if fact_id in saved and len(saved[fact_id][1]) == vector.size * 4
        ]
        if not usable:
            return {}
        matrix: Vector = np.stack(
            [np.frombuffer(saved[fact_id][1], dtype=np.float32) for fact_id in usable],
        )
        scores: Vector = matrix @ vector.astype(np.float32)
        return {usable[i]: float(scores[i]) for i in np.argsort(-scores)}

    def search(
        self, query: str | None, topics: list[str], detail: SearchDetail, limit: int,
    ) -> SearchResult:
        topics = clean_topics(topics)
        text: str = (query or '').strip()
        if not text and not topics:
            raise InvalidRequestError('Give a query, topics, or both.')

        notice: str | None = None
        mode: SearchMode
        matches: dict[str, float] = {}
        ranking: list[str]
        if text:
            mode = SearchMode.HYBRID
            keywords: list[str] = self.store.search_keywords(text, topics, CANDIDATES)
            try:
                matches = self._semantic(text, topics)
            except EmbeddingError as error:
                mode = SearchMode.KEYWORD
                notice = 'Semantic search is unavailable, so only keyword matches are included.'
                log.error('Semantic search failed: %s', error)
            ranking = merge_rankings([keywords, list(matches)])
        else:
            mode = SearchMode.BROWSE
            ranking = self.store.visible_fact_ids(topics)

        result: SearchResult = SearchResult(mode=mode, notice=notice)
        found: int
        if detail is SearchDetail.FULL:
            hits: list[FactHit] = self.store.get_hits(ranking)
            memory_ids: list[str] = list(dict.fromkeys(hit.memory_id for hit in hits))
            found = len(memory_ids)
            memories: list[Memory] = [
                self.store.get_memory(memory_id) for memory_id in memory_ids[:limit]
            ]
            result.memories = memories
        else:
            found = len(ranking)
            result.facts = self.store.get_hits(ranking[:limit])
            for hit in result.facts:
                if hit.fact_id in matches:
                    hit.similarity = round(matches[hit.fact_id], 3)
        if found > limit:
            more: str = f'Showing {limit} of {found} matches. Raise limit or narrow the search.'
            result.notice = f'{notice} {more}' if notice else more
        if not found and text:
            self.store.record_miss(text, topics, mode)
        log.info('Search mode=%s found=%d limit=%d', mode, found, limit)
        return result

    def similar_memories(self, name: str, description: str, aliases: list[str]) -> list[str]:
        '''IDs of the memories that already seem to cover this subject, best match first.'''
        found: list[str] = []
        for label in [name, *aliases]:
            found += self.store.find_memory_ids(label)
        try:
            self.refresh()
            vector: Vector = self.embedder.embed_documents([f'{name}: {description}'])[0]
            scores: dict[str, float] = self.similarities(vector, self.store.visible_fact_ids([]))
            close: list[str] = [
                fact_id for fact_id, score in scores.items()
                if score >= self.config.duplicate_similarity
            ]
            found += [hit.memory_id for hit in self.store.get_hits(close)]
        except EmbeddingError as error:
            # Exact names still work, so creating a memory doesn't depend on Ollama.
            log.error('The duplicate check used names only: %s', error)
        return list(dict.fromkeys(found))

    def _semantic(self, text: str, topics: list[str]) -> dict[str, float]:
        self.refresh()
        scores: dict[str, float] = self.similarities(
            self.embedder.embed_query(text), self.store.visible_fact_ids(topics),
        )
        close: list[tuple[str, float]] = [
            (fact_id, score) for fact_id, score in scores.items()
            if score >= self.config.min_similarity
        ]
        return dict(close[:CANDIDATES])
