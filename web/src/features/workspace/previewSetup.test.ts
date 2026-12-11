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
      customSetup: { dependencies: { react: "^19.0.0", "react-dom": "^19.0.0", "@babel/core": "7.29.17", "@babel/runtime": "7.29.17" },
                     entry: "/src/main.jsx" } });
  });

  it("gives a React app an empty stylesheet for one it imports but doesn't have", () => {
    const pkg = JSON.stringify({ dependencies: { react: "^18.2.0" } });
    const index = "import App from './App';\nimport './index.css';\nimport \"../theme.css\";";
    const setup = previewSetup({ "package.json": pkg, "src/index.js": index, "src/App.js": "import s from './App.css';", "src/App.css": "h1{}" });
    expect("files" in setup && setup.files).toEqual({ "/src/index.js": index, "/src/App.js": "import s from './App.css';",
      "/src/App.css": "h1{}", "/src/index.css": "", "/theme.css": "" });
  });

  it("explains what it can't preview", () => {
    expect(previewSetup({ "package.json": "{oops" })).toEqual({ error: expect.stringContaining("isn't valid JSON") });
    expect(previewSetup({ "package.json": '{"dependencies":{"react":"19"}}' })).toEqual({ error: expect.stringContaining("entry file") });
    expect(previewSetup({ "main.py": "print(1)" })).toEqual({ error: expect.stringContaining("nothing to preview") });
    expect(canPreview(["main.py"])).toBe(false);
    expect(canPreview(["index.html"])).toBe(true);
  });
});
