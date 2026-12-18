# API Reference

The pages below are generated from public objects in `src/uyerip/`.

| Module | Purpose |
|--------|---------|
| `uyerip.main` | Initialize logging and run the CLI |
| `uyerip.cli.app` | Register command groups and global options |
| `uyerip.cli.callbacks.meta` | Handle eager metadata options |
| `uyerip.cli.commands.completion` | Install or print shell completion |
| `uyerip.cli.context` | Share settings, console, and output format with commands |
| `uyerip.cli.errors` | Report service errors and set exit codes |
| `uyerip.services.errors` | Define expected use-case failures |
| `uyerip.services.models` | Define domain models: items, streams, jobs, outcomes, reports |
| `uyerip.services.refs` | Parse Tidal URLs and `kind:id` references |
| `uyerip.services.naming` | Render and sanitize file and folder names |
| `uyerip.services.jobs` | Define download options, requests, and progress events |
| `uyerip.services.ports` | Define the interfaces adapters and interfaces implement |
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
