'''
Load the Markdown mirror of Claude's built-in memory (github.com/markizano/claude-memory).

Running it again brings the database up to date with the mirror: new lines become facts, and facts
whose line is gone are removed. Facts from any other source stay.
'''
import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from rememberall.errors import InvalidRequestError
from rememberall.store import MemoryStore
from rememberall.types import DatedFact, Fact, FactBasis, FactInput, JsonObject, Memory

log: logging.Logger = logging.getLogger(__name__)

MANIFEST: str = '.sync/manifest.json'
SOURCE_PREFIX: str = 'claude-memory:'

# A tagged bullet such as "- [stated] ...". The mirror also holds untagged bullets that Claude
# Code's background writer adds.
BULLET: re.Pattern[str] = re.compile(r'^(?P<indent>\s*)- (?:\[(?P<tag>\w+)\] )?(?P<text>.+)$')

# Headings that say nothing about the facts below them. Any other heading becomes a prefix.
PLAIN_HEADINGS: frozenset[str] = frozenset({'history', 'later notes'})


@dataclass
class MirrorLine:
    '''One bullet of a memory file, with its nested bullets folded in.'''
    number: int
    text: str
    basis: FactBasis


@dataclass
class MirrorFile:
    path: str
    name: str
    description: str
    aliases: list[str]
    topics: list[str]
    lines: list[MirrorLine]


@dataclass
class ImportReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    # Imported earlier, but no longer in the mirror. The importer never deletes a whole memory.
    missing: list[str] = field(default_factory=list)


def parse_header(path: str, text: str) -> JsonObject:
    '''
    Read the frontmatter. Older commits of the mirror hold unquoted descriptions, and YAML rejects
    those that contain ": ", so fall back to reading each line on its own.
    '''
    try:
        header: object = yaml.safe_load(text)
        if isinstance(header, dict):
            return header
    except yaml.YAMLError:
        pass
    values: JsonObject = {}
    for line in text.splitlines():
        key, _, value = line.partition(':')
        values[key.strip()] = value.strip()
    try:
        values['aliases'] = yaml.safe_load(values.get('aliases', ''))
    except yaml.YAMLError:
        values['aliases'] = None
    if not isinstance(values['aliases'], list):
        log.warning('%s: ignored aliases that are not a list', path)
        values['aliases'] = []
    return values


def parse_file(path: str, content: str) -> MirrorFile:
    parts: list[str] = content.split('---\n', 2)
    if len(parts) != 3 or parts[0]:
        raise InvalidRequestError(f'{path} has no frontmatter.')

    header: JsonObject = parse_header(path, parts[1])
    name: str = str(header.get('name') or Path(path).stem)
    aliases: list[str] = [str(alias) for alias in header.get('aliases') or []]

    lines: list[MirrorLine] = []
    heading: str = ''
    first_line: int = parts[1].count('\n') + 3
    for number, line in enumerate(parts[2].splitlines(), start=first_line):
        if line.startswith('#'):
            heading = line.lstrip('# ').strip()
            continue
        match: re.Match[str] | None = BULLET.match(line)
        if match is None:
            # A wrapped line belongs to the bullet above it.
            if line.strip() and lines:
                lines[-1].text += f' {line.strip()}'
            continue
        if match['indent'] and lines:
            # A nested bullet makes no sense without its parent.
            lines[-1].text += f'\n- {match["text"]}'
            continue
        prefix: str = '' if heading.casefold() in {'', *PLAIN_HEADINGS} else f'{heading}: '
        lines.append(MirrorLine(
            number=number,
            text=prefix + match['text'].strip(),
            # Only a "[stated]" tag says that the person said it.
            basis=FactBasis.STATED if match['tag'] == 'stated' else FactBasis.INFERRED,
        ))

    # "people/x.md" and "areas/x.md" share their folder as a topic. A file under "topics/" is one.
    folder: str = Path(path).parent.name
    return MirrorFile(
        path=path, name=name, description=str(header.get('description') or name),
        aliases=aliases,
        topics=[folder if folder and folder != 'topics' else name], lines=lines,
    )


class MirrorDates:
    '''
    When each line of the mirror was first recorded.

    The manifest holds one date per file. Git shows which sync added a line, so the file's date in
    that sync's manifest is the closest date for the line itself.
    '''

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.manifests: dict[str, JsonObject] = {}
        self.now: datetime = datetime.now(UTC)
        self.has_git: bool = self._git('rev-parse', '--git-dir') is not None
        if not self.has_git:
            log.warning('%s is not a readable Git clone, so facts get their file\'s date', root)
        elif self._git('rev-parse', '--is-shallow-repository') == 'true\n':
            log.warning(
                '%s is a shallow clone, so old facts look newer than they are. '
                'Run "git fetch --unshallow" there first.', root,
            )

    def for_file(self, path: str) -> dict[int, datetime]:
        blame: str | None = self._git('blame', '--line-porcelain', '--', path)
        if blame is None:
            return {}
        dates: dict[int, datetime] = {}
        # Each line of the file starts with "<commit> <old line> <new line>".
        for commit, number in re.findall(r'^([0-9a-f]{40}) \d+ (\d+)', blame, re.MULTILINE):
            dates[int(number)] = self.in_commit(commit, path)
        return dates

    def in_commit(self, commit: str, path: str) -> datetime:
        '''The date of a file as of a commit. An empty commit means the working tree.'''
        if commit not in self.manifests:
            text: str | None
            # Git reports a line that isn't committed yet as commit 000...
            if commit.strip('0'):
                text = self._git('show', f'{commit}:{MANIFEST}')
            else:
                manifest: Path = self.root / MANIFEST
                text = manifest.read_text(encoding='utf-8') if manifest.is_file() else None
            self.manifests[commit] = json.loads(text) if text else {}
        updated: str | None = self.manifests[commit].get(path, {}).get('updated')
        return datetime.fromisoformat(updated) if updated else self.now

    def _git(self, *arguments: str) -> str | None:
        try:
            return subprocess.run(
                # Git refuses a repository that another user owns, which is normal for a directory
                # mounted into a container. This trusts only the given one.
                ['git', '-c', f'safe.directory={self.root}', '-C', str(self.root), *arguments],
                capture_output=True, check=True, encoding='utf-8',
            ).stdout
        except (OSError, subprocess.CalledProcessError):
            return None


class MirrorImporter:

    def __init__(self, store: MemoryStore) -> None:
        self.store: MemoryStore = store

    def run(self, root: Path) -> ImportReport:
        root = root.resolve()
        # README.md documents the mirror and isn't a memory.
        paths: list[str] = sorted(
            str(path.relative_to(root)) for path in root.rglob('*.md') if path.name != 'README.md'
        )
        if not paths:
            raise InvalidRequestError(f'{root} holds no memory files.')
        dates: MirrorDates = MirrorDates(root)
        report: ImportReport = ImportReport()
        for path in paths:
            file: MirrorFile = parse_file(path, (root / path).read_text(encoding='utf-8'))
            self._import_file(file, dates, report)
        report.missing = self._missing(set(paths))
        for name in report.missing:
            log.warning('%s is no longer in the mirror. Use forget to delete it.', name)
        log.info(
            'Import done: %d created, %d updated, %d unchanged',
            len(report.created), len(report.updated), report.unchanged,
        )
        return report

    def _import_file(self, file: MirrorFile, dates: MirrorDates, report: ImportReport) -> None:
        source: str = SOURCE_PREFIX + file.path
        found: list[str] = self.store.find_memory_ids(file.name)
        memory: Memory | None = (
            self.store.get_memory(found[0], include_expired=True) if found else None
        )
        # Another memory can have this name as an alias. That doesn't make it the same memory.
        if memory is not None and memory.name.casefold() != file.name.casefold():
            memory = None

        # Keyed by text, so a line that appears twice becomes one fact.
        wanted: dict[str, MirrorLine] = {}
        for line in file.lines:
            wanted.setdefault(line.text.casefold(), line)
        known: set[str] = {fact.text.casefold() for fact in memory.facts} if memory else set()
        line_dates: dict[int, datetime] = dates.for_file(file.path)
        new: list[DatedFact] = [
            DatedFact(
                FactInput(text=line.text, source=source, basis=line.basis),
                line_dates.get(line.number) or dates.in_commit('', file.path),
            )
            for text, line in wanted.items() if text not in known
        ]

        if memory is None:
            self.store.create_memory(
                file.name, file.description, file.aliases, file.topics, list(new),
            )
            report.created.append(file.name)
            return

        gone: list[Fact] = [
            fact for fact in memory.facts
            if fact.source == source and fact.text.casefold() not in wanted
        ]
        version: int = memory.version
        for fact in gone:
            version = self.store.remove_fact(fact.id, version).version
        if new:
            version = self.store.add_facts(memory.id, list(new)).version
        # Topics stay as they are, because they're likely to be retagged after the first import.
        version = self.store.update_memory(
            memory.id, version, description=file.description,
            aliases=[*memory.aliases, *file.aliases],
        ).version
        if version == memory.version:
            report.unchanged += 1
        else:
            report.updated.append(file.name)

    def _missing(self, paths: set[str]) -> list[str]:
        '''Names of the memories whose facts all came from files that are gone.'''
        names: set[str] = set()
        for topic in self.store.list_topics():
            for summary in topic.memories:
                facts: list[Fact] = self.store.get_memory(summary.id, include_expired=True).facts
                if facts and all(
                    fact.source.startswith(SOURCE_PREFIX)
                    and fact.source.removeprefix(SOURCE_PREFIX) not in paths
                    for fact in facts
                ):
                    names.add(summary.name)
        return sorted(names)
