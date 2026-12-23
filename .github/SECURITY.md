# Security policy

## Supported versions

Only the latest source on the default branch is supported. BRAINDOSE is currently a local-first application, not a hosted multi-tenant SaaS service. Do not expose its development server to the public internet.

## Reporting a vulnerability

Please do not publish credentials, personal video/audio, transcripts, or an unpatched vulnerability in a public issue. Use GitHub's private vulnerability reporting for this repository if it is enabled. Otherwise, contact the repository owner privately through GitHub before disclosing details publicly.

## Secrets and user data

- Never commit `.env` files, API keys, access tokens, private keys, passwords, production URLs containing credentials, media, transcripts, or local databases.
- Configure deployment secrets in the hosting provider's secret manager; do not put secrets in frontend bundles or committed configuration.
- `.env.example` is for non-secret variable names/defaults only.
- Local projects and voice-over history are stored under the ignored `projects/` directory.
- If a credential is ever committed, revoke/rotate it immediately. Deleting it from a later commit does not remove it from Git history.
