// What every 3D view here needs: a panel above the content, a camera that keeps
// the whole scene in frame, drag to rotate, tap to pick, and no work off screen.
export const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
export const css = (name, fallback) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

export async function stage({before, height, hint, elevation = .65, sway = 0, yaw = 0}) {
  const THREE = await import('https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.min.js');
  const renderer = new THREE.WebGLRenderer({antialias: true, alpha: true});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));

  const box = document.createElement('div');
  box.className = 'view3d';
  box.style.cssText = 'position:relative;left:50%;transform:translateX(-50%);width:min(100vw,920px);margin:0 0 .4rem';
  const head = document.createElement('div');
  head.style.cssText = 'padding:.6rem .8rem 0;font-size:.82rem;color:var(--text);text-align:center';
  const area = document.createElement('div');
  area.style.height = height;
  area.style.maskImage = area.style.webkitMaskImage = 'radial-gradient(ellipse 74% 68% at 50% 50%,#000 64%,transparent 100%)';
  const note = document.createElement('div');
  note.style.cssText = 'padding:.45rem .8rem .65rem;font-size:.76rem;color:var(--muted);text-align:center';
  note.textContent = hint;
  const canvas = renderer.domElement;
  canvas.style.cssText = 'display:block;touch-action:pan-y;cursor:pointer';
  area.append(canvas);
  box.append(head, area, note);
  before.before(box);

  const scene = new THREE.Scene(), spin = new THREE.Group();
  const camera = new THREE.PerspectiveCamera(36, 1, .1, 200);
  scene.add(spin, new THREE.HemisphereLight(0xffffff, 0x7a8599, 2.1));
  const sun = new THREE.DirectionalLight(0xffffff, 1.3);
  sun.position.set(4, 9, 6);
  scene.add(sun);

  let angle = yaw, drag = null, moved = 0, seen = true, last = 0;
  let fit = {w: 6, h: 3, look: 0};   // half width and half height to keep visible
  const view = {THREE, scene, spin, camera, box, head, note, hint, onFrame: null, onPick: null};

  view.frameAll = next => { fit = {...fit, ...next}; size(); };

  function draw(t) {
    spin.rotation.y = angle + (still || !sway ? 0 : Math.sin(t * .00025) * sway);
    view.onFrame?.(t);
    renderer.render(scene, camera);
  }

  function size() {
    const w = area.clientWidth, h = area.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h);
    camera.aspect = w / h;
    const tan = Math.tan(camera.fov * Math.PI / 360);
    const d = Math.max(fit.w / (tan * camera.aspect), fit.h / tan) + fit.w * .18;
    camera.position.set(0, fit.look + d * Math.sin(elevation), d * Math.cos(elevation));
    camera.lookAt(0, fit.look, 0);
    camera.updateProjectionMatrix();
    draw(performance.now());
  }

  const ray = new THREE.Raycaster();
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
    let o = ray.intersectObjects(spin.children, true).find(h => h.object.visible && !h.object.isSprite)?.object;
    while (o && !o.userData.pick) o = o.parent;
    view.onPick?.(o?.userData.pick || null);
    draw(performance.now());
  });

  view.label = (width = 2.2) => {
    const c = document.createElement('canvas');
    c.width = 320; c.height = 112;
    const tex = new THREE.CanvasTexture(c);
    tex.colorSpace = THREE.SRGBColorSpace;
    const s = new THREE.Sprite(new THREE.SpriteMaterial({map: tex, depthTest: false, transparent: true}));
    s.scale.set(width, width * 112 / 320, 1);
    s.renderOrder = 10;
    s.userData.write = (title, sub = '', colour) => {
      const g = c.getContext('2d');
      g.clearRect(0, 0, 320, 112);
      g.textAlign = 'center';
      g.lineJoin = 'round';
      g.lineWidth = 9;                                  // outline keeps text readable over shapes
      g.strokeStyle = css('--surf', '#fff');
      g.font = '700 46px system-ui';
      g.strokeText(title, 160, 48);
      g.fillStyle = css('--text', '#222');
      g.fillText(title, 160, 48);
      g.font = '600 34px system-ui';
      g.strokeText(sub, 160, 94);
      g.fillStyle = colour || css('--muted', '#777');
      g.fillText(sub, 160, 94);
      tex.needsUpdate = true;
    };
    return s;
  };

  new ResizeObserver(size).observe(box);
  new IntersectionObserver(([x]) => { seen = x.isIntersecting; }).observe(box);
  renderer.setAnimationLoop(t => {
    if (!seen) return;
    if (!still && drag == null) angle += Math.min(50, t - last) * (view.turn || 0);
    last = t;
    draw(t);
  });
  return view;
}
