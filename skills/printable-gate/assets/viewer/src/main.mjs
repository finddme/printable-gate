// printable-gate viewer: body in grey, defects in red, one toggle per defect node.
import * as THREE from 'three';
import {OrbitControls} from 'three/examples/jsm/controls/OrbitControls.js';
import {GLTFLoader} from 'three/examples/jsm/loaders/GLTFLoader.js';
import {RoomEnvironment} from 'three/examples/jsm/environments/RoomEnvironment.js';
import {toCreasedNormals} from 'three/examples/jsm/utils/BufferGeometryUtils.js';

const data = JSON.parse(document.getElementById('printgate-data').textContent);
const flags = new URLSearchParams(location.search);
const LABELS = {open_edges: 'Open edges', nonmanifold_edges: 'Non-manifold edges', floating: 'Floating pieces',
  thin_walls: 'Thin walls (estimate)', necks: 'Narrow necks (estimate)', inverted: 'Inside-out shells'};
if (flags.get('clean')) document.body.classList.add('clean');

const renderer = new THREE.WebGLRenderer({antialias: true, preserveDrawingBuffer: true});
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
document.body.prepend(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color(flags.get('bg') ? '#' + flags.get('bg') : '#15171a');
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
const key = new THREE.DirectionalLight(0xffffff, 1.6);
key.position.set(2, 3, 2.5);
scene.add(key);
const camera = new THREE.PerspectiveCamera(32, 1, 0.001, 100);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

const bodyMaterial = new THREE.MeshStandardMaterial({color: 0xc9ccd1, roughness: 0.62, metalness: 0.05,
  side: THREE.DoubleSide});
const defectMaterial = new THREE.MeshBasicMaterial({color: 0xe5252a, side: THREE.DoubleSide,
  polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2});
const pivot = new THREE.Group();
scene.add(pivot);
const nodes = {};
let radius = 1;

function bytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out.buffer;
}

function resize() {
  const w = window.innerWidth, h = window.innerHeight;
  renderer.setSize(w, h, false);
  // keep the model in the part of the window the panel does not cover
  const box = document.getElementById('panel').getBoundingClientRect();
  const wide = w > 560;
  const left = box.width && wide ? Math.min(box.right, w * 0.6) : 0;
  const low = box.width && !wide ? Math.min(h - box.top, h * 0.6) : 0;
  camera.setViewOffset(w - left, h - low, -left, 0, w, h);
  camera.aspect = (w - left) / (h - low);
  const fit = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2)) / Math.min(1, camera.aspect);
  const dir = camera.position.clone().sub(controls.target).normalize();
  camera.position.copy(controls.target).addScaledVector(dir, fit * 1.08);
  camera.updateProjectionMatrix();
}

function panel() {
  const el = (id) => document.getElementById(id);
  el('name').textContent = data.name;
  el('verdict').textContent = data.verdict.status;
  el('verdict').className = data.verdict.status;
  el('skipped').textContent = data.verdict.notChecked.length ? 'Not checked: ' + data.verdict.notChecked.join(', ') : '';
  el('size').textContent = data.sizeMm.map((v) => +v.toFixed(1)).join(' × ') + ' mm';
  for (const [id, c] of Object.entries(data.checks)) {
    const row = el('checks').insertRow();
    const s = row.insertCell();
    s.className = 's ' + c.status;
    s.textContent = c.status.replace('_', ' ');
    row.insertCell().textContent = c.title;
    const n = row.insertCell();
    n.className = 'n';
    n.textContent = c.count || '';
  }
  for (const text of data.assumptions) el('assumptions').appendChild(document.createElement('li')).textContent = text;
  const defects = data.nodes.filter((n) => n !== 'body');
  if (!defects.length) el('toggles').textContent = 'Nothing marked.';
  for (const name of defects) {
    const label = el('toggles').appendChild(document.createElement('label'));
    const box = label.appendChild(document.createElement('input'));
    box.type = 'checkbox';
    box.checked = !!nodes[name]?.visible;
    box.addEventListener('change', () => { if (nodes[name]) nodes[name].visible = box.checked; });
    label.appendChild(document.createElement('span')).className = 'dot';
    label.appendChild(document.createTextNode(LABELS[name] || name));
  }
}

const api = window.printgate = {ready: false,
  setAngle(deg) { pivot.rotation.y = THREE.MathUtils.degToRad(deg); render(); },
  show(name, on) { if (nodes[name]) nodes[name].visible = !!on; render(); }};

function render() {
  controls.update();
  renderer.render(scene, camera);
}

new GLTFLoader().parse(bytes(data.glbBase64), '', (gltf) => {
  gltf.scene.traverse((o) => {
    if (!o.isMesh) return;
    const name = data.nodes.find((n) => o.name === n || o.parent?.name === n) || o.name;
    nodes[name] = o;
    if (name === 'body') {
      o.geometry.deleteAttribute('normal');
      o.geometry = toCreasedNormals(o.geometry, THREE.MathUtils.degToRad(40));   // keep hard edges hard
      o.material = bodyMaterial;
    } else {
      o.material = defectMaterial;
      o.renderOrder = 1;
      o.visible = flags.get('hide') !== 'defects';
    }
  });
  const box = new THREE.Box3().setFromObject(gltf.scene);
  const center = box.getCenter(new THREE.Vector3());
  gltf.scene.position.sub(center);
  pivot.add(gltf.scene);
  radius = box.getSize(new THREE.Vector3()).length() / 2;
  camera.near = radius / 100;
  camera.far = radius * 100;
  camera.position.set(0.9, 0.55, 1.5);
  panel();
  resize();
  api.ready = true;
  const t0 = performance.now();
  renderer.setAnimationLoop((t) => {
    if (flags.get('spin')) pivot.rotation.y = ((t - t0) / 1000) * 0.6;
    render();
  });
}, (err) => { document.body.textContent = 'Could not read the model: ' + err; });
window.addEventListener('resize', resize);
