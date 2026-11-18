import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
import { GhostShape } from "./marks";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <GhostShape />
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
