'''
A self-hosted MCP server that stores, dates, and searches an assistant's long-term memory.
'''
from rememberall.auth import BearerTokenVerifier
from rememberall.config import (
    AppConfig,
    DatabaseConfig,
    OllamaConfig,
    SearchConfig,
    ServerConfig,
    load_config,
)
from rememberall.embeddings import Embedder, OllamaEmbedder, Vector
from rememberall.errors import (
    ConfigError,
    ConflictError,
    EmbeddingError,
    InvalidRequestError,
    NotFoundError,
    RememberAllError,
)
from rememberall.importer import ImportReport, MirrorImporter
from rememberall.search import SearchEngine
from rememberall.server import build_server, run_server
from rememberall.service import MemoryService
from rememberall.store import MemoryStore
from rememberall.types import (
    CreateResult,
    DatedFact,
    Fact,
    FactBasis,
    FactHit,
    FactInput,
    HistoryAction,
    HistoryEntry,
    Memory,
    MemorySummary,
    MissedQuery,
    SearchDetail,
    SearchMode,
    SearchResult,
    TopicSummary,
    WriteResult,
)

__all__ = [
    'AppConfig',
    'BearerTokenVerifier',
    'ConfigError',
    'ConflictError',
    'CreateResult',
    'DatabaseConfig',
    'DatedFact',
    'Embedder',
    'EmbeddingError',
    'Fact',
    'FactBasis',
    'FactHit',
    'FactInput',
    'HistoryAction',
    'HistoryEntry',
    'ImportReport',
    'InvalidRequestError',
    'Memory',
    'MemoryService',
    'MemoryStore',
    'MemorySummary',
    'MirrorImporter',
    'MissedQuery',
    'NotFoundError',
    'OllamaConfig',
    'OllamaEmbedder',
    'RememberAllError',
    'SearchConfig',
    'SearchDetail',
    'SearchEngine',
    'SearchMode',
    'SearchResult',
    'ServerConfig',
    'TopicSummary',
    'Vector',
    'WriteResult',
    'build_server',
    'load_config',
    'run_server',
]
