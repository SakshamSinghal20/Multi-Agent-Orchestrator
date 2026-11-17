import { describe, expect, it } from "vitest";
import { canPreview, previewSetup } from "./previewSetup";

describe("previewSetup", () => {
  it("serves a static site as it is", () => {
    expect(previewSetup({ "index.html": "<h1>Hi</h1>", "css/site.css": "h1{}" })).toEqual({
      template: "static", files: { "/index.html": "<h1>Hi</h1>", "/css/site.css": "h1{}" } });
  });

  it("runs a React app from its entry with its dependencies", () => {
    const pkg = JSON.stringify({ dependencies: { react: "^19.0.0", "react-dom": "^19.0.0" }, devDependencies: { vite: "7" } });
    expect(previewSetup({ "package.json": pkg, "src/main.jsx": "x", "src/App.jsx": "y" })).toEqual({
      template: "react", files: { "/src/main.jsx": "x", "/src/App.jsx": "y" },
      customSetup: { dependencies: { react: "^19.0.0", "react-dom": "^19.0.0" }, entry: "/src/main.jsx" } });
  });

  it("explains what it can't preview", () => {
    expect(previewSetup({ "package.json": "{oops" })).toEqual({ error: expect.stringContaining("isn't valid JSON") });
    expect(previewSetup({ "package.json": '{"dependencies":{"react":"19"}}' })).toEqual({ error: expect.stringContaining("entry file") });
    expect(previewSetup({ "main.py": "print(1)" })).toEqual({ error: expect.stringContaining("nothing to preview") });
    expect(canPreview(["main.py"])).toBe(false);
    expect(canPreview(["index.html"])).toBe(true);
  });
});
