const CODE_URL = "https://github.com/pram1t/Leto-the-Multilingual-Computer-Use";

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const $ = (selector) => document.querySelector(selector);
const clamp = (v, a = 0, b = 1) => Math.min(Math.max(v, a), b);
const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a)); return t * t * (3 - 2 * t); };
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

/* ---- The forest: four pictures, dissolved through an ordered dither, lit where you look ---- */

const SCENES = ["art/1-arrival.webp", "art/2-hunt.webp", "art/3-flight.webp", "art/4-silence.webp"];
const FOCUS = [[0.8, 1], [0.48, 1], [0.52, 1], [0.5, 1]]; // what a narrow screen keeps
const GROUND = [0.915, 0.91, 0.955, 0.935]; // the pictures fade to black below this, so it stays off screen
const SIDE = 0.018; // and the same at their sides
const FIREFLIES = [6, 3, 1, 0];
const EYES = [0.604, 0.455];
/* Everything green in each picture: centre and size, as shares of it. Near these the light turns to blood. */
const PREY = [
  [[0.211, 0.858, 0.035, 0.04]],
  [[0.857, 0.762, 0.03, 0.05], [0.46, 0.8, 0.04, 0.1], [0.5, 0.68, 0.035, 0.065], [0.535, 0.58, 0.035, 0.055], [0.572, 0.525, 0.03, 0.035]],
  [[0.602, 0.872, 0.036, 0.036], [0.525, 0.885, 0.05, 0.018]],
  [[0.498, 0.867, 0.045, 0.045]],
];
const END = [0.45, 0.95]; // through the last stretch, where the bow scene dissolves into the nest

const VERTEX = `#version 300 es
in vec2 p; void main() { gl_Position = vec4(p, 0., 1.); }`;
const FRAGMENT = `#version 300 es
precision highp float;
uniform sampler2D uA, uB;
uniform vec4 uRectA, uRectB;   // where each picture lies on screen: x, y, width, height
uniform vec4 uWords;           // the hero's small text: kept dark so it can be read
uniform vec2 uView, uLook;
uniform float uMix, uCell, uTime, uDim, uLight, uEyes;
uniform vec2 uEyeAt;
uniform vec3 uFly[6];
uniform vec2 uShift;           // how far the nearest things have moved
uniform float uBlood;
out vec4 color;

float bayer2(vec2 a) { a = floor(a); return fract(a.x / 2. + a.y * a.y * .75); }
float bayer(vec2 a) { return bayer2(a * .25) * .0625 + bayer2(a * .5) * .25 + bayer2(a); }

vec3 picture(sampler2D t, vec4 r, vec2 p) {
  vec2 uv = (p - r.xy) / r.zw;
  if (uv.x < 0. || uv.x > 1. || uv.y < 0. || uv.y > 1.) return vec3(.021, .006, .023);
  vec2 size = vec2(textureSize(t, 0));
  float k = r.z / size.x;
  if (k > 1.) {               // keeps the pixels hard when enlarged
    vec2 x = uv * size, c = fract(x) - .5;
    float o = .5 - .5 / k;
    uv = (floor(x) + (c - clamp(c, -o, o)) * k + .5) / size;
  }
  return texture(t, uv).rgb;
}
vec2 depth(vec2 p) {           // what is near moves more than what is far
  vec2 v = p / uView;
  return p - uShift * min(smoothstep(.35, .98, v.y) + .7 * pow(abs(v.x - .5) * 2., 3.), 1.);
}
float box(vec2 a, vec2 b, float s) { vec2 d = abs(a - b); return step(max(d.x, d.y), s); }

void main() {
  vec2 p = vec2(gl_FragCoord.x, uView.y - gl_FragCoord.y);
  vec2 cell = floor(p / uCell), at = (cell + .5) * uCell;
  float d = bayer(cell);

  float edge = uMix * 1.5 - .25 + (at.y / uView.y - .5) * .5;   // the ground changes first
  vec2 q = depth(p);
  vec3 c = d < edge ? picture(uB, uRectB, q) : picture(uA, uRectA, q);

  float near = exp(-dot(at - uLook, at - uLook) / (uView.y * uView.y * .035));
  float lit = floor(near * 4. + d) / 4.;                         // light falls off in dither, not in a blur
  c *= uDim * (1. + lit * uLight * 2.4);
  c *= mix(vec3(1.), vec3(1.55, .38, .5), lit * uBlood);
  c += lit * uLight * mix(vec3(.022, .009, .034), vec3(.1, .006, .016), uBlood);

  vec2 gap = max(abs(p - uWords.xy) - uWords.zw, 0.);
  c *= mix(.22, 1., smoothstep(0., uView.y * .11, length(gap)));

  for (int i = 0; i < 6; i++) c = mix(c, vec3(.89, .21, .27), box(at, uFly[i].xy, uCell * .9) * uFly[i].z);

  float shy = uEyes * (1. - smoothstep(.12, .4, near));          // they close when you look at them
  shy *= step(.035, fract(uTime * .17));
  c = mix(c, vec3(.89, .21, .27), step(.5, shy) * (box(at, uEyeAt, uCell * .6) + box(at, uEyeAt + vec2(uCell * 5., 0.), uCell * .6)));

  color = vec4(c, 1.);
}`;

const stage = $(".stage"), canvas = $("#forest");
const words = $(".arrival .lead");
const gaps = [...document.querySelectorAll("[data-gap]")], shot = $("#shot");
const contents = [$("#hunt"), $("#flight"), $("#silence")];
const birdMark = $(".chase-bird"), hunterMark = $(".chase-hunter"), top = $(".top");
let marks = {};

function measure() {
  const y = (el) => el.getBoundingClientRect().top + scrollY;
  const high = innerHeight;
  marks = {
    gaps: gaps.map((g) => [y(g) - high * 0.55, y(g) + g.offsetHeight - high * 0.5]),
    shot: [y(shot) - high * 0.15, y(shot) + shot.offsetHeight - high],
    contents: contents.map((s) => [y(s) - high * 0.75, y(s) + s.offsetHeight - high * 0.35]),
  };
}

function story() {
  const y = scrollY, [from, to] = marks.shot;
  const flight = clamp((y - from) / (to - from));
  let a = 0, mix = 0;
  marks.gaps.forEach(([start, end], i) => {
    const m = clamp((y - start) / (end - start));
    if (m > 0) { a = i; mix = m; }
  });
  const end = clamp((flight - END[0]) / (END[1] - END[0]));
  if (end > 0) { a = 2; mix = end; }
  const busy = marks.contents.slice(0, 2).some(([s, e]) => y > s + innerHeight * 0.35 && y < e);
  return { a, mix, end, busy, chase: clamp(y / (from + (to - from) * (END[0] + END[1]) / 2)) };
}

function chase({ chase: p, end }) {
  const wide = top.clientWidth - 40;
  const bird = 0.1 + 0.84 * p ** 0.75, hunter = -0.02 + 0.95 * p ** 1.5;
  birdMark.style.transform = `translateX(${20 + wide * bird}px)`;
  hunterMark.style.transform = `translateX(${wide * hunter}px)`;
  document.documentElement.classList.toggle("caught", end > 0.5);
}

function load(url) {
  return new Promise((done, fail) => {
    const image = new Image();
    image.onload = () => done(image);
    image.onerror = () => fail(new Error(`missing ${url}`));
    image.src = url;
  });
}

function plain() { // no WebGL: the pictures alone, changed as you scroll
  canvas.remove();
  stage.style.bottom = "-10vh"; // hides the black under the pictures
  const draw = () => {
    const s = story();
    const scene = s.a + (s.mix > 0.5 ? 1 : 0);
    stage.style.backgroundImage = `linear-gradient(rgb(7 5 9 / ${s.busy ? 0.6 : 0}) 0 0), url(${SCENES[scene]})`;
    chase(s);
  };
  addEventListener("scroll", draw, { passive: true });
  addEventListener("resize", () => { measure(); draw(); });
  measure(); draw();
}

async function forest() {
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "low-power" });
  if (!gl) return plain();
  const program = gl.createProgram();
  for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) { console.error(gl.getShaderInfoLog(shader)); return plain(); }
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(gl.getAttribLocation(program, "p"));
  gl.vertexAttribPointer(gl.getAttribLocation(program, "p"), 2, gl.FLOAT, false, 0, 0);
  const at = new Proxy({}, { get: (known, name) => (known[name] ??= gl.getUniformLocation(program, name)) });

  const textures = SCENES.map(() => {
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([7, 5, 9, 255]));
    return texture;
  });
  const put = async (i) => {
    const image = await load(SCENES[i]);
    gl.bindTexture(gl.TEXTURE_2D, textures[i]);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    stale = true;
  };

  let stale = true, ratio = 1;
  const size = () => {
    ratio = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(innerWidth * ratio);
    canvas.height = Math.round(innerHeight * ratio);
    gl.viewport(0, 0, canvas.width, canvas.height);
    measure();
    stale = true;
  };
  const rect = (scene, zoom) => {
    const w = canvas.width, h = canvas.height, [fx] = FOCUS[scene];
    const tall = scene === 0 && w < h ? 0.6 : 1; // on a tall screen the ridge sits below the words
    const wide = Math.max(w / (1 - 2 * SIDE), h * 1.5 * tall / GROUND[scene]) * zoom, high = wide / 1.5;
    const spare = calm.matches ? 0 : h * 0.024; // room for the depth to move in
    return [clamp(w / 2 - wide * fx, w - wide * (1 - SIDE) + spare, -wide * SIDE - spare), h - high * GROUND[scene] + spare * 0.6, wide, high]; // the ground stays at the bottom
  };
  const on = (r, [u, v]) => [r[0] + u * r[2], r[1] + v * r[3]];

  const look = { x: innerWidth * 0.62, y: innerHeight * 0.62, tx: 0, ty: 0, moved: -1e9 };
  addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    look.tx = e.clientX; look.ty = e.clientY; look.moved = performance.now();
  }, { passive: true });

  const shift = [0, 0];
  let blood = 0, past = 0, seen = -1;
  const frame = (now) => {
    requestAnimationFrame(frame);
    const still = calm.matches;
    if (now - past < 30 || (still && !stale && seen === scrollY)) return; // slow light suits the art
    past = now; seen = scrollY; stale = false;
    const s = story(), t = still ? 1 : now / 1000;
    if (now - look.moved > 6000) { // nobody is pointing: the light wanders by itself
      look.tx = innerWidth * (0.5 + 0.36 * Math.sin(t * 0.21));
      look.ty = innerHeight * (0.66 + 0.16 * Math.sin(t * 0.33));
    }
    const ease = still ? 1 : 0.14;
    look.x += (look.tx - look.x) * ease; look.y += (look.ty - look.y) * ease;

    const a = s.a, b = a + 1, mix = s.mix;
    const scene = mix > 0.5 ? b : a;
    const room = still ? 1 : 1.05;
    const deep = (i) => room + (still ? 0 : 0.05 * clamp(i === a ? s.mix : 0));
    const ra = rect(a, deep(a)), rb = rect(b, room);
    [[0, a], [1, b]].forEach(([unit, i]) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, textures[i]); });
    gl.uniform1i(at.uA, 0); gl.uniform1i(at.uB, 1);
    gl.uniform4fv(at.uRectA, ra); gl.uniform4fv(at.uRectB, rb);
    gl.uniform2f(at.uView, canvas.width, canvas.height);
    gl.uniform2f(at.uLook, look.x * ratio, look.y * ratio);
    gl.uniform1f(at.uMix, mix); gl.uniform1f(at.uTime, t);
    const cell = Math.max(2, Math.round(2 * ratio));
    gl.uniform1f(at.uCell, cell);
    frame.dim = (frame.dim ?? 1) + ((s.busy ? 0.42 : 1.15) - (frame.dim ?? 1)) * (still ? 1 : 0.12);
    const small = words.getBoundingClientRect();
    gl.uniform4f(at.uWords, (small.left + small.width / 2) * ratio, (small.top + small.height / 2) * ratio, small.width / 2 * ratio, small.height / 2 * ratio);
    gl.uniform1f(at.uDim, frame.dim);
    gl.uniform1f(at.uLight, s.end > 0.5 ? 0.45 : s.busy ? 0.5 : 1);
    const here = scene === a ? ra : rb;
    gl.uniform1f(at.uEyes, scene === 1 ? 1 : 0);
    gl.uniform2fv(at.uEyeAt, on(here, EYES));
    const close = Math.min(...PREY[scene].map((spot) => { const [x, y] = on(here, spot); return Math.hypot(x - look.x * ratio, y - look.y * ratio); })) / canvas.height;
    blood += (1 - smooth(0.08, 0.5, close) - blood) * ease;
    gl.uniform1f(at.uBlood, blood);
    const lean = still ? 0 : canvas.height;
    shift[0] += (lean * 0.045 * (0.5 - look.tx / innerWidth) - shift[0]) * 0.07;
    shift[1] += (lean * 0.018 * (0.5 - look.ty / innerHeight) - shift[1]) * 0.07;
    gl.uniform2fv(at.uShift, shift);

    const flies = new Float32Array(18), awake = FIREFLIES[scene];
    for (let i = 0; i < awake; i++) {
      const q = i * 2.4;
      flies.set([
        canvas.width * (0.5 + 0.44 * Math.sin(q * 3.1 + t * 0.05 * (1 + (i % 3)))),
        canvas.height * (0.45 + 0.28 * Math.sin(q + t * 0.11)), Math.sin(t * 1.3 + q) > -0.2 ? 1 : 0,
      ], i * 3);
    }
    gl.uniform3fv(at["uFly"], flies);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    chase(s);
  };

  addEventListener("resize", size);
  new ResizeObserver(measure).observe(document.body);
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); location.reload(); }, { once: true });
  size();
  requestAnimationFrame(frame);
  await put(0);
  await Promise.all([1, 2, 3].map(put));
}
forest().catch((error) => { console.error(error); if (canvas.isConnected) plain(); });

/* ---- The desk: three orders, acted out ---- */

const desk = $("#desk"), hand = $(".hand"), spoken = $("#spoken");
const win = Object.fromEntries([...document.querySelectorAll("[data-win]")].map((w) => [w.dataset.win, w]));
const mine = win.chat.querySelector(".me");
const ORDERS = {
  close: {
    words: "yeh band karo aur woh kholo", aims: { yeh: "song", woh: "file" },
    act: async (pace) => { win.song.classList.add("gone"); await pace(350); win.deck.hidden = false; },
    reply: "Player closed. Pitch.pptx open.",
  },
  total: { words: "iska total kitna hai?", aims: { iska: "bill" }, act: async () => {}, reply: "“₹1,847. 3 January tak dena hai.”" },
  tell: {
    words: "Ravi ko bolo main 4:30 baje aaunga", aims: { Ravi: "chat" },
    act: async (pace) => {
      mine.hidden = false;
      const text = "Main 4:30 baje aaunga";
      for (let i = 1; i <= text.length; i++) { mine.textContent = text.slice(0, i); await pace(22); }
    },
    reply: "Written and sent to Ravi.",
  },
};
let turn = 0, hands = { x: 0.5, y: 0.8 };

const place = () => { hand.style.transform = `translate(${hands.x * desk.clientWidth}px, ${hands.y * desk.clientHeight}px)`; };
async function reach(target, mineTurn) {
  const d = desk.getBoundingClientRect(), r = target.getBoundingClientRect();
  const to = { x: (r.left + r.width * 0.55 - d.left) / d.width, y: (r.top + r.height * 0.55 - d.top) / d.height };
  const from = { ...hands }, began = performance.now();
  while (!calm.matches) {
    const p = smooth(0, 1, (performance.now() - began) / 420);
    if (turn !== mineTurn) return;
    hands = { x: from.x + (to.x - from.x) * p, y: from.y + (to.y - from.y) * p };
    place();
    if (p >= 1) break;
    await new Promise(requestAnimationFrame);
  }
  hands = to; place();
}

async function perform(name) {
  const now = ++turn, order = ORDERS[name];
  const pace = async (ms) => { if (!calm.matches) await wait(ms); if (turn !== now) throw new Error("replaced"); };
  document.querySelectorAll("[data-order]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.order === name)));
  Object.values(win).forEach((w) => w.classList.remove("gone", "aimed"));
  win.deck.hidden = true; mine.hidden = true; mine.textContent = "";
  const words = order.words.split(" ").map((text) => Object.assign(document.createElement("span"), { textContent: text }));
  spoken.setAttribute("aria-busy", "true");
  spoken.replaceChildren(...words.flatMap((w) => [w, " "]));
  try {
    await pace(350);
    for (const word of words) {
      const aim = order.aims[word.textContent];
      if (aim) {
        await reach(win[aim], now);
        await pace(0);
        win[aim].dataset.word = word.textContent;
        win[aim].classList.add("aimed");
        word.classList.add("points");
      } else word.classList.add("said");
      await pace(210);
    }
    await pace(450);
    await order.act(pace);
    Object.values(win).forEach((w) => w.classList.remove("aimed"));
    spoken.append(Object.assign(document.createElement("output"), { textContent: order.reply }));
  } catch (error) {
    if (error.message !== "replaced") throw error;
    return;
  }
  spoken.removeAttribute("aria-busy");
}
document.querySelectorAll("[data-order]").forEach((b) => b.addEventListener("click", () => perform(b.dataset.order)));
place();
new ResizeObserver(place).observe(desk);
new IntersectionObserver((entries, watcher) => {
  if (entries.some((e) => e.isIntersecting)) { watcher.disconnect(); if (!turn) perform("close"); }
}, { threshold: 0.6 }).observe(desk);

/* ---- Getting it ---- */

const copy = $("#copy"), commands = $("#commands");
copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(commands.innerText.trim());
    copy.textContent = "Copied";
  } catch {
    getSelection().selectAllChildren(commands);
    copy.textContent = "Selected. Press Ctrl+C";
  }
  setTimeout(() => { copy.textContent = "Copy the commands"; }, 2200);
});
if (CODE_URL) Object.assign($("#source"), { href: CODE_URL, hidden: false });
