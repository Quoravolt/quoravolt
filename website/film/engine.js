// The picture engine: 3D type and sparks, a lit room, flat type, motion blur, bloom and light rays.
// In the flat layer, red is how bright something looks and green is how strongly it glows.
export const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
export const lerp = (a, b, t) => a + (b - a) * t;
export const E = {
  lin: (t) => t, in2: (t) => t * t, in3: (t) => t ** 3, in5: (t) => t ** 5,
  out3: (t) => 1 - (1 - t) ** 3, out5: (t) => 1 - (1 - t) ** 5,
  expo: (t) => (t >= 1 ? 1 : 1 - 2 ** (-10 * t)), inExpo: (t) => (t <= 0 ? 0 : 2 ** (10 * t - 10)),
  io: (t) => (t < .5 ? 8 * t ** 4 : 1 - (-2 * t + 2) ** 4 / 2),
  back: (t) => 1 + 2.2 * (t - 1) ** 3 + 1.2 * (t - 1) ** 2,
};
export const seg = (t, a, b, ease = E.lin) => ease(clamp((t - a) / (b - a)));
export const pulse = (t, at, fall = 5) => (t < at ? 0 : Math.exp(-(t - at) * fall));
export function random(seed) {
  return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
}
export const FLOATS = 11, FOCAL = 1300;
const MAX = 90000;

const QUAD = `#version 300 es
in vec2 a; out vec2 uv; void main(){ uv=a*.5+.5; gl_Position=vec4(a,0,1); }`;
const ROOM = `#version 300 es
precision highp float; in vec2 uv; out vec4 o;
uniform vec2 view; uniform vec4 beam, room; uniform float t, spread;
float h(vec2 p){ return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453); }
float n(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f); return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+1.),f.x),f.y); }
float fbm(vec2 p){ float s=0.,a=.5; for(int i=0;i<4;i++){ s+=a*n(p); p=p*2.03+7.; a*=.5; } return s; }
void main(){
  vec2 p=(uv-.5)*view; p.y=-p.y;
  float hw=beam.y*.5, dx=abs(p.x-beam.x);
  float core=smoothstep(hw+.9,hw-.9,dx)*min(1.,beam.y)*smoothstep(beam.z-1.,beam.z+1.,p.y)*smoothstep(beam.w+1.,beam.w-1.,p.y);
  float d=length(vec2(max(dx-hw,0.),max(p.y-beam.w,0.)+max(beam.z-p.y,0.)));
  float fog=.55+.9*fbm(p/330.+vec2(t*.10,-t*.05))*(.6+.8*fbm(p/120.-vec2(t*.16,0.)));
  float wall=(.34*exp(-d/110.)+.24*exp(-d/430.))*fog*room.z;
  float fl=0.;
  if(p.y>beam.w && room.y>0.){
    float q=p.y-beam.w, s=p.y/max(beam.w,1.), fx=abs(p.x-beam.x*s), w=hw*s+q*spread, soft=10.+q*.42;
    fl=smoothstep(w+soft,w-soft,fx)*(.62*exp(-q/210.)+.10)*(.8+.4*n(vec2(p.x/s/9.,p.y/3.)));
    fl+=.5*exp(-fx/(hw*s+5.+q*.12))*exp(-q/170.);
    fl*=room.y; wall*=mix(1.,.28,room.y);
  }
  o=vec4(core*room.x+(wall+fl)*(1.-core*min(1.,room.x)), core*room.w+fl*.16*room.w,0,1);
}`;
const TYPE_V = `#version 300 es
in vec2 a; in vec4 i0; in vec4 i1; in vec3 i2; out vec2 uv; out vec3 light; out float lod;
uniform vec2 view; uniform vec4 cam; uniform vec2 turn; uniform float focal, focus, aperture;
mat3 rx(float a){float c=cos(a),s=sin(a);return mat3(1,0,0,0,c,s,0,-s,c);} mat3 ry(float a){float c=cos(a),s=sin(a);return mat3(c,0,-s,0,1,0,s,0,c);} mat3 rz(float a){float c=cos(a),s=sin(a);return mat3(c,s,0,-s,c,0,0,0,1);}
void main(){
  vec3 q=vec3(a*.5*i0.w/.62,0.); q.x*=i2.z; q=rz(i1.z)*ry(i1.y)*rx(i1.x)*q+i0.xyz;
  q=rx(turn.x)*ry(turn.y)*(q-cam.xyz); q=rz(cam.w)*q;
  float z=q.z+focal; vec2 s=q.xy*focal/z;
  float g=i1.w; uv=(vec2(mod(g,16.),floor(g/16.))+vec2(a.x,a.y)*.5+.5)/vec2(16.,8.);
  lod=clamp(aperture*abs(z-focus)/max(z,60.),0.,4.5);
  light=vec3(i2.xy,1.)*smoothstep(20.,260.,z);
  gl_Position=z<20.?vec4(2,2,2,1):vec4(s.x/view.x*2.,-s.y/view.y*2.,0,1);
}`;
const TYPE_F = `#version 300 es
precision highp float; in vec2 uv; in vec3 light; in float lod; out vec4 o; uniform sampler2D atlas;
void main(){ float m=lod>.05?textureLod(atlas,uv,lod).r/(1.+lod*.35):texture(atlas,uv,-.6).r; o=vec4(light.x*m,light.y*m,0,0); }`;
const POST = { // name: fragment body
  over: `uniform sampler2D src; void main(){ vec4 c=texture(src,uv); o=vec4(c.rg,0,c.a); }`,
  gather: `uniform sampler2D src; uniform float k; void main(){ vec4 c=max(texture(src,uv),0.); o=vec4(c.rg*c.rg*k,0,1); }`,
  down: `uniform sampler2D src; uniform vec2 px; void main(){ float s=0.; for(int x=-1;x<=2;x++)for(int y=-1;y<=2;y++) s+=texture(src,uv+(vec2(x,y)-.5)*px).g; o=vec4(0,s/16.,0,1); }`,
  up: `uniform sampler2D src; uniform vec2 px; uniform float k; void main(){ float s=0.; for(int x=-1;x<=1;x++)for(int y=-1;y<=1;y++) s+=texture(src,uv+vec2(x,y)*px).g*float((2-abs(x))*(2-abs(y))); o=vec4(0,s/16.*k,0,1); }`,
  rays: `uniform sampler2D src; uniform vec2 at; void main(){ float s=0.,w=1.; vec2 p=uv, d=(at-uv)/56.*.92; for(int i=0;i<56;i++){ s+=texture(src,p).g*w; p+=d; w*=.968; } o=vec4(0,s/56.,0,1); }`,
  final: `uniform sampler2D src, bloom, rays; uniform float glow, ray, seed, split, fade; uniform vec2 view;
    float h(vec2 p){ p=fract(p*vec2(.1031,.1030)+seed); p+=dot(p,p.yx+33.33); return fract((p.x+p.y)*p.x); }
    void main(){ vec2 c=uv-.5; vec2 s=c*split; vec3 l=vec3(texture(src,uv+s).r,texture(src,uv).r,texture(src,uv-s).r);
      float b=texture(bloom,uv).g*glow+texture(rays,uv).g*ray; vec3 tint=vec3(.82,.89,1.);
      vec3 x=1.-(1.-min(l,1.))*exp(-b*tint); x*=1.-dot(c,c)*.35*(1.-min(l.g,1.)); x=sqrt(x)*fade;
      float g=h(gl_FragCoord.xy)+h(gl_FragCoord.yx+17.)-1.; o=vec4(x+g*.011,1); }`,
};

export async function engine(canvas, W, H, k) {
  canvas.width = W; canvas.height = H;
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, preserveDrawingBuffer: true, powerPreference: "high-performance" });
  gl.getExtension("EXT_color_buffer_float"); gl.getExtension("OES_texture_float_linear");
  const flat = new OffscreenCanvas(W, H), c = flat.getContext("2d");
  const VW = W / k, VH = H / k;

  const build = (vs, fs) => {
    const p = gl.createProgram();
    for (const [type, code] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type); gl.shaderSource(s, code); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    ["a", "i0", "i1", "i2"].forEach((name, i) => gl.bindAttribLocation(p, i, name));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    const at = {}; for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) { const n = gl.getActiveUniform(p, i).name; at[n] = gl.getUniformLocation(p, n); }
    return { p, at };
  };
  const room = build(QUAD, ROOM), type = build(TYPE_V, TYPE_F);
  const post = Object.fromEntries(Object.entries(POST).map(([n, body]) => [n, build(QUAD, `#version 300 es\nprecision highp float; in vec2 uv; out vec4 o; ${body}`)]));

  const quad = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, quad); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const plain = gl.createVertexArray(); gl.bindVertexArray(plain); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const many = gl.createVertexArray(); gl.bindVertexArray(many); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const data = new Float32Array(MAX * FLOATS), store = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, store); gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  [[1, 4, 0], [2, 4, 4], [3, 3, 8]].forEach(([i, size, off]) => { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, size, gl.FLOAT, false, FLOATS * 4, off * 4); gl.vertexAttribDivisor(i, 1); });

  const texture = (w, h, half = true) => { const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t); if (w) gl.texImage2D(gl.TEXTURE_2D, 0, half ? gl.RGBA16F : gl.RGBA, w, h, 0, gl.RGBA, half ? gl.HALF_FLOAT : gl.UNSIGNED_BYTE, null); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); return t; };
  const target = (w, h) => { const t = texture(w, h), f = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, f); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0); return { t, f, w, h }; };
  const scene = target(W, H), sum = target(W, H), rays = target(W >> 2, H >> 2), layer = texture(W, H, false);
  const chain = []; for (let i = 1; i < 8; i++) chain.push(target(Math.max(2, W >> i), Math.max(2, H >> i)));

  // Letters for the 3D type, plus a soft dot (127).
  const cell = 128, sheet = new OffscreenCanvas(cell * 16, cell * 8), s = sheet.getContext("2d");
  s.fillStyle = "#000"; s.fillRect(0, 0, sheet.width, sheet.height); s.fillStyle = "#fff"; s.textAlign = "center"; s.textBaseline = "alphabetic"; s.font = `600 ${cell * .62}px "Cascadia Mono"`;
  for (let i = 33; i < 127; i++) s.fillText(String.fromCharCode(i), (i % 16 + .5) * cell, (Math.floor(i / 16) + .69) * cell);
  { const x = 15.5 * cell, y = 7.5 * cell, g = s.createRadialGradient(x, y, 0, x, y, cell * .3); g.addColorStop(0, "#fff"); g.addColorStop(.35, "#fff"); g.addColorStop(1, "#000"); s.fillStyle = g; s.fillRect(15 * cell, 7 * cell, cell, cell); }
  const atlas = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, atlas); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, sheet); gl.generateMipmap(gl.TEXTURE_2D); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);

  let count = 0;
  const bind = (unit, t, at) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, t); gl.uniform1i(at, unit); };
  const pass = (name, to, set, w = W, h = H) => { const p = post[name]; gl.bindFramebuffer(gl.FRAMEBUFFER, to ? to.f : null); gl.viewport(0, 0, to ? to.w : w, to ? to.h : h); gl.useProgram(p.p); gl.bindVertexArray(plain); set(p.at); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); };

  const stage = {
    c, VW, VH, k,
    // One letter or spark in space.
    put(x, y, z, size, glyph, lum, glow, ax = 0, ay = 0, az = 0, wide = 1) {
      if (count >= MAX || lum + glow < .004) return;
      const o = count++ * FLOATS; data[o] = x; data[o + 1] = y; data[o + 2] = z; data[o + 3] = size; data[o + 4] = ax; data[o + 5] = ay; data[o + 6] = az; data[o + 7] = glyph; data[o + 8] = lum; data[o + 9] = glow; data[o + 10] = wide;
    },
    // A line of type in space, from its left end, turned about its own start.
    line(text, x, y, z, size, lum, glow, ay = 0, az = 0) {
      const step = size * .586, ux = Math.cos(ay) * Math.cos(az), uy = Math.cos(ay) * Math.sin(az), uz = -Math.sin(ay);
      for (let i = 0; i < text.length; i++) { const g = text.charCodeAt(i); if (g > 32) { const d = step * (i + .5); stage.put(x + ux * d, y + uy * d, z + uz * d, size, g, lum, glow, 0, ay, az); } }
    },
    mirror(floor, dim) { const n = count; for (let i = 0; i < n && count < MAX; i++) { const o = i * FLOATS, y = data[o + 1]; if (y < floor) stage.put(data[o], 2 * floor - y, data[o + 2], data[o + 3], data[o + 7], data[o + 8] * dim, data[o + 9] * dim, -data[o + 4], data[o + 5], -data[o + 6], data[o + 10]); } },
  };

  const defaults = () => ({ beam: [0, 0, -VH, VH], room: [0, 0, 0, 0], spread: .5, cam: [0, 0, 0, 0], turn: [0, 0], focus: FOCAL, aperture: 0, glow: 1, ray: 0, rayAt: [0, 0], split: 0, fade: 1, shake: [0, 0] });

  return {
    stage,
    frame(time, fps, draw, samples, shutter = .55) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, sum.f); gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
      let look;
      for (let i = 0; i < samples; i++) {
        const t = time + (i / samples) * shutter / fps;
        count = 0; look = defaults();
        c.setTransform(1, 0, 0, 1, 0, 0); c.globalAlpha = 1; c.globalCompositeOperation = "source-over"; c.clearRect(0, 0, W, H);
        c.setTransform(k, 0, 0, k, W / 2, H / 2);
        draw(t, look);
        gl.disable(gl.BLEND);
        gl.bindFramebuffer(gl.FRAMEBUFFER, scene.f); gl.viewport(0, 0, W, H); gl.useProgram(room.p); gl.bindVertexArray(plain);
        gl.uniform2f(room.at.view, VW, VH); gl.uniform4fv(room.at.beam, look.beam); gl.uniform4fv(room.at.room, look.room); gl.uniform1f(room.at.t, t); gl.uniform1f(room.at.spread, look.spread);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        gl.enable(gl.BLEND);
        if (count) {
          gl.blendFunc(gl.ONE, gl.ONE); gl.useProgram(type.p); gl.bindVertexArray(many); gl.bindBuffer(gl.ARRAY_BUFFER, store); gl.bufferSubData(gl.ARRAY_BUFFER, 0, data, 0, count * FLOATS);
          gl.uniform2f(type.at.view, VW, VH); gl.uniform4fv(type.at.cam, look.cam); gl.uniform2fv(type.at.turn, look.turn); gl.uniform1f(type.at.focal, FOCAL); gl.uniform1f(type.at.focus, look.focus); gl.uniform1f(type.at.aperture, look.aperture); bind(0, atlas, type.at.atlas);
          gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count);
        }
        gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, layer); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
        gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, flat);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); pass("over", scene, (at) => bind(0, layer, at.src));
        gl.blendFunc(gl.ONE, gl.ONE); pass("gather", sum, (at) => { bind(0, scene.t, at.src); gl.uniform1f(at.k, 1 / samples); });
      }
      gl.disable(gl.BLEND);
      let from = sum;
      for (const to of chain) { pass("down", to, (at) => { bind(0, from.t, at.src); gl.uniform2f(at.px, 1 / from.w, 1 / from.h); }); from = to; }
      pass("rays", rays, (at) => { bind(0, chain[1].t, at.src); gl.uniform2f(at.at, look.rayAt[0] / VW + .5, .5 - look.rayAt[1] / VH); });
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
      for (let i = chain.length - 1; i > 0; i--) pass("up", chain[i - 1], (at) => { bind(0, chain[i].t, at.src); gl.uniform2f(at.px, 1 / chain[i].w, 1 / chain[i].h); gl.uniform1f(at.k, 1.05); });
      gl.disable(gl.BLEND);
      pass("final", null, (at) => { bind(0, sum.t, at.src); bind(1, chain[0].t, at.bloom); bind(2, rays.t, at.rays); gl.uniform1f(at.glow, look.glow * .3); gl.uniform1f(at.ray, look.ray); gl.uniform1f(at.seed, (time * 7.13) % 1); gl.uniform1f(at.split, look.split); gl.uniform1f(at.fade, look.fade); });
    },
    read() { if (gl.isContextLost()) throw new Error("Chrome lost the graphics card."); const px = new Uint8Array(W * H * 4); gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, px); return px; },
  };
}
