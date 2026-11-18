// The landing page's moving backdrop: two waves of thin, leaning bars rising from the bottom edge, their heights
// swelling and settling on a 55-second loop. Drawn on a plain 2D canvas in the app's accent colour, so it needs no
// WebGL or animation library. With reduced motion it draws one still frame.
import { useEffect, useRef } from "react";
import { currentTheme } from "./theme";

type Key = { time: number; gain: number; frequency: number; waveLength: number };

const LONG = Math.PI * 1.5;
// [time s, gain, frequency, wave length]: the swell of each wave over the loop.
const key = ([time, gain, frequency, waveLength]: number[]): Key => ({ time, gain, frequency, waveLength });
const FRONT = [[0, 10, 0, 0.5], [4, 300, 1, 0.5], [6, 300, 4, LONG], [8, 225, 4, LONG], [10, 500, 1, LONG],
  [14, 225, 3, LONG], [22, 100, 6, LONG], [28, 0, 0.9, 0.5], [30, 128, 0.9, 0.5], [32, 190, 1.42, 0.5],
  [39, 499, 4, LONG], [40, 500, 4, LONG], [42, 400, 2.82, LONG], [44, 327, 2.56, LONG], [48, 188, 5.4, 0.5],
  [52, 32, 0.1, 0.5], [55, 10, 0, 0.5]].map(key);
const BACK = [[0, 0, 0, 0.5], [9, 0, 0, 0.5], [10, 400, 1, 0.5], [13, 300, 4, LONG], [24, 96, 2, 0.5],
  [28, 0, 0.9, 0.5], [30, 142, 0.9, 0.5], [36, 374, 4, LONG], [38, 375, 4, LONG], [40, 300, 2.26, LONG],
  [44, 245, 2.05, LONG], [48, 141, 5.12, 0.5], [52, 24, 0.08, 0.5], [55, 8, 0, 0.5]].map(key);
const LOOP = 55;
const STILL_AT = 11;  // the frame shown when motion is reduced: both waves well up

const BAR_WIDTH = 9;
const BAR_GAP = 13;
const LEAN = Math.tan((23.4 * Math.PI) / 180);
const OFF_LEFT = 320;  // bars start past the left edge, so the leaning waves enter from beyond it
const MAX_GAIN = 500;
const COVERAGE = 0.55;  // the tallest bars reach this share of the height
const TIP = 10;  // px of the pointed top

const easeInOut = (t: number) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2);

function sample(keys: Key[], time: number): Key {
  const i = Math.max(0, keys.findIndex((_, n) => n === keys.length - 1 || keys[n + 1].time > time));
  const a = keys[i], b = keys[Math.min(i + 1, keys.length - 1)];
  const p = b.time > a.time ? easeInOut((time - a.time) / (b.time - a.time)) : 0;
  return { time, gain: a.gain + (b.gain - a.gain) * p, frequency: a.frequency + (b.frequency - a.frequency) * p,
           waveLength: a.waveLength + (b.waveLength - a.waveLength) * p };
}

/** One bar: narrow at its foot, widest just under a short pointed tip, leaning right. */
function bar(ctx: CanvasRenderingContext2D, x: number, base: number, height: number) {
  const top = base - height, shift = LEAN * height, half = BAR_WIDTH / 2;
  const shoulder = top + Math.min(TIP, height * 0.4);
  ctx.moveTo(x, base);
  ctx.quadraticCurveTo(x + shift * 0.55 + half, base - height * 0.45, x + shift * 0.95 + half, shoulder);
  ctx.lineTo(x + shift, top);
  ctx.lineTo(x + shift * 0.95 - half, shoulder);
  ctx.quadraticCurveTo(x + shift * 0.55 - half, base - height * 0.45, x, base);
}

export default function WaveBars({ className }: { className?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let width = 0, height = 0, colour = "#C7CDD6", frame = 0;
    let clock = 0, phaseFront = 0, phaseBack = 0, last = performance.now();

    const readColour = () => {
      colour = getComputedStyle(canvas).getPropertyValue("--accent").trim() || colour;
    };
    const resize = () => {
      const box = canvas.getBoundingClientRect();
      const ratio = Math.min(devicePixelRatio || 1, 2);
      width = box.width;
      height = box.height;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    };
    const draw = () => {
      ctx.clearRect(0, 0, width, height);
      const span = width + OFF_LEFT;
      const count = Math.max(2, Math.floor((span + BAR_GAP) / (BAR_WIDTH + BAR_GAP)));
      const step = (span - BAR_WIDTH) / (count - 1);
      const scale = (height * COVERAGE) / MAX_GAIN;
      const base = height - (width < 768 ? 16 : 32);
      // Overlapping bars brighten on a dark page and deepen on a light one, as glow does in each.
      const dark = currentTheme() === "dark";
      ctx.globalCompositeOperation = dark ? "lighter" : "multiply";
      ctx.fillStyle = colour;
      const time = reduced.matches ? STILL_AT : clock % LOOP;
      for (const [keys, phase, alpha] of [[FRONT, phaseFront, 0.34], [BACK, phaseBack, 0.24]] as const) {
        const wave = sample(keys, time);
        ctx.globalAlpha = dark ? alpha : alpha * 0.8;
        ctx.beginPath();
        for (let i = 0; i < count; i++) {
          const t = i / (count - 1);
          const h = Math.max(20, (Math.sin(phase + t * wave.waveLength) * 0.5 + 0.6) * wave.gain * scale);
          bar(ctx, -OFF_LEFT + BAR_WIDTH / 2 + i * step, base, h);
        }
        ctx.fill();
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";
    };
    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.05);  // a hidden tab resumes where it was, not with a jump
      last = now;
      clock += dt;
      phaseFront = (phaseFront + sample(FRONT, clock % LOOP).frequency * dt) % (Math.PI * 2);
      phaseBack = (phaseBack + sample(BACK, clock % LOOP).frequency * dt) % (Math.PI * 2);
      draw();
      frame = requestAnimationFrame(tick);
    };
    const start = () => {
      cancelAnimationFrame(frame);
      if (reduced.matches) draw();
      else {
        last = performance.now();
        frame = requestAnimationFrame(tick);
      }
    };
    const restyle = () => {
      readColour();
      draw();
    };

    readColour();
    resize();
    start();
    const observer = new ResizeObserver(() => {
      resize();
      draw();
    });
    observer.observe(canvas);
    reduced.addEventListener("change", start);
    const themeWatch = new MutationObserver(restyle);  // the theme switch changes <html data-theme>
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      reduced.removeEventListener("change", start);
      themeWatch.disconnect();
    };
  }, []);

  return <canvas ref={canvasRef} className={className} aria-hidden="true" />;
}
