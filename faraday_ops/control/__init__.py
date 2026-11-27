"""The local, owner-only control API behind /admin.

The browser never talks to this service directly. Node authenticates the owner,
then connects to a mode-0600 Unix socket with a bearer token from
`~/.faraday/state/control.token`.
"""
