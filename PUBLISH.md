# Publish this repository once

Recommended repository: **joshbgosh10592/yealink-pnp-manager**. This directory is the public source package; publish only its contents, not its parent workspace, earlier site-specific package, or local runtime files.

## 1. Create and push the source

Create an empty GitHub repository with that name. From this extracted directory on your workstation:

```sh
python3 tools/check_public.py
git init -b main
git add .
git diff --cached --stat
git diff --cached
git commit -m "Initial passive-first Yealink PnP manager"
git remote add origin https://github.com/joshbgosh10592/yealink-pnp-manager.git
git push -u origin main
```

Review the staged files before committing. The hygiene check catches runtime artifacts, private IP literals and some credential formats; it cannot certify that arbitrary future files are safe. The public package intentionally includes your public GitHub handle/repository name. It contains no actual church MAC, IP, domain, phone config, login credential or database.

Enable GitHub's available secret scanning/push protection and dependency alerts. `.gitignore` helps prevent accidental additions; it cannot remove secrets already committed. If a real credential is ever committed, rotate it and clean the history before making the repository public.

No license has been selected on your behalf. Add a license of your choosing before advertising the project as open source; a public repository by itself does not grant a general reuse license.

## 2. Publish the first image

Wait for the main-branch test job to pass. Then:

```sh
git tag v0.2.0
git push origin v0.2.0
```

The workflow tests the source and builds `linux/arm64` and `linux/amd64`, publishing:

```text
ghcr.io/joshbgosh10592/yealink-pnp-manager:v0.2.0
```

It uses the repository's built-in `GITHUB_TOKEN`; no personal access token is embedded in the source. Repository/organization policies must allow Actions and package publishing. Once the package exists, check its GHCR settings and explicitly make the package **public** if you want anonymous installation. Repository visibility and package visibility are separate settings. Wait for the complete build to pass before using the install command.

For a private package, authenticate Docker on the Pi using your normal secure credential workflow first. Do not put a token in the installer command or repository.

GitHub workflow action versions are referenced by release tags and maintained by Dependabot. For tighter supply-chain controls, review and pin those actions to immutable commit SHAs under your repository's policy. The deployed image itself is pinned to the digest resolved during installation, so a moved tag cannot silently change an existing running deployment.

## 3. Install and release updates

Use the one-command installation in README.md. The Pi does not build the application: GitHub builds it once, and the Pi downloads the image matching its architecture.

For subsequent releases, push reviewed changes, let tests pass, then create a new stable `vX.Y.Z` tag. Publish release notes describing any schema or installer changes. Never reuse a published tag. The installed update command updates the application image, not its own host-side script; changes to the installer/updater require reviewing the new tagged source and replacing the installed script deliberately.

The updater takes a stopped database snapshot but does not promise arbitrary schema downgrade compatibility. Restore the database snapshot together with its matching image when rolling back.

The workflow follows [GitHub's container publishing pattern](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images) and [Docker's multi-platform build guidance](https://docs.docker.com/build/ci/github-actions/multi-platform/).

## Compose-native releases

Version v0.3.0 introduces environment-only configuration and the Compose template. Stable tag builds now publish `latest` in addition to their version. Do not move existing version tags. Publish increasing releases; an old-tag rebuild also moves `latest`. CI validates Compose, builds a Linux image and checks non-root first startup and persistent authentication before the multi-architecture release build.
