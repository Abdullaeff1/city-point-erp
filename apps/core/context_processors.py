"""Template context for portal chrome."""

from __future__ import annotations

from urllib.parse import quote

from django.urls import reverse

from apps.core.portal_nav import resolve_back_target, should_show_portal_back


def portal_nav(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    target = resolve_back_target(request)
    show = should_show_portal_back(request) and bool(target)
    back_href = ""
    if show:
        back_href = f"{reverse('portal_back')}?fallback={quote(target, safe='')}"
    return {
        "portal_show_back": show,
        "portal_back_fallback": target,
        "portal_back_href": back_href,
    }
