// 3D view of the brokers, added above the list. It reads what the page already
// shows (confirmed status, latency, uptime) plus the same live check, so it
// never says more than the list does. Without WebGL the page stays as it was.
import {radar, sparks, comet} from './fx3d.js';

const LIVE_URL = 'https://meshbot.rivi.my.id/api/public/broker-status';
const ALIAS = 'mqtt.meshnode.id';   // the shared address in front of the others

let routed = null;   // broker the shared address leads to right now, or null if unknown
const rows = [...document.querySelectorAll('[data-live-host]')].map(el => {
  const row = el.closest('.row');
  return {
    host: el.dataset.liveHost,
    status: el.dataset.confirmed,   // up | down | autherr
    ping: row.querySelector('.ping-ci')?.textContent || '',
    uptime: (row.querySelector('.bars-caption')?.textContent.match(/([\d.]+)\s*% uptime/) || [])[1],
    row, live: null,
  };
});

if (rows.length) start().catch(e => console.warn('3D view unavailable:', e));

async function start() {
  const THREE = await import('https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.min.js');
  const renderer = new THREE.WebGLRenderer({antialias: true, alpha: true});
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));

  const box = document.createElement('div');
  box.className = 'view3d';
  box.style.cssText = 'position:relative;left:50%;transform:translateX(-50%);width:min(100vw,920px);margin:0 0 .4rem';
  const stage = document.createElement('div');
  stage.style.cssText = 'height:min(100vw,440px)';
  stage.style.maskImage = stage.style.webkitMaskImage = 'radial-gradient(ellipse 74% 68% at 50% 50%,#000 64%,transparent 100%)';
  const note = document.createElement('div');
  note.style.cssText = 'padding:.45rem .8rem .65rem;font-size:.76rem;color:var(--muted);text-align:center';
  note.textContent = 'Geser untuk memutar · ketuk server untuk detail';
  stage.append(renderer.domElement);
  const route = document.createElement('div');
  route.style.cssText = 'padding:.6rem .8rem 0;font-size:.82rem;color:var(--text);text-align:center';
  box.append(route, stage, note);
  renderer.domElement.style.cssText = 'display:block;touch-action:pan-y;cursor:pointer';
  document.querySelector('.panel').before(box);

  const scene = new THREE.Scene(), spin = new THREE.Group();
  const camera = new THREE.PerspectiveCamera(40, 1, .1, 100);
  scene.add(spin, new THREE.HemisphereLight(0xffffff, 0x445066, 2.2));
  const sun = new THREE.DirectionalLight(0xffffff, 1.4);
  sun.position.set(4, 8, 6);
  scene.add(sun);

  const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const tone = r => {
    const confirmed = r.status === 'up', live = r.live ? r.live.status === 'up' : confirmed;
    if (confirmed !== live) return css('--warn') || '#f76707';
    return confirmed ? css('--ok') || '#2fb344' : css('--crit') || '#d63939';
  };

  function server(r, scale) {
    const g = new THREE.Group();
    const body = new THREE.MeshStandardMaterial({color: 0x7d8799, roughness: .55, metalness: .35});
    const led = new THREE.MeshBasicMaterial();
    for (let i = 0; i < 3; i++) {
      const unit = new THREE.Mesh(new THREE.BoxGeometry(1.1, .3, .8), body);
      unit.position.y = i * .36;
      const light = new THREE.Mesh(new THREE.BoxGeometry(.5, .07, .02), led);
      light.position.set(-.18, i * .36, .41);
      g.add(unit, light);
    }
    const halo = new THREE.Mesh(new THREE.RingGeometry(.85, 1, 40), new THREE.MeshBasicMaterial({side: THREE.DoubleSide, transparent: true, opacity: .7}));
    halo.rotation.x = -Math.PI / 2;
    halo.position.y = -.18;
    g.add(halo);
    g.scale.setScalar(scale);
    g.userData = {r, led, halo};
    return g;
  }

  function label() {
    const c = document.createElement('canvas');
    c.width = 256; c.height = 96;
    const tex = new THREE.CanvasTexture(c);
    tex.colorSpace = THREE.SRGBColorSpace;
    const s = new THREE.Sprite(new THREE.SpriteMaterial({map: tex, depthTest: false}));
    s.scale.set(2.2, .825, 1);
    s.userData.paint = r => {
      const g = c.getContext('2d');
      g.clearRect(0, 0, 256, 96);
      g.textAlign = 'center';
      g.fillStyle = css('--text') || '#888';
      g.font = '700 38px system-ui';
      g.fillText(r.host.split('.')[0], 128, 40);
      g.fillStyle = r.status === 'up' ? css('--muted') || '#888' : tone(r);
      const since = r.row.querySelector('.status')?.textContent.split('·')[1]?.trim();
      const line = r.status === 'up' ? r.ping || 'aktif' : r.status === 'autherr' ? 'auth ditolak' : /belum dikonfirmasi|live check/i.test(since || '') ? 'belum pasti' : since ? `down ${since}` : 'down';
      // shrink long status text to fit the label instead of letting it clip at the edges
      let px = 30;
      g.font = px + 'px system-ui';
      while (px > 18 && g.measureText(line).width > 240) g.font = (px -= 2) + 'px system-ui';
      let out = line;
      while (out.length > 4 && g.measureText(out).width > 240) out = out.slice(0, -2).trimEnd() + '…';
      g.fillText(out, 128, 78);
      tex.needsUpdate = true;
    };
    return s;
  }

  const hub = rows.find(r => r.host === ALIAS) || rows[0];
  const ring = rows.filter(r => r !== hub).sort((a, b) => a.host.localeCompare(b.host, 'en', {numeric: true}));
  const servers = [], links = [];
  const floor = radar(THREE, spin, 6.6, css('--accent') || '#066fd1');
  const born = performance.now();
  // the shared address sends out shockwaves
  const waves = [0, 1, 2].map(() => {
    const m = new THREE.Mesh(new THREE.RingGeometry(.96, 1, 64),
      new THREE.MeshBasicMaterial({color: css('--accent') || '#066fd1', transparent: true, side: THREE.DoubleSide, depthWrite: false}));
    m.rotation.x = -Math.PI / 2;
    m.position.y = -.12;
    m.raycast = () => {};
    spin.add(m);
    return m;
  });
  const place = (r, at, scale) => {
    const s = server(r, scale), l = label();
    s.position.copy(at);
    l.position.copy(at).add(new THREE.Vector3(0, r === hub ? -.75 : 1.85 * scale, r === hub ? 1.2 : 0));
    spin.add(s, l);
    if (r === hub) {                       // the community badge floats above the shared address
      const tex = new THREE.TextureLoader().load('assets/meshnode-logo.png');
      tex.colorSpace = THREE.SRGBColorSpace;
      const badge = new THREE.Sprite(new THREE.SpriteMaterial({map: tex, transparent: true, depthTest: false}));
      badge.scale.set(1.25, 1.25, 1);
      badge.position.copy(at).add(new THREE.Vector3(0, 2.35, 0));
      badge.raycast = () => {};
      badge.renderOrder = 5;
      spin.add(badge);
    }
    // healthy servers breathe out green specks, broken ones throw red ones
    const fx = sparks(THREE, spin, {count: r.status === 'up' ? 14 : 34, spread: [.55 * scale, .45 * scale],
      height: r.status === 'up' ? 2.2 : 1.7, speed: r.status === 'up' ? 1 : 2.6, size: r.status === 'up' ? .2 : .24});
    fx.points.position.set(at.x, .5, at.z);
    servers.push({r, s, l, fx, home: at.clone(), order: servers.length});
  };
  place(hub, new THREE.Vector3(0, 0, 0), 1.15);
  ring.forEach((r, i) => {
    const a = (i + .5) / ring.length * Math.PI * 2;
    const at = new THREE.Vector3(Math.sin(a) * 5.4, 0, Math.cos(a) * 4.6);
    place(r, at, .9);
    const from = new THREE.Vector3(0, .2, 0), to = at.clone().setY(.2);
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([from, to]), new THREE.LineBasicMaterial({transparent: true, opacity: .45}));
    const packet = new THREE.Mesh(new THREE.BoxGeometry(.22, .14, .16), new THREE.MeshBasicMaterial());
    // a solid bar over the route in use (plain lines cannot be thick)
    const tube = new THREE.Mesh(new THREE.CylinderGeometry(.06, .06, from.distanceTo(to), 8), new THREE.MeshBasicMaterial());
    tube.position.lerpVectors(from, to, .5);
    tube.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), to.clone().sub(from).normalize());
    tube.visible = false;
    spin.add(line, tube);
    const comets = [comet(THREE, spin), comet(THREE, spin), comet(THREE, spin, .3)];
    links.push({r, from, to, line, packet, tube, comets, phase: i / ring.length});
  });

  function paint() {
    for (const {r, s, l, fx} of servers) {
      fx.points.material.color.set(tone(r));
      s.userData.led.color.set(tone(r));
      s.userData.halo.material.color.set(tone(r));
      l.userData.paint(r);
    }
    for (const k of links) {
      const used = k.r.host === routed;
      const color = used ? css('--accent') || '#066fd1' : tone(k.r);
      k.line.material.color.set(color);
      k.line.material.opacity = used ? 1 : routed ? .2 : .45;
      k.comets.forEach(c => c.colour(color));
      k.tube.visible = used;
      k.tube.material.color.set(color);
    }
    route.textContent = routed
      ? `mqtt.meshnode.id sekarang ke ${routed.split('.')[0]}`
      : 'mqtt.meshnode.id: tujuan saat ini tidak diketahui';
  }

  let angle = 0, drag = null, moved = 0, picked = null;
  function frame(t) {
    spin.rotation.y = angle;
    for (const {r, s} of servers) {
      const bad = r.status !== 'up' && !still;
      s.userData.halo.scale.setScalar(bad ? 1 + .22 * (1 + Math.sin(t * .005)) / 2 : 1);
      s.userData.halo.material.opacity = bad ? .45 + .4 * (1 + Math.sin(t * .005)) / 2 : .7;
    }
    floor.tick(t);
    for (const k of links) {
      const up = k.r.live ? k.r.live.status === 'up' : k.r.status === 'up';
      const used = k.r.host === routed;
      // quicker answers travel faster
      const ms = k.r.live?.latency_ms ?? parseInt(k.r.ping, 10);
      const speed = .0002 + .0006 / (1 + (ms || 500) / 100);
      const p = (t * speed + k.phase) % 1;
      // out from the shared address and back; a third one while it is the route
      k.comets[0].set(k.from, k.to, p, .9, up && !still);
      k.comets[1].set(k.to, k.from, (p + .5) % 1, .45, up && !still);
      k.comets[2].set(k.from, k.to, (p + .25) % 1, .9, up && !still && used);
    }
    for (const {s, fx, home, order, r} of servers) {
      // drop into place, then hover
      const k = still ? 1 : Math.min(1, Math.max(0, (t - born - order * 110) / 700));
      const bob = r.status === 'up' && !still ? Math.sin(t * .0017 + order) * .09 : 0;
      s.position.y = home.y + bob + (1 - k) ** 3 * 5;
      fx.points.visible = !still && k === 1;
      fx.tick(t);
    }
    waves.forEach((m, i) => {
      const p = (t * .00028 + i / 3) % 1;
      m.scale.setScalar(1 + p * 5.6);
      m.material.opacity = still ? 0 : .45 * (1 - p);
    });
    renderer.render(scene, camera);
  }

  function size() {
    const w = stage.clientWidth, h = stage.clientHeight;
    renderer.setSize(w, h);
    camera.aspect = w / h;
    // pull back on narrow screens so the whole ring stays in view
    const d = Math.max(15, 20 / Math.max(.7, camera.aspect));
    camera.position.set(0, d * .7, d * .74);
    camera.lookAt(0, -.6, 0);
    camera.updateProjectionMatrix();
    frame(performance.now());
  }

  const ray = new THREE.Raycaster();
  const canvas = renderer.domElement;
  canvas.addEventListener('pointerdown', e => { drag = e.clientX; moved = 0; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener('pointermove', e => {
    if (drag == null) return;
    angle += (e.clientX - drag) * .01;
    moved += Math.abs(e.clientX - drag);
    drag = e.clientX;
  });
  canvas.addEventListener('pointercancel', () => { drag = null; });
  canvas.addEventListener('pointerup', e => {
    drag = null;
    if (moved > 6) return;
    const b = canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2((e.clientX - b.left) / b.width * 2 - 1, -(e.clientY - b.top) / b.height * 2 + 1), camera);
    const hit = ray.intersectObjects(servers.map(x => x.s), true)[0];
    let o = hit?.object;
    while (o && !o.userData.r) o = o.parent;
    picked = o?.userData.r || null;
    describe();
  });
  function describe() {
    if (!picked) { note.textContent = 'Geser untuk memutar · ketuk server untuk detail'; return; }
    const live = picked.live;
    note.textContent = [picked.host,
      picked.status === 'up' ? 'aktif' : picked.status === 'autherr' ? 'autentikasi ditolak' : 'down',
      picked.ping && `GitHub ${picked.ping}`,
      live?.latency_ms != null && `Cikarang ${live.latency_ms}ms`,
      picked.uptime && `uptime 30 hari ${picked.uptime}%`].filter(Boolean).join(' · ');
  }

  async function poll() {
    try {
      const data = await (await fetch(LIVE_URL, {cache: 'no-store'})).json();
      const fresh = data.checked_at && Date.now() / 1000 - data.checked_at < 900;
      rows.forEach(r => { r.live = fresh ? data.brokers?.[r.host] || null : null; });
      routed = fresh ? data.alias?.backend || null : null;
    } catch { rows.forEach(r => { r.live = null; }); routed = null; }
    paint();
    describe();
  }

  paint();
  new ResizeObserver(size).observe(box);
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', paint);
  new MutationObserver(paint).observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'class']});

  // only animate while the view is on screen
  let seen = true, last = 0;
  new IntersectionObserver(([x]) => { seen = x.isIntersecting; }).observe(box);
  renderer.setAnimationLoop(t => {
    if (!seen) return;
    if (drag == null && !still) angle += Math.min(50, t - last) * .00014;
    last = t;
    frame(t);
  });
  poll();
  setInterval(poll, 20000);
}
