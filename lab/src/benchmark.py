from __future__ import annotations

import json
import re
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)

QUALITY_FORMULA = (
    "Response quality (0–5) = 3 × recall_points"
    " + 1 nếu có ý đúng VÀ trình bày dạng bullet/nhiều dòng"
    " + 1 nếu có ý đúng VÀ ngắn gọn (≤ 60 từ)."
    " Heuristic offline, không phải đánh giá ngữ nghĩa của model thật."
)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc dataset JSON (list conversation có `id`, `user_id`, `turns`, `recall_questions`)."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path} must contain a list of conversations")
    return data


def recall_points(answer: str, expected: list[str]) -> float:
    """Đủ tất cả chuỗi kỳ vọng = 1, một phần = 0.5, không có = 0; expected rỗng = 0."""

    if not expected:
        return 0
    normalized = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized)
    if hits == len(expected):
        return 1
    return 0.5 if hits else 0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Điểm chất lượng 0–5, xem `QUALITY_FORMULA`.

    - 3 điểm cho tính đúng (theo recall_points) — trọng số lớn nhất vì đúng quan trọng nhất.
    - 1 điểm cấu trúc: có bullet hoặc nhiều dòng (người dùng trong dataset yêu cầu bullet).
    - 1 điểm ngắn gọn: ≤ 60 từ (người dùng yêu cầu ngắn gọn).
    Hai điểm phụ chỉ tính khi câu trả lời có ít nhất một ý đúng, để câu "không biết"
    ngắn gọn không được điểm trình bày.
    """

    if not (answer or "").strip():
        return 0.0
    points = recall_points(answer, expected)
    score = 3 * points
    if points > 0:
        if re.search(r"^\s*[-*•]\s+", answer, re.MULTILINE) or answer.count("\n") >= 1:
            score += 1
        if len(answer.split()) <= 60:
            score += 1
    return float(max(0.0, min(5.0, score)))


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Chạy một agent qua toàn bộ conversation theo giao thức thống nhất.

    1. Mỗi conversation nạp vào một training thread riêng.
    2. Ngay sau đó hỏi từng câu recall, MỖI câu một thread mới chưa có message.
       Agent chỉ nhận chuỗi câu hỏi — `expected_contains` chỉ dùng để chấm.
    3. Cộng token/prompt/compaction của mọi thread (gồm thread recall).
    4. Memory growth = tổng kích thước profile của các user trong suite (sau − trước).
    """

    users = sorted({c["user_id"] for c in conversations})
    size_before = sum(agent.memory_file_size(u) for u in users)

    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for conv_index, conversation in enumerate(conversations):
        user_id = conversation["user_id"]
        conv_id = conversation.get("id") or f"conv-{conv_index}"

        train_thread = f"{conv_id}::train"
        threads.append(train_thread)
        for turn in conversation["turns"]:
            agent.reply(user_id, train_thread, turn)

        for q_index, item in enumerate(conversation.get("recall_questions", [])):
            recall_thread = f"{conv_id}::recall-{q_index}"
            threads.append(recall_thread)
            answer = agent.reply(user_id, recall_thread, item["question"])["response"]
            expected = item.get("expected_contains", [])
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    size_after = sum(agent.memory_file_size(u) for u in users)

    def average(values: list[float]) -> float:
        return round(sum(values) / len(values), 3) if values else 0.0

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=average(recall_scores),
        response_quality=average(quality_scores),
        memory_growth_bytes=size_after - size_before,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Bảng markdown với đủ 6 chỉ số."""

    lines = [
        "| " + " | ".join(COLUMNS) + " |",
        "|" + "|".join(["---"] + ["---:"] * (len(COLUMNS) - 1)) + "|",
    ]
    for row in rows:
        cells = (
            row.agent_name,
            f"{row.agent_tokens_only:,}",
            f"{row.prompt_tokens_processed:,}",
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            f"{row.memory_growth_bytes:,}",
            f"{row.compactions:,}",
        )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def run_suite(conversations: list[dict[str, Any]], base_config) -> list[BenchmarkRow]:
    """Mỗi agent chạy với một thư mục state tạm mới → không phụ thuộc lần chạy trước."""

    rows: list[BenchmarkRow] = []
    for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
            config = replace(base_config, state_dir=Path(tmp) / "state")
            config.state_dir.mkdir(parents=True, exist_ok=True)
            agent = agent_cls(config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, config))
    return rows


def main() -> None:
    config = load_config(Path(__file__).resolve().parents[2])
    data_dir = config.base_dir / "lab" / "raw-data"
    suites = (
        ("Standard benchmark", data_dir / "conversations.json"),
        ("Long-Context Stress benchmark", data_dir / "advanced_long_context.json"),
    )

    print("# Day18 Track3 — Memory benchmark (offline)")
    print()
    print(
        f"Compact: threshold={config.compact_threshold_tokens} tokens, keep={config.compact_keep_messages} messages. "
        "Token = ước lượng ceil(chars/4), không phải hóa đơn API."
    )
    for title, path in suites:
        conversations = load_conversations(path)
        turns = sum(len(c["turns"]) for c in conversations)
        questions = sum(len(c.get("recall_questions", [])) for c in conversations)
        print()
        print(f"## {title} — {len(conversations)} conversations, {turns} turns, {questions} recall questions")
        print()
        print(format_rows(run_suite(conversations, config)))
    print()
    print(QUALITY_FORMULA)


if __name__ == "__main__":
    main()
