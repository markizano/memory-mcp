import json
import subprocess
from pathlib import Path

import pytest

from rememberall import FactBasis, FactInput, ImportReport, Memory, MemoryService, MirrorImporter

ROBIN: str = '''---
name: robin
description: Robin: a friend in Oslo
sources: [chat]
aliases: [Rob, "R. Hansen"]
---
- [stated] Lives in Oslo
- [inferred] Likes winter
- [stated] Meets on Fridays:
  - [stated] at the cafe

## Travel
- [stated] Went to Rome

## History
- 2026-01-02: moved house
'''


class Mirror:
    '''A small Git repository in the layout of claude-memory.'''

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.dates: dict[str, dict[str, object]] = {}
        root.mkdir()
        self.git('init', '-q')

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
             *arguments], check=True,
        )

    def sync(self, path: str, content: str, updated: str) -> None:
        file: Path = self.root / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(content)
        self.dates[path] = {'updated': updated, 'size': len(content)}
        manifest: Path = self.root / '.sync/manifest.json'
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text(json.dumps(self.dates))
        self.git('add', '-A')
        self.git('commit', '-qm', updated)


@pytest.fixture
def mirror(tmp_path: Path) -> Mirror:
    mirror: Mirror = Mirror(tmp_path / 'mirror')
    (mirror.root / 'README.md').write_text('# Not a memory\n')
    mirror.sync('people/robin.md', ROBIN, '2026-01-01T00:00:00+00:00')
    return mirror


def test_import_reads_tags_headings_and_nested_bullets(
    service: MemoryService, mirror: Mirror,
) -> None:
    report: ImportReport = MirrorImporter(service.store).run(mirror.root)
    assert report.created == ['robin']
    memory: Memory = service.get_memory('R. Hansen')
    assert memory.description == 'Robin: a friend in Oslo'
    assert memory.topics == ['people']
    assert [(fact.text, fact.basis) for fact in memory.facts] == [
        ('Lives in Oslo', FactBasis.STATED),
        ('Likes winter', FactBasis.INFERRED),
        ('Meets on Fridays:\n- at the cafe', FactBasis.STATED),
        ('Travel: Went to Rome', FactBasis.STATED),
        ('2026-01-02: moved house', FactBasis.INFERRED),
    ]


def test_quoting_the_frontmatter_changes_nothing(
    service: MemoryService, mirror: Mirror,
) -> None:
    importer: MirrorImporter = MirrorImporter(service.store)
    importer.run(mirror.root)
    before: Memory = service.get_memory('robin')
    quoted: str = ROBIN.replace(
        'description: Robin: a friend in Oslo', 'description: "Robin: a friend in Oslo"',
    ).replace('name: robin', 'name: "robin"')
    mirror.sync('people/robin.md', quoted, '2026-02-01T00:00:00+00:00')
    assert importer.run(mirror.root).unchanged == 1
    assert service.get_memory('robin') == before


def test_each_fact_gets_the_date_its_own_line_appeared(
    service: MemoryService, mirror: Mirror,
) -> None:
    mirror.sync(
        'people/robin.md', ROBIN.replace('Likes winter', 'Likes summer'),
        '2026-03-01T00:00:00+00:00',
    )
    MirrorImporter(service.store).run(mirror.root)
    dates: dict[str, str] = {
        fact.text: f'{fact.updated_at:%Y-%m}' for fact in service.get_memory('robin').facts
    }
    assert dates['Lives in Oslo'] == '2026-01'
    assert dates['Likes summer'] == '2026-03'


def test_importing_again_follows_the_mirror_and_keeps_other_facts(
    service: MemoryService, mirror: Mirror,
) -> None:
    importer: MirrorImporter = MirrorImporter(service.store)
    importer.run(mirror.root)
    assert importer.run(mirror.root).unchanged == 1
    before: Memory = service.get_memory('robin')
    service.add_fact(before.id, FactInput(text='Told in chat', source='chat'))
    service.update_memory(before.id, before.version + 1, topics=['friends'])

    mirror.sync(
        'people/robin.md', ROBIN.replace('Lives in Oslo', 'Lives in Bergen'),
        '2026-04-01T00:00:00+00:00',
    )
    assert importer.run(mirror.root).updated == ['robin']
    after: Memory = service.get_memory('robin')
    texts: list[str] = [fact.text for fact in after.facts]
    assert 'Lives in Bergen' in texts and 'Told in chat' in texts
    assert 'Lives in Oslo' not in texts
    assert after.topics == ['friends']
    assert after.facts[0] == before.facts[1]


def test_a_file_that_left_the_mirror_is_reported_and_not_deleted(
    service: MemoryService, mirror: Mirror,
) -> None:
    importer: MirrorImporter = MirrorImporter(service.store)
    importer.run(mirror.root)
    mirror.sync('topics/tea.md', '---\nname: tea\n---\n- [stated] Green\n', '2026-05-01T00:00:00Z')
    (mirror.root / 'people/robin.md').unlink()
    report: ImportReport = importer.run(mirror.root)
    assert report.missing == ['robin']
    assert service.get_memory('robin').facts
    assert service.get_memory('tea').topics == ['tea']
