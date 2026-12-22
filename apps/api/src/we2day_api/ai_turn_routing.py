"""Small semantic router; argument extraction cannot change its chosen operation."""

import json
import re
import time
from decimal import Decimal
from functools import lru_cache
from typing import Literal

import httpx
from fastapi import HTTPException
from pydantic import Field

from we2day_api.ai_dialogue import clock_value, date_value
from we2day_api.ai_edits import targets
from we2day_api.ai_model import structured_parameters
from we2day_api.ai_place_policy import LABELS, WORDS, kinds, norm, relational_area
from we2day_api.ai_runtime import bounded_response
from we2day_api.ai_turn_contract import (
    DateSpec,
    Delta,
    Preferences,
    Strict,
    TurnPlan,
    uncertain_fields,
)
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
        "candidate_distance",
        "candidate_hide",
        "candidate_route",
        "edit",
        "resume",
        "clarify",
        "cancel",
    ]
    continuation: bool = False
    value: str | None = Field(default=None, max_length=200)


@lru_cache(maxsize=8)
def route_schema(pending: bool, allow_view: bool, single_choice: bool) -> dict:
    """Cache only the fixed contract for each capability set, never user state."""
    schema = Route.model_json_schema()
    actions = schema["properties"]["kind"]["enum"]
    if not allow_view:
        for action in ("candidate_distance", "candidate_hide", "candidate_route"):
            actions.remove(action)
    if not single_choice:
        actions.remove("choice_plan")
    if pending:
        schema["required"] = ["kind", "continuation", "value"]
    else:
        del schema["properties"]["continuation"], schema["properties"]["value"]
        actions.remove("resume")
    return schema


async def classify(
    body, context, today, settings, client, budget, stats, deadline, proposal_exists=None
):
    pending = (context.get("turn_engine") or {}).get("pending") or (
        context.get("dialogue") or {}
    ).get("pending")
    state = {
        "today": today.isoformat() if pending else None,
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
    view = getattr(body, "candidate_view", None)
    allow_view = bool(
        view
        and context.get("place_search")
        and not (body.brief or body.chosen_places or body.selected_places or pending)
    )
    if allow_view:
        state["visible_candidates"] = len(view.refs)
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
    schema = route_schema(bool(pending), allow_view, single_choice)
    request = {
        **structured_parameters(settings),
        "messages": [
            {
                "role": "system",
                "content": PROMPT.turn_route
                + (PROMPT.turn_resume if pending else "")
                + (PROMPT.turn_candidates if allow_view else ""),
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
    if not pending:
        # A single enum benefits from stable sampling. Keep the normal profile
        # for slot values and for the second (format recovery) attempt.
        request["temperature"] = 0.1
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
            request["temperature"] = structured_parameters(settings)["temperature"]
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
            if route.kind.startswith("candidate_") and not allow_view:
                raise ValueError("No current candidate list")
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
    return category_goals(remainder, region)


CATEGORY_KINDS = {word: kind for kind, names in WORDS.items() for word in names}
CATEGORY_KINDS.update(dict.fromkeys(("밥", "아침", "브런치"), "restaurant"))
TASTE = r"조용한|한적한|넓은|아늑한|분위기 좋은"
CATEGORY_TOKEN = "|".join(map(re.escape, sorted(CATEGORY_KINDS, key=len, reverse=True)))


CONNECTOR = r"먹고|보고|마시고|갔다가|들렀다가|가고|하고|그리고|이랑|랑|와|과|,|，|→"


def category_goals(remainder, region, *, qualified=False):
    """Consume the whole list, in order, using the existing search vocabulary."""
    item = re.compile(rf"({CATEGORY_TOKEN})(?:을|를)?\s*(?:({CONNECTOR})\s*|$)")
    goals = []
    while remainder and len(goals) < 4:
        preference = qualified and re.match(rf"({TASTE})\s+", remainder)
        if preference:
            remainder = remainder[preference.end() :]
        match = item.match(remainder)
        if not match or (match[2] and match.end() == len(remainder)):
            return []
        goal = {"target": match[1], "kind": CATEGORY_KINDS[match[1]], "area": region}
        if preference:
            goal["qualifier"] = preference[1]
        goals.append(goal)
        remainder = remainder[match.end() :]
    if remainder or len(goals) < 2 or len({g["target"] for g in goals}) != len(goals):
        return []
    return goals


PUBLIC_AREA = (
    r"(?P<area>(?:(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)"
    r"(?:특별시|광역시|시|도)?\s+)?[가-힣]{1,8}(?:시|군|구|동|읍|면|역|(?<=[가-힣]{2})리))"
)


def ambiguous_area(area):
    # An administrative suffix alone is not sufficient for a time or relative reference.
    return (
        relational_area(area)
        or area.endswith(("지역", "친구", "하면", "라면", "오면"))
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
        if not re.fullmatch(r"[가-힣]+(?:(?:과|와|이랑|랑|,)\s*[가-힣]+){1,3}", goal):
            return None
        tasks = region_goals(f"{area} {goal}", area)
        if not 2 <= len(tasks) <= 4:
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


class PlaceReplacement(TurnPlan):
    """Only the server may bind a verified search to one existing draft slot."""

    taste: str = ""


def replacement_taste(requirements, kind, activity):
    """Only other clearly scoped activities may be ignored for this one slot."""
    if not requirements:
        return ""
    applicable = []
    for phrase in requirements.split(","):
        match = re.fullmatch(rf"({TASTE})(?:\s+(곳|장소|{CATEGORY_TOKEN}))?", phrase.strip())
        if not match:
            return None
        scope = CATEGORY_KINDS.get(match[2])
        if not scope or scope == kind or scope in kinds(activity.title):
            applicable.append(match[1])
    if len(set(applicable)) > 1:
        return None
    return applicable[0] if applicable else ""


def place_replacement(text, proposal, context):
    if not proposal or len(text) > 200:
        return None
    change = re.fullmatch(
        rf"(?:(?:나머지|다른 일정|(?:기존\s*)?(?:취향|조건))(?:는|은)?\s*"
        r"(?:그대로\s*)?(?:두고|유지하고)[, ]+)?"
        rf"(?:(?P<index>(?:첫|두|세|네|\d{{1,2}})\s*(?:번째|번)|첫째|둘째|셋째|넷째|마지막)"
        rf"\s*(?:활동|일정|장소|(?P<label>{CATEGORY_TOKEN}))?|(?P<named>{CATEGORY_TOKEN}))"
        rf"\s*(?:만|은|는|을|를)\s*(?:{PUBLIC_AREA}(?:의|에 있는)?\s+)?"
        rf"(?:다른\s+)?(?P<new>{CATEGORY_TOKEN})(?:으?로)\s*"
        r"(?:바꿔|변경해|교체해|수정해)\s*(?:줘요?|주세요|줄래요?)[.!]*",
        text.strip(),
    )
    if not change:
        return None

    def clarify(reply):
        return TurnPlan(act="information", operation="answer", reply=reply)

    items = proposal.activities

    def matches(label, title):
        return norm(label) == norm(title) or (
            label == LABELS[CATEGORY_KINDS[label]] and kinds(title) == [CATEGORY_KINDS[label]]
        )

    if change["index"]:
        indices, invalid = targets(change["index"], len(items))
    else:
        indices = [i for i, a in enumerate(items) if matches(change["named"], a.title)]
        invalid = False
    if (
        invalid
        or len(indices) != 1
        or (change["label"] and not matches(change["label"], items[indices[0]].title))
    ):
        return clarify("교체할 활동 번호와 새로 찾을 장소 종류를 알려주세요.")
    area = change["area"] or context.get("region", "")
    if (
        (not change["area"] and "region" in uncertain_fields(context))
        or not re.fullmatch(PUBLIC_AREA, area)
        or ambiguous_area(area)
    ):
        return clarify(
            "기존 코스는 유지했어요. 바꿀 활동 번호와 지역, 장소 종류를 함께 알려주세요."
        )
    label = change["new"]
    kind = CATEGORY_KINDS[label]
    # A scoped replacement must not silently drop existing venue requirements.
    taste = replacement_taste(context.get("requirements"), kind, items[indices[0]])
    if taste is None or "requirements" in uncertain_fields(context):
        return clarify("기존 요청 조건까지 확인해야 해요. 원하는 장소와 조건을 함께 알려주세요.")
    if kind in (context.get("dialogue") or {}).get("excluded_kinds", []):
        return clarify(f"제외한 활동에 {label}이 있어요. 기존 코스는 유지했어요.")
    return PlaceReplacement(
        act="request",
        operation="edit",
        target_ref=f"activity_{indices[0] + 1}",
        taste=taste,
        searches=[{"area": area, "target": label, "kind": kind}],
        pending="resolve",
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


SINGLE_DATE = (
    r"(?P<date>오늘|내일|모레|(?:이번|다음)\s*주\s*[월화수목금토일]요일|"
    r"20\d{2}-\d{2}-\d{2}|20\d{2}년\s*\d{1,2}월\s*\d{1,2}일)"
)


CLOCK_ARG = r"(?:\d{1,2}:\d{2}|(?:오전|오후)?\s*\d{1,2}시(?:\s*\d{1,2}분)?)"
AMOUNT_ARG = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:만(?:\d+천)?|천)?\s*원"
BOUNDARY = r"(?:\s*[,，.!]\s*|\s+|$)"
COURSE_COMMAND = re.compile(
    r"(?:데이트\s*)?(?:코스|일정|플랜)(?:을|를)?\s*(?:좀\s*)?"
    r"(?:짜|만들어|추천해|계획해)\s*(?:줘요?|주세요|보자|줄래요?)[.!]*" + BOUNDARY
)
GOAL = rf"(?:(?:{TASTE})\s+)?(?:{CATEGORY_TOKEN})(?:을|를)?"
COURSE_LIST = re.compile(
    rf"(?P<goals>{GOAL}(?:\s*(?:{CONNECTOR})\s*{GOAL}){{1,3}})"
    r"(?:\s*(?:순서로|순으로|순서대로|으로|로|가고\s*싶어(?:요)?|갈래(?:요)?))?" + BOUNDARY
)
COURSE_FIELDS = re.compile(
    rf"(?:{SINGLE_DATE}(?:에|에는)?"
    rf"|(?P<start>{CLOCK_ARG})\s*(?:부터|~|–|-)\s*(?P<end>{CLOCK_ARG})(?:까지)?"
    rf"|(?:이동(?:수단)?(?:은|는)?\s*)?(?P<transport>도보|대중교통|자동차)(?:으?로)?"
    rf"|(?:총\s*)?(?:예산(?:은|이)?\s*)?(?P<budget>{AMOUNT_ARG})(?:\s*(?:이내|이하|예산))?(?:으?로)?"
    rf"|{PUBLIC_AREA}(?:에서|에)?"
    rf"|(?P<skip>{'|'.join(map(re.escape, LABELS.values()))})(?:은|는|을|를)?\s*(?:빼고|제외하고))"
    + BOUNDARY
)


def course_fields(text, today):
    """Consume one command, one ordered list and unique fields in any clause order."""
    seen, values, excluded = set(), {}, []
    goals = None
    command = False
    while text:
        if not command and (request := COURSE_COMMAND.match(text)):
            command = True
            text = text[request.end() :]
            continue
        if not goals and (sequence := COURSE_LIST.match(text)):
            goals = sequence["goals"]
            text = text[sequence.end() :]
            continue
        field = COURSE_FIELDS.match(text)
        if not field:
            return None
        text = text[field.end() :]
        key = "start" if field["start"] else field.lastgroup
        if key in seen and key != "skip":
            return None
        seen.add(key)
        value = field[key]
        if key == "skip":
            excluded.append(CATEGORY_KINDS[value])
        elif key == "area":
            values["region"] = value
        elif key == "date":
            parsed, question = date_value(value, today)
            if question or not parsed or parsed < today.isoformat():
                return None
            values["date"] = DateSpec(mode="absolute", value=parsed, source=value)
        elif key == "budget":
            amount = quoted_money(value)
            if amount is None or amount > 1_000_000_000:
                return None
            values["budget"] = amount
        elif key == "start":
            start, first_question = clock_value(value)
            end, last_question = clock_value(field["end"])
            if first_question or last_question or not start or not end or end <= start:
                return None
            values.update(start_time=start, end_time=end)
        else:
            values["transport"] = value
    if len(excluded) > 8 or len(excluded) != len(set(excluded)):
        return None
    return (goals, values, excluded) if goals and command else None


class ListedCourse(TurnPlan):
    """Server-only provenance for exhaustive, typed activity lists."""

    # Suggested starts divide the user's window, never estimated travel times.
    @property
    def starts(self):
        return suggested_starts(self.delta.start_time, self.delta.end_time, len(self.searches))


def suggested_starts(start, end, count):
    if not start and not end:
        return []
    if not start or not end or not count:
        return None

    def minutes(clock):
        h, m = map(int, clock.split(":"))
        return h * 60 + m

    first = minutes(start)
    duration = (minutes(end) - first) // count
    if duration < 30:
        return None
    step = duration // 5 * 5
    return [f"{t // 60:02d}:{t % 60:02d}" for t in (first + i * step for i in range(count))]


def listed_course(text, context, today, brief=None):
    """Only bind arguments of a plan already authorized by routing or the form."""
    window = (context.get("intake") or {}).get("data") or {}
    if (
        context.get("requirements")
        or window.get("start_time")
        or window.get("end_time")
        or uncertain_fields(context) - {"region"}
    ):
        return None
    delta = Delta()
    excluded = []
    if brief:
        if (
            not brief.date
            or brief.recommend
            or brief.requirements
            or not 2 <= len(brief.activities) <= 4
        ):
            return None
        area = brief.region
        goals = category_goals(", ".join(brief.activities), area)
        if [g["target"] for g in goals] != brief.activities:
            return None
    else:
        if len(text) > 180:
            return None
        parsed = course_fields(text.strip(), today)
        if not parsed:
            return None
        sequence, fields, excluded = parsed
        area = fields.get("region") or context.get("region") or ""
        if not fields.get("region") and "region" in uncertain_fields(context):
            return None
        if not fields.get("date") and not context.get("date"):
            return None
        goals = category_goals(sequence, area, qualified=True)
        preferences = [f"{g['qualifier']} {g['target']}" for g in goals if "qualifier" in g]
        if preferences:
            fields["requirements"] = ", ".join(preferences)
        delta = Delta(**fields, activities=[g["target"] for g in goals], evidence=text)
    source = brief or delta
    starts = suggested_starts(source.start_time, source.end_time, len(goals))
    if starts is None or set(excluded).intersection(g["kind"] for g in goals):
        return None
    if (
        not re.fullmatch(PUBLIC_AREA, area)
        or ambiguous_area(area)
        or not goals
        or len({g["kind"] for g in goals}) != len(goals)
        or context.get("activities")
        and context["activities"] != [g["target"] for g in goals]
    ):
        return None
    return ListedCourse(
        act="request",
        operation="plan",
        delta=delta,
        searches=goals,
        pending="resolve",
        preferences=Preferences(exclude_kinds=excluded, evidence=text if excluded else ""),
    )


def simple_date_plan(text, today):
    """Bind a single date only after the model selected course creation."""
    if len(text) > 100:
        return None
    match = re.fullmatch(
        SINGLE_DATE + r"(?:에|에는|로|은|는)?\s*(?:우리\s*)?(?:같이\s*)?"
        r"(?:데이트(?:\s*(?:코스|일정|계획|플랜))?|코스|플랜|일정)(?:를|을)?"
        r"\s*(?:같이\s*|함께\s*)?(?:짜|만들어|세워|계획해|추천해|하|해)"
        r"\s*(?:보자|볼까|자|줘|줘요|주세요|줄래|줄래요|요)?[.?!~]*",
        text.strip(),
    )
    if not match:
        return None
    phrase = match["date"]
    parsed, question = date_value(phrase, today)
    if question or not parsed or parsed < today.isoformat():
        return None
    return TurnPlan(
        act="request",
        operation="plan",
        delta=Delta(date=DateSpec(mode="absolute", value=parsed, source=phrase), evidence=text),
    )


def ready_route(route, body, context, today, proposal=None):
    latest = body.brief.message() if body.brief else body.messages[-1].content
    if route.kind.startswith("candidate_"):
        view = body.candidate_view
        action = None
        if route.kind == "candidate_hide":
            indices, invalid = targets(latest, len(view.refs))
            reply = "목록에서 뺄 후보 번호 하나를 알려주세요."
            if (
                len(indices) == 1
                and not invalid
                and len(view.refs) > 1
                and not re.search(r"빼지\s*마|제외하지\s*마|말고|유지|그대로", latest)
            ):
                action = "hide:" + view.refs[indices[0]]
                reply = f"{indices[0] + 1}번을 뺀 나머지 후보예요."
            elif len(view.refs) == 1:
                reply = "남은 후보가 하나예요. 다른 지역이나 종류로 다시 검색할 수 있어요."
        elif route.kind == "candidate_distance":
            action = "distance" if view.can_sort else None
            reply = (
                "기준점에서 직선거리가 가까운 순서예요."
                if action
                else "거리를 비교할 기준점과 후보 좌표가 부족해요. 기준이 될 역을 알려주세요."
            )
        else:
            action = "route" if view.can_route else None
            reply = (
                "직선거리로 비교한 방문 순서예요. 초안은 그대로예요."
                if action
                else "서로 다른 활동의 위치가 확인돼야 동선을 비교할 수 있어요."
            )
        return TurnPlan(act="information", operation="answer", reply=reply, display_action=action)
    if route.kind == "plan" and not (
        proposal
        or body.selected_places
        or body.chosen_places
        or context.get("place_search")
        or (context.get("turn_engine") or {}).get("pending")
        or (context.get("dialogue") or {}).get("pending")
    ):
        if not body.brief and not context.get("activities"):
            if direct := simple_date_plan(latest, today):
                return direct
        return listed_course(latest, context, today, body.brief)
    if route.kind == "choice_plan":
        return TurnPlan(act="request", operation="plan", pending="resolve")
    if route.kind in {"status", "help", "topic", "map", "write_limit"}:
        return TurnPlan(act="information", operation="answer", answer=route.kind)
    if route.kind == "cancel":
        return TurnPlan(act="request", operation="cancel", pending="resolve")
    if route.kind == "edit" and not (body.selected_places or body.brief):
        if body.chosen_places:
            if (
                not proposal
                or (context.get("turn_engine") or {}).get("pending")
                or (context.get("dialogue") or {}).get("pending")
                or any(
                    not p.destination or p.destination not in {a.place for a in proposal.activities}
                    for p in body.chosen_places
                )
            ):
                return None
            return place_replacement(latest, proposal, context)
        if not (
            (context.get("turn_engine") or {}).get("pending")
            or (context.get("dialogue") or {}).get("pending")
        ):
            return place_replacement(latest, proposal, context) or explicit_edit(latest, proposal)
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
