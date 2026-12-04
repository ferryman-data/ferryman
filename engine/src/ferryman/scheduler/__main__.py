import logging
import socket

from ferryman.alerts import AlertDispatcher, channel_url_resolver
from ferryman.config import Settings
from ferryman.db.session import build_engine, build_session_factory
from ferryman.enums import ProcessRole
from ferryman.logs import configure_logging
from ferryman.ops import OpsServer, Progress, database_reachable
from ferryman.processes import ProcessBeat
from ferryman.scheduler.service import SchedulerService
from ferryman.secrets import build_fernet
from ferryman.worker.signals import ShutdownFlag, install_signal_handler

log = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_format)
    settings.warn_of_published_secrets()
    # Built once, so a malformed FERRYMAN_SECRET_KEY stops the scheduler at startup.
    fernet = build_fernet(settings.secret_key)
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
    # Alerts are sent from here, one dispatcher per scheduler; replicas share the outbox
    # through leases. A channel's URL is in the secrets table, so the scheduler needs
    # FERRYMAN_SECRET_KEY like the API and the worker.
    dispatcher = AlertDispatcher(
        Session,
        lambda session: channel_url_resolver(session, fernet),
        settings.public_url,
    )
    dispatcher.start()

    with Session() as session:
        svc = SchedulerService(
            session=session,
            stale_claim_threshold_seconds=settings.stale_claim_threshold_seconds,
            run_retention_days=settings.run_retention_days,
            job_waiting_alert_seconds=settings.job_waiting_alert_seconds,
            audit_retention_days=settings.audit_retention_days,
            # A heartbeat is at most half the threshold (Settings), so each live worker beats
            # once in this time.
            sweep_grace_seconds=settings.stale_claim_threshold_seconds / 2,
        )
        # At the scheduler's own pace, so the row's last tick is never older than a tick or two.
        beat = ProcessBeat(
            engine,
            ProcessRole.SCHEDULER,
            socket.gethostname(),
            min(settings.scheduler_interval_seconds, settings.worker_heartbeat_seconds),
            state=svc.state,
        )
        beat.start()
        log.info("Scheduler started. interval=%ds", settings.scheduler_interval_seconds)
        svc.run(
            interval_seconds=settings.scheduler_interval_seconds,
            shutdown=shutdown,
            progress=progress,
        )
        beat.stop()

    dispatcher.stop()
    ops.stop()
    log.info("Scheduler shut down cleanly.")


if __name__ == "__main__":
    main()
