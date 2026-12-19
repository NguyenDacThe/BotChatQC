# Kiến trúc P1

FastAPI nhận session bearer và xác minh người dùng, persona đang hoạt động qua PostgreSQL. Các bản ghi ACL, version, mapping và ngày chính sách được đọc nhất quán trong một truy vấn SQL. Scope chỉ nhận allow rõ ràng ở epoch hiện tại với phiên bản đang kích hoạt và mapping hợp lệ. PostgreSQL giữ bảng quyền. RAGFlow phụ trách parse, chunk và hybrid search ở các phase sau.

```mermaid
flowchart LR
    A[FastAPI và session] --> B[PostgreSQL ACL và epoch]
    B --> C[AuthorizedScope]
    C --> D[RAGFlow scoped retrieval]
    D --> E[Kiểm tra raw chunk và metadata]
    E --> F[Evidence]
    F --> G[Tái kiểm tra quyền]
    G --> H[LLM claim JSON]
    H --> I[Verifier]
    I --> J[Tái kiểm tra quyền]
    J --> K[Phản hồi và citation]
```

P1 chạy sơ đồ trọn luồng bằng fixture được inject vào app test. Gateway kiểm tra HTTP, body code, schema và cặp dataset/document. Version lấy từ registry đã duyệt cho physical ID gắn với duy nhất một version. Nếu payload có version metadata, giá trị phải khớp registry. Profile fixture yêu cầu cả kết quả và metadata tổng hợp nằm trong phạm vi chunk đã xác minh. P0 cần đối chiếu hình dạng, trường metadata và quy ước count trên bản chạy thật. Gateway giữ chặn kết nối retrieval trong P1.

| Ranh giới | Hành vi P1 |
|---|---|
| `GET /health` | 200 cho liveness |
| `GET /ready` | Kiểm tra kết nối DB và revision `0002_phase1`. Trả 200 với profile `offline` khi đạt, 503 khi thiếu DB hoặc sai revision. Fixture inject dùng nhãn `fixture_only`. Profile live kiểm tra thêm health RAGFlow local và trả 503 trong khi adapter sinh câu trả lời chưa sẵn sàng |
| `POST /api/v1/auth/login` | Argon2id, opaque token, hash SHA-256 cùng hạn ngắn trong app DB |
| `GET /api/v1/auth/me`, `POST /api/v1/auth/logout` | Principal từ session đang hoạt động, revoke phiên hiện tại |
| `GET /api/v1/documents` | ID và version từ scope hiện tại |
| `GET /api/v1/documents/{doc_id}/source` | 404 giống nhau cho thiếu quyền và ID lạ. Đường dẫn hợp lệ chưa phục vụ file, trả 503 |
| `POST /api/v1/chat` | Chỉ nhận `question`, yêu cầu session hợp lệ. App dev trả 503 |
| `GET /openapi.json` | Schema REST local |

Tám bucket là `vc-all`, `vc-hr-team`, `vc-hr-manager`, `vc-fin-team`, `vc-fin-manager`, `vc-it-team`, `vc-it-manager` và `vc-director`. App ACL kiểm tra từng tài liệu, kể cả DIRECTOR. Seed chỉ staging metadata và matrix. Các tài liệu thiếu trạng thái xuất bản và mapping bị loại khỏi scope. Cache tắt, phản hồi không streaming, không export raw ranking, prompt hay trace.

`main.py` lắp app, quản lý lifespan, xử lý lỗi và inject repository theo request. `domain.py` giữ value object và invariant bằng thư viện chuẩn. `security.py` khai báo port xác thực, `chat.py` và `llm.py` khai báo contract hội thoại và model. `db.py` quản lý session async và truy vấn quyền. `ragflow.py` giữ HTTP contract theo scope. `config.py` kiểm tra cấu hình khi khởi tạo, `readiness.py` dùng lại probe cho API và doctor.

PostgreSQL app và integration dùng hai Compose project và volume riêng. Các transaction của repository có vòng đời xác định trong session theo request. Alembic quản lý schema. RAGFlow tiếp tục dùng các dịch vụ lưu trữ trong project của nó. `request_trace` và `eval_runs` dành cho metadata kỹ thuật có giới hạn. Phase 1 chưa bật việc ghi trace hoặc kết quả đánh giá tự động vào DB.

P0 cần health, model embedding tiếng Việt, canary lọc trong cùng dataset và giữa dataset, cùng mẫu response đã redact. P2 xác minh parser, embedding, version/provenance và hiệu lực của từng điều khoản trước kích hoạt. P3 cần giao dịch cập nhật epoch/mapping và cơ chế phối hợp revocation với provider dispatch. Sau khi gửi request sang provider, việc thu hồi quyền chỉ có thể ngăn các lần gửi kế tiếp và chặn phản hồi còn trong hệ thống. Test race P1 chứng minh app fixture chặn kết quả cũ trước model và trước khi trả lời. P3 vẫn cần chứng cứ live và chiến lược khóa hoặc lease.
