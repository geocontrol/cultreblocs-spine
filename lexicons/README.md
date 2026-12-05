# Lexicons: the com.cultureblocs package

This directory is the **one source of truth** for the `com.cultureblocs.*`
ATProto lexicons, plus the community lexicons vendored beside them. Other
repositories do not copy it by hand: they pin a version and sync it.

| File | What it is |
|---|---|
| `VERSION` | The package version, semver `X.Y.Z` |
| `CHANGELOG.md` | What changed in each version, and what is deprecated |
| `manifest.json` | Every lexicon file with its sha256, and the version |
| `com/`, `community/` | The lexicons. Path matches `id` |

## Changing a lexicon

1. Edit or add the JSON under `com/cultureblocs/`. Never edit `community/`
   or `com/atproto/` (vendored; see `community/README.md`).
2. Bump `VERSION` (see the semver rules at the top of `CHANGELOG.md`: new
   optional field or NSID = minor, description only = patch, anything that
   breaks existing records = major, which means a new NSID instead).
3. Add a `## [X.Y.Z] - YYYY-MM-DD` section to `CHANGELOG.md`.
4. Rebuild and check:

       python scripts/lexicons.py build-manifest
       python scripts/lexicons.py check

   CI runs `check` on every pull request that touches `lexicons/`.
5. After the pull request is merged, tag the merge commit and push the tag:

       git tag lexicons-vX.Y.Z <merge-sha> && git push origin lexicons-vX.Y.Z

## Using the lexicons in another repo

Copy `scripts/sync_lexicons.py` from this repo into the consumer's
`scripts/` once (standard-library Python 3.9+, no install). Add a
`lexicons.lock` at the consumer's root:

    {
      "repo": "geocontrol/cultureblocs-string",
      "ref": "lexicons-v1.0.0",
      "path": "lexicons",
      "dest": "lexicons",
      "version": "1.0.0"
    }

`ref` is a tag (preferred) or a full commit sha. Add `"index": "index.json"`
if a browser app needs a list of the files (it cannot list a directory).

    python scripts/sync_lexicons.py          # write dest from the pinned ref
    python scripts/sync_lexicons.py --check  # CI: exit 1 if dest has drifted

The script downloads the ref from `codeload.github.com`, checks every file
against `manifest.json` before writing anything, and makes `dest` hold
exactly the package (stray files there are removed). To upgrade, change
`ref` (and `version`), run the sync, read the CHANGELOG, and commit the
lock and the files together. Never edit the synced copy: change it here.

Current consumers: cultureblocs-site, cultureblocs-loom (`app/vendor/lexicons`),
culture-catalogue.
