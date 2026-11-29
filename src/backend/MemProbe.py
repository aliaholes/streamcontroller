"""
Author: Alia Holes (memory probe added to StreamController, not written by the upstream author)
Year: 2026

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
any later version.

This programm comes with ABSOLUTELY NO WARRANTY!

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

Opt-in memory probe for hunting slow leaks. Off by default.

Turn it on by starting the app with the environment variable
    STREAMCONTROLLER_MEMPROBE=1
Any other value, or the variable being unset, means nothing here runs.
For the flatpak:
    flatpak run --env=STREAMCONTROLLER_MEMPROBE=1 com.core447.StreamController

Optional: STREAMCONTROLLER_MEMPROBE_SECS=<seconds between samples>, default 1800.
Optional: STREAMCONTROLLER_MEMPROBE_WARMUP=<seconds before the first (baseline) sample>, default 600,
so plugins, decks and the window have loaded before the baseline is taken.

When on, tracemalloc is started (25 frames) and a daemon thread appends one
block per interval to <data dir>/memprobe.log. The first block is the
baseline; every later block is compared against it. A block shows:
    - UTC time
    - process RSS (VmRSS from /proc/self/status, Linux only)
    - gc.get_count(), the number of gc-tracked objects, the thread count
    - the top 25 source lines by memory growth since the baseline
      (size diff, allocation count diff, file:line)
    - the top 15 object types by count, with the change since the baseline
    - the top 15 object types by growth since the baseline

A leak shows up as the same file:line or the same type growing block after
block. tracemalloc only sees memory allocated by Python after the probe
started; if RSS grows while the tracemalloc total stays flat, the growth is
in native code (GTK, Pillow, ...) and not in Python objects.

tracemalloc slows the app down and uses memory itself, so do not leave the
probe on for normal use. The log is kept below ~20 MB: past that it is
renamed to memprobe.log.1 (one old copy) and a fresh log is started.

Stdlib only. Nothing in here raises into the app.
"""
import os
import threading

ENV_ENABLE = "STREAMCONTROLLER_MEMPROBE"
ENV_SECS = "STREAMCONTROLLER_MEMPROBE_SECS"
DEFAULT_SECS = 1800
ENV_WARMUP = "STREAMCONTROLLER_MEMPROBE_WARMUP"
DEFAULT_WARMUP = 600
TRACEMALLOC_FRAMES = 25
TOP_LINES = 25
TOP_TYPES = 15
LOG_NAME = "memprobe.log"
MAX_LOG_BYTES = 20 * 1024 * 1024

_started = False
_start_lock = threading.Lock()


def is_enabled() -> bool:
    return os.environ.get(ENV_ENABLE) == "1"


def start(data_path: str = None) -> bool:
    """
    Starts the probe if STREAMCONTROLLER_MEMPROBE=1, otherwise does nothing.
    Returns True if the probe thread was started by this call.
    """
    global _started
    try:
        if not is_enabled():
            return False
        with _start_lock:
            if _started:
                return False
            _started = True

        log_path = os.path.join(_resolve_data_path(data_path), LOG_NAME)
        interval = _read_interval()

        import tracemalloc
        if not tracemalloc.is_tracing():
            tracemalloc.start(TRACEMALLOC_FRAMES)

        thread = threading.Thread(target=_run, args=(log_path, interval),
                                  name="mem_probe", daemon=True)
        thread.start()
        return True
    except Exception as e:
        _report_error(data_path, "start", e)
        return False


def _resolve_data_path(data_path: str) -> str:
    if data_path:
        return data_path
    # Same default as globals.DATA_PATH, then the non-flatpak location
    flatpak_path = os.path.join(os.path.expanduser("~"), ".var", "app", "com.core447.StreamController", "data")
    if os.path.isdir(flatpak_path):
        return flatpak_path
    return os.path.join(os.path.expanduser("~"), ".local", "share", "StreamController")


def _read_interval() -> float:
    try:
        secs = float(os.environ.get(ENV_SECS, DEFAULT_SECS))
    except (TypeError, ValueError):
        return DEFAULT_SECS
    if not secs > 0:
        return DEFAULT_SECS
    return max(secs, 1.0)


def _read_warmup() -> float:
    try:
        secs = float(os.environ.get(ENV_WARMUP, DEFAULT_WARMUP))
    except (TypeError, ValueError):
        return DEFAULT_WARMUP
    if not secs >= 0:
        return DEFAULT_WARMUP
    return secs


def _report_error(data_path, where: str, error: BaseException) -> None:
    try:
        import traceback
        log_path = os.path.join(_resolve_data_path(data_path), LOG_NAME)
        text = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        _append(log_path, f"=== memprobe error in {where} at {_utc_now()} ===\n{text}\n")
    except Exception:
        pass


def _utc_now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _append(log_path: str, text: str) -> None:
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    try:
        if os.path.getsize(log_path) > MAX_LOG_BYTES:
            os.replace(log_path, log_path + ".1")
    except OSError:
        pass
    with open(log_path, "a", encoding="utf-8", errors="replace") as f:
        f.write(text)


def _read_rss() -> str:
    try:
        with open("/proc/self/status", "r") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return " ".join(line.split()[1:])
    except Exception:
        pass
    return None


def _count_types() -> tuple[int, dict]:
    import gc
    from collections import Counter
    objects = gc.get_objects()
    try:
        total = len(objects)
        by_type = Counter(map(type, objects))
    finally:
        del objects
    counts = {}
    for t, n in by_type.items():
        name = f"{getattr(t, '__module__', '?')}.{getattr(t, '__qualname__', repr(t))}"
        counts[name] = counts.get(name, 0) + n
    return total, counts


def _take_snapshot():
    import tracemalloc
    if not tracemalloc.is_tracing():
        return None
    snapshot = tracemalloc.take_snapshot()
    return snapshot.filter_traces((
        tracemalloc.Filter(False, tracemalloc.__file__),
        tracemalloc.Filter(False, __file__),
    ))


def _format_size(size: int) -> str:
    sign = "-" if size < 0 else "+"
    size = abs(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{sign}{size:.1f} {unit}"
        size /= 1024


def _sample(state: dict) -> str:
    import gc
    lines = [f"=== memprobe sample {state['n']} at {_utc_now()} (pid {os.getpid()}) ==="]

    rss = _read_rss()
    if rss is not None:
        lines.append(f"rss: {rss}")

    total_objects, type_counts = _count_types()
    lines.append(f"gc.get_count(): {gc.get_count()}")
    lines.append(f"len(gc.get_objects()): {total_objects}")
    lines.append(f"threading.active_count(): {threading.active_count()}")

    snapshot = _take_snapshot()
    if snapshot is None:
        lines.append("tracemalloc is not tracing, no allocation statistics")
    else:
        try:
            import tracemalloc
            current, peak = tracemalloc.get_traced_memory()
            lines.append(f"tracemalloc traced: current {current / 1048576:.1f} MiB, peak {peak / 1048576:.1f} MiB")
        except Exception:
            pass
        if state["first_snapshot"] is None:
            state["first_snapshot"] = snapshot
            lines.append("tracemalloc: baseline snapshot taken, later samples are diffed against this one")
        else:
            stats = snapshot.compare_to(state["first_snapshot"], "lineno")
            stats.sort(key=lambda s: s.size_diff, reverse=True)
            lines.append(f"top {TOP_LINES} lines by size growth since baseline (size_diff, count_diff, file:line):")
            for stat in stats[:TOP_LINES]:
                frame = stat.traceback[0]
                lines.append(f"  {_format_size(stat.size_diff):>12}  {stat.count_diff:+9d}  {frame.filename}:{frame.lineno}")
        del snapshot

    first_types = state["first_types"]
    if first_types is None:
        state["first_types"] = first_types = type_counts
    lines.append(f"top {TOP_TYPES} object types by count (type -> count, diff since baseline):")
    for name, count in sorted(type_counts.items(), key=lambda i: i[1], reverse=True)[:TOP_TYPES]:
        lines.append(f"  {count:9d}  {count - first_types.get(name, 0):+9d}  {name}")
    if first_types is not type_counts:
        growth = [(name, count - first_types.get(name, 0)) for name, count in type_counts.items()]
        growth.sort(key=lambda i: i[1], reverse=True)
        lines.append(f"top {TOP_TYPES} object types by growth since baseline (type -> diff, count):")
        for name, diff in growth[:TOP_TYPES]:
            if diff <= 0:
                break
            lines.append(f"  {diff:+9d}  {type_counts[name]:9d}  {name}")

    lines.append("")
    return "\n".join(lines) + "\n"


def _run(log_path: str, interval: float) -> None:
    state = {"n": 0, "first_snapshot": None, "first_types": None}
    stop = threading.Event()  # never set, only used as an interruptible sleep
    try:
        _append(log_path, f"=== memprobe started at {_utc_now()}, interval {interval:g}s, "
                          f"tracemalloc frames {TRACEMALLOC_FRAMES}, baseline after {_read_warmup():g}s warmup ===\n")
    except Exception:
        pass
    try:
        stop.wait(_read_warmup())  # let plugins, decks and the window load before the baseline sample
    except Exception:
        return
    while True:
        try:
            _append(log_path, _sample(state))
        except Exception as e:
            try:
                import traceback
                _append(log_path, f"=== memprobe error in sample {state['n']} at {_utc_now()} ===\n"
                                  f"{''.join(traceback.format_exception(type(e), e, e.__traceback__))}\n")
            except Exception:
                pass
        state["n"] += 1
        try:
            stop.wait(interval)
        except Exception:
            return
