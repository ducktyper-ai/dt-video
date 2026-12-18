import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from quackvideo.capabilities import pipeline
from quackvideo.capabilities.pipeline import IngestRequest, IngestTool
from quackvideo.capabilities.support import ToolRunner
from quackvideo.domain.enums import ContentProfile, PipelineStage
from quackvideo.domain.models import ProbeResult, ProjectConfig, SourceAsset
from quackvideo.store import ArtifactStore, sha256_file


def _ingested(workspace: Path) -> tuple[ArtifactStore, str, Path]:
    store = ArtifactStore(ProjectConfig(workspace=workspace))
    state = store.create_episode("talk", ContentProfile.SOCIAL)
    source = workspace / "talk.mp4"
    source.write_bytes(b"first recording")
    state.source = SourceAsset(
        path=source,
        sha256=sha256_file(source),
        content_type="video/mp4",
        size_bytes=source.stat().st_size,
        original_name=source.name,
    )
    store.mark_stage(state, PipelineStage.INGEST, "success", state.source.sha256, [], "ingested")
    return store, state.episode_id, source


def _ingest(workspace: Path, source: Path) -> str:
    request = IngestRequest(source=source, profile=ContentProfile.SOCIAL, title="talk", workspace=workspace)
    result = ToolRunner().run(IngestTool(), request, workspace)
    return str(result.status.value)


def test_ingest_same_recording_keeps_episode(tmp_workspace: Path) -> None:
    store, episode_id, source = _ingested(tmp_workspace)
    before = store.load_state(episode_id)

    assert _ingest(tmp_workspace, source) == "success"
    assert store.load_state(episode_id) == before


def test_ingest_other_recording_with_same_title_is_refused(tmp_workspace: Path) -> None:
    store, episode_id, _ = _ingested(tmp_workspace)
    before = store.load_state(episode_id)
    other = tmp_workspace / "other.mp4"
    other.write_bytes(b"second recording")

    assert _ingest(tmp_workspace, other) == "error"
    assert store.load_state(episode_id) == before


def test_concurrent_ingest_with_same_title_admits_one(tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow_probe(path: Path) -> ProbeResult:
        time.sleep(0.3)
        return ProbeResult(path=path, duration=10.0, has_video=True, has_audio=True)

    monkeypatch.setattr(pipeline, "_engine", lambda: SimpleNamespace(probe=slow_probe))
    monkeypatch.setattr(pipeline, "detect_black", lambda engine, path: [])
    monkeypatch.setattr(pipeline, "detect_silence", lambda engine, path: [])
    sources = [tmp_workspace / "a.mp4", tmp_workspace / "b.mp4"]
    for source in sources:
        source.write_bytes(source.name.encode())

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda source: _ingest(tmp_workspace, source), sources))

    assert sorted(statuses) == ["error", "success"]


def test_missing_source_is_reported_as_missing(tmp_workspace: Path) -> None:
    store, episode_id, _ = _ingested(tmp_workspace)
    before = store.load_state(episode_id)

    request = IngestRequest(
        source=tmp_workspace / "gone.mp4", profile=ContentProfile.SOCIAL, title="talk", workspace=tmp_workspace
    )
    result = ToolRunner().run(IngestTool(), request, tmp_workspace)

    assert result.status.value == "error"
    assert "not found" in result.human_message
    assert store.load_state(episode_id) == before


def test_ingest_restores_a_missing_workspace_recording(tmp_workspace: Path) -> None:
    store, episode_id, source = _ingested(tmp_workspace)
    before = store.load_state(episode_id)
    source.unlink()
    original = tmp_workspace / "original" / "talk.mp4"
    original.parent.mkdir()
    original.write_bytes(b"first recording")

    assert _ingest(tmp_workspace, original) == "success"
    assert source.read_bytes() == b"first recording"
    assert store.load_state(episode_id) == before


def test_ingest_restores_a_changed_workspace_recording(tmp_workspace: Path) -> None:
    store, episode_id, source = _ingested(tmp_workspace)
    original = tmp_workspace / "original.mp4"
    original.write_bytes(b"first recording")
    source.write_bytes(b"damaged")

    assert _ingest(tmp_workspace, original) == "success"
    assert source.read_bytes() == b"first recording"


def test_restore_that_fails_the_saved_digest_is_an_error_and_keeps_nothing(
    tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, episode_id, source = _ingested(tmp_workspace)
    original = tmp_workspace / "original.mp4"
    original.write_bytes(b"first recording")
    source.unlink()

    def corrupt_copy(src: Path, dst: Path) -> None:
        Path(dst).write_bytes(b"not the recording")

    monkeypatch.setattr(pipeline.shutil, "copy2", corrupt_copy)

    assert _ingest(tmp_workspace, original) == "error"
    assert not source.exists()
    assert not list(source.parent.glob("*.restoring"))


def test_failed_restore_copy_leaves_no_staged_file(tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, episode_id, source = _ingested(tmp_workspace)
    original = tmp_workspace / "original.mp4"
    original.write_bytes(b"first recording")
    source.unlink()

    def half_copy(src: Path, dst: Path) -> None:
        Path(dst).write_bytes(b"first rec")
        raise OSError("disk full")

    monkeypatch.setattr(pipeline.shutil, "copy2", half_copy)

    assert _ingest(tmp_workspace, original) == "error"
    assert not list(source.parent.glob("*.restoring"))
