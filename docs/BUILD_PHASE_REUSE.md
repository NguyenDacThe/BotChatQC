# Kế thừa Build Phase BO-02

Đối chiếu read-only các symbol mã nguồn ở `E:\P-066`, nhánh `main`, commit `4b2678c71293fc45707199c3756559460f544f4f`. Phạm vi xem là trạng thái Git của file tracked và các đoạn kỹ thuật ở commit. Các số liệu G02-FINAL không được dùng làm kết quả đề tài mới.

| Quyết định | Dấu vết Build Phase | Áp dụng tại đây |
|---|---|---|
| PORT ý tưởng | `src/services/providers/gateway.py` · `CallBudget`, `safe_trace_id` | Budget có kiểu, request ID nội bộ, lỗi theo enum và log tối giản |
| ADAPT | `src/agents/grounding.py` · `GroundingReview`, `_material_facts` | Claim schema, membership evidence, verifier độc lập dưới dạng port. Verifier extractive dùng riêng trong test |
| ADAPT ở P4 | `src/agents/adaptive_retrieval.py` · `additional_query`, `select_evidence` | Giữ câu gốc tiếng Việt. Chỉ thử biến thể, RRF và intent recovery sau DEV baseline, trong cùng scope và budget |
| ADAPT ở P4 | `src/services/rag/evaluation.py` · `recall_at_k`, `reciprocal_rank` | Smoke tổng hợp và schema mẫu ở P1. Chốt denominator, tập DEV/HOLDOUT, evidence locator và công thức từ PLAN_QC trước benchmark |
| DROP | `src/repositories/postgres_retrieval.py` · retrieval legacy | Parse, index và retrieval do RAGFlow xử lý. SQL app chỉ giữ metadata, quyền và phiên |
