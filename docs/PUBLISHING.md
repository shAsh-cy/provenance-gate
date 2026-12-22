# Publishing

Nothing in this file has been run yet: the repository has never had a remote. Each step lists what it exercises for the initial time.

## 1. Push to GitHub

```
gh repo create shAsh-cy/provenance-gate --public --source . --remote origin
git push -u origin main
```

Then, in the repository settings: enable private vulnerability reporting (SECURITY.md points to it), and protect `main` (require the `ci / check` status, linear history).

## 2. Initial CI run

Pushing `main` runs `.github/workflows/ci.yml`: `make sync`, Playwright's Chromium with its system dependencies, then `make check`; on pushes, also every other stage of `make full`, one job each. Never exercised. Expected differences from the build machine:

- Landlock and unprivileged user namespaces on GitHub's `ubuntu-24.04` runners: the kernel allows Landlock; unprivileged user namespaces are restricted by AppArmor by default (`kernel.apparmor_restrict_unprivileged_userns=1`). The sandbox end-to-end tests run in `required` mode and do not skip: a missing protection fails them. The `full` job therefore sets `kernel.apparmor_restrict_unprivileged_userns=0` with `sudo sysctl` before its stage. If a runner kernel lacks Landlock or a namespace, the `full` job fails and `provgate doctor` in its log names the protection.
- Performance numbers from shared runners are not comparable with `docs/STATUS.md`; the `perf` job there runs `make perf-check`, which measures nothing that is kept, and may fail without failing the workflow (ADR 0057).

## 3. Release signing and provenance

Tag a version:

```
git tag -s v0.1.0 -m "v0.1.0"
git push origin v0.1.0
```

`.github/workflows/release.yml` builds the five wheels and `provgate-web.tar.gz`, signs every file with Sigstore (keyless, through GitHub's OIDC token; produces `.sigstore.json` bundles) and generates SLSA level 3 build provenance with `slsa-framework/slsa-github-generator`. Verify a download:

```
python -m sigstore verify github --cert-identity "https://github.com/shAsh-cy/provenance-gate/.github/workflows/release.yml@refs/tags/v0.1.0" provgate-0.1.0-py3-none-any.whl
slsa-verifier verify-artifact --provenance-path multiple.intoto.jsonl --source-uri github.com/shAsh-cy/provenance-gate provgate-0.1.0-py3-none-any.whl
```

Never exercised.

## 4. Cloudflare static deploy

The site is static: `web/dist` with the security headers of `deploy/cloudflare/_headers`, served by Workers static assets on the free tier (`wrangler.jsonc`).

1. Create a Cloudflare API token with the "Edit Cloudflare Workers" template.
2. Add repository secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`, and the repository variable `DEPLOY_WEB` with the value `true`. Without the variable the deploy job is skipped.
3. Push to `main` or run the `deploy` workflow by hand. It builds the site, copies `_headers` into `web/dist` and runs `wrangler deploy --config wrangler.jsonc`.
4. Check the deployed headers: `curl -sI https://provenance-gate.<account>.workers.dev/ | grep -i content-security-policy`.

The Live view connects to a gateway on the visitor's own machine (`http://127.0.0.1:PORT`); add the deployed origin to the gateway's `http.allowed_origins` to use it from the deployed site. Never exercised.

## What has never been exercised

| Item | Status |
|---|---|
| `.github/workflows/ci.yml` | written, not exercised |
| `.github/workflows/release.yml` (Sigstore, SLSA) | written, not exercised |
| `.github/workflows/deploy.yml` and `wrangler.jsonc` | written, not exercised |
| Live view against a gateway from the deployed origin | written, exercised only from `vite preview` |
