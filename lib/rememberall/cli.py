'''The `rememberall` command.'''
import argparse
import logging
import os
import sys
from pathlib import Path

import kizano

from rememberall.config import AppConfig, load_config
from rememberall.errors import EmbeddingError, RememberAllError
from rememberall.importer import ImportReport, MirrorImporter
from rememberall.server import run_server
from rememberall.service import MemoryService
from rememberall.types import SearchResult


def build_parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog='rememberall', description='Store, date, and search an assistant\'s memory over MCP.',
    )
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('serve', help='run the MCP server')
    importer: argparse.ArgumentParser = commands.add_parser(
        'import', help='load or refresh memories from a clone of the claude-memory mirror',
    )
    importer.add_argument('directory', type=Path)
    search: argparse.ArgumentParser = commands.add_parser(
        'search', help='run a search and show the similarity of each result',
    )
    search.add_argument('query')
    search.add_argument('--topic', action='append', default=[], help='repeat for more topics')
    search.add_argument('--limit', type=int, default=10)
    commands.add_parser('reindex', help='embed facts whose vector is missing or out of date')
    commands.add_parser('misses', help='list the searches that found nothing')
    return parser


def setup_logging() -> logging.Logger:
    # Without a syslog socket, kizano falls back to UDP on localhost. Nothing listens there in a
    # container, so log only to stderr and let Docker collect it.
    return kizano.getLogger('rememberall', use_syslog=os.path.exists('/dev/log'))


def run_import(service: MemoryService, directory: Path) -> None:
    report: ImportReport = MirrorImporter(service.store).run(directory)
    print(
        f'created {len(report.created)}, updated {len(report.updated)}, '
        f'unchanged {report.unchanged}, missing from the mirror {len(report.missing)}'
    )
    for name in report.missing:
        print(f'  missing: {name}')
    # Embed now, so the first search doesn't have to wait for every fact.
    print(f'embedded {service.engine.refresh()} facts')


def run_search(service: MemoryService, query: str, topics: list[str], limit: int) -> None:
    result: SearchResult = service.search(query, topics, limit=limit)
    print(f'mode: {result.mode}')
    if result.notice:
        print(f'notice: {result.notice}')
    for hit in result.facts:
        similarity: str = 'N/A' if hit.similarity is None else f'{hit.similarity:.3f}'
        print(f'{similarity:>5}  {hit.updated_at:%Y-%m-%d}  {hit.memory_name}: {hit.text}')


def main() -> int:
    args: argparse.Namespace = build_parser().parse_args()
    log: logging.Logger = setup_logging()
    try:
        config: AppConfig = load_config()
        service: MemoryService = MemoryService.from_config(config)
        match args.command:
            case 'serve':
                run_server(service, config)
            case 'import':
                run_import(service, args.directory)
            case 'search':
                run_search(service, args.query, args.topic, args.limit)
            case 'reindex':
                print(f'embedded {service.engine.refresh()} facts')
            case 'misses':
                for miss in service.list_misses():
                    print(f'{miss.searched_at:%Y-%m-%d %H:%M}  {miss.mode}  {miss.query}')
    except EmbeddingError as error:
        log.error('%s Stored memories are safe. Run "rememberall reindex" to try again.', error)
        return 1
    except RememberAllError as error:
        log.error('%s', error)
        return 1
    except Exception:
        log.exception('Unexpected error')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
