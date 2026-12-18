import test from "node:test";
import assert from "node:assert/strict";
import {VoiceClient} from "../app/browser/client.mjs";

function fixture() {
  const wire = [];
  const requests = [];
  const track = {stopped: false, stop() { this.stopped = true; }};
  const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
  const speaker = {pause() {}, play: async () => {}};
  const env = {
    isSecureContext: true,
    location: {href: "https://voice.test/voice"},
    fetch: async (url, init) => {
      requests.push({url, init});
      return {ok: true, json: async () => url.endsWith("signaling-ticket")
        ? {role: "customer", customer_id: 4, ticket: "single-use"}
        : {voice_consent: true, voice_opt_out: false}};
    },
    WebSocket: class {
      readyState = 1;
      constructor(url, protocols) { this.url = String(url); this.protocols = protocols; }
      send(message) { wire.push(JSON.parse(message)); }
      close() { this.readyState = 3; }
    },
    RTCPeerConnection: class {
      addTrack() {}
      async createOffer() { return {type: "offer", sdp: "v=0\r\n"}; }
      async setLocalDescription(offer) {
        this.localDescription = offer;
        this.onicecandidate({candidate: {
          candidate: "candidate:1", sdpMid: "0", sdpMLineIndex: 0,
        }});
        this.onicecandidate({candidate: null});
      }
      async setRemoteDescription(answer) { this.answer = answer; }
      close() { this.closed = true; }
    },
    navigator: {mediaDevices: {async getUserMedia() { return stream; }}},
  };
  const client = new VoiceClient(env, speaker, () => {});
  return {client, env, wire, requests, track, stream, speaker};
}

test("ticket stays out of URL and credentials are cleared on sign-out", async () => {
  const {client} = fixture();
  await client.connect("bearer-secret");
  assert.equal(client.socket.url, "wss://voice.test/ws/v1/browser");
  assert.deepEqual(client.socket.protocols, ["tms.voice.v1", "single-use"]);
  client.disconnect();
  assert.equal(client.token, undefined);
});

test("voice API requests send same-origin session cookies and bearer auth without following redirects", async () => {
  const {client, requests} = fixture();
  await client.connect("test-token");
  await client.preferences();

  assert.deepEqual(requests.map(({url}) => url), [
    "/api/v1/browser/signaling-ticket",
    "/api/v1/customers/4/voice-preferences",
  ]);
  for (const {init} of requests) {
    assert.equal(init.credentials, "same-origin");
    assert.equal(init.headers.Authorization, "Bearer test-token");
    assert.equal(init.redirect, "error");
  }
});

test("accepted customer call negotiates before trickle ICE and releases media on revoke", async () => {
  const {client, wire, track, speaker, stream} = fixture();
  await client.connect("token");
  await client.receive({type: "call.incoming", conversation_id: 1});
  assert.equal(client.call.stream, undefined);
  client.respond(true);
  await client.receive({type: "call.accepted", conversation_id: 1});
  const peer = client.call.peer;
  assert.deepEqual(wire.map(event => event.type), [
    "call.accept", "webrtc.offer", "webrtc.ice_candidate", "webrtc.ice_candidate",
  ]);
  await client.receive({type: "webrtc.answer", conversation_id: 1, sdp: "answer"});
  assert.deepEqual(peer.answer, {type: "answer", sdp: "answer"});
  peer.ontrack({track, streams: [stream]});
  assert.equal(speaker.srcObject, stream);
  await client.receive({type: "call.revoked", conversation_id: 1});
  assert.equal(track.stopped, true);
  assert.equal(peer.closed, true);
  assert.equal(speaker.srcObject, null);
});

test("opt-out blocks microphone requests and late permission results are stopped", async () => {
  const {client, env, track, stream, wire} = fixture();
  await client.connect("token");
  await client.receive({type: "call.incoming", conversation_id: 1});
  client.preferences = async () => ({voice_consent: true, voice_opt_out: true});
  env.navigator.mediaDevices.getUserMedia = () => assert.fail("Microphone requested without consent");
  await client.receive({type: "call.accepted", conversation_id: 1});
  assert.equal(wire.at(-1).type, "call.end");

  let allow, started;
  const pending = new Promise(resolve => { started = resolve; });
  env.navigator.mediaDevices.getUserMedia = () => {
    started();
    return new Promise(resolve => { allow = resolve; });
  };
  client.preferences = async () => ({voice_consent: true, voice_opt_out: false});
  await client.receive({type: "call.incoming", conversation_id: 2});
  const accepting = client.receive({type: "call.accepted", conversation_id: 2});
  await pending;
  client.end();
  allow(stream);
  await accepting;
  assert.equal(track.stopped, true);
  assert.ok(wire.every(event => event.type !== "webrtc.offer"));
});

test("operator invitations stay on signaling without opening a microphone", async () => {
  const {client, env, wire} = fixture();
  env.fetch = async () => ({ok: true, json: async () => ({
    role: "operator", customer_id: null, ticket: "single-use",
  })});
  env.navigator.mediaDevices.getUserMedia = () => assert.fail("Operator opened a microphone");
  await client.connect("token");
  await client.receive({type: "signaling.ready"});
  await client.start(12);
  await client.receive({type: "call.accepted", conversation_id: 12});
  assert.deepEqual(wire, [{type: "call.invite", conversation_id: 12}]);
  client.end();
  assert.deepEqual(wire.at(-1), {type: "call.end", conversation_id: 12});
});
