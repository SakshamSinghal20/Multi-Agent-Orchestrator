import { useEffect, useRef } from "react";
const MAX_COLORS = 5;

const VERTEX = `#version 300 es
in vec2 a_position;
void main() { gl_Position = vec4(a_position, 0.0, 1.0); }`;

// Gradient noise, layered and fed back into itself (domain warping), sets
// the flow; a simple pattern read through that flow picks the colours.
const FRAGMENT = `#version 300 es
precision highp float;
uniform vec2 u_size;
uniform float u_dpr;
uniform float u_clock;
uniform float u_scale;
uniform float u_turn;
uniform vec4 u_palette[${MAX_COLORS}];
uniform int u_count;
uniform int u_pattern;
uniform float u_density;
uniform float u_softness;
uniform float u_warp;
uniform float u_turbulence;
out vec4 outColor;

float hash(vec2 cell) {
  return fract(sin(dot(cell, vec2(41.37, 289.13))) * 17853.217);
}

// The corner's random slope, followed from the corner to the point.
float lean(vec2 cell, vec2 offset) {
  float angle = 6.2831853 * hash(cell);
  return dot(vec2(cos(angle), sin(angle)), offset);
}

// Gradient noise with quintic fades, roughly -0.7 to 0.7.
float noise(vec2 p) {
  vec2 cell = floor(p);
  vec2 f = p - cell;
  vec2 fade = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
  float bottom = mix(lean(cell, f), lean(cell + vec2(1.0, 0.0), f - vec2(1.0, 0.0)), fade.x);
  float top = mix(lean(cell + vec2(0.0, 1.0), f - vec2(0.0, 1.0)), lean(cell + 1.0, f - 1.0), fade.x);
  return mix(bottom, top, fade.y);
}

// Each layer is finer, fainter and turned, so the layers never line up.
const mat2 TURN = mat2(0.8776, 0.4794, -0.4794, 0.8776);

float layered(vec2 p, int layers) {
  float sum = 0.0;
  float weight = 0.55;
  for (int i = 0; i < 5; i++) {
    if (i >= layers) break;
    sum += weight * noise(p);
    p = TURN * p * 1.97 + vec2(3.7, -1.9);
    weight *= 0.5;
  }
  return sum;
}

void main() {
  // Pattern space counts CSS pixels from the centre, so the flow keeps its
  // size on any canvas and any screen density.
  vec2 p = (gl_FragCoord.xy - 0.5 * u_size) / u_dpr * mix(0.0065, 0.0012, u_scale);
  float c = cos(u_turn);
  float s = sin(u_turn);
  p = mat2(c, s, -s, c) * p;

  float t = 0.15 * u_clock;
  int layers = 1 + int(u_turbulence * 4.0 + 0.5);
  vec2 drift = vec2(t, -0.6 * t);
  // The flow is broader than the pattern, so it bends bands instead of folding them.
  vec2 q = 0.6 * p;
  vec2 first = vec2(layered(q + drift, layers), layered(q + vec2(5.3, -2.1) - drift, layers));
  vec2 second = vec2(
    layered(q + 1.8 * first + vec2(-4.6, 7.2) + drift.yx, layers),
    layered(q + 1.8 * first + vec2(8.1, 1.4) - 0.5 * drift, layers)
  );
  vec2 w = p + 1.8 * u_warp * second;

  float field;
  if (u_pattern == 0) {
    field = 0.5 + 0.5 * sin(3.14159265 * mix(0.5, 3.5, u_density) * w.y);
  } else if (u_pattern == 1) {
    float k = mix(1.0, 5.0, u_density);
    field = 0.5 + 0.5 * sin(k * w.x) * sin(k * w.y);
  } else {
    float spread = mix(2.5, 0.1, u_density);
    field = smoothstep(-spread, spread, w.y);
  }

  vec4 a = u_palette[0];
  vec4 color = vec4(a.rgb * a.a, a.a);
  if (u_count > 1) {
    float x = clamp(field, 0.0, 1.0) * float(u_count - 1);
    int i = min(int(x), u_count - 2);
    float reach = 0.5 * u_softness + fwidth(x);
    float blend = smoothstep(0.5 - reach, 0.5 + reach, x - float(i));
    vec4 from = u_palette[i];
    vec4 to = u_palette[i + 1];
    color = mix(vec4(from.rgb * from.a, from.a), vec4(to.rgb * to.a, to.a), blend);
  }
  // Dither by a fraction of a level so slow gradients do not band.
  color.rgb += (hash(gl_FragCoord.xy) - 0.5) / 255.0;
  outColor = color;
}`;

function compile(gl: WebGL2RenderingContext) {
  const program = gl.createProgram();
  for (const [type, source] of [
    [gl.VERTEX_SHADER, VERTEX],
    [gl.FRAGMENT_SHADER, FRAGMENT],
  ] as const) {
    const shader = gl.createShader(type);
    if (!shader) return null;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  return gl.getProgramParameter(program, gl.LINK_STATUS) ? program : null;
}

export default function WarpGradient() {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const gl = element.getContext("webgl2", { alpha: false, antialias: false, powerPreference: "low-power" });
    if (!gl) return;
    const program = compile(gl);
    if (!program) return;

    gl.useProgram(program);
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const position = gl.getAttribLocation(program, "a_position");
    gl.enableVertexAttribArray(position);
    gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
    const uniform = (name: string) => gl.getUniformLocation(program, name);
    const size = uniform("u_size");
    const clock = uniform("u_clock");
    const resolution = 0.5;
    gl.uniform1f(uniform("u_dpr"), resolution);
    gl.uniform1f(uniform("u_scale"), 0.64);
    gl.uniform1f(uniform("u_turn"), -0.45);
    gl.uniform1i(uniform("u_pattern"), 0);
    gl.uniform1f(uniform("u_density"), 0.32);
    gl.uniform1f(uniform("u_softness"), 1);
    gl.uniform1f(uniform("u_warp"), 0.9);
    gl.uniform1f(uniform("u_turbulence"), 0.2);
    gl.uniform1i(uniform("u_count"), 4);
    gl.uniform4fv(uniform("u_palette[0]"), new Float32Array([
      3, 4, 7, 255, 5, 6, 9, 255, 24, 27, 32, 255, 8, 10, 14, 255,
    ]).map(value => value / 255));

    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let elapsed = 0;
    let previous = 0;
    let frame = 0;
    function draw() {
      gl!.uniform1f(clock, elapsed);
      gl!.drawArrays(gl!.TRIANGLES, 0, 3);
    }
    function tick(now: number) {
      if (previous === 0 || now - previous >= 40) {
        if (previous) elapsed += (now - previous) * 0.00025;
        previous = now;
        draw();
      }
      frame = requestAnimationFrame(tick);
    }
    function sync() {
      cancelAnimationFrame(frame);
      previous = 0;
      if (!document.hidden && !motion.matches) frame = requestAnimationFrame(tick);
    }
    const resize = () => {
      element.width = Math.max(1, Math.round(element.clientWidth * resolution));
      element.height = Math.max(1, Math.round(element.clientHeight * resolution));
      gl.viewport(0, 0, element.width, element.height);
      gl.uniform2f(size, element.width, element.height);
      draw();
      element.style.opacity = "1";
    };
    const lost = () => {
      cancelAnimationFrame(frame);
      element.style.opacity = "0";
      motion.removeEventListener("change", sync);
      document.removeEventListener("visibilitychange", sync);
      observer.disconnect();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(element);
    element.addEventListener("webglcontextlost", lost);
    document.addEventListener("visibilitychange", sync);
    motion.addEventListener("change", sync);
    resize();
    sync();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      element.removeEventListener("webglcontextlost", lost);
      document.removeEventListener("visibilitychange", sync);
      motion.removeEventListener("change", sync);
      gl.deleteBuffer(buffer);
      gl.deleteProgram(program);
    };
  }, []);
  return <div className="chat-warp" aria-hidden="true"><canvas ref={canvas} /></div>;
}
