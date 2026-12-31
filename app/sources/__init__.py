"""Registry of authorized source adapters. See base.py for the scope rule."""
from .base import AUTHORIZED_KINDS, SourceAdapter, kinds, register, require
from .m3u import M3UFileAdapter, M3UUrlAdapter
from .direct import DirectStreamAdapter

register(M3UFileAdapter())
register(M3UUrlAdapter())
register(DirectStreamAdapter())

__all__ = ["AUTHORIZED_KINDS", "SourceAdapter", "kinds", "register", "require",
           "M3UFileAdapter", "M3UUrlAdapter", "DirectStreamAdapter"]
