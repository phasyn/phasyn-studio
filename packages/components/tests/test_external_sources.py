"""External source adapters, the shared contract, profiles, scenes and the additive mirror."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from phasyn_components.external_sources import (
    ExternalSourceError,
    SourceMirror,
    character_profile,
    create_source,
    discover,
    mirror as mirror_module,
)
from phasyn_components.external_sources.casting import (
    creative_fields,
    pick_references,
    studio_entry_id,
)
from phasyn_components.external_sources.contract import ContractSample, SourceContract
from phasyn_components.external_sources.folder import FolderSource
from phasyn_components.external_sources.imagesize import image_size
from phasyn_components.external_sources.novel_studio import NovelStudioSource
from phasyn_components.external_sources.registry import (
    AdapterSpec,
    resolve_options,
)
from phasyn_components.external_sources.scenes import (
    chinese_numeral,
    find_document,
    paragraphs,
    select_paragraphs,
)
from phasyn_components.testing.novel_studio_fake import (
    BAR,
    CHARACTER_BODY,
    FakeLibrary,
    FakeNovelStudio,
    tiny_png,
)


@pytest.fixture
def fake() -> Iterator[FakeNovelStudio]:
    with FakeNovelStudio() as server:
        yield server


def _closed_port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


# --------------------------------------------------------------------------- contract suite
class _NovelStudioContract(SourceContract):
    send_roles = True

    @pytest.fixture(autouse=True)
    def _server(self) -> Iterator[None]:
        library = FakeLibrary.sample()
        library.send_roles = self.send_roles
        with FakeNovelStudio(library) as server:
            self.server = server
            yield

    def make_source(self) -> NovelStudioSource:
        return NovelStudioSource(self.server.url, timeout_s=5)

    def sample(self) -> ContractSample:
        return ContractSample(
            collection_id="7", entry_id="31", media_id="2", document_id="12"
        )

    def make_unavailable_source(self) -> NovelStudioSource:
        return NovelStudioSource(_closed_port(), timeout_s=2)


class TestNovelStudioContract(_NovelStudioContract):
    pass


class TestNovelStudioWithoutRolesContract(_NovelStudioContract):
    send_roles = False


def write_folder(root: Path) -> Path:
    (root / "images").mkdir(parents=True)
    (root / "text").mkdir()
    (root / "images" / "hero.png").write_bytes(tiny_png(9))
    (root / "text" / "c1.md").write_text("one\n\ntwo", encoding="utf-8")
    manifest = {
        "title": "Example",
        "collections": [
            {
                "id": "demo",
                "title": "Demo",
                "entries": [
                    {
                        "id": "hero",
                        "kind": "character",
                        "name": "Hero",
                        "body": CHARACTER_BODY,
                        "media": [
                            {"id": "hero-1", "file": "images/hero.png", "title": "Hero", "role": "portrait",
                             "author_approved": True},
                            {"id": "hero-2", "file": "images/missing.png", "title": "Gone"},
                        ],
                    }
                ],
                "documents": [{"id": "c1", "title": "Chapter 1", "group": "Volume 1", "file": "text/c1.md"}],
            }
        ],
    }  # fmt: skip
    (root / "source.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


class TestFolderContract(SourceContract):
    @pytest.fixture(autouse=True)
    def _folder(self, tmp_path: Path) -> None:
        self.root = write_folder(tmp_path / "src")
        self.tmp = tmp_path

    def make_source(self) -> FolderSource:
        return FolderSource(self.root)

    def sample(self) -> ContractSample:
        return ContractSample(
            collection_id="demo", entry_id="hero", media_id="hero-1", document_id="c1"
        )

    def make_unavailable_source(self) -> FolderSource:
        return FolderSource(self.tmp / "nowhere")


# --------------------------------------------------------------------------- adapter details
def test_novel_studio_roles_fall_back_to_titles_and_author_mark(
    fake: FakeNovelStudio,
) -> None:
    fake.library.send_roles = False
    entry = NovelStudioSource(fake.url).read_entry("7", "31")
    assert [(m.media_id, m.role, m.author_approved) for m in entry.media] == [
        ("1", "portrait", False),
        ("2", "reference", True),
    ]
    fake.library.send_roles = True
    fake.library.codex[7][0]["imageRoles"] = ["expression", "bogus"]
    entry = NovelStudioSource(fake.url).read_entry("7", "31")
    assert [m.role for m in entry.media] == ["expression", "reference"]
    fake.library.codex[7][0]["imageRoles"] = ["other", "other"]  # the service default
    entry = NovelStudioSource(fake.url).read_entry("7", "31")
    assert [m.role for m in entry.media] == ["portrait", "reference"]


def test_novel_studio_error_classification(fake: FakeNovelStudio) -> None:
    source = NovelStudioSource(fake.url, timeout_s=2)
    with pytest.raises(ExternalSourceError) as missing_work:
        source.list_entries("999")
    assert (
        missing_work.value.kind == "not_found" and "作品" in missing_work.value.message
    )
    assert missing_work.value.to_component_error().code == "NOT_FOUND"
    del fake.library.assets[103]
    with pytest.raises(ExternalSourceError) as missing_asset:
        source.fetch_media("7", "3")
    assert missing_asset.value.kind == "media_missing"
    with pytest.raises(ExternalSourceError) as down:
        NovelStudioSource(_closed_port(), timeout_s=2).list_collections()
    assert down.value.kind == "unavailable" and down.value.code == "RUNTIME_UNAVAILABLE"
    fake.library.delay_s = 1.0
    with pytest.raises(ExternalSourceError) as slow:
        NovelStudioSource(fake.url, timeout_s=0.2).list_collections()
    assert slow.value.kind == "timeout"


def test_novel_studio_rejects_bad_addresses() -> None:
    for url in (
        "ftp://127.0.0.1:1",
        "http://user:pw@127.0.0.1:1",
        "http://127.0.0.1:1/?q=1",
    ):
        with pytest.raises(ExternalSourceError) as bad:
            NovelStudioSource(url)
        assert bad.value.kind == "config"


def test_novel_studio_reads_only(fake: FakeNovelStudio) -> None:
    source = NovelStudioSource(fake.url)
    source.list_collections()
    source.list_entries("7")
    source.fetch_media("7", "1")
    source.read_document("7", "12")
    assert fake.library.requests  # every request reached the GET-only fake
    with pytest.raises(ExternalSourceError) as other_work:
        source.read_document("8", "12")
    assert other_work.value.kind == "not_found"


# --------------------------------------------------------------------------- registry
def test_registry_builtins_options_and_entry_points(fake: FakeNovelStudio) -> None:
    source = create_source("novel-studio", env={"PHASYN_NOVEL_STUDIO_URL": fake.url})
    assert source.describe().location == fake.url
    explicit = create_source(
        "novel-studio", {"base_url": fake.url}, env={"PHASYN_NOVEL_STUDIO_URL": "x"}
    )
    assert explicit.describe().location == fake.url
    with pytest.raises(ExternalSourceError) as unknown:
        resolve_options(discover().adapters["folder"], {"colour": "red"})
    assert unknown.value.kind == "config"

    spec = AdapterSpec("demo-wiki", "Demo", lambda opts: FolderSource(opts["root"]))

    class Point:
        def __init__(self, name: str, target: object) -> None:
            self.name, self.value, self._target = name, f"demo:{name}", target

        def load(self) -> object:
            if isinstance(self._target, Exception):
                raise self._target
            return self._target

    def points() -> list[Point]:
        return [
            Point("demo-wiki", spec),
            Point("broken", ImportError("no module")),
            Point("odd", 42),
        ]

    found = discover(points)
    assert "demo-wiki" in found.adapters and "novel-studio" in found.adapters
    assert set(found.problems) == {"broken", "odd"}
    with pytest.raises(ExternalSourceError) as missing:
        create_source("nope", discovery=found)
    assert missing.value.kind == "config"


# --------------------------------------------------------------------------- profiles, scenes
def test_character_profile_uses_the_first_matching_sections() -> None:
    profile = character_profile(f"甲{BAR}甲-測試-角色", "摘要", CHARACTER_BODY)
    assert profile.name == "甲"
    assert profile.aliases == ("甲-測試-角色",)
    assert (profile.race, profile.age, profile.height) == (
        "測試族",
        "十歲",
        "120cm，嬌小",
    )
    assert profile.forms_of_address == "小甲"
    assert profile.visual_prompt == "藍色短髮、灰色眼睛、白色上衣。"
    assert profile.open_questions == ("身高是否固定。", "服裝季節版本。")
    assert "藍色短髮" in profile.appearance
    empty = character_profile("乙", "", "")
    assert empty.visual_prompt == "" and empty.aliases == ()


def test_scene_lookup_and_paragraphs(fake: FakeNovelStudio) -> None:
    assert [chinese_numeral(n) for n in (1, 10, 16, 20, 105, 110)] == [
        "一", "十", "十六", "二十", "一百零五", "一百一十",
    ]  # fmt: skip
    refs = NovelStudioSource(fake.url).list_documents("7")
    assert find_document(refs, "第一卷", "3").document_id == "12"
    assert find_document(refs, "1", "第三話").document_id == "12"
    assert find_document(refs, "", "0").document_id == "11"
    with pytest.raises(ExternalSourceError) as missing:
        find_document(refs, "第一卷", "17")
    assert missing.value.kind == "not_found"
    items = paragraphs("天亮了。\n花開了。\n\n鳥叫了。")
    assert select_paragraphs(items, "2-3") == [(2, "花開了。"), (3, "鳥叫了。")]
    with pytest.raises(ExternalSourceError):
        select_paragraphs(items, "3-9")


def test_image_size_reads_png_headers() -> None:
    assert image_size(tiny_png(1, width=5, height=4)) == (5, 4)
    assert image_size(b"not an image") is None


# --------------------------------------------------------------------------- mirror
def test_mirror_sync_is_incremental_deduplicated_and_additive(
    fake: FakeNovelStudio, tmp_path: Path
) -> None:
    mirror = SourceMirror(tmp_path / "mirror")
    source = NovelStudioSource(fake.url)
    first = mirror.sync(source, "ns", "7", kinds=["character"])
    assert sorted(first.entries_added) == ["31", "32", "33"]
    assert sorted(first.media_downloaded + first.media_reused) == ["1", "2", "3", "4"]
    assert len(first.media_reused) == 1  # picture 4 has the bytes of picture 1
    assert (
        len(list((tmp_path / "mirror" / "blobs").rglob("*"))) - 3 == 3
    )  # 3 blobs in 3 dirs

    again = mirror.sync(NovelStudioSource(fake.url), "ns", "7", kinds=["character"])
    assert (again.entries_added, again.entries_updated, again.media_downloaded) == (
        [],
        [],
        [],
    )
    assert again.entries_unchanged == 3 and again.media_unchanged == 4

    refs = mirror.references("ns", "7", "31")
    assert [(r["media_id"], r["approval"]) for r in refs] == [
        ("2", "author"),
        ("1", "trial"),
    ]
    assert refs[0]["width"] == 3 and Path(refs[0]["path"]).is_file()
    mirror.set_approval("ns", "7", "1", "author")

    lib = fake.library
    lib.codex[7][1]["body"] = "## 外觀\n紅髮。"
    lib.codex[7][1]["updatedAt"] = 2
    lib.assets[103] = tiny_png(30)
    lib.images[7][2].update(byteSize=len(lib.assets[103]), updatedAt=2)
    lib.codex[7] = [row for row in lib.codex[7] if row["id"] != 33]
    third = mirror.sync(NovelStudioSource(fake.url), "ns", "7", kinds=["character"])
    assert third.entries_updated == ["32"] and third.entries_missing == ["33"]
    assert third.media_downloaded == ["3"]
    kept = {row["entry_id"]: row for row in mirror.entries("ns", "7")}
    assert kept["33"]["missing_since"] is not None  # never deleted
    assert (
        mirror.references("ns", "7", "31")[1]["approval"] == "author"
    )  # Studio decision kept
    assert mirror.entry("ns", "7", "31")["profile"]["visual_prompt"].startswith(
        "藍色短髮"
    )


def test_mirror_records_missing_pictures_and_aborts_when_down(
    fake: FakeNovelStudio, tmp_path: Path
) -> None:
    del fake.library.assets[102]
    mirror = SourceMirror(tmp_path / "mirror")
    report = mirror.sync(NovelStudioSource(fake.url), "ns", "7")
    assert {"media_id": "2", "kind": "media_missing"}.items() <= report.failures[
        0
    ].items()
    assert [r["path"] is None for r in mirror.references("ns", "7", "31")] == [
        True,
        False,
    ]
    with pytest.raises(ExternalSourceError) as down:
        mirror.sync(NovelStudioSource(_closed_port(), timeout_s=2), "ns", "7")
    assert down.value.kind == "unavailable"
    with pytest.raises(ExternalSourceError) as missing:
        mirror.sync(NovelStudioSource(fake.url), "ns", "999")
    assert missing.value.kind == "not_found"


def test_casting_fields_and_reference_choice(
    fake: FakeNovelStudio, tmp_path: Path
) -> None:
    mirror = SourceMirror(tmp_path / "mirror")
    mirror.sync(NovelStudioSource(fake.url), "novel studio", "7")
    hero = mirror.entry("novel studio", "7", "31")
    fields, warnings = creative_fields(hero)
    assert (
        fields == {"visual_prompt": "藍色短髮、灰色眼睛、白色上衣。"} and warnings == []
    )
    plain, notes = creative_fields(mirror.entry("novel studio", "7", "33"))
    assert plain == {"summary": "丙 的摘要"} and notes
    picked = pick_references(hero["references"], max_refs=1)
    assert [r["media_id"] for r in picked] == ["2"]
    assert [
        r["media_id"]
        for r in pick_references(hero["references"], max_refs=2, order=["1", "2"])
    ] == ["1", "2"]
    with pytest.raises(ExternalSourceError):
        pick_references(hero["references"], max_refs=2, order=["3"])
    assert studio_entry_id("novel studio", "7", "31") == "ext.novel-studio.7.31"


def test_mapping_upgrade_rereads_unchanged_entries(
    fake: FakeNovelStudio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SourceMirror(tmp_path / "mirror")
    store.sync(NovelStudioSource(fake.url), "ns", "7")
    monkeypatch.setattr(
        mirror_module, "MAPPING_VERSION", mirror_module.MAPPING_VERSION + 1
    )
    report = store.sync(NovelStudioSource(fake.url), "ns", "7")
    assert (
        report.entries_added == [] and report.entries_unchanged == 4
    )  # re-read, same content
    assert report.media_downloaded == []
