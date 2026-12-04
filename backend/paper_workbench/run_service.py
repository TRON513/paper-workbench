"""Application rules for scheduling and reviewing version-pinned research runs."""

from .config import Settings
from .config_support import get_model_config
from .contracts import ReviewRequest, RunRequest, guides_for
from .library_store import LibraryStore
from .reporting import review_report
from .run_store import Conflict, RunStore


class ModelUnavailable(Exception):
    pass


class RunService:
    def __init__(self, library: LibraryStore, runs: RunStore, settings: Settings):
        self.library = library
        self.runs = runs
        self.settings = settings

    def create(self, project_id: str, request: RunRequest, key: str | None) -> dict:
        selected = [self.library.version(project_id, str(version_id)) for version_id in request.version_ids]
        if request.skill in {"paper_discussion", "field_survey"}:
            if len({version["paper_id"] for version in selected}) != len(selected):
                raise ValueError("Select one version per paper for this research workflow.")

        if request.mode == "model":
            profile = request.model_profile or "api"
            model = get_model_config(self.settings, profile)
            if model is None:
                if profile != "local":
                    raise ModelUnavailable("Configure the selected model and WORKBENCH_API_MODEL_BASE_URL to use the API profile.")
                raise ModelUnavailable("Set WORKBENCH_MODEL and WORKBENCH_MODEL_BASE_URL to use a live model.")
            pinned = request.model_copy(update={"model_profile": model.profile})
            return self.runs.create(project_id, pinned, key, model.label, model.signature)
        if request.model_profile is not None:
            request = request.model_copy(update={"model_profile": None})
        return self.runs.create(project_id, request, key, "offline-rules-v1")

    def review(self, project_id: str, run_id: str, request: ReviewRequest) -> dict:
        current = self.runs.report(project_id, run_id)
        if current["revision"] != request.expected_revision or current["review_state"] != "draft":
            raise Conflict("The report changed. Reload the latest revision.")

        if request.decision == "follow_up":
            if request.edits or not request.note:
                raise ValueError("Provide a follow-up question. Corrections belong to a confirmed revision.")
            scope = request.follow_up_scope
            if scope is not None:
                frozen_versions = {paper["version"]["id"] for paper in current["papers"]}
                if {str(version) for version in scope.version_ids} - frozen_versions:
                    raise ValueError("Select follow-up versions from the existing report.")
                if set(scope.fields) - guides_for(current.get("skill", "vlm_token_pruning")).keys():
                    raise ValueError("Select follow-up fields from this research workflow.")
            return self.runs.save_review(project_id, run_id, request.expected_revision, None, request.note, scope=scope)

        confirmed = review_report(self.library, project_id, current, request)
        return self.runs.save_review(project_id, run_id, request.expected_revision, confirmed, request.note)
