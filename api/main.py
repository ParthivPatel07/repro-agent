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

from engine.claude import ClaudeClient, ClaudeError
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
    model: str
    usage: dict


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/model")
def model_status() -> dict:
    """Is the Claude backend usable? One cheap API call, no browser, no DB."""
    cfg = Config.load()
    try:
        info = ClaudeClient.from_config(cfg).preflight()
    except ClaudeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return {"ok": True, "model": info, "effort": cfg.effort,
            "thinking": "adaptive" if cfg.thinking else "off"}


@app.post("/reproduce", response_model=ReproResponse)
def reproduce_endpoint(req: BugRequest) -> ReproResponse:
    """Synchronous path operation: FastAPI runs it in a worker thread, so the
    blocking Playwright + model loop does not stall the event loop."""
    cfg = Config.load()
    try:
        result = run_pipeline(
            cfg=cfg,
            target_url=req.target_url,
            bug_title=req.title,
            bug_description=req.description,
            headless=req.headless,
        )
    except ClaudeError as e:
        # Credentials, model access, rate limits, refusals: the caller can act
        # on these, and they are not our fault — 503, not 500.
        raise HTTPException(status_code=503, detail=str(e))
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
        model=result.model,
        usage=result.usage,
    )
