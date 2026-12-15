// Page background: a living mesh network. Soft colour glows drift behind it, nodes
// breathe, links fade with distance, and every packet that lands makes its node
// flash and send out a radio ripple. Decoration only: it never takes clicks, stops
// when the tab is hidden, and holds still for people who ask for less motion.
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
  style.textContent = 'html{overflow-x:clip}.panel,.event-log,.load-tile,#broker-select,.cal-nav button{background:color-mix(in srgb,var(--surf) 84%,transparent)!important}';
  document.head.append(style);

  const accent = new THREE.Color(css('--accent', '#066fd1'));
  const good = new THREE.Color(css('--ok', '#2fb344'));
  const warn = new THREE.Color(css('--warn', '#f76707'));
  const page = new THREE.Color(css('--bg', '#f8f9fb'));
  const trouble = /Gangguan|Down/i.test(document.querySelector('.banner:not(.info)')?.textContent || '')
    && !!document.querySelector('.banner:not(.info) .banner-icon');
  // the whole backdrop leans toward the current severity: calm blue-green, amber when partly down, red in an outage
  const crit = new THREE.Color(css('--crit', '#d63939'));
  const outage = !!document.querySelector('.banner.crit');
  const tone = outage ? crit : trouble ? warn : good;
  const pulse = accent;   // blue only: red and orange stay reserved for status
  const base = accent;

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(55, 1, 1, 200);
  camera.position.z = 42;
  const world = new THREE.Group();

  // ---- glow: three soft colour pools drifting slowly, behind everything -----
  const glow = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({
    transparent: true, depthTest: false, depthWrite: false,
    uniforms: {uTime: {value: 0}, uAspect: {value: 1}, uScroll: {value: 0},
      cA: {value: base}, cB: {value: pulse}, uStrength: {value: .12}},
    vertexShader: 'varying vec2 vUv; void main(){ vUv = position.xy * .5 + .5; gl_Position = vec4(position.xy, .999, 1.); }',
    fragmentShader: `
      varying vec2 vUv; uniform float uTime, uAspect, uScroll, uStrength; uniform vec3 cA, cB;
      float pool(vec2 c, float r){ vec2 d = (vUv - c) * vec2(uAspect, 1.); return exp(-dot(d, d) / (r * r)); }
      void main(){
        float y = uScroll * .00025;
        float a = pool(vec2(.2 + .12 * sin(uTime * .11), .8 + .08 * cos(uTime * .09) + y), .55);
        float b = pool(vec2(.8 + .1 * cos(uTime * .08), .3 + .1 * sin(uTime * .13) + y * .6), .6);
        float c = pool(vec2(.5 + .2 * sin(uTime * .06 + 2.), .55 + .12 * cos(uTime * .1) + y * .8), .5);
        float k = a + b + c;
        gl_FragColor = vec4(mix(cA, cB, clamp((b + .4 * c) / (k + .001), 0., 1.)), clamp(k, 0., 1.) * uStrength);
      }`,
  }));
  glow.frustumCulled = false;
  glow.renderOrder = -10;
  scene.add(glow, world);

  // ---- sprites: dots and rings, each with its own size and opacity ---------
  const tex = draw => {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    draw(c.getContext('2d'));
    return new THREE.CanvasTexture(c);
  };
  const dot = tex(g => {
    const f = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    f.addColorStop(0, '#fff'); f.addColorStop(.35, '#fff'); f.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = f; g.fillRect(0, 0, 64, 64);
  });
  const ring = tex(g => {
    const f = g.createRadialGradient(32, 32, 14, 32, 32, 32);
    f.addColorStop(0, 'rgba(255,255,255,0)'); f.addColorStop(.62, 'rgba(255,255,255,1)'); f.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = f; g.fillRect(0, 0, 64, 64);
  });
  const scale = {value: 400};
  const sprites = (count, map, color, opacity) => {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(count * 3), 3));
    g.setAttribute('aSize', new THREE.BufferAttribute(new Float32Array(count), 1));
    g.setAttribute('aAlpha', new THREE.BufferAttribute(new Float32Array(count), 1));
    const m = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false,
      uniforms: {map: {value: map}, color: {value: color}, uOpacity: {value: opacity}, uScale: scale},
      vertexShader: `attribute float aSize; attribute float aAlpha; varying float vA; uniform float uScale;
        void main(){ vA = aAlpha; vec4 mv = modelViewMatrix * vec4(position, 1.);
          gl_PointSize = aSize * uScale / -mv.z; gl_Position = projectionMatrix * mv; }`,
      fragmentShader: `uniform sampler2D map; uniform vec3 color; uniform float uOpacity; varying float vA;
        void main(){ gl_FragColor = vec4(color, texture2D(map, gl_PointCoord).a * vA * uOpacity); }`,
    });
    const pts = new THREE.Points(g, m);
    pts.frustumCulled = false;
    world.add(pts);
    return g;
  };

  const N = innerWidth < 600 ? 80 : 150, REACH = 13, MAX_LINES = N * 6, PACKETS = 18, TAIL = 5, RIPPLES = 12;
  const size = {x: 34, y: 46, z: 9};
  const nodes = Array.from({length: N}, () => ({
    p: new THREE.Vector3((Math.random() - .5) * size.x * 2, (Math.random() - .5) * size.y * 2, (Math.random() - .5) * size.z * 2),
    v: new THREE.Vector3(Math.random() - .5, Math.random() - .5, Math.random() - .5).multiplyScalar(.022),
    near: [], phase: Math.random() * 6.28, big: Math.random() < .12, flash: 0,
  }));

  const nodeGeo = sprites(N, dot, base, 1);
  const rippleGeo = sprites(RIPPLES, ring, pulse, 1);
  const ripples = Array.from({length: RIPPLES}, () => ({n: 0, age: 1}));

  // links: brightest when the nodes are close, fading into the page colour with distance
  const lineGeo = new THREE.BufferGeometry();
  lineGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(MAX_LINES * 6), 3));
  lineGeo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(MAX_LINES * 6), 3));
  world.add(new THREE.LineSegments(lineGeo, new THREE.LineBasicMaterial({vertexColors: true, transparent: true, opacity: .55})));

  // each packet is a bright head with a fading tail
  const tails = Array.from({length: TAIL}, (_, i) => {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(PACKETS * 3), 3));
    world.add(new THREE.Points(g, new THREE.PointsMaterial({
      map: dot, color: pulse, size: 1.2 - i * .17,
      transparent: true, opacity: .5 - i * .09, depthWrite: false})));
    return g;
  });
  const packets = Array.from({length: PACKETS}, () => ({from: 0, to: Math.random() * N | 0, k: Math.random()}));
  let nextRipple = 0;
  const arrive = p => {
    nodes[p.to].flash = 1;
    if (Math.random() < .55) ripples[nextRipple++ % RIPPLES] = {n: p.to, age: 0};
  };
  const hop = p => {
    p.from = p.to;
    const near = nodes[p.from].near;
    p.to = near.length ? near[Math.random() * near.length | 0] : Math.random() * N | 0;
    if (!near.length) p.from = p.to;
  };

  const at = new THREE.Vector3(), tint = new THREE.Color();
  function step(dt, t) {
    const pos = nodeGeo.attributes.position.array, size_ = nodeGeo.attributes.aSize.array, alpha = nodeGeo.attributes.aAlpha.array;
    const line = lineGeo.attributes.position.array, col = lineGeo.attributes.color.array;
    let n = 0;
    nodes.forEach((a, i) => {
      a.p.addScaledVector(a.v, dt);
      for (const k of ['x', 'y', 'z']) if (Math.abs(a.p[k]) > size[k]) a.v[k] = -Math.sign(a.p[k]) * Math.abs(a.v[k]);
      a.p.toArray(pos, i * 3);
      a.near.length = 0;
      a.flash = Math.max(0, a.flash - dt * .03);
      const breathe = Math.sin(t * .0011 + a.phase);
      size_[i] = (a.big ? 1.25 : .8) * (1 + .18 * breathe) + a.flash * 1.4;
      alpha[i] = Math.min(1, (a.big ? .65 : .45) + .12 * breathe + a.flash * .5);
    });
    for (let i = 0; i < N; i++) {
      for (let j = i + 1; j < N && n < MAX_LINES; j++) {
        const d2 = nodes[i].p.distanceToSquared(nodes[j].p);
        if (d2 > REACH * REACH) continue;
        nodes[i].near.push(j); nodes[j].near.push(i);
        tint.copy(page).lerp(base, Math.pow(1 - Math.sqrt(d2) / REACH, 1.4) * .85);
        nodes[i].p.toArray(line, n * 6); nodes[j].p.toArray(line, n * 6 + 3);
        tint.toArray(col, n * 6); tint.toArray(col, n * 6 + 3);
        n++;
      }
    }
    lineGeo.setDrawRange(0, n * 2);

    packets.forEach((p, i) => {
      p.k += dt * .009;
      if (p.k >= 1) { arrive(p); p.k = 0; hop(p); }
      tails.forEach((g, tl) => {
        at.lerpVectors(nodes[p.from].p, nodes[p.to].p, Math.max(0, p.k - tl * .045));
        at.toArray(g.attributes.position.array, i * 3);
      });
    });

    const rp = rippleGeo.attributes.position.array, rs = rippleGeo.attributes.aSize.array, ra = rippleGeo.attributes.aAlpha.array;
    ripples.forEach((r, i) => {
      r.age = Math.min(1, r.age + dt * .012);
      nodes[r.n].p.toArray(rp, i * 3);
      rs[i] = 1.5 + r.age * 13;
      ra[i] = Math.pow(1 - r.age, 2) * .75;
    });

    for (const g of [nodeGeo, rippleGeo, lineGeo, ...tails])
      for (const a of Object.values(g.attributes)) a.needsUpdate = true;
  }

  let px = 0, py = 0, last = 0;
  addEventListener('pointermove', e => { px = e.clientX / innerWidth - .5; py = e.clientY / innerHeight - .5; }, {passive: true});

  function frame(t) {
    if (t - last < 30) return;                          // about 30 fps is enough for a backdrop
    const dt = Math.min(4, (t - last) / 16.7);
    last = t;
    step(dt, t);
    world.rotation.y = Math.sin(t * .00006) * .5 + px * .25;
    world.rotation.x = py * .12;
    camera.position.y = -scrollY * .006;                // gentle parallax while scrolling
    glow.material.uniforms.uTime.value = t * .001;
    glow.material.uniforms.uScroll.value = scrollY;
    renderer.render(scene, camera);
  }

  function resize() {
    renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
    camera.aspect = canvas.clientWidth / canvas.clientHeight;
    camera.updateProjectionMatrix();
    scale.value = renderer.domElement.height * .5;
    glow.material.uniforms.uAspect.value = camera.aspect;
    renderer.render(scene, camera);
  }
  addEventListener('resize', resize);
  resize();
  step(1, 0);
  if (still) renderer.render(scene, camera);
  else renderer.setAnimationLoop(frame);                // the browser pauses this on hidden tabs
}
