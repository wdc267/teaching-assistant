from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.api.teacher_routes import router as teacher_router
from app.config import ensure_secure_settings, get_settings
from app.db.session import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 先做安全自检再碰数据库：默认密钥下不应该留下任何启动痕迹
    ensure_secure_settings(get_settings())
    await init_db()
    yield


app = FastAPI(title="教学智能体", version="0.2.0", lifespan=lifespan)
app.include_router(router)
app.include_router(teacher_router)

# 前端构建产物（vite build → backend/app/static），同源托管，免 CORS
_index = STATIC_DIR / "index.html"
_teacher_index = STATIC_DIR / "teacher.html"
if _index.exists():
    if (STATIC_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/teacher", include_in_schema=False)
    @app.get("/teacher/", include_in_schema=False)
    async def teacher_page():
        # 教师端是独立入口（Vite 多入口），不混进学生 SPA：
        # 状态机指标根本不该被打进学生端的 bundle。
        return FileResponse(_teacher_index if _teacher_index.exists() else _index)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        # 未命中的 API 路径必须返回 404，不能被 SPA 兜底成 index.html
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not_found")
        candidate = (STATIC_DIR / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(STATIC_DIR.resolve()):
            return FileResponse(candidate)
        return FileResponse(_index)
