import uuid

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_slot import PipelineSlot
from ferryman.slots import unused_slots


def _pipeline(session, tenant, strategy):
    sc = Connection(
        id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{uuid.uuid4()}", connector="postgres", is_source=True, config={}
    )
    dc = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"d-{uuid.uuid4()}",
        connector="postgres",
        is_destination=True,
        config={},
    )
    row = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"p-{uuid.uuid4()}",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="t",
        read_strategy=strategy,
        primary_key_columns=["id"],
        write_mode="MERGE",
        delete_strategy="IGNORE",
        schedule_type="MANUAL",
        status="ACTIVE",
    )
    for r in (sc, dc, row, PipelineSlot(pipeline_id=row.id)):
        session.add(r)
        session.flush()
    return row


def test_only_this_deployments_slots_that_nothing_reads(session, tenant):
    cdc = _pipeline(session, tenant, "CDC")
    paused = _pipeline(session, tenant, "CDC")
    paused.status = "PAUSED"
    left_cdc = _pipeline(session, tenant, "INCREMENTAL")
    deleted = uuid.uuid4()
    session.add(PipelineSlot(pipeline_id=deleted))
    session.commit()

    # A CDC pipeline keeps its slot, paused or not; a pipeline deleted or no longer CDC doesn't.
    # A slot of another deployment's pipeline is never named, since it isn't recorded here.
    assert unused_slots(session) == sorted([left_cdc.id.hex, deleted.hex])
    assert cdc.id.hex not in unused_slots(session) and paused.id.hex not in unused_slots(session)


def test_also_adds_pipelines_whose_slot_was_left_on_a_database(session, tenant):
    moved = _pipeline(session, tenant, "CDC")
    session.commit()

    assert unused_slots(session, also=[moved.id.hex]) == [moved.id.hex]
