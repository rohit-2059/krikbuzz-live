import { $, $$, renderChat, renderFeed, renderHero, renderLeaderboard, renderScorecard } from "./render.js";

const matchURL = "/api/matches/demo";
const connectionLabels = {
  connecting: "Connecting", replaying: "Catching up", live: "Live",
  reconnecting: "Reconnecting", offline: "Offline",
};
const state = {
  match: null, latest: null, balls: [], lastSeq: 0, scorecard: null,
  target: null, selected: null, predictions: [], predictionBusy: false, predictionError: "",
  leaders: null, leaderVersion: 0, messages: null, session: readStorage(sessionStorage, "kb.session"),
  view: "commentary", filter: "all", feedLimit: 8, feedProblem: "",
  connection: "connecting", authMode: "signin", authReason: "",
};
let socket;
let reconnectTimer;
let reconnectDelay = 500;
let reconnectDeadline;
let frame;
let scorecardRequest;
let snapshotRequest;

function readStorage(storage, key) {
  try {
    return JSON.parse(storage.getItem(key));
  } catch {
    return null;
  }
}

function saveStorage(storage, key, value) {
  try {
    if (value === null) storage.removeItem(key);
    else storage.setItem(key, JSON.stringify(value));
  } catch {
    // The match still works when storage is unavailable.
  }
}

async function api(path, { method = "GET", body, authorized = false } = {}) {
  const headers = {};
  if (body) headers["Content-Type"] = "application/json";
  if (authorized && state.session) headers.Authorization = `Bearer ${state.session.token}`;
  const response = await fetch(path, {
    method, headers, body: body ? JSON.stringify(body) : undefined,
    cache: "no-store", signal: AbortSignal.timeout(9000),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || (response.status === 503 ? "Connect to the internet and try again." : "Something went wrong. Try again."));
    error.status = response.status;
    throw error;
  }
  return data;
}

function setConnection(value) {
  state.connection = value;
  $("#connection").dataset.state = value;
  $("#connection-text").textContent = connectionLabels[value];
  if (state.view === "scorecard") renderScorecard(state.scorecard, value === "offline");
  renderPredictions();
}

function setTarget(target) {
  if (target?.innings !== state.target?.innings || target?.over !== state.target?.over) {
    state.selected = null;
    state.predictionError = "";
  }
  state.target = target;
}

function mergeBalls(balls) {
  const bySeq = new Map(state.balls.map(ball => [ball.seq, ball]));
  for (const ball of balls) bySeq.set(ball.seq, ball);
  state.balls = [...bySeq.values()].sort((a, b) => b.seq - a.seq).slice(0, 60);
}

function acceptSnapshot(snapshot, reset = false) {
  if (!snapshot?.id || (!reset && snapshot.lastSeq < state.lastSeq)) return;
  if (reset) state.balls = [];
  const { latest, recentBalls, ...match } = snapshot;
  state.match = match;
  state.lastSeq = match.lastSeq;
  state.latest = latest;
  setTarget(match.predictionTarget);
  mergeBalls(recentBalls);
  state.feedProblem = "";
  scheduleMatchRender();
}

function scheduleMatchRender() {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = null;
    renderHero(state.match, state.latest);
    renderFeed(state.latest, state.balls, state.filter, state.feedLimit, state.feedProblem);
    renderPredictions();
    if (state.match && state.latest) {
      saveStorage(localStorage, "kb.match", {
        ...state.match, lastSeq: state.lastSeq, latest: state.latest,
        predictionTarget: state.target, recentBalls: state.balls.slice(0, 26),
      });
    }
  });
}

async function refreshMatch(reset = false) {
  if (snapshotRequest) return snapshotRequest;
  snapshotRequest = (async () => {
    try {
      acceptSnapshot(await api(matchURL), reset);
      return Boolean(state.match);
    } catch {
      if (!state.match) {
        state.feedProblem = "Couldn’t load the match feed.";
        scheduleMatchRender();
      }
      return Boolean(state.match);
    } finally {
      snapshotRequest = null;
    }
  })();
  return snapshotRequest;
}

function queueReconnect() {
  clearTimeout(reconnectTimer);
  if (!navigator.onLine) {
    setConnection("offline");
    return;
  }
  setConnection("reconnecting");
  reconnectTimer = setTimeout(startSocket, reconnectDelay);
  reconnectDelay = Math.min(reconnectDelay * 1.6, 8000);
}

function receiveBall(ball) {
  if (ball.seq <= state.lastSeq) return;
  if (ball.seq !== state.lastSeq + 1) {
    socket?.close();
    return;
  }
  state.lastSeq = ball.seq;
  state.latest = ball;
  mergeBalls([ball]);
  setTarget(ball.predictionTarget);
  scheduleMatchRender();
  if (state.connection === "live" && (ball.overEnded || state.view === "scorecard")) loadScorecard();
  if (state.session && ball.overEnded) loadPredictions();
}

function receiveCommentary(event) {
  const existing = state.balls.find(ball => ball.seq === event.seq);
  if (!existing) return;
  existing.commentary = event.commentary;
  existing.commentarySource = event.commentarySource;
  if (state.latest?.seq === event.seq) state.latest = existing;
  scheduleMatchRender();
}

async function startSocket() {
  clearTimeout(reconnectTimer);
  if (socket || !navigator.onLine) return;
  if (!state.match) {
    if (!await refreshMatch()) {
      queueReconnect();
      return;
    }
    if (socket || !navigator.onLine) return;
  }
  const url = new URL("/ws", window.location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  url.search = new URLSearchParams({ matchId: "demo", since: String(state.lastSeq) });
  const connection = new WebSocket(url);
  socket = connection;
  reconnectDeadline = setTimeout(() => connection.close(), 9500);
  connection.onopen = () => setConnection("replaying");
  connection.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    switch (event.type) {
      case "ball":
        receiveBall(event);
        break;
      case "ready":
        clearTimeout(reconnectDeadline);
        reconnectDelay = 500;
        setConnection("live");
        loadActivity();
        break;
      case "commentary":
        receiveCommentary(event);
        break;
      case "chat":
        mergeMessages([event.message]);
        break;
      case "leaderboard":
        state.leaderVersion += 1;
        state.leaders = event.leaderboard;
        renderLeaderboard(state.leaders);
        break;
      case "innings_summary":
        loadScorecard();
        break;
    }
  };
  connection.onclose = async ({ code }) => {
    if (socket !== connection) return;
    clearTimeout(reconnectDeadline);
    socket = null;
    if (code === 4400) {
      state.scorecard = null;
      await refreshMatch(true);
    }
    queueReconnect();
  };
}

function renderPredictions() {
  const target = state.target;
  const saved = state.predictions.find(pick => pick.innings === target?.innings && pick.over === target?.over);
  const current = state.latest;
  const nextInnings = current && current.innings !== target?.innings;
  $("#prediction-copy").textContent = target
    ? (nextInnings ? `How many runs in the next innings’ opening over?` : `How many runs in over ${target.over}?`)
    : "Pick a runs range for the next over.";
  $("#prediction-tag").hidden = !target || state.connection === "offline";
  $("#prediction-tag").textContent = saved ? "PICKED" : "OPEN";
  for (const button of $$(".bucket")) {
    button.setAttribute("aria-pressed", String(button.dataset.bucket === (saved?.bucket || state.selected)));
    button.disabled = !target || Boolean(saved) || state.predictionBusy || state.connection === "offline";
  }
  const button = $("#predict-button");
  button.disabled = !target || Boolean(saved) || state.predictionBusy || state.connection === "offline" || Boolean(state.session && !state.selected);
  button.textContent = state.connection === "offline" ? "Predictions are offline"
    : saved ? "Prediction saved"
    : state.predictionBusy ? "Saving prediction…"
    : state.session ? "Lock prediction"
    : "Sign in to predict";
  const note = $("#prediction-note");
  note.classList.toggle("error", Boolean(state.predictionError));
  const last = state.predictions.find(pick => pick.id !== saved?.id);
  if (state.predictionError) note.textContent = state.predictionError;
  else if (last?.status === "scored") note.textContent = `Over ${last.over} · ${last.actualRuns} runs · +${last.points} pts`;
  else if (last?.status === "void") note.textContent = `Over ${last.over} wasn't played. Your pick was voided.`;
  else if (last?.status === "pending") note.textContent = `Over ${last.over} · Pick ${last.bucket} runs · Awaiting result`;
  else note.textContent = "10 pts exact · 3 pts adjacent";
}

function mergePredictions(picks) {
  const combined = new Map(state.predictions.map(pick => [pick.id, pick]));
  for (const pick of picks) {
    if (combined.get(pick.id)?.status === "scored" && pick.status === "pending") continue;
    combined.set(pick.id, pick);
  }
  state.predictions = [...combined.values()].sort((a, b) => b.id - a.id).slice(0, 15);
  renderPredictions();
}

async function loadPredictions() {
  const session = state.session;
  if (!session) return;
  try {
    const { predictions } = await api(`${matchURL}/predictions`, { authorized: true });
    if (state.session === session) mergePredictions(predictions);
  } catch (error) {
    if (error.status === 401 && state.session === session) setSession(null);
  }
}

async function submitPrediction() {
  if (!state.session) {
    openAuth("prediction");
    return;
  }
  if (!state.selected || !state.target || state.predictionBusy) return;
  const session = state.session;
  const { innings, over } = state.target;
  const bucket = state.selected;
  state.predictionBusy = true;
  state.predictionError = "";
  renderPredictions();
  try {
    const { prediction } = await api(`${matchURL}/predictions`, {
      method: "POST", authorized: true, body: { innings, over, bucket },
    });
    if (state.session === session) mergePredictions([prediction]);
  } catch (error) {
    if (error.status === 401) {
      setSession(null);
      openAuth("prediction");
    } else {
      state.predictionError = error.message;
      if (error.status === 409) loadPredictions();
    }
  } finally {
    state.predictionBusy = false;
    renderPredictions();
  }
}

async function loadLeaderboard() {
  const version = state.leaderVersion;
  try {
    const { leaderboard } = await api(`${matchURL}/leaderboard`);
    if (version === state.leaderVersion) {
      state.leaders = leaderboard;
      renderLeaderboard(leaderboard);
    }
  } catch {
    if (!state.leaders) renderLeaderboard(null, "Standings are temporarily unavailable.");
  }
}

async function loadScorecard() {
  if (scorecardRequest) return scorecardRequest;
  scorecardRequest = (async () => {
    try {
      const data = await api(`${matchURL}/scorecard`);
      if (!state.scorecard || data.lastSeq >= state.scorecard.lastSeq) {
        state.scorecard = data;
        saveStorage(localStorage, "kb.scorecard", data);
      }
      if (state.view === "scorecard") renderScorecard(state.scorecard, state.connection === "offline");
    } catch {
      if (state.view === "scorecard") renderScorecard(state.scorecard, true, "No saved scorecard. Connect to load it.");
    } finally {
      scorecardRequest = null;
    }
  })();
  return scorecardRequest;
}

function mergeMessages(messages) {
  const combined = new Map((state.messages || []).map(message => [message.id, message]));
  for (const message of messages) combined.set(message.id, message);
  state.messages = [...combined.values()].sort((a, b) => a.id - b.id).slice(-50);
  if (state.view === "chat") renderChat(state.messages, state.session?.user.id);
}

async function loadChat() {
  try {
    const { messages } = await api(`${matchURL}/chat`);
    mergeMessages(messages);
  } catch {
    if (state.view === "chat" && !state.messages) renderChat(null, null, "Chat is temporarily unavailable.");
  }
}

function loadActivity() {
  loadLeaderboard();
  loadChat();
  loadPredictions();
  loadScorecard();
}

function setView(view, scroll = false) {
  state.view = view;
  for (const tab of $$(".tab")) {
    const selected = tab.dataset.view === view;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $("#" + tab.getAttribute("aria-controls")).hidden = !selected;
  }
  if (view === "chat") {
    renderChat(state.messages, state.session?.user.id);
    loadChat();
  } else if (view === "scorecard") {
    renderScorecard(state.scorecard, state.connection === "offline");
    loadScorecard();
  }
  if (scroll) {
    const panel = $("#panel-" + view);
    $("#match-panel").scrollIntoView();
    panel.focus({ preventScroll: true });
  }
}

function setSession(session) {
  state.session = session;
  saveStorage(sessionStorage, "kb.session", session);
  if (!session) state.predictions = [];
  renderSession();
}

function renderSession() {
  $("#account-button").textContent = state.session ? "Sign out" : "Sign in ↗";
  $("#account-button").title = state.session ? `Signed in as ${state.session.user.name}` : "";
  $("#chat-join").hidden = Boolean(state.session);
  $("#chat-form").hidden = !state.session;
  renderPredictions();
  if (state.view === "chat") renderChat(state.messages, state.session?.user.id);
}

async function checkSession() {
  const session = state.session;
  if (!session) return;
  try {
    const { user } = await api("/api/auth/me", { authorized: true });
    if (state.session === session) setSession({ ...session, user });
  } catch (error) {
    if (error.status === 401 && state.session === session) setSession(null);
  }
}

function setAuthMode(mode) {
  state.authMode = mode;
  const creating = mode === "signup";
  $("#auth-title").textContent = creating ? "Create your account" : "Sign in to Krikbuzz";
  $("#auth-submit").textContent = creating ? "Create account" : "Sign in";
  $("#name-field").hidden = !creating;
  $("#name").required = creating;
  $("#password").autocomplete = creating ? "new-password" : "current-password";
  $("#password").minLength = creating ? 8 : 1;
  $("#auth-switch-copy").textContent = creating ? "Already a fan?" : "New to Krikbuzz?";
  $("#auth-switch").textContent = creating ? "Sign in" : "Create account";
  $("#auth-error").hidden = true;
}

function openAuth(reason) {
  state.authReason = reason;
  $("#auth-form").reset();
  setAuthMode("signin");
  $("#auth-dialog").showModal();
  $("#email").focus();
}

async function onAuth(event) {
  event.preventDefault();
  const creating = state.authMode === "signup";
  const body = { email: $("#email").value, password: $("#password").value };
  if (creating) body.name = $("#name").value;
  const submit = $("#auth-submit");
  submit.disabled = true;
  $("#auth-error").hidden = true;
  try {
    setSession(await api(`/api/auth/${creating ? "signup" : "login"}`, { method: "POST", body }));
    $("#auth-dialog").close();
    loadPredictions();
    if (state.authReason === "chat") $("#chat-input").focus();
    if (state.authReason === "prediction" && state.selected) $("#predict-button").focus();
  } catch (error) {
    $("#auth-error").textContent = error.message;
    $("#auth-error").hidden = false;
  } finally {
    submit.disabled = false;
  }
}

async function sendChat(event) {
  event.preventDefault();
  const input = $("#chat-input");
  const text = input.value.trim();
  if (!text || $("#chat-send").disabled) return;
  const status = $("#chat-status");
  $("#chat-send").disabled = true;
  status.classList.remove("error");
  status.textContent = "Sending…";
  try {
    const { message } = await api(`${matchURL}/chat`, { method: "POST", authorized: true, body: { text } });
    mergeMessages([message]);
    if (input.value.trim() === text) input.value = "";
    status.textContent = "";
  } catch (error) {
    if (error.status === 401) {
      setSession(null);
      openAuth("chat");
    } else {
      status.classList.add("error");
      status.textContent = error.message;
    }
  } finally {
    $("#chat-send").disabled = false;
  }
}

function showAnswer(text, error = false) {
  const output = $("#ask-answer");
  output.hidden = false;
  output.classList.toggle("error", error);
  output.textContent = text;
}

async function ask(question) {
  const send = $("#ask-send");
  if (!question || send.disabled) return;
  send.disabled = true;
  showAnswer("Checking the scorecard…");
  try {
    const result = await api(`${matchURL}/ask`, { method: "POST", body: { question } });
    showAnswer(result.answer);
  } catch (error) {
    showAnswer(error.message, true);
  } finally {
    send.disabled = false;
  }
}

function setupVoice() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) return;
  const button = $("#voice-button");
  button.hidden = false;
  button.setAttribute("aria-pressed", "false");
  const recognition = new SpeechRecognition();
  recognition.lang = "en-IN";
  recognition.onresult = event => {
    const question = event.results[0][0].transcript.trim().slice(0, 300);
    $("#ask-input").value = question;
    ask(question);
  };
  recognition.onerror = () => showAnswer("Voice input is unavailable. You can type your question.", true);
  recognition.onend = () => button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => {
    if (button.getAttribute("aria-pressed") === "true") {
      recognition.stop();
      return;
    }
    try {
      recognition.start();
      button.setAttribute("aria-pressed", "true");
      showAnswer("Listening…");
    } catch {
      showAnswer("Voice input is unavailable. You can type your question.", true);
    }
  });
}

function setupInstall() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    const button = $("#install-button");
    button.hidden = false;
    button.addEventListener("click", async () => {
      button.hidden = true;
      await event.prompt();
    }, { once: true });
  });
}

function wireControls() {
  const tabs = $$(".tab");
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => setView(tab.dataset.view));
    tab.addEventListener("keydown", event => {
      const destination = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0, End: tabs.length - 1,
      }[event.key];
      if (destination === undefined) return;
      event.preventDefault();
      setView(tabs[destination].dataset.view);
      tabs[destination].focus();
    });
  }
  for (const button of $$(".nav-button")) {
    button.addEventListener("click", () => {
      for (const item of $$(".nav-button")) {
        item.classList.toggle("active", item === button);
        if (item === button) item.setAttribute("aria-current", "location");
        else item.removeAttribute("aria-current");
      }
      if (button.dataset.destination === "predict") {
        const card = $("#prediction-card");
        card.scrollIntoView();
        card.focus({ preventScroll: true });
      } else if (button.dataset.destination === "chat") {
        setView("chat", true);
      } else {
        setView("commentary");
        $("#main").scrollIntoView();
      }
    });
  }
  $("#feed-filter").addEventListener("change", event => {
    state.filter = event.target.value;
    state.feedLimit = 8;
    scheduleMatchRender();
  });
  $("#feed").addEventListener("click", event => {
    if (event.target.closest("[data-more]")) {
      state.feedLimit += 8;
      scheduleMatchRender();
    } else if (event.target.closest("[data-retry]")) {
      startSocket();
    }
  });
  for (const button of $$(".bucket")) {
    button.addEventListener("click", () => {
      state.selected = button.dataset.bucket;
      state.predictionError = "";
      renderPredictions();
      if (!state.session) openAuth("prediction");
    });
  }
  $("#predict-button").addEventListener("click", submitPrediction);
  $("#chat-sign-in").addEventListener("click", () => openAuth("chat"));
  $("#chat-form").addEventListener("submit", sendChat);
  $("#account-button").addEventListener("click", async () => {
    if (!state.session) {
      openAuth("account");
      return;
    }
    const request = api("/api/auth/logout", { method: "POST", authorized: true });
    setSession(null);
    await request.catch(() => {});
  });
  $("#close-auth").addEventListener("click", () => $("#auth-dialog").close());
  $("#auth-switch").addEventListener("click", () => setAuthMode(state.authMode === "signin" ? "signup" : "signin"));
  $("#auth-form").addEventListener("submit", onAuth);
  $("#ask-form").addEventListener("submit", event => {
    event.preventDefault();
    ask($("#ask-input").value.trim());
  });
  for (const button of $$("[data-question]")) {
    button.addEventListener("click", () => {
      $("#ask-input").value = button.dataset.question;
      ask(button.dataset.question);
    });
  }
  window.addEventListener("offline", () => {
    clearTimeout(reconnectTimer);
    socket?.close();
    setConnection("offline");
    renderPredictions();
  });
  window.addEventListener("online", startSocket);
}

wireControls();
setupVoice();
setupInstall();
state.scorecard = readStorage(localStorage, "kb.scorecard");
acceptSnapshot(readStorage(localStorage, "kb.match"));
renderSession();
if (!navigator.onLine) setConnection("offline");
if (state.match) startSocket();
else refreshMatch().then(startSocket);
checkSession();
