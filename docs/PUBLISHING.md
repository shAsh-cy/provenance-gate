# Publishing

Written before the repository was pushed to GitHub: none of these steps had been run then. Each step lists what it exercises for the initial time.

## 1. Push to GitHub

```
gh repo create shAsh-cy/provenance-gate --public --source . --remote origin
git push -u origin main
```

Then, in the repository settings: enable private vulnerability reporting (SECURITY.md points to it), and protect `main` (require the `ci / check` status, linear history).

## 2. Initial CI run

Pushing `main` runs `.github/workflows/ci.yml`: `make sync`, Playwright's Chromium with its system dependencies, then `make check`; on pushes, also every other stage of `make full`, one job each. Not exercised when this was written. Expected differences from the build machine:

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

Not exercised when this was written.

## 4. Cloudflare static deploy

The site is static: `web/dist` with the security headers of `deploy/cloudflare/_headers`, served by Cloudflare Pages on the free tier. The page talks to its own origin only, so Live plays a recorded session there; the real one needs the console on your own machine.

1. Create a Cloudflare API token that may edit Cloudflare Pages and nothing else.
2. Add the repository secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`, and the repository variables `CLOUDFLARE_PROJECT_NAME` (`provenance-gate`) and `DEPLOY_WEB` (`true`). Without `DEPLOY_WEB` the deploy job is skipped.
3. Push to `main` or run the `deploy` workflow by hand. It builds the site, copies `_headers` into `web/dist`, creates the Pages project if it is missing and deploys.
4. Check the headers: `curl -sI https://<project>.pages.dev/ | grep -i content-security-policy`.

## What had not been exercised when this was written

| Item | Status |
|---|---|
| `.github/workflows/ci.yml` | written, not exercised on GitHub |
| `.github/workflows/release.yml` (Sigstore, SLSA) | written, not exercised on GitHub |
| `.github/workflows/deploy.yml` (Cloudflare Pages) | written, not exercised on GitHub; its install, build and copy commands were run locally |
