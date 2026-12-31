"""
FastAPI 应用入口
"""

import os
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.lifespan import lifespan
from app.api.routers.query_router import query_router
from app.core.context import request_id_ctx_var

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

app = FastAPI(lifespan=lifespan)

# 前后端分离部署时允许的前端来源，默认只放开本地开发端
cors_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-Error"],
)

app.include_router(query_router)

# 挂载静态文件目录，保留原生页面作为降级入口
app.mount("/static", StaticFiles(directory="static"), name="static")

# React 构建产物：资源目录单独挂载，页面由下方路由返回
if (FRONTEND_DIST / "assets").is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=FRONTEND_DIST / "assets"),
        name="assets",
    )


@app.get("/health")
async def health():
    """健康检查，供探针与本地启动验证使用"""
    return {"status": "ok", "service": "shopkeeper-agent"}


@app.get("/")
async def root():
    """根路径优先返回 React 产物，未构建时回退到原生页面"""
    if (FRONTEND_DIST / "index.html").is_file():
        return FileResponse(FRONTEND_DIST / "index.html")
    return RedirectResponse(url="/static/index.html")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    """SPA fallback：非接口路径统一交给前端路由处理"""
    if full_path.startswith(("api/", "static/", "docs", "openapi.json", "redoc")):
        raise HTTPException(status_code=404)
    target = (FRONTEND_DIST / full_path).resolve()
    if not target.is_relative_to(FRONTEND_DIST.resolve()):
        raise HTTPException(status_code=404)
    if full_path and target.is_file():
        return FileResponse(target)
    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    raise HTTPException(status_code=404)


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    request_id = uuid.uuid4()
    request_id_ctx_var.set(request_id)
    response = await call_next(request)
    return response
