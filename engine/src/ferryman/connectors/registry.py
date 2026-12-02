import importlib
import logging
import pkgutil
from typing import Any, cast

from prometheus_client import Gauge

from ferryman.connectors.base import BaseDestination, BaseSource

log = logging.getLogger(__name__)

IMPORT_FAILURES = Gauge(
    "ferryman_connector_import_failures",
    "Connector modules this process could not import; their connectors are missing from it.",
)


def _register(registered: dict, cls) -> None:
    # A class seen again (any module that imports it) is fine; a second class under the
    # same name would silently replace the first.
    existing = registered.get(cls.name)
    if existing is not None and existing is not cls:
        raise ValueError(f"Connector name {cls.name!r} is used by both {existing.__qualname__} and {cls.__qualname__}")
    registered[cls.name] = cls


class ConnectorRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, type[BaseSource]] = {}
        self._destinations: dict[str, type[BaseDestination]] = {}
        # Module ("sources.azure_sql") -> the error's line, for each one autodiscover skipped.
        self.failed: dict[str, str] = {}

    def register_source(self, cls: type[BaseSource]) -> None:
        _register(self._sources, cls)

    def register_destination(self, cls: type[BaseDestination]) -> None:
        _register(self._destinations, cls)

    def source_type(self, name: str) -> type[BaseSource]:
        # The connector's class, for what it declares (its schemas, what it supports): read
        # before an instance is made, since an instance is made with settings checked against it.
        if name not in self._sources:
            raise KeyError(f"Source connector not found: {name}{self._failed_note()}")
        return self._sources[name]

    def destination_type(self, name: str) -> type[BaseDestination]:
        if name not in self._destinations:
            raise KeyError(f"Destination connector not found: {name}{self._failed_note()}")
        return self._destinations[name]

    def get_source(self, name: str, **settings) -> BaseSource:
        # settings: what a pipeline gives the source (BaseSource.__init__), already checked.
        return self.source_type(name)(**settings)

    def get_destination(self, name: str, **settings) -> BaseDestination:
        return self.destination_type(name)(**settings)

    def _failed_note(self) -> str:
        # A module that failed to import left only a log line at startup, and every run of its
        # pipelines then failed as "not found" with nothing pointing at why (#334). A module's
        # name isn't its connector's, so every skipped module is named.
        if not self.failed:
            return ""
        modules = "; ".join(f"{module} ({error})" for module, error in sorted(self.failed.items()))
        return f". Connector modules that failed to load in this process: {modules}"

    def list_sources(self) -> list[str]:
        return list(self._sources.keys())

    def list_destinations(self) -> list[str]:
        return list(self._destinations.keys())

    def autodiscover(self) -> None:
        import ferryman.connectors.destinations as destinations_pkg
        import ferryman.connectors.sources as sources_pkg

        for pkg, base_cls, register in [
            (sources_pkg, BaseSource, self.register_source),
            (destinations_pkg, BaseDestination, self.register_destination),
        ]:
            for _, module_name, _ in pkgutil.iter_modules(pkg.__path__):
                try:
                    module = importlib.import_module(f"{pkg.__name__}.{module_name}")
                except Exception as exc:
                    # One broken connector must not take the catalog and every run with it.
                    log.exception("Skipping connector module %s: import failed", module_name)
                    # By package too: sources and destinations each have a postgres module.
                    failed = f"{pkg.__name__.rsplit('.', 1)[-1]}.{module_name}"
                    self.failed[failed] = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]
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
                        cast(Any, register)(attr)
        IMPORT_FAILURES.set(len(self.failed))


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
