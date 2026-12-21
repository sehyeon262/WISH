package com.comong.backend.domain.dialogue.dto;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import io.swagger.v3.oas.annotations.media.Schema;

/** 한 턴의 기록. 자유 대화에서는 직전 답장이 다음 요청의 질문으로 돌아온다. */
@ValidTurnFields
public record SubmitTurnRequest(
        @Schema(description = "직전 질문 (선택형 최대 1024자, 자유 발화 최대 2048자)", example = "오늘 기분은 어떠니?")
                @NotBlank
                @Size(max = 2048)
                String questionText,
        @Schema(description = "선택지 또는 자유 발화") @NotNull @Valid SelectedChoiceRequest selectedChoice,
        @Schema(description = "아이의 말에 대한 NPC 답장. 자유 대화에서 출처를 명시하면 필수") @Size(max = 2048)
                String npcResponseText,
        @Schema(description = "게임이 보고한 자유 대화 답장 출처. CLAUDE 또는 FALLBACK, 생략 시 FALLBACK. 선택형은 무시")
                String generatedBy) {}
