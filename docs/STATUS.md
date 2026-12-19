# Trạng thái 19/12/2026

## Phase 1

| Feature | Kết quả local | Bằng chứng |
|---|---|---|
| F06 | Hoàn thành / Đạt | Cài sạch Python 3.11.14 từ `uv.lock`, 49 test nền tảng, Git protection và quality checks |
| F07 | Hoàn thành / Đạt | 39 test targeted, 92 test offline toàn suite, actionlint và Gitleaks. GitHub Actions remote `NOT_RUN` |
| F08 | Hoàn thành / Đạt | PostgreSQL 17.9 app/test riêng, 3/3 integration, fresh upgrade và rollback/re-upgrade, dữ liệu app giữ qua restart |

Xem [báo cáo Phase 1](PHASE1_ACCEPTANCE.md). RAGFlow local health và xác thực API đã chạy lại đạt. App có DB ở head trả `/ready` 200 cho profile `offline`. `/api/v1/chat` đã xác thực trả 503 cho đến khi có pipeline live.

## Lịch sử P1 bootstrap

| Hạng mục | Trạng thái | Bằng chứng |
|---|---|---|
| P1.1 Python 3.11, uv, API và cấu hình | DONE | Python 3.11.14, 39 package từ `uv.lock`. Uvicorn loopback trả `/health` 200, `/ready` 503, `/openapi.json` 200 |
| P1.1 Thiết lập an toàn | DONE | Auth bearer/Argon2id, UTC và TTL, từ chối session thiếu hoặc hết hạn, redaction và Git ignore được test |
| P1.1 Scope và RAGFlow contract | DONE | MockTransport xác minh allowlist kép, schema và metadata, từ chối raw ngoài scope trước model. Contract tham chiếu v1.1.0 |
| P1.1 Chat/grounding | DONE trong fixture | E2E tạo citation từ evidence được kiểm tra, bỏ kết quả khi epoch hoặc session đổi giữa luồng. App dev trả 503 cho chat đã xác thực |
| P1.2 Migration và DB integration | DONE | PostgreSQL 17.9 native trong database test loopback mới. Upgrade, schema drift, FK/unique, immutable version/mapping, seed, expiry/revoke, downgrade |
| P1.2 Dataset v1 và seed | DONE | 48 tài liệu khớp SHA-256, 27 PDF, 21 DOCX, 15 luật và 33 chính sách giả lập. 336 quyết định, 276 allow và 60 deny, kiểm tra ở scope builder và PostgreSQL với mapping giả lập |
| P1.2 Tài khoản test | DONE | CLI tạo bảy username theo persona và mật khẩu ngẫu nhiên khi chạy tương tác. Tài khoản trong phiên kiểm thử chỉ tồn tại tại DB test |
| P1.2 Kế thừa BO-02 | DONE | Audit read-only theo commit, quyết định PORT/ADAPT/DROP trong BUILD_PHASE_REUSE |
| Smoke đánh giá | DONE | 4/4 synthetic smoke. Hit@5, MRR, correctness, hallucination, latency benchmark, cost và judge agreement đều N/A |
| GitHub Actions | NOT_RUN | Workflow offline với PostgreSQL service đã viết. Kiểm tra tương đương thực hiện local |
| P0 RAGFlow | DONE | F01–F05 đã nghiệm thu. Xem [báo cáo Phase 0](PHASE0_ACCEPTANCE.md) |
| P2–P5 | NOT_RUN | Cần ingest pilot, duyệt pháp lý, kết quả 60 denial live và gate judge-QC theo từng mốc |

## Lệnh và kết quả của lần bootstrap

| Lệnh | Kết quả |
|---|---|
| `uv sync --locked --offline` | PASS, audit 39 package từ cache local |
| `python -m pytest tests/test_domain.py tests/test_contract.py tests/test_api.py tests/test_dataset_oracle.py -q` | PASS, 60/60 |
| `python -m pytest -q -m integration --junitxml=artifacts/local/integration.xml` | PASS, 2/2, bỏ chọn 60 unit/contract/E2E |
| `python -m pytest -q -m "not live" --junitxml=artifacts/local/offline.xml` | PASS, 62/62, 0 lỗi, 0 skip |
| `ruff check .`, `ruff format --check .`, `mypy` | PASS, 26 file Python đã kiểm tra |
| `python -m alembic upgrade head --sql` | PASS, DDL trong `artifacts/local/migration.sql` |
| `docker compose -f compose.app.yml config --quiet` | PASS, phân tích cấu hình Compose offline |
| `python -m scripts.validate_manifest --dry-run` | PASS, 48 file và 336 cặp. SHA-256 tổng hợp metadata `df3802e62eeddd22260d189ddd4e5b311b928f3e94e30b0444e7e5775c00dddb` |
| `python -m scripts.seed_personas --dry-run` | PASS, 7 persona và 336 dòng ACL |
| `python -m scripts.doctor` | PASS ở chế độ kiểm kê offline. DB probe và RAGFlow health probe là NOT_RUN |
| `python -m scripts.eval_run` | PASS, 4 đã chạy, 4 đạt, 0 lỗi, 0 thiếu |

Khi test trên PostgreSQL thật, lần chạy đầu phát hiện SQL `DEFAULT 0` không hợp lệ cho cột Boolean. Migration dùng mặc định Boolean đúng kiểu ở lần chạy xác nhận. PostgreSQL kiểm thử được dừng sau khi hoàn tất.

Dataset gốc được giữ tại ổ E. Bản local ở `data/local/VibeCoding_Dataset_48_Tai_lieu_v1/` gồm kho tri thức, manifest, matrix, danh sách persona, metadata luật và hướng dẫn gốc. QA, master, holdout và file phụ lục nằm ngoài bản sao. Không có upload vào RAGFlow. Tệp corpus và chứng cứ chạy local đều bị Git ignore.

Inventory ban đầu dùng Windows 11 Home, WSL2 và Git 2.49.0. RAM khả dụng cho hệ điều hành khoảng 15,7 GiB, trống khoảng 2,4 GiB tại lúc đo. Ổ E trống khoảng 143 GiB. Dùng bộ nhị phân PostgreSQL local để chạy integration trong phạm vi P1.

RAGFlow v1.1.0 đang chạy loopback tại `127.0.0.1:8088`. Smoke canary F05 giữ đúng document và giữ dữ liệu qua restart. Các test ACL P1 cung cấp chứng cứ cho scope builder và DB với fixture. Gate 0 vi phạm phân quyền khi chạy thực tế và gate judge-QC từ 85% cần các bộ test live và QC độc lập.
