"""CodeMode's provider readers, built into Faraday.

Moved from the owner's CodeMode widget (its app/model.py, app/providers.py and app/adapters/) so Faraday
reads each provider's allowance itself instead of asking a separate desktop program. Standard library only; `keyring`/`secretstorage` are used when installed and skipped when not.
The widget's window, tray, mascots and settings dialog stay in that repository.
"""
