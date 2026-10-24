import logging

from dataroute.config import Settings
from dataroute.db.session import build_engine, build_session_factory
from dataroute.logs import configure_logging
from dataroute.ops import OpsServer, Progress, database_reachable
from dataroute.scheduler.service import SchedulerService
from dataroute.worker.signals import ShutdownFlag, install_signal_handler

log = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_format)
    engine = build_engine(settings.db_url)
    Session = build_session_factory(engine)
    shutdown = ShutdownFlag()
    install_signal_handler(shutdown)
    progress = Progress()
    ops = OpsServer(
        settings.ops_port,
        live=lambda: progress.fresh(settings.stale_claim_threshold_seconds),
        ready=database_reachable(engine),
    )
    ops.start()

    with Session() as session:
        svc = SchedulerService(
            session=session,
            stale_claim_threshold_seconds=settings.stale_claim_threshold_seconds,
            run_retention_days=settings.run_retention_days,
            audit_retention_days=settings.audit_retention_days,
        )
        log.info("Scheduler started. interval=%ds", settings.scheduler_interval_seconds)
        svc.run(
            interval_seconds=settings.scheduler_interval_seconds,
            shutdown=shutdown,
            progress=progress,
        )

    ops.stop()
    log.info("Scheduler shut down cleanly.")


if __name__ == "__main__":
    main()
