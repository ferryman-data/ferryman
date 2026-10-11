# A misconfigured pipeline: the run ends CONFIG_ERROR and is never retried.
class PipelineConfigError(Exception):
    pass
