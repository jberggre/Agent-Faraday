# The face

The owner's own engine, exported from the "Project Faraday — ASCII Nebula" app on 2026-11-30 and
kept unchanged. It is pure: no network, no DOM, no dependency.

`node tools/build_nebula.mjs` strips the types into `web/workbench/live/nebula/`. To update the art,
replace these files with a new export and run it; a test fails when the two differ.
