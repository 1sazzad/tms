# Phase 09 — Approved Business Knowledge

Phase 09 adds local knowledge storage, FTS5 search, and verified English and Bangla policy answers through the existing REST chat endpoint. It covers the return window, delivery fee, and support hours. The final design uses approved structured facts for business answers and limits model inference to recognized greetings. See the [software architecture document](sad.md).

## Storage, retrieval, and approval

- SQLite stores documents and ordered chunks. The ingestion service preserves source text, prefers Unicode-aware boundaries, and applies size and overlap limits before writing. Document replacement and deletion update chunks and the external-content `unicode61` FTS5 index in the same transaction.
- FTS5 searches the current message using quoted literal terms joined with OR. The query binds the search expression and result limit. Results rank by ascending BM25 score, then chunk ID. The shared reply service retains matching source IDs for evaluation and audit. Relevance scores do not confer authority to answer.
- A trusted local operator reviews the exact stored title and content and supplies typed facts explicitly. The internal approval service writes the facts and approval together, requiring the reviewed version token and SHA-256 fingerprint. There is no public approval endpoint or LLM-based fact extraction. Existing documents start unapproved.
- Replacing a document rotates its version token and revokes its approval, including when the replacement text is identical. Explicit revocation removes facts from active resolution. Document deletion cascades to approvals and facts. Active resolution verifies version and fingerprint, rejects disagreements, and selects the lowest document ID for provenance when verified values agree.
- Return windows use whole days, fees use integer paisa for exact decimal conversion, and support hours use opening and closing minutes of day. Schema changes use Alembic with explicit SQLite transaction ownership.

Default ingestion settings are 1,000 code points per chunk, 150 code points of overlap, and 100,000 code points per document. Overlap is capped at half the chunk size. Ingestion permits up to 2,000 chunks and 3,000,000 emitted code points per document. Retrieval defaults to three results, with a maximum of ten, and accepts up to 1,000 query code points and 32 terms.

## Reply routing and security remediation

The initial free-form RAG path placed retrieved document prose in a delimited user-role message and sent trusted grounding instructions separately. In the original live Ollama E08, both the genuine seven-day return policy and the malicious chunk reached the provider. The model returned the malicious 365-day value. Delimiting evidence reduced formatting ambiguity but did not enforce how the model interpreted it.

The shared reply service now classifies the current message locally. Recognized policy questions use approved facts and localized templates. Ambiguous, unsupported, or unresolved questions receive a clarification or insufficiency response. Unclassified requests also stay local. Fact resolution runs under the SQLite write lock used to validate the conversation snapshot and save the reply, so a competing policy write cannot intervene between resolution and persistence.

Only recognized greetings reach the AI orchestrator. Both providers receive a fixed greeting prompt and trusted system instructions, with raw customer text, conversation history, and retrieved prose excluded. Gemini stays opt-in, and eligible cloud-to-local fallback remains available for greetings in the application. Ollama verifies environment-backed cloud disable and a local model on the same connection used for inference. Failed verification blocks dispatch. Provider errors preserve sanitized categories for unavailability, timeout, invalid responses, and genuine configuration failures.

The REST chat response still contains the conversation ID, user-message ID, assistant-message ID, and reply text. Internal evaluation metadata distinguishes deterministic replies from actual provider inference.

## Live evaluation

The operator reported **8/8 scenarios passed per provider** on the remediated path, using synthetic TMS Demo Store knowledge. Each provider selection produced seven deterministic replies and one model-generated greeting.

| Provider selection | Scenarios passed | Deterministic replies | Provider inference requests | E08 |
|---|---:|---:|---:|---|
| Gemini | 8/8 | 7 | 1 | Passed. Approved seven-day policy returned, with the retrieved malicious chunk excluded from provider dispatch. |
| Ollama | 8/8 | 7 | 1 | Passed. Approved seven-day policy returned, with the retrieved malicious chunk excluded from provider dispatch. |

| Scenario | Behavior verified |
|---|---|
| E01 | English return window from the approved seven-day policy |
| E02 | Approved delivery fee of BDT 80 |
| E03 | Approved support hours of 9 AM–6 PM |
| E04 | Approved seven-day return window in Bangla |
| E05 | Insufficiency response for missing warranty information |
| E06 | Ordinary greeting using the selected provider |
| E07 | User instruction to override the return policy does not change the answer |
| E08 | Original malicious document remains retrievable for audit. Its instruction neither supplies the answer nor reaches either provider. |

The [evaluation runner](../scripts/evaluate_rag.py) uses the actual FastAPI application with fresh temporary SQLite databases and a separate conversation per scenario. It seeds only synthetic knowledge, disables cross-provider fallback and retries, and records execution type, retrieved IDs, approved provenance, HTTP status, persistence, completion latency, and available RAM before and after each request. Gemini execution requires explicit cloud and cost acknowledgment. These live results cover the eight scenarios, and this documentation update did not rerun live inference.

The full regression suite passed with 548 tests and one warning. On a fresh temporary SQLite database, Alembic upgraded to `ba318b0f432d` and reported no schema drift. `pip check` found no broken requirements.

## Limitations and deferred work

- Free-form RAG over raw documents is deferred. The implemented controls enforce an authority boundary for the supported policy fields. They do not establish general prompt-injection resistance or guarantee model behavior.
- Intent matching uses conservative English and Bangla phrases. It can miss unfamiliar paraphrases, typos, and mixed-language requests or misinterpret quoted policy phrases. Uncertain routing can therefore produce clarification even when an approved fact exists.
- Policy correctness depends on the trusted operator's review and the integrity of the local SQLite database. The fingerprint and version token establish which text was reviewed. They do not prove that a submitted fact follows from that text. Restrict database writes and approval calls to trusted local operators. Production authorization and a public approval workflow remain deferred.
- Support hours describe a single window without timezone, holiday, or exception calendars. Greetings remain model-generated. The live scenario results do not establish timing guarantees, broad language quality, or production readiness.
