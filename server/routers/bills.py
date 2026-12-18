"""账单分类接口：上传账单 → 服务端小模型推理 → 用完即删。"""
import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from server import bills
from server.auth import get_current_user
from server.models import User

router = APIRouter(prefix="/api/bills", tags=["bills"])


@router.post("/analyze")
async def analyze(
    file: UploadFile = File(...),
    platform: str = Form("支付宝"),
    user: User = Depends(get_current_user),
):
    if platform not in ("支付宝", "微信"):
        raise HTTPException(status_code=400, detail="platform 只能是 支付宝 或 微信")
    data = await file.read()
    # 临时目录在请求结束（含异常）时立即删除；bills.temp_dir 另做 TTL 兜底清理
    d = bills.temp_dir()
    try:
        bills.Path(d, "input").write_bytes(data)
        return bills.analyze(data, platform)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        shutil.rmtree(d, ignore_errors=True)


@router.post("/cleanup")
def cleanup(user: User = Depends(get_current_user)):
    """手动/定时触发残留临时目录清理，返回删除数量。"""
    return {"removed": bills.cleanup()}
