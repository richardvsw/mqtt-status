// The kinds of hardware that contacted the bot in the last hour, one 3D model at a
// time, switching from one to the next. Shows nothing while nobody has.
import {stage, css, still} from './scene3d.js?v=2';

const API = 'https://meshbot.rivi.my.id/api/public/recent-hardware?minutes=60';
const EVERY = 5200;     // ms each device stays on screen
const SWAP = 560;       // ms the swap takes
const panel = document.querySelector('.panel');
if (panel) boot().catch(e => console.warn('3D hardware view unavailable:', e));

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

async function boot() {
  let list = [], idx = 0, view = null, cur = null, incoming = null, swapAt = 0, lastSwitch = 0;
  const mock = new URLSearchParams(location.search).has('hwtest');
  const sample = ['HELTEC_V3', 'LILYGO_TBEAM_S3_CORE', 'TLORA_V2_1_1P6', 'TRACKER_T1000_E', 'T_ECHO', 'PORTDUINO',
    'NRF52_PROMICRO_DIY', 'RAK4631', ''].map((board, i) => ({name: 'Contoh ' + (i + 1), board, count: i + 2, ago_min: i * 6}));

  const same = (a, b) => a && b && a.name === b.name && a.board === b.board;

  async function load() {
    let data;
    if (mock) data = {devices: sample};
    else data = await fetch(API, {cache: 'no-store'}).then(r => r.ok ? r.json() : null).catch(() => null);
    if (!data) return;                      // keep showing what we have when the server cannot be reached
    const next = (data.devices || []).filter(d => d && d.name);
    const keep = list[idx];
    list = next;
    idx = Math.max(0, list.findIndex(d => same(d, keep)));
    if (!list.length) { if (view) view.box.style.display = 'none'; return; }
    if (!view) await create();
    view.box.style.display = '';
    if (!cur || !same(list[idx], cur.userData.dev)) swapTo(idx, performance.now());
    else caption();
  }

  async function create() {
    // sit below the bot's own 3D view: wait (briefly) until that one is on the page
    for (let i = 0; i < 40 && !document.querySelector('.view3d'); i++) await new Promise(r => setTimeout(r, 100));
    view = await stage({before: panel, height: 'min(86vw,360px)', hint: '', elevation: .5});
    const {THREE} = view;
    view.turn = .00018;
    view.frameAll({w: 1.55, h: 1.05, look: .2});
    view.onPick = () => { if (list.length > 1 && !incoming) swapTo((idx + 1) % list.length, performance.now()); };
    view.onFrame = t => {
      if (incoming) {
        const k = Math.min(1, (t - swapAt) / SWAP), e = 1 - Math.pow(1 - k, 3);
        incoming.scale.setScalar(.001 + e);
        if (cur) cur.scale.setScalar(Math.max(.001, 1 - e));
        if (k >= 1) {
          if (cur) { view.spin.remove(cur); cur.traverse(o => { o.geometry?.dispose(); }); }
          cur = incoming; incoming = null; lastSwitch = t;
        }
      } else if (!still && list.length > 1 && lastSwitch && t - lastSwitch > EVERY) {
        swapTo((idx + 1) % list.length, t);
      }
      if (cur && !incoming) cur.position.y = Math.sin(t * .0016) * .05;
    };
  }

  function swapTo(i, t) {
    if (!view || incoming) return;
    idx = i;
    const dev = list[i];
    const model = build(view.THREE, kindOf(dev.board));
    model.userData = {pick: 'device', dev};
    if (!cur) model.scale.setScalar(1); else model.scale.setScalar(.001);
    view.spin.add(model);
    if (cur) { incoming = model; swapAt = t; } else { cur = model; lastSwitch = t; }
    caption();
  }

  function caption() {
    const dev = list[idx];
    if (!dev) return;
    const when = dev.ago_min < 1 ? 'baru saja' : `${dev.ago_min} mnt lalu`;
    const title = document.createElement('b');
    title.textContent = pretty(dev.board);
    const sub = document.createElement('div');
    sub.style.cssText = 'color:var(--muted);font-size:.76rem;margin-top:.1rem';
    sub.textContent = `${clip(dev.name, 28)} · ${when} · ${dev.count}× perintah`;
    view.head.replaceChildren(title, sub);
    view.note.textContent = `${idx + 1}/${list.length} perangkat dalam 1 jam terakhir · ketuk untuk berikutnya`;
  }

  await load();
  setInterval(() => load().catch(() => {}), 60000);
}
