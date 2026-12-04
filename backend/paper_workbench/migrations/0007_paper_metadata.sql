ALTER TABLE papers ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(tags_json) AND json_type(tags_json) = 'array');

ALTER TABLE papers ADD COLUMN reading_status TEXT NOT NULL DEFAULT 'unread'
    CHECK (reading_status IN ('unread', 'reading', 'read'));
