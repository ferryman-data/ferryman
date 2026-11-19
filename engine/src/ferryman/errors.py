# A misconfigured pipeline: the run ends CONFIG_ERROR and is never retried.
class PipelineConfigError(Exception):
    pass


# A cloud refused a sign-in or couldn't be reached; its message is the cloud's reason.
class CloudError(Exception):
    pass


class SendError(Exception):
    def __init__(self, message: str, retry: bool, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry = retry
        # The receiver's Retry-After, in seconds, when it gave one with a 429 or 503.
        self.retry_after = retry_after


# A single sign-on that ends in no session. The code is all the sign-in page is told; the
# message is for the log.
class SsoRefused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
