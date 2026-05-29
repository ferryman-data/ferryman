import logging

from dataroute.config import Settings
from dataroute.db.session import build_engine, build_session_factory
from dataroute.scheduler.service import SchedulerService
from dataroute.worker.signals import ShutdownFlag, install_signal_handler

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    engine = build_engine(settings.db_url)
    Session = build_session_factory(engine)
    shutdown = ShutdownFlag()
    install_signal_handler(shutdown)

    with Session() as session:
        svc = SchedulerService(
            session=session,
            stale_claim_threshold_seconds=settings.stale_claim_threshold_seconds,
        )
        log.info("Scheduler started. interval=%ds", settings.scheduler_interval_seconds)
        svc.run(interval_seconds=settings.scheduler_interval_seconds, shutdown=shutdown)

    log.info("Scheduler shut down cleanly.")


if __name__ == "__main__":
    main()
