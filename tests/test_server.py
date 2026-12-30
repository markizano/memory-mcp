'''The MCP server over real HTTP, the way Bifrost calls it.'''
import asyncio
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
import requests
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError

from rememberall import AppConfig, MemoryService, build_server, healthcheck
from tests.conftest import TOKEN

type Steps = Callable[[Client], Awaitable[None]]


@pytest.fixture
def url(service: MemoryService, config: AppConfig) -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port: int = probe.getsockname()[1]
    server: uvicorn.Server = uvicorn.Server(uvicorn.Config(
        build_server(service, config).http_app(path='/mcp', stateless_http=True),
        host='127.0.0.1', port=port, log_level='warning',
    ))
    thread: threading.Thread = threading.Thread(target=server.run)
    thread.start()
    deadline: float = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f'http://127.0.0.1:{port}'
    server.should_exit = True
    thread.join()


def run(url: str, steps: Steps) -> None:
    async def session() -> None:
        async with Client(f'{url}/mcp', auth=TOKEN) as client:
            await steps(client)
    asyncio.run(session())


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    content: Any = result.structured_content
    # MCP wraps a list in an object, because structured content must be one.
    return content['result'] if set(content) == {'result'} else content


def test_requests_without_the_right_token_are_refused(url: str) -> None:
    body: dict[str, object] = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
    accept: dict[str, str] = {'Accept': 'application/json, text/event-stream'}
    for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': f'Basic {TOKEN}'}):
        assert requests.post(
            f'{url}/mcp', json=body, headers={**accept, **headers}, timeout=5,
        ).status_code == 401
    assert requests.get(f'{url}/health', timeout=5).json() == {'status': 'ok'}


def test_the_health_check_follows_the_configured_address(
    url: str, config: AppConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The default host is 0.0.0.0, which is an address to listen on and not one to connect to.
    config.server.port = int(url.rpartition(':')[2])
    monkeypatch.setattr(healthcheck, 'load_config', lambda: config)
    assert healthcheck.main() == 0
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        config.server.port = unused.getsockname()[1]
        assert healthcheck.main() == 1


def test_a_client_can_run_the_whole_flow(url: str) -> None:
    async def steps(client: Client) -> None:
        tools: dict[str, Any] = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == {
            'list_topics', 'search', 'get_memory', 'get_history', 'create_memory',
            'update_memory', 'add_fact', 'update_fact', 'remove_fact', 'forget',
        }
        created: dict[str, Any] = (await call(
            client, 'create_memory', name='Robin', description='A friend', topics=['people'],
            facts=[{'text': 'Drives a truck', 'source': 'chat'}],
        ))['created']
        assert (await call(client, 'list_topics'))[0]['memories'][0]['name'] == 'Robin'

        hit: dict[str, Any] = (await call(client, 'search', query='vehicle'))['facts'][0]
        assert hit['text'] == 'Drives a truck'
        changed: dict[str, Any] = await call(
            client, 'update_fact', fact_id=hit['fact_id'], version=hit['version'],
            text='Drives a van',
        )
        assert changed['version'] == 2
        added: dict[str, Any] = await call(
            client, 'add_fact', memory_id=created['id'],
            fact={'text': 'Has a dog', 'source': 'chat', 'basis': 'inferred'},
        )
        assert added['fact']['basis'] == 'inferred'
        await call(
            client, 'remove_fact', fact_id=added['fact']['id'], version=added['version'],
        )
        memory: dict[str, Any] = await call(client, 'get_memory', memory='Robin')
        assert [fact['text'] for fact in memory['facts']] == ['Drives a van']
        assert len(await call(client, 'get_history', memory='Robin')) == 5
        await call(client, 'forget', memory_id=created['id'])
        assert await call(client, 'list_topics') == []
    run(url, steps)


def test_clients_see_errors_they_can_fix_but_no_internals(
    url: str, service: MemoryService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def steps(client: Client) -> None:
        with pytest.raises(ToolError, match='No memory has the ID, name, or alias "Nobody"'):
            await call(client, 'get_memory', memory='Nobody')
        with pytest.raises(ToolError, match='recorded_at|created_at|Unexpected|unexpected|extra'):
            await call(client, 'add_fact', memory_id='x', fact={
                'text': 'a', 'source': 'b', 'created_at': '2001-01-01T00:00:00Z',
            })

        def explode() -> None:
            raise RuntimeError('secret path /var/lib')
        monkeypatch.setattr(service, 'list_topics', explode)
        with pytest.raises(ToolError) as caught:
            await call(client, 'list_topics')
        assert 'secret' not in str(caught.value)
    run(url, steps)
