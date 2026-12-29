from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.db.sqlite import (
    create_model,
    create_provider,
    delete_model,
    delete_provider,
    list_models,
    list_providers,
    set_default_model,
)

router = APIRouter(prefix="/api", tags=["llm-config"])


class ProviderCreateRequest(BaseModel):
    name: str
    base_url: str
    api_key: str


class ModelCreateRequest(BaseModel):
    provider_id: int
    model_name: str
    display_name: str = ""
    is_default: bool = False


@router.get("/providers")
def api_list_providers():
    return {"providers": list_providers()}


@router.post("/providers")
def api_create_provider(req: ProviderCreateRequest):
    name = req.name.strip()
    base_url = req.base_url.strip()
    api_key = req.api_key.strip()

    if not name or not base_url or not api_key:
        raise HTTPException(status_code=400, detail="名称、Base URL 和 API Key 均不能为空")
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Base URL 必须是合法的 http/https 地址")
    if not api_key.isascii():
        raise HTTPException(status_code=400, detail="API Key 必须为纯英文/数字 ASCII 字符")

    return create_provider(name, base_url, api_key)


@router.delete("/providers/{provider_id}")
def api_delete_provider(provider_id: int):
    if not delete_provider(provider_id):
        raise HTTPException(status_code=404, detail="provider not found")
    return {"deleted": True, "id": provider_id}


@router.get("/models")
def api_list_models():
    return {"models": list_models()}


@router.post("/models")
def api_create_model(req: ModelCreateRequest):
    model_name = req.model_name.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="model_name 不能为空")
    created = create_model(
        provider_id=req.provider_id,
        model_name=model_name,
        display_name=req.display_name.strip(),
        is_default=req.is_default,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="关联的供应商不存在")
    return created


@router.put("/models/{model_id}/default")
def api_set_default_model(model_id: int):
    if not set_default_model(model_id):
        raise HTTPException(status_code=404, detail="model not found")
    return {"ok": True, "default_model_id": model_id}


@router.delete("/models/{model_id}")
def api_delete_model(model_id: int):
    if not delete_model(model_id):
        raise HTTPException(status_code=404, detail="model not found")
    return {"deleted": True, "id": model_id}