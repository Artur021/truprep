import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';
import { computeBoundsTree, disposeBoundsTree, acceleratedRaycast } from './vendor/three-mesh-bvh.module.js';

// быстрый поиск точки на детали под курсором (нужен для опор «внутри»)
THREE.BufferGeometry.prototype.computeBoundsTree = computeBoundsTree;
THREE.BufferGeometry.prototype.disposeBoundsTree = disposeBoundsTree;
THREE.Mesh.prototype.raycast = acceleratedRaycast;

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

// ================================================================== API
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
const OVER_NZ = -Math.cos(65 * Math.PI / 180);   // нависание: грань смотрит вниз круче 65°
const FLAT_NZ = -Math.cos(15 * Math.PI / 180);   // «плоское снизу»

// ================================================================== сцена, камеры
const view = $('#view');
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(window.devicePixelRatio);
renderer.setClearColor(0xeef0f3);
view.prepend(renderer.domElement);
const canvas = renderer.domElement;
const scene = new THREE.Scene();
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(30, 60, 40);

const ORTHO_H = 50;                                   // половина высоты кадра при zoom = 1, мм
const persp = new THREE.PerspectiveCamera(35, 1, 0.5, 3000);
const ortho = new THREE.OrthographicCamera(-ORTHO_H, ORTHO_H, ORTHO_H, -ORTHO_H, -3000, 3000);
let camera = ortho;
camera.add(sun); scene.add(persp); scene.add(ortho);
// Два вида управления камерой: на платформе — OrbitControls (в «Выборе» вид не вращается),
// в правке опор — free: деталь крутится свободно во все стороны вокруг осей экрана, без упора в полюсах.
const orbit = new OrbitControls(camera, canvas);
orbit.enableDamping = true; orbit.dampingFactor = 0.15; orbit.zoomToCursor = true;
const free = {
  enabled: false, target: new THREE.Vector3(), drag: null, pivot: new THREE.Vector3(),
  axes() {
    const q = camera.quaternion;
    return { right: new THREE.Vector3(1, 0, 0).applyQuaternion(q), up: new THREE.Vector3(0, 1, 0).applyQuaternion(q), fwd: new THREE.Vector3(0, 0, -1).applyQuaternion(q) };
  },
  // посмотреть на цель и запомнить настоящий «верх» экрана (он всегда поперёк взгляда)
  look() {
    camera.lookAt(this.target);
    camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion);
    camera.updateMatrixWorld();
  },
  update() {},                                       // инерции нет: всё происходит сразу по движению мыши
  // вокруг чего крутить: точка в центре экрана на глубине детали, но не дальше её габаритов
  pickPivot() {
    const box = SE.p ? new THREE.Box3().setFromObject(SE.p.mesh) : null;
    if (!box) { this.pivot.copy(this.target); return; }
    const { fwd } = this.axes(), c = box.getCenter(new THREE.Vector3());
    const t = c.sub(camera.position).dot(fwd);
    box.clampPoint(camera.position.clone().addScaledVector(fwd, t), this.pivot);
  },
  rotate(dx, dy) {                                   // пиксели; деталь поворачивается вслед за мышью
    const len = Math.hypot(dx, dy); if (!len) return;
    const { right, up } = this.axes();
    const axis = up.multiplyScalar(dx).addScaledVector(right, dy).normalize();
    const q = new THREE.Quaternion().setFromAxisAngle(axis, -len * 2 * Math.PI / canvas.clientHeight);
    camera.position.sub(this.pivot).applyQuaternion(q).add(this.pivot);
    this.target.sub(this.pivot).applyQuaternion(q).add(this.pivot);
    camera.quaternion.premultiply(q).normalize();
    camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion);
    camera.updateMatrixWorld();
  },
  shift(mx, my) {                                    // сдвинуть камеру на mx вправо и my вверх, мм
    const { right, up } = this.axes();
    const d = right.multiplyScalar(mx).addScaledVector(up, my);
    camera.position.add(d); this.target.add(d); camera.updateMatrixWorld();
  },
  zoom(f, ev) {                                      // точка под курсором остаётся под курсором
    const r = canvas.getBoundingClientRect(), k = pxPerMM();
    if (camera === ortho) f = THREE.MathUtils.clamp(camera.zoom * f, 0.3, 150) / camera.zoom;
    const cx = (ev.clientX - r.left - r.width / 2) / k, cy = -(ev.clientY - r.top - r.height / 2) / k;
    this.shift(cx * (1 - 1 / f), cy * (1 - 1 / f));
    if (camera === ortho) { camera.zoom *= f; camera.updateProjectionMatrix(); }
    else camera.position.sub(this.target).multiplyScalar(1 / f).add(this.target);
    camera.updateMatrixWorld();
  },
};
canvas.addEventListener('pointerdown', (ev) => {
  if (!free.enabled || free.drag || (ev.button !== 2 && ev.button !== 1)) return;
  free.pickPivot();
  free.drag = { id: ev.pointerId, pan: ev.button === 1 || ev.shiftKey, x: ev.clientX, y: ev.clientY };
  canvas.setPointerCapture(ev.pointerId); canvas.style.cursor = free.drag.pan ? 'move' : 'grabbing';
  SE.hideMarks();
});
canvas.addEventListener('pointermove', (ev) => {
  const d = free.drag; if (!d || d.id !== ev.pointerId) return;
  const dx = ev.clientX - d.x, dy = ev.clientY - d.y; d.x = ev.clientX; d.y = ev.clientY;
  if (d.pan) { const k = pxPerMM(); free.shift(-dx / k, dy / k); } else free.rotate(dx, dy);
});
for (const e of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(e, () => { if (free.drag) { free.drag = null; canvas.style.cursor = 'default'; } });
canvas.addEventListener('wheel', (ev) => {
  if (!free.enabled) return;
  ev.preventDefault();
  const px = ev.deltaMode === 1 ? ev.deltaY * 33 : ev.deltaY;
  free.zoom(Math.exp(-THREE.MathUtils.clamp(px, -400, 400) * 0.0015), ev);
}, { passive: false });
canvas.addEventListener('mousedown', (ev) => { if (ev.button === 1) ev.preventDefault(); });
let controls = orbit;

// «Выбор»: вид не вращается — ПКМ и средняя двигают, колесо — зум.
// «Поворот»: ЛКМ/ПКМ по пустому месту вращают вид.
// «Опоры»: ПКМ — свободно вращать, Shift + ПКМ или средняя — двигать, ЛКМ занята правкой.
function setControlsFor(mode) {
  const want = mode === 'supports' ? free : orbit;
  if (want !== controls) {
    want.target.copy(controls.target);
    controls.enabled = false; free.drag = null;
    want.enabled = true;
    controls = want;
    if (want === orbit) { camera.up.set(0, 0, 1); orbit.object = camera; } else free.look();
  }
  if (mode === 'select') {
    orbit.enableRotate = false;
    orbit.mouseButtons = { LEFT: null, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.PAN };
  } else if (mode === 'rotate') {
    orbit.enableRotate = true;
    orbit.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.ROTATE };
  }
  controls.update();
}
setControlsFor('select');

function resize() {
  const w = view.clientWidth, h = view.clientHeight, a = w / h;
  renderer.setSize(w, h);
  persp.aspect = a; persp.updateProjectionMatrix();
  ortho.left = -ORTHO_H * a; ortho.right = ORTHO_H * a; ortho.top = ORTHO_H; ortho.bottom = -ORTHO_H; ortho.updateProjectionMatrix();
  for (const m of DOT_MATS) m.uniforms.vh.value = renderer.domElement.height;
}
window.addEventListener('resize', resize);

function visibleHeight() {        // сколько мм по высоте видно в кадре у цели
  if (camera === ortho) return 2 * ORTHO_H / ortho.zoom;
  return 2 * camera.position.distanceTo(controls.target) * Math.tan(THREE.MathUtils.degToRad(persp.fov / 2));
}
function useCamera(next) {
  if (next === camera) return;
  const h = visibleHeight();
  const dir = new THREE.Vector3().subVectors(camera.position, controls.target).normalize();
  next.up.copy(camera.up);
  if (next === ortho) {
    next.position.copy(controls.target).addScaledVector(dir, 400);
    next.zoom = 2 * ORTHO_H / h;
  } else {
    const d = h / (2 * Math.tan(THREE.MathUtils.degToRad(persp.fov / 2)));
    next.position.copy(controls.target).addScaledVector(dir, d);
  }
  next.updateProjectionMatrix();
  camera.remove(sun); next.add(sun);
  next.quaternion.copy(camera.quaternion);
  camera = next; orbit.object = next; controls.update(); camera.updateMatrixWorld();
}
$('#t-persp').onchange = (e) => useCamera(e.target.checked ? persp : ortho);

// направление взгляда и размер кадра
function frame(center, size, dirArr) {
  const dir = new THREE.Vector3(...dirArr).normalize();
  camera.up.set(0, 0, 1);
  controls.target.copy(center);
  const a = canvas.clientWidth / Math.max(1, canvas.clientHeight);
  const h = Math.max(size.y || size, (size.x || size) / a) * 1.15;
  if (camera === ortho) {
    camera.position.copy(center).addScaledVector(dir, 400);
    camera.zoom = 2 * ORTHO_H / h; camera.updateProjectionMatrix();
  } else {
    camera.position.copy(center).addScaledVector(dir, h / (2 * Math.tan(THREE.MathUtils.degToRad(persp.fov / 2))));
  }
  if (controls === free) free.look(); else controls.update();
}
const VIEWS = { iso: [0, -1, 0.8], top: [0, -0.0001, 1], bottom: [0, -0.0001, -1], front: [0, -1, 0.06] };
function setView(v) {
  frame(new THREE.Vector3(0, 0, 10), 112, VIEWS[v]);
  if (plateGroup) plateGroup.visible = v !== 'bottom';
}

// ================================================================== платформа
let plateGroup = null;
function buildPlate(plate) {
  if (plateGroup) scene.remove(plateGroup);
  plateGroup = new THREE.Group();
  const R = plate.d / 2;
  const disk = new THREE.Mesh(new THREE.CircleGeometry(R, 128),
    new THREE.MeshStandardMaterial({ color: 0xb9bec6, roughness: .9, transparent: true, opacity: .55, depthWrite: false, side: THREE.DoubleSide }));
  disk.renderOrder = -1;
  plateGroup.add(disk);
  const pts = []; for (let i = 0; i <= 256; i++) { const a = i / 256 * Math.PI * 2; pts.push(new THREE.Vector3((R - plate.margin) * Math.cos(a), (R - plate.margin) * Math.sin(a), 0.01)); }
  plateGroup.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0x6b7482 })));
  const ax = new THREE.AxesHelper(6); ax.position.set(-R + 2, -R + 2, 0.02); plateGroup.add(ax);
  scene.add(plateGroup);
}

// ================================================================== детали
const COL = { part: new THREE.Color(0xc3c8cf), over: new THREE.Color(0xec7d84), flat: new THREE.Color(0xa3222b),
  ok: new THREE.Color(0x4fb06d), bad: new THREE.Color(0xe0484f) };
const supMat = new THREE.MeshStandardMaterial({ color: 0x2f5fb3, roughness: .6 });
const supMatSel = new THREE.MeshStandardMaterial({ color: 0x3f7ae0, roughness: .6, emissive: 0x0b2a66, emissiveIntensity: .4 });
const ribMat = new THREE.LineBasicMaterial({ color: 0x6d93d6 });
const S = { scene: null, parts: new Map(), sel: null, mode: 'select', hl: true, showSup: true, showRib: true, reviewed: new Set() };

function supportGeometry(t) {
  const g = new THREE.CylinderGeometry(t.d_top / 2, t.d_bottom / 2, 1, 10, 1, false);
  g.rotateX(Math.PI / 2); g.translate(0, 0, 0.5);
  return g;
}

// цвет граней по повороту R (Matrix3 или null), заодно цифры для панели
function classify(mesh, R) {
  const u = mesh.geometry.userData;
  const n = u.n, fn = u.fn, area = u.area, pos = u.pos;
  const e = R ? R.elements : null;          // по столбцам: z' = e[2]*x + e[5]*y + e[8]*z
  const r0 = e ? e[2] : 0, r1 = e ? e[5] : 0, r2 = e ? e[8] : 1;
  let over = 0, flat = 0;
  const col = mesh.geometry.attributes.color.array;
  for (let f = 0; f < n; f++) {
    const nz = r0 * fn[f * 3] + r1 * fn[f * 3 + 1] + r2 * fn[f * 3 + 2];
    let c = COL.part;
    if (nz < OVER_NZ) { over += area[f]; c = COL.over; if (nz < FLAT_NZ) { flat += area[f]; c = COL.flat; } }
    if (!S.hl) c = COL.part;
    for (let k = 0; k < 3; k++) { const o = f * 9 + k * 3; col[o] = c.r; col[o + 1] = c.g; col[o + 2] = c.b; }
  }
  mesh.geometry.attributes.color.needsUpdate = true;
  // габариты после поворота (вокруг центра)
  const c = u.center;
  let zmin = 1e9, zmax = -1e9, xmin = 1e9, xmax = -1e9, ymin = 1e9, ymax = -1e9;
  const a = e || [1, 0, 0, 0, 1, 0, 0, 0, 1];
  for (let i = 0; i < pos.length; i += 3) {
    const x = pos[i] - c.x, y = pos[i + 1] - c.y, z = pos[i + 2] - c.z;
    const X = a[0] * x + a[3] * y + a[6] * z, Y = a[1] * x + a[4] * y + a[7] * z, Z = a[2] * x + a[5] * y + a[8] * z;
    if (Z < zmin) zmin = Z; if (Z > zmax) zmax = Z; if (X < xmin) xmin = X; if (X > xmax) xmax = X; if (Y < ymin) ymin = Y; if (Y > ymax) ymax = Y;
  }
  return { over, flat, height: zmax - zmin, w: xmax - xmin, d: ymax - ymin };
}

function makePartMesh(buf) {
  const n = new Uint32Array(buf, 0, 1)[0];
  const pos = new Float32Array(buf, 4, n * 9);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(n * 9), 3));
  g.computeVertexNormals();
  const fn = new Float32Array(n * 3), area = new Float32Array(n);
  const A = new THREE.Vector3(), B = new THREE.Vector3(), C = new THREE.Vector3();
  for (let f = 0; f < n; f++) {
    A.fromArray(pos, f * 9); B.fromArray(pos, f * 9 + 3); C.fromArray(pos, f * 9 + 6);
    B.sub(A); C.sub(A); B.cross(C);
    const l = B.length(); area[f] = l / 2;
    if (l > 0) B.divideScalar(l);
    fn[f * 3] = B.x; fn[f * 3 + 1] = B.y; fn[f * 3 + 2] = B.z;
  }
  g.computeBoundingBox();
  g.computeBoundsTree();
  const center = g.boundingBox.getCenter(new THREE.Vector3());
  g.userData = { n, fn, area, pos, center };
  const m = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: .55, metalness: .15, side: THREE.DoubleSide }));
  m.userData.stats = classify(m, null);
  return m;
}
function applyHighlight() { for (const p of S.parts.values()) { p.colorMode = null; paintPart(p); } }

// Цвет детали: на платформе («Выбор») — зелёная, если всё в порядке, красная, если пересекается
// с соседней или выходит за рабочую зону; в «Повороте» и «Опорах» — подсветка нависаний.
function paintPart(p) {
  const bad = S.scene ? S.scene.problems.some((pr) => pr.parts.includes(p.id)) : false;
  const want = S.mode === 'select' ? (bad ? 'bad' : 'ok') : 'hl';
  if (p.colorMode === want) return;
  p.colorMode = want;
  if (want === 'hl') { p.mesh.userData.stats = classify(p.mesh, null); return; }
  const c = COL[want], col = p.mesh.geometry.attributes.color.array;
  for (let i = 0; i < col.length; i += 3) { col[i] = c.r; col[i + 1] = c.g; col[i + 2] = c.b; }
  p.mesh.geometry.attributes.color.needsUpdate = true;
}

// Красные пятна на платформе там, где детали пересекаются / ближе зазора / вылезают за зону
let probGroup = null;
function drawProblems() {
  if (probGroup) { scene.remove(probGroup); probGroup.traverse((o) => { o.geometry?.dispose(); }); }
  probGroup = new THREE.Group();
  const fill = new THREE.MeshBasicMaterial({ color: 0xffd21f, transparent: true, opacity: .85, depthTest: false, side: THREE.DoubleSide });
  const edge = new THREE.LineBasicMaterial({ color: 0x7a0000, depthTest: false });
  for (const pr of (S.scene?.problems || [])) {
    for (const poly of pr.shapes || []) {
      const shape = new THREE.Shape(poly.map(([x, y]) => new THREE.Vector2(x, y)));
      const m = new THREE.Mesh(new THREE.ShapeGeometry(shape), fill); m.position.z = 0.05; m.renderOrder = 30;
      const pts = poly.concat([poly[0]]).map(([x, y]) => new THREE.Vector3(x, y, 0.06));
      const l = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), edge); l.renderOrder = 31;
      probGroup.add(m, l);
    }
  }
  probGroup.visible = S.mode === 'select';
  scene.add(probGroup);
}

function setSupports(p, data) {
  p.data = data;
  if (p.sup) { p.group.remove(p.sup); p.sup.dispose(); }
  if (p.rib) { p.group.remove(p.rib); p.rib.geometry.dispose(); }
  const s = data.supports;
  p.sup = new THREE.InstancedMesh(S.supGeo, S.sel === p.id ? supMatSel : supMat, Math.max(1, s.length));
  p.sup.count = s.length;
  const m = new THREE.Matrix4();
  s.forEach((q, i) => { const zb = q[4] || 0; m.makeScale(1, 1, q[2] - zb); m.setPosition(q[0], q[1], zb); p.sup.setMatrixAt(i, m); });
  p.sup.instanceMatrix.needsUpdate = true;
  p.sup.computeBoundingSphere();
  p.sup.userData = { part: p.id };
  p.group.add(p.sup);
  const v = new Float32Array(data.ribs.length * 6);
  data.ribs.forEach((r, i) => v.set(r, i * 6));
  const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.BufferAttribute(v, 3));
  p.rib = new THREE.LineSegments(lg, ribMat);
  p.group.add(p.rib);
  updateSupportVisibility(p);
  placeGroup(p);
}
function updateSupportVisibility(p) {
  const inSup = S.mode === 'supports';
  if (p.sup) p.sup.visible = S.showSup && !inSup;
  if (p.rib) p.rib.visible = S.showSup && S.showRib && !inSup;
}
function placeGroup(p) {
  p.group.position.set(p.data.dx, p.data.dy, 0);
  p.group.rotation.set(0, 0, p.data.angle * Math.PI / 180);
}

async function fetchMesh(id) {
  const buf = await (await fetch(`/api/mesh/${id}`)).arrayBuffer();
  const mesh = makePartMesh(buf); mesh.userData.part = id;
  return mesh;
}
async function replaceMesh(p) {
  const mesh = await fetchMesh(p.id);
  p.group.remove(p.mesh); p.mesh.geometry.dispose();
  p.mesh = mesh; p.group.add(mesh); p.colorMode = null;
  if (S.sel === p.id) select(p.id);
}

async function addPart(d) {
  const group = new THREE.Group(), mesh = await fetchMesh(d.id);
  const p = { id: d.id, group, mesh, data: d };
  group.add(mesh); S.parts.set(d.id, p); setSupports(p, d);
  if (S.mode === 'supports') group.visible = false;       // в правке опор видна только текущая деталь
  scene.add(group);
}
function dropParts() {
  for (const p of S.parts.values()) { scene.remove(p.group); p.mesh.geometry.disposeBoundsTree?.(); p.mesh.geometry.dispose(); p.sup?.dispose(); p.rib?.geometry.dispose(); }
  S.parts.clear(); S.sel = null; S.reviewed.clear();
}
// fresh = true — загрузить все детали заново; иначе обновить имеющиеся и дозагрузить только новые
async function loadScene(fresh) {
  const sc = await api.get('/api/scene');
  S.scene = sc;
  $('#ver').textContent = sc.version;
  if (!S.supGeo) S.supGeo = supportGeometry(sc.tube);
  if (!plateGroup) buildPlate(sc.plate);
  if (fresh || sc.parts.length < S.parts.size) { if (S.mode !== 'select') setMode('select'); dropParts(); }
  for (const d of sc.parts) { const p = S.parts.get(d.id); if (p) setSupports(p, d); }
  await Promise.all(sc.parts.filter((d) => !S.parts.has(d.id)).map(addPart));
  if (S.mode === 'supports') SE.newParts();
  $('#empty').hidden = sc.parts.length > 0;
  renderSide(); renderFiles();
}

// ответ сервера на правку: обновить деталь, при смене ориентации — перекачать сетку
async function applyResult(r, opts = {}) {
  if (!r.ok) { toast(r.message || 'Не получилось'); return false; }
  for (const id of r.mesh_changed || []) { const p = S.parts.get(id); if (p) await replaceMesh(p); }
  if (opts.full === false && r.part) {
    const p = S.parts.get(r.part.id); if (p) setSupports(p, r.part);
    const i = S.scene.parts.findIndex((d) => d.id === r.part.id); if (i >= 0) S.scene.parts[i] = r.part;
    if (r.problems) S.scene.problems = r.problems;
    renderSide();
  } else {
    await loadScene(false);
  }
  return true;
}

// ================================================================== панель
function renderSide() {
  const sc = S.scene; if (!sc) return;
  for (const p of S.parts.values()) paintPart(p);
  if (S.problemsKey !== JSON.stringify(sc.problems)) { S.problemsKey = JSON.stringify(sc.problems); drawProblems(); }
  const has = sc.parts.length > 0;
  $('#platform').hidden = !has; $('#save').hidden = !has;
  const bad = new Set(sc.problems.flatMap((p) => p.parts));
  $('#parts').innerHTML = '';
  for (const d of sc.parts) {
    const li = document.createElement('li');
    li.className = (S.sel === d.id ? 'on ' : '') + (bad.has(d.id) ? 'bad' : '');
    li.innerHTML = `<span class="nm"><span class="t"></span><small></small></span><span class="cnt">${d.supports.length} опор${S.reviewed.has(d.id) ? '<span class="ok" title="Опоры просмотрены">✓</span>' : ''}</span>`;
    li.querySelector('.t').textContent = d.name; li.querySelector('small').textContent = d.folder; li.title = d.source;
    li.onclick = () => (S.mode === 'supports' ? SE.show(SE.order.indexOf(d.id)) : select(d.id));
    $('#parts').append(li);
  }
  $('#problems').innerHTML = '';
  for (const pr of sc.problems) { const div = document.createElement('div'); div.textContent = pr.text; $('#problems').append(div); }
  for (const f of sc.failed) { const div = document.createElement('div'); div.textContent = `${f}: не поместилась — уберите её и рассчитайте отдельной платформой`; $('#problems').append(div); }
  const sel = sc.parts.find((d) => d.id === S.sel);
  $('#sel').hidden = !sel;
  if (sel) {
    const t = sel.tilt[0] || sel.tilt[1] ? ` · повёрнута X ${+sel.tilt[0].toFixed(1)}° Y ${+sel.tilt[1].toFixed(1)}°` : '';
    $('#sel-name').textContent = `${sel.name} · ${sel.angle.toFixed(0)}°${t}`;
    showStats(S.parts.get(sel.id)?.mesh.userData.stats);
  }
  $('#edits').textContent = sc.edits ? `Правок техника: ${sc.edits} (сохранятся в edits.json)` : '';
  $('#undo').disabled = !sc.can_undo; $('#redo').disabled = !sc.can_redo;
  $('#openout').hidden = !sc.output;
  $('#plate-title').textContent = has ? `2. Платформа · ${sc.parts.length} дет.` : '2. Платформа';
}
function showStats(st, live) {
  if (!st) { $('#stats').innerHTML = ''; return; }
  $('#stats').innerHTML = `${live ? 'При повороте: ' : ''}под опоры <b>${st.over.toFixed(0)} мм²</b> (плоско ${st.flat.toFixed(0)}) · высота <b>${st.height.toFixed(1)} мм</b> · место ${st.w.toFixed(1)} × ${st.d.toFixed(1)} мм`;
}

function select(id) {
  S.sel = id;
  for (const p of S.parts.values()) {
    const on = p.id === id;
    p.mesh.material.emissive = new THREE.Color(on ? 0x1d4fa8 : 0x000000);
    p.mesh.material.emissiveIntensity = on ? .22 : 0;
    if (p.sup) p.sup.material = on ? supMatSel : supMat;
  }
  if (S.mode === 'rotate') RG.attach(id);
  renderSide();
}

// ================================================================== файлы
const F = { path: '', files: [], picked: new Set() };
async function browse(path) {
  const r = await api.get('/api/browse?path=' + encodeURIComponent(path || ''));
  F.path = r.path; F.parent = r.parent; F.files = r.files; F.picked = new Set();
  $('#path').value = r.path;
  $('#dirs').innerHTML = '';
  for (const d of r.dirs) {
    const li = document.createElement('li'); li.textContent = d;
    li.onclick = () => browse(r.path ? (r.path.replace(/[\\/]$/, '') + (r.path.includes('\\') ? '\\' : '/') + d) : d);
    $('#dirs').append(li);
  }
  renderFiles();
}
const fullPath = (name) => F.path.replace(/[\\/]$/, '') + (F.path.includes('\\') ? '\\' : '/') + name;
function renderFiles() {
  const onPlate = new Set((S.scene?.parts || []).map((d) => d.source));
  $('#stls').innerHTML = '';
  for (const f of F.files) {
    const li = document.createElement('li');
    li.innerHTML = `<input type="checkbox"><span class="nm"></span><span class="meta">${f.mtime} · ${(f.size / 1e6).toFixed(1)} МБ</span>`;
    li.querySelector('.nm').textContent = f.name; li.title = f.name;
    if (onPlate.has(fullPath(f.name))) { li.classList.add('used'); li.querySelector('.meta').textContent = 'на платформе'; }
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
  $('#calc').disabled = F.picked.size === 0 || S.locked;
  $('#calc').textContent = F.picked.size ? `В работу (${F.picked.size})` : 'В работу';
}
$('#all').onchange = (e) => { F.picked = new Set(e.target.checked ? F.files.map((f) => f.name) : []); renderFiles(); };
$('#up').onclick = () => F.parent !== undefined && browse(F.parent);
$('#go').onclick = () => browse($('#path').value);
$('#path').onkeydown = (e) => { if (e.key === 'Enter') browse($('#path').value); };
// вопрос с кнопками: ask('текст', [['Подпись', значение], …]) → значение или null, если закрыли
function ask(text, buttons) {
  return new Promise((done) => {
    const box = $('#ask'); $('#ask-text').textContent = text; $('#ask-btns').innerHTML = '';
    const close = (v) => { box.hidden = true; window.removeEventListener('keydown', esc, true); done(v); };
    const esc = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(null); } };
    buttons.concat([['Отмена', null]]).forEach(([label, val], i) => {
      const b = document.createElement('button'); b.textContent = label; if (i === 0) b.className = 'primary-s';
      b.onclick = () => close(val); $('#ask-btns').append(b);
    });
    box.hidden = false; window.addEventListener('keydown', esc, true); $('#ask-btns button').focus();
  });
}
async function newPlatform() {
  const r = await api.post('/api/clear'); if (!r.ok) { toast(r.message); return false; }
  $('#out').value = (await api.get('/api/defaults')).output;     // новая папка, чтобы не затереть прошлую платформу
  await loadScene(true);
  return true;
}
$('#newplate').onclick = async () => {
  if (!S.scene.saved && await ask('Платформа не сохранена. Убрать с неё все детали и начать новую?', [['Начать новую', 1]]) !== 1) return;
  await newPlatform();
};
// «В работу»: отмеченные файлы добавляются к тем, что уже на платформе; папку потом можно сменить и добавить ещё
$('#calc').onclick = async () => {
  let files = F.files.filter((f) => F.picked.has(f.name)).map((f) => fullPath(f.name));
  if (S.scene?.parts.length && S.scene.saved) {
    const a = await ask('Эта платформа уже сохранена. Куда добавить детали?', [['На новую платформу', 'new'], ['К этой', 'add']]);
    if (!a || (a === 'new' && !(await newPlatform()))) return;
  }
  const have = new Set((S.scene?.parts || []).map((d) => d.source));
  const dup = files.filter((f) => have.has(f));
  if (dup.length) {
    const a = await ask(`Уже на платформе: ${dup.map((f) => f.split(/[\\/]/).pop()).join(', ')}. Добавить ещё одну копию?`, [['Добавить копию', 'copy'], ...(dup.length < files.length ? [['Только остальные', 'rest']] : [])]);
    if (!a) return;
    if (a === 'rest') files = files.filter((f) => !have.has(f));
  }
  if (!S.scene?.parts.length) $('#out').value = (await api.get('/api/defaults')).output;
  const r = await api.post('/api/add', { files });
  if (!r.ok) return toast(r.message);
  F.picked.clear(); renderFiles(); poll();
};

// ================================================================== статус
async function poll() {
  clearTimeout(S.pollTimer);
  const s = await api.get('/api/status');
  $('#stage').textContent = s.stage || '';
  $('#barfill').style.width = `${Math.round((s.progress || 0) * 100)}%`;
  $('#msg').textContent = s.error || s.message || '';
  $('#msg').className = s.error ? 'err' : '';
  S.locked = s.busy && !s.adding;                    // пока детали добавляются, можно ставить в очередь ещё
  $$('#build, #relayout, #newplate').forEach((b) => (b.disabled = s.busy));
  countPicked();
  const hands = drag || SE.st || RG.st;               // не дёргать сцену, пока техник что-то тянет
  if (s.rev !== S.rev && !hands) {
    const first = !S.parts.size; S.rev = s.rev;
    await loadScene(false);
    if (first && S.mode === 'select') setView('top');
  }
  clearTimeout(S.pollTimer);
  if (s.busy || s.rev !== S.rev) S.pollTimer = setTimeout(poll, 400);
}

// ================================================================== кнопки детали
$('#sel').addEventListener('click', async (e) => {
  const b = e.target.closest('button'); if (!b || S.sel === null) return;
  const act = b.dataset.act, id = S.sel;
  if (act === 'rot') applyResult(await api.post('/api/rotate', { part: id, deg: +b.dataset.v }));
  if (act === 'flip') { if (await confirmReset(id)) { toast('Переворачиваю, опоры считаются заново…'); await applyResult(await api.post('/api/orient', { part: id, axis: 'x', deg: 180 })); afterOrient(id); } }
  if (act === 'reset') { if (await confirmReset(id)) { await applyResult(await api.post('/api/orient_reset', { part: id })); afterOrient(id); } }
  if (act === 'num') {
    const deg = +$('#rot-deg').value; if (!deg) return;
    if (b.dataset.axis === 'z') applyResult(await api.post('/api/rotate', { part: id, deg }));
    else if (await confirmReset(id)) { toast('Поворачиваю, опоры считаются заново…'); await applyResult(await api.post('/api/orient', { part: id, axis: b.dataset.axis, deg })); afterOrient(id); }
  }
  if (act === 'regen') applyResult(await api.post('/api/regenerate', { part: id }));
  if (act === 'remove') {
    if (!confirm('Убрать деталь с платформы? Вернуть можно только новым расчётом.')) return;
    const r = await api.post('/api/remove_part', { part: id });
    if (r.ok) { S.sel = null; await loadScene(true); }
  }
});
function afterOrient(id) { if (S.mode === 'rotate') RG.attach(id); }
async function confirmReset(id) {
  const d = S.scene.parts.find((q) => q.id === id);
  return !d || !d.edited || confirm('У этой детали есть ручные правки опор. После поворота опоры будут расставлены заново, правки пропадут (Ctrl+Z вернёт). Продолжить?');
}
$('#relayout').onclick = async () => { const r = await api.post('/api/autolayout'); if (!r.ok) return toast(r.message); poll(); };
$('#build').onclick = async () => { const r = await api.post('/api/build', { out: $('#out').value }); if (!r.ok) return toast(r.message); poll(); };
$('#openout').onclick = () => api.post('/api/open_folder', {});
$('#undo').onclick = () => undoRedo('undo');
$('#redo').onclick = () => undoRedo('redo');
async function undoRedo(what) {
  const r = await api.post('/api/' + what);
  if (!r.ok) return toast(r.message);
  await applyResult(r);
  if (S.mode === 'supports') SE.redraw();
  if (S.mode === 'rotate' && S.sel !== null) RG.attach(S.sel);
}

// ================================================================== режимы
function setMode(m) {
  if (S.mode === m) return;
  const prev = S.mode;
  if (prev === 'supports') SE.exit();
  if (prev === 'rotate') RG.detach();
  S.mode = m;
  document.body.classList.toggle('mode-supports', m === 'supports');
  document.body.classList.toggle('mode-select', m === 'select');
  $$('#modes button').forEach((b) => b.classList.toggle('on', b.dataset.mode === m));
  setControlsFor(m);
  $('#rothelp').hidden = m !== 'rotate';
  canvas.style.cursor = 'default';
  if (m === 'supports') SE.enter();
  if (m === 'rotate' && S.sel !== null) RG.attach(S.sel);
  for (const p of S.parts.values()) { updateSupportVisibility(p); paintPart(p); }
  if (probGroup) probGroup.visible = m === 'select';
}
$$('#modes button').forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
$$('#views button').forEach((b) => (b.onclick = () => { if (S.mode === 'supports') SE.viewPart(b.dataset.view); else setView(b.dataset.view); }));
$('#t-hl').onchange = (e) => { S.hl = e.target.checked; applyHighlight(); };
$('#t-sup').onchange = (e) => { S.showSup = e.target.checked; for (const p of S.parts.values()) updateSupportVisibility(p); };
$('#t-rib').onchange = (e) => { S.showRib = e.target.checked; for (const p of S.parts.values()) updateSupportVisibility(p); };

// ================================================================== мышь: общее
const ray = new THREE.Raycaster();
const ndc = new THREE.Vector2();
function setRay(ev) {
  const r = canvas.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
}
function pick(ev, objs) { setRay(ev); return ray.intersectObjects(objs, false)[0]; }
function planePoint(ev, z) {
  setRay(ev);
  const pt = new THREE.Vector3();
  return ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 0, 1), -z), pt) ? pt : null;
}
const partMeshes = () => [...S.parts.values()].filter((p) => p.group.visible).map((p) => p.mesh);
function toScreen(v) {
  const r = canvas.getBoundingClientRect();
  const q = v.clone().project(camera);
  return [r.left + (q.x + 1) / 2 * r.width, r.top + (1 - q.y) / 2 * r.height];
}

// ================================================================== режим «Выбор»
let down = null, drag = null;
const SEL = {
  down(ev) {
    const h = pick(ev, partMeshes()); if (!h) return;
    const id = h.object.userData.part; select(id);
    const p = S.parts.get(id);
    drag = { p, z: h.point.z, off: new THREE.Vector3().subVectors(p.group.position, h.point), moved: false };
    controls.enabled = false;
  },
  move(ev) {
    if (!drag) return;
    const pt = planePoint(ev, drag.z); if (!pt) return;
    drag.p.group.position.set(pt.x + drag.off.x, pt.y + drag.off.y, 0);
    drag.moved = Math.hypot(ev.clientX - down.x, ev.clientY - down.y) > 3;
  },
  async up() {
    if (!drag) return;
    const { p, moved } = drag; drag = null;
    if (moved) applyResult(await api.post('/api/move', { part: p.id, dx: p.group.position.x, dy: p.group.position.y }), { full: false });
    else placeGroup(p);
  },
};

// ================================================================== режим «Опоры» (SE)
// Точки опор — настоящего размера на модели (мм): растут при приближении, уменьшаются при отдалении,
// но не меньше minPx пикселей, чтобы не пропадать.
const DOT_MATS = new Set();
function dotMaterial(mm, minPx, ring = false) {
  const m = new THREE.ShaderMaterial({
    uniforms: { mm: { value: mm }, minPx: { value: minPx * renderer.getPixelRatio() }, vh: { value: renderer.domElement.height }, ring: { value: ring ? 1 : 0 } },
    vertexShader: `attribute vec3 pcolor; varying vec3 vC; uniform float mm; uniform float minPx; uniform float vh;
      void main(){ vC = pcolor; vec4 mv = modelViewMatrix * vec4(position, 1.0); gl_Position = projectionMatrix * mv;
        float ppm = projectionMatrix[1][1] * vh * 0.5;               // пикселей на мм (ортография)
        if (projectionMatrix[3][3] == 0.0) ppm /= -mv.z;             // перспектива
        gl_PointSize = max(minPx, mm * ppm); }`,
    fragmentShader: `varying vec3 vC; uniform float ring;
      void main(){ vec2 d = gl_PointCoord - 0.5; float r = length(d); if (r > 0.5) discard;
        if (ring > 0.5) { if (r < 0.32) discard; gl_FragColor = vec4(vC, 1.0); return; }
        gl_FragColor = vec4(r > 0.38 ? vC * 0.55 : vC, 1.0); }`,
    depthTest: false, transparent: true,
  });
  DOT_MATS.add(m);
  return m;
}
// сколько пикселей экрана сейчас занимает 1 мм у цели камеры
function pxPerMM() { return canvas.clientHeight / visibleHeight(); }
function dots(points, color, mm, minPx, ring = false) {
  const g = new THREE.BufferGeometry();
  const pos = new Float32Array(points.length * 3), col = new Float32Array(points.length * 3);
  const c = new THREE.Color(color);
  points.forEach((q, i) => { pos.set([q[0], q[1], q[2]], i * 3); col.set([c.r, c.g, c.b], i * 3); });
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('pcolor', new THREE.BufferAttribute(col, 3));
  const o = new THREE.Points(g, dotMaterial(mm, minPx, ring)); o.renderOrder = 10; o.frustumCulled = false;
  return o;
}
function setDot(o, q, color) {
  const a = o.geometry.attributes;
  a.position.array.set([q[0], q[1], q[2]]); a.position.needsUpdate = true;
  const c = new THREE.Color(color); a.pcolor.array.set([c.r, c.g, c.b]); a.pcolor.needsUpdate = true;
  o.visible = true;
}
const GREEN = 0x1fa34a, RED = 0xd32f2f, HOVER = 0xff8a00, DOT = 0x2f5fb3, GAP = 0xf2c230, INNER = 0x8e3fc4;

const SE = {
  order: [], i: 0, p: null, vis: null, hover: -1, st: null, gaps: { points: [], spots: 0 },
  probeBusy: false, probeNext: null,

  async enter() {
    $('#supbar').hidden = false; $('#suphelp').hidden = false;
    const ids = [...S.parts.keys()];
    $('#sb-info').textContent = 'Проверяю покрытие опорами…';
    const g = await Promise.all(ids.map((id) => api.get(`/api/gaps/${id}`)));
    const spots = new Map(ids.map((id, k) => [id, g[k].spots || 0]));
    // сначала детали с пробелами, потом крупные
    SE.order = ids.sort((a, b) => (spots.get(b) - spots.get(a)) || (S.parts.get(b).data.supports.length - S.parts.get(a).data.supports.length));
    if (S.mode !== 'supports') return;
    await SE.show(S.sel !== null && SE.order.includes(S.sel) ? SE.order.indexOf(S.sel) : 0);
  },
  exit() {
    SE.clear();
    $('#supbar').hidden = true; $('#suphelp').hidden = true;
    for (const p of S.parts.values()) { p.group.visible = true; }
    if (plateGroup) plateGroup.visible = true;
    SE.p = null; SE.st = null;
    setView('top');
    api.post('/api/finish_supports', {}).then(() => loadScene(false));
  },
  newParts() {                                       // пока правили опоры, на платформу добавили детали
    for (const id of S.parts.keys()) if (!SE.order.includes(id)) SE.order.push(id);
    if (SE.p) SE.info();
  },
  clear() {
    if (SE.vis) { SE.vis.traverse((o) => { if (o.material && DOT_MATS.delete(o.material)) o.material.dispose(); }); if (SE.p) SE.p.group.remove(SE.vis); }
    SE.vis = null; SE.hover = -1;
  },
  async show(i) {
    if (!SE.order.length || i < 0) return;
    SE.i = (i + SE.order.length) % SE.order.length;
    SE.clear();
    const id = SE.order[SE.i];
    SE.p = S.parts.get(id);
    S.reviewed.add(id);
    for (const p of S.parts.values()) { p.group.visible = p.id === id; updateSupportVisibility(p); }
    if (plateGroup) plateGroup.visible = false;
    select(id);
    SE.viewPart('bottom');
    await SE.redraw();
  },
  viewPart(v) {
    const p = SE.p; if (!p) return;
    const box = new THREE.Box3().setFromObject(p.mesh);
    const c = box.getCenter(new THREE.Vector3()), sz = box.getSize(new THREE.Vector3());
    frame(c, new THREE.Vector2(sz.x, sz.y), VIEWS[v] || VIEWS.bottom);
  },
  async redraw() {
    const p = SE.p; if (!p) return;
    const gaps = await api.get(`/api/gaps/${p.id}`);
    if (SE.p !== p) return;
    SE.clear();
    SE.gaps = gaps;
    const sup = p.data.supports;
    const vis = new THREE.Group();
    // линии от точки вниз до платформы
    const lp = new Float32Array(sup.length * 6);
    sup.forEach((q, k) => lp.set([q[0], q[1], q[2], q[0], q[1], q[3] || 0], k * 6));
    const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.BufferAttribute(lp, 3));
    SE.lines = new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: 0x8fb0e6 })); vis.add(SE.lines);
    SE.gapDots = dots(gaps.points || [], GAP, 0.15, 3); vis.add(SE.gapDots);
    SE.dots = dots(sup, DOT, 0.39, 4); vis.add(SE.dots);           // Ø вершины опоры 0,39 мм
    // «внутренние» опоры (растут с детали, а не с платформы) — фиолетовые
    const ca = SE.dots.geometry.attributes.pcolor, ci = new THREE.Color(INNER);
    sup.forEach((q, k) => { if (q[3] > 0) ca.array.set([ci.r, ci.g, ci.b], k * 3); });
    ca.needsUpdate = true;
    SE.hoverDot = dots([[0, 0, 0]], HOVER, 0.75, 11, true); SE.hoverDot.visible = false; vis.add(SE.hoverDot);
    SE.cross = dots([[0, 0, 0]], GREEN, 0.6, 10, true); SE.cross.visible = false; vis.add(SE.cross);
    SE.vis = vis; p.group.add(vis);
    SE.info();
  },
  info() {
    const p = SE.p; if (!p) return;
    const n = SE.gaps.spots || 0;
    $('#sb-info').innerHTML = `Деталь <b>${SE.i + 1} из ${SE.order.length}</b> · <b></b> · ${p.data.supports.length} опор` +
      (n ? ` · <span class="gap">${n} ${n === 1 ? 'пробел' : n < 5 ? 'пробела' : 'пробелов'}</span>` : ' · пробелов нет');
    $('#sb-info').querySelectorAll('b')[1].textContent = p.data.name;
  },
  // ближайшая опора к курсору на экране: в пределах самой точки + 4 пикселя, но не меньше 8
  nearest(ev) {
    const p = SE.p; if (!p) return -1;
    let best = -1, bd = Math.max(8, 0.39 * pxPerMM() / 2 + 4);
    const v = new THREE.Vector3();
    p.data.supports.forEach((q, k) => {
      v.set(q[0], q[1], q[2]); p.group.localToWorld(v);
      const [x, y] = toScreen(v);
      const d = Math.hypot(x - ev.clientX, y - ev.clientY);
      if (d < bd) { bd = d; best = k; }
    });
    return best;
  },
  // точка под курсором (в координатах платформы)
  // точка под курсором (в координатах платформы); hit — попали ли в саму деталь (тогда z — высота этой точки)
  cursorWorld(ev, zHint) {
    setRay(ev);
    const h = ray.intersectObject(SE.p.mesh, false)[0];
    if (h) { h.point.hit = true; return h.point; }
    return planePoint(ev, zHint ?? SE.p.mesh.geometry.boundingBox.min.z);
  },
  // проверка «можно ли сюда» на сервере, не больше одного запроса одновременно
  probe(X, Y, ignore, cb, Z) {
    SE.probeNext = { X, Y, ignore, cb, Z };
    if (SE.probeBusy) return;
    const run = async () => {
      const q = SE.probeNext; SE.probeNext = null;
      if (!q || !SE.p) { SE.probeBusy = false; return; }
      SE.probeBusy = true;
      const u = `/api/probe?part=${SE.p.id}&x=${q.X}&y=${q.Y}` + (q.ignore != null ? `&ignore=${q.ignore}` : '') + (q.Z != null ? `&z=${q.Z}` : '');
      const r = await api.get(u);
      q.cb(r);
      SE.probeBusy = false;
      if (SE.probeNext) run();
    };
    run();
  },
  hideMarks() { SE.hover = -1; if (SE.vis) { SE.hoverDot.visible = false; SE.cross.visible = false; } },
  toLocal(pt) { return SE.p.group.worldToLocal(pt.clone()); },
  // показать опору idx в точке (x, y, z) нужным цветом — сама точка и её линия вниз
  place(idx, x, y, z, zb, color) {
    const a = SE.dots.geometry.attributes;
    a.position.array.set([x, y, z], idx * 3); a.position.needsUpdate = true;
    const c = new THREE.Color(color); a.pcolor.array.set([c.r, c.g, c.b], idx * 3); a.pcolor.needsUpdate = true;
    const lp = SE.lines.geometry.attributes.position;
    lp.array.set([x, y, z, x, y, zb], idx * 6); lp.needsUpdate = true;
  },
  restore(idx) {
    const q = SE.p.data.supports[idx];
    SE.place(idx, q[0], q[1], q[2], q[3] || 0, q[3] > 0 ? INNER : DOT);
  },

  move(ev) {
    if (!SE.p || !SE.vis) return;
    if (SE.st && SE.st.kind === 'drag') {
      // точка идёт за мышью сразу; цвет — можно ли её сюда поставить
      const st = SE.st, q = SE.p.data.supports[st.idx];
      const pt = SE.cursorWorld(ev, q[2]); if (!pt) return;
      st.moved = st.moved || Math.hypot(ev.clientX - st.x, ev.clientY - st.y) > 2;
      st.pt = pt;
      const l = SE.toLocal(pt);
      const gz = pt.hit ? l.z : q[2];
      const show = () => SE.place(st.idx, l.x, l.y, gz, st.zb ?? (q[3] || 0), st.ok ? (st.zb > 0 ? INNER : GREEN) : RED);
      show();
      SE.probe(pt.x, pt.y, st.idx, (r) => {
        if (SE.st !== st) return;
        st.ok = r.ok; if (r.ok) st.zb = r.z_base;
        if (st.pt === pt) show();
      }, pt.hit ? pt.z : null);
      return;
    }
    if (SE.st) return;                              // ЛКМ зажата на пустом месте
    const k = SE.nearest(ev);
    SE.hover = k;
    if (k >= 0) {
      setDot(SE.hoverDot, SE.p.data.supports[k], HOVER);
      SE.cross.visible = false; canvas.style.cursor = 'grab';
    } else {
      SE.hoverDot.visible = false; canvas.style.cursor = 'crosshair';
      const pt = SE.cursorWorld(ev); if (!pt) { SE.cross.visible = false; return; }
      const l = SE.toLocal(pt);
      const z = pt.hit ? l.z : SE.p.mesh.geometry.boundingBox.min.z;
      setDot(SE.cross, [l.x, l.y, z], SE.cross.userData.ok ? GREEN : RED);
      SE.probe(pt.x, pt.y, null, (r) => {
        SE.cross.userData.ok = r.ok;
        if (!SE.st && SE.hover < 0 && !free.drag) setDot(SE.cross, [l.x, l.y, z], r.ok ? (r.z_base > 0 ? INNER : GREEN) : RED);
      }, pt.hit ? pt.z : null);
    }
  },
  down(ev) {
    if (!SE.p) return;
    if (SE.hover >= 0) {
      SE.st = { kind: 'drag', idx: SE.hover, x: ev.clientX, y: ev.clientY, moved: false, ok: true };
      canvas.style.cursor = 'grabbing';
      SE.hoverDot.visible = false;
      SE.move(ev);                                  // сразу под курсор
    } else {
      SE.st = { kind: 'add', x: ev.clientX, y: ev.clientY };
    }
  },
  async rightWhileLeft() {                     // ЛКМ зажата + ПКМ
    const st = SE.st; if (!st) return;
    SE.st = { kind: 'cancelled' };
    if (st.kind === 'drag') await SE.remove(st.idx);
  },
  async up(ev) {
    const st = SE.st; SE.st = null; canvas.style.cursor = 'default';
    if (!st || st.kind === 'cancelled') return;
    if (st.kind === 'drag') {
      if (!st.moved || !st.pt) { SE.restore(st.idx); return; }
      const r = await api.post('/api/move_support', { part: SE.p.id, index: st.idx, x: st.pt.x, y: st.pt.y, z: st.pt.hit ? st.pt.z : null, ribs: false });
      if (!r.ok) { SE.restore(st.idx); toast(r.message || 'Сюда нельзя — опора осталась на месте'); return; }
      await SE.done(r);
    } else if (st.kind === 'add') {
      if (Math.hypot(ev.clientX - st.x, ev.clientY - st.y) > 4) return;
      const pt = SE.cursorWorld(ev); if (!pt) return;
      const r = await api.post('/api/add_support', { part: SE.p.id, x: pt.x, y: pt.y, z: pt.hit ? pt.z : null, ribs: false });
      if (!r.ok) { toast(r.message); return; }
      await SE.done(r);
    }
  },
  async remove(idx) {
    const r = await api.post('/api/remove_support', { part: SE.p.id, index: idx, ribs: false });
    if (!r.ok) return toast(r.message);
    await SE.done(r);
  },
  async done(r) {
    await applyResult(r, { full: false });
    S.scene.can_undo = true; S.scene.can_redo = false; renderSide();
    await SE.redraw();
  },
};
$('#sb-prev').onclick = () => SE.show(SE.i - 1);
$('#sb-next').onclick = () => SE.show(SE.i + 1);
$('#sb-done').onclick = () => setMode('select');

// ================================================================== режим «Поворот» (RG)
const AX = { x: new THREE.Vector3(1, 0, 0), y: new THREE.Vector3(0, 1, 0), z: new THREE.Vector3(0, 0, 1) };
const AXCOL = { x: 0xd32f2f, y: 0x2e9d3a, z: 0x2f5fd3 };
const RG = {
  p: null, gizmo: null, rings: {}, hot: null, st: null, lastStats: 0,
  attach(id) {
    RG.detach();
    const p = S.parts.get(id); if (!p) return;
    RG.p = p;
    const box = p.mesh.geometry.boundingBox;
    const c = box.getCenter(new THREE.Vector3()), sz = box.getSize(new THREE.Vector3());
    const R = Math.max(sz.x, sz.y, sz.z) * 0.62 + 1;
    const g = new THREE.Group(); g.position.copy(c);
    for (const a of ['x', 'y', 'z']) {
      const vis = new THREE.Mesh(new THREE.TorusGeometry(R, Math.max(0.18, R * 0.012), 8, 128),
        new THREE.MeshBasicMaterial({ color: AXCOL[a], depthTest: false, transparent: true, opacity: .9 }));
      const hit = new THREE.Mesh(new THREE.TorusGeometry(R, Math.max(1.2, R * 0.05), 6, 96), new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false }));
      for (const m of [vis, hit]) { if (a === 'x') m.rotation.y = Math.PI / 2; if (a === 'y') m.rotation.x = Math.PI / 2; }
      vis.renderOrder = 20; hit.userData.axis = a;
      g.add(vis, hit); RG.rings[a] = { vis, hit };
    }
    RG.gizmo = g; p.group.add(g);
    RG.center = c.clone();
  },
  detach() {
    if (RG.gizmo && RG.p) RG.p.group.remove(RG.gizmo);
    if (RG.p) { RG.p.mesh.matrixAutoUpdate = true; RG.p.mesh.position.set(0, 0, 0); RG.p.mesh.rotation.set(0, 0, 0); RG.p.mesh.updateMatrix(); }
    RG.gizmo = null; RG.p = null; RG.rings = {}; RG.hot = null; RG.st = null;
  },
  ringAt(ev) {
    if (!RG.gizmo) return null;
    const h = pick(ev, Object.values(RG.rings).map((r) => r.hit));
    return h ? h.object.userData.axis : null;
  },
  setHot(a) {
    RG.hot = a;
    for (const [k, r] of Object.entries(RG.rings)) r.vis.material.opacity = !a || a === k ? .95 : .25;
    canvas.style.cursor = a ? 'grab' : 'default';
  },
  // угол по движению мыши вдоль касательной к кольцу в точке захвата: 0,5° на пиксель.
  // Работает при любом виде, даже когда кольцо видно «с ребра».
  angleAt(ev) {
    const st = RG.st;
    return ((ev.clientX - st.x) * st.tx + (ev.clientY - st.y) * st.ty) * 0.5;
  },
  down(ev) {
    const a = RG.ringAt(ev);
    if (!a) {               // щелчок по детали — выбрать её
      const h = pick(ev, partMeshes());
      if (h) select(h.object.userData.part);
      return;
    }
    controls.enabled = false;
    const h = pick(ev, Object.values(RG.rings).map((r) => r.hit));
    const axW = AX[a].clone().applyQuaternion(RG.p.group.quaternion).normalize();
    const cW = RG.p.group.localToWorld(RG.center.clone());
    const tan = new THREE.Vector3().crossVectors(axW, h.point.clone().sub(cW)).normalize();
    const s0 = toScreen(h.point), s1 = toScreen(h.point.clone().addScaledVector(tan, 2));
    let tx = s1[0] - s0[0], ty = s1[1] - s0[1];
    const l = Math.hypot(tx, ty) || 1; tx /= l; ty /= l;
    RG.st = { axis: a, deg: 0, angle0: RG.p.data.angle, x: ev.clientX, y: ev.clientY, tx, ty };
    if (a !== 'z') { RG.p.sup.visible = false; RG.p.rib.visible = false; }
    canvas.style.cursor = 'grabbing';
  },
  move(ev) {
    if (!RG.st) { RG.setHot(RG.ringAt(ev)); return; }
    let d = RG.angleAt(ev);
    const step = ev.ctrlKey ? 0 : ev.shiftKey ? 1 : 5;
    if (step) d = Math.round(d / step) * step;
    RG.st.deg = d;
    const p = RG.p;
    if (RG.st.axis === 'z') {
      p.group.rotation.z = (RG.st.angle0 + d) * Math.PI / 180;
    } else {
      const c = RG.center;
      const R = new THREE.Matrix4().makeRotationAxis(AX[RG.st.axis], d * Math.PI / 180);
      const M = new THREE.Matrix4().makeTranslation(c.x, c.y, c.z).multiply(R).multiply(new THREE.Matrix4().makeTranslation(-c.x, -c.y, -c.z));
      p.mesh.matrixAutoUpdate = false; p.mesh.matrix.copy(M);
      const now = performance.now();
      if (now - RG.lastStats > 120) {              // подсветка и цифры не чаще ~8 раз в секунду
        RG.lastStats = now;
        showStats(classify(p.mesh, new THREE.Matrix3().setFromMatrix4(R)), true);
      }
    }
    $('#stage').textContent = `Поворот вокруг ${RG.st.axis.toUpperCase()}: ${d.toFixed(step ? 0 : 1)}°`;
  },
  async up() {
    const st = RG.st; if (!st) return;
    RG.st = null; controls.enabled = true; canvas.style.cursor = 'default';
    const p = RG.p, id = p.id;
    const reset = () => {
      p.mesh.matrixAutoUpdate = true; p.mesh.position.set(0, 0, 0); p.mesh.rotation.set(0, 0, 0); p.mesh.updateMatrix();
      p.mesh.userData.stats = classify(p.mesh, null); updateSupportVisibility(p); placeGroup(p); renderSide();
    };
    if (Math.abs(st.deg) < 1e-6) { reset(); return; }
    if (st.axis === 'z') {
      await applyResult(await api.post('/api/rotate', { part: id, absolute: st.angle0 + st.deg }), { full: false });
      $('#stage').textContent = 'Готово';
      return;
    }
    if (!(await confirmReset(id))) { reset(); return; }
    $('#stage').textContent = 'Опоры считаются заново…';
    const r = await api.post('/api/orient', { part: id, axis: st.axis, deg: st.deg });
    reset();
    await applyResult(r);
    RG.attach(id);
    $('#stage').textContent = 'Готово';
  },
};

// ================================================================== обработчики мыши
canvas.addEventListener('contextmenu', (e) => e.preventDefault());
// «Поворот»: ПКМ вращает вид, только если под курсором нет детали (решаем раньше, чем нажатие получит OrbitControls)
view.addEventListener('pointerdown', (ev) => {
  if (ev.button === 2 && S.mode === 'rotate') orbit.mouseButtons.RIGHT = pick(ev, partMeshes()) ? null : THREE.MOUSE.ROTATE;
}, { capture: true });
canvas.addEventListener('pointerdown', (ev) => {
  if (ev.button !== 0) return;
  down = { x: ev.clientX, y: ev.clientY };
  if (S.mode === 'select') SEL.down(ev);
  else if (S.mode === 'supports') SE.down(ev);
  else if (S.mode === 'rotate') RG.down(ev);
});
// вторую кнопку при зажатой первой браузер присылает как mousedown, а не pointerdown
canvas.addEventListener('mousedown', (ev) => {
  if (ev.button === 2 && (ev.buttons & 1) && S.mode === 'supports') { ev.preventDefault(); SE.rightWhileLeft(); }
});
canvas.addEventListener('pointermove', (ev) => {
  if (free.drag) return;                             // крутим вид — опоры не ищем
  if (S.mode === 'select') SEL.move(ev);
  else if (S.mode === 'supports') SE.move(ev);
  else if (S.mode === 'rotate') RG.move(ev);
});
window.addEventListener('pointerup', async (ev) => {
  if (ev.button !== 0 || !down) return;
  down = null;
  if (S.mode === 'select') { orbit.enabled = true; await SEL.up(); }
  else if (S.mode === 'supports') await SE.up(ev);
  else if (S.mode === 'rotate') await RG.up();
});

window.addEventListener('keydown', async (e) => {
  if (e.target.tagName === 'INPUT') return;
  const k = e.key.toLowerCase();
  if ((e.ctrlKey || e.metaKey) && (k === 'z' || k === 'я')) { e.preventDefault(); return undoRedo(e.shiftKey ? 'redo' : 'undo'); }
  if ((e.ctrlKey || e.metaKey) && (k === 'y' || k === 'н')) { e.preventDefault(); return undoRedo('redo'); }
  if (e.ctrlKey || e.metaKey) return;
  if (k === 'escape') return setMode('select');
  if (k === 'v' || k === 'м') return setMode('select');
  if (k === 't' || k === 'е') return setMode('rotate');
  if (k === 's' || k === 'ы') return setMode('supports');
  if (S.mode === 'supports') {
    if (k === 'n' || k === 'т') return SE.show(SE.i + 1);
    if (k === 'p' || k === 'з') return SE.show(SE.i - 1);
    if ((k === 'delete' || k === 'backspace') && SE.hover >= 0) { const i = SE.hover; SE.hover = -1; return SE.remove(i); }
    return;
  }
  if (S.sel === null) return;
  const p = S.parts.get(S.sel);
  if (k === 'r' || k === 'к') return applyResult(await api.post('/api/rotate', { part: S.sel, deg: e.shiftKey ? -15 : 15 }), { full: false });
  const step = e.shiftKey ? 5 : 0.5;
  const mv = { arrowleft: [-step, 0], arrowright: [step, 0], arrowup: [0, step], arrowdown: [0, -step] }[k];
  if (mv) { e.preventDefault(); applyResult(await api.post('/api/move', { part: S.sel, dx: p.data.dx + mv[0], dy: p.data.dy + mv[1] }), { full: false }); }
});

// ================================================================== старт
function loop() { controls.update(); renderer.render(scene, camera); requestAnimationFrame(loop); }
resize(); setView('top'); loop();
(async () => {
  const d = await api.get('/api/defaults');
  $('#out').value = d.output;
  await browse(d.input);
  S.rev = (await api.get('/api/status')).rev;
  await loadScene(true);
  poll();
})();
window.truprep = { S, SE, RG, F, free, setView, select, setMode, get camera() { return camera; }, get controls() { return controls; }, toScreen };
