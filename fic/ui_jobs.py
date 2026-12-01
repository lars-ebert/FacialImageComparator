"""Begrenzte Aufträge und Zustellung der Ergebnisse im Qt-Thread."""

import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from PySide6.QtCore import QObject, Signal, Slot

from .ui_text import T


class Jobs(QObject):
    arrived = Signal(int, object, object)
    activity = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._io = ThreadPoolExecutor(max_workers=3, thread_name_prefix="fic-io")
        self._native = None
        self._running = {}
        self._futures = {}
        self._keys = {}
        self._waiting = {}
        self._sequence = 0
        self.arrived.connect(self._deliver)

    def run(self, func, args, *, done, failed, native=False, key=None):
        spec = (func, args, done, failed, native, key)
        if key is not None and key in self._keys:
            self._waiting[key] = spec
            return
        if len(self._running) >= 16:
            failed(RuntimeError(T["queue_full"]))
            return
        self._sequence += 1
        serial = self._sequence
        if native and self._native is None:
            self._native = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
        try:
            future = (self._native if native else self._io).submit(func, *args)
        except BrokenProcessPool as error:
            self._reset_native()
            failed(error)
            return
        self._running[serial] = (*spec, self._native if native else None)
        self._futures[serial] = future
        if key is not None:
            self._keys[key] = serial
        self.activity.emit(len(self._running))
        future.add_done_callback(lambda result: self._result(serial, result))

    def _result(self, serial, future):
        try:
            value, error = future.result(), None
        except Exception as problem:
            value, error = None, problem
        self.arrived.emit(serial, value, error)

    @Slot(int, object, object)
    def _deliver(self, serial, value, error):
        func, args, done, failed, native, key, pool = self._running.pop(serial)
        self._futures.pop(serial, None)
        if isinstance(error, BrokenProcessPool) and self._native is pool:
            self._reset_native()
        self._keys.pop(key, None)
        waiting = self._waiting.pop(key, None)
        if waiting is None:
            if error is None:
                done(value)
            else:
                failed(error)
        else:
            func, args, done, failed, native, key = waiting
            self.run(func, args, done=done, failed=failed, native=native, key=key)
        self.activity.emit(len(self._running))

    def _reset_native(self):
        if self._native is not None:
            self._native.shutdown(wait=False, cancel_futures=True)
            self._native = None

    @property
    def active(self):
        return len(self._running)

    def close(self):
        self.cancel_pending()
        self._io.shutdown(wait=True, cancel_futures=True)
        if self._native is not None:
            self._native.shutdown(wait=True, cancel_futures=True)
            self._native = None

    def cancel_pending(self):
        self._waiting.clear()
        for future in tuple(self._futures.values()):
            future.cancel()
