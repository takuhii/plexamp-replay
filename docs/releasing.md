# Releasing
Images are built and published by GitHub Actions to the GitHub Container Registry (GHCR) at `ghcr.io/takuhii/replay-music`. Nothing needs installing locally and no secrets need adding: the workflow signs in with the repository's built-in `GITHUB_TOKEN`.

The image path is filled in automatically from the repository owner (`github.repository_owner`), so `<owner>` is simply your GitHub username, here `takuhii`. It only appears as text in the README and `docker-compose.yml`.

## The first release
1. **Push the code.**
   ```bash
   git push -u origin main
   ```
   The `CI` workflow runs the tests and checks the Docker image builds. Wait for it to go green (repository → Actions).

2. **Check the version.** `replay/__init__.py` has `__version__ = "1.0.0"`. Keep it in step with the tag.

3. **Tag and push.** Tags starting with `v` trigger the `Release image` workflow.
   ```bash
   git tag v1.0.0
   git push origin v1.0.0
   ```
   It builds for `linux/amd64`, `linux/arm64` and `linux/arm/v7` (the arm builds run under emulation, so expect about 10 to 20 minutes the first time) and pushes these tags: `1.0.0`, `1.0` and `latest`.

4. **Make the package public (once).** A package created by a workflow starts **private**, so nobody else can pull it until you change that:
   GitHub → your profile → **Packages** → `replay-music` → **Package settings** → **Change visibility** → **Public**. Optionally use **Connect repository** there to link it to this repo.

5. **Test it** from any machine:
   ```bash
   docker pull ghcr.io/takuhii/replay-music:latest
   ```

## Later releases
Bump `__version__` in the same commit as the change (patch for fixes and small features, minor for a clearly new capability), push, then tag the new version (`v1.0.1`, `v1.1.0`, ...) and push the tag. The release workflow stops with an error if the tag and `__version__` disagree, so a mislabelled image can't be published. `latest` always moves to the newest tag. Users update with `docker compose pull && docker compose up -d`.

## If the release workflow fails
* **"denied" / permission error when pushing:** repository → Settings → Actions → General → Workflow permissions: allow read and write. (The workflow already requests `packages: write`.)
* **Only one architecture is needed:** edit `platforms:` in `.github/workflows/release.yml`.
* **Nothing happened after tagging:** the tag must match `v*.*.*` and be pushed (`git push origin v1.0.0`).