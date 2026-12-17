// Board types that contacted the bot in the last hour, drawn as small 3D models in the
// four corners of the bot's own scene: they appear and disappear at random, one after
// another, turning slowly while they stay. Shows nothing while no board type is known.
import {css, still} from './scene3d.js?v=2';

const API = 'https://meshbot.rivi.my.id/api/public/recent-hardware?minutes=60';
const POP = 650;                          // ms to grow in or shrink out
const SLOTS = [[-.66, .6], [.66, .6], [-.66, -.74], [.66, -.74]];   // screen corners (x, y from -1 to 1)
const start = () => (window.BOT_VIEW ? Promise.resolve(window.BOT_VIEW)
  : new Promise(res => document.addEventListener('bot3d-ready', e => res(e.detail), {once: true})));
if (document.querySelector('.panel')) boot().catch(e => console.warn('3D hardware view unavailable:', e));

const kindOf = board => {
  const b = (board || '').toUpperCase();
  if (/HELTEC|WIRELESS|VISION|CAPSULE/.test(b)) return 'heltec';
  if (/TBEAM|T_BEAM/.test(b)) return 'tbeam';
  if (/TLORA|T3_S3|TDECK|T_DECK/.test(b)) return 'tlora';
  if (/T1000|TRACKER|CARD/.test(b)) return 'tag';
  if (/ECHO/.test(b)) return 'echo';
  if (/PORTDUINO|NATIVE|LINUX|RASPBERRY/.test(b)) return 'linux';
  if (/RAK|WISBLOCK|NRF52|PROMICRO|XIAO|WIO|SEEED|STATION|DIY/.test(b)) return 'promicro';
  return 'generic';
};
const pretty = board => board ? board.replace(/^(LILYGO_|SEEED_)/, '').replace(/_/g, ' ') : 'Perangkat tak dikenal';
const clip = (s, n) => s.length > n ? s.slice(0, n - 1) + '…' : s;

function build(THREE, kind) {
  const std = (color, rough = .55, metal = .2) => new THREE.MeshStandardMaterial({color, roughness: rough, metalness: metal});
  const mat = {
    pcb: std(0x16313a), green: std(0x1f6f4a), black: std(0x15191d, .5, .3), silver: std(0xc9ced6, .3, .9),
    gold: std(0xd4a64a, .35, .8), white: std(0xf1f1ec, .6, .05), orange: std(0xf76707, .5, .1),
    screen: new THREE.MeshBasicMaterial({color: 0x86d5ff}), paper: new THREE.MeshBasicMaterial({color: 0xdcdcd4}),
    blue: std(0x1d4f91),
  };
  const g = new THREE.Group();
  const box = (w, h, d, m, x, y, z) => {
    const o = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m);
    o.position.set(x, y, z);
    g.add(o);
    return o;
  };
  const antenna = (x, z, tilt = .35) => {
    const base = new THREE.Mesh(new THREE.CylinderGeometry(.05, .05, .22, 12), mat.silver);
    base.position.set(x, .15, z);
    const whip = new THREE.Mesh(new THREE.CylinderGeometry(.032, .04, 1.05, 10), mat.black);
    whip.position.set(x - Math.sin(tilt) * .52, .26 + Math.cos(tilt) * .52, z);
    whip.rotation.z = tilt;
    g.add(base, whip);
  };
  const usb = (x, z) => box(.2, .1, .26, mat.silver, x, .08, z);

  if (kind === 'heltec') {
    box(2.1, .07, 1, mat.black, 0, 0, 0);
    box(.8, .03, .42, mat.screen, -.1, .05, 0);
    box(.34, .06, .34, mat.silver, .75, .06, .1);
    usb(-1.0, -.3); antenna(1.0, -.3);
  } else if (kind === 'tbeam') {
    box(2.3, .07, 1.05, mat.green, 0, 0, 0);
    box(2.0, .34, .5, mat.black, 0, -.22, .1);
    box(.55, .08, .55, mat.gold, -.7, .075, -.12);
    box(.3, .06, .3, mat.silver, .55, .06, -.2);
    usb(-1.05, .35); antenna(1.05, -.3);
  } else if (kind === 'tlora') {
    box(1.75, .07, .85, mat.pcb, 0, 0, 0);
    box(.5, .03, .26, mat.screen, -.3, .05, .1);
    box(.4, .06, .4, mat.silver, .5, .06, -.1);
    usb(-.82, 0); antenna(.84, -.25);
  } else if (kind === 'tag') {
    box(1.15, .17, .78, mat.orange, 0, 0, 0);
    box(.78, .02, .5, mat.black, 0, .1, 0);
    const ring = new THREE.Mesh(new THREE.TorusGeometry(.17, .045, 8, 24), mat.silver);
    ring.position.set(.68, 0, 0);
    ring.rotation.y = Math.PI / 2;
    g.add(ring);
  } else if (kind === 'echo') {
    box(1.0, .24, 1.35, mat.white, 0, 0, 0);
    box(.8, .02, .8, mat.paper, 0, .13, -.15);
    box(.82, .015, .82, mat.black, 0, .125, -.15);
    box(.16, .04, .16, mat.black, 0, .13, .5);
    antenna(.4, -.62, .15);
  } else if (kind === 'linux') {
    box(2.0, .07, 1.3, mat.green, 0, 0, 0);
    box(.5, .08, .5, mat.black, -.3, .075, 0);
    box(.5, .32, .42, mat.silver, .75, .18, -.3);
    box(.5, .32, .42, mat.silver, .75, .18, .3);
    for (const [x, z] of [[-.8, -.5], [-.8, .5], [.4, -.5], [.4, .5]]) box(.07, .3, .07, mat.gold, x, .19, z);
    box(1.3, .05, .8, mat.blue, -.2, .36, 0);
    antenna(-.85, -.2);
  } else if (kind === 'promicro') {
    box(1.9, .06, .7, mat.pcb, 0, 0, 0);
    usb(-.88, 0);
    box(.38, .07, .38, mat.black, -.35, .065, 0);
    box(.72, .12, .62, mat.silver, .5, .09, 0);
    antenna(.95, -.05, .3);
  } else {
    box(1.9, .07, .95, mat.pcb, 0, 0, 0);
    box(.5, .07, .5, mat.black, -.2, .07, 0);
    usb(-.9, 0); antenna(.88, -.2);
  }
  g.rotation.x = .22;
  return g;
}

function nameSprite(THREE, text) {
  const c = document.createElement('canvas');
  c.width = 384; c.height = 80;
  const g = c.getContext('2d');
  g.textAlign = 'center';
  g.lineJoin = 'round';
  g.lineWidth = 8;
  g.font = '700 34px system-ui';
  g.strokeStyle = css('--surf', '#fff');
  g.strokeText(text, 192, 50);
  g.fillStyle = css('--text', '#222');
  g.fillText(text, 192, 50);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.SpriteMaterial({map: tex, depthTest: false, transparent: true});
  const sprite = new THREE.Sprite(mat);
  sprite.scale.set(2.5, 2.5 * 80 / 384, 1);
  sprite.renderOrder = 10;
  return sprite;
}

async function boot() {
  const view = await start();
  const {THREE, camera, scene} = view;
  const sample = ['HELTEC_V3', 'LILYGO_TBEAM_S3_CORE', 'TLORA_V2_1_1P6', 'TRACKER_T1000_E', 'T_ECHO', 'PORTDUINO',
    'NRF52_PROMICRO_DIY', 'RAK4631'];
  const mock = new URLSearchParams(location.search).has('hwtest');
  let boards = [], recent = [], nextSpawn = 0;
  const slots = SLOTS.map(([x, y]) => ({x, y, item: null}));
  const dir = new THREE.Vector3(), target = new THREE.Vector3();

  async function load() {
    if (mock) { boards = sample; return; }
    const data = await fetch(API, {cache: 'no-store'}).then(r => r.ok ? r.json() : null).catch(() => null);
    if (data) boards = (data.boards || []).map(b => b.board).filter(Boolean);   // keeps the last list if the server is unreachable
  }

  function spawn(slot, t) {
    // a board type that is not on screen and was not the last one shown, when there is a choice
    const onScreen = slots.map(s => s.item?.board);
    let pool = boards.filter(b => !onScreen.includes(b));
    if (pool.length > 1) pool = pool.filter(b => b !== recent[0]);
    if (!pool.length) return false;
    const board = pool[Math.floor(Math.random() * pool.length)];
    recent = [board];
    const holder = new THREE.Group(), model = build(THREE, kindOf(board));
    const label = nameSprite(THREE, clip(pretty(board).replace(/ (DIY|CORE)$/, ''), 16));
    label.position.set(0, -1.05, 0);
    holder.add(model, label);
    holder.scale.setScalar(.001);
    scene.add(holder);
    slot.item = {board, holder, model, label, born: t, life: 3600 + Math.random() * 2600,
                 turn: (.00035 + Math.random() * .0003) * (Math.random() < .5 ? -1 : 1), phase: Math.random() * 6};
    return true;
  }

  function drop(slot) {
    const it = slot.item;
    scene.remove(it.holder);
    it.holder.traverse(o => { o.geometry?.dispose(); o.material?.map?.dispose(); });
    slot.item = null;
  }

  const previous = view.onFrame;
  view.onFrame = t => {
    previous?.(t);
    if (!boards.length) { for (const s of slots) if (s.item) drop(s); return; }
    // visible height / width at the distance of the scene's centre
    const dist = camera.position.distanceTo(target.set(0, view.centerY ?? 0, 0));
    const tall = 2 * dist * Math.tan(camera.fov * Math.PI / 360), wide = tall * camera.aspect;
    const unit = Math.min(tall, wide) * .125;

    if (still) {                                 // reduced motion: the first four, standing still
      slots.forEach((s, i) => { if (!s.item && boards[i]) spawn(s, t - POP); });
    } else if (t > nextSpawn) {
      const free = slots.filter(s => !s.item);
      if (free.length && spawn(free[Math.floor(Math.random() * free.length)], t)) nextSpawn = t + 700 + Math.random() * 1300;
      else nextSpawn = t + 500;
    }
    for (const s of slots) {
      const it = s.item;
      if (!it) continue;
      const age = t - it.born, left = it.life - age;
      if (!still && left < -POP) { drop(s); continue; }
      const grow = Math.min(1, age / POP), shrink = still ? 1 : Math.min(1, Math.max(0, (left + POP) / POP));
      const k = Math.min(grow, shrink), e = 1 - Math.pow(1 - k, 3);
      it.holder.scale.setScalar(Math.max(.001, e) * unit);
      it.label.material.opacity = e;
      if (!still) it.model.rotation.y += it.turn * 16;
      it.model.rotation.z = still ? 0 : Math.sin(t * .0012 + it.phase) * .07;
      // the screen corner, as a point on the camera's ray at the scene's distance
      dir.set(s.x, s.y, .5).unproject(camera).sub(camera.position).normalize();
      it.holder.position.copy(camera.position).addScaledVector(dir, dist);
    }
  };

  await load();
  setInterval(() => load().catch(() => {}), 60000);
}
