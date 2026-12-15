// Page background: a slow mesh network drifting in depth, with packets hopping
// from node to node. Decoration only: it never takes clicks, stops when the tab
// is hidden, and holds still for people who ask for less motion.
const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
const css = (n, f) => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || f;

start().catch(e => console.warn('background unavailable:', e));

async function start() {
  const THREE = await import('https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.min.js');
  const renderer = new THREE.WebGLRenderer({alpha: true, antialias: true, powerPreference: 'low-power'});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 1.5));
  const canvas = renderer.domElement;
  canvas.setAttribute('aria-hidden', 'true');
  canvas.style.cssText = 'position:fixed;inset:0;width:100vw;height:100lvh;z-index:-1;pointer-events:none';
  document.body.prepend(canvas);

  // let a little of the network show through the cards
  const style = document.createElement('style');
  style.textContent = 'html{overflow-x:clip}.panel,.event-log,#broker-select,.cal-nav button{background:color-mix(in srgb,var(--surf) 84%,transparent)!important}';
  document.head.append(style);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(55, 1, 1, 200);
  camera.position.z = 42;
  const world = new THREE.Group();
  scene.add(world);

  const dot = (() => {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const g = c.getContext('2d');
    const fade = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    fade.addColorStop(0, '#fff');
    fade.addColorStop(.35, '#fff');
    fade.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = fade;
    g.fillRect(0, 0, 64, 64);
    return new THREE.CanvasTexture(c);
  })();

  const N = innerWidth < 600 ? 70 : 130, REACH = 13, MAX_LINES = N * 6, PACKETS = 18, TAIL = 5;
  const size = {x: 34, y: 46, z: 9};
  const nodes = Array.from({length: N}, () => ({
    p: new THREE.Vector3((Math.random() - .5) * size.x * 2, (Math.random() - .5) * size.y * 2, (Math.random() - .5) * size.z * 2),
    v: new THREE.Vector3(Math.random() - .5, Math.random() - .5, Math.random() - .5).multiplyScalar(.022),
    near: [],
  }));

  const geo = count => {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(count * 3), 3));
    return g;
  };
  const nodeGeo = geo(N), lineGeo = geo(MAX_LINES * 2);
  const accent = css('--accent', '#066fd1'), good = css('--ok', '#2fb344');
  world.add(new THREE.Points(nodeGeo, new THREE.PointsMaterial({
    map: dot, color: accent, size: .8, transparent: true, opacity: .45, depthWrite: false})));
  world.add(new THREE.LineSegments(lineGeo, new THREE.LineBasicMaterial({color: accent, transparent: true, opacity: .17})));

  // each packet is a bright head with a fading tail
  const trouble = !!document.querySelector('.banner:not(.info) .banner-icon') && /Gangguan|Down/i.test(document.querySelector('.banner:not(.info)')?.textContent || '');
  const tails = Array.from({length: TAIL}, (_, i) => {
    const g = geo(PACKETS);
    world.add(new THREE.Points(g, new THREE.PointsMaterial({
      map: dot, color: trouble && i < 2 ? css('--warn', '#f76707') : good, size: 1.15 - i * .17,
      transparent: true, opacity: .7 - i * .14, depthWrite: false})));
    return g;
  });
  const packets = Array.from({length: PACKETS}, () => ({from: 0, to: 0, k: Math.random()}));
  const hop = p => {
    p.from = p.to;
    const near = nodes[p.from].near;
    p.to = near.length ? near[Math.random() * near.length | 0] : Math.random() * N | 0;
    if (!near.length) p.from = p.to;
  };
  packets.forEach(p => { p.to = Math.random() * N | 0; });

  const at = new THREE.Vector3();
  function step(dt) {
    const pos = nodeGeo.attributes.position.array, line = lineGeo.attributes.position.array;
    let n = 0;
    nodes.forEach((a, i) => {
      a.p.addScaledVector(a.v, dt);
      for (const k of ['x', 'y', 'z']) if (Math.abs(a.p[k]) > size[k]) a.v[k] = -Math.sign(a.p[k]) * Math.abs(a.v[k]);
      a.p.toArray(pos, i * 3);
      a.near.length = 0;
    });
    for (let i = 0; i < N; i++) {
      for (let j = i + 1; j < N && n < MAX_LINES; j++) {
        if (nodes[i].p.distanceToSquared(nodes[j].p) > REACH * REACH) continue;
        nodes[i].near.push(j); nodes[j].near.push(i);
        nodes[i].p.toArray(line, n * 6); nodes[j].p.toArray(line, n * 6 + 3);
        n++;
      }
    }
    lineGeo.setDrawRange(0, n * 2);
    packets.forEach((p, i) => {
      p.k += dt * .018;
      if (p.k >= 1) { p.k = 0; hop(p); }
      tails.forEach((g, t) => {
        at.lerpVectors(nodes[p.from].p, nodes[p.to].p, Math.max(0, p.k - t * .045));
        at.toArray(g.attributes.position.array, i * 3);
      });
    });
    for (const g of [nodeGeo, lineGeo, ...tails]) g.attributes.position.needsUpdate = true;
  }

  let px = 0, py = 0, last = 0;
  addEventListener('pointermove', e => { px = e.clientX / innerWidth - .5; py = e.clientY / innerHeight - .5; }, {passive: true});

  function frame(t) {
    if (t - last < 30) return;                          // about 30 fps is enough for a backdrop
    const dt = Math.min(4, (t - last) / 16.7);
    last = t;
    step(dt);
    world.rotation.y = Math.sin(t * .00006) * .5 + px * .25;
    world.rotation.x = py * .12;
    camera.position.y = -scrollY * .006;                // gentle parallax while scrolling
    renderer.render(scene, camera);
  }

  function resize() {
    renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
    camera.aspect = canvas.clientWidth / canvas.clientHeight;
    camera.updateProjectionMatrix();
    renderer.render(scene, camera);
  }
  addEventListener('resize', resize);
  resize();
  step(1);
  if (still) renderer.render(scene, camera);
  else renderer.setAnimationLoop(frame);                // the browser pauses this on hidden tabs
}
