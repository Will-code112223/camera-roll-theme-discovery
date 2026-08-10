from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .database import init_db
from .pipeline import (
    apple_photos_status,
    PipelineError,
    annotate_pending,
    answer_question,
    cluster_photos,
    export_markdown,
    extract_patterns,
    generate_themes,
    image_blob,
    ingest_uploads,
    ingest_apple_photos,
    list_clusters,
    next_question,
    read_audit,
    set_activity_list,
    skim_camera_roll,
    summary,
    themes_with_evidence,
    update_weighting,
    wipe_all,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Camera Roll Theme Discovery", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ActivityList(BaseModel):
    activities: list[str] = Field(default_factory=list, max_length=30)


class ReflectionAnswer(BaseModel):
    answer: str = ""
    skipped_reason: str | None = None


class ThemeWeighting(BaseModel):
    significance: int = Field(ge=1, le=5)
    growth_meaningful: int = Field(ge=1, le=5)
    is_mine: bool


def guarded(call):
    try:
        return call()
    except PipelineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/summary")
def get_summary():
    return summary()


@app.post("/api/ingest")
async def ingest(
    files: Annotated[list[UploadFile], File(description="Selected local camera-roll photos")],
    use_location: Annotated[bool, Form()],
    source_mode: Annotated[str, Form()] = "selection",
):
    # Images pass from the browser to this localhost process and are re-encoded without EXIF.
    return guarded(lambda: ingest_uploads(files, use_location, source_mode))


@app.get("/api/apple-photos/status")
def apple_photos_connection_status():
    return guarded(apple_photos_status)


@app.post("/api/apple-photos/ingest")
def apple_photos_ingest(use_location: Annotated[bool, Form()]):
    return guarded(lambda: ingest_apple_photos(use_location))


@app.post("/api/stages/skim")
def skim():
    """Low-resolution, full-roll visual pass. Detailed photo analysis remains separately opt-in."""
    return guarded(skim_camera_roll)


@app.post("/api/stages/annotate")
def annotate(limit: int = 100, all_remaining: bool = False):
    """Default to a bounded, time-spread batch so a full roll cannot spend credits by accident."""
    bounded_limit = min(max(limit, 1), 500)
    return guarded(lambda: annotate_pending(None if all_remaining else bounded_limit))


@app.post("/api/stages/cluster")
def cluster():
    return guarded(cluster_photos)


@app.post("/api/stages/patterns")
def patterns():
    return guarded(extract_patterns)


@app.get("/api/clusters")
def clusters():
    return list_clusters()


@app.post("/api/activities")
def activities(body: ActivityList):
    return {"activities": set_activity_list(body.activities)}


@app.get("/api/interview/next")
def interview_next():
    return guarded(next_question)


@app.post("/api/interview/answer")
def interview_answer(body: ReflectionAnswer):
    return guarded(lambda: answer_question(body.answer, body.skipped_reason))


@app.post("/api/stages/themes")
def themes_generate():
    return guarded(generate_themes)


@app.get("/api/themes")
def themes():
    return themes_with_evidence()


@app.put("/api/themes/{theme_id}/weighting")
def theme_weighting(theme_id: int, body: ThemeWeighting):
    guarded(lambda: update_weighting(theme_id, body.significance, body.growth_meaningful, body.is_mine))
    return {"ok": True}


@app.get("/api/photos/{photo_id}/thumbnail")
def photo_thumbnail(photo_id: int):
    content = image_blob(photo_id, thumbnail=True)
    if not content:
        raise HTTPException(status_code=404, detail="Photo not found")
    return Response(content, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/audit")
def audit():
    return Response(read_audit(), media_type="application/x-ndjson; charset=utf-8")


@app.get("/api/export/{theme_id}.md")
def theme_export(theme_id: int):
    return Response(
        guarded(lambda: export_markdown(theme_id)),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="camera-roll-evidence-map-{theme_id}.md"'},
    )


@app.delete("/api/data")
def delete_all():
    wipe_all()
    return {"ok": True, "message": "All Camera Roll Theme Discovery data and the local audit log were deleted. Your original photos were not touched."}
