import importlib
import logging
import pkgutil
from typing import Type

from dataroute.connectors.base import BaseDestination, BaseSource

log = logging.getLogger(__name__)


def _register(registered: dict, cls) -> None:
    # A class seen again (any module that imports it) is fine; a second class under the
    # same name would silently replace the first.
    existing = registered.get(cls.name)
    if existing is not None and existing is not cls:
        raise ValueError(
            f"Connector name {cls.name!r} is used by both {existing.__qualname__} "
            f"and {cls.__qualname__}"
        )
    registered[cls.name] = cls


class ConnectorRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, Type[BaseSource]] = {}
        self._destinations: dict[str, Type[BaseDestination]] = {}

    def register_source(self, cls: Type[BaseSource]) -> None:
        _register(self._sources, cls)

    def register_destination(self, cls: Type[BaseDestination]) -> None:
        _register(self._destinations, cls)

    def get_source(self, name: str) -> BaseSource:
        if name not in self._sources:
            raise KeyError(f"Source connector not found: {name}")
        return self._sources[name]()

    def get_destination(self, name: str) -> BaseDestination:
        if name not in self._destinations:
            raise KeyError(f"Destination connector not found: {name}")
        return self._destinations[name]()

    def list_sources(self) -> list[str]:
        return list(self._sources.keys())

    def list_destinations(self) -> list[str]:
        return list(self._destinations.keys())

    def autodiscover(self) -> None:
        import dataroute.connectors.sources as sources_pkg
        import dataroute.connectors.destinations as destinations_pkg

        for pkg, base_cls, register in [
            (sources_pkg, BaseSource, self.register_source),
            (destinations_pkg, BaseDestination, self.register_destination),
        ]:
            for _, module_name, _ in pkgutil.iter_modules(pkg.__path__):
                try:
                    module = importlib.import_module(f"{pkg.__name__}.{module_name}")
                except Exception:
                    # One broken connector must not take the catalog and every run with it.
                    log.exception("Skipping connector module %s: import failed", module_name)
                    continue
                for attr_name in dir(module):
                    attr = getattr(module, attr_name)
                    if (
                        isinstance(attr, type)
                        and issubclass(attr, base_cls)
                        and attr is not base_cls
                        and hasattr(attr, "name")
                        and not getattr(attr, "__abstractmethods__", None)
                    ):
                        register(attr)


_registry: ConnectorRegistry | None = None


def get_registry() -> ConnectorRegistry:
    global _registry
    if _registry is None:
        # Published only once discovery succeeds: assigned first, a name clash (autodiscover
        # raises) left a half-populated registry cached, and every later call returned it
        # silently with connectors missing and the cause never raised again.
        registry = ConnectorRegistry()
        registry.autodiscover()
        _registry = registry
    return _registry
