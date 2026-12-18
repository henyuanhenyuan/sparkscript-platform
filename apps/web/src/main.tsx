import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Studio } from "./studio/Workspace";
import { RouterProvider } from "./core/router";
import "./studio/studio.css";
import "./studio/analytics.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RouterProvider>
      <Studio />
    </RouterProvider>
  </StrictMode>,
);
