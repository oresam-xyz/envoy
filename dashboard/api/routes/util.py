import subprocess
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()

_ALLOWED_SCHEMES = {"http", "https"}


class OpenUrlRequest(BaseModel):
    url: str


@router.post("/open-in-chrome")
def open_in_chrome(body: OpenUrlRequest):
    parsed = urlparse(body.url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise HTTPException(status_code=400, detail="Only http/https URLs are allowed")
    for binary in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"):
        try:
            subprocess.Popen([binary, "--no-profile-error-dialogs", body.url])
            return {"ok": True}
        except FileNotFoundError:
            continue
    raise HTTPException(status_code=500, detail="Chrome not found")
