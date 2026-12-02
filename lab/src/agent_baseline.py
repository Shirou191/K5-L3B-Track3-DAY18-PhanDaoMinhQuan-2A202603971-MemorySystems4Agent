from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import LabConfig, load_config
from memory_store import answer_from_facts, estimate_tokens, extract_profile_updates, merge_profile_updates
from model_provider import build_chat_model


@dataclass
class SessionState:
    messages: list[dict[str, str]] = field(default_factory=list)
    token_usage: int = 0
    prompt_tokens_processed: int = 0


class BaselineAgent:
    """Agent A: chỉ có within-session memory.

    - Mỗi `thread_id` có lịch sử riêng; toàn bộ lịch sử được đưa lại vào prompt mỗi lượt
      (giống chatbot không có compact) → prompt phình theo độ dài hội thoại.
    - Không có `User.md`; `user_id` KHÔNG được dùng để nối lịch sử giữa các thread,
      nên thread mới luôn bắt đầu "trắng".
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.sessions: dict[str, SessionState] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả về `{"response": str, "prompt_tokens": int, "mode": str}`.

        Chỉ có đường offline trong phần bắt buộc; live mode là bonus.
        """

        if self.langchain_agent is not None:
            raise NotImplementedError("Live mode is an optional bonus and is not implemented.")
        return self._reply_offline(thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        """Tổng token user + assistant của thread (không cộng lịch sử lặp lại)."""

        session = self.sessions.get(thread_id)
        return session.token_usage if session else 0

    def prompt_token_usage(self, thread_id: str) -> int:
        """Tổng context đã xử lý: mỗi lượt = toàn bộ lịch sử trước đó + message hiện tại."""

        session = self.sessions.get(thread_id)
        return session.prompt_tokens_processed if session else 0

    def compaction_count(self, thread_id: str) -> int:
        # Baseline has no compact memory.
        return 0

    def memory_file_size(self, user_id: str) -> int:
        # Baseline has no persistent memory file, so memory growth is always 0.
        return 0

    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        session = self.sessions.setdefault(thread_id, SessionState())

        # 1. Prompt của lượt này = toàn bộ lịch sử thread + message hiện tại (đếm đúng một lần).
        session.messages.append({"role": "user", "content": message})
        prompt_tokens = sum(estimate_tokens(m["content"]) for m in session.messages)

        # 2. "Model" offline: đọc lại các lời user TRONG THREAD NÀY để biết fact, rồi trả lời
        #    bằng cùng bộ sinh câu trả lời với Advanced → khác biệt chỉ nằm ở lớp memory.
        facts: dict[str, str] = {}
        for item in session.messages:
            if item["role"] == "user":
                facts = merge_profile_updates(facts, extract_profile_updates(item["content"]))
        response = answer_from_facts(facts, message)

        # 3. Lưu câu trả lời và cập nhật bộ đếm.
        session.messages.append({"role": "assistant", "content": response})
        session.prompt_tokens_processed += prompt_tokens
        session.token_usage += estimate_tokens(message) + estimate_tokens(response)
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline"}

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Optionally wire `create_agent` + `InMemorySaver` here.

        Use `build_chat_model(self.config.model)` so the baseline can run with any supported provider.
        """

        raise NotImplementedError
