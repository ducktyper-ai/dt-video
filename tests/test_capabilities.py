from pathlib import Path

from quackvideo.capabilities.pipeline import MetricsImportRequest, MetricsImportTool
from quackvideo.capabilities.support import ToolRunner
from quackvideo.domain.enums import ContentProfile, MomentStatus, PipelineStage
from quackvideo.domain.models import Moment, MomentScores, ProjectConfig, ReviewManifest
from quackvideo.store import ArtifactStore


def test_metrics_import_csv(tmp_workspace: Path) -> None:
    store = ArtifactStore(ProjectConfig(workspace=tmp_workspace))
    state = store.create_episode("metrics", ContentProfile.SOCIAL)
    csv_path = tmp_workspace / "metrics.csv"
    csv_path.write_text("moment_id,platform,views,retention_3s\nm1,tiktok,1000,0.8\n", encoding="utf-8")
    result = ToolRunner().run(
        MetricsImportTool(),
        MetricsImportRequest(episode_id=state.episode_id, workspace=tmp_workspace, path=csv_path),
        tmp_workspace,
    )
    assert result.status == "success"
    assert result.data
    assert result.data[0].views == 1000


def test_review_approve_reject(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import (
        ReviewActionRequest,
        ReviewApproveTool,
        ReviewRejectTool,
    )

    store = ArtifactStore(ProjectConfig(workspace=tmp_workspace))
    state = store.create_episode("review", ContentProfile.TUTORIAL)
    review = ReviewManifest(
        episode_id=state.episode_id,
        moments=[
            Moment(
                moment_id="m001",
                start=0,
                end=12,
                title="Hook",
                hook="Why this matters",
                rationale="test",
                scores=MomentScores(hook=0.9),
            )
        ],
    )
    store.write_json(state.episode_id, PipelineStage.REVIEW, "review.json", review)
    store.write_json(state.episode_id, PipelineStage.ANALYZE, "review.json", review)
    runner = ToolRunner()
    approved = runner.run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=state.episode_id, workspace=tmp_workspace, moment_id="m001"),
        tmp_workspace,
    )
    assert approved.status == "success"
    assert approved.data and approved.data.moments[0].status == MomentStatus.APPROVED
    rejected = runner.run(
        ReviewRejectTool(),
        ReviewActionRequest(episode_id=state.episode_id, workspace=tmp_workspace, moment_id="m001", notes="weak"),
        tmp_workspace,
    )
    assert rejected.data and rejected.data.moments[0].status == MomentStatus.REJECTED


def test_rerun_keeps_review_decisions(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import AnalyzeTool, EpisodeRequest, ReviewActionRequest, ReviewApproveTool
    from quackvideo.providers.transcription import get_transcription_provider

    store = ArtifactStore(ProjectConfig(workspace=tmp_workspace))
    state = store.create_episode("rerun", ContentProfile.TALKING_HEAD)
    transcript = get_transcription_provider("fake", None).transcribe("unused", 120.0, "en", "abc")
    store.write_json(state.episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)
    runner = ToolRunner()
    request = EpisodeRequest(episode_id=state.episode_id, workspace=tmp_workspace)
    first = runner.run(AnalyzeTool(), request, tmp_workspace)
    assert first.data
    moment_id = first.data.moments[0].moment_id
    runner.run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=state.episode_id, workspace=tmp_workspace, moment_id=moment_id),
        tmp_workspace,
    )

    second = runner.run(AnalyzeTool(), request, tmp_workspace)

    assert second.data
    assert second.data.by_id(moment_id).status == MomentStatus.APPROVED


def _analyzed_with_approval(workspace: Path) -> tuple[ArtifactStore, str, str]:
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool
    from quackvideo.providers.transcription import get_transcription_provider

    store = ArtifactStore(ProjectConfig(workspace=workspace))
    episode_id = store.create_episode("decisions", ContentProfile.TALKING_HEAD).episode_id
    transcript = get_transcription_provider("fake", None).transcribe("unused", 120.0, "en", "abc")
    store.write_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)
    moment_id = _analyze(workspace, episode_id).moments[0].moment_id
    ToolRunner().run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=episode_id, workspace=workspace, moment_id=moment_id, notes="keep"),
        workspace,
    )
    return store, episode_id, moment_id


def _analyze(workspace: Path, episode_id: str) -> ReviewManifest:
    from quackvideo.capabilities.pipeline import AnalyzeTool, EpisodeRequest

    request = EpisodeRequest(episode_id=episode_id, workspace=workspace)
    result = ToolRunner().run(AnalyzeTool(), request, workspace)
    assert result.data
    return result.data


def _record_legacy_key(store: ArtifactStore, episode_id: str) -> None:
    state = store.load_state(episode_id)
    state.stages[PipelineStage.ANALYZE.value].input_hash = "none"
    store.write_state(state)


def test_legacy_analysis_keeps_decision_on_unchanged_moment(tmp_workspace: Path) -> None:
    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    _record_legacy_key(store, episode_id)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert (moment.status, moment.notes) == (MomentStatus.APPROVED, "keep")


def test_legacy_analysis_drops_decision_after_retranscription(tmp_workspace: Path) -> None:
    store, episode_id, _ = _analyzed_with_approval(tmp_workspace)
    _record_legacy_key(store, episode_id)
    transcript = store.read_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json")
    for segment in transcript["segments"]:
        segment["text"] = "Completely different words. " + segment["text"]
    store.write_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)

    review = _analyze(tmp_workspace, episode_id)

    assert {moment.status for moment in review.moments} == {MomentStatus.PENDING}


def test_imported_metrics_are_applied_and_decision_kept(tmp_workspace: Path) -> None:
    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    metrics = [{"moment_id": moment_id, "platform": "tiktok", "views": 1000, "retention_3s": 0.8}]
    store.write_json(episode_id, PipelineStage.PACKAGE, "metrics.json", metrics)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert moment.scores.prior_performance > 0
    assert moment.status == MomentStatus.APPROVED
