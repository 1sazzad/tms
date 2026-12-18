# Phase 12 — Local browser voice validation

**18 December 2026 — Local inbound and authorized outbound calls verified. Internet acceptance remains deferred.** The database confirms call lifecycle and stored turns. It cannot establish what a listener heard.

## Deferred Cloudflare checks

The previous Quick Tunnel and origin stopped without a logged shutdown cause. The replacement redirected anonymous requests to Cloudflare Access. Its ten-minute, host-only state cookie uses Secure, HttpOnly, SameSite=None and Path=/.cloudflared/qt-auth/callback. It is expected to be absent on /voice. The application emitted no Clear-Site-Data header on /voice.

The missing authenticated session remains unexplained. On the next authorized PIN login, inspect the successful callback's Set-Cookie attributes, browser blocked-cookie reasons and the following /voice request. Record only redacted evidence. Keep the email allowlist and cookie protections enabled. Public signaling, internet audio and TURN remain unverified.

## Local inbound results — 18 December 2026

Conversations 3 and 4 ended in cancellation and timeout respectively. Three WebSocket upgrades returned HTTP 409. The logs do not identify which tab held the operator subscription or explain the missed notification. Conversations 5, 6, 7 and 9 completed with zero, three, five and one stored transcript/reply pairs respectively. Conversation 10 was still connected at review.

All eight replies in conversations 6 and 7 asked for clarification or redirected the caller to policy topics. The assistant repeated the same prompt for an introduction request and gave no fee information for a fragment mentioning delivery fees. Short fragments and language changes warrant checking recognition against known spoken phrases. The transcripts alone cannot establish what the caller said.

## Local outbound result and acceptance audit

The tester confirmed a successful authorized outbound call on localhost. For test customer 1, consent was enabled and opt-out was clear before the operator created conversation 8. Outgoing call 6 connected at 08:58:03 UTC and completed at 08:59:32 UTC. The conversation completed with one stored transcript/reply pair. The reply redirected the caller to policy topics.

All five tests passed with `node --test tests/browser_voice.test.mjs`. The browser client permits same-origin cookies alongside bearer authentication and rejects redirects. The mocked request test verifies these settings. Cloudflare session issuance and browser cookie delivery remain unverified.

The following assessment uses the [SRS, sections 4 and 8](srs.md) and prior results. Local checks returned HTTP 200 for health and the voice page, issued tickets for both roles and returned HTTP 403 for a mismatched origin.

| Criterion | Evidence and remaining work |
|---|---|
| AC-01 — Text | Verified in [Phase 8](phase-08.md) with three live REST turns per provider. |
| AC-02 — Incoming internet call | Local success only. Repeat customer initiation and operator acceptance across separate networks. |
| AC-03 — Authorized outgoing internet call | Local success only. Repeat operator invitation and customer acceptance across networks with consent enforced. |
| AC-04 — Two-way voice | Partial. Confirm audible, intelligible replies over consecutive turns in both directions of call initiation. Check microphone release and terminal status after hang-up. |
| AC-05 — Interruption | Automated cancellation coverage in [Phase 11](phase-11.md). Interrupt audible playback, confirm stale audio stops and the next utterance receives a reply. |
| AC-06 — Grounding | [Phase 9](phase-09.md) reported 8/8 synthetic scenarios per provider. Ask a known approved policy question by voice, compare transcript and answer to the source, then verify uncertainty for an unknown fact. |
| AC-07 — Shared context | Open. Supply a synthetic detail in chat, ask for it by voice without repeating it, then check a voice detail in chat. Verify isolation from a second customer. Record any missing session linkage. |
| AC-08 — Bangla and English | Partial. Use matched prompts with real speakers in both languages. Compare transcript accuracy, intent, answer language and intelligibility. |
| AC-09 — Secure logging | Local access, retention and deletion tests exist. Verify owner-only transcript access for customers, sanitized logs, expiry and deletion including any archived copies. |
| AC-10 — Consent and access | Local enforcement tested. In browsers exercise denied microphone permission, rejected invitation, pre-call opt-out, unauthorized invitation and mid-call revocation. Verify capture and playback stop and no further turns persist. |
| AC-11 — One concurrent conversation | Demonstrated for one live call. [Signaling tests](../tests/test_call_access.py) cover refusing a competing call. Confirm a fresh call can start after teardown. |
| AC-12 — Zero cost | Pending verification of provider billing tiers, hosting and relay costs. Keep validation within approved free resources. |

### Essential tests and deferred blockers

Run the local audio, interruption, bilingual grounding, context, security and teardown checks above first. Measure chat request to first response (NFR-01, 3 s) and end of speech to audible playback (NFR-02, 2 s). [Phase 10](phase-10.md) missed the voice target in all 19 initial runs even before playback.

Defer internet sign-off until protected authentication and HTTPS/WSS signaling work across devices. Verify direct and TURN-relayed media separately, recording the selected ICE candidate type and confirming relay availability within budget. Keep private ICE confined to trusted local testing. Five simultaneous production conversations and 99% monthly uptime (NFR-03/04) require separate production validation.

## Manual localhost test

1. Open [TMS Voice](http://127.0.0.1:8001/voice) in two tabs on this PC. The separate single-worker listener binds only to 127.0.0.1 with proxy headers disabled and private ICE enabled for local testing. Both tabs must use this same origin. Use synthetic speech and the designated test account.
2. From data/local-voice-credentials.json enter tokens.customer in one tab and tokens.operator in the other. Select **Connect** in each. Keep tokens out of URLs, screenshots and logs. Record the customer's initial preferences. With test consent, check **Allow voice calls and transcription**, clear **Opt out of voice calls** and select **Save preferences**.
3. **Inbound** — Select **Start call** as customer and **Accept** as operator. Allow microphone access in the customer tab after acceptance. Confirm both tabs show Connected. Speak a short question, listen for a reply and interrupt it with another question. Use the audio play control if needed. Select **Hang up** and verify both tabs end the call and the microphone releases. The operator handles signaling only.
4. **Outbound** — Run this PowerShell block from the repository root for each attempt. It creates a fresh voice conversation and prints only its ID.

   ```powershell
   & {
       $credentials = Get-Content data/local-voice-credentials.json -Raw | ConvertFrom-Json
       $headers = @{ Authorization = "Bearer $($credentials.tokens.operator)" }
       $body = @{ channel = 'voice'; customer_id = $credentials.customer_ids.customer } | ConvertTo-Json
       $conversation = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8001/api/v1/conversations' -Headers $headers -ContentType 'application/json' -Body $body
       $conversation.id
   }
   ```

5. Enter the ID in **Voice conversation ID** as operator and select **Invite customer**. Select **Reject** as customer and verify no microphone activation. Repeat with a fresh ID, select **Accept** and repeat the audio checks.
6. During playback select **Opt out of voice calls** and save. Verify playback and capture stop, both tabs end the call and another attempt cannot activate the microphone. Restore the test account's original preferences and sign out in both tabs.
