"""HTTP language negotiation and owner-panel language switch."""
import re
from contextvars import ContextVar
from html import escape

from fastapi.routing import APIRoute
from starlette.responses import RedirectResponse

from panel_i18n import LANGUAGES, language

COOKIE = "x_crm_ai_lang"
_page = ContextVar("panel_return_page", default="/settings/openai/")


def preferred_language(cookie, accept):
    if cookie in LANGUAGES:
        return cookie
    best, best_quality = "ru", 0
    for entry in accept.lower().split(","):
        tag, _, weight = entry.strip().partition(";")
        code = tag.strip().split("-")[0]
        if code not in LANGUAGES:
            continue
        if weight and not re.fullmatch(r"\s*q=(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)\s*", weight):
            continue
        quality = float(weight.split("=")[1]) if weight else 1
        if quality > best_quality:
            best, best_quality = code, quality
    return best


def picker(label):
    path = _page.get()
    links = []
    for code, name in LANGUAGES.items():
        current = ' aria-current="true"' if code == language.get() else ""
        url = path + ("&" if "?" in path else "?") + "lang=" + code
        links.append(f'<a href="{escape(url, quote=True)}" lang="{code}" hreflang="{code}"{current}>{name}</a>')
    return f'<div class="language-picker" role="group" aria-label="{label}">' + "".join(links) + "</div>"


class PanelRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def localized(request):
            selection = request.query_params.get("lang") if request.method == "GET" else None
            code = selection if selection in LANGUAGES else preferred_language(
                request.cookies.get(COOKIE), request.headers.get("accept-language", ""))
            # Only validated owner pages can persist a preference. Never redirect to a supplied URL.
            # Caddy mounts the public settings pages under /ext inside Hindsight.
            path = request.url.path.removeprefix("/ext") if request.method == "GET" else "/settings/openai/"
            if path == "/settings/openai/backup/restore" and request.query_params.get("cloud") == "true":
                path += "?cloud=true"
            token, page = language.set(code), _page.set(path)
            try:
                response = await handler(request)
                if selection in LANGUAGES and (response.media_type == "text/html" and response.status_code == 200
                                               or response.status_code == 303):
                    target = response.headers.get("location", path)
                    response = RedirectResponse(target, status_code=303, headers={"Cache-Control": "private, no-store"})
                    response.set_cookie(COOKIE, code, max_age=365 * 86400, path="/", secure=True,
                                        httponly=True, samesite="lax")
                response.headers["Content-Language"] = code
                response.headers.add_vary_header("Cookie, Accept-Language")
                return response
            finally:
                _page.reset(page)
                language.reset(token)

        return localized
