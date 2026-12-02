from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field nhiều giá trị: tích lũy (giữ N mục mới nhất) thay vì ghi đè.
MULTI_VALUE_FIELDS = {"response_style": 3, "interests": 4}
MULTI_VALUE_SEPARATOR = " | "


# ---------------------------------------------------------------------------
# Token estimator
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token ≈ số ký tự / 4 (làm tròn lên).

    Chuẩn hóa NFC trước để cùng một chuỗi tiếng Việt gõ dạng tổ hợp (NFD) hay dựng sẵn
    đều cho cùng kết quả. Đây chỉ là ước lượng, không phải tokenizer của model thật.
    """

    stripped = unicodedata.normalize("NFC", text or "").strip()
    if not stripped:
        return 0
    return math.ceil(len(stripped) / 4)


# ---------------------------------------------------------------------------
# Persistent profile: User.md
# ---------------------------------------------------------------------------

_UNSAFE_ID_CHARS = re.compile(r"[/\\:\x00]")


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md` — mỗi user một file riêng dưới `root_dir`."""

    root_dir: Path

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir)

    def path_for(self, user_id: str) -> Path:
        """Trả về `<root>/<slug>-<hash>/User.md`.

        - Từ chối ID rỗng, chứa ký tự đường dẫn (`/`, `\\`, `:`) hoặc là `.`/`..` → không thể thoát root.
        - Hash 8 ký tự của ID gốc giúp hai ID khác nhau không bao giờ trùng thư mục,
          kể cả trên Windows (không phân biệt hoa/thường) hoặc khi slug giống nhau.
        """

        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        if _UNSAFE_ID_CHARS.search(user_id) or user_id.strip() in {".", ".."}:
            raise ValueError(f"unsafe user_id: {user_id!r}")

        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", user_id).strip("_")[:40] or "user"
        digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
        root = self.root_dir.resolve()
        path = (root / f"{slug}-{digest}" / "User.md").resolve()
        if not path.is_relative_to(root):  # phòng thủ thêm một lớp
            raise ValueError(f"user_id escapes profile root: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để không đổi \n thành \r\n trên Windows → file_size ổn định giữa các OS.
        path.write_text(content, encoding="utf-8", newline="")
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        content = self.read_text(user_id)
        if search_text not in content:
            return False
        self.write_text(user_id, content.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # --- helper có cấu trúc (dùng ở CP3) ---------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        return parse_profile(self.read_text(user_id))

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Gộp fact mới vào User.md. Trả True nếu file thay đổi."""

        if not updates:
            return False
        old_text = self.read_text(user_id)
        merged = merge_profile_updates(parse_profile(old_text), updates)
        new_text = render_profile(merged, extra_notes=_unstructured_lines(old_text))
        if new_text == old_text:
            return False
        self.write_text(user_id, new_text)
        return True


_PROFILE_LINE = re.compile(r"^- \*\*.+?\*\* \((\w+)\): (.*)$")


_PROFILE_HEADER = "# User Profile"
_NOTES_HEADER = "## Notes"


def render_profile(facts: dict[str, str], extra_notes: list[str] | None = None) -> str:
    lines = [_PROFILE_HEADER, ""]
    for key, label in PROFILE_FIELDS.items():
        if facts.get(key):
            lines.append(f"- **{label}** ({key}): {facts[key]}")
    if extra_notes:
        # Giữ nội dung không theo schema (vd người dùng tự sửa User.md) thay vì xóa mất.
        lines += ["", _NOTES_HEADER, *extra_notes]
    return "\n".join(lines) + "\n"


def _unstructured_lines(text: str) -> list[str]:
    keep: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped in {_PROFILE_HEADER, _NOTES_HEADER} or _PROFILE_LINE.match(stripped):
            continue
        keep.append(line.rstrip())
    return keep


def parse_profile(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = _PROFILE_LINE.match(line.strip())
        if match and match.group(1) in PROFILE_FIELDS:
            facts[match.group(1)] = match.group(2).strip()
    return facts


def merge_profile_updates(existing: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Field đơn (tên, nơi ở, nghề...) → giá trị mới thay giá trị cũ (correction).
    Field nhiều giá trị (style, interests) → tích lũy, bỏ trùng, giữ N mục mới nhất."""

    merged = dict(existing)
    for key, value in updates.items():
        value = normalize_text(value)
        if not value:
            continue
        limit = MULTI_VALUE_FIELDS.get(key)
        if limit is None:
            merged[key] = value
            continue
        items = [x for x in merged.get(key, "").split(MULTI_VALUE_SEPARATOR) if x.strip()]
        items = [x for x in items if x.casefold() != value.casefold()]
        items.append(value)
        merged[key] = MULTI_VALUE_SEPARATOR.join(items[-limit:])
    return merged


# ---------------------------------------------------------------------------
# Fact extraction
# ---------------------------------------------------------------------------

# Tách câu thành mệnh đề: dấu phẩy/chấm phẩy/hai chấm và các liên từ đối lập.
_CLAUSE_SPLIT = re.compile(r"\s*[,;:]\s*|\s+(?:nhưng|chứ|dù|mặc dù|song)\s+", re.IGNORECASE)

# Mệnh đề chứa các tín hiệu này KHÔNG được dùng làm fact nơi ở / nghề / tên:
# phủ định, đính chính giá trị cũ, câu đùa, chuyến đi tạm thời, giả định.
_NOISE_MARKERS = re.compile(
    r"(?<!\w)(?:không còn|không phải|không sống|không làm|chưa từng|chỉ là|đùa|đi họp|ra họp|"
    r"công tác|du lịch|lúc đầu|trước đó|trước đây|ngày trước|hồi trước|đừng|nếu|giả sử|cũ)(?!\w)",
    re.IGNORECASE,
)

_LOCATION_CUE = re.compile(r"(?<!\w)(?:ở|sống|tại|nơi ở|chuyển|dọn)(?!\w)", re.IGNORECASE)
_LOCATION_FALLBACK = re.compile(
    r"(?<!\w)(?:sống ở|sống tại|đang ở|hiện ở|chuyển (?:về|đến|tới|sang) sống(?: ở| tại)?|nơi ở(?: hiện tại)? là)\s+",
    re.IGNORECASE,
)

_ROLE_NOUNS = (
    "engineer|developer|manager|scientist|designer|analyst|architect|researcher|consultant|"
    "lead|intern|tester|administrator|specialist|officer"
)
_EN_PROFESSION = re.compile(
    rf"(?<![\w-])((?:[A-Za-z][A-Za-z0-9+/.#-]*\s+){{0,2}}(?:{_ROLE_NOUNS}))(?![\w-])",
    re.IGNORECASE,
)
_VI_PROFESSIONS = (
    "kỹ sư phần mềm", "kỹ sư", "lập trình viên", "giáo viên", "giảng viên", "bác sĩ", "y tá",
    "kế toán", "luật sư", "nhà thiết kế", "sinh viên", "nghiên cứu sinh", "nhà nghiên cứu",
)
_VI_PROFESSION = re.compile(
    # Chỉ nhận khi nghề đứng ngay sau "là/làm/nghề": "mình là giáo viên" ✓, "phần sinh viên học được" ✗.
    r"(?<!\w)(?:là|làm|nghề)\s+((?:" + "|".join(sorted(_VI_PROFESSIONS, key=len, reverse=True)) + r")(?:\s+(?!(?:cho|ở|tại|và|của|với|nhưng|từ)(?!\w))[\w-]+){0,2})",
    re.IGNORECASE,
)
_PROFESSION_PREFIX_STOP = {"a", "an", "the", "sang", "cho", "va", "la", "lam", "o", "tu", "ve", "voi"}
_PROFESSION_CUE = re.compile(r"(?<!\w)(?:làm|nghề|chuyển sang|vị trí|công việc|là)(?!\w)", re.IGNORECASE)

_NAME_CUE = re.compile(
    r"(?:(?<!\w)(?:mình|tôi|em|tớ)\s+tên(?:\s+là)?|(?<!\w)tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+là|^tên(?:\s+là)?)\s+",
    re.IGNORECASE,
)
_PRONOUNS = {"mình", "tôi", "em", "tớ", "bạn"}

_DRINK = re.compile(
    r"(?<!\w)(?:(?:đồ|thức|món) uống (?:yêu thích|ưa thích|ruột)(?: của (?:mình|tôi))?(?: vẫn)? là|thích uống)\s+([^,.;!?]+)",
    re.IGNORECASE,
)
_FOOD = re.compile(
    r"(?<!\w)(?:món(?: ăn)? (?:yêu thích|ưa thích|ruột)(?: của (?:mình|tôi))?(?: vẫn)? là|thích ăn)\s+([^,.;!?]+)",
    re.IGNORECASE,
)
_PET = re.compile(r"(?<!\w)nuôi\s+(?:một\s+|1\s+)?(?:bé|con|chú|em|cô)?\s*([^,.;!?]+)", re.IGNORECASE)

_STYLE_TOPIC = re.compile(r"(?<!\w)(?:trả lời|giải thích|style|trình bày|văn phong)(?!\w)", re.IGNORECASE)
_STYLE_PREF = re.compile(r"(?<!\w)(?:muốn|thích|hãy|ưu tiên|nên|giữ)(?!\w)", re.IGNORECASE)
_STYLE_DESCRIPTOR = re.compile(
    r"(?<!\w)(?:ngắn|gọn|bullet|gạch đầu dòng|ví dụ|chi tiết|cấu trúc|trade-off|so sánh|lan man|rõ ý|từng bước)(?!\w)",
    re.IGNORECASE,
)
_INTEREST = re.compile(
    r"(?<!\w)(?<!yêu )(?<!ưa )(?<!giải )(?:thích|quan tâm(?: nhiều| nhất)?(?: (?:đến|tới|về))?|đam mê|hứng thú với)\s+([^.;!?]+)",
    re.IGNORECASE,
)
_PLACEHOLDER_VALUES = {"gì", "ai", "đâu", "không", "nào", "gì đó"}


def _is_question(sentence: str) -> bool:
    return sentence.rstrip().endswith("?")


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]


def _capitalized_run(text: str, max_words: int = 4) -> str:
    """Lấy chuỗi các từ viết hoa liên tiếp ở đầu `text` (dùng cho tên riêng)."""

    words: list[str] = []
    for match in re.finditer(r"([^\s,.;:!?]+)([,.;:!?]?)", text):
        token, punct = match.group(1), match.group(2)
        if not token[0].isupper() or token.casefold() in _PRONOUNS:
            break
        words.append(token)
        if punct or len(words) >= max_words:
            break
    return " ".join(words)


def _clean_value(value: str, max_words: int = 8) -> str:
    value = re.sub(r"\s+(?:nhé|nha|nữa|mà|ạ)$", "", normalize_text(value), flags=re.IGNORECASE)
    words = value.split()
    if not words or value.casefold() in _PLACEHOLDER_VALUES or words[0].casefold() in _PLACEHOLDER_VALUES:
        return ""
    return " ".join(words[:max_words])


def _extract_location(clause: str) -> str:
    if not _LOCATION_CUE.search(clause):
        return ""
    found = find_known_locations(clause)
    if found:
        # "từ Huế sang Đà Nẵng", "chuyển sang sống ở Huế" → địa danh cuối cùng là giá trị mới.
        return found[-1][0]
    match = _LOCATION_FALLBACK.search(clause)
    return _capitalized_run(clause[match.end():], max_words=3) if match else ""


def _extract_profession(clause: str) -> str:
    if not _PROFESSION_CUE.search(clause):
        return ""
    matches = _EN_PROFESSION.findall(clause)
    if matches:
        words = matches[-1].split()
        # Bỏ mạo từ tiếng Anh và từ tiếng Việt không dấu bị regex ASCII gom vào ("sang", "cho"...).
        while len(words) > 1 and words[0].casefold() in _PROFESSION_PREFIX_STOP:
            words.pop(0)
        return " ".join(words)
    match = _VI_PROFESSION.search(clause)
    return _clean_value(match.group(1), max_words=4) if match else ""


_INTEREST_STOP = re.compile(r"\s+(?:vì|để|hơn là|hơn|khi|nhưng)\s+.*$", re.IGNORECASE)
_TRAILING_FILLER = re.compile(r"(?:[\s,]+(?:và|cách|kiểu|các|câu|những|với))+\s*$", re.IGNORECASE)


def _interest_value(raw: str) -> str:
    """Phần sau "thích/quan tâm": cắt ở lý do ("vì", "để"...) và ở phần nói về style trả lời."""

    if re.match(r"(?:hơn|nhất)(?!\w)", raw.strip(), re.IGNORECASE):  # "thích hơn là..." là so sánh, không phải sở thích
        return ""
    value = _INTEREST_STOP.sub("", raw)
    if style := _STYLE_TOPIC.search(value):
        value = value[: style.start()]
    value = _TRAILING_FILLER.sub("", " " + value).strip(" ,")
    return _clean_value(value, max_words=10) if len(value) >= 2 else ""


def extract_profile_updates(message: str) -> dict[str, str]:
    """Trích fact ổn định từ lời người dùng → dict field → giá trị.

    Quy tắc chung (không phụ thuộc câu cụ thể trong dataset):
    1. Tách câu; bỏ câu hỏi.
    2. Tách câu thành mệnh đề theo dấu câu và liên từ đối lập ("nhưng", "chứ", "dù").
    3. Mệnh đề chứa tín hiệu nhiễu/phủ định/giả định (`_NOISE_MARKERS`) không được dùng cho
       nơi ở, nghề, tên. Nhờ vậy "không còn ở Đà Nẵng, giờ ở Huế" chỉ giữ Huế; "PM chỉ là câu đùa,
       nghề vẫn là backend engineer" chỉ giữ backend engineer.
    4. Trong cùng một message, mệnh đề sau thắng mệnh đề trước (thứ tự = thời gian).
    """

    facts: dict[str, str] = {}
    for sentence in split_sentences(message or ""):
        if _is_question(sentence):
            continue

        for clause in _clauses(sentence):
            if _NOISE_MARKERS.search(clause):
                continue
            if location := _extract_location(clause):
                facts["location"] = location
            if profession := _extract_profession(clause):
                facts["profession"] = profession
            if name_match := _NAME_CUE.search(clause):
                if name := _capitalized_run(clause[name_match.end():]):
                    facts["name"] = name

        # Các fact dạng sở thích lấy trên cả câu (không cần lọc phủ định chặt như trên).
        if not re.search(r"(?<!\w)(?:không thích|chỉ là|đùa)(?!\w)", sentence, re.IGNORECASE):
            for pattern, key in ((_DRINK, "favorite_drink"), (_FOOD, "favorite_food")):
                if match := pattern.search(sentence):
                    if value := _clean_value(match.group(1), max_words=6):
                        facts[key] = value
            if match := _PET.search(sentence):
                if value := _clean_value(match.group(1), max_words=5):
                    facts["pet"] = value
            if match := _INTEREST.search(sentence):
                if value := _interest_value(match.group(1)):
                    facts["interests"] = value

        if _STYLE_TOPIC.search(sentence) and _STYLE_PREF.search(sentence) and _STYLE_DESCRIPTOR.search(sentence):
            # Lấy từ mệnh đề đầu tiên nói về cách trả lời trở đi, bỏ phần mở đầu không liên quan.
            start = next((sentence.find(c) for c in _clauses(sentence) if _STYLE_TOPIC.search(c)), 0)
            facts["response_style"] = _clean_value(sentence[max(start, 0):].rstrip(".!"), max_words=25)

    return facts


# ---------------------------------------------------------------------------
# Offline response (dùng chung cho Baseline và Advanced để so sánh công bằng)
# ---------------------------------------------------------------------------

# Field nào được hỏi → nhận diện bằng từ khóa trong câu hỏi. Thứ tự = thứ tự in ra.
_ASK_PATTERNS: dict[str, re.Pattern[str]] = {
    "name": re.compile(r"(?<!\w)(?:tên|là ai)(?!\w)", re.IGNORECASE),
    "location": re.compile(r"(?<!\w)(?:ở đâu|nơi ở|sống ở|đang ở|còn ở|ở huế|sống)(?!\w)", re.IGNORECASE),
    "profession": re.compile(r"(?<!\w)(?:nghề|làm gì|công việc)(?!\w)", re.IGNORECASE),
    "response_style": re.compile(r"(?<!\w)(?:style|kiểu trả lời|cách trả lời|trả lời như thế nào|trả lời mình thích)(?!\w)", re.IGNORECASE),
    "interests": re.compile(r"(?<!\w)(?:quan tâm|sở thích|là ai)(?!\w)", re.IGNORECASE),
    "favorite_drink": re.compile(r"(?<!\w)(?:đồ uống|thức uống|uống gì)(?!\w)", re.IGNORECASE),
    "favorite_food": re.compile(r"(?<!\w)(?:món ăn|ăn gì|món yêu thích)(?!\w)", re.IGNORECASE),
    "pet": re.compile(r"(?<!\w)(?:nuôi|thú cưng|con gì)(?!\w)", re.IGNORECASE),
}
_SUMMARY_REQUEST = re.compile(r"(?<!\w)(?:tóm tắt|mô tả|là ai)(?!\w)", re.IGNORECASE)
_QUESTION_CUE = re.compile(r"\?|(?<!\w)(?:gì|đâu|nào|không|nhắc lại|là ai|tóm tắt|mô tả)(?!\w)", re.IGNORECASE)


def requested_fields(message: str) -> list[str]:
    """Các field mà câu hỏi đang hỏi tới (rỗng nếu không phải câu hỏi về hồ sơ)."""

    text = normalize_text(message)
    if not _QUESTION_CUE.search(text):
        return []
    fields = [key for key, pattern in _ASK_PATTERNS.items() if pattern.search(text)]
    if _SUMMARY_REQUEST.search(text):
        fields += [k for k in ("name", "profession", "interests") if k not in fields]
    return fields


def answer_from_facts(facts: dict[str, str], message: str) -> str:
    """Sinh câu trả lời xác định từ `facts`.

    - Câu hỏi về hồ sơ → liệt kê đúng các field được hỏi, chỉ dùng giá trị HIỆN TẠI
      (không bao giờ nhắc giá trị cũ đã bị đính chính); field chưa biết thì nói rõ là chưa biết.
    - Câu khác → xác nhận ngắn.
    Không lặp lại câu hỏi của người dùng, để tránh vô tình chứa giá trị nhiễu (vd "Hà Nội").
    """

    fields = requested_fields(message)
    if not fields:
        return "Mình đã ghi nhận. Bạn nói tiếp nhé."

    known = [(PROFILE_FIELDS[k], facts[k]) for k in fields if facts.get(k)]
    unknown = [PROFILE_FIELDS[k].lower() for k in fields if not facts.get(k)]
    lines: list[str] = []
    if known:
        lines.append("Theo những gì mình nhớ:")
        lines += [f"- {label}: {value}" for label, value in known]
    if unknown:
        lines.append("Mình chưa có thông tin về: " + ", ".join(unknown) + ".")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Summary + compact memory
# ---------------------------------------------------------------------------

_SNIPPET_WORDS = 10


def _snippet(content: str, max_words: int = _SNIPPET_WORDS) -> str:
    words = normalize_text(content).split()
    text = " ".join(words[:max_words])
    return text + ("…" if len(words) > max_words else "")


def _summary_parts(messages: list[dict[str, str]], max_items: int) -> tuple[dict[str, str], list[str]]:
    """Fact rút từ tin nhắn user (theo thứ tự thời gian) + vài dòng trích ngắn."""

    facts: dict[str, str] = {}
    for message in messages:
        if message.get("role") == "user":
            facts = merge_profile_updates(facts, extract_profile_updates(message.get("content", "")))
    notes = [f"{m.get('role', 'user')}: {_snippet(m.get('content', ''))}" for m in messages]
    return facts, notes[-max_items:]


def _render_summary(facts: dict[str, str], notes: list[str]) -> str:
    lines: list[str] = []
    if facts:
        lines.append("Facts: " + "; ".join(f"{PROFILE_FIELDS[k]}: {v}" for k, v in facts.items() if k in PROFILE_FIELDS))
    if notes:
        lines.append("Earlier: " + " / ".join(notes))
    return "\n".join(lines)


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Summary heuristic: dòng `Facts` (fact ổn định) + dòng `Earlier` (≤ max_items trích đoạn ngắn).

    Kích thước bị chặn trên (không nối nguyên văn), nên summary ngắn hơn phần lịch sử bị thay.
    """

    facts, notes = _summary_parts(messages, max_items)
    return _render_summary(facts, notes)


@dataclass
class CompactMemoryManager:
    """Compact memory cho thread dài.

    - Giữ nguyên văn `keep_messages` tin gần nhất.
    - Khi (summary + messages) vượt `threshold_tokens` và còn tin cũ để nén → chuyển tin cũ vào summary.
    - Summary mới kế thừa fact/trích đoạn của summary trước.
    """

    threshold_tokens: int
    keep_messages: int
    max_summary_items: int = 6
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0, "facts": {}, "notes": []}
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        thread = self._thread(thread_id)
        return estimate_tokens(thread["summary"]) + sum(estimate_tokens(m["content"]) for m in thread["messages"])

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        thread["messages"].append({"role": role, "content": content})
        keep = max(self.keep_messages, 0)
        if self.context_tokens(thread_id) > self.threshold_tokens and len(thread["messages"]) > keep:
            self._compact(thread, keep)

    def _compact(self, thread: dict[str, object], keep: int) -> None:
        messages = thread["messages"]
        cut = len(messages) - keep
        older, recent = messages[:cut], messages[cut:]
        new_facts, new_notes = _summary_parts(older, self.max_summary_items)
        thread["facts"] = merge_profile_updates(thread["facts"], new_facts)
        thread["notes"] = (thread["notes"] + new_notes)[-self.max_summary_items:]
        thread["summary"] = _render_summary(thread["facts"], thread["notes"])
        thread["messages"] = recent
        thread["compactions"] += 1

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self._thread(thread_id)
        return {
            "messages": [dict(m) for m in thread["messages"]],
            "summary": thread["summary"],
            "compactions": thread["compactions"],
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0
