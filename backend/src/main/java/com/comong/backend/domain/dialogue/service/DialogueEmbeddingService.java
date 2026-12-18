package com.comong.backend.domain.dialogue.service;

import java.time.LocalDateTime;
import java.util.List;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import com.comong.backend.domain.dialogue.entity.EmbeddingStatus;
import com.comong.backend.domain.dialogue.repository.DialogueSessionRepository;
import com.comong.backend.domain.dialogue.repository.DialogueTurnRepository;
import com.comong.backend.domain.dialogue.service.AiDialogueClient.EmbeddingJob;

import lombok.extern.slf4j.Slf4j;

@Service
@Slf4j
public class DialogueEmbeddingService {
    private final DialogueSessionRepository sessions;
    private final DialogueTurnRepository turns;
    private final List<Long> delays;

    public DialogueEmbeddingService(
            DialogueSessionRepository sessions,
            DialogueTurnRepository turns,
            @Value("${ai.dialogue.embedding.retry-seconds:10,30,60}") List<Long> delays) {
        this.sessions = sessions;
        this.turns = turns;
        this.delays = List.copyOf(delays);
        if (delays.stream().anyMatch(delay -> delay <= 0)) {
            throw new IllegalArgumentException("Embedding retry delays must be positive");
        }
    }

    @Transactional(readOnly = true)
    public List<Long> dueIds(int batchSize) {
        return sessions.findDueEmbeddingIds(LocalDateTime.now(), batchSize);
    }

    @Transactional(readOnly = true)
    public EmbeddingJob load(long id) {
        var session = sessions.findById(id).orElseThrow();
        return EmbeddingJob.from(
                session.getPatientProfile().getId(),
                id,
                session.getNpcName(),
                turns.findAllBySessionIdOrderByStepIndexAsc(id));
    }

    @Transactional
    public void record(long id, boolean success) {
        sessions.findById(id)
                .ifPresent(
                        session -> {
                            session.recordEmbeddingResult(success, LocalDateTime.now(), delays);
                            if (session.getEmbeddingStatus() == EmbeddingStatus.FAILED) {
                                log.warn("Embedding retries exhausted session={}", id);
                            }
                        });
    }
}
