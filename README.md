# ClarityEOB — Insurance EOB GenAI Application (Azure)

ClarityEOB turns complex healthcare Explanation of Benefits (EOB) PDFs into verified financial breakdowns, interactive visualizations, plain-English benefits explanations, and source-cited RAG Q&A—architected for **Microsoft Azure Free Account** cost guardrails in **`eastus2`** (fallback **`swedencentral`**).

## Architecture Overview

- **Frontend (`/frontend`)**: React 19 + TypeScript + Vite + Tailwind CSS 3.4, TanStack Query, Recharts, Lucide icons, and streaming SSE support. Deployed with **nginx on Azure Container Apps**. Tailwind 3.4 provides broader mobile browser CSS compatibility.
- **Backend API (`/backend/app`)**: Async FastAPI (`ORJSONResponse`), Pydantic v2, Argon2id (`argon2-cffi`), short-lived JWT access tokens (15m) + rotating `HttpOnly` refresh cookies with token-family reuse detection.
- **Database & Hybrid RAG Store**: Single **Azure Database for PostgreSQL Flexible Server (Burstable B1ms)** with `pgvector` (`HNSW` cosine index) + native `tsvector` (`GIN` index) combined via Reciprocal Rank Fusion (RRF), SQLAlchemy 2.0 (`asyncpg`, strict `pool_size=5`, `max_overflow=5`), and Alembic migrations.
- **Direct-to-Blob & Event-Driven Worker (`/backend/app/workers/eob_worker.py`)**:
  - 5-minute write-only SAS URLs (`sp=cw`) into private Azure Blob Storage (`eob-pdfs`).
  - **Azure Event Grid** (`Microsoft.Storage.BlobCreated`) → **Azure Storage Queue** (`eob-processing-queue` + `eob-processing-poison`) → Async Python Worker with `asyncio.Semaphore(3)`, atomic Compare-and-Swap (`CAS`) job claiming, `tenacity` retries, and dead-lettering after 3 dequeue attempts.
- **Azure AI Pipeline**:
  - **Azure Document Intelligence S0** (`prebuilt-layout`, `output_content_format="markdown"`) to leverage the **500 free pages/month** allowance (never F0).
  - **Azure OpenAI Global Standard**: `gpt-4.1-mini` (Structured Outputs + streaming grounded RAG chat) and `text-embedding-3-small` (1536-dim embeddings).

## Mandatory Cost & Security Guardrails

1. **3-Document Upload Cap**: Enforced atomically via conditional update + row lock (`403 DOCUMENT_QUOTA_EXCEEDED`). Duplicate PDFs (`sha256_hash`) deduplicate cleanly without consuming another slot; deleting a document does not reset the cap.
2. **Idempotent Uploads**: `Idempotency-Key` (UUIDv4) persisted in `idempotency_keys` (24h TTL, `409` on payload mismatch). Stale `INITIATED` uploads older than 15 minutes expire automatically and release their reserved upload slot.
3. **$20.00 AI Usage Ledger (Micro-Dollars)**: Every user has a hard `20_000_000` micro-dollar budget (`$1.00 = 1_000_000`). Pre-flight reservations lock the user row briefly and release BEFORE network calls; exact token/page costs are settled or refunded in `ai_usage_ledger`. Exhaustion returns `402 AI_BUDGET_EXCEEDED`.
4. **PDF Page Guardrail**: Confirmation validates `%PDF-` magic bytes, `<= 15 MB`, and `<= 40` pages to protect the 500-page S0 free allowance.
5. **Sliding-Window Rate Limiting**: PostgreSQL-backed rate limits (`5/min/IP` auth, `5/min/user` initiate upload, `10/min/user` chat stream).
6. **Strict Tenant Isolation**: Every query, `pgvector` search, `tsvector` lookup, SAS generation, SSE stream, and chat lookup filters strictly by `user_id == current_user.id`.

---

## Development with managed Azure PostgreSQL and Storage

1. For a new setup, copy the example environment file. For an existing setup, update your existing `.env` without replacing working secrets. Follow [the Azure connection and data migration guide](docs/azure-setup.md) for database, storage, TLS, CORS, and queue settings.
   ```bash
   cp .env.example .env
   ```
2. Start the API, Worker, and Frontend using the managed services configured in `.env`:
   ```bash
   docker compose up --build
   ```
3. Open [http://localhost:5173](http://localhost:5173).

For the optional local PostgreSQL/Azurite stack, use `docker compose -f docker-compose.local.yml up --build`. Switching endpoints does not migrate existing data; preserve the local volumes until your cutover is verified.

### Running Backend & Frontend Locally Without Full Compose

**Backend tests & lint (`uv`):**
```bash
cd backend
uv sync --dev
uv run pytest -v
uv run ruff check app tests
```

**Frontend build & tests (`npm`):**
```bash
cd frontend
npm install
npm run build
npm test
```

---

## Deploying to Microsoft Azure (`eastus2` / `swedencentral`)

1. Sign in with Azure CLI:
   ```bash
   az login
   ```
2. Deploy the Bicep stack (`infra/main.bicep`):
   ```powershell
   ./infra/deploy.ps1 -ResourceGroup rg-clarityeob-dev -Location eastus2 -PostgresAdminPassword "<strong-password>" -FrontendImage "<registry>/clarityeob-frontend:<tag>"
   ```
   Or via Bash:
   ```bash
   POSTGRES_ADMIN_PASSWORD="<strong-password>" FRONTEND_IMAGE="<registry>/clarityeob-frontend:<tag>" ./infra/deploy.sh
   ```
3. Build and push API, Worker, and frontend containers to Azure Container Registry and supply the corresponding image parameters. The frontend serves compiled assets through nginx and proxies `/api/` to the API Container App.

### Current frontend deployment

- URL: https://clarityeob-dev-web.wittytree-1b1f0b9f.centralus.azurecontainerapps.io
- Subscription: `c5ebb456-becb-46e1-9073-0451ea87a77c`; resource group: `rg-clarityeob-dev`.
- App: `clarityeob-dev-web`, using the existing `clarityeob-dev-cae` environment and registry. Registry pulls use the `clarityeob-dev-web-pull` managed identity with `AcrPull` scope.
- Build-time `VITE_API_BASE_URL=/api/v1`; runtime `API_PROXY_URL` is the API's HTTPS origin. Keep this same-origin setup so mobile browsers can use refresh cookies without third-party cookie access.
- Hashed assets are cached immutably; HTML is not cached; missing assets return 404. `/healthz` checks nginx and `/api/v1/health/ready` checks the upstream API and database.
- API CORS and Blob Storage CORS must include the frontend origin for direct PDF uploads. Set these when provisioning a different hostname.
- The frontend uses 0.25 vCPU / 0.5 GiB with 0–2 replicas. Scaling to zero reduces idle usage but can cause a cold start. ACA charges follow usage and the subscription's allowances.

To build, push, deploy, and smoke-check a new frontend revision:

```powershell
./deploy-frontend.ps1
```

The script requires Azure CLI and Docker. It updates only the existing frontend app and keeps its identity, proxy, and scaling settings. Use the ACA URL above. Removal of the previous Static Web App (`clarityeob-dev-web-2tl5g2`) is pending fresh Azure CLI MFA; both origins remain allowed until that cleanup completes.
