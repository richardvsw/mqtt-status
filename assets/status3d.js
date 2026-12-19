// 3D view of the brokers, added above the list. It reads what the page already
// shows (confirmed status, latency, uptime) plus the same live check, so it
// never says more than the list does. Without WebGL the page stays as it was.
import {radar, sparks, comet} from './fx3d.js';

const LIVE_URL = 'https://meshbot.rivi.my.id/api/public/broker-status';
const ALIAS = 'mqtt.meshnode.my.id';   // the shared address in front of the others

const CORE_C = 0x8b6cff, REPL_C = 0x38bdf8;   // core = tall violet rack (4 units), replicant = short cyan rack (2 units)
const CORE_CSS = '#8b6cff', REPL_CSS = '#38bdf8';
const backOut = x => { const c = 1.70158; return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2; };
const bounce = x => { const n = 7.5625, d = 2.75; if (x < 1 / d) return n * x * x; if (x < 2 / d) return n * (x -= 1.5 / d) * x + .75; if (x < 2.5 / d) return n * (x -= 2.25 / d) * x + .9375; return n * (x -= 2.625 / d) * x + .984375; };

let routed = null;   // broker the shared address leads to right now, or null if unknown
const HINT = 'Geser untuk memutar · ketuk server untuk detail · inti (core) di tengah, replikan di luar';
const rows = [...document.querySelectorAll('[data-live-host]')].filter(el => el.dataset.role !== 'legacy').map(el => {
  const row = el.closest('.row');
  return {
    host: el.dataset.liveHost,
    role: el.dataset.role || '',       // core | replicant | '' (shared address)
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
  note.textContent = HINT;
  stage.append(renderer.domElement);
  const route = document.createElement('div');
  route.style.cssText = 'padding:.6rem .8rem 0;font-size:.82rem;color:var(--text);text-align:center';
  const legend = document.createElement('div');
  legend.style.cssText = 'display:flex;gap:1.2rem;justify-content:center;flex-wrap:wrap;padding:.35rem .8rem 0;font-size:.78rem;color:var(--muted)';
  const glyph = (pts, c) => `<svg width="14" height="14" viewBox="-7 -7 14 14" style="vertical-align:-2px;margin-right:.3rem"><polygon points="${pts}" fill="${c}"/></svg>`;
  legend.innerHTML = `<span>${glyph('-5,-6.5 5,-6.5 5,6.5 -5,6.5', CORE_CSS)}Core: inti cluster (rak tinggi, ungu)</span>` +
    `<span>${glyph('-5,-3 5,-3 5,3 -5,3', REPL_CSS)}Replikan: melayani koneksi (rak pendek, biru)</span>`;
  box.append(route, legend, stage, note);
  renderer.domElement.style.cssText = 'display:block;touch-action:pan-y;cursor:pointer';
  (document.querySelector('.cluster-head') || document.querySelector('.panel')).before(box);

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

  const logoTex = new THREE.TextureLoader().load('assets/meshnode-logo.png');
  logoTex.colorSpace = THREE.SRGBColorSpace;
  const white = new THREE.Color(0xffffff);
  const SOFT = (() => {
    const c = document.createElement('canvas'); c.width = c.height = 64;
    const g = c.getContext('2d'), f = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    f.addColorStop(0, '#fff'); f.addColorStop(.4, 'rgba(255,255,255,.85)'); f.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = f; g.fillRect(0, 0, 64, 64);
    return new THREE.CanvasTexture(c);
  })();

  // A broker is a small rack of server units with a bezel, drive bays, vents and a
  // status light that glows in the status colour (green up, orange unconfirmed, red down).
  // The shared address is a taller rack with the community badge turning above it.
  function server(r, scale) {
    const g = new THREE.Group();
    const isHub = r.host === ALIAS;
    const halo = new THREE.Mesh(new THREE.RingGeometry(.85, 1, 48), new THREE.MeshBasicMaterial({side: THREE.DoubleSide, transparent: true, opacity: .7}));
    halo.rotation.x = -Math.PI / 2;
    halo.position.y = -.18;
    g.add(halo);
    const tint = r.role === 'core' ? [0x7c6fd6, 0x2b2650, 0xcbbdff, 0x2a2450] : r.role === 'replicant' ? [0x4aa8d8, 0x1b3a4c, 0xc4ecff, 0x1d3b4d] : [0x8a94a6, 0x363e4e, 0xffffff, 0x2a313e];
    const body = new THREE.MeshStandardMaterial({color: tint[0], roughness: .4, metalness: .55});
    const panel = new THREE.MeshStandardMaterial({color: tint[1], roughness: .6, metalness: .3});
    const slot = new THREE.MeshBasicMaterial({color: 0x151a22});
    const leds = [], glows = [];
    const units = isHub ? 0 : r.role === 'core' ? 4 : r.role === 'replicant' ? 2 : 3, W = 1.15, H = .3, D = .85, step = .37;
    const rack = new THREE.Group();
    const slab = new THREE.Mesh(new THREE.BoxGeometry(W * 1.28, .06, D * 1.28), new THREE.MeshStandardMaterial({color: tint[3], roughness: .7, metalness: .3}));
    slab.position.y = -.2;
    if (!isHub) rack.add(slab);
    for (let i = 0; i < units; i++) {
      const u = new THREE.Group();
      u.position.y = i * step;
      const shell = new THREE.Mesh(new THREE.BoxGeometry(W, H, D), body);
      const edge = new THREE.LineSegments(new THREE.EdgesGeometry(shell.geometry), new THREE.LineBasicMaterial({color: tint[2], transparent: true, opacity: .55}));
      const face = new THREE.Mesh(new THREE.BoxGeometry(W * .94, H * .78, .03), panel);
      face.position.z = D / 2 + .012;
      u.add(shell, edge, face);
      for (let k = 0; k < 4; k++) {                        // drive bays
        const bay = new THREE.Mesh(new THREE.BoxGeometry(.15, H * .5, .02), slot);
        bay.position.set(-W * .33 + k * .19, 0, D / 2 + .03);
        u.add(bay);
      }
      for (let k = 0; k < 3; k++) {                        // vents
        const v = new THREE.Mesh(new THREE.BoxGeometry(.2, .018, .02), slot);
        v.position.set(W * .1, (k - 1) * .07, D / 2 + .03);
        u.add(v);
      }
      const ledMat = new THREE.MeshBasicMaterial({transparent: true});
      const led = new THREE.Mesh(new THREE.BoxGeometry(.075, .075, .02), ledMat);
      led.position.set(W * .38, 0, D / 2 + .035);
      const glow = new THREE.Sprite(new THREE.SpriteMaterial({map: SOFT, transparent: true, depthWrite: false, opacity: .8}));
      glow.scale.set(.42, .42, 1);
      glow.position.set(W * .38, 0, D / 2 + .08);
      glow.raycast = () => {};
      u.add(led, glow);
      leds.push(ledMat); glows.push(glow);
      rack.add(u);
    }
    g.add(rack);
    const extra = {};
    if (isHub) {                                           // the shared address is not a server: just the community badge
      halo.visible = false;
      const fl = new THREE.Group();
      fl.position.y = 1.45;
      // the camera looks down at the ring, so tilt the badge to face it; an upright disc would look squashed
      fl.rotation.x = -Math.atan2(.7, .74);
      const disc = new THREE.Mesh(new THREE.CircleGeometry(1.4, 64), new THREE.MeshBasicMaterial({map: logoTex, transparent: true, side: THREE.DoubleSide, depthTest: false}));
      disc.renderOrder = 20;   // always drawn last, so no line or bead crosses the badge
      disc.raycast = () => {};
      fl.add(disc);
      g.add(fl);
    }
    // paint() hands over one colour; it goes to every status light and glow
    const led = {color: {set(c) {
      for (const m of leds) m.color.set(c);
      for (const gl of glows) gl.material.color.set(c);
    }}};
    g.scale.setScalar(scale);
    g.userData = {r, led, halo, leds: leds.slice(), glows, base: scale, ...extra};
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
      const nm = r.host.split('.')[0];
      g.fillText(nm, 128, 40);
      if (r.role === 'core' || r.role === 'replicant') {   // small role mark beside the name
        const w = g.measureText(nm).width, x = 128 - w / 2 - 17, y = 27;
        g.fillStyle = r.role === 'core' ? CORE_CSS : REPL_CSS;
        g.beginPath();
        if (r.role === 'core') g.rect(x - 8, y - 12, 16, 24); else g.rect(x - 8, y - 6, 16, 12);
        g.closePath(); g.fill();
      }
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
  const natural = (a, b) => a.host.localeCompare(b.host, 'en', {numeric: true});
  const cores = rows.filter(r => r !== hub && r.role === 'core').sort(natural);
  const outer = rows.filter(r => r !== hub && r.role !== 'core').sort(natural);
  const servers = [], links = [];
  const floor = radar(THREE, spin, 8.2, css('--accent') || '#066fd1');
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
    l.position.copy(at).add(new THREE.Vector3(0, r === hub ? -.75 : (r.role === 'core' ? 2.35 : 1.9) * scale, r === hub ? 1.2 : 0));
    spin.add(s, l);
    const fx = {points: {visible: false, material: {color: {set() {}}}}, tick() {}};
    servers.push({r, s, l, fx, home: at.clone(), order: servers.length});
  };
  const spot = {};
  // one arc between two servers, with light beads riding it
  const link = (kind, ends, target, from, to, lift, phase) => {
    const mid = from.clone().lerp(to, .5).add(new THREE.Vector3(0, lift + from.distanceTo(to) * .1, 0));
    const curve = new THREE.QuadraticBezierCurve3(from, mid, to);
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(curve.getPoints(40)), new THREE.LineBasicMaterial({transparent: true, opacity: .45}));
    // a solid arc over the route in use (plain lines cannot be thick)
    const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, 40, kind === 'mesh' ? .03 : .045, 8), new THREE.MeshBasicMaterial({transparent: true}));
    tube.visible = false;
    spin.add(line, tube);
    const beads = [0, 1, 2].map(() => {
      const b = new THREE.Sprite(new THREE.SpriteMaterial({map: SOFT, transparent: true, depthWrite: false}));
      b.scale.set(kind === 'mesh' ? .55 : kind === 'repl' ? .34 : .4, kind === 'mesh' ? .55 : kind === 'repl' ? .34 : .4, 1);
      b.raycast = () => {};
      spin.add(b);
      return b;
    });
    links.push({kind, ends, target, r: ends[ends.length - 1], from, to, line, curve, tube, beads, phase});
  };
  place(hub, new THREE.Vector3(0, 0, 0), 1.15);
  if (cores.length) {
    // inside: the core servers, fully meshed with each other; the shared address reaches them
    cores.forEach((r, i) => {
      const a = (i + .5) / cores.length * Math.PI * 2;
      const at = new THREE.Vector3(Math.sin(a) * 3.5, 0, Math.cos(a) * 3.0);
      spot[r.host] = at;
      place(r, at, .74);
      link('hub', [r], r, at.clone().setY(0).normalize().multiplyScalar(2.0).setY(1.0), at.clone().setY(1.0), 1.1, i / cores.length);
    });
    cores.forEach((r, i) => cores.slice(i + 1).forEach((q, j) =>
      link('mesh', [r, q], null, spot[r.host].clone().setY(1.0), spot[q.host].clone().setY(1.0), .9, (i + j) / 7)));
    // outside: the replicants, each tied to the two nearest cores
    outer.forEach((r, i) => {
      const a = (i + .5) / outer.length * Math.PI * 2;
      const at = new THREE.Vector3(Math.sin(a) * 7.6, 0, Math.cos(a) * 6.5);
      spot[r.host] = at;
      place(r, at, .7);
      cores.slice().sort((x, y) => spot[x.host].distanceTo(at) - spot[y.host].distanceTo(at)).slice(0, 2).forEach((c, k) =>
        link('repl', [r, c], r, at.clone().setY(.7), spot[c.host].clone().setY(1.0), 1.0, (i + k) / outer.length));
    });
  } else {
    // no role information on the page: the older layout, everything hangs off the shared address
    outer.forEach((r, i) => {
      const a = (i + .5) / outer.length * Math.PI * 2;
      const at = new THREE.Vector3(Math.sin(a) * 5.4, 0, Math.cos(a) * 4.6);
      place(r, at, .9);
      link('hub', [r], r, at.clone().setY(0).normalize().multiplyScalar(2.0).setY(1.0), at.clone().setY(.9), 1.5, i / outer.length);
    });
  }

  function paint() {
    for (const {r, s, l, fx} of servers) {
      fx.points.material.color.set(tone(r));
      s.userData.led.color.set(tone(r));
      s.userData.halo.material.color.set(tone(r));
      l.userData.paint(r);
    }
    for (const k of links) {
      const used = !!k.target && k.target.host === routed;
      const color = used ? css('--accent') || '#066fd1' : tone(k.ends.find(e => e.status !== 'up') || k.ends[0]);
      k.line.material.color.set(color);
      k.line.material.opacity = used ? 1 : routed ? .2 : .45;
      k.beads.forEach(b => b.material.color.set(color));
      k.tube.visible = used || k.kind === 'mesh';
      k.tube.material.color.set(color);
      k.tube.material.opacity = used ? 1 : .5;
    }
    route.textContent = routed ? `Jalur utama: ${routed.split('.')[0]}` : '';
    route.style.display = routed ? '' : 'none';
  }

  let angle = 0, drag = null, moved = 0, picked = null;
  function frame(t) {
    spin.rotation.y = angle;
    for (const x of servers) x.s.rotation.y = -angle;   // every server keeps facing the viewer while the ring turns
    for (const {r, s} of servers) {
      const bad = r.status !== 'up' && !still;
      s.userData.halo.scale.setScalar(bad ? 1 + .22 * (1 + Math.sin(t * .005)) / 2 : 1);
      s.userData.halo.material.opacity = bad ? .45 + .4 * (1 + Math.sin(t * .005)) / 2 : .7;
    }
    floor.tick(t);
    for (const k of links) {
      const up = k.ends.every(e => e.live ? e.live.status === 'up' : e.status === 'up');
      const used = !!k.target && k.target.host === routed;
      // quicker answers travel faster
      const ms = k.r.live?.latency_ms ?? parseInt(k.r.ping, 10);
      const speed = .00007 + .00018 / (1 + (ms || 500) / 100);
      k.beads.forEach((b, n) => {
        const on = up && !still;
        b.visible = on;
        if (!on) return;
        const p = (t * speed + k.phase + n / 3) % 1;
        // even beads travel out from the shared address, odd ones come back, so traffic flows both ways
        b.position.copy(k.curve.getPoint(n % 2 ? 1 - p : p));
        b.material.opacity = Math.sin(p * Math.PI) * .95;
      });
    }
    for (const {s, fx, home, order, r} of servers) {
      const k = still ? 1 : Math.min(1, Math.max(0, (t - born - order * 110) / (r.role === 'replicant' ? 900 : 800)));
      const ud = s.userData;
      const dead = r.status !== 'up';
      const bob = !dead && !still ? Math.sin(t * .0017 + order) * (r.role === 'replicant' ? .05 : .09) : 0;
      if (r.role === 'replicant') s.scale.setScalar(ud.base * Math.max(.001, backOut(k)));   // pops into place
      s.position.y = home.y + bob + (r.role === 'replicant' ? 0 : (1 - bounce(k)) * 5);      // cores and the shared address drop and bounce
      if (!still) {
        if (ud.spinner) ud.spinner.rotation.y = t * (dead ? .0003 : .0016) + order;
        if (ud.crystal) {
          ud.crystal.rotation.y = t * (dead ? .0003 : .0011) + order;
          ud.crystal.position.y = .78 + (dead ? 0 : Math.sin(t * .0021 + order * 1.7) * .11);
        }
        ud.leds.forEach((m, n) => {
          if (dead) m.opacity = .25 + .6 * Math.max(0, Math.sin(t * .011 + n * 2) * Math.sin(t * .0037 + n));   // a down server flickers
          else if (r.role === 'core') m.opacity = .3 + .7 * Math.max(0, Math.sin(t * .0042 - n * 1.15 + order));  // light chases up the tower
          else if (r.role === 'replicant') m.opacity = .55 + .45 * Math.sin(t * .0032 + order) ** 2;               // slow heartbeat
          else m.opacity = .75 + .25 * Math.sin(t * .003 + n + order);
          if (ud.glows[n]) ud.glows[n].material.opacity = m.opacity * .8;
        });
      }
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
    const d = Math.max(20, 27 / Math.max(.7, camera.aspect));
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
    if (!picked) { note.textContent = HINT; return; }
    const live = picked.live;
    note.textContent = [picked.host, picked.role === 'core' ? 'core' : picked.role === 'replicant' ? 'replikan' : '',
      picked.status === 'up' ? 'aktif' : picked.status === 'autherr' ? 'autentikasi ditolak' : 'down',
      picked.ping && `GitHub ${picked.ping}`,
      live?.latency_ms != null && `Cikarang ${live.latency_ms}ms`,
      picked.uptime && `uptime 30 hari ${picked.uptime}%`].filter(Boolean).join(' · ');
  }

  async function poll() {
    try {
      const data = await (await fetch(LIVE_URL, {cache: 'no-store'})).json();
      const fresh = data.checked_at && Date.now() / 1000 - data.checked_at < 150;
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
