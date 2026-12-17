"""Thin Facebook Graph API client (standard library only, no extra dependencies)."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .config import settings


class FacebookError(Exception):
    pass


def _url(path: str) -> str:
    return f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}/{path.lstrip('/')}"


def graph(path: str, params: dict | None = None, method: str = "GET", timeout: int = 20) -> dict:
    params = {k: v for k, v in (params or {}).items() if v is not None}
    if method == "GET":
        req = urllib.request.Request(_url(path) + "?" + urllib.parse.urlencode(params))
    else:
        req = urllib.request.Request(_url(path), data=urllib.parse.urlencode(params).encode(), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        message = None
        try:
            message = json.loads(e.read().decode("utf-8")).get("error", {}).get("message")
        except Exception:
            pass
        raise FacebookError(message or f"Facebook returned HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise FacebookError(f"Cannot reach Facebook: {e.reason}") from None
    except (TimeoutError, json.JSONDecodeError) as e:
        raise FacebookError(f"Bad response from Facebook: {e}") from None


# ---- OAuth ("Connect with Facebook") ---------------------------------------------------------

def login_url(state: str) -> str:
    query = urllib.parse.urlencode({
        "client_id": settings.META_APP_ID,
        "redirect_uri": settings.META_REDIRECT_URI,
        "state": state,
        "scope": settings.META_SCOPES,
        "response_type": "code",
    })
    return f"https://www.facebook.com/{settings.META_GRAPH_API_VERSION}/dialog/oauth?{query}"


def exchange_code(code: str) -> str:
    data = graph("oauth/access_token", {
        "client_id": settings.META_APP_ID,
        "client_secret": settings.META_APP_SECRET,
        "redirect_uri": settings.META_REDIRECT_URI,
        "code": code,
    })
    if "access_token" not in data:
        raise FacebookError("Facebook did not return an access token")
    return data["access_token"]


def long_lived_token(short_token: str) -> str:
    try:
        data = graph("oauth/access_token", {
            "grant_type": "fb_exchange_token",
            "client_id": settings.META_APP_ID,
            "client_secret": settings.META_APP_SECRET,
            "fb_exchange_token": short_token,
        })
        return data.get("access_token") or short_token
    except FacebookError:
        return short_token


def me(token: str) -> dict:
    return graph("me", {"fields": "id,name", "access_token": token})


def my_pages(token: str) -> list[dict]:
    """Pages the user manages. Each item carries its own Page access token."""
    data = graph("me/accounts", {"fields": "id,name,access_token", "limit": 100, "access_token": token})
    return data.get("data", [])


# ---- Live videos & comments ------------------------------------------------------------------

def live_videos(page_id: str, token: str) -> list[dict]:
    data = graph(f"{page_id}/live_videos", {
        "fields": "id,title,status,permalink_url,creation_time",
        "limit": 10,
        "access_token": token,
    })
    return data.get("data", [])


def video_comments(video_id: str, token: str, pages: int = 3) -> list[dict]:
    """Latest comments of a (live) video, oldest first."""
    data = graph(f"{video_id}/comments", {
        "fields": "id,message,from{id,name},created_time",
        "order": "reverse_chronological",
        "live_filter": "no_filter",
        "limit": 100,
        "access_token": token,
    })
    items = list(data.get("data", []))
    nxt = data.get("paging", {}).get("next")
    while nxt and pages > 1:
        pages -= 1
        try:
            with urllib.request.urlopen(nxt, timeout=20) as resp:
                more = json.loads(resp.read().decode("utf-8"))
        except Exception:
            break
        items.extend(more.get("data", []))
        nxt = more.get("paging", {}).get("next")
    items.reverse()
    return items


def private_reply(comment_id: str, token: str, text: str) -> dict:
    return graph(f"{comment_id}/private_replies", {"message": text, "access_token": token}, method="POST")


def extract_video_id(value: str) -> str | None:
    """Accepts a plain ID, PAGEID_VIDEOID, or a facebook.com video URL."""
    value = (value or "").strip()
    for pattern in (r"/videos/(\d+)", r"[?&]v=(\d+)", r"^\d+_(\d+)$", r"^(\d{5,})$"):
        m = re.search(pattern, value)
        if m:
            return m.group(1)
    return None


def check_app(app_id: str, app_secret: str) -> dict:
    """Ask Facebook who this App ID / Secret pair belongs to. Raises FacebookError if it is wrong."""
    data = graph(app_id, {"fields": "id,name", "access_token": f"{app_id}|{app_secret}"})
    if str(data.get("id")) != str(app_id):
        raise FacebookError("Facebook answered for a different app.")
    return data


def debug_token(token: str) -> dict:
    """Which permissions does this token really have? (uses the app's own id|secret)"""
    data = graph("debug_token", {"input_token": token,
                                 "access_token": f"{settings.META_APP_ID}|{settings.META_APP_SECRET}"})
    return data.get("data", {})


def comment_author(comment_id: str, token: str) -> dict:
    """Second chance to learn who wrote a comment. Returns {} if Facebook does not tell."""
    try:
        return graph(comment_id, {"fields": "from{id,name}", "access_token": token}).get("from") or {}
    except FacebookError:
        return {}


def page_picture(page_id: str, token: str) -> tuple[bytes, str]:
    """Profile picture of a Page. Fetched on the server so the access token never reaches the browser."""
    qs = urllib.parse.urlencode({"type": "square", "width": 100, "height": 100, "access_token": token})
    req = urllib.request.Request(_url(f"{page_id}/picture") + "?" + qs)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # follows the redirect to Facebook's CDN
            return resp.read(), resp.headers.get_content_type() or "image/jpeg"
    except (urllib.error.URLError, TimeoutError) as e:
        raise FacebookError(f"Cannot load the Page picture: {e}") from None
