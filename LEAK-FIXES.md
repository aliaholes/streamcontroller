# StreamController: memory-leak fixes

This is a copy of [StreamController](https://github.com/StreamController/StreamController) (GPL-3.0) at upstream commit
`0f439967` (2026-09-21, "InfoPage: Add new source row"), with memory-leak fixes on top. It was made because a long-running
StreamController grew to several GB of RAM over a few days.

**Honest status:** every fix below was found and checked by **reading the code**, not by running it, and none of them has a
memory measurement yet. Each file compiles (`python3 -m py_compile`), and every hunk went through a skeptic pass and a diff
review. The opt-in memory probe (below) exists so the next run can measure it.

## What leaked, and what changed

**Objects kept alive forever**
- `functools.lru_cache` on *instance methods* (DeckController, IconPack, WallpaperPack, SDPlusBarWallpaperPack, the
  StreamDeckUI importer, PageSelector) kept every instance alive through the class-level cache. These became per-instance
  caches. For a deck, that meant every USB reconnect or suspend/resume left the old controller in memory, with its pages,
  images and widgets.
- `SignalManager` could only add callbacks, never remove them, so every action a page ever created stayed alive. It now holds
  bound methods weakly, skips duplicates, and has `disconnect_signal()`. `ActionCore` records its own connections and
  disconnects them when the action leaves the cache. `EventHolder` observers are pruned the same way.
- The page cache was keyed by controller and never purged when a deck was removed; renamed and deleted pages left stale
  entries behind.
- `gl.plugin_manager.backends` only ever grew: closed rpyc connections are now removed (ActionCore and PluginBase).

**Resume, devices, timers**
- `on_resumed()` opened device handles it never closed, and dropped the replaced deck's old device without closing it. It
  now swaps to the new device first and closes the old one after.
- Fake-deck controllers were removed without `delete()`.
- Screensaver timers are cancelled when a controller is deleted.

**GTK reference cycles** (each one freed nothing on close or reload)
- Sidebar: `ActionRow`s on every key selection, the plugin rows in the action chooser, the background editor's colour revert
  handler, and the screensaver handler in the page editor.
- Bound-method filter and sort functions pinned whole windows: Store, Asset Manager (and both icon-pack choosers), Page
  Manager. They now go through weak trampolines.
- A new context-menu popover on every right-click (keys and dials), and the AI assistant dialog.
- Rotation rebuilt the key grid, screen bar and dial box without breaking their back-references.

## Behaviour changes to know about
- **Plugin authors:** `SignalManager` and `EventHolder` now hold *bound-method* callbacks weakly. If a plugin connects a
  bound method of an object that nothing else references, that callback is dropped once the object is collected. In-tree
  users are all referenced elsewhere. Lambdas and plain functions are still held strongly, and ActionCore disconnects its
  own lambdas on teardown.
- Opening the Page Manager while it is already open now reuses the open window instead of opening a second one.

## Installing it (Flatpak, built from this checkout)
`com.core447.StreamController.yml` is upstream's manifest, and it builds upstream's `1.5.0-beta.14` tag, **without these fixes**.
Use `flatpak-local.yml` instead: it is the same manifest, but builds this folder.

    git clone https://github.com/aliaholes/streamcontroller && cd streamcontroller
    git clone https://github.com/flathub/shared-modules shared-modules   # the manifest needs shared-modules/libusb/libusb.json
    flatpak-builder --repo=../sc-repo --force-clean --install --user ../sc-build flatpak-local.yml   # build dirs OUTSIDE the checkout: the app copies its whole folder

It installs as the same app id (`com.core447.StreamController`), so it replaces an installed copy and keeps its settings.

## The memory probe (off by default)
`src/backend/MemProbe.py` does nothing unless the app starts with `STREAMCONTROLLER_MEMPROBE=1`:

    flatpak run --env=STREAMCONTROLLER_MEMPROBE=1 com.core447.StreamController

After a 10-minute warmup (`STREAMCONTROLLER_MEMPROBE_WARMUP`) it takes a baseline. Then every 30 minutes
(`STREAMCONTROLLER_MEMPROBE_SECS`) it appends to `<data dir>/memprobe.log`:
- RSS
- gc and thread counts
- the 25 source lines whose memory grew most since the baseline
- the object types that grew most

If RSS grows while the tracemalloc total stays flat, the growth is in native code (GTK, Pillow), not in Python objects.

Each sample briefly pauses a large process, so turn it on only to hunt a leak. The log rotates at 20 MB.

## Not covered
Plugins live in their own repositories and were not audited. A plugin that leaks will still leak.
