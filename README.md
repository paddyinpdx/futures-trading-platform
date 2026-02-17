# Keryx Trading Platform

Personal trading platform that receives alerts from custom TradingView indicators, qualifies them through a pipeline of market context gates, and manages trades with automated exits.

## Quick Start

```bash
# 1. Clone and configure secrets
git clone <repo>
cd keryx
cp .envrc.example .envrc   # Fill in your credentials
direnv allow               # Or: source .envrc

# 2. Start services
docker-compose up -d

# 3. Open dashboard
open http://localhost:5173
```

## Architecture

```
TradingView ──webhook──▶ Webhook Service ──Redis──▶ API Service ──▶ PostgreSQL
                              :8002                    :8000          :5440
                                                       :8001 (WS)
                                                         │
                                                    React Dashboard
                                                       :5173
```

- **Webhook Service** — Receives TradingView alerts, publishes to Redis
- **API Service** — Trade engine, qualification pipeline, exit management, WebSocket
- **React Dashboard** — Real-time monitoring, backtesting UI, profile management
- **Cloudflare Tunnel** — Exposes webhook endpoint to the internet

## Environments

Keryx runs in two environments with strict separation:

| | Development (Laptop) | Production (Linode) |
|---|---|---|
| Purpose | Development, backtesting, testing | Live trading, webhook reception |
| Docker Compose | `docker-compose.yml` | `docker-compose.prod.yml` |
| Database | `keryx_dev` password, port 5440 | Strong password, port 5432 (localhost only) |
| Images | Built locally from source | Pulled from GHCR (built by CI) |
| Secrets | `.envrc` (local file, gitignored) | `/opt/keryx/.env` (on server) |
| Claude access | Yes (dev containers only) | No access |
| API ports | Exposed to all interfaces | Bound to 127.0.0.1 only |

### CI/CD Pipeline

```
git push main ──▶ GitHub Actions (build.yml) ──▶ Build images ──▶ Push to GHCR
                                                                       │
                  Manual trigger (deploy.yml) ──▶ SSH to Linode ──▶ docker compose pull + up
```

- **build.yml** triggers automatically on push to `main` — builds API, webhook, and frontend
- **deploy.yml** is manual (`workflow_dispatch`) — SSHes to Linode, pulls new images, restarts services, runs health checks

## Secrets Management

### Rules

1. **Never commit secrets to git.** All secret files are gitignored.
2. **Secrets live where they're used.** Dev secrets on laptop, prod secrets on server, CI secrets in GitHub.
3. **No secrets in code.** Use environment variables, read from `.env` / `.envrc` files.
4. **Rotate immediately if exposed.** If a secret ever appears in git history or logs, rotate it.

### Where Secrets Live

| Secret | Dev (Laptop) | CI (GitHub) | Prod (Linode) |
|--------|---|---|---|
| Schwab API credentials | `.envrc` | - | `/opt/keryx/.env` |
| Cloudflare tunnel token | `.envrc` | - | `/opt/keryx/.env` |
| Database password | Hardcoded `keryx_dev` (fine for dev) | - | `/opt/keryx/.env` |
| AWS credentials (backups) | - | - | `/opt/keryx/.env` |
| IB Gateway credentials | - | - | `/opt/keryx/.env` |
| Linode SSH key | - | `LINODE_SSH_KEY` | - |
| Linode host IP | - | `LINODE_HOST` | - |
| Linode API token | `terraform.tfvars` (local only) | - | - |
| Cloudflare API token | `terraform.tfvars` (local only) | - | - |

### Gitignored Secret Files

These files contain secrets and must **never** be committed:

```
.env                                    # Docker compose env vars
.envrc                                  # direnv shell env vars
infrastructure/terraform/terraform.tfvars       # Terraform provider credentials
infrastructure/terraform/terraform.tfstate*     # Terraform state (contains resource IDs)
infrastructure/terraform/.terraform/            # Terraform provider binaries
```

### Setting Up a New Environment

**Development (laptop):**
```bash
cp .envrc.example .envrc
# Fill in: SCHWAB_CLIENT_ID, SCHWAB_CLIENT_SECRET, SCHWAB_CALLBACK_URL, CLOUDFLARE_TUNNEL_TOKEN
direnv allow
```

**Production (Linode server):**
```bash
# On the server, create /opt/keryx/.env with:
POSTGRES_PASSWORD=<generate-strong-password>
SCHWAB_CLIENT_ID=<your-schwab-client-id>
SCHWAB_CLIENT_SECRET=<your-schwab-client-secret>
SCHWAB_CALLBACK_URL=https://alerts.keryx.io/schwab/callback
AWS_ACCESS_KEY_ID=<for-s3-backups>
AWS_SECRET_ACCESS_KEY=<for-s3-backups>
LOG_LEVEL=INFO
```

**GitHub Actions:**
Only two secrets needed (repo-level):
- `LINODE_HOST` — server IP address
- `LINODE_SSH_KEY` — SSH private key for the `deploy` user

### Claude Code Boundaries

Claude Code (the AI assistant) operates under these constraints:
- Can read/write code and run dev containers
- **Cannot** touch production containers (enforced by `.claude/hooks/docker-validator.py`)
- **Cannot** SSH to the production server
- **Cannot** access GitHub Actions secrets
- **Can** see `.envrc` on the laptop (dev credentials only)
- Prod credentials exist only on the Linode server in `/opt/keryx/.env`

## Services

| Service | Dev Port | Prod Port | Description |
|---------|----------|-----------|-------------|
| Web UI | 5173 | 443 (Caddy) | React dashboard |
| API | 8000 | 127.0.0.1:8000 | FastAPI (REST + webhooks) |
| WebSocket | 8001 | 127.0.0.1:8001 | Real-time updates, audio |
| Webhook | 8002 | 127.0.0.1:8002 | TradingView alert ingestion |
| PostgreSQL | 5440 | 127.0.0.1:5432 | Database |
| Redis | 6379 | 127.0.0.1:6379 | Event bus |

## Documentation

Full documentation is in the Docusaurus site:

```bash
cd docs-site && npm install && npm start   # Opens http://localhost:3005
```

## License

Private project.
