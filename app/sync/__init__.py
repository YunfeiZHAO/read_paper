"""Serverless sync: per-device change logs on dumb storage (Google Drive, a local folder).

See docs/sync-plan.md. Layers, bottom-up:

- :mod:`.hlc`      hybrid logical clock (orders changes across devices with skewed clocks)
- :mod:`.schema`   which tables/columns sync, how a row maps to its workspace ("scope")
- :mod:`.capture`  SQLite triggers that record local changes into ``sync_outbox``
- :mod:`.storage`  the storage interface + in-memory / local-folder implementations
- :mod:`.engine`   push / pull / merge / snapshot / compaction for one workspace
- :mod:`.drive`    Google Drive storage + OAuth
- :mod:`.service`  background scheduler wiring the engine to every linked workspace
"""
