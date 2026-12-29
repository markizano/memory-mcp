'''
Errors that a caller can act on. The MCP server passes their messages to the client, so a message
says what to do next and never holds a credential.
'''


class RememberAllError(Exception):
    '''Base class for every error this package raises on purpose.'''


class ConfigError(RememberAllError):
    '''The configuration is missing a value or holds an invalid one.'''


class NotFoundError(RememberAllError):
    '''No memory or fact has the given ID.'''


class ConflictError(RememberAllError):
    '''The write collides with a newer version, a taken name, or an existing fact.'''


class InvalidRequestError(RememberAllError):
    '''The arguments are well formed but don't make sense together.'''


class EmbeddingError(RememberAllError):
    '''Ollama is unreachable or returned something other than embeddings.'''
