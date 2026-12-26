"""Multiplay part. Owned by the Multiplay build; see docs/parts.md."""

from ..util import resource_path


def register(app):
    app.server.static("multiplay", resource_path("player", "web"))
