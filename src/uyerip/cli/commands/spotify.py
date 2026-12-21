import webbrowser
from typing import Annotated, Any

import typer

from uyerip.cli.context import AppContext, get_app_context
from uyerip.cli.execution import run_command
from uyerip.runtime import Runtime
from uyerip.services.auth import SpotifyAuthStatus
from uyerip.services.ports import CancelToken
from uyerip.utils.output import render_output

app = typer.Typer(help="Log in to Spotify and manage the stored session.")


@app.command("login")
def login(
    ctx: typer.Context,
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the authorization URL in a browser.")
    ] = False,
) -> None:
    """Log in through the browser, to read your own playlists."""
    app_context = get_app_context(ctx)

    def show(url: str) -> None:
        typer.echo(f"Open this URL to log in to Spotify:\n{url}", err=True)
        if open_browser:
            webbrowser.open(url)

    async def work(runtime: Runtime, cancel: CancelToken) -> SpotifyAuthStatus:
        await runtime.spotify_login(show, cancel)
        return await runtime.spotify_status()

    render_status(app_context, run_command(app_context, work))


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show the stored session; the exit code is 0 whether or not you are logged in."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> SpotifyAuthStatus:
        return await runtime.spotify_status()

    render_status(app_context, run_command(app_context, work))


@app.command("logout")
def logout(ctx: typer.Context) -> None:
    """Remove the stored session."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> bool:
        return await runtime.spotify_logout()

    removed = run_command(app_context, work)

    render_output(
        {"logged_out": removed},
        app_context.output_format,
        text_render=lambda: app_context.console.print(
            "Logged out." if removed else "No session was stored."
        ),
    )


def status_dict(status: SpotifyAuthStatus) -> dict[str, Any]:
    """Convert a status to a JSON-compatible dict."""
    authorized, expires = status.authorized_at, status.login_expires_at
    return {
        "logged_in": status.logged_in,
        "authorized_at": None if authorized is None else authorized.isoformat(),
        "login_expires_at": None if expires is None else expires.isoformat(),
        "expired": status.expired,
    }


def status_text(status: SpotifyAuthStatus) -> str:
    """Describe a status in one or two lines."""
    if not status.logged_in:
        return "Not logged in. Run 'uyerip spotify login'."
    if status.expired:
        return "The login has expired. Run 'uyerip spotify login'."
    return f"Logged in to Spotify.\nThe login expires around {status.login_expires_at:%Y-%m-%d}."


def render_status(app_context: AppContext, status: SpotifyAuthStatus) -> None:
    """Print a status as text or JSON."""
    render_output(
        status_dict(status),
        app_context.output_format,
        text_render=lambda: app_context.console.print(status_text(status), markup=False),
    )
