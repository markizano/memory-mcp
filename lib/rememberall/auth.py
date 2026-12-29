'''
Check the bearer token that every MCP request must carry.

There is one token, and whoever holds it can read and change every memory. Per-client access
control is out of scope for this prototype.
'''
import hmac

from fastmcp.server.auth import AccessToken, TokenVerifier
from pydantic import SecretStr


class BearerTokenVerifier(TokenVerifier):

    def __init__(self, token: SecretStr) -> None:
        super().__init__()
        self._token: bytes = token.get_secret_value().encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        # compare_digest takes the same time wherever the first difference is, so response times
        # don't reveal how much of a guess was right.
        if not hmac.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id='shared-token', scopes=[])
