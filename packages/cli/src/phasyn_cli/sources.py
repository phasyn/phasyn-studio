"""``phasyn-studio sources …``: read external databases, mirror them and cast characters into Studio.

Reading and syncing never write to the external source. ``sync`` copies entries and pictures into
the local mirror (``--store``, ``PHASYN_EXTERNAL_SOURCES_DIR`` or the user data directory);
``cast`` writes creative entries into a running Controller's project. Nothing is ever written
back to an external source.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from phasyn_components.external_sources import ExternalSourceError, SourceMirror, create_source, discover
from phasyn_components.external_sources.base import ExternalSource
from phasyn_components.external_sources.casting import DEFAULT_FIELDS, FIELD_SOURCES
from phasyn_components.external_sources.mirror import APPROVALS
from phasyn_components.external_sources.model import ENTRY_KINDS
from phasyn_components.external_sources.scenes import find_document, paragraphs, select_paragraphs

from .common import EXIT_FAILED, EXIT_OK, print_json

STORE_ENV = "PHASYN_EXTERNAL_SOURCES_DIR"
DEFAULT_SOURCE = "novel-studio"


def default_store(env: dict[str, str] | None = None) -> Path:
    """``$PHASYN_EXTERNAL_SOURCES_DIR``, else ``$XDG_DATA_HOME/phasyn-studio/external-sources``."""
    environ = os.environ if env is None else env
    if environ.get(STORE_ENV):
        return Path(environ[STORE_ENV]).expanduser()
    base = Path(environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "phasyn-studio" / "external-sources"


def add_parser(sub: Any) -> None:
    src = sub.add_parser("sources", help="外部資料來源（星墨等）：列出、同步、選角、讀章節")
    src_sub = src.add_subparsers(dest="sources_cmd", required=True)

    def command(name: str, help_text: str, *, collection: bool = True) -> argparse.ArgumentParser:
        p = src_sub.add_parser(name, help=help_text)
        p.add_argument("--source", default=DEFAULT_SOURCE, help="來源 adapter 名稱（預設 novel-studio）")
        p.add_argument("--url", help="服務位址（等同 --option base_url=…）")
        p.add_argument("--option", action="append", default=[], metavar="KEY=VALUE", help="adapter 設定，可重複")
        p.add_argument("--source-key", help="鏡像中的來源名（預設同 --source）")
        p.add_argument("--store", help=f"鏡像資料夾（預設 ${STORE_ENV} 或使用者資料夾）")
        p.add_argument("--json", action="store_true", help="輸出 JSON")
        if collection:
            p.add_argument("--collection", required=True, help="集合 ID（星墨的作品 ID）")
        return p

    command("adapters", "列出可用的 adapter 與設定", collection=False)
    command("collections", "列出來源的集合（作品）", collection=False)
    p = command("entries", "即時列出來源條目")
    p.add_argument("--kind", choices=ENTRY_KINDS)
    p = command("sync", "把集合的條目與圖片同步到 Studio 鏡像（只增不刪）")
    p.add_argument("--kind", action="append", choices=ENTRY_KINDS, help="只同步這些類型，可重複（預設全部）")
    command("characters", "列出鏡像中的角色")
    p = command("refs", "查角色的參考圖（依參考順序）")
    p.add_argument("--entry", required=True, help="條目 ID 或角色名／別名")
    p = command("approve", "把圖片標為作者核准（author）或試作（trial）")
    p.add_argument("--media", required=True)
    p.add_argument("--status", required=True, choices=APPROVALS)
    command("chapters", "列出章節目錄")
    p = command("chapter", "讀章節原文段落（例：--volume 第一卷 --chapter 16）")
    p.add_argument("--volume", default="", help="卷名片段或卷號")
    p.add_argument("--chapter", required=True, help="章名片段或話數（0＝序章）")
    p.add_argument("--paragraphs", help="段落範圍，例如 3-10,12")
    p = command("cast", "把鏡像角色寫成 Studio 專案的角色設定（含參考圖；只寫 Studio，不回寫來源）")
    p.add_argument("--entry", action="append", required=True, help="條目 ID 或角色名，可重複")
    p.add_argument("--controller", required=True, help="Controller 位址，例如 http://127.0.0.1:8080")
    p.add_argument("--project", required=True, help="Studio 專案 ID")
    p.add_argument("--max-refs", type=int, default=2, help="每個角色的參考圖數（預設 2）")
    p.add_argument("--order", help="指定參考圖順序（圖片 ID，逗號分隔；一次一個角色）")
    p.add_argument(
        "--field",
        action="append",
        choices=sorted(FIELD_SOURCES),
        help=f"寫入的欄位（預設 {', '.join(DEFAULT_FIELDS)}）",
    )
    p.add_argument("--force", action="store_true", help="覆寫 Studio 端修改過的角色設定（舊版本仍保留）")
    src.set_defaults(func=run)


def _options(args: argparse.Namespace) -> dict[str, str]:
    options: dict[str, str] = {}
    for item in args.option:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ExternalSourceError("config", f"--option 格式為 KEY=VALUE：{item}")
        options[key] = value
    if args.url:
        options["base_url"] = args.url
    return options


def _source(args: argparse.Namespace) -> ExternalSource:
    return create_source(args.source, _options(args))


def _mirror(args: argparse.Namespace) -> SourceMirror:
    return SourceMirror(Path(args.store).expanduser() if args.store else default_store())


def _key(args: argparse.Namespace) -> str:
    return str(args.source_key or args.source)


def _resolve_entry(mirror: SourceMirror, args: argparse.Namespace, query: str) -> str:
    hits = mirror.find(_key(args), args.collection, query)
    exact = [h for h in hits if h["entry_id"] == query or (h.get("profile") or {}).get("name") == query]
    chosen = exact if len(exact) == 1 else hits
    if len(chosen) != 1:
        names = [f"{h['entry_id']}:{h['name']}" for h in chosen][:10]
        raise ExternalSourceError(
            "not_found" if not chosen else "config",
            f"找不到唯一的角色「{query}」" + (f"（候選：{'、'.join(names)}）" if names else "，請先同步"),
        )
    return str(chosen[0]["entry_id"])


def _emit(args: argparse.Namespace, doc: Any, lines: list[str]) -> None:
    if args.json:
        print_json(doc)
    else:
        sys.stdout.write("\n".join(lines) + ("\n" if lines else ""))


def _cmd_adapters(args: argparse.Namespace) -> None:
    found = discover()
    doc = {
        "adapters": [
            {
                "name": spec.name,
                "title": spec.title,
                "origin": spec.origin,
                "options": [o.__dict__ for o in spec.options],
            }
            for spec in found.adapters.values()
        ],
        "problems": found.problems,
    }
    lines = [f"{s.name:<14} {s.title}  [{s.origin}]" for s in found.adapters.values()]
    lines += [f"（無法載入）{name}: {why}" for name, why in found.problems.items()]
    _emit(args, doc, lines)


def _cmd_collections(args: argparse.Namespace) -> None:
    items = _source(args).list_collections()
    _emit(args, [c.__dict__ for c in items], [f"{c.collection_id:>6}  {c.title}" for c in items])


def _cmd_entries(args: argparse.Namespace) -> None:
    items = [e for e in _source(args).list_entries(args.collection) if args.kind in (None, e.kind)]
    _emit(args, [e.__dict__ for e in items], [f"{e.entry_id:>6}  {e.kind:<12} {e.name}" for e in items])


def _cmd_sync(args: argparse.Namespace) -> None:
    report = _mirror(args).sync(_source(args), _key(args), args.collection, kinds=args.kind)
    doc = report.as_dict()
    lines = [
        f"同步 {report.collection_title}（{report.collection_id}）",
        f"條目：新增 {len(report.entries_added)}、更新 {len(report.entries_updated)}、"
        f"未變 {report.entries_unchanged}、來源已移除（保留）{len(report.entries_missing)}",
        f"圖片：下載 {len(report.media_downloaded)}、內容重複共用 {len(report.media_reused)}、未變 {report.media_unchanged}",
        *[f"失敗：{f.get('entry_id') or f.get('media_id')} {f['kind']} {f['message']}" for f in report.failures],
    ]
    _emit(args, doc, lines)


def _cmd_characters(args: argparse.Namespace) -> None:
    mirror = _mirror(args)
    rows = mirror.entries(_key(args), args.collection, kind="character")
    doc = []
    lines = []
    for row in rows:
        refs = mirror.references(_key(args), args.collection, row["entry_id"])
        approved = sum(r["approval"] == "author" for r in refs)
        profile = row.get("profile") or {}
        doc.append({**row, "references": refs})
        mark = "（來源已移除）" if row["missing_since"] else ""
        prompt = "有" if profile.get("visual_prompt") else "缺"
        lines.append(
            f"{row['entry_id']:>6}  {profile.get('name', row['name'])}{mark}  圖 {len(refs)}（作者核准 {approved}）  畫面描述 {prompt}"
        )
    _emit(args, doc, lines)


def _cmd_refs(args: argparse.Namespace) -> None:
    mirror = _mirror(args)
    entry = mirror.entry(_key(args), args.collection, _resolve_entry(mirror, args, args.entry))
    profile = entry.get("profile") or {}
    lines = [f"{entry['entry_id']}  {profile.get('name', entry['name'])}"]
    if profile.get("visual_prompt"):
        lines.append(f"畫面生成描述：{profile['visual_prompt']}")
    for n, ref in enumerate(entry["references"], 1):
        state = "作者核准" if ref["approval"] == "author" else "試作"
        where = ref["path"] or f"（未取得：{ref['error'] or '尚未下載'}）"
        lines.append(f"{n}. 圖片 {ref['media_id']}  {ref['role']:<10} {state}  {ref['title']}\n   {where}")
    _emit(args, entry, lines)


def _cmd_approve(args: argparse.Namespace) -> None:
    _mirror(args).set_approval(_key(args), args.collection, args.media, args.status)
    _emit(args, {"media_id": args.media, "approval": args.status}, [f"圖片 {args.media} → {args.status}"])


def _cmd_chapters(args: argparse.Namespace) -> None:
    refs = _source(args).list_documents(args.collection)
    _emit(args, [r.__dict__ for r in refs], [f"{r.document_id:>6}  {r.group}／{r.title}" for r in refs])


def _cmd_chapter(args: argparse.Namespace) -> None:
    source = _source(args)
    ref = find_document(source.list_documents(args.collection), args.volume, args.chapter)
    document = source.read_document(args.collection, ref.document_id)
    text_sha = _mirror(args).save_document(_key(args), args.collection, document)
    chosen = select_paragraphs(paragraphs(document.text), args.paragraphs)
    doc = {
        "collection_id": args.collection,
        "document_id": ref.document_id,
        "volume": ref.group,
        "title": ref.title,
        "revision": ref.revision,
        "text_sha256": text_sha,
        "paragraphs": [{"n": n, "text": text} for n, text in chosen],
    }
    _emit(args, doc, [f"# {ref.group}／{ref.title}（章節 {ref.document_id}）", *[f"[{n}] {t}" for n, t in chosen]])


def _cmd_cast(args: argparse.Namespace) -> None:
    import httpx

    from .client import base_url
    from .source_cast import cast_characters

    mirror = _mirror(args)
    entry_ids = [_resolve_entry(mirror, args, query) for query in args.entry]
    order = [part.strip() for part in args.order.split(",") if part.strip()] if args.order else None
    with httpx.Client(base_url=base_url(args.controller), timeout=60.0, trust_env=False) as client:
        report = cast_characters(
            client,
            mirror,
            source_key=_key(args),
            collection_id=args.collection,
            entry_ids=entry_ids,
            project_id=args.project,
            max_refs=args.max_refs,
            fields=args.field or DEFAULT_FIELDS,
            order=order,
            force=args.force,
        )
    lines = [f"專案 {report['project_id']}：素材庫新增 {len(report['library_added'])} 張"]
    lines += [
        f"{r['entry_id']} → {r['studio_entry_id']}  {r['status']}  rev {r['revision']}  參考 {len(r['references'])}"
        + "".join(f"\n   注意：{w}" for w in r["warnings"])
        for r in report["entries"]
    ]
    _emit(args, report, lines)


_COMMANDS = {
    "adapters": _cmd_adapters,
    "collections": _cmd_collections,
    "entries": _cmd_entries,
    "sync": _cmd_sync,
    "characters": _cmd_characters,
    "refs": _cmd_refs,
    "approve": _cmd_approve,
    "chapters": _cmd_chapters,
    "chapter": _cmd_chapter,
    "cast": _cmd_cast,
}


def run(args: argparse.Namespace) -> int:
    from phasyn_components.errors import ComponentError

    try:
        _COMMANDS[args.sources_cmd](args)
    except ExternalSourceError as exc:
        print(f"錯誤（{exc.kind}）：{exc.message}", file=sys.stderr)
        return EXIT_FAILED
    except ComponentError as exc:
        print(f"錯誤：[{exc.code}] {exc.message}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


__all__ = ["STORE_ENV", "add_parser", "default_store", "run"]
