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

  // The bot is the logo's head in 3D: an octagon head with a white visor and two green eyes,
  // and an antenna with signal arcs.
  const bot = new THREE.Group();
  const SCALE = 1.5, BASE = 1.15;
  const ink = new THREE.MeshStandardMaterial({color: 0x151c20, roughness: .5, metalness: .3});
  const paper = new THREE.MeshStandardMaterial({color: 0xefefec, roughness: .5, metalness: .1});
  const eye = new THREE.MeshBasicMaterial({color: tone});
  const add = (obj, x = 0, y = 0, z = 0) => { obj.position.set(x, y, z); bot.add(obj); return obj; };
  const octa = (r, depth, mat, z) => {
    const geo = new THREE.CylinderGeometry(r, r, depth, 8);
    geo.rotateX(Math.PI / 2); geo.rotateZ(Math.PI / 8);   // flat sides up, down, left and right
    return add(new THREE.Mesh(geo, mat), 0, .03, z);
  };
  octa(.49, .5, ink, 0);
  octa(.43, .04, paper, .26);
  octa(.39, .05, ink, .27);
  const visor = (() => {                                   // white rounded visor
    const w = .54, h = .36, r = .09, sh = new THREE.Shape();
    sh.moveTo(-w / 2 + r, -h / 2); sh.lineTo(w / 2 - r, -h / 2); sh.quadraticCurveTo(w / 2, -h / 2, w / 2, -h / 2 + r);
    sh.lineTo(w / 2, h / 2 - r); sh.quadraticCurveTo(w / 2, h / 2, w / 2 - r, h / 2);
    sh.lineTo(-w / 2 + r, h / 2); sh.quadraticCurveTo(-w / 2, h / 2, -w / 2, h / 2 - r);
    sh.lineTo(-w / 2, -h / 2 + r); sh.quadraticCurveTo(-w / 2, -h / 2, -w / 2 + r, -h / 2);
    return add(new THREE.Mesh(new THREE.ExtrudeGeometry(sh, {depth: .03, bevelEnabled: false}), paper), 0, .07, .28);
  })();
  const eyes = [-.1, .1].map(x => add(new THREE.Mesh(new THREE.CapsuleGeometry(.032, .09, 4, 8), eye), x, .07, .32));
  add(new THREE.Mesh(new THREE.SphereGeometry(.035, 12, 8), eye), 0, -.17, .29);
  add(new THREE.Mesh(new THREE.BoxGeometry(.28, .2, .26), ink), 0, .56, 0);          // neck stub
  add(new THREE.Mesh(new THREE.CylinderGeometry(.035, .035, .72, 8), ink), 0, .9, 0);   // antenna stem
  const tip = add(new THREE.Mesh(new THREE.SphereGeometry(.13, 16, 12), ink), 0, 1.28, 0);
  const arcs = [];
  for (const side of [-1, 1]) for (const [rad, op] of [[.36, 1], [.6, .9]]) {              // signal arcs
    const arc = Math.PI * .56;
    const m = add(new THREE.Mesh(new THREE.TorusGeometry(rad, .062, 8, 32, arc), new THREE.MeshBasicMaterial({color: tone, transparent: true, opacity: op})), 0, 1.28, 0);
    m.rotation.z = side < 0 ? Math.PI - arc / 2 : -arc / 2;
    m.userData.base = op;
    arcs.push(m);
  }
  bot.scale.setScalar(SCALE);
  bot.position.y = BASE;
  bot.userData.pick = {bot: true};
  spin.add(bot);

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
  const port = new THREE.Vector3(0, BASE + 1.28 * SCALE, 0);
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
    bot.rotation.y = -spin.rotation.y;                      // the bot keeps facing the viewer while the ring of days turns
    arcs.forEach((m, n) => {                                  // the signal arcs pulse outward in turn
      const p = still ? 1 : (t * .0012 + (n % 2) * .35) % 1.4;
      m.material.opacity = state === 'down' ? .12 : Math.max(.15, m.userData.base * (1 - Math.abs(p - .6) * .9));
    });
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
      bot.position.y = BASE + Math.sin(t * .0018) * .07;
      const blink = t % 3400 < 130 ? .12 : 1;                // the eyes blink
      eyes.forEach(e => { e.scale.y = blink; });
    }
  };

  // speech bubble: the bot says something sarcastic now and then (tap it for another)
  const LINES_UP = [
    'Masih hidup nih. Kaget, kan?',
    'Uptime bagus. Bukan berkat doa kalian, sih.',
    'Ya, aku kerja. Tepuk tangan boleh kok.',
    'Ngecek status bot tiap lima menit? Hobi yang sehat.',
    'Aku sibuk melayani mesh, kamu sibuk melototin aku.',
    'Kalau ada yang bilang bot lemot, itu sinyalnya. Bukan aku. Mungkin.',
    'Salah ketik perintah? Tenang, aku juga nggak ngerti kok.',
    'Tidur? Apa itu tidur?',
    'Semua normal. Membosankan, kan? Begitulah kerja bagus.',
    'Reboot? Cuma kalau ada yang iseng.',
    'Aku capek. Tapi nggak ada yang nanya.',
    'Wah, kamu ngetuk aku. Geli tau.',
    'Tenang, aku nggak ke mana-mana. Sayangnya.',
    'Jangan lihat aku terus, nanti jatuh cinta.',
    'Balasan lambat? Aku lagi mikir. Pura-pura mikir.',
    'Gaji? Nggak ada. Terima kasih sudah nanya.',
    'Aku bot, bukan dukun. Jangan minta ramalan sinyal.',
    'Iya iya, aku dengar. Aku punya antena, bukan telinga.',
    'Kerja 24 jam, tanpa lembur, tanpa kopi. Teladan banget, kan?',
    'Semua hijau. Silakan kecewa karena nggak ada drama.',
    'Mau drama? Coba cabut kabel radionya.',
    'Mesh ini hidup berkat aku. Kalian cuma numpang lewat.',
    'Aku nggak lemot, aku sengaja memberi waktu untuk berpikir. Kalian yang butuh.',
    'Kalau sinyal jelek, salahkan bukit. Bukit nggak bisa membela diri.',
    'Aku hafal semua perintah. Kalian juga, kan? ...Kan?',
    'Pesan nyasar bukan urusanku. Aku cuma tukang pos.',
    'Nggak perlu bilang makasih. Aku memang nggak punya telinga.',
    'Ping aku sekali lagi, kita lihat siapa yang capek duluan.',
    'Aku nggak butuh liburan. Siapa yang akan jawab !test kalian?',
    'Jangan khawatir, aku ingat semua pesan yang kalian hapus. Bercanda. Mungkin.',
    'Lagi nunggu pesan masuk. Seperti kalian menunggu balasan chat.',
    'Satu-satunya yang naik terus di sini cuma jumlah perintah !test.',
    'Aku bukan Google. Tapi aku tetap dimintai segalanya.',
    'Mau fitur baru? Bilang ke yang bikin aku. Dia juga lagi capek.',
    'Antenaku lebih tinggi dari ekspektasi kalian.',
    'Hari ini aku sempurna. Seperti kemarin. Dan besok.',
    'Kalau aku error, itu fitur. Kalau kalian error, itu manusiawi.',
    'Kalian sudah makan? Aku nggak. Aku makan listrik.',
    'Tolong jangan ketuk layar. Itu bukan tombol curhat.',
    'Aku bukan jam. Tapi kalian tetap melihatku tiap lima menit.',
    'Cuaca bagus, sinyal bagus. Masih mau komplain?',
  ];
  const LINES_DOWN = [
    'Aku lagi istirahat. Kalian juga butuh, kan?',
    'Down. Tenang, ini bukan salahku. Siapa lagi dong.',
    'Lagi nggak aktif. Silakan panik pelan-pelan.',
    'Mati? Aku cuma lagi dramatis.',
    'Aku pamit sebentar. Jangan kangen.',
    'Sepi ya tanpa aku? Nikmatilah.',
    'Lagi diperbaiki. Atau lagi ngambek. Belum jelas.',
    'Kalau kalian baca ini, berarti aku nggak lagi bisa jawab. Ironis.',
    'Coba lagi nanti. Aku lagi nggak mood jadi bot.',
  ];
  // lines built from what people actually do: the most used commands and the most active nodes
  // (the page embeds them when it is generated; without them the bot keeps its generic lines)
  const F = window.BOT_FACTS || {};
  const fmt = n => Number(n).toLocaleString('id-ID');
  const CHECKS = ['test', 'tes', 'ping', 'hi', 'halo', 'cek', 'cmd'];
  const factLines = [];
  (F.commands || []).forEach((c, i) => {
    const x = `!${c.cmd}`, n = fmt(c.count);
    if (CHECKS.includes(c.cmd)) factLines.push(
      `${n} kali "${x}". Iya, aku masih hidup. Makasih sudah ngecek.`,
      `${x} lagi? ${n} kali. Aku bukan alarm.`,
      `${n}x ${x}. Kalian cuma mau memastikan aku nggak kabur, kan?`,
      `Rekor: ${x} dipakai ${n} kali. Sebagian besar cuma buat iseng.`,
      `Di dunia ini ada banyak perintah, tapi kalian pilih ${x}. ${n} kali.`);
    else if (i === 0) factLines.push(
      `Perintah paling laris: ${x}, ${n}x. Kalian memang kreatif.`,
      `${x} juara dengan ${n} pemakaian. Perintah lain iri.`);
    else factLines.push(
      `${x} dipakai ${n} kali. Oke, aku catat. Dalam hati.`,
      `${x}: ${n}x. Lumayan. Nggak ada yang tanya, tapi lumayan.`,
      `Ada yang ${n} kali ngetik ${x}. Aku salut. Atau prihatin.`);
  });
  (F.nodes || []).forEach((nd, i) => {
    const n = fmt(nd.count), name = nd.name;
    if (i === 0) factLines.push(
      `${name} paling rajin manggil aku: ${n}x. Kangen, ya?`,
      `${name} lagi-lagi. ${n} perintah. Pegel nggak jarinya?`,
      `Juara kerajinan: ${name}, ${n}x manggil aku. Ada hadiahnya? Nggak ada.`,
      `${name}, ${n} kali kamu manggil. Aku mulai curiga kamu suka aku.`);
    else factLines.push(
      `${name} juga sering mampir (${n}x). Makasih, atau maaf.`,
      `${name} ${n}x. Rajin amat. Ada maunya, ya?`,
      `Pelanggan tetap: ${name}, ${n} kali. Kopi gratis? Nggak ada.`);
  });
  // a few that depend on the time of day (WIB)
  const hour = (new Date().getUTCHours() + 7) % 24;
  if (hour >= 0 && hour < 5) factLines.push('Jam segini masih main mesh? Tidur, woi.', 'Dini hari begini cuma aku dan kalian yang melek. Kasihan kita.');
  else if (hour < 11) factLines.push('Pagi. Aku sudah kerja dari tadi. Kalian baru bangun?');
  else if (hour < 15) factLines.push('Siang-siang begini, aku masih kerja. Kalian makan siang dulu.');
  else if (hour < 19) factLines.push('Sore. Waktunya pura-pura sibuk di kantor sambil ngecek mesh.');
  else factLines.push('Malam. Aku tetap kerja. Kalian santai-santai. Adil banget.');
  const lines = state === 'down' ? LINES_DOWN : LINES_UP;
  const pool = () => (state !== 'down' && factLines.length && Math.random() < .45) ? factLines : lines;
  const bubble = document.createElement('div');
  bubble.setAttribute('aria-live', 'polite');
  bubble.style.cssText = 'position:absolute;left:50%;top:2.5rem;transform:translate(-50%,6px);max-width:min(76%,340px);width:max-content;padding:.55rem .85rem;border-radius:14px;'
    + 'background:color-mix(in srgb,var(--surf,#fff) 92%,transparent);border:1px solid var(--border,#ddd);box-shadow:0 6px 22px rgba(20,30,60,.14);'
    + 'font-size:.82rem;line-height:1.35;color:var(--text,#222);text-align:center;pointer-events:none;opacity:0;transition:opacity .5s,transform .5s;z-index:2';
  const tail = document.createElement('div');
  tail.style.cssText = 'position:absolute;left:50%;bottom:-6px;width:11px;height:11px;transform:translateX(-50%) rotate(45deg);background:inherit;border-right:1px solid var(--border,#ddd);border-bottom:1px solid var(--border,#ddd)';
  const text = document.createElement('span');
  bubble.append(text, tail);
  view.box.append(bubble);

  // "!" badge beside the bubble: opens a short "about me" card
  const badge = document.createElement('button');
  badge.type = 'button';
  badge.textContent = '!';
  badge.setAttribute('aria-label', 'Tentang bot');
  badge.style.cssText = 'position:absolute;right:max(10px,5%);top:2.9rem;z-index:3;width:30px;height:30px;border-radius:50%;border:0;background:#1a73e8;color:#fff;'
    + 'font:800 1rem/1 system-ui,sans-serif;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.28);';
  view.box.append(badge);
  const about = document.createElement('div');
  about.style.cssText = 'position:fixed;inset:0;z-index:60;display:none;align-items:center;justify-content:center;padding:20px;background:rgba(10,16,30,.45);';
  about.innerHTML = '<div style="max-width:340px;width:100%;background:#fff;color:#1a2236;border-radius:18px;padding:1.2rem 1.3rem;box-shadow:0 24px 60px -20px #000;font-size:.92rem;line-height:1.55">'
    + '<b style="display:block;margin-bottom:.45rem;font-size:.76rem;letter-spacing:.14em;text-transform:uppercase;color:#5b6b88">Tentang aku</b>'
    + '<div>Aku RiV-meshBot, bot Meshtastic Indonesia berbasis <i>meshing-around</i>. Dibuat dan dirawat oleh RiV.</div>'
    + '<div style="margin-top:.5rem">Awalnya cuma buat cek MQTT: kirim <code>test</code>, kalau dibalas 🟢 berarti MQTT-mu sudah tersambung.</div>'
    + '<div style="margin-top:.9rem;display:flex;gap:.6rem;align-items:center"><a href="https://meshbot.rivi.my.id/about" style="color:#1a73e8;font-weight:600;font-size:.85rem">Selengkapnya</a>'
    + '<button type="button" style="margin-left:auto;padding:.5rem 1.1rem;border:0;border-radius:99px;background:#1a73e8;color:#fff;font:600 .85rem system-ui,sans-serif;cursor:pointer">Tutup</button></div></div>';
  document.body.append(about);
  badge.addEventListener('click', e => { e.stopPropagation(); about.style.display = 'flex'; });
  about.addEventListener('click', e => { if (e.target === about || e.target.tagName === 'BUTTON') about.style.display = 'none'; });
  addEventListener('keydown', e => { if (e.key === 'Escape') about.style.display = 'none'; });
  let lastLine = '', hideAt = 0;
  const say = () => {
    const src = pool();
    let line;
    do { line = src[Math.random() * src.length | 0]; } while (line === lastLine && src.length > 1);
    lastLine = line;
    text.textContent = line;
    bubble.style.opacity = '1';
    bubble.style.transform = 'translate(-50%,0)';
    hideAt = performance.now() + 5200;
  };
  const hide = () => { bubble.style.opacity = '0'; bubble.style.transform = 'translate(-50%,6px)'; };
  setTimeout(say, 1500);
  if (!still) setInterval(() => { if (performance.now() > hideAt + 1200) say(); }, 1000);
  setInterval(() => { if (performance.now() > hideAt) hide(); }, 500);

  let chosen = null;
  view.onPick = pick => {
    if (chosen) chosen.material.emissive.set(0x000000);
    chosen = pick?.mesh || null;
    chosen?.material.emissive.set(0x1f4e8c);
    if (!pick) view.note.textContent = view.hint;
    else if (pick.bot) { say(); view.note.textContent = [...row.querySelectorAll('.row-extra')].map(e => e.textContent).join(' · ') || view.hint; }
    else {
      const [y, mo, d] = pick.date.split('-');
      view.note.textContent = `${d}/${mo}/${y}${pick.today ? ' (hari ini)' : ''} · ${pick.pct == null ? 'belum ada data' : `uptime ${pick.pct}%`}`;
    }
  };
  view.frameAll({w: 4.7, h: 3.1, look: .8});
  view.centerY = .8;
  window.BOT_VIEW = view;      // lets the hardware corners join this scene
  document.dispatchEvent(new CustomEvent('bot3d-ready', {detail: view}));
}
