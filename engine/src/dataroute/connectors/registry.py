import importlib
import pkgutil
from typing import Type

from dataroute.connectors.base import BaseDestination, BaseSource


class ConnectorRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, Type[BaseSource]] = {}
        self._destinations: dict[str, Type[BaseDestination]] = {}

    def register_source(self, cls: Type[BaseSource]) -> None:
        self._sources[cls.name] = cls

    def register_destination(self, cls: Type[BaseDestination]) -> None:
        self._destinations[cls.name] = cls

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
        """Discover connectors from built-in sources/ and destinations/ packages."""
        import dataroute.connectors.sources as sources_pkg
        import dataroute.connectors.destinations as destinations_pkg

        for pkg, base_cls, register in [
            (sources_pkg, BaseSource, self.register_source),
            (destinations_pkg, BaseDestination, self.register_destination),
        ]:
            for _, module_name, _ in pkgutil.iter_modules(pkg.__path__):
                module = importlib.import_module(f"{pkg.__name__}.{module_name}")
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
        _registry = ConnectorRegistry()
        _registry.autodiscover()
    return _registry
