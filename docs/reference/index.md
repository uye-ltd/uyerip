# API Reference

The pages below are generated from public objects in `src/uyerip/`.

| Module | Purpose |
|--------|---------|
| `uyerip.main` | Initialize logging and run the CLI |
| `uyerip.cli.app` | Register command groups and global options |
| `uyerip.cli.callbacks.meta` | Handle eager metadata options |
| `uyerip.cli.commands.download` | Download references with options, progress, and a report |
| `uyerip.cli.commands.search` | Search the catalog; table, JSON, or `kind:id` lines |
| `uyerip.cli.commands.auth` | Log in, import a desktop session, show status, log out |
| `uyerip.cli.commands.history` | List and edit the download history |
| `uyerip.cli.commands.failed` | List, retry, and clear failed downloads |
| `uyerip.cli.commands.config` | Show effective settings and file locations |
| `uyerip.cli.commands.completion` | Install or print shell completion |
| `uyerip.cli.execution` | Run command work in an event loop with Ctrl-C handling |
| `uyerip.cli.input` | Collect references from arguments, a file, or stdin |
| `uyerip.cli.options` | Define option types shared by commands |
| `uyerip.cli.reporting` | Draw progress bars and render run reports |
| `uyerip.runtime.runtime` | Build adapters from settings and run use cases |
| `uyerip.runtime.options` | Build download options from settings and apply overrides |
| `uyerip.runtime.control` | Provide the system clock and an event-backed cancel token |
| `uyerip.cli.context` | Share settings, console, and output format with commands |
| `uyerip.cli.errors` | Report service errors and set exit codes |
| `uyerip.services.errors` | Define expected use-case failures |
| `uyerip.services.models` | Define domain models: items, streams, jobs, outcomes, reports |
| `uyerip.services.refs` | Parse Tidal URLs and `kind:id` references |
| `uyerip.services.naming` | Render and sanitize file and folder names |
| `uyerip.services.jobs` | Define download options, requests, and progress events |
| `uyerip.services.ports` | Define the interfaces adapters and interfaces implement |
| `uyerip.services.concurrency` | Race work against a cancel token and share per-key tasks |
| `uyerip.services.resolve` | Turn references into track jobs and playlist files |
| `uyerip.services.download` | Download a request: fallback, tagging, conversion, report |
| `uyerip.services.failed` | Retry failed references and clear those that succeed |
| `uyerip.services.search` | Search the catalog with input validation |
| `uyerip.services.history` | List and edit download history and failures |
| `uyerip.services.auth` | Log in, import a desktop session, show status, log out |
| `uyerip.services.worker` | Serve download requests from a job source |
| `uyerip.adapters.session_store` | Store the Tidal session in a private JSON file with a lock |
| `uyerip.adapters.files` | Write files atomically and remove files |
| `uyerip.adapters.transfer` | Retry transient download failures with backoff |
| `uyerip.adapters.fetch` | Download and decrypt audio streams to a `.part` file |
| `uyerip.adapters.artwork` | Download, resize, and save cover art |
| `uyerip.adapters.tagging` | Write tags and covers into FLAC, MP4, MP3, and Ogg files |
| `uyerip.adapters.lyrics` | Write `.lrc` sidecars |
| `uyerip.adapters.ledger` | Store download history and failures in SQLite |
| `uyerip.adapters.ffmpeg` | Convert audio files with ffmpeg and verify the output |
| `uyerip.adapters.tidal.http` | Send Tidal API requests with retries, rate limiting, and token refresh |
| `uyerip.adapters.tidal.limiter` | Limit the request rate with a token bucket |
| `uyerip.adapters.tidal.schemas` | Validate Tidal responses and map them to domain models |
| `uyerip.adapters.tidal.catalog` | Read Tidal metadata: tracks, albums, playlists, mixes, artists, favorites, lyrics, credits, search |
| `uyerip.adapters.tidal.streams` | Resolve playable streams from playback info and BTS manifests |
| `uyerip.adapters.tidal.crypto` | Decrypt stream keys and encrypted audio |
| `uyerip.adapters.tidal.auth` | Run the OAuth device flow and token refresh |
| `uyerip.adapters.tidal.session` | Load, refresh, and save the Tidal session |
| `uyerip.adapters.tidal.desktop` | Import a session from the Tidal Desktop app on macOS |
| `uyerip.config.settings` | Define and load application settings |
| `uyerip.utils.console` | Configure and share the Rich console |
| `uyerip.utils.log` | Configure console and file logging |
| `uyerip.utils.meta` | Read installed distribution metadata |
| `uyerip.utils.output` | Render text or JSON command output |
| `uyerip.utils.stdin` | Read piped stdin |
| `uyerip.utils.format` | Define the Rich theme |
| `uyerip.utils.emoji` | Define console emoji |
| `uyerip.utils.progress` | Create Rich progress bars |
| `uyerip.utils.misc` | Locate the project root |
