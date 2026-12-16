import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { bindSession } from "./api";
import { getHaptics } from "./haptics";
import "./index.css";
import { sessionKey } from "./queries";

// Created up front so the iOS haptics switch is in the DOM before the first tap.
getHaptics();

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, refetchOnWindowFocus: false },
  },
});

bindSession((session) => {
  queryClient.setQueryData(sessionKey, session);
});

const root = document.getElementById("root");
if (!root) throw new Error("Root element missing.");

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
);
