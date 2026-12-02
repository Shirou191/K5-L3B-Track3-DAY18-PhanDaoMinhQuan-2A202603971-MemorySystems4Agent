from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens, extract_profile_updates


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def ask(agent, user_id: str, thread_id: str, message: str) -> str:
    result = agent.reply(user_id, thread_id, message)
    assert isinstance(result, dict) and isinstance(result["response"], str)
    return norm(result["response"])


def make_config(tmp_path: Path):
    """Config cô lập: state nằm trong tmp_path, ngưỡng compact thấp để compact xảy ra nhanh."""

    config = load_config(tmp_path)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(config, state_dir=state_dir, compact_threshold_tokens=120, compact_keep_messages=2)


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """User.md: tạo → đọc lại qua instance mới → sửa đúng một lần → hai user không lẫn file."""

    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("hoa") == "" and store.file_size("hoa") == 0

    path = store.write_text("hoa", "Sống ở Cần Thơ. Cần Thơ rất đẹp.")
    store.write_text("Hoa", "Sống ở Vinh.")  # khác hoa/thường → phải là user khác
    assert path.name == "User.md" and path.exists()
    assert store.path_for("hoa") != store.path_for("Hoa")

    reopened = UserProfileStore(tmp_path / "profiles")
    assert reopened.read_text("hoa") == "Sống ở Cần Thơ. Cần Thơ rất đẹp."
    assert reopened.edit_text("hoa", "Cần Thơ", "Đà Lạt") is True
    assert reopened.read_text("hoa") == "Sống ở Đà Lạt. Cần Thơ rất đẹp."  # chỉ thay lần đầu
    assert reopened.edit_text("hoa", "Hải Phòng", "x") is False
    assert reopened.read_text("Hoa") == "Sống ở Vinh."
    assert reopened.file_size("hoa") == len("Sống ở Đà Lạt. Cần Thơ rất đẹp.".encode("utf-8"))

    with pytest.raises(ValueError):
        store.path_for("../hoa")

    # upsert có cấu trúc: correction ghi đè, ghi chú viết tay không bị xóa.
    store.write_text("lam", "Ghi chú tay: dị ứng đậu phộng.\n")
    store.upsert_facts("lam", {"location": "Huế"})
    store.upsert_facts("lam", {"location": "Quy Nhơn"})
    text = store.read_text("lam")
    assert "Quy Nhơn" in text and "Huế" not in text and "dị ứng đậu phộng" in text


def test_compact_trigger(tmp_path: Path) -> None:
    """Thread dài phải compact: giữ đúng recent, summary ngắn hơn phần bị thay, giữ fact cũ."""

    manager = CompactMemoryManager(threshold_tokens=120, keep_messages=2)
    first = "Tôi tên là Phạm Gia Huy và đang sống ở Hải Phòng."
    filler = [f"Ghi chép kỹ thuật số {i}: " + "pipeline dữ liệu và kiểm thử hồi quy. " * 8 for i in range(12)]
    manager.append("long", "user", first)
    for text in filler:
        manager.append("long", "user", text)

    ctx = manager.context("long")
    assert manager.compaction_count("long") >= 2
    assert ctx["compactions"] == manager.compaction_count("long")
    assert ctx["messages"] == [{"role": "user", "content": t} for t in filler[-2:]]

    replaced = [first] + filler[:-2]
    # Chặt hơn "ngắn hơn": summary nối nguyên văn vài message cũ vẫn có thể ngắn hơn toàn bộ,
    # nên yêu cầu nén thật (< 1/3) để bắt lỗi summary chỉ là bản chép lại.
    assert estimate_tokens(ctx["summary"]) < sum(estimate_tokens(t) for t in replaced) / 3
    summary = norm(ctx["summary"])
    assert "phạm gia huy" in summary and "hải phòng" in summary

    manager.append("short", "user", "xin chào")
    assert manager.compaction_count("short") == 0 and manager.context("short")["summary"] == ""


def test_cross_session_recall(tmp_path: Path) -> None:
    """Advanced nhớ qua instance mới + thread mới, đúng giá trị đã đính chính; Baseline thì quên."""

    config = make_config(tmp_path)
    advanced = AdvancedAgent(config, force_offline=True)
    baseline = BaselineAgent(config, force_offline=True)
    turns = [
        "Chào bạn, tôi tên là Trịnh Bảo Châu.",
        "Tôi đang sống ở Cần Thơ và làm frontend developer.",
        "Tôi không còn ở Cần Thơ nữa, giờ tôi chuyển sang sống ở Nha Trang.",
        "Đà Lạt chỉ là nơi tôi đi công tác tuần trước.",
    ]
    for turn in turns:
        advanced.reply("chau", "learn", turn)
        baseline.reply("chau", "learn", turn)

    restarted = AdvancedAgent(config, force_offline=True)
    answer = ask(restarted, "chau", "new-session", "Tên tôi là gì, hiện tôi ở đâu và làm nghề gì?")
    assert "trịnh bảo châu" in answer and "nha trang" in answer and "frontend developer" in answer
    assert "cần thơ" not in answer and "đà lạt" not in answer

    forgot = ask(baseline, "chau", "new-session", "Tên tôi là gì, hiện tôi ở đâu?")
    assert "trịnh bảo châu" not in forgot and "nha trang" not in forgot
    assert "trịnh bảo châu" in ask(baseline, "chau", "learn", "Tên tôi là gì?")  # vẫn nhớ trong thread cũ
    assert baseline.memory_file_size("chau") == 0 and advanced.memory_file_size("chau") > 0

    # User khác không thấy hồ sơ của "chau", kể cả khi dùng trùng tên thread.
    other = ask(restarted, "khang", "learn", "Tên tôi là gì?")
    assert "trịnh bảo châu" not in other


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """Thread dài: Advanced compact nên tổng prompt nhỏ hơn hẳn Baseline, mà vẫn trả lời đúng."""

    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    messages = ["Mình tên là Võ Minh Thư, mình là data engineer."] + [
        f"Đoạn bối cảnh {i}: " + "mô tả kiến trúc hệ thống streaming và chi phí vận hành. " * 6 for i in range(30)
    ]
    for text in messages:
        baseline.reply("thu", "long", text)
        advanced.reply("thu", "long", text)

    assert baseline.compaction_count("long") == 0
    assert advanced.compaction_count("long") > 0
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 2
    # Agent tokens chỉ tính nội dung mới mỗi lượt nên không bị ảnh hưởng bởi compact.
    assert advanced.token_usage("long") > 0 and baseline.token_usage("long") > 0

    answer = ask(advanced, "thu", "long", "Mình tên gì và làm nghề gì?")
    assert "võ minh thư" in answer and "data engineer" in answer


# --- Ca bổ sung ngoài dataset -------------------------------------------------


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Em tên là Lê Hoài Nam, hiện đang sống ở Bangkok.", {"name": "Lê Hoài Nam", "location": "Bangkok"}),
        ("Tôi là giáo viên tiếng Anh.", {"profession": "giáo viên tiếng Anh"}),
        ("Tôi là kế toán cho một công ty logistics.", {"profession": "kế toán"}),
        ("Mình làm product designer cho một công ty fintech.", {"profession": "product designer"}),
        ("Đồ uống yêu thích của tôi là trà đào.", {"favorite_drink": "trà đào"}),
        ("Tôi nuôi một con mèo Anh lông ngắn.", {"pet": "mèo Anh lông ngắn"}),
    ],
)
def test_extraction_outside_dataset(message: str, expected: dict[str, str]) -> None:
    facts = extract_profile_updates(message)
    for key, value in expected.items():
        assert facts.get(key) == value, (message, facts)


@pytest.mark.parametrize(
    "message",
    [
        "Tôi có đang sống ở Hà Nội không?",
        "Seoul chỉ là nơi tôi đi họp ba ngày.",
        "Làm data scientist chỉ là câu đùa của bạn tôi.",
        "Nếu tôi nhắc Tokyo thì đừng coi đó là nơi ở.",
        "Trước đây tôi từng ở Vũng Tàu.",
    ],
)
def test_questions_and_noise_are_not_saved(message: str) -> None:
    facts = extract_profile_updates(message)
    assert "location" not in facts and "profession" not in facts, (message, facts)
