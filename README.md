# Live Comment Tracker — Phase 1

Local development foundation: FastAPI + PostgreSQL + HTML/CSS/JavaScript.

## 1. Create the PostgreSQL database

Open pgAdmin or SQL Shell and run:

```sql
CREATE DATABASE live_comment_tracker;
```

## 2. Configure the backend

Open a terminal in the `backend` folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Copy `.env.example` to `.env`, then edit `DATABASE_URL` and replace `YOUR_PASSWORD` with your PostgreSQL password.

Example:

```env
DATABASE_URL=postgresql+psycopg://postgres:MyPassword@localhost:5432/live_comment_tracker
```

If PowerShell blocks activation, run this once in the current terminal:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## 3. Start the app

Still inside `backend`:

```powershell
uvicorn app.main:app --reload
```

Open:
- Dashboard: http://127.0.0.1:8000
- API docs: http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/api/health

The database tables are created automatically on first startup.

## 4. What Phase 1 includes

- Dark dashboard UI
- FastAPI backend
- PostgreSQL connection
- Initial database models for users, pages, live sessions, comments, customers, products, orders and messages
- Dashboard summary and recent-comment endpoints

## Important

This is Phase 1 foundation only. Facebook is not connected yet. Dashboard metrics remain zero until records are added. Do not put real Facebook access tokens in frontend JavaScript or commit `.env` to Git.

---

# Phase 2 — Connect with Facebook + working features

## Connect with Facebook
1. In your Facebook app (developers.facebook.com) add the **Facebook Login** product and put this in
   *Facebook Login → Settings → Valid OAuth Redirect URIs* (must match `META_REDIRECT_URI` exactly):
   `http://localhost:8000/api/facebook/callback`
2. Fill `META_APP_ID` and `META_APP_SECRET` in `backend/.env` (`META_GRAPH_API_VERSION` must be like `v21.0`, never a token).
3. Restart `uvicorn app.main:app --reload`, open http://localhost:8000 and click **Connect with Facebook**.
   While the app is in Development mode, only people with a role on the app (admin/developer/tester) can log in.
4. Page tokens are stored on the server only (table `facebook_pages`), never sent to the browser.

Permissions requested: `public_profile, pages_show_list, pages_read_engagement, pages_read_user_content, pages_manage_metadata, pages_messaging`
(override with `META_SCOPES`). Reading other people's comments and sending private replies for real customers needs Meta App Review.

## What works now
- **Live Monitor** – pick a Page, find its live videos (or paste a video ID / URL), start monitoring. Comments are pulled every few seconds automatically; "Sync now" forces it.
- **Comments** – list with type filter (order / question / other) and search. "Add a test comment" lets you try everything without Facebook.
- **Orders** – created automatically from comments matching your keywords (`+1`, `+2`, `យក`, …); quantity and product SKU are detected; change status; send a Messenger private reply.
- **Customers** – built from commenters, with comment/order counts.
- **Settings** – Facebook connection (reconnect / disable Page / disconnect), order keywords, reply template, auto-reply, product catalogue.
- **Overview** – live counters and a 7-day comment chart.

The existing database is upgraded automatically on startup (adds `facebook_pages.access_token` and the `app_settings` table). No new Python packages are needed.
