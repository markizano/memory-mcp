'''
The data structures that the store, search, and MCP server share.

A Memory is a named subject, such as a person or a project. Each Fact under it carries its own
dates and source, so an old fact is visible as old even when its neighbors are new.
'''
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

type JsonObject = dict[str, Any]


class FactBasis(StrEnum):
    '''Whether the person said it, or an assistant concluded it.'''
    STATED = 'stated'
    INFERRED = 'inferred'


class SearchDetail(StrEnum):
    FACTS = 'facts'
    FULL = 'full'


class SearchMode(StrEnum):
    '''How a search found its results.'''
    HYBRID = 'hybrid'
    KEYWORD = 'keyword'
    BROWSE = 'browse'


class HistoryAction(StrEnum):
    MEMORY_CREATED = 'memory_created'
    MEMORY_UPDATED = 'memory_updated'
    FACT_ADDED = 'fact_added'
    FACT_UPDATED = 'fact_updated'
    FACT_REMOVED = 'fact_removed'


class Fact(BaseModel):
    id: str
    text: str
    basis: FactBasis
    source: str
    created_at: datetime
    updated_at: datetime
    # Separate from updated_at: rechecking a fact doesn't change it, but makes it more trustworthy.
    confirmed_at: datetime | None = None
    # None means permanent.
    expires_at: datetime | None = None


class Memory(BaseModel):
    # Stable, so renaming a memory doesn't break references to it.
    id: str
    name: str
    description: str
    aliases: list[str]
    topics: list[str]
    facts: list[Fact]
    # Goes up by one on every change. A write names the version it read, so two chats that edit
    # the same memory can't silently overwrite each other.
    version: int


class MemorySummary(BaseModel):
    id: str
    name: str
    description: str


class TopicSummary(BaseModel):
    topic: str
    memories: list[MemorySummary]


class FactInput(BaseModel):
    '''A new fact as a client sends it. The server sets the ID and the dates.'''
    # Refuse a date from a client out loud, so it doesn't believe that the server stored it.
    model_config = ConfigDict(extra='forbid')

    text: str = Field(min_length=1, description='One self-contained statement.')
    source: str = Field(
        min_length=1, description='Where the fact came from, such as "chat 2026-12-29" or a URL.',
    )
    basis: FactBasis = Field(
        default=FactBasis.STATED,
        description='"stated" if the person said it, "inferred" if you concluded it.',
    )
    expires_at: AwareDatetime | None = Field(
        default=None,
        description='When the fact stops being true, with a UTC offset. Leave out if permanent.',
    )


@dataclass(frozen=True)
class DatedFact:
    '''
    A new fact with the date it was first recorded elsewhere. Only the importer uses it, because
    a client that could set its own dates could make an old fact look fresh.
    '''
    fact: FactInput
    recorded_at: datetime


class FactHit(BaseModel):
    '''One search result, trimmed to what a client needs to use, judge, or change the fact.'''
    fact_id: str
    memory_id: str
    memory_name: str
    version: int
    text: str
    basis: FactBasis
    updated_at: datetime
    # Cosine similarity to the query. None when only keywords matched.
    similarity: float | None = None


class SearchResult(BaseModel):
    mode: SearchMode
    # Says what is missing from the results, so "nothing found" isn't read as "nothing stored".
    notice: str | None = None
    facts: list[FactHit] = []
    memories: list[Memory] = []


class CreateResult(BaseModel):
    '''Either the new memory, or the existing ones that look like the same subject.'''
    created: Memory | None = None
    similar: list[MemorySummary] = []


class WriteResult(BaseModel):
    '''
    What a change returns. It leaves out the memory's other facts, because a client that adds one
    fact to a large memory shouldn't get all of them back.
    '''
    memory_id: str
    memory_name: str
    version: int
    fact: Fact | None = None


class HistoryEntry(BaseModel):
    version: int
    action: HistoryAction
    changed_at: datetime
    fact_id: str | None = None
    before: JsonObject | None = None
    after: JsonObject | None = None


class MissedQuery(BaseModel):
    query: str
    topics: list[str]
    mode: SearchMode
    searched_at: datetime
