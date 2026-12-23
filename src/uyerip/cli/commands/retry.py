from typing import Annotated

import typer

from uyerip.cli.context import get_app_context
from uyerip.cli.execution import run_command
from uyerip.cli.options import DryRunOption, ForceOption, OutputDirOption
from uyerip.cli.reporting import render_run, run_with_progress
from uyerip.runtime import Runtime
from uyerip.services.download import require_complete
from uyerip.services.models import RunReport
from uyerip.services.ports import CancelToken


def retry(
    ctx: typer.Context,
    request_id: Annotated[str, typer.Argument(help="ID of a retained download request.")],
    *,
    output_dir: OutputDirOption = None,
    force: ForceOption = False,
    dry_run: DryRunOption = False,
) -> None:
    """Run a retained download request again."""
    app_context = get_app_context(ctx)

    async def work(runtime: Runtime, cancel: CancelToken) -> RunReport:
        request = await runtime.retry_request(
            request_id,
            output_dir=None if output_dir is None else output_dir.expanduser(),
            force=force,
            dry_run=dry_run,
        )
        return await run_with_progress(
            app_context,
            request.request_id,
            lambda sink: runtime.execute(request, sink, cancel),
        )

    report = run_command(app_context, work, graceful=True)
    render_run(app_context, report)
    require_complete(report)
