// What Sandpack needs to preview a workspace: a static site (index.html) or a React app (package.json listing react).

export type PreviewSetup =
  | { template: "static" | "react" | "react-ts"; files: Record<string, string>;
      customSetup?: { dependencies: Record<string, string>; entry: string } }
  | { error: string };

// Sandpack resolves the React template's Babel helpers to their newest release, but only fetches packages CodeSandbox
// has already built, and a release can take days to appear there: until then every React preview times out.
// ponytail: pinned to a release CodeSandbox has; bump it by hand if a preview ever needs newer helpers.
const BABEL = { "@babel/core": "7.29.17", "@babel/runtime": "7.29.17" };
const REACT_ENTRIES = ["src/index.js", "src/index.jsx", "src/main.jsx", "src/index.tsx", "src/main.tsx", "index.js"];

export function canPreview(paths: string[]) {
  return paths.includes("index.html") || paths.includes("package.json");
}

/** The Code agent can't bundle the app (its sandbox has no network), so it sometimes imports a stylesheet it never
 * wrote, like `import './index.css'`. Sandpack fails the whole preview on that; an empty stylesheet only loses styles. */
function stubMissingStylesheets(files: Record<string, string>) {
  for (const [path, text] of Object.entries(files)) {
    if (!/\.[jt]sx?$/.test(path)) continue;
    for (const [, spec] of text.matchAll(/import\s+(?:[^'";]*?from\s+)?["'](\.{1,2}\/[^"']+\.css)["']/g)) {
      files[new URL(spec, `file://${path}`).pathname] ??= "";
    }
  }
}

/** `contents` maps workspace paths to text. */
export function previewSetup(contents: Record<string, string>): PreviewSetup {
  const files = Object.fromEntries(Object.entries(contents).map(([path, text]) => [`/${path}`, text]));
  if (contents["package.json"] !== undefined) {
    let pkg: { dependencies?: Record<string, string> };
    try {
      pkg = JSON.parse(contents["package.json"]);
    } catch {
      return { error: "package.json isn't valid JSON, so the app can't be previewed." };
    }
    const dependencies = { ...pkg.dependencies };
    if (dependencies.react) {
      const entry = REACT_ENTRIES.find((path) => path in contents);
      if (!entry) return { error: `The React app needs an entry file: ${REACT_ENTRIES.join(", ")}.` };
      // Sandpack writes its own package.json from customSetup; the workspace's may list build tools it can't run.
      delete files["/package.json"];
      stubMissingStylesheets(files);
      return { template: entry.endsWith(".tsx") ? "react-ts" : "react", files,
               customSetup: { dependencies: { "react-dom": dependencies.react, ...BABEL, ...dependencies }, entry: `/${entry}` } };
    }
  }
  if (contents["index.html"] !== undefined) return { template: "static", files };
  return { error: "There's nothing to preview. Ask for a web page with index.html, or a React app with package.json." };
}
