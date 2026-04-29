from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.core.config import APP_NAME, STATIC_DIR
from app.core.security import issue_token, verify_password, verify_token
from app.db import db
from app.services.kg import service
from app.utils import uid, now


app = FastAPI(title=APP_NAME, version="1.0.0")


class LoginBody(BaseModel):
    username: str
    password: str


class WorkspaceBody(BaseModel):
    name: str
    description: str = ""


class SourceTextBody(BaseModel):
    title: str
    content: str
    source_type: str = "manual_text"
    reliability: float = 0.8


class PipelineBody(BaseModel):
    source_id: str


class PatchBody(BaseModel):
    ids: List[str]


class RollbackBody(BaseModel):
    version_id: str
    reason: str = ""


def current_user(authorization: str = Header(default="")) -> Dict[str, Any]:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    payload = verify_token(authorization[7:])
    if not payload:
        raise HTTPException(401, "invalid or expired token")
    user = db.one("SELECT * FROM user WHERE id=?", (payload["sub"],))
    if not user:
        raise HTTPException(401, "user not found")
    return user


@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


@app.post("/api/auth/login")
def login(body: LoginBody):
    user = db.one("SELECT * FROM user WHERE username=?", (body.username,))
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(401, "用户名或密码错误")
    token = issue_token(user["id"], user["username"], user["role"])
    return {"token": token, "user": {"id": user["id"], "username": user["username"], "role": user["role"]}}


@app.get("/api/health")
def health():
    return {"ok": True, "app": APP_NAME}


@app.post("/api/workspaces")
def create_workspace(body: WorkspaceBody, user=Depends(current_user)):
    return service.create_workspace(body.name, body.description, user["id"])


@app.get("/api/workspaces")
def list_workspaces(user=Depends(current_user)):
    return {"items": service.list_workspaces(user["id"])}


@app.get("/api/workspaces/{wid}/overview")
def overview(wid: str, user=Depends(current_user)):
    return service.overview(wid)


@app.post("/api/workspaces/{wid}/sources/text")
def add_text_source(wid: str, body: SourceTextBody, user=Depends(current_user)):
    return service.ingest_source(wid, body.title, body.source_type, body.content, body.reliability)


@app.post("/api/workspaces/{wid}/sources/upload")
async def upload_source(
    wid: str,
    title: str = Form(...),
    source_type: str = Form("uploaded_file"),
    reliability: float = Form(0.8),
    file: UploadFile = File(...),
    user=Depends(current_user)
):
    data = await file.read()
    content = decode_bytes(data)
    return service.ingest_source(wid, title or file.filename, source_type, content, reliability)


@app.get("/api/workspaces/{wid}/sources")
def list_sources(wid: str, user=Depends(current_user)):
    return {"items": service.list_sources(wid)}


@app.post("/api/workspaces/{wid}/sources/{source_id}/pipeline")
def run_pipeline(wid: str, source_id: str, user=Depends(current_user)):
    return service.run_pipeline(wid, source_id, user["id"])


@app.post("/api/workspaces/{wid}/sources/{source_id}/revoke")
def revoke_source(wid: str, source_id: str, user=Depends(current_user)):
    return service.revoke_source(wid, source_id, user["id"])


@app.post("/api/workspaces/{wid}/kg/import-old")
async def import_old_kg(
    wid: str,
    entities: Optional[UploadFile] = File(None),
    relations: Optional[UploadFile] = File(None),
    descriptions: Optional[UploadFile] = File(None),
    user=Depends(current_user)
):
    et = decode_bytes(await entities.read()) if entities else ""
    rt = decode_bytes(await relations.read()) if relations else ""
    dt = decode_bytes(await descriptions.read()) if descriptions else ""
    return service.import_old_kg(wid, et, rt, dt, user["id"])


@app.get("/api/workspaces/{wid}/claims")
def claims(wid: str, user=Depends(current_user)):
    return {"items": service.list_claims(wid)}


@app.get("/api/workspaces/{wid}/conflicts")
def conflicts(wid: str, user=Depends(current_user)):
    return {"items": service.list_conflicts(wid)}


@app.get("/api/workspaces/{wid}/patches")
def patches(wid: str, status: Optional[str] = None, user=Depends(current_user)):
    return {"items": service.list_patches(wid, status)}


@app.post("/api/workspaces/{wid}/patches/apply")
def apply_patches(wid: str, body: PatchBody, user=Depends(current_user)):
    return service.apply_patches(wid, body.ids, user["id"])


@app.post("/api/workspaces/{wid}/patches/reject")
def reject_patches(wid: str, body: PatchBody, user=Depends(current_user)):
    return service.reject_patches(wid, body.ids, user["id"])


@app.get("/api/workspaces/{wid}/versions")
def versions(wid: str, user=Depends(current_user)):
    return {"items": service.list_versions(wid)}


@app.post("/api/workspaces/{wid}/versions/rollback")
def rollback(wid: str, body: RollbackBody, user=Depends(current_user)):
    return service.rollback_to_version(wid, body.version_id, user["id"], body.reason)


@app.get("/api/workspaces/{wid}/quality")
def quality(wid: str, user=Depends(current_user)):
    return service.latest_quality(wid)


@app.post("/api/workspaces/{wid}/quality/recompute")
def recompute_quality(wid: str, user=Depends(current_user)):
    return service.generate_quality_report(wid)


@app.get("/api/workspaces/{wid}/graph")
def graph(wid: str, view: str = "current", user=Depends(current_user)):
    return service.graph(wid, view)


@app.get("/api/workspaces/{wid}/export/{kind}")
def export(wid: str, kind: str, user=Depends(current_user)):
    content_type, filename, data = service.export(wid, kind)
    return Response(
        content=data.encode("utf-8-sig") if content_type == "text/csv" else data.encode("utf-8"),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


def decode_bytes(data: bytes) -> str:
    for enc in ["utf-8-sig", "utf-8", "gbk", "gb18030"]:
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="ignore")
