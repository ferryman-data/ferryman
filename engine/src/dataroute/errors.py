class PipelineConfigError(Exception):
    """Raised when a pipeline is misconfigured and cannot run; non-retryable."""
