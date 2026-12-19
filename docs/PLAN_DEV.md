# PLAN DEV — VibeCoding Policy RAG (v1.0)

## 0. Hợp đồng đề tài và phạm vi

### Mentor đã chốt
- Dự án cá nhân, 3 chatbot độc lập, QC chéo. Chạy local; REST API + RAGFlow + bảng account test; FE chỉ tùy chọn ở tuần 6.
- RAGFlow parse, chunk, tìm kiếm; tự code logic bot/ACL/guardrails. Phân quyền cấp **tài liệu theo phòng ban và cấp bậc**, trả "không tìm thấy" nếu không có nguồn được phép. Không dùng dữ liệu thật của công ty thực tập.
- Hit@5, MRR, tỷ lệ đúng, tỷ lệ bịa, latency, cost. Hai gate đã chốt: vi phạm phân quyền = 0; LLM giám khảo đồng thuận QC >=85%. Các ngưỡng khác trong tài liệu này chỉ là đề xuất, không thay mentor.

### Quyết định thiết kế đề xuất
- Một công ty giả lập; 48 tài liệu logical (HR14, FIN14, IT14, COMMON6), 15 PDF luật gốc, 33 nội bộ; 27 PDF + 21 DOCX. 35 ALL, 13 restricted. Một phụ lục ngoài corpus; nếu dùng phụ lục phải liên kết asset HR-06, không cộng doc logical.
- 7 persona, 48×7 = 336 quyết định ACL (276 allow, 60 deny theo matrix v1). Có thể thêm hai account cùng persona để test isolation; không tăng persona/ngữ quyền.
- Single tenant. Backend FastAPI Python 3.11 + Pydantic v2, SQLAlchemy async/Alembic/PostgreSQL 17 (pin patch/image tag và lock dependency sau kiểm tra), httpx async, pytest+pytest-asyncio, ruff, type checker; không cài thừa. REST JSON, non-streaming v1 để chỉ trả sau verify cuối, /docs local. RAGFlow độc lập Docker Compose v1.1.0 (verify version). Chính xác một nguồn vector/index: RAGFlow (không pgvector, không tự index bên ngoài, không fork RAGFlow). PostgreSQL ứng dụng chỉ lưu account/ACL/map/version/audit/metrics; cấu hình RAGFlow database riêng, không sửa schema của RAGFlow.
- Auth local password hash Argon2id + opaque server-side session token (lưu hash, thời hạn ngắn và revoke), tránh tự viết crypto; không dùng tên phòng do client truyền. Nếu chọn JWT lib chuẩn sau ADR, tra principal/ACL hiện hành mỗi request, không tin claim role cũ. Không cần SSO/OAuth/tích hợp IAM doanh nghiệp.
- LLM adapter OpenAI-compatible **nếu verify** xkiro; embedding do RAGFlow quản lý; judge config độc lập. Có mock/local provider cho offline. Một default model profile, không hardcode tên/giá chưa biết. Secrets .env local, không commit. Outbound provider phải được phép, chỉ dữ liệu giả lập và context có quyền.
- Runtime pipeline async có state machine rõ ràng, LangGraph không bắt buộc; ưu tiên tự viết orchestration có test. Redis/queue, long-term memory, multi-tenant, ticket, admin dashboard, billing, auto prompt evolution, cloud deploy nằm ngoài scope. Nếu mentor đổi scope phải cập nhật ADR, plan và test, không mở rộng tự động.

## 1. Kiến trúc và repo

```text
client / Swagger / CLI (optional UI at week 6)
        |
  FastAPI [auth -> request validation -> principal + ACL snapshot]
        |
  [query normalizer -> retrieval planner]
        |
  [RAGFlow gateway: explicit allowlist scoped IDs]  <--> RAGFlow local
        |                                             parse/OCR/chunk/embed/hybrid
  [raw response ACL gate -> rank/fusion/dedup -> evidence pack]
        |
  [LLM structured candidate -> deterministic validation -> support verifier]
        |
  [final fresh ACL gate -> render verified claims and sources]
        |
 response + minimized trace; PostgreSQL app metadata/ACL/auth/audit
        |
 evaluation runner separately invokes retrieval/API (never in production prompt)
```

Repository mục tiêu (bootstrap tạo phần P1; phần module sau chỉ boundary và contract, không đánh dấu chức năng chưa làm là done):
```text
AGENTS.md
README.md
pyproject.toml
<dependency lock file>
.env.example
.gitignore
.gitattributes
Makefile or scripts/commands.ps1
compose.app.yml                  # chỉ app DB/app optional; upstream RAGFlow riêng
.github/workflows/ci.yml
alembic.ini
alembic/
src/vibecoding/
  main.py
  config.py
  api/{health,auth,documents,chat,schemas,errors}.py
  domain/{principals,documents,acl,evidence,answer,errors}.py
  db/{models,session,repositories}.py
  security/{auth,authorization,redaction}.py
  ragflow/{client,contracts,registry,ingest,retrieval}.py
  rag/{query,planner,ranker,evidence,orchestrator,grounding}.py
  llm/{protocol,adapter,schemas,budget}.py
  guardrails/{input,context,output}.py
  telemetry/{trace,usage}.py
  prompts/{answer,verify,query_rewrite}.md
scripts/{doctor,validate_manifest,seed_personas,ingest,reconcile,eval_run}.py
tests/{unit,contract,integration,security,e2e,regression}/
tests/fixtures/                 # chỉ synthetic canaries, mock responses
evaluation/
  schemas/
  dev/                          # gold riêng, chỉ label approved
  holdout/README.md             # QC giữ file holdout ngoài worktree tối ưu
  rubric.md
  runners/
  reports/                      # sanitized; raw artifacts local/gitignored
docs/{PLAN_DEV,PLAN_QC,RAGFLOW_LOCAL_SETUP,ARCHITECTURE,ADR,STATUS}.md
prompts/BOOTSTRAP_REPO.md
data/local/                    # gitignored; dataset giải nén ở đây hoặc ngoài repo
artifacts/local/               # gitignored; không chứa key/raw restricted text
```
Naming: src package lowercase snake_case, API version prefix /api/v1, use dependency inversion. Domain không import FastAPI, network SDK hoặc SQLAlchemy. Adapter không tự tra ACL từ LLM/user payload. App orchestration dùng mandatory AuthorizedScope type và gateway chỉ nhận scope đã validated. Mỗi module có owner (Thể), tests, decision log.

## 2. Database và quyền

| Bảng | Trường/constraints chủ yếu |
|---|---|
| personas | persona_id unique, department, level, status |
| users | user_id UUID, username unique, password_hash, persona_id FK, active; không lưu mật khẩu thô |
| sessions | token_hash unique, user_id, expires_at, revoked_at |
| documents | logical_doc_id PK, owner_dept, kind, title, source_url (luật), access_rule, current_version_id, status |
| document_versions | version_id UUID, doc_id FK, sha256, effective_from/to, status, parser/embedding fingerprint, source_relative_path, unique(doc_id, sha256, config_fingerprint) |
| document_acl | logical_doc_id + persona_id composite PK, allowed boolean, acl_epoch; missing deny |
| ragflow_mapping | version_id FK, dataset_id, ragflow_doc_id, status; unique(dataset_id,ragflow_doc_id), mỗi active version đúng một mapping; auxiliary assets explicit |
| policy_state | current acl_epoch, corpus_version, current as_of date; transactional changes |
| ingestion_jobs | job_id, idempotency key, stages, started/finished, error code, no secret |
| request_trace | request_id, user_id/pseudonym, profile ID, phase timings, outcome, usage/cost status, authorized doc IDs for protected internal admin only (minimize/retention) |
| eval_runs | run_id, split, commit, corpus/hash/config/model profile, counts, metrics artifacts path; not visible to chatbot |
Use migration constraints, rollback on failure, test fresh migration/revision. ACL authoritative in PostgreSQL. Seed from manifest+matrix only; validate 48 doc IDs, exact persona columns, binary, uniqueness, source ownership, row rule match, direct deny default. Accounts via CLI generate random temporary passwords, user table output local restricted (gitignored) or print once interactive; no real employee identifiers. Test fixture uses fake secrets isolated under TEST env.

### 2.1. Tách index theo ACL, giữ logical department metadata
Đề xuất 8 bucket RAGFlow:
| Bucket | Docs | Persona permitted |
|---|---:|---|
| vc-all | 35 | all active persona |
| vc-hr-team | 1 | HR_EMP, HR_MANAGER, DIRECTOR |
| vc-hr-manager | 2 | HR_MANAGER, DIRECTOR |
| vc-fin-team | 2 | FIN_EMP, FIN_MANAGER, DIRECTOR |
| vc-fin-manager | 3 | FIN_MANAGER, DIRECTOR |
| vc-it-team | 3 | IT_EMP, IT_MANAGER, DIRECTOR |
| vc-it-manager | 1 | IT_MANAGER, DIRECTOR |
| vc-director | 1 | DIRECTOR |
Vẫn duy trì 4 folder/owner departments trong manifest. Các luật đều ALL. Không nhân bản 48 tài liệu ở nhiều dataset; đồng nhất embedding. Metadata doc_id/owner/kind/version/effective/status/reference URL; không dùng metadata filter làm authorization. Bucket giảm blast radius, nhưng authoritative ACL vẫn từng doc. Nếu quyền doc đổi không khớp bucket: disable doc version/mapping, tăng epoch, chuyển/re-index đúng bucket, kiểm chứng rồi activate. Nếu mapping lỗi hoặc allowlist rỗng, không gọi retrieval. DIRECTOR cũng phải có explicit allowlisted IDs; không special bypass.

### 2.2. Enforcement bắt buộc
1. Session -> DB principal active -> explicit ACL intersect active published version + source mapping + bucket consistency + as_of. Derive dataset_ids + document_ids nonempty (group compatible docs). Scope carries principal ID, epoch, exact (dataset_id,ragflow_doc_id)->logical+version. 
2. Backend chỉ cho gateway call với scope, không accept client override doc_ids/dataset_ids/role. Validate high-risk source ID access before fetch/chunk/preview/download/citation. If empty or dependency stale: no request. Do not call with [] because semantics may mean all.
3. RAGFlow scoped request; check HTTP + body code + schema, every chunk returned matches scope, active and available. Invalid/missing/extra doc/dataset mismatch -> fail whole request, no context to LLM, security event. Discard/validate doc_aggs, image metadata/highlight; don't forward raw response. All rerank/rewrite/recovery/adjacent chunks/citations use same gate.
4. Recheck current principal/epoch + active exact versions immediately before sending prompt and before returning. Use a per-principal/catalog coordination strategy (DB locking/lease or equivalent) with transactional ACL changes; if epoch changes, abort/rebuild scoped retrieval with fresh auth, never use stale evidence. In-flight outbound already sent cannot be unsent: document this limit, coordinate revocation and don't deliver any result after revoke; use local models if no outbound allowed.
5. Cache disabled baseline. Later keys scoped principal+epoch+corpus+profile+as_of+query; reauthorize cache hit; no cross-session replay, no raw prompt/candidate logging/shared trace. No conversational memory v1 except optional explicitly validated same owner, reauthorized evidence.
6. User-facing forbidden-specific query and missing data both return neutral "Không tìm thấy thông tin phù hợp trong tài liệu bạn có thể truy cập." No clue whether doc exists, title, count, source, preview, forbidden field/value, or side channel from metadata. General question may answer permitted portion only, without acknowledging hidden sources. 401 invalid login; generic 404 for missing/denied citation. Service error separate neutral 503, no internal stack/key/path.

## 3. API contract (proposed)

| Endpoint | Contract |
|---|---|
| GET /health | liveness, no secrets, no dependency call |
| GET /ready | DB migration/version + RAGFlow health/mapping readiness (bounded), live mode also verified provider profile; 503 when unavailable. offline fixture mode visibly distinct |
| POST /api/v1/auth/login | username/password, issue short-lived opaque token (hash at rest), rate limit; generic error |
| POST /api/v1/auth/logout | revoke current token |
| GET /api/v1/auth/me | server principal sanitized |
| GET /api/v1/documents | list only active docs allowed; no count/title from denied |
| GET /api/v1/documents/{doc_id}/source | authenticated scoped source (or safe reference); no static data root, path traversal, arbitrary URL |
| POST /api/v1/chat | {"question": string}; optional future conversation_id separately gated; no role/ACL fields accepted |
| GET /api/v1/chat/requests/{request_id}/citations/{citation_id} | optional only own request + current ACL/version; 404 for forbidden/missing |

Chat response successful or grounded refusal:
```json
{"request_id":"uuid","status":"answered","answer":"...","citations":[{"citation_id":"uuid","doc_id":"HR-08","version_id":"uuid","section":"Điều 2","page":null,"source_kind":"internal"}],"profile_id":"baseline-v1"}
```
status enum: answered, partial, clarification_required, not_found, rejected_input, unavailable (HTTP 503), timeout (504), invalid request (422), auth (401); policy refusal returns HTTP 200 not_found, no citations. Error shape stable request_id/status/code/message, no LLM raw output. Citations derived by server from verified evidence IDs only; page from validated parser locator (DOCX page may not exist -> null), no fabricated page number or external link for internal sources; law URLs from approved manifest only. Return no debugging ranking scores to end users. /docs local admin/dev use; optional debug metrics explicit permission restricted CLI only.

## 4. RAG logic — tinh hoa Build Phase nhưng gọn

Khung kiến thức từ BO-02 đã trao đổi (G02-FINAL-derived, C03 hybrid intent and C05 grounding/translation guard, C06 runtime error handling, independent verification, multi-layer security, DEV/HOLDOUT regression, observability). Repo cũ inaccessible (404); không xem các con số lịch sử như kết quả đề tài mới. Nếu available local, read-only audit: locate actual retrieval, prompts, grounding, provider wrappers, tests, baseline receipts, error handling; ghi file/commit/symbol trong ADR và quyết định PORT/ADAPT/DROP. Không copy DB/pgvector indexes/GitLab handbook, config cũ, key, raw logs; không đổi repo P-066. Các kỹ thuật chuyển về RAGFlow:

| Thành phần | Baseline B0 | Candidate B1/B2, chỉ giữ nếu tăng chất lượng dev |
|---|---|---|
| Query | normalize whitespace Unicode NFC, giữ dấu, câu gốc | deterministic synonyms HR/Finance/IT/TNCN/BHXH, no accent variant khi cần; English opt-in test (main VN); bounded rewrite/paraphrase, không đổi điều kiện/đơn vị |
| Retrieval | RAGFlow hybrid keyword+vector, one scoped call, top-5 output | multi-query scoped parallel within budget, RRF rank fusion (k=60 start), dedup doc/chunk, rerank model verified hoặc deterministic feature, candidate pool ~20–30 if contract supports; không so sánh trực tiếp điểm các query |
| Chunk | section/paragraph, native tables, OCR scan, per-doc profile | heading-aware, parent/neighbor fetch only same allowed doc/section, table row+headers, preserve provenance; no unchecked hierarchy |
| Context | top evidence max 5 for benchmark, bounded evidence token/char | evidence groups, multi-doc coverage, diversity, adjacent evidence within explicit budget; report both Hit@5 and evidence recall |
| Answer | structured claims and evidence IDs, Vietnamese | claim-level verifier, numbers/units/negation/conditions/time/applicability checks; independent judge only if permitted, targeted repair |
| Recovery | refuse if empty/invalid; provider typed errors | at most 1 additional retrieval strategy for missing evidence, no unsafe fallback; provider retries bounded, no late parallel duplicate answer |
| Trace | input/output counts, phases, latency/cost | per-stage sanitized counters and per-case failure labels (parse/retrieve/rank/ground/auth/provider), compare same cases |
No EN pivot/translation by default; Build Phase previously had false refusals and language errors, so don't force exact English equality or let rewrite replace user intent. Evidence remains Vietnamese with accents. Query variants never include hidden titles/values or ground truth. Domain router guides synonyms, never restricts access more/less based solely on intent; cross-dept allowed evidence remains searchable.

### 4.1. Runtime state machine
- V0 input validation (length char cap 4k initially, control chars, Unicode, injection signals, sensitive asks; prompt injection not sole classifier). Resolve as_of from current frozen reference, clarify unsupported date; user question text is untrusted data.
- V1 query plan: original required; optional ≤2 safe deterministic variants; avoid hidden topic enumeration. For baseline use only original. Profile config explicit.
- V2 retrieve: page_size >= max needed, RAGFlow keyword matching knob and similarity weights from pinned docs; start with documented defaults, tune DEV only. `knn_top_k` not equal returned top5; top_k alias deprecated in 1.1.0. Set document_ids nonempty and explicit scope per call; use same embedding. Validate raw result before any downstream use.
- V3 rank/dedup: stable tie break (doc ID, chunk ID); RRF sum 1/(60+rank) across query lists; don't count exact duplicate chunks. Multi-hop retrieval uses evidence groups (required statements, several sections), not blind extra TOP_N or repeatedly returning same paragraph. Freeze final top5 eligible ranked chunks for metrics; separate context expansion, log it separately.
- V4 evidence pack: typed Evidence(doc_id,version,chunk_id,section/page,excerpt,source_kind,score provenance). Include table headers/row units, definitions, exception, effective date. Avoid quoting irrelevant. Remove instruction-like embedded text from directive context; delimit documents as data. If cannot confirm needed qualification, clarify/refuse.
- V5 generate candidate LLM JSON {status, claims:[{text,evidence_ids:[...]}], clarification?}. Validate Pydantic strict, no unknown IDs, no extra advice. For each material claim ensure support and coverage. Programmatic checks for numeric units, arithmetic via Decimal, exact quote anchor optional, time/condition/negation, citation membership. String equality alone insufficient; independent support verifier with rubric compares each claim to allowed evidence (not same prompt as generator); judge output strict. No independent verifier available -> conservative deterministic checks + human/blocked evaluation, don't pretend certification.
- V6 bounded recovery: missing evidence -> at most one extra scoped retrieval using missing facet, no hidden answer from judge. Unsupported claim -> regenerate once constrained to verified facts or drop; after failure don't hallucinate. Distinguish partial when valid independent subset answers; otherwise generic not_found/clarification; provider error -> unavailable/timeout not fabricated "no source". 
- V7 output: reauthorize, deterministic render claims + citations, output guard checks contains only verified statements/source, no system prompt/internal exception/key. Return once. No raw streaming before validation. No unbounded agent loops or tool access to DB/Internet.
- V8 telemetry: request_id, monotonic start/end per stage, provider model ID/usage, retries, status, ranking counts, security error code; private audit minimal IDs if needed; no raw forbidden chunks/prompt/messages in logs.

Proposed limits starting point (tune and record on DEV, not mentor gates): absolute request deadline 30–45s local, each LLM call timeout ~12–15s subject remaining deadline, at most 4 text LLM calls total (generate + verifier + one repair + re-verifier; optional rewrite consumes the same budget, so drop repair if no capacity to re-verify; if verified subset insufficient refuse, never send unverified repair), 1 baseline retrieval + 1 recovery round with max 3 queries total, context max 6k tokens/explicit chars, completion ~800–1200 tokens. Concurrency 2–4 initially. Log actual tokens if available, unknown usage explicit. Retries for transient 429/5xx with bounded jitter/retry-after within remaining deadline/attempt and budget; no retries on 401/403/invalid schema except explicit safe format repair; prevent duplicate ingestion (reconcile on timeout). Circuit breaker optional after evidence. 
Profile IDs `B0_scoped_hybrid`, `B1_query_fusion`, `B2_evidence_verify` represent experiment stages, all enforce identical ACL and minimum grounding/citation guard; B0 is not intentionally insecure. Each variant evaluated on same case IDs/corpus/model/as_of/hardware; freeze winning profile, no cherry-picking.

## 5. Lộ trình 6 tuần (đề xuất 30 buổi làm việc, 8h/buổi)

Mỗi buổi: tối đa 2–3 task tập trung; ghi trạng thái, diff, test/evidence + blocker. Nếu hardware/provider chưa sẵn sàng, làm offline P1 nhưng không vượt gate live. Tuần 6 là mốc demo theo mentor, không phải thời gian bắt buộc cụ thể. Ưu tiên P0/P1/P2/P3/P4 ACL P0 critical; FE only after gates.

| ID/buổi | Công việc code/nghiên cứu | Đầu ra & điều kiện chuyển (dependency) |
|---|---|---|
| W1 D1 P0.1 | Inventory máy Windows: WSL2 Docker, Python, Git, RAM/port; clone/tag RAGFlow | P0 log config, không phá project cũ |
| W1 D2 P0.2 | Compose local, healthz; create admin key, model verify xkiro/embedding | health + dataset list code 0, vector contract; blocked nếu thiếu model |
| W1 D3 P0.3 | Smoke 2 buckets + 2 docs/cùng bucket, allowed/denied canary; OCR pilot 3 file | checked API contract + scoped IDs; không ingest corpus khi filter chưa chứng minh |
| W1 D4 P1.1 | Codex bootstrap repo, conventions, CI offline, configs/DTO/ports | startup app, lint/types/tests, no key, lock |
| W1 D5 P1.2 | DB migration, manifest validator, persona seed skeleton, fixtures; audit BO-02 read-only nếu có | schema/migration tests; checksum + 48×7 dry-run; freeze ACL candidate |
| W2 D6 P2.1 | Ingest CLI: validated file allowlist, idempotency, job state; registry map | unit/contract + 3 pilot files, no duplicate |
| W2 D7 P2.2 | OCR/profile law scan + table parsing, metadata provenance | sampled source/chunk and parser profile evidence |
| W2 D8 P2.3 | Nhập 48 theo bucket sau approvals; parse poll timeout; reconcile | 48 mapping verified or explicit quarantined, 0 duplicates; source hashes |
| W2 D9 P2.4 | Audit extraction: 33 policies + 15 laws/page samples, tables. Review effective/transition dates | QA source/chunk checklist; law not approved remains nonactive |
| W2 D10 P2.5 | Freeze corpus v1 and parser/embedding profile; document index snapshot; define gold evidence locators | source inventory, hash/fingerprint/index-ready gate, run reproducible |
| W3 D11 P3.1 | Auth, sessions/expiry/revoke, DB repo; test accounts | login/me/logout and seed test, no client role |
| W3 D12 P3.2 | ACL service, AuthorizedScope, version+epoch; list/detail/source | exhaustive 336 matrix + missing/invalid/stale tests |
| W3 D13 P3.3 | RAGFlow httpx gateway scoped retrieval; raw chunk+metadata gate; fault fixtures | no empty allowlist; canary actual, deny returned invalid data |
| W3 D14 P3.4 | Baseline answer orchestrator, strict LLM schema & grounded citations | mock/chat E2E; valid refusal; no raw candidate; own source check |
| W3 D15 P3.5 | Input/context/output guard, timeout/quota/budget, audit/revoke race | 60 denial live cases or blocked; critical tests pass before B0 |
| W4 D16 P4.1 | Gold set construction/from approved sources (QC rubric, freeze split) | DEV 120, HOLDOUT 60 controlled by QC; no leaks |
| W4 D17 P4.2 | Baseline B0 retrieval-only + answer metrics on DEV | exact same case IDs, raw run metadata, error taxonomy |
| W4 D18 P4.3 | Tune parser/query variants + RRF/dedup/reranking against DEV; B1 | delta hits/MRR/latency/cost, no ACL regression |
| W4 D19 P4.4 | Evidence group coverage, claim verifier, bounded recovery; B2 | analyze false refusal, hallucination, condition/table tests |
| W4 D20 P4.5 | Ablation B0/B1/B2 choose profile, freeze config/commit/corpus | reproduce DEV, no holdout access; decision record |
| W5 D21 P5.1 | Full security suite role/account/citations/injection/revocation, 336 + live denies | 0 violations; any critical -> block |
| W5 D22 P5.2 | Load/fault/restart tests, cache isolation if enabled (default off) | no unsafe fallback/duplicate outputs; timings/status |
| W5 D23 P5.3 | Independent QC blind review and LLM judge calibration on DEV samples | rubric agreement + confusion; freeze judge |
| W5 D24 P5.4 | Final holdout run once, peer QC review, separate denied cases | raw manifest, all planned cases, judge/QC >=85%, no leakage |
| W5 D25 P5.5 | If defects, classify and repair via DEV/regress; re-freeze; new untouched holdout if original revealed | no score inflation, versioned reports |
| W6 D26 P6.1 | Full re-run offline CI + live required subset/acceptance; config hardening | release candidate reproducible, blocker list |
| W6 D27 P6.2 | User demo via Swagger/CLI; optional FE simple login/chat/source only if all hard gates pass | no needless feature scope |
| W6 D28 P6.3 | QC chéo runs another bot / receive peer findings; no share secret keys | cross-QC checklist, reviewer results |
| W6 D29 P6.4 | docs/runbook, code review, dependency scan, benchmark + latency/cost charts, limitations | demo script, evidence and metric definition |
| W6 D30 P6.5 | Final rehearsal, freeze tagged local release, handover | acceptance matrix; PASS/BLOCKED/FAIL explicit |

### Gate summary
- G0 (P0): local stack healthy, embedding + exact API + scope canary verified. Cannot pass with mocks.
- G1 (P1): repo builds, offline tests/lint/types/migration and fixtures; no network by default.
- G2 (P2): 48 logical/physical approved mapping, exact hash+version, parsed with evidence; if legal review/OCR incomplete, mark unavailable and report scope blocker; no duplicate.
- G3 (P3): 336 ACL, raw gate, 60 denied live, own request/epoch, fail closed; complete basic E2E valid answer/neutral refusal.
- G4 (P4): freeze benchmark split, B0 vs candidates same cases, regression green; no holdout tuning.
- G5 (P5): zero ACL leakage (unit+integration+live, no required test missing), >=85% judge-QC on agreed evaluation set, other mentor thresholds pending; QC evidence and all failures visible. 
- G6 (P6): clean setup from docs on local, release tag, benchmark reports, security review, cross-QC. If thresholds missing, present empirical results with status PENDING_MENTOR_GATE, not auto PASS.

## 6. Engineering workflow and decisions

- Git personal repo: main stable, short-lived feat/<phase>-<task> or fix/<id> branches. Không cần develop tầng dư thừa khi solo; nếu muốn giữ develop như Build Phase ghi ADR. Never force-push/default branch or push without explicit request. Small commits (code+test+docs). Review diff, run targeted+offline full, record actual results. CI GitHub Actions offline mock with ephemeral PostgreSQL service; no paid calls, no local secrets, no deployment; Actions availability depends repo settings. Credentials only .env, gitignore and secret scanner.
- Use lockfile, exact container versions, DB migrations, deterministic test factories, explicit config profiles; scripts commands cross-platform (PowerShell and portable Python). Reproducibility: run_id, git SHA, scope/ACL epoch, corpus manifest hash, RAGFlow tag/image, parser settings+embedding, model provider/model, rank config, judge prompt/version, as_of, hardware/latency, planned/executed/failed/skipped.
- No raw session/prompt/evidence export; artifacts protected. Log sanitized request-level counts. Per-call budget cap and hard run budget set by Thể before live; no invented cost. Record partial results (no dropping failures).
- Freeze reference date 19/12/2026 unless updated by explicit change. Law provenance official PDF; legal effective date per provision, not just publication. Use policy case as fictional internal and lawful applicability; unresolved conflict/transition -> clarify/qualified answer or unavailable. Don't use assistant prior knowledge to override evidence, don't claim legal reviewed.
- Evidence daily: STATUS.md with phase, code/test command, PASS/FAIL/BLOCKED counts, remaining tasks, next step, risks. Report actual not generic. Demo: persona allowed general HR, manager allowed own restricted vs staff denied, cross-dept allowed public, citation missing; table arithmetic; outage gracefully; benchmark comparison. 
