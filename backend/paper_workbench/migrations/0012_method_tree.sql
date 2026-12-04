CREATE TABLE method_tree_nodes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    parent_id TEXT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    UNIQUE (project_id, id),
    CHECK (parent_id IS NULL OR parent_id != id),
    FOREIGN KEY (project_id, parent_id) REFERENCES method_tree_nodes(project_id, id)
);

CREATE UNIQUE INDEX method_tree_sibling_names
ON method_tree_nodes(project_id, coalesce(parent_id, ''), name_key);

CREATE INDEX method_tree_children ON method_tree_nodes(project_id, parent_id);

CREATE TABLE method_tree_papers (
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    suppressed INTEGER NOT NULL DEFAULT 0 CHECK (suppressed IN (0, 1)),
    PRIMARY KEY (project_id, node_id, paper_id),
    FOREIGN KEY (project_id, node_id) REFERENCES method_tree_nodes(project_id, id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, paper_id) REFERENCES papers(project_id, id) ON DELETE CASCADE
);

CREATE TABLE method_tree_seed_nodes (
    project_id TEXT NOT NULL REFERENCES projects(id),
    seed_key TEXT NOT NULL,
    node_id TEXT,
    PRIMARY KEY (project_id, seed_key),
    FOREIGN KEY (project_id, node_id) REFERENCES method_tree_nodes(project_id, id)
);

CREATE INDEX method_tree_seed_by_node ON method_tree_seed_nodes(project_id, node_id);
