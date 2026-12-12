#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const apt = fs.readFileSync(new URL('../avian/frontend/apt.js', import.meta.url), 'utf8');
function source(from, until) {
  const start = apt.indexOf(from);
  const end = apt.indexOf(until, start);
  assert.ok(start >= 0 && end > start);
  return apt.slice(start, end);
}
const imageCode = [
  source('  function activeArtRevision(', '  function collageImageSrc('),
  source('  function sketchSrc(', '  // ---- On-demand generation'),
  source('  function decodePostcardImage(', '  // Deep links and non-stamp surfaces'),
  source("  document.getElementById('modalPoseToggle').addEventListener('click'", '  // Expose for debugging'),
].join('\n');
const sci = 'Corvus corax';
const manifest = 'a'.repeat(64);
const selection = 'b'.repeat(64);

function element() {
  const attributes = new Map();
  const classes = new Set();
  return {
    dataset: {}, complete: true, naturalWidth: 32, textContent: '',
    setAttribute(key, value) { attributes.set(key, value); },
    getAttribute(key) { return key === 'src' ? this.src || null : attributes.get(key) ?? null; },
    removeAttribute(key) { attributes.delete(key); },
    classList: { toggle(value, on) { on ? classes.add(value) : classes.delete(value); }, contains(value) { return classes.has(value); }, add(value) { classes.add(value); }, remove(value) { classes.delete(value); } },
  };
}

function harness(poses, included = false, supplement = {}) {
  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const buttons = [1, 2].map(pose => Object.assign(element(), { dataset: { pose: String(pose) } }));
  const toggle = get('modalPoseToggle');
  Object.defineProperty(toggle, 'innerHTML', { get() { return ''; }, set(value) { if (value) buttons.splice(0); } });
  toggle.appendChild = button => buttons.push(button);
  toggle.querySelectorAll = () => buttons;
  toggle.querySelector = selector => buttons.find(button => selector.includes(`"${button.dataset.pose}"`));
  let onToggle;
  toggle.addEventListener = (_event, listener) => { onToggle = listener; };
  const requests = [];
  const decoded = [];
  const preferences = new Map();
  const pendingContent = new Promise(() => {});
  const context = vm.createContext({
    console, Promise, Object, Array, Number, JSON, encodeURIComponent,
    ACTIVE_BUNDLE: {
      id: included ? 'official-western-us-woodblock' : 'test-bundle',
      included, revision: included ? 'included-woodblock-v1' : manifest,
      contentRevision: selection, ...(included ? {} : { selection_revision: selection }),
    },
    LEGACY_INCLUDED_CONTENT_REVISION: '0'.repeat(64),
    PACK_SUPPLEMENT: Object.assign(Object.create(null), supplement),
    PACK_SUPPLEMENT_REVISION: Object.keys(supplement).length ? 'c'.repeat(16) : '',
    DIMS: Object.fromEntries(poses.map(pose => ['corvus-corax' + (pose > 1 ? '-' + pose : ''), [32, 32]])),
    DATA: { lifelist: { species: [{ sci, com: 'Common Raven' }] } },
    POSTCARD_IMAGE_REQUEST: 0, POSTCARD_CONTENT_REQUEST: 0, POSTCARD_POSE_CACHE: {},
    SKETCH_VERSION: 'r12', tablesReady: true, justGenerated: {},
    activePostcardEducatorScope: '', educatorScopeGeneration: 0, adminAccessState: 'locked',
    SPECIES_CACHE: {}, WIKI_CACHE: {},
    document: { createElement: element, getElementById: get, querySelector() { return null; } },
    Image: class {
      set src(value) {
        decoded.push(value);
        const pose = +(new URL(value, 'http://station.test').searchParams.get('pose') || 1);
        queueMicrotask(() => poses.includes(pose) ? this.onload() : this.onerror());
      }
      decode() { return Promise.resolve(); }
    },
    fetch(url, options) {
      requests.push({ url, options });
      const pose = +(new URL(url, 'http://station.test').searchParams.get('pose') || 1);
      return Promise.resolve({ ok: poses.includes(pose) });
    },
    artRevision(_sci, fallback) { return fallback; },
    slugify(value) { return value.toLowerCase().replaceAll(' ', '-'); },
    educatorScopeId() { return ''; }, validEducatorScopeKey() { return true; },
    educatorSpeciesCacheAllowed() { return false; },
    scopedFetchJson() { return pendingContent; }, fetchJson() { return pendingContent; },
    resetPostcardPanels() {}, syncPill() {}, genBtnState() {},
    wikiUrl() { return ''; }, ebirdUrl() { return ''; },
    rememberedPostcardPose(name) { return preferences.get(name); },
    rememberPostcardPose(name, pose) { preferences.set(name, pose); },
    requestAnimationFrame(callback) { callback(); },
  });
  context.window = context;
  vm.runInContext(imageCode, context);
  return {
    context, requests, decoded, get, buttons, preferences,
    async choose(pose) {
      onToggle({ target: { closest() { return buttons[pose - 1]; } } });
      await new Promise(setImmediate);
    },
  };
}

for (const included of [false, true]) {
  const h = harness([1, 2], included);
  await h.context.populatePostcard(sci);
  assert.equal(h.get('modalArtwork').getAttribute('data-art-state'), 'ready');
  assert.equal(h.get('modalPoseToggle').getAttribute('data-unavailable'), null);
  assert.ok(h.requests.every(request => request.options.method === 'HEAD'));
  for (const pose of [1, 2, 1]) {
    await h.choose(pose);
    const url = new URL(h.get('modalImg').src, 'http://station.test');
    assert.equal(+(url.searchParams.get('pose') || 1), pose);
    assert.equal(url.searchParams.get('bundle'), included ? 'included-woodblock-v1' : manifest);
    assert.equal(url.searchParams.get('content'), selection);
    assert.equal(h.buttons[pose - 1].getAttribute('aria-current'), 'true');
    assert.equal(h.preferences.get(sci), pose);
  }
  await h.context.populatePostcard(sci);
  assert.equal(h.buttons[0].getAttribute('aria-current'), 'true', 'reopening restores the confirmed pose');
}

for (const pose of [1, 2]) {
  const h = harness([pose]);
  await h.context.populatePostcard(sci);
  assert.equal(h.get('modalArtwork').getAttribute('data-art-state'), 'ready', `single pose ${pose} remains visible`);
  assert.equal(h.buttons[pose - 1].getAttribute('aria-current'), 'true');
  assert.equal(h.get('modalPoseToggle').getAttribute('data-unavailable'), 'true');
  assert.equal(h.get('modalGenerate').hidden, true);
}

const missing = harness([]);
await missing.context.populatePostcard(sci);
assert.equal(missing.get('modalArtwork').getAttribute('data-art-state'), 'missing');
assert.equal(missing.get('modalImg').src, './nest-eggs.webp');
assert.equal(missing.requests.length, 0);
// A downloaded pack that lacks the bird now offers to draw it in the pack's style.
assert.equal(missing.get('modalGenerate').hidden, false);
assert.equal(missing.get('modalGenerate').dataset.offerForce, '');

// The included illustration standing in for a bird the pack lacks: the stand-in
// is shown, its URL carries the supplement revision, and generation is offered.
const standIn = harness([1, 2], false, { 'corvus-corax': 'fallback' });
standIn.context.ACTIVE_BUNDLE.name = 'Holiday Woodblock';
await standIn.context.populatePostcard(sci);
assert.equal(standIn.get('modalArtwork').getAttribute('data-art-state'), 'ready');
assert.equal(standIn.get('modalGenerate').hidden, false);
assert.equal(standIn.get('modalGenerate').dataset.offerLabel, 'generate holiday woodblock image');
assert.equal(standIn.get('modalGenerate').dataset.offerForce, '');
assert.equal(new URL(standIn.get('modalImg').src, 'http://station.test').searchParams.get('x'), 'c'.repeat(16));

// A bird this station already drew for the pack can be drawn again.
const drawn = harness([1, 2], false, { 'corvus-corax': 'generated' });
await drawn.context.populatePostcard(sci);
assert.equal(drawn.get('modalGenerate').hidden, false);
assert.equal(drawn.get('modalGenerate').dataset.offerLabel, 'generate again');
assert.equal(drawn.get('modalGenerate').dataset.offerForce, '1');

// A bird the pack itself draws never offers generation, and neither does the
// included bundle once the bird has artwork.
for (const included of [false, true]) {
  const covered = harness([1, 2], included);
  await covered.context.populatePostcard(sci);
  assert.equal(covered.get('modalGenerate').hidden, true);
  assert.equal(new URL(covered.get('modalImg').src, 'http://station.test').searchParams.get('x'), null);
}

const race = harness([1, 2]);
const oldRequests = [];
race.context.fetch = () => new Promise(resolve => oldRequests.push(resolve));
const oldProbe = race.context.postcardPoseAvailability(sci, race.buttons);
race.context.POSTCARD_POSE_CACHE = {};
race.context.fetch = url => Promise.resolve({ ok: !url.includes('pose=2') });
await race.context.postcardPoseAvailability(sci, race.buttons);
oldRequests.forEach(resolve => resolve({ ok: true }));
await oldProbe;
const current = await race.context.postcardPoseAvailability(sci, race.buttons);
assert.equal(current.find(result => result.pose === 2).ok, false,
  'a late probe from the previous bundle cannot overwrite current pose availability');

console.log('Postcard bundle pose, toggle, and selection-race smokes passed.');

const variants = harness([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
await variants.context.populatePostcard(sci);
assert.equal(variants.buttons.length, 11);
assert.equal(variants.get('modalPoseToggle').getAttribute('aria-label'), 'Illustration');
assert.ok(!variants.get('modalImg').src.includes('pose=11'), 'default is the first illustration');
await variants.choose(11);
assert.ok(variants.get('modalImg').src.includes('pose=11'));
assert.equal(variants.preferences.get(sci), 11);
await variants.context.populatePostcard(sci);
assert.ok(variants.get('modalImg').src.includes('pose=11'), 'reopening keeps the eleventh illustration');
console.log('Eleven-choice historical illustration smoke passed.');
