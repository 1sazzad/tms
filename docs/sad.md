# Software Architecture Document (SAD)

## 1. Document Information

| Attribute | Value |
|---|---|
| Project | TMS — Unified AI Chat and Voice Calling Agent |
| Version | 1.0 |
| Reference | SRS v1.0 |
| Phase | 02 — System Architecture and Technology Stack Selection |
| Status | Architecture approved; technical validation pending |
| Development budget | $0 target |
| Initial concurrency | One conversation |

## 2. Architecture Objectives

- Support unified AI chat and real-time voice conversations.
- Support incoming and outgoing internet-based calls.
- Share AI orchestration across communication channels.
- Maintain modularity, security, maintainability and testability.
- Operate within limited hardware resources.
- Avoid paid dependencies without explicit approval.

## 3. Hardware Constraints

| Component | Specification |
|---|---|
| Operating system | Windows |
| Processor | Intel Core i3, 10th Generation |
| RAM | 8 GB |
| Dedicated GPU | None |
| Available storage | Approximately 50 GB |

## 4. System Architecture

The system adopts a modular monolith architecture with hybrid AI inference and local-first deployment.

### 4.1 Logical Architecture

    Chat Client          Voice Client
         |                    |
         +---------+----------+
                   |
          Communication Layer
         REST / WebSocket / WebRTC
                   |
             Security Layer
                   |
       Conversation & Call Manager
                   |
         AI Orchestration Engine
                   |
       +-----------+-----------+
       |           |           |
    Voice AI   Business     AI Provider
               Tools        Interfaces
       |           |           |
       |       Data Layer   Cloud / Local
       |           |
       |     SQLite / Files

### 4.2 Core Modules

| Module | Responsibility |
|---|---|
| Communication | REST, WebSocket and WebRTC communication |
| Security | Authentication, authorization and validation |
| Conversation Manager | Conversation context and session management |
| Call Manager | Incoming and outgoing call lifecycle |
| AI Orchestration | Model inference, fallback and tool execution |
| Voice Processing | VAD, STT, TTS and audio processing |
| Business Tools | Business-specific operations |
| Data Layer | Database and filesystem operations |
| Logging | Monitoring, diagnostics and auditing |

## 5. Technology Stack

| Component | Selected Technology |
|---|---|
| Programming language | Python 3.11 |
| Backend framework | FastAPI |
| ASGI server | Uvicorn |
| Data validation | Pydantic |
| Configuration | pydantic-settings |
| Asynchronous processing | asyncio |
| Dependency management | pip and venv |
| Primary LLM | Gemini Flash-Lite |
| Fallback LLM | Qwen2.5 1.5B, 4-bit |
| Local inference | Ollama |
| Speech-to-text | faster-whisper, base model, INT8 |
| Text-to-speech | Piper |
| Voice activity detection | Silero VAD |
| Real-time media | WebRTC |
| WebRTC implementation | aiortc |
| Audio processing | PyAV |
| Audio codec | Opus |
| NAT traversal | STUN / TURN |
| Database | SQLite |
| ORM | SQLAlchemy 2.x |
| Database migrations | Alembic |
| Async database driver | aiosqlite |
| Knowledge retrieval | SQLite FTS5 |
| File storage | Local filesystem |
| Authentication | JWT |
| Password hashing | Argon2id |
| Authorization | RBAC |
| Testing | pytest |
| Logging | Python logging |
| Version control | Git and GitHub |
| Deployment | Local Windows machine |

AI model selections are provisional until benchmarking is completed.

## 6. AI Inference Architecture

### 6.1 Hybrid Inference Strategy

Cloud inference is the primary strategy. Local inference provides limited fallback capability when the cloud provider is unavailable or its usage limits are reached.

    User Input
        |
    AI Orchestration
        |
    Cloud LLM
        |
    Failure or Unavailability?
        |
    Local LLM Fallback
        |
    Response

### 6.2 Resource Management

- Load the local LLM only when required.
- Use quantized CPU-compatible models.
- Limit inference threads and context size.
- Avoid blocking the asynchronous event loop with CPU-intensive inference.
- Benchmark latency, memory consumption and response quality.
- Validate business tool arguments independently of model output.

## 7. Voice and Calling Architecture

### 7.1 Voice Processing Pipeline

    Customer Microphone
            |
       WebRTC Audio
            |
        Silero VAD
            |
      faster-whisper
            |
      AI Orchestration
            |
         Piper TTS
            |
       WebRTC Audio
            |
      Customer Speaker

### 7.2 Incoming Calls

The customer initiates an internet-based call. The call manager validates the request, establishes the media connection and activates the AI voice agent.

### 7.3 Outgoing Calls

An authorized business trigger initiates a call invitation to a reachable customer application. After customer acceptance, the shared voice processing pipeline becomes active.

### 7.4 Voice Requirements

- Bidirectional audio streaming.
- Voice activity detection.
- Conversation endpointing.
- Barge-in and interruption handling.
- Call lifecycle management.
- Encrypted media transmission.
- Customer consent and outbound call authorization.

Traditional mobile and landline calling is deferred because it generally requires paid telephony infrastructure.

## 8. Database and Storage Architecture

SQLite is the primary persistent database. SQLAlchemy provides the ORM layer, and Alembic manages schema migrations.

### 8.1 Preliminary Entities

| Entity | Responsibility |
|---|---|
| Users | Authentication and authorization |
| Customers | Customer information |
| Conversations | Chat and voice sessions |
| Messages | Conversation history |
| Calls | Call metadata and lifecycle |
| Leads | Sales and lead management |
| Appointments | Appointment management |
| Products | Product and service information |
| Orders | Order management |
| Knowledge Documents | Business knowledge |
| Audit Logs | Important system activities |

### 8.2 Storage Policies

- Enable SQLite WAL mode.
- Enable foreign key enforcement.
- Use transactions for business operations.
- Store temporary session state in memory.
- Store documents in the local filesystem.
- Disable raw audio recording by default.
- Implement data retention and deletion policies.
- Maintain database backups.
- Consider PostgreSQL when scalability requirements justify migration.

Detailed database schema design is deferred to the database development phase.

## 9. API and Communication Architecture

### 9.1 Communication Protocols

| Protocol | Purpose |
|---|---|
| REST | Resource management and business operations |
| WebSocket | Real-time messaging and call signaling |
| WebRTC | Real-time audio transmission |
| HTTPS / WSS | Secure application communication |
| JSON | Structured data exchange |
| OpenAPI | API documentation |

### 9.2 Preliminary REST Endpoints

Base path: `/api/v1`

| Endpoint | Responsibility |
|---|---|
| /auth | Authentication |
| /users | User management |
| /customers | Customer management |
| /conversations | Conversation management |
| /calls | Call management |
| /leads | Lead management |
| /appointments | Appointment management |
| /products | Product information |
| /orders | Order management |
| /knowledge | Knowledge management |
| /health | Application health |

### 9.3 WebSocket Events

Endpoint: `/ws/v1`

| Event | Purpose |
|---|---|
| chat.message | Receive customer messages |
| chat.delta | Stream AI responses |
| chat.completed | Complete AI responses |
| call.incoming | Notify incoming calls |
| call.accept | Accept calls |
| call.reject | Reject calls |
| call.end | Terminate calls |
| webrtc.offer | Initiate media negotiation |
| webrtc.answer | Respond to media negotiation |
| webrtc.ice_candidate | Exchange connectivity information |
| error | Report communication errors |

Endpoint contracts and event schemas will be finalized during implementation.

## 10. Security Architecture

- JWT-based authentication with short-lived access tokens.
- Argon2id password hashing.
- Role-based access control.
- REST and WebSocket authorization.
- Input and output validation.
- Rate limiting and request size restrictions.
- Idempotency protection for critical business operations.
- Environment-based secret management.
- Secure communication channels.
- Sensitive data redaction in application logs.
- Explicit authorization for business tool execution.
- Customer consent and privacy protection.

## 11. Deployment Architecture

### 11.1 Deployment Strategy

Local-first deployment on Windows using Python 3.11 and a virtual environment.

    Customer Browser
           |
      HTTPS / WSS
           |
      Secure Tunnel
           |
    Local Windows Machine
           |
    FastAPI / Uvicorn / aiortc
           |
    +------+------+------+
    |             |       |
    SQLite      Ollama  Voice AI
           |
    External Cloud AI Provider

WebRTC media uses a separate direct or TURN-relayed network path. An HTTP tunnel alone does not guarantee media connectivity.

### 11.2 Environments

| Environment | Purpose |
|---|---|
| Development | Local implementation and debugging |
| Testing | Isolated automated testing |
| Demo | Temporary secure external access |
| Production | Deferred until MVP validation |

### 11.3 Operational Policies

- Single Uvicorn worker initially.
- One concurrent conversation.
- CPU and RAM monitoring.
- Log rotation.
- Database backups.
- Separate environment configurations.
- GitHub Actions within available free-tier limits.

## 12. Architecture Decision Records

| ID | Decision |
|---|---|
| ADR-001 | Modular monolith architecture |
| ADR-002 | Python 3.11 and FastAPI |
| ADR-003 | Hybrid AI inference |
| ADR-004 | Shared chat and voice orchestration |
| ADR-005 | Internet-first WebRTC calling |
| ADR-006 | SQLite-first persistence |
| ADR-007 | REST and event-driven communication |
| ADR-008 | Local-first deployment |
| ADR-009 | Single concurrent conversation |
| ADR-010 | Backend-first development |
| ADR-011 | No paid dependencies without approval |
| ADR-012 | Raw audio recording disabled by default |

## 13. Engineering Principles

- KISS — Keep It Simple, Stupid.
- YAGNI — You Aren't Gonna Need It.
- DRY — Don't Repeat Yourself.
- Separation of concerns.
- Modular architecture.
- Backend-first development.
- Security by design.
- Automated testing.
- Avoid premature optimization.

## 14. Deferred Technologies

The following technologies are not required for the initial MVP:

- Microservices.
- Docker and Kubernetes.
- Redis and Celery.
- Dedicated vector databases.
- Cloud VPS infrastructure.
- Dedicated GPU servers.
- Load balancers.
- GraphQL and gRPC.
- Traditional telephone network integration.

These decisions may be revisited when justified by measured requirements.

## 15. Risks and Unresolved Issues

| Risk | Required Mitigation |
|---|---|
| Limited hardware resources | CPU and RAM benchmarking |
| High voice response latency | End-to-end performance testing |
| Bangla speech quality | STT and TTS evaluation |
| Cloud API restrictions | Verify free-tier availability |
| Local model accuracy | Benchmark response and tool execution quality |
| WebRTC connectivity | Validate STUN and TURN connectivity |
| SQLite write concurrency | Monitor database performance |
| Production availability | Evaluate hosting after MVP validation |
| SRS traceability | Verify against complete SRS v1.0 |

## 16. Financial Constraints

The target development budget is zero.

Free and open-source technologies must be prioritized. Free-tier external services may be used subject to availability and usage restrictions.

Potential operational expenses include:

- TURN relay infrastructure.
- Traditional telephone calling.
- Production hosting.
- Paid cloud inference.
- Electricity and internet connectivity.

Paid dependencies require explicit approval.

## 17. Phase Completion

Phase 02 — System Architecture and Technology Stack Selection is completed.

The architecture decisions are approved. Implementation, dependency compatibility, performance benchmarking and complete SRS traceability remain subject to validation.

Next phase: Phase 03 — Development Environment and Project Initialization.

---

End of Software Architecture Document — SAD v1.0.