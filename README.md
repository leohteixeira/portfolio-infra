# Portfolio infrastructure

Shared production infrastructure for the [leohteixeira.com](https://leohteixeira.com) portfolio:
one arm64 VM on Oracle Cloud Always Free, provisioned with Terraform, running independent Docker
Compose projects behind one Caddy.

- `terraform/oci/`: network, VM, data volume with scheduled volume backups, reserved public IP
  and a budget alert.
- `compose.yaml`: Caddy (the only published ports, TCP 80/443), PostgreSQL 18 with PostGIS
  available, RabbitMQ, Elasticsearch, MinIO for Real Estate, and the observability stack
  (OpenTelemetry Collector, Prometheus, Loki, Tempo, Grafana).
- `portfolio`: the operator. It generates root-only credentials, provisions databases, builds and
  deploys applications, backs up and restores, validates the ingress and smoke-tests the public site.
- `systemd/`: the Advisor Radar demo reseed timer.

Each application repository owns its images and `compose.production.yaml`; this repository owns
shared services and ingress. Applications are sibling checkouts of this repository
(`PORTFOLIO_APPS_DIR` overrides the parent directory). Images are built on the host, so they
match its architecture.

## Provision the host

Requirements: an Oracle Cloud account (home region Brazil East, São Paulo, for this deployment),
the OCI CLI configured with an API key (`oci setup config`), and Terraform 1.12 or later.

1. Create the state bucket once (private, versioned):

   ```bash
   oci os ns get   # Object Storage namespace for backend.hcl
   oci os bucket create --compartment-id <tenancy-ocid> --name portfolio-tfstate --versioning Enabled
   ```

2. Configure and apply:

   ```bash
   cd terraform/oci
   cp backend.hcl.example backend.hcl            # namespace, bucket, region
   cp terraform.tfvars.example terraform.tfvars  # tenancy, region, SSH key, admin CIDRs, alert email
   terraform init -backend-config=backend.hcl
   terraform apply
   ```

   Always Free Ampere capacity is often exhausted. `Out of host capacity` fails the apply without
   creating the instance; retry later or select another availability domain
   (`availability_domain_index`).

3. Point the DNS A records of `leohteixeira.com` and `auth.leohteixeira.com` to the `public_ip` output.

The VM runs Ubuntu 24.04 (arm64) with 2 OCPU and 12 GB, the Always Free Ampere allowance, on a
50 GB boot volume and a 150 GB data volume (the 200 GB Always Free block storage). Cloud-init
installs Docker, opens TCP 80/443 in the host firewall (Oracle images reject every other inbound
and forwarded packet, including traffic to published container ports), sets
`vm.max_map_count` for Elasticsearch and mounts the data volume. Docker data, `/etc/portfolio`
and `/var/backups/portfolio` live on that volume. `prevent_destroy` protects it, and the instance
ignores later image and cloud-init changes instead of being replaced, so a new VM keeps every
database, credential and backup. A weekly volume backup with four-week retention stays within
the five free volume backups and survives the loss of the VM or the volume, not of the account.
The budget alerts at the first real charge, so leaving the Always Free allowance is noticed.

## First deployment

On the host, as root, clone this repository and the application repositories as siblings:

```bash
cd /srv/portfolio
git clone https://github.com/leohteixeira/portfolio-infra.git
# fleet-pulse, advisor-radar, portifolio-landing-page, real-estate-intelligence,
# portifolio-shared-keycloak and baliza (private repositories need a read-only deploy key)
cd portfolio-infra
./portfolio up
```

The operator generates root-only credentials in `/etc/portfolio/`, checks available resources,
sets `vm.max_map_count` to at least 262144 persistently when needed, starts shared services,
provisions application databases/users, builds applications sequentially, applies migrations,
and starts the proxy. It finishes with public HTTP checks using normal TLS verification.
Existing production volumes without their configuration are rejected to prevent accidental
credential replacement. Re-running `up` preserves data and does not reseed an initialized demo.

On this arm64 host, deploy Real Estate with `REI_RELEASE_MODE=manual` (see below): its
registry images are built by CI for amd64 only.

To customize public contact links before deployment:

```bash
./portfolio init
sudoedit /etc/portfolio/landing.conf
./portfolio up
```

Do not add generated configuration to Git. Application configuration contains only its required
credentials. The infrastructure administrator credentials stay in `infra.conf`. Use
`production.conf.example` for supported public settings. Leave the Advisor Radar AI key empty
to use its existing degraded heuristic without external model calls.

For later contact updates, edit `CONTACT_EMAIL`, `LINKEDIN_URL` and `GITHUB_URL` in
`/etc/portfolio/landing.conf`, then run `./portfolio deploy landing`.

## Public interfaces

| URL | Behavior |
| --- | --- |
| `https://leohteixeira.com/` | Existing language selection redirects to `/en` or `/pt` |
| `/fleet-pulse/` | Fleet UI, `/carteira` routes, `/api/*` and SSE under this prefix |
| `/advisor-radar` and `/advisor-radar/` | Exact roots redirect (308) to `/pt/projects/advisor-radar` |
| `/advisor-radar/fila`, `/advisor-radar/client-pov` | Operational Advisor routes; `/advisor-radar/v1/*` reaches the BFF |
| `/advisor-radar/embed/sdui` | Live SDUI showcase embedded by the portfolio |
| `/{en,pt}/projects/{slug}` | Server-rendered presentations for all five projects |
| `/{lang}/index.md`, `/{lang}/projects/{slug}/index.md`, `/llms.txt` | Text representations and discovery index |
| `/grafana/` | Grafana login; anonymous access and signup are disabled |
| `/baliza/` | Baliza (prefix stripped; not linked from the portfolio, app sends `noindex`); app-owned compose and deploy script in the `baliza` repository |

Caddy strips each application prefix. Fleet's frontend build uses `VITE_BASE_PATH=/fleet-pulse/`;
its development default stays `/`. Advisor already uses `/advisor-radar/`. Grafana receives its
prefix and uses `serve_from_sub_path`. The landing runs Next.js standalone with runtime link
configuration. Only configured, published demos receive live URLs. Project cards always lead to their presentation.

Grafana's initial administrator is `portfolio_admin`. Retrieve its password privately from
`/etc/portfolio/infra.conf`; never paste the file into logs or issue reports. Changing the
bootstrap password in that file does not reset an existing Grafana account: use Grafana's
account administration for rotation. Back up the Grafana data volume to preserve account changes.

## Presentation migration rollout

Deploy Advisor Radar first so `/advisor-radar/embed/sdui` exists, then deploy the Next landing with
all five bilingual presentations, then validate and reload Caddy using the ingress commands below.
The exact-root redirect must come last. Both Advisor root forms redirect to the Portuguese
presentation; `/fila`, `/client-pov`, `/embed/sdui`, `/v1/*` and other deep links continue to the app.
Fleet remains at `/fleet-pulse/`. No Real Estate public deployment or new shared ingress is added.

`./portfolio smoke` checks the ten HTML presentations and their Markdown representations,
both profile Markdown routes, the discovery index, sitemap, exact Advisor 308 locations and
operational routes, together with the existing Fleet/API/Grafana probes. Smoke checks exercise
the deployed HTTP surfaces; they do not replace app interaction tests. Roll back the Caddy
redirect first if the central presentation is unavailable, then restore compatible application images.

## Deploy and inspect

```bash
./portfolio check
./portfolio deploy fleet-pulse
./portfolio deploy advisor-radar
./portfolio deploy landing
./portfolio status
./portfolio logs advisor-radar
./portfolio smoke
```

### Advisor Radar demo reseed

The Advisor Radar seed stamps its cast relative to the moment it runs, and visitors change
balances, the simulated day and cases. `./portfolio reseed advisor-radar` stops the
application's writers, runs the seed and starts them again; a visitor using the demo at that
moment sees the data return to the start. A systemd timer runs it on odd days of the month at
07:00 UTC (04:00 in São Paulo). The units assume the checkout at `/srv/portfolio/portfolio-infra`.

```bash
sudo install -m 0644 systemd/portfolio-advisor-reseed.service systemd/portfolio-advisor-reseed.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now portfolio-advisor-reseed.timer
systemctl list-timers portfolio-advisor-reseed.timer
```

The command takes the operation lock without waiting, so a run that overlaps a deploy or backup
fails and the next scheduled run applies.

Images have Git-revision and build-time tags, including builds of the current working tree.
Each successful deploy records its previous tag in that application's configuration. No image
pruning runs automatically. Logs rotate at 10 MiB with three files per container.

Stateful application updates create a PostgreSQL backup before migrations. Writers pause during
backup for a consistent set of service databases, and the affected application's writers pause
through migration and replacement. This produces a short maintenance interruption. PostgreSQL,
RabbitMQ and Elasticsearch stay running. A failed deployment restores the recorded configuration;
it stops a stateful application whose activation failed, and does not automatically reverse a database migration.

```bash
./portfolio rollback landing
```

The same command accepts either application. Only use an older application image after checking
that it supports the current database schema. Rollback changes images, never downgrades schemas.
On a failed stateful deployment, inspect logs and either deploy a compatible fix or restore onto
an empty installation. Do not erase volumes to make a deployment pass.

Caddy configuration is validated by `up` before loading. To apply only an ingress change:

```bash
./portfolio validate
docker compose --env-file /etc/portfolio/infra.conf -f compose.yaml \
  exec -T caddy caddy reload --config /etc/caddy/Caddyfile
```

## Backup and recovery

All databases live in one PostgreSQL 18 server (volume `postgres18_data`). Its image
(`postgres/Dockerfile`) adds the PGDG PostGIS packages to the official multi-arch image, because
`postgis/postgis` publishes amd64 only; no extension is enabled until a migration needs one.

```bash
./portfolio backup
```

Backups live in timestamped, root-only directories under `/var/backups/portfolio/`. They contain
custom-format dumps of all five application databases and bootstrap metadata, role definitions,
and a copy of deployment configuration. Writers resume even when a dump fails. Only a directory
with a `COMPLETE` marker is restorable. Copy completed backups to separate storage for recovery
from loss of the host; the initial implementation provides local backups, not offsite protection.
Backups are manual and run automatically before subsequent stateful deployments; no retention
job deletes recovery points.

For recovery onto a separate empty Docker installation, restore the saved `/etc/portfolio/`
configuration first, start shared services and provision empty databases without starting application writers, then restore:

```bash
./portfolio services
./portfolio restore /var/backups/portfolio/<timestamp>
./portfolio deploy fleet-pulse
./portfolio deploy advisor-radar
```

`restore` refuses databases containing application tables. It never overwrites a live database.
Use the same application revision as the backup before applying newer migrations. When testing a
backup, use a disposable PostgreSQL container, create the original application roles, restore a
dump with `pg_restore --exit-on-error`, and verify expected rows before declaring it recoverable.

PostgreSQL is the source of truth for Advisor history; the existing outbox replay rebuilds the
timeline index. Keep RabbitMQ's durable volume for pending deliveries. Caddy certificate data,
Grafana's SQLite database and the remaining named volumes persist across service restarts.
For a complete host migration, stop the stack and copy those volumes as well as the configuration
and database backup. Never run `docker compose down -v` on this installation.

## Observability and capacity

The Collector accepts OTLP internally on 4317/4318. Advisor exports its existing HTTP/gRPC
traces and metrics to it. Production containers use labeled Docker JSON logs; a read-only file
mount supplies those logs to the Collector, with persisted offsets. The Collector has no Docker
control socket and excludes its own logs from collection. Prometheus scrapes application metrics
and Caddy; Loki stores logs; Tempo stores traces. Grafana provisions all three data sources and
the Portfolio overview dashboard. Existing application instrumentation determines available
signals; this deployment does not invent tracing across currently uninstrumented operations.

Metrics/logs retain seven days; traces retain 48 hours. Prometheus additionally caps storage at
2 GB. Service memory limits and sequential builds target the 2-OCPU, 12-GB Always Free VM.
Check actual host memory/disk usage after deployment and before adding another product. Log/trace
retention is time-based; inspect disk use rather than assuming a fixed byte ceiling.

Other products can later attach to the shared networks with dedicated database/service credentials
and an explicit Caddy route. Their application Compose files stay in their own repositories.
Valkey, object storage and product-specific extensions are added when needed.

## Shared Keycloak

The sibling checkout `portifolio-shared-keycloak` runs at `https://auth.leohteixeira.com` (realms `baliza`
and `portfolio`) with a dedicated `keycloak` database in the shared PostgreSQL. Like Real
Estate, it has scoped commands and never starts with the global `up`:

```bash
./portfolio keycloak-config      # once: /etc/portfolio/keycloak.conf, never rotated
./portfolio keycloak-provision   # starts PostgreSQL if stopped; role + database
./portfolio keycloak-deploy      # build, dump when already deployed, activate
./portfolio keycloak-proxy       # validate Caddy, require healthy Keycloak, reload
./portfolio keycloak-backup      # on-demand dump
```

The global `backup` includes the `keycloak` and `baliza` databases once they exist. Caddy answers 404 for
`/admin` and `/realms/master` on the public host; administration goes through an SSH
tunnel. Runbook: `docs/operations.md` in that repository.

## Scoped Real Estate release

Use the application-owned [deployment runbook](https://github.com/leohteixeira/real-estate-intelligence/blob/main/docs/operations/deployment.md)
for exact serial image builds, runtime prerequisites and public readiness/trace/journey evidence.
Run only these commands from the host checkout; they share the existing operation lock:

```bash
./portfolio rei-config
sudoedit /etc/portfolio/real-estate-intelligence.conf
./portfolio rei-services
./portfolio rei-provision
./portfolio rei-deploy
./portfolio rei-proxy
```

`rei-config` preserves initialized credentials. `rei-services` starts only the shared PostgreSQL,
dedicated bounded storage and the existing RabbitMQ/Loki/Tempo/collector chain; unrelated apps stay
untouched. The `real_estate_intelligence` database and its `rei_app` role live in the shared
PostgreSQL 18 server. The database uses the `C.UTF-8` locale, which keeps the byte-order text
collation of the musl (Alpine) image the product is developed and tested on. The server also
answers as `portfolio-rei-postgres`, so existing protected DSNs stay valid; `REI_POSTGRES_PASSWORD`
in older `infra.conf` files is unused. Global `up`, `services`, `provision`, backup and restore are
not Real Estate commands: the global backup excludes this database because `rei-backup` requires
the empty-broker proof.

Tempo is bounded to 1536 MiB and 0.25 CPU: a 384 MiB limit caused repeated OOM exits during
local-block compaction. Raise the limit rather than deleting the trace volume.

The protected application configuration selects `REI_RELEASE_MODE=manual` explicitly; absent mode
or `registry` retains the default registry behavior. Other values fail. Both modes require the
full 40-character `REI_RELEASE_COMMIT` and five 64-character lowercase SHA-256 hashes in the
existing
`REI_{MIGRATE,API,WORKER,AI,WEB}_DIGEST` fields, without a `sha256:` prefix. Their meaning is scoped
by mode:

- `registry`: actual published manifest hashes; the base production Compose pulls immutable
  `REI_IMAGE_REPOSITORY/service@sha256:<hash>` images and verifies their OCI revision labels.
- `manual`: host-local Docker image ID hashes. The application-owned manual Compose
  override selects `sha256:<hash>` and `pull_policy: never`; migration and activation also pass
  `--pull never`.
  All five images must already exist with matching actual `.Id` and full OCI revision labels.
  The operator validates them before stopping writers, backup or migration. Retain
  `REI_IMAGE_REPOSITORY` for base interpolation; it is unused in resolved manual images.

Protected configuration wins over inherited Compose variables. Do not print resolved configuration
or container environments. Manual IDs are **not published registry manifest receipts**. Manual
release
receipts must state the mode and five full image IDs without claiming remote CI or publication.
Build each existing Dockerfile serially from the same clean locally verified commit, passing
`--label org.opencontainers.image.revision=<full-commit>`; web also requires the accepted public
base and optional approved public privacy build settings. D-069 permits empty privacy identity
for the synthetic-only demo; do not invent it or enable real processing. Use clean commit archives
and the runbook's 1536 MiB/one-CPU build bounds. Never pass runtime secrets as build arguments.

Manual backup also disables pulls for the existing `busybox:1.37.0` archive helper and storage
resumption. Keep those images locally available; a missing helper refuses backup before migration.

Both paths retain the verified pre-migration database restore/storage archive, observed empty
broker cut, stopped writers on migration failure and all-four-services-healthy proxy gate.
Preserve previous mode/revision/image identities, local images, protected config and actual Caddy
bytes before activation. Recovery uses compatible previous images and the existing verified backup
procedure; no automatic schema downgrade, global restart or volume deletion is provided. The
public TLS/deep routes, readiness and linked request/outbox/publish/consumer Tempo evidence remain
required before story completion.
