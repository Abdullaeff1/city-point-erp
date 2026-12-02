"""Validated portal back redirect (never replays POST)."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.views.decorators.http import require_GET

from apps.core.portal_nav import is_safe_portal_path, normalize_portal_path


@login_required
@require_GET
def portal_back(request):
    """Redirect to a validated internal destination for «Geri».

    Prefer client stack target ``to``; otherwise ``fallback`` from the page.
    """
    host = {request.get_host()}
    for key in ("to", "fallback"):
        raw = (request.GET.get(key) or "").strip()
        if raw and is_safe_portal_path(raw, allowed_hosts=host):
            return HttpResponseRedirect(normalize_portal_path(raw))
    return HttpResponseBadRequest("Invalid back destination")
