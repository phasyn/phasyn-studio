"""步驟輸出快取的邊界：只在內容鍵完全相同時重用、重用的是同一批 FileRef
（下游收到的 bytes 與重新編碼相同）、檔案不見就照常呼叫、不跨不同載入身分的 Node、no_cache、刪除 run 不刪別的 run
或快取仍引用的檔案、清空快取。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from controller_support import (
    ENDPOINT_A,
    ENDPOINT_B,
    NODE_A,
    NODE_B,
    TYPE,
    FakeNode,
    Harness,
    descriptor,
    pipeline,
    step,
)
from phasyn_components import contracts, output_cache
from phasyn_components.files import FileStore

from phasyn_controller.purge import produced_files
from phasyn_controller.runner.output_cache import CACHE_FILE


LOAD = {"device": {"kind": "cpu", "id": "cpu", "resource_group": "cpu-0"}}
COND_PATH = "/api/components/cond/invoke"


def _identity(model: dict[str, Any]) -> str:
    identity = output_cache.loaded_identity(
        {
            "effective": {"load": LOAD},
            "model_identity": model,
            "runtime_identity": {"kind": "test"},
        }
    )
    assert identity is not None
    return identity


def _node(
    tmp_path: Path,
    node_id: str = NODE_A,
    endpoint: str = ENDPOINT_A,
    *,
    model: dict[str, Any] | None = None,
    cacheable: bool = True,
) -> FakeNode:
    model = model or {"model": "fake"}
    cond = descriptor(node_id, "cond")
    if cacheable:
        cond["facts"] = {"output_cache": output_cache.declaration("test-recipe-1")}
    cond["loaded_identity"] = _identity(model)
    dit = descriptor(node_id, "dit", resource_group="cpu-2")
    node = FakeNode(node_id, endpoint, [cond, dit])
    node.files = FileStore(tmp_path / f"node-{node_id[-2:]}", node_id)
    node.loaded_load = {"cond": LOAD}
    node.model_identity = model
    return node


def _text(value: str) -> dict[str, Any]:
    return {"text": {"type_id": TYPE, "value": value}}


async def _run(
    h: Harness,
    *,
    prompt: str = "a lantern",
    seed: int = 1,
    cond_node: str = NODE_A,
    **extra: Any,
) -> dict[str, Any]:
    params = dict(extra.pop("params", {}))
    body = pipeline(
        [
            step("cond", cond_node, "cond", params={"produce_file": True, **params}),
            step(
                "dit",
                NODE_A,
                "dit",
                params={"seed": seed},
                value={"from_step": "cond", "output": "value"},
            ),
        ]
    )
    run = await h.start_run(body, _text(prompt), **extra)
    done = await h.wait_run(run["run_id"])
    assert done["state"] == "succeeded", json.dumps(done, ensure_ascii=False)[:2000]
    return done


def _cond_calls(node: FakeNode) -> int:
    return sum(1 for c in node.calls if c["component_id"] == "cond")


def _dit_inputs(node: FakeNode) -> list[dict[str, Any]]:
    return [c["body"]["inputs"] for c in node.calls if c["component_id"] == "dit"]


def test_new_seed_reuses_the_same_conditioning_file(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            await h.add_node(node)
            first = await _run(h, seed=1)
            second = await _run(h, seed=2)
            assert _cond_calls(node) == 1  # the text encoder ran once
            made, reused = first["steps"]["cond"], second["steps"]["cond"]
            assert made["output_cache"]["hit"] is False
            assert made["output_cache"]["stored"] is True
            assert reused["output_cache"]["hit"] is True
            assert reused["output_cache"]["key"] == made["output_cache"]["key"]
            assert reused["output_cache"]["source"]["call_id"] == made["call_id"]
            assert reused["call_id"] is None and reused["attempts"] == []
            # byte identity: the denoise step of the cache-hit run reads the very FileRef (same sha256) the fresh
            # conditioning produced, so its inputs equal the fresh run's inputs
            fresh_ref = made["outputs"]["value"]["file"]
            hit_ref = reused["outputs"]["value"]["file"]
            assert hit_ref == fresh_ref
            assert node.files is not None
            payload = node.files.payload_path(hit_ref["file_id"]).read_bytes()
            assert output_cache.content(hit_ref)["sha256"] == fresh_ref["sha256"]
            assert len(payload) == fresh_ref["size_bytes"]
            dit_first, dit_second = _dit_inputs(node)
            assert dit_first == dit_second
            assert (
                reused["settings"] == made["settings"]
            )  # the receipt names what made the outputs
            report = (await h.client.get("/api/output-cache")).json()
            contracts.validate("OutputCacheReport", report)
            assert report["entries"] == 1 and report["items"][0]["hits"] == 1
            recipe = (await h.client.get(f"/api/runs/{second['run_id']}/recipe")).json()
            assert recipe["execution"]["steps"]["cond"]["output_cache"]["hit"] is True

    asyncio.run(scenario())


def test_any_numerics_input_changes_the_key(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            await h.add_node(node)
            await _run(h)
            await _run(h, prompt="another lantern")  # another prompt
            await _run(h, params={"width": 64})  # another parameter
            assert _cond_calls(node) == 3
            # another model revision: the Node reports another loaded identity and its calls another model identity
            node.model_identity = {"model": "fake", "revision": 2}
            node.components["cond"]["loaded_identity"] = _identity(node.model_identity)
            await h.add_node(node)
            await _run(h)
            assert _cond_calls(node) == 4
            await _run(h)  # now cached under the new identity
            assert _cond_calls(node) == 4

    asyncio.run(scenario())


def test_missing_cached_file_falls_back_to_a_call(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            await h.add_node(node)
            first = await _run(h)
            assert node.files is not None
            assert node.files.delete(
                first["steps"]["cond"]["outputs"]["value"]["file"]["file_id"]
            )
            second = await _run(h)
            assert _cond_calls(node) == 2
            assert second["steps"]["cond"]["output_cache"] == {
                "hit": False,
                "key": first["steps"]["cond"]["output_cache"]["key"],
                "stored": True,
            }
            third = await _run(h)
            assert _cond_calls(node) == 2  # the fresh file replaced the lost one
            assert (
                third["steps"]["cond"]["outputs"] == second["steps"]["cond"]["outputs"]
            )

    asyncio.run(scenario())


def test_never_crosses_nodes_with_another_loaded_identity(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node_a = _node(tmp_path)
            node_b = _node(tmp_path, NODE_B, ENDPOINT_B, model={"model": "other"})
            await h.add_node(node_a)
            await h.add_node(node_b)
            await _run(h, cond_node=NODE_A)
            done = await _run(h, cond_node=NODE_B)
            assert _cond_calls(node_b) == 1
            assert done["steps"]["cond"]["output_cache"]["hit"] is False

    asyncio.run(scenario())


def test_uncacheable_provider_and_no_cache_always_call(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path, cacheable=False)
            await h.add_node(node)
            await _run(h)
            done = await _run(h)
            assert (
                _cond_calls(node) == 2 and "output_cache" not in done["steps"]["cond"]
            )
            node.components["cond"]["facts"] = {
                "output_cache": output_cache.declaration("test-recipe-1")
            }
            await h.add_node(node)
            await _run(h, no_cache=True)
            await _run(h, no_cache=True)
            assert _cond_calls(node) == 4
            assert (await h.client.get("/api/output-cache")).json()["entries"] == 0

    asyncio.run(scenario())


def test_call_with_another_identity_than_its_key_is_not_stored(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            node.model_identity = {"model": "swapped under the descriptor"}
            await h.add_node(node)
            done = await _run(h)
            cache = done["steps"]["cond"]["output_cache"]
            assert (
                cache["stored"] is False
                and cache["skipped_reason"] == "identity_changed"
            )
            await _run(h)
            assert _cond_calls(node) == 2

    asyncio.run(scenario())


def test_purge_keeps_cached_and_foreign_files_and_clear_forgets(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            await h.add_node(node)
            first = await _run(h)
            second = await _run(h, seed=2)
            cond_ref = first["steps"]["cond"]["outputs"]["value"]["file"]
            # the cache-hit run did not produce the conditioning file: purging it never deletes it
            assert all(
                item["file_id"] != cond_ref["file_id"]
                for item in produced_files(second)
            )
            resp = await h.client.delete(f"/api/runs/{second['run_id']}")
            assert resp.status_code == 200, resp.text
            # the run that made it keeps the file while the cache names it
            plan = (
                await h.client.delete(
                    f"/api/runs/{first['run_id']}", params={"dry_run": "true"}
                )
            ).json()
            kept = [f for f in plan["files"] if f["file_id"] == cond_ref["file_id"]]
            assert kept and kept[0]["status"] == "kept"
            stored = json.loads((tmp_path / "ctl" / "config" / CACHE_FILE).read_bytes())
            assert stored["entries"][0]["outputs"]["value"]["file"] == cond_ref
            bad = await h.client.delete("/api/output-cache", params={"key": "x"})
            assert bad.status_code == 422
            cleared = (await h.client.delete("/api/output-cache")).json()
            assert cleared == {"removed": 1, "entries": 0}
            plan = (
                await h.client.delete(
                    f"/api/runs/{first['run_id']}", params={"dry_run": "true"}
                )
            ).json()
            planned = [f for f in plan["files"] if f["file_id"] == cond_ref["file_id"]]
            assert planned and planned[0]["status"] == "planned"

    asyncio.run(scenario())


def test_cache_survives_a_controller_restart(tmp_path: Path) -> None:
    async def scenario() -> None:
        node = _node(tmp_path)
        async with Harness(tmp_path / "ctl") as h1:
            await h1.add_node(node)
            await _run(h1)
        async with Harness(tmp_path / "ctl", router=h1.router) as h2:
            await h2.add_node(node)
            done = await _run(h2, seed=9)
            assert done["steps"]["cond"]["output_cache"]["hit"] is True
            assert _cond_calls(node) == 1

    asyncio.run(scenario())


def test_disabled_by_config(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(
            tmp_path / "ctl", output_cache={"max_entries": 0, "max_bytes": 0}
        ) as h:
            node = _node(tmp_path)
            await h.add_node(node)
            await _run(h)
            await _run(h)
            assert _cond_calls(node) == 2
            assert (await h.client.get("/api/output-cache")).json()["enabled"] is False

    asyncio.run(scenario())


def test_lru_cap_forgets_the_oldest_entry(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with Harness(
            tmp_path / "ctl", output_cache={"max_entries": 1, "max_bytes": 1 << 30}
        ) as h:
            node = _node(tmp_path)
            await h.add_node(node)
            await _run(h, prompt="one")
            await _run(h, prompt="two")
            await _run(h, prompt="one")
            assert _cond_calls(node) == 3  # "one" was forgotten when "two" came in
            assert (await h.client.get("/api/output-cache")).json()["entries"] == 1

    asyncio.run(scenario())


def test_outputs_naming_a_controller_upload_are_reused(tmp_path: Path) -> None:
    """A conditioning output names the reference image uploaded to the Controller: the entry must still hit.

    Regression: the Controller-side existence check read ``meta["sha256"]`` while meta.json keeps the FileRef under
    ``fileref``, so every such entry counted as a missing file, was forgotten and stored again on every run.
    """

    async def scenario() -> None:
        async with Harness(tmp_path / "ctl") as h:
            node = _node(tmp_path)
            await h.add_node(node)
            resp = await h.client.post(
                "/api/files", params={"media_type": "image/png"}, content=b"png bytes"
            )
            assert resp.status_code == 201, resp.text
            upload = resp.json()
            assert upload["node_id"] == h.ctl.instance_id
            body = pipeline([step("cond", NODE_A, "cond")])
            body["inputs"][0]["transport"] = "either"
            inputs = {"text": {"type_id": TYPE, "file": upload}}  # echoed as the output
            runs = []
            for _ in range(2):
                run = await h.start_run(body, inputs)
                runs.append(await h.wait_run(run["run_id"]))
            assert runs[1]["steps"]["cond"]["outputs"]["value"]["file"] == upload
            assert runs[1]["steps"]["cond"]["output_cache"]["hit"] is True
            assert _cond_calls(node) == 1

    asyncio.run(scenario())
