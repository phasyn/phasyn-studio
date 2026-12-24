"""Find adapters: built-ins plus any installed package's ``phasyn_studio.external_sources`` entry points.

A third-party package registers an adapter without changing Studio::

    [project.entry-points."phasyn_studio.external_sources"]
    my-wiki = "my_wiki_adapter:SPEC"

where ``SPEC`` is an :class:`AdapterSpec` (or a zero-argument callable returning one). Option
values come from the caller first, then from each option's environment variable, then from
its default.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib import metadata
from typing import Protocol

from . import folder, novel_studio
from .base import ExternalSource
from .model import ExternalSourceError


ENTRY_POINT_GROUP = "phasyn_studio.external_sources"
Factory = Callable[[Mapping[str, str]], ExternalSource]


@dataclass(frozen=True)
class OptionSpec:
    """One adapter setting: its name, meaning, environment variable and default."""

    name: str
    description: str
    env: str | None = None
    default: str | None = None


@dataclass(frozen=True)
class AdapterSpec:
    """How to build an adapter from string options."""

    name: str
    title: str
    factory: Factory
    options: tuple[OptionSpec, ...] = ()
    origin: str = field(default="built-in", compare=False)


BUILTIN: tuple[AdapterSpec, ...] = (
    AdapterSpec(
        name=novel_studio.ADAPTER,
        title="星墨 novel-studio（作品、設定集、圖集、章節）",
        factory=novel_studio.create,
        options=(
            OptionSpec(
                "base_url", "服務位址", novel_studio.URL_ENV, novel_studio.DEFAULT_URL
            ),
            OptionSpec(
                "timeout_s", "單次請求逾時秒數", "PHASYN_NOVEL_STUDIO_TIMEOUT", "10"
            ),
        ),
    ),
    AdapterSpec(
        name=folder.ADAPTER,
        title="本機資料夾（source.json）",
        factory=folder.create,
        options=(
            OptionSpec("root", "含 source.json 的資料夾", "PHASYN_FOLDER_SOURCE_ROOT"),
        ),
    ),
)


class EntryPointLike(Protocol):
    """The part of :class:`importlib.metadata.EntryPoint` discovery uses."""

    name: str
    value: str

    def load(self) -> object:
        """Import and return the referenced object."""
        ...


@dataclass(frozen=True)
class Discovery:
    """The adapters that loaded and the entry points that failed to (with the reason)."""

    adapters: dict[str, AdapterSpec]
    problems: dict[str, str]


def discover(
    entry_points: Callable[[], Iterable[EntryPointLike]] | None = None,
) -> Discovery:
    """Collect built-in and installed adapters; a broken plug-in is reported, never fatal."""
    adapters = {spec.name: spec for spec in BUILTIN}
    problems: dict[str, str] = {}
    found = (
        entry_points()
        if entry_points
        else metadata.entry_points(group=ENTRY_POINT_GROUP)
    )
    for point in found:
        try:
            loaded = point.load()
            spec = (
                loaded()
                if callable(loaded) and not isinstance(loaded, AdapterSpec)
                else loaded
            )
        except Exception as exc:  # noqa: BLE001 - a third-party import may raise anything
            problems[point.name] = f"{type(exc).__name__}: {exc}"[:300]
            continue
        if not isinstance(spec, AdapterSpec):
            problems[point.name] = "entry point 必須提供 AdapterSpec"
        elif spec.name in adapters:
            problems[point.name] = f"名稱 {spec.name} 已被使用"
        else:
            adapters[spec.name] = AdapterSpec(
                spec.name, spec.title, spec.factory, spec.options, origin=point.value
            )
    return Discovery(adapters, problems)


def resolve_options(
    spec: AdapterSpec,
    given: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Merge explicit options, environment variables and defaults (in that order).

    Raises:
        ExternalSourceError: ``config`` for an option the adapter does not declare.
    """
    given = dict(given or {})
    env = os.environ if env is None else env
    known = {option.name for option in spec.options}
    unknown = sorted(set(given) - known)
    if unknown:
        raise ExternalSourceError(
            "config",
            f"{spec.name} 不支援設定：{', '.join(unknown)}",
            details={"known": sorted(known)},
        )
    values: dict[str, str] = {}
    for option in spec.options:
        value = given.get(option.name)
        if value is None and option.env:
            value = env.get(option.env)
        if value is None:
            value = option.default
        if value is not None:
            values[option.name] = value
    return values


def create_source(
    name: str,
    options: Mapping[str, str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    discovery: Discovery | None = None,
) -> ExternalSource:
    """Build the adapter called ``name`` with resolved options.

    Raises:
        ExternalSourceError: ``config`` when no adapter has that name.
    """
    found = discovery or discover()
    spec = found.adapters.get(name)
    if spec is None:
        raise ExternalSourceError(
            "config",
            f"沒有名為 {name} 的外部來源",
            details={"available": sorted(found.adapters), "problems": found.problems},
        )
    return spec.factory(resolve_options(spec, options, env))
