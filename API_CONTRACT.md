# Flask + SQLite REST API Contract

This React frontend is completely decoupled from the backend and uses native `fetch()` in [`src/services/api.ts`](src/services/api.ts). No Supabase or duplicate client database is used.

## Configuration

Copy `.env.example` to `.env`:

```env
VITE_API_BASE_URL=http://localhost:5000/api
VITE_USE_MOCK_DATA=false
```

You can also change the Flask URL or toggle Local Preview Mode directly from the **Settings** page inside the UI.

During `npm run dev`, Vite proxies `/api/*` to `http://localhost:5000` (configured in `vite.config.ts`). For direct cross-origin requests, enable CORS in Flask (`flask-cors`).

## Expected REST Endpoints

All protected routes accept `Authorization: Bearer <token>`.

| Domain | Method | Endpoint | Description |
| --- | --- | --- | --- |
| Health | `GET` | `/api/health` | Returns `{ "status": "ok" }` for live connection badge |
| Auth | `POST` | `/api/auth/login` | Body: `{ email, password }` → `{ token, user }` |
| Auth | `POST` | `/api/auth/logout` | Invalidates session token |
| Auth | `GET` | `/api/auth/me` | Returns authenticated `DispatcherUser` |
| Dashboard | `GET` | `/api/dashboard/summary` | KPI totals (total, critical/high/medium/low, available/allocated units) |
| Incidents | `GET` | `/api/incidents?priority=&status=&search=` | List incidents |
| Incidents | `GET` | `/api/incidents/:id` | Single incident details |
| Incidents | `POST` | `/api/incidents` | Register new incident (backend computes urgency score + priority) |
| Incidents | `PUT` | `/api/incidents/:id` | Update incident status or attributes |
| Incidents | `DELETE` | `/api/incidents/:id` | Delete incident |
| Resources | `GET` | `/api/resources?type=&status=` | List emergency resources |
| Resources | `POST` | `/api/resources` | Register new resource |
| Resources | `PUT` | `/api/resources/:id` | Update resource details or availability status |
| Resources | `DELETE` | `/api/resources/:id` | Delete resource |
| Allocation | `GET` | `/api/allocations/recommendations?incidentId=` | Ranked resource recommendations with distances & explanations |
| Allocation | `POST` | `/api/allocations/accept` | Accept recommendation `{ incidentId, resourceId, allocatedCapacity?, note? }` |
| Allocation | `POST` | `/api/allocations/reject` | Reject recommendation `{ incidentId, resourceId, reason }` |
| Allocation | `POST` | `/api/allocations/modify` | Modify recommendation `{ incidentId, originalResourceId, newResourceId, allocatedCapacity, note? }` |
| Reallocation | `GET` | `/api/reallocations` | List dynamic reallocation opportunities |
| Reallocation | `POST` | `/api/reallocations/:id/decision` | Body: `{ decision: 'approve' \| 'reject' \| 'modify', backupResourceId?, note? }` |
| Explanations | `GET` | `/api/explanations/:incidentId` | Factor breakdown and rationale list |
| Approvals | `GET` | `/api/approvals?status=` | Pending / historical dispatcher approval proposals |
| Approvals | `POST` | `/api/approvals/:id/decision` | Body: `{ decision: 'Approved' \| 'Rejected' \| 'Modified', note?, modifiedResourceId?, modifiedCapacity? }` |
| Settings | `GET` | `/api/settings/weights` | Fetch current urgency & matching weights + priority thresholds |
| Settings | `PUT` | `/api/settings/weights` | Update weights and recalculate incident urgency scores |

TypeScript payload schemas live in [`src/types/index.ts`](src/types/index.ts).

## Minimal Flask Health Route Example

```python
from flask import Flask, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

@app.route('/api/health')
def health():
    return jsonify({"status": "ok"})
```
