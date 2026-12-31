import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { closeProjectStructure } from "./components/ProjectStructurePopover";
import { closePaginatedPreview } from "./components/PaginatedDocumentModal";
import { dismissUniversalPeekImmediate } from "./components/UniversalFilePeek";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary
      mode="app"
      label="主工作台"
      onReset={() => {
        closePaginatedPreview();
        closeProjectStructure();
        dismissUniversalPeekImmediate();
      }}
    >
      <App />
    </ErrorBoundary>
  </StrictMode>
);
