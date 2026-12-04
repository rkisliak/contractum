# Security

Contractum holds the contracts that data pipelines depend on, so security is part of every
design, test and release, not a step added at the end. This page is an overview for everyone who
evaluates, runs or changes Contractum. The linked pages have the details.

## Built in

- **Every request is authenticated and authorized by the service itself.** The gateway can be
  replaced, so no security control lives only there. Access follows the folder tree (Root,
  Organization, Project, Team) and is checked on every call.
- **Sign-in works with Microsoft Entra ID or local accounts.** Local passwords are hashed with
  Argon2id.
  Personal access tokens and service-account keys are stored only as hashes and can be revoked.
- **No user code runs on the server.** Validation rules are declarative: CEL conditions with
  JSONPath targets, with limits on size and evaluation cost. A mandatory rule that cannot be
  evaluated blocks publishing.
- **Outgoing mail servers are checked on every send.** A mail server an administrator saves is
  looked up again at each send. A loopback, link-local or other forbidden address is refused, and
  the connection always uses TLS with a verified certificate.
- **Webhook targets are checked on save and on every send.** A webhook host must resolve only to
  public addresses. A private, loopback, link-local (cloud metadata included) or other non-public
  address is refused. An IPv6 address that carries an IPv4 address inside it (IPv4-mapped, 6to4,
  NAT64 or Teredo) is judged by that IPv4 address too, so it cannot hide one. The mail check
  shares this unfolding.
- **Live-table checks only read.** The Python client sends only fixed, checked read statements to
  a database. It keeps database credentials out of URLs, reports and logs.
- **Glossary terms are approved by a second person.** Approving or rejecting a term needs an
  interactive sign-in, so a token or key cannot do it. Nobody approves their own proposal except a
  Global admin, and that approval is marked. Only a Global admin approves a lower classification.
  A term you may not see answers exactly like a missing one.
- **Changes, refusals and contract reads are audited:** every change and every access refusal,
  with who did it and when. Each read of a contract document is logged as an access event, on a
  best-effort basis. Other reads are not audited.
- **Hardened deployment:** the Helm chart runs every container with a read-only root file system
  and no privilege escalation. The application containers run as non-root; the exceptions are in
  [Deploy on Kubernetes](admin/deploy-kubernetes.md). The chart also ships network policies and
  serves HTTPS at the gateway.

## Checked on every change

Every pull request and every push to `main` runs these checks. Most of them fail the build on a
finding. The rest report to GitHub code scanning for review.

| Area | Tools |
|------|-------|
| Code analysis | CodeQL (Python, TypeScript, security-extended queries), ruff security rules (Bandit), mypy strict typing |
| Dependencies | Dependabot (security and version updates), GitHub dependency review, pip-audit, pnpm audit, Trivy |
| Container images and config | Trivy scans of all service images and the CLI image, Dockerfiles, Compose files and the Helm chart |
| Secrets | gitleaks over the full git history, GitHub secret scanning with push protection |
| Supply chain | Every GitHub Action is pinned to a commit SHA. Scanners are official releases with verified checksums. Releases carry SHA-256 checksums of the attached files, an SBOM in every image and build provenance attestations for every image, the Helm chart and the SDK wheel and sdist |

## Tested against the running system

Every night when `main` has changed, the whole platform is started and attacked from the outside:

- **OWASP ZAP:** a passive scan of the web UI and an active scan of the full API.
- **Schemathesis:** fuzzes every API operation and fails on server errors or responses that do not
  match the published OpenAPI document.
- **End-to-end tests:** test users with different roles, including checks that people without
  access are refused.

Before every release, the full gate runs on the release candidate. It also measures test coverage
from the unit and integration tests. Every service and shared library must stay at or above its
floor, and every floor is above 99%.

## Reviewed against a standard

Contractum is reviewed against **OWASP ASVS 5.0 Level 2**: all 253 level 1 and 2 requirements,
each with a status and evidence in the code. Open gaps are listed with the reason, not hidden. The
full record is the [ASVS Level 2 review](admin/security/asvs-l2.md).

## Every exception has a reason

A scanner finding is fixed, or it goes on an ignore list with a written reason and, where possible,
an expiry date. Nothing is silenced without an explanation.
