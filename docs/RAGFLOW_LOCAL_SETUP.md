# PHASE 0 — RAGFlow self-hosted từ đầu (Windows + Docker Desktop/WSL2)

Dùng RAGFlow v1.1.0 cho BotChatQC. Phase 0 đo health và kiểm tra quyền tìm kiếm bằng tài liệu tổng hợp riêng. [Quickstart đúng phiên bản](https://ragflow.io/docs/v1.1.0/) · [Kết quả local](PHASE0_ACCEPTANCE.md)

## 0.1. Kiểm tra môi trường, không phá các project Docker đang tồn tại

- Khuyến nghị upstream: 4 core, RAM 16 GB, 50 GB trống; nếu cả Docker/RAGFlow/PostgreSQL/LLM chạy cùng máy, cân nhắc 24–32 GB RAM máy thật. Không cam kết 16 GB chắc đủ OCR scan; theo dõi thực tế. Docker >=24, Compose >=2.26.1; Linux containers/WSL2.
- Windows PowerShell (mở Docker Desktop, Linux containers):
```powershell
wsl --status
wsl -l -v
docker version
docker compose version
docker info
docker ps -a
docker system df
Get-PSDrive -PSProvider FileSystem
Get-NetTCPConnection -State Listen | Select-Object LocalPort,OwningProcess | Sort-Object LocalPort
```
- Nếu WSL2/Docker Desktop chưa có, cài theo tài liệu chính thức, reboot nếu cần. Không chạy PowerShell admin hay thay đổi cấu hình bảo mật nếu không cần.
- Nếu engine mặc định Elasticsearch, cần `vm.max_map_count >= 262144` trên Linux VM *thực sự chạy Docker*. Thử kiểm tra qua WSL Docker VM nếu môi trường hỗ trợ:
```powershell
wsl -d docker-desktop -u root sysctl vm.max_map_count
# Chỉ nếu thấp hơn giá trị yêu cầu và distro tồn tại:
wsl -d docker-desktop -u root sysctl -w vm.max_map_count=262144
wsl -d docker-desktop -u root sysctl vm.max_map_count
```
  Nếu distro/command không khả dụng: không đoán rằng Ubuntu WSL là Docker host. Theo hướng dẫn Docker Desktop phiên bản đang dùng, kiểm tra trên Linux VM; khởi động lại có thể reset. Nếu đổi document engine phải ghi ADR và verify lại toàn bộ contract/retrieval, không lặng lẽ đổi.
- Giữ CPU/RAM/disk phù hợp; pause OCR batch nếu memory pressure. Không dùng `docker system prune`, `down -v` hoặc xóa volume cũ. Chỉ tác động vào project RAGFlow mới.

## 0.2. Tải source pinned và chuẩn bị Compose

Ví dụ dùng checkout riêng bên cạnh repo. Chạy các lệnh từ root BotChatQC.
```powershell
$Vendor = 'E:\Repos\BotChatQC-ragflow-local\ragflow'
git clone --branch v1.1.0 --depth 1 https://github.com/infiniflow/ragflow.git $Vendor
git -C $Vendor describe --tags --exact-match
git -C $Vendor rev-parse HEAD
New-Item -ItemType Directory -Force artifacts/local/phase0 | Out-Null
.\scripts\phase0_inventory.ps1
.\.venv\Scripts\python.exe -m scripts.phase0_stack prepare --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_stack pull --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_stack start --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_stack status --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_api health
```
Với checkout đã có, chạy kiểm tra tag/commit rồi bỏ qua lệnh clone. `prepare` tạo Compose và secret local riêng trong `phase0-local` bên cạnh checkout. Project `vc-ragflow` giữ Elasticsearch, MySQL, Silo, Kvrocks và NATS của release, chỉ publish web tại `127.0.0.1:8088`. Dùng `--port` ở bước prepare và cập nhật `RAGFLOW_BASE_URL` nếu phải đổi cổng. Giữ nguyên các file `phase0-local` để dùng lại credential của volumes khi restart.

Healthz của v1.1.0 có `status`, `db`, `redis`, `doc_engine`, `storage` và `message_queue` đều bằng `ok`. REST API datasets dùng `code` riêng. Dùng `status` và `phase0_api health` sau khi container khởi tạo để kiểm tra cả dependency lẫn giao diện local.

## 0.3. Model/provider và khóa API

1. Tạo tài khoản quản trị kỹ thuật local trong UI (khác 7 persona backend). Đặt pass riêng; 7 persona không vào UI RAGFlow. Tạo key backend RAGFlow và lưu `RAGFLOW_API_KEY` trong .env local, không gửi key qua chat.
2. Cấu hình P0 đã duyệt dùng `https://api.openai.com/v1`, `gpt-6-luna` và `text-embedding-3-small` với cùng `LLM_API_KEY` trong `.env` local. `RAGFLOW_API_KEY` là credential riêng cho BotChatQC gọi RAGFlow. `PHASE0_OPENAI_BUDGET_USD` chỉ đặt sau khi chủ dự án phê duyệt chi phí.
3. Kiểm thử chat và embedding riêng. `text-embedding-3-small` mặc định 1536 chiều. Giữ cùng model ID, instance và kích thước vector trong các bucket. Khi thay model hoặc kích thước vector cần lập index phiên bản mới. [Tài liệu embedding OpenAI](https://developers.openai.com/api/docs/guides/embeddings)
4. Chat model dùng backend LLM adapter trực tiếp. RAGFlow model chat có thể cần cho thử UI hoặc tính năng parse/enrichment; không dùng assistant API làm runtime chính. Đừng bật auto keyword/question, graph, summary hoặc cross-language tự gọi LLM khi chưa biết phí. Ưu tiên CPU OCR DeepDoc cho tài liệu scan, parser native/plain text cho file text phù hợp đã kiểm tra.
5. Judge model tách adapter/config, chỉ gửi bằng chứng đã cấp quyền; QC thủ công nếu không có model độc lập đủ khả năng. Log usage nếu API trả; thiếu usage -> unknown, không ghi cost 0. Đặt ngân sách cứng và giới hạn concurrency trước khi gọi live hàng loạt.
6. Sau khi được duyệt outbound, dùng các lệnh dưới đây. Runner giữ receipt ngân sách cục bộ để tránh chạy lặp các request có thể tính phí.

```powershell
.\.venv\Scripts\python.exe -m scripts.phase0_operator account --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_api auth
.\.venv\Scripts\python.exe -m scripts.phase0_api openai
.\.venv\Scripts\python.exe -m scripts.phase0_operator models --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_operator embedding --vendor $Vendor
.\.venv\Scripts\python.exe -m scripts.phase0_smoke
```

## 0.4. Smoke REST thật với dataset thử nghiệm

PowerShell:
```powershell
$headers = @{ Authorization = "Bearer $env:RAGFLOW_API_KEY" }
Invoke-RestMethod -Uri "$RagUrl/api/v1/datasets" -Headers $headers -Method Get
```
Nạp key bằng phương thức local an toàn; tránh hiển thị env/key. Kiểm tra HTTP và body `code == 0`, không coi HTTP 200 là thành công nếu app code lỗi.

Runner tạo hai dataset smoke `vc-smoke-public` và `vc-smoke-restricted` với cùng embedding. A và B cùng dataset, có chủ đề chung và marker riêng. Dataset còn lại có tài liệu C. Runner upload, parse và kiểm tra chunk tiếng Việt trước khi gửi truy vấn scoped.

Contract theo tài liệu v1.1.0:
- POST /api/v1/datasets — tạo dataset (kiểm tra tên, embedding, chunk method thực tế).
- POST /api/v1/datasets/{dataset_id}/documents — multipart file upload.
- POST /api/v1/datasets/{dataset_id}/chunks — parse built-in; nếu ingestion pipeline riêng dùng POST /api/v1/documents/ingest. Chốt built-in cho baseline; chỉ đổi khi có evidence.
- GET /api/v1/datasets/{dataset_id}/documents — list/poll trạng thái, phân trang theo contract.
- GET /api/v1/datasets/{dataset_id}/documents/{document_id}/chunks — verify chunks và metadata, phân trang.
- POST /api/v1/retrieval — question, dataset_ids, document_ids, page/page_size, score params theo bản thật.
```powershell
$body = @{
  question = "đợt kiểm thử canary Alpha"
  dataset_ids = @("<allowed-dataset-id>")
  document_ids = @("<allowed-doc-id>")
  page = 1
  page_size = 5
  keyword = $true
  similarity_threshold = 0.0
} | ConvertTo-Json -Depth 8
$res = Invoke-RestMethod -Uri "$RagUrl/api/v1/retrieval" -Method Post -Headers $headers -ContentType "application/json" -Body $body
if ($res.code -ne 0) { throw "RAGFlow app error" }
$res.data.chunks | Select-Object dataset_id,document_id,id,similarity
```
Dùng ID thật từ smoke. Thử riêng **trong sandbox** với hai doc cùng bucket (A allowed, B excluded) để kiểm tra document_ids có thật sự lọc; thử cả sai ID, sai dataset, absent/empty filter và phía backend không được gọi nếu allowlist rỗng. Không gửi empty-list request tới corpus thật: API mô tả default document_ids rỗng, có nguy cơ mở rộng phạm vi. Chạy case không quyền phải không có marker, doc ID/title/snippet cấm. Kiểm tra doc_aggs/metadata/raw response ở server test; runtime không export chúng. Không tin metadata filter là ranh giới duy nhất. Lưu sanitized status/code/ID/hash, không lưu secret marker vào log app.

## 0.5. Nhập 48 tài liệu sau khi pass smoke + ACL-ready

- Cấu trúc nguồn vẫn theo bốn phòng/nhóm; index runtime theo 8 bucket ACL ở PLAN_DEV. Import qua manifest, không glob toàn thư mục. Xác minh sha256, extension, đường dẫn trong corpus, đúng 48 unique, 15 PDF luật + 33 nội bộ; appendix 52 trang lưu riêng. Không index bảng quyền, test, master, bản Word trùng, policy chưa được phép.
- Có manifest validation + dry run; nạp pilot 1 DOCX, 1 PDF native/table, 1 law scan (ví dụ HR-01 sau khi xác nhận) vào index dev, kiểm thử ký tự, bảng, trang, retrieval. Sau pilot, pilot có thể tái sử dụng nếu cùng checksum/version hoặc loại khỏi bản ingest freeze để không trùng.
- Chọn chunk config thử trên DEV: native văn bản theo Điều/khoản, khoảng 256–512 token là điểm khởi đầu, ưu tiên cấu trúc, không cắt hàng/cột bảng; scan sử dụng OCR/layout. Các trường parser thật kiểm tra tag, không bịa config. Phải giữ doc_id/section hoặc page/provenance; nếu bảng hỏng, thử parser/profile khác, so sánh source; không sửa file luật bằng LLM.
- Verify 48/48 checksum + mapping, page sampling tất cả 15 luật và toàn bộ 33 chính sách, số liệu có chủ ngữ/đơn vị/điều kiện. Rà soát hiệu lực văn bản luật trước gold; chỉ bật query cho phần được duyệt. Nếu không parse được, đánh dấu QUARANTINED/UNAVAILABLE; báo chặn gate, không báo 48 ingested thành công.
- Import idempotent theo (logical_doc_id, source hash, parser/embedding version); upload/retry có reconcile; thay version chỉ publish khi complete + QA, giữ version cũ không hoạt động. Không auto-delete nếu partial failure.

## 0.6. Lỗi và runbook

| Triệu chứng | Xử lý |
|---|---|
| Docker không chạy / WSL lỗi | kiểm tra daemon, Linux engine, WSL2, disk |
| ES bootstrap fail | xác minh vm.max_map_count trên đúng Docker host; logs; không tăng RAM vô hạn |
| Port conflict | kiểm tra compose và host port, đổi cổng riêng có ghi config; không kill process khác |
| 401/403 | kiểm tra API key local, quyền/tài khoản, base URL; cloud plan không áp dụng như một giả định ở local |
| HTTP 200 + code !=0 | coi lỗi app, không parse response như thành công |
| Model không verify/429 | kiểm tra quyền model/base URL/provider limits, budget, cooldown; không retry loop |
| Parse lâu/OCR sai | pilot profile, kiểm tra logs và tài nguyên, batch nhỏ, chốt timeout task; quarantine |
| RAGFlow mất kết nối | backend /ready fail; trạng thái unavailable, không trả answer giả hoặc truy vấn không lọc |

Dùng `python -m scripts.phase0_stack stop --vendor $Vendor` để dừng đúng project và giữ volume. Sau `python -m scripts.phase0_stack start --vendor $Vendor`, chạy `python -m scripts.phase0_api health` và `python -m scripts.phase0_smoke --after-restart` để kiểm tra lưu giữ dataset và chunk. Backup mapping, cấu hình đã redact và volume theo tài liệu engine khi cần. Restore vào project test riêng.
**Gate P0:** version/health/API key/embedding + retrieval scoped canary pass, hoặc BLOCKED có nguyên nhân và hướng sửa. Không claim PASS khi chưa gọi được API thật.

Nguồn:
- https://ragflow.io/docs (Quickstart)
- https://github.com/infiniflow/ragflow/releases/tag/v1.1.0
- https://ragflow.io/docs/http_api_reference (đối chiếu đúng version)
- https://ragflow.io/docs/v1.1.0/llm_api_key_setup
- https://docs.docker.com/desktop/features/wsl/
