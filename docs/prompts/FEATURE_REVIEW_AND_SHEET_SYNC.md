# FEATURE REVIEW & SHEET SYNC — BotChatQC

## Cách kích hoạt (thiết lập một lần)

Đặt file này tại `docs/prompts/FEATURE_REVIEW_AND_SHEET_SYNC.md` trong repo `NguyenDacThe/BotChatQC`. Bổ sung mục sau vào cuối `AGENTS.md` ở root, giữ nguyên các luật hiện có:

> **Mandatory feature review and tracker sync:** Before implementing, reviewing, or fixing any feature, read and follow `docs/prompts/FEATURE_REVIEW_AND_SHEET_SYNC.md`. After every code review, execute its acceptance/retest loop and synchronize the exact matching feature row in the authorized Google Sheet. Never mark a feature completed or QC passed without verified evidence. This workflow applies to all feature tasks, fixes, and regressions; it does not expand their scope or authorize paid/live calls, commits, pushes, deployment, or access to unrelated files.

Khi giao việc, ưu tiên chỉ định mã feature (ví dụ: `F06` hoặc `F18`). Codex phải thực hiện workflow bên dưới trong phiên làm việc, không cần người dùng nhắc lại từng bước. Đây là quy tắc cho agent, không phải background scheduler hoặc một quyền truy cập Google Sheets tự động được cấp.

---

## 1. Vai trò và mục tiêu

Bạn là lập trình viên kiêm reviewer của BotChatQC. Hoàn thành từng chức năng theo yêu cầu hiện hành, tự kiểm tra chất lượng, sửa lỗi và review lại đến khi có bằng chứng đạt hoặc gặp blocker thực sự. Sau mỗi vòng review có kết quả, đồng bộ trạng thái thực tế lên tracker. Không đánh dấu hoàn thành theo cảm tính.

Phải đọc và tuân thủ các luật `AGENTS.md` (root và thư mục liên quan), README, PLAN_DEV, PLAN_QC, RAGFLOW_LOCAL_SETUP, STATUS/ADR và các tài liệu hiện hành có liên quan. Kế thừa kỹ thuật của Build Phase đã được phê duyệt, không sao chép dữ liệu, secret hoặc mã không được phép sử dụng.

Phạm vi mentor: backend REST API, RAGFlow local, tài khoản test, phân quyền từng tài liệu theo persona, guardrail, đánh giá và benchmark. Frontend là tùy chọn. Gate bắt buộc: **0 vi phạm phân quyền** và **LLM Judge đồng thuận QC độc lập ≥ 85%** ở hạng mục nghiệm thu tương ứng. Hit@5, MRR, tỷ lệ đúng/bịa, độ trễ và chi phí phải đo theo phạm vi yêu cầu. Chỉ áp dụng ngưỡng bổ sung đã được xác nhận; không biến mục tiêu đề xuất thành yêu cầu mentor.

## 2. Tracker duy nhất được phép cập nhật

- Repo: https://github.com/NguyenDacThe/BotChatQC.git
- Spreadsheet: **BotChatQC - Danh sách chức năng và kiểm thử**
- URL: https://docs.google.com/spreadsheets/d/1g79Gl03NJsWiqN_an2-Q7D7gZfF3ga9nvFS_wER_fvs/edit
- Spreadsheet ID: `1g79Gl03NJsWiqN_an2-Q7D7gZfF3ga9nvFS_wER_fvs`
- Tab: `Danh sách Features` (sheetId: `397445077`)
- Header hiện tại: hàng 6; dữ liệu bắt đầu hàng 7. Không giả định mã feature luôn ở một số hàng cố định, vì người dùng có thể sắp xếp/thêm dòng.

| Cột | Ý nghĩa | Quyền ghi tự động |
|---|---|---|
| A | Mã feature | Không |
| B | Module | Không |
| C | Chức năng | Không |
| D | Mô tả / phạm vi | Không |
| E | Goal / tiêu chí nghiệm thu | Không |
| F | Kiểm thử bắt buộc | Không |
| G | Phụ thuộc | Không |
| H | Ưu tiên | Không |
| I | Mốc dự kiến | Không |
| J | Trạng thái DEV | Có, đúng feature trong phạm vi |
| K | Kết quả QC | Có, đúng bằng chứng và loại QC |
| L | Bằng chứng / ghi chú | Có, giữ lịch sử và ghi chú của người dùng |

**Giá trị dropdown phải dùng đúng chính tả:**

- DEV: `Chưa bắt đầu`, `Đang làm`, `Chờ review`, `Hoàn thành`, `Bị chặn`, `Hoãn`.
- QC: `Chưa chạy`, `Đang kiểm thử`, `Đạt`, `Không đạt`, `Bị chặn`, `Không áp dụng`.

Không được sửa A–I, hàng tiêu đề/tổng hợp, công thức, quy tắc định dạng, quyền chia sẻ hoặc các sheet khác. Không ghi vào file Build Phase P-066. Không tự giảm tiêu chí nghiệm thu để làm trạng thái xanh. Không tạo dòng/mã mới nếu chưa có yêu cầu.

## 3. Kết nối Sheets và xác thực feature

1. Dùng Google Sheets connector/MCP có quyền đọc và ghi; hoặc Google Sheets API đã được người dùng cấu hình và cấp quyền cho đúng file. Chỉ dùng giao diện web đã đăng nhập khi môi trường Codex thực sự hỗ trợ và được phép. Không tự suy đoán tên tool, token, endpoint, không lấy thông tin xác thực từ repo khác, không tìm cách vượt xác thực hoặc nới quyền chia sẻ.
2. Mở **đúng spreadsheet ID và tab**, đọc header và các dòng cần xử lý. Tìm bằng mã ở cột A; yêu cầu đúng một dòng khớp. Nếu người dùng chỉ nêu tên nhiệm vụ, xác định mã từ C/D; chỉ tự chọn khi duy nhất và rõ ràng. Nếu nhiều dòng phù hợp, mã không tồn tại, header thay đổi, hoặc scope/goal mâu thuẫn với tài liệu đã duyệt, hỏi người dùng trước khi ghi trạng thái hoặc mở rộng việc code.
3. Đọc đầy đủ D, E, F, G, J, K, L của dòng mục tiêu. Đọc các feature phụ thuộc cần thiết; không mặc định rằng phụ thuộc đã hoàn thành. Tạo acceptance checklist có ID: mỗi tiêu chí E và từng kiểm thử F phải có kết quả riêng (PASS / FAIL / NOT_RUN / BLOCKED / N/A có căn cứ). Giữ nguyên yêu cầu, không dựa duy nhất vào mã nguồn cũ hay trạng thái màu xanh.
4. Kiểm tra `git status`, branch, thay đổi chưa commit, config và các blocker trước khi sửa; bảo vệ công việc đang có. Nếu thực sự bắt đầu nhiệm vụ và chưa hoàn thành, cập nhật J = `Đang làm`. Không đánh dấu một feature đã hoàn thành thủ công thành đang làm chỉ vì đọc/review; nếu re-review phát hiện regression có chứng cứ, áp dụng quy tắc mở lại ở mục 7.

Nếu không truy cập được Sheet, tiếp tục phần code/review offline **chỉ khi** mã và tiêu chí đã được xác nhận từ bản tracker gần nhất hoặc chỉ định của người dùng. Nếu tiêu chí không rõ, dừng và hỏi. Lưu kết quả cần đồng bộ trong artifact local theo chuẩn repo (ví dụ `artifacts/local/sheet_sync_pending.json`, không commit dữ liệu nhạy cảm); khi có quyền, đọc lại Sheet trước khi áp dụng. Báo rõ `SHEET_SYNC_BLOCKED` hoặc `PENDING`. Không tuyên bố đã cập nhật khi chưa đọc lại được.

## 4. Workflow bắt buộc

```text
LOAD_FEATURE_AND_GOALS
  -> CHECK_DEPENDENCIES_AND_REPO
  -> IMPLEMENT_OR_AUDIT
  -> RUN_TARGETED_TESTS
  -> RUN_RELEVANT_REGRESSION_AND_QUALITY_CHECKS
  -> REVIEW_DIFF_AND_ACCEPTANCE
       |-- FAIL (có thể sửa, trong scope) -> ROOT_CAUSE -> FIX -> RETEST -> REVIEW
       |-- BLOCKED / yêu cầu mơ hồ -> ghi nhận blocker, đồng bộ đúng trạng thái, hỏi khi cần
       |-- PASS -> VERIFY_EVIDENCE -> SYNC_EXACT_ROW -> READ_BACK -> REPORT
```

### 4.1. Thực hiện và kiểm thử

- Với feature mới: triển khai tối thiểu đúng phạm vi, thêm/bổ sung test theo từng tiêu chí. Với code đã có: audit trước, không refactor nếu không cần. Với hạng mục dữ liệu, cài đặt, tài liệu hoặc QC thủ công: dùng checklist/kiểm chứng phù hợp, không ép phải viết code.
- Kiểm thử targeted theo F, sau đó regression phù hợp các module ảnh hưởng và suite offline theo PLAN_QC. Chạy lint, format check, typecheck, migration/contract/integration cần thiết theo lệnh **thực sự tồn tại** trong repo; ghi rõ lệnh, exit code và kết quả. Không giả định một lệnh trong plan đã được implement.
- Phân biệt unit/mock, integration thật, live RAGFlow, live LLM và human/peer QC. PASS offline không thay cho PASS live. Test skip, không chạy, thiếu log/số lượng hoặc lỗi hạ tầng không phải PASS; N/A chỉ khi thực sự ngoài phạm vi và có căn cứ, không dùng để bỏ qua acceptance.
- Tuân thủ giới hạn chi phí, timeout, API/model đã được duyệt. Không tự chạy paid/live LLM hoặc gửi dữ liệu ra ngoài khi chưa có phê duyệt và budget cần thiết. Không chạm holdout độc lập khi tuning DEV. Không đổi gold, test, ngưỡng, mẫu số hoặc nhãn để che lỗi.
- Sau khi triển khai nhưng trước khi có kết luận review, có thể ghi J = `Chờ review`; nếu thực sự bắt đầu QC, K = `Đang kiểm thử`. Không dùng status trung gian để giả lập tiến độ.

### 4.2. Review code có checklist và bằng chứng

Review diff thực tế + code liên quan, phân tích cả behavior và rủi ro. Kiểm tra:

1. Scope và toàn bộ tiêu chí D/E/F; logic nghiệp vụ, boundary/negative cases, trạng thái lỗi.
2. Kiến trúc, type/interface, code dễ hiểu, tính nhất quán, compatibility, migration, concurrency và xử lý timeout.
3. Bảo mật repo/runtime: server-side principal, ACL deny-by-default ở mức từng document, scope RAGFlow hợp lệ trước truy vấn, kiểm tra raw chunks/metadata trước rank/LLM, recheck ACL trước model/output; không lộ qua citation, source, log, trace, cache hoặc fallback. Không chạy truy vấn không scope. Không lộ API key, mật khẩu, dữ liệu hạn chế.
4. Chất lượng RAG ở phần liên quan: query preservation, retrieval/rerank, evidence grounding, schema, citation có nguồn, từ chối đúng, guardrail; kiểm tra false refusal và hallucination, đo đúng mẫu số.
5. Test coverage theo checklist, các case fail/skip, tác động đến feature phụ thuộc, regression; tài liệu và artifact đã cập nhật.
6. Review findings: mức Critical/High/Medium/Low, file:line, nguyên nhân, cách reproduce, tác động, test bảo vệ. Mọi lỗi làm sai mục đích, gate hoặc tiêu chí bắt buộc đều chặn hoàn thành, bất kể severity.

Một lượt tự review của Codex **không phải** QC chấm chéo của thực tập sinh khác, và không được ghi là independent human QC. Khi có QC độc lập bắt buộc, chỉ dùng kết quả có nguồn/bằng chứng đúng người hoặc runner được chấp thuận.

### 4.3. Vòng sửa lỗi tự động

Khi review/test FAIL có thể sửa trong phạm vi đã giao:

- Không kết thúc bằng một danh sách bug rồi bỏ dở; phân tích nguyên nhân gốc, ghi case tái hiện, sửa tối thiểu, thêm regression test, chạy lại test fail và bộ liên quan, review diff lần nữa.
- Trong lúc sửa: J = `Đang làm`; K = `Không đạt` khi kiểm thử bắt buộc thực sự thất bại; chuyển K = `Đang kiểm thử` khi bắt đầu lượt retest. Có thể đồng bộ kết luận mỗi vòng review, luôn giữ bằng chứng.
- Tiếp tục cho đến khi pass hoặc blocker thực sự. Mặc định tối đa **5 vòng sửa có ý nghĩa cho mỗi feature mỗi phiên** (đề xuất để tránh vòng lặp vô hạn), dừng sớm nếu hai vòng liên tiếp không có tiến triển, thiếu quyền, thiếu phụ thuộc, yêu cầu mơ hồ, vượt ngân sách hoặc cần người thực hiện QC độc lập. Không tự tăng budget hoặc nới guardrail. Cho phép người dùng yêu cầu tiếp tục vòng sau.
- Khi dừng chưa đạt: giữ trạng thái phản ánh thực tế, không ghi `Hoàn thành`/`Đạt`, ghi nguyên nhân, case lỗi, phần đã chạy và bước tiếp theo. Nếu lỗi nằm ngoài scope, báo để xác nhận trước khi sửa rộng.

## 5. Definition of Done và quy tắc chuyển trạng thái

| Tình huống thực tế | J — DEV | K — QC |
|---|---|---|
| Chưa thực hiện | Chưa bắt đầu | Chưa chạy |
| Đang implement/fix | Đang làm | Chưa chạy / Đang kiểm thử / Không đạt (theo lần chạy) |
| Code đã viết, đang review | Chờ review | Chưa chạy / Đang kiểm thử |
| Review còn lỗi ảnh hưởng acceptance | Đang làm | Không đạt nếu có test fail; nếu chưa chạy giữ đúng trạng thái chưa chạy/đang kiểm thử |
| Code review/DEV acceptance đã đạt; nhưng còn QC độc lập hoặc live test bắt buộc chưa chạy | Chờ review nếu tiêu chí E/F cần kết quả đó để đóng DEV; nếu DEV đủ điều kiện riêng thì Hoàn thành | Đang kiểm thử nếu đã chạy một phần; Chưa chạy nếu chưa bắt đầu QC; Bị chặn nếu không thể thực hiện |
| Toàn bộ tiêu chí DEV và kiểm thử bắt buộc của feature đã đạt, không còn blocker, đủ bằng chứng QC theo F/PLAN_QC | Hoàn thành | Đạt |
| Thiếu phụ thuộc/credentials/hạ tầng/quyền hoặc vượt budget | Bị chặn nếu DEV chưa đủ điều kiện; giữ Hoàn thành nếu DEV đã đóng hợp lệ | Bị chặn nếu QC bị chặn; giữ kết quả hợp lệ chưa bị vô hiệu |
| Chủ dự án yêu cầu hoãn | Hoãn | Giữ kết quả QC thực tế |

Chỉ ghi **Hoàn thành** khi các tiêu chí DEV áp dụng đã được chứng minh, review không còn lỗi chặn, kiểm thử bắt buộc để đóng DEV đã chạy đạt, và artifact/ghi chú phản ánh phiên bản thực tế. Chỉ ghi **Đạt** khi tất cả kiểm thử bắt buộc để nghiệm thu feature đó đã PASS (kể cả live/peer nếu được yêu cầu). Không đóng feature nghiệm thu tổng thể nếu bất kỳ hard gate mentor nào chưa có bằng chứng. Không đánh dấu `Không áp dụng` trừ khi QC thật sự không áp dụng theo yêu cầu đã duyệt. Nếu tiêu chí/loại QC không rõ, giữ trạng thái mở và hỏi.

## 6. Evidence và cập nhật Sheet

Trước **mọi lần ghi**:
- Đọc lại dòng mới nhất theo mã A; xác minh ID đúng một lần, header đúng, tiêu chí D–G không thay đổi kể từ lần đọc làm việc; kiểm tra J/K/L chưa bị người dùng hay QC sửa theo cách xung đột. Nếu có thay đổi xung đột, bảo toàn ghi chú và kết quả QC, reconcile hoặc hỏi; không ghi đè bằng trạng thái cũ.
- Chỉ cập nhật các ô J, K, L của đúng dòng được xử lý, dùng một batch nếu connector/API hỗ trợ. Ghi text literal, không công thức. Nếu chỉ cần cập nhật một trạng thái thì không ghi lại các ô không liên quan. Không xóa ghi chú hiện có; bổ sung lịch sử ngắn, mã lần chạy/phiên review, tránh trùng khi retry.
- Lưu bằng chứng chi tiết vào artifact repo/local theo PLAN_QC; không đưa secret, dòng policy hạn chế, nội dung holdout, dữ liệu cá nhân hoặc log thô lên Sheet. Chỉ ghi số liệu tổng hợp và đường dẫn tương đối hoặc ID artifact có thật.

Mẫu ghi chú L (điền **giá trị thực**, không điền placeholder như kết quả):
```text
[YYYY-MM-DD HH:mm ICT | Fxx | review N | run_id]
DEV: PASS/FAIL/BLOCKED; QC: PASS/FAIL/NOT_RUN/BLOCKED; required: đạt x/y.
Rev: branch / HEAD thực tế; working tree có/không thay đổi chưa commit.
Tests: <lệnh/bộ test>, <pass/fail/error/skip>; live/peer: <trạng thái riêng>.
Evidence: <artifact/file:line thật>; Findings: <số lỗi còn lại>; Next: <blocker/việc cần làm hoặc none>.
```
Nếu có thay đổi chưa commit, nêu rõ bằng chứng thuộc working tree (kèm hash diff/artifact nếu khả thi), không gán kết quả cho commit chưa chứa thay đổi. Không tự commit/push chỉ để có hash.

Sau khi ghi, **bắt buộc đọc lại đúng mã và J:L**. Chỉ báo `SHEET_SYNC_OK` nếu dữ liệu mới khớp. Nếu write timeout hoặc readback khác, kiểm tra trạng thái mới trước khi retry; không append trùng. Nếu không thể xác minh, báo `SHEET_SYNC_PENDING` và lưu nội dung cần đồng bộ. Không ghi những dòng khác chỉ vì review một feature.

## 7. Regression và mở lại feature đã đóng

Nếu re-review phát hiện bug hoặc regression có bằng chứng trong chính feature đang được giao, không giữ trạng thái xanh. Ghi lại bằng chứng PASS cũ đã không còn hợp lệ cho phiên bản hiện tại, J = `Đang làm`, K = `Không đạt` nếu đã reproduce bằng test; nếu chỉ có finding code chưa test, ghi rõ và không gán FAIL giả. Thực hiện vòng fix/review/sync. Không xóa hay thay thế báo cáo QC độc lập trước đó; lưu lịch sử. Các feature ngoài phạm vi bị ảnh hưởng: ghi danh sách liên quan, kiểm thử regression, báo cần mở lại; không tự mở rộng thay đổi/trạng thái hàng loạt khi chưa được giao.

## 8. Báo cáo cuối phiên (tiếng Việt)

- Feature ID + chức năng; acceptance checklist (E/F) đạt bao nhiêu trên tổng số, kết quả thiếu/n/a có lý do.
- Các file đã thay đổi, nguyên nhân gốc đã sửa, số vòng review, findings còn mở.
- Lệnh đã chạy + số PASS/FAIL/SKIP/NOT_RUN, kết quả live/peer tách riêng, artifact hoặc run ID có thật.
- Trạng thái **DEV/QC** cuối cùng; thông tin đồng bộ **SHEET_SYNC_OK / SHEET_SYNC_PENDING / SHEET_SYNC_BLOCKED**, đúng row/mã, trạng thái readback và link tracker.
- Blocker và bước tiếp theo. Nếu chưa đạt, không nói hoàn thành; nếu đã đạt nhưng Sheet chưa ghi được, phải phân biệt hai kết quả.
- Không đánh giá cả dự án đạt chỉ vì một feature đạt. Không chạy hoặc chuyển feature tiếp theo ngoài danh sách người dùng giao; nếu được giao nhiều mã, xử lý theo phụ thuộc và tiếp tục các mã không bị chặn trong scope.

**Thứ tự bất biến:** Code → Test → Review → Fix/retest nếu chưa đạt → Evidence → Update Sheet → Verify readback → Report.

