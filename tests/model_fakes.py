"""A stand-in for `Opponent._llm_client` whose answers a test controls.

Used by the designated-model and probe tests: it says which model
"answered" (so a floating alias or a swapped model can be staged), fails
on demand, and proposes a tension exactly when the request it is shown
contains one of its markers — which is how a probe set's items get the
outcomes a test wants.
"""

from __future__ import annotations

import json

from elenchus.llm_client import ChatCategory, ChatResult

PING = "Reply with the single word"


class FakeLLM:
    def __init__(
        self,
        model: str = "claude-test-1",
        *,
        reported: str | None = None,
        markers: tuple[str, ...] = ("CLASH",),
        fail_on: tuple[str, ...] = (),
    ):
        self.model = model
        # What the provider says answered; None = the requested name.
        self.reported = reported
        # A request containing any of these draws one tension.
        self.markers = markers
        # A request containing any of these fails.
        self.fail_on = fail_on
        self.requests: list[str] = []

    def _respond(self, messages, system) -> ChatResult:
        user = messages[-1]["content"] if messages else ""
        self.requests.append(user)
        if any(m in user for m in self.fail_on):
            return ChatResult(
                category=ChatCategory.PROVIDER_ERROR,
                attempts=3,
                latency_ms=5,
                model=self.model,
                error_message="the provider is having a bad day",
            )
        if PING in user:
            text = "ok"
        else:
            hit = next((m for m in self.markers if m in user), None)
            tensions = (
                [
                    {
                        "gamma": [f"A sentence about {hit}."],
                        "delta": ["Its opposite."],
                        "reason": "These two cannot both stand.",
                    }
                ]
                if hit
                else []
            )
            text = json.dumps(
                {"speech_acts": [], "new_tensions": tensions, "response": "Noted. Please go on."}
            )
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=text,
            attempts=1,
            latency_ms=7,
            prompt_tokens=20,
            completion_tokens=10,
            model=self.model,
            response_model=self.model if self.reported is None else self.reported,
            request_id=f"req-{len(self.requests)}",
        )

    def chat(
        self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None
    ) -> ChatResult:
        return self._respond(messages, system)

    async def achat(
        self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None
    ) -> ChatResult:
        return self._respond(messages, system)
