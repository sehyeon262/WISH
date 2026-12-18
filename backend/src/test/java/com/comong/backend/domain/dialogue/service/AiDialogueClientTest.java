package com.comong.backend.domain.dialogue.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;

import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import com.comong.backend.domain.dialogue.config.AiDialogueProperties;
import com.comong.backend.domain.dialogue.entity.DialogueTurn;
import com.comong.backend.domain.dialogue.entity.NpcName;
import com.sun.net.httpserver.HttpServer;

import tools.jackson.databind.ObjectMapper;

class AiDialogueClientTest {

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Test
    void verifiesSessionAndTurnCountBeforeAcceptingSuccess() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(
                "/dialogue/embed-session",
                exchange -> {
                    try (exchange) {
                        byte[] response =
                                objectMapper.writeValueAsBytes(
                                        Map.of(
                                                "success",
                                                true,
                                                "session_id",
                                                42,
                                                "embedded_turns",
                                                1));
                        exchange.sendResponseHeaders(200, response.length);
                        exchange.getResponseBody().write(response);
                    }
                });
        server.start();
        try {
            AiDialogueClient client =
                    new AiDialogueClient(
                            new AiDialogueProperties(
                                    "http://127.0.0.1:" + server.getAddress().getPort(), 5),
                            objectMapper);
            assertThat(client.embed(new AiDialogueClient.EmbeddingJob(42L, Map.of(), 1))).isTrue();
            assertThat(client.embed(new AiDialogueClient.EmbeddingJob(43L, Map.of(), 1))).isFalse();
            assertThat(client.embed(new AiDialogueClient.EmbeddingJob(42L, Map.of(), 2))).isFalse();
        } finally {
            server.stop(0);
        }
    }

    @Test
    @DisplayName("base-url is empty: embed call is skipped")
    void skipsWhenBaseUrlEmpty() {
        AiDialogueClient client =
                new AiDialogueClient(new AiDialogueProperties("", 5), objectMapper);

        assertThat(client.embed(new AiDialogueClient.EmbeddingJob(42L, Map.of(), 1))).isFalse();
    }

    @Test
    @DisplayName("base-url is empty: emotion-summary call is skipped")
    void skipsEmotionSummaryWhenBaseUrlEmpty() {
        AiDialogueClient client =
                new AiDialogueClient(new AiDialogueProperties("", 5), objectMapper);

        Optional<AiDialogueClient.EmotionSummaryResult> result =
                client.summarizeEmotion(
                        7L, 42L, NpcName.YEONGCHEOL, List.of(mock(DialogueTurn.class)));

        assertThat(result).isEmpty();
    }

    @Test
    @DisplayName("empty turns: embed call is skipped")
    void skipsWhenTurnsEmpty() {
        AiDialogueClient client =
                new AiDialogueClient(
                        new AiDialogueProperties("http://ai-test:8001/api/v1", 5), objectMapper);

        assertThat(client.embed(new AiDialogueClient.EmbeddingJob(42L, Map.of(), 0))).isFalse();
    }

    @Test
    @DisplayName("empty turns: emotion-summary call is skipped")
    void skipsEmotionSummaryWhenTurnsEmpty() {
        AiDialogueClient client =
                new AiDialogueClient(
                        new AiDialogueProperties("http://ai-test:8001/api/v1", 5), objectMapper);

        Optional<AiDialogueClient.EmotionSummaryResult> result =
                client.summarizeEmotion(7L, 42L, NpcName.YEONGCHEOL, List.of());

        assertThat(result).isEmpty();
    }
}
