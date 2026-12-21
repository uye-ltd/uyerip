# Review fixes 2

## Context

This plan comes from a review of `fix/review-fixes` at `590e6b3`. That commit already includes every stage of `docs/plans/review-fixes.md`. The review looked only for real defects: bugs, operational performance problems, and duplication. Nothing opinionated is included. Some items were already fixed or deliberately excluded in the previous plan (`review-fixes.md`, "Out of scope"), and this plan does not repeat them: the fsync per journal event, synchronous chunk writes in `HttpAudioFetcher`, and the requeue policy for `AuthRequiredError`/`ToolMissingError`.

Copy this file to `docs/plans/review-fixes-2.md` and work from it there.

## Rules for the implementing agent

- Before editing, read `AGENTS.md`, `docs/architecture.md`, and the guide under `docs/agents/` for every path you touch.
- Implement only the first stage whose status is not `done`, then stop.
- Change behavior only as far as a task says. Ownership tags, the journal format, on-disk file names, CLI flags, existing settings, and exit codes stay compatible.
- Don't lower coverage thresholds. Don't relax import-linter contracts. Don't add suppressions just to pass CI.
- Every bug fix gets a regression test that fails before the fix. Tests never use the network.
- When a stage is done: run `uv run poe check`, plus `uv run --group docs properdocs build --strict` if docs changed. Then set the stage status to `done` and append dated evidence: what changed, any deviations and why, and which checks ran with their results.

## Findings

### Bugs

- **B1. `auth logout` fails on a corrupt session file.** `services/auth.logout` calls `store.load()` first (`src/uyerip/services/auth.py:78-82`). On a corrupt file, `JsonSessionStore.load` raises `AuthRequiredError` (`adapters/session_store.py:41-43`), so `logout` exits with code 4 and leaves the file in place. The user can't log out with the command that's supposed to fix this.
- **B2. Session writes from login, import and logout skip the session lock.** `wait_for_login`, `import_desktop` and `logout` (`services/auth.py:45,59,81`) call `store.save`/`store.clear` synchronously on the event loop, without `store.lock` (`adapters/session_store.py:28`). `TidalSessionManager._refresh_locked` (`adapters/tidal/session.py:72-86`) takes that lock, loads the old session, refreshes it over the network, then saves. If a `login` in another process finishes in the meantime, the refreshed **old** session overwrites the new one.
- **B3. Desktop import: OSError gives a traceback and I/O blocks the event loop.** In `adapters/tidal/desktop.py:63-66,87-89`, `path.read_bytes()` and `glob` can raise `OSError`: LevelDB compaction can delete a file while Tidal Desktop is running, or permissions can block access. That error isn't a `ServiceError`, so the user sees a traceback. `services/auth.import_desktop` also calls `load()` synchronously on the event loop (`services/auth.py:58`), reading MBs of LevelDB data.
- **B4. Worker: transport errors stop `serve`.** In `services/worker.py:76-103`, exceptions from `handle.ack()`, `handle.nack()` and `reports.publish()` aren't caught. They escape `serve()` and stop the worker, which contradicts the comment "A job must never stop the worker" (line 91).

### Performance

- **P1. Every existing file is fully decoded with ffmpeg on every run.** `LocalLibrary.ready` and `LocalLibrary.local_direct` (`services/local.py:282,361`) call `verify`, which decodes the whole file with ffmpeg. The cache only lasts for one run. A repeat `download`/`retry`, or re-syncing an artist or favorites with hundreds of tracks, decodes every already-downloaded file just to skip it.
- **P2. `history list` reads tags one file at a time.** `services/history.scan` (`services/history.py:20-25`) awaits `store.read_identity(path)` serially for each file in the library: one `to_thread` hop plus one mutagen parse per file. On a library with tens of thousands of files, the command takes minutes.
- **P3. A large playlist delays the first download for minutes.** `Resolver._playlist` (`services/resolve.py:201-236`) fetches the album and credits for **every** distinct album in the playlist (`gather_all` at lines 210-213) before it returns one `ResolvedItem`. With the default `requests_per_minute = 120`, a 500-track playlist with about 400 distinct albums needs about 800 requests. That is about 6–7 minutes with no `ItemResolved` and no downloads; the progress bar is empty.

### Architecture and duplication

- **A1. Internal file names are spread across layers and filtered inconsistently.**
  - The `.uyerip` prefix and its variants appear in `services/download.py:702` (`.uyerip-part-`), `services/local.py:118` (`.uyerip` filter after `walk_files`), `services/history.py:23` (only `.uyerip-move-` and `.uyerip-part-`, a different filter than `local`), and `adapters/library_store.py` (`.uyerip-backup-`, `.uyerip-probe-`, `.uyerip-number-`, the lock file and journals).
  - `entries()` in the adapter already hides internal names (`library_store.py:46-55`), but `walk_files` (`library_store.py:350-356`) doesn't. Services therefore know the adapter's internal names and duplicate the filter.
- **A2. `singles_numbering` is a stringly-typed value.**
  - `"chronological"` is compared as a string in `services/download.py:685,764`.
  - The set `{"append", "chronological"}` is in `services/naming.py:125`.
  - The `Literal` is in `config/settings.py:267`.
- **A3. Numeric-prefix stripping is duplicated.** `lstrip("0123456789")` appears in `services/numbering.py:75-76` and in `services/local.py:308-309`, and it duplicates the `NUMBER` regex in `numbering.py:12`.

### Tests and CI

- **T1. CI never runs the real ffmpeg tests.** The tests marked `requires_ffmpeg` (`tests/adapters/test_ffmpeg.py:13`) are skipped when ffmpeg isn't installed, and `.github/workflows/ci.yml` doesn't install it. The verification arguments (`-xerror`, `asetpts`, `-progress` parsing) and the real conversion paths that every download depends on never run in CI.

## Stages

| # | Stage | Model | Status |
| --- | --- | --- | --- |
| 1 | Session and auth: B1, B2, B3 | sonnet | done |
| 2 | Worker isolates transport errors: B4 | sonnet | done |
| 3 | `downloads.verify_existing` setting: P1 | sonnet | done |
| 4 | Internal names in the adapter, batched history reads: A1, P2 | sonnet | done |
| 5 | Incremental playlist resolution: P3 | opus | done |
| 6 | `SinglesNumbering`, number-prefix helper, ffmpeg in CI: A2, A3, T1 | haiku | done |

### Stage 1 — session and auth

1. **B1.**
   - `JsonSessionStore.clear()` returns `bool`: whether a file existed (`unlink()` with `FileNotFoundError` caught). It doesn't parse the file.
   - Update the `SessionStore.clear` port (`services/ports.py:141`) and the fakes in `tests/`.
   - `services/auth.logout` returns the result of `clear()` and no longer calls `load()`.
2. **B2.**
   - Session writes from login, import and logout run under the same inter-process lock as refresh, in a worker thread that finishes before the lock is released. Reuse `adapters/files.run_file_mutation`, as `TidalSessionManager._refresh_locked` does.
   - Suggested shape: async `save` and `clear` methods on `JsonSessionStore` that take `self.lock()` and call `run_file_mutation`. Services receive async callables or an extended port. Services must not import adapters; check with `poe lint-imports`.
   - `TidalSessionManager` keeps its current behavior.
3. **B3.**
   - In `import_desktop_session`, map `OSError` from `glob`/`read_bytes` to `AuthRequiredError` with a clear message that includes the path.
   - In `services/auth.import_desktop`, take an async loader. `Runtime.import_desktop` passes `asyncio.to_thread(import_desktop_session, now=...)`.
4. **Tests:**
   - logout with a corrupt file removes it and returns `logged_out: true`;
   - login and import write under the lock: with a fake lock, check the order acquire → save → release;
   - an `OSError` from reading desktop storage becomes `AuthRequiredError`;
   - `import_desktop` doesn't call `load` synchronously.

### Stage 2 — worker isolates transport errors

1. In `services/worker._handle`, wrap calls to `handle.ack()`, `handle.nack()` and `reports.publish()` so that one job's transport error doesn't end `serve`. Add a `transport_errors` field to `WorkerStats` and increment it.
2. If `reports.publish(report)` fails after a successful run, call `handle.nack(requeue=True)` so the report isn't lost. A repeat run is idempotent: files are skipped. If that nack also fails, count it and move on.
3. Errors from the job source itself (`anext(iterator)`) still end `serve`, as now: the transport is broken.
4. Update the `serve` docstring, the worker paragraph in `docs/architecture.md` ("Future interfaces"), and `docs/agents/src/uyerip/services.md`.
5. Tests:
   - `ack` raises, and the next job still runs;
   - `publish` raises, leading to `nack(requeue=True)` and `transport_errors == 1`;
   - `nack` raises inside the error path.

### Stage 3 — `downloads.verify_existing` setting

1. In `DownloadSettings` (`config/settings.py:158`), add `verify_existing: bool = True` with description "Decode existing files with ffmpeg before skipping them".
2. In `DownloadOptions` (`services/jobs.py:173`), add a `verify_existing: bool = True` field. Add it to `to_dict`/`from_dict`. An old journal without the key falls back to the default from `defaults`. Map it in `runtime/options.default_options`.
3. In `LocalLibrary.ready` and `local_direct` (`services/local.py`), skip `self.verify(...)` when `verify_existing` is false. The regular-file fingerprint check and ownership/profile matching stay.
   - Don't change `_verified_renames` in `download.py:735`: renumbering still verifies files before moving them.
   - Don't change verification of freshly downloaded files (`_fetch`, `_tag_verify`).
4. Update `.env.example` (`UYERIP_DOWNLOADS__VERIFY_EXISTING`), the configuration section of the README, and `docs/agents/src/uyerip/config.md` if it lists the fields.
5. Tests:
   - with `verify_existing=False`, a repeat run of an album calls the counting fake transcoder's `verify` 0 times, and the tracks are `skipped`;
   - with the default, the behavior is unchanged;
   - a `DownloadRequest` round-trip through `to_dict`/`from_dict`, and `from_dict` without the key;
   - a settings test for the environment variable.

### Stage 4 — internal names in the adapter, batched history reads

1. **A1.**
   - `FileLibraryStore.walk_files` (`adapters/library_store.py:350-356`) excludes names starting with `.uyerip`, the same way `entries()` does. Put the prefix in one module-level constant in the adapter and use it in `entries`, `_walk_files` and the internal-name builders.
   - Remove the `.uyerip` filter from `services/local.py:118` and the prefix check from `services/history.py:23`.
   - Leave the temporary-file name in `services/download.py:702` (`_temporary`) alone. It is the only internal name that services create; give it a named constant next to `_temporary`.
2. **P2.**
   - Add `async def read_identities(self, paths: Sequence[Path]) -> tuple[MediaIdentity | None, ...]` to the `LibraryStore` port and to `FileLibraryStore`. The adapter reads every path in **one** `asyncio.to_thread`.
   - `history.scan` reads identities in one call.
   - `StorageError` on `OSError` keeps its current behavior.
   - Update the fake `LibraryStore` in `tests/services/fakes.py`.
3. Tests:
   - `walk_files` doesn't return `.uyerip-part-*`, `.uyerip-backup-*` or `.uyerip.lock`;
   - `history.scan` calls `read_identities` once (counting fake);
   - the existing `history` and `local_direct` tests pass unchanged.
4. Docs: `docs/agents/src/uyerip/adapters.md` and `services.md` (the port method list).

### Stage 5 — incremental playlist resolution

1. In `Resolver` (`services/resolve.py`), turn `_playlist` into an async generator that splits the playlist's tracks into chunks, with the module constant `PLAYLIST_CHUNK = 50`.
   - For each chunk, fetch albums and credits only for album IDs not yet in `TaskCache`. `_albums`/`_credits` already deduplicate.
   - Yield a `ResolvedItem` with the same `ref` and `title` and the jobs of that chunk.
   - Track positions (`PlaylistContext.position`) stay global, counted from the start of the playlist.
   - `tracks_count` stays the full length.
2. Update `_single` (PLAYLIST and MIX) and `_favorites` (playlists) so they forward each yielded item.
   - For `_favorites`, `_guarded` currently wraps a coroutine. Add an equivalent wrapper for async iterators that turns `ITEM_ERRORS` into one failed item, keeping the current semantics for an error before the first chunk.
3. Check the `ItemResolved` consumers:
   - `RichProgressSink._expect` already adds up `track_count`;
   - `JournalSink` ignores `ItemResolved`;
   - confirm that nothing else assumes one `ItemResolved` per ref (search for `ItemResolved` in `src/` and `tests/`).
4. `_new_jobs` deduplication and `_Run._accept` work per item and need no changes. Confirm this with a test.
5. Tests:
   - with a 120-track playlist and a gated fake catalog (album requests for the second chunk are blocked), the first `TrackStarted` happens before the second chunk is resolved;
   - positions, renumbering (`renumber=True`) and file names match the current output for a playlist of more than 50 tracks (compare paths with the result before the change);
   - an album error inside a chunk fails only that chunk's tracks.

### Stage 6 — `SinglesNumbering`, number-prefix helper, ffmpeg in CI

1. **A2.**
   - Add `SinglesNumbering(StrEnum)` (`APPEND = "append"`, `CHRONOLOGICAL = "chronological"`) to `services/naming.py`.
   - `LayoutOptions.singles_numbering` gets the enum type, and `__post_init__` accepts a string and converts it, or `_layout_from` converts it with an `InvalidInputError` for an unknown value.
   - Replace the comparisons in `download.py`.
   - Serialized values (`to_dict`, journals, settings) stay strings.
   - `Literal` stays in settings; `runtime/options` converts it.
2. **A3.** Add `numbering.strip_number(name: str) -> tuple[str, str]` (prefix, rest), based on `NUMBER` or the same character class. Use it in `numbering.renames` and `LocalLibrary.matches_placement`. Behavior must not change; the existing tests cover it.
3. **T1.**
   - In `.github/workflows/ci.yml`, in the `test` job for `ubuntu-latest`, add `sudo apt-get update && sudo apt-get install -y ffmpeg` before `poe test`. Use a step with `if: runner.os == 'Linux'`.
   - Add a test step that fails if all `requires_ffmpeg` tests were skipped. For example, an environment variable `UYERIP_REQUIRE_FFMPEG=1` that the marker turns into a failure instead of a skip.
   - Add a line about this to `docs/agents/github.md`.
4. Make sure the real ffmpeg tests pass locally: `uv run pytest tests/adapters/test_ffmpeg.py -q`. If they fail on real ffmpeg, that is a bug in its own right: fix it in this stage and record it in the evidence.

## Verification

- After each stage: `uv run poe check`. After changes to docs, settings or public docstrings: `uv run --group docs properdocs build --strict`.
- Targeted runs while working:
  - `uv run pytest tests/services/test_auth.py tests/adapters/test_session_store.py tests/adapters/tidal/test_desktop.py -q` (stage 1);
  - `tests/services/test_worker.py` (2);
  - `tests/services/test_download.py tests/config/test_settings.py tests/runtime/test_options.py` (3);
  - `tests/adapters/test_library_store.py tests/services/test_download.py tests/cli/test_history.py` (4);
  - `tests/services/test_resolve.py tests/services/test_download.py` (5);
  - `tests/adapters/test_ffmpeg.py tests/services/test_numbering.py` (6).
- Manually after stages 3 and 5, when a session exists:
  - `UYERIP_DOWNLOADS__VERIFY_EXISTING=false uv run uyerip download album:<id> -o <tmp>` twice; the second run skips everything without decoding;
  - `uv run uyerip download playlist:<large> --dry-run -o <tmp>`: `ItemResolved`/progress appears before all albums are resolved;
  - `uv run uyerip history list -o <tmp>`.
- After stage 6: CI on a branch shows the `requires_ffmpeg` tests actually ran (in the pytest output, they aren't skipped).

## Evidence

### 2026-12-21 — Stage 1

- Logout now removes the session file without reading its contents and reports whether a file was removed. Login, import and logout use the refresh lock and finish filesystem mutations in a worker thread before releasing it.
- Desktop import loads storage in a worker thread and reports scan and read errors as `AuthRequiredError` with the affected path.
- The auth use cases take async mutation callables backed by `save_locked` and `clear_locked`. The store keeps its synchronous methods for refresh, which already holds the lock. The shared mutation helper returns the unlink result.
- Five regression cases failed before the fix. The focused service, adapter and runtime suite passed all 55 tests after the fix. `uv run poe check` passed all 814 tests with 97.95% coverage. `uv run --group docs properdocs build --strict` passed.

### 2026-12-21 — Stage 2

- The worker isolates publish, ack, and nack exceptions and counts each failed call in `WorkerStats.transport_errors`. Disposition counters record successful calls. A failed publication requeues the job, including when publishing a request failure report. Job source errors still propagate.
- Five transport regression cases failed before the fix. All 11 worker tests passed after the fix, including the job source error check.
- `uv run poe check` passed all 820 tests with 97.94% coverage. `uv run --group docs properdocs build --strict` passed. No deviations from the stage requirements.

### 2026-12-21 — Stage 3

- Added `downloads.verify_existing` (default `true`) and documented its environment variable. Album repeats and offline direct-track reuse can skip decoding regular files whose ownership and profile match. Fresh downloads and files being renumbered still undergo verification.
- Serialized requests retain the setting. Older requests without the key use the supplied option default, or `true` when no defaults are supplied.
- Four regression cases failed before implementation. The default-behavior control passed. All 146 focused tests passed after implementation. `uv run poe check` passed all 823 tests with 97.94% coverage. `uv run --group docs properdocs build --strict` passed.
- Two live CLI runs against the configured album with verification disabled downloaded five tracks and then skipped all five. Both exited 0. `history list` exited 0 and returned five entries from the temporary library. The counting fake confirmed zero verification calls on the repeat run. No deviations from the stage requirements.

### 2026-12-21 — Stage 4

- The library adapter shares an internal filename prefix across directory listings, recursive walks, and transaction name builders. Local discovery uses the adapter filter. Downloads retain their staged filename pattern in a named constant.
- History reads ownership tags in one worker-thread call. The adapter returns results in path order, and history preserves sorting, limits, and the conversion of `OSError` to `StorageError`.
- Two regression tests failed before implementation. All 137 focused tests passed afterward. `uv run poe check` passed all 825 tests with 97.95% coverage. `uv run --group docs properdocs build --strict` passed.
- The real `uyerip -f json history list` exited 0 and returned five entries from the Stage 3 library, with logs directed to a temporary directory. No deviations from the stage requirements.

### 2026-12-21 — Stage 5

- Playlists, mixes, and favorite playlists yield jobs in batches of 50. Each batch keeps the original title and reference, with global positions and the full playlist length in job context. Metadata caches deduplicate album and credit requests across batches. Empty lists still emit a zero-track item, and favorite playlist errors still allow later favorites to resolve.
- Rich adds each item's count to its progress total. The journal and other production consumers require no changes. The run schedules ordinary placements as each batch arrives and retains global release-date ordering for numbered placements.
- Before implementation, the gated 120-track run emitted no `TrackStarted` while the second batch's album was blocked, and the album-error regression saw one 120-track event. The compatibility checks captured all successful paths, position gaps after failures, and tags with renumbering enabled and disabled. All 105 focused tests passed after implementation, including cross-batch and repeated-reference deduplication.
- `uv run poe check` passed all 829 tests with 97.91% coverage. `uv run --group docs properdocs build --strict` passed.
- A live CLI dry run of the public TIDAL Top 100 Polska playlist exited 0 with 100 tracks planned and no downloads or failures. The initial PTY did not draw Rich progress, so a second run forced terminal rendering and traced events. It displayed progress at the first 50-track event while album and credit requests were still completing. Both runs used isolated output and log directories.

### 2026-12-21 — Stage 6

- `SinglesNumbering` represents the domain policy. Both legacy option strings still deserialize, unknown values raise `InvalidInputError`, and serialized requests contain plain strings. Settings retain their existing literal values and the runtime converts them to the enum. The two legacy string normalization tests failed before implementation.
- Chronological renames and placement matching share an ASCII digit splitter. Number discovery keeps its existing Unicode-aware pattern, preserving how existing names are handled.
- The Ubuntu test job installs ffmpeg and requires it at pytest startup. With ffmpeg hidden from `PATH`, the pre-change suite passed 32 tests and skipped nine. The strict run now exits 4 with a missing-ffmpeg message. The exact plan command, `uv run pytest tests/adapters/test_ffmpeg.py -q`, passed all 41 tests with Homebrew ffmpeg 9.0.2, including the nine real cases. No conversion fix was needed.
- The focused suite passed all 197 tests with the strict guard enabled. `uv run poe check` passed all 832 tests with 97.96% coverage. `uv run --group docs properdocs build --strict` and actionlint 1.7.12 both passed. The Linux-only CI scope follows the plan. Remote branch CI was skipped because this work was kept local and workflow pushes are configured for `main` and `dev`.
