# BRAINDOSE Project Plan

**Owner:** Uzair Ali

**Repository:** https://github.com/Uzair625/BRAINDOSE

**Current product:** Local-first Python caption and voice-over studio
**Last reviewed:** 2026-12-24

## Scope and current state

The existing application is a useful local desktop-style web app: a Python standard-library HTTP server, browser UI, Faster-Whisper transcription, FFmpeg rendering, and optional online Edge TTS. It is not currently a multi-tenant SaaS, authenticated service, or Vercel-deployable Python worker. Keep the existing working local workflows while addressing release hygiene first. Never return synthetic transcription results or fabricated job progress.

The GitHub repository is already public and currently contains its initial README commit. Local runtime data, generated media, databases, virtual environments, and the duplicate nested copy are not intended for publication. The local app must remain bound to loopback unless a separate authentication, authorization, isolation, and deployment security design is implemented.

## Implementation roadmap

### Phase 0 — Safe public source baseline
- [x] Inspect the existing application and confirm its local-first architecture and dependencies.
- [x] Confirm the destination GitHub repository is public and inspect its existing `main` branch.
- [x] Create a local `development` branch based on `origin/main` without overwriting user files.
- [x] Add a roadmap and document what is and is not production-ready.
- [x] Ignore private runtime data, local configuration, virtual environments, and the duplicate project tree.
- [x] Fix the confirmed import defect; run the existing tests and static syntax checks (local FFmpeg integration cases skip because FFmpeg is unavailable).
- [x] Add GitHub Actions test workflow, Dependabot update schedule, and security reporting guidance.
- [ ] Commit and publish the reviewed source on `development`; merge only after review.

### Phase 1 — Local app reliability and security
- [ ] Add regression coverage for import endpoints, upload limits, unsafe paths, and security headers.
- [ ] Review frontend rendering for unsafe HTML insertion and harden output encoding.
- [ ] Bound queued jobs, upload storage, and processing resource consumption; improve cancellation and cleanup.
- [ ] Add structured logs that avoid recording user scripts, transcripts, or secrets.
- [ ] Add dependency lock/update automation and CI for supported Python/Node syntax checks.
- [ ] Add a license and security reporting policy after the owner chooses the desired license and disclosure contact.

### Phase 2 — SaaS product architecture (not implemented)
- [ ] Confirm product requirements, data retention, privacy policy, supported regions, and paid-service budget.
- [ ] Define authenticated user and tenant isolation, role/ownership checks, CSRF/session policy, rate limiting, and audit events.
- [ ] Design managed PostgreSQL schema and migrations; keep user uploads in private object storage with short-lived access URLs.
- [ ] Split the lightweight web/API frontend from CPU/GPU-intensive Python media workers. Vercel functions are not the video-processing worker.
- [ ] Introduce a durable queue, job ownership/status endpoints, retries, idempotency, cancellation, and cleanup lifecycle.
- [ ] Add real-provider translation only as an explicit feature with disclosed provider, cost, data handling, and actual results.
- [ ] Define operational limits, observability, backups, incident response, and service availability expectations.

### Phase 3 — Deployment and production gate (not implemented)
- [ ] Select free/paid hosting only after explicit owner approval; no paid services are activated by this plan.
- [ ] Add environment-specific secret management, staging, deployment automation, domain/TLS, and production configuration.
- [ ] Run dependency, secret, static, integration, and deployment checks against a staging environment.
- [ ] Complete privacy/security review and verify tenant isolation before accepting public users.
- [ ] Publish deployment documentation and a rollback/recovery procedure.

## Release checklist

- [ ] No `.env` credentials, personal media, transcripts, SQLite databases, or generated artifacts in Git history or tracked files.
- [ ] `.gitignore` coverage verified with `git check-ignore` and a staged-file review.
- [ ] Tests pass in the selected Python environment; external FFmpeg/Tesseract/network-dependent checks are reported separately.
- [ ] Frontend JavaScript syntax checks pass.
- [ ] No claim of production SaaS or Vercel readiness until Phase 2 and Phase 3 gates are complete.
- [ ] GitHub branch protection, secret scanning, and Dependabot settings reviewed by the repository owner.

## 2026-12-24 implementation update

- [x] Existing local-first architecture audited; 26-test baseline passed.
- [x] Development branch and origin preserved.
- [x] Feedback persistence, account/session primitives, public-beta UI, and admin API authorization exist.
- [x] Added backend global daily quota and optional screenshot validation.
- [x] Added write abuse limiting, security headers, conditional Secure cookies, and public-mode error sanitization.
- [ ] SaaS authentication UX, tenant isolation, managed PostgreSQL/object storage, and durable worker queue remain incomplete.
- [ ] Vercel production deployment remains blocked until the worker/database architecture is separated and credentials are provided.
- [ ] GitHub authentication and Vercel authentication are not available in the current session.
