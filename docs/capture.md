### `docs/capture.md`

```markdown
# `src/capture.py` — Neko Capture to MDS (Design Notes)

This module connects to a **Neko** headless browser session, captures **episodes** of interaction (screens + actions), and writes them as **MDS shards** using MosaicML Streaming. Data can stream straight to **S3-compatible** object storage.

---

## Objectives

- **Reliable episode capture** from a Neko session (WebRTC/WS control plane).
- **Episode-as-record** storage in **MDS** (one record per trajectory), enabling **random window sampling** in training (mirrors common large-scale pipelines).
- **12-factor**: configuration via environment, stateless worker, logs to stdout, externalized storage, safe shutdown.

---

## High-Level Flow

1. **Connect** to Neko’s signaling WebSocket (`/api/ws` behind the server’s API surface) and request video; fall back to WS frames if lite mode is used. (Neko v3 exposes WS/WebRTC for sessions & control.)
2. **Collect** an episode:
   - Per step: current **screen frame** (downscaled RGB) + **action** (type, normalized coords, text payload/keys, timestamps).
   - Append to an in-memory **frame table** (2-D array: `T × F` numeric features) plus a small `meta` dict (session/run ids, screen size, etc.).
3. **Write** one **MDS record** per episode with:
   - `frame_table` (bytes): e.g., `np.save` of `float32` table to bytes.
   - `meta_json` (str): JSON metadata for the episode.
   - (optional) `frames_pack` (bytes): compact pack of step screenshots (e.g., WebP bundle or npz) for offline viz/debug.
   Uses `MDSWriter(compression='zstd', size_limit='128MB')`.
4. **Upload** to **S3/S3-compatible** by setting `remote="s3://bucket/prefix"` on the writer. Provide creds via environment; for MinIO/R2 set `S3_ENDPOINT_URL`.

---

## Record Format (Episode-as-Record)

Column schema (example):

| column        | type   | contents                                           |
|---------------|--------|----------------------------------------------------|
| `frame_table` | bytes  | NPY/NPZ: shape `[T, F]` (`float32`)                |
| `meta_json`   | str    | JSON: `{run_id, session_id, screen_w, screen_h, ...}` |
| `frames_pack` | bytes  | optional: packed step images (WebP/NPZ/tar)       |

Why this shape?
- **MDS** wants a dict per record; big binary blobs go in `bytes`, small fields in `str`/scalars—straight from the format’s design.
- **Random window sampling** later is trivial: load the record, pick a `seq_len` window from `[0..T)`. (General StreamingDataset pattern. )

---

## S3 / R2 / MinIO Setup

Environment (12-factor):

```bash
export CAPTURE_REMOTE="s3://my-bucket/ui-trajs"
export CAPTURE_LOCAL="data/mds/train"     # local staging/cache
export AWS_ACCESS_KEY_ID=...
export AWS_SECRET_ACCESS_KEY=...
export AWS_DEFAULT_REGION=us-east-1
# For S3-compatible storage:
export S3_ENDPOINT_URL="https://<endpoint>"    # e.g., R2/MinIO

S3_ENDPOINT_URL is the official way to redirect Streaming’s S3 client to non-AWS providers.

⸻

Writer Configuration
	•	Compression: zstd (fast decode for training).
	•	Shard size: size_limit="64MB"–"256MB"; tune for your infra. (General MDS guidance. )
	•	Integrity: hashes="sha1" to guard against partial uploads/corruption.
	•	Remote upload: pass remote="s3://..." to MDSWriter—shards are uploaded as they close.

⸻

Reader Configuration (Training)

from streaming import StreamingDataset
ds = StreamingDataset(
  remote=os.getenv("CAPTURE_REMOTE"),
  local=os.getenv("CAPTURE_LOCAL", "data/cache/ui-trajs"),
  shuffle=True, shuffle_seed=1337
)

Streaming guarantees deterministic shuffling/resume across workers—no bespoke offset bookkeeping required.

⸻

12-Factor Design Checklist
	•	Config via env: URLs, credentials, shard sizes, compression, toggles. (No baked-in paths.)
	•	Stateless: no local DB; local directory is a disposable cache/staging area.
	•	Logs: stdout/stderr (structured if possible) for aggregation.
	•	Disposability: SIGTERM triggers a graceful “close shard → upload → exit”.
	•	Backing services: object storage treated as an attached resource—swap via env (AWS S3 ↔ MinIO/R2).

⸻

Failure Semantics
	•	If the network blips mid-episode, the writer still has a consistent local shard; on next run, it resumes and continues uploading closed shards to remote. (Streaming/MDS is designed for resumable production pipelines.)

⸻

Neko Integration Notes
	•	Neko v3 exposes a WebSocket signaling path and a WebRTC media plane; your capture connects, requests video, and listens for size changes/events (screen, control) during a session.
	•	You don’t need the full HTTP API for basic capture; /api/ws is sufficient for frames + input echo, while REST is handy for auth/token fetch in headless deployments.
