# Public systemd units

These units are reference declarations for a stranger who checks out the project at
`~/faraday`.  Edit them with `systemctl --user edit UNIT` to change `WorkingDirectory`
or `ExecStart` if your checkout lives elsewhere.

The data directory is `~/.faraday/data` and must exist before any unit starts:

    mkdir -p ~/.faraday/data

The units are generated from the private tree by `tools/export_public.py`; the source
of truth for which daemons run is `daemons.json`.  The private tree keeps its own
machine-specific paths and is never modified by the public export.  The exported
faraday units are reference declarations only.
