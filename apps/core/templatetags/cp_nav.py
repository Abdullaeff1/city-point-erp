"""Template helpers for portal back / from links."""

from __future__ import annotations

from django import template

from apps.core.portal_nav import append_from_param

register = template.Library()


@register.filter(name="with_from")
def with_from(url: str, request) -> str:
    """Append the current page as ``from`` onto an internal URL."""
    if not url or request is None:
        return url
    try:
        origin = request.get_full_path()
    except Exception:
        return url
    return append_from_param(url, origin)


@register.simple_tag(takes_context=True)
def nav_from(context, url: str) -> str:
    request = context.get("request")
    return with_from(url, request)
