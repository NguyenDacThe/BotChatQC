# Nghiệm thu Phase 0

**PHASE_0_COMPLETED.** F01–F05 có bằng chứng nghiệm thu và đã được đọc lại trên tracker.

Môi trường thực tế ngày 19/12/2026 dùng Windows 11 Home x64 build 26300, i5-12500H 12 core/16 thread, RAM vật lý 16,87 GB và RTX 3050 Laptop 4 GiB. Docker Desktop 4.99.0 chạy Linux Engine 29.9.3 qua WSL2 với 16 CPU và 7,61 GiB RAM. Compose 5.7.0, Python 3.11.14 và Git 2.49.0. Docker lưu VHDX trên E: với khoảng 142 GiB trống lúc kiểm kê. Kernel `vm.max_map_count` = 262144. Tài nguyên Docker thấp hơn cấu hình khởi điểm upstream gợi ý. Mức sử dụng lúc kiểm tra idle khoảng 2,4 GiB cho sáu dịch vụ, đủ cho smoke đã chạy. [Quickstart RAGFlow v1.1.0](https://ragflow.io/docs/v1.1.0/)

## Phiên bản và cấu hình

- RAGFlow `v1.1.0`, commit `43ee1ef65c11b15f6979c7a487fed7cc47a3da98`. Digest image Linux amd64 `sha256:e469f9b718d006ca22c92cb8dc6e030a60ca59896411c697797c8d09ffd80b47`.
- Compose `vc-ragflow` nằm ở `E:\Repos\BotChatQC-ragflow-local`. Chỉ publish `127.0.0.1:8088`. Lớp cấu hình local giới hạn Elasticsearch 8.11.3 ở 2 GiB và chờ cả năm dependency healthy. Runtime dùng MySQL, Silo, Kvrocks và NATS theo release. Mật khẩu dependency được tạo riêng.
- OpenAI dùng chung một key cục bộ cho `gpt-6-luna` và `text-embedding-3-small`, base URL `https://api.openai.com/v1`. Instance RAGFlow là `vc-phase0`. Embedding trực tiếp và qua RAGFlow đều trả 1536 phần tử hữu hạn. [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small)
- Trần được phê duyệt là 0,01 USD. Smoke trực tiếp có usage đầy đủ và chi phí tính theo giá công bố là 0,00002416 USD. Usage, giá thực ghi nhận qua RAGFlow và quota tài khoản chưa quan sát được. Receipt ngân sách lưu cục bộ. Các lời gọi OpenAI trong Phase 0 chỉ dùng văn bản tổng hợp.

## Checklist theo feature

| ID | Goal | Kiểm tra bắt buộc và bằng chứng |
|---|---|---|
| F01 | PASS, kiểm kê đầy đủ với lưu ý RAM | Kiểm kê version, daemon/Linux, WSL2, CPU/GPU/RAM, dung lượng VHDX và port, GitHub/Registry, Docker resources. HTTP 401 từ Registry là thử thách xác thực theo giao thức. Manifest image Linux amd64 đọc được từ Registry. `inventory.json` |
| F02 | PASS, stack local, image pin và credential riêng | Compose config/pull/start, healthz và UI HTTP 200, cả năm dependency healthy, chỉ publish loopback. Stop/start giữ năm volumes, hai dataset, ba tài liệu và ba chunk. `f02-health.json`, `f02-restart.json`, `f02-startup-order.json` |
| F03 | PASS, key server-side của operator local | 4/4 REST live. Key đúng HTTP/code 200/0. Key sai và thiếu 401/401. Route thiếu 404/404. Timeout và code lỗi trong HTTP 200 kiểm bằng mock. Quét 393 dòng log lúc kiểm tra và không tìm thấy giá trị credential được quét. `f03-api.json`, `f03-log-redaction.json` |
| F04 | PASS, chat Việt và embedding dimension nhất quán | 3 request thành công, gồm hai trực tiếp và một embedding qua RAGFlow. Batch trực tiếp kiểm tra 5 đầu vào gồm có dấu, không dấu, Unicode, ngắn và dài. Timeout, 401, 429 bằng mock. Chi phí trực tiếp và phần chưa quan sát ghi riêng. `f04-openai.json`, `f04-native-embedding.json` |
| F05 | PASS, exact-document filtering và fail-closed | RF-01–05 và RF-09 live. RF-06–08 mock. A và B cùng dataset, mỗi truy vấn scoped chỉ trả chunk và aggregate đúng tài liệu. Scope sai trả 0 chunk. Sau restart số lượng và ID của tài liệu/chunk khớp. `f05-fixtures.json`, `f05-contract-snapshot.json`, `f05-retrieval.json`, `f05-restart.json` |

## Review và retest

- F02 dùng checkout riêng bên cạnh repo vì clone vào đường dẫn dự kiến ban đầu bị Windows từ chối. Bổ sung NATS theo Compose của tag. Cold start đầu ghi nhận 7 lần RAGFlow tự restart với log lỗi kết nối. Thêm điều kiện healthy cho cả năm dependency. Retest ghi nhận 0 lần tự restart trên cả sáu dịch vụ. `f02-startup-order.json`
- F03 lần đầu key được trả về từ API nhưng không tìm thấy khi đọc lại, GET datasets trả 401. Cấp key qua endpoint `/system/tokens` và xác minh trước khi lưu. GET datasets với key đã lưu đạt cả trước và sau restart.
- F05 lượt đầu tạo dataset thiếu `parse_type`. Sửa theo source release và tạo bằng `parse_type=1`, parser `general`. Lượt hai gate chặn response chứa `labels` ngoài schema giả định. Snapshot đã redact của sandbox cho thấy `labels` chỉ null hoặc object rỗng trong các ca này. Retest chấp nhận đúng hai dạng đó và kiểm metadata gắn với chunk và aggregate.
- Git `main`, chưa có HEAD. Các điều chỉnh và việc kiểm thử thuộc working tree. Checkout upstream sạch.

## Lệnh và artifact

Các receipt nằm dưới `artifacts/local/phase0/` và bị Git ignore. Dùng [runbook](RAGFLOW_LOCAL_SETUP.md) cho lệnh prepare, pull, start, health, stop, auth, model và retrieval. Khi cần kiểm tra scope board, chỉ dùng tracker theo [workflow](prompts/FEATURE_REVIEW_AND_SHEET_SYNC.md).

Tracker tab `Danh sách Features`, hàng 7–11, đã đọc lại đúng mã F01–F05. Trạng thái ban đầu là `Chưa bắt đầu` / `Chưa chạy` ở cả năm dòng. Trạng thái cuối là `Hoàn thành` / `Đạt`. Lưu lịch sử review ở cột L và receipt `sheet-sync.json`. [Tracker](https://docs.google.com/spreadsheets/d/1g79Gl03NJsWiqN_an2-Q7D7gZfF3ga9nvFS_wER_fvs/edit#gid=397445077)

| Lệnh kiểm tra | Kết quả |
|---|---|
| `ruff check .` và `ruff format --check .` | PASS |
| `mypy` | PASS, 31 file |
| `python -m pytest -q tests/test_phase0.py tests/test_contract.py` | 22 PASS, 0 FAIL, 0 SKIP |
| `python -m pytest -q -m "not live"` | 69 PASS, 0 FAIL, 2 SKIP cho PostgreSQL app do thiếu `VC_TEST_DATABASE_URL` |

Phase 0 chỉ sử dụng hai dataset smoke. Bộ 48 tài liệu, benchmark, ACL runtime và QC độc lập thuộc các mốc sau.
