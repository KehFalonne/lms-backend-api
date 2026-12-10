import types
from contextlib import contextmanager
from contextvars import ContextVar

_audit_actor = ContextVar("audit_actor", default=None)
_audit_request = ContextVar("audit_request", default=None)


def set_audit_context(*, actor=None, request=None):
    return _audit_actor.set(actor), _audit_request.set(request)


def set_audit_actor(actor):
    return _audit_actor.set(actor)


def reset_audit_context(tokens):
    actor_token, request_token = tokens
    _audit_actor.reset(actor_token)
    _audit_request.reset(request_token)


def reset_audit_actor(token):
    _audit_actor.reset(token)


def get_audit_actor():
    return _audit_actor.get()


def get_audit_request():
    return _audit_request.get()


def capture_audit_context() -> dict:
    """Serialize the current audit context (actor id, request id) so Celery
    can carry it into workers. Mirrors the actor resolution in
    AuditService.record: explicit actor, then request.user /
    request._force_auth_user."""
    actor = get_audit_actor()
    request = get_audit_request()
    if actor is None and request is not None:
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            actor = user
        else:
            force_user = getattr(request, "_force_auth_user", None)
            if force_user is not None and getattr(force_user, "is_authenticated", False):
                actor = force_user

    data = {}
    if actor is not None and getattr(actor, "pk", None) is not None:
        data["actor_id"] = str(actor.pk)
    request_id = getattr(request, "id", None) if request is not None else None
    if request_id:
        data["request_id"] = str(request_id)
    return data


@contextmanager
def apply_audit_context(serialized: dict):
    """Restore a captured audit context on the worker side of Celery."""
    actor = None
    actor_id = serialized.get("actor_id")
    if actor_id:
        from django.contrib.auth import get_user_model

        actor = get_user_model().objects.filter(pk=actor_id).first()

    request = None
    request_id = serialized.get("request_id")
    if request_id:
        # Stand-in for the HTTP request: carries the request id for
        # correlation and an empty META so ip/user-agent resolution no-ops.
        request = types.SimpleNamespace(id=request_id, META={})

    tokens = set_audit_context(actor=actor, request=request)
    try:
        yield
    finally:
        reset_audit_context(tokens)
