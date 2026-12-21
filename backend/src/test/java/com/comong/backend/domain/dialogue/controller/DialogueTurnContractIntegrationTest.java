package com.comong.backend.domain.dialogue.controller;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.time.LocalDate;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

import com.comong.backend.domain.dialogue.repository.DialogueSessionRepository;
import com.comong.backend.domain.dialogue.repository.DialogueTurnRepository;
import com.comong.backend.domain.patient.entity.Gender;
import com.comong.backend.domain.patient.entity.PatientProfile;
import com.comong.backend.domain.patient.repository.PatientProfileRepository;
import com.comong.backend.domain.user.entity.User;
import com.comong.backend.domain.user.repository.UserRepository;
import com.comong.backend.global.security.JwtTokenProvider;
import com.comong.backend.support.IntegrationTestSupport;

import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.node.ObjectNode;

/** 게임에서 제출한 선택형·자유 대화의 입력 경계와 저장 후 조회를 실제 PostgreSQL에서 검증한다. */
@AutoConfigureMockMvc
class DialogueTurnContractIntegrationTest extends IntegrationTestSupport {

    @Autowired private MockMvc mockMvc;
    @Autowired private ObjectMapper objectMapper;
    @Autowired private DialogueTurnRepository dialogueTurnRepository;
    @Autowired private DialogueSessionRepository dialogueSessionRepository;
    @Autowired private PatientProfileRepository patientProfileRepository;
    @Autowired private UserRepository userRepository;
    @Autowired private JwtTokenProvider tokens;

    private long sessionId;
    private long patientProfileId;
    private long userId;
    private String auth;

    @BeforeEach
    void openSession() throws Exception {
        User owner =
                userRepository.save(
                        User.builder()
                                .email("turn-contract@example.com")
                                .nickname("turn-owner")
                                .password("unused")
                                .build());
        userId = owner.getId();
        auth = "Bearer " + tokens.createAccessToken(userId, owner.getEmail(), owner.getRole());
        patientProfileId =
                patientProfileRepository
                        .save(
                                PatientProfile.builder()
                                        .user(owner)
                                        .name("Patient")
                                        .nickname("patient")
                                        .birthDate(LocalDate.of(2020, 1, 1))
                                        .gender(Gender.MALE)
                                        .build())
                        .getId();
        var body =
                objectMapper.writeValueAsString(
                        Map.of("patientProfileId", patientProfileId, "npcName", "YEONGCHEOL"));
        var result =
                mockMvc.perform(
                                post("/dialogue/sessions")
                                        .header("Authorization", auth)
                                        .contentType(MediaType.APPLICATION_JSON)
                                        .content(body))
                        .andExpect(status().isCreated())
                        .andReturn();
        sessionId =
                objectMapper
                        .readTree(result.getResponse().getContentAsByteArray())
                        .get("data")
                        .get("sessionId")
                        .asLong();
    }

    @AfterEach
    void removeFixture() {
        dialogueTurnRepository.deleteAll(
                dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId));
        dialogueSessionRepository.deleteById(sessionId);
        patientProfileRepository.deleteById(patientProfileId);
        userRepository.deleteById(userId);
    }

    @ParameterizedTest(name = "{0} / 답변 {1} / 질문 {2} / 기대 HTTP {3}")
    @CsvSource({
        "FREE_INPUT, 256,  20,   200",
        "FREE_INPUT, 257,  20,   200",
        "FREE_INPUT, 500,  20,   200",
        "FREE_INPUT, 501,  20,   400",
        "FREE_INPUT, 10,   1024, 200",
        "FREE_INPUT, 10,   1025, 200",
        "FREE_INPUT, 10,   2048, 200",
        "FREE_INPUT, 10,   2049, 400",
        "entry_talk, 256,  1024, 200",
        "entry_talk, 257,  20,   400",
        "entry_talk, 10,   1025, 400"
    })
    void turnContract_textLimits(String intent, int answerLength, int questionLength, int expected)
            throws Exception {
        String question = "질".repeat(questionLength);
        String answer = "답".repeat(answerLength);
        ResultActions result = postTurn(turnBody(question, intent, answer, 0));
        result.andExpect(status().is(expected));
        var turns = dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId);
        assertThat(dialogueSessionRepository.findById(sessionId).orElseThrow().getStepCount())
                .isEqualTo(turns.size());
        if (expected == 400) {
            result.andExpect(jsonPath("$.code").value("G-001"));
            String field = questionLength > 1024 ? "questionText" : "selectedChoice.text";
            result.andExpect(jsonPath("$.errors['" + field + "']").isNotEmpty());
            assertThat(turns).isEmpty();
            return;
        }
        assertThat(turns).hasSize(1);
        assertThat(turns.getFirst().getChoiceText()).isEqualTo(answer);
        assertThat(turns.getFirst().getQuestionText()).isEqualTo(question);
        if ("FREE_INPUT".equals(intent)) {
            result.andExpect(jsonPath("$.data.nextScene").doesNotExist());
        } else {
            result.andExpect(jsonPath("$.data.nextScene").exists());
        }
    }

    @Test
    @DisplayName("직전 NPC 답변을 다음 질문으로 넘겨도 종료 후 보호자에게 두 턴이 순서대로 보인다")
    void turnContract_previousReplySurvivesGuardianRead() throws Exception {
        String reply = "나".repeat(2048);
        postTurn(freeTurn("안녕?", "반가워요", reply, "CLAUDE")).andExpect(status().isOk());
        postTurn(freeTurn(reply, "가".repeat(500), "잘 들었어.", "FALLBACK")).andExpect(status().isOk());
        finishSession();

        mockMvc.perform(
                        get(
                                        "/guardian/patients/{pid}/dialogue/sessions/{sid}",
                                        patientProfileId,
                                        sessionId)
                                .header("Authorization", auth))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.status").value("FINISHED"))
                .andExpect(jsonPath("$.data.stepCount").value(2))
                .andExpect(jsonPath("$.data.turns.length()").value(2))
                .andExpect(jsonPath("$.data.turns[0].stepIndex").value(0))
                .andExpect(jsonPath("$.data.turns[0].choiceText").value("반가워요"))
                .andExpect(jsonPath("$.data.turns[0].npcResponseText").value(reply))
                .andExpect(jsonPath("$.data.turns[0].generatedBy").value("CLAUDE"))
                .andExpect(jsonPath("$.data.turns[1].stepIndex").value(1))
                .andExpect(jsonPath("$.data.turns[1].questionText").value(reply))
                .andExpect(jsonPath("$.data.turns[1].choiceText").value("가".repeat(500)))
                .andExpect(jsonPath("$.data.turns[1].npcResponseText").value("잘 들었어."))
                .andExpect(jsonPath("$.data.turns[1].generatedBy").value("FALLBACK"));
    }

    @Test
    @DisplayName("자유 발화의 응답 출처를 보존하고, 출처 없는 구버전과 기존 선택형도 받는다")
    void turnContract_freeSourceAndLegacyChoice() throws Exception {
        postTurn(freeTurn("안녕?", "네", "반가워", "CLAUDE")).andExpect(status().isOk());
        postTurn(turnBody("반가워", "FREE_INPUT", "저도요", 1)).andExpect(status().isOk());
        var choice = turnBody("오늘은?", "entry_talk", "이야기", 0);
        choice.put("generatedBy", "STATIC");
        postTurn(choice).andExpect(status().isOk());
        var turns = dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId);
        assertThat(turns)
                .extracting(t -> t.getGeneratedBy().name())
                .containsExactly("CLAUDE", "FALLBACK", "FALLBACK");
        assertThat(turns.get(1).getNpcResponseText()).isNull();
    }

    @Test
    @DisplayName("허용되지 않은 출처, 빈 발화, 너무 긴 답장은 기록과 순번을 남기지 않는다")
    void turnContract_invalidFreeInputLeavesNoRows() throws Exception {
        for (ObjectNode body :
                List.of(
                        freeTurn("질문", "  ", "답변", "FALLBACK"),
                        freeTurn("질문", "네", "답".repeat(2049), "CLAUDE"),
                        freeTurn("질문", "네", "답변", "NPC_SCRIPT"),
                        freeTurn("질문", "네", "답변", "OTHER"))) {
            postTurn(body)
                    .andExpect(status().isBadRequest())
                    .andExpect(jsonPath("$.code").value("G-001"));
        }
        assertThat(dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId))
                .isEmpty();
        assertThat(dialogueSessionRepository.findById(sessionId).orElseThrow().getStepCount())
                .isZero();
    }

    @Test
    @DisplayName("자유 대화 출처가 있으면 실제 답장도 있어야 한다")
    void turnContract_sourceRequiresNonBlankReply() throws Exception {
        for (ObjectNode body :
                List.of(
                        freeTurn("질문", "네", null, "CLAUDE"),
                        freeTurn("질문", "네", "   ", "FALLBACK"))) {
            postTurn(body)
                    .andExpect(status().isBadRequest())
                    .andExpect(jsonPath("$.code").value("G-001"))
                    .andExpect(jsonPath("$.errors.npcResponseText").isNotEmpty());
        }
        assertThat(dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId))
                .isEmpty();
    }

    @Test
    @DisplayName("자유 대화 출처에 문자열 대신 객체를 보내면 400으로 거절한다")
    void turnContract_invalidSourceType() throws Exception {
        var body = freeTurn("질문", "네", "답변", "CLAUDE");
        body.putObject("generatedBy");
        postTurn(body)
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value("G-001"));
        assertThat(dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId))
                .isEmpty();
    }

    @Test
    @DisplayName("자유 발화 3회 후 추가 저장은 충돌 응답을 주며 기존 세 턴은 종료 가능하다")
    void turnContract_maxStepsConflict() throws Exception {
        for (int step = 0; step < 3; step++) {
            postTurn(turnBody("질문", "FREE_INPUT", "답변" + step, 1)).andExpect(status().isOk());
        }
        postTurn(turnBody("질문", "FREE_INPUT", "추가", 1))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.code").value("DL-005"));
        finishSession();
        assertThat(dialogueTurnRepository.findAllBySessionIdOrderByStepIndexAsc(sessionId))
                .hasSize(3);
        assertThat(dialogueSessionRepository.findById(sessionId).orElseThrow().getStepCount())
                .isEqualTo(3);
    }

    private ObjectNode freeTurn(String question, String answer, String reply, String source) {
        var body = turnBody(question, "FREE_INPUT", answer, 1);
        body.put("npcResponseText", reply);
        body.put("generatedBy", source);
        return body;
    }

    private ResultActions postTurn(ObjectNode body) throws Exception {
        return mockMvc.perform(
                post("/dialogue/sessions/{sessionId}/turns", sessionId)
                        .header("Authorization", auth)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(body)));
    }

    private ObjectNode turnBody(String question, String intent, String answer, int intensity) {
        ObjectNode body = objectMapper.createObjectNode();
        body.put("questionText", question);
        ObjectNode choice = body.putObject("selectedChoice");
        choice.put("choiceIntentId", intent);
        choice.put("text", answer);
        choice.put("intensity", intensity);
        choice.putArray("concernFlags");
        choice.putArray("protectiveFactors");
        return body;
    }

    private void finishSession() throws Exception {
        mockMvc.perform(
                        post("/dialogue/sessions/{sessionId}/finish", sessionId)
                                .header("Authorization", auth)
                                .contentType(MediaType.APPLICATION_JSON)
                                .content("{\"finishReason\":\"COMPLETED\"}"))
                .andExpect(status().isOk());
    }
}
