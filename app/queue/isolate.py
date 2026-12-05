"""Run a job in a short-lived child process, so all its memory returns to the OS when it ends."""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
from typing import Any, Callable

from app.memory import peak_rss_mb

logger = logging.getLogger(__name__)

POLL_SECONDS = 0.2
EXIT_SECONDS = 10  # allowed for a child that has answered to exit


class ChildFailed(RuntimeError):
    pass


async def run_in_child(target: Callable[..., Any], *args: Any, timeout: float) -> Any:
    """Return what target(*args) returned in a new process. Target, args and result must pickle."""
    context = multiprocessing.get_context("spawn")  # a fork would copy the event loop and its threads
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(send, target, args), daemon=True)
    answered = False
    try:
        process.start()
        send.close()
        deadline = asyncio.get_running_loop().time() + timeout
        # A closed pipe also polls true, so a child that died is noticed here.
        while not _readable(receive):
            if not process.is_alive() and not _readable(receive):
                break
            if asyncio.get_running_loop().time() > deadline:
                raise ChildFailed(f"Job process timed out after {timeout:g}s.")
            await asyncio.sleep(POLL_SECONDS)
        try:
            ok, value = await asyncio.to_thread(receive.recv)
        except (EOFError, OSError):
            await asyncio.to_thread(process.join, EXIT_SECONDS)
            raise ChildFailed(f"Job process died with exit code {process.exitcode}.") from None
        answered = True
        if not ok:
            raise ChildFailed(value)
        return value
    finally:
        if process.pid is not None:
            if answered:
                await asyncio.to_thread(process.join, EXIT_SECONDS)
            if process.is_alive():
                process.kill()
            process.join()
            process.close()
        receive.close()


def _readable(receive) -> bool:
    try:
        return receive.poll()
    except OSError:  # Windows says a dead child's pipe is broken; recv then reports it
        return True


def _child(send, target: Callable[..., Any], args: tuple) -> None:
    from app.logging_config import setup_logging

    setup_logging()
    try:
        answer = (True, target(*args))
    except BaseException as exc:
        logger.exception("Job process failed.")
        answer = (False, f"{type(exc).__name__}: {exc}"[:2000])
    logger.info("Job process peak memory rss_mb=%s", peak_rss_mb())
    send.send(answer)
    send.close()


def sync_in_child(settings, payload: dict) -> None:
    """One source sync with its own database engine and Gemini client."""
    asyncio.run(_sync(settings, payload))


async def _sync(settings, payload: dict) -> None:
    from app.db.session import make_engine, make_session_factory
    from app.knowledge.sync import sync_customer
    from app.llm.gemini_client import GeminiClient

    customer_id = str(payload.get("customer_id") or "")
    if not customer_id:
        raise RuntimeError("Knowledge sync needs a company.")
    engine = make_engine(settings)
    try:
        async with make_session_factory(engine)() as session:
            await sync_customer(session, settings, GeminiClient(settings), customer_id, payload.get("source") or None)
    finally:
        await engine.dispose()
