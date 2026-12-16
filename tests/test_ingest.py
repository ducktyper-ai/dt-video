from pathlib import Path

from quackvideo.capabilities.pipeline import IngestRequest, IngestTool
from quackvideo.capabilities.support import ToolRunner
from quackvideo.domain.enums import ContentProfile, PipelineStage
from quackvideo.domain.models import ProjectConfig, SourceAsset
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
    return str(ToolRunner().run(IngestTool(), request, workspace).status.value)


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
