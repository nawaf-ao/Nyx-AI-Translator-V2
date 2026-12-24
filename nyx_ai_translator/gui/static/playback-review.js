import JASSUB from "/static/vendor/jassub/jassub.es.js";

const byId = (id) => document.getElementById(id);
const tr = (text) => window.nyxTranslate ? window.nyxTranslate(text) : text;
// Server status lines are shared with the CLI; the page shows plain wording instead of internals.
const PLAIN_STATUS = {
  "Direct browser playback is ready.": "Video ready.",
  "Playback media is ready.": "Video ready.",
  "Reused the verified local playback cache.": "Video ready.",
  "Playback preparation is required.": "Preparing the video…",
  "Losslessly remuxing media...": "Preparing the video for the browser…",
  "Creating a local review proxy...": "Preparing the video for the browser…",
  "Playback preparation was cancelled.": "Video preparation was cancelled.",
  "Playback preparation failed.": "The video could not be prepared.",
};
function runtimeText(text) {
  // Compound statuses retain their parts so an interface switch can render them again.
  if (typeof text === "function") return text();
  if (!text) return "";
  if (Object.hasOwn(PLAIN_STATUS, text)) text = PLAIN_STATUS[text];
  let match = text.match(/^(\d+) subtitle track\(s\) discovered\.$/);
  if (match) return tr("{count} subtitle track(s) discovered.").replace("{count}", match[1]);
  match = text.match(/^OCR created (\d+) editable cue\(s\)\.$/);
  if (match) return tr("OCR created {count} editable cue(s).").replace("{count}", match[1]);
  match = text.match(/^Recommended (.+?) track:.*$/);
  if (match) return tr("Recommended {language} track.").replace("{language}", () => match[1]);
  return tr(text);
}
const ROW_HEIGHT = 52; // must match --pb-row-h in playback-review.css
const WINDOW_SIZE = 64;
let pair = null, pendingPair = null, findings = null;

function clearFindings() {
  findings = null;
  byId("pbFindings").hidden = true;
  setStatus("pbDecisionStatus", "");
}

function hasTypedEdit() {
  const row = state.cueCache.get(state.selectedCueId);
  return row && byId("playbackCueText").value !== row.text;
}

function pendingTyping() {
  if (!hasTypedEdit()) return false;
  setStatus("playbackSaveStatus", "Apply or discard the typed edit first.", true);
  return true;
}

// One user mutation at a time. Reads can still complete while the editor is busy.
let busy = false, selectionSequence = 0;
async function editAction(action) {
  if (busy || navigatingCue) {
    setStatus("playbackSaveStatus", "Please wait for the current action to finish.", true);
    return;
  }
  busy = true;
  ++selectionSequence;
  const editor = byId("playbackCueText");
  editor.readOnly = true;
  try { await action(); }
  catch (error) { setStatus("playbackSaveStatus", error.message, true); }
  finally { busy = false; editor.readOnly = false; }
}

function currentTrack() {
  const session = state.session?.session_id, track = state.track;
  return () => session === state.session?.session_id && track === state.track;
}

// Advancing the video never calls a review provider.
function drawFindings() {
  if (!findings) return;
  const {data, busy} = findings;
  const active = findings.byCue.get(state.followCue ? state.activeCueId : state.selectedCueId);
  findings.current = active;
  byId("pbCoverage").textContent = tr("Cues checked") + ": " + data.checked + " / " + data.eligible;
  const box = byId("pbFindingText");
  box.replaceChildren();
  function line(label, value) {
    const p = document.createElement("p"), strong = document.createElement("strong"), span = document.createElement("span");
    strong.textContent = tr(label) + ": ";
    span.translate = false; span.dir = "auto"; span.textContent = value;
    p.append(strong, span); box.append(p);
  }
  if (!active) box.textContent = tr("No finding on this cue.");
  else {
    if (active.linked_ids.length > 1) box.textContent = tr("One decision applies to these linked cues.");
    for (const id of active.linked_ids) {
      const item = findings.byId.get(id);
      line("Source", item.source); line("Draft", item.draft);
      if (item.replacement !== null) { line("Suggestion", item.replacement); line("Reason", item.reason); }
      else line("Review", tr("No clear evidence; draft kept (optional check)"));
    }
    if (active.decision) line("Decision", tr({accept:"Accepted",reject:"Rejected",keep:"Draft kept"}[active.decision]));
  }
  byId("pbAccept").hidden = byId("pbReject").hidden = !active || active.replacement === null;
  byId("pbKeep").hidden = !active || active.replacement !== null;
  for (const id of ["pbAccept","pbReject","pbKeep","pbRefresh"]) byId(id).disabled = busy;
  if (!byId("playbackVideo").paused) {
    for (const id of ["pbAccept","pbReject","pbKeep"]) byId(id).disabled = true;
  }
  byId("pbPreview").hidden = !findings.exportPath;
  byId("pbPreview").disabled = busy;
  byId("pbLedgerPath").textContent = data.ledger_path || "";
  byId("pbNext").disabled = busy || !data.findings.some(r => !r.decision && !r.optional);
  byId("pbExport").disabled = busy || !data.exportable;
}

async function reviewCall(action, extra = {}) {
  const binding = findings;
  if (!binding || binding.busy) return;
  if (hasTypedEdit()) { setStatus("pbDecisionStatus", "Apply or discard the typed edit first.", true); return; }
  binding.busy = true;
  drawFindings();
  try {
    const data = await api(`/api/review/${binding.pair.id}/bilingual`, {method:"POST", body:JSON.stringify({
      action, playback_id:binding.session, track_id:binding.track, snapshot:binding.data.snapshot, ...extra
    })});
    if (findings !== binding) return;
    if (action === "playback-export") {
      binding.exportPath = data.path;
      setStatus("pbDecisionStatus", () => tr("Saved reviewed copy:") + " " + data.path);
    } else {
      binding.exportPath = null;
      binding.data = data;
      binding.byId = new Map(data.findings.map(r => [r.id,r]));
      binding.byCue = new Map(data.findings.map(r => [r.cue_id,r]));
      setStatus("pbDecisionStatus", action === "playback-decide" ? "Decision saved. The draft is unchanged." : "");
    }
  } catch (error) {
    if (findings === binding) {
      binding.exportPath = null;
      binding.data = {checked:0,eligible:0,findings:[],exportable:false};
      binding.byId.clear(); binding.byCue.clear();
      setStatus("pbDecisionStatus", error.message, true);
    }
  } finally {
    binding.busy = false;
    if (findings === binding) drawFindings();
  }
}

async function inspectPair(requested) {
  if (!requested || pair !== requested) return;
  setMode("playback");
  if (!state.session) {
    pendingPair = requested;
    byId("playbackMediaPath").focus();
    setStatus("playbackOpenStatus", "Choose the media and open playback to inspect this draft.");
    return;
  }
  if (hasTypedEdit()) { setStatus("playbackOpenStatus", "Apply or discard the typed edit first.", true); return; }
  const session = state.session.session_id;
  const added = await api(`/api/playback/${session}/subtitles/add`, {method:"POST", body:JSON.stringify({path:requested.path})});
  if (pair !== requested || state.session?.session_id !== session) return;
  state.session = added.session;
  if (state.track?.id !== added.track.id) await selectTrack(added.track.id);
  if (state.track?.id !== added.track.id || pair !== requested || state.session?.session_id !== session) return;
  findings = {pair:requested, session, track:added.track.id, byId:new Map(), byCue:new Map(),
    data:{checked:0, eligible:0, findings:[]}, busy:false};
  byId("pbFindings").hidden = false;
  await reviewCall("playback-status");
}

const state = {
  session: null,
  track: null,
  trackIndex: null,
  revision: 0,
  cueCache: new Map(),
  filteredOrdinals: null,
  selectedCueId: null,
  activeCueId: null,
  followCue: true,
  programmaticScroll: false,
  pendingRenderer: null,
  renderer: null,
  rendererTrackId: null,
  rendererSequence: 0,
  cueSequence: 0,
  preparationTimer: null,
  ocrTimer: null,
  searchTimer: null,
  frameCallback: null,
};

async function api(url, options = {}) {
  const response = await fetch(url, {
    credentials: "same-origin",
    headers: {"Content-Type": "application/json", ...(options.headers || {})},
    ...options,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(tr(payload.error) || `Request failed (${response.status})`);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return payload;
}

function languageValues(value) {
  return value.split(",").map((item) => item.trim()).filter(Boolean).slice(0, 12);
}

const RTL_TEXT_RE = /[\u0590-\u08ff]/;

function setDirectionalText(element, value, {formValue = false} = {}) {
  const text = String(value ?? "");
  if (formValue) element.value = text;
  else element.textContent = text;
  // CSS `direction: auto` is invalid.  HTML dir=auto is valid, but explicitly
  // locking RTL-script cues keeps neutral leading/trailing punctuation stable
  // even when the surrounding Nyx interface is English/LTR.
  element.dir = RTL_TEXT_RE.test(text) ? "rtl" : "auto";
}

// Keep the current status source so a switch cannot replace an error or a
// recovery notice with a generic playback-ready message.
const statusSources = new Map();
function setStatus(id, message, isError = false) {
  const element = byId(id);
  if (!element) return;
  if (message) statusSources.set(id, message);
  else statusSources.delete(id);
  element.textContent = runtimeText(message);
  element.classList.toggle("error-text", isError);
}

function setTrackLoading(loading, message = "Loading and indexing subtitle cues…") {
  const panel = byId("playbackTrackLoading");
  panel.hidden = !loading;
  byId("playbackTrackLoadingText").textContent = message;
  byId("playbackEditor").setAttribute("aria-busy", String(Boolean(loading)));
}

function setMode(mode, {focus = true} = {}) {
  const playback = mode === "playback";
  byId("playbackReviewPanel").hidden = !playback;
  byId("subtitleReviewPanel").hidden = playback;
  byId("playbackReviewTab").classList.toggle("active", playback);
  byId("subtitleReviewTab").classList.toggle("active", !playback);
  byId("playbackReviewTab").setAttribute("aria-selected", String(playback));
  byId("subtitleReviewTab").setAttribute("aria-selected", String(!playback));
  if (focus) byId(playback ? "playbackReviewTab" : "subtitleReviewTab").focus();
}

function formatTime(seconds) {
  const milliseconds = Math.max(0, Math.round(seconds * 1000));
  const hours = Math.floor(milliseconds / 3_600_000);
  const minutes = Math.floor((milliseconds % 3_600_000) / 60_000);
  const secs = Math.floor((milliseconds % 60_000) / 1000);
  const ms = milliseconds % 1000;
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}.${String(ms).padStart(3, "0")}`;
}

function trackLabel(track) {
  const language = tr(track.language_label || "Unknown");
  if (track.origin === "embedded") {
    // "English · English · embedded" repeated the language: show a title only when it adds something.
    const title = (track.title || "").trim();
    const fold = (value) => value.toLocaleLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
    const extra = title && !fold(title).startsWith(fold(track.language_label || "")) ? ` · ${title}` : "";
    return `${language}${extra} · ${tr("in the video")}`;
  }
  const kind = track.origin === "ocr" ? tr("OCR text") : track.filename || tr("file");
  return `${language} · ${kind}`;
}

function renderOcrFindings(data) {
  if (data?.ocr_issues) {
    const count = data.ocr_issues.length;
    let summary = tr(data.ocr_language_name) + " · " + tr("OCR findings · {count}").replace("{count}", count);
    if (data.ocr_missing_end) {
      const [index, ms] = data.ocr_missing_end;
      summary += " " + tr("Add final image {index} at {ms} ms with its end time manually.")
        .replace("{index}", index).replace("{ms}", ms);
    }
    byId("ocrFindings").textContent = summary;
    byId("nextOcrIssue").hidden = !count;
  }
}

function renderSaveDestination(path) {
  byId("playbackSaveDestination").textContent = `${tr("Next reviewed copy:")} ${path}`;
  byId("savePlaybackSubtitle").title = byId("playbackSaveDestination").textContent;
}

function localizePlaybackDynamic() {
  for (const [id, source] of statusSources) byId(id).textContent = runtimeText(source);
  refreshPlaybackReading();
  renderOcrFindings(state.trackIndex);
  drawFindings();
  if (!state.session) return;
  showDiscoveryNote();
  // Change labels in place, without selecting a track, reading cue pages or
  // interrupting an in-flight selection or unsaved edit.
  const tracks = state.session.tracks;
  const labels = trackLabels(tracks);
  for (const id of ["playbackTrackTabs", "playbackReference"]) {
    for (const option of byId(id).options || []) {
      const index = tracks.findIndex(track => track.id === option.value);
      if (index < 0) option.textContent = tr(id === "playbackReference" ? "No comparison" : "No subtitles found");
      else option.textContent = id === "playbackReference" ? labels[index] : trackOptionLabel(tracks[index], labels[index]);
    }
  }
  if (state.trackIndex?.suggested_output) renderSaveDestination(state.trackIndex.suggested_output);
  const cue = state.cueCache.get(state.selectedCueId);
  if (cue) byId("playbackEditCueNumber").textContent = `${tr("Cue")} ${cue.ordinal}`;
  setFollowCue(state.followCue, {announce: false});
  updateColumnHeadings();
}

function showDiscoveryNote() {
  // The pickers already say which subtitle is edited and compared; the scoring explanation is internal.
  const none = !(state.session?.tracks || []).length;
  byId("playbackDiscoveryNote").textContent = none
    ? tr("No subtitles were found in this video or next to it. Add a subtitle file to continue.")
    : "";
}

function rtlLanguage(language) {
  return ["ar", "fa", "ur", "he", "yi", "ps", "ckb", "sd", "ug"].includes(String(language || "").toLowerCase().split("-")[0]);
}

function updateColumnHeadings() {
  const edited = state.track ? trackLabel(state.track) : tr("Subtitle to edit");
  const compared = state.session?.tracks.find(t => t.id === byId("playbackReference").value);
  byId("playbackEditHeading").textContent = edited;
  byId("playbackOriginalHeading").textContent = compared ? trackLabel(compared) : tr("Original");
  // Each heading follows its column's text direction, so it sits over the text it names.
  byId("playbackEditHeading").dir = rtlLanguage(state.track?.language) ? "rtl" : "ltr";
  byId("playbackOriginalHeading").dir = rtlLanguage(compared?.language) ? "rtl" : "ltr";
  byId("playbackEditOriginalLabel").textContent = compared ? trackLabel(compared) : tr("Original");
  byId("playbackEditOriginal").closest(".cue-editor-original").hidden = !compared;
}

function setFollowCue(enabled, {announce = true} = {}) {
  state.followCue = Boolean(enabled);
  drawFindings();
  const button = byId("playbackFollowCue");
  button.setAttribute("aria-pressed", String(state.followCue));
  const on = tr("Auto-scroll: on"), off = tr("Auto-scroll: off");
  button.textContent = state.followCue ? on : off;
  button.dataset.alternateLabel = state.followCue ? off : on;
  if (announce && state.followCue) resumeCueFollow().catch(error => setStatus("playbackSaveStatus", error.message, true));
}

async function resumeCueFollow() {
  if (!state.trackIndex) return;
  // A hidden search result cannot follow the video. Restore the full track.
  if (state.filteredOrdinals !== null || byId("playbackCueSearch").value) {
    byId("playbackCueSearch").value = "";
    state.filteredOrdinals = null;
    createVirtualCueList();
    setStatus("playbackSearchStatus", "Search cleared to follow playback.");
  }
  const ms = Math.round(byId("playbackVideo").currentTime * 1000);
  if (activeIndexAt(ms) < 0 && state.trackIndex.cues.length) {
    // In a silent gap, show the next cue without seeking or marking it active.
    const ordered = timeline(state.trackIndex).sorted;
    const next = ordered.find(cue => cue.start_ms > ms) || ordered.at(-1);
    centerCueRow(next.ordinal - 1);
    await renderCueWindow();
  }
  await updateActiveCue(true);
}

// Both pickers use the full session order, even when one omits the active track.
function trackLabels(tracks) {
  const base = tracks.map((track) => trackLabel(track));
  const counts = new Map();
  base.forEach((label) => counts.set(label, (counts.get(label) || 0) + 1));
  const labels = tracks.map((track, index) => counts.get(base[index]) > 1 && track.title
    ? `${base[index]} · ${track.title}` : base[index]);
  counts.clear();
  labels.forEach((label) => counts.set(label, (counts.get(label) || 0) + 1));
  return labels.map((label, index) => counts.get(label) > 1
    ? `${base[index]} · ${tr("track")} ${index + 1}` : label);
}

function trackOptionLabel(track, label) {
  const parts = [label];
  if (track.needs_ocr) parts.push(tr("images, needs OCR"));
  if (track.dirty) parts.push(tr("unsaved edits"));
  return parts.join(" · ");
}

function trackOption(track, label) {
  const option = new Option(trackOptionLabel(track, label), track.id);
  option.disabled = !["ready", "encoding-uncertain"].includes(track.state) && !track.needs_ocr;
  return option;
}

function renderTrackTabs() {
  // A dropdown, not tabs: ten tracks no longer overflow or cut labels ("Italian · Itali").
  const select = byId("playbackTrackTabs");
  const tracks = state.session?.tracks || [];
  showDiscoveryNote();
  if (!tracks.length) {
    select.replaceChildren(new Option(tr("No subtitles found"), ""));
    select.disabled = true;
    return;
  }
  select.disabled = false;
  const labels = trackLabels(tracks);
  select.replaceChildren(...tracks.map((track, index) => trackOption(track, labels[index])));
  select.value = state.session.selected_id || "";
}

function destroyRenderer() {
  state.rendererSequence += 1;
  const renderer = state.renderer || state.pendingRenderer;
  state.loadingContent = false;
  state.cancelRenderer?.();
  state.cancelRenderer = state.pendingRenderer = state.renderer = null;
  state.rendererTrackId = null;
  if (renderer) {
    try { renderer.destroy(); } catch (_error) { /* Worker cleanup is best effort. */ }
  }
  byId("playbackTextOverlay").classList.remove("visible");
  byId("playbackTextOverlay").textContent = "";
}

async function setupRenderer() {
  destroyRenderer();
  if (!state.track || !state.session) return;
  const isAss = ["ass", "ssa"].includes(state.track.format);
  if (!isAss) {
    setStatus("playbackRendererStatus", "");
    updateActiveCue(true);
    return;
  }
  const sequence = state.rendererSequence;
  const session = state.session.session_id, track = state.track.id;
  const valid = () => sequence === state.rendererSequence &&
    session === state.session?.session_id && track === state.track?.id;
  const fallback = () => {
    if (!valid()) return;
    destroyRenderer();
    setStatus("playbackRendererStatus", "Subtitle styling unavailable; showing plain text");
    updateActiveCue(true);
  };
  let timer;
  try {
    state.loadingContent = true;
    timer = setTimeout(fallback, 15000);
    setStatus("playbackRendererStatus", "Loading subtitle styling…");
    const content = await api(
      `/api/playback/${state.session.session_id}/tracks/${state.track.id}/content`,
    );
    if (!valid()) return;
    state.loadingContent = false;
    const renderer = new JASSUB({
      video: byId("playbackVideo"),
      subContent: content.content,
      workerUrl: "/static/vendor/jassub/jassub-worker.js",
      wasmUrl: "/static/vendor/jassub/jassub-worker.wasm",
      asyncRender: false,
      fonts: [
        "/static/vendor/jassub/default.woff2",
        "/static/vendor/jassub/NotoSansArabic.ttf",
      ],
      availableFonts: {
        arial: "/static/vendor/jassub/default.woff2",
        "liberation sans": "/static/vendor/jassub/default.woff2",
        "noto sans arabic": "/static/vendor/jassub/NotoSansArabic.ttf",
      },
      fallbackFont: "noto sans arabic",
      useLocalFonts: false,
      onDemandRender: false,
      offscreenRender: false,
      debug: false,
    });
    state.pendingRenderer = renderer;
    renderer.addEventListener("error", fallback, {once:true});
    const firstRender = new Promise((resolve) => {
      const render = renderer._render.bind(renderer);
      renderer._render = (payload) => {
        if (!valid()) return;
        render(payload);
        resolve();
      };
    });
    const cancelled = new Promise(resolve => { state.cancelRenderer = resolve; });
    renderer.setCurrentTime(
      byId("playbackVideo").paused,
      byId("playbackVideo").currentTime,
    );
    await Promise.race([renderer._loaded, firstRender, cancelled]);
    if (!valid()) return;
    state.cancelRenderer = state.pendingRenderer = null;
    state.renderer = renderer;
    state.rendererTrackId = state.track.id;
    byId("playbackTextOverlay").classList.remove("visible");
    setStatus("playbackRendererStatus", "");
  } catch {
    fallback();
  } finally {
    clearTimeout(timer);
  }
}

async function refreshRendererContent() {
  if (!state.track || !state.session) return;
  const renderer = state.renderer;
  if (!renderer) {
    if (state.pendingRenderer || state.loadingContent) setupRenderer();
    return;
  }
  const current = currentTrack(), revision = state.revision;
  const valid = () => current() && revision === state.revision && renderer === state.renderer;
  try {
    const content = await api(
      `/api/playback/${state.session.session_id}/tracks/${state.track.id}/content`,
    );
    if (valid()) renderer.setTrack(content.content);
  } catch {
    if (!valid()) return;
    destroyRenderer();
    setStatus("playbackRendererStatus", "Subtitle styling unavailable; showing plain text");
    updateActiveCue(true);
  }
}

async function selectTrack(trackId, encoding = "auto") {
  window.nyxEncodingChoices("playbackEncodingChoices");
  if (!state.session || pendingTyping()) return;
  const current = currentTrack();
  clearFindings();
  setTrackLoading(true, "Opening subtitle track…");
  try {
    const payload = await api(`/api/playback/${state.session.session_id}/subtitles/select`, {
      method: "POST",
      body: JSON.stringify({track_id: trackId}),
    });
    if (!current() || pendingTyping()) return;
    ++selectionSequence;
    state.session = payload.session;
    state.track = payload.track;
    byId("playbackDraftControls").replaceChildren();
    reference = null;
    ++referenceSequence;
    state.trackIndex = null;
    state.revision = 0;
    state.cueCache.clear();
    state.filteredOrdinals = null;
    byId("playbackCueSearch").value = "";
    setStatus("playbackSearchStatus", "");
    state.selectedCueId = null;
    state.activeCueId = null;
    renderTrackTabs();
    clearTimeout(state.ocrTimer);
    byId("runPlaybackOcr").disabled = false;
    setStatus("playbackOcrStatus", "");
    byId("playbackOcrPanel").hidden = !state.track.needs_ocr;
    byId("playbackCueTools").hidden = true;
    byId("playbackCueNavigation").hidden = true;
    byId("playbackFollowCue").hidden = true;
    byId("playbackSaveDestination").hidden = true;
    byId("playbackCueEditor").hidden = true;
    resetCueViewport(tr(state.track.needs_ocr ? "Run OCR to create an editable text track." : "Loading subtitle cues…"));
    destroyRenderer();
    if (state.track.needs_ocr) return;
    setTrackLoading(true, "Indexing subtitle cues…");
    await loadTrackIndex(encoding);
    setTrackLoading(true, "Preparing live subtitle preview…");
    setupRenderer();
  } catch (error) {
    setStatus("playbackOpenStatus", error.message, true);
    if (error.payload?.previews && state.track?.id === trackId) {
      window.nyxEncodingChoices("playbackEncodingChoices", error.payload.previews,
        choice => editAction(() => selectTrack(trackId, choice)));
    }
  } finally {
    setTrackLoading(false);
    requestAnimationFrame(sizeCueList);
  }
}

function resetCueViewport(message) {
  const viewport = byId("playbackCueViewport");
  const empty = document.createElement("p");
  empty.className = "playback-empty";
  empty.textContent = message;
  viewport.replaceChildren(empty);
}

async function clearTrackWorkspace(message) {
  clearFindings();
  destroyRenderer();
  state.track = null;
  ++selectionSequence;
  byId("playbackDraftControls").replaceChildren();
  reference = null;
  ++referenceSequence;
  state.trackIndex = null;
  state.revision = 0;
  state.filteredOrdinals = null;
  state.selectedCueId = null;
  state.activeCueId = null;
  state.cueCache.clear();
  byId("playbackCueSearch").value = "";
  byId("playbackCueNavigation").hidden = true;
  byId("playbackFollowCue").hidden = true;
  byId("playbackCueTools").hidden = true;
  byId("playbackSaveDestination").hidden = true;
  byId("playbackCueEditor").hidden = true;
  setTrackLoading(false);
  byId("playbackOcrPanel").hidden = true;
  byId("playbackCurrentCue").textContent = "—";
  setStatus("playbackRendererStatus", "");
  setStatus("playbackSaveStatus", "");
  setStatus("playbackSearchStatus", "");
  resetCueViewport(message);
}

// The editable track drives seeking and rendering. The comparison track is read-only.
let reference = null, referenceSequence = 0;
// The comparison the user picked by hand: null = not chosen yet (use the default), "" = "No comparison".
// An automatic default is never carried to the next track; a hand-picked choice (including none) is.
let chosenReferenceId = null;

function defaultReferenceId(others) {
  // The original Nyx recommends for this video (usually the English track inside it), else the best-ranked
  // other text track. Never simply the first track: on a 10-track MKV that was Italian.
  const ready = others.filter(t => t.state === "ready" && t.kind !== "image");
  const recommended = ready.find(t => t.id === state.session?.recommended_id);
  if (recommended) return recommended.id;
  const ranked = [...ready].sort((a, b) => (b.recommended_score || 0) - (a.recommended_score || 0)
    || Number(b.default) - Number(a.default));
  return ranked[0]?.id || "";
}

async function configureReference(reset = false) {
  const select = byId("playbackReference");
  const seq = ++referenceSequence, session = state.session?.session_id, track = state.track?.id;
  reference = null;
  ++editorOriginalSequence;
  setDirectionalText(byId("playbackEditOriginal"), "—");
  if (!session || !track) return;
  if (reset) {
    const others = state.session.tracks.filter(t => t.id !== track && !t.needs_ocr);
    const labels = trackLabels(state.session.tracks);
    const labelOf = (t) => labels[state.session.tracks.indexOf(t)];
    select.replaceChildren(new Option(tr("No comparison"), ""), ...others.map(t => new Option(labelOf(t), t.id)));
    select.value = chosenReferenceId === "" ? ""
      : others.some(t => t.id === chosenReferenceId) ? chosenReferenceId : defaultReferenceId(others);
  }
  updateColumnHeadings();
  if (!select.value) { if (!reset) await renderCueWindow(); return; }
  const base = "/api/playback/" + session + "/tracks/" + encodeURIComponent(select.value);
  let cues;
  try {
    ({cues} = await api(base + "/index"));
  } catch {
    if (seq !== referenceSequence) return;
    setStatus("playbackOpenStatus", "Comparison unavailable. You can still edit this track.", true);
    await renderCueWindow();
    return;
  }
  if (seq !== referenceSequence || session !== state.session?.session_id || track !== state.track?.id) return;
  const targets = state.trackIndex.cues;
  const same = cues.length === targets.length && cues.every((c,i) =>
    c.start_ms === targets[i].start_ms && c.end_ms === targets[i].end_ms);
  const index = timeline({cues});
  const matches = targets.map((cue,i) => same ? cues[i] : bestOverlap(index,cue));
  reference = {base,matches,pages:new Map()};
  await renderCueWindow();
  if (seq === referenceSequence && state.selectedCueId) showEditorOriginal(state.cueCache.get(state.selectedCueId));
}

// Sorted view only. Keep the visible file ordinals used by paging, search and editing.
// Prefix maxima keep long-running signs in range even after many short lines.
function timeline(index) {
  if (!index.timeline) {
    const sorted = [...index.cues].sort((a,b) => a.start_ms - b.start_ms || a.ordinal - b.ordinal);
    let end = -Infinity;
    const ends = sorted.map(c => end = Math.max(end, c.end_ms));
    index.timeline = {sorted,ends};
  }
  return index.timeline;
}

function overlaps({sorted,ends}, start, end) {
  let lo = 0, hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (sorted[mid].start_ms < end) lo = mid + 1;
    else hi = mid;
  }
  const matches = [];
  for (let i = lo - 1; i >= 0 && ends[i] > start; --i) {
    if (sorted[i].end_ms > start) matches.push(sorted[i]);
  }
  return matches.reverse();
}

function referenceMatch(r, cue) {
  return r.matches[cue.ordinal-1];
}

function bestOverlap(index, cue) {
  const matches = overlaps(index, cue.start_ms, cue.end_ms);
  const exact = matches.filter(c => c.start_ms === cue.start_ms && c.end_ms === cue.end_ms);
  if (exact.length === 1) return exact[0];
  // Timings that differ slightly (another release, a few ms shift) still pair: take the line that shares
  // most of its time with this cue, when it clearly beats the next one. Signs and overlaps stay blank.
  const share = (c) => {
    const overlap = Math.min(c.end_ms, cue.end_ms) - Math.max(c.start_ms, cue.start_ms);
    return overlap / (Math.max(c.end_ms, cue.end_ms) - Math.min(c.start_ms, cue.start_ms) || 1);
  };
  const ranked = matches.map(c => [share(c), c]).sort((a, b) => b[0] - a[0]);
  if (!ranked.length || ranked[0][0] < 0.5) return null;
  return ranked.length === 1 || ranked[0][0] - ranked[1][0] >= 0.25 ? ranked[0][1] : null;
}

async function referenceText(r, cue) {
  const hit = r && referenceMatch(r,cue);
  if (!hit) return "—";
  const start = Math.floor((hit.ordinal-1) / 100) * 100;
  if (!r.pages.has(start)) r.pages.set(start, api(r.base + "/cues?start=" + start + "&limit=100")
    .catch(() => {
      r.pages.delete(start);
      if (r === reference) setStatus("playbackOpenStatus", "Comparison unavailable. You can still edit this track.", true);
      return null;
    }));
  const page = await r.pages.get(start);
  return page?.cues[hit.ordinal-1-start]?.text || "—";
}

async function loadTrackIndex(encoding = "auto") {
  const sessionId = state.session.session_id;
  const current = currentTrack();
  const trackId = state.track.id;
  const queryEncoding = encoding === "auto" ? "" : "?input_encoding=" + encodeURIComponent(encoding);
  const data = await api(`/api/playback/${sessionId}/tracks/${trackId}/index` + queryEncoding, {
    headers: {"X-Nyx-Reading":JSON.stringify(window.nyxReadingOptions())},
  });
  if (!current() || pendingTyping()) return;
  if (data.warnings?.length) setStatus("playbackOpenStatus", data.warnings.join(" "));
  state.cueCache.clear();
  state.selectedCueId = null;
  state.trackIndex = data;
  byId("playbackIssue").value = "all";
  refreshPlaybackReading();
  renderOcrFindings(data);
  state.revision = data.revision;
  byId("playbackCueTools").hidden = false;
  byId("playbackCueNavigation").hidden = false;
  byId("playbackFollowCue").hidden = !data.cue_count;
  byId("removePlaybackSubtitle").hidden = state.track.origin !== "manual";
  byId("playbackSaveDestination").hidden = false;
  renderSaveDestination(data.suggested_output);
  syncHistoryButtons(data);
  state.track.dirty = data.dirty;
  renderTrackTabs();
  if (data.draft_restored) {
    setStatus("playbackSaveStatus", "Recovered unsaved edits from the local draft.");
  } else {
    setStatus("playbackSaveStatus", "");
  }
  const query = byId("playbackCueSearch").value.trim();
  state.filteredOrdinals = null;
  createVirtualCueList();
  configureReference(true).catch(error => {
    if (current()) setStatus("playbackOpenStatus", error.message, true);
  });
  if (!current()) return;
  if (query) { await searchTrack(); return; }
  await renderCueWindow();
  if (current() && data.cue_count) await selectCue(data.review_required?.[0] || data.cues[0].id, {seek: false});
  sizeCueList();
}

function createVirtualCueList() {
  const viewport = byId("playbackCueViewport");
  const spacer = document.createElement("div");
  spacer.className = "playback-cue-spacer";
  spacer.style.position = "relative";
  spacer.style.height = `${Math.max(1, visibleCueCount()) * ROW_HEIGHT}px`;
  viewport.replaceChildren(spacer);
  viewport.scrollTop = 0;
}

function visibleCueCount() {
  return state.filteredOrdinals === null
    ? (state.trackIndex?.cue_count || 0)
    : state.filteredOrdinals.length;
}

function sourceOrdinalAt(displayIndex) {
  return state.filteredOrdinals === null
    ? displayIndex
    : state.filteredOrdinals[displayIndex];
}

function displayIndexForOrdinal(sourceOrdinal) {
  return state.filteredOrdinals === null
    ? sourceOrdinal
    : state.filteredOrdinals.indexOf(sourceOrdinal);
}

function currentWindowStart() {
  const viewport = byId("playbackCueViewport");
  const raw = Math.floor(viewport.scrollTop / ROW_HEIGHT) - 8;
  return Math.max(0, Math.min(Math.max(0, visibleCueCount() - WINDOW_SIZE), raw));
}

async function renderCueWindow() {
  if (!state.trackIndex || !state.track || !state.session) return;
  const trackId = state.track.id;
  const start = currentWindowStart();
  const sequence = ++state.cueSequence;
  let rows = [];
  const displayIndexes = Array.from(
    {length: Math.min(WINDOW_SIZE, visibleCueCount() - start)}, (_, offset) => start + offset,
  );
  const allCached = displayIndexes.map((displayIndex) => {
    const sourceOrdinal = sourceOrdinalAt(displayIndex);
    const cueId = state.trackIndex.cues[sourceOrdinal]?.id;
    return cueId ? state.cueCache.get(cueId) : null;
  });
  if (allCached.length && allCached.every(Boolean)) {
    rows = allCached;
  } else {
    if (state.filteredOrdinals !== null) return;
    const data = await api(
      `/api/playback/${state.session.session_id}/tracks/${trackId}/cues?start=${start}&limit=${WINDOW_SIZE}`,
    );
    if (sequence !== state.cueSequence || state.track?.id !== trackId || data.revision !== state.revision) return;
    data.cues.forEach((cue) => state.cueCache.set(cue.id, cue));
    rows = data.cues;
    syncHistoryButtons(data);
  }
  const spacer = byId("playbackCueViewport").querySelector(".playback-cue-spacer");
  if (!spacer) return;
  const ref = reference;
  const focused = document.activeElement?.dataset?.cueId;
  const buttons = rows.map((cue, offset) => cueElement(cue, start + offset, "—"));
  spacer.replaceChildren(...buttons);
  if (focused) {
    const target = buttons.find(row => row.dataset.cueId === focused);
    (target || byId("playbackCueViewport")).focus({preventScroll:true});
  }
  if (!ref) return;
  // A slow comparison page must never hold up the primary selection or overlay.
  rows.forEach((cue,i) => referenceText(ref, cue).then(original => {
    if (sequence === state.cueSequence && reference === ref) {
      setDirectionalText(buttons[i].querySelector(".cue-original"), original);
    }
  }));
}

function cueElement(cue, displayIndex, original) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "playback-cue-row";
  row.dataset.cueId = cue.id;
  row.setAttribute("aria-pressed", String(cue.id === state.selectedCueId));
  row.addEventListener("focus", () => setFollowCue(false, {announce:false}));
  row.style.position = "absolute";
  row.style.insetInline = "0";
  row.style.top = `${displayIndex * ROW_HEIGHT}px`;
  row.style.height = `${ROW_HEIGHT}px`;
  row.classList.toggle("active", cue.id === state.activeCueId);
  row.classList.toggle("selected", cue.id === state.selectedCueId);
  const number = document.createElement("span");
  number.className = "cue-number";
  number.textContent = String(cue.ordinal);
  const timing = document.createElement("time");
  timing.textContent = shortTime(cue.start);
  timing.dateTime = cue.start;
  timing.dir = "ltr";
  const text = document.createElement("span");
  text.className = "cue-text cue-edited";
  setDirectionalText(text, cue.text);
  const body = document.createElement("span");
  body.className = "cue-text cue-original";
  setDirectionalText(body, original);
  row.title = `${cue.start} → ${cue.end}`;
  row.append(number, timing, body, text);
  row.addEventListener("click", () => navigateToCue(cue.id));
  return row;
}

function shortTime(value) {
  // 0:00:44.44 -> 00:44.4 for the list column; the editor shows the full start and end.
  const match = String(value || "").match(/^(\d+):(\d{2}):(\d{2})[.,](\d)/);
  if (!match) return String(value || "");
  const hours = Number(match[1]);
  return `${hours ? `${hours}:` : ""}${match[2]}:${match[3]}.${match[4]}`;
}

async function ensureCue(cueId) {
  if (state.cueCache.has(cueId)) return state.cueCache.get(cueId);
  const ordinal = state.trackIndex.cues.findIndex((item) => item.id === cueId);
  if (ordinal < 0) return null;
  // Looking up the playing cue must not replace the page being browsed.
  const track = state.track, session = state.session.session_id;
  const data = await api(`/api/playback/${session}/tracks/${track.id}/cues?start=${ordinal}&limit=1`);
  if (state.track !== track || state.session?.session_id !== session || data.revision !== state.revision) return null;
  data.cues.forEach((cue) => state.cueCache.set(cue.id, cue));
  return state.cueCache.get(cueId) || null;
}

async function selectCue(cueId, {seek = false} = {}) {
  const sequence = ++selectionSequence, current = currentTrack();
  const cue = await ensureCue(cueId);
  if (!cue || !current() || sequence !== selectionSequence || hasTypedEdit()) return;
  state.selectedCueId = cueId;
  if (seek) {
    const safeInset = Math.min(0.08, Math.max(0.01, (cue.end_ms - cue.start_ms) / 4000));
    byId("playbackVideo").currentTime = cue.start_ms / 1000 + safeInset;
    byId("playbackVideo").pause();
    if (state.renderer) state.renderer.setCurrentTime(true, byId("playbackVideo").currentTime);
  }
  byId("playbackEditCueNumber").textContent = `${tr("Cue")} ${cue.ordinal}`;
  byId("playbackEditCueTiming").textContent = `${cue.start} → ${cue.end}`;
  showEditorOriginal(cue);
  byId("bitmapEvidence").hidden = state.track?.origin !== "ocr";
  byId("bitmapImage").hidden = true;
  byId("bitmapImage").removeAttribute("src");
  byId("bitmapStatus").textContent = "";
  setDirectionalText(byId("playbackCueText"), cue.text, {formValue: true});
  byId("playbackCueText").dataset.original = cue.original_text;
  refreshPlaybackReading();
  const legacy = byId("playbackLegacyEdit");
  legacy.hidden = !state.reviewRequired?.includes(cue.id);
  if (!legacy.hidden) {
    legacy.querySelector("span").textContent = "Earlier draft. Compare with the original below, then apply your correction.";
    setDirectionalText(legacy.querySelector("p"), cue.original_text);
  }
  byId("playbackCueEditor").hidden = false;
  drawFindings();
  updateRenderedRowStates();
}

// The read-only original line above the text box, so the editor never needs the list to make sense.
let editorOriginalSequence = 0;
async function showEditorOriginal(cue) {
  const sequence = ++editorOriginalSequence, ref = reference;
  const target = byId("playbackEditOriginal");
  if (!cue || !ref) { setDirectionalText(target, "—"); return; }
  try {
    const text = await referenceText(ref, cue);
    if (ref === reference && sequence === editorOriginalSequence) setDirectionalText(target, text);
  } catch (_error) {
    if (ref === reference && sequence === editorOriginalSequence) setDirectionalText(target, "—");
  }
}

function updateRenderedRowStates() {
  byId("playbackCueViewport").querySelectorAll(".playback-cue-row").forEach((row) => {
    row.classList.toggle("active", row.dataset.cueId === state.activeCueId);
    row.classList.toggle("selected", row.dataset.cueId === state.selectedCueId);
    row.setAttribute("aria-pressed", String(row.dataset.cueId === state.selectedCueId));
  });
}

function activeCuesAt(milliseconds) {
  return state.trackIndex ? overlaps(timeline(state.trackIndex), milliseconds, milliseconds + 1) : [];
}

function activeIndexAt(milliseconds) {
  return (activeCuesAt(milliseconds).at(-1)?.ordinal ?? 0) - 1;
}

async function updateActiveCue(force = false) {
  const video = byId("playbackVideo");
  byId("playbackCurrentTime").textContent = formatTime(video.currentTime || 0);
  const track = state.trackIndex;
  if (!track) return;
  const active = activeCuesAt(Math.floor((video.currentTime || 0) * 1000));
  if (!force && track.active?.length === active.length && active.every((cue,i) => track.active[i] === cue)) return;
  const primary = active.at(-1);
  const nextId = primary?.id || null;
  track.active = active;
  state.activeCueId = nextId;
  drawFindings();
  const current = () => track === state.trackIndex && track.active === active;
  const displayIndex = primary ? displayIndexForOrdinal(primary.ordinal-1) : -1;
  try {
    if (state.followCue && displayIndex >= 0) {
      state.programmaticScroll = true;
      centerCueRow(displayIndex);
      try { await renderCueWindow(); }
      finally { requestAnimationFrame(() => { state.programmaticScroll = false; }); }
      if (!current()) return;
    }
    const missing = active.filter(cue => !state.cueCache.has(cue.id));
    const pages = new Set(missing.map(cue => Math.floor((cue.ordinal-1) / WINDOW_SIZE) * WINDOW_SIZE));
    for (const start of pages) {
      const data = await api(`/api/playback/${state.session.session_id}/tracks/${state.track.id}/cues?start=${start}&limit=${WINDOW_SIZE}`);
      if (!current() || data.revision !== state.revision) return;
      data.cues.forEach(cue => state.cueCache.set(cue.id, cue));
    }
  } catch (error) {
    if (!current()) return;
    // Keep cached active lines, never the previous frame. Seeking retries the page.
    setStatus("playbackOpenStatus", error.message, true);
  }
  const rows = active.map(cue => state.cueCache.get(cue.id));
  if (!current()) return;
  const cue = rows.at(-1);
  if (!busy && !navigatingCue && state.followCue && cue && displayIndex >= 0 &&
      state.selectedCueId !== nextId && !hasTypedEdit() && document.activeElement !== byId("playbackCueText")) {
    await selectCue(nextId);
    if (!current()) return;
  }
  setDirectionalText(byId("playbackCurrentCue"), cue?.text || "—");
  const overlay = byId("playbackTextOverlay");
  const lines = state.renderer ? [] : rows.flatMap(row => row ? row.text.split("\n") : []);
  overlay.replaceChildren(...lines.map(value => {
    const line = document.createElement("span");
    setDirectionalText(line, value);
    return line;
  }));
  overlay.classList.toggle("visible", lines.length > 0);
  updateRenderedRowStates();
}

function playbackDraftControls(data) {
  const container = byId("playbackDraftControls");
  container.querySelector(".draft-controls")?.remove();
  const choices = data.draft_choices || [];
  if (!choices.length && !data.draft_id) return;
  const panel = document.createElement("span");
  panel.className = "draft-controls";
  const session = state.session.session_id;
  const track = state.track.id;
  const current = () => state.session?.session_id === session && state.track?.id === track;
  function button(label, action, id) {
    const element = document.createElement("button");
    element.type = "button";
    element.textContent = label;
    element.addEventListener("click", async () => {
      if (!current() || pendingTyping()) return;
      if (busy || navigatingCue) {
        setStatus("playbackSaveStatus", "Please wait for the current action to finish.", true);
        return;
      }
      if (action === "discard" && !window.confirm(tr("Discard these unsaved edits?"))) return;
      element.disabled = true;
      await editAction(async () => {
        try {
          const result = await api(`/api/playback/${session}/tracks/${track}/draft`, {
            method: "POST", body: JSON.stringify({action, id, revision: data.revision}),
          });
          if (!current()) return;
          state.track.dirty = result.dirty;
          state.cueCache.clear();
          await loadTrackIndex();
          if (!current()) return;
          renderTrackTabs();
          await refreshRendererContent();
          await updateActiveCue(true);
        } catch (error) {
          if (current()) setStatus("playbackSaveStatus", error.message);
        } finally {
          element.disabled = false;
        }
      });
    });
    panel.append(element);
  }
  if (choices.length) panel.textContent = tr("Choose a draft before editing.");
  for (const item of choices) {
    const label = tr("Restore draft {id} · revision {revision} · {count} edits")
      .replace("{id}", item.id.slice(0, 8)).replace("{revision}", item.revision).replace("{count}", item.count);
    button(label, "restore", item.id);
  }
  if (data.review_required?.length) {
    const go = document.createElement("button");
    go.type = "button";
    go.textContent = tr("Check recovered cues") + " · " + data.review_required.join(", ");
    go.addEventListener("click", () => {
      if (current() && !pendingTyping()) navigateToCue(data.review_required[0]);
    });
    panel.append(go);
  }
  if (data.draft_id) button(tr("Discard draft"), "discard", data.draft_id);
  container.append(panel);
}

function syncHistoryButtons(data) {
  state.reviewRequired = data.review_required || [];
  playbackDraftControls(data);
  byId("playbackUndo").disabled = !data.can_undo;
  byId("playbackRedo").disabled = !data.can_redo;
}

async function applyCueEdit(text) {
  return changeCue("edit", text);
}

async function historyAction(action) {
  if (pendingTyping()) return;
  return changeCue(action);
}

async function changeCue(action, text) {
  if (!state.session || !state.track || (action === "edit" && !state.selectedCueId)) return;
  const current = currentTrack(), revision = state.revision, selected = state.selectedCueId;
  const editor = byId("playbackCueText"), before = editor.value;
  const path = action === "edit" ? "cues/" + encodeURIComponent(selected) : action;
  const data = await api("/api/playback/" + state.session.session_id + "/tracks/" + state.track.id + "/" + path,
    {method:action === "edit" ? "PATCH" : "POST", body:JSON.stringify({revision, text})});
  if (!current() || revision !== state.revision) return;
  ++state.cueSequence;
  state.revision = data.revision;
  state.cueCache.set(data.cue.id, data.cue);
  const indexed = state.trackIndex?.cues[data.cue.ordinal - 1];
  if (indexed && indexed.id === data.cue.id) indexed.style_issue = Boolean(data.cue.reading?.issues.length);
  syncHistoryButtons(data);
  state.track.dirty = data.dirty;
  const candidate = state.session.tracks.find(item => item.id === state.track.id);
  if (candidate) candidate.dirty = data.dirty;
  renderTrackTabs();
  if (selected === state.selectedCueId && editor.value === before) {
    if (selected === data.cue.id) editor.value = data.cue.text;
    await selectCue(data.cue.id);
  }
  if (!current()) return;
  if (byId("playbackCueSearch").value.trim()) await searchTrack();
  else await renderCueWindow();
  if (!current()) return;
  await refreshRendererContent();
  if (!current()) return;
  await updateActiveCue(true);
  if (current()) setStatus("playbackSaveStatus", data.dirty ? "Unsaved edit stored in a local recovery draft." : "");
}

async function searchTrack() {
  if (!state.session || !state.track || !state.trackIndex) return;
  const query = byId("playbackCueSearch").value.trim();
  const searchingTrack = state.track, searchingSession = state.session?.session_id;
  if (!query) {
    state.filteredOrdinals = null;
    setStatus("playbackSearchStatus", "");
    createVirtualCueList();
    await renderCueWindow();
    return;
  }
  setFollowCue(false, {announce: false});
  const data = await api(
    `/api/playback/${state.session.session_id}/tracks/${state.track.id}/search?q=${encodeURIComponent(query)}&limit=2000`,
  );
  if (state.track !== searchingTrack || state.session?.session_id !== searchingSession || byId("playbackCueSearch").value.trim() !== query || data.revision !== state.revision) return;
  data.matches.forEach((cue) => state.cueCache.set(cue.id, cue));
  state.filteredOrdinals = data.matches.map((cue) => cue.ordinal - 1);
  createVirtualCueList();
  await renderCueWindow();
  if (state.track !== searchingTrack || state.revision !== data.revision || byId("playbackCueSearch").value.trim() !== query) return;
  if (!data.matches.some(c => c.id === state.selectedCueId) && !hasTypedEdit()) {
    if (data.matches.length) await selectCue(data.matches[0].id);
    else {state.selectedCueId = null; byId("playbackCueEditor").hidden = true;}
  }
  const count = data.matches.length, truncated = data.truncated;
  setStatus("playbackSearchStatus", () =>
    `${count} ${tr("matching cue(s)")}${truncated ? tr(" (first 2,000 shown)") : ""}`);
}

// The list fills the rest of the window under the player (whole rows, 4 to 16), so the video, the editor
// and the list are all on one screen once the workspace is scrolled into view.
function sizeCueList() {
  const workspace = byId("playbackWorkspace"), viewport = byId("playbackCueViewport");
  if (workspace.hidden) return;
  const offset = viewport.getBoundingClientRect().top - workspace.getBoundingClientRect().top;
  const rows = Math.max(4, Math.min(16, Math.floor((window.innerHeight - offset - 16) / ROW_HEIGHT)));
  viewport.style.blockSize = `${rows * ROW_HEIGHT}px`;
}

function centerCueRow(displayIndex) {
  const viewport = byId("playbackCueViewport");
  viewport.scrollTop = Math.max(0, (displayIndex + 0.5) * ROW_HEIGHT - viewport.clientHeight / 2);
}

function refreshPlaybackReading() {
  const cue = state.cueCache.get(state.selectedCueId);
  const label = byId("playbackCueReading");
  const pending = hasTypedEdit() || state.reviewRequired?.includes(cue?.id);
  label.textContent = cue ? window.nyxReadingLabel(cue.reading, pending, cue.speaker) : "";
  label.classList.toggle("has-issue", Boolean(cue?.reading?.issues.length && !pending));
}

function issueOrdinal(rows, currentId, filteredOrdinals, delta) {
  const count = filteredOrdinals?.length ?? rows.length;
  const ordinal = rows.findIndex(cue => cue.id === currentId);
  const current = filteredOrdinals ? filteredOrdinals.indexOf(ordinal) : ordinal;
  const start = current < 0 && delta < 0 ? 0 : current;
  for (let step = 1; step <= count; step++) {
    const index = (start + delta * step + count) % count;
    const source = filteredOrdinals ? filteredOrdinals[index] : index;
    if (rows[source].style_issue) return source;
  }
  return -1;
}

async function moveCue(delta) {
  if (!state.trackIndex?.cue_count) return;
  if (byId("playbackIssue").value === "style") {
    if (pendingTyping()) return;
    const rows = state.trackIndex.cues;
    const index = issueOrdinal(rows, state.selectedCueId || state.activeCueId, state.filteredOrdinals, delta);
    if (index < 0) {
      setStatus("playbackSearchStatus", "No matching style or readability warnings.");
      return;
    }
    setStatus("playbackSearchStatus", "");
    await navigateToCue(rows[index].id, index);
    return;
  }
  const count = visibleCueCount();
  if (!count) return;
  const currentId = state.selectedCueId || state.activeCueId;
  const ordinal = state.trackIndex.cues.findIndex(cue => cue.id === currentId);
  const current = displayIndexForOrdinal(ordinal);
  const index = sourceOrdinalAt(Math.max(0, Math.min(count - 1, current + delta)));
  const cueId = state.trackIndex.cues[index].id;
  await navigateToCue(cueId, index);
}

let navigatingCue = false;
async function navigateToCue(cueId, index = null) {
  if (navigatingCue || busy) {
    setStatus("playbackSaveStatus", "Please wait for the current action to finish.", true);
    return;
  }
  navigatingCue = true;
  const current = currentTrack();
  const editor = byId("playbackCueText");
  editor.readOnly = true;
  try {
    // Capture the edit while the old cue is still selected, before resetting
    // a filter or seeking. A rejected patch must leave the editor in place.
    if (hasTypedEdit() && state.reviewRequired?.includes(state.selectedCueId)) { pendingTyping(); return; }
    if (hasTypedEdit()) await applyCueEdit(editor.value);
    if (!current() || hasTypedEdit()) return;
    if (index !== null && state.filteredOrdinals !== null && !state.filteredOrdinals.includes(index)) {
      byId("playbackCueSearch").value = "";
      state.filteredOrdinals = null;
      createVirtualCueList();
    }
    await selectCue(cueId, {seek: true});
    if (current() && state.selectedCueId === cueId && index !== null) {
      centerCueRow(displayIndexForOrdinal(index));
      await renderCueWindow();
    }
  } catch (error) {
    setStatus("playbackSaveStatus", error.message, true);
  } finally {
    editor.readOnly = false;
    navigatingCue = false;
  }
}

// Text typed in the editor but not applied yet is applied before any save, so Save never drops it.
// If it cannot be applied, nothing is saved and the typed text stays on screen.
async function applyTypedEditBeforeSave() {
  if (!hasTypedEdit()) return true;
  if (state.reviewRequired?.includes(state.selectedCueId)) { pendingTyping(); return false; }
  try {
    await applyCueEdit(byId("playbackCueText").value);
    return !hasTypedEdit();
  } catch (error) {
    setStatus("playbackSaveStatus", () => `${tr("The typed edit could not be applied, so nothing was saved:")} ${tr(error.message)}`, true);
    return false;
  }
}

function selectedCuePosition() {
  const selectedCueId = state.selectedCueId;
  const selectedOrdinal = selectedCueId && state.trackIndex
    ? state.trackIndex.cues.findIndex((cue) => cue.id === selectedCueId)
    : -1;
  return [selectedCueId, selectedOrdinal];
}

// After a save reloads the list, go back to the line the user was on (not line 1).
async function restoreSelectedCue(selectedCueId, selectedOrdinal) {
  if (!state.trackIndex?.cue_count || selectedOrdinal < 0) return;
  const restoredIndex = state.trackIndex.cues.findIndex((cue) => cue.id === selectedCueId);
  const cueIndex = restoredIndex >= 0 ? restoredIndex : Math.min(selectedOrdinal, state.trackIndex.cue_count - 1);
  const cueId = state.trackIndex.cues[cueIndex].id;
  const visible = displayIndexForOrdinal(cueIndex);
  if (visible >= 0) {
    centerCueRow(visible);
    await renderCueWindow();
    await selectCue(cueId, {seek: false});
  }
  await updateActiveCue(true);
}

async function saveTrack() {
  if (!state.session || !state.track) return;
  if (!(await applyTypedEditBeforeSave())) return;
  const [selectedCueId, selectedOrdinal] = selectedCuePosition();
  const trackId = state.track.id, current = currentTrack();
  let saved = "";
  try {
    const data = await api(
      `/api/playback/${state.session.session_id}/tracks/${trackId}/save`,
      {method: "POST", body: JSON.stringify({revision: state.revision})},
    );
    if (!current()) return;
    saved = () => savedDraftStatus(tr("Saved reviewed copy:") + " " + data.output_path, data);
    state.revision = data.revision;
    syncHistoryButtons(data);
    const session = await api("/api/playback/" + state.session.session_id);
    if (!current() || pendingTyping()) return;
    state.session = session;
    state.track = state.session.tracks.find((item) => item.id === trackId) || state.track;
    renderTrackTabs();
    state.cueCache.clear();
    await loadTrackIndex();
    await restoreSelectedCue(selectedCueId, selectedOrdinal);
    await refreshRendererContent();
    setStatus("playbackSaveStatus", saved, Boolean(data.draft_warning));
  } catch (error) {
    setStatus("playbackSaveStatus", () => [runtimeText(saved), runtimeText(error.message)].filter(Boolean).join(" · "), true);
  }
}

function savedDraftStatus(message, data) {
  return data.draft_warning ? message + " " + tr("Copy saved. The old draft remains. Check the saved copy before restoring edits.") : message;
}

async function saveAllTracks() {
  if (!state.session) return;
  const current = currentTrack();
  if (!(await applyTypedEditBeforeSave())) return;
  const [selectedCueId, selectedOrdinal] = selectedCuePosition();
  let result = "";
  try {
    const data = await api(`/api/playback/${state.session.session_id}/save`, {
      method: "POST", body: JSON.stringify({}),
    });
    if (!current() || pendingTyping()) return;
    state.session = data.session;
    renderTrackTabs();
    const failed = (data.failed_tracks || []).map(id => data.session.tracks.find(item => item.id === id)?.filename || id);
    result = () => savedDraftStatus(failed.length
      ? tr("Saved edited tracks:") + " " + data.saved + ". " + tr("Tracks still unsaved:") + " " + failed.join(", ")
      : data.saved ? tr("Saved edited tracks:") + " " + data.saved : tr("No edited tracks need saving."), data);
    if (state.track && !state.track.needs_ocr) {
      state.track = state.session.tracks.find(item => item.id === state.track.id) || state.track;
      state.cueCache.clear();
      await loadTrackIndex();
      await restoreSelectedCue(selectedCueId, selectedOrdinal);
      await refreshRendererContent();
    }
    setStatus("playbackSaveStatus", result, Boolean(failed.length || data.draft_warning));
  } catch (error) {
    setStatus("playbackSaveStatus", () => [runtimeText(result), runtimeText(error.message)].filter(Boolean).join(" · "), true);
  }
}

async function removeManualTrack() {
  if (pendingTyping()) return;
  const current = currentTrack();
  if (!state.session || !state.track) return;
  const trackId = state.track.id;
  try {
    const data = await api(
      `/api/playback/${state.session.session_id}/subtitles/${trackId}`,
      {method: "DELETE", body: JSON.stringify({})},
    );
    if (!current() || pendingTyping()) return;
    state.session = data.session;
    renderTrackTabs();
    if (state.session.selected_id) await selectTrack(state.session.selected_id);
    else await clearTrackWorkspace(tr("No subtitle selected. Add a subtitle file to continue."));
  } catch (error) {
    setStatus("playbackSaveStatus", error.message, true);
  }
}

function updatePreparation(playback) {
  setStatus("playbackPreparationMessage", playback.message || "Preparing playback…", Boolean(playback.error));
  byId("playbackPreparationProgress").value = playback.progress || 0;
  byId("playbackPreparationProgress").hidden = Boolean(playback.ready);
  byId("cancelPlaybackPreparation").hidden = !playback.cancellable;
  if (playback.error) setStatus("playbackPreparationMessage", () => `${runtimeText(playback.message)} ${playback.error}`, true);
}

async function waitForPreparation() {
  clearTimeout(state.preparationTimer);
  if (!state.session) return;
  try {
    const id = state.session.session_id;
    const session = await api("/api/playback/" + id);
    if (state.session?.session_id !== id) return;
    updatePreparation(session.playback);
    state.session.playback = session.playback;
    if (session.playback.ready) {
      const video = byId("playbackVideo");
      video.src = `/api/playback/${session.session_id}/media`;
      video.load();
      return;
    }
    if (["failed", "cancelled"].includes(session.playback.state)) return;
    state.preparationTimer = setTimeout(waitForPreparation, 350);
  } catch (error) {
    setStatus("playbackPreparationMessage", error.message, true);
  }
}

async function beginPlaybackPreparation() {
  updatePreparation(state.session.playback);
  if (state.session.playback.ready) {
    await waitForPreparation();
    return;
  }
  try {
    const result = await api(`/api/playback/${state.session.session_id}/prepare`, {
      method: "POST", body: JSON.stringify({}),
    });
    updatePreparation(result);
    await waitForPreparation();
  } catch (error) {
    setStatus("playbackPreparationMessage", error.message, true);
  }
}

// Duplicating a tab copies sessionStorage. Only the lock holder may reattach.
const sessionKey = "nyx.playback";
let releaseClaim = null;
function forgetPlayback() {
  releaseClaim?.();
  releaseClaim = null;
  try { sessionStorage.removeItem(sessionKey); } catch { /* storage disabled */ }
}

function claimPlayback(id) {
  if (!navigator.locks?.request) return false;
  return new Promise(resolve => {
    navigator.locks.request("nyx.playback." + id, {ifAvailable:true}, lock => {
      if (!lock) { resolve(false); return; }
      sessionStorage.setItem(sessionKey, id);
      return new Promise(release => { releaseClaim = release; resolve(true); });
    }).catch(() => resolve(false));
  });
}

async function resumePlayback() {
  let id;
  try { id = sessionStorage.getItem(sessionKey); } catch { return; }
  if (!id || state.session) return;
  if (!/^[A-Za-z0-9_-]+$/.test(id) || !(await claimPlayback(id))) {
    forgetPlayback();
    setStatus("playbackOpenStatus", "Cannot resume here. Check the original tab before reopening the track.", true);
    return;
  }
  await openPlayback({resumeId:id});
}

async function openPlayback({mediaPathOverride = "", subtitlePath = "", resumeId = ""} = {}) {
  if (pendingTyping()) return;
  const requested = !subtitlePath && pendingPair === pair ? pendingPair : null;
  const mediaPath = mediaPathOverride || byId("playbackMediaPath").value.trim();
  if (!mediaPath && !resumeId) {
    setStatus("playbackOpenStatus", "Choose a local media file first.", true);
    return;
  }
  byId("playbackMediaPath").value = mediaPath;
  setStatus("playbackOpenStatus", "Inspecting media and subtitle tracks…");
  try {
    if (!resumeId) await closePlayback({quiet: true});
    const session = resumeId ? await api("/api/playback/" + resumeId) : await api("/api/playback/open", {
      method: "POST",
      body: JSON.stringify({
        media_path: mediaPath,
        preferred_languages: languageValues(byId("playbackPreferredLanguages").value),
      }),
    });
    const claimed = resumeId || await claimPlayback(session.session_id);
    state.session = session;
    await clearTrackWorkspace(tr("No subtitle selected. Add a subtitle file to continue."));
    setFollowCue(true, {announce: false});
    byId("playbackWorkspace").hidden = false;
    chosenReferenceId = null;
    // The workspace is the whole tool once a video is open: bring it to the top of the window.
    byId("playbackWorkspace").scrollIntoView({block: "start"});
    setTrackLoading(true, "Loading media and the selected subtitle track…");
    byId("playbackMediaName").translate = false;
    byId("playbackMediaName").textContent = session.media_name;
    showDiscoveryNote();
    let selectedTrackId = session.selected_id;
    if (subtitlePath) {
      setStatus("playbackOpenStatus", "Adding the translated subtitle to review…");
      const added = await api(`/api/playback/${session.session_id}/subtitles/add`, {
        method: "POST", body: JSON.stringify({path:subtitlePath}),
      });
      state.session = added.session;
      selectedTrackId = added.track.id;
    }
    setStatus("playbackOpenStatus", `${state.session.tracks.length} subtitle track(s) discovered.`);
    renderTrackTabs();
    if (resumeId) await waitForPreparation();
    else await beginPlaybackPreparation();
    if (selectedTrackId) await selectTrack(selectedTrackId);
    else setTrackLoading(false);
    if (requested) { pendingPair = null; await inspectPair(requested); }
    if (!claimed) setStatus("playbackOpenStatus", "Close playback before reloading to release your draft.", true);
  } catch (error) {
    setTrackLoading(false);
    if (resumeId && !state.session) {
      forgetPlayback();
      setStatus("playbackOpenStatus", "Session unavailable. Reopen the same video and subtitle to recover applied edits.", true);
    } else setStatus("playbackOpenStatus", error.message, true);
  }
}

async function closePlayback({quiet = false} = {}) {
  if (pendingTyping()) return;
  forgetPlayback();
  clearTimeout(state.preparationTimer);
  clearTimeout(state.ocrTimer);
  const sessionId = state.session?.session_id;
  window.nyxEncodingChoices("playbackEncodingChoices");
  state.session = null;
  await clearTrackWorkspace(tr("Choose an editable text track."));
  const video = byId("playbackVideo");
  if (state.frameCallback !== null && video.cancelVideoFrameCallback) {
    video.cancelVideoFrameCallback(state.frameCallback);
  }
  state.frameCallback = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
  byId("playbackWorkspace").hidden = true;
  if (sessionId) {
    try { await api(`/api/playback/${sessionId}`, {method: "DELETE"}); } catch (_error) { /* expired */ }
  }
  if (!quiet) setStatus("playbackOpenStatus", "Playback review closed.");
}

function followVideoFrames() {
  const video = byId("playbackVideo");
  if (!video.requestVideoFrameCallback || video.paused || video.ended) {
    state.frameCallback = null;
    return;
  }
  state.frameCallback = video.requestVideoFrameCallback(() => {
    updateActiveCue().catch(() => {});
    followVideoFrames();
  });
}

async function addSubtitle() {
  if (pendingTyping()) return;
  const current = currentTrack();
  if (!state.session) return;
  const path = byId("playbackSubtitlePath").value.trim();
  if (!path) return;
  try {
    const result = await api(`/api/playback/${state.session.session_id}/subtitles/add`, {
      method: "POST", body: JSON.stringify({path}),
    });
    if (!current() || pendingTyping()) return;
    state.session = result.session;
    renderTrackTabs();
    byId("playbackAddSubtitle").hidden = true;
    await selectTrack(result.track.id);
  } catch (error) {
    setStatus("playbackOpenStatus", error.message, true);
  }
}

async function runOcr() {
  if (!state.session || !state.track) return;
  const selected = currentTrack(), language = byId("playbackOcrLanguage").value;
  const current = () => selected() && language === byId("playbackOcrLanguage").value;
  try {
    const data = await api(
      `/api/playback/${state.session.session_id}/tracks/${state.track.id}/ocr`,
      {
        method: "POST",
        body: JSON.stringify({
          language: byId("playbackOcrLanguage").value,
          allow_download: byId("playbackOcrDownload").checked,
          install_runtime: byId("playbackOcrInstall").checked,
        }),
      },
    );
    if (!current()) return;
    updateOcrStatus(data);
    pollOcr(current, data.task_id);
  } catch (error) {
    if (current()) setStatus("playbackOcrStatus", error.message, true);
  }
}

function updateOcrStatus(data) {
  setStatus(
    "playbackOcrStatus",
    data.error ? () => `${runtimeText(data.message)} ${tr(data.error)}` : data.message,
    Boolean(data.error),
  );
  byId("runPlaybackOcr").disabled = data.state === "running";
}

async function pollOcr(current, taskId) {
  clearTimeout(state.ocrTimer);
  if (!current()) return;
  const parentTrackId = state.track.id;
  try {
    const data = await api(
      `/api/playback/${state.session.session_id}/tracks/${parentTrackId}/ocr`,
    );
    if (!current()) return;
    if (data.task_id !== taskId) {
      byId("runPlaybackOcr").disabled = false;
      setStatus("playbackOcrStatus", "");
      return;
    }
    updateOcrStatus(data);
    if (data.state === "completed" && data.result_track_id) {
      const session = await api("/api/playback/" + state.session.session_id);
      if (!current() || pendingTyping()) return;
      state.session = session;
      renderTrackTabs();
      await editAction(() => selectTrack(data.result_track_id));
      return;
    }
    if (data.state === "running") state.ocrTimer = setTimeout(() => pollOcr(current, taskId), 500);
  } catch (error) {
    if (current()) {
      byId("runPlaybackOcr").disabled = false;
      setStatus("playbackOcrStatus", error.message, true);
    }
  }
}

function installEvents() {
  window.addEventListener("nyx:bilingual-pair", event => { pair = event.detail; pendingPair = null; clearFindings(); });
  window.addEventListener("nyx:inspect-suggestions", () => editAction(() => inspectPair(pair)));
  for (const [id, decision] of [["pbAccept","accept"],["pbReject","reject"],["pbKeep","keep"]]) {
    byId(id).addEventListener("click", () => {
      const row = findings?.current;
      if (row) reviewCall("playback-decide", {id:row.id, cue_id:row.cue_id, decision});
    });
  }
  byId("pbRefresh").addEventListener("click", () => reviewCall("playback-status"));
  byId("pbExport").addEventListener("click", () => reviewCall("playback-export"));
  byId("pbPreview").addEventListener("click", () => editAction(async () => {
    const binding = findings;
    if (!binding?.exportPath || binding.busy) return;
    if (hasTypedEdit()) { setStatus("pbDecisionStatus", "Apply or discard the typed edit first.", true); return; }
    try {
      const added = await api(`/api/playback/${binding.session}/subtitles/add`, {
        method:"POST",body:JSON.stringify({path:binding.exportPath})
      });
      if (findings !== binding) return;
      state.session = added.session; await selectTrack(added.track.id); await updateActiveCue(true);
    } catch(e) { if (findings === binding) setStatus("pbDecisionStatus",e.message,true); }
  }));
  byId("pbNext").addEventListener("click", async () => {
    if (busy || navigatingCue) return;
    if (!findings || hasTypedEdit()) { setStatus("pbDecisionStatus", "Apply or discard the typed edit first.", true); return; }
    const rows = findings.data.findings, index = rows.indexOf(findings.current);
    const next = [...rows.slice(index + 1), ...rows.slice(0,index + 1)].find(row => !row.decision && !row.optional);
    if (next) { await selectCue(next.cue_id,{seek:true}); await updateActiveCue(true); }
  });
  byId("playbackReviewTab").addEventListener("click", () => setMode("playback"));
  byId("subtitleReviewTab").addEventListener("click", () => setMode("subtitle"));
  [byId("playbackReviewTab"), byId("subtitleReviewTab")].forEach((tab, index, tabs) => {
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const rtl = document.documentElement.dir === "rtl";
      let next = index;
      if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      else if (event.key === (rtl ? "ArrowLeft" : "ArrowRight")) next = (index + 1) % tabs.length;
      else next = (index - 1 + tabs.length) % tabs.length;
      setMode(next === 0 ? "playback" : "subtitle");
    });
  });
  byId("openPlaybackReview").addEventListener("click", () => editAction(openPlayback));
  byId("closePlaybackReview").addEventListener("click", () => editAction(closePlayback));
  byId("cancelPlaybackPreparation").addEventListener("click", async () => {
    if (!state.session) return;
    const data = await api(`/api/playback/${state.session.session_id}/cancel`, {
      method: "POST", body: JSON.stringify({}),
    });
    updatePreparation(data);
  });
  byId("showAddPlaybackSubtitle").addEventListener("click", () => {
    byId("playbackAddSubtitle").hidden = !byId("playbackAddSubtitle").hidden;
  });
  byId("addPlaybackSubtitle").addEventListener("click", () => editAction(addSubtitle));
  byId("nextOcrIssue").addEventListener("click", () => {
    const issues = state.trackIndex?.ocr_issues;
    if (!issues?.length) return;
    const id = issues.find(value => Number(value) > Number(state.selectedCueId)) || issues[0];
    navigateToCue(id, state.trackIndex.cues.findIndex(cue => cue.id === id));
  });
  byId("playbackOcrLanguage").addEventListener("change", () => {
    clearTimeout(state.ocrTimer);
    byId("runPlaybackOcr").disabled = false;
    setStatus("playbackOcrStatus", "");
  });
  byId("runPlaybackOcr").addEventListener("click", () => editAction(runOcr));
  byId("playbackTrackTabs").addEventListener("change", (event) => {
    const trackId = event.target.value;
    if (!trackId || trackId === state.track?.id) return;
    if (busy || navigatingCue || hasTypedEdit()) {
      event.target.value = state.track?.id || "";
      setStatus("playbackSaveStatus", busy || navigatingCue ?
        "Please wait for the current action to finish." : "Apply or discard the typed edit first.", true);
      return;
    }
    editAction(() => selectTrack(trackId));
  });
  byId("playbackCueSearch").addEventListener("input", () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(
      () => searchTrack().catch((error) => setStatus("playbackSearchStatus", error.message, true)),
      180,
    );
  });
  byId("playbackReference").addEventListener("change", (event) => {
    chosenReferenceId = event.target.value;  // "" keeps "No comparison" until the video is closed
    configureReference().catch(e => setStatus("playbackOpenStatus",e.message,true));
  });
  byId("playbackFollowCue").addEventListener("click", () => setFollowCue(!state.followCue));
  byId("playbackPreviousCue").addEventListener("click", () => moveCue(-1));
  byId("playbackNextCue").addEventListener("click", () => moveCue(1));
  byId("playbackCueText").addEventListener("input", refreshPlaybackReading);
  byId("playbackIssue").addEventListener("change", () => setStatus("playbackSearchStatus", ""));
  byId("playbackUndo").addEventListener("click", () => editAction(() => historyAction("undo")));
  byId("playbackRedo").addEventListener("click", () => editAction(() => historyAction("redo")));
  byId("savePlaybackSubtitle").addEventListener("click", () => editAction(saveTrack));
  byId("saveAllPlaybackSubtitles").addEventListener("click", () => editAction(saveAllTracks));
  byId("removePlaybackSubtitle").addEventListener("click", () => editAction(removeManualTrack));
  byId("inspectBitmap").addEventListener("click", async () => {
    const row = state.cueCache.get(state.selectedCueId);
    if (!row || !state.track || state.track.origin !== "ocr") return;
    const track = state.track, session = state.session;
    const current = () => state.track === track && state.session === session && state.selectedCueId === row.id;
    byId("bitmapStatus").textContent = tr("Loading original bitmap…");
    try {
      const data = await api(`/api/playback/${session.session_id}/tracks/${track.id}/bitmap/${row.ordinal}`);
      if (!current()) return;
      byId("bitmapImage").src = data.preview;
      byId("bitmapImage").hidden = false;
      byId("bitmapStatus").textContent = [data.language, data.model, data.confidence == null ? null : Math.round(data.confidence) + "%", ...data.warnings].filter(Boolean).join(" · ");
    } catch (error) {
      if (current()) byId("bitmapStatus").textContent = error.message;
    }
  });
  byId("playbackCueEditor").addEventListener("submit", (event) => {
    event.preventDefault();
    editAction(() => applyCueEdit(byId("playbackCueText").value));
  });
  byId("playbackRestoreCue").addEventListener("click", () => {
    if (hasTypedEdit() && !window.confirm(tr("Discard the text being typed?"))) return;
    editAction(() => applyCueEdit(byId("playbackCueText").dataset.original || ""));
  });
  let scrollTimer = null;
  byId("playbackCueViewport").addEventListener("wheel", () => setFollowCue(false, {announce: false}), {passive: true});
  byId("playbackCueViewport").addEventListener("scroll", () => {
    if (!state.programmaticScroll && document.activeElement === byId("playbackCueViewport")) {
      setFollowCue(false, {announce: false});
    }
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(() => renderCueWindow().catch(() => {}), 40);
  });
  byId("playbackCueText").addEventListener("focus", () => setFollowCue(false, {announce: false}));
  window.addEventListener("nyx:open-playback-review", (event) => {
    setMode("playback", {focus:false});
    editAction(() => openPlayback({
      mediaPathOverride:event.detail?.mediaPath || "",
      subtitlePath:event.detail?.subtitlePath || "",
    }));
  });
  byId("playbackVideo").addEventListener("timeupdate", () => updateActiveCue());
  byId("playbackVideo").addEventListener("seeked", () => updateActiveCue(true));
  byId("playbackVideo").addEventListener("play", followVideoFrames);
  byId("playbackVideo").addEventListener("play", drawFindings);
  byId("playbackVideo").addEventListener("pause", () => {
    drawFindings();
    const video = byId("playbackVideo");
    if (state.frameCallback !== null && video.cancelVideoFrameCallback) {
      video.cancelVideoFrameCallback(state.frameCallback);
    }
    state.frameCallback = null;
  });
  byId("playbackWorkspace").addEventListener("keydown", (event) => {
    if (!state.session || !event.ctrlKey || event.altKey || event.isComposing) return;
    const key = event.key.toLowerCase();
    if (key === "s") {
      event.preventDefault();
      editAction(saveTrack);
    } else if (event.target.closest("input, textarea, [contenteditable]")) {
      return;
    } else if (key === "z" && !event.shiftKey) {
      event.preventDefault();
      editAction(() => historyAction("undo"));
    } else if (key === "y" || (key === "z" && event.shiftKey)) {
      event.preventDefault();
      editAction(() => historyAction("redo"));
    }
  });
  window.addEventListener("resize", () => sizeCueList());
  window.addEventListener("beforeunload", event => {
    if (hasTypedEdit() || navigatingCue || busy) { event.preventDefault(); event.returnValue = ""; }
  });
  window.addEventListener("pagehide", event => {
    if (event.persisted) return;
    releaseClaim?.();
    destroyRenderer();
  });
  document.addEventListener("nyx:languagechange", localizePlaybackDynamic);
}

installEvents();
setMode("playback", {focus: false});
editAction(resumePlayback);
