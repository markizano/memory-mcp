import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from kizano import Config

from rememberall import AppConfig, ConfigError, load_config
from tests.conftest import TOKEN

EXAMPLE: Path = Path(__file__).resolve().parent.parent / 'config.example.yml'


@pytest.fixture
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    file: Path = tmp_path / 'config.yml'
    monkeypatch.setattr(Config, 'getConfigFiles', staticmethod(lambda: [str(file)]))
    Config.clearCache()
    yield file
    Config.clearCache()


def test_a_token_is_all_that_is_required(config_file: Path) -> None:
    config_file.write_text(f'server:\n  token: {TOKEN}\n')
    config: AppConfig = load_config()
    assert config.ollama.model == 'nomic-embed-text:v1.5'
    assert TOKEN not in repr(config)


def test_the_example_config_is_valid_once_the_token_is_set(config_file: Path) -> None:
    content: str = EXAMPLE.read_text()
    config_file.write_text(content)
    # The placeholder must not work as a token.
    with pytest.raises(ConfigError, match='server.token'):
        load_config()
    Config.clearCache()
    config_file.write_text(content.replace('CHANGE-ME', TOKEN))
    load_config()


@pytest.mark.parametrize(('content', 'problem'), [
    ('', 'server'),
    ('server:\n  token: short-secret\n', 'server.token'),
    (f'server:\n  token: {TOKEN}\n  prot: 80\n', 'server.prot'),
    (f'server:\n  token: {TOKEN}\nsearch:\n  min_similarity: 7\n', 'search.min_similarity'),
])
def test_the_command_stops_on_a_bad_config_without_showing_values(
    content: str, problem: str, tmp_path: Path,
) -> None:
    folder: Path = tmp_path / '.config/rememberall'
    folder.mkdir(parents=True)
    (folder / 'config.yml').write_text(content)
    # A real process, because loggers take hold of stderr at import, before pytest can capture it.
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, '-m', 'rememberall.cli', 'serve'],
        env={**os.environ, 'HOME': str(tmp_path)}, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert problem in result.stderr
    assert 'short-secret' not in result.stderr and TOKEN not in result.stderr
