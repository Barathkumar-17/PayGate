from fastapi import FastAPI

from app import config  # noqa: F401  fail at import when required configuration is missing

app = FastAPI(title="PayGate", version="1")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": "1"}
