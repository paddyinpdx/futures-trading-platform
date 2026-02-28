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
- **Caddy** — Reverse proxy with Cloudflare origin TLS (prod only)

## Environments

Keryx runs in two environments with strict separation:

| | Development (Laptop) | Production (Linode) |
|---|---|---|
| Purpose | Development, backtesting, testing | Live trading, webhook reception |
| Docker Compose | `docker-compose.yml` | `docker-compose.prod.yml` |
| Database | `keryx_dev` password, port 5440 | Strong password, port 5432 (localhost only) |
| Images | Built locally from source | Pulled from GHCR (built by CI) |
| Secrets | `.envrc` (local file, gitignored) | `/opt/keryx/.env` (on server) |
| Claude access | Yes (dev containers only) | Read-only DB via Tailscale |
| API ports | Exposed to all interfaces | Bound to 127.0.0.1 only |

### CI/CD Pipeline

```
git push main ──▶ GitHub Actions (build.yml) ──▶ Build images ──▶ Push to GHCR
                                                                       │
                  ./scripts/deploy.sh ──▶ SSH to Linode ──▶ docker compose pull + up
```

- **build.yml** triggers automatically on push to `main` — builds API, webhook, and frontend
- **deploy.sh** runs from your laptop — SSHes to Linode, pulls new images, restarts services, runs health checks

## Secrets Management

### Rules

1. **Never commit secrets to git.** All secret files are gitignored.
2. **Secrets live where they're used.** Dev secrets on laptop, prod secrets on server, CI secrets in GitHub.
3. **No secrets in code.** Use environment variables, read from `.env` / `.envrc` files.
4. **Rotate immediately if exposed.** If a secret ever appears in git history or logs, rotate it.

### Where Secrets Live

| Secret | Dev (Laptop) | CI (GitHub) | Prod (Linode) |
|--------|---|---|---|
| Database password | Hardcoded `keryx_dev` (fine for dev) | - | `/opt/keryx/.env` |
| DB readonly password | `$CLAUDE_READONLY_SQL_PW` in `.envrc` | - | `/opt/keryx/.env` (`CLAUDE_READONLY_SQL_PW`) |
| Tailscale IP | `$TAILSCALE_IP` in `.envrc` | - | `/opt/keryx/.env` (`TAILSCALE_IP`) |
| IB Gateway credentials | `.envrc` | - | `/opt/keryx/.env` |
| AWS Cognito (auth) | - | - | `/opt/keryx/.env` |
| AWS credentials (backups) | - | - | `/opt/keryx/.env` |
| SSH key to server | `~/.ssh/` (your key) | - | - |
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
# Fill in: IBKR_USERNAME, IBKR_PASSWORD
direnv allow
```

**Production (Linode server):**
```bash
# On the server, create /opt/keryx/.env with:
POSTGRES_PASSWORD=<generate-strong-password>
IB_USERNAME=<your-ibkr-username>
IB_PASSWORD=<your-ibkr-password>
IB_USERNAME_PAPER=<your-ibkr-username>
IB_PASSWORD_PAPER=<your-ibkr-password>
IB_TRADING_MODE=paper
AWS_ACCESS_KEY_ID=<for-s3-backups>
AWS_SECRET_ACCESS_KEY=<for-s3-backups>
COGNITO_USER_POOL_ID=<from-terraform-output>
COGNITO_CLIENT_ID=<from-terraform-output>
COGNITO_REGION=us-west-2
LOG_LEVEL=INFO
```

**GitHub Actions:**
No secrets needed — CI only builds images and pushes to GHCR (authenticated via `GITHUB_TOKEN` which is automatic). Deploys run from your laptop via `./scripts/deploy.sh`.

### Claude Code Boundaries

Claude Code (the AI assistant) operates under these constraints:
- Can read/write code and run dev containers
- **Cannot** touch production containers (enforced by `.claude/hooks/docker-validator.py`)
- **Cannot** SSH to the production server
- **Cannot** access GitHub Actions secrets
- **Can** see `.envrc` on the laptop (dev credentials only)
- **Can** query the production database (read-only via Tailscale, see below)
- Prod credentials exist only on the Linode server in `/opt/keryx/.env`

### Tailscale VPN (Remote Database Access)

Tailscale provides Claude Code with **read-only** access to the production database without exposing any ports to the public internet or granting filesystem access to the server.

**How it works:**
- PostgreSQL is bound to the Linode's Tailscale IP on port `5441` (in addition to `127.0.0.1:5432` for internal use)
- A `keryx_readonly` database user can only run SELECT queries — no INSERT, UPDATE, DELETE, or DROP
- Tailscale creates a private WireGuard mesh network between your Mac and Linode — no SSH tunnel needed

**Setup — Linode (one-time):**

```bash
# 1. Install Tailscale
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale login
# Opens a browser auth URL — sign in with GitHub, note the assigned IP (e.g., 100.x.y.z)

# 2. Create the read-only database user (requires CLAUDE_READONLY_SQL_PW in .env)
docker exec -i keryx-postgres-1 psql -U keryx -v pw="'$CLAUDE_READONLY_SQL_PW'" < /opt/keryx/scripts/setup_readonly_user.sql

# 3. Expose postgres on the Tailscale interface
# In docker-compose.prod.yml, add a second port binding to the postgres service:
#   ports:
#     - "127.0.0.1:5432:5432"
#     - "${TAILSCALE_IP:-127.0.0.1}:5441:5432"

# 4. Add to /opt/keryx/.env:
#   TAILSCALE_IP=100.x.y.z
#   CLAUDE_READONLY_SQL_PW=<the password you chose>

# 5. Restart postgres
docker compose -f docker-compose.prod.yml up -d postgres
```

**Setup — Mac (one-time):**

```bash
# 1. Install Tailscale
brew install --cask tailscale
tailscale login
# Opens a browser auth URL — sign in with the same GitHub account

# 2. Verify connectivity
ping 100.x.y.z   # Linode's Tailscale IP

# 3. Test database access
PGPASSWORD=<the_password> psql -h 100.x.y.z -p 5441 -U keryx_readonly -d keryx -c "SELECT count(*) FROM trades"
```

**Security layers:**

| Layer | Protection |
|-------|-----------|
| `keryx_readonly` PG user | Cannot write, only SELECT |
| Tailscale mesh | No public port exposure, encrypted WireGuard tunnel |
| `127.0.0.1` binding on port 5432 | Internal port not exposed to Tailscale |
| Separate port (5441) | Tailscale-only access is distinct from internal access |
| Docker hook | Still blocks Claude from running destructive docker commands |
| SSH MFA | Claude still cannot SSH to the server (no filesystem access) |

## Day-to-Day Workflow

### Development (with Claude)

Nothing special — work in this repo folder as usual:

1. You and Claude edit code together in `~/Projects/keryx`
2. Claude can run dev containers, run tests, read files
3. When ready, commit and push to `main`
4. CI automatically builds new Docker images
5. You manually trigger a deploy when you want to update production

Claude never needs production credentials. The code references environment variable *names* (e.g., `os.environ["IB_USERNAME"]`), and each environment provides its own *values* via its own `.env` file.

### Security: Claude Cannot Access Production

Claude Code runs locally with your user permissions, which *could* allow SSH access to servers. To prevent this:

1. **Hook enforcement:** A pre-command hook (`.claude/hooks/docker-validator.py`) blocks `ssh`, `scp`, and `rsync` commands to external hosts
2. **MFA on production:** SSH to the Linode server requires a 6-digit TOTP code from your authenticator app — Claude cannot complete this prompt

The hook is a guardrail; MFA is the real protection. Even if Claude removed the hook, it cannot authenticate to production.

### Deploying to Production

After pushing code (and CI build is green):

```bash
./scripts/deploy.sh              # Deploy (auto-backup only if migrations detected)
./scripts/deploy.sh --backup     # Force a pre-deploy database backup
```

This SSHes to Linode from your laptop (you'll enter your MFA code), syncs prod scripts, builds and uploads the frontend, pulls the latest images, restarts services, and runs health checks. Requires your IP to be in the Linode firewall SSH rule.

**Note:** The deploy script does not sync `config/system.yml`. If you change system config, sync it manually:
```bash
scp config/system.yml deploy@203.0.113.10:/opt/keryx/config/
```

### Adding New Secrets to Production

When you get new credentials (e.g., Interactive Brokers account), SSH to the server and add them directly. Claude doesn't need to be involved.

```bash
# 1. SSH to your server (MFA code required)
ssh deploy@<your-linode-ip>

# 2. Edit the production env file
nano /opt/keryx/.env

# 3. Add the new variables, e.g.:
#    IB_USERNAME=your_username
#    IB_PASSWORD=your_password  # pragma: allowlist secret
#    IB_TRADING_MODE=paper

# 4. Restart the affected service
cd /opt/keryx
docker compose -f docker-compose.prod.yml up -d ib-gateway
```

If Claude adds code that needs a *new* env var, Claude will tell you the variable name and you add the actual value on the server yourself.

### Adding New Secrets to Development

If you need a new credential for local dev (rare — most new secrets are prod-only like IB):

```bash
# Edit your local .envrc (never committed to git)
nano ~/Projects/keryx/.envrc

# Add the variable, then reload
direnv allow
# Then restart affected containers: docker-compose restart api
```

### What Goes Where — Decision Guide

| Situation | Where to put it |
|---|---|
| New API key the **code** needs | Add env var name in code, add value to `.envrc` (dev) and `/opt/keryx/.env` (prod) |
| New **infrastructure** credential (Terraform, CI) | `terraform.tfvars` (local) or GitHub repo secrets |
| Claude says "you'll need to add X to the server" | SSH to Linode, add to `/opt/keryx/.env`, restart service |
| You want to change a **dev** setting | Edit `.envrc`, `direnv allow`, restart containers |
| You want to change a **prod** setting | SSH to Linode, edit `.env`, restart containers |

---

## Database Operations

### Backups

Backups run on the production server and upload to Linode Object Storage:

```bash
# On the server:
./scripts/backup.sh              # Daily backup (default label)
./scripts/backup.sh pre-deploy   # Pre-deploy backup (auto-triggered by deploy.sh when migrations detected)
```

Backups are plain SQL, gzipped, stored at `/opt/keryx/backups/` (3 most recent kept locally) and uploaded to S3-compatible storage.

### Migrations

Production tracks applied migrations via a `schema_migrations` table. The migrate script on the server handles this:

```bash
# On the server:
./scripts/migrate.sh
```

This shows pending migrations, asks for confirmation, takes a backup, then applies them in order. Migration files are synced to `/opt/keryx/migrations/` (not automatic — you need to rsync them):

```bash
# From your laptop:
rsync -az -e ssh db/migrations/ deploy@203.0.113.10:/opt/keryx/migrations/
```

### Full Database Replacement

When there are too many migrations to apply incrementally (e.g., after major schema restructuring), replace the production database with a dump from your local environment:

**Step 1 — Dump local DB:**
```bash
PGPASSWORD=keryx_dev pg_dump -h localhost -p 5440 -U keryx --format=plain keryx | gzip > /tmp/keryx_db.sql.gz
```

Use `--schema-only` if you want the structure without data (no backtest history, trades, etc.).

**Step 2 — Transfer to server:**
```bash
scp /tmp/keryx_db.sql.gz deploy@203.0.113.10:/opt/keryx/backups/
```

**Step 3 — On the server, backup, replace, restart:**
```bash
ssh deploy@203.0.113.10
cd /opt/keryx
COMPOSE="docker compose -f docker-compose.prod.yml"

# Backup current DB first
./scripts/backup.sh pre-replace

# Stop services that use the DB
$COMPOSE stop api webhook

# Drop and recreate
$COMPOSE exec postgres psql -U keryx -d postgres -c "DROP DATABASE keryx;"
$COMPOSE exec postgres psql -U keryx -d postgres -c "CREATE DATABASE keryx OWNER keryx;"

# Restore
gunzip -c /opt/keryx/backups/keryx_db.sql.gz | $COMPOSE exec -T postgres psql -U keryx keryx

# Restart everything
$COMPOSE up -d
```

**Step 4 — Verify:**
```bash
curl -sf http://localhost:8000/health && echo "API OK"
curl -sf http://localhost:8002/health && echo "Webhook OK"
```

---

## Post-Terraform Setup: SSH MFA

After provisioning a new server, SSH in and configure MFA to prevent unauthorized access (including from Claude Code):

### 1. Install Google Authenticator

```bash
sudo apt install libpam-google-authenticator -y
```

### 2. Configure MFA for deploy user

```bash
google-authenticator
```

Answer **y** to all prompts:
- Time-based tokens? **y**
- Update ~/.google_authenticator file? **y**
- Disallow multiple uses of same token? **y**
- Increase time window for clock skew? **y**
- Enable rate-limiting? **y**

**Important:** Scan the QR code with your authenticator app (1Password, Proton Pass, Authy, etc.) and save the emergency scratch codes somewhere safe.

### 3. Configure PAM

```bash
sudo nano /etc/pam.d/sshd
```

Add at the **top** of the file:
```
auth required pam_google_authenticator.so
```

Then find and **comment out** this line:
```
#@include common-auth
```

Save and exit (`Ctrl + X`, `Y`, `Enter`).

### 4. Configure SSH daemon

```bash
sudo nano /etc/ssh/sshd_config
```

Ensure this line exists (it likely does):
```
KbdInteractiveAuthentication yes
```

Add this line at the bottom:
```
AuthenticationMethods publickey,keyboard-interactive
```

Save and exit.

### 5. Restart SSH

```bash
sudo systemctl restart ssh
```

**Keep your current session open!**

### 6. Test MFA

Open a **new terminal** and test:

```bash
ssh deploy@<your-server-ip>
```

You should be prompted for a `Verification code:`. Enter the 6-digit code from your authenticator app. If it works, MFA is configured correctly.

If you get locked out, use the Linode console (Lish) to fix the configuration.

## Post-Deployment: Authentication Setup

After infrastructure provisioning (`terraform apply`) and initial deploy, set up Cognito authentication to protect the dashboard.

### 1. Get Cognito identifiers from Terraform

```bash
cd infrastructure/terraform
terraform output cognito_user_pool_id    # → us-west-2_XXXXXXXXX
terraform output cognito_client_id       # → abc123def456...
terraform output cognito_domain          # → https://keryx-auth.auth.us-west-2.amazoncognito.com
```

### 2. Configure the server

SSH to the production server and add to `/opt/keryx/.env`:

```
COGNITO_USER_POOL_ID=us-west-2_XXXXXXXXX
COGNITO_CLIENT_ID=abc123def456...
COGNITO_REGION=us-west-2
```

### 3. Configure the frontend

Update `apps/web/.env.production` with the actual client ID:

```
VITE_COGNITO_CLIENT_ID=abc123def456...
```

Rebuild and deploy the frontend.

### 4. Create your user

```bash
aws cognito-idp admin-create-user \
  --user-pool-id us-west-2_XXXXXXXXX \
  --username your@email.com \
  --temporary-password 'TempPass123!'
```

### 5. First login

1. Visit `https://keryx.io` — you'll see a Login button
2. Click Login — redirects to Cognito Hosted UI
3. Enter the temporary password — you'll be prompted to set a permanent one
4. Set up TOTP MFA — scan the QR code with your authenticator app
5. Enter the 6-digit code — login completes, dashboard loads

### Adding more users

Repeat step 4 for each new user. Each user goes through step 5 on their own first login.

### Dev mode

Authentication is skipped entirely in development (`localhost`). No Cognito env vars needed.

## Services

| Service | Dev Port | Prod Port | Description |
|---------|----------|-----------|-------------|
| Web UI | 5173 | 443 (Caddy) | React dashboard |
| API | 8000 | 127.0.0.1:8000 | FastAPI (REST + webhooks) |
| WebSocket | 8001 | 127.0.0.1:8001 | Real-time updates, audio |
| Webhook | 8002 | 127.0.0.1:8002 | TradingView alert ingestion |
| PostgreSQL | 5440 | 127.0.0.1:5432, Tailscale:5441 (read-only) | Database |
| Redis | 6379 | 127.0.0.1:6379 | Event bus |

## Documentation

API documentation is auto-generated by FastAPI at `/docs` (Swagger UI) and `/redoc`.

Project documentation lives in `CLAUDE.md`, `CLAUDE-decisions.md`, and `CLAUDE-testing.md`.

## License

Private project.
