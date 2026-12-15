// Page background: a quiet constellation. Fixed stars twinkle slowly and are joined by
// thin lines; the page parallaxes against them as you scroll. One larger star per
// broker: green and steady when up, dim red and flickering when down.
// Decoration only: it never takes clicks, pauses on hidden tabs and holds still for
// people who ask for less motion.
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

  const style = document.createElement('style');
  style.textContent = 'html{overflow-x:clip}.panel,.event-log,.load-tile,#broker-select,.cal-nav button{background:color-mix(in srgb,var(--surf) 84%,transparent)!important}';
  document.head.append(style);

  const C = (n, f) => new THREE.Color(css(n, f));
  const accent = C('--accent', '#066fd1'), good = C('--ok', '#2fb344'), crit = C('--crit', '#d63939'), page = C('--bg', '#f8f9fb');

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, 1, 1, 200);
  camera.position.z = 40;
  const world = new THREE.Group();
  scene.add(world);

  // seeded so the sky looks the same on every visit
  let seed = 7;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;

  const soft = (() => {
    const c = document.createElement('canvas'); c.width = c.height = 64;
    const g = c.getContext('2d'), f = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    f.addColorStop(0, '#fff'); f.addColorStop(.3, 'rgba(255,255,255,.9)'); f.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = f; g.fillRect(0, 0, 64, 64);
    return new THREE.CanvasTexture(c);
  })();

  const hosts = [...document.querySelectorAll('[data-live-host]')];
  const STARS = innerWidth < 600 ? 55 : 95, W = 30, H = 42;
  const stars = [];
  for (let i = 0; i < STARS; i++)
    stars.push({p: new THREE.Vector3((rnd() - .5) * W * 2, (rnd() - .5) * H * 2, (rnd() - .5) * 14), ph: rnd() * 6.28, big: false, up: 1});
  hosts.forEach((el, i) => {
    const s = stars[i * 7 % STARS];
    s.big = true; s.up = el.dataset.confirmed === 'up' ? 1 : 0;
  });

  // thin lines between stars that sit close together
  const seg = [];
  for (let i = 0; i < STARS; i++) for (let j = i + 1; j < STARS; j++)
    if (stars[i].p.distanceTo(stars[j].p) < 11) seg.push(stars[i].p, stars[j].p);
  const lineGeo = new THREE.BufferGeometry().setFromPoints(seg);
  const lineCol = page.clone().lerp(accent, .22);
  world.add(new THREE.LineSegments(lineGeo, new THREE.LineBasicMaterial({color: lineCol, transparent: true, opacity: .7})));

  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(STARS * 3), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(STARS * 3), 3));
  geo.setAttribute('aSize', new THREE.BufferAttribute(new Float32Array(STARS), 1));
  geo.setAttribute('aAlpha', new THREE.BufferAttribute(new Float32Array(STARS), 1));
  stars.forEach((s, i) => s.p.toArray(geo.attributes.position.array, i * 3));
  const scale = {value: 300};
  const pts = new THREE.Points(geo, new THREE.ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: {map: {value: soft}, uScale: scale},
    vertexShader: `attribute float aSize, aAlpha; attribute vec3 color; varying float vA; varying vec3 vC; uniform float uScale;
      void main(){ vA = aAlpha; vC = color; vec4 mv = modelViewMatrix * vec4(position, 1.); gl_PointSize = aSize * uScale / -mv.z; gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `uniform sampler2D map; varying float vA; varying vec3 vC;
      void main(){ gl_FragColor = vec4(vC, texture2D(map, gl_PointCoord).a * vA); }`,
  }));
  pts.frustumCulled = false;
  world.add(pts);

  const tmp = new THREE.Color(), dim = accent.clone().lerp(page, .25);
  function step(t) {
    const col = geo.attributes.color.array, sz = geo.attributes.aSize.array, al = geo.attributes.aAlpha.array;
    stars.forEach((s, i) => {
      const tw = Math.sin(t * .0007 + s.ph);
      if (s.big) {
        tmp.copy(s.up ? good : crit);
        // a down broker flickers unevenly; a healthy one just breathes
        const k = s.up ? .85 + .15 * tw : .45 + .35 * Math.sin(t * .004 + s.ph) * Math.sin(t * .0017 + s.ph * 2);
        sz[i] = s.up ? 2.6 : 2.3; al[i] = Math.max(.15, k);
      } else {
        tmp.copy(dim);
        sz[i] = .9 + .25 * tw; al[i] = .45 + .25 * tw;
      }
      tmp.toArray(col, i * 3);
    });
    for (const a of Object.values(geo.attributes)) a.needsUpdate = true;
  }

  function resize() {
    renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
    camera.aspect = canvas.clientWidth / canvas.clientHeight;
    camera.updateProjectionMatrix();
    scale.value = renderer.domElement.height * .5;
    step(0);
    renderer.render(scene, camera);
  }
  addEventListener('resize', resize);
  resize();

  let last = 0;
  function frame(t) {
    if (t - last < 40) return;                       // about 25 fps is plenty for a still sky
    last = t;
    step(t);
    world.rotation.y = Math.sin(t * .00005) * .12;
    camera.position.y = -scrollY * .012;
    renderer.render(scene, camera);
  }
  if (!still) renderer.setAnimationLoop(frame);
}
