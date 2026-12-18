import webbrowser
from typing import Annotated, Any

import typer

from uyerip.cli.context import AppContext, get_app_context
from uyerip.cli.execution import run_command
from uyerip.runtime import Runtime
from uyerip.services.auth import AuthStatus
from uyerip.services.ports import CancelToken
from uyerip.utils.output import render_output

app = typer.Typer(help="Log in to Tidal and manage the stored session.")


@app.command("login")
def login(
    ctx: typer.Context,
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the verification URL in a browser.")
    ] = False,
) -> None:
    """Log in with a device code: approve the printed URL and code in a browser."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, cancel: CancelToken) -> AuthStatus:
        device = await runtime.start_login()
        typer.echo(
            f"Open {device.verification_url} and enter the code {device.user_code}", err=True
        )
        if open_browser:
            webbrowser.open(device.verification_url)
        await runtime.wait_for_login(device, cancel)
        return await runtime.auth_status()

    render_status(app_context, run_command(app_context, work))


@app.command("import-desktop")
def import_desktop(ctx: typer.Context) -> None:
    """Import the session of the Tidal Desktop app (macOS)."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> AuthStatus:
        await runtime.import_desktop()
        return await runtime.auth_status()

    render_status(app_context, run_command(app_context, work))


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show the stored session; the exit code is 0 whether or not you are logged in."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> AuthStatus:
        return await runtime.auth_status()

    render_status(app_context, run_command(app_context, work))


@app.command("logout")
def logout(ctx: typer.Context) -> None:
    """Remove the stored session."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, _cancel: CancelToken) -> bool:
        return await runtime.logout()

    removed = run_command(app_context, work)

    render_output(
        {"logged_out": removed},
        app_context.output_format,
        text_render=lambda: app_context.console.print(
            "Logged out." if removed else "No session was stored."
        ),
    )


def status_dict(status: AuthStatus) -> dict[str, Any]:
    """Convert a status to a JSON-compatible dict."""
    return {
        "logged_in": status.logged_in,
        "user_id": status.user_id,
        "country_code": status.country_code,
        "expires_at": None if status.expires_at is None else status.expires_at.isoformat(),
        "has_refresh_token": status.has_refresh_token,
        "expired": status.expired,
    }


def status_text(status: AuthStatus) -> str:
    """Describe a status in one or two lines."""
    if not status.logged_in:
        return "Not logged in. Run 'uyerip auth login'."
    expiry = "expired" if status.expired else "valid"
    refresh = "refreshable" if status.has_refresh_token else "not refreshable"
    return (
        f"Logged in as user {status.user_id} ({status.country_code}).\n"
        f"Access token {expiry} until {status.expires_at:%Y-%m-%d %H:%M} UTC, {refresh}."
    )


def render_status(app_context: AppContext, status: AuthStatus) -> None:
    """Print a status as text or JSON."""
    render_output(
        status_dict(status),
        app_context.output_format,
        text_render=lambda: app_context.console.print(status_text(status), markup=False),
    )
