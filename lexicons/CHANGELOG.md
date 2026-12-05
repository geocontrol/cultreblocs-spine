# Changelog: com.cultureblocs lexicons

All notable changes to the lexicon package in this directory. The version is
in `VERSION`; each release is tagged `lexicons-vX.Y.Z` in this repository.

Versioning follows semver, read for schemas:

- **MAJOR**: a change that makes existing valid records invalid, or changes
  what a field means (removing or renaming a field, a new required field,
  narrowing a type, a tighter limit). ATProto lexicons should almost never do
  this; publish a new NSID instead.
- **MINOR**: a new NSID, a new optional field, a new def, a new `knownValues`
  entry, or a deprecation.
- **PATCH**: descriptions and documentation only; no change to what validates.

## [1.0.0] - 2026-12-05

First versioned release. Records the lexicons as they stood on `main` after
the 6 November 2026 change (commit 1847555), with no schema changes. Until
now the files were copied into other repos by hand; from this version,
consumers pin a tag and run `scripts/sync_lexicons.py` instead.

### Record types

| NSID | Key | Status |
|---|---|---|
| `com.cultureblocs.bead` | tid | current |
| `com.cultureblocs.annotation` | tid | current |
| `com.cultureblocs.strand` | tid | current |
| `com.cultureblocs.creative.profile` | `self` | current |
| `com.cultureblocs.creative.work` | tid | current |
| `com.cultureblocs.creative.connection` | tid | current |
| `com.cultureblocs.place.profile` | any | current |
| `com.cultureblocs.place.lineup` | tid | current |
| `com.cultureblocs.offer` | tid | current |
| `com.cultureblocs.venue.profile` | `self` | **deprecated**: use `place.profile` with `spaceTypes` including `venue` |
| `com.cultureblocs.venue.lineup` | tid | **deprecated**: use `place.lineup` (`venue` renamed `place`) |
| `com.cultureblocs.venue.listing` | tid | **deprecated** (retired 2026-08-05): publish `community.lexicon.calendar.event` |

Deprecated schemas stay in the package so existing records still resolve and
validate. Do not write new records with them.

### Shared definitions

`com.cultureblocs.defs`: `#ref` (facet-style reference), `#externalId`
(ISNI, ORCID, Wikidata, VIAF, MusicBrainz, ISRC, GSS, LAU and others),
`#areaRef` (a named area, never coordinates), `#placeRef`, `#imageRef`,
`#creditRef`, `#presentation` and the other defs in the file.
`#workRef` is **deprecated**: use `#ref` with type `work`.

### Vendored, not ours

Copied unchanged so records that use them validate. See
`community/README.md`. Do not edit them here.

- `community.lexicon.calendar.event`, `community.lexicon.calendar.rsvp`
- `community.lexicon.location.address`, `.fsq`, `.geo`, `.hthree`
- `com.atproto.repo.strongRef`

### History before versioning

- 2026-11-06: `place.profile`, `place.lineup`, `offer`, `defs#areaRef`,
  `gss`/`lau` external id schemes, `place` ref type, `creative.profile`
  `basedIn`/`activeIn`; `venue.profile` and `venue.lineup` deprecated.
- 2026-10-20: `creative.connection` gains the `curated` relationship.
- 2026-09-14: `defs#ref`, refs on bead, strand and annotation, bead
  presentation; `workRef` deprecated.
- 2026-08-18: `com.atproto.repo.strongRef` vendored so RSVPs validate.
- 2026-08-15: shared `defs#imageRef` with alt text and aspect ratio.
- 2026-08-12: images on `creative.work`.
- 2026-08-05: adopt `community.lexicon.calendar.event`; `venue.listing` retired.
- 2026-07-27: CreativeID (`creative.*`) and `venue.*` lexicons.
- 2026-07-17: first bead, annotation and strand lexicons.
