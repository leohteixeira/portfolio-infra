# Portfolio infrastructure — agent instructions

Repository-specific extension. Read `/workspace/AGENTS.md` first; what is written here prevails
only inside `repos/portfolio-infra`.

This repository owns the shared production host: Terraform for Oracle Cloud (`terraform/oci/`),
the shared Compose project `portfolio-infra` (Caddy, PostgreSQL, RabbitMQ, Elasticsearch,
observability) and the operator `portfolio`. Application repositories are sibling checkouts and
own their images and `compose.production.yaml`.

- Stay within the Always Free allowance: 2 OCPU / 12 GB Ampere, 200 GB block storage, five volume
  backups. Name the cost of anything outside it before adding it.
- Never commit `*.tfvars`, `backend.hcl`, Terraform state or `/etc/portfolio` content.
- Production commands run on the host, never through a development container's Docker daemon.
- Images are built on the arm64 host; every pulled image must publish linux/arm64.
- Checks: `gitleaks git --redact`, `python3 -m unittest test_portfolio.py`; in `terraform/oci`,
  `terraform fmt -check` and `terraform validate` after `terraform init -backend=false`. Lefthook
  runs them (`lefthook install`): gitleaks on staged files before each commit, everything before push.
