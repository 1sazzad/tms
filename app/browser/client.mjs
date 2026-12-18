const terminal = {
  "call.ended": "Call ended", "call.rejected": "Call rejected",
  "call.revoked": "Voice permission revoked", "call.timeout": "Call timed out",
  "call.failed": "Call failed",
};

export class VoiceClient {
  constructor(env, speaker, update) {
    this.env = env;
    this.speaker = speaker;
    this.update = update;
  }

  async request(path, method = "GET", body) {
    const response = await this.env.fetch(path, {
      method,
      cache: "no-store",
      credentials: "same-origin",
      redirect: "error",
      headers: {
        Authorization: `Bearer ${this.token}`,
        ...(body ? {"Content-Type": "application/json"} : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) throw new Error("Request failed. Check your access and try again.");
    return response.json();
  }

  async connect(token) {
    if (!this.env.isSecureContext) throw new Error("Open TMS Voice over HTTPS or localhost.");
    this.disconnect();
    this.token = token;
    const attempt = {};
    this.attempt = attempt;
    try {
      const account = await this.request("/api/v1/browser/signaling-ticket", "POST");
      if (this.attempt !== attempt) return;
      this.account = {role: account.role, customer_id: account.customer_id};
      const url = new URL("/ws/v1/browser", this.env.location.href);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const socket = new this.env.WebSocket(url, ["tms.voice.v1", account.ticket]);
      this.socket = socket;
      socket.onmessage = ({data}) => {
        if (this.socket === socket) this.receive(JSON.parse(data)).catch(() => {
          if (this.socket === socket) this.end("Audio setup failed");
        });
      };
      socket.onclose = socket.onerror = () => {
        if (this.socket === socket) this.disconnect("Signaling disconnected");
      };
      this.update("Connecting…");
    } catch (error) {
      if (this.attempt === attempt) this.disconnect(error.message);
    }
  }

  send(type, conversation_id, details = {}) {
    if (this.socket?.readyState !== 1) return false;
    this.socket.send(JSON.stringify({type, conversation_id, ...details}));
    return true;
  }

  async preferences(value) {
    const id = this.account?.customer_id;
    if (!id) throw new Error("Customer account required");
    const path = `/api/v1/customers/${id}/voice-preferences`;
    return this.request(path, value ? "PUT" : "GET", value);
  }

  async requireConsent() {
    const preferences = await this.preferences();
    if (!preferences.voice_consent || preferences.voice_opt_out) {
      throw new Error("Allow voice calls in your preferences first");
    }
  }

  async start(id) {
    if (!this.ready || this.call || this.starting) return;
    const socket = this.socket;
    this.starting = socket;
    try {
      const customer = this.account.role === "customer";
      if (customer) {
        await this.requireConsent();
        if (this.socket !== socket || this.call) return;
        ({id} = await this.request("/api/v1/conversations", "POST", {
          channel: "voice", customer_id: this.account.customer_id,
        }));
      }
      if (this.socket !== socket || this.call) return;
      if (!Number.isSafeInteger(id) || id < 1) throw new Error("Enter a valid conversation ID");
      this.call = {id, phase: "requesting"};
      this.send(customer ? "call.start" : "call.invite", id);
      this.update("Starting call…");
    } finally {
      if (this.starting === socket) this.starting = undefined;
    }
  }

  respond(accept) {
    if (this.call?.phase !== "incoming") return;
    const {id} = this.call;
    if (accept) this.call.phase = "accepting";
    else this.releaseCall();
    this.send(accept ? "call.accept" : "call.reject", id);
    this.update(accept ? "Accepting…" : "Call rejected");
  }

  async receive(message) {
    const {type, conversation_id: id} = message;
    if (type === "signaling.ready") {
      this.ready = true;
      this.update("Ready");
      return;
    }
    if (type === "error") {
      if (["requesting", "accepting", "negotiating"].includes(this.call?.phase)) {
        if (this.call.phase === "requesting") this.releaseCall();
        else return this.end(message.detail);
      }
      this.update(message.detail);
      return;
    }
    if (type === "call.incoming" && !this.call) {
      this.call = {id, phase: "incoming"};
      this.update(`Incoming call #${id}`);
      return;
    }
    const call = this.call;
    if (!call || call.id !== id) return;
    if (terminal[type]) {
      this.releaseCall();
      this.update(terminal[type]);
    } else if (type === "call.ringing") {
      call.phase = "ringing";
      this.update(`Ringing #${id}`);
    } else if (type === "call.accepted") {
      call.phase = "negotiating";
      this.update("Setting up audio…");
      if (this.account.role === "customer") {
        try {
          await this.negotiate(call);
        } catch (error) {
          if (this.call === call) this.end(error.message || "Audio setup failed");
        }
      }
    } else if (type === "webrtc.answer" && call.peer) {
      try {
        await call.peer.setRemoteDescription({type: "answer", sdp: message.sdp});
      } catch {
        if (this.call === call) this.end("Audio setup failed");
      }
    } else if (type === "call.connected") {
      call.phase = "connected";
      this.update(`Connected #${id}`);
    }
  }

  async negotiate(call) {
    await this.requireConsent();
    if (this.call !== call) return;
    const stream = await this.env.navigator.mediaDevices.getUserMedia({
      audio: {echoCancellation: true}, video: false,
    });
    if (this.call !== call) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    call.stream = stream;
    await this.requireConsent();
    if (this.call !== call) return;
    const peer = new this.env.RTCPeerConnection();
    call.peer = peer;
    const candidates = [];
    let offered = false;
    let count = 0;
    peer.onicecandidate = ({candidate}) => {
      if (this.call !== call) return;
      if (candidate && (!candidate.candidate || count >= 64)) return;
      if (candidate) count++;
      const data = candidate
        ? {candidate: candidate.candidate, sdpMid: candidate.sdpMid, sdpMLineIndex: candidate.sdpMLineIndex}
        : {candidate: null};
      if (offered) this.send("webrtc.ice_candidate", call.id, data);
      else candidates.push(data);
    };
    peer.ontrack = ({track, streams}) => {
      if (this.call !== call) return;
      this.speaker.srcObject = streams[0] || new this.env.MediaStream([track]);
      this.speaker.hidden = false;
      this.speaker.play().catch(() => {
        if (this.call === call) this.update("Press Play to hear the call");
      });
    };
    peer.onconnectionstatechange = () => {
      if (this.call === call && peer.connectionState === "failed") this.end("Audio connection failed");
    };
    for (const track of stream.getAudioTracks()) peer.addTrack(track, stream);
    const offer = await peer.createOffer();
    if (this.call !== call) return;
    await peer.setLocalDescription(offer);
    if (this.call !== call) return;
    const sdp = peer.localDescription.sdp.split(/\r?\n/).filter(
      line => !line.startsWith("a=candidate:") && line !== "a=end-of-candidates",
    ).join("\r\n");
    this.send("webrtc.offer", call.id, {sdp});
    offered = true;
    for (const data of candidates) this.send("webrtc.ice_candidate", call.id, data);
  }

  releaseCall() {
    const call = this.call;
    this.call = undefined;
    call?.stream?.getTracks().forEach(track => track.stop());
    call?.peer?.close();
    this.speaker.pause();
    this.speaker.srcObject?.getTracks().forEach(track => track.stop());
    this.speaker.srcObject = null;
    this.speaker.hidden = true;
  }

  end(message = "Call ended") {
    const id = this.call?.id;
    this.releaseCall();
    if (id) this.send("call.end", id);
    this.update(message);
  }

  disconnect(message = "Disconnected") {
    const socket = this.socket;
    this.socket = this.token = this.account = this.attempt = this.starting = undefined;
    this.ready = false;
    this.releaseCall();
    socket?.close();
    this.update(message);
  }
}

function mount() {
  const el = id => document.getElementById(id);
  const update = message => {
    el("status").textContent = message;
    el("session").hidden = !client.ready;
    el("login").hidden = client.ready;
    const customer = client.account?.role === "customer";
    el("preferences").hidden = el("customer").hidden = !customer;
    el("operator").hidden = customer;
    el("start").disabled = el("operator").querySelector("button").disabled = Boolean(client.call);
    el("accept").hidden = el("reject").hidden = client.call?.phase !== "incoming";
    el("end").hidden = !client.call || client.call.phase === "incoming";
  };
  const client = new VoiceClient(window, el("speaker"), update);
  const run = action => Promise.resolve().then(action).catch(error => update(error.message));
  const showPreferences = value => {
    el("consent").checked = value.voice_consent;
    el("opt-out").checked = value.voice_opt_out;
  };
  el("login").onsubmit = event => {
    event.preventDefault();
    const token = el("token").value.trim();
    el("token").value = "";
    el("consent").checked = el("opt-out").checked = false;
    run(() => client.connect(token));
  };
  el("save").onclick = () => run(async () => {
    const value = await client.preferences({
      voice_consent: el("consent").checked, voice_opt_out: el("opt-out").checked,
    });
    showPreferences(value);
    if (client.call && (!value.voice_consent || value.voice_opt_out)) client.end("Voice permission revoked");
    else update("Preferences saved");
  });
  el("start").onclick = () => run(() => client.start());
  el("operator").onsubmit = event => {
    event.preventDefault();
    run(() => client.start(Number(el("conversation").value)));
  };
  el("accept").onclick = () => client.respond(true);
  el("reject").onclick = () => client.respond(false);
  el("end").onclick = () => client.end();
  el("disconnect").onclick = () => client.disconnect();
  window.addEventListener("pagehide", () => client.disconnect());
  // Populate stored preferences only after the authenticated socket is ready.
  const receive = client.receive.bind(client);
  client.receive = async message => {
    await receive(message);
    if (message.type === "signaling.ready" && client.account?.role === "customer") {
      const socket = client.socket;
      const preferences = await client.preferences();
      if (client.socket === socket) showPreferences(preferences);
    }
  };
}

if (typeof document !== "undefined") mount();
