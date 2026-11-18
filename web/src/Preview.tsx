import { SandpackLayout, SandpackPreview, SandpackProvider } from "@codesandbox/sandpack-react";
import { useEffect, useState } from "react";
import { FileContent, FileEntry, api, filePath } from "./api";
import { PreviewSetup, previewSetup } from "./previewSetup";
import { useTheme } from "./theme";

const MAX_BYTES = 2_000_000;

/** Loaded on demand: Sandpack is most of the size of this screen. It bundles and runs the files in an iframe served
 * by CodeSandbox, which also fetches any npm packages they import. */
export default function Preview({ chatId, files }: { chatId: string; files: FileEntry[] }) {
  const [setup, setSetup] = useState<PreviewSetup | null>(null);
  const theme = useTheme();

  useEffect(() => {
    let current = true;
    let budget = MAX_BYTES;
    const wanted = files.filter((f) => (budget -= f.size) >= 0);
    Promise.all(wanted.map((f) => api<FileContent>(filePath(chatId, f.path))))
      .then((loaded) => {
        const contents = Object.fromEntries(loaded.filter((f) => f.content !== null).map((f) => [f.path, f.content!]));
        if (current) setSetup(previewSetup(contents));
      })
      .catch(() => current && setSetup({ error: "The files couldn't be loaded. Try again." }));
    return () => { current = false; };
  }, [chatId, files]);

  if (!setup) return <p className="preview-note">Loading the files…</p>;
  if ("error" in setup) return <p className="preview-note">{setup.error}</p>;
  return (
    <SandpackProvider template={setup.template} files={setup.files} customSetup={setup.customSetup} theme={theme}>
      <SandpackLayout className="preview-layout">
        <SandpackPreview showOpenInCodeSandbox={false} showRefreshButton style={{ height: "100%" }} />
      </SandpackLayout>
    </SandpackProvider>
  );
}
