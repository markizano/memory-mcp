'''
Turn text into vectors with a local Ollama embedding model.

This uses an embedding model rather than a chat model: it's fast enough to run on every search,
gives the same vector for the same text, and can't invent a result.
'''
import logging
from typing import Protocol

import numpy as np
import requests

from rememberall.config import OllamaConfig
from rememberall.errors import EmbeddingError

log: logging.Logger = logging.getLogger(__name__)

type Vector = np.ndarray

# Keeps one request short enough for the timeout when a first import embeds every fact.
BATCH_SIZE: int = 32


class Embedder(Protocol):
    '''What search needs from an embedding backend.'''

    # Identifies the model and its prefix. When it changes, stored vectors are out of date.
    fingerprint: str

    def embed_documents(self, texts: list[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def normalize(values: list[float]) -> Vector:
    '''Scale a vector to length 1, so a dot product of two of them is their cosine similarity.'''
    vector: Vector = np.asarray(values, dtype=np.float32)
    length: float = float(np.linalg.norm(vector))
    if vector.ndim != 1 or not np.isfinite(length) or length == 0:
        raise EmbeddingError('Ollama returned an empty or invalid embedding.')
    return vector / length


class OllamaEmbedder:

    def __init__(self, config: OllamaConfig) -> None:
        self.config: OllamaConfig = config
        self.fingerprint: str = f'{config.model}|{config.document_prefix}'

    def embed_documents(self, texts: list[str]) -> list[Vector]:
        vectors: list[Vector] = []
        for start in range(0, len(texts), BATCH_SIZE):
            batch: list[str] = texts[start:start + BATCH_SIZE]
            vectors += self._embed([self.config.document_prefix + text for text in batch])
        return vectors

    def embed_query(self, text: str) -> Vector:
        return self._embed([self.config.query_prefix + text])[0]

    def _embed(self, inputs: list[str]) -> list[Vector]:
        url: str = f'{self.config.url.rstrip("/")}/api/embed'
        try:
            response: requests.Response = requests.post(
                url,
                json={'model': self.config.model, 'input': inputs},
                timeout=self.config.timeout_seconds,
            )
            response.raise_for_status()
            embeddings: list[list[float]] = response.json()['embeddings']
        except requests.HTTPError as error:
            # A 404 here usually means that the model isn't pulled.
            raise EmbeddingError(
                f'{url} returned HTTP {error.response.status_code} for {self.config.model}.'
            ) from error
        except (requests.RequestException, KeyError, TypeError, ValueError) as error:
            raise EmbeddingError(f'{url} failed: {type(error).__name__}.') from error
        if len(embeddings) != len(inputs):
            raise EmbeddingError(
                f'{url} returned {len(embeddings)} embeddings for {len(inputs)} texts.'
            )
        return [normalize(values) for values in embeddings]
