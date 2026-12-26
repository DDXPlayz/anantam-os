"""Who may touch the organisation's records: one task at a time, but nobody waits for someone else's AI (ADR-0023).

Everything that changes the records (messages, scheduled jobs, dashboard actions, AI results) used to run on one
thread, in order, so one slow AI answer held everybody up. Now a task "has the floor". Only one has it at a time, so
the records are still never changed by two at once. While a task waits for something slow outside, it steps aside
(`stepping_aside()`), the next task runs, and it gets the floor back before it goes on.

What that asks of the code: anything read before a `router.call` may have changed when it returns. Take a list() of
what you loop over, and look again at an item before acting on it.

One person's messages keep their order: tasks with the same key never overlap.
"""
from __future__ import annotations

import contextlib
import contextvars
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor

MAX_AT_ONCE = 24                     # one with the floor, the rest waiting for an answer from outside
_here = threading.local()            # .floor: the floor this thread's task is on; .stay: it must not step aside


class Floor(Executor):
    def __init__(self, at_once: int = MAX_AT_ONCE) -> None:
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=at_once, thread_name_prefix="aos")
        self._at_once, self._running = at_once, 0
        self._taken = False
        self._queue: deque[tuple[str | None, Callable, Future]] = deque()
        self._returning: deque[threading.Event] = deque()
        self._keys: set[str] = set()
        self._closed = False

    def submit(self, fn, /, *args, **kwargs) -> Future:
        return self.submit_for(None, fn, *args, **kwargs)

    def submit_for(self, key: str | None, fn, /, *args, **kwargs) -> Future:
        """Run it in its turn. Tasks with the same key run one after another, in the order they came."""
        context, future = contextvars.copy_context(), Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("the server is shutting down")
            self._queue.append((key, lambda: context.run(fn, *args, **kwargs), future))
            self._next()
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._lock:
            self._closed = True
            if cancel_futures:
                for _, _, f in self._queue:
                    f.cancel()
                self._queue.clear()
            left = [f for _, _, f in self._queue]
        if wait:
            for f in left:
                with contextlib.suppress(Exception):
                    f.exception()
            self._pool.shutdown(wait=True)

    # Called with the lock held.
    def _next(self) -> None:
        """Give a free floor to someone: first to a task whose answer came back, then to the next one waiting."""
        if self._taken:
            return
        if self._returning:
            self._taken = True
            self._returning.popleft().set()
            return
        if self._running >= self._at_once:
            return
        behind: set[str] = set()                        # one person's messages keep their order
        for i, (key, work, future) in enumerate(self._queue):
            if key is not None and (key in self._keys or key in behind):
                behind.add(key)
                continue
            del self._queue[i]
            self._taken = True
            self._running += 1
            if key is not None:
                self._keys.add(key)
            self._pool.submit(self._run, key, work, future)
            return

    def _run(self, key: str | None, work: Callable, future: Future) -> None:
        _here.floor, _here.stay = self, False
        result = error = None
        go = future.set_running_or_notify_cancel()
        try:
            if go:
                result = work()
        except BaseException as exc:  # noqa: BLE001 (it belongs to whoever waits for the result)
            error = exc
        finally:
            _here.floor = None
            with self._lock:
                self._taken = False
                self._running -= 1
                self._keys.discard(key)
                self._next()
        if go:
            future.set_exception(error) if error is not None else future.set_result(result)

    def _leave(self) -> None:
        with self._lock:
            self._taken = False
            self._next()

    def _come_back(self) -> None:
        turn = threading.Event()
        with self._lock:
            self._returning.append(turn)
            self._next()
        turn.wait()


@contextlib.contextmanager
def stepping_aside():
    """Around something slow that needs none of the records. Does nothing on a thread that hasn't got the floor."""
    floor = getattr(_here, "floor", None)
    if floor is None or _here.stay:
        yield
        return
    _here.floor = None                                  # nested use inside the wait does nothing
    floor._leave()
    try:
        yield
    finally:
        floor._come_back()
        _here.floor = floor


@contextlib.contextmanager
def staying():
    """Around steps that must not be split, even if they ask an AI something."""
    before = getattr(_here, "stay", False)
    _here.stay = True
    try:
        yield
    finally:
        _here.stay = before
