from fastapi import APIRouter, Depends

from dataroute.api.catalog import build_connectors, build_options
from dataroute.api.deps import current_principal
from dataroute.api.schemas import CatalogConnectorOut, CatalogOptionsOut
from dataroute.connectors.registry import get_registry

router = APIRouter()


@router.get(
    "/catalog/connectors", response_model=list[CatalogConnectorOut], response_model_exclude_none=True
)
def connectors(actor=Depends(current_principal)):
    return build_connectors(get_registry())


@router.get("/catalog/options", response_model=CatalogOptionsOut)
def options(actor=Depends(current_principal)):
    return build_options()
