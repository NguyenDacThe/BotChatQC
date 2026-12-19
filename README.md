# VibeCoding Policy RAG — bộ tài liệu triển khai (v1.0)

## Chạy BotChatQC trên máy local

Repo dùng Python 3.11 và `uv.lock`. Các lệnh dưới đây chạy từ root repo bằng PowerShell hoặc shell có `uv`. `uv` có thể được cài trong môi trường riêng bằng `python -m pip install uv==0.9.18` sau khi tạo và kích hoạt virtualenv riêng cho công cụ. Dùng `uv python install` để lấy phiên bản trong `.python-version`.

```powershell
uv sync --locked
uv run --no-sync python -m scripts.app_db config
uv run --no-sync python -m scripts.app_db start
uv run --no-sync python -m scripts.app_db migrate
uv run --no-sync python -m scripts.app_db serve
```

Các lệnh DB trên dùng Docker Desktop, project `vc-policy-app` và cổng `127.0.0.1:55432`. CLI tạo thông tin kết nối trong `artifacts/local/db/` và chuyển cấu hình cho tiến trình app. Dùng `.env.example` làm mẫu khi cần cấu hình riêng. Giữ tệp thông tin DB cục bộ cùng volume tương ứng.

API mặc định bind `127.0.0.1:8000`. Mở terminal khác để xem liveness, readiness và schema REST.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
Invoke-RestMethod http://127.0.0.1:8000/openapi.json
```

`/ready` trả 200 với profile `offline` khi app kết nối được DB ở Alembic head, 503 khi thiếu DB hoặc sai revision. App chạy ở chế độ offline mặc định. Chế độ live kiểm tra các dependency local và báo 503 khi adapter sinh câu trả lời chưa sẵn sàng.

Đặt kho tri thức và bốn tệp metadata cần cho validator ở `data/local/VibeCoding_Dataset_48_Tai_lieu_v1`, hoặc cấu hình `DATASET_ROOT` trỏ đến bản đã giải nén. Tên thư mục và cấu trúc gốc được giữ nguyên. `data/local/` bị Git ignore. Validator đọc manifest, matrix, persona và metadata nguồn pháp luật tại `02_Quan_ly_du_lieu_KHONG_UPLOAD_RAG`.

```powershell
uv run --no-sync python -m scripts.doctor
uv run --no-sync python -m scripts.validate_manifest --dry-run
uv run --no-sync python -m scripts.seed_personas --dry-run
uv run --no-sync python -m scripts.eval_run
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync python -m pytest -m "not live"
uv run --no-sync python -m alembic upgrade head --sql
```

Để chạy toàn bộ suite với PostgreSQL test riêng ở `127.0.0.1:55433`.

```powershell
uv run --no-sync python -m scripts.app_db start --test
uv run --no-sync python -m scripts.app_db test --test
```

Nếu dùng PostgreSQL test tự quản lý, đặt `TEST_DATABASE_URL` trỏ đến database loopback rỗng tên `vibecoding_test` trên cổng riêng. Alias `VC_TEST_DATABASE_URL` vẫn được hỗ trợ. Integration xác minh Alembic head, schema drift, constraints và rollback. Kết quả đầy đủ ở [nghiệm thu Phase 1](docs/PHASE1_ACCEPTANCE.md).

RAGFlow theo runbook P0. Sau khi cài local, `uv run --no-sync python -m scripts.doctor --live` kiểm tra DB và endpoint health được cấu hình. Xem [runbook P0](docs/RAGFLOW_LOCAL_SETUP.md), [kiến trúc](docs/ARCHITECTURE.md) và [kết quả kiểm chứng](docs/STATUS.md).

Ngày lập 19/12/2026. Chủ đề tài Nguyễn Đắc Thể. Kết quả triển khai và kiểm thử hiện tại nằm trong [STATUS](docs/STATUS.md).

## Bắt đầu theo thứ tự
1. Tạo repo cá nhân mới (ví dụ `E:\VibeCoding-Policy-RAG`). Giải nén bộ này tại root repo; giữ nguyên AGENTS.md, docs/, prompts/.
2. Giải nén dataset v1 đã kiểm tra (48 tài liệu) vào `data/local/VibeCoding_Dataset_v1/` hoặc một thư mục ngoài repo, cấu hình DATASET_ROOT. Không copy bản Word chỉnh sửa vào corpus, không upload management/ground truth. Không commit dữ liệu/repo cũ/secrets.
3. Cài RAGFlow ở thư mục vendor ngoài repo theo docs/RAGFLOW_LOCAL_SETUP.md (P0). Sau khi có local endpoint và model đã verify mới bắt đầu smoke live, không cần dùng RAGFlow Cloud.
4. Mở thư mục repo trong Codex; yêu cầu đọc AGENTS.md, docs và thực thi prompts/BOOTSTRAP_REPO.md (P1). Nếu P0 đang bị chặn do máy/provider, có thể thực hiện P1 offline trước, nhưng không vượt gate live. Prompt bootstrap chỉ tạo skeleton, kiểm thử offline; không tự chạy ingest hoặc tốn tiền.
5. Làm theo docs/PLAN_DEV.md; từng gate có điều kiện, artifact và cách rollback. docs/PLAN_QC.md là chuẩn test, không chỉnh nhãn để nâng điểm. Mentor chưa chốt các ngưỡng ngoài 0 vi phạm phân quyền và >=85% judge-QC.
6. Lưu evidence từng phase và report ngắn hằng ngày; QC chéo tuần 5–6.

## Vai trò
- AGENTS.md: quy tắc bắt buộc của coding agent trong repo, không phải prompt của chatbot.
- docs/RAGFLOW_LOCAL_SETUP.md: Windows/WSL2, Docker Compose, cấu hình model, smoke và recovery.
- docs/PLAN_DEV.md: kiến trúc, contract, tiến độ 6 tuần, task/dependency/acceptance, cách kế thừa BO-02.
- docs/PLAN_QC.md: bộ test nhiều lớp, benchmark, metric, tiêu chí chứng cứ, QC chéo, release.
- prompts/BOOTSTRAP_REPO.md: lệnh cho Codex tạo khung repo có thể chạy và kiểm thử offline.

## Nguồn và giả định
Dataset VibeCoding 48 tài liệu đã được chính chủ kiểm tra nội dung. 15 PDF pháp luật cần rà soát hiệu lực từng điều tại mốc 19/12/2026 trước khi dùng làm ground truth; 33 nội bộ là giả lập. Bảng quyền đề xuất 48 × 7 vẫn cần freeze/duyệt. Kiểm tra package thật trước khi dựa vào số liệu.
Các kỹ thuật được đối chiếu ở Build Phase có dấu vết commit và phạm vi tái sử dụng trong [BUILD_PHASE_REUSE](docs/BUILD_PHASE_REUSE.md).
RAGFlow v1.1.0 là release ổn định được trang chính thức ghi nhận ngày 07/12/2026: https://github.com/infiniflow/ragflow/releases/tag/v1.1.0. API cần đối chiếu đúng bản đang chạy và kiểm chứng thực tế. Có thể dùng xkiro nếu endpoint/model được phép và verify tương thích. Không suy đoán giá/tên model.
