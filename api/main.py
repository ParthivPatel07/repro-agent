"""
FastAPI surface over the pipeline. Submitting a bug kicks off a reproduction and
returns the result (reproduced/verified, evidence pointers, generated test path).

Run:  uvicorn api.main:app --port 8000
The reproduction is synchronous (Playwright drives a real browser), so the
endpoint runs it in a threadpool via a sync path operation.
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from engine.config import Config
from engine.pipeline import run_pipeline

app = FastAPI(title="repro-agent")


class BugRequest(BaseModel):
    target_url: str
    title: str
    description: str
    headless: bool = True


class ReproResponse(BaseModel):
    run_id: int
    reproduced: bool
    verified: bool
    confirmations: int
    attempts: int
    summary: str
    failing_entry: dict | None
    test_path: str | None
    run_dir: str


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.post("/reproduce", response_model=ReproResponse)
def reproduce_endpoint(req: BugRequest) -> ReproResponse:
    """Synchronous path operation: FastAPI runs it in a worker thread, so the
    blocking Playwright + model loop does not stall the event loop."""
    cfg = Config.load()
    if not cfg.anthropic_api_key:
        raise HTTPException(status_code=503, detail="ANTHROPIC_API_KEY not configured")
    try:
        result = run_pipeline(
            cfg=cfg,
            target_url=req.target_url,
            bug_title=req.title,
            bug_description=req.description,
            headless=req.headless,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(e))
    return ReproResponse(
        run_id=result.run_id,
        reproduced=result.reproduced,
        verified=result.verified,
        confirmations=result.confirmations,
        attempts=result.attempts,
        summary=result.summary,
        failing_entry=result.failing_entry,
        test_path=result.test_path,
        run_dir=result.run_dir,
    )
