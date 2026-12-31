/* AvianVisitors frame settings.
   Everything here is progressive: without this script the forms still post
   and redirect. With it, saves happen in place, the frame's state is shown
   live, and the screen margins can be adjusted against a preview. */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

/* ---------- toast ---------- */
let toastTimer = 0;
function toast(text, kind = 'ok') {
  const el = $('#toast');
  if (!el || !text) return;
  el.textContent = text;
  el.dataset.kind = kind;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), kind === 'error' ? 7000 : 3500);
}

/* ---------- small form helpers ---------- */
function updateRangeOutputs(root = document) {
  $$('input[type="range"][data-value-for]', root).forEach((input) => {
    const output = $(`[data-output-for="${input.dataset.valueFor}"]`);
    if (output) output.textContent = input.value;
  });
}

function setValue(name, value) {
  const field = $(`[name="${name}"]`);
  if (!field) return;
  if (field.type === 'checkbox') field.checked = Boolean(value);
  else field.value = value;
  field.dispatchEvent(new Event('change', { bubbles: true }));
}

function updateModeSections() {
  const modeField = $('[name="content_mode"]');
  const mode = modeField ? modeField.value : 'birds';
  const paintings = mode === 'paintings' || mode === 'vangogh';
  $$('.paintings-only').forEach((el) => { el.hidden = !paintings; });
  $$('.birds-only').forEach((el) => { el.hidden = paintings; });
  $$('[data-preset]').forEach((button) => {
    const windowField = $('[name="window_mode"]');
    const current = paintings ? 'paintings' : `birds-${windowField ? windowField.value : 'today'}`;
    button.setAttribute('aria-pressed', String(button.dataset.preset === current));
  });
  if (paintings) applyEditorPreview();
}

/* ---------- saving without leaving the page ---------- */
async function postForm(form, submitter) {
  const isUpload = (form.enctype || '').includes('multipart');
  const data = new FormData(form);
  if (submitter && submitter.name) data.append(submitter.name, submitter.value);
  const options = { method: 'POST', headers: { 'X-Requested-With': 'fetch' } };
  options.body = isUpload ? data : new URLSearchParams(data);
  // Not form.action: the save buttons are named "action" and shadow it.
  const response = await fetch(form.getAttribute('action'), options);
  let payload = {};
  try { payload = await response.json(); } catch (error) { /* non-JSON answer */ }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `The frame answered ${response.status}`);
  }
  return payload;
}

function wireAsyncForms() {
  $$('form[data-async]').forEach((form) => {
    form.addEventListener('submit', async (event) => {
      if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
        event.preventDefault();
        return;
      }
      event.preventDefault();
      const submitter = event.submitter;
      const buttons = $$('button', form);
      buttons.forEach((button) => { button.disabled = true; });
      if (submitter) submitter.classList.add('busy');
      try {
        const payload = await postForm(form, submitter);
        toast(payload.message || 'Saved');
        if (payload.redraw) expectRedraw();
        if (form.hasAttribute('data-reload')) {
          window.location.reload();
          return;
        }
      } catch (error) {
        toast(error.message || 'Could not save', 'error');
      } finally {
        buttons.forEach((button) => { button.disabled = false; });
        if (submitter) submitter.classList.remove('busy');
      }
    });
  });
}

/* ---------- live frame status ---------- */
const status = { rendering: false, previewVersion: -1, waitingUntil: 0, timer: 0, failures: 0 };

function formatWhen(epochSeconds) {
  if (!epochSeconds) return 'not drawn yet';
  const then = new Date(epochSeconds * 1000);
  const minutes = Math.round((Date.now() - then.getTime()) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const sameDay = then.toDateString() === new Date().toDateString();
  const time = then.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return sameDay ? `at ${time}` : `${then.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${time}`;
}

function setStatus(state, text) {
  const box = $('#frame-status');
  const label = $('#frame-status-text');
  if (!box || !label) return;
  box.dataset.state = state;
  label.textContent = text;
}

function expectRedraw() {
  // A redraw starts a moment after the request; show it right away.
  status.waitingUntil = Date.now() + 20000;
  setStatus('busy', boundary.on ? 'Drawing the red box on the frame…' : 'Redrawing the frame…');
  schedulePoll(1500);
}

function schedulePoll(delay) {
  clearTimeout(status.timer);
  status.timer = setTimeout(pollStatus, delay);
}

async function pollStatus() {
  if (document.hidden) { schedulePoll(4000); return; }
  try {
    const response = await fetch('/api/status', { cache: 'no-store' });
    const data = await response.json();
    status.failures = 0;
    const waiting = Date.now() < status.waitingUntil;
    // The frame itself says whether it is holding the red box, so the page
    // stays right after a reload, on a second device, or once the hold ends.
    const sending = Date.now() < boundary.settleUntil;
    if (!sending) setBoundaryMode(Boolean(data.boundary) || (boundary.on && (data.rendering || waiting)));
    const drawing = boundary.on ? 'Drawing the red box on the frame…' : 'Redrawing the frame…';
    if (data.rendering) {
      status.waitingUntil = 0;
      setStatus('busy', drawing);
    } else if (waiting) {
      setStatus('busy', drawing);
    } else if (boundary.on) {
      setStatus('idle', 'Boundary mode: the red box is on the frame');
    } else {
      setStatus('idle', `Frame drawn ${formatWhen(data.last_refresh)}`);
    }
    if (status.rendering && !data.rendering) toast(boundary.on ? 'Red box updated on the frame' : 'Frame updated');
    status.rendering = Boolean(data.rendering);
    if (data.preview_version !== status.previewVersion) {
      status.previewVersion = data.preview_version;
      loadMarginPreview(data.preview_version);
    }
    schedulePoll(data.rendering || waiting ? 2000 : (boundary.on ? 4000 : 8000));
  } catch (error) {
    status.failures += 1;
    setStatus('offline', 'Frame not reachable');
    schedulePoll(Math.min(30000, 4000 * status.failures));
  }
}

/* ---------- screen margins ---------- */
const MARGIN_NAMES = ['margin_left', 'margin_top', 'margin_right', 'margin_bottom'];

/* Boundary mode: the frame shows the red box and rulers, and follows the
   sliders. The panel needs about half a minute per picture, so a change is
   sent only once the sliders have been still for a moment, and the frame
   keeps just the newest one. */
const boundary = { on: false, timer: 0, sent: '', settleUntil: 0 };
const BOUNDARY_SETTLE_MS = 1200;

function setBoundaryMode(on) {
  boundary.on = on;
  const block = $('#boundary-mode');
  if (!block) return;
  block.dataset.on = String(on);
  const show = (selector, visible) => { const node = $(selector); if (node) node.hidden = !visible; };
  show('#boundary-pill', on);
  show('#boundary-note', on);
  show('#boundary-off', on);
  show('#boundary-on', !on);
  if (!on) { clearTimeout(boundary.timer); boundary.sent = ''; }
}

function boundaryKey() {
  const values = marginValues();
  return MARGIN_NAMES.map((name) => values[name]).join(',');
}

function queueBoundaryUpdate() {
  if (!boundary.on) return;
  clearTimeout(boundary.timer);
  boundary.timer = setTimeout(async () => {
    const key = boundaryKey();
    if (!boundary.on || key === boundary.sent) return;
    boundary.sent = key;
    boundary.settleUntil = Date.now() + 4000;
    try {
      const response = await fetch('/api/margins', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
        body: JSON.stringify({ action: 'boundary_update', ...marginValues() }),
      });
      if (!response.ok) throw new Error('update failed');
      expectRedraw();
    } catch (error) {
      boundary.sent = '';
      toast('Could not update the red box on the frame', 'error');
    }
  }, BOUNDARY_SETTLE_MS);
}

function marginInputs() {
  const inputs = {};
  MARGIN_NAMES.forEach((name) => { inputs[name] = document.getElementById(name); });
  return inputs;
}

function marginValues() {
  const inputs = marginInputs();
  const values = {};
  MARGIN_NAMES.forEach((name) => { values[name] = inputs[name] ? Number(inputs[name].value) || 0 : 0; });
  return values;
}

function drawMarginBox() {
  const stage = $('#margin-stage');
  const box = $('#margin-box');
  if (!stage || !box) return;
  const width = Number(stage.dataset.panelW) || 1200;
  const height = Number(stage.dataset.panelH) || 1600;
  const values = marginValues();
  box.style.left = `${(values.margin_left / width) * 100}%`;
  box.style.right = `${(values.margin_right / width) * 100}%`;
  box.style.top = `${(values.margin_top / height) * 100}%`;
  box.style.bottom = `${(values.margin_bottom / height) * 100}%`;
  const inputs = marginInputs();
  let dirty = false;
  MARGIN_NAMES.forEach((name) => {
    const input = inputs[name];
    if (!input) return;
    const number = $(`[data-number-for="${name}"]`);
    if (number && document.activeElement !== number) number.value = input.value;
    if (input.value !== input.dataset.saved) dirty = true;
  });
  const pill = $('#margin-dirty');
  if (pill) pill.hidden = !dirty;
}

function loadMarginPreview(version) {
  const image = $('#margin-preview');
  const empty = $('#margin-empty');
  if (!image) return;
  if (!version) {
    image.removeAttribute('src');
    if (empty) empty.hidden = false;
    return;
  }
  const next = new Image();
  next.onload = () => {
    image.src = next.src;
    if (empty) empty.hidden = true;
  };
  next.onerror = () => { if (empty) empty.hidden = false; };
  next.src = `/preview.jpg?v=${version}`;
}

async function marginAction(action, button) {
  const inputs = marginInputs();
  if (action === 'reset') {
    MARGIN_NAMES.forEach((name) => { if (inputs[name]) inputs[name].value = inputs[name].dataset.saved; });
    drawMarginBox();
    queueBoundaryUpdate();
    return;
  }
  const buttons = $$('[data-margin-action]');
  buttons.forEach((each) => { each.disabled = true; });
  button.classList.add('busy');
  try {
    const response = await fetch('/api/margins', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
      body: JSON.stringify({ action, ...marginValues() }),
    });
    const payload = await response.json();
    if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Could not save the margins');
    if (action === 'boundary_on' || action === 'boundary_off') {
      boundary.settleUntil = Date.now() + 4000;
      setBoundaryMode(action === 'boundary_on');
      boundary.sent = action === 'boundary_on' ? boundaryKey() : '';
      if (action === 'boundary_on') expectRedraw();
    } else if (action === 'save_refresh') {
      // A normal redraw puts the birds back, which ends boundary mode.
      boundary.settleUntil = Date.now() + 4000;
      setBoundaryMode(false);
    }
    if ((action === 'save' || action === 'save_refresh') && payload.margins) {
      MARGIN_NAMES.forEach((name) => {
        if (!inputs[name]) return;
        inputs[name].value = String(payload.margins[name]);
        inputs[name].dataset.saved = String(payload.margins[name]);
      });
      drawMarginBox();
    }
    toast(payload.message || 'Saved');
    if (payload.redraw) expectRedraw();
  } catch (error) {
    toast(error.message || 'Could not save the margins', 'error');
  } finally {
    buttons.forEach((each) => { each.disabled = false; });
    button.classList.remove('busy');
  }
}

function wireMargins() {
  const inputs = marginInputs();
  if (!inputs.margin_left) return;
  let frame = 0;
  const redraw = () => {
    // One paint per animation frame keeps dragging smooth on a phone.
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(drawMarginBox);
    queueBoundaryUpdate();
  };
  MARGIN_NAMES.forEach((name) => {
    const input = inputs[name];
    if (!input) return;
    input.addEventListener('input', redraw);
    const number = $(`[data-number-for="${name}"]`);
    if (number) {
      number.addEventListener('input', () => {
        const value = Math.max(0, Math.min(Number(input.max), Number(number.value) || 0));
        input.value = String(value);
        redraw();
      });
      number.addEventListener('blur', () => { number.value = input.value; });
    }
  });
  $$('.nudge').forEach((button) => {
    button.addEventListener('click', () => {
      const input = document.getElementById(button.dataset.for);
      if (!input) return;
      const value = Number(input.value) + Number(button.dataset.nudge);
      input.value = String(Math.max(Number(input.min), Math.min(Number(input.max), value)));
      redraw();
    });
  });
  $$('[data-margin-action]').forEach((button) => {
    button.addEventListener('click', () => marginAction(button.dataset.marginAction, button));
  });
  window.addEventListener('beforeunload', (event) => {
    const pill = $('#margin-dirty');
    if (pill && !pill.hidden) event.preventDefault();
  });
  drawMarginBox();
}

/* ---------- painting crop editor ---------- */
function updatePaintingSelection() {
  $$('.painting-card').forEach((card) => {
    const input = $('input[type="radio"]', card);
    if (input) card.classList.toggle('selected', input.checked);
  });
}

function getEditorElements() {
  return {
    image: $('#painting-live-image'),
    keyInput: $('#editor_painting_key'),
    deleteKeyInput: $('#delete_painting_key'),
    saveScale: $('#editor_save_scale'),
    saveX: $('#editor_save_offset_x'),
    saveY: $('#editor_save_offset_y'),
    scale: $('[name="editor_scale"]'),
    offsetX: $('[name="editor_offset_x"]'),
    offsetY: $('[name="editor_offset_y"]'),
    deleteForm: $('form[action="/delete-painting"]'),
  };
}

function applyEditorPreview() {
  const els = getEditorElements();
  if (!els.image || !els.scale || !els.offsetX || !els.offsetY) return;
  const scale = Number(els.scale.value || 1);
  const offsetX = Number(els.offsetX.value || 0);
  const offsetY = Number(els.offsetY.value || 0);

  // Keep the save fields in sync even if the preview cannot be drawn yet.
  if (els.saveScale) els.saveScale.value = String(scale);
  if (els.saveX) els.saveX.value = String(offsetX);
  if (els.saveY) els.saveY.value = String(offsetY);

  const wrap = els.image.parentElement;
  if (!wrap) return;
  const naturalW = els.image.naturalWidth || 0;
  const naturalH = els.image.naturalHeight || 0;
  const wrapW = wrap.clientWidth || 0;
  const wrapH = wrap.clientHeight || 0;
  if (naturalW <= 0 || naturalH <= 0 || wrapW <= 0 || wrapH <= 0) return;

  // Mirror the renderer's cover + crop behaviour so preview == saved output.
  const cover = Math.max(wrapW / naturalW, wrapH / naturalH);
  const drawW = Math.max(1, Math.round(naturalW * cover * scale));
  const drawH = Math.max(1, Math.round(naturalH * cover * scale));
  const maxX = Math.max(0, drawW - wrapW);
  const maxY = Math.max(0, drawH - wrapH);
  const normX = Math.max(-100, Math.min(100, offsetX)) / 100;
  const normY = Math.max(-100, Math.min(100, offsetY)) / 100;
  const cropX = Math.round(maxX / 2 + normX * (maxX / 2));
  const cropY = Math.round(maxY / 2 + normY * (maxY / 2));

  els.image.style.width = `${drawW}px`;
  els.image.style.height = `${drawH}px`;
  // Moving with a transform avoids a layout pass on every slider step.
  els.image.style.transform = `translate3d(${-cropX}px, ${-cropY}px, 0)`;
}

function loadEditorFromSelectedCard() {
  const selected = $('.painting-card input[type="radio"]:checked');
  if (!selected) return;
  const card = selected.closest('.painting-card');
  const img = card ? $('img', card) : null;
  const els = getEditorElements();
  if (els.keyInput) els.keyInput.value = selected.value;
  if (els.deleteKeyInput) els.deleteKeyInput.value = selected.value;
  if (els.deleteForm) els.deleteForm.style.display = selected.value.startsWith('local:') ? '' : 'none';
  if (img && els.image) {
    els.image.onload = applyEditorPreview;
    els.image.src = img.getAttribute('src');
  }
  if (els.scale) els.scale.value = selected.dataset.scale || '1.0';
  if (els.offsetX) els.offsetX.value = String(Math.round(Number(selected.dataset.offsetX || '0') * 100));
  if (els.offsetY) els.offsetY.value = String(Math.round(Number(selected.dataset.offsetY || '0') * 100));
  applyEditorPreview();
  updateRangeOutputs();
}

function wirePaintings() {
  $$('.painting-card input[type="radio"]').forEach((input) => {
    input.addEventListener('change', () => {
      updatePaintingSelection();
      loadEditorFromSelectedCard();
    });
  });
  let frame = 0;
  ['editor_scale', 'editor_offset_x', 'editor_offset_y'].forEach((name) => {
    const el = $(`[name="${name}"]`);
    if (!el) return;
    el.addEventListener('input', () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(applyEditorPreview);
    });
  });
  let resizeTimer = 0;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(applyEditorPreview, 120);
  });
  updatePaintingSelection();
  loadEditorFromSelectedCard();
}

/* ---------- start ---------- */
document.addEventListener('input', (event) => {
  if (event.target.matches('input[type="range"][data-value-for]')) updateRangeOutputs();
});

document.addEventListener('DOMContentLoaded', () => {
  updateRangeOutputs();

  const modeField = $('[name="content_mode"]');
  if (modeField) modeField.addEventListener('change', updateModeSections);
  const windowField = $('[name="window_mode"]');
  if (windowField) windowField.addEventListener('change', updateModeSections);

  $$('[data-preset]').forEach((button) => {
    button.addEventListener('click', () => {
      const preset = button.dataset.preset;
      if (preset === 'paintings') {
        setValue('content_mode', 'paintings');
      } else {
        setValue('content_mode', 'birds');
        setValue('window_mode', preset === 'birds-24h' ? '24h' : 'today');
      }
      updateModeSections();
    });
  });

  wirePaintings();
  wireMargins();
  wireAsyncForms();
  updateModeSections();

  // A message from a plain (no-script) redirect, then tidy the address bar.
  const { message, error } = document.body.dataset;
  if (error) toast(error, 'error');
  else if (message) toast(message);
  if ((message || error) && window.history.replaceState) {
    window.history.replaceState(null, '', window.location.pathname);
  }

  pollStatus();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) schedulePoll(200); });
});
