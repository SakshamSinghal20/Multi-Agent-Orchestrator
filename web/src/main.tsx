import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { GhostShape } from "./marks";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <GhostShape />
    <App />
  </StrictMode>,
);
