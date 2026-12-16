// The opening scene: ad set A's 124 orders as parcels on a doorstep. Scroll position decides where each one is.
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";

const story = document.getElementById("story"), canvas = document.getElementById("scene"), tip = document.getElementById("tip");
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const A = DEMO.adSets[0], N = A.orders;

function random(seed) { // the same scatter on every visit
  return () => { seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
// Orders in transit trail behind the tempo in a rising ribbon, round and round in front of the door
const RING = [0.9, 2.7, 3.1, 2.4], lap = time => 0.5 + time * 0.3;
function circle(to, part, time) {
  const a = lap(time) - 0.8 - part * 13, [cx, cz, rx, rz] = RING;
  to.p.set(cx + Math.sin(a) * rx, 1.9 + part * 2.6, cz + Math.cos(a) * rz);
  to.q.setFromAxisAngle(UP, Math.atan2(Math.sin(a) * rz, Math.cos(a) * rx));
}
const UP = new THREE.Vector3(0, 1, 0);
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const smooth = t => t * t * t * (t * (t * 6 - 15) + 10);

function start() {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.toneMapping = THREE.NeutralToneMapping;
  renderer.toneMappingExposure = 1.08;
  const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(30, 1, 0.1, 80);

  const sky = new THREE.HemisphereLight("#fff1e4", "#8a3a34", 1.7); scene.add(sky);
  const sun = new THREE.DirectionalLight("#fff0da", 2.7);
  sun.position.set(-6, 9, 8);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -11, right: 11, top: 9, bottom: -7, near: 1, far: 30 });
  sun.shadow.bias = -0.0004; sun.shadow.normalBias = 0.03; sun.shadow.radius = 5;
  scene.add(sun);
  const glow = new THREE.PointLight("#ffb648", 9, 8, 1.8);
  glow.position.set(0, 2.1, -2.2);
  const street = new THREE.PointLight("#ffc987", 0, 22, 1.6); street.position.set(0, 6.5, 8.5); // the street lamp, lit at night
  scene.add(glow, street);
  const when = { d: 0, r: 1, t: 2 }; // the part of the story in which each kind moves

  const solid = (color, more) => new THREE.MeshStandardMaterial({ color, roughness: 0.85, ...more });
  const put = (geometry, material, x, y, z, parent = scene) => {
    const m = new THREE.Mesh(geometry, material);
    m.position.set(x, y, z); m.castShadow = m.receiveShadow = true; parent.add(m); return m;
  };
  const box = (w, h, d, r = 0.04) => new RoundedBoxGeometry(w, h, d, 2, r);

  // Ground: only shadows, so the page's own red is the floor
  const floor = put(new THREE.PlaneGeometry(60, 40), new THREE.ShadowMaterial({ color: "#3d0705", opacity: 0.42 }), 0, 0, 0);
  floor.rotation.x = -Math.PI / 2; floor.castShadow = false;
  const bulbs = new THREE.MeshBasicMaterial({ color: "#ffd98a" }), lampOff = new THREE.Color("#e0913c"), lampOn = new THREE.Color("#fff0bd");
  buildHouse();
  const { pool, far, lanterns } = buildStreet(), tempo = buildTempo();
  const parcels = buildParcels();

  function arch(w, h) { // a doorway outline with a pointed top, as on an old courtyard house
    const s = new THREE.Shape(), r = w / 2, straight = h - r * 1.15;
    s.moveTo(-r, 0); s.lineTo(-r, straight);
    s.bezierCurveTo(-r, straight + r * 0.75, -r * 0.42, h - r * 0.22, 0, h);
    s.bezierCurveTo(r * 0.42, h - r * 0.22, r, straight + r * 0.75, r, straight);
    s.lineTo(r, 0); s.closePath(); return s;
  }

  function buildHouse() {
    const plaster = solid("#b4503f"), lime = solid("#fff3e2"), wood = solid("#0d6353", { roughness: 0.6 }),
      dark = solid("#084539", { roughness: 0.6 }), brass = solid("#e9a928", { metalness: 0.7, roughness: 0.35 }), stone = solid("#e6c4a4");
    const front = new THREE.Shape();
    front.moveTo(-5, 0); front.lineTo(-5, 6.1); front.lineTo(5, 6.1); front.lineTo(5, 0); front.closePath();
    const hole = new THREE.Path(arch(2.7, 4).getPoints(24)); front.holes.push(hole);
    for (const x of [-3.45, 3.45]) { const p = arch(1.15, 1.9).getPoints(16).map(v => new THREE.Vector2(v.x + x, v.y + 2.25)); front.holes.push(new THREE.Path(p)); }
    const wall = put(new THREE.ExtrudeGeometry(front, { depth: 0.6, bevelEnabled: false, curveSegments: 24 }), plaster, 0, 0.6, -4);
    put(box(10.4, 0.6, 1.1), stone, 0, 0.3, -3.75);
    // White painted trim
    const trim = (w, h, t, x, y) => { const s = arch(w + t * 2, h + t * 1.3); s.holes.push(new THREE.Path(arch(w, h).getPoints(24)));
      put(new THREE.ExtrudeGeometry(s, { depth: 0.1, bevelEnabled: true, bevelSize: 0.02, bevelThickness: 0.02, curveSegments: 24 }), lime, x, y, -3.4); };
    trim(2.7, 4, 0.2, 0, 0.6);
    for (const x of [-3.45, 3.45]) {
      trim(1.15, 1.9, 0.12, x, 2.85);
      put(box(1.55, 0.14, 0.5), lime, x, 2.8, -3.25);
      for (let i = -2; i <= 2; i++) put(new THREE.CylinderGeometry(0.03, 0.03, 1.9, 8), dark, x + i * 0.22, 3.75, -3.65);
    }
    put(box(10.5, 0.2, 1), lime, 0, 6.75, -3.65);
    put(box(10.1, 0.5, 0.7), plaster, 0, 7.05, -3.7);
    for (let i = 0; i < 13; i++) put(new THREE.SphereGeometry(0.2, 16, 12, 0, 6.3, 0, 1.6), lime, -4.8 + i * 0.8, 7.28, -3.65);
    for (let i = 0; i < 24; i++) put(box(0.15, 0.2, 0.15, 0.02), lime, -4.83 + i * 0.42, 6.52, -3.3);
    // Lit room behind the door, then the two leaves standing open
    put(new THREE.PlaneGeometry(9.6, 5.9), new THREE.MeshBasicMaterial({ map: lamplight() }), 0, 3.45, -4.05).castShadow = false;
    for (const side of [-1, 1]) {
      const leaf = new THREE.Group(); leaf.position.set(side * 1.36, 0.6, -3.35); leaf.rotation.y = side * 1.18; scene.add(leaf);
      put(box(1.32, 3, 0.1), wood, -side * 0.66, 1.5, 0, leaf);
      for (const y of [0.65, 1.55, 2.4]) { put(box(0.92, y > 2 ? 0.58 : 0.72, 0.14), dark, -side * 0.66, y, 0, leaf);
        for (const dx of [-0.28, 0, 0.28]) put(new THREE.SphereGeometry(0.045, 10, 8), brass, -side * 0.66 + dx, y, 0.08, leaf); }
    }
    for (let i = 0; i < 3; i++) put(box(4.6 + i * 0.9, 0.2, 0.55), stone, 0, 0.5 - i * 0.2, -2.95 + i * 0.5);
    // Marigold toran over the door
    const r = random(7), spots = [], leaves = [];
    for (let i = 0; i <= 44; i++) { const t = i / 44 * 4, x = -1.75 + i / 44 * 3.5; spots.push([x, 4.95 - Math.abs(Math.sin(t * Math.PI)) * 0.34, -3.12]); }
    for (let k = 0; k <= 4; k++) { const x = -1.75 + k * 0.875, long = k === 0 || k === 4 ? 14 : 4;
      for (let j = 1; j <= long; j++) spots.push([x, 4.95 - j * 0.15, -3.1]); if (k < 4) leaves.push([x + 0.44, 4.4]); }
    const flowers = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(0.095, 1), solid("#fff", { flatShading: true }), spots.length), o = new THREE.Object3D();
    spots.forEach((s, i) => { o.position.set(...s); o.rotation.set(r() * 6, r() * 6, 0); o.scale.setScalar(0.9 + r() * 0.35); o.updateMatrix();
      flowers.setMatrixAt(i, o.matrix); flowers.setColorAt(i, new THREE.Color(i % 5 === 2 ? "#e8661c" : "#ffb21e")); });
    flowers.castShadow = true; scene.add(flowers);
    for (const [x, y] of leaves) { const l = put(new THREE.ConeGeometry(0.1, 0.42, 5), solid("#2f8f4e"), x, y, -3.12); l.rotation.z = Math.PI; l.scale.z = 0.3; }
    // Clay lamps on the plinth
    for (const x of [-4.5, -2.75, 2.75, 4.5]) { put(new THREE.CylinderGeometry(0.17, 0.09, 0.12, 16), solid("#8d3a1f"), x, 0.67, -3.35);
      const f = put(new THREE.SphereGeometry(0.06, 10, 10), bulbs, x, 0.82, -3.35); f.scale.y = 1.9; f.castShadow = false; }
    rangoli(); return wall;
  }

  function lamplight() { // the rooms behind the openings: bright at the lamp, darker towards the floor and edges
    const c = document.createElement("canvas"); c.width = 960; c.height = 590; const g = c.getContext("2d");
    g.fillStyle = "#b8541c"; g.fillRect(0, 0, 960, 590);
    for (const [x, y, rad] of [[480, 250, 250], [135, 245, 150], [825, 245, 150]]) { const f = g.createRadialGradient(x, y, 8, x, y, rad);
      f.addColorStop(0, "#fff0b8"); f.addColorStop(0.3, "#ffc95f"); f.addColorStop(1, "rgba(184,84,28,0)"); g.fillStyle = f; g.fillRect(0, 0, 960, 590); }
    g.fillStyle = "#7a2f14"; g.fillRect(476, 0, 8, 215); g.beginPath(); g.moveTo(445, 250); g.lineTo(515, 250); g.lineTo(496, 208); g.lineTo(464, 208); g.fill();
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
  }

  function buildStreet() {
    // Courtyard tiles that only show where the light falls
    const c = document.createElement("canvas"); c.width = c.height = 1024; const g = c.getContext("2d"), r = random(5);
    for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) { g.fillStyle = `rgba(255,${176 + r() * 24 | 0},110,${0.2 + r() * 0.13})`; g.fillRect(x * 64 + 1.5, y * 64 + 1.5, 61, 61); }
    g.globalCompositeOperation = "destination-in"; const f = g.createRadialGradient(512, 440, 60, 512, 512, 505);
    f.addColorStop(0, "#000"); f.addColorStop(0.45, "rgba(0,0,0,.75)"); f.addColorStop(1, "rgba(0,0,0,0)"); g.fillStyle = f; g.fillRect(0, 0, 1024, 1024);
    const map = new THREE.CanvasTexture(c); map.colorSpace = THREE.SRGBColorSpace; map.anisotropy = 8;
    const pool = new THREE.Mesh(new THREE.PlaneGeometry(27, 19), new THREE.MeshBasicMaterial({ map, transparent: true, depthWrite: false }));
    pool.rotation.x = -Math.PI / 2; pool.position.set(0.5, 0.003, 1); pool.renderOrder = -1; scene.add(pool);
    // Two rows of rooftops behind, only a shade darker than the sky
    const far = [];
    for (const [z, low, high, seed, shade] of [[-13, 4.5, 9.5, 21, 0.1], [-8.5, 2.4, 6, 9, 0.17]]) {
      const q = random(seed), s = new THREE.Shape(); let x = -34; s.moveTo(x, 0);
      while (x < 34) { const w = 1.8 + q() * 2.6, h = low + q() * (high - low); s.lineTo(x, h);
        if (q() < 0.16) { s.lineTo(x + w * 0.2, h); s.bezierCurveTo(x + w * 0.2, h + w * 0.5, x + w * 0.45, h + w * 0.55, x + w * 0.5, h + w * 0.8); s.bezierCurveTo(x + w * 0.55, h + w * 0.55, x + w * 0.8, h + w * 0.5, x + w * 0.8, h); }
        else if (q() < 0.5) { s.lineTo(x + w * 0.6, h); s.lineTo(x + w * 0.6, h + 0.6); s.lineTo(x + w * 0.85, h + 0.6); s.lineTo(x + w * 0.85, h); }
        s.lineTo(x + w, h); x += w; }
      s.lineTo(x, 0); const m = new THREE.Mesh(new THREE.ShapeGeometry(s, 8), new THREE.MeshBasicMaterial({ color: "#2a0306", transparent: true, opacity: shade, depthWrite: false }));
      m.position.z = z; m.renderOrder = -2; scene.add(m); far.push(m);
    }
    // Bulbs looped under the roof, then out to a pole on the street
    const spots = []; for (let i = 0; i <= 60; i++) spots.push([-5 + i / 6, 6.3 - Math.abs(Math.sin(i / 60 * 6 * Math.PI)) * 0.42, -3.12]);
    for (let i = 1; i <= 24; i++) { const t = i / 24; spots.push([5 + t * 4.2, 6.3 - Math.sin(t * Math.PI) * 1 + t * 0.2, -3.1 + t * 2]); }
    const o = new THREE.Object3D(), m = new THREE.InstancedMesh(new THREE.SphereGeometry(0.055, 8, 6), bulbs, spots.length);
    spots.forEach((p, i) => { o.position.set(...p); o.updateMatrix(); m.setMatrixAt(i, o.matrix); }); scene.add(m);
    put(new THREE.CylinderGeometry(0.06, 0.08, 6.6, 8), solid("#5a1a12"), 9.2, 3.3, -1.1);
    // Paper lanterns hung for Diwali
    const lanterns = [-1, 1].map(side => { const g = new THREE.Group(); g.position.set(side * 2.15, 6.45, -2.9); scene.add(g);
      put(new THREE.CylinderGeometry(0.012, 0.012, 0.7, 5), solid("#5a1a12"), 0, -0.35, 0, g);
      const body = put(new THREE.OctahedronGeometry(0.42, 0), new THREE.MeshStandardMaterial({ color: "#ff8a1f", emissive: "#ff7a12", emissiveIntensity: 0.5, flatShading: true }), 0, -1.05, 0, g); body.scale.set(0.85, 1, 0.85);
      for (const k of [-1, 0, 1]) put(box(0.09, 0.55, 0.02, 0.005), solid(k ? "#ffd27a" : "#f4467c"), k * 0.13, -1.65, 0, g);
      g.userData.glow = body.material; return g; });
    return { pool, far, lanterns };
  }

  function buildTempo() { // the three-wheeled delivery tempo, nose towards +x
    const g = new THREE.Group(), green = solid("#0f7a5f", { roughness: 0.4 }), yellow = solid("#ffbf2e", { roughness: 0.4 }), dark = solid("#2b1311", { roughness: 0.5 }), glass = solid("#ffe9c4", { roughness: 0.15, emissive: "#b97a2c", emissiveIntensity: 0.4 });
    const nose = new THREE.Shape(); nose.moveTo(0, 0); nose.lineTo(1.12, 0); nose.bezierCurveTo(1.22, 0.4, 1.1, 0.62, 0.95, 0.78); nose.lineTo(0.66, 1.42); nose.lineTo(0, 1.42); nose.closePath();
    put(new THREE.ExtrudeGeometry(nose, { depth: 1.02, bevelEnabled: true, bevelSize: 0.05, bevelThickness: 0.05 }), yellow, 0.12, 0.32, -0.51, g);
    put(box(0.95, 0.1, 1.2), green, 0.5, 1.82, 0, g);
    for (const z of [-0.58, 0.58]) put(box(0.48, 0.5, 0.02, 0.01), glass, 0.5, 1.36, z, g);
    const screen = put(box(0.03, 0.62, 0.86, 0.01), glass, 1.02, 1.42, 0, g); screen.rotation.z = 0.42;
    put(box(1.75, 0.12, 1.24), green, -0.88, 0.5, 0, g);
    for (const z of [-0.6, 0.6]) put(box(1.75, 0.5, 0.06), green, -0.88, 0.78, z, g);
    put(box(0.06, 0.5, 1.2), green, -1.73, 0.78, 0, g);
    for (const [x, z] of [[-1.2, -0.56], [-1.2, 0.56], [0.95, 0]]) { const w = put(new THREE.CylinderGeometry(0.27, 0.27, 0.16, 20), dark, x, 0.27, z, g); w.rotation.x = Math.PI / 2; }
    const lamp = put(new THREE.SphereGeometry(0.13, 12, 10), bulbs, 1.28, 0.72, 0, g); lamp.castShadow = false;
    for (const [x, y, z] of [[-0.5, 0.84, -0.2], [-1.25, 0.84, 0.2]]) put(box(0.62, 0.5, 0.55), solid("#e9a03a"), x, y, z, g);
    g.scale.setScalar(1.4); g.visible = false; scene.add(g); return g;
  }

  function rangoli() {
    const c = document.createElement("canvas"); c.width = c.height = 1024; const g = c.getContext("2d");
    g.translate(512, 512);
    for (const [n, rad, len, wide, col] of [[16, 330, 130, 46, "#f2b430"], [16, 215, 120, 40, "#fff3e2"], [8, 95, 120, 46, "#f07f2e"]])
      for (let i = 0; i < n; i++) { g.save(); g.rotate(i / n * 6.2832); g.beginPath(); g.moveTo(0, -rad); g.bezierCurveTo(wide, -rad - len * 0.35, wide * 0.7, -rad - len * 0.8, 0, -rad - len);
        g.bezierCurveTo(-wide * 0.7, -rad - len * 0.8, -wide, -rad - len * 0.35, 0, -rad); g.fillStyle = col; g.fill(); g.restore(); }
    g.fillStyle = "#fff3e2"; for (const [n, rad, s] of [[48, 490, 8], [32, 322, 7], [1, 0, 40]]) for (let i = 0; i < n; i++) { const a = i / n * 6.2832; g.beginPath(); g.arc(Math.cos(a) * rad, Math.sin(a) * rad, s, 0, 7); g.fill(); }
    const map = new THREE.CanvasTexture(c); map.colorSpace = THREE.SRGBColorSpace; map.anisotropy = 8;
    const m = new THREE.Mesh(new THREE.PlaneGeometry(3.6, 3.6), solid("#fff", { map, transparent: true, roughness: 1, polygonOffset: true, polygonOffsetFactor: -1 }));
    m.rotation.x = -Math.PI / 2; m.position.set(0, 0.006, 0.4); m.receiveShadow = true; scene.add(m);
  }

  function label() { // kraft card with tape and an address label
    const c = document.createElement("canvas"); c.width = c.height = 256; const g = c.getContext("2d"), r = random(3);
    g.fillStyle = "#f6dcb8"; g.fillRect(0, 0, 256, 256);
    for (let i = 0; i < 900; i++) { g.fillStyle = `rgba(120,70,30,${r() * 0.06})`; g.fillRect(r() * 256, r() * 256, 22, 1); }
    g.fillStyle = "rgba(190,120,60,.55)"; g.fillRect(104, 0, 48, 256);
    g.fillStyle = "#fffaf2"; g.fillRect(26, 138, 92, 84); g.fillStyle = "#4a2a20";
    for (const [y, w] of [[150, 66], [162, 50], [174, 60]]) g.fillRect(36, y, w, 5);
    for (let x = 36; x < 106; x += 4 + (r() * 4 | 0)) g.fillRect(x, 190, 2, 22);
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t;
  }

  function buildParcels() {
    const W = 0.84, H = 0.56, D = 0.66, r = random(11);
    const mesh = new THREE.InstancedMesh(new RoundedBoxGeometry(W, H, D, 2, 0.035), solid("#fff", { map: label() }), N);
    mesh.castShadow = mesh.receiveShadow = true; mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage); mesh.frustumCulled = false;
    const colors = { d: new THREE.Color("#fff2dc"), r: new THREE.Color("#8d5348"), t: new THREE.Color("#ffb01f") };
    const turn = (x, y, z) => new THREE.Quaternion().setFromEuler(new THREE.Euler(x, y, z));
    const pose = (x, y, z, q) => ({ p: new THREE.Vector3(x, y, z), q });
    let door = 0, back = 0, road = 0;
    const atDoor = () => { // two stacks either side of the steps, then a row in front of them
      const k = door++, side = k % 2 ? 1 : -1, n = k >> 1, layer = Math.floor(n / 9), cell = n % 9;
      return pose(side * (2.95 + (cell % 3) * 0.93) + (r() - 0.5) * 0.06, H / 2 + layer * (H + 0.005), -2.35 + Math.floor(cell / 3) * 0.76 + (r() - 0.5) * 0.05, turn(0, (r() - 0.5) * 0.16, 0)); };
    const goneBack = () => { // dropped in a loose heap, far from the door
      const k = back++, layer = k < 26 ? 0 : k < 42 ? 1 : 2, a = k * 2.4, ring = Math.sqrt((layer ? (k - (layer > 1 ? 42 : 26)) + 0.5 : k + 0.6)) * (layer ? 0.42 : 0.52);
      return pose(-5.1 + Math.cos(a) * ring * 1.12, H / 2 + layer * 0.5 + (layer ? 0.05 : 0), 3.3 + Math.sin(a) * ring, turn(layer ? (r() - 0.5) * 0.5 : 0, r() * 6.3, layer ? (r() - 0.5) * 0.5 : 0)); };
    const onRoad = () => ({ ...pose(0, 0, 0, turn(0, 0, 0)), turn: road++ / 43 });
    // Those that leave first sit on top, so nothing is ever left hanging
    const slot = []; [...A.now].map((now, i) => [when[now], i]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).forEach(([, i], n) => { slot[i] = N - 1 - n; });
    const list = [...A.now].map((now, i) => {
      const later = A.later[i], col = slot[i] % 10, rest = Math.floor(slot[i] / 10), layer = Math.floor(rest / 4), row = rest % 4;
      const stack = pose((col - 4.5) * (W + 0.025) + (r() - 0.5) * 0.03, H / 2 + layer * (H + 0.004), 3.5 - row * (D + 0.03) + (r() - 0.5) * 0.03, turn(0, (r() - 0.5) * 0.05, 0));
      return { i, now, later, stack, lag: r(), spin: (r() - 0.5) * 2.4, lift: 0, hop: 0, speed: 0, at: new THREE.Vector3(), mark: "", fall: 0.1 + layer * 0.26 + col * 0.018 + r() * 0.2 };
    });
    [...list].sort((a, b) => when[a.now] - when[b.now] || (a.later > b.later) - (a.later < b.later) || a.i - b.i).forEach((b, n) => { b.order = n; });
    for (const b of list) b.mid = b.now === "d" ? atDoor() : b.now === "r" ? goneBack() : onRoad();
    for (const b of list) b.end = b.now === "t" ? (b.later === "d" ? atDoor() : goneBack()) : b.mid;
    return { mesh, list, colors };
  }

  const ARRIVED = 2.6; let clock = 0; // seconds since the parcels started falling
  // Where one parcel is at story position s (0 = as Meta counts them, 4 = a week later)
  const q = new THREE.Quaternion(), v = new THREE.Vector3(), o = new THREE.Object3D(), tint = new THREE.Color();
  function place(b, s, time) {
    const { colors } = parcels, part = from => smooth(clamp((s - from - 0.12 - b.lag * 0.3) / 0.5));
    const go = part(when[b.now]), finish = b.now === "t" ? part(3) : 0;
    if (b.now === "t" && go && finish < 1) circle(b.mid, b.mid.turn, calm.matches ? 0 : time);
    const [from, to, t] = finish > 0 ? [b.mid, b.end, finish] : [b.stack, b.mid, go];
    v.lerpVectors(from.p, to.p, t); v.y += Math.sin(Math.PI * t) * (1.5 + b.lag * 1.3);
    q.slerpQuaternions(from.q, to.q, t);
    b.mark = finish > 0.85 ? b.later : go > 0.85 ? b.now : "";
    o.scale.setScalar(1);
    if (clock < ARRIVED) { // falling into the stack on arrival: free fall, then one small bounce
      const t = clock - b.fall, down = Math.sqrt(2 * (wide ? 11 : 4) / 34), after = t - down;
      v.y += t < down ? (wide ? 11 : 4) - 17 * Math.max(0, t) ** 2 : Math.max(0, 2.6 * after - 17 * after * after);
      o.scale.setScalar(clamp(t * 9, 0.001));
    }
    b.at.copy(v); o.position.copy(v); o.position.y += b.lift * 0.26 + b.hop; o.quaternion.copy(q);
    if (t > 0 && t < 1) o.rotateX(Math.sin(Math.PI * t) * b.spin);
    o.updateMatrix(); parcels.mesh.setMatrixAt(b.i, o.matrix);
    tint.copy(colors.d).lerp(colors[b.now], b.now === "d" ? 0 : go); if (finish) tint.lerp(colors[b.later], finish);
    if (b.lift > 0.01) tint.lerp(white, b.lift * 0.3);
    parcels.mesh.setColorAt(b.i, tint);
  }
  const white = new THREE.Color("#fff");

  scene.add(parcels.mesh);

  // Camera: where it stands and what it looks at for each part of the story
  const shots = [[[-5.2, 5.6, 21], [0, 2.4, -0.4]], [[-3.4, 4.2, 17.5], [0, 2.3, -1.6]], [[-7.4, 5.4, 18.5], [-2.6, 1.5, 1]], [[4.4, 5.6, 22], [-1, 1.9, 1]], [[-3.6, 6.4, 23.5], [-2.2, 2, 0]]]
    .map(([a, b]) => [new THREE.Vector3(...a), new THREE.Vector3(...b)]);
  const eye = new THREE.Vector3(), look = new THREE.Vector3();
  let wide = true, reach = 1, size = [0, 0], shift = [0, 0, 0]; // sideways, down at the opening, down after it
  function resize() {
    const w = canvas.clientWidth, h = canvas.clientHeight; if (!w || !h) return;
    size = [w, h]; wide = w > 860 || w / h > 1.3; // the same rule as in style.css
    renderer.setPixelRatio(Math.min(devicePixelRatio, wide ? 1.75 : 1.5)); renderer.setSize(w, h, false);
    camera.aspect = w / h; reach = Math.max(1.25, 0.9 / camera.aspect);
    if (wide) { // the house takes the room to the right of the text; its half width is 0.465 of the height
      const left = story.querySelector(".say").getBoundingClientRect().right + 24;
      reach = clamp(0.93 * h / ((w - left) * 1.05), 1, 2);
      shift = [w / 2 - left - 0.465 * h / reach, -h * 0.05, -h * 0.01];
    } else shift = [0, -h * (h < 720 ? 0.33 : 0.27), -h * 0.13];
    wake();
  }

  // Scroll sets the target. A damped follow keeps wheel steps smooth and can turn round at any point.
  const chapters = [...story.querySelectorAll(".chapter")], captions = chapters.slice(1).map(c => c.querySelector(".say"));
  let goal = 0, s = 0, aimX = 0, aimY = 0, x = 0, y = 0, hover = null, visible = true, frame = 0, last = 0;
  function measure() {
    const mid = innerHeight * 0.5, centers = chapters.map(c => { const r = c.getBoundingClientRect(); return r.top + r.height / 2; });
    let k = centers.findIndex(c => c > mid); if (k === -1) k = centers.length;
    goal = k === 0 ? 0 : k === centers.length ? centers.length - 1 : k - 1 + (mid - centers[k - 1]) / (centers[k] - centers[k - 1]);
    if (calm.matches) goal = Math.round(goal);
    // Each step's words appear once they are clear of the tally they scroll up past
    const edge = innerHeight - tally.offsetHeight;
    captions.forEach(w => { w.style.opacity = clamp((edge - w.getBoundingClientRect().bottom) / 80); });
    wake();
  }
  function draw(now) {
    frame = 0; const dt = Math.min(0.05, (now - last) / 1000 || 0.016); last = now;
    const ease = calm.matches ? 1 : 1 - Math.exp(-dt * 9), soft = calm.matches ? 0 : 1 - Math.exp(-dt * 5);
    s += (goal - s) * ease; x += (aimX - x) * soft; y += (aimY - y) * soft;
    let lifting = false;
    if (clock < ARRIVED) clock += dt;
    const time = calm.matches ? 0 : now / 1000;
    for (const b of parcels.list) {
      const want = !hover ? 0 : b === hover ? 1 : calm.matches ? 0 : 0.55 * smooth(clamp(1 - b.at.distanceTo(hover.at) / 1.9)); // the neighbours rise a little too
      if (Math.abs(b.lift - want) > 0.005) { b.lift += (want - b.lift) * (calm.matches ? 1 : 1 - Math.exp(-dt * 14)); lifting = true; }
      if (b.speed || b.hop) { b.speed -= 22 * dt; b.hop += b.speed * dt; lifting = true; if (b.hop <= 0) { b.hop = 0; b.speed = b.speed < -2.5 ? -b.speed * 0.3 : 0; } }
      place(b, s, time);
    }
    ledger(); dusk(time);
    parcels.mesh.instanceMatrix.needsUpdate = true; parcels.mesh.instanceColor.needsUpdate = true;
    const k = Math.min(3, Math.floor(s)), t = smooth(clamp(s - k));
    eye.lerpVectors(shots[k][0], shots[k + 1][0], t); look.lerpVectors(shots[k][1], shots[k + 1][1], t);
    if (!wide) { eye.x *= 0.6; look.x *= 0.5; }
    const settle = 1 + 0.16 * (1 - clamp(clock / ARRIVED)) ** 3, open = 1 - smooth(clamp(s / 0.7));
    camera.setViewOffset(size[0], size[1], shift[0], shift[2] + (shift[1] - shift[2]) * open, size[0], size[1]); camera.updateProjectionMatrix();
    eye.sub(look).multiplyScalar(reach * settle).add(look); eye.x += x * 1.5; eye.y -= y * 0.6;
    camera.position.copy(eye); camera.lookAt(look);
    renderer.render(scene, camera);
    if (hover) pin();
    canvas.dataset.s = s.toFixed(2);
    const floating = !calm.matches && s > 2.1 && s < 3.95;
    if (visible && (clock < ARRIVED || floating || lifting || Math.abs(goal - s) > 0.0006 || Math.abs(aimX - x) + Math.abs(aimY - y) > 0.002)) wake();
  }
  // Evening turns to night as the week goes by: the page itself darkens and the lamps take over
  const cloth = document.querySelector(".cloth"), day = new THREE.Color("#97201b"), night = new THREE.Color("#380a10"), air = new THREE.Color(); let shown = "";
  function dusk(time) {
    const n = smooth(clamp((s - 2.1) / 1.8));
    air.copy(day).lerp(night, n); const css = `#${air.getHexString()}`; if (css !== shown) cloth.style.backgroundColor = shown = css;
    street.intensity = 90 * n; sun.intensity = 2.7 - 1.6 * n; sky.intensity = 1.7 - 0.85 * n; glow.intensity = 9 + 34 * n; glow.distance = 8 + 5 * n;
    bulbs.color.copy(lampOff).lerp(lampOn, 0.35 + 0.65 * n); pool.material.opacity = 0.55 + 0.45 * n; floor.material.opacity = 0.42 - 0.12 * n;
    far.forEach((m, i) => { m.material.opacity = (i ? 0.17 : 0.1) + 0.2 * n; });
    lanterns.forEach((g, i) => { g.rotation.z = Math.sin(time * 1.1 + i * 2) * 0.05; g.userData.glow.emissiveIntensity = 0.45 + 0.35 * n; });
    const away = 1 - smooth(clamp((s - 2.15) / 0.65)) + smooth(clamp((s - 3.1) / 0.6)), a = lap(time), [cx, cz, rx, rz] = RING;
    tempo.visible = away < 0.99;
    tempo.position.set(cx + Math.sin(a) * (rx + 0.5) + away * 17, 0, cz + Math.cos(a) * (rz + 1.7) + away * 2); // it drives just outside the ribbon
    tempo.rotation.y = Math.atan2(Math.sin(a) * (rz + 1.7), Math.cos(a) * (rx + 0.5));
  }

  // The running tally along the bottom edge: one tick per order, in the order the story reaches them
  const tally = document.getElementById("tally"), ticks = document.getElementById("ticks"), figure = document.getElementById("figure"), says = document.getElementById("says"), counts = document.getElementById("counts");
  ticks.innerHTML = "<i></i>".repeat(N); let wrote = "";
  function ledger() {
    const n = { d: 0, r: 0, t: 0 }; for (const b of parcels.list) { if (b.mark) n[b.mark]++; const i = ticks.children[b.order]; if (i.className !== b.mark) i.className = b.mark; }
    const each = A.meta * A.spend / N, less = (N - n.r) * each / A.spend, part = (from, to) => smooth(clamp((s - from) / (to - from)));
    const roas = s < 2.2 ? less : s < 3.2 ? (N - [...A.now].filter(k => k === "r").length) * each / A.spend * (1 - part(2.3, 2.8)) + A.estimate * part(2.3, 2.8) : A.estimate + (A.final - A.estimate) * part(3.4, 3.8);
    const label = s < 1.35 ? "ROAS, Meta's count" : s < 2.45 ? "ROAS without the returns" : s < 3.5 ? "ROAS at today's return rate" : "ROAS when all had settled";
    const text = [roas.toFixed(2) + "x", label, n.d || n.r || n.t ? [[n.d, "delivered"], [n.r, "came back"], [n.t, "in transit"]].filter(([k]) => k).map(k => k.join(" ")).join(", ") : `${N} orders`];
    if (text.join() !== wrote) { wrote = text.join(); [figure.textContent, says.textContent, counts.textContent] = text; }
    tally.classList.toggle("on", s > 0.4);
  }

  function wake() { if (!frame && visible) { frame = requestAnimationFrame(draw); } }

  // Point at a parcel to see the order behind it
  const ray = new THREE.Raycaster(), at = new THREE.Vector2(), words = { d: "delivered", r: "came back", t: "in transit" };
  function pick(e) {
    const r = canvas.getBoundingClientRect(); at.set((e.clientX - r.left) / r.width * 2 - 1, 1 - (e.clientY - r.top) / r.height * 2);
    ray.setFromCamera(at, camera); parcels.mesh.boundingSphere = null;
    const hit = ray.intersectObject(parcels.mesh)[0]; hover = hit ? parcels.list[hit.instanceId] : null;
    tip.hidden = !hover;
    if (hover) tip.textContent = `Order #${1001 + hover.i}: ${s < 0.5 ? "counted as a sale" : words[s > 3.5 ? hover.later : hover.now]}`;
    wake();
  }
  function pin() {
    parcels.mesh.getMatrixAt(hover.i, o.matrix); v.setFromMatrixPosition(o.matrix); v.y += 0.5; v.project(camera);
    tip.style.transform = `translate(${clamp((v.x + 1) / 2 * size[0], 90, size[0] - 90)}px, ${(1 - v.y) / 2 * size[1]}px) translate(-50%,-100%)`;
  }
  const mouse = matchMedia("(hover: hover) and (pointer: fine)");
  story.addEventListener("pointermove", e => { if (!mouse.matches) return; aimX = e.clientX / innerWidth * 2 - 1; aimY = e.clientY / innerHeight * 2 - 1; pick(e); }, { passive: true });
  story.addEventListener("pointerleave", () => { aimX = aimY = 0; hover = null; tip.hidden = true; wake(); });
  story.addEventListener("click", e => { // a tap makes the parcels around it jump
    if (e.target.closest("a")) return; pick(e);
    if (hover && !calm.matches) for (const b of parcels.list) { const near = 1 - b.at.distanceTo(hover.at) / 2.6; if (near > 0) b.speed = 2 + near * 5.5; }
  });

  new IntersectionObserver(([e]) => { visible = e.isIntersecting; if (visible) wake(); else if (frame) { cancelAnimationFrame(frame); frame = 0; } }).observe(canvas);
  new ResizeObserver(() => { resize(); measure(); }).observe(canvas);
  addEventListener("scroll", () => { if (hover) { hover = null; tip.hidden = true; } measure(); }, { passive: true });
  canvas.addEventListener("webglcontextlost", e => { e.preventDefault(); document.documentElement.classList.remove("has3d"); captions.forEach(w => { w.style.opacity = ""; }); });
  resize(); measure(); s = goal; if (goal > 0.3 || calm.matches) clock = ARRIVED;
  requestAnimationFrame(() => document.documentElement.classList.add("ready"));
}

document.documentElement.classList.add("has3d");
try { start(); } catch { document.documentElement.classList.remove("has3d"); } // no 3D: the flat parcels stay
