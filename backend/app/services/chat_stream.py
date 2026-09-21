"""SSE transport with heartbeat, isolated progress and cancellation on disconnect."""
import asyncio
import json
from contextlib import suppress

from app.logger import logger
from app.services.progress import progress_sink


def encode_event(event, data):
    return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'


async def stream_chat(workflow, request, user_id):
    queue = asyncio.Queue()

    async def produce():
        token = progress_sink.set(lambda event: queue.put_nowait(('progress', event)))
        try:
            result = await workflow.run(request, user_id=user_id)
            queue.put_nowait(('result', result.model_dump(mode='json')))
        except Exception as exc:
            logger.bind(error_type=type(exc).__name__).warning('Streaming chat failed.')
            queue.put_nowait(('error', {'message': 'Unable to complete the response. Please try again.'}))
        finally:
            progress_sink.reset(token)

    task = asyncio.create_task(produce())
    try:
        yield encode_event('progress', {'stage': 'start', 'message': 'Preparing your request…'})
        while True:
            try:
                event, data = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                yield ': heartbeat\n\n'
                continue
            yield encode_event(event, data)
            if event in {'result', 'error'}:
                break
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
