"""Small semantic router; argument extraction cannot change its chosen operation."""

import json
import re
import time
from decimal import Decimal
from typing import Literal

import httpx
from fastapi import HTTPException
from pydantic import Field

from we2day_api.ai_dialogue import clock_value, date_value
from we2day_api.ai_edits import targets
from we2day_api.ai_model import structured_parameters
from we2day_api.ai_place_policy import LABELS, WORDS, norm, relational_area
from we2day_api.ai_runtime import bounded_response
from we2day_api.ai_turn_contract import DateSpec, Strict, TurnPlan
from we2day_api.ai_wire import inference_usage, responses_inputs, responses_result
from we2day_api.prompt_bundle import PROMPT


class Route(Strict):
    kind: Literal[
        "date",
        "status",
        "help",
        "topic",
        "map",
        "write_limit",
        "chat",
        "read",
        "search",
        "plan",
        "choice_plan",
        "edit",
        "resume",
        "clarify",
        "cancel",
    ]
    continuation: bool = False
    value: str | None = Field(default=None, max_length=200)


async def classify(
    body, context, today, settings, client, budget, stats, deadline, proposal_exists=None
):
    pending = (context.get("turn_engine") or {}).get("pending") or (
        context.get("dialogue") or {}
    ).get("pending")
    state = {
        "today": today.isoformat(),
        "open_field": pending.get("field") if pending else None,
        "open_operation": pending.get("resume") if pending else None,
        "has_selected_places": bool(body.selected_places),
        "has_form": bool(body.brief),
        "has_plan_date": bool(context.get("date")),
        "has_region": bool(context.get("region")),
        "has_activity_goals": bool(context.get("activities")),
        "has_current_proposal": bool(body.proposal) if proposal_exists is None else proposal_exists,
        "has_recent_search": bool(context.get("place_search")),
    }
    latest = body.brief.message() if body.brief else body.messages[-1].content
    schema = Route.model_json_schema()
    # With no open slot the other two fields are server-owned constants.
    schema["required"] = ["kind", "continuation", "value"] if pending else ["kind"]
    single_choice = (
        len(body.chosen_places) == 1
        and not (pending or state["has_current_proposal"] or body.selected_places or body.brief)
        and bool(context.get("date") and (context.get("place_search") or {}).get("targets"))
        and not context.get("requirements")
        and not any(
            ((context.get("intake") or {}).get("data") or {}).get(key)
            for key in ("start_time", "end_time")
        )
    )
    if single_choice:
        state["has_one_chosen_candidate"] = True
    else:
        schema["properties"]["kind"]["enum"].remove("choice_plan")
    if not pending:
        # Resuming a nonexistent task is unavailable, not a second interpretation.
        del schema["properties"]["continuation"], schema["properties"]["value"]
        schema["properties"]["kind"]["enum"].remove("resume")
    request = {
        **structured_parameters(settings),
        "messages": [
            {
                "role": "system",
                "content": PROMPT.turn_route + (PROMPT.turn_resume if pending else ""),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {k: v for k, v in state.items() if v}, ensure_ascii=False, separators=(",", ":")
                ),
            },
            {"role": "user", "content": latest},
        ],
        "max_tokens": 1536,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "we2day_route",
                "strict": True,
                "schema": schema,
            },
        },
    }
    request = responses_inputs(request, constrained=False)
    for attempt in range(2):
        if attempt:
            if (
                stats.counts.get("selection_repair_attempts")
                or stats.counts.get("model_calls", 0) >= 3
                or deadline - time.monotonic() < 2
                or budget.remaining() < 30
            ):
                break
            stats.counts["selection_repair_attempts"] = 1
            stats.stage("selection_repair")
            request["input"][0]["content"] += (
                "\nThe prior generation did not produce a valid completed routing object. "
                "Return only the required fields for the SAME latest request/state. "
                "Do not answer the request, infer missing values or output analysis."
            )
        role = "selection_repair" if attempt else "selection"
        raw_input = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
        stats.counts["model_calls"] += 1
        stats.counts["request_bytes"] += len(raw_input)
        try:
            with stats.inference(role):
                status, raw = await bounded_response(
                    client,
                    "POST",
                    f"https://api.cloudflare.com/client/v4/accounts/{settings.cloudflare_account_id}/ai/v1/responses",
                    budget,
                    limit=12000,
                    seconds=min(25, max(1, deadline - time.monotonic())),
                    content=raw_input,
                    headers={
                        "Authorization": f"Bearer {settings.cloudflare_api_token}",
                        "Content-Type": "application/json",
                    },
                )
        except (httpx.HTTPError, TimeoutError) as error:
            raise HTTPException(503, "ai_unavailable") from error
        stats.counts["response_bytes"] += len(raw)
        if status == 429:
            raise HTTPException(429, "ai_provider_limited")
        if status != 200:
            raise HTTPException(503, "ai_unavailable")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Invalid provider envelope")
            if payload.get("success") is False:
                raise HTTPException(503, "ai_unavailable")
            result = payload.get("result", payload)
            if not isinstance(result, dict):
                raise ValueError("Invalid provider envelope")
            stats.usage(inference_usage(result), role=role)
            result = responses_result(result)
            choice = result["choices"][0]
            message = choice["message"]
            if choice.get("finish_reason") == "length" or message.get("tool_calls"):
                raise ValueError("Invalid route")
            route = Route.model_validate(json.loads(message["content"]))
            if not pending and (route.kind == "resume" or route.value is not None):
                raise ValueError("No open field to resolve")
            if route.kind == "choice_plan" and (
                not single_choice or route.continuation or route.value
            ):
                raise ValueError("A single chosen candidate is required")
            if route.continuation:
                if not pending or route.kind in {
                    "date",
                    "status",
                    "help",
                    "topic",
                    "map",
                    "write_limit",
                    "read",
                    "chat",
                    "cancel",
                }:
                    raise ValueError("Information cannot fulfill an open field")
                route = route.model_copy(update={"kind": "resume"})
            return route
        except (ValueError, KeyError, TypeError, IndexError) as error:
            stats.counts["selection_invalid"] = stats.counts.get("selection_invalid", 0) + 1
            if attempt:
                raise HTTPException(502, "ai_selection_failed") from error
    raise HTTPException(502, "ai_selection_failed")


def quoted_money(value):
    """Numeric units only, after the model chose a budget answer. No intent parsing."""
    compact = value.replace(",", "").replace(" ", "")
    if re.fullmatch(r"[0-9]+", compact):
        return int(compact)
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?[만천]?)+원?", compact):
        return None
    total = Decimal(0)
    previous = 10001
    for number, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)([만천]?)", compact.removesuffix("원")):
        scale = {"만": 10000, "천": 1000, "": 1}[unit]
        if scale >= previous:
            return None
        previous = scale
        total += Decimal(number) * scale
    return int(total) if total == int(total) else None


def region_goals(text, region):
    """Bind an entire list of positive category labels after a quoted region.

    Never split venue names or discard extra words, negation or preferences.
    Incomplete coverage defers to the full argument extractor.
    """
    if not region or len(region) > 100 or not text.startswith(region) or relational_area(region):
        return []
    remainder = text[len(region) :].strip()
    remainder = re.sub(r"^(?:근처|주변)?(?:에서|에)?\s*", "", remainder)
    remainder = re.sub(
        r"\s*(?:가고\s*싶어|가자|갈래|찾아\s*줘|추천해\s*줘|보여\s*줘|하고\s*싶어)(?:요)?[.!]*$",
        "",
        remainder,
    ).strip(" .!")
    words = {word: kind for kind, names in WORDS.items() for word in names}
    # Short meal nouns are whole tokens only, never substring matches in names.
    words.update(dict.fromkeys(("밥", "아침", "브런치"), "restaurant"))
    tokens = "|".join(map(re.escape, sorted(words, key=len, reverse=True)))
    item = re.compile(
        rf"({tokens})(?:을|를)?\s*(?:(먹고|보고|마시고|갔다가|하고|그리고|이랑|랑|와|과|,|→)\s*|$)"
    )
    labels = []
    while remainder and len(labels) < 4:
        match = item.match(remainder)
        if not match or (match[2] and match.end() == len(remainder)):
            return []
        labels.append(match[1])
        remainder = remainder[match.end() :]
    if remainder or len(labels) < 2 or len(set(labels)) != len(labels):
        return []
    return [{"target": label, "kind": words[label], "area": region} for label in labels]


PUBLIC_AREA = (
    r"(?P<area>(?:(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)"
    r"(?:특별시|광역시|시|도)?\s+)?[가-힣]{1,8}(?:시|군|구|동|읍|면|역|(?<=[가-힣]{2})리))"
)


def ambiguous_area(area):
    # An administrative suffix alone is not sufficient for a time or relative reference.
    return (
        relational_area(area)
        or area.endswith(("지역", "친구"))
        or bool(
            re.fullmatch(
                r"(?:(?:오전|오후)?(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|열한|열두)시|잠시|혹시|다시|동시|만[약일]이면)",
                area,
            )
        )
    )


def explicit_place_search(text):
    """Bind only complete, standalone candidate requests after model routing."""
    if len(text) > 150:
        return None
    match = re.fullmatch(
        PUBLIC_AREA + r"(?:\s*(?:근처|주변|인근|부근))?(?:에서|에)?\s+"
        r"(?P<goal>[가-힣 ,]{1,50}?)(?:\s+후보(?:만|를)?)?\s+"
        r"(?:찾아(?:봐)?|추천해|보여)\s*(?:줘요?|주세요)[.!]*",
        text.strip(),
    )
    if not match or ambiguous_area(match["area"]):
        return None
    area, goal = match["area"], match["goal"].strip()
    labels = {word: kind for kind, names in WORDS.items() for word in names}
    if goal in labels:
        tasks = [{"target": goal, "kind": labels[goal], "area": area}]
    elif menu := re.fullmatch(r"([가-힣]{2,10} 음식) (?:먹을|파는) (?:식당|음식점)", goal):
        # Keep the literal food constraint for both retrieval and evidence checks.
        if re.search(r"말고|빼고|제외|아닌|없는|금지|보다|대신|다른|근처|주변", menu[1]):
            return None
        tasks = [{"target": menu[1], "qualifier": menu[1], "kind": "restaurant", "area": area}]
    else:
        if not re.fullmatch(r"[가-힣]+(?:과|와|이랑|랑|,)\s*[가-힣]+", goal):
            return None
        tasks = region_goals(f"{area} {goal}", area)
        if len(tasks) != 2:
            return None
    return TurnPlan.model_validate(
        {"act": "request", "operation": "search", "pending": "resolve", "searches": tasks}
    )


def category_contrast(text):
    """Bind a complete area + excluded category + requested category after search routing."""
    match = re.fullmatch(
        PUBLIC_AREA + r"(?:\s*쪽)?에서\s+"
        r"(?P<skip>[가-힣]{1,12}?)(?:은|는|을|를)?\s*(?:말고|빼고|제외하고)\s+"
        r"(?P<want>[가-힣]{1,12}?)(?:만|을|를)?\s*(?:찾아(?:봐)?|추천해|보여)\s*(?:줘요?|주세요)[.!]*",
        text.strip(),
    )
    if not match or len(text) > 200 or ambiguous_area(match["area"]):
        return None
    area, skip, want = match["area"], match["skip"], match["want"]
    # Only entire category labels qualify. Unknown names, conflicting synonyms and
    # additional constraints must go through normal extraction.
    labels = {word: kind for kind, names in WORDS.items() for word in names}
    if skip not in LABELS.values() or want not in labels or labels[skip] == labels[want]:
        return None
    return TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "search",
            "pending": "resolve",
            "delta": {"region": area, "activities": [want], "evidence": text},
            "preferences": {"exclude_kinds": [labels[skip]], "evidence": text},
            "searches": [{"target": want, "kind": labels[want], "area": area}],
        }
    )


def explicit_edit(text, proposal):
    """Bind complete, affirmative assignments after the model has chosen edit."""
    if len(text) > 300 or "?" in text:
        return None
    # Preserve instructions may surround assignments. Never remove an ordinal,
    # a correction or a negation to make an otherwise ambiguous command fit.
    core = re.sub(
        r"^(?:(?:장소|시간|이동수단|예산)(?:이랑|와|과|랑)?\s*){0,2}(?:은|는)?\s*"
        r"그대로\s*(?:두고|유지하고)\s*,?\s*",
        "",
        text.strip(),
    )
    preserved = text.strip()[: len(text.strip()) - len(core)]
    if "시간" not in preserved and (clock := activity_clock_edit(core, proposal)):
        return clock
    core, keep_time = re.subn(r"[.!]\s*장소(?:랑|와)\s*시간은\s*그대로[.! ]*$", "", core)
    parts = re.split(r"[,，](?!\d)|\s+그리고\s+|(?<=으로)\s+(?=이동|예산)", core)
    if not 2 <= len(parts) <= 4:
        return None
    delta, edits = {}, []
    for clause in parts:
        part = re.sub(
            r"\s*(?:해|바꿔|변경해|설정해|수정해)\s*(?:줘요?|주세요)[.! ]*$", "", clause.strip()
        )
        money = re.fullmatch(
            r"예산(?:은|을|만)?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\s*만)?\s*원)(?:으?로)?", part
        )
        mode = re.fullmatch(
            r"이동(?:\s*수단)?(?:은|을|만)?\s*(자동차|도보|대중교통)(?:으?로)?", part
        )
        if money and "budget" not in delta:
            value = quoted_money(money[1])
            if value is None or value > 1_000_000_000:
                return None
            delta["budget"] = value
        elif mode and "transport" not in delta:
            delta["transport"] = mode[1]
        elif patch := activity_clock_edit(clause.strip(), proposal):
            edits.extend(patch.activity_edits)
        else:
            return None
    if (
        not delta
        or ("예산" in preserved and "budget" in delta)
        or ("이동" in preserved and "transport" in delta)
        or (edits and ("시간" in preserved or keep_time))
    ):
        return None
    return TurnPlan(
        act="request",
        operation="edit",
        pending="resolve",
        delta={"evidence": text, **delta},
        activity_edits=edits,
    )


def activity_clock_edit(text, proposal):
    """Bind fully specified ordinal/time pairs only after the model selects edit."""
    if not proposal:
        return None
    # The whole utterance must describe time assignments. Additional constraints,
    # questions and negation still require the full, validated argument path.
    clauses, matched = re.subn(
        r"(?:으?로)?\s*(?:바꿔|변경해|설정해|수정해|옮겨|해)\s*(?:줘요?|주세요)[.!, ]*"
        r"(?:(?:다른|나머지)\s*(?:조건|내용|일정)은?\s*그대로[.! ]*)?$",
        "",
        text.strip(),
    )
    if not matched:
        return None
    parts = re.split(r"[,，]|\s+그리고\s+", clauses)
    if len(parts) > len(proposal.activities):
        return None
    edits = {}
    for part in parts:
        match = re.fullmatch(
            r"(?P<ordinal>(?:첫|두|세|네|\d{1,2})\s*(?:번째|번)|첫째|둘째|셋째|넷째|마지막"
            r"|첫(?=\s*(?:활동|일정|장소)))"
            r"\s*(?:활동|일정|장소)?\s*(?:(?:시작\s*)?(?:시간|시각)(?:만|을|은)?|은|는|만|을|를)\s*"
            r"(?P<clock>\d{1,2}:\d{2}|(?:오전|오후)?\s*\d{1,2}시(?:\s*\d{1,2}분)?)",
            part.strip(),
        )
        if not match:
            return None
        ordinal = match["ordinal"]
        indices, invalid = targets("첫째" if ordinal == "첫" else ordinal, len(proposal.activities))
        clock, question = clock_value(match["clock"])
        if invalid or len(indices) != 1 or not clock or question or indices[0] in edits:
            return None
        edits[indices[0]] = clock
    return TurnPlan.model_validate(
        {
            "act": "request",
            "operation": "edit",
            "pending": "resolve",
            "activity_edits": [
                {"ref": f"activity_{index + 1}", "time": time} for index, time in edits.items()
            ],
        }
    )


def ready_route(route, body, context, today, proposal=None):
    latest = body.brief.message() if body.brief else body.messages[-1].content
    if route.kind == "choice_plan":
        return TurnPlan(act="request", operation="plan", pending="resolve")
    if route.kind in {"status", "help", "topic", "map", "write_limit"}:
        return TurnPlan(act="information", operation="answer", answer=route.kind)
    if route.kind == "cancel":
        return TurnPlan(act="request", operation="cancel", pending="resolve")
    if route.kind == "edit" and not (body.selected_places or body.chosen_places or body.brief):
        if not (
            (context.get("turn_engine") or {}).get("pending")
            or (context.get("dialogue") or {}).get("pending")
        ):
            return explicit_edit(latest, proposal)
        return activity_clock_edit(latest, proposal)
    if route.kind == "search" and not (
        body.selected_places or body.chosen_places or body.brief or route.continuation
    ):
        if contrast := category_contrast(latest):
            return contrast
        if not (
            proposal
            or context.get("requirements")
            or context.get("place_search")
            or (context.get("turn_engine") or {}).get("pending")
            or (context.get("dialogue") or {}).get("pending")
        ):
            return explicit_place_search(latest)
        return None
    if route.kind == "date":
        parsed, question = date_value(latest, today)
        if parsed and not question:
            return TurnPlan(
                act="information",
                operation="answer",
                answer="date",
                query_date=DateSpec(mode="absolute", value=parsed, source=latest),
            )
    pending = (context.get("turn_engine") or {}).get("pending") or (
        context.get("dialogue") or {}
    ).get("pending")
    if route.kind != "resume" or not pending:
        return None
    field = pending["field"]
    value = route.value
    if (
        field == "region"
        and route.continuation
        and len(latest) <= 500
        and pending.get("resume") in {"plan", "search"}
        and not (pending.get("searches") or body.selected_places or body.chosen_places or proposal)
        and not context.get("activities")
        and (goals := region_goals(latest, value))
    ):
        return TurnPlan.model_validate(
            {
                "act": "slot_answer",
                "operation": "resume",
                "delta": {
                    "region": value,
                    "activities": [goal["target"] for goal in goals],
                    "evidence": latest,
                },
                "searches": goals,
            }
        )
    # The router quotes only the open slot. A longer message can add activities
    # or change other conditions. Let the resume schema extract the entire turn.
    if not value or not norm(value) or value != latest.strip():
        return None
    values = {}
    if field == "region" and len(value) <= 100 and not relational_area(value):
        values["region"] = value
    elif field == "budget":
        amount = quoted_money(value)
        if amount is None or amount > 1_000_000_000:
            return None
        values["budget"] = amount
    elif field == "date":
        parsed, question = date_value(value, today)
        if not parsed or question:
            return None
        values["date"] = {"mode": "absolute", "value": parsed, "source": value}
    elif field == "transport" and value in {"자동차", "대중교통", "도보"}:
        values["transport"] = value
    else:
        return None
    return TurnPlan.model_validate(
        {"act": "slot_answer", "operation": "resume", "delta": {"evidence": latest, **values}}
    )
