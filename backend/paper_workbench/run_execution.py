from __future__ import annotations

import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import httpx

from .config import Settings
from .config_support import MODEL_PROFILES, get_model_config
from .contracts import RESEARCH_SKILLS, FollowUpScope, RunRequest, guides_for
from .harness.loop import collect
from .harness.model import CompatibleChat, ModelFailure
from .harness.research_reader import read_research_paper
from .harness.research_workflow import build_research, build_survey
from .harness.tools import PaperTools
from .library_store import LibraryStore
from .reporting import compare
from .run_store import BudgetExhausted, Lease, RunStore
from .verification import verify_report

if TYPE_CHECKING:
    from .retrieval import HybridSearch

logger = logging.getLogger(__name__)


class ResearchModel:
    def __init__(self, model: CompatibleChat, runs: RunStore, lease: Lease, maximum: int, *, max_tokens: int = 2400):
        self.model = model
        self.runs = runs
        self.lease = lease
        self.maximum = maximum
        self.max_tokens = max_tokens

    def complete_json(self, messages: list[dict]) -> str:
        return self.complete_structured_json(messages, None)

    def complete_structured_json(self, messages: list[dict], schema: dict | None) -> str:
        try:
            self.runs.reserve(self.lease, "model", self.maximum)
        except BudgetExhausted as error:
            raise ModelFailure(str(error)) from error
        reply = self.model.complete_json_reply(messages, max_tokens=self.max_tokens, timeout=httpx.Timeout(240, connect=5),
                                              schema=schema)
        self.runs.add_usage(self.lease, reply.prompt_tokens, reply.completion_tokens)
        return reply.message["content"]


class RunExecutor:
    def __init__(
        self, settings: Settings, library: LibraryStore, runs: RunStore,
        client: httpx.Client, retrieval: HybridSearch | None, parallelism: int,
    ):
        self.settings = settings
        self.library = library
        self.runs = runs
        self.models = {
            profile: CompatibleChat(config, client)
            for profile in MODEL_PROFILES if (config := get_model_config(settings, profile)) is not None
        }
        self.retrieval = retrieval
        self.parallelism = parallelism

    def close(self):
        if self.retrieval:
            self.retrieval.close()

    def execute(self, lease: Lease, job: dict, after_checkpoint: Callable[[str], None] | None):
        project_id = job["project_id"]
        request = RunRequest.model_validate_json(job["request_json"])
        compare_step = next(step for step in job["steps"] if step["kind"] == "compare")
        if compare_step["status"] == "completed":
            report = json.loads(compare_step["checkpoint_json"])
        else:
            report = self._prepare_report(lease, job, request, compare_step, after_checkpoint)
            self.runs.checkpoint(lease, "compare", report)
            if after_checkpoint is not None:
                after_checkpoint("compare")
        self.runs.start_step(lease, "verify")
        verified = verify_report(
            self.library, project_id, report, version_ids=tuple(str(version_id) for version_id in request.version_ids),
        )
        self.runs.publish(lease, verified)

    def _prepare_report(
        self, lease: Lease, job: dict, request: RunRequest, compare_step: dict,
        after_checkpoint: Callable[[str], None] | None,
    ) -> dict:
        project_id = job["project_id"]
        collaborative = request.skill in RESEARCH_SKILLS
        memory = json.loads(job["memory_json"])
        followup = job["followup_note"]
        scope_json = job["followup_scope_json"]
        scope = FollowUpScope.model_validate_json(scope_json) if scope_json else FollowUpScope()
        selected = {str(version_id) for version_id in scope.version_ids}
        previous = self.runs.report(project_id, lease.run_id) if followup else None
        previous_papers = {paper["version"]["id"]: paper for paper in previous["papers"]} if previous else {}
        guides = guides_for(request.skill)
        field_focus = {field: guides[field] for field in scope.fields}
        reader_focus = followup
        if field_focus:
            terms = " ".join(query or label for label, query in field_focus.values())
            reader_focus = f"{terms}\n{followup}"
        model = self.models.get(request.model_profile or "local") if request.mode == "model" else None
        if request.mode == "model" and (model is None or model.config.signature != job["model_signature"]):
            raise ModelFailure("model_configuration_changed")
        search_source = "keyword"
        if request.retrieval == "hybrid" and self.retrieval is None:
            search_source = "keyword_fallback:vector_unconfigured"
            if self.settings.workbench_vector_url:
                try:
                    from .retrieval import HybridSearch

                    self.retrieval = HybridSearch(self.settings, self.library)
                except ImportError:
                    logger.warning("Hybrid retrieval needs the paper-workbench[hybrid] extra")
                    search_source = "keyword_fallback:hybrid_unavailable"
                except (OSError, RuntimeError, ValueError) as error:
                    logger.warning("Vector retrieval setup degraded (%s)", type(error).__name__)
                    search_source = f"keyword_fallback:{type(error).__name__}"
        if request.retrieval == "hybrid" and self.retrieval is not None:
            search = self.retrieval.search
        else:
            def search(project_id: str, version_id: str, query: str, limit: int):
                return self.library.search_passages(project_id, version_id, query, limit), search_source

        def execute_paper(step: dict, index: int) -> dict:
            if step["status"] == "completed":
                return json.loads(step["checkpoint_json"])
            step_id, version_id = step["step_id"], step["version_id"]
            paper_count = len(selected) or len(request.version_ids)
            tool_quota, tool_extra = divmod(request.budget.max_tool_calls, paper_count)
            model_quota, model_extra = divmod(request.budget.max_model_calls, paper_count)
            tools = PaperTools(
                self.library, self.runs, lease, project_id, version_id,
                tool_quota + (index < tool_extra), request.budget.max_tool_calls, search,
            )
            self.runs.start_step(lease, step_id)
            version = self.library.version(project_id, version_id)
            if collaborative:
                result = read_research_paper(tools, version, request, reader_focus, focus_fields=field_focus)
            else:
                result = collect(tools, version, request, model,
                                 memory, reader_focus, model_quota + (index < model_extra), focus_fields=field_focus)
            if version_id in previous_papers:
                old_fields = previous_papers[version_id]["fields"]
                for field, previous_cell in old_fields.items():
                    candidate = result["fields"].get(field, {})
                    outside_scope = bool(field_focus) and field not in field_focus
                    keep_evidence = previous_cell.get("evidence") and (field not in field_focus or not candidate.get("evidence"))
                    if outside_scope or keep_evidence:
                        result["fields"][field] = previous_cell
            self.runs.checkpoint(lease, step_id, result)
            if after_checkpoint is not None:
                after_checkpoint(step_id)
            return result

        collectors = [step for step in job["steps"] if step["kind"] == "collect"]
        order = {step["version_id"]: index for index, step in enumerate(
            step for step in collectors if not selected or step["version_id"] in selected
        )}
        if self.parallelism < 2 or len(collectors) == 1:
            papers = [execute_paper(step, order.get(step["version_id"], 0)) for step in collectors]
        else:
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                futures = [pool.submit(execute_paper, step, order.get(step["version_id"], 0)) for step in collectors]
                papers = [future.result() for future in futures]
        self.runs.start_step(lease, "compare")
        research = None
        if collaborative:
            def trace(role: str, status: str):
                if status == "running" or role == "narrative_writer":
                    self.runs.record(lease, "research.stage", {"role": role, "status": status})

            maximum = request.budget.max_model_calls
            used = self.runs.detail(project_id, lease.run_id)["usage"]["model_calls"]
            research_model = ResearchModel(model, self.runs, lease, maximum) if model else None
            question = request.question if not followup else f"{request.question}\nFollow-up to that question: {followup}"
            saved = json.loads(compare_step["checkpoint_json"]) if compare_step["checkpoint_json"] else None

            def save(state: dict):
                nonlocal saved
                self.runs.save_compare_progress(lease, state)
                saved = state

            options = {
                "max_model_calls": max(0, maximum - used), "trace": trace, "resume_state": saved,
                "save_state": save,
            }
            if request.skill == "field_survey":
                from .survey_narrative import write_survey_narrative

                research = build_survey(question, papers, None, **{**options, "max_model_calls": 0})
                narrative = (saved or {}).get("narrative")
                if narrative is None:
                    writer = ResearchModel(model, self.runs, lease, maximum, max_tokens=4096) if model else None
                    narrative = write_survey_narrative(
                        question, papers, writer, trace=trace,
                        qualitative=request.model_profile == "local" and len(papers) >= 12,
                    )
                    if saved is not None:
                        save({**saved, "narrative": narrative})
                research["narrative"] = narrative
                research["stages"].append({"role": "narrative_writer", "status": narrative["status"]})
                research["model_calls"] = self.runs.detail(project_id, lease.run_id)["usage"]["model_calls"]
            else:
                research = build_research(request.skill, question, papers, research_model, **options)
        usage = self.runs.detail(project_id, lease.run_id)["usage"]
        return {
            "question": request.question, "skill": request.skill,
            "model_label": job["model_label"], "retrieval": request.retrieval,
            "memory_ids": [item["id"] for item in memory], "generation": job["generation"],
            "usage": usage, "papers": papers,
            "comparisons": compare(papers) if request.skill == "vlm_token_pruning" else [],
            **({"follow_up": {"note": followup, "scope": scope.model_dump(mode="json")}} if followup else {}),
            **({"research": research} if research else {}),
        }
