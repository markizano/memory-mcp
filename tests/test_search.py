import pytest

from rememberall import (
    CreateResult,
    FactInput,
    InvalidRequestError,
    MemoryService,
    SearchDetail,
    SearchMode,
    SearchResult,
)
from tests.conftest import FakeOllama


@pytest.fixture
def filled(service: MemoryService) -> MemoryService:
    memories: list[tuple[str, str, list[str]]] = [
        ('Robin', 'people', ['Robin is the husband', 'Drinks espresso every morning']),
        ('Garage', 'home', ['The truck is a 1998 model', 'Code for the door is in the safe']),
        ('Atlas', 'infrastructure', ['Main server with 128 GB of RAM']),
    ]
    for name, topic, texts in memories:
        service.create_memory(
            name, f'Notes on {name}', [topic],
            [FactInput(text=text, source='test') for text in texts], allow_similar=True,
        )
    return service


def texts(result: SearchResult) -> list[str]:
    return [hit.text for hit in result.facts]


def test_a_query_finds_a_fact_that_shares_no_word_with_it(filled: MemoryService) -> None:
    result: SearchResult = filled.search('Who is my spouse?')
    assert result.mode is SearchMode.HYBRID
    assert texts(result) == ['Robin is the husband']
    assert result.facts[0].similarity is not None and result.facts[0].similarity > 0.9


def test_a_fact_that_matches_both_ways_ranks_first(filled: MemoryService) -> None:
    filled.add_fact(filled.get_memory('Atlas').id, FactInput(text='Runs a host', source='test'))
    assert texts(filled.search('server'))[0] == 'Main server with 128 GB of RAM'


def test_keywords_still_work_when_ollama_is_down(
    filled: MemoryService, ollama: FakeOllama,
) -> None:
    ollama.status = 500
    result: SearchResult = filled.search('truck')
    assert result.mode is SearchMode.KEYWORD
    assert result.notice is not None and 'unavailable' in result.notice
    assert texts(result) == ['The truck is a 1998 model']

    # A fact saved during the outage is embedded by the first search after it.
    robin: str = filled.get_memory('Robin').id
    filled.add_fact(robin, FactInput(text='Has a puppy', source='test'))
    ollama.status = 200
    assert texts(filled.search('pet')) == ['Has a puppy']


def test_only_changed_facts_are_embedded_again(
    filled: MemoryService, ollama: FakeOllama,
) -> None:
    assert filled.engine.refresh() == 5
    assert filled.engine.refresh() == 0
    memory = filled.get_memory('Atlas')
    filled.update_fact(memory.facts[0].id, memory.version, text='Retired machine')
    ollama.inputs.clear()
    assert filled.engine.refresh() == 1
    assert ollama.inputs == ['search_document: Atlas: Retired machine']


def test_topics_filter_and_browse(filled: MemoryService) -> None:
    assert filled.search('server', topics=['people']).facts == []
    browse: SearchResult = filled.search(topics=['Home'], limit=1)
    assert browse.mode is SearchMode.BROWSE
    assert len(browse.facts) == 1
    assert browse.notice is not None and '1 of 2' in browse.notice
    with pytest.raises(InvalidRequestError):
        filled.search()


def test_full_detail_returns_whole_memories(filled: MemoryService) -> None:
    result: SearchResult = filled.search('spouse', detail=SearchDetail.FULL)
    assert [memory.name for memory in result.memories] == ['Robin']
    assert len(result.memories[0].facts) == 2


def test_a_search_that_finds_nothing_is_recorded(filled: MemoryService) -> None:
    assert filled.search('submarine').facts == []
    assert [miss.query for miss in filled.list_misses()] == ['submarine']


@pytest.mark.parametrize('query', ['"', 'a AND (', 'text:*', 'NEAR(x', "'; DROP TABLE facts", '?'])
def test_query_syntax_in_user_text_is_harmless(filled: MemoryService, query: str) -> None:
    filled.search(query)
    assert len(filled.list_topics()) == 3


def test_creating_a_look_alike_returns_the_existing_memory(filled: MemoryService) -> None:
    fact: FactInput = FactInput(text='Likes tea', source='test')
    same_name: CreateResult = filled.create_memory('robin', 'Someone', ['people'], [fact])
    assert same_name.created is None
    assert [memory.name for memory in same_name.similar] == ['Robin']
    same_meaning: CreateResult = filled.create_memory('My spouse', 'Family', ['people'], [fact])
    assert [memory.name for memory in same_meaning.similar] == ['Robin']
    forced: CreateResult = filled.create_memory(
        'My spouse', 'Family', ['people'], [fact], allow_similar=True,
    )
    assert forced.created is not None
