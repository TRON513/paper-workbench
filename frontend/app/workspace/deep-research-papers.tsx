import { useEffect, useState } from "react";

import { errorMessage, request } from "./api";
import styles from "./workspace.module.css";

const pageSize = 20;
const stateLabels = {
  pending: "待处理", completed: "已生成", reused: "已复用", failed: "处理失败",
} as const;
type PaperItem = {
  version_id: string;
  title: string;
  page_count: number;
  status: keyof typeof stateLabels;
  card_id: string | null;
  error: string | null;
};

export function DeepResearchPapers({ path, total, processed, openCard }: {
  path: string;
  total: number;
  processed: number;
  openCard: (id: string) => void;
}) {
  const [items, setItems] = useState<PaperItem[]>();
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    request<{ items: PaperItem[] }>(path + "?offset=" + offset + "&limit=" + pageSize, { signal: controller.signal })
      .then((rows) => { if (!controller.signal.aborted) setItems(rows.items); })
      .catch((failure) => { if (!controller.signal.aborted) setError(errorMessage(failure)); });
    return () => controller.abort();
  }, [attempt, offset, path, processed]);

  return (
    <div className={styles.deepPaperLog}>
      {error && <div className={styles.actions}>
        <p className={styles.error} role="alert">{error}</p>
        <button type="button" onClick={() => setAttempt((value) => value + 1)}>重试加载</button>
      </div>}
      {!items && !error && <p className={styles.help} role="status">正在加载处理记录…</p>}
      {!!items?.length && <ul className={styles.deepCardList}>
        {items.map(({ version_id, title, page_count, status, card_id, error }) => (
          <li key={version_id}>
            <div>
              {card_id
                ? <button type="button" className={styles.textButton} onClick={() => openCard(card_id)}>{title}</button>
                : <p>{title}</p>}
              {error && <p className={styles.help}>{error}</p>}
            </div>
            <small>{stateLabels[status]} · {page_count} 页</small>
          </li>
        ))}
      </ul>}
      {total > pageSize && <div className={styles.actions}>
        <button type="button" disabled={offset === 0} onClick={() => { setItems(undefined); setOffset(offset - pageSize); }}>上一页</button>
        <button type="button" disabled={offset + pageSize >= total} onClick={() => { setItems(undefined); setOffset(offset + pageSize); }}>下一页</button>
      </div>}
    </div>
  );
}
