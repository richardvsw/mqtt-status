// The bot as a small radio station: it sends rings while it is up, and the
// 30 bars around it are the same 30 days as the strip below.
import {stage, css, still} from './scene3d.js?v=2';
import {radar, sparks, comet} from './fx3d.js';

const row = document.querySelector('.panel .row');
if (row) start().catch(e => console.warn('3D view unavailable:', e));

async function start() {
  const view = await stage({
    before: document.querySelector('.panel'), height: 'min(98vw,420px)',
    hint: 'Balok = 30 hari terakhir · ketuk untuk detail',
    elevation: .55,
  });
  const {THREE, spin} = view;
  const state = row.querySelector('.status')?.classList[1] || 'up';
  const tone = state === 'down' ? css('--crit', '#d63939') : state === 'up' ? css('--ok', '#2fb344') : css('--warn', '#f76707');
  view.turn = .00011;
  const floor3d = radar(THREE, spin, 4.9, tone, -.03);
  const born = performance.now();

  const bot = new THREE.Group();
  const shell = new THREE.MeshStandardMaterial({color: 0x56627a, roughness: .45, metalness: .45});
  const part = (geo, mat, x, y, z) => { const m = new THREE.Mesh(geo, mat); m.position.set(x, y, z); bot.add(m); return m; };
  part(new THREE.BoxGeometry(1.7, 1.15, 1.1), shell, 0, .6, 0);
  part(new THREE.BoxGeometry(1.25, .55, .05), new THREE.MeshBasicMaterial({color: 0x101826}), 0, .72, .56);
  const eye = new THREE.MeshBasicMaterial({color: tone});
  part(new THREE.SphereGeometry(.1, 16, 12), eye, -.28, .72, .6);
  part(new THREE.SphereGeometry(.1, 16, 12), eye, .28, .72, .6);
  part(new THREE.CylinderGeometry(.04, .06, 1.3, 8), shell, .55, 1.8, 0);
  const tip = part(new THREE.SphereGeometry(.14, 16, 12), eye, .55, 2.5, 0);
  bot.userData.pick = {bot: true};
  spin.add(bot);

  // radio waves leaving the antenna tip
  const rings = [0, 1, 2].map(i => {
    const m = new THREE.Mesh(new THREE.TorusGeometry(1, .025, 8, 72),
      new THREE.MeshBasicMaterial({color: tone, transparent: true}));
    m.rotation.x = Math.PI / 2;
    m.position.copy(tip.position);
    m.raycast = () => {};
    spin.add(m);
    return {m, phase: i / 3};
  });

  const days = [...row.querySelectorAll('.bars .bar')];
  const bars = [];
  days.forEach((bar, i) => {
    const pct = bar.dataset.pct === undefined ? null : Number(bar.dataset.pct);
    const h = pct == null ? .1 : .25 + pct / 100 * 1.1;
    const m = new THREE.Mesh(new THREE.BoxGeometry(.34, h, .34), new THREE.MeshStandardMaterial({
      color: pct == null ? css('--border', '#ddd') : getComputedStyle(bar).backgroundColor, roughness: .6}));
    const a = (i + 1) / days.length * Math.PI * 2;       // today ends up in front
    m.position.set(Math.sin(a) * 3.6, h / 2, Math.cos(a) * 3.6);
    m.rotation.y = a;
    m.userData.pick = {date: bar.dataset.date, pct, mesh: m, today: i === days.length - 1};
    spin.add(m);
    bars.push({m, h, i});
  });

  const dust = sparks(THREE, spin, {count: 80, colour: tone, spread: [3.6, 3.6], height: 3.4, size: .14, speed: .7});
  // messages coming in from the mesh, and replies going back out
  const port = new THREE.Vector3(.55, 2.5, 0);
  const mail = state === 'down' ? [] : Array.from({length: 7}, (_, i) => {
    const c = comet(THREE, spin, .4, 7);
    const a = i / 7 * Math.PI * 2;
    c.colour(i % 2 ? css('--accent', '#066fd1') : tone);
    return {c, far: new THREE.Vector3(Math.sin(a) * 5.2, .5, Math.cos(a) * 5.2), out: i % 2, phase: i * .137};
  });
  const moons = [0, 1].map(i => {
    const g = new THREE.Group();
    const m = new THREE.Mesh(new THREE.OctahedronGeometry(.17), new THREE.MeshStandardMaterial({color: 0x9aa6bd, metalness: .6, roughness: .3}));
    m.position.x = 1.9 + i * .55;
    m.raycast = () => {};
    g.add(m);
    g.position.y = 1.3 + i * .5;
    spin.add(g);
    return g;
  });

  const floor = new THREE.Mesh(new THREE.RingGeometry(3.2, 4.05, 72),
    new THREE.MeshBasicMaterial({color: tone, transparent: true, opacity: .12, side: THREE.DoubleSide}));
  floor.rotation.x = -Math.PI / 2;
  floor.raycast = () => {};
  spin.add(floor);

  const last = [...row.querySelectorAll('.row-extra')].map(e => e.textContent).find(t => t.startsWith('Balasan'));
  view.head.textContent = [row.querySelector('.status')?.textContent.trim(), last].filter(Boolean).join(' · ');

  view.onFrame = t => {
    for (const r of rings) {
      const p = still ? r.phase : (t * .00035 + r.phase) % 1;
      r.m.scale.setScalar(.25 + p * 2.2);
      r.m.material.opacity = state === 'down' ? 0 : .75 * (1 - p);
    }
    floor3d.tick(t);
    dust.points.visible = !still;
    dust.tick(t);
    for (const {m, h, i} of bars) {
      const k = still ? 1 : Math.min(1, Math.max(0, (t - born - i * 45) / 600));
      const hit = still ? 0 : Math.max(0, 1 - Math.abs(((t * .012) % 40) - i) / 3);
      m.scale.y = Math.max(.02, (1 - (1 - k) ** 3) * (1 + hit * .35));
      m.position.y = h * m.scale.y / 2;
      if (m !== chosen) m.material.emissive.copy(m.material.color).multiplyScalar(hit * .6);
    }
    for (const x of mail) {
      const p = (t * .00042 + x.phase) % 1;
      x.c.set(x.out ? port : x.far, x.out ? x.far : port, p, 1.4, !still);
    }
    moons.forEach((g, i) => { g.rotation.y = t * (i ? -.0009 : .0013); g.children[0].rotation.x = t * .002; });
    if (!still) {
      bot.position.y = Math.sin(t * .0018) * .09;
      const blink = t % 3400 < 130 ? .12 : 1;                // the eyes blink
      bot.children[2].scale.y = bot.children[3].scale.y = blink;
    }
  };

  let chosen = null;
  view.onPick = pick => {
    if (chosen) chosen.material.emissive.set(0x000000);
    chosen = pick?.mesh || null;
    chosen?.material.emissive.set(0x1f4e8c);
    if (!pick) view.note.textContent = view.hint;
    else if (pick.bot) view.note.textContent = [...row.querySelectorAll('.row-extra')].map(e => e.textContent).join(' · ') || view.hint;
    else {
      const [y, mo, d] = pick.date.split('-');
      view.note.textContent = `${d}/${mo}/${y}${pick.today ? ' (hari ini)' : ''} · ${pick.pct == null ? 'belum ada data' : `uptime ${pick.pct}%`}`;
    }
  };
  view.frameAll({w: 4.7, h: 3.1, look: .8});
}
