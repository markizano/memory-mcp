'''
The settings in `/etc/rememberall/config.yml` and `~/.config/rememberall/config.yml`, validated.

`kizano.getConfig()` returns whatever the files hold, so this module checks the result. The server
refuses to start on a bad value instead of failing on the first request that needs it.
'''
import os
from pathlib import Path

from kizano import Config
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from rememberall.errors import ConfigError

APP_NAME: str = 'rememberall'


class Section(BaseModel):
    # Forbid unknown keys, so a misspelled setting is an error instead of a silent default.
    model_config = ConfigDict(extra='forbid')


class ServerConfig(Section):
    host: str = '0.0.0.0'
    port: int = Field(default=8765, ge=1, le=65535)
    path: str = Field(default='/mcp', pattern=r'^/\S+$')
    # 32 characters keeps out placeholder values. SecretStr keeps the token out of logs.
    token: SecretStr = Field(min_length=32)


class DatabaseConfig(Section):
    path: Path = Path('/var/lib/rememberall/memory.db')


class OllamaConfig(Section):
    url: str = Field(default='http://localhost:11434', pattern=r'^https?://\S+$')
    model: str = 'nomic-embed-text:v1.5'
    timeout_seconds: float = Field(default=30.0, gt=0)
    # nomic-embed-text is trained on these prefixes, and Ollama doesn't add them. Other models
    # expect different ones, so change them together with the model.
    query_prefix: str = 'search_query: '
    document_prefix: str = 'search_document: '


class SearchConfig(Section):
    # A vector search always returns its nearest neighbors, however far away. Results below this
    # cosine similarity are dropped. The right value depends on the embedding model.
    min_similarity: float = Field(default=0.55, ge=0, le=1)
    # create_memory reports an existing memory this similar instead of making a second one.
    duplicate_similarity: float = Field(default=0.85, ge=0, le=1)


class AppConfig(Section):
    server: ServerConfig
    database: DatabaseConfig = DatabaseConfig()
    ollama: OllamaConfig = OllamaConfig()
    search: SearchConfig = SearchConfig()


def load_config() -> AppConfig:
    '''
    Read and validate the settings.
    @throws ConfigError, naming each bad setting but never its value, because the value can be the
    token.
    '''
    # $KIZANO_PROJECT still wins, so one host can hold settings for two instances.
    if 'KIZANO_PROJECT' not in os.environ:
        Config.setAppName(APP_NAME)
    try:
        return AppConfig.model_validate(Config.getConfig())
    except ValidationError as error:
        problems: str = '; '.join(
            f'{".".join(str(part) for part in item["loc"])}: {item["msg"]}'
            for item in error.errors(include_url=False, include_context=False, include_input=False)
        )
        files: str = ' or '.join(Config.getConfigFiles())
        # "from None" drops the original error, whose text quotes the rejected values.
        raise ConfigError(f'Invalid configuration in {files}: {problems}') from None
