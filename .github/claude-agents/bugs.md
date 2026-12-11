---
name: bugs
paths: backend/**, modules/**, agd_module_worker/**, frontend/js/**
max_turns: 30
---
Correctness only, in the Python backend, bundled modules and frontend JS. Flag: a coroutine called without await, or
blocking I/O (requests, subprocess.run, time.sleep, sync file or DB calls) inside async code; an asyncpg connection or
transaction not released on an error path; exceptions caught and dropped so a failure reads as success or as "none";
missing timeouts on httpx, subprocess, helm and kubectl calls; n8n API responses read with fields assumed present that
an n8n version can omit or return as null; pagination that reads one page only; off-by-one and time-zone mistakes in
usage, spend and sampling windows; races between the leader loop, schedulers and request handlers; and frontend
fetches whose errors leave the view stuck. Each finding needs the input that breaks it. Leave auth and tenancy to their
reviewers.
