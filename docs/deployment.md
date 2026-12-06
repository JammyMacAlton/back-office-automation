# Deployment

- **Publish.** `publish_sync.py` copies the hub and bots to the shared drive and USB, writes publish stamps with SHA-256
  hashes, and records fleet heartbeats. Hashes are compared across the hub and every deployed copy after each change.
- **Install and auto-update.** `deployment/scripted-bots-installer/install_scripted_bots.py` installs the Scripted Bots
  package (chain, refresh bot) on another PC, rewrites per-user paths, and registers the scheduled tasks. A nightly
  auto-update pulls the latest published version from the network share; `check_auto_update.py` reports its state.
- **Rollback.** Agents take a dated backup before any edit and confirm hashes after it.
