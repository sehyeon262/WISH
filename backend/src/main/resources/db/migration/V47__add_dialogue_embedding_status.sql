-- 기존 세션은 자동 재전송하지 않는다.
ALTER TABLE dialogue_sessions
    ADD COLUMN embedding_status VARCHAR(16),
    ADD COLUMN embedding_retry_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN embedding_next_retry_at TIMESTAMP,
    ADD CONSTRAINT chk_dialogue_embedding_status
        CHECK (embedding_status IN ('PENDING', 'COMPLETED', 'FAILED')),
    ADD CONSTRAINT chk_dialogue_embedding_retry_count
        CHECK (embedding_retry_count >= 0);

CREATE INDEX idx_dialogue_embedding_due
    ON dialogue_sessions (embedding_next_retry_at, id)
    WHERE embedding_status = 'PENDING';
