"""FastAPI 入口：挂载路由、CORS、建表，并可选地托管前端构建产物。"""
import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from server.db import init_db
from server.routers import auth, holidays, invest, io, punch, state, benchmarks, pension_bases, bills

app = FastAPI(title="打工人仪表盘 API")

# 开发期前端在 Vite(5173) 跑，通过 proxy 访问 /api；生产可放开 origins 白名单
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()

app.include_router(auth.router)
app.include_router(state.router)
app.include_router(punch.router)
app.include_router(invest.router)
app.include_router(io.router)
app.include_router(holidays.router)
app.include_router(benchmarks.router)
app.include_router(pension_bases.router)
app.include_router(bills.router)


@app.get("/health")
def health():
    return {"ok": True}


# 生产：若 web/dist 存在则托管前端（SPA）。开发期可忽略。
_DIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "dist")
if os.path.isdir(_DIST):
    _DIST_ABS = os.path.abspath(_DIST)

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        """SPA 深链兜底：刷新 /bills、/assets 等页面时返回 index.html 而不是 404。

        - 真实存在的静态文件（/assets/xxx.js、favicon 等）原样返回；
        - /api 下的未知路径保持 404 语义，不伪装成页面；
        - 其余路径交给前端 BrowserRouter 解析。
        """
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        target = os.path.abspath(os.path.join(_DIST_ABS, full_path))
        if target.startswith(_DIST_ABS + os.sep) and os.path.isfile(target):
            return FileResponse(target)
        return FileResponse(os.path.join(_DIST_ABS, "index.html"))

    app.mount("/", StaticFiles(directory=_DIST, html=True), name="static")
