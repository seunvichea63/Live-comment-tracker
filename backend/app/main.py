import csv
import io
import logging
import re
import secrets
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from . import facebook as fb
from . import models
from .classifier import DEFAULT_KEYWORDS, classify, match_product, parse_keywords, should_auto_reply
from .config import settings
from .database import Base, SessionLocal, engine, ensure_columns, get_db
from .exporter import build_orders_xlsx
from .facebook import FacebookError

log = logging.getLogger("livetrack")

DEFAULT_REPLY = "សួស្តី {name}! អរគុណសម្រាប់ការកុម្ម៉ង់ ({qty}) ។ យើងនឹងទាក់ទងអ្នកក្នុងពេលឆាប់ៗនេះ។"
ANON = "Facebook user"
ORDER_STATUSES = {"pending", "confirmed", "shipped", "cancelled"}

_sync_lock = threading.Lock()
_oauth_states: dict[str, float] = {}


# ---------------------------------------------------------------------------------------------
# App settings helpers
# ---------------------------------------------------------------------------------------------

def get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.get(models.AppSetting, key)
    return row.value if row else default


def set_setting(db: Session, key: str, value: str):
    row = db.get(models.AppSetting, key)
    if row:
        row.value = value
    else:
        db.add(models.AppSetting(key=key, value=value))


def load_keywords(db: Session) -> list[str]:
    raw = get_setting(db, "order_keywords", "")
    return parse_keywords(raw) or DEFAULT_KEYWORDS


# ---------------------------------------------------------------------------------------------
# Core logic: ingest a comment, create customer / order, optional auto reply
# ---------------------------------------------------------------------------------------------

def get_or_create_customer(db: Session, fb_user_id: str | None, name: str | None) -> models.Customer:
    cust = None
    if fb_user_id:
        cust = db.query(models.Customer).filter(models.Customer.facebook_user_id == fb_user_id).first()
    elif not name:  # author unknown: share one anonymous customer instead of one row per comment
        cust = (db.query(models.Customer).filter(models.Customer.facebook_user_id.is_(None),
                                                 models.Customer.display_name == ANON)
                .order_by(models.Customer.id).first())
    if not cust:
        cust = models.Customer(facebook_user_id=fb_user_id, display_name=name or ANON)
        db.add(cust)
        db.flush()
    elif name and cust.display_name != name:
        cust.display_name = name
    return cust


def page_for_session(db: Session, session_id: int | None) -> models.FacebookPage | None:
    if not session_id:
        return None
    sess = db.get(models.LiveSession, session_id)
    return db.get(models.FacebookPage, sess.page_id) if sess else None


def deliver_message(db: Session, comment: models.Comment, customer: models.Customer | None,
                    text: str) -> tuple[models.Message, str | None]:
    """Record a Messenger private reply and try to send it through Facebook."""
    msg = models.Message(customer_id=customer.id if customer else None, comment_id=comment.id,
                         channel="messenger", message_text=text, status="queued")
    db.add(msg)
    error = None
    page = page_for_session(db, comment.live_session_id)
    if comment.external_comment_id and page and page.access_token:
        try:
            fb.private_reply(comment.external_comment_id, page.access_token, text)
            msg.status = "sent"
        except FacebookError as e:
            msg.status = "failed"
            error = str(e)
    elif comment.external_comment_id:
        msg.status = "failed"
        error = "Facebook Page is not connected."
    # Test comments (no external id) stay "queued" – nothing to reply to on Facebook.
    db.flush()
    return msg, error


def render_reply(template: str, name: str, qty: int, product: str | None) -> str:
    return (template.replace("{name}", name or "").replace("{qty}", str(qty))
            .replace("{product}", product or ""))


def ingest_comment(db: Session, *, message: str, session_id: int | None, fb_user_id: str | None,
                   name: str | None, external_id: str | None, created_at: datetime | None) -> models.Comment:
    customer = get_or_create_customer(db, fb_user_id, name)
    ctype, qty = classify(message, load_keywords(db), get_setting(db, "auto_detect", "1") == "1")
    comment = models.Comment(live_session_id=session_id, customer_id=customer.id,
                             external_comment_id=external_id, message=message, comment_type=ctype)
    if created_at:
        comment.created_at = created_at
    db.add(comment)
    db.flush()
    if ctype == "order":
        product = match_product(message, db.query(models.Product).filter(models.Product.is_active == True).all())  # noqa: E712
        order = models.Order(customer_id=customer.id, product_id=product.id if product else None,
                             comment_id=comment.id, quantity=qty, status="pending")
        db.add(order)
        if get_setting(db, "auto_reply", "0") == "1" and should_auto_reply(message, ctype):  # orders only, never questions
            template = get_setting(db, "reply_template", DEFAULT_REPLY)
            deliver_message(db, comment, customer,
                            render_reply(template, customer.display_name, qty, product.name if product else None))
    return comment


def parse_fb_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def sync_session(db: Session, sess: models.LiveSession) -> int:
    page = db.get(models.FacebookPage, sess.page_id)
    if not page or not page.access_token:
        raise FacebookError("Facebook Page is not connected. Reconnect and try again.")
    new = 0
    items = fb.video_comments(sess.video_id, page.access_token)
    ids = [i["id"] for i in items if i.get("id")]
    existing = {c.external_comment_id: c for c in db.query(models.Comment).filter(models.Comment.external_comment_id.in_(ids)).all()} if ids else {}
    for item in items:
        ext = item.get("id")
        if not ext:
            continue
        sender = item.get("from") or {}
        old = existing.get(ext)
        if old is not None:
            # Already stored: if Facebook now tells us who wrote it, replace the anonymous customer.
            if sender.get("name"):
                cur = db.get(models.Customer, old.customer_id) if old.customer_id else None
                if cur is None or cur.display_name != sender["name"]:
                    cust = get_or_create_customer(db, sender.get("id"), sender["name"])
                    old.customer_id = cust.id
                    for order in db.query(models.Order).filter(models.Order.comment_id == old.id).all():
                        order.customer_id = cust.id
            continue
        if not sender.get("name"):
            sender = fb.comment_author(ext, page.access_token) or sender
        if not sender.get("name"):
            log.warning("Facebook did not return the author of comment %s (missing from field)", ext)
        ingest_comment(db, message=item.get("message") or "", session_id=sess.id,
                       fb_user_id=sender.get("id"), name=sender.get("name"),
                       external_id=ext, created_at=parse_fb_time(item.get("created_time")))
        new += 1
    db.commit()
    return new


def sync_all() -> tuple[int, list[str]]:
    total, errors = 0, []
    with _sync_lock:
        db = SessionLocal()
        try:
            for sess in db.query(models.LiveSession).filter(models.LiveSession.status == "live").all():
                label = sess.title or f"Video {sess.video_id}"  # read before any rollback
                try:
                    total += sync_session(db, sess)
                except FacebookError as e:
                    db.rollback()
                    errors.append(f"{label}: {e}")
                except Exception as e:  # a bug / database error in one live must not stop the other lives
                    db.rollback()
                    log.exception("Sync failed for live %s", label)
                    errors.append(f"{label}: {e}")
        finally:
            db.close()
    return total, errors


def merge_anonymous_customers():
    db = SessionLocal()
    try:
        anon = (db.query(models.Customer).filter(models.Customer.facebook_user_id.is_(None),
                                                 models.Customer.display_name == ANON)
                .order_by(models.Customer.id).all())
        if len(anon) > 1:
            keep, dupes = anon[0], [c.id for c in anon[1:]]
            for model in (models.Comment, models.Order, models.Message):
                db.query(model).filter(model.customer_id.in_(dupes)).update({model.customer_id: keep.id}, synchronize_session=False)
            db.query(models.Customer).filter(models.Customer.id.in_(dupes)).delete(synchronize_session=False)
            db.commit()
    finally:
        db.close()


def _sync_loop():
    while True:
        time.sleep(settings.SYNC_INTERVAL)
        try:
            sync_all()
        except Exception:  # keep the loop alive (e.g. database restarting)
            log.exception("Background sync failed")


def load_meta_credentials():
    """Meta App ID / Secret saved in the UI win over backend/.env."""
    db = SessionLocal()
    try:
        app_id, secret = get_setting(db, "meta_app_id", "").strip(), get_setting(db, "meta_app_secret", "").strip()
        if app_id and secret:
            settings.META_APP_ID, settings.META_APP_SECRET = app_id, secret
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    ensure_columns()
    try:
        load_meta_credentials()
    except Exception:
        log.exception("Could not load Meta App credentials")
    try:
        merge_anonymous_customers()
    except Exception:
        log.exception("Could not merge anonymous customers")
    threading.Thread(target=_sync_loop, daemon=True, name="comment-sync").start()
    yield


app = FastAPI(title="Live Comment Tracker API", version="0.2.0", lifespan=lifespan)


# ---------------------------------------------------------------------------------------------
# Health & dashboard
# ---------------------------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "Live Comment Tracker"}


@app.get("/api/dashboard/summary")
def dashboard_summary(db: Session = Depends(get_db)):
    count = lambda col: db.query(func.count(col)).scalar() or 0  # noqa: E731
    return {
        "comments": count(models.Comment.id),
        "orders": count(models.Order.id),
        "messages": count(models.Message.id),
        "customers": count(models.Customer.id),
        "products": db.query(func.count(models.Product.id)).filter(models.Product.is_active == True).scalar() or 0,  # noqa: E712
        "pages": db.query(func.count(models.FacebookPage.id)).filter(
            models.FacebookPage.is_active == True, models.FacebookPage.access_token.isnot(None)).scalar() or 0,  # noqa: E712
        "live_sessions": db.query(func.count(models.LiveSession.id)).filter(models.LiveSession.status == "live").scalar() or 0,
    }


@app.get("/api/dashboard/activity")
def dashboard_activity(db: Session = Depends(get_db)):
    today = datetime.now().astimezone().date()
    days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    counts = {d: 0 for d in days}
    since = datetime.now(timezone.utc) - timedelta(days=8)
    for (created,) in db.query(models.Comment.created_at).filter(models.Comment.created_at >= since).all():
        if created:
            d = created.astimezone().date()
            if d in counts:
                counts[d] += 1
    return [{"day": d.strftime("%a"), "date": d.isoformat(), "count": counts[d]} for d in days]


# ---------------------------------------------------------------------------------------------
# Facebook: Connect with Facebook (OAuth)
# ---------------------------------------------------------------------------------------------

def _connected_pages(db: Session):
    return db.query(models.FacebookPage).filter(models.FacebookPage.access_token.isnot(None)).order_by(models.FacebookPage.id).all()


@app.get("/api/facebook/status")
def facebook_status(db: Session = Depends(get_db)):
    pages = _connected_pages(db)
    return {
        "configured": settings.facebook_configured,
        "connected": bool(pages),
        "user_name": get_setting(db, "fb_user_name", ""),
        "redirect_uri": settings.META_REDIRECT_URI,
        "pages": [{"id": p.id, "page_id": p.page_id, "page_name": p.page_name, "is_active": p.is_active} for p in pages],
    }


class MetaAppIn(BaseModel):
    app_id: str
    app_secret: str = ""  # blank = keep the saved secret


def _meta_config(db: Session) -> dict:
    # The secret itself is never sent back to the browser.
    return {"app_id": settings.META_APP_ID, "secret_set": bool(settings.META_APP_SECRET),
            "redirect_uri": settings.META_REDIRECT_URI,
            "source": "settings" if get_setting(db, "meta_app_id", "") else ".env"}


@app.get("/api/facebook/app-config")
def get_app_config(db: Session = Depends(get_db)):
    return _meta_config(db)


@app.put("/api/facebook/app-config")
def save_app_config(body: MetaAppIn, db: Session = Depends(get_db)):
    app_id, new_secret = body.app_id.strip(), body.app_secret.strip()
    if not re.fullmatch(r"\d{6,25}", app_id):
        raise HTTPException(400, "App ID must be numbers only (copy it from developers.facebook.com → your app).")
    if app_id != settings.META_APP_ID and not new_secret:
        raise HTTPException(400, "You changed the App ID, so please enter the App Secret of that app too.")
    secret = new_secret or settings.META_APP_SECRET
    if not secret:
        raise HTTPException(400, "Enter the App Secret.")
    try:
        info = fb.check_app(app_id, secret)  # make sure the pair is real before saving it
    except FacebookError as e:
        raise HTTPException(400, f"Facebook did not accept this App ID / Secret: {e}")
    changed = app_id != settings.META_APP_ID
    had_pages = bool(_connected_pages(db))
    set_setting(db, "meta_app_id", app_id)
    set_setting(db, "meta_app_secret", secret)
    db.commit()
    settings.META_APP_ID, settings.META_APP_SECRET = app_id, secret  # live immediately, no restart
    return {**_meta_config(db), "app_name": info.get("name", ""), "reconnect_required": changed and had_pages}


@app.get("/api/facebook/login")
def facebook_login():
    if not settings.facebook_configured:
        return _back_to_app("error", "Facebook is not configured. Open Settings and enter your Meta App ID and App Secret.")
    now = time.time()
    for k in [k for k, t in _oauth_states.items() if now - t > 600]:
        _oauth_states.pop(k, None)
    state = secrets.token_urlsafe(24)
    _oauth_states[state] = now
    return RedirectResponse(fb.login_url(state))


def _back_to_app(status: str, message: str) -> RedirectResponse:
    return RedirectResponse(f"/?fb={status}&msg={urllib.parse.quote(message)}")


@app.get("/api/facebook/callback")
def facebook_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                      error_description: str | None = None, db: Session = Depends(get_db)):
    if error:
        return _back_to_app("error", error_description or error)
    if not state or _oauth_states.pop(state, None) is None:
        return _back_to_app("error", "Login session expired. Please click Connect with Facebook again.")
    if not code:
        return _back_to_app("error", "Facebook did not return an authorization code.")
    try:
        token = fb.long_lived_token(fb.exchange_code(code))
        profile = fb.me(token)
        pages = fb.my_pages(token)
    except FacebookError as e:
        return _back_to_app("error", str(e))

    set_setting(db, "fb_user_id", profile.get("id", ""))
    set_setting(db, "fb_user_name", profile.get("name", ""))
    for item in pages:
        if not item.get("access_token"):
            continue
        page = db.query(models.FacebookPage).filter(models.FacebookPage.page_id == item["id"]).first()
        if not page:
            page = models.FacebookPage(page_id=item["id"], page_name=item.get("name", item["id"]))
            db.add(page)
        page.page_name = item.get("name", page.page_name)
        page.access_token = item["access_token"]
        page.is_active = True
    db.commit()
    count = len([p for p in pages if p.get("access_token")])
    if not count:
        return _back_to_app("error", f"Connected as {profile.get('name', 'your account')}, but no Pages were found. "
                                     "Choose your Page in the Facebook dialog and make sure you are an admin of it.")
    return _back_to_app("connected", f"Connected {count} Page(s) as {profile.get('name', 'your account')}")


@app.get("/api/facebook/permissions")
def facebook_permissions(db: Session = Depends(get_db)):
    page = next((p for p in _connected_pages(db) if p.is_active), None)
    if not page:
        raise HTTPException(400, "Connect your Facebook Page first.")
    try:
        info = fb.debug_token(page.access_token)
    except FacebookError as e:
        raise HTTPException(502, str(e))
    granted = info.get("scopes", [])
    needed = ["pages_read_engagement", "pages_read_user_content"]
    return {"page": page.page_name, "valid": info.get("is_valid", False), "granted": granted,
            "missing": [n for n in needed if n not in granted]}


@app.post("/api/facebook/disconnect")
def facebook_disconnect(db: Session = Depends(get_db)):
    for page in db.query(models.FacebookPage).all():
        page.access_token = None
        page.is_active = False
    for sess in db.query(models.LiveSession).filter(models.LiveSession.status == "live").all():
        sess.status = "stopped"
    set_setting(db, "fb_user_id", "")
    set_setting(db, "fb_user_name", "")
    db.commit()
    return {"ok": True}


@app.post("/api/pages/{page_id}/toggle")
def toggle_page(page_id: int, db: Session = Depends(get_db)):
    page = db.get(models.FacebookPage, page_id)
    if not page:
        raise HTTPException(404, "Page not found")
    page.is_active = not page.is_active
    db.commit()
    return {"id": page.id, "is_active": page.is_active}


@app.get("/api/pages/{page_id}/picture")
def page_picture(page_id: int, db: Session = Depends(get_db)):
    page = db.get(models.FacebookPage, page_id)
    if not page or not page.access_token:
        raise HTTPException(404, "Page is not connected")
    try:
        data, content_type = fb.page_picture(page.page_id, page.access_token)
    except FacebookError as e:
        raise HTTPException(502, str(e))
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/pages/{page_id}/live-videos")
def page_live_videos(page_id: int, db: Session = Depends(get_db)):
    page = db.get(models.FacebookPage, page_id)
    if not page or not page.access_token:
        raise HTTPException(404, "Page is not connected")
    try:
        return fb.live_videos(page.page_id, page.access_token)
    except FacebookError as e:
        raise HTTPException(502, str(e))


# ---------------------------------------------------------------------------------------------
# Live sessions
# ---------------------------------------------------------------------------------------------

class StartLive(BaseModel):
    page_id: int
    video_id: str
    title: str | None = None


def _session_dict(db: Session, s: models.LiveSession) -> dict:
    page = db.get(models.FacebookPage, s.page_id)
    n = db.query(func.count(models.Comment.id)).filter(models.Comment.live_session_id == s.id).scalar() or 0
    orders = (db.query(func.count(models.Order.id)).join(models.Comment, models.Order.comment_id == models.Comment.id)
              .filter(models.Comment.live_session_id == s.id).scalar() or 0)
    return {"id": s.id, "video_id": s.video_id, "title": s.title, "status": s.status,
            "page_name": page.page_name if page else "", "page_pk": s.page_id, "comments": n, "orders": orders,
            "embed_url": ("https://www.facebook.com/plugins/video.php?" + urllib.parse.urlencode({
                "href": f"https://www.facebook.com/{page.page_id}/videos/{s.video_id}/", "show_text": "false", "autoplay": "true", "mute": "1"}))
            if page else None,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "ended_at": s.ended_at.isoformat() if s.ended_at else None}


@app.get("/api/live/sessions")
def live_sessions(limit: int = Query(10, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(models.LiveSession).order_by(models.LiveSession.id.desc()).limit(limit).all()
    return [_session_dict(db, s) for s in rows]


@app.get("/api/live/debug")
def live_debug(db: Session = Depends(get_db)):
    """Raw Facebook answer for the newest comments of the latest session (no tokens). Helps to see if `from` is returned."""
    sess = db.query(models.LiveSession).order_by(models.LiveSession.id.desc()).first()
    page = db.get(models.FacebookPage, sess.page_id) if sess else None
    if not sess or not page or not page.access_token:
        raise HTTPException(400, "No connected live session yet.")
    try:
        items = fb.video_comments(sess.video_id, page.access_token, pages=1)[-5:]
    except FacebookError as e:
        raise HTTPException(502, str(e))
    return {"video_id": sess.video_id, "page": page.page_name, "latest_comments_raw": items}


@app.post("/api/live/start")
def live_start(body: StartLive, db: Session = Depends(get_db)):
    page = db.get(models.FacebookPage, body.page_id)
    if not page or not page.access_token:
        raise HTTPException(400, "Connect your Facebook Page first.")
    video_id = fb.extract_video_id(body.video_id)
    if not video_id:
        raise HTTPException(400, "Enter a valid live video ID or Facebook video URL.")
    sess = db.query(models.LiveSession).filter(models.LiveSession.video_id == video_id,
                                               models.LiveSession.page_id == page.id).first()
    if sess:
        sess.status = "live"
        sess.ended_at = None
        if body.title:
            sess.title = body.title
    else:
        sess = models.LiveSession(page_id=page.id, video_id=video_id, title=body.title or None,
                                  status="live", started_at=datetime.now(timezone.utc))
        db.add(sess)
    db.commit()
    warning, new = None, 0
    try:
        with _sync_lock:
            new = sync_session(db, sess)
    except FacebookError as e:
        db.rollback()
        warning = str(e)
    return {"session": _session_dict(db, sess), "new_comments": new, "warning": warning}


@app.post("/api/live/{session_id}/stop")
def live_stop(session_id: int, db: Session = Depends(get_db)):
    sess = db.get(models.LiveSession, session_id)
    if not sess:
        raise HTTPException(404, "Session not found")
    sess.status = "stopped"
    sess.ended_at = datetime.now(timezone.utc)
    db.commit()
    return _session_dict(db, sess)


@app.delete("/api/live/{session_id}")
def live_delete(session_id: int, db: Session = Depends(get_db)):
    """Delete a finished session together with its comments, orders and messages."""
    sess = db.get(models.LiveSession, session_id)
    if not sess:
        raise HTTPException(404, "Session not found")
    if sess.status == "live":
        raise HTTPException(400, "Stop the live session before deleting it.")
    cids = [cid for (cid,) in db.query(models.Comment.id).filter(models.Comment.live_session_id == session_id).all()]
    if cids:
        db.query(models.Message).filter(models.Message.comment_id.in_(cids)).delete(synchronize_session=False)
        db.query(models.Order).filter(models.Order.comment_id.in_(cids)).delete(synchronize_session=False)
        db.query(models.Comment).filter(models.Comment.id.in_(cids)).delete(synchronize_session=False)
    db.delete(sess)
    db.commit()
    return {"ok": True}


@app.post("/api/live/sync")
def live_sync():
    total, errors = sync_all()
    return {"new_comments": total, "errors": errors}


# ---------------------------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------------------------

@app.get("/api/comments")
def list_comments(type: str | None = None, q: str | None = None, live_only: bool = False,
                  session_id: int | None = None, limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    query = (db.query(models.Comment, models.Customer)
             .outerjoin(models.Customer, models.Comment.customer_id == models.Customer.id))
    if live_only:  # only comments of sessions that are being monitored right now
        query = (query.join(models.LiveSession, models.Comment.live_session_id == models.LiveSession.id)
                 .filter(models.LiveSession.status == "live"))
    if session_id:
        query = query.filter(models.Comment.live_session_id == session_id)
    if type in {"order", "question", "other"}:
        query = query.filter(models.Comment.comment_type == type)
    if q:
        query = query.filter(models.Comment.message.ilike(f"%{q}%"))
    rows = query.order_by(models.Comment.id.desc()).limit(limit).all()
    return [{"id": c.id, "message": c.message, "type": c.comment_type,
             "customer": cu.display_name if cu else "Unknown",
             "created_at": c.created_at.isoformat() if c.created_at else None,
             "source": "facebook" if c.external_comment_id else "test"} for c, cu in rows]


# ---------------------------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------------------------

def _order_rows(db: Session, status: str | None, session_id: int | None, limit: int):
    query = (db.query(models.Order, models.Customer, models.Product, models.Comment, models.LiveSession)
             .outerjoin(models.Customer, models.Order.customer_id == models.Customer.id)
             .outerjoin(models.Product, models.Order.product_id == models.Product.id)
             .outerjoin(models.Comment, models.Order.comment_id == models.Comment.id)
             .outerjoin(models.LiveSession, models.Comment.live_session_id == models.LiveSession.id))
    if status in ORDER_STATUSES:
        query = query.filter(models.Order.status == status)
    if session_id:
        query = query.filter(models.Comment.live_session_id == session_id)
    return query.order_by(models.Order.id.desc()).limit(limit).all()


@app.get("/api/orders")
def list_orders(status: str | None = None, session_id: int | None = None,
                limit: int = Query(100, ge=1, le=300), db: Session = Depends(get_db)):
    rows = _order_rows(db, status, session_id, limit)
    replied = {cid for (cid,) in db.query(models.Message.comment_id).filter(models.Message.status.in_(["sent", "queued"])).all()}
    return [{"id": o.id, "quantity": o.quantity, "status": o.status,
             "customer": cu.display_name if cu else "Unknown",
             "product": pr.name if pr else None, "sku": pr.sku if pr else None,
             "comment": c.message if c else "",
             "replied": bool(c and c.id in replied),
             "created_at": o.created_at.isoformat() if o.created_at else None} for o, cu, pr, c, _ls in rows]


def _csv_cell(value) -> str:
    text = "" if value is None else str(value)
    # stop Excel from running a comment such as "=1+1" or "+2" as a formula
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.get("/api/orders/export.csv")
def export_orders(status: str | None = None, session_id: int | None = None, db: Session = Depends(get_db)):
    rows = _order_rows(db, status, session_id, 100000)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Order #", "Time", "Live", "Customer", "Product", "SKU", "Quantity", "Status", "Comment"])
    for o, cu, pr, c, ls in rows:
        w.writerow([o.id, o.created_at.astimezone().strftime("%Y-%m-%d %H:%M:%S") if o.created_at else "",
                    _csv_cell((ls.title or f"Video {ls.video_id}") if ls else ""),
                    _csv_cell(cu.display_name if cu else ""), _csv_cell(pr.name if pr else ""),
                    _csv_cell(pr.sku if pr else ""), o.quantity, o.status, _csv_cell(c.message if c else "")])
    name = f"orders-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
    # utf-8-sig adds a BOM so Excel shows Khmer text correctly
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/orders/export.xlsx")
def export_orders_xlsx(status: str | None = None, session_id: int | None = None, db: Session = Depends(get_db)):
    """Excel sheet "Orders comment": Name Account Customer, Comment, Quantity, Time."""
    rows = _order_rows(db, status, session_id, 100000)
    data = []
    for o, cu, pr, c, ls in rows:
        when = (c.created_at if c and c.created_at else o.created_at)  # time the customer commented
        data.append((cu.display_name if cu else "", c.message if c else "", o.quantity,
                     when.astimezone().replace(tzinfo=None) if when else None))
    live = "All lives"
    if session_id:
        sess = db.get(models.LiveSession, session_id)
        live = (sess.title or f"Video {sess.video_id}") if sess else f"Live #{session_id}"
    subtitle = f"{live}   ·   {len(data)} order(s)   ·   Exported {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    try:
        content = build_orders_xlsx(data, subtitle)
    except ImportError:
        raise HTTPException(500, "Excel export needs the openpyxl package. Run: pip install openpyxl")
    name = f"orders-comment-{datetime.now().strftime('%Y%m%d-%H%M%S')}.xlsx"
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


class OrderPatch(BaseModel):
    status: str


@app.patch("/api/orders/{order_id}")
def update_order(order_id: int, body: OrderPatch, db: Session = Depends(get_db)):
    if body.status not in ORDER_STATUSES:
        raise HTTPException(400, "Invalid status")
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    order.status = body.status
    db.commit()
    return {"id": order.id, "status": order.status}


class ReplyIn(BaseModel):
    text: str | None = None


@app.post("/api/orders/{order_id}/reply")
def reply_to_order(order_id: int, body: ReplyIn, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order or not order.comment_id:
        raise HTTPException(404, "Order not found")
    comment = db.get(models.Comment, order.comment_id)
    customer = db.get(models.Customer, order.customer_id) if order.customer_id else None
    product = db.get(models.Product, order.product_id) if order.product_id else None
    text = (body.text or "").strip() or render_reply(
        get_setting(db, "reply_template", DEFAULT_REPLY),
        customer.display_name if customer else "", order.quantity, product.name if product else None)
    msg, error = deliver_message(db, comment, customer, text)
    db.commit()
    return {"status": msg.status, "error": error,
            "note": "Test comment: message recorded only." if not comment.external_comment_id else None}


# ---------------------------------------------------------------------------------------------
# Customers, products, settings
# ---------------------------------------------------------------------------------------------

@app.get("/api/customers")
def list_customers(limit: int = Query(200, ge=1, le=500), db: Session = Depends(get_db)):
    comment_counts = dict(db.query(models.Comment.customer_id, func.count(models.Comment.id)).group_by(models.Comment.customer_id).all())
    order_counts = dict(db.query(models.Order.customer_id, func.count(models.Order.id)).group_by(models.Order.customer_id).all())
    rows = db.query(models.Customer).order_by(models.Customer.id.desc()).limit(limit).all()
    return [{"id": c.id, "name": c.display_name, "facebook_user_id": c.facebook_user_id,
             "comments": comment_counts.get(c.id, 0), "orders": order_counts.get(c.id, 0),
             "created_at": c.created_at.isoformat() if c.created_at else None} for c in rows]


class ProductIn(BaseModel):
    sku: str
    name: str
    price: float = 0


@app.get("/api/products")
def list_products(db: Session = Depends(get_db)):
    rows = db.query(models.Product).filter(models.Product.is_active == True).order_by(models.Product.id.desc()).all()  # noqa: E712
    return [{"id": p.id, "sku": p.sku, "name": p.name, "price": float(p.price or 0)} for p in rows]


@app.post("/api/products")
def create_product(body: ProductIn, db: Session = Depends(get_db)):
    sku, name = body.sku.strip(), body.name.strip()
    if not sku or not name:
        raise HTTPException(400, "SKU and name are required.")
    product = db.query(models.Product).filter(models.Product.sku == sku).first()
    if product:
        product.name, product.price, product.is_active = name, body.price, True
    else:
        product = models.Product(sku=sku, name=name, price=body.price)
        db.add(product)
    db.commit()
    return {"id": product.id}


@app.delete("/api/products/{product_id}")
def delete_product(product_id: int, db: Session = Depends(get_db)):
    product = db.get(models.Product, product_id)
    if not product:
        raise HTTPException(404, "Product not found")
    product.is_active = False  # keep row so existing orders still reference it
    db.commit()
    return {"ok": True}


class SettingsIn(BaseModel):
    order_keywords: list[str] | str = []
    reply_template: str = DEFAULT_REPLY
    auto_reply: bool = False
    auto_detect: bool = True


@app.get("/api/settings")
def read_settings(db: Session = Depends(get_db)):
    return {"order_keywords": load_keywords(db),
            "reply_template": get_setting(db, "reply_template", DEFAULT_REPLY),
            "auto_reply": get_setting(db, "auto_reply", "0") == "1",
            "auto_detect": get_setting(db, "auto_detect", "1") == "1"}


@app.put("/api/settings")
def save_settings(body: SettingsIn, db: Session = Depends(get_db)):
    set_setting(db, "order_keywords", "\n".join(parse_keywords(body.order_keywords)))
    set_setting(db, "reply_template", body.reply_template.strip() or DEFAULT_REPLY)
    set_setting(db, "auto_reply", "1" if body.auto_reply else "0")
    set_setting(db, "auto_detect", "1" if body.auto_detect else "0")
    db.commit()
    return read_settings(db)


# ---------------------------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------------------------

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")


@app.get("/")
def dashboard():
    return FileResponse(FRONTEND / "index.html")
