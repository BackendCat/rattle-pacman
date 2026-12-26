"""Offline placement for callers that have already verified signatures."""
import hashlib
import json

from .common import Refusal, Result, payload, require
from .journal import publish, resume
from .validate import EmptyInstall
from .plan import prepare
from .root import locked

__all__ = ["apply", "recover", "recover_empty", "Refusal", "Result"]


def recover(root):
    """Finish a published plan. Return None for idle or discarded preparation."""
    with locked(root) as tree:
        return resume(tree)


def _identity(archives, options):
    identity = [[d for _, d in archives], *map(sorted, options)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def recover_empty(root, archives, *, dependencies=()):
    """Recheck an interrupted empty install against reauthenticated archives."""
    archives = [(path, digest.lower()) for path, digest in archives]
    options = (set(), set(dependencies), set(), set())
    with locked(root) as tree:
        return resume(tree, _identity(archives, options), EmptyInstall(tree, archives, options))


def apply(root, archives, *, remove=(), dependencies=(), no_upgrade=(), no_extract=(),
          require_empty=False):
    """Place ordered (path, verified SHA-256 hex) pairs in a private offline root."""
    archives = [(path, digest.lower()) for path, digest in archives]
    options = (set(remove), set(dependencies), set(map(payload, no_upgrade)), set(map(payload, no_extract)))
    request = _identity(archives, options)
    with locked(root) as tree:
        if require_empty:
            require(not tree.names(""), "The installation directory must be empty")
        previous = resume(tree, request)
        if previous is not None:
            return previous
        plan = prepare(tree, archives, *options)
        publish(tree, plan, request)
        return resume(tree, request)
