"""A minimal client for the Technitium HTTP API, shared by the scripts.

Technitium reports a failed call as HTTP 200 with a JSON body whose
"status" is not "ok", so every reply is checked for that, not just for
an HTTP error.
"""

import json
import ssl
from urllib.parse import urlencode
from urllib.request import urlopen

DEFAULT_API_URL = "https://localhost:53443"
TIMEOUT_SECONDS = 120


class ApiError(Exception):
    """A Technitium API call failed or returned an error status."""


def check(path, document):
    """Return the response object of an API reply, or raise ApiError."""
    if not isinstance(document, dict) or document.get("status") != "ok":
        message = None
        if isinstance(document, dict):
            message = document.get("errorMessage") or document.get("status")
        raise ApiError(f"{path}: {message or 'not an API reply'}")
    return document.get("response") or {}


class Api:
    """A minimal client for the Technitium HTTP API."""

    def __init__(self, url, token, opener=urlopen):
        self.url = url.rstrip("/")
        self.token = token
        self.opener = opener
        # The node's own API on localhost uses a self-signed certificate.
        self.context = ssl.create_default_context()
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE

    def post(self, path, params):
        """POST params to an API path; return the reply body as text."""
        body = urlencode(params).encode("utf-8")
        address = f"{self.url}/api/{path}?{urlencode({'token': self.token})}"
        try:
            with self.opener(
                address,
                data=body,
                timeout=TIMEOUT_SECONDS,
                context=self.context,
            ) as reply:
                return reply.read().decode("utf-8")
        except (OSError, ValueError) as error:
            raise ApiError(f"{path}: {error}") from error

    def call(self, path, **params):
        """POST params to an API path; return the response object."""
        text = self.post(path, params)
        try:
            document = json.loads(text)
        except ValueError as error:
            raise ApiError(f"{path}: {error}") from error
        return check(path, document)

    def text(self, path, **params):
        """POST params to a download path; return its plain text.

        A download such as blocked/export answers with plain text, but a
        failure still comes back as a JSON error document, which raises
        ApiError instead of being returned as text.
        """
        text = self.post(path, params)
        if text.lstrip().startswith("{"):
            try:
                document = json.loads(text)
            except ValueError:
                return text
            check(path, document)
        return text
