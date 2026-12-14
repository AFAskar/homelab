# MPMB storage recovery

Run a single reader. Each eligible host retains its own working copy under
`/var/lib/mpmb-reader/library`. The configured private Git branch supplies
the last synced sheets when a reader starts on a different host. The original
`mpmb-sheets` claim is retained for recovery. Do not delete it.

Autosave writes locally. Git sync starts after 15 seconds of inactivity and
can take longer while editing, during dialogs or when the remote is offline.
Before a planned move, use **Commit & Push**, verify the remote commit and
confirm the old reader has stopped. A replacement needs access to the remote,
a working cluster quorum and a schedulable Linux AMD64 node.

If startup reports a conflict, keep the affected reader stopped. Back up the
entire checkout including `.git` privately, compare local changes and history
with the remote, and reconcile on a separate branch before restarting.
Never reset a dirty checkout to recover service. Check for unsynced files on a
returning host and in the retained volume before retiring either copy.
