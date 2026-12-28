"""场景包只读接口：供前端动态读取场景配置、字段模板、立场与核查规则清单。"""

from __future__ import annotations

from fastapi import APIRouter

from . import packs

router = APIRouter(prefix="/api/packs", tags=["packs"])


@router.get("")
async def list_packs():
    items = packs.list_packs()
    return {
        "defaultPack": packs.DEFAULT_PACK_ID,
        "packs": [packs.pack_summary(item) for item in items],
        "errors": packs.pack_errors(),
    }


@router.get("/{pack_id}")
async def pack_detail(pack_id: str):
    pack = packs.get_pack(pack_id)
    return {"pack": packs.pack_detail(pack)}
