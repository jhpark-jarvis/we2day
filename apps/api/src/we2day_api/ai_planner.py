"""Bounded read tools and private conversation context; no model-directed business writes."""

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime
from functools import cache
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from we2day_api.ai_capabilities import QUESTIONS, SERVER_NAMES
from we2day_api.ai_capability_reads import execute_reads
from we2day_api.ai_capability_router import apply_selection, direct_request, valid_weather
from we2day_api.ai_capability_router import select as select_capability
from we2day_api.ai_context import model_messages
from we2day_api.ai_control import interpret, prepare, reduce_context, restore_saved_area
from we2day_api.ai_dialogue import (
    DialogueState,
    Directive,
    activity_target,
    merge_context,
    planning_request,
)
from we2day_api.ai_dialogue import explicit_date as explicit_date
from we2day_api.ai_edits import cancel_request
from we2day_api.ai_intake import PlanningBrief, window_checks
from we2day_api.ai_model import MODEL_ID, model_parameters, structured_parameters
from we2day_api.ai_place_answers import (
    candidate_reply,
    claims_place_search,
    read_candidate_request,
)
from we2day_api.ai_place_policy import LABELS, PlacePolicy, SearchScope, explicit_area, kinds, norm
from we2day_api.ai_plan_metadata import generated_title
from we2day_api.ai_read_answers import join_replies, selected_reply, weather_reply
from we2day_api.ai_retrieval import plan_retrieval, retrieval_targets
from we2day_api.ai_runtime import (
    AIStore,
    Budget,
    RunStats,
    ai_transport,
    bounded_response,
    with_disconnect,
)
from we2day_api.ai_saved_schedule import read_schedule, request_read
from we2day_api.ai_search_followups import pending_promise, saved_refinement
from we2day_api.ai_search_spec import current_anchor, saved_spec, search_queries
from we2day_api.ai_state import advance_context, current_context
from we2day_api.ai_stream import events
from we2day_api.ai_tool_runtime import ToolIO, execute_batch
from we2day_api.ai_tools import (
    TOOLS,
    Candidate,
    CandidateGuide,
    CandidateView,
    ChosenPlace,
    ModelAnswer,
    ModelPlan,
    PlanningContext,
    SelectedPlace,
    StoredContext,
    ToolSession,
    WeatherSummary,
    check_course,
    place_options,
)
from we2day_api.ai_wire import (
    inference_usage,
    responses_inputs,
    responses_result,
    validate_json_schema,
    workers_ai_inputs,
)
from we2day_api.calendar import Store
from we2day_api.plans import Activity, PlanContent
from we2day_api.prompt_bundle import PROMPT

router = APIRouter(tags=["ai-planner"])
logger = logging.getLogger(__name__)
PROMPT_VERSION = PROMPT.version
PROMPT_SHA256 = PROMPT.sha256
MODEL = MODEL_ID
SYSTEM = PROMPT.system


@cache
def _answer_schema_json():
    # Static parser metadata only. No user value ever enters this process-wide cache.
    schema = ModelAnswer.model_json_schema()

    def strict_object(value):
        if isinstance(value, dict):
            if isinstance(value.get("title"), str):
                value.pop("title", None)
            value.pop("default", None)
            if value.get("type") == "object":
                value["additionalProperties"] = False
                value["required"] = list(value.get("properties", {}))
            for child in value.values():
                strict_object(child)
        elif isinstance(value, list):
            for child in value:
                strict_object(child)

    strict_object(schema)
    return json.dumps(schema, separators=(",", ":"))


def answer_format(plan_date=None, activity_limit=None, no_preparation=False, allowed_refs=None):
    # Fresh mutable schema per request, backed by an immutable static JSON template.
    schema = json.loads(_answer_schema_json())
    if plan_date:
        schema["properties"]["plan"] = {"$ref": "#/$defs/ModelPlan"}
        schema["$defs"]["ModelPlan"]["properties"]["date"]["const"] = plan_date
    if activity_limit:
        schema["$defs"]["ModelPlan"]["properties"]["activities"]["maxItems"] = activity_limit
        schema["$defs"]["ModelPlan"]["properties"]["activities"]["minItems"] = activity_limit
    if allowed_refs:
        schema["$defs"]["ModelActivity"]["properties"]["place_ref"]["enum"] = sorted(
            set(allowed_refs)
        )
    if no_preparation:
        schema["$defs"]["ModelPlan"]["properties"]["preparation"]["maxItems"] = 0
    return {
        "type": "json_schema",
        "json_schema": {"name": "we2day_answer", "strict": True, "schema": schema},
    }


ANSWER_FORMAT = answer_format()


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # Compatibility only. New UI explicitly submits text without a separate checkbox.
    consent: Literal[True] | None = None
    messages: list[Message] = Field(min_length=1, max_length=12)
    proposal: PlanContent | None = None
    conversation_id: UUID | None = Field(default=None, strict=False)
    request_id: UUID | None = Field(default=None, strict=False)
    version: int = Field(default=0, ge=0)
    selected_places: list[SelectedPlace] = Field(default_factory=list, max_length=8)
    chosen_places: list[ChosenPlace] = Field(default_factory=list, max_length=8)
    brief: PlanningBrief | None = None
    candidate_view: CandidateView | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def first_brief(self):
        if self.candidate_view and (
            not self.conversation_id or self.candidate_view.version != self.version
        ):
            raise ValueError("Candidate view must belong to the active turn")
        if self.brief:
            if self.version != 0 or len(self.messages) != 1 or self.proposal or self.chosen_places:
                raise ValueError("Conditions are a first-turn input")
            if not self.brief.region and not self.selected_places:
                raise ValueError("Provide a region or explicitly selected places")
        return self


class ChatResult(BaseModel):
    _guide: CandidateGuide | None = PrivateAttr(default=None)
    _display: str | None = PrivateAttr(default=None)
    model_config = ConfigDict(extra="forbid", strict=True)
    reply: str = Field(min_length=1, max_length=4000)
    plan: PlanContent | None = None
    context: StoredContext = Field(default_factory=StoredContext)
    checks: list[str] = Field(default_factory=list, max_length=16)
    tools: list[dict] = Field(default_factory=list, max_length=9)
    weather: list[WeatherSummary] = Field(default_factory=list, max_length=2)
    prompt_version: str | None = Field(default=None, max_length=80)
    prompt_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class SavedChatResult(ChatResult):
    conversation_id: UUID | None = None
    version: int = 0
    candidates: list[Candidate] = Field(default_factory=list, max_length=64)
    candidates_available: bool = True
    candidate_guide: CandidateGuide | None = None
    display_action: str | None = None


async def complete(
    settings,
    messages: list[dict],
    session: ToolSession | None = None,
    *,
    client=None,
    budget=None,
    stats=None,
    io=None,
) -> ChatResult:
    """At most three inferences per user request; fixed host/model and overall deadline."""
    if len(json.dumps(messages, ensure_ascii=False).encode()) > 24000:
        raise HTTPException(422, "ai_context_too_long")
    budget = budget or Budget()
    stats = stats or RunStats(PROMPT_VERSION)
    if client is None:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as owned:
            return await complete(
                settings, messages, session, client=owned, budget=budget, stats=stats, io=io
            )
    format_completion = False
    schema_completion = bool(session and session.direct_final)
    try:
        steps = max(0, 3 - stats.counts.get("model_calls", 0))
        for step in range(steps):
            budget.remaining()
            final = step == steps - 1 or session is None or format_completion or schema_completion
            inputs = {
                **model_parameters(settings),
                "messages": messages,
                "max_tokens": 2048,
                "temperature": 0.4,
            }
            if final:
                inputs["response_format"] = (
                    answer_format(
                        session.plan_date,
                        session.activity_limit,
                        session.initial_activities is not None and session.previous_plan is None,
                        allowed_refs=[
                            ref
                            for ref, candidate in session.candidates.items()
                            if candidate.match != "related"
                        ],
                    )
                    if session and session.require_plan
                    else ANSWER_FORMAT
                )
                if session:
                    inputs["messages"] = messages + [
                        {
                            "role": "system",
                            "content": PROMPT.finish,
                        }
                    ]
            else:
                inputs["tools"] = [
                    tool
                    for tool in TOOLS
                    if session.allowed_tools is None
                    or tool["function"]["name"] in session.allowed_tools
                ]
                inputs["tool_choice"] = "auto"
            use_responses = bool(session and getattr(session, "responses_api", False))
            if use_responses:
                inputs.update(structured_parameters(settings))
            output_schema = (
                inputs["response_format"]["json_schema"]["schema"] if use_responses else None
            )
            inputs = (
                responses_inputs(inputs, constrained=False)
                if use_responses
                else workers_ai_inputs(inputs)
            )
            if len(json.dumps(inputs, ensure_ascii=False).encode()) > 48000:
                raise HTTPException(422, "ai_context_too_long")
            encoded = json.dumps(inputs, ensure_ascii=False, separators=(",", ":")).encode()
            stats.counts["model_calls"] += 1
            stats.counts["request_bytes"] += len(encoded)
            with stats.inference("completion"):
                status_code, raw = await bounded_response(
                    client,
                    "POST",
                    f"https://api.cloudflare.com/client/v4/accounts/"
                    f"{settings.cloudflare_account_id}/ai/v1/"
                    + ("responses" if use_responses else "chat/completions"),
                    budget,
                    limit=65536,
                    seconds=45,
                    headers={
                        "Authorization": f"Bearer {settings.cloudflare_api_token}",
                        "Content-Type": "application/json",
                    },
                    content=encoded,
                )
            stats.counts["response_bytes"] += len(raw)
            if status_code == 429:
                try:
                    error_payload = json.loads(raw)
                    errors = error_payload.get("errors", [])
                    if isinstance(error_payload.get("error"), dict):
                        errors.append(error_payload["error"])
                    exhausted = any(str(item.get("code")) == "3036" for item in errors)
                except (ValueError, TypeError, AttributeError):
                    exhausted = False
                raise HTTPException(429, "ai_provider_limited" if exhausted else "ai_provider_busy")
            if not 200 <= status_code < 300:
                raise HTTPException(503, "ai_unavailable")
            payload = json.loads(raw)
            if payload.get("success") is False:
                raise HTTPException(503, "ai_unavailable")
            result = payload.get("result", payload)
            stats.usage(inference_usage(result), role="completion")
            if use_responses:
                result = responses_result(result)
            if "choices" in result:
                message = result["choices"][0]["message"]
                truncated = result["choices"][0].get("finish_reason") == "length"
            else:
                truncated = False
                message = {
                    "content": result.get("response"),
                    "tool_calls": result.get("tool_calls", []),
                }
            calls = message.get("tool_calls") or []
            if calls:
                if final or not session or len(calls) > 4:
                    raise HTTPException(502, "ai_invalid_response")
                normalized = []
                for index, call in enumerate(calls):
                    function = call.get("function", call)
                    args = function.get("arguments", {})
                    normalized.append(
                        {
                            "id": f"call_{step}_{index}",
                            "type": "function",
                            "function": {
                                "name": function["name"],
                                "arguments": args
                                if isinstance(args, str)
                                else json.dumps(args, ensure_ascii=False),
                            },
                        }
                    )
                messages.append({"role": "assistant", "content": "", "tool_calls": normalized})
                with stats.span("tools"):
                    if io is not None:
                        outcomes = await execute_batch(session, normalized, io)
                    else:
                        # Pure in-memory doubles used by direct completion tests.
                        outcomes = [
                            session.execute(c["function"]["name"], c["function"]["arguments"])
                            for c in normalized
                        ]
                stats.counts["tool_calls"] = session.calls
                blocked = sum(
                    o.get("error")
                    in {
                        "outside_requested_scope",
                        "excluded_activity_kind",
                        "tool_not_allowed_for_current_request",
                    }
                    for o in outcomes
                )
                if blocked:
                    stats.counts["scope_blocks"] = stats.counts.get("scope_blocks", 0) + blocked
                for call, outcome in zip(normalized, outcomes, strict=True):
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": json.dumps(
                                outcome, ensure_ascii=False, separators=(",", ":")
                            ),
                        }
                    )
                # Successful evidence can go directly to structured completion. Failed reads
                # may use the remaining planning round, always within the same total budget.
                schema_completion = all(not outcome.get("error") for outcome in outcomes)
                if session.needs_place_search and not session.searches:
                    schema_completion = False
                if session.policy.scope.kinds and len(session.policy.scope.kinds) > 1:
                    schema_completion = set(session.policy.scope.kinds) <= set(
                        session.candidate_kinds.values()
                    )
                continue
            text = message.get("content")
            if not final:
                schema_completion = True
                messages.append(
                    {
                        "role": "assistant",
                        "content": text
                        if isinstance(text, str)
                        else json.dumps(text, ensure_ascii=False),
                    }
                )
                continue
            try:
                stats.stage("validate")
                if truncated:
                    raise ValueError("Incomplete provider output")
                if isinstance(text, str):
                    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
                    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
                    text = json.loads(text)
                if (
                    session
                    and session.initial_activities is not None
                    and session.previous_plan is None
                    and isinstance(text, dict)
                    and isinstance(text.get("plan"), dict)
                    and text["plan"].get("preparation")
                ):
                    # The initial form has no preparation field; do not invent optional items
                    # or let decoder padding invalidate otherwise grounded required fields.
                    text["plan"]["preparation"] = []
                    stats.counts["optional_normalizations"] = (
                        stats.counts.get("optional_normalizations", 0) + 1
                    )
                model_answer = ModelAnswer.model_validate(text)
                if use_responses:
                    # Only declared defaults are filled. Explicit values and
                    # unknown fields still undergo strict Pydantic validation.
                    validate_json_schema(model_answer.model_dump(), output_schema)
                if (
                    session
                    and session.require_plan
                    and (not model_answer.plan or model_answer.plan.date != session.plan_date)
                ):
                    raise ValueError("Missing requested plan or date mismatch")
            except (ValidationError, ValueError):
                if format_completion or step == steps - 1:
                    raise
                # One formatting completion inside the same three-call budget, never a
                # retry of transport/provider failures or permission errors.
                format_completion = True
                stats.counts["schema_repairs"] = stats.counts.get("schema_repairs", 0) + 1
                messages.append(
                    {
                        "role": "assistant",
                        "content": text
                        if isinstance(text, str)
                        else json.dumps(text, ensure_ascii=False),
                    }
                )
                messages.append(
                    {
                        "role": "system",
                        "content": PROMPT.repair,
                    }
                )
                continue
            plan = session.resolve(model_answer.plan) if session and model_answer.plan else None
            guarded = []
            if session:
                if plan:
                    title = generated_title(
                        plan.title,
                        plan.date,
                        session.policy.user_text,
                        existing=session.previous_plan is not None,
                    )
                    if title != plan.title:
                        plan.title = title
                        stats.counts["optional_normalizations"] = (
                            stats.counts.get("optional_normalizations", 0) + 1
                        )
                plan, guarded = session.guard_plan(model_answer.plan, plan)
                if plan and session.append_only and session.previous_plan:
                    places = {(a.place, a.map_url) for a in session.previous_plan.activities}
                    new = [
                        a for a in plan.activities if a.place and (a.place, a.map_url) not in places
                    ]
                    if not new or len(new) + len(session.previous_plan.activities) > 8:
                        plan = None
                        guarded.append("추가할 새 장소를 선택해 주세요. 활동은 최대 8개예요.")
                    else:
                        plan = session.previous_plan.model_copy(deep=True)
                        plan.activities.extend(new)
                        for name, value in session.plan_updates.items():
                            setattr(plan, name, value)
                        plan = PlanContent.model_validate(plan.model_dump())
            if (
                session
                and session.require_plan
                and model_answer.plan
                and not plan
                and guarded
                and not format_completion
                and step < steps - 1
            ):
                # The same single repair also covers value/grounding failures. It is
                # final-only, uses the existing evidence and never grants more tools.
                format_completion = True
                stats.counts["schema_repairs"] = stats.counts.get("schema_repairs", 0) + 1
                messages.append({"role": "assistant", "content": model_answer.model_dump_json()})
                messages.append(
                    {
                        "role": "system",
                        "content": PROMPT.repair
                        + "\n"
                        + json.dumps(
                            {
                                "validation_errors": guarded,
                                "requested_activities": session.requested_activities
                                or session.initial_activities,
                                "place_kinds": session.candidate_kinds,
                            },
                            ensure_ascii=False,
                        ),
                    }
                )
                continue
            checks = (check_course(plan) if plan else []) + guarded
            reply = model_answer.reply
            if plan and session:
                # A validated plan proves the draft change, not menus/opening hours
                # or other prose the model may append to its completion claim.
                reply = (
                    "선택한 장소를 코스 초안에 반영했어요."
                    if session.operation == "select"
                    else "코스 초안을 정리했어요. 장소와 조건을 확인해 주세요."
                )
            if pending_promise(reply):
                reply = (
                    "코스 초안을 정리했어요. 장소와 조건을 확인해 주세요."
                    if plan
                    else candidate_reply(session)
                    if session
                    else "이번 응답에서 검색을 실행하지 않았어요. 원하는 지역과 활동을 알려주세요."
                )
            if session and (
                session.operation in {"search", "reject"}
                or session.operation is None
                and session.policy.scope.search_only
                or guarded
                and session.operation not in {"chat", "weather"}
                or session.operation != "weather"
                and not plan
                and claims_place_search(reply)
            ):
                reply = candidate_reply(session)
            if plan and session:
                session.reports.append(
                    {"name": "validate_course", "status": "ok", "count": len(checks)}
                )
            return ChatResult(
                reply=reply,
                plan=plan,
                context=StoredContext.model_validate(
                    (model_answer.context or PlanningContext()).model_dump(exclude_unset=True)
                ),
                checks=checks,
                tools=session.reports if session else [],
                weather=session.weather if session else [],
                prompt_version=PROMPT_VERSION,
                prompt_sha256=PROMPT_SHA256,
            )
        raise HTTPException(502, "ai_invalid_response")
    except TimeoutError as error:
        raise HTTPException(503, "ai_timeout") from error
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        ValidationError,
    ) as error:
        logger.warning("AI completion failed: category=%s", type(error).__name__)
        raise HTTPException(502, "ai_invalid_response") from error


@router.get("/ai/planner")
def status(request: Request, response: Response, store: Store):
    response.headers["Cache-Control"] = "private, no-store"
    if not store.rpc("get_my_couple"):
        raise HTTPException(403, "couple_required")
    settings = request.app.state.settings
    return {
        "available": bool(
            settings.ai_planner_enabled
            and settings.cloudflare_account_id
            and settings.cloudflare_api_token
        )
    }


@router.get("/ai/planner/history")
def history(
    response: Response, store: Store, conversation_id: UUID | None = None, before: int | None = None
):
    response.headers["Cache-Control"] = "private, no-store"
    return store.rpc(
        "read_ai_conversations",
        {"p_id": str(conversation_id) if conversation_id else None, "p_before": before},
    )


@router.get("/ai/planner/places")
def selected_options(
    response: Response, store: Store, source: Literal["favorite", "wish"], offset: int = 0
):
    response.headers["Cache-Control"] = "private, no-store"
    if not 0 <= offset <= 100000:
        raise HTTPException(422, "invalid_request")
    return place_options(store, source, offset)


@router.post("/ai/planner", response_model=SavedChatResult)
async def chat(body: ChatInput, request: Request, response: Response, store: Store):
    response.headers["Cache-Control"] = "private, no-store"
    settings = request.app.state.settings
    if not settings.ai_planner_enabled:
        raise HTTPException(503, "ai_unavailable")
    if not settings.cloudflare_account_id or not settings.cloudflare_api_token:
        raise HTTPException(503, "ai_not_configured")
    if body.messages[-1].role != "user":
        raise HTTPException(422, "ai_invalid_messages")
    if bool(body.conversation_id) != bool(body.request_id):
        raise HTTPException(422, "invalid_request")
    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(
            events(lambda progress: _run_chat(body, request, store, progress)),
            media_type="text/event-stream",
            headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"},
        )
    return await _run_chat(body, request, store)


async def _run_chat(body, request, store, progress=None):
    settings = request.app.state.settings
    stats, budget = RunStats(PROMPT_VERSION, progress), Budget()
    status = "ok"
    try:
        async with (
            httpx.AsyncClient(
                transport=ai_transport(request), trust_env=False, follow_redirects=False
            ) as external,
            httpx.AsyncClient(
                transport=ai_transport(request), trust_env=False, follow_redirects=False
            ) as database,
        ):
            scoped = AIStore(store, database, budget, stats)
            if progress:
                async with asyncio.timeout(budget.remaining()):
                    return await _chat(body, settings, scoped, external, budget, stats)
            return await with_disconnect(
                _chat(body, settings, scoped, external, budget, stats), request, budget
            )
    except TimeoutError as error:
        status = "timeout"
        raise HTTPException(503, "ai_timeout") from error
    except HTTPException as error:
        status = error.status_code
        stats.error(error.detail)
        raise
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    finally:
        stats.emit(status)


def _select_place(directive, session, context, previous_scope, latest, previous_search=None):
    """An explicit card selection changes a destination, not model-owned plan metadata."""
    chosen = session.chosen_candidate
    if directive.intent != "select" or directive.reply or not chosen or not context.date:
        return
    detected = kinds(chosen.title)
    previous_kinds = previous_scope.get("kinds", [])
    specified = kinds(latest) if not latest.startswith("선택한 장소:") else []
    known = (
        specified
        if len(specified) == 1
        else previous_kinds
        if len(previous_kinds) == 1
        else detected
    )
    kind = known[0] if len(known) == 1 else "any"
    previous = session.previous_plan
    previous_spec = saved_spec({"place_search": previous_search})
    if kind == "any" and previous_spec and previous_spec.result_kind != "any":
        kind = previous_spec.result_kind
    target_label = (
        previous_spec.targets[0].query
        if kind == "any"
        and previous_spec
        and len(previous_spec.targets) == 1
        and previous_spec.targets[0].kind == "any"
        else ""
    )
    index = None
    if previous:
        if not latest.startswith("선택한 장소:"):
            index = activity_target(latest, previous)
        if index is None and session.append_only:
            index = len(previous.activities)
        if index is None and target_label:
            matches = [
                i for i, a in enumerate(previous.activities) if norm(a.title) == norm(target_label)
            ]
            index = (
                matches[0]
                if len(matches) == 1
                else len(previous.activities)
                if not matches
                else None
            )
        if index is None:
            matches = [
                i
                for i, activity in enumerate(previous.activities)
                if kind != "any" and kind in kinds(activity.title)
            ]
            if len(matches) == 1:
                index = matches[0]
            elif not matches and kind != "any" and kind in kinds(" ".join(context.activities)):
                index = len(previous.activities)
            elif kind == "any" and len(previous.activities) == 1 and len(context.activities) <= 1:
                index = 0
        if index is None or index >= 8:
            directive.ask(
                "target",
                "어느 활동의 장소로 반영할까요? 활동 번호나 종류를 알려주세요. "
                "활동은 최대 8개예요.",
                resume="select",
            )
            return
        result = previous.model_copy(deep=True)
    else:
        index = 0
        result = PlanContent(
            title=f"{chosen.title} 코스"[:100],
            date=context.date,
            budget=context.budget,
            transport=context.transport,
        )
    label = next(
        (value for value in context.activities if kind in kinds(value)),
        LABELS.get(kind, chosen.title),
    )
    if target_label:
        label = target_label
    selected = session.resolve(
        ModelPlan(
            title=result.title,
            date=context.date,
            activities=[{"title": label, "place_ref": chosen.ref}],
        )
    ).activities[0]
    if index == len(result.activities):
        result.activities.append(selected)
    else:
        result.activities[index].place = selected.place
        result.activities[index].map_url = selected.map_url
    for name, value in session.plan_updates.items():
        setattr(result, name, value)
    directive.plan = PlanContent.model_validate(result.model_dump())
    directive.reply = "선택한 장소를 코스 초안에 반영했어요."
    session.reports.append(
        {"name": "validate_course", "status": "ok", "count": len(check_course(directive.plan))}
    )


async def _finish_result(body, latest, answer, candidates, store, stats, lease):
    if not body.conversation_id:
        return SavedChatResult(
            **answer.model_dump(), candidates=candidates, candidate_guide=answer._guide
        )
    stored_result = answer.model_dump(mode="json")
    if len(json.dumps(stored_result, ensure_ascii=False).encode()) > 32768:
        raise HTTPException(422, "ai_context_too_long")
    with stats.span("persist"):
        saved = await store.rpc(
            "finish_ai_planner_turn",
            {
                "p_id": str(body.conversation_id),
                "p_request": str(body.request_id),
                "p_lease": lease,
                "p_version": body.version,
                "p_user": latest,
                "p_result": stored_result,
                "p_prompt": PROMPT_VERSION,
            },
        )
    return SavedChatResult(
        **saved["result"],
        conversation_id=body.conversation_id,
        version=saved["version"],
        candidates=candidates,
        candidate_guide=answer._guide,
        display_action=answer._display,
    )


async def _chat(body, settings, store, client, budget, stats):
    lease = str(uuid4())
    acquired, finished = False, False
    try:
        latest = body.brief.message() if body.brief else body.messages[-1].content
        context, proposal = StoredContext(), body.proposal
        if body.conversation_id:
            with stats.span("context"):
                head = await store.rpc(
                    "begin_ai_planner_turn",
                    {
                        "p_id": str(body.conversation_id),
                        "p_request": str(body.request_id),
                        "p_version": body.version,
                        "p_user": latest,
                        "p_fingerprint": hashlib.sha256(
                            body.model_dump_json(
                                exclude={"brief"} if body.brief is None else set()
                            ).encode()
                        ).hexdigest(),
                        "p_lease": lease,
                    },
                )
            if head.get("replay"):
                turn = head["replay"]
                replay = dict(turn["result"])
                replay.setdefault("prompt_version", turn.get("prompt_version"))
                stats.counts["replayed"] = 1
                return SavedChatResult(
                    **replay,
                    conversation_id=body.conversation_id,
                    version=turn["version"],
                    candidates_available=False,
                )
            acquired = True
            context = StoredContext.model_validate(head.get("context") or {})
            proposal = head.get("proposal") or proposal
            proposal = PlanContent.model_validate(proposal) if proposal else None
        today = datetime.now(ZoneInfo("Asia/Seoul")).date()
        before_context = current_context(context.model_dump(), body.version)
        context = StoredContext.model_validate(before_context)
        if getattr(settings, "ai_dialogue_engine_enabled", False):
            # One active engine per request. No per-turn fallback to legacy parsing.
            import sys

            from we2day_api.ai_turn_engine import run_turn

            answer, candidates = await run_turn(
                body,
                before_context,
                proposal,
                today,
                settings,
                store,
                client,
                budget,
                stats,
                sys.modules[__name__],
            )
            result = await _finish_result(body, latest, answer, candidates, store, stats, lease)
            finished = True
            return result
        selection, private_replies, private_reports, pending = None, [], [], None

        async def terminal(reply, reports):
            nonlocal finished
            if private_replies:
                reply = join_replies([*private_replies, reply])
            stats.counts.update(server_responses=1, executed_tools=len(reports))
            answer = ChatResult(
                reply=reply,
                tools=reports,
                context=StoredContext.model_validate(
                    advance_context(context.model_dump(), body.version)
                ),
                prompt_version=PROMPT_VERSION,
                prompt_sha256=PROMPT_SHA256,
            )
            stats.stage("validate")
            result = await _finish_result(body, latest, answer, [], store, stats, lease)
            finished = True
            return result

        explicit_ui = (
            body.brief
            or body.chosen_places
            or (
                body.selected_places
                and latest in {"선택한 장소 주변에서 찾아줘.", "선택한 장소를 코스에 넣어줘."}
            )
            or latest.startswith("선택한 장소:")
            or cancel_request(latest)
        )
        local_request = (
            direct_request(body, before_context, proposal, today)
            if getattr(settings, "ai_capabilities_enabled", False) and not explicit_ui
            else None
        )
        if (
            getattr(settings, "ai_capabilities_enabled", False)
            and not explicit_ui
            and not local_request
        ):
            if not await store.rpc("reserve_ai_planner_request"):
                raise HTTPException(429, "ai_rate_limited")
            selection = await select_capability(
                body, before_context, proposal, today, settings, client, budget, stats
            )
            if selection.invalid:
                raise HTTPException(502, "ai_selection_failed")
            private_replies, private_reports, pending = await execute_reads(
                selection,
                latest,
                before_context,
                body.version,
                today,
                store,
                stats,
                proposal=proposal,
            )
            if pending is not None:
                context.schedule_read = pending
            if all(n in SERVER_NAMES for n, _ in selection.calls):
                return await terminal("", private_reports)
            question = next((a["field"] for n, a in selection.calls if n == "ask_user"), None)
            if question == "region":
                # Preserve the typed target when asking for its missing location.
                args = selection.calls[0][1]
                targets = args["targets"] or [LABELS[k] for k in kinds(latest)]
                if not targets or len(targets) > 4:
                    return await terminal(QUESTIONS["region"], [])
                selection.calls = [
                    (
                        "search_places",
                        {"query": t, "name": "", "mode": "category", "kind": "any", "area": ""},
                    )
                    for t in targets
                ]
            elif question:
                question_control = prepare(body, before_context, proposal, today)
                if question in {"date", "target"} and question_control.directive.state.pending:
                    # Use the same typed question/continuation contract as normal
                    # turns instead of emitting an untracked clarification string.
                    local_request, selection = question_control, None
                else:
                    return await terminal(QUESTIONS[question], [])
        saved_request = (
            None
            if body.brief or getattr(settings, "ai_capabilities_enabled", False)
            else request_read(latest, before_context, body.version, today)
        )
        if saved_request:
            reply, reports = await read_schedule(saved_request, store, stats)
            # Keep the user's editing proposal/conditions separate from a viewed schedule date.
            context.schedule_read = {"basis": body.version + 1, "date": saved_request.date}
            stats.counts["planned_tools"] = 1
            return await terminal(reply, reports)
        before_context.pop("schedule_read", None)
        if proposal and not before_context.get("date") and not context.dialogue.cleared_date:
            before_context["date"] = proposal.date
        decision = local_request or prepare(body, before_context, proposal, today)
        if selection:
            decision.model_reserved = True
            try:
                apply_selection(selection, decision, latest)
            except ValueError:
                return await terminal("검색할 지역과 활동을 다시 확인해 주세요.", private_reports)
            if any(n in {"get_weather", "lookup_selected_places"} for n, _ in selection.calls):
                decision.interpret = False
                decision.directive.reply = ""
            names = {n for n, _ in selection.calls}
            if "get_weather" in names:
                # A forecast's explicit date is not an edit to the planning date,
                # including when another independent read/search shares the turn.
                decision.directive.slots.pop("date", None)
                decision.directive.state.cleared_date = before_context.get("dialogue", {}).get(
                    "cleared_date", False
                )
            if names <= {"get_weather", "lookup_selected_places"} | SERVER_NAMES and (
                "lookup_selected_places" not in names or not planning_request(latest)
            ):
                # A forecast's date/city belong to the read, not to the course's
                # conditions or unanswered planning question.
                state = DialogueState.model_validate(before_context.get("dialogue") or {})
                operation = "weather" if "get_weather" in names else "chat"
                state.intent = operation
                decision.directive = Directive(
                    state,
                    SearchScope.model_validate(before_context.get("search_scope") or {}),
                    intent=operation,
                    allowed_tools=names & {"get_weather", "lookup_selected_places"},
                )
        await restore_saved_area(decision, body, store, stats)
        before_context, directive = decision.context, decision.directive
        if decision.interpret:
            if not decision.model_reserved and not await store.rpc("reserve_ai_planner_request"):
                raise HTTPException(429, "ai_rate_limited")
            decision.model_reserved = True
            await interpret(decision, latest, settings, client, budget, stats)
            if body.selected_places and directive.intent in {"search", "plan", "select"}:
                directive.allowed_tools.add("lookup_selected_places")
        if (
            retrieval_targets(decision)[1]
            and stats.counts.get("model_calls", 0) < 2
            and budget.remaining() >= 12
        ):
            if not decision.model_reserved and not await store.rpc("reserve_ai_planner_request"):
                raise HTTPException(429, "ai_rate_limited")
            decision.model_reserved = True
            await plan_retrieval(decision, settings, client, budget, stats)
        directive.state.turn_version = body.version + 1
        if directive.slots.get("activity_edit"):
            directive.slots["activity_edit"]["turn_version"] = body.version + 1
        if directive.slots.get("pending_fields"):
            directive.slots["pending_fields"]["turn_version"] = body.version + 1
        if directive.slots.get("intake"):
            directive.slots["intake"]["turn_version"] = body.version + 1
        scope = directive.scope
        context = StoredContext.model_validate(merge_context(before_context, {}, directive))
        spec = saved_spec(context.model_dump(), scope)
        lexical = saved_refinement(context.model_dump(), scope) if not spec else None
        if spec and spec.anchor_pending:
            directive.ask(
                "target",
                "어느 장소를 기준으로 찾을까요? 활동 번호나 장소를 알려주세요.",
                resume="search",
            )
        if spec and spec.anchor_key and spec.area != scope.area:
            directive.ask(
                "target", "검색 지역이 바뀌었어요. 기준 장소를 다시 알려주세요.", resume="search"
            )
        if spec and spec.anchor_key and not current_anchor(spec, proposal):
            directive.ask(
                "target", "기준 장소가 바뀌었어요. 어느 장소 주변에서 찾을까요?", resume="search"
            )
        known_date = context.date
        policy = PlacePolicy(
            scope,
            "\n".join(m.content for m in body.messages[:-1] if m.role == "user") + "\n" + latest,
            rejected=directive.state.rejected_places,
            excluded=directive.state.excluded_kinds,
            keyword=lexical["query"] if lexical else "",
            queries=search_queries(spec, proposal) if spec else (),
            category_targets={(t.kind, t.query) for t in spec.targets if t.category_retrieval}
            if spec
            else (),
        )
        session = ToolSession(
            settings,
            store,
            body.selected_places,
            body.chosen_places if directive.intent in {"select", "plan"} else [],
            policy,
        )
        session.calls = len(private_reports)
        session.previous_plan = proposal
        session.search_anchor = current_anchor(spec, proposal) if spec else None
        session.operation = directive.intent
        session.followup_of_search = (
            before_context.get("control", {}).get("last_action") or {}
        ).get("operation") == "search"
        if body.brief:
            session.initial_activities = body.brief.activities
        if body.brief and not body.brief.recommend:
            session.activity_limit = len(body.brief.activities)
        session.append_only = bool(
            directive.state.append_pending and proposal and directive.intent in {"plan", "select"}
        )
        if (
            not body.brief
            and directive.intent == "plan"
            and not session.append_only
            and not scope.exact_name
            and context.activities
            and set(scope.kinds) == set(kinds(" ".join(context.activities)))
            and not re.search(
                r"\d+\s*(?:곳|개|번)|[한두세네]\s*(?:곳|개|번)|여러|더\s*많|늘려", latest
            )
        ):
            session.activity_limit = len(context.activities)
            session.requested_activities = context.activities
        session.plan_updates = {"budget": context.budget, "transport": context.transport}
        if directive.intent == "plan" and spec and any(t.category_retrieval for t in spec.targets):
            session.requested_activities = [t.query for t in spec.targets]
            session.activity_limit = len(spec.targets)
        if known_date:
            session.plan_updates["date"] = known_date
        session.allowed_tools = set(directive.allowed_tools)
        session.include_only = decision.include_only
        session.anchor_search = decision.nearby
        session.area_fallbacks = [scope.area] + [
            explicit_area(message.content)
            for message in reversed(body.messages)
            if message.role == "user"
        ]
        session.needs_place_search = "search_places" in session.allowed_tools
        session.direct_final = not session.allowed_tools
        session.plan_date = known_date
        session.require_plan = bool(known_date and directive.intent in {"plan", "select"})
        if proposal:
            for activity in proposal.activities:
                if activity.place:
                    session.seed(activity)
        _select_place(
            directive,
            session,
            context,
            before_context.get("search_scope", {}),
            latest,
            before_context.get("place_search"),
        )
        io = ToolIO(settings, client, store, budget, stats)
        if selection:
            calls = []
            for name, args in selection.calls:
                if name == "get_weather":
                    if not valid_weather(args, latest, before_context, today):
                        return await terminal(
                            "날씨를 확인할 도시와 날짜를 알려주세요.", private_reports
                        )
                    session.allowed_tools.add(name)
                elif name == "lookup_selected_places":
                    session.allowed_tools.add(name)
                else:
                    continue
                calls.append({"function": {"name": name, "arguments": json.dumps(args)}})
            if calls:
                with stats.span("tools"):
                    await execute_batch(session, calls, io)
        await read_candidate_request(directive, session, io)
        if selection and directive.intent not in {"plan", "select", "edit"}:
            names = {n for n, _ in selection.calls}
            read_parts = []
            if "lookup_selected_places" in names:
                read_parts.append(selected_reply(session))
            if "get_weather" in names:
                read_parts.append(
                    weather_reply(
                        session.weather,
                        [
                            result["error"]
                            for result in session.weather_queries.values()
                            if result.get("error")
                        ],
                    )
                )
            if read_parts:
                directive.reply = join_replies([directive.reply, *read_parts])
        if selection and not any(n == "continue_planning" for n, _ in selection.calls):
            session.direct_final = True
        if (
            spec
            and directive.intent == "search"
            and len(spec.targets) == 1
            and spec.targets[0].kind == "any"
        ):
            actual = {
                session.candidate_kinds[p.ref]
                for p in session.visible_candidates()
                if p.source == "naver" and p.ref in session.fresh_refs
            }
            if len(actual) == 1:
                spec.result_kind = next(iter(actual))
                directive.slots["place_search"] = spec.model_dump()
        stats.counts["tool_calls"] = session.calls
        if (
            not directive.reply
            and session.append_only
            and scope.exact_name
            and len(scope.kinds) == 1
            and not body.selected_places
            and not re.search(r"시간|\d시|\d:\d|비용|가격|예산|원|날짜|제목|교통|이동수단", latest)
        ):
            call = {
                "function": {
                    "name": "search_places",
                    "arguments": json.dumps(
                        {
                            "mode": "exact_name",
                            "name": scope.exact_name,
                            "query": scope.exact_name,
                            "kind": scope.kinds[0],
                            "area": scope.area,
                        },
                        ensure_ascii=False,
                    ),
                }
            }
            outcome = (await execute_batch(session, [call], io))[0]
            stats.counts["tool_calls"] = session.calls
            candidates = [c for c in session.visible_candidates() if c.ref in session.fresh_refs]
            existing = {a.place for a in proposal.activities}
            new_candidates = [c for c in candidates if c.destination not in existing]
            if len(candidates) == len(new_candidates) == 1 and len(proposal.activities) < 8:
                directive.plan = proposal.model_copy(deep=True)
                candidate = candidates[0]
                directive.plan.activities.append(
                    Activity(title=candidate.title, place=candidate.destination)
                )
                for name, value in session.plan_updates.items():
                    setattr(directive.plan, name, value)
                directive.plan = PlanContent.model_validate(directive.plan.model_dump())
                directive.reply = "지정한 장소를 확인해 기존 코스에 추가했어요."
            else:
                if outcome.get("error"):
                    directive.reply = "장소 검색을 완료하지 못했어요. 잠시 후 다시 시도해 주세요."
                elif candidates and not new_candidates:
                    directive.reply = "이미 코스에 포함된 장소예요. 기존 활동을 확인해 주세요."
                elif not candidates:
                    directive.reply = (
                        "지정한 이름과 일치하는 장소를 확인하지 못했어요. 이름을 확인해 주세요."
                    )
                else:
                    directive.reply = "추가할 장소 후보를 선택해 주세요. 활동은 최대 8개예요."
        if not directive.reply:
            messages = model_messages(
                SYSTEM, body, context, scope, directive, session, proposal, today, latest
            )
            if not decision.model_reserved and not await store.rpc("reserve_ai_planner_request"):
                raise HTTPException(429, "ai_rate_limited")
        if directive.reply:
            stats.counts["server_responses"] = 1
            answer = ChatResult(
                reply=directive.reply,
                plan=directive.plan,
                checks=check_course(directive.plan) if directive.plan else [],
                tools=session.reports,
                weather=session.weather,
                prompt_version=PROMPT_VERSION,
                prompt_sha256=PROMPT_SHA256,
            )
        else:
            answer = await complete(
                settings, messages, session, client=client, budget=budget, stats=stats, io=io
            )
        stats.stage("validate")
        if answer.plan and session.append_only:
            directive.state.append_pending = False
        if answer.plan and body.brief:
            # Explicit conditions override model defaults, including zero and unknown budget.
            answer.plan.date = body.brief.date
            answer.plan.budget = body.brief.budget
            answer.plan.transport = body.brief.transport
        if directive.notices:
            answer.reply = "\n".join([*directive.notices, answer.reply])[:4000]
        if private_replies:
            answer.reply = join_replies([*private_replies, answer.reply])
            answer.tools = (private_reports + answer.tools)[:9]
        answer.context = StoredContext.model_validate(
            reduce_context(
                before_context,
                answer.context.model_dump(exclude_unset=True),
                directive,
                body,
                session,
                decision.reason,
            )
        )
        if pending is not None:
            answer.context.schedule_read = pending
        stats.counts["selected_count"] = len(body.selected_places)
        stats.counts["planned_tools"] = len(directive.allowed_tools)
        stats.counts["executed_tools"] = len(session.reports)
        stats.counts["control_version"] = 1
        if not answer.plan and proposal:
            answer.checks = list(dict.fromkeys(answer.checks + check_course(proposal)))
        answer.checks = list(
            dict.fromkeys(answer.checks + window_checks(answer.plan or proposal, context.intake))
        )[:16]
        candidates = session.visible_candidates()
        result = await _finish_result(body, latest, answer, candidates, store, stats, lease)
        finished = True
        return result
    finally:
        # No business write after cancellation/deadline. Expiry recovers abandoned leases.
        if acquired and not finished:
            try:
                async with asyncio.timeout(budget.remaining(1)):
                    await store.rpc(
                        "release_ai_planner_turn",
                        {
                            "p_id": str(body.conversation_id),
                            "p_request": str(body.request_id),
                            "p_lease": lease,
                        },
                    )
            except (HTTPException, TimeoutError, httpx.HTTPError):
                pass
