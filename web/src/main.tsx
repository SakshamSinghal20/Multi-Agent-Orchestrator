import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
import { GhostShape } from "./components/marks";
import "./styles/styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <GhostShape />
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
