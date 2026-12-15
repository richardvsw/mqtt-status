// Effects the three views share. Each returns {tick(t)} and takes no clicks.
const inert = o => { o.raycast = () => {}; return o; };

function glow(THREE) {
  const c = document.createElement('canvas');
  c.width = c.height = 64;
  const g = c.getContext('2d');
  const fade = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  fade.addColorStop(0, '#fff');
  fade.addColorStop(.3, '#fff');
  fade.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = fade;
  g.fillRect(0, 0, 64, 64);
  return new THREE.CanvasTexture(c);
}

// a circular floor grid with a radar sweep going round it
export function radar(THREE, parent, radius, colour, y = -.25) {
  const group = new THREE.Group();
  group.position.y = y;
  const line = new THREE.LineBasicMaterial({color: colour, transparent: true, opacity: .2});
  const circle = r => new THREE.BufferGeometry().setFromPoints(Array.from({length: 97}, (_, i) =>
    new THREE.Vector3(Math.cos(i / 96 * Math.PI * 2) * r, 0, Math.sin(i / 96 * Math.PI * 2) * r)));
  for (const k of [.25, .5, .75, 1]) group.add(inert(new THREE.Line(circle(radius * k), line)));
  for (let i = 0; i < 12; i++) {
    const a = i / 12 * Math.PI * 2;
    group.add(inert(new THREE.Line(new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(), new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius)]), line)));
  }
  const sweep = new THREE.Group();
  for (let i = 0; i < 10; i++) {                        // fading wedges make the tail
    const wedge = inert(new THREE.Mesh(new THREE.CircleGeometry(radius, 6, i * .07, .07),
      new THREE.MeshBasicMaterial({color: colour, transparent: true, opacity: .17 * (1 - i / 10), side: THREE.DoubleSide, depthWrite: false})));
    wedge.rotation.x = -Math.PI / 2;
    sweep.add(wedge);
  }
  group.add(sweep);
  parent.add(group);
  return {group, tick: t => { sweep.rotation.y = t * .0009; }};
}

// glowing specks rising from a spot (or a box around it)
export function sparks(THREE, parent, {count = 40, colour = '#2fb344', spread = [1, 1], height = 3, size = .18, speed = 1} = {}) {
  const pos = new Float32Array(count * 3);
  const seed = Array.from({length: count}, () => [Math.random() - .5, Math.random(), Math.random() - .5, .5 + Math.random()]);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const points = inert(new THREE.Points(geometry, new THREE.PointsMaterial({
    map: glow(THREE), color: colour, size, transparent: true, opacity: .85, depthWrite: false})));
  points.frustumCulled = false;
  parent.add(points);
  return {points, tick: t => {
    seed.forEach(([x, k, z, v], i) => {
      const up = (k + t * .00018 * v * speed) % 1;
      pos[i * 3] = x * spread[0] * 2 + Math.sin(t * .001 + i) * .08;
      pos[i * 3 + 1] = up * height;
      pos[i * 3 + 2] = z * spread[1] * 2;
    });
    geometry.attributes.position.needsUpdate = true;
  }};
}

// a packet with a tail, travelling from a to b
export function comet(THREE, parent, size = .42, tail = 6) {
  const map = glow(THREE);
  const bits = Array.from({length: tail}, (_, i) => {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({map, transparent: true, opacity: 1 - i / tail, depthWrite: false}));
    s.scale.setScalar(size * (1 - i / (tail * 1.4)));
    inert(s);
    parent.add(s);
    return s;
  });
  return {
    colour: c => bits.forEach(s => s.material.color.set(c)),
    set(a, b, p, lift = 0, show = true) {
      bits.forEach((s, i) => {
        const k = p - i * .035;
        s.visible = show && k >= 0 && k <= 1;
        s.position.lerpVectors(a, b, Math.min(1, Math.max(0, k)));
        s.position.y += Math.sin(Math.min(1, Math.max(0, k)) * Math.PI) * lift;
      });
    },
  };
}
