# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Phan Đào Minh Quân
- MSSV: 2A202603971
- Repo: https://github.com/Shirou191/K5-L3B-Track3-DAY18-PhanDaoMinhQuan-2A202603971-MemorySystems4Agent
- Commit code đã chạy để tạo log: `599f146` (log được commit ở `d427cb3`)
- Môi trường: Windows 11, Python 3.14.0, pytest 9.1.1, chạy offline (`LAB_FORCE_OFFLINE=1`, không API key)

Lệnh tái hiện từ root repo:

```bash
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q   # 27 passed
python lab/tools/test_lab.py lab/tests/student -q      # 15 passed
PYTHONIOENCODING=utf-8 python lab/src/benchmark.py
```

Trên Windows cần `PYTHONIOENCODING=utf-8` để console in được tiếng Việt khi chạy benchmark.

## Thiết kế CP1–CP3

### Ba lớp memory

| Lớp | Nơi lưu | Vai trò |
|---|---|---|
| Short-term (within-session) | `CompactMemoryManager.state[...]["messages"]` | Giữ nguyên văn `keep_messages` tin gần nhất của thread |
| Compact summary | `CompactMemoryManager.state[...]["summary"]` | Nén phần lịch sử cũ khi context vượt ngưỡng |
| Persistent profile | `state/profiles/<slug>-<hash8>/User.md` | Fact ổn định của từng user, nằm trên đĩa nên còn sau khi tạo instance mới |

Baseline ([agent_baseline.py](../../lab/src/agent_baseline.py)) chỉ có lớp thứ nhất và không bao giờ nén. Lịch sử được lưu theo `thread_id`, nên thread mới luôn bắt đầu trắng dù cùng `user_id`.

### Estimator ([`estimate_tokens`](../../lab/src/memory_store.py))

Công thức: `ceil(len(text) / 4)`, tính sau khi chuẩn hóa NFC và bỏ khoảng trắng hai đầu. Chuỗi rỗng trả 0. Chuẩn hóa NFC là cần thiết vì cùng một chữ có dấu (ví dụ "ế") có thể được lưu thành 1 hoặc 2 code point tùy cách gõ. Cả hai agent và benchmark đều dùng chung hàm này.

### Hồ sơ `User.md` ([`UserProfileStore`](../../lab/src/memory_store.py))

- **Bảo vệ đường dẫn:** `path_for` từ chối ID rỗng, chứa `/`, `\`, `:` hoặc bằng `.`/`..` bằng `ValueError`. Sau đó code còn kiểm tra lại đường dẫn cuối cùng có nằm trong root không.
- **Không trùng file giữa hai user:** tên thư mục là `slug` cộng 8 ký tự SHA-256 của ID gốc. Nhờ vậy `Hoa` và `hoa` vẫn là hai file khác nhau, kể cả trên hệ thống file không phân biệt hoa thường như Windows.
- **Định dạng:** markdown dạng `- **Nhãn** (field): giá trị`, có thể parse lại được. Nội dung không theo schema (ví dụ người dùng tự sửa tay) được giữ lại dưới mục `## Notes` khi agent cập nhật hồ sơ.
- **Gộp fact (`merge_profile_updates`):**
  - Field đơn (tên, nơi ở, nghề, đồ uống, món ăn, thú cưng): giá trị mới **ghi đè** giá trị cũ. Đây chính là cơ chế correction.
  - Field nhiều giá trị (`response_style`, `interests`): tích lũy, bỏ trùng, chỉ giữ 3–4 mục mới nhất.

### Trích fact, correction và nhiễu ([`extract_profile_updates`](../../lab/src/memory_store.py))

1. Tách câu bằng `split_sentences`, bỏ câu hỏi (kết thúc bằng `?`).
2. Tách mỗi câu thành **mệnh đề** theo dấu câu và các liên từ đối lập: *nhưng, chứ, dù, mặc dù*.
3. Mệnh đề có tín hiệu nhiễu, phủ định hoặc giả định thì **không được dùng** cho nơi ở, nghề và tên. Các tín hiệu gồm: *không còn, không phải, chỉ là, đùa, đi họp, công tác, du lịch, lúc đầu, trước đó, trước đây, nếu, đừng, cũ…*
4. Mệnh đề sau thắng mệnh đề trước. Trong một mệnh đề có nhiều địa danh thì lấy địa danh cuối, ví dụ "từ Huế **sang Đà Nẵng**".

Ví dụ: câu "Mình không còn ở Đà Nẵng, giờ mình chuyển sang sống ở Huế" tách thành 2 mệnh đề. Mệnh đề 1 bị bỏ vì có "không còn", mệnh đề 2 cho ra `location = Huế`. Câu "Product manager chỉ là câu đùa, nghề của mình vẫn là backend engineer" chỉ giữ `backend engineer`.

### Compact ([`CompactMemoryManager`](../../lab/src/memory_store.py))

- **Điều kiện kích hoạt:** `estimate(summary) + Σ estimate(messages) > threshold_tokens` **và** số message lớn hơn `keep_messages`. Ngưỡng chỉ là điều kiện kích hoạt, không phải trần tuyệt đối.
- **Khi compact:** phần cũ được chuyển thành 2 dòng:
  - `Facts:` fact ổn định, gộp tiếp vào fact của các lần nén trước.
  - `Earlier:` tối đa 6 trích đoạn, mỗi đoạn 10 từ.
- Vì độ dài summary bị chặn trên, summary thực sự ngắn hơn phần bị thay. Trên dữ liệu stress: 2.322 token lịch sử còn khoảng 224 token summary, mà vẫn giữ tên, nơi ở mới và nghề.
- Counter `compactions` tính riêng cho từng thread, chỉ tăng khi thực sự có message cũ được nén.

### Advanced agent ([agent_advanced.py](../../lab/src/agent_advanced.py))

Mỗi lượt chạy theo thứ tự:

```
extract_profile_updates → upsert vào User.md → compact.append(user)
→ đo prompt = User.md + summary + recent (message hiện tại đã nằm trong recent, chỉ đếm 1 lần)
→ answer_from_facts(fact đọc từ User.md) → compact.append(assistant) → cộng counter
```

- Compact memory được khóa theo `(user_id, thread_id)`, nên hai user dùng trùng tên thread không đọc lẫn lịch sử của nhau.
- **Hai agent dùng chung `answer_from_facts`.** Baseline lấy fact từ lịch sử của thread hiện tại, Advanced lấy từ `User.md`. Nhờ vậy chênh lệch trong benchmark chỉ đến từ thiết kế bộ nhớ.
- Câu trả lời chỉ dùng giá trị hiện tại và không lặp lại câu hỏi, để không vô tình chứa giá trị nhiễu như "Hà Nội".

## Hai bảng benchmark CP4

Nguồn: [lab/results/benchmark.txt](../../lab/results/benchmark.txt). Cấu hình compact: threshold = 600 token, keep = 4 message.

**Standard**: 10 conversation, 101 lượt, 14 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2,928 | 12,800 | 0.000 | 0.00 | 0 | 0 |
| Advanced | 3,275 | 30,546 | 1.000 | 4.71 | 765 | 0 |

**Long-Context Stress**: 1 conversation, 16 lượt, 3 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2,931 | 23,856 | 0.000 | 0.00 | 0 | 0 |
| Advanced | 3,093 | 10,577 | 1.000 | 4.33 | 770 | 16 |

### Cách đo

- **Recall:** chuẩn hóa NFC và `casefold()` cho cả câu trả lời lẫn chuỗi kỳ vọng. Chấm 1 nếu đủ mọi chuỗi, 0.5 nếu có một phần, 0 nếu không có; `expected` rỗng thì được 0. Agent chỉ nhận chuỗi câu hỏi, `expected_contains` chỉ dùng trong hàm chấm.
- **Response quality (0–5)** = `3 × recall_points` + 1 nếu có ý đúng **và** trình bày dạng bullet hoặc nhiều dòng + 1 nếu có ý đúng **và** ≤ 60 từ. Hai điểm phụ chỉ tính khi có ít nhất một ý đúng, để câu trả lời kiểu "không biết" ngắn gọn không được điểm trình bày. Đây là heuristic offline, không phải đánh giá ngữ nghĩa của model thật.
- **Agent tokens only:** cộng `estimate(user) + estimate(response)` của mọi lượt, gồm cả lượt recall.
- **Prompt tokens processed:** cộng context thực sự dùng ở mọi lượt. Baseline tính toàn bộ lịch sử thread; Advanced tính `User.md` + summary + recent.
- **Memory growth:** tổng kích thước `User.md` của các user trong suite, lấy sau trừ trước.
- **Compactions:** cộng qua mọi thread của suite, gồm cả thread recall.
- **Giao thức:** mỗi conversation dùng một thread `<id>::train`. Ngay sau đó, mỗi câu recall dùng một thread mới `<id>::recall-i`. Mỗi agent trong mỗi suite chạy với một `TemporaryDirectory` riêng (tạo bằng `dataclasses.replace(config, state_dir=...)`), và thư mục này tự xóa khi chạy xong.
- **Tính lặp lại:** benchmark chạy hai lần cho output giống hệt nhau (đã so bằng `diff`).

## Phân tích và test CP5

### Recall qua instance mới

Baseline được 0.000 ở cả hai bộ vì mọi câu recall đều hỏi ở thread mới, mà Baseline không có gì trên đĩa. Advanced được 1.000 vì fact được ghi vào `User.md` và đọc lại từ đĩa mỗi lượt. Test autograder `test_advanced_recalls_after_instance_restart` và test cá nhân `test_cross_session_recall` tạo instance mới rồi hỏi ở thread mới để chứng minh điều này.

### Vì sao Advanced tốn prompt hơn ở hội thoại ngắn

Ở bộ Standard, prompt của Advanced gấp khoảng **2,4 lần** Baseline (30.546 so với 12.800). Nguyên nhân:
- Mỗi conversation chỉ khoảng 10 lượt ngắn, nên tổng context chưa bao giờ chạm ngưỡng 600 token và compact không chạy lần nào.
- Advanced phải nạp `User.md` (khoảng 765 byte, tương đương 190 token) vào **mọi** lượt. Với 115 lượt, riêng phần hồ sơ đã khoảng 20 nghìn token.

Như vậy, memory bền vững có **chi phí cố định cho mỗi lượt**. Với hội thoại ngắn, chi phí này lớn hơn phần lịch sử mà Baseline phải đọc lại.

### Compact thay đổi prompt load ở thread dài

Ở bộ Stress, prompt của Baseline tăng nhanh vì lịch sử ngày càng dài và mỗi lượt lại phải đọc lại toàn bộ. Advanced compact 16 lần, giữ context mỗi lượt ở mức gần như không đổi, nên **giảm khoảng 56% prompt** (10.577 so với 23.856). "Agent tokens only" của hai agent gần bằng nhau, vì chỉ số này chỉ tính nội dung mới của từng lượt và không phụ thuộc vào thiết kế bộ nhớ.

### Memory growth và rủi ro

- `User.md` tăng khoảng 765–770 byte mỗi suite. Phần lớn đến từ `response_style`, vì field này lưu tới 3 câu nguyên văn. Hồ sơ càng lớn thì chi phí prompt cố định càng cao.
- **Rủi ro fact sai:** trước khi sửa, câu "đây là phần **sinh viên** học được nhiều nhất" đã bị trích thành nghề nghiệp và ghi đè "MLOps engineer" (xem mục lỗi bên dưới). Vì field đơn bị ghi đè, một lần trích sai là đủ làm sai recall.
- **Rủi ro summary mất thông tin:** phần `Earlier` chỉ giữ 6 trích đoạn 10 từ, nên chi tiết không phải fact trong profile (ví dụ các con số trong tin tức của bộ stress) sẽ bị mất sau vài lần compact.
- **Giới hạn của so khớp chuỗi:** recall chỉ kiểm tra chuỗi con, không đánh giá câu trả lời có tự nhiên hay hữu ích không. Một câu trả lời có thể chứa đúng chuỗi kỳ vọng nhưng vẫn kèm giá trị cũ sai. Vì vậy test correction kiểm tra thêm cả các chuỗi không được xuất hiện.
- **Recall 1.0 có rủi ro học thuộc dataset:** các rule extraction được chỉnh trong lúc đối chiếu với dataset. Để giảm rủi ro này, test cá nhân có thêm 11 ca extraction ngoài dataset (cộng các test agent dùng tên và địa danh không có trong dataset), dùng tên, địa danh và cách diễn đạt khác.

### Test cá nhân

Nguồn: [lab/tests/student/test_agents.py](../../lab/tests/student/test_agents.py), log ở [pytest-student.txt](../../lab/results/pytest-student.txt) (15 passed) và [pytest-core.txt](../../lab/results/pytest-core.txt) (27 passed).

| Test | Kiểm tra |
|---|---|
| `test_user_markdown_read_write_edit` | Đọc/ghi/sửa đúng một lần; đọc lại bằng instance mới; `hoa` và `Hoa` là hai file khác nhau; chặn `../`; correction ghi đè nhưng giữ ghi chú viết tay |
| `test_compact_trigger` | Compact ≥ 2 lần; giữ đúng recent; summary nhỏ hơn 1/3 phần bị thay mà vẫn giữ tên và nơi ở; thread khác không bị ảnh hưởng |
| `test_cross_session_recall` | Instance mới + thread mới trả về giá trị đã đính chính, không chứa giá trị cũ hay nhiễu; Baseline quên ở thread mới nhưng nhớ ở thread cũ; user khác không thấy hồ sơ |
| `test_compact_reduces_prompt_load_on_long_thread` | Prompt của Advanced nhỏ hơn 1/2 Baseline trên thread 31 lượt; vẫn trả lời đúng sau compact |
| `test_extraction_outside_dataset` (6 ca) | Tên, địa danh, nghề tiếng Anh và tiếng Việt, đồ uống, thú cưng diễn đạt khác dataset |
| `test_questions_and_noise_are_not_saved` (5 ca) | Câu hỏi, đi họp, câu đùa, giả định, "trước đây" không bị ghi thành nơi ở hoặc nghề |

**Kiểm tra test có bắt được lỗi không (mutation testing):** cố tình gây 3 lỗi trong lúc chạy, không sửa code trên đĩa:
1. Tắt lọc nhiễu.
2. Correction kiểu liệt kê cả giá trị cũ lẫn mới.
3. Summary chép nguyên văn.

Cả 3 đều làm test cá nhân fail. Lần đầu, lỗi 3 lọt qua vì điều kiện "summary ngắn hơn phần bị thay" quá lỏng; sau khi siết thành "nhỏ hơn 1/3" thì test bắt được.

### Lỗi đã tìm được và cách sửa

- **Lỗi:** chạy toàn bộ dataset qua extraction cho thấy câu "Mình nghĩ đây là phần sinh viên học được nhiều nhất từ lab" (conv-10) bị trích thành `profession = "sinh viên học được"`, ghi đè "MLOps engineer". Lỗi này làm sai recall câu tổng hợp cuối cùng.
- **Nguyên nhân:** regex nghề tiếng Việt khớp ở bất kỳ vị trí nào trong câu.
- **Cách sửa:** chỉ nhận nghề tiếng Việt khi đứng ngay sau "là", "làm" hoặc "nghề".
- **Kiểm lại:** chạy lại toàn bộ dataset thì profile cuối giữ đúng "MLOps engineer"; ca "Tôi là giáo viên tiếng Anh" và "Tôi là kế toán cho một công ty logistics" trong test cá nhân đều đúng.

Các lỗi khác đã sửa: chữ "thích" trong "yêu thích" và "giải thích" bị trích nhầm thành sở thích; `upsert_facts` từng xóa nội dung viết tay trong `User.md`.

[BẠN TỰ VIẾT: chọn ít nhất một lỗi ở trên và giải thích bằng lời của bạn vì sao nó xảy ra. Nếu trong lúc đọc code hoặc thử nghiệm bạn tìm thêm được lỗi nào, ghi vào đây.]

## Bonus và tự đánh giá

Không thực hiện bonus (B1 confidence threshold, B2 memory decay, B3 live mode).

Tự chấm theo [RUBRIC](../../docs/RUBRIC.md). Số test pass không tự động đồng nghĩa với điểm tối đa của từng tiêu chí; điểm cuối cùng do TA quyết định sau khi đọc code và vấn đáp.

| Mã | Tiêu chí | Tự chấm | Bằng chứng / lý do trừ |
|---|---|---:|---|
| C1 | Estimator dùng chung, ổn định | 5/5 | `estimate_tokens` dùng chung cho 2 agent và benchmark; test `cp1` pass |
| C2 | CRUD hồ sơ và đường dẫn | 10/10 | Test CRUD/isolation/path pass; thêm test `hoa`/`Hoa` và `../` |
| C3 | Compact có tác dụng | 14/15 | Giữ recent, summary kế thừa fact, stress giảm khoảng 56% prompt. Trừ 1: phần `Earlier` chỉ giữ trích đoạn ngắn nên mất chi tiết không phải fact |
| C4 | Baseline và counter | 10/10 | Nhớ cùng thread, quên thread mới, không tạo `User.md`; test `cp2` pass |
| C5 | Persistent recall | 15/15 | Đọc lại sau instance mới; prompt gồm profile + summary + recent |
| C6 | Correction, nhiễu, tách user | 9/10 | Correction ghi đè, lọc câu hỏi/đi họp/câu đùa, tách user. Trừ 1: phủ định ngoài danh sách tín hiệu (ví dụ "mình đã rời Đà Nẵng") vẫn có thể lọt; `interests` còn nhiễu |
| C7 | Định nghĩa chỉ số | 10/10 | Recall 0/0.5/1 có NFC + casefold; quality 0–5 có công thức; đủ 6 cột |
| C8 | Giao thức benchmark | 10/10 | Test spy pass; mỗi câu recall một thread mới; state tạm riêng; hai lần chạy giống hệt |
| C9 | Test cá nhân | 5/5 | 4 test cốt lõi + 11 ca ngoài dataset; cả 3 mutation đều bị bắt |
| C10 | Báo cáo và bằng chứng | 8/10 | Đủ hai bảng, trade-off, memory growth, giới hạn, khai báo AI. Trừ 2: phần lớn code và bản nháp kỹ thuật do AI hỗ trợ (đã khai báo) |
| | **Tổng bắt buộc** | **96/100** | |
| | **Bonus** | **0/10** | Không thực hiện B1–B3 |

**Điểm còn yếu:** nhận diện nơi ở phụ thuộc danh sách `KNOWN_LOCATIONS` (chỉ có fallback cho tên riêng viết hoa ngay sau "sống ở"/"đang ở"); extraction dựa trên rule nên sẽ bỏ sót những cách diễn đạt chưa gặp; quality là heuristic hình thức, không đo được độ hữu ích thật của câu trả lời.

## AI, tài liệu tham khảo và khó khăn

**Công cụ AI:** Claude Code (model Claude Opus 5.5) đã hỗ trợ:
- Giải thích đề, contracts và rubric.
- Viết phần lớn code của `memory_store.py`, `agent_baseline.py`, `agent_advanced.py`, `benchmark.py` và `lab/tests/student/test_agents.py`.
- Chạy test, chạy mutation testing, chạy các lệnh tạo log.
- Soạn bản nháp các mục kỹ thuật của báo cáo này (thiết kế, bảng benchmark, cách đo, test).

Mọi số liệu trong báo cáo lấy từ log chạy thật ở commit `599f146`.

**Tài liệu tham khảo:** README, `docs/contracts.md`, `docs/CHECKPOINTS.md`, `docs/RUBRIC.md`, `docs/RULES.md` của repo đề; helper cho sẵn trong `lab/src/vi_text.py`.

Tự kiểm chứng & khó khăn

1. Phân biệt fact thật với nhiễu. Cùng một câu có thể vừa chứa giá trị sai vừa chứa giá trị đúng: "Product manager chỉ là câu đùa, nghề của mình vẫn là backend engineer". Lọc theo cả câu thì mất luôn fact đúng. Cách giải quyết là tách câu thành mệnh đề rồi lọc từng mệnh đề.

2. Correction có nhiều cách nói: "không còn ở…", "chứ không còn…", "từ Huế sang Đà Nẵng", "lúc đầu mình nói… nhưng thực ra…". Mỗi cách cần một tín hiệu khác nhau.