CREATE TABLE workbench_worker_heartbeats (
    owner TEXT PRIMARY KEY,
    last_seen REAL NOT NULL
);
