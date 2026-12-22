"""Effect invariants of the new engine, separate from real-language evaluations."""

import asyncio
import copy
import json
from datetime import date
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_ai_capabilities import Flow

from we2day_api import ai_control, ai_dialogue, ai_location, ai_planner
from we2day_api.ai_runtime import Budget, RunStats
from we2day_api.ai_turn_contract import DateSpec, TurnPlan
from we2day_api.ai_turn_engine import bind_continuation, edit_proposal, project, validate_effects
from we2day_api.ai_wire import inline_schema
from we2day_api.config import Settings
from we2day_api.plans import PlanContent

TODAY = date(2026, 11, 10)
BASE = {
    "date": "2026-11-14",
    "region": "성수동",
    "budget": 50000,
    "transport": "자동차",
    "activities": ["카페"],
    "requirements": "조용한 곳",
}
PROPOSAL = {
    "title": "가을",
    "date": "2026-11-14",
    "budget": 50000,
    "transport": "자동차",
    "activities": [
        {"title": "산책", "place": "서울숲", "time": "14:00"},
        {"title": "차", "place": "성수 카페", "time": "16:00"},
    ],
    "preparation": ["우산"],
}


def response_output(response):
    """Adapt synthetic legacy fixtures; wire contract has its own strict tests."""
    if response.status_code != 200 or "choices" not in response.json():
        return response
    choice = response.json()["choices"][0]
    message = choice["message"]
    return httpx.Response(
        200,
        json={
            "status": "incomplete" if choice.get("finish_reason") == "length" else "completed",
            "output": [
                {"type": "reasoning", "content": [{"text": "PRIVATE_REASONING"}]},
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": message.get("content", "")}],
                },
            ],
        },
    )


def sent_schema(data):
    native = data["text"]["format"].get("schema")
    if native:
        return native
    messages = data.get("input", data.get("messages"))
    text = messages[0]["content"].split("JSON only):\n", 1)[1]
    return json.JSONDecoder().raw_decode(text)[0]


def test_responses_wire_separates_reasoning_and_preserves_inference_contract():
    from we2day_api.ai_wire import inference_usage, responses_inputs, responses_result

    original = {
        "model": "@cf/openai/gpt-oss-120b",
        "reasoning_effort": "low",
        "messages": [{"role": "user", "content": "장소 검색"}],
        "max_tokens": 768,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "route", "strict": True, "schema": {"type": "object"}},
        },
    }
    frozen = copy.deepcopy(original)
    request = responses_inputs(original)
    assert original == frozen
    assert request["reasoning"] == {"effort": "low"}
    assert request["max_output_tokens"] == 768
    assert request["store"] is False and request["stream"] is False
    assert request["input"][-1] == original["messages"][-1]
    assert request["input"][0]["role"] == "system"
    assert '"type":"object"' in request["input"][0]["content"]
    assert request["text"]["format"]["schema"] == {"type": "object"}
    response = response_output(
        httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"value":"성수동"}'}, "finish_reason": "stop"}]
            },
        )
    ).json()
    response["usage"] = {"input_tokens": 12, "output_tokens": 34}
    result = responses_result(response)
    assert result["choices"][0]["message"]["content"] == '{"value":"성수동"}'
    assert "PRIVATE_REASONING" not in json.dumps(result)
    assert inference_usage(response)["usage"] == {"prompt_tokens": 12, "completion_tokens": 34}
    response.pop("usage")
    assert "PRIVATE_REASONING" not in json.dumps(responses_result(response))


@pytest.mark.parametrize(
    "invalid",
    [
        {"status": "incomplete", "output": []},
        {"status": "completed", "incomplete_details": {"reason": "max_output_tokens"}},
        {"status": "completed", "output": None},
        {"status": "completed", "output": [None]},
        {"status": "completed", "output": [{"type": "reasoning"}]},
        {"status": "completed", "output": [{"type": "function_call", "name": "delete"}]},
        {"status": "completed", "output": [{"type": "message", "role": "user"}]},
    ],
)
def test_responses_wire_rejects_incomplete_reasoning_or_action_outputs(invalid):
    from we2day_api.ai_wire import responses_result

    with pytest.raises(ValueError):
        responses_result(invalid)


@pytest.mark.parametrize("change", ["refusal", "duplicate", "message_incomplete", "empty"])
def test_responses_wire_rejects_ambiguous_or_refused_final_messages(change):
    from we2day_api.ai_wire import responses_result

    data = response_output(
        httpx.Response(
            200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        )
    ).json()
    message = data["output"][-1]
    if change == "refusal":
        message["content"] = [{"type": "refusal", "refusal": "unavailable"}]
    elif change == "duplicate":
        data["output"].append(copy.deepcopy(message))
    elif change == "message_incomplete":
        message["status"] = "in_progress"
    else:
        message["content"][0]["text"] = " "
    with pytest.raises(ValueError):
        responses_result(data)


def test_grounded_completion_uses_the_same_responses_protocol_and_reference_contract():
    from types import SimpleNamespace

    from test_ai_tools import session

    current = session()
    current.direct_final = current.require_plan = current.responses_api = True
    current.plan_date = "2030-01-01"
    candidate = current.add("합성 전시장", "서울특별시 합성로 1", "naver")
    current.fresh_refs.add(candidate.ref)
    stats = RunStats("test")

    def provider(request):
        data = json.loads(request.content)
        assert request.url.path.endswith("/responses")
        assert data["store"] is False and data["stream"] is False and "tools" not in data
        assert data["text"]["format"] == {"type": "text"}
        assert candidate.ref in json.dumps(sent_schema(data))
        response = response_output(
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "reply": "코스 초안",
                                        "plan": {
                                            "title": "전시",
                                            "date": "2030-01-01",
                                            "activities": [
                                                {"title": "전시", "place_ref": candidate.ref}
                                            ],
                                        },
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        ).json()
        response["usage"] = {"input_tokens": 100, "output_tokens": 80}
        return httpx.Response(200, json=response)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await ai_planner.complete(
                SimpleNamespace(cloudflare_account_id="a" * 32, cloudflare_api_token="synthetic"),
                [{"role": "user", "content": "코스로 정리"}],
                current,
                client=client,
                budget=Budget(),
                stats=stats,
            )

    result = asyncio.run(run())
    assert result.plan and result.plan.activities[0].place == candidate.destination
    assert "PRIVATE_REASONING" not in json.dumps(result.model_dump())
    assert stats.counts["completion_tokens"] == 80 and stats.counts["model_calls"] == 1


def test_edit_metadata_cannot_be_written_as_activity_goals_and_repair_is_atomic(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    # A named activity still needs model extraction and validation. An exact
    # ordinal + clock now completes in the typed edit path tested below.
    request = "두 번째 활동인 차 마시는 시간만 18:00으로 바꿔줘"
    wrong = decision(
        operation="edit",
        delta={
            "evidence": request,
            "activities": ["activity_2", "time", "absolute", "18:00"],
        },
    )
    correct = decision(
        operation="edit",
        activity_edits=[{"ref": "activity_2", "operation": "update", "time": "18:00"}],
    )
    result = asyncio.run(
        flow.turn(
            request,
            wrong,
            responses=[native(("plan_turn", wrong)), native(("plan_turn", correct))],
        )
    )
    expected = copy.deepcopy(PROPOSAL)
    expected["activities"][1]["time"] = "18:00"
    assert result.plan == PlanContent.model_validate(expected)
    assert result.context.activities == BASE["activities"]
    assert flow.stats[-1]["selection_repair_attempts"] == 1
    assert not flow.queries


def test_new_calendar_value_is_a_candidate_for_fixed_plan_not_an_implicit_effect():
    from we2day_api.ai_turn_selector import messages

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="2026년 11월 28일 전시 코스를 만들어줘")]
    )
    projection = messages(body, BASE, None, TODAY, kind="plan")
    value = json.loads(projection[1]["content"].split("\n", 1)[1])
    assert value["latest_calendar_candidate"] == "2026-11-28"
    assert value["conditions"]["date"] == BASE["date"]
    assert BASE["date"] == "2026-11-14"


def test_provider_and_prompt_share_one_field_contract_without_weakening_validation():
    from we2day_api.ai_turn_selector import format_json
    from we2day_api.ai_wire import presentation_schema, responses_inputs

    fmt = json.loads(format_json(False, "edit", 2))
    schema = fmt["json_schema"]["schema"]
    original = copy.deepcopy(schema)
    result = responses_inputs(
        {
            "model": "@cf/openai/gpt-oss-120b",
            "reasoning_effort": "low",
            "messages": [
                {"role": "system", "content": "Fixed operation edit"},
                {"role": "user", "content": "두 번째 활동 시간 수정"},
            ],
            "max_tokens": 1600,
            "response_format": fmt,
        }
    )
    guidance = json.loads(result["input"][0]["content"].split("JSON only):\n", 1)[1])
    assert guidance == presentation_schema(schema)
    assert result["text"]["format"]["schema"] == original == schema
    assert "activity_edits" in guidance["$defs"]["EditTurn"]["required"]
    assert (
        "delta.activities"
        in guidance["$defs"]["EditTurn"]["properties"]["activity_edits"]["description"]
    )
    assert guidance["$defs"]["ActivityPatch"]["properties"]["ref"]["enum"] == [
        "activity_1",
        "activity_2",
    ]


@pytest.mark.parametrize("mutation", ["date", "count", "reference", "null_plan", "unknown_field"])
def test_full_server_schema_enforces_dynamic_final_constraints(mutation):
    from we2day_api.ai_tools import ModelAnswer
    from we2day_api.ai_wire import validate_json_schema

    schema = ai_planner.answer_format("2030-01-01", 2, allowed_refs=["p1", "p2"])["json_schema"][
        "schema"
    ]
    value = ModelAnswer.model_validate(
        {
            "reply": "초안",
            "plan": {
                "title": "코스",
                "date": "2030-01-01",
                "activities": [
                    {"title": "첫 활동", "place_ref": "p1"},
                    {"title": "다음 활동", "place_ref": "p2"},
                ],
            },
        }
    ).model_dump()
    validate_json_schema(value, schema)
    if mutation == "date":
        value["plan"]["date"] = "2030-01-02"
    elif mutation == "count":
        value["plan"]["activities"].pop()
    elif mutation == "reference":
        value["plan"]["activities"][0]["place_ref"] = "unobserved"
    elif mutation == "null_plan":
        value["plan"] = None
    else:
        value["unrequested"] = "effect"
    with pytest.raises(ValueError):
        validate_json_schema(value, schema)


def test_server_schema_never_fetches_external_references():
    from we2day_api.ai_wire import validate_json_schema

    with pytest.raises(ValueError, match="External schema"):
        validate_json_schema({}, {"$ref": "https://invalid.test/schema"})


def test_two_activity_course_runs_full_validation_then_preserves_other_fields_on_edit(monkeypatch):
    from we2day_api.places import SearchResults

    flow = EngineFlow(monkeypatch, {**BASE, "budget": None, "requirements": ""})

    class IO:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            flow.queries.append(action)
            return SearchResults(
                items=[
                    {
                        "title": "검증 전시관",
                        "category": "문화시설>미술관",
                        "roadAddress": "대전광역시 중구 검증로 1",
                    },
                    {
                        "title": "검증 저녁식사",
                        "category": "음식점>한식",
                        "roadAddress": "대전광역시 중구 검증로 2",
                    },
                ]
            )

    monkeypatch.setattr(ai_planner, "ToolIO", IO)
    text = "2026년 11월 28일 대전광역시에서 전시와 저녁식사 코스를 만들어줘"
    choice = decision(
        operation="plan",
        delta={
            "evidence": text,
            "date": {"mode": "absolute", "source": "2026년 11월 28일"},
            "region": "대전광역시",
        },
        searches=[
            {"target": "전시", "kind": "museum", "area": "대전광역시"},
            {"target": "저녁식사", "kind": "restaurant", "area": "대전광역시"},
        ],
    )
    final = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "reply": "코스 초안",
                                "plan": {
                                    "title": "전시와 식사",
                                    "date": "2026-11-28",
                                    "activities": [
                                        {"title": "전시", "place_ref": "p1"},
                                        {"title": "저녁식사", "place_ref": "p2"},
                                    ],
                                },
                            }
                        )
                    }
                }
            ]
        },
    )
    created = asyncio.run(flow.turn(text, choice, responses=[native(("plan_turn", choice)), final]))
    assert created.plan and created.plan.date == "2026-11-28"
    assert created.context.activities == ["전시", "저녁식사"]
    assert flow.stats[-1]["model_calls"] == 3 and len(flow.queries) == 2
    before = created.plan.model_dump()
    edited = asyncio.run(
        flow.turn(
            "두 번째 활동 시간만 18:00으로 바꿔줘",
            decision(
                operation="edit",
                activity_edits=[{"ref": "activity_2", "operation": "update", "time": "18:00"}],
            ),
        )
    )
    before["activities"][1]["time"] = "18:00"
    assert edited.plan.model_dump() == before
    assert edited.context.activities == created.context.activities


def native(*calls):
    """Synthetic structured decision; real model quality is evaluated separately."""
    assert len(calls) == 1 and calls[0][0] == "plan_turn"
    payload = dict(calls[0][1])
    operation = payload.pop("operation", "answer")
    payload.pop("act", None)
    answer = payload.pop("answer", "conversation")
    if operation == "answer":
        kind = (
            "read"
            if any(payload.get(k) for k in ("reads", "weather", "selected", "inspect"))
            else ("chat" if answer == "conversation" else answer)
        )
        payload.pop("pending", None)
        if kind != "chat":
            payload.pop("reply", None)
    else:
        kind = operation
        if kind not in {"search", "plan", "edit"}:
            payload.pop("pending", None)
    if kind not in {"chat", "read", "date", "status", "help"}:
        payload.pop("reply", None)
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"content": json.dumps({"decision": {"kind": kind, **payload}})},
                    "finish_reason": "stop",
                }
            ]
        },
    )


class EngineFlow(Flow):
    async def turn(self, text, decision, *, responses=None, selected=None, **extra):
        self.history.append({"role": "user", "content": text})
        self.replies = list(responses or [native(("plan_turn", decision))])

        def legacy_provider(request):
            data = json.loads(request.content)
            assert request.url.path.endswith("/responses")
            assert data["store"] is False and data["stream"] is False
            data["messages"] = data.pop("input")
            data["response_format"] = {
                "type": "json_schema",
                "json_schema": sent_schema(data),
            }
            self.models.append(data)
            assert "PRIVATE" not in json.dumps(data)
            assert self.replies, "Unexpected extra inference"
            route_properties = (
                data.get("response_format", {}).get("json_schema", {}).get("properties", {})
            )
            if set(route_properties) in ({"kind"}, {"kind", "continuation", "value"}):
                response = self.replies[0]
                if response.status_code != 200:
                    return self.replies.pop(0)
                try:
                    kind = json.loads(response.json()["choices"][0]["message"]["content"])[
                        "decision"
                    ]["kind"]
                except (ValueError, KeyError, TypeError):
                    return self.replies.pop(0)
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {"content": json.dumps({"kind": kind, "value": None})},
                                "finish_reason": "stop",
                            }
                        ]
                    },
                )
            return self.replies.pop(0)

        def provider(request):
            return response_output(legacy_provider(request))

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            stats = RunStats("test")
            result = await ai_planner._chat(
                ai_planner.ChatInput.model_validate(
                    {
                        "messages": self.history[-11:],
                        "conversation_id": self.cid,
                        "request_id": str(uuid4()),
                        "version": self.store.version,
                        "selected_places": selected or [],
                        **extra,
                    }
                ),
                Settings(_env_file=None, ai_dialogue_engine_enabled=True),
                self.store,
                client,
                Budget(),
                stats,
            )
        self.stats.append(stats.counts)
        self.history.append({"role": "assistant", "content": result.reply})
        return result


def decision(**kwargs):
    return {"act": "information", "operation": "answer", "answer": "status", **kwargs}


@pytest.mark.parametrize(
    "field", ["date", "region", "budget", "transport", "title", "target", "activity_time"]
)
@pytest.mark.parametrize("answer", ["date", "status", "help", "conversation"])
def test_side_answer_never_changes_conditions_proposal_or_pending(monkeypatch, field, answer):
    context = {
        **BASE,
        "dialogue": {"turn_version": 0, "pending": {"field": field, "resume": "edit"}},
        "activity_edit": None,
        "turn_engine": {
            "version": 1,
            "pending": {"field": field, "resume": "edit", "searches": []},
        },
    }
    flow = EngineFlow(monkeypatch, context, PROPOSAL)
    payload = decision(answer=answer, reply="괜찮아요.")
    if answer == "date":
        payload["query_date"] = {"mode": "weekday", "weekday": 5}
    result = asyncio.run(flow.turn("이번주 토요일이 언제지", payload))
    actual = result.context.model_dump()
    assert {k: actual[k] for k in BASE} == BASE
    assert result.plan is None and not flow.queries
    assert actual["dialogue"]["pending"]["field"] == field
    assert actual["dialogue"]["turn_version"] == 1
    assert actual["turn_engine"]["pending"] == context["turn_engine"]["pending"]


@pytest.mark.parametrize(
    "field,value",
    [("region", "질문"), ("budget", 0), ("activities", ["산책"]), ("transport", "도보")],
)
def test_information_cannot_smuggle_effects(field, value):
    with pytest.raises(ValidationError):
        TurnPlan.model_validate(decision(delta={field: value, "evidence": "질문"}))


def test_new_engine_never_calls_legacy_interpreters(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Legacy language path invoked")

    for module, name in [
        (ai_planner, "prepare"),
        (ai_planner, "direct_request"),
        (ai_planner, "interpret"),
        (ai_control, "apply_action"),
        (ai_dialogue, "analyze"),
        (ai_location, "resume_location"),
    ]:
        monkeypatch.setattr(module, name, forbidden)
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    asyncio.run(flow.turn("뭘 정했지", decision()))
    result = asyncio.run(
        flow.turn(
            "예산 0원으로 바꿔",
            decision(act="request", operation="edit", delta={"budget": 0, "evidence": "예산 0원"}),
        )
    )
    assert result.plan.budget == 0
    assert result.plan.activities == PlanContent.model_validate(PROPOSAL).activities
    assert result.context.region == "성수동"


@pytest.mark.parametrize("status", [429, 500])
def test_transport_failure_does_not_persist_or_fallback(monkeypatch, status):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    with pytest.raises(HTTPException):
        asyncio.run(flow.turn("바꿔줘", {}, responses=[httpx.Response(status)]))
    assert flow.store.version == 0
    assert not flow.queries


def test_invalid_route_cannot_carry_condition_changes_or_reach_tools(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    invalid = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "kind": "status",
                                "value": None,
                                "delta": {"region": "이번주 토요일이 언제지"},
                            }
                        )
                    },
                    "finish_reason": "stop",
                }
            ]
        },
    )
    with pytest.raises(HTTPException):
        asyncio.run(flow.turn("이번주 토요일이 언제지", {}, responses=[invalid, invalid]))
    assert flow.store.version == 0 and not flow.queries
    assert len(flow.models) == 2


def test_region_clarification_side_question_then_answer_search(monkeypatch):
    flow = EngineFlow(monkeypatch, {**BASE, "region": ""}, PROPOSAL)
    tasks = [{"target": "카페", "kind": "cafe"}]
    first = asyncio.run(
        flow.turn(
            "근처 카페 찾아줘",
            decision(
                act="request", operation="clarify", ask="region", resume="search", searches=tasks
            ),
        )
    )
    assert first.context.location_request["basis"] == 1
    asyncio.run(flow.turn("뭘 할 수 있어", decision(answer="help")))
    result = asyncio.run(
        flow.turn(
            "성수동",
            decision(
                act="slot_answer",
                operation="resume",
                pending="resolve",
                delta={"region": "성수동", "evidence": "성수동"},
            ),
        )
    )
    assert len(result.candidates) == 1 and not result.plan
    assert result.context.dialogue.pending is None
    assert result.context.location_request is None
    assert result.context.date == BASE["date"]


def test_private_read_never_enters_next_model_context(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    read = asyncio.run(
        flow.turn(
            "오늘 일정 보여줘",
            decision(reads=[{"name": "read_shared_calendar", "date": {"mode": "offset"}}]),
        )
    )
    assert "PRIVATE SAVED TITLE" in read.reply
    asyncio.run(flow.turn("도와줘", decision(answer="help")))
    assert all("PRIVATE" not in json.dumps(m) for m in flow.models)


def test_search_candidates_cannot_change_existing_proposal(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "성수동 카페 찾아줘",
            decision(
                act="request",
                operation="search",
                searches=[{"target": "카페", "kind": "cafe", "area": "성수동"}],
            ),
        )
    )
    assert result.plan is None
    assert len(result.candidates) == 1
    assert {k: result.context.model_dump()[k] for k in BASE} == BASE


@pytest.mark.parametrize("days", [-7, 0, 1, 3, 25])
def test_relative_dates_are_server_computed(days):
    from datetime import timedelta

    assert (
        DateSpec(mode="offset", days=days).resolve(TODAY)
        == (TODAY + timedelta(days=days)).isoformat()
    )


def test_date_question_does_not_set_date_but_date_edit_does(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    first = asyncio.run(
        flow.turn(
            "다음주 토요일이 언제야",
            decision(answer="date", query_date={"mode": "weekday", "weekday": 5, "weeks": 1}),
        )
    )
    # Test clock is fixed by Flow to November 6; next calendar week's Saturday.
    assert "2026-11-14" in first.reply and first.context.date == BASE["date"]
    second = asyncio.run(
        flow.turn(
            "내일로 바꿔",
            decision(
                act="request",
                operation="edit",
                delta={"date": {"mode": "offset", "days": 1}, "evidence": "내일"},
            ),
        )
    )
    assert second.plan.date == "2026-11-07"


def test_multiple_edits_reference_original_indices_and_preserve_other_fields():
    before = PlanContent.model_validate(PROPOSAL)
    plan = TurnPlan.model_validate(
        decision(
            act="request",
            operation="edit",
            activity_edits=[
                {"ref": "activity_1", "operation": "move", "to_index": 1},
                {"ref": "activity_2", "time": "17:00"},
            ],
        )
    )
    changed = edit_proposal(before, plan, {})
    assert changed.activities[0].time == "17:00"
    assert changed.activities[1] == before.activities[0]
    assert before.model_dump() == PlanContent.model_validate(PROPOSAL).model_dump()


def test_cancellation_preserves_conditions_and_proposal(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(flow.turn("취소", decision(act="request", operation="cancel")))
    assert result.plan is None
    assert {k: result.context.model_dump()[k] for k in BASE} == BASE
    assert result.context.control["last_action"] is None


@pytest.mark.parametrize("field", list(BASE))
def test_explicit_clear_is_separate_from_omission(field):
    before = {**BASE, "dialogue": {"turn_version": 0}}
    snapshot = copy.deepcopy(before)
    plan = TurnPlan.model_validate(
        decision(act="request", operation="edit", delta={"clear": [field]})
    )
    actual = project(before, plan, plan.delta.values(TODAY), 0).model_dump()
    assert before == snapshot
    assert all(actual[k] == BASE[k] for k in BASE if k != field)
    assert actual[field] != BASE[field]


def test_ungrounded_region_rejected_before_any_effect():
    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="바꿔줘")])
    plan = TurnPlan.model_validate(
        decision(act="request", operation="edit", delta={"region": "부산", "evidence": "바꿔줘"})
    )
    with pytest.raises(ValueError):
        validate_effects(plan, body, BASE, PlanContent.model_validate(PROPOSAL), TODAY)


def test_native_schema_has_no_unresolved_nested_definitions():
    schema = inline_schema(TurnPlan.model_json_schema())
    encoded = json.dumps(schema)
    assert '"$ref"' not in encoded and '"$defs"' not in encoded
    date = schema["properties"]["query_date"]["anyOf"][0]
    assert date["required"] == ["mode"]
    assert date["properties"]["weekday"]["maximum"] == 6


def test_schema_repair_receives_field_diagnostics_without_rejected_values(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    valid = decision(
        act="request",
        operation="search",
        searches=[{"target": "카페", "kind": "cafe", "area": "성수동"}],
    )
    invalid = decision(act="request", operation="search", searches="SYNTHETIC_REJECTED_VALUE")
    result = asyncio.run(
        flow.turn(
            "성수동 카페 찾아줘",
            {},
            responses=[native(("plan_turn", invalid)), native(("plan_turn", valid))],
        )
    )
    repair = flow.models[-1]["messages"][0]["content"]
    assert "searches" in repair and "SYNTHETIC_REJECTED_VALUE" not in repair
    assert not result.plan and result.context.date == BASE["date"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("region", "성수동"),
        ("budget", 0),
        ("transport", "도보"),
        ("date", {"mode": "offset", "days": 1}),
        ("activities", ["산책"]),
    ],
)
@pytest.mark.parametrize("resume", ["search", "plan", "edit"])
def test_typed_resume_binds_original_task_without_reinterpreting_text(field, value, resume):
    pending_field = "target" if field == "activities" else field
    before = {
        "turn_engine": {
            "pending": {
                "field": pending_field,
                "resume": resume,
                "searches": [{"target": "카페", "kind": "cafe"}],
            }
        }
    }
    plan = TurnPlan.model_validate(
        {
            "act": "slot_answer",
            "operation": "resume",
            "delta": {field: value, "evidence": "합성 답변"},
        }
    )
    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="합성 답변")])
    actual = bind_continuation(plan, before, body)
    assert actual.operation == resume and actual.pending == "resolve"
    assert before["turn_engine"]["pending"]["resume"] == resume
    if resume in {"search", "plan"}:
        assert actual.searches[0].target == (value[0] if field == "activities" else "카페")


def test_read_date_resume_does_not_edit_planning_date(monkeypatch):
    context = {
        **BASE,
        "dialogue": {"turn_version": 0},
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "date",
                "resume": "answer",
                "reads": [{"name": "read_shared_calendar"}],
            },
        },
    }
    flow = EngineFlow(monkeypatch, context, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "오늘",
            {
                "act": "slot_answer",
                "operation": "resume",
                "delta": {"date": {"mode": "offset"}, "evidence": "오늘"},
            },
        )
    )
    assert result.context.date == BASE["date"] and not result.plan
    assert result.context.dialogue.pending is None
    assert flow.reads[0][1]["date"] == "eq.2026-11-06"


def test_time_window_changes_are_typed_and_do_not_edit_activity_times(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "시작 13:00 종료 19:00",
            decision(
                act="request",
                operation="edit",
                delta={
                    "start_time": "13:00",
                    "end_time": "19:00",
                    "evidence": "시작 13:00 종료 19:00",
                },
            ),
        )
    )
    assert result.context.intake.data.start_time == "13:00"
    assert result.context.intake.data.end_time == "19:00"
    assert result.plan.activities == PlanContent.model_validate(PROPOSAL).activities
    unchanged = asyncio.run(
        flow.turn("오늘 날짜가 뭐지", decision(answer="date", query_date={"mode": "offset"}))
    )
    assert unchanged.context.intake.data.end_time == "19:00"


def test_invalid_window_rejected_before_any_tools_or_mutations(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "시작 19:00 종료 13:00",
                decision(
                    act="request",
                    operation="edit",
                    delta={
                        "start_time": "19:00",
                        "end_time": "13:00",
                        "evidence": "시작 19:00 종료 13:00",
                    },
                ),
            )
        )
    assert not flow.queries and flow.store.version == 0


def test_conditions_can_be_changed_before_a_proposal_exists(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(
        flow.turn(
            "예산은 2만원",
            decision(
                act="request", operation="edit", delta={"budget": 20000, "evidence": "예산은 2만원"}
            ),
        )
    )
    assert result.context.budget == 20000 and result.plan is None


def test_successful_generation_does_not_accept_completion_context_mutations(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)

    async def completed(settings, messages, session, **kwargs):
        assert session.direct_final and session.plan_updates["budget"] == 50000
        return ai_planner.ChatResult(
            reply="합성 초안",
            plan=PlanContent.model_validate(PROPOSAL),
            context={"region": "UNREQUESTED"},
        )

    monkeypatch.setattr(ai_planner, "complete", completed)
    result = asyncio.run(
        flow.turn(
            "이 장소를 코스에 넣어줘",
            decision(act="request", operation="plan"),
            chosen_places=[{"title": "합성 장소", "address": "성수동"}],
        )
    )
    assert result.plan and result.context.region == BASE["region"]
    assert result.context.activities == [activity.title for activity in result.plan.activities]
    followup = asyncio.run(flow.turn("현재 조건 알려줘", decision()))
    assert followup.context.activities == result.context.activities
    assert all(label in followup.reply for label in result.context.activities)


def test_selected_rows_require_explicit_selection(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    with pytest.raises(HTTPException):
        bad = decision(selected=True)
        asyncio.run(
            flow.turn(
                "집 근처", bad, responses=[native(("plan_turn", bad)), native(("plan_turn", bad))]
            )
        )
    assert not flow.reads and not flow.queries and flow.store.version == 0


def test_legacy_region_is_preserved_but_requires_confirmation_before_implicit_search(monkeypatch):
    flow = EngineFlow(monkeypatch, {**BASE, "region": "합성 미검증 값"})
    result = asyncio.run(
        flow.turn(
            "카페 찾아줘",
            decision(
                act="request", operation="search", searches=[{"target": "카페", "kind": "cafe"}]
            ),
        )
    )
    assert not flow.queries
    assert result.context.region == "합성 미검증 값"
    assert result.context.turn_engine["unverified_fields"] == ["region"]
    assert result.context.dialogue.pending.field == "region"
    confirmed = asyncio.run(
        flow.turn(
            "성수동",
            {
                "act": "slot_answer",
                "operation": "resume",
                "delta": {"region": "성수동", "evidence": "성수동"},
            },
        )
    )
    assert confirmed.context.region == "성수동"
    assert confirmed.context.turn_engine["unverified_fields"] == []
    assert confirmed.candidates


def test_new_course_without_activity_asks_before_searching(monkeypatch):
    flow = EngineFlow(
        monkeypatch,
        {**BASE, "activities": [], "turn_engine": {"version": 1, "unverified_fields": []}},
    )
    missing = decision(act="request", operation="plan")
    result = asyncio.run(flow.turn("코스 만들어줘", missing))
    assert result.plan is None
    assert result.context.turn_engine["pending"]["field"] == "target"
    assert not flow.queries and flow.store.version == 1


def test_explicit_saved_place_answers_location_using_verified_row_not_alias(monkeypatch):
    context = {
        **BASE,
        "region": "",
        "dialogue": {"turn_version": 0},
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [{"target": "카페", "kind": "cafe"}],
            },
        },
    }
    flow = EngineFlow(monkeypatch, context)
    result = asyncio.run(
        flow.turn(
            "여기 주변에서",
            {"act": "slot_answer", "operation": "resume", "selected": True},
            selected=[{"source": "favorite", "id": flow.selected, "usage": "anchor"}],
        )
    )
    assert result.context.region == "성수동"
    assert result.context.dialogue.pending is None and result.candidates


def test_unresolved_private_alias_does_not_replace_existing_region(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "지인집으로 바꿔줘",
            decision(
                act="request",
                operation="edit",
                delta={"region": "지인집", "evidence": "지인집으로 바꿔줘"},
            ),
        )
    )
    assert result.context.region == BASE["region"]
    assert result.context.dialogue.pending.field == "region" and result.plan is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("region", "성수동"),
        ("budget", 25000),
        ("transport", "도보"),
        ("date", {"mode": "offset", "days": 1, "source": "내일"}),
    ],
)
def test_explicit_slot_answer_fulfills_original_task_without_reinterpreting_edits(field, value):
    from we2day_api.ai_turn_engine import compile_turn

    before = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": field,
                "resume": "search",
                "searches": [{"target": "카페", "kind": "cafe"}],
            },
        },
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "내일 성수동 도보 25000"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "slot_answer",
            "operation": "resume",
            "delta": {field: value, "evidence": body.messages[-1].content},
        }
    )
    actual = compile_turn(plan, body, before, None, TODAY)
    assert actual.operation == "search" and actual.pending == "resolve"
    assert actual.searches[0].target == "카페"


def test_explicitly_suppressed_resume_changes_only_the_requested_field():
    from we2day_api.ai_turn_engine import compile_turn

    before = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "pending": {"field": "budget", "resume": "search", "searches": [{"target": "카페"}]},
        },
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "검색은 말고 예산만 25000원으로"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "edit",
            "suppress_resume": True,
            "pending": "resolve",
            "delta": {"budget": 25000, "evidence": body.messages[-1].content},
        }
    )
    actual = compile_turn(plan, body, before, None, TODAY)
    assert actual.operation == "edit" and actual.pending == "resolve" and not actual.searches


def test_date_arithmetic_uses_grounded_latest_phrase_instead_of_model_guess():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "다음주 월요일로 바꿔줘"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "edit",
            "delta": {
                "date": {"mode": "absolute", "value": "2026-11-14", "source": "다음주 월요일"},
                "evidence": body.messages[-1].content,
            },
        }
    )
    actual = compile_turn(plan, body, BASE, None, TODAY)
    assert actual.delta.values(TODAY)["date"] == "2026-11-16"
    plan.delta.date.source = "이번주 토요일"
    with pytest.raises(ValueError, match="Date source"):
        compile_turn(plan, body, BASE, None, TODAY)


def test_activity_time_clarification_keeps_entity_and_rejects_changed_proposal():
    from we2day_api.ai_search_spec import anchor_key
    from we2day_api.ai_turn_engine import compile_turn

    proposal = PlanContent.model_validate(PROPOSAL)
    pending = {
        "field": "activity_time",
        "resume": "edit",
        "target_ref": "activity_2",
        "target_key": anchor_key(proposal.activities[1]),
    }
    before = {**BASE, "turn_engine": {"version": 1, "pending": pending}}
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "17시로"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "slot_answer",
            "operation": "resume",
            "activity_edits": [{"ref": "activity_2", "time": "17:00"}],
        }
    )
    actual = compile_turn(plan, body, before, proposal, TODAY)
    assert actual.pending == "resolve" and actual.activity_edits[0].ref == "activity_2"
    proposal.activities.reverse()
    with pytest.raises(ValueError, match="Pending activity changed"):
        compile_turn(plan, body, before, proposal, TODAY)


def test_model_projection_exposes_stable_activity_refs_not_private_read_results():
    from we2day_api.ai_turn_selector import messages

    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "두번째 시간을 바꿔줘"}]}
    )
    data = json.loads(
        messages(body, BASE, PlanContent.model_validate(PROPOSAL), TODAY)[1]["content"].split(
            "\n", 1
        )[1]
    )
    assert [a["ref"] for a in data["current_proposal"]["activities"]] == [
        "activity_1",
        "activity_2",
    ]


def test_clarification_retains_verbatim_task_and_resumes_without_reusing_stale_goal(monkeypatch):
    context = {**BASE, "turn_engine": {"version": 1}}
    flow = EngineFlow(monkeypatch, context)
    asked = asyncio.run(
        flow.turn(
            "지인 집 근처 고깃집 찾아줘",
            decision(act="request", operation="clarify", ask="region", resume="search"),
        )
    )
    pending = asked.context.turn_engine["pending"]
    assert pending["original_request"] == "지인 집 근처 고깃집 찾아줘" and pending["searches"] == []
    assert not flow.queries
    answered = asyncio.run(
        flow.turn(
            "성수동이야",
            {
                "act": "slot_answer",
                "operation": "resume",
                "delta": {"region": "성수동", "evidence": "성수동이야"},
                "searches": [{"target": "고깃집", "kind": "restaurant"}],
            },
        )
    )
    assert answered.context.dialogue.pending is None
    assert flow.queries and all("카페" not in q[1] for q in flow.queries)


def test_missing_retained_task_extraction_is_rejected_before_stale_search():
    from we2day_api.ai_turn_engine import compile_turn

    before = {
        **BASE,
        "place_search": {"targets": [{"query": "카페", "kind": "cafe"}]},
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [],
                "original_request": "고깃집 찾아줘",
            },
        },
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "성수동"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "slot_answer",
            "operation": "resume",
            "delta": {"region": "성수동", "evidence": "성수동"},
        }
    )
    with pytest.raises(ValueError, match="Extract search tasks"):
        compile_turn(plan, body, before, None, TODAY)


def test_explicit_answer_supplies_pending_search_dependencies(monkeypatch):
    before = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [],
                "original_request": "고깃집 찾아줘",
            },
        },
    }
    flow = EngineFlow(monkeypatch, before)
    result = asyncio.run(
        flow.turn(
            "성수동",
            decision(
                act="slot_answer",
                operation="resume",
                delta={"region": "성수동", "evidence": "성수동"},
                searches=[{"target": "고깃집", "kind": "restaurant"}],
            ),
        )
    )
    assert result.context.dialogue.pending is None
    assert flow.queries and all("고깃집" in q[1] for q in flow.queries)


def test_unrequested_search_cannot_hide_inside_an_edit(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    bad = decision(
        act="request",
        operation="edit",
        delta={"budget": 25000, "evidence": "25000원"},
        searches=[{"target": "카페"}],
    )
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "25000원", bad, responses=[native(("plan_turn", bad)), native(("plan_turn", bad))]
            )
        )
    assert not flow.queries and flow.store.version == 0


def test_place_provider_failure_never_commits_other_condition_changes(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)

    class FailingIO:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            raise HTTPException(503, "place_search_unavailable")

    monkeypatch.setattr(ai_planner, "ToolIO", FailingIO)
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "성수동에서 카페 찾아줘",
                decision(
                    act="request",
                    operation="search",
                    delta={"region": "성수동", "evidence": "성수동에서 카페 찾아줘"},
                    searches=[{"target": "카페", "kind": "cafe"}],
                ),
            )
        )
    assert flow.store.version == 0 and flow.store.context == BASE


def test_window_and_existing_preferences_remain_in_the_only_semantic_projection():
    from we2day_api.ai_turn_selector import messages

    context = {
        **BASE,
        "intake": {"data": {"start_time": "14:00", "end_time": "18:00"}},
        "dialogue": {"excluded_kinds": ["cafe"], "rejected_places": ["합성 제외 장소"]},
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "다른 곳으로 추천해줘"}]}
    )
    data = json.loads(messages(body, context, None, TODAY)[1]["content"].split("\n", 1)[1])
    assert data["time_window"] == {"start_time": "14:00", "end_time": "18:00"}
    assert data["preferences"]["excluded_kinds"] == ["cafe"]


def test_quoted_pending_status_is_not_a_background_promise_classifier(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    reply = (
        "현재 지역을 확인하는 질문이 남아 있고 카페를 찾는 중이라는 요청이 보관돼 있어요. "
        "예산은 50,000원이에요."
    )
    result = asyncio.run(
        flow.turn("지금 상태 알려줘", decision(answer="conversation", reply=reply))
    )
    assert result.reply == reply and result.context.budget == BASE["budget"]


def test_unavailable_saved_place_capability_is_narrowed_in_model_schema():
    from we2day_api.ai_turn_selector import format_json

    schema = json.loads(format_json(False))["json_schema"]["schema"]

    def visit(value):
        if isinstance(value, dict):
            if "selected" in value.get("properties", {}):
                assert value["properties"]["selected"]["enum"] == [False]
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)


def test_region_label_cannot_replace_the_search_goal(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    bad = decision(
        act="request",
        operation="search",
        searches=[{"target": "성수동", "kind": "restaurant", "area": "성수동"}],
    )
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "성수동에서 먹을 곳",
                bad,
                responses=[native(("plan_turn", bad)), native(("plan_turn", bad))],
            )
        )
    assert not flow.queries and flow.store.version == 0


def test_exclusion_restore_and_side_question_preserve_the_existing_course(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "성수 카페는 앞으로 후보에서 제외해줘",
            decision(
                act="request",
                operation="edit",
                preferences={
                    "exclude_places": ["성수 카페"],
                    "evidence": "성수 카페는 앞으로 후보에서 제외해줘",
                },
            ),
        )
    )
    assert result.plan is None and result.context.dialogue.rejected_places == ["성수 카페"]
    assert flow.store.proposal == PROPOSAL
    question = asyncio.run(flow.turn("얼마였지", decision()))
    assert question.context.dialogue.rejected_places == ["성수 카페"]
    restored = asyncio.run(
        flow.turn(
            "성수 카페 제외 취소",
            decision(
                act="request",
                operation="edit",
                preferences={"restore_places": ["성수 카페"], "evidence": "성수 카페 제외 취소"},
            ),
        )
    )
    assert restored.context.dialogue.rejected_places == [] and restored.plan is None


@pytest.mark.parametrize(
    ("text", "area", "skip", "want"),
    [
        ("서울 종로구에서 카페는 제외하고 서점만 추천해 줘", "서울 종로구", "cafe", "서점"),
        ("광안역에서 식당 말고 공원 찾아주세요", "광안역", "restaurant", "공원"),
        ("연남동에서 서점을 빼고 카페를 보여줘", "연남동", "bookstore", "카페"),
    ],
)
def test_search_binds_only_requested_category(monkeypatch, text, area, skip, want):
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(flow.turn(text, decision(act="request", operation="search")))
    assert len(flow.models) == 1 and len(flow.queries) == 1
    assert result.context.region == area and result.context.activities == [want]
    assert result.context.dialogue.excluded_kinds == [skip]
    assert want in flow.queries[0][1]


@pytest.mark.parametrize(
    "text",
    [
        "집에서 카페 말고 공원 찾아줘",
        "내일 강남역에서 서점 말고 공원 찾아줘",
        "서울역에서 카페 말고 커피 찾아줘",
        "서울역에서 샌드위치 말고 공원 찾아줘",
        "서울역에서 카페 말고 서점이나 공원 찾아줘",
        "강남역에서 카페 빼고 공원 찾아줘. 5시 이후로",
    ],
)
def test_incomplete_category_contrast_requires_full_extraction(text):
    from we2day_api.ai_turn_routing import category_contrast

    assert category_contrast(text) is None


def test_information_cannot_change_preferences():
    with pytest.raises(ValidationError):
        TurnPlan.model_validate(
            decision(preferences={"exclude_kinds": ["cafe"], "evidence": "카페"})
        )


def test_exclusion_names_require_current_explicit_evidence(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    bad = decision(
        act="request",
        operation="edit",
        preferences={"exclude_places": ["명시하지 않은 장소"], "evidence": "카페는 빼줘"},
    )
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "카페는 빼줘",
                bad,
                responses=[native(("plan_turn", bad)), native(("plan_turn", bad))],
            )
        )
    assert flow.store.version == 0


def test_time_shift_and_swap_are_server_arithmetic_with_untouched_metadata(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "두 활동을 30분씩 미뤄줘",
            decision(
                act="request",
                operation="edit",
                activity_edits=[
                    {"ref": "activity_1", "operation": "shift", "offset_minutes": 30},
                    {"ref": "activity_2", "operation": "shift", "offset_minutes": 30},
                ],
            ),
        )
    )
    assert [a.time for a in result.plan.activities] == ["14:30", "16:30"]
    assert [a.place for a in result.plan.activities] == ["서울숲", "성수 카페"]
    swapped = asyncio.run(
        flow.turn(
            "첫째랑 둘째 순서만 바꿔줘",
            decision(
                act="request",
                operation="edit",
                activity_edits=[
                    {"ref": "activity_1", "operation": "swap", "swap_with": "activity_2"}
                ],
            ),
        )
    )
    assert [a.place for a in swapped.plan.activities] == ["성수 카페", "서울숲"]
    assert swapped.plan.preparation == ["우산"]


def test_unknown_or_cross_midnight_shift_is_atomic(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    bad = decision(
        act="request",
        operation="edit",
        activity_edits=[{"ref": "activity_2", "operation": "shift", "offset_minutes": 600}],
    )
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn(
                "10시간 미뤄줘",
                bad,
                responses=[native(("plan_turn", bad)), native(("plan_turn", bad))],
            )
        )
    assert flow.store.version == 0 and flow.store.proposal == PROPOSAL


def test_cancel_does_not_restore_an_exclusion_from_a_still_open_place_selection(monkeypatch):
    flow = EngineFlow(
        monkeypatch,
        {**BASE, "dialogue": {"turn_version": 0, "rejected_places": ["성수 카페"]}},
        PROPOSAL,
    )
    result = asyncio.run(
        flow.turn(
            "취소해",
            decision(act="request", operation="cancel", pending="resolve"),
            chosen_places=[{"title": "성수 카페", "address": "성수동"}],
        )
    )
    assert result.context.dialogue.rejected_places == ["성수 카페"]
    assert not flow.queries


@pytest.mark.parametrize(
    "source,expected",
    [
        ("2만5천원", 25000),
        ("0원", 0),
        ("3.5만원", 35000),
        ("12,000원", 12000),
        ("인당2만원", None),
        ("알아서", None),
    ],
)
def test_budget_normalization_only_consumes_numeric_slot_values(source, expected):
    from we2day_api.ai_turn_routing import quoted_money

    assert quoted_money(source) == expected


def test_bound_argument_schema_does_not_offer_another_operation():
    from we2day_api.ai_turn_selector import format_json

    schema = json.loads(format_json(False, "resume"))["json_schema"]["schema"]
    assert schema["properties"]["decision"]["$ref"].endswith("/ResumeTurn")
    assert "ReadTurn" not in schema["$defs"] and "PlanTurn" not in schema["$defs"]


def test_answer_slot_is_quoted_and_does_not_reinterpret_a_side_question():
    from we2day_api.ai_turn_routing import Route, ready_route

    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "성수동"}]}
    )
    context = {**BASE, "turn_engine": {"pending": {"field": "region", "resume": "search"}}}
    plan = ready_route(Route(kind="resume", value="성수동"), body, context, TODAY)
    assert plan.delta.region == "성수동" and plan.operation == "resume"
    assert ready_route(Route(kind="resume", value="다른 동네"), body, context, TODAY) is None
    assert ready_route(Route(kind="status"), body, context, TODAY).operation == "answer"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("region", "부산 서면", "부산 서면에서 밥 먹고 카페 가고 싶어."),
        ("region", "성수동", "성수동에서 보면 돼"),
        ("transport", "도보", "도보로 갈게. 점심은 빼고 전시만 보자."),
        ("date", "내일", "내일 오후 세 시에 시작할래"),
        ("budget", "5만원", "5만원, 대중교통으로 바꿔줘"),
        ("budget", "5만원", "-5만원"),
        ("region", None, "선택한 곳에서 식사하고 산책도 할래"),
    ],
)
def test_resume_with_additional_text_requires_full_extraction(field, value, message):
    from we2day_api.ai_turn_routing import Route, ready_route

    body = ai_planner.ChatInput.model_validate({"messages": [{"role": "user", "content": message}]})
    if value is None:
        body = body.model_copy(update={"chosen_places": [{"title": "선택한 곳"}]})
    context = {"turn_engine": {"pending": {"field": field, "resume": "plan"}}}
    assert ready_route(Route(kind="resume", value=value), body, context, TODAY) is None


def test_wire_decodes_only_nullable_search_text_defaults():
    from we2day_api.ai_turn_wire import decode_turn

    target = {"target": "비건 음식", "area": None, "anchor_ref": None, "qualifier": None}

    def decode(search):
        return decode_turn({"decision": {"kind": "search", "searches": [search]}})

    task = decode(target).searches[0]
    assert (task.area, task.anchor_ref, task.qualifier) == ("", "", "")
    assert target["qualifier"] is None
    for key in ("target", "kind", "mode", "category_retrieval", "unknown"):
        with pytest.raises(ValidationError):
            decode({**target, key: None})
    with pytest.raises(ValidationError):
        decode({**target, "anchor_ref": "invalid"})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("역삼에서 식사를 하고 카페 가자", ["식사", "카페"]),
        ("역삼 근처에서 과학관이랑 공원, 서점 가고 싶어.", ["과학관", "공원", "서점"]),
        ("역삼에서 밥 먹고 카페 가고 싶어.", ["밥", "카페"]),
        ("역삼에서 서점이랑 카페 말고 공원", []),
        ("역삼에서 서점과 카페, 5만원 이내", []),
        ("역삼에서 서점이랑 카페거리", []),
        ("역삼에서 서점이나 카페", []),
        ("역삼에서 동물병원과 카페", []),
        ("역삼에서 공원과 카페와 서점과 영화와 도서관", []),
    ],
)
def test_only_fully_covered_region_lists_can_supply_search_labels(text, expected):
    from we2day_api.ai_turn_routing import region_goals

    assert [g["target"] for g in region_goals(text, "역삼")] == expected


@pytest.mark.parametrize(
    ("text", "index", "time"),
    [
        ("첫 번째 활동 시작 시간만 오후 5시로 바꿔줘. 다른 조건은 그대로.", 0, "17:00"),
        ("두 번째 활동 시간만 18:00으로 바꿔줘", 1, "18:00"),
        ("마지막 일정 시각을 오전 11시 30분으로 수정해줘", 1, "11:30"),
        ("두 번째만 17:10으로 옮겨줘", 1, "17:10"),
        ("첫 일정을 13:40으로 수정해 주세요", 0, "13:40"),
        ("1번을 13:40으로 수정해줘", 0, "13:40"),
        ("두번째는 17:45로 해 줘", 1, "17:45"),
        ("마지막 활동을 오후 5시 30분으로 변경해줘", 1, "17:30"),
    ],
)
def test_typed_clock_edit_preserves_all_other_fields(monkeypatch, text, index, time):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(flow.turn(text, decision(operation="edit")))
    expected = PlanContent.model_validate(PROPOSAL)
    expected.activities[index].time = time
    assert result.plan == expected and len(flow.models) == 1


@pytest.mark.parametrize(
    "text",
    [
        "첫 번째 시간만 5시로 바꿔줘",
        "첫 일정은 13:00, 1번만 14:00으로 해 줘",
        "마지막만 오후 6시에 맞춰서 끝나게 해줘",
        "1번을 13:40으로 수정하지 말아 주세요",
        "두 번째 시간만 18:00으로 바꿔줘. 예산도 줄여줘",
        "첫 번째 시간만 18:00으로 바꿔줘?",
        "세 번째 시간만 14:00으로 바꿔줘",
        "마지막 시간만 오후 13시로 바꿔줘",
        "첫 번째는 13:00, 마지막은 5시로 변경해줘",
        "첫 번째는 13:00, 첫째는 15:00으로 바꿔줘",
        "두 번째는 13:00, 마지막은 15:00으로 바꿔줘",
        "첫 번째는 13:00, 두 번째는 바꾸지 말고 마지막은 16:00으로 바꿔줘",
        "첫 번째는 13:00, 예산은 3만원으로 바꿔줘",
        "1번은 13:00, 3번은 18:00으로 바꿔줘",
        "1번은 13:00, 2번은 18:00으로 바꿔줘?",
        "1번은 13:00, 2번은 18:00으로 바꿔줘. 그리고 카페는 빼줘",
    ],
)
def test_ambiguous_clocks_and_more_changes_require_full_extraction(text):
    from we2day_api.ai_turn_routing import activity_clock_edit

    assert activity_clock_edit(text, PlanContent.model_validate(PROPOSAL)) is None


@pytest.mark.parametrize(
    "text",
    [
        "첫 번째는 13:10, 두 번째는 16:15로 바꿔줘",
        "마지막 시간은 오후 4시 15분 그리고 첫째는 13:10으로 변경해줘",
        "1번은 13:10，2번은 16:15로 바꿔줘. 다른 조건은 그대로.",
    ],
)
def test_multiple_times_one_classification_preserves_every_other_field(monkeypatch, text):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(flow.turn(text, decision(operation="edit")))
    expected = PlanContent.model_validate(PROPOSAL)
    expected.activities[0].time = "13:10"
    expected.activities[1].time = "16:15"
    assert result.plan == expected and len(flow.models) == 1
    assert result.context.requirements == BASE["requirements"]


@pytest.mark.parametrize(
    "previous", [None, {"field": "region", "resume": "search", "searches": []}]
)
def test_unknown_reference_does_not_open_a_speculative_search(monkeypatch, previous):
    context = {**BASE, "turn_engine": {"version": 1, "pending": previous}}
    flow = EngineFlow(monkeypatch, context, None)
    plan = {
        "act": "request",
        "operation": "clarify",
        "ask": "activities",
        "resume": "search",
        "delta": {"clear": ["activities"], "evidence": "그거 빼줘."},
    }
    result = asyncio.run(flow.turn("그거 빼줘.", plan))
    assert result.context.activities == BASE["activities"]
    assert "어떤" in result.reply
    assert not result.plan and not flow.queries
    assert result.context.model_dump()["turn_engine"].get("pending") == previous


def test_wire_treats_missing_optional_edit_settings_as_no_other_changes(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    payload = {
        "operation": "edit",
        "preferences": None,
        "searches": None,
        "pending": None,
        "suppress_resume": None,
        "activity_edits": [{"ref": "activity_1", "operation": "update", "time": "17:00"}],
    }
    result = asyncio.run(flow.turn("첫 번째 활동 시작 시간만 오후 5시로 바꿔줘.", payload))
    expected = PlanContent.model_validate(PROPOSAL)
    expected.activities[0].time = "17:00"
    assert result.plan == expected and not flow.queries


def test_wire_never_relaxes_required_or_unknown_fields():
    from we2day_api.ai_turn_wire import decode_turn

    for payload in (
        {"kind": "search", "searches": None},
        {"kind": "cancel", "preferences": None},
        {"kind": "cancel", "searches": None},
        {"kind": "edit", "suppress_resume": "no"},
    ):
        with pytest.raises(ValidationError):
            decode_turn({"decision": payload})


@pytest.mark.parametrize("repaired", [True, False])
def test_region_and_activity_resume_does_not_silently_drop_goals(monkeypatch, repaired):
    context = {
        **BASE,
        "region": "",
        "activities": [],
        "turn_engine": {
            "version": 1,
            "pending": {"field": "region", "resume": "plan", "searches": []},
        },
    }
    flow = EngineFlow(monkeypatch, context)
    message = "서면에서 식당이랑 카페 가고 싶어."
    partial = {"operation": "resume", "delta": {"region": "서면", "evidence": message}}
    targets = [{"target": "식당", "kind": "restaurant"}, {"target": "카페", "kind": "cafe"}]
    responses = [
        native(("plan_turn", partial)),
        native(("plan_turn", {**partial, "searches": targets if repaired else []})),
    ]
    result = asyncio.run(flow.turn(message, partial, responses=responses))
    assert len(flow.models) == 3
    assert "check_additional_activities" in flow.models[-1]["messages"][0]["content"]
    assert result.context.region == "서면" and str(result.context.date) == BASE["date"]
    if repaired:
        assert sorted(flow.queries) == [("places", "서면 식당"), ("places", "서면 카페")]
    else:
        assert not flow.queries and "서면" in result.reply and "어떤 활동" in result.reply


def test_argument_extraction_cannot_switch_a_fixed_search_into_a_calendar_read(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    search = decision(
        act="request",
        operation="search",
        searches=[{"target": "카페", "kind": "cafe", "area": "성수동"}],
    )
    wrong = decision(reads=[{"name": "read_shared_calendar"}])
    from we2day_api import ai_turn_selector
    from we2day_api.ai_turn_routing import Route

    async def fixed(*args):
        return Route(kind="search")

    monkeypatch.setattr(ai_turn_selector, "classify", fixed)
    result = asyncio.run(
        flow.turn(
            "성수동 카페",
            {},
            responses=[native(("plan_turn", wrong)), native(("plan_turn", search))],
        )
    )
    assert not flow.reads and result.candidates
    assert len(flow.models) == 2


@pytest.mark.parametrize(
    "kind,continuation,expected",
    [("search", True, "resume"), ("resume", False, "resume"), ("status", False, "status")],
)
def test_dialogue_relation_is_independent_of_underlying_work_kind(kind, continuation, expected):
    from we2day_api.ai_turn_routing import classify

    context = {
        "turn_engine": {
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [{"target": "카페", "kind": "cafe"}],
            }
        }
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "성수동에서 보면 돼"}]}
    )

    def provider(request):
        encoded = json.loads(request.content)
        assert "current_proposal" not in json.loads(encoded["input"][1]["content"])
        return response_output(
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "kind": kind,
                                        "continuation": continuation,
                                        "value": "성수동" if expected == "resume" else None,
                                    }
                                )
                            },
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await classify(
                body,
                context,
                TODAY,
                Settings(_env_file=None),
                client,
                Budget(),
                RunStats("test"),
                __import__("time").monotonic() + 30,
            )

    assert asyncio.run(run()).kind == expected


def test_informational_route_cannot_also_consume_a_pending_answer():
    from we2day_api.ai_turn_routing import classify

    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "이번주 토요일 언제지"}]}
    )

    async def run():
        def provider(request):
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"kind": "date", "continuation": True, "value": "토요일"}
                                )
                            }
                        }
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await classify(
                body,
                {"dialogue": {"pending": {"field": "region", "resume": "search"}}},
                TODAY,
                Settings(_env_file=None),
                client,
                Budget(),
                RunStats("test"),
                __import__("time").monotonic() + 30,
            )

    with pytest.raises(HTTPException):
        asyncio.run(run())


def test_model_only_receives_current_activity_refs_and_cannot_invent_an_anchor():
    from we2day_api.ai_turn_selector import format_json

    empty = json.loads(format_json(False, "search", 0))["json_schema"]["schema"]
    assert empty["$defs"]["SearchTask"]["properties"]["anchor_ref"]["enum"] == [""]
    active = json.loads(format_json(False, "search", 2))["json_schema"]["schema"]
    assert active["$defs"]["SearchTask"]["properties"]["anchor_ref"]["enum"] == [
        "",
        "activity_1",
        "activity_2",
    ]


def test_current_is_not_a_saved_plan_identifier():
    from we2day_api.ai_turn_contract import ReadTask

    with pytest.raises(ValidationError):
        ReadTask(name="read_shared_plan", plan_id="current")


def test_truncated_route_cannot_change_or_consume_pending_state(monkeypatch):
    context = {
        **BASE,
        "dialogue": {"turn_version": 0, "pending": {"field": "region", "resume": "search"}},
    }
    flow = EngineFlow(monkeypatch, context, PROPOSAL)
    truncated = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"content": '{"kind":"resume","continuation'},
                    "finish_reason": "length",
                }
            ]
        },
    )
    with pytest.raises(HTTPException):
        asyncio.run(flow.turn("성수동", {}, responses=[truncated, truncated]))
    assert flow.store.version == 0 and flow.store.context == context and not flow.queries


@pytest.mark.parametrize("valid_arguments", [True, False])
def test_routing_and_argument_recovery_share_one_repair_and_three_calls(
    monkeypatch, valid_arguments
):
    context = {
        **BASE,
        "region": "",
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [{"target": "카페", "kind": "cafe"}],
            },
        },
    }
    flow = EngineFlow(monkeypatch, context)
    incomplete = httpx.Response(200, json={"status": "incomplete", "output": []})
    payload = decision(
        operation="resume", act="slot_answer", delta={"region": "성수동", "evidence": "성수동이야"}
    )
    if not valid_arguments:
        payload["delta"]["budget"] = -1

    async def run():
        return await flow.turn(
            "성수동이야", payload, responses=[incomplete, native(("plan_turn", payload))]
        )

    if valid_arguments:
        result = asyncio.run(run())
        assert result.candidates and result.context.region == "성수동"
        assert flow.stats[-1]["selection_repair_attempts"] == 1
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(run())
        assert error.value.detail == "ai_selection_failed"
        assert flow.store.version == 0 and not flow.queries
    assert len(flow.models) == 3


@pytest.mark.parametrize("status", [429, 503])
def test_route_provider_limits_and_failures_never_enter_format_retry(monkeypatch, status):
    flow = EngineFlow(monkeypatch, BASE)
    with pytest.raises(HTTPException) as error:
        asyncio.run(flow.turn("현재 조건 알려줘", {}, responses=[httpx.Response(status, json={})]))
    assert error.value.status_code == status and len(flow.models) == 1
    assert flow.store.version == 0 and not flow.queries


def test_unreviewed_results_are_not_reported_as_an_empty_search_after_repair(monkeypatch):
    from we2day_api.places import SearchResults

    flow = EngineFlow(monkeypatch, BASE)

    class IO:
        def __init__(self, *args):
            self.stats, self.budget = args[-1], args[-2]

        async def perform(self, action):
            flow.queries.append(action)
            return SearchResults(
                items=[
                    {
                        "title": "합성 식당",
                        "category": "음식점>한식",
                        "roadAddress": "서울특별시 성동구 성수동 1",
                    }
                ]
            )

    monkeypatch.setattr(ai_planner, "ToolIO", IO)
    payload = decision(
        operation="search",
        searches=[
            {
                "target": "먹을 만한 곳",
                "kind": "restaurant",
                "mode": "category",
                "area": "성수동",
                "category_retrieval": True,
            }
        ],
    )
    incomplete = httpx.Response(200, json={"status": "incomplete", "output": []})
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            flow.turn(
                "성수동에서 먹을 만한 곳 찾아줘",
                payload,
                responses=[incomplete, native(("plan_turn", payload))],
            )
        )
    assert error.value.detail == "ai_selection_failed"
    assert len(flow.models) == 3 and len(flow.queries) == 1
    assert flow.store.version == 0 and flow.store.context == BASE
    assert all(model["text"]["format"] == {"type": "text"} for model in flow.models)


@pytest.mark.parametrize(
    "area", ["지인 집 근처", "누군가 회사 주변", "친구 직장 인근에서", "우리집 주위"]
)
def test_private_alias_proximity_is_not_a_public_search_location(monkeypatch, area):
    flow = EngineFlow(monkeypatch, BASE)
    text = f"{area} 고깃집 찾아줘"
    result = asyncio.run(
        flow.turn(
            text,
            decision(
                act="request",
                operation="search",
                delta={"region": area, "evidence": text},
                searches=[{"target": "고깃집", "kind": "restaurant", "area": area}],
            ),
        )
    )
    assert not flow.queries and result.context.dialogue.pending.field == "region"
    assert result.context.region == BASE["region"]
    assert result.context.turn_engine["pending"]["searches"][0]["target"] == "고깃집"


@pytest.mark.parametrize("alias", ["누군가 집", "누군가 회사", "아주 긴 이름의 개인 직장"])
@pytest.mark.parametrize("relation", ["근처", "주변", "인근", "주위"])
@pytest.mark.parametrize("tail", ["", "에서", " 카페"])
def test_relative_private_location_keeps_its_basis_even_with_trailing_activity(
    alias, relation, tail
):
    from we2day_api.ai_place_answers import private_anchor

    assert private_anchor(f"{alias} {relation}{tail}")


def test_authored_form_has_a_fixed_operation_without_semantic_model_routing(monkeypatch):
    from we2day_api import ai_turn_selector

    async def forbidden(*args):
        raise AssertionError("Form operation is already explicit")

    monkeypatch.setattr(ai_turn_selector, "classify", forbidden)
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(
        flow.turn(
            "입력한 조건",
            decision(
                act="request", operation="search", searches=[{"target": "카페", "kind": "cafe"}]
            ),
            brief={"date": None, "region": "성수동", "activities": ["카페"], "recommend": False},
        )
    )
    assert result.candidates and result.plan is None and result.context.date is None
    assert flow.stats[-1]["model_calls"] == 1


def test_unknown_private_basis_cannot_fall_back_to_an_old_course_anchor(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "지인 집 근처에서 고깃집 찾아줘",
            decision(
                act="request",
                operation="search",
                delta={"region": "지인 집 근처", "evidence": "지인 집 근처에서 고깃집 찾아줘"},
                searches=[
                    {
                        "target": "고깃집",
                        "kind": "restaurant",
                        "area": "지인 집 근처",
                        "anchor_ref": "activity_2",
                    }
                ],
            ),
        )
    )
    assert not flow.queries and result.context.dialogue.pending.field == "region"
    assert result.context.region == BASE["region"]


def test_explicit_new_query_area_takes_precedence_over_an_old_course_reference(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "부산시에서 카페 찾아줘",
            decision(
                act="request",
                operation="search",
                searches=[
                    {"target": "카페", "kind": "cafe", "area": "부산시", "anchor_ref": "activity_1"}
                ],
            ),
        )
    )
    assert flow.queries and all("부산시" in q[1] for q in flow.queries)
    assert result.context.region == BASE["region"]


def test_final_place_refs_are_request_local_and_only_include_current_evidence():
    one = ai_planner.answer_format("2026-11-14", 1, allowed_refs=["public_a"])
    two = ai_planner.answer_format("2026-11-14", 1, allowed_refs=["public_b"])

    def refs(fmt):
        return fmt["json_schema"]["schema"]["$defs"]["ModelActivity"]["properties"][
            "place_ref"
        ].get("enum")

    assert refs(one) == ["public_a"] and refs(two) == ["public_b"]
    assert refs(ai_planner.ANSWER_FORMAT) is None


def test_new_edit_does_not_silently_resume_an_old_search(monkeypatch):
    before = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [{"target": "카페", "kind": "cafe"}],
            },
        },
    }
    flow = EngineFlow(monkeypatch, before, PROPOSAL)
    result = asyncio.run(
        flow.turn(
            "검색 말고 지역만 부산시로 바꿔줘",
            decision(
                act="request",
                operation="edit",
                delta={"region": "부산시", "evidence": "지역만 부산시로 바꿔줘"},
            ),
        )
    )
    assert result.context.region == "부산시" and result.context.dialogue.pending is None
    assert not flow.queries


@pytest.mark.parametrize("area", ["여기", "내 근처", "현재 위치", "그곳"])
def test_unknown_relative_location_is_a_question_not_a_literal_query(monkeypatch, area):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    text = f"{area} 카페 찾아줘"
    result = asyncio.run(
        flow.turn(
            text,
            decision(
                act="request",
                operation="search",
                delta={"region": area, "evidence": text},
                searches=[
                    {"target": "카페", "kind": "cafe", "area": area, "anchor_ref": "activity_2"}
                ],
            ),
        )
    )
    assert not flow.queries and result.context.dialogue.pending.field == "region"
    assert result.context.region == BASE["region"]


def test_location_answer_substitutes_the_original_unresolved_search_argument():
    from we2day_api.ai_turn_engine import compile_turn

    before = {
        **BASE,
        "turn_engine": {
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [{"target": "고깃집", "kind": "restaurant", "area": "친구집 주변"}],
            }
        },
    }
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "성수동"}]}
    )
    plan = TurnPlan.model_validate(
        {
            "act": "slot_answer",
            "operation": "resume",
            "delta": {"region": "성수동", "evidence": "성수동"},
        }
    )
    actual = compile_turn(plan, body, before, None, TODAY)
    assert actual.searches[0].area == "성수동" and actual.searches[0].target == "고깃집"


@pytest.mark.parametrize(
    "payload",
    [
        {"clear": ["date"]},
        {"date": {"mode": "absolute", "value": "2026-11-15"}, "budget": 0},
        {"date": {"mode": "absolute", "value": "2026-11-15"}, "clear": ["region"]},
    ],
)
def test_read_continuation_rejects_planning_patches_before_execution(payload):
    before = {
        **BASE,
        "turn_engine": {
            "pending": {
                "field": "date",
                "resume": "answer",
                "reads": [{"name": "read_shared_calendar"}],
            }
        },
    }
    snapshot = copy.deepcopy(before)
    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="2026-11-15")])
    plan = TurnPlan.model_validate({"act": "slot_answer", "operation": "resume", "delta": payload})
    with pytest.raises(ValueError, match="Read answers cannot patch planning state"):
        bind_continuation(plan, before, body)
    assert before == snapshot


def test_read_title_answer_binds_only_to_query_not_current_proposal():
    before = {
        **BASE,
        "turn_engine": {
            "pending": {
                "field": "title",
                "resume": "answer",
                "reads": [{"name": "read_shared_plan"}],
            }
        },
    }
    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="가을 산책")])
    plan = TurnPlan(act="slot_answer", operation="resume", title="가을 산책")
    compiled = bind_continuation(plan, before, body)
    assert compiled.reads[0].title == "가을 산책"
    assert compiled.title is None and compiled.delta.values(TODAY) == {}
    assert before["turn_engine"]["pending"]["field"] == "title"


@pytest.mark.parametrize("target", ["카afe", "unrequested venue", "가짜검색", "선택하지않은활동"])
def test_search_arguments_cannot_invent_or_corrupt_user_terms(target):
    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동 카페 찾아줘")]
    )
    plan = TurnPlan(
        act="request", operation="search", searches=[{"target": target, "area": "성수동"}]
    )
    with pytest.raises(ValueError, match="Search target must quote"):
        validate_effects(plan, body, BASE, None, TODAY)


@pytest.mark.parametrize(
    "target,wrong", [("음식점", "cafe"), ("카페", "restaurant"), ("도서관", "park")]
)
def test_quoted_search_kind_cannot_silently_change_activity_scope(target, wrong):
    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content=f"성수동 {target} 찾아줘")]
    )
    plan = TurnPlan(act="request", operation="search", searches=[{"target": target, "kind": wrong}])
    with pytest.raises(ValueError, match="Search kind conflicts"):
        validate_effects(plan, body, BASE, None, TODAY)


def test_wire_schema_requires_explicit_condition_preservation_without_default_effects():
    from we2day_api.ai_turn_selector import format_json

    schema = json.loads(format_json(False, "search", 0))["json_schema"]["schema"]
    assert set(schema["$defs"]["SearchTurn"]["required"]) == {"kind", "searches", "delta"}
    assert set(schema["$defs"]["SearchTask"]["required"]) == {
        "target",
        "kind",
        "mode",
        "area",
        "category_retrieval",
    }
    assert set(schema["$defs"]["Delta"]["required"]) == set(schema["$defs"]["Delta"]["properties"])
    assert schema["$defs"]["Delta"]["additionalProperties"] is False


def test_provider_schema_omits_regex_without_weakening_server_validation():
    from we2day_api.ai_turn_contract import SearchTask
    from we2day_api.ai_turn_selector import format_json

    schema = json.loads(format_json(False, "plan", 0))["json_schema"]["schema"]
    assert "pattern" not in json.dumps(schema)
    with pytest.raises(ValidationError):
        SearchTask(target="카페<script>")
    with pytest.raises(ValidationError):
        SearchTask(target="카페", anchor_ref="activity_999")
    assert schema["$defs"]["SearchTask"]["properties"]["anchor_ref"]["enum"] == [""]


def test_unchanged_echo_is_not_a_new_condition_change():
    from we2day_api.ai_turn_engine import compile_turn

    context = {**BASE, "turn_engine": {"version": 1, "unverified_fields": []}}
    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="정한 날짜 그대로 카페 코스 만들어 줘")]
    )
    plan = TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "plan",
            "delta": {
                "date": {"mode": "absolute", "value": BASE["date"], "source": BASE["date"]},
                "region": BASE["region"],
                "budget": BASE["budget"],
                "transport": BASE["transport"],
                "activities": BASE["activities"],
                "evidence": "model paraphrase is not new evidence",
            },
        }
    )
    compiled = compile_turn(plan, body, context, None, TODAY)
    assert compiled.delta.values(TODAY) == {}
    assert compiled.searches[0].target == "카페"
    assert context["date"] == BASE["date"]


def test_changed_value_still_requires_user_evidence_after_noop_normalization():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="카페 코스 만들어 줘")]
    )
    plan = TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "plan",
            "delta": {
                "region": BASE["region"],
                "budget": 100000,
                "evidence": "not the latest user quote",
            },
        }
    )
    with pytest.raises(ValueError, match="Ungrounded condition change"):
        compile_turn(plan, body, BASE, None, TODAY)


def test_explicit_clear_and_unverified_reconfirmation_are_not_dropped_as_noops():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동으로, 날짜는 미정으로 해줘")]
    )
    context = {**BASE, "date": None}
    plan = TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "edit",
            "delta": {"region": "성수동", "clear": ["date"], "evidence": body.messages[-1].content},
        }
    )
    # The legacy region is explicitly confirmed even though its text is equal.
    actual = compile_turn(plan, body, context, None, TODAY)
    assert actual.delta.region == "성수동" and actual.delta.clear == ["date"]


@pytest.mark.parametrize("region", ["성수동", "중랑구", "양주시", "해운대구"])
def test_literal_region_reconfirmation_does_not_need_a_duplicate_quote(region):
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content=f"{region} 카페 찾아줘")]
    )
    before = {**BASE, "region": region}
    plan = TurnPlan(
        act="request",
        operation="search",
        delta={"region": region},
        searches=[{"target": "카페", "area": region}],
    )
    actual = compile_turn(plan, body, before, None, TODAY)
    assert actual.delta.region == region
    assert actual.delta.values(TODAY) == {"region": region}


def test_intrinsic_region_proof_cannot_authorize_an_unrelated_change():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동 카페 찾아줘")]
    )
    plan = TurnPlan(
        act="request",
        operation="search",
        delta={"region": "성수동", "budget": 1},
        searches=[{"target": "카페"}],
    )
    with pytest.raises(ValueError, match="Ungrounded condition change"):
        compile_turn(plan, body, BASE, None, TODAY)


def test_optional_kind_and_area_prefix_are_normalized_before_policy_binding():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동에서 카페 찾아줘")]
    )
    plan = TurnPlan(
        act="request", operation="search", searches=[{"target": "성수동 카페", "area": "성수동"}]
    )
    actual = compile_turn(plan, body, BASE, None, TODAY)
    assert actual.searches[0].target == "카페" and actual.searches[0].kind == "cafe"


def test_generic_activity_does_not_restore_an_exact_name_filter():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="카페 찾아줘")])
    plan = TurnPlan(
        act="request", operation="search", searches=[{"target": "카페", "mode": "exact_name"}]
    )
    actual = compile_turn(plan, body, BASE, None, TODAY)
    assert actual.searches[0].mode == "category" and actual.searches[0].kind == "cafe"


def test_exact_venue_with_area_in_its_name_preserves_the_literal_title():
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동 하루카페 찾아줘")]
    )
    plan = TurnPlan(
        act="request",
        operation="search",
        searches=[{"target": "성수동 하루카페", "area": "성수동", "mode": "exact_name"}],
    )
    actual = compile_turn(plan, body, BASE, None, TODAY)
    assert (
        actual.searches[0].target == "성수동 하루카페" and actual.searches[0].mode == "exact_name"
    )


def test_model_date_arguments_do_not_offer_conflicting_offset_slots():
    from we2day_api.ai_turn_selector import format_json

    spec = json.loads(format_json(False, "edit", 0))["json_schema"]["schema"]["$defs"]["DateSpec"]
    assert set(spec["properties"]) == {"mode", "source", "value"}
    assert spec["properties"]["mode"]["enum"] == ["absolute"]
    assert set(spec["required"]) == {"mode", "source"}


def test_inferred_kind_keeps_query_and_relevance_policy_in_the_same_identity(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(
        flow.turn(
            "성수동에서 카페 찾아줘",
            decision(
                act="request",
                operation="search",
                searches=[{"target": "성수동 카페", "area": "성수동"}],
            ),
        )
    )
    assert len(result.candidates) == 1 and result.candidates[0].title == "성수 카페"
    assert result.plan is None
    assert flow.queries[0][1] == "성수동 카페"


@pytest.mark.parametrize("has_pending", [False, True])
def test_route_schema_only_offers_existing_pending_task_relations(has_pending):
    from we2day_api.ai_turn_routing import classify

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="예산을 3만원으로 바꿔")]
    )
    context = (
        {"dialogue": {"pending": {"field": "region", "resume": "search"}}} if has_pending else {}
    )

    async def run():
        def provider(request):
            data = json.loads(request.content)
            state = json.loads(data["input"][1]["content"])
            assert (
                state
                == {"today": TODAY.isoformat(), "open_field": "region", "open_operation": "search"}
                if has_pending
                else state == {}
            )
            assert data["temperature"] == (0.6 if has_pending else 0.1)
            schema = sent_schema(data)
            assert schema["required"] == (
                ["kind", "continuation", "value"] if has_pending else ["kind"]
            )
            props = schema["properties"]
            if has_pending:
                assert "resume" in props["kind"]["enum"]
            else:
                assert "resume" not in props["kind"]["enum"]
                assert set(props) == {"kind"}
            assert ("open_field" in data["input"][0]["content"]) == has_pending
            return response_output(
                httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"kind": "edit", "continuation": False, "value": None}
                                        if has_pending
                                        else {"kind": "edit"}
                                    )
                                },
                                "finish_reason": "stop",
                            }
                        ]
                    },
                )
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await classify(
                body,
                context,
                TODAY,
                Settings(_env_file=None),
                client,
                Budget(),
                RunStats("test"),
                __import__("time").monotonic() + 45,
            )

    assert asyncio.run(run()).kind == "edit"


@pytest.mark.parametrize(
    "invalid",
    [
        {"kind": "resume"},
        {"kind": "search", "value": "다른 지역"},
        {"kind": "search", "continuation": True},
    ],
)
def test_route_without_question_rejects_unavailable_answer_fields(invalid):
    from we2day_api.ai_turn_routing import classify

    stats = RunStats("test")
    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="예시동 카페 후보 찾아줘")]
    )

    def provider(request):
        return response_output(
            httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": json.dumps(invalid)}, "finish_reason": "stop"}
                    ]
                },
            )
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await classify(
                body,
                {},
                TODAY,
                Settings(_env_file=None),
                client,
                Budget(),
                stats,
                __import__("time").monotonic() + 45,
            )

    with pytest.raises(HTTPException) as caught:
        asyncio.run(run())
    assert caught.value.detail == "ai_selection_failed"
    assert stats.counts["selection_repair_attempts"] == 1


def test_native_workers_ai_schema_envelope_preserves_constraints_and_input():
    from we2day_api.ai_wire import workers_ai_inputs

    template = {
        "type": "object",
        "properties": {"value": {"type": "integer", "minimum": 0}},
        "required": ["value"],
        "additionalProperties": False,
    }
    original = {
        "model": "@cf/openai/gpt-oss-120b",
        "messages": [{"role": "user", "content": "synthetic"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "test_response", "strict": True, "schema": template},
        },
    }
    before = copy.deepcopy(original)
    actual = workers_ai_inputs(original)
    assert original == before
    schema = actual["response_format"]["json_schema"]
    assert "schema" not in schema and "strict" not in schema and "name" not in schema
    assert schema == {**template, "title": "test_response"}
    actual["messages"][0]["content"] = "changed"
    assert original == before


def test_native_workers_ai_format_conversion_is_idempotent_and_leaves_plain_json_alone():
    from we2day_api.ai_wire import workers_ai_inputs

    for fmt in [
        {"type": "json_object"},
        {"type": "json_schema", "json_schema": {"type": "object", "properties": {}}},
    ]:
        original = {"response_format": fmt}
        assert workers_ai_inputs(original) == original
        assert workers_ai_inputs(workers_ai_inputs(original)) == original


def test_only_the_fixed_operation_instructions_are_sent_with_one_leading_system():
    from we2day_api.ai_turn_selector import messages

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="성수동 카페 찾아줘")]
    )
    actual = messages(body, BASE, None, TODAY, kind="search")
    assert sum(m["role"] == "system" for m in actual) == 1
    assert "Fixed operation search:" in actual[0]["content"]
    assert "Fixed operation edit:" not in actual[0]["content"]
    assert actual[-1]["content"] == body.messages[-1].content


def test_new_plan_schema_represents_missing_search_goals():
    from we2day_api.ai_turn_selector import format_json

    schema = json.loads(format_json(False, "plan", 0))["json_schema"]["schema"]
    plan = schema["$defs"]["PlanTurn"]
    assert plan["required"] == ["kind", "searches", "delta"]
    assert "minItems" not in plan["properties"]["searches"]


def test_search_qualifier_does_not_block_retrieval_or_become_a_verified_fact(monkeypatch):
    from we2day_api.places import SearchResults

    class PublicSearch:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            assert action == ("places", "성수동 카페")
            return SearchResults.model_validate(
                {
                    "items": [
                        {
                            "title": "공개 카페",
                            "address": "서울 성동구 성수동 1",
                            "category": "카페",
                        },
                        {
                            "title": "다른 업종",
                            "address": "서울 성동구 성수동 2",
                            "category": "서점",
                        },
                    ]
                }
            )

    flow = EngineFlow(monkeypatch, {**BASE, "turn_engine": {"version": 1, "unverified_fields": []}})
    monkeypatch.setattr(ai_planner, "ToolIO", PublicSearch)
    result = asyncio.run(
        flow.turn(
            "성수동에서 조용히 얘기할 카페 후보만 찾아줘",
            decision(
                act="request",
                operation="search",
                searches=[
                    {
                        "target": "카페",
                        "kind": "cafe",
                        "area": "성수동",
                        "qualifier": "조용히 얘기할",
                    }
                ],
            ),
        )
    )
    assert [(c.title, c.match) for c in result.candidates] == [("공개 카페", "related")]
    assert result.plan is None and "확인 필요" in result.reply
    assert result.context.place_search["targets"][0]["qualifier"] == "조용히 얘기할"


@pytest.mark.parametrize(
    ("text", "answer", "expected"),
    [
        ("뭘 부탁했었지?", "topic", "도서관 후보"),
        ("뭘 부탁했었지?", "status", "도서관 후보"),
        ("지도에서 확인할 수 있어?", "map", "네이버 지도"),
        ("그대로 확정해줘", "write_limit", "직접"),
    ],
)
def test_information_about_current_search_never_runs_or_changes_the_task(
    monkeypatch, text, answer, expected
):
    context = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "pending": {
                "field": "region",
                "resume": "search",
                "searches": [],
                "original_request": "도서관 후보를 찾아줘",
            },
        },
    }
    flow = EngineFlow(monkeypatch, context)
    result = asyncio.run(flow.turn(text, decision(answer=answer)))
    assert expected in result.reply and not flow.queries and result.plan is None
    assert result.context.turn_engine["pending"] == context["turn_engine"]["pending"]


def test_weather_tool_date_uses_the_requested_calendar_day():
    from we2day_api.ai_turn_engine import compile_turn
    from we2day_api.ai_turn_wire import decode_turn

    text = "다음 주 토요일 서울 날씨는?"
    body = ai_planner.ChatInput.model_validate({"messages": [{"role": "user", "content": text}]})
    plan = decode_turn(
        {
            "decision": {
                "kind": "read",
                "weather": [{"city": "서울", "date": "2026-11-21"}],
            }
        }
    )
    compiled = compile_turn(plan, body, BASE, None, date(2026, 11, 18))
    assert compiled.weather[0].date == "2026-11-28"
    assert compiled.delta.date is None


def test_multiple_weather_dates_are_bound_to_the_quoted_phrases():
    from we2day_api.ai_turn_contract import WeatherTask

    today = date(2026, 11, 18)
    latest = "서울 오늘, 부산 내일 날씨"
    assert WeatherTask(city="서울", date="오늘").forecast_day(latest, today) == "2026-11-18"
    assert WeatherTask(city="부산", date="내일").forecast_day(latest, today) == "2026-11-19"
    with pytest.raises(ValueError, match="quote"):
        WeatherTask(city="부산", date="2026-11-21").forecast_day(latest, today)


def test_exact_name_uses_identity_even_without_a_provider_genre_mapping():
    from we2day_api.ai_place_policy import PlacePolicy, SearchArguments
    from we2day_api.places import PlaceResult

    args = SearchArguments(
        query="공개천문시설", mode="exact_name", name="공개천문시설", kind="museum", area="과천시"
    )
    policy = PlacePolicy()
    item = PlaceResult(title="공개천문시설", category="관람,체험>천문대", address="경기도 과천시 1")
    assert policy.relevant(item, args)
    assert not policy.relevant(item.model_copy(update={"title": "공개천문시설 기념품점"}), args)
    assert not policy.relevant(item.model_copy(update={"address": "경기도 수원시 1"}), args)


def test_neighborhood_alias_candidates_are_unconfirmed_and_city_bounded():
    from we2day_api.ai_place_policy import PlacePolicy, SearchArguments
    from we2day_api.places import PlaceResult

    args = SearchArguments(query="부산 서면 카페", kind="cafe", area="부산 서면")
    policy = PlacePolicy(allow_locality_candidates=True)
    item = PlaceResult(
        title="공개카페", category="음식점>카페", roadAddress="부산광역시 부산진구 1"
    )
    assert not policy.relevant(item, args)
    assert policy.unconfirmed(item, args)
    assert not policy.unconfirmed(
        item.model_copy(update={"roadAddress": "서울특별시 중구 1"}), args
    )
    assert not policy.unconfirmed(item.model_copy(update={"category": "서점"}), args)


def test_course_with_only_unconfirmed_locations_offers_selection_before_generation(monkeypatch):
    from we2day_api.places import SearchResults

    class Search:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            assert action == ("places", "부산 서면 카페")
            return SearchResults.model_validate(
                {
                    "items": [
                        {
                            "title": "공개 카페",
                            "roadAddress": "부산광역시 부산진구 1",
                            "category": "카페",
                        }
                    ]
                }
            )

    flow = EngineFlow(
        monkeypatch,
        {**BASE, "region": "부산 서면", "turn_engine": {"version": 1, "unverified_fields": []}},
    )
    monkeypatch.setattr(ai_planner, "ToolIO", Search)
    result = asyncio.run(
        flow.turn(
            "부산 서면 카페 한 곳으로 코스 만들어줘",
            decision(
                operation="plan",
                searches=[
                    {"target": "카페", "kind": "cafe", "area": "부산 서면"},
                ],
            ),
        )
    )
    assert result.plan is None and "선택하면 코스 초안" in result.reply
    assert result.candidates[0].match == "related"
    assert flow.stats[-1]["model_calls"] == 2


def test_exact_venue_query_uses_the_same_identity_as_the_approved_search():
    from we2day_api.ai_place_policy import PlacePolicy, SearchScope
    from we2day_api.places import PlaceResult

    policy = PlacePolicy(
        SearchScope(
            area="용산구", kinds=["museum"], exact_name="국립중앙박물관", name_kind="museum"
        ),
        "용산구 국립중앙박물관 찾아줘",
        queries=[("museum", "국립중앙박물관", "국립중앙박물관")],
    )
    args, error = policy.prepare(
        {
            "mode": "exact_name",
            "name": "국립중앙박물관",
            "query": "국립중앙박물관",
            "kind": "museum",
            "area": "용산구",
        }
    )
    assert not error and policy.query_target(args) == ("museum", "국립중앙박물관")
    item = PlaceResult(
        title="국립중앙박물관",
        category="문화시설>박물관",
        roadAddress="서울특별시 용산구 서빙고로 137",
    )
    assert policy.relevant(item, args)
    other = item.model_copy(update={"title": "국립중앙박물관 옆 카페", "category": "카페"})
    assert not policy.relevant(other, args)


def test_literal_task_area_can_confirm_existing_legacy_region_without_replacing_it(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(
        flow.turn(
            "성수동 카페 후보만",
            decision(
                act="request",
                operation="search",
                searches=[{"target": "카페", "kind": "cafe", "area": "성수동"}],
            ),
        )
    )
    assert result.context.region == BASE["region"]
    assert "region" not in result.context.model_dump()["turn_engine"]["unverified_fields"]
    old = copy.deepcopy(flow.store.context)
    status = asyncio.run(flow.turn("지금 조건은", decision()))
    assert status.context.region == BASE["region"] and not status.plan
    assert flow.store.context["region"] == old["region"]


def test_old_engine_revision_cannot_reuse_trusted_location_provenance():
    from we2day_api.ai_state import current_context

    before = {
        **BASE,
        "turn_engine": {
            "version": 1,
            "basis": 2,
            "unverified_fields": [],
            "pending": {"field": "region", "resume": "search"},
        },
    }
    actual = current_context(before, 3)
    assert actual["region"] == before["region"]
    assert actual["turn_engine"]["pending"] is None
    assert actual["turn_engine"]["unverified_fields"] == ["region"]
    assert before["turn_engine"]["unverified_fields"] == []


@pytest.mark.parametrize(
    "goal,kind", [("먹을 만한 곳", "restaurant"), ("쉴 만한 곳", "cafe"), ("책 읽을 곳", "library")]
)
def test_verbal_goals_and_duplicated_area_particles_cannot_be_exact_venues(goal, kind):
    from we2day_api.ai_turn_engine import compile_turn

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content=f"성수동에서 {goal} 추천해 줘")]
    )
    plan = TurnPlan(
        act="request",
        operation="search",
        searches=[
            {"target": f"성수동에서 {goal}", "kind": kind, "mode": "exact_name", "area": "성수동"}
        ],
    )
    task = compile_turn(plan, body, BASE, None, TODAY).searches[0]
    assert task.target == goal and task.mode == "category" and task.category_retrieval


def test_unambiguous_verified_single_activity_needs_no_completion_inference(monkeypatch):
    context = {**BASE, "requirements": "", "budget": None}
    flow = EngineFlow(monkeypatch, context)

    async def forbidden(*args, **kwargs):
        pytest.fail("Verified deterministic fields must not be regenerated")

    monkeypatch.setattr(ai_planner, "complete", forbidden)
    result = asyncio.run(
        flow.turn(
            "정한 날짜에 성수동 카페 한 곳 코스",
            decision(
                act="request",
                operation="plan",
                searches=[{"target": "카페", "kind": "cafe", "area": "성수동"}],
            ),
        )
    )
    assert result.plan and result.plan.date == BASE["date"] and result.plan.budget is None
    assert len(result.plan.activities) == 1 and result.plan.activities[0].place.startswith(
        "성수 카페"
    )
    assert result.plan.activities[0].time is None and result.plan.activities[0].cost is None
    assert flow.stats[-1]["model_calls"] == 2 and flow.stats[-1]["direct_verified_plans"] == 1


def test_invalid_choice_route_cannot_create_a_course(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    invalid = native(("plan_turn", decision(act="request", operation="choice_plan")))
    with pytest.raises(HTTPException) as error:
        asyncio.run(flow.turn("코스 만들어줘", {}, responses=[invalid, invalid]))
    assert error.value.detail == "ai_selection_failed"
    assert flow.store.version == 0 and not flow.queries


@pytest.mark.parametrize("route", ["plan", "choice_plan"])
def test_choice_after_multiple_searches_uses_only_the_user_destination(monkeypatch, route):
    context = {
        **BASE,
        "requirements": "",
        "activities": ["서점", "식사"],
        "place_search": {
            "area": "성수동",
            "targets": [
                {"query": "서점", "kind": "bookstore"},
                {"query": "식사", "kind": "restaurant"},
            ],
        },
    }
    flow = EngineFlow(monkeypatch, context)
    chosen = {"title": "작은 책방", "address": "성수동 1", "destination": "작은 책방 (성수동 1)"}
    result = asyncio.run(
        flow.turn(
            "선택한 한 곳만 코스로 정해줘.",
            decision(act="request", operation=route),
            chosen_places=[chosen],
        )
    )
    assert not flow.queries and len(flow.models) == (1 if route == "choice_plan" else 2)
    assert flow.stats[-1]["direct_verified_plans"] == 1
    assert len(result.plan.activities) == 1
    stop = result.plan.activities[0]
    assert (stop.title, stop.place) == (chosen["title"], chosen["destination"])
    assert stop.time is None and stop.cost is None
    assert result.context.activities == [stop.title]
    for key in ("date", "budget", "transport"):
        assert getattr(result.plan, key) == BASE[key]


@pytest.mark.parametrize(
    "constraint",
    ["multiple", "previous", "append", "requirements", "new_activity", "window", "no_search"],
)
def test_chosen_destination_does_not_bypass_other_constraints(constraint):
    from types import SimpleNamespace

    from we2day_api.ai_tools import Candidate
    from we2day_api.ai_turn_engine import verified_single_plan

    chosen = Candidate(ref="p1", source="user", title="책방", destination="책방 (성수동)")
    session = SimpleNamespace(chosen_candidate=chosen)
    body = SimpleNamespace(selected_places=[], chosen_places=[chosen], brief=None)
    working = {**BASE, "requirements": "", "place_search": {"targets": [{"query": "서점"}]}}
    if constraint == "multiple":
        body.chosen_places.append(chosen.model_copy(update={"ref": "p2"}))
    if constraint == "no_search":
        working.pop("place_search")
    if constraint == "requirements":
        working["requirements"] = "조용한 곳"
    if constraint == "window":
        working["intake"] = {"data": {"start_time": "13:00"}}
    proposal = PlanContent.model_validate(PROPOSAL) if constraint == "previous" else None
    mode = "append" if constraint == "append" else "replace"
    changes = {"activities": ["산책"]} if constraint == "new_activity" else {}
    assert verified_single_plan(session, [], working, body, proposal, mode, changes) is None


def test_keyword_results_do_not_expand_into_other_activities_or_extra_inference(monkeypatch):
    from we2day_api.places import SearchResults

    flow = EngineFlow(monkeypatch, BASE)

    class IO:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            assert action[0] == "places"
            return SearchResults(
                items=[
                    {
                        "title": "수원 책방",
                        "category": "서점",
                        "roadAddress": "경기도 수원시 팔달구 1",
                    },
                    {
                        "title": "수원 카페",
                        "category": "카페",
                        "roadAddress": "경기도 수원시 팔달구 2",
                    },
                ]
            )

    monkeypatch.setattr(ai_planner, "ToolIO", IO)
    result = asyncio.run(
        flow.turn(
            "수원시 서점 후보만 찾아줘",
            decision(
                act="request", operation="search", searches=[{"target": "서점", "area": "수원시"}]
            ),
        )
    )
    assert [c.title for c in result.candidates] == ["수원 책방"]
    assert flow.stats[-1]["model_calls"] == 2
    assert result.context.region == BASE["region"]


def test_explicit_region_for_new_course_is_bound_as_a_planning_condition(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE)
    result = asyncio.run(
        flow.turn(
            "부산에서 카페 코스 만들어줘",
            decision(
                act="request",
                operation="plan",
                searches=[{"target": "카페", "kind": "cafe", "area": "부산"}],
            ),
        )
    )
    assert result.context.region == "부산"
    assert result.context.date == BASE["date"] and result.context.budget == BASE["budget"]


@pytest.mark.parametrize(
    "restriction", ["requirements", "window", "new_window", "related", "multiple", "previous"]
)
def test_direct_single_plan_never_bypasses_ambiguous_or_additional_requirements(restriction):
    from types import SimpleNamespace

    from we2day_api.ai_tools import Candidate
    from we2day_api.ai_turn_contract import SearchTask
    from we2day_api.ai_turn_engine import verified_single_plan

    candidate = Candidate(ref="p1", title="검증 후보", address="성수동", source="naver")
    candidates = [candidate]
    working = {**BASE, "requirements": ""}
    changes = {}
    proposal = None
    if restriction == "requirements":
        working["requirements"] = "추가 조건"
    elif restriction == "window":
        working["intake"] = {"data": {"start_time": "14:00"}}
    elif restriction == "new_window":
        changes["start_time"] = "15:00"
    elif restriction == "related":
        candidate.match = "related"
    elif restriction == "multiple":
        candidates.append(candidate.model_copy(update={"ref": "p2", "title": "다른 후보"}))
    else:
        proposal = PlanContent.model_validate(PROPOSAL)
    session = SimpleNamespace(visible_candidates=lambda: candidates)
    body = ai_planner.ChatInput(messages=[ai_planner.Message(role="user", content="코스 생성")])
    assert (
        verified_single_plan(
            session, [SearchTask(target="카페")], working, body, proposal, "replace", changes
        )
        is None
    )


def test_mixed_general_and_known_kinds_keep_each_verified_search_result(monkeypatch):
    from we2day_api.places import SearchResults

    flow = EngineFlow(monkeypatch, BASE)

    class IO:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            assert action[0] == "places"
            return SearchResults(
                items=[
                    {
                        "title": "수원 서점",
                        "category": "서점",
                        "roadAddress": "경기도 수원시 팔달구 1",
                    },
                    {
                        "title": "수원 카페",
                        "category": "카페",
                        "roadAddress": "경기도 수원시 팔달구 2",
                    },
                ]
            )

    monkeypatch.setattr(ai_planner, "ToolIO", IO)
    result = asyncio.run(
        flow.turn(
            "수원시 서점과 카페 후보만",
            decision(
                act="request",
                operation="search",
                searches=[
                    {"target": "서점", "kind": "any", "area": "수원시"},
                    {"target": "카페", "kind": "cafe", "area": "수원시"},
                ],
            ),
        )
    )
    assert {c.title for c in result.candidates} == {"수원 서점", "수원 카페"}
    assert result.plan is None and result.context.region == BASE["region"]


@pytest.mark.parametrize("reverse", [False, True])
def test_moves_are_simultaneous_against_final_positions(reverse):
    data = copy.deepcopy(PROPOSAL)
    data["activities"].extend([{"title": "전시"}, {"title": "식사"}])
    before = PlanContent.model_validate(data)
    patches = [
        {"operation": "move", "ref": "activity_4", "to_index": 0},
        {"operation": "move", "ref": "activity_3", "to_index": 1},
        {"operation": "update", "ref": "activity_1", "time": "15:30"},
    ]
    plan = TurnPlan.model_validate(
        decision(
            act="request", operation="edit", activity_edits=patches[::-1] if reverse else patches
        )
    )
    changed = edit_proposal(before, plan, {})
    assert [a.title for a in changed.activities] == ["식사", "전시", "산책", "차"]
    assert changed.activities[2].time == "15:30"
    assert before.activities[0].time == "14:00"


def test_ambiguous_move_destinations_are_rejected_before_execution():
    plan = TurnPlan.model_validate(
        decision(
            act="request",
            operation="edit",
            activity_edits=[
                {"ref": "activity_1", "operation": "move", "to_index": 0},
                {"ref": "activity_2", "operation": "move", "to_index": 0},
            ],
        )
    )
    body = ai_planner.ChatInput.model_validate(
        {"messages": [{"role": "user", "content": "둘을 앞으로 옮겨줘"}]}
    )
    with pytest.raises(ValueError, match="destination"):
        validate_effects(plan, body, BASE, PlanContent.model_validate(PROPOSAL), TODAY)


@pytest.mark.parametrize("tracking", [True, False])
def test_followup_edit_preserves_separate_goals_and_tracks_derived_titles(monkeypatch, tracking):
    initial = ["산책", "차"] if tracking else ["조용한 카페"]
    flow = EngineFlow(monkeypatch, {**BASE, "activities": initial}, PROPOSAL)
    for _ in range(6):
        asyncio.run(flow.turn("지금 조건이 뭐야?", decision(answer="status")))
    edited = asyncio.run(
        flow.turn(
            "첫 활동은 빼고 두 번째는 17시로 변경해줘",
            decision(
                act="request",
                operation="edit",
                activity_edits=[
                    {"ref": "activity_1", "operation": "delete"},
                    {"ref": "activity_2", "time": "17:00"},
                ],
            ),
        )
    )
    assert edited.context.activities == (["차"] if tracking else initial)
    assert edited.plan.activities[0].time == "17:00"
    assert edited.plan.activities[0].place == "성수 카페"
    assert edited.plan.preparation == ["우산"]
    assert edited.context.budget == BASE["budget"]
    followup = asyncio.run(flow.turn("지금 조건은?", decision(answer="status")))
    assert followup.context.activities == edited.context.activities
    assert followup.plan is None


@pytest.mark.parametrize("steps", [2, 4, 7, 10])
@pytest.mark.parametrize("tracking", [True, False])
def test_alternating_edits_survive_history_window(monkeypatch, steps, tracking):
    extra = [
        {"title": "전시", "place": "합성 전시장", "time": "17:00"},
        {"title": "저녁", "place": "합성 식당", "time": "18:00"},
    ]
    initial = {**PROPOSAL, "activities": PROPOSAL["activities"] + extra}
    names = [a["title"] for a in initial["activities"]]
    goals = names if tracking else ["야외 활동", "조용한 곳"]
    flow = EngineFlow(monkeypatch, {**BASE, "activities": goals}, initial)

    def turn(text, **kwargs):
        return asyncio.run(flow.turn(text, decision(**kwargs)))

    def edit(text, **kwargs):
        return turn(text, act="request", operation="edit", **kwargs)

    for i in range(steps):
        n = 2 + i
        phrase = f"전체 예산을 {n}만원으로 바꿔 줘"
        changed = edit(phrase, delta={"budget": n * 10000, "evidence": phrase})
        assert changed.context.budget == n * 10000
        assert changed.plan.budget == n * 10000
        status = turn("다시 정리해 줄래?", answer="status")
        assert status.context.budget == n * 10000 and status.plan is None
        clock = f"14:{10 + i}"
        changed = edit(
            f"첫 번째는 {clock}에 시작하자", activity_edits=[{"ref": "activity_1", "time": clock}]
        )
        assert changed.plan.activities[0].time == clock
        assert changed.plan.activities[1].time == "16:00"
        assert changed.context.region == BASE["region"]
        assert changed.context.requirements == BASE["requirements"]
        assert changed.context.activities == goals
        assert changed.plan.preparation == ["우산"]
        assert changed.plan.budget == n * 10000
        assert turn("그대로 두자", act="request", operation="cancel").plan is None
    changed = edit(
        "두 번째는 빼고 맨 마지막을 15분 늦춰",
        activity_edits=[
            {"ref": "activity_2", "operation": "delete"},
            {"ref": "activity_4", "operation": "shift", "offset_minutes": 15},
        ],
    )
    assert [a.time for a in changed.plan.activities] == [clock, "17:00", "18:15"]
    assert changed.context.activities == (["산책", "전시", "저녁"] if tracking else goals)
    status = turn("무슨 조건으로 잡았지?", answer="status")
    assert status.context.activities == changed.context.activities
    assert status.context.budget == n * 10000
    assert status.context.transport == BASE["transport"]
    changed = edit(
        "전시는 그대로 두고 저녁만 18시로 해 줘",
        activity_edits=[{"ref": "activity_3", "time": "18:00"}],
    )
    assert [a.time for a in changed.plan.activities] == [clock, "17:00", "18:00"]
    assert [a.place for a in changed.plan.activities] == ["서울숲", "합성 전시장", "합성 식당"]
    assert changed.plan.budget == n * 10000


def search_flow(monkeypatch, pages, *, requirements=BASE["requirements"]):
    from we2day_api.places import SearchResults

    flow = EngineFlow(
        monkeypatch,
        {
            **BASE,
            "requirements": requirements,
            "turn_engine": {"version": 1, "unverified_fields": []},
        },
    )

    class Search:
        def __init__(self, *args):
            pass

        async def perform(self, action):
            assert action[0] == "places"
            flow.queries.append(action[1])
            result = pages[action[1]]
            if isinstance(result, Exception):
                raise result
            return SearchResults(items=result)

    monkeypatch.setattr(ai_planner, "ToolIO", Search)
    return flow


def search_decision(*tasks):
    return decision(act="request", operation="search", pending="resolve", searches=list(tasks))


def test_station_search_verifies_reference_and_orders_by_distance(monkeypatch):
    def item(name, x, category="카페"):
        return dict(
            title=name, category=category, address="가상구 예시동", mapx=str(x), mapy="37.5"
        )

    pages = {
        "가상역 카페": [
            item("멀리", 127.011),
            item("가까이", 127.001),
            item("거리 초과", 127.05),
            item("다른 업종", 127.002, "서점"),
        ],
        "가상역": [item("가상역 1호선", 127, "교통>지하철"), item("가상역앞", 127.04, "카페")],
    }
    flow = search_flow(monkeypatch, pages)
    result = asyncio.run(
        flow.turn(
            "가상역 카페 찾아줘", search_decision(dict(target="카페", kind="cafe", area="가상역"))
        )
    )
    assert [(c.title, c.match) for c in result.candidates] == [
        ("가까이", "related"),
        ("멀리", "related"),
    ]
    assert not result.plan and "직선거리" in result.reply and "확인" in result.reply
    assert result.context.place_search["area"] == "가상역" and result.context.region == "성수동"
    assert flow.queries == list(pages)


def test_namesake_stations_cannot_establish_a_locality(monkeypatch):
    pages = {
        "가상역 카페": [dict(title="카페", category="카페", mapx="127", mapy="37.5")],
        "가상역": [
            dict(title="가상역", category="전철", mapx=x, mapy="37.5") for x in ("127", "128")
        ],
    }
    flow = search_flow(monkeypatch, pages)
    result = asyncio.run(
        flow.turn(
            "가상역 카페 찾아줘", search_decision(dict(target="카페", kind="cafe", area="가상역"))
        )
    )
    assert not result.candidates and not result.plan
    assert "직선거리" not in result.reply


def test_repeated_keyword_hits_are_options_only_and_respect_identity(monkeypatch):
    def item(title, address="서울 성수동 1"):
        return dict(title=title, category="음식점>한식", address=address)

    pages = {
        "성수동 콩국수": [item("재등장"), item("다른 지점"), item("한 번")],
        "성수동 콩국수 식당": [item("다른 지점", "서울 성수동 2"), item("재등장"), item("신규")],
    }
    flow = search_flow(monkeypatch, pages)
    result = asyncio.run(
        flow.turn(
            "성수동 콩국수 찾아줘",
            search_decision(dict(target="콩국수", kind="restaurant", area="성수동")),
        )
    )
    assert [(c.title, c.match) for c in result.candidates] == [("재등장", "related")]
    assert "확인 필요" in result.reply and not result.plan
    assert flow.queries == list(pages)


def test_empty_search_keeps_goal_for_one_area_correction(monkeypatch):
    from dialogue_evaluation import grade

    flow = search_flow(
        monkeypatch,
        {
            "성수동 서점": [],
            "성수동 책방": [],
            "연남동 서점": [dict(title="책방", category="서점", address="서울 연남동 2")],
        },
    )
    answer = asyncio.run(
        flow.turn(
            "성수동 서점 찾아줘",
            search_decision(dict(target="서점", kind="bookstore", area="성수동")),
        )
    )
    assert "서점" in answer.reply and "성수동" in answer.reply
    assert grade(
        {}, {"expect": {"candidates_or_clarification": True}}, answer.model_dump(), ["places"], None
    ) == ["search_without_candidates"]
    assert grade({}, {"expect": {"recovery": True}}, answer.model_dump(), ["places"], None) == []
    resumed = asyncio.run(
        flow.turn(
            "연남동",
            dict(
                act="slot_answer",
                operation="resume",
                delta=dict(region="연남동", evidence="연남동"),
            ),
        )
    )
    assert [c.title for c in resumed.candidates] == ["책방"]
    assert flow.queries == ["성수동 서점", "성수동 책방", "연남동 서점"]
    assert resumed.context.dialogue.pending is None


def test_partial_result_names_missing_goal_and_preserves_search_budget(monkeypatch):
    flow = search_flow(
        monkeypatch,
        {
            "성수동 서점": [],
            "성수동 책방": [],
            "성수동 공원": [],
            "성수동 카페": [dict(title="예시", category="카페", address="성수동")],
        },
    )
    result = asyncio.run(
        flow.turn(
            "성수동 서점 공원 카페 찾아줘",
            search_decision(*[dict(target=t, area="성수동") for t in ["서점", "공원", "카페"]]),
        )
    )
    assert len(flow.queries) == 4 and len(result.candidates) == 1
    assert "서점" in result.reply.splitlines()[0] and "공원" in result.reply.splitlines()[0]
    assert result.context.control["outcome"] == "partial"


def test_failed_provider_does_not_trigger_a_second_read(monkeypatch):
    flow = search_flow(monkeypatch, {"성수동 카페": HTTPException(503, "tool_unavailable")})
    with pytest.raises(HTTPException):
        asyncio.run(
            flow.turn("성수동 카페 찾아줘", search_decision(dict(target="카페", area="성수동")))
        )
    assert flow.queries == ["성수동 카페"]


def test_mixed_edit_receipt_and_followup_keep_other_fields(monkeypatch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    route = decision(act="request", operation="edit")
    first = asyncio.run(
        flow.turn("예산은 7만 원으로, 이동 수단은 도보로 해 줘. 장소와 시간은 그대로.", route)
    )
    assert "70,000원" in first.reply and "도보" in first.reply
    second = asyncio.run(flow.turn("그대로 두고 두 번째 활동 시간만 오후 6시로 옮겨 줘.", route))
    assert "16:00 → 18:00" in second.reply
    assert len(flow.models) == 2 and not flow.queries
    expected = PlanContent.model_validate(PROPOSAL)
    expected.budget, expected.transport = 70000, "도보"
    expected.activities[1].time = "18:00"
    assert second.plan == expected


@pytest.mark.parametrize(
    "text",
    [
        "예산은 5만원으로, 이동수단은 도보로 하지 마",
        "예산은 그대로 두고 예산은 5만원으로, 이동수단은 도보로 해줘",
        "예산은 7만원으로, 이동은 도보로 바꾸고 카페도 찾아줘",
        "시간은 그대로 두고 두 번째만 16:20으로 옮겨줘",
        "예산 5만원, 예산 7만원",
    ],
)
def test_conflicting_edits_require_full_validation(text):
    from we2day_api.ai_turn_routing import explicit_edit

    assert explicit_edit(text, PlanContent.model_validate(PROPOSAL)) is None


def test_preference_evidence_affects_order_without_verifying_conditions(monkeypatch):
    flow = search_flow(
        monkeypatch,
        {
            "성수동 카페": [
                dict(title=title, category="카페", address="성수동 1")
                for title in ["가상 카페", "테라스 카페", "예시 카페"]
            ]
        },
    )
    result = asyncio.run(
        flow.turn(
            "성수동에 테라스 있는 카페만 찾아줘",
            search_decision(dict(target="카페", kind="cafe", area="성수동", qualifier="테라스")),
        )
    )
    assert [c.title for c in result.candidates] == ["테라스 카페", "가상 카페", "예시 카페"]
    assert all(c.match == "related" for c in result.candidates)
    assert not result.plan and "확인" in result.reply


def test_exact_venue_is_not_replaced_by_category_or_station_search(monkeypatch):
    flow = search_flow(monkeypatch, {"가상책방": []})
    answer = asyncio.run(
        flow.turn(
            "성수동 가상책방 찾아줘",
            search_decision(
                dict(target="가상책방", kind="bookstore", area="성수동", mode="exact_name")
            ),
        )
    )
    assert not answer.candidates and not answer.plan
    assert flow.queries == ["가상책방"]


@pytest.mark.parametrize(
    "patch",
    [
        {"delta": {"clear": ["activities"], "evidence": "그거 빼줘"}},
        {"delta": {"clear": ["region", "budget"], "evidence": "그거 빼줘"}},
        {"activity_edits": [{"ref": "activity_1", "operation": "delete"}]},
        {"activity_edits": [{"ref": "activity_2", "clear": ["place"]}]},
        {"preparation": []},
    ],
)
def test_ambiguous_removal_cannot_be_authorized_by_the_edit_route(monkeypatch, patch):
    flow = EngineFlow(monkeypatch, BASE, PROPOSAL)
    answer = asyncio.run(
        flow.turn("그거 빼줘.", decision(act="request", operation="edit", **patch))
    )
    assert answer.plan is None and "어떤" in answer.reply
    assert not flow.queries
    assert all(getattr(answer.context, k) == v for k, v in BASE.items())


@pytest.mark.parametrize("category", [True, False])
def test_literal_request_survives_category_hint(monkeypatch, category):
    flow = search_flow(monkeypatch, {"성수동 채식 음식": [], "성수동 채식 식당": []})
    answer = asyncio.run(
        flow.turn(
            "성수동에서 채식 음식 먹을 식당 찾아줘",
            search_decision(
                dict(
                    target="채식 음식",
                    kind="restaurant",
                    area="성수동",
                    category_retrieval=category,
                )
            ),
        )
    )
    assert flow.queries == ["성수동 채식 음식", "성수동 채식 식당"]
    assert not answer.candidates and not answer.plan


@pytest.mark.parametrize("area", ["가상역 근처", "가상역주변", "가상역 부근에서", "가상역 인근"])
def test_station_modifiers_do_not_change_the_lookup_key(monkeypatch, area):
    flow = search_flow(
        monkeypatch,
        {
            "가상역 서점": [
                dict(title="책방", category="서점", address="가상동", mapx="127", mapy="37.5")
            ],
            "가상역": [dict(title="가상역", category="전철", mapx="127", mapy="37.5")],
        },
    )
    result = asyncio.run(
        flow.turn(
            f"{area} 서점 찾아줘", search_decision(dict(target="서점", kind="bookstore", area=area))
        )
    )
    assert flow.queries == ["가상역 서점", "가상역"]
    assert result.context.place_search["area"] == "가상역"
    assert len(result.candidates) == 1 and result.candidates[0].match == "related"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("예시동 카페 후보만 찾아줘.", ["예시동 카페"]),
        ("서울 예시구 서점과 카페 후보를 보여 주세요", ["서울 예시구 서점", "서울 예시구 카페"]),
        (
            "예시역 근처에서 채식 음식 먹을 식당 후보만 찾아줘",
            ["예시역 채식 음식", "예시역", "예시역 채식 식당"],
        ),
    ],
)
def test_complete_search_only_needs_model_route(monkeypatch, text, expected):
    def item(title, category):
        return dict(
            title=title, category=category, address="서울 예시구 예시동", mapx="127", mapy="37.5"
        )

    pages = {q: [item(q.split()[-1], q.split()[-1])] for q in expected}
    if "예시역" in expected:
        pages["예시역"] = [item("예시역", "전철")]
        pages[expected[0]] = pages[expected[-1]] = [item("가상 식당", "음식점")]
    flow = search_flow(monkeypatch, pages, requirements="")
    result = asyncio.run(
        flow.turn(text, search_decision(dict(target="카페", kind="cafe", area="예시동")))
    )
    assert flow.stats[-1]["model_calls"] == 1
    assert flow.queries == expected
    assert result.candidates and not result.plan
    if "예시역" in expected:
        assert "확인되지" in result.reply and "직선거리" in result.reply
        assert result.candidates[0].match == "related"


@pytest.mark.parametrize(
    "text",
    [
        "지금 있는 곳 근처 카페 후보만 찾아줘",
        "우리 카페 후보만 찾아줘",
        "혹시 서점 추천해줘",
        "두시 카페 찾아줘",
        "친구 집 근처 서점 후보만 찾아줘",
        "예시동 조용한 카페 후보만 찾아줘",
        "예시동 카페 말고 공원 후보만 찾아줘",
        "예시구 서점과 카페 후보만 찾아줘. 6시까지",
        "예시역에서 채식말고 음식 먹을 식당 후보만 찾아줘",
        "예시역 카페 후보만 찾아줘. 코스에도 넣어줘",
    ],
)
def test_partial_or_ambiguous_search_needs_full_arguments(text):
    from we2day_api.ai_turn_routing import explicit_place_search

    assert explicit_place_search(text) is None


@pytest.mark.parametrize(
    "term,denial",
    [
        ("테라스", "테라스 없음"),
        ("반려동물", "반려동물 이용 불가"),
        ("예약", "예약은 지원하지 않습니다"),
    ],
)
def test_explicit_denial_is_not_preference_evidence(monkeypatch, term, denial):
    pages = {
        "성수동 카페": [
            dict(title=title, address="서울 성수동", category="카페", description=desc)
            for title, desc in [
                ("부정", denial),
                ("미상", "정보 없음"),
                ("근거", term + " 가능. 주차 없음"),
            ]
        ]
    }
    flow = search_flow(monkeypatch, pages)
    result = asyncio.run(
        flow.turn(
            f"성수동에서 {term} 있는 카페 찾아줘",
            search_decision(dict(target="카페", kind="cafe", area="성수동", qualifier=term)),
        )
    )
    assert [c.title for c in result.candidates] == ["근거", "미상"]
    assert all(c.match == "related" for c in result.candidates)


def test_repeated_menu_denial_is_not_a_recommendation(monkeypatch):
    def row(description):
        return dict(
            title="가상식당", category="음식점", address="서울 성수동", description=description
        )

    flow = search_flow(
        monkeypatch,
        {
            "성수동 냉면": [row("냉면 판매 안 해요"), row("다른 메뉴") | {"title": "두번째"}],
            "성수동 냉면 식당": [row("식당"), row("냉면 없음") | {"title": "두번째"}],
        },
    )
    result = asyncio.run(
        flow.turn(
            "성수동 냉면 찾아줘",
            search_decision(dict(target="냉면", kind="restaurant", area="성수동")),
        )
    )
    assert not result.candidates and not result.plan


def test_independent_searches_overlap_but_keep_goal_order(monkeypatch):
    from we2day_api.places import SearchResults

    flow = EngineFlow(monkeypatch, BASE)

    class BarrierIO:
        def __init__(self, *args):
            self.started = asyncio.Event()

        async def perform(self, action):
            flow.queries.append(action[1])
            if action[1] == "성수동 서점":
                await asyncio.wait_for(self.started.wait(), timeout=1)
            else:
                self.started.set()
            name = action[1].split()[-1]
            return SearchResults(items=[dict(title=name, category=name, address="서울 성수동")])

    monkeypatch.setattr(ai_planner, "ToolIO", BarrierIO)
    result = asyncio.run(
        flow.turn(
            "성수동 서점과 카페 찾아줘",
            search_decision(
                dict(target="서점", kind="bookstore", area="성수동"),
                dict(target="카페", kind="cafe", area="성수동"),
            ),
        )
    )
    assert flow.queries == ["성수동 서점", "성수동 카페"]
    assert [c.title for c in result.candidates] == ["서점", "카페"]


def test_district_search_does_not_promote_a_different_district(monkeypatch):
    flow = search_flow(
        monkeypatch,
        {
            "서울 예시구 서점": [
                dict(title="같은 도시", category="서점", address="서울특별시 다른구 예시로 1"),
                dict(title="요청한 구", category="서점", address="서울특별시 예시구 예시로 2"),
            ]
        },
        requirements="",
    )
    result = asyncio.run(
        flow.turn(
            "서울 예시구 서점 추천해줘",
            search_decision(dict(target="서점", kind="bookstore", area="서울 예시구")),
        )
    )
    assert flow.stats[-1]["model_calls"] == 1
    assert [c.title for c in result.candidates] == ["요청한 구"]


def test_station_text_cannot_override_distance_or_preference(monkeypatch):
    def item(title, x, description):
        return dict(
            title=title,
            address="가상역",
            category="카페",
            mapx=x,
            mapy="37.5",
            description=description,
        )

    flow = search_flow(
        monkeypatch,
        {
            "가상역": [dict(title="가상역", category="철도역", mapx="127", mapy="37.5")],
            "가상역 카페": [
                item("거리 초과", "127.08", "테라스 있음"),
                item("부정", "127.001", "테라스 없음"),
                item("미확인", "127.002", "정보 없음"),
                item("근거", "127.003", "테라스 가능"),
            ],
        },
    )
    result = asyncio.run(
        flow.turn(
            "가상역 근처 테라스 있는 카페 찾아줘",
            search_decision(dict(target="카페", kind="cafe", area="가상역", qualifier="테라스")),
        )
    )
    assert [c.title for c in result.candidates] == ["근거", "미확인"]
    assert "직선거리 약" in result.reply and not result.plan


@pytest.mark.parametrize(
    "text,expected",
    [
        ("이번 주 토요일에 데이트 코스 같이 짜보자.", "2026-11-14"),
        ("다음 주 일요일 데이트하자", "2026-11-22"),
        ("내일 데이트 코스 짜 줘", "2026-11-11"),
        ("2026-12-02 데이트 일정 만들어주세요", "2026-12-02"),
        ("이번 주말에 데이트하자", None),
        ("내일 말고 모레 데이트하자", None),
        ("내일 성수동에서 같이 데이트하자", None),
        ("내일 2시에 데이트하자", None),
        ("오늘 채식 위주로 코스 추천해줘", None),
        ("내일이 무슨 날이야?", None),
        ("2026-02-30 데이트하자", None),
        ("이번 주 월요일에 데이트하자", None),
    ],
)
def test_date_only_plan_arguments(text, expected):
    from we2day_api.ai_turn_routing import simple_date_plan

    turn = simple_date_plan(text, TODAY)
    assert (turn.delta.values(TODAY)["date"] if turn else None) == expected


def test_date_followed_by_area_keeps_transport_without_extra_extraction(monkeypatch):
    flow = EngineFlow(monkeypatch, {"transport": "도보"})
    first = asyncio.run(
        flow.turn("2099-03-01 데이트 코스 짜줘", decision(act="request", operation="plan"))
    )
    assert first.context.date == "2099-03-01" and first.context.transport == "도보"
    assert not first.plan and first.context.turn_engine["pending"]["field"] == "region"
    assert not flow.queries and flow.stats[-1]["model_calls"] == 1


def test_guide_orders_geocoded_candidates_without_rewriting_the_requested_sequence():
    from test_ai_tools import session

    s = session()
    for num, lon in enumerate([127, 127.5, 127.04, 127.01]):
        c = s.add(f"가상{num}", "서울 예시동", "naver", coordinates=(lon, 37.5))
        s.fresh_refs.add(c.ref)
    s.searches = {
        json.dumps({"area": "서울", "query": name}): [{"ref": r} for r in refs]
        for name, refs in [("공원", ["p1"]), ("서점", ["p2", "p3"]), ("카페", ["p4"])]
    }
    candidates = list(s.candidates.values())
    guide = s.candidate_guide(candidates)
    assert guide.ordered == ["p1", "p3", "p4"]
    assert guide.route == ["p1", "p4", "p3"] and 3400 < guide.route_meters < 3700
    assert guide.meters["p1"] == 0 and guide.meters["p4"] < guide.meters["p3"]
    s.preference_refs.add("p2")
    assert s.candidate_guide(candidates).ordered == ["p1", "p2", "p4"]
    s.ambiguous_coordinates.add("p1")
    assert not s.candidate_guide(candidates).route
    assert not s.candidate_guide(candidates).origin


def test_transient_guide_and_ordinal_action_dont_store_candidates_or_repeat_io(monkeypatch):
    flow = search_flow(
        monkeypatch,
        {
            "성수동 서점": [
                dict(
                    title=f"가상 서점{i}",
                    category="서점",
                    address="서울 성수동",
                    mapx=str(x),
                    mapy="37.5",
                )
                for i, x in enumerate([127, 127.15, 127.02])
            ]
        },
        requirements="",
    )
    result = asyncio.run(
        flow.turn(
            "성수동 서점 후보만 찾아줘",
            search_decision(dict(target="서점", kind="bookstore", area="성수동")),
        )
    )
    assert result.candidate_guide.meters["p2"] > result.candidate_guide.meters["p3"]
    assert len(result.candidates) == 3
    assert "candidate_guide" not in json.dumps(flow.store.context)
    queries = flow.queries.copy()
    for text, kind, action in [
        ("가까운 순으로 보여줘", "candidate_distance", "distance"),
        ("두 번째 후보는 빼줘", "candidate_hide", "hide:p3"),
        ("1번과 2번은 빼줘", "candidate_hide", None),
        ("3번째는 빼지 마", "candidate_hide", None),
        ("0번은 빼줘", "candidate_hide", None),
        ("후보 동선 보여줘", "candidate_route", None),
    ]:
        view = dict(version=flow.store.version, refs=["p1", "p3", "p2"], can_sort=True)
        result = asyncio.run(
            flow.turn(text, decision(act="request", operation=kind), candidate_view=view)
        )
        assert result.display_action == action and not result.plan and not result.candidates
        assert flow.stats[-1]["model_calls"] == 1 and flow.queries == queries
        assert "가상 서점" not in json.dumps(flow.models[-1], ensure_ascii=False)
        assert result.context.region == BASE["region"]


@pytest.mark.parametrize(
    "version,refs", [(2, ["p1"]), (1, ["p1", "p1"]), (1, ["p0"]), (1, ["other"]), (1, [])]
)
def test_display_request_rejects_stale_or_invalid_refs(version, refs):
    with pytest.raises(ValidationError):
        ai_planner.ChatInput(
            messages=[{"role": "user", "content": "가까운 순"}],
            conversation_id=uuid4(),
            version=1,
            candidate_view={"version": version, "refs": refs},
        )


@pytest.mark.parametrize(
    "text,goals",
    [
        ("예시동에서 카페, 서점, 식당 후보만 찾아줘.", ["카페", "서점", "식당"]),
        ("서울 예시구 공원, 카페, 서점과 식당 추천해줘", ["공원", "카페", "서점", "식당"]),
        ("예시동에서 카페, 서점, 식당, 공원, 영화 추천해줘", []),
        ("예시동에서 카페, 서점, 식당 대신 공원 추천해줘", []),
        ("예시동에서 카페, 서점, 카페 추천해줘", []),
    ],
)
def test_multi_goal_direct_search_preserves_scope(text, goals):
    from we2day_api.ai_turn_routing import explicit_place_search

    plan = explicit_place_search(text)
    assert ([task.target for task in plan.searches] if plan else []) == goals


@pytest.mark.parametrize(
    "text, labels, day",
    [
        (
            "성수동에서 서점, 카페, 식당 순서로 데이트 코스를 짜줘.",
            ["서점", "카페", "식당"],
            BASE["date"],
        ),
        ("카페랑 서점 순으로 코스 만들어 주세요", ["카페", "서점"], BASE["date"]),
        (
            "내일 도서관 → 공원 → 영화 → 식당 순서대로 데이트 일정 짜줘",
            ["도서관", "공원", "영화", "식당"],
            "2026-11-07",
        ),
        ("성수동에서 식당과 공원 데이트 플랜 추천해줘", ["식당", "공원"], BASE["date"]),
        (None, ["카페", "서점"], BASE["date"]),
    ],
)
def test_listed_course_binds_actual_places_in_requested_order(monkeypatch, text, labels, day):
    pages = {
        f"성수동 {label}": [
            dict(
                title=f"예시 {label}{j}",
                category=label,
                address=f"서울 성수동 {i}-{j}",
                mapx=str(127 + x),
                mapy="37.5",
            )
            for j, x in enumerate([0.1 * (i + 1), 0.001 * i])
        ]
        for i, label in enumerate(labels)
    }
    flow = search_flow(monkeypatch, pages, requirements="")
    flow.store.context["activities"] = []
    options = {}
    if not text:
        flow.store.context = {}  # First form submission has no saved region.
        options["brief"] = {**BASE, "requirements": "", "activities": labels}
    result = asyncio.run(
        flow.turn(text or "코스 만들기", decision(act="request", operation="plan"), **options)
    )
    assert result.plan and result.candidate_guide
    assert result.plan.date == day and result.plan.transport == BASE["transport"]
    assert result.plan.budget == BASE["budget"] and result.context.activities == labels
    assert [a.title for a in result.plan.activities] == labels
    assert [a.place for a in result.plan.activities] == [
        next(c.destination for c in result.candidates if c.ref == ref and c.match == "direct")
        for ref in result.candidate_guide.ordered
    ]
    assert all(a.time is None and a.cost is None for a in result.plan.activities)
    assert flow.stats[-1]["model_calls"] == (1 if text else 0)
    assert flow.stats[-1]["direct_verified_plans"] == 1


@pytest.mark.parametrize(
    "text",
    [
        "내일 말고 모레 성수동에서 카페, 식당 코스 짜줘",
        "오늘 두 시에 카페와 서점 코스 짜줘",
        "성수동에서 조용한 카페, 주차 가능한 식당 순으로 코스 짜줘",
        "성수동에서 카페 말고 식당, 서점 코스 짜줘",
        "서울숲 근처에서 카페와 도서관 코스 짜줘",
        "성수동에서 식당과 카페 후보만 찾아줘",
        "영화, 카페, 서점, 도서관, 공원 순서로 코스 짜줘",
        "도서관, 카페, 도서관 순서로 코스 짜줘",
        "도서관, 카페, 커피 순서로 코스 짜줘",
        "내일 1인당 3만원 예산으로 서점과 카페 코스 짜줘",
        "카페랑 서점 순서로 코스 짜줘. 비 오면 실내로",
        "2026-02-30 서점, 공원 코스 짜줘",
        "집 근처 서점과 카페 코스 추천해줘",
        "오후두시 카페랑 식당 코스 짜줘",
    ],
)
def test_listed_course_requires_complete_coverage(text):
    from we2day_api.ai_turn_routing import listed_course

    context = {**BASE, "requirements": "", "activities": [], "turn_engine": {}}
    assert listed_course(text, context, TODAY) is None


@pytest.mark.parametrize(
    "context",
    [
        {"requirements": "실내 위주"},
        {"intake": {"data": {"end_time": "16:00"}}},
        {"activities": ["볼링"]},
        {"turn_engine": {"unverified_fields": ["region"]}},
        {"turn_engine": {"pending": {"field": "date", "resume": "plan"}}},
        {"place_search": {"targets": [{"query": "공원"}]}},
        {"date": None},
    ],
)
def test_listed_course_respects_other_conditions(context):
    from we2day_api.ai_turn_routing import Route, ready_route

    body = ai_planner.ChatInput(
        messages=[ai_planner.Message(role="user", content="카페, 식당 코스 짜줘")]
    )
    base = {**BASE, "requirements": "", "activities": [], "turn_engine": {}}
    assert ready_route(Route(kind="plan"), body, {**base, **context}, TODAY) is None


@pytest.mark.parametrize(
    "fault",
    [
        "not_listed",
        "stale",
        "related",
        "related_row",
        "wrong_kind",
        "wrong_group",
        "duplicate",
        "unavailable",
    ],
)
def test_listed_course_rejects_unverified_assignments(fault):
    from test_ai_tools import session

    from we2day_api.ai_turn_engine import verified_listed_plan
    from we2day_api.ai_turn_routing import listed_course

    context = {**BASE, "requirements": "", "activities": [], "turn_engine": {}}
    plan = listed_course("도서관, 카페 순서로 코스 짜줘", context, TODAY)
    s = session()
    s.operation = "plan"
    s.requested_activities = [t.target for t in plan.searches]
    s.activity_limit = 2
    for i, task in enumerate(plan.searches):
        candidate = s.add(
            f"가상 {task.target}", "서울 성수동", "naver", coordinates=(127 + i / 100, 37.5)
        )
        s.candidate_kinds[candidate.ref] = task.kind
        s.fresh_refs.add(candidate.ref)
        s.searches[json.dumps({"area": "성수동", "query": task.target})] = [candidate.evidence()]
    guide = s.candidate_guide(s.visible_candidates())
    assert verified_listed_plan(s, plan, guide, context)
    if fault == "not_listed":
        plan = TurnPlan.model_validate(plan.model_dump())
    elif fault == "stale":
        s.fresh_refs.remove("p1")
    elif fault == "related":
        s.candidates["p1"].match = "related"
    elif fault == "related_row":
        next(iter(s.searches.values()))[0]["match"] = "related"
    elif fault == "wrong_kind":
        s.candidate_kinds["p1"] = "cafe"
    elif fault == "wrong_group":
        s.searches = dict(reversed(list(s.searches.items())))
    elif fault == "duplicate":
        guide.ordered = ["p2", "p2"]
    else:
        guide = None
    assert verified_listed_plan(s, plan, guide, context) is None


def multi_flow(monkeypatch):
    labels = ["서점", "카페", "식당", "공원"]
    flow = search_flow(
        monkeypatch,
        {
            f"성수동 {label}": [
                dict(
                    title=f"예시 {label}",
                    category=label,
                    address=f"서울 성수동 {i}",
                    mapx=str(127 + i * 0.001),
                    mapy="37.5",
                )
            ]
            for i, label in enumerate(labels)
        },
        requirements="",
    )
    flow.store.context["activities"] = []
    return flow


@pytest.mark.parametrize(
    "text,start,end,transport,amount",
    [
        (
            "내일 성수동에서 오후 2시부터 오후 6시까지 예산 7만원 도보로",
            "14:00",
            "18:00",
            "도보",
            70000,
        ),
        (
            "예산은 35,000원 이내, 대중교통으로 내일 10:00~14:00 성수동에서",
            "10:00",
            "14:00",
            "대중교통",
            35000,
        ),
        ("내일 13시부터 16시까지 자동차로 4.5만원 예산으로", "13:00", "16:00", "자동차", 45000),
    ],
)
def test_compound_course_window_round_trip(monkeypatch, text, start, end, transport, amount):
    flow = multi_flow(monkeypatch)
    result = asyncio.run(
        flow.turn(
            text + " 서점, 카페, 식당 순서로 데이트 코스를 짜줘.",
            decision(act="request", operation="plan"),
        )
    )
    assert result.plan and flow.stats[-1]["model_calls"] == 1
    assert (
        result.plan.date == "2026-11-07"
        and result.plan.budget == amount
        and result.plan.transport == transport
    )
    assert [a.title for a in result.plan.activities] == ["서점", "카페", "식당"]
    times = [a.time for a in result.plan.activities]
    assert times[0] == start and times == sorted(set(times)) and times[-1] < end
    assert all(a.cost is None for a in result.plan.activities)
    assert "제안" in result.reply
    assert flow.queries == ["성수동 서점", "성수동 카페", "성수동 식당"]
    later = asyncio.run(flow.turn("정한 조건 알려줘", decision()))
    assert (later.context.intake.data.start_time, later.context.intake.data.end_time) == (
        start,
        end,
    )


def test_compound_preferences_require_confirmation(monkeypatch):
    flow = multi_flow(monkeypatch)
    result = asyncio.run(
        flow.turn(
            "내일 성수동에서 예산 7만원 도보로 공원은 제외하고 조용한 카페, 식당 순으로 코스 짜줘",
            decision(act="request", operation="plan"),
        )
    )
    assert result.plan is None and result.context.requirements == "조용한 카페"
    assert "park" in result.context.dialogue.excluded_kinds
    assert flow.queries == ["성수동 카페", "성수동 식당"]
    assert any(c.match == "related" and "카페" in c.title for c in result.candidates)
    assert flow.stats[-1]["model_calls"] == 1


@pytest.mark.parametrize(
    "prefix",
    [
        "오후 4시부터 오후 3시까지",
        "3시부터 6시까지",
        "18:00~18:15",
        "도보로 자동차로",
        "예산 5만원 예산 6만원",
        "카페는 제외하고",
        "성수동에서 잠실동에서",
        "예산 2만원씩",
        "내일 모레",
        "오후 2시 이후",
        "1인당 예산 3만원",
        "예산 1000000001원",
        "예산 무제한",
    ],
)
def test_ambiguous_compound_course_defers_to_extractor(prefix):
    from we2day_api.ai_turn_routing import listed_course

    context = {**BASE, "requirements": "", "activities": [], "turn_engine": {}}
    assert listed_course(prefix + " 서점과 카페 순으로 코스 짜줘", context, TODAY) is None


@pytest.mark.parametrize(
    "instruction",
    [
        "두 번째 활동만 성수동 서점으로 바꿔줘.",
        "2번만 서점으로 변경해줘",
        "카페를 다른 서점으로 교체해줘",
        "마지막 장소만 성수동 서점으로 바꿔줘",
    ],
)
def test_place_replacement_keeps_everything_else(monkeypatch, instruction):
    flow = multi_flow(monkeypatch)
    previous = copy.deepcopy(PROPOSAL)
    previous["activities"][1].update(
        title="카페", cost=5000, note="메모", map_url="https://naver.me/example"
    )
    flow.store.proposal = copy.deepcopy(previous)
    flow.store.context["activities"] = ["산책", "카페"]
    result = asyncio.run(flow.turn(instruction, decision(act="request", operation="edit")))
    assert flow.queries == ["성수동 서점"] and flow.stats[-1]["model_calls"] == 1
    previous["activities"][1].update(
        title="서점", place=result.candidates[0].destination, map_url=""
    )
    assert "예시 서점" in result.plan.activities[1].place
    assert result.plan == ai_planner.PlanContent.model_validate(previous)
    assert result.context.activities == ["산책", "서점"]


@pytest.mark.parametrize(
    "failure", ["empty", "different", "duplicate", "invalid_index", "excluded", "ambiguous"]
)
def test_failed_place_replacement_preserves_previous_plan(monkeypatch, failure):
    item = dict(title="예시 서점", category="서점", address="서울 성수동")
    if failure == "different":
        item.update(category="카페", title="예시 카페")
    flow = search_flow(
        monkeypatch, {"성수동 서점": [] if failure == "empty" else [item]}, requirements=""
    )
    old = copy.deepcopy(PROPOSAL)
    if failure == "duplicate":
        old["activities"][0]["place"] = "예시 서점 (서울 성수동)"
    if failure == "excluded":
        flow.store.context["dialogue"] = {"excluded_kinds": ["bookstore"]}
    if failure == "ambiguous":
        for a in old["activities"]:
            a["title"] = "카페"
    flow.store.proposal = copy.deepcopy(old)
    ref = {"invalid_index": "4번", "ambiguous": "카페"}.get(failure, "두 번째")
    result = asyncio.run(
        flow.turn(ref + "만 성수동 서점으로 바꿔줘", decision(act="request", operation="edit"))
    )
    assert result.plan is None and flow.store.proposal == old
    assert len(flow.queries) == (0 if failure in {"invalid_index", "ambiguous", "excluded"} else 1)


def test_compound_then_replace_a_place_preserves_draft_window_and_resume(monkeypatch):
    flow = multi_flow(monkeypatch)
    result = asyncio.run(
        flow.turn(
            "내일 성수동에서 13:00~18:00 예산 4만원 도보로 서점과 카페, 식당 순으로 코스 짜줘",
            decision(act="request", operation="plan"),
        )
    )
    plan = result.plan
    assert plan
    for label in ("공원", "카페", "공원"):
        changed = asyncio.run(
            flow.turn(f"두 번째 장소만 {label}로 바꿔줘", decision(act="request", operation="edit"))
        )
        assert changed.plan and changed.plan.activities[1].title == label
        assert [a.time for a in changed.plan.activities] == [a.time for a in plan.activities]
        assert changed.plan.activities[::2] == plan.activities[::2]
        assert changed.context.intake.data.activities == ["서점", label, "식당"]
        assert changed.context.intake.data.end_time == "18:00"
        assert changed.plan.budget == 40000 and changed.plan.transport == "도보"
    assert flow.queries == [
        "성수동 서점",
        "성수동 카페",
        "성수동 식당",
        "성수동 공원",
        "성수동 카페",
        "성수동 공원",
    ]


def test_clear_name_edit_and_requirement_ambiguity_do_not_replace_place():
    from we2day_api.ai_turn_routing import place_replacement

    proposal = ai_planner.PlanContent.model_validate(PROPOSAL)
    for text in [
        "두 번째 제목만 서점으로 바꿔줘",
        "두 번째는 서점으로 바꾸지 마",
        "두 번째는 서점이나 카페로 바꿔줘",
    ]:
        assert place_replacement(text, proposal, BASE) is None
    guarded = place_replacement(
        "두 번째만 성수동 서점으로 바꿔줘",
        proposal,
        {**BASE, "requirements": "입장 조건 확인 필요"},
    )
    assert guarded.operation == "answer" and not guarded.searches


@pytest.mark.parametrize(
    "text",
    [
        "성수동에서 서점이랑 카페 갔다가 식당 가고 싶어. "
        "내일 14:00~18:00, 예산은 7만원, 도보로 코스 짜줘",
        "코스 좀 짜줘. 내일 성수동에서 서점, 카페, 식당 순으로. 예산 "
        "7만원, 도보로, 오후 2시부터 오후 6시까지.",
        "서점→카페→식당 순으로 내일 코스 짜줘! 예산 7만원, 도보, 성수동, 14:00~18:00",
        "내일 예산 7만원 서점 들렀다가 카페 가고 식당 순서대로 "
        "14:00~18:00 이동은 도보로 성수동에서 데이트 일정 만들어줘.",
    ],
)
def test_plan_fields_around_activity_list_are_bound_once(monkeypatch, text):
    flow = multi_flow(monkeypatch)
    result = asyncio.run(flow.turn(text, decision(act="request", operation="plan")))
    assert flow.queries == ["성수동 서점", "성수동 카페", "성수동 식당"]
    assert result.context.activities == ["서점", "카페", "식당"]
    assert result.plan.budget == 70000 and result.plan.transport == "도보"
    assert result.context.intake.data.end_time == "18:00"
    assert [a.time for a in result.plan.activities] == ["14:00", "15:20", "16:40"]
    assert flow.stats[-1]["model_calls"] == 1


@pytest.mark.parametrize(
    "suffix",
    [
        "모레",
        "예산은 7만원, 예산은 6만원",
        "1인당 5만원",
        "카페는 제외하고",
        "도보로, 자동차로",
        "아니 말고",
        "식당과 공원",
        "코스 짜줘",
        "비 오면 바꿔줘",
        "카페 말고 공원",
        "그런데 못 가면",
        "부산역에서",
        "오후 3시 이후",
        "주차 가능한 곳만",
    ],
)
def test_plan_trailing_text_is_never_ignored(suffix):
    from we2day_api.ai_turn_routing import listed_course

    assert listed_course(f"내일 성수동에서 서점과 카페 코스 짜줘. {suffix}", {}, TODAY) is None


def test_preference_scoped_to_untouched_activity_survives(monkeypatch):
    flow = multi_flow(monkeypatch)
    flow.store.context.update(requirements="조용한 카페")
    old = copy.deepcopy(PROPOSAL)
    old["activities"][1]["title"] = "카페"
    flow.store.proposal = copy.deepcopy(old)
    result = asyncio.run(
        flow.turn("첫 번째만 서점으로 바꿔줘", decision(act="request", operation="edit"))
    )
    assert result.plan.activities[0].title == "서점"
    assert result.plan.activities[1] == ai_planner.PlanContent.model_validate(old).activities[1]
    assert result.context.requirements == "조용한 카페" and flow.queries == ["성수동 서점"]


@pytest.mark.parametrize(
    "fault", ["", "address", "destination", "title", "slot", "version", "condition", "multiple"]
)
def test_taste_candidate_choice_only_changes_verified_slot(monkeypatch, fault):
    flow = multi_flow(monkeypatch)
    flow.store.context.update(requirements="조용한 곳")
    old = copy.deepcopy(PROPOSAL)
    old["activities"][1].update(
        title="카페", cost=7000, note="예약", map_url="https://naver.me/example"
    )
    flow.store.proposal = copy.deepcopy(old)
    offer = asyncio.run(
        flow.turn(
            "기존 취향은 유지하고 두 번째만 다른 카페로 바꿔줘",
            decision(act="request", operation="edit"),
        )
    )
    assert not offer.plan and flow.store.proposal == old
    assert "조용한" in offer.reply and "선택" in offer.reply
    assert flow.queries == ["성수동 카페"] and offer.candidates[0].match == "related"
    chosen = offer.candidates[0].model_dump(include={"title", "address", "destination"})
    assert chosen["title"] not in str(flow.store.context)
    if fault in chosen:
        chosen[fault] += " 변경"
    elif fault == "slot":
        flow.store.proposal["activities"].reverse()
    elif fault == "condition":
        flow.store.context["requirements"] = "한적한 카페"
    elif fault == "version":
        flow.store.context["turn_engine"]["basis"] = 0
    result = asyncio.run(
        flow.turn(
            f"선택한 장소: {chosen['title']}. 정한 조건에 맞춰 코스에 반영해줘.",
            decision(act="request", operation="plan"),
            chosen_places=[chosen] * (2 if fault == "multiple" else 1),
        )
    )
    assert not result.context.turn_engine.get("replacement_offer")
    assert flow.stats[-1]["model_calls"] == 0 and flow.queries == ["성수동 카페"]
    if fault:
        assert not result.plan
    else:
        old["activities"][1].update(place=chosen["destination"], map_url="")
        assert result.plan == ai_planner.PlanContent.model_validate(old)
        assert result.context.requirements == "조용한 곳"


def test_prior_choice_cannot_authorize_replacement_of_another_slot(monkeypatch):
    flow = multi_flow(monkeypatch)
    flow.store.context.update(requirements="조용한 곳")
    flow.store.proposal = copy.deepcopy(PROPOSAL)
    chosen = []
    for slot, label in enumerate(["서점", "카페"]):
        before = copy.deepcopy(flow.store.proposal)
        result = asyncio.run(
            flow.turn(
                f"{slot + 1}번만 다른 {label}로 바꿔줘",
                decision(act="request", operation="edit"),
                chosen_places=chosen,
            )
        )
        assert result.plan is None and flow.store.proposal == before
        assert len(result.candidates) == 1 and result.candidates[0].match == "related"
        candidate = result.candidates[0]
        chosen.append(candidate.model_dump(include={"title", "address", "destination"}))
        result = asyncio.run(
            flow.turn(
                f"선택한 장소: {candidate.title}. 정한 조건에 맞춰 코스에 반영해줘.",
                decision(act="request", operation="plan"),
                chosen_places=chosen,
            )
        )
        before["activities"][slot].update(title=label, place=candidate.destination)
        assert result.plan == ai_planner.PlanContent.model_validate(before)
        assert result.context.requirements == "조용한 곳"
    assert flow.queries == ["성수동 서점", "성수동 카페"]
    assert [s["model_calls"] for s in flow.stats] == [1, 0, 1, 0]


def test_preference_confirmation_filters_duplicate_and_rejected_places(monkeypatch):
    rows = [
        dict(title=title, category="카페", address="서울 성수동")
        for title in ["성수 카페", "제외 카페", "다른 카페", "조용한 카페"]
    ]
    flow = search_flow(monkeypatch, {"성수동 카페": rows})
    flow.store.context["dialogue"] = {"rejected_places": ["제외 카페"]}
    flow.store.proposal = copy.deepcopy(PROPOSAL)
    result = asyncio.run(
        flow.turn("두 번째만 다른 카페로 바꿔줘", decision(act="request", operation="edit"))
    )
    assert [c.title for c in result.candidates] == ["조용한 카페", "다른 카페"]
    assert all(c.match == "related" for c in result.candidates)
    assert not result.plan and flow.store.proposal == PROPOSAL
