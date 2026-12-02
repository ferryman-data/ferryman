import sqlalchemy as sa


def newest_first(runs):
    # The one order "the latest run" is read in, for pipeline runs and job runs alike: when the
    # database's clock queued it, then its id, so two readers never disagree on a tie.
    return runs.queued_at.desc(), runs.id.desc()


def latest(runs, *where, columns=()):
    # The newest run matching, as one row: the whole run, or only the columns named.
    return sa.select(*(columns or (runs,))).where(*where).order_by(*newest_first(runs)).limit(1)


def latest_of_each(runs, owned_by, owner, *also):
    # The id of each owner row's newest run (a pipeline's, a job's), for a query across owners:
    # one index probe per owner, never a ranking of the run history (#273).
    return latest(runs, owned_by == owner.id, *also, columns=(runs.id,)).correlate(owner).scalar_subquery()
