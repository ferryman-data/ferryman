from fastapi import APIRouter, Depends

from dataroute.api.catalog import build_connectors, build_options
from dataroute.api.deps import current_user
from dataroute.connectors.registry import get_registry

router = APIRouter()


@router.get("/catalog/connectors")
def connectors(user=Depends(current_user)) -> list[dict]:
    return build_connectors(get_registry())


@router.get("/catalog/options")
def options(user=Depends(current_user)) -> dict:
    return build_options()
