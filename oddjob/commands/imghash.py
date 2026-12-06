"""`oddjob img-hash`, `img-duplicates` and `img-check` (need the
`images` extra; oddjob.lib.imghash is imported only when one of them
runs)."""

from __future__ import annotations

import importlib
import json
import shlex
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import rich_click as click
from foundation.cache import UserCache

from filejobs.batch import run_batch
from filejobs.cli_options import (
    finish_batch,
    paths_argument,
    recursive_option,
    require_recursive,
)
from filejobs.inputs import expand_inputs
from filejobs.pipeline import JOB_ERRORS
from filejobs.progress import BaseProgressReporter
from oddjob.core.cache import open_user_cache
from oddjob.core.cli_common import logging_options
from oddjob.lib import media
from oddjob.lib.external import run_command_with_paths

DEFAULT_HASH_SIZE = 16  # 16x16 = 256-bit hash
DEFAULT_MAX_DISTANCE = 8  # bits that may differ between duplicates


def load_extra_module(name: str) -> ModuleType:
    """oddjob.lib.<name>, a module that needs the optional `images` extra
    (imghash, imgedit); a clean error if the extra is not installed."""
    try:
        return importlib.import_module(f"oddjob.lib.{name}")
    except ImportError as exc:
        raise click.ClickException(
            f"{exc.name} is missing: install the images extra (uv sync --extra images)"
        ) from exc


def hash_options[F: Callable[..., object]](func: F) -> F:
    func = click.option(
        "--no-cache", is_flag=True, help="neither read nor store cached hashes"
    )(func)
    func = click.option(
        "--hash-size",
        type=click.IntRange(min=2),
        default=DEFAULT_HASH_SIZE,
        show_default=True,
        help="hash side in pixels (bits = size²)",
    )(func)
    return paths_argument(func)


def hash_cache(no_cache: bool) -> UserCache | None:
    """The shared user cache, closed when the running command ends."""
    if no_cache:
        return None
    cache = open_user_cache()
    click.get_current_context().call_on_close(cache.close)
    return cache


@click.command("img-hash")
@hash_options
@logging_options
def img_hash_cmd(paths: tuple[Path, ...], hash_size: int, no_cache: bool) -> None:
    """Print the average hash of each image in PATH..."""
    imghash = load_extra_module("imghash")
    hasher = imghash.ImageHasher(hash_size, hash_cache(no_cache))
    results: list[tuple[Path, str]] = []

    def collect(path: Path, _reporter: BaseProgressReporter) -> None:
        results.append((path, hasher.hash(path)))

    report = run_batch(
        expand_inputs(paths, media.is_image), collect, description="Hashing"
    )
    for path, image_hash in results:
        click.echo(f"{path}: {image_hash}")
    finish_batch(report)


@click.command("img-check")
@paths_argument
@logging_options
def img_check_cmd(paths: tuple[Path, ...]) -> None:
    """Print each image in PATH... that cannot be fully decoded, with the
    reason; exit 1 if there was any."""
    imghash = load_extra_module("imghash")
    problems: list[tuple[Path, str]] = []

    def check(path: Path, _reporter: BaseProgressReporter) -> None:
        if (problem := imghash.decode_problem(path)) is not None:
            problems.append((path, problem))

    report = run_batch(
        expand_inputs(paths, media.is_image), check, description="Checking"
    )
    for path, problem in problems:
        click.echo(f"{path}: {problem}")
    finish_batch(report)
    if problems:
        raise click.exceptions.Exit(1)


def print_group_summary(groups: list[list[Path]]) -> None:
    """Human-readable report of the duplicate groups."""
    if not groups:
        click.echo("No duplicates found")
        return
    images = sum(len(group) for group in groups)
    click.echo(f"Found {len(groups)} groups ({images} images)")
    for number, group in enumerate(groups, start=1):
        click.echo(f"Group #{number}/{len(groups)} ({len(group)} images)")
        for path in group:
            click.echo(f"  {path}")


def run_group_command(argv: list[str], groups: list[list[Path]]) -> None:
    """Run `argv` once per group with the group's files appended."""
    click.echo(f"Found {len(groups)} groups")
    for number, group in enumerate(groups, start=1):
        names = ", ".join(repr(str(path)) for path in group)
        click.echo(f"Group #{number}/{len(groups)} ({names})")
        try:
            run_command_with_paths(argv, group)
        except JOB_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc


@click.command("img-duplicates")
@hash_options
@recursive_option
@click.option(
    "--max-distance",
    type=click.IntRange(min=0),
    default=DEFAULT_MAX_DISTANCE,
    show_default=True,
    help="bits two hashes may differ in and still be duplicates",
)
@click.option(
    "-x",
    "--command",
    default=None,
    help="run this command once per group, with the group's files appended",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="print the groups as a JSON list of lists of paths (not with -x)",
)
@logging_options
def img_duplicates_cmd(
    paths: tuple[Path, ...],
    hash_size: int,
    no_cache: bool,
    recursive: bool,
    max_distance: int,
    command: str | None,
    as_json: bool,
) -> None:
    """Find groups of near-duplicate images in PATH...; directories need -r."""
    if as_json and command is not None:
        raise click.UsageError("--json and -x cannot be combined")
    require_recursive(paths, recursive)
    imghash = load_extra_module("imghash")
    hasher = imghash.ImageHasher(hash_size, hash_cache(no_cache))
    hashes: list[tuple[Path, str]] = []

    def collect(path: Path, _reporter: BaseProgressReporter) -> None:
        hashes.append((path, hasher.hash(path)))

    report = run_batch(
        expand_inputs(paths, media.is_image), collect, description="Hashing"
    )
    groups = imghash.duplicate_groups(hashes, max_distance)
    if as_json:
        click.echo(json.dumps([[str(path) for path in group] for group in groups]))
    elif command is None:
        print_group_summary(groups)
    else:
        run_group_command(shlex.split(command), groups)
    finish_batch(report)
