"""Background threads: what one is built on, and who keeps it until it ends.

Everything here that waits on a network or on another program does it on a
thread of its own, and the same two things go wrong with every one of them. An
exception that leaves the work takes the answer with it, so whatever was raised
while waiting stays raised. And a thread dropped too early takes the process
down, while one never dropped is kept until the window closes. `Worker` settles
the first, `Crew` the second.
"""

from __future__ import annotations

import threading
import traceback

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .config import Config
from .net import Cancelled as FetchCancelled
from .net import Throttle
from .process import Cancelled as ProcessCancelled


class Worker(QThread):
    """What every background worker here is built on.

    Qt aborts the whole process if a running QThread is destroyed, so every
    worker has to be stoppable, and the bridge cancels and waits for all of
    them on the way out. Each worker used to declare its own cancel event and
    its own cancel method, and twice a worker reached the person using the
    application with an attribute its constructor had never set. What they all
    need is here, once, so a new worker cannot forget it.
    """

    # What it was asked for, for whoever has to tell two of a kind apart.
    about: object = None

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """Ask the work to stop. Honoured at the next check, and by every
        subprocess and request underneath through the same event."""
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @staticmethod
    def _throttle_for(cfg: Config, slots: int = 1) -> Throttle:
        """A throttle sized for one worker, with the configured gap."""
        return Throttle(slots, cfg.min_request_interval_s)

    # The work stopped on an exception nobody expected. Carries the
    # exception's name and message, so the window can say what happened and
    # put down whatever flag it raised while it waited.
    crashed = Signal(str)

    def broke(self, said: str) -> None:
        """What an exception nobody expected is turned into. A worker whose
        owner already listens for a failure says it as one."""
        self.crashed.emit(said)

    def run(self) -> None:
        """Do the work, and never let an exception leave the thread.

        An exception that escapes a QThread's run ends the thread quietly.
        No signal the worker promised is emitted, so a flag the window raised
        while it waited stays raised for the rest of the session, and the
        only trace is a traceback on a terminal nobody is watching. A poll
        died that way once and the window never refreshed again. So every
        worker does its work in `work`, and this is the one place an
        unexpected exception is caught, printed, and turned into a signal.

        A cancel is not a failure and says nothing. The database connection
        this thread opened belongs to this thread, so it is closed here on
        every way out rather than by each worker on each of its exits.
        """
        try:
            self.work()
        except (FetchCancelled, ProcessCancelled):
            pass
        except Exception as exc:
            traceback.print_exc()
            self.broke(f"{type(exc).__name__}: {exc}")
        finally:
            db = getattr(self, "_db", None)
            if db is not None:
                db.close()

    def work(self) -> None:
        raise NotImplementedError(f"{type(self).__name__} defines no work")


class Crew(QObject):
    """The threads one object has started, each under what it is there for.

    Qt aborts the process when a running QThread is destroyed, so a thread told
    to stop is held on to until it has, and one that has ended is handed back
    to Qt rather than kept for as long as the window is open. Its owner names
    the job and never holds the thread itself, which is what used to leave a
    deleted one within reach.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._held: list[tuple[str, QThread]] = []
        self._closed = False

    def start(self, job: str, thread: QThread) -> bool:
        """Start one, unless everything is being shut down."""
        if self._closed:
            return False
        self._held.append((job, thread))
        thread.finished.connect(self._sweep)
        thread.start()
        return True

    def on(self, job: str) -> list[QThread]:
        """The ones still at that job. One told to stop is no longer."""
        return [thread for doing, thread in self._held if doing == job and thread.isRunning()]

    def asking(self, job: str, key: str) -> bool:
        """Whether one is already at that job for this very thing."""
        return any(thread.key == key for thread in self.on(job))

    def cancel(self, job: str) -> None:
        """Stop whatever is at that job. It leaves the job at once and is
        still waited for."""
        for place, (doing, thread) in enumerate(self._held):
            if doing == job:
                self._held[place] = ("", thread)
                if thread.isRunning():
                    thread.cancel()

    @Slot()
    def _sweep(self) -> None:
        ended = [thread for _job, thread in self._held if not thread.isRunning()]
        self._held = [(job, thread) for job, thread in self._held if thread.isRunning()]
        for thread in ended:
            thread.deleteLater()

    def shutdown(self, timeout_ms: int = 5000) -> None:
        """Cancelled first and waited for after, so they stop side by side.

        Every one held is waited for and none is asked whether it runs, which
        is already no while a thread is still ending.
        """
        self._closed = True
        held = [thread for _job, thread in self._held]
        for thread in held:
            thread.cancel()
        for thread in held:
            thread.wait(timeout_ms)
