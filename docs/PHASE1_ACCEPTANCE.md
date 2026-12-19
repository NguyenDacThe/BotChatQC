# Nghiệm thu Phase 1 — Repository foundation, config, CI và database

**PHASE_1_COMPLETED** — F06, F07 và F08 đạt nghiệm thu local ngày 19/12/2026. [Bằng chứng kiểm thử](../artifacts/local/phase1/)

## 1. Audit và khoảng trống

Remote `NguyenDacThe/BotChatQC`, nhánh local `main` chưa có HEAD. Không có tệp được stage ở baseline. Các tệp có thể đưa vào Git được chụp riêng trước khi chỉnh sửa để review diff. Baseline có 69 PASS, 0 FAIL, 0 ERROR và 2 SKIP vì thiếu PostgreSQL test. Ruff, format và mypy đạt trên 31 file Python.

| Hạng mục | Đã có | Khoảng trống | Quyết định | Bằng chứng |
|---|---|---|---|---|
| F06 runtime và dependency | FastAPI, Python 3.11, `uv.lock`, app factory, REST fixture | Cần tái lập cài sạch và xác minh ranh giới module | REUSE app factory, port và lockfile. ADAPT kiểu domain, lỗi provider và Git protection | `baseline.xml`, `f06.xml`, `working-tree-review.json` |
| F07 settings và profile | Typed settings, giới hạn cấu hình và logging tối giản | Config DB test, kiểm tra model profile, readiness DB/revision và guard network | ADAPT settings và logging. IMPLEMENT probe dùng chung và guard pytest | `f07.xml`, `app-persistence.json` |
| F07 CI | Workflow offline, Ruff, mypy, Pytest và PostgreSQL service | Cài Python ghim, bắt buộc DB test, timeout/concurrency và xuất báo cáo | ADAPT workflow hiện hữu | actionlint 1.7.12, `offline.xml`, `gitleaks.json` |
| F08 database | Alembic `0001_p1`, schema ACL, phiên và mapping | DB app/test độc lập, session theo request, trace/eval metadata, test thật và persistence | REUSE revision đầu. IMPLEMENT `0002_phase1` và CLI điều khiển hai Compose project | `f08.xml`, `migration.sql`, `app-persistence.json` |

## 2. Kiến trúc và kế thừa Build Phase

Giữ modular monolith theo [kiến trúc P1](ARCHITECTURE.md). Ranh giới gồm FastAPI và lifecycle trong `main.py`, kiểu và invariant trong `domain.py`, port trong `security.py`, `chat.py` và `llm.py`, SQL async trong `db.py` và contract HTTP RAGFlow trong `ragflow.py`. App chỉ lắp adapter fixture khi inject rõ ràng trong profile test. ACL và mapping của app xác định phạm vi trước khi luồng fixture truy xuất.

| Quyết định | Áp dụng |
|---|---|
| PORT | Mẫu typed error, budget và request ID đã đối chiếu với Build Phase. Giữ log UTC gồm request ID, outcome và thời lượng. |
| ADAPT | Dependency injection theo request, PostgreSQL/Alembic, kiểm tra contract bằng fixture, synthetic evaluation xác định trước và CI offline. |
| DROP | Vector index riêng và cấu trúc SaaS nhiều tenant. RAGFlow giữ trách nhiệm parse, chunk, embedding và search. |

Đối chiếu symbol và commit đã có trong [BUILD_PHASE_REUSE](BUILD_PHASE_REUSE.md). Lần Phase 1 này dùng ghi nhận audit sẵn có, giữ P-066 ở ngoài workspace chỉnh sửa.

## 3. PostgreSQL và migration

| Môi trường | Phiên bản | Compose project | Cổng loopback | Database | Volume |
|---|---|---|---|---|---|
| App | 17.9 | `vc-policy-app` | 55432 | `vibecoding` | `vc-policy-app_app_pgdata` |
| Integration | 17.9 | `vc-policy-test` | 55433 | `vibecoding_test` | `vc-policy-test_app_pgdata` |

Image `postgres:17.9-bookworm`, index digest `sha256:47f917f7409eacd22fc5dfb1dee634e1b55cf0c01d1a7eb701be2227a03e0641`. PostgreSQL app báo `TimeZone=UTC` và `0002_phase1`. App và test phân biệt endpoint, database, thông tin đăng nhập và volume. Hai project chỉ bind cổng PostgreSQL trên loopback. CI định nghĩa PostgreSQL service tạm riêng.

| Bảng | Ràng buộc chính |
|---|---|
| `personas`, `users`, `sessions` | PK persona và token hash, username unique, FK và vòng đời phiên. Thời điểm tạo tài khoản/phiên và cập nhật tài khoản được ghi bằng timezone-aware timestamp. |
| `documents`, `document_versions` | FK version về logical document và FK kép buộc current version thuộc đúng document. Unique source hash và config fingerprint theo logical ID. Giới hạn thứ tự hiệu lực, định danh version và fingerprint bất biến. |
| `document_acl`, `policy_state` | PK kép document/persona, ACL tham chiếu đúng document/persona và epoch dương. Một state quản lý epoch, corpus và ngày tham chiếu. |
| `ragflow_mapping`, `ingestion_jobs` | Một mapping cho mỗi version, physical document unique, FK về version. Idempotency key unique, stage hợp lệ, thứ tự thời gian và mã lỗi có giới hạn. |
| `request_trace`, `eval_runs` | Metadata request/run, số lượng, trạng thái, thời lượng, usage, Decimal cost hữu hạn và đường dẫn artifact tương đối. Chi phí chưa biết giữ NULL. |

DB áp dụng khóa, quan hệ và trạng thái hợp lệ. Service quyết định quyền theo principal, ACL epoch, ngày tham chiếu và mapping đang hiệu lực. Việc publish version, cập nhật epoch nguyên tử với pipeline ingest và ghi trace runtime thuộc các feature tiếp theo. Chi tiết quyết định có trong [ADR 005](ADR.md#005--postgresql-cô-lập-và-readiness-theo-profile).

Ba ca integration thật kiểm tra migration từ database rỗng, Alembic drift, FK/unique, transactions, seed idempotent, kiểm tra phiên qua HTTP, và downgrade/re-upgrade giữ được bản ghi ở revision cũ. Ca ma trận dùng metadata tổng hợp với 336 quyết định ACL đối chiếu từ package v1 local. Việc seed test giới hạn trong database rỗng chuyên dụng.

Kiểm chứng persistence dùng tiến trình Uvicorn thật. `/health` và `/openapi.json` giữ HTTP 200. `/ready` chuyển 200 → 503 → 200 khi stop/start đúng project app. Bản ghi tổng hợp được đọc lại qua cùng volume rồi được gỡ. Sáu container đang chạy và năm volume của `vc-ragflow` được đối chiếu trước/sau. [Bằng chứng persistence](../artifacts/local/phase1/app-persistence.json)

## 4. Kết quả và ma trận nghiệm thu

| Suite hoặc cổng kiểm tra | PASS | FAIL | ERROR | SKIP | NOT_RUN | Bằng chứng |
|---|---:|---:|---:|---:|---:|---|
| Baseline offline | 69 | 0 | 0 | 2 | 0 | `baseline.xml` |
| Foundation targeted | 49 | 0 | 0 | 0 | 0 | `f06.xml` |
| Config, contract và Phase 0 regression offline | 39 | 0 | 0 | 0 | 0 | `f07.xml` |
| PostgreSQL integration | 3 | 0 | 0 | 0 | 0 | `f08.xml` |
| Tổng suite offline với DB test | 92 | 0 | 0 | 0 | 0 | `offline.xml` |
| Synthetic evaluation | 4 | 0 | 0 | 0 | 0 | `eval-smoke.json` |
| GitHub Actions remote | 0 | 0 | 0 | 0 | 1 | Working tree local chưa có HEAD |
| Model và scoped retrieval live | — | — | — | — | Ngoài phạm vi | Chỉ lặp lại smoke health/auth RAGFlow local |

Các suite targeted trùng phạm vi với suite tổng. Hai ca từng SKIP, `test_migration_seed_acl_constraints_and_sessions[synthetic]` và `[local-v1]`, đều PASS trong cả targeted lẫn suite tổng. Hai ca cũ giữ assertions về phân quyền, ánh xạ, phiên và các ràng buộc DB.

| Kiểm thử bắt buộc | Kiểm chứng |
|---|---|
| F06-T01–T03 | Venv sạch Python 3.11.14 với 39 package từ `uv.lock`, import các module và tạo app offline |
| F06-T04–T06 | HTTP health 200, validation, domain chỉ import stdlib |
| F06-T07–T10 | Ruff, format và mypy đạt trên 37 file, Git ignore kiểm bằng Git, diff review với snapshot trước Phase 1 |
| F07-T01–T03 | Thiếu và sai config, URL không hợp lệ, precedence env → dotenv → default, profile embedding và mặc định offline dù đã có key |
| F07-T04–T05 | Guard chặn DNS/socket/OpenAI/xkiro/RAGFlow. Test redaction ở exception, repr và request log |
| F07-T06–T08 | Health 200 khi thiếu DB. Readiness 503 khi thiếu DB hoặc revision cũ, 200 với head offline. Profile fixture có nhãn riêng và profile live vẫn 503 khi thiếu adapter sinh câu trả lời |
| F07-T09–T12 | actionlint PASS, CI local-equivalent PASS, Gitleaks không phát hiện secret trên 64 tệp Git-visible, Phase 0 hồi quy offline và local health/auth PASS |
| F08-T01–T04 | Compose app/test riêng, fresh upgrade, Alembic check và downgrade/upgrade test |
| F08-T05–T10 | Foreign key, username/persona/token unique, ACL kép, version sở hữu đúng logical ID, duplicate mapping, seed idempotent |
| F08-T11–T13 | Transaction rollback qua PostgreSQL, lifecycle session qua HTTP, hai ca trước đây SKIP đã PASS |
| F08-T14–T16 | Không truy cập schema lưu trữ RAGFlow, readiness chạy thực tế và fixture tồn tại qua restart app DB |

Local RAGFlow smoke hồi quy đạt HTTP 200 ở health và UI, sáu dependency healthy, xác thực API đúng ở bốn trường hợp valid, invalid, missing và route lạ. [Bằng chứng smoke](../artifacts/local/phase1/ragflow-regression.json)

## 5. Review và tracker

| Feature và vòng | Severity | Tái hiện, nguyên nhân và ảnh hưởng | Sửa và kiểm chứng |
|---|---|---|---|
| F06, 1 vòng | Trung bình | Foundation chưa có kiểm tra tự động cho dependency direction và Git protection. | Thêm import test, kiểm tra AST của domain và `git check-ignore`. 49 PASS. [tests/test_foundation.py:16](../tests/test_foundation.py#L16) |
| F07, vòng 1 | Cao | Chạy targeted trên Windows cho 17 PASS và 21 ERROR ở setup. Guard chặn loopback nội bộ Python dùng để tạo socketpair cho asyncio. | Chỉ cho socketpair nội bộ tạo kết nối loopback trong đúng phạm vi lời gọi. Kiểm tra `sock_connect` ở selector và proactor. `f07-initial.xml`. [tests/conftest.py:85](../tests/conftest.py#L85) |
| F07, vòng 2 | Trung bình | Ca HTTP local cho 1 FAIL, 37 PASS. Guard đã chặn kết nối nhưng AnyIO bọc lỗi qua `ExceptionGroup`. | Test kiểm chính xác `OfflineNetworkError` ở cả hai dạng. `f07-retest1.xml`. [tests/test_configuration.py:81](../tests/test_configuration.py#L81) |
| F07, vòng 3 | Đã xác minh | Kiểm tra lại guard, typed settings và trạng thái live khi probe local thành công. | 39 PASS và kết quả toàn suite; kiểm workflow bằng actionlint. |
| F08, 1 vòng | Trung bình | Review phát hiện healthcheck Unix socket kiểm được PostgreSQL tạm của entrypoint trong lần tạo volume đầu tiên. | Compose và CI dùng TCP loopback. Chạy lại Compose, DB integration, drift và persistence. [compose.app.yml:13](../compose.app.yml#L13) |

`SHEET_SYNC_OK` lúc 17:31 ICT. Ba feature chuyển từ `Chưa bắt đầu / Chưa chạy` sang `Hoàn thành / Đạt`. Đọc lại `A12:L14` trên tab `Danh sách Features` đã xác minh J/K/L, A–I, format và data validation. [Bằng chứng đồng bộ](../artifacts/local/phase1/sheet-sync.json)

## 6. Tái lập

Từ repo root với Docker Desktop chạy Linux containers.

```powershell
uv python install
uv sync --locked
uv run --no-sync python -m scripts.app_db config
uv run --no-sync python -m scripts.app_db start
uv run --no-sync python -m scripts.app_db migrate
uv run --no-sync python -m scripts.app_db serve
```

Chạy trong terminal khác.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
uv run --no-sync python -m scripts.app_db start --test
uv run --no-sync python -m scripts.app_db test --test
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync python -m alembic heads
uv run --no-sync python -m alembic upgrade head --sql
uv run --no-sync python -m scripts.eval_run
```

## 7. Giới hạn

Phase 1 nghiệm thu nền tảng local. Chat xác thực trả 503 vì chưa bật pipeline live. Lần này có 0 lượt gọi model, 0 tài liệu corpus được ingest và 0 tài khoản persona được seed vào runtime. GitHub Actions remote chưa chạy. Hit@5, MRR, correctness, hallucination, latency, cost, gate phân quyền live và judge-QC sẽ có số liệu theo các đợt kiểm thử sau.
