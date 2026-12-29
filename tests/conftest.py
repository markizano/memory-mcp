'''
Shared fixtures. FakeOllama answers /api/embed over real HTTP, so the tests cover the request that
OllamaEmbedder sends and make no outside network call.
'''
import hashlib
import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from rememberall import AppConfig, MemoryService

TOKEN: str = 'test-token-0123456789-0123456789-abcdef'

# Each group is one dimension of the fake vectors, so words in a group mean the same thing.
CONCEPTS: list[set[str]] = [
    {'husband', 'spouse', 'partner', 'married'},
    {'car', 'vehicle', 'truck', 'drives'},
    {'coffee', 'espresso', 'drink', 'drinks'},
    {'server', 'machine', 'host', 'computer'},
    {'dog', 'pet', 'puppy'},
]


class FakeOllama:

    def __init__(self) -> None:
        self.inputs: list[str] = []
        self.status: int = 200
        fake: FakeOllama = self

        class Handler(BaseHTTPRequestHandler):

            def do_POST(self) -> None:
                body: dict[str, object] = json.loads(
                    self.rfile.read(int(self.headers['Content-Length'])),
                )
                inputs: list[str] = list(body['input'])  # type: ignore[call-overload]
                fake.inputs += inputs
                vectors: list[list[float]] = [fake.vector(text) for text in inputs]
                answer: bytes = json.dumps({'embeddings': vectors}).encode()
                self.send_response(fake.status)
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_: object) -> None:
                pass

        self.http: ThreadingHTTPServer = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url: str = f'http://127.0.0.1:{self.http.server_port}'
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    @staticmethod
    def vector(text: str) -> list[float]:
        prefix, _, content = text.partition(': ')
        assert prefix in {'search_query', 'search_document'}, f'missing prefix: {text}'
        words: set[str] = set(re.findall(r'\w+', content.casefold()))
        # Unrelated texts must not look alike, so each text also gets its own small component.
        own: list[float] = [0.0] * 256
        own[hashlib.sha256(content.encode()).digest()[0]] = 0.1
        return [float(bool(words & group)) for group in CONCEPTS] + own


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    fake: FakeOllama = FakeOllama()
    yield fake
    fake.http.shutdown()
    fake.http.server_close()


@pytest.fixture
def config(tmp_path: Path, ollama: FakeOllama) -> AppConfig:
    return AppConfig.model_validate({
        'server': {'token': TOKEN},
        'database': {'path': tmp_path / 'memory.db'},
        'ollama': {'url': ollama.url, 'timeout_seconds': 5},
    })


@pytest.fixture
def service(config: AppConfig) -> MemoryService:
    return MemoryService.from_config(config)
