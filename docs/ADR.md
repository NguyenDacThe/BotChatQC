# ADR P1

## 001 — Python, DB và ranh giới network

Dùng Python 3.11, uv lock đa nền tảng và mypy strict. SQLAlchemy Core async giữ SQL truy vấn scope dễ đọc và Alembic giữ schema có thể kiểm tra drift. Compose ghim PostgreSQL 17.9 và bind loopback. Kiểm tra DB tích hợp chỉ nhận database riêng `vibecoding_test` rỗng trên loopback. App live vẫn bị chặn trong P1 dù có cấu hình đủ. Doctor chỉ gọi DB và endpoint health loopback nếu truyền `--live`. OpenAPI JSON có sẵn cho client local.

Migration khóa các trường định danh của version và mapping. Trạng thái hoạt động và con trỏ version hiện hành có thể đổi riêng. P1 ghi trace rút gọn vào log và kết quả smoke vào stdout. Việc lưu run manifest và trace có dữ liệu là công việc các phase sau.

## 002 — Registry và contract RAGFlow

Contract được đối chiếu theo tài liệu HTTP v1.1.0. Dùng cả `dataset_ids` và `document_ids` mỗi lần retrieval, tắt knowledge compilation, graph và highlights. Kiểm tra schema trước khi trả bất kỳ chunk nào. Tên nguồn ở raw metadata phải trùng registry, aggregation phải tham chiếu chunk trong scope. P0 cần thu mẫu response thực tế để xác nhận tương thích, đặc biệt với metadata bổ sung, pagination, lượng chunk và version. [HTTP API v1.1.0](https://ragflow.io/docs/v1.1.0/http_api_reference#retrieve-chunks)

## 003 — Dataset được cung cấp trên ổ E

Đường dẫn mặc định là `data/local/VibeCoding_Dataset_48_Tai_lieu_v1`. Dùng schema CSV đã quan sát từ gói thật, bao gồm `COM-01` đến `COM-06` và đường dẫn tương đối trong cột `filename`. Pháp luật dùng `source_page`, `pdf_url` và metadata nguồn để kiểm tra khớp cấu trúc. Metadata của ba văn bản hợp nhất có ngày hiệu lực chưa xác định ở mức văn bản. Chỉ giữ entry metadata `HR-06-APP` tham chiếu ngoài corpus, không sao chép file phụ lục. Seed import ACL ở dạng staging, P2 mới tạo version/mapping sau duyệt. Mốc policy mặc định là 19/12/2026 theo kế hoạch.

## 004 — Triển khai local và model smoke Phase 0

Giữ checkout RAGFlow v1.1.0 bên cạnh App repo. Compose render riêng pin digest Linux amd64 và chờ MySQL, Elasticsearch, Silo, Kvrocks, NATS healthy trước API. Publish duy nhất web loopback ở port 8088. Đã verify stop/start giữ volumes, dataset, document và chunk. RAGFlow v1.1.0 trả dependency object ở healthz và envelope có `code` ở REST datasets/retrieval.

Chủ dự án duyệt OpenAI trực tiếp cho `gpt-6-luna` và `text-embedding-3-small` dùng chung key, trần smoke 0,01 USD. Chiều embedding 1536 được xác nhận trực tiếp và qua instance RAGFlow. Scope canary của F05 áp dụng cho ba tài liệu tổng hợp. Các đặc điểm payload thực tế lưu ở `artifacts/local/phase0/f05-contract-snapshot.json` để dùng khi phát triển gateway runtime.

## 005 — PostgreSQL cô lập và readiness theo profile

Ứng dụng giữ schema DB nghiệp vụ trên PostgreSQL 17.9. Docker Desktop chạy `vc-policy-app` ở cổng 55432 và `vc-policy-test` ở cổng 55433 trên loopback, với volume và mật khẩu riêng. Job CI dùng PostgreSQL service tạm và yêu cầu toàn bộ integration chạy. Guard pytest chặn socket/DNS ngoài endpoint DB test đã xác minh. Trên Windows, socketpair nội bộ của event loop được tạo qua loopback trong phạm vi lời gọi đó.

Giữ revision `0001_p1` và nối thêm `0002_phase1`. Dữ liệu phiên/tài khoản cũ nhận timestamp khởi tạo theo thời điểm migration. Hai fingerprint parser và embedding có thể cùng NULL để giữ phiên bản cũ, hoặc cùng có giá trị SHA-256 bất biến. Fingerprint cấu hình tổng hợp tiếp tục tham gia khóa unique với logical ID và source hash. `request_trace` và `eval_runs` chỉ chứa metadata có giới hạn. Chi phí chưa biết giữ NULL. Ghi trace và lưu kết quả đánh giá tự động sẽ được triển khai theo kế hoạch sau.

App khởi động offline theo mặc định. Readiness kiểm tra kết nối và revision thực của DB. Profile live kiểm tra thêm health RAGFlow local và giữ trạng thái unavailable khi chưa có adapter sinh câu trả lời. Budget smoke của Phase 0 là cấu hình riêng. Quyết định và bằng chứng kiểm thử được ghi trong [nghiệm thu Phase 1](PHASE1_ACCEPTANCE.md).
