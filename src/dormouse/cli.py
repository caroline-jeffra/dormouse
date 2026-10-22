"""Command line interface."""

from importlib.metadata import version as _pkg_version

import typer

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(_pkg_version("dormouse"))
        raise typer.Exit


@app.callback()
def main(
    *,
    show_version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True, help="Show version."
    ),
) -> None:
    """Dormouse: dependency inventory for dormant repos."""
