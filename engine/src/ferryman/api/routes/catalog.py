from fastapi import APIRouter, Depends

from ferryman.api.catalog import build_connectors, build_options
from ferryman.api.deps import current_principal
from ferryman.api.principal import Principal
from ferryman.api.schemas import CatalogConnectorOut, CatalogOptionsOut
from ferryman.connectors.registry import get_registry

router = APIRouter()


@router.get("/catalog/connectors", response_model=list[CatalogConnectorOut], response_model_exclude_none=True)
def connectors(actor: Principal = Depends(current_principal)):
    return build_connectors(get_registry())


@router.get("/catalog/options", response_model=CatalogOptionsOut)
def options(actor: Principal = Depends(current_principal)):
    return build_options()
