import { ApiError, errorMessage, request } from "./api";

const pollInterval = 1800;
const maxRetryDelay = 15000;

export function pollResearchTask<T>(
  path: string,
  receive: (task: T) => boolean,
  receiveError: (message: string, reconnecting: boolean) => void,
) {
  const controller = new AbortController();
  let timer: number | undefined;
  let retryDelay = pollInterval;

  async function refresh() {
    try {
      const task = await request<T>(path, { signal: controller.signal });
      if (controller.signal.aborted) return;
      retryDelay = pollInterval;
      if (receive(task)) timer = window.setTimeout(refresh, pollInterval);
    } catch (failure) {
      if (controller.signal.aborted) return;
      const status = failure instanceof ApiError ? failure.status : undefined;
      const reconnecting = status == null || status === 429 || status >= 500;
      receiveError(errorMessage(failure), reconnecting);
      if (reconnecting) {
        timer = window.setTimeout(refresh, retryDelay);
        retryDelay = Math.min(retryDelay * 2, maxRetryDelay);
      }
    }
  }

  void refresh();
  return () => {
    controller.abort();
    window.clearTimeout(timer);
  };
}
