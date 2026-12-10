"""Client IP resolution shared by audit + auth.

X-Forwarded-For is client-controlled, so it is only honoured when the
immediate peer (REMOTE_ADDR) is a configured trusted proxy.
"""

from django.conf import settings


def resolve_client_ip(request) -> str | None:
    remote = request.META.get("REMOTE_ADDR")
    trusted = set(getattr(settings, "TRUSTED_PROXY_IPS", ()) or ())
    if remote and remote in trusted:
        forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
        first = forwarded_for.split(",", 1)[0].strip() if forwarded_for else ""
        if first:
            return first
    return remote
