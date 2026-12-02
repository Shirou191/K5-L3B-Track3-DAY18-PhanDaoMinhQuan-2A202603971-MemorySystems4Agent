from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    answer_from_facts,
    estimate_tokens,
    extract_profile_updates,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B: ba lớp memory.

    1. within-session memory: các message gần nhất của thread (giữ nguyên văn).
    2. persistent `User.md`: fact ổn định của từng user, nằm trên đĩa → còn sau khi tạo instance mới.
    3. compact memory: khi thread dài, phần cũ được nén thành summary.

    Compact memory được khóa theo (user_id, thread_id) để hai user dùng trùng tên thread
    không đọc lẫn lịch sử của nhau. Các counter công khai vẫn theo `thread_id` như interface.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        self._memory_keys: dict[str, set[str]] = {}  # thread_id -> các khóa compact memory

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả về `{"response": str, "prompt_tokens": int, "mode": str, "profile_updates": dict}`."""

        if self.langchain_agent is not None:
            raise NotImplementedError("Live mode is an optional bonus and is not implemented.")
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return sum(self.compact_memory.compaction_count(key) for key in self._memory_keys.get(thread_id, ()))

    # ------------------------------------------------------------------

    @staticmethod
    def _memory_key(user_id: str, thread_id: str) -> str:
        return f"{user_id}\x1f{thread_id}"

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        key = self._memory_key(user_id, thread_id)
        self._memory_keys.setdefault(thread_id, set()).add(key)

        # 1-2. Trích fact ổn định → ghi vào User.md (correction ghi đè giá trị cũ).
        updates = extract_profile_updates(message)
        self.profile_store.upsert_facts(user_id, updates)

        # 3. Đưa message vào compact memory (có thể kích hoạt compact).
        self.compact_memory.append(key, "user", message)

        # 4. Đo prompt của lượt này: User.md + summary + recent (đã gồm message hiện tại).
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)

        # 5. Sinh câu trả lời từ memory bền vững.
        response = self._offline_response(user_id, thread_id, message)

        # 6. Lưu câu trả lời + cộng counter.
        self.compact_memory.append(key, "assistant", response)
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens
        self.thread_tokens[thread_id] = (
            self.thread_tokens.get(thread_id, 0) + estimate_tokens(message) + estimate_tokens(response)
        )
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline", "profile_updates": updates}

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """Context của một lượt = User.md + compact summary + recent messages.

        Message hiện tại đã nằm trong recent nên chỉ được đếm một lần.
        """

        context = self.compact_memory.context(self._memory_key(user_id, thread_id))
        return (
            estimate_tokens(self.profile_store.read_text(user_id))
            + estimate_tokens(context["summary"])
            + sum(estimate_tokens(m["content"]) for m in context["messages"])
        )

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """Trả lời từ `User.md` — nguồn sự thật hiện tại, đã áp dụng correction.

        Dùng cùng `answer_from_facts` với Baseline: khác biệt giữa hai agent chỉ nằm ở chỗ
        fact đến từ đâu (Baseline: lịch sử thread; Advanced: hồ sơ bền vững).
        """

        return answer_from_facts(self.profile_store.facts(user_id), message)

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
