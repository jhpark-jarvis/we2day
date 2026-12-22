"""Parallelize independent reads, commit their evidence in stable model-call order."""

import asyncio
import json

from fastapi import HTTPException

from we2day_api.ai_capabilities import BY_NAME, model_result
from we2day_api.ai_place_policy import SearchArguments, station_area
from we2day_api.ai_runtime import bounded_response
from we2day_api.ai_tools import weather_requests
from we2day_api.places import parse_place_response, place_request


class ToolIO:
    def __init__(self, settings, client, store, budget, stats):
        self.settings, self.client, self.store = settings, client, store
        self.budget, self.stats = budget, stats
        self.slots = asyncio.Semaphore(2)
        self.first_pages = frozenset()
        self.page_slots = asyncio.Semaphore(4)
        self.place_reads = {}

    async def perform(self, action):
        if action[0] != "places":
            return await self._measured(action)
        # One ToolIO per user turn. Share only provider evidence, not eligibility
        # decisions, candidate IDs or data belonging to a previous turn.
        query = action[1]
        if query not in self.place_reads:
            self.place_reads[query] = asyncio.create_task(self._measured(action))
        return await self.place_reads[query]

    async def _measured(self, action):
        search = action[0] == "places"
        self.stats.stage("search" if search else "tools")
        if search:
            self.stats.counts["search_calls"] = self.stats.counts.get("search_calls", 0) + 1
        try:
            result = await self._perform(action)
        except TimeoutError as error:
            if search:
                self.stats.counts["search_errors"] = self.stats.counts.get("search_errors", 0) + 1
            self.budget.remaining()  # Overall expiry propagates, per-tool expiry is a failed read.
            raise HTTPException(503, "tool_unavailable") from error
        except Exception:
            if search:
                self.stats.counts["search_errors"] = self.stats.counts.get("search_errors", 0) + 1
            raise
        else:
            if search:
                for key, value in {
                    "search_successes": 1,
                    "search_empty": int(not result.items),
                    "search_candidates": len(result.items),
                }.items():
                    self.stats.counts[key] = self.stats.counts.get(key, 0) + value
            return result

    async def _perform(self, action):
        # Only independently authorized first pages use the wider pool.
        # The generic batch, refinements, weather and data reads retain their limit.
        slots = (
            self.page_slots if action[0] == "places" and action in self.first_pages else self.slots
        )
        async with slots:
            self.budget.remaining()
            kind = action[0]
            if kind == "data":
                return await self.store.call("GET", action[1], params=action[2])
            if kind == "places":
                spec = place_request(self.settings, action[1])
                try:
                    status, raw = await bounded_response(
                        self.client,
                        "GET",
                        budget=self.budget,
                        limit=65536,
                        seconds=4,
                        **spec,
                    )
                except HTTPException as error:
                    if error.detail == "ai_invalid_response":
                        raise HTTPException(503, "place_search_unavailable") from error
                    raise
                return parse_place_response(status, raw)
            if kind == "weather":
                steps = weather_requests(action[1])
                try:
                    url, params = next(steps)
                    while True:
                        status, raw = await bounded_response(
                            self.client,
                            "GET",
                            url,
                            self.budget,
                            params=params,
                            limit=24000,
                            seconds=4,
                        )
                        if status != 200:
                            raise HTTPException(503, "weather_unavailable")
                        url, params = steps.send(json.loads(raw))
                except StopIteration as done:
                    return done.value
            raise ValueError("Invalid internal I/O operation")


class PreparedReads:
    """Replay first-page reads in goal order, including any provider errors."""

    def __init__(self, io, outcomes):
        self.io, self.outcomes = io, outcomes

    async def perform(self, action):
        if action not in self.outcomes:
            return await self.io.perform(action)
        outcome = self.outcomes[action]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


async def prepare_place_reads(io, lookups, extra_reads):
    """Overlap independent I/O only. Keep policies, refs and retries sequential."""
    if not lookups or len(lookups) > 4:
        return io
    actions = {}
    for policy, arguments in lookups:
        # Only self-contained, authorized queries can be read ahead of reduction.
        if not policy.scope.area:
            return io
        try:
            args, denied = policy.prepare(arguments)
        except ValueError:
            return io
        if denied:
            return io
        actions[("places", args.query)] = None
        if (
            len(lookups) == 1
            and extra_reads
            and not policy.excluded
            and not policy.rejected
            and args.mode == "category"
            and policy.query_target(args) not in policy.category_targets
            and station_area(args.area)
        ):
            # Reserve the same reference that recover_search would request. No
            # speculative refinement or station read for ambiguous/multi-goal turns.
            actions[("places", args.area)] = None
    if len(actions) < 2:
        return io
    parallel = isinstance(io, ToolIO) and 3 <= len(actions) <= 4
    if parallel:
        io.first_pages = frozenset(actions)
    try:
        outcomes = await asyncio.gather(*(io.perform(a) for a in actions), return_exceptions=True)
    finally:
        if parallel:
            io.first_pages = frozenset()
    return PreparedReads(io, dict(zip(actions, outcomes, strict=True)))


async def execute_batch(session, calls, io):
    """Reserve budgets before I/O. Never race candidate refs or duplicate queries."""
    # Repeated calls in one wave use the completed request-local cache sequentially.
    keys = []
    for call in calls:
        name, arguments = call["function"]["name"], call["function"]["arguments"]
        try:
            if len(arguments.encode()) <= 12000:
                value = json.loads(arguments)
                if name == "search_places":
                    value = SearchArguments.model_validate(value).model_dump()
                arguments = json.dumps(value, sort_keys=True, ensure_ascii=False)
        except (ValueError, TypeError):
            pass
        keys.append((name, arguments))
    if len(set(keys)) != len(keys):
        results = []
        for call in calls:
            results.extend(await execute_batch(session, [call], io))
        return results
    generators = [session._execute_steps(*key) for key in keys]
    actions, results = {}, [None] * len(calls)
    for index, steps in enumerate(generators):
        try:
            actions[index] = next(steps)
        except StopIteration as done:
            results[index] = done.value
    while actions:
        indices = list(actions)
        outcomes = await asyncio.gather(
            *(io.perform(actions[index]) for index in indices),
            return_exceptions=True,
        )
        actions = {}
        for index, outcome in zip(indices, outcomes, strict=True):
            try:
                if isinstance(outcome, BaseException):
                    if not isinstance(outcome, Exception):
                        raise outcome
                    actions[index] = generators[index].throw(outcome)
                else:
                    actions[index] = generators[index].send(outcome)
            except StopIteration as done:
                results[index] = done.value
    session.order_search_results()
    return [
        model_result(call["function"]["name"], result)
        if call["function"]["name"] in BY_NAME
        else result
        for call, result in zip(calls, results, strict=True)
    ]
