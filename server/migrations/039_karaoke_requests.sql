-- Who asked for which song's karaoke version, and when: the weekly limit on
-- making karaoke versions counts these (see routes/karaoke.rs).
CREATE TABLE IF NOT EXISTS karaoke_requests (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    song_id     INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, song_id)
);
CREATE INDEX IF NOT EXISTS idx_karaoke_requests_user_time ON karaoke_requests (user_id, created_at);
