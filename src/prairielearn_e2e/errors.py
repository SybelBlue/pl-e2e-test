"""Errors raised by the PrairieLearn end-to-end harness."""


class HarnessError(AssertionError):
    """A selected question violated the PrairieLearn lifecycle contract."""


class UnsupportedQuestion(HarnessError):
    """A selected question uses a format that this harness does not execute."""


class FileReferenceError(HarnessError):
    """A generated-file reference did not receive file data."""

    def __init__(self, message: str, *, file_hook_defined: bool) -> None:
        super().__init__(message)
        self.file_hook_defined = file_hook_defined
