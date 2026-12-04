import logging

from ferryman.config import Settings
from ferryman.connectors.registry import get_registry
from ferryman.db.session import build_engine, build_session_factory
from ferryman.enums import ProcessRole
from ferryman.logs import configure_logging, log_context
from ferryman.ops import OpsServer, Progress, database_reachable
from ferryman.processes import ProcessBeat
from ferryman.secrets import build_secret_resolver
from ferryman.worker.cleanup import startup_cleanup
from ferryman.worker.executor import RunExecutor
from ferryman.worker.service import BatchWorker
from ferryman.worker.signals import ShutdownFlag, install_signal_handler
from ferryman.worker.sql_steps import SqlStepExecutor

log = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_format)
    settings.warn_of_published_secrets()
    with log_context(worker_id=settings.worker_id):
        _run(settings)


def _run(settings: Settings) -> None:
    engine = build_engine(settings.db_url)
    Session = build_session_factory(engine)
    registry = get_registry()
    shutdown = ShutdownFlag()
    install_signal_handler(shutdown)
    # Silent for as long as the stale-claim sweep would take to give this worker's run to
    # another: by then it is dead to the queue either way.
    progress = Progress()
    ops = OpsServer(
        settings.ops_port,
        live=lambda: progress.fresh(settings.stale_claim_threshold_seconds),
        ready=database_reachable(engine),
    )
    ops.start()

    with Session() as session:
        log.info("Running startup cleanup for worker_id=%s", settings.worker_id)
        startup_cleanup(
            session,
            worker_id=settings.worker_id,
            grace_seconds=2 * settings.worker_heartbeat_seconds,
        )

        executor = RunExecutor(
            session=session,
            registry=registry,
            worker_id=settings.worker_id,
            batch_size=settings.batch_size,
            secret_resolver=build_secret_resolver(session, settings.secret_key),
            heartbeat_interval_seconds=settings.worker_heartbeat_seconds,
            shutdown=shutdown,
            progress=progress,
            run_timeout_seconds=settings.run_timeout_seconds,
            stale_claim_threshold_seconds=settings.stale_claim_threshold_seconds,
        )
        resolver = build_secret_resolver(session, settings.secret_key)
        sql_executor = SqlStepExecutor(
            session=session,
            registry=registry,
            secret_resolver=resolver,
            heartbeat_interval_seconds=settings.worker_heartbeat_seconds,
            shutdown=shutdown,
            progress=progress,
            run_timeout_seconds=settings.run_timeout_seconds,
        )
        beat = ProcessBeat(engine, ProcessRole.WORKER, settings.worker_id, settings.worker_heartbeat_seconds)
        worker = BatchWorker(
            session=session,
            executor=executor,
            worker_id=settings.worker_id,
            poll_interval_seconds=settings.worker_poll_interval_seconds,
            shutdown_flag=shutdown,
            progress=progress,
            sql_executor=sql_executor,
            process_id=beat.id,
        )
        beat.start()
        log.info("Worker started. worker_id=%s", settings.worker_id)
        worker.run()
        beat.stop()

    ops.stop()
    log.info("Worker shut down cleanly.")


if __name__ == "__main__":
    main()
