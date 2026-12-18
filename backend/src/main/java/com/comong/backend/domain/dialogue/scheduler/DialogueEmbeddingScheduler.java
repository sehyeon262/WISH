package com.comong.backend.domain.dialogue.scheduler;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import com.comong.backend.domain.dialogue.config.AiDialogueProperties;
import com.comong.backend.domain.dialogue.service.AiDialogueClient;
import com.comong.backend.domain.dialogue.service.DialogueEmbeddingService;

import lombok.extern.slf4j.Slf4j;

/** 한 인스턴스에서만 실행한다. HTTP 대기 중에는 DB 트랜잭션을 유지하지 않는다. */
@Component
@Slf4j
@ConditionalOnProperty(name = "ai.dialogue.embedding.enabled", havingValue = "true")
public class DialogueEmbeddingScheduler {
    private final AiDialogueProperties properties;
    private final DialogueEmbeddingService jobs;
    private final AiDialogueClient client;
    private final int batchSize;

    public DialogueEmbeddingScheduler(
            AiDialogueProperties properties,
            DialogueEmbeddingService jobs,
            AiDialogueClient client,
            @Value("${ai.dialogue.embedding.batch-size:20}") int batchSize) {
        if (batchSize <= 0)
            throw new IllegalArgumentException("Embedding batch size must be positive");
        this.properties = properties;
        this.jobs = jobs;
        this.client = client;
        this.batchSize = batchSize;
    }

    @Scheduled(
            scheduler = "embeddingTaskScheduler",
            fixedDelayString = "${ai.dialogue.embedding.interval-ms:10000}")
    public void processPending() {
        if (!properties.isEnabled()) return;
        for (long id : jobs.dueIds(batchSize)) {
            if (Thread.currentThread().isInterrupted()) return;
            boolean success = false;
            try {
                success = client.embed(jobs.load(id));
            } catch (RuntimeException ex) {
                log.warn("Embedding failed session={}", id, ex);
            }
            if (Thread.currentThread().isInterrupted()) return;
            try {
                jobs.record(id, success);
            } catch (RuntimeException ex) {
                // 결과 커밋 실패 시 PENDING을 유지한다. 다음 회차에 같은 요청이 전달될 수 있다.
                log.error("Embedding result update failed session={}", id, ex);
            }
        }
    }
}
