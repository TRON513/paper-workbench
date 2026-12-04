import { useEffect, useState } from "react";

import { errorMessage, request } from "./api";

export function useResource<T>(url: string, onLoad?: (items: T[]) => void) {
  const [items, setItems] = useState<T[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    request<T[]>(url, { signal: controller.signal }).then((result) => {
      if (controller.signal.aborted) return;
      setItems(result);
      onLoad?.(result);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [attempt, onLoad, url]);
  return { items, setItems, error, loading, retry: () => setAttempt((previous) => previous + 1) };
}
