// The calendar as a skyline: one block per day, taller = more downtime, so bad
// days stand out. It mirrors whatever broker and months the calendar shows.
import {stage, css, still} from './scene3d.js?v=2';
import {radar, sparks} from './fx3d.js';

const container = document.getElementById('cal-container');
if (container) start().catch(e => console.warn('3D view unavailable:', e));

async function start() {
  const view = await stage({
    before: document.querySelector('.cal-nav'), height: 'min(82vw,400px)',
    hint: 'Makin tinggi = makin lama gangguan · ketuk balok untuk detail',
    elevation: .66, sway: .34, yaw: -.18,
  });
  const {THREE, spin} = view;
  const cube = new THREE.BoxGeometry(.82, 1, .82);
  cube.translate(0, .5, 0);                              // grow upward from the floor
  const city = new THREE.Group();
  spin.add(city);
  let blocks = [], born = 0, chosen = null, extras = [];
  const floor = radar(THREE, spin, 9, css('--accent', '#066fd1'), -.12);

  const shown = el => el.getClientRects().length > 0;

  function build() {
    city.traverse(o => { o.material?.map?.dispose(); o.material?.dispose(); });
    city.clear();
    blocks = []; chosen = null; extras = [];
    view.note.textContent = view.hint;
    const months = [...container.querySelectorAll('.cal-month')].filter(shown);
    view.box.style.display = months.length ? '' : 'none';
    if (!months.length) return;
    // columns are weeks and rows are weekdays; a gap separates the months
    let col = 0;
    const spans = [];
    for (const month of months) {
      const cells = [...month.querySelectorAll('.cal-day')];
      const from = col;
      cells.forEach((cell, i) => {
        if (cell.classList.contains('empty')) return;
        const pct = cell.dataset.pct === undefined ? null : Number(cell.dataset.pct);
        const height = pct == null ? .08 : .25 + Math.sqrt(100 - pct) * .55;
        const mat = new THREE.MeshStandardMaterial({
          color: pct == null ? css('--border', '#ddd') : getComputedStyle(cell).backgroundColor,
          roughness: .6, metalness: .1,
        });
        const m = new THREE.Mesh(cube, mat);
        m.position.set(from + Math.floor(i / 7), 0, i % 7);
        m.userData = {height, pick: {cell, pct, mesh: m}, order: blocks.length};
        city.add(m);
        blocks.push(m);
        if (pct != null && pct < 92) {                     // bad days smoulder
          const fx = sparks(THREE, city, {count: 16, colour: mat.color, spread: [.35, .35], height: 1.9, size: .26, speed: 1.6});
          fx.points.position.set(m.position.x, height, m.position.z);
          extras.push(fx);
        }
      });
      col = from + Math.ceil(cells.length / 7);
      spans.push({name: month.querySelector('.cal-month-head span')?.textContent || '',
                  pct: month.querySelector('.cal-month-pct')?.textContent || '',
                  mid: (from + col - 1) / 2});
      col += .7;
    }
    const wide = col - .7;
    for (const s of spans) {
      const l = view.label(4.2);
      l.userData.write(s.name.split(' ')[0], s.pct);
      l.position.set(s.mid, .2, 8.4);
      city.add(l);
    }
    city.position.set(-(wide - 1) / 2, 0, -3.4);
    born = performance.now();
    view.frameAll({w: wide / 2 + 1.9, h: 4, look: 0});
  }

  view.onFrame = t => {
    floor.tick(t);
    // a light wave keeps rolling across the days
    const wave = (t * .006) % 34 - 6;
    for (const m of blocks) {
      const k = still ? 1 : Math.min(1, Math.max(0, (t - born - m.userData.order * 8) / 650));
      const hit = still ? 0 : Math.max(0, 1 - Math.abs(m.position.x + m.position.z * .45 - wave) / 1.6);
      const bounce = 1 + Math.sin(Math.min(1, k) * Math.PI) * .25;     // overshoot on the way up
      m.scale.y = Math.max(.02, m.userData.height * (1 - (1 - k) ** 3) * bounce + hit * .45);
      if (m !== chosen) {
        const hot = m.userData.pick.pct != null && m.userData.pick.pct < 92 ? .22 + .2 * Math.sin(t * .005 + m.position.x) : 0;
        m.material.emissive.copy(m.material.color).multiplyScalar(still ? 0 : hit * .55 + hot);
      }
    }
    for (const fx of extras) { fx.points.visible = !still && t - born > 900; fx.tick(t); }
  };

  view.onPick = pick => {
    if (chosen) chosen.material.emissive.set(0x000000);
    chosen = pick?.mesh || null;
    if (!pick) { view.note.textContent = view.hint; return; }
    chosen.material.emissive.set(0x1f4e8c);
    const [y, mo, d] = pick.cell.dataset.date.split('-');
    let events = 0;
    try { events = JSON.parse(pick.cell.dataset.incidents || '[]').length; } catch { /* count stays 0 */ }
    view.note.textContent = [`${d}/${mo}/${y}`,
      pick.pct == null ? 'belum ada data' : `uptime ${pick.pct}%`,
      events ? `${events} kejadian` : pick.pct != null && 'tanpa kejadian'].filter(Boolean).join(' · ');
  };

  // the dropdown and the arrows only toggle display, so watch for that
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; build(); });
  }).observe(container, {attributes: true, attributeFilter: ['style', 'class'], subtree: true});
  build();
}
