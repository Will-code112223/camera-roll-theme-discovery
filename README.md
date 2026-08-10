# Camera Roll Theme Discovery

A local-first desktop web prototype for helping a student notice possible personal themes in their camera roll and reflections. It produces hypotheses and evidence maps, never an essay, an admissions score, or an identity verdict.

## What it does

1. On macOS, can connect to the user's Apple Photos library after an explicit in-app consent. It reads a small local batch at a time, retains reduced thumbnails for the full-roll skim, and immediately removes temporary rendered copies. It also supports a chosen photo folder or a hand-picked set of photos.
2. Asks whether it may use location before it reads GPS. If allowed, it converts the coordinate to an approximate city with an offline lookup and immediately discards the coordinate.
3. For a full-roll choice, offers an explicit opt-in thumbnail skim: compact contact sheets go to Anthropic's configured skim model and return only broad observable signals. Detailed per-photo analysis stays separately opt-in and capped.
4. Creates temporal, city-level, and locally computed annotation-text subject clusters. It never performs face recognition, face clustering, face embeddings, identity matching, or inferred relationship labels.
5. Finds recurrence, time-course, and gentle negative-space signals. It asks five concrete, non-repeating scene questions: reconstruction, overlooked detail, expectation, change over time, and contradiction. A skipped prompt is replaced and never used as evidence.
6. Unlocks 5–8 theme hypotheses after five answered scene questions, and only when each hypothesis has three supporting photos from at least two time periods, one supporting reflection, and contradictory evidence.
7. Places hypotheses on evidence strength × distinctiveness. The student’s significance, meaningful-growth, and “is this mine?” inputs change what they explore first in the browser; the backend never calculates or presents a single “answer” score.

## Setup

You need Python 3.11+, Node 20+, and pnpm 11+ (`corepack enable` can install the pinned pnpm version supplied in `frontend/package.json`). Python 3.12 is also supported.

```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
cd frontend && pnpm install && cd ..
```

Add an API key to `.env`:

```dotenv
ANTHROPIC_API_KEY=your_key_here
```

Then run both local processes together:

```bash
make dev
```

Open `http://localhost:5173`.

The app will still ingest and ask deterministic grounded questions without an API key. Vision annotation and generated theme hypotheses need the key; subject clustering runs locally on annotation text.

## Privacy choices

- The app stores its working photos, thumbnails, annotations, clusters, reflections, and hypotheses in one local SQLite database at `backend/data/camera_roll.db`. Original files in a selected folder or Apple Photos library are never changed.
- The database stores re-encoded working JPEGs (maximum 1800 px), not the source’s EXIF. This makes separately runnable annotation possible without retaining original EXIF or asking the student to select the folder again.
- The only intentionally separate file is `backend/data/outbound_audit.jsonl`, required for readable API-call auditing. It records timestamp, operation, model, response status, count, and a one-way request fingerprint—not prompts, photo paths, image bytes, GPS, annotations, or reflections.
- Clicking **Delete my local data** removes both of those app files. It does not delete the student’s original photos.
- Raw GPS is never persisted and never sent to Anthropic or a location service. The city lookup uses the bundled `reverse-geocoder` dataset locally.
- The Apple Photos connection uses macOS's local Photos scripting interface. It does not upload Photos files, persist absolute Photos-library paths, or request face/identity data. For a full-roll import it exports a small temporary batch of rendered images, creates reduced local thumbnails, and removes that temporary batch immediately.
- A full-roll thumbnail skim is opt-in. It sends compact contact sheets—not original photos or full working copies—directly to Anthropic and records the call in the local audit. Detailed visual analysis separately sends reduced working copies only for the student-selected, capped batch. Neither is a cloud photo-library upload. Before a real minor-facing deployment, obtain appropriate consent and review Anthropic’s current privacy and data-retention controls.

## Model configuration

The default models are in `.env.example` and can be changed without code changes:

- `ANTHROPIC_MODEL` (default: `claude-sonnet-4-6`) for observable per-photo annotations, interview questions, and theme hypotheses
- `ANTHROPIC_SKIM_MODEL` (default: `claude-haiku-4-5-20251001`) for low-resolution contact-sheet skims

The Anthropic calls use Structured Outputs (JSON Schema) and defensively validate the evidence constraints after each model response. Subject vectors are local TF-IDF vectors, not model embeddings. If a response uses a banned abstract virtue, lacks a concrete evidence noun, omits a contradiction, lacks density, or tries to produce too many common readings, it is rejected and retried once rather than being shown as a result.

## Pipeline endpoints

Every stage writes to SQLite and can be rerun without repeating earlier completed stages:

- `POST /api/ingest` — local ingest and EXIF/city handling
- `GET /api/apple-photos/status`, `POST /api/apple-photos/ingest` — explicit, local macOS Apple Photos connection
- `POST /api/stages/skim` — compact-contact-sheet, observable full-roll feedback
- `POST /api/stages/annotate` — observable vision annotations, cached per photo
- `POST /api/stages/cluster` — temporal, city-level, annotation-embedding clusters
- `POST /api/stages/patterns` — recurrence, time-course, negative space
- `GET|POST /api/interview/*` — adaptive one-at-a-time reflection
- `POST /api/stages/themes` — evidence-dense hypotheses and less-common rereads
- `GET /api/audit` — readable local metadata-only outbound-call audit
- `GET /api/export/{id}.md` — evidence map plus questions-only writing prompts
- `DELETE /api/data` — deletes the local database and audit log

## Checks

After installing dependencies:

```bash
make check
```

This compiles the backend and builds the React interface.
