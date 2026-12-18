package com.comong.backend.domain.dialogue.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.Test;

import com.comong.backend.domain.dialogue.config.AiDialogueProperties;
import com.comong.backend.domain.dialogue.entity.DialogueFinishReason;
import com.comong.backend.domain.dialogue.entity.DialogueSession;
import com.comong.backend.domain.dialogue.entity.EmbeddingStatus;
import com.comong.backend.domain.dialogue.entity.NpcName;
import com.comong.backend.domain.dialogue.scheduler.DialogueEmbeddingScheduler;
import com.comong.backend.domain.patient.entity.PatientProfile;

class DialogueEmbeddingTest {
    private final List<Long> delays = List.of(10L, 30L, 60L);
    private final LocalDateTime now = LocalDateTime.of(2026, 1, 1, 0, 0);

    private DialogueSession queued() {
        var session =
                DialogueSession.builder()
                        .npcName(NpcName.YEONGCHEOL)
                        .patientProfile(mock(PatientProfile.class))
                        .build();
        session.finish(DialogueFinishReason.COMPLETED);
        session.queueEmbedding();
        return session;
    }

    @Test
    void rejectsUnfinishedOrDuplicateRegistration() {
        var s =
                DialogueSession.builder()
                        .patientProfile(mock(PatientProfile.class))
                        .npcName(NpcName.YEONGCHEOL)
                        .build();
        assertThatThrownBy(s::queueEmbedding).isInstanceOf(IllegalStateException.class);
        s.finish(DialogueFinishReason.COMPLETED);
        s.queueEmbedding();
        assertThatThrownBy(s::queueEmbedding).isInstanceOf(IllegalStateException.class);
        assertThat(s.getEmbeddingRetryCount()).isZero();
        assertThat(s.getEmbeddingNextRetryAt()).isEqualTo(s.getEndedAt());
    }

    @Test
    void failsOnlyAfterThreeRetries() {
        var session = queued();
        for (long delay : delays) {
            session.recordEmbeddingResult(false, now, delays);
            assertThat(session.getEmbeddingStatus()).isEqualTo(EmbeddingStatus.PENDING);
            assertThat(session.getEmbeddingNextRetryAt()).isEqualTo(now.plusSeconds(delay));
        }
        session.recordEmbeddingResult(false, now, delays);
        assertThat(session.getEmbeddingStatus()).isEqualTo(EmbeddingStatus.FAILED);
        assertThat(session.getEmbeddingRetryCount()).isEqualTo(3);
        assertThat(session.getEmbeddingNextRetryAt()).isNull();
    }

    @Test
    void lateFailureCannotUndoCompletedJob() {
        var session = queued();
        session.recordEmbeddingResult(false, now, delays);
        session.recordEmbeddingResult(true, now.plusSeconds(10), delays);
        session.recordEmbeddingResult(false, now.plusSeconds(20), delays);
        assertThat(session.getEmbeddingStatus()).isEqualTo(EmbeddingStatus.COMPLETED);
        assertThat(session.getEmbeddingNextRetryAt()).isNull();
    }

    @Test
    void missingBaseUrlDoesNotConsumeRetries() {
        var jobs = mock(DialogueEmbeddingService.class);
        new DialogueEmbeddingScheduler(
                        new AiDialogueProperties("", 5), jobs, mock(AiDialogueClient.class), 20)
                .processPending();
        verifyNoInteractions(jobs);
    }

    @Test
    void isolatedFailureDoesNotBlockNextJob() {
        var jobs = mock(DialogueEmbeddingService.class);
        var client = mock(AiDialogueClient.class);
        var first = new AiDialogueClient.EmbeddingJob(1L, Map.of(), 1);
        var second = new AiDialogueClient.EmbeddingJob(2L, Map.of(), 1);
        when(jobs.dueIds(20)).thenReturn(List.of(1L, 2L));
        when(jobs.load(1L)).thenReturn(first);
        when(jobs.load(2L)).thenReturn(second);
        when(client.embed(first)).thenThrow(new IllegalStateException("timeout"));
        when(client.embed(second)).thenReturn(true);
        new DialogueEmbeddingScheduler(new AiDialogueProperties("http://ai", 5), jobs, client, 20)
                .processPending();
        verify(jobs).record(1L, false);
        verify(jobs).record(2L, true);
    }
}
