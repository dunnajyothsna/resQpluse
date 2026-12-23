# resQ+ — Multi-Incident Emergency Intelligence and Constraint-Based Resource Allocation System

> **Demonstration Notice:** All incidents, resources, and accounts created by `seed.py --demo` are **simulated data** for academic/prototype decision-support demonstration. This platform is **not** connected to live emergency services.

## Architecture & Tech Stack

- **Frontend (`frontend/`)**: React 19, Vite, TypeScript, Tailwind CSS v4, Recharts, Lucide React, Leaflet + React-Leaflet + OpenStreetMap
- **Backend (`backend/`)**: Python 3, Flask, Flask-SocketIO (`simple-websocket`), Flask-SQLAlchemy, Flask-CORS, Werkzeug password hashing, signed token + HttpOnly session authentication
- **Database**: SQLite (`backend/resq.db` — auto-created & safely migrated; swap via `DATABASE_URL` for PostgreSQL in production)
- **Algorithms**:
  - `backend/severity.py` — Explainable 5-Factor Weighted Urgency Scoring (`U = 0.30S + 0.25P + 0.20T + 0.15R + 0.10V`: Severity 30%, Casualties 25%, Time Sensitivity 20%, Escalation Risk 15%, Vulnerability 10%, configurable & auto-normalizable to 100%)
  - `backend/distance.py` — Haversine straight-line great-circle distance & estimated travel time approximations (not live road navigation)
  - `backend/allocation.py` — Constraint-based greedy allocation + explainable selection & rejected-alternative reasons + dynamic recalculation + pure in-memory What-If Simulation (`POST /api/simulate`)
- **Advanced Modules**:
  - **What-If Simulation (`/simulation`)**: Add hypothetical incidents, toggle units unavailable, adjust capacities/severities, and inspect Previous vs Revised plans side by side without altering SQLite.
  - **Live GPS Tracking (`/gps`)**: Leaflet + OpenStreetMap map with resource route polylines, estimated distance/travel time, periodic simulated ticks, and explicit device GPS update (clearly labeled **Real GPS** vs **Simulated**).
  - **Real-Time Emergency Alerts (`/alerts`)**: Flask-SocketIO push alerts persisted in `emergency_alerts`, read/unread tracking, level filtering, optional browser notification permission, and simulated alert testing.
- **Testing**: `pytest` (`backend/tests/test_resq_api.py`)

## Brand Palette (60 / 30 / 10)

| Role | Color | Hex |
| --- | --- | --- |
| Primary (60%) | Forest Green | `#173F35` |
| Secondary (30%) | Cream | `#F3EBDD` |
| Accent (10%) | Coral | `#E87965` |

## Folder Structure

```text
C:\ResQ+\
├── frontend/
│   ├── src/
│   │   ├── components/     # ResQLogo, Layout, ResQMap (Leaflet), KpiCard, StatusBadges, Modal
│   │   ├── pages/          # Login, UserDashboard, AdminDashboard, Incidents, Resources, Allocation, Reallocation, Maps, Settings
│   │   ├── services/api.ts # Fetch REST API client
│   │   ├── context/        # AppContext (server-backed auth & state)
│   │   ├── types/          # Shared TypeScript interfaces
│   │   └── index.css       # 60/30/10 design system tokens + Leaflet styling
│   ├── package.json
│   └── vite.config.ts      # Proxies /api -> http://localhost:5000
├── backend/
│   ├── app.py              # Flask REST API & RBAC endpoints
│   ├── config.py           # Environment-driven configuration
│   ├── database.py         # SQLAlchemy init
│   ├── models.py           # 7 tables: users, incidents, resources, allocations, allocation_history, scoring_settings, audit_logs
│   ├── auth.py             # Werkzeug + signed token/session auth + area RBAC
│   ├── distance.py         # Haversine straight-line distance
│   ├── severity.py         # Weighted urgency scoring (40/30/20/10)
│   ├── allocation.py       # Constraint-based greedy allocation & dynamic reallocation
│   ├── seed.py             # Safe first-run bootstrap & --demo dataset seeder
│   ├── requirements.txt
│   └── tests/test_resq_api.py
├── .gitignore
└── README.md
```

## Quick Start (Windows PowerShell)

### Option A: One-Command Demo Launcher

```powershell
cd C:\ResQ+
.\start-resq.ps1
```

This automatically seeds `backend/resq.db` if missing and launches both Flask (`http://127.0.0.1:5000`) and Vite (`http://localhost:5173`) in separate PowerShell windows.

### Option B: Manual Two-Terminal Setup

#### 1. Install Backend Dependencies & Seed Database

```powershell
cd C:\ResQ+\backend
python -m pip install -r requirements.txt
python seed.py --demo
```

> SQLite tables and default scoring weights (`40/30/20/10`) are created **automatically** whenever `python app.py` starts. Running `python seed.py --demo` additionally creates demo accounts, 12 resources, 8 incidents, and initial recommendations.

Local **demonstration** accounts created idempotently by `python seed.py --demo` (override via env vars for production):

- **Dispatcher Portal (Portal A — `/login` → `/user`)**: `dunnayjyothsna2006@gmail.com` / `ResQ@Dispatch2026` (`DUNNAY JYOTHSNA`, Department: Emergency Operations, Phone: `9876543210`)
- **Admin Portal (Portal B — `/login` → `/admin`)**: `elena.vance@eiras.gov` / `ResQ@Admin2026` (`Elena Vance`, Department: Central Administration, Phone: `9876543211`)

### Public Dispatcher Registration

- Registration page URL: **`http://localhost:5173/register`**
- Backend endpoint: **`POST /api/auth/register`**
- Public self-registration is strictly limited to **Dispatcher** accounts (`role` cannot be escalated to `admin`; attempts return HTTP `403`).
- Validates full name, email format, phone number (10–15 digits), department, password strength (8+ chars with upper, lower, digit, and special character), matching confirm password, and duplicate emails (`409`).
- Passwords are stored exclusively as Werkzeug `scrypt` password hashes in `backend/resq.db` (`users` table).

### Authentication Flow

1. **Login**: `POST /api/auth/login` with `{ email, password, portal }` verifies the Werkzeug password hash, checks `is_active`, and enforces strict portal-to-role separation (`dispatcher` vs `admin`).
2. **Session verification**: `GET /api/auth/me` returns the active authenticated user from either the signed Bearer token or HttpOnly session cookie.
3. **Logout**: `POST /api/auth/logout` clears the server session; frontend clears local auth token and redirects to `/login`.
4. **Database persistence**: SQLite file `backend/resq.db` automatically initializes tables and safely migrates new `users` columns (`phone`, `department`) on startup without deleting existing records.

> For production deployment, do **not** pass `--demo`. Set `RESQ_SECRET_KEY`, `RESQ_ADMIN_EMAIL`, and `RESQ_ADMIN_PASSWORD` in your environment before running `python seed.py`.

#### 2. Run Pytest Backend Verification

```powershell
cd C:\ResQ+
python -m pytest backend/tests/test_resq_api.py -v
```

#### 3. Start the Flask API Server (Terminal 1)

```powershell
cd C:\ResQ+\backend
python app.py
```

Backend runs at `http://127.0.0.1:5000`.

#### 4. Start the React Frontend (Terminal 2)

```powershell
cd C:\ResQ+\frontend
npm install
npm run dev
```

Open `http://localhost:5173/login`. Vite proxies `/api/*` directly to Flask at `http://127.0.0.1:5000`.

## Troubleshooting HTTP 500 / 503 on Login

- If clicking **Sign In** returns a backend unreachable error (`503` / `500`), verify the Flask server terminal is running at `http://127.0.0.1:5000` (not just the frontend at `localhost:5173`).
- `frontend/vite.config.ts` explicitly proxies to IPv4 `http://127.0.0.1:5000` to avoid Windows IPv6 (`::1`) `localhost` resolution mismatches.
- Verify Flask health directly: `Invoke-RestMethod http://127.0.0.1:5000/api/health`.
- Make sure `python seed.py --demo` has been run at least once if no users exist yet in `backend/resq.db`.

## Production Build & Deployment Notes

- Build the frontend bundle: `cd frontend && npm run build` (outputs to `frontend/dist/`).
- Set `RESQ_SECRET_KEY`, `RESQ_COOKIE_SECURE=true`, `RESQ_CORS_ORIGINS=https://your-domain.example`, and optionally `DATABASE_URL=postgresql://...` (for persistent managed storage instead of local SQLite).
- Serve Flask behind a production WSGI server (e.g., `gunicorn` on Linux or `waitress` on Windows).
