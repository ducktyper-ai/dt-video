from pathlib import Path
from typing import Any

import pytest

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


def _record_legacy(store: ArtifactStore, episode_id: str, *, strip_text_hash: bool) -> None:
    state = store.load_state(episode_id)
    state.stages[PipelineStage.ANALYZE.value].input_hash = "none"
    store.write_state(state)
    if strip_text_hash:
        review = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")
        for moment in review["moments"]:
            moment.pop("text_sha256", None)
        store.write_json(episode_id, PipelineStage.REVIEW, "review.json", review)


def _retranscribe(store: ArtifactStore, episode_id: str) -> None:
    transcript = store.read_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json")
    for segment in transcript["segments"]:
        segment["text"] = "Completely different words. " + segment["text"]
    store.write_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)


def test_unrecorded_inputs_with_decisions_are_not_assumed_unchanged(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import AnalyzeTool, EpisodeRequest

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    _record_legacy(store, episode_id, strip_text_hash=True)

    result = ToolRunner().run(
        AnalyzeTool(), EpisodeRequest(episode_id=episode_id, workspace=tmp_workspace), tmp_workspace
    )

    assert result.status.value == "error"
    review = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")
    assert {m["moment_id"]: m["status"] for m in review["moments"]}[moment_id] == "approved"


def test_decision_survives_unchanged_text_when_the_record_is_old(tmp_workspace: Path) -> None:
    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    _record_legacy(store, episode_id, strip_text_hash=False)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert (moment.status, moment.notes) == (MomentStatus.APPROVED, "keep")


def test_decision_is_dropped_when_the_moment_text_changed(tmp_workspace: Path) -> None:
    store, episode_id, _ = _analyzed_with_approval(tmp_workspace)
    _retranscribe(store, episode_id)

    review = _analyze(tmp_workspace, episode_id)

    assert {moment.status for moment in review.moments} == {MomentStatus.PENDING}


def test_decision_is_dropped_when_only_the_tail_of_the_window_changed(tmp_workspace: Path) -> None:
    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    transcript = store.read_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json")
    end = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")["moments"][0]["end"]
    inside = [segment for segment in transcript["segments"] if segment["end"] <= end]
    inside[-1]["text"] += " And one more sentence."
    store.write_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert moment.status == MomentStatus.PENDING


def test_imported_metrics_are_applied_and_decision_kept(tmp_workspace: Path) -> None:
    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    metrics = [{"moment_id": moment_id, "platform": "tiktok", "views": 1000, "retention_3s": 0.8}]
    store.write_json(episode_id, PipelineStage.PACKAGE, "metrics.json", metrics)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert moment.scores.prior_performance > 0
    assert moment.status == MomentStatus.APPROVED


def test_decision_is_dropped_when_text_changes_inside_edited_bounds(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    original_end = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")["moments"][0]["end"]
    ToolRunner().run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=episode_id, workspace=tmp_workspace, moment_id=moment_id, end=original_end + 16),
        tmp_workspace,
    )
    transcript = store.read_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json")
    beyond = [s for s in transcript["segments"] if original_end <= s["start"] < original_end + 16]
    assert beyond
    beyond[0]["text"] += " Changed after approval."
    store.write_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json", transcript)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert moment.status == MomentStatus.PENDING


def test_edited_bounds_keep_the_decision_when_the_text_is_unchanged(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    original_end = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")["moments"][0]["end"]
    ToolRunner().run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=episode_id, workspace=tmp_workspace, moment_id=moment_id, end=original_end + 16),
        tmp_workspace,
    )
    state = store.load_state(episode_id)
    state.stages[PipelineStage.ANALYZE.value].input_hash = "none"
    store.write_state(state)

    moment = _analyze(tmp_workspace, episode_id).by_id(moment_id)

    assert (moment.status, moment.end) == (MomentStatus.APPROVED, original_end + 16)


def test_review_action_is_refused_when_the_transcript_changed_since_analysis(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool, ReviewRejectTool

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    review_before = store.read_json(episode_id, PipelineStage.REVIEW, "review.json")
    _retranscribe(store, episode_id)

    for tool in (ReviewApproveTool(), ReviewRejectTool()):
        result = ToolRunner().run(
            tool,
            ReviewActionRequest(episode_id=episode_id, workspace=tmp_workspace, moment_id=moment_id),
            tmp_workspace,
        )
        assert result.status.value == "error"
    assert store.read_json(episode_id, PipelineStage.REVIEW, "review.json") == review_before


def test_review_action_is_refused_on_a_review_not_made_by_analyze(tmp_workspace: Path) -> None:
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    _record_legacy(store, episode_id, strip_text_hash=True)

    result = ToolRunner().run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=episode_id, workspace=tmp_workspace, moment_id=moment_id),
        tmp_workspace,
    )

    assert result.status.value == "error"


def test_review_action_digest_comes_from_the_transcript_it_checked(
    tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from quackvideo.analysis.captions import window_digest
    from quackvideo.capabilities.pipeline import ReviewActionRequest, ReviewApproveTool
    from quackvideo.domain.models import Transcript

    store, episode_id, moment_id = _analyzed_with_approval(tmp_workspace)
    checked = Transcript.model_validate(store.read_json(episode_id, PipelineStage.TRANSCRIBE, "transcript.json"))
    real_read = ArtifactStore.read_json

    def read_json_after_a_rewrite(self: ArtifactStore, episode: str, stage: PipelineStage, name: str) -> Any:
        if name == "review.json":
            # The review is read right after the freshness check; replace the transcript at that moment.
            _retranscribe(store, episode_id)
        return real_read(self, episode, stage, name)

    monkeypatch.setattr(ArtifactStore, "read_json", read_json_after_a_rewrite)
    result = ToolRunner().run(
        ReviewApproveTool(),
        ReviewActionRequest(episode_id=episode_id, workspace=tmp_workspace, moment_id=moment_id),
        tmp_workspace,
    )
    monkeypatch.undo()

    assert result.data
    moment = result.data.by_id(moment_id)
    assert moment.text_sha256 == window_digest(checked, moment.start, moment.end)
    assert {m.status for m in _analyze(tmp_workspace, episode_id).moments} == {MomentStatus.PENDING}
