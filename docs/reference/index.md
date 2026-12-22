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
| `uyerip.cli.commands.spotify` | Log in to Spotify, show status, log out |
| `uyerip.cli.commands.history` | List downloaded audio files by their ownership tags |
| `uyerip.cli.commands.retry` | Replay a retained download request |
| `uyerip.cli.commands.config` | Show effective settings and file locations |
| `uyerip.cli.commands.completion` | Install or print shell completion |
| `uyerip.cli.execution` | Run command work in an event loop with Ctrl-C handling |
| `uyerip.cli.input` | Collect references from arguments, a file, or stdin |
| `uyerip.cli.options` | Define option types shared by commands |
| `uyerip.cli.reporting` | Draw progress bars and render run reports |
| `uyerip.runtime.runtime` | Build adapters from settings and run use cases |
| `uyerip.runtime.options` | Build download options from settings and apply overrides |
| `uyerip.runtime.journal` | Record and reload retained download requests |
| `uyerip.runtime.control` | Provide the system clock and an event-backed cancel token |
| `uyerip.cli.context` | Share settings, console, and output format with commands |
| `uyerip.cli.errors` | Report service errors and set exit codes |
| `uyerip.services.errors` | Define expected use-case failures |
| `uyerip.services.models` | Define domain models: items, streams, jobs, outcomes, reports |
| `uyerip.services.refs` | Parse Tidal and Spotify URLs and `kind:id` references |
| `uyerip.services.naming` | Render and sanitize file and folder names |
| `uyerip.services.jobs` | Define download options, requests, and progress events |
| `uyerip.services.ports` | Define the interfaces adapters and interfaces implement |
| `uyerip.services.concurrency` | Race work against a cancel token and share per-key tasks |
| `uyerip.services.match` | Find the Tidal counterparts of Spotify items |
| `uyerip.services.resolve` | Turn references into track jobs |
| `uyerip.services.download` | Download a request: fallback, tagging, conversion, report |
| `uyerip.services.local` | Inspect local media and cache file checks within a download run |
| `uyerip.services.covers` | Fetch, cache, embed, and save cover art within a download run |
| `uyerip.services.search` | Search the catalog with input validation |
| `uyerip.services.history` | List downloads by their ownership tags |
| `uyerip.services.numbering` | Plan chronological filenames |
| `uyerip.services.auth` | Log in, import a desktop session, show status, log out |
| `uyerip.services.worker` | Serve download requests from a job source |
| `uyerip.adapters.session_store` | Store Tidal and Spotify sessions in private JSON files with a lock |
| `uyerip.adapters.files` | Write and remove files and acquire advisory locks |
| `uyerip.adapters.library_store` | Access the local library and recover publication transactions |
| `uyerip.adapters.transfer` | Retry transient download failures with backoff |
| `uyerip.adapters.fetch` | Download and decrypt audio streams to a temporary file |
| `uyerip.adapters.artwork` | Download and save cover art |
| `uyerip.adapters.tagging` | Write tags and covers into FLAC, MP4, MP3, and Ogg files |
| `uyerip.adapters.ffmpeg` | Convert audio files with ffmpeg and verify the output |
| `uyerip.adapters.http` | Send requests with retries and rate limiting |
| `uyerip.adapters.spotify.http` | Send Spotify API requests with retries and token refresh |
| `uyerip.adapters.spotify.auth` | Run the PKCE login, token refresh, and app tokens |
| `uyerip.adapters.spotify.login` | Receive the login redirect on a loopback address |
| `uyerip.adapters.spotify.session` | Load, refresh, and save the Spotify session |
| `uyerip.adapters.spotify.catalog` | Read Spotify tracks, albums, artist releases, and playlists |
| `uyerip.adapters.spotify.embed` | Read public playlists from the embed page |
| `uyerip.adapters.spotify.schemas` | Validate Spotify responses and map them to domain models |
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
| `uyerip.utils.progress` | Create Rich progress bars |
