"""urlopen stand-ins for testing scripts that use technitium_api."""

import json
from io import BytesIO


class FakeReply(BytesIO):
    """A urlopen reply holding a JSON document."""

    def __init__(self, document):
        super().__init__(json.dumps(document).encode("utf-8"))


class TextReply(BytesIO):
    """A urlopen reply holding plain text, as a download returns."""

    def __init__(self, text):
        super().__init__(text.encode("utf-8"))
