"""Request-local, public progress notifications; never include model reasoning or drafts."""
from contextvars import ContextVar
from collections.abc import Callable


progress_sink: ContextVar[Callable[[dict], None] | None] = ContextVar('progress_sink', default=None)


def report_progress(stage: str, message: str) -> None:
    sink = progress_sink.get()
    if sink is not None:
        sink({'stage': stage, 'message': message})
