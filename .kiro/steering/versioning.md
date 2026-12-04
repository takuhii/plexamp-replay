# Versioning

The app version lives in one place: `__version__` in `replay/__init__.py`. Git tags are `v<version>`, and a tag
push publishes the Docker image (see `docs/releasing.md`).

## Always bump with the change

Whenever you commit a change that affects the shipped app (anything under `replay/`, `web/`, `Dockerfile`,
or `docker-compose.yml`), bump `__version__` **in the same commit**. Do not wait to be asked, and do not
leave it for a separate "release" commit. Changes that only touch docs, tests, `.scratch/`, or CI workflows
do not need a bump.

Before committing, read the current `__version__` and the latest tag (`git tag --sort=-v:refname | head -1`).
Never reuse a version that already has a tag: published tags are never moved. If the file is behind the latest
tag, bump from the tag.

## Which number (the usual cadence)

* **Patch (1.1.5 -> 1.1.6): the default.** Bug fixes, performance work, wording, small UI changes, and small
  additive features. This is how almost every release so far has gone.
* **Minor (1.1.x -> 1.2.0):** a clearly new capability users will notice and want to be told about, or a change
  that needs them to do something (new setting to review, data rebuild, changed defaults).
* **Major (1.x -> 2.0.0):** breaking changes to the `docker-compose.yml` layout, environment variables, or the
  stored data that need manual migration. Ask the user first.

If unsure between patch and minor, pick patch and mention the choice in the summary.

## What to say

State the new version in the commit message (`Release 1.1.6: ...`) and in the end-of-task summary. Committing
and tagging are separate: only create a commit when asked, and leave `git push` and `git tag` to the user,
since pushing a tag publishes the image. Give them the exact commands:

```bash
git push origin main
# wait for CI to go green, then:
git tag vX.Y.Z
git push origin vX.Y.Z
```

The release workflow refuses to publish if the tag does not match `__version__`.
