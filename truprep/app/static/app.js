import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

// ------------------------------------------------------------------ API
const api = {
  async get(p) { const r = await fetch(p); return r.json(); },
  async post(p, b) {
    const r = await fetch(p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {}) });
    return r.json();
  },
};
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

function toast(text, ms = 2600) {
  const t = $('#toast'); t.textContent = text; t.classList.add('show');
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove('show'), ms);
}

// ------------------------------------------------------------------ 3D
const view = $('#view');
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(window.devicePixelRatio);
renderer.setClearColor(0xeef0f3);
view.prepend(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(35, 1, 0.5, 2000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true; controls.dampingFactor = 0.15;
controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
camera.add(sun); sun.position.set(30, 60, 40); scene.add(camera);

const COL = { part: new THREE.Color(0xc3c8cf), over: new THREE.Color(0xec7d84), flat: new THREE.Color(0xa3222b) };
const supMat = new THREE.MeshStandardMaterial({ color: 0x2f5fb3, roughness: .6 });
const supMatSel = new THREE.MeshStandardMaterial({ color: 0x3f7ae0, roughness: .6, emissive: 0x0b2a66, emissiveIntensity: .4 });
const ribMat = new THREE.LineBasicMaterial({ color: 0x6d93d6 });

let plateGroup = null;
function buildPlate(plate) {
  if (plateGroup) scene.remove(plateGroup);
  plateGroup = new THREE.Group();
  const R = plate.d / 2;
  const disk = new THREE.Mesh(new THREE.CircleGeometry(R, 128),
    new THREE.MeshStandardMaterial({ color: 0xb9bec6, roughness: .9, transparent: true, opacity: .55, depthWrite: false, side: THREE.DoubleSide }));
  disk.renderOrder = -1;
  plateGroup.add(disk);
  const ring = (r, c) => {
    const pts = []; for (let i = 0; i <= 256; i++) { const a = i / 256 * Math.PI * 2; pts.push(new THREE.Vector3(r * Math.cos(a), r * Math.sin(a), 0.01)); }
    return new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: c }));
  };
  plateGroup.add(ring(R - plate.margin, 0x6b7482));
  const ax = new THREE.AxesHelper(6); ax.position.set(-R + 2, -R + 2, 0.02); plateGroup.add(ax);
  scene.add(plateGroup);
}

function resize() {
  const w = view.clientWidth, h = view.clientHeight;
  renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);

function setView(v) {
  const t = new THREE.Vector3(0, 0, 10);
  const pos = { iso: [0, -135, 105], top: [0, -0.01, 230], bottom: [0, -0.01, -230], front: [0, -230, 12] }[v];
  camera.position.set(...pos); controls.target.copy(t); controls.update();
  if (plateGroup) plateGroup.visible = v !== 'bottom';
}

// ------------------------------------------------------------------ состояние
const S = { scene: null, parts: new Map(), sel: null, mode: 'select', hl: true, showSup: true, showRib: true, tube: null };

function supportGeometry(t) {
  const g = new THREE.CylinderGeometry(t.d_top / 2, t.d_bottom / 2, 1, 10, 1, false);
  g.rotateX(Math.PI / 2); g.translate(0, 0, 0.5);
  return g;
}

function makePartMesh(buf) {
  const n = new Uint32Array(buf, 0, 1)[0];
  const pos = new Float32Array(buf, 4, n * 9);
  const cls = new Uint8Array(buf, 4 + n * 36, n);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.computeVertexNormals();
  const hl = new Float32Array(n * 9), plain = new Float32Array(n * 9);
  for (let f = 0; f < n; f++) {
    const c = cls[f] === 2 ? COL.flat : cls[f] === 1 ? COL.over : COL.part;
    for (let k = 0; k < 3; k++) {
      const o = f * 9 + k * 3;
      hl[o] = c.r; hl[o + 1] = c.g; hl[o + 2] = c.b;
      plain[o] = COL.part.r; plain[o + 1] = COL.part.g; plain[o + 2] = COL.part.b;
    }
  }
  g.setAttribute('color', new THREE.BufferAttribute(S.hl ? hl.slice() : plain.slice(), 3));
  g.userData = { hl, plain };
  const m = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: .55, metalness: .15, side: THREE.DoubleSide }));
  return m;
}

function applyHighlight() {
  for (const p of S.parts.values()) {
    const g = p.mesh.geometry;
    g.attributes.color.array.set(S.hl ? g.userData.hl : g.userData.plain);
    g.attributes.color.needsUpdate = true;
  }
}

function setSupports(p, data) {
  p.data = data;
  if (p.sup) { p.group.remove(p.sup); p.sup.dispose(); }
  if (p.rib) { p.group.remove(p.rib); p.rib.geometry.dispose(); }
  const s = data.supports;
  p.sup = new THREE.InstancedMesh(S.supGeo, S.sel === p.id ? supMatSel : supMat, Math.max(1, s.length));
  p.sup.count = s.length;
  const m = new THREE.Matrix4();
  s.forEach((q, i) => { m.makeScale(1, 1, q[2]); m.setPosition(q[0], q[1], 0); p.sup.setMatrixAt(i, m); });
  p.sup.instanceMatrix.needsUpdate = true;
  p.sup.computeBoundingSphere();
  p.sup.userData = { part: p.id };
  p.sup.visible = S.showSup;
  p.group.add(p.sup);
  const v = new Float32Array(data.ribs.length * 6);
  data.ribs.forEach((r, i) => v.set(r, i * 6));
  const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.BufferAttribute(v, 3));
  p.rib = new THREE.LineSegments(lg, ribMat); p.rib.visible = S.showRib && S.showSup;
  p.group.add(p.rib);
  placeGroup(p);
}

function placeGroup(p) {
  p.group.position.set(p.data.dx, p.data.dy, 0);
  p.group.rotation.set(0, 0, p.data.angle * Math.PI / 180);
}

async function loadScene(withMeshes) {
  const sc = await api.get('/api/scene');
  S.scene = sc;
  $('#ver').textContent = sc.version;
  if (!sc.parts.length) { renderSide(); return; }
  if (!S.supGeo || withMeshes) {
    S.tube = sc.tube; S.supGeo = supportGeometry(sc.tube);
    buildPlate(sc.plate);
  }
  if (withMeshes) {
    for (const p of S.parts.values()) scene.remove(p.group);
    S.parts.clear(); S.sel = null;
    await Promise.all(sc.parts.map(async (d) => {
      const buf = await (await fetch(`/api/mesh/${d.id}`)).arrayBuffer();
      const group = new THREE.Group();
      const mesh = makePartMesh(buf); mesh.userData = { part: d.id };
      group.add(mesh); scene.add(group);
      const p = { id: d.id, group, mesh, data: d };
      S.parts.set(d.id, p);
      setSupports(p, d);
    }));
    $('#empty').hidden = true;
  } else {
    for (const d of sc.parts) { const p = S.parts.get(d.id); if (p) setSupports(p, d); }
  }
  renderSide();
}

// ------------------------------------------------------------------ панель
function renderSide() {
  const sc = S.scene; if (!sc) return;
  const has = sc.parts.length > 0;
  $('#platform').hidden = !has; $('#save').hidden = !has;
  const bad = new Set(sc.problems.flatMap((p) => p.parts));
  $('#parts').innerHTML = '';
  for (const d of sc.parts) {
    const li = document.createElement('li');
    li.className = (S.sel === d.id ? 'on ' : '') + (bad.has(d.id) ? 'bad' : '');
    li.innerHTML = `<span class="nm"></span><span class="cnt">${d.supports.length} опор</span>`;
    li.querySelector('.nm').textContent = d.name;
    li.onclick = () => select(d.id);
    $('#parts').append(li);
  }
  $('#problems').innerHTML = '';
  for (const pr of sc.problems) { const div = document.createElement('div'); div.textContent = pr.text; $('#problems').append(div); }
  for (const f of sc.failed) { const div = document.createElement('div'); div.textContent = `${f}: не поместилась — уберите её и рассчитайте отдельной платформой`; $('#problems').append(div); }
  const sel = sc.parts.find((d) => d.id === S.sel);
  $('#sel').hidden = !sel;
  if (sel) {
    const t = sel.tilt[0] || sel.tilt[1] ? `, наклон X ${sel.tilt[0]}° Y ${sel.tilt[1]}°` : '';
    $('#sel-name').textContent = `${sel.name} · ${sel.angle.toFixed(0)}°${t}`;
  }
  $('#edits').textContent = sc.edits ? `Правок техника: ${sc.edits} (сохранятся в edits.json)` : '';
  if (sc.output) $('#openout').hidden = false;
}

function select(id) {
  S.sel = id;
  for (const p of S.parts.values()) {
    const on = p.id === id;
    p.mesh.material.emissive = new THREE.Color(on ? 0x1d4fa8 : 0x000000);
    p.mesh.material.emissiveIntensity = on ? .22 : 0;
    if (p.sup) p.sup.material = on ? supMatSel : supMat;
  }
  renderSide();
}

async function afterEdit(r) {
  if (!r.ok) { toast(r.message || 'Не получилось'); return; }
  await loadScene(false);
}

// ------------------------------------------------------------------ файлы
const F = { path: '', files: [], picked: new Set() };
async function browse(path) {
  const r = await api.get('/api/browse?path=' + encodeURIComponent(path || ''));
  F.path = r.path; F.parent = r.parent; F.files = r.files; F.picked = new Set(r.files.map((f) => f.name));
  $('#path').value = r.path;
  $('#dirs').innerHTML = '';
  for (const d of r.dirs) {
    const li = document.createElement('li'); li.textContent = d;
    li.onclick = () => browse(r.path ? (r.path.replace(/[\\/]$/, '') + (r.path.includes('\\') ? '\\' : '/') + d) : d);
    $('#dirs').append(li);
  }
  renderFiles();
}
function renderFiles() {
  $('#stls').innerHTML = '';
  for (const f of F.files) {
    const li = document.createElement('li');
    li.innerHTML = `<input type="checkbox"><span class="nm"></span><span class="meta">${f.mtime} · ${(f.size / 1e6).toFixed(1)} МБ</span>`;
    li.querySelector('.nm').textContent = f.name; li.title = f.name;
    const cb = li.querySelector('input'); cb.checked = F.picked.has(f.name);
    cb.onclick = (e) => e.stopPropagation();
    cb.onchange = () => { cb.checked ? F.picked.add(f.name) : F.picked.delete(f.name); countPicked(); };
    li.onclick = () => { cb.checked = !cb.checked; cb.onchange(); };
    $('#stls').append(li);
  }
  countPicked();
}
function countPicked() {
  $('#picked').textContent = F.files.length ? `выбрано ${F.picked.size} из ${F.files.length}` : 'в папке нет STL';
  $('#all').checked = F.files.length > 0 && F.picked.size === F.files.length;
  $('#calc').disabled = F.picked.size === 0;
}
$('#all').onchange = (e) => { F.picked = new Set(e.target.checked ? F.files.map((f) => f.name) : []); renderFiles(); };
$('#up').onclick = () => F.parent !== undefined && browse(F.parent);
$('#go').onclick = () => browse($('#path').value);
$('#path').onkeydown = (e) => { if (e.key === 'Enter') browse($('#path').value); };
$('#calc').onclick = async () => {
  const sep = F.path.includes('\\') ? '\\' : '/';
  const files = F.files.filter((f) => F.picked.has(f.name)).map((f) => F.path.replace(/[\\/]$/, '') + sep + f.name);
  const r = await api.post('/api/load', { files });
  if (!r.ok) return toast(r.message);
  S.pendingMeshes = true; poll();
};

// ------------------------------------------------------------------ статус
async function poll() {
  const s = await api.get('/api/status');
  $('#stage').textContent = s.stage || '';
  $('#barfill').style.width = `${Math.round((s.progress || 0) * 100)}%`;
  $('#msg').textContent = s.error || s.message || '';
  $('#msg').className = s.error ? 'err' : '';
  $$('#calc, #build, #relayout').forEach((b) => (b.disabled = s.busy));
  if (s.busy) { setTimeout(poll, 400); return; }
  if (S.pendingMeshes && !s.error) { S.pendingMeshes = false; await loadScene(true); setView('iso'); }
  else if (S.pendingScene) { S.pendingScene = false; await loadScene(false); }
}

// ------------------------------------------------------------------ кнопки детали
$('#sel').addEventListener('click', async (e) => {
  const b = e.target.closest('button'); if (!b || S.sel === null) return;
  const act = b.dataset.act, id = S.sel;
  if (act === 'rot') afterEdit(await api.post('/api/rotate', { part: id, deg: +b.dataset.v }));
  if (act === 'tilt') { toast('Наклон: опоры детали считаются заново…'); afterEdit(await api.post('/api/tilt', { part: id, axis: b.dataset.axis, deg: +b.dataset.v })); }
  if (act === 'regen') afterEdit(await api.post('/api/regenerate', { part: id }));
  if (act === 'remove') {
    if (!confirm('Убрать деталь с платформы? Вернуть можно только новым расчётом.')) return;
    const r = await api.post('/api/remove_part', { part: id });
    if (r.ok) { S.sel = null; await loadScene(true); }
  }
});
$('#relayout').onclick = async () => { const r = await api.post('/api/autolayout'); if (!r.ok) return toast(r.message); S.pendingScene = true; poll(); };
$('#build').onclick = async () => { const r = await api.post('/api/build', { out: $('#out').value }); if (!r.ok) return toast(r.message); poll(); };
$('#openout').onclick = () => api.post('/api/open_folder', {});

// ------------------------------------------------------------------ панель инструментов
function setMode(m) {
  S.mode = m;
  $$('#modes button').forEach((b) => b.classList.toggle('on', b.dataset.mode === m));
  renderer.domElement.style.cursor = m === 'select' ? 'default' : 'crosshair';
}
$$('#modes button').forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
$$('#views button').forEach((b) => (b.onclick = () => setView(b.dataset.view)));
$('#t-hl').onchange = (e) => { S.hl = e.target.checked; applyHighlight(); };
$('#t-sup').onchange = (e) => { S.showSup = e.target.checked; for (const p of S.parts.values()) { p.sup.visible = S.showSup; p.rib.visible = S.showSup && S.showRib; } };
$('#t-rib').onchange = (e) => { S.showRib = e.target.checked; for (const p of S.parts.values()) p.rib.visible = S.showSup && S.showRib; };

// ------------------------------------------------------------------ мышь
const ray = new THREE.Raycaster();
const ndc = new THREE.Vector2();
function pick(ev, objs) {
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  return ray.intersectObjects(objs, false)[0];
}
const partMeshes = () => [...S.parts.values()].map((p) => p.mesh);
const supMeshes = () => [...S.parts.values()].filter((p) => p.sup.visible).map((p) => p.sup);

let down = null, drag = null;
renderer.domElement.addEventListener('pointerdown', (ev) => {
  if (ev.button !== 0) return;
  down = { x: ev.clientX, y: ev.clientY };
  if (S.mode !== 'select') return;
  const h = pick(ev, partMeshes());
  if (!h) return;
  const id = h.object.userData.part; select(id);
  const p = S.parts.get(id);
  const plane = new THREE.Plane(new THREE.Vector3(0, 0, 1), -h.point.z);
  drag = { p, plane, off: new THREE.Vector3().subVectors(p.group.position, h.point), moved: false };
  controls.enabled = false;
  renderer.domElement.setPointerCapture(ev.pointerId);
});
renderer.domElement.addEventListener('pointermove', (ev) => {
  if (!drag) return;
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const pt = new THREE.Vector3();
  if (ray.ray.intersectPlane(drag.plane, pt)) {
    drag.p.group.position.set(pt.x + drag.off.x, pt.y + drag.off.y, 0);
    drag.moved = Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 3;
  }
});
renderer.domElement.addEventListener('pointerup', async (ev) => {
  controls.enabled = true;
  if (drag) {
    const { p, moved } = drag; drag = null;
    if (moved) afterEdit(await api.post('/api/move', { part: p.id, dx: p.group.position.x, dy: p.group.position.y }));
    else placeGroup(p);
    return;
  }
  if (!down || Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 4) return;   // это был поворот камеры
  if (S.mode === 'add') {
    const h = pick(ev, partMeshes());
    if (!h) return;
    afterEdit(await api.post('/api/add_support', { part: h.object.userData.part, x: h.point.x, y: h.point.y }));
  } else if (S.mode === 'del') {
    const h = pick(ev, supMeshes());
    if (!h) return toast('Щёлкните по опоре');
    afterEdit(await api.post('/api/remove_support', { part: h.object.userData.part, index: h.instanceId }));
  }
});

window.addEventListener('keydown', async (e) => {
  if (e.target.tagName === 'INPUT') return;
  const k = e.key.toLowerCase();
  if (k === 'v' || k === 'м') setMode('select');
  if (k === 'a' || k === 'ф') setMode('add');
  if (k === 'd' || k === 'в') setMode('del');
  if (S.sel === null) return;
  const p = S.parts.get(S.sel);
  if (k === 'r' || k === 'к') afterEdit(await api.post('/api/rotate', { part: S.sel, deg: e.shiftKey ? -15 : 15 }));
  const step = e.shiftKey ? 5 : 0.5;
  const mv = { arrowleft: [-step, 0], arrowright: [step, 0], arrowup: [0, step], arrowdown: [0, -step] }[k];
  if (mv) { e.preventDefault(); afterEdit(await api.post('/api/move', { part: S.sel, dx: p.data.dx + mv[0], dy: p.data.dy + mv[1] })); }
});

// ------------------------------------------------------------------ старт
function loop() { controls.update(); renderer.render(scene, camera); requestAnimationFrame(loop); }
resize(); setView('iso'); loop();
(async () => {
  const d = await api.get('/api/defaults');
  $('#out').value = d.output;
  await browse(d.input);
  await loadScene(true);
  poll();
})();
window.truprep = { S, setView, select, setMode, camera, controls };   // для проверки
