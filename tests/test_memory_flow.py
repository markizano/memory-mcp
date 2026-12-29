'''The life of a memory through the service: create, change, conflict, history, and deletion.'''
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rememberall import (
    AppConfig,
    ConflictError,
    CreateResult,
    Fact,
    FactInput,
    HistoryAction,
    HistoryEntry,
    InvalidRequestError,
    Memory,
    MemoryService,
    NotFoundError,
    WriteResult,
)


def new_fact(text: str, **fields: object) -> FactInput:
    return FactInput.model_validate({'text': text, 'source': 'test', **fields})


def create(service: MemoryService, name: str = 'Robin', *texts: str) -> Memory:
    result: CreateResult = service.create_memory(
        name, f'About {name}', ['People'], [new_fact(t) for t in texts or ('Lives in Oslo',)],
        allow_similar=True,
    )
    assert result.created is not None
    return result.created


def test_changing_one_fact_leaves_its_neighbors_dates_alone(service: MemoryService) -> None:
    memory: Memory = create(service, 'Robin', 'Lives in Oslo', 'Plays chess')
    oslo, chess = memory.facts
    service.update_fact(oslo.id, memory.version, text='Lives in Bergen')
    after: Memory = service.get_memory('robin')
    assert [fact.text for fact in after.facts] == ['Lives in Bergen', 'Plays chess']
    assert after.facts[0].updated_at > oslo.updated_at
    assert after.facts[0].created_at == oslo.created_at
    assert after.facts[1] == chess


def test_confirming_a_fact_does_not_count_as_changing_it(service: MemoryService) -> None:
    memory: Memory = create(service)
    result: WriteResult = service.update_fact(memory.facts[0].id, memory.version, confirm=True)
    fact: Fact | None = result.fact
    assert fact is not None
    assert fact.confirmed_at is not None
    assert fact.updated_at == memory.facts[0].updated_at


def test_a_write_based_on_a_stale_read_is_refused(service: MemoryService) -> None:
    memory: Memory = create(service)
    fact_id: str = memory.facts[0].id
    service.update_fact(fact_id, memory.version, text='Lives in Bergen')
    with pytest.raises(ConflictError, match='version 2, not 1'):
        service.update_fact(fact_id, memory.version, text='Lives in Tromso')
    with pytest.raises(ConflictError):
        service.remove_fact(fact_id, memory.version)
    with pytest.raises(ConflictError):
        service.update_memory(memory.id, memory.version, name='Rob')
    assert service.get_memory('Robin').facts[0].text == 'Lives in Bergen'


def test_a_refused_write_changes_nothing(service: MemoryService) -> None:
    memory: Memory = create(service)
    with pytest.raises(ConflictError, match='already holds that fact'):
        service.add_fact(memory.id, new_fact('lives in oslo'))
    with pytest.raises(InvalidRequestError, match='topic'):
        service.update_memory(memory.id, memory.version, name='Rob', topics=[' '])
    assert service.get_memory(memory.id) == memory
    assert len(service.get_history(memory.id)) == 2


def test_renaming_keeps_the_id_and_updates_search(service: MemoryService) -> None:
    memory: Memory = create(service)
    service.update_memory(memory.id, memory.version, name='Kim', aliases=['Kimmy', 'kimmy'])
    assert service.get_memory('KIMMY').id == memory.id
    assert service.get_memory('KIMMY').aliases == ['Kimmy']
    assert [hit.memory_name for hit in service.search('Kim').facts] == ['Kim']
    with pytest.raises(NotFoundError):
        service.get_memory('Robin')


def test_history_shows_what_each_change_replaced(service: MemoryService) -> None:
    memory: Memory = create(service)
    fact_id: str = memory.facts[0].id
    service.update_fact(fact_id, 1, text='Lives in Bergen')
    service.remove_fact(fact_id, 2)
    history: list[HistoryEntry] = service.get_history('Robin')
    assert [entry.action for entry in history] == [
        HistoryAction.FACT_REMOVED, HistoryAction.FACT_UPDATED, HistoryAction.FACT_ADDED,
        HistoryAction.MEMORY_CREATED,
    ]
    assert history[1].before is not None and history[1].before['text'] == 'Lives in Oslo'
    assert history[1].after is not None and history[1].after['text'] == 'Lives in Bergen'


def test_expired_facts_disappear_unless_asked_for(service: MemoryService) -> None:
    past: datetime = datetime.now(UTC) - timedelta(days=1)
    future: datetime = datetime.now(UTC) + timedelta(days=1)
    memory: Memory = create(service)
    service.add_fact(memory.id, new_fact('Visits Paris', expires_at=past))
    service.add_fact(memory.id, new_fact('Visits Rome', expires_at=future))
    assert [fact.text for fact in service.get_memory('Robin').facts] == [
        'Lives in Oslo', 'Visits Rome',
    ]
    assert len(service.get_memory('Robin', include_expired=True).facts) == 3
    assert service.search('Paris').facts == []
    assert len(service.search('Rome').facts) == 1


def database_bytes(config: AppConfig) -> bytes:
    folder: Path = config.database.path.parent
    return b''.join(path.read_bytes() for path in folder.glob('memory.db*'))


def test_forget_and_purge_erase_the_text_from_disk(
    service: MemoryService, config: AppConfig,
) -> None:
    memory: Memory = create(service, 'Robin', 'Codeword zanzibar', 'Codeword quagmire')
    kept: Memory = create(service, 'Alex', 'Codeword marmalade')
    service.search('codeword')
    service.update_fact(memory.facts[0].id, 1, text='Codeword xylophone')
    service.remove_fact(memory.facts[0].id, 2, purge=True)
    content: bytes = database_bytes(config)
    assert b'zanzibar' not in content and b'xylophone' not in content
    assert b'quagmire' in content

    service.forget(memory.id)
    content = database_bytes(config)
    assert b'quagmire' not in content and b'Robin' not in content
    assert b'marmalade' in content
    assert service.get_memory('Alex') == kept
