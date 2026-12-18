const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
if (window.WebGLRenderingContext && !REDUCED) {
  try {
    const THREE = await import('https://unpkg.com/three@0.160.0/build/three.module.js');

    const fieldCanvas = document.getElementById('velocityField');
    const fRenderer = new THREE.WebGLRenderer({ canvas: fieldCanvas, antialias: false, alpha: true, powerPreference: 'low-power' });
    fRenderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    const fScene = new THREE.Scene();
    const fCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const fUniforms = {
      uTime:   { value: 0 },
      uEnergy: { value: 0.5 },
      uDark:   { value: document.documentElement.classList.contains('dark') ? 1.0 : 0.0 },
      uRes:    { value: new THREE.Vector2(1, 1) },
    };
    const fMat = new THREE.ShaderMaterial({
      uniforms: fUniforms, transparent: true, depthTest: false, depthWrite: false,
      vertexShader: `void main(){ gl_Position = vec4(position.xy, 0.0, 1.0); }`,
      fragmentShader: `
        precision mediump float;
        uniform float uTime; uniform float uEnergy; uniform float uDark; uniform vec2 uRes;
        float hash(vec2 p){ return fract(sin(dot(p, vec2(127.1,311.7))) * 43758.5453123); }
        float noise(vec2 p){
          vec2 i = floor(p); vec2 f = fract(p);
          float a = hash(i), b = hash(i + vec2(1.,0.)), c = hash(i + vec2(0.,1.)), d = hash(i + vec2(1.,1.));
          vec2 u = f*f*(3.-2.*f);
          return mix(mix(a,b,u.x), mix(c,d,u.x), u.y);
        }
        float fbm(vec2 p){ float v=0.; float a=.5; for(int i=0;i<3;i++){ v+=a*noise(p); p=p*2.03+17.31; a*=.5; } return v; }
        void main(){
          vec2 uv = gl_FragCoord.xy / uRes;
          float n = fbm(vec2(uv.x*2.4, uv.y*1.9) + uTime*0.03);
          float iso = abs(fract(n*9.0) - 0.5);
          float line = smoothstep(0.05, 0.0, iso);
          float spots = fbm(uv*6.0 + vec2(uTime*0.05, 0.));
          vec3 lightCol = mix(vec3(0.157,0.216,1.0), vec3(1.0,0.302,0.0), step(0.86, spots)*0.9);
          vec3 darkCol  = mix(vec3(0.66), vec3(0.92), step(0.86, spots)*0.9);
          vec3 col = mix(lightCol, darkCol, uDark);
          float a = line * (0.16 + 0.22*uEnergy) * (0.55 + 0.45*spots);
          gl_FragColor = vec4(col, a);
        }
      `,
    });
    fScene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), fMat));
    function fResize() {
      const r = fieldCanvas.parentElement.getBoundingClientRect();
      fRenderer.setSize(Math.max(r.width, 1), Math.max(r.height, 1), false);
      const db = fRenderer.getDrawingBufferSize(new THREE.Vector2());
      fUniforms.uRes.value.copy(db);
    }
    window.addEventListener('resize', fResize);
    if (window.ResizeObserver) new ResizeObserver(fResize).observe(fieldCanvas.parentElement);
    fResize();
    let fieldRaf = null, fieldHidden = false, fieldVisible = true, lastFieldT = 0, frameCount = 0;
    document.addEventListener('visibilitychange', () => {
      fieldHidden = document.hidden;
      if (!fieldHidden && fieldVisible && fieldRaf == null) fieldLoop();
    });
    // Pause when masthead scrolls offscreen and cap around 24fps to avoid unnecessary GPU work.
    new IntersectionObserver(entries => {
      fieldVisible = entries[entries.length - 1].isIntersecting;
      if (fieldVisible && !fieldHidden && fieldRaf == null) fieldLoop();
    }, { threshold: 0.04 }).observe(fieldCanvas.parentElement);
    function fieldLoop(now) {
      if (fieldHidden || !fieldVisible) { fieldRaf = null; return; }
      if (now == null) now = performance.now();
      if (now - lastFieldT < 40) { fieldRaf = requestAnimationFrame(fieldLoop); return; }
      lastFieldT = now;
      frameCount++;
      window.__fieldStats = { frames: frameCount, running: true };
      const stories = (window.__bbState ? window.__bbState.stories : null) || [];
      const vs = stories.filter(s => s.velocity_score != null).map(s => s.velocity_score);
      const mean = vs.length ? vs.reduce((a, b) => a + b, 0) / vs.length : 0.5;
      fUniforms.uTime.value = now / 1000;
      fUniforms.uDark.value = document.documentElement.classList.contains('dark') ? 1.0 : 0.0;
      fUniforms.uEnergy.value += (Math.min(mean / 120, 1) - fUniforms.uEnergy.value) * 0.02;
      fRenderer.render(fScene, fCam);
      fieldRaf = requestAnimationFrame(fieldLoop);
    }
    fieldLoop();

    const canvas = document.getElementById('themeFx');
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const uniforms = {
      uProgress: { value: 0 },
      uAccentColor: { value: new THREE.Color(0xf97316) },
      uResolution: { value: new THREE.Vector2(1, 1) },
      uButtonPos:  { value: new THREE.Vector2(0.5, 0.5) },
    };
    const material = new THREE.ShaderMaterial({
      uniforms, transparent: true, blending: THREE.NormalBlending, depthTest: false, depthWrite: false,
      vertexShader: `void main() { gl_Position = vec4(position.xy, 0.0, 1.0); }`,
      fragmentShader: `
        precision highp float;
        uniform float uProgress;
        uniform vec3  uAccentColor;
        uniform vec2  uResolution;
        uniform vec2  uButtonPos;
        float hash(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123); }
        float noise(vec2 p){
          vec2 i = floor(p); vec2 f = fract(p);
          float a = hash(i),             b = hash(i + vec2(1.0, 0.0));
          float c = hash(i + vec2(0.0, 1.0)), d = hash(i + vec2(1.0, 1.0));
          vec2 u = f * f * (3.0 - 2.0 * f);
          return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
        }
        float fbm(vec2 p){ float v=0.0; float a=0.5; for(int i=0;i<4;i++){ v += a*noise(p); p = p*2.03 + 17.31; a*=0.5; } return v; }
        void main(){
          vec2 uv = gl_FragCoord.xy / uResolution;
          float n = fbm(vec2(uv.x * (uResolution.x/uResolution.y), uv.y) * 3.5 + uProgress * 1.7);
          float dist = distance(gl_FragCoord.xy, uButtonPos);
          float wobble = (n - 0.5) * 90.0;
          float radius = uProgress * (length(uResolution) + 40.0);
          float d = dist - radius + wobble;
          float ring = exp(-(d * d) / 4050.0);
          float fade = 1.0 - smoothstep(0.72, 1.0, uProgress);
          float a = ring * fade * 0.9;
          vec3 col = mix(uAccentColor, vec3(1.0), 0.2 + 0.45 * n * ring);
          gl_FragColor = vec4(col, a * 0.85);
        }
      `,
    });
    scene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material));
    renderer.setClearColor(0x000000, 0);

    function resize() {
      const w = window.innerWidth, h = window.innerHeight;
      renderer.setSize(w, h, false);
      const db = renderer.getDrawingBufferSize(new THREE.Vector2());
      uniforms.uResolution.value.copy(db);
    }
    window.addEventListener('resize', resize);
    resize();

    function aimFromButton() {
      const btn = document.getElementById('themeToggle');
      const rect = btn ? btn.getBoundingClientRect() : { left: innerWidth/2, top: innerHeight/2, width: 0, height: 0 };
      const cx = rect.left + rect.width/2, cy = rect.top + rect.height/2;
      const dpr = window.devicePixelRatio || 1;
      uniforms.uButtonPos.value.set(cx * dpr, (innerHeight - cy) * dpr);
    }

    // fxToken invalidates superseded wave frames and timers across rapid clicks.
    let fxToken = 0, fxRaf = null, fxSafe = null, fxFade = null;
    function stopWave() {
      if (fxRaf) { cancelAnimationFrame(fxRaf); fxRaf = null; }
      if (fxSafe) { clearTimeout(fxSafe); fxSafe = null; }
      if (fxFade) { clearTimeout(fxFade); fxFade = null; }
    }

    window.themeFxPlay = function(targetDark) {
      stopWave();
      const token = ++fxToken;
      aimFromButton();
      uniforms.uAccentColor.value.setHex(targetDark === false ? 0xe13f00 : 0xff4d00);
      uniforms.uProgress.value = 0;
      const duration = 1800;
      const start = performance.now();
      const ease = t => 1 - Math.pow(1 - t, 3);
      function finish() {
        if (token !== fxToken) return;
        stopWave();
        fxFade = setTimeout(() => {
          fxFade = null;
          if (token !== fxToken) return;
          canvas.classList.remove('active');
        }, 140);
      }
      function frame(now) {
        if (token !== fxToken) return;
        const t = Math.min((now - start) / duration, 1);
        uniforms.uProgress.value = ease(t);
        renderer.render(scene, camera);
        if (t >= 1) finish();
        else fxRaf = requestAnimationFrame(frame);
      }
      canvas.classList.add('active');
      renderer.render(scene, camera);
      fxRaf = requestAnimationFrame(frame);
      fxSafe = setTimeout(finish, duration + 600);
    };

    window.themeFxDebug = {
      show(p) {
        aimFromButton();
        uniforms.uProgress.value = p;
        canvas.classList.add('active');
        renderer.render(scene, camera);
      },
      hide() { canvas.classList.remove('active'); },
    };

  } catch (err) {
    console.warn('Theme three.js effect unavailable:', err && err.message || err);
  }
}
