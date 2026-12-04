from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class Context:
    base: list[dict]
    char_limit: int = 24_000
    groups: list[list[dict]] = field(default_factory=list)
    archive: list[dict] = field(default_factory=list)

    @staticmethod
    def measure(messages: list[dict]) -> int:
        return len(json.dumps(messages, ensure_ascii=False))

    def _messages(self) -> list[dict]:
        messages = list(self.base)
        if self.archive:
            memories = json.dumps(self.archive[-16:], ensure_ascii=False)
            messages.append({"role": "user", "content": "Older tool trace references. Re-read exact text when needed: " + memories})
        return messages + [message for group in self.groups for message in group]

    def prepare(self) -> tuple[list[dict], dict | None]:
        messages = self._messages()
        before = self.measure(messages)
        dropped = 0
        while self.measure(messages) > self.char_limit and self.groups:
            group = self.groups.pop(0)
            self.archive.extend(self._references(group))
            dropped += 1
            messages = self._messages()
        if dropped:
            return messages, {"before_chars": before, "after_chars": self.measure(messages), "groups_archived": dropped}
        return messages, None

    @staticmethod
    def _references(group: list[dict]) -> list[dict]:
        refs = []
        for message in group:
            if message["role"] != "tool":
                continue
            result = json.loads(message["content"])
            pages = [match["page_index"] for match in result.get("matches", [])]
            if "page" in result:
                pages = [result["page"]]
            refs.append({"call_id": message["tool_call_id"], "pages": pages})
        return refs
