"""
Author: Core447
Year: 2024

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
any later version.

This programm comes with ABSOLUTELY NO WARRANTY!

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.
"""

from src.Signals.Signals import AppQuit, Signal

import weakref
import threading

from gi.repository import GLib

class SignalManager:
    def __init__(self):
        self.connected_signals: dict = {}
        self._lock = threading.RLock()

    def _make_entry(self, callback: callable):
        # Bound methods are held weakly so a connected callback does not keep its owner alive forever.
        # Plain functions, lambdas and partials are kept strongly (they would die at once otherwise).
        if getattr(callback, "__self__", None) is not None and getattr(callback, "__func__", None) is not None:
            try:
                return weakref.WeakMethod(callback)
            except TypeError:
                return callback
        return callback

    def connect_signal(self, signal: Signal, callback: callable) -> None:
        # Verify signal
        if not issubclass(signal, Signal):
            raise TypeError("signal_name must be of type Signal")
        
        # Verify callback
        if not callable(callback):
            raise TypeError("callback must be callable")
        
        entry = self._make_entry(callback)
        with self._lock:
            callbacks = self.connected_signals.setdefault(signal, [])
            # Drop callbacks whose owner is gone
            callbacks[:] = [c for c in callbacks if not (isinstance(c, weakref.WeakMethod) and c() is None)]
            # Don't connect the same callback twice
            if entry in callbacks:
                return
            callbacks.append(entry)

    def disconnect_signal(self, signal: Signal, callback: callable) -> None:
        entry = self._make_entry(callback)
        with self._lock:
            callbacks = self.connected_signals.get(signal)
            if callbacks is None:
                return
            callbacks[:] = [c for c in callbacks if c != entry]

    def trigger_signal(self, signal: Signal, *args, **kwargs) -> None:
        # Verify signal
        if not issubclass(signal, Signal):
            raise TypeError("signal must be of type Signal")
        
        live_callbacks = []
        with self._lock:
            callbacks = self.connected_signals.get(signal)
            if callbacks is not None:
                alive = []
                for entry in callbacks:
                    callback = entry() if isinstance(entry, weakref.WeakMethod) else entry
                    if callback is None:
                        continue
                    alive.append(entry)
                    live_callbacks.append(callback)
                callbacks[:] = alive

        for callback in live_callbacks:
            if signal == AppQuit:
                callback(*args, **kwargs)
            else:
                GLib.idle_add(callback, *args, **kwargs)
